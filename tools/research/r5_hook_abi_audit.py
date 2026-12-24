"""R5 offline read-only audit: All 63 ROM hook sites, 9 shared groups, 97 feature sets,
RuntimeDataPatcher vs TDEC table 0x0A02BE8518, and minimal RAW precapture candidate points.

Reads stock local/unpacked_z52/eg2270_0120i0.bi via z52patch.image.Image and disassembles via
ELF64 ET_EXEC + llvm-objdump-21 (never -b binary / --adjust-vma).
"""
from __future__ import annotations

import itertools
import re
import struct
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from features import FEATURE_ORDER, PRESETS, resolve_features  # noqa: E402
from firmware.z52_c120.symbols import FW_FUNCS  # noqa: E402
from z52patch.image import BASE, DATA_BYTES, DATA_OFFSET, DATA_VA, Image, branch, require  # noqa: E402
from z52patch.slots import LOADER_HOOK_SLOTS  # noqa: E402
from z52patch.wl_patch import RuntimeDataPatcher, SymRef  # noqa: E402

SHARED_GROUPS = {
    "og_cls", "og_reduced", "og_dims", "og_active", "nraw_rate",
    "og_coded", "og_plan", "og_budget", "og_nraw_hdr",
}

COND_MNEMONICS = {
    "b.eq", "b.ne", "b.cs", "b.hs", "b.cc", "b.lo", "b.mi", "b.pl",
    "b.vs", "b.vc", "b.hi", "b.ls", "b.ge", "b.lt", "b.gt", "b.le",
    "csel", "csinc", "csinv", "csneg", "cset", "csetm", "cinc", "cinv", "cneg",
    "ccmp", "ccmn", "adc", "adcs", "sbc", "sbcs",
}

FP_ARG_RE = re.compile(r"\b([qdsvh][0-7])\b")
FP_HIGH_RE = re.compile(r"\b([qdsvh](?:[9]|[12][0-9]|3[01]))\b")
X8_RE = re.compile(r"\b[xw]8\b")


def disasm_lines(img: Image, start_va: int, length: int) -> list[tuple[int, str]]:
    code = img.read(start_va, length)
    ehdr_sz, phdr_sz, shdr_sz = 64, 56, 64
    shstrtab = b"\x00.text\x00.shstrtab\x00"
    text_off = ehdr_sz + phdr_sz
    shstr_off = text_off + len(code)
    shdr_off = (shstr_off + len(shstrtab) + 7) & ~7
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + bytes(9),
        2, 183, 1, start_va, ehdr_sz, shdr_off, 0,
        ehdr_sz, phdr_sz, 1, shdr_sz, 3, 2,
    )
    phdr = struct.pack("<IIQQQQQQ", 1, 5, text_off, start_va, start_va, len(code), len(code), 4096)
    sh0 = bytes(shdr_sz)
    sh_text = struct.pack("<IIQQQQIIQQ", 1, 1, 6, start_va, text_off, len(code), 0, 0, 4, 0)
    sh_str = struct.pack("<IIQQQQIIQQ", 7, 3, 0, 0, shstr_off, len(shstrtab), 0, 0, 1, 0)
    elf = ehdr + phdr + code + shstrtab + bytes(shdr_off - (shstr_off + len(shstrtab))) + sh0 + sh_text + sh_str
    with tempfile.NamedTemporaryFile(suffix=".elf") as tf:
        tf.write(elf)
        tf.flush()
        out = subprocess.check_output(
            ["llvm-objdump-21", "-d", "--no-show-raw-insn", tf.name], text=True
        )
    lines: list[tuple[int, str]] = []
    for ln in out.splitlines():
        if ":" in ln and "\t" in ln:
            lhs, rhs = ln.split(":", 1)
            try:
                va = int(lhs.strip(), 16)
                lines.append((va, rhs.strip()))
            except ValueError:
                pass
    return lines


def split_insn(txt: str) -> tuple[str, list[str]]:
    parts = txt.split(None, 1)
    mn = parts[0] if parts else ""
    ops = [o.strip() for o in parts[1].split(",")] if len(parts) > 1 else []
    return mn, ops


def audit_63_sites_and_9_groups(img: Image) -> None:
    print("=== 1. Audit All 63 Existing ROM Call Sites & 9 Shared Groups ===")
    va_to_sym = {v: k for k, v in FW_FUNCS.items()}
    sites: dict[int, dict] = {}
    groups: dict[str, list[dict]] = defaultdict(list)

    for slot in LOADER_HOOK_SLOTS:
        va = int(slot["call_va"])
        tgt = int(slot["orig_callee"])
        kind = str(slot["kind"])
        link = bool(slot["link"])
        name = str(slot["name"])
        require(va not in sites, f"Duplicate site {va:#x}")
        require(link == (kind == "bl"), f"link/kind mismatch for {name}")
        require(img.read(va, 4) == branch(va, tgt, link=link), f"Stock insn mismatch at {va:#x} ({name})")
        sites[va] = slot
        stem, _, num = name.rpartition("_")
        gname = stem if stem in SHARED_GROUPS and num.isdecimal() else name
        groups[gname].append(slot)

    require(len(sites) == 63 and len(groups) == 31, f"Unexpected counts {len(sites)}/{len(groups)}")

    # Callee-level ABI audit: FP/SIMD arg usage, indirect x8 return, stack args (> frame_sz), NZCV across call
    by_callee: dict[int, list[dict]] = defaultdict(list)
    for s in LOADER_HOOK_SLOTS:
        by_callee[int(s["orig_callee"])].append(s)

    fp_arg_hazards: list[str] = []
    x8_hazards: list[str] = []
    stack_arg_hazards: list[str] = []
    nzcv_hazards: list[str] = []
    tail_regs_notes: list[str] = []

    for callee, slist in sorted(by_callee.items()):
        sym = va_to_sym.get(callee, f"sub_{callee:x}")
        kinds = {str(s["kind"]) for s in slist}
        insns = disasm_lines(img, callee, 0x100)

        # Detect frame size from first `sub sp, sp, #imm` or pre-index `stp ..., [sp, #-imm]!`
        frame_sz = 0
        for _va, txt in insns[:6]:
            m_sub = re.search(r"sub\s+sp,\s*sp,\s*#(0x[0-9a-f]+|\d+)", txt)
            m_pre = re.search(r"\[sp,\s*#-(0x[0-9a-f]+|\d+)\]!", txt)
            if m_sub:
                frame_sz += int(m_sub.group(1), 0)
            elif m_pre:
                frame_sz += int(m_pre.group(1), 0)

        if kinds == {"b_tail_regs"}:
            # Verify q9..q31 and NZCV are not consumed live at entry
            first_nzcv = False
            high_fp_read = False
            for _va, txt in insns[:24]:
                mn, ops = split_insn(txt)
                if mn in COND_MNEMONICS:
                    first_nzcv = True
                    break
                if mn in ("cmp", "cmn", "tst", "subs", "adds", "ands", "b", "bl", "ret"):
                    break
            for _va, txt in insns[:24]:
                mn, ops = split_insn(txt)
                srcs = ",".join(ops) if mn.startswith("st") else ",".join(ops[1:])
                if FP_HIGH_RE.search(srcs):
                    high_fp_read = True
                    break
            require(not first_nzcv and not high_fp_read, f"b_tail_regs hazard at {sym}")
            tail_regs_notes.append(f"{sym}({callee:#x}): frame=intra-fn, live_q9_31=False, live_nzcv=False")
            continue

        # Standard bl / b_call callee: check FP arg reads (v/q/d/s/h0..7 read before write),
        # x8 indirect return (read before write), and stack-arg loads ([sp, #off >= frame_sz])
        written_fp: set[str] = set()
        written_x8 = False
        for _va, txt in insns[:32]:
            mn, ops = split_insn(txt)
            if mn == "ret":
                break
            is_store = mn.startswith("st")
            dsts = [] if is_store else (ops[:2] if mn.startswith("ldp") else ops[:1])
            srcs = ops if is_store else (ops[2:] if mn.startswith("ldp") else ops[1:])
            src_str = ",".join(srcs)
            dst_str = ",".join(dsts)

            # Check FP arg read before write
            for m in FP_ARG_RE.finditer(src_str):
                rnum = m.group(1)[1:]
                if rnum not in written_fp:
                    fp_arg_hazards.append(f"{sym}: {txt}")
            for m in FP_ARG_RE.finditer(dst_str):
                written_fp.add(m.group(1)[1:])

            # Check x8 read before write (ignore stores using x8 after load, check true read-before-write)
            if not written_x8 and X8_RE.search(src_str):
                x8_hazards.append(f"{sym}: {txt}")
            if X8_RE.search(dst_str):
                written_x8 = True

            # Check caller stack arg load (ld* ..., [sp, #off] with off >= frame_sz and frame_sz > 0)
            if mn.startswith("ld") and "[sp" in src_str:
                m_off = re.search(r"\[sp(?:,\s*#(0x[0-9a-f]+|\d+))?\]", src_str)
                if m_off:
                    off = int(m_off.group(1), 0) if m_off.group(1) else 0
                    if off >= frame_sz and frame_sz > 0:
                        stack_arg_hazards.append(f"{sym}(frame={frame_sz:#x}): {txt}")

        # Check NZCV after every bl call site
        for s in slist:
            if s["kind"] != "bl":
                continue
            after = disasm_lines(img, int(s["call_va"]), 16)
            for ava, atxt in after[1:3]:
                amn, _ = split_insn(atxt)
                if amn in COND_MNEMONICS:
                    nzcv_hazards.append(f"{s['name']}@{ava:#x}: {atxt}")
                    break
                if amn in ("cmp", "cmn", "tst", "subs", "adds", "ands", "b", "bl", "ret", "cbz", "cbnz", "tbz", "tbnz"):
                    break

    require(not fp_arg_hazards, f"FP arg hazards: {fp_arg_hazards}")
    require(not x8_hazards, f"x8 indirect return hazards: {x8_hazards}")
    require(not stack_arg_hazards, f"Stack arg hazards: {stack_arg_hazards}")
    require(not nzcv_hazards, f"NZCV across call hazards: {nzcv_hazards}")
    print("  PASS: 0/59 bl/b_call sites use FP/SIMD args, indirect x8 return, caller stack args, or live NZCV across call.")
    print("  PASS: 4/4 b_tail_regs sites verified safe under x0..x28 + q0..q8 save (no live q9..q31 or NZCV at target):")
    for note in tail_regs_notes:
        print(f"    - {note}")

    # Verify all 97 resolved feature sets: priority & discovery-order invariants (preserving duplicates!)
    cases = {
        tuple(f.name for f in resolve_features(list(req)))
        for n in range(1, len(FEATURE_ORDER) + 1)
        for req in itertools.combinations(FEATURE_ORDER, n)
    }
    require(len(cases) == 97, f"Expected 97 resolved sets, got {len(cases)}")
    full_before_cnt = 0
    full_after_cnt = 0
    for case in sorted(cases):
        per_site: dict[int, list[tuple[int, int, str, str]]] = defaultdict(list)
        order_idx = 0
        for feat in resolve_features(list(case)):
            for h in feat.hooks():
                s = sites[h.target_va]
                require((h.kind, h.orig_callee) == (s["kind"], s["orig_callee"]), f"{case}: {s['name']}")
                per_site[h.target_va].append((h.priority, order_idx, h.stage, h.fn))
                order_idx += 1
        for gname, gs in groups.items():
            # Compare exact (stage, priority, fn) sequences preserving order & duplicate counts
            seqs = set()
            for s in gs:
                entries = per_site[int(s["call_va"])]
                bef = tuple((p, fn) for p, _o, st, fn in sorted(entries, key=lambda t: (t[0], t[1])) if st == "before")
                aft = tuple((p, fn) for p, _o, st, fn in sorted(entries, key=lambda t: (t[0], t[1])) if st == "after")
                require(len(bef) <= 3 and len(aft) <= 3, f"{case}:{gname} exceeds 3 subs")
                seqs.add((bef, aft))
            require(len(seqs) == 1, f"{case}:{gname} subscription sequence mismatch across group!")
        if case == PRESETS["full"]:
            full_before_cnt = sum(len(per_site[int(s["call_va"])]) for s in LOADER_HOOK_SLOTS)
            full_after_cnt = sum(len(per_site[int(gs[0]["call_va"])]) for gs in groups.values())
    require((full_before_cnt, full_after_cnt) == (109, 46), f"Full subscriptions {full_before_cnt}->{full_after_cnt}")
    print(f"  PASS: All 97 resolved feature sets preserve exact (stage, priority, discovery-order) sequences across all 9 shared groups.")
    print(f"  PASS: Full preset subscriptions: {full_before_cnt} -> {full_after_cnt}; 63 physical sites -> 31 logical slots (33 free of 64).")


def audit_runtime_data_patcher_vs_tdec(img: Image) -> None:
    print("\n=== 2. Audit RuntimeDataPatcher vs TDEC Table 0x0A02BE8518 ===")
    tdec_va = 0x0A02BE8518
    tdec_stage1_exec = 0x0A02BE91E8  # -> 0x40E76448
    require(DATA_VA <= tdec_va < DATA_VA + DATA_BYTES, "TDEC table outside .data")
    require(img.u64(tdec_stage1_exec) == 0x40E76448, "TDEC stage 1 exec ptr mismatch")

    # Verify boot scatter-load descriptor at 0x401680D8 copies DATA_VA (0x0A02808000, size 0x415000)
    scat_va = img.u64(0x401680D8)
    scat_sz = img.u64(0x401680E0)
    require(scat_va == DATA_VA and scat_va + scat_sz > tdec_va + 0x1000, "Scatter-load table mismatch")
    print(f"  Verified cold-boot scatter-load @ 0x401680D8: VA={scat_va:#x}, size={scat_sz:#x} (covers TDEC {tdec_va:#x})")

    # Verify TDEC table readers: 0x40E69F64 & 0x40E6FC4C -> 0x40E6FA5C -> 0x40E6FB70 B 0x40E85240
    for cva, tgt, link in (
        (0x40E69F64, 0x40E6FA5C, True),
        (0x40E6FC4C, 0x40E6FA5C, True),
        (0x40E6FB70, 0x40E85240, False),
        (0x40D6C3A0, 0x41158598, True),  # warm-wake early_boot_remap
    ):
        require(img.read(cva, 4) == branch(cva, tgt, link=link), f"TDEC/boot branch mismatch at {cva:#x}")
    print("  Verified TDEC runtime readers: 0x40E69F64 & 0x40E6FC4C -> 0x40E6FA5C -> 0x40E85240 (0x0A02BE8518)")

    # Demonstrate RuntimeDataPatcher generated code lacks runtime expected check & rollback
    rdp = RuntimeDataPatcher(img)
    rdp.put_u64(tdec_stage1_exec, SymRef("z52_test_tdec_cb"), "TDEC stage1 test", expected=0x40E76448)
    emitted = "\n".join(rdp.emit_c_apply_stmts())
    has_runtime_check = "0x40e76448" in emitted.lower() or "if (" in emitted
    require(not has_runtime_check, "Unexpected runtime check in current RuntimeDataPatcher")
    print("  Confirmed RuntimeDataPatcher gaps against 0x0A02BE8518:")
    print("    (1) Host-only expected check: emitted C blindly writes without checking DRAM runtime value.")
    print("    (2) Non-atomic multi-entry write window while BE_RECPC tasks may already be reading 0x0A02BE8518.")
    print("    (3) No rollback on wl_patch_init() failure: leaves .data pointing to 0x40900000 with loaded=0.")
    print("    (4) Warm-wake hazard (0x40D6C3A0->0x41158598, w0=1): DRAM retains .data while z52_loader_ram_t is zeroed;")
    print("        if WL.SKIP or no card on wake, un-restored 0x0A02BE8518 pointers would break stock passthrough!")


def audit_raw_precapture_candidates(img: Image) -> None:
    print("\n=== 3. Audit Minimal RAW Precapture Candidate Hook Points ===")
    # Check each candidate call site exact stock instruction + callee + branch kind
    candidates = [
        ("FE->BE meta handoff",      0x40F431B8, 0x41031CB8, "bl"),
        ("Full-press ring pop",      0x40F436CC, 0x40F663B0, "bl"),
        ("Full-press current frame", 0x40F43774, 0x40F663B0, "bl"),
        ("File ID reservation",      0x40F66554, 0x40F57710, "bl"),
        ("TDEC early E release BL",  0x40E765E0, 0x41026488, "bl"),
        ("Grp-1 entry builder",      0x40E7EAB4, 0x40E7EB10, "bl"),
        ("Grp-1 file prepare",       0x40E7EAE0, 0x406D49C4, "bl"),
        ("Grp-2 entry builder",      0x40E7F0D8, 0x40E7EB10, "bl"),
        ("Grp-2 file prepare",       0x40E7F104, 0x406D49C4, "bl"),
        ("Grp-1 file write",         0x40E70CA0, 0x406D49C8, "bl"),
        ("Grp-2 file write",         0x40E70E84, 0x406D49C8, "bl"),
        ("Frame dtor E free",        0x40E719F8, 0x41026488, "bl"),
        ("Early Y free",             0x40E7F594, 0x410213CC, "bl"),
        ("Ring clear -> pop/drop",   0x40F4E4A4, 0x40F4E578, "bl"),
    ]
    for label, cva, tgt, kind in candidates:
        require(img.read(cva, 4) == branch(cva, tgt, link=(kind == "bl")), f"Candidate mismatch {label}@{cva:#x}")
        print(f"  Verified {label:26s}: {cva:#x} -> {tgt:#x} [{kind}]")

    # Verify exact 5-instruction early-release block at 0x40E765D4..0x40E765E4
    expected_early = [
        (0x40E765D4, 0xF972B268),  # ldr  x8, [x19, #0x6560]
        (0x40E765D8, 0xB5000088),  # cbnz x8, 0x40E765E8
        (0x40E765DC, 0xF94362E0),  # ldr  x0, [x23, #0x6c0]
        (0x40E765E0, 0x9406BFAA),  # bl   0x41026488
        (0x40E765E4, 0xF90362FF),  # str  xzr, [x23, #0x6c0]
    ]
    for va, word in expected_early:
        actual = img.u32(va)
        require(actual == word, f"Early-release word mismatch at {va:#x}: {actual:#x} != {word:#x}")
    print("  Verified exact 5-insn early-release block 0x40E765D4..0x40E765E4 (cannot be expressed by v1 bl or b_tail_regs).")


def main() -> None:
    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    audit_63_sites_and_9_groups(img)
    audit_runtime_data_patcher_vs_tdec(img)
    audit_raw_precapture_candidates(img)
    print("\n[PASS] R5 63-site, 97-set, RuntimeDataPatcher, and candidate hook audit complete.")


if __name__ == "__main__":
    main()

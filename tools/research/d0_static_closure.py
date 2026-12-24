"""Read-only C1.20 MAIN static closure & Loader v2 still hook audit.

Closes the remaining offline static items from docs/archive/raw_precapture/D0.md:
  1. SDHC [vol+0x28] DMA synchronization closure (slots 0/1, UHS-II & UHS-I).
  2. Upper DAG scheduler (0x40D1A038) handling of PID 0x35 / PID 0x36 1000 ms
     timeout returning rc=1 (0x40E7E9B0 / 0x40E7EFC8).
  3. DX (4000x2672) 0x41032324 CropArea & Y+0xC0 / PID 0x3E slice (--emulate).
  4. Exact ROM instruction words, disassembly, branch targets, register liveness,
     ABI safety for Loader v2 still hook sites P1..P6, and C signatures for
     firmware helpers (fw_prop_get / 0x40FE72AC / 0x40FE7318 / [0x0A03E9CFF8],
     fw_he_strip_free, fw_imb_pool_free_query / total, fw_calc_crop_area).

Strictly read-only over local/unpacked_z52/eg2270_0120i0.bi via z52patch.image.Image
and ELF64 ET_EXEC + llvm-objdump-21.
"""
from __future__ import annotations

import argparse
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from z52patch.image import (  # noqa: E402
    BASE,
    DATA_BYTES,
    DATA_OFFSET,
    DATA_VA,
    Image,
    branch,
    require,
)

FP_ARG_RE = re.compile(r"\b([qdsvh][0-7])\b")
X8_RE = re.compile(r"\b[xw]8\b")
COND_MNEMONICS = {
    "b.eq", "b.ne", "b.cs", "b.hs", "b.cc", "b.lo", "b.mi", "b.pl",
    "b.vs", "b.vc", "b.hi", "b.ls", "b.ge", "b.lt", "b.gt", "b.le",
    "csel", "csinc", "csinv", "csneg", "cset", "csetm", "cinc", "cinv", "cneg",
    "ccmp", "ccmn", "adc", "adcs", "sbc", "sbcs",
}


def u16_at(img: Image, va: int) -> int:
    return struct.unpack("<H", img.read(va, 2))[0]


def cstr_at(img: Image, va: int, max_len: int = 32) -> str:
    return img.read(va, max_len).split(b"\x00", 1)[0].decode("ascii", errors="replace")


def disasm_lines(img: Image, start_va: int, length: int) -> list[tuple[int, int, str]]:
    """Disassemble [start_va, start_va+length) via ELF64 ET_EXEC + llvm-objdump-21."""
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
    phdr = struct.pack(
        "<IIQQQQQQ", 1, 5, text_off, start_va, start_va, len(code), len(code), 4096
    )
    sh0 = bytes(shdr_sz)
    sh_text = struct.pack("<IIQQQQIIQQ", 1, 1, 6, start_va, text_off, len(code), 0, 0, 4, 0)
    sh_str = struct.pack("<IIQQQQIIQQ", 7, 3, 0, 0, shstr_off, len(shstrtab), 0, 0, 1, 0)
    elf = (
        ehdr
        + phdr
        + code
        + shstrtab
        + bytes(shdr_off - (shstr_off + len(shstrtab)))
        + sh0
        + sh_text
        + sh_str
    )
    with tempfile.NamedTemporaryFile(suffix=".elf") as tf:
        tf.write(elf)
        tf.flush()
        out = subprocess.check_output(["llvm-objdump-21", "-d", tf.name], text=True)
    res: list[tuple[int, int, str]] = []
    for ln in out.splitlines():
        m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", ln)
        if m:
            res.append((int(m.group(1), 16), int(m.group(2), 16), m.group(3).strip()))
    return res


def find_direct_branches(raw: bytes, targets: set[int]) -> dict[int, list[tuple[int, str]]]:
    res: dict[int, list[tuple[int, str]]] = {t: [] for t in targets}
    insns = struct.unpack_from(f"<{DATA_OFFSET // 4}I", raw, 0)
    for i, insn in enumerate(insns):
        if (insn & 0x7C000000) == 0x14000000:
            imm26 = insn & 0x03FFFFFF
            if imm26 & 0x02000000:
                imm26 -= 0x04000000
            va = BASE + (i << 2)
            tgt = va + (imm26 << 2)
            if tgt in targets:
                res[tgt].append((va, "BL" if (insn & 0x80000000) else "B"))
    return res


def check_internal_branch_targets(
    img: Image, center: int, watch: set[int], radius: int = 0x400
) -> list[tuple[int, int]]:
    hits: list[tuple[int, int]] = []
    for va in range(center - radius, center + radius, 4):
        insn = img.u32(va)
        tgt = None
        if (insn & 0x7C000000) == 0x14000000:
            imm = insn & 0x03FFFFFF
            if imm & 0x02000000:
                imm -= 0x04000000
            tgt = va + (imm << 2)
        elif (insn & 0xFF000010) == 0x54000000 or (insn & 0x7E000000) == 0x34000000:
            imm = (insn >> 5) & 0x7FFFF
            if imm & 0x40000:
                imm -= 0x80000
            tgt = va + (imm << 2)
        elif (insn & 0x7E000000) == 0x36000000:
            imm = (insn >> 5) & 0x3FFF
            if imm & 0x2000:
                imm -= 0x4000
            tgt = va + (imm << 2)
        if tgt in watch:
            hits.append((va, tgt))
    return hits


def check_bl(img: Image, call_va: int, target_va: int, desc: str) -> None:
    require(
        img.read(call_va, 4) == branch(call_va, target_va, link=True),
        f"BL mismatch at {call_va:#x} -> {target_va:#x} ({desc})",
    )


def check_b(img: Image, call_va: int, target_va: int, desc: str) -> None:
    require(
        img.read(call_va, 4) == branch(call_va, target_va, link=False),
        f"B mismatch at {call_va:#x} -> {target_va:#x} ({desc})",
    )


def check_word(img: Image, va: int, word: int, desc: str) -> None:
    got = img.u32(va)
    require(got == word, f"Insn word mismatch at {va:#x} ({desc}): got {got:#010x} != {word:#010x}")


# ---------------------------------------------------------------------------
# 1. SDHC [vol+0x28] DMA sync static closure
# ---------------------------------------------------------------------------


def verify_sdhc_dma_sync(img: Image, raw: bytes) -> None:
    print("=== 1. SDHC [vol+0x28] DMA Synchronization Static Closure ===")

    # 1a. Indirect write call site at 0x408D1F48
    check_word(img, 0x408D1F8C, 0xF9401509, "ldr x9, [x8, #0x28]")
    check_word(img, 0x408D1F90, 0xF9400100, "ldr x0, [x8]")
    check_word(img, 0x408D1F94, 0xD63F0120, "blr x9")

    # 1b. Static driver descriptor table at 0x41F1CA08 (returned by 0x402E76B0)
    sd_name = cstr_at(img, img.u64(0x41F1CA08))
    xqd_name = cstr_at(img, img.u64(0x41F1CA38))
    require(sd_name == "SD" and xqd_name == "XQD", f"Unexpected drivers: {sd_name!r}, {xqd_name!r}")
    require(img.u64(0x41F1CA68) == 0, "Expected NULL terminator at 0x41F1CA68")
    sd_fns = [img.u64(0x41F1CA08 + o) for o in range(8, 0x30, 8)]
    require(
        sd_fns == [0x402E96EC, 0x402E92E4, 0x402E8D9C, 0x402E9780, 0x402E99EC],
        f"Unexpected SD driver fns: {[hex(x) for x in sd_fns]}",
    )

    # 1c. Mount & volume registration chain -> [0x0A04C59740 + vol*0xE0 + 0x28] = 0x402E99EC
    check_bl(img, 0x402E3ABC, 0x402E76C4, "boot register block drivers")
    check_bl(img, 0x402E76D8, 0x402E76B0, "get driver table 0x41F1CA08")
    check_bl(img, 0x40326854, 0x402E7840, "open SD slot & fetch vtable")
    check_bl(img, 0x403268B8, 0x402E3DE8, "VFS mount IPC (primary)")
    check_bl(img, 0x403268F0, 0x402E3DE8, "VFS mount IPC (retry)")
    check_bl(img, 0x402E2F4C, 0x402E695C, "VFS server op=2 -> FAT mount wrapper")
    check_bl(img, 0x402E6998, 0x408D0AB8, "FAT mount locked -> FAT mount")
    check_bl(img, 0x408D0B30, 0x408CFAC4, "FAT mount -> volume slot registration")
    # 0x408CFB90 stores vt[2] (0x402E99EC) at [vol + 0x28]
    check_word(img, 0x408CFB90, 0xA902FD28, "stp x8, xzr, [x9, #0x28]")

    # Verify 0x40327318 (third caller of 0x402E3DE8) has 0 direct callers
    cs = find_direct_branches(raw, {0x402E3DE8, 0x40327318, 0x408CFAC4})
    require(
        sorted(v for v, _ in cs[0x402E3DE8]) == [0x403268B8, 0x403268F0, 0x4032738C],
        f"Unexpected 0x402E3DE8 callers: {cs[0x402E3DE8]}",
    )
    require(len(cs[0x40327318]) == 0, f"Unexpected callers of 0x40327318: {cs[0x40327318]}")
    require(
        sorted(v for v, _ in cs[0x408CFAC4]) == [0x408CED7C, 0x408D0B30],
        f"Unexpected 0x408CFAC4 callers: {cs[0x408CFAC4]}",
    )

    # 1d. Registered SD block write 0x402E99EC -> 0x402E9AB8 -> Controller A (0x402AB01C) & B (0x40291E10)
    check_bl(img, 0x402E9A40, 0x402E92BC, "SD write acquire lock")
    check_bl(img, 0x402E9A64, 0x402E9AB8, "SD write dispatch")
    check_bl(img, 0x402E9A74, 0x402E92D0, "SD write release lock")
    check_bl(img, 0x402E9AF0, 0x402AB01C, "Path A (slot_type==1) SDHC write")
    check_bl(img, 0x402E9B18, 0x40291E10, "Path B (slot_type==0) SDHC write")

    # Path A (0x402AB01C): D-cache clean + synchronous RTOS twai_flg (0x40D30FE8) wait for DMA/TC
    check_bl(img, 0x402AB448, 0x40D30B3C, "Path A UHS-II dcache_clean")
    check_bl(img, 0x402AB460, 0x402AC440, "Path A UHS-II transfer")
    check_bl(img, 0x402AC53C, 0x40D30F4C, "Path A UHS-II clr_flg")
    check_bl(img, 0x402AC730, 0x40D30FE8, "Path A UHS-II twai_flg (10000 ms)")
    check_bl(img, 0x402AC770, 0x40D30FE8, "Path A UHS-II twai_flg loop")
    check_bl(img, 0x402AB550, 0x40D30B3C, "Path A UHS-I dcache_clean")
    check_bl(img, 0x402AB570, 0x402AD0F4, "Path A UHS-I CMD25 transfer")
    check_bl(img, 0x402AD208, 0x40D30F4C, "Path A UHS-I clr_flg")
    check_bl(img, 0x402AD384, 0x40D30FE8, "Path A UHS-I twai_flg (CMD+TC)")

    # Path B (0x40291E10): Sub-mode B1 (UHS-II MMIO 0x17828000) & Sub-mode B2 (UHS-I MMIO 0x17820000)
    check_bl(img, 0x40291F94, 0x402A13F8, "Path B1 UHS-II write")
    check_bl(img, 0x402A15D4, 0x40D30B3C, "Path B1 dcache_clean")
    check_bl(img, 0x402A16B4, 0x402A1EC8, "Path B1 wait transfer complete")
    check_bl(img, 0x402A1FAC, 0x402A43AC, "Path B1 wait TC + disable IRQ")
    check_bl(img, 0x402A43D4, 0x4029E5C4, "Path B1 sync TC wait loop (0x17828230 / 0x0A02E5E980)")
    check_bl(img, 0x4029E79C, 0x40D328D0, "Path B1 1ms yield during wait")

    check_bl(img, 0x40291FC4, 0x40298618, "Path B2 UHS-I write")
    check_bl(img, 0x40298850, 0x40D30B3C, "Path B2 dcache_clean")
    check_bl(img, 0x402988E8, 0x40298C84, "Path B2 CMD25 issue + wait")
    check_bl(img, 0x40298E2C, 0x40294970, "Path B2 wait data transfer complete")
    check_bl(img, 0x40294B04, 0x40294F3C, "Path B2 wait SDHCI TC bit 0x2")
    check_bl(img, 0x40294F50, 0x402934B8, "Path B2 sync TC wait loop (0x17820030 / 0x0A02E5E980)")
    check_bl(img, 0x40294FB4, 0x40294E00, "Path B2 mask/clear SDHCI IRQs")
    check_bl(img, 0x4029366C, 0x40D328D0, "Path B2 1ms yield during wait")

    print("  [PASS] Registered [vol+0x28] = 0x402E99EC (SD) -> 0x402E9AB8 ->")
    print("         Path A 0x402AB01C (UHS-II 0x402AC440 / UHS-I 0x402AD0F4: twai_flg 0x40D30FE8)")
    print("         Path B 0x40291E10 (B1 UHS-II 0x4029E5C4 @ 0x17828000 / B2 UHS-I 0x402934B8 @ 0x17820000)")
    print("         ALL SDHC block-write paths synchronously wait for hardware DMA/Transfer Complete before return.")


# ---------------------------------------------------------------------------
# 2. Upper DAG scheduler handling of PID 0x35 / PID 0x36 timeout rc=1
# ---------------------------------------------------------------------------


def verify_scheduler_timeout_handling(img: Image) -> None:
    print("\n=== 2. Upper Scheduler (0x40D1A038) Handling of PID 0x35/0x36 Timeout (rc=1) ===")

    # Verify Stage 8 (PID 0x35) and Stage 23 (PID 0x36) action entries in both tables
    for tname, tbase in (("Normal", 0x0A02BE4FD0), ("TDEC", 0x0A02BE8518)):
        d8 = img.u64(tbase + 8 * 8)
        a8 = img.u64(d8 + 0x28)
        require(img.u64(a8 + 0x00) == 1 and img.u64(a8 + 0x10) == 0x40E7E870, f"{tname} Stage 8[0]")
        require(img.u64(a8 + 0x18) == 0 and img.u64(a8 + 0x28) == 0x40E7E9D0, f"{tname} Stage 8[1]")

        d23 = img.u64(tbase + 23 * 8)
        a23 = img.u64(d23 + 0x28)
        require(img.u64(a23 + 0x00) == 1 and img.u64(a23 + 0x10) == 0x40E7EEA8, f"{tname} Stage 23[0]")
        require(img.u64(a23 + 0x18) == 0 and img.u64(a23 + 0x28) == 0x40E7F008, f"{tname} Stage 23[1]")

    # Verify PIDs and 1000 ms timeout returning 1
    check_word(img, 0x40E7E8F4, 0x528006B5, "Stage 8 mov w21, #0x35")
    check_word(img, 0x40E7E8FC, 0x52807D17, "Stage 8 mov w23, #1000")
    check_bl(img, 0x40E7E9B0, 0x40D30FE8, "Stage 8 twai_flg(0x80000020, 1000)")
    check_word(img, 0x40E7E9B8, 0x320003F3, "Stage 8 timeout -> w19 = 1")

    check_word(img, 0x40E7EF0C, 0x528006D5, "Stage 23 mov w21, #0x36 (Group 2 uses PID 0x36!)")
    check_word(img, 0x40E7EF14, 0x52807D17, "Stage 23 mov w23, #1000")
    check_bl(img, 0x40E7EFC8, 0x40D30FE8, "Stage 23 twai_flg(0x80000040, 1000)")
    check_word(img, 0x40E7EFD0, 0x320003F3, "Stage 23 timeout -> w19 = 1")

    # Verify DAG stage executor 0x40D1A038..0x40D1A1D0
    check_word(img, 0x40D1A0EC, 0xD63F0100, "DAG exec blr x8 (call action[k].fn_va(J))")
    check_word(img, 0x40D1A0F0, 0x34000180, "cbz w0, 0x40D1A120 (rc=0 -> advance k+1)")
    check_word(img, 0x40D1A0F4, 0x7100081F, "cmp w0, #2")
    check_word(img, 0x40D1A0F8, 0x54000340, "b.eq 0x40D1A160 (rc=2 -> restart action 0)")
    check_word(img, 0x40D1A10C, 0x7100055F, "cmp w10, #1 (action[k].flag == 1?)")
    check_word(img, 0x40D1A110, 0x54FFFE81, "b.ne 0x40D1A0E0 (flag!=1 -> immediate retry)")
    check_word(img, 0x40D1A114, 0x3955A30A, "ldrb w10, [x24, #0x568] (pipeline pause flag)")
    check_word(img, 0x40D1A118, 0x34FFFE4A, "cbz w10, 0x40D1A0E0 (not paused -> immediate retry!)")
    check_b(img, 0x40D1A11C, 0x40D1A158, "paused -> w25=3 -> suspend callback")
    check_bl(img, 0x40D191B8, 0x40D1A1DC, "register suspend callback 0x40D191C8 -> [0x0A0331C5A8]")

    print("  [PASS] DAG executor 0x40D1A038: rc=0 advances, rc=2 restarts stage, rc=1 RETRIES")
    print("         immediately (0x40D1A118 -> 0x40D1A0E0) while [pipeline_ctx+0x568]==0.")
    print("         Timeout does NOT abort frame or call 0x40E7190C; pause ([+0x568]=1) suspends via 0x40D191C8.")
    print("         Note: Stage 8 uses PID 0x35 (8 blocks); Stage 23 (Group 2) uses PID 0x36 (no pool contention with G1).")


# ---------------------------------------------------------------------------
# 3. Exact ROM Instruction, Register & ABI Audit for P1..P6 and Helpers
# ---------------------------------------------------------------------------


def audit_callee_abi(img: Image, name: str, va: int) -> None:
    lines = disasm_lines(img, va, 0x180)
    if lines and lines[0][2].startswith("b\t"):
        tgt = int(lines[0][2].split()[1], 16)
        lines = disasm_lines(img, tgt, 0x180)
        va = tgt
    frame = 0
    written: set[str] = set()
    for a, _, txt in lines:
        parts = txt.split(None, 1)
        mn = parts[0]
        ops = [o.strip() for o in parts[1].split(",")] if len(parts) > 1 else []
        if mn == "sub" and len(ops) >= 3 and ops[0] == "sp" and ops[1] == "sp":
            frame += int(ops[2].lstrip("#"), 0)
        elif mn in ("stp", "str") and "[sp, #-" in txt and "]!" in txt:
            m = re.search(r"#-(0x[0-9a-f]+|\d+)", txt)
            if m:
                frame += int(m.group(1), 0)
        if mn in ("ldr", "ldp", "ldrh", "ldrb", "ldrsw") and "[sp" in txt and frame > 0:
            m = re.search(r"\[sp,\s*#(0x[0-9a-f]+|\d+)\]", txt)
            off = int(m.group(1), 0) if m else 0
            require(off < frame, f"Stack-arg read in {name} @ {a:#x}: {txt} (frame={frame:#x})")
        src_str = (
            ",".join(ops[1:])
            if mn not in ("str", "stp", "strb", "strh", "cbz", "cbnz", "tbz", "tbnz", "cmp", "cmn", "tst")
            else txt
        )
        for r in FP_ARG_RE.findall(src_str):
            require(r[1:] in written, f"FP-arg RBW in {name} @ {a:#x}: {txt}")
        if X8_RE.search(src_str):
            require("x8" in written, f"x8 RBW in {name} @ {a:#x}: {txt}")
        if ops and mn not in (
            "str", "stp", "strb", "strh", "cbz", "cbnz", "tbz", "tbnz",
            "cmp", "cmn", "tst", "b", "bl", "blr", "br", "ret",
        ):
            dst = ops[0]
            if dst in ("x8", "w8"):
                written.add("x8")
            m = FP_ARG_RE.match(dst)
            if m:
                written.add(m.group(1)[1:])
        if mn in ("ret", "b", "bl", "blr", "br", "cbz", "cbnz", "tbz", "tbnz") or mn.startswith("b."):
            break


def check_post_call_nzcv_dead(img: Image, after_va: int, name: str) -> None:
    """Confirm no conditional instruction consumes NZCV before a flag-setting insn or branch."""
    for a, _, txt in disasm_lines(img, after_va, 0x40):
        mn = txt.split()[0]
        require(mn not in COND_MNEMONICS, f"Post-site NZCV read at {a:#x} ({name}): {txt}")
        if mn in ("cmp", "cmn", "tst", "adds", "subs", "ands", "bl", "blr", "b", "br", "ret", "cbz", "cbnz", "tbz", "tbnz"):
            return


def verify_p1_to_p6_and_helpers(img: Image) -> None:
    print("\n=== 3. Exact ROM Instruction, Register & ABI Audit for P1..P6 + Helpers ===")

    # P1 (tdec_e_rel, b_cond_skip)
    check_word(img, 0x40E765D4, 0xF972B268, "P1 ldr x8, [x19, #0x6560]")
    check_word(img, 0x40E765D8, 0xB5000088, "P1 cbnz x8, 0x40E765E8")
    check_word(img, 0x40E765DC, 0xF94362E0, "P1 patch site: ldr x0, [x23, #0x6c0] (position-independent)")
    check_bl(img, 0x40E765E0, 0x41026488, "P1 fallthrough: bl 0x41026488")
    check_word(img, 0x40E765E0, 0x9406BFAA, "P1 bl 0x41026488 raw word")
    check_word(img, 0x40E765E4, 0xF90362FF, "P1 str xzr, [x23, #0x6c0]")
    check_word(img, 0x40E765E8, 0x910003E0, "P1 skip target: mov x0, sp (x0 dead)")
    check_bl(img, 0x40E765EC, 0x40C7CBDC, "P1 post-skip bl (all caller-saved/NZCV dead)")
    p1_br = check_internal_branch_targets(img, 0x40E765DC, {0x40E765DC, 0x40E765E0, 0x40E765E4, 0x40E765E8})
    require(p1_br == [(0x40E765D8, 0x40E765E8)], f"Unexpected P1 internal branch targets: {p1_br}")
    check_post_call_nzcv_dead(img, 0x40E765E8, "P1 skip target")

    # P5 (frame_dtor_e, b_cond_skip)
    check_word(img, 0x40E719E4, 0xB4000060, "P5 predecessor cbz x0, 0x40E719F0")
    check_word(img, 0x40E719F0, 0xF9436260, "P5 Option-A patch site: ldr x0, [x19, #0x6c0] (position-independent)")
    check_word(img, 0x40E719F4, 0xB4000060, "P5 cbz x0, 0x40E71A00 (PC-relative: DO NOT relocate verbatim)")
    check_bl(img, 0x40E719F8, 0x41026488, "P5 Option-B bl site: bl 0x41026488")
    check_word(img, 0x40E719F8, 0x9406D2A4, "P5 bl 0x41026488 raw word")
    check_word(img, 0x40E719FC, 0xF903627F, "P5 str xzr, [x19, #0x6c0]")
    check_word(img, 0x40E71A00, 0xF941FA60, "P5 skip target: ldr x0, [x19, #0x3f0] (x0 dead)")
    check_word(img, 0x40E71A04, 0xB4000060, "P5 post-skip cbz x0, 0x40E71A10 (NZCV dead)")
    p5_br = check_internal_branch_targets(
        img, 0x40E719F4, {0x40E719F0, 0x40E719F4, 0x40E719F8, 0x40E719FC, 0x40E71A00}
    )
    require(
        p5_br == [(0x40E719E4, 0x40E719F0), (0x40E719F4, 0x40E71A00)],
        f"Unexpected P5 internal branch targets: {p5_br}",
    )
    check_post_call_nzcv_dead(img, 0x40E71A00, "P5 skip target")

    # P2, P3a/b, P4a/b, P6a, P6b_1/2 BL sites
    bl_sites = [
        ("P2 still_reserve",      0x40F66554, 0x97FFC46F, 0x40F57710, "fw_still_reserve"),
        ("P3a file_prep G1",      0x40E7EAE0, 0x97E157B9, 0x406D49C4, "fw_file_prep"),
        ("P3b file_prep G2",      0x40E7F104, 0x97E15630, 0x406D49C4, "fw_file_prep"),
        ("P4a file_write G1",     0x40E70CA0, 0x97E18F4A, 0x406D49C8, "fw_file_write"),
        ("P4b file_write G2",     0x40E70E84, 0x97E18ED1, 0x406D49C8, "fw_file_write"),
        ("P6a fe_be_handoff",     0x40F431B8, 0x9403BAC0, 0x41031CB8, "fw_fe_be_handoff"),
        ("P6b_1 precap_submit 0", 0x40F436CC, 0x94008B39, 0x40F663B0, "fw_precap_submit"),
        ("P6b_2 precap_submit 1", 0x40F43774, 0x94008B0F, 0x40F663B0, "fw_precap_submit"),
    ]
    audited_callees: set[int] = set()
    for label, call_va, raw_word, callee_va, sym in bl_sites:
        check_word(img, call_va, raw_word, label)
        check_bl(img, call_va, callee_va, label)
        check_post_call_nzcv_dead(img, call_va + 4, label)
        if callee_va not in audited_callees:
            audit_callee_abi(img, sym, callee_va)
            audited_callees.add(callee_va)

    # Firmware helper entrypoints & ABI checks
    check_b(img, 0x403F8D44, 0x410B1258, "fw_prop_get -> 0x410B1258")
    check_b(img, 0x410B1284, 0x40FE72AC, "0x410B1258 -> 0x40FE72AC (prop_get_u32)")
    check_bl(img, 0x40FE72B4, 0x40FE9B64, "0x40FE72AC -> 0x40FE9B64(prop_id, &out)")
    # Confirm 0x40FE7318 is a 3-arg batch getter (ldr w0, [x21], #4 in loop over w19=w2)
    check_word(img, 0x40FE7324, 0x2A0203F3, "0x40FE7318 mov w19, w2 (count)")
    check_word(img, 0x40FE7338, 0xB84046A0, "0x40FE7318 ldr w0, [x21], #4 (array ptr!)")
    check_bl(img, 0x40FE7340, 0x40FE9B64, "0x40FE7318 -> 0x40FE9B64")

    # Verify prop table 0x43EA1D00 + 0x43E85920 direct RAM VA for 0x06000502 et al.
    expected_props = {
        0x06000502: (9, 0x0A03E9CFF8),
        0x06000503: (9, 0x0A03E9CFFC),
        0x06000504: (9, 0x0A03E9D000),
        0x07000501: (9, 0x0A03E9CFF4),
        0x0000201A: (9, 0x0A03EB4B28),
        0x00002019: (9, 0x0A03EB4B24),
        0x0000201C: (9, 0x0A03EB4B30),
        0x00002024: (9, 0x0A03EB4B5C),
        0x00002026: (9, 0x0A03EB4B64),
    }
    require(img.u64(0x0A02BB3188 + 9 * 8) == 0x40FE9C08, "Type 9 must be u32 load")
    for pid, (exp_t, exp_va) in expected_props.items():
        bank = (pid >> 8) & 0xFF
        idx = pid & 0xFF
        be = 0x43EA1D00 + bank * 0x30
        base_idx = u16_at(img, be + 0x18)
        pe = 0x43E85920 + (base_idx + idx) * 0x18
        got_t = img.u32(pe)
        got_va = img.u64(pe + 8)
        require(
            (got_t, got_va) == (exp_t, exp_va),
            f"Prop {pid:#x} mismatch: got ({got_t}, {got_va:#x}) != ({exp_t}, {exp_va:#x})",
        )

    # Verify helper callees
    check_b(img, 0x41026488, 0x4101F65C, "fw_he_strip_free -> 0x4101F65C")
    check_b(img, 0x41025734, 0x40CDD378, "fw_imb_pool_free_query -> 0x40CDD378")
    check_b(img, 0x41025778, 0x40CDD4C0, "fw_imb_pool_total_query -> 0x40CDD4C0")
    check_word(img, 0x41032394, 0x7100091F, "fw_calc_crop_area cmp w8, #2")
    check_word(img, 0x410324A0, 0xD65F03C0, "fw_calc_crop_area ret (void)")
    for sym, va in (
        ("fw_he_strip_free", 0x41026488),
        ("fw_imb_pool_free_query", 0x41025700),
        ("fw_imb_pool_total_query", 0x41025744),
        ("fw_calc_crop_area", 0x41032324),
    ):
        audit_callee_abi(img, sym, va)

    print("  [PASS] All P1..P6 hook sites (10 physical VAs), raw words, branch targets,")
    print("         register liveness, callee ABIs (0 stack/FP/x8/NZCV hazards),")
    print("         property RAM mappings (0x06000502 -> 0x0A03E9CFF8 u32), and helper signatures verified.")


# ---------------------------------------------------------------------------
# 4. Unicorn 2.1.4 Slices (DX CropArea + Y layout + Scheduler rc=1 + P1/P5 skip)
# ---------------------------------------------------------------------------


def emulate_slices(img: Image) -> None:
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("Optional --emulate requires unicorn==2.1.4") from exc

    print("\n=== 4. Unicorn 2.1.4 Emulation Slices ===")
    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)

    text_size = (DATA_OFFSET + 4095) & ~4095
    cpu.mem_map(BASE, text_size, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
    cpu.mem_write(BASE, bytes(img.original[:DATA_OFFSET]))
    cpu.mem_map(DATA_VA, (DATA_BYTES + 4095) & ~4095, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_write(DATA_VA, bytes(img.original[DATA_OFFSET : DATA_OFFSET + DATA_BYTES]))
    bss_start = (DATA_VA + DATA_BYTES + 4095) & ~4095
    cpu.mem_map(bss_start, 0xA05000000 - bss_start, uc.UC_PROT_READ | uc.UC_PROT_WRITE)

    scratch = 0x10000000
    cpu.mem_map(scratch, 0x400000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    stop = 0x40000000

    def put(va: int, val: int, n: int = 4) -> None:
        cpu.mem_write(va, val.to_bytes(n, "little"))

    def get(va: int, n: int = 4) -> int:
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(
        start: int,
        *args: int,
        end: int = stop,
        saved: dict[int, int] | None = None,
        count: int = 5_000_000,
    ) -> int:
        cpu.reg_write(reg.UC_ARM64_REG_SP, scratch + 0x3F0000)
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        for i, val in {**dict(enumerate(args)), **(saved or {})}.items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, val)
        cpu.emu_start(start, end, count=count)
        pc = cpu.reg_read(reg.UC_ARM64_REG_PC)
        require(pc == end, f"Slice at {start:#x} stopped at {pc:#x} != {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    def make_stub(ret_val: int | None):
        def fn(m, addr, sz, ud):
            if ret_val is not None:
                m.reg_write(reg.UC_ARM64_REG_X0, ret_val)
            m.reg_write(reg.UC_ARM64_REG_PC, m.reg_read(reg.UC_ARM64_REG_LR))
        return fn

    for va in (0x40D30BC4, 0x40D30C4C, 0x40D318E4, 0x40D74230, 0x40FE72AC, 0x40FE7318, 0x40FE7390, 0x40FE8B4C):
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(0), begin=va, end=va)
    for va in (0x40D318F8, 0x40D3191C):
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(1), begin=va, end=va)
    cpu.hook_add(uc.UC_HOOK_CODE, make_stub(None), begin=0x411572FC, end=0x411572FC)

    M = scratch + 0x10000
    Y = scratch + 0x20000
    block = scratch + 0x40000
    put(0xA0408F0B8, block, 8)
    put(block + 0x198, block + 0x400, 8)
    put(block + 0x1A0, block + 0x500, 8)
    put(block + 0x408, 0)
    put(block + 0x508, 0)
    put(block, 0x20000000, 8)

    # --- Slice A: DX (M+0x26C=1) & FX (M+0x26C=0) 0x41032324 CropArea ---
    print("  --- Slice A: 0x41032324 CropArea (DX vs FX, mode=3 vs 0) ---")
    crop_cases = [
        ("FX", 0, 3, (6064, 4040, 6064, 4040, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0)),
        ("FX", 0, 0, (6064, 4040, 6064, 4040, 0, 0, 3032, 2020, 8, 4, 6056, 4036, 0, 0), (8, 4, 6048, 4032)),
        ("DX", 1, 3, (6064, 4040, 4000, 2672, 1032, 684, 0, 0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0)),
        ("DX", 1, 0, (6064, 4040, 4000, 2672, 1032, 684, 2000, 1336, 8, 8, 3992, 2664, 0, 0), (8, 8, 3984, 2656)),
    ]
    for label, area, mode, exp_raw, exp_mn in crop_cases:
        cpu.mem_write(M, bytes(0x3000))
        put(M + 0x26C, area)
        put(M + 0x28C, 0)
        put(M + 0x290, 1)
        put(M + 0x294, mode)
        put(M + 0x298, 0)
        put(M + 0x29C, 0)
        put(M + 0x2A4, 4)
        put(M + 0x2A8, 1)
        run(0x41032324, M + 0x26C, M + 0x270)
        raw_u16 = struct.unpack("<14H", cpu.mem_read(M + 0x270, 28))
        require(raw_u16 == exp_raw, f"{label} mode={mode} raw crop mismatch: {raw_u16} != {exp_raw}")
        x, y, rx, by = raw_u16[8:12]
        mn_crop = (x, y, rx - x, by - y) if (rx > x and by > y) else (0, 0, 0, 0)
        require(mn_crop == exp_mn, f"{label} mode={mode} MN0045 mismatch: {mn_crop} != {exp_mn}")
        print(f"    {label} mode={mode}: M+0x280..287={(x, y, rx, by)} -> MN 0x0045 CropArea={mn_crop}")

    # --- Slice B: DX (M+0x26C=1) + M+0x290=1 (Normal) PID 0x3E budget & Y layout ---
    print("  --- Slice B: DX 0x410206D8 budget & 0x41020CDC preview layout (M+0x290=1 Normal) ---")
    y_cases = [
        ("DX cat=3 mode=3", 3, 1, 3, 4_128_256, 1, {
            0x38: (1, 3984, 2656, 0x0, 3_452_928),
            0xA0: (1, 640, 424, 0x34B000, 88_576),
            0xC0: (1, 1620, 1080, 0x360A00, 572_928),
            0xE0: (1, 160, 120, 0x3EC800, 13_824),
        }),
        ("DX cat=3 mode=0", 3, 1, 0, 11_209_728, 3, {
            0x38: (1, 3984, 2656, 0x0, 3_452_928),
            0xA0: (1, 640, 424, 0x720200, 88_576),
            0xC0: (1, 1620, 1080, 0x735C00, 572_928),
            0xE0: (1, 160, 120, 0xAAD600, 13_824),
        }),
        ("DX cat=0 mode=0", 0, 1, 0, 11_209_728, 3, {
            0x38: (1, 3984, 2656, 0x0, 3_452_928),
            0xA0: (1, 640, 424, 0x720200, 88_576),
            0xC0: (1, 1620, 1080, 0x735C00, 572_928),
            0xE0: (1, 160, 120, 0xAAD600, 13_824),
        }),
    ]
    for label, cat, area, mode, exp_b, exp_u, exp_descs in y_cases:
        cpu.mem_write(M, bytes(0x3000))
        put(M + 0x0, cat)
        put(M + 0x26C, area)
        put(M + 0x28C, 0)
        put(M + 0x290, 1)
        put(M + 0x294, mode)
        put(M + 0x298, 0)
        put(M + 0x29C, 0)
        put(M + 0x2A0, 0)
        put(M + 0x2A4, 4)
        put(M + 0x2A8, 1)
        put(M + 0x2FC, 0)
        budget = run(0x410206D8, M, M + 0x26C, 0)
        units = (budget + 0x41A000 - 1) // 0x41A000
        require((budget, units) == (exp_b, exp_u), f"{label} budget mismatch: {(budget, units)}")
        cpu.mem_write(Y, bytes(0x1000))
        put(Y + 0x8, block, 8)
        run(0x41020CDC, end=0x4102139C, saved={19: M, 20: Y})
        for off, exp in exp_descs.items():
            f0, w, h, ptr = struct.unpack("<IHHQ", cpu.mem_read(Y + off, 16))
            cap = get(Y + off - 8)
            got = (f0, w, h, ptr - 0x20000000, cap)
            require(got == exp, f"{label} Y+{off:#x} mismatch: {got} != {exp}")
        if cat == 0 and mode == 0:
            f0, f4, w, h, ptr = struct.unpack("<IIHH4xQ", cpu.mem_read(Y + 0x58, 24))
            cap = get(Y + 0x50)
            require(
                (f0, f4, w, h, ptr - 0x20000000, cap) == (3, 5, 4000, 2672, 0x34B000, 4_018_688),
                f"{label} Y+0x58 RAW mismatch",
            )
        print(f"    {label}: PID 0x3E={budget} B ({units}u), Y+0x38/A0/C0/E0 offsets verified.")

    # --- Slice C: DAG Scheduler 0x40D1A038 rc=1 retry vs suspend ---
    print("  --- Slice C: DAG scheduler 0x40D1A038 rc=1 retry & pause-suspend ---")
    stub_act = 0x40D1B800  # unused address within mapped .text for code hook interception
    stub_done = 0x40D1B804
    stub_susp = 0x40D1B808
    sched_state = {"calls": 0, "seq": [], "set_pause_on_call": -1, "done_hit": 0, "susp_hit": 0}

    def h_act(m, addr, sz, ud):
        idx = sched_state["calls"]
        sched_state["calls"] += 1
        if idx == sched_state["set_pause_on_call"]:
            put(s_pipe + 0x568, 1, 1)
        rc = sched_state["seq"][idx] if idx < len(sched_state["seq"]) else 0
        m.reg_write(reg.UC_ARM64_REG_X0, rc)
        m.reg_write(reg.UC_ARM64_REG_PC, m.reg_read(reg.UC_ARM64_REG_LR))

    def h_done(m, addr, sz, ud):
        sched_state["done_hit"] += 1
        m.reg_write(reg.UC_ARM64_REG_PC, stop)

    def h_susp(m, addr, sz, ud):
        sched_state["susp_hit"] += 1
        m.reg_write(reg.UC_ARM64_REG_PC, stop)

    h1 = cpu.hook_add(uc.UC_HOOK_CODE, h_act, begin=stub_act, end=stub_act)
    h2 = cpu.hook_add(uc.UC_HOOK_CODE, h_done, begin=stub_done, end=stub_done)
    h3 = cpu.hook_add(uc.UC_HOOK_CODE, h_susp, begin=stub_susp, end=stub_susp)

    s_ctx = scratch + 0x50000
    s_msg = scratch + 0x51000
    s_st = scratch + 0x52000
    s_j = scratch + 0x53000
    s_pipe = scratch + 0x54000
    s_acts = scratch + 0x55000

    for mode_name, init_pause, set_pause_call, seq, exp_calls, exp_done, exp_susp in (
        ("timeout_retry_then_ok",         0, -1, [1, 1, 0], 3, 1, 0),
        ("pause_during_wait_suspends",    0,  0, [1],       1, 0, 1),
        ("pre_paused_skips_and_suspends", 1, -1, [1],       0, 0, 1),
    ):
        for va in (s_ctx, s_msg, s_st, s_j, s_pipe, s_acts):
            cpu.mem_write(va, bytes(0x600))
        put(s_msg + 0x18, stub_done, 8)
        put(s_msg + 0x20, 0x430E0001, 4)
        put(s_msg + 0x28, s_st, 8)
        put(s_msg + 0x30, s_j, 8)
        put(s_st + 0x00, s_j, 8)
        put(s_st + 0x08, s_acts, 8)
        put(s_st + 0x48, 0, 4)
        put(s_j + 0x08, s_pipe, 8)
        put(s_pipe + 0x568, init_pause, 1)
        # Action 0: flag=1 (like 0x40E7E870), fn=stub_act; Action 1: NULL terminator
        put(s_acts + 0x00, 1, 8)
        put(s_acts + 0x10, stub_act, 8)
        put(0x0A0331C5A8, stub_susp, 8)
        sched_state.update({
            "calls": 0, "seq": seq, "set_pause_on_call": set_pause_call,
            "done_hit": 0, "susp_hit": 0,
        })
        run(0x40D1A038, s_ctx, s_msg, end=stop)
        require(
            (sched_state["calls"], sched_state["done_hit"], sched_state["susp_hit"])
            == (exp_calls, exp_done, exp_susp),
            f"{mode_name} mismatch: {sched_state}",
        )
        print(f"    {mode_name}: calls={sched_state['calls']}, done={sched_state['done_hit']}, suspend={sched_state['susp_hit']}")
    cpu.hook_del(h1)
    cpu.hook_del(h2)
    cpu.hook_del(h3)

    # --- Slice D: P1 (0x40E765DC) & P5 (0x40E719F0) b_cond_skip dual-path proof ---
    print("  --- Slice D: P1 (0x40E765DC) & P5 (0x40E719F0) b_cond_skip dual-path ---")
    free_calls: list[int] = []

    def h_free(m, addr, sz, ud):
        free_calls.append(m.reg_read(reg.UC_ARM64_REG_X0))
        m.reg_write(reg.UC_ARM64_REG_X0, 1)
        m.reg_write(reg.UC_ARM64_REG_PC, m.reg_read(reg.UC_ARM64_REG_LR))

    hf = cpu.hook_add(uc.UC_HOOK_CODE, h_free, begin=0x41026488, end=0x41026488)
    J_p = scratch + 0x60000
    R_p = scratch + 0x68000
    E_ptr = 0x0850000000

    # P1 fallthrough (0x40E765DC -> 0x40E765E8) vs skip (jump straight to 0x40E765E8)
    put(J_p + 0x6560, 0, 8)
    put(R_p + 0x6C0, E_ptr, 8)
    free_calls.clear()
    run(0x40E765D4, end=0x40E765E8, saved={19: J_p, 23: R_p})
    require(free_calls == [E_ptr] and get(R_p + 0x6C0, 8) == 0, "P1 fallthrough failed")
    # P1 skip: simulate trampoline branching to 0x40E765E8
    put(R_p + 0x6C0, E_ptr, 8)
    free_calls.clear()
    run(0x40E765E8, end=0x40E765EC, saved={19: J_p, 23: R_p})
    require(free_calls == [] and get(R_p + 0x6C0, 8) == E_ptr, "P1 skip failed")
    require(cpu.reg_read(reg.UC_ARM64_REG_X0) == cpu.reg_read(reg.UC_ARM64_REG_SP), "P1 skip x0 overwrite failed")

    # P5 fallthrough (0x40E719F0 -> 0x40E71A00) vs skip (jump straight to 0x40E71A00)
    put(R_p + 0x6C0, E_ptr, 8)
    put(R_p + 0x3F0, 0x12345678, 8)
    free_calls.clear()
    run(0x40E719F0, end=0x40E71A00, saved={19: R_p})
    require(free_calls == [E_ptr] and get(R_p + 0x6C0, 8) == 0, "P5 fallthrough failed")
    put(R_p + 0x6C0, E_ptr, 8)
    free_calls.clear()
    run(0x40E71A00, end=0x40E71A04, saved={19: R_p})
    require(free_calls == [] and get(R_p + 0x6C0, 8) == E_ptr, "P5 skip failed")
    require(cpu.reg_read(reg.UC_ARM64_REG_X0) == 0x12345678, "P5 skip x0 overwrite failed")
    cpu.hook_del(hf)
    print("    P1 & P5 dual-path verified: fallthrough frees E & zeroes [R+0x6C0]; skip preserves [R+0x6C0]==E and overwrites x0.")


def main() -> int:
    ap = argparse.ArgumentParser(description="D0 offline static closure & P1-P6 audit")
    ap.add_argument(
        "--main",
        type=Path,
        default=ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi",
        help="Path to stock Z5 II C1.20 MAIN binary",
    )
    ap.add_argument("--emulate", action="store_true", help="Run Unicorn 2.1.4 instruction slices")
    args = ap.parse_args()

    raw = args.main.read_bytes()[:-2]
    img = Image(bytearray(raw))

    verify_sdhc_dma_sync(img, raw)
    verify_scheduler_timeout_handling(img)
    verify_p1_to_p6_and_helpers(img)
    if args.emulate:
        emulate_slices(img)

    print("\n[D0 static closure PASS]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

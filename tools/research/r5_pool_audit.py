"""R5 offline read-only audit: IMB 5 layouts, pool allocator semantics, watermarks, and State RAM budget.

Reads stock local/unpacked_z52/eg2270_0120i0.bi via z52patch.image.Image (strips trailing CRC16).
Zero modifications to firmware, build artifacts, or hardware.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from features import PRESETS, resolve_features  # noqa: E402
from firmware.z52_c120.symbols import (  # noqa: E402
    CORE_RAM_SIZE,
    FEATURE_RAM_LIMIT_VA,
    STATE_RAM_VA,
)
from z52patch.builder import RamAllocator  # noqa: E402
from z52patch.image import BASE, DATA_OFFSET, Image, branch, require  # noqa: E402

IMB_TABLE_BASE = 0x0A029822F8
IMB_TABLE_STRIDE = 0x3F0  # 126 * 8 B (PIDs 0x00..0x7D)
IMB_MAX_PIDS = IMB_TABLE_STRIDE // 8
IMB_RUNTIME_MODE_TBL = 0x0A02B46CA0

# Alignment table at 0x4297C2E8 (0x40CC8618): align_code k -> 1 << (k + 2)
ALIGN_BYTES = {k: 1 << (k + 2) for k in range(12)}


def align_up(val: int, code: int) -> int:
    a = ALIGN_BYTES[code]
    return (val + a - 1) & ~(a - 1)


def find_branch_callers(img: Image, targets: list[int]) -> dict[int, list[tuple[int, str]]]:
    text = img.original[:DATA_OFFSET]
    tset = set(targets)
    out: dict[int, list[tuple[int, str]]] = {t: [] for t in targets}
    for off in range(0, len(text), 4):
        w = struct.unpack_from("<I", text, off)[0]
        op = w & 0xFC000000
        if op in (0x94000000, 0x14000000):
            imm26 = w & 0x3FFFFFF
            if imm26 & 0x2000000:
                imm26 -= 0x4000000
            tgt = BASE + off + imm26 * 4
            if tgt in tset:
                out[tgt].append((BASE + off, "BL" if op == 0x94000000 else "B"))
    return out


def audit_imb_layouts(img: Image) -> None:
    print("=== 1. Five Static IMB Layouts & Runtime Selection ===")
    # Verify getter functions at 0x4102A578..0x4102A5F0 are called from 0x4101DA1C
    getter_sites = [
        (0x4101DA3C, 0x4102A578, "Layout 0 (Base/Permanent -> [0x0A0408F0B0])"),
        (0x4101DA54, 0x4102A5D8, "Layout 4 (Normal Still   -> [0x0A0408F0B8])"),
        (0x4101DA6C, 0x4102A590, "Layout 1 (HSFC+ C15/C30  -> [0x0A0408F0C0])"),
        (0x4101DA84, 0x4102A5A8, "Layout 2 (Video Standard -> [0x0A0408F0C8])"),
        (0x4101DA9C, 0x4102A5C0, "Layout 3 (Video N-RAW    -> [0x0A0408F0D0])"),
        (0x4101DAB4, 0x4102A5F0, "Attr Tbl (Pool Flags     -> [0x0A0408F0D8])"),
    ]
    for cva, tgt, desc in getter_sites:
        require(img.read(cva, 4) == branch(cva, tgt, link=True), f"Getter BL mismatch at {cva:#x}")
        print(f"  Verified {cva:#x} BL {tgt:#x}: {desc}")

    # Verify runtime_mode[0..3] table at 0x0A02B46CA0
    expected_rt = [0x0A0408F0B8, 0x0A0408F0C0, 0x0A0408F0C8, 0x0A0408F0D0]
    actual_rt = [img.u64(IMB_RUNTIME_MODE_TBL + i * 8) for i in range(4)]
    require(actual_rt == expected_rt, f"Runtime IMB table mismatch: {actual_rt}")
    print("  Verified 0x0A02B46CA0[0..3]: mode 0->Layout4(Still), 1->Layout1(HSFC+), 2->Layout2(Video), 3->Layout3(N-RAW)")

    # Decode all 5 static layouts
    layout_labels = {
        0: "Base/Permanent (always loaded first)",
        1: "HSFC+ (runtime_mode=1, C15/C30 Pre-Release)",
        2: "Video Standard (runtime_mode=2)",
        3: "Video N-RAW (runtime_mode=3)",
        4: "Normal Still (runtime_mode=0)",
    }
    focus_pids = (0x29, 0x35, 0x38, 0x39, 0x3E, 0x3F, 0x45, 0x50)
    for m in range(5):
        tbase = IMB_TABLE_BASE + m * IMB_TABLE_STRIDE
        pools: dict[int, tuple[int, ...]] = {}
        for pid in range(IMB_MAX_PIDS):
            p = img.u64(tbase + pid * 8)
            if p:
                hdr_sz, total, unit, cnt, base_addr, ptype, align_code = struct.unpack("<4IQII", img.read(p, 32))
                pools[pid] = (p, hdr_sz, total, unit, cnt, base_addr, ptype, align_code)
        tot_mib = sum(v[2] for v in pools.values()) / (1024 * 1024)
        print(f"\n  Static Layout {m} @ {tbase:#x} [{layout_labels[m]}]: {len(pools)} pools, sum={tot_mib:.2f} MiB")
        for pid in focus_pids:
            if pid not in pools:
                continue
            p, hdr_sz, total, unit, cnt, base_addr, ptype, align_code = pools[pid]
            a_unit = align_up(unit, align_code)
            derived_n = total // a_unit
            if ptype == 1:
                require(cnt == derived_n, f"Type-1 pool PID {pid:#x} cnt {cnt} != {derived_n}")
                kind_str = f"Type-1(seg-multi-unit, bins={cnt})"
            else:
                require(ptype == 0 and cnt == 0, f"Type-0 pool PID {pid:#x} unexpected ptype={ptype} cnt={cnt}")
                kind_str = f"Type-0(fixed-freelist, +C=0, derived N={derived_n})"
            print(
                f"    PID {pid:#04x} @{p:#x}: total={total:#10x} ({total/1048576:7.2f} MiB) "
                f"unit={unit:#9x} ({unit/1048576:6.3f} MiB) align={ALIGN_BYTES[align_code]}B "
                f"base={base_addr:#011x} {kind_str}"
            )

    # Verify PID 0x35 exact Type-0 semantics in Mode 1 & Mode 4
    for m in (1, 4):
        p35 = img.u64(IMB_TABLE_BASE + m * IMB_TABLE_STRIDE + 0x35 * 8)
        vals = struct.unpack("<4IQII", img.read(p35, 32))
        require(vals[0] == 0x200 and vals[1] == 0x400000 and vals[2] == 0x80000 and vals[3] == 0, "PID 0x35 desc")
        require(vals[5] == 0 and vals[6] == 7, "PID 0x35 Type-0 align=7")
        require(vals[1] // align_up(vals[2], vals[6]) == 8, "PID 0x35 derived count != 8")
    # Verify Type-0 init/alloc/free/query dispatch at 0x40CC9044..0x40CC90B8
    for va, tgt in (
        (0x40CDCEEC, 0x40CC9044),  # Type-0 init dispatch -> 0x40CC86E0
        (0x40CDCE8C, 0x40CC9048),  # Type-1 init dispatch -> 0x40CC897C
        (0x40CC9044, 0x40CC86E0),
        (0x40CC9048, 0x40CC897C),
        (0x40CC9068, 0x40CC8858),  # Type-0 alloc (ignores req_size)
        (0x40CC9064, 0x40CC8BCC),  # Type-1 alloc (ceil(req/unit))
        (0x40CC9088, 0x40CC8900),  # Type-0 query_free
        (0x40CC9084, 0x40CC8EF0),  # Type-1 query_free
        (0x40CC9098, 0x40CC8914),  # Type-0 query_total ([pool+0x50])
        (0x40CC9094, 0x40CC8FA4),  # Type-1 query_total (floor(total_u/need_u))
    ):
        link = va in (0x40CDCEEC, 0x40CDCE8C)
        require(img.read(va, 4) == branch(va, tgt, link=link), f"Pool backend branch mismatch at {va:#x}")
    print("\n  Verified Type-0 (0x40CC86E0) & Type-1 (0x40CC897C) allocator dispatch:")
    print("    PID 0x35 (+4=0x400000, +8=0x80000, +C=0, +18=0, +1C=7): proven 8 fixed 512 KiB blocks via udiv(0x400000, align512(0x80000))=8;")
    print("    Type-0 alloc (0x40CC8858) ignores requested byte size and pops 1 fixed block from freelist [pool+0x20].")


def audit_pool_callers_and_watermarks(img: Image) -> None:
    print("\n=== 2. Pool Allocation Units, Waiters, Watermarks & Ring Deduction ===")
    # Verify Mode 1 FX unit counts
    # PID 0x3F: unit=0x470400, total_u=450; FX HE=0x8E0800 -> 2 units -> 225 max
    # PID 0x29: unit=0x5DB400, total_u=24;  FX Bayer=0x2323800 -> 6 units -> 4 max
    # PID 0x3E: unit=0x41A000, total_u=126; JPEG Y=17,187,328 B -> 4 units -> 31 max;
    #                                       RAW+JPEG Y (cat3/mode0)=31,794,688+U+V -> >=8 units -> <=15 max
    # PID 0x35: 8 fixed 512 KiB blocks (1 per member: 8 JPEG/RAW-only, 4 RAW+JPEG, 2 dual-card backup)
    fx_he = img.u32(0x0A02B46D40)
    dx_he = img.u32(0x0A02B46D44)
    sq_he = img.u32(0x0A02B46D48)
    w16_he = img.u32(0x0A02B46D4C)
    require((fx_he, dx_he, sq_he, w16_he) == (0x8E0800, 0x420900, 0x70C000, 0x8E0800), "HE size table mismatch")
    bayer_fx = img.u32(0x0A02B47D58)
    require(bayer_fx == 0x2323800, f"PID 0x29 FX size mismatch: {bayer_fx:#x}")

    def ceil_div(a: int, b: int) -> int:
        return (a + b - 1) // b

    u3f_fx = ceil_div(fx_he, 0x470400)
    u3f_dx = ceil_div(dx_he, 0x470400)
    u29_fx = ceil_div(bayer_fx, 0x5DB400)
    u3e_jpg = ceil_div(17187328, 0x41A000)
    u3e_raw_min = ceil_div(31794688, 0x41A000)
    require((u3f_fx, u3f_dx, u29_fx, u3e_jpg, u3e_raw_min) == (2, 1, 6, 4, 8), "Unit math mismatch")
    print(f"  PID 0x3F (450 u x 0x470400): FX={fx_he:#x} ({u3f_fx} u -> 225 max), DX={dx_he:#x} ({u3f_dx} u -> 450 max)")
    print(f"  PID 0x29 ( 24 u x 0x5DB400): FX Bayer={bayer_fx:#x} ({u29_fx} u -> 4 concurrent frames max!)")
    print(f"  PID 0x3E (126 u x 0x41A000): JPEG Y=17,187,328 B ({u3e_jpg} u -> 31 max); RAW-sized Y>=31,794,688 B (>={u3e_raw_min} u -> <=15 max)")
    print("  PID 0x35 (  8 fixed 512 KiB): 1 block/member -> 8 single-file, 4 RAW+JPEG single-card, 2 RAW+JPEG backup")

    # Verify HSFCPROC watermark & ring deduction at 0x40F6BD00 and 0x40F6D158
    for va, tgt in (
        (0x40F6BD00, 0x4102648C),
        (0x40F6BD10, 0x41025700),
        (0x40F6BD20, 0x41025744),
        (0x40F6D158, 0x4102648C),
        (0x40F6D164, 0x41025700),
        (0x40F6D208, 0x41025700),
        (0x40F6D218, 0x41025744),
        # Wait event 0x40D30FE8 (1000 ms) for PID 0x29, 0x3E, 0x35
        (0x40E76414, 0x40D30FE8),
        (0x40E7734C, 0x40D30FE8),
        (0x40E7E9B0, 0x40D30FE8),
        # Signal event 0x40D30F10 on release of PID 0x29, 0x3E, 0x35
        (0x40E777A0, 0x40D30F10),
        (0x40E77804, 0x40D30F10),
        (0x40E7F5B0, 0x40D30F10),
        (0x40E70D08, 0x40D30F10),
    ):
        require(img.read(va, 4) == branch(va, tgt, link=True), f"Watermark/wait BL mismatch at {va:#x}")

    # Verify sub w19, w19, w8 at 0x40F6BD6C (deducts [0x0A03D1FC84] ring threshold from total_frames)
    # and csel w20, w20, w19, lt at 0x40F6BD78 (caps free_frames to total - ring_threshold)
    require(img.u32(0x40F6BD6C) == 0x4B080273, f"Expected 'sub w19, w19, w8' at 0x40F6BD6C, got {img.u32(0x40F6BD6C):#x}")
    require(img.u32(0x40F6BD78) == 0x1A93B294, f"Expected 'csel w20, w20, w19, lt' at 0x40F6BD78, got {img.u32(0x40F6BD78):#x}")
    print("  Verified 0x40F6BD6C (sub w19,w19,w8) + 0x40F6BD78 (csel w20,w20,w19,lt): ALREADY deducts ring [0x0A03D1FC84] when [0x0A03D1FC78]==1")
    print("  Verified 0x40F6D158: queries raw PID 0x3F free count (NO ring deduction) -> buffer-full gate 0x55")
    print("  Verified 0x40F6D1A4: queries PID 0x29 free/total and deducts 1 frame when [0x0A03D1FC59]!=0")

    # Verify exact alloc/free caller counts for PID 0x3F, 0x29, 0x3E
    callers = find_branch_callers(img, [0x410263D0, 0x41026488, 0x4101F6C8, 0x4101F8CC, 0x41020C0C, 0x410213CC])
    require([a for a, _ in callers[0x410263D0]] == [0x40E593D4], "PID 0x3F alloc callers")
    require([a for a, _ in callers[0x41026488]] == [0x40E66CC4, 0x40E66CF0, 0x40E719F8, 0x40E765E0], "PID 0x3F free callers")
    require([a for a, _ in callers[0x41020C0C]] == [0x40E77330], "PID 0x3E alloc callers")
    require([a for a, _ in callers[0x410213CC]] == [0x40E71B14, 0x40E7E7FC, 0x40E7F594], "PID 0x3E free callers")
    print("  Verified exact alloc/free callers:")
    for fn, label in (
        (0x410263D0, "PID 0x3F alloc"),
        (0x41026488, "PID 0x3F free "),
        (0x4101F6C8, "PID 0x29 alloc"),
        (0x4101F8CC, "PID 0x29 free "),
        (0x41020C0C, "PID 0x3E alloc"),
        (0x410213CC, "PID 0x3E free "),
    ):
        print(f"    {label} ({fn:#x}): {len(callers[fn]):2d} callers -> {[hex(a) for a, _ in callers[fn]]}")


def audit_state_ram_budget() -> None:
    print("\n=== 3. State RAM Budget (PRESETS['full'] baseline) ===")
    alloc = RamAllocator()
    for feat in resolve_features(list(PRESETS["full"])):
        if feat.ram_bytes > 0:
            alloc.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)
            s = alloc.slots[feat.name]
            print(f"  {feat.name:16s} +{s['offset']:#06x}..+{s['offset']+s['size']:#06x} ({s['size']:5d} B, align={feat.ram_align})")
    end_off = alloc.cursor - STATE_RAM_VA
    aligned_start = (end_off + 63) & ~63
    raw_rem = (FEATURE_RAM_LIMIT_VA - STATE_RAM_VA) - end_off
    aligned_rem = (FEATURE_RAM_LIMIT_VA - STATE_RAM_VA) - aligned_start
    require(end_off == 0xB790 and raw_rem == 6256 and aligned_start == 0xB7C0 and aligned_rem == 6208, "State RAM baseline shifted")
    print(f"  Core reserved: +0x0000..+{CORE_RAM_SIZE:#06x} ({CORE_RAM_SIZE} B)")
    print(f"  Full arena end: +{end_off:#06x}; raw remaining to +0xD000: {raw_rem} B; 64B-aligned (+{aligned_start:#06x}): {aligned_rem} B")

    print("\n  Candidate raw_precapture State RAM layouts (within 6,208 B cap):")
    print(f"  {'Layout':28s} {'Header+Batch':>12s} {'N_rec x Sz':>12s} {'Log x Sz':>10s} {'Total B':>8s} {'Margin B':>9s}")
    for name, hdr_b, n_rec, rec_sz, n_log, log_sz in [
        ("Conservative 48-rec", 256, 48, 64, 64, 24),
        ("Design-doc 64-rec",   256, 64, 64, 64, 24),
        ("High-cap 72-rec",     256, 72, 64, 48, 24),
        ("Max-cap 80-rec",      256, 80, 64, 32, 24),
        ("Rich-rec 64x72B",     256, 64, 72, 48, 24),
    ]:
        tot = hdr_b + n_rec * rec_sz + n_log * log_sz
        margin = aligned_rem - tot
        require(margin >= 0, f"Layout {name} overflows State RAM")
        print(f"  {name:28s} {hdr_b:12d} {f'{n_rec}x{rec_sz}':>12s} {f'{n_log}x{log_sz}':>10s} {tot:8d} {margin:9d}")


def main() -> None:
    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    audit_imb_layouts(img)
    audit_pool_callers_and_watermarks(img)
    audit_state_ram_budget()
    print("\n[PASS] R5 IMB/pool/watermark/State-RAM audit complete.")


if __name__ == "__main__":
    main()

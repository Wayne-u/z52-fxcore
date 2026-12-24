#!/usr/bin/env python3
"""Read-only Z5 II C1.20 R2 verification: HE strip length, TENC completion, bounds & negative cases.

Strictly offline analysis over stock local/unpacked_z52/eg2270_0120i0.bi via z52patch.image.Image.
No firmware builds, no ROM edits, no Loader/ABI/slot changes, no hardware access.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from z52patch.image import BASE, DATA_BYTES, DATA_OFFSET, DATA_VA, Image, branch, require  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers for static ROM verification
# ---------------------------------------------------------------------------

def find_direct_branches(img: Image, target: int) -> list[tuple[int, str]]:
    """Scan full .text for direct BL/B targeting `target`."""
    data = img.original[:DATA_OFFSET]
    n = len(data) // 4
    insns = struct.unpack(f"<{n}I", data)
    hits: list[tuple[int, str]] = []
    for i, insn in enumerate(insns):
        op = insn >> 26
        if op in (0x25, 0x05):
            imm26 = insn & 0x3FFFFFF
            if imm26 & 0x2000000:
                imm26 -= 0x4000000
            va = BASE + i * 4
            if va + imm26 * 4 == target:
                hits.append((va, "BL" if op == 0x25 else "B"))
    return hits


def find_movzk_exact(img: Image, target: int) -> list[int]:
    """Find MOVZ+MOVK 64-bit constant constructions equal to `target` in .text."""
    hw0_t = target & 0xFFFF
    hw1_t = (target >> 16) & 0xFFFF
    hw2_t = (target >> 32) & 0xFFFF
    hw3_t = (target >> 48) & 0xFFFF
    data = img.original[:DATA_OFFSET]
    n = len(data) // 4
    insns = struct.unpack(f"<{n}I", data)
    hits: list[int] = []
    for i, insn in enumerate(insns):
        if (insn & 0xFFE00000) == 0xF2A00000 and ((insn >> 5) & 0xFFFF) == hw1_t:
            rd = insn & 0x1F
            hw0 = hw2 = None
            hw3 = 0
            first_j = i
            for j in range(max(0, i - 8), min(n, i + 10)):
                w = insns[j]
                if (w & 0x1F) != rd:
                    continue
                op = w & 0xFFE00000
                if op == 0xD2800000 and j < i:
                    hw0 = (w >> 5) & 0xFFFF
                    first_j = j
                elif op == 0xF2C00000:
                    hw2 = (w >> 5) & 0xFFFF
                elif op == 0xF2E00000:
                    hw3 = (w >> 5) & 0xFFFF
            if hw0 == hw0_t and hw2 == hw2_t and hw3 == hw3_t:
                hits.append(BASE + first_j * 4)
    return hits


def tenc_length_formula(width: int, height: int, k: int, req_type: int,
                        margin_x: int = 0, margin_y: int = 0) -> int:
    """Exact bit-for-bit model of stock 0x40E550DC (40e55290..40e552fc)."""
    eff_w = (width - 2 * margin_x) & 0xFFFF
    eff_h = (height - 2 * margin_y) & 0xFFFF
    prod32 = (((eff_w * k) & 0xFFFFFFFF) * eff_h) & 0xFFFFFFFF
    q = (prod32 * 0xCCCCCCCD) >> 38
    if req_type == 0x0A:
        return ((q + 0x1FF) & 0xFFFFFFFF) & 0x07FFFE00
    return q & 0x03FFFE00


def budget_capacity_formula(width: int, height: int, k: int) -> int:
    """Exact formula matching all 10 HE / HE* entries in stock 0x0A02B46254."""
    row_raw = (width * k + 79) // 80
    row_32 = (row_raw + 31) & ~31
    return (row_32 * height + 511) & ~511


# ---------------------------------------------------------------------------
# Phase 1: Static ROM Verification
# ---------------------------------------------------------------------------

def verify_static(img: Image) -> None:
    print("=== [R2 Static ROM Audit] ===")

    # 1. Verify direct branch / call sites across the full HE length & handoff chain
    bl_checks = [
        (0x410263E4, 0x4101F794, True, "0x410263D0 PID 0x3F available check"),
        (0x410263F0, 0x4103A338, True, "0x410263D0 category==3 check"),
        (0x41026440, 0x4101F3F8, True, "0x410263D0 IMB PID 0x3F alloc"),
        (0x41026464, 0x410355C4, True, "0x410263D0 E+0x30 header fill"),
        (0x41026480, 0x40D30C4C, True, "0x410263D0 D-cache clean/inv"),
        (0x41026488, 0x4101F65C, False, "0x41026488 free tail-branch"),
        (0x40E593D4, 0x410263D0, True, "FE queue refill -> alloc E"),
        (0x40E593E8, 0x40C7A874, True, "FE push E to free queue 0x0A03CC8F48"),
        (0x40E594DC, 0x40C7AAD4, True, "FE pop E from free queue 0x0A03CC8F48"),
        (0x40E594EC, 0x40C7A874, True, "FE push E to active queue 0x0A03CC8F88"),
        (0x40E59518, 0x41156444, True, "FE VA->bus addr for E+0x40"),
        (0x40E66A08, 0x40E592BC, True, "FE TENC init meta -> B+0/B+0xB0..B8"),
        (0x40E66A60, 0x40E59348, True, "FE TENC init alloc/queue -> B+0x70..90"),
        (0x40E66A98, 0x40E54DA8, True, "FE TENC config/start"),
        (0x40E66AD0, 0x40E54F5C, True, "FE TENC register session cb 0x40E5CB78"),
        (0x40E54DE8, 0x40E550DC, True, "TENC async config -> length calc"),
        (0x40E54E54, 0x40CC1204, True, "TENC async config -> HAL/driver"),
        (0x40E54E84, 0x40E54EA0, True, "TENC async config -> DMA addr program"),
        (0x40E54C74, 0x40E550DC, True, "TENC sync (normal HE) -> length calc"),
        (0x40E54D1C, 0x40CC1374, True, "TENC sync (normal HE) -> encode"),
        (0x40CC12F8, 0x40C3136C, True, "TENC driver -> MMIO param write"),
        (0x40CC14D0, 0x40C3136C, True, "TENC sync driver -> MMIO param write"),
        (0x40E62928, 0x40E59348, True, "FE per-frame refill (wipes B+0x88 to 0!)"),
        (0x40E62958, 0x40E5503C, True, "FE per-frame ping-pong DMA addr swap"),
        (0x40E629C8, 0x40D30FE8, True, "FE wait RTOS event 0x0A03CC50A8 bit 0x20"),
        (0x40E62A44, 0x40C7AAD4, True, "FE req 0x0C pop completed E from 0x0A03CC8F88"),
        (0x40E62A84, 0x4101D124, True, "FE req 0x0A embedded C+0x828 builder"),
        (0x40E76560, 0x40E547DC, True, "BE TDEC submit"),
        (0x40E547F4, 0x40E54628, True, "BE TDEC config"),
        (0x40E54668, 0x40E549C0, True, "BE TDEC param/length recompute"),
        (0x40CC077C, 0x40C30BB8, True, "BE TDEC driver -> MMIO param write"),
        (0x40E77594, 0x40E54DA8, True, "Normal streaming HE -> TENC async"),
        (0x40E791F8, 0x40E54C34, True, "Normal offline HE -> TENC sync"),
        (0x40E765E0, 0x41026488, True, "TDEC early free E"),
        (0x40E719F8, 0x41026488, True, "BE frame dtor fallback free E"),
    ]
    for va, target, link, desc in bl_checks:
        require(img.read(va, 4) == branch(va, target, link=link), f"Branch mismatch at {va:#x} ({desc})")
    print(f"  Verified {len(bl_checks)} branch/call sites.")

    # 2. Verify exact key instruction encodings
    insn_checks = [
        (0x41026460, 0xA9047E9F, "stp xzr, xzr, [x20, #0x40] (zero E+0x40/E+0x48)"),
        (0x41026474, 0x9107FC09, "add x9, x0, #0x1ff (512B align up)"),
        (0x41026478, 0x9277D929, "and x9, x9, #~0x1ff"),
        (0x4102647C, 0xF9002289, "str x9, [x20, #0x40]"),
        (0x410357F0, 0xB9001A7F, "str wzr, [x19, #0x18] (0x410355C4 explicitly zeroes E+0x48)"),
        (0x40E5530C, 0xB900126A, "str w10, [x19, #0x10] (TENC cfg length)"),
        (0x40E55334, 0xB9008A8A, "str w10, [x20, #0x88] (B+0x88 length)"),
        (0x40C313D4, 0xB9055128, "str w8, [x9, #0x550] (TENC wrapper MMIO length)"),
        (0x40C31410, 0xB9004509, "str w9, [x8, #0x44] (TENC core MMIO length)"),
        (0x40C30BD8, 0xB9053528, "str w8, [x9, #0x534] (TDEC wrapper MMIO length)"),
        (0x40E66AA4, 0xB9408A89, "ldr w9, [x20, #0x88] (read B+0x88)"),
        (0x40E66ACC, 0xB9000109, "str w9, [x8] (store 0x0A03CE0CF0)"),
        (0x40E62A48, 0xF9008260, "str x0, [x19, #0x100] (C+0x100 = E)"),
        (0x40E62A8C, 0xF9008274, "str x20, [x19, #0x100] (req 0x0A: C+0x100 = C+0x828)"),
        (0x40F43230, 0xF9408268, "ldr x8, [x19, #0x100]"),
        (0x40F43234, 0xF9036288, "str x8, [x20, #0x6c0] (R+0x6C0 = C+0x100)"),
        (0x406CCCF0, 0xF94002A9, "ldr x9, [x21] (NEF prepare entry[0]=Y+0x58)"),
        (0x406CCCFC, 0xB9401929, "ldr w9, [x9, #0x18] (NEF prepare reads u32[Y+0x70])"),
        (0x406CCD00, 0xB9005269, "str w9, [x19, #0x50] (file_entry+0x50 = valid len)"),
        (0x406D6834, 0xF9400909, "ldr x9, [x8, #0x10] (file writer reads u64[Y+0x68])"),
        (0x406D6838, 0xB9405028, "ldr w8, [x1, #0x50] (file writer reads file_entry+0x50)"),
    ]
    for va, expected_u32, desc in insn_checks:
        actual = img.u32(va)
        require(actual == expected_u32, f"Insn mismatch at {va:#x} ({desc}): got {actual:#010x}")
    print(f"  Verified {len(insn_checks)} key instruction encodings.")

    # 3. Verify call-graph uniqueness / dead-code proofs
    alloc_callers = find_direct_branches(img, 0x410263D0)
    require(alloc_callers == [(0x40E593D4, "BL")], f"Unexpected 0x410263D0 callers: {alloc_callers}")
    free_callers = find_direct_branches(img, 0x41026488)
    require(
        free_callers == [
            (0x40E66CC4, "BL"),
            (0x40E66CF0, "BL"),
            (0x40E719F8, "BL"),
            (0x40E765E0, "BL"),
        ],
        f"Unexpected 0x41026488 callers: {free_callers}",
    )
    dma_stat_callers = find_direct_branches(img, 0x40CC1520)
    dma_hal_callers = find_direct_branches(img, 0x40C312D8)
    require(dma_stat_callers == [], f"Expected 0 callers for 0x40CC1520, got {dma_stat_callers}")
    require(dma_hal_callers == [(0x40CC1544, "B")], f"Unexpected 0x40C312D8 callers: {dma_hal_callers}")
    cache_refs = find_movzk_exact(img, 0x0A03CE0CF0)
    require(cache_refs == [0x40E66AA0, 0x40E66FB0], f"Unexpected 0x0A03CE0CF0 refs: {cache_refs}")
    print("  Verified uniqueness: 0x410263D0 has 1 caller, 0x41026488 has 4 callers,")
    print("    0x40CC1520 (DMA addr status) has 0 callers, 0x0A03CE0CF0 has 2 refs (1 write, 1 read).")

    # 4. Verify exhaustive R+0x6C0 access scan in 0x40E50000..0x40F70000
    r6c0_sites: list[tuple[int, str]] = []
    start, end = 0x40E50000, 0x40F70000
    block = img.read(start, end - start)
    for off in range(0, len(block), 4):
        w = struct.unpack_from("<I", block, off)[0]
        if (w & 0xFFC00000) in (0xF9400000, 0xF9000000) and ((w >> 10) & 0xFFF) == (0x6C0 // 8):
            r6c0_sites.append((start + off, "LDR" if (w & 0x00400000) else "STR"))
    require(
        r6c0_sites == [
            (0x40E719F0, "LDR"),
            (0x40E719FC, "STR"),
            (0x40E76480, "LDR"),
            (0x40E764F4, "LDR"),
            (0x40E765DC, "LDR"),
            (0x40E765E4, "STR"),
            (0x40F43234, "STR"),
        ],
        f"Unexpected R+0x6C0 sites: {r6c0_sites}",
    )
    print(f"  Verified exhaustive R+0x6C0 accesses in 0x40E50000..0x40F70000 ({len(r6c0_sites)} sites).")

    # 5. Verify tables and exact 121,344 B gap + 10/10 budget formula match
    tenc_k = [img.u32(0x0A02AF5310 + i * 4) for i in range(9)]
    tdec_k = [img.u32(0x0A02AF52C0 + i * 4) for i in range(9)]
    require(tenc_k == tdec_k == [10, 20, 30, 40, 50, 60, 70, 15, 25], f"Coeff tables mismatch: {tenc_k}")

    fe_caps = [img.u32(0x0A02B46D40 + i * 4) for i in range(4)]
    require(fe_caps == [0x008E0800, 0x00420900, 0x0070C000, 0x008E0800], f"FE HE table mismatch: {fe_caps}")
    require(fe_caps[1] % 512 == 256, "DX FE capacity must be non-512B aligned (mod 512 == 256)")

    # Verify all 10 normal BE HE / HE* capacity entries against exact 32B-row/512B-total formula
    for area in (0, 1, 4, 5, 6, 7):
        ptr = img.u64(0x0A02983AA0 + area * 8)
        w, h = struct.unpack("<HH", img.read(ptr, 4))
        for comp, k in ((4, 30), (3, 50)):
            cap = img.u32(0x0A02B46254 + area * 0x28 + comp * 4)
            pred = budget_capacity_formula(w, h, k)
            require(cap == pred, f"Budget formula mismatch BE area={area} k={k}: {cap:#x} != {pred:#x}")

    # Verify exact FX 121,344 B decomposition
    fx_cap = fe_caps[0]
    fx_tenc = tenc_length_formula(6064, 4040, 30, 0x0C)
    row_pad_total = (2304 - 2274) * 4040  # 121,200 B
    floor_512_trunc = (6064 * 4040 * 30 // 80) - fx_tenc  # 144 B
    require(fx_cap == 9_308_160 and fx_tenc == 9_186_816, "FX cap/tenc constants")
    require(fx_cap - fx_tenc == 121_344 == row_pad_total + floor_512_trunc, "FX 121,344 B gap decomposition")
    print(f"  Verified 10/10 normal HE/HE* budget formula & FX gap: {fx_cap:,} - {fx_tenc:,} = "
          f"{fx_cap - fx_tenc:,} B ({row_pad_total:,} B 32B-row pad + {floor_512_trunc} B 512B floor).")


# ---------------------------------------------------------------------------
# Phase 2: Unicorn Stock Instruction Slices
# ---------------------------------------------------------------------------

def verify_unicorn(img: Image) -> None:
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("--emulate requires unicorn (tested with 2.1.4)") from exc

    print("=== [R2 Unicorn Stock Instruction Slices] ===")
    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)

    # Map code & rodata slices needed
    for va, size, prot in (
        (0x406CB000, 0x03000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # 0x406CCCF0 NEF prepare
        (0x40C30000, 0x02000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # TENC/TDEC HAL
        (0x40CC0000, 0x02000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # TENC/TDEC driver
        (0x40E54000, 0x14000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # FE TENC/TDEC/queue/handoff
        (0x40E86000, 0x01000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # 0x40E861DC
        (0x40F43000, 0x01000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # CaptureService handoff
        (0x41026000, 0x01000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # 0x410263D0
        (0x41033000, 0x0D000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),  # 0x410355C4, 0x4103A338, 0x4103E8xx
        (DATA_VA, DATA_BYTES, uc.UC_PROT_READ),
    ):
        cpu.mem_map(va, (size + 4095) & ~4095, prot)
        cpu.mem_write(va, img.read(va, size))

    # Map writable RAM & MMIO regions
    SCRATCH = 0x00100000
    cpu.mem_map(SCRATCH, 0x40000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    # Stock BSS globals: TENC driver=0x0A03054C40, B=0x0A03CCA380, queues=0x0A03CC8F48/88, cache=0x0A03CE0CF0
    cpu.mem_map(0x0A03054000, 0x2000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_map(0x0A03CC8000, 0x4000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_map(0x0A03CE0000, 0x2000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    # Synthetic TENC/TDEC MMIO pages
    TENC_WRAP = 0x152C0000
    TENC_CORE = 0x15AC0000
    cpu.mem_map(TENC_WRAP, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_map(TENC_CORE, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    # Stub code page for external RTOS/queue/alloc calls outside mapped ranges
    for page in (0x40C7A000, 0x40D30000, 0x4101D000, 0x4101F000, 0x41156000, 0x4124E000):
        cpu.mem_map(page, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_EXEC)

    STOP = 0x40000000

    def put(va: int, val: int, n: int = 4) -> None:
        cpu.mem_write(va, (val & ((1 << (8 * n)) - 1)).to_bytes(n, "little"))

    def get(va: int, n: int = 4) -> int:
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(start: int, *args: int, end: int = STOP, saved: dict[int, int] | None = None,
            max_insns: int = 5000) -> int:
        cpu.reg_write(reg.UC_ARM64_REG_SP, SCRATCH + 0x3F000)
        cpu.reg_write(reg.UC_ARM64_REG_LR, STOP)
        for idx, val in enumerate(args):
            cpu.reg_write(reg.UC_ARM64_REG_X0 + idx, val)
        for r_idx, val in (saved or {}).items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + r_idx, val)
        cpu.emu_start(start, end, count=max_insns)
        pc = cpu.reg_read(reg.UC_ARM64_REG_PC)
        require(pc == end, f"Slice {start:#x} stopped at {pc:#x}, expected {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    # Stub state for controlled allocation & queues
    state = {
        "alloc_e": SCRATCH + 0x10000,
        "alloc_desc": SCRATCH + 0x10100,
        "alloc_raw_base": 0x0840000000,
        "last_alloc_cap": 0,
        "queues": {0x0A03CC8F48: [], 0x0A03CC8F88: []},
        "req10_called": [],
        "cache_maint": [],
    }

    def stub_hook(machine, address, size, user_data):
        if address == 0x4101F794:  # pool available check
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x4101F3F8:  # IMB alloc(idx, pid, cap) -> E
            cap = machine.reg_read(reg.UC_ARM64_REG_X2) & 0xFFFFFFFF
            state["last_alloc_cap"] = cap
            e_va = state["alloc_e"]
            d_va = state["alloc_desc"]
            cpu.mem_write(e_va, bytes(0x60))
            put(e_va + 0x08, d_va, 8)
            put(d_va + 0x00, state["alloc_raw_base"], 8)
            put(d_va + 0x08, cap, 4)
            machine.reg_write(reg.UC_ARM64_REG_X0, e_va)
        elif address == 0x40D30C4C:  # D-cache maint(base, size)
            state["cache_maint"].append((
                machine.reg_read(reg.UC_ARM64_REG_X0),
                machine.reg_read(reg.UC_ARM64_REG_X1) & 0xFFFFFFFF,
            ))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x4124E640:  # memset(dst, val, n)
            dst = machine.reg_read(reg.UC_ARM64_REG_X0)
            val = machine.reg_read(reg.UC_ARM64_REG_X1) & 0xFF
            cnt = machine.reg_read(reg.UC_ARM64_REG_X2)
            cpu.mem_write(dst, bytes([val]) * cnt)
            machine.reg_write(reg.UC_ARM64_REG_X0, dst)
        elif address == 0x40C7A768:  # queue_count(q)
            q = machine.reg_read(reg.UC_ARM64_REG_X0)
            machine.reg_write(reg.UC_ARM64_REG_X0, len(state["queues"][q]))
        elif address == 0x40C7A680:  # queue_is_empty(q)
            q = machine.reg_read(reg.UC_ARM64_REG_X0)
            machine.reg_write(reg.UC_ARM64_REG_X0, 1 if not state["queues"][q] else 0)
        elif address == 0x40C7A874:  # queue_push(q, item)
            q = machine.reg_read(reg.UC_ARM64_REG_X0)
            item = machine.reg_read(reg.UC_ARM64_REG_X1)
            state["queues"][q].append(item)
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40C7AAD4:  # queue_pop(q)
            q = machine.reg_read(reg.UC_ARM64_REG_X0)
            item = state["queues"][q].pop(0) if state["queues"][q] else 0
            machine.reg_write(reg.UC_ARM64_REG_X0, item)
        elif address == 0x41156444:  # va_to_bus(va)
            va = machine.reg_read(reg.UC_ARM64_REG_X0)
            machine.reg_write(reg.UC_ARM64_REG_X0, va & 0xFFFFFFFFF)
        elif address == 0x4101D124:  # req 0x0A embedded builder
            state["req10_called"].append(machine.reg_read(reg.UC_ARM64_REG_X2))
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x4101D274:  # req 0x0A post helper
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        else:
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        machine.reg_write(reg.UC_ARM64_REG_PC, machine.reg_read(reg.UC_ARM64_REG_LR))

    for stub_va in (
        0x4101F794, 0x4101F3F8, 0x40D30C4C, 0x4124E640,
        0x40C7A768, 0x40C7A680, 0x40C7A874, 0x40C7AAD4,
        0x41156444, 0x4101D124, 0x4101D274,
    ):
        cpu.hook_add(uc.UC_HOOK_CODE, stub_hook, begin=stub_va, end=stub_va)

    # --- Slice 1: 0x410263D0 allocation + 0x410355C4 header + 512B alignment ---
    A_va = SCRATCH + 0x1000
    for area, geom, raw_base, exp_cap, exp_w, exp_h, exp_aligned in (
        (3, 0, 0x0840000000, 0x008E0800, 6064, 4040, 0x0840000000),  # FX aligned
        (3, 1, 0x0840000013, 0x008E0800, 6064, 4040, 0x0840000200),  # FX unaligned (+0x13 -> +0x200)
        (4, 3, 0x0841000000, 0x00420900, 4000, 2256, 0x0841000000),  # DX area=4, geom=3
        (5, 0, 0x0842000000, 0x0070C000, 6064, 4040, 0x0842000000),  # 1:1 area=5 w/ geom=0 (capacity mismatch!)
        (6, 2, 0x0843000040, 0x008E0800, 6064, 3432, 0x0843000200),  # 16:9 area=6, geom=2
    ):
        cpu.mem_write(A_va, bytes(0x1000))
        put(A_va + 0x00, 3)     # category == 3
        put(A_va + 0x08, geom)  # geometry index
        put(A_va + 0x4C, area)  # area code 3..6
        state["alloc_raw_base"] = raw_base
        state["cache_maint"].clear()
        e_va = run(0x410263D0, 0, A_va)
        require(e_va == state["alloc_e"], "alloc returned unexpected E")
        require(state["last_alloc_cap"] == exp_cap, f"cap mismatch: {state['last_alloc_cap']:#x}")
        codec, sub, w, h = struct.unpack("<IIHH", cpu.mem_read(e_va + 0x30, 12))
        aligned = get(e_va + 0x40, 8)
        e_len = get(e_va + 0x48, 8)
        require((codec, sub, w, h) == (3, 5, exp_w, exp_h), f"hdr mismatch: {(codec, sub, w, h)}")
        require(aligned == exp_aligned, f"aligned mismatch: {aligned:#x} != {exp_aligned:#x}")
        require(e_len == 0, f"expected E+0x48 == 0, got {e_len:#x}")
        require(state["cache_maint"] == [(raw_base, exp_cap)], "cache maint args mismatch")
    print("  Slice 1 PASS: 0x410263D0 + 0x410355C4 (FX/DX/1:1/16:9 + unaligned base -> E+0x40 aligned, E+0x48==0)")

    # --- Slice 2: 0x40E550DC across Normal HE (0), Req 0x0A (round UP), Req 0x0C (round DOWN) ---
    B_va = 0x0A03CCA380
    tenc_cfg = SCRATCH + 0x2000
    tenc_aux = SCRATCH + 0x2200
    for req, k_idx, w, h, exp_len in (
        (0x0C, 2, 6064, 4040, 0x008C2E00),  # Req 12 FX 3:2 k=30 (floor 512)
        (0x0C, 2, 6064, 3432, 0x00771400),  # Req 12 FX 16:9 k=30 (floor 512)
        (0x0C, 2, 4000, 2256, 0x0033A200),  # Req 12 DX 16:9 k=30 (floor 512)
        (0x0C, 2, 4000, 2672, 0x003D2800),  # Req 12 DX 3:2 k=30 (floor 512)
        (0x00, 2, 6064, 4040, 0x008C2E00),  # Normal HE FX 3:2 k=30 (floor 512)
        (0x00, 4, 6064, 4040, 0x00E9A200),  # Normal HE* FX 3:2 k=50 (floor 512)
        (0x0A, 3, 6064, 4040, 0x00BAEA00),  # Req 10 FX k=40 (CEIL 512! 0xBAE960 -> 0xBAEA00)
        (0x0A, 7, 6064, 4040, 0x00461800),  # Req 10 FX k=15 (CEIL 512! 0x4617A0 -> 0x461800)
        (0x0A, 2, 6064, 4040, 0x008C3000),  # Req 10 vs Req 12 contrast: 0x8C2E90 -> 0x8C3000 vs 0x8C2E00
    ):
        cpu.mem_write(B_va, bytes(0xC0))
        cpu.mem_write(tenc_cfg, bytes(0x100))
        put(B_va + 0x00, req)
        put(B_va + 0x74, 5)
        put(B_va + 0x78, w, 2)
        put(B_va + 0x7A, h, 2)
        put(B_va + 0x80, 0x0840000000, 8)
        put(B_va + 0xB8, k_idx)
        run(0x40E550DC, B_va, 1, tenc_cfg, tenc_aux, end=0x40E55338)
        got_cfg = get(tenc_cfg + 0x10, 4)
        got_b88 = get(B_va + 0x88, 4)
        require(got_cfg == got_b88 == exp_len,
                f"0x40E550DC req={req:#x} k_idx={k_idx} {w}x{h}: got {got_cfg:#x}/{got_b88:#x} != {exp_len:#x}")
    print("  Slice 2 PASS: 0x40E550DC (Normal HE/HE*, Req 0x0C floor-512, Req 0x0A ceil-512)")

    # --- Slice 3: 0x40E59348 on frame-1 refill wipes B+0x88 back to 0! ---
    C_va = SCRATCH + 0x4000
    cpu.mem_write(C_va, bytes(0xB00))
    cpu.mem_write(A_va, bytes(0x1000))
    put(C_va + 0x00, 1)       # frame index 1
    put(C_va + 0x10, 0x0C)    # req 12
    put(C_va + 0xA58, A_va, 8)
    put(A_va + 0x00, 3)
    put(A_va + 0x08, 0)
    put(A_va + 0x4C, 3)
    state["queues"][0x0A03CC8F48].clear()
    state["queues"][0x0A03CC8F88].clear()
    state["alloc_raw_base"] = 0x0840000000
    # Seed B+0x88 with frame-0 TENC configured length 0x8C2E00, and 0x0A03CE0CF0 with same
    put(B_va + 0x88, 0x008C2E00)
    put(0x0A03CE0CF0, 0x008C2E00)
    # Run stock 0x40E59348 (up to 0x40E595EC before 0x410353A8)
    run(0x40E59348, C_va, 1, end=0x40E595EC)
    require(get(B_va + 0x88) == 0, "Expected 0x40E59348 to wipe B+0x88 to 0!")
    require(get(B_va + 0x80, 8) == 0x0840000000, "B+0x80 aligned ptr mismatch")
    require(get(0x0A03CE0CF0) == 0x008C2E00, "Global cache remains untouched")
    require(state["queues"][0x0A03CC8F88] == [state["alloc_e"]], "E not pushed to active queue")
    print("  Slice 3 PASS: 0x40E59348 frame-1 refill wipes B+0x88 from 0x8C2E00 -> 0 while E queued in 0x0A03CC8F88")

    # --- Slice 4: 0x40E549C0 TDEC recomputes 0x8C2E00 and ignores E+0x48 (0 or 0xDEADBEEF) ---
    tdec_in = SCRATCH + 0x6000
    tdec_out = SCRATCH + 0x6200
    tdec_aux = SCRATCH + 0x6400
    for poisoned_e48 in (0, 0xDEADBEEF):
        cpu.mem_write(tdec_in, bytes(0xC0))
        cpu.mem_write(tdec_out, bytes(0x80))
        put(tdec_in + 0x18, 6064, 2)        # copied from E+0x38
        put(tdec_in + 0x1A, 4040, 2)        # copied from E+0x3A
        put(tdec_in + 0x20, 0x0840000000, 8)  # copied from E+0x40
        put(tdec_in + 0x28, poisoned_e48, 8)  # copied from E+0x48
        put(tdec_in + 0x98, 2)              # hardcoded index 2 from 0x40E764D8
        run(0x40E549C0, tdec_in, 1, tdec_out, tdec_aux)
        require(get(tdec_out + 0x04) == 0x008C2E00,
                f"TDEC length mismatch for E+0x48={poisoned_e48:#x}: {get(tdec_out + 0x04):#x}")
    print("  Slice 4 PASS: 0x40E549C0 (TDEC) recomputes 0x8C2E00 ignoring E+0x48 (0 & 0xDEADBEEF)")

    # --- Slice 5: 0x40E62A1C..0x40E62AA0 dequeue (Req 0x0C vs Req 0x0A vs empty) + 0x40F43230 handoff ---
    R_va = SCRATCH + 0x7000
    # 5a: Req 0x0C with E in active queue -> C+0x100 = E -> R+0x6C0 = E
    cpu.mem_write(C_va, bytes(0xB00))
    cpu.mem_write(R_va, bytes(0x800))
    state["queues"][0x0A03CC8F88] = [0x0A101234]
    run(0x40E62A1C, end=0x40E628CC, saved={19: C_va, 23: 0x0C})
    require(get(C_va + 0x100, 8) == 0x0A101234 and not state["queues"][0x0A03CC8F88], "req 0x0C dequeue mismatch")
    run(0x40F43230, end=0x40F43238, saved={19: C_va, 20: R_va})
    require(get(R_va + 0x6C0, 8) == 0x0A101234, "C+0x100 -> R+0x6C0 mismatch")

    # 5b: Req 0x0C with empty active queue -> C+0x100 remains 0
    put(C_va + 0x100, 0, 8)
    run(0x40E62A1C, end=0x40E628CC, saved={19: C_va, 23: 0x0C})
    require(get(C_va + 0x100, 8) == 0, "empty queue should leave C+0x100 == 0")

    # 5c: Req 0x0C with bit-31 abort (0x80000000 at [sp+0x8]) -> sets [x20+4]=1, skips dequeue!
    evt_ctx = SCRATCH + 0x7800
    cpu.mem_write(evt_ctx, bytes(0x40))
    put(C_va + 0x100, 0, 8)
    state["queues"][0x0A03CC8F88] = [0x0A105678]
    cpu.reg_write(reg.UC_ARM64_REG_SP, SCRATCH + 0x3F000)
    put(SCRATCH + 0x3F000 + 0x08, 0x80000000)
    cpu.reg_write(reg.UC_ARM64_REG_LR, STOP)
    cpu.reg_write(reg.UC_ARM64_REG_X19, C_va)
    cpu.reg_write(reg.UC_ARM64_REG_X20, evt_ctx)
    cpu.reg_write(reg.UC_ARM64_REG_X23, 0x0C)
    cpu.emu_start(0x40E62A14, 0x40E628CC, count=100)
    require(cpu.reg_read(reg.UC_ARM64_REG_PC) == 0x40E628CC, "abort slice did not reach 0x40E628CC")
    require(get(evt_ctx + 0x04, 1) == 1 and get(C_va + 0x100, 8) == 0, "abort must set flag and skip dequeue")
    require(state["queues"][0x0A03CC8F88] == [0x0A105678], "abort must leave E in active queue")
    state["queues"][0x0A03CC8F88].clear()

    # 5d: Req 0x0A -> C+0x100 = C+0x828 (embedded address, NOT PID 0x3F E!)
    put(C_va + 0x100, 0, 8)
    put(C_va + 0xA58, A_va, 8)
    state["req10_called"].clear()
    run(0x40E62A1C, end=0x40E628CC, saved={19: C_va, 23: 0x0A})
    require(get(C_va + 0x100, 8) == C_va + 0x828 and state["req10_called"] == [C_va + 0x828], "req 0x0A handoff mismatch")
    print("  Slice 5 PASS: 0x40E62A14..AA0 & 0x40F43230 (Req 0x0C E dequeue, empty, bit-31 abort, Req 0x0A C+0x828)")

    # --- Slice 6: 0x40C3136C MMIO writes & 0x40CC1630 512B alignment validation ---
    tenc_dev = SCRATCH + 0x8000
    put(tenc_dev + 0x08, TENC_WRAP, 8)
    put(tenc_dev + 0x10, TENC_CORE, 8)
    cpu.mem_write(tenc_cfg, bytes(0x100))
    put(tenc_cfg + 0x00, 0)
    put(tenc_cfg + 0x04, 6064, 2)
    put(tenc_cfg + 0x06, 4040, 2)
    put(tenc_cfg + 0x10, 0x008C2E00)
    run(0x40C3136C, tenc_dev, tenc_cfg)
    require(get(TENC_WRAP + 0x550) == 0x008C2E00, "TENC wrap+0x550 MMIO mismatch")
    require(get(TENC_CORE + 0x44) == 0x008C2E00, "TENC core+0x44 MMIO mismatch")
    # 0x40CC1630 accepts 0x8C2E00 (returns 0), rejects 0x420900 (mod 512 == 256 -> returns 2)
    require(run(0x40CC1630, tenc_cfg) == 0, "0x40CC1630 should accept 512B-aligned 0x8C2E00")
    put(tenc_cfg + 0x10, 0x00420900)
    require(run(0x40CC1630, tenc_cfg) == 2, "0x40CC1630 should reject non-512B-aligned 0x420900")
    print("  Slice 6 PASS: 0x40C3136C writes 0x8C2E00 to wrapper+0x550 & core+0x44; 0x40CC1630 enforces 512B align")

    # --- Slice 7: 0x406CCCF0..0x406CCD20 NEF prepare reads u32[Y+0x70] -> file_entry+0x50 ---
    fe_ctx = SCRATCH + 0x9000
    entry_arr = SCRATCH + 0x9400
    y_desc = SCRATCH + 0x9500  # simulates Y+0x58
    hdr_blk = SCRATCH + 0x9600
    cpu.mem_write(fe_ctx, bytes(0x100))
    cpu.mem_write(y_desc, bytes(0x20))
    put(entry_arr + 0x00, y_desc, 8)
    put(y_desc + 0x18, 0x008C2E00)  # Y+0x70
    put(hdr_blk + 0x0C, 0x10000)    # header size
    put(fe_ctx + 0x44, 0x2000)
    put(fe_ctx + 0x48, 0x3000)
    put(fe_ctx + 0x4C, 0x4000)
    run(0x406CCCF0, end=0x406CCD20, saved={8: 0x5000, 19: fe_ctx, 21: entry_arr, 26: hdr_blk})
    require(get(fe_ctx + 0x50) == 0x008C2E00, "NEF file_entry+0x50 mismatch")
    require(get(fe_ctx + 0x30, 8) == 0x008C2E00 + 0x5000 + 0x10000 + 0x2000 + 0x3000 + 0x4000, "NEF total size mismatch")
    print("  Slice 7 PASS: 0x406CCCF0..D20 NEF prepare copies u32[Y+0x70] -> file_entry+0x50 & total size")


# ---------------------------------------------------------------------------
# Phase 3: Host Negative-Case Verification Suite (7+ required scenarios)
# ---------------------------------------------------------------------------

U64_MAX = (1 << 64) - 1
TENC_K_TABLE = (10, 20, 30, 40, 50, 60, 70, 15, 25)


@dataclass
class FrameHEContext:
    req_type: int               # C+0x10 (must be 0x0C)
    e_ptr: int                  # C+0x100 / R+0x6C0
    e_generation: int           # current live generation of e_ptr in allocator
    expected_generation: int    # generation captured at dequeue
    raw_base: int               # [[E+0x8]]
    raw_cap: int                # [[E+0x8] + 0x8]
    aligned_ptr: int            # E+0x40
    width: int                  # u16 E+0x38
    height: int                 # u16 E+0x3A
    k_idx: int                  # rate index (2 -> k=30 for req 0x0C)
    tenc_dequeued: bool         # popped from 0x0A03CC8F88 after 0x0A03CC50A8 bit 0x20
    tenc_aborted: bool          # bit 31 (0x80000000) set in wait result
    tenc_hw_error: bool         # IRQ 0x700 or session status [x23+0xEC] >= 2
    explicit_len: int | None = None      # optional override to test direct E+0x48 / B+0x88 / global cache
    global_cache_val: int | None = None  # optional 0x0A03CE0CF0 value for cross-batch check


def validate_he_payload(ctx: FrameHEContext) -> tuple[bool, str, int]:
    """Strict host validator for per-frame HE readable range."""
    # 1. Request type and object identity
    if ctx.req_type != 0x0C:
        return False, "NOT_REQ12_HE_OBJECT", 0
    if ctx.e_ptr == 0:
        return False, "NULL_E_PTR", 0
    if ctx.e_generation != ctx.expected_generation:
        return False, "GENERATION_MISMATCH_REUSE", 0

    # 2. Completion and hardware error status
    if ctx.tenc_aborted:
        return False, "TENC_ABORTED", 0
    if ctx.tenc_hw_error:
        return False, "TENC_HW_ERROR", 0
    if not ctx.tenc_dequeued:
        return False, "ENCODING_INCOMPLETE", 0

    # 3. Raw allocation base/cap overflow and 512B alignment invariants
    if ctx.raw_base == 0 or ctx.raw_cap == 0:
        return False, "EMPTY_ALLOCATION", 0
    if ctx.raw_base > U64_MAX - 0x1FF:
        return False, "ADDR_ALIGN_OVERFLOW", 0
    expected_aligned = (ctx.raw_base + 0x1FF) & ~0x1FF
    if ctx.aligned_ptr != expected_aligned:
        if ctx.aligned_ptr < ctx.raw_base:
            return False, "PTR_BEFORE_RAW_BASE", 0
        if (ctx.aligned_ptr & 0x1FF) != 0:
            return False, "PTR_NOT_512B_ALIGNED", 0
        return False, "ALIGNED_PTR_MISMATCH", 0
    if ctx.raw_base > U64_MAX - ctx.raw_cap:
        return False, "ALLOC_END_OVERFLOW", 0
    alloc_end = ctx.raw_base + ctx.raw_cap
    align_delta = ctx.aligned_ptr - ctx.raw_base
    if ctx.raw_cap < align_delta:
        return False, "POST_ALIGN_INSUFFICIENT_SPACE", 0
    usable_cap = alloc_end - ctx.aligned_ptr

    # 4. Compute per-frame deterministic TENC target length (or validate explicit candidate)
    if ctx.explicit_len is not None:
        length = ctx.explicit_len
    else:
        if not (0 <= ctx.k_idx < len(TENC_K_TABLE)):
            return False, "INVALID_RATE_INDEX", 0
        if ctx.width == 0 or ctx.height == 0:
            return False, "ZERO_LENGTH", 0
        length = tenc_length_formula(ctx.width, ctx.height, TENC_K_TABLE[ctx.k_idx], ctx.req_type)

    if length == 0:
        return False, "ZERO_LENGTH", 0
    if (length & 0x1FF) != 0:
        return False, "LENGTH_NOT_512B_ALIGNED", 0

    # 5. Cross-check against global cache if caller mistakenly relies on 0x0A03CE0CF0
    if ctx.global_cache_val is not None and ctx.global_cache_val != length:
        return False, "GLOBAL_CACHE_MISMATCH", 0

    # 6. Payload end overflow and post-alignment capacity check
    if ctx.aligned_ptr > U64_MAX - length:
        return False, "PAYLOAD_END_OVERFLOW", 0
    if length > usable_cap:
        if length <= ctx.raw_cap:
            return False, "POST_ALIGN_INSUFFICIENT_SPACE", 0
        return False, "LENGTH_EXCEEDS_CAPACITY", 0

    return True, "OK", length


def verify_negative_cases() -> None:
    print("=== [R2 Host Positive & Negative-Case Suite] ===")

    def base_ok(**overrides) -> FrameHEContext:
        kw = dict(
            req_type=0x0C,
            e_ptr=0x0A100000,
            e_generation=1,
            expected_generation=1,
            raw_base=0x0840000000,
            raw_cap=0x008E0800,
            aligned_ptr=0x0840000000,
            width=6064,
            height=4040,
            k_idx=2,
            tenc_dequeued=True,
            tenc_aborted=False,
            tenc_hw_error=False,
        )
        kw.update(overrides)
        return FrameHEContext(**kw)

    cases = [
        # Positive controls
        ("POS-1 FX aligned 6064x4040", base_ok(), True, "OK", 0x008C2E00),
        ("POS-2 FX unaligned +0x40 (448B delta within 121,344B slack)",
         base_ok(raw_base=0x0840000040, aligned_ptr=0x0840000200), True, "OK", 0x008C2E00),
        ("POS-3 DX 4000x2256 within 0x420900",
         base_ok(raw_cap=0x00420900, width=4000, height=2256), True, "OK", 0x0033A200),
        ("POS-4 FX 16:9 6064x3432 within 0x8E0800",
         base_ok(width=6064, height=3432), True, "OK", 0x00771400),

        # Negative Case 1: Post-alignment insufficient space
        ("NEG-1a Post-alignment insufficient space (raw_cap==L_tenc, base+0x40 steals 448B)",
         base_ok(raw_base=0x0840000040, aligned_ptr=0x0840000200, raw_cap=0x008C2E00),
         False, "POST_ALIGN_INSUFFICIENT_SPACE", 0),
        ("NEG-1b Post-alignment raw_cap smaller than align delta (cap=0x100 < delta=0x1C0)",
         base_ok(raw_base=0x0840000040, aligned_ptr=0x0840000200, raw_cap=0x100),
         False, "POST_ALIGN_INSUFFICIENT_SPACE", 0),

        # Negative Case 2: Address addition overflow
        ("NEG-2a Alignment addition overflow (raw_base + 0x1FF wraps u64)",
         base_ok(raw_base=0xFFFFFFFFFFFFFE80, aligned_ptr=0x0),
         False, "ADDR_ALIGN_OVERFLOW", 0),
        ("NEG-2b Allocation end overflow (raw_base + raw_cap wraps u64)",
         base_ok(raw_base=0xFFFFFFFFFFC00000, aligned_ptr=0xFFFFFFFFFFC00000, raw_cap=0x008E0800),
         False, "ALLOC_END_OVERFLOW", 0),
        ("NEG-2c Payload end overflow (aligned_ptr + length wraps u64)",
         base_ok(raw_base=0xFFFFFFFFFFFF0000, aligned_ptr=0xFFFFFFFFFFFF0000, raw_cap=0x0000FFFF),
         False, "PAYLOAD_END_OVERFLOW", 0),

        # Negative Case 3: Zero length
        ("NEG-3a Zero length from reading stock E+0x48 directly (always 0)",
         base_ok(explicit_len=0), False, "ZERO_LENGTH", 0),
        ("NEG-3b Zero length from reading B+0x88 on frame 1+ (wiped to 0 by 0x40E59348)",
         base_ok(explicit_len=0), False, "ZERO_LENGTH", 0),
        ("NEG-3c Zero length from zero dimensions (0x4040)",
         base_ok(width=0, height=4040), False, "ZERO_LENGTH", 0),

        # Negative Case 4: Length exceeding capacity
        ("NEG-4a 1:1 area=5 cap (0x70C000) vs FX geom 6064x4040 (0x8C2E00)",
         base_ok(raw_cap=0x0070C000, width=6064, height=4040),
         False, "LENGTH_EXCEEDS_CAPACITY", 0),
        ("NEG-4b Full-sensor 6104x4222 (0x937600) exceeds FX cap (0x8E0800)",
         base_ok(raw_cap=0x008E0800, width=6104, height=4222),
         False, "LENGTH_EXCEEDS_CAPACITY", 0),
        ("NEG-4c Stale FX global cache 0x8C2E00 applied to DX cap 0x420900",
         base_ok(raw_cap=0x00420900, width=4000, height=2256, explicit_len=0x008C2E00),
         False, "LENGTH_EXCEEDS_CAPACITY", 0),

        # Negative Case 5: Encoding incomplete / aborted / wrong req type
        ("NEG-5a Encoding incomplete (E still in free/active queue before 0x40E62A48)",
         base_ok(tenc_dequeued=False), False, "ENCODING_INCOMPLETE", 0),
        ("NEG-5b TENC wait returned abort bit 31 (0x80000000)",
         base_ok(tenc_aborted=True), False, "TENC_ABORTED", 0),
        ("NEG-5c TENC hardware error (IRQ 0x700 / session status >= 2)",
         base_ok(tenc_hw_error=True), False, "TENC_HW_ERROR", 0),
        ("NEG-5d Req 0x0A embedded C+0x828 mistaken for Req 0x0C E",
         base_ok(req_type=0x0A), False, "NOT_REQ12_HE_OBJECT", 0),

        # Negative Case 6: Same-address buffer reuse
        ("NEG-6 Same-address E reuse after 0x40E765E0 free (gen 1 -> gen 2)",
         base_ok(e_generation=2, expected_generation=1),
         False, "GENERATION_MISMATCH_REUSE", 0),

        # Negative Case 7: Cross-batch global cache mutation (0x0A03CE0CF0)
        ("NEG-7a Batch 1 FX draining while Batch 2 DX mutates 0x0A03CE0CF0 -> 0x33A200",
         base_ok(width=6064, height=4040, global_cache_val=0x0033A200),
         False, "GLOBAL_CACHE_MISMATCH", 0),
        ("NEG-7b Batch 2 DX after failed init sees stale Batch 1 FX 0x0A03CE0CF0 -> 0x8C2E00",
         base_ok(raw_cap=0x00420900, width=4000, height=2256, global_cache_val=0x008C2E00),
         False, "GLOBAL_CACHE_MISMATCH", 0),

        # Bonus Negative Case 8: Non-512B aligned capacity misused as length
        ("NEG-8 DX capacity 0x420900 (mod 512 == 256) misused directly as strip length",
         base_ok(raw_cap=0x00420900, width=4000, height=2256, explicit_len=0x00420900),
         False, "LENGTH_NOT_512B_ALIGNED", 0),
    ]

    for name, ctx, exp_ok, exp_reason, exp_len in cases:
        ok, reason, length = validate_he_payload(ctx)
        require(
            (ok, reason, length) == (exp_ok, exp_reason, exp_len),
            f"Case '{name}' failed: got {(ok, reason, hex(length))}, expected {(exp_ok, exp_reason, hex(exp_len))}",
        )
        tag = "ACCEPT" if ok else "REJECT"
        print(f"  [PASS] {name}: {tag} ({reason}, len={length:#x})")
    print(f"  All {len(cases)} positive & negative host cases passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulate", action="store_true", help="Run Unicorn 2.1.4 stock instruction slices")
    args = parser.parse_args()

    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    verify_static(img)
    if args.emulate:
        verify_unicorn(img)
    verify_negative_cases()


if __name__ == "__main__":
    main()

"""Read-only Z5 II C1.20 R1 verification: drive mode, 0x201A/0x06000502, file reservation, estimation, and UI paths.

Static checks run directly against local/unpacked_z52/eg2270_0120i0.bi via z52patch.image.Image.
Optional --emulate runs Unicorn AArch64 instruction slices over stock ROM code (no firmware builds or hardware access).
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from z52patch.image import BASE, DATA_BYTES, DATA_OFFSET, DATA_VA, Image, branch, require  # noqa: E402


def lookup_prop_storage(img: Image, prop_id: int) -> tuple[int, int, int]:
    """Resolve (type, ram_va, default_va) from Nikon's master property tables 0x43EA1D00 / 0x43E85920."""
    grp = (prop_id >> 8) & 0xFF
    sub = prop_id & 0xFF
    require(grp <= 0x76, f"prop group out of range: {prop_id:#x}")
    t1 = 0x43EA1D00 + grp * 0x30
    require(img.u32(t1) != 0, f"prop group disabled: {prop_id:#x}")
    base_idx, count = struct.unpack("<HH", img.read(t1 + 0x18, 4))
    require(sub < count, f"prop subindex out of range: {prop_id:#x}")
    t2 = 0x43E85920 + (base_idx + sub) * 0x18
    return img.u32(t2), img.u64(t2 + 8), img.u64(t2 + 0x10)


def find_direct_callers(img: Image, target_va: int) -> list[tuple[int, str]]:
    """Scan .text for all direct B/BL instructions targeting target_va."""
    mv = memoryview(img.original)[:DATA_OFFSET].cast("I")
    hits: list[tuple[int, str]] = []
    for idx, insn in enumerate(mv):
        top = insn & 0xFC000000
        if top == 0x94000000 or top == 0x14000000:
            imm26 = insn & 0x3FFFFFF
            if imm26 & 0x2000000:
                imm26 -= 0x4000000
            va = BASE + idx * 4
            if va + imm26 * 4 == target_va:
                hits.append((va, "bl" if top == 0x94000000 else "b"))
    return hits


def verify_static(img: Image) -> None:
    # 1. Master property storage entries
    expected_props = {
        0x00002019: (9, 0x0A03EB4B24),  # effective JPEG quality (0=Fine, 1=Normal, 2=Basic)
        0x0000201A: (9, 0x0A03EB4B28),  # effective file format (0=RAW+JPEG, 1=RAW, 2=TIFF, 3=JPEG)
        0x0000201C: (9, 0x0A03EB4B30),  # effective JPEG star/priority (0=Size, 1=Optimal)
        0x00002024: (9, 0x0A03EB4B5C),  # effective image area (0=FX, 1=DX, ...)
        0x00002026: (9, 0x0A03EB4B64),  # effective continuous/HSFC+ sub-mode (0=CL,1=CH,2=CH+,3=C30,4=C120,5=C60,6=C15)
        0x0000208C: (9, 0x0A03EB4D0C),  # special/override capture flag (forces A+0=1)
        0x00002100: (9, 0x0A03EACF60),  # effective release mode (1=Continuous/HSFC+)
        0x040020E7: (9, 0x0A03EB4E80),  # tone mode (0=SDR, 1=HLG)
        0x06000502: (9, 0x0A03E9CFF8),  # user normal file format preference
        0x06000503: (9, 0x0A03E9CFFC),  # user normal JPEG quality preference
        0x06000504: (9, 0x0A03E9D000),  # user normal JPEG star/priority preference
        0x0000272B: (9, 0x0A03EB55A8),  # alternate/retouch file format property (used by 0x40E98974)
    }
    for pid, (exp_type, exp_ram) in expected_props.items():
        typ, ram, _ = lookup_prop_storage(img, pid)
        require((typ, ram) == (exp_type, exp_ram), f"prop {pid:#x}: got {(typ, hex(ram))}")
    print(f"Static: verified {len(expected_props)} property storage entries in 0x43EA1D00/0x43E85920")

    # 2. Core call chain branches (BL / B)
    bl_sites = (
        (0x40F4C564, 0x40E96B00, True),
        (0x40E96B04, 0x40EF69B8, False),
        (0x40EF6A48, 0x40FE7318, True),
        (0x40EF6B94, 0x40E9F028, True),
        (0x40E9F028, 0x40EA5AA0, False),
        (0x40F4C5BC, 0x40E9F028, True),
        (0x40EAE53C, 0x40EA3A80, True),
        (0x40E977D0, 0x40E98974, True),
        (0x40F45A14, 0x40E98974, True),
        (0x40F5F4B8, 0x40E976A4, True),
        (0x40F431B8, 0x41031CB8, True),
        (0x40F436CC, 0x40F663B0, True),
        (0x40F43774, 0x40F663B0, True),
        (0x40F66554, 0x40F57710, True),
        (0x40F5775C, 0x40E6E6B4, True),
        (0x40F577B8, 0x408821E4, True),
        (0x40F578E0, 0x40882048, True),
        (0x40F57930, 0x4088165C, True),
        (0x40F57990, 0x408821E4, True),
        (0x40F579D8, 0x408821E4, True),
        (0x40881D58, 0x4087B380, True),
        (0x40881D80, 0x4087B6B0, True),
        (0x40881EAC, 0x4087C3E8, True),
        (0x40881EE0, 0x4087FCA4, True),
    )
    for va, target, link in bl_sites:
        require(img.read(va, 4) == branch(va, target, link=link), f"branch mismatch at {va:#x} -> {target:#x}")
    # Estimation calls to 0x40E6E6B4 & 0x40881570
    for va, target, link in (
        (0x40F6A5B4, 0x40E6E6B4, True),
        (0x40F6A6E8, 0x40E6E6B4, True),
        (0x40F6AA3C, 0x40E6E6B4, True),
        (0x40F6A838, 0x40881570, True),
        (0x40F6BCE4, 0x40881570, True),
        (0x40F6BEBC, 0x40881570, True),
        (0x40F6BD00, 0x4102648C, True),
        (0x40F6D158, 0x4102648C, True),
        (0x40F4BE20, 0x40F6A6FC, False),
        (0x40F4BE28, 0x40F6A6FC, False),
    ):
        require(img.read(va, 4) == branch(va, target, link=link), f"est branch mismatch at {va:#x}")

    # 3. Direct-caller uniqueness checks
    c_663b0 = find_direct_callers(img, 0x40F663B0)
    require(c_663b0 == [(0x40F436CC, "bl"), (0x40F43774, "bl")], f"unexpected 0x40F663B0 callers: {c_663b0}")
    c_57710 = find_direct_callers(img, 0x40F57710)
    require(len(c_57710) == 7 and (0x40F66554, "bl") in c_57710, f"unexpected 0x40F57710 callers: {c_57710}")
    c_98974 = find_direct_callers(img, 0x40E98974)
    require(c_98974 == [(0x40E977D0, "bl"), (0x40F45A14, "bl")], f"unexpected 0x40E98974 callers: {c_98974}")
    c_4c504 = find_direct_callers(img, 0x40F4C504)
    require(len(c_4c504) == 12, f"unexpected 0x40F4C504 caller count: {len(c_4c504)}")
    require(img.u64(0x0A02B4B868) == 0x40EAE0B4, "0x40EAE0B4 rule table entry")
    # 0x4100AFC0 always returns 0 (mov w0, wzr; ret)
    require(struct.unpack("<2I", img.read(0x4100AFC0, 8)) == (0x2A1F03E0, 0xD65F03C0), "0x4100AFC0 stub")
    print(f"Static: verified call sites & caller sets (0x40F663B0=2, 0x40F57710=7, 0x40F4C504=12, 0x40E98974=2)")

    # 4. Data tables: property list, movie-still override, alternate assembler, estimation constants, HSFC+ speed tables
    for off, pid in (
        (0x124, 0x00002019), (0x128, 0x0000201A), (0x12C, 0x0000201C),
        (0x170, 0x040020E7), (0x174, 0x0000208C), (0x178, 0x00002024),
        (0x264, 0x00002100), (0x268, 0x00002026),
    ):
        require(img.u32(0x0A02B6E540 + off) == pid, f"0x0A02B6E540+{off:#x} mismatch")
    require(struct.unpack("<4I", img.read(0x0A02AEF260, 16)) == (0, 0, 3, 0), "movie-still override [0,0,3,0]")
    require(img.u64(0x0A02B47F60 + 3 * 8) == 0x40E98BFC, "0x40E98974 mode 3 dispatch")
    require(img.u32(0x0A02930F50 + 5 * 4) == 0x272B, "0x40E98974 prop[5] == 0x272B (not 0x201A)")
    require(struct.unpack("<2I", img.read(0x0A02B0E520, 8)) == (0, 3), "estimation JPEG constant [0,3]")
    require(img.u64(0x0A02B0E518) == 0x0000000300000001, "0x40F66540 constant {1, 3}")

    # Refuted hypothesis check: A+0x4C / [0x0A03D1FC98] = prop[0x2026] is HSFC+ speed (3=C30, 4=C120, 5=C60, 6=C15), NOT image area!
    post_jt = [img.u64(0x0A02AEEEC8 + i * 8) for i in range(4)]
    pre_jt = [img.u64(0x0A02AEEEE8 + i * 8) for i in range(4)]
    require(post_jt == [0x40F69778, 0x40F697C0, 0x40F69790, 0x40F697A8], f"post-cap jump table: {post_jt}")
    require(pre_jt == [0x40F6D564, 0x40F6D5D0, 0x40F6D588, 0x40F6D5AC], f"pre-cap jump table: {pre_jt}")
    require(struct.unpack("<3I", img.read(0x0A02AEEF94, 12)) == (9, 15, 30), "C30 (3) pre-cap frames")
    require(struct.unpack("<3I", img.read(0x0A02AEEFA0, 12)) == (36, 60, 120), "C120 (4) pre-cap frames")
    require(struct.unpack("<3I", img.read(0x0A02AEEFAC, 12)) == (18, 30, 60), "C60 (5) pre-cap frames")
    require(struct.unpack("<3I", img.read(0x0A02AEEFB8, 12)) == (5, 8, 15), "C15 (6) pre-cap frames")
    require(struct.unpack("<4I", img.read(0x0A02B46D40, 16)) == (0x8E0800, 0x420900, 0x70C000, 0x8E0800), "HE strip size table")
    print("Static: verified 0x2026 HSFC+ speed mapping (3=C30, 4=C120, 5=C60, 6=C15) and d3 ring tables")

    # 5. UI (§6.5) static verification: Photo Menu 0x01A -> Page 0x02D, Flag 0x1B, Dial, i-menu, HUD
    p01a_desc = img.u64(0x0A028F9FE8 + 0x01A * 0x60 + 0x28)
    require(p01a_desc == 0x0A028D0780, "Photo 0x01A descriptor")
    p01a_rows = img.u64(p01a_desc + 0x10)
    p01a_evs = img.u64(p01a_desc + 0x18)
    r9 = struct.unpack("<11I", img.read(p01a_rows + 9 * 44, 44))
    require(r9[6] == 0x286A and r9[0] == 0x2FF, f"Photo 0x01A row[9] mismatch: {r9}")
    ev9 = img.u64(p01a_evs + 9 * 8)
    targets_9 = {}
    for k in range(32):
        ec, fn, gd, tgt = struct.unpack("<4Q", img.read(ev9 + k * 32, 32))
        if ec == 0x3F7:
            break
        if ec in (0x2B2, 0x2B7, 0x2DA):
            targets_9[ec] = (fn, gd, tgt)
    require(targets_9 == {
        0x2B2: (0x403BC838, 0, 0x02D),
        0x2B7: (0x403BC838, 0, 0x02D),
        0x2DA: (0x403BC838, 0, 0x02D),
    }, f"Photo 0x01A row[9] event targets mismatch: {targets_9}")

    p02d_fld = 0x0A028F9FE8 + 0x02D * 0x60
    p02d_h, p02d_d = img.u64(p02d_fld), img.u64(p02d_fld + 0x28)
    require((p02d_h, p02d_d) == (0x0A028EB0B0, 0x0A028D0D70), "Page 0x02D handler/desc")
    require(img.u64(p02d_h + 0x00) == 0x405EEF28 and img.u64(p02d_h + 0x18) == 0x405EEFC8, "Page 0x02D entry/guard")
    require((img.u32(p02d_d + 0x20) & 0xFFFF) == 15, "Page 0x02D 15 rows")

    # Flag 0x1B predicates (includes 0x403AFB30 = HSFC+ lock) and Flag 0x1F (includes C30/C120/C60/C15 individual locks)
    f1b_ptr = img.u64(0x42CC68B0 + 0x1B * 16)
    f1b_cnt = img.u32(0x42CC68B0 + 0x1B * 16 + 8) & 0xFFFF
    f1b_fns = [img.u64(0x42CC4550 + img.u32(f1b_ptr + i * 4) * 8) for i in range(f1b_cnt)]
    require(f1b_fns == [0x403A92F4, 0x403AB8B8, 0x403ADFFC, 0x403A97D8, 0x403AFB30], f"Flag 0x1B preds: {[hex(x) for x in f1b_fns]}")
    # Sentinel 0x248 arrays
    require([img.u32(0x429D987C + i * 4) for i in range(7)] == [0x248] * 7, "0x429D987C sentinel 0x248")
    require([img.u32(0x438B1C98 + i * 4) for i in range(13)] == [0x248] * 13, "0x438B1C98 sentinel 0x248")
    # Dial & i-menu writers write 0x06000503/502/504
    require(struct.unpack("<3I", img.read(0x42A012B4, 12)) == (0x06000503, 0x06000502, 0x06000504), "Page 0x02D multi-set props")
    require(struct.unpack("<3I", img.read(0x0A02849174, 12)) == (0x06000503, 0x06000502, 0x06000504), "Dial writer 0x404E7474 props")
    require(img.u64(0x43919CD0) == 0x40460650 and img.u64(0x439194C0) == 0x40499F28, "i-menu quality handlers")
    require(img.u64(0x438B2FF0) == 0x404EFA60 and img.u64(0x438B3000) == 0x404EBBAC, "LV dial/HUD quality handlers")
    print("Static: verified UI paths (0x01A->0x02D, Flag 0x1B/0x403AFB30, Dial 0x404EFA60->0x404E7474, i-menu 0x40460650/0x40499F28, HUD 0x4083F18C)")


def emulate_slices(img: Image) -> None:
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("Optional --emulate requires unicorn (tested with 2.1.4)") from exc

    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)

    def map_rom(va: int, size: int, prot: int) -> None:
        aligned = va & ~0xFFF
        end = (va + size + 0xFFF) & ~0xFFF
        cpu.mem_map(aligned, end - aligned, prot)
        cpu.mem_write(va, img.read(va, size))

    # Map needed stock code/rodata/data ranges
    rx = uc.UC_PROT_READ | uc.UC_PROT_EXEC
    ro = uc.UC_PROT_READ
    rw = uc.UC_PROT_READ | uc.UC_PROT_WRITE
    map_rom(0x4039F000, 0x1A000, rx)    # UI predicates & restriction flag engine 0x403A8D28, 0x403AFB30, 0x403B7548
    map_rom(0x404E5000, 0x10000, rx)    # UI quality converter 0x404EBCC0
    map_rom(0x40836000, 0x10000, rx)    # Effective 0x201A HUD/status reader 0x4083F18C
    map_rom(0x4087B000, 0x17000, rx)    # File ID packing, routing, reservation & rollback 0x40881BFC / 0x4088A1D4
    map_rom(0x40E6E000, 0x6000, rx)     # Member builder 0x40E6E6B4
    map_rom(0x40E97000, 0x19000, rx)    # 0x40E98974, 0x40EA5AA0, 0x40EAE0B4
    map_rom(0x40EF6000, 0x4000, rx)     # 0x40EF69B8 category classification
    map_rom(0x40F4C000, 0x23000, rx)    # 0x40F4C5E8, 0x40F57710, 0x40F69740, 0x40F6A5B4..AA3C, 0x40F6D52C
    map_rom(0x41031000, 0x2000, rx)     # 0x41031AB8/AE0/B0C & 0x41031F08
    map_rom(0x42CC4000, 0x5000, ro)     # Restriction flag tables 0x42CC4550 & 0x42CC68B0
    map_rom(DATA_VA, DATA_BYTES, rw)

    # Synthetic RAM regions
    scratch = 0x100000
    cpu.mem_map(scratch, 0x40000, rw)
    # Map stock BSS globals used by sliced functions
    for ram_base, ram_sz in (
        (0x0A03CF2000, 0x8000),   # 0x0A03CF27C0, 0x0A03CF6C20, 0x0A03CF77BC
        (0x0A03D11000, 0x10000),  # 0x0A03D11488, 0x0A03D1C07C, 0x0A03D1C110, 0x0A03D1FB04, 0x0A03D1FC98
        (0x0A04A7F000, 0x3000),   # 0x0A04A7FEC0, 0x0A04A7FDB8, 0x0A04A800B8
        (0x0A04A9E000, 0x2000),   # 0x0A04A9EF88..EF90
    ):
        cpu.mem_map(ram_base, ram_sz, rw)

    # Stub executable pages for external helpers
    for stub_page in (0x403F8000, 0x40871000, 0x40D74000, 0x40FE7000, 0x4124E000):
        cpu.mem_map(stub_page, 0x2000, rx)

    stop = 0x40000000

    def put(va: int, val: int, n: int = 4) -> None:
        cpu.mem_write(va, val.to_bytes(n, "little"))

    def get(va: int, n: int = 4) -> int:
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(start: int, *args: int, end: int = stop, saved: dict[int, int] | None = None, sp: int | None = None) -> int:
        cpu.reg_write(reg.UC_ARM64_REG_SP, sp if sp is not None else (scratch + 0x3F000))
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        for i, v in enumerate(args):
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, v)
        for r_idx, v in (saved or {}).items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + r_idx, v)
        cpu.emu_start(start, end, count=8000)
        pc = cpu.reg_read(reg.UC_ARM64_REG_PC)
        require(pc == end, f"slice {start:#x} stopped at {pc:#x}, expected {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    # Dynamic stub state
    props: dict[int, int] = {}
    avail_cards = 2
    fail_second_member = False
    canceled_ids: list[int] = []
    reserved_ids: list[tuple[str, int]] = []
    prop_writes: list[tuple[int, int]] = []

    def stub_hook(m, addr, size, _ud):
        lr = m.reg_read(reg.UC_ARM64_REG_LR)
        if addr in (0x403F8D44, 0x40871970, 0x40E93814):
            pid = m.reg_read(reg.UC_ARM64_REG_X0) & 0xFFFFFFFF
            m.reg_write(reg.UC_ARM64_REG_X0, props.get(pid, 0))
        elif addr == 0x403F8D2C:
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr == 0x40FE7318:
            # Batch property read: copy from props dict using id array x0 -> out array x1, count w2
            ids_va = m.reg_read(reg.UC_ARM64_REG_X0)
            out_va = m.reg_read(reg.UC_ARM64_REG_X1)
            cnt = m.reg_read(reg.UC_ARM64_REG_X2) & 0xFFFFFFFF
            for i in range(cnt):
                pid = get(ids_va + i * 4)
                put(out_va + i * 4, props.get(pid, 0))
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr == 0x4124E640:
            # memset(x0, w1, x2)
            dst = m.reg_read(reg.UC_ARM64_REG_X0)
            val = m.reg_read(reg.UC_ARM64_REG_X1) & 0xFF
            ln = m.reg_read(reg.UC_ARM64_REG_X2)
            m.mem_write(dst, bytes([val]) * ln)
        elif addr == 0x40D74230:
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr == 0x40EA3A80:
            # record (prop_id, new_val) writes from 0x40EAE0B4
            id_va = m.reg_read(reg.UC_ARM64_REG_X1)
            val_va = m.reg_read(reg.UC_ARM64_REG_X2)
            prop_writes.append((get(id_va), get(val_va)))
            m.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif addr == 0x40E9DDEC:
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr in (0x40E72F30, 0x40E72F78, 0x40E72F98, 0x40E72FB8):
            # Size estimator stubs (distinguishable non-zero bytes per kind)
            sizes = {0x40E72F30: 6600000, 0x40E72FB8: 7000000, 0x40E72F78: 11000000, 0x40E72F98: 12000000}
            m.reg_write(reg.UC_ARM64_REG_X0, sizes[addr])
        elif addr == 0x4088A17C:
            m.reg_write(reg.UC_ARM64_REG_X0, avail_cards)
        elif addr == 0x4088A6AC:
            # Assign synthetic folder=100, file=1 into each slot's IDs in x1
            out = m.reg_read(reg.UC_ARM64_REG_X1)
            ng = get(out)
            for g in range(ng):
                base = out + 4 + g * 12
                mc = get(base)
                for j in range(mc):
                    old = get(base + 4 + j * 4)
                    # set folder=100 (bits 28:19), file=1 (bits 18:5)
                    new_id = (old & 0xE000001F) | (100 << 19) | (1 << 5)
                    put(base + 4 + j * 4, new_id)
            m.reg_write(reg.UC_ARM64_REG_X0, 0x04320080)
        elif addr == 0x4088A85C:
            m.reg_write(reg.UC_ARM64_REG_X0, 0x04320080)
        elif addr == 0x4088AB80:
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr in (0x4088878C, 0x40888790, 0x4088A66C, 0x4088AA64, 0x4088A9FC, 0x4088AA7C, 0x4087FCA4, 0x40890BB0):
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif addr == 0x4087B380:
            fid = m.reg_read(reg.UC_ARM64_REG_X2) & 0xFFFFFFFF
            reserved_ids.append(("m0", fid))
            m.reg_write(reg.UC_ARM64_REG_X0, 0x04320080)
        elif addr == 0x4087B6B0:
            fid = m.reg_read(reg.UC_ARM64_REG_X1) & 0xFFFFFFFF
            reserved_ids.append(("m1", fid))
            m.reg_write(reg.UC_ARM64_REG_X0, 0x04320089 if fail_second_member else 0x04320080)
        elif addr == 0x4087C3E8:
            fid = m.reg_read(reg.UC_ARM64_REG_X1) & 0xFFFFFFFF
            canceled_ids.append(fid)
            m.reg_write(reg.UC_ARM64_REG_X0, 0x04320080)
        elif addr in (0x403A92F4, 0x403AB8B8, 0x403ADFFC, 0x403A97D8):
            # Other Flag 0x1B predicates (non-HSFC+ reasons) -> 0 so we isolate pred[0x2F] 0x403AFB30
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        else:
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
        m.reg_write(reg.UC_ARM64_REG_PC, lr)

    for va in (
        0x403F8D44, 0x403F8D2C, 0x40871970, 0x40E93814, 0x40FE7318, 0x4124E640,
        0x40D74230, 0x40EA3A80, 0x40E9DDEC,
        0x40E72F30, 0x40E72F78, 0x40E72F98, 0x40E72FB8,
        0x4088A17C, 0x4088A6AC, 0x4088A85C, 0x4088AB80, 0x4088878C, 0x40888790,
        0x4088A66C, 0x4088AA64, 0x4088A9FC, 0x4088AA7C, 0x4087FCA4, 0x40890BB0,
        0x4087B380, 0x4087B6B0, 0x4087C3E8,
        0x403A92F4, 0x403AB8B8, 0x403ADFFC, 0x403A97D8,
    ):
        cpu.hook_add(uc.UC_HOOK_CODE, stub_hook, begin=va, end=va)

    # --- Slice 1: Category A+0 classification in 0x40EF6B6C..0x40EF6BA4 ---
    a_buf = scratch + 0x1000
    for p208c, p2100, p2026, exp_cat in (
        (0, 1, 6, 3),  # C15 -> category 3
        (0, 1, 3, 3),  # C30 -> category 3
        (0, 1, 2, 0),  # Normal CH+ -> category 0
        (0, 0, 6, 0),  # Single-shot with stale 0x2026=6 -> category 0
        (1, 1, 6, 1),  # Special/override 0x208C=1 overrides HSFC+ -> category 1
    ):
        put(0x0A03D11488 + 0x174, p208c)
        put(0x0A03D11488 + 0x264, p2100)
        put(0x0A03D11488 + 0x268, p2026)
        put(a_buf, 0xDEAD)
        run(0x40EF6B6C, end=0x40EF6BA4, saved={19: a_buf})
        got = get(a_buf)
        require(got == exp_cat, f"Slice 1 {(p208c,p2100,p2026)}: got {got}, exp {exp_cat}")
    print("Unicorn Slice 1: 0x40EF6B6C category A+0 classification (C15/C30=3, CH+=0, S=0, 0x208C=1->1)")

    # --- Slice 2: Pre-shutter movie-recording overwrite at 0x40F4C5E8..0x40F4C644 ---
    for mov_state, exp_cat, exp_qmode in ((0, 3, 0), (1, 3, 0), (2, 0, 3), (3, 0, 3)):
        put(0x0A03D1C07C, mov_state)
        put(a_buf + 0x00, 3)
        put(a_buf + 0x378, 1)
        put(a_buf + 0x3B0, 5)
        put(a_buf + 0x3B4, 6)
        put(a_buf + 0x3B8, 0)  # RAW+JPEG
        put(a_buf + 0x3BC, 1)
        run(0x40F4C5E8, end=0x40F4C644, saved={19: a_buf})
        require(get(a_buf) == exp_cat and get(a_buf + 0x3B8) == exp_qmode,
                f"Slice 2 mov_state={mov_state}: cat={get(a_buf)}, mode={get(a_buf+0x3B8)}")
    print("Unicorn Slice 2: 0x40F4C5E8 movie-recording overwrite (state 0/1 preserves cat=3, state 2/3 forces cat=0 & A+0x3B8=3)")

    # --- Slice 3: Alternate assembler 0x40E98974 mode 0 vs mode 3 (0x40E98BFC) ---
    props.clear()
    props[0x272B] = 1  # RAW in 0x272B
    out_alt = scratch + 0x3000
    cpu.mem_write(out_alt, bytes(0x60))
    run(0x40E98974, 0, out_alt)
    require(get(out_alt + 0x18) == 1, f"Slice 3 mode 0 got {get(out_alt + 0x18)}")
    cpu.mem_write(out_alt, bytes(0x60))
    run(0x40E98974, 3, out_alt)
    require(get(out_alt + 0x18) == 3, f"Slice 3 mode 3 got {get(out_alt + 0x18)}")
    print("Unicorn Slice 3: 0x40E98974 mode 0 -> out+0x18=prop[0x272B] (1), mode 3 (0x40E98BFC) -> hardcoded 3")

    # --- Slice 4: Effective 0x201A derivation in 0x40EAE498..0x40EAE540 ---
    # Test normal pref 0x06000502=0 (RAW+JPEG) under C15 (6,1), C30 (3,1), CH+ (2,1), Single (0,0)
    snap = 0x0A03CF6C20
    sp_base = scratch + 0x3E000
    for speed, rel_mode, exp_201a in ((6, 1, 3), (3, 1, 3), (2, 1, 0), (0, 0, 0)):
        prop_writes.clear()
        cpu.mem_write(snap, bytes(0x400))
        put(snap + 0x1C, 0)       # shooting mode = normal
        put(snap + 0x58, 0)       # HDR = off
        put(sp_base + 0x80, rel_mode)
        put(sp_base + 0x64, 0)    # w12 = 0
        put(sp_base + 0x48, 0xFF) # prev 0x201A sentinel != new
        put(sp_base + 0x98, 0x201A)
        run(
            0x40EAE498,
            end=0x40EAE540,
            sp=sp_base,
            saved={0: 0, 8: 0, 12: 0, 19: speed, 21: 3, 27: scratch + 0x4000, 28: snap, 29: 0},
        )
        require(prop_writes == [(0x201A, exp_201a)], f"Slice 4 {(speed,rel_mode)}: {prop_writes}")
    print("Unicorn Slice 4: 0x40EAE498 derives 0x201A=3 for C15/C30 and restores 0x201A=0 (from 0x06000502) for CH+/Single")

    # --- Slice 5: d3 pre-capture & post-capture frame counts (0x40F6D52C & 0x40F69740) ---
    for code, fps, exp_pre in ((3, 30, (0, 9, 15, 30)), (4, 120, (0, 36, 60, 120)), (5, 60, (0, 18, 30, 60)), (6, 15, (0, 5, 8, 15))):
        put(0x0A03D1FC98, code)
        got_pre = tuple(run(0x40F6D52C, d3) for d3 in (0, 1, 2, 3))
        got_post = tuple(run(0x40F69740, d3) for d3 in (0, 1, 2, 3))
        require(got_pre == exp_pre, f"Slice 5 pre code={code}: {got_pre}")
        require(got_post == (fps, fps * 2, fps * 3, 0x7FFFFFFF), f"Slice 5 post code={code}: {got_post}")
    print("Unicorn Slice 5: 0x40F6D52C & 0x40F69740 prove 0x2026: 3=C30, 4=C120, 5=C60, 6=C15")

    # --- Slice 6: Dual-card routing (0x4088A1D4) & partial-failure rollback (0x40881BFC) ---
    mlist = scratch + 0x5000
    id_out = scratch + 0x6000
    # RAW+JPEG member list: count=2, entry0=(kind=0 [JPEG], 6.6MB), entry1=(kind=2 [RAW], 11MB)
    cpu.mem_write(mlist, bytes(0x40))
    put(mlist + 0x00, 2)
    put(mlist + 0x08, 0)
    put(mlist + 0x10, 6600000, 8)
    put(mlist + 0x18, 2)
    put(mlist + 0x20, 11000000, 8)

    put(0x0A04A9EF88, 0)  # active slot = Slot 1
    put(0x0A04A9EF8C, 0)  # primary slot = Slot 1

    # 6a. Single card (avail=1, role=Overflow=0) -> 1 group, 2 members on slot 0
    avail_cards = 1
    put(0x0A04A9EF90, 0)
    cpu.mem_write(id_out, bytes(0x40))
    require(run(0x4088A1D4, mlist, 0, id_out) == 0x04320080, "6a rc")
    require((get(id_out), get(id_out + 4), get(id_out + 8) & 0xF, get(id_out + 12) & 0xF) == (1, 2, 0, 2), "6a ids")

    # 6b. Overflow with 2 cards (avail=2, role=0) -> STILL 1 group (active slot 0)
    avail_cards = 2
    put(0x0A04A9EF90, 0)
    cpu.mem_write(id_out, bytes(0x40))
    require(run(0x4088A1D4, mlist, 0, id_out) == 0x04320080, "6b rc")
    require((get(id_out), get(id_out + 4)) == (1, 2), "6b overflow 1 group")

    # 6c. Backup with 2 cards (avail=2, role=1) -> 2 groups x 2 members (Slot 0 + Slot 1)
    put(0x0A04A9EF90, 1)
    cpu.mem_write(id_out, bytes(0x40))
    require(run(0x4088A1D4, mlist, 0, id_out) == 0x04320080, "6c rc")
    require((get(id_out), get(id_out + 4), get(id_out + 16)) == (2, 2, 2), "6c backup 2x2")
    require(((get(id_out + 8) >> 29) & 3) == 0 and ((get(id_out + 20) >> 29) & 3) == 1, "6c slots 0 & 1")

    # 6d. RAW primary + JPEG secondary (avail=2, role=2) -> 2 groups x 1 member (Slot 0 RAW, Slot 1 JPEG)
    put(0x0A04A9EF90, 2)
    cpu.mem_write(id_out, bytes(0x40))
    require(run(0x4088A1D4, mlist, 0, id_out) == 0x04320080, "6d rc")
    require((get(id_out), get(id_out + 4), get(id_out + 16)) == (2, 1, 1), "6d split 2x1")
    require((get(id_out + 8) >> 29, get(id_out + 8) & 0xF) == (0, 2), "6d slot0=RAW")
    require((get(id_out + 20) >> 29, get(id_out + 20) & 0xF) == (1, 0), "6d slot1=JPEG")

    # 6e. Partial failure rollback in 0x40881BFC: member 1 (0x4087B6B0) fails -> cancels member 0 via 0x4087C3E8 & zeroes [id_out]
    avail_cards = 1
    put(0x0A04A9EF90, 0)
    cpu.mem_write(id_out, bytes(0x40))
    run(0x4088A1D4, mlist, 0, id_out)
    put(0x0A04A7FEC0, scratch + 0x7000, 8)
    fail_second_member = True
    canceled_ids.clear()
    reserved_ids.clear()
    rc = run(0x40881BFC, 1, scratch + 0x7100, scratch + 0x7200, mlist, scratch + 0x7300, scratch + 0x7400, id_out)
    require(rc == 0x04320089, f"6e expected error 0x04320089, got {rc:#x}")
    require(len(reserved_ids) == 2 and len(canceled_ids) == 1 and canceled_ids[0] == reserved_ids[0][1],
            f"6e rollback mismatch: reserved={reserved_ids} canceled={canceled_ids}")
    require(get(id_out) == 0, f"6e id_out count not zeroed: {get(id_out)}")
    print("Unicorn Slice 6: 0x4088A1D4 routing (single/overflow/backup/split) & 0x40881BFC atomic rollback via 0x4087C3E8")

    # --- Slice 7: Local Q non-escape proof in 0x40E6E6B4 + Estimation divergence (0x40F6A624 vs 0x40F6A920) ---
    m_buf = scratch + 0x8000
    q_local = scratch + 0x9000
    out_list = scratch + 0xA000
    cpu.mem_write(m_buf, bytes(0x400))
    cpu.mem_write(q_local, bytes(0xA0))
    cpu.mem_write(out_list, bytes(0x200))
    put(m_buf, 3)            # category 3
    put(q_local + 0x28, 0)   # RAW+JPEG
    total = run(0x40E6E6B4, m_buf, q_local, 0, out_list)
    require(total == 6600000 + 11000000 and get(out_list) == 2, f"Slice 7a total={total}, cnt={get(out_list)}")
    # Verify Q pointer never escaped into out_list or m_buf
    for base, ln in ((out_list, 0x200), (m_buf, 0x400)):
        for off in range(0, ln, 8):
            val = get(base + off, 8)
            require(not (q_local <= val < q_local + 0xA0), f"Q pointer escaped at {base+off:#x}: {val:#x}")

    # 7b. Estimation site 0x40F6A624 (0x40F6A6E8) sets M+0x130=1 and Q+0x28=3 -> 1 member, kind 4 (JPEG-special)
    est_a = scratch + 0xA400
    cpu.mem_write(est_a, bytes(0x100))
    put(0x0A03D1FB04 + 0x164, 0)
    run(0x40F6A624, est_a)
    require(get(est_a) == 1 and get(est_a + 8) == 4, f"7b 0x40F6A624 expected (1, 4), got ({get(est_a)}, {get(est_a + 8)})")

    # 7c. Estimation site 0x40F6A920 (0x40F6AA3C) tracks [0x0A03D1FB04+0xBC] (populated from 0x201A)
    est_b = scratch + 0xA600
    for q28, exp_kinds in ((3, [0]), (0, [0, 2]), (1, [2])):
        cpu.mem_write(est_b, bytes(0x100))
        put(0x0A03D1FB04 + 0xBC, q28)
        put(0x0A03D1FB04 + 0x124, 0)
        run(0x40F6A920, m_buf, 0, est_b)
        cnt = get(est_b)
        kinds = [get(est_b + 8 + i * 16) for i in range(cnt)]
        require(kinds == exp_kinds, f"7c q28={q28} -> {kinds}")
    print("Unicorn Slice 7: 0x40E6E6B4 local Q non-escape proved; 0x40F6A624 hardcoded JPEG vs 0x40F6A920 tracks 0x201A")

    # --- Slice 8: UI Greying (0x403A8D28 Flag 0x1B vs sentinel 0x248) & Effective HUD Reader (0x4083F18C) ---
    require(run(0x403A8D28, 0x248, 0) == 0, "Slice 8 sentinel 0x248 must return 0")
    for p2100, p2026, p208c, exp_1b, exp_hsfc in (
        (1, 6, 0, 1, 1),  # C15 -> Flag 0x1B locked, UI HSFC=1
        (1, 3, 0, 1, 1),  # C30 -> Flag 0x1B locked, UI HSFC=1
        (1, 2, 0, 0, 0),  # CH+ -> unlocked, UI HSFC=0
        (0, 6, 0, 0, 0),  # Single-shot (even if stale 0x2026=6) -> unlocked, UI HSFC=0
        (1, 6, 1, 1, 0),  # 0x208C=1 -> 0x403AFB30 still locks 0x1B, but 0x403B7548 returns 0!
    ):
        props[0x2100], props[0x2026], props[0x208C] = p2100, p2026, p208c
        require(run(0x403A8D28, 0x1B, 0) == exp_1b, f"Slice 8 Flag 0x1B {(p2100,p2026,p208c)}")
        require(get(0x0A02832228) == (0x2F if exp_1b else 0x1A2), f"Slice 8 reason code {get(0x0A02832228):#x}")
        require(run(0x403B7548) == exp_hsfc, f"Slice 8 0x403B7548 {(p2100,p2026,p208c)}")

    for p201a, p2019, p201c, exp_hud in (
        (3, 1, 0, 2),   # JPEG Normal (HSFC+ stock effective)
        (0, 1, 0, 10),  # RAW + JPEG Normal
        (1, 1, 0, 7),   # RAW-only
    ):
        props[0x201A], props[0x2019], props[0x201C], props[0x06000106] = p201a, p2019, p201c, 0
        require(run(0x4083F18C) == exp_hud, f"Slice 8 0x4083F18C {(p201a,p2019,p201c)}")
    print("Unicorn Slice 8: Flag 0x1B (0x403AFB30), sentinel 0x248, 0x403B7548, and 0x4083F18C HUD verified")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulate", action="store_true", help="Run Unicorn AArch64 instruction slices")
    args = parser.parse_args()
    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    verify_static(img)
    if args.emulate:
        emulate_slices(img)


if __name__ == "__main__":
    main()

"""R3 Read-only C1.20 static & Unicorn slice verification for file service,
last-read barriers, object ownership, destructors, cancellation, and refcount absence.

No firmware builds, ROM edits, device access, or patch output.
"""
from __future__ import annotations

import argparse
import struct
import sys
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


def _find_branch_callers_batch(text: bytes, targets: set[int]) -> dict[int, list[tuple[int, str]]]:
    out: dict[int, list[tuple[int, str]]] = {t: [] for t in targets}
    for off in range(0, len(text), 4):
        insn = struct.unpack_from("<I", text, off)[0]
        op = insn & 0xFC000000
        if op in (0x94000000, 0x14000000):
            imm = insn & 0x3FFFFFF
            if imm & 0x2000000:
                imm -= 0x4000000
            va = BASE + off
            tgt = va + imm * 4
            if tgt in out:
                out[tgt].append((va, "BL" if op == 0x94000000 else "B"))
    return out


def _find_ptr_refs(text: bytes, data: bytes, target_va: int) -> list[tuple[str, int]]:
    needle = struct.pack("<Q", target_va)
    refs: list[tuple[str, int]] = []
    for region, buf, base in (("text", text, BASE), ("data", data, DATA_VA)):
        idx = 0
        while True:
            idx = buf.find(needle, idx)
            if idx == -1:
                break
            refs.append((region, base + idx))
            idx += 8
    return refs


def verify_static(img: Image) -> None:
    text = img.read(BASE, DATA_OFFSET)
    data = img.read(DATA_VA, DATA_BYTES)

    # 1. File-service preparation & low-level writer call sites (Group 1 & Group 2)
    branch_checks = [
        # Prep trampolines & readers
        (0x406D49C0, 0x406CB94C, False),
        (0x406D49C4, 0x406CB9C8, False),
        (0x40E7EAE0, 0x406D49C4, True),   # Group 1 prep
        (0x40E7F104, 0x406D49C4, True),   # Group 2 prep
        (0x406CCB68, 0x40C7CDF8, True),   # RAW prep reads strip len from Y+0x58 metadata
        # Low-level write dispatch & workers
        (0x40E70CA0, 0x406D49C8, True),   # Group 1 worker -> write dispatch (w0=0)
        (0x40E70E84, 0x406D49C8, True),   # Group 2 worker -> write dispatch (w0=1)
        (0x40E70EAC, 0x40D328D0, True),   # Group 2 retry sleep (100 ms)
        (0x40E70EC8, 0x406D4A64, True),   # Group 2 cancel -> file_id_cancel
        (0x406D49F0, 0x406D5148, True),   # Group 1 pre-write trace
        (0x406D4A00, 0x406D5BAC, True),   # Group 1 low-level SD writer
        (0x406D4A2C, 0x406D6084, True),   # Group 2 low-level "P:" writer
        (0x406D4A60, 0x406D65E8, False),  # 50 ms deferred FAT flush
        (0x406D4A64, 0x406D6024, False),  # File ID cancel/abort helper
        (0x406D5DFC, 0x406D69BC, True),   # Group 1 chunk writer (mode 3)
        (0x406D5ED0, 0x406D69BC, True),   # Group 1 chunk writer (modes 0,1,2,4)
        (0x406D5F44, 0x40876A68, True),   # Group 1 unconditional FS close
        (0x406D6414, 0x406D6B14, True),   # Group 2 chunk writer (mode 3)
        (0x406D6514, 0x406D6B14, True),   # Group 2 chunk writer (modes 0,1,2,4)
        (0x406D6558, 0x402E4750, True),   # Group 2 unconditional VFS close
        # VFS write/close/flush & async zero-copy barrier
        (0x40876D64, 0x40876C30, False),  # FS write -> wrapper with 0x402E46D4
        (0x406D6B64, 0x402E46D4, True),   # Group 2 chunk write -> VFS op 0x1D
        (0x40876A84, 0x402E4750, True),   # FS close -> VFS op 0x1C
        (0x402E4738, 0x402E3CD4, True),   # VFS op 0x1D -> VFS RPC
        (0x402E35F8, 0x402E507C, True),   # VFS worker 0 (SD) op 0x1D
        (0x402E3A54, 0x402E507C, True),   # VFS worker 1 ("P:") op 0x1D
        (0x402E35A8, 0x402E4DCC, True),   # VFS worker 0 (SD) op 0x1C close
        (0x402E3A7C, 0x402E4DCC, True),   # VFS worker 1 ("P:") op 0x1C close
        (0x402E522C, 0x402E59A4, True),   # Small chunk -> stage memcpy
        (0x402E52C0, 0x402E5500, True),   # Large chunk -> direct zero-copy submit (w5=2)
        (0x402E5314, 0x402E5500, True),   # Unstaged large chunk -> direct zero-copy (w5=2)
        (0x402E5694, 0x402E5894, True),   # Increment in-flight & clear event bit
        (0x402E56B8, 0x40C00C74, True),   # Enqueue async msg 0x42091001
        (0x402E5CD0, 0x402E6C98, True),   # Async worker SD -> FAT write
        (0x402E6D30, 0x408CA7A4, True),   # FAT write -> FAT fs write
        (0x402E4F20, 0x40D31078, True),   # VFS close -> TWF_ANDW(0xE) barrier!
        (0x402E500C, 0x402E6AAC, True),   # VFS close -> FAT file close (no volume sync)
        # Deferred physical card flush
        (0x40E707F8, 0x406D4A60, True),   # Group 1 worker bit-1 (50 ms timer) -> flush
        (0x406D6650, 0x40876BEC, True),   # Flush -> drive flush
        (0x40876BEC, 0x4087EDA0, False),
        (0x4087EDB0, 0x402E4B30, True),   # Drive flush -> VFS op 0x20
        (0x402E368C, 0x402E4820, True),   # VFS worker 0 op 0x20
        (0x402E48D0, 0x402E6AF4, True),   # Op 0x20 -> FAT volume sync
        (0x402E6B1C, 0x408CB264, True),   # FAT volume sync impl
        # Stage 24 -> Stage 10 join barrier & early Y release
        (0x40E73CB4, 0x40E67ACC, True),   # Stage 10 wait on J+0x50 barrier
        (0x40E73CFC, 0x40E67A70, True),   # Stage 24 signal J+0x50 barrier
        (0x40E7F594, 0x410213CC, True),   # Stage 10 early Y free
        # E / IMB free (no refcount)
        (0x40E765E0, 0x41026488, True),   # TDEC early E release
        (0x40E719F8, 0x41026488, True),   # frame_dtor fallback E release
        (0x41026488, 0x4101F65C, False),  # he_strip_free -> pool_free
        (0x4101F684, 0x40CDD248, True),   # pool_free -> imb_free (direct free, no refcount)
        (0x40CDD2E0, 0x40CC906C, True),   # imb_free -> buddy/slab free
        (0x40CDD2F4, 0x4124E640, True),   # imb_free -> immediate memset(E, 0, sz)
        # Ring clear / pop / frame destroy
        (0x40F4E4A4, 0x40F4E578, True),
        (0x40F4E59C, 0x4103463C, True),
        (0x40F4E5A8, 0x40E6A18C, True),
        (0x40E6A1B0, 0x40E7190C, True),
        # Reservation cancellation 3-step chain
        (0x40F57DC0, 0x40E6C718, True),
        (0x40F57DCC, 0x408777B8, True),
        (0x40F57DD4, 0x40F47998, True),
        (0x40F668F4, 0x40E6C718, True),
        (0x40F66900, 0x408777B8, True),
        (0x40F66908, 0x40F47998, True),
        (0x40877830, 0x40882BAC, False),  # SD card class 1/2 cancel
        # P: callback registration & sync wait
        (0x40804A04, 0x402E4640, False),  # Registers 0x40804A08 at [0x0A02F9EFD0]
        (0x40804CD8, 0x4080462C, True),   # Synchronous wait for PTP transfer
        # Standby inhibit & active frame counter
        (0x40F66600, 0x40F4856C, True),   # Increment active frame counter [0x0A03D1F650]
        (0x40F4E4F4, 0x40CACA10, False),  # Clear standby inhibit bit 0x400
    ]
    for va, tgt, link in branch_checks:
        require(img.read(va, 4) == branch(va, tgt, link=link),
                f"Branch mismatch at {va:#x} -> {tgt:#x} (link={link})")

    # 2. Verify "P:" string for Group 2 low-level writer
    require(img.read(0x41F1C9F6, 3) == b"P:\x00", "Group 2 P: pipe path mismatch")

    # 3. Verify RAW chunk write order: [0, 5, 1, 8, 9, 10, 6, 7, 4] (chunk 4 = Y+0x68 LAST!)
    raw_chunks = [img.u32(0x43F569B0 + i * 4) for i in range(9)]
    require(raw_chunks == [0, 5, 1, 8, 9, 10, 6, 7, 4], f"Unexpected RAW chunk order {raw_chunks}")
    require(img.u64(0x43F568D8 + 4 * 8) == 0x406D6830, "Chunk 4 handler mismatch")

    # 4. Verify TWF_ORW (1) vs TWF_ANDW (2) in RTOS wait wrappers, and mask 0xE in VFS close
    require(img.u32(0x40D30FA0) == 0x320003E2, "0x40D30F88 wfmode=1 (TWF_ORW) mismatch")
    require(img.u32(0x40D31090) == 0x321F03E2, "0x40D31078 wfmode=2 (TWF_ANDW) mismatch")
    require(img.u32(0x402E4F18) == 0x321F0BE1, "VFS close mask 0xE (orr w1, wzr, #0xe) mismatch")

    # 5. Verify both prep callers ignore 0x406D49C4 return value (immediately overwrite w0)
    require(img.u32(0x40E7EAE4) == 0x321A03E0, "G1 prep does not overwrite w0 with 0x40")
    require(img.u32(0x40E7F108) == 0x2A1503E0, "G2 prep does not overwrite w0 with w21")

    # 6. Exhaustive xref counts (single pass over .text)
    xrefs = _find_branch_callers_batch(
        text,
        {0x40E7190C, 0x41026488, 0x410263D0, 0x410213CC, 0x40F4E460, 0x40F4E578},
    )
    dtor_callers = [v for v, _ in xrefs[0x40E7190C]]
    expected_dtor = [
        0x40E6A12C, 0x40E6A1B0, 0x40E6AF98, 0x40E6B790,
        0x40E6C470, 0x40E6C6D4, 0x40E6C8DC, 0x40E6CAD0,
        0x40E6E3A4, 0x40E6F6C4, 0x40E6F9B4, 0x40E6FA54,
    ]
    require(dtor_callers == expected_dtor, f"frame_dtor callers mismatch: {[hex(x) for x in dtor_callers]}")
    require(not _find_ptr_refs(text, data, 0x40E7190C), "Unexpected ptr ref to 0x40E7190C")

    e_free_callers = [v for v, _ in xrefs[0x41026488]]
    require(e_free_callers == [0x40E66CC4, 0x40E66CF0, 0x40E719F8, 0x40E765E0],
            f"he_strip_free callers mismatch: {[hex(x) for x in e_free_callers]}")
    e_alloc_callers = [v for v, _ in xrefs[0x410263D0]]
    require(e_alloc_callers == [0x40E593D4], f"he_strip_alloc callers mismatch: {e_alloc_callers}")

    y_free_callers = [v for v, _ in xrefs[0x410213CC]]
    require(y_free_callers == [0x40E71B14, 0x40E7E7FC, 0x40E7F594],
            f"Y_free callers mismatch: {[hex(x) for x in y_free_callers]}")

    ring_clear_callers = [v for v, _ in xrefs[0x40F4E460]]
    require(ring_clear_callers == [0x40F3F3E8, 0x40F3F440, 0x40F434AC],
            f"ring_clear callers mismatch: {ring_clear_callers}")
    ring_pop_callers = [v for v, _ in xrefs[0x40F4E578]]
    require(ring_pop_callers == [0x40F43334, 0x40F438E8, 0x40F4E4A4],
            f"ring_pop_dtor callers mismatch: {ring_pop_callers}")

    # 7. Exhaustive scan of J+0x6560 accesses in backend 0x40E60000..0x40EA0000
    be = img.read(0x40E60000, 0x40000)
    j6560_accesses: list[tuple[int, str]] = []
    for off in range(0, len(be), 4):
        insn = struct.unpack_from("<I", be, off)[0]
        if (insn & 0xFF800000) == 0xF9000000 and ((insn >> 10) & 0xFFF) == (0x6560 // 8):
            j6560_accesses.append((0x40E60000 + off, "LDR" if (insn & 0x00400000) else "STR"))
    expected_j6560 = [
        (0x40E6A768, "STR"), (0x40E6A9B8, "STR"), (0x40E6BA6C, "STR"), (0x40E72488, "STR"),
        (0x40E7638C, "LDR"), (0x40E765D4, "LDR"), (0x40E76918, "LDR"),
        (0x40E7B400, "LDR"), (0x40E7B498, "LDR"), (0x40E7BABC, "LDR"), (0x40E7BB08, "LDR"),
        (0x40E8233C, "LDR"), (0x40E8238C, "LDR"),
    ]
    require(j6560_accesses == expected_j6560, f"J+0x6560 accesses mismatch: {j6560_accesses}")
    # Confirm 0x40E7B428..34 copies 40 bytes from [J+0x6560] via memcpy 0x4124E400
    require(img.read(0x40E7B434, 4) == branch(0x40E7B434, 0x4124E400, link=True),
            "0x40E7B434 memcpy from J+0x6560 mismatch")

    # 8. File manager idempotent cancel mask 0xE1 at 0x4087626C & active mask 0x10C at 0x40876018
    require(img.u32(0x4087626C) == 0x52801C29, "file_mgr_cancel idempotent mask 0xE1 mismatch")
    require(img.u32(0x40876018) == 0x5280218A, "file_mgr_abort active mask 0x10C mismatch")

    print(
        f"[R3 static PASS] {len(branch_checks)} branch/call sites, 12 frame_dtor callers, "
        f"4 he_strip_free callers, 3 Y_free callers, 13 J+0x6560 accesses, "
        f"RAW chunk order {raw_chunks}, VFS TWF_ANDW(0xE) barrier & cancel idempotency verified."
    )


def emulate_slices(img: Image) -> None:
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("Optional --emulate requires unicorn==2.1.4") from exc

    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
    for va, size, prot in (
        (0x406D4000, 0x4000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x40888000, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x40E6A000, 0x20000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x40F4E000, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x4101F000, 0x16000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x43F56000, 0x2000, uc.UC_PROT_READ),
        (DATA_VA, DATA_BYTES, uc.UC_PROT_READ),
    ):
        cpu.mem_map(va, (size + 4095) & ~4095, prot)
        cpu.mem_write(va, img.read(va, size))

    # Map runtime globals (0x0A03CE0000..0x0A03CE8000, 0x0A03D1A000..0x0A03D1D000) and stub/scratch pages
    for va, size in (
        (0x0A03CE0000, 0x8000),
        (0x0A03D1A000, 0x3000),
        (0x00100000, 0x40000),
        (0x40D30000, 0x3000),
        (0x40C00000, 0x1000),
        (0x40C7A000, 0x2000),
        (0x40CDD000, 0x1000),
        (0x40F48000, 0x1000),
    ):
        cpu.mem_map(va, size, uc.UC_PROT_READ | uc.UC_PROT_WRITE | uc.UC_PROT_EXEC)

    stop = 0x40000000
    scratch = 0x00100000
    job = scratch + 0x0000       # 0x8000 B
    frame = scratch + 0x8000     # 0x2000 B
    meta = scratch + 0xA000      # 0x4000 B
    streams = scratch + 0xE000   # 0x2000 B
    e_obj = scratch + 0x10000    # 0x1000 B
    tmp_base = scratch + 0x11000
    out_buf = scratch + 0x18000
    stack_top = scratch + 0x3F000

    def put(va: int, val: int, n: int = 4) -> None:
        cpu.mem_write(va, val.to_bytes(n, "little"))

    def get(va: int, n: int = 4) -> int:
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(start: int, *args: int, end: int = stop, saved: dict[int, int] | None = None, max_insns: int = 8000) -> int:
        cpu.reg_write(reg.UC_ARM64_REG_SP, stack_top)
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        for idx, val in {**dict(enumerate(args)), **(saved or {})}.items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + idx, val)
        cpu.emu_start(start, end, count=max_insns)
        require(cpu.reg_read(reg.UC_ARM64_REG_PC) == end,
                f"slice {start:#x} stopped at {cpu.reg_read(reg.UC_ARM64_REG_PC):#x} != {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    # Stub state
    events: list[tuple] = []
    wait_behavior = {"rc": 1, "bits": 1}
    g2_write_returns: list[int] = []

    def stub_handler(machine, address, size, user_data):
        x0 = machine.reg_read(reg.UC_ARM64_REG_X0)
        x1 = machine.reg_read(reg.UC_ARM64_REG_X1)
        x2 = machine.reg_read(reg.UC_ARM64_REG_X2)
        if address == 0x41026488:
            events.append(("e_free", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x410213CC:
            events.append(("y_free", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x410256AC:
            events.append(("tmp_free", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x40D30FE8:
            # timed wait: x2 = &out_bits
            put(x2, wait_behavior["bits"])
            events.append(("wait_evt", x0, x1, wait_behavior["rc"], wait_behavior["bits"]))
            machine.reg_write(reg.UC_ARM64_REG_X0, wait_behavior["rc"])
        elif address == 0x40D30F10:
            events.append(("set_evt", x0, x1))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40D30F4C:
            events.append(("clr_evt", x0, x1))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40D328D0:
            events.append(("sleep_ms", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x406D49C8:
            rc = g2_write_returns.pop(0) if g2_write_returns else 0
            events.append(("low_write", x0, x1, x2, rc))
            machine.reg_write(reg.UC_ARM64_REG_X0, rc)
        elif address == 0x406D4A64:
            events.append(("file_cancel", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 1)
        elif address == 0x40E6A18C:
            events.append(("be_destroy", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40F4862C:
            events.append(("meta_free", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40D316CC:
            events.append(("heap_free", x0))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40E85BCC or address == 0x40E85C1C:
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x40E82624:
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        elif address == 0x408882A4:
            # Return class 4 (normal PC/file class != 6)
            machine.reg_write(reg.UC_ARM64_REG_X0, 4)
        elif address == 0x40000100:
            events.append(("trace_cb", x0, x1))
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        else:
            machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        machine.reg_write(reg.UC_ARM64_REG_PC, machine.reg_read(reg.UC_ARM64_REG_LR))

    stub_addrs = (
        0x41026488, 0x410213CC, 0x410256AC,
        0x40D30FE8, 0x40D30F10, 0x40D30F4C, 0x40D328D0, 0x40D316CC,
        0x406D49C8, 0x406D4A64,
        0x40E6A18C, 0x40F4862C, 0x40E85BCC, 0x40E85C1C, 0x40E82624,
        0x408882A4,
        0x40000100,
    )
    cpu.mem_map(0x40000000, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
    for va in stub_addrs:
        cpu.hook_add(uc.UC_HOOK_CODE, stub_handler, begin=va, end=va)

    # Point trace callback [0x0A03CE3268] to stub 0x40000100
    put(0x0A03CE3268, 0x40000100, 8)

    # --- Slice 1: RAW chunk 4 borrows Y+0x68 (= E+0x40) zero-copy ---
    entry = job + 0xC0
    raw_strip_va = 0x0850000000
    raw_strip_len = 9186816
    put(streams + 0x58 + 0x10, raw_strip_va, 8)  # Y+0x68 = E+0x40
    put(entry + 0x00, streams + 0x58, 8)         # entry[0] = Y+0x58
    put(entry + 0x48 + 0x10, entry, 8)           # [entry+0x48 + 0x10] = entry
    put(entry + 0x48 + 0x50, raw_strip_len, 4)   # [entry+0x48 + 0x50] = RAW length
    cid = run(0x406D66AC, 1, 8)                  # 9th chunk (index 8) of mode 1 RAW
    require(cid == 4, f"Expected last RAW chunk ID 4, got {cid}")
    rc = run(0x406D6738, 1, entry + 0x48, cid, out_buf)
    require(rc == 0, f"chunk 4 extractor failed rc={rc}")
    require(get(out_buf, 8) == raw_strip_va and get(out_buf + 8, 4) == raw_strip_len and get(out_buf + 12, 4) == 0,
            "chunk 4 did not return borrowed raw_strip_va/len")
    print(f"Unicorn Slice 1 PASS: RAW chunk[8] -> id=4 borrows {raw_strip_va:#x} ({raw_strip_len} B, pad=0)")

    # --- Slice 2: Group 1 (0x40E7F2EC) & Group 2 (0x40E7F48C) wait: normal / loop / timeout / bit-31 abort ---
    put(job + 0x18, frame, 8)
    put(frame + 0x710, meta, 8)
    put(meta + 0x2494, 2)  # both Group 1 & Group 2 active
    for grp, wait_fn, slot_va, cnt_off in (
        ("G1", 0x40E7F2EC, 0x0A03CE6B50, 0xBC),
        ("G2", 0x40E7F48C, 0x0A03CE6B58, 0xC20),
    ):
        # 2a. Normal completion with 1 member remaining -> clears slot, returns 2
        put(slot_va, job, 8)
        put(job + cnt_off, 1)
        wait_behavior.update(rc=1, bits=1)
        rc = run(wait_fn, job)
        require(rc == 2 and get(slot_va, 8) == 0, f"{grp} remaining>0 mismatch rc={rc}")
        # 2b. Normal completion with 0 remaining -> clears slot, returns 0
        put(slot_va, job, 8)
        put(job + cnt_off, 0)
        rc = run(wait_fn, job)
        require(rc == 0 and get(slot_va, 8) == 0, f"{grp} done mismatch rc={rc}")
        # 2c. Timeout (rc=0) -> returns 1 AND LEAVES slot_va NON-NULL!
        put(slot_va, job, 8)
        wait_behavior.update(rc=0, bits=0)
        rc = run(wait_fn, job)
        require(rc == 1 and get(slot_va, 8) == job, f"{grp} timeout must leave in-flight ptr non-null")
        # 2d. Bit-31 abort -> sleeps 1 ms, returns 1 AND LEAVES slot_va NON-NULL!
        events.clear()
        put(slot_va, job, 8)
        wait_behavior.update(rc=1, bits=0x80000000)
        rc = run(wait_fn, job)
        require(rc == 1 and get(slot_va, 8) == job and ("sleep_ms", 1) in events,
                f"{grp} bit-31 abort mismatch")
    print("Unicorn Slice 2 PASS: G1/G2 wait returns 2/0 on done (clears slot), 1 on timeout/bit-31 (leaves slot non-null)")

    # --- Slice 3: Stage 10 early Y release (0x40E7F578) before frame_dtor (0x40E7190C) ---
    cpu.mem_write(frame, bytes(0x800))
    cpu.mem_write(meta, bytes(0x400))
    put(job + 0x18, frame, 8)
    put(frame + 0x710, meta, 8)
    put(frame + 0x620, streams, 8)       # Y
    put(frame + 0x6C0, e_obj, 8)         # E
    put(frame + 0x628, tmp_base + 0x10, 8)  # leftover G1 temp obj
    put(frame + 0x648, tmp_base + 0x20, 8)  # leftover G2 temp obj
    events.clear()
    rc = run(0x40E7F578, job)
    require(rc == 0 and get(frame + 0x620, 8) == 0, "Stage 10 early Y release failed")
    require(("y_free", streams) in events and ("e_free", e_obj) not in events, "Stage 10 should free Y only")
    # Now run frame_dtor 0x40E7190C: Y is ALREADY NULL; E and leftover temps are freed
    events.clear()
    run(0x40E7190C, frame)
    require(get(frame + 0x6C0, 8) == 0, "dtor did not clear E")
    require(("e_free", e_obj) in events, "dtor did not free E")
    require(("y_free", streams) not in events, "dtor double-freed already-null Y")
    require(("tmp_free", tmp_base + 0x10) in events and ("tmp_free", tmp_base + 0x20) in events,
            "dtor did not free leftover G1/G2 temp objs")
    print("Unicorn Slice 3 PASS: Stage 10 frees Y early (R+0x620=0); frame_dtor sees Y==NULL and frees E + leftover temps")

    # --- Slice 4: Ring pop (0x40F4E578) decrements counter even when 0x4103463C fails (negative case) ---
    put(0x0A03D1BCE4, 5)
    events.clear()
    # Frame with M == NULL fails 0x4103463C check
    put(frame + 0x710, 0, 8)
    run(0x40F4E578, frame)
    require(get(0x0A03D1BCE4) == 4 and not events, "ring_pop with NULL M must skip destroy yet decrement count")
    # Frame with M != NULL passes 0x4103463C -> calls 0x40E6A18C + meta_free + heap_free and decrements count
    put(frame + 0x710, meta, 8)
    run(0x40F4E578, frame)
    require(get(0x0A03D1BCE4) == 3 and ("be_destroy", frame) in events, "ring_pop valid frame mismatch")
    print("Unicorn Slice 4 PASS: 0x40F4E578 decrements [0x0A03D1BCE4] even when 0x4103463C fails (count==0 != freed)")

    # --- Slice 5: Group 2 worker (0x40E70D58) retry re-reads same entry & cancel calls 0x406D4A64 ---
    cpu.mem_write(job, bytes(0x1800))
    cpu.mem_write(frame, bytes(0x800))
    cpu.mem_write(meta, bytes(0x2600))
    put(job + 0x18, frame, 8)
    put(frame + 0x710, meta, 8)
    put(meta + 0x2494, 2)
    put(frame + 0x620, streams, 8)
    put(job + 0xC20, 1)  # 1 Group-2 member
    g2_entry = job + 0xC28
    put(g2_entry + 0x48, 0x03200022)  # synthetic RAW file ID (kind 2 -> mode 1)
    put(frame + 0x40, 0x03200022)
    put(frame + 0x648, tmp_base + 0x30, 8)
    put(0x0A03CE6B58, job, 8)
    put(0x0A03CE3280, 0)  # normal run (not paused/cancelled)
    g2_write_returns[:] = [2, 0]  # First attempt returns 2 (retry!), second attempt returns 0 (success)
    events.clear()
    run(0x40E70D58, 1)
    writes = [e for e in events if e[0] == "low_write"]
    require(len(writes) == 2 and writes[0][:4] == ("low_write", 1, 1, g2_entry + 0x48)
            and writes[1][:4] == ("low_write", 1, 1, g2_entry + 0x48),
            f"G2 retry did not re-read same entry: {writes}")
    require(("sleep_ms", 100) in events and ("tmp_free", tmp_base + 0x30) in events,
            f"G2 retry missing 100ms sleep or temp free: {events}")
    require(get(job + 0xC20) == 0 and (get(job + 0xB4) & 4) == 4, "G2 completion state mismatch")
    # Now test Group 2 global cancel flag [0x0A03CE3280] = 2 -> calls 0x406D4A64(file_id) instead of write!
    put(job + 0xC20, 1)
    put(frame + 0x648, tmp_base + 0x40, 8)
    put(0x0A03CE3280, 2)
    events.clear()
    run(0x40E70D58, 1)
    require(("file_cancel", 0x03200022) in events and not any(e[0] == "low_write" for e in events),
            f"G2 cancel flag did not invoke 0x406D4A64: {events}")
    print("Unicorn Slice 5 PASS: Group 2 worker retries on rc=2 (100 ms sleep + re-reads entry+0x48), cancels via 0x406D4A64 on flag=2")

    # --- Slice 6: Negative case — passing NULL to 0x4101F65C faults at 0x4101F670 ---
    faulted = False
    try:
        run(0x4101F65C, 0, max_insns=20)
    except uc.UcError:
        faulted = (cpu.reg_read(reg.UC_ARM64_REG_PC) == 0x4101F670)
    require(faulted, "Expected NULL E to fault at 0x4101F670 (ldr w1, [x19, #0x10])")
    print("Unicorn Slice 6 PASS: Negative case confirmed — 0x4101F65C(NULL) faults at 0x4101F670")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulate", action="store_true", help="Run Unicorn 2.1.4 AArch64 instruction slices")
    args = parser.parse_args()
    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    verify_static(img)
    if args.emulate:
        emulate_slices(img)


if __name__ == "__main__":
    main()

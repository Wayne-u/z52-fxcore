"""Read-only C1.20 MAIN R4 verification: NEF descriptors, previews, metadata & handoff.

Strictly offline analysis over local/unpacked_z52/eg2270_0120i0.bi (stripped of trailing 2B CRC16).
No firmware edits, no build artifacts, no hardware access.
"""
from __future__ import annotations

import argparse
import hashlib
import json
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

# ---------------------------------------------------------------------------
# Static ROM inspection
# ---------------------------------------------------------------------------


def parse_pipeline_table(img: Image, base: int) -> dict[int, dict]:
    """Decode all non-null stage descriptors in the 11x15 (165-entry) backend table."""
    stages: dict[int, dict] = {}
    for idx in range(0x528 // 8):
        desc = img.u64(base + idx * 8)
        if not desc:
            continue
        act_ptr = img.u64(desc + 0x28)
        acts: list[tuple[int, int, int, int]] = []
        if act_ptr:
            for k in range(0x1E0 // 0x18):
                a0 = img.u64(act_ptr + k * 0x18 + 0x00)
                a8 = img.u64(act_ptr + k * 0x18 + 0x08)
                a10 = img.u64(act_ptr + k * 0x18 + 0x10)
                if a0 or a8 or a10:
                    acts.append((k, a0, a8, a10))
        stages[idx] = {
            "desc": desc,
            "row": idx // 15,
            "col": idx % 15,
            "f00": img.u64(desc + 0x00),
            "ctrl": img.u64(desc + 0x08),
            "cb20": img.u64(desc + 0x20),
            "act_ptr": act_ptr,
            "has_next": img.u64(desc + 0x48),
            "acts": acts,
        }
    return stages


def collect_callbacks(stages: dict[int, dict]) -> set[int]:
    cbs: set[int] = set()
    for st in stages.values():
        if 0x40E60000 <= st["cb20"] < 0x40E90000:
            cbs.add(st["cb20"])
        for _, _, _, fn in st["acts"]:
            if 0x40E60000 <= fn < 0x40E90000:
                cbs.add(fn)
    return cbs


def inspect_static(img: Image) -> None:
    print("=== R4 Static Inspection (Z5 II C1.20 MAIN) ===")

    # 1. Pipeline table field-by-field diff
    norm = parse_pipeline_table(img, 0xA02BE4FD0)
    tdec = parse_pipeline_table(img, 0xA02BE8518)
    norm_cbs = collect_callbacks(norm)
    tdec_cbs = collect_callbacks(tdec)
    common_cbs = norm_cbs & tdec_cbs
    norm_only_cbs = norm_cbs - tdec_cbs
    tdec_only_cbs = tdec_cbs - norm_cbs

    require(len(norm) == 22 and len(tdec) == 18, f"Stage count mismatch: {len(norm)}, {len(tdec)}")
    require(
        (len(norm_cbs), len(tdec_cbs), len(common_cbs)) == (76, 48, 45),
        f"Callback count mismatch: {(len(norm_cbs), len(tdec_cbs), len(common_cbs))}",
    )
    require(tdec_only_cbs == {0x40E76368, 0x40E76448, 0x40E77EEC}, f"Unexpected TDEC-only: {tdec_only_cbs}")
    print(
        f"Pipeline tables: normal={len(norm)} stages/{len(norm_cbs)} cbs, "
        f"TDEC={len(tdec)} stages/{len(tdec_cbs)} cbs, "
        f"common={len(common_cbs)}, norm_only={len(norm_only_cbs)}, tdec_only={len(tdec_only_cbs)}"
    )

    # Verify exact differing vs identical stage indices
    identical, differing, norm_only_idx = [], [], []
    for idx in sorted(set(norm) | set(tdec)):
        if idx not in tdec:
            norm_only_idx.append(idx)
            continue
        dn, dt = norm[idx], tdec[idx]
        if (dn["f00"], dn["ctrl"], dn["cb20"], dn["has_next"], dn["acts"]) == (
            dt["f00"],
            dt["ctrl"],
            dt["cb20"],
            dt["has_next"],
            dt["acts"],
        ):
            identical.append(idx)
        else:
            differing.append(idx)
    require(identical == [2, 3, 4, 7, 8, 9, 10, 17, 23, 24, 32], f"Identical stages mismatch: {identical}")
    require(differing == [0, 1, 5, 6, 20, 21, 36], f"Differing stages mismatch: {differing}")
    require(norm_only_idx == [15, 16, 50, 65], f"Normal-only stages mismatch: {norm_only_idx}")
    print(f"  Identical stages ({len(identical)}): {identical}")
    print(f"  Differing stages ({len(differing)}): {differing}")
    print(f"  Normal-only stages ({len(norm_only_idx)}): {norm_only_idx}")

    # Verify critical missing RAW/preview actions in TDEC
    for fn in (0x40E792F4, 0x40E79364, 0x40E7C948, 0x40E7C96C, 0x40E78E90):
        require(fn in norm_only_cbs, f"Expected {fn:#x} to be normal-only")
    # Verify common JPEG/preview actions present in TDEC
    for fn in (0x40E771D8, 0x40E77380, 0x40E78E00, 0x40E7C21C, 0x40E7C240, 0x40E7D6EC, 0x40E7D710):
        require(fn in common_cbs, f"Expected {fn:#x} in common set")

    # 2. Verify key BL instructions across Y-alloc, TENC, JPEG/preview, handoff, file-service & LUT
    bl_checks = [
        # Stage 4 (Y alloc + 2nd TENC) & Stage 20 (fallback Y alloc)
        (0x40E771F0, 0x41031AB8, "idx4 Y-alloc RAW mode check"),
        (0x40E771FC, 0x40E738C8, "idx4 Y-alloc predicate"),
        (0x40E77208, 0x40E772C0, "idx4 early Y alloc"),
        (0x40E77444, 0x40E738C8, "idx4 2nd-TENC trigger predicate"),
        (0x40E77594, 0x40E54DA8, "idx4 2nd-TENC config"),
        (0x40E7760C, 0x40E4F3E8, "idx4 2nd-TENC execute"),
        (0x40E78E14, 0x40E738C8, "idx20 Y-alloc predicate"),
        (0x40E78E28, 0x40E772C0, "idx20 Y-alloc call"),
        (0x40E77330, 0x41020C0C, "Y PID 0x3E allocator"),
        # Normal-only RAW backfill (idx 50 & 65)
        (0x40E79308, 0x40E79040, "idx50 RAW backfill"),
        (0x40E79378, 0x40E79040, "idx65 RAW backfill"),
        (0x40E791F8, 0x40E54C34, "backfill HE TENC path"),
        # Y layout initializers inside 0x41020CDC
        (0x41020D90, 0x410393D0, "Y+0x38 primary JPEG header init"),
        (0x41020F18, 0x41037B64, "Y+0x58 RAW header init (skips cat==3)"),
        (0x41020F60, 0x41039544, "Y+0xA0 JPEG 640x424 preview init"),
        (0x41020FA4, 0x41039508, "Y+0xC0 JPEG 1620x1080 preview init"),
        (0x41020FD0, 0x41039580, "Y+0xE0 160x120 EXIF thumb init"),
        (0x41021270, 0x410394A0, "Y+0x100 NEF full preview init (skips cat==3)"),
        (0x41021288, 0x41031B80, "Y+0x100->Y+0x38 alias reuse predicate"),
        (0x410212CC, 0x41039544, "Y+0x120 NEF 640x424 preview init"),
        (0x410212F8, 0x41039508, "Y+0x140 NEF 1620x1080 preview init"),
        (0x41021350, 0x41039798, "Y+0x158 aux map 1 init (skips cat==3)"),
        (0x41021388, 0x41039868, "Y+0x178 aux map 2 init (skips cat==3)"),
        # Stage 21/36 JPEG & preview encoders
        (0x40E7BDA4, 0x41031AE0, "BD50 primary JPEG mode gate (skips mode==1)"),
        (0x40E7BED0, 0x40E4D320, "BD50 primary JPEG HW encode -> Y+0x38"),
        (0x40E7C758, 0x41031B80, "C6A4 NEF full preview alias reuse check"),
        (0x40E7C860, 0x40E4D320, "C6A4 NEF full preview HW encode -> Y+0x100"),
        (0x40E7D164, 0x40E4D320, "CEA8 1620x1080 preview HW encode -> Y+0xC0/140"),
        (0x40E7D3F8, 0x40E4D320, "CEA8 640x424 preview HW encode -> Y+0xA0/120"),
        (0x40E7D5E8, 0x40E4D320, "D4F4 160x120 EXIF thumb HW encode -> Y+0xE0"),
        # Photo 3D LUT hook chain
        (0x40E4D498, 0x40C9C548, "JPEG encode worker -> HW driver"),
        (0x40C9C89C, 0x40C0D800, "Photo LUT jpeg_kick_0"),
        (0x40C9C8E4, 0x40C0D800, "Photo LUT jpeg_kick_1"),
        # Handoff windows (Group 1 & Group 2)
        (0x40E7EAB4, 0x40E7EB10, "Group 1 build entry"),
        (0x40E7EAE0, 0x406D49C4, "Group 1 file-service prepare"),
        (0x40E7F0D8, 0x40E7EB10, "Group 2 build entry"),
        (0x40E7F104, 0x406D49C4, "Group 2 file-service prepare"),
        (0x40E7F594, 0x410213CC, "Stage 10 Y free"),
        # File-service NEF prepare & chunk writer
        (0x406CC320, 0x406D5B48, "NEF prepare aux5 validity check"),
        (0x406CC35C, 0x406D5B48, "NEF prepare aux6 validity check"),
        (0x406CCC50, 0x406D5B48, "NEF prepare Y+0x140 validity check"),
        (0x406D5E84, 0x406D66AC, "NEF writer chunk type lookup"),
        (0x406D5E98, 0x406D6738, "NEF writer chunk iovec builder"),
        # FE->BE metadata copy
        (0x40F431B8, 0x41031CB8, "CaptureService FE->BE metadata copy"),
        (0x41031F7C, 0x41032324, "FE->BE Crop/ActiveArea copy"),
    ]
    for va, target, label in bl_checks:
        require(img.read(va, 4) == branch(va, target, link=True), f"BL mismatch at {va:#x} ({label})")
    print(f"Verified {len(bl_checks)} BL call sites against C1.20 MAIN.")

    # 3. Verify static tables (dims, compression, chunks, NEF IFD counts)
    comp_tbl = struct.unpack("<5I", img.read(0xA02BAF440, 20))
    require(comp_tbl == (0, 1, 2, 3, 3), f"Unexpected comp_tbl: {comp_tbl}")
    tenc_coeff = struct.unpack("<8I", img.read(0xA02AF5310, 32))
    require(tenc_coeff[2] == 30 and tenc_coeff[4] == 50, f"Unexpected TENC coeffs: {tenc_coeff}")
    fe_he_hdr = struct.unpack("<II", img.read(0xA02BB20B0, 8))
    require(fe_he_hdr == (3, 5), f"Unexpected FE HE hdr: {fe_he_hdr}")
    p1_dims = [struct.unpack("<HH", img.read(0xA02BAF594 + i * 4, 4)) for i in range(5)]
    p2_dims = [struct.unpack("<HH", img.read(0xA02BAF5BC + i * 4, 4)) for i in range(5)]
    require(p1_dims[0] == (640, 424) and p2_dims[0] == (1620, 1080), f"Preview dims mismatch: {p1_dims[0]}, {p2_dims[0]}")
    chunk_counts = struct.unpack("<5I", img.read(0x43F56970, 20))
    nef_chunks = struct.unpack("<9I", img.read(0x43F569B0, 36))
    require(chunk_counts == (6, 9, 4, 6, 6), f"Chunk counts mismatch: {chunk_counts}")
    require(nef_chunks == (0, 5, 1, 8, 9, 10, 6, 7, 4), f"NEF chunk order mismatch: {nef_chunks}")
    print(
        f"Tables verified: comp={comp_tbl}, TENC_k[2,4]=({tenc_coeff[2]},{tenc_coeff[4]}), "
        f"FE_HE={fe_he_hdr}, prev1={p1_dims[0]}, prev2={p2_dims[0]}, NEF_chunks={nef_chunks}"
    )


# ---------------------------------------------------------------------------
# Minimal TIFF / EXIF / MakerNote / C7D5 / SubIFD parser for Unicorn outputs
# ---------------------------------------------------------------------------


def parse_ifd(buf: bytes, offset: int, base: int = 0) -> tuple[dict[int, tuple[int, int, int]], int]:
    """Parse a little-endian TIFF IFD at `base + offset` -> ({tag: (type, count, val_u32)}, next_ifd)."""
    pos = base + offset
    count = struct.unpack_from("<H", buf, pos)[0]
    tags: dict[int, tuple[int, int, int]] = {}
    for i in range(count):
        tag, typ, cnt, val = struct.unpack_from("<HHII", buf, pos + 2 + i * 12)
        tags[tag] = (typ, cnt, val)
    next_ifd = struct.unpack_from("<I", buf, pos + 2 + count * 12)[0]
    return tags, next_ifd


def parse_nef_header(buf: bytes, chunk0_len: int, prev1_len: int, chunk1_off: int) -> dict:
    """Parse stock-generated NEF TIFF buffer (chunk0 + gap for prev1 + chunk1)."""
    require(buf[:4] == b"II*\x00", f"Bad TIFF magic: {buf[:4]!r}")
    ifd0_off = struct.unpack_from("<I", buf, 4)[0]
    ifd0, ifd1_off = parse_ifd(buf, ifd0_off)

    # SubIFDs (IFD0 tag 0x014A): 6 offsets -> SubIFD 10, 11, 12, 13, 14, 15
    _, sub_cnt, sub_off = ifd0[0x014A]
    sub_offs = list(struct.unpack_from(f"<{sub_cnt}I", buf, sub_off))
    subifds = [parse_ifd(buf, o)[0] if o else {} for o in sub_offs]

    # ExifIFD (IFD0 tag 0x8769)
    exif_off = ifd0[0x8769][2]
    exif, _ = parse_ifd(buf, exif_off)

    # MakerNote (Exif tag 0x927C): "Nikon\0\x02\x11\0\0" + inner TIFF header at +10
    mn_off = exif[0x927C][2]
    require(buf[mn_off : mn_off + 6] == b"Nikon\x00", f"Bad MakerNote header: {buf[mn_off:mn_off+6]!r}")
    mn_base = mn_off + 10
    mn_ifd_off = struct.unpack_from("<I", buf, mn_base + 4)[0]
    mn, _ = parse_ifd(buf, mn_ifd_off, base=mn_base)

    # MakerNote PreviewIFD (tag 0x0011)
    prev_ifd_off = mn[0x0011][2]
    prev_ifd, _ = parse_ifd(buf, prev_ifd_off, base=mn_base)

    # MakerNote 0x0051 (Nikon Raw/Compression info): u16 at +0x0A
    mn51_off = mn[0x0051][2]
    mn51_comp = struct.unpack_from("<H", buf, mn_base + mn51_off + 0x0A)[0]

    # MakerNote 0x003D (BlackLevel): 4 x u16
    bl_off = mn[0x003D][2]
    black_level = struct.unpack_from("<4H", buf, mn_base + bl_off)

    # MakerNote 0x000C (WB_RBLevels): 4 x rational (num, den)
    wb_off = mn[0x000C][2]
    wb_raw = struct.unpack_from("<8I", buf, mn_base + wb_off)

    # MakerNote 0x0045 (CropArea): 4 x u16
    crop_off = mn[0x0045][2]
    crop = struct.unpack_from("<4H", buf, mn_base + crop_off)

    # IFD0 directly holds the inline 160x120 EXIF thumbnail (0x0201 / 0x0202) in Nikon NEF (TIFF/EP)
    t_off, t_len = ifd0[0x0201][2], ifd0[0x0202][2]
    thumb_magic = buf[t_off : t_off + 2]

    # SubIFD11 (RAW main image) -> Tag 0xC7D5 (NikonNEFInfo inner TIFF)
    raw_ifd = subifds[1]
    c7d5_off = raw_ifd[0xC7D5][2]
    require(buf[c7d5_off : c7d5_off + 6] == b"Nikon\x00", "Bad C7D5 header")
    c7_base = c7d5_off + 10
    c7_ifd_off = struct.unpack_from("<I", buf, c7_base + 4)[0]
    c7, _ = parse_ifd(buf, c7_ifd_off, base=c7_base)
    c7_000d_off = c7[0x000D][2]
    c7_000d_comp = struct.unpack_from("<H", buf, c7_base + c7_000d_off + 4)[0]
    c7_000f_off = c7[0x000F][2]
    c7_000f_len, c7_000f_flag = struct.unpack_from("<IB", buf, c7_base + c7_000f_off + 4)

    # DateTimeOriginal string from Exif 0x9003
    dto_off = exif[0x9003][2]
    dto = buf[dto_off : dto_off + 19].decode("ascii", errors="replace")

    return {
        "orientation": ifd0[0x0112][2],
        "datetime_orig": dto,
        "black_level": black_level,
        "wb_r_b": (wb_raw[0], wb_raw[1], wb_raw[2], wb_raw[3]),
        "crop": crop,
        "mn_has_0096": 0x0096 in mn,
        "mn_0051_comp": mn51_comp,
        "prev_ifd_abs_off": mn_base + prev_ifd[0x0201][2],
        "prev_ifd_len": prev_ifd[0x0202][2],
        "ifd0_thumb_off": t_off,
        "ifd0_thumb_len": t_len,
        "ifd0_thumb_magic": thumb_magic,
        "subifd10_jpg_off": subifds[0][0x0201][2],
        "subifd10_jpg_len": subifds[0][0x0202][2],
        "subifd12_jpg_off": subifds[2][0x0201][2],
        "subifd12_jpg_len": subifds[2][0x0202][2],
        "raw_width": raw_ifd[0x0100][2],
        "raw_height": raw_ifd[0x0101][2],
        "raw_bps": raw_ifd[0x0102][2],
        "raw_comp": raw_ifd[0x0103][2],
        "raw_strip_off": raw_ifd[0x0111][2],
        "raw_strip_bytes": raw_ifd[0x0117][2],
        "c7d5_000d_comp": c7_000d_comp,
        "c7d5_000f_len": c7_000f_len,
        "c7d5_000f_flag": c7_000f_flag,
        "c7d5_has_000e": 0x000E in c7,
        "subifd_offs": sub_offs,
    }


# ---------------------------------------------------------------------------
# Unicorn AArch64 instruction slices
# ---------------------------------------------------------------------------


def emulate_slices(img: Image, patch_manifest: Path | None = None) -> None:
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("Optional --emulate requires unicorn==2.1.4") from exc

    print("\n=== R4 Unicorn AArch64 Instruction Slices ===")
    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)

    # Map stock .text (RO+X), .data (RW), and zeroed BSS up to 0x0A05000000
    text_size = (DATA_OFFSET + 4095) & ~4095
    cpu.mem_map(BASE, text_size, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
    cpu.mem_write(BASE, img.original[:DATA_OFFSET])
    cpu.mem_map(DATA_VA, (DATA_BYTES + 4095) & ~4095, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    cpu.mem_write(DATA_VA, img.original[DATA_OFFSET : DATA_OFFSET + DATA_BYTES])
    bss_start = (DATA_VA + DATA_BYTES + 4095) & ~4095
    cpu.mem_map(bss_start, 0xA05000000 - bss_start, uc.UC_PROT_READ | uc.UC_PROT_WRITE)

    scratch = 0x10000000
    cpu.mem_map(scratch, 0x400000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    stop = 0x40000000

    def put(va: int, val: int, n: int = 4) -> None:
        cpu.mem_write(va, val.to_bytes(n, "little"))

    def get(va: int, n: int = 4) -> int:
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(start: int, *args: int, end: int = stop, saved: dict[int, int] | None = None, count: int = 5000000) -> int:
        cpu.reg_write(reg.UC_ARM64_REG_SP, scratch + 0x3F0000)
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        for i, val in {**dict(enumerate(args)), **(saved or {})}.items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, val)
        cpu.emu_start(start, end, count=count)
        pc = cpu.reg_read(reg.UC_ARM64_REG_PC)
        require(pc == end, f"Slice at {start:#x} stopped at {pc:#x} != {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    # Boot-initialized MakerNote/C7D5 ASCII version ptr table & XMP template size
    dummy_buf = scratch + 0x380000
    ver_buf = scratch + 0x390000
    cpu.mem_write(ver_buf, b"0100\x00\x00\x00\x00")
    put(0xA04774804, 0x1000)
    for va in range(0xA04747D00, 0xA04748000, 8):
        put(va, ver_buf, 8)

    # Documented minimal stubs for RTOS/cache/DMA/SNOR/lens-DB/logging helpers
    stub_hits: dict[int, int] = {}

    def make_stub(ret_val: int | None):
        def fn(m, addr, sz, ud):
            stub_hits[addr] = stub_hits.get(addr, 0) + 1
            if ret_val is not None:
                m.reg_write(reg.UC_ARM64_REG_X0, ret_val)
            m.reg_write(reg.UC_ARM64_REG_PC, m.reg_read(reg.UC_ARM64_REG_LR))

        return fn

    for va in (
        0x40D30BC4,  # dcache_inv
        0x40D30C4C,  # dcache_clean
        0x40D318E4,  # rtos_mutex_unlock
        0x40D74230,  # snor_setting_get
        0x40FE72AC,  # prop_get_u32
        0x40FE7318,  # prop_get_buf
        0x40FE7390,  # prop_get_str
        0x40FE8B4C,  # prop_req_alloc
        0x40E85BCC,  # perf_trace_start
        0x40E85C1C,  # perf_trace_end
    ):
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(0), begin=va, end=va)
    for va in (0x40D318F8, 0x40D3191C):  # rtos_mutex_lock / trylock
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(1), begin=va, end=va)
    cpu.hook_add(uc.UC_HOOK_CODE, make_stub(None), begin=0x411572FC, end=0x411572FC)  # dma_to_va identity
    for va in (0x40D7399C, 0x41081CE0, 0x4108207C):  # snor_block / lens_db ptr -> zeroed dummy struct
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(dummy_buf), begin=va, end=va)

    R = scratch + 0x04000
    M = scratch + 0x10000
    Y = scratch + 0x20000
    J = scratch + 0x30000
    block = scratch + 0x40000
    put(J + 0x18, R, 8)
    put(R + 0x710, M, 8)

    # Runtime auxiliary sizes U/V at [0x0A0408F0B8]->+0x198/+0x1A0->+0x8
    put(0xA0408F0B8, block, 8)
    put(block + 0x198, block + 0x400, 8)
    put(block + 0x1A0, block + 0x500, 8)
    put(block + 0x408, 0)
    put(block + 0x508, 0)
    put(block, 0x20000000, 8)  # synthetic PID 0x3E buffer base

    # -----------------------------------------------------------------------
    # Slice 1: cat/mode & M+0x2FC matrix through 0x40E738C8, 0x410206D8, 0x41020CDC
    # -----------------------------------------------------------------------
    print("\n--- Slice 1: Y allocation predicate, PID 0x3E budget & full Y layout ---")
    # First reproduce baseline M+0x290=0 (Fine) budgets matching verify_raw_precapture.py
    for cat, mode, exp_b in ((0, 0, 31794688), (3, 0, 31794688), (3, 3, 17187328)):
        cpu.mem_write(M, bytes(0x3000))
        put(M + 0x0, cat)
        put(M + 0x294, mode)
        put(M + 0x2A4, 4)
        b0 = run(0x410206D8, M, M + 0x26C, 0)
        require(b0 == exp_b, f"Baseline M+290=0 (Fine) budget mismatch for ({cat},{mode}): {b0} != {exp_b}")
    print("  Reproduced baseline M+0x290=0 (Fine) budgets: (0,0)=31794688, (3,0)=31794688, (3,3)=17187328 B")
    # Evaluate true HSFC+ Normal quality (M+0x290=1: 0=Fine, 1=Normal, 2=Basic) + Basic (M+0x290=2) alias cases
    slice1_cases = (
        (0, 0, 1, 0),  # Normal RAW + JPEG Normal L (no Y+100 alias)
        (0, 1, 1, 0),  # Normal RAW-only (qual=1)
        (3, 0, 1, 0),  # Forced cat=3 mode=0 (Normal)
        (3, 1, 1, 0),  # Forced cat=3 mode=1 (Normal)
        (3, 3, 1, 0),  # Stock HSFC+ TDEC (cat=3, mode=3, Normal)
        (0, 0, 1, 1),  # HEIF 10-bit (M+0x2FC=1)
        (0, 0, 2, 0),  # Normal RAW + JPEG Basic L (aliases Y+108 == Y+40!)
        (3, 3, 2, 0),  # JPEG-only Basic L (for budget comparison)
    )
    for cat, mode, qual, m2fc in slice1_cases:
        cpu.mem_write(M, bytes(0x3000))
        put(M + 0x0, cat)
        put(M + 0x26C, 0)      # FX 3:2
        put(M + 0x28C, 0)      # 3:2 aspect
        put(M + 0x290, qual)   # 0=Fine, 1=Normal (HSFC+ effective 0x2019), 2=Basic
        put(M + 0x294, mode)
        put(M + 0x298, 0)      # JPEG size L
        put(M + 0x29C, 0)      # Preview size L
        put(M + 0x2A0, 0)      # Priority 0
        put(M + 0x2A4, 4)      # HE compression
        put(M + 0x2A8, 1)      # 14-bit flag (non-zero -> code 5)
        put(M + 0x2FC, m2fc)

        pred = run(0x40E738C8, R)
        budget = run(0x410206D8, M, M + 0x26C, 0)
        cpu.mem_write(Y, bytes(0x1000))
        put(Y + 0x8, block, 8)
        run(0x41020CDC, end=0x4102139C, saved={19: M, 20: Y})

        def desc_summary(off: int, is_raw: bool = False) -> str:
            if is_raw:
                f0, f4, w, h, ptr = struct.unpack("<IIHH4xQ", cpu.mem_read(Y + off, 24))
                cap = get(Y + off - 8)
                return f"({f0},{f4},{w}x{h},ptr={'Y' if ptr else '0'},cap={cap})"
            f0, w, h, ptr = struct.unpack("<IHHQ", cpu.mem_read(Y + off, 16))
            cap = get(Y + off - 8)
            return f"({f0},{w}x{h},ptr={'Y' if ptr else '0'},cap={cap})"

        s38 = desc_summary(0x38)
        s58 = desc_summary(0x58, is_raw=True)
        sA0 = desc_summary(0xA0)
        sC0 = desc_summary(0xC0)
        sE0 = desc_summary(0xE0)
        s100 = desc_summary(0x100)
        s120 = desc_summary(0x120)
        s140 = desc_summary(0x140)
        aliased = (get(Y + 0x108, 8) != 0) and (get(Y + 0x108, 8) == get(Y + 0x40, 8))
        qname = {0: "Fine", 1: "Normal", 2: "Basic"}[qual]
        print(
            f"  cat={cat} mode={mode} qual={qual}({qname}) m2fc={m2fc}: pred={pred} budget={budget:10d} "
            f"alias100==38={aliased}\n"
            f"    Y+38={s38} Y+58={s58}\n"
            f"    Y+A0={sA0} Y+C0={sC0} Y+E0={sE0}\n"
            f"    Y+100={s100} Y+120={s120} Y+140={s140}"
        )

        # Assertions
        require(pred == int(mode in (0, 1)), "0x40E738C8 predicate mismatch")
        if m2fc == 0 and qual == 1 and mode == 3:
            require(budget == 8601088, f"Expected HSFC+ Normal mode=3 budget 8601088, got {budget}")
        if m2fc == 0 and qual == 1 and mode == 0:
            require(budget == 23208448, f"Expected Normal mode=0 budget 23208448, got {budget}")
            require(not aliased, "Normal RAW+JPEG Normal L (qual=1) must NOT alias Y+0x108 == Y+0x40")
        if m2fc == 0 and qual == 2 and mode == 3:
            require(budget == 4307968, f"Expected Basic mode=3 budget 4307968, got {budget}")
        if m2fc == 0 and qual == 2 and mode == 0:
            require(budget == 14952448, f"Expected Basic mode=0 budget 14952448, got {budget}")
            require(aliased, "Stock RAW+JPEG Basic L (qual=2) must alias Y+0x108 == Y+0x40")
        if m2fc == 0 and mode == 3:
            require(get(Y + 0x38) == 1 and struct.unpack("<HH", cpu.mem_read(Y + 0x3C, 4)) == (6048, 4032), "Y+38")
            require(get(Y + 0xA0) == 1 and struct.unpack("<HH", cpu.mem_read(Y + 0xA4, 4)) == (640, 424), "Y+A0")
            require(get(Y + 0xC0) == 1 and struct.unpack("<HH", cpu.mem_read(Y + 0xC4, 4)) == (1620, 1080), "Y+C0")
            require(get(Y + 0xE0) == 1 and struct.unpack("<HH", cpu.mem_read(Y + 0xE4, 4)) == (160, 120), "Y+E0")
            require(get(Y + 0x58) == 0 and get(Y + 0x68, 8) == 0 and get(Y + 0x100) == 0, "mode=3 RAW empty")
        if m2fc == 0 and cat == 3 and mode in (0, 1):
            require(get(Y + 0x50) == 9308160 and get(Y + 0x68, 8) != 0, "cat=3 mode=0/1 RAW ptr allocated")
            require(get(Y + 0x58) == 0 and get(Y + 0x100) == 0, "cat=3 skips Y+58 & Y+100 headers")
            require(get(Y + 0x120) == 1 and get(Y + 0x140) == 1 and get(Y + 0xE0) == 1, "Y+120/140/E0 populated")
        if m2fc == 0 and cat == 0 and mode == 0:
            require(struct.unpack("<IIHH", cpu.mem_read(Y + 0x58, 12)) == (3, 5, 6064, 4040), "Normal RAW hdr")
            require(struct.unpack("<IHH", cpu.mem_read(Y + 0x100, 8)) == (1, 6048, 4032), "Normal Y+100 hdr")
        if m2fc == 0 and cat == 0 and mode == 1:
            require(get(Y + 0x38) == 0 and get(Y + 0x40, 8) == 0, "RAW-only does not allocate Y+38")
            require(get(Y + 0x108, 8) != 0 and not aliased, "RAW-only allocates standalone Y+100")

    # -----------------------------------------------------------------------
    # Slice 2: Direct cat==3 header gate, preview reuse predicate & RAW-only JPEG gate
    # -----------------------------------------------------------------------
    print("\n--- Slice 2: 0x41037B64 / 0x410394A0 / 0x41031B80 / 0x41031AE0 ---")
    for cat in (0, 3):
        put(M + 0x0, cat)
        put(M + 0x26C, 0)
        put(M + 0x2A4, 4)
        put(M + 0x2A8, 0)  # 12-bit -> code 3
        put(M + 0x2FC, 0)
        cpu.mem_write(block + 0x800, bytes(0x40))
        rc_raw = run(0x41037B64, M, block + 0x800)
        rc_prv = run(0x410394A0, M, block + 0x820)
        raw_hdr = struct.unpack("<IIHH", cpu.mem_read(block + 0x800, 12))
        prv_hdr = struct.unpack("<IHH", cpu.mem_read(block + 0x820, 8))
        print(f"  cat={cat} (12-bit M+2A8=0): 41037B64->rc={rc_raw} {raw_hdr}, 410394A0->rc={rc_prv} {prv_hdr}")
        if cat == 0:
            require(rc_raw == 1 and raw_hdr == (3, 3, 6064, 4040), "cat=0 12-bit RAW hdr")
            require(rc_prv == 1 and prv_hdr == (1, 6048, 4032), "cat=0 preview hdr")
        else:
            require(rc_raw == 0 and raw_hdr == (0, 0, 0, 0), "cat=3 RAW hdr skipped")
            require(rc_prv == 0 and prv_hdr == (0, 0, 0), "cat=3 preview hdr skipped")

    # Preview reuse predicate 0x41031B80(mode, prev_sz, jpg_sz, qual, prio)
    # qual enum (0x06000503 -> 0x2019 -> A+0x3B4 -> M+0x290): 0=Fine, 1=Normal, 2=Basic
    reuse_cases = [
        ((0, 0, 0, 2, 0), 1),  # RAW+JPEG Basic L, prio 0 -> reuse (NEF full preview is Basic)!
        ((0, 0, 0, 1, 0), 0),  # RAW+JPEG Normal L -> no reuse (Y+38 is Normal, Y+100 is Basic)
        ((0, 0, 0, 0, 0), 0),  # RAW+JPEG Fine L -> no reuse
        ((0, 0, 1, 2, 0), 0),  # size mismatch -> no reuse
        ((1, 0, 0, 2, 0), 0),  # RAW-only -> no reuse
        ((3, 0, 0, 2, 0), 0),  # JPEG-only -> no reuse
    ]
    for args_t, exp in reuse_cases:
        rc = run(0x41031B80, *args_t)
        require(rc == exp, f"41031B80{args_t} = {rc} != {exp}")
    # Verify 0x41031AE0(Q) skips primary JPEG (Y+0x38) when Q+0x28 == 1 (RAW-only)
    for mode, exp in ((0, 1), (1, 0), (3, 1)):
        put(M + 0x294, mode)
        put(M + 0x2FC, 0)
        rc = run(0x41031AE0, M + 0x26C)
        require(rc == exp, f"41031AE0(mode={mode}) = {rc} != {exp}")
    print("  Verified 0x41031B80 preview reuse matrix and 0x41031AE0 RAW-only gate (mode=1 -> 0).")

    # -----------------------------------------------------------------------
    # Slice 3: End-to-end Stock 0x406CB9C8 (NEF TIFF formatter) + 0x406D6738 (9-chunk writer)
    # -----------------------------------------------------------------------
    print("\n--- Slice 3: Stock 0x406CB9C8 NEF formatter + 0x406D6738 9-chunk reader ---")
    exif_buf = scratch + 0x100000
    exif_sz = run(0x406D49C0, 3)
    require(exif_sz == 0x6D000, f"Unexpected NEF exif buf size: {exif_sz:#x}")
    thumb_buf = scratch + 0x200000
    prev1_buf = scratch + 0x210000
    prev2_buf = scratch + 0x220000
    fullp_buf = scratch + 0x240000
    raw_buf = scratch + 0x280000
    iov = scratch + 0x3A0000
    ext_raw_desc = scratch + 0x3B0000

    cpu.mem_write(thumb_buf, b"\xff\xd8" + b"\xaa" * 0xFC + b"\xff\xd9")

    # Optional end-to-end check of the *built* P3/P4 callbacks against stock
    # NEF generation. Capture registrations only, with no UI or scheduler.
    callbacks: dict[tuple[int, int], int] = {}
    regs = scratch + 0x371000
    strip = scratch + 0x373000
    if patch_manifest:
        from firmware.z52_c120.symbols import FW_FUNCS, STATE_RAM_VA
        from z52patch.manifest import verify_loader_manifest, verify_wl_patch_against_manifest
        from z52patch.wl_patch import unpack_wl_patch

        doc = json.loads(patch_manifest.read_text(encoding="utf-8"))
        raw = (patch_manifest.parent / doc["wl_patch_file"]).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == doc["wl_patch_sha256"], "Wrong patch manifest")
        loader = verify_loader_manifest(doc["pairing"]["loader_manifest"])
        hdr = verify_wl_patch_against_manifest(raw, loader)
        _, code, _ = unpack_wl_patch(raw)
        cpu.mem_write(hdr.load_va, code)
        cpu.mem_map(STATE_RAM_VA, 0x10000)
        slot = doc["ram_slots"]["raw_precapture"]
        state = slot["va"]
        if slot.get("arena") == "ext":
            # Full presets can place the RAW ring outside the core RAM page.
            first = state & ~4095
            end = (state + slot["size"] + 4095) & ~4095
            cpu.mem_map(first, end - first, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
        # The HUD revision added qual_menu_win before frames without changing
        # Z5RP v2. Distinguish the two layouts by the registered flag hook.
        active = state + 156
        api, stub = scratch + 0x370000, stop + 0x1000
        cpu.mem_map(stub, 0x1000)
        ticks: list[int] = []

        def register(m, addr, size, user):
            a, b, c = (m.reg_read(reg.UC_ARM64_REG_X0 + i) for i in range(3))
            if addr == stub:
                ticks.append(a)
            else:
                callbacks[a, b] = c
            m.reg_write(reg.UC_ARM64_REG_X0, 0)
            # Stop before the generated menu table writes.
            expected_hook_regs = len(doc.get("single_entry_hooks", doc["hooks"]))
            done = len(callbacks) == expected_hook_regs
            m.reg_write(reg.UC_ARM64_REG_PC, stop if done else m.reg_read(reg.UC_ARM64_REG_LR))

        cpu.hook_add(uc.UC_HOOK_CODE, register, begin=stub, end=stub + 4)
        free_va = FW_FUNCS["fw_he_strip_free"]
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(0), begin=free_va, end=free_va)
        put(api, hdr.abi_version)
        put(api + 4, loader.api_size)
        put(api + 8, hdr.loader_id)
        # Loader v3 z52_loader_api_t offsets: register_tick=+0x40, register_hook=+0x48
        put(api + 0x40, stub, 8)
        put(api + 0x48, stub + 4, 8)
        run(hdr.entry_va, api)
        frame = state + (512 if (37, 0) in callbacks else 504)
        # This slice maps stock MAIN, not the resident loader. Model the
        # disarmed gate during the initial tick, before seeding a committed frame.
        gate_va = loader.symbols["z52_feature_enabled"]
        cpu.hook_add(uc.UC_HOOK_CODE, make_stub(0), begin=gate_va, end=gate_va)
        run(ticks[doc["ticks"].index("z52_raw_precap_tick")])
        require(get(state) == 0x5A355250 and get(state + 4) in (1, 2), "Unknown Z5RP layout")

    def run_nef_case(
        label: str,
        cat: int,
        mode: int,
        m2ac: int,
        handoff: str | None = None,
        raw_bit_code: int = 5,
        keep_aux_ptrs: bool = False,
        fix_crop: bool = False,
    ) -> dict:
        # Prepare M (FX 3:2, BlackLevel=1008, WB, DateTimeOriginal, Orientation=1, CropArea)
        cpu.mem_write(M, bytes(0x3600))
        put(M + 0x0, cat)
        put(M + 0x26C, 0)
        put(M + 0x28C, 0)
        put(M + 0x290, 1)  # HSFC+ effective Normal quality (0=Fine, 1=Normal, 2=Basic)
        put(M + 0x294, mode)
        put(M + 0x298, 0)
        put(M + 0x29C, 0)
        put(M + 0x2A0, 0)
        put(M + 0x2A4, 4 if cat == 0 else 0)
        put(M + 0x2A8, 1 if (cat == 0 and raw_bit_code == 5) else 0)
        put(M + 0x2AC, m2ac)
        for off in (0x2B4, 0x2B6, 0x2B8, 0x2BA):
            put(M + off, 1008, 2)
        put(M + 0x492, 512, 2)
        put(M + 0x494, 256, 2)
        put(M + 0x496, 256, 2)
        put(M + 0x498, 400, 2)
        put(M + 0x49A, 256, 2)
        put(M + 0x2508, 1)
        put(M + 0x2504, 0)
        for base in (0x2528, 0x2532):
            cpu.mem_write(M + base, struct.pack("<HBBBBBB", 2026, 12, 17, 15, 30, 45, 0))
        # Run stock Crop/ActiveArea setup 0x41032324(Q, M+0x270)
        run(0x41032324, M + 0x26C, M + 0x270)

        # Run stock Y layout 0x41020CDC
        cpu.mem_write(Y, bytes(0x1000))
        put(Y + 0x8, block, 8)
        run(0x41020CDC, end=0x4102139C, saved={19: M, 20: Y})

        # Simulate hardware JPEG/RAW encoders that actually run in each pipeline
        # Common JPEG/preview encodes (run in both normal & TDEC when mode in {0, 3})
        if mode in (0, 3):
            put(Y + 0x40, fullp_buf, 8)
            put(Y + 0x48, 0x54321)
            put(Y + 0x18, 1, 1)
            put(Y + 0xA8, prev1_buf, 8)
            put(Y + 0xB0, 0x3000)
            put(Y + 0x1B, 1, 1)
            put(Y + 0xC8, prev2_buf, 8)
            put(Y + 0xD0, 0x12345)
            put(Y + 0x1C, 1, 1)
        # EXIF 160x120 thumbnail runs unconditionally in both pipelines
        put(Y + 0xE8, thumb_buf, 8)
        put(Y + 0xF0, 0x100)
        put(Y + 0x1D, 1, 1)
        # Normal pipeline (cat==0, mode==0) also runs RAW TENC (Y+58), Y+100 alias copy, Y+120, Y+140
        if cat == 0 and mode == 0:
            put(Y + 0x68, raw_buf, 8)
            put(Y + 0x70, 9186816)
            put(Y + 0x19, 1, 1)
            put(Y + 0x108, fullp_buf, 8)
            put(Y + 0x110, 0x54321)
            put(Y + 0x1E, 1, 1)
            put(Y + 0x128, prev1_buf, 8)
            put(Y + 0x130, 0x3000)
            put(Y + 0x1F, 1, 1)
            put(Y + 0x148, prev2_buf, 8)
            put(Y + 0x150, 0x12345)
            put(Y + 0x20, 1, 1)
        elif cat == 3 and mode == 0:
            # TDEC has CEA8 (populates Y+120/140 if ptr!=0), lacks C6A4 (Y+100) and skips Y+58 hdr
            put(Y + 0x128, prev1_buf, 8)
            put(Y + 0x130, 0x3000)
            put(Y + 0x1F, 1, 1)
            put(Y + 0x148, prev2_buf, 8)
            put(Y + 0x150, 0x12345)
            put(Y + 0x20, 1, 1)

        # Snapshot Y before handoff to verify zero Y corruption in entry-redirect mode
        y_before = bytes(cpu.mem_read(Y, 0x200))

        # Run stock 0x40E7EB10 to build entry for RAW file ID 0x03200022
        entry = J + 0xC0
        cpu.mem_write(entry, bytes(0x2D8))
        tmp_obj = scratch + 0x3C0000
        put(tmp_obj + 0x8, tmp_obj + 0x20, 8)
        put(tmp_obj + 0x20, exif_buf, 8)
        put(R + 0x620, Y, 8)
        wmode = run(0x40E7EB10, 0x03200022, R, Y, tmp_obj, entry)
        require(wmode == 1, f"Expected RAW write mode 1, got {wmode}")

        # Optional handoff patch in window (after 0x40E7EAB4, before 0x40E7EAE0)
        use_patch = patch_manifest is not None and fix_crop and not keep_aux_ptrs
        if use_patch:
            put(R + 0x6C0, strip, 8)
            put(active, 1)
            cpu.mem_write(frame, struct.pack("<QQQIIII8B", R, M, strip, 1, 1, 0x03200022, 0xFFFFFFFF,
                                             1, 2, 1, 1, 0x10, 1, 0, 0))
            put(frame + 56, 0xFFFFFFFF)  # no backup
            cpu.mem_write(frame + 64, struct.pack("<IIHH4xQII", 3, raw_bit_code, 6064, 4040, raw_buf, 9186816, 0))
            put(M + 0x2AC, 0)  # let the real before hook set metadata
            call_args = struct.pack("<QQQ", 0, 1, entry + 0x48)
            frees = stub_hits.get(free_va, 0)
            cpu.mem_write(regs, call_args)
            run(callbacks[33, 0], regs)
            require(get(entry, 8) == frame + 64, "P3 did not redirect the descriptor")
        elif handoff == "redirect_entry":
            # Populate external 32-byte RAW desc (simulating per-frame record / E+0x30)
            cpu.mem_write(ext_raw_desc, struct.pack("<IIHH4xQII", 3, raw_bit_code, 6064, 4040, raw_buf, 9186816, 0))
            put(entry + 0x00, ext_raw_desc, 8)
            put(entry + 0x08, Y + 0xA0, 8)
            put(entry + 0x10, Y + 0xC0, 8)
            put(entry + 0x18, Y + 0xE0, 8)
            put(entry + 0x20, Y + 0x38, 8)
            if fix_crop:
                # Re-run stock 0x41032324 using a local Q copy with Q+0x28=0 so M+0x280 CropArea is populated
                q_copy = scratch + 0x3D0000
                cpu.mem_write(q_copy, bytes(cpu.mem_read(M + 0x26C, 0xA0)))
                put(q_copy + 0x28, 0)
                run(0x41032324, q_copy, M + 0x270)
        if not keep_aux_ptrs:
            put(entry + 0x28, 0, 8)
            put(entry + 0x30, 0, 8)

        # Verify Y untouched in redirect_entry mode
        if handoff == "redirect_entry":
            require(bytes(cpu.mem_read(Y, 0x200)) == y_before, "Handoff mutated Y!")

        # Run stock 0x406CB9C8(grp=0, mode=1, entry+0x48)
        hdr_len = run(0x406CB9C8, 0, 1, entry + 0x48)
        require(hdr_len > 0 and hdr_len % 512 == 0 and hdr_len == get(entry + 0x2AC),
                f"{label}: unexpected NEF header length {hdr_len:#x}")
        require(get(entry + 0x48) == 0x03200022 and get(entry + 0x50, 8) == M,
                f"{label}: file ID or M changed before G1 write")
        if use_patch:
            put(regs, hdr_len, 8)
            run(callbacks[33, 1], regs)
            cpu.mem_write(regs, call_args)
            run(callbacks[34, 0], regs)
        total_size = get(entry + 0x78, 8)
        chunk0_len = get(entry + 0x9C)
        chunk1_len = get(entry + 0xA0)
        chunk1_off = get(entry + 0xA4)

        # Run 9-chunk scatter-gather plan via 0x406D66AC + 0x406D6738
        chunks = []
        file_pos = 0
        for idx in range(9):
            ctype = run(0x406D66AC, 1, idx)
            rc = run(0x406D6738, 1, entry + 0x48, ctype, iov)
            ptr, length, pad = struct.unpack("<QII", cpu.mem_read(iov, 16))
            chunks.append((idx, ctype, rc, file_pos, ptr, length, pad))
            if rc == 0:
                file_pos += length

        if use_patch:
            strips = [(ptr, length) for _, _, rc, _, ptr, length, _ in chunks if rc == 0 and length == 9186816]
            print(f"  WL.PATCH {label}: G1 RAW chunks={strips}, frees before write={stub_hits.get(free_va, 0)-frees}")
            require(strips == [(raw_buf, 9186816)] and stub_hits.get(free_va, 0) == frees,
                    "G1 RAW pointer lost or strip released before write")
            put(regs, 0, 8)  # simulated terminal G1 success, no physical media
            run(callbacks[34, 1], regs)
            require(stub_hits.get(free_va, 0) == frees + 1 and get(active) == 0 and get(R + 0x6C0, 8) == 0,
                    "G1 completion did not release exactly one strip")
        require(file_pos == total_size, f"{label}: chunk sum {file_pos} != total_size {total_size}")
        hdr_bytes = bytes(cpu.mem_read(exif_buf, hdr_len))
        parsed = parse_nef_header(hdr_bytes, chunk0_len, get(get(entry + 0x08, 8) + 0x10), chunk1_off)

        # Check TIFF offsets match actual scatter-gather chunk offsets
        chunk_by_type = {c[1]: c for c in chunks}
        if chunk_by_type[5][2] == 0:  # PreviewIFD JPEG
            require(parsed["prev_ifd_abs_off"] == chunk_by_type[5][3], "PreviewIFD offset mismatch")
        if chunk_by_type[6][2] == 0:  # SubIFD12 1620x1080
            require(parsed["subifd12_jpg_off"] == chunk_by_type[6][3], "SubIFD12 offset mismatch")
        if chunk_by_type[7][2] == 0:  # SubIFD10 6048x4032
            require(parsed["subifd10_jpg_off"] == chunk_by_type[7][3], "SubIFD10 offset mismatch")
        if chunk_by_type[4][2] == 0:  # SubIFD11 RAW strip
            require(parsed["raw_strip_off"] == chunk_by_type[4][3], "SubIFD11 RAW offset mismatch")

        print(
            f"  [{label}] total={total_size} hdr={hdr_len:#x} | "
            f"RAW={parsed['raw_width']}x{parsed['raw_height']} {parsed['raw_bps']}b "
            f"comp={parsed['raw_comp']} len={parsed['raw_strip_bytes']} | "
            f"C7D5(0D={parsed['c7d5_000d_comp']},0F={parsed['c7d5_000f_len']}/{parsed['c7d5_000f_flag']}) "
            f"MN51={parsed['mn_0051_comp']} MN96={parsed['mn_has_0096']} | "
            f"previews=(640:{parsed['prev_ifd_len']:#x},1620:{parsed['subifd12_jpg_len']:#x},"
            f"full:{parsed['subifd10_jpg_len']:#x},160:{parsed['ifd0_thumb_len']:#x})"
        )
        return {"parsed": parsed, "chunks": chunks, "total_size": total_size, "hdr_len": hdr_len}

    base_res = run_nef_case("NormalBaseline cat=0/mode=0/2AC=2", cat=0, mode=0, m2ac=2)
    bad_a = run_nef_case("BadA cat=3/mode=3 unpatched", cat=3, mode=3, m2ac=0)
    bad_b = run_nef_case("BadB cat=3/mode=0 unpatched", cat=3, mode=0, m2ac=0)
    bad_c = run_nef_case("BadC handoff BUT M+2AC=0 & no crop", cat=3, mode=3, m2ac=0, handoff="redirect_entry")
    good_d = run_nef_case(
        "GoodD handoff+M+2AC=2+crop (14b)", cat=3, mode=3, m2ac=2, handoff="redirect_entry", raw_bit_code=5, fix_crop=True
    )
    good_12b = run_nef_case(
        "GoodE handoff+M+2AC=2+crop (12b)", cat=3, mode=3, m2ac=2, handoff="redirect_entry", raw_bit_code=3, fix_crop=True
    )
    good_aux = run_nef_case(
        "AuxCheck keep entry[5..6]=Y+158/178",
        cat=3,
        mode=3,
        m2ac=2,
        handoff="redirect_entry",
        keep_aux_ptrs=True,
        fix_crop=True,
    )

    # Strict cross-assertions proving every R4 finding
    # BadA & BadB have broken RAW SubIFD and broken C7D5/MN51
    for b in (bad_a, bad_b):
        p = b["parsed"]
        require((p["raw_width"], p["raw_height"], p["raw_comp"], p["raw_strip_bytes"]) == (0, 0, 1, 0), "Bad RAW check")
        require((p["c7d5_000d_comp"], p["c7d5_000f_len"], p["mn_0051_comp"]) == (0, 0, 0xFFFF), "Bad C7D5/MN51 check")
        require(p["subifd10_jpg_len"] == 0, "Bad full preview check")
    # BadC has valid SubIFD11 & previews, BUT broken C7D5 0x000D == 0, MN 0x0051 == 0, and CropArea == (0,0,0,0)!
    pc = bad_c["parsed"]
    require(
        (pc["raw_width"], pc["raw_height"], pc["raw_comp"], pc["raw_strip_bytes"]) == (6064, 4040, 34713, 9186816),
        "BadC SubIFD11 RAW fields check",
    )
    require(pc["c7d5_000d_comp"] == 0 and pc["mn_0051_comp"] == 0, "BadC must prove M+2AC=0 breaks C7D5 & MN51")
    require(pc["crop"] == (0, 0, 0, 0), "BadC must prove mode=3 leaves M+0x280 CropArea zeroed")
    # GoodD matches NormalBaseline on EVERY parsed TIFF/EXIF/MakerNote/C7D5/SubIFD field including CropArea!
    require(good_d["parsed"]["crop"] == (8, 4, 6048, 4032), f"Unexpected FX CropArea: {good_d['parsed']['crop']}")
    require(good_d["parsed"] == base_res["parsed"], f"GoodD != NormalBaseline:\n{good_d['parsed']}\nvs\n{base_res['parsed']}")
    require(good_d["total_size"] == base_res["total_size"], "GoodD total size != NormalBaseline")
    require(good_12b["parsed"]["raw_bps"] == 12, "12-bit code 3 must produce BitsPerSample=12")
    require(good_d["parsed"]["raw_bps"] == 14, "14-bit code 5 must produce BitsPerSample=14")
    # AuxCheck: zeroed non-NULL Y+0x158/Y+0x178 still skips chunks 3 & 4 (len 0) without faulting
    require(good_aux["chunks"][3][2] == 1 and good_aux["chunks"][4][2] == 1, "Zeroed Y+158/178 skips aux chunks")
    require(good_aux["total_size"] == good_d["total_size"], "Zeroed Y+158/178 total size matches")

    # -----------------------------------------------------------------------
    # Slice 4: Group 1 (0x40E7E9D0) & Group 2 (0x40E7F008) dual-group handoff window
    # -----------------------------------------------------------------------
    print("\n--- Slice 4: Dual-group handoff window (0x40E7EAB4..EAE0 & 0x40E7F0D8..F104) ---")
    prep_calls: list[tuple[int, int, int, int, int]] = []

    def hook_prepare(m, addr, sz, ud):
        grp = m.reg_read(reg.UC_ARM64_REG_X0)
        wmode = m.reg_read(reg.UC_ARM64_REG_X1)
        arg_ptr = m.reg_read(reg.UC_ARM64_REG_X2)
        ent = arg_ptr - 0x48
        # Verify handoff can derive Y, M, file_id directly from x2 without any global/stack state!
        fid = get(ent + 0x48)
        m_ptr = get(ent + 0x50, 8)
        y_ptr = get(ent + 0x18, 8) - 0xE0
        require(m_ptr == M and y_ptr == Y, "Failed to recover M/Y from entry at prepare boundary")
        if wmode == 1:
            # Safely redirect per-group entry pointers without touching shared Y!
            put(ent + 0x00, ext_raw_desc, 8)
            put(ent + 0x08, y_ptr + 0xA0, 8)
            put(ent + 0x10, y_ptr + 0xC0, 8)
            put(ent + 0x20, y_ptr + 0x38, 8)
            put(ent + 0x28, 0, 8)
            put(ent + 0x30, 0, 8)
        prep_calls.append((grp, wmode, fid, ent - J, get(ent + 0x00, 8)))
        m.reg_write(reg.UC_ARM64_REG_X0, 0)
        m.reg_write(reg.UC_ARM64_REG_PC, m.reg_read(reg.UC_ARM64_REG_LR))

    h_prep = cpu.hook_add(uc.UC_HOOK_CODE, hook_prepare, begin=0x406D49C4, end=0x406D49C4)
    try:
        cpu.mem_write(J + 0xBC, bytes(0x1800))
        put(M + 0x131, 0, 1)
        put(M + 0x2494, 2)  # dual-group (both Group 1 SD and Group 2 active)
        put(R + 0x620, Y, 8)
        tmp_obj = scratch + 0x3C0000
        put(tmp_obj + 0x8, tmp_obj + 0x20, 8)
        put(tmp_obj + 0x20, exif_buf, 8)
        for base_off, tmp_off in ((0x14, 0x628), (0x38, 0x648)):
            put(R + base_off, 1)            # 1 group
            put(R + base_off + 4, 2)        # 2 members (JPEG + RAW)
            put(R + base_off + 8, 0x03200020)
            put(R + base_off + 12, 0x03200022)
            put(R + tmp_off, tmp_obj, 8)
            put(R + tmp_off + 8, tmp_obj, 8)
        run(0x40E7F180, end=0x40E7F214, saved={19: J, 21: R})
        y_snap = bytes(cpu.mem_read(Y, 0x200))
        run(0x40E7E9D0, J)
        run(0x40E7F008, J)
        require(bytes(cpu.mem_read(Y, 0x200)) == y_snap, "Dual-group handoff mutated shared Y!")
        require(
            prep_calls
            == [
                (0, 0, 0x03200020, 0xC0 + 0x2D8, Y + 0x38),
                (0, 1, 0x03200022, 0xC0, ext_raw_desc),
                (1, 0, 0x03200020, 0xC28 + 0x2D8, Y + 0x38),
                (1, 1, 0x03200022, 0xC28, ext_raw_desc),
            ],
            f"Unexpected dual-group prepare calls: {prep_calls}",
        )
        print(
            "  Dual-group handoff PASS: Group 1 @ J+0xC0/0x398 & Group 2 @ J+0xC28/0xF00 "
            "independent, zero shared-Y mutation, zero globals/stack-ptr aliasing."
        )
    finally:
        cpu.hook_del(h_prep)

    print(f"All R4 Unicorn slices PASSED! Stubs hit: { {hex(k): v for k, v in sorted(stub_hits.items())} }")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulate", action="store_true", help="Run Unicorn AArch64 instruction slices")
    parser.add_argument("--patch-manifest", type=Path, help="Also run built RAW P3/P4 hooks for GoodD and GoodE")
    args = parser.parse_args()
    img = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    inspect_static(img)
    if args.emulate or args.patch_manifest:
        emulate_slices(img, args.patch_manifest)


if __name__ == "__main__":
    main()

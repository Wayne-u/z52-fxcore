"""FXCore Dynamic SD Patch (`Z52/WL.PATCH`) Builder, Linker & Runtime `.data` Patch Recorder.

Compiles & links Pure-RO feature C sources into the Dual-View W^X `WL52` binary container:
  - .text + .rodata -> load_va (written via RW alias)
  - .data + .bss    -> data_va (Pure-RO enforces 0 B)
  - 64-byte `WL52` header with IEEE CRC32 and atomic publication
  - `RuntimeDataPatcher` for verified runtime `.data` updates in `wl_patch_init()`
"""
from __future__ import annotations

import binascii
import os
import struct
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .image import Image, require
from .linker import _parse_elf, _sec_name, apply_aarch64_reloc
from .slots import LOADER_ABI_VERSION, group_single_entry_hook_regs
from .target import load_target

_DEFAULT_TARGET = load_target()
_DEFAULT_BUDGETS = _DEFAULT_TARGET.budgets
WL_LOAD_VA = _DEFAULT_BUDGETS.wl_load_va
WL_CODE_MAX = _DEFAULT_BUDGETS.wl_code_max
WL_DATA_VA = _DEFAULT_BUDGETS.wl_data_va
WL_DATA_MAX = _DEFAULT_BUDGETS.wl_data_max
WL_DATA_SAFE_LIMIT = _DEFAULT_BUDGETS.wl_data_safe_limit
WL_EFFECTIVE_CODE_MAX = _DEFAULT_BUDGETS.effective_wl_code_max

WL_MAGIC = b"WL52"
WL_FILE_MAX = WL_CODE_MAX  # Max total WL.PATCH file size (64 + code + data)
WL_FLAG_AUTO_ARM = 1 << 0

# Exact 64-byte layout of z52_wl_header_t
WL_HEADER_STRUCT = struct.Struct("<4sIIIIIQIIIII12s")
assert WL_HEADER_STRUCT.size == 64


@dataclass(frozen=True)
class WlPatchHeader:
    magic: bytes
    abi_version: int
    loader_id: int
    flags: int
    load_va: int
    entry_va: int
    data_va: int
    code_size: int
    data_size: int
    bss_size: int
    crc32: int
    feature_mask: int
    build_tag: str


def _pad4(buf: bytes) -> bytes:
    rem = len(buf) & 3
    return buf if rem == 0 else (buf + bytes(4 - rem))


def _encode_tag(tag: str) -> bytes:
    raw = (tag or "").encode("ascii", errors="replace")[:11]
    return raw + bytes(12 - len(raw))


def emit_wl_entry_source(
    *,
    tick_fns: Iterable[str],
    hook_regs: Iterable[tuple[int, int, str]],
    init_fns: Iterable[str] = (),
    recorder: RuntimeDataPatcher | None = None,
    observer_trace: bool = False,
    zero_ram_ranges: Iterable[tuple[int, int]] = (),
) -> tuple[str, list[dict[str, object]]]:
    """Generate Pure-RO gen/z52_wl_entry.c with Loader (ABI v3) single-entry dispatchers.

    When `observer_trace=True` (`--profile debug` with `observer` enabled), wraps every
    non-debug-infrastructure hook dispatcher with a low-overhead `z52_obs_trace_slot()` call.
    """
    ticks = list(tick_fns)
    inits = list(init_fns)
    grouped = group_single_entry_hook_regs(hook_regs)

    entry_lines: list[str] = [
        "/* Auto-generated Loader v3 WL.PATCH entry point (single-entry hooks, ticks, and runtime .data tables). */",
        '#include "z52_loader_api.h"',
        '#include "z52_gate.h"',
        '#include "z52_menu_kit.h"',
        "",
    ]
    if observer_trace:
        entry_lines.append("extern void z52_obs_trace_slot(uint32_t slot_id, uint32_t stage, const uint64_t *regs);")
    entry_lines.extend(f"extern void {fn}(void);" for fn in inits)
    entry_lines.extend(f"extern void {fn}(void);" for fn in ticks)

    seen_hooks: set[str] = set()
    for _sid, _st, fns in grouped:
        for hfn in fns:
            if hfn not in seen_hooks:
                seen_hooks.add(hfn)
                entry_lines.append(f"extern void {hfn}(uint64_t *regs);")
    if recorder is not None:
        entry_lines.extend(recorder.emit_c_decls())

    reg_entries: list[dict[str, object]] = []
    for sid, stage_id, fns in grouped:
        stage_lbl = "before" if stage_id == 0 else "after"
        trace_this = observer_trace and not (64 <= sid <= 69)
        if len(fns) == 1 and not trace_this:
            entry_sym = fns[0]
        else:
            entry_sym = f"z52_wl_dispatch_s{sid}_{stage_lbl}"
            entry_lines.append("")
            entry_lines.append(f"static void {entry_sym}(uint64_t *regs) {{")
            if trace_this and stage_id == 0:
                entry_lines.append(f"    z52_obs_trace_slot({sid}u, 0u, regs);")
            for hfn in fns:
                entry_lines.append(f"    {hfn}(regs);")
            if trace_this and stage_id != 0:
                entry_lines.append(f"    z52_obs_trace_slot({sid}u, 1u, regs);")
            entry_lines.append("}")
        reg_entries.append({
            "slot_id": sid,
            "stage": stage_lbl,
            "entry_fn": entry_sym,
            "callbacks": list(fns),
        })

    entry_lines.extend([
        "",
        '__attribute__((section(".text.entry")))',
        "int wl_patch_init(const z52_loader_api_t *api) {",
        "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;",
        "    if (api->struct_size < (uint32_t)sizeof(z52_loader_api_t) || api->loader_id == 0u) return -1;",
    ])
    zranges = [(int(va), int(sz)) for va, sz in zero_ram_ranges if int(sz) > 0]
    for zva, zsz in zranges:
        if (zva & 7) != 0 or (zsz & 7) != 0:
            raise ValueError(f"zero_ram_ranges entry must be 8-byte aligned: va={zva:#x}, size={zsz:#x}")
    if zranges:
        entry_lines.append("    /* Zero patch-extended RAM (cave_secondary: zero-reflash cold-boot & warm-resume clean state). */")
        for idx, (zva, zsz) in enumerate(zranges):
            words = zsz // 8
            entry_lines.append("    {")
            entry_lines.append(f"        volatile uint64_t *zp_{idx} = (volatile uint64_t *)(uintptr_t){zva:#x}ULL;")
            entry_lines.append(f"        for (uint32_t zi = 0u; zi < {words}u; zi++) {{ zp_{idx}[zi] = 0ULL; }}")
            entry_lines.append("    }")
        entry_lines.append('    __asm__ volatile("dsb ish\\ndmb ishst\\n" ::: "memory");')
    for tfn in ticks:
        entry_lines.append(f"    if (api->register_tick({tfn}) != 0) return -2;")
    for rec in reg_entries:
        sid = int(rec["slot_id"])
        st_id = 0 if rec["stage"] == "before" else 1
        efn = str(rec["entry_fn"])
        entry_lines.append(f"    if (api->register_hook({sid}u, {st_id}u, {efn}) != 0) return -3;")
        if sid == 37 and st_id == 0:
            entry_lines.extend([
                "    /* Disarm hot Slot 37 (flag_pred_eval) by default; owners arm it on demand via z52_slot37_set_demand(). */",
                f"    z52_gate_state()->slot37_entry_va = (uint64_t)(uintptr_t){efn};",
                "    z52_gate_state()->slot37_demand_mask = 0u;",
                "    z52_gate_state()->slot37_pub_state = 0u;",
                "    *(volatile uint64_t *)(uintptr_t)(Z52_RAM_LOADER_VA + 0x0C0u + 37u * 16u) = 0ULL;",
                '    __asm__ volatile("dmb ishst" ::: "memory");',
            ])
    entry_lines.extend(f"    {fn}();" for fn in inits)
    if recorder is not None:
        entry_lines.extend(recorder.emit_c_apply_stmts())
    entry_lines.extend([
        "    return 0;",
        "}",
        "",
    ])
    return "\n".join(entry_lines), reg_entries


def pack_wl_patch(
    code_bytes: bytes,
    *,
    entry_va: int,
    data_bytes: bytes = b"",
    bss_size: int = 0,
    abi_version: int = LOADER_ABI_VERSION,
    loader_id: int = 0,
    flags: int = WL_FLAG_AUTO_ARM,
    load_va: int = WL_LOAD_VA,
    data_va: int = WL_DATA_VA,
    code_max: int = WL_CODE_MAX,
    data_max: int = WL_DATA_SAFE_LIMIT,
    feature_mask: int = 0xFFFFFFFF,
    build_tag: str = "z52-dev",
) -> bytes:
    """Pack code + data + bss_size into a verified 64B-header `WL52` binary."""
    code_padded = _pad4(code_bytes)
    data_padded = _pad4(data_bytes)
    eff_code_max = min(code_max, WL_CODE_MAX)
    eff_data_max = min(data_max, WL_DATA_SAFE_LIMIT)
    eff_file_max = min(WL_FILE_MAX, eff_code_max)
    require(len(code_padded) > 0, "WL.PATCH code payload cannot be empty")
    require(len(code_padded) <= eff_code_max, f"WL.PATCH code ({len(code_padded)}B) exceeds {eff_code_max}B")
    if abi_version == LOADER_ABI_VERSION:
        require(
            len(data_padded) == 0 and bss_size == 0,
            f"WL.PATCH Pure-RO violation in Loader v{LOADER_ABI_VERSION}: "
            f"data={len(data_padded)}B, bss={bss_size}B (must both be 0)",
        )
    require(
        len(data_padded) + bss_size <= eff_data_max,
        f"WL.PATCH data+bss ({len(data_padded) + bss_size}B) exceeds safe {eff_data_max // 1024} KB limit "
        f"({eff_data_max}B; protects LUT pool at {_DEFAULT_BUDGETS.lut_pool_va:#x})",
    )
    require(
        WL_HEADER_STRUCT.size + len(code_padded) + len(data_padded) <= eff_file_max,
        f"WL.PATCH total file size exceeds {eff_file_max}B loader read window",
    )
    require(
        load_va <= entry_va < load_va + len(code_padded) and (entry_va & 3) == 0,
        f"Invalid entry_va {entry_va:#x} for load_va {load_va:#x} (size {len(code_padded):#x})",
    )

    crc = binascii.crc32(code_padded + data_padded) & 0xFFFFFFFF
    hdr = WL_HEADER_STRUCT.pack(
        WL_MAGIC,
        abi_version,
        loader_id & 0xFFFFFFFF,
        flags & 0xFFFFFFFF,
        load_va & 0xFFFFFFFF,
        entry_va & 0xFFFFFFFF,
        data_va,
        len(code_padded),
        len(data_padded),
        bss_size,
        crc,
        feature_mask & 0xFFFFFFFF,
        _encode_tag(build_tag),
    )
    return hdr + code_padded + data_padded


def unpack_wl_patch(raw: bytes) -> tuple[WlPatchHeader, bytes, bytes]:
    """Unpack a raw `WL52` binary into (header, code_bytes, data_bytes)."""
    require(len(raw) >= WL_HEADER_STRUCT.size, f"WL.PATCH too short ({len(raw)}B)")
    (
        magic,
        abi_version,
        loader_id,
        flags,
        load_va,
        entry_va,
        data_va,
        code_size,
        data_size,
        bss_size,
        crc32_val,
        feature_mask,
        tag_raw,
    ) = WL_HEADER_STRUCT.unpack_from(raw, 0)
    tag = tag_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    hdr = WlPatchHeader(
        magic=magic,
        abi_version=abi_version,
        loader_id=loader_id,
        flags=flags,
        load_va=load_va,
        entry_va=entry_va,
        data_va=data_va,
        code_size=code_size,
        data_size=data_size,
        bss_size=bss_size,
        crc32=crc32_val,
        feature_mask=feature_mask,
        build_tag=tag,
    )
    code_start = WL_HEADER_STRUCT.size
    code_end = code_start + code_size
    data_end = code_end + data_size
    return hdr, raw[code_start:code_end], raw[code_end:data_end]


def validate_wl_patch(
    raw: bytes,
    *,
    expected_abi: int = LOADER_ABI_VERSION,
    expected_loader_id: int = 0,
    expected_load_va: int = WL_LOAD_VA,
    expected_data_va: int = WL_DATA_VA,
    max_code_size: int = WL_CODE_MAX,
    max_data_size: int = WL_DATA_MAX,
    max_file_size: int = WL_FILE_MAX,
) -> WlPatchHeader:
    """Validate `WL52` header, strict Loader ABI v3, non-zero loader_id, bounds, and IEEE CRC32."""
    if expected_abi != LOADER_ABI_VERSION:
        raise ValueError(
            f"Unsupported expected_abi={expected_abi} (only Loader ABI v{LOADER_ABI_VERSION} is supported)"
        )
    hdr, code_bytes, data_bytes = unpack_wl_patch(raw)
    if hdr.magic != WL_MAGIC:
        raise ValueError(f"Bad WL.PATCH magic: {hdr.magic!r} (expected {WL_MAGIC!r})")
    if hdr.abi_version != LOADER_ABI_VERSION:
        raise ValueError(
            f"WL.PATCH ABI version mismatch: patch has v{hdr.abi_version}, "
            f"resident loader requires v{LOADER_ABI_VERSION} (reflash loader)"
        )
    if hdr.loader_id == 0:
        raise ValueError(f"WL.PATCH loader_id must be non-zero in Loader v{LOADER_ABI_VERSION}")
    if expected_loader_id != 0 and hdr.loader_id != expected_loader_id:
        raise ValueError(
            f"WL.PATCH loader_id mismatch: patch={hdr.loader_id:#010x}, "
            f"resident={expected_loader_id:#010x} (reflash loader)"
        )
    if hdr.load_va != expected_load_va or hdr.data_va != expected_data_va:
        raise ValueError(
            f"Unexpected WL.PATCH VAs: load={hdr.load_va:#x} (expected {expected_load_va:#x}), "
            f"data={hdr.data_va:#x} (expected {expected_data_va:#x})"
        )
    if hdr.code_size == 0 or hdr.code_size > max_code_size or (hdr.code_size & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH code_size: {hdr.code_size} (max {max_code_size})")
    if hdr.data_size != 0 or hdr.bss_size != 0:
        raise ValueError(
            f"WL.PATCH Pure-RO violation in Loader v{LOADER_ABI_VERSION}: "
            f"data={hdr.data_size}B, bss={hdr.bss_size}B (must both be 0)"
        )
    if (hdr.data_size & 3) != 0 or hdr.data_size + hdr.bss_size > max_data_size:
        raise ValueError(
            f"Invalid WL.PATCH data/bss sizes: data={hdr.data_size}, bss={hdr.bss_size} (max {max_data_size})"
        )
    if not (hdr.load_va <= hdr.entry_va < hdr.load_va + hdr.code_size) or (hdr.entry_va & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH entry_va: {hdr.entry_va:#x}")
    expected_total = WL_HEADER_STRUCT.size + hdr.code_size + hdr.data_size
    if expected_total > max_file_size:
        raise ValueError(f"WL.PATCH total size ({expected_total}B) exceeds {max_file_size}B loader read window")
    if len(raw) != expected_total:
        raise ValueError(f"WL.PATCH size mismatch: file={len(raw)}B, header expects={expected_total}B")
    actual_crc = binascii.crc32(code_bytes + data_bytes) & 0xFFFFFFFF
    if actual_crc != hdr.crc32:
        raise ValueError(f"WL.PATCH CRC32 mismatch: actual={actual_crc:#010x}, header={hdr.crc32:#010x}")
    return hdr


def link_wl_patch_elfs(
    raws: list[bytes],
    *,
    load_va: int = WL_LOAD_VA,
    code_max: int = WL_CODE_MAX,
    data_va: int = WL_DATA_VA,
    data_max: int = WL_DATA_SAFE_LIMIT,
    entry: str = "wl_patch_init",
    external_symbols: dict[str, int] | None = None,
    placed_out: list[dict[str, object]] | None = None,
) -> tuple[bytes, bytes, int, dict[str, int]]:
    """Link ET_REL AArch64 objects into split ROX (load_va) + RW- (data_va) segments."""
    require(len(raws) > 0, "No ELF objects provided")
    ext_syms = dict(external_symbols or {})
    parsed = [_parse_elf(r) for r in raws]

    ro_secs: list[tuple[int, int, tuple, str]] = []
    rw_secs: list[tuple[int, int, tuple, str]] = []
    bss_secs: list[tuple[int, int, tuple, str]] = []

    for obj_idx, (sections, strtab, _syms) in enumerate(parsed):
        for sec_idx, s in enumerate(sections):
            sh_type, sh_flags, sh_size = s[1], s[2], s[5]
            if not (sh_flags & 2) or sh_size == 0:  # SHF_ALLOC
                continue
            name = _sec_name(strtab, s)
            if sh_type == 8:  # SHT_NOBITS (.bss)
                bss_secs.append((obj_idx, sec_idx, s, name))
            elif sh_type == 1 and (sh_flags & 1):  # SHF_WRITE PROGBITS (.data)
                rw_secs.append((obj_idx, sec_idx, s, name))
            elif sh_type == 1:
                ro_secs.append((obj_idx, sec_idx, s, name))
            else:
                raise ValueError(f"Unsupported allocatable ELF section {name} (type={sh_type})")

    ro_secs.sort(
        key=lambda item: (
            0 if item[3] == ".text.entry" else (1 if item[3].startswith(".text") else 2),
            item[0],
            item[1],
        )
    )

    code_buf = bytearray()
    data_buf = bytearray()
    placed: dict[tuple[int, int], tuple[str, int]] = {}  # (obj, sec) -> (seg, va)

    for obj_idx, sec_idx, s, _name in ro_secs:
        sh_off, sh_size, sh_align = s[4], s[5], max(16, s[8])
        pad = ((len(code_buf) + sh_align - 1) & -sh_align) - len(code_buf)
        code_buf.extend(bytes(pad))
        sec_va = load_va + len(code_buf)
        placed[(obj_idx, sec_idx)] = ("code", sec_va)
        if placed_out is not None and _name.startswith(".text"):
            placed_out.append({
                "obj_idx": obj_idx,
                "section": _name,
                "va_start": sec_va,
                "va_end": sec_va + sh_size,
                "size": sh_size,
            })
        code_buf.extend(raws[obj_idx][sh_off : sh_off + sh_size])

    for obj_idx, sec_idx, s, _name in rw_secs:
        sh_off, sh_size, sh_align = s[4], s[5], max(16, s[8])
        pad = ((len(data_buf) + sh_align - 1) & -sh_align) - len(data_buf)
        data_buf.extend(bytes(pad))
        placed[(obj_idx, sec_idx)] = ("data", data_va + len(data_buf))
        data_buf.extend(raws[obj_idx][sh_off : sh_off + sh_size])

    bss_cursor = len(data_buf)
    for obj_idx, sec_idx, s, _name in bss_secs:
        sh_size, sh_align = s[5], max(16, s[8])
        bss_cursor = (bss_cursor + sh_align - 1) & -sh_align
        placed[(obj_idx, sec_idx)] = ("bss", data_va + bss_cursor)
        bss_cursor += sh_size

    bss_size = bss_cursor - len(data_buf)
    require(len(code_buf) <= code_max, f"WL.PATCH code ({len(code_buf)}B) exceeds {code_max}B")
    require(len(data_buf) + bss_size <= data_max, f"WL.PATCH data+bss ({len(data_buf)+bss_size}B) exceeds {data_max}B")

    global_defs: dict[str, tuple[int, int]] = {}
    exported: dict[str, int] = {}
    for obj_idx, (_sections, _strtab, syms) in enumerate(parsed):
        for sym in syms:
            if (obj_idx, sym["section"]) in placed and sym["name"] and not sym["name"].startswith("$"):
                va = placed[(obj_idx, sym["section"])][1] + sym["val"]
                if sym["bind"] == 1:
                    if sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                        raise ValueError(f"Duplicate global symbol: {sym['name']}")
                    global_defs[sym["name"]] = (va, 1)
                    exported[sym["name"]] = va
                elif sym["bind"] == 2:
                    if sym["name"] not in global_defs:
                        global_defs[sym["name"]] = (va, 2)
                        exported[sym["name"]] = va
                else:
                    exported.setdefault(sym["name"], va)

    for obj_idx, (sections, _strtab, syms) in enumerate(parsed):
        raw = raws[obj_idx]
        for s in sections:
            if s[1] != 4 or s[5] == 0:  # SHT_RELA
                continue
            target_sec = s[7]
            if (obj_idx, target_sec) not in placed:
                continue
            seg_kind, sec_va = placed[(obj_idx, target_sec)]
            require(seg_kind in ("code", "data"), "Cannot apply relocation to .bss")
            out = code_buf if seg_kind == "code" else data_buf
            seg_base = load_va if seg_kind == "code" else data_va

            for at in range(s[4], s[4] + s[5], s[9]):
                r_off, r_info, r_addend = struct.unpack_from("<QQq", raw, at)
                r_type, r_sym = r_info & 0xFFFFFFFF, r_info >> 32
                sym = syms[r_sym]
                if sym["bind"] == 2 and sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                    sym_va = global_defs[sym["name"]][0]
                elif (obj_idx, sym["section"]) in placed:
                    sym_va = placed[(obj_idx, sym["section"])][1] + sym["val"]
                elif sym["section"] == 0 and sym["name"] in global_defs:
                    sym_va = global_defs[sym["name"]][0]
                elif sym["section"] == 0 and sym["name"] in ext_syms:
                    sym_va = ext_syms[sym["name"]]
                elif sym["section"] == 0 and sym["name"].startswith("original_"):
                    sym_va = int(sym["name"].removeprefix("original_"), 16)
                else:
                    raise ValueError(f"Unresolved external symbol in WL.PATCH: {sym['name']}")

                p = sec_va + r_off
                target_val = sym_va + r_addend
                buf_off = p - seg_base
                apply_aarch64_reloc(
                    out,
                    buf_off,
                    p,
                    r_type,
                    target_val,
                    context=" in WL.PATCH (use -mcmodel=large for .data)",
                )

    require(entry in exported, f"WL.PATCH entry symbol not found: {entry}")
    return bytes(code_buf), bytes(data_buf), bss_size, exported


def atomic_write_bytes(dst: Path, data: bytes) -> None:
    """Atomically write bytes to dst via a same-directory temp file + fsync + os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def build_wl_patch(
    c_sources: list[Path],
    *,
    include_dirs: list[Path] | None = None,
    external_symbols: dict[str, int] | None = None,
    entry: str = "wl_patch_init",
    abi_version: int = LOADER_ABI_VERSION,
    loader_id: int = 0,
    feature_mask: int = 0xFFFFFFFF,
    build_tag: str = "z52-dev",
    flags: int = WL_FLAG_AUTO_ARM,
    out_path: Path | None = None,
    compiler: str = "clang",
    extra_flags: list[str] | None = None,
    load_va: int = WL_LOAD_VA,
    code_max: int = WL_CODE_MAX,
    data_va: int = WL_DATA_VA,
    data_max: int = WL_DATA_SAFE_LIMIT,
    debug_objs_dir: Path | None = None,
    debug_sections_out: list[dict[str, object]] | None = None,
) -> tuple[bytes, WlPatchHeader, dict[str, int]]:
    """Compile C feature sources and emit a ready-to-copy `Z52/WL.PATCH` binary."""
    require(len(c_sources) > 0, "No C sources supplied to build_wl_patch")
    require(
        abi_version == LOADER_ABI_VERSION,
        f"Unsupported WL.PATCH abi_version={abi_version} (only Loader ABI v{LOADER_ABI_VERSION} is supported)",
    )
    require(
        0 < loader_id <= 0xFFFFFFFF,
        f"WL.PATCH loader_id must be a non-zero uint32 in Loader v{LOADER_ABI_VERSION}, got {loader_id:#x}",
    )
    with tempfile.TemporaryDirectory() as td:
        raws: list[bytes] = []
        obj_names: list[str] = []
        if debug_objs_dir is not None:
            debug_objs_dir.mkdir(parents=True, exist_ok=True)
        for idx, sp in enumerate(c_sources):
            obj_name = f"{idx}_{sp.stem}.o"
            obj = (debug_objs_dir / obj_name) if debug_objs_dir is not None else (Path(td) / obj_name)
            cmd = [
                compiler,
                "--target=aarch64-none-elf",
                "-mcpu=cortex-a53",
                "-fno-unroll-loops",
                "-O2",
                "-mcmodel=large",
                "-ffreestanding",
                "-fno-pic",
                "-fno-asynchronous-unwind-tables",
                "-fno-unwind-tables",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-c",
                str(sp),
                "-o",
                str(obj),
            ]
            if debug_objs_dir is not None:
                cmd.append("-g")
            for inc in include_dirs or []:
                cmd.extend(["-I", str(inc)])
            if extra_flags:
                cmd.extend(extra_flags)
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Clang compile failed for {sp}:\n{res.stderr}")
            raws.append(obj.read_bytes())
            obj_names.append(obj_name)

        eff_code_max = min(code_max, WL_CODE_MAX)
        eff_data_max = min(data_max, WL_DATA_SAFE_LIMIT)
        placed_sections: list[dict[str, object]] | None = [] if debug_sections_out is not None else None
        code_bytes, data_bytes, bss_size, syms = link_wl_patch_elfs(
            raws,
            load_va=load_va,
            code_max=eff_code_max,
            data_va=data_va,
            data_max=eff_data_max,
            entry=entry,
            external_symbols=external_symbols,
            placed_out=placed_sections,
        )
        if debug_sections_out is not None and placed_sections is not None:
            for item in placed_sections:
                oi = int(item["obj_idx"])
                debug_sections_out.append({
                    "va_start": f"{int(item['va_start']):#010x}",
                    "va_end": f"{int(item['va_end']):#010x}",
                    "size": int(item["size"]),
                    "section": str(item["section"]),
                    "obj": f"debug_objs/{obj_names[oi]}",
                    "source": str(c_sources[oi]),
                })
        patch_bytes = pack_wl_patch(
            code_bytes,
            entry_va=syms[entry],
            data_bytes=data_bytes,
            bss_size=bss_size,
            abi_version=abi_version,
            loader_id=loader_id,
            flags=flags,
            load_va=load_va,
            data_va=data_va,
            code_max=eff_code_max,
            data_max=eff_data_max,
            feature_mask=feature_mask,
            build_tag=build_tag,
        )
        hdr = validate_wl_patch(
            patch_bytes,
            expected_abi=abi_version,
            expected_loader_id=loader_id,
            expected_load_va=load_va,
            expected_data_va=data_va,
            max_code_size=eff_code_max,
            max_data_size=eff_data_max,
            max_file_size=min(WL_FILE_MAX, eff_code_max),
        )
        if out_path is not None:
            atomic_write_bytes(out_path, patch_bytes)
        return patch_bytes, hdr, syms


@dataclass(frozen=True)
class SymRef:
    """Symbolic reference to a C symbol inside WL.PATCH resolved at link time."""

    name: str


class SymbolicSymMap(dict):
    """Mapping passed as ctx.symbols during WL.PATCH recording; returns SymRef(name)."""

    def __getitem__(self, key: str) -> SymRef:
        require(key.isidentifier(), f"Invalid C symbol name in WL.PATCH hook: {key!r}")
        return SymRef(key)


class RuntimeDataPatcher:
    """Drop-in PatchBuilder proxy that verifies & records writable .data writes for wl_patch_init()."""

    def __init__(self, img: Image) -> None:
        self.img = img
        self.ops: list[tuple[int, int, int | SymRef, str]] = []  # (va, width_bits, val, purpose)

    def _check_data_va(self, va: int, nbytes: int, purpose: str) -> None:
        t = self.img.target
        data_va = t.data_va
        data_end = data_va + t.data_bytes
        require(
            data_va <= va and va + nbytes <= data_end,
            f"WL.PATCH runtime patch '{purpose}' at {va:#x} is outside writable .data "
            f"({data_va:#x}..{data_end:#x}); .text patches must use LOADER_HOOK_SLOTS",
        )

    def _put(
        self, va: int, val: int | SymRef, purpose: str, bits: int, fmt: str, expected: int | None
    ) -> None:
        nbytes = bits // 8
        self._check_data_va(va, nbytes, purpose)
        if expected is not None:
            actual = struct.unpack(fmt, self.img.read(va, nbytes))[0]
            require(
                actual == expected,
                f"WL.PATCH .data expected mismatch at {va:#x} ({purpose}): "
                f"got {actual:#x}, expected {expected:#x}",
            )
        self.ops.append((va, bits, val, purpose))

    def put_u64(self, va: int, val: int | SymRef, purpose: str, *, expected: int | None = None) -> None:
        self._put(va, val, purpose, 64, "<Q", expected)

    def put_u32(self, va: int, val: int | SymRef, purpose: str, *, expected: int | None = None) -> None:
        self._put(va, val, purpose, 32, "<I", expected)

    def put_u16(self, va: int, val: int, purpose: str, *, expected: int | None = None) -> None:
        self._put(va, val, purpose, 16, "<H", expected)

    def referenced_symbols(self) -> list[str]:
        seen: list[str] = []
        for _va, _bits, val, _purpose in self.ops:
            if isinstance(val, SymRef) and val.name not in seen:
                seen.append(val.name)
        return seen

    def emit_c_decls(self) -> list[str]:
        return [f"extern const char {sym}[];" for sym in self.referenced_symbols()]

    def emit_c_apply_stmts(self) -> list[str]:
        if not self.ops:
            return []
        lines: list[str] = ["    /* Verified runtime .data hooks (menus, native sub-pages, NCTG) */"]
        for va, bits, val, purpose in self.ops:
            ctype = f"uint{bits}_t"
            if isinstance(val, SymRef):
                rhs = f"({ctype})(uintptr_t)(&{val.name})"
            else:
                suffix = "ULL" if bits == 64 else "u"
                rhs = f"{val:#x}{suffix}"
            clean_comment = purpose.replace("*/", "* /")
            lines.append(f"    *(volatile {ctype} *)(uintptr_t){va:#x}ULL = {rhs}; /* {clean_comment} */")
        lines.append('    __asm__ volatile("dmb ishst" ::: "memory");')
        return lines

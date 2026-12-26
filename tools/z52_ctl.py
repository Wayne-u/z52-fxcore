#!/usr/bin/env python3
"""Inspect or control the running FXCore custom firmware in QEMU over QMP/GDB.

Addresses are sourced via `z52patch.target.load_target()` and build manifest.json.
QMP, GDB RSP, and QSD1/QSD2 VFS primitives live in `tools/qemu_harness.py`.

Usage:
  python3 tools/z52_ctl.py status
  python3 tools/z52_ctl.py arm | disarm
  python3 tools/z52_ctl.py persist-status
  python3 tools/z52_ctl.py menu-status
  python3 tools/z52_ctl.py log-status | log-mode <nlog|slog3|log3g10> | log-tables
  python3 tools/z52_ctl.py fc-status | fc-set <off|arri|smallhd>
  python3 tools/z52_ctl.py lv-status
  python3 tools/z52_ctl.py shutter-status | shutter-set <stock|leica|dslr|film>
  python3 tools/z52_ctl.py lut-status | lut-set <off|1..16|slot1..slot16|rescan> [...]
  python3 tools/z52_ctl.py log-lut-status | log-lut-set <off|rec709|1..16|slot1..slot16|force=0|1|rescan> [...]
  python3 tools/z52_ctl.py nraw-status | nraw-set <normal|basic|low|fine|4k16x9|4k3x2|6k16x9|6k3x2|force=0|1> ...
  python3 tools/z52_ctl.py pcnnp-status
  python3 tools/z52_ctl.py pcnnp-allow-write <0|1>
  python3 tools/z52_ctl.py pcnnp-set <stock|high|strict|sd> [allow_write=0|1]
    0 = verify-only (default safety latch)
    1 = allow live NPU DRAM writes only with guaranteed NPU quiescence
    These commands update runtime RAM only. An omitted latch stays unchanged.
  python3 tools/z52_ctl.py loader-status | loader-inject <path-to-WL.PATCH>
  python3 tools/z52_ctl.py vfs-status | vfs-stage [--dir <sd_root>] [--clear] [<rel_path>=<local_file> ...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.qemu_harness import (  # noqa: E402
    LOADER_ST as LOADER_ST_NAMES,
    LOADER_STATE_VA,
    QEMU_EXT_PAYLOAD_VA,
    QEMU_STAGING_VA,
    QEMU_VFS_DIR_SIZE,
    QEMU_VFS_ENTRY_SIZE,
    QEMU_VFS_HDR_SIZE,
    QEMU_VFS_MAGIC,
    QEMU_VFS_MAX_FILES,
    QEMU_VFS_VA,
    RUN_DIR,
    Z52Qmp,
    collect_vfs_dir_files,
    gdb_write_u32,
    inject_mailbox,
    normalize_vfs_rel_path,
    qmp_try_cont,
    vfs_stage_files,
)
from z52patch.slots import LOADER_ABI_VERSION, LOADER_MANIFEST_SCHEMA_VERSION  # noqa: E402
from z52patch.target import load_target  # noqa: E402

_TARGET = load_target()
_BUDGETS = _TARGET.budgets
FW_DATA = _TARGET.fw_data
STATE_RAM_VA = _BUDGETS.state_ram_va
CORE_RAM_SIZE = _BUDGETS.core_ram_size

# Fixed core RAM offsets (verified by _Static_assert in runtime/core/z52_ram.h & z52_loader.h)
GATE_STATE_VA = STATE_RAM_VA + 0x00
PERSIST_STATE_VA = STATE_RAM_VA + 0x40
MENU_STATE_VA = STATE_RAM_VA + 0x60
LV_CTRL_VA = STATE_RAM_VA + 0xC0
LOADER_API_OFFSET = 0x8C0
LOADER_TAIL_OFFSET = 0x980
LOADER_PROFILE_NAMES = {0: "release", 1: "debug"}

# SNOR Persistence Words 2..4 (0x0F20, 0x0F2C, 0x0F4B)
PERSIST_WORD2_VA = FW_DATA.PERSIST_WORD2_VA
PERSIST_WORD3_VA = FW_DATA.PERSIST_WORD3_VA
PERSIST_WORD4_VA = FW_DATA.PERSIST_WORD4_VA
PERSIST_MAGIC_MASK = 0xE000
PERSIST_MAGIC_VAL = 0xA000

SOCK_DEFAULT = RUN_DIR / "qmp.sock"
MANIFEST_SD_DEBUG = ROOT / "build" / "sd_card_debug" / "patch_manifest.json"
MANIFEST_SD_RELEASE = ROOT / "build" / "sd_card" / "patch_manifest.json"
MANIFEST_DEFAULT = ROOT / "build" / "default" / "manifest.json"
MANIFEST_FULL = ROOT / "build" / "full" / "manifest.json"
DEFAULT_MANIFEST_CANDIDATES = (
    MANIFEST_SD_DEBUG,
    MANIFEST_SD_RELEASE,
    MANIFEST_FULL,
    MANIFEST_DEFAULT,
)

PHOTO_LUT_HEADER = ROOT / "features" / "photo" / "photo_lut" / "photo_lut.h"
LOG_LUT_HEADER = ROOT / "features" / "video" / "log_lut" / "z52_log_lut.h"
LUT_IO_HEADER = ROOT / "runtime" / "services" / "z52_lut_io.h"

STATE_NAMES = {0: "INERT", 1: "ARMED", 2: "DISARMED"}
SRC_NAMES = {0: "NONE", 1: "SD_FILE", 2: "CMD", 3: "MENU"}
LOG_NAMES = {0: "N-Log", 1: "S-Log3", 2: "Log3G10"}
LOG_LUT_NAMES = {0: "OFF", 1: "01: Rec.709", **{i: f"{i:02d}: (Empty)" for i in range(2, 17)}}
FC_NAMES = {0: "OFF", 1: "ARRI IRE", 2: "SmallHD"}
SHUTTER_NAMES = {
    0: "Stock", 1: "Leica M", 2: "Mech DSLR", 3: "Film Click",
    **{i: f"Slot {i:02d}" for i in range(4, 17)},
}
LUT_NAMES = {0: "OFF", **{i: f"{i:02d}: (Empty)" for i in range(1, 17)}}
LV_OWNER_NAMES = {0: "NONE", 1: "FC", 2: "LOG_LUT", 4: "PHOTO_FX"}
LV_BYPASS_NAMES = {
    0: "NONE", 1: "NO_REQUEST", 2: "WRONG_SHOOT_MODE", 3: "DISP_STATE",
    4: "NOT_ISP_QUEUE", 5: "INVALID_DESC", 6: "UNSUPPORTED_FMT", 7: "INVALID_GEOM",
    8: "UNMAPPED_BUF", 9: "BUSY_CONTENTION", 10: "TASK_ACTIVE_SLOT17", 11: "RETAIN_PRIMING",
    12: "SCANOUT_PROTECT", 13: "GUARD_DEDUP", 14: "HSFC_PRECAP", 15: "FC_PRIORITY",
}
NRAW_QUAL_NAMES = {0: "Normal 1.5", 1: "Basic 1.0", 2: "Low 0.8", 3: "Fine 2.0"}
NRAW_FMT_NAMES = {0: "4K 16:9", 1: "4K 3:2 OG", 2: "6K 16:9", 3: "6K 3:2 OG"}
LOADER_SRC_NAMES = {0: "NONE", 1: "SD_A", 2: "SD_B", 3: "QEMU_MAILBOX", 4: "SKIPPED"}

PHOTO_LUT_V2_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "loaded_mask": (0x44, 4, 4), "imported_mask": (0x48, 4, 4),
    "scan_done": (0x4C, 4, 4), "rescan_req": (0x50, 4, 4),
    "last_vfs_gen": (0x54, 4, 4), "load_errors": (0x58, 4, 4),
    "slot_crc": (0x5C, 4, 32), "slot_src": (0x7C, 1, 8),
    "slot_names": (0x84, 32, 256), "slot_shorts": (0x184, 8, 64),
}
LOG_LUT_V2_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "persist_loaded": (0x38, 4, 4), "persist_saves": (0x3C, 4, 4),
    "loaded_mask": (0x40, 4, 4), "imported_mask": (0x44, 4, 4),
    "scan_done": (0x48, 4, 4), "rescan_req": (0x4C, 4, 4),
    "last_vfs_gen": (0x50, 4, 4), "load_errors": (0x54, 4, 4),
    "slot_crc": (0x58, 4, 32), "slot_src": (0x78, 1, 8),
    "slot_names": (0x80, 32, 256), "slot_shorts": (0x180, 8, 64),
}


# ---- SNOR persistence word CRC-8 decoder (mirrors runtime/services/z52_persist.c) ----


def _crc8_16(payload: int) -> int:
    crc = 0
    for i in range(2):
        crc ^= (payload >> (i * 8)) & 0xFF
        for _ in range(8):
            crc = ((crc << 1) ^ (0x07 if (crc & 0x80) else 0)) & 0xFF
    return crc


def decode_persist_word(word: int) -> dict[str, Any]:
    """Decode a 32-bit Nikon SNOR persistence word (0x0F0B or 0x0F20)."""
    stock_byte = word & 0xFF
    if (word >> 8) == 0:
        return {
            "valid": False, "factory_empty": True, "stock_byte": hex(stock_byte),
            "payload": "0x0", "payload_int": 0, "crc8": "0x00",
        }
    payload = (word >> 8) & 0xFFFF
    chk = (word >> 24) & 0xFF
    magic_ok = (payload & PERSIST_MAGIC_MASK) == PERSIST_MAGIC_VAL
    crc_ok = _crc8_16(payload) == chk
    return {
        "valid": magic_ok and crc_ok, "factory_empty": False, "stock_byte": hex(stock_byte),
        "payload": hex(payload), "payload_int": payload, "crc8": f"{chk:#04x}",
        "magic_ok": magic_ok, "crc_ok": crc_ok,
    }


# ---- C struct offset parser (auto-syncs with photo_lut.h / z52_log_lut.h) ----

_BASE_C_TYPES: dict[str, tuple[int, int]] = {
    "char": (1, 1), "int8_t": (1, 1), "uint8_t": (1, 1),
    "int16_t": (2, 2), "uint16_t": (2, 2),
    "int": (4, 4), "int32_t": (4, 4), "uint32_t": (4, 4),
    "int64_t": (8, 8), "uint64_t": (8, 8), "uintptr_t": (8, 8), "size_t": (8, 8),
}


def _strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _eval_c_dim(expr: str, macros: dict[str, int]) -> int:
    tok = expr.strip()
    if tok in macros:
        return macros[tok]
    m = re.fullmatch(r"(0x[0-9a-fA-F]+|\d+)[uUlL]*", tok)
    if m:
        return int(m.group(1), 0)
    replaced = re.sub(r"\b([A-Za-z_]\w*)\b", lambda mo: str(macros.get(mo.group(1), mo.group(1))), tok)
    replaced = re.sub(r"(0x[0-9a-fA-F]+|\d+)[uUlL]+", r"\1", replaced)
    if re.fullmatch(r"[0-9a-fA-FxX+\-*/()\s]+", replaced):
        return int(eval(replaced, {"__builtins__": {}}, {}))  # noqa: S307
    raise ValueError(f"Unsupported C array dim: {expr!r}")


def _parse_c_macros(text: str) -> dict[str, int]:
    return {
        m.group(1): int(m.group(2), 0)
        for m in re.finditer(r"^\s*#define\s+([A-Za-z_]\w*)\s+\(?((?:0x[0-9a-fA-F]+|\d+))[uUlL]*\)?\s*$", text, re.M)
    }


def _parse_c_struct_layout(
    header_paths: list[Path],
    target_typedef: str,
    defaults: dict[str, tuple[int, int, int]],
) -> dict[str, tuple[int, int, int]]:
    """Compute field -> (offset, elem_size, total_size) from C headers, falling back to defaults."""
    macros: dict[str, int] = {}
    combined_structs: list[tuple[str, str]] = []
    static_asserts: dict[str, int] = {}

    for hp in header_paths:
        if not hp.exists():
            continue
        clean = _strip_c_comments(hp.read_text(encoding="utf-8", errors="replace"))
        macros.update(_parse_c_macros(clean))
        for sm in re.finditer(r"typedef\s+struct(?:\s+\w+)?\s*\{([^}]*)\}\s*(\w+)\s*;", clean, re.S):
            combined_structs.append((sm.group(2), sm.group(1)))
        for am in re.finditer(
            rf"_Static_assert\s*\(\s*offsetof\s*\(\s*{re.escape(target_typedef)}\s*,\s*(\w+)\s*\)\s*==\s*(0x[0-9a-fA-F]+|\d+)[uUlL]*",
            clean,
        ):
            static_asserts[am.group(1)] = int(am.group(2), 0)

    struct_info: dict[str, tuple[int, int, dict[str, tuple[int, int, int]]]] = {}
    for sname, body in combined_structs:
        off = 0
        max_align = 1
        fields: dict[str, tuple[int, int, int]] = {}
        ok = True
        for stmt in body.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.startswith("#"):
                continue
            fm = re.match(
                r"^(?:const\s+|volatile\s+)?([A-Za-z_]\w*)\s+([A-Za-z_]\w*)((?:\s*\[[^\]]+\])*)$",
                stmt,
            )
            if not fm:
                ok = False
                break
            ctype, fname, arr_part = fm.group(1), fm.group(2), fm.group(3)
            if ctype in _BASE_C_TYPES:
                base_sz, align = _BASE_C_TYPES[ctype]
                sub_fields = None
            elif ctype in struct_info:
                base_sz, align, sub_fields = struct_info[ctype]
            else:
                ok = False
                break
            dims: list[int] = []
            if arr_part:
                try:
                    for dm in re.finditer(r"\[([^\]]+)\]", arr_part):
                        dims.append(_eval_c_dim(dm.group(1), macros))
                except ValueError:
                    ok = False
                    break
            off = (off + align - 1) & ~(align - 1)
            max_align = max(max_align, align)
            if not dims:
                total = elem = base_sz
            elif len(dims) == 1:
                total, elem = base_sz * dims[0], base_sz
            else:
                inner = 1
                for d in dims[1:]:
                    inner *= d
                elem = base_sz * inner
                total = elem * dims[0]
            fields[fname] = (off, elem, total)
            if sub_fields and not dims:
                for sf_name, (sf_off, sf_elem, sf_tot) in sub_fields.items():
                    fields.setdefault(sf_name, (off + sf_off, sf_elem, sf_tot))
            off += total
        if ok:
            total_sz = (off + max_align - 1) & ~(max_align - 1)
            struct_info[sname] = (total_sz, max_align, fields)

    result = dict(defaults)
    if target_typedef in struct_info:
        result.update(struct_info[target_typedef][2])
    for k, forced_off in static_asserts.items():
        if k in result:
            _, elem, tot = result[k]
            result[k] = (forced_off, elem, tot)
    return result


def resolve_feature_ram_va(manifest_path: Path | None, feature_name: str) -> int:
    candidates = (manifest_path,) if manifest_path is not None else DEFAULT_MANIFEST_CANDIDATES
    for path in candidates:
        if path.exists():
            m = json.loads(path.read_text(encoding="utf-8"))
            slots = m.get("ram_slots", {})
            if feature_name in slots:
                return int(slots[feature_name]["va"])
    raise RuntimeError(
        f"Feature '{feature_name}' RAM slot not found in {[str(p) for p in candidates]}. "
        "Pass --manifest <path-to-manifest.json>."
    )


def _read_loader_manifest_meta(path: Path | None) -> tuple[dict[str, Any], int, int] | None:
    if path is None:
        return None
    if not path.exists():
        raise ValueError(f"Loader manifest not found: {path}")
    mdoc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(mdoc, dict):
        raise ValueError(f"Loader manifest must be a JSON object: {path}")
    abi = mdoc.get("abi_version")
    if isinstance(abi, bool) or not isinstance(abi, int) or abi != LOADER_ABI_VERSION:
        raise ValueError(
            f"Unsupported loader manifest abi_version={abi!r} in {path} (only Loader v{LOADER_ABI_VERSION} is supported)"
        )
    schema = mdoc.get("schema_version")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != LOADER_MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported loader manifest schema_version={schema!r} in {path} (expected {LOADER_MANIFEST_SCHEMA_VERSION})"
        )
    raw_slots = mdoc.get("slots")
    if not isinstance(raw_slots, list) or not raw_slots or not all(isinstance(s, dict) for s in raw_slots):
        raise ValueError(f"Loader v{LOADER_ABI_VERSION} manifest {path} missing required structured 'slots' list")
    prof = mdoc.get("profile")
    if prof not in ("release", "debug"):
        raise ValueError(f"Loader v{LOADER_ABI_VERSION} manifest {path} missing valid 'profile': {prof!r}")
    lid_raw = mdoc.get("loader_id")
    if isinstance(lid_raw, bool) or lid_raw is None:
        raise ValueError(f"Loader v{LOADER_ABI_VERSION} manifest {path} missing valid non-zero 'loader_id'")
    try:
        lid = int(lid_raw, 0) if isinstance(lid_raw, str) else int(lid_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Loader v{LOADER_ABI_VERSION} manifest {path} has invalid 'loader_id': {lid_raw!r}") from exc
    if lid <= 0 or lid > 0xFFFFFFFF:
        raise ValueError(f"Loader v{LOADER_ABI_VERSION} manifest {path} requires non-zero uint32 'loader_id', got {lid_raw!r}")
    return mdoc, abi, lid


def _decode_cstr(buf: bytes) -> str:
    return buf.split(b"\x00", 1)[0].decode("ascii", errors="replace")


def _extract_slot_bank_fields(
    raw: bytes,
    layout: dict[str, tuple[int, int, int]],
    *,
    include_persist: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {}

    def _u32(name: str) -> int:
        off, _, _ = layout[name]
        return struct.unpack_from("<I", raw, off)[0] if off + 4 <= len(raw) else 0

    if include_persist:
        out["persist_loaded"] = bool(_u32("persist_loaded"))
        out["persist_saves"] = _u32("persist_saves")

    out["loaded_mask"] = hex(_u32("loaded_mask"))
    out["imported_mask"] = hex(_u32("imported_mask"))
    out["scan_done"] = bool(_u32("scan_done"))
    out["rescan_req"] = bool(_u32("rescan_req"))
    out["last_vfs_gen"] = _u32("last_vfs_gen")
    out["load_errors"] = _u32("load_errors")

    crc_off, crc_elem, crc_tot = layout["slot_crc"]
    n_crc = crc_tot // max(1, crc_elem)
    out["slot_crcs"] = (
        [f"{c:#010x}" for c in struct.unpack_from(f"<{n_crc}I", raw, crc_off)]
        if (crc_off + crc_tot <= len(raw) and n_crc > 0) else []
    )

    src_off, src_elem, src_tot = layout["slot_src"]
    n_src = src_tot // max(1, src_elem)
    srcs: list[Any] = []
    if src_off + src_tot <= len(raw) and n_src > 0:
        fmt = f"<{n_src}I" if src_elem == 4 else f"<{n_src}B"
        for val in struct.unpack_from(fmt, raw, src_off):
            srcs.append(chr(val) if (0x41 <= val <= 0x5A or 0x61 <= val <= 0x7A) else val)
    out["slot_srcs"] = srcs

    for key, out_key in (("slot_names", "slot_names"), ("slot_shorts", "slot_shorts")):
        off, stride, tot = layout[key]
        n = tot // max(1, stride)
        out[out_key] = (
            [_decode_cstr(raw[off + i * stride : off + (i + 1) * stride]) for i in range(n)]
            if off + tot <= len(raw) else []
        )
    return out


# ---- CLI Command Handlers ----

@dataclass(frozen=True)
class _CtlCtx:
    sock: Path
    gdb_port: int
    manifest: Path | None
    args: list[str]
    no_cont: bool

    def maybe_cont(self) -> None:
        if not self.no_cont:
            qmp_try_cont(self.sock)

    def qmp(self) -> Z52Qmp:
        return Z52Qmp(self.sock, timeout=5.0)


def _dump_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2))


def _cmd_status(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        magic, ver, state, cmd, fmask, src, ever, polls, rc = qmp.read_words(GATE_STATE_VA, 9)
    _dump_json({
        "magic": hex(magic), "magic_ok": magic == 0x5A353247, "version": ver,
        "state": STATE_NAMES.get(state, f"UNKNOWN({state})"), "cmd": cmd,
        "feature_mask": hex(fmask), "arm_source": SRC_NAMES.get(src, f"UNKNOWN({src})"),
        "ever_armed": bool(ever), "poll_count": polls, "last_probe_rc": rc,
    })


def _cmd_arm_disarm(action: str, ctx: _CtlCtx) -> None:
    cmd_val = 1 if action == "arm" else 2
    gdb_write_u32("127.0.0.1", ctx.gdb_port, GATE_STATE_VA + 0x0C, cmd_val)
    ctx.maybe_cont()
    print(f"[+] Sent Z52_CMD_{action.upper()} ({cmd_val}) to {GATE_STATE_VA + 0x0C:#x} via GDB :{ctx.gdb_port}")


def _cmd_persist_status(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        valid, payload, saves = qmp.read_words(PERSIST_STATE_VA, 3)
        pw = qmp.read_words(FW_DATA.PERSIST_WORD_VA, 1)[0]
        pw2 = qmp.read_words(PERSIST_WORD2_VA, 1)[0]
        pw3 = qmp.read_words(PERSIST_WORD3_VA, 1)[0]
        pw4 = qmp.read_words(PERSIST_WORD4_VA, 1)[0]
    d1, d2, d3, d4 = map(decode_persist_word, (pw, pw2, pw3, pw4))
    p1, p2, p3, p4 = d1["payload_int"], d2["payload_int"], d3["payload_int"], d4["payload_int"]
    lut_str_enc = (p3 >> 6) & 0x3 if d3["valid"] else 0
    shutter_raw = (p3 >> 8) & 0x1F if d3["valid"] else 0
    _dump_json({
        "valid": bool(valid), "last_payload": hex(payload), "save_count": saves,
        "snor_word": hex(pw),
        "snor_word_decoded": {
            "valid": d1["valid"], "stock_byte": d1["stock_byte"], "payload": d1["payload"],
            "fc": (p1 >> 0) & 0x3 if d1["valid"] else 0,
            "nraw_tier": (p1 >> 6) & 0x3 if d1["valid"] else 0,
            "log": (p1 >> 8) & 0x3 if d1["valid"] else 0,
            "opengate": (p1 >> 10) & 0x3 if d1["valid"] else 0,
        },
        "snor_word2_va": hex(PERSIST_WORD2_VA), "snor_word2": hex(pw2), "snor_word2_valid": d2["valid"],
        "snor_word2_decoded": {
            "valid": d2["valid"], "stock_byte": d2["stock_byte"], "payload": d2["payload"],
            "nraw_restore": (p2 >> 8) & 0x1F if d2["valid"] else 0,
        },
        "snor_word3_va": hex(PERSIST_WORD3_VA), "snor_word3": hex(pw3), "snor_word3_valid": d3["valid"],
        "snor_word3_decoded": {
            "valid": d3["valid"], "stock_byte": d3["stock_byte"], "payload": d3["payload"],
            "mist": (p3 >> 0) & 0x7 if d3["valid"] else 0,
            "grain": (p3 >> 3) & 0x7 if d3["valid"] else 0,
            "photo_lut_strength": (lut_str_enc + 3) & 0x3,
            "shutter": (shutter_raw - 1) if shutter_raw >= 1 else 0,
        },
        "snor_word4_va": hex(PERSIST_WORD4_VA), "snor_word4": hex(pw4), "snor_word4_valid": d4["valid"],
        "snor_word4_decoded": {
            "valid": d4["valid"], "stock_byte": d4["stock_byte"], "payload": d4["payload"],
            "photo_lut": (p4 >> 0) & 0x1F if d4["valid"] else 0,
            "log_lut": (p4 >> 5) & 0x1F if d4["valid"] else 0,
        },
    })


def _cmd_lv_status(ctx: _CtlCtx) -> None:
    gate_va = resolve_feature_ram_va(ctx.manifest, "gate")
    with ctx.qmp() as qmp:
        ctrl_raw = qmp.read_bytes(LV_CTRL_VA, 64)
        cache_hdr = qmp.read_bytes(gate_va, 32)
        cache_tail = qmp.read_bytes(gate_va + 0x61C, 24)
    fc_va, log_va, _photo_va, fc_f, log_f, _photo_f, lw, lh, lgen, owner, skips, ly_va = struct.unpack_from(
        "<QQQIIIIIIIIQ", ctrl_raw, 0
    )
    c_magic, _gnext, _fc_cva, _fc_cgen, busy, task_active = struct.unpack_from("<IIQIII", cache_hdr, 0)
    fc_inflight, fc_delayed, no_ret_streak, frame_seq, last_owner, last_bypass = struct.unpack_from("<6I", cache_tail, 0)
    _dump_json({
        "lv_ctrl_va": hex(LV_CTRL_VA), "gate_cache_va": hex(gate_va),
        "fc_lut_va": hex(fc_va), "log_lut_va": hex(log_va),
        "fc_frames": fc_f, "log_lut_frames": log_f, "last_w": lw, "last_h": lh, "lut_gen": lgen,
        "active_owner": LV_OWNER_NAMES.get(owner, f"UNKNOWN({owner})"),
        "skip_count": skips, "last_y_va": hex(ly_va), "cache_magic_ok": c_magic == 0x5A354C56,
        "busy": busy, "task_active": task_active, "fc_inflight": fc_inflight,
        "fc_delayed": fc_delayed, "fc_no_retain_streak": no_ret_streak, "frame_seq": frame_seq,
        "last_owner": LV_OWNER_NAMES.get(last_owner, f"UNKNOWN({last_owner})"),
        "last_bypass_reason": LV_BYPASS_NAMES.get(last_bypass, f"UNKNOWN({last_bypass})"),
    })


def _cmd_menu_status(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        ve, vr, oc, se, pk, active, last_item, last_row = qmp.read_words(MENU_STATE_VA, 8)
    _dump_json({
        "video_entry_cnt": ve, "video_refresh_cnt": vr, "open_custom_cnt": oc,
        "sub_entry_cnt": se, "pick_cnt": pk,
        "active_custom_idx": None if active == 0xFFFFFFFF else active,
        "last_picked_item": last_item, "last_picked_row": last_row,
    })


def _cmd_log_status(ctx: _CtlCtx) -> None:
    log_va = resolve_feature_ram_va(ctx.manifest, "log")
    with ctx.qmp() as qmp:
        pw = qmp.read_words(FW_DATA.PERSIST_WORD_VA, 1)[0]
        magic, ver, req, applied, va_mode, bk, applies, restores, pload, psaves, ntag, nname = qmp.read_words(log_va, 12)
    _dump_json({
        "ram_va": hex(log_va), "magic": hex(magic), "magic_ok": magic == 0x5A35324C, "version": ver,
        "requested_mode": LOG_NAMES.get(req, f"UNKNOWN({req})"),
        "applied_mode": LOG_NAMES.get(applied, f"UNKNOWN({applied})"),
        "view_assist_mode": LOG_NAMES.get(va_mode, f"UNKNOWN({va_mode})"),
        "backup_ready": bool(bk), "apply_count": applies, "restore_count": restores,
        "persist_loaded": bool(pload), "persist_saves": psaves, "persist_word": hex(pw),
        "nctg_tag_count": ntag, "nctg_name_count": nname,
    })


def _cmd_log_tables(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        _dump_json({
            "m1_nlog": qmp.read_i16s(FW_DATA.DATA_M1_NLOG_VA, 9),
            "rgb15_r_first4": qmp.read_u16s(FW_DATA.DATA_RGB15_NLOG_VA, 4),
            "rgb15_g_first4": qmp.read_u16s(FW_DATA.DATA_RGB15_NLOG_VA + 0x1CA, 4),
            "rgb15_b_first4": qmp.read_u16s(FW_DATA.DATA_RGB15_NLOG_VA + 2 * 0x1CA, 4),
            "rgb15_r_peak": qmp.read_u16s(FW_DATA.DATA_RGB15_NLOG_VA + 228 * 2, 1)[0],
            "nlg12_first4": qmp.read_u16s(FW_DATA.DATA_NLG12_NLOG_VA, 4),
            "nlg12_peak": qmp.read_u16s(FW_DATA.DATA_NLG12_NLOG_VA + 228 * 2, 1)[0],
            "m2_nlog": qmp.read_i16s(FW_DATA.DATA_M2_NLOG_VA, 9),
            "cpxs_node0": qmp.read_i16s(FW_DATA.DATA_CPXS_VA, 6),
            "va_mat_lcd": qmp.read_i16s(FW_DATA.DATA_VA_MAT_LCD_VA + 2, 9),
            "va_mat_evf": qmp.read_i16s(FW_DATA.DATA_VA_MAT_EVF_VA + 2, 9),
            "va_curb_lcd_mid": qmp.read_u16s(FW_DATA.DATA_VA_CURB_LCD_VA + 20 * 2, 4),
            "va_cb_word": hex(qmp.read_words(FW_DATA.VA_CB_WORD_VA, 1)[0]),
        })


def _cmd_simple_mode_set(
    ctx: _CtlCtx, *, feature: str, field_label: str, usage: str, mode_map: dict[str, int]
) -> None:
    va = resolve_feature_ram_va(ctx.manifest, feature)
    mode_str = (ctx.args[0] if ctx.args else "").lower()
    if mode_str not in mode_map:
        print(f"Usage: {usage}", file=sys.stderr)
        sys.exit(2)
    gdb_write_u32("127.0.0.1", ctx.gdb_port, va + 0x08, mode_map[mode_str])
    ctx.maybe_cont()
    print(f"[+] Set {field_label}={mode_str} ({mode_map[mode_str]}) at {va + 0x08:#x}")


def _cmd_fc_status(ctx: _CtlCtx) -> None:
    fc_va = resolve_feature_ram_va(ctx.manifest, "false_color")
    with ctx.qmp() as qmp:
        (
            magic, ver, mode, frames, last_w, last_h, menu_paused,
            pload, psaves, ticks, dirty, active_disp, menu_hits, clears,
        ) = qmp.read_words(fc_va, 14)
    _dump_json({
        "ram_va": hex(fc_va), "magic": hex(magic), "magic_ok": magic == 0x5A353246, "version": ver,
        "mode": FC_NAMES.get(mode, f"UNKNOWN({mode})"), "mode_id": mode,
        "active_frames": frames, "last_w": last_w, "last_h": last_h,
        "menu_paused": bool(menu_paused), "persist_loaded": bool(pload), "persist_saves": psaves,
        "tick_counter": ticks, "overlay_dirty": bool(dirty),
        "active_disp": None if active_disp == 0xFFFFFFFF else active_disp,
        "menu_hits": menu_hits, "clear_count": clears,
    })


def _cmd_shutter_status(ctx: _CtlCtx) -> None:
    sh_va = resolve_feature_ram_va(ctx.manifest, "shutter_sound")
    with ctx.qmp() as qmp:
        magic, ver, mode, applied, applies, restores, crc32, pload, psaves, backed_up, redirected = qmp.read_words(sh_va, 11)
    _dump_json({
        "ram_va": hex(sh_va), "magic": hex(magic), "magic_ok": magic == 0x5A353253, "version": ver,
        "mode": SHUTTER_NAMES.get(mode, f"UNKNOWN({mode})"), "mode_id": mode,
        "applied_mode": SHUTTER_NAMES.get(applied, f"UNKNOWN({applied})"),
        "apply_count": applies, "restore_count": restores, "active_pcm_crc32": f"{crc32:#010x}",
        "persist_loaded": bool(pload), "persist_saves": psaves,
        "slots_backed_up": bool(backed_up), "slots_redirected_mask": hex(redirected),
    })


def _cmd_lut_status(ctx: _CtlCtx) -> None:
    lut_va = resolve_feature_ram_va(ctx.manifest, "photo_lut")
    layout = _parse_c_struct_layout([LUT_IO_HEADER, PHOTO_LUT_HEADER], "z52_photo_lut_state_t", PHOTO_LUT_V2_DEFAULTS)
    with ctx.qmp() as qmp:
        raw = qmp.read_bytes(lut_va, 1024)
    (
        magic, ver, mode, lv_frames, jpeg_bakes, last_w, last_h, menu_paused,
        pload, psaves, osd_painted, tick_div, y_lo, y_hi, uv_lo, uv_hi, jpeg_skips,
    ) = struct.unpack_from("<17I", raw, 0)
    info: dict[str, Any] = {
        "ram_va": hex(lut_va), "magic": hex(magic), "magic_ok": magic == 0x5A353250, "version": ver,
        "mode": LUT_NAMES.get(mode, f"UNKNOWN({mode})"), "mode_id": mode,
        "lv_frames": lv_frames, "jpeg_bakes": jpeg_bakes, "last_w": last_w, "last_h": last_h,
        "menu_paused": bool(menu_paused), "persist_loaded": bool(pload), "persist_saves": psaves,
        "osd_painted": bool(osd_painted), "tick_div": tick_div,
        "last_graded_y": hex((y_hi << 32) | y_lo), "last_graded_uv": hex((uv_hi << 32) | uv_lo),
        "jpeg_skips": jpeg_skips,
    }
    if ver >= 2:
        bank = _extract_slot_bank_fields(raw, layout, include_persist=False)
        info.update(bank)
        if 1 <= mode <= len(bank["slot_names"]) and bank["slot_names"][mode - 1]:
            info["mode"] = bank["slot_names"][mode - 1]
    _dump_json(info)


def _cmd_lut_set(ctx: _CtlCtx) -> None:
    lut_va = resolve_feature_ram_va(ctx.manifest, "photo_lut")
    layout = _parse_c_struct_layout([LUT_IO_HEADER, PHOTO_LUT_HEADER], "z52_photo_lut_state_t", PHOTO_LUT_V2_DEFAULTS)
    mode_map: dict[str, int] = {"off": 0, "0": 0, "slide": 1, "slide50": 1, "neg": 2, "neg400": 2}
    for i in range(1, 17):
        mode_map[str(i)] = mode_map[f"slot{i}"] = mode_map[f"s{i}"] = i
    if not ctx.args:
        print("Usage: z52_ctl.py lut-set <off|1..16|slot1..slot16|slide|neg|rescan> [...]", file=sys.stderr)
        sys.exit(2)
    for tok in ctx.args:
        t = tok.lower()
        if t == "rescan":
            rescan_off = layout["rescan_req"][0]
            gdb_write_u32("127.0.0.1", ctx.gdb_port, lut_va + rescan_off, 1)
            print(f"[+] Requested photo_lut rescan at {lut_va + rescan_off:#x}")
        elif t in mode_map:
            gdb_write_u32("127.0.0.1", ctx.gdb_port, lut_va + 0x08, mode_map[t])
            print(f"[+] Set photo_lut.mode={t} ({mode_map[t]}) at {lut_va + 0x08:#x}")
        else:
            print(f"Unknown lut-set token: {tok!r}", file=sys.stderr)
            sys.exit(2)
    ctx.maybe_cont()


def _cmd_pcnnp_status(ctx: _CtlCtx) -> None:
    pc_va = resolve_feature_ram_va(ctx.manifest, "pcnnp_af")

    with ctx.qmp() as qmp:
        # State ABI v2 occupies 0x100 bytes, or 64 little-endian words.
        w = qmp.read_words(pc_va, 64)
        pw2 = qmp.read_words(PERSIST_WORD2_VA, 1)[0]

        if w[0] == 0x5A353250 and w[1] >= 3:
            w = qmp.read_words(pc_va, 72)
            if len(w) != 72:
                raise SystemExit("ERROR: incomplete PCNNP ABI v3 state")

        magic_ok = w[0] == 0x5A353250
        version = w[1]
        abi_v2 = magic_ok and version >= 2
        abi_v3 = magic_ok and version >= 3

        # Original ABI offsets remain unchanged.
        a_va = w[18] | (w[19] << 32)  # +0x048
        v_va = w[20] | (w[21] << 32)  # +0x050

        win_lo = 0x0A01800000
        win_hi = 0x0A02800000

        a_valid = (
            magic_ok
            and version >= 1
            and bool(w[6])
            and not bool(w[8])
            and a_va % 4 == 0
            and win_lo <= a_va
            and a_va + 52 <= win_hi
        )
        v_valid = (
            magic_ok
            and version >= 1
            and bool(w[6])
            and not bool(w[8])
            and v_va % 4 == 0
            and win_lo <= v_va
            and v_va + 44 <= win_hi
        )

        a_eff = qmp.read_i16s(a_va, 10) if a_valid else []
        a_ref = qmp.read_i16s(a_va + 0x14, 10) if a_valid else []
        a_th = qmp.read_words(a_va + 0x28, 3) if a_valid else []

        v_eff = qmp.read_i16s(v_va, 8) if v_valid else []
        v_ref = qmp.read_i16s(v_va + 0x10, 8) if v_valid else []
        v_th = qmp.read_words(v_va + 0x20, 3) if v_valid else []

    d2 = decode_persist_word(pw2)

    mode_names = {
        0: "STOCK",
        1: "HIGH_SENS",
        2: "STRICT",
        3: "SD_STOCK" if abi_v2 else "SD_HIGH_SENS_LEGACY",
    }

    error_names = {
        0: "OK",
        1: "BAD_SIZE",
        2: "BAD_MAGIC",
        3: "BAD_VER",
        4: "WORK_OVERFLOW",
        5: "SHAPE_MISMATCH",
        6: "IO_FAIL",
        7: "NO_NPU_POOL",
        8: "BAD_CRC",
        9: "NOT_QUIESCED",
        10: "NO_DMA_CH",
        11: "BAD_PADDING",
        12: "ROLLBACK_FAIL",
        13: "RECORDING",
    }

    # +0x0BC..+0x0E3, words 47..56.
    slot_bytes = list(w[47:57])

    # +0x0F4..+0x0FD, ten packed little-endian uint8_t values.
    slot_err = (
        [
            (w[61 + i // 4] >> (8 * (i % 4))) & 0xFF
            for i in range(10)
        ]
        if abi_v2
        else []
    )

    _dump_json({
        "ram_va": hex(pc_va),
        "magic": hex(w[0]),
        "magic_ok": magic_ok,
        "version": version,
        "state_abi_v2": magic_ok and version == 2,
        "state_abi_v3": abi_v3,
        "state_bytes": 288 if abi_v3 else 256 if abi_v2 else None,
        "mode": mode_names.get(w[2], f"UNKNOWN({w[2]})"),
        "applied_mode": mode_names.get(w[3], f"UNKNOWN({w[3]})"),
        "persist_loaded": bool(w[4]),
        "xm6_elf_loaded": bool(w[5]),
        "xm6_backup_ready": bool(w[6]),
        "xm6_patch_count": w[7],
        "xm6_foreign": bool(w[8]),
        "pcnnp_load_calls": w[9],
        "pcnnp_load_completed": w[69] if abi_v3 else None,
        "load_step_skips": w[70] if abi_v3 else None,
        "sd_rec_skips": w[71] if abi_v3 else None,
        "load_step_before": list(w[64:68]) if abi_v3 else [],
        "load_step_valid": (
            [(w[68] >> (8 * i)) & 0xFF for i in range(4)]
            if abi_v3 else []
        ),
        "sd_scan_done": bool(w[10]),
        "sd_rescan_req": bool(w[11]),
        "sd_last_mount_gen": hex(w[12]),
        "sd_loaded_mask": hex(w[13]),
        "sd_reject_mask": hex(w[14]),
        "last_error": w[15],
        "last_error_name": error_names.get(w[15], f"UNKNOWN({w[15]})"),
        "force_apply": bool(w[16]),
        "sd_restore_pending": bool(w[17]),
        "xm6_animal_eff_va": hex(a_va),
        "xm6_vehicle_eff_va": hex(v_va),
        "live_xm6_animal_eff_th": a_eff,
        "live_xm6_animal_ref_th": a_ref,
        "live_xm6_animal_thresh_hex": [hex(x) for x in a_th],
        "live_xm6_vehicle_eff_th": v_eff,
        "live_xm6_vehicle_ref_th": v_ref,
        "live_xm6_vehicle_thresh_hex": [hex(x) for x in v_th],
        "sd_slot_bytes": slot_bytes,
        "allow_npu_write": bool(w[57]) if abi_v2 else None,
        "sd_verified_mask": hex(w[58]) if abi_v2 else None,
        "sd_corrupt_mask": hex(w[59]) if abi_v2 else None,
        "xm6_busy": bool(w[60]) if abi_v2 else None,
        "sd_slot_err": slot_err,
        "sd_slot_err_names": [
            error_names.get(code, f"UNKNOWN({code})")
            for code in slot_err
        ],
        "xm6_reload_pending": (
            bool((w[63] >> 16) & 0xFF) if abi_v2 else None
        ),
        "sd_busy": bool((w[63] >> 24) & 0xFF) if abi_v2 else None,
        "snor_word2_bits3_4": (
            ((d2["payload_int"] >> 3) & 0x3) if d2["valid"] else 0
        ),
    })


def _pcnnp_write_runtime(
    ctx: _CtlCtx, mode: int | None, allow_write: int | None
) -> None:
    pc_va = resolve_feature_ram_va(ctx.manifest, "pcnnp_af")
    with ctx.qmp() as qmp:
        magic, version = qmp.read_words(pc_va, 2)
        if magic != 0x5A353250 or version not in (2, 3):
            raise SystemExit("ERROR: expected initialized PCNNP ABI v2 or v3")

    writes: list[tuple[int, int]] = []
    if allow_write == 0:
        writes.append((pc_va + 0xE4, 0))
    if mode is not None:
        writes.append((pc_va + 0x08, mode))
    if allow_write == 1:
        writes.append((pc_va + 0xE4, 1))

    for va, value in writes:
        gdb_write_u32("127.0.0.1", ctx.gdb_port, va, value)

    with ctx.qmp() as qmp:
        for va, value in writes:
            if qmp.read_words(va, 1)[0] != value:
                raise SystemExit(f"ERROR: PCNNP write verification failed at {va:#x}")
        actual_mode = qmp.read_words(pc_va + 0x08, 1)[0]
        actual_latch = qmp.read_words(pc_va + 0xE4, 1)[0]

    ctx.maybe_cont()
    _dump_json({
        "ram_va": hex(pc_va),
        "version": version,
        "mode": actual_mode,
        "allow_npu_write": actual_latch,
        "safety_latch": (
            "Live NPU DRAM writes allowed. NPU quiescence required."
            if actual_latch else "Verify-only (default safety latch)"
        ),
        "persistent": False,
    })


def _cmd_pcnnp_allow_write(ctx: _CtlCtx) -> None:
    if len(ctx.args) != 1 or ctx.args[0] not in ("0", "1"):
        raise SystemExit("Usage: z52_ctl.py pcnnp-allow-write <0|1>")
    _pcnnp_write_runtime(ctx, None, int(ctx.args[0]))


def _cmd_pcnnp_set(ctx: _CtlCtx) -> None:
    modes = {"stock": 0, "high": 1, "strict": 2, "sd": 3}
    usage = (
        "Usage: z52_ctl.py pcnnp-set <stock|high|strict|sd> "
        "[allow_write=0|1]"
    )
    if len(ctx.args) not in (1, 2) or ctx.args[0].lower() not in modes:
        raise SystemExit(usage)

    allow_write = None
    if len(ctx.args) == 2:
        if ctx.args[1] not in ("allow_write=0", "allow_write=1"):
            raise SystemExit(usage)
        allow_write = int(ctx.args[1][-1])

    _pcnnp_write_runtime(ctx, modes[ctx.args[0].lower()], allow_write)


def _cmd_nraw_status(ctx: _CtlCtx) -> None:
    nr_va = resolve_feature_ram_va(ctx.manifest, "nraw_opengate")
    with ctx.qmp() as qmp:
        words = qmp.read_words(nr_va, 20)
        pending, persist_failures = qmp.read_words(nr_va + 0x2F0, 2)
        checked, requests_restore, result, shadows = qmp.read_words(nr_va + 0x300, 4)
        mark, requests, applies_lv, fallbacks = qmp.read_bytes(nr_va + 0x2FC, 4)
        plan_fixes, foreign = qmp.read_words(nr_va + 0x168, 2)
        window_fixes = qmp.read_u16s(nr_va + 0x14A, 1)[0]
        window_og = qmp.read_bytes(nr_va + 0x109, 1)[0]
        proxy_fixes = qmp.read_u16s(nr_va + 0x10A, 1)[0]
        budget_caps, hdr_fixes = qmp.read_words(nr_va + 0x150, 2)
        tenc0_idx7 = qmp.read_words(FW_DATA.TENC_FACTOR_TBL0_VA + 7 * 4, 1)[0]
        tenc1_idx7 = qmp.read_words(FW_DATA.TENC_FACTOR_TBL1_VA + 7 * 4, 1)[0]
        fx4k_hw = qmp.read_u16s(FW_DATA.NRAW_FX_DIMS_VA + 4, 2)
    (
        magic, ver, qmode, fmode, applied_tenc, applied_fmt,
        active_w, active_h, est_mbps, est_mb_s, v60_safe, force_apply,
        bk_ready, applies, restores, pload, hook_hits,
    ) = words[:17]
    _dump_json({
        "ram_va": hex(nr_va), "magic": hex(magic), "magic_ok": magic == 0x5A35324E, "version": ver,
        "quality_mode": NRAW_QUAL_NAMES.get(qmode, f"UNKNOWN({qmode})"),
        "format_mode": NRAW_FMT_NAMES.get(fmode, f"UNKNOWN({fmode})"),
        "applied_tenc_factor": applied_tenc,
        "applied_format": NRAW_FMT_NAMES.get(applied_fmt, f"UNKNOWN({applied_fmt})"),
        "active_w": active_w, "active_h": active_h, "est_mbps": est_mbps, "est_mb_per_s": est_mb_s,
        "v60_safe": bool(v60_safe), "force_apply": bool(force_apply), "backup_ready": bool(bk_ready),
        "apply_count": applies, "restore_count": restores, "persist_loaded": bool(pload),
        "hook_hits": hook_hits, "nctg_swapped": bool(words[19]),
        "pending_format": NRAW_FMT_NAMES.get(pending - 1), "persist_failures": persist_failures,
        "replan_pending": NRAW_FMT_NAMES.get(mark - 1), "replan_requests": requests,
        "lv_applies": applies_lv, "plan_fallbacks": fallbacks, "plan_type_fixes": plan_fixes,
        "foreign_table": bool(foreign), "window_fixes": window_fixes, "window_og": bool(window_og),
        "proxy_fixes": proxy_fixes, "restore_checked": checked, "restore_requests": requests_restore,
        "restore_result": result, "shadow_saves": shadows, "budget_caps": budget_caps,
        "hdr_fixes": hdr_fixes, "live_tenc0_idx7": tenc0_idx7, "live_tenc1_idx7": tenc1_idx7,
        "live_fx4k_dims": [fx4k_hw[1], fx4k_hw[0]],
    })


def _cmd_nraw_set(ctx: _CtlCtx) -> None:
    nr_va = resolve_feature_ram_va(ctx.manifest, "nraw_opengate")
    qual_map = {"normal": 0, "basic": 1, "low": 2, "fine": 3}
    fmt_map = {"4k16x9": 0, "4k3x2": 1, "4kog": 1, "6k16x9": 2, "6k3x2": 3, "6kog": 3}
    if not ctx.args:
        print("Usage: z52_ctl.py nraw-set <normal|basic|low|fine> [4k16x9|4k3x2|6k16x9|6k3x2] [force=0|1]", file=sys.stderr)
        sys.exit(2)
    for tok in ctx.args:
        t = tok.lower()
        if t in qual_map:
            gdb_write_u32("127.0.0.1", ctx.gdb_port, nr_va + 0x08, qual_map[t])
            print(f"[+] Set nraw_opengate.quality_mode={t} ({qual_map[t]}) at {nr_va + 0x08:#x}")
        elif t in fmt_map:
            gdb_write_u32("127.0.0.1", ctx.gdb_port, nr_va + 0x0C, fmt_map[t])
            print(f"[+] Set nraw_opengate.format_mode={t} ({fmt_map[t]}) at {nr_va + 0x0C:#x}")
        elif t in ("force=0", "force=1"):
            v = int(t.split("=")[1])
            gdb_write_u32("127.0.0.1", ctx.gdb_port, nr_va + 0x2C, v)
            print(f"[+] Set nraw_opengate.force_apply={v} at {nr_va + 0x2C:#x}")
        else:
            print(f"Unknown nraw-set token: {tok!r}", file=sys.stderr)
            sys.exit(2)
    ctx.maybe_cont()


def _cmd_log_lut_status(ctx: _CtlCtx) -> None:
    ll_va = resolve_feature_ram_va(ctx.manifest, "log_lut")
    layout = _parse_c_struct_layout([LUT_IO_HEADER, LOG_LUT_HEADER], "z52_log_lut_state_t", LOG_LUT_V2_DEFAULTS)
    with ctx.qmp() as qmp:
        raw = qmp.read_bytes(ll_va, 1024)
    (
        magic, ver, mode, lv_frames, sd_loaded, last_w, last_h,
        menu_paused, force_prev, osd_painted, tick_div, sd_probe_done, sd_lo, sd_hi,
    ) = struct.unpack_from("<14I", raw, 0)
    info: dict[str, Any] = {
        "ram_va": hex(ll_va), "magic": hex(magic), "magic_ok": magic == 0x5A353256, "version": ver,
        "mode": LOG_LUT_NAMES.get(mode, f"UNKNOWN({mode})"), "mode_id": mode,
        "lv_frames": lv_frames, "sd_slot_loaded": bool(sd_loaded), "last_w": last_w, "last_h": last_h,
        "menu_paused": bool(menu_paused), "force_preview": bool(force_prev),
        "osd_painted": bool(osd_painted), "tick_div": tick_div, "sd_probe_done": bool(sd_probe_done),
        "sd_lut_va": hex((sd_hi << 32) | sd_lo),
    }
    if ver >= 2:
        bank = _extract_slot_bank_fields(raw, layout, include_persist=True)
        info.update(bank)
        if 1 <= mode <= len(bank["slot_names"]) and bank["slot_names"][mode - 1]:
            info["mode"] = bank["slot_names"][mode - 1]
    _dump_json(info)


def _cmd_log_lut_set(ctx: _CtlCtx) -> None:
    ll_va = resolve_feature_ram_va(ctx.manifest, "log_lut")
    layout = _parse_c_struct_layout([LUT_IO_HEADER, LOG_LUT_HEADER], "z52_log_lut_state_t", LOG_LUT_V2_DEFAULTS)
    mode_map = {"off": 0, "0": 0, "rec709": 1, "1": 1, "slot1": 1, "s1": 1, "film": 2, "hicon": 3, "custom": 4}
    for i in range(2, 17):
        mode_map[str(i)] = mode_map[f"slot{i}"] = mode_map[f"s{i}"] = i
    if not ctx.args:
        print("Usage: z52_ctl.py log-lut-set <off|rec709|1..16|slot1..slot16|force=0|1|rescan> [...]", file=sys.stderr)
        sys.exit(2)
    for tok in ctx.args:
        t = tok.lower()
        if t == "rescan":
            rescan_off = layout["rescan_req"][0]
            gdb_write_u32("127.0.0.1", ctx.gdb_port, ll_va + rescan_off, 1)
            print(f"[+] Requested log_lut rescan at {ll_va + rescan_off:#x}")
        elif t in mode_map:
            gdb_write_u32("127.0.0.1", ctx.gdb_port, ll_va + 0x08, mode_map[t])
            print(f"[+] Set log_lut.mode={t} ({mode_map[t]}) at {ll_va + 0x08:#x}")
        elif t in ("force=0", "force=1"):
            v = int(t.split("=")[1])
            gdb_write_u32("127.0.0.1", ctx.gdb_port, ll_va + 0x20, v)
            print(f"[+] Set log_lut.force_preview={v} at {ll_va + 0x20:#x}")
        else:
            print(f"Unknown log-lut-set token: {tok!r}", file=sys.stderr)
            sys.exit(2)
    ctx.maybe_cont()


def _cmd_loader_status(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        words = qmp.read_words(LOADER_STATE_VA, 16)
        api_words = qmp.read_words(LOADER_STATE_VA + LOADER_API_OFFSET, 16)
        tail_words = qmp.read_words(LOADER_STATE_VA + LOADER_TAIL_OFFSET, 12)
    (
        magic, abi_ver, loaded, source, patch_crc32, patch_size,
        feature_mask, tick_cnt, hook_cnt, profile_word, load_errs,
        last_status, probe_ticks, done, loader_id_word, active_slots_word,
    ) = words
    if magic == 0x5A353244 and abi_ver != LOADER_ABI_VERSION:
        print(
            f"ERROR: Unsupported live loader ABI v{abi_ver} "
            f"(only Loader v{LOADER_ABI_VERSION} is supported; reflash eg2270_loader.bi).",
            file=sys.stderr,
        )
        sys.exit(2)
    info: dict[str, Any] = {
        "ram_va": hex(LOADER_STATE_VA), "magic": hex(magic), "magic_ok": magic == 0x5A353244,
        "abi_version": abi_ver, "profile": LOADER_PROFILE_NAMES.get(profile_word, f"UNKNOWN({profile_word})"),
        "loaded": bool(loaded), "source": LOADER_SRC_NAMES.get(source, f"UNKNOWN({source})"),
        "patch_crc32": f"{patch_crc32:#010x}", "patch_size": patch_size,
        "feature_mask": hex(feature_mask), "tick_count": tick_cnt, "hook_count": hook_cnt,
        "load_errors": load_errs, "last_status": LOADER_ST_NAMES.get(last_status, f"UNKNOWN({last_status:#x})"),
        "probe_ticks": probe_ticks, "done": bool(done),
    }
    if magic == 0x5A353244:
        info["loader_id"] = f"{loader_id_word:#010x}"
        info["active_slots"] = active_slots_word
        (
            api_abi, api_sz, api_lid, api_slots, api_caps, api_prof,
            api_pgen, api_pdrv_word, vm0_lo, vm0_hi, vm1_lo, vm1_hi,
            bom0_lo, bom0_hi, bom1_lo, bom1_hi,
        ) = api_words
        vm128 = (vm1_hi << 96) | (vm1_lo << 64) | (vm0_hi << 32) | vm0_lo
        bom128 = (bom1_hi << 96) | (bom1_lo << 64) | (bom0_hi << 32) | bom0_lo
        pdrv_byte = api_pdrv_word & 0xFF
        info.update({
            "api_abi_version": api_abi, "api_size": api_sz, "api_loader_id": f"{api_lid:#010x}",
            "api_hook_slot_count": api_slots, "api_capabilities": f"{api_caps:#010x}",
            "api_profile": LOADER_PROFILE_NAMES.get(api_prof, f"UNKNOWN({api_prof})"),
            "patch_drive": chr(pdrv_byte) if 32 <= pdrv_byte <= 126 else "",
            "patch_mount_gen": api_pgen, "slot_valid_mask": f"{vm128:#034x}",
            "before_only_mask": f"{bom128:#034x}",
        })
        (
            no_file_retries, read_err_retries, load_in_progress, mounted_mask,
            mg0, mg1, lpg0, lpg1, _t_pgen, _t_pdrv, qsd_pgen, _res_tail,
        ) = tail_words
        info.update({
            "mounted_mask": mounted_mask, "mount_gen": [mg0, mg1], "last_probe_gen": [lpg0, lpg1],
            "qsd_probe_gen": qsd_pgen, "no_file_retries": no_file_retries,
            "read_err_retries": read_err_retries, "load_in_progress": bool(load_in_progress),
        })
    try:
        meta = _read_loader_manifest_meta(ctx.manifest)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
    if meta is not None:
        mdoc, m_abi, m_lid = meta
        mismatches: list[str] = []
        if m_abi != abi_ver:
            mismatches.append(f"abi_version live=v{abi_ver} != manifest=v{m_abi}")
        if m_lid != loader_id_word:
            mismatches.append(f"loader_id live={loader_id_word:#010x} != manifest={m_lid:#010x}")
        if "slot_count" in mdoc and int(mdoc["slot_count"]) != active_slots_word:
            mismatches.append(f"slot_count live={active_slots_word} != manifest={mdoc['slot_count']}")
        if "profile" in mdoc and mdoc["profile"] != info["profile"]:
            mismatches.append(f"profile live={info['profile']!r} != manifest={mdoc['profile']!r}")
        info["manifest_schema_version"] = mdoc["schema_version"]
        info["manifest_match"] = len(mismatches) == 0
        if mismatches:
            info["manifest_mismatch_reasons"] = mismatches
    _dump_json(info)


def _cmd_loader_inject(ctx: _CtlCtx) -> None:
    if not ctx.args:
        print("Usage: z52_ctl.py loader-inject <path-to-WL.PATCH>", file=sys.stderr)
        sys.exit(2)
    patch_path = Path(ctx.args[0])
    raw = patch_path.read_bytes()
    hdr_summary = ""
    if len(raw) >= 64:
        p_magic, p_abi, p_lid, _f, _lva, _eva, _dva, p_csz, p_dsz, p_bsz, p_crc, _fm, _tag = struct.unpack_from(
            "<4sIIIIIQIIIII12s", raw, 0
        )
        if p_magic == b"WL52":
            hdr_summary = f" [WL52 abi=v{p_abi} loader_id={p_lid:#010x} code={p_csz}B data={p_dsz}B crc={p_crc:#010x}]"
            try:
                meta = _read_loader_manifest_meta(ctx.manifest)
            except ValueError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                sys.exit(2)
            if meta is not None:
                _mdoc, m_abi, m_lid = meta
                if p_abi != LOADER_ABI_VERSION or p_lid == 0 or m_abi != p_abi or p_lid != m_lid or p_dsz != 0 or p_bsz != 0:
                    print(
                        f"ERROR: WL.PATCH header (abi=v{p_abi}, loader_id={p_lid:#010x}, data={p_dsz}B, bss={p_bsz}B) "
                        f"is incompatible with manifest {ctx.manifest} (abi=v{m_abi}, loader_id={m_lid:#010x}). "
                        "Omit --manifest to force-inject for negative testing.",
                        file=sys.stderr,
                    )
                    sys.exit(2)
    dst_va = (QEMU_STAGING_VA + 64) if len(raw) <= 0xFFC0 else QEMU_EXT_PAYLOAD_VA
    inject_mailbox(b"Z52\\WL.PATCH", raw, gdb_port=ctx.gdb_port)
    ctx.maybe_cont()
    print(
        f"[+] Injected {patch_path} ({len(raw)} B){hdr_summary} into QEMU SD mailbox {QEMU_STAGING_VA:#x} "
        f"(payload @ {dst_va:#x}) via GDB :{ctx.gdb_port}"
    )


def _cmd_vfs_status(ctx: _CtlCtx) -> None:
    with ctx.qmp() as qmp:
        raw = qmp.read_bytes(QEMU_VFS_VA, QEMU_VFS_DIR_SIZE)
    magic, count, gen = struct.unpack_from("<III", raw, 0)
    valid_count = min(count, QEMU_VFS_MAX_FILES) if magic == QEMU_VFS_MAGIC else 0
    entries: list[dict[str, Any]] = []
    for i in range(valid_count):
        p_va, p_sz, flg, rel_raw = struct.unpack_from("<QII48s", raw, QEMU_VFS_HDR_SIZE + i * QEMU_VFS_ENTRY_SIZE)
        entries.append({
            "index": i, "rel_path": _decode_cstr(rel_raw),
            "payload_va": hex(p_va), "payload_size": p_sz, "flags": hex(flg),
        })
    _dump_json({
        "vfs_va": hex(QEMU_VFS_VA), "magic": hex(magic), "magic_ok": magic == QEMU_VFS_MAGIC,
        "count": count, "generation": gen, "entries": entries,
    })


def _cmd_vfs_stage(ctx: _CtlCtx) -> None:
    vp = argparse.ArgumentParser(prog="z52_ctl.py vfs-stage", add_help=True)
    vp.add_argument("--dir", dest="sd_dir", type=Path, default=None, help="Stage Z52/LIB/* and IMPORT/{PHOTO,VIDEO,SOUND} from SD root directory")
    vp.add_argument("--generation", type=int, default=None, help="Explicit QSD2 generation counter")
    vp.add_argument("--clear", action="store_true", help="Stage an empty QSD2 directory")
    vp.add_argument("pairs", nargs="*", help="Explicit <rel_path>=<local_file> pairs")
    vns = vp.parse_args(ctx.args)

    staged_map: dict[str, tuple[str, Path]] = {}
    if vns.sd_dir is not None:
        for rel, fpath in collect_vfs_dir_files(vns.sd_dir):
            staged_map[rel.upper()] = (rel, fpath)
    for pair in vns.pairs:
        if "=" not in pair:
            vp.error(f"Expected <rel_path>=<local_file>, got {pair!r}")
        rel_raw, local_raw = pair.split("=", 1)
        norm = normalize_vfs_rel_path(rel_raw)
        local_path = Path(local_raw)
        if not local_path.is_file():
            vp.error(f"Local file not found: {local_path}")
        staged_map[norm.upper()] = (norm, local_path)

    if not staged_map and not vns.clear:
        vp.error("Provide --dir <sd_root>, one or more <rel_path>=<local_file> pairs, or --clear")

    summary = vfs_stage_files(
        [(rel, fp) for rel, fp in staged_map.values()],
        port=ctx.gdb_port,
        generation=vns.generation,
    )
    ctx.maybe_cont()
    _dump_json(summary)


_HANDLERS: dict[str, Callable[[_CtlCtx], None]] = {
    "status": _cmd_status,
    "arm": lambda c: _cmd_arm_disarm("arm", c),
    "disarm": lambda c: _cmd_arm_disarm("disarm", c),
    "persist-status": _cmd_persist_status,
    "lv-status": _cmd_lv_status,
    "menu-status": _cmd_menu_status,
    "log-status": _cmd_log_status,
    "log-mode": lambda c: _cmd_simple_mode_set(
        c, feature="log", field_label="requested_mode",
        usage="z52_ctl.py log-mode <nlog|slog3|log3g10>",
        mode_map={"nlog": 0, "slog3": 1, "log3g10": 2, "0": 0, "1": 1, "2": 2},
    ),
    "log-tables": _cmd_log_tables,
    "fc-status": _cmd_fc_status,
    "fc-set": lambda c: _cmd_simple_mode_set(
        c, feature="false_color", field_label="false_color.mode",
        usage="z52_ctl.py fc-set <off|arri|smallhd>",
        mode_map={"off": 0, "arri": 1, "smallhd": 2, "0": 0, "1": 1, "2": 2},
    ),
    "shutter-status": _cmd_shutter_status,
    "shutter-set": lambda c: _cmd_simple_mode_set(
        c, feature="shutter_sound", field_label="shutter_sound.mode",
        usage="z52_ctl.py shutter-set <stock|leica|dslr|film>",
        mode_map={"stock": 0, "leica": 1, "dslr": 2, "film": 3, "0": 0, "1": 1, "2": 2, "3": 3},
    ),
    "lut-status": _cmd_lut_status,
    "lut-set": _cmd_lut_set,
    "nraw-status": _cmd_nraw_status,
    "nraw-set": _cmd_nraw_set,
    "pcnnp-status": _cmd_pcnnp_status,
    "pcnnp-allow-write": _cmd_pcnnp_allow_write,
    "pcnnp-set": _cmd_pcnnp_set,
    "log-lut-status": _cmd_log_lut_status,
    "log-lut-set": _cmd_log_lut_set,
    "loader-status": _cmd_loader_status,
    "loader-inject": _cmd_loader_inject,
    "vfs-status": _cmd_vfs_status,
    "vfs-stage": _cmd_vfs_stage,
}


def _extract_trailing_global_flags(
    args: list[str], manifest: Path | None, no_cont: bool
) -> tuple[list[str], Path | None, bool]:
    """Honor --manifest / --no-cont even when placed after the subcommand."""
    cleaned: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--no-cont":
            no_cont = True
            i += 1
        elif tok == "--manifest":
            if i + 1 >= len(args):
                raise SystemExit("ERROR: --manifest requires a path argument")
            manifest = Path(args[i + 1])
            i += 2
        elif tok.startswith("--manifest="):
            manifest = Path(tok.split("=", 1)[1])
            i += 1
        else:
            cleaned.append(tok)
            i += 1
    return cleaned, manifest, no_cont


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Inspect/control FXCore custom firmware in QEMU.")
    ap.add_argument("--manifest", type=Path, default=None, help="Path to build manifest.json")
    ap.add_argument("--no-cont", action="store_true", help="Do not send QMP `cont` after GDB writes")
    ap.add_argument("action", nargs="?", default="status")
    ap.add_argument("args", nargs=argparse.REMAINDER)
    ns = ap.parse_args(argv)

    handler = _HANDLERS.get(ns.action)
    if handler is None:
        ap.print_help()
        sys.exit(2)

    sub_args, manifest, no_cont = _extract_trailing_global_flags(list(ns.args), ns.manifest, ns.no_cont)
    ctx = _CtlCtx(
        sock=Path(os.environ.get("Z52_QMP_SOCK", str(SOCK_DEFAULT))),
        gdb_port=int(os.environ.get("Z52_GDB_PORT", "1234")),
        manifest=manifest,
        args=sub_args,
        no_cont=no_cont,
    )
    handler(ctx)


if __name__ == "__main__":
    main()

"""Shared host test helpers: C compile/run harness, AArch64 Pure-RO checks, loader cache, and Z5CF codec."""
from __future__ import annotations

import binascii
import fcntl
import os
import struct
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FW_DIR = ROOT / "firmware" / "z52_c120"

# Canonical frozen release Loader v3 baseline (single source of truth for tests)
RELEASE_LOADER_ID = 0xA0EC6E4A

# ---------------------------------------------------------------------------
# 1. Target generated headers & mock RAM slots
# ---------------------------------------------------------------------------


def prepare_target_gen_dir(gen_dir: Path, *, target: object | None = None) -> Path:
    """Ensure gen_dir exists and contains target-generated SSOT headers."""
    from z52patch.builder import emit_target_headers
    from z52patch.target import Z52_C120_PROFILE

    gen_dir.mkdir(parents=True, exist_ok=True)
    emit_target_headers(target or Z52_C120_PROFILE, gen_dir)  # type: ignore[arg-type]
    return gen_dir


def write_mock_ram_slots(gen_dir: Path, defs: Mapping[str, tuple[int, int]] | str) -> Path:
    """Write a minimal z52_ram_slots.h into gen_dir for isolated host/AArch64 C tests."""
    gen_dir.mkdir(parents=True, exist_ok=True)
    out = gen_dir / "z52_ram_slots.h"
    if isinstance(defs, str):
        out.write_text(defs, encoding="utf-8")
        return out
    lines = ["#ifndef Z52_RAM_SLOTS_H", "#define Z52_RAM_SLOTS_H"]
    for name, (va, size) in defs.items():
        key = name.upper()
        lines.append(f"#define Z52_RAM_{key}_VA   {va:#x}ULL")
        lines.append(f"#define Z52_RAM_{key}_SIZE {size:#x}u")
    lines.append("#endif")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# 2. Host C compile-and-run helper
# ---------------------------------------------------------------------------


def compile_and_run_host_c(
    tc: object | None,
    sources: str | Path | Sequence[Path | str],
    *,
    include_dirs: Sequence[Path] = (),
    extra_flags: Sequence[str] = ("-Wall", "-Wextra", "-Werror"),
    link_flags: Sequence[str] = (),
    work_dir: Path | None = None,
    ram_slots: Mapping[str, tuple[int, int]] | str | None = None,
    extra_files: Mapping[str, str] | None = None,
    run_args: Sequence[str] = (),
    include_runtime: bool = True,
    include_fw: bool = True,
    compiler: str = "clang",
    exe_name: str = "host_test",
) -> subprocess.CompletedProcess[str]:
    """Compile C test source(s) on the host and run the resulting executable."""
    from z52patch.builder import RUNTIME_INCLUDE_DIRS

    def _run_in(td_p: Path) -> subprocess.CompletedProcess[str]:
        gen_dir = prepare_target_gen_dir(td_p / "_gen")
        if ram_slots is not None:
            write_mock_ram_slots(gen_dir, ram_slots)
        if extra_files:
            for rel, content in extra_files.items():
                p = td_p / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")

        src_paths: list[str] = []
        if isinstance(sources, str):
            harness = td_p / f"{exe_name}.c"
            harness.write_text(sources, encoding="utf-8")
            src_paths.append(str(harness))
        elif isinstance(sources, Path):
            src_paths.append(str(sources))
        else:
            for item in sources:
                src_paths.append(str(item))

        inc_list: list[Path] = list(include_dirs)
        inc_list.append(gen_dir)
        if include_fw:
            inc_list.append(DEFAULT_FW_DIR)
        if include_runtime:
            inc_list.extend(RUNTIME_INCLUDE_DIRS)

        exe = td_p / exe_name
        cmd = [
            compiler,
            "-O2",
            *extra_flags,
            *(f"-I{d}" for d in inc_list),
            *src_paths,
            *link_flags,
            "-o",
            str(exe),
        ]
        comp = subprocess.run(cmd, capture_output=True, text=True)
        if comp.returncode != 0:
            msg = f"Host C compile failed ({exe_name}):\nSTDOUT:\n{comp.stdout}\nSTDERR:\n{comp.stderr}"
            if tc is not None:
                tc.fail(msg)  # type: ignore[attr-defined]
            raise AssertionError(msg)

        run = subprocess.run([str(exe), *run_args], capture_output=True, text=True)
        if run.returncode != 0:
            msg = f"Host C test failed ({exe_name}, rc={run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
            if tc is not None:
                tc.fail(msg)  # type: ignore[attr-defined]
            raise AssertionError(msg)
        return run

    if work_dir is not None:
        return _run_in(work_dir)
    with tempfile.TemporaryDirectory() as td:
        return _run_in(Path(td))


# ---------------------------------------------------------------------------
# 3. Shared AArch64 Pure-RO & zero-libc/libm ELF verification helpers
# ---------------------------------------------------------------------------

FORBIDDEN_LIBC_LIBM: frozenset[str] = frozenset({
    "memcpy", "memset", "memmove", "memcmp",
    "strlen", "strcmp", "strncmp", "strcpy", "strncpy", "strcat", "strlcpy", "strlcat",
    "printf", "sprintf", "snprintf", "vsnprintf",
    "malloc", "calloc", "realloc", "free", "abort", "exit",
    "sin", "cos", "tan", "sinf", "cosf", "tanf", "pow", "powf",
    "exp", "expf", "log", "logf", "sqrt", "sqrtf", "floor", "floorf", "ceil", "ceilf",
})


def assert_pure_ro_elf(
    tc: object,
    obj_bytes: bytes,
    label: str,
    *,
    check_libc: bool = True,
    require_text: bool = False,
) -> list[str]:
    """Assert an AArch64 .o ELF has zero writable/NOBITS/.data/.bss/.data.rel.ro sections and zero libc/libm."""
    from z52patch.linker import _parse_elf, _sec_name

    sections, strtab, syms = _parse_elf(obj_bytes)
    text_bytes = 0
    for sec in sections:
        sh_type, sh_flags, sh_size = sec[1], sec[2], sec[5]
        sec_name = _sec_name(strtab, sec)
        if not (sh_flags & 0x2) or sh_size == 0:
            continue
        is_writable = bool(sh_flags & 0x1)
        is_nobits = sh_type == 8
        is_mut = sec_name.startswith((".data", ".bss", ".data.rel.ro")) or "rel.ro" in sec_name
        if is_writable or is_nobits or is_mut or sh_type != 1:
            tc.fail(  # type: ignore[attr-defined]
                f"Pure-RO violation in {label}: section {sec_name!r} "
                f"(type={sh_type}, flags={sh_flags:#x}, size={sh_size})"
            )
        if (sh_flags & 0x4) and sh_type == 1:
            text_bytes += sh_size

    if require_text:
        tc.assertGreater(text_bytes, 0, f"{label} has empty .text")  # type: ignore[attr-defined]

    undef = [sym["name"] for sym in syms if sym["section"] == 0 and sym["name"]]
    if check_libc:
        for name in undef:
            tc.assertNotIn(  # type: ignore[attr-defined]
                name,
                FORBIDDEN_LIBC_LIBM,
                f"Forbidden libc/libm undefined symbol {name!r} in {label}",
            )
    return undef


def assert_aarch64_pure_ro(
    tc: object,
    sources: Sequence[Path],
    *,
    include_dirs: Sequence[Path],
    extra_flags: Sequence[str] = (),
    ram_slots: Mapping[str, tuple[int, int]] | str | None = None,
    check_libc: bool = True,
    require_text: bool = False,
) -> dict[str, list[str]]:
    """Compile each C source to AArch64 .o and assert Pure-RO + zero libc/libm."""
    undef_by_src: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        gen_dir = prepare_target_gen_dir(td_p / "_gen")
        if ram_slots is not None:
            write_mock_ram_slots(gen_dir, ram_slots)
        all_inc = [*include_dirs, gen_dir]
        for src in sources:
            obj = td_p / f"{src.stem}.o"
            cmd = [
                "clang", "--target=aarch64-none-elf", "-O2",
                "-ffreestanding", "-fno-pic",
                "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
                "-Wall", "-Wextra", "-Werror",
                *extra_flags,
                *(f"-I{d}" for d in all_inc),
                "-c", str(src), "-o", str(obj),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            tc.assertEqual(  # type: ignore[attr-defined]
                res.returncode, 0, f"AArch64 compile failed for {src.name}:\n{res.stderr}"
            )
            undef_by_src[src.name] = assert_pure_ro_elf(
                tc, obj.read_bytes(), src.name, check_libc=check_libc, require_text=require_text
            )
    return undef_by_src


# ---------------------------------------------------------------------------
# 4. Cached Loader build directory (shared across parallel selftest workers)
# ---------------------------------------------------------------------------


def get_cached_loader_dir(profile: str, fallback_dir: Path) -> Path:
    """Return a built `--build-loader --dry-run` directory, reusing Z52_TEST_LOADER_CACHE when set."""
    cache_env = os.environ.get("Z52_TEST_LOADER_CACHE")
    target_dir = (Path(cache_env) / f"loader_{profile}") if cache_env else fallback_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    lock_path = target_dir / ".build.lock"
    manifest_path = target_dir / "loader_manifest.json"
    with lock_path.open("w", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        if not manifest_path.is_file():
            res = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "patch.py"),
                    "--build-loader", "--profile", profile, "--dry-run",
                    "--out-dir", str(target_dir),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise AssertionError(f"Cached loader build ({profile}) failed:\n{res.stderr}\n{res.stdout}")
    return target_dir


# ---------------------------------------------------------------------------
# 5. Minimal Z5CF on-card dual-copy CFG codec (Python <-> C cross-check)
# ---------------------------------------------------------------------------

CARD_CFG_MAGIC = b"Z5CF"
CARD_CFG_FORMAT_VERSION = 1
CARD_CFG_HEADER_STRUCT = struct.Struct("<4sHHIII")  # 20 bytes
CARD_CFG_TLV_STRUCT = struct.Struct("<HBB")         # 4 bytes: key_id, val_type, val_len

CFG_TYPE_U8 = 1
CFG_TYPE_U16 = 2
CFG_TYPE_U32 = 3
CFG_TYPE_BYTES = 4
_CFG_FIXED_SIZES = {CFG_TYPE_U8: 1, CFG_TYPE_U16: 2, CFG_TYPE_U32: 4}


def encode_card_cfg(
    entries: Mapping[int, tuple[int, bytes]],
    *,
    seq: int,
    format_version: int = CARD_CFG_FORMAT_VERSION,
    flags: int = 0,
) -> bytes:
    """Encode a canonical Z52/CFG{0,1}.BIN dual-copy record with CRC32."""
    parts: list[bytes] = []
    for key_id in sorted(entries.keys()):
        if not (0 <= key_id <= 0xFFFF):
            raise ValueError(f"key_id out of u16 range: {key_id}")
        val_type, val_bytes = entries[key_id]
        if val_type not in (CFG_TYPE_U8, CFG_TYPE_U16, CFG_TYPE_U32, CFG_TYPE_BYTES):
            raise ValueError(f"Unsupported TLV value type: {val_type}")
        if val_type in _CFG_FIXED_SIZES and len(val_bytes) != _CFG_FIXED_SIZES[val_type]:
            raise ValueError(f"Type {val_type} expects {_CFG_FIXED_SIZES[val_type]} B, got {len(val_bytes)}")
        if len(val_bytes) > 0xFF:
            raise ValueError(f"TLV value exceeds 255 B: {len(val_bytes)}")
        parts.append(CARD_CFG_TLV_STRUCT.pack(key_id, val_type, len(val_bytes)))
        parts.append(val_bytes)

    payload = b"".join(parts)
    seq_u32 = seq & 0xFFFFFFFF
    body = struct.pack("<HHII", format_version, flags, seq_u32, len(payload)) + payload
    crc32 = binascii.crc32(body) & 0xFFFFFFFF
    header = CARD_CFG_HEADER_STRUCT.pack(CARD_CFG_MAGIC, format_version, flags, seq_u32, len(payload), crc32)
    return header + payload


def decode_card_cfg(
    raw: bytes,
    *,
    expected_version: int = CARD_CFG_FORMAT_VERSION,
) -> tuple[str, dict[str, object] | None]:
    """Decode and validate a Z52/CFG{0,1}.BIN copy."""
    if len(raw) < CARD_CFG_HEADER_STRUCT.size:
        return ("CORRUPT", None)
    magic, ver, flags, seq, payload_len, stored_crc = CARD_CFG_HEADER_STRUCT.unpack_from(raw, 0)
    if magic != CARD_CFG_MAGIC or len(raw) != CARD_CFG_HEADER_STRUCT.size + payload_len:
        return ("CORRUPT", None)
    payload = raw[CARD_CFG_HEADER_STRUCT.size:]
    body = struct.pack("<HHII", ver, flags, seq, payload_len) + payload
    if (binascii.crc32(body) & 0xFFFFFFFF) != stored_crc or ver == 0:
        return ("CORRUPT", None)
    if ver != expected_version:
        return ("UNSUPPORTED_VERSION", None)

    entries: dict[int, tuple[int, bytes]] = {}
    pos = 0
    prev_key = -1
    while pos < payload_len:
        if pos + CARD_CFG_TLV_STRUCT.size > payload_len:
            return ("CORRUPT", None)
        key_id, val_type, val_len = CARD_CFG_TLV_STRUCT.unpack_from(payload, pos)
        pos += CARD_CFG_TLV_STRUCT.size
        if pos + val_len > payload_len or key_id <= prev_key:
            return ("CORRUPT", None)
        if val_type not in (CFG_TYPE_U8, CFG_TYPE_U16, CFG_TYPE_U32, CFG_TYPE_BYTES):
            return ("CORRUPT", None)
        if val_type in _CFG_FIXED_SIZES and val_len != _CFG_FIXED_SIZES[val_type]:
            return ("CORRUPT", None)
        entries[key_id] = (val_type, payload[pos:pos + val_len])
        pos += val_len
        prev_key = key_id
    return ("VALID", {"format_version": ver, "flags": flags, "seq": seq, "entries": entries})

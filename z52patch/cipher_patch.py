"""Keyless ciphertext differential patch format (z52.ciphertext-patch/v1).

Allows end users to reconstruct a verified flashable Nikon Z5 II C1.20 firmware
package directly from the official stock .bin using only Python's standard
library—without AES keys, SHA-1 salts, LLVM, or third-party dependencies.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Any

SCHEMA = "z52.ciphertext-patch/v1"
DEFAULT_BLOCK_SIZE = 4096
ZIP_FIXED_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
MANIFEST_MEMBER = "manifest.json"

VALID_PROFILES = ("release", "debug")

MANIFEST_KEYS = frozenset(
    {
        "schema",
        "target",
        "profile",
        "loader_id",
        "firmware_bytes",
        "original_sha256",
        "result_sha256",
        "ranges",
    }
)
RANGE_KEYS = frozenset(
    {
        "offset",
        "length",
        "before_sha256",
        "after_sha256",
        "member",
    }
)

# Hard upper bounds to defend against zip bombs and malformed inputs.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_PATCH_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_PATCH_BYTES = 64 * 1024 * 1024
MAX_FIRMWARE_BYTES = 512 * 1024 * 1024
MAX_RANGES = 65536

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_LOADER_ID_RE = re.compile(r"^0x[0-9a-f]{8}$")
STATIC_LOADER_ID = "static"
_SAFE_RANGE_MEMBER_RE = re.compile(r"^ranges/[A-Za-z0-9][A-Za-z0-9._-]*$")
_READBACK_CHUNK_BYTES = 1024 * 1024

_LINK_UNSUPPORTED_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EPERM", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EXDEV", None),
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EINVAL", None),
        getattr(errno, "EACCES", None),
    )
    if code is not None
)


def _sha256_hex(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _normalize_loader_id(loader_id: int | str) -> str:
    if _is_strict_int(loader_id):
        if loader_id <= 0 or loader_id > 0xFFFFFFFF:
            raise ValueError(f"loader_id out of 32-bit non-zero range: {loader_id!r}")
        return f"0x{loader_id:08x}"
    if isinstance(loader_id, str):
        norm = loader_id.strip().lower()
        if norm == STATIC_LOADER_ID:
            return STATIC_LOADER_ID
        if not _LOADER_ID_RE.fullmatch(norm):
            raise ValueError(
                f"Invalid loader_id format: {loader_id!r} (expected 0xXXXXXXXX or 'static')"
            )
        val = int(norm, 16)
        if val == 0:
            raise ValueError("loader_id must be non-zero")
        return norm
    raise ValueError(f"Invalid loader_id type: {type(loader_id).__name__}")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON object_pairs_hook that rejects duplicate keys."""
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = val
    return obj


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Unsupported JSON constant: {token!r}")


def _validate_member_name(name: str) -> None:
    if not isinstance(name, str) or not name:
        raise ValueError("Empty ZIP member name")
    if "\x00" in name or "\\" in name or ":" in name:
        raise ValueError(f"Unsafe ZIP member name: {name!r}")
    if name.startswith("/") or name.endswith("/"):
        raise ValueError(f"Unsafe ZIP member path: {name!r}")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Path traversal in ZIP member name: {name!r}")
    if name == MANIFEST_MEMBER:
        return
    if not _SAFE_RANGE_MEMBER_RE.fullmatch(name):
        raise ValueError(f"Disallowed ZIP member name: {name!r}")


def diff_ranges(
    original: bytes | memoryview,
    patched: bytes | memoryview,
    *,
    block_size: int = DEFAULT_BLOCK_SIZE,
) -> list[tuple[int, int]]:
    """Find differing ciphertext ranges via 4 KiB block scan, merge, and byte-level endpoint trim."""
    if len(original) != len(patched):
        raise ValueError(
            f"Original and patched lengths differ: {len(original)} != {len(patched)}"
        )
    if len(original) == 0:
        raise ValueError("Firmware payload must not be empty")
    if not _is_strict_int(block_size) or block_size <= 0:
        raise ValueError(f"Invalid block_size: {block_size!r}")

    orig_mv = memoryview(original)
    patch_mv = memoryview(patched)
    total = len(orig_mv)

    # 1. 4 KiB block scan + merge contiguous differing blocks
    coarse_spans: list[tuple[int, int]] = []
    span_start: int | None = None
    for off in range(0, total, block_size):
        end = min(off + block_size, total)
        if orig_mv[off:end] != patch_mv[off:end]:
            if span_start is None:
                span_start = off
        else:
            if span_start is not None:
                coarse_spans.append((span_start, off))
                span_start = None
    if span_start is not None:
        coarse_spans.append((span_start, total))

    # 2. Byte-level endpoint trimming for each merged span
    trimmed: list[tuple[int, int]] = []
    for s, e in coarse_spans:
        while s < e and orig_mv[s] == patch_mv[s]:
            s += 1
        while e > s and orig_mv[e - 1] == patch_mv[e - 1]:
            e -= 1
        if s < e:
            trimmed.append((s, e - s))

    return trimmed


def _make_zip_info(member_name: str) -> zipfile.ZipInfo:
    zi = zipfile.ZipInfo(filename=member_name, date_time=ZIP_FIXED_TIMESTAMP)
    zi.compress_type = zipfile.ZIP_STORED
    zi.create_system = 3  # Unix
    zi.external_attr = 0o100644 << 16
    return zi


def make_patch(
    original: bytes,
    patched: bytes,
    output_path: Path | str,
    *,
    target: str,
    profile: str,
    loader_id: int | str,
    block_size: int = DEFAULT_BLOCK_SIZE,
) -> dict[str, Any]:
    """Generate a deterministic, uncompressed, unencrypted .fxpatch archive."""
    if not isinstance(target, str) or not target.strip():
        raise ValueError(f"Invalid target: {target!r}")
    if profile not in VALID_PROFILES:
        raise ValueError(f"Invalid profile: {profile!r} (expected {VALID_PROFILES})")
    norm_loader_id = _normalize_loader_id(loader_id)

    if len(original) != len(patched):
        raise ValueError(
            f"Original and patched lengths differ: {len(original)} != {len(patched)}"
        )
    if len(original) == 0 or len(original) > MAX_FIRMWARE_BYTES:
        raise ValueError(f"Firmware size out of bounds: {len(original)}")

    spans = diff_ranges(original, patched, block_size=block_size)
    if len(spans) > MAX_RANGES:
        raise ValueError(f"Too many diff ranges: {len(spans)} > {MAX_RANGES}")

    total_patched = sum(length for _, length in spans)
    if total_patched > MAX_TOTAL_PATCH_BYTES:
        raise ValueError(
            f"Total patched bytes exceed limit: {total_patched} > {MAX_TOTAL_PATCH_BYTES}"
        )

    orig_mv = memoryview(original)
    patch_mv = memoryview(patched)

    range_entries: list[dict[str, Any]] = []
    member_payloads: list[tuple[str, bytes]] = []
    for idx, (offset, length) in enumerate(spans):
        member = f"ranges/{idx:04d}_{offset:08x}.bin"
        before_slice = orig_mv[offset : offset + length]
        after_bytes = bytes(patch_mv[offset : offset + length])
        range_entries.append(
            {
                "offset": offset,
                "length": length,
                "before_sha256": _sha256_hex(before_slice),
                "after_sha256": _sha256_hex(after_bytes),
                "member": member,
            }
        )
        member_payloads.append((member, after_bytes))

    manifest: dict[str, Any] = {
        "schema": SCHEMA,
        "target": target,
        "profile": profile,
        "loader_id": norm_loader_id,
        "firmware_bytes": len(original),
        "original_sha256": _sha256_hex(orig_mv),
        "result_sha256": _sha256_hex(patch_mv),
        "ranges": range_entries,
    }
    manifest_bytes = (
        json.dumps(manifest, indent=2, sort_keys=False, ensure_ascii=True) + "\n"
    ).encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise ValueError(f"Manifest exceeds maximum size: {len(manifest_bytes)}")

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{out_path.name}.",
        suffix=".tmp",
        dir=str(out_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr(_make_zip_info(MANIFEST_MEMBER), manifest_bytes)
            for member, payload in member_payloads:
                zf.writestr(_make_zip_info(member), payload)
        with open(tmp_path, "rb+") as f:
            os.fsync(f.fileno())
        os.replace(tmp_path, out_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "schema": SCHEMA,
        "target": target,
        "profile": profile,
        "loader_id": norm_loader_id,
        "firmware_bytes": len(original),
        "original_sha256": manifest["original_sha256"],
        "result_sha256": manifest["result_sha256"],
        "range_count": len(range_entries),
        "patched_bytes": total_patched,
        "archive_bytes": out_path.stat().st_size,
        "output_path": str(out_path),
    }


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json root must be a JSON object")
    keys = frozenset(manifest.keys())
    if keys != MANIFEST_KEYS:
        missing = sorted(MANIFEST_KEYS - keys)
        extra = sorted(keys - MANIFEST_KEYS)
        raise ValueError(
            f"manifest.json key set mismatch (missing={missing}, extra={extra})"
        )

    schema = manifest["schema"]
    if schema != SCHEMA:
        raise ValueError(f"Unsupported patch schema: {schema!r} (expected {SCHEMA!r})")

    target = manifest["target"]
    if not isinstance(target, str) or not target.strip():
        raise ValueError(f"Invalid manifest target: {target!r}")

    profile = manifest["profile"]
    if not isinstance(profile, str) or profile not in VALID_PROFILES:
        raise ValueError(f"Invalid manifest profile: {profile!r} (expected {VALID_PROFILES})")

    loader_id = manifest["loader_id"]
    if not isinstance(loader_id, str):
        raise ValueError(f"Invalid manifest loader_id: {loader_id!r}")
    if loader_id != STATIC_LOADER_ID:
        if not _LOADER_ID_RE.fullmatch(loader_id):
            raise ValueError(f"Invalid manifest loader_id: {loader_id!r}")
        if int(loader_id, 16) == 0:
            raise ValueError("Manifest loader_id must be non-zero")

    fw_bytes = manifest["firmware_bytes"]
    if not _is_strict_int(fw_bytes) or fw_bytes <= 0 or fw_bytes > MAX_FIRMWARE_BYTES:
        raise ValueError(f"Invalid manifest firmware_bytes: {fw_bytes!r}")

    for hash_key in ("original_sha256", "result_sha256"):
        hval = manifest[hash_key]
        if not isinstance(hval, str) or not _HEX64_RE.fullmatch(hval):
            raise ValueError(f"Invalid {hash_key}: {hval!r}")

    ranges = manifest["ranges"]
    if not isinstance(ranges, list):
        raise ValueError("manifest.json 'ranges' must be a list")
    if len(ranges) > MAX_RANGES:
        raise ValueError(f"Too many ranges in manifest: {len(ranges)} > {MAX_RANGES}")

    prev_end = 0
    total_patch_bytes = 0
    seen_members: set[str] = set()
    for idx, entry in enumerate(ranges):
        if not isinstance(entry, dict):
            raise ValueError(f"Range[{idx}] must be a JSON object")
        rkeys = frozenset(entry.keys())
        if rkeys != RANGE_KEYS:
            missing = sorted(RANGE_KEYS - rkeys)
            extra = sorted(rkeys - RANGE_KEYS)
            raise ValueError(
                f"Range[{idx}] key set mismatch (missing={missing}, extra={extra})"
            )

        offset = entry["offset"]
        length = entry["length"]
        if not _is_strict_int(offset) or offset < 0:
            raise ValueError(f"Range[{idx}] invalid offset: {offset!r}")
        if not _is_strict_int(length) or length <= 0:
            raise ValueError(f"Range[{idx}] invalid length: {length!r}")
        if offset + length > fw_bytes:
            raise ValueError(
                f"Range[{idx}] exceeds firmware_bytes ({offset} + {length} > {fw_bytes})"
            )
        if idx > 0 and offset < prev_end:
            raise ValueError(
                f"Range[{idx}] is out of order or overlaps previous range "
                f"(offset={offset} < prev_end={prev_end})"
            )
        prev_end = offset + length

        total_patch_bytes += length
        if total_patch_bytes > MAX_TOTAL_PATCH_BYTES:
            raise ValueError(
                f"Total patched bytes exceed limit: {total_patch_bytes} > {MAX_TOTAL_PATCH_BYTES}"
            )

        for hash_key in ("before_sha256", "after_sha256"):
            hval = entry[hash_key]
            if not isinstance(hval, str) or not _HEX64_RE.fullmatch(hval):
                raise ValueError(f"Range[{idx}] invalid {hash_key}: {hval!r}")

        member = entry["member"]
        if not isinstance(member, str) or member == MANIFEST_MEMBER:
            raise ValueError(f"Range[{idx}] invalid member: {member!r}")
        _validate_member_name(member)
        if member in seen_members:
            raise ValueError(f"Duplicate range member reference: {member!r}")
        seen_members.add(member)

    return manifest


def _load_and_verify_archive(patch_path: Path) -> tuple[dict[str, Any], dict[str, bytes], int]:
    """Open, validate, and read a .fxpatch ZIP archive with strict security checks."""
    if not patch_path.is_file():
        raise FileNotFoundError(f"Patch file not found: {patch_path}")
    archive_size = patch_path.stat().st_size
    if archive_size == 0 or archive_size > MAX_PATCH_ARCHIVE_BYTES:
        raise ValueError(
            f"Patch archive size out of bounds: {archive_size} bytes "
            f"(limit {MAX_PATCH_ARCHIVE_BYTES})"
        )

    try:
        zf_ctx = zipfile.ZipFile(patch_path, mode="r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid or truncated .fxpatch ZIP archive: {exc}") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        seen_names: set[str] = set()
        info_by_name: dict[str, zipfile.ZipInfo] = {}
        total_declared = 0

        for info in infos:
            name = info.filename
            if name in seen_names:
                raise ValueError(f"Duplicate ZIP member: {name!r}")
            seen_names.add(name)
            _validate_member_name(name)

            if info.is_dir():
                raise ValueError(f"Directory entry not allowed in patch archive: {name!r}")
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if unix_mode and stat.S_ISLNK(unix_mode):
                raise ValueError(f"Symlink entry not allowed in patch archive: {name!r}")
            if info.compress_type != zipfile.ZIP_STORED:
                raise ValueError(
                    f"Compressed ZIP member not allowed: {name!r} "
                    f"(compress_type={info.compress_type})"
                )
            if info.flag_bits & 0x1:
                raise ValueError(f"Encrypted ZIP member not allowed: {name!r}")
            if info.flag_bits & 0x40:
                raise ValueError(f"Strong-encrypted ZIP member not allowed: {name!r}")
            if info.file_size != info.compress_size:
                raise ValueError(
                    f"Stored ZIP member size mismatch for {name!r}: "
                    f"file_size={info.file_size} != compress_size={info.compress_size}"
                )
            if info.file_size < 0:
                raise ValueError(f"Negative ZIP member size for {name!r}")

            if name == MANIFEST_MEMBER:
                if info.file_size > MAX_MANIFEST_BYTES:
                    raise ValueError(
                        f"manifest.json exceeds size limit: {info.file_size} > {MAX_MANIFEST_BYTES}"
                    )
            else:
                if info.file_size > MAX_TOTAL_PATCH_BYTES:
                    raise ValueError(
                        f"Member {name!r} exceeds size limit: {info.file_size}"
                    )

            total_declared += info.file_size
            if total_declared > MAX_MANIFEST_BYTES + MAX_TOTAL_PATCH_BYTES:
                raise ValueError(
                    f"Total archive uncompressed size exceeds limit: {total_declared}"
                )
            info_by_name[name] = info

        if MANIFEST_MEMBER not in info_by_name:
            raise ValueError("Patch archive is missing manifest.json")

        manifest_info = info_by_name[MANIFEST_MEMBER]
        raw_manifest = zf.read(manifest_info)
        if len(raw_manifest) != manifest_info.file_size:
            raise ValueError("manifest.json read length mismatch")
        try:
            manifest_text = raw_manifest.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"manifest.json is not valid UTF-8: {exc}") from exc

        try:
            manifest_obj = json.loads(
                manifest_text,
                object_pairs_hook=unique_object,
                parse_constant=_reject_json_constant,
            )
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid manifest.json: {exc}") from exc

        manifest = _validate_manifest(manifest_obj)

        expected_members = {MANIFEST_MEMBER} | {r["member"] for r in manifest["ranges"]}
        if seen_names != expected_members:
            missing = sorted(expected_members - seen_names)
            extra = sorted(seen_names - expected_members)
            raise ValueError(
                f"ZIP member set does not match manifest (missing={missing}, extra={extra})"
            )

        member_data: dict[str, bytes] = {}
        for idx, r in enumerate(manifest["ranges"]):
            mname = r["member"]
            minfo = info_by_name[mname]
            if minfo.file_size != r["length"]:
                raise ValueError(
                    f"Range[{idx}] member {mname!r} size mismatch: "
                    f"zip={minfo.file_size} != manifest={r['length']}"
                )
            payload = zf.read(minfo)
            if len(payload) != r["length"]:
                raise ValueError(
                    f"Range[{idx}] member {mname!r} read length mismatch: "
                    f"{len(payload)} != {r['length']}"
                )
            actual_after = _sha256_hex(payload)
            if actual_after != r["after_sha256"]:
                raise ValueError(
                    f"Range[{idx}] member {mname!r} after_sha256 mismatch: "
                    f"got {actual_after}, expected {r['after_sha256']}"
                )
            member_data[mname] = payload

    return manifest, member_data, archive_size


def inspect_patch(patch_path: Path | str) -> dict[str, Any]:
    """Validate a .fxpatch archive and return its verified metadata summary."""
    p = Path(patch_path)
    manifest, _members, archive_size = _load_and_verify_archive(p)
    patched_bytes = sum(r["length"] for r in manifest["ranges"])
    return {
        "schema": manifest["schema"],
        "target": manifest["target"],
        "profile": manifest["profile"],
        "loader_id": manifest["loader_id"],
        "firmware_bytes": manifest["firmware_bytes"],
        "original_sha256": manifest["original_sha256"],
        "result_sha256": manifest["result_sha256"],
        "range_count": len(manifest["ranges"]),
        "patched_bytes": patched_bytes,
        "archive_bytes": archive_size,
        "patch_path": str(p),
    }


def _fsync_dir_best_effort(dir_path: Path) -> None:
    o_dir = getattr(os, "O_DIRECTORY", 0)
    try:
        dfd = os.open(str(dir_path), os.O_RDONLY | o_dir)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _write_all_and_fsync(fd: int, data: bytes) -> None:
    mv = memoryview(data)
    written = 0
    total = len(mv)
    while written < total:
        n = os.write(fd, mv[written:])
        if n <= 0:
            raise OSError("Short write while writing patched firmware")
        written += n
    os.fsync(fd)


def _readback_verify_file(path: Path, expected_bytes: int, expected_sha256: str) -> None:
    h = hashlib.sha256()
    total = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_READBACK_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    if total != expected_bytes:
        raise RuntimeError(
            f"Post-write readback size mismatch for {path}: "
            f"read {total} bytes, expected {expected_bytes}"
        )
    actual_sha = h.hexdigest()
    if actual_sha != expected_sha256:
        raise RuntimeError(
            f"Post-write readback SHA-256 mismatch for {path}: "
            f"got {actual_sha}, expected {expected_sha256}"
        )


def _write_new_file_verified(output_path: Path, data: bytes, expected_sha256: str) -> None:
    """Write a brand-new output file without ever overwriting, fsync, and readback-verify.

    Uses temp-file + os.link when supported; falls back to O_CREAT|O_EXCL + fsync
    on filesystems such as FAT32/exFAT where hard links are unsupported.
    """
    if output_path.exists() or output_path.is_symlink():
        raise FileExistsError(f"Refusing to overwrite existing output file: {output_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=str(output_path.parent),
    )
    tmp_path = Path(tmp_name)
    link_unsupported = False
    try:
        try:
            _write_all_and_fsync(fd, data)
        finally:
            os.close(fd)

        try:
            os.link(tmp_path, output_path)
        except FileExistsError:
            raise FileExistsError(
                f"Refusing to overwrite existing output file: {output_path}"
            ) from None
        except OSError as exc:
            if exc.errno in _LINK_UNSUPPORTED_ERRNOS:
                link_unsupported = True
            else:
                raise
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass

    if link_unsupported:
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        out_fd = os.open(str(output_path), flags, 0o644)
        try:
            _write_all_and_fsync(out_fd, data)
        except BaseException:
            os.close(out_fd)
            try:
                output_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        os.close(out_fd)

    _fsync_dir_best_effort(output_path.parent)
    _readback_verify_file(output_path, len(data), expected_sha256)


def apply_patch(
    original_path: Path | str,
    patch_path: Path | str,
    output_path: Path | str,
) -> dict[str, Any]:
    """Verify and apply a .fxpatch archive to an original stock firmware file."""
    orig_p = Path(original_path)
    patch_p = Path(patch_path)
    out_p = Path(output_path)

    if out_p.exists() or out_p.is_symlink():
        raise FileExistsError(f"Refusing to overwrite existing output file: {out_p}")
    if not orig_p.is_file():
        raise FileNotFoundError(f"Original firmware file not found: {orig_p}")

    manifest, member_data, archive_size = _load_and_verify_archive(patch_p)

    orig_size = orig_p.stat().st_size
    if orig_size != manifest["firmware_bytes"]:
        raise ValueError(
            f"Original firmware size mismatch: got {orig_size} bytes, "
            f"expected {manifest['firmware_bytes']} bytes"
        )

    original_bytes = orig_p.read_bytes()
    if len(original_bytes) != manifest["firmware_bytes"]:
        raise ValueError(
            f"Original firmware read size mismatch: got {len(original_bytes)} bytes, "
            f"expected {manifest['firmware_bytes']} bytes"
        )

    actual_orig_sha = _sha256_hex(original_bytes)
    if actual_orig_sha != manifest["original_sha256"]:
        raise ValueError(
            f"Original firmware SHA-256 mismatch: got {actual_orig_sha}, "
            f"expected {manifest['original_sha256']}"
        )

    buf = bytearray(original_bytes)
    orig_mv = memoryview(original_bytes)
    patched_bytes = 0

    for idx, r in enumerate(manifest["ranges"]):
        off = r["offset"]
        length = r["length"]
        actual_before = _sha256_hex(orig_mv[off : off + length])
        if actual_before != r["before_sha256"]:
            raise ValueError(
                f"Range[{idx}] before_sha256 mismatch at offset {off:#x}: "
                f"got {actual_before}, expected {r['before_sha256']}"
            )
        after_bytes = member_data[r["member"]]
        buf[off : off + length] = after_bytes
        patched_bytes += length

    result_bytes = bytes(buf)
    actual_result_sha = _sha256_hex(result_bytes)
    if actual_result_sha != manifest["result_sha256"]:
        raise ValueError(
            f"Final patched firmware SHA-256 mismatch: got {actual_result_sha}, "
            f"expected {manifest['result_sha256']}"
        )

    _write_new_file_verified(out_p, result_bytes, manifest["result_sha256"])

    return {
        "schema": manifest["schema"],
        "target": manifest["target"],
        "profile": manifest["profile"],
        "loader_id": manifest["loader_id"],
        "firmware_bytes": manifest["firmware_bytes"],
        "original_sha256": manifest["original_sha256"],
        "result_sha256": manifest["result_sha256"],
        "range_count": len(manifest["ranges"]),
        "patched_bytes": patched_bytes,
        "archive_bytes": archive_size,
        "output_path": str(out_p),
    }

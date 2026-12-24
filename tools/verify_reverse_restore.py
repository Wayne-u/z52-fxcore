#!/usr/bin/env python3
"""Reverse-restore verifier for patched Nikon Z5 II C1.20 MAIN images.

Given a build ``manifest.json``, its patched ``eg2270_*.bi`` image, and the
read-only stock ``local/unpacked_z52/eg2270_0120i0.bi``, this verifier:
  1. Validates the stock MAIN payload against ``MAIN_BYTES`` and ``MAIN_SHA256``
     (verifying the trailing 2-byte CRC16 if present).
  2. Validates every declared entry in ``manifest["edits"]`` (bounds, VA mapping,
     non-overlap, ``before_sha256`` against stock, ``after_sha256`` against patched).
  3. Reverts all declared edit ranges back to stock bytes and checks that the
     resulting image is byte-for-byte SHA-256 identical to the read-only stock
     MAIN payload, rejecting any undeclared byte modification.
"""
from __future__ import annotations

import argparse
import binascii
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from z52patch.image import MAIN_BYTES, MAIN_SHA256, extent  # noqa: E402

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_STOCK_MAIN = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
_STOCK_CACHE: dict[tuple[Path, int, int], tuple[bytes, str]] = {}


def _sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_verified_stock_payload(stock_eg_path: Path) -> tuple[bytes, str]:
    resolved = stock_eg_path.resolve()
    st = resolved.stat()
    key = (resolved, st.st_size, st.st_mtime_ns)
    cached = _STOCK_CACHE.get(key)
    if cached is not None:
        return cached
    payload = _load_main_payload(resolved, label="Stock MAIN")
    sha = _sha256(payload)
    if sha != MAIN_SHA256:
        raise ValueError(f"Stock MAIN SHA-256 mismatch: got {sha}, expected {MAIN_SHA256}")
    _STOCK_CACHE.clear()
    _STOCK_CACHE[key] = (payload, sha)
    return payload, sha


def _load_main_payload(path: Path, *, label: str) -> bytes:
    raw = path.read_bytes()
    if len(raw) == MAIN_BYTES:
        return raw
    if len(raw) == MAIN_BYTES + 2:
        payload = raw[:-2]
        stored_crc = struct.unpack_from(">H", raw, MAIN_BYTES)[0]
        calc_crc = binascii.crc_hqx(payload, 0)
        if calc_crc != stored_crc:
            raise ValueError(
                f"{label} trailing CRC16 mismatch: calc={calc_crc:#06x} stored={stored_crc:#06x}"
            )
        return payload
    raise ValueError(
        f"{label} size mismatch: got {len(raw)} bytes, expected {MAIN_BYTES} (payload) or {MAIN_BYTES + 2} (+CRC16)"
    )


def _is_sha256_hex(val: object) -> bool:
    return isinstance(val, str) and bool(_HEX64_RE.fullmatch(val))


def verify_reverse_restore(
    manifest_path: Path,
    patched_eg_path: Path | None = None,
    stock_eg_path: Path = DEFAULT_STOCK_MAIN,
) -> dict[str, object]:
    """Revert all manifest-declared edits on a patched MAIN image and verify stock SHA-256."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError(f"Manifest must be a JSON object: {manifest_path}")

    if patched_eg_path is None:
        eg_rel = manifest.get("eg_output")
        if not isinstance(eg_rel, str) or not eg_rel:
            raise ValueError(f"Manifest missing 'eg_output' and no --patched path provided: {manifest_path}")
        cand = Path(eg_rel)
        if not cand.is_absolute():
            cand = (ROOT / cand) if (ROOT / cand).exists() else (manifest_path.parent / cand)
        patched_eg_path = cand

    declared_eg_sha = manifest.get("eg_sha256")
    if not _is_sha256_hex(declared_eg_sha):
        raise ValueError(f"Manifest missing valid 'eg_sha256': {declared_eg_sha!r}")

    edits = manifest.get("edits")
    if not isinstance(edits, list):
        raise ValueError(f"Manifest missing 'edits' list: {manifest_path}")

    parsed_edits: list[tuple[int, int, str, str, str]] = []
    for idx, entry in enumerate(edits):
        if not isinstance(entry, dict):
            raise ValueError(f"Manifest edit[{idx}] must be an object")
        off = entry.get("offset")
        length = entry.get("bytes")
        before_sha = entry.get("before_sha256")
        after_sha = entry.get("after_sha256")
        purpose = str(entry.get("purpose", f"edit[{idx}]"))

        if not isinstance(off, int) or isinstance(off, bool) or off < 0:
            raise ValueError(f"Manifest edit[{idx}] invalid offset: {off!r}")
        if not isinstance(length, int) or isinstance(length, bool) or length <= 0:
            raise ValueError(f"Manifest edit[{idx}] invalid length: {length!r}")
        if off + length > MAIN_BYTES:
            raise ValueError(
                f"Manifest edit[{idx}] ({purpose}) out of bounds: {off:#x}+{length:#x} > {MAIN_BYTES:#x}"
            )
        if not _is_sha256_hex(before_sha) or not _is_sha256_hex(after_sha):
            raise ValueError(f"Manifest edit[{idx}] ({purpose}) has invalid before/after SHA-256")

        addr_raw = entry.get("address")
        if not isinstance(addr_raw, str) or not addr_raw:
            raise ValueError(f"Manifest edit[{idx}] ({purpose}) missing valid 'address': {addr_raw!r}")
        va = int(addr_raw, 16)
        mapped_off = extent(va, length)
        if mapped_off != off:
            raise ValueError(
                f"Manifest edit[{idx}] ({purpose}) address {va:#x} maps to {mapped_off:#x}, "
                f"disagrees with offset {off:#x}"
            )

        parsed_edits.append((off, length, before_sha, after_sha, purpose))

    parsed_edits.sort(key=lambda item: item[0])
    prev_end = 0
    for off, length, _bsha, _asha, purpose in parsed_edits:
        if off < prev_end:
            raise ValueError(f"Overlapping manifest edits at offset {off:#x} ({purpose})")
        prev_end = off + length

    stock_payload, stock_sha = _load_verified_stock_payload(stock_eg_path)

    patched_payload = _load_main_payload(patched_eg_path, label="Patched MAIN")
    patched_sha = _sha256(patched_payload)
    if patched_sha != declared_eg_sha:
        raise ValueError(
            f"Patched MAIN SHA-256 ({patched_sha}) disagrees with manifest eg_sha256 ({declared_eg_sha})"
        )

    declared_bytes = 0
    for off, length, before_sha, after_sha, purpose in parsed_edits:
        patched_slice = patched_payload[off:off + length]
        stock_slice = stock_payload[off:off + length]
        got_after = _sha256(patched_slice)
        if got_after != after_sha:
            raise ValueError(
                f"Patched bytes mismatch at {off:#x}..{off + length:#x} ({purpose}): "
                f"got {got_after[:12]}, manifest after_sha256 {after_sha[:12]}"
            )
        got_before = _sha256(stock_slice)
        if got_before != before_sha:
            raise ValueError(
                f"Stock bytes mismatch at {off:#x}..{off + length:#x} ({purpose}): "
                f"got {got_before[:12]}, manifest before_sha256 {before_sha[:12]}"
            )
        declared_bytes += length

    # Verify every undeclared gap outside sorted edits is byte-for-byte identical to stock
    mv_patched = memoryview(patched_payload)
    mv_stock = memoryview(stock_payload)
    cursor = 0
    first_diff = -1
    for off, length, _before_sha, _after_sha, _purpose in parsed_edits:
        if off > cursor and mv_patched[cursor:off] != mv_stock[cursor:off]:
            rel = next(i for i, (a, b) in enumerate(zip(mv_patched[cursor:off], mv_stock[cursor:off])) if a != b)
            first_diff = cursor + rel
            break
        cursor = off + length
    if first_diff < 0 and cursor < MAIN_BYTES and mv_patched[cursor:MAIN_BYTES] != mv_stock[cursor:MAIN_BYTES]:
        rel = next(i for i, (a, b) in enumerate(zip(mv_patched[cursor:MAIN_BYTES], mv_stock[cursor:MAIN_BYTES])) if a != b)
        first_diff = cursor + rel

    if first_diff >= 0:
        restored = bytearray(patched_payload)
        for off, length, _before_sha, _after_sha, _purpose in parsed_edits:
            restored[off:off + length] = stock_payload[off:off + length]
        restored_sha = _sha256(restored)
        raise ValueError(
            f"Undeclared byte modification detected after reverting all {len(parsed_edits)} edits "
            f"(first diff at offset {first_diff:#x}: restored={restored_sha[:12]}, stock={MAIN_SHA256[:12]})"
        )
    restored_sha = stock_sha

    return {
        "status": "VERIFIED",
        "manifest": str(manifest_path),
        "patched_eg": str(patched_eg_path),
        "stock_eg": str(stock_eg_path),
        "edit_count": len(parsed_edits),
        "declared_bytes": declared_bytes,
        "patched_sha256": patched_sha,
        "restored_sha256": restored_sha,
        "stock_sha256": MAIN_SHA256,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("manifest", type=Path, help="Path to build manifest.json")
    ap.add_argument("--patched", type=Path, default=None, help="Patched eg2270_*.bi (defaults to manifest eg_output)")
    ap.add_argument("--stock", type=Path, default=DEFAULT_STOCK_MAIN, help="Read-only stock eg2270_0120i0.bi")
    args = ap.parse_args(argv)
    try:
        report = verify_reverse_restore(args.manifest, args.patched, args.stock)
    except Exception as exc:
        print(f"REVERSE RESTORE FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

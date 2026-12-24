"""Independent verifier for patched Nikon Z5 II C1.20 firmware packages."""
from __future__ import annotations

import hashlib
import json
import struct

from .crypto import aes_ctr_crypt, crc16_xmodem_fast
from .image import PROFILE_PATH


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_package_pair(
    stock_raw: bytes,
    patched_raw: bytes,
    aes_48b: bytes,
    salt_8b: bytes,
    *,
    allowed_main_ranges: list[tuple[int, int]] | None = None,
    expected_eg_name: str | None = None,
) -> dict:
    """Verify patched firmware independently against stock package."""
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    if len(stock_raw) != profile["package_bytes"] or _sha(stock_raw) != profile["original_sha256"]:
        raise ValueError("Stock firmware does not match Z5 II C1.20 profile")
    if len(patched_raw) != len(stock_raw):
        raise ValueError(f"Patched size mismatch: {len(patched_raw)} != {len(stock_raw)}")

    # Header outside 0x240..0x254 must be byte-identical
    if patched_raw[:0x240] != stock_raw[:0x240] or patched_raw[0x254:0x260] != stock_raw[0x254:0x260]:
        raise ValueError("Outer header modified outside SHA-1 field (0x240..0x253)")

    key, iv = aes_48b[:32], aes_48b[32:48]
    stock_body = stock_raw[0x260:0x280] + aes_ctr_crypt(key, iv, stock_raw[0x280:], block_offset=2)
    patched_body = patched_raw[0x260:0x280] + aes_ctr_crypt(key, iv, patched_raw[0x280:], block_offset=2)

    # Verify outer salted SHA-1
    calc_sha1 = hashlib.sha1(patched_body + salt_8b).digest()
    if calc_sha1 != patched_raw[0x240:0x254]:
        raise ValueError("Patched outer salted SHA-1 verification failed")

    # Verify package CRC16
    pkg_crc_calc = crc16_xmodem_fast(patched_body[:-16])
    pkg_crc_stored = struct.unpack_from(">H", patched_body, len(patched_body) - 16)[0]
    if pkg_crc_calc != pkg_crc_stored:
        raise ValueError(f"Package CRC16 mismatch: calc={pkg_crc_calc:#06x} stored={pkg_crc_stored:#06x}")

    # Verify all 5 members
    eg_meta = None
    for idx, m in enumerate(profile["members"]):
        off, sz = m["offset"], m["bytes"]
        name_bytes = patched_body[48 + idx * 32:48 + idx * 32 + 16]
        name = name_bytes.rstrip(b"\x00").decode("ascii")
        chunk = patched_body[off:off + sz]
        crc_calc = crc16_xmodem_fast(chunk[:-2])
        crc_stored = struct.unpack_from(">H", chunk, sz - 2)[0]
        if crc_calc != crc_stored:
            raise ValueError(f"Component {name} CRC16 mismatch")
        if idx == 2:
            eg_meta = (name, off, sz, chunk[:-2], stock_body[off:off + sz - 2])
            if expected_eg_name and name != expected_eg_name:
                raise ValueError(f"EG name mismatch: {name} != {expected_eg_name}")
        else:
            if name != m["name"] or _sha(chunk) != m["member_sha256"]:
                raise ValueError(f"Non-MAIN component {m['name']} was unexpectedly modified")

    eg_name, _eg_off, _eg_sz, new_main, old_main = eg_meta
    diff_count = sum(1 for a, b in zip(old_main, new_main) if a != b)

    if allowed_main_ranges is not None:
        mask = bytearray(len(old_main))
        for start, end in allowed_main_ranges:
            mask[start:end] = b"\x01" * (end - start)
        for i, (a, b) in enumerate(zip(old_main, new_main)):
            if a != b and not mask[i]:
                raise ValueError(f"Unexpected MAIN modification outside allowed windows at offset {i:#x}")

    return {
        "status": "VERIFIED",
        "eg_name": eg_name,
        "outer_sha1": calc_sha1.hex(),
        "package_crc16": hex(pkg_crc_calc),
        "main_diff_bytes": diff_count,
        "output_sha256": _sha(patched_raw),
    }

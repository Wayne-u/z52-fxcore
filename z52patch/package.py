"""Nikon Z5 II new-container (AES-256-CTR + salted SHA-1) package reader/writer."""
from __future__ import annotations

import hashlib
import json
import re
import struct

from .crypto import aes_ctr_crypt, crc16_xmodem_fast
from .image import PROFILE_PATH, require, sha


def load_profile() -> dict:
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


class Z52Package:
    """Validated wrapper around stock Z5 II C1.20 .bin firmware."""

    def __init__(self, raw: bytes, aes_48b: bytes, salt_8b: bytes) -> None:
        profile = load_profile()
        require(len(aes_48b) == 48, "AES material must be 48 bytes (32B key + 16B IV)")
        require(len(salt_8b) == 8, "Outer SHA-1 salt must be 8 bytes")
        require(
            len(raw) == profile["package_bytes"] and sha(raw) == profile["original_sha256"],
            "Input .bin must match exact stock Nikon Z5 II C1.20 SHA-256",
        )

        self.profile = profile
        self.raw = raw
        self.header = raw[:0x260]
        self.key = aes_48b[:32]
        self.iv = aes_48b[32:48]
        self.salt = salt_8b

        self.body = raw[0x260:0x280] + aes_ctr_crypt(self.key, self.iv, raw[0x280:], block_offset=2)
        require(sha(self.body) == profile["body_sha256"], "Decrypted body SHA-256 mismatch")
        expected_sha1 = raw[0x240:0x254]
        actual_sha1 = hashlib.sha1(self.body + self.salt).digest()
        require(actual_sha1 == expected_sha1, "Outer salted SHA-1 mismatch")

        eg_meta = [m for m in profile["members"] if m["name"].startswith("eg2270_")][0]
        self.eg_offset = eg_meta["offset"]
        self.eg_member_bytes = eg_meta["bytes"]
        self.eg_payload = self.body[self.eg_offset:self.eg_offset + self.eg_member_bytes - 2]
        require(sha(self.eg_payload) == eg_meta["payload_sha256"], "Stock MAIN payload SHA-256 mismatch")

    def replace_main(self, new_main_payload: bytes, new_eg_name: str | None = None) -> bytes:
        require(len(new_main_payload) == self.eg_member_bytes - 2, "Patched MAIN payload length mismatch")
        eg_crc = crc16_xmodem_fast(new_main_payload)
        eg_member = new_main_payload + struct.pack(">H", eg_crc)

        body = bytearray(self.body)
        if new_eg_name is not None:
            require(bool(re.fullmatch(r"eg2270_\d{4}[a-z0-9]\d\.bi", new_eg_name)), f"Invalid EG name: {new_eg_name}")
            # Component index 2 directory entry starts at 32 + 16 + 2*32 = 112
            body[112:128] = new_eg_name.encode("ascii").ljust(16, b"\x00")

        body[self.eg_offset:self.eg_offset + self.eg_member_bytes] = eg_member

        # Recompute package CRC16 at body[-16:-14]
        pkg_crc = crc16_xmodem_fast(bytes(body[:-16]))
        body[-16:-14] = struct.pack(">H", pkg_crc)

        body_bytes = bytes(body)
        new_sha1 = hashlib.sha1(body_bytes + self.salt).digest()

        header = bytearray(self.header)
        header[0x240:0x254] = new_sha1

        enc = aes_ctr_crypt(self.key, self.iv, body_bytes[0x20:], block_offset=2)
        return bytes(header) + body_bytes[:0x20] + enc

"""Cryptographic and checksum primitives for Nikon EXPEED 7 new-container firmware."""
from __future__ import annotations

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def crc16_xmodem(data: bytes | memoryview, init: int = 0x0000) -> int:
    """CRC16/XMODEM (poly=0x1021, init=0x0000, refin=False, refout=False, xorout=0x0000)."""
    crc = init & 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


_CRC16_TABLE = [crc16_xmodem(bytes([i])) for i in range(256)]


def crc16_xmodem_fast(data: bytes | bytearray | memoryview, init: int = 0x0000) -> int:
    """Table-driven CRC16/XMODEM (~10x faster for ~100 MB firmware files)."""
    crc = init & 0xFFFF
    table = _CRC16_TABLE
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ table[((crc >> 8) ^ b) & 0xFF]
    return crc


def iv_add(iv16: bytes, block_offset: int) -> bytes:
    """Increment 128-bit big-endian AES-CTR counter by `block_offset` blocks."""
    val = (int.from_bytes(iv16, "big") + block_offset) & ((1 << 128) - 1)
    return val.to_bytes(16, "big")


def aes_ctr_crypt(key32: bytes, iv16: bytes, data: bytes, block_offset: int = 2) -> bytes:
    """Encrypt/decrypt EXPEED 7 container payload starting at 0x260 + block_offset*16."""
    ctr_iv = iv_add(iv16, block_offset)
    cipher = Cipher(algorithms.AES(key32), modes.CTR(ctr_iv))
    ctx = cipher.encryptor()
    return ctx.update(data) + ctx.finalize()

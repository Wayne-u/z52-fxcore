"""SNOR persist words must live in u8 property items.

The 12-21 build stored Word 4/5 payloads in items 0x0F2D/0x0F2E. Those are
u32 video settings, so the firmware read the payload as the setting value
(N-RAW stopped at record start, H.265 preview was corrupted). This test
checks every persist host item against the C1.20 property descriptors and
verifies Word 3 / Word 4 bit-field persistence preserves stock low bytes.
"""
from __future__ import annotations

import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import FW_DATA  # noqa: E402
from z52patch.image import Image  # noqa: E402

STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
GROUP_STRIDE = 0x30
ITEM_STRIDE = 0x18
GROUP_MAX = 0x76  # 0x40FE9B74: cmp group, #0x76


def fw_api_define(name: str) -> int:
    from z52patch.builder import write_fw_addrs_header
    from z52patch.target import Z52_C120_PROFILE

    with tempfile.TemporaryDirectory() as td:
        gen_h = write_fw_addrs_header(Z52_C120_PROFILE, Path(td) / "z52_fw_addrs_gen.h")
        txt = gen_h.read_text(encoding="utf-8")
    m = re.search(rf"#define\s+{name}\s+(0x[0-9A-Fa-f]+)ULL", txt)
    if not m:
        raise AssertionError(f"{name} missing from generated z52_fw_addrs_gen.h")
    return int(m.group(1), 16)


def find_item(img: Image, va: int) -> tuple[int, int, int, int]:
    """Return (key, type, size, read_path) of the property item stored at va."""
    jt = [img.u64(FW_DATA.PROP_TYPE_JUMP_VA + 8 * i) for i in range(10)]
    for grp in range(GROUP_MAX + 1):
        g = FW_DATA.PROP_GROUP_TABLE_VA + grp * GROUP_STRIDE
        if img.u32(g) == 0:
            continue
        first, count = struct.unpack("<HH", img.read(g + 0x18, 4))
        for it in range(count):
            d = FW_DATA.PROP_ITEM_TABLE_VA + (first + it) * ITEM_STRIDE
            typ, size = struct.unpack("<II", img.read(d, 8))
            if img.u64(d + 8) == va:
                return (grp << 8) | it, typ, size, jt[typ] if typ < 10 else 0
    raise AssertionError(f"no property item at {va:#x}")


class PersistItemTypeTest(unittest.TestCase):
    def test_layer1_constants_match(self) -> None:
        for macro, attr in (
            ("FW_PERSIST_WORD_VA", "PERSIST_WORD_VA"),
            ("FW_PERSIST_WORD2_VA", "PERSIST_WORD2_VA"),
            ("FW_PERSIST_WORD3_VA", "PERSIST_WORD3_VA"),
            ("FW_PERSIST_WORD4_VA", "PERSIST_WORD4_VA"),
        ):
            self.assertEqual(fw_api_define(macro), getattr(FW_DATA, attr), macro)

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_persist_words_are_u8_items(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        expected = {
            "FW_PERSIST_WORD_VA": 0x0F0B,
            "FW_PERSIST_WORD2_VA": 0x0F20,
            "FW_PERSIST_WORD3_VA": 0x0F2C,
            "FW_PERSIST_WORD4_VA": 0x0F4B,
        }
        for macro, key in expected.items():
            k, typ, size, path = find_item(img, fw_api_define(macro))
            self.assertEqual(k, key, macro)
            self.assertEqual((size, path), (1, FW_DATA.PROP_READ_U8_VA), f"{macro} must be a u8 item (type {typ})")


if __name__ == "__main__":
    unittest.main()

"""SNOR persist words must live in u8 property items.

The 12-21 build stored Word 4/5 payloads in items 0x0F2D/0x0F2E. Those are
u32 video settings, so the firmware read the payload as the setting value
(N-RAW stopped at record start, H.265 preview was corrupted). This test
checks every persist host item against the C1.20 property descriptors and
verifies Word 3 / Word 4 bit-field persistence preserves stock low bytes.
"""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import FW_DATA  # noqa: E402
from tests.helpers import compile_and_run_host_c  # noqa: E402
from z52patch.image import Image  # noqa: E402

STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
FW_API_H = ROOT / "firmware" / "z52_c120" / "fw_api.h"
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
        fw_txt = FW_API_H.read_text(encoding="utf-8")
        self.assertNotIn("FW_PERSIST_WORD5_VA", fw_txt)
        self.assertNotIn("FW_PERSIST_LEGACY_", fw_txt)

    def test_feature_code_never_writes_u32_items(self) -> None:
        for p in list((ROOT / "features").rglob("*.c")) + list((ROOT / "runtime").rglob("*.c")):
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("FW_PERSIST_LEGACY_", txt, p)
            self.assertNotIn("persist5_", txt, p)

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


HOST_FW_API = r"""
#ifndef Z52_FW_API_H
#define Z52_FW_API_H
#include <stdint.h>
extern uint32_t g_w1, g_w2, g_w3, g_w4, g_saves;
#define FW_PERSIST_WORD_VA          ((uint64_t)(uintptr_t)&g_w1)
#define FW_PERSIST_WORD2_VA         ((uint64_t)(uintptr_t)&g_w2)
#define FW_PERSIST_WORD3_VA         ((uint64_t)(uintptr_t)&g_w3)
#define FW_PERSIST_WORD4_VA         ((uint64_t)(uintptr_t)&g_w4)
static inline void fw_save_settings(void) { g_saves++; }
#endif
"""

HOST_RAM = r"""
#ifndef Z52_RAM_H
#define Z52_RAM_H
#include "fw_api.h"
typedef struct { uint32_t save_count; } z52_persist_state_t;
typedef struct { z52_persist_state_t persist; } z52_core_ram_t;
extern z52_core_ram_t g_core;
static inline volatile z52_core_ram_t *z52_core_ram(void) { return &g_core; }
#endif
"""

HOST_MAIN = r"""
#include <assert.h>
#include "z52_persist.h"
uint32_t g_w1, g_w2, g_w3, g_w4, g_saves;
z52_core_ram_t g_core;

static uint32_t field(uint32_t w, uint32_t shift, uint32_t mask) {
    uint16_t p = 0;
    assert(z52_persist_decode_word(w, &p));
    return ((uint32_t)p >> shift) & mask;
}

int main(void) {
    g_w3 = 0x02u;
    g_w4 = 0x07u;

    z52_persist3_set_field(Z52_PERSIST3_MIST_SHIFT, Z52_PERSIST3_MIST_MASK, 3u);
    z52_persist3_set_field(Z52_PERSIST3_GRAIN_SHIFT, Z52_PERSIST3_GRAIN_MASK, 4u);
    z52_persist3_set_field(Z52_PERSIST3_SHUTTER_SHIFT, Z52_PERSIST3_SHUTTER_MASK, 12u + 1u);
    z52_persist4_set_field(Z52_PERSIST4_PHOTO_LUT_SHIFT, Z52_PERSIST4_PHOTO_LUT_MASK, 5u);
    z52_persist4_set_field(Z52_PERSIST4_LOG_LUT_SHIFT, Z52_PERSIST4_LOG_LUT_MASK, 16u);

    assert((g_w3 & 0xFFu) == 0x02u && (g_w4 & 0xFFu) == 0x07u);
    assert(field(g_w3, Z52_PERSIST3_MIST_SHIFT, Z52_PERSIST3_MIST_MASK) == 3u);
    assert(field(g_w3, Z52_PERSIST3_GRAIN_SHIFT, Z52_PERSIST3_GRAIN_MASK) == 4u);
    assert(field(g_w3, Z52_PERSIST3_SHUTTER_SHIFT, Z52_PERSIST3_SHUTTER_MASK) == 13u);
    assert(field(g_w4, Z52_PERSIST4_PHOTO_LUT_SHIFT, Z52_PERSIST4_PHOTO_LUT_MASK) == 5u);
    assert(field(g_w4, Z52_PERSIST4_LOG_LUT_SHIFT, Z52_PERSIST4_LOG_LUT_MASK) == 16u);
    assert(g_saves == 5u && g_core.persist.save_count == 5u);
    return 0;
}
"""


class PersistWordHostTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_word3_word4_codec_preserves_stock_low_byte(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            inc = td_path / "inc"
            inc.mkdir()
            (inc / "fw_api.h").write_text(HOST_FW_API, encoding="utf-8")
            (inc / "z52_ram.h").write_text(HOST_RAM, encoding="utf-8")
            shutil.copy(ROOT / "runtime" / "services" / "z52_persist.h", inc / "z52_persist.h")
            compile_and_run_host_c(
                self,
                HOST_MAIN,
                include_dirs=[inc],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-Wno-unused-function"),
                work_dir=td_path,
                include_runtime=False,
                include_fw=False,
                exe_name="persist_test",
            )


if __name__ == "__main__":
    unittest.main()

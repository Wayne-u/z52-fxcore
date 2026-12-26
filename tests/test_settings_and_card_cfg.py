"""Batch 6a host tests: typed settings catalog/codegen, SNOR 4-state codec, dual-copy card CFG, and Pure-RO."""
from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from features import ALL_FEATURES, PRESETS  # noqa: E402
from tests.helpers import (  # noqa: E402
    CFG_TYPE_BYTES,
    CFG_TYPE_U8,
    CFG_TYPE_U16,
    CFG_TYPE_U32,
    assert_aarch64_pure_ro,
    compile_and_run_host_c,
    decode_card_cfg,
    encode_card_cfg,
)
from z52patch.builder import RUNTIME_INCLUDE_DIRS, Feature  # noqa: E402
from z52patch.plan import plan_build  # noqa: E402
from z52patch.settings_gen import (  # noqa: E402
    SettingSpec,
    collect_and_validate_settings,
    generate_settings_header,
)
from z52patch.target import Z52_C120_PROFILE, make_mock_target_profile  # noqa: E402


class _CardTestFeature(Feature):
    name = "card_cfg_demo"
    domain = "core"
    description = "Host test feature declaring card-scoped settings"
    requires = ()

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x1001,
                key="demo.card_flag",
                c_name="demo_card_flag",
                value_type="u8",
                storage="card",
                default=1,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x1002,
                key="demo.card_label",
                c_name="demo_card_label",
                value_type="bytes",
                storage="card",
                default=b"init",
                max_len=16,
            ),
        )


class TestTypedSettingsPlanningAndValidation(unittest.TestCase):
    """Section 5.1 build-time global validation, retired key_id checks, and mock target binding."""

    def test_full_and_stripped_plans_emit_deterministic_settings(self) -> None:
        plan_full = plan_build(list(PRESETS["full"]), mode="dynamic", target=Z52_C120_PROFILE)
        plan_shuf = plan_build(list(reversed(PRESETS["full"])) + ["log", "false_color"], mode="dynamic", target=Z52_C120_PROFILE)
        self.assertEqual(plan_full.settings, plan_shuf.settings)
        self.assertEqual(len(plan_full.settings), 17)
        self.assertTrue(all(s.spec.storage == "snor" for s in plan_full.settings))
        self.assertEqual([s.spec.key_id for s in plan_full.settings], sorted(s.spec.key_id for s in plan_full.settings))
        # Release full has 0 card settings => card_cfg RAM slot is NOT allocated
        self.assertNotIn("card_cfg", plan_full.ram_slots_dict)

        plan_stripped = plan_build(["gate", "log"], mode="dynamic", target=Z52_C120_PROFILE)
        self.assertEqual([s.spec.key for s in plan_stripped.settings], ["log.mode"])
        self.assertEqual(plan_stripped.to_manifest_dict()["settings"][0]["key_id"], "0x0201")

    def test_global_snor_bit_overlap_caught_even_when_conflicting_feature_disabled(self) -> None:
        class _OverlapFeature(Feature):
            name = "overlap_disabled"
            domain = "video"

            def settings(self) -> tuple[SettingSpec, ...]:
                return (
                    SettingSpec(
                        key_id=0x0999,
                        key="overlap.bit",
                        c_name="overlap_bit",
                        value_type="u8",
                        storage="snor",
                        default=0,
                        min_val=0,
                        max_val=3,
                    ),
                )

        bad_layout = dict(Z52_C120_PROFILE.snor_key_layout)
        # Collides with false_color.mode (Word 1 bits 0..1)
        bad_layout["overlap.bit"] = {"word": 1, "shift": 1, "mask": 0x3, "encoding_version": 1}
        mock_t = make_mock_target_profile(Z52_C120_PROFILE, id="mock_overlap", snor_key_layout=bad_layout)

        all_feats = [cls() for cls in ALL_FEATURES] + [_OverlapFeature()]
        # Only enable log (both false_color and overlap_disabled are disabled!)
        active = [cls() for cls in ALL_FEATURES if cls.name == "log"]
        with self.assertRaisesRegex(ValueError, "SNOR bit overlap in Word 1 bit 1"):
            collect_and_validate_settings(active, all_features=all_feats, target=mock_t)

    def test_retired_duplicate_and_out_of_range_rejected(self) -> None:
        class _RetiredFeat(Feature):
            name = "retired_test"

            def settings(self) -> tuple[SettingSpec, ...]:
                return (
                    SettingSpec(
                        key_id=0x0001,  # retired legacy Word 1 shutter slot
                        key="retired.key",
                        c_name="retired_key",
                        value_type="u8",
                        storage="card",
                        default=0,
                        min_val=0,
                        max_val=1,
                    ),
                )

        with self.assertRaisesRegex(ValueError, "retired key_id 0x0001"):
            collect_and_validate_settings([_RetiredFeat()], all_features=[_RetiredFeat()], target=Z52_C120_PROFILE)

        class _DupIdFeat(Feature):
            name = "dup_id_test"

            def settings(self) -> tuple[SettingSpec, ...]:
                return (
                    SettingSpec(
                        key_id=0x0101,  # collides with false_color.mode
                        key="dup.id",
                        c_name="dup_id",
                        value_type="u8",
                        storage="card",
                        default=0,
                        min_val=0,
                        max_val=1,
                    ),
                )

        with self.assertRaisesRegex(ValueError, "Duplicate setting key_id 0x0101"):
            collect_and_validate_settings(
                [_DupIdFeat()],
                all_features=[cls() for cls in ALL_FEATURES] + [_DupIdFeat()],
                target=Z52_C120_PROFILE,
            )

        with self.assertRaisesRegex(ValueError, "outside"):
            SettingSpec(key_id=0x2000, key="bad.def", c_name="bad_def", value_type="u8", storage="card", default=5, min_val=0, max_val=3)

        with self.assertRaisesRegex(ValueError, "cannot store 'bytes' in SNOR"):
            SettingSpec(key_id=0x2001, key="bad.bytes", c_name="bad_bytes", value_type="bytes", storage="snor", default=b"a", max_len=4)

        for kwargs in (
            {"min_val": True, "max_val": 3, "default": 1},
            {"min_val": 0, "max_val": True, "default": 0},
            {"min_val": 0, "max_val": 3, "default": 0, "encoding_version": True},
            {"min_val": 0, "max_val": 3, "default": 0, "snor_bias": True},
            {"min_val": 0, "max_val": 3, "default": 0, "max_len": True},
        ):
            with self.assertRaises(ValueError):
                SettingSpec(key_id=0x2002, key="bad.bool", c_name="bad_bool", value_type="u8", storage="snor", **kwargs)

    def test_mock_target_remaps_snor_binding_and_card_plan_allocates_ram(self) -> None:
        # Remap false_color.mode to Word 2 shift 0 with distinct magic 0xC000
        new_words = {k: dict(v) for k, v in Z52_C120_PROFILE.snor_words.items()}
        new_words[2]["magic"] = 0xC000
        new_layout = {k: dict(v) for k, v in Z52_C120_PROFILE.snor_key_layout.items()}
        new_layout["false_color.mode"] = {"word": 2, "shift": 0, "mask": 0x3, "encoding_version": 1}
        mock_t = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="mock_snor_remap",
            snor_words=new_words,
            snor_key_layout=new_layout,
        )
        fc = next(cls() for cls in ALL_FEATURES if cls.name == "false_color")
        resolved = collect_and_validate_settings([fc], all_features=[fc], target=mock_t)
        self.assertEqual(resolved[0].snor_word, 2)
        self.assertEqual(resolved[0].snor_magic, 0xC000)

        # Plan with a card setting reserves card_cfg RAM slot and links z52_card_cfg.c
        card_plan = plan_build([_CardTestFeature()], mode="static", target=mock_t)
        self.assertIn("card_cfg", card_plan.ram_slots_dict)
        self.assertTrue(any(s.path.name == "z52_card_cfg.c" for s in card_plan.sources))
        self.assertTrue(any(s.path.name == "z52_settings.c" for s in card_plan.sources))

        # Mock target omitting snor_settings skips disabled SNOR features cleanly
        no_snor_caps = frozenset(c for c in Z52_C120_PROFILE.capabilities if c != "snor_settings")
        no_snor_t = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="mock_no_snor",
            capabilities=no_snor_caps,
            snor_words={},
            snor_key_layout={},
        )
        card_only = collect_and_validate_settings([_CardTestFeature()], all_features=[fc, _CardTestFeature()], target=no_snor_t)
        self.assertEqual(len(card_only), 2)

        # Compiled C verification of generated storage="card" accessors (including bytes default & max_len)
        if shutil.which("clang"):
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                inc = td_p / "inc"
                inc.mkdir()
                (inc / "fw_api.h").write_text(
                    "#ifndef Z52_FW_API_H\n#define Z52_FW_API_H\n#include <stdint.h>\n"
                    "#define FW_PERSIST_WORD_VA  0ULL\n#define FW_PERSIST_WORD2_VA 0ULL\n"
                    "static inline void fw_save_settings(void){}\n#endif\n",
                    encoding="utf-8",
                )
                (inc / "z52_ram.h").write_text(
                    "#ifndef Z52_RAM_H\n#define Z52_RAM_H\n#include \"fw_api.h\"\n"
                    "typedef struct { uint32_t valid; uint32_t last_payload; uint32_t save_count; uint32_t reserved[5]; } z52_persist_state_t;\n"
                    "typedef struct { z52_persist_state_t persist; } z52_core_ram_t;\n"
                    "extern z52_core_ram_t g_core;\n"
                    "static inline volatile z52_core_ram_t *z52_core_ram(void){return &g_core;}\n#endif\n",
                    encoding="utf-8",
                )
                generate_settings_header(card_plan.settings, inc / "z52_settings_gen.h")
                harness = td_p / "card_acc.c"
                harness.write_text(
                    r"""
#include <assert.h>
#include <string.h>
#include "z52_settings_gen.h"

z52_core_ram_t g_core;
static uint32_t m_gen(void *u, char d) { (void)d; (void)u; return 1u; }
static int m_rec(void *u) { (void)u; return 0; }
static int32_t m_dir(void *u, char d, uint32_t g, const char *p) { (void)d; (void)g; (void)p; (void)u; return 0; }
static int32_t m_rd(void *u, char d, uint32_t g, const char *p, void *b, uint32_t c, uint32_t *o) {
    (void)d; (void)g; (void)p; (void)b; (void)c; (void)u; if (o) *o = 0u; return -3; /* file missing */
}
static int32_t m_wr(void *u, char d, uint32_t g, const char *p, const void *b, uint32_t l) {
    (void)d; (void)g; (void)p; (void)b; (void)l; (void)u; return 0;
}

int main(void) {
    z52_card_cfg_io_t io = {m_gen, m_rec, m_dir, m_rd, m_wr, NULL};
    z52_card_cfg_ctx_t ctx;
    assert(z52_card_cfg_load(&ctx, 'A', 1u, &io) == Z52_CARD_CFG_OK);

    /* Missing key returns declared default for both u8 and bytes */
    assert(z52_setting_get_demo_card_flag(&ctx) == 1u);
    uint8_t buf[32]; uint32_t olen = 0u;
    assert(z52_setting_get_demo_card_label(&ctx, buf, sizeof(buf), &olen) == Z52_CARD_CFG_OK);
    assert(olen == 4u && memcmp(buf, "init", 4u) == 0);
    /* Too-small cap for default returns ERR_NO_SPACE */
    assert(z52_setting_get_demo_card_label(&ctx, buf, 2u, &olen) == Z52_CARD_CFG_ERR_NO_SPACE && olen == 4u);

    /* Range and max_len checks on set */
    assert(z52_setting_set_demo_card_flag(&ctx, 4u) == Z52_CARD_CFG_ERR_ARG);
    assert(z52_setting_set_demo_card_flag(&ctx, 2u) == Z52_CARD_CFG_OK);
    assert(z52_setting_get_demo_card_flag(&ctx) == 2u);
    uint8_t too_big[20]; memset(too_big, 'X', sizeof(too_big));
    assert(z52_setting_set_demo_card_label(&ctx, too_big, 17u) == Z52_CARD_CFG_ERR_ARG);
    assert(z52_setting_set_demo_card_label(&ctx, "hello", 5u) == Z52_CARD_CFG_OK);
    assert(z52_setting_get_demo_card_label(&ctx, buf, sizeof(buf), &olen) == Z52_CARD_CFG_OK);
    assert(olen == 5u && memcmp(buf, "hello", 5u) == 0);

    /* Oversized raw record stored directly in TLV falls back to declared default on typed read */
    assert(z52_card_cfg_set_bytes(&ctx, Z52_SET_ID_DEMO_CARD_LABEL, too_big, 20u) == Z52_CARD_CFG_OK);
    assert(z52_setting_get_demo_card_label(&ctx, buf, sizeof(buf), &olen) == Z52_CARD_CFG_OK);
    assert(olen == 4u && memcmp(buf, "init", 4u) == 0);
    return 0;
}
""",
                    encoding="utf-8",
                )
                compile_and_run_host_c(
                    self,
                    [ROOT / "runtime" / "services" / "z52_crc32.c", ROOT / "runtime" / "services" / "z52_card_cfg.c", harness],
                    include_dirs=[inc, ROOT / "runtime" / "services", ROOT / "runtime" / "core"],
                    extra_flags=("-Wall", "-Wextra", "-Werror", "-DZ52_CARD_CFG_HOST_STANDALONE=1"),
                    work_dir=td_p,
                    include_runtime=False,
                    include_fw=False,
                    exe_name="card_acc",
                )


class TestTypedSettingsAndCardCfgHostC(unittest.TestCase):
    """Compile and execute real runtime/services/z52_settings.c and z52_card_cfg.c on host."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_snor_4state_typed_accessors_isolation_and_bias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            inc = td_path / "inc"
            inc.mkdir()
            (inc / "fw_api.h").write_text(
                """
#ifndef Z52_FW_API_H
#define Z52_FW_API_H
#include <stdint.h>
extern uint32_t g_w1, g_w2, g_w3, g_w4, g_saves;
#define FW_PERSIST_WORD_VA  ((uint64_t)(uintptr_t)&g_w1)
#define FW_PERSIST_WORD2_VA ((uint64_t)(uintptr_t)&g_w2)
#define FW_PERSIST_WORD3_VA ((uint64_t)(uintptr_t)&g_w3)
#define FW_PERSIST_WORD4_VA ((uint64_t)(uintptr_t)&g_w4)
static inline void fw_save_settings(void) { g_saves++; }
#endif
""",
                encoding="utf-8",
            )
            (inc / "z52_ram.h").write_text(
                """
#ifndef Z52_RAM_H
#define Z52_RAM_H
#include "fw_api.h"
typedef struct { uint32_t valid; uint32_t last_payload; uint32_t save_count; uint32_t reserved[5]; } z52_persist_state_t;
typedef struct { z52_persist_state_t persist; } z52_core_ram_t;
extern z52_core_ram_t g_core;
static inline volatile z52_core_ram_t *z52_core_ram(void) { return &g_core; }
#endif
""",
                encoding="utf-8",
            )
            plan = plan_build(list(PRESETS["full"]), mode="dynamic", target=Z52_C120_PROFILE)
            generate_settings_header(plan.settings, inc / "z52_settings_gen.h")

            harness = td_path / "test_settings_main.c"
            harness.write_text(
                r"""
#include <assert.h>
#include <stdint.h>
#include "z52_settings.h"

uint32_t g_w1, g_w2, g_w3, g_w4, g_saves;
z52_core_ram_t g_core;

int main(void) {
    /* 1. Factory EMPTY returns default and preserves low byte */
    g_w1 = 0x0000005Au;
    g_w2 = 0x0000007Eu;
    g_w3 = 0x00000022u;
    g_w4 = 0x00000033u;
    uint32_t v = 99u;
    assert(z52_setting_read_false_color_mode(&v) == Z52_SETTING_STATUS_EMPTY && v == 0u);
    assert(z52_setting_read_shutter_sound_mode(&v) == Z52_SETTING_STATUS_EMPTY && v == 0u);
    assert(z52_settings_find(Z52_SET_ID_FALSE_COLOR_MODE) != 0);
    assert(z52_settings_find(0x9999u) == 0);

    /* 2. Unknown format magic (0xC000 / 0x6000) returns default & NEVER auto-clears SNOR */
    uint32_t w_c000 = z52_snor_encode_ex(0x5Au, (uint16_t)(2u << 8u), 0xC000u);
    g_w1 = w_c000;
    assert(z52_setting_read_log_mode(&v) == Z52_SETTING_STATUS_UNKNOWN_FORMAT && v == 0u);
    assert(g_w1 == w_c000); /* Untouched! */
    assert(g_saves == 0u);

    uint32_t w_6000 = z52_snor_encode_ex(0x5Au, (uint16_t)1u, 0x6000u);
    g_w1 = w_6000;
    assert(z52_setting_read_false_color_mode(&v) == Z52_SETTING_STATUS_UNKNOWN_FORMAT && v == 0u);
    assert(g_w1 == w_6000);

    /* 3. Corrupt CRC returns default & NEVER auto-clears */
    uint32_t w_valid = z52_snor_encode_ex(0x5Au, (uint16_t)(1u << 8u), 0xA000u);
    g_w1 = w_valid ^ (1u << 24u);
    assert(z52_setting_read_log_mode(&v) == Z52_SETTING_STATUS_CORRUPT && v == 0u);
    assert(g_w1 == (w_valid ^ (1u << 24u)));

    /* 4. Multi-field same-word isolation & stock low byte preservation */
    g_w1 = 0x000000C3u;
    assert(z52_setting_set_false_color_mode(2u) == 1);
    assert(z52_setting_set_log_mode(1u) == 1);
    assert(z52_setting_set_nraw_opengate_quality(3u) == 1);
    assert(z52_setting_set_nraw_opengate_format(2u) == 1);
    assert((g_w1 & 0xFFu) == 0xC3u);
    assert(z52_setting_get_false_color_mode() == 2u);
    assert(z52_setting_get_log_mode() == 1u);
    assert(z52_setting_get_nraw_opengate_quality() == 3u);
    assert(z52_setting_get_nraw_opengate_format() == 2u);

    /* Out-of-range write rejected with 0 saves */
    uint32_t saves_before = g_saves;
    assert(z52_setting_set_false_color_mode(3u) == 0);
    assert(g_saves == saves_before);
    assert(z52_setting_get_false_color_mode() == 2u);

    /* 5. Word 3 shutter_sound bias (0 = UNSET; 1..17 => 0..16) + mist/grain/strength isolation */
    assert(z52_setting_set_photo_fx_mist(4u) == 1);
    assert(z52_setting_read_shutter_sound_mode(&v) == Z52_SETTING_STATUS_UNSET && v == 0u);
    assert(z52_setting_set_shutter_sound_mode(0u) == 1); /* Stock explicitly saved as raw 1 */
    assert(z52_setting_read_shutter_sound_mode(&v) == Z52_SETTING_STATUS_VALID && v == 0u);
    assert(z52_setting_set_shutter_sound_mode(16u) == 1);
    assert(z52_setting_read_shutter_sound_mode(&v) == Z52_SETTING_STATUS_VALID && v == 16u);
    assert(z52_setting_get_photo_fx_mist() == 4u);
    assert((g_w3 & 0xFFu) == 0x22u);

    /* 6. N-RAW Word 2 stage + Word 1 single flush */
    int dirty = 0;
    saves_before = g_saves;
    assert(z52_setting_try_stage_nraw_opengate_restore_tag(0x1Bu, &dirty) == 1 && dirty == 1);
    assert(g_saves == saves_before); /* Stage does NOT flush yet */
    assert(z52_setting_try_flush_nraw_opengate_format(3u, dirty) == 1);
    assert(g_saves == saves_before + 1u); /* Exactly 1 flush */
    assert(z52_setting_get_nraw_opengate_format() == 3u);
    assert(z52_setting_get_nraw_opengate_restore_tag() == 0x1Bu);
    assert((g_w2 & 0xFFu) == 0x7Eu);

    /* 7. Word 4 multi-field isolation (photo_lut + log_lut + live_photo) & stock low byte */
    assert(z52_setting_set_photo_lut_slot(5u) == 1);
    assert(z52_setting_set_log_lut_slot(16u) == 1);
    assert(z52_setting_set_live_photo_mode(3u) == 1);
    assert(z52_setting_get_photo_lut_slot() == 5u);
    assert(z52_setting_get_log_lut_slot() == 16u);
    assert(z52_setting_get_live_photo_mode() == 3u);
    assert((g_w4 & 0xFFu) == 0x33u);
    return 0;
}
""",
                encoding="utf-8",
            )
            compile_and_run_host_c(
                self,
                [
                    ROOT / "runtime" / "services" / "z52_persist.c",
                    ROOT / "runtime" / "services" / "z52_settings.c",
                    harness,
                ],
                include_dirs=[inc, ROOT / "runtime" / "services"],
                work_dir=td_path,
                include_runtime=False,
                include_fw=False,
                exe_name="test_settings",
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_dual_copy_card_cfg_protocol_and_fixture_interop(self) -> None:
        """Full dual-card writable stub test covering all Section 5.2 failure modes + Python fixture interop."""
        # Build Python fixture samples for C to decode & verify
        py_sample_seq1 = encode_card_cfg(
            {
                0x0101: (CFG_TYPE_U8, b"\x02"),
                0x0202: (CFG_TYPE_U16, struct.pack("<H", 0x1234)),
                0x0303: (CFG_TYPE_U32, struct.pack("<I", 0xCAFEBABE)),
                0x0404: (CFG_TYPE_BYTES, b"unknown_disabled_key"),
            },
            seq=0xFFFFFFFF,
        )
        py_sample_ver2 = encode_card_cfg({0x0101: (CFG_TYPE_U8, b"\x01")}, seq=5, format_version=2)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            (td_path / "py_seq_max.bin").write_bytes(py_sample_seq1)
            (td_path / "py_ver2.bin").write_bytes(py_sample_ver2)
            c_out_bin = td_path / "c_written_cfg.bin"

            harness = td_path / "test_card_cfg_main.c"
            harness.write_text(
                r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "z52_card_cfg.h"

typedef struct mock_slot {
    uint32_t mount_gen;
    int      exists[2];
    uint8_t  data[2][Z52_CARD_CFG_MAX_FILE];
    uint32_t len[2];
    uint32_t write_calls;
} mock_slot_t;

typedef struct mock_fs {
    mock_slot_t slots[2]; /* 0='A', 1='B' */
    int recording;
    int fail_next_write_rc;
    int corrupt_next_write_on_disk;
    int swap_mount_mid_write;
    int rec_start_mid_write;
} mock_fs_t;

static int drv_idx(char d) {
    if (d == 'A' || d == 'a') return 0;
    if (d == 'B' || d == 'b') return 1;
    return -1;
}

static int path_slot(const char *p) {
    if (strcmp(p, "Z52\\CFG0.BIN") == 0) return 0;
    if (strcmp(p, "Z52\\CFG1.BIN") == 0) return 1;
    return -1;
}

static uint32_t m_mount_gen(void *u, char d) {
    mock_fs_t *fs = (mock_fs_t *)u;
    int idx = drv_idx(d);
    return (idx >= 0) ? fs->slots[idx].mount_gen : 0u;
}

static int m_is_rec(void *u) {
    return ((mock_fs_t *)u)->recording;
}

static int32_t m_ensure_dir(void *u, char d, uint32_t gen, const char *dir) {
    (void)dir;
    if ((gen & 1u) == 0u || m_mount_gen(u, d) != gen) return -8;
    return 0;
}

static int32_t m_read_gen(
    void *u, char d, uint32_t gen, const char *path, void *dst, uint32_t max_len, uint32_t *out_len) {
    mock_fs_t *fs = (mock_fs_t *)u;
    int idx = drv_idx(d);
    int s = path_slot(path);
    *out_len = 0u;
    if (idx < 0 || s < 0) return -1;
    if ((gen & 1u) == 0u || fs->slots[idx].mount_gen != gen) return -8;
    if (!fs->slots[idx].exists[s]) return -3;
    if (fs->slots[idx].len[s] > max_len) return -5;
    memcpy(dst, fs->slots[idx].data[s], fs->slots[idx].len[s]);
    *out_len = fs->slots[idx].len[s];
    return 0;
}

static int32_t m_write_gen(
    void *u, char d, uint32_t gen, const char *path, const void *src, uint32_t len) {
    mock_fs_t *fs = (mock_fs_t *)u;
    int idx = drv_idx(d);
    int s = path_slot(path);
    if (idx < 0 || s < 0) return -1;
    if (fs->recording) return -8;
    if ((gen & 1u) == 0u || fs->slots[idx].mount_gen != gen) return -8;
    fs->slots[idx].write_calls++;
    if (fs->rec_start_mid_write) {
        fs->rec_start_mid_write = 0;
        fs->recording = 1;
        return -8; /* Simulates z52_fs_write_file_gen returning STALE_MOUNT on recording race */
    }
    if (fs->fail_next_write_rc != 0) {
        int rc = fs->fail_next_write_rc;
        fs->fail_next_write_rc = 0;
        /* Simulate partial/short write leaving truncated garbage in target slot */
        if (len > 8u) {
            memcpy(fs->slots[idx].data[s], src, 8u);
            fs->slots[idx].len[s] = 8u;
            fs->slots[idx].exists[s] = 1;
        }
        return rc;
    }
    memcpy(fs->slots[idx].data[s], src, len);
    fs->slots[idx].len[s] = len;
    fs->slots[idx].exists[s] = 1;
    if (fs->corrupt_next_write_on_disk) {
        fs->corrupt_next_write_on_disk = 0;
        fs->slots[idx].data[s][len - 1u] ^= 0xFFu;
    }
    if (fs->swap_mount_mid_write) {
        fs->swap_mount_mid_write = 0;
        fs->slots[idx].mount_gen += 2u;
    }
    return 0;
}

static uint32_t read_host_file(const char *path, uint8_t *buf, uint32_t cap) {
    FILE *f = fopen(path, "rb");
    assert(f != NULL);
    size_t n = fread(buf, 1, cap, f);
    fclose(f);
    return (uint32_t)n;
}

int main(int argc, char **argv) {
    assert(argc == 4);
    mock_fs_t fs;
    memset(&fs, 0, sizeof(fs));
    fs.slots[0].mount_gen = 1u; /* Card A online */
    fs.slots[1].mount_gen = 1u; /* Card B online */

    z52_card_cfg_io_t io = {m_mount_gen, m_is_rec, m_ensure_dir, m_read_gen, m_write_gen, &fs};
    z52_card_cfg_ctx_t ctx;

    /* 1. Empty card: commit with no dirty changes creates ZERO files */
    assert(z52_card_cfg_load(&ctx, 'A', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_EMPTY);
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_OK);
    assert(fs.slots[0].write_calls == 0u && !fs.slots[0].exists[0] && !fs.slots[0].exists[1]);

    /* 2. Load Python tests.helpers sample (seq=0xFFFFFFFF), update key 0x0101, commit wraps to seq=0 on slot 1 */
    fs.slots[0].len[0] = read_host_file(argv[1], fs.slots[0].data[0], Z52_CARD_CFG_MAX_FILE);
    fs.slots[0].exists[0] = 1;
    assert(z52_card_cfg_load(&ctx, 'A', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_OK_SINGLE_COPY);
    assert(ctx.active_slot == 0u && ctx.active_seq == 0xFFFFFFFFu);

    uint8_t u8v = 0u; uint16_t u16v = 0u; uint32_t u32v = 0u; char bbuf[32]; uint32_t blen = 0u;
    assert(z52_card_cfg_get_u8(&ctx, 0x0101u, &u8v) == Z52_CARD_CFG_OK && u8v == 2u);
    assert(z52_card_cfg_get_u16(&ctx, 0x0202u, &u16v) == Z52_CARD_CFG_OK && u16v == 0x1234u);
    assert(z52_card_cfg_get_u32(&ctx, 0x0303u, &u32v) == Z52_CARD_CFG_OK && u32v == 0xCAFEBABEu);
    assert(z52_card_cfg_get_bytes(&ctx, 0x0404u, bbuf, sizeof(bbuf), &blen) == Z52_CARD_CFG_OK);
    assert(blen == 20u && memcmp(bbuf, "unknown_disabled_key", 20u) == 0);

    /* Update key 0x0101 while preserving unknown key 0x0404 */
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 9u) == Z52_CARD_CFG_OK);
    assert(ctx.dirty == 1u);
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_OK);
    assert(ctx.active_slot == 1u && ctx.active_seq == 0u && ctx.dirty == 0u);
    assert(fs.slots[0].exists[1]);
    /* Card B untouched! */
    assert(fs.slots[1].write_calls == 0u && !fs.slots[1].exists[0] && !fs.slots[1].exists[1]);

    /* Dump C-written CFG1.BIN for Python tests.helpers.decode_card_cfg cross-check */
    FILE *outf = fopen(argv[3], "wb");
    assert(outf != NULL);
    assert(fwrite(fs.slots[0].data[1], 1, fs.slots[0].len[1], outf) == fs.slots[0].len[1]);
    fclose(outf);

    /* Reload Card A: wraps 0xFFFFFFFF -> 0x00000000, selects slot 1 (seq=0 > 0xFFFFFFFF)! */
    assert(z52_card_cfg_load(&ctx, 'A', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_OK && ctx.active_slot == 1u && ctx.active_seq == 0u);
    assert(z52_card_cfg_get_u8(&ctx, 0x0101u, &u8v) == Z52_CARD_CFG_OK && u8v == 9u);
    assert(z52_card_cfg_get_bytes(&ctx, 0x0404u, bbuf, sizeof(bbuf), &blen) == Z52_CARD_CFG_OK && blen == 20u);

    /* 3. Short write failure preserves previous valid copy (slot 1) and keeps dirty=1 */
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 11u) == Z52_CARD_CFG_OK);
    fs.fail_next_write_rc = -7;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_IO);
    assert(ctx.dirty == 1u && ctx.active_slot == 1u && ctx.active_seq == 0u);

    /* Readback corruption fails verify and preserves slot 1 */
    fs.corrupt_next_write_on_disk = 1;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_VERIFY);
    assert(ctx.dirty == 1u && ctx.active_slot == 1u && ctx.active_seq == 0u);

    /* Recording pauses commit without losing dirty or session */
    fs.recording = 1;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_RECORDING);
    assert(ctx.dirty == 1u && ctx.active_slot == 1u);
    fs.recording = 0;

    /* Recording starting mid-commit (wrc == -8 on same mount_gen) MUST pause without invalidating mount */
    fs.rec_start_mid_write = 1;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_RECORDING);
    assert(ctx.dirty == 1u && ctx.allow_overwrite == 1u && ctx.status != Z52_CARD_CFG_ST_STALE_MOUNT);
    fs.recording = 0;

    /* Retry commit now succeeds onto slot 0 (seq=1) */
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_OK);
    assert(ctx.active_slot == 0u && ctx.active_seq == 1u && ctx.dirty == 0u);

    /* Mid-write card swap before readback verify -> STALE_MOUNT, dirty dropped */
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 15u) == Z52_CARD_CFG_OK);
    fs.swap_mount_mid_write = 1;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_STALE_MOUNT);
    assert(ctx.dirty == 0u && ctx.stale_drops == 1u && ctx.status == Z52_CARD_CFG_ST_STALE_MOUNT);

    /* Rebind Card A at new mount_gen=3 for pre-commit swap test */
    assert(z52_card_cfg_load(&ctx, 'A', 3u, &io) == Z52_CARD_CFG_OK);

    /* 4. Same-slot hot eject + card swap invalidates stale dirty data & NEVER writes to new card */
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 77u) == Z52_CARD_CFG_OK);
    assert(ctx.dirty == 1u);
    fs.slots[0].mount_gen = 4u; /* ejected */
    fs.slots[0].mount_gen = 5u; /* new card inserted in slot A */
    uint32_t writes_before_swap = fs.slots[0].write_calls;
    assert(z52_card_cfg_commit(&ctx, &io) == Z52_CARD_CFG_ERR_STALE_MOUNT);
    assert(fs.slots[0].write_calls == writes_before_swap);
    assert(ctx.dirty == 0u && ctx.stale_drops == 2u && ctx.status == Z52_CARD_CFG_ST_STALE_MOUNT);

    /* 4b. Malformed TLV payload validation: rejected by BOTH encode_copy and decode_copy (even with valid CRC32) */
    {
        uint8_t bad_tlv[5] = {0x00u, 0x00u, Z52_CARD_CFG_TYPE_U8, 1u, 0x42u};
        uint8_t bad_len[5] = {0x05u, 0x00u, Z52_CARD_CFG_TYPE_U16, 1u, 0x42u};
        uint8_t bad_dup[10] = {
            0x05u, 0x00u, Z52_CARD_CFG_TYPE_U8, 1u, 0x11u,
            0x05u, 0x00u, Z52_CARD_CFG_TYPE_U8, 1u, 0x22u,
        };
        const uint8_t *cases[3] = {bad_tlv, bad_len, bad_dup};
        const uint32_t lens[3] = {sizeof(bad_tlv), sizeof(bad_len), sizeof(bad_dup)};
        for (uint32_t ci = 0u; ci < 3u; ci++) {
            uint8_t raw[48];
            uint32_t raw_len = 0u;
            assert(z52_card_cfg_encode_copy(7u + ci, cases[ci], lens[ci], raw, sizeof(raw), &raw_len) != Z52_CARD_CFG_OK);
            /* Hand-craft a valid-CRC32 copy to prove decode_copy independently rejects malformed TLV */
            raw[0] = 'Z'; raw[1] = '5'; raw[2] = 'C'; raw[3] = 'F';
            raw[4] = 1u; raw[5] = 0u; /* format_version = 1 */
            raw[6] = (uint8_t)(lens[ci] & 0xFFu); raw[7] = (uint8_t)((lens[ci] >> 8) & 0xFFu);
            uint32_t seq = 7u + ci;
            raw[8] = (uint8_t)(seq & 0xFFu); raw[9] = (uint8_t)((seq >> 8) & 0xFFu);
            raw[10] = (uint8_t)((seq >> 16) & 0xFFu); raw[11] = (uint8_t)((seq >> 24) & 0xFFu);
            uint32_t crc = z52_card_cfg_crc32(raw, cases[ci], lens[ci]);
            raw[12] = (uint8_t)(crc & 0xFFu); raw[13] = (uint8_t)((crc >> 8) & 0xFFu);
            raw[14] = (uint8_t)((crc >> 16) & 0xFFu); raw[15] = (uint8_t)((crc >> 24) & 0xFFu);
            memcpy(raw + 16u, cases[ci], lens[ci]);
            assert(z52_card_cfg_decode_copy(raw, 16u + lens[ci], NULL, NULL, NULL) == Z52_CARD_CFG_COPY_CORRUPT);
        }
    }

    /* 4c. Payload overflow (> 512 B) returns Z52_CARD_CFG_ERR_NO_SPACE cleanly */
    {
        assert(z52_card_cfg_load(&ctx, 'A', 5u, &io) == Z52_CARD_CFG_OK);
        uint8_t big[200];
        memset(big, 0x5Au, sizeof(big));
        assert(z52_card_cfg_set_bytes(&ctx, 0x2001u, big, 200u) == Z52_CARD_CFG_OK);
        assert(z52_card_cfg_set_bytes(&ctx, 0x2002u, big, 200u) == Z52_CARD_CFG_OK);
        assert(z52_card_cfg_set_bytes(&ctx, 0x2003u, big, 200u) == Z52_CARD_CFG_ERR_NO_SPACE);
    }

    /* 5. Unsupported format_version=2 (valid CRC) locks out overwrite on Card B */
    fs.slots[1].len[0] = read_host_file(argv[2], fs.slots[1].data[0], Z52_CARD_CFG_MAX_FILE);
    fs.slots[1].exists[0] = 1;
    assert(z52_card_cfg_load(&ctx, 'B', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_UNSUPPORTED && ctx.allow_overwrite == 0u);
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 5u) == Z52_CARD_CFG_ERR_LOCKED);
    assert(fs.slots[1].write_calls == 0u);

    /* 6. Torn write with ver=2 AND bad CRC is classified CORRUPT (not UNSUPPORTED), so valid sibling wins! */
    fs.slots[1].data[0][fs.slots[1].len[0] - 1u] ^= 0x01u;
    memcpy(fs.slots[1].data[1], fs.slots[0].data[0], fs.slots[0].len[0]);
    fs.slots[1].len[1] = fs.slots[0].len[0];
    fs.slots[1].exists[1] = 1;
    assert(z52_card_cfg_load(&ctx, 'B', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_OK_SINGLE_COPY && ctx.active_slot == 1u);

    /* 7. Both copies corrupt -> ALL_CORRUPT, defaults used, overwrite locked out */
    fs.slots[1].data[1][0] ^= 0xFFu;
    assert(z52_card_cfg_load(&ctx, 'B', 1u, &io) == Z52_CARD_CFG_OK);
    assert(ctx.status == Z52_CARD_CFG_ST_ALL_CORRUPT && ctx.allow_overwrite == 0u);
    assert(z52_card_cfg_set_u8(&ctx, 0x0101u, 3u) == Z52_CARD_CFG_ERR_LOCKED);
    return 0;
}
""",
                encoding="utf-8",
            )
            compile_and_run_host_c(
                self,
                [ROOT / "runtime" / "services" / "z52_crc32.c", ROOT / "runtime" / "services" / "z52_card_cfg.c", harness],
                include_dirs=[ROOT / "runtime" / "services"],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-DZ52_CARD_CFG_HOST_STANDALONE=1"),
                work_dir=td_path,
                run_args=[str(td_path / "py_seq_max.bin"), str(td_path / "py_ver2.bin"), str(c_out_bin)],
                include_runtime=False,
                include_fw=False,
                exe_name="test_card_cfg",
            )

            # Cross-verify C-encoded file with Batch 0 Python reference decoder!
            status, doc = decode_card_cfg(c_out_bin.read_bytes())
            self.assertEqual(status, "VALID")
            assert doc is not None
            self.assertEqual(doc["seq"], 0)
            self.assertEqual(doc["entries"][0x0101], (CFG_TYPE_U8, b"\x09"))
            self.assertEqual(doc["entries"][0x0404], (CFG_TYPE_BYTES, b"unknown_disabled_key"))

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro_and_zero_libc_on_batch6a_runtime_modules(self) -> None:
        """All 3 new Batch 6a C modules must compile to Pure-RO AArch64 .o with 0 data/bss/rel.ro and 0 libc."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            gen_dir = td_path / "gen"
            gen_dir.mkdir()
            plan = plan_build(list(PRESETS["full"]), mode="dynamic", target=Z52_C120_PROFILE)
            generate_settings_header(plan.settings, gen_dir / "z52_settings_gen.h")

            inc_dirs = [gen_dir, *RUNTIME_INCLUDE_DIRS, ROOT / "firmware" / "z52_c120"]
            targets = (
                ROOT / "runtime" / "services" / "z52_crc32.c",
                ROOT / "runtime" / "services" / "z52_settings.c",
                ROOT / "runtime" / "services" / "z52_card_cfg.c",
                ROOT / "runtime" / "ui" / "z52_view_stack.c",
            )
            assert_aarch64_pure_ro(self, targets, include_dirs=inc_dirs)


if __name__ == "__main__":
    unittest.main()

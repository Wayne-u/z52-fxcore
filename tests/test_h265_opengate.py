"""Host and build-contract tests for Z5 II H.265 3:2 OpenGate."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS
from features.video.h265_opengate.feature import H265OpengateFeature
from firmware.z52_c120.settings_catalog import SNOR_KEY_LAYOUT
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c, prepare_target_gen_dir
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.image import ROOT
from z52patch.plan import plan_build
from z52patch.settings_gen import generate_settings_header
from z52patch.slots import (
    compute_before_only_mask,
    compute_slot_valid_mask,
    slots_for_profile,
)

FW_DIR = ROOT / "firmware" / "z52_c120"
FEAT_DIR = ROOT / "features" / "video" / "h265_opengate"

C_SOURCES = (
    FEAT_DIR / "h265_opengate.c",
    FEAT_DIR / "h265_hooks.c",
)


class TestH265OpengateFeature(unittest.TestCase):
    def test_metadata_and_hooks(self) -> None:
        feat = H265OpengateFeature()

        self.assertEqual(feat.name, "h265_opengate")
        self.assertEqual(feat.domain, "video")
        self.assertTrue(feat.debug_only)
        self.assertEqual(feat.ram_bytes, 512)

        settings = feat.settings()

        self.assertEqual(len(settings), 1)
        self.assertEqual(settings[0].key, "h265_opengate.mode")
        self.assertEqual(settings[0].key_id, 0x0901)

        snor_slot = SNOR_KEY_LAYOUT["h265_opengate.mode"]

        self.assertEqual(
            (snor_slot["word"], snor_slot["shift"], snor_slot["mask"]),
            (2, 2, 0x1),
        )

        items = feat.menu_items()

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].target, "video")
        self.assertGreaterEqual(len(feat.hooks()), 60)

    def test_shared_runtime_primitives_cleanup(self) -> None:
        sources = (FEAT_DIR / "h265_opengate.h", *C_SOURCES)
        texts = []

        for path in sources:
            with self.subTest(source=path.name):
                text = path.read_text(encoding="utf-8")
                texts.append(text)
                self.assertNotIn("hv_dmb_st", text)
                self.assertNotIn("hv_cpu_slot", text)
                self.assertNotIn("FW_OG_SHOOT_MODE_VA", text)

        addrs = (FW_DIR / "z52_h265_og_addrs.h").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("FW_OG_SHOOT_MODE_VA", addrs)

        combined = "\n".join(texts)

        for primitive in (
            "z52_mem_wmb",
            "z52_rtos_cpu_id",
            "z52_cam_is_video_mode",
        ):
            with self.subTest(primitive=primitive):
                self.assertRegex(combined, rf"\b{primitive}\s*\(")

    def test_release_loader_zero_drift(self) -> None:
        release_slots = tuple(slots_for_profile("release"))
        debug_slots = tuple(slots_for_profile("debug"))

        release_ids = {slot.id for slot in release_slots}
        debug_ids = {slot.id for slot in debug_slots}

        self.assertEqual(len(release_ids), 62)
        self.assertEqual(sum(len(slot.sites) for slot in release_slots), 109)
        self.assertEqual(compute_slot_valid_mask(release_slots).bit_count(), 62)

        for sid in range(70, 78):
            with self.subTest(slot=sid):
                self.assertNotIn(sid, release_ids)
                self.assertIn(sid, debug_ids)

        rel_before_only = compute_before_only_mask(release_slots)
        dbg_before_only = compute_before_only_mask(debug_slots)
        self.assertEqual(rel_before_only & (1 << 74), 0)
        self.assertNotEqual(dbg_before_only & (1 << 74), 0)

    def test_release_rejects_debug_feature(self) -> None:
        for mode in ("static", "dynamic"):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(
                    ValueError,
                    "Release build rejects debug_only feature",
                ):
                    plan_build(
                        ["gate", "h265_opengate"],
                        mode=mode,
                        profile="release",
                    )

    def test_default_and_full_release_exclude_h265(self) -> None:
        for preset in ("default", "full"):
            with self.subTest(preset=preset):
                names = list(PRESETS[preset])

                self.assertNotIn("h265_opengate", names)

                for mode in ("static", "dynamic"):
                    plan = plan_build(
                        names,
                        mode=mode,
                        profile="release",
                    )

                    self.assertFalse(
                        any(
                            hook.fn.startswith("z52_hv_")
                            for hook in plan.hook_specs
                        )
                    )

                    self.assertNotIn(
                        "h265_opengate.mode",
                        {setting.spec.key for setting in plan.settings},
                    )

    def test_lv_apply_ordering(self) -> None:
        plan = plan_build(
            ["gate", "nraw_opengate", "h265_opengate"],
            mode="dynamic",
            profile="debug",
        )

        names = (
            "z52_hv_apply_release",
            "z52_og_apply_before",
            "z52_hv_apply_acquire",
        )

        lv_apply_hooks = [
            hook for hook in plan.hook_specs if hook.fn in names
        ]

        lv_apply_hooks.sort(key=lambda hook: hook.priority)

        self.assertEqual(
            [hook.fn for hook in lv_apply_hooks],
            list(names),
        )

        self.assertEqual(
            [hook.priority for hook in lv_apply_hooks],
            [40, 50, 60],
        )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro(self) -> None:
        plan = plan_build(
            ["gate", "h265_opengate"],
            mode="dynamic",
            profile="debug",
        )

        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)

            generate_settings_header(
                plan.settings,
                gen_dir / "z52_settings_gen.h",
            )

            assert_aarch64_pure_ro(
                self,
                list(C_SOURCES),
                include_dirs=[
                    FW_DIR,
                    FEAT_DIR,
                    gen_dir,
                    *RUNTIME_INCLUDE_DIRS,
                ],
                ram_slots={
                    "h265_opengate": (0x0A165F9000, 512),
                },
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_strict_freestanding_compilation(self) -> None:
        plan = plan_build(
            ["gate", "h265_opengate"],
            mode="dynamic",
            profile="debug",
        )

        with tempfile.TemporaryDirectory() as td:
            gen_dir = prepare_target_gen_dir(Path(td))

            generate_settings_header(
                plan.settings,
                gen_dir / "z52_settings_gen.h",
            )

            (gen_dir / "z52_ram_slots.h").write_text(
                "#ifndef Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_H265_OPENGATE_VA "
                "0x0A165F9000ULL\n"
                "#define Z52_RAM_H265_OPENGATE_SIZE 512u\n"
                "#endif\n",
                encoding="utf-8",
            )

            include_flags = []

            for directory in (
                gen_dir,
                FW_DIR,
                FEAT_DIR,
                *RUNTIME_INCLUDE_DIRS,
            ):
                include_flags.extend(["-I", str(directory)])

            for target in ("host", "aarch64-none-elf"):
                for source in C_SOURCES:
                    with self.subTest(
                        target=target,
                        source=source.name,
                    ):
                        command = ["clang"]

                        if target != "host":
                            command.extend(
                                [
                                    f"--target={target}",
                                    "-mno-outline-atomics",
                                ]
                            )

                        command.extend(
                            [
                                "-std=c11",
                                "-O2",
                                "-ffreestanding",
                                "-fno-pic",
                                "-Wall",
                                "-Wextra",
                                "-Werror",
                                *include_flags,
                                "-c",
                                str(source),
                                "-o",
                                str(
                                    gen_dir
                                    / f"{target}-{source.stem}.o"
                                ),
                            ]
                        )

                        result = subprocess.run(
                            command,
                            capture_output=True,
                            text=True,
                            check=False,
                        )

                        self.assertEqual(
                            result.returncode,
                            0,
                            result.stdout + result.stderr,
                        )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_host_c_h265_opengate_logic(self) -> None:
        harness = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/*
 * Include the real Pool constants and compile-time capacity checks.
 * Only address macros are redirected to host memory below.
 */
#include "z52_h265_og_addrs.h"

#define VA(x) ((uint64_t)(uintptr_t)(x))

/* Writable storage is confined to this host-only test harness. */
static _Alignas(64) uint8_t g_state_mem[512];

static uint32_t g_cpu;
static uint32_t g_shoot_mode;
static uint32_t g_vft;
static uint32_t g_size8;
static uint32_t g_rate8;
static uint32_t g_size10;
static uint32_t g_rate10;
static uint32_t g_img_area;
static uint32_t g_evr;
static uint32_t g_hires_zoom;
static uint32_t g_hv_mode;
static uint8_t g_hv_flag;
static uint32_t g_hv_handle;
static uint64_t g_hv_base;

static _Alignas(8) uint8_t g_rec49[0x20];
static _Alignas(8) uint8_t g_rec50[0x20];
static uint64_t g_table2_entries[0x290 / 8];
static uint64_t g_table2_ptr;
static uint64_t g_pool50_tbl[16];
static _Alignas(8) uint8_t g_pool_node[0x40];

static uint64_t g_nctg_101_ptr;
static _Alignas(8) uint8_t g_rec6[0x240];

static const uint16_t g_blk_open[8] = {
    781, 512, 1792, 12, 12, 12, 153, 0
};

static const uint16_t g_blk_stock[8] = {
    781, 257, 517, 12, 12, 12, 5, 0
};

static _Alignas(8) uint8_t g_sens1[0x20];
static _Alignas(8) uint8_t g_sens2[0x80];

static uint32_t g_lv_mode;
static uint32_t g_lv_phase;
static uint32_t g_persist_val;
static uint32_t g_persist_valid;
static uint32_t g_feat_enabled;
static uint32_t g_arm_calls;
static uint32_t g_orig_calls;
static uint64_t g_bad_va;

static _Alignas(8) uint8_t g_cfg[0x390];
static _Alignas(8) uint8_t g_cfg_b[0x390];

#define Z52_RAM_H265_OPENGATE_VA VA(g_state_mem)
#define Z52_RAM_H265_OPENGATE_SIZE 512u

#define FW_OG_LV_MODE_VA VA(&g_lv_mode)
#define FW_OG_LV_PHASE_VA VA(&g_lv_phase)
#define FW_OG_REC6_VA VA(g_rec6)
#define FW_OG_BLOCK_OPEN_VA VA(g_blk_open)
#define FW_OG_BLOCK_STOCK_VA VA(g_blk_stock)
#define FW_OG_SENS_COPY1_VA VA(g_sens1)
#define FW_OG_SENS_COPY2_VA VA(g_sens2)
#define FW_OG_SENS_COPY2_LEN 0x78u

#undef FW_HV_VIDEO_FILE_TYPE_VA
#undef FW_HV_SIZE8_VA
#undef FW_HV_RATE8_VA
#undef FW_HV_SIZE10_VA
#undef FW_HV_RATE10_VA
#undef FW_HV_IMG_AREA_VA
#undef FW_HV_EVR_VA
#undef FW_HV_HIRES_ZOOM_VA
#undef FW_HV_MODE_VA
#undef FW_HV_TABLE2_VA
#undef FW_HV_BASE_WORD_VA
#undef FW_HV_FLAG_VA
#undef FW_HV_HANDLE_VA
#undef FW_HV_POOL50_VA
#undef FW_HV_REC49_VA
#undef FW_HV_REC50_VA
#undef FW_HV_NCTG_101_PTR_VA

#define FW_HV_VIDEO_FILE_TYPE_VA VA(&g_vft)
#define FW_HV_SIZE8_VA VA(&g_size8)
#define FW_HV_RATE8_VA VA(&g_rate8)
#define FW_HV_SIZE10_VA VA(&g_size10)
#define FW_HV_RATE10_VA VA(&g_rate10)
#define FW_HV_IMG_AREA_VA VA(&g_img_area)
#define FW_HV_EVR_VA VA(&g_evr)
#define FW_HV_HIRES_ZOOM_VA VA(&g_hires_zoom)
#define FW_HV_MODE_VA VA(&g_hv_mode)
#define FW_HV_TABLE2_VA VA(&g_table2_ptr)
#define FW_HV_BASE_WORD_VA VA(&g_hv_base)
#define FW_HV_FLAG_VA VA(&g_hv_flag)
#define FW_HV_HANDLE_VA VA(&g_hv_handle)
#define FW_HV_POOL50_VA VA(g_pool50_tbl)
#define FW_HV_REC49_VA VA(g_rec49)
#define FW_HV_REC50_VA VA(g_rec50)
#define FW_HV_NCTG_101_PTR_VA VA(&g_nctg_101_ptr)

#define Z52_OG_ADDRS_H
#define Z52_RAM_SLOTS_H
#define Z52_MEM_H
#define Z52_RTOS_H
#define Z52_CAM_STATE_H
#define Z52_GATE_H
#define Z52_SETTINGS_H

#define Z52_FEAT_OPENGATE_H265 (1u << 14)
#define Z52_SETTING_STATUS_VALID 1

static void z52_mem_wmb(void) {
    __atomic_thread_fence(__ATOMIC_RELEASE);
}

static uint32_t z52_rtos_cpu_id(void) {
    return g_cpu;
}

static int z52_cam_is_video_mode(void) {
    return g_shoot_mode == 1u ? 1 : 0;
}

static uint64_t z52_mem_to_pa(uint64_t va, uint64_t len) {
    if (va == 0ULL || va == g_bad_va || len == 0ULL ||
        va > UINT64_MAX - len) {
        return 0ULL;
    }

    return va;
}

static int z52_feature_enabled(uint32_t bit) {
    assert(bit == Z52_FEAT_OPENGATE_H265);
    return (int)g_feat_enabled;
}

static void z52_gate_arm_from_menu(void) {
    g_arm_calls++;
}

static int z52_setting_read_h265_opengate_mode(uint32_t *out) {
    *out = g_persist_val;
    return (int)g_persist_valid;
}

static int z52_setting_set_h265_opengate_mode(uint32_t v) {
    g_persist_val = v;
    return Z52_SETTING_STATUS_VALID;
}

#include "h265_opengate.c"
#include "h265_hooks.c"

#define ST (z52_h265_og_state())

static void set_cfg(uint32_t area, uint32_t vft) {
    hv_wr32(VA(g_cfg) + 0x008ULL, area);
    hv_wr32(VA(g_cfg) + 0x38CULL, vft);

    hv_wr32(VA(g_cfg_b) + 0x008ULL, area);
    hv_wr32(VA(g_cfg_b) + 0x38CULL, vft);
}

static void setup_node(void) {
    memset(g_pool50_tbl, 0, sizeof(g_pool50_tbl));
    memset(g_pool_node, 0, sizeof(g_pool_node));

    g_pool50_tbl[1u + (g_hv_handle & 0xFFFFu)] =
        VA(g_pool_node);

    hv_wr32(VA(g_pool_node), g_hv_handle);
    hv_wr64(VA(g_pool_node) + 8ULL, g_hv_base);
    hv_wr32(VA(g_pool_node) + 0x10ULL,
            FW_HV_SLOT_OPEN * FW_HV_COUNT_OPEN);
    hv_wr32(VA(g_pool_node) + 0x18ULL, FW_HV_SLOT_OPEN);
    hv_wr32(VA(g_pool_node) + 0x1CULL, FW_HV_COUNT_OPEN);
}

static void setup_rec6(void) {
    memset(g_rec6, 0, sizeof(g_rec6));

    hv_wr16(FW_OG_REC6_VA + 6ULL, 6064u);
    hv_wr16(FW_OG_REC6_VA + 0x002ULL, 3432u);
    hv_wr16(FW_OG_REC6_VA + 0x19EULL, 3432u);
    hv_wr16(FW_OG_REC6_VA + 0x1F4ULL, 3432u);

    memcpy(g_rec6 + 0x202, g_blk_stock, 16u);
}

static void reset_fixture(void) {
    memset(g_state_mem, 0, sizeof(g_state_mem));
    memset(g_cfg, 0, sizeof(g_cfg));
    memset(g_cfg_b, 0, sizeof(g_cfg_b));
    memset(g_rec49, 0, sizeof(g_rec49));
    memset(g_rec50, 0, sizeof(g_rec50));
    memset(g_table2_entries, 0, sizeof(g_table2_entries));
    memset(g_sens1, 0, sizeof(g_sens1));
    memset(g_sens2, 0, sizeof(g_sens2));

    g_cpu = 0u;
    g_shoot_mode = 1u;
    g_vft = FW_HV_VFT_H265_10BIT;
    g_size8 = FW_HV_SIZE_UHD;
    g_rate8 = 6u;
    g_size10 = FW_HV_SIZE_UHD;
    g_rate10 = 8u;
    g_img_area = FW_HV_IMG_AREA_FX;
    g_evr = 0u;
    g_hires_zoom = 0u;
    g_hv_mode = 2u;
    g_hv_flag = 0u;
    g_hv_handle = 0x00500001u;
    g_hv_base = 0x0A20000000ULL;

    g_lv_mode = 0u;
    g_lv_phase = 0u;
    g_persist_val = 0u;
    g_persist_valid = 1u;
    g_feat_enabled = 1u;
    g_arm_calls = 0u;
    g_orig_calls = 0u;
    g_bad_va = 0ULL;

    g_nctg_101_ptr = FW_HV_NCTG_101_STOCK_VA;

    g_table2_ptr = VA(g_table2_entries);

    g_table2_entries[FW_HV_REC49_AT / 8u] =
        FW_HV_REC49_VA;

    g_table2_entries[FW_HV_REC50_AT / 8u] =
        FW_HV_REC50_VA;

    hv_wr32(FW_HV_REC49_SLOT_WORD_VA,
            FW_HV_REC49_SLOT_STOCK);

    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_STOCK);

    set_cfg(FW_HV_CFG_AREA_FX, g_vft);
    setup_node();
    setup_rec6();

    z52_hv_init();
    z52_hv_menu_pick(Z52_H265_OG_3840_2560);

    assert(ST->magic == Z52_H265_OG_MAGIC);
    assert(ST->version == Z52_H265_OG_VERSION);
    assert(z52_hv_menu_get() == 1u);
    assert(g_persist_val == 1u);
    assert(g_arm_calls == 1u);
    assert(z52_hv_is_eligible(ST) == 1u);
}

static void begin_reservation(uint64_t *regs) {
    regs[0] = VA(g_cfg);
    regs[1] = FW_HV_COUNT_STOCK;

    z52_hv_resv_before(regs);

    assert(regs[1] == FW_HV_COUNT_OPEN);
    assert(ST->resv_in_flight == 1u);
    assert(ST->resv_tx_owner == (g_cpu & 3u));
    assert(ST->resv_armed[g_cpu & 3u] == 1u);
    assert(ST->resv_saved_slot == FW_HV_SLOT_STOCK);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);
}

static void finish_reservation(uint64_t *regs) {
    g_hv_flag = 1u;
    regs[0] = 1ULL;

    z52_hv_resv_after(regs);

    assert(ST->resv_in_flight == 0u);
    assert(ST->resv_saved_slot == 0u);
    assert(ST->resv_contended == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);
    assert(ST->latch == 1u);
    assert(ST->token == g_hv_handle);
    assert(ST->active_stop_latch == 1u);
    assert(z52_hv_session_active(ST) == 1u);
}

static void open_session(void) {
    uint64_t regs[32] = {0};

    begin_reservation(regs);
    finish_reservation(regs);
}

static void reject_reservation(uint64_t cfg, uint32_t count) {
    uint64_t regs[32] = {0};

    uint32_t slot_before = hv_rd32(FW_HV_SLOT_WORD_VA);
    uint32_t fixes = ST->resv_fixes;

    regs[0] = cfg;
    regs[1] = count;

    z52_hv_resv_before(regs);

    assert(regs[1] == count);
    assert(ST->resv_in_flight == 0u);
    assert(ST->resv_saved_slot == 0u);
    assert(ST->resv_contended == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == slot_before);

    regs[0] = 1ULL;
    z52_hv_resv_after(regs);

    assert(ST->resv_in_flight == 0u);
    assert(ST->resv_fixes == fixes);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == slot_before);
}

static void apply_cfg(void) {
    uint64_t regs[32] = {0};

    regs[0] = VA(g_cfg);
    z52_hv_apply_release(regs);
    z52_hv_apply_acquire(regs);
}

static uint64_t compare_cfg(uint64_t stock_result) {
    uint64_t regs[32] = {0};

    regs[0] = VA(g_cfg);
    regs[1] = VA(g_cfg_b);

    z52_hv_compare_before(regs);

    regs[0] = stock_result;
    z52_hv_compare_after(regs);

    return regs[0];
}

static void test_abi_and_persistence(void) {
    reset_fixture();

    assert(sizeof(z52_h265_og_state_t) <= 512u);
    assert(offsetof(z52_h265_og_state_t, magic) == 0u);
    assert(offsetof(z52_h265_og_state_t, stock_nctg_101_fn)
           == 0x60u);
    assert(offsetof(z52_h265_og_state_t, resv_armed)
           == 26u * sizeof(uint32_t));
    assert(offsetof(z52_h265_og_state_t, resv_in_flight)
           == 0x1B0u);

    assert(ST->resv_in_flight == 0u);
    assert(ST->resv_contended == 0u);
    assert(ST->slot_recoveries == 0u);
    assert(ST->active_stop_latch == 0u);
    assert(ST->dx_blocked == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->replan_needed == 1u);

    z52_hv_menu_pick(99u);

    assert(z52_hv_menu_get() == Z52_H265_OG_OFF);
    assert(g_persist_val == 0u);

    memset(g_state_mem, 0, sizeof(g_state_mem));

    g_persist_val = 1u;
    g_arm_calls = 0u;

    z52_hv_init();
    z52_hv_tick();

    assert(ST->persist_loaded == 1u);
    assert(ST->mode == 1u);
    assert(g_arm_calls == 1u);

    z52_hv_tick();
    assert(g_arm_calls == 1u);

    memset(g_state_mem, 0, sizeof(g_state_mem));

    g_persist_valid = 0u;

    z52_hv_init();
    z52_hv_tick();

    assert(ST->persist_loaded == 0u);
    assert(ST->mode == Z52_H265_OG_OFF);

    g_persist_valid = 1u;
    z52_hv_tick();

    assert(ST->persist_loaded == 1u);
    assert(ST->mode == Z52_H265_OG_3840_2560);
}

static void test_eligibility(void) {
    reset_fixture();

    for (uint32_t vft = 2u; vft <= 3u; vft++) {
        g_vft = vft;

        for (uint32_t rate = 5u; rate <= 9u; rate++) {
            g_rate8 = rate;
            g_rate10 = rate;

            assert(z52_hv_is_eligible(ST) ==
                   ((rate >= 6u && rate <= 8u) ? 1u : 0u));
        }
    }

    g_rate8 = 6u;
    g_rate10 = 8u;

    g_size10 = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_size10 = 2u;

    g_vft = 2u;
    g_size8 = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_size8 = 2u;

    g_vft = 4u;
    assert(z52_hv_is_eligible(ST) == 0u);

    g_vft = 5u;
    assert(z52_hv_is_eligible(ST) == 0u);

    g_vft = 3u;
    g_shoot_mode = 0u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_shoot_mode = 1u;

    g_img_area = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_img_area = 0u;

    g_evr = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_evr = 0u;

    g_hires_zoom = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_hires_zoom = 0u;

    g_feat_enabled = 0u;
    assert(z52_hv_is_eligible(ST) == 0u);
    g_feat_enabled = 1u;

    ST->dx_blocked = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);

    ST->force_apply = 1u;
    assert(z52_hv_is_eligible(ST) == 1u);

    ST->foreign_table = 1u;
    assert(z52_hv_is_eligible(ST) == 0u);
}

static void test_reservation_early_exits(void) {
    reset_fixture();

    reject_reservation(0ULL, 5u);
    reject_reservation(VA(g_cfg), 4u);
    reject_reservation(VA(g_cfg), 6u);

    g_bad_va = VA(g_cfg);
    reject_reservation(VA(g_cfg), 5u);
    g_bad_va = 0ULL;

    g_feat_enabled = 0u;
    reject_reservation(VA(g_cfg), 5u);
    g_feat_enabled = 1u;

    g_hv_mode = 1u;
    reject_reservation(VA(g_cfg), 5u);
    g_hv_mode = 2u;

    g_table2_ptr = 0ULL;
    reject_reservation(VA(g_cfg), 5u);
    g_table2_ptr = VA(g_table2_entries);

    g_table2_entries[FW_HV_REC50_AT / 8u] = 0ULL;
    reject_reservation(VA(g_cfg), 5u);
    g_table2_entries[FW_HV_REC50_AT / 8u] = FW_HV_REC50_VA;

    g_bad_va = FW_HV_SLOT_WORD_VA;
    reject_reservation(VA(g_cfg), 5u);
    g_bad_va = 0ULL;

    hv_wr32(FW_HV_SLOT_WORD_VA, 0x12345678u);
    reject_reservation(VA(g_cfg), 5u);
    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_STOCK);

    g_img_area = 1u;
    uint32_t skips = ST->guard_skips;
    reject_reservation(VA(g_cfg), 5u);
    assert(ST->guard_skips == skips + 1u);
    g_img_area = 0u;

    g_evr = 1u;
    reject_reservation(VA(g_cfg), 5u);
    g_evr = 0u;

    g_hires_zoom = 1u;
    reject_reservation(VA(g_cfg), 5u);
    g_hires_zoom = 0u;

    z52_hv_menu_pick(0u);
    reject_reservation(VA(g_cfg), 5u);

    z52_hv_menu_pick(1u);
    open_session();

    uint32_t token = ST->token;
    uint32_t fixes = ST->resv_fixes;

    reject_reservation(VA(g_cfg), 5u);

    assert(ST->latch == 1u);
    assert(ST->token == token);
    assert(ST->active_stop_latch == 1u);
    assert(ST->resv_fixes == fixes);
}

static void test_pool49_and_vft(void) {
    reset_fixture();

    uint32_t skips = ST->guard_skips;

    hv_wr32(FW_HV_REC49_SLOT_WORD_VA,
            FW_HV_10BIT_LUMA_OPEN - 1u);

    reject_reservation(VA(g_cfg), 5u);

    assert(ST->guard_skips == skips + 1u);

    hv_wr32(FW_HV_REC49_SLOT_WORD_VA,
            FW_HV_REC49_SLOT_STOCK);

    g_table2_entries[FW_HV_REC49_AT / 8u] = 0ULL;
    reject_reservation(VA(g_cfg), 5u);
    g_table2_entries[FW_HV_REC49_AT / 8u] = FW_HV_REC49_VA;

    g_bad_va = FW_HV_REC49_SLOT_WORD_VA;
    reject_reservation(VA(g_cfg), 5u);
    g_bad_va = 0ULL;

    set_cfg(FW_HV_CFG_AREA_FX, 4u);
    reject_reservation(VA(g_cfg), 5u);

    set_cfg(FW_HV_CFG_AREA_FX, 5u);
    reject_reservation(VA(g_cfg), 5u);

    set_cfg(FW_HV_CFG_AREA_FX, 2u);
    reject_reservation(VA(g_cfg), 5u);

    g_vft = 2u;
    set_cfg(FW_HV_CFG_AREA_FX, 3u);
    reject_reservation(VA(g_cfg), 5u);

    ST->force_apply = 1u;

    set_cfg(FW_HV_CFG_AREA_FX, 4u);
    reject_reservation(VA(g_cfg), 5u);

    set_cfg(FW_HV_CFG_AREA_FX, 5u);
    reject_reservation(VA(g_cfg), 5u);

    ST->force_apply = 0u;
    g_vft = 3u;

    set_cfg(FW_HV_CFG_AREA_FX, 3u);

    hv_wr32(FW_HV_REC49_SLOT_WORD_VA,
            FW_HV_10BIT_LUMA_OPEN);

    open_session();

    assert(hv_rd32(FW_HV_REC49_SLOT_WORD_VA) ==
           FW_HV_10BIT_LUMA_OPEN);

    reset_fixture();

    assert(hv_rd32(FW_HV_REC49_SLOT_WORD_VA) ==
           0x00FC0000u);

    open_session();

    assert(ST->resv_fixes == 1u);

    /* The 8-bit path does not require the 10-bit luma capacity. */
    reset_fixture();

    g_vft = 2u;
    set_cfg(FW_HV_CFG_AREA_FX, 2u);

    hv_wr32(FW_HV_REC49_SLOT_WORD_VA, 0x00960000u);

    open_session();

    assert(ST->resv_fixes == 1u);
}

static void test_dx_propagation_and_recovery(void) {
    reset_fixture();

    set_cfg(3u, 3u);

    reject_reservation(VA(g_cfg), 5u);

    assert(ST->dx_blocked == 1u);
    assert(z52_hv_is_eligible(ST) == 0u);

    uint64_t regs[32] = {0};

    regs[20] = 3432ULL;
    regs[14] = 14ULL;
    regs[16] = 3402ULL;
    regs[2] = 2160ULL;

    z52_hv_size_6k_tail(regs);

    assert(regs[20] == 3432ULL);
    assert(regs[14] == 14ULL);
    assert(regs[16] == 3402ULL);
    assert(regs[2] == 2160ULL);
    assert(ST->sensor_fixes == 0u);

    z52_hv_tick();
    assert(ST->dx_blocked == 1u);

    set_cfg(FW_HV_CFG_AREA_FX, 3u);

    begin_reservation(regs);

    assert(ST->dx_blocked == 0u);
    assert(z52_hv_is_eligible(ST) == 1u);

    finish_reservation(regs);

    regs[17] = 5760ULL;

    z52_hv_size_6k_tail(regs);

    assert(regs[20] == 4040ULL);
    assert(regs[14] == 4ULL);
    assert(regs[16] == 4032ULL);
    assert(regs[2] == 2560ULL);
    assert(regs[1] == 3840ULL);
    assert(regs[3] == 3840ULL);

    ST->dx_blocked = 1u;
    z52_hv_menu_pick(1u);
    assert(ST->dx_blocked == 1u);
    assert(z52_hv_frontend_active(ST) == 0u);

    set_cfg(FW_HV_CFG_AREA_FX, 5u);

    regs[0] = VA(g_cfg);
    z52_hv_apply_release(regs);

    assert(ST->dx_blocked == 0u);
}

static void test_migration_and_failed_reservations(void) {
    reset_fixture();

    uint64_t regs[32] = {0};

    g_cpu = 0u;
    begin_reservation(regs);

    assert(ST->resv_tx_owner == 0u);
    assert(ST->resv_armed[0] == 1u);

    g_cpu = 2u;
    finish_reservation(regs);

    assert(ST->resv_armed[0] == 0u);
    assert(ST->resv_armed[2] == 0u);
    assert(ST->resv_fixes == 1u);

    reset_fixture();

    g_cpu = 3u;
    begin_reservation(regs);

    g_cpu = 1u;
    regs[0] = 0ULL;

    z52_hv_resv_after(regs);

    assert(ST->resv_in_flight == 0u);
    assert(ST->resv_armed[3] == 0u);
    assert(ST->resv_armed[1] == 0u);
    assert(ST->resv_saved_slot == 0u);
    assert(ST->latch == 0u);
    assert(ST->token == 0u);
    assert(ST->resv_fixes == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);

    reset_fixture();

    begin_reservation(regs);

    g_hv_flag = 1u;

    hv_wr32(VA(g_pool_node) + 0x1CULL, 5u);

    regs[0] = 1ULL;
    z52_hv_resv_after(regs);

    assert(ST->resv_in_flight == 0u);
    assert(ST->latch == 0u);
    assert(ST->active_stop_latch == 0u);
    assert(ST->resv_fixes == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);

    reset_fixture();

    begin_reservation(regs);
    ST->resv_saved_slot = 0u;

    regs[0] = 0ULL;
    z52_hv_resv_after(regs);

    assert(ST->resv_in_flight == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);

    reset_fixture();

    begin_reservation(regs);

    g_hv_flag = 1u;
    g_hv_handle = 0u;
    regs[0] = 1ULL;

    z52_hv_resv_after(regs);

    assert(ST->latch == 0u);
    assert(ST->resv_in_flight == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);
}

static void test_nested_reservation(void) {
    reset_fixture();

    uint64_t outer[32] = {0};
    uint64_t inner[32] = {0};
    uint64_t deeper[32] = {0};

    g_cpu = 0u;
    begin_reservation(outer);

    /*
     * Seed sentinels to prove that nested entry preserves all outer
     * fields even when the callback runs on the initiating CPU.
     */
    ST->latch = 1u;
    ST->token = 0x00500009u;

    uint32_t skips = ST->guard_skips;

    inner[0] = VA(g_cfg);
    inner[1] = FW_HV_COUNT_STOCK;

    z52_hv_resv_before(inner);

    assert(inner[1] == FW_HV_COUNT_OPEN);
    assert(ST->resv_contended == 1u);
    assert(ST->guard_skips == skips + 1u);
    assert(ST->resv_armed[0] == 1u);
    assert(ST->resv_saved_slot == FW_HV_SLOT_STOCK);
    assert(ST->resv_tx_owner == 0u);
    assert(ST->latch == 1u);
    assert(ST->token == 0x00500009u);

    g_cpu = 1u;

    deeper[0] = VA(g_cfg);
    deeper[1] = FW_HV_COUNT_STOCK;

    z52_hv_resv_before(deeper);

    assert(deeper[1] == FW_HV_COUNT_OPEN);
    assert(ST->resv_contended == 2u);
    assert(ST->resv_armed[0] == 1u);
    assert(ST->resv_armed[1] == 0u);
    assert(ST->resv_tx_owner == 0u);

    z52_hv_tick();

    assert(ST->slot_recoveries == 0u);
    assert(ST->resv_in_flight == 1u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);

    /* Inner-first unwinding, with CPU migration. */
    g_cpu = 3u;
    deeper[0] = 0ULL;
    z52_hv_resv_after(deeper);

    assert(ST->resv_contended == 1u);
    assert(ST->resv_in_flight == 1u);
    assert(ST->resv_armed[0] == 1u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);

    g_cpu = 2u;
    inner[0] = 1ULL;
    z52_hv_resv_after(inner);

    assert(ST->resv_contended == 0u);
    assert(ST->resv_in_flight == 1u);
    assert(ST->resv_armed[0] == 1u);
    assert(ST->resv_saved_slot == FW_HV_SLOT_STOCK);
    assert(ST->resv_fixes == 0u);
    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);

    finish_reservation(outer);

    assert(ST->resv_fixes == 1u);
    assert(ST->resv_armed[0] == 0u);
    assert(ST->resv_armed[2] == 0u);

    /* An extra after callback cannot restore or latch twice. */
    z52_hv_resv_after(outer);

    assert(ST->resv_fixes == 1u);
    assert(ST->resv_contended == 0u);

    reset_fixture();

    begin_reservation(outer);

    inner[0] = VA(g_cfg);
    inner[1] = 3ULL;

    z52_hv_resv_before(inner);

    assert(inner[1] == 3ULL);
    assert(ST->resv_contended == 1u);

    z52_hv_resv_after(inner);
    finish_reservation(outer);
}

static void test_idle_slot_recovery(void) {
    reset_fixture();

    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_OPEN);

    assert(ST->resv_in_flight == 0u);

    z52_hv_tick();

    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);
    assert(ST->slot_recoveries == 1u);
    assert(ST->resv_in_flight == 0u);

    z52_hv_tick();
    assert(ST->slot_recoveries == 1u);

    hv_wr32(FW_HV_SLOT_WORD_VA, 0x11223344u);
    z52_hv_tick();

    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == 0x11223344u);
    assert(ST->slot_recoveries == 1u);

    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_OPEN);

    g_bad_va = FW_HV_SLOT_WORD_VA;
    z52_hv_tick();

    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);
    assert(ST->slot_recoveries == 1u);

    g_bad_va = 0ULL;

    ST->resv_in_flight = 1u;
    z52_hv_tick();

    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN);
    assert(ST->slot_recoveries == 1u);

    ST->resv_in_flight = 0u;

    z52_hv_menu_pick(0u);
    z52_hv_tick();

    assert(hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_STOCK);
    assert(ST->slot_recoveries == 2u);
}

static void check_reg(
    uint16_t h,
    uint16_t stride,
    uint32_t luma,
    uint32_t chroma,
    uint32_t expected_luma,
    uint32_t expected_chroma,
    uint32_t accepted) {
    _Alignas(8) uint8_t desc[0x40];
    uint8_t original[0x40];
    uint64_t regs[32] = {0};

    memset(desc, 0xA5, sizeof(desc));

    hv_wr32(VA(desc) + 0x20ULL, luma);
    hv_wr16(VA(desc) + 0x24ULL, stride);
    hv_wr32(VA(desc) + 0x28ULL, chroma);
    hv_wr16(VA(desc) + 0x30ULL, h);

    memcpy(original, desc, sizeof(desc));

    uint32_t fixes = ST->reg_fixes;
    ST->active_stop_latch = 0u;

    regs[1] = VA(desc);

    z52_hv_reg_before(regs);

    if (accepted != 0u) {
        assert(hv_rd32(VA(desc) + 0x20ULL) == expected_luma);
        assert(hv_rd32(VA(desc) + 0x28ULL) == expected_chroma);
        assert(hv_rd16(VA(desc) + 0x24ULL) == stride);
        assert(hv_rd16(VA(desc) + 0x30ULL) == 0x0A00u);
        assert(hv_rd16(VA(desc) + 0x32ULL) == 0xA5A5u);
        assert(ST->reg_fixes == fixes + 1u);
        assert(ST->active_stop_latch == 1u);

        z52_hv_reg_before(regs);
        assert(ST->reg_fixes == fixes + 1u);
    } else {
        assert(memcmp(original, desc, sizeof(desc)) == 0);
        assert(ST->reg_fixes == fixes);
        assert(ST->active_stop_latch == 0u);
    }
}

static void check_bld(
    uint32_t h,
    uint32_t s,
    uint32_t d,
    uint32_t expected_s,
    uint32_t expected_d,
    uint32_t accepted) {
    _Alignas(8) uint8_t desc[0x40];
    uint8_t original[0x40];
    uint64_t regs[32] = {0};

    memset(desc, 0xA5, sizeof(desc));

    hv_wr32(VA(desc) + 0x20ULL, s);
    hv_wr32(VA(desc) + 0x28ULL, d);
    hv_wr32(VA(desc) + 0x30ULL, h);

    memcpy(original, desc, sizeof(desc));

    uint32_t fixes = ST->bld_fixes;
    ST->active_stop_latch = 0u;

    regs[1] = VA(desc);

    z52_hv_bld_before(regs);

    if (accepted != 0u) {
        assert(hv_rd32(VA(desc) + 0x20ULL) == expected_s);
        assert(hv_rd32(VA(desc) + 0x28ULL) == expected_d);
        assert(hv_rd32(VA(desc) + 0x30ULL) == 0x0A00u);
        assert(ST->bld_fixes == fixes + 1u);
        assert(ST->active_stop_latch == 1u);

        z52_hv_bld_before(regs);
        assert(ST->bld_fixes == fixes + 1u);
    } else {
        assert(memcmp(original, desc, sizeof(desc)) == 0);
        assert(ST->bld_fixes == fixes);
        assert(ST->active_stop_latch == 0u);
    }
}

static void test_descriptor_whitelists(void) {
    reset_fixture();

    /* Eligibility alone does not authorize encoder descriptors. */
    check_reg(0x870u, 0x0F00u, 0x007E9000u, 0x00438000u,
              0u, 0u, 0u);

    check_bld(0x870u, 0x00440000u, 0x007E9000u,
              0u, 0u, 0u);

    open_session();

    check_reg(0x870u, 0x0F00u, 0x007E9000u, 0x00438000u,
              0x00960000u, 0x00500000u, 1u);

    check_reg(0x870u, 0x1400u, 0x00A8C000u, 0x00546000u,
              0x00C80000u, 0x00640000u, 1u);

    /* Wrong chroma, mixed bit depth, stride, luma and height. */
    check_reg(0x870u, 0x0F00u, 0x007E9000u, 0x00438001u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x1400u, 0x00A8C000u, 0x00546001u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x0F00u, 0x007E9000u, 0x00546000u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x1400u, 0x00A8C000u, 0x00438000u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x1400u, 0x007E9000u, 0x00438000u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x0F00u, 0x00A8C000u, 0x00546000u,
              0u, 0u, 0u);

    check_reg(0x880u, 0x0F00u, 0x007E9000u, 0x00438000u,
              0u, 0u, 0u);

    check_reg(0x870u, 0x0F00u, 0x007F8000u, 0x00438000u,
              0u, 0u, 0u);

    for (uint32_t i = 0u; i < 2u; i++) {
        uint32_t h = i == 0u ? 0x0870u : 0x0880u;

        check_bld(h, 0x00440000u, 0x007E9000u,
                  0x00500000u, 0x00960000u, 1u);

        check_bld(h, 0x00440000u, 0x007F8000u,
                  0x00500000u, 0x00960000u, 1u);

        check_bld(h, 0x00550000u, 0x00A8C000u,
                  0x00640000u, 0x00C80000u, 1u);

        check_bld(h, 0x00550000u, 0x00AA0000u,
                  0x00640000u, 0x00C80000u, 1u);

        check_bld(h, 0x00440000u, 0x00A8C000u,
                  0u, 0u, 0u);

        check_bld(h, 0x00440000u, 0x00AA0000u,
                  0u, 0u, 0u);

        check_bld(h, 0x00550000u, 0x007E9000u,
                  0u, 0u, 0u);

        check_bld(h, 0x00550000u, 0x007F8000u,
                  0u, 0u, 0u);
    }

    check_bld(0x0860u, 0x00440000u, 0x007E9000u,
              0u, 0u, 0u);

    check_bld(0x0870u, 0x00440001u, 0x007E9000u,
              0u, 0u, 0u);

    check_bld(0x0870u, 0x00550000u, 0x00A8C001u,
              0u, 0u, 0u);

    assert(ST->reg_fixes == 2u);
    assert(ST->bld_fixes == 8u);
}

static void test_stop_survival(void) {
    reset_fixture();
    open_session();

    _Alignas(8) uint8_t surf[0x20] = {0};
    uint64_t regs[32] = {0};

    hv_wr32(VA(surf) + 4ULL, 0x12345678u);
    hv_wr16(VA(surf) + 0x12ULL, 0x0A00u);

    regs[0] = 0x12345678ULL;
    regs[1] = 3ULL;
    regs[23] = VA(surf);

    g_feat_enabled = 0u;
    z52_hv_tick();

    assert(ST->latch == 0u);
    assert(ST->token == 0u);
    assert(ST->active_stop_latch == 1u);
    assert(z52_hv_session_active(ST) == 0u);

    z52_hv_stop_before(regs);

    assert(regs[1] == FW_HV_SIZE_UHD);
    assert(ST->stop_fixes == 1u);

    g_feat_enabled = 1u;
    z52_hv_menu_pick(0u);
    z52_hv_tick();

    assert(g_hv_flag == 1u);
    assert(ST->active_stop_latch == 1u);

    regs[1] = 3ULL;
    z52_hv_stop_before(regs);

    assert(regs[1] == FW_HV_SIZE_UHD);
    assert(ST->stop_fixes == 2u);

    g_vft = 5u;
    set_cfg(FW_HV_CFG_AREA_FX, 5u);

    apply_cfg();
    z52_hv_tick();

    assert(ST->active_stop_latch == 1u);

    regs[1] = 3ULL;
    z52_hv_stop_before(regs);

    assert(regs[1] == FW_HV_SIZE_UHD);
    assert(ST->stop_fixes == 3u);

    regs[0] = 0x99999999ULL;
    regs[1] = 3ULL;
    z52_hv_stop_before(regs);
    assert(regs[1] == 3ULL);

    regs[0] = 0x12345678ULL;
    regs[1] = 2ULL;
    z52_hv_stop_before(regs);
    assert(regs[1] == 2ULL);

    regs[1] = 3ULL;
    hv_wr16(VA(surf) + 0x12ULL, 0x0870u);
    z52_hv_stop_before(regs);
    assert(regs[1] == 3ULL);

    hv_wr16(VA(surf) + 0x12ULL, 0x0A00u);

    regs[23] = 0ULL;
    z52_hv_stop_before(regs);
    assert(regs[1] == 3ULL);

    regs[23] = VA(surf);

    g_hv_flag = 0u;
    z52_hv_tick();

    assert(ST->active_stop_latch == 0u);

    z52_hv_stop_before(regs);

    assert(regs[1] == 3ULL);
    assert(ST->stop_fixes == 3u);

    /* A new, unflagged reservation clears the previous stop latch. */
    reset_fixture();

    ST->active_stop_latch = 1u;
    set_cfg(FW_HV_CFG_AREA_FX, 4u);

    reject_reservation(VA(g_cfg), 5u);

    assert(ST->active_stop_latch == 0u);
}

static uint64_t mock_nctg_original(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a0;
    (void)a2;
    (void)a3;
    (void)a4;
    (void)a5;
    (void)a6;
    (void)a7;

    g_orig_calls++;

    if (a1 != 0ULL) {
        hv_wr32(a1 + 0xC4ULL, 0x08700F00u);
    }

    return 0x13579BDFULL;
}

static void test_nctg_ownership_and_wrapper(void) {
    reset_fixture();
    open_session();

    uint64_t wrapper = VA(&z52_hv_nctg_101_wrap);

    apply_cfg();

    assert(ST->rec6_swapped == 1u);
    assert(ST->nctg_swapped == 1u);
    assert(ST->stock_nctg_101_fn == FW_HV_NCTG_101_STOCK_VA);
    assert(g_nctg_101_ptr == wrapper);

    hv_set_nctg_hook(ST, 0u);

    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    hv_set_nctg_hook(ST, 1u);
    assert(g_nctg_101_ptr == wrapper);

    g_nctg_101_ptr = 0xDEADBEEF12345678ULL;

    hv_set_nctg_hook(ST, 0u);

    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == 0xDEADBEEF12345678ULL);

    hv_set_nctg_hook(ST, 1u);

    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == 0xDEADBEEF12345678ULL);

    g_nctg_101_ptr = FW_HV_NCTG_101_STOCK_VA;

    ST->foreign_table = 1u;
    hv_set_nctg_hook(ST, 1u);

    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    reset_fixture();
    open_session();

    _Alignas(8) uint8_t input[0xF0] = {0};
    _Alignas(8) uint8_t output[0xD0] = {0};

    hv_wr32(VA(input) + 0x0CULL, FW_HV_SIZE_UHD);

    __atomic_store_n(&ST->stock_nctg_101_fn,
                     VA(&mock_nctg_original),
                     __ATOMIC_RELEASE);

    uint64_t result = z52_hv_nctg_101_wrap(
        VA(input), VA(output), 0ULL, 0ULL,
        0ULL, 0ULL, 0ULL, 0ULL);

    assert(result == 0x13579BDFULL);
    assert(g_orig_calls == 1u);
    assert(hv_rd32(VA(output) + 0xC4ULL) == 0x0A000F00u);
    assert(ST->nctg_fixes == 1u);

    input[0xEC] = 1u;

    result = z52_hv_nctg_101_wrap(
        VA(input), VA(output), 0ULL, 0ULL,
        0ULL, 0ULL, 0ULL, 0ULL);

    assert(result == 0x13579BDFULL);
    assert(g_orig_calls == 2u);
    assert(hv_rd32(VA(output) + 0xC4ULL) == 0x08700F00u);
    assert(ST->nctg_fixes == 1u);

    input[0xEC] = 0u;
    hv_wr32(VA(input) + 0x0CULL, 1u);

    (void)z52_hv_nctg_101_wrap(
        VA(input), VA(output), 0ULL, 0ULL,
        0ULL, 0ULL, 0ULL, 0ULL);

    assert(g_orig_calls == 3u);
    assert(hv_rd32(VA(output) + 0xC4ULL) == 0x08700F00u);
    assert(ST->nctg_fixes == 1u);

    __atomic_store_n(&ST->stock_nctg_101_fn,
                     0ULL, __ATOMIC_RELEASE);

    result = z52_hv_nctg_101_wrap(
        0ULL, 0ULL, 0ULL, 0ULL,
        0ULL, 0ULL, 0ULL, 0ULL);

    assert(result == 0ULL);
    assert(g_orig_calls == 3u);
}

static void test_foreign_rec6_and_nraw_guard(void) {
    reset_fixture();
    open_session();

    hv_wr16(FW_OG_REC6_VA + 6ULL, 6000u);

    apply_cfg();

    assert(ST->foreign_table == 1u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);
    assert(ST->applied_og == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);
    assert(hv_rd16(FW_OG_REC6_VA + 6ULL) == 6000u);

    z52_hv_tick();

    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    reset_fixture();
    open_session();

    hv_wr16(FW_OG_REC6_VA + 0x202ULL, 0xFFFFu);

    apply_cfg();

    assert(ST->foreign_table == 1u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    reset_fixture();
    open_session();

    apply_cfg();
    assert(ST->nctg_swapped == 1u);

    hv_wr16(FW_OG_REC6_VA + 0x19EULL, 1234u);
    apply_cfg();

    assert(ST->foreign_table == 1u);
    assert(ST->nctg_swapped == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    reset_fixture();

    uint32_t spec[2] = {6u, 4u};
    uint64_t regs[32] = {0};
    uint8_t original[sizeof(g_rec6)];

    memcpy(original, g_rec6, sizeof(g_rec6));

    ST->force_apply = 1u;

    for (uint32_t vft = 4u; vft <= 6u; vft++) {
        g_vft = vft;

        regs[2] = VA(spec);
        z52_hv_plan_before(regs);

        regs[0] = FW_OG_REC6_VA;
        z52_hv_plan_after(regs);

        assert(ST->saved_plan_spec[g_cpu] == 0ULL);
        assert(ST->rec6_swapped == 0u);
        assert(ST->sensor_fixes == 0u);
        assert(memcmp(original, g_rec6, sizeof(g_rec6)) == 0);

        z52_hv_tick();

        assert(ST->rec6_swapped == 0u);
        assert(ST->nctg_swapped == 0u);
        assert(memcmp(original, g_rec6, sizeof(g_rec6)) == 0);
    }

    g_vft = 3u;

    regs[2] = VA(spec);
    z52_hv_plan_before(regs);

    regs[0] = FW_OG_REC6_VA;
    z52_hv_plan_after(regs);

    assert(ST->rec6_swapped == 1u);
    assert(ST->sensor_fixes == 1u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 4040u);
}

static void test_replan_and_window(void) {
    reset_fixture();
    open_session();

    assert(ST->replan_needed == 1u);
    assert(ST->applied_og == 0u);

    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->replan_requests == 1u);
    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 2u);

    /* Duplicate compare is suppressed until apply. */
    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_requests == 1u);

    apply_cfg();

    assert(ST->applied_og == 1u);
    assert(ST->rec6_swapped == 1u);
    assert(ST->nctg_swapped == 1u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);

    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 4040u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x19EULL) == 4040u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x1F4ULL) == 4040u);
    assert(memcmp(g_rec6 + 0x202, g_blk_open, 16u) == 0);

    assert(compare_cfg(0ULL) == 0ULL);

    uint64_t regs[32] = {0};

    regs[24] = 0x20ULL;

    z52_hv_view_mask_before(regs);

    assert(regs[24] == 0x28ULL);

    regs[0] = 1ULL;
    regs[1] = 1ULL;

    z52_hv_window_before(regs);

    assert(regs[1] == 0ULL);
    assert(ST->window_og == 1u);
    assert(ST->window_fixes == 1u);

    z52_hv_menu_pick(0u);

    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 0u);

    /*
     * Tick restores REC6 before compare. The pending OFF request and
     * last committed state must survive this ordering.
     */
    z52_hv_tick();

    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);
    assert(ST->applied_og == 1u);
    assert(ST->replan_needed == 1u);

    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 3432u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x19EULL) == 3432u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x1F4ULL) == 3432u);
    assert(memcmp(g_rec6 + 0x202, g_blk_stock, 16u) == 0);

    regs[24] = 0ULL;
    z52_hv_view_mask_before(regs);
    assert(regs[24] == 8ULL);

    g_lv_mode = 7u;

    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_needed == 1u);

    g_lv_mode = 0u;
    g_lv_phase = 3u;

    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_needed == 1u);

    g_lv_phase = 0u;

    assert(compare_cfg(1ULL) == 1ULL);
    assert(ST->replan_needed == 1u);

    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->replan_requests == 2u);
    assert(ST->replan_mark == 1u);
    assert(ST->replan_needed == 1u);

    z52_hv_tick();

    assert(ST->replan_needed == 1u);
    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_requests == 2u);

    apply_cfg();

    assert(ST->applied_og == 0u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);
    assert(compare_cfg(0ULL) == 0ULL);

    regs[0] = 1ULL;
    regs[1] = 1ULL;
    z52_hv_window_before(regs);

    assert(regs[1] == 1ULL);
    assert(ST->window_og == 0u);

    z52_hv_menu_pick(1u);
    g_hv_flag = 0u;
    open_session();
    apply_cfg();

    assert(ST->applied_og == 1u);

    ST->window_og = 1u;
    g_vft = 5u;

    z52_hv_tick();

    assert(ST->window_og == 0u);
    assert(ST->replan_needed == 1u);
    assert(ST->applied_og == 1u);
    assert(ST->rec6_swapped == 0u);

    ST->window_og = 1u;
    ST->dx_blocked = 1u;

    set_cfg(FW_HV_CFG_AREA_FX, 5u);
    apply_cfg();

    assert(ST->window_og == 0u);
    assert(ST->dx_blocked == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);
    assert(ST->nctg_swapped == 0u);

    /* A settings guard can request OFF without a menu event. */
    reset_fixture();
    open_session();
    apply_cfg();

    g_evr = 1u;
    z52_hv_tick();

    assert(ST->applied_og == 1u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->replan_needed == 1u);
    assert(compare_cfg(0ULL) == 1ULL);

    apply_cfg();

    assert(ST->applied_og == 0u);
    assert(ST->replan_needed == 0u);

    /* A pending request cannot override the EVR guard. */
    ST->replan_needed = 1u;
    ST->replan_mark = 0u;

    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 0u);

    /* Eligibility permits one stock replan before a new latch. */
    g_evr = 0u;
    assert(z52_hv_is_eligible(ST) == 1u);
    assert(z52_hv_frontend_active(ST) == 0u);
    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 1u);

    /* Different incoming VFTs are handled by stock LiveView. */
    hv_wr32(VA(g_cfg_b) + 0x38CULL, 2u);
    ST->replan_mark = 0u;

    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_needed == 1u);
}

static void test_pair_readout_and_rate(void) {
    reset_fixture();
    open_session();

    uint64_t regs[32] = {0};

    regs[0] = 2ULL;
    z52_hv_pair_before(regs);

    regs[0] = 0ULL;
    z52_hv_pair_after(regs);

    assert(regs[0] != 0ULL);
    assert(hv_rd16(regs[0]) == 3840u);
    assert(hv_rd16(regs[0] + 2ULL) == 2560u);
    assert(ST->pair_fixes == 1u);

    regs[0] = 3ULL;
    z52_hv_pair_before(regs);

    regs[0] = 0x1234ULL;
    z52_hv_pair_after(regs);

    assert(regs[0] == 0x1234ULL);
    assert(ST->pair_fixes == 1u);

    _Alignas(8) uint8_t area[0x40] = {0};

    uint64_t in = VA(area);
    uint64_t out = VA(area) + 0x30ULL;

    hv_wr32(in + 4ULL, 2u);
    hv_wr32(in + 8ULL, 0u);

    hv_wr16(out, 6064u);
    hv_wr16(out + 2ULL, 3432u);

    regs[0] = in;
    regs[1] = out;

    z52_hv_ead0_before(regs);
    z52_hv_ead0_after(regs);

    assert(hv_rd16(out + 2ULL) == 4040u);
    assert(ST->readout_fixes == 1u);

    hv_wr16(out + 2ULL, 3432u);

    z52_hv_eb14_before(regs);
    z52_hv_eb14_after(regs);

    assert(hv_rd16(out + 2ULL) == 4040u);
    assert(ST->readout_fixes == 2u);

    hv_wr16(out + 2ULL, 3432u);
    hv_wr32(in + 8ULL, 1u);

    z52_hv_ead0_before(regs);
    z52_hv_ead0_after(regs);

    assert(hv_rd16(out + 2ULL) == 3432u);

    regs[1] = in + 4ULL;

    z52_hv_eb14_before(regs);
    assert(ST->eb14_match[g_cpu] == 0u);

    uint32_t key[4] = {1u, 0u, 2u, 6u};
    uint32_t dst[9] = {0};

    for (uint32_t depth = 0u; depth <= 1u; depth++) {
        for (uint32_t rate = 6u; rate <= 8u; rate++) {
            key[1] = depth;
            key[3] = rate;
            dst[2] = 0x0870u;

            regs[0] = VA(key);
            regs[1] = VA(dst);

            z52_hv_rate_before(regs);
            z52_hv_rate_after(regs);

            assert(dst[2] == 0x0A00u);
        }
    }

    assert(ST->rate_fixes == 6u);

    key[3] = 9u;
    dst[2] = 0x0870u;

    z52_hv_rate_before(regs);
    z52_hv_rate_after(regs);

    assert(dst[2] == 0x0870u);
    assert(ST->rate_fixes == 6u);

    g_hv_handle++;

    assert(z52_hv_session_active(ST) == 0u);

    key[3] = 6u;

    z52_hv_rate_before(regs);
    z52_hv_rate_after(regs);

    assert(dst[2] == 0x0870u);
}

static void test_shared_sensor_hooks(void) {
    reset_fixture();
    open_session();

    uint64_t regs[32] = {0};
    uint32_t spec[2] = {6u, 4u};
    uint16_t dims[2] = {6064u, 3432u};

    regs[2] = VA(spec);

    z52_hv_plan_before(regs);

    regs[0] = FW_OG_REC6_VA;
    z52_hv_plan_after(regs);

    assert(ST->rec6_swapped == 1u);
    assert(ST->sensor_fixes == 1u);

    regs[0] = VA(spec);
    regs[1] = VA(dims);

    z52_hv_dims_before(regs);

    regs[0] = 1ULL;
    z52_hv_dims_after(regs);

    assert(dims[0] == 6064u);
    assert(dims[1] == 4040u);
    assert(ST->sensor_fixes == 2u);

    dims[1] = 3432u;
    spec[1] = 3u;

    regs[0] = VA(spec);
    regs[1] = VA(dims);

    z52_hv_dims_before(regs);

    regs[0] = 1ULL;
    z52_hv_dims_after(regs);

    assert(dims[1] == 3432u);

    hv_wr16(FW_OG_SENS_COPY1_VA + 6ULL, 6064u);

    regs[0] = FW_OG_SENS_COPY2_VA;
    regs[1] = FW_OG_REC6_VA + 0x19CULL;
    regs[2] = FW_OG_SENS_COPY2_LEN;

    z52_hv_sens_copy_before(regs);
    z52_hv_sens_copy_after(regs);

    assert(hv_rd16(FW_OG_SENS_COPY1_VA + 2ULL) == 4040u);
    assert(hv_rd16(FW_OG_SENS_COPY2_VA + 2ULL) == 4040u);
    assert(hv_rd16(FW_OG_SENS_COPY2_VA + 0x58ULL) == 4040u);
    assert(memcmp(g_sens2 + 0x66, g_blk_open, 16u) == 0);
    assert(ST->sensor_fixes == 3u);

    uint32_t cls[2] = {5u, 7u};

    regs[0] = VA(cls);
    z52_hv_cls_before(regs);

    regs[0] = 9ULL;
    z52_hv_cls_after(regs);

    assert(regs[0] == 8ULL);
    assert(ST->sensor_fixes == 4u);

    cls[1] = 4u;

    regs[0] = VA(cls);
    z52_hv_cls_before(regs);

    regs[0] = 9ULL;
    z52_hv_cls_after(regs);

    assert(regs[0] == 9ULL);

    regs[17] = 5000ULL;
    z52_hv_size_6k_tail(regs);

    assert(regs[1] == 3598ULL);
    assert(regs[3] == 3598ULL);
    assert(regs[2] == 2560ULL);
    assert(regs[20] == 4040ULL);
}

static void check_frontend_geometry(uint32_t open) {
    uint64_t regs[32] = {0};
    uint32_t spec[2] = {6u, 4u};
    uint16_t dims[2] = {6064u, 3432u};
    uint32_t cls[2] = {5u, 7u};
    uint16_t rows = open ? 4040u : 3432u;
    const uint16_t *block = open ? g_blk_open : g_blk_stock;
    uint32_t fixes = ST->sensor_fixes;
    uint32_t windows = ST->window_fixes;
    uint8_t original_rec6[sizeof(g_rec6)];
    uint8_t original_sens1[sizeof(g_sens1)];
    uint8_t original_sens2[sizeof(g_sens2)];

    assert(z52_hv_session_active(ST) == open);
    assert(z52_hv_frontend_active(ST) == open);
    assert(ST->applied_og == open);
    assert(ST->rec6_swapped == open);
    assert(ST->nctg_swapped == open);
    assert(g_nctg_101_ptr ==
           (open ? VA(&z52_hv_nctg_101_wrap)
                 : FW_HV_NCTG_101_STOCK_VA));

    assert(hv_rd16(FW_OG_REC6_VA + 6ULL) == 6064u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == rows);
    assert(hv_rd16(FW_OG_REC6_VA + 0x19EULL) == rows);
    assert(hv_rd16(FW_OG_REC6_VA + 0x1F4ULL) == rows);
    assert(memcmp(g_rec6 + 0x202, block, 16u) == 0);

    /* A valid FX 6K plan must respect the current pool ownership. */
    memcpy(original_rec6, g_rec6, sizeof(g_rec6));

    regs[2] = VA(spec);
    z52_hv_plan_before(regs);
    assert(ST->saved_plan_spec[g_cpu] ==
           (open ? VA(spec) : 0ULL));

    regs[0] = FW_OG_REC6_VA;
    z52_hv_plan_after(regs);

    assert(regs[0] == FW_OG_REC6_VA);
    assert(ST->saved_plan_spec[g_cpu] == 0ULL);
    assert(ST->rec6_swapped == open);
    assert(memcmp(original_rec6, g_rec6, sizeof(g_rec6)) == 0);
    assert(ST->sensor_fixes == fixes + open);

    regs[0] = VA(spec);
    regs[1] = VA(dims);
    z52_hv_dims_before(regs);

    regs[0] = 1ULL;
    z52_hv_dims_after(regs);

    assert(dims[0] == 6064u);
    assert(dims[1] == rows);
    assert(ST->sensor_fixes == fixes + 2u * open);

    /* Seed both copies with the stock sensor geometry. */
    hv_wr16(FW_OG_SENS_COPY1_VA + 6ULL, 6064u);
    hv_wr16(FW_OG_SENS_COPY1_VA + 2ULL, 3432u);
    hv_wr16(FW_OG_SENS_COPY2_VA + 2ULL, 3432u);
    hv_wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 3432u);
    memcpy(g_sens2 + 0x66, g_blk_stock, 16u);

    memcpy(original_sens1, g_sens1, sizeof(g_sens1));
    memcpy(original_sens2, g_sens2, sizeof(g_sens2));

    regs[0] = FW_OG_SENS_COPY2_VA;
    regs[1] = FW_OG_REC6_VA + 0x19CULL;
    regs[2] = FW_OG_SENS_COPY2_LEN;

    z52_hv_sens_copy_before(regs);
    z52_hv_sens_copy_after(regs);

    assert(hv_rd16(FW_OG_SENS_COPY1_VA + 2ULL) == rows);
    assert(hv_rd16(FW_OG_SENS_COPY2_VA + 2ULL) == rows);
    assert(hv_rd16(FW_OG_SENS_COPY2_VA + 0x58ULL) == rows);
    assert(memcmp(g_sens2 + 0x66, block, 16u) == 0);
    assert(ST->sensor_fixes == fixes + 3u * open);

    if (!open) {
        assert(memcmp(original_sens1, g_sens1,
                      sizeof(g_sens1)) == 0);
        assert(memcmp(original_sens2, g_sens2,
                      sizeof(g_sens2)) == 0);
    }

    memset(regs, 0, sizeof(regs));
    regs[1] = 3240ULL;
    regs[2] = 2160ULL;
    regs[3] = 3240ULL;
    regs[14] = 14ULL;
    regs[16] = 3402ULL;
    regs[17] = 5760ULL;
    regs[20] = 3432ULL;

    z52_hv_size_6k_tail(regs);

    assert(regs[1] == (open ? 3840ULL : 3240ULL));
    assert(regs[2] == (open ? 2560ULL : 2160ULL));
    assert(regs[3] == (open ? 3840ULL : 3240ULL));
    assert(regs[14] == (open ? 4ULL : 14ULL));
    assert(regs[16] == (open ? 4032ULL : 3402ULL));
    assert(regs[17] == 5760ULL);
    assert(regs[20] == rows);
    assert(ST->sensor_fixes == fixes + 4u * open);

    regs[0] = VA(cls);
    z52_hv_cls_before(regs);

    regs[0] = 9ULL;
    z52_hv_cls_after(regs);

    assert(regs[0] == (open ? 8ULL : 9ULL));
    assert(ST->sensor_fixes == fixes + 5u * open);

    /* The encoder pair must agree with the frontend geometry. */
    regs[0] = FW_HV_SIZE_UHD;
    z52_hv_pair_before(regs);

    uint16_t stock_pair[2] = {3840u, 2160u};
    regs[0] = VA(stock_pair);
    z52_hv_pair_after(regs);

    if (!open) {
        assert(regs[0] == VA(stock_pair));
    }

    assert(hv_rd16(regs[0]) == 3840u);
    assert(hv_rd16(regs[0] + 2ULL) ==
           (open ? 2560u : 2160u));

    /* Check refresh before the window callback consumes the change. */
    assert(ST->window_og == 0u);
    regs[24] = 0x10ULL;
    z52_hv_view_mask_before(regs);
    assert(regs[24] == (open ? 0x18ULL : 0x10ULL));

    regs[0] = 1ULL;
    regs[1] = 1ULL;
    z52_hv_window_before(regs);

    assert(regs[0] == 1ULL);
    assert(regs[1] == (open ? 0ULL : 1ULL));
    assert(ST->window_og == open);
    assert(ST->window_fixes == windows + open);

    regs[24] = 0x20ULL;
    z52_hv_view_mask_before(regs);
    assert(regs[24] == 0x20ULL);
}

static void test_dx_guard_in_compare_and_apply(void) {
    reset_fixture();
    g_img_area = FW_HV_IMG_AREA_FX;
    open_session();
    apply_cfg();

    assert(ST->applied_og == 1u);
    assert(ST->rec6_swapped == 1u);
    assert(ST->nctg_swapped == 1u);
    assert(ST->dx_blocked == 0u);
    assert(ST->replan_needed == 0u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 4040u);
    assert(g_nctg_101_ptr == VA(&z52_hv_nctg_101_wrap));

    /* Automatic DX crop can differ from the FX menu selection. */
    set_cfg(3u, 3u);
    assert(g_img_area == FW_HV_IMG_AREA_FX);
    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->dx_blocked == 1u);
    assert(ST->replan_mark == 1u);
    assert(ST->replan_requests == 1u);
    assert(ST->applied_og == 1u);
    assert(z52_hv_frontend_active(ST) == 0u);
    assert(compare_cfg(0ULL) == 0ULL);

    apply_cfg();

    assert(ST->dx_blocked == 1u);
    assert(ST->latch == 0u);
    assert(ST->token == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 3432u);

    check_frontend_geometry(0u);

    z52_hv_menu_pick(1u);
    assert(ST->dx_blocked == 1u);
    assert(ST->replan_needed == 1u);
    assert(z52_hv_is_eligible(ST) == 0u);
    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_mark == 0u);
    assert(ST->replan_requests == 1u);

    z52_hv_menu_pick(0u);
    assert(ST->dx_blocked == 1u);
    z52_hv_menu_pick(1u);
    assert(ST->dx_blocked == 1u);
    assert(compare_cfg(0ULL) == 0ULL);

    /* Compare observes the incoming FX crop and permits one retry. */
    set_cfg(FW_HV_CFG_AREA_FX, 3u);
    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->dx_blocked == 0u);
    assert(z52_hv_is_eligible(ST) == 1u);
    assert(ST->latch == 0u);
    assert(ST->replan_mark == 1u);
    assert(compare_cfg(0ULL) == 0ULL);

    /* Apply must refresh the crop independently of compare. */
    set_cfg(3u, 3u);
    apply_cfg();
    assert(ST->dx_blocked == 1u);
    assert(ST->applied_og == 0u);

    set_cfg(FW_HV_CFG_AREA_FX, 3u);
    apply_cfg();
    assert(ST->dx_blocked == 0u);
    assert(z52_hv_is_eligible(ST) == 1u);
    assert(ST->latch == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->replan_needed == 0u);
}

static void test_no_half_switch_without_pool50_latch(void) {
    reset_fixture();
    z52_hv_menu_pick(0u);
    apply_cfg();

    /* Stock LiveView already owns a five-slot Pool 0x50. */
    g_hv_flag = 1u;
    hv_wr32(VA(g_pool_node) + 0x10ULL,
            FW_HV_SLOT_STOCK * FW_HV_COUNT_STOCK);
    hv_wr32(VA(g_pool_node) + 0x18ULL, FW_HV_SLOT_STOCK);
    hv_wr32(VA(g_pool_node) + 0x1CULL, FW_HV_COUNT_STOCK);

    assert(ST->latch == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->replan_needed == 0u);

    z52_hv_menu_pick(1u);

    assert(z52_hv_is_eligible(ST) == 1u);
    assert(z52_hv_frontend_active(ST) == 0u);
    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 0u);

    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->replan_mark == 1u);
    assert(ST->replan_requests == 1u);
    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_requests == 1u);

    reject_reservation(VA(g_cfg), 5u);

    assert(g_hv_flag == 1u);
    assert(ST->latch == 0u);
    assert(ST->token == 0u);
    assert(ST->resv_fixes == 0u);
    assert(z52_hv_frontend_active(ST) == 0u);

    apply_cfg();

    assert(ST->latch == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 3432u);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    assert(compare_cfg(0ULL) == 0ULL);
    z52_hv_tick();
    assert(compare_cfg(0ULL) == 0ULL);
    assert(ST->replan_requests == 1u);
    assert(ST->replan_needed == 0u);

    check_frontend_geometry(0u);

    /* Stock releases the pool and the next reservation latches. */
    g_hv_flag = 0u;
    setup_node();
    open_session();

    assert(ST->latch == 1u);
    assert(ST->resv_fixes == 1u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->replan_needed == 1u);
    assert(ST->replan_mark == 0u);

    assert(compare_cfg(0ULL) == 1ULL);
    assert(ST->replan_mark == 2u);
    assert(ST->replan_requests == 2u);
    assert(compare_cfg(0ULL) == 0ULL);

    apply_cfg();

    assert(ST->applied_og == 1u);
    assert(ST->rec6_swapped == 1u);
    assert(ST->nctg_swapped == 1u);
    assert(ST->replan_needed == 0u);
    assert(ST->replan_mark == 0u);
    assert(hv_rd16(FW_OG_REC6_VA + 0x002ULL) == 4040u);
    assert(g_nctg_101_ptr == VA(&z52_hv_nctg_101_wrap));
    assert(compare_cfg(0ULL) == 0ULL);

    check_frontend_geometry(1u);
}

static void test_window_og_reset_on_leaving_h265(void) {
    reset_fixture();
    open_session();
    apply_cfg();

    uint64_t regs[32] = {0};

    assert(ST->applied_og == 1u);

    regs[0] = 1ULL;
    regs[1] = 1ULL;
    z52_hv_window_before(regs);

    assert(regs[1] == 0ULL);
    assert(ST->window_og == 1u);

    /* Path A: H.265 3:2 -> N-RAW -> H.265 3:2. */
    g_vft = 6u;
    regs[0] = 1ULL;
    regs[1] = 1ULL;
    z52_hv_window_before(regs);

    assert(ST->window_og == 0u);
    assert(regs[1] == 1ULL);

    ST->window_og = 1u;
    z52_hv_tick();
    assert(ST->window_og == 0u);

    ST->window_og = 1u;
    set_cfg(FW_HV_CFG_AREA_FX, 6u);
    regs[0] = VA(g_cfg);
    z52_hv_apply_release(regs);

    assert(ST->window_og == 0u);
    assert(ST->latch == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);

    g_vft = 3u;
    set_cfg(FW_HV_CFG_AREA_FX, 3u);
    g_hv_flag = 0u;
    open_session();
    apply_cfg();

    assert(ST->applied_og == 1u);
    assert(ST->window_og == 0u);

    regs[24] = 0x10ULL;
    z52_hv_view_mask_before(regs);
    assert(regs[24] == 0x18ULL);

    regs[0] = 1ULL;
    regs[1] = 1ULL;
    z52_hv_window_before(regs);

    assert(regs[1] == 0ULL);
    assert(ST->window_og == 1u);

    /* Path B: Photo mode retains the H.265 movie file type. */
    g_shoot_mode = 0u;
    assert(g_vft == 3u);

    regs[0] = 0ULL;
    regs[1] = 0ULL;
    z52_hv_window_before(regs);

    assert(ST->window_og == 0u);
    assert(regs[0] == 0ULL);
    assert(regs[1] == 0ULL);

    ST->window_og = 1u;
    z52_hv_tick();
    assert(ST->window_og == 0u);

    ST->window_og = 1u;
    assert(hv_rd32(VA(g_cfg) + 0x38CULL) == 3u);
    regs[0] = VA(g_cfg);
    z52_hv_apply_release(regs);

    assert(ST->window_og == 0u);
    assert(ST->latch == 0u);
    assert(ST->applied_og == 0u);
    assert(ST->rec6_swapped == 0u);
    assert(ST->nctg_swapped == 0u);

    g_shoot_mode = 1u;
    g_hv_flag = 0u;
    open_session();
    apply_cfg();

    assert(ST->applied_og == 1u);
    assert(ST->window_og == 0u);

    regs[24] = 0x20ULL;
    z52_hv_view_mask_before(regs);
    assert(regs[24] == 0x28ULL);
}

int main(void) {
    test_abi_and_persistence();
    test_eligibility();
    test_reservation_early_exits();
    test_pool49_and_vft();
    test_dx_propagation_and_recovery();
    test_migration_and_failed_reservations();
    test_nested_reservation();
    test_idle_slot_recovery();
    test_descriptor_whitelists();
    test_stop_survival();
    test_nctg_ownership_and_wrapper();
    test_foreign_rec6_and_nraw_guard();
    test_replan_and_window();
    test_pair_readout_and_rate();
    test_shared_sensor_hooks();
    test_dx_guard_in_compare_and_apply();
    test_no_half_switch_without_pool50_latch();
    test_window_og_reset_on_leaving_h265();

    printf("H265_OG_HOST_OK\n");
    return 0;
}
"""

        with tempfile.TemporaryDirectory() as td:
            mock_dir = Path(td)

            # The harness supplies these dependencies directly. Empty
            # include files also make the test independent of their real
            # include guards and target-specific inline assembly.
            for header in (
                "z52_gate.h",
                "z52_settings.h",
                "z52_og_addrs.h",
                "z52_mem.h",
                "z52_rtos.h",
                "z52_cam_state.h",
                "z52_ram_slots.h",
            ):
                (mock_dir / header).write_text(
                    "/* Host dependency provided by harness. */\n",
                    encoding="utf-8",
                )

            include_dirs = [
                mock_dir,
                FEAT_DIR,
                FW_DIR,
            ]

            # Check the combined host translation unit under strict
            # diagnostics independently of the shared execution helper.
            harness_path = mock_dir / "h265_host_strict.c"
            harness_path.write_text(harness, encoding="utf-8")

            command = [
                "clang",
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsyntax-only",
            ]

            for directory in include_dirs:
                command.extend(["-I", str(directory)])

            command.append(str(harness_path))

            strict_result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(
                strict_result.returncode,
                0,
                strict_result.stdout + strict_result.stderr,
            )

            res = compile_and_run_host_c(
                self,
                harness,
                include_dirs=include_dirs,
                ram_slots={"h265_opengate": (0, 512)},
                exe_name="test_h265_opengate",
            )

            self.assertIn("H265_OG_HOST_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()

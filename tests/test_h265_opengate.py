"""Host unit tests for H.265 3:2 OpenGate (3840x2560 8/10-bit 24/25/30p) feature."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from features.video.h265_opengate.feature import H265OpengateFeature
from firmware.z52_c120.settings_catalog import SNOR_KEY_LAYOUT
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.image import ROOT
from z52patch.plan import plan_build
from z52patch.settings_gen import generate_settings_header
from z52patch.slots import slots_for_profile

FW_DIR = ROOT / "firmware" / "z52_c120"
FEAT_DIR = ROOT / "features" / "video" / "h265_opengate"


class TestH265OpengateFeature(unittest.TestCase):
    def test_metadata_and_hooks(self) -> None:
        feat = H265OpengateFeature()
        self.assertEqual(feat.name, "h265_opengate")
        self.assertEqual(feat.domain, "video")
        self.assertTrue(feat.debug_only)
        self.assertEqual(feat.ram_bytes, 512)
        self.assertEqual(len(feat.settings()), 1)
        self.assertEqual(feat.settings()[0].key, "h265_opengate.mode")
        self.assertEqual(feat.settings()[0].key_id, 0x0901)
        snor_slot = SNOR_KEY_LAYOUT["h265_opengate.mode"]
        self.assertEqual((snor_slot["word"], snor_slot["shift"], snor_slot["mask"]), (2, 2, 0x1))
        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].target, "video")
        hooks = feat.hooks()
        # 23 H.265 sites + shared sensor/AF/LV hooks
        self.assertGreaterEqual(len(hooks), 60)

    def test_release_loader_zero_drift_and_lv_apply_ordering(self) -> None:
        rel_ids = {s.id for s in slots_for_profile("release")}
        dbg_ids = {s.id for s in slots_for_profile("debug")}
        for sid in range(70, 78):
            self.assertNotIn(sid, rel_ids)
            self.assertIn(sid, dbg_ids)
        with self.assertRaisesRegex(ValueError, "Release build rejects debug_only feature"):
            plan_build(["gate", "h265_opengate"], mode="static", profile="release")
        plan = plan_build(["gate", "nraw_opengate", "h265_opengate"], mode="dynamic", profile="debug")
        lv_apply_hooks = [h for h in plan.hook_specs if h.fn in ("z52_hv_apply_release", "z52_og_apply_before", "z52_hv_apply_acquire")]
        lv_apply_hooks.sort(key=lambda h: h.priority)
        self.assertEqual([h.fn for h in lv_apply_hooks], ["z52_hv_apply_release", "z52_og_apply_before", "z52_hv_apply_acquire"])

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro(self) -> None:
        plan = plan_build(["gate", "h265_opengate"], mode="dynamic", profile="debug")
        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)
            generate_settings_header(plan.settings, gen_dir / "z52_settings_gen.h")
            assert_aarch64_pure_ro(
                self,
                [FEAT_DIR / "h265_opengate.c", FEAT_DIR / "h265_hooks.c"],
                include_dirs=[FW_DIR, FEAT_DIR, gen_dir, *RUNTIME_INCLUDE_DIRS],
                ram_slots={"h265_opengate": (0x0A165F9000, 512)},
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_host_c_h265_opengate_logic(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Host mock backing memory for all Z5 II H.265 OG target VAs */
static uint8_t  g_state_mem[512] __attribute__((aligned(64)));
static uint32_t g_shoot_mode = 1u;
static uint32_t g_vft = 3u;     /* H.265 10-bit */
static uint32_t g_size8 = 2u;   /* UHD */
static uint32_t g_rate8 = 6u;   /* 30p */
static uint32_t g_size10 = 2u;  /* UHD */
static uint32_t g_rate10 = 8u;  /* 24p */
static uint32_t g_img_area = 0u;   /* FX */
static uint32_t g_evr = 0u;        /* Electronic VR OFF */
static uint32_t g_hires_zoom = 0u; /* Hi-Res Zoom OFF */
static uint32_t g_hv_mode = 2u; /* Mode 2 */
static uint8_t  g_hv_flag = 0u;
static uint32_t g_hv_handle = 0x00500001u;
static uint64_t g_hv_base = 0x0A20000000ULL;
static uint8_t  g_rec50[0x20];
static uint64_t g_table2_entries[0x290 / 8];
static uint64_t g_table2_ptr;
static uint64_t g_pool50_tbl[16];
static uint8_t  g_pool_node[0x40];
static uint64_t g_nctg_101_ptr = 0x406DB824ULL;
static uint8_t  g_rec6[0x240];
static uint16_t g_blk_open[8]  = {781, 512, 1792, 12, 12, 12, 153, 0};
static uint16_t g_blk_stock[8] = {781, 257, 517, 12, 12, 12, 5, 0};
static uint8_t  g_sens1[0x20];
static uint8_t  g_sens2[0x80];
static uint32_t g_lv_mode = 0u, g_lv_phase = 0u;
static uint32_t g_persist_val = 0u;

#define Z52_RAM_H265_OPENGATE_VA   ((uint64_t)(uintptr_t)g_state_mem)
#define Z52_RAM_H265_OPENGATE_SIZE 512u
#define FW_OG_SHOOT_MODE_VA        ((uint64_t)(uintptr_t)&g_shoot_mode)
#define FW_OG_LV_MODE_VA           ((uint64_t)(uintptr_t)&g_lv_mode)
#define FW_OG_LV_PHASE_VA          ((uint64_t)(uintptr_t)&g_lv_phase)
#define FW_OG_REC6_VA              ((uint64_t)(uintptr_t)g_rec6)
#define FW_OG_BLOCK_OPEN_VA        ((uint64_t)(uintptr_t)g_blk_open)
#define FW_OG_BLOCK_STOCK_VA       ((uint64_t)(uintptr_t)g_blk_stock)
#define FW_OG_SENS_COPY1_VA        ((uint64_t)(uintptr_t)g_sens1)
#define FW_OG_SENS_COPY2_VA        ((uint64_t)(uintptr_t)g_sens2)
#define FW_OG_SENS_COPY2_LEN       0x78u

#define FW_HV_VIDEO_FILE_TYPE_VA   ((uint64_t)(uintptr_t)&g_vft)
#define FW_HV_SIZE8_VA             ((uint64_t)(uintptr_t)&g_size8)
#define FW_HV_RATE8_VA             ((uint64_t)(uintptr_t)&g_rate8)
#define FW_HV_SIZE10_VA            ((uint64_t)(uintptr_t)&g_size10)
#define FW_HV_RATE10_VA            ((uint64_t)(uintptr_t)&g_rate10)
#define FW_HV_IMG_AREA_VA          ((uint64_t)(uintptr_t)&g_img_area)
#define FW_HV_EVR_VA               ((uint64_t)(uintptr_t)&g_evr)
#define FW_HV_HIRES_ZOOM_VA        ((uint64_t)(uintptr_t)&g_hires_zoom)
#define FW_HV_VFT_H265_8BIT        2u
#define FW_HV_VFT_H265_10BIT       3u
#define FW_HV_SIZE_UHD             2u
#define FW_HV_IMG_AREA_FX          0u
#define FW_HV_CFG_AREA_FX          2u
#define FW_HV_MODE_VA              ((uint64_t)(uintptr_t)&g_hv_mode)
#define FW_HV_TABLE2_VA            ((uint64_t)(uintptr_t)&g_table2_ptr)
#define FW_HV_BASE_WORD_VA         ((uint64_t)(uintptr_t)&g_hv_base)
#define FW_HV_FLAG_VA              ((uint64_t)(uintptr_t)&g_hv_flag)
#define FW_HV_HANDLE_VA            ((uint64_t)(uintptr_t)&g_hv_handle)
#define FW_HV_POOL50_VA            ((uint64_t)(uintptr_t)g_pool50_tbl)
#define FW_HV_REC50_AT             0x280u
#define FW_HV_REC50_VA             ((uint64_t)(uintptr_t)g_rec50)
#define FW_HV_SLOT_WORD_VA         (FW_HV_REC50_VA + 8ULL)
#define FW_HV_SLOT_STOCK           0x009F3400u
#define FW_HV_SLOT_OPEN            0x00BB5600u
#define FW_HV_COUNT_STOCK          5u
#define FW_HV_COUNT_OPEN           4u
#define FW_HV_NCTG_101_PTR_VA      ((uint64_t)(uintptr_t)&g_nctg_101_ptr)
#define FW_HV_NCTG_101_STOCK_VA    0x406DB824ULL

#define Z52_OG_ADDRS_H
#define Z52_H265_OG_ADDRS_H
#define Z52_RAM_SLOTS_H
#define Z52_MEM_H
#define Z52_GATE_H
#define Z52_SETTINGS_H

#define Z52_FEAT_OPENGATE_H265 (1u << 14)
#define Z52_SETTING_STATUS_VALID 1
static int g_feat_enabled = 1;
static uint64_t z52_mem_to_pa(uint64_t va, uint64_t len) { (void)len; return va ? va : 0ULL; }
static int z52_feature_enabled(uint32_t bit) { (void)bit; return g_feat_enabled; }
static void z52_gate_arm_from_menu(void) {}
static int z52_setting_read_h265_opengate_mode(uint32_t *out) { *out = g_persist_val; return 1; }
static int z52_setting_set_h265_opengate_mode(uint32_t v) { g_persist_val = v; return 1; }

#include "h265_opengate.c"
#include "h265_hooks.c"

int main(void) {
    /* Setup mock Mode-2 Pool 0x50 & REC6 */
    g_table2_ptr = (uint64_t)(uintptr_t)g_table2_entries;
    g_table2_entries[0x280 / 8] = (uint64_t)(uintptr_t)g_rec50;
    *(uint32_t *)(g_rec50 + 8) = FW_HV_SLOT_STOCK;
    *(uint16_t *)(g_rec6 + 6) = 6064u;
    *(uint16_t *)(g_rec6 + 0x002) = 3432u;
    *(uint16_t *)(g_rec6 + 0x19E) = 3432u;
    *(uint16_t *)(g_rec6 + 0x1F4) = 3432u;
    memcpy(g_rec6 + 0x202, g_blk_stock, 16);

    z52_hv_init();
    z52_hv_menu_pick(Z52_H265_OG_3840_2560);
    assert(z52_hv_menu_get() == 1u);
    assert(g_persist_val == 1u);

    /* 0. Test Zf-style safety guards: DX area, Electronic VR ON, Hi-Res Zoom ON, runtime DX lens */
    uint8_t cfg[0x3A0];
    memset(cfg, 0, sizeof(cfg));
    *(uint32_t *)(cfg + 0x008) = 2u; /* FX runtime area */
    *(uint32_t *)(cfg + 0x38C) = 3u; /* H.265 10-bit */
    uint64_t regs[32];

    /* Guard A: DX image area selected */
    g_img_area = 1u;
    memset(regs, 0, sizeof(regs));
    regs[0] = (uint64_t)(uintptr_t)cfg; regs[1] = 5u;
    z52_hv_resv_before(regs);
    assert(regs[1] == 5u && *(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_STOCK);
    g_img_area = 0u;

    /* Guard B: Electronic VR ON */
    g_evr = 1u;
    regs[0] = (uint64_t)(uintptr_t)cfg; regs[1] = 5u;
    z52_hv_resv_before(regs);
    assert(regs[1] == 5u && *(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_STOCK);
    g_evr = 0u;

    /* Guard C: Hi-Res Zoom ON */
    g_hires_zoom = 1u;
    regs[0] = (uint64_t)(uintptr_t)cfg; regs[1] = 5u;
    z52_hv_resv_before(regs);
    assert(regs[1] == 5u && *(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_STOCK);
    g_hires_zoom = 0u;

    /* Guard D: Runtime DX lens auto-crop (cfg +0x08 == 3) */
    *(uint32_t *)(cfg + 0x008) = 3u;
    regs[0] = (uint64_t)(uintptr_t)cfg; regs[1] = 5u;
    z52_hv_resv_before(regs);
    assert(regs[1] == 5u && *(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_STOCK);
    assert(z52_h265_og_state()->guard_skips == 4u);
    *(uint32_t *)(cfg + 0x008) = 2u; /* Back to FX */

    /* 1. Test hv_resv: 5x0x9F3400 -> 4x0xBB5600, verify restore & latch */
    memset(regs, 0, sizeof(regs));
    regs[0] = (uint64_t)(uintptr_t)cfg;
    regs[1] = 5u;
    z52_hv_resv_before(regs);
    assert(regs[1] == 4u);
    assert(*(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_OPEN);

    /* Simulate stock allocator admitting 4 x 0xBB5600 node */
    g_hv_flag = 1u;
    *(uint32_t *)(g_pool_node + 0x00) = g_hv_handle;
    *(uint64_t *)(g_pool_node + 0x08) = g_hv_base;
    *(uint32_t *)(g_pool_node + 0x10) = FW_HV_SLOT_OPEN * 4u;
    *(uint32_t *)(g_pool_node + 0x18) = FW_HV_SLOT_OPEN;
    *(uint32_t *)(g_pool_node + 0x1C) = 4u;
    g_pool50_tbl[1 + (g_hv_handle & 0xFFFFu)] = (uint64_t)(uintptr_t)g_pool_node;
    regs[0] = 1u;
    z52_hv_resv_after(regs);
    assert(*(uint32_t *)(g_rec50 + 8) == FW_HV_SLOT_STOCK);
    assert(z52_h265_og_state()->latch == 1u);
    assert(z52_h265_og_state()->resv_fixes == 1u);

    /* 2. Test hv_pair: class 2 -> {3840, 2560} */
    regs[0] = 2u;
    z52_hv_pair_before(regs);
    regs[0] = 0x1234ULL;
    z52_hv_pair_after(regs);
    const uint16_t *pair = (const uint16_t *)(uintptr_t)regs[0];
    assert(pair[0] == 3840u && pair[1] == 2560u);

    /* 3. Test hv_reg (8-bit & 10-bit) and hv_bld */
    uint8_t desc[0x40];
    memset(desc, 0, sizeof(desc));
    *(uint16_t *)(desc + 0x30) = 0x870u;
    *(uint16_t *)(desc + 0x24) = 0x1400u;
    *(uint32_t *)(desc + 0x20) = 0x00A8C000u;
    regs[1] = (uint64_t)(uintptr_t)desc;
    z52_hv_reg_before(regs);
    assert(*(uint16_t *)(desc + 0x30) == 0xA00u);
    assert(*(uint32_t *)(desc + 0x20) == 0x00C80000u);
    assert(*(uint32_t *)(desc + 0x28) == 0x00640000u);

    memset(desc, 0, sizeof(desc));
    *(uint32_t *)(desc + 0x30) = 0x880u;
    *(uint32_t *)(desc + 0x20) = 0x00550000u;
    *(uint32_t *)(desc + 0x28) = 0x00AA0000u;
    regs[1] = (uint64_t)(uintptr_t)desc;
    z52_hv_bld_before(regs);
    assert(*(uint32_t *)(desc + 0x30) == 0xA00u);
    assert(*(uint32_t *)(desc + 0x20) == 0x00640000u);
    assert(*(uint32_t *)(desc + 0x28) == 0x00C80000u);

    /* 4. Test hv_stop: 2560-row surface -> class 2 */
    uint8_t surf[0x20];
    memset(surf, 0, sizeof(surf));
    *(uint32_t *)(surf + 0x04) = 77u;
    *(uint16_t *)(surf + 0x12) = 0xA00u;
    regs[0] = 77u;
    regs[1] = 3u;
    regs[23] = (uint64_t)(uintptr_t)surf;
    z52_hv_stop_before(regs);
    assert(regs[1] == 2u);

    /* 5. Test hv_ead0 & hv_eb14: Z5 II area 2 {6064, 3432} -> {6064, 4040} */
    uint32_t in_q[4] = {0u, 2u, 0u, 0u};
    uint16_t out_wh[2] = {6064u, 3432u};
    regs[0] = (uint64_t)(uintptr_t)in_q;
    regs[1] = (uint64_t)(uintptr_t)out_wh;
    z52_hv_ead0_before(regs);
    z52_hv_ead0_after(regs);
    assert(out_wh[0] == 6064u && out_wh[1] == 4040u);

    out_wh[1] = 3432u;
    z52_hv_eb14_before(regs);
    z52_hv_eb14_after(regs);
    assert(out_wh[0] == 6064u && out_wh[1] == 4040u);

    /* 6. Test hv_rate: HEVC 10-bit UHD 24p 0x870 -> 0xA00 */
    uint32_t rkey[4] = {1u, 1u, 2u, 8u};
    uint32_t rdst[9] = {1u, (3840u << 16) | 10u, 0x870u, 24000u, 1001u, 0u, 1u, 225000000u, 1u};
    regs[0] = (uint64_t)(uintptr_t)rkey;
    regs[1] = (uint64_t)(uintptr_t)rdst;
    z52_hv_rate_before(regs);
    z52_hv_rate_after(regs);
    assert(rdst[2] == 0xA00u);

    /* 7. Test hv_size_6k_tail (AF coords) & hv_window (LCD/EVF 3:2, HDMI untouched) */
    regs[17] = 5760u;
    z52_hv_size_6k_tail(regs);
    assert(regs[2] == 2560u && regs[1] == 3840u && regs[20] == 4040u);

    regs[0] = 0u; regs[1] = 1u;
    z52_hv_window_before(regs);
    assert(regs[1] == 0u);
    regs[0] = 4u; regs[1] = 1u; /* HDMI must stay untouched */
    z52_hv_window_before(regs);
    assert(regs[1] == 1u);

    /* 8. Test H.265 3:2 <-> N-RAW 3:2 lv_apply priority 40/50/60 handoff (zero REC6 clobber) */
    uint8_t lv_ctx[0x3A0];
    memset(lv_ctx, 0, sizeof(lv_ctx));
    *(uint32_t *)(lv_ctx + 0x38C) = 3u; /* H.265 10-bit */
    regs[0] = (uint64_t)(uintptr_t)lv_ctx;
    z52_hv_apply_release(regs);
    z52_hv_apply_acquire(regs);
    assert(*(uint16_t *)(g_rec6 + 0x002) == 4040u);
    assert(memcmp(g_rec6 + 0x202, g_blk_open, 16) == 0);
    assert(g_nctg_101_ptr != FW_HV_NCTG_101_STOCK_VA);
    assert(z52_h265_og_state()->rec6_swapped == 1u && z52_h265_og_state()->nctg_swapped == 1u);

    /* Switch H.265 3:2 -> N-RAW 3:2: priority 40 restores stock 3432 + NCTG before N-RAW (50) sets 4040 */
    g_vft = 5u;
    *(uint32_t *)(lv_ctx + 0x38C) = 5u;
    z52_hv_apply_release(regs);
    assert(*(uint16_t *)(g_rec6 + 0x002) == 3432u);
    assert(memcmp(g_rec6 + 0x202, g_blk_stock, 16) == 0);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);
    assert(z52_h265_og_state()->rec6_swapped == 0u && z52_h265_og_state()->nctg_swapped == 0u);
    /* Simulate N-RAW OpenGate (priority 50) installing 4040 + BLOCK_OPEN */
    *(uint16_t *)(g_rec6 + 0x002) = 4040u;
    *(uint16_t *)(g_rec6 + 0x19E) = 4040u;
    *(uint16_t *)(g_rec6 + 0x1F4) = 4040u;
    memcpy(g_rec6 + 0x202, g_blk_open, 16);
    /* Priority 60 + subsequent hv_tick must NOT clobber N-RAW's REC6 */
    z52_hv_apply_acquire(regs);
    z52_hv_tick();
    assert(*(uint16_t *)(g_rec6 + 0x002) == 4040u);
    assert(memcmp(g_rec6 + 0x202, g_blk_open, 16) == 0);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);

    /* Switch back N-RAW 3:2 -> H.265 3:2: N-RAW (50) restores 3432, then priority 60 acquires 4040 + NCTG */
    g_vft = 3u;
    *(uint32_t *)(lv_ctx + 0x38C) = 3u;
    z52_hv_apply_release(regs);
    *(uint16_t *)(g_rec6 + 0x002) = 3432u;
    *(uint16_t *)(g_rec6 + 0x19E) = 3432u;
    *(uint16_t *)(g_rec6 + 0x1F4) = 3432u;
    memcpy(g_rec6 + 0x202, g_blk_stock, 16);
    z52_hv_apply_acquire(regs);
    assert(*(uint16_t *)(g_rec6 + 0x002) == 4040u);
    assert(g_nctg_101_ptr != FW_HV_NCTG_101_STOCK_VA);

    /* 9. Test mid-session gate disarm restores BOTH REC6 and NCTG_101_PTR cleanly */
    g_feat_enabled = 0;
    z52_hv_tick();
    assert(*(uint16_t *)(g_rec6 + 0x002) == 3432u);
    assert(memcmp(g_rec6 + 0x202, g_blk_stock, 16) == 0);
    assert(g_nctg_101_ptr == FW_HV_NCTG_101_STOCK_VA);
    assert(z52_h265_og_state()->latch == 0u && z52_h265_og_state()->nctg_swapped == 0u);
    g_feat_enabled = 1;

    printf("H265_OG_HOST_OK\n");
    return 0;
}
"""
        res = compile_and_run_host_c(
            self,
            harness,
            include_dirs=[FEAT_DIR],
            ram_slots={"h265_opengate": (0, 512)},
            exe_name="test_h265_opengate",
        )
        self.assertIn("H265_OG_HOST_OK", res.stdout)

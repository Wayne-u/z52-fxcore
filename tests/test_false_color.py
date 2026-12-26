"""Host unit tests for FalseColorFeature metadata, PageSpec, LUTs, and AArch64 link."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from features.display.false_color.feature import FalseColorFeature
from firmware.z52_c120.symbols import FW_FUNCS
from tests.helpers import compile_and_run_host_c, prepare_target_gen_dir, write_mock_ram_slots
from z52patch.image import ROOT
from z52patch.linker import compile_and_link
from z52patch.menu_gen import allocate_menu_items

FC_DIR = ROOT / "features" / "display" / "false_color"
FC_C_PATH = FC_DIR / "false_color.c"


def _parse_c_u32_array(c_text: str, sym_name: str) -> list[int]:
    m = re.search(
        rf"const\s+uint32_t\s+{re.escape(sym_name)}\[256\]\s*=\s*\{{([^}}]+)\}};",
        c_text,
        re.S,
    )
    if not m:
        raise AssertionError(f"Could not find 256-entry LUT {sym_name} in {FC_C_PATH}")
    return [int(tok, 16) for tok in re.findall(r"0x[0-9A-Fa-f]+", m.group(1))]


def _unpack_yuv422(word: int) -> tuple[int, int, int, int]:
    y0 = word & 0xFF
    y1 = (word >> 8) & 0xFF
    u = (word >> 16) & 0xFF
    v = (word >> 24) & 0xFF
    return y0, y1, u, v


class TestFalseColorFeature(unittest.TestCase):
    def test_feature_metadata(self) -> None:
        feat = FalseColorFeature()
        self.assertEqual(feat.name, "false_color")
        self.assertEqual(feat.domain, "display")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_false_color_tick")
        self.assertEqual(feat.ram_bytes, 64)
        self.assertEqual(len(feat.c_sources), 1)
        self.assertTrue(feat.c_sources[0].exists())

    def test_menu_spec(self) -> None:
        feat = FalseColorFeature()
        items = feat.menu_items()
        self.assertEqual(len(items), 2)
        spec = items[0]
        self.assertEqual(spec.id, "false_color")
        self.assertEqual(spec.title.en, "False color")
        self.assertEqual(spec.title.zh, "曝光色彩")
        self.assertEqual(spec.target, "video")
        self.assertEqual(spec.after_stock_row, 9)
        self.assertEqual(tuple(o.en for o in spec.widget.options), ("OFF", "ARRI IRE", "SmallHD IRE"))
        self.assertEqual(tuple(o.en for o in spec.widget.short_options), ("OFF", "ARRI", "SmHD"))
        self.assertEqual(spec.widget.get_fn, "z52_false_color_menu_get")
        self.assertEqual(spec.widget.pick_fn, "z52_false_color_menu_pick")
        self.assertEqual(spec.widget_kind, "choice")

        alloc = allocate_menu_items(items)
        self.assertEqual(len(alloc), 2)
        self.assertEqual(alloc[0]["title"], "False color")
        self.assertEqual(alloc[0]["title_zh"], "曝光色彩")
        self.assertEqual(alloc[0]["capacity"], 3)
        self.assertEqual(alloc[0]["sub_domain"], "video")
        self.assertEqual(alloc[1]["title"], "Photo false color")
        self.assertEqual(alloc[1]["sub_domain"], "photo")


class TestFalseColorLUTs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        text = FC_C_PATH.read_text(encoding="utf-8")
        cls.arri = _parse_c_u32_array(text, "k_z52_fc_lut_arri")
        cls.smallhd = _parse_c_u32_array(text, "k_z52_fc_lut_smallhd")

    def test_lut_lengths_and_paired_luma(self) -> None:
        self.assertEqual(len(self.arri), 256)
        self.assertEqual(len(self.smallhd), 256)
        for name, lut in (("arri", self.arri), ("smallhd", self.smallhd)):
            for i, word in enumerate(lut):
                y0, y1, _u, _v = _unpack_yuv422(word)
                self.assertEqual(y0, y1, f"{name}[{i}] must pack identical Y0==Y1 for 2x2 pair")

    def test_arri_ire_key_zones(self) -> None:
        # 0 IRE (black clip): Purple -> high U and high V
        _, _, u0, v0 = _unpack_yuv422(self.arri[0])
        self.assertGreater(u0, 180)
        self.assertGreater(v0, 150)

        # ~3 IRE (deep shadow): Blue -> very high U, low V
        _, _, u8, v8 = _unpack_yuv422(self.arri[8])
        self.assertGreater(u8, 200)
        self.assertLess(v8, 100)

        # Mid-shadow grayscale (~25 IRE, luma=64): neutral U=128, V=128, Y=64
        y64, _, u64, v64 = _unpack_yuv422(self.arri[64])
        self.assertEqual((y64, u64, v64), (64, 128, 128))

        # ~40 IRE (18% middle gray, luma=102): Green -> low U and low V
        _, _, u102, v102 = _unpack_yuv422(self.arri[102])
        self.assertLess(u102, 90)
        self.assertLess(v102, 70)

        # ~54 IRE (skin tone, luma=138): Pink -> high V
        _, _, u138, v138 = _unpack_yuv422(self.arri[138])
        self.assertGreater(v138, 165)
        self.assertGreater(u138, 120)

        # ~98 IRE (near-clip, luma=250): Yellow -> very low U, high Y
        y250, _, u250, v250 = _unpack_yuv422(self.arri[250])
        self.assertGreater(y250, 190)
        self.assertLess(u250, 40)
        self.assertGreater(v250, 140)

        # 100 IRE (highlight clip, luma=255): Red -> very high V, low U
        _, _, u255, v255 = _unpack_yuv422(self.arri[255])
        self.assertGreater(v255, 210)
        self.assertLess(u255, 110)

    def test_smallhd_ire_key_zones(self) -> None:
        # 0 IRE: Deep purple
        _, _, u0, v0 = _unpack_yuv422(self.smallhd[0])
        self.assertGreater(u0, 170)
        self.assertGreater(v0, 145)

        # 25 IRE (luma=64): Cyan -> high U, very low V
        _, _, u64, v64 = _unpack_yuv422(self.smallhd[64])
        self.assertGreater(u64, 150)
        self.assertLess(v64, 50)

        # 44 IRE (luma=112): Green (18% gray) -> low U, low V
        _, _, u112, v112 = _unpack_yuv422(self.smallhd[112])
        self.assertLess(u112, 90)
        self.assertLess(v112, 80)

        # 60 IRE (luma=153): Pink -> high V
        _, _, _u153, v153 = _unpack_yuv422(self.smallhd[153])
        self.assertGreater(v153, 165)

        # 80 IRE (luma=204): Yellow -> very low U, high Y
        y204, _, u204, _v204 = _unpack_yuv422(self.smallhd[204])
        self.assertGreater(y204, 190)
        self.assertLess(u204, 50)

        # 100 IRE (luma=255): Red -> very high V
        _, _, u255, v255 = _unpack_yuv422(self.smallhd[255])
        self.assertGreater(v255, 210)
        self.assertLess(u255, 110)

        # SmallHD has >= 10 distinct spectrum colors
        self.assertGreaterEqual(len(set(self.smallhd)), 10)


class TestFalseColorAArch64CompileAndLink(unittest.TestCase):
    def test_compiles_and_links_with_gate_and_persist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gen_dir = prepare_target_gen_dir(Path(td))
            from features.display.false_color.feature import FalseColorFeature
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([FalseColorFeature()], target=Z52_C120_PROFILE),
                gen_dir / "z52_settings_gen.h",
            )
            write_mock_ram_slots(gen_dir, {"gate": (0x0A165F0100, 0x640), "false_color": (0x0A165F0D00, 0x40)})
            dispatch_c = gen_dir / "z52_dispatch.c"
            dispatch_c.write_text(
                "extern void z52_false_color_tick(void);\n"
                "void z52_modules_tick(void) { z52_false_color_tick(); }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [
                    ROOT / "runtime" / "core" / "z52_gate.c",
                    ROOT / "runtime" / "services" / "z52_persist.c",
                    FC_C_PATH,
                    dispatch_c,
                ],
                cave_va=0x408D4000,
                limit_va=0x408F0000,
                entry="z52_gate_periodic_trampoline",
                external_symbols=FW_FUNCS,
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "services",
                    ROOT / "runtime" / "drivers",
                    FC_DIR,
                    gen_dir,
                ],
            )
            self.assertGreater(len(blob), 2048)
            for sym in (
                "z52_false_color_tick",
                "z52_false_color_sync_from_persist",
                "z52_false_color_menu_get",
                "z52_false_color_menu_pick",
                "k_z52_fc_lut_arri",
                "k_z52_fc_lut_smallhd",
            ):
                self.assertIn(sym, syms)


class TestFalseColorRetainedPipelineHost(unittest.TestCase):
    def test_retained_frame_delay_protects_incoming_and_active_disp(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t  g_ram[0x10000];
static uint32_t g_shoot_mode = 1u;
static uint32_t g_disp_state = 1u;
static uint32_t g_drv_dim    = (64u << 16) | 64u;
static uint16_t g_drv_ystr   = 64u;
static uint16_t g_drv_uvstr  = 64u;
static uint16_t g_drv_cx0    = 0u;
static int16_t  g_drv_cy0    = 0;
static uint16_t g_drv_cx1    = 64u;
static uint16_t g_drv_cy1    = 64u;
static uint32_t g_disp0[0x300 / 4];
static uint32_t g_disp1[0x300 / 4];

#include "fw_api.h"
#include "z52_mmu_addrs.h"

static uint64_t g_queue[4 * FW_LV_QUEUE_STRIDE / 8];

#undef Z52_STATE_RAM_VA
#undef FW_SHOOT_MODE_VA
#undef FW_DISP_VA_STATE_VA
#undef FW_DISP_DRV_DIM_VA
#undef FW_DISP_DRV_Y_STRIDE_VA
#undef FW_DISP_DRV_UV_STRIDE_VA
#undef FW_DISP_DRV_CROP_X0_VA
#undef FW_DISP_DRV_CROP_Y0_VA
#undef FW_DISP_DRV_CROP_X1_VA
#undef FW_DISP_DRV_CROP_Y1_VA
#undef FW_DISP0_BASE
#undef FW_DISP1_BASE
#undef FW_LV_QUEUE_VA

#define Z52_STATE_RAM_VA          ((uint64_t)(uintptr_t)g_ram)
#define Z52_RAM_GATE_VA           (Z52_STATE_RAM_VA + 0x200ULL)
#define Z52_RAM_GATE_SIZE         1600u
#define FW_SHOOT_MODE_VA          ((uint64_t)(uintptr_t)&g_shoot_mode)
#define FW_DISP_VA_STATE_VA       ((uint64_t)(uintptr_t)&g_disp_state)
#define FW_DISP_DRV_DIM_VA        ((uint64_t)(uintptr_t)&g_drv_dim)
#define FW_DISP_DRV_Y_STRIDE_VA   ((uint64_t)(uintptr_t)&g_drv_ystr)
#define FW_DISP_DRV_UV_STRIDE_VA  ((uint64_t)(uintptr_t)&g_drv_uvstr)
#define FW_DISP_DRV_CROP_X0_VA    ((uint64_t)(uintptr_t)&g_drv_cx0)
#define FW_DISP_DRV_CROP_Y0_VA    ((uint64_t)(uintptr_t)&g_drv_cy0)
#define FW_DISP_DRV_CROP_X1_VA    ((uint64_t)(uintptr_t)&g_drv_cx1)
#define FW_DISP_DRV_CROP_Y1_VA    ((uint64_t)(uintptr_t)&g_drv_cy1)
#define FW_DISP0_BASE             ((uint64_t)(uintptr_t)g_disp0)
#define FW_DISP1_BASE             ((uint64_t)(uintptr_t)g_disp1)
#define FW_LV_QUEUE_VA            ((uint64_t)(uintptr_t)g_queue)

#define Z52_MEM_H
static inline void z52_mem_wmb(void) { __atomic_thread_fence(__ATOMIC_RELEASE); }
#define Z52_RAM_H
#define Z52_GATE_H
typedef struct {
    uint64_t fc_lut_va;
    uint64_t log_lut_va;
    uint64_t photo_lut_va;
    uint32_t fc_frames;
    uint32_t log_lut_frames;
    uint32_t photo_lut_frames;
    uint32_t lut_gen;
    uint32_t last_w;
    uint32_t last_h;
    uint32_t active_owner;
    uint32_t skip_count;
    uint64_t last_y_va;
} z52_lv_pipe_ctrl_t;
typedef struct {
    uint8_t _pad[0xC0];
    z52_lv_pipe_ctrl_t lv;
} z52_core_ram_t;
static inline volatile z52_core_ram_t *z52_core_ram(void) {
    return (volatile z52_core_ram_t *)(uintptr_t)Z52_STATE_RAM_VA;
}
static inline uint64_t z52_mem_to_pa(uint64_t addr, uint64_t len) {
    return (addr && len) ? addr : 0ULL;
}
static inline uint64_t z52_mem_to_cacheable(uint64_t addr, uint64_t len) {
    return (addr && len) ? addr : 0ULL;
}
static inline void z52_mem_dcache_inv_nodsb(const void *a, uint64_t l) { (void)a; (void)l; }
__attribute__((unused)) static inline void z52_mem_dcache_clean_inv_nodsb(const void *a, uint64_t l) { (void)a; (void)l; }
static inline void z52_mem_dsb_sy(void) {}

#include "z52_lv_pipe.c"
#include "z52_lv_lut3d.c"

static void set_disp_active(uint32_t *disp, uint64_t y_pa) {
    disp[FW_DISP_DIRECT_CTRL / 4] = 3u;
    disp[FW_DISP_DIRECT_Y / 4]     = (uint32_t)(y_pa & 0xFFFFFFFFULL);
    disp[FW_DISP_DIRECT_Y / 4 + 1] = (uint32_t)((y_pa >> 32) & 0xFULL);
}

static void set_retained_node(uint64_t y, uint64_t uv, uint32_t fmt) {
    uint8_t *q = (uint8_t *)g_queue;
    uint8_t *node = q + FW_LV_QUEUE_FIRST;
    memset(q, 0, sizeof(g_queue));
    node[0] = 1u;
    *(uint64_t *)(node + 0x20) = y;
    *(uint64_t *)(node + 0x28) = uv;
    *(uint32_t *)(node + 0x30) = fmt;
    *(uint64_t *)(node + 0xB0) = FW_LV_RELEASE_FN;
    *(uint64_t *)(q + FW_LV_QUEUE_PREV) = (uint64_t)(uintptr_t)node;
}

int main(void) {
    static uint32_t fc_lut[256];
    for (uint32_t i = 0; i < 256; i++) {
        uint8_t ny = (uint8_t)(i ^ 0x55u);
        fc_lut[i] = (uint32_t)ny | ((uint32_t)ny << 8) | (0x44u << 16) | (0xCCu << 24);
    }
    z52_core_ram()->lv.fc_lut_va = (uint64_t)(uintptr_t)fc_lut;
    z52_core_ram()->lv.lut_gen   = 1u;

    static uint8_t ybuf[4][64 * 64];
    static uint8_t uvbuf[4][64 * 32];
    static uint8_t req[0x140];

    for (int f = 0; f < 4; f++) {
        memset(ybuf[f], (uint8_t)(0x20 + f * 0x10), sizeof(ybuf[f]));
        memset(uvbuf[f], 0x80, sizeof(uvbuf[f]));
    }

    /* Frame 0: initial frame (menu exit / EVF<->LCD switch), no retained previous frame yet.
     * Must NOT grade Frame 0 in-place so the first frame never tears top/bottom half. */
    memset(req, 0, sizeof(req));
    *(uint32_t *)(req + 0x08 + FW_LV_DESC_FMT_OFF)   = FW_LV_FMT_NV12_8BIT;
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)ybuf[0];
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uvbuf[0];
    uint64_t regs53[8] = { (uint64_t)(uintptr_t)req };
    z52_lv_pipe_task_submit_before(regs53);
    assert(ybuf[0][0] == 0x20u && uvbuf[0][0] == 0x80u); /* Frame 0 untouched */
    uint64_t regs17[8] = { (uint64_t)(uintptr_t)(req + 0x08) };
    z52_lv_pipe_submit_before(regs17);
    assert(ybuf[0][0] == 0x20u && uvbuf[0][0] == 0x80u); /* Frame 0 still untouched in slot 17 */
    assert(regs17[0] == (uint64_t)(uintptr_t)(req + 0x08));
    regs17[0] = 1u;
    z52_lv_pipe_submit_after(regs17);
    assert(z52_lv_pipe_cache()->busy == 0u);
    set_disp_active(g_disp1, (uint64_t)(uintptr_t)ybuf[0]);

    /* Frame 1: ybuf[0] is retained AND currently scanned out by DISP1 -> prime delay read-only! */
    set_retained_node((uint64_t)(uintptr_t)ybuf[0], (uint64_t)(uintptr_t)uvbuf[0], FW_LV_FMT_NV12_8BIT);
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)ybuf[1];
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uvbuf[1];
    z52_lv_pipe_task_submit_before(regs53);
    /* Incoming ybuf[1] must NOT be touched while under DMA! */
    assert(ybuf[1][0] == 0x30u);
    assert(uvbuf[1][0] == 0x80u);
    regs17[0] = (uint64_t)(uintptr_t)(req + 0x08);
    z52_lv_pipe_submit_before(regs17);
    assert(regs17[0] == (uint64_t)(uintptr_t)z52_lv_pipe_cache()->direct_desc);
    assert(*(uint64_t *)(uintptr_t)(regs17[0] + FW_LV_DESC_Y_VA_OFF) == (uint64_t)(uintptr_t)ybuf[0]);
    assert(z52_lv_pipe_cache()->fc_inflight == 1u);
    assert(z52_lv_pipe_cache()->busy == 1u);
    regs17[0] = 1u;
    z52_lv_pipe_submit_after(regs17);
    assert(z52_lv_pipe_cache()->fc_inflight == 0u);
    assert(z52_lv_pipe_cache()->busy == 0u);
    assert(z52_lv_pipe_cache()->fc_delayed == 1u);

    /* Frame 2: ybuf[1] is retained and NOT scanned out (DISP1 still scans ybuf[0]).
     * Slot 53 grades ybuf[1]/uvbuf[1]; incoming ybuf[2]/uvbuf[2] stays untouched! */
    set_retained_node((uint64_t)(uintptr_t)ybuf[1], (uint64_t)(uintptr_t)uvbuf[1], FW_LV_FMT_NV12_8BIT);
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)ybuf[2];
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uvbuf[2];
    z52_lv_pipe_task_submit_before(regs53);
    assert(ybuf[1][0] == (0x30u ^ 0x55u));
    assert(uvbuf[1][0] == 0x44u && uvbuf[1][1] == 0xCCu);
    assert(ybuf[2][0] == 0x40u && uvbuf[2][0] == 0x80u); /* incoming untouched! */
    uint32_t frames_before = z52_core_ram()->lv.fc_frames;
    regs17[0] = (uint64_t)(uintptr_t)(req + 0x08);
    z52_lv_pipe_submit_before(regs17);
    /* Slot 17 must hit the 8-slot guard (no double-grade!) and redirect to ybuf[1]. */
    assert(z52_core_ram()->lv.fc_frames == frames_before);
    assert(regs17[0] == (uint64_t)(uintptr_t)z52_lv_pipe_cache()->direct_desc);
    assert(*(uint64_t *)(uintptr_t)(regs17[0] + FW_LV_DESC_Y_VA_OFF) == (uint64_t)(uintptr_t)ybuf[1]);
    regs17[0] = 1u;
    z52_lv_pipe_submit_after(regs17);
    assert(z52_lv_pipe_cache()->busy == 0u);
    assert(z52_lv_pipe_cache()->fc_delayed == 2u);

    puts("FC_RETAINED_OK");
    /* Verify 17^3 Video 3D LUT (lv->log_lut_va) grades retained NV12 frame when FC is OFF. */
    static z52_video_3dlut_t v3d;
    memset(&v3d, 0, sizeof(v3d));
    v3d.magic = Z52_V3D_MAGIC;
    v3d.grid  = Z52_V3D_GRID;
    v3d.c_lo  = Z52_V3D_LOG_C_LO;
    v3d.c_hi  = Z52_V3D_LOG_C_HI;
    for (int i = 0; i < 256; i++) v3d.y1d[i] = (uint8_t)((i + 20 < 255) ? (i + 20) : 255);
    for (uint32_t i = 0; i < Z52_V3D_ENTRIES; i++) {
        v3d.table[i][0] = (uint8_t)(128 - 5);    /* dy = -5 (biased +128) */
        v3d.table[i][1] = 160u;                  /* target Cb */
        v3d.table[i][2] = 96u;                   /* target Cr */
    }
    memset(ybuf[0], 0x40, sizeof(ybuf[0])); memset(uvbuf[0], 0x80, sizeof(uvbuf[0]));
    memset(ybuf[1], 0x50, sizeof(ybuf[1])); memset(uvbuf[1], 0x80, sizeof(uvbuf[1]));
    memset(g_disp1, 0, sizeof(g_disp1));
    z52_core_ram()->lv.fc_lut_va  = 0ULL;
    z52_core_ram()->lv.log_lut_va = (uint64_t)(uintptr_t)&v3d;
    z52_core_ram()->lv.lut_gen++;
    /* Frame A (first frame returning from menu): global g_disp_state is STILL 2 (menu),
     * while pre-commit *(u32*)(req + 0x0C) is already 1 (LiveView). Slot 53 must grade
     * Frame A immediately so no raw Log gray frame flashes! */
    g_disp_state = 2u;
    *(uint32_t *)(req + 0x0C) = 1u;
    memset(g_queue, 0, sizeof(g_queue));
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)ybuf[0];
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uvbuf[0];
    z52_lv_pipe_task_submit_before(regs53);
    assert(z52_core_ram()->lv.log_lut_frames == 1u);
    assert(z52_core_ram()->lv.active_owner == Z52_LV_OWNER_LOG_LUT);
    assert(ybuf[0][0] == (uint8_t)(0x40 + 20 - 5)); /* y1d(0x40)=0x54, +dy(-5)=0x4F */
    assert(uvbuf[0][0] == 160u && uvbuf[0][1] == 96u);
    regs17[0] = (uint64_t)(uintptr_t)(req + 0x08);
    z52_lv_pipe_submit_before(regs17);
    assert(z52_core_ram()->lv.log_lut_frames == 1u); /* guard hit, no double grade */
    z52_lv_pipe_submit_after(regs17);
    g_disp_state = 1u; /* committed at 0x402D5D54 after slot 17 */
    /* Frame B arrives while Frame A is retained (+0xA60) -> Frame A hits guard (stays graded),
     * incoming Frame B stays untouched, and slot 17 redirects to Frame A. */
    set_retained_node((uint64_t)(uintptr_t)ybuf[0], (uint64_t)(uintptr_t)uvbuf[0], FW_LV_FMT_NV12_8BIT);
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)ybuf[1];
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uvbuf[1];
    z52_lv_pipe_task_submit_before(regs53);
    assert(ybuf[0][0] == (uint8_t)(0x40 + 20 - 5));
    assert(ybuf[1][0] == 0x50u); /* incoming Frame B untouched */
    regs17[0] = (uint64_t)(uintptr_t)(req + 0x08);
    z52_lv_pipe_submit_before(regs17);
    assert(regs17[0] == (uint64_t)(uintptr_t)z52_lv_pipe_cache()->direct_desc);
    assert(*(uint64_t *)(uintptr_t)(regs17[0] + FW_LV_DESC_Y_VA_OFF) == (uint64_t)(uintptr_t)ybuf[0]);
    regs17[0] = 1u;
    z52_lv_pipe_submit_after(regs17);
    assert(z52_lv_pipe_cache()->busy == 0u);

    return 0;
}
"""
        run = compile_and_run_host_c(
            self,
            harness,
            extra_flags=("-Wall", "-Wextra"),
            exe_name="test_fc_retained",
        )
        self.assertIn("FC_RETAINED_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()

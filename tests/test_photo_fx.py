#!/usr/bin/env python3
"""Unit tests for features/photo/photo_fx (White/Black Mist & Fuji400/HP5 Film Grain)."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, REGISTRY, resolve_features
from features.photo.photo_fx.feature import PhotoFxFeature
from firmware.z52_c120.symbols import FW_DATA, FW_HOOKS
from tests.helpers import compile_and_run_host_c, prepare_target_gen_dir, write_mock_ram_slots

ROOT = Path(__file__).resolve().parent.parent


class TestPhotoFxMetadata(unittest.TestCase):
    def test_registered_in_registry_and_full_preset(self) -> None:
        self.assertIn("photo_fx", REGISTRY)
        self.assertIn("photo_fx", PRESETS["full"])
        feats = resolve_features(["photo_fx"])
        self.assertEqual([f.name for f in feats], ["gate", "photo_fx"])

    def test_hooks_reuse_canonical_jpeg_slots(self) -> None:
        feat = PhotoFxFeature()
        hooks = feat.hooks()
        self.assertEqual(len(hooks), 5)
        self.assertEqual(
            {(h.target_va, h.orig_callee, h.stage, h.fn) for h in hooks},
            {
                (FW_DATA.JPEG_KICK_SITE_0, FW_DATA.JPEG_KICK_FN, "before", "z52_photo_fx_pre_jpeg"),
                (FW_DATA.JPEG_KICK_SITE_1, FW_DATA.JPEG_KICK_FN, "before", "z52_photo_fx_pre_jpeg"),
                (FW_HOOKS["lv_disp_task_submit"][0], FW_HOOKS["lv_disp_task_submit"][1], "before", "z52_photo_fx_lv_submit_before"),
                (FW_HOOKS["lv_disp_submit"][0], FW_HOOKS["lv_disp_submit"][1], "after", "z52_photo_fx_lv_disp_after"),
                (FW_HOOKS["lv_disp_submit"][0], FW_HOOKS["lv_disp_submit"][1], "before", "z52_photo_fx_lv_disp_before"),
            },
        )

    def test_c120_retained_frame_contract(self) -> None:
        from z52patch.image import Image
        main = ROOT / "local/unpacked_z52/eg2270_0120i0.bi"
        if not main.exists():
            self.skipTest("C1.20 MAIN unavailable")
        rom = Image(main.read_bytes()[:-2])
        self.assertEqual(FW_DATA.LV_QUEUE_VA, 0xA03069218)
        self.assertEqual(FW_DATA.LV_RELEASE_FN, 0x40E678D8)
        for va, word in {
            0x40CDA6F4: 0xD2924318, 0x40CDA6FC: 0xF2A060D8, 0x40CDA708: 0xF2C00158,
            0x40CDA70C: 0x52814E09, 0x40CDA740: 0xF9452EE8, 0x40CDA758: 0xF945312A,
            0x40CDA7D0: 0xF9000128, 0x40CDA7D4: 0xF900035F, 0x40CDACC8: 0xF9000355,
            0x402D90AC: 0xB9400268, 0x402D90EC: 0xF9408669, 0x402D9134: 0xF9408A68,
        }.items():
            self.assertEqual(rom.read(va, 4), word.to_bytes(4, "little"), hex(va))

    def test_menu_items_in_photo_domain(self) -> None:
        feat = PhotoFxFeature()
        items = feat.menu_items()
        self.assertEqual([m.id for m in items], ["photo_fx_mist", "photo_fx_grain"])
        for m in items:
            self.assertEqual(m.target, "photo")
            self.assertEqual(m.widget_kind, "panel")
            self.assertEqual(len(m.widget.rows), 2)
            self.assertEqual(m.widget.rows[0].kind, "radio")
            self.assertEqual(m.widget.rows[1].kind, "stepper")
            self.assertTrue(m.widget.rows[1].is_disabled_fn)


class TestPhotoFxPureRoAarch64(unittest.TestCase):
    @unittest.skipUnless(
        shutil.which("clang") and shutil.which("llvm-readelf-21") and shutil.which("llvm-objdump-21"),
        "AArch64 clang/llvm-21 toolchain required",
    )
    def test_pure_ro_and_dcache_barriers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([PhotoFxFeature()], target=Z52_C120_PROFILE),
                td_p / "z52_settings_gen.h",
            )
            write_mock_ram_slots(
                td_p,
                "#ifndef Z52_RAM_SLOTS_H\n#define Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_GATE_VA (Z52_STATE_RAM_VA + 0x0100ULL)\n"
                "#define Z52_RAM_GATE_SIZE 0x640u\n"
                "#define Z52_RAM_PHOTO_FX_VA (Z52_STATE_RAM_VA + 0xCE00ULL)\n"
                "#define Z52_RAM_PHOTO_FX_SIZE 256u\n"
                "#endif\n",
            )
            objs = []
            for src_path in (
                ROOT / "runtime" / "drivers" / "z52_osd_badge.c",
                ROOT / "features" / "photo" / "photo_fx" / "photo_fx.c",
                ROOT / "features" / "photo" / "photo_fx" / "photo_fx_kernel.c",
            ):
                obj = td_p / f"{src_path.stem}.o"
                subprocess.check_call(
                    [
                        "clang",
                        "--target=aarch64-none-elf",
                        "-O2",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-ffreestanding",
                        "-fno-pic",
                        "-fno-asynchronous-unwind-tables",
                        "-fno-unwind-tables",
                        f"-I{ROOT / 'firmware' / 'z52_c120'}",
                        f"-I{ROOT / 'runtime' / 'core'}",
                        f"-I{ROOT / 'runtime' / 'services'}",
                        f"-I{ROOT / 'runtime' / 'drivers'}",
                        f"-I{ROOT / 'runtime' / 'ui'}",
                        f"-I{ROOT / 'features' / 'photo' / 'photo_fx'}",
                        f"-I{td_p}",
                        "-c",
                        str(src_path),
                        "-o",
                        str(obj),
                    ]
                )
                sec = subprocess.check_output(["llvm-readelf-21", "-S", str(obj)], text=True)
                for bad in (".data ", ".bss ", ".data.rel.ro"):
                    self.assertNotIn(bad, sec, f"Writable section {bad!r} found in {obj.name}")

                syms = subprocess.check_output(["llvm-objdump-21", "-t", str(obj)], text=True)
                und = [ln for ln in syms.splitlines() if "*UND*" in ln]
                for libc_sym in ("memcpy", "memset", "memmove", "powf", "sqrtf"):
                    self.assertFalse(any(libc_sym in ln for ln in und), f"Unexpected libc sym {libc_sym} in {obj.name}: {und}")
                objs.append(obj)

            dis = "\n".join(subprocess.check_output(["llvm-objdump-21", "-d", str(o)], text=True) for o in objs)
            self.assertIn("dc\tivac", dis)
            self.assertIn("dc\tcivac", dis)
            self.assertIn("dsb\tsy", dis)
            for neon_op in ("srhadd", "umull", "uaddlp", "sqxtun"):
                self.assertIn(neon_op, dis, f"Expected NEON instruction {neon_op} in photo_fx objects")

    @unittest.skipUnless(shutil.which("clang"), "AArch64 clang required")
    def test_neon_preview_matches_original_eight_pixel_kernel(self) -> None:
        import zlib
        try:
            import unicorn as uc
            from unicorn import arm64_const as arm
        except ImportError:
            self.skipTest("Unicorn required to run NEON")
        from z52patch import compile_and_link

        with tempfile.TemporaryDirectory() as td:
            tmp = prepare_target_gen_dir(Path(td))
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([PhotoFxFeature()], target=Z52_C120_PROFILE),
                tmp / "z52_settings_gen.h",
            )
            write_mock_ram_slots(
                tmp,
                "#define Z52_RAM_GATE_VA (Z52_STATE_RAM_VA + 0x0100ULL)\n"
                "#define Z52_RAM_GATE_SIZE 0x640u\n"
                "#define Z52_RAM_PHOTO_FX_VA (Z52_STATE_RAM_VA + 0xCE00ULL)\n",
            )
            src = tmp / "preview.c"
            src.write_text(
                '#include "photo_fx.c"\n'
                '#include "photo_fx_kernel.c"\n'
                'void preview(uint8_t *p, unsigned w, unsigned h, unsigned stride, '
                'unsigned mist, unsigned grain) {\n'
                '    fx_apply_preview(p, w, h, stride, mist, grain, 513u);\n}\n'
            )
            # The pixel kernel must never call gate or HUD code. Leave those
            # addresses unmapped so any accidental call fails the test.
            unused = ("z52_feature_enabled", "z52_gate_arm_from_menu", "z52_osd_acquire",
                      "z52_osd_clear_rect", "z52_osd_draw_text_2x", "z52_osd_fill_box",
                      "z52_osd_badge_sync", "fw_save_settings")
            blob, symbols, _ = compile_and_link(
                src, 0x100000, 0x180000, external_symbols=dict.fromkeys(unused, 0x800000),
                include_dirs=[ROOT / "firmware/z52_c120", ROOT / "runtime/core", ROOT / "runtime/services", ROOT / "runtime/drivers",
                              ROOT / "features/photo/photo_fx", tmp],
            )
        cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        cpu.mem_map(0x100000, 0x300000)
        cpu.mem_write(0x100000, blob)
        cpu.reg_write(arm.UC_ARM64_REG_SP, 0x3FFF00)
        # Baselines from the AArch64 kernel of patch bb0aa5f6. Exercise both
        # tail loops, partial bands and nonzero crop offset, including padding.
        for w, h, mist, grain, expected in (
            (1024, 682, 3, 6, 0x5C908970), (136, 71, 2, 6, 0xB1C8A9A0),
            (127, 66, 6, 6, 0x3E2FFD6F), (129, 75, 4, 3, 0x37290F79),
            (128, 68, 1, 0, 0x1D555010),
        ):
            with self.subTest(width=w, mist=mist, grain=grain):
                stride = w + 6
                pixels = bytes((i * 43 + (i >> 5) * 71 + (i >> 9)) & 255 for i in range(stride * h))
                cpu.mem_write(0x200002, pixels)
                for i, value in enumerate((0x200002, w, h, stride, mist, grain)):
                    cpu.reg_write(arm.UC_ARM64_REG_X0 + i, value)
                cpu.reg_write(arm.UC_ARM64_REG_LR, 0x180000)
                cpu.emu_start(symbols["preview"], 0x180000, count=10_000_000)
                self.assertEqual(cpu.reg_read(arm.UC_ARM64_REG_PC), 0x180000)
                self.assertEqual(zlib.crc32(cpu.mem_read(0x200002, len(pixels))), expected)


class TestPhotoFxHostRuntime(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang"), "Host clang required")
    def test_mist_grain_and_gating_runtime(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_ram[0x10000];
static uint32_t g_shoot_mode = 0;
static uint32_t g_disp_state = 1;
static uint32_t g_imb_layout = 4; /* 4=Normal, 1=HSFC+ */
static uint32_t g_jpeg0_mmio[0x200];
static uint64_t g_jpeg_desc[2];
static uint32_t g_persist_word1 = 0x00000011u;
static uint32_t g_persist_word2 = 0x00000022u;
static uint32_t g_persist_word3 = 0x0000005Cu;
static uint32_t g_save_settings_calls = 0u;
void fw_save_settings(void) { g_save_settings_calls++; }
uint32_t z52_ui_effective_lang(void) { return 1u; }

/* Include real headers first, then redirect MMIO/RAM macros to host globals */
#include "fw_api.h"
#undef FW_PERSIST_WORD_VA
#undef FW_PERSIST_WORD2_VA
#undef FW_PERSIST_WORD3_VA
#define FW_PERSIST_WORD_VA          ((uint64_t)(uintptr_t)&g_persist_word1)
#define FW_PERSIST_WORD2_VA         ((uint64_t)(uintptr_t)&g_persist_word2)
#define FW_PERSIST_WORD3_VA         ((uint64_t)(uintptr_t)&g_persist_word3)
#undef Z52_STATE_RAM_VA
#undef FW_SHOOT_MODE_VA
#undef FW_DISP_VA_STATE_VA
#undef FW_JPEG0_MMIO
#undef FW_JPEG1_MMIO
#undef FW_DRAM_BASE
#undef FW_DRAM_LIMIT
#undef FW_STILL_IMB_LAYOUT_SEL_VA
#undef FW_DISP_DRV_DIM_VA
#undef FW_LV_QUEUE_VA
#undef FW_DISP_DRV_UV_STRIDE_VA
static uint64_t queue[4 * FW_LV_QUEUE_STRIDE / 8];
#define FW_LV_QUEUE_VA ((uintptr_t)queue)
#define FW_DISP_DRV_UV_STRIDE_VA ((uintptr_t)&g_drv_ystride)
#undef FW_DISP_DRV_Y_STRIDE_VA
#undef FW_DISP_DRV_CROP_X0_VA
#undef FW_DISP_DRV_CROP_Y0_VA
#undef FW_DISP_DRV_CROP_X1_VA
#undef FW_DISP_DRV_CROP_Y1_VA
static uint32_t mock_lcd[0x300/4], mock_evf[0x300/4];
static uint64_t mock_y;
#undef FW_DISP0_BASE
#undef FW_DISP1_BASE
#define FW_DISP0_BASE ((uintptr_t)mock_evf)
#define FW_DISP1_BASE ((uintptr_t)mock_lcd)
static uint32_t g_drv_dim = (128u << 16) | 128u;
static uint16_t g_drv_ystride = 128u;
static uint16_t g_drv_cx0 = 0u;
static int16_t  g_drv_cy0 = 0;
static uint16_t g_drv_cx1 = 128u;
static uint16_t g_drv_cy1 = 128u;
#define Z52_STATE_RAM_VA            ((uint64_t)(uintptr_t)g_ram)
#define Z52_RAM_GATE_VA             (Z52_STATE_RAM_VA + 0x200ULL)
#define Z52_RAM_GATE_SIZE           1600u
#define Z52_RAM_PHOTO_FX_VA         (Z52_STATE_RAM_VA + 0x100ULL)
#define Z52_RAM_PHOTO_FX_SIZE       256u
#define FW_SHOOT_MODE_VA            ((uint64_t)(uintptr_t)&g_shoot_mode)
#define FW_DISP_VA_STATE_VA         ((uint64_t)(uintptr_t)&g_disp_state)
#define FW_JPEG0_MMIO               ((uint64_t)(uintptr_t)g_jpeg0_mmio)
#define FW_JPEG1_MMIO               (FW_JPEG0_MMIO + 0x1000ULL)
#define FW_DRAM_BASE                0x0ULL
#define FW_DRAM_LIMIT               0xFFFFFFFFFFFFFFFFULL
#define FW_STILL_IMB_LAYOUT_SEL_VA  ((uint64_t)(uintptr_t)&g_imb_layout)
#define FW_DISP_DRV_DIM_VA          ((uint64_t)(uintptr_t)&g_drv_dim)
#define FW_DISP_DRV_Y_STRIDE_VA     ((uint64_t)(uintptr_t)&g_drv_ystride)
#define FW_DISP_DRV_CROP_X0_VA      ((uint64_t)(uintptr_t)&g_drv_cx0)
#define FW_DISP_DRV_CROP_Y0_VA      ((uint64_t)(uintptr_t)&g_drv_cy0)
#define FW_DISP_DRV_CROP_X1_VA      ((uint64_t)(uintptr_t)&g_drv_cx1)
#define FW_DISP_DRV_CROP_Y1_VA      ((uint64_t)(uintptr_t)&g_drv_cy1)

#define Z52_RAM_H
#define Z52_GATE_H
#define Z52_MEM_H
static inline void z52_mem_wmb(void) { __atomic_thread_fence(__ATOMIC_RELEASE); }
#define Z52_DISP_VA_H
#define Z52_FEAT_PHOTO_FX           (1u << 12)
typedef struct {
    uint64_t fc_lut_va;
    uint64_t log_lut_va;
    uint64_t photo_lut_va;
    uint32_t fc_frames;
    uint32_t log_lut_frames;
    uint32_t photo_lut_frames;
    uint32_t last_w;
    uint32_t last_h;
    uint32_t lut_gen;
    uint32_t active_owner;
    uint32_t skip_count;
    uint64_t last_y_va;
} mock_lv_t;
typedef mock_lv_t z52_lv_pipe_ctrl_t;
typedef struct { uint32_t valid; uint32_t last_payload; uint32_t save_count; } mock_persist_t;
typedef struct { mock_persist_t persist; mock_lv_t lv; struct { uint32_t draw_count; } osd; } mock_core_t;
static mock_core_t g_core;
static inline volatile mock_core_t *z52_core_ram(void) { return &g_core; }
#define z52_osd_acquire real_acquire
#include "z52_osd.c"
#undef z52_osd_acquire
static uint8_t alpha[180][128], color[180][256];
static int z52_osd_acquire(z52_osd_surface_t *s, uint32_t w, uint32_t h) {
    assert(w <= 128 && h <= 180);
    *s = (z52_osd_surface_t){color[0],alpha[0],256,128};
    return 1;
}

static inline uint64_t z52_mem_to_pa(uint64_t bus, uint64_t len) {
    (void)len;
    return bus == 0xe27040000ULL ? mock_y : bus;
}
static inline uint64_t z52_mem_to_cacheable(uint64_t pa, uint64_t len) { (void)len; return pa; }
static inline void z52_mem_dcache_inv_nodsb(const void *va, uint64_t len) { (void)va; (void)len; }
static inline void z52_mem_dcache_clean_inv_nodsb(const void *va, uint64_t len) { (void)va; (void)len; }
static inline void z52_mem_dsb_sy(void) {}

static int g_armed = 1;
static inline void z52_gate_arm_from_menu(void) { g_armed = 1; }
static inline int  z52_feature_enabled(uint32_t bit) { (void)bit; return g_armed; }

#include "z52_osd_badge.c"
#include "photo_fx.c"
#include "photo_fx_kernel.c"

enum {
    FX_X = Z52_OSD_BADGE_DEFAULT_X,
    FX_Y = Z52_OSD_BADGE_SLOT_Y(Z52_OSD_BADGE_SLOT_0),
    FX_ALPHA = Z52_OSD_BADGE_SLOT_ALPHA(Z52_OSD_BADGE_SLOT_0),
};

static void setup_bright_spot(uint8_t *buf, uint32_t w, uint32_t h) {
    memset(buf, 20, w * h); /* Dark background Y=20 */
    for (uint32_t y = 48; y < 80; y++) {
        for (uint32_t x = 48; x < 80; x++) {
            buf[y * w + x] = 250; /* Bright highlight box */
        }
    }
}

int main(void) {
    /* 1. White Mist: lifts dark pixels adjacent to bright box AND softens highlight */
    uint8_t img[128 * 128];
    setup_bright_spot(img, 128, 128);
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_WHITE_50, Z52_PHOTO_FX_GRAIN_OFF, 1234u);
    /* Halo pixel just outside bright box (40, 64) should be lifted above 20 */
    assert(img[64 * 128 + 40] > 30);
    /* Highlight center (64, 64) softened slightly below 250 */
    assert(img[64 * 128 + 64] < 250);

    /* 2. Black Mist: adds highlight halation around bright box, preserves far deep blacks (Y=0) */
    {
        uint8_t img256[256 * 256];
        memset(img256, 0, sizeof(img256));
        for (uint32_t y = 112; y < 144; y++) {
            for (uint32_t x = 112; x < 144; x++) {
                img256[y * 256 + x] = 250;
            }
        }
        z52_photo_fx_apply_y_plane(img256, 256, 256, 256, Z52_PHOTO_FX_MIST_BLACK_50, Z52_PHOTO_FX_GRAIN_OFF, 1234u);
        assert(img256[128 * 256 + 104] > 10); /* Highlight halation visible */
        assert(img256[0 * 256 + 0] == 0);     /* Far deep black stays exact 0! */
    }

    /* 3. Film Grain (Fuji 400 & HP5): mean luma stays neutral, shadows/highlights protected */
    memset(img, 128, sizeof(img));
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_OFF, Z52_PHOTO_FX_GRAIN_HP5_HI, 42u);
    int64_t sum = 0;
    int64_t var = 0;
    for (uint32_t i = 0; i < 128u * 128u; i++) {
        sum += img[i];
        int32_t d = (int32_t)img[i] - 128;
        var += d * d;
    }
    double mean = (double)sum / (128.0 * 128.0);
    assert(mean > 126.0 && mean < 130.0); /* Zero DC brightness shift */
    assert(var > 128 * 128 * 16);         /* Visible grain texture */

    /* Pure black frame stays pure black (envelope = 0 at Y=0) */
    memset(img, 0, sizeof(img));
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_OFF, Z52_PHOTO_FX_GRAIN_HP5_HI, 42u);
    assert(img[64 * 128 + 64] == 0);

    /* 4. Pre-JPEG hook gating: HSFC+ auto-bypass, Video/Playback bypass, Normal process + PA dedup */
    z52_photo_fx_tick();
    z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_BLACK_35);
    z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_FUJI_MD);
    assert(z52_photo_fx_mist_menu_get() == Z52_PHOTO_FX_MIST_BLACK_35);
    assert(z52_photo_fx_grain_menu_get() == Z52_PHOTO_FX_GRAIN_FUJI_MD);

    /* Ensure g_y_plane address fits in 36-bit bus addr (<<4); use mock via low offset?
     * On x86_64 host, stack/bss pointers can exceed 36 bits, so test HSFC+/mode/dedup via pre_jpeg
     * with a 32-bit-safe mock or verify hsfc_bypasses & video/playback skips directly. */
    g_jpeg_desc[0] = FW_JPEG0_MMIO;
    g_jpeg0_mmio[FX_JPEG_R_MODE / 4]      = FX_JPEG_MODE_ENCODE;
    g_jpeg0_mmio[FX_JPEG_R_Y_STRIDE / 4]  = 128u;
    g_jpeg0_mmio[FX_JPEG_R_UV_STRIDE / 4] = 128u;
    g_jpeg0_mmio[FX_JPEG_R_WIDTH / 4]     = 128u;
    g_jpeg0_mmio[FX_JPEG_R_HEIGHT / 4]    = 128u;
    uint64_t regs[8] = { (uint64_t)(uintptr_t)g_jpeg_desc, 0, 0, 0, 0, 0, 0, 0 };

    /* 4a. HSFC+ C15/C30 layout (1) -> auto-bypass */
    g_imb_layout = 1u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->hsfc_bypasses == 1u);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 4b. Video mode -> bypass */
    g_imb_layout = 4u;
    g_shoot_mode = 1u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 4c. Playback mode -> bypass */
    g_shoot_mode = 0u;
    g_disp_state = 2u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 5. Cyclic panels & HUD badge separation: (MIST) / (GRN) / (M+G) */
    g_shoot_mode = 0u;
    g_disp_state = 1u;
    z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_OFF);
    z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_OFF);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == 0);
    z52_photo_fx_mist_type_set(1u); /* OFF -> White 1/2 */
    assert(strcmp(z52_photo_fx_mist_panel_short_label(0u), "W 1/2") == 0);
    assert(z52_photo_fx_mist_type_get() == 1u);
    assert(z52_photo_fx_mist_str_get() == 1u);
    assert(z52_photo_fx_mist_is_off() == 0u);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 1);
    z52_photo_fx_grain_style_set(1u); /* OFF -> Fuji 400 Med */
    assert(strcmp(z52_photo_fx_grain_panel_short_label(0u), "F400 M") == 0);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 3);
    assert(z52_photo_fx_state()->lv_inflight == 0);
    assert(z52_photo_fx_grain_is_off() == 0u);
    g_shoot_mode = 1;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X]);
    g_shoot_mode = 0;
    z52_photo_fx_state()->badge.busy = 1;
    fx_update_badge(z52_photo_fx_state());
    assert(!alpha[FX_Y][FX_X] && z52_photo_fx_state()->badge.busy);
    z52_photo_fx_state()->badge.busy = 0;
    alpha[FX_Y+1][FX_X+1] = 255;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X] && alpha[FX_Y+1][FX_X+1] == 255);
    alpha[FX_Y+1][FX_X+1] = 0;
    z52_photo_fx_mist_menu_pick(0);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 2);
    g_disp_state = 2;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X]);

    /* 6. LiveView Slot 53: NEON/fast path, 8-slot ring guard, same-PA fresh frame, busy lock */
    {
        static uint8_t lv_req[0x140];
        static uint8_t lv_buf_a[128 * 128];
        static uint8_t lv_buf_b[128 * 128];
        static uint8_t lv_snap_a[128 * 128];
        static uint8_t lv_snap_b[128 * 128];

        g_shoot_mode = 0u;
        g_disp_state = 1u;
        g_core.lv.fc_lut_va = 0ULL;
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_WHITE_50);
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_FUJI_HI);

        memset(lv_req, 0, sizeof(lv_req));
        *(uint32_t *)(lv_req + 0x00) = 0u; /* cmd_type = LiveView Direct Input */
        *(uint32_t *)(lv_req + 0x08 + FW_LV_DESC_FMT_OFF) = 4u; /* 8-bit NV12 */

        /* 6a. Multi-buffer ring A, B, A, B without ISP rewrite -> each processed ONCE */
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        memset(lv_buf_b, 128, sizeof(lv_buf_b));
        lv_buf_a[64 * 128 + 64] = 250;
        lv_buf_b[64 * 128 + 64] = 250;

        uint64_t lv_regs[8] = { (uint64_t)(uintptr_t)lv_req, 0, 0, 0, 0, 0, 0, 0 };
        uint32_t f0 = z52_photo_fx_state()->lv_frames;

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 1u);
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_b;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        memcpy(lv_snap_b, lv_buf_b, sizeof(lv_buf_b));

        /* Re-submit A and B unchanged: 8-slot ring guard MUST skip both (no double-apply!) */
        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) == 0);

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_b;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        assert(memcmp(lv_buf_b, lv_snap_b, sizeof(lv_buf_b)) == 0);

        /* 6b. ISP writes a fresh frame into the SAME PA (lv_buf_b) -> MUST process! */
        memset(lv_buf_b, 140, sizeof(lv_buf_b));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 3u);

        /* 6c. Grain-only path on fresh buffer -> zero DC shift + visible texture */
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_OFF);
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_HP5_HI);
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
        int64_t gsum = 0, gvar = 0;
        for (uint32_t i = 0; i < 128u * 128u; i++) {
            gsum += lv_buf_a[i];
            int32_t d = (int32_t)lv_buf_a[i] - 128;
            gvar += d * d;
        }
        double gmean = (double)gsum / (128.0 * 128.0);
        assert(gmean > 125.0 && gmean < 131.0);
        assert(gvar > 128 * 128 * 8);

        /* 6d. Atomic busy lock prevents overlap */
        z52_lv_pipe_cache()->busy = 1u;
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
        assert(lv_buf_a[64 * 128 + 64] == 128);
        z52_lv_pipe_cache()->busy = 0u;

        /* 6e. Non-8-bit fmt=5 is skipped */
        *(uint32_t *)(lv_req + 0x08 + FW_LV_DESC_FMT_OFF) = 5u;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);

        /* 6f. A rejected task request must not disable final DISP fallback. */
        uint64_t disp_regs[8] = { (uint64_t)(uintptr_t)(lv_req + 8) };
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
        z52_photo_fx_tick();
        assert(alpha[FX_Y][FX_X] == FX_ALPHA + 2);
        *(uint32_t *)(lv_req + 8 + FW_LV_DESC_FMT_OFF) = 3u;
        g_drv_ystride = 0;
        z52_photo_fx_lv_submit_before(lv_regs);
        z52_photo_fx_lv_disp_before(disp_regs);
        g_drv_ystride = 128;
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 5u);
        assert(z52_photo_fx_state()->lv_fallbacks == 1u);
        mock_y = (uintptr_t)lv_buf_a;
        mock_evf[FW_DISP_DIRECT_CTRL/4] = 3;
        mock_evf[FW_DISP_DIRECT_Y/4] = 0x27040000;
        mock_evf[FW_DISP_DIRECT_Y/4+1] = 0xe;
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));

        /* Fresh content at the same PA is re-processed cleanly. */
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) != 0);
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 6u);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) == 0);

        /* ISP refill between the two submissions. */
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        z52_photo_fx_lv_submit_before(lv_regs);
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 8u);
        assert(z52_photo_fx_state()->lv_fallbacks == 2u);

        /* Prime on active A without writing it. Next time B is complete
         * and retained while the producer is still filling incoming C. */
        volatile z52_photo_fx_state_t *fx = z52_photo_fx_state();
        static uint8_t lv_c[128*128], uv[3][128*128];
        uint64_t *node = queue + FW_LV_QUEUE_FIRST / 8;
        uint64_t *yp = (uint64_t *)(lv_req + 8 + FW_LV_DESC_Y_VA_OFF);
        uint64_t *up = (uint64_t *)(lv_req + 8 + FW_LV_DESC_UV_VA_OFF);
        uint64_t result[1] = {1};
        *up = (uintptr_t)uv[0];
        z52_photo_fx_lv_submit_before(lv_regs);
        z52_photo_fx_lv_disp_before(disp_regs);
        z52_photo_fx_lv_disp_after(result);
        memset(lv_buf_a, 145, sizeof(lv_buf_a));
        memset(lv_buf_b, 132, sizeof(lv_buf_b));
        memset(lv_c, 111, sizeof(lv_c));
        queue[FW_LV_QUEUE_PREV / 8] = (uintptr_t)node;
        node[0] = 1;
        node[0xb0/8] = FW_LV_RELEASE_FN;
        node[0x30/8] = 3;
        for (int k = 0; k < 3; ++k) {
            node[4] = *yp;
            node[5] = *up;
            uint64_t y = *yp = (uintptr_t)(k == 0 ? lv_buf_b : k == 1 ? lv_c : lv_buf_a);
            *up = (uintptr_t)uv[(k+1)%3];
            disp_regs[0] = (uintptr_t)(lv_req + 8);
            z52_photo_fx_lv_submit_before(lv_regs);
            if (k == 1) {
                assert(memcmp(lv_buf_b, lv_snap_b, sizeof(lv_buf_b)));
                memcpy(lv_buf_b, lv_snap_b, sizeof(lv_buf_b)); /* refill before 17 */
            }
            if (k == 2) node[5]++; /* ownership lost before final submit */
            z52_photo_fx_lv_disp_before(disp_regs);
            if (k == 2) {
                assert(disp_regs[0] == (uintptr_t)(lv_req + 8) && !fx->lv_inflight);
                break;
            }
            assert(*yp == y && *up == (uintptr_t)uv[k+1]);
            assert(fx->lv_inflight && z52_lv_pipe_cache()->busy);
            uint64_t *shadow = (uint64_t *)(uintptr_t)disp_regs[0];
            assert(shadow[0] == 3 && shadow[0x108/8] == node[4] && shadow[0x110/8] == node[5]);
            assert(lv_buf_a[0] == 145 && lv_c[0] == 111);
            if (!k) memcpy(lv_snap_b, lv_buf_b, sizeof(lv_buf_b));
            else assert(memcmp(lv_buf_b, lv_snap_b, sizeof(lv_buf_b)));
            z52_photo_fx_lv_disp_after(result);
            assert(!fx->lv_inflight && !z52_lv_pipe_cache()->busy && fx->lv_delayed == (uint32_t)k+1);
        }
        queue[FW_LV_QUEUE_PREV / 8] = 0;
        uint64_t *q3 = queue + 3 * FW_LV_QUEUE_STRIDE / 8;
        node = q3 + FW_LV_QUEUE_FIRST / 8;
        q3[FW_LV_QUEUE_PREV / 8] = (uintptr_t)node;
        node[0] = 1;
        node[0xb0/8] = FW_LV_RELEASE_FN;
        node[0x30/8] = 3;
        node[4] = *yp;
        node[5] = *up;
        *yp = (uintptr_t)lv_buf_b;
        *up = (uintptr_t)uv[1];
        z52_photo_fx_lv_submit_before(lv_regs);
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(fx->lv_inflight && z52_lv_pipe_cache()->busy);
        result[0] = 0;
        z52_photo_fx_lv_disp_after(result);
        assert(!fx->lv_inflight && !z52_lv_pipe_cache()->busy);
        assert(!fx->input_y && fx->lv_delayed == 2);
        *yp = (uintptr_t)lv_buf_a;
        disp_regs[0] = (uintptr_t)(lv_req + 8);
        *up = 0;
        f0 = fx->lv_frames;
        /* Isolated edge outside the fingerprint: don't soften twice. */
        z52_photo_fx_grain_menu_pick(0);
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_WHITE_50);
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        lv_buf_a[0] = 250;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(lv_buf_a[0] < 250);
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) == 0);
        assert(z52_photo_fx_state()->lv_frames == f0 + 1u);
        g_shoot_mode = 1;
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 1u);

        /* 6g. HSFC+ C15/C30: skip LiveView preview and hide badge, then
         * resume immediately after switching back to normal layout. */
        g_shoot_mode = 0u;
        g_disp_state = 1u;
        g_imb_layout = 1u;
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_WHITE_50);
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_HP5_HI);
        z52_photo_fx_tick();
        assert(!alpha[FX_Y][FX_X]);
        *(uint32_t *)(lv_req + 0x08 + FW_LV_DESC_FMT_OFF) = 3u;
        *yp = (uintptr_t)lv_buf_a;
        *up = (uintptr_t)uv[0];
        disp_regs[0] = (uintptr_t)(lv_req + 8);
        memset(lv_buf_a, 100, sizeof(lv_buf_a));
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));
        f0 = fx->lv_frames;
        z52_photo_fx_lv_submit_before(lv_regs);
        z52_photo_fx_lv_disp_before(disp_regs);
        assert(fx->lv_frames == f0);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) == 0);
        assert(!alpha[FX_Y][FX_X]);
        assert(!z52_lv_pipe_cache()->busy);

        g_imb_layout = 4u;
        memset(lv_buf_a, 100, sizeof(lv_buf_a));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(fx->lv_frames == f0 + 1u);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) != 0);
        z52_photo_fx_tick();
        assert(alpha[FX_Y][FX_X] == FX_ALPHA + 3);

        /* Regression: in Video mode while Video FC is active, photo_fx must reset its pair state
         * WITHOUT overwriting active Video LV diagnostics (last_owner / last_bypass_reason). */
        static uint32_t dummy_fc_lut[256];
        z52_lv_pipe_cache_t *lvc = z52_lv_pipe_cache();
        assert(z52_lv_pipe_set_fc_lut(dummy_fc_lut) == 1);
        lvc->last_owner = Z52_LV_OWNER_FC;
        lvc->last_bypass_reason = Z52_LV_BYPASS_NONE;
        g_shoot_mode = 1u;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(fx->input_y == 0ULL && fx->held_desc == 0ULL);
        assert(lvc->last_owner == Z52_LV_OWNER_FC);
        assert(lvc->last_bypass_reason == Z52_LV_BYPASS_NONE);

        /* In Photo mode with FC active, photo_fx reports Z52_LV_BYPASS_FC_PRIORITY (not DISP_STATE). */
        g_shoot_mode = 0u;
        g_disp_state = 0u;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(lvc->last_owner == Z52_LV_OWNER_PHOTO_FX);
        assert(lvc->last_bypass_reason == Z52_LV_BYPASS_FC_PRIORITY);

        /* In Video mode with NO Video LV active, photo_fx records WRONG_SHOOT_MODE. */
        assert(z52_lv_pipe_clear_fc_lut() == 1);
        g_shoot_mode = 1u;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(lvc->last_owner == Z52_LV_OWNER_PHOTO_FX);
        assert(lvc->last_bypass_reason == Z52_LV_BYPASS_WRONG_SHOOT_MODE);
        g_shoot_mode = 0u;
    }

    /* 7. JPEG parity. Identical source and seed for every grain setting.
     * For mist, compare corresponding samples on a 4x larger JPEG with
     * constant cells, so both grids have exactly the same input averages. */
    {
        static uint8_t preview[128 * 128], still[512 * 512];
        for (unsigned mode = 1; mode <= 6; mode++) {
            for (unsigned i = 0; i < sizeof(preview); i++)
                preview[i] = still[i] = (uint8_t)(i * 31u);
            fx_apply_preview(preview, 128, 128, 128, 0, mode, 19);
            z52_photo_fx_apply_y_plane(still, 128, 128, 128, 0, mode, fx_seed(19));
            assert(!memcmp(still, preview, sizeof(preview)));
            for (unsigned y = 0; y < 512; y++)
                for (unsigned x = 0; x < 512; x++)
                    still[y*512+x] = preview[(y/4)*128+x/4] =
                        ((x/32 + y/32) & 1) ? 225 : 35;
            fx_apply_preview(preview, 128, 128, 128, mode, 0, 19);
            z52_photo_fx_apply_y_plane(still, 512, 512, 512, mode, 0, fx_seed(19));
            for (unsigned y = 0; y < 128; y++)
                for (unsigned x = 0; x < 128; x++)
                    assert(preview[y*128+x] == still[4*y*512+4*x]);
        }
    }

    /* 9. SNOR Word 3 (0x0F2C) persistence: Mist + Grain survive cold reboot & preserve stock byte + LUT strength */
    {
        /* Pre-seed Word 3 with stock byte 0x5C and LUT strength=2 (50% encoded as 2) */
        g_persist_word3 = z52_persist_encode_word(0x5Cu, (uint16_t)(2u << Z52_PERSIST3_LUT_STR_SHIFT));
        uint32_t saves0 = g_save_settings_calls;

        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_BLACK_50);   /* 6 = Black 1 */
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_HP5_HI);   /* 6 = HP5 High */
        assert(g_save_settings_calls == saves0 + 2u);
        assert((g_persist_word3 & 0xFFu) == 0x5Cu);
        uint16_t p3 = 0u;
        assert(z52_persist3_read_raw(&p3) == 1);
        assert((((uint32_t)p3 >> Z52_PERSIST3_MIST_SHIFT) & Z52_PERSIST3_MIST_MASK) == Z52_PHOTO_FX_MIST_BLACK_50);
        assert((((uint32_t)p3 >> Z52_PERSIST3_GRAIN_SHIFT) & Z52_PERSIST3_GRAIN_MASK) == Z52_PHOTO_FX_GRAIN_HP5_HI);
        assert((((uint32_t)p3 >> Z52_PERSIST3_LUT_STR_SHIFT) & Z52_PERSIST3_LUT_STR_MASK) == 2u);

        /* Cold reboot: wipe state RAM and disarm gate; tick must restore modes, strengths, and re-arm gate */
        memset(g_ram, 0, sizeof(g_ram));
        g_armed = 0;
        z52_photo_fx_tick();
        assert(g_armed == 1);
        assert(z52_photo_fx_mist_menu_get() == Z52_PHOTO_FX_MIST_BLACK_50);
        assert(z52_photo_fx_grain_menu_get() == Z52_PHOTO_FX_GRAIN_HP5_HI);
        assert(z52_photo_fx_state()->mist_strength == 2u);
        assert(z52_photo_fx_state()->grain_strength == 2u);
        assert(strcmp(z52_photo_fx_mist_panel_short_label(0u), "B 1") == 0);
        assert(strcmp(z52_photo_fx_grain_panel_short_label(0u), "HP5 H") == 0);

        /* Out-of-range value 7 in SNOR Word 3 must clamp cleanly to OFF without arming */
        g_persist_word3 = z52_persist_encode_word(0x5Cu, (uint16_t)((7u << Z52_PERSIST3_MIST_SHIFT) | (7u << Z52_PERSIST3_GRAIN_SHIFT)));
        memset(g_ram, 0, sizeof(g_ram));
        g_armed = 0;
        z52_photo_fx_tick();
        assert(g_armed == 0);
        assert(z52_photo_fx_mist_menu_get() == Z52_PHOTO_FX_MIST_OFF);
        assert(z52_photo_fx_grain_menu_get() == Z52_PHOTO_FX_GRAIN_OFF);
    }

    printf("PHOTO_FX_HOST_OK\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([PhotoFxFeature()], target=Z52_C120_PROFILE),
                td_p / "z52_settings_gen.h",
            )
            run = compile_and_run_host_c(
                self,
                harness,
                include_dirs=[ROOT / "features" / "photo" / "photo_fx", td_p],
                extra_flags=("-Wall", "-Wextra", "-DZ52_I18N_HOST_TEST"),
                work_dir=td_p,
                ram_slots="#ifndef Z52_RAM_SLOTS_H\n#define Z52_RAM_SLOTS_H\n#endif\n",
                exe_name="test_fx",
            )
            self.assertIn("PHOTO_FX_HOST_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()

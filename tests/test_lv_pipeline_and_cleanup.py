"""Batch 7 regression tests: LV pipeline resource arbitration, runtime layer isolation, and Pure-RO checks."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, resolve_features
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.builder import RUNTIME_INCLUDE_DIRS, Feature
from z52patch.lv_gen import LvPipeRequest, collect_and_validate_lv_pipeline
from z52patch.plan import plan_build
from z52patch.target import Z52_C120_PROFILE

ROOT = Path(__file__).resolve().parent.parent
FW_DIR = ROOT / "firmware" / "z52_c120"
RUNTIME_DIR = ROOT / "runtime"
FEATURES_DIR = ROOT / "features"


class _DummyLvFeature(Feature):
    name = "dummy_lv"
    domain = "display"
    c_sources = (RUNTIME_DIR / "drivers" / "z52_lv_pipe.c",)

    def __init__(self, name: str, reqs: tuple[LvPipeRequest, ...]) -> None:
        self.name = name
        self._reqs = reqs

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return self._reqs


class TestRuntimeLayerBoundariesAndCleanup(unittest.TestCase):
    """Enforce final v3 5-directory runtime layout, strict dependency direction, and zero legacy leaks."""

    def test_runtime_root_has_zero_source_or_header_files(self) -> None:
        root_files = [p.name for p in RUNTIME_DIR.iterdir() if p.is_file()]
        self.assertEqual(root_files, [], f"Unexpected files in runtime/ root: {root_files}")
        subdirs = sorted(p.name for p in RUNTIME_DIR.iterdir() if p.is_dir())
        self.assertEqual(subdirs, ["codecs", "core", "drivers", "services", "ui"])
        self.assertNotIn(RUNTIME_DIR, RUNTIME_INCLUDE_DIRS)

    def test_strict_layer_include_direction(self) -> None:
        inc_re = re.compile(r'^\s*#include\s+"([^"]+)"', re.M)

        ui_headers = {p.name for p in (RUNTIME_DIR / "ui").rglob("*.h")}
        driver_headers = {p.name for p in (RUNTIME_DIR / "drivers").rglob("*.h")}
        codec_headers = {p.name for p in (RUNTIME_DIR / "codecs").rglob("*.h")}
        feature_headers = {p.name for p in FEATURES_DIR.rglob("*.h")}

        # 1. runtime/codecs/ MUST NOT include any runtime/ui/ or features/ headers
        for p in (RUNTIME_DIR / "codecs").rglob("*"):
            if p.suffix not in (".c", ".h"):
                continue
            incs = set(inc_re.findall(p.read_text(encoding="utf-8")))
            self.assertEqual(incs & ui_headers, set(), f"{p.name} must not depend on runtime/ui/: {incs & ui_headers}")
            self.assertEqual(incs & feature_headers, set(), f"{p.name} must not depend on features/: {incs & feature_headers}")
            self.assertNotIn("z52_disp_va.h", incs, f"{p.name} must not include obsolete z52_disp_va.h")

        # 2. runtime/drivers/ MUST NOT include any runtime/ui/ or features/ headers
        for p in (RUNTIME_DIR / "drivers").rglob("*"):
            if p.suffix not in (".c", ".h"):
                continue
            incs = set(inc_re.findall(p.read_text(encoding="utf-8")))
            self.assertEqual(incs & ui_headers, set(), f"{p.name} must not depend on runtime/ui/: {incs & ui_headers}")
            self.assertEqual(incs & feature_headers, set(), f"{p.name} must not depend on features/: {incs & feature_headers}")

        # 3. runtime/services/ MUST NOT include runtime/ui/, runtime/drivers/, runtime/codecs/, or features/
        for p in (RUNTIME_DIR / "services").rglob("*"):
            if p.suffix not in (".c", ".h"):
                continue
            incs = set(inc_re.findall(p.read_text(encoding="utf-8")))
            forbidden = ui_headers | driver_headers | codec_headers | feature_headers
            self.assertEqual(incs & forbidden, set(), f"{p.name} violates services layer boundary: {incs & forbidden}")

    def test_features_never_bypass_lv_driver_or_cross_include(self) -> None:
        inc_re = re.compile(r'^\s*#include\s+"([^"]+)"', re.M)
        feat_hdr_owners: dict[str, str] = {}
        for p in FEATURES_DIR.rglob("*.h"):
            feat_name = p.parent.name if p.parent.name != "tables" else p.parent.parent.name
            feat_hdr_owners[p.name] = feat_name

        for p in FEATURES_DIR.rglob("*.c"):
            feat_name = p.parent.name
            text = p.read_text(encoding="utf-8")
            # No direct writes or reads of lv->* / lv.* / z52_lv_pipe_cache()->
            for forbidden in (
                "lv->fc_lut_va",
                "lv->log_lut_va",
                "lv->photo_lut_va",
                "lv.fc_lut_va",
                "lv.log_lut_va",
                "lv.photo_lut_va",
                "lv->lut_gen",
                "lv.lut_gen",
                "z52_lv_pipe_cache()",
            ):
                self.assertNotIn(
                    forbidden,
                    text,
                    f"Feature {feat_name}/{p.name} bypasses Layer-2 LV driver via '{forbidden}'",
                )
            # No cross-feature header includes
            for hdr in inc_re.findall(text):
                owner = feat_hdr_owners.get(hdr)
                if owner is not None:
                    self.assertEqual(
                        owner,
                        feat_name,
                        f"Feature {feat_name}/{p.name} cross-includes {hdr} owned by {owner}",
                    )

    def test_removed_legacy_dead_types_absent(self) -> None:
        disp_h = (RUNTIME_DIR / "drivers" / "z52_disp_va.h").read_text(encoding="utf-8")
        self.assertNotIn("z52_va_bundle_t", disp_h)
        self.assertNotIn("Z52_VA_SLOT_CACHE_MAGIC", disp_h)

        lv_h = (RUNTIME_DIR / "drivers" / "z52_lv_pipe.h").read_text(encoding="utf-8")
        self.assertNotIn("Z52_LV_OWNER_PHOTO_LUT", lv_h)


class TestLvPipelineBuildArbitration(unittest.TestCase):
    """Verify build-time LiveView stage/resource conflict detection & BuildPlan determinism."""

    def test_full_preset_lv_pipeline_resolution_and_determinism(self) -> None:
        plan_a = plan_build(PRESETS["full"], mode="dynamic", profile="release", target=Z52_C120_PROFILE)
        plan_b = plan_build(list(reversed(PRESETS["full"])), mode="dynamic", profile="release", target=Z52_C120_PROFILE)
        self.assertEqual(plan_a.lv_pipeline, plan_b.lv_pipeline)

        by_key = {(r.feature, r.stage, r.resource): r for r in plan_a.lv_pipeline}
        self.assertEqual(len(by_key), 7)
        self.assertIn(("log_lut", "disp_va", "disp_va_m0"), by_key)
        self.assertLess(
            by_key[("false_color", "pre_display_pixel", "lv_yuv_buf")].priority,
            by_key[("log_lut", "pre_display_pixel", "lv_yuv_buf")].priority,
        )
        self.assertLess(
            by_key[("log_lut", "disp_va", "disp_va_m1")].priority,
            by_key[("log", "disp_va", "disp_va_m1")].priority,
        )
        self.assertEqual(by_key[("photo_fx", "pre_display_pixel", "lv_y_buf")].shoot_modes, ("photo",))
        self.assertEqual(by_key[("photo_lut", "isp_mipu_lv", "mipu_lv_hw")].shoot_modes, ("photo",))

        # Static & dynamic share identical LV pipeline declarations
        plan_s = plan_build(PRESETS["full"], mode="static", profile="release", target=Z52_C120_PROFILE)
        self.assertEqual(plan_s.lv_pipeline, plan_a.lv_pipeline)

    def test_static_menu_gen_returns_json_serializable_items(self) -> None:
        import json
        from z52patch.builder import PatchBuilder

        stock_pkg = ROOT / "local" / "origin_bin" / "Z5_2_0120.bin"
        if not stock_pkg.exists():
            self.skipTest("stock package not present")
        with tempfile.TemporaryDirectory() as td:
            res = PatchBuilder().build_features(
                resolve_features(["false_color"]),
                Path(td),
                name="fc_json_chk",
                dry_run=True,
            )
            encoded = json.dumps(res)
            self.assertIn('"lv_pipeline"', encoded)
            self.assertNotIn("page_spec", encoded)

    def test_rejects_unarbitrated_or_tied_same_stage_writers(self) -> None:
        # 1. Two single_writer consumers on overlapping buffers in same stage & mode -> REJECT
        f1 = _DummyLvFeature(
            "writer_a",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_yuv_buf", ("video",), priority=10, arbitration="single_writer"),),
        )
        f2 = _DummyLvFeature(
            "writer_b",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_y_buf", ("video",), priority=20, arbitration="single_writer"),),
        )
        with self.assertRaisesRegex(ValueError, "exclusive_priority"):
            collect_and_validate_lv_pipeline([f1, f2])

        # 2. Same priority tie even with exclusive_priority -> REJECT
        f3 = _DummyLvFeature(
            "writer_c",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_yuv_buf", ("video",), priority=10, arbitration="exclusive_priority"),),
        )
        f4 = _DummyLvFeature(
            "writer_d",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_y_buf", ("video",), priority=10, arbitration="exclusive_priority"),),
        )
        with self.assertRaisesRegex(ValueError, "priority tie"):
            collect_and_validate_lv_pipeline([f3, f4])

        # 3. Disjoint shoot modes ("photo" vs "video") are allowed as single_writer
        f_photo = _DummyLvFeature(
            "writer_p",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_y_buf", ("photo",), priority=10, arbitration="single_writer"),),
        )
        res = collect_and_validate_lv_pipeline([f1, f_photo])
        self.assertEqual(len(res), 2)

    def test_reserved_ro_analysis_and_display_geometry_interfaces(self) -> None:
        # read_only_analysis rejects read_write access
        bad_ro = _DummyLvFeature(
            "bad_scope",
            (LvPipeRequest("read_only_analysis", "read_write", "lv_yuv_buf", ("video",), priority=10),),
        )
        with self.assertRaisesRegex(ValueError, "does not allow access"):
            collect_and_validate_lv_pipeline([bad_ro])

        # Same-stage read_only observer + writer requires explicit ordering (distinct priority)
        writer = _DummyLvFeature(
            "w",
            (LvPipeRequest("pre_display_pixel", "read_write", "lv_yuv_buf", ("video",), priority=20),),
        )
        ro_tied = _DummyLvFeature(
            "ro",
            (LvPipeRequest("pre_display_pixel", "read_only", "lv_yuv_buf", ("video",), priority=20, arbitration="read_only"),),
        )
        with self.assertRaisesRegex(ValueError, "ambiguous read/write ordering"):
            collect_and_validate_lv_pipeline([writer, ro_tied])

        # Distinct ordering + reserved display_geometry stage pass cleanly
        ro_ok = _DummyLvFeature(
            "ro",
            (LvPipeRequest("read_only_analysis", "read_only", "lv_yuv_buf", ("video",), priority=5, arbitration="read_only"),),
        )
        geom_ok = _DummyLvFeature(
            "desqueeze_stub",
            (LvPipeRequest("display_geometry", "hw_config", "disp_geom_hw", ("video",), priority=10, arbitration="single_writer"),),
        )
        resolved = collect_and_validate_lv_pipeline([writer, ro_ok, geom_ok])
        self.assertEqual([r.stage for r in resolved], ["read_only_analysis", "pre_display_pixel", "display_geometry"])


class TestLvPipelineRuntimeAndPureRo(unittest.TestCase):
    """Host C runtime verification for arbitration, slot 53/17 single-grade, busy contention, and mode reset."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_lv_pipe_arbitration_busy_lock_and_mode_reset_c_behavior(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "fw_api.h"

static uint8_t  g_ram[4096];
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
#define Z52_RAM_H
#define Z52_GATE_H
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
} z52_lv_pipe_ctrl_t;
typedef struct {
    uint8_t _pad[0xC0];
    z52_lv_pipe_ctrl_t lv;
} z52_core_ram_t;
static inline volatile z52_core_ram_t *z52_core_ram(void) {
    return (volatile z52_core_ram_t *)(uintptr_t)Z52_STATE_RAM_VA;
}
static inline uint64_t z52_mem_to_pa(uint64_t addr, uint64_t len) { return (addr && len) ? addr : 0ULL; }
static inline uint64_t z52_mem_to_cacheable(uint64_t addr, uint64_t len) { return (addr && len) ? addr : 0ULL; }
static inline void z52_mem_dcache_inv_nodsb(const void *a, uint64_t l) { (void)a; (void)l; }
__attribute__((unused)) static inline void z52_mem_dcache_clean_inv_nodsb(const void *a, uint64_t l) { (void)a; (void)l; }
static inline void z52_mem_dsb_sy(void) {}

#include "z52_lv_pipe.c"
#include "z52_lv_lut3d.c"
#include "z52_str.c"

static void set_retained(uint64_t y, uint64_t uv, uint32_t fmt) {
    uint8_t *qbase = (uint8_t *)g_queue;
    uint8_t *node  = qbase + FW_LV_QUEUE_FIRST;
    memset(qbase, 0, FW_LV_QUEUE_STRIDE);
    node[0] = 1u;
    *(uint64_t *)(node + 0x20) = y;
    *(uint64_t *)(node + 0x28) = uv;
    *(uint32_t *)(node + 0x30) = fmt;
    *(uint64_t *)(node + 0xB0) = FW_LV_RELEASE_FN;
    *(uint64_t *)(qbase + FW_LV_QUEUE_PREV - 8) = 0ULL;
    *(uint64_t *)(qbase + FW_LV_QUEUE_PREV)     = (uint64_t)(uintptr_t)node;
}

static void fill_req(uint8_t *req, uint32_t fmt, uint8_t *y, uint8_t *uv, uint32_t disp_st) {
    memset(req, 0, 0x140);
    *(uint32_t *)(req + 0x0C) = disp_st;
    *(uint32_t *)(req + 0x08 + FW_LV_DESC_FMT_OFF)   = fmt;
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_Y_VA_OFF)  = (uint64_t)(uintptr_t)y;
    *(uint64_t *)(req + 0x08 + FW_LV_DESC_UV_VA_OFF) = (uint64_t)(uintptr_t)uv;
}

int main(void) {
    static uint32_t fc_lut[256];
    for (uint32_t i = 0u; i < 256u; i++) {
        fc_lut[i] = 0xAAu | (0xAAu << 8) | (0x33u << 16) | (0xCCu << 24);
    }
    static z52_video_3dlut_t v3d;
    memset(&v3d, 0, sizeof(v3d));
    v3d.magic = Z52_V3D_MAGIC;
    v3d.grid  = Z52_V3D_GRID;
    v3d.c_lo  = Z52_V3D_LOG_C_LO;
    v3d.c_hi  = Z52_V3D_LOG_C_HI;
    for (uint32_t i = 0u; i < 256u; i++) v3d.y1d[i] = 0x55u;
    for (uint32_t i = 0u; i < Z52_V3D_ENTRIES; i++) {
        v3d.table[i][0] = 128u; v3d.table[i][1] = 0x77u; v3d.table[i][2] = 0x88u;
    }

    static uint8_t ybuf[3][64 * 64];
    static uint8_t uvbuf[3][64 * 32];
    static uint8_t req[0x140];

    /* 1. Both Video 3D LUT and False Color submitted -> False Color wins priority */
    assert(z52_lv_pipe_set_video_3dlut(&v3d) == 1);
    assert(z52_lv_pipe_set_fc_lut(fc_lut) == 1);
    assert(z52_lv_pipe_fc_active() == 1);

    /* Prime frame 0 (no retained yet -> RETAIN_PRIMING bypass) */
    memset(ybuf[0], 0x20, sizeof(ybuf[0]));
    memset(uvbuf[0], 0x80, sizeof(uvbuf[0]));
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[0], uvbuf[0], 1u);
    uint64_t r53[4] = { (uint64_t)(uintptr_t)req, 0, 0, 0 };
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_stats_t st;
    z52_lv_pipe_get_stats(&st);
    assert(st.fc_frames == 0u && st.last_bypass_reason == Z52_LV_BYPASS_RETAIN_PRIMING);

    /* Frame 1: retained ybuf[0] graded by False Color on Slot 53; Slot 17 redirects WITHOUT re-grading */
    memset(ybuf[1], 0x20, sizeof(ybuf[1]));
    memset(uvbuf[1], 0x80, sizeof(uvbuf[1]));
    set_retained((uint64_t)(uintptr_t)ybuf[0], (uint64_t)(uintptr_t)uvbuf[0], FW_LV_FMT_NV12_8BIT);
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[1], uvbuf[1], 1u);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.fc_frames == 1u && st.log_lut_frames == 0u);
    assert(st.active_owner == Z52_LV_OWNER_FC && st.last_bypass_reason == Z52_LV_BYPASS_NONE);
    assert(ybuf[0][0] == 0xAAu);

    uint64_t r17[4] = { (uint64_t)(uintptr_t)(req + 8), 0, 0, 0 };
    z52_lv_pipe_submit_before(r17);
    assert(r17[0] == (uint64_t)(uintptr_t)z52_lv_pipe_cache()->direct_desc);
    z52_lv_pipe_get_stats(&st);
    assert(st.fc_frames == 1u); /* Slot 17 NEVER double-grades when task_active == 1 */
    assert(st.last_bypass_reason == Z52_LV_BYPASS_TASK_ACTIVE_SLOT17);
    r17[0] = 1u;
    z52_lv_pipe_submit_after(r17);
    assert(z52_lv_pipe_cache()->busy == 0u);

    /* 2. Disable False Color -> Video 3D LUT resumes cleanly */
    assert(z52_lv_pipe_clear_fc_lut() == 1);
    assert(z52_lv_pipe_fc_active() == 0);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    set_retained((uint64_t)(uintptr_t)ybuf[1], (uint64_t)(uintptr_t)uvbuf[1], FW_LV_FMT_NV12_8BIT);
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 1u);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 1u && st.active_owner == Z52_LV_OWNER_LOG_LUT);
    assert(ybuf[1][0] == 0x55u);

    /* 3. Busy-lock contention records BUSY_CONTENTION without clearing fc_input_y pairing */
    z52_lv_pipe_cache_t *borrowed = NULL;
    assert(z52_lv_pipe_try_acquire_borrow(&borrowed) == 1 && borrowed != NULL);
    assert(z52_lv_pipe_try_acquire_borrow(NULL) == 0);
    uint64_t prev_in_y = borrowed->fc_input_y;
    z52_lv_pipe_task_submit_before(r53);
    assert(borrowed->last_bypass_reason == Z52_LV_BYPASS_BUSY_CONTENTION);
    assert(borrowed->fc_input_y == prev_in_y);
    z52_lv_pipe_release_borrow();

    /* 4. Mode switch to Photo (shoot_mode=0) invalidates stale video frame pairing */
    g_shoot_mode = 0u;
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.active_owner == Z52_LV_OWNER_NONE);
    assert(st.last_bypass_reason == Z52_LV_BYPASS_WRONG_SHOOT_MODE);
    assert(z52_lv_pipe_cache()->fc_input_y == 0ULL && z52_lv_pipe_cache()->fc_held_desc == 0ULL);

    /* 5. Borrow + Y-guard API for photo_fx & video_active diagnostic guard */
    assert(z52_lv_pipe_video_active() == 1);
    assert(z52_lv_pipe_try_acquire_borrow(&borrowed) == 1);
    assert(z52_lv_pipe_guard_check_y(borrowed, Z52_LV_OWNER_PHOTO_FX, 0x10000ULL, 0x101u, 0x00400000u, 0x00040040u, 64u, 0x1234u, 0) == 0);
    z52_lv_pipe_guard_record_y(borrowed, Z52_LV_OWNER_PHOTO_FX, 0x10000ULL, 0x101u, 0x00400000u, 0x00040040u, 64u, 0x1111u, 0x1234u);
    assert(z52_lv_pipe_guard_check_y(borrowed, Z52_LV_OWNER_PHOTO_FX, 0x10000ULL, 0x101u, 0x00400000u, 0x00040040u, 64u, 0x1234u, 0) == 1);
    z52_lv_pipe_release_borrow();

    /* FC was already cleared in step 2; clearing Video 3D LUT makes z52_lv_pipe_video_active() == 0 */
    assert(z52_lv_pipe_clear_fc_lut() == 0);
    z52_lv_pipe_clear_video_3dlut();
    assert(z52_lv_pipe_video_active() == 0);

    /* 6. z52_str service UTF-8 safety & middle-ellipsis */
    char out[24];
    z52_format_display_name("Kodak_2383_SuperLong_FilmLook_Profile.cube", out, sizeof(out), Z52_STR_DISPLAY_NAME_MAX, 1);
    assert(strstr(out, "...") != NULL && strlen(out) <= 23u);
    char sh[8];
    z52_make_short_name("Kodak 2383", sh, sizeof(sh));
    assert(strcmp(sh, "Kodak2") == 0);

    printf("LV_PIPELINE_ARBITRATION_ALL_OK\n");
    return 0;
}
"""
        run = compile_and_run_host_c(self, harness, exe_name="test_lv_arb")
        self.assertIn("LV_PIPELINE_ARBITRATION_ALL_OK", run.stdout)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_all_relocated_drivers_codecs_and_str_are_aarch64_pure_ro(self) -> None:
        sources = (
            RUNTIME_DIR / "services" / "z52_str.c",
            RUNTIME_DIR / "services" / "z52_lut_io.c",
            RUNTIME_DIR / "drivers" / "z52_lv_pipe.c",
            RUNTIME_DIR / "drivers" / "z52_lv_lut3d.c",
            RUNTIME_DIR / "drivers" / "z52_disp_va.c",
            RUNTIME_DIR / "drivers" / "z52_isp_mipu.c",
            RUNTIME_DIR / "drivers" / "z52_isp_mipu_still.c",
            RUNTIME_DIR / "drivers" / "z52_still.c",
            RUNTIME_DIR / "drivers" / "z52_hud.c",
            RUNTIME_DIR / "codecs" / "z52_cube_fit.c",
            RUNTIME_DIR / "codecs" / "z52_cube_fit_photo.c",
            RUNTIME_DIR / "codecs" / "z52_cube_fit_video.c",
            RUNTIME_DIR / "codecs" / "z52_wav_io.c",
        )
        assert_aarch64_pure_ro(
            self,
            sources,
            include_dirs=[FW_DIR, *RUNTIME_INCLUDE_DIRS],
            ram_slots={"gate": (0x0A165F0100, 0x640)},
        )

    def test_z52_ctl_extracts_all_16_lut_slots(self) -> None:
        import struct
        from tools import z52_ctl

        for hdr, struct_name, defaults in (
            (z52_ctl.PHOTO_LUT_HEADER, "z52_photo_lut_state_t", z52_ctl.PHOTO_LUT_V2_DEFAULTS),
            (z52_ctl.LOG_LUT_HEADER, "z52_log_lut_state_t", z52_ctl.LOG_LUT_V2_DEFAULTS),
        ):
            layout = z52_ctl._parse_c_struct_layout([z52_ctl.LUT_IO_HEADER, hdr], struct_name, defaults)
            raw = bytearray(1024)
            crc_off, _, _ = layout["slot_crc"]
            src_off, _, _ = layout["slot_src"]
            name_off, name_stride, _ = layout["slot_names"]
            short_off, short_stride, _ = layout["slot_shorts"]
            for i in range(16):
                struct.pack_into("<I", raw, crc_off + i * 4, 0xA0000000 + i)
                raw[src_off + i] = ord("A")
                raw[name_off + i * name_stride : name_off + i * name_stride + 4] = f"S{i + 1:02d}\0".encode()
                raw[short_off + i * short_stride : short_off + i * short_stride + 4] = f"L{i + 1:02d}\0".encode()
            bank = z52_ctl._extract_slot_bank_fields(bytes(raw), layout, include_persist=False)
            self.assertEqual(len(bank["slot_crcs"]), 16)
            self.assertEqual(len(bank["slot_srcs"]), 16)
            self.assertEqual(len(bank["slot_names"]), 16)
            self.assertEqual(len(bank["slot_shorts"]), 16)
            self.assertEqual(bank["slot_names"][15], "S16")
            self.assertEqual(bank["slot_shorts"][15], "L16")
            self.assertEqual(bank["slot_crcs"][15], "0xa000000f")


if __name__ == "__main__":
    unittest.main()

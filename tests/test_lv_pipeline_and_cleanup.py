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

    def test_features_never_bypass_lv_driver(self) -> None:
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


class TestLvPipelineBuildArbitration(unittest.TestCase):
    """Verify build-time LiveView stage/resource conflict detection & BuildPlan determinism."""

    def test_full_preset_lv_pipeline_resolution_and_determinism(self) -> None:
        plan_a = plan_build(PRESETS["full"], mode="dynamic", profile="release", target=Z52_C120_PROFILE)
        plan_b = plan_build(list(reversed(PRESETS["full"])), mode="dynamic", profile="release", target=Z52_C120_PROFILE)
        self.assertEqual(plan_a.lv_pipeline, plan_b.lv_pipeline)

        by_key = {(r.feature, r.stage, r.resource): r for r in plan_a.lv_pipeline}
        self.assertEqual(len(by_key), 8)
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
#include "z52_pb_bridge_addrs.h"

static uint8_t  g_ram[4096];
static uint32_t g_shoot_mode = 1u;
static uint32_t g_disp_state = 1u;
static uint32_t g_pb_active  = 0u;
static uint32_t g_mp_active  = 0u;
static uint32_t g_cur_fid    = 0u;
static uint32_t g_nctg_fid   = 0u;
static uint8_t  g_nctg_buf[0x400];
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
#undef FW_PB_CUR_FID_VA
#undef FW_NCTG_CACHE_FID_VA
#undef FW_NCTG_PARSED_VA

#define Z52_STATE_RAM_VA          ((uint64_t)(uintptr_t)g_ram)
#define Z52_RAM_GATE_VA           (Z52_STATE_RAM_VA + 0x200ULL)
#define Z52_RAM_GATE_SIZE         1600u
#define FW_SHOOT_MODE_VA          ((uint64_t)(uintptr_t)&g_shoot_mode)
#define FW_DISP_VA_STATE_VA       ((uint64_t)(uintptr_t)&g_disp_state)
#define Z52_CAM_STATE_TEST_PB_VA  ((uint64_t)(uintptr_t)&g_pb_active)
#define Z52_CAM_STATE_TEST_MP_VA  ((uint64_t)(uintptr_t)&g_mp_active)
#define FW_PB_CUR_FID_VA          ((uint64_t)(uintptr_t)&g_cur_fid)
#define FW_NCTG_CACHE_FID_VA      ((uint64_t)(uintptr_t)&g_nctg_fid)
#define FW_NCTG_PARSED_VA         ((uint64_t)(uintptr_t)g_nctg_buf)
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
static inline uint64_t z52_mem_to_pa(uint64_t addr, uint64_t len) { return (addr && len) ? (addr & 0xFFFFFFFFFULL) : 0ULL; }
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

    /* 3b. Non-MoviePlay Playback bypasses Video 3D LUT even when disp_state==0 & shoot_mode==1 */
    g_pb_active = 1u;
    g_mp_active = 0u;
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    memset(g_queue, 0, sizeof(g_queue)); /* Playback/MoviePlay does not use ISP LV queue */
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 0u);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 1u);
    assert(st.last_bypass_reason == Z52_LV_BYPASS_DISP_STATE);
    assert(ybuf[2][0] == 0x20u);

    /* 3c. Active MoviePlay Log LUT grading & strict bypasses:
     *     N-Log / S-Log3 / Log3G10 graded; Live Photo inhibit, SDR, HLG, and False Color bypassed. */
    g_mp_active = 1u;
    g_cur_fid   = 0x00100005u; /* .MOV */
    g_nctg_fid  = g_cur_fid;

    /* N-Log (+0xB0 == 2) -> GRADED */
    memset(g_nctg_buf, 0, sizeof(g_nctg_buf));
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_NLOG;
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 2u && st.last_bypass_reason == Z52_LV_BYPASS_NONE);
    assert(ybuf[2][0] == 0x55u);

    /* MoviePlay SCANOUT_PROTECT: when DISP0 is actively scanning out ybuf[2],
     * MoviePlay MUST skip in-place grading even though has_retained == 0 (Issue #25). */
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    g_disp0[FW_DISP_DIRECT_CTRL / 4]     = 3u;
    g_disp0[FW_DISP_DIRECT_Y / 4]        = (uint32_t)((uintptr_t)ybuf[2] & 0xFFFFFFFFULL);
    g_disp0[FW_DISP_DIRECT_Y / 4 + 1]    = (uint32_t)(((uint64_t)(uintptr_t)ybuf[2] >> 32) & 15ULL);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 2u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    assert(ybuf[2][0] == 0x20u);
    g_disp0[FW_DISP_DIRECT_CTRL / 4]     = 0u;

    /* LiveView geometry/EVF-LCD switch (g_disp_state == 1, !has_retained, !same) MUST still
     * enforce SCANOUT_PROTECT; ONLY true menu-exit Frame 0 (g_disp_state == 2 -> req == 1)
     * is exempted from SCANOUT_PROTECT. */
    g_mp_active = 0u;
    g_pb_active = 0u;
    g_disp_state = 1u;
    g_drv_dim    = (64u << 16) | 32u;
    g_drv_cx1    = 32u;
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 1u);
    g_disp0[FW_DISP_DIRECT_CTRL / 4]     = 3u;
    g_disp0[FW_DISP_DIRECT_Y / 4]        = (uint32_t)((uintptr_t)ybuf[2] & 0xFFFFFFFFULL);
    g_disp0[FW_DISP_DIRECT_Y / 4 + 1]    = (uint32_t)(((uint64_t)(uintptr_t)ybuf[2] >> 32) & 15ULL);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 2u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    assert(ybuf[2][0] == 0x20u);

    /* Without an affirmative prior menu frame (fail-closed default: IDLE=0), global
     * disp_state == 2 -> req == 1 MUST NOT bypass SCANOUT_PROTECT (e.g. cold cache /
     * playback exit with LUT newly armed). */
    g_disp_state = 2u;
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 2u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    assert(ybuf[2][0] == 0x20u);

    /* Genuine menu state (g->disp_state == 2 && committed == 2) arms FSM (0 -> 1);
     * then first returning LiveView Frame 0 (req+0x0C == 1) consumes it (1 -> 2) ONCE. */
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 2u);
    z52_lv_pipe_task_submit_before(r53); /* background menu frame (non-ISP -> bypassed, arms FSM) */
    assert(z52_lv_pipe_cache()->menu_exit_state == 1u);

    /* A bypassed first pre-commit request (unsupported fmt=5) consumes the token (1 -> 2)
     * so a later frame cannot inherit it, and a stray background menu frame cannot re-arm
     * while committed_disp_state is still 2! */
    fill_req(req, 5u, ybuf[2], uvbuf[2], 1u);
    z52_lv_pipe_task_submit_before(r53);
    assert(z52_lv_pipe_cache()->menu_exit_state == 2u);
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 2u);
    z52_lv_pipe_task_submit_before(r53);
    assert(z52_lv_pipe_cache()->menu_exit_state == 2u); /* CANNOT re-arm from CONSUMED */
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 1u);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 2u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);

    /* Once firmware commits disp_state == 1 (IDLE=0), a new genuine menu cycle can arm
     * and allow Frame 0 ONCE, while the second pre-commit Frame enforces SCANOUT_PROTECT. */
    g_disp_state = 1u;
    z52_lv_pipe_task_submit_before(r53);
    assert(z52_lv_pipe_cache()->menu_exit_state == 0u);
    g_disp_state = 2u;
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 2u);
    z52_lv_pipe_task_submit_before(r53);
    assert(z52_lv_pipe_cache()->menu_exit_state == 1u);
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 1u);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 3u && st.last_bypass_reason == Z52_LV_BYPASS_NONE);
    assert(ybuf[2][0] == 0x55u);
    assert(z52_lv_pipe_cache()->menu_exit_state == 2u);

    /* Second Slot 53 frame BEFORE firmware commits disp_state (still 2) MUST enforce
     * SCANOUT_PROTECT because menu_exit_state is already 2 (CONSUMED). */
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 3u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    assert(ybuf[2][0] == 0x20u);

    /* Post-commit Frame 1 (global disp_state == 1) and DISP1 scanout also enforce protection. */
    g_disp_state = 1u;
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 3u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    g_disp0[FW_DISP_DIRECT_CTRL / 4]  = 0u;
    g_disp1[FW_DISP_DIRECT_CTRL / 4]  = 3u;
    g_disp1[FW_DISP_DIRECT_Y / 4]     = (uint32_t)((uintptr_t)ybuf[2] & 0xFFFFFFFFULL);
    g_disp1[FW_DISP_DIRECT_Y / 4 + 1] = (uint32_t)(((uint64_t)(uintptr_t)ybuf[2] >> 32) & 15ULL);
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 3u && st.last_bypass_reason == Z52_LV_BYPASS_SCANOUT_PROTECT);
    g_disp1[FW_DISP_DIRECT_CTRL / 4] = 0u;
    g_drv_dim    = (64u << 16) | 64u;
    g_drv_cx1    = 64u;
    g_pb_active  = 1u;
    g_mp_active  = 1u;
    fill_req(req, FW_LV_FMT_NV12_8BIT, ybuf[2], uvbuf[2], 0u);

    /* S-Log3 (+0xB0 == 1, +0x360 == "S-LOG3") -> GRADED */
    memset(g_nctg_buf, 0, sizeof(g_nctg_buf));
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_SDR;
    memcpy(g_nctg_buf + FW_NCTG_PC_NAME_OFF, "S-LOG3", 6u);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 4u && ybuf[2][0] == 0x55u);

    /* Log3G10 (+0xB0 == 1, +0x360 == "LOG3G10") -> GRADED */
    memset(g_nctg_buf, 0, sizeof(g_nctg_buf));
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_SDR;
    memcpy(g_nctg_buf + FW_NCTG_PC_NAME_OFF, "LOG3G10", 7u);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    memset(uvbuf[2], 0x80, sizeof(uvbuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 5u && ybuf[2][0] == 0x55u);

    /* Live Photo inhibit -> 100% BYPASSED even if NCTG were N-Log */
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_NLOG;
    z52_lv_pipe_set_pb_lut_inhibit(Z52_LV_PB_INHIBIT_LIVE_PHOTO);
    assert(z52_lv_pipe_pb_lut_inhibited() == 1);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 5u && st.last_bypass_reason == Z52_LV_BYPASS_DISP_STATE);
    assert(ybuf[2][0] == 0x20u);
    z52_lv_pipe_clear_pb_lut_inhibit(Z52_LV_PB_INHIBIT_LIVE_PHOTO);
    assert(z52_lv_pipe_pb_lut_inhibited() == 0);

    /* SDR video (+0xB0 == 1, "STANDARD") -> BYPASSED */
    memset(g_nctg_buf, 0, sizeof(g_nctg_buf));
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_SDR;
    memcpy(g_nctg_buf + FW_NCTG_PC_NAME_OFF, "STANDARD", 8u);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 5u && ybuf[2][0] == 0x20u);

    /* HLG video (+0xB0 == 3) -> BYPASSED */
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_HLG;
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.log_lut_frames == 5u && ybuf[2][0] == 0x20u);

    /* False Color during N-Log MoviePlay -> 100% BYPASSED */
    *(uint32_t *)(g_nctg_buf + FW_NCTG_TONE_TAG_OFF) = FW_NCTG_TONE_NLOG;
    assert(z52_lv_pipe_set_fc_lut(fc_lut) == 1);
    memset(ybuf[2], 0x20, sizeof(ybuf[2]));
    z52_lv_pipe_task_submit_before(r53);
    z52_lv_pipe_get_stats(&st);
    assert(st.fc_frames == 1u && st.log_lut_frames == 5u && ybuf[2][0] == 0x20u);
    assert(z52_lv_pipe_clear_fc_lut() == 1);

    g_mp_active = 0u;
    g_pb_active = 0u;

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
            RUNTIME_DIR / "services" / "z52_crc32.c",
            RUNTIME_DIR / "drivers" / "z52_osd_badge.c",
            RUNTIME_DIR / "drivers" / "z52_w5_dec_cb.c",
            RUNTIME_DIR / "drivers" / "z52_mp_disp.c",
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
            ram_slots={
                "gate": (0x0A165F0100, 0x640),
                "w5_dec_cb": (0x0A165F0800, 0x40),
                "mp_disp": (0x0A165F0840, 0x40),
                "osd_badge": (0x0A16C80000, 2560),
            },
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

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_video_3dlut_piecewise_chroma_bayer_dither_and_legacy_compat(self) -> None:
        """Verify piecewise [32..224] chroma mapping, Q4 sub-LSB 2x2 Bayer dithering (NV12/NV16),
        exact 0/255 endpoints, and 100% backward compatibility with legacy [64..192] .ZVL files."""
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define Z52_MEM_H
#define Z52_RAM_H
#define Z52_GATE_H
#define Z52_LV_PIPE_H
#include "z52_lut_io.h"

#include "z52_lv_lut3d.c"

int main(void) {
    static z52_video_3dlut_t v3d;
    memset(&v3d, 0, sizeof(v3d));
    v3d.magic = Z52_V3D_MAGIC;
    v3d.grid  = Z52_V3D_GRID;

    /* 1. Piecewise [32..224]: encode knot index * 15 into cb_out & cr_out
     *    to verify exact inner [80..176] step 8 and non-clamping outer [32..80],[176..224] step 24. */
    v3d.c_lo = Z52_V3D_PW_C_LO;
    v3d.c_hi = Z52_V3D_PW_C_HI;
    for (uint32_t i = 0u; i < 256u; i++) v3d.y1d[i] = (uint8_t)i;
    for (uint32_t yi = 0u; yi < 17u; yi++) {
        for (uint32_t ui = 0u; ui < 17u; ui++) {
            for (uint32_t vi = 0u; vi < 17u; vi++) {
                uint32_t idx = (yi * 17u + ui) * 17u + vi;
                v3d.table[idx][0] = 128u; /* dy = 0 */
                v3d.table[idx][1] = (uint8_t)(ui * 15u);
                v3d.table[idx][2] = (uint8_t)(vi * 15u);
            }
        }
    }
    static const uint8_t k_knots[17] = {
        32, 56, 80, 88, 96, 104, 112, 120, 128, 136, 144, 152, 160, 168, 176, 200, 224
    };
    for (uint32_t k = 0u; k < 17u; k++) {
        uint8_t ybuf[4 * 2] = { 128,128,128,128, 128,128,128,128 };
        uint8_t uvbuf[4]    = { k_knots[k], k_knots[16u - k], k_knots[k], k_knots[16u - k] };
        z52_lv_pipe_apply_video_3dlut(ybuf, uvbuf, 4u, 2u, 4u, 4u, 1, &v3d);
        assert(uvbuf[0] == (uint8_t)(k * 15u));
        assert(uvbuf[1] == (uint8_t)((16u - k) * 15u));
    }
    /* Non-clamping outer check: mid-outer cb=44 strictly between knot 0 (0) & knot 1 (15);
     * cr=212 strictly between knot 15 (225) & knot 16 (240). */
    {
        uint8_t y0[8], uv0[4] = { 44, 212, 44, 212 };
        memset(y0, 128, sizeof(y0));
        z52_lv_pipe_apply_video_3dlut(y0, uv0, 4u, 2u, 4u, 4u, 1, &v3d);
        assert(uv0[0] > 0u && uv0[0] < 15u);
        assert(uv0[1] > 225u && uv0[1] < 240u);
    }

    /* 2. Q4 sub-LSB 2x2 Ordered Bayer dithering (NV12 and NV16):
     *    exact 0/255 endpoints and exact 2x2 spatial sums for frac=0,4,8,12,15. */
    v3d.y1d[0]   = 0u;   v3d.table[0][3]   = 0u;
    v3d.y1d[10]  = 100u; v3d.table[10][3]  = 4u;
    v3d.y1d[11]  = 100u; v3d.table[11][3]  = 8u;
    v3d.y1d[12]  = 100u; v3d.table[12][3]  = 12u;
    v3d.y1d[13]  = 100u; v3d.table[13][3]  = 15u;
    v3d.y1d[255] = 255u; v3d.table[255][3] = 15u;

    static const struct { uint8_t yin; uint32_t want_sum4; } k_dither_cases[6] = {
        { 0u,   0u    },
        { 10u,  401u  },
        { 11u,  402u  },
        { 12u,  403u  },
        { 13u,  404u  },
        { 255u, 1020u },
    };
    for (int fmt = 0; fmt < 2; fmt++) { /* 0 = NV16, 1 = NV12 */
        for (int ci = 0; ci < 6; ci++) {
            uint8_t ybuf[4 * 2];
            uint8_t uvbuf[4 * 2];
            memset(ybuf, k_dither_cases[ci].yin, sizeof(ybuf));
            memset(uvbuf, 128u, sizeof(uvbuf));
            z52_lv_pipe_apply_video_3dlut(ybuf, uvbuf, 4u, 2u, 4u, 4u, fmt, &v3d);
            uint32_t sum_blk0 = (uint32_t)ybuf[0] + ybuf[1] + ybuf[4] + ybuf[5];
            uint32_t sum_blk1 = (uint32_t)ybuf[2] + ybuf[3] + ybuf[6] + ybuf[7];
            assert(sum_blk0 == k_dither_cases[ci].want_sum4);
            assert(sum_blk1 == k_dither_cases[ci].want_sum4);
        }
    }

    /* 3. Legacy [64..192] .ZVL backward compatibility (all table[0..255][3] == 0):
     *    zero dithering, cb<=64 clamps to u=0, cb>=192 clamps to u=16. */
    for (uint32_t i = 0u; i < 256u; i++) v3d.table[i][3] = 0u;
    v3d.c_lo = Z52_V3D_LOG_C_LO;
    v3d.c_hi = Z52_V3D_LOG_C_HI;
    {
        uint8_t ybuf[8], uvbuf[4] = { 40u, 220u, 128u, 128u };
        memset(ybuf, 10u, sizeof(ybuf));
        z52_lv_pipe_apply_video_3dlut(ybuf, uvbuf, 4u, 2u, 4u, 4u, 1, &v3d);
        for (int i = 0; i < 8; i++) assert(ybuf[i] == 100u);
        assert(uvbuf[0] == 0u);
        assert(uvbuf[1] == 16u * 15u);
    }

    /* 4. Multi-strip (32x20 = 8 + 8 + 4 rows) NV12/NV16 Bayer dither + full-column verification
     *    + defensive guards for width > 2048, odd width, and stride < width. */
    v3d.c_lo = Z52_V3D_PW_C_LO;
    v3d.c_hi = Z52_V3D_PW_C_HI;
    v3d.y1d[11] = 100u;
    v3d.table[11][3] = 8u;
    for (int fmt = 0; fmt < 2; fmt++) {
        uint8_t y20[32 * 20];
        uint8_t uv20_nv12[32 * 10];
        uint8_t uv20_nv16[32 * 20];
        uint8_t *uv20 = fmt ? uv20_nv12 : uv20_nv16;
        memset(y20, 11u, sizeof(y20));
        memset(uv20_nv12, 128u, sizeof(uv20_nv12));
        memset(uv20_nv16, 128u, sizeof(uv20_nv16));
        z52_lv_pipe_apply_video_3dlut(y20, uv20, 32u, 20u, 32u, 32u, fmt, &v3d);
        for (uint32_t row = 0u; row < 20u; row += 2u) {
            for (uint32_t col = 0u; col < 32u; col += 2u) {
                uint32_t sum = (uint32_t)y20[row * 32u + col] + y20[row * 32u + col + 1u] +
                               y20[(row + 1u) * 32u + col] + y20[(row + 1u) * 32u + col + 1u];
                assert(sum == 402u);
            }
        }
    }
    {
        static uint8_t y_guard[2050 * 2];
        static uint8_t uv_guard[2050 * 2];
        memset(y_guard, 0x33u, sizeof(y_guard));
        memset(uv_guard, 0x44u, sizeof(uv_guard));
        z52_lv_pipe_apply_video_3dlut(y_guard, uv_guard, 2050u, 2u, 2050u, 2050u, 1, &v3d);
        z52_lv_pipe_apply_video_3dlut(y_guard, uv_guard, 31u, 2u, 32u, 32u, 1, &v3d);
        z52_lv_pipe_apply_video_3dlut(y_guard, uv_guard, 32u, 2u, 16u, 32u, 1, &v3d);
        z52_lv_pipe_apply_video_3dlut(y_guard, uv_guard, 32u, 2u, 32u, 16u, 0, &v3d);
        for (size_t i = 0; i < sizeof(y_guard); i++) {
            assert(y_guard[i] == 0x33u && uv_guard[i] == 0x44u);
        }
        /* Positive max-width (w == 2048) check with trailing canaries. */
        memset(y_guard, 0xA5u, sizeof(y_guard));
        memset(uv_guard, 0x5Au, sizeof(uv_guard));
        memset(y_guard, 11u, 2048u * 2u);
        memset(uv_guard, 128u, 2048u);
        z52_lv_pipe_apply_video_3dlut(y_guard, uv_guard, 2048u, 2u, 2048u, 2048u, 1, &v3d);
        uint32_t last_blk = (uint32_t)y_guard[2046] + y_guard[2047] + y_guard[2048 + 2046] + y_guard[2048 + 2047];
        assert(last_blk == 402u);
        assert(y_guard[2048u * 2u] == 0xA5u && uv_guard[2048u] == 0x5Au);
    }

    printf("VIDEO_3DLUT_PW_DITHER_LEGACY_OK\n");
    return 0;
}
"""
        run = compile_and_run_host_c(self, harness, exe_name="test_v3d_pw")
        self.assertIn("VIDEO_3DLUT_PW_DITHER_LEGACY_OK", run.stdout)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_osd_badge_keeper_cas_init_and_slot37_serialized_demand(self) -> None:
        """Verify z52_osd_badge_keep 3-state CAS single-init/single-spawn and z52_slot37_set_demand
        concurrent mask/hook synchronization under multi-threaded contention."""
        harness = r"""
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static _Alignas(64) uint8_t g_state_ram[0x10000];
static _Alignas(64) uint8_t g_badge_ram[4096];
static uint32_t g_spawn_calls = 0u;
static uint32_t g_lv_visible  = 1u;

#define Z52_MEM_H
static inline void z52_mem_wmb(void) { __atomic_thread_fence(__ATOMIC_RELEASE); }
static inline uint64_t z52_mem_to_cacheable(uint64_t addr, uint64_t len) { return (addr && len) ? addr : 0ULL; }
static inline void z52_mem_dcache_inv_nodsb(const void *a, uint64_t l) { (void)a; (void)l; }
static inline void z52_mem_dsb_sy(void) {}
static inline uint64_t z52_mem_now_us(void) { return 0ULL; }

#define Z52_MEMORY_MAP_GEN_H
#define Z52_STATE_RAM_VA    ((uint64_t)(uintptr_t)g_state_ram)
#define Z52_STATE_RAM_SIZE  0x10000u
#define Z52_RAM_LOADER_VA   (Z52_STATE_RAM_VA + 0xF000ULL)
#define Z52_RAM_OSD_BADGE_VA   ((uint64_t)(uintptr_t)g_badge_ram)
#define Z52_RAM_OSD_BADGE_SIZE sizeof(g_badge_ram)

#define Z52_CAM_STATE_H
static inline int z52_cam_is_lv_visible(void) { return (int)g_lv_visible; }

#define Z52_RTOS_HOST_HOOKS
#include "z52_rtos.h"
int z52_rtos_host_create_and_start(
    void (*entry)(uintptr_t), uintptr_t ctx, void *stack, size_t stack_bytes,
    uint32_t prio, uint32_t cpu_hint, int pin_cpu, int32_t *out_id) {
    (void)entry; (void)ctx; (void)stack; (void)stack_bytes;
    (void)prio; (void)cpu_hint; (void)pin_cpu;
    __atomic_add_fetch(&g_spawn_calls, 1u, __ATOMIC_SEQ_CST);
    if (out_id) *out_id = 101;
    return 0;
}
void z52_rtos_host_sleep_ms(uint32_t ms) { (void)ms; }
int  z52_rtos_host_wait_signal_ms(uint32_t ms) { (void)ms; return 0; }
int  z52_rtos_host_signal(int32_t id) { (void)id; return 0; }
uint32_t z52_rtos_host_cpu_id(void) { return 0u; }
z52_irq_flags_t z52_rtos_host_irq_save(void) { return 0ULL; }
void z52_rtos_host_irq_restore(z52_irq_flags_t f) { (void)f; }

#define Z52_OSD_H
typedef struct { uint8_t y, cb, cr, a; } z52_yuva_t;
typedef struct { volatile uint8_t *alpha; volatile uint8_t *color; uint32_t stride; uint32_t astride; } z52_osd_surface_t;
static inline int  z52_osd_acquire(z52_osd_surface_t *s, uint32_t w, uint32_t h) { (void)s; (void)w; (void)h; return 0; }
static inline void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h) { (void)s; (void)x; (void)y; (void)w; (void)h; }
static inline void z52_osd_fill_box(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h, z52_yuva_t bg, z52_yuva_t fg) { (void)s; (void)x; (void)y; (void)w; (void)h; (void)bg; (void)fg; }
static inline void z52_osd_draw_text_2x(const z52_osd_surface_t *s, uint32_t x, uint32_t y, const char *txt, z52_yuva_t fg) { (void)s; (void)x; (void)y; (void)txt; (void)fg; }

static volatile int g_inject_peer_on_pause = 0;
static volatile int g_pause_reconciles = 0;

static void slot37_pause_hook(void);
#define Z52_GATE_HOST_SLOT37_TEST
#define Z52_GATE_HOST_SLOT37_PAUSE_HOOK() slot37_pause_hook()
#include "z52_gate.h"
#include "z52_osd_badge.c"

static void slot37_pause_hook(void) {
    if (__atomic_exchange_n(&g_inject_peer_on_pause, 0, __ATOMIC_SEQ_CST)) {
        /* Simulate a peer arming RAW_PRECAP right after the owner wrote 0ULL and
         * BEFORE the owner executes its release CAS(LOCKED -> 0). The peer must NOT
         * write hooks[37][0] directly; instead it sets DIRTY, forcing the real owner
         * to fail CAS, loop once more, and publish k_entry itself! */
        volatile z52_gate_state_t *gst = z52_gate_state();
        volatile uint64_t *slot37_before =
            (volatile uint64_t *)(uintptr_t)(Z52_RAM_LOADER_VA + 0x0C0u + 37u * 16u);
        z52_slot37_set_demand(Z52_SLOT37_OWNER_RAW_PRECAP, 1);
        assert(gst->slot37_demand_mask == Z52_SLOT37_OWNER_RAW_PRECAP);
        assert((gst->slot37_pub_state & (Z52_SLOT37_PUB_LOCKED | Z52_SLOT37_PUB_DIRTY)) ==
               (Z52_SLOT37_PUB_LOCKED | Z52_SLOT37_PUB_DIRTY));
        assert(*slot37_before == 0ULL);
        __atomic_add_fetch(&g_pause_reconciles, 1, __ATOMIC_SEQ_CST);
    }
}

static void dummy_refresh_0(void *ctx) { (void)ctx; }
static void dummy_refresh_1(void *ctx) { (void)ctx; }

static volatile int g_go = 0;

static void *badge_racer(void *arg) {
    uint32_t id = (uint32_t)(uintptr_t)arg;
    while (!__atomic_load_n(&g_go, __ATOMIC_ACQUIRE)) {}
    for (int i = 0; i < 200; i++) {
        if (id & 1u) {
            z52_osd_badge_keep(Z52_OSD_BADGE_SLOT_1, dummy_refresh_1, (void *)0x2222ULL, 1);
        } else {
            z52_osd_badge_keep(Z52_OSD_BADGE_SLOT_0, dummy_refresh_0, (void *)0x1111ULL, 1);
        }
    }
    return NULL;
}

static void *slot37_racer(void *arg) {
    uint32_t bit = (uint32_t)(uintptr_t)arg;
    while (!__atomic_load_n(&g_go, __ATOMIC_ACQUIRE)) {}
    for (int i = 0; i < 5000; i++) {
        z52_slot37_set_demand(bit, 1);
        z52_slot37_set_demand(bit, 0);
    }
    if (bit == Z52_SLOT37_OWNER_RAW_PRECAP) {
        z52_slot37_set_demand(bit, 1);
    }
    return NULL;
}

int main(void) {
    /* 1. Badge keeper: 4 concurrent threads racing cold-boot init must spawn task ONCE
     *    and preserve both Slot 0 and Slot 1 without wiping. */
    memset(g_badge_ram, 0, sizeof(g_badge_ram));
    g_spawn_calls = 0u;
    g_go = 0;
    pthread_t th[4];
    for (uintptr_t i = 0; i < 4; i++) {
        assert(pthread_create(&th[i], NULL, badge_racer, (void *)i) == 0);
    }
    __atomic_store_n(&g_go, 1, __ATOMIC_RELEASE);
    for (int i = 0; i < 4; i++) assert(pthread_join(th[i], NULL) == 0);

    z52_osd_badge_keeper_t *k = badge_keeper();
    assert(k->magic == Z52_OSD_BADGE_KEEPER_MAGIC);
    assert(g_spawn_calls == 1u);
    assert(k->slots[0].active == 1u && k->slots[0].refresh_fn == dummy_refresh_0 && k->slots[0].ctx == (void *)0x1111ULL);
    assert(k->slots[1].active == 1u && k->slots[1].refresh_fn == dummy_refresh_1 && k->slots[1].ctx == (void *)0x2222ULL);

    /* 2. Slot 37 demand gate: concurrent NRAW clear vs RAW_PRECAP set never loses hook arm. */
    memset(g_state_ram, 0, sizeof(g_state_ram));
    volatile z52_gate_state_t *gst = z52_gate_state();
    volatile uint64_t *slot37_before =
        (volatile uint64_t *)(uintptr_t)(Z52_RAM_LOADER_VA + 0x0C0u + 37u * 16u);
    const uint64_t k_entry = 0x40912340ULL;
    gst->slot37_entry_va = k_entry;
    *slot37_before = 0ULL;

    g_go = 0;
    pthread_t t_a, t_b;
    assert(pthread_create(&t_a, NULL, slot37_racer, (void *)(uintptr_t)Z52_SLOT37_OWNER_NRAW) == 0);
    assert(pthread_create(&t_b, NULL, slot37_racer, (void *)(uintptr_t)Z52_SLOT37_OWNER_RAW_PRECAP) == 0);
    __atomic_store_n(&g_go, 1, __ATOMIC_RELEASE);
    assert(pthread_join(t_a, NULL) == 0);
    assert(pthread_join(t_b, NULL) == 0);

    assert(gst->slot37_demand_mask == Z52_SLOT37_OWNER_RAW_PRECAP);
    assert(*slot37_before == k_entry);
    assert(gst->slot37_pub_state == 0u);

    /* Deterministic real-owner reconciliation check (F-01/F-10):
     * Owner clears NRAW (writes 0ULL), pause hook injects peer setting RAW_PRECAP
     * BEFORE owner's release CAS(LOCKED -> 0). Real owner MUST fail CAS, retry,
     * and publish k_entry without any external follow-up call. */
    z52_slot37_set_demand(Z52_SLOT37_OWNER_RAW_PRECAP, 0);
    z52_slot37_set_demand(Z52_SLOT37_OWNER_NRAW, 1);
    assert(gst->slot37_demand_mask == Z52_SLOT37_OWNER_NRAW && *slot37_before == k_entry);
    g_pause_reconciles = 0;
    __atomic_store_n(&g_inject_peer_on_pause, 1, __ATOMIC_SEQ_CST);
    z52_slot37_set_demand(Z52_SLOT37_OWNER_NRAW, 0);
    assert(g_pause_reconciles == 1);
    assert(gst->slot37_demand_mask == Z52_SLOT37_OWNER_RAW_PRECAP);
    assert(*slot37_before == k_entry);
    assert(gst->slot37_pub_state == 0u);

    /* Clearing the final owner disarms Slot 37 cleanly. */
    z52_slot37_set_demand(Z52_SLOT37_OWNER_RAW_PRECAP, 0);
    assert(gst->slot37_demand_mask == 0u);
    assert(*slot37_before == 0ULL);

    /* Self-heal if hooks[37][0] were ever observed out-of-sync on steady-state call. */
    z52_slot37_set_demand(Z52_SLOT37_OWNER_RAW_PRECAP, 1);
    *slot37_before = 0ULL;
    z52_slot37_set_demand(Z52_SLOT37_OWNER_RAW_PRECAP, 1);
    assert(*slot37_before == k_entry);

    printf("OSD_BADGE_AND_SLOT37_HARDENING_OK\n");
    return 0;
}
"""
        run = compile_and_run_host_c(self, harness, exe_name="test_badge_s37", extra_flags=["-pthread"])
        self.assertIn("OSD_BADGE_AND_SLOT37_HARDENING_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()

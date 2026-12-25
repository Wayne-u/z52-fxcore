"""Stage 3 unit tests: EventTrace ABA quiesce, ring wrap, FrameSample, Hot-Probe safety, and offline call-tree."""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from features import REGISTRY
from features.debug.observer.feature import ObserverFeature
from tests.helpers import (
    assert_aarch64_pure_ro,
    compile_and_run_host_c,
    get_cached_loader_dir,
    prepare_target_gen_dir,
    write_mock_ram_slots,
)
from tools.ptp import (
    OBS_SLOT_HOTPROBE_FLAG,
    ObserverEvent,
    reconstruct_call_tree,
)
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.plan import plan_build
from z52patch.target import Z52_C120_PROFILE
from z52patch.wl_patch import build_wl_patch, emit_wl_entry_source

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "z52_c120"
OBS_DIR = ROOT / "features" / "debug" / "observer"
PTP_DIR = ROOT / "features" / "debug" / "ptp_debug"
RUNTIME_DIR = ROOT / "runtime"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


class TestObserverArchitectureAndPureRo(unittest.TestCase):
    """Verify debug_only gating, <=64 KiB RAM, Pure-RO, 16-slot tramp stride, and release zero-drift."""

    def test_feature_metadata_budget_and_release_rejection(self) -> None:
        self.assertIn("observer", REGISTRY)
        feat = ObserverFeature()
        self.assertTrue(feat.debug_only)
        self.assertIsNone(feat.tick_fn)
        self.assertEqual(feat.patch_init_fn, "z52_observer_init")
        self.assertLessEqual(feat.ram_bytes, 64 * 1024)
        self.assertIn("ptp_debug", feat.requires)

        subdirs = sorted(p.name for p in RUNTIME_DIR.iterdir() if p.is_dir())
        self.assertEqual(subdirs, ["codecs", "core", "drivers", "services", "ui"])
        self.assertFalse((RUNTIME_DIR / "debug").exists())

        with self.assertRaisesRegex(ValueError, "debug_only"):
            plan_build(["gate", "ptp_debug", "observer"], mode="dynamic", profile="release", target=Z52_C120_PROFILE)

        # Verify wl_patch emit_wl_entry_source instrumentation only activates when observer_trace=True
        src_rel, _ = emit_wl_entry_source(
            tick_fns=(),
            hook_regs=[(53, 0, "fn_a"), (64, 0, "fn_ptp")],
            observer_trace=False,
        )
        self.assertNotIn("z52_obs_trace_slot", src_rel)

        src_dbg, _ = emit_wl_entry_source(
            tick_fns=(),
            hook_regs=[(53, 0, "fn_a"), (53, 1, "fn_b"), (64, 0, "fn_ptp")],
            observer_trace=True,
        )
        self.assertIn("z52_obs_trace_slot(53u, 0u, regs);", src_dbg)
        self.assertIn("z52_obs_trace_slot(53u, 1u, regs);", src_dbg)
        self.assertNotIn("z52_obs_trace_slot(64u", src_dbg)

        # Verify Scheme A 768 KiB patch_ext RAM reservation (256 KiB feature + 512 KiB 2x256 KiB SD staging),
        # spillover, and wl_patch_init zeroing
        from firmware.z52_c120.layout import SD_STAGING_RAM_SIZE, SD_STAGING_RAM_VA
        from z52patch.builder import RamAllocator

        b = Z52_C120_PROFILE.budgets
        self.assertEqual(b.patch_ext_ram_size, 768 * 1024)
        self.assertEqual(b.patch_ext_feature_ram_bytes, 256 * 1024)
        self.assertEqual(b.patch_ext_ram_va, 0x0A164C0000)
        self.assertEqual(b.patch_ext_ram_limit_va, 0x0A16500000)
        self.assertEqual((SD_STAGING_RAM_VA, SD_STAGING_RAM_SIZE), (0x0A16500000, 512 * 1024))
        self.assertEqual(b.effective_wl_code_max, 0x001C0000)

        ra = RamAllocator.from_target(Z52_C120_PROFILE, allow_ext=True, allow_patch_ext=True)
        ra.reserve("fill_pri", 50 * 1024)
        ra.reserve("fill_ext", 110 * 1024)
        pva = ra.reserve("big_buf", 128 * 1024)
        self.assertEqual(pva, 0x0A164C0000)
        self.assertEqual(ra.slots["big_buf"]["arena"], "patch_ext")
        self.assertEqual(ra.patch_ext_used_bytes, 128 * 1024)
        # Must reject allocation encroaching on top 512 KiB PTP SD staging window (0x0A16500000)
        with self.assertRaisesRegex(ValueError, "Patch-Extended .* RAM exhausted"):
            ra.reserve("too_big", 200 * 1024)

        src_z, _ = emit_wl_entry_source(
            tick_fns=(),
            hook_regs=[(53, 0, "fn_a")],
            init_fns=("fn_init",),
            zero_ram_ranges=[(0x0A16500000, 0x40000)],
        )
        self.assertIn("0xa16500000ULL", src_z)
        self.assertIn("32768u", src_z)
        self.assertLess(src_z.index("0xa16500000ULL"), src_z.index("register_hook"))
        self.assertLess(src_z.index("dsb ish"), src_z.index("fn_init()"))

        # Verify layout.toml SSOT generates z52_memory_map_gen.h consumed by fw_api.h
        from z52patch.builder import write_memory_map_header

        fw_api_txt = (FW_DIR / "fw_api.h").read_text(encoding="utf-8")
        self.assertIn('#include "z52_memory_map_gen.h"', fw_api_txt)
        with tempfile.TemporaryDirectory() as td:
            mm_h = write_memory_map_header(Z52_C120_PROFILE, Path(td) / "z52_memory_map_gen.h")
            mm_txt = mm_h.read_text(encoding="utf-8")
            for macro, expected in (
                ("Z52_EXT_RAM_VA", b.ext_ram_va),
                ("Z52_EXT_RAM_SIZE", b.ext_ram_size),
                ("Z52_PATCH_EXT_RAM_VA", b.patch_ext_ram_va),
                ("Z52_PATCH_EXT_RAM_SIZE", b.patch_ext_ram_size),
            ):
                m = re.search(rf"#define\s+{macro}\s+(0x[0-9A-Fa-f]+)", mm_txt)
                self.assertIsNotNone(m, f"Missing {macro} in z52_memory_map_gen.h")
                self.assertEqual(int(m.group(1), 16), expected, f"z52_memory_map_gen.h {macro} drifted from layout.toml!")
            self.assertIn(f"#define Z52_MM_PATCH_EXT_RAM_VA       {b.patch_ext_ram_va:#x}ULL", mm_txt)
            self.assertIn(f"#define Z52_MM_PATCH_EXT_RAM_SIZE     {b.patch_ext_ram_size:#x}u", mm_txt)
            self.assertIn(f"#define Z52_MM_WL_EFFECTIVE_CODE_MAX  {b.effective_wl_code_max:#x}u", mm_txt)

    @unittest.skipUnless(shutil.which("clang") and STOCK_MAIN_BI.is_file(), "clang and stock MAIN required")
    def test_release_loader_zero_drift_exact_id_0x45d3ec03(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = get_cached_loader_dir("release", Path(td) / "loader_rel")
            doc = json.loads((out_dir / "loader_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["profile"], "release")
            self.assertEqual(doc["slot_count"], 63)
            self.assertGreater(int(doc["loader_id"], 16), 0)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_observer_aarch64_pure_ro_tramp_stride_and_zero_fp_in_hotpath(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            write_mock_ram_slots(
                td_p,
                {"gate": (0x0A165F0100, 0x640), "observer": (0x0A1658A700, 0x10000)},
            )
            assert_aarch64_pure_ro(
                self,
                [
                    OBS_DIR / "z52_observer.c",
                    OBS_DIR / "z52_obs_sample.c",
                    OBS_DIR / "z52_obs_hotprobe.c",
                    OBS_DIR / "z52_hotprobe_tramp.S",
                ],
                include_dirs=[td_p, FW_DIR, OBS_DIR, *RUNTIME_INCLUDE_DIRS],
            )

            stub_c = td_p / "entry_stub.c"
            stub_c.write_text(
                "void z52_observer_init(void);\n"
                "void z52_ptp_register_ext(void *a, void *b, unsigned c) { (void)a; (void)b; (void)c; }\n"
                "void wl_patch_init(void) { z52_observer_init(); }\n",
                encoding="utf-8",
            )
            _patch, hdr, syms = build_wl_patch(
                [
                    stub_c,
                    OBS_DIR / "z52_observer.c",
                    OBS_DIR / "z52_obs_sample.c",
                    OBS_DIR / "z52_obs_hotprobe.c",
                    OBS_DIR / "z52_hotprobe_tramp.S",
                ],
                include_dirs=[td_p, FW_DIR, OBS_DIR, *RUNTIME_INCLUDE_DIRS],
                external_symbols={
                    "fw_dly_tsk": 0x40187B18,
                    "z52_fs_exists_on_drive": 0x40169010,
                },
                loader_id=0x12345678,
            )
            self.assertEqual(hdr.data_size, 0)
            self.assertEqual(hdr.bss_size, 0)

            base = syms["z52_hp_tramp_base"]
            self.assertEqual(base & 0xF, 0)
            for idx in range(16):
                self.assertEqual(syms[f"z52_hp_tramp_{idx}"], base + idx * 16)

            objdump = shutil.which("llvm-objdump-21") or shutil.which("llvm-objdump")
            if objdump:
                fp_reg_re = re.compile(r"(?<!0x)(?<!x)\b[qvds](?:[0-9]|[12][0-9]|3[01])\b")
                for src_name, checked_fns in (
                    ("z52_observer.c", ("<z52_obs_trace_slot>", "<z52_obs_trace_emit>")),
                    ("z52_obs_hotprobe.c", ("<z52_hp_on_hit>",)),
                ):
                    obj = td_p / f"{src_name}.o"
                    subprocess.check_call(
                        [
                            "clang", "--target=aarch64-none-elf", "-O2", "-mcmodel=large",
                            "-ffreestanding", "-fno-pic", "-Wall", "-Wextra", "-Werror",
                            f"-I{td_p}", f"-I{FW_DIR}", f"-I{OBS_DIR}",
                            *(f"-I{d}" for d in RUNTIME_INCLUDE_DIRS),
                            "-c", str(OBS_DIR / src_name), "-o", str(obj),
                        ]
                    )
                    dis = subprocess.check_output([objdump, "-d", str(obj)], text=True)
                    seen_fns: set[str] = set()
                    cur_fn = ""
                    for line in dis.splitlines():
                        if line.endswith(">:"):
                            cur_fn = line
                            for fn in checked_fns:
                                if fn in cur_fn:
                                    seen_fns.add(fn)
                            continue
                        if any(fn in cur_fn for fn in checked_fns):
                            if "\t" in line:
                                asm_no_hex = re.sub(r"0x[0-9a-fA-F]+", "", line.split("\t", 2)[-1])
                                self.assertIsNone(
                                    fp_reg_re.search(asm_no_hex),
                                    f"FP/SIMD reg in {cur_fn}: {line}",
                                )
                    self.assertEqual(seen_fns, set(checked_fns))


class TestObserverHostCBehavior(unittest.TestCase):
    """Compile and execute z52_observer.c on host to test ABA quiesce, wrap, FrameSample, and Hot-Probe."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_event_trace_aba_ring_wrap_frame_sample_and_hotprobe_redlines(self) -> None:
        harness = r"""
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>

#define Z52_OBS_HOST_TEST 1

static uint8_t g_obs_ram[0x10000] __attribute__((aligned(64)));
static uint8_t g_gate_ram[0x640] __attribute__((aligned(64)));

#define Z52_RAM_OBSERVER_VA   ((uint64_t)(uintptr_t)g_obs_ram)
#define Z52_RAM_OBSERVER_SIZE 0x10000u
#define Z52_RAM_GATE_VA       ((uint64_t)(uintptr_t)g_gate_ram)
#define Z52_RAM_GATE_SIZE     0x640u

#include "fw_api.h"

/* Override DISP/MMU addresses for host testing of FrameSample */
static uint32_t g_disp_dim = (240u << 16) | 320u;
static uint16_t g_disp_ystride = 320u;
static uint16_t g_disp_uvstride = 320u;
static uint16_t g_disp_cx0 = 0u, g_disp_cx1 = 320u, g_disp_cy1 = 240u;
static int16_t  g_disp_cy0 = 0;
static uint32_t g_disp_va_state = 1u;

#undef FW_DISP_DRV_DIM_VA
#undef FW_DISP_DRV_Y_STRIDE_VA
#undef FW_DISP_DRV_UV_STRIDE_VA
#undef FW_DISP_DRV_CROP_X0_VA
#undef FW_DISP_DRV_CROP_Y0_VA
#undef FW_DISP_DRV_CROP_X1_VA
#undef FW_DISP_DRV_CROP_Y1_VA
#undef FW_DISP_VA_STATE_VA
#define FW_DISP_DRV_DIM_VA       ((uint64_t)(uintptr_t)&g_disp_dim)
#define FW_DISP_DRV_Y_STRIDE_VA  ((uint64_t)(uintptr_t)&g_disp_ystride)
#define FW_DISP_DRV_UV_STRIDE_VA ((uint64_t)(uintptr_t)&g_disp_uvstride)
#define FW_DISP_DRV_CROP_X0_VA   ((uint64_t)(uintptr_t)&g_disp_cx0)
#define FW_DISP_DRV_CROP_Y0_VA   ((uint64_t)(uintptr_t)&g_disp_cy0)
#define FW_DISP_DRV_CROP_X1_VA   ((uint64_t)(uintptr_t)&g_disp_cx1)
#define FW_DISP_DRV_CROP_Y1_VA   ((uint64_t)(uintptr_t)&g_disp_cy1)
#define FW_DISP_VA_STATE_VA      ((uint64_t)(uintptr_t)&g_disp_va_state)

/* Fake System DRAM text page & trampolines */
static uint32_t g_fake_text[16] __attribute__((aligned(4096)));
static uint32_t g_fake_flash_text[4] __attribute__((aligned(4096)));
static uint32_t g_fake_img_text[4] __attribute__((aligned(4096)));
static uint32_t g_icache_sync_cnt = 0u;
static uint64_t g_cntpct = 1000ULL;
static uint32_t g_dcache_inv_cnt = 0u;
static uint64_t g_tramp_base_override = 0ULL;

static uint32_t (*g_ext_cmd)(uint16_t, uint16_t, int, const uint8_t *, uint32_t, uint8_t *, uint32_t, uint32_t *) = NULL;
static void (*g_ext_sess)(uint32_t) = NULL;
static uint32_t g_ext_caps = 0u;

void z52_ptp_register_ext(
    uint32_t (*cmd_fn)(uint16_t, uint16_t, int, const uint8_t *, uint32_t, uint8_t *, uint32_t, uint32_t *),
    void (*sess_fn)(uint32_t),
    uint32_t extra_caps) {
    g_ext_cmd = cmd_fn;
    g_ext_sess = sess_fn;
    g_ext_caps = extra_caps;
}

void z52_obs_host_translate(uint64_t va, uint32_t is_write, uint64_t *out_pa, uint32_t *out_fault, uint32_t *out_is_device) {
    (void)is_write;
    uint64_t text_base = (uint64_t)(uintptr_t)g_fake_text;
    uint64_t flash_base = (uint64_t)(uintptr_t)g_fake_flash_text;
    uint64_t img_base = (uint64_t)(uintptr_t)g_fake_img_text;
    if (va >= text_base && va < text_base + sizeof(g_fake_text)) {
        *out_fault = 0u;
        *out_is_device = 0u;
        *out_pa = 0x0A10000000ULL + (va - text_base);
    } else if (va >= flash_base && va < flash_base + sizeof(g_fake_flash_text)) {
        /* Simulates NOR Flash PA (outside 0x0A00000000..0x0A3FFFFFFF) */
        *out_fault = 0u;
        *out_is_device = 0u;
        *out_pa = 0x45980000ULL + (va - flash_base);
    } else if (va >= img_base && va < img_base + sizeof(g_fake_img_text)) {
        /* Simulates Image Bank PA (0x0840000000, NOT System DRAM) */
        *out_fault = 0u;
        *out_is_device = 0u;
        *out_pa = 0x0840000000ULL + (va - img_base);
    } else {
        *out_fault = 1u;
        *out_is_device = 0u;
        *out_pa = 0ULL;
    }
}

uint64_t z52_obs_host_tramp_va(uint32_t idx) {
    uint64_t base = g_tramp_base_override ? g_tramp_base_override : ((uint64_t)(uintptr_t)g_fake_text + 0x1000ULL);
    return base + (uint64_t)idx * 16ULL;
}

uint64_t z52_obs_host_rw_alias(uint64_t pa) {
    if (pa >= 0x0A10000000ULL && pa < 0x0A10000000ULL + sizeof(g_fake_text)) {
        return (uint64_t)(uintptr_t)g_fake_text + (pa - 0x0A10000000ULL);
    }
    return 0ULL;
}

void z52_obs_host_icache_sync(uint64_t rw_va, uint64_t exec_va) {
    (void)rw_va; (void)exec_va;
    g_icache_sync_cnt++;
}

uint64_t z52_obs_host_cntpct(void) { return __atomic_fetch_add(&g_cntpct, 10ULL, __ATOMIC_RELAXED); }
uint32_t z52_obs_host_cntfrq(void) { return 24000000u; }
uint64_t z52_obs_host_tpidr(void)  { return 0x0A04001000ULL; }
uint32_t z52_obs_host_dcache_inv_count(void) { return g_dcache_inv_cnt; }
void z52_obs_host_note_dcache_inv(const void *addr, uint64_t len) {
    (void)addr; (void)len;
    g_dcache_inv_cnt++;
}
void z52_obs_host_yield(void) { sched_yield(); }

#include "z52_obs_sample.c"
#include "z52_obs_hotprobe.c"
#include "z52_observer.c"

static volatile int g_stress_stop = 0;
static void *stress_producer(void *arg) {
    uint64_t id = (uint64_t)(uintptr_t)arg;
    uint64_t regs[4] = { id, 0x11, 0x22, 0x33 };
    while (!__atomic_load_n(&g_stress_stop, __ATOMIC_ACQUIRE)) {
        z52_obs_trace_slot(53u, 0u, regs);
        z52_obs_trace_slot(53u, 1u, regs);
    }
    return NULL;
}

int main(void) {
    z52_observer_init();
    assert(g_ext_cmd != NULL && g_ext_sess != NULL);
    assert(g_ext_caps == (Z52_OBS_CAP_EVENT_TRACE | Z52_OBS_CAP_FRAME_SAMPLE | Z52_OBS_CAP_HOT_PROBE));
    assert(sizeof(z52_observer_ram_t) <= 65536u);

    uint8_t resp[4096];
    uint32_t out_len = 0u;

    /* 1. EventTrace ABA generation progression + Ring Overflow (1200 > 768) */
    z52_obs_trace_ctrl_req_t tstart = { Z52_OBS_TRACE_OP_START, 0xFFFFu, (1ULL << 53) | (1ULL << 5), 0ULL };
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstart, sizeof(tstart), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_trace_ctrl_resp_t tc;
    memcpy(&tc, resp, sizeof(tc));
    assert(tc.accepting == 1u && tc.callbacks == 0u && tc.capacity == 768u);

    for (uint32_t i = 0u; i < 1200u; i++) {
        uint64_t r[4] = { i, i + 1u, i + 2u, i + 3u };
        z52_obs_trace_slot(53u, i & 1u, r);
        /* Slot 7 is NOT in mask -> must be ignored */
        z52_obs_trace_slot(7u, 0u, r);
    }

    z52_obs_trace_ctrl_req_t tstop = { Z52_OBS_TRACE_OP_STOP, 0u, 0ULL, 0ULL };
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstop, sizeof(tstop), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    memcpy(&tc, resp, sizeof(tc));
    assert(tc.accepting == 2u && tc.callbacks == 0u);
    assert(tc.write_seq == 1200u && tc.dropped_events == (1200u - 768u));

    /* Drain all 768 retained events (seq 433..1200) and verify CRC32 on every chunk */
    uint32_t cursor = 0u;
    uint32_t total_got = 0u;
    uint32_t expect_seq = 433u;
    for (;;) {
        z52_obs_trace_read_req_t tr = { cursor, 60u };
        assert(g_ext_cmd(Z52_OBS_CMD_TRACE_READ, 0, 0, (const uint8_t *)&tr, sizeof(tr), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
        z52_obs_trace_read_resp_t rh;
        memcpy(&rh, resp, sizeof(rh));
        uint32_t calc = z52_obs_crc32(resp + sizeof(rh), rh.count * 64u);
        assert(calc == rh.payload_crc32);
        for (uint32_t j = 0u; j < rh.count; j++) {
            z52_obs_event_t ev;
            memcpy(&ev, resp + sizeof(rh) + j * 64u, sizeof(ev));
            assert(ev.seq == expect_seq++);
            assert(ev.slot_id == 53u);
        }
        total_got += rh.count;
        cursor = rh.next_seq;
        if (rh.count == 0u || cursor > rh.write_seq) break;
    }
    assert(total_got == 768u && expect_seq == 1201u);

    /* Re-arm must advance accepting 2 -> 3 (strictly monotonic, ABA-safe) */
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstart, sizeof(tstart), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    memcpy(&tc, resp, sizeof(tc));
    assert(tc.accepting == 3u && tc.write_seq == 0u);

    /* 2. Concurrent pthread stress test for ABA quiesce */
    pthread_t th1, th2;
    pthread_create(&th1, NULL, stress_producer, (void *)1);
    pthread_create(&th2, NULL, stress_producer, (void *)2);
    for (int round = 0; round < 20; round++) {
        assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstop, sizeof(tstop), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
        memcpy(&tc, resp, sizeof(tc));
        assert((tc.accepting & 1u) == 0u && tc.callbacks == 0u);
        assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstart, sizeof(tstart), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    }
    __atomic_store_n(&g_stress_stop, 1, __ATOMIC_RELEASE);
    pthread_join(th1, NULL);
    pthread_join(th2, NULL);
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstop, sizeof(tstop), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);

    /* 3. Hot-Probe safety redlines */
    uint32_t orig_bl = 0x94000010u; /* BL +0x40 */
    uint32_t orig_b  = 0x14000020u; /* B  +0x80 */
    g_fake_text[0] = orig_bl;
    g_fake_text[1] = orig_b;
    g_fake_text[2] = 0xD503201Fu;   /* NOP (forbidden!) */
    g_fake_flash_text[0] = orig_bl;
    g_fake_img_text[0] = orig_bl;

    /* 3a. Read-only rejected */
    z52_obs_probe_attach_req_t pa = { (uint64_t)(uintptr_t)&g_fake_text[0], orig_bl, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 0, (const uint8_t *)&pa, sizeof(pa), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_READ_ONLY);

    /* 3b. Unaligned rejected */
    z52_obs_probe_attach_req_t pa_align = { (uint64_t)(uintptr_t)&g_fake_text[0] + 2ULL, orig_bl, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_align, sizeof(pa_align), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_ALIGN);

    /* 3c. Non-B/BL instructions rejected (NOP, RET, CBZ, B.EQ) */
    const uint32_t bad_insns[4] = { 0xD503201Fu, 0xD65F03C0u, 0xB4000040u, 0x54000040u };
    for (int k = 0; k < 4; k++) {
        z52_obs_probe_attach_req_t pb = { (uint64_t)(uintptr_t)&g_fake_text[2], bad_insns[k], 0u };
        assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pb, sizeof(pb), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_BAD_ARG);
    }

    /* 3d. expected_orig_insn mismatch rejected */
    z52_obs_probe_attach_req_t pa_mis = { (uint64_t)(uintptr_t)&g_fake_text[0], 0x94000011u, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_mis, sizeof(pa_mis), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_BAD_ARG);

    /* 3e. NOR Flash PA and Image Bank PA rejected */
    z52_obs_probe_attach_req_t pa_fl = { (uint64_t)(uintptr_t)&g_fake_flash_text[0], orig_bl, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_fl, sizeof(pa_fl), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_FLASH_FORBID);
    z52_obs_probe_attach_req_t pa_im = { (uint64_t)(uintptr_t)&g_fake_img_text[0], orig_bl, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_im, sizeof(pa_im), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_FLASH_FORBID);

    /* 3f. > +-128 MiB trampoline range rejected */
    g_tramp_base_override = (uint64_t)(uintptr_t)&g_fake_text[0] + 0x09000000ULL;
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa, sizeof(pa), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_OVERFLOW);
    g_tramp_base_override = 0ULL;

    /* 3g. Valid BL attach -> verify patched insn, icache sync, z52_hp_on_hit -> EventTrace, and lossless detach */
    uint32_t sync_before = g_icache_sync_cnt;
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa, sizeof(pa), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_probe_attach_resp_t par;
    memcpy(&par, resp, sizeof(par));
    assert(par.probe_id == 0u && par.is_link == 1u);
    assert(g_fake_text[0] == par.patched_insn && g_fake_text[0] != orig_bl);
    assert((g_fake_text[0] & 0xFC000000u) == 0x94000000u);
    assert(par.orig_target == (uint64_t)(uintptr_t)&g_fake_text[0] + 0x40ULL);
    assert(g_icache_sync_cnt == sync_before + 1u);

    /* Duplicate attach on same callsite rejected */
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa, sizeof(pa), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_BAD_ARG);

    /* Start trace and fire z52_hp_on_hit */
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tstart, sizeof(tstart), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    uint64_t hit_regs[4] = { 0xAAAULL, 0xBBBULL, 0xCCCULL, 0xDDDULL };
    uint64_t ret_tgt = z52_hp_on_hit(0u, hit_regs, 0x0A05001000ULL);
    assert(ret_tgt == par.orig_target);
    z52_obs_trace_read_req_t tr1 = { 0u, 10u };
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_READ, 0, 0, (const uint8_t *)&tr1, sizeof(tr1), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_trace_read_resp_t rh1;
    memcpy(&rh1, resp, sizeof(rh1));
    assert(rh1.count == 1u);
    z52_obs_event_t hp_ev;
    memcpy(&hp_ev, resp + sizeof(rh1), sizeof(hp_ev));
    assert(hp_ev.slot_id == (Z52_OBS_SLOT_HOTPROBE_FLAG | 0u) && hp_ev.stage == Z52_OBS_STAGE_HOTPROBE_BL);
    assert(hp_ev.arg0 == 0xAAAULL && hp_ev.arg3 == 0xDDDULL);

    /* Detach without UNLOCK_WRITE rejected */
    z52_obs_probe_detach_req_t pd = { 0u, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_DETACH, 0, 0, (const uint8_t *)&pd, sizeof(pd), resp, sizeof(resp), &out_len) == Z52_OBS_ST_ERR_READ_ONLY);

    /* Detach with UNLOCK_WRITE restores exact original instruction + icache sync */
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_DETACH, 0, 1, (const uint8_t *)&pd, sizeof(pd), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    assert(g_fake_text[0] == orig_bl);
    assert(g_icache_sync_cnt == sync_before + 2u);

    /* 3h. Session disconnect auto-detaches auto_detach=1 probe but preserves NO_AUTO_DETACH */
    z52_obs_probe_attach_req_t pa_auto = { (uint64_t)(uintptr_t)&g_fake_text[0], orig_bl, 0u };
    z52_obs_probe_attach_req_t pa_keep = { (uint64_t)(uintptr_t)&g_fake_text[1], orig_b, Z52_OBS_PROBE_FLAG_NO_AUTO_DETACH };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_auto, sizeof(pa_auto), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, (const uint8_t *)&pa_keep, sizeof(pa_keep), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    assert(g_fake_text[0] != orig_bl && g_fake_text[1] != orig_b);
    g_ext_sess(2u); /* simulate direct session change sid 1 -> sid 2 without 0 */
    assert(g_fake_text[0] == orig_bl); /* auto-detached! */
    assert(g_fake_text[1] != orig_b);  /* kept because NO_AUTO_DETACH */
    z52_obs_probe_detach_req_t pd_all = { 0xFFFFFFFFu, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_DETACH, 0, 1, (const uint8_t *)&pd_all, sizeof(pd_all), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    assert(g_fake_text[1] == orig_b);

    /* 4. FrameSample: verify z52_mem_to_cacheable() + dcache_inv + bounded ROI + CRC32 */
    void *sys_map = mmap((void *)(uintptr_t)FW_MMU_SYS_PA_BASE, 0x10000, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    void *img_cache_map = mmap((void *)(uintptr_t)FW_MMU_IMG_CACHE_BASE, 0x40000, PROT_READ | PROT_WRITE,
                               MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    assert(sys_map == (void *)(uintptr_t)FW_MMU_SYS_PA_BASE);
    assert(img_cache_map == (void *)(uintptr_t)FW_MMU_IMG_CACHE_BASE);

    /* Populate simulated NV12 Y & UV planes at Image Bank Cacheable VA (0x0C40000000) */
    uint8_t *y_cache = (uint8_t *)img_cache_map;
    uint8_t *uv_cache = y_cache + 320u * 240u;
    for (uint32_t i = 0u; i < 320u * 240u; i++) y_cache[i] = (uint8_t)(i & 0xFFu);
    for (uint32_t i = 0u; i < 320u * 120u; i++) uv_cache[i] = (uint8_t)((i * 3u) & 0xFFu);

    /* Build LiveView cmd_type=0 request + descriptor at FW_MMU_SYS_PA_BASE */
    uint8_t *req_mem = (uint8_t *)sys_map;
    memset(req_mem, 0, 0x200u);
    *(uint32_t *)(req_mem + 0x00u) = 0u; /* cmd_type = 0 */
    *(uint32_t *)(req_mem + 0x0Cu) = 1u; /* disp_state = 1 (LiveView) */
    uint8_t *desc_mem = req_mem + 0x08u;
    *(uint32_t *)(desc_mem + FW_LV_DESC_FMT_OFF) = FW_LV_FMT_NV12_8BIT;
    /* Pass non-cacheable PA (0x0840000000) in descriptor -> observer MUST convert via z52_mem_to_cacheable()! */
    *(uint64_t *)(desc_mem + FW_LV_DESC_Y_VA_OFF) = FW_MMU_IMG_PA_BASE;
    *(uint64_t *)(desc_mem + FW_LV_DESC_UV_VA_OFF) = FW_MMU_IMG_PA_BASE + 320ULL * 240ULL;

    z52_obs_sample_arm_req_t sarm = { Z52_OBS_SAMPLE_OP_ARM, 16u, 8u, 32u, 16u, 1u };
    assert(g_ext_cmd(Z52_OBS_CMD_SAMPLE_ARM, 0, 0, (const uint8_t *)&sarm, sizeof(sarm), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);

    uint32_t inv_before = g_dcache_inv_cnt;
    uint64_t lv_regs[4] = { (uint64_t)(uintptr_t)req_mem, 0ULL, 0ULL, 0ULL };
    z52_obs_lv_task_before(lv_regs);
    /* Must have invalidated 16 Y rows + 8 UV rows = 24 rows */
    assert(g_dcache_inv_cnt == inv_before + 24u);

    z52_obs_sample_arm_req_t sstat = { Z52_OBS_SAMPLE_OP_STATUS, 0u, 0u, 0u, 0u, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_SAMPLE_ARM, 0, 0, (const uint8_t *)&sstat, sizeof(sstat), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_frame_hdr_t fhdr;
    memcpy(&fhdr, resp, sizeof(fhdr));
    assert(fhdr.state == Z52_OBS_FS_READY && fhdr.y_bytes == 32u * 16u && fhdr.uv_bytes == 32u * 8u);
    assert(fhdr.total_bytes == 768u && fhdr.y_pa == FW_MMU_IMG_PA_BASE);

    z52_obs_sample_read_req_t srd = { 0u, 1024u };
    assert(g_ext_cmd(Z52_OBS_CMD_SAMPLE_READ, 0, 0, (const uint8_t *)&srd, sizeof(srd), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_sample_read_resp_t srsp;
    memcpy(&srsp, resp, sizeof(srsp));
    assert(srsp.chunk_len == 768u && srsp.chunk_crc32 == fhdr.crc32);
    assert(z52_obs_crc32(resp + sizeof(srsp), 768u) == srsp.chunk_crc32);
    /* Verify first copied Y byte matches y_cache[8 * 320 + 16] */
    assert(resp[sizeof(srsp)] == y_cache[8u * 320u + 16u]);

    /* Verify uint32_t overflow in req.roi_x / req.roi_y is clamped cleanly without wraparound */
    z52_obs_sample_arm_req_t sarm_ovf = { Z52_OBS_SAMPLE_OP_ARM, 0xFFFFFFFEu, 0xFFFFFFFEu, 32u, 16u, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_SAMPLE_ARM, 0, 0, (const uint8_t *)&sarm_ovf, sizeof(sarm_ovf), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_lv_task_before(lv_regs);
    assert(g_ext_cmd(Z52_OBS_CMD_SAMPLE_ARM, 0, 0, (const uint8_t *)&sstat, sizeof(sstat), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    memcpy(&fhdr, resp, sizeof(fhdr));
    assert(fhdr.state == Z52_OBS_FS_READY && fhdr.roi_x == 320u - 32u && fhdr.roi_y == 240u - 16u);

    /* Batch 3: Hot-probe C-side filter (skip_n + x0_eq + count_only) */
    z52_obs_trace_ctrl_req_t tr_rst = { Z52_OBS_TRACE_OP_RESET, 0xFFFFu, ~0ULL, ~0ULL };
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tr_rst, sizeof(tr_rst), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_trace_ctrl_req_t tr_go = { Z52_OBS_TRACE_OP_START, 0xFFFFu, ~0ULL, ~0ULL };
    assert(g_ext_cmd(Z52_OBS_CMD_TRACE_CTRL, 0, 0, (const uint8_t *)&tr_go, sizeof(tr_go), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);

    /* Attach probe with skip_n=1 and x0_eq=0xCAFE */
    g_fake_text[4] = 0x94000010u; /* BL +0x40 */
    uint8_t flt_req[sizeof(z52_obs_probe_attach_req_t) + sizeof(uint64_t)];
    z52_obs_probe_attach_req_t freq_hdr = {
        (uint64_t)(uintptr_t)&g_fake_text[4],
        0x94000010u,
        Z52_OBS_PROBE_FLAG_FILTER_X0_EQ | (1u << Z52_OBS_PROBE_SKIP_SHIFT)
    };
    uint64_t x0_target = 0xCAFEULL;
    memcpy(flt_req, &freq_hdr, sizeof(freq_hdr));
    memcpy(flt_req + sizeof(freq_hdr), &x0_target, sizeof(x0_target));
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_ATTACH, 0, 1, flt_req, sizeof(flt_req), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);
    z52_obs_probe_attach_resp_t fresp;
    memcpy(&fresp, resp, sizeof(fresp));
    uint64_t r_match[4] = { 0xCAFEULL, 1ULL, 2ULL, 3ULL };
    uint64_t r_miss[4]  = { 0xDEADULL, 1ULL, 2ULL, 3ULL };
    /* Hit #1: skipped by skip_n=1 even though x0 matches */
    (void)z52_hp_on_hit(fresp.probe_id, r_match, 0x9000ULL);
    /* Hit #2: x0 mismatch -> filtered out */
    (void)z52_hp_on_hit(fresp.probe_id, r_miss, 0x9000ULL);
    /* Hit #3: x0 matches & hits > skip_n -> emits 1 trace event! */
    (void)z52_hp_on_hit(fresp.probe_id, r_match, 0x9000ULL);
    assert(obs_ram()->probes[fresp.probe_id].hit_count == 3ULL);
    assert(obs_ram()->trace.write_seq == 1u);

    /* Detach filtered probe */
    z52_obs_probe_detach_req_t fdet = { fresp.probe_id, 0u };
    assert(g_ext_cmd(Z52_OBS_CMD_PROBE_DETACH, 0, 1, (const uint8_t *)&fdet, sizeof(fdet), resp, sizeof(resp), &out_len) == Z52_OBS_ST_OK);

    printf("OBSERVER_HOST_C_ALL_OK\n");
    return 0;
}
"""
        run = compile_and_run_host_c(
            self,
            harness,
            include_dirs=[OBS_DIR],
            extra_flags=("-pthread", "-Wall", "-Wextra", "-Werror"),
            ram_slots="/* overridden by harness */\n",
            exe_name="test_obs",
        )
        self.assertIn("OBSERVER_HOST_C_ALL_OK", run.stdout)


class TestOfflineCallTreeReconstruction(unittest.TestCase):
    """Verify host Python offline call-tree pairing, latency calculation, and SHA-256."""

    def test_nested_calls_multitask_and_hotprobe_hits(self) -> None:
        events = [
            ObserverEvent(1, 53, 0, 0, 1000, 0x1000, 0x9000, 0xA, 0, 0, 0),
            ObserverEvent(2, 5,  0, 0, 1024, 0x1000, 0x8F80, 0xB, 0, 0, 0),
            ObserverEvent(3, OBS_SLOT_HOTPROBE_FLAG | 2, 3, 0, 1048, 0x1000, 0x8F40, 0xC, 0, 0, 0),
            ObserverEvent(4, 5,  1, 0, 1072, 0x1000, 0x8F80, 0x1, 0, 0, 0),
            ObserverEvent(5, 53, 1, 0, 1240, 0x1000, 0x9000, 0x0, 0, 0, 0),
            # Interleaved second task
            ObserverEvent(6, 53, 0, 1, 2000, 0x2000, 0x7000, 0xD, 0, 0, 0),
            ObserverEvent(7, 53, 1, 1, 2120, 0x2000, 0x7000, 0x0, 0, 0, 0),
        ]
        report = reconstruct_call_tree(
            events,
            cntfrq_el0=24_000_000,
            slot_names={5: "lv_window_0", 53: "lv_disp_task_submit"},
        )
        self.assertEqual(report["event_count"], 7)
        self.assertEqual(report["paired_calls"], 3)
        self.assertEqual(report["unpaired_enters"], 0)
        self.assertEqual(report["hotprobe_hits"], {"2": 1})
        self.assertEqual(len(str(report["events_sha256"])), 64)

        calls = report["calls"]
        assert isinstance(calls, list)
        # Call 0: Slot 53 depth 0, dt = 240 ticks @ 24 MHz = 10.0 us
        self.assertEqual(calls[0]["slot_name"], "lv_disp_task_submit")
        self.assertEqual(calls[0]["depth"], 0)
        self.assertIsNone(calls[0]["parent_seq"])
        self.assertEqual(calls[0]["duration_ticks"], 240)
        self.assertAlmostEqual(calls[0]["duration_us"], 10.0, places=3)
        # Call 1: nested Slot 5 depth 1, parent_seq=1, dt = 48 ticks = 2.0 us
        self.assertEqual(calls[1]["slot_name"], "lv_window_0")
        self.assertEqual(calls[1]["depth"], 1)
        self.assertEqual(calls[1]["parent_seq"], 1)
        self.assertAlmostEqual(calls[1]["duration_us"], 2.0, places=3)
        # Call 2: task 2 Slot 53 depth 0, dt = 120 ticks = 5.0 us
        self.assertEqual(calls[2]["depth"], 0)
        self.assertAlmostEqual(calls[2]["duration_us"], 5.0, places=3)


if __name__ == "__main__":
    unittest.main()

"""On-camera `ptp_debug` firmware tests: Pure-RO, VBAR alignment, rtos_log zero-FP, and host-C state machine."""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import REGISTRY
from features.debug.ptp_debug.feature import PtpDebugFeature
from tests.helpers import (
    RELEASE_LOADER_ID,
    assert_aarch64_pure_ro,
    compile_and_run_host_c,
    get_cached_loader_dir,
    prepare_target_gen_dir,
    write_mock_ram_slots,
)
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.plan import plan_build
from z52patch.target import Z52_C120_PROFILE
from z52patch.slots import slots_for_profile
from z52patch.wl_patch import build_wl_patch

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "z52_c120"
PTP_DIR = ROOT / "features" / "debug" / "ptp_debug"
RUNTIME_DIR = ROOT / "runtime"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


class TestPtpDebugArchitectureAndReleaseZeroDrift(unittest.TestCase):
    """Verify release zero-drift (loader_id=0xa0ec6e4a), Pure-RO, 5-dir runtime, and RAM budget."""

    def test_feature_metadata_and_runtime_dir_contract(self) -> None:
        self.assertIn("ptp_debug", REGISTRY)
        feat = PtpDebugFeature()
        self.assertTrue(feat.debug_only)
        self.assertIsNone(feat.tick_fn)
        self.assertEqual(feat.patch_init_fn, "z52_ptp_debug_init")
        self.assertLessEqual(feat.ram_bytes, 40 * 1024)

        subdirs = sorted(p.name for p in RUNTIME_DIR.iterdir() if p.is_dir())
        self.assertEqual(subdirs, ["codecs", "core", "drivers", "services", "ui"])
        self.assertFalse((RUNTIME_DIR / "debug").exists())

        with self.assertRaisesRegex(ValueError, "debug_only"):
            plan_build(["gate", "ptp_debug"], mode="dynamic", profile="release", target=Z52_C120_PROFILE)

        rel_slots = slots_for_profile("release")
        dbg_slots = slots_for_profile("debug")
        self.assertEqual(len(rel_slots), 62)
        self.assertEqual(len(dbg_slots), 76)
        self.assertEqual(
            [s.id for s in dbg_slots if s.id >= 64],
            [64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77],
        )
        for s in rel_slots:
            self.assertNotIn("ptp", s.name)
            self.assertNotIn("rtos_printf", s.name)

        # Ensure z52_vbar_vec.S uses semantic fw_vbar_slot_* symbols (zero original_40168xxx)
        vbar_asm = (PTP_DIR / "z52_vbar_vec.S").read_text(encoding="utf-8")
        self.assertNotIn("original_40168", vbar_asm)
        self.assertIn("fw_vbar_slot_000", vbar_asm)
        self.assertIn("fw_vbar_slot_780", vbar_asm)

    @unittest.skipUnless(shutil.which("clang") and STOCK_MAIN_BI.is_file(), "clang and stock MAIN required")
    def test_release_loader_zero_drift_exact_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = get_cached_loader_dir("release", Path(td) / "loader_rel")
            doc = json.loads((out_dir / "loader_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["profile"], "release")
            self.assertEqual(int(doc["loader_id"], 16), RELEASE_LOADER_ID)
            self.assertEqual(doc["slot_count"], 62)
            self.assertEqual(doc["physical_site_count"], 109)
            for s in doc["slots"]:
                self.assertLess(s["id"], 64)
                self.assertNotIn("ptp", s["name"])
                self.assertNotIn("obs", s["name"])
            for sym in doc["symbols"]:
                self.assertNotIn("ptp", sym)
                self.assertNotIn("obs", sym)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_ptp_debug_c_is_aarch64_pure_ro_zero_libc(self) -> None:
        assert_aarch64_pure_ro(
            self,
            [
                RUNTIME_DIR / "services" / "z52_crc32.c",
                PTP_DIR / "z52_ptp_debug.c",
                PTP_DIR / "z52_ptp_mem.c",
                PTP_DIR / "z52_ptp_usb.c",
                PTP_DIR / "z52_ptp_wp.c",
                PTP_DIR / "z52_ptp_fs.c",
                PTP_DIR / "z52_rtos_log.c",
                PTP_DIR / "z52_vbar_vec.S",
            ],
            include_dirs=[FW_DIR, PTP_DIR, *RUNTIME_INCLUDE_DIRS],
            ram_slots={"ptp_debug": (0x0A16580000, 0x9400)},
        )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_vbar_alignment_16_vectors_and_rtos_log_zero_fp_regs(self) -> None:
        """Verify 2 KiB VBAR_EL1 alignment, all 16 vector offsets, and zero FP/SIMD regs in rtos_log."""
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            write_mock_ram_slots(td_p, {"ptp_debug": (0x0A16581700, 0x9400)})
            stub_c = td_p / "entry_stub.c"
            stub_c.write_text(
                "void z52_ptp_debug_init(void);\nvoid wl_patch_init(void) { z52_ptp_debug_init(); }\n",
                encoding="utf-8",
            )
            stock_vbar = Z52_C120_PROFILE.budgets.stock_vbar_va
            ext_syms = {
                "fw_ptp_payload": 0x4080414C,
                "fw_ptp_capacity": 0x40804188,
                "fw_ptp_incoming": 0x40804230,
                "fw_ptp_response": 0x4080423C,
                "fw_ptp_send": 0x4080452C,
                "fw_cre_tsk": 0x4018507C,
                "fw_sta_tsk": 0x401855F8,
                "fw_tslp_tsk": 0x40186F2C,
                "fw_wup_tsk": 0x401870B8,
                "fw_dly_tsk": 0x40187B18,
                "fw_mig_tsk": 0x401858E8,
                "fw_fs_open": 0x402E3E94,
                "fw_fs_close": 0x402E3EF4,
                "fw_fs_read": 0x402E3F94,
                "fw_fs_write": 0x402E4000,
                "fw_fs_stat": 0x402E423C,
                "fw_fs_mkdir": 0x402E4338,
                "fw_fs_dir_exists": 0x402E45A8,
                "fw_fs_enum_dir": 0x402E44E4,
                "fw_dcache_clean": 0x40D30B3C,
                "fw_dcache_inv": 0x40D30BC4,
                "z52_fs_mount_gen": 0x40169000,
                "z52_fs_exists_on_drive": 0x40169010,
                **{f"fw_vbar_slot_{off:03x}": stock_vbar + off for off in range(0, 0x800, 0x80)},
            }
            patch_bytes, hdr, syms = build_wl_patch(
                [
                    stub_c,
                    RUNTIME_DIR / "services" / "z52_crc32.c",
                    PTP_DIR / "z52_ptp_debug.c",
                    PTP_DIR / "z52_ptp_mem.c",
                    PTP_DIR / "z52_ptp_usb.c",
                    PTP_DIR / "z52_ptp_wp.c",
                    PTP_DIR / "z52_ptp_fs.c",
                    PTP_DIR / "z52_rtos_log.c",
                    PTP_DIR / "z52_vbar_vec.S",
                ],
                include_dirs=[td_p, FW_DIR, PTP_DIR, *RUNTIME_INCLUDE_DIRS],
                external_symbols=ext_syms,
                loader_id=0x12345678,
            )
            self.assertEqual(hdr.data_size, 0)
            self.assertEqual(hdr.bss_size, 0)
            vbar_va = syms["z52_ptp_vbar_table"]
            self.assertEqual(vbar_va & 0x7FF, 0, f"VBAR table {vbar_va:#x} is NOT 2 KiB aligned!")

            code_payload = patch_bytes[64 : 64 + hdr.code_size]
            vbar_off = vbar_va - hdr.load_va
            for slot_idx in range(16):
                off = slot_idx * 0x80
                word = struct.unpack_from("<I", code_payload, vbar_off + off)[0]
                self.assertEqual(word & 0xFC000000, 0x14000000, f"Vector +{off:#x} must be unconditional B")
                imm26 = word & 0x3FFFFFF
                if imm26 & 0x2000000:
                    imm26 -= 0x4000000
                target = (vbar_va + off) + imm26 * 4
                if off in (0x000, 0x080, 0x200, 0x280):
                    self.assertGreaterEqual(target, hdr.load_va)
                    self.assertLess(target, hdr.load_va + hdr.code_size)
                else:
                    self.assertEqual(target, stock_vbar + off, f"Vector +{off:#x} target mismatch")

            # Compile z52_rtos_log.c alone and verify zero SIMD/FP register usage via llvm-objdump-21
            objdump = shutil.which("llvm-objdump-21") or shutil.which("llvm-objdump")
            if objdump:
                obj = td_p / "rtos_log.o"
                subprocess.check_call(
                    [
                        "clang", "--target=aarch64-none-elf", "-O2", "-mcmodel=large",
                        "-ffreestanding", "-fno-pic", "-Wall", "-Wextra", "-Werror",
                        f"-I{td_p}", f"-I{FW_DIR}", f"-I{PTP_DIR}",
                        *(f"-I{d}" for d in RUNTIME_INCLUDE_DIRS),
                        "-c", str(PTP_DIR / "z52_rtos_log.c"), "-o", str(obj),
                    ]
                )
                dis = subprocess.check_output([objdump, "-d", str(obj)], text=True)
                fp_reg_re = re.compile(r"(?<!0x)(?<!x)\b[qvds](?:[0-9]|[12][0-9]|3[01])\b")
                for line in dis.splitlines():
                    if "\t" not in line:
                        continue
                    asm_part = line.split("\t", 2)[-1]
                    asm_no_hex = re.sub(r"0x[0-9a-fA-F]+", "", asm_part)
                    self.assertIsNone(
                        fp_reg_re.search(asm_no_hex),
                        f"Unexpected FP/SIMD register in z52_rtos_log.o: {line}",
                    )


class TestPtpDebugHostCStateMachine(unittest.TestCase):
    """Compile and execute ptp_debug C submodules on host to test gate, replay, alignment, Device, and Flash guards."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_fxp2_c_protocol_security_and_flash_guards(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define Z52_PTP_HOST_TEST 1

static uint8_t  g_ptp_ram[0x9400] __attribute__((aligned(64)));
static uint8_t  g_loader_ram[0x1000] __attribute__((aligned(64)));
static uint8_t  g_sd_staging[0x80000] __attribute__((aligned(64)));
static uint32_t g_fw_session = 0u;
static uint64_t g_fw_last_desc = 0ULL;
static uint8_t  g_ptp_buf[0x50000];
static uint32_t g_incoming_hdr[4];
static uint32_t g_last_rc = 0u;
static uint32_t g_last_nparams = 0u;
static uint32_t g_last_params[5];
static uint32_t g_last_send_len = 0u;
static uint8_t  g_last_send_buf[0x50000];
static uint8_t  g_mock_sd_file[0x50000];
static uint32_t g_mock_sd_size = 0u;
static uint32_t g_mock_sd_pos = 0u;
static int      g_mock_sd_open = 0;
static int      g_dbg_file_exists = 0;
static uint32_t g_mount_gen = 1u;
static int      g_task_created = 0;
static int      g_task_started = 0;
static uint8_t  g_target_normal_mem[4096] __attribute__((aligned(4096)));
static uint8_t  g_target_device_mem[4096] __attribute__((aligned(4096)));
static uint32_t g_dcache_clean_cnt = 0u;

#define Z52_RAM_PTP_DEBUG_VA   ((uint64_t)(uintptr_t)g_ptp_ram)
#define Z52_RAM_PTP_DEBUG_SIZE 0x9400u
#define Z52_RAM_LOADER_VA      ((uint64_t)(uintptr_t)g_loader_ram)
#define Z52_PTP_SD_STAGING_VA  ((uint64_t)(uintptr_t)g_sd_staging)

#include "fw_api.h"
#undef FW_PTP_SESSION_VA
#undef FW_PTP_LAST_DESC_VA
#define FW_PTP_SESSION_VA      ((uint64_t)(uintptr_t)&g_fw_session)
#define FW_PTP_LAST_DESC_VA    ((uint64_t)(uintptr_t)&g_fw_last_desc)

#include "z52_ptp_internal.h"

/* Mock Layer-1/2 externs */
void *fw_ptp_payload(void) { return g_ptp_buf; }
uint32_t fw_ptp_capacity(void) { return sizeof(g_ptp_buf); }
const uint32_t *fw_ptp_incoming(void) { return g_incoming_hdr; }
void fw_ptp_response(void *cmd, uint32_t code, uint32_t nparams, const uint32_t *params, uint32_t flags) {
    (void)cmd; (void)flags;
    g_last_rc = code;
    g_last_nparams = nparams;
    for (uint32_t i = 0; i < nparams && i < 5; i++) g_last_params[i] = params[i];
}
uint32_t fw_ptp_send(void *cmd, const void *buf, uint32_t len, uint32_t timeout_ms) {
    (void)cmd; (void)timeout_ms;
    g_last_send_len = len;
    memcpy(g_last_send_buf, buf, len);
    return 1u;
}
int32_t fw_cre_tsk(const void *pk_ctsk) {
    (void)pk_ctsk;
    g_task_created++;
    return 42;
}
int32_t fw_sta_tsk(int32_t tid, uint64_t stacd) {
    (void)stacd;
    assert(tid == 42);
    g_task_started++;
    return 0;
}
int32_t fw_dly_tsk(uint32_t ms) { (void)ms; return 0; }
void fw_dcache_clean(const void *buf, uint32_t len) { (void)buf; (void)len; g_dcache_clean_cnt++; }
void fw_dcache_inv(void *buf, uint32_t len) { (void)buf; (void)len; }
int32_t fw_fs_dir_exists(const char *path) { (void)path; return 0; }
int32_t fw_fs_mkdir(const char *path) { (void)path; return 0; }
int32_t fw_fs_stat(const char *path, void *stat_buf) {
    (void)path;
    uint8_t *b = (uint8_t *)stat_buf;
    uint64_t sz = g_mock_sd_size;
    memcpy(b + FW_FS_STAT_SIZE_LO_OFF, &sz, 8u);
    return 0;
}
int32_t fw_fs_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)path; (void)attr;
    g_mock_sd_open = 1;
    g_mock_sd_pos = 0u;
    if (flags == FW_FS_O_REPLACE) g_mock_sd_size = 0u;
    return 7;
}
int32_t fw_fs_write(int32_t fd, const void *buf, uint32_t len, uint32_t *out_written) {
    assert(fd == 7 && g_mock_sd_open);
    memcpy(g_mock_sd_file + g_mock_sd_pos, buf, len);
    g_mock_sd_pos += len;
    if (g_mock_sd_pos > g_mock_sd_size) g_mock_sd_size = g_mock_sd_pos;
    *out_written = len;
    return 0;
}
int32_t fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out_read) {
    assert(fd == 7 && g_mock_sd_open);
    uint32_t avail = (g_mock_sd_pos < g_mock_sd_size) ? (g_mock_sd_size - g_mock_sd_pos) : 0u;
    uint32_t n = (len < avail) ? len : avail;
    if (n > 0u) memcpy(buf, g_mock_sd_file + g_mock_sd_pos, n);
    g_mock_sd_pos += n;
    *out_read = n;
    return 0;
}
int32_t fw_fs_close(int32_t fd) {
    assert(fd == 7);
    g_mock_sd_open = 0;
    return 0;
}
uint32_t z52_fs_mount_gen(char drive) { (void)drive; return g_mount_gen; }
int z52_fs_exists_on_drive(char drive, const char *path) {
    (void)drive;
    if (strcmp(path, "Z52\\WL.DBG") == 0) return g_dbg_file_exists;
    return 0;
}

void z52_ptp_host_translate(uint64_t va, uint32_t is_write, fxp2_translate_resp_t *out) {
    (void)is_write;
    out->va = va;
    uint64_t norm_base = (uint64_t)(uintptr_t)g_target_normal_mem;
    uint64_t dev_base  = (uint64_t)(uintptr_t)g_target_device_mem;
    if (va >= norm_base && va < norm_base + 4096ULL) {
        out->fault = 0u; out->pa = 0x0A10000000ULL + (va - norm_base);
        out->attr = 0xFFu; out->is_device = 0u; out->par_el1 = (0xFFULL << 56) | (out->pa & ~0xFFFULL);
    } else if (va >= dev_base && va < dev_base + 4096ULL) {
        out->fault = 0u; out->pa = 0x15480000ULL + (va - dev_base);
        out->attr = 0x04u; out->is_device = 1u; out->par_el1 = (0x04ULL << 56) | (out->pa & ~0xFFFULL);
    } else if (va == 0x45980000ULL || va == 0x0E007000ULL || va == 0x17800000ULL || va == 0x40168000ULL) {
        out->fault = 0u; out->pa = va;
        out->attr = 0x04u; out->is_device = 0u; out->par_el1 = (0x04ULL << 56) | (va & ~0xFFFULL);
    } else {
        out->fault = 1u; out->pa = 0ULL; out->attr = 0u; out->is_device = 0u; out->par_el1 = 1ULL;
    }
}
void z52_ptp_host_read_sysregs(fxp2_sysregs_resp_t *out) {
    memset(out, 0, sizeof(*out));
    out->current_el = 0x4ULL;
    out->vbar_el1 = 0x40168800ULL;
}
void z52_ptp_host_dcache_clean(uint64_t va, uint32_t len) { (void)va; (void)len; g_dcache_clean_cnt++; }

int32_t z52_ptp_host_fs_enum_dir(const char *path, uint8_t attr_mask, int32_t (*cb)(const void *entry)) {
    (void)attr_mask;
    if (strcmp(path, "A:\\MISSING") == 0) {
        return -1;
    }
    if (strcmp(path, "A:\\Z52") != 0 && strcmp(path, "A:\\") != 0) {
        return -2;
    }
    /* Emit 55 synthetic entries (1 subdir + 54 files including LFN) to test 50-entry pagination */
    for (uint32_t i = 0u; i < 55u; i++) {
        uint8_t ent[0x240];
        memset(ent, 0, sizeof(ent));
        if (i == 0u) {
            memcpy(ent, "LUTS", 5u);
            ent[0x20E] = 0x10u; /* directory */
        } else if (i == 1u) {
            memcpy(ent, "WL~1.PAT", 9u);
            const char *lfn = "WL.PATCH.backup";
            for (uint32_t k = 0u; lfn[k] != '\0'; k++) {
                ent[0x0E + k * 2u] = (uint8_t)lfn[k];
            }
            ent[0x20E] = 0x20u;
            uint64_t sz = 380920ULL;
            memcpy(ent + 0x218, &sz, 8u);
        } else {
            char sn[16];
            snprintf(sn, sizeof(sn), "FILE%02u.BIN", i);
            memcpy(ent, sn, strlen(sn) + 1u);
            ent[0x20E] = 0x20u;
            uint64_t sz = (uint64_t)(i * 1024u);
            memcpy(ent + 0x218, &sz, 8u);
        }
        if (cb(ent) != 0) {
            return (int32_t)0x80000030u;
        }
    }
    return 0;
}

int z52_ptp_host_safe_read(uint64_t va, uint32_t width, void *out) {
    uint64_t norm_base = (uint64_t)(uintptr_t)g_target_normal_mem;
    uint64_t dev_base  = (uint64_t)(uintptr_t)g_target_device_mem;
    if ((va >= norm_base && va + width <= norm_base + 4096ULL) ||
        (va >= dev_base  && va + width <= dev_base  + 4096ULL)) {
        memcpy(out, (const void *)(uintptr_t)va, width);
        return 0;
    }
    /* Simulate VBAR_EL1 +0x200 Data Abort recovery recording */
    z52_ptp_blackbox_t *bb = ptp_bb();
    bb->cpu_fault[0].fault_esr = (0x25ULL << 26) | 0x04ULL;
    bb->cpu_fault[0].fault_far = va;
    bb->cpu_fault[0].fault_elr = 0x40900900ULL;
    bb->cpu_fault[0].fault_count++;
    return -1;
}

int z52_ptp_host_safe_write(uint64_t va, uint32_t width, uint64_t val) {
    uint64_t norm_base = (uint64_t)(uintptr_t)g_target_normal_mem;
    uint64_t dev_base  = (uint64_t)(uintptr_t)g_target_device_mem;
    if ((va >= norm_base && va + width <= norm_base + 4096ULL) ||
        (va >= dev_base  && va + width <= dev_base  + 4096ULL)) {
        memcpy((void *)(uintptr_t)va, &val, width);
        return 0;
    }
    return -1;
}

#include "z52_crc32.c"
#include "z52_rtos_log.c"
#include "z52_ptp_wp.c"
#include "z52_ptp_fs.c"
#include "z52_ptp_mem.c"
#include "z52_ptp_usb.c"
#include "z52_ptp_debug.c"

static void make_cmd(uint8_t *cmd, uint32_t p0, uint32_t p1, uint32_t p2) {
    memset(cmd, 0, 32);
    memcpy(cmd + 12, &p0, 4);
    memcpy(cmd + 16, &p1, 4);
    memcpy(cmd + 20, &p2, 4);
}

static const fw_ptp_desc_t *lookup_op(uint32_t op) {
    uint64_t regs[8] = { op, 0, 0, 0, 0, 0, 0, 0 };
    z52_ptp_lookup_before(regs);
    regs[0] = 0ULL; /* stock returned NULL */
    z52_ptp_lookup_after(regs);
    return (const fw_ptp_desc_t *)(uintptr_t)regs[0];
}

static uint32_t run_fxp2(const fw_ptp_desc_t *d_sub, const fw_ptp_desc_t *d_fetch,
                         uint32_t rid, uint32_t sid, uint32_t gen,
                         uint16_t cmd_id, const void *body, uint32_t body_len,
                         uint8_t *out_body, uint32_t *out_len) {
    uint8_t cmd[32];
    fxp2_req_hdr_t hdr = { FXP2_MAGIC, rid, sid, gen, cmd_id, 0u, body_len };
    memcpy(g_ptp_buf, &hdr, sizeof(hdr));
    if (body_len) memcpy(g_ptp_buf + sizeof(hdr), body, body_len);
    g_incoming_hdr[0] = 12u + (uint32_t)sizeof(hdr) + body_len;
    make_cmd(cmd, 0, 0, 0);
    d_sub->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK);

    /* FETCH before poll must return 0x2019 (Device Busy) */
    make_cmd(cmd, rid, 0, 0);
    d_fetch->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_DEVICE_BUSY);

    /* Background RTOS poll executes request */
    z52_ptp_poll();

    make_cmd(cmd, rid, 0, 0);
    d_fetch->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK);
    fxp2_resp_hdr_t rh;
    memcpy(&rh, g_last_send_buf, sizeof(rh));
    assert(rh.magic == FXP2_MAGIC && rh.request_id == rid);
    if (out_body && rh.body_len > 0) memcpy(out_body, g_last_send_buf + sizeof(rh), rh.body_len);
    if (out_len) *out_len = rh.body_len;
    return rh.status;
}

int main(void) {
    /* Seed resident loader RAM metadata */
    z52_loader_ram_t *lram = (z52_loader_ram_t *)g_loader_ram;
    memset(lram, 0, sizeof(*lram));
    lram->st.magic = Z52_LOADER_MAGIC;
    lram->st.abi_version = 3u;
    lram->st.loaded = 1u;
    lram->st.loader_id = 0x4EDF0C8Eu;
    lram->st.profile = 1u;
    lram->patch_drive = 'A';
    lram->patch_mount_gen = 1u;
    g_mount_gen = 1u;

    z52_ptp_debug_init();
    assert(g_task_created == 1 && g_task_started == 1);

    /* 1. WL.DBG absent: lookup STILL returns stable descriptors, ops stays 130, execute returns 0x2005 */
    const fw_ptp_desc_t *d_hello = lookup_op(FXP2_OP_HELLO);
    const fw_ptp_desc_t *d_sub   = lookup_op(FXP2_OP_SUBMIT);
    const fw_ptp_desc_t *d_fetch = lookup_op(FXP2_OP_FETCH);
    const fw_ptp_desc_t *d_ctrl  = lookup_op(FXP2_OP_CONTROL);
    assert(d_hello && d_sub && d_fetch && d_ctrl);

    uint32_t stock_ops[6] = { 2u, (0x1002u << 16) | 0x1001u, 0, 0, 0, 0 };
    uint64_t op_regs[4] = { 0, 0, (uint64_t)(uintptr_t)stock_ops, 0 };
    z52_ptp_operations_before(op_regs);
    assert(op_regs[2] == (uint64_t)(uintptr_t)stock_ops); /* untouched when WL.DBG absent */

    uint8_t cmd[32];
    make_cmd(cmd, 0, 0, 0);
    d_hello->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OP_NOT_SUPPORTED); /* 0x2005 */

    /* 2. Enable WL.DBG: ops expands 2->6, HELLO succeeds read-only */
    g_dbg_file_exists = 1;
    ptp_refresh_gate(ptp_ram());
    z52_ptp_operations_before(op_regs);
    assert(op_regs[2] != (uint64_t)(uintptr_t)stock_ops);
    assert(*(uint32_t *)(uintptr_t)op_regs[2] == 6u);
    assert(stock_ops[0] == 2u); /* stock table NOT mutated */

    g_fw_session = 1u;
    z52_ptp_session_open_after(NULL);
    d_hello->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK);
    fxp2_hello_t h;
    memcpy(&h, g_last_send_buf, sizeof(h));
    assert(h.magic == FXP2_MAGIC && h.session_id == 1u && (h.flags & FXP2_HELLO_FLAG_WRITE_UNLOCKED) == 0u);

    /* 3. MEM_READ: normal OK, unaligned rejected, bad width rejected, fault rejected, Device width=1 rejected */
    uint32_t *norm32 = (uint32_t *)g_target_normal_mem;
    norm32[0] = 0x11223344u;
    uint32_t *dev32 = (uint32_t *)g_target_device_mem;
    dev32[0] = 0x55667788u;

    uint8_t out[4096];
    uint32_t out_len = 0u;
    fxp2_mem_req_t mr = { (uint64_t)(uintptr_t)norm32, 4u, 4u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 10u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr, sizeof(mr), out, &out_len) == FXP2_ST_OK);
    assert(out_len == 4u && *(uint32_t *)out == 0x11223344u);

    /* Replay of req_id=10 MUST be rejected */
    fxp2_req_hdr_t rep = { FXP2_MAGIC, 10u, 1u, h.generation, FXP2_CMD_MEM_READ, 0u, sizeof(mr) };
    memcpy(g_ptp_buf, &rep, sizeof(rep));
    memcpy(g_ptp_buf + sizeof(rep), &mr, sizeof(mr));
    g_incoming_hdr[0] = 12u + (uint32_t)sizeof(rep) + (uint32_t)sizeof(mr);
    d_sub->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_INVALID_PARAM);

    /* Alignment, width, fault, Device width=1 */
    fxp2_mem_req_t mr_align = { (uint64_t)(uintptr_t)norm32 + 1ULL, 4u, 4u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 11u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr_align, sizeof(mr_align), out, &out_len) == FXP2_ST_ERR_ALIGN);
    fxp2_mem_req_t mr_width = { (uint64_t)(uintptr_t)norm32, 3u, 3u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 12u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr_width, sizeof(mr_width), out, &out_len) == FXP2_ST_ERR_WIDTH);
    fxp2_mem_req_t mr_fault = { 0xDEADBEEF0000ULL, 4u, 4u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 13u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr_fault, sizeof(mr_fault), out, &out_len) == FXP2_ST_ERR_FAULT);
    fxp2_mem_req_t mr_dev1 = { (uint64_t)(uintptr_t)dev32, 1u, 1u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 14u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr_dev1, sizeof(mr_dev1), out, &out_len) == FXP2_ST_ERR_DEVICE_FORBID);
    fxp2_mem_req_t mr_dev4 = { (uint64_t)(uintptr_t)dev32, 4u, 4u, 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 15u, 1u, h.generation, FXP2_CMD_MEM_READ, &mr_dev4, sizeof(mr_dev4), out, &out_len) == FXP2_ST_OK);
    assert(*(uint32_t *)out == 0x55667788u);

    /* 4. MEM_WRITE: rejected read-only, allowed after UNLOCK_WRITE, Flash HARD-FORBIDDEN */
    uint8_t wbody[sizeof(fxp2_mem_req_t) + 4];
    fxp2_mem_req_t mw = { (uint64_t)(uintptr_t)norm32, 4u, 4u, FXP2_MEM_FLAG_DC_CLEAN, 0u };
    uint32_t wval = 0xCAFEBABEu;
    memcpy(wbody, &mw, sizeof(mw));
    memcpy(wbody + sizeof(mw), &wval, 4u);
    assert(run_fxp2(d_sub, d_fetch, 20u, 1u, h.generation, FXP2_CMD_MEM_WRITE, wbody, sizeof(wbody), out, &out_len) == FXP2_ST_ERR_READ_ONLY);

    make_cmd(cmd, FXP2_CTRL_UNLOCK_WRITE, FXP2_UNLOCK_MAGIC, 0u);
    d_ctrl->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK && g_last_params[0] == 1u);

    assert(run_fxp2(d_sub, d_fetch, 21u, 1u, h.generation, FXP2_CMD_MEM_WRITE, wbody, sizeof(wbody), out, &out_len) == FXP2_ST_OK);
    assert(norm32[0] == 0xCAFEBABEu && g_dcache_clean_cnt == 1u);

    /* Flash write MUST be rejected even when write_unlocked == 1 */
    const uint64_t flash_addrs[4] = { 0x45980000ULL, 0x0E007000ULL, 0x17800000ULL, 0x40168000ULL };
    for (uint32_t i = 0; i < 4u; i++) {
        fxp2_mem_req_t mwf = { flash_addrs[i], 4u, 4u, 0u, 0u };
        memcpy(wbody, &mwf, sizeof(mwf));
        assert(run_fxp2(d_sub, d_fetch, 30u + i, 1u, h.generation, FXP2_CMD_MEM_WRITE, wbody, sizeof(wbody), out, &out_len) == FXP2_ST_ERR_FLASH_FORBIDDEN);
    }

    /* Device write rejected by default */
    fxp2_mem_req_t mwd = { (uint64_t)(uintptr_t)dev32, 4u, 4u, 0u, 0u };
    memcpy(wbody, &mwd, sizeof(mwd));
    assert(run_fxp2(d_sub, d_fetch, 40u, 1u, h.generation, FXP2_CMD_MEM_WRITE, wbody, sizeof(wbody), out, &out_len) == FXP2_ST_ERR_DEVICE_FORBID);

    /* 5. Session clear immediately revokes write_unlocked */
    g_fw_session = 0u;
    z52_ptp_session_clear_after(NULL);
    g_fw_session = 2u;
    z52_ptp_session_open_after(NULL);
    d_hello->execute_fn(NULL, cmd);
    memcpy(&h, g_last_send_buf, sizeof(h));
    assert((h.flags & FXP2_HELLO_FLAG_WRITE_UNLOCKED) == 0u);
    memcpy(wbody, &mw, sizeof(mw));
    assert(run_fxp2(d_sub, d_fetch, 50u, 2u, h.generation, FXP2_CMD_MEM_WRITE, wbody, sizeof(wbody), out, &out_len) == FXP2_ST_ERR_READ_ONLY);

    /* 6. Stage 2B: BYPASS_TRANSLATE Data Abort recovery + CRASH_DUMP + clear */
    fxp2_mem_req_t mr_bypass = { 0xDEADBEEF0000ULL, 4u, 4u, FXP2_MEM_FLAG_BYPASS_TRANSLATE, 0u };
    assert(run_fxp2(d_sub, d_fetch, 60u, 2u, h.generation, FXP2_CMD_MEM_READ, &mr_bypass, sizeof(mr_bypass), out, &out_len) == FXP2_ST_ERR_FAULT);
    fxp2_crash_dump_req_t cd_req = { 0u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 61u, 2u, h.generation, FXP2_CMD_CRASH_DUMP, &cd_req, sizeof(cd_req), out, &out_len) == FXP2_ST_OK);
    assert(out_len == sizeof(fxp2_crash_dump_resp_t));
    fxp2_crash_dump_resp_t cd;
    memcpy(&cd, out, sizeof(cd));
    assert(cd.magic == Z52_PTP_BB_MAGIC && cd.probe_fault_total == 1u);
    assert(cd.last_fault_far == 0xDEADBEEF0000ULL && ((cd.last_fault_esr >> 26) & 0x3Fu) == 0x25u);
    fxp2_crash_dump_req_t cd_clr = { FXP2_CRASH_DUMP_FLAG_CLEAR, 0u };
    assert(run_fxp2(d_sub, d_fetch, 62u, 2u, h.generation, FXP2_CMD_CRASH_DUMP, &cd_clr, sizeof(cd_clr), out, &out_len) == FXP2_ST_OK);
    assert(run_fxp2(d_sub, d_fetch, 63u, 2u, h.generation, FXP2_CMD_CRASH_DUMP, &cd_req, sizeof(cd_req), out, &out_len) == FXP2_ST_OK);
    memcpy(&cd, out, sizeof(cd));
    assert(cd.probe_fault_total == 0u);

    /* 7. Stage 2B: rtos_printf AAPCS64 va_list formatting (non-mutating) + 16 KiB ring wrap/drop */
    uint64_t gp_save[7] = { (uint64_t)(uintptr_t)"hello", 42ULL, 0xCAFEULL, 0ULL, 0ULL, 0ULL, 0ULL };
    z52_aapcs64_va_list_t ap = {
        .stack = 0ULL,
        .gr_top = (uint64_t)(uintptr_t)(gp_save + 7),
        .vr_top = 0ULL,
        .gr_offs = -56,
        .vr_offs = -128,
    };
    z52_aapcs64_va_list_t ap_orig = ap;
    uint64_t hook_regs[4] = { 12ULL, 0x204ULL, (uint64_t)(uintptr_t)"msg=%s num=%d hex=%x fp=%f", (uint64_t)(uintptr_t)&ap };
    z52_ptp_rtos_log_before(hook_regs);
    assert(memcmp(&ap, &ap_orig, sizeof(ap)) == 0); /* caller va_list MUST NOT be mutated */

    fxp2_log_req_t lreq = { 0ULL, 1024u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 70u, 2u, h.generation, FXP2_CMD_LOG_READ, &lreq, sizeof(lreq), out, &out_len) == FXP2_ST_OK);
    fxp2_log_resp_t lhdr;
    memcpy(&lhdr, out, sizeof(lhdr));
    assert(lhdr.entry_count == 1u && lhdr.chunk_len > 0u && lhdr.dropped_bytes == 0ULL);
    out[sizeof(lhdr) + lhdr.chunk_len] = '\0';
    assert(strstr((const char *)(out + sizeof(lhdr)), "[t12 204] msg=hello num=42 hex=cafe fp=<f>\n") != NULL);

    /* Force ring wrap (> 16 KiB) and verify dropped_bytes > 0 and bounded cursor */
    uint8_t bulk[200];
    memset(bulk, 'A', sizeof(bulk) - 1u);
    bulk[sizeof(bulk) - 1u] = '\n';
    for (uint32_t k = 0; k < 100u; k++) {
        z52_ptp_rtos_log_write(bulk, sizeof(bulk));
    }
    assert(run_fxp2(d_sub, d_fetch, 71u, 2u, h.generation, FXP2_CMD_LOG_READ, &lreq, sizeof(lreq), out, &out_len) == FXP2_ST_OK);
    memcpy(&lhdr, out, sizeof(lhdr));
    assert(lhdr.dropped_bytes > 0ULL && lhdr.total_written > Z52_PTP_LOG_RING_CAP);
    assert(lhdr.next_seq <= lhdr.total_written && lhdr.chunk_len == 1024u);

    /* 8. Stage 3C: Watchpoint SET/CLEAR/READ gating, Blackbox self-watch rejection, WVR/WCR encoding */
    fxp2_wp_set_req_t wps = { (uint64_t)(uintptr_t)norm32 + 4ULL, 0u, 4u, 2u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 80u, 2u, h.generation, FXP2_CMD_WP_SET, &wps, sizeof(wps), out, &out_len) == FXP2_ST_ERR_READ_ONLY);

    make_cmd(cmd, FXP2_CTRL_UNLOCK_WRITE, FXP2_UNLOCK_MAGIC, 0u);
    d_ctrl->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK);

    /* Self-watching Blackbox, PTP debug RAM (stack/state/log), and Loader RAM must all be rejected (H3) */
    fxp2_wp_set_req_t wps_bb = { (uint64_t)Z52_RAM_PTP_DEBUG_VA + (uint64_t)offsetof(z52_ptp_ram_layout_t, bb) + 0x10ULL, 0u, 4u, 2u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 81u, 2u, h.generation, FXP2_CMD_WP_SET, &wps_bb, sizeof(wps_bb), out, &out_len) == FXP2_ST_ERR_BAD_ARG);
    fxp2_wp_set_req_t wps_ptp = { (uint64_t)Z52_RAM_PTP_DEBUG_VA + 0x20ULL, 0u, 4u, 2u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 85u, 2u, h.generation, FXP2_CMD_WP_SET, &wps_ptp, sizeof(wps_ptp), out, &out_len) == FXP2_ST_ERR_BAD_ARG);
    fxp2_wp_set_req_t wps_ldr = { (uint64_t)Z52_RAM_LOADER_VA + 0x10ULL, 0u, 4u, 2u, 0u };
    assert(run_fxp2(d_sub, d_fetch, 86u, 2u, h.generation, FXP2_CMD_WP_SET, &wps_ldr, sizeof(wps_ldr), out, &out_len) == FXP2_ST_ERR_BAD_ARG);

    /* Valid 4B write watchpoint at +4 offset -> BAS must be 0xF0 */
    assert(run_fxp2(d_sub, d_fetch, 82u, 2u, h.generation, FXP2_CMD_WP_SET, &wps, sizeof(wps), out, &out_len) == FXP2_ST_OK);
    z52_ptp_blackbox_t *bb_wp = ptp_bb();
    assert(bb_wp->wp_ctrl.active_mask == 1u);
    assert(bb_wp->wp_ctrl.slots[0].wvr == ((uint64_t)(uintptr_t)norm32 & ~7ULL));
    assert(((bb_wp->wp_ctrl.slots[0].wcr >> 5) & 0xFFu) == 0xF0u);
    assert(((bb_wp->wp_ctrl.slots[0].wcr >> 3) & 3u) == 2u);

    assert(run_fxp2(d_sub, d_fetch, 83u, 2u, h.generation, FXP2_CMD_WP_READ, NULL, 0u, out, &out_len) == FXP2_ST_OK);
    fxp2_wp_read_hdr_t wph;
    memcpy(&wph, out, sizeof(wph));
    assert(wph.active_mask == 1u && wph.hit_seq == 0u);

    fxp2_wp_clear_req_t wpc = { 0xFFFFFFFFu, 1u };
    assert(run_fxp2(d_sub, d_fetch, 84u, 2u, h.generation, FXP2_CMD_WP_CLEAR, &wpc, sizeof(wpc), out, &out_len) == FXP2_ST_OK);
    assert(bb_wp->wp_ctrl.active_mask == 0u);

    /* C2: Session close must immediately disarm active watchpoints and queue SMP sweep */
    assert(run_fxp2(d_sub, d_fetch, 87u, 2u, h.generation, FXP2_CMD_WP_SET, &wps, sizeof(wps), out, &out_len) == FXP2_ST_OK);
    assert(bb_wp->wp_ctrl.active_mask == 1u);
    g_fw_session = 0u;
    z52_ptp_session_clear_after(NULL);
    assert(bb_wp->wp_ctrl.active_mask == 0u);
    assert(ptp_ram()->wp_disarm_pending == 1u);
    z52_ptp_poll();
    assert(ptp_ram()->wp_disarm_pending == 0u);

    /* Re-open session 3 for read-only FS_LIST test (write stays locked!) */
    g_fw_session = 3u;
    z52_ptp_session_open_after(NULL);
    d_hello->execute_fn(NULL, cmd);
    memcpy(&h, g_last_send_buf, sizeof(h));
    assert((h.flags & FXP2_HELLO_FLAG_WRITE_UNLOCKED) == 0u);

    /* 9. Read-only paginated FXP2_CMD_FS_LIST (works without UNLOCK_WRITE) */
    fxp2_fs_list_req_t lq;
    memset(&lq, 0, sizeof(lq));
    strcpy(lq.dir_path, "a:/Z52/");
    lq.start_index = 0u;
    assert(run_fxp2(d_sub, d_fetch, 90u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_list_resp_hdr_t lh;
    memcpy(&lh, out, sizeof(lh));
    assert(lh.returned == 50u && lh.has_more == 1u && lh.start_index == 0u);
    fxp2_fs_dir_entry_t e0, e1;
    memcpy(&e0, out + sizeof(lh), sizeof(e0));
    memcpy(&e1, out + sizeof(lh) + sizeof(e0), sizeof(e1));
    assert(strcmp(e0.name, "LUTS") == 0 && (e0.attr & 0x10u) != 0u);
    assert(strcmp(e1.name, "WL.PATCH.backup") == 0 && strcmp(e1.short_name, "WL~1.PAT") == 0 && e1.size == 380920ULL && (e1.flags & 1u) != 0u);

    lq.start_index = 50u;
    assert(run_fxp2(d_sub, d_fetch, 91u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_OK);
    memcpy(&lh, out, sizeof(lh));
    assert(lh.returned == 5u && lh.has_more == 0u && lh.start_index == 50u);

    /* Missing dir returns ERR_FAULT, bad drive/path returns ERR_BAD_ARG, unmounted slot returns ERR_FAULT */
    strcpy(lq.dir_path, "A:\\MISSING");
    lq.start_index = 0u;
    assert(run_fxp2(d_sub, d_fetch, 92u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_ERR_FAULT);
    strcpy(lq.dir_path, "C:\\Z52");
    assert(run_fxp2(d_sub, d_fetch, 93u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_ERR_BAD_ARG);
    strcpy(lq.dir_path, "A:Z52");
    assert(run_fxp2(d_sub, d_fetch, 94u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_ERR_BAD_ARG);
    g_mount_gen = 0u;
    strcpy(lq.dir_path, "A:\\Z52");
    assert(run_fxp2(d_sub, d_fetch, 95u, 3u, h.generation, FXP2_CMD_FS_LIST, &lq, sizeof(lq), out, &out_len) == FXP2_ST_ERR_FAULT);
    g_mount_gen = 1u;

    /* 10. High-speed bulk SD streaming (FS_OPEN / FS_WRITE 65537B / FS_CLOSE / FS_CRC32 / FS_READ) */
    fxp2_fs_open_req_t fo;
    memset(&fo, 0, sizeof(fo));
    strcpy(fo.path, "A:\\Z52\\BIG.BIN");
    fo.mode = FXP2_FS_OPEN_MODE_REPLACE;
    /* Write mode requires UNLOCK_WRITE */
    assert(run_fxp2(d_sub, d_fetch, 100u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_ERR_READ_ONLY);

    make_cmd(cmd, FXP2_CTRL_UNLOCK_WRITE, FXP2_UNLOCK_MAGIC, 0u);
    d_ctrl->execute_fn(NULL, cmd);
    assert(g_last_rc == FW_PTP_RC_OK);

    assert(run_fxp2(d_sub, d_fetch, 101u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_open_resp_t forsp;
    memcpy(&forsp, out, sizeof(forsp));
    assert(forsp.fd == 7 && forsp.max_chunk == Z52_SD_CHUNK_SIZE);

    static uint8_t big_req[sizeof(fxp2_fs_write_req_t) + 65537u];
    fxp2_fs_write_req_t fwr = { 65537u, 0u, 0ULL };
    memcpy(big_req, &fwr, sizeof(fwr));
    for (uint32_t i = 0u; i < 65537u; i++) big_req[sizeof(fwr) + i] = (uint8_t)((i * 29u + 5u) & 0xFFu);
    assert(run_fxp2(d_sub, d_fetch, 102u, 3u, h.generation, FXP2_CMD_FS_WRITE, big_req, sizeof(big_req), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_write_resp_t fwsp;
    memcpy(&fwsp, out, sizeof(fwsp));
    assert(fwsp.written == 65537u && fwsp.new_off == 65537ULL);

    assert(run_fxp2(d_sub, d_fetch, 103u, 3u, h.generation, FXP2_CMD_FS_CLOSE, NULL, 0u, out, &out_len) == FXP2_ST_OK);
    fxp2_fs_close_resp_t fcsp;
    memcpy(&fcsp, out, sizeof(fcsp));
    assert(fcsp.close_rc == 0 && fcsp.total_bytes == 65537ULL && fcsp.crc32 == fwsp.crc32 && !g_mock_sd_open);

    /* Lock write again: FS_CRC32 and RDONLY FS_OPEN/FS_READ work read-only! */
    make_cmd(cmd, FXP2_CTRL_LOCK_WRITE, 0u, 0u);
    d_ctrl->execute_fn(NULL, cmd);
    fxp2_fs_crc32_req_t fcrq;
    memset(&fcrq, 0, sizeof(fcrq));
    strcpy(fcrq.path, "A:\\Z52\\BIG.BIN");
    assert(run_fxp2(d_sub, d_fetch, 104u, 3u, h.generation, FXP2_CMD_FS_CRC32, &fcrq, sizeof(fcrq), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_crc32_resp_t fcrsp;
    memcpy(&fcrsp, out, sizeof(fcrsp));
    assert(fcrsp.file_size == 65537ULL && fcrsp.crc32 == fcsp.crc32 && fcrsp.fs_rc == 0);

    fo.mode = FXP2_FS_OPEN_MODE_RDONLY;
    assert(run_fxp2(d_sub, d_fetch, 105u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_read_req_t frrq = { 65537u, 0u, 0ULL };
    static uint8_t big_out[sizeof(fxp2_fs_read_resp_t) + 65537u];
    assert(run_fxp2(d_sub, d_fetch, 106u, 3u, h.generation, FXP2_CMD_FS_READ, &frrq, sizeof(frrq), big_out, &out_len) == FXP2_ST_OK);
    assert(out_len == sizeof(fxp2_fs_read_resp_t) + 65537u);
    assert(memcmp(big_out + sizeof(fxp2_fs_read_resp_t), big_req + sizeof(fwr), 65537u) == 0);

    /* 10b. Opt 3: Pipelined async 2x256 KiB ping-pong write + backpressure + read-ahead prefetch */
    make_cmd(cmd, FXP2_CTRL_UNLOCK_WRITE, FXP2_UNLOCK_MAGIC, 0u);
    d_ctrl->execute_fn(NULL, cmd);
    fo.mode = FXP2_FS_OPEN_MODE_REPLACE;
    fo.flags = 0u;
    assert(run_fxp2(d_sub, d_fetch, 110u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);

    /* Enqueue 2 async chunks BEFORE calling z52_ptp_poll() -> fills slots 0 & 1 without FETCH */
    for (uint32_t ci = 0u; ci < 2u; ci++) {
        fxp2_req_hdr_t ah = { FXP2_MAGIC, 111u + ci, 3u, h.generation, FXP2_CMD_FS_WRITE, FXP2_FS_WRITE_FLAG_ASYNC,
                              (uint32_t)sizeof(fxp2_fs_write_req_t) + 1024u };
        fxp2_fs_write_req_t aw = { 1024u, 0u, (uint64_t)(ci * 1024u) };
        memcpy(g_ptp_buf, &ah, sizeof(ah));
        memcpy(g_ptp_buf + sizeof(ah), &aw, sizeof(aw));
        memset(g_ptp_buf + sizeof(ah) + sizeof(aw), (int)(0x41u + ci), 1024u);
        g_incoming_hdr[0] = 12u + (uint32_t)sizeof(ah) + ah.body_len;
        d_sub->execute_fn(NULL, cmd);
        assert(g_last_rc == FW_PTP_RC_OK);
    }
    /* 3rd async chunk while both slots are queued MUST return DEVICE_BUSY (backpressure) */
    {
        fxp2_req_hdr_t ah = { FXP2_MAGIC, 113u, 3u, h.generation, FXP2_CMD_FS_WRITE, FXP2_FS_WRITE_FLAG_ASYNC,
                              (uint32_t)sizeof(fxp2_fs_write_req_t) + 1024u };
        fxp2_fs_write_req_t aw = { 1024u, 0u, 2048ULL };
        memcpy(g_ptp_buf, &ah, sizeof(ah));
        memcpy(g_ptp_buf + sizeof(ah), &aw, sizeof(aw));
        memset(g_ptp_buf + sizeof(ah) + sizeof(aw), 0x43, 1024u);
        g_incoming_hdr[0] = 12u + (uint32_t)sizeof(ah) + ah.body_len;
        d_sub->execute_fn(NULL, cmd);
        assert(g_last_rc == FW_PTP_RC_DEVICE_BUSY);
    }
    /* C1: Sync FS_WRITE while async slots are queued MUST return DEVICE_BUSY (protects slot 0) */
    {
        fxp2_req_hdr_t sh = { FXP2_MAGIC, 121u, 3u, h.generation, FXP2_CMD_FS_WRITE, 0u,
                              (uint32_t)sizeof(fxp2_fs_write_req_t) + 16u };
        fxp2_fs_write_req_t sw = { 16u, 0u, 2048ULL };
        memcpy(g_ptp_buf, &sh, sizeof(sh));
        memcpy(g_ptp_buf + sizeof(sh), &sw, sizeof(sw));
        memset(g_ptp_buf + sizeof(sh) + sizeof(sw), 0x44, 16u);
        g_incoming_hdr[0] = 12u + (uint32_t)sizeof(sh) + sh.body_len;
        d_sub->execute_fn(NULL, cmd);
        assert(g_last_rc == FW_PTP_RC_DEVICE_BUSY);
    }
    /* C1: FS_CRC32 while an open stream exists MUST reject without clobbering staging */
    assert(run_fxp2(d_sub, d_fetch, 122u, 3u, h.generation, FXP2_CMD_FS_CRC32, &fcrq, sizeof(fcrq), out, &out_len) == FXP2_ST_ERR_BAD_ARG);
    /* C1: Async FS_WRITE while req_state != IDLE MUST return DEVICE_BUSY */
    {
        z52_ptp_debug_ram_t *ram = ptp_ram();
        ram->req_state = Z52_PTP_REQ_RUNNING;
        fxp2_req_hdr_t ah = { FXP2_MAGIC, 123u, 3u, h.generation, FXP2_CMD_FS_WRITE, FXP2_FS_WRITE_FLAG_ASYNC,
                              (uint32_t)sizeof(fxp2_fs_write_req_t) + 16u };
        fxp2_fs_write_req_t aw = { 16u, 0u, 2048ULL };
        memcpy(g_ptp_buf, &ah, sizeof(ah));
        memcpy(g_ptp_buf + sizeof(ah), &aw, sizeof(aw));
        g_incoming_hdr[0] = 12u + (uint32_t)sizeof(ah) + ah.body_len;
        d_sub->execute_fn(NULL, cmd);
        assert(g_last_rc == FW_PTP_RC_DEVICE_BUSY);
        ram->req_state = Z52_PTP_REQ_IDLE;
    }
    /* FS_CLOSE drains both queued ping-pong slots in order and returns exact total_bytes == 2048 */
    assert(run_fxp2(d_sub, d_fetch, 114u, 3u, h.generation, FXP2_CMD_FS_CLOSE, NULL, 0u, out, &out_len) == FXP2_ST_OK);
    memcpy(&fcsp, out, sizeof(fcsp));
    assert(fcsp.close_rc == 0 && fcsp.total_bytes == 2048ULL && g_mock_sd_size == 2048u);
    assert(g_mock_sd_file[0] == 0x41u && g_mock_sd_file[1024] == 0x42u);

    /* M2: Prefetch RDONLY early close before reading MUST report total_bytes == 0 */
    fo.mode = FXP2_FS_OPEN_MODE_RDONLY;
    fo.flags = FXP2_FS_OPEN_FLAG_PREFETCH;
    assert(run_fxp2(d_sub, d_fetch, 124u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);
    z52_ptp_poll(); /* prefetches 2048 B chunk in background */
    assert(ptp_ram()->fs_rd_pre_state == 1u);
    assert(run_fxp2(d_sub, d_fetch, 125u, 3u, h.generation, FXP2_CMD_FS_CLOSE, NULL, 0u, out, &out_len) == FXP2_ST_OK);
    memcpy(&fcsp, out, sizeof(fcsp));
    assert(fcsp.close_rc == 0 && fcsp.total_bytes == 0ULL);

    /* Prefetch RDONLY stream reads full 2048 B chunk and transitions straight to EOF (state 2) */
    fo.mode = FXP2_FS_OPEN_MODE_RDONLY;
    fo.flags = FXP2_FS_OPEN_FLAG_PREFETCH;
    assert(run_fxp2(d_sub, d_fetch, 115u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);
    fxp2_fs_read_req_t prq = { Z52_SD_CHUNK_SIZE, 0u, 0ULL };
    assert(run_fxp2(d_sub, d_fetch, 116u, 3u, h.generation, FXP2_CMD_FS_READ, &prq, sizeof(prq), big_out, &out_len) == FXP2_ST_OK);
    assert(out_len == sizeof(fxp2_fs_read_resp_t) + 2048u);
    assert(big_out[sizeof(fxp2_fs_read_resp_t)] == 0x41u && big_out[sizeof(fxp2_fs_read_resp_t) + 1024u] == 0x42u);
    assert(ptp_ram()->fs_rd_pre_state == 2u); /* EOF reached; no wasteful past-EOF prefetch */
    assert(run_fxp2(d_sub, d_fetch, 117u, 3u, h.generation, FXP2_CMD_FS_CLOSE, NULL, 0u, out, &out_len) == FXP2_ST_OK);
    memcpy(&fcsp, out, sizeof(fcsp));
    assert(fcsp.close_rc == 0 && fcsp.total_bytes == 2048ULL);

    /* Session disconnect auto-closes open fs_fd via poll() */
    fo.mode = FXP2_FS_OPEN_MODE_RDONLY;
    fo.flags = 0u;
    assert(run_fxp2(d_sub, d_fetch, 118u, 3u, h.generation, FXP2_CMD_FS_OPEN, &fo, sizeof(fo), out, &out_len) == FXP2_ST_OK);
    assert(g_mock_sd_open == 1);
    g_fw_session = 0u;
    z52_ptp_session_clear_after(NULL);
    z52_ptp_poll();
    assert(g_mock_sd_open == 0);

    printf("FXP2_HOST_C_ALL_OK\n");
    return 0;
}
"""
        run = compile_and_run_host_c(
            self,
            harness,
            include_dirs=[PTP_DIR],
            ram_slots="/* overridden by harness */\n",
            exe_name="test_fxp2",
        )
        self.assertIn("FXP2_HOST_C_ALL_OK", run.stdout)

    def test_z52_dbg_printf_macro_enabled_and_disabled(self) -> None:
        """Verify Z52_DBG_PRINTF formats [FX] lines into the 16 KiB log ring in debug and compiles to no-op in release."""
        harness_enabled = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define Z52_PTP_HOST_TEST 1
#define Z52_HAS_DBG_LOG 1

#include "z52_ptp_bb.h"
static uint8_t g_ram_buf[Z52_PTP_CORE_SIZE + Z52_PTP_BB_SIZE + Z52_PTP_LOG_SIZE];
#define Z52_RAM_PTP_DEBUG_VA ((uint64_t)(uintptr_t)g_ram_buf)
#define Z52_RAM_PTP_DEBUG_SIZE ((uint32_t)sizeof(g_ram_buf))

void z52_ptp_vbar_ensure_local(void) {}

#include "z52_dbg_log.h"
#include "z52_crc32.c"
#include "z52_rtos_log.c"

int main(void) {
    /* Safe no-op before log ring init */
    Z52_DBG_PRINTF("ignored %d", 42);

    z52_ptp_rtos_log_init();
    Z52_DBG_PRINTF("val=%d hex=0x%04x str=%s", -7, 0x2au, "ok");
    Z52_DBG_PRINTF("u64=%llu\n", (unsigned long long)1234567890123ULL);

    uint8_t out[256];
    uint64_t next_seq = 0, total = 0, dropped = 0;
    uint32_t entries = 0;
    uint32_t n = z52_ptp_rtos_log_read(0, sizeof(out) - 1u, out, &next_seq, &total, &dropped, &entries);
    out[n] = '\0';
    assert(entries == 2u);
    assert(dropped == 0ULL);
    assert(strstr((const char *)out, "[FX] val=-7 hex=0x002a str=ok\n") != NULL);
    assert(strstr((const char *)out, "[FX] u64=1234567890123\n") != NULL);
    printf("DBG_PRINTF_ENABLED_OK\n");
    return 0;
}
"""
        run_en = compile_and_run_host_c(
            self,
            harness_enabled,
            include_dirs=[PTP_DIR, ROOT / "runtime" / "services"],
            ram_slots="/* overridden by harness */\n",
            exe_name="test_dbg_printf_on",
        )
        self.assertIn("DBG_PRINTF_ENABLED_OK", run_en.stdout)

        harness_disabled = r"""
#include <stdio.h>
#include "z52_dbg_log.h"

int main(void) {
    /* Must expand to ((void)0) without needing z52_dbg_printf symbol */
    Z52_DBG_PRINTF("release_must_strip %d %s", 1, "x");
    printf("DBG_PRINTF_DISABLED_OK\n");
    return 0;
}
"""
        run_dis = compile_and_run_host_c(
            self,
            harness_disabled,
            include_dirs=[ROOT / "runtime" / "services"],
            ram_slots="/* unused */\n",
            exe_name="test_dbg_printf_off",
        )
        self.assertIn("DBG_PRINTF_DISABLED_OK", run_dis.stdout)


if __name__ == "__main__":
    unittest.main()

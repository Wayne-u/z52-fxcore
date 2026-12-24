"""Batch 2 host & Unicorn behavioral tests for Loader v3 services:
  - sd_mount_state odd/even mount_gen[2] state machine (single & dual slot, wraparound, lazy init preservation)
  - Strict (drive, mount_gen) FS services & anti-QSD/anti-cross-card drive prefix isolation
  - Single-entry multi-subscriber & nested hook dispatch in Unicorn AArch64
  - --profile release|debug slot filtering, mutual loader_id rejection, debug_only gate, and [DBG] version badge
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from firmware.z52_c120.symbols import CAVE_CODE_START, FW_FUNCS, FW_HOOKS, LOADER_RAM_VA, STATE_RAM_VA
from tests.helpers import compile_and_run_host_c, get_cached_loader_dir, prepare_target_gen_dir
from z52patch.builder import RUNTIME_INCLUDE_DIRS, Feature, PatchBuilder
from z52patch.image import Image, branch
from z52patch.linker import compile_and_link
from z52patch.manifest import verify_loader_manifest
from z52patch.slots import (
    LOADER_ABI_VERSION,
    LOADER_CORE_SERVICE_HOOKS,
    assert_resident_symbols_clean,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    parse_loader_slots,
    slots_for_profile,
)
from z52patch.wl_patch import WL_LOAD_VA

try:
    import unicorn
    import unicorn.arm64_const as uc_arm64

    _HAS_UNICORN = True
except ImportError:
    _HAS_UNICORN = False

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "z52_c120"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


class TestSdMountStateAndProfileIsolation(unittest.TestCase):
    @unittest.skipUnless(STOCK_MAIN_BI.is_file(), "stock MAIN required")
    def test_sd_mount_state_6_sites_match_stock_rom(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        target = FW_FUNCS["fw_sd_mount_set_state"]
        self.assertEqual(target, 0x4088C364)
        self.assertEqual(struct.unpack("<II", img.read(target, 8)), (0xB9003C01, 0xD65F03C0))
        sd_keys = [k for k, _ in LOADER_CORE_SERVICE_HOOKS if k.startswith("sd_mount_state_")]
        self.assertEqual(len(sd_keys), 6)
        for key in sd_keys:
            call_va, orig_callee = FW_HOOKS[key]
            self.assertEqual(orig_callee, target)
            self.assertEqual(img.read(call_va, 4), branch(call_va, target, link=True))

    def test_profile_slot_filtering_and_debug_only_feature_rejection(self) -> None:
        synthetic_defs = [
            {
                "id": 0,
                "name": "jpeg_kick_0",
                "mode": "single",
                "tramp_kind": "call",
                "orig_sym": "fw_jpeg_kick",
                "hooks": ("jpeg_kick_0",),
            },
            {
                "id": 96,
                "name": "debug_probe_96",
                "mode": "single",
                "tramp_kind": "call",
                "orig_sym": "fw_settings_save",
                "hooks": ("settings_save",),
                "profiles": ("debug",),
            },
        ]
        rel_slots = parse_loader_slots(synthetic_defs, profile="release")
        dbg_slots = parse_loader_slots(synthetic_defs, profile="debug")
        self.assertEqual([s.id for s in rel_slots], [0])
        self.assertEqual([s.id for s in dbg_slots], [0, 96])
        self.assertEqual(len(slots_for_profile("release")), 62)
        self.assertGreater(len(slots_for_profile("debug")), len(slots_for_profile("release")))
        self.assertTrue(all(s.id >= 64 for s in slots_for_profile("debug") if "release" not in s.profiles))

        # Release static builder rejects debug_only feature
        class _DummyDebugFeature(Feature):
            name = "dummy_dbg"
            debug_only = True

        if STOCK_MAIN_BI.is_file():
            builder = PatchBuilder()
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ValueError, "Release build rejects debug_only"):
                    builder.build_features([_DummyDebugFeature()], Path(td), "bad", dry_run=True, profile="release")

        # Resident symbol audit rejects leaked policy symbols
        assert_resident_symbols_clean({"z52_loader_tick": 0x408D4000, "z52_fs_mount_gen": 0x408D4040})
        with self.assertRaisesRegex(ValueError, "leaked forbidden"):
            assert_resident_symbols_clean({"z52_og_settings_before": 0x408D4000})
        with self.assertRaisesRegex(ValueError, "leaked forbidden"):
            assert_resident_symbols_clean({"z52_fs_replace_file": 0x408D4000})

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_host_mount_gen_state_machine_strict_fs_and_fwver_dbg_badge(self) -> None:
        """Link real z52_fs.c and z52_fwver.c on host with mapped RAM + mount_gen state machine to verify:
          1. sd_mount_state odd/even transitions for A & B (incl. 0xFFFFFFFF wraparound)
          2. Strict drive prefix isolation (A:/B:/Q:) with zero QSD usurpation or cross-card fallback
          3. z52_fs_read_file_gen / z52_fs_write_file_gen stale-mount, recording-active, and FW_FS_O_REPLACE truncation
          4. z52_fs_mkdir / z52_fs_mkdir_p drive-conflict and unmounted rejection
          5. z52_fwver_entry renders [DBG] for debug profile and omits [DBG] for release profile
        """
        cc = shutil.which("clang")
        assert cc is not None
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            mock_dir = td_p / "mock"
            mock_dir.mkdir()
            generate_loader_slots_header(mock_dir / "z52_loader_slots_gen.h")
            (mock_dir / "fw_api.h").write_text(
                r"""
#ifndef FW_API_H
#define FW_API_H
#include <stdint.h>
#include <stddef.h>
extern uint8_t g_state_ram[0x10000];
extern uint8_t g_qsd_mb[0x1000];
extern uint8_t g_qsd_vfs[0x1000];
extern uint8_t g_sd_init_done[2];
extern uint8_t g_sd_mounted[2];
extern uint32_t g_rec_state;
#define Z52_STATE_RAM_VA         ((uint64_t)(uintptr_t)&g_state_ram[0])
#define Z52_STATE_RAM_SIZE       0x10000u
#define Z52_RAM_LOADER_VA        ((uint64_t)(uintptr_t)&g_state_ram[0xF000])
#define Z52_QEMU_STAGING_VA      ((uint64_t)(uintptr_t)&g_qsd_mb[0])
#define Z52_QEMU_VFS_VA          ((uint64_t)(uintptr_t)&g_qsd_vfs[0])
#define FW_SD_SLOT_INIT_DONE_VA  ((uint64_t)(uintptr_t)&g_sd_init_done[0])
#define FW_MOVIE_REC_STATE_VA    ((uint64_t)(uintptr_t)&g_rec_state)
#define FW_DRAM_BASE             0x0ULL
#define FW_DRAM_LIMIT            0xFFFFFFFFFFFFULL
#define FW_IMG_DRAM_BASE         0x0ULL
#define FW_IMG_DRAM_LIMIT        0xFFFFFFFFFFFFULL
#define FW_SD_STATUS_OK          0x04320080u
#define FW_FS_O_RDONLY           0x000u
#define FW_FS_O_CREAT_WRONLY     0x101u
#define FW_FS_O_REPLACE          0x301u
#define FW_FS_ATTR_NONE          0x00u
#define FW_FS_ATTR_ARCHIVE       0x20u
#define FW_FS_STAT_BUF_SIZE      0x240u
#define FW_FS_STAT_SIZE_LO_OFF   0x218u
#define FW_FS_STAT_SIZE_HI_OFF   0x21Cu
#define FW_FWVER_PROP_UPDATE     0u
#define FW_FWVER_BADGE_WID       1u
#define FW_FWVER_TEXT_WID        2u
#define FW_FWVER_STYLE_BADGE     0u
#define FW_FWVER_STYLE_TEXT      0u
#define FW_FWVER_COLOR_BLACK     0u
#define FW_FWVER_COLOR_WHITE     1u
void fw_dcache_clean(const void *b, uint32_t l);
void fw_dcache_inv(void *b, uint32_t l);
uint32_t fw_sd_slot_is_mounted(uint32_t slot, uint32_t flag, uint8_t *out);
void fw_sd_mount_set_state(void *mount_obj, uint32_t new_state);
int32_t fw_fs_file_exists(const char *path);
int32_t fw_fs_stat(const char *path, void *buf);
int32_t fw_fs_open(const char *path, uint32_t flags, uint32_t attr);
int32_t fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out);
int32_t fw_fs_write(int32_t fd, const void *buf, uint32_t len, uint32_t *out);
int32_t fw_fs_close(int32_t fd);
int32_t fw_fs_mkdir(const char *p);
int32_t fw_fs_dir_exists(const char *p);
int32_t fw_fs_unlink(const char *p);
int32_t fw_fs_enum_dir(const char *d, uint8_t a, int32_t (*cb)(const void *));
uint64_t fw_fwver_entry(void *w);
uint32_t fw_fwver_is_update(uint32_t p);
void *fw_widget_find(uint32_t wid, void *wl);
void fw_text_store(const char *txt, uint32_t slot, uint32_t style);
void fw_text_bind(void *w, uint32_t s);
void fw_widget_set_fg(void *w, uint32_t i, uint32_t c);
void fw_widget_set_bg(void *w, uint32_t i, uint32_t c);
void fw_widget_show(void *w, uint32_t s);
#endif
""",
                encoding="utf-8",
            )
            # Minimal host harness linking real z52_fs.c & z52_fwver.c + strong z52_loader_get_mount_gen
            harness_c = td_p / "host_test.c"
            harness_c.write_text(
                r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "fw_api.h"

uint8_t g_state_ram[0x10000];
uint8_t g_qsd_mb[0x1000];
uint8_t g_qsd_vfs[0x1000];
uint8_t g_sd_init_done[2];
uint8_t g_sd_mounted[2];
uint32_t g_rec_state;

/* Mock native FW symbols */
static uint32_t g_mount_obj_state[2];
static int g_a_has_cfg = 0, g_b_has_cfg = 0;
static char g_last_write_path[128];
static char g_last_fwver_text[64];
static uint32_t g_mid_read_bump_slot = 99u;

void fw_dcache_clean(const void *b, uint32_t l) { (void)b; (void)l; }
void fw_dcache_inv(void *b, uint32_t l) { (void)b; (void)l; }
uint32_t fw_sd_slot_is_mounted(uint32_t slot, uint32_t flag, uint8_t *out) {
    (void)flag;
    if (slot < 2u) { *out = g_sd_mounted[slot]; return FW_SD_STATUS_OK; }
    return 1u;
}
void fw_sd_mount_set_state(void *mount_obj, uint32_t new_state) {
    uint32_t slot = *(uint32_t *)mount_obj;
    if (slot < 2u) g_mount_obj_state[slot] = new_state;
}
int32_t fw_fs_file_exists(const char *path) {
    if (strcmp(path, "A:\\Z52\\CFG0.BIN") == 0) return g_a_has_cfg ? 0 : -1;
    if (strcmp(path, "B:\\Z52\\CFG0.BIN") == 0) return g_b_has_cfg ? 0 : -1;
    return -1;
}
int32_t fw_fs_stat(const char *path, void *buf) {
    uint8_t *b = (uint8_t *)buf;
    memset(b, 0, FW_FS_STAT_BUF_SIZE);
    if (fw_fs_file_exists(path) < 0) return -1;
    b[FW_FS_STAT_SIZE_LO_OFF] = 4u;
    return 0;
}
static uint32_t g_last_open_flags;
static uint32_t g_b_file_len = 4u;
static uint8_t  g_b_file_buf[32] = "BBBB";

int32_t fw_fs_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    g_last_open_flags = flags;
    if (flags == FW_FS_O_RDONLY) {
        if (strcmp(path, "A:\\Z52\\CFG0.BIN") == 0 && g_a_has_cfg) return 10;
        if (strcmp(path, "B:\\Z52\\CFG0.BIN") == 0 && g_b_has_cfg) return 11;
        return -1;
    }
    assert(flags == FW_FS_O_REPLACE);
    if (strcmp(path, "B:\\Z52\\CFG0.BIN") == 0) {
        g_b_file_len = 0u; /* O_TRUNC clears prior contents */
    }
    strncpy(g_last_write_path, path, sizeof(g_last_write_path) - 1u);
    return 20;
}
int32_t fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out) {
    uint32_t avail = (fd == 10) ? 4u : g_b_file_len;
    if (len < avail) return -1;
    memcpy(buf, (fd == 10) ? (const void *)"AAAA" : (const void *)g_b_file_buf, avail);
    *out = avail;
    if (g_mid_read_bump_slot < 2u) {
        extern void z52_loader_sd_mount_trampoline(void *, uint32_t);
        uint32_t obj = g_mid_read_bump_slot;
        g_mid_read_bump_slot = 99u;
        z52_loader_sd_mount_trampoline(&obj, 0u);
    }
    return 0;
}
int32_t fw_fs_write(int32_t fd, const void *buf, uint32_t len, uint32_t *out) {
    (void)fd;
    if (len <= sizeof(g_b_file_buf)) {
        memcpy(g_b_file_buf, buf, len);
        g_b_file_len = len;
    }
    *out = len;
    return 0;
}
int32_t fw_fs_close(int32_t fd) { (void)fd; return 0; }
int32_t fw_fs_mkdir(const char *p) { (void)p; return 0; }
int32_t fw_fs_dir_exists(const char *p) { (void)p; return 0; }
int32_t fw_fs_unlink(const char *p) { (void)p; return 0; }
int32_t fw_fs_enum_dir(const char *d, uint8_t a, int32_t (*cb)(const void *)) { (void)d;(void)a;(void)cb; return 0; }
uint64_t fw_fwver_entry(void *w) { (void)w; return 0; }
uint32_t fw_fwver_is_update(uint32_t p) { (void)p; return 0; }
void *fw_widget_find(uint32_t wid, void *wl) { (void)wl; return (void *)(uintptr_t)(wid + 0x100u); }
void fw_text_store(const char *txt, uint32_t slot, uint32_t style) {
    (void)style;
    if (slot == 269u) {
        strncpy(g_last_fwver_text, txt, sizeof(g_last_fwver_text) - 1u);
        g_last_fwver_text[sizeof(g_last_fwver_text) - 1u] = '\0';
    }
}
void fw_text_bind(void *w, uint32_t s) { (void)w; (void)s; }
void fw_widget_set_fg(void *w, uint32_t i, uint32_t c) { (void)w; (void)i; (void)c; }
void fw_widget_set_bg(void *w, uint32_t i, uint32_t c) { (void)w; (void)i; (void)c; }
void fw_widget_show(void *w, uint32_t s) { (void)w; (void)s; }

/* Include real headers (with host RAM addresses) */
#include "z52_fs.h"
#include "z52_loader_api.h"
#include "z52_loader.h"
#include "z52_fwver.h"

/* Replicate exact sd_mount_state & strong getter from z52_loader.c on host x86_64/AArch64 */
void z52_loader_sd_mount_trampoline(void *mount_obj, uint32_t new_state) {
    z52_loader_ram_t *ram = (z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
    uint32_t slot = mount_obj ? *(const volatile uint32_t *)mount_obj : 2u;
    if (slot < 2u && new_state != 4u) {
        uint32_t g = __atomic_load_n(&ram->mount_gen[slot], __ATOMIC_RELAXED);
        if ((g & 1u) != 0u) {
            uint32_t next_even = (g + 1u == 0u) ? 2u : (g + 1u);
            __atomic_store_n(&ram->mount_gen[slot], next_even, __ATOMIC_RELEASE);
            ram->mounted_mask &= ~(1u << slot);
        }
    }
    fw_sd_mount_set_state(mount_obj, new_state);
    if (slot < 2u && new_state == 4u) {
        uint32_t g = __atomic_load_n(&ram->mount_gen[slot], __ATOMIC_RELAXED);
        if ((g & 1u) == 0u) {
            __atomic_store_n(&ram->mount_gen[slot], g + 1u, __ATOMIC_RELEASE);
            ram->mounted_mask |= (1u << slot);
        }
    }
}
uint32_t z52_loader_get_mount_gen(uint32_t slot) {
    if (slot >= 2u) return 0u;
    return __atomic_load_n(&((z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA)->mount_gen[slot], __ATOMIC_ACQUIRE);
}

int main(void) {
    memset(g_state_ram, 0, sizeof(g_state_ram));
    z52_loader_ram_t *ram = (z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;

    /* 1. Single & dual card mount_gen odd/even transitions */
    uint32_t objA = 0u, objB = 1u, objBad = 2u;
    assert(z52_fs_mount_gen('A') == 0u && z52_fs_mount_gen('B') == 0u);
    z52_loader_sd_mount_trampoline(&objBad, 4u); /* ignored */
    assert(ram->mounted_mask == 0u);

    z52_loader_sd_mount_trampoline(&objA, 2u); /* mounting -> still 0 */
    assert(z52_fs_mount_gen('A') == 0u && g_mount_obj_state[0] == 2u);
    z52_loader_sd_mount_trampoline(&objA, 4u); /* online -> 1 */
    assert(z52_fs_mount_gen('A') == 1u && ram->mounted_mask == 1u);
    z52_loader_sd_mount_trampoline(&objA, 4u); /* idempotent while online */
    assert(z52_fs_mount_gen('A') == 1u);

    z52_loader_sd_mount_trampoline(&objB, 4u); /* dual-card async mount B -> 1 */
    assert(z52_fs_mount_gen('B') == 1u && ram->mounted_mask == 3u);

    z52_loader_sd_mount_trampoline(&objA, 0u); /* unmount A -> 2 (even), B unchanged */
    assert(z52_fs_mount_gen('A') == 2u && z52_fs_mount_gen('B') == 1u && ram->mounted_mask == 2u);
    z52_loader_sd_mount_trampoline(&objA, 4u); /* same-slot hot-swap A -> 3 (strictly new odd!) */
    assert(z52_fs_mount_gen('A') == 3u && ram->mounted_mask == 3u);

    /* Wraparound safety: 0xFFFFFFFF -> unmount -> 2 -> remount -> 3 */
    ram->mount_gen[0] = 0xFFFFFFFFu;
    z52_loader_sd_mount_trampoline(&objA, 0u);
    assert(z52_fs_mount_gen('A') == 2u);
    z52_loader_sd_mount_trampoline(&objA, 4u);
    assert(z52_fs_mount_gen('A') == 3u);

    /* 2. Anti-QSD usurpation & anti-cross-card explicit drive prefix */
    g_sd_init_done[0] = 1u; g_sd_mounted[0] = 1u; g_a_has_cfg = 0;
    g_sd_init_done[1] = 1u; g_sd_mounted[1] = 1u; g_b_has_cfg = 1;
    /* Populate QSD1 with a matching file to verify explicit A:/B: never get usurped by QSD1 */
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    mb->magic = Z52_QEMU_SD_MAGIC;
    mb->flags = Z52_QEMU_SD_FLAG_READY;
    mb->payload_size = 4u;
    mb->payload_va = 0ULL;
    strcpy((char *)mb->rel_path, "Z52\\CFG0.BIN");
    memcpy((void *)(g_qsd_mb + 64), "QQQQ", 4u);

    assert(z52_fs_exists("Q:\\Z52\\CFG0.BIN") == 1);
    assert(z52_fs_exists("A:\\Z52\\CFG0.BIN") == 0); /* NOT usurped by QSD1 or B! */
    assert(z52_fs_exists("B:\\Z52\\CFG0.BIN") == 1);
    uint32_t sz = 0u, got = 0u;
    char buf[8] = {0}, out_drv = 0;
    assert(z52_fs_stat_size("A:\\Z52\\CFG0.BIN", &sz) != Z52_FS_OK);
    assert(z52_fs_stat_size("B:\\Z52\\CFG0.BIN", &sz) == Z52_FS_OK && sz == 4u);
    assert(z52_fs_read_file("B:\\Z52\\CFG0.BIN", buf, sizeof(buf), &got, &out_drv) == Z52_FS_OK);
    assert(got == 4u && out_drv == 'B' && memcmp(buf, "BBBB", 4u) == 0);
    assert(z52_fs_read_file("A:\\Z52\\CFG0.BIN", buf, sizeof(buf), &got, &out_drv) != Z52_FS_OK);

    /* 3. Strict (drive, expected_gen) read & write checks */
    uint32_t genB = z52_fs_mount_gen('B');
    assert(genB == 1u);
    assert(z52_fs_read_file_gen('B', genB + 2u, "Z52\\CFG0.BIN", buf, sizeof(buf), &got) == Z52_FS_ERR_STALE_MOUNT);
    assert(z52_fs_read_file_gen('B', 2u, "Z52\\CFG0.BIN", buf, sizeof(buf), &got) == Z52_FS_ERR_STALE_MOUNT);
    assert(z52_fs_read_file_gen('B', genB, "Z52\\CFG0.BIN", buf, sizeof(buf), &got) == Z52_FS_OK);
    assert(memcmp(buf, "BBBB", 4u) == 0);

    /* Mid-read card yank detected via post-read mount_gen recheck */
    g_mid_read_bump_slot = 1u;
    assert(z52_fs_read_file_gen('B', genB, "Z52\\CFG0.BIN", buf, sizeof(buf), &got) == Z52_FS_ERR_STALE_MOUNT);
    assert(got == 0u);
    assert(z52_fs_mount_gen('B') == 2u);

    /* Remount B (gen=3), test recording-active write block & strict write */
    z52_loader_sd_mount_trampoline(&objB, 4u);
    genB = z52_fs_mount_gen('B');
    assert(genB == 3u);
    g_rec_state = 2u;
    assert(z52_fs_write_file_gen('B', genB, "Z52\\CFG0.BIN", "TEST", 4u) == Z52_FS_ERR_STALE_MOUNT);
    g_rec_state = 0u;
    assert(z52_fs_write_file_gen('B', genB, "Z52\\CFG0.BIN", "LONGER_CFG", 10u) == Z52_FS_OK);
    assert(g_last_open_flags == FW_FS_O_REPLACE && g_b_file_len == 10u);
    assert(z52_fs_write_file_gen('B', genB, "Z52\\CFG0.BIN", "HI", 2u) == Z52_FS_OK);
    assert(g_b_file_len == 2u && memcmp(g_b_file_buf, "HI", 2u) == 0);
    assert(strcmp(g_last_write_path, "B:\\Z52\\CFG0.BIN") == 0);
    assert(z52_fs_write_file_gen('B', genB, "A:\\Z52\\CFG0.BIN", "TEST", 4u) == Z52_FS_ERR_ARG);

    /* mkdir / mkdir_p conflict & unmounted guard */
    assert(z52_fs_mkdir("A:\\Z52", 'Q') == Z52_FS_ERR_ARG);
    g_sd_mounted[0] = 0u;
    assert(z52_fs_mkdir("Z52", 'A') == Z52_FS_ERR_NOT_MOUNTED);
    assert(z52_fs_mkdir_p("A:\\Z52\\LIB", 'A') == Z52_FS_ERR_NOT_MOUNTED);
    g_sd_mounted[0] = 1u;

    /* 4. Version page 0x2ED [DBG] badge check */
    uint8_t fake_win[64] = {0};
    ram->st.magic = Z52_LOADER_MAGIC;
    ram->st.abi_version = 3u;
    ram->st.loaded = 1u;
    ram->st.tick_count = 8u;
    ram->st.hook_count = 81u;
    ram->st.profile = Z52_LOADER_PROFILE_RELEASE;
    z52_fwver_entry(fake_win);
    assert(strcmp(g_last_fwver_text, "Loader v3 + Patch OK (8T/81H)") == 0);

    ram->st.profile = Z52_LOADER_PROFILE_DEBUG;
    z52_fwver_entry(fake_win);
    assert(strcmp(g_last_fwver_text, "Loader v3 [DBG] OK (8T/81H)") == 0);

    printf("V3_HOST_SERVICES_OK\n");
    return 0;
}
""",
                encoding="utf-8",
            )
            run = compile_and_run_host_c(
                self,
                [
                    ROOT / "runtime" / "services" / "z52_fs.c",
                    ROOT / "runtime" / "core" / "z52_fwver.c",
                    harness_c,
                ],
                include_dirs=[mock_dir],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-include", str(mock_dir / "fw_api.h")),
                work_dir=td_p,
                include_fw=False,
                compiler=cc,
                exe_name="host_test",
            )
            self.assertIn("V3_HOST_SERVICES_OK", run.stdout)

    @unittest.skipUnless(
        STOCK_MAIN_BI.is_file() and shutil.which("clang"),
        "stock MAIN and clang required for release/debug profile CLI tests",
    )
    def test_cli_release_and_debug_profiles_distinct_ids_and_mutual_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            ld_rel, ld_dbg = td_p / "ld_rel", td_p / "ld_dbg"
            sd_rel, sd_dbg = td_p / "sd_rel", td_p / "sd_dbg"

            def _build_profile(prof: str, ld_fallback: Path, sd_dir: Path) -> Path:
                ld_dir = get_cached_loader_dir(prof, ld_fallback)
                r2 = subprocess.run(
                    [
                        sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--profile", prof,
                        "--features", "log",
                        "--loader-manifest", str(ld_dir / "loader_manifest.json"),
                        "--out-dir", str(sd_dir),
                    ],
                    capture_output=True, text=True,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
                return ld_dir

            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_rel = pool.submit(_build_profile, "release", ld_rel, sd_rel)
                f_dbg = pool.submit(_build_profile, "debug", ld_dbg, sd_dbg)
                ld_rel = f_rel.result()
                ld_dbg = f_dbg.result()

            m_rel = json.loads((ld_rel / "loader_manifest.json").read_text(encoding="utf-8"))
            m_dbg = json.loads((ld_dbg / "loader_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(m_rel["profile"], "release")
            self.assertEqual(m_dbg["profile"], "debug")
            self.assertNotEqual(m_rel["loader_id"], m_dbg["loader_id"])

            # Release build strictly refuses debug loader manifest
            r_bad = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--profile", "release",
                    "--features", "log",
                    "--loader-manifest", str(ld_dbg / "loader_manifest.json"),
                    "--out-dir", str(td_p / "bad_out"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertFalse((td_p / "bad_out").exists())

            # Release WL.PATCH fails pairing against debug loader manifest (and vice versa)
            with self.assertRaisesRegex(ValueError, "loader_id mismatch"):
                from z52patch.manifest import verify_wl_patch_against_manifest

                verify_wl_patch_against_manifest(
                    (sd_rel / "Z52" / "WL.PATCH").read_bytes(),
                    verify_loader_manifest(ld_dbg / "loader_manifest.json"),
                )


@unittest.skipUnless(_HAS_UNICORN and shutil.which("clang"), "Unicorn and clang required")
class TestLoaderV3NestedAndMountGenUnicorn(unittest.TestCase):
    """Unicorn AArch64 tests for nested single-entry hook dispatch & real z52_loader_sd_mount_trampoline + lazy init."""

    STACK_BASE = 0x0A16700000
    STACK_TOP = 0x0A16708000

    def test_unicorn_nested_call_trampoline_and_sd_mount_before_loader_init(self) -> None:
        test_ram = 0x0A16600000
        mount_obj_va = test_ram + 0x100
        with tempfile.TemporaryDirectory() as td:
            td_p = prepare_target_gen_dir(Path(td))
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            tramps_c = generate_loader_tramps_source(td_p / "z52_loader_tramps_gen.c")
            stubs_c = td_p / "stubs.c"
            stubs_c.write_text(
                f"""
#include "z52_loader.h"
#include "z52_fs.h"
#include "z52_persist.h"
#include "z52_osd.h"

int z52_fs_is_mounted(void) {{ return 1; }}
uint32_t z52_fs_mount_gen(char d) {{ return (d == 'A') ? z52_loader_get_mount_gen(0u) : (d == 'B') ? z52_loader_get_mount_gen(1u) : 0u; }}
int z52_fs_exists(const char *p) {{ (void)p; return 0; }}
int z52_fs_exists_on_drive(char d, const char *p) {{ (void)d;(void)p; return 0; }}
int32_t z52_fs_read_file(const char *p, void *d, uint32_t m, uint32_t *o, char *dr) {{ (void)p;(void)d;(void)m;(void)o;(void)dr; return -1; }}
int32_t z52_fs_read_file_gen(char d, uint32_t g, const char *p, void *dst, uint32_t m, uint32_t *o) {{ (void)d;(void)g;(void)p;(void)dst;(void)m;(void)o; return -1; }}
int32_t z52_fs_write_file(const char *p, const void *s, uint32_t l, char d) {{ (void)p;(void)s;(void)l;(void)d; return 0; }}
int32_t z52_fs_write_file_gen(char d, uint32_t g, const char *p, const void *s, uint32_t l) {{ (void)d;(void)g;(void)p;(void)s;(void)l; return 0; }}
void z52_fs_dcache_clean(const void *b, uint32_t l) {{ (void)b;(void)l; }}
void z52_fs_dcache_inv(void *b, uint32_t l) {{ (void)b;(void)l; }}
uint32_t z52_persist_get_field(uint32_t s, uint32_t m, uint32_t d) {{ (void)s;(void)m; return d; }}
void z52_persist_set_field(uint32_t s, uint32_t m, uint32_t v) {{ (void)s;(void)m;(void)v; }}
int z52_osd_acquire(z52_osd_surface_t *o, uint32_t w, uint32_t h) {{ (void)o;(void)w;(void)h; return 0; }}
void z52_osd_fill_box(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h, z52_yuva_t f, z52_yuva_t b) {{ (void)s;(void)x;(void)y;(void)w;(void)h;(void)f;(void)b; }}
void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {{ (void)s;(void)x;(void)y;(void)w;(void)h; }}
void z52_osd_draw_text_2x(const z52_osd_surface_t *s, uint32_t x, uint32_t y, const char *t, z52_yuva_t c) {{ (void)s;(void)x;(void)y;(void)t;(void)c; }}

/* Nested hook test: slot 0 before -> calls slot 1 trampoline -> returns -> slot 0 after */
void nested_inner_before(uint64_t *regs) {{
    volatile uint64_t *log = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
    log[0] = (log[0] << 4) | 2ULL;
    regs[0] += 10ULL;
}}
void nested_outer_before(uint64_t *regs) {{
    volatile uint64_t *log = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
    log[0] = (log[0] << 4) | 1ULL;
    uint64_t (*inner_tramp)(uint64_t) = (uint64_t (*)(uint64_t))(uintptr_t)z52_tramp_jpeg_kick_1;
    uint64_t inner_ret = inner_tramp(regs[0]);
    regs[0] = inner_ret + 100ULL;
}}
void nested_outer_after(uint64_t *regs) {{
    volatile uint64_t *log = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
    log[0] = (log[0] << 4) | 4ULL;
    regs[0] += 1000ULL;
}}
""",
                encoding="utf-8",
            )
            # Fake fw_jpeg_kick & fw_sd_mount_set_state in a tiny mapped ROM stub region
            fake_jpeg_va = 0x40C0D800
            fake_mount_va = 0x4088C364
            ext_syms = dict(FW_FUNCS)
            blob, syms, _ = compile_and_link(
                [ROOT / "runtime" / "core" / "z52_loader.c", tramps_c, stubs_c],
                CAVE_CODE_START,
                WL_LOAD_VA,
                external_symbols=ext_syms,
                include_dirs=[td_p, *RUNTIME_INCLUDE_DIRS, FW_DIR],
                extra_flags=["-DZ52_LOADER_ID_VALUE=0x12345678u"],
            )

        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        mu.reg_write(uc_arm64.UC_ARM64_REG_CPACR_EL1, 3 << 20)
        mu.mem_map(CAVE_CODE_START, WL_LOAD_VA - CAVE_CODE_START)
        mu.mem_write(CAVE_CODE_START, blob)
        mu.mem_map(self.STACK_BASE, 0x10000)
        mu.mem_map(STATE_RAM_VA, 0x10000)
        mu.mem_map(test_ram, 0x10000)
        # Map stock callee pages: fw_jpeg_kick (`add x0, x0, #1; ret`) & fw_sd_mount_set_state (`str w1, [x0, #0x3c]; ret`)
        mu.mem_map(fake_jpeg_va & ~0xFFF, 0x2000)
        mu.mem_write(fake_jpeg_va, struct.pack("<II", 0x91000400, 0xD65F03C0))  # add x0, x0, #1; ret
        mu.mem_map(fake_mount_va & ~0xFFF, 0x2000)
        mu.mem_write(fake_mount_va, struct.pack("<II", 0xB9003C01, 0xD65F03C0))  # str w1, [x0, #0x3c]; ret

        sentinel_lr = WL_LOAD_VA - 0x10

        def call_fn(fn_va: int, *args: int) -> int:
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, self.STACK_TOP)
            mu.reg_write(uc_arm64.UC_ARM64_REG_X30, sentinel_lr)
            for idx, a in enumerate(args):
                mu.reg_write(getattr(uc_arm64, f"UC_ARM64_REG_X{idx}"), a)
            mu.emu_start(fn_va, sentinel_lr, count=50000)
            return mu.reg_read(uc_arm64.UC_ARM64_REG_X0)

        # 1. sd_mount_state runs BEFORE z52_loader_tick (lazy loader_init_ram_if_needed must preserve mount_gen!)
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        mu.mem_write(mount_obj_va, struct.pack("<I", 0) + bytes(0x40))  # slot 0 ('A')
        call_fn(syms["z52_loader_sd_mount_trampoline"], mount_obj_va, 4)
        self.assertEqual(struct.unpack("<I", mu.mem_read(mount_obj_va + 0x3C, 4))[0], 4)
        self.assertEqual(call_fn(syms["z52_loader_get_mount_gen"], 0), 1)

        # Trigger lazy loader_init_ram_if_needed via z52_loader_tick() -> mount_gen[0] MUST remain 1!
        call_fn(syms["z52_loader_tick"])
        self.assertEqual(call_fn(syms["z52_loader_get_mount_gen"], 0), 1)
        self.assertEqual(struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x98C, 4))[0], 1)  # mounted_mask

        # Unmount -> 2, remount -> 3
        call_fn(syms["z52_loader_sd_mount_trampoline"], mount_obj_va, 0)
        self.assertEqual(call_fn(syms["z52_loader_get_mount_gen"], 0), 2)
        call_fn(syms["z52_loader_sd_mount_trampoline"], mount_obj_va, 4)
        self.assertEqual(call_fn(syms["z52_loader_get_mount_gen"], 0), 3)

        # 2. Nested single-entry hook dispatch across slot 0 -> slot 1 -> slot 0 after
        mu.mem_write(test_ram, bytes(64))
        self.assertEqual(call_fn(syms["z52_loader_register_hook"], 0, 0, syms["nested_outer_before"]), 0)
        self.assertEqual(call_fn(syms["z52_loader_register_hook"], 0, 1, syms["nested_outer_after"]), 0)
        self.assertEqual(call_fn(syms["z52_loader_register_hook"], 1, 0, syms["nested_inner_before"]), 0)
        # Flip st.loaded = 1
        mu.mem_write(LOADER_RAM_VA + 8, struct.pack("<I", 1))
        # Input x0=5 -> outer_before calls slot1(5) -> inner_before(+10=15) -> fw_jpeg_kick(+1=16)
        # -> outer_before(+100=116) -> fw_jpeg_kick(+1=117) -> outer_after(+1000=1117)!
        ret = call_fn(syms["z52_tramp_jpeg_kick_0"], 5)
        self.assertEqual(ret, 1117)
        order = struct.unpack("<Q", mu.mem_read(test_ram, 8))[0]
        self.assertEqual(order, 0x124)


if __name__ == "__main__":
    unittest.main()

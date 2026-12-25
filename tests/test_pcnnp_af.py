"""Host unit tests for PCNNP AI Subject Detection AF feature."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from features.photo.pcnnp_af.feature import PcnnpAfFeature
from firmware.z52_c120.settings_catalog import SNOR_KEY_LAYOUT
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.image import ROOT
from z52patch.plan import plan_build
from z52patch.settings_gen import generate_settings_header
from z52patch.slots import slots_for_profile

FW_DIR = ROOT / "firmware" / "z52_c120"
FEAT_DIR = ROOT / "features" / "photo" / "pcnnp_af"


class TestPcnnpAfFeature(unittest.TestCase):
    def test_metadata_and_hooks(self) -> None:
        feat = PcnnpAfFeature()
        self.assertEqual(feat.name, "pcnnp_af")
        self.assertEqual(feat.domain, "photo")
        self.assertTrue(feat.debug_only)
        self.assertEqual(feat.ram_bytes, 512)
        self.assertEqual(len(feat.settings()), 1)
        self.assertEqual(feat.settings()[0].key, "pcnnp_af.mode")
        self.assertEqual(feat.settings()[0].key_id, 0x0A01)
        snor_slot = SNOR_KEY_LAYOUT["pcnnp_af.mode"]
        self.assertEqual((snor_slot["word"], snor_slot["shift"], snor_slot["mask"]), (2, 3, 0x3))
        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].target, "photo")
        self.assertEqual(len(feat.hooks()), 6)  # 2x2 pcnnp_load + 2 xm6_elf_load

    def test_release_loader_zero_drift_and_debug_gating(self) -> None:
        rel_ids = {s.id for s in slots_for_profile("release")}
        dbg_ids = {s.id for s in slots_for_profile("debug")}
        for sid in (78, 79):
            self.assertNotIn(sid, rel_ids)
            self.assertIn(sid, dbg_ids)
        with self.assertRaisesRegex(ValueError, "Release build rejects debug_only feature"):
            plan_build(["gate", "pcnnp_af"], mode="static", profile="release")

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro(self) -> None:
        plan = plan_build(["gate", "pcnnp_af"], mode="dynamic", profile="debug")
        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)
            generate_settings_header(plan.settings, gen_dir / "z52_settings_gen.h")
            assert_aarch64_pure_ro(
                self,
                [FEAT_DIR / "pcnnp_af.c"],
                include_dirs=[FW_DIR, FEAT_DIR, gen_dir, *RUNTIME_INCLUDE_DIRS],
                ram_slots={"pcnnp_af": (0x0A165F9400, 512)},
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_host_c_pcnnp_validator_xm6_and_engine_b_fixes(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t  g_state_mem[512] __attribute__((aligned(64)));
static uint8_t  g_xm6_dram[0x20000] __attribute__((aligned(64)));
static uint8_t  g_mmu_tbl[0x61 * 0x18];
static uint32_t g_persist_val = 0u;
static uint32_t g_dcache_cleans = 0u;

/* Engine B mocks: 256 KiB slot 0 (valid) + 256 KiB slot 1 (partial-read rollback) */
#define MOCK_SLOT_CAP 0x40000u
static uint8_t  g_rom_slot0[MOCK_SLOT_CAP];
static uint8_t  g_rom_slot1[MOCK_SLOT_CAP];
static uint8_t  g_sd_slot0[MOCK_SLOT_CAP];
static uint8_t  g_sd_slot1[MOCK_SLOT_CAP];
static uint8_t  g_npu_pool[0x2000 + MOCK_SLOT_CAP * 2u];
static uint8_t  g_npu_cfg[0x100];
static uint64_t g_npu_base_ptr;
static uint64_t g_npu_cfg_ptr;
static uint8_t  g_pcnnp_tbl[10 * 0x18];
static uint32_t g_dma_ch_tbl[4] = {0x1C0u, 0x1C1u, 0x1C7u, 0x1C3u}; /* [2] - 0x1BF == 8 */
static uint64_t g_dma_ch_tbl_ptr;

static uint32_t g_fs_open_calls = 0u;
static uint32_t g_fs_read_file_calls = 0u;
static uint32_t g_dma_calls = 0u;
static uint32_t g_last_dma_ch = 0xFFFFFFFFu;
static uint64_t g_last_dma_dst = 0ULL;
static uint64_t g_last_dma_src = 0ULL;
static uint32_t g_last_dma_len = 0u;
static int      g_slot1_fail_full_read = 0;

#define Z52_RAM_PCNNP_AF_VA         ((uint64_t)(uintptr_t)g_state_mem)
#define Z52_RAM_PCNNP_AF_SIZE       512u
#define FW_PCNNP_TABLE_VA           ((uint64_t)(uintptr_t)g_pcnnp_tbl)
#define FW_PCNNP_TABLE_STRIDE       0x18u
#define FW_PCNNP_STATUS_VA          0ULL
#define FW_PCNNP_STATUS_STRIDE      0x14u
#define FW_PCNNP_SLOT_COUNT         10u
#define FW_PCNNP_NPU_BASE_PTR_VA    ((uint64_t)(uintptr_t)&g_npu_base_ptr)
#define FW_PCNNP_NPU_CFG_PTR_VA     ((uint64_t)(uintptr_t)&g_npu_cfg_ptr)
#define FW_PCNNP_DMA_CH_TBL_PTR_VA  ((uint64_t)(uintptr_t)&g_dma_ch_tbl_ptr)
#define FW_PCNNP_DMA_CH_INDEX       2u
#define FW_PCNNP_DMA_CH_BIAS        0x1BFu
#define FW_PCNNP_MAGIC_LO           0x4E4E4350u
#define FW_PCNNP_MAGIC_HI           0x00000050u
#define FW_PCNNP_HDR_SIZE           0x48u
#define FW_PCNNP_VERSION            0x0201u

#define FW_XM6_ELF_AI_ROM_VA        0x417998E0ULL
#define FW_XM6_MMU_TBL_VA           ((uint64_t)(uintptr_t)g_mmu_tbl)
#define FW_XM6_MMU_SLOT_EXT         0x60u
#define FW_XM6_MMU_ENTRY_STRIDE     0x18u
#define FW_XM6_DRAM_WIN_LO          ((uint64_t)(uintptr_t)g_xm6_dram)
#define FW_XM6_DRAM_WIN_HI          ((uint64_t)(uintptr_t)(g_xm6_dram + sizeof(g_xm6_dram)))

#define FW_XM6_ANIMAL_EFF_TH_VA     0x421F17A8u
#define FW_XM6_ANIMAL_EFF_TH_CNT    10u
#define FW_XM6_ANIMAL_REF_TH_VA     0x421F17BCu
#define FW_XM6_ANIMAL_REF_TH_CNT    10u
#define FW_XM6_ANIMAL_THRESH_VA     0x421F17D0u
#define FW_XM6_ANIMAL_THRESH_CNT    3u
#define FW_XM6_VEHICLE_EFF_TH_VA    0x421FD388u
#define FW_XM6_VEHICLE_EFF_TH_CNT   8u
#define FW_XM6_VEHICLE_REF_TH_VA    0x421FD398u
#define FW_XM6_VEHICLE_REF_TH_CNT   8u
#define FW_XM6_VEHICLE_THRESH_VA    0x421FD3A8u
#define FW_XM6_VEHICLE_THRESH_CNT   3u

#define Z52_PCNNP_ADDRS_H
#define Z52_RAM_SLOTS_H
#define Z52_MEM_H
#define Z52_GATE_H
#define Z52_SETTINGS_H
#define Z52_FS_H
#define FW_API_H
#define Z52_PCNNP_HOST_NO_QSD

#define Z52_FEAT_PCNNP_AF           (1u << 15)
#define Z52_SETTING_STATUS_VALID    1
#define Z52_FS_OPEN_READ            0x000u
#define Z52_FS_ATTR_NONE            0x00u
#define Z52_FS_OK                   0
#define Z52_FS_ERR_ARG              (-1)
#define Z52_FS_ERR_OPEN             (-3)
#define Z52_FS_ERR_TOO_LARGE        (-5)

static uint64_t z52_mem_to_pa(uint64_t va, uint64_t len) { (void)len; return va ? va : 0ULL; }
static int z52_feature_enabled(uint32_t bit) { (void)bit; return 1; }
static void z52_gate_arm_from_menu(void) {}
static int z52_setting_read_pcnnp_af_mode(uint32_t *out) { *out = g_persist_val; return 1; }
static int z52_setting_set_pcnnp_af_mode(uint32_t v) { g_persist_val = v; return 1; }
static void z52_fs_dcache_clean(const void *p, uint32_t n) { (void)p; (void)n; g_dcache_cleans++; }
static void z52_fs_dcache_inv(void *p, uint32_t n) { (void)p; (void)n; }
static uint32_t z52_fs_mount_gen(char drv) { return (drv == 'A') ? 1u : 0u; }

static int32_t fw_fs_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)flags; (void)attr;
    g_fs_open_calls++;
    if (strcmp(path, "A:\\Z52\\PCNNP\\SLOT00.PCN") == 0) return 10;
    if (strcmp(path, "A:\\Z52\\PCNNP\\SLOT01.PCN") == 0) return 11;
    return -1;
}
static int32_t fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out_read) {
    const uint8_t *src = (fd == 10) ? g_sd_slot0 : (fd == 11 ? g_sd_slot1 : NULL);
    if (!src) return -1;
    uint32_t take = (len < MOCK_SLOT_CAP) ? len : MOCK_SLOT_CAP;
    memcpy(buf, src, take);
    *out_read = take;
    return 0;
}
static int32_t fw_fs_close(int32_t fd) { (void)fd; return 0; }

static int32_t z52_fs_stat_size(const char *p, uint32_t *out) {
    if (strcmp(p, "Z52\\PCNNP\\SLOT00.PCN") == 0) { *out = MOCK_SLOT_CAP; return 0; }
    if (strcmp(p, "Z52\\PCNNP\\SLOT01.PCN") == 0) { *out = MOCK_SLOT_CAP; return 0; }
    return -1;
}
static int32_t z52_fs_read_file(const char *p, void *b, uint32_t n, uint32_t *out, char *drv) {
    g_fs_read_file_calls++;
    /* Enforce real z52_fs_read_file semantics: reject if file_sz > max_len! */
    if (MOCK_SLOT_CAP > n) return Z52_FS_ERR_TOO_LARGE;
    if (strcmp(p, "Z52\\PCNNP\\SLOT00.PCN") == 0) {
        memcpy(b, g_sd_slot0, MOCK_SLOT_CAP);
        *out = MOCK_SLOT_CAP;
        if (drv) *drv = 'A';
        return 0;
    }
    if (strcmp(p, "Z52\\PCNNP\\SLOT01.PCN") == 0) {
        if (g_slot1_fail_full_read) return -6;
        memcpy(b, g_sd_slot1, MOCK_SLOT_CAP);
        *out = MOCK_SLOT_CAP;
        if (drv) *drv = 'A';
        return 0;
    }
    return -3;
}
void fw_pcnnp_dma(uint32_t ch, uint64_t dst, uint64_t src, uint32_t len) {
    g_dma_calls++;
    g_last_dma_ch  = ch;
    g_last_dma_dst = dst;
    g_last_dma_src = src;
    g_last_dma_len = len;
    memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, len);
}
void fw_pcnnp_dcache_clean(uint64_t va, uint32_t len) { (void)va; (void)len; g_dcache_cleans++; }

#include "pcnnp_af.c"

static void build_pcnnp_hdr(uint8_t *buf, uint32_t work_sz, uint32_t hdr_end, uint32_t tot_sz) {
    memset(buf, 0, 256);
    memcpy(buf, "PCNNP\0\0\0", 8);
    *(uint32_t *)(buf + 0x08) = 0x48u;
    *(uint32_t *)(buf + 0x0C) = 1u;
    *(uint32_t *)(buf + 0x10) = 0x201u;
    *(uint32_t *)(buf + 0x14) = work_sz;
    *(uint32_t *)(buf + 0x18) = hdr_end;
    *(uint32_t *)(buf + 0x28) = tot_sz;
    *(uint32_t *)(buf + 0x40) = 1u;
    *(uint32_t *)(buf + 0x44) = 2u;
    *(uint32_t *)(buf + 0x50) = 384u;
    *(uint32_t *)(buf + 0x54) = 256u;
    *(uint32_t *)(buf + 0x58) = 3u;
    *(uint32_t *)(buf + 0x70) = 24u;
    *(uint32_t *)(buf + 0x74) = 16u;
    *(uint32_t *)(buf + 0x78) = 30u;
}

int main(void) {
    /* 1. Validate PCNNP v2.01 header checks */
    uint8_t stock_h[256], cand_h[256];
    build_pcnnp_hdr(stock_h, 0x60000u, 0xB0u, 0x11CA00u);
    build_pcnnp_hdr(cand_h,  0x60000u, 0xB0u, 0x11C000u);
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_OK);
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x130000u) == Z52_PCNNP_ERR_BAD_SIZE);
    build_pcnnp_hdr(cand_h, 0x80000u, 0xB0u, 0x11C000u);
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_WORK_OVERFLOW);
    build_pcnnp_hdr(cand_h, 0x60000u, 0xB0u, 0x11C000u);
    *(uint32_t *)(cand_h + 0x78) = 26u;
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_SHAPE_MISMATCH);
    cand_h[0] = 'X';
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_BAD_MAGIC);

    /* 2. Test CEVA-XM6 live threshold table patching & exact stock restore */
    uint8_t *ent = g_mmu_tbl + 0x60u * 0x18u;
    *(uint32_t *)(ent + 0x04) = 0x421F0000u;
    *(uint64_t *)(ent + 0x08) = (uint64_t)(uintptr_t)g_xm6_dram;
    *(uint16_t *)(ent + 0x10) = 1u;

    int16_t *a_eff = (int16_t *)(g_xm6_dram + (FW_XM6_ANIMAL_EFF_TH_VA - 0x421F0000u));
    int16_t *a_ref = (int16_t *)(g_xm6_dram + (FW_XM6_ANIMAL_REF_TH_VA - 0x421F0000u));
    uint32_t *a_th = (uint32_t *)(g_xm6_dram + (FW_XM6_ANIMAL_THRESH_VA - 0x421F0000u));
    int16_t *v_eff = (int16_t *)(g_xm6_dram + (FW_XM6_VEHICLE_EFF_TH_VA - 0x421F0000u));
    int16_t *v_ref = (int16_t *)(g_xm6_dram + (FW_XM6_VEHICLE_REF_TH_VA - 0x421F0000u));
    uint32_t *v_th = (uint32_t *)(g_xm6_dram + (FW_XM6_VEHICLE_THRESH_VA - 0x421F0000u));

    const int16_t stock_a_eff[10] = {941, 941, 801, 801, 801, 801, 941, 941, 801, 801};
    memcpy(a_eff, stock_a_eff, sizeof(stock_a_eff));
    for (int i = 0; i < 10; i++) a_ref[i] = 300;
    a_th[0] = F32_0_30; a_th[1] = F32_0_50; a_th[2] = F32_0_80;
    for (int i = 0; i < 8; i++) { v_eff[i] = 981; v_ref[i] = 300; }
    v_th[0] = F32_0_30; v_th[1] = F32_0_50; v_th[2] = F32_0_80;

    z52_pcnnp_init();
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_HIGH_SENS);
    uint64_t regs[8] = {FW_XM6_ELF_AI_ROM_VA, 0, 0, 0, 0, 0, 0, 0};
    z52_pcnnp_xm6_elf_before(regs);
    z52_pcnnp_xm6_elf_after(regs);
    assert(z52_pcnnp_af_state()->xm6_elf_loaded == 1u);
    assert(a_eff[0] == 820 && a_eff[2] == 680 && a_ref[0] == 220);
    assert(a_th[0] == F32_0_20 && a_th[1] == F32_0_35 && a_th[2] == F32_0_65);
    assert(v_eff[0] == 850 && v_ref[0] == 220 && v_th[0] == F32_0_20);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STRICT);
    z52_pcnnp_tick();
    assert(a_eff[0] == 965 && a_eff[2] == 860 && a_ref[0] == 360);
    assert(a_th[0] == F32_0_38 && v_eff[0] == 995);

    /* 3. Engine B fixes: 256 KiB prefix read, runtime DMA channel, sync pcnnp_load_after, Mode 3->0 restore */
    g_npu_base_ptr   = (uint64_t)(uintptr_t)g_npu_pool;
    g_npu_cfg_ptr    = (uint64_t)(uintptr_t)g_npu_cfg;
    g_dma_ch_tbl_ptr = (uint64_t)(uintptr_t)g_dma_ch_tbl;
    *(uint32_t *)(g_npu_cfg + 0x80) = 0x1000u;

    build_pcnnp_hdr(g_rom_slot0, 0x60000u, 0xB0u, MOCK_SLOT_CAP);
    build_pcnnp_hdr(g_rom_slot1, 0x60000u, 0xB0u, MOCK_SLOT_CAP);
    build_pcnnp_hdr(g_sd_slot0,  0x60000u, 0xB0u, MOCK_SLOT_CAP);
    build_pcnnp_hdr(g_sd_slot1,  0x60000u, 0xB0u, MOCK_SLOT_CAP);
    g_rom_slot0[0x1000] = 0x11u; g_sd_slot0[0x1000] = 0xA5u;
    g_rom_slot1[0x1000] = 0x22u; g_sd_slot1[0x1000] = 0x5Au;

    /* Populate PCNNP descriptor table for slots 0 & 1 */
    *(uint64_t *)(g_pcnnp_tbl + 0x00) = (uint64_t)(uintptr_t)g_rom_slot0;
    *(uint64_t *)(g_pcnnp_tbl + 0x08) = (uint64_t)(uintptr_t)(g_rom_slot0 + MOCK_SLOT_CAP);
    *(uint32_t *)(g_pcnnp_tbl + 0x10) = MOCK_SLOT_CAP;
    *(uint64_t *)(g_pcnnp_tbl + 0x18) = (uint64_t)(uintptr_t)g_rom_slot1;
    *(uint64_t *)(g_pcnnp_tbl + 0x20) = (uint64_t)(uintptr_t)(g_rom_slot1 + MOCK_SLOT_CAP);
    *(uint32_t *)(g_pcnnp_tbl + 0x28) = MOCK_SLOT_CAP;

    /* Mode 3 selected -> tick() MUST NOT touch NPU DRAM or open SD files */
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_HIGH_SENS);
    z52_pcnnp_tick();
    assert(g_fs_open_calls == 0u && g_fs_read_file_calls == 0u);
    assert(z52_pcnnp_af_state()->sd_loaded_mask == 0u);

    /* Synchronous pcnnp_load_after(): Slot 0 succeeds (256 KiB via prefix read!),
     * Slot 1 fails full read -> rolls back via runtime DMA channel 8 (NOT hardcoded 2!) */
    g_slot1_fail_full_read = 1;
    g_npu_pool[0x1000 + MOCK_SLOT_CAP + 0x1000] = 0xFFu;
    z52_pcnnp_load_before(regs);
    z52_pcnnp_load_after(regs);
    assert(g_fs_open_calls == 2u); /* Both slots used open/read/close prefix reader */
    assert(z52_pcnnp_af_state()->sd_loaded_mask == (1u << 0));
    assert(z52_pcnnp_af_state()->sd_reject_mask == (1u << 1));
    assert(z52_pcnnp_af_state()->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(g_npu_pool[0x1000 + 0x1000] == 0xA5u); /* Slot 0 SD blob loaded */
    assert(g_dma_calls == 1u && g_last_dma_ch == 8u); /* 0x1C7 - 0x1BF == 8 */
    assert(g_npu_pool[0x1000 + MOCK_SLOT_CAP + 0x1000] == 0x22u); /* Slot 1 rolled back to ROM */

    /* Mode 3 -> Mode 0: XM6 reverts immediately, NPU DRAM untouched in tick, sd_restore_pending=1 */
    uint32_t opens_before = g_fs_open_calls;
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();
    assert(memcmp(a_eff, stock_a_eff, sizeof(stock_a_eff)) == 0);
    assert(a_ref[0] == 300 && a_th[0] == F32_0_30 && v_eff[0] == 981 && v_th[2] == F32_0_80);
    assert(g_fs_open_calls == opens_before);
    assert(z52_pcnnp_af_state()->sd_restore_pending == 1u);

    /* Next stock pcnnp_load_after() clears sd_loaded_mask & sd_restore_pending cleanly */
    z52_pcnnp_load_after(regs);
    assert(z52_pcnnp_af_state()->sd_loaded_mask == 0u);
    assert(z52_pcnnp_af_state()->sd_restore_pending == 0u);
    assert(z52_pcnnp_af_state()->sd_slot_bytes[0] == 0u);
    assert(g_dcache_cleans >= 6u);

    printf("PCNNP_AF_HOST_OK\n");
    return 0;
}
"""
        res = compile_and_run_host_c(
            self,
            harness,
            include_dirs=[FEAT_DIR],
            ram_slots={"pcnnp_af": (0, 512)},
            exe_name="test_pcnnp_af",
        )
        self.assertIn("PCNNP_AF_HOST_OK", res.stdout)

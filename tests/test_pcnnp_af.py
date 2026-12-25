"""Host unit tests for PCNNP AI Subject Detection AF feature."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from features.photo.pcnnp_af.feature import PcnnpAfFeature
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.builder import RUNTIME_INCLUDE_DIRS
from z52patch.image import ROOT
from z52patch.plan import plan_build
from z52patch.settings_gen import generate_settings_header

FW_DIR = ROOT / "firmware" / "z52_c120"
FEAT_DIR = ROOT / "features" / "photo" / "pcnnp_af"


class TestPcnnpAfFeature(unittest.TestCase):
    def test_metadata_and_hooks(self) -> None:
        feat = PcnnpAfFeature()
        self.assertEqual(feat.name, "pcnnp_af")
        self.assertEqual(feat.domain, "photo")
        self.assertEqual(feat.ram_bytes, 512)
        self.assertEqual(len(feat.settings()), 1)
        self.assertEqual(feat.settings()[0].key, "pcnnp_af.mode")
        self.assertEqual(feat.settings()[0].key_id, 0x0901)
        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].target, "photo")
        self.assertEqual(len(feat.hooks()), 6)  # 2x2 pcnnp_load + 2 xm6_elf_load

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro(self) -> None:
        plan = plan_build(["gate", "pcnnp_af"], mode="dynamic")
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
    def test_host_c_pcnnp_validator_and_xm6_thresholds(self) -> None:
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

#define Z52_RAM_PCNNP_AF_VA         ((uint64_t)(uintptr_t)g_state_mem)
#define Z52_RAM_PCNNP_AF_SIZE       512u
#define FW_PCNNP_TABLE_VA           0ULL
#define FW_PCNNP_TABLE_STRIDE       0x18u
#define FW_PCNNP_STATUS_VA          0ULL
#define FW_PCNNP_STATUS_STRIDE      0x14u
#define FW_PCNNP_SLOT_COUNT         10u
#define FW_PCNNP_NPU_BASE_PTR_VA    0ULL
#define FW_PCNNP_NPU_CFG_PTR_VA     0ULL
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

#define Z52_FEAT_PCNNP_AF (1u << 14)
#define Z52_SETTING_STATUS_VALID 1

static uint64_t z52_mem_to_pa(uint64_t va, uint64_t len) { (void)len; return va ? va : 0ULL; }
static int z52_feature_enabled(uint32_t bit) { (void)bit; return 1; }
static void z52_gate_arm_from_menu(void) {}
static int z52_setting_read_pcnnp_af_mode(uint32_t *out) { *out = g_persist_val; return 1; }
static int z52_setting_set_pcnnp_af_mode(uint32_t v) { g_persist_val = v; return 1; }
static void z52_fs_dcache_clean(const void *p, uint32_t n) { (void)p; (void)n; g_dcache_cleans++; }
static uint32_t z52_fs_mount_gen(char drv) { (void)drv; return 1u; }
static int32_t z52_fs_stat_size(const char *p, uint32_t *out) { (void)p; (void)out; return -1; }
static int32_t z52_fs_read_file(const char *p, void *b, uint32_t n, uint32_t *out, char *drv) { (void)p; (void)b; (void)n; (void)out; (void)drv; return -1; }
void fw_pcnnp_dma(uint32_t ch, uint64_t dst, uint64_t src, uint32_t len) { (void)ch; (void)dst; (void)src; (void)len; }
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
    /* Sample 384x256x3 -> 24x16x30 tensor descriptor */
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

    /* Reject oversized file */
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x130000u) == Z52_PCNNP_ERR_BAD_SIZE);
    /* Reject work RAM overflow */
    build_pcnnp_hdr(cand_h, 0x80000u, 0xB0u, 0x11C000u);
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_WORK_OVERFLOW);
    /* Reject tensor shape mismatch */
    build_pcnnp_hdr(cand_h, 0x60000u, 0xB0u, 0x11C000u);
    *(uint32_t *)(cand_h + 0x78) = 26u;
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_SHAPE_MISMATCH);
    /* Reject bad magic */
    cand_h[0] = 'X';
    assert(z52_pcnnp_validate_header(stock_h, 256u, 0x120000u, cand_h, 256u, 0x11C000u) == Z52_PCNNP_ERR_BAD_MAGIC);

    /* 2. Test CEVA-XM6 live threshold table patching & exact stock restore */
    uint8_t *ent = g_mmu_tbl + 0x60u * 0x18u;
    *(uint32_t *)(ent + 0x04) = 0x421F0000u;
    *(uint64_t *)(ent + 0x08) = (uint64_t)(uintptr_t)g_xm6_dram;
    *(uint16_t *)(ent + 0x10) = 1u; /* 1 MiB */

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

    /* Switch live to Strict */
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STRICT);
    z52_pcnnp_tick();
    assert(a_eff[0] == 965 && a_eff[2] == 860 && a_ref[0] == 360);
    assert(a_th[0] == F32_0_38 && v_eff[0] == 995);

    /* Restore exact Stock */
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();
    assert(memcmp(a_eff, stock_a_eff, sizeof(stock_a_eff)) == 0);
    assert(a_ref[0] == 300 && a_th[0] == F32_0_30 && v_eff[0] == 981 && v_th[2] == F32_0_80);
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

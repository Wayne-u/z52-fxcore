"""Host and build tests for the debug-only PCNNP AF feature."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features.photo.pcnnp_af.feature import PcnnpAfFeature
from firmware.z52_c120.settings_catalog import SNOR_KEY_LAYOUT
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c, prepare_target_gen_dir
from z52patch.builder import RUNTIME_INCLUDE_DIRS, Text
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
        self.assertEqual(feat.supported_targets, ("z52_c120",))
        self.assertEqual(feat.requires, ("gate",))

        settings = feat.settings()
        self.assertEqual(len(settings), 1)

        setting = settings[0]
        self.assertEqual(setting.key, "pcnnp_af.mode")
        self.assertEqual(setting.key_id, 0x0A01)
        self.assertEqual(setting.storage, "snor")
        self.assertEqual(setting.default, 0)
        self.assertEqual(setting.min_val, 0)
        self.assertEqual(setting.max_val, 3)

        snor_slot = SNOR_KEY_LAYOUT["pcnnp_af.mode"]
        self.assertEqual(
            (snor_slot["word"], snor_slot["shift"], snor_slot["mask"]),
            (2, 3, 0x3),
        )

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].target, "photo")

        widget = items[0].widget

        self.assertEqual(len(widget.options), 4)
        self.assertEqual(len(widget.short_options), 4)

        self.assertEqual(
            tuple(widget.options),
            (
                Text("标准默认", "Stock"),
                Text("高灵敏度 (弱光/小目标)", "High-Sens (Far/LowLight)"),
                Text("减少误识别 (防误检)", "Strict (Anti-FalseLock)"),
                Text("SD 自定义模型 (标准阈值)", "SD Custom (Stock Th)"),
            ),
        )
        self.assertEqual(widget.short_options[3], Text("SD", "SD"))
        self.assertEqual(widget.setting_key, "pcnnp_af.mode")
        self.assertEqual(len(feat.hooks()), 6)

    def test_release_loader_zero_drift_and_debug_gating(self) -> None:
        rel_slots = slots_for_profile("release")
        dbg_slots = slots_for_profile("debug")

        self.assertEqual(len(rel_slots), 62)
        self.assertEqual(sum(len(s.sites) for s in rel_slots), 109)

        rel_ids = {s.id for s in rel_slots}
        dbg_ids = {s.id for s in dbg_slots}

        for sid in (78, 79):
            self.assertNotIn(sid, rel_ids)
            self.assertIn(sid, dbg_ids)

        with self.assertRaisesRegex(
            ValueError, "Release build rejects debug_only feature"
        ):
            plan_build(
                ["gate", "pcnnp_af"],
                mode="static",
                profile="release",
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro(self) -> None:
        plan = plan_build(
            ["gate", "pcnnp_af"],
            mode="dynamic",
            profile="debug",
        )

        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)

            generate_settings_header(
                plan.settings,
                gen_dir / "z52_settings_gen.h",
            )

            assert_aarch64_pure_ro(
                self,
                [FEAT_DIR / "pcnnp_af.c"],
                include_dirs=[
                    FW_DIR,
                    FEAT_DIR,
                    gen_dir,
                    *RUNTIME_INCLUDE_DIRS,
                ],
                ram_slots={"pcnnp_af": (0x0A165F9400, 512)},
            )

    def test_aarch64_civac_and_no_legacy_cache_helpers(self) -> None:
        src = FEAT_DIR / "pcnnp_af.c"
        code = src.read_text(encoding="utf-8")

        for forbidden in (
            "z52_fs_dcache_inv",
            "pcnnp_dmb_st",
            "pcnnp_cpu_slot",
            "pcnnp_dsb_sy",
            "__asm__",
        ):
            self.assertNotIn(forbidden, code)

        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang required for object inspection")

        plan = plan_build(
            ["gate", "pcnnp_af"], mode="dynamic", profile="debug"
        )

        with tempfile.TemporaryDirectory() as td:
            gen = prepare_target_gen_dir(Path(td))
            obj = gen / "pcnnp_af.o"
            generate_settings_header(
                plan.settings, gen / "z52_settings_gen.h"
            )
            (gen / "z52_ram_slots.h").write_text(
                "#pragma once\n"
                "#define Z52_RAM_PCNNP_AF_VA 0x0A165F9400ULL\n"
                "#define Z52_RAM_PCNNP_AF_SIZE 512u\n",
                encoding="utf-8",
            )

            includes = [gen, FW_DIR, FEAT_DIR, *RUNTIME_INCLUDE_DIRS]
            subprocess.run(
                [
                    clang, "--target=aarch64-none-elf",
                    "-std=c11", "-O2", "-ffreestanding", "-fno-builtin",
                    "-Wall", "-Wextra", "-Werror",
                    *(f"-I{p}" for p in includes),
                    "-c", str(src), "-o", str(obj),
                ],
                check=True,
            )

            nm = (
                shutil.which("llvm-nm-21")
                or shutil.which("llvm-nm")
                or shutil.which("nm")
            )
            if nm:
                undefined = subprocess.check_output(
                    [nm, "-u", str(obj)], text=True
                )
                self.assertNotRegex(
                    undefined, r"\b(?:z52_fs_dcache_inv|fw_dcache_inv)\b"
                )
            else:
                data = obj.read_bytes()
                for symbol in (b"z52_fs_dcache_inv", b"fw_dcache_inv"):
                    self.assertNotIn(symbol + b"\0", data)

            objdump = (
                shutil.which("llvm-objdump-21")
                or shutil.which("llvm-objdump")
            )
            if objdump:
                disasm = subprocess.check_output(
                    [objdump, "-d", str(obj)], text=True
                )
                self.assertRegex(disasm, r"\bdc\s+civac\b")

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_host_c_pcnnp_validator_xm6_and_engine_b_fixes(self) -> None:
        harness = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define ALIGNED64 __attribute__((aligned(64)))
#define ADDR(p) ((uint64_t)(uintptr_t)(p))

#define MOCK_SLOT_CAP 0x40000u
#define MOCK_SLOTS 4u
#define MOCK_HDR_END 0xB0u
#define MOCK_PADDING 10u
#define MOCK_PAYLOAD (MOCK_SLOT_CAP - MOCK_HDR_END - MOCK_PADDING)
#define MOCK_Z_SIZE (0x40u + MOCK_PAYLOAD)
#define MOCK_POOL_OFF 0x1000u

static uint8_t g_state_mem[512] ALIGNED64;
static uint8_t g_xm6_dram[0x20000] ALIGNED64;
static uint8_t g_xm6_stock[0x20000] ALIGNED64;
static uint8_t g_mmu_tbl[0x61u * 0x18u] ALIGNED64;

static uint64_t g_xm6_hi;
static uint32_t g_persist_val;
static int g_persist_ok = 1;
static int g_feature_enabled = 1;
static uint32_t g_gate_arms;
static uint32_t g_loader_step;
static uint32_t g_cpu_id;
static int g_is_recording;

static uint32_t z52_rtos_cpu_id(void) { return g_cpu_id; }
static int z52_cam_is_recording(void) { return g_is_recording; }
static void z52_mem_dsb_sy(void) {}
static void z52_mem_wmb(void) {}

static uint32_t g_dcache_clean_inv_calls;
static uint32_t g_dcache_cleans;
static uint32_t g_xm6_cleans;
static uint64_t g_animal_clean_va;
static uint32_t g_animal_clean_len;
static uint64_t g_vehicle_clean_va;
static uint32_t g_vehicle_clean_len;

static uint8_t g_rom[MOCK_SLOTS][MOCK_SLOT_CAP] ALIGNED64;
static uint8_t g_sd[MOCK_SLOTS][MOCK_SLOT_CAP] ALIGNED64;

#define g_rom_slot0 g_rom[0]
#define g_rom_slot1 g_rom[1]
#define g_sd_slot0 g_sd[0]
#define g_sd_slot1 g_sd[1]

static uint8_t g_npu_pool[
    MOCK_POOL_OFF + MOCK_SLOT_CAP * MOCK_SLOTS
] ALIGNED64;

static uint8_t g_pool_snapshot[sizeof(g_npu_pool)] ALIGNED64;
static uint8_t g_npu_cfg[0x100] ALIGNED64;
static uint8_t g_pcnnp_tbl[10u * 0x18u] ALIGNED64;

static uint64_t g_npu_base_ptr;
static uint64_t g_npu_cfg_ptr;
static uint32_t g_dma_ch_tbl[4] ALIGNED64 = {
    0x1C0u, 0x1C1u, 0x1C7u, 0x1C3u
};
static uint64_t g_dma_ch_tbl_ptr;
static uint64_t g_pool_limit;

static uint32_t g_dma_calls;
static uint32_t g_last_dma_ch;
static uint64_t g_last_dma_dst;
static uint64_t g_last_dma_src;
static uint32_t g_last_dma_len;
static uint32_t g_mutated_before_rollback;
static uint32_t g_dma_fail;
static uint32_t g_commit_cleans;

static uint32_t g_file_mask;
static uint32_t g_file_size[MOCK_SLOTS];
static char g_file_drive[MOCK_SLOTS];
static uint32_t g_drive_a_gen = 1u;
static uint32_t g_drive_b_gen;
static uint32_t g_drive_q_gen;

static uint32_t g_fs_stat_calls;
static uint32_t g_fs_open_attempts;
static uint32_t g_fs_open_calls;
static uint32_t g_fs_close_calls;
static uint32_t g_fs_read_calls;
static uint32_t g_open_count[MOCK_SLOTS];
static uint32_t g_read_offset[MOCK_SLOTS];
static uint32_t g_opened[MOCK_SLOTS];

static uint32_t g_fail_slot = UINT32_MAX;
static uint32_t g_fail_pass;
static uint32_t g_fail_at;
static uint32_t g_short_read;
static uint32_t g_change_gen_slot = UINT32_MAX;
static uint32_t g_change_gen_pass;
static uint32_t g_change_gen_at;
static uint32_t g_mutate_slot = UINT32_MAX;
static uint32_t g_mutate_offset;
static uint32_t g_change_size_slot = UINT32_MAX;
static uint32_t g_close_fail_slot = UINT32_MAX;
static uint32_t g_extra_byte_slot = UINT32_MAX;
static uint32_t g_bad_open_slot = UINT32_MAX;
static uint32_t g_source_switch_attempts;

static const void *g_last_clean_inv_ptr;
static size_t g_last_clean_inv_len;
static const void *g_pending_inv;
static size_t g_pending_inv_len;

#define Z52_RAM_PCNNP_AF_VA ADDR(g_state_mem)
#define Z52_RAM_PCNNP_AF_SIZE 512u

#define FW_PCNNP_LOADER_STEP_VA ADDR(&g_loader_step)
#define FW_PCNNP_LOADER_STEP_DONE 15u
#define FW_PCNNP_TABLE_VA ADDR(g_pcnnp_tbl)
#define FW_PCNNP_TABLE_STRIDE 0x18u
#define FW_PCNNP_SLOT_COUNT 10u
#define FW_PCNNP_NPU_BASE_PTR_VA ADDR(&g_npu_base_ptr)
#define FW_PCNNP_NPU_CFG_PTR_VA ADDR(&g_npu_cfg_ptr)
#define FW_PCNNP_DMA_CH_TBL_PTR_VA ADDR(&g_dma_ch_tbl_ptr)
#define FW_PCNNP_DMA_CH_INDEX 2u
#define FW_PCNNP_DMA_CH_BIAS 0x1BFu
#define FW_PCNNP_MAGIC_LO 0x4E4E4350u
#define FW_PCNNP_MAGIC_HI 0x00000050u
#define FW_PCNNP_HDR_SIZE 0x48u
#define FW_PCNNP_VERSION 0x0201u

#define FW_XM6_ELF_AI_ROM_VA 0x417998E0ULL
#define FW_XM6_MMU_TBL_VA ADDR(g_mmu_tbl)
#define FW_XM6_MMU_SLOT_EXT 0x60u
#define FW_XM6_MMU_ENTRY_STRIDE 0x18u
#define FW_XM6_DRAM_WIN_LO ADDR(g_xm6_dram)
#define FW_XM6_DRAM_WIN_HI g_xm6_hi

#define FW_XM6_ANIMAL_EFF_TH_VA 0x421F17A8u
#define FW_XM6_ANIMAL_EFF_TH_CNT 10u
#define FW_XM6_ANIMAL_REF_TH_VA 0x421F17BCu
#define FW_XM6_ANIMAL_REF_TH_CNT 10u
#define FW_XM6_ANIMAL_THRESH_VA 0x421F17D0u
#define FW_XM6_ANIMAL_THRESH_CNT 3u
#define FW_XM6_ANIMAL_TBL_BYTES 52u

#define FW_XM6_VEHICLE_EFF_TH_VA 0x421FD388u
#define FW_XM6_VEHICLE_EFF_TH_CNT 8u
#define FW_XM6_VEHICLE_REF_TH_VA 0x421FD398u
#define FW_XM6_VEHICLE_REF_TH_CNT 8u
#define FW_XM6_VEHICLE_THRESH_VA 0x421FD3A8u
#define FW_XM6_VEHICLE_THRESH_CNT 3u
#define FW_XM6_VEHICLE_TBL_BYTES 44u

#define Z52_PCNNP_ADDRS_H
#define Z52_RAM_SLOTS_H
#define Z52_MEM_H
#define Z52_RTOS_H
#define Z52_CAM_STATE_H
#define Z52_GATE_H
#define Z52_SETTINGS_H
#define Z52_FS_H
#define FW_API_H

#define Z52_FEAT_PCNNP_AF (1u << 15)
#define Z52_SETTING_STATUS_VALID 1
#define Z52_FS_OPEN_READ 0u
#define Z52_FS_ATTR_NONE 0u
#define Z52_FS_OK 0
#define Z52_FS_ERR_ARG (-1)
#define Z52_FS_ERR_OPEN (-3)
#define Z52_FS_ERR_READ (-6)
#define Z52_FS_ERR_STALE_MOUNT (-8)

#define Z52_QEMU_STAGING_INLINE_MAX 0xFFC0u
#define Z52_QEMU_SD_MAGIC 0x51534431u
#define Z52_QEMU_SD_FLAG_READY 1u
#define Z52_QEMU_VFS_MAGIC 0x51534432u
#define Z52_QEMU_VFS_MAX_FILES 32u
#define Z52_QEMU_VFS_FLAG_VALID 1u
#define Z52_QEMU_VFS_FLAG_DISABLED 2u

typedef struct z52_qemu_sd_mailbox {
    uint32_t magic;
    uint32_t flags;
    uint32_t payload_size;
    uint32_t reserved;
    uint64_t payload_va;
    uint64_t reserved2;
    char rel_path[32];
} z52_qemu_sd_mailbox_t;

typedef struct z52_qemu_vfs_entry {
    uint64_t payload_va;
    uint32_t payload_size;
    uint32_t flags;
    char rel_path[48];
} z52_qemu_vfs_entry_t;

typedef struct z52_qemu_vfs {
    uint32_t magic;
    uint32_t count;
    uint32_t generation;
    uint32_t reserved[13];
    z52_qemu_vfs_entry_t entries[32];
} z52_qemu_vfs_t;

static struct {
    z52_qemu_sd_mailbox_t box;
    uint8_t inline_data[Z52_QEMU_STAGING_INLINE_MAX];
} g_qsd1 ALIGNED64;

static z52_qemu_vfs_t g_qsd2 ALIGNED64;

static volatile z52_qemu_sd_mailbox_t *z52_qemu_sd_mailbox(void) {
    return &g_qsd1.box;
}

static volatile z52_qemu_vfs_t *z52_qemu_vfs(void) {
    return &g_qsd2;
}

static uint8_t *slot_dst(uint32_t slot) {
    assert(slot < MOCK_SLOTS);
    return g_npu_pool + MOCK_POOL_OFF + slot * MOCK_SLOT_CAP;
}

static void put16(uint8_t *p, uint16_t v) {
    memcpy(p, &v, sizeof(v));
}

static void put32(uint8_t *p, uint32_t v) {
    memcpy(p, &v, sizeof(v));
}

static void put64(uint8_t *p, uint64_t v) {
    memcpy(p, &v, sizeof(v));
}

static int inside(
    uint64_t va, uint64_t len, uint64_t base, uint64_t end) {
    return len != 0ULL && va >= base && va < end && len <= end - va;
}

static uint64_t z52_mem_to_pa(uint64_t va, size_t len) {
    if (inside(va, len, ADDR(g_npu_pool), g_pool_limit) ||
        inside(va, len, ADDR(g_npu_cfg),
               ADDR(g_npu_cfg) + sizeof(g_npu_cfg)) ||
        inside(va, len, ADDR(g_dma_ch_tbl),
               ADDR(g_dma_ch_tbl) + sizeof(g_dma_ch_tbl))) {
        return va;
    }

    return 0ULL;
}

static int z52_feature_enabled(uint32_t bit) {
    assert(bit == Z52_FEAT_PCNNP_AF);
    return g_feature_enabled;
}

static void z52_gate_arm_from_menu(void) {
    g_gate_arms++;
}

static int z52_setting_read_pcnnp_af_mode(uint32_t *out) {
    *out = g_persist_val;
    return 1;
}

static int z52_setting_set_pcnnp_af_mode(uint32_t v) {
    if (g_persist_ok == 0) {
        return 0;
    }

    g_persist_val = v;
    return 1;
}

static void z52_mem_dcache_clean(const void *p, size_t n) {
    const uint64_t va = ADDR(p);

    assert(n != 0u);
    g_dcache_cleans++;

    if (inside(
            va, n, ADDR(g_xm6_dram),
            ADDR(g_xm6_dram) + sizeof(g_xm6_dram))) {
        assert((va & 63ULL) == 0ULL);
        assert((n & 63u) == 0u);

        g_xm6_cleans++;

        if (va == ((ADDR(g_xm6_dram) + 0x17A8u) & ~63ULL)) {
            g_animal_clean_va = va;
            g_animal_clean_len = n;
        } else {
            g_vehicle_clean_va = va;
            g_vehicle_clean_len = n;
        }

        return;
    }

    assert((va & 63ULL) == 0ULL);
    assert((n & 63u) == 0u);
    assert(n <= 2048u);
}

static void z52_mem_dcache_clean_inv(const void *p, size_t n) {
    assert(p != NULL);
    assert(n != 0u);
    assert((ADDR(p) & 63ULL) == 0ULL);
    assert((n & 63u) == 0u);
    g_dcache_clean_inv_calls++;

    if (inside(
            ADDR(p), n, ADDR(g_npu_pool),
            ADDR(g_npu_pool) + sizeof(g_npu_pool))) {
        assert(n == MOCK_SLOT_CAP);
        assert(g_pending_inv == NULL);
        return;
    }

    assert(n <= 2048u);

    if (g_pending_inv != NULL) {
        assert(g_pending_inv == p);
        assert(g_pending_inv_len == n);
        g_pending_inv = NULL;
        g_pending_inv_len = 0u;
        return;
    }

    assert(g_last_clean_inv_ptr == NULL);
    g_last_clean_inv_ptr = p;
    g_last_clean_inv_len = n;
}

static uint32_t z52_fs_mount_gen(char drive) {
    if (drive == 'A') {
        return g_drive_a_gen;
    }
    if (drive == 'B') {
        return g_drive_b_gen;
    }
    if (drive == 'Q') {
        return g_drive_q_gen;
    }

    return 0u;
}

static int path_slot(const char *path) {
    if ((path[0] != 'A' && path[0] != 'B') ||
        strncmp(path + 1, ":\\Z52\\PCNNP\\SLOT0", 17u) != 0) {
        return -1;
    }

    const char digit = path[18];

    if (digit < '0' || digit > '9' ||
        strcmp(path + 19, ".PCN") != 0) {
        return -1;
    }

    return digit - '0';
}

static int32_t z52_fs_stat_size(const char *path, uint32_t *out) {
    g_fs_stat_calls++;
    const int slot = path_slot(path);

    if (slot < 0 || (uint32_t)slot >= MOCK_SLOTS ||
        (g_file_mask & (1u << (uint32_t)slot)) == 0u ||
        path[0] != g_file_drive[slot]) {
        return -4;
    }

    *out = g_file_size[slot];

    if ((uint32_t)slot == g_change_size_slot &&
        g_open_count[slot] == 1u &&
        g_opened[slot] == 0u) {
        (*out)--;
    }

    return 0;
}

static int32_t fw_fs_open(
    const char *path, uint32_t flags, uint32_t attr) {
    g_fs_open_attempts++;
    const int slot = path_slot(path);

    assert(flags == 0u && attr == 0u);

    if (slot < 0 || (uint32_t)slot >= MOCK_SLOTS) {
        return -1;
    }

    if (path[0] != g_file_drive[slot]) {
        g_source_switch_attempts++;
        return -1;
    }

    assert(g_opened[slot] == 0u);
    assert((g_file_mask & (1u << (uint32_t)slot)) != 0u);

    if ((uint32_t)slot == g_bad_open_slot &&
        g_open_count[slot] == 1u) {
        return -1;
    }

    g_fs_open_calls++;
    g_open_count[slot]++;
    g_opened[slot] = 1u;
    g_read_offset[slot] = 0u;

    if ((uint32_t)slot == g_mutate_slot &&
        g_open_count[slot] == 2u) {
        assert(g_mutate_offset < g_file_size[slot]);
        g_sd[slot][g_mutate_offset] ^= 0x5Au;
    }

    return 10 + slot;
}

static int32_t fw_fs_read(
    int32_t fd, void *buf, uint32_t len, uint32_t *out_read) {
    assert(fd >= 10 && fd < 10 + (int32_t)MOCK_SLOTS);

    const uint32_t slot = (uint32_t)(fd - 10);
    const uint32_t offset = g_read_offset[slot];

    assert(g_opened[slot] == 1u);
    assert(g_pending_inv == NULL);
    assert(buf == g_last_clean_inv_ptr);
    assert(g_last_clean_inv_len == ((len + 63u) & ~63u));
    assert((ADDR(buf) & 63ULL) == 0ULL);
    assert(len > 0u && len <= 2048u);

    /* Direct SD-to-NPU reads are forbidden. */
    assert(!inside(
        ADDR(buf), len, ADDR(g_npu_pool),
        ADDR(g_npu_pool) + sizeof(g_npu_pool)));

    g_pending_inv = buf;
    g_pending_inv_len = g_last_clean_inv_len;
    g_last_clean_inv_ptr = NULL;
    g_last_clean_inv_len = 0u;
    g_fs_read_calls++;
    *out_read = 0u;

    if (slot == g_fail_slot &&
        g_open_count[slot] == g_fail_pass &&
        offset >= g_fail_at) {
        if (g_short_read != 0u && len > 1u) {
            memcpy(buf, g_sd[slot] + offset, len - 1u);
            *out_read = len - 1u;
            g_read_offset[slot] += len - 1u;
            return 0;
        }

        return -1;
    }

    if (offset == g_file_size[slot]) {
        if (slot == g_extra_byte_slot) {
            ((uint8_t *)buf)[0] = 0xCCu;
            *out_read = 1u;
        }
        return 0;
    }

    assert(offset < g_file_size[slot]);

    const uint32_t remaining = g_file_size[slot] - offset;
    const uint32_t take = len < remaining ? len : remaining;

    memcpy(buf, g_sd[slot] + offset, take);

    *out_read = take;
    g_read_offset[slot] += take;

    if (slot == g_change_gen_slot &&
        g_open_count[slot] == g_change_gen_pass &&
        offset >= g_change_gen_at) {
        if (g_file_drive[slot] == 'A') {
            g_drive_a_gen += 2u;
        } else {
            g_drive_b_gen += 2u;
        }

        g_change_gen_slot = UINT32_MAX;
    }

    return 0;
}

static int32_t fw_fs_close(int32_t fd) {
    assert(fd >= 10 && fd < 10 + (int32_t)MOCK_SLOTS);

    const uint32_t slot = (uint32_t)(fd - 10);

    assert(g_opened[slot] == 1u);
    assert(g_pending_inv == NULL);

    g_opened[slot] = 0u;
    g_fs_close_calls++;

    if (slot == g_close_fail_slot && g_open_count[slot] == 2u) {
        return -1;
    }

    return 0;
}

void fw_pcnnp_dma(
    uint32_t ch, uint64_t dst, uint64_t src, uint32_t len) {
    g_dma_calls++;
    g_last_dma_ch = ch;
    g_last_dma_dst = dst;
    g_last_dma_src = src;
    g_last_dma_len = len;

    assert(ch == 8u);
    assert(len == MOCK_SLOT_CAP);

    if (dst == ADDR(slot_dst(1)) &&
        src == ADDR(g_rom_slot1) &&
        g_fail_slot == 1u &&
        g_fail_pass == 2u &&
        g_fail_at == 4096u) {
        assert(g_read_offset[1] == 4096u);

        /* The first 4096 bytes were actually committed before failure. */
        assert(memcmp(slot_dst(1), g_sd_slot1, 4096u) == 0);
        assert(memcmp(slot_dst(1), g_rom_slot1, 4096u) != 0);

        /* The next byte still belongs to the original stock model. */
        assert(slot_dst(1)[4096u] == g_rom_slot1[4096u]);
        assert(g_sd_slot1[4096u] != g_rom_slot1[4096u]);

        g_mutated_before_rollback++;
    }

    memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, len);

    if (g_dma_fail != 0u) {
        /* Corrupt the final byte to require a full-capacity comparison. */
        ((uint8_t *)(uintptr_t)dst)[len - 1u] ^= 1u;
    }
}

void fw_pcnnp_dcache_clean(uint64_t va, uint32_t len) {
    assert(inside(
        va, len, ADDR(g_npu_pool),
        ADDR(g_npu_pool) + sizeof(g_npu_pool)));

    g_commit_cleans++;
}

#include "pcnnp_af.c"

_Static_assert(Z52_PCNNP_VERSION == 3u, "state version");
_Static_assert(Z52_PCNNP_ERR_RECORDING == 13u, "recording error");
_Static_assert(sizeof(z52_pcnnp_af_state_t) == 288u, "state size");
_Static_assert(sizeof(z52_pcnnp_af_state_t) <= 512u, "RAM budget");
_Static_assert(offsetof(z52_pcnnp_af_state_t, load_step_before) == 0x100u,
               "loader steps offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, load_step_valid) == 0x110u,
               "loader validity offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, pcnnp_load_completed) == 0x114u,
               "loader completions offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, load_step_skips) == 0x118u,
               "loader skips offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, sd_rec_skips) == 0x11Cu,
               "recording skips offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, allow_npu_write) == 0xE4u,
               "latch offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, sd_verified_mask) == 0xE8u,
               "verified offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, sd_corrupt_mask) == 0xECu,
               "corrupt offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, xm6_busy) == 0xF0u,
               "lock offset");
_Static_assert(offsetof(z52_pcnnp_af_state_t, sd_slot_err) == 0xF4u,
               "slot errors offset");

static volatile z52_pcnnp_af_state_t *state(void) {
    return z52_pcnnp_af_state();
}

static uint32_t independent_crc(const uint8_t *buf, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;

    for (uint32_t i = 0u; i < len; ++i) {
        crc ^= buf[i];

        for (uint32_t bit = 0u; bit < 8u; ++bit) {
            crc = (crc >> 1u) ^
                ((crc & 1u) != 0u ? 0xEDB88320u : 0u);
        }
    }

    return crc ^ 0xFFFFFFFFu;
}

static void build_pcnnp_hdr(
    uint8_t *buf,
    uint32_t work,
    uint32_t end,
    uint32_t payload,
    uint32_t total) {
    memset(buf, 0, end);

    memcpy(buf, "PCNNP\0\0\0", 8u);

    put32(buf + 0x08u, 0x48u);
    put32(buf + 0x0Cu, 1u);
    put32(buf + 0x10u, 0x0201u);
    put32(buf + 0x14u, work);
    put32(buf + 0x18u, end);
    put32(buf + 0x20u, payload);
    put32(buf + 0x28u, total);

    put32(buf + 0x40u, 1u);
    put32(buf + 0x44u, 2u);
    put32(buf + 0x48u, 0x20u);

    put32(buf + 0x50u, 384u);
    put32(buf + 0x54u, 256u);
    put32(buf + 0x58u, 3u);
    put32(buf + 0x70u, 24u);
    put32(buf + 0x74u, 16u);
    put32(buf + 0x78u, 30u);
    put32(buf + 0x90u, 12u);
    put32(buf + 0x94u, 8u);
    put32(buf + 0x98u, 20u);
}

static void seal_z8m1_header(uint8_t *buf) {
    put32(buf + 0x3Cu, independent_crc(buf, 0x3Cu));
}

static void build_z8m1(
    uint8_t *buf, uint32_t slot, uint32_t payload, uint8_t value) {
    memset(buf, 0, 0x40u);
    memset(buf + 0x40u, value, payload);

    memcpy(buf, "Z8M1", 4u);
    put32(buf + 0x04u, 1u);
    put32(buf + 0x08u, slot);
    put32(buf + 0x10u, payload);
    put32(buf + 0x14u, independent_crc(buf + 0x40u, payload));
    put32(buf + 0x1Cu, MOCK_HDR_END);
    put32(buf + 0x20u, 0x12345678u);

    seal_z8m1_header(buf);
}

static void test_crc_and_validators(void) {
    const uint8_t vector[] = "123456789";

    assert(z52_pcnnp_crc32(vector, 9u) == 0xCBF43926u);
    assert(z52_pcnnp_crc32(NULL, 0u) == 0u);

    uint32_t crc = z52_pcnnp_crc32_update(0u, vector, 4u);
    crc = z52_pcnnp_crc32_update(crc, vector + 4u, 5u);

    assert(crc == 0xCBF43926u);
    assert(z52_pcnnp_crc32_update(crc, NULL, 0u) == crc);

    uint8_t stock[256] = {0};
    uint8_t cand[256] = {0};

    build_pcnnp_hdr(
        stock, 0x60000u, MOCK_HDR_END, MOCK_PAYLOAD, MOCK_SLOT_CAP);

    memcpy(cand, stock, sizeof(stock));

#define RAW_CHECK(size) \
    z52_pcnnp_validate_header( \
        stock, sizeof(stock), MOCK_SLOT_CAP + 0x100u, \
        cand, sizeof(cand), (size))

#define RESET_RAW() memcpy(cand, stock, sizeof(stock))

    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_OK);

    assert(z52_pcnnp_validate_header(
        NULL, 256u, MOCK_SLOT_CAP, cand, 256u, MOCK_SLOT_CAP) ==
        Z52_PCNNP_ERR_BAD_SIZE);

    assert(z52_pcnnp_validate_header(
        stock, 256u, MOCK_SLOT_CAP, NULL, 256u, MOCK_SLOT_CAP) ==
        Z52_PCNNP_ERR_BAD_SIZE);

    assert(z52_pcnnp_validate_header(
        stock, 0x8Fu, MOCK_SLOT_CAP, cand, 256u, MOCK_SLOT_CAP) ==
        Z52_PCNNP_ERR_BAD_SIZE);

    assert(z52_pcnnp_validate_header(
        stock, 256u, MOCK_SLOT_CAP, cand, 0x8Fu, MOCK_SLOT_CAP) ==
        Z52_PCNNP_ERR_BAD_SIZE);

    assert(RAW_CHECK(0x8Fu) == Z52_PCNNP_ERR_BAD_SIZE);
    assert(RAW_CHECK(MOCK_SLOT_CAP + 0x101u) ==
           Z52_PCNNP_ERR_BAD_SIZE);

    cand[0] ^= 1u;
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_BAD_MAGIC);

    RESET_RAW();
    cand[7] ^= 1u;
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_BAD_MAGIC);

    RESET_RAW();
    put32(cand + 0x08u, 0x49u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_BAD_VER);

    RESET_RAW();
    put32(cand + 0x10u, 0x0202u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_BAD_VER);

    RESET_RAW();
    put32(cand + 0x14u, 0x60001u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_WORK_OVERFLOW);

    RESET_RAW();
    put32(cand + 0x14u, 0x5FFFFu);
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    put32(cand + 0x20u, MOCK_PAYLOAD - 1u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    put32(cand + 0x28u, MOCK_SLOT_CAP - 16u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) == Z52_PCNNP_ERR_BAD_SIZE);
    assert(RAW_CHECK(MOCK_SLOT_CAP - 16u) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    put32(cand + 0x18u, 0x90u);
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    cand[0x34u] ^= 1u;
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    cand[0x78u] ^= 1u;
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    cand[MOCK_HDR_END - 1u] ^= 1u;
    assert(RAW_CHECK(MOCK_SLOT_CAP) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_RAW();
    assert(z52_pcnnp_validate_header(
        stock, 256u, MOCK_SLOT_CAP,
        cand, 0x90u, MOCK_SLOT_CAP) ==
        Z52_PCNNP_ERR_SHAPE_MISMATCH);

    const uint32_t invalid_stock[][2] = {
        {0x40u, 2u},
        {0x44u, 0u},
        {0x44u, UINT32_MAX},
        {0x48u, 0x10u},
        {0x18u, 0x90u},
        {0x18u, 0x110u},
        {0x20u, 0u},
        {0x20u, UINT32_MAX},
        {0x20u, MOCK_PAYLOAD - 16u},
        {0x28u, MOCK_HDR_END},
        {0x28u, MOCK_SLOT_CAP + 16u},
    };

    for (uint32_t i = 0u;
         i < sizeof(invalid_stock) / sizeof(invalid_stock[0]); ++i) {
        uint8_t bad_stock[256];

        memcpy(bad_stock, stock, sizeof(stock));
        put32(bad_stock + invalid_stock[i][0], invalid_stock[i][1]);

        assert(z52_pcnnp_validate_header(
            bad_stock, 256u, MOCK_SLOT_CAP,
            cand, 256u, MOCK_SLOT_CAP) ==
            Z52_PCNNP_ERR_SHAPE_MISMATCH);
    }

#undef RAW_CHECK
#undef RESET_RAW

    build_z8m1(g_sd_slot0, 0u, MOCK_PAYLOAD, 0xA5u);

    uint8_t zh[64];
    uint32_t payload = 0u;
    uint32_t expected = 0u;
    uint32_t end = 0u;
    uint32_t total = 0u;

#define Z_CHECK(size) \
    z52_pcnnp_validate_z8m1_header( \
        stock, 256u, MOCK_SLOT_CAP, \
        zh, sizeof(zh), (size), \
        &payload, &expected, &end, &total)

#define RESET_Z() memcpy(zh, g_sd_slot0, sizeof(zh))

    RESET_Z();

    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_OK);
    assert(payload == MOCK_PAYLOAD);
    assert(end == MOCK_HDR_END);
    assert(total == MOCK_SLOT_CAP);

    assert(expected ==
           z52_pcnnp_crc32(g_sd_slot0 + 0x40u, MOCK_PAYLOAD));

    zh[0x3Cu] ^= 1u;
    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_CRC);

    RESET_Z();
    zh[0] ^= 1u;
    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_MAGIC);

    RESET_Z();
    put32(zh + 0x04u, 2u);
    seal_z8m1_header(zh);
    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_VER);

    RESET_Z();
    put32(zh + 0x0Cu, 1u);
    seal_z8m1_header(zh);
    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_VER);

    RESET_Z();
    put32(zh + 0x18u, 1u);
    seal_z8m1_header(zh);
    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_VER);

    for (uint32_t i = 0x24u; i < 0x3Cu; ++i) {
        RESET_Z();
        zh[i] = 1u;
        seal_z8m1_header(zh);
        assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_VER);
    }

    RESET_Z();
    put32(zh + 0x1Cu, 0x90u);
    seal_z8m1_header(zh);
    assert(Z_CHECK(MOCK_Z_SIZE) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_Z();
    put32(zh + 0x10u, MOCK_PAYLOAD - 1u);
    seal_z8m1_header(zh);

    assert(Z_CHECK(MOCK_Z_SIZE) == Z52_PCNNP_ERR_BAD_SIZE);
    assert(Z_CHECK(MOCK_Z_SIZE - 1u) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_Z();
    put32(zh + 0x08u, 10u);
    seal_z8m1_header(zh);
    assert(Z_CHECK(MOCK_Z_SIZE) ==
           Z52_PCNNP_ERR_SHAPE_MISMATCH);

    RESET_Z();
    assert(Z_CHECK(0x40u) == Z52_PCNNP_ERR_BAD_SIZE);

    assert(z52_pcnnp_validate_z8m1_header(
        stock, 256u, MOCK_SLOT_CAP,
        zh, 63u, MOCK_Z_SIZE,
        &payload, &expected, &end, &total) ==
        Z52_PCNNP_ERR_BAD_SIZE);

    assert(z52_pcnnp_validate_z8m1_header(
        stock, 256u, MOCK_SLOT_CAP,
        zh, 64u, MOCK_Z_SIZE,
        NULL, &expected, &end, &total) ==
        Z52_PCNNP_ERR_BAD_SIZE);

#undef Z_CHECK
#undef RESET_Z
}

static void ai_reload(void) {
    uint64_t regs[8] = {FW_XM6_ELF_AI_ROM_VA};

    z52_pcnnp_xm6_elf_before(regs);
    memcpy(g_xm6_dram, g_xm6_stock, sizeof(g_xm6_dram));
    z52_pcnnp_xm6_elf_after(regs);
}

static void setup_xm6(void) {
    uint8_t *entry = g_mmu_tbl + 0x60u * 0x18u;

    put32(entry + 4u, 0x421F0000u);
    put64(entry + 8u, ADDR(g_xm6_dram));
    put16(entry + 0x10u, 1u);

    g_xm6_hi = ADDR(g_xm6_dram) + sizeof(g_xm6_dram);

    const int16_t animal[10] = {
        941, 941, 801, 801, 801, 801, 941, 941, 801, 801
    };

    const uint32_t th[3] = {
        F32_0_30, F32_0_50, F32_0_80
    };

    for (uint32_t i = 0u; i < 10u; ++i) {
        put16(g_xm6_stock + 0x17A8u + i * 2u,
              (uint16_t)animal[i]);
        put16(g_xm6_stock + 0x17BCu + i * 2u, 300u);
    }

    for (uint32_t i = 0u; i < 8u; ++i) {
        put16(g_xm6_stock + 0xD388u + i * 2u, 981u);
        put16(g_xm6_stock + 0xD398u + i * 2u, 300u);
    }

    for (uint32_t i = 0u; i < 3u; ++i) {
        put32(g_xm6_stock + 0x17D0u + i * 4u, th[i]);
        put32(g_xm6_stock + 0xD3A8u + i * 4u, th[i]);
    }

    memcpy(g_xm6_dram, g_xm6_stock, sizeof(g_xm6_dram));
}

static void test_xm6(void) {
    setup_xm6();

    volatile z52_pcnnp_af_state_t *st = state();

    /*
     * Simulate a stale ABI-v1 allocation. The new latch must be reset
     * even when a prior RAM image contains nonzero bytes.
     */
    memset(g_state_mem, 0xFF, sizeof(g_state_mem));
    st->magic = Z52_PCNNP_MAGIC;
    st->version = 1u;

    g_persist_val = Z52_PCNNP_MODE_STOCK;

    z52_pcnnp_init();
    assert(st->version == 3u);
    assert(st->allow_npu_write == 0u);
    assert(st->pcnnp_load_completed == 0u);
    assert(st->load_step_skips == 0u);
    assert(st->sd_rec_skips == 0u);
    for (uint32_t i = 0u; i < 4u; ++i) {
        assert(st->load_step_before[i] == 0u);
        assert(st->load_step_valid[i] == 0u);
    }

    ai_reload();
    z52_pcnnp_tick();

    assert(st->mode == Z52_PCNNP_MODE_STOCK);
    assert(st->xm6_elf_loaded == 1u);
    assert(st->xm6_patch_count == 0u);
    assert(st->xm6_backup_ready == 0u);
    assert(st->xm6_animal_eff_va == 0ULL);
    assert(st->xm6_vehicle_eff_va == 0ULL);
    assert(g_dcache_cleans == 0u);
    assert(memcmp(g_xm6_stock, g_xm6_dram, sizeof(g_xm6_stock)) == 0);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);
    z52_pcnnp_tick();
    ai_reload();

    assert(st->applied_mode == Z52_PCNNP_MODE_STOCK);
    assert(st->xm6_patch_count == 0u);
    assert(g_dcache_cleans == 0u);
    assert(g_fs_open_calls == 0u);
    assert(memcmp(g_xm6_stock, g_xm6_dram, sizeof(g_xm6_stock)) == 0);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();

    assert(g_dcache_cleans == 0u);
    assert(st->xm6_patch_count == 0u);

    uint8_t *entry = g_mmu_tbl + 0x60u * 0x18u;
    const uint64_t animal_va = ADDR(g_xm6_dram) + 0x17A8u;
    const uint64_t vehicle_va = ADDR(g_xm6_dram) + 0xD388u;

    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) ==
           animal_va);

    assert(xm6_va_to_dram(FW_XM6_VEHICLE_EFF_TH_VA, 44u) ==
           vehicle_va);

    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 0u) == 0ULL);
    assert(xm6_va_to_dram(0x421EFFFFu, 52u) == 0ULL);

    g_xm6_hi = animal_va + 51u;
    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) == 0ULL);

    g_xm6_hi = animal_va + 52u;
    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) ==
           animal_va);

    g_xm6_hi = vehicle_va + 43u;
    assert(xm6_va_to_dram(FW_XM6_VEHICLE_EFF_TH_VA, 44u) == 0ULL);

    g_xm6_hi = ADDR(g_xm6_dram) + sizeof(g_xm6_dram);

    put16(entry + 0x10u, 0u);
    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) == 0ULL);

    put16(entry + 0x10u, 4096u);
    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) ==
           animal_va);

    put16(entry + 0x10u, 1u);
    put64(entry + 8u, UINT64_MAX - 4ULL);

    assert(xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA, 52u) == 0ULL);

    put64(entry + 8u, ADDR(g_xm6_dram));

    assert(xm6_va_to_dram(0x421F0000u + 0xFFFF0u, 52u) == 0ULL);

    /* Busy contention must leave all tables and counters unchanged. */
    st->xm6_busy = 1u;

    assert(z52_pcnnp_apply_xm6_tables(
        st, Z52_PCNNP_MODE_HIGH_SENS) == 0u);

    assert(st->xm6_patch_count == 0u);
    assert(g_xm6_cleans == 0u);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_HIGH_SENS);
    assert(st->xm6_patch_count == 0u);

    st->xm6_busy = 0u;
    z52_pcnnp_tick();

    assert(st->xm6_patch_count == 1u);
    assert(st->xm6_backup_ready == 1u);
    assert(st->applied_mode == Z52_PCNNP_MODE_HIGH_SENS);

    assert(pcnnp_rd16(animal_va) == 820u);
    assert(pcnnp_rd16(animal_va + 4u) == 680u);
    assert(pcnnp_rd16(animal_va + 20u) == 220u);
    assert(pcnnp_rd32(animal_va + 40u) == F32_0_20);
    assert(pcnnp_rd32(animal_va + 44u) == F32_0_35);
    assert(pcnnp_rd32(animal_va + 48u) == F32_0_65);

    assert(pcnnp_rd16(vehicle_va) == 850u);
    assert(pcnnp_rd16(vehicle_va + 16u) == 220u);
    assert(pcnnp_rd32(vehicle_va + 32u) == F32_0_20);

    assert(g_animal_clean_va == (animal_va & ~63ULL));
    assert(g_animal_clean_len == 128u);
    assert(g_vehicle_clean_va == (vehicle_va & ~63ULL));
    assert(g_vehicle_clean_len == 64u);

    assert((animal_va & 63ULL) == 0x28ULL);
    assert(g_xm6_cleans == 2u);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STRICT);
    z52_pcnnp_tick();

    assert(pcnnp_rd16(animal_va) == 965u);
    assert(pcnnp_rd16(animal_va + 4u) == 860u);
    assert(pcnnp_rd16(animal_va + 20u) == 360u);
    assert(pcnnp_rd32(animal_va + 40u) == F32_0_38);
    assert(pcnnp_rd32(animal_va + 44u) == F32_0_58);
    assert(pcnnp_rd32(animal_va + 48u) == F32_0_85);
    assert(pcnnp_rd16(vehicle_va) == 995u);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);

    assert(st->applied_mode == Z52_PCNNP_MODE_STOCK);
    assert(memcmp(g_xm6_stock, g_xm6_dram, sizeof(g_xm6_stock)) == 0);

    const uint32_t restored_count = st->xm6_patch_count;
    const uint32_t restored_cleans = g_xm6_cleans;

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();
    ai_reload();

    assert(st->xm6_patch_count == restored_count);
    assert(g_xm6_cleans == restored_cleans);

    /*
     * Corrupt every entry independently, including nonzero indices.
     * A fresh stock ELF reload must clear the foreign latch.
     */
    const uint32_t starts[] = {
        0x17A8u, 0x17BCu, 0x17D0u,
        0xD388u, 0xD398u, 0xD3A8u
    };

    const uint32_t counts[] = {10u, 10u, 3u, 8u, 8u, 3u};
    const uint32_t strides[] = {2u, 2u, 4u, 2u, 2u, 4u};

    for (uint32_t table = 0u; table < 6u; ++table) {
        for (uint32_t index = 0u; index < counts[table]; ++index) {
            z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
            ai_reload();

            const uint32_t offset =
                starts[table] + index * strides[table];

            g_xm6_dram[offset] ^= 1u;

            const uint32_t before = st->xm6_patch_count;

            z52_pcnnp_menu_pick(Z52_PCNNP_MODE_HIGH_SENS);

            assert(st->xm6_foreign == 1u);
            assert(st->xm6_backup_ready == 0u);
            assert(st->xm6_patch_count == before);
            assert(st->xm6_busy == 0u);
            assert(g_xm6_dram[offset] != g_xm6_stock[offset]);

            z52_pcnnp_tick();
            assert(st->xm6_patch_count == before);

            ai_reload();

            assert(st->xm6_foreign == 0u);
            assert(st->xm6_backup_ready == 1u);
            assert(st->xm6_patch_count == before + 1u);
            assert(st->applied_mode == Z52_PCNNP_MODE_HIGH_SENS);
            assert(pcnnp_rd16(animal_va) == 820u);
        }
    }

    /* A busy ELF after-hook must leave a retryable reload request. */
    st->xm6_busy = 1u;
    ai_reload();

    assert(st->xm6_reload_pending == 1u);

    st->xm6_busy = 0u;
    z52_pcnnp_tick();

    assert(st->xm6_reload_pending == 0u);
    assert(pcnnp_rd16(animal_va) == 820u);

    /* Non-AI ELF loads cannot reset the AI state. */
    uint64_t other_regs[8] = {0x12345678ULL};
    const uint32_t count_before = st->xm6_patch_count;

    z52_pcnnp_xm6_elf_before(other_regs);
    z52_pcnnp_xm6_elf_after(other_regs);

    assert(st->xm6_patch_count == count_before);
    assert(st->xm6_backup_ready == 1u);

    g_feature_enabled = 0;
    z52_pcnnp_tick();

    assert(st->applied_mode == Z52_PCNNP_MODE_STOCK);
    assert(memcmp(g_xm6_stock, g_xm6_dram, sizeof(g_xm6_stock)) == 0);

    g_feature_enabled = 1;

    g_persist_ok = 0;
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);

    assert(st->last_error == Z52_PCNNP_ERR_IO_FAIL);

    g_persist_ok = 1;
    z52_pcnnp_menu_pick(99u);

    assert(z52_pcnnp_menu_get() == Z52_PCNNP_MODE_STOCK);
    assert(g_persist_val == Z52_PCNNP_MODE_STOCK);
    assert(g_gate_arms != 0u);
}

static void populate_descriptor(uint32_t slot) {
    uint8_t *entry = g_pcnnp_tbl + slot * 0x18u;

    put64(entry, ADDR(g_rom[slot]));
    put64(entry + 8u, ADDR(g_rom[slot]) + MOCK_SLOT_CAP);
    put32(entry + 0x10u, MOCK_SLOT_CAP);
}

static void setup_models(void) {
    g_npu_base_ptr = ADDR(g_npu_pool);
    g_npu_cfg_ptr = ADDR(g_npu_cfg);
    g_dma_ch_tbl_ptr = ADDR(g_dma_ch_tbl);
    g_dma_ch_tbl[2] = 0x1C7u;
    g_pool_limit = ADDR(g_npu_pool) + sizeof(g_npu_pool);

    put32(g_npu_cfg + 0x80u, MOCK_POOL_OFF);

    for (uint32_t i = 0u; i < MOCK_SLOTS; ++i) {
        memset(g_rom[i], 0, MOCK_SLOT_CAP);

        build_pcnnp_hdr(
            g_rom[i], 0x60000u, MOCK_HDR_END,
            MOCK_PAYLOAD, MOCK_SLOT_CAP);

        memset(
            g_rom[i] + MOCK_HDR_END,
            (int)(0x11u + i),
            MOCK_PAYLOAD);

        memcpy(g_sd[i], g_rom[i], MOCK_SLOT_CAP);

        memset(
            g_sd[i] + MOCK_HDR_END,
            (int)(0x51u + i),
            MOCK_PAYLOAD);

        g_file_size[i] = MOCK_SLOT_CAP;
        g_file_drive[i] = 'A';

        populate_descriptor(i);
    }

    build_z8m1(g_sd[0], 0u, MOCK_PAYLOAD, 0xA5u);
    build_z8m1(g_sd[2], 2u, MOCK_PAYLOAD, 0xC3u);

    g_file_size[0] = MOCK_Z_SIZE;
    g_file_size[2] = MOCK_Z_SIZE;

    /* Invalid payload CRC with an otherwise valid header. */
    g_sd[2][0x40u + 3000u] ^= 1u;

    /* Invalid raw alignment padding. */
    g_sd[3][MOCK_SLOT_CAP - 1u] = 0xFFu;
}

static void restore_stock_pool(void) {
    memset(g_npu_pool, 0xCC, sizeof(g_npu_pool));

    for (uint32_t i = 0u; i < MOCK_SLOTS; ++i) {
        memcpy(slot_dst(i), g_rom[i], MOCK_SLOT_CAP);
    }
}

static void reset_io(void) {
    assert(g_pending_inv == NULL);
    assert(g_last_clean_inv_ptr == NULL);

    g_loader_step = 0u;
    g_cpu_id = 0u;
    g_is_recording = 0;
    g_dcache_clean_inv_calls = 0u;
    g_fs_stat_calls = 0u;
    g_fs_open_attempts = 0u;

    for (uint32_t i = 0u; i < MOCK_SLOTS; ++i) {
        assert(g_opened[i] == 0u);
    }

    memset(g_open_count, 0, sizeof(g_open_count));
    memset(g_read_offset, 0, sizeof(g_read_offset));
    memset(g_opened, 0, sizeof(g_opened));

    g_fs_open_calls = 0u;
    g_fs_close_calls = 0u;
    g_fs_read_calls = 0u;
    g_dma_calls = 0u;
    g_last_dma_ch = UINT32_MAX;
    g_last_dma_dst = 0ULL;
    g_last_dma_src = 0ULL;
    g_last_dma_len = 0u;
    g_mutated_before_rollback = 0u;
    g_dma_fail = 0u;
    g_commit_cleans = 0u;

    g_fail_slot = UINT32_MAX;
    g_fail_pass = 0u;
    g_fail_at = 0u;
    g_short_read = 0u;
    g_change_gen_slot = UINT32_MAX;
    g_change_gen_pass = 0u;
    g_change_gen_at = 0u;
    g_mutate_slot = UINT32_MAX;
    g_mutate_offset = 0u;
    g_change_size_slot = UINT32_MAX;
    g_close_fail_slot = UINT32_MAX;
    g_extra_byte_slot = UINT32_MAX;
    g_bad_open_slot = UINT32_MAX;
    g_source_switch_attempts = 0u;

    g_file_mask = 0u;
    g_drive_a_gen = 1u;
    g_drive_b_gen = 0u;
    g_drive_q_gen = 0u;

    memset(&g_qsd1, 0, sizeof(g_qsd1));
    memset(&g_qsd2, 0, sizeof(g_qsd2));

    setup_models();
    restore_stock_pool();
    memcpy(g_pool_snapshot, g_npu_pool, sizeof(g_npu_pool));
}

static void run_loader_steps(uint32_t before_step, uint32_t after_step) {
    uint64_t regs[8] = {0};

    g_loader_step = before_step;
    z52_pcnnp_load_before(regs);
    g_loader_step = after_step;
    z52_pcnnp_load_after(regs);

    assert(g_fs_open_calls == g_fs_close_calls);
    assert(g_pending_inv == NULL);
    assert(g_last_clean_inv_ptr == NULL);
    assert(state()->sd_busy == 0u);

    for (uint32_t i = 0u; i < MOCK_SLOTS; ++i) {
        assert(g_opened[i] == 0u);
    }
}

static void run_loader(void) {
    run_loader_steps(0u, 15u);
}

static void assert_pool_untouched(void) {
    assert(memcmp(
        g_pool_snapshot, g_npu_pool, sizeof(g_npu_pool)) == 0);
}

static void test_destination_bounds(void) {
    reset_io();

    uint32_t cap = 0u;
    uint64_t rom = 0ULL;

    for (uint32_t i = 0u; i < MOCK_SLOTS; ++i) {
        assert(pcnnp_npu_slot_dst(i, &cap, &rom) ==
               ADDR(slot_dst(i)));
        assert(cap == MOCK_SLOT_CAP);
        assert(rom == ADDR(g_rom[i]));
    }

    assert(pcnnp_npu_slot_dst(10u, &cap, &rom) == 0ULL);
    assert(cap == 0u && rom == 0ULL);

    /* Exactly one byte beyond the validated NPU pool. */
    g_pool_limit--;

    assert(pcnnp_npu_slot_dst(3u, &cap, &rom) == 0ULL);
    assert(pcnnp_npu_slot_dst(2u, &cap, &rom) ==
           ADDR(slot_dst(2)));

    g_file_mask = 1u << 3u;
    run_loader();

    assert(state()->sd_slot_err[3] == Z52_PCNNP_ERR_NO_NPU_POOL);
    assert(state()->sd_reject_mask == 8u);
    assert(g_fs_open_calls == 0u);
    assert_pool_untouched();

    g_pool_limit++;

    /* Inconsistent preceding descriptor must reject the target too. */
    put32(g_pcnnp_tbl + 0x10u, MOCK_SLOT_CAP - 1u);

    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);
    assert(pcnnp_npu_slot_dst(1u, &cap, &rom) == 0ULL);

    g_file_mask = 3u;
    run_loader();

    assert(state()->sd_reject_mask == 3u);
    assert(state()->last_error == Z52_PCNNP_ERR_NO_NPU_POOL);
    assert_pool_untouched();

    /* A zero length uses the validated descriptor span. */
    put32(g_pcnnp_tbl + 0x10u, 0u);
    assert(pcnnp_npu_slot_dst(1u, &cap, &rom) ==
           ADDR(slot_dst(1)));

    populate_descriptor(0u);

    put64(g_pcnnp_tbl + 8u, ADDR(g_rom[0]));
    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    populate_descriptor(0u);
    put64(g_pcnnp_tbl + 8u, ADDR(g_rom[0]) + 0x100000000ULL);
    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    populate_descriptor(0u);
    put64(g_pcnnp_tbl, 0ULL);
    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    populate_descriptor(0u);

    g_npu_base_ptr = UINT64_MAX - 8ULL;
    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    g_npu_base_ptr = UINT64_MAX - MOCK_POOL_OFF - 8ULL;
    assert(pcnnp_npu_slot_dst(1u, &cap, &rom) == 0ULL);

    g_npu_base_ptr = ADDR(g_npu_pool);
    g_npu_cfg_ptr = ADDR(g_npu_cfg) + 0x80u;
    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    g_npu_cfg_ptr = ADDR(g_npu_cfg);
    put32(g_npu_cfg + 0x80u, UINT32_MAX);

    assert(pcnnp_npu_slot_dst(0u, &cap, &rom) == 0ULL);

    put32(g_npu_cfg + 0x80u, MOCK_POOL_OFF);
}

static void test_default_latch_and_dma(void) {
    reset_io();

    volatile z52_pcnnp_af_state_t *st = state();

    assert(st->allow_npu_write == 0u);

    g_file_mask = 3u;

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);

    const uint32_t clean_before = g_xm6_cleans;
    const uint32_t patch_before = st->xm6_patch_count;

    z52_pcnnp_tick();

    assert(g_fs_open_calls == 0u);
    assert(g_fs_read_calls == 0u);
    assert(g_dma_calls == 0u);
    assert(g_xm6_cleans == clean_before);
    assert(st->xm6_patch_count == patch_before);
    assert_pool_untouched();

    run_loader();

    assert(st->sd_scan_done == 1u);
    assert(st->sd_verified_mask == 3u);
    assert(st->sd_loaded_mask == 0u);
    assert(st->sd_reject_mask == 0u);
    assert(st->sd_corrupt_mask == 0u);
    assert(st->last_error == Z52_PCNNP_ERR_NOT_QUIESCED);

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_NOT_QUIESCED);
    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_NOT_QUIESCED);

    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(st->sd_slot_bytes[1] == MOCK_SLOT_CAP);

    assert(g_open_count[0] == 1u);
    assert(g_open_count[1] == 1u);
    assert(g_fs_open_calls == 2u);
    assert(g_dma_calls == 0u);
    assert(g_commit_cleans == 0u);
    assert_pool_untouched();

    /* A new scan must discard every stale slot result. */
    st->sd_slot_err[9] = Z52_PCNNP_ERR_BAD_CRC;
    st->sd_slot_bytes[9] = 999u;
    st->sd_corrupt_mask = 1u << 9u;
    st->sd_loaded_mask = 1u << 9u;
    st->sd_reject_mask = 1u << 9u;

    g_file_mask = 0u;
    run_loader();

    assert(st->sd_verified_mask == 0u);
    assert(st->sd_loaded_mask == 0u);
    assert(st->sd_reject_mask == 0u);
    assert(st->sd_corrupt_mask == 0u);
    assert(st->last_error == Z52_PCNNP_ERR_OK);

    for (uint32_t i = 0u; i < 10u; ++i) {
        assert(st->sd_slot_bytes[i] == 0u);
        assert(st->sd_slot_err[i] == 0u);
    }

    reset_io();

    st->allow_npu_write = 1u;
    g_file_mask = 3u;
    g_dma_ch_tbl_ptr = 0ULL;

    run_loader();

    assert(st->sd_verified_mask == 3u);
    assert(st->sd_loaded_mask == 0u);
    assert(st->sd_reject_mask == 3u);
    assert(st->last_error == Z52_PCNNP_ERR_NO_DMA_CH);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_NO_DMA_CH);
    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_NO_DMA_CH);
    assert(g_fs_open_calls == 2u);
    assert(g_dma_calls == 0u);
    assert(g_commit_cleans == 0u);
    assert_pool_untouched();

    reset_io();

    g_file_mask = 1u;
    g_dma_ch_tbl[2] = FW_PCNNP_DMA_CH_BIAS - 1u;

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_NO_DMA_CH);
    assert(g_dma_calls == 0u);
    assert(g_commit_cleans == 0u);
    assert_pool_untouched();

    reset_io();

    g_file_mask = 1u;
    g_dma_ch_tbl_ptr = ADDR(g_dma_ch_tbl) + 8u;

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_NO_DMA_CH);
    assert_pool_untouched();
}

static void test_commit_and_partial_rollback(void) {
    reset_io();

    volatile z52_pcnnp_af_state_t *st = state();

    st->allow_npu_write = 1u;
    g_file_mask = 0xFu;

    g_fail_slot = 1u;
    g_fail_pass = 2u;
    g_fail_at = 4096u;

    run_loader();

    assert(st->sd_verified_mask == 0x3u);
    assert(st->sd_loaded_mask == 0x1u);
    assert(st->sd_reject_mask == 0xEu);
    assert(st->sd_corrupt_mask == 0u);

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_OK);
    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_IO_FAIL);
    assert(st->sd_slot_err[2] == Z52_PCNNP_ERR_BAD_CRC);
    assert(st->sd_slot_err[3] == Z52_PCNNP_ERR_BAD_PADDING);

    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(st->sd_slot_bytes[1] == 0u);
    assert(st->sd_slot_bytes[2] == 0u);
    assert(st->sd_slot_bytes[3] == 0u);

    assert(g_open_count[0] == 2u);
    assert(g_open_count[1] == 2u);
    assert(g_open_count[2] == 1u);
    assert(g_open_count[3] == 1u);

    assert(g_fs_open_calls == 6u);

    /* Z8M1 is reconstructed as an exact stock-format PCNNP image. */
    assert(memcmp(slot_dst(0), g_rom_slot0, MOCK_HDR_END) == 0);

    assert(memcmp(
        slot_dst(0) + MOCK_HDR_END,
        g_sd_slot0 + 0x40u,
        MOCK_PAYLOAD) == 0);

    for (uint32_t i = MOCK_SLOT_CAP - MOCK_PADDING;
         i < MOCK_SLOT_CAP; ++i) {
        assert(slot_dst(0)[i] == 0u);
    }

    /* Only the genuinely partial second pass required rollback. */
    assert(g_dma_calls == 1u);
    assert(g_last_dma_ch == 8u);
    assert(g_last_dma_dst == ADDR(slot_dst(1)));
    assert(g_last_dma_src == ADDR(g_rom_slot1));
    assert(g_last_dma_len == MOCK_SLOT_CAP);
    assert(g_mutated_before_rollback == 1u);

    assert(memcmp(slot_dst(1), g_rom_slot1, MOCK_SLOT_CAP) == 0);
    assert(memcmp(slot_dst(2), g_rom[2], MOCK_SLOT_CAP) == 0);
    assert(memcmp(slot_dst(3), g_rom[3], MOCK_SLOT_CAP) == 0);

    const uint32_t previous_opens = g_fs_open_calls;
    const uint32_t previous_cleans = g_xm6_cleans;
    const uint32_t previous_patches = st->xm6_patch_count;

    memcpy(g_pool_snapshot, g_npu_pool, sizeof(g_npu_pool));

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();

    assert(st->sd_restore_pending == 1u);
    assert(st->sd_loaded_mask == 1u);

    assert(g_fs_open_calls == previous_opens);
    assert(g_xm6_cleans == previous_cleans);
    assert(st->xm6_patch_count == previous_patches);
    assert_pool_untouched();

    /* Simulate the real stock loader between before and after hooks. */
    uint64_t regs[8] = {0};

    g_loader_step = 0u;
    z52_pcnnp_load_before(regs);
    restore_stock_pool();
    g_loader_step = 15u;
    z52_pcnnp_load_after(regs);

    assert(st->sd_restore_pending == 0u);
    assert(st->sd_loaded_mask == 0u);
    assert(st->sd_verified_mask == 0u);
    assert(st->sd_reject_mask == 0u);
    assert(st->sd_corrupt_mask == 0u);
    assert(st->sd_scan_done == 0u);

    for (uint32_t i = 0u; i < 10u; ++i) {
        assert(st->sd_slot_bytes[i] == 0u);
        assert(st->sd_slot_err[i] == 0u);
    }

    assert(memcmp(slot_dst(0), g_rom_slot0, MOCK_SLOT_CAP) == 0);
    assert(g_fs_open_calls == previous_opens);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);
}

static void test_io_and_mutation_failures(void) {
    volatile z52_pcnnp_af_state_t *st = state();

    st->allow_npu_write = 1u;

    /* Raw PCNNP full success. */
    reset_io();
    g_file_mask = 2u;
    run_loader();

    assert(st->sd_loaded_mask == 2u);
    assert(st->sd_verified_mask == 2u);
    assert(st->sd_reject_mask == 0u);
    assert(st->last_error == Z52_PCNNP_ERR_OK);
    assert(memcmp(slot_dst(1), g_sd_slot1, MOCK_SLOT_CAP) == 0);
    assert(g_dma_calls == 0u);

    /* Pass 1 short read, zero destination writes and zero rollback. */
    reset_io();
    g_file_mask = 2u;
    g_fail_slot = 1u;
    g_fail_pass = 1u;
    g_fail_at = 256u;
    g_short_read = 1u;

    run_loader();

    assert(st->sd_verified_mask == 0u);
    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_dma_calls == 0u);
    assert_pool_untouched();

    /* Pass 2 short read after an actual committed prefix. */
    reset_io();
    g_file_mask = 1u;
    g_fail_slot = 0u;
    g_fail_pass = 2u;
    g_fail_at = 2048u;
    g_short_read = 1u;

    run_loader();

    assert(st->sd_verified_mask == 1u);
    assert(st->sd_loaded_mask == 0u);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Raw payload mutation between passes must be detected by CRC. */
    reset_io();
    g_file_mask = 2u;
    g_mutate_slot = 1u;
    g_mutate_offset = 5000u;

    run_loader();

    assert(st->sd_verified_mask == 2u);
    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_BAD_CRC);
    assert(st->sd_loaded_mask == 0u);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Z8M1 payload mutation after verification. */
    reset_io();
    g_file_mask = 1u;
    g_mutate_slot = 0u;
    g_mutate_offset = 8192u;

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_BAD_CRC);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Header revalidation in Pass 2. */
    reset_io();
    g_file_mask = 2u;
    g_mutate_slot = 1u;
    g_mutate_offset = 0x34u;

    run_loader();

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_SHAPE_MISMATCH);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Padding is checked in both passes. */
    reset_io();
    g_file_mask = 2u;
    g_mutate_slot = 1u;
    g_mutate_offset = MOCK_SLOT_CAP - 1u;

    run_loader();

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_BAD_PADDING);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Pass 1 mount generation change. */
    reset_io();
    g_file_mask = 1u;
    g_change_gen_slot = 0u;
    g_change_gen_pass = 1u;
    g_change_gen_at = 256u;

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_IO_FAIL);
    assert(st->sd_verified_mask == 0u);
    assert(g_dma_calls == 0u);
    assert_pool_untouched();

    /* Pass 2 mount generation change with another mounted card present. */
    reset_io();
    g_file_mask = 2u;
    g_drive_b_gen = 3u;
    g_change_gen_slot = 1u;
    g_change_gen_pass = 2u;
    g_change_gen_at = 2048u;

    run_loader();

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_IO_FAIL);
    assert(st->sd_verified_mask == 2u);
    assert(g_source_switch_attempts == 0u);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* File size changes between passes. */
    reset_io();
    g_file_mask = 1u;
    g_change_size_slot = 0u;

    run_loader();

    assert(st->sd_verified_mask == 1u);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Reopen failure cannot fall back to another drive. */
    reset_io();
    g_file_mask = 2u;
    g_drive_b_gen = 1u;
    g_bad_open_slot = 1u;

    run_loader();

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_open_count[1] == 1u);
    assert(g_source_switch_attempts == 0u);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* Close errors are commit failures too. */
    reset_io();
    g_file_mask = 1u;
    g_close_fail_slot = 0u;

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_dma_calls == 1u);
    assert_pool_untouched();

    /* A file longer than the pinned stat result must fail exact EOF. */
    reset_io();
    g_file_mask = 2u;
    g_extra_byte_slot = 1u;

    run_loader();

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_IO_FAIL);
    assert(st->sd_verified_mask == 0u);
    assert(g_dma_calls == 0u);
    assert_pool_untouched();

    /* A valid container for a different slot must be rejected. */
    reset_io();
    g_file_mask = 1u;

    put32(g_sd_slot0 + 0x08u, 1u);
    seal_z8m1_header(g_sd_slot0);

    run_loader();

    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_SHAPE_MISMATCH);
    assert(g_dma_calls == 0u);
    assert_pool_untouched();

    /* A failed rollback must identify even a final-byte mismatch. */
    reset_io();

    g_file_mask = 0xEu;
    g_fail_slot = 1u;
    g_fail_pass = 2u;
    g_fail_at = 4096u;
    g_dma_fail = 1u;

    run_loader();

    assert(g_dma_calls == 1u);
    assert(g_mutated_before_rollback == 1u);

    assert(st->sd_corrupt_mask == 2u);
    assert(st->sd_reject_mask == 0xEu);
    assert(st->sd_loaded_mask == 0u);

    assert(st->sd_slot_err[1] == Z52_PCNNP_ERR_ROLLBACK_FAIL);
    assert(st->sd_slot_err[2] == Z52_PCNNP_ERR_BAD_CRC);
    assert(st->sd_slot_err[3] == Z52_PCNNP_ERR_BAD_PADDING);

    assert(st->last_error == Z52_PCNNP_ERR_ROLLBACK_FAIL);
    assert(st->sd_slot_bytes[1] == 0u);

    assert(memcmp(
        slot_dst(1), g_rom_slot1, MOCK_SLOT_CAP - 1u) == 0);

    assert(slot_dst(1)[MOCK_SLOT_CAP - 1u] !=
           g_rom_slot1[MOCK_SLOT_CAP - 1u]);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();

    assert(st->sd_restore_pending == 1u);

    restore_stock_pool();
    run_loader();

    assert(st->sd_corrupt_mask == 0u);
    assert(st->sd_restore_pending == 0u);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);
}

static void test_drive_and_qsd_sources(void) {
    volatile z52_pcnnp_af_state_t *st = state();

    st->allow_npu_write = 1u;

    /* B-only file with A also mounted. */
    reset_io();

    g_file_mask = 2u;
    g_file_drive[1] = 'B';
    g_drive_b_gen = 5u;

    run_loader();

    assert(st->sd_loaded_mask == 2u);
    assert(g_open_count[1] == 2u);
    assert(g_source_switch_attempts == 0u);
    assert(memcmp(slot_dst(1), g_sd_slot1, MOCK_SLOT_CAP) == 0);

    /* Even mount generations cannot be selected. */
    reset_io();

    g_file_mask = 3u;
    g_drive_a_gen = 2u;
    g_drive_b_gen = 4u;

    run_loader();

    assert(g_fs_open_calls == 0u);
    assert(st->sd_verified_mask == 0u);
    assert_pool_untouched();

    /* QSD2 shadows the corresponding real-card path. */
    reset_io();

    g_file_mask = 1u;
    g_drive_q_gen = 3u;

    g_qsd2.magic = Z52_QEMU_VFS_MAGIC;
    g_qsd2.count = 1u;
    g_qsd2.generation = 7u;
    g_qsd2.entries[0].flags = Z52_QEMU_VFS_FLAG_VALID;
    g_qsd2.entries[0].payload_va = ADDR(g_sd_slot0);
    g_qsd2.entries[0].payload_size = MOCK_Z_SIZE;

    strcpy(
        g_qsd2.entries[0].rel_path,
        "z52/pcnnp/slot00.pcn");

    run_loader();

    assert(st->sd_verified_mask == 1u);
    assert(st->sd_loaded_mask == 1u);
    assert(g_fs_open_calls == 0u);
    assert(g_dma_calls == 0u);

    assert(memcmp(
        slot_dst(0) + MOCK_HDR_END,
        g_sd_slot0 + 0x40u,
        MOCK_PAYLOAD) == 0);

    /* A pinned QSD2 directory generation cannot change. */
    pcnnp_source_t source;

    assert(pcnnp_select_source(&source, 0u) == 1);
    assert(source.kind == PCNNP_SOURCE_QSD2);
    assert(pcnnp_source_current(&source) == 1u);

    g_qsd2.generation++;

    assert(pcnnp_source_current(&source) == 0u);
    assert(pcnnp_source_open(&source) == Z52_PCNNP_ERR_IO_FAIL);

    /* QSD1 external payload. */
    reset_io();

    g_drive_q_gen = 1u;
    g_qsd1.box.magic = Z52_QEMU_SD_MAGIC;
    g_qsd1.box.flags = Z52_QEMU_SD_FLAG_READY;
    g_qsd1.box.payload_va = ADDR(g_sd_slot1);
    g_qsd1.box.payload_size = MOCK_SLOT_CAP;

    strcpy(g_qsd1.box.rel_path, "Z52\\PCNNP\\SLOT01.PCN");

    run_loader();

    assert(st->sd_verified_mask == 2u);
    assert(st->sd_loaded_mask == 2u);
    assert(g_fs_open_calls == 0u);
    assert(memcmp(slot_dst(1), g_sd_slot1, MOCK_SLOT_CAP) == 0);

    assert(pcnnp_select_source(&source, 1u) == 1);
    assert(source.kind == PCNNP_SOURCE_QSD1);

    g_qsd1.box.payload_va = ADDR(g_rom_slot1);

    assert(pcnnp_source_current(&source) == 0u);

    /* QSD1 inline staging with a smaller, valid stock-format model. */
    reset_io();

    const uint32_t small_total = 0x2000u;
    const uint32_t small_payload =
        small_total - MOCK_HDR_END - MOCK_PADDING;

    memset(g_rom_slot0, 0, MOCK_SLOT_CAP);

    build_pcnnp_hdr(
        g_rom_slot0, 0x60000u,
        MOCK_HDR_END, small_payload, small_total);

    memcpy(slot_dst(0), g_rom_slot0, MOCK_SLOT_CAP);

    build_z8m1(
        g_qsd1.inline_data, 0u, small_payload, 0x77u);

    g_drive_q_gen = 1u;
    g_qsd1.box.magic = Z52_QEMU_SD_MAGIC;
    g_qsd1.box.flags = Z52_QEMU_SD_FLAG_READY;
    g_qsd1.box.payload_va = 0ULL;
    g_qsd1.box.payload_size = 0x40u + small_payload;

    strcpy(g_qsd1.box.rel_path, "Z52\\PCNNP\\SLOT00.PCN");

    run_loader();

    assert(st->sd_verified_mask == 1u);
    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_slot_bytes[0] == small_total);
    assert(g_fs_open_calls == 0u);

    assert(memcmp(slot_dst(0), g_rom_slot0, MOCK_HDR_END) == 0);

    assert(memcmp(
        slot_dst(0) + MOCK_HDR_END,
        g_qsd1.inline_data + 0x40u,
        small_payload) == 0);

    for (uint32_t i = small_total - MOCK_PADDING;
         i < small_total; ++i) {
        assert(slot_dst(0)[i] == 0u);
    }

    /* The bytes beyond stock_tot must remain unchanged. */
    assert(memcmp(
        slot_dst(0) + small_total,
        g_rom_slot0 + small_total,
        MOCK_SLOT_CAP - small_total) == 0);

    /* Oversized inline staging must fail before dereferencing it. */
    reset_io();

    g_drive_q_gen = 1u;
    g_qsd1.box.magic = Z52_QEMU_SD_MAGIC;
    g_qsd1.box.flags = Z52_QEMU_SD_FLAG_READY;
    g_qsd1.box.payload_va = 0ULL;
    g_qsd1.box.payload_size = Z52_QEMU_STAGING_INLINE_MAX + 1u;

    strcpy(g_qsd1.box.rel_path, "Z52\\PCNNP\\SLOT00.PCN");

    run_loader();

    assert(st->sd_verified_mask == 0u);
    assert(st->sd_reject_mask == 1u);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_IO_FAIL);
    assert(g_dma_calls == 0u);
    assert_pool_untouched();

    /* Disabled QSD2 entries allow a real-card source to be selected. */
    reset_io();

    g_file_mask = 1u;
    g_drive_q_gen = 1u;
    g_qsd2.magic = Z52_QEMU_VFS_MAGIC;
    g_qsd2.count = 1u;
    g_qsd2.generation = 1u;

    g_qsd2.entries[0].flags =
        Z52_QEMU_VFS_FLAG_VALID | Z52_QEMU_VFS_FLAG_DISABLED;

    g_qsd2.entries[0].payload_va = ADDR(g_sd_slot0);
    g_qsd2.entries[0].payload_size = MOCK_Z_SIZE;

    strcpy(g_qsd2.entries[0].rel_path, "Z52\\PCNNP\\SLOT00.PCN");

    run_loader();

    assert(st->sd_loaded_mask == 1u);
    assert(g_open_count[0] == 2u);
}

static void fresh_boot(uint32_t mode) {
    memset(g_state_mem, 0, sizeof(g_state_mem));
    g_feature_enabled = 1;
    g_persist_ok = 1;
    g_persist_val = mode;
    g_cpu_id = 0u;
    g_is_recording = 0;
    g_dcache_cleans = 0u;
    g_xm6_cleans = 0u;
    setup_xm6();
    z52_pcnnp_init();

    assert(state()->version == 3u);
    assert(state()->xm6_elf_loaded == 0u);
    assert(state()->xm6_backup_ready == 0u);
    assert(state()->xm6_patch_count == 0u);
    assert(state()->allow_npu_write == 0u);
}

static void reset_io_counts(void) {
    assert(g_pending_inv == NULL);
    assert(g_last_clean_inv_ptr == NULL);
    g_fs_stat_calls = 0u;
    g_fs_open_attempts = 0u;
    g_fs_open_calls = 0u;
    g_fs_read_calls = 0u;
    g_fs_close_calls = 0u;
    g_dma_calls = 0u;
    g_commit_cleans = 0u;
    g_dcache_clean_inv_calls = 0u;
}

static void assert_no_io_or_writes(void) {
    assert(g_fs_stat_calls == 0u);
    assert(g_fs_open_attempts == 0u);
    assert(g_fs_open_calls == 0u);
    assert(g_fs_read_calls == 0u);
    assert(g_fs_close_calls == 0u);
    assert(g_dma_calls == 0u);
    assert(g_commit_cleans == 0u);
    assert(g_dcache_clean_inv_calls == 0u);
    assert_pool_untouched();
}

static void test_loader_15_step_gate(void) {
    reset_io();
    fresh_boot(Z52_PCNNP_MODE_SD_STOCK);

    volatile z52_pcnnp_af_state_t *st = state();
    uint64_t regs[8] = {0};

    st->allow_npu_write = 1u;
    g_file_mask = 1u;
    st->sd_loaded_mask = 2u;
    st->sd_verified_mask = 6u;
    st->sd_corrupt_mask = 8u;
    st->sd_reject_mask = 8u;
    st->sd_restore_pending = 1u;
    st->sd_rescan_req = 1u;
    st->sd_slot_bytes[1] = 1234u;
    st->sd_slot_err[3] = Z52_PCNNP_ERR_BAD_CRC;

    run_loader_steps(0u, 7u);

    assert(st->pcnnp_load_calls == 1u);
    assert(st->pcnnp_load_completed == 0u);
    assert(st->load_step_skips == 1u);
    assert(st->load_step_valid[0] == 0u);
    assert(st->sd_loaded_mask == 2u);
    assert(st->sd_verified_mask == 6u);
    assert(st->sd_corrupt_mask == 8u);
    assert(st->sd_reject_mask == 8u);
    assert(st->sd_restore_pending == 1u);
    assert(st->sd_rescan_req == 1u);
    assert(st->sd_slot_bytes[1] == 1234u);
    assert(st->sd_slot_err[3] == Z52_PCNNP_ERR_BAD_CRC);
    assert_no_io_or_writes();

    run_loader_steps(7u, 15u);

    assert(st->pcnnp_load_calls == 2u);
    assert(st->pcnnp_load_completed == 1u);
    assert(st->load_step_skips == 1u);
    assert(st->load_step_before[0] == 7u);
    assert(st->load_step_valid[0] == 0u);
    assert(st->sd_rescan_req == 0u);
    assert(st->sd_scan_done == 1u);
    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_verified_mask == 1u);
    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(g_open_count[0] == 2u);
    assert(g_fs_read_calls != 0u);
    assert(memcmp(slot_dst(0) + MOCK_HDR_END,
                  g_sd_slot0 + 0x40u, MOCK_PAYLOAD) == 0);

    memcpy(g_pool_snapshot, g_npu_pool, sizeof(g_npu_pool));
    reset_io_counts();

    const uint32_t modes[] = {
        Z52_PCNNP_MODE_SD_STOCK, Z52_PCNNP_MODE_STOCK
    };

    for (uint32_t i = 0u; i < 2u; ++i) {
        z52_pcnnp_menu_pick(modes[i]);
        st->sd_restore_pending = 1u;
        st->sd_rescan_req = 1u;
        st->sd_corrupt_mask = 4u;
        st->sd_slot_err[2] = Z52_PCNNP_ERR_BAD_CRC;

        run_loader_steps(15u, 15u);

        assert(st->mode == modes[i]);
        assert(st->pcnnp_load_completed == 1u);
        assert(st->load_step_skips == 2u + i);
        assert(st->sd_loaded_mask == 1u);
        assert(st->sd_verified_mask == 1u);
        assert(st->sd_corrupt_mask == 4u);
        assert(st->sd_restore_pending == 1u);
        assert(st->sd_rescan_req == 1u);
        assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
        assert(st->sd_slot_err[2] == Z52_PCNNP_ERR_BAD_CRC);
        assert_no_io_or_writes();
    }

    /* An unmatched after-hook must reject even a plausible stale step. */
    st->load_step_before[0] = 7u;
    assert(st->load_step_valid[0] == 0u);
    g_loader_step = 15u;
    z52_pcnnp_load_after(regs);

    assert(st->pcnnp_load_calls == 5u);
    assert(st->load_step_skips == 4u);
    assert(st->pcnnp_load_completed == 1u);
    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_restore_pending == 1u);
    assert_no_io_or_writes();

    /* Interleave two CPUs with different captured loader steps. */
    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);
    g_cpu_id = 0u;
    g_loader_step = 7u;
    z52_pcnnp_load_before(regs);

    g_cpu_id = 2u;
    g_loader_step = 15u;
    z52_pcnnp_load_before(regs);

    assert(st->load_step_before[0] == 7u);
    assert(st->load_step_before[2] == 15u);
    assert(st->load_step_valid[0] == 1u);
    assert(st->load_step_valid[2] == 1u);

    z52_pcnnp_load_after(regs);
    assert(st->load_step_valid[2] == 0u);
    assert(st->load_step_valid[0] == 1u);
    assert(st->load_step_skips == 5u);
    assert(st->pcnnp_load_completed == 1u);
    assert_no_io_or_writes();

    g_cpu_id = 0u;
    z52_pcnnp_load_after(regs);
    assert(st->load_step_valid[0] == 0u);
    assert(st->load_step_valid[2] == 0u);
    assert(st->pcnnp_load_calls == 7u);
    assert(st->pcnnp_load_completed == 2u);
    assert(st->load_step_skips == 5u);
    assert(st->sd_loaded_mask == 1u);
    assert(g_fs_read_calls != 0u);
    assert(g_fs_open_calls == g_fs_close_calls);
    assert(st->sd_busy == 0u);
}

static void test_header_prefix_alignment_and_civac(void) {
    reset_io();
    g_file_mask = 1u;

    pcnnp_source_t source = {0};
    uint8_t buf[320] ALIGNED64 = {0};
    uint32_t got = 0u;

    assert(pcnnp_select_source(&source, 0u) == 1);
    assert(source.kind == PCNNP_SOURCE_SD);
    assert(pcnnp_source_open(&source) == Z52_PCNNP_ERR_OK);
    assert(source.offset == 0u);

#define BAD_PREFIX(src, dst, cap, out) \
    assert(pcnnp_read_header_prefix((src), (dst), (cap), (out)) \
           == Z52_FS_ERR_ARG)

    BAD_PREFIX(&source, buf + 1u, 256u, &got);
    BAD_PREFIX(&source, buf + 32u, 256u, &got);
    BAD_PREFIX(&source, buf, 100u, &got);
    BAD_PREFIX(&source, buf, 255u, &got);
    BAD_PREFIX(&source, buf, 0u, &got);
    BAD_PREFIX(&source, buf, PCNNP_BOUNCE_BYTES + 64u, &got);
    BAD_PREFIX(NULL, buf, 256u, &got);
    BAD_PREFIX(&source, NULL, 256u, &got);
    BAD_PREFIX(&source, buf, 256u, NULL);

#undef BAD_PREFIX

    assert(source.offset == 0u);
    assert(g_fs_read_calls == 0u);
    assert(g_dcache_clean_inv_calls == 0u);
    assert(g_last_clean_inv_ptr == NULL);
    assert(g_pending_inv == NULL);

    assert(pcnnp_read_header_prefix(
        &source, buf, 256u, &got) == Z52_FS_OK);

    assert(got == 256u);
    assert(source.offset == 256u);
    assert(g_read_offset[0] == 256u);
    assert(memcmp(buf, g_sd_slot0, 256u) == 0);
    assert(g_fs_read_calls == 1u);
    assert(g_dcache_clean_inv_calls == 2u);
    assert(g_last_clean_inv_ptr == NULL);
    assert(g_pending_inv == NULL);
    assert(fw_fs_close(source.fd) == 0);
}

static void test_cold_boot_engine_a(void) {
    volatile z52_pcnnp_af_state_t *st = state();
    const uint64_t animal = ADDR(g_xm6_dram) + 0x17A8u;
    const uint64_t vehicle = ADDR(g_xm6_dram) + 0xD388u;
    uint8_t *entry = g_mmu_tbl + 0x60u * 0x18u;

    fresh_boot(Z52_PCNNP_MODE_STOCK);
    z52_pcnnp_tick();

    assert(st->xm6_elf_loaded == 0u);
    assert(st->xm6_backup_ready == 0u);
    assert(st->xm6_patch_count == 0u);
    assert(st->xm6_animal_eff_va == 0ULL);
    assert(st->xm6_vehicle_eff_va == 0ULL);
    assert(g_dcache_cleans == 0u);
    assert(memcmp(g_xm6_dram, g_xm6_stock, sizeof(g_xm6_dram)) == 0);

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_HIGH_SENS);

    assert(st->xm6_elf_loaded == 1u);
    assert(st->xm6_backup_ready == 1u);
    assert(st->xm6_foreign == 0u);
    assert(st->xm6_patch_count == 1u);
    assert(st->applied_mode == Z52_PCNNP_MODE_HIGH_SENS);
    assert(pcnnp_rd16(animal) == 820u);
    assert(pcnnp_rd16(vehicle) == 850u);
    assert(g_xm6_cleans == 2u);

    fresh_boot(Z52_PCNNP_MODE_STRICT);
    z52_pcnnp_tick();

    assert(st->xm6_elf_loaded == 1u);
    assert(st->xm6_backup_ready == 1u);
    assert(st->xm6_patch_count == 1u);
    assert(st->applied_mode == Z52_PCNNP_MODE_STRICT);
    assert(pcnnp_rd16(animal) == 965u);
    assert(pcnnp_rd16(vehicle) == 995u);
    assert(g_xm6_cleans == 2u);

    fresh_boot(Z52_PCNNP_MODE_HIGH_SENS);
    put16(entry + 0x10u, 0u);
    z52_pcnnp_tick();

    assert(st->xm6_foreign == 0u);
    assert(st->xm6_elf_loaded == 0u);
    assert(st->xm6_backup_ready == 0u);
    assert(st->xm6_patch_count == 0u);
    assert(g_dcache_cleans == 0u);
    assert(memcmp(g_xm6_dram, g_xm6_stock, sizeof(g_xm6_dram)) == 0);

    put16(entry + 0x10u, 1u);
    z52_pcnnp_tick();

    assert(st->xm6_foreign == 0u);
    assert(st->xm6_elf_loaded == 1u);
    assert(st->xm6_backup_ready == 1u);
    assert(st->xm6_patch_count == 1u);
    assert(pcnnp_rd16(animal) == 820u);
    assert(pcnnp_rd16(vehicle) == 850u);

    fresh_boot(Z52_PCNNP_MODE_STRICT);
    g_xm6_dram[0xD3A8u + 8u] ^= 1u;
    uint8_t snapshot[sizeof(g_xm6_dram)];
    memcpy(snapshot, g_xm6_dram, sizeof(snapshot));

    z52_pcnnp_tick();

    assert(st->xm6_foreign == 1u);
    assert(st->xm6_elf_loaded == 0u);
    assert(st->xm6_backup_ready == 0u);
    assert(st->xm6_patch_count == 0u);
    assert(g_dcache_cleans == 0u);
    assert(memcmp(snapshot, g_xm6_dram, sizeof(snapshot)) == 0);

    fresh_boot(Z52_PCNNP_MODE_SD_STOCK);
    z52_pcnnp_tick();
    assert(st->xm6_elf_loaded == 0u);
    assert(st->xm6_backup_ready == 0u);
    assert(st->xm6_patch_count == 0u);
    assert(g_dcache_cleans == 0u);
    assert(memcmp(g_xm6_dram, g_xm6_stock, sizeof(g_xm6_dram)) == 0);
}

static void test_recording_gate(void) {
    reset_io();
    fresh_boot(Z52_PCNNP_MODE_SD_STOCK);

    volatile z52_pcnnp_af_state_t *st = state();
    st->allow_npu_write = 1u;
    g_file_mask = 1u;
    g_is_recording = 0;

    run_loader();

    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_verified_mask == 1u);
    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_OK);
    assert(st->sd_rec_skips == 0u);
    assert(st->last_error == Z52_PCNNP_ERR_OK);
    assert(g_open_count[0] == 2u);
    assert(memcmp(slot_dst(0) + MOCK_HDR_END,
                  g_sd_slot0 + 0x40u, MOCK_PAYLOAD) == 0);

    memcpy(g_pool_snapshot, g_npu_pool, sizeof(g_npu_pool));
    reset_io_counts();
    g_is_recording = 1;

    run_loader_steps(0u, 15u);

    assert_no_io_or_writes();
    assert(st->pcnnp_load_completed == 2u);
    assert(st->sd_rec_skips == 1u);
    assert(st->last_error == Z52_PCNNP_ERR_RECORDING);
    assert(st->sd_scan_done == 1u);
    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_verified_mask == 1u);
    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_OK);

    st->last_error = Z52_PCNNP_ERR_ROLLBACK_FAIL;
    run_loader_steps(0u, 15u);

    assert_no_io_or_writes();
    assert(st->pcnnp_load_completed == 3u);
    assert(st->sd_rec_skips == 2u);
    assert(st->last_error == Z52_PCNNP_ERR_ROLLBACK_FAIL);
    assert(st->sd_loaded_mask == 1u);
    assert(st->sd_verified_mask == 1u);
    assert(st->sd_slot_bytes[0] == MOCK_SLOT_CAP);
    assert(st->sd_slot_err[0] == Z52_PCNNP_ERR_OK);

    g_is_recording = 0;
}

int main(void) {
    test_crc_and_validators();
    test_xm6();

    z52_pcnnp_menu_pick(Z52_PCNNP_MODE_SD_STOCK);

    test_destination_bounds();
    test_default_latch_and_dma();
    test_commit_and_partial_rollback();
    test_io_and_mutation_failures();
    test_drive_and_qsd_sources();
    test_loader_15_step_gate();
    test_header_prefix_alignment_and_civac();
    test_cold_boot_engine_a();
    test_recording_gate();

    assert(g_last_clean_inv_ptr == NULL);
    assert(state()->xm6_busy == 0u);
    assert(state()->sd_busy == 0u);
    assert(g_pending_inv == NULL);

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

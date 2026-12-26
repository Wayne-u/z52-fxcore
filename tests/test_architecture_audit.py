"""Comprehensive regression tests for Loader boundary, persistence, N-RAW safe save, and module isolation."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, resolve_features
from firmware.z52_c120.symbols import CAVE_CODE_START, FW_FUNCS, STATE_RAM_VA
from tests.helpers import compile_and_run_host_c, prepare_target_gen_dir
from z52patch import PatchBuilder
from z52patch.builder import RUNTIME_INCLUDE_DIRS, RamAllocator
from z52patch.linker import compile_and_link
from z52patch.manifest import compute_loader_abi_hash
from z52patch.slots import (
    LOADER_ABI_VERSION,
    LOADER_BEFORE_ONLY_MASK,
    LOADER_CALL_SITES,
    LOADER_HOOK_SLOTS,
    LOADER_MAX_SLOTS,
    LOADER_SLOT_BY_ID,
    LOADER_VALID_SLOT_MASK,
    RESIDENT_LOADER_SOURCES,
    compute_slot_valid_mask,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    slots_for_profile,
)
from z52patch.wl_patch import WL_LOAD_VA

ROOT = Path(__file__).resolve().parent.parent
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


class TestLoaderBoundary(unittest.TestCase):
    """Section 6A: Frozen Loader v3 boundary, ABI v3, 62/128 sparse logical / 109 physical sites, and FAT32 fallback."""

    def test_canonical_v3_62_logical_109_physical_slots_and_semantics(self) -> None:
        rel_slots = slots_for_profile("release")
        dbg_slots = slots_for_profile("debug")
        rel_sites = tuple(site for s in rel_slots for site in s.sites)
        dbg_sites = tuple(site for s in dbg_slots for site in s.sites)
        self.assertEqual(LOADER_ABI_VERSION, 3)
        self.assertEqual(LOADER_MAX_SLOTS, 128)
        self.assertEqual(len(rel_slots), 62)
        self.assertEqual(len(rel_sites), 109)
        self.assertEqual(len(dbg_slots), 76)
        self.assertEqual(len(dbg_sites), 144)
        self.assertEqual(len(LOADER_HOOK_SLOTS), 76)
        self.assertEqual(len(LOADER_CALL_SITES), 144)

        ids = [s.id for s in rel_slots]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), 62)
        self.assertEqual(compute_slot_valid_mask(rel_slots).bit_count(), 62)
        self.assertEqual(LOADER_VALID_SLOT_MASK.bit_count(), 76)

        # Slot 19 must call stock og_plan_type_mov directly (no resident 6K fallback)
        slot19 = LOADER_SLOT_BY_ID[19]
        self.assertEqual(slot19.name, "og_plan_type_mov")
        self.assertEqual(slot19.mode, "single")
        self.assertEqual(slot19.orig_sym, "fw_og_plan_type_mov")
        self.assertEqual(slot19.sites[0].call_va, 0x4103BB48)
        self.assertEqual(slot19.sites[0].orig_callee, 0x4103E540)
        self.assertEqual(slot19.sites[0].kind, "b_call")

        # Slot 62 must be generic settings_save; slot 63 is hud_assist_slot45_commit; slot 24 is a sparse hole
        slot62 = LOADER_SLOT_BY_ID[62]
        self.assertEqual(slot62.name, "settings_save")
        self.assertEqual(slot62.mode, "single")
        self.assertEqual(slot62.sites[0].call_va, 0x40FE6AB8)
        self.assertEqual(slot62.sites[0].orig_callee, 0x40D6F958)
        self.assertEqual(slot62.sites[0].kind, "bl")
        self.assertIn(63, LOADER_SLOT_BY_ID)
        self.assertEqual(LOADER_SLOT_BY_ID[63].name, "hud_assist_slot45_commit")
        self.assertNotIn(24, LOADER_SLOT_BY_ID)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 24) & 1, 0)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 62) & 1, 1)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 63) & 1, 1)

        # Verify all 9 shared existing slots keep exact minimum v1 IDs
        for exp_id, exp_name, exp_sites in (
            (2, "nraw_rate", 3),
            (6, "og_active", 3),
            (8, "og_coded", 2),
            (11, "og_reduced", 5),
            (16, "og_plan", 2),
            (20, "og_dims", 5),
            (28, "og_cls", 17),
            (45, "og_budget", 2),
            (47, "og_nraw_hdr", 2),
        ):
            s = LOADER_SLOT_BY_ID[exp_id]
            self.assertEqual(s.name, exp_name)
            self.assertEqual(s.mode, "shared")
            self.assertEqual(len(s.sites), exp_sites)

        # Verify 7 new verified still/precapture slots in sparse IDs 30..36 (10 physical sites)
        for exp_id, exp_name, exp_mode, exp_kind, exp_sites in (
            (30, "tdec_e_rel", "single", "cond_skip", 1),
            (31, "frame_dtor_e", "single", "cond_skip", 1),
            (32, "still_reserve", "single", "call", 1),
            (33, "file_prep", "shared", "call", 2),
            (34, "file_write", "shared", "call", 2),
            (35, "fe_be_handoff", "single", "call", 1),
            (36, "precap_submit", "shared", "call", 2),
            (37, "flag_pred_eval", "single", "cond_skip", 1),
            (38, "qual_menu_hide", "single", "call", 1),
            (39, "imenu_qual_lcd", "single", "cond_skip", 1),
            (40, "imenu_qual_evf", "single", "cond_skip", 1),
            (41, "lv_hud_qual", "shared", "call", 3),
            (42, "qual_pref_idx", "shared", "call", 2),
            (14, "w5_bringup", "shared", "call", 2),
            (46, "imb_layout_check", "shared", "call", 2),
            (48, "still_fe_be_handoff", "single", "call", 1),
            (10, "audio_post_preempt", "single", "call", 1),
            (15, "dcf_dir_filter", "single", "call", 1),
            (18, "pb_key_decode", "single", "call", 1),
            (21, "pb_info_record", "single", "call", 1),
            (22, "pb_fs_open", "single", "call", 1),
            (23, "pb_fs_stat", "single", "call", 1),
        ):
            s = LOADER_SLOT_BY_ID[exp_id]
            self.assertEqual(s.name, exp_name)
            self.assertEqual(s.mode, exp_mode)
            self.assertEqual(s.tramp_kind, exp_kind)
            self.assertEqual(len(s.sites), exp_sites)

        # Verify before_only_mask covers exactly tail_regs (26, 27, 59, 60) + cond_skip (30, 31, 37, 39, 40, 74)
        expected_bom = (
            (1 << 26) | (1 << 27) | (1 << 30) | (1 << 31)
            | (1 << 37) | (1 << 39) | (1 << 40)
            | (1 << 59) | (1 << 60) | (1 << 74)
        )
        self.assertEqual(LOADER_BEFORE_ONLY_MASK, expected_bom)

    def test_loader_contains_no_feature_policy_and_preserves_fat32_fallbacks(self) -> None:
        loader_c = (ROOT / "runtime" / "core" / "z52_loader.c").read_text(encoding="utf-8")
        # Resident loader must NOT contain feature implementations, resident 6K fallback, or RAW business logic
        for forbidden in (
            "z52_resident_movie_plan",
            "z52_og_settings_before",
            "z52_photo_lut",
            "z52_log_lut",
            "z52_false_color",
            "z52_shutter_sound",
            "raw_precapture",
            "FW_PROP_USER_QUAL",
            "FW_IMB_PID_HE_STRIP",
        ):
            self.assertNotIn(forbidden, loader_c)

        # Must preserve FAT32 8.3 short-name fallbacks for both WL.PATCH and WL.SKIP
        for required in (
            'Z52\\\\WL.PATCH',
            'Z52\\\\WL~1.PAT',
            'Z52\\\\WL.PAT',
            'Z52\\\\WL.SKIP',
            'Z52\\\\WL~1.SKI',
            'Z52\\\\WL.SKI',
            'Z52_LOADER_ST_NO_FILE',
            'Z52_LOADER_ST_SKIPPED',
            'Z52_LOADER_ST_BAD_ID',
            'Z52_LOADER_ST_BAD_ABI',
            'Z52_LOADER_ST_BAD_CRC',
            'Z52_LOADER_ST_INIT_FAIL',
            'Z52_LOADER_ST_OK',
            'Z52_LOADER_VALID_SLOT_MASK_LO',
            'Z52_LOADER_VALID_SLOT_MASK_HI',
            'Z52_LOADER_BEFORE_ONLY_MASK_LO',
            'Z52_LOADER_BEFORE_ONLY_MASK_HI',
            'z52_loader_sd_mount_trampoline',
            'loader_clear_registrations',
        ):
            self.assertIn(required, loader_c)

        # Dispatch hook must immediately return when loaded == 0
        self.assertIn("ram->st.magic != Z52_LOADER_MAGIC", loader_c)
        self.assertIn("__atomic_load_n(&ram->st.loaded, __ATOMIC_ACQUIRE) == 0u", loader_c)


class TestPersistenceCrossModuleBehavior(unittest.TestCase):
    """Section 6B: Host C behavioral tests for Word 1/Word 2 persistence & legacy migration."""

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_word2_first_init_legacy_migration_and_isolation(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

#include "z52_persist.h"

static uint32_t g_save_calls = 0u;
void fw_save_settings(void) { g_save_calls++; }

int z52_persist_read_raw(uint16_t *out_payload) {
    uint32_t w = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    return z52_persist_decode_word(w, out_payload);
}

static void wr32(uint64_t va, uint32_t v) { *(volatile uint32_t *)(uintptr_t)va = v; }
static uint32_t rd32(uint64_t va) { return *(volatile const uint32_t *)(uintptr_t)va; }

int main(void) {
    void *base = (void *)(uintptr_t)FW_MMU_SYS_PA_BASE;
    assert(mmap(base, 0x20000000, PROT_READ | PROT_WRITE,
                MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == base);

    /* 1. Word classification: EMPTY vs VALID vs CORRUPT */
    uint16_t p = 0u;
    assert(z52_persist_classify_word(0x0000005Au, &p) == Z52_PERSIST_WORD_EMPTY);
    uint32_t valid_w1 = z52_persist_encode_word(0x5Au, (uint16_t)(2u << Z52_PERSIST_LOG_SHIFT));
    assert(z52_persist_classify_word(valid_w1, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST_LOG_SHIFT) & Z52_PERSIST_LOG_MASK) == 2u);
    assert(z52_persist_classify_word(valid_w1 ^ (1u << 24), &p) == Z52_PERSIST_WORD_CORRUPT);
    assert(z52_persist_classify_word(valid_w1 ^ (1u << 21), &p) == Z52_PERSIST_WORD_CORRUPT);

    /* 2. Word 2 empty -> initializes cleanly preserving stock low byte, independent of Word 1. */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0x000000C3u); /* factory-empty with stock low byte 0xC3 */
    z52_persist2_set_field(4u, 0xFu, 3u);
    uint32_t w2 = rd32(FW_PERSIST_WORD2_VA);
    assert((w2 & 0xFFu) == 0xC3u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert((p & 0xFu) == 0u);
    assert(((p >> 4u) & 0xFu) == 3u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0u);

    /* 3. N-RAW initializes Word 2 via z52_persist2_update_word -> preserves stock byte, clean payload. */
    uint32_t w2_nraw = z52_persist2_update_word(0x0000007Eu, Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x13u);
    assert((w2_nraw & 0xFFu) == 0x7Eu);
    assert(z52_persist_classify_word(w2_nraw, &p) == Z52_PERSIST_WORD_VALID);
    assert((p & 0xFFu) == 0u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0x13u);

    /* 4. Explicit low-bit field = 0 into Word 2 remains 0 across subsequent updates. */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0x00000042u);
    z52_persist2_set_field(0u, 0xFu, 0u);
    z52_persist2_set_field(4u, 0xFu, 5u);
    w2 = rd32(FW_PERSIST_WORD2_VA);
    w2 = z52_persist2_update_word(w2, Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x17u);
    assert((w2 & 0xFFu) == 0x42u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert((p & 0xFu) == 0u);
    assert(((p >> 4u) & 0xFu) == 5u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0x17u);

    /* 5. Corrupt Word 2 -> recovers cleanly, preserves stock low byte. */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0xDEADBE88u); /* bad CRC, stock low byte 0x88 */
    z52_persist2_set_field(4u, 0xFu, 1u);
    w2 = rd32(FW_PERSIST_WORD2_VA);
    assert((w2 & 0xFFu) == 0x88u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert((p & 0xFu) == 0u);
    assert(((p >> 4u) & 0xFu) == 1u);

    /* 6. Multiple updates preserve all fields independently */
    z52_persist2_set_field(0u, 0xFu, 7u);
    z52_persist2_set_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x1Bu);
    z52_persist2_set_field(4u, 0xFu, 4u);
    assert(z52_persist2_get_field(0u, 0xFu, 0u) == 7u);
    assert(z52_persist2_get_field(4u, 0xFu, 0u) == 4u);
    assert(z52_persist2_get_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0u) == 0x1Bu);
    assert((rd32(FW_PERSIST_WORD2_VA) & 0xFFu) == 0x88u);
    return 0;
}
"""
        compile_and_run_host_c(self, harness, compiler=cc, exe_name="test_persist")


class TestNrawSaveScopeAndDisarm(unittest.TestCase):
    """Section 6C: N-RAW settings save scope, zero-copy fast path, DISARM safety, and multi-bank isolation."""

    @unittest.skipUnless(
        STOCK_MAIN_BI.exists() and (shutil.which("clang") or shutil.which("cc")),
        "stock MAIN and host C compiler required",
    )
    def test_nraw_save_scope_disarm_and_multibank_c_behavior(self) -> None:
        from features.video.nraw_opengate.feature import generate_vft_fsfr_header
        from z52patch.image import Image

        cc = shutil.which("clang") or shutil.which("cc")
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

#include "nraw_opengate.c"
#include "nraw_menu.c"

static int g_og_enabled = 1;
int z52_feature_enabled(uint32_t bit) { return bit == (1u << 8) ? g_og_enabled : (bit != 0u); }
void z52_gate_arm_from_menu(void) {}
static uint32_t g_saves = 0u, g_restores = 0u;
void fw_save_settings(void) { g_saves++; }
void fw_fsfr_ok(void *nav) { (void)nav; }
uint32_t fw_prop_get(uint32_t prop_id) { (void)prop_id; return 0u; }
void fw_prop_set(uint32_t prop_id, uint32_t val) { (void)prop_id; (void)val; }
uint32_t fw_prop_set_batch(const uint32_t *keys, const uint32_t *vals, uint32_t n) {
    (void)keys; (void)n;
    g_restores++;
    *(volatile uint32_t *)(uintptr_t)FW_OG_NRAW_SIZE_VA = vals[0];
    return 0u;
}

int z52_persist_read_raw(uint16_t *out) {
    return z52_persist_decode_word(rd32(FW_PERSIST_WORD_VA), out);
}

static void setup_banks(uint64_t image, uint64_t hdr) {
    uint64_t *table = (uint64_t *)(uintptr_t)FW_OG_SETTINGS_TABLE;
    *(uint64_t *)(uintptr_t)image = FW_OG_SETTINGS_BASE;
    wr32(image + 8u, FW_OG_SETTINGS_LEN);
    wr32(hdr, FW_OG_SETTINGS_COUNT);
    *(uint64_t *)(uintptr_t)(hdr + 8u) = FW_OG_SETTINGS_TABLE;
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        uint64_t bva = FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES;
        table[3 * (FW_OG_BANK_FIRST + i) + 0] = bva;
        table[3 * (FW_OG_BANK_FIRST + i) + 1] = FW_OG_BANK_BYTES;
        memset((void *)(uintptr_t)bva, 0, FW_OG_BANK_BYTES);
        wr32(bva + 4u * OG_SIZE, 4u);
        wr32(bva + 4u * OG_RATE, 6u);
        wr32(bva + 4u * OG_FORMAT, 0x59u);
        wr32(bva + 4u * OG_RESTORE, 0x42u);
    }
}

int main(void) {
    void *base = (void *)(uintptr_t)FW_MMU_SYS_PA_BASE;
    assert(mmap(base, 0x20000000, PROT_READ | PROT_WRITE,
                MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == base);

    uint64_t image = FW_MMU_SYS_PA_BASE + 0x20000u;
    uint64_t hdr   = image + 64u;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);

    /* 1. Ordinary FX 4K 16:9 across all 6 banks -> zero-copy fast path (regs[2] == hdr, shadow_saves == 0) */
    setup_banks(image, hdr);
    uint64_t args[3] = {0x10u, image, hdr};
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 2. DX (size=5) across all banks -> zero-copy fast path */
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        wr32(FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES + 4u * OG_SIZE, 5u);
    }
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 3. DISARMED + 4K OpenGate (size=4, prev=0) -> safe already, must NOT shadow or create new tag! */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u, (1u << Z52_PERSIST_OPENGATE_SHIFT)));
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 4. DISARMED + dangerous size=6 in bank 0 + empty Word 2:
     *    MUST STILL convert size 6 -> 4, write restore tag, and preserve stock low byte!
     *    Meanwhile bank 2 (inactive U2 with serialized 6K 24p tag) stays untouched! */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_OG_NRAW_SIZE_VA, 6u);
    wr32(FW_OG_NRAW_RATE_VA, 7u); /* 25p */
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u, (uint16_t)(3u << Z52_PERSIST_OPENGATE_SHIFT)));
    wr32(FW_PERSIST_WORD2_VA, 0x000000A5u); /* empty Word 2, stock low byte 0xA5 */
    /* Bank 2: already-serialized 6K 16:9 24p (size=4, rate=8, fmt=2, tag=0x1A) */
    uint64_t b2 = FW_OG_BANK_BASE + 2u * FW_OG_BANK_BYTES;
    wr32(b2 + 4u * OG_SIZE, 4u);
    wr32(b2 + 4u * OG_RATE, 8u);
    wr32(b2 + 4u * OG_FORMAT, z52_persist_encode_word(0x11u, (uint16_t)(2u << Z52_PERSIST_OPENGATE_SHIFT)));
    wr32(b2 + 4u * OG_RESTORE, z52_persist_encode_word(0x22u, (uint16_t)(og_restore_tag(2u, 8u) << Z52_PERSIST2_NRAW_SHIFT)));

    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] != hdr);
    assert(st->shadow_saves == 1u);
    uint64_t *blocks = (uint64_t *)(uintptr_t)rd64(args[2] + 8u) + 3u * FW_OG_BANK_FIRST;
    uint32_t *sb0 = (uint32_t *)(uintptr_t)blocks[0];
    assert(sb0[OG_SIZE] == 4u && sb0[OG_RATE] == 7u);
    assert((sb0[OG_RESTORE] & 0xFFu) == 0xA5u);
    uint16_t p2 = 0u;
    assert(z52_persist_classify_word(sb0[OG_RESTORE], &p2) == Z52_PERSIST_WORD_VALID);
    assert((p2 & 0xFFu) == 0u);
    assert(((p2 >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == og_restore_tag(3u, 7u));
    /* Bank 2 must NOT have been shadowed (original pointer preserved, independent restore info intact) */
    assert(blocks[3u * 2u] == b2);
    /* Live bank 0 in RAM must remain untouched (size still 6) */
    assert(rd32(FW_OG_NRAW_SIZE_VA) == 6u);

    /* 5. DISARMED + stale restore tag on size=4, fmt=0 -> MUST clear stale tag */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x77u, (uint16_t)((0x17u << Z52_PERSIST2_NRAW_SHIFT) | 5u)));
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] != hdr);
    blocks = (uint64_t *)(uintptr_t)rd64(args[2] + 8u) + 3u * FW_OG_BANK_FIRST;
    sb0 = (uint32_t *)(uintptr_t)blocks[0];
    assert(z52_persist_classify_word(sb0[OG_RESTORE], &p2) == Z52_PERSIST_WORD_VALID);
    assert(((p2 >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0u);
    assert((p2 & 0xFu) == 5u); /* Other Word 2 bits untouched */
    assert((sb0[OG_RESTORE] & 0xFFu) == 0x77u);

    /* 6. Manual selection overrides deferred auto-restore */
    g_og_enabled = 1;
    g_restores = 0u;
    st->magic = 0u;
    wr32(FW_SHOOT_MODE_VA, 1u);
    wr32(FW_OG_VIDEO_FILE_TYPE_VA, 6u);
    wr32(FW_OG_NRAW_SIZE_VA, 4u);
    wr32(FW_OG_NRAW_RATE_VA, 6u);
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u, (uint16_t)(3u << Z52_PERSIST_OPENGATE_SHIFT)));
    wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x42u, (uint16_t)(og_restore_tag(3u, 6u) << Z52_PERSIST2_NRAW_SHIFT)));
    wr32(FW_OG_LV_PHASE_VA, 3u); /* recording active -> restore deferred */
    z52_nraw_opengate_tick();
    assert(st->restore_checked == 0u && g_restores == 0u);
    /* User manually selects 4K 16:9 -> cancels pending auto-restore */
    z52_nraw_format_menu_pick(Z52_NRAW_FMT_4K_16_9);
    wr32(FW_OG_LV_PHASE_VA, 0u);
    for (unsigned i = 0; i < 30; ++i) z52_nraw_opengate_tick();
    assert(st->restore_checked == 1u && g_restores == 0u);
    assert(rd32(FW_OG_NRAW_SIZE_VA) == 4u);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            from features.video.nraw_opengate.feature import NrawOpengateFeature
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([NrawOpengateFeature()], target=Z52_C120_PROFILE),
                td_p / "z52_settings_gen.h",
            )
            generate_vft_fsfr_header(img, td_p / "z52_nraw_vft_fsfr_gen.h", fsfr_slot_base=292)
            compile_and_run_host_c(
                self,
                harness,
                include_dirs=[td_p, ROOT / "features" / "video" / "nraw_opengate"],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-ffunction-sections", "-fdata-sections", "-DZ52_RAM_NRAW_OPENGATE_VA=(Z52_STATE_RAM_VA + 0x1000ULL)"),
                link_flags=("-Wl,--gc-sections",),
                work_dir=td_p,
                compiler=cc,
                exe_name="test_nraw_scope",
            )


class TestModuleIsolationAndPresets(unittest.TestCase):
    """Section 6D: Layering, RAM arena bounds, Pure-RO, and all preset builds."""

    def test_zero_cross_feature_c_includes(self) -> None:
        features_root = ROOT / "features"
        feature_headers: dict[str, set[str]] = {}
        for fdir in features_root.glob("*/*"):
            if fdir.is_dir():
                feature_headers[fdir.name] = {p.name for p in fdir.rglob("*.h")}

        for fdir in features_root.glob("*/*"):
            if not fdir.is_dir():
                continue
            own = fdir.name
            other_hdrs = {h for k, hs in feature_headers.items() if k != own for h in hs}
            for src in list(fdir.rglob("*.c")) + list(fdir.rglob("*.h")):
                txt = src.read_text(encoding="utf-8", errors="ignore")
                for oh in other_hdrs:
                    self.assertNotIn(
                        f'#include "{oh}"',
                        txt,
                        f"Cross-feature include detected: {src.relative_to(ROOT)} includes {oh}",
                    )

    def test_ram_allocator_bounds_for_all_presets(self) -> None:
        for pname, feats in PRESETS.items():
            resolved = resolve_features(list(feats))
            ram = RamAllocator(allow_ext=True)
            for feat in resolved:
                if feat.ram_bytes > 0:
                    ram.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)
            self.assertLessEqual(
                ram.cursor - STATE_RAM_VA,
                0xD000,
                f"Preset '{pname}' RAM {ram.cursor - STATE_RAM_VA:#x} intrudes into +0xD000 driver/loader area",
            )

    def test_zero_direct_firmware_target_imports_outside_target_py(self) -> None:
        import ast

        checked: list[Path] = [
            ROOT / "patch.py",
            ROOT / "tools" / "z52_ptp.py",
            ROOT / "tools" / "selftest.py",
            ROOT / "tools" / "qemu_harness.py",
            ROOT / "tools" / "z52_ctl.py",
            ROOT / "tools" / "qemu_ptp_e2e.py",
            ROOT / "tools" / "qemu_observer_e2e.py",
            ROOT / "tools" / "color_eval.py",
            *(ROOT / "z52patch").rglob("*.py"),
            *(ROOT / "features").rglob("*.py"),
            *(ROOT / "tools" / "ptp").rglob("*.py"),
        ]
        target_py = (ROOT / "z52patch" / "target.py").resolve()
        offenders: list[str] = []
        for path in sorted({p.resolve() for p in checked}):
            if path == target_py:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "firmware" or alias.name.startswith("firmware."):
                            offenders.append(f"{path.relative_to(ROOT)}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod == "firmware" or mod.startswith("firmware."):
                        offenders.append(f"{path.relative_to(ROOT)}:{node.lineno} from {mod}")
        self.assertEqual(offenders, [], f"Direct firmware.<target> import(s) leaked outside target.py:\n" + "\n".join(offenders))

    def test_load_target_and_cli_target_flag(self) -> None:
        import sys
        from z52patch.target import Z52_C120_PROFILE, load_target

        self.assertIs(load_target(), Z52_C120_PROFILE)
        self.assertIs(load_target("z52_c120"), Z52_C120_PROFILE)
        with self.assertRaises(ValueError):
            load_target("nonexistent_target")
        with self.assertRaises(ValueError):
            load_target("../escape")

        ok_layout = subprocess.run(
            [sys.executable, "-B", str(ROOT / "patch.py"), "--target", "z52_c120", "--show-layout"],
            capture_output=True, text=True,
        )
        self.assertEqual(ok_layout.returncode, 0, ok_layout.stderr)
        self.assertIn("z52_c120", ok_layout.stdout)

        bad_patch = subprocess.run(
            [sys.executable, "-B", str(ROOT / "patch.py"), "--target", "no_such_cam", "--show-layout"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_patch.returncode, 0)

        ok_ptp = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "z52_ptp.py"), "--target", "z52_c120", "--help-cmds"],
            capture_output=True, text=True,
        )
        self.assertEqual(ok_ptp.returncode, 0, ok_ptp.stderr)

        bad_ptp = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "z52_ptp.py"), "--target", "no_such_cam", "info"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_ptp.returncode, 0)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_missing_ram_slot_triggers_compile_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            gen_dir = prepare_target_gen_dir(td_p / "_gen")
            cases: tuple[tuple[str, Path | str, list[Path]], ...] = (
                ("z52_lv_pipe.c", ROOT / "runtime" / "drivers" / "z52_lv_pipe.c", []),
                (
                    "nraw_opengate.h",
                    '#include "nraw_opengate.h"\nvoid z52_probe_og(void) { (void)z52_nraw_og_state(); }\n',
                    [ROOT / "features" / "video" / "nraw_opengate"],
                ),
                (
                    "z52_log_lut.h",
                    '#include "z52_log_lut.h"\nvoid z52_probe_lut(void) { (void)z52_log_lut_state(); }\n',
                    [ROOT / "features" / "video" / "log_lut"],
                ),
                (
                    "raw_precapture.c",
                    ROOT / "features" / "photo" / "raw_precapture" / "raw_precapture.c",
                    [ROOT / "features" / "photo" / "raw_precapture"],
                ),
                (
                    "live_photo_internal.h",
                    '#include "live_photo_internal.h"\nvoid z52_probe_lp(void) { (void)lp_state(); }\n',
                    [ROOT / "features" / "photo" / "live_photo"],
                ),
            )
            for label, src_or_code, extra_inc in cases:
                with self.subTest(src=label):
                    if isinstance(src_or_code, Path):
                        src_path = src_or_code
                    else:
                        src_path = td_p / f"probe_{label.replace('.', '_')}.c"
                        src_path.write_text(src_or_code, encoding="utf-8")
                    res = subprocess.run(
                        [
                            "clang", "--target=aarch64-none-elf", "-O2", "-ffreestanding", "-fno-pic",
                            f"-I{gen_dir}", f"-I{ROOT / 'firmware' / 'z52_c120'}",
                            *(f"-I{d}" for d in RUNTIME_INCLUDE_DIRS),
                            *(f"-I{d}" for d in extra_inc),
                            "-c", str(src_path), "-o", str(td_p / f"{label}.o"),
                        ],
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(res.returncode, 0, f"{label} MUST fail without z52_ram_slots.h")
                    self.assertIn("must be provided by generated z52_ram_slots.h", res.stderr)

    def test_mock_target_isolation_layout_hooks_and_manifest_roundtrip(self) -> None:
        from features.video.nraw_opengate.feature import NrawOpengateFeature
        from z52patch.target import load_target, make_mock_target_profile
        from z52patch.manifest import (
            compute_loader_abi_hash,
            verify_loader_manifest,
            write_loader_manifest,
        )
        from z52patch.slots import REQUIRED_LOADER_SYMBOLS, slots_for_profile
        from z52patch.wl_patch import RuntimeDataPatcher

        base = load_target("z52_c120")

        # TargetProfile.format_layout_table must handle patch_ext_ram_size == 0 without negative sizes
        no_pext = make_mock_target_profile(
            base,
            id="mock_no_pext",
            name="Mock No Patch-Ext",
            budget_overrides={
                "patch_ext_ram_size": 0,
                "patch_ext_ram_code_va": 0,
                "patch_ext_ram_va": 0,
                "patch_ext_ram_limit_va": 0,
            },
        )
        tbl = no_pext.format_layout_table()
        self.assertNotIn(" -", tbl)
        self.assertIn(f"{no_pext.budgets.effective_wl_code_max // 1024} KiB", tbl)

        # NrawOpengateFeature.hooks(target) must honor target's overridden hooks/funcs
        alt_site = 0x41030004
        alt_callee = 0x41030100
        mock_og = make_mock_target_profile(
            base,
            id="mock_og",
            fw_funcs={"fw_nraw_rate_row": alt_callee},
            fw_hooks={"nraw_rate_0": (alt_site, alt_callee)},
        )
        og_hooks = NrawOpengateFeature().hooks(mock_og)
        self.assertTrue(
            any(h.target_va == alt_site and h.orig_callee == alt_callee for h in og_hooks),
            "NrawOpengateFeature.hooks(target) ignored target overrides",
        )

        # RuntimeDataPatcher must check writable .data bounds against img.target, not default z52_c120
        class _DummyImg:
            def __init__(self, target):
                self.target = target
            def read(self, va: int, n: int) -> bytes:
                return b"\x00" * n

        mock_data = make_mock_target_profile(base, id="mock_data")
        object.__setattr__(mock_data, "data_va", 0xB00000000)
        object.__setattr__(mock_data, "data_bytes", 0x10000)
        patcher = RuntimeDataPatcher(_DummyImg(mock_data))  # type: ignore[arg-type]
        patcher.put_u64(0xB00000100, 0x1234, "in-bounds mock data")
        with self.assertRaises(ValueError):
            patcher.put_u64(base.data_va, 0x1234, "z52_c120 data_va must be rejected for mock_data")

        # write_loader_manifest + verify_loader_manifest round-trip with shifted target budgets
        mock_ldr = make_mock_target_profile(
            base,
            id="mock_ldr",
            budget_overrides={
                "cave_code_start": 0x408D0000,
                "wl_load_va": 0x40910000,
                "patch_ext_ram_code_va": 0x40AC0000,
                "state_ram_va": 0x0A166F0000,
                "feature_ram_limit_va": 0x0A166FD000,
                "isp_mipu_ram_va": 0x0A166FD000,
                "disp_va_ram_va": 0x0A166FE000,
                "loader_ram_va": 0x0A166FF000,
            },
        )
        rel_slots = slots_for_profile("release", target=mock_ldr)
        lhash, crc = compute_loader_abi_hash(b"mock-loader", hook_slots=rel_slots, target=mock_ldr.id, profile="release")
        lid = 1 if crc == 0 else crc
        syms = {name: mock_ldr.budgets.cave_code_start + 0x100 + i * 4 for i, name in enumerate(REQUIRED_LOADER_SYMBOLS)}
        for i, s in enumerate(rel_slots):
            syms[s.tramp_sym] = mock_ldr.budgets.cave_code_start + 0x1000 + i * 4
        with tempfile.TemporaryDirectory() as td:
            mpath = Path(td) / "loader_manifest.json"
            write_loader_manifest(
                mpath,
                loader_hash=lhash,
                loader_id=lid,
                hook_slots=rel_slots,
                profile="release",
                pre_backfill_crc32=crc,
                loader_symbols=syms,
                target_profile=mock_ldr,
            )
            val = verify_loader_manifest(
                mpath,
                expected_profile="release",
                verify_companion=False,
                target_profile=mock_ldr,
            )
            self.assertEqual(val.target, "mock_ldr")
            self.assertEqual(val.load_va, 0x40910000)
            self.assertEqual(val.state_ram_va, 0x0A166F0000)
            self.assertEqual(val.loader_ram_va, 0x0A166FF000)


class TestCoreMemoryPrimitives(unittest.TestCase):
    """Host C verification of z52_mem_copy64 strict-aliasing safety & alignment boundary cases."""

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_z52_mem_copy64_strict_aliasing_and_alignments(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>

#include "z52_mem.h"

typedef struct test_pkt {
    uint32_t tag;
    uint16_t a;
    uint16_t b;
    uint64_t val;
    uint32_t tail[3];
} test_pkt_t;

/* Non-inlined strict-aliasing stress: caller writes typed struct fields, copies through
 * z52_mem_copy64 across 4-mod-8 and 0-mod-8 offsets, then reads back typed fields. */
__attribute__((noinline))
static uint64_t strict_alias_roundtrip(uint32_t seed, size_t off_in_u32) {
    uint32_t raw_src[32];
    uint32_t raw_dst[32];
    memset(raw_src, 0xA5, sizeof(raw_src));
    memset(raw_dst, 0x5A, sizeof(raw_dst));

    test_pkt_t in_pkt;
    in_pkt.tag     = 0xCAFE0000u ^ seed;
    in_pkt.a       = (uint16_t)(seed * 3u + 1u);
    in_pkt.b       = (uint16_t)(seed * 7u + 5u);
    in_pkt.val     = ((uint64_t)seed << 32) | (uint64_t)(seed ^ 0x13579BDFu);
    in_pkt.tail[0] = seed + 11u;
    in_pkt.tail[1] = seed + 22u;
    in_pkt.tail[2] = seed + 33u;

    uint8_t *slot_src = (uint8_t *)&raw_src[off_in_u32]; /* 0 mod 8 if even, 4 mod 8 if odd */
    uint8_t *slot_dst = (uint8_t *)&raw_dst[off_in_u32];
    z52_mem_copy64(slot_src, &in_pkt, sizeof(in_pkt));
    z52_mem_copy64(slot_dst, slot_src, sizeof(in_pkt));

    test_pkt_t out_pkt;
    z52_mem_zero(&out_pkt, sizeof(out_pkt));
    z52_mem_copy64(&out_pkt, slot_dst, sizeof(out_pkt));
    assert(out_pkt.tag == in_pkt.tag);
    assert(out_pkt.a == in_pkt.a && out_pkt.b == in_pkt.b);
    assert(out_pkt.val == in_pkt.val);
    assert(out_pkt.tail[0] == in_pkt.tail[0]);
    assert(out_pkt.tail[1] == in_pkt.tail[1]);
    assert(out_pkt.tail[2] == in_pkt.tail[2]);
    return out_pkt.val ^ (uint64_t)out_pkt.tag;
}

int main(void) {
    /* 1. Strict-aliasing round-trips at 0 mod 8 (off=2) and 4 mod 8 (off=1, 3) */
    for (uint32_t s = 1u; s <= 16u; s++) {
        uint64_t r0 = strict_alias_roundtrip(s, 2u);
        uint64_t r4 = strict_alias_roundtrip(s, 1u);
        uint64_t r4b = strict_alias_roundtrip(s, 3u);
        assert(r0 == r4 && r4 == r4b);
    }

    /* 2. Exhaustive alignment matrix (0..7 x 0..7) x boundary lengths with guard canaries */
    static const size_t k_lens[] = {
        0u, 1u, 2u, 3u, 4u, 5u, 7u, 8u, 9u, 12u, 15u, 16u, 17u,
        24u, 31u, 32u, 33u, 48u, 63u, 64u, 65u, 100u, 127u, 128u, 129u, 255u, 256u, 257u
    };
    uint8_t src_buf[320] __attribute__((aligned(16)));
    uint8_t dst_buf[320] __attribute__((aligned(16)));

    for (size_t i = 0u; i < sizeof(src_buf); i++) {
        src_buf[i] = (uint8_t)((i * 37u + 13u) & 0xFFu);
    }

    for (size_t so = 0u; so < 8u; so++) {
        for (size_t doff = 0u; doff < 8u; doff++) {
            for (size_t li = 0u; li < sizeof(k_lens) / sizeof(k_lens[0]); li++) {
                size_t n = k_lens[li];
                memset(dst_buf, 0xCC, sizeof(dst_buf));
                z52_mem_copy64(dst_buf + 8u + doff, src_buf + 8u + so, n);
                for (size_t k = 0u; k < 8u + doff; k++) {
                    assert(dst_buf[k] == 0xCCu);
                }
                assert(memcmp(dst_buf + 8u + doff, src_buf + 8u + so, n) == 0);
                for (size_t k = 8u + doff + n; k < sizeof(dst_buf); k++) {
                    assert(dst_buf[k] == 0xCCu);
                }
            }
        }
    }

    /* 3. Volatile copy/zero and barriers smoke check */
    volatile uint8_t vbuf[32];
    uint8_t out_v[32];
    z52_mem_zero_vol(vbuf, sizeof(vbuf));
    z52_mem_copy_to_vol(vbuf, src_buf, sizeof(vbuf));
    z52_mem_wmb();
    z52_mem_mb();
    z52_mem_rmb();
    z52_mem_copy_from_vol(out_v, vbuf, sizeof(out_v));
    assert(memcmp(out_v, src_buf, sizeof(out_v)) == 0);
    return 0;
}
"""
        compile_and_run_host_c(
            self,
            harness,
            extra_flags=("-Wall", "-Wextra", "-Werror", "-fstrict-aliasing"),
            compiler=cc,
            exe_name="test_z52_mem_copy64",
        )

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_z52_crc32_vectors_and_chunked_streaming(self) -> None:
        import zlib

        cc = shutil.which("clang") or shutil.which("cc")
        payload = bytes(((i * 73 + (i >> 3) * 19 + 0x5A) & 0xFF) for i in range(4099))
        expected_payload_crc = zlib.crc32(payload) & 0xFFFFFFFF
        harness = f"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

#include "z52_crc32.h"

int main(void) {{
    /* 1. Standard IEEE 802.3 test vectors */
    assert(z52_crc32(NULL, 0u) == 0x00000000u);
    assert(z52_crc32("", 0u) == 0x00000000u);
    static const char k_check[] = "123456789";
    assert(z52_crc32(k_check, 9u) == 0xCBF43926u);
    static const uint8_t k_zero32[32] = {{ 0 }};
    assert(z52_crc32(k_zero32, 32u) == 0x190A55ADu);

    /* 2. Streaming equivalence across prime & mixed chunk boundaries */
    uint8_t data[4099];
    for (size_t i = 0u; i < sizeof(data); i++) {{
        data[i] = (uint8_t)((i * 73u + (i >> 3) * 19u + 0x5Au) & 0xFFu);
    }}
    const uint32_t expected = {expected_payload_crc:#010x}u;
    assert(z52_crc32(data, sizeof(data)) == expected);

    static const size_t k_steps[] = {{ 1u, 2u, 3u, 5u, 7u, 13u, 64u, 257u, 1024u, 4099u }};
    for (size_t si = 0u; si < sizeof(k_steps) / sizeof(k_steps[0]); si++) {{
        size_t step = k_steps[si];
        uint32_t st = Z52_CRC32_INIT;
        for (size_t off = 0u; off < sizeof(data); off += step) {{
            size_t n = sizeof(data) - off;
            if (n > step) n = step;
            st = z52_crc32_update(st, data + off, n);
        }}
        assert(z52_crc32_final(st) == expected);
    }}

    /* Mixed irregular chunking with zero-length & NULL no-op updates */
    uint32_t st = Z52_CRC32_INIT;
    size_t pos = 0u;
    static const size_t k_pattern[] = {{ 0u, 1u, 0u, 17u, 3u, 128u, 7u, 511u, 2u, 37u }};
    size_t pi = 0u;
    while (pos < sizeof(data)) {{
        size_t n = k_pattern[pi % (sizeof(k_pattern) / sizeof(k_pattern[0]))];
        pi++;
        if (n > sizeof(data) - pos) n = sizeof(data) - pos;
        st = z52_crc32_update(st, (n == 0u) ? NULL : (data + pos), n);
        pos += n;
    }}
    assert(z52_crc32_final(st) == expected);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            main_c = td_p / "test_crc32.c"
            main_c.write_text(harness, encoding="utf-8")
            compile_and_run_host_c(
                self,
                [ROOT / "runtime" / "services" / "z52_crc32.c", main_c],
                extra_flags=("-Wall", "-Wextra", "-Werror"),
                compiler=cc,
                work_dir=td_p,
                exe_name="test_z52_crc32",
            )


if __name__ == "__main__":
    unittest.main()

"""Comprehensive tests for Batch 4: Slot 43 common PNG icon service, combinations, and 4th icon."""
from __future__ import annotations

import itertools
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import ALL_FEATURES, resolve_features
from firmware.z52_c120.png_catalog import PNG_ASSET_HOOK_SITES, PNG_ICON_GROUPS
from firmware.z52_c120.symbols import FW_FUNCS
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c, prepare_target_gen_dir
from z52patch.builder import (
    RUNTIME_DRIVERS_DIR,
    RUNTIME_INCLUDE_DIRS,
    Feature,
    PatchBuilder,
    RamAllocator,
    write_ram_slots_header,
)
from z52patch.hooks import HookSpec
from z52patch.image import ROOT, Image
from z52patch.linker import compile_and_link
from z52patch.png_gen import (
    PNG_SERVICE_AFTER_FN,
    PNG_SERVICE_BEFORE_FN,
    PNG_SERVICE_RAM_ALIGN,
    PNG_SERVICE_RAM_BYTES,
    PngOverride,
    assert_no_direct_png_hooks,
    collect_png_overrides,
    generate_png_overrides_header,
    png_service_hooks,
)
from z52patch.manifest import verify_loader_manifest, verify_wl_patch_against_manifest
from z52patch.slots import (
    LOADER_ABI_VERSION,
    LOADER_HOOK_SLOTS,
    RESIDENT_LOADER_SOURCES,
    assert_resident_symbols_clean,
    generate_loader_slots_header,
    resolve_dynamic_hook_registrations,
)
from z52patch.wl_patch import build_wl_patch, emit_wl_entry_source

STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
LOADER_MANIFEST = ROOT / "build" / "loader" / "loader_manifest.json"
FW_DIR = ROOT / "firmware" / "z52_c120"
PNG_CONSUMERS = frozenset({"log", "log_lut", "photo_lut", "photo_fx", "nraw_opengate", "live_photo"})


class _DummyFeature(Feature):
    def __init__(
        self,
        name: str,
        overrides: tuple[PngOverride, ...] = (),
        hooks: tuple[HookSpec, ...] = (),
        c_sources: tuple[Path, ...] = (),
        include_dirs: tuple[Path, ...] = (),
    ) -> None:
        self.name = name
        self._overrides = overrides
        self._hooks = hooks
        self.c_sources = c_sources
        self.include_dirs = include_dirs

    def png_overrides(self) -> tuple[PngOverride, ...]:
        return self._overrides

    def hooks(self) -> list[HookSpec]:
        return list(self._hooks)


class TestSlot43PngServiceCombinations(unittest.TestCase):
    """Solo photo_lut, exhaustive dynamic feature combinations, and conflict validation."""

    def test_solo_photo_lut_has_paired_slot43_before_and_after(self) -> None:
        feats = resolve_features(["photo_lut"])
        self.assertEqual([f.name for f in feats], ["gate", "photo_lut"])
        used, regs = resolve_dynamic_hook_registrations(feats, slots=LOADER_HOOK_SLOTS)
        self.assertIn("png_asset_get", used)
        s43_before = [fn for sid, st, fn in regs if sid == 43 and st == 0]
        s43_after = [fn for sid, st, fn in regs if sid == 43 and st == 1]
        self.assertEqual(s43_before, [PNG_SERVICE_BEFORE_FN])
        self.assertEqual(s43_after, [PNG_SERVICE_AFTER_FN])

    def test_exhaustive_dynamic_combinations_slot43_invariants(self) -> None:
        dynamic_candidates = [cls.name for cls in ALL_FEATURES if cls.name not in ("gate", "ui_zh")]
        unique_combos: set[tuple[str, ...]] = set()
        photo_without_log_count = 0
        no_png_consumer_count = 0

        for r in range(1, len(dynamic_candidates) + 1):
            for combo in itertools.combinations(dynamic_candidates, r):
                feats = resolve_features(list(combo))
                key = tuple(f.name for f in feats)
                if key in unique_combos:
                    continue
                unique_combos.add(key)

                has_png = bool(set(key) & PNG_CONSUMERS)
                if "photo_lut" in key and "log" not in key:
                    photo_without_log_count += 1
                if not has_png:
                    no_png_consumer_count += 1

                # Verify both physical sites get identical before/after HookSpecs
                svc_hooks = png_service_hooks(feats)
                if not has_png:
                    self.assertEqual(svc_hooks, [], f"Unexpected Slot 43 hooks for {key}")
                else:
                    self.assertEqual(len(svc_hooks), 4, f"Expected 2 sites x before/after for {key}")
                    site0, site1 = PNG_ASSET_HOOK_SITES[0][0], PNG_ASSET_HOOK_SITES[1][0]
                    s0_seq = [(h.stage, h.fn) for h in svc_hooks if h.target_va == site0]
                    s1_seq = [(h.stage, h.fn) for h in svc_hooks if h.target_va == site1]
                    self.assertEqual(s0_seq, s1_seq, f"Physical site mismatch for {key}")
                    self.assertEqual(
                        s0_seq,
                        [("before", PNG_SERVICE_BEFORE_FN), ("after", PNG_SERVICE_AFTER_FN)],
                    )

                # Verify dynamic slot resolution collapses to <=1 common callback per stage
                used, regs = resolve_dynamic_hook_registrations(feats, slots=LOADER_HOOK_SLOTS)
                s43_before = [fn for sid, st, fn in regs if sid == 43 and st == 0]
                s43_after = [fn for sid, st, fn in regs if sid == 43 and st == 1]
                if not has_png:
                    self.assertNotIn("png_asset_get", used)
                    self.assertEqual(s43_before, [])
                    self.assertEqual(s43_after, [])
                else:
                    self.assertIn("png_asset_get", used)
                    self.assertEqual(s43_before, [PNG_SERVICE_BEFORE_FN])
                    self.assertEqual(s43_after, [PNG_SERVICE_AFTER_FN])

        self.assertGreater(photo_without_log_count, 0)
        self.assertGreater(no_png_consumer_count, 0)

    def test_conflict_and_validation_checks(self) -> None:
        # 1. Duplicate catalog icon_group
        f1 = _DummyFeature("f1", (PngOverride("nlog", "fn_a"),))
        f2 = _DummyFeature("f2", (PngOverride("nlog", "fn_b"),))
        with self.assertRaisesRegex(ValueError, "Duplicate PNG icon_group 'nlog'"):
            collect_png_overrides([f1, f2])

        # 2. Overlapping explicit icon ID with catalog icon_group ("nlog" = 2681/2682)
        f_overlap_nlog = _DummyFeature(
            "f_overlap", (PngOverride("custom_x", "fn_x", solid_ids=(2681,), outline_ids=(6189,)),)
        )
        with self.assertRaisesRegex(ValueError, "PNG icon ID 2681 has multiple writers"):
            collect_png_overrides([f1, f_overlap_nlog])

        # 3. Two custom features claiming overlapping icon ID
        fc1 = _DummyFeature("fc1", (PngOverride("grp_a", "fn_a", solid_ids=(6188, 6190)),))
        fc2 = _DummyFeature("fc2", (PngOverride("grp_b", "fn_b", outline_ids=(6190,)),))
        with self.assertRaisesRegex(ValueError, "PNG icon ID 6190 has multiple writers"):
            collect_png_overrides([fc1, fc2])

        # 4. Shadowing catalog group with explicit IDs
        f_shadow = _DummyFeature("f_shadow", (PngOverride("assist", "fn_s", solid_ids=(6188,)),))
        with self.assertRaisesRegex(ValueError, "cannot specify explicit solid_ids/outline_ids"):
            collect_png_overrides([f_shadow])

        # 5. Unknown icon_group without explicit IDs
        f_unk = _DummyFeature("f_unk", (PngOverride("no_such_group", "fn_u"),))
        with self.assertRaisesRegex(ValueError, "unknown PNG icon_group"):
            collect_png_overrides([f_unk])

        # 6. Solid/outline overlap within same override
        f_intra = _DummyFeature("f_intra", (PngOverride("grp_i", "fn_i", solid_ids=(5000,), outline_ids=(5000,)),))
        with self.assertRaisesRegex(ValueError, "overlapping solid/outline IDs"):
            collect_png_overrides([f_intra])

        # 7. Direct raw Slot 43 HookSpec forbidden (including attempting to bypass via service fn name)
        site0, callee0 = PNG_ASSET_HOOK_SITES[0]
        raw_hs = HookSpec(site0, callee0, "sneaky_png_cb", stage="after")
        with self.assertRaisesRegex(ValueError, "Direct Slot 43 HookSpec"):
            assert_no_direct_png_hooks([raw_hs])
        raw_svc_hs = HookSpec(site0, callee0, PNG_SERVICE_BEFORE_FN, stage="before")
        with self.assertRaisesRegex(ValueError, "Direct Slot 43 HookSpec"):
            assert_no_direct_png_hooks([raw_svc_hs])

        # 8. Resident symbol cleanliness rejects z52_png_service_*
        with self.assertRaisesRegex(ValueError, "leaked forbidden"):
            assert_resident_symbols_clean({"z52_png_service_before": 0x408D4100})

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "stock MAIN image required for ROM table conflict check")
    def test_conflict_against_stock_picture_control_rom_table(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        feats = resolve_features(["log", "log_lut", "photo_lut"])
        resolved = collect_png_overrides(feats, img=img)
        self.assertEqual([r.icon_group for r in resolved], ["nlog", "assist", "picture_control", "ui_bars"])

        # Pick an actual icon ID from stock FW_HUD_PC_SOLID_TBL_VA (e.g., first entry)
        pc_ids = next(r.covered_ids for r in resolved if r.icon_group == "picture_control")
        self.assertGreater(len(pc_ids), 100)
        colliding_id = min(pc_ids)
        bad_feat = _DummyFeature(
            "bad_pc_overlap",
            (PngOverride("bad_grp", "fn_bad", solid_ids=(colliding_id,), outline_ids=(6189,)),),
        )
        with self.assertRaisesRegex(ValueError, f"PNG icon ID {colliding_id} has multiple writers"):
            collect_png_overrides([*feats, bad_feat], img=img)


class TestPngServiceHostRuntime(unittest.TestCase):
    """Host C behavioral tests: pairing, nesting, concurrency tokens, overflow, cache bypass, 4th icon."""

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_runtime_pairing_nesting_overflow_unpaired_and_fourth_group(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            inc_dir = td_p / "inc"
            inc_dir.mkdir()

            # Generate real header via generate_png_overrides_header with all 3 catalog groups + 4th test group
            feats = [
                _DummyFeature("log", (PngOverride("nlog", "mock_log_select"),)),
                _DummyFeature("log_lut", (PngOverride("assist", "mock_assist_select"),)),
                _DummyFeature("photo_lut", (PngOverride("picture_control", "mock_pc_select"),)),
                _DummyFeature(
                    "fourth_test",
                    (PngOverride("fourth_badge", "mock_fourth_select", solid_ids=(6188, 6190), outline_ids=(6189, 6191)),),
                ),
            ]
            resolved = collect_png_overrides(feats)
            generate_png_overrides_header(resolved, inc_dir / "z52_png_overrides_gen.h")

            # Minimal host mocks for Layer-1 headers & RAM slot
            (inc_dir / "fw_api.h").write_text("#ifndef FW_API_H\n#define FW_API_H\n#include <stdint.h>\n#endif\n")
            (inc_dir / "z52_ram.h").write_text(
                "#ifndef Z52_RAM_H\n#define Z52_RAM_H\n"
                "#include <stdint.h>\n"
                "extern uint8_t g_png_ram_buf[512];\n"
                "#define Z52_RAM_PNG_SERVICE_VA   ((uint64_t)(uintptr_t)g_png_ram_buf)\n"
                "#define Z52_RAM_PNG_SERVICE_SIZE 384u\n"
                "#endif\n"
            )
            (inc_dir / "z52_hud_addrs.h").write_text(
                "#ifndef Z52_HUD_ADDRS_H\n#define Z52_HUD_ADDRS_H\n"
                "#include <stdint.h>\n"
                "#define FW_PNG_ASSET_FLAGS_GRAY8 0x0100u\n"
                "#define FW_ICON_NLOG_SOLID       2681u\n"
                "#define FW_ICON_NLOG_OUTLINE     2682u\n"
                "#define FW_ICON_ASSIST_SOLID     2724u\n"
                "#define FW_ICON_ASSIST_OUTLINE   2725u\n"
                "extern const uint16_t g_mock_pc_solid[3];\n"
                "extern const uint16_t g_mock_pc_outline[3];\n"
                "#define Z52_PNG_TBL_PTR(x)       (x)\n"
                "#define FW_HUD_PC_SOLID_TBL_VA   g_mock_pc_solid\n"
                "#define FW_HUD_PC_OUTLINE_TBL_VA g_mock_pc_outline\n"
                "#define FW_HUD_PC_ICON_COUNT     3u\n"
                "#endif\n"
            )

            harness_c = td_p / "test_harness.c"
            harness_c.write_text(
                r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "z52_png_service.h"

uint8_t g_png_ram_buf[512];
const uint16_t g_mock_pc_solid[3]   = { 1114u, 1115u, 1116u };
const uint16_t g_mock_pc_outline[3] = { 1720u, 1721u, 1722u };

static const uint8_t k_png_slog3_s[16]  = { 0x89, 'P', 'N', 'G', 1 };
static const uint8_t k_png_slog3_o[20]  = { 0x89, 'P', 'N', 'G', 2 };
static const uint8_t k_png_lut_s[24]    = { 0x89, 'P', 'N', 'G', 3 };
static const uint8_t k_png_pc_s[28]     = { 0x89, 'P', 'N', 'G', 4 };
static const uint8_t k_png_pc_o[32]     = { 0x89, 'P', 'N', 'G', 5 };
static const uint8_t k_png_fourth_s[36] = { 0x89, 'P', 'N', 'G', 6 };
static const uint8_t k_png_fourth_o[40] = { 0x89, 'P', 'N', 'G', 7 };

static int g_log_active = 1;
static int g_assist_active = 1;
static int g_pc_active = 1;
static int g_fourth_active = 1;

void mock_log_select(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    res->bypass_cache = 1u;
    if (!g_log_active) return;
    if (req->variant == Z52_PNG_VARIANT_SOLID) {
        res->png_data = k_png_slog3_s; res->png_size = sizeof(k_png_slog3_s); res->replace = 1u;
    } else {
        res->png_data = k_png_slog3_o; res->png_size = sizeof(k_png_slog3_o); res->replace = 1u;
    }
}

void mock_assist_select(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    assert(req != NULL && (req->icon_id == (int32_t)FW_ICON_ASSIST_SOLID || req->icon_id == (int32_t)FW_ICON_ASSIST_OUTLINE));
    res->bypass_cache = 1u;
    if (!g_assist_active) return;
    res->png_data = k_png_lut_s; res->png_size = sizeof(k_png_lut_s); res->replace = 1u;
}

void mock_pc_select(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    res->bypass_cache = 1u;
    if (!g_pc_active) return;
    if (req->variant == Z52_PNG_VARIANT_SOLID) {
        res->png_data = k_png_pc_s; res->png_size = sizeof(k_png_pc_s); res->replace = 1u;
    } else {
        res->png_data = k_png_pc_o; res->png_size = sizeof(k_png_pc_o); res->replace = 1u;
    }
}

void mock_fourth_select(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    res->bypass_cache = 1u;
    if (!g_fourth_active) return;
    if (req->variant == Z52_PNG_VARIANT_SOLID) {
        res->png_data = k_png_fourth_s; res->png_size = sizeof(k_png_fourth_s); res->replace = 1u;
        if (req->icon_id == 6190) res->flags = 0u; /* verify explicit RGBA flags=0x0000 preserved */
    } else {
        res->png_data = k_png_fourth_o; res->png_size = sizeof(k_png_fourth_o); res->replace = 1u;
    }
}

typedef struct fake_out {
    uint16_t flags;
    uint16_t pad0;
    uint32_t size;
    uint64_t reserved;
    uint64_t png_ptr;
} fake_out_t;

static void init_out(fake_out_t *o, uint32_t sz, uint64_t ptr) {
    memset(o, 0, sizeof(*o));
    o->flags = 0x0055u;
    o->size = sz;
    o->png_ptr = ptr;
}

int main(void) {
    memset(g_png_ram_buf, 0, sizeof(g_png_ram_buf));
    volatile z52_png_service_state_t *st = z52_png_service_state();

    /* 1. Unmatched stock icon -> untouched output & idx, zero slots held */
    int32_t idx = 999;
    fake_out_t out;
    init_out(&out, 123u, 0x11223344ULL);
    uint64_t regs[8] = { (uint64_t)(uintptr_t)&idx, (uint64_t)(uintptr_t)&out, 0 };
    z52_png_service_before(regs);
    regs[0] = 0ULL; regs[1] = 0ULL; /* simulate callee clobbering x0/x1 */
    z52_png_service_after(regs);
    assert(idx == 999);
    assert(out.size == 123u && out.png_ptr == 0x11223344ULL);
    assert(st->matched_calls == 0u && st->replaced_calls == 0u && st->passthru_after == 1u);
    assert(st->active_count == 0u);

    /* 2. Exact pair (nlog solid + outline) & stock fallback with cache bypass */
    idx = (int32_t)FW_ICON_NLOG_SOLID;
    init_out(&out, 581u, 0xAAAAULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    regs[0] = 0ULL; regs[1] = 0ULL;
    z52_png_service_after(regs);
    assert(idx == -1);
    assert(out.flags == FW_PNG_ASSET_FLAGS_GRAY8 && out.size == sizeof(k_png_slog3_s));
    assert(out.png_ptr == (uint64_t)(uintptr_t)k_png_slog3_s);

    g_log_active = 0;
    idx = (int32_t)FW_ICON_NLOG_OUTLINE;
    init_out(&out, 809u, 0xBBBBULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1); /* bypass_cache still applied */
    assert(out.size == 809u && out.png_ptr == 0xBBBBULL); /* stock asset preserved */
    g_log_active = 1;

    /* 3. Picture Control u16 table pair (solid & outline) */
    idx = 1115;
    init_out(&out, 400u, 0xCCCCULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1 && out.size == sizeof(k_png_pc_s) && out.png_ptr == (uint64_t)(uintptr_t)k_png_pc_s);

    idx = 1722;
    init_out(&out, 420u, 0xDDDDULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1 && out.size == sizeof(k_png_pc_o) && out.png_ptr == (uint64_t)(uintptr_t)k_png_pc_o);

    /* 4. Fourth test icon group (multi-ID inline lists: solid 6188/6190 & outline 6189/6191 + RGBA flags=0) */
    idx = 6188;
    init_out(&out, 820u, 0xEEEEULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1 && out.flags == FW_PNG_ASSET_FLAGS_GRAY8 && out.size == sizeof(k_png_fourth_s) && out.png_ptr == (uint64_t)(uintptr_t)k_png_fourth_s);

    idx = 6190;
    init_out(&out, 771u, 0xEEEFULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1 && out.flags == 0u && out.size == sizeof(k_png_fourth_s) && out.png_ptr == (uint64_t)(uintptr_t)k_png_fourth_s);

    idx = 6191;
    init_out(&out, 744u, 0xFFFFULL);
    regs[0] = (uint64_t)(uintptr_t)&idx; regs[1] = (uint64_t)(uintptr_t)&out;
    z52_png_service_before(regs);
    z52_png_service_after(regs);
    assert(idx == -1 && out.flags == FW_PNG_ASSET_FLAGS_GRAY8 && out.size == sizeof(k_png_fourth_o) && out.png_ptr == (uint64_t)(uintptr_t)k_png_fourth_o);

    /* 5. Nested & cross-task interleaved pairing (A before -> B before -> A after -> B after) */
    int32_t idx_a = (int32_t)FW_ICON_NLOG_SOLID, idx_b = (int32_t)FW_ICON_ASSIST_SOLID;
    fake_out_t out_a, out_b;
    init_out(&out_a, 100u, 0x1000ULL);
    init_out(&out_b, 200u, 0x2000ULL);
    uint64_t regs_a[8] = { (uint64_t)(uintptr_t)&idx_a, (uint64_t)(uintptr_t)&out_a, 0 };
    uint64_t regs_b[8] = { (uint64_t)(uintptr_t)&idx_b, (uint64_t)(uintptr_t)&out_b, 0 };
    z52_png_service_before(regs_a);
    z52_png_service_before(regs_b);
    assert(st->active_count == 2u && st->max_depth_seen >= 2u);
    regs_a[0] = 0ULL; regs_a[1] = 0ULL;
    regs_b[0] = 0ULL; regs_b[1] = 0ULL;
    z52_png_service_after(regs_a);
    assert(st->active_count == 1u);
    assert(idx_a == -1 && out_a.png_ptr == (uint64_t)(uintptr_t)k_png_slog3_s);
    assert(idx_b == (int32_t)FW_ICON_ASSIST_SOLID && out_b.png_ptr == 0x2000ULL);
    z52_png_service_after(regs_b);
    assert(st->active_count == 0u);
    assert(idx_b == -1 && out_b.png_ptr == (uint64_t)(uintptr_t)k_png_lut_s);

    /* Verify all temporary pointers were cleared on release */
    for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
        assert(st->slots[i].in_use == 0u);
        assert(st->slots[i].call_token == 0ULL);
        assert(st->slots[i].idx_va == 0ULL);
        assert(st->slots[i].out_va == 0ULL);
    }

    /* 6. Unpaired after & invalid before arguments -> safe passthrough */
    uint32_t prev_passthru = st->passthru_after;
    uint64_t stray_regs[8] = { 0 };
    z52_png_service_after(stray_regs);
    assert(st->passthru_after == prev_passthru + 1u);
    z52_png_service_before(NULL);
    z52_png_service_before(stray_regs);
    assert(st->invalid_before == 2u);

    /* 6b. Abandoned stale token reclaimed on subsequent unmatched or invalid before at same regs address */
    int32_t stale_idx = (int32_t)FW_ICON_NLOG_SOLID;
    fake_out_t stale_out;
    init_out(&stale_out, 555u, 0x5555ULL);
    uint64_t stale_regs[8] = { (uint64_t)(uintptr_t)&stale_idx, (uint64_t)(uintptr_t)&stale_out, 0 };
    z52_png_service_before(stale_regs);
    assert(st->active_count == 1u);
    /* Next call at same stack token is an unmatched stock icon -> must evict stale slot */
    int32_t unm_idx = 999;
    fake_out_t unm_out;
    init_out(&unm_out, 666u, 0x6666ULL);
    stale_regs[0] = (uint64_t)(uintptr_t)&unm_idx;
    stale_regs[1] = (uint64_t)(uintptr_t)&unm_out;
    z52_png_service_before(stale_regs);
    assert(st->active_count == 0u);
    z52_png_service_after(stale_regs);
    assert(stale_idx == (int32_t)FW_ICON_NLOG_SOLID && stale_out.png_ptr == 0x5555ULL);
    assert(unm_idx == 999 && unm_out.png_ptr == 0x6666ULL);

    /* Same test when subsequent call at same stack token has NULL args */
    stale_regs[0] = (uint64_t)(uintptr_t)&stale_idx;
    stale_regs[1] = (uint64_t)(uintptr_t)&stale_out;
    z52_png_service_before(stale_regs);
    assert(st->active_count == 1u);
    stale_regs[0] = 0ULL; stale_regs[1] = 0ULL;
    z52_png_service_before(stale_regs);
    assert(st->active_count == 0u);
    z52_png_service_after(stale_regs);
    assert(stale_idx == (int32_t)FW_ICON_NLOG_SOLID && stale_out.png_ptr == 0x5555ULL);

    /* 7. Overflow (> 8 concurrent matched calls): 9th passes through stock, first 8 still succeed */
    int32_t o_idx[9];
    fake_out_t o_out[9];
    uint64_t o_regs[9][8];
    for (int i = 0; i < 9; i++) {
        o_idx[i] = 6188;
        init_out(&o_out[i], 700u + (uint32_t)i, 0x7000ULL + (uint64_t)i);
        memset(o_regs[i], 0, sizeof(o_regs[i]));
        o_regs[i][0] = (uint64_t)(uintptr_t)&o_idx[i];
        o_regs[i][1] = (uint64_t)(uintptr_t)&o_out[i];
        z52_png_service_before(o_regs[i]);
    }
    assert(st->active_count == Z52_PNG_MAX_ACTIVE_CALLS);
    assert(st->overflow_skips == 1u);
    assert(st->max_depth_seen == Z52_PNG_MAX_ACTIVE_CALLS);

    /* 9th after must pass through untouched */
    z52_png_service_after(o_regs[8]);
    assert(o_idx[8] == 6188 && o_out[8].png_ptr == 0x7008ULL);

    /* First 8 complete and release cleanly */
    for (int i = 7; i >= 0; i--) {
        z52_png_service_after(o_regs[i]);
        assert(o_idx[i] == -1 && o_out[i].png_ptr == (uint64_t)(uintptr_t)k_png_fourth_s);
    }
    assert(st->active_count == 0u);
    return 0;
}
""",
                encoding="utf-8",
            )

            compile_and_run_host_c(
                self,
                [RUNTIME_DRIVERS_DIR / "z52_png_service.c", harness_c],
                include_dirs=[inc_dir, RUNTIME_DRIVERS_DIR],
                extra_flags=("-std=c11", "-Wall", "-Wextra", "-Werror"),
                work_dir=td_p,
                include_runtime=False,
                include_fw=False,
                compiler=cc,
                exe_name="test_png_service_host",
            )


class TestPngServiceAArch64AndFourthConsumer(unittest.TestCase):
    """AArch64 Pure-RO check, solo photo_lut WL.PATCH build, and 4th-icon zero-core-change roundtrip."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_png_service_pure_ro_and_no_undef_libc(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            gen_dir = prepare_target_gen_dir(td_p / "gen")
            ram = RamAllocator(allow_ext=True)
            ram.reserve("png_service", PNG_SERVICE_RAM_BYTES, align=PNG_SERVICE_RAM_ALIGN)
            write_ram_slots_header(ram.slots, gen_dir / "z52_ram_slots.h")

            feats = [
                _DummyFeature("log", (PngOverride("nlog", "stub_sel"),)),
                _DummyFeature("photo_lut", (PngOverride("picture_control", "stub_sel"),)),
                _DummyFeature("inline_multi", (PngOverride("multi_grp", "stub_sel", solid_ids=(6188, 6190), outline_ids=(6189, 6191)),)),
            ]
            resolved = collect_png_overrides(feats)
            generate_png_overrides_header(resolved, gen_dir / "z52_png_overrides_gen.h")

            stub_c = td_p / "stub.c"
            stub_c.write_text(
                '#include "z52_png_service.h"\n'
                "void stub_sel(const z52_png_select_req_t *req, z52_png_select_res_t *res) {\n"
                "    (void)req; if (res) res->bypass_cache = 1u;\n"
                "}\n",
                encoding="utf-8",
            )
            undef_map = assert_aarch64_pure_ro(
                self,
                [RUNTIME_DRIVERS_DIR / "z52_png_service.c"],
                include_dirs=[gen_dir, FW_DIR, *RUNTIME_INCLUDE_DIRS],
                extra_flags=["-fno-builtin", "-fno-pie"],
            )
            self.assertEqual(undef_map["z52_png_service.c"], ["stub_sel"])

            blob, exported, _relocs = compile_and_link(
                [RUNTIME_DRIVERS_DIR / "z52_png_service.c", stub_c],
                cave_va=0x40900000,
                limit_va=0x40910000,
                entry="z52_png_service_before",
                external_symbols=FW_FUNCS,
                include_dirs=[gen_dir, FW_DIR, *RUNTIME_INCLUDE_DIRS],
            )
            self.assertGreater(len(blob), 0)
            self.assertIn("z52_png_service_before", exported)
            self.assertIn("z52_png_service_after", exported)

    @unittest.skipUnless(
        shutil.which("clang") and STOCK_MAIN_BI.exists() and LOADER_MANIFEST.exists(),
        "clang, stock MAIN, and loader_manifest.json required",
    )
    def test_solo_photo_lut_and_fourth_icon_dynamic_roundtrip(self) -> None:
        validated = verify_loader_manifest(LOADER_MANIFEST, expected_abi=LOADER_ABI_VERSION, expected_profile="release")

        def build_dynamic_with(feats: list[Feature], out_dir: Path) -> tuple[bytes, str, str]:
            gen_dir = prepare_target_gen_dir(out_dir / "gen")
            generate_loader_slots_header(gen_dir / "z52_loader_slots_gen.h", validated.slots)
            img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
            resolved_png = collect_png_overrides(feats, img=img)

            ram = RamAllocator(allow_ext=True)
            for f in feats:
                if f.ram_bytes > 0:
                    ram.reserve(f.name, f.ram_bytes, align=f.ram_align)
            if resolved_png:
                ram.reserve("png_service", PNG_SERVICE_RAM_BYTES, align=PNG_SERVICE_RAM_ALIGN)
            write_ram_slots_header(ram.slots, gen_dir / "z52_ram_slots.h")

            if resolved_png:
                generate_png_overrides_header(resolved_png, gen_dir / "z52_png_overrides_gen.h")
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings(feats, target=Z52_C120_PROFILE),
                gen_dir / "z52_settings_gen.h",
            )
            used, hook_regs = resolve_dynamic_hook_registrations(feats, slots=validated.slots, img=img)
            self.assertIn("png_asset_get", used)
            s43 = [(st, fn) for sid, st, fn in hook_regs if sid == 43]
            self.assertEqual(s43, [(0, PNG_SERVICE_BEFORE_FN), (1, PNG_SERVICE_AFTER_FN)])

            dyn_feats = [f for f in feats if f.name != "gate" and f.c_sources]
            entry_src, single_hooks = emit_wl_entry_source(
                tick_fns=[f.tick_fn for f in dyn_feats if f.tick_fn],
                hook_regs=hook_regs,
            )
            entry_c = gen_dir / "z52_wl_entry.c"
            entry_c.write_text(entry_src, encoding="utf-8")
            self.assertNotIn("z52_wl_dispatch_s43_after", entry_src)
            self.assertIn("api->register_hook(43u, 0u, z52_png_service_before)", entry_src)
            self.assertIn("api->register_hook(43u, 1u, z52_png_service_after)", entry_src)
            self.assertTrue(any(h["slot_id"] == 43 and h["stage"] == "before" for h in single_hooks))

            resident_paths = {p.resolve() for p in RESIDENT_LOADER_SOURCES}
            c_sources: list[Path] = [entry_c]
            seen: set[Path] = {entry_c.resolve()}
            if resolved_png:
                ps = RUNTIME_DRIVERS_DIR / "z52_png_service.c"
                c_sources.append(ps)
                seen.add(ps.resolve())
                if any(r.icon_group == "ui_bars" for r in resolved_png):
                    stub_bar = gen_dir / "ui_bar_stub.c"
                    stub_bar.write_text(
                        '#include "z52_png_service.h"\n'
                        'void z52_ui_bar_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {\n'
                        '    (void)req; (void)res;\n'
                        '}\n',
                        encoding="utf-8",
                    )
                    c_sources.append(stub_bar)
            inc_dirs: list[Path] = [gen_dir, *RUNTIME_INCLUDE_DIRS, FW_DIR]
            seen_inc: set[Path] = {p.resolve() for p in inc_dirs}
            for f in feats:
                for src in f.c_sources:
                    rsrc = src.resolve()
                    if rsrc in resident_paths or rsrc in seen:
                        continue
                    seen.add(rsrc)
                    c_sources.append(src)
                for inc in f.include_dirs:
                    rinc = inc.resolve()
                    if rinc not in seen_inc:
                        seen_inc.add(rinc)
                        inc_dirs.append(inc)

            ext_syms = dict(FW_FUNCS)
            ext_syms.update(validated.symbols)
            out_patch = out_dir / "WL.PATCH"
            raw, _hdr, _syms = build_wl_patch(
                c_sources,
                include_dirs=inc_dirs,
                external_symbols=ext_syms,
                entry="wl_patch_init",
                loader_id=validated.loader_id,
                build_tag="z52-pngt",
                out_path=out_patch,
                load_va=validated.load_va,
                code_max=validated.code_max,
                data_va=validated.data_va,
            )
            vhdr = verify_wl_patch_against_manifest(raw, validated)
            self.assertEqual(vhdr.data_size, 0)
            self.assertEqual(vhdr.bss_size, 0)
            ovr_h = (gen_dir / "z52_png_overrides_gen.h").read_text(encoding="utf-8")
            return raw, ovr_h, entry_src

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            # A. Solo photo_lut dynamic build succeeds Pure-RO without log or z52_disp_va.c!
            solo_feats = resolve_features(["photo_lut"])
            solo_raw, solo_h, _solo_entry = build_dynamic_with(solo_feats, td_p / "solo")
            self.assertIn("z52_photo_lut_select_png", solo_h)
            self.assertNotIn("z52_log_select_png", solo_h)
            self.assertGreater(len(solo_raw), 64)

            # B. Baseline (log + log_lut + photo_lut) before adding 4th icon consumer
            base_feats = resolve_features(["log", "log_lut", "photo_lut"])
            # Need generated log tables header for log.c
            pb_base = PatchBuilder()
            base_dir1 = td_p / "base1"
            (base_dir1 / "gen").mkdir(parents=True)
            from features.video.log.tables import generate_log_tables_header
            generate_log_tables_header(pb_base.img, base_dir1 / "gen" / "z52_log_tables.h")
            raw_before, ovr_h_before, entry_before = build_dynamic_with(base_feats, base_dir1)
            self.assertIn("#define Z52_PNG_OVERRIDE_COUNT 4u", ovr_h_before)

            # C. Add 4th icon consumer (ONLY declaration + select_fn; zero changes to common runtime/gen)
            fourth_c = td_p / "fourth_icon.c"
            fourth_c.write_text(
                '#include "z52_png_service.h"\n'
                "static const uint8_t k_fourth_solid[8] = {0x89,'P','N','G',1,2,3,4};\n"
                "static const uint8_t k_fourth_outline[8] = {0x89,'P','N','G',5,6,7,8};\n"
                "void z52_fourth_test_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {\n"
                "    if (!req || !res) return;\n"
                "    res->bypass_cache = 1u;\n"
                "    res->png_data = (req->variant == Z52_PNG_VARIANT_SOLID) ? k_fourth_solid : k_fourth_outline;\n"
                "    res->png_size = 8u;\n"
                "    res->replace = 1u;\n"
                "}\n",
                encoding="utf-8",
            )
            fourth_feat = _DummyFeature(
                "fourth_icon_test",
                overrides=(PngOverride("fourth_badge", "z52_fourth_test_select_png", solid_ids=(6188,), outline_ids=(6189,)),),
                c_sources=(fourth_c,),
            )
            with4_dir = td_p / "with4"
            (with4_dir / "gen").mkdir(parents=True)
            generate_log_tables_header(pb_base.img, with4_dir / "gen" / "z52_log_tables.h")
            raw_with4, ovr_h_with4, _entry_with4 = build_dynamic_with([*base_feats, fourth_feat], with4_dir)
            self.assertIn("#define Z52_PNG_OVERRIDE_COUNT 5u", ovr_h_with4)
            self.assertIn("z52_fourth_test_select_png", ovr_h_with4)
            self.assertNotEqual(raw_with4, raw_before)

            # D. Remove 4th icon consumer -> generated header, entry, and WL.PATCH restore byte-for-byte
            base_dir2 = td_p / "base2"
            (base_dir2 / "gen").mkdir(parents=True)
            generate_log_tables_header(pb_base.img, base_dir2 / "gen" / "z52_log_tables.h")
            raw_after, ovr_h_after, entry_after = build_dynamic_with(base_feats, base_dir2)
            self.assertEqual(ovr_h_after, ovr_h_before)
            self.assertEqual(entry_after, entry_before)
            self.assertEqual(raw_after, raw_before)

            # E. Also verify static dry-run with solo photo_lut
            pb_solo = PatchBuilder()
            rep = pb_solo.build_features(solo_feats, out_dir=td_p / "static_solo", name="static_solo", dry_run=True)
            self.assertEqual([o["icon_group"] for o in rep["png_overrides"]], ["picture_control", "ui_bars"])
            self.assertEqual(rep["png_overrides"][0]["icon_group"], "picture_control")
            self.assertIn("png_service", rep["ram_slots"])
            s43_chains = [c for c in rep["hook_chains"] if c["target_va"] in (0x4033626C, 0x40336404)]
            self.assertEqual(len(s43_chains), 2)
            for c in s43_chains:
                self.assertEqual([h["fn"] for h in c["before"]], [PNG_SERVICE_BEFORE_FN])
                self.assertEqual([h["fn"] for h in c["after"]], [PNG_SERVICE_AFTER_FN])


if __name__ == "__main__":
    unittest.main()

"""Batch 5 tests: BuildPlan, TargetProfile, profile/debug gating, resource ownership, and mock target."""
from __future__ import annotations

import ast
import dataclasses
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, resolve_features
from features.photo.photo_lut.feature import PhotoLutFeature
from firmware.z52_c120.menu_catalog import MENU_TARGET_META
from firmware.z52_c120.png_catalog import PNG_ICON_GROUPS
from firmware.z52_c120.symbols import FW_FUNCS, FW_HOOKS
from z52patch import (
    Z52_C120_PROFILE,
    BuildContext,
    BuildPlan,
    CaveAllocator,
    Feature,
    HookSpec,
    Image,
    PageSpec,
    PatchBuilder,
    RamAllocator,
    make_mock_target_profile,
    plan_build,
)
from z52patch.menu_gen import TextSlotAllocator, generate_menu_tables_header
from z52patch.ui_schema import Text, ToggleWidget
from z52patch.png_gen import PngOverride, generate_png_overrides_header
from z52patch.manifest import (
    ValidatedLoaderManifest,
    verify_loader_manifest,
    verify_wl_patch_against_manifest,
)
from z52patch.slots import (
    LOADER_ABI_VERSION,
    LOADER_CAP_DEBUG_PROFILE,
    LOADER_HOOK_SLOTS,
    RESIDENT_LOADER_SOURCES,
    loader_capabilities_for_profile,
)

ROOT = Path(__file__).resolve().parents[1]
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
LOADER_MANIFEST = ROOT / "build" / "loader" / "loader_manifest.json"


class _PortablePilotFeature(Feature):
    """Target-portable feature using only TargetProfile PNG, menu, and RAM paths."""

    name = "pilot_portable"
    domain = "display"
    description = "Portable pilot feature for mock TargetProfile verification"
    required_capabilities = ("png_service", "native_menu")
    optional_capabilities = (
        ("hdr_preview", "HDR preview disabled on target lacking DISP HDR capability"),
    )
    c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)
    tick_fn = "pilot_tick"
    ram_bytes = 512
    ram_align = 64

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="pilot_mode",
                title=Text("试点模式", "Pilot mode"),
                widget=ToggleWidget(
                    options=(Text("关", "OFF"), Text("开", "ON")),
                    short_options=(Text("关", "OFF"), Text("开", "ON")),
                    get_fn="pilot_menu_get",
                    pick_fn="pilot_menu_pick",
                ),
                after_stock_row=2,
                category="display",
                target="video",
            )
        ]

    def png_overrides(self) -> tuple[PngOverride, ...]:
        return (PngOverride(icon_group="pilot_badge", select_fn="pilot_select_png"),)


class _DebugRequiredCapFeature(Feature):
    name = "dbg_req_cap"
    domain = "core"
    description = "Debug-only feature requiring loader_debug_profile capability"
    debug_only = True
    required_capabilities = ("loader_debug_profile",)
    c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)
    tick_fn = "dbg_req_tick"
    ram_bytes = 128


class _DebugOptionalCapFeature(Feature):
    name = "dbg_opt_cap"
    domain = "core"
    description = "Debug-only feature degrading gracefully on release loader"
    debug_only = True
    optional_capabilities = (
        ("loader_debug_profile", "Debug loader telemetry unavailable on release Loader; basic mode active"),
    )
    c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)
    tick_fn = "dbg_opt_tick"
    ram_bytes = 128


class _HeavyRamFeature(Feature):
    name = "heavy_ram"
    domain = "display"
    description = "Feature requesting large RAM slice for budget exhaustion test"
    c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)
    ram_bytes = 4096
    ram_align = 64


class _ManyMenuFeature(Feature):
    name = "many_menus"
    domain = "display"
    description = "Feature requesting multiple menu items for text slot budget test"
    required_capabilities = ("native_menu",)
    c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id=f"many_item_{i}",
                title=Text(f"项目 {i}", f"Item {i}"),
                widget=ToggleWidget(
                    options=(Text("关", "OFF"), Text("开", "ON")),
                    short_options=(Text("关", "OFF"), Text("开", "ON")),
                    get_fn=f"many_get_{i}",
                    pick_fn=f"many_pick_{i}",
                ),
                after_stock_row=2,
                category="display",
                target="video",
            )
            for i in range(4)
        ]


def _make_fake_validated_manifest(profile: str) -> ValidatedLoaderManifest:
    caps = loader_capabilities_for_profile(profile)
    return ValidatedLoaderManifest(
        manifest_path=Path("/tmp/fake_loader_manifest.json"),
        schema_version=3,
        target="z52_c120",
        profile=profile,
        capabilities=caps,
        abi_version=LOADER_ABI_VERSION,
        api_size=192,
        loader_id=0x12345678,
        loader_hash="0" * 64,
        pre_backfill_sha256="0" * 64,
        pre_backfill_crc32=0x12345678,
        post_backfill_main_sha256=None,
        slot_count=len(LOADER_HOOK_SLOTS),
        slot_valid_mask=0,
        before_only_mask=0,
        load_va=0x40900000,
        code_max=0x280000,
        data_va=0x0A16580000,
        data_max=0x60000,
        state_ram_va=0x0A165F0000,
        loader_ram_va=0x0A165FF000,
        hook_slots=tuple(s.name for s in LOADER_HOOK_SLOTS),
        slots=LOADER_HOOK_SLOTS,
        symbols={},
        baseline_source="manifest_only",
        verified_loader_main=False,
    )


class TestBuildPlanDeterminismAndParity(unittest.TestCase):
    """§4.2: Shuffled/duplicated determinism, static-vs-dynamic parity, and generator non-reallocation."""

    @classmethod
    def setUpClass(cls) -> None:
        if STOCK_MAIN_BI.is_file():
            raw = STOCK_MAIN_BI.read_bytes()
            cls.stock_img = Image(raw[:-2] if len(raw) == Z52_C120_PROFILE.main_bytes + 2 else raw)
        else:
            cls.stock_img = None
        cls.validated_loader = (
            verify_loader_manifest(LOADER_MANIFEST, expected_profile="release")
            if LOADER_MANIFEST.is_file()
            else _make_fake_validated_manifest("release")
        )

    def test_plan_is_immutable(self) -> None:
        plan = plan_build(["log", "photo_lut"], mode="static", img=self.stock_img)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            plan.profile = "debug"  # type: ignore[misc]

    def test_shuffled_and_duplicated_inputs_produce_identical_plans(self) -> None:
        canonical = list(PRESETS["full"])
        shuffled_dup = [
            "raw_precapture",
            "photo_lut",
            "log",
            "ui_zh",
            "photo_lut",
            "nraw_opengate",
            "false_color",
            "log_lut",
            "log",
            "shutter_sound",
            "photo_fx",
            "live_photo",
            "gate",
            "raw_precapture",
        ]
        for mode in ("static", "dynamic"):
            lm = self.validated_loader if mode == "dynamic" else None
            p1 = plan_build(canonical, mode=mode, img=self.stock_img, loader_manifest=lm)
            p2 = plan_build(shuffled_dup, mode=mode, img=self.stock_img, loader_manifest=lm)
            self.assertEqual(p1.features, p2.features)
            self.assertEqual(p1.sources, p2.sources)
            self.assertEqual(p1.ticks, p2.ticks)
            self.assertEqual(p1.init_fns, p2.init_fns)
            self.assertEqual(p1.hooks, p2.hooks)
            self.assertEqual(p1.png_overrides, p2.png_overrides)
            self.assertEqual(p1.menus, p2.menus)
            self.assertEqual(p1.ram_layout, p2.ram_layout)
            self.assertEqual(p1.text_slots, p2.text_slots)
            self.assertEqual(p1.degradations, p2.degradations)
            self.assertEqual(p1.dynamic_used_slots, p2.dynamic_used_slots)
            self.assertEqual(p1.dynamic_hook_regs, p2.dynamic_hook_regs)
            self.assertEqual(p1.to_manifest_dict(), p2.to_manifest_dict())

    def test_static_and_dynamic_plans_match_shared_declarations_and_explain_diffs(self) -> None:
        p_static = plan_build(PRESETS["full"], mode="static", img=self.stock_img)
        p_dyn = plan_build(
            PRESETS["full"],
            mode="dynamic",
            img=self.stock_img,
            loader_manifest=self.validated_loader,
        )

        # Shared declarations MUST match identically in content & order
        self.assertEqual(p_static.png_overrides, p_dyn.png_overrides)
        self.assertEqual(p_static.menus, p_dyn.menus)
        self.assertEqual(p_static.ticks, p_dyn.ticks)
        self.assertEqual(p_static.init_fns, p_dyn.init_fns)
        self.assertEqual(p_static.hooks, p_dyn.hooks)
        self.assertEqual(p_static.ram_layout, p_dyn.ram_layout)
        self.assertEqual(p_static.text_slots, p_dyn.text_slots)
        self.assertEqual(p_static.ram_primary_used_bytes, p_dyn.ram_primary_used_bytes)
        self.assertEqual(p_static.ram_ext_used_bytes, p_dyn.ram_ext_used_bytes)

        # Explicit explanation for static-only ui_zh in dynamic mode
        dyn_feat_by_name = {f.name: f for f in p_dyn.features}
        self.assertEqual(dyn_feat_by_name["ui_zh"].status, "static_only")
        self.assertIn("Static-only", dyn_feat_by_name["ui_zh"].reason)
        self.assertTrue(
            any(n.kind == "excluded" and n.feature == "ui_zh" for n in p_dyn.degradations)
        )

        # Gate MUST NOT be filtered wholesale: core files are resident_provided, z52_lv_pipe.c is linked!
        self.assertEqual(dyn_feat_by_name["gate"].status, "resident_provided")
        gate_srcs = {s.path.name: s for s in p_dyn.sources if s.owner == "gate"}
        self.assertEqual(gate_srcs["z52_gate.c"].status, "resident_provided")
        self.assertEqual(gate_srcs["z52_persist.c"].status, "resident_provided")
        self.assertEqual(gate_srcs["z52_fwver.c"].status, "resident_provided")
        self.assertEqual(gate_srcs["z52_lv_pipe.c"].status, "linked")
        self.assertIn("gate", p_dyn.ram_slots_dict)
        self.assertTrue(any(h.feature == "gate" for h in p_dyn.hooks))

        # Every resident source must be marked resident_provided, never linked into WL.PATCH
        res_set = {p.resolve() for p in RESIDENT_LOADER_SOURCES}
        for s in p_dyn.sources:
            if s.status == "linked":
                self.assertNotIn(s.path.resolve(), res_set)

        # N-RAW extra 6 FSFR text slots are pre-allocated in BuildPlan
        fsfr_slots = [ts for ts in p_dyn.text_slots if ts.owner == "nraw_fsfr_fx"]
        self.assertEqual(len(fsfr_slots), 1)
        self.assertEqual(fsfr_slots[0].feature, "nraw_opengate")
        self.assertEqual(fsfr_slots[0].count, 6)

    def test_generators_do_not_reallocate_when_consuming_build_plan(self) -> None:
        if self.stock_img is None:
            self.skipTest("stock eg2270_0120i0.bi required")
        plan = plan_build(PRESETS["full"], mode="static", img=self.stock_img)
        fresh_alloc = TextSlotAllocator.from_target(plan.target)
        cursor_before = fresh_alloc.cursor

        with tempfile.TemporaryDirectory() as td:
            gen_h = Path(td) / "z52_menu_gen.h"
            out_items = generate_menu_tables_header(
                self.stock_img,
                plan.menu_specs,
                gen_h,
                slot_allocator=fresh_alloc,
                target=plan.target,
                allocated_items=plan.allocated_menu_dicts,
            )
            # Allocator cursor MUST NOT advance when pre-allocated BuildPlan items are provided
            self.assertEqual(fresh_alloc.cursor, cursor_before)
            self.assertEqual(fresh_alloc.allocations, [])
            self.assertEqual(out_items, plan.allocated_menu_dicts)

            # NrawOpengateFeature.generate_headers MUST consume ctx.allocated_text_slots without re-allocating
            nraw_feat = next(f for f in plan.active_feature_instances if f.name == "nraw_opengate")
            pb = PatchBuilder(target=plan.target)
            ctx = BuildContext(
                builder=pb,
                gen_dir=Path(td),
                enabled_features=plan.enabled_feature_names,
                profile=plan.profile,
                target=plan.target,
                plan=plan,
                ram_slots=plan.ram_slots_dict,
                text_slots=fresh_alloc,
                allocated_text_slots=plan.text_slot_map,
            )
            nraw_feat.generate_headers(ctx)
            self.assertEqual(fresh_alloc.cursor, cursor_before)
            fsfr_h = (Path(td) / "z52_nraw_vft_fsfr_gen.h").read_text(encoding="utf-8")
            self.assertIn(f"#define Z52_SLOT_FSFR_32_BASE  {plan.text_slot_map['nraw_fsfr_fx'][0]}u", fsfr_h)

    def test_static_dry_run_manifest_ownership(self) -> None:
        if self.stock_img is None:
            self.skipTest("stock eg2270_0120i0.bi required")
        feats = resolve_features(["log", "false_color", "photo_lut"])
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            rep = PatchBuilder().build_features(feats, td_p / "a", "det_a", dry_run=True)
            self.assertEqual(rep["build_plan"]["mode"], "static")
            self.assertTrue(rep["ram_slots"])
            self.assertTrue(rep["menu_items"])
            self.assertTrue(rep["png_overrides"])
            self.assertTrue(rep["hook_chains"])
            for gname in ("z52_ram_slots.h", "z52_menu_gen.h", "z52_png_overrides_gen.h", "z52_hooks.c", "z52_dispatch.c"):
                self.assertTrue((td_p / "a" / "gen" / gname).is_file(), f"Missing generated {gname}")

    def test_eg_only_keyless_build_emits_eg_and_refuses_bin_repack(self) -> None:
        if self.stock_img is None:
            self.skipTest("stock eg2270_0120i0.bi required")
        feats = resolve_features(["gate", "log"])
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            pb = PatchBuilder(
                stock_path=td_p / "missing_stock.bin",
                aes_path=td_p / "missing_aes.bin",
                salt_path=td_p / "missing_salt.bin",
            )
            self.assertIsNone(pb.pkg)
            out_dir = td_p / "eg_out"
            rep = pb.build_features(feats, out_dir, "eg_test", eg_only=True)
            self.assertFalse(rep["dry_run"])
            self.assertTrue(rep["eg_only"])
            self.assertIsNone(rep["package_output"])
            self.assertTrue(Path(rep["eg_output"]).is_file())
            self.assertTrue((out_dir / "manifest.json").is_file())
            fail_dir = td_p / "fail_repack"
            with self.assertRaisesRegex(RuntimeError, r"--eg-only"):
                pb.build_and_verify(fail_dir, "fail_repack", dry_run=False)
            self.assertFalse(fail_dir.exists())
            fail_static = td_p / "fail_static"
            with self.assertRaisesRegex(RuntimeError, r"--eg-only"):
                pb.build_features(feats, fail_static, "fail_static", dry_run=False, eg_only=False)
            self.assertFalse(fail_static.exists())


class TestProfileAndDebugCapabilityGating(unittest.TestCase):
    """§4.2: release|debug isolation, debug_only rejection, and release-loader debug capability gating."""

    def test_release_rejects_debug_only_features_in_both_modes(self) -> None:
        rel_loader = _make_fake_validated_manifest("release")
        for mode in ("static", "dynamic"):
            with self.assertRaisesRegex(ValueError, "Release build rejects debug_only feature"):
                plan_build(
                    [_DebugOptionalCapFeature()],
                    mode=mode,
                    profile="release",
                    loader_manifest=rel_loader if mode == "dynamic" else None,
                )

    def test_release_rejects_debug_loader_manifest(self) -> None:
        dbg_loader = _make_fake_validated_manifest("debug")
        with self.assertRaisesRegex(ValueError, "Release build refuses non-release Loader manifest"):
            plan_build(
                ["false_color"],
                mode="dynamic",
                profile="release",
                loader_manifest=dbg_loader,
            )

    def test_debug_patch_on_release_loader_enforces_required_and_degrades_optional_capabilities(self) -> None:
        rel_loader = _make_fake_validated_manifest("release")
        dbg_loader = _make_fake_validated_manifest("debug")
        self.assertEqual(rel_loader.capabilities & LOADER_CAP_DEBUG_PROFILE, 0)
        self.assertNotEqual(dbg_loader.capabilities & LOADER_CAP_DEBUG_PROFILE, 0)

        # Required debug loader capability -> error on release loader, succeeds on debug loader
        with self.assertRaisesRegex(ValueError, r"dbg_req_cap.*loader_profile=release.*loader_debug_profile"):
            plan_build(
                [_DebugRequiredCapFeature()],
                mode="dynamic",
                profile="debug",
                loader_manifest=rel_loader,
            )
        ok_req = plan_build(
            [_DebugRequiredCapFeature()],
            mode="dynamic",
            profile="debug",
            loader_manifest=dbg_loader,
        )
        self.assertEqual(ok_req.features[0].status, "linked")
        self.assertEqual(ok_req.degradations, ())

        # Optional debug loader capability -> degrades cleanly on release loader and writes report
        deg_plan = plan_build(
            [_DebugOptionalCapFeature()],
            mode="dynamic",
            profile="debug",
            loader_manifest=rel_loader,
        )
        self.assertEqual(deg_plan.features[0].status, "degraded")
        self.assertEqual(deg_plan.features[0].degraded_capabilities, ("loader_debug_profile",))
        self.assertEqual(len(deg_plan.degradations), 1)
        self.assertEqual(deg_plan.degradations[0].kind, "degraded")
        self.assertEqual(deg_plan.degradations[0].capability, "loader_debug_profile")
        self.assertIn("basic mode", deg_plan.degradations[0].reason)
        rep = deg_plan.to_manifest_dict()
        self.assertEqual(len(rep["degradations"]), 1)  # type: ignore[arg-type]


class TestTargetProfileAndMockPortability(unittest.TestCase):
    """§4.3: Single-source TargetProfile, bare fallback removal, mock replacement & refusal."""

    def test_c120_profile_matches_single_source_and_photo_lut_has_no_bare_fallbacks(self) -> None:
        self.assertEqual(Z52_C120_PROFILE.id, "z52_c120")
        self.assertTrue(Z52_C120_PROFILE.flashable)
        self.assertEqual(dict(Z52_C120_PROFILE.fw_funcs), FW_FUNCS)
        self.assertEqual(dict(Z52_C120_PROFILE.fw_hooks), FW_HOOKS)
        self.assertEqual(set(Z52_C120_PROFILE.png_icon_groups.keys()), set(PNG_ICON_GROUPS.keys()))
        self.assertEqual(set(Z52_C120_PROFILE.menu_target_meta.keys()), set(MENU_TARGET_META.keys()))

        photo_lut_src = (ROOT / "features" / "photo" / "photo_lut" / "feature.py").read_text(encoding="utf-8")
        self.assertNotIn("getattr(FW_DATA", photo_lut_src)
        tree = ast.parse(photo_lut_src)
        bare_rom_literals = [
            hex(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
            and node.value >= 0x40000000
        ]
        self.assertEqual(bare_rom_literals, [], f"Found bare ROM/MMIO address literals in photo_lut/feature.py: {bare_rom_literals}")

    def test_mock_target_is_strictly_non_flashable(self) -> None:
        mock = make_mock_target_profile(Z52_C120_PROFILE, id="sim_z99")
        self.assertFalse(mock.flashable)
        with self.assertRaisesRegex(ValueError, "non-flashable"):
            mock.assert_flashable()

        if STOCK_MAIN_BI.is_file():
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "should_not_exist"
                pb = PatchBuilder(target=mock)
                with self.assertRaisesRegex(ValueError, "non-flashable"):
                    pb.build_features([_PortablePilotFeature()], out_dir=out_dir, name="sim_pkg", dry_run=False)
                self.assertFalse(out_dir.exists())
                with self.assertRaisesRegex(ValueError, "non-flashable"):
                    pb.build_and_verify(out_dir=out_dir, name="sim_pkg")
                self.assertFalse(out_dir.exists())

    def test_c120_only_features_do_not_silently_enable_on_other_targets(self) -> None:
        mock_other = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_other",
            capabilities=("png_service", "native_menu", "resource_alloc"),
        )
        for feat_name in ("ui_zh", "nraw_opengate", "raw_precapture", "photo_lut", "log"):
            with self.subTest(feature=feat_name):
                with self.assertRaisesRegex(ValueError, r"sim_other"):
                    plan_build([feat_name], mode="static", target=mock_other)

    def test_mock_target_replaces_png_and_menu_bindings_without_touching_feature_code(self) -> None:
        pilot = _PortablePilotFeature()
        mock_a = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_alpha",
            capabilities=("png_service", "native_menu", "hdr_preview"),
            fw_hooks={
                "mock_png_0": (0x4033626C, 0x40339094),
            },
            png_asset_hook_keys=("mock_png_0",),
            png_icon_groups={
                "pilot_badge": {"kind": "exact_pair", "solid_id": 4001, "outline_id": 4002},
            },
            budget_overrides={
                "text_slot_item_base": 200,
                "text_slot_max": 240,
                "menu_item_id_base": 20000,
            },
        )
        mock_b_meta = {k: dict(v) for k, v in Z52_C120_PROFILE.menu_target_meta.items()}
        mock_b_meta["video"] = {
            **mock_b_meta["video"],
            "stock_count": 20,
            "reuse_hidden_items": ((11, 0x7777),),
        }
        mock_b = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_beta",
            capabilities=("png_service", "native_menu"),  # lacks optional hdr_preview
            fw_hooks={
                "mock_png_alt": (0x40336404, 0x40339094),
            },
            png_asset_hook_keys=("mock_png_alt",),
            png_icon_groups={
                "pilot_badge": {"kind": "exact_pair", "solid_id": 5501, "outline_id": 5502},
            },
            menu_target_meta=mock_b_meta,
            budget_overrides={
                "text_slot_item_base": 210,
                "text_slot_max": 240,
                "menu_item_id_base": 30000,
            },
        )

        plan_a = plan_build([pilot], mode="static", target=mock_a)
        plan_b = plan_build([pilot], mode="static", target=mock_b)

        # PNG icon IDs & hook sites changed purely via TargetProfile
        self.assertEqual((plan_a.png_overrides[0].solid_id, plan_a.png_overrides[0].outline_id), (4001, 4002))
        self.assertEqual((plan_b.png_overrides[0].solid_id, plan_b.png_overrides[0].outline_id), (5501, 5502))
        self.assertEqual({h.spec.target_va for h in plan_a.hooks}, {0x4033626C})
        self.assertEqual({h.spec.target_va for h in plan_b.hooks}, {0x40336404})

        # Generated PNG header reflects replaced target icon IDs
        with tempfile.TemporaryDirectory() as td:
            ha = Path(td) / "a.h"
            hb = Path(td) / "b.h"
            generate_png_overrides_header(list(plan_a.png_overrides), ha)
            generate_png_overrides_header(list(plan_b.png_overrides), hb)
            self.assertIn("4001u, 4002u", ha.read_text(encoding="utf-8"))
            self.assertIn("5501u, 5502u", hb.read_text(encoding="utf-8"))

        # Menu IDs, text slots, and hidden-row reuse changed purely via TargetProfile
        self.assertEqual(plan_a.menus[0].label_slot, 200)
        self.assertEqual(plan_a.menus[0].parent_item_id, 20000)
        self.assertIsNone(plan_a.menus[0].reused_stock_row)

        self.assertEqual(plan_b.menus[0].label_slot, 210)
        self.assertEqual(plan_b.menus[0].parent_item_id, 0x7777)
        self.assertEqual(plan_b.menus[0].reused_stock_row, 11)
        self.assertEqual(plan_b.menus[0].opt_item_base, 30000)

        # Optional capability missing on sim_beta -> cleanly degraded with reason
        self.assertEqual(plan_a.features[0].status, "linked")
        self.assertEqual(plan_a.degradations, ())
        self.assertEqual(plan_b.features[0].status, "degraded")
        self.assertEqual(plan_b.features[0].degraded_capabilities, ("hdr_preview",))
        self.assertEqual(len(plan_b.degradations), 1)
        self.assertIn("HDR preview disabled", plan_b.degradations[0].reason)

    def test_missing_required_bindings_report_feature_and_target(self) -> None:
        pilot = _PortablePilotFeature()
        base_mock = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_missing",
            capabilities=("png_service", "native_menu"),
            png_icon_groups={"pilot_badge": {"kind": "exact_pair", "solid_id": 4001, "outline_id": 4002}},
        )

        # 1. Missing required PNG icon group
        m_no_group = make_mock_target_profile(base_mock, id="sim_no_group", png_icon_groups={})
        with self.assertRaisesRegex(ValueError, r"pilot_portable.*sim_no_group.*pilot_badge"):
            plan_build([pilot], mode="static", target=m_no_group)

        # 2. Missing required PNG hook binding
        m_no_hook = make_mock_target_profile(base_mock, id="sim_no_hook", drop_fw_hooks=("png_asset_get_0",))
        with self.assertRaisesRegex(ValueError, r"pilot_portable.*sim_no_hook.*png_asset_get_0"):
            plan_build([pilot], mode="static", target=m_no_hook)

        # 3. Missing required native menu target
        m_no_menu = make_mock_target_profile(base_mock, id="sim_no_menu", menu_valid_targets=("photo",))
        with self.assertRaisesRegex(ValueError, r"pilot_portable.*sim_no_menu.*video"):
            plan_build([pilot], mode="static", target=m_no_menu)

        # 4. Missing required target capability
        m_no_cap = make_mock_target_profile(base_mock, id="sim_no_cap", drop_capabilities=("png_service",))
        with self.assertRaisesRegex(ValueError, r"pilot_portable.*sim_no_cap.*png_service"):
            plan_build([pilot], mode="static", target=m_no_cap)

        # 5. Missing hook binding on real pilot feature (PhotoLutFeature) reports photo_lut + target
        m_no_mipu = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_no_mipu",
            drop_fw_hooks=("pc_lv_stage0",),
        )
        with self.assertRaisesRegex(ValueError, r"photo_lut.*sim_no_mipu.*pc_lv_stage0"):
            PhotoLutFeature().hooks(m_no_mipu)

    def test_shrinking_resource_budgets_fails_before_output_and_reports_shortfall(self) -> None:
        # 1. RAM budget shrunk (primary + ext both too small for 4096 B feature)
        m_small_ram = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_small_ram",
            budget_overrides={
                "feature_ram_limit_va": Z52_C120_PROFILE.budgets.primary_feature_ram_start_va + 1024,
                "ext_ram_limit_va": Z52_C120_PROFILE.budgets.ext_ram_va + 1024,
            },
        )
        with self.assertRaisesRegex(ValueError, r"heavy_ram.*available 1024B, shortfall 3072B"):
            plan_build([_HeavyRamFeature()], mode="static", target=m_small_ram)

        # Verify dry-run build fails before creating output directory!
        if STOCK_MAIN_BI.is_file():
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "out_ram"
                with self.assertRaisesRegex(ValueError, r"heavy_ram.*shortfall 3072B"):
                    PatchBuilder(target=m_small_ram).build_features(
                        [_HeavyRamFeature()], out_dir=out_dir, name="ram_fail", dry_run=True
                    )
                self.assertFalse(out_dir.exists())

        # 2. Text slot budget shrunk (4 items need 8 slots, give only 5 slots -> shortfall 1 on item 2)
        m_small_text = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_small_text",
            budget_overrides={
                "text_slot_item_base": 180,
                "text_slot_max": 184,  # 5 slots: item 0 (180..181), item 1 (182..183), item 2 needs 2 (avail 1, shortfall 1)
            },
        )
        with self.assertRaisesRegex(ValueError, r"many_menus:menu:many_item_2.*available 1, shortfall 1"):
            plan_build([_ManyMenuFeature()], mode="static", target=m_small_text)

        # 3. Loader tick budget shrunk
        m_small_ticks = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_small_ticks",
            budget_overrides={"loader_max_ticks": 1},
        )
        with self.assertRaisesRegex(ValueError, r"tick budget exhausted.*sim_small_ticks.*shortfall 1"):
            plan_build(
                [_DebugOptionalCapFeature(), _PortablePilotFeature()],
                mode="dynamic",
                profile="debug",
                target=make_mock_target_profile(
                    m_small_ticks,
                    id="sim_small_ticks",
                    png_icon_groups={"pilot_badge": {"kind": "exact_pair", "solid_id": 4001, "outline_id": 4002}},
                ),
            )

        # 4. Cave budget shrunk
        m_small_cave = make_mock_target_profile(
            Z52_C120_PROFILE,
            id="sim_small_cave",
            budget_overrides={"cave_code_limit": Z52_C120_PROFILE.budgets.cave_code_start + 1024},
        )
        cave = CaveAllocator.from_target(m_small_cave)
        with self.assertRaisesRegex(ValueError, r"pilot_blob.*available 1024B, shortfall 1024B"):
            cave.reserve(2048, "pilot_blob")

    def test_p1_text_slot_guards_static_only_ram_and_mock_id_parity(self) -> None:
        # 1. Mock target cannot reuse flashable target id
        with self.assertRaisesRegex(ValueError, "cannot reuse flashable target id"):
            make_mock_target_profile(Z52_C120_PROFILE, id="z52_c120")

        # 2. Duplicate text_slot_requests owner rejected by plan_build
        class _DupTextA(Feature):
            name = "dup_text_a"
            domain = "video"
            c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)

            def text_slot_requests(self) -> tuple[tuple[str, int], ...]:
                return (("shared_owner", 2),)

        class _DupTextB(Feature):
            name = "dup_text_b"
            domain = "video"
            c_sources = (ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",)

            def text_slot_requests(self) -> tuple[tuple[str, int], ...]:
                return (("shared_owner", 3),)

        with self.assertRaisesRegex(ValueError, "Duplicate item text slot owner 'shared_owner'"):
            plan_build([_DupTextA(), _DupTextB()], mode="static", target=Z52_C120_PROFILE)

        # 3. Frozen BuildContext rejects undeclared text slot & count mismatch
        plan_ok = plan_build([_DupTextA()], mode="static", target=Z52_C120_PROFILE)
        seeded = TextSlotAllocator.from_target(Z52_C120_PROFILE)
        seeded.cursor = plan_ok.text_slot_item_next
        ctx = BuildContext(
            builder=None,  # type: ignore[arg-type]
            gen_dir=Path("/tmp"),
            enabled_features=plan_ok.enabled_feature_names,
            profile=plan_ok.profile,
            target=Z52_C120_PROFILE,
            plan=plan_ok,
            text_slots=seeded,
            allocated_text_slots=plan_ok.text_slot_map,
        )
        self.assertEqual(ctx.get_text_slot("shared_owner", 2), Z52_C120_PROFILE.budgets.text_slot_item_base)
        with self.assertRaisesRegex(ValueError, "count mismatch"):
            ctx.get_text_slot("shared_owner", 6)
        with self.assertRaisesRegex(ValueError, "Undeclared text slot request"):
            ctx.get_text_slot("typo_owner", 2)
        # Seeded allocator cannot collide with pre-allocated slots
        self.assertGreaterEqual(ctx.text_slots.cursor, Z52_C120_PROFILE.budgets.text_slot_item_base + 2)

        # 4. Excluded static_only feature with ram_bytes > 0 must not reserve RAM in dynamic mode
        class _StaticOnlyRamFeature(Feature):
            name = "static_ram_only"
            domain = "core"
            static_only = True
            ram_bytes = 2048

        dyn_plan = plan_build(
            [_DupTextA(), _StaticOnlyRamFeature()],
            mode="dynamic",
            target=Z52_C120_PROFILE,
        )
        self.assertNotIn("static_ram_only", {r.owner for r in dyn_plan.ram_layout})

        # 5. PatchBuilder.build_features rejects profile mismatch against pre-built plan
        if STOCK_MAIN_BI.is_file():
            b = PatchBuilder(target=Z52_C120_PROFILE)
            dbg_plan = plan_build(["log"], mode="static", profile="debug", target=Z52_C120_PROFILE, img=b.img)
            with tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(ValueError, "BuildPlan profile"):
                    b.build_features([], Path(td), "mismatch", dry_run=True, profile="release", plan=dbg_plan)

    def test_make_hook_all_four_kinds_and_validation(self) -> None:
        t = Z52_C120_PROFILE

        # 1. kind="bl" (2-tuple and explicit 3-tuple)
        h_bl = t.make_hook("lv_disp_submit", "my_bl_fn", stage="after", priority=25, purpose="bl test", feature="demo")
        self.assertEqual(h_bl.kind, "bl")
        self.assertTrue(h_bl.link)
        self.assertEqual((h_bl.target_va, h_bl.orig_callee), (0x402D5C28, t.fw_funcs["fw_disp_lv_submit"]))
        self.assertEqual((h_bl.fn, h_bl.stage, h_bl.priority, h_bl.purpose), ("my_bl_fn", "after", 25, "bl test"))
        self.assertIsNone(h_bl.skip_va)
        self.assertIsNone(h_bl.orig_insn)

        h_bl3 = t.make_hook("og_dims_0", "my_bl3_fn", feature="demo")
        self.assertEqual(h_bl3.kind, "bl")
        self.assertTrue(h_bl3.link)

        # 2. kind="b_call" (3-tuple)
        h_bcall = t.make_hook("lv_disp_task_submit", "my_bcall_fn", stage="before", priority=60, feature="demo")
        self.assertEqual(h_bcall.kind, "b_call")
        self.assertFalse(h_bcall.link)
        self.assertEqual((h_bcall.target_va, h_bcall.orig_callee), (0x402BF514, t.fw_funcs["fw_disp_lv_task_submit"]))

        # 3. kind="b_tail_regs" (3-tuple, before-only)
        h_tail = t.make_hook("lv_mask_0", "my_tail_fn", stage="before", feature="demo")
        self.assertEqual(h_tail.kind, "b_tail_regs")
        self.assertFalse(h_tail.link)
        with self.assertRaisesRegex(ValueError, "only supports stage='before'"):
            t.make_hook("lv_mask_0", "my_tail_fn", stage="after", feature="demo")

        # 4. kind="b_cond_skip" (5-tuple, before-only)
        h_skip = t.make_hook("tdec_e_rel", "my_skip_fn", stage="before", feature="demo")
        self.assertEqual(h_skip.kind, "b_cond_skip")
        self.assertFalse(h_skip.link)
        self.assertEqual(h_skip.target_va, 0x40E765DC)
        self.assertEqual(h_skip.orig_callee, 0x40E765DC + 4)
        self.assertEqual(h_skip.skip_va, t.fw_funcs["fw_tdec_e_rel_skip"])
        self.assertEqual(h_skip.orig_insn, 0xF94362E0)
        with self.assertRaisesRegex(ValueError, "only supports stage='before'"):
            t.make_hook("tdec_e_rel", "my_skip_fn", stage="after", feature="demo")

        # 5. Error validation: missing key & malformed FW_HOOKS entries
        with self.assertRaisesRegex(ValueError, "missing firmware hook binding 'no_such_hook'"):
            t.make_hook("no_such_hook", "my_fn", feature="demo")

        bad_mock = make_mock_target_profile(
            t,
            id="sim_bad_hooks",
            fw_hooks={
                "bad_len": (0x40000000, 0x40000004, "bl", 0),
                "bad_cond3": (0x40000000, 0x40000004, "b_cond_skip"),
                "bad_kind5": (0x40000000, 0x40000004, "bl", 0x40000008, 0xD503201F),
            },
        )
        with self.assertRaisesRegex(ValueError, "unsupported tuple length 4"):
            bad_mock.make_hook("bad_len", "my_fn", feature="demo")
        with self.assertRaisesRegex(ValueError, "requires a 5-tuple"):
            bad_mock.make_hook("bad_cond3", "my_fn", feature="demo")
        with self.assertRaisesRegex(ValueError, "only supported for kind='b_cond_skip'"):
            bad_mock.make_hook("bad_kind5", "my_fn", feature="demo")


class TestBuildPlanCliDynamicDeterminism(unittest.TestCase):
    """End-to-end CLI check: shuffled --features produces byte-identical Pure-RO WL.PATCH + ownership report."""

    @unittest.skipUnless(LOADER_MANIFEST.is_file() and STOCK_MAIN_BI.is_file(), "Loader manifest & stock MAIN required")
    def test_cli_build_patch_shuffled_determinism_and_manifest_plan(self) -> None:
        validated = verify_loader_manifest(LOADER_MANIFEST, expected_profile="release")
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            out1 = td_p / "sd1"
            out2 = td_p / "sd2"
            for out_dir, feats_arg in (
                (out1, "log,false_color,photo_lut"),
                (out2, "photo_lut,false_color,log,photo_lut,gate"),
            ):
                res = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(ROOT / "patch.py"),
                        "--build-patch",
                        "--loader-manifest",
                        str(LOADER_MANIFEST),
                        "--features",
                        feats_arg,
                        "--out-dir",
                        str(out_dir),
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"patch.py failed:\n{res.stdout}\n{res.stderr}")

            p1 = (out1 / "Z52" / "WL.PATCH").read_bytes()
            p2 = (out2 / "Z52" / "WL.PATCH").read_bytes()
            self.assertEqual(p1, p2, "Shuffled/duplicated CLI --features produced different WL.PATCH bytes")

            hdr = verify_wl_patch_against_manifest(p1, validated)
            self.assertEqual(hdr.data_size, 0)
            self.assertEqual(hdr.bss_size, 0)

            m1 = json.loads((out1 / "patch_manifest.json").read_text(encoding="utf-8"))
            m2 = json.loads((out2 / "patch_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(m1["build_plan"], m2["build_plan"])
            bp = m1["build_plan"]
            self.assertEqual(bp["mode"], "dynamic")
            self.assertEqual(bp["profile"], "release")
            self.assertEqual(bp["target"]["id"], "z52_c120")
            self.assertTrue(any(r["owner"] == "png_service" for r in bp["ram_layout"]))
            self.assertTrue(any(s["owner"] == "gate" and s["status"] == "linked" for s in bp["sources"]))
            self.assertTrue(any(s["owner"] == "gate" and s["status"] == "resident_provided" for s in bp["sources"]))


if __name__ == "__main__":
    unittest.main()

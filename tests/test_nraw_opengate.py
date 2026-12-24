"""Unit & binary verification tests for features/video/nraw_opengate (OpenGate 6K/4K 3:2)."""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from features.video.nraw_opengate import NrawOpengateFeature
from features.video.nraw_opengate.feature import (
    NRAW_RATE_ROW_SITES,
    OG_ACTIVE_GEOM_SITES,
    OG_CLASSIFY_CALLEE,
    OG_CLASSIFY_SITES,
    OG_CODED_GEOM_SITES,
    OG_DIMS_CALLEE,
    OG_DIMS_SITES,
    OG_NRAW_BUDGET_CALLEE,
    OG_NRAW_BUDGET_SITES,
    OG_NRAW_HEADER_CALLEE,
    OG_NRAW_HEADER_SITES,
    OG_PLAN_CALLEE,
    OG_PLAN_SITES,
    OG_PLAN_TYPE_MOV_CALLEE,
    OG_PLAN_TYPE_MOV_SITE,
    OG_REDUCED_GEOM_SITES,
    OG_SENS_COPY_SITE,
    OG_SENS_MEMCPY_CALLEE,
    OG_SIZE_4K_SITE,
    OG_SIZE_4K_TARGET,
    OG_SIZE_6K_SITE,
    OG_SIZE_6K_TARGET,
    estimate_nraw_bitrate,
    generate_vft_fsfr_header,
)
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.hooks import generate_hooks_source
from z52patch.image import Image, va_to_offset as _va_to_off
from z52patch.slots import (
    LOADER_HOOK_SLOTS,
    LOADER_MAX_SLOTS,
    LOADER_SLOT_BY_VA,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    slots_for_profile,
)

ROOT = Path(__file__).resolve().parent.parent
NRAW_DIR = ROOT / "features" / "video" / "nraw_opengate"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"


class TestNrawOpengateFeature(unittest.TestCase):
    @unittest.skipUnless(STOCK_MAIN_BI.exists() and shutil.which("clang") and
                         Path("/proc/self/maps").exists(), "Linux, stock EG and clang required")
    def test_native_format_transitions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([NrawOpengateFeature()], target=Z52_C120_PROFILE),
                tmp / "z52_settings_gen.h",
            )
            generate_vft_fsfr_header(Image(STOCK_MAIN_BI.read_bytes()[:-2]),
                                     tmp / "z52_nraw_vft_fsfr_gen.h", fsfr_slot_base=292)
            for cname in ("nraw_opengate.c", "nraw_menu.c", "nraw_hooks.c"):
                src = (NRAW_DIR / cname).read_text()
                (tmp / cname).write_text(re.sub(r'"dmb ish(st)?"', '""', src))
            compile_and_run_host_c(
                self,
                ROOT / "tests" / "nraw_transition.c",
                include_dirs=[tmp, NRAW_DIR],
                extra_flags=("-ffunction-sections", "-fdata-sections", "-DZ52_RAM_NRAW_OPENGATE_VA=(Z52_STATE_RAM_VA + 0x1000ULL)"),
                link_flags=("-Wl,--gc-sections",),
                work_dir=tmp,
                exe_name="transition",
            )

    def test_metadata_and_menu_specs(self) -> None:
        feat = NrawOpengateFeature()
        self.assertEqual(feat.name, "nraw_opengate")
        self.assertEqual(feat.domain, "video")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_nraw_opengate_tick")
        self.assertEqual(feat.ram_bytes, 32592)

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].id, "nraw_quality")
        self.assertEqual(items[0].title.en, "Video quality (N-RAW)")
        self.assertEqual(items[0].title.zh, "视频品质 (N-RAW)")
        self.assertEqual(items[0].widget_kind, "panel")
        self.assertEqual(len(items[0].widget.rows), 1)
        self.assertEqual(items[0].widget.rows[0].kind, "stepper")
        self.assertEqual(items[0].widget.rows[0].get_fn, "z52_nraw_quality_step_get")
        self.assertEqual(items[0].widget.rows[0].set_fn, "z52_nraw_quality_step_set")
        self.assertEqual(items[0].target, "video")
        self.assertEqual(items[0].after_stock_row, 9)

    def test_v60_bitrate_math(self) -> None:
        _, mb_basic_4k, safe_basic_4k = estimate_nraw_bitrate(4032, 2268, 10, fps=24)
        self.assertTrue(safe_basic_4k)
        self.assertLessEqual(mb_basic_4k, 40)

        _, mb_og4k_24_basic, safe_og4k_24_basic = estimate_nraw_bitrate(4032, 2688, 10, fps=24)
        _, mb_og4k_30_basic, safe_og4k_30_basic = estimate_nraw_bitrate(4032, 2688, 10, fps=30)
        _, mb_og4k_30_low, safe_og4k_30_low = estimate_nraw_bitrate(4032, 2688, 8, fps=30)
        self.assertTrue(safe_og4k_24_basic)
        self.assertTrue(safe_og4k_30_basic)
        self.assertTrue(safe_og4k_30_low)
        self.assertLessEqual(mb_og4k_24_basic, 40)
        self.assertLessEqual(mb_og4k_30_basic, 50)
        self.assertLessEqual(mb_og4k_30_low, 40)

        _, mb_6k_24_low, safe_6k_24_low = estimate_nraw_bitrate(6048, 3402, 8, fps=24)
        self.assertTrue(safe_6k_24_low)
        self.assertLessEqual(mb_6k_24_low, 60)

        _, mb_og6k_norm, safe_og6k_norm = estimate_nraw_bitrate(6048, 4032, 15, fps=24)
        self.assertFalse(safe_og6k_norm)
        self.assertGreater(mb_og6k_norm, 100)

    def test_hooks_count_kinds_and_loader_slot_coverage(self) -> None:
        feat = NrawOpengateFeature()
        specs = feat.hooks()
        unique_sites = (
            list(NRAW_RATE_ROW_SITES)
            + list(OG_ACTIVE_GEOM_SITES)
            + list(OG_CODED_GEOM_SITES)
            + list(OG_REDUCED_GEOM_SITES)
            + [site for site, _kind in OG_PLAN_SITES]
            + [OG_PLAN_TYPE_MOV_SITE]
            + list(OG_DIMS_SITES)
            + [OG_SENS_COPY_SITE]
            + [OG_SIZE_6K_SITE, OG_SIZE_4K_SITE]
            + list(OG_CLASSIFY_SITES)
            + list(OG_NRAW_BUDGET_SITES)
            + list(OG_NRAW_HEADER_SITES)
            + [0x40F4F034, 0x40F4F3A0, 0x40F01118, 0x40F011C8, 0x40F03854, 0x40F038CC]
            + [0x40EFEC0C, 0x40EFEC34, 0x40CF0174, 0x40FE6AB8, 0x403A8D98]
        )
        self.assertEqual(len(unique_sites), 56)
        self.assertEqual(len(set(unique_sites)), 56)
        self.assertEqual(len(specs), 98)

        # Verify every OpenGate hook site is covered by a matching resident Loader v2 slot & physical call site
        rel_slots = slots_for_profile("release")
        rel_sites = tuple(site for s in rel_slots for site in s.sites)
        self.assertEqual(LOADER_MAX_SLOTS, 128)
        self.assertEqual(len(rel_slots), 62)
        self.assertEqual(len(rel_sites), 109)

        by_site: dict[int, dict[str, tuple[int, str, str]]] = {}
        for s in specs:
            self.assertIn(s.stage, ("before", "after"))
            self.assertIn(s.kind, ("bl", "b_call", "b_tail_regs", "b_cond_skip"))
            self.assertEqual(s.target_va & 3, 0)
            self.assertEqual(s.orig_callee & 3, 0)
            self.assertIn(s.target_va, LOADER_SLOT_BY_VA, f"Missing loader slot for {s.target_va:#x}")
            _slot, site = LOADER_SLOT_BY_VA[s.target_va]
            self.assertEqual(site.orig_callee, s.orig_callee)
            self.assertEqual(site.kind, s.kind)
            self.assertEqual(site.link, s.link)
            by_site.setdefault(s.target_va, {})[s.stage] = (s.orig_callee, s.fn, s.kind)

        self.assertEqual(set(by_site.keys()), set(unique_sites))
        self.assertEqual(by_site[0x4103AEB4]["after"], (OG_PLAN_CALLEE, "z52_og_plan_after", "b_call"))
        self.assertEqual(by_site[OG_PLAN_TYPE_MOV_SITE]["after"], (OG_PLAN_TYPE_MOV_CALLEE, "z52_og_plan_type_mov_after", "b_call"))
        self.assertEqual(by_site[OG_SIZE_6K_SITE]["before"], (OG_SIZE_6K_TARGET, "z52_og_size_6k_tail", "b_tail_regs"))
        self.assertEqual(by_site[OG_SIZE_4K_SITE]["before"], (OG_SIZE_4K_TARGET, "z52_og_size_4k_tail", "b_tail_regs"))
        self.assertEqual(by_site[OG_SENS_COPY_SITE]["after"], (OG_SENS_MEMCPY_CALLEE, "z52_og_sens_copy_after", "bl"))
        for site in OG_DIMS_SITES:
            self.assertEqual(by_site[site]["after"], (OG_DIMS_CALLEE, "z52_og_dims_after", "bl"))
        for site in OG_CLASSIFY_SITES:
            self.assertEqual(by_site[site]["after"], (OG_CLASSIFY_CALLEE, "z52_og_cls_after", "bl"))
        for site in OG_NRAW_BUDGET_SITES:
            self.assertEqual(by_site[site]["before"], (OG_NRAW_BUDGET_CALLEE, "z52_og_budget_before", "bl"))
        for site in OG_NRAW_HEADER_SITES:
            self.assertEqual(by_site[site]["after"], (OG_NRAW_HEADER_CALLEE, "z52_og_nraw_header_after", "bl"))

    def test_layer_decoupling_and_nctg_safety(self) -> None:
        src = "\n".join(
            (NRAW_DIR / cname).read_text(encoding="utf-8")
            for cname in ("nraw_internal.h", "nraw_opengate.c", "nraw_menu.c", "nraw_hooks.c")
        )

        # All 4 NCTG wrappers must write to output record `a1` (never corrupting input context `a0`)
        self.assertIn("z52_og_nctg_width_wrap", src)
        self.assertIn("a1 + 0xA4ULL", src)
        self.assertIn("a1 + 0xA6ULL", src)
        self.assertIn("a1 + 0x102ULL", src)
        self.assertIn("a1 + 0x104ULL", src)
        self.assertIn("a1 + 0x336ULL", src)
        self.assertIsNone(
            re.search(r"\ba0\s*\+\s*0x(?:A4|A6|102|104|336)\b", src),
            "NCTG wrapper must NEVER write to input context a0",
        )
        # 4K 3:2 (coded 4040x2692, active 4032x2688) keeps L/R=4 and sets T/B=2, y=2
        self.assertIn("wr8(ratio + 3ULL, 2u);", src)
        self.assertIn("wr8(ratio + 4ULL, 2u);", src)
        self.assertIn("wle16_u(ifd + 2ULL, 2u);", src)
        self.assertNotIn("wr8(ratio + 1ULL, 6u);", src)

        # Must gate on FW_OG_SHOOT_MODE_VA (Photo mode restore) and must NOT redirect 6K rows 75..77 to 4K
        self.assertIn("FW_OG_SHOOT_MODE_VA", src)
        self.assertNotIn("row + 12u", src)

        # Verify all callback symbols exist
        for sym in (
            "z52_nraw_rate_row_before",
            "z52_nraw_rate_row_after",
            "z52_og_active_geom_before",
            "z52_og_active_geom_after",
            "z52_og_coded_geom_before",
            "z52_og_coded_geom_after",
            "z52_og_reduced_geom_before",
            "z52_og_reduced_geom_after",
            "z52_og_plan_before",
            "z52_og_plan_after",
            "z52_og_plan_type_mov_before",
            "z52_og_plan_type_mov_after",
            "z52_og_dims_before",
            "z52_og_dims_after",
            "z52_og_sens_copy_before",
            "z52_og_sens_copy_after",
            "z52_og_size_6k_tail",
            "z52_og_size_4k_tail",
            "z52_og_cls_before",
            "z52_og_cls_after",
            "z52_og_budget_before",
            "z52_og_nraw_header_before",
            "z52_og_nraw_header_after",
        ):
            self.assertIn(f"void {sym}(uint64_t *regs)", src)

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_stock_binary_all_55_branch_sites_and_data_tables(self) -> None:
        fw = STOCK_MAIN_BI.read_bytes()
        image = Image(fw[:-2])
        for i in range(6):
            block = image.read(0x0A02961038 + (25 + i) * 24, 24)
            self.assertEqual(struct.unpack_from("<QI", block), (0x0A03EA2348 + i * 704, 704))
        loader = (ROOT / "runtime/core/z52_loader.c").read_text()
        self.assertNotIn("z52_resident_movie_plan", loader)
        # Slot 19 must remain stock og_plan_type_mov in canonical Loader v2 table
        slot19 = next(s for s in LOADER_HOOK_SLOTS if s.id == 19)
        self.assertEqual(slot19.name, "og_plan_type_mov")
        self.assertEqual(slot19.orig_sym, "fw_og_plan_type_mov")

        # 1. Verify all BL, B, and b_cond_skip hook sites match exact AArch64 instruction encoding in stock ROM
        feat = NrawOpengateFeature()
        for spec in feat.hooks():
            actual = struct.unpack_from("<I", fw, _va_to_off(spec.target_va))[0]
            if spec.kind == "b_cond_skip":
                self.assertEqual(actual, spec.orig_insn)
                continue
            imm = ((spec.orig_callee - spec.target_va) >> 2) & 0x3FFFFFF
            opcode = 0x94000000 if spec.link else 0x14000000
            expected = opcode | imm
            self.assertEqual(
                actual,
                expected,
                f"{'BL' if spec.link else 'B'} mismatch at {spec.target_va:#x} -> {spec.orig_callee:#x} "
                f"(actual={actual:#010x}, expected={expected:#010x})",
            )

        # 2. Verify both TENC factor tables in .data
        expected_tenc = (10, 20, 30, 40, 50, 60, 70, 15, 25)
        for tbl_va in (0x0A02AF52C0, 0x0A02AF5310):
            vals = struct.unpack_from("<9I", fw, _va_to_off(tbl_va))
            self.assertEqual(vals, expected_tenc, f"TENC table mismatch at {tbl_va:#x}")

        # 3. Verify N-RAW ring slot plan (7,763,456 B x 174)
        total, slot, cnt = struct.unpack_from("<3I", fw, _va_to_off(0x0A02B47A1C))
        self.assertEqual((total, slot, cnt), (1350841344, 7763456, 174))

        # 4. Verify all 10 static og_sync .data u16 words match exact stock values
        expected_og_u16 = (
            (0x0A02BB28D6, 3432),
            (0x0A02BB2902, 3432),
            (0x0A02BB292E, 3402),
            (0x0A02BB30DE, 3432),
            (0x0A02BB30E2, 14),
            (0x0A02BB30E6, 3402),
            (0x0A02BB3112, 10),
            (0x0A029844D6, 3432),
            (0x0A02984672, 3432),
            (0x0A029846C8, 2288),
        )
        for va, val in expected_og_u16:
            got = struct.unpack_from("<H", fw, _va_to_off(va))[0]
            self.assertEqual(got, val, f"og_sync .data mismatch at {va:#x}: got {got}, expected {val}")

        # 5. Verify FX 4K N-RAW .data mode dimensions (30p/25p/24p = 4032x2268)
        for i, fps in enumerate((30, 25, 24)):
            _pad, f, h, w = struct.unpack_from("<4H", fw, _va_to_off(0x0A02996190 + i * 8))
            self.assertEqual((f, h, w), (fps, 2268, 4032))

        # 6. Verify all 4 NCTG .data function pointer slots (width, height, proxy, crop)
        for ptr_va, stock_fn in (
            (0x0A02987CB0, 0x406DB514),
            (0x0A02987CF0, 0x406DB594),
            (0x0A02988070, 0x406DB9D4),
            (0x0A02988670, 0x406DC2AC),
        ):
            actual_fn = struct.unpack_from("<Q", fw, _va_to_off(ptr_va))[0]
            self.assertEqual(actual_fn, stock_fn, f"NCTG slot mismatch at {ptr_va:#x}")

    @unittest.skipUnless(STOCK_MAIN_BI.exists() and shutil.which("clang"), "stock EG and clang required")
    def test_aarch64_clang_compile_clean_and_pure_ro(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        feat = NrawOpengateFeature()
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([feat], target=Z52_C120_PROFILE),
                td_path / "z52_settings_gen.h",
            )
            generate_vft_fsfr_header(img, td_path / "z52_nraw_vft_fsfr_gen.h", fsfr_slot_base=292)
            generate_loader_slots_header(td_path / "z52_loader_slots_gen.h")
            tramps_c = generate_loader_tramps_source(td_path / "z52_loader_tramps_gen.c")
            hooks_c = td_path / "z52_hooks.c"
            records = generate_hooks_source(feat.hooks(), hooks_c)
            self.assertEqual(len(records), 56)

            assert_aarch64_pure_ro(
                self,
                [
                    NRAW_DIR / "nraw_opengate.c",
                    NRAW_DIR / "nraw_menu.c",
                    NRAW_DIR / "nraw_hooks.c",
                    ROOT / "runtime" / "core" / "z52_loader.c",
                    tramps_c,
                    hooks_c,
                ],
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "services",
                    ROOT / "runtime" / "drivers",
                    ROOT / "runtime" / "ui",
                    NRAW_DIR,
                    td_path,
                ],
                ram_slots={"nraw_opengate": (0x0A165F0E00, 32592)},
            )


if __name__ == "__main__":
    unittest.main()

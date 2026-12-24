"""Unit & AArch64 compile tests for Multi-Menu (Photo/Video/Custom/Setup), 8-slot VideoLogLutFeature, and SNOR Word 2."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import tools.z52_ctl as z52_ctl
from features import PRESETS, REGISTRY, resolve_features
from features.audio.shutter_sound.feature import ShutterSoundFeature
from features.display.false_color.feature import FalseColorFeature
from features.photo.photo_lut.feature import PhotoLutFeature
from features.video.log.feature import LogFeature
from features.video.log_lut.feature import (
    LOG_LUT_OPTIONS,
    LOG_LUT_SHORT_OPTIONS,
    VideoLogLutFeature,
)
from features.video.nraw_opengate.feature import NrawOpengateFeature
from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS
from z52patch.builder import PatchBuilder
from z52patch.image import Image, ROOT, va_to_offset
from tests.helpers import assert_aarch64_pure_ro
from z52patch.menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_MAX_OPTIONS,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_MAX,
    MENU_SLOT_SUB_OPT_BASE,
    MENU_TARGET_META,
    allocate_menu_items,
    generate_menu_tables_header,
)

STOCK_EG = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"


class TestMultiMenuAndLogLut(unittest.TestCase):
    @unittest.skipUnless(STOCK_EG.is_file(), "C1.20 MAIN missing")
    def test_panel_redraw_matches_stock_cursor_path(self) -> None:
        img = Image(STOCK_EG.read_bytes()[:-2])
        for site, name in (
            (0x403BBED4, "fw_menu_draw_list"), (0x403BBEF0, "fw_menu_present"),
            (0x403BB054, "fw_menu_highlight"), (0x403BB080, "fw_menu_highlight"),
            (0x403BB334, "fw_menu_layout_rows"), (0x403BB33C, "fw_menu_layout_view"),
            (0x403BB344, "fw_menu_scroll_cursor"), (0x403BB34C, "fw_menu_scrollbar"),
            (0x40C076D0, "fw_fs_open"), (0x40C076F8, "fw_fs_write"), (0x40C07704, "fw_fs_close"),
        ):
            instruction = int.from_bytes(img.read(site, 4), "little")
            self.assertEqual(instruction, 0x94000000 | (((FW_FUNCS[name] - site) >> 2) & 0x3FFFFFF))
        for site, name in ((0x403BBEC0, "fw_menu_list_predicate"), (0x403BBED8, "fw_menu_frame_predicate")):
            lo = int.from_bytes(img.read(site, 4), "little")
            hi = int.from_bytes(img.read(site + 4, 4), "little")
            self.assertEqual(((hi >> 5 & 0xFFFF) << 16) | (lo >> 5 & 0xFFFF), FW_FUNCS[name])

    def test_feature_short_options_fit_right_column(self) -> None:
        # Every custom item must define compact short_options (<= 6 half-width units) to prevent '>' overlap
        def _display_width(s: str) -> int:
            return sum(1 if ord(ch) < 0x80 else 2 for ch in s)

        for feat_cls in (PhotoLutFeature, LogFeature, NrawOpengateFeature, VideoLogLutFeature, FalseColorFeature, ShutterSoundFeature):
            for spec in feat_cls().menu_items():
                w = spec.widget
                sopts = getattr(w, "short_options", ())
                opts = getattr(w, "options", ())
                if not sopts:
                    continue
                if opts:
                    self.assertEqual(len(sopts), len(opts))
                for s in sopts:
                    self.assertLessEqual(len(s.en), 6, f"short_option EN {s.en!r} too long for {spec.id}")
                    self.assertLessEqual(_display_width(s.zh), 6, f"short_option ZH {s.zh!r} too wide for {spec.id}")

    def test_multi_menu_slot_and_id_allocation_non_overlapping(self) -> None:
        self.assertEqual(MENU_MAX_OPTIONS, 9)
        self.assertEqual(MENU_SLOT_SUB_OPT_BASE + MENU_MAX_OPTIONS, MENU_SLOT_ITEM_BASE)

        specs = [
            *PhotoLutFeature().menu_items(),
            *LogFeature().menu_items(),
            *VideoLogLutFeature().menu_items(),
            *FalseColorFeature().menu_items(),
            *ShutterSoundFeature().menu_items(),
        ]
        alloc = allocate_menu_items(specs)
        self.assertEqual(len(alloc), len(specs))

        used_slots: set[int] = set()
        used_item_ids: set[int] = set()
        for item in alloc:
            for slot in (item["label_slot"], item["value_slot"]):
                self.assertGreaterEqual(slot, MENU_SLOT_ITEM_BASE)
                self.assertLessEqual(slot, MENU_SLOT_MAX)
                self.assertNotIn(slot, used_slots)
                used_slots.add(slot)
            ids = [item["parent_item_id"]] + [
                item["opt_item_base"] + i for i in range(item["capacity"])
            ]
            for iid in ids:
                self.assertGreaterEqual(iid, MENU_ITEM_ID_BASE)
                self.assertNotIn(iid, used_item_ids)
                used_item_ids.add(iid)

    def test_multi_menu_codegen_and_aarch64_clang_compile(self) -> None:
        if not STOCK_EG.is_file():
            self.skipTest(f"Stock EG missing: {STOCK_EG}")
        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not found")

        img = Image(STOCK_EG.read_bytes()[:-2])
        specs = [
            *PhotoLutFeature().menu_items(),
            *LogFeature().menu_items(),
            *VideoLogLutFeature().menu_items(),
            *FalseColorFeature().menu_items(),
            *ShutterSoundFeature().menu_items(),
        ]

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([VideoLogLutFeature()], target=Z52_C120_PROFILE),
                td_path / "z52_settings_gen.h",
            )
            gen_h = td_path / "z52_menu_gen.h"
            alloc = generate_menu_tables_header(img, specs, gen_h)
            self.assertEqual(len(alloc), 9)
            hdr = gen_h.read_text(encoding="utf-8")
            self.assertIn("#define Z52_MENU_HAS_PHOTO           1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_VIDEO           1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_CUSTOM          0u", hdr)
            self.assertIn("#define Z52_MENU_HAS_CAM_SOUNDS      1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_SETUP           0u", hdr)
            self.assertIn(f"const uint32_t z52_menu_photo_rows[{FW_DATA.STOCK_PHOTO_COUNT + 3}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_rows[{FW_DATA.STOCK_VIDEO_COUNT + 4}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_cam_sounds_rows[{FW_DATA.STOCK_CAMERA_SOUNDS_COUNT + 2}][11]", hdr)

            # 17-option list and nested manager transitions
            self.assertIn("z52_log_lut_menu_open", hdr)
            self.assertIn("z52_log_lut_menu_option_label", hdr)
            self.assertIn("z52_log_lut_menu_short_label", hdr)
            self.assertIn(".capacity            = 17u,", hdr)
            self.assertIn("z52_menu_ev_nested[64]", hdr)
            self.assertIn("z52_menu_back_custom", hdr)

            assert_aarch64_pure_ro(
                self,
                [
                    ROOT / "runtime" / "ui" / "z52_menu_kit.c",
                    ROOT / "runtime" / "services" / "z52_lut_io.c",
                    LOG_LUT_DIR / "z52_log_lut.c",
                ],
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "services",
                    ROOT / "runtime" / "drivers",
                    ROOT / "runtime" / "ui",
                    ROOT / "runtime" / "codecs",
                    td_path,
                    LOG_LUT_DIR,
                ],
                ram_slots={"gate": (0x0A165F0100, 0x640), "log_lut": (0x0A165F0E00, 1024)},
            )

    def test_full_preset_dry_run_patches_all_three_menus(self) -> None:
        stock_pkg = ROOT / "local" / "origin_bin" / "Z5_2_0120.bin"
        if not stock_pkg.is_file():
            self.skipTest(f"Stock package missing: {stock_pkg}")

        feats = resolve_features(list(PRESETS["full"]))
        names = [f.name for f in feats]
        self.assertIn("log_lut", names)

        with tempfile.TemporaryDirectory() as td:
            pb = PatchBuilder()
            report = pb.build_features(feats, Path(td), "test_full_multi_menu", dry_run=True)
            self.assertIn("log_lut", report["ram_slots"])
            self.assertEqual(report["ram_slots"]["log_lut"]["size"], 1024)

            targets_present = {m["target"] for m in report["menu_items"]}
            self.assertEqual(targets_present, {"photo", "video", "camera_sounds"})

            edit_offsets = {e["offset"] for e in pb.img.edits}
            for target in ("photo", "video", "camera_sounds"):
                meta = MENU_TARGET_META[target]
                self.assertIn(va_to_offset(meta["rows_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["events_ptr_va"]), edit_offsets)
                if not meta.get("reuse_hidden_items"):
                    self.assertIn(va_to_offset(meta["count_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["entry_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["refresh_ptr_va"]), edit_offsets)
            # Active domain-isolated leaf sub-page entry handlers must be hooked
            for sub_va in (
                FW_DATA.SUB_PHOTO_ENTRY_PTR_VA,
                FW_DATA.SUB_ENTRY_PTR_VA,
                FW_DATA.SUB_SETUP_ENTRY_PTR_VA,
            ):
                self.assertIn(va_to_offset(sub_va), edit_offsets)
            # Native 0x113 (Frame size/frame rate) hooks must be installed (0x111 stays stock like z63patch)
            for nat_va in (
                FW_DATA.FSFR_ROWS_PTR_VA,
                FW_DATA.FSFR_EVENTS_PTR_VA,
                FW_DATA.FSFR_ENTRY_PTR_VA,
            ):
                self.assertIn(va_to_offset(nat_va), edit_offsets)
            self.assertNotIn(va_to_offset(FW_DATA.VFT_ROWS_PTR_VA), edit_offsets)
            # Top-level Setup menu (0x297) must remain 100% stock untouched!
            self.assertNotIn(va_to_offset(FW_DATA.SETUP_COUNT_VA), edit_offsets)

    def test_tick_order_and_dynamic_rec709_curves(self) -> None:
        """False Color must tick before Video Log LUT; Slot 1 Rec.709 must have 3 distinct curve tables."""
        import re
        from features import FEATURE_ORDER

        self.assertLess(
            FEATURE_ORDER.index("false_color"),
            FEATURE_ORDER.index("log_lut"),
            "false_color must run before log_lut in tick order to avoid 1-frame OSD race",
        )
        tables_dir = ROOT / "features" / "video" / "log_lut" / "tables"
        tbls = []
        for fname in ("slot1_rec709.h", "slot1_slog3_rec709.h", "slot1_log3g10_rec709.h"):
            txt = (tables_dir / fname).read_text(encoding="utf-8")
            nums = [int(x) for x in re.findall(r"\b\d+\b", txt.split("{", 1)[1].split("}", 1)[0])]
            self.assertEqual(len(nums), 14739, f"{fname} must be 14,739 bytes")
            # Neutral gray (Cb=128, Cr=128) at mid-luma must remain strictly neutral
            mid_idx = ((6 * 17 + 8) * 17 + 8) * 3
            self.assertEqual((nums[mid_idx + 1], nums[mid_idx + 2]), (128, 128), f"{fname} neutral chroma drift")
            tbls.append(bytes(nums))
        self.assertEqual(len(set(tbls)), 3, "N-Log / S-Log3 / Log3G10 Rec.709 tables must be distinct")


if __name__ == "__main__":
    unittest.main()

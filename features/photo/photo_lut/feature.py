"""16-slot in-camera .cube -> .ZPL 3D Photo LUT feature (pure 2A hardware MIPU).

- Photo LiveView: 0%-CPU EXPEED 7 hardware ISP MIPU_LV (M1 CMAT + RGB65 + 32-sector CPXS HSL)
  on LiveView-only call sites (0x40E5F724/74C/8E0/8FC).
- Still Capture: 0%-CPU EXPEED 7 hardware ISP MIPU Main (0x15100000, M1 CMAT + RGB65 + CPXS)
  on verified Still Frontend/Backend call sites (0x40E62114/22B4 & 0x40E7538C/5544),
  eliminating legacy v3 CPU NV16 JPEG tetrahedral baking while keeping RAW/NEF 100% stock.
"""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, LvPipeRequest, PngOverride, SettingSpec
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import AssetManagerWidget, ChoiceWidget, ListWidget, PageSpec, PanelRowSpec, PanelWidget, Text
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent


def _bl_site(target: TargetProfile, key: str) -> tuple[int, int]:
    entry = target.require_hook(key, feature="photo_lut")
    return int(entry[0]), int(entry[1])  # type: ignore[arg-type]


# Canonical default-target Picture Control Stage-0 & MIPU bindings (re-exported for tests)
_DEFAULT_TARGET = load_target()
PC_LV_STAGE0_CALL_VA, PC_LV_STAGE0_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "pc_lv_stage0")
PC_STILL_FE_STAGE0_CALL_VA, PC_STILL_STAGE0_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "pc_still_fe_stage0")
PC_STILL_BE_STAGE0_CALL_VA, _ = _bl_site(_DEFAULT_TARGET, "pc_still_be_stage0")

MIPU_LV_S1_SINGLE_CALL_VA, MIPU_LV_S1_SINGLE_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_lv_s1_single")
MIPU_LV_S1_DUAL_CALL_VA, MIPU_LV_S1_DUAL_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_lv_s1_dual")
MIPU_LV_S2_SINGLE_CALL_VA, MIPU_LV_S2_SINGLE_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_lv_s2_single")
MIPU_LV_S2_DUAL_CALL_VA, MIPU_LV_S2_DUAL_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_lv_s2_dual")

MIPU_STILL_FE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_still_fe_s1")
MIPU_STILL_FE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA = _bl_site(_DEFAULT_TARGET, "mipu_still_fe_s2")
MIPU_STILL_BE_S1_CALL_VA, _ = _bl_site(_DEFAULT_TARGET, "mipu_still_be_s1")
MIPU_STILL_BE_S2_CALL_VA, _ = _bl_site(_DEFAULT_TARGET, "mipu_still_be_s2")

PHOTO_LUT_MENU_ITEM_ID = 12184
PHOTO_LUT_TITLE_EN = "Photo LUT"
PHOTO_LUT_TITLE_ZH = "照片 LUT"
PHOTO_LUT_OPTIONS = ("OFF", *(f"S{i:02d}" for i in range(1, 17)))
PHOTO_LUT_SHORT_OPTIONS = ("OFF", *(f"S{i:02d}" for i in range(1, 17)))
PHOTO_LUT_MGR_OPTIONS = ("Import from SD", "Delete")
PHOTO_LUT_MGR_SHORTS = ("0/16",) * 2


class PhotoLutFeature(Feature):
    name = "photo_lut"
    domain = "photo"
    description = "16-slot customizable 3D Photo LUT (0%-CPU EXPEED 7 MIPU_LV/Still 2A + in-camera .cube OKLab import)"
    required_capabilities = ("png_service", "native_menu", "c120_isp_mipu")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_osd.c",
        ROOT / "runtime" / "services" / "z52_fs.c",
        ROOT / "runtime" / "services" / "z52_fs_replace.c",
        ROOT / "runtime" / "services" / "z52_crc32.c",
        ROOT / "runtime" / "services" / "z52_str.c",
        ROOT / "runtime" / "drivers" / "z52_isp_mipu.c",
        ROOT / "runtime" / "drivers" / "z52_isp_mipu_still.c",
        ROOT / "runtime" / "ui" / "z52_ui_kit.c",
        ROOT / "runtime" / "codecs" / "z52_cube_fit.c",
        ROOT / "runtime" / "codecs" / "z52_cube_fit_photo.c",
        FEAT_DIR / "photo_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_lut_tick"
    ram_bytes = 1024

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="photo_lut",
                title=Text("照片 LUT", "Photo LUT"),
                widget=ListWidget(
                    options=(
                        Text("关闭", "OFF"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(1, 17)),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(1, 17)),
                    ),
                    get_fn="z52_photo_lut_menu_get",
                    pick_fn="z52_photo_lut_select_slot",
                    on_open_fn="z52_photo_lut_menu_on_open",
                    get_option_label_fn="z52_photo_lut_menu_option_label",
                    get_short_label_fn="z52_photo_lut_menu_short_label",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
            PageSpec(
                id="photo_lut_strength",
                title=Text("LUT 强度", "LUT strength"),
                widget=PanelWidget(
                    rows=(
                        PanelRowSpec(
                            id="strength",
                            label=Text("强度", "Strength"),
                            values=(Text("25%", "25%"), Text("50%", "50%"), Text("75%", "75%"), Text("100%", "100%")),
                            get_fn="z52_photo_lut_strength_menu_get",
                            set_fn="z52_photo_lut_strength_menu_pick",
                            kind="stepper",
                        ),
                    ),
                    get_fn="z52_photo_lut_strength_menu_get",
                    short_options=(Text("25%", "25%"), Text("50%", "50%"), Text("75%", "75%"), Text("100%", "100%")),
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
            PageSpec(
                id="photo_lut_base",
                title=Text("底片色彩基线", "LUT base PC"),
                widget=ChoiceWidget(
                    options=(
                        Text("Neutral/自定义", "Neutral/.ZPC"),
                        Text("跟随机身PC", "Stock PC"),
                    ),
                    short_options=(
                        Text("中性", "Neut"),
                        Text("机身", "Stock"),
                    ),
                    get_fn="z52_photo_lut_base_menu_get",
                    pick_fn="z52_photo_lut_base_menu_pick",
                    setting_key="photo_lut.base_mode",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
            PageSpec(
                id="photo_lut_mgr",
                title=Text("导入照片 LUT", "Import Photo LUT"),
                widget=AssetManagerWidget(
                    desc_sym="z52_photo_lut_mgr_desc",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
        ]

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="isp_mipu_lv",
                access="hw_config",
                resource="mipu_lv_hw",
                shoot_modes=("photo",),
                priority=10,
                arbitration="single_writer",
                callback_fn="z52_isp_mipu_lv_s1_before",
                purpose="Photo LiveView 0%-CPU hardware MIPU_LV 2A grading",
            ),
        )

    def png_overrides(self) -> tuple[PngOverride, ...]:
        return (PngOverride(icon_group="picture_control", select_fn="z52_photo_lut_select_png"),)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0501,
                key="photo_lut.slot",
                c_name="photo_lut_slot",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=16,
            ),
            SettingSpec(
                key_id=0x0502,
                key="photo_lut.strength",
                c_name="photo_lut_strength",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x0503,
                key="photo_lut.base_mode",
                c_name="photo_lut_base_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=1,
            ),
        )

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        pairs = (
            # Stage-0 native Picture Control recipe injection (LV & Still FE/BE, before Stage-0.5 / S1 / S2)
            ("pc_lv_stage0", "z52_isp_pc_lv_stage0_before", "LV Picture Control Stage-0 native recipe swap-in",
             "z52_isp_pc_lv_stage0_after", "LV Picture Control Stage-0 native recipe restore"),
            ("pc_still_fe_stage0", "z52_isp_pc_still_stage0_before", "Still FE Picture Control Stage-0 native recipe swap-in",
             "z52_isp_pc_still_stage0_after", "Still FE Picture Control Stage-0 native recipe restore"),
            ("pc_still_be_stage0", "z52_isp_pc_still_stage0_before", "Still BE Picture Control Stage-0 native recipe swap-in",
             "z52_isp_pc_still_stage0_after", "Still BE Picture Control Stage-0 native recipe restore"),
            # Path A: 0%-CPU EXPEED 7 ISP MIPU_LV LiveView-only hooks (4 sites x before/after)
            ("mipu_lv_s1_single", "z52_isp_mipu_s1_single_before", "MIPU_LV Stage-1 single-pipe capture output ptr",
             "z52_isp_mipu_s1_single_after", "MIPU_LV Stage-1 single-pipe M1 CMAT grade"),
            ("mipu_lv_s1_dual", "z52_isp_mipu_s1_dual_before", "MIPU_LV Stage-1 dual-pipe capture output ptrs",
             "z52_isp_mipu_s1_dual_after", "MIPU_LV Stage-1 dual-pipe M1 CMAT grade"),
            ("mipu_lv_s2_single", "z52_isp_mipu_s2_single_before", "MIPU_LV Stage-2 single-pipe capture output ptr",
             "z52_isp_mipu_s2_single_after", "MIPU_LV Stage-2 single-pipe RGB65+CPXS grade"),
            ("mipu_lv_s2_dual", "z52_isp_mipu_s2_dual_before", "MIPU_LV Stage-2 dual-pipe capture output ptrs",
             "z52_isp_mipu_s2_dual_after", "MIPU_LV Stage-2 dual-pipe RGB65+CPXS grade"),
            # Path B: 0%-CPU EXPEED 7 ISP MIPU Main Still Capture 2A hooks (4 sites x before/after)
            ("mipu_still_fe_s1", "z52_isp_mipu_still_fe_s1_before", "MIPU Still FE Stage-1 capture output ptr",
             "z52_isp_mipu_still_fe_s1_after", "MIPU Still FE Stage-1 M1 CMAT grade"),
            ("mipu_still_fe_s2", "z52_isp_mipu_still_fe_s2_before", "MIPU Still FE Stage-2 capture output ptr",
             "z52_isp_mipu_still_fe_s2_after", "MIPU Still FE Stage-2 RGB65+CPXS grade"),
            ("mipu_still_be_s1", "z52_isp_mipu_still_be_s1_before", "MIPU Still BE Stage-1 capture output ptr",
             "z52_isp_mipu_still_be_s1_after", "MIPU Still BE Stage-1 M1 CMAT grade"),
            ("mipu_still_be_s2", "z52_isp_mipu_still_be_s2_before", "MIPU Still BE Stage-2 capture output ptr & R",
             "z52_isp_mipu_still_be_s2_after", "MIPU Still BE Stage-2 RGB65+CPXS grade (HEIF-safe)"),
        )
        specs: list[HookSpec] = []
        for key, before_fn, before_purpose, after_fn, after_purpose in pairs:
            specs.append(t.make_hook(key, before_fn, stage="before", priority=50, purpose=before_purpose, feature=self.name))
            specs.append(t.make_hook(key, after_fn, stage="after", priority=50, purpose=after_purpose, feature=self.name))
        return specs

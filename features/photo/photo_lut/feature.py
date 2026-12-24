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
from z52patch.menu_gen import AssetManagerWidget, ListWidget, PageSpec, PanelRowSpec, PanelWidget, Text
from z52patch.target import Z52_C120_PROFILE, TargetProfile

FEAT_DIR = Path(__file__).resolve().parent


def _bl_site(target: TargetProfile, key: str) -> tuple[int, int]:
    entry = target.require_hook(key, feature="photo_lut")
    return int(entry[0]), int(entry[1])  # type: ignore[arg-type]


# Canonical Z5 II C1.20 Picture Control Stage-0 & MIPU bindings (sourced strictly from TargetProfile, zero bare fallbacks)
PC_LV_STAGE0_CALL_VA, PC_LV_STAGE0_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "pc_lv_stage0")
PC_STILL_FE_STAGE0_CALL_VA, PC_STILL_STAGE0_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "pc_still_fe_stage0")
PC_STILL_BE_STAGE0_CALL_VA, _ = _bl_site(Z52_C120_PROFILE, "pc_still_be_stage0")

MIPU_LV_S1_SINGLE_CALL_VA, MIPU_LV_S1_SINGLE_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_lv_s1_single")
MIPU_LV_S1_DUAL_CALL_VA, MIPU_LV_S1_DUAL_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_lv_s1_dual")
MIPU_LV_S2_SINGLE_CALL_VA, MIPU_LV_S2_SINGLE_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_lv_s2_single")
MIPU_LV_S2_DUAL_CALL_VA, MIPU_LV_S2_DUAL_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_lv_s2_dual")

MIPU_STILL_FE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_still_fe_s1")
MIPU_STILL_FE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA = _bl_site(Z52_C120_PROFILE, "mipu_still_fe_s2")
MIPU_STILL_BE_S1_CALL_VA, _ = _bl_site(Z52_C120_PROFILE, "mipu_still_be_s1")
MIPU_STILL_BE_S2_CALL_VA, _ = _bl_site(Z52_C120_PROFILE, "mipu_still_be_s2")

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
        ROOT / "runtime" / "services" / "z52_lut_io.c",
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
        )

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or Z52_C120_PROFILE
        pc_lv_va, pc_lv_fn = _bl_site(t, "pc_lv_stage0")
        pc_fe_va, pc_fe_fn = _bl_site(t, "pc_still_fe_stage0")
        pc_be_va, pc_be_fn = _bl_site(t, "pc_still_be_stage0")
        lv_s1_s_va, lv_s1_s_fn = _bl_site(t, "mipu_lv_s1_single")
        lv_s1_d_va, lv_s1_d_fn = _bl_site(t, "mipu_lv_s1_dual")
        lv_s2_s_va, lv_s2_s_fn = _bl_site(t, "mipu_lv_s2_single")
        lv_s2_d_va, lv_s2_d_fn = _bl_site(t, "mipu_lv_s2_dual")
        st_fe_s1_va, st_fe_s1_fn = _bl_site(t, "mipu_still_fe_s1")
        st_fe_s2_va, st_fe_s2_fn = _bl_site(t, "mipu_still_fe_s2")
        st_be_s1_va, st_be_s1_fn = _bl_site(t, "mipu_still_be_s1")
        st_be_s2_va, st_be_s2_fn = _bl_site(t, "mipu_still_be_s2")
        return [
            # Stage-0 native Picture Control recipe injection (LV & Still FE/BE, before Stage-0.5 / S1 / S2)
            HookSpec(
                target_va=pc_lv_va,
                orig_callee=pc_lv_fn,
                fn="z52_isp_pc_lv_stage0_before",
                stage="before",
                priority=50,
                purpose="LV Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=pc_lv_va,
                orig_callee=pc_lv_fn,
                fn="z52_isp_pc_lv_stage0_after",
                stage="after",
                priority=50,
                purpose="LV Picture Control Stage-0 native recipe restore",
            ),
            HookSpec(
                target_va=pc_fe_va,
                orig_callee=pc_fe_fn,
                fn="z52_isp_pc_still_stage0_before",
                stage="before",
                priority=50,
                purpose="Still FE Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=pc_fe_va,
                orig_callee=pc_fe_fn,
                fn="z52_isp_pc_still_stage0_after",
                stage="after",
                priority=50,
                purpose="Still FE Picture Control Stage-0 native recipe restore",
            ),
            HookSpec(
                target_va=pc_be_va,
                orig_callee=pc_be_fn,
                fn="z52_isp_pc_still_stage0_before",
                stage="before",
                priority=50,
                purpose="Still BE Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=pc_be_va,
                orig_callee=pc_be_fn,
                fn="z52_isp_pc_still_stage0_after",
                stage="after",
                priority=50,
                purpose="Still BE Picture Control Stage-0 native recipe restore",
            ),
            # Path A: 0%-CPU EXPEED 7 ISP MIPU_LV LiveView-only hooks (4 sites x before/after)
            HookSpec(
                target_va=lv_s1_s_va,
                orig_callee=lv_s1_s_fn,
                fn="z52_isp_mipu_s1_single_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-1 single-pipe capture output ptr",
            ),
            HookSpec(
                target_va=lv_s1_s_va,
                orig_callee=lv_s1_s_fn,
                fn="z52_isp_mipu_s1_single_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-1 single-pipe M1 CMAT grade",
            ),
            HookSpec(
                target_va=lv_s1_d_va,
                orig_callee=lv_s1_d_fn,
                fn="z52_isp_mipu_s1_dual_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-1 dual-pipe capture output ptrs",
            ),
            HookSpec(
                target_va=lv_s1_d_va,
                orig_callee=lv_s1_d_fn,
                fn="z52_isp_mipu_s1_dual_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-1 dual-pipe M1 CMAT grade",
            ),
            HookSpec(
                target_va=lv_s2_s_va,
                orig_callee=lv_s2_s_fn,
                fn="z52_isp_mipu_s2_single_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-2 single-pipe capture output ptr",
            ),
            HookSpec(
                target_va=lv_s2_s_va,
                orig_callee=lv_s2_s_fn,
                fn="z52_isp_mipu_s2_single_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-2 single-pipe RGB65+CPXS grade",
            ),
            HookSpec(
                target_va=lv_s2_d_va,
                orig_callee=lv_s2_d_fn,
                fn="z52_isp_mipu_s2_dual_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-2 dual-pipe capture output ptrs",
            ),
            HookSpec(
                target_va=lv_s2_d_va,
                orig_callee=lv_s2_d_fn,
                fn="z52_isp_mipu_s2_dual_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-2 dual-pipe RGB65+CPXS grade",
            ),
            # Path B: 0%-CPU EXPEED 7 ISP MIPU Main Still Capture 2A hooks (4 sites x before/after)
            HookSpec(
                target_va=st_fe_s1_va,
                orig_callee=st_fe_s1_fn,
                fn="z52_isp_mipu_still_fe_s1_before",
                stage="before",
                priority=50,
                purpose="MIPU Still FE Stage-1 capture output ptr",
            ),
            HookSpec(
                target_va=st_fe_s1_va,
                orig_callee=st_fe_s1_fn,
                fn="z52_isp_mipu_still_fe_s1_after",
                stage="after",
                priority=50,
                purpose="MIPU Still FE Stage-1 M1 CMAT grade",
            ),
            HookSpec(
                target_va=st_fe_s2_va,
                orig_callee=st_fe_s2_fn,
                fn="z52_isp_mipu_still_fe_s2_before",
                stage="before",
                priority=50,
                purpose="MIPU Still FE Stage-2 capture output ptr",
            ),
            HookSpec(
                target_va=st_fe_s2_va,
                orig_callee=st_fe_s2_fn,
                fn="z52_isp_mipu_still_fe_s2_after",
                stage="after",
                priority=50,
                purpose="MIPU Still FE Stage-2 RGB65+CPXS grade",
            ),
            HookSpec(
                target_va=st_be_s1_va,
                orig_callee=st_be_s1_fn,
                fn="z52_isp_mipu_still_be_s1_before",
                stage="before",
                priority=50,
                purpose="MIPU Still BE Stage-1 capture output ptr",
            ),
            HookSpec(
                target_va=st_be_s1_va,
                orig_callee=st_be_s1_fn,
                fn="z52_isp_mipu_still_be_s1_after",
                stage="after",
                priority=50,
                purpose="MIPU Still BE Stage-1 M1 CMAT grade",
            ),
            HookSpec(
                target_va=st_be_s2_va,
                orig_callee=st_be_s2_fn,
                fn="z52_isp_mipu_still_be_s2_before",
                stage="before",
                priority=50,
                purpose="MIPU Still BE Stage-2 capture output ptr & R",
            ),
            HookSpec(
                target_va=st_be_s2_va,
                orig_callee=st_be_s2_fn,
                fn="z52_isp_mipu_still_be_s2_after",
                stage="after",
                priority=50,
                purpose="MIPU Still BE Stage-2 RGB65+CPXS grade (HEIF-safe)",
            ),
        ]

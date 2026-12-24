"""ZR-Style 8-Slot Customizable Video Log Monitor LUT feature (monitoring-only LiveView OSD)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, HookSpec, LvPipeRequest, PngOverride, SettingSpec
from z52patch.image import ROOT
from z52patch.menu_gen import AssetManagerWidget, ListWidget, PageSpec, Text
from z52patch.target import Z52_C120_PROFILE, TargetProfile

FEAT_DIR = Path(__file__).resolve().parent

LOG_LUT_TITLE_EN = "Video Log LUT"
LOG_LUT_OPTIONS = ("OFF", "01: Rec.709", *(f"S{i:02d}" for i in range(2, 17)))
LOG_LUT_SHORT_OPTIONS = ("OFF", "709", *(f"S{i:02d}" for i in range(2, 17)))
LOG_LUT_MGR_OPTIONS = ("Import from SD", "Delete")
LOG_LUT_MGR_SHORTS = ("0/15",) * 2


class VideoLogLutFeature(Feature):
    name = "log_lut"
    domain = "video"
    description = (
        "16-Slot Customizable Video Log Monitor LUT (0%-CPU EXPEED 7 Hardware DISP "
        "View Assist: Slot 1 exact stock/Multi-Log Rec.709 + Slots 2..16 in-camera .cube "
        "OKLab-fitted .ZVL library with SNOR Word 4 persistence)"
    )
    required_capabilities = ("png_service", "native_menu", "c120_disp_va", "c120_lv_pipe")
    requires = ("gate", "log")
    c_sources = (
        ROOT / "runtime" / "services" / "z52_fs.c",
        ROOT / "runtime" / "services" / "z52_fs_replace.c",
        ROOT / "runtime" / "services" / "z52_lut_io.c",
        ROOT / "runtime" / "services" / "z52_str.c",
        ROOT / "runtime" / "drivers" / "z52_osd.c",
        ROOT / "runtime" / "drivers" / "z52_disp_va.c",
        ROOT / "runtime" / "ui" / "z52_ui_kit.c",
        ROOT / "runtime" / "codecs" / "z52_cube_fit.c",
        ROOT / "runtime" / "codecs" / "z52_cube_fit_video.c",
        FEAT_DIR / "z52_log_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_log_lut_tick"
    ram_bytes = 1024

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="log_lut",
                title=Text("视频 Log LUT", "Video Log LUT"),
                widget=ListWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("01: Rec.709", "01: Rec.709"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(2, 17)),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("709", "709"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(2, 17)),
                    ),
                    get_fn="z52_log_lut_menu_get",
                    pick_fn="z52_log_lut_menu_pick",
                    on_open_fn="z52_log_lut_menu_open",
                    get_option_label_fn="z52_log_lut_menu_option_label",
                    get_short_label_fn="z52_log_lut_menu_short_label",
                ),
                after_stock_row=7,
                category="video",
                target="video",
            ),
            PageSpec(
                id="log_lut_mgr",
                title=Text("导入视频 LUT", "Import Video LUT"),
                widget=AssetManagerWidget(
                    desc_sym="z52_log_lut_mgr_desc",
                ),
                after_stock_row=7,
                category="video",
                target="video",
            ),
        ]

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="pre_display_pixel",
                access="read_write",
                resource="lv_yuv_buf",
                shoot_modes=("video",),
                priority=20,
                arbitration="exclusive_priority",
                callback_fn="z52_lv_pipe_task_submit_before",
                purpose="Video 17^3 3D LUT monitoring (yields to False Color)",
            ),
            LvPipeRequest(
                stage="disp_va",
                access="hw_config",
                resource="disp_va_m1",
                shoot_modes=("video",),
                priority=10,
                arbitration="exclusive_priority",
                callback_fn="z52_log_lut_tick",
                purpose="DISP View Assist Mode-1 override (Rec.709 / passthrough; overrides log baseline)",
            ),
            LvPipeRequest(
                stage="disp_va",
                access="hw_config",
                resource="disp_va_m0",
                shoot_modes=("video",),
                priority=10,
                arbitration="single_writer",
                callback_fn="z52_log_lut_tick",
                purpose="DISP View Assist Mode-0 force-preview mirror from Mode-1 baseline",
            ),
        )

    def png_overrides(self) -> tuple[PngOverride, ...]:
        return (PngOverride(icon_group="assist", select_fn="z52_log_lut_select_png"),)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0301,
                key="log_lut.slot",
                c_name="log_lut_slot",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=16,
            ),
        )

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or Z52_C120_PROFILE
        specs: list[HookSpec] = []
        for idx in range(6):
            entry = t.require_hook(f"hud_assist_vis_set_{idx}", feature=self.name)
            site, callee = int(entry[0]), int(entry[1])  # type: ignore[arg-type]
            specs.append(HookSpec(site, callee, "z52_log_lut_assist_vis_set_before", stage="before", priority=10))
        c_entry = t.require_hook("hud_assist_slot45_commit_0", feature=self.name)
        site, callee = int(c_entry[0]), int(c_entry[1])  # type: ignore[arg-type]
        specs.append(HookSpec(site, callee, "z52_log_lut_slot45_commit_before", stage="before", priority=10))
        return specs

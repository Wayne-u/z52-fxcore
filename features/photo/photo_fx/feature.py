"""Single-shot White/Black Mist soft focus & Film Grain feature (JPEG pre-encode).

Reuses the existing canonical Loader v3 JPEG pre-encode slots 0 & 1
(0x40C9C89C / 0x40C9C8E4 -> fw_jpeg_kick) with ZERO Loader changes.
Auto-bypasses HSFC+ C15/C30 bursts for JPEG and LiveView preview/badge so
continuous pre-capture keeps full speed; preview resumes after switching back.
"""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, LvPipeRequest, SettingSpec
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import PageSpec, PanelRowSpec, PanelWidget, Text
from z52patch.target import Z52_C120_PROFILE, TargetProfile

FEAT_DIR = Path(__file__).resolve().parent

MIST_TITLE = Text("柔光滤镜", "Mist filter")
MIST_PANEL_ROWS = (
    PanelRowSpec(
        id="type",
        label=Text("类型", "Type"),
        values=(Text("关", "OFF"), Text("白柔", "White"), Text("黑柔", "Black")),
        get_fn="z52_photo_fx_mist_type_get",
        set_fn="z52_photo_fx_mist_type_set",
        kind="radio",
    ),
    PanelRowSpec(
        id="strength",
        label=Text("强度", "Strength"),
        values=(Text("1/4", "1/4"), Text("1/2", "1/2"), Text("1", "1")),
        get_fn="z52_photo_fx_mist_str_get",
        set_fn="z52_photo_fx_mist_str_set",
        kind="stepper",
        is_disabled_fn="z52_photo_fx_mist_is_off",
    ),
)

GRAIN_TITLE = Text("质感噪点", "Film grain")
GRAIN_PANEL_ROWS = (
    PanelRowSpec(
        id="style",
        label=Text("风格", "Style"),
        values=(Text("关", "OFF"), Text("FUJI400", "Fuji400"), Text("HP5", "HP5")),
        get_fn="z52_photo_fx_grain_style_get",
        set_fn="z52_photo_fx_grain_style_set",
        kind="radio",
    ),
    PanelRowSpec(
        id="strength",
        label=Text("强度", "Strength"),
        values=(Text("弱", "Low"), Text("中", "Med"), Text("强", "High")),
        get_fn="z52_photo_fx_grain_str_get",
        set_fn="z52_photo_fx_grain_str_set",
        kind="stepper",
        is_disabled_fn="z52_photo_fx_grain_is_off",
    ),
)


class PhotoFxFeature(Feature):
    name = "photo_fx"
    domain = "photo"
    description = "White/Black Mist & Fuji 400 / HP5 Film Grain (JPEG pre-encode + LiveView preview)"
    required_capabilities = ("native_menu", "c120_photo_fx_jpeg", "c120_lv_pipe")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_osd.c",
        FEAT_DIR / "photo_fx.c",
        FEAT_DIR / "photo_fx_kernel.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_fx_tick"
    ram_bytes = 192

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="pre_display_pixel",
                access="read_write",
                resource="lv_y_buf",
                shoot_modes=("photo",),
                priority=10,
                arbitration="single_writer",
                callback_fn="z52_photo_fx_lv_submit_before",
                purpose="Photo LiveView Y-plane Mist & Film Grain preview (HSFC+ C15/C30 bypassed)",
            ),
        )

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0601,
                key="photo_fx.mist",
                c_name="photo_fx_mist",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=6,
            ),
            SettingSpec(
                key_id=0x0602,
                key="photo_fx.grain",
                c_name="photo_fx_grain",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=6,
            ),
        )

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="photo_fx_mist",
                title=MIST_TITLE,
                widget=PanelWidget(
                    rows=MIST_PANEL_ROWS,
                    get_fn="z52_photo_fx_mist_menu_get",
                    get_short_label_fn="z52_photo_fx_mist_panel_short_label",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
            PageSpec(
                id="photo_fx_grain",
                title=GRAIN_TITLE,
                widget=PanelWidget(
                    rows=GRAIN_PANEL_ROWS,
                    get_fn="z52_photo_fx_grain_menu_get",
                    get_short_label_fn="z52_photo_fx_grain_panel_short_label",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or Z52_C120_PROFILE
        jk0 = t.require_hook("jpeg_kick_0", feature=self.name)
        jk1 = t.require_hook("jpeg_kick_1", feature=self.name)
        lv_task = t.require_hook("lv_disp_task_submit", feature=self.name)
        lv_disp = t.require_hook("lv_disp_submit", feature=self.name)
        return [
            HookSpec(
                target_va=int(jk0[0]),  # type: ignore[arg-type]
                orig_callee=int(jk0[1]),  # type: ignore[arg-type]
                fn="z52_photo_fx_pre_jpeg",
                stage="before",
                priority=10,
                purpose="Photo FX Mist/Grain JPEG engine 0 pre-encode",
            ),
            HookSpec(
                target_va=int(jk1[0]),  # type: ignore[arg-type]
                orig_callee=int(jk1[1]),  # type: ignore[arg-type]
                fn="z52_photo_fx_pre_jpeg",
                stage="before",
                priority=10,
                purpose="Photo FX Mist/Grain JPEG engine 1 pre-encode",
            ),
            HookSpec(
                target_va=int(lv_task[0]),  # type: ignore[arg-type]
                orig_callee=int(lv_task[1]),  # type: ignore[arg-type]
                fn="z52_photo_fx_lv_submit_before",
                stage="before",
                priority=60,
                kind=str(lv_task[2]),
                purpose="Mist/Grain LiveView Y-plane real-time preview (Slot 53)",
            ),
            HookSpec(
                target_va=int(lv_disp[0]),  # type: ignore[arg-type]
                orig_callee=int(lv_disp[1]),  # type: ignore[arg-type]
                fn="z52_photo_fx_lv_disp_before",
                stage="before",
                priority=60,
                kind="bl",
                purpose="Mist/Grain LiveView Y-plane fallback preview (Slot 17)",
            ),
            HookSpec(
                target_va=int(lv_disp[0]),  # type: ignore[arg-type]
                orig_callee=int(lv_disp[1]),  # type: ignore[arg-type]
                fn="z52_photo_fx_lv_disp_after",
                stage="after",
                priority=60,
                kind="bl",
                purpose="Release display descriptor after synchronous submit",
            ),
        ]

"""LiveView Zebra Stripes & Luma Histogram overlay feature (Photo + Video, read-only Y tap)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import ChoiceWidget, Feature, LvPipeRequest, PageSpec, SettingSpec, Text
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent


class LvScopesFeature(Feature):
    name = "lv_scopes"
    domain = "display"
    description = "LiveView read-only Luma Histogram & Zebra stripes overlay (70%/95%/100% IRE)"
    required_capabilities = ("native_menu", "c120_lv_pipe")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_osd.c",
        FEAT_DIR / "lv_scopes.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_lv_scopes_tick"
    ram_bytes = 512  # z52_lv_scopes_state_t (<= 512 B, placed in ram.patch_ext when ram.ext is full)
    ram_align = 64

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="read_only_analysis",
                access="read_only",
                resource="lv_y_buf",
                shoot_modes=("photo", "video"),
                priority=80,
                arbitration="read_only",
                callback_fn="z52_lv_scopes_lv_submit_before",
                purpose="Read-only LiveView Y-plane sampling for luma histogram & zebra stripes",
            ),
        )

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0901,
                key="lv_scopes.zebra",
                c_name="lv_scopes_zebra",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x0902,
                key="lv_scopes.hist",
                c_name="lv_scopes_hist",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=1,
            ),
        )

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="lv_scopes_zebra",
                title=Text("斑马纹", "Zebra stripes"),
                widget=ChoiceWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("70% IRE", "70% IRE"),
                        Text("95% IRE", "95% IRE"),
                        Text("100% IRE", "100% IRE"),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("70%", "70%"),
                        Text("95%", "95%"),
                        Text("100%", "100%"),
                    ),
                    get_fn="z52_lv_scopes_zebra_menu_get",
                    pick_fn="z52_lv_scopes_zebra_menu_pick",
                    setting_key="lv_scopes.zebra",
                ),
                after_stock_row=9,
                category="display",
                target="video",
            ),
            PageSpec(
                id="lv_scopes_hist",
                title=Text("直方图", "Histogram"),
                widget=ChoiceWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("开启", "ON"),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("开", "ON"),
                    ),
                    get_fn="z52_lv_scopes_hist_menu_get",
                    pick_fn="z52_lv_scopes_hist_menu_pick",
                    setting_key="lv_scopes.hist",
                ),
                after_stock_row=9,
                category="display",
                target="video",
            ),
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        return [
            t.make_hook(
                "lv_disp_task_submit",
                "z52_lv_scopes_lv_submit_before",
                stage="before",
                priority=80,
                purpose="Read-only Y-plane sampler for LiveView histogram and zebra stripes",
                feature=self.name,
            ),
        ]

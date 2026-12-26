"""LiveView False Color (伪色监看) exposure monitor feature for Nikon Z5 II C1.20."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import ChoiceWidget, Feature, LvPipeRequest, PageSpec, SettingSpec, Text

FEAT_DIR = Path(__file__).resolve().parent


class FalseColorFeature(Feature):
    name = "false_color"
    domain = "display"
    description = "LiveView False Color exposure monitor (ARRI IRE / SmallHD IRE)"
    required_capabilities = ("native_menu", "c120_lv_pipe")
    requires = ("gate",)
    c_sources = (FEAT_DIR / "false_color.c",)
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_false_color_tick"
    ram_bytes = 64  # z52_false_color_state_t (64 B, checked by _Static_assert)

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="pre_display_pixel",
                access="read_write",
                resource="lv_yuv_buf",
                shoot_modes=("photo", "video"),
                priority=10,
                arbitration="exclusive_priority",
                callback_fn="z52_lv_pipe_task_submit_before",
                purpose="LiveView False Color (Photo+Video; highest priority over Photo FX & Video 3D LUT)",
            ),
        )

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0101,
                key="false_color.mode",
                c_name="false_color_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=2,
            ),
            SettingSpec(
                key_id=0x0102,
                key="false_color.photo_en",
                c_name="false_color_photo_en",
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
                id="false_color",
                title=Text("曝光色彩", "False color"),
                widget=ChoiceWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("ARRI IRE", "ARRI IRE"),
                        Text("SmallHD IRE", "SmallHD IRE"),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("ARRI", "ARRI"),
                        Text("SmHD", "SmHD"),
                    ),
                    get_fn="z52_false_color_menu_get",
                    pick_fn="z52_false_color_menu_pick",
                    setting_key="false_color.mode",
                ),
                after_stock_row=9,
                category="display",
                target="video",
            ),
            PageSpec(
                id="false_color_photo",
                title=Text("照片伪色", "Photo false color"),
                widget=ChoiceWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("开启", "ON"),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("开", "ON"),
                    ),
                    get_fn="z52_false_color_photo_menu_get",
                    pick_fn="z52_false_color_photo_menu_pick",
                    setting_key="false_color.photo_en",
                ),
                after_stock_row=16,
                category="display",
                target="photo",
            ),
        ]

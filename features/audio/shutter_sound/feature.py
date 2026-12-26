"""Custom Shutter Sound (自定义快门音) feature for Nikon Z5 II (C1.20)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, SettingSpec
from z52patch.image import ROOT
from z52patch.menu_gen import AssetManagerWidget, ChoiceWidget, ListWidget, PageSpec, Text

FEAT_DIR = Path(__file__).resolve().parent


class ShutterSoundFeature(Feature):
    name = "shutter_sound"
    domain = "audio"
    description = "16-slot custom shutter sound (3 built-in presets + 13 SD WAV import/delete slots)"
    required_capabilities = ("native_menu", "c120_shutter_pcm")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "services" / "z52_fs.c",
        ROOT / "runtime" / "services" / "z52_fs_replace.c",
        ROOT / "runtime" / "services" / "z52_crc32.c",
        ROOT / "runtime" / "services" / "z52_str.c",
        ROOT / "runtime" / "ui" / "z52_ui_kit.c",
        ROOT / "runtime" / "codecs" / "z52_wav_io.c",
        FEAT_DIR / "shutter_sound.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_shutter_sound_tick"
    ram_bytes = 98304  # z52_shutter_sound_ram_t (96 KiB: up to 500 ms PCM + 13-slot WAV metadata)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0401,
                key="shutter_sound.mode",
                c_name="shutter_sound_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=16,
                snor_bias=1,
            ),
            SettingSpec(
                key_id=0x0402,
                key="shutter_sound.volume",
                c_name="shutter_sound_volume",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=5,
            ),
        )

    # Menu metadata constants (item ID 12183, English & Chinese labels)
    MENU_ITEM_ID = 12183
    MENU_LABEL_EN = "Shutter sound"
    MENU_LABEL_ZH = "自定义快门音"
    MENU_OPTIONS = ("OFF", "Leica M", "Mech DSLR", "Film Click", *(f"S{i:02d}" for i in range(4, 17)))
    MENU_SHORT_OPTIONS = ("OFF", "Leica", "DSLR", "Film", *(f"S{i:02d}" for i in range(4, 17)))
    MGR_OPTIONS = ("Import from SD", "Delete")
    MGR_SHORT_OPTIONS = ("0/13",) * 2

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="shutter_sound",
                title=Text("自定义快门音", "Shutter sound"),
                widget=ListWidget(
                    options=(
                        Text("关闭", "OFF"),
                        Text("Leica M", "Leica M"),
                        Text("机械单反", "Mech DSLR"),
                        Text("Film Click", "Film Click"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(4, 17)),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("Leica", "Leica"),
                        Text("单反", "DSLR"),
                        Text("Film", "Film"),
                        *(Text(f"S{i:02d}", f"S{i:02d}") for i in range(4, 17)),
                    ),
                    get_fn="z52_shutter_sound_menu_get",
                    pick_fn="z52_shutter_sound_menu_pick",
                    on_open_fn="z52_shutter_sound_menu_open",
                    get_option_label_fn="z52_shutter_sound_menu_option_label",
                    get_short_label_fn="z52_shutter_sound_menu_short_label",
                ),
                after_stock_row=2,
                category="audio",
                target="camera_sounds",
            ),
            PageSpec(
                id="shutter_sound_vol",
                title=Text("快门音量", "Shutter volume"),
                widget=ChoiceWidget(
                    options=(
                        Text("1", "1"),
                        Text("2", "2"),
                        Text("3", "3"),
                        Text("4", "4"),
                        Text("5", "5"),
                    ),
                    short_options=(
                        Text("1", "1"),
                        Text("2", "2"),
                        Text("3", "3"),
                        Text("4", "4"),
                        Text("5", "5"),
                    ),
                    get_fn="z52_shutter_vol_menu_get",
                    pick_fn="z52_shutter_vol_menu_pick",
                    setting_key="shutter_sound.volume",
                ),
                after_stock_row=2,
                category="audio",
                target="camera_sounds",
            ),
            PageSpec(
                id="shutter_sound_mgr",
                title=Text("导入快门音", "Import shutter WAV"),
                widget=AssetManagerWidget(
                    desc_sym="z52_shutter_mgr_desc",
                ),
                after_stock_row=2,
                category="audio",
                target="camera_sounds",
            ),
        ]

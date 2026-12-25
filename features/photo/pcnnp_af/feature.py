"""PCNNP AI Subject Detection AF optimization & SD-card PCNNP v2.01 model loader."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import ChoiceWidget, Feature, PageSpec, SettingSpec, Text
from z52patch.hooks import HookSpec
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent


class PcnnpAfFeature(Feature):
    name = "pcnnp_af"
    domain = "photo"
    description = "CEVA-XM6 AI subject-detection threshold tuning & SD PCNNP v2.01 model hot-swap (--profile debug)"
    debug_only = True
    supported_targets = ("z52_c120",)
    required_capabilities = ("native_menu", "c120_pcnnp_af", "snor_settings")
    requires = ("gate",)
    c_sources = (FEAT_DIR / "pcnnp_af.c",)
    include_dirs = (FEAT_DIR,)
    init_fn = "z52_pcnnp_init"
    tick_fn = "z52_pcnnp_tick"
    ram_bytes = 512  # z52_pcnnp_af_state_t (checked by _Static_assert)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0A01,
                key="pcnnp_af.mode",
                c_name="pcnnp_af_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
        )

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="pcnnp_af",
                title=Text("AI 识别增强 (PCNNP)", "AI Subject AF (PCNNP)"),
                widget=ChoiceWidget(
                    options=(
                        Text("标准默认", "Stock"),
                        Text("高灵敏度 (弱光/小目标)", "High-Sens (Far/LowLight)"),
                        Text("减少误识别 (防误检)", "Strict (Anti-FalseLock)"),
                        Text("SD 模型 + 高灵敏度", "SD Custom + High-Sens"),
                    ),
                    short_options=(
                        Text("标准", "STD"),
                        Text("高敏", "HIGH"),
                        Text("防误", "STRC"),
                        Text("SD+", "SD+"),
                    ),
                    get_fn="z52_pcnnp_menu_get",
                    pick_fn="z52_pcnnp_menu_pick",
                    setting_key="pcnnp_af.mode",
                ),
                after_stock_row=9,
                category="photo",
                target="photo",
            )
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        specs: list[HookSpec] = []
        # Slot 78: PCNNP model DMA loader (2 sites -> 0x40C9B680)
        for key in ("pcnnp_load_0", "pcnnp_load_1"):
            specs.append(t.make_hook(key, "z52_pcnnp_load_before", stage="before", feature=self.name))
            specs.append(t.make_hook(key, "z52_pcnnp_load_after", stage="after", feature=self.name))

        # Slot 79: CEVA-XM6 AI ELF loader (1 site -> 0x40C92E64)
        specs.append(t.make_hook("xm6_elf_load", "z52_pcnnp_xm6_elf_before", stage="before", feature=self.name))
        specs.append(t.make_hook("xm6_elf_load", "z52_pcnnp_xm6_elf_after", stage="after", feature=self.name))
        return specs

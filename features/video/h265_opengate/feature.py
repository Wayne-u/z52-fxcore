"""H.265 3:2 OpenGate (3840x2560 8-bit & 10-bit 24/25/30p) feature for Nikon Z5 II C1.20."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import ChoiceWidget, Feature, PageSpec, SettingSpec, Text
from z52patch.hooks import HookSpec
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent


class H265OpengateFeature(Feature):
    name = "h265_opengate"
    domain = "video"
    description = "H.265 8/10-bit 3:2 OpenGate (3840x2560 24/25/30p) with Pool 0x50 4-slot ring & NCTG (--profile debug)"
    debug_only = True
    supported_targets = ("z52_c120",)
    required_capabilities = ("native_menu", "c120_og_h265", "snor_settings")
    requires = ("gate",)
    c_sources = (FEAT_DIR / "h265_opengate.c", FEAT_DIR / "h265_hooks.c")
    include_dirs = (FEAT_DIR,)
    init_fn = "z52_hv_init"
    tick_fn = "z52_hv_tick"
    ram_bytes = 512  # z52_h265_og_state_t (checked by _Static_assert)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0901,
                key="h265_opengate.mode",
                c_name="h265_opengate_mode",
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
                id="h265_opengate",
                title=Text("H.265 3:2 片门全开", "H.265 3:2 OpenGate"),
                widget=ChoiceWidget(
                    options=(
                        Text("关闭 (16:9 UHD)", "OFF (16:9 UHD)"),
                        Text("开启 (3840x2560 3:2)", "ON (3840x2560 3:2)"),
                    ),
                    short_options=(
                        Text("关", "OFF"),
                        Text("3:2", "3:2"),
                    ),
                    get_fn="z52_hv_menu_get",
                    pick_fn="z52_hv_menu_pick",
                    setting_key="h265_opengate.mode",
                ),
                after_stock_row=9,
                category="video",
                target="video",
            )
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        specs: list[HookSpec] = []

        def add_pair(key: str, before_fn: str, after_fn: str, *, priority: int = 50) -> None:
            specs.append(t.make_hook(key, before_fn, stage="before", priority=priority, feature=self.name))
            specs.append(t.make_hook(key, after_fn, stage="after", priority=priority, feature=self.name))

        # Slot 70: Pool 0x50 4-slot 0xBB5600 reservation
        add_pair("hv_resv", "z52_hv_resv_before", "z52_hv_resv_after")

        # Slot 71: Class -> {w, h} pair lookup (8 sites)
        for i in range(8):
            add_pair(f"hv_pair_{i}", "z52_hv_pair_before", "z52_hv_pair_after")

        # Slots 72 & 73: HEVC encoder table writer (reg & builder)
        specs.append(t.make_hook("hv_reg", "z52_hv_reg_before", stage="before", feature=self.name))
        specs.append(t.make_hook("hv_bld", "z52_hv_bld_before", stage="before", feature=self.name))

        # Slot 74: Stop-path height classifier (b_cond_skip @ 0x40E481E0)
        specs.append(t.make_hook("hv_stop", "z52_hv_stop_before", stage="before", feature=self.name))

        # Slots 75 & 76: Sensor readout leaves (area 2: 6064x3432 -> 6064x4040)
        for i in range(5):
            add_pair(f"hv_ead0_{i}", "z52_hv_ead0_before", "z52_hv_ead0_after")
        for i in range(2):
            add_pair(f"hv_eb14_{i}", "z52_hv_eb14_before", "z52_hv_eb14_after")

        # Slot 77: H.265 rate-row selector (4 sites)
        for i in range(4):
            add_pair(f"hv_rate_{i}", "z52_hv_rate_before", "z52_hv_rate_after")

        # Shared sensor / AF / LiveView 3:2 slots (coexist cleanly with nraw_opengate)
        for key in ("og_plan_0", "og_plan_1"):
            add_pair(key, "z52_hv_plan_before", "z52_hv_plan_after", priority=60)
        for i in range(5):
            add_pair(f"og_dims_{i}", "z52_hv_dims_before", "z52_hv_dims_after", priority=60)
        add_pair("og_sens_copy", "z52_hv_sens_copy_before", "z52_hv_sens_copy_after", priority=60)
        specs.append(t.make_hook("og_size_6k", "z52_hv_size_6k_tail", stage="before", priority=60, feature=self.name))
        for i in range(17):
            add_pair(f"og_cls_{i}", "z52_hv_cls_before", "z52_hv_cls_after", priority=60)

        # Shared LiveView compare / apply / 3:2 monitor window slots:
        # On lv_apply, release H.265 REC6/NCTG at priority 40 (BEFORE nraw_opengate @ 50)
        # and acquire H.265 REC6/NCTG at priority 60 (AFTER nraw_opengate @ 50) so direct
        # H.265 3:2 <-> N-RAW 3:2 switches never clobber REC6 in either direction.
        add_pair("lv_compare", "z52_hv_compare_before", "z52_hv_compare_after", priority=60)
        specs.append(t.make_hook("lv_apply", "z52_hv_apply_release", stage="before", priority=40, feature=self.name))
        specs.append(t.make_hook("lv_apply", "z52_hv_apply_acquire", stage="before", priority=60, feature=self.name))
        for i in range(4):
            specs.append(t.make_hook(f"lv_window_{i}", "z52_hv_window_before", stage="before", priority=60, feature=self.name))
        for i in range(2):
            specs.append(t.make_hook(f"lv_mask_{i}", "z52_hv_view_mask_before", stage="before", priority=60, feature=self.name))

        return specs

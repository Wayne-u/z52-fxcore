"""H.265 3:2 OpenGate (3840x2560 8-bit & 10-bit 24/25/30p) feature for Nikon Z5 II C1.20."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import ChoiceWidget, Feature, PageSpec, SettingSpec, Text
from z52patch.hooks import HookSpec
from z52patch.target import load_target

FEAT_DIR = Path(__file__).resolve().parent


class H265OpengateFeature(Feature):
    name = "h265_opengate"
    domain = "video"
    description = "H.265 8/10-bit 3:2 OpenGate (3840x2560 24/25/30p) with Pool 0x50 4-slot ring & NCTG"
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
                key_id=0x0801,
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

    def hooks(self) -> list[HookSpec]:
        t = load_target()
        fw_funcs = t.fw_funcs
        fw_hooks = t.fw_hooks

        def _site(key: str) -> tuple[int, int, str]:
            e = fw_hooks[key]
            va, callee = int(e[0]), int(e[1])
            kind = str(e[2]) if len(e) >= 3 else "bl"
            return va, callee, kind

        specs: list[HookSpec] = []

        # Slot 70: Pool 0x50 4-slot 0xBB5600 reservation
        va, cal, kind = _site("hv_resv")
        specs.append(HookSpec(va, cal, "z52_hv_resv_before", stage="before", kind=kind))
        specs.append(HookSpec(va, cal, "z52_hv_resv_after", stage="after", kind=kind))

        # Slot 71: Class -> {w, h} pair lookup (8 sites)
        for i in range(8):
            va, cal, kind = _site(f"hv_pair_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_pair_before", stage="before", kind=kind))
            specs.append(HookSpec(va, cal, "z52_hv_pair_after", stage="after", kind=kind))

        # Slots 72 & 73: HEVC encoder table writer (reg & builder)
        va, cal, kind = _site("hv_reg")
        specs.append(HookSpec(va, cal, "z52_hv_reg_before", stage="before", kind=kind))
        va, cal, kind = _site("hv_bld")
        specs.append(HookSpec(va, cal, "z52_hv_bld_before", stage="before", kind=kind))

        # Slot 74: Stop-path height classifier (b_cond_skip @ 0x40E481E0)
        stop_entry = fw_hooks["hv_stop"]
        specs.append(
            HookSpec(
                int(stop_entry[0]),
                int(stop_entry[1]),
                "z52_hv_stop_before",
                stage="before",
                kind="b_cond_skip",
                skip_va=int(stop_entry[3]),
                orig_insn=int(stop_entry[4]),
            )
        )

        # Slots 75 & 76: Sensor readout leaves (area 2: 6064x3432 -> 6064x4040)
        for i in range(5):
            va, cal, kind = _site(f"hv_ead0_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_ead0_before", stage="before", kind=kind))
            specs.append(HookSpec(va, cal, "z52_hv_ead0_after", stage="after", kind=kind))
        for i in range(2):
            va, cal, kind = _site(f"hv_eb14_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_eb14_before", stage="before", kind=kind))
            specs.append(HookSpec(va, cal, "z52_hv_eb14_after", stage="after", kind=kind))

        # Slot 77: H.265 rate-row selector (4 sites)
        for i in range(4):
            va, cal, kind = _site(f"hv_rate_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_rate_before", stage="before", kind=kind))
            specs.append(HookSpec(va, cal, "z52_hv_rate_after", stage="after", kind=kind))

        # Shared sensor / AF / LiveView 3:2 slots (coexist cleanly with nraw_opengate)
        for key in ("og_plan_0", "og_plan_1"):
            va, cal, kind = _site(key)
            specs.append(HookSpec(va, cal, "z52_hv_plan_before", stage="before", kind=kind, priority=60))
            specs.append(HookSpec(va, cal, "z52_hv_plan_after", stage="after", kind=kind, priority=60))
        for i in range(5):
            va, cal, kind = _site(f"og_dims_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_dims_before", stage="before", kind=kind, priority=60))
            specs.append(HookSpec(va, cal, "z52_hv_dims_after", stage="after", kind=kind, priority=60))
        va, cal, kind = _site("og_sens_copy")
        specs.append(HookSpec(va, cal, "z52_hv_sens_copy_before", stage="before", kind=kind, priority=60))
        specs.append(HookSpec(va, cal, "z52_hv_sens_copy_after", stage="after", kind=kind, priority=60))
        va, cal, kind = _site("og_size_6k")
        specs.append(HookSpec(va, cal, "z52_hv_size_6k_tail", stage="before", kind=kind, priority=60))
        for i in range(17):
            va, cal, kind = _site(f"og_cls_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_cls_before", stage="before", kind=kind, priority=60))
            specs.append(HookSpec(va, cal, "z52_hv_cls_after", stage="after", kind=kind, priority=60))

        # Shared LiveView compare / apply / 3:2 monitor window slots
        va, cal, kind = _site("lv_compare")
        specs.append(HookSpec(va, cal, "z52_hv_compare_before", stage="before", kind=kind, priority=60))
        specs.append(HookSpec(va, cal, "z52_hv_compare_after", stage="after", kind=kind, priority=60))
        va, cal, kind = _site("lv_apply")
        specs.append(HookSpec(va, cal, "z52_hv_apply_before", stage="before", kind=kind, priority=60))
        for i in range(4):
            va, cal, kind = _site(f"lv_window_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_window_before", stage="before", kind=kind, priority=60))
        for i in range(2):
            va, cal, kind = _site(f"lv_mask_{i}")
            specs.append(HookSpec(va, cal, "z52_hv_view_mask_before", stage="before", kind=kind, priority=60))

        _ = fw_funcs
        return specs

"""Multi-Log (S-Log3 / Log3G10) colour pipeline, View Assist, NCTG metadata, and Video Menu feature."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import BuildContext, ChoiceWidget, Feature, LvPipeRequest, PageSpec, PngOverride, SettingSpec, Text
from z52patch.image import ROOT

from .tables import generate_log_tables_header

FEAT_DIR = Path(__file__).resolve().parent


class LogFeature(Feature):
    name = "log"
    domain = "video"
    description = "Multi-Log (S-Log3 / Log3G10) ISP curves, View Assist LUTs, NCTG tags & Video Menu"
    required_capabilities = ("png_service", "native_menu", "c120_disp_va", "c120_nctg_meta")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_disp_va.c",
        FEAT_DIR / "log.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_log_tick"
    ram_bytes = 3584  # z52_log_ram_t (2924 B with IX=0 & IX=1 VA backups, checked by _Static_assert)

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="log",
                title=Text("Log 设置", "Log settings"),
                widget=ChoiceWidget(
                    options=(
                        Text("N-Log / BT.2020", "N-Log / BT.2020"),
                        Text("S-Log3 / S-Gamut3.Cine", "S-Log3 / S-Gamut3.Cine"),
                        Text("Log3G10 / REDWideGamut", "Log3G10 / REDWideGamut"),
                    ),
                    short_options=(
                        Text("N-Log", "N-Log"),
                        Text("S-Log3", "S-Log3"),
                        Text("Log3G", "Log3G"),
                    ),
                    get_fn="z52_log_menu_get",
                    pick_fn="z52_log_menu_pick",
                    setting_key="log.mode",
                ),
                after_stock_row=7,
                target="video",
                category="video",
            )
        ]

    def generate_headers(self, ctx: BuildContext) -> None:
        generate_log_tables_header(ctx.builder.img, ctx.gen_dir / "z52_log_tables.h", target=ctx.target)

    def apply_hooks(self, ctx: BuildContext) -> None:
        t = ctx.target
        ctx.builder.put_u64(
            int(t.require_data("NCTG_TONE_TAG_PTR_VA", feature=self.name)),  # type: ignore[arg-type]
            ctx.symbols["z52_nctg_tone_tag"],
            "NCTG desc[17] tone tag writer -> z52_nctg_tone_tag",
            expected=t.require_func("fw_nctg_tone_tag", feature=self.name),
        )
        ctx.builder.put_u64(
            int(t.require_data("NCTG_PC_NAME_PTR_VA", feature=self.name)),  # type: ignore[arg-type]
            ctx.symbols["z52_nctg_pc_name"],
            "NCTG desc[56] 0x2000023 picture-control name writer -> z52_nctg_pc_name",
            expected=t.require_func("fw_nctg_pc_name", feature=self.name),
        )

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="disp_va",
                access="hw_config",
                resource="disp_va_m1",
                shoot_modes=("video",),
                priority=50,
                arbitration="exclusive_priority",
                callback_fn="z52_log_tick",
                purpose="Multi-Log DISP View Assist Mode-1 baseline (yields to log_lut override)",
            ),
        )

    def png_overrides(self) -> tuple[PngOverride, ...]:
        return (PngOverride(icon_group="nlog", select_fn="z52_log_select_png"),)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0201,
                key="log.mode",
                c_name="log_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=2,
            ),
        )

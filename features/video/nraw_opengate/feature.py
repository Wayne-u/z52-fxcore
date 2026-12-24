"""6K/4K OpenGate & 16:9 N-RAW + Low-Bitrate V60 Quality Tiers feature.

Native Nikon Menu Integration (matches RdWing/z63patch — no separate 0x111 OpenGate row):
- Video file type (0x111): 100% stock ("N-RAW 12-bit (NEV)" only).
- Frame size/frame rate (0x113): exposes [FX 3:2] OpenGate rows directly alongside
  the regular 16:9 N-RAW rows using the stock hidden twin rows:
    * rows 70..72 (0x2FEE..0x2FF0): [FX 3:2] 6048x4032; 30p/25p/24p (twin 6K icons)
    * rows 75..77 (0x305E..0x3060): [FX]     6048x3402; 30p/25p/24p (native 6K icons)
    * rows 82..84 (0x2FF5..0x2FF7): [FX 3:2] 4032x2688; 30p/25p/24p (twin 4K icons)
    * rows 87..89 (0x3063..0x3065): [FX]     4032x2268; 30p/25p/24p (native stock rows)
    * rows 95..101 (DX 4K):         native stock DX rows (selecting clears OpenGate)
- Video Recording Menu (0x105): declares "Video quality (N-RAW)" at stock row 9 position
  with short right-column values (NORM / BASC / LOW / FINE).

All concrete Z5 II C1.20 firmware addresses come strictly from Layer 1
(firmware/z52_c120/symbols.py).
"""
from __future__ import annotations

import struct
from pathlib import Path

from z52patch.builder import BuildContext, Feature, PageSpec, SettingSpec, Text
from z52patch.hooks import HookSpec
from z52patch.image import Image, require
from z52patch.menu_gen import (
    PanelRowSpec,
    PanelWidget,
    emit_c_event_table,
    fmt_c_row,
    read_event_table,
    read_page_rows_events,
)
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent

_DEFAULT_TARGET = load_target()
_FW_FUNCS = _DEFAULT_TARGET.fw_funcs
_FW_HOOKS = _DEFAULT_TARGET.fw_hooks

# Default target hook sites (re-exported for tests & manifest)
NRAW_RATE_ROW_CALLEE = _FW_FUNCS["fw_nraw_rate_row"]
NRAW_RATE_ROW_SITES = tuple(int(_FW_HOOKS[f"nraw_rate_{i}"][0]) for i in range(3))

OG_ACTIVE_GEOM_CALLEE = _FW_FUNCS["fw_og_active_geom"]
OG_ACTIVE_GEOM_SITES = tuple(int(_FW_HOOKS[f"og_active_{i}"][0]) for i in range(3))

OG_CODED_GEOM_CALLEE = _FW_FUNCS["fw_og_coded_geom"]
OG_CODED_GEOM_SITES = tuple(int(_FW_HOOKS[f"og_coded_{i}"][0]) for i in range(2))

OG_REDUCED_GEOM_CALLEE = _FW_FUNCS["fw_og_reduced_geom"]
OG_REDUCED_GEOM_SITES = tuple(int(_FW_HOOKS[f"og_reduced_{i}"][0]) for i in range(5))

OG_PLAN_CALLEE = _FW_FUNCS["fw_og_plan"]
OG_PLAN_EXTRA_SITES: tuple[tuple[int, str], ...] = ((int(_FW_HOOKS["og_plan_1"][0]), "b_call"),)
OG_PLAN_SITES = ((int(_FW_HOOKS["og_plan_0"][0]), "bl"), *OG_PLAN_EXTRA_SITES)
OG_PLAN_TYPE_MOV_CALLEE = _FW_FUNCS["fw_og_plan_type_mov"]
OG_PLAN_TYPE_MOV_SITE = int(_FW_HOOKS["og_plan_type_mov"][0])
OG_DIMS_CALLEE = _FW_FUNCS["fw_og_dims"]
OG_DIMS_SITES = tuple(int(_FW_HOOKS[f"og_dims_{i}"][0]) for i in range(5))
OG_SENS_MEMCPY_CALLEE = _FW_FUNCS["fw_memcpy"]
OG_SENS_COPY_SITE = int(_FW_HOOKS["og_sens_copy"][0])
OG_SIZE_6K_SITE = int(_FW_HOOKS["og_size_6k"][0])
OG_SIZE_6K_TARGET = _FW_FUNCS["fw_og_size_6k_target"]
OG_SIZE_4K_SITE = int(_FW_HOOKS["og_size_4k"][0])
OG_SIZE_4K_TARGET = _FW_FUNCS["fw_og_size_4k_target"]
OG_CLASSIFY_CALLEE = _FW_FUNCS["fw_og_classify"]
OG_CLASSIFY_SITES = tuple(int(_FW_HOOKS[f"og_cls_{i}"][0]) for i in range(17))
OG_NRAW_BUDGET_CALLEE = _FW_FUNCS["fw_og_nraw_budget"]
OG_NRAW_BUDGET_SITES = (int(_FW_HOOKS["og_budget_0"][0]), int(_FW_HOOKS["og_budget_1"][0]))
OG_NRAW_HEADER_CALLEE = _FW_FUNCS["fw_og_nraw_header"]
OG_NRAW_HEADER_SITES = (int(_FW_HOOKS["og_nraw_hdr_0"][0]), int(_FW_HOOKS["og_nraw_hdr_1"][0]))

# Row indices in 0x113 (Frame size/frame rate, 127 rows) for FX 3:2 OpenGate, 16:9, & DX N-RAW
FSFR_FX_6K_32_ROWS = (70, 71, 72)  # hidden twin IDs 0x2FEE, 0x2FEF, 0x2FF0 (size=6, rate=6/7/8)
FSFR_FX_6K_ROWS = (75, 76, 77)     # item IDs 0x305E, 0x305F, 0x3060 (native 6K 30/25/24p icons)
FSFR_FX_4K_32_ROWS = (82, 83, 84)  # hidden twin IDs 0x2FF5, 0x2FF6, 0x2FF7 (size=4, rate=6/7/8)
FSFR_FX_4K_ROWS = (87, 88, 89)     # item IDs 0x3063, 0x3064, 0x3065 (native 4K 30/25/24p icons)
FSFR_DX_4K_ROWS = (95, 96, 97, 98, 99, 100, 101)  # native DX 4K N-RAW rows (clear OpenGate)


def estimate_nraw_bitrate(width: int, height: int, factor_x10: int, fps: int = 24) -> tuple[int, int, bool]:
    """Compute (est_mbps, est_mb_per_s, v60_safe) matching nraw_opengate.c integer math."""
    raw_bps = (width * height * fps * factor_x10 * 106) // 1000
    mbps = (raw_bps + 500_000) // 1_000_000
    mb_s = (mbps + 4) // 8
    return mbps, mb_s, (mb_s <= 60)


def generate_vft_fsfr_header(
    img: Image,
    out_path: Path,
    fsfr_slot_base: int,
    *,
    target: TargetProfile | None = None,
) -> None:
    """Extract stock 0x113 (Frame size/frame rate) tables and emit unified 3:2 + 16:9 N-RAW header."""
    t = target or img.target or load_target()
    fw_data = t.fw_data
    fw_funcs = t.fw_funcs

    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    # Validate stock 0x113 (Frame size/frame rate)
    require(u64(fw_data.FSFR_ROWS_PTR_VA) == fw_data.STOCK_FSFR_ROWS, "Unexpected 0x113 FSFR_ROWS")
    require(u64(fw_data.FSFR_EVENTS_PTR_VA) == fw_data.STOCK_FSFR_EVENTS, "Unexpected 0x113 FSFR_EVENTS")
    require(u16(fw_data.FSFR_COUNT_VA) == fw_data.STOCK_FSFR_COUNT, "Unexpected 0x113 FSFR_COUNT")
    require(u64(fw_data.FSFR_ENTRY_PTR_VA) == fw_funcs["fw_fsfr_entry"], "Unexpected 0x113 FSFR_ENTRY")

    fsfr_rows, fsfr_events = read_page_rows_events(
        img, fw_data.STOCK_FSFR_ROWS, fw_data.STOCK_FSFR_EVENTS, fw_data.STOCK_FSFR_COUNT
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_6K_32_ROWS) == (0x2FEE, 0x2FEF, 0x2FF0),
        "Unexpected 0x113 6K 3:2 twin N-RAW item IDs",
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_6K_ROWS) == (0x305E, 0x305F, 0x3060),
        "Unexpected 0x113 6K FX N-RAW item IDs",
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_4K_32_ROWS) == (0x2FF5, 0x2FF6, 0x2FF7),
        "Unexpected 0x113 4K 3:2 twin N-RAW item IDs",
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_4K_ROWS) == (0x3063, 0x3064, 0x3065),
        "Unexpected 0x113 4K FX N-RAW item IDs",
    )
    fsfr_trans_87 = read_event_table(img, fsfr_events[87])
    fw_fsfr_ok = fw_funcs["fw_fsfr_ok"]
    require(any(r[1] == fw_fsfr_ok for r in fsfr_trans_87), "fw_fsfr_ok not found in 0x113[87]")

    lines: list[str] = [
        "/* Auto-generated native 0x113 (Frame size/frame rate) OpenGate + 6K N-RAW table. Do not edit. */",
        "#ifndef Z52_NRAW_VFT_FSFR_GEN_H",
        "#define Z52_NRAW_VFT_FSFR_GEN_H",
        "",
        f"#define Z52_SLOT_FSFR_32_BASE  {fsfr_slot_base}u",
        "#define Z52_SLOT_FSFR_6K_BASE  271u  /* leaf-page transient slots (repopulated on subpage entry) */",
        "",
        *emit_c_event_table("z52_fsfr_trans_nraw", fsfr_trans_87, {fw_fsfr_ok: "z52_fsfr_pick_nraw"}),
        "",
    ]

    # Dynamic text slots & native 72x36 PNG icon IDs (0x4316BEB8):
    #   fsfr_slot_base+0..2 -> rows 70..72 ([FX 3:2] 6048x4032; 30/25/24p) with 6.0K P* icons (6188/6190/6192)
    #   271..273            -> rows 75..77 ([FX]     6048x3402; 30/25/24p) with 6.0K P  icons (6189/6191/6193)
    #   fsfr_slot_base+3..5 -> rows 82..84 ([FX 3:2] 4032x2688; 30/25/24p) with 4.0K P* icons (6198/6200/6202)
    #   rows 87..89 keep native stock strings & 4.0K P icons (6199/6201/6203) ([FX] 4032x2268; 30/25/24p)
    fsfr_slot_map = {
        70: (fsfr_slot_base + 0, 6188),
        71: (fsfr_slot_base + 1, 6190),
        72: (fsfr_slot_base + 2, 6192),
        75: (271, 6189),
        76: (272, 6191),
        77: (273, 6193),
        82: (fsfr_slot_base + 3, 6198),
        83: (fsfr_slot_base + 4, 6200),
        84: (fsfr_slot_base + 5, 6202),
    }
    lines.append(f"const uint32_t z52_fsfr_rows[{fw_data.STOCK_FSFR_COUNT}][11] = {{")
    for i, r in enumerate(fsfr_rows):
        if i in fsfr_slot_map:
            slot, icon = fsfr_slot_map[i]
            patched = (slot, r[1], r[2], r[3], r[4] | 0x2000, icon, r[6], r[7], r[8], r[9], r[10])
            lines.append(f"    {fmt_c_row(patched)}, /* row {i}: FX N-RAW dynamic slot {slot} icon {icon} */")
        else:
            lines.append(f"    {fmt_c_row(r)}, /* stock {i} */")
    fsfr_nraw_rows = (
        set(FSFR_FX_6K_32_ROWS)
        | set(FSFR_FX_6K_ROWS)
        | set(FSFR_FX_4K_32_ROWS)
        | set(FSFR_FX_4K_ROWS)
        | set(FSFR_DX_4K_ROWS)
    )
    lines.append("};")
    lines.append(f"const uint64_t z52_fsfr_events[{fw_data.STOCK_FSFR_COUNT}] = {{")
    for i, ev in enumerate(fsfr_events):
        if i in fsfr_nraw_rows:
            lines.append(f"    ((uint64_t)(uintptr_t)(z52_fsfr_trans_nraw)), /* row {i}: N-RAW pick */")
        else:
            lines.append(f"    {ev:#x}ull, /* stock {i} */")
    lines.append("};")
    lines.append("")
    lines.append("#endif /* Z52_NRAW_VFT_FSFR_GEN_H */")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class NrawOpengateFeature(Feature):
    name = "nraw_opengate"
    domain = "video"
    description = (
        "Native N-RAW 3:2 OpenGate & 6K in Video file type (0x111) + Frame size (0x113) "
        "+ Video quality (N-RAW) V60 TENC tiers"
    )
    supported_targets = ("z52_c120",)
    required_capabilities = ("native_menu", "c120_og_nraw")
    requires = ("gate",)
    c_sources = (
        FEAT_DIR / "nraw_opengate.c",
        FEAT_DIR / "nraw_menu.c",
        FEAT_DIR / "nraw_hooks.c",
    )
    include_dirs = (FEAT_DIR,)
    patch_init_fn = "z52_nraw_opengate_init"
    tick_fn = "z52_nraw_opengate_tick"
    ram_bytes = 32592  # state plus four save buffers, checked by _Static_assert

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="nraw_quality",
                title=Text("视频品质 (N-RAW)", "Video quality (N-RAW)"),
                widget=PanelWidget(
                    rows=(
                        PanelRowSpec(
                            id="bitrate",
                            label=Text("码率", "Bitrate"),
                            values=(
                                Text("低 0.8 bpp", "Low 0.8"),
                                Text("基本 1.0 bpp", "Basic 1.0"),
                                Text("正常 1.5 bpp", "Norm 1.5"),
                                Text("精细 2.0 bpp", "Fine 2.0"),
                            ),
                            get_fn="z52_nraw_quality_step_get",
                            set_fn="z52_nraw_quality_step_set",
                            kind="stepper",
                        ),
                    ),
                    get_fn="z52_nraw_quality_menu_get",
                    short_options=(
                        Text("正常", "NORM"),
                        Text("基本", "BASC"),
                        Text("低", "LOW"),
                        Text("精细", "FINE"),
                    ),
                ),
                after_stock_row=9,
                category="video",
                target="video",
                on_parent_refresh_fn="z52_nraw_video_menu_refresh",
            ),
        ]

    def text_slot_requests(self) -> tuple[tuple[str, int], ...]:
        return (("nraw_fsfr_fx", 6),)

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0701,
                key="nraw_opengate.quality",
                c_name="nraw_opengate_quality",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x0702,
                key="nraw_opengate.format",
                c_name="nraw_opengate_format",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x0703,
                key="nraw_opengate.restore_tag",
                c_name="nraw_opengate_restore_tag",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=31,
            ),
        )

    def generate_headers(self, ctx: BuildContext) -> None:
        fsfr_base = ctx.get_text_slot("nraw_fsfr_fx", 6)
        generate_vft_fsfr_header(
            ctx.builder.img,
            ctx.gen_dir / "z52_nraw_vft_fsfr_gen.h",
            fsfr_slot_base=fsfr_base,
            target=ctx.target,
        )

    def apply_hooks(self, ctx: BuildContext) -> None:
        fw_data = ctx.target.fw_data
        ctx.builder.put_u64(
            fw_data.FSFR_ROWS_PTR_VA,
            ctx.symbols["z52_fsfr_rows"],
            "0x113 Frame size/frame rate rows -> z52_fsfr_rows (FX 3:2 OpenGate & 6K N-RAW)",
            expected=fw_data.STOCK_FSFR_ROWS,
        )
        ctx.builder.put_u64(
            fw_data.FSFR_EVENTS_PTR_VA,
            ctx.symbols["z52_fsfr_events"],
            "0x113 Frame size/frame rate events -> z52_fsfr_events",
            expected=fw_data.STOCK_FSFR_EVENTS,
        )
        ctx.builder.put_u64(
            fw_data.FSFR_ENTRY_PTR_VA,
            ctx.symbols["z52_fsfr_entry"],
            "0x113 Frame size/frame rate entry -> z52_fsfr_entry",
            expected=ctx.target.require_func("fw_fsfr_entry", feature=self.name),
        )

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        fw_hooks = t.fw_hooks
        specs: list[HookSpec] = []

        def hook_va(key: str) -> int:
            return int(t.require_hook(key, feature=self.name)[0])  # type: ignore[arg-type]

        def hook_va_kind(key: str, default_kind: str = "bl") -> tuple[int, str]:
            entry = t.require_hook(key, feature=self.name)
            return int(entry[0]), (str(entry[2]) if len(entry) >= 3 else default_kind)  # type: ignore[arg-type]

        def add_pair(
            site: int,
            callee: int,
            before_fn: str,
            after_fn: str,
            purpose: str,
            kind: str = "bl",
        ) -> None:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=callee,
                    fn=before_fn,
                    stage="before",
                    priority=50,
                    purpose=f"{purpose} (before)",
                    kind=kind,
                )
            )
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=callee,
                    fn=after_fn,
                    stage="after",
                    priority=50,
                    purpose=f"{purpose} (after)",
                    kind=kind,
                )
            )

        rate_callee = t.require_func("fw_nraw_rate_row", feature=self.name)
        for i in range(3):
            add_pair(hook_va(f"nraw_rate_{i}"), rate_callee, "z52_nraw_rate_row_before", "z52_nraw_rate_row_after", "N-RAW rate-row OpenGate & tier")
        active_callee = t.require_func("fw_og_active_geom", feature=self.name)
        for i in range(3):
            add_pair(hook_va(f"og_active_{i}"), active_callee, "z52_og_active_geom_before", "z52_og_active_geom_after", "OpenGate 4K/6K active geometry")
        coded_callee = t.require_func("fw_og_coded_geom", feature=self.name)
        for i in range(2):
            add_pair(hook_va(f"og_coded_{i}"), coded_callee, "z52_og_coded_geom_before", "z52_og_coded_geom_after", "OpenGate 4K/6K coded geometry")
        reduced_callee = t.require_func("fw_og_reduced_geom", feature=self.name)
        for i in range(5):
            add_pair(hook_va(f"og_reduced_{i}"), reduced_callee, "z52_og_reduced_geom_before", "z52_og_reduced_geom_after", "OpenGate sensor reduced readout")
        plan_callee = t.require_func("fw_og_plan", feature=self.name)
        for key, def_kind in (("og_plan_0", "bl"), ("og_plan_1", "b_call")):
            site, kind = hook_va_kind(key, def_kind)
            add_pair(site, plan_callee, "z52_og_plan_before", "z52_og_plan_after", "OpenGate sensor plan record", kind=kind)
        plan_tm_site, plan_tm_kind = hook_va_kind("og_plan_type_mov", "b_call")
        add_pair(
            plan_tm_site,
            t.require_func("fw_og_plan_type_mov", feature=self.name),
            "z52_og_plan_type_mov_before",
            "z52_og_plan_type_mov_after",
            "Native 6K N-RAW movie plan-type chooser",
            kind=plan_tm_kind,
        )
        dims_callee = t.require_func("fw_og_dims", feature=self.name)
        for i in range(5):
            add_pair(hook_va(f"og_dims_{i}"), dims_callee, "z52_og_dims_before", "z52_og_dims_after", "OpenGate dims query multi-core race fix")
        add_pair(
            hook_va("og_sens_copy"),
            t.require_func("fw_memcpy", feature=self.name),
            "z52_og_sens_copy_before",
            "z52_og_sens_copy_after",
            "OpenGate sensor setup memcpy multi-core race fix",
        )
        specs.append(
            HookSpec(
                target_va=hook_va("og_size_6k"),
                orig_callee=t.require_func("fw_og_size_6k_target", feature=self.name),
                fn="z52_og_size_6k_tail",
                stage="before",
                priority=50,
                purpose="OpenGate 6K size-function block tail (w20=4040, w14=4, w16=4032)",
                kind="b_tail_regs",
            )
        )
        specs.append(
            HookSpec(
                target_va=hook_va("og_size_4k"),
                orig_callee=t.require_func("fw_og_size_4k_target", feature=self.name),
                fn="z52_og_size_4k_tail",
                stage="before",
                priority=50,
                purpose="OpenGate 4K size-function block tail (w23=4040, w20=2692, w16=2688)",
                kind="b_tail_regs",
            )
        )
        cls_callee = t.require_func("fw_og_classify", feature=self.name)
        for i in range(17):
            add_pair(hook_va(f"og_cls_{i}"), cls_callee, "z52_og_cls_before", "z52_og_cls_after", "OpenGate sensor-mode classifier (type 5 FX 9 -> 8)")
        budget_callee = t.require_func("fw_og_nraw_budget", feature=self.name)
        for i in range(2):
            specs.append(
                HookSpec(
                    target_va=hook_va(f"og_budget_{i}"),
                    orig_callee=budget_callee,
                    fn="z52_og_budget_before",
                    stage="before",
                    priority=50,
                    purpose="OpenGate N-RAW ring-slot 7,763,456 B budget cap (PASS-safe)",
                )
            )
        hdr_callee = t.require_func("fw_og_nraw_header", feature=self.name)
        for i in range(2):
            add_pair(
                hook_va(f"og_nraw_hdr_{i}"),
                hdr_callee,
                "z52_og_nraw_header_before",
                "z52_og_nraw_header_after",
                "OpenGate NRAW box header (NRMT 0x01100101/0x0190000B/IFD 0x45)",
            )
        add_pair(*fw_hooks["lv_compare"], "z52_og_compare_before", "z52_og_compare_after",
                 "Request one replan for matching FX size/rate twins")
        specs.append(HookSpec(*fw_hooks["lv_apply"], "z52_og_apply_before",
                              purpose="Latch geometry on native LiveView plan application"))
        for index in range(4):
            specs.append(HookSpec(*fw_hooks[f"lv_window_{index}"], "z52_og_window_before",
                                  purpose="Select full FX monitor window for OpenGate"))
        for index in range(2):
            site, tgt, kind = fw_hooks[f"lv_mask_{index}"]
            specs.append(HookSpec(site, tgt, "z52_og_view_mask_before", kind=kind,
                                  purpose="Refresh the monitor on aspect-only changes"))
        specs.append(HookSpec(*fw_hooks["avcc_sps"], "z52_og_proxy_sps_before",
                              purpose="Set 27:32 pixel aspect in the OpenGate AVC proxy"))
        specs.append(HookSpec(*fw_hooks["settings_save"], "z52_og_settings_before",
                              purpose="Serialize stock-compatible N-RAW settings"))
        flag_va, flag_ft, flag_kind, flag_skip, flag_insn = fw_hooks["flag_pred_eval"]
        specs.append(
            HookSpec(
                target_va=flag_va,
                orig_callee=flag_ft,
                fn="z52_og_ui_restore_before",
                stage="before",
                priority=50,
                purpose="Restore 6K N-RAW size on UI thread (Slot 37)",
                kind=flag_kind,
                skip_va=flag_skip,
                orig_insn=flag_insn,
            )
        )
        return specs

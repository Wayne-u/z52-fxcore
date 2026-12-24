"""Layer 2: Declarative Slot 43 PNG icon override resolver and Pure-RO header generator.

Features declare `PngOverride(icon_group=..., select_fn=...)` via `Feature.png_overrides()`.
When at least one feature declares an override, both static and dynamic builders subscribe
Slot 43 (`png_asset_get_0` & `png_asset_get_1`) to the single common `z52_png_service_before` /
`z52_png_service_after` pair and emit `gen/z52_png_overrides_gen.h`. When zero features
declare overrides, Slot 43 stays completely unsubscribed (100% stock passthrough).
"""
from __future__ import annotations

import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .hooks import HookSpec
from .image import Image, require
from .target import TargetProfile, load_target
from .ui_bar_pngs import UI_BAR_ICON_IDS

# State RAM budget for z52_png_service_state_t (64 B header + 8 x 40 B active slots = 384 B)
PNG_SERVICE_RAM_BYTES = 384
PNG_SERVICE_RAM_ALIGN = 64
PNG_SERVICE_BEFORE_FN = "z52_png_service_before"
PNG_SERVICE_AFTER_FN = "z52_png_service_after"


@dataclass(frozen=True)
class PngOverride:
    """Declarative subscription to the common Slot 43 PNG icon override service.

    Either reference a Layer-1 catalog `icon_group` (leaving `solid_ids` and `outline_ids`
    empty) OR declare a custom group with explicit non-overlapping `solid_ids`/`outline_ids`.
    """

    icon_group: str
    select_fn: str
    solid_ids: tuple[int, ...] = ()
    outline_ids: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        require(
            isinstance(self.icon_group, str) and bool(self.icon_group.strip()),
            f"PngOverride requires non-empty icon_group, got {self.icon_group!r}",
        )
        require(
            isinstance(self.select_fn, str) and self.select_fn.isidentifier(),
            f"PngOverride requires valid C identifier select_fn, got {self.select_fn!r}",
        )
        for label, ids in (("solid_ids", self.solid_ids), ("outline_ids", self.outline_ids)):
            require(isinstance(ids, tuple), f"PngOverride.{label} must be a tuple[int, ...]")
            for raw_id in ids:
                require(
                    isinstance(raw_id, int) and not isinstance(raw_id, bool) and 0 <= raw_id <= 0xFFFF,
                    f"PngOverride.{label} icon ID out of range 0..65535: {raw_id!r}",
                )


@dataclass(frozen=True)
class ResolvedPngOverride:
    """Validated, conflict-checked PNG override descriptor ready for C code generation."""

    group_index: int
    feature: str
    icon_group: str
    select_fn: str
    match_kind: str  # "exact_pair" | "u16_table_pair" | "u16_inline_lists"
    solid_id: int | None = None
    outline_id: int | None = None
    solid_macro: str | None = None
    outline_macro: str | None = None
    solid_tbl_va: int | None = None
    outline_tbl_va: int | None = None
    solid_tbl_macro: str | None = None
    outline_tbl_macro: str | None = None
    count_macro: str | None = None
    count: int = 0
    solid_ids: tuple[int, ...] = ()
    outline_ids: tuple[int, ...] = ()
    covered_ids: frozenset[int] = frozenset()

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "group_index": self.group_index,
            "feature": self.feature,
            "icon_group": self.icon_group,
            "select_fn": self.select_fn,
            "match_kind": self.match_kind,
        }
        if self.match_kind == "exact_pair":
            d["solid_id"] = self.solid_id
            d["outline_id"] = self.outline_id
        elif self.match_kind == "u16_table_pair":
            assert self.solid_tbl_va is not None and self.outline_tbl_va is not None
            d["solid_tbl_va"] = hex(self.solid_tbl_va)
            d["outline_tbl_va"] = hex(self.outline_tbl_va)
            d["count"] = self.count
        else:
            d["solid_ids"] = list(self.solid_ids)
            d["outline_ids"] = list(self.outline_ids)
        return d


def _read_u16_table(img: Image, va: int, count: int) -> tuple[int, ...]:
    raw = img.read(va, count * 2)
    return struct.unpack(f"<{count}H", raw)


def collect_png_overrides(
    features: Iterable[object],
    *,
    img: Image | None = None,
    icon_groups: Mapping[str, Mapping[str, object]] | None = None,
    target: TargetProfile | None = None,
) -> list[ResolvedPngOverride]:
    """Collect, resolve, and conflict-check all `Feature.png_overrides()` declarations."""
    active_groups: Mapping[str, Mapping[str, object]] = (
        icon_groups
        if icon_groups is not None
        else (target or load_target()).png_icon_groups
    )
    target_lbl = f" on target '{target.id}'" if target is not None else ""
    resolved: list[ResolvedPngOverride] = []
    seen_groups: dict[str, str] = {}
    owner_by_icon_id: dict[int, tuple[str, str]] = {}
    owner_by_table_va: dict[int, tuple[str, str]] = {}

    feat_list = list(features)
    has_ui_bars = False
    for feat in feat_list:
        m_getter = getattr(feat, "menu_items", None)
        if m_getter is None:
            continue
        for pspec in m_getter():
            w = getattr(pspec, "widget", None)
            if w is not None and (getattr(pspec, "widget_kind", "") in ("panel", "toggle") or getattr(w, "row_bars", ())):
                has_ui_bars = True
                break
        if has_ui_bars:
            break

    pairs: list[tuple[str, list[PngOverride]]] = []
    for feat in feat_list:
        feat_name = str(getattr(feat, "name", feat.__class__.__name__))
        getter = getattr(feat, "png_overrides", None)
        if getter is None:
            continue
        overrides = list(getter())
        if overrides:
            pairs.append((feat_name, overrides))
    if has_ui_bars and (target is None or target.has_capability("png_service")):
        pairs.append((
            "menu_ui_bars",
            [PngOverride(icon_group="ui_bars", select_fn="z52_ui_bar_select_png", solid_ids=UI_BAR_ICON_IDS)],
        ))

    for feat_name, overrides in pairs:
        if overrides and target is not None:
            target.require_capability("png_service", feature=feat_name)
        for ovr in overrides:
            if not isinstance(ovr, PngOverride):
                raise ValueError(f"Feature '{feat_name}' returned non-PngOverride entry: {ovr!r}")
            if ovr.icon_group in seen_groups:
                raise ValueError(
                    f"Duplicate PNG icon_group '{ovr.icon_group}' claimed by both "
                    f"'{seen_groups[ovr.icon_group]}' and '{feat_name}'"
                )
            seen_groups[ovr.icon_group] = feat_name

            has_explicit = bool(ovr.solid_ids or ovr.outline_ids)
            if has_explicit:
                if ovr.icon_group in active_groups:
                    raise ValueError(
                        f"Feature '{feat_name}' cannot specify explicit solid_ids/outline_ids "
                        f"for catalog icon_group '{ovr.icon_group}'"
                    )
                solid_set = set(ovr.solid_ids)
                outline_set = set(ovr.outline_ids)
                intra = solid_set & outline_set
                if intra:
                    raise ValueError(
                        f"Feature '{feat_name}' icon_group '{ovr.icon_group}' has overlapping "
                        f"solid/outline IDs: {sorted(intra)}"
                    )
                covered = frozenset(solid_set | outline_set)
                if len(ovr.solid_ids) <= 1 and len(ovr.outline_ids) <= 1:
                    rec = ResolvedPngOverride(
                        group_index=len(resolved),
                        feature=feat_name,
                        icon_group=ovr.icon_group,
                        select_fn=ovr.select_fn,
                        match_kind="exact_pair",
                        solid_id=ovr.solid_ids[0] if ovr.solid_ids else None,
                        outline_id=ovr.outline_ids[0] if ovr.outline_ids else None,
                        covered_ids=covered,
                    )
                else:
                    rec = ResolvedPngOverride(
                        group_index=len(resolved),
                        feature=feat_name,
                        icon_group=ovr.icon_group,
                        select_fn=ovr.select_fn,
                        match_kind="u16_inline_lists",
                        solid_ids=ovr.solid_ids,
                        outline_ids=ovr.outline_ids,
                        covered_ids=covered,
                    )
            else:
                if ovr.icon_group not in active_groups:
                    raise ValueError(
                        f"Feature '{feat_name}'{target_lbl} references unknown PNG icon_group "
                        f"'{ovr.icon_group}'. Known groups: {', '.join(sorted(active_groups)) or 'none'}"
                    )
                gdef = active_groups[ovr.icon_group]
                gkind = str(gdef["kind"])
                if gkind == "exact_pair":
                    sol_id = int(gdef["solid_id"]) if gdef.get("solid_id") is not None else None  # type: ignore[arg-type]
                    out_id = int(gdef["outline_id"]) if gdef.get("outline_id") is not None else None  # type: ignore[arg-type]
                    if sol_id is not None and out_id is not None and sol_id == out_id:
                        raise ValueError(f"Catalog icon_group '{ovr.icon_group}' solid_id == outline_id ({sol_id})")
                    covered = frozenset(x for x in (sol_id, out_id) if x is not None)
                    rec = ResolvedPngOverride(
                        group_index=len(resolved),
                        feature=feat_name,
                        icon_group=ovr.icon_group,
                        select_fn=ovr.select_fn,
                        match_kind="exact_pair",
                        solid_id=sol_id,
                        outline_id=out_id,
                        solid_macro=str(gdef["solid_macro"]) if gdef.get("solid_macro") else None,
                        outline_macro=str(gdef["outline_macro"]) if gdef.get("outline_macro") else None,
                        covered_ids=covered,
                    )
                elif gkind == "u16_table_pair":
                    sol_va = int(gdef["solid_tbl_va"])  # type: ignore[arg-type]
                    out_va = int(gdef["outline_tbl_va"])  # type: ignore[arg-type]
                    cnt = int(gdef["count"])  # type: ignore[arg-type]
                    require(cnt > 0, f"Catalog icon_group '{ovr.icon_group}' requires count > 0")
                    for tbl_va in (sol_va, out_va):
                        if tbl_va in owner_by_table_va:
                            prev_f, prev_g = owner_by_table_va[tbl_va]
                            raise ValueError(
                                f"PNG icon table {tbl_va:#x} has multiple writers: "
                                f"'{prev_f}' ({prev_g}) and '{feat_name}' ({ovr.icon_group})"
                            )
                        owner_by_table_va[tbl_va] = (feat_name, ovr.icon_group)
                    covered_set: set[int] = set()
                    if img is not None:
                        sol_vals = set(_read_u16_table(img, sol_va, cnt))
                        out_vals = set(_read_u16_table(img, out_va, cnt))
                        if sol_vals & out_vals:
                            raise ValueError(
                                f"Catalog icon_group '{ovr.icon_group}' ROM tables overlap on IDs "
                                f"{sorted(sol_vals & out_vals)}"
                            )
                        covered_set = sol_vals | out_vals
                    rec = ResolvedPngOverride(
                        group_index=len(resolved),
                        feature=feat_name,
                        icon_group=ovr.icon_group,
                        select_fn=ovr.select_fn,
                        match_kind="u16_table_pair",
                        solid_tbl_va=sol_va,
                        outline_tbl_va=out_va,
                        solid_tbl_macro=str(gdef["solid_tbl_macro"]) if gdef.get("solid_tbl_macro") else None,
                        outline_tbl_macro=str(gdef["outline_tbl_macro"]) if gdef.get("outline_tbl_macro") else None,
                        count_macro=str(gdef["count_macro"]) if gdef.get("count_macro") else None,
                        count=cnt,
                        covered_ids=frozenset(covered_set),
                    )
                else:
                    raise ValueError(f"Unsupported PNG icon group kind '{gkind}' for '{ovr.icon_group}'")

            for icon_id in sorted(rec.covered_ids):
                if icon_id in owner_by_icon_id:
                    prev_f, prev_g = owner_by_icon_id[icon_id]
                    raise ValueError(
                        f"PNG icon ID {icon_id} has multiple writers: "
                        f"'{prev_f}' ({prev_g}) and '{feat_name}' ({ovr.icon_group})"
                    )
                owner_by_icon_id[icon_id] = (feat_name, ovr.icon_group)

            resolved.append(rec)

    return resolved


def png_service_hooks(
    features: Iterable[object] = (),
    *,
    img: Image | None = None,
    resolved_overrides: Iterable[ResolvedPngOverride] | None = None,
    hook_sites: Iterable[tuple[int, int]] | None = None,
    icon_groups: Mapping[str, Mapping[str, object]] | None = None,
    target: TargetProfile | None = None,
) -> list[HookSpec]:
    """Return the unified Slot 43 before/after HookSpec pair iff >=1 feature declares PngOverride."""
    resolved = (
        list(resolved_overrides)
        if resolved_overrides is not None
        else collect_png_overrides(features, img=img, icon_groups=icon_groups, target=target)
    )
    if not resolved:
        return []
    owner_hint = ", ".join(dict.fromkeys(r.feature for r in resolved))
    active_sites = (
        tuple(hook_sites)
        if hook_sites is not None
        else (target or load_target()).png_asset_hook_sites(feature=owner_hint)
    )
    specs: list[HookSpec] = []
    for idx, (site_va, orig_callee) in enumerate(active_sites):
        specs.append(
            HookSpec(
                target_va=site_va,
                orig_callee=orig_callee,
                fn=PNG_SERVICE_BEFORE_FN,
                stage="before",
                priority=10,
                purpose=f"Common Slot 43 PNG icon service capture (site {idx})",
            )
        )
        specs.append(
            HookSpec(
                target_va=site_va,
                orig_callee=orig_callee,
                fn=PNG_SERVICE_AFTER_FN,
                stage="after",
                priority=10,
                purpose=f"Common Slot 43 PNG icon service dispatch & writeback (site {idx})",
            )
        )
    return specs


def assert_no_direct_png_hooks(
    hook_specs: Iterable[HookSpec],
    *,
    hook_sites: Iterable[tuple[int, int]] | None = None,
    target: TargetProfile | None = None,
) -> None:
    """Reject features subscribing raw Slot 43 HookSpecs directly in Feature.hooks()."""
    if hook_sites is not None:
        png_vas = {int(va) for va, _callee in hook_sites}
    elif target is not None:
        png_vas = {
            int(target.fw_hooks[k][0])  # type: ignore[arg-type]
            for k in target.png_asset_hook_keys
            if k in target.fw_hooks
        }
    else:
        png_vas = {int(va) for va, _callee in load_target().png_asset_hook_sites()}
    for hs in hook_specs:
        if hs.target_va in png_vas:
            raise ValueError(
                f"Direct Slot 43 HookSpec '{hs.fn}' at {hs.target_va:#x} is forbidden; "
                "declare Feature.png_overrides() instead."
            )


def generate_png_overrides_header(
    overrides: list[ResolvedPngOverride],
    out_h: Path,
) -> list[dict[str, object]]:
    """Emit Pure-RO `gen/z52_png_overrides_gen.h` consumed by `runtime/drivers/z52_png_service.c`."""
    require(len(overrides) > 0, "generate_png_overrides_header called with no overrides")

    lines: list[str] = [
        "/* Auto-generated Slot 43 PNG icon override table (Pure-RO). Do not edit. */",
        "#ifndef Z52_PNG_OVERRIDES_GEN_H",
        "#define Z52_PNG_OVERRIDES_GEN_H",
        "",
        '#include "z52_png_service.h"',
        "",
    ]

    seen_fns: set[str] = set()
    for ovr in overrides:
        if ovr.select_fn not in seen_fns:
            seen_fns.add(ovr.select_fn)
            lines.append(
                f"extern void {ovr.select_fn}(const z52_png_select_req_t *req, z52_png_select_res_t *res);"
            )
    lines.append("")

    # Emit inline u16 ID arrays for any custom multi-ID groups
    for ovr in overrides:
        if ovr.match_kind == "u16_inline_lists":
            if ovr.solid_ids:
                vals = ", ".join(f"{v}u" for v in ovr.solid_ids)
                lines.append(
                    f"static const uint16_t k_z52_png_grp_{ovr.group_index}_solid[{len(ovr.solid_ids)}] = {{ {vals} }};"
                )
            if ovr.outline_ids:
                vals = ", ".join(f"{v}u" for v in ovr.outline_ids)
                lines.append(
                    f"static const uint16_t k_z52_png_grp_{ovr.group_index}_outline[{len(ovr.outline_ids)}] = {{ {vals} }};"
                )
    if any(ovr.match_kind == "u16_inline_lists" for ovr in overrides):
        lines.append("")

    lines.append(f"#define Z52_PNG_OVERRIDE_COUNT {len(overrides)}u")
    lines.append("")
    lines.append("static const z52_png_override_desc_t k_z52_png_overrides[Z52_PNG_OVERRIDE_COUNT] = {")
    for ovr in overrides:
        if ovr.match_kind == "exact_pair":
            sol_expr = ovr.solid_macro if ovr.solid_macro else (
                f"{ovr.solid_id}u" if ovr.solid_id is not None else "Z52_PNG_ICON_NONE"
            )
            out_expr = ovr.outline_macro if ovr.outline_macro else (
                f"{ovr.outline_id}u" if ovr.outline_id is not None else "Z52_PNG_ICON_NONE"
            )
            lines.append(
                f"    {{ /* [{ovr.group_index}] {ovr.feature}:{ovr.icon_group} */ "
                f"{ovr.group_index}u, Z52_PNG_MATCH_EXACT_PAIR, {sol_expr}, {out_expr}, "
                f"(const uint16_t *)0, (const uint16_t *)0, 0u, 0u, {ovr.select_fn} }},"
            )
        elif ovr.match_kind == "u16_table_pair":
            assert ovr.solid_tbl_va is not None and ovr.outline_tbl_va is not None
            sol_ptr = (
                f"Z52_PNG_TBL_PTR({ovr.solid_tbl_macro})"
                if ovr.solid_tbl_macro
                else f"Z52_PNG_TBL_PTR({ovr.solid_tbl_va:#x}ULL)"
            )
            out_ptr = (
                f"Z52_PNG_TBL_PTR({ovr.outline_tbl_macro})"
                if ovr.outline_tbl_macro
                else f"Z52_PNG_TBL_PTR({ovr.outline_tbl_va:#x}ULL)"
            )
            cnt_expr = ovr.count_macro if ovr.count_macro else f"{ovr.count}u"
            lines.append(
                f"    {{ /* [{ovr.group_index}] {ovr.feature}:{ovr.icon_group} */ "
                f"{ovr.group_index}u, Z52_PNG_MATCH_U16_TABLES, Z52_PNG_ICON_NONE, Z52_PNG_ICON_NONE, "
                f"{sol_ptr}, {out_ptr}, {cnt_expr}, {cnt_expr}, {ovr.select_fn} }},"
            )
        else:
            sol_ptr = f"k_z52_png_grp_{ovr.group_index}_solid" if ovr.solid_ids else "(const uint16_t *)0"
            out_ptr = f"k_z52_png_grp_{ovr.group_index}_outline" if ovr.outline_ids else "(const uint16_t *)0"
            lines.append(
                f"    {{ /* [{ovr.group_index}] {ovr.feature}:{ovr.icon_group} */ "
                f"{ovr.group_index}u, Z52_PNG_MATCH_U16_TABLES, Z52_PNG_ICON_NONE, Z52_PNG_ICON_NONE, "
                f"{sol_ptr}, {out_ptr}, {len(ovr.solid_ids)}u, {len(ovr.outline_ids)}u, {ovr.select_fn} }},"
            )
    lines.append("};")
    lines.append("")
    lines.append("#endif /* Z52_PNG_OVERRIDES_GEN_H */")

    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [ovr.to_manifest_dict() for ovr in overrides]

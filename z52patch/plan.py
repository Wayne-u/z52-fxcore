"""Layer 2: Lightweight read-only BuildPlan shared by static and dynamic builders.

Pipeline order:
    resolve features -> validate target/profile/capabilities -> allocate resources -> freeze plan

Generators consume pre-allocated RAM slots, text slots, menus, PNG overrides, and hooks
directly from the frozen ``BuildPlan`` without re-allocating or reordering.
"""
from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .hooks import HookSpec
from .image import Image, ROOT
from .lv_gen import ResolvedLvRequest, collect_and_validate_lv_pipeline
from .menu_gen import PageSpec, TextSlotAllocator, allocate_menu_items
from .png_gen import (
    PNG_SERVICE_RAM_ALIGN,
    PNG_SERVICE_RAM_BYTES,
    ResolvedPngOverride,
    assert_no_direct_png_hooks,
    collect_png_overrides,
    png_service_hooks,
)
from .settings_gen import (
    CARD_CFG_RAM_ALIGN,
    CARD_CFG_RAM_BYTES,
    ResolvedSetting,
    collect_and_validate_settings,
)
from .target import TargetProfile, load_target
from .manifest import ValidatedLoaderManifest
from .slots import (
    DEFAULT_PROFILE,
    RESIDENT_LOADER_SOURCES,
    VALID_PROFILES,
    LoaderSlotSpec,
    loader_capabilities_for_profile,
    loader_capability_names,
    parse_loader_slots,
    resolve_hook_specs_to_slots,
)

if TYPE_CHECKING:
    from .builder import Feature

VALID_BUILD_MODES: tuple[str, ...] = ("static", "dynamic")
RUNTIME_DIR = ROOT / "runtime"
RUNTIME_SERVICES_DIR = RUNTIME_DIR / "services"
RUNTIME_DRIVERS_DIR = RUNTIME_DIR / "drivers"
RUNTIME_UI_DIR = RUNTIME_DIR / "ui"


def _rel_path_str(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return str(p)


def _call_with_optional_target(fn: object, target: TargetProfile) -> object:
    sig = inspect.signature(fn)  # type: ignore[arg-type]
    pos_params = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(pos_params) >= 1:
        return fn(target)  # type: ignore[operator]
    return fn()  # type: ignore[operator]


@dataclass(frozen=True)
class PlannedFeature:
    name: str
    domain: str
    status: str  # "linked" | "resident_provided" | "static_only" | "degraded"
    reason: str
    debug_only: bool
    static_only: bool
    ram_bytes: int
    degraded_capabilities: tuple[str, ...] = ()

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "name": self.name,
            "domain": self.domain,
            "status": self.status,
            "reason": self.reason,
            "debug_only": self.debug_only,
            "static_only": self.static_only,
            "ram_bytes": self.ram_bytes,
        }
        if self.degraded_capabilities:
            d["degraded_capabilities"] = list(self.degraded_capabilities)
        return d


@dataclass(frozen=True)
class PlannedSource:
    path: Path
    owner: str
    status: str  # "linked" | "resident_provided" | "excluded"
    reason: str

    def to_manifest_dict(self) -> dict[str, object]:
        return {
            "path": _rel_path_str(self.path),
            "owner": self.owner,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class PlannedTick:
    feature: str
    fn: str

    def to_manifest_dict(self) -> dict[str, object]:
        return {"feature": self.feature, "fn": self.fn}


@dataclass(frozen=True)
class PlannedInit:
    feature: str
    fn: str

    def to_manifest_dict(self) -> dict[str, object]:
        return {"feature": self.feature, "fn": self.fn}


@dataclass(frozen=True)
class PlannedHook:
    feature: str
    spec: HookSpec
    modes: tuple[str, ...] = ("static", "dynamic")

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "feature": self.feature,
            "target_va": hex(self.spec.target_va),
            "orig_callee": hex(self.spec.orig_callee),
            "fn": self.spec.fn,
            "stage": self.spec.stage,
            "priority": self.spec.priority,
            "kind": self.spec.kind,
            "modes": list(self.modes),
        }
        if self.spec.purpose:
            d["purpose"] = self.spec.purpose
        return d


@dataclass(frozen=True)
class PlannedMenuItem:
    feature: str
    spec: PageSpec
    index: int
    capacity: int
    target: str
    sub_domain: str
    parent_item_id: int
    opt_item_base: int
    label_slot: int
    value_slot: int
    reused_stock_row: int | None

    def to_allocated_dict(self) -> dict[str, object]:
        pspec = self.spec
        return {
            "index": self.index,
            "feature": self.feature,
            "capacity": self.capacity,
            "id": pspec.id,
            "title": pspec.title.en,
            "title_zh": pspec.title.zh,
            "kind": pspec.widget_kind,
            "category": pspec.category,
            "target": self.target,
            "sub_domain": self.sub_domain,
            "after_stock_row": pspec.after_stock_row,
            "reused_stock_row": self.reused_stock_row,
            "parent_item_id": self.parent_item_id,
            "opt_item_base": self.opt_item_base,
            "label_slot": self.label_slot,
            "value_slot": self.value_slot,
            "on_parent_refresh_fn": pspec.on_parent_refresh_fn,
        }

    def to_manifest_dict(self) -> dict[str, object]:
        pspec = self.spec
        return {
            "index": self.index,
            "feature": self.feature,
            "id": pspec.id,
            "title": pspec.title.en,
            "title_zh": pspec.title.zh,
            "kind": pspec.widget_kind,
            "target": self.target,
            "sub_domain": self.sub_domain,
            "parent_item_id": self.parent_item_id,
            "opt_item_base": self.opt_item_base,
            "label_slot": self.label_slot,
            "value_slot": self.value_slot,
            "reused_stock_row": self.reused_stock_row,
        }


@dataclass(frozen=True)
class PlannedRamSlot:
    owner: str
    va: int
    offset: int
    size: int
    align: int
    arena: str  # "primary" | "ext"

    def to_slot_dict(self) -> dict[str, object]:
        return {
            "owner": self.owner,
            "va": self.va,
            "va_hex": hex(self.va),
            "offset": self.offset,
            "size": self.size,
            "align": self.align,
            "arena": self.arena,
        }


@dataclass(frozen=True)
class PlannedTextSlot:
    owner: str
    feature: str
    start: int
    count: int
    pool: str  # "item" | "leaf"

    def to_manifest_dict(self) -> dict[str, object]:
        return {
            "owner": self.owner,
            "feature": self.feature,
            "start": self.start,
            "end": self.start + self.count - 1,
            "count": self.count,
            "pool": self.pool,
        }


@dataclass(frozen=True)
class PlanNotice:
    kind: str  # "degraded" | "excluded" | "resident"
    feature: str
    capability: str | None
    reason: str

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "kind": self.kind,
            "feature": self.feature,
            "reason": self.reason,
        }
        if self.capability is not None:
            d["capability"] = self.capability
        return d


@dataclass(frozen=True)
class BuildPlan:
    """Immutable build plan consumed verbatim by both static and dynamic generators."""

    target: TargetProfile
    mode: str
    profile: str
    requested_features: tuple[str, ...]
    resolved_feature_instances: tuple[Feature, ...]
    active_feature_instances: tuple[Feature, ...]
    features: tuple[PlannedFeature, ...]
    sources: tuple[PlannedSource, ...]
    include_dirs: tuple[Path, ...]
    ticks: tuple[PlannedTick, ...]
    init_fns: tuple[PlannedInit, ...]
    hooks: tuple[PlannedHook, ...]
    png_overrides: tuple[ResolvedPngOverride, ...]
    menus: tuple[PlannedMenuItem, ...]
    settings: tuple[ResolvedSetting, ...]
    ram_layout: tuple[PlannedRamSlot, ...]
    text_slots: tuple[PlannedTextSlot, ...]
    degradations: tuple[PlanNotice, ...]
    lv_pipeline: tuple[ResolvedLvRequest, ...] = ()
    dynamic_used_slots: tuple[str, ...] = ()
    dynamic_hook_regs: tuple[tuple[int, int, str], ...] = ()
    ram_primary_used_bytes: int = 0
    ram_ext_used_bytes: int = 0
    ram_patch_ext_used_bytes: int = 0

    @property
    def ram_slots_dict(self) -> dict[str, dict[str, object]]:
        return {slot.owner: slot.to_slot_dict() for slot in self.ram_layout}

    @property
    def linked_sources(self) -> tuple[Path, ...]:
        return tuple(s.path for s in self.sources if s.status == "linked")

    @property
    def menu_specs(self) -> tuple[PageSpec, ...]:
        return tuple(m.spec for m in self.menus)

    @property
    def allocated_menu_dicts(self) -> list[dict[str, object]]:
        return [m.to_allocated_dict() for m in self.menus]

    @property
    def hook_specs(self) -> tuple[HookSpec, ...]:
        return tuple(h.spec for h in self.hooks)

    @property
    def text_slot_map(self) -> dict[str, tuple[int, int]]:
        return {ts.owner: (ts.start, ts.count) for ts in self.text_slots if ts.pool == "item"}

    @property
    def text_slot_item_next(self) -> int:
        return max(
            (ts.start + ts.count for ts in self.text_slots if ts.pool == "item"),
            default=self.target.budgets.text_slot_item_base,
        )

    @property
    def enabled_feature_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.active_feature_instances)

    def to_manifest_dict(self) -> dict[str, object]:
        return {
            "target": self.target.to_manifest_dict(),
            "mode": self.mode,
            "profile": self.profile,
            "features": [f.to_manifest_dict() for f in self.features],
            "sources": [s.to_manifest_dict() for s in self.sources],
            "ticks": [t.to_manifest_dict() for t in self.ticks],
            "init_fns": [i.to_manifest_dict() for i in self.init_fns],
            "hooks": [h.to_manifest_dict() for h in self.hooks],
            "png_overrides": [p.to_manifest_dict() for p in self.png_overrides],
            "menus": [m.to_manifest_dict() for m in self.menus],
            "settings": [s.to_manifest_dict() for s in self.settings],
            "lv_pipeline": [r.to_manifest_dict() for r in self.lv_pipeline],
            "ram_layout": [r.to_slot_dict() for r in self.ram_layout],
            "ram_primary_used_bytes": self.ram_primary_used_bytes,
            "ram_ext_used_bytes": self.ram_ext_used_bytes,
            "ram_patch_ext_used_bytes": self.ram_patch_ext_used_bytes,
            "text_slots": [ts.to_manifest_dict() for ts in self.text_slots],
            "degradations": [n.to_manifest_dict() for n in self.degradations],
        }


def _normalize_feature_inputs(
    requested: Sequence[str] | Sequence[Feature],
    *,
    registry: Mapping[str, type[Feature]] | None = None,
    feature_order: tuple[str, ...] | None = None,
) -> tuple[tuple[str, ...], list[Feature]]:
    from features import FEATURE_ORDER, resolve_features

    items = list(requested)
    if not items:
        raise ValueError("plan_build requires at least one requested feature")

    if all(isinstance(x, str) for x in items):
        req_names = tuple(str(x) for x in items)
        resolved = resolve_features(
            list(req_names),
            registry=dict(registry) if registry is not None else None,
            feature_order=feature_order,
        )
        return req_names, resolved

    if not all(not isinstance(x, str) for x in items):
        raise ValueError("plan_build requested list cannot mix feature names and Feature instances")

    # Feature instances passed directly (e.g. unit tests with custom/dummy features)
    feats: list[Feature] = list(items)  # type: ignore[arg-type]
    by_name: dict[str, Feature] = {}
    raw_names: list[str] = []
    for feat in feats:
        fname = str(getattr(feat, "name", "")).strip()
        if not fname:
            raise ValueError(f"Feature instance {feat!r} has empty name")
        raw_names.append(fname)
        if fname in by_name:
            if type(by_name[fname]) is not type(feat):
                raise ValueError(f"Conflicting Feature instances with duplicate name '{fname}'")
            continue
        by_name[fname] = feat

    order = feature_order if feature_order is not None else FEATURE_ORDER
    order_rank = {n: i for i, n in enumerate(order)}

    # Enforce declared conflicts symmetrically
    for fname, feat in by_name.items():
        for conflict in getattr(feat, "conflicts", ()):
            if conflict in by_name:
                raise ValueError(f"Conflicting features selected: '{fname}' conflicts with '{conflict}'")

    # If all passed feature names exist in canonical order, normalize deterministically
    if all(n in order_rank for n in by_name):
        ordered_names = sorted(by_name.keys(), key=lambda n: order_rank[n])
        return tuple(raw_names), [by_name[n] for n in ordered_names]

    # Otherwise canonicalize known features by rank, and custom unregistered ones by name
    indexed = list(by_name.items())
    indexed.sort(key=lambda kv: (0, order_rank[kv[0]]) if kv[0] in order_rank else (1, kv[0]))
    return tuple(raw_names), [feat for _n, feat in indexed]


def _stage_validate_features(
    resolved: Sequence[Feature],
    *,
    mode: str,
    profile: str,
    target: TargetProfile,
    loader_manifest: ValidatedLoaderManifest | None,
) -> tuple[
    list[PlannedFeature],
    list[PlanNotice],
    list[Feature],
    list[Feature],
    set[Path],
]:
    """Stage 1-2: Gate profile/manifest/capabilities and classify features by mode."""
    if profile == "release":
        dbg_feats = [f.name for f in resolved if getattr(f, "debug_only", False)]
        if dbg_feats:
            raise ValueError(f"Release build rejects debug_only feature(s): {', '.join(dbg_feats)}")

    if mode == "dynamic" and loader_manifest is not None:
        if profile == "release" and loader_manifest.profile != "release":
            raise ValueError(
                f"Release build refuses non-release Loader manifest (profile={loader_manifest.profile!r})"
            )
        if loader_manifest.target != target.id:
            raise ValueError(
                f"Loader manifest target '{loader_manifest.target}' does not match target '{target.id}'"
            )

    available_caps: set[str] = set(target.capabilities)
    if profile == "debug":
        available_caps.add("debug_profile")
    if mode == "dynamic":
        if loader_manifest is not None:
            available_caps.update(loader_capability_names(loader_manifest.capabilities))
        else:
            available_caps.update(loader_capability_names(loader_capabilities_for_profile(profile)))

    planned_features: list[PlannedFeature] = []
    notices: list[PlanNotice] = []
    active_for_hooks_png: list[Feature] = []
    active_instances: list[Feature] = []
    resident_paths = {p.resolve() for p in RESIDENT_LOADER_SOURCES}

    for feat in resolved:
        is_static_only = bool(getattr(feat, "static_only", False))
        is_debug_only = bool(getattr(feat, "debug_only", False))
        supp_targets = tuple(getattr(feat, "supported_targets", ()))
        req_caps = tuple(getattr(feat, "required_capabilities", ()))
        opt_caps = tuple(getattr(feat, "optional_capabilities", ()))

        if mode == "dynamic" and is_static_only:
            reason = (
                f"Static-only feature '{feat.name}' (flash/ROM-only edits) cannot be applied "
                "via dynamic WL.PATCH; skipped in dynamic mode"
            )
            planned_features.append(
                PlannedFeature(
                    name=feat.name,
                    domain=feat.domain,
                    status="static_only",
                    reason=reason,
                    debug_only=is_debug_only,
                    static_only=True,
                    ram_bytes=feat.ram_bytes,
                )
            )
            notices.append(PlanNotice(kind="excluded", feature=feat.name, capability=None, reason=reason))
            continue

        if supp_targets and target.id not in supp_targets:
            raise ValueError(
                f"Feature '{feat.name}' does not support target '{target.id}' "
                f"(supported targets: {', '.join(supp_targets)})"
            )

        for cap in req_caps:
            if cap not in available_caps:
                loader_note = (
                    f", loader_profile={loader_manifest.profile}"
                    if (mode == "dynamic" and loader_manifest is not None)
                    else ""
                )
                raise ValueError(
                    f"Feature '{feat.name}' on target '{target.id}' (mode={mode}, profile={profile}"
                    f"{loader_note}) requires missing capability '{cap}'"
                )

        degraded_caps: list[str] = []
        for cap, sub_reason in opt_caps:
            if cap not in available_caps:
                degraded_caps.append(cap)
                notices.append(
                    PlanNotice(
                        kind="degraded",
                        feature=feat.name,
                        capability=cap,
                        reason=sub_reason,
                    )
                )

        active_for_hooks_png.append(feat)

        if mode == "static":
            active_instances.append(feat)
            status = "degraded" if degraded_caps else "linked"
            reason = (
                f"Degraded optional capability ({', '.join(degraded_caps)})"
                if degraded_caps
                else "Linked into static firmware image"
            )
        else:
            feat_res_srcs = [s for s in feat.c_sources if s.resolve() in resident_paths]
            feat_patch_srcs = [s for s in feat.c_sources if s.resolve() not in resident_paths]
            if bool(getattr(feat, "resident_core", False)):
                status = "degraded" if degraded_caps else "resident_provided"
                reason = (
                    "Core runtime provided by resident Loader v3; patch-side LV pipeline "
                    "(z52_lv_pipe.c), RAM cache, and hooks remain linked in WL.PATCH"
                )
                notices.append(
                    PlanNotice(kind="resident", feature=feat.name, capability=None, reason=reason)
                )
            else:
                if feat.c_sources:
                    active_instances.append(feat)
                if degraded_caps:
                    status = "degraded"
                    reason = f"Degraded optional capability ({', '.join(degraded_caps)})"
                elif feat_patch_srcs:
                    status = "linked"
                    reason = "Linked into dynamic WL.PATCH"
                elif feat_res_srcs:
                    status = "resident_provided"
                    reason = "Provided by resident Loader v3"
                else:
                    status = "static_only"
                    reason = "No dynamic C sources to link into WL.PATCH"

        planned_features.append(
            PlannedFeature(
                name=feat.name,
                domain=feat.domain,
                status=status,
                reason=reason,
                debug_only=is_debug_only,
                static_only=is_static_only,
                ram_bytes=feat.ram_bytes,
                degraded_capabilities=tuple(degraded_caps),
            )
        )

    if mode == "dynamic" and not active_instances:
        raise ValueError("No dynamic C features selected for WL.PATCH.")
    return planned_features, notices, active_for_hooks_png, active_instances, resident_paths


def _stage_collect_bindings(
    requested: Sequence[str] | Sequence[Feature],
    resolved: Sequence[Feature],
    active_for_hooks_png: Sequence[Feature],
    active_instances: Sequence[Feature],
    *,
    mode: str,
    profile: str,
    target: TargetProfile,
    img: Image | None,
    loader_manifest: ValidatedLoaderManifest | None,
    registry: Mapping[str, type[Feature]] | None,
) -> tuple[
    tuple[ResolvedPngOverride, ...],
    tuple[ResolvedLvRequest, ...],
    tuple[ResolvedSetting, ...],
    list[PlannedHook],
    list[PlannedTick],
    list[PlannedInit],
    tuple[str, ...],
    tuple[tuple[int, int, str], ...],
]:
    """Stage 2: Resolve PNG overrides, LV arbitration, global settings, hooks, ticks, and logical slots."""
    resolved_png = tuple(collect_png_overrides(active_for_hooks_png, img=img, target=target))
    resolved_lv_pipeline = collect_and_validate_lv_pipeline(active_for_hooks_png)

    if registry is not None:
        all_reg_instances: list[Feature] = [cls() for cls in registry.values()]
    elif all(isinstance(x, str) for x in requested):
        from features import ALL_FEATURES

        all_reg_instances = [cls() for cls in ALL_FEATURES]
    else:
        all_reg_instances = list(resolved)

    resolved_settings = collect_and_validate_settings(
        active_for_hooks_png,
        all_features=all_reg_instances,
        target=target,
    )

    planned_hooks: list[PlannedHook] = []
    for feat in active_for_hooks_png:
        feat_hooks = list(_call_with_optional_target(feat.hooks, target))  # type: ignore[arg-type]
        assert_no_direct_png_hooks(feat_hooks, target=target)
        for hs in feat_hooks:
            planned_hooks.append(PlannedHook(feature=feat.name, spec=hs))

    if resolved_png:
        for hs in png_service_hooks(resolved_overrides=resolved_png, target=target):
            planned_hooks.append(PlannedHook(feature="png_service", spec=hs))

    planned_ticks: list[PlannedTick] = []
    planned_inits: list[PlannedInit] = []
    for feat in active_instances:
        if feat.tick_fn:
            planned_ticks.append(PlannedTick(feature=feat.name, fn=feat.tick_fn))
        if feat.patch_init_fn:
            planned_inits.append(PlannedInit(feature=feat.name, fn=feat.patch_init_fn))

    if mode == "dynamic" and len(planned_ticks) > target.budgets.loader_max_ticks:
        shortfall = len(planned_ticks) - target.budgets.loader_max_ticks
        tick_owners = ", ".join(f"{t.feature}:{t.fn}" for t in planned_ticks)
        raise ValueError(
            f"Loader tick budget exhausted on target '{target.id}': need {len(planned_ticks)} ticks "
            f"(max {target.budgets.loader_max_ticks}, shortfall {shortfall}; requesters: {tick_owners})"
        )

    dynamic_used_slots: tuple[str, ...] = ()
    dynamic_hook_regs: tuple[tuple[int, int, str], ...] = ()
    if mode == "dynamic":
        active_slots: tuple[LoaderSlotSpec, ...] | None = None
        if loader_manifest is not None:
            active_slots = loader_manifest.slots
        elif target.loader_slot_defs:
            active_slots = parse_loader_slots(
                target.loader_slot_defs,
                fw_hooks=target.fw_hooks,
                fw_funcs=target.fw_funcs,
                profile=profile,
            )
        if active_slots is not None and planned_hooks:
            used_l, regs_l = resolve_hook_specs_to_slots(
                [h.spec for h in planned_hooks],
                slots=active_slots,
            )
            dynamic_used_slots = tuple(used_l)
            dynamic_hook_regs = tuple(regs_l)
            if len(dynamic_used_slots) > target.budgets.loader_max_slots:
                shortfall = len(dynamic_used_slots) - target.budgets.loader_max_slots
                raise ValueError(
                    f"Loader slot budget exhausted on target '{target.id}': need {len(dynamic_used_slots)} slots "
                    f"(max {target.budgets.loader_max_slots}, shortfall {shortfall})"
                )

    return (
        resolved_png,
        resolved_lv_pipeline,
        resolved_settings,
        planned_hooks,
        planned_ticks,
        planned_inits,
        dynamic_used_slots,
        dynamic_hook_regs,
    )


def _stage_allocate_resources(
    active_for_hooks_png: Sequence[Feature],
    active_instances: Sequence[Feature],
    *,
    mode: str,
    target: TargetProfile,
    allow_ext_ram: bool,
    has_png: bool,
    has_card_settings: bool,
) -> tuple[
    list[PlannedRamSlot],
    tuple[int, int, int],
    list[PlannedMenuItem],
    list[PlannedTextSlot],
]:
    """Stage 3: Deterministically allocate RAM arenas, menus, and text slots ONCE."""
    from .builder import RamAllocator

    ram = RamAllocator.from_target(
        target,
        allow_ext=allow_ext_ram,
        allow_patch_ext=(mode == "dynamic" and allow_ext_ram),
    )
    ram_slots_ordered: list[PlannedRamSlot] = []

    def _reserve_ram(owner: str, size: int, align: int) -> None:
        ram.reserve(owner, size, align=align)
        info = ram.slots[owner]
        ram_slots_ordered.append(
            PlannedRamSlot(
                owner=owner,
                va=int(info["va"]),
                offset=int(info["offset"]),
                size=int(info["size"]),
                align=align,
                arena=str(info["arena"]),
            )
        )

    for feat in active_for_hooks_png:
        if feat.ram_bytes > 0:
            _reserve_ram(feat.name, feat.ram_bytes, feat.ram_align)
    if has_png:
        _reserve_ram("png_service", PNG_SERVICE_RAM_BYTES, PNG_SERVICE_RAM_ALIGN)
    if has_card_settings:
        _reserve_ram("card_cfg", CARD_CFG_RAM_BYTES, CARD_CFG_RAM_ALIGN)

    menu_pairs: list[tuple[str, PageSpec]] = []
    for feat in active_instances:
        for spec in _call_with_optional_target(feat.menu_items, target):  # type: ignore[arg-type]
            menu_pairs.append((feat.name, spec))

    text_alloc = TextSlotAllocator.from_target(target)
    planned_menus: list[PlannedMenuItem] = []
    planned_text_slots: list[PlannedTextSlot] = []

    if menu_pairs:
        specs_only = [sp for _owner, sp in menu_pairs]
        owners_only = [owner for owner, _sp in menu_pairs]
        allocated_menus = allocate_menu_items(
            specs_only,
            slot_allocator=text_alloc,
            target=target,
            feature_owners=owners_only,
        )
        for (owner, spec), alloc in zip(menu_pairs, allocated_menus):
            planned_menus.append(
                PlannedMenuItem(
                    feature=owner,
                    spec=spec,
                    index=int(alloc["index"]),
                    capacity=int(alloc["capacity"]),
                    target=str(alloc["target"]),
                    sub_domain=str(alloc["sub_domain"]),
                    parent_item_id=int(alloc["parent_item_id"]),
                    opt_item_base=int(alloc["opt_item_base"]),
                    label_slot=int(alloc["label_slot"]),
                    value_slot=int(alloc["value_slot"]),
                    reused_stock_row=alloc["reused_stock_row"],
                )
            )
            planned_text_slots.append(
                PlannedTextSlot(
                    owner=f"menu:{spec.id}",
                    feature=owner,
                    start=int(alloc["label_slot"]),
                    count=2,
                    pool="item",
                )
            )
        sub_title = target.budgets.text_slot_sub_title
        list_cap = target.budgets.menu_list_capacity
        leaf_alloc = TextSlotAllocator(sub_title - list_cap - 1, sub_title - 1)
        sub_start = leaf_alloc.reserve("menu:subtitle", 1)
        scroll_start = leaf_alloc.reserve("menu:scroll", list_cap)
        planned_text_slots.append(
            PlannedTextSlot(owner="menu:subtitle", feature="menu_kit", start=sub_start, count=1, pool="leaf")
        )
        planned_text_slots.append(
            PlannedTextSlot(owner="menu:scroll", feature="menu_kit", start=scroll_start, count=list_cap, pool="leaf")
        )

    seen_item_text_owners: set[str] = {ts.owner for ts in planned_text_slots if ts.pool == "item"}
    for feat in active_instances:
        req_fn = getattr(feat, "text_slot_requests", None)
        if req_fn is None:
            continue
        for slot_owner, slot_count in req_fn():
            owner_key = str(slot_owner).strip()
            count_val = int(slot_count)
            if not owner_key:
                raise ValueError(f"Feature '{feat.name}' declared empty text slot owner name")
            if count_val <= 0:
                raise ValueError(
                    f"Feature '{feat.name}' text slot request '{owner_key}' must be positive (got {count_val})"
                )
            if owner_key in seen_item_text_owners:
                raise ValueError(
                    f"Duplicate item text slot owner '{owner_key}' requested by feature '{feat.name}'"
                )
            seen_item_text_owners.add(owner_key)
            start_slot = text_alloc.reserve(f"{feat.name}:{owner_key}", count_val)
            planned_text_slots.append(
                PlannedTextSlot(
                    owner=owner_key,
                    feature=feat.name,
                    start=start_slot,
                    count=count_val,
                    pool="item",
                )
            )

    ram_usage = (ram.used_bytes, ram.ext_used_bytes, ram.patch_ext_used_bytes)
    return ram_slots_ordered, ram_usage, planned_menus, planned_text_slots


def _stage_collect_sources(
    resolved: Sequence[Feature],
    resident_paths: set[Path],
    planned_menus: Sequence[PlannedMenuItem],
    *,
    mode: str,
    has_png: bool,
    has_settings: bool,
    has_card_settings: bool,
) -> tuple[list[PlannedSource], list[Path]]:
    """Stage 4: Collect linked/resident/excluded C sources and deduplicated include dirs."""
    planned_sources: list[PlannedSource] = []
    seen_linked_src: set[Path] = set()
    seen_resident_src: set[Path] = set()
    inc_dirs: list[Path] = []
    seen_inc_dirs: set[Path] = set()

    def _add_inc(p: Path) -> None:
        rp = p.resolve()
        if rp not in seen_inc_dirs:
            seen_inc_dirs.add(rp)
            inc_dirs.append(p)

    def _add_linked(p: Path, owner: str, reason: str) -> None:
        rp = p.resolve()
        if rp not in seen_linked_src:
            seen_linked_src.add(rp)
            planned_sources.append(PlannedSource(path=p, owner=owner, status="linked", reason=reason))

    def _link_menu_ui_sources(target_label: str) -> None:
        widgets_dir = RUNTIME_UI_DIR / "widgets"
        used_kinds = {m.spec.widget_kind for m in planned_menus}
        _add_linked(RUNTIME_UI_DIR / "z52_view_stack.c", "view_stack", f"Linked into {target_label} for 8-layer ViewStack")
        _add_linked(RUNTIME_UI_DIR / "z52_widgets.c", "widgets", f"Linked into {target_label} for widget snapshot dispatch")
        _add_linked(widgets_dir / "confirm.c", "widget_confirm", f"Linked into {target_label} for native 0x021 confirm dialog")
        if "choice" in used_kinds:
            _add_linked(widgets_dir / "choice.c", "widget_choice", f"Linked into {target_label} for Choice widgets")
        if "panel" in used_kinds or "toggle" in used_kinds:
            _add_linked(widgets_dir / "panel.c", "widget_panel", f"Linked into {target_label} for Panel/Toggle widgets")
        if "list" in used_kinds:
            _add_linked(widgets_dir / "list.c", "widget_list", f"Linked into {target_label} for List widgets")
        if "asset_manager" in used_kinds:
            _add_linked(widgets_dir / "file_picker.c", "widget_file_picker", f"Linked into {target_label} for reusable SD FilePicker")
            _add_linked(widgets_dir / "asset_mgr.c", "widget_asset_mgr", f"Linked into {target_label} for Asset Manager orchestrator")
        has_bars = any(
            m.spec.widget_kind in ("panel", "toggle") or bool(getattr(m.spec.widget, "row_bars", ()))
            for m in planned_menus
        )
        _add_linked(RUNTIME_SERVICES_DIR / "z52_str.c", "str_service", f"Linked into {target_label} for UTF-8 string/name helpers")
        _add_linked(RUNTIME_UI_DIR / "z52_ui_kit.c", "ui_kit", f"Linked into {target_label} for UTF-8 UI helpers")
        if has_bars:
            _add_linked(RUNTIME_UI_DIR / "z52_ui_bars.c", "ui_bars", f"Linked into {target_label} for native Slot 43 adaptive row bar PNGs")
        _add_linked(RUNTIME_UI_DIR / "z52_menu_kit.c", "menu_kit", f"Linked into {target_label} for declarative menus")
        _add_inc(RUNTIME_UI_DIR)

    if mode == "dynamic":
        if planned_menus:
            _link_menu_ui_sources("WL.PATCH")
        if has_png:
            _add_linked(
                RUNTIME_DRIVERS_DIR / "z52_png_service.c",
                "png_service",
                "Linked into WL.PATCH for common Slot 43 PNG service",
            )
        if has_settings:
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_settings.c",
                "settings",
                "Linked into WL.PATCH for typed settings descriptor table & helpers",
            )
        if has_card_settings:
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_crc32.c",
                "crc32",
                "Linked into WL.PATCH for streaming IEEE 802.3 CRC32",
            )
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_card_cfg.c",
                "card_cfg",
                "Linked into WL.PATCH for dual-copy on-card configuration service",
            )
        for feat in resolved:
            if getattr(feat, "static_only", False):
                for src in feat.c_sources:
                    planned_sources.append(
                        PlannedSource(
                            path=src,
                            owner=feat.name,
                            status="excluded",
                            reason="Static-only feature excluded from dynamic WL.PATCH",
                        )
                    )
                continue
            for src in feat.c_sources:
                rsrc = src.resolve()
                if rsrc in resident_paths:
                    if rsrc not in seen_resident_src:
                        seen_resident_src.add(rsrc)
                        planned_sources.append(
                            PlannedSource(
                                path=src,
                                owner=feat.name,
                                status="resident_provided",
                                reason="Provided by resident Loader v3",
                            )
                        )
                else:
                    _add_linked(src, feat.name, "Linked into WL.PATCH")
            for inc in feat.include_dirs:
                _add_inc(inc)
    else:
        for feat in resolved:
            for src in feat.c_sources:
                _add_linked(src, feat.name, "Linked into static firmware image")
            for inc in feat.include_dirs:
                _add_inc(inc)
        if has_png:
            _add_linked(
                RUNTIME_DRIVERS_DIR / "z52_png_service.c",
                "png_service",
                "Linked into static image for common Slot 43 PNG service",
            )
        if has_settings:
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_settings.c",
                "settings",
                "Linked into static image for typed settings descriptor table & helpers",
            )
        if has_card_settings:
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_crc32.c",
                "crc32",
                "Linked into static image for streaming IEEE 802.3 CRC32",
            )
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_card_cfg.c",
                "card_cfg",
                "Linked into static image for dual-copy on-card configuration service",
            )
        if planned_menus:
            _add_linked(
                RUNTIME_SERVICES_DIR / "z52_fs.c",
                "fs",
                "Linked into static image for menu UI / AssetManager FS queries",
            )
            _link_menu_ui_sources("static image")

    return planned_sources, inc_dirs


def plan_build(
    requested: Sequence[str] | Sequence[Feature],
    *,
    mode: str,
    profile: str = DEFAULT_PROFILE,
    target: TargetProfile | None = None,
    img: Image | None = None,
    loader_manifest: ValidatedLoaderManifest | None = None,
    registry: Mapping[str, type[Feature]] | None = None,
    feature_order: tuple[str, ...] | None = None,
    allow_ext_ram: bool = True,
) -> BuildPlan:
    """Resolve features, validate bindings/profile/capabilities, allocate resources, and freeze BuildPlan."""
    target = target or load_target()
    if mode not in VALID_BUILD_MODES:
        raise ValueError(f"Unsupported build mode: {mode!r} (expected {VALID_BUILD_MODES})")
    if profile not in VALID_PROFILES:
        raise ValueError(f"Unsupported build profile: {profile!r} (expected {VALID_PROFILES})")

    req_names, resolved = _normalize_feature_inputs(
        requested, registry=registry, feature_order=feature_order
    )
    planned_features, notices, active_for_hooks_png, active_instances, resident_paths = (
        _stage_validate_features(
            resolved, mode=mode, profile=profile, target=target, loader_manifest=loader_manifest
        )
    )
    (
        resolved_png,
        resolved_lv_pipeline,
        resolved_settings,
        planned_hooks,
        planned_ticks,
        planned_inits,
        dynamic_used_slots,
        dynamic_hook_regs,
    ) = _stage_collect_bindings(
        requested,
        resolved,
        active_for_hooks_png,
        active_instances,
        mode=mode,
        profile=profile,
        target=target,
        img=img,
        loader_manifest=loader_manifest,
        registry=registry,
    )
    has_card_settings = any(r.spec.storage == "card" for r in resolved_settings)
    ram_slots_ordered, (ram_pri, ram_ext, ram_pext), planned_menus, planned_text_slots = (
        _stage_allocate_resources(
            active_for_hooks_png,
            active_instances,
            mode=mode,
            target=target,
            allow_ext_ram=allow_ext_ram,
            has_png=bool(resolved_png),
            has_card_settings=has_card_settings,
        )
    )
    planned_sources, inc_dirs = _stage_collect_sources(
        resolved,
        resident_paths,
        planned_menus,
        mode=mode,
        has_png=bool(resolved_png),
        has_settings=bool(resolved_settings),
        has_card_settings=has_card_settings,
    )

    return BuildPlan(
        target=target,
        mode=mode,
        profile=profile,
        requested_features=tuple(sorted(set(req_names))),
        resolved_feature_instances=tuple(resolved),
        active_feature_instances=tuple(active_instances),
        features=tuple(planned_features),
        sources=tuple(planned_sources),
        include_dirs=tuple(inc_dirs),
        ticks=tuple(planned_ticks),
        init_fns=tuple(planned_inits),
        hooks=tuple(planned_hooks),
        png_overrides=resolved_png,
        menus=tuple(planned_menus),
        settings=resolved_settings,
        ram_layout=tuple(ram_slots_ordered),
        text_slots=tuple(planned_text_slots),
        degradations=tuple(notices),
        lv_pipeline=resolved_lv_pipeline,
        dynamic_used_slots=dynamic_used_slots,
        dynamic_hook_regs=dynamic_hook_regs,
        ram_primary_used_bytes=ram_pri,
        ram_ext_used_bytes=ram_ext,
        ram_patch_ext_used_bytes=ram_pext,
    )

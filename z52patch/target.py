"""Layer 2: Immutable TargetProfile abstraction and non-flashable mock target builder.

A TargetProfile encapsulates one firmware target's identity, image layout, named
function/hook/data bindings, native menu & PNG icon catalogs, capability set, and
resource budgets. Real targets reference their single Layer-1 source of truth
(e.g. ``firmware/z52_c120/``); simulated targets always set ``flashable=False`` and
are strictly barred from emitting flashable packages or SD patches.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
import functools
import importlib
from pathlib import Path
import re
from types import MappingProxyType, SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .hooks import HookSpec


def _freeze_mapping(src: Mapping) -> Mapping:
    """Recursively freeze dict mappings into read-only MappingProxyType views."""
    out: dict = {}
    for k, v in src.items():
        if isinstance(v, Mapping):
            out[k] = _freeze_mapping(v)
        elif isinstance(v, list):
            out[k] = tuple(v)
        else:
            out[k] = v
    return MappingProxyType(out)


def _unfreeze_mapping(src: Mapping) -> dict:
    """Deep-copy a read-only MappingProxyType back to mutable dicts for mock overrides."""
    out: dict = {}
    for k, v in src.items():
        if isinstance(v, Mapping):
            out[k] = _unfreeze_mapping(v)
        else:
            out[k] = v
    return out


def _clone_namespace(ns: object, overrides: Mapping[str, object] | None = None) -> SimpleNamespace:
    if isinstance(ns, SimpleNamespace):
        data = dict(vars(ns))
    elif isinstance(ns, Mapping):
        data = dict(ns)
    else:
        data = {k: getattr(ns, k) for k in dir(ns) if not k.startswith("_")}
    if overrides:
        data.update(overrides)
    return SimpleNamespace(**data)


@dataclass(frozen=True)
class TargetBudgets:
    """Resource limits and layout constants for one firmware target."""

    cave_code_start: int
    cave_code_limit: int
    cave_copy_end: int
    wl_load_va: int
    wl_code_max: int
    wl_data_va: int
    wl_data_max: int
    wl_data_safe_limit: int
    state_ram_va: int
    state_ram_size: int
    core_ram_size: int
    feature_ram_limit_va: int
    ext_ram_va: int
    ext_ram_size: int
    ext_ram_limit_va: int
    ui_shared_ram_va: int
    ui_shared_ram_size: int
    isp_mipu_ram_va: int
    disp_va_ram_va: int
    loader_ram_va: int
    lut_pool_va: int
    lut_pool_size: int
    text_slot_sub_title: int
    text_slot_sub_opt_base: int
    text_slot_item_base: int
    text_slot_max: int
    menu_item_id_base: int
    menu_list_capacity: int
    menu_max_options: int
    loader_max_slots: int
    loader_max_ticks: int
    patch_ext_ram_code_va: int = 0
    patch_ext_ram_va: int = 0
    patch_ext_ram_size: int = 0
    patch_ext_ram_limit_va: int = 0
    sd_staging_ram_va: int = 0
    sd_staging_ram_size: int = 0
    sd_chunk_size: int = 0x40000
    dram_alias_delta: int = 0
    isp_mipu_ram_size: int = 0x1000
    disp_va_ram_size: int = 0x1000
    loader_ram_size: int = 0x1000
    qsd_mailbox_va: int = 0
    qsd_mailbox_size: int = 0
    qsd_vfs_va: int = 0
    rom_text_base: int = 0
    rom_text_limit: int = 0
    dram_base: int = 0
    dram_limit: int = 0
    img_dram_base: int = 0
    img_dram_limit: int = 0
    stock_vbar_va: int = 0
    face2_va: int = 0
    face2_size: int = 0
    panel_guard_va: int = 0

    def __post_init__(self) -> None:
        if self.cave_code_limit < self.cave_code_start:
            raise ValueError(
                f"Invalid cave budget: limit {self.cave_code_limit:#x} < start {self.cave_code_start:#x}"
            )
        if self.feature_ram_limit_va < self.state_ram_va + self.core_ram_size:
            raise ValueError(
                f"Invalid primary feature RAM budget: limit {self.feature_ram_limit_va:#x} "
                f"< arena start {self.state_ram_va + self.core_ram_size:#x}"
            )
        if self.feature_ram_limit_va > self.isp_mipu_ram_va:
            raise ValueError(
                f"Primary feature RAM limit {self.feature_ram_limit_va:#x} encroaches on "
                f"driver RAM base {self.isp_mipu_ram_va:#x}"
            )
        if self.ext_ram_limit_va < self.ext_ram_va:
            raise ValueError(
                f"Invalid extended RAM budget: limit {self.ext_ram_limit_va:#x} < start {self.ext_ram_va:#x}"
            )
        if self.ext_ram_limit_va > self.ui_shared_ram_va:
            raise ValueError(
                f"Extended RAM limit {self.ext_ram_limit_va:#x} encroaches on "
                f"UI shared RAM {self.ui_shared_ram_va:#x}"
            )
        if self.text_slot_max < self.text_slot_item_base - 1:
            raise ValueError(
                f"Invalid text slot budget: max {self.text_slot_max} < base {self.text_slot_item_base}"
            )
        if self.loader_max_slots <= 0 or self.loader_max_ticks <= 0:
            raise ValueError("Loader slot/tick budgets must be positive")
        if self.patch_ext_ram_size > 0:
            if self.patch_ext_ram_limit_va < self.patch_ext_ram_va:
                raise ValueError(
                    f"Invalid patch_ext RAM budget: limit {self.patch_ext_ram_limit_va:#x} < start {self.patch_ext_ram_va:#x}"
                )
            if self.patch_ext_ram_limit_va > self.ext_ram_va:
                raise ValueError(
                    f"patch_ext RAM limit {self.patch_ext_ram_limit_va:#x} encroaches on EXT_RAM_VA {self.ext_ram_va:#x}"
                )
            if self.patch_ext_ram_code_va < self.wl_load_va:
                raise ValueError(
                    f"patch_ext_ram_code_va {self.patch_ext_ram_code_va:#x} < wl_load_va {self.wl_load_va:#x}"
                )

    @property
    def primary_feature_ram_start_va(self) -> int:
        return self.state_ram_va + self.core_ram_size

    @property
    def primary_feature_ram_bytes(self) -> int:
        return self.feature_ram_limit_va - self.primary_feature_ram_start_va

    @property
    def ext_feature_ram_bytes(self) -> int:
        return self.ext_ram_limit_va - self.ext_ram_va

    @property
    def patch_ext_feature_ram_bytes(self) -> int:
        if self.patch_ext_ram_size <= 0:
            return 0
        return self.patch_ext_ram_limit_va - self.patch_ext_ram_va

    @property
    def effective_wl_code_max(self) -> int:
        if self.patch_ext_ram_size > 0 and self.patch_ext_ram_code_va > self.wl_load_va:
            return min(self.wl_code_max, self.patch_ext_ram_code_va - self.wl_load_va)
        return self.wl_code_max

    @property
    def text_slot_item_capacity(self) -> int:
        return max(0, self.text_slot_max - self.text_slot_item_base + 1)

    def to_manifest_dict(self) -> dict[str, object]:
        return {
            "cave_code_start": hex(self.cave_code_start),
            "cave_code_limit": hex(self.cave_code_limit),
            "state_ram_va": hex(self.state_ram_va),
            "state_ram_size": self.state_ram_size,
            "primary_feature_ram_bytes": self.primary_feature_ram_bytes,
            "ext_feature_ram_bytes": self.ext_feature_ram_bytes,
            "patch_ext_feature_ram_bytes": self.patch_ext_feature_ram_bytes,
            "effective_wl_code_max": self.effective_wl_code_max,
            "text_slot_item_base": self.text_slot_item_base,
            "text_slot_max": self.text_slot_max,
            "text_slot_item_capacity": self.text_slot_item_capacity,
            "loader_max_slots": self.loader_max_slots,
            "loader_max_ticks": self.loader_max_ticks,
        }


@dataclass(frozen=True)
class TargetProfile:
    """Single read-only entry point for all target-specific firmware bindings & budgets."""

    id: str
    name: str
    flashable: bool
    firmware_dir: Path | None
    package_json: Path | None
    base_va: int
    data_offset: int
    data_va: int
    data_bytes: int
    main_bytes: int
    main_sha256: str
    loader_boundary_va: int
    fw_funcs: Mapping[str, int]
    fw_hooks: Mapping[str, tuple[object, ...]]
    fw_data: object
    loader_slot_defs: tuple[Mapping[str, object], ...]
    menu_valid_targets: tuple[str, ...]
    menu_target_codes: Mapping[str, str]
    menu_sub_domains: Mapping[str, Mapping[str, object]]
    menu_target_meta: Mapping[str, Mapping[str, object]]
    png_asset_hook_keys: tuple[str, ...]
    png_icon_groups: Mapping[str, Mapping[str, object]]
    capabilities: frozenset[str]
    budgets: TargetBudgets
    snor_words: Mapping[int, Mapping[str, object]] = MappingProxyType({})
    snor_key_layout: Mapping[str, Mapping[str, int]] = MappingProxyType({})
    settings_retired_key_ids: frozenset[int] = frozenset()
    loader_boundary_orig_insn: tuple[int, ...] = ()
    stock_filename: str = ""
    stock_eg_filename: str = ""
    eg_prefix: str = ""
    eg_version: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError(f"TargetProfile.id must be non-empty, got {self.id!r}")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(f"TargetProfile.name must be non-empty, got {self.name!r}")
        if not isinstance(self.flashable, bool):
            raise ValueError("TargetProfile.flashable must be a bool")
        object.__setattr__(self, "fw_funcs", _freeze_mapping(self.fw_funcs))
        object.__setattr__(self, "fw_hooks", _freeze_mapping(self.fw_hooks))
        object.__setattr__(
            self,
            "loader_slot_defs",
            tuple(_freeze_mapping(s) for s in self.loader_slot_defs),
        )
        object.__setattr__(self, "menu_valid_targets", tuple(self.menu_valid_targets))
        object.__setattr__(self, "menu_target_codes", _freeze_mapping(self.menu_target_codes))
        object.__setattr__(self, "menu_sub_domains", _freeze_mapping(self.menu_sub_domains))
        object.__setattr__(self, "menu_target_meta", _freeze_mapping(self.menu_target_meta))
        object.__setattr__(self, "png_asset_hook_keys", tuple(self.png_asset_hook_keys))
        object.__setattr__(self, "png_icon_groups", _freeze_mapping(self.png_icon_groups))
        object.__setattr__(self, "snor_words", _freeze_mapping(self.snor_words))
        object.__setattr__(self, "snor_key_layout", _freeze_mapping(self.snor_key_layout))
        object.__setattr__(self, "settings_retired_key_ids", frozenset(self.settings_retired_key_ids))
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        object.__setattr__(self, "loader_boundary_orig_insn", tuple(int(x) for x in self.loader_boundary_orig_insn))

    def _ctx(self, feature: str | None) -> str:
        if feature:
            return f"Feature '{feature}' on target '{self.id}'"
        return f"Target '{self.id}'"

    def assert_flashable(self, action: str = "emit flashable firmware") -> None:
        if not self.flashable:
            raise ValueError(
                f"Target '{self.id}' ({self.name}) is non-flashable (simulation/mock only); "
                f"refusing to {action}."
            )

    def has_capability(self, cap: str) -> bool:
        return cap in self.capabilities

    def require_capability(self, cap: str, *, feature: str | None = None) -> None:
        if cap not in self.capabilities:
            raise ValueError(f"{self._ctx(feature)} requires missing target capability '{cap}'")

    def require_func(self, key: str, *, feature: str | None = None) -> int:
        if key not in self.fw_funcs:
            raise ValueError(f"{self._ctx(feature)} requires missing firmware function binding '{key}'")
        return int(self.fw_funcs[key])

    def require_hook(self, key: str, *, feature: str | None = None) -> tuple[object, ...]:
        if key not in self.fw_hooks:
            raise ValueError(f"{self._ctx(feature)} requires missing firmware hook binding '{key}'")
        return tuple(self.fw_hooks[key])

    def make_hook(
        self,
        key: str,
        fn: str,
        *,
        stage: str = "before",
        priority: int = 50,
        purpose: str = "",
        feature: str | None = None,
    ) -> HookSpec:
        """Build a HookSpec directly from a named FW_HOOKS entry (bl / b_call / b_tail_regs / b_cond_skip)."""
        from .hooks import HookSpec

        entry = self.require_hook(key, feature=feature)
        n = len(entry)
        if n == 2:
            target_va, orig_callee = int(entry[0]), int(entry[1])  # type: ignore[arg-type]
            kind = "bl"
            skip_va = None
            orig_insn = None
        elif n == 3:
            target_va, orig_callee, kind = int(entry[0]), int(entry[1]), str(entry[2])  # type: ignore[arg-type]
            if kind == "b_cond_skip":
                raise ValueError(
                    f"{self._ctx(feature)} hook '{key}' with kind='b_cond_skip' requires a 5-tuple, got 3"
                )
            skip_va = None
            orig_insn = None
        elif n == 5:
            target_va = int(entry[0])  # type: ignore[arg-type]
            orig_callee = int(entry[1])  # type: ignore[arg-type]
            kind = str(entry[2])
            if kind != "b_cond_skip":
                raise ValueError(
                    f"{self._ctx(feature)} hook '{key}' 5-tuple only supported for kind='b_cond_skip', got {kind!r}"
                )
            skip_va = int(entry[3])  # type: ignore[arg-type]
            orig_insn = int(entry[4])  # type: ignore[arg-type]
        else:
            raise ValueError(
                f"{self._ctx(feature)} hook '{key}' has unsupported tuple length {n} (expected 2, 3, or 5)"
            )
        return HookSpec(
            target_va=target_va,
            orig_callee=orig_callee,
            fn=fn,
            stage=stage,
            priority=priority,
            purpose=purpose,
            kind=kind,
            skip_va=skip_va,
            orig_insn=orig_insn,
        )

    def require_data(self, attr: str, *, feature: str | None = None) -> object:
        if not hasattr(self.fw_data, attr):
            raise ValueError(f"{self._ctx(feature)} requires missing firmware data binding '{attr}'")
        return getattr(self.fw_data, attr)

    def require_menu_target(self, target_key: str, *, feature: str | None = None) -> Mapping[str, object]:
        if target_key not in self.menu_valid_targets or target_key not in self.menu_target_meta:
            raise ValueError(
                f"{self._ctx(feature)} requires missing native menu target '{target_key}' "
                f"(available: {', '.join(self.menu_valid_targets) or 'none'})"
            )
        meta = self.menu_target_meta[target_key]
        sub_dom = str(meta.get("sub_domain", ""))
        if sub_dom not in self.menu_sub_domains:
            raise ValueError(
                f"{self._ctx(feature)} menu target '{target_key}' references missing sub_domain '{sub_dom}'"
            )
        for func_key_field in ("fw_entry_key", "fw_refresh_key"):
            fkey = str(meta.get(func_key_field, ""))
            if not fkey or fkey not in self.fw_funcs:
                raise ValueError(
                    f"{self._ctx(feature)} menu target '{target_key}' requires missing function binding '{fkey}'"
                )
        dom_meta = self.menu_sub_domains[sub_dom]
        dom_entry = str(dom_meta.get("fw_entry_key", ""))
        if not dom_entry or dom_entry not in self.fw_funcs:
            raise ValueError(
                f"{self._ctx(feature)} menu sub_domain '{sub_dom}' requires missing function binding '{dom_entry}'"
            )
        return meta

    def png_asset_hook_sites(self, *, feature: str | None = None) -> tuple[tuple[int, int], ...]:
        if not self.png_asset_hook_keys:
            raise ValueError(f"{self._ctx(feature)} requires PNG asset hook sites, but target defines none")
        sites: list[tuple[int, int]] = []
        for key in self.png_asset_hook_keys:
            entry = self.require_hook(key, feature=feature)
            sites.append((int(entry[0]), int(entry[1])))  # type: ignore[arg-type]
        return tuple(sites)

    def require_png_icon_group(self, group: str, *, feature: str | None = None) -> Mapping[str, object]:
        if group not in self.png_icon_groups:
            raise ValueError(
                f"{self._ctx(feature)} references unknown PNG icon_group '{group}' "
                f"(available: {', '.join(sorted(self.png_icon_groups)) or 'none'})"
            )
        return self.png_icon_groups[group]

    def require_snor_setting_binding(
        self, key: str, *, feature: str | None = None
    ) -> tuple[Mapping[str, object], Mapping[str, int]]:
        if key not in self.snor_key_layout:
            raise ValueError(
                f"{self._ctx(feature)} requires missing SNOR setting binding '{key}' "
                f"(available: {', '.join(sorted(self.snor_key_layout)) or 'none'})"
            )
        slice_meta = self.snor_key_layout[key]
        word_id = int(slice_meta["word"])
        if word_id not in self.snor_words:
            raise ValueError(
                f"{self._ctx(feature)} SNOR setting '{key}' references missing SNOR word {word_id}"
            )
        return self.snor_words[word_id], slice_meta

    def format_layout_table(self) -> str:
        """Format a human-readable summary of this target's memory map."""
        b = self.budgets
        wl_code_sz = b.effective_wl_code_max
        rows = [
            ("Resident Loader Cave", b.cave_code_start, b.wl_load_va, b.wl_load_va - b.cave_code_start, "RX code"),
            ("WL.PATCH Code (capped)", b.wl_load_va, b.wl_load_va + wl_code_sz, wl_code_sz, "RX code (Pure-RO)"),
            ("Patch-Ext Feature RAM", b.patch_ext_ram_va, b.patch_ext_ram_limit_va, b.patch_ext_feature_ram_bytes, "RW DRAM (wl_patch_init zeroed)"),
            ("PTP SD Staging RAM", b.sd_staging_ram_va, b.sd_staging_ram_va + b.sd_staging_ram_size, b.sd_staging_ram_size, "RW DRAM (debug SD I/O buffer)"),
            ("Ext Feature RAM", b.ext_ram_va, b.ext_ram_limit_va, b.ext_feature_ram_bytes, "RW DRAM (early_reset zeroed)"),
            ("UI Shared Session RAM", b.ui_shared_ram_va, b.ui_shared_ram_va + b.ui_shared_ram_size, b.ui_shared_ram_size, "RW DRAM (Layer-2 UI)"),
            ("LUT DRAM Pool", b.lut_pool_va, b.lut_pool_va + b.lut_pool_size, b.lut_pool_size, "RW DRAM (zero-heap LUTs)"),
            ("QSD1/QSD2 Mailbox", b.qsd_mailbox_va, b.qsd_mailbox_va + b.qsd_mailbox_size, b.qsd_mailbox_size, "RW DRAM (QEMU SD staging)"),
            ("Primary Core + Feature", b.state_ram_va, b.feature_ram_limit_va, b.feature_ram_limit_va - b.state_ram_va, "RW DRAM (early_reset zeroed)"),
            ("Drivers + Loader RAM", b.isp_mipu_ram_va, b.state_ram_va + b.state_ram_size, b.state_ram_va + b.state_ram_size - b.isp_mipu_ram_va, "RW DRAM (MIPU/DISP/Loader)"),
        ]
        lines = [
            f"Memory Map SSOT: {self.id} ({self.name})",
            f"{'Region':<26s} {'Start':<14s} {'End':<14s} {'Size':>10s}  Notes",
            "-" * 92,
        ]
        for label, start, end, sz, note in rows:
            sz_str = f"{sz // 1024} KiB" if (sz % 1024) == 0 else f"{sz} B"
            lines.append(f"{label:<26s} {start:#012x}   {end:#012x}   {sz_str:>10s}  {note}")
        return "\n".join(lines)

    def to_manifest_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "flashable": self.flashable,
            "capabilities": sorted(self.capabilities),
            "budgets": self.budgets.to_manifest_dict(),
        }


def make_mock_target_profile(
    base: TargetProfile,
    *,
    id: str = "mock_sim",
    name: str = "Simulated Host Target (NON-FLASHABLE)",
    fw_funcs: Mapping[str, int] | None = None,
    drop_fw_funcs: Iterable[str] = (),
    fw_hooks: Mapping[str, tuple[object, ...]] | None = None,
    drop_fw_hooks: Iterable[str] = (),
    fw_data_overrides: Mapping[str, object] | None = None,
    menu_valid_targets: Iterable[str] | None = None,
    menu_target_codes: Mapping[str, str] | None = None,
    menu_sub_domains: Mapping[str, Mapping[str, object]] | None = None,
    menu_target_meta: Mapping[str, Mapping[str, object]] | None = None,
    png_asset_hook_keys: Iterable[str] | None = None,
    png_icon_groups: Mapping[str, Mapping[str, object]] | None = None,
    snor_words: Mapping[int, Mapping[str, object]] | None = None,
    snor_key_layout: Mapping[str, Mapping[str, int]] | None = None,
    settings_retired_key_ids: Iterable[int] | None = None,
    capabilities: Iterable[str] | None = None,
    drop_capabilities: Iterable[str] = (),
    add_capabilities: Iterable[str] = (),
    loader_slot_defs: Iterable[Mapping[str, object]] | None = None,
    budget_overrides: Mapping[str, int] | None = None,
) -> TargetProfile:
    """Create an in-memory simulated TargetProfile (always ``flashable=False``)."""
    if base.flashable and id == base.id:
        raise ValueError(f"Simulated mock target id cannot reuse flashable target id '{base.id}'")
    funcs = dict(base.fw_funcs)
    for k in drop_fw_funcs:
        funcs.pop(k, None)
    if fw_funcs is not None:
        funcs.update(fw_funcs)

    hooks = dict(base.fw_hooks)
    for k in drop_fw_hooks:
        hooks.pop(k, None)
    if fw_hooks is not None:
        hooks.update(fw_hooks)

    data_ns = _clone_namespace(base.fw_data, fw_data_overrides)

    m_targets = tuple(base.menu_valid_targets if menu_valid_targets is None else menu_valid_targets)
    m_codes = dict(base.menu_target_codes)
    if menu_target_codes is not None:
        m_codes = dict(menu_target_codes)
    m_sub = _unfreeze_mapping(base.menu_sub_domains) if menu_sub_domains is None else _unfreeze_mapping(menu_sub_domains)
    m_meta = _unfreeze_mapping(base.menu_target_meta) if menu_target_meta is None else _unfreeze_mapping(menu_target_meta)

    p_keys = tuple(base.png_asset_hook_keys if png_asset_hook_keys is None else png_asset_hook_keys)
    p_groups = _unfreeze_mapping(base.png_icon_groups) if png_icon_groups is None else _unfreeze_mapping(png_icon_groups)
    s_words = _unfreeze_mapping(base.snor_words) if snor_words is None else _unfreeze_mapping(snor_words)
    s_layout = _unfreeze_mapping(base.snor_key_layout) if snor_key_layout is None else _unfreeze_mapping(snor_key_layout)
    s_retired = frozenset(base.settings_retired_key_ids if settings_retired_key_ids is None else settings_retired_key_ids)

    caps = set(base.capabilities if capabilities is None else capabilities)
    caps.difference_update(drop_capabilities)
    caps.update(add_capabilities)

    slots = tuple(base.loader_slot_defs if loader_slot_defs is None else loader_slot_defs)
    budgets = replace(base.budgets, **(dict(budget_overrides) if budget_overrides else {}))

    return TargetProfile(
        id=id,
        name=name,
        flashable=False,  # Simulated targets are NEVER allowed to emit flashable packages
        firmware_dir=None,
        package_json=None,
        base_va=base.base_va,
        data_offset=base.data_offset,
        data_va=base.data_va,
        data_bytes=base.data_bytes,
        main_bytes=base.main_bytes,
        main_sha256=base.main_sha256,
        loader_boundary_va=base.loader_boundary_va,
        fw_funcs=funcs,
        fw_hooks=hooks,
        fw_data=data_ns,
        loader_slot_defs=slots,
        menu_valid_targets=m_targets,
        menu_target_codes=m_codes,
        menu_sub_domains=m_sub,
        menu_target_meta=m_meta,
        png_asset_hook_keys=p_keys,
        png_icon_groups=p_groups,
        snor_words=s_words,
        snor_key_layout=s_layout,
        settings_retired_key_ids=s_retired,
        capabilities=frozenset(caps),
        budgets=budgets,
        loader_boundary_orig_insn=base.loader_boundary_orig_insn,
        stock_filename=base.stock_filename,
        stock_eg_filename=base.stock_eg_filename,
        eg_prefix=base.eg_prefix,
        eg_version=base.eg_version,
    )


def build_target_profile_from_spec(spec: Mapping[str, object]) -> TargetProfile:
    """Materialize an immutable TargetProfile from a Layer-1 target spec dict."""
    raw_budgets = spec["budgets"]
    budgets = (
        raw_budgets
        if isinstance(raw_budgets, TargetBudgets)
        else TargetBudgets(**dict(raw_budgets))  # type: ignore[arg-type]
    )
    return TargetProfile(
        id=str(spec["id"]),
        name=str(spec["name"]),
        flashable=bool(spec["flashable"]),
        firmware_dir=spec.get("firmware_dir"),  # type: ignore[arg-type]
        package_json=spec.get("package_json"),  # type: ignore[arg-type]
        base_va=int(spec["base_va"]),  # type: ignore[arg-type]
        data_offset=int(spec["data_offset"]),  # type: ignore[arg-type]
        data_va=int(spec["data_va"]),  # type: ignore[arg-type]
        data_bytes=int(spec["data_bytes"]),  # type: ignore[arg-type]
        main_bytes=int(spec["main_bytes"]),  # type: ignore[arg-type]
        main_sha256=str(spec["main_sha256"]),
        loader_boundary_va=int(spec["loader_boundary_va"]),  # type: ignore[arg-type]
        fw_funcs=spec["fw_funcs"],  # type: ignore[arg-type]
        fw_hooks=spec["fw_hooks"],  # type: ignore[arg-type]
        fw_data=spec["fw_data"],
        loader_slot_defs=spec["loader_slot_defs"],  # type: ignore[arg-type]
        menu_valid_targets=spec["menu_valid_targets"],  # type: ignore[arg-type]
        menu_target_codes=spec["menu_target_codes"],  # type: ignore[arg-type]
        menu_sub_domains=spec["menu_sub_domains"],  # type: ignore[arg-type]
        menu_target_meta=spec["menu_target_meta"],  # type: ignore[arg-type]
        png_asset_hook_keys=spec["png_asset_hook_keys"],  # type: ignore[arg-type]
        png_icon_groups=spec["png_icon_groups"],  # type: ignore[arg-type]
        snor_words=spec.get("snor_words", {}),  # type: ignore[arg-type]
        snor_key_layout=spec.get("snor_key_layout", {}),  # type: ignore[arg-type]
        settings_retired_key_ids=frozenset(spec.get("settings_retired_key_ids", ())),  # type: ignore[arg-type]
        capabilities=spec["capabilities"],  # type: ignore[arg-type]
        budgets=budgets,
        loader_boundary_orig_insn=tuple(spec.get("loader_boundary_orig_insn", ())),  # type: ignore[arg-type]
        stock_filename=str(spec.get("stock_filename", "")),
        stock_eg_filename=str(spec.get("stock_eg_filename", "")),
        eg_prefix=str(spec.get("eg_prefix", "")),
        eg_version=str(spec.get("eg_version", "")),
    )


DEFAULT_TARGET_ID = "z52_c120"


def _load_z52_c120_profile() -> TargetProfile:
    from firmware.z52_c120.profile import Z52_C120_TARGET_SPEC

    return build_target_profile_from_spec(Z52_C120_TARGET_SPEC)


Z52_C120_PROFILE: TargetProfile = _load_z52_c120_profile()


@functools.lru_cache(maxsize=8)
def load_target(target_id: str = DEFAULT_TARGET_ID) -> TargetProfile:
    """Load an immutable TargetProfile by target id (sole import bridge into firmware/<target>/)."""
    if target_id == DEFAULT_TARGET_ID:
        return Z52_C120_PROFILE
    if not re.fullmatch(r"[a-z][a-z0-9_]*", target_id):
        raise ValueError(f"Invalid target id {target_id!r}")
    try:
        mod = importlib.import_module(f"firmware.{target_id}.profile")
    except ModuleNotFoundError as exc:
        raise ValueError(f"Unknown target {target_id!r}: {exc}") from exc
    spec = getattr(mod, f"{target_id.upper()}_TARGET_SPEC", None) or getattr(mod, "TARGET_SPEC", None)
    if spec is None:
        raise ValueError(f"Target module firmware.{target_id}.profile missing TARGET_SPEC")
    return build_target_profile_from_spec(spec)

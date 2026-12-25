"""FXCore Resident Loader (ABI v3) Sparse Logical Slot Table, Hygiene & Trampoline Codegen.

Parses Layer-1 canonical sparse logical slots (`TargetProfile.loader_slot_defs`) into typed
`LoaderSlotSpec` / `CallSiteSpec` objects, verifies physical ROM call sites against stock MAIN,
generates `gen/z52_loader_slots_gen.h` and `gen/z52_loader_tramps_gen.c`, and resolves dynamic
feature `HookSpec` subscriptions onto single-entry logical slots.
"""
from __future__ import annotations

import inspect
import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .hooks import HookSpec, is_aarch64_pc_relative
from .image import ROOT, Image, branch, require
from .png_gen import assert_no_direct_png_hooks, png_service_hooks
from .target import TargetProfile, load_target

_DEFAULT_TARGET = load_target()
LOADER_SLOT_DEFS = _DEFAULT_TARGET.loader_slot_defs
FW_FUNCS = _DEFAULT_TARGET.fw_funcs
FW_HOOKS = _DEFAULT_TARGET.fw_hooks

_TRAMP_SITE_KINDS: dict[str, tuple[str, ...]] = {
    "call": ("bl", "b_call"),
    "tail_regs": ("b_tail_regs",),
    "cond_skip": ("b_cond_skip",),
}

# Constants matching runtime/core/z52_loader_api.h & runtime/core/z52_loader.h (ABI v3)
LOADER_TARGET = _DEFAULT_TARGET.id
LOADER_ABI_VERSION = 3
LOADER_MANIFEST_SCHEMA_VERSION = 3
LOADER_API_STRUCT_SIZE = 192  # sizeof(z52_loader_api_t) on 64-bit AArch64
LOADER_MAX_SLOTS = 128

VALID_PROFILES: tuple[str, ...] = ("release", "debug")
DEFAULT_PROFILE = "release"
LOADER_PROFILE_IDS: dict[str, int] = {"release": 0, "debug": 1}

LOADER_CAP_SINGLE_ENTRY = 1 << 0
LOADER_CAP_MOUNT_GEN = 1 << 1
LOADER_CAP_DEBUG_PROFILE = 1 << 2


def loader_capabilities_for_profile(profile: str) -> int:
    """Return canonical resident Loader (ABI v3) capability bitmask for a build profile."""
    if profile not in VALID_PROFILES:
        raise ValueError(f"Unsupported loader profile: {profile!r} (expected {VALID_PROFILES})")
    caps = LOADER_CAP_SINGLE_ENTRY | LOADER_CAP_MOUNT_GEN
    if profile == "debug":
        caps |= LOADER_CAP_DEBUG_PROFILE
    return caps


def loader_capability_names(capabilities: int) -> frozenset[str]:
    """Decode Loader (ABI v3) capability bitmask into symbolic capability names for BuildPlan gating."""
    names: set[str] = set()
    if capabilities & LOADER_CAP_SINGLE_ENTRY:
        names.add("loader_single_entry")
    if capabilities & LOADER_CAP_MOUNT_GEN:
        names.add("loader_mount_gen")
    if capabilities & LOADER_CAP_DEBUG_PROFILE:
        names.add("loader_debug_profile")
    return frozenset(names)


def split_mask128(mask: int) -> tuple[int, int]:
    """Split a 128-bit unsigned slot mask into (lo64, hi64)."""
    return mask & 0xFFFFFFFFFFFFFFFF, (mask >> 64) & 0xFFFFFFFFFFFFFFFF


def format_mask128(mask: int) -> str:
    """Format a 128-bit slot mask as canonical 0x-prefixed 32-hex-digit string."""
    return f"{mask:#034x}"


# Canonical explicit full-path resident loader source manifest (no directory globs;
# patch-only policy & z52_fs_replace.c are strictly excluded from resident builds).
RESIDENT_LOADER_SOURCES: tuple[Path, ...] = (
    ROOT / "runtime" / "core" / "z52_gate.c",
    ROOT / "runtime" / "services" / "z52_persist.c",
    ROOT / "runtime" / "services" / "z52_fs.c",
    ROOT / "runtime" / "core" / "z52_loader.c",
    ROOT / "runtime" / "drivers" / "z52_osd.c",
    ROOT / "runtime" / "core" / "z52_fwver.c",
)

# Core 0-logical-slot passive service hooks installed in every resident Loader image
LOADER_CORE_SERVICE_HOOKS: tuple[tuple[str, str], ...] = (
    ("early_boot_remap", "z52_gate_early_reset_trampoline"),
    ("periodic_tick", "z52_gate_periodic_trampoline"),
    ("boot_batt_temp", "z52_gate_boot_trampoline"),
    ("sd_mount_state_0", "z52_loader_sd_mount_trampoline"),
    ("sd_mount_state_1", "z52_loader_sd_mount_trampoline"),
    ("sd_mount_state_2", "z52_loader_sd_mount_trampoline"),
    ("sd_mount_state_3", "z52_loader_sd_mount_trampoline"),
    ("sd_mount_state_4", "z52_loader_sd_mount_trampoline"),
    ("sd_mount_state_5", "z52_loader_sd_mount_trampoline"),
)

# Forbidden symbol prefixes/names that must NEVER leak into the resident Loader binary
FORBIDDEN_RESIDENT_SYMBOL_PREFIXES: tuple[str, ...] = (
    "z52_log_",
    "z52_false_color_",
    "z52_photo_lut_",
    "z52_photo_fx_",
    "z52_shutter_sound_",
    "z52_og_",
    "z52_nraw_",
    "z52_hv_",
    "z52_pcnnp_",
    "z52_raw_precap_",
    "z52_lv_pipe_",
    "z52_menu_",
    "z52_ui_",
    "z52_disp_va_",
    "z52_isp_mipu_",
    "z52_cube_",
    "z52_wav_",
    "z52_fs_replace_file",
    "z52_png_service_",
    "z52_ptp_",
    "z52_obs_",
    "z52_hp_",
    "z52_loader_register_menu_item",
)


def assert_resident_symbols_clean(syms: Mapping[str, int]) -> None:
    """Reject any accidental feature/policy/patch-only symbol leakage into resident Loader."""
    leaked = [
        name
        for name in sorted(syms)
        if any(name.startswith(pfx) for pfx in FORBIDDEN_RESIDENT_SYMBOL_PREFIXES)
    ]
    if leaked:
        raise ValueError(f"Resident loader leaked forbidden patch/policy symbol(s): {', '.join(leaked[:8])}")


# Core resident loader symbols expected in every valid Loader (ABI v3) manifest
REQUIRED_LOADER_SYMBOLS: tuple[str, ...] = (
    "z52_feature_enabled",
    "z52_fs_dcache_clean",
    "z52_fs_dcache_inv",
    "z52_fs_exists",
    "z52_fs_exists_on_drive",
    "z52_fs_is_mounted",
    "z52_fs_list_dir",
    "z52_fs_mkdir",
    "z52_fs_mkdir_p",
    "z52_fs_mount_gen",
    "z52_fs_read_file",
    "z52_fs_read_file_gen",
    "z52_fs_stat_size",
    "z52_fs_unlink",
    "z52_fs_write_file",
    "z52_fs_write_file_gen",
    "z52_fwver_entry",
    "z52_gate_arm_from_menu",
    "z52_gate_boot_trampoline",
    "z52_gate_early_reset_trampoline",
    "z52_gate_periodic_trampoline",
    "z52_gate_poll",
    "z52_is_armed",
    "z52_loader_caps_const",
    "z52_loader_dispatch_hook",
    "z52_loader_get_mount_gen",
    "z52_loader_id_const",
    "z52_loader_profile_const",
    "z52_loader_register_hook",
    "z52_loader_register_tick",
    "z52_loader_sd_mount_trampoline",
    "z52_loader_tick",
    "z52_loader_try_load",
    "z52_modules_tick",
    "z52_osd_acquire",
    "z52_osd_clear_rect",
    "z52_osd_draw_text_2x",
    "z52_osd_fill_box",
    "z52_persist_decode_word",
    "z52_persist_get_field",
    "z52_persist_read_raw",
    "z52_persist_set_field",
)


@dataclass(frozen=True)
class CallSiteSpec:
    """One verified physical ROM call site mapped to a Loader (ABI v3) logical slot."""

    hook_name: str               # Key in FW_HOOKS (e.g. "og_cls_0", "tdec_e_rel")
    call_va: int                 # Stock instruction VA
    orig_callee: int             # Verified stock branch target VA (or fallthrough_va for b_cond_skip)
    kind: str                    # "bl" | "b_call" | "b_tail_regs" | "b_cond_skip"
    skip_va: int | None = None   # Only for kind == "b_cond_skip"
    orig_insn: int | None = None # Only for kind == "b_cond_skip" (exact 32-bit stock word)

    @property
    def link(self) -> bool:
        return self.kind == "bl"

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "hook_name": self.hook_name,
            "call_va": f"{self.call_va:#010x}",
            "orig_callee": f"{self.orig_callee:#010x}",
            "kind": self.kind,
        }
        if self.kind == "b_cond_skip":
            assert self.skip_va is not None and self.orig_insn is not None
            d["skip_va"] = f"{self.skip_va:#010x}"
            d["orig_insn"] = f"{self.orig_insn:#010x}"
        return d


@dataclass(frozen=True)
class LoaderSlotSpec:
    """One logical resident Loader (ABI v3) trampoline slot (sparse ID in 0..127)."""

    id: int                          # Stable sparse ID in 0..127
    name: str                        # Logical slot name (e.g. "og_cls", "tdec_e_rel")
    mode: str                        # "shared" | "single"
    orig_callee: int                 # Common stock target VA (or fallthrough_va for cond_skip)
    orig_sym: str                    # Linker symbol in FW_FUNCS (or fallthrough_sym for cond_skip)
    tramp_kind: str                  # "call" | "tail_regs" | "cond_skip"
    tramp_sym: str                   # Generated symbol: f"z52_tramp_{name}"
    sites: tuple[CallSiteSpec, ...]  # >=1 physical ROM call sites
    skip_va: int | None = None       # Only for tramp_kind == "cond_skip"
    skip_sym: str | None = None      # Only for tramp_kind == "cond_skip"
    orig_insn: int | None = None     # Only for tramp_kind == "cond_skip"
    profiles: tuple[str, ...] = VALID_PROFILES

    @property
    def before_only(self) -> bool:
        return self.tramp_kind in ("tail_regs", "cond_skip")

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "tramp_kind": self.tramp_kind,
            "tramp_sym": self.tramp_sym,
            "orig_sym": self.orig_sym,
            "orig_callee": f"{self.orig_callee:#010x}",
            "profiles": list(self.profiles),
            "sites": [site.to_manifest_dict() for site in self.sites],
        }
        if self.tramp_kind == "cond_skip":
            assert self.skip_sym is not None and self.skip_va is not None and self.orig_insn is not None
            d["skip_sym"] = self.skip_sym
            d["skip_va"] = f"{self.skip_va:#010x}"
            d["orig_insn"] = f"{self.orig_insn:#010x}"
        return d


def _resolve_hook_entry(
    hook_name: str,
    fw_hooks: Mapping[str, tuple[object, ...]] = FW_HOOKS,
) -> CallSiteSpec:
    if hook_name not in fw_hooks:
        raise ValueError(f"Unknown FW_HOOKS key in loader slot definition: {hook_name!r}")
    entry = fw_hooks[hook_name]
    if len(entry) == 2:
        call_va, orig_callee = int(entry[0]), int(entry[1])  # type: ignore[arg-type]
        return CallSiteSpec(hook_name=hook_name, call_va=call_va, orig_callee=orig_callee, kind="bl")
    if len(entry) == 3:
        call_va, orig_callee, kind = int(entry[0]), int(entry[1]), str(entry[2])  # type: ignore[arg-type]
        if kind not in ("bl", "b_call", "b_tail_regs"):
            raise ValueError(f"Unsupported 3-tuple hook kind for '{hook_name}': {kind!r}")
        return CallSiteSpec(hook_name=hook_name, call_va=call_va, orig_callee=orig_callee, kind=kind)
    if len(entry) == 5:
        call_va = int(entry[0])       # type: ignore[arg-type]
        fallthrough = int(entry[1])   # type: ignore[arg-type]
        kind = str(entry[2])
        skip_va = int(entry[3])       # type: ignore[arg-type]
        orig_insn = int(entry[4])     # type: ignore[arg-type]
        if kind != "b_cond_skip":
            raise ValueError(f"Unsupported 5-tuple hook kind for '{hook_name}': {kind!r}")
        return CallSiteSpec(
            hook_name=hook_name,
            call_va=call_va,
            orig_callee=fallthrough,
            kind=kind,
            skip_va=skip_va,
            orig_insn=orig_insn,
        )
    raise ValueError(f"Invalid FW_HOOKS tuple length for '{hook_name}': {len(entry)}")


def _is_int(raw: object) -> bool:
    return isinstance(raw, int) and not isinstance(raw, bool)


def parse_loader_slots(
    slot_defs: Iterable[Mapping[str, object]],
    *,
    fw_hooks: Mapping[str, tuple[object, ...]] = FW_HOOKS,
    fw_funcs: Mapping[str, int] = FW_FUNCS,
    profile: str | None = None,
) -> tuple[LoaderSlotSpec, ...]:
    """Parse & strictly validate Layer-1 sparse slot definitions into LoaderSlotSpec tuples."""
    if profile is not None and profile not in VALID_PROFILES:
        raise ValueError(f"Unsupported profile filter: {profile!r} (expected {VALID_PROFILES})")
    parsed: list[LoaderSlotSpec] = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()
    seen_hooks: set[str] = set()
    seen_vas: dict[int, str] = {}
    prev_id = -1

    for raw in slot_defs:
        sid = raw.get("id")
        if not _is_int(sid) or not (0 <= sid < LOADER_MAX_SLOTS):
            raise ValueError(f"Loader slot id out of range (0..{LOADER_MAX_SLOTS - 1}): {sid!r}")
        if sid in seen_ids:
            raise ValueError(f"Duplicate loader slot id: {sid}")
        if sid <= prev_id:
            raise ValueError(f"Loader slot definitions must be strictly sorted by id ({sid} <= {prev_id})")
        prev_id = sid
        seen_ids.add(sid)

        name = raw.get("name")
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError(f"Invalid loader slot name for id={sid}: {name!r}")
        if name in seen_names:
            raise ValueError(f"Duplicate loader slot name: {name!r}")
        seen_names.add(name)

        raw_profiles = raw.get("profiles", VALID_PROFILES)
        if not isinstance(raw_profiles, (tuple, list)) or len(raw_profiles) == 0:
            raise ValueError(f"Loader slot '{name}' has invalid profiles: {raw_profiles!r}")
        slot_profiles: list[str] = []
        for p in raw_profiles:
            if not isinstance(p, str) or p not in VALID_PROFILES:
                raise ValueError(f"Loader slot '{name}' has unsupported profile {p!r}")
            if p not in slot_profiles:
                slot_profiles.append(p)
        profiles_tuple = tuple(slot_profiles)

        mode = raw.get("mode")
        if mode not in ("single", "shared"):
            raise ValueError(f"Invalid loader slot mode for '{name}': {mode!r}")

        tramp_kind = raw.get("tramp_kind")
        if tramp_kind not in _TRAMP_SITE_KINDS:
            raise ValueError(f"Invalid loader slot tramp_kind for '{name}': {tramp_kind!r}")

        orig_sym = raw.get("orig_sym")
        if not isinstance(orig_sym, str) or orig_sym not in fw_funcs:
            raise ValueError(f"Loader slot '{name}' orig_sym not found in FW_FUNCS: {orig_sym!r}")
        orig_callee = int(fw_funcs[orig_sym])

        raw_hooks = raw.get("hooks")
        if not isinstance(raw_hooks, (tuple, list)) or len(raw_hooks) == 0:
            raise ValueError(f"Loader slot '{name}' must declare >=1 hook key")
        if mode == "single" and len(raw_hooks) != 1:
            raise ValueError(f"Single loader slot '{name}' must have exactly 1 site, got {len(raw_hooks)}")
        if mode == "shared":
            if tramp_kind != "call":
                raise ValueError(f"Shared loader slot '{name}' only supports tramp_kind='call', got {tramp_kind!r}")
            if len(raw_hooks) < 2:
                raise ValueError(f"Shared loader slot '{name}' must have >=2 sites, got {len(raw_hooks)}")

        sites: list[CallSiteSpec] = []
        allowed_kinds = _TRAMP_SITE_KINDS[str(tramp_kind)]
        for hkey in raw_hooks:
            if not isinstance(hkey, str):
                raise ValueError(f"Loader slot '{name}' has non-string hook key: {hkey!r}")
            if hkey in seen_hooks:
                raise ValueError(f"Duplicate hook key across loader slots: {hkey!r}")
            seen_hooks.add(hkey)
            site = _resolve_hook_entry(hkey, fw_hooks=fw_hooks)
            if (site.call_va & 3) != 0 or (site.orig_callee & 3) != 0:
                raise ValueError(f"Unaligned VA in loader slot '{name}' site '{hkey}'")
            if site.call_va in seen_vas:
                raise ValueError(
                    f"Duplicate physical call_va {site.call_va:#x} across loader slots "
                    f"('{seen_vas[site.call_va]}' and '{hkey}')"
                )
            seen_vas[site.call_va] = hkey
            if site.orig_callee != orig_callee:
                raise ValueError(
                    f"Loader slot '{name}' site '{hkey}' orig_callee {site.orig_callee:#x} != "
                    f"FW_FUNCS['{orig_sym}'] ({orig_callee:#x})"
                )
            if site.kind not in allowed_kinds:
                raise ValueError(f"Loader slot '{name}' ({tramp_kind}) incompatible with site kind '{site.kind}'")
            sites.append(site)

        skip_sym: str | None = None
        skip_va: int | None = None
        orig_insn: int | None = None
        if tramp_kind == "cond_skip":
            raw_skip_sym = raw.get("skip_sym")
            if not isinstance(raw_skip_sym, str) or raw_skip_sym not in fw_funcs:
                raise ValueError(f"cond_skip slot '{name}' requires valid skip_sym in FW_FUNCS: {raw_skip_sym!r}")
            skip_sym = raw_skip_sym
            skip_va = int(fw_funcs[skip_sym])
            site0 = sites[0]
            if site0.orig_callee != site0.call_va + 4:
                raise ValueError(
                    f"cond_skip slot '{name}' fallthrough {site0.orig_callee:#x} != call_va+4 ({site0.call_va + 4:#x})"
                )
            if site0.skip_va != skip_va or skip_va == site0.call_va or (skip_va & 3) != 0:
                raise ValueError(
                    f"cond_skip slot '{name}' skip_va {site0.skip_va!r} != FW_FUNCS['{skip_sym}'] ({skip_va:#x})"
                )
            if site0.orig_insn is None or not (0 <= site0.orig_insn <= 0xFFFFFFFF):
                raise ValueError(f"cond_skip slot '{name}' missing valid 32-bit orig_insn")
            if is_aarch64_pc_relative(site0.orig_insn):
                raise ValueError(
                    f"cond_skip slot '{name}' forbids PC-relative orig_insn {site0.orig_insn:#010x}"
                )
            orig_insn = site0.orig_insn
        elif raw.get("skip_sym") is not None:
            raise ValueError(f"Non-cond_skip slot '{name}' must not declare skip_sym")

        slot_spec = LoaderSlotSpec(
            id=sid,
            name=name,
            mode=str(mode),
            orig_callee=orig_callee,
            orig_sym=orig_sym,
            tramp_kind=str(tramp_kind),
            tramp_sym=f"z52_tramp_{name}",
            sites=tuple(sites),
            skip_va=skip_va,
            skip_sym=skip_sym,
            orig_insn=orig_insn,
            profiles=profiles_tuple,
        )
        if profile is None or profile in profiles_tuple:
            parsed.append(slot_spec)

    if not parsed:
        raise ValueError("Loader slot definition list cannot be empty")
    return tuple(parsed)


def slots_for_profile(
    profile: str = DEFAULT_PROFILE,
    slot_defs: Iterable[Mapping[str, object]] | None = None,
    *,
    target: TargetProfile | None = None,
) -> tuple[LoaderSlotSpec, ...]:
    """Return canonical LoaderSlotSpec tuple filtered for a build profile (release|debug)."""
    t = target or _DEFAULT_TARGET
    defs = t.loader_slot_defs if slot_defs is None else slot_defs
    return parse_loader_slots(defs, fw_hooks=t.fw_hooks, fw_funcs=t.fw_funcs, profile=profile)


def compute_slot_valid_mask(slots: Iterable[LoaderSlotSpec]) -> int:
    """Compute the 128-bit sparse valid-slot bitmap for Loader (ABI v3)."""
    mask = 0
    for s in slots:
        require(0 <= s.id < LOADER_MAX_SLOTS, f"Slot id out of range: {s.id}")
        bit = 1 << s.id
        require((mask & bit) == 0, f"Duplicate slot id in bitmap: {s.id}")
        mask |= bit
    return mask


def compute_before_only_mask(slots: Iterable[LoaderSlotSpec]) -> int:
    """Compute the 128-bit bitmap of slots that only allow stage='before' (tail_regs & cond_skip)."""
    mask = 0
    for s in slots:
        if s.before_only:
            mask |= 1 << s.id
    return mask


LOADER_HOOK_SLOTS: tuple[LoaderSlotSpec, ...] = parse_loader_slots(LOADER_SLOT_DEFS)
LOADER_CALL_SITES: tuple[CallSiteSpec, ...] = tuple(site for s in LOADER_HOOK_SLOTS for site in s.sites)
LOADER_VALID_SLOT_MASK: int = compute_slot_valid_mask(LOADER_HOOK_SLOTS)
LOADER_BEFORE_ONLY_MASK: int = compute_before_only_mask(LOADER_HOOK_SLOTS)
LOADER_SLOT_BY_ID: dict[int, LoaderSlotSpec] = {s.id: s for s in LOADER_HOOK_SLOTS}
LOADER_SLOT_BY_NAME: dict[str, LoaderSlotSpec] = {s.name: s for s in LOADER_HOOK_SLOTS}
LOADER_SLOT_BY_VA: dict[int, tuple[LoaderSlotSpec, CallSiteSpec]] = {
    site.call_va: (s, site) for s in LOADER_HOOK_SLOTS for site in s.sites
}
assert len(LOADER_HOOK_SLOTS) <= LOADER_MAX_SLOTS


def verify_loader_slots_against_image(
    img: Image,
    slots: Iterable[LoaderSlotSpec] = LOADER_HOOK_SLOTS,
) -> None:
    """Verify every physical call site's exact stock 32-bit instruction & target against stock MAIN."""
    seen_vas: dict[int, str] = {}
    for slot in slots:
        for site in slot.sites:
            if site.call_va in seen_vas:
                raise ValueError(
                    f"Duplicate physical call_va {site.call_va:#x}: '{seen_vas[site.call_va]}' vs '{site.hook_name}'"
                )
            seen_vas[site.call_va] = site.hook_name
            actual = img.read(site.call_va, 4)
            if site.kind == "b_cond_skip":
                require(site.orig_insn is not None, f"Missing orig_insn for b_cond_skip '{site.hook_name}'")
                assert site.orig_insn is not None
                require(
                    not is_aarch64_pc_relative(site.orig_insn),
                    f"PC-relative orig_insn forbidden for b_cond_skip '{site.hook_name}': {site.orig_insn:#010x}",
                )
                require(
                    site.orig_callee == site.call_va + 4,
                    f"Invalid fallthrough_va for b_cond_skip '{site.hook_name}': {site.orig_callee:#x}",
                )
                require(
                    site.skip_va is not None and (site.skip_va & 3) == 0 and site.skip_va != site.call_va,
                    f"Invalid skip_va for b_cond_skip '{site.hook_name}': {site.skip_va!r}",
                )
                expected = struct.pack("<I", site.orig_insn)
                if actual != expected:
                    got_w = struct.unpack("<I", actual)[0]
                    raise ValueError(
                        f"Stock instruction mismatch for b_cond_skip '{site.hook_name}' at {site.call_va:#x}: "
                        f"got {got_w:#010x}, expected {site.orig_insn:#010x}"
                    )
            else:
                expected = branch(site.call_va, site.orig_callee, link=site.link)
                if actual != expected:
                    got_w = struct.unpack("<I", actual)[0]
                    exp_w = struct.unpack("<I", expected)[0]
                    raise ValueError(
                        f"Stock branch mismatch for '{site.hook_name}' ({site.kind}) at {site.call_va:#x} -> "
                        f"{site.orig_callee:#x}: got {got_w:#010x}, expected {exp_w:#010x}"
                    )


def generate_loader_slots_header(
    out_h: Path,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> Path:
    """Emit gen/z52_loader_slots_gen.h from the canonical Loader (ABI v3) sparse logical slot table."""
    valid_mask = compute_slot_valid_mask(slots)
    before_only_mask = compute_before_only_mask(slots)
    vm_lo, vm_hi = split_mask128(valid_mask)
    bom_lo, bom_hi = split_mask128(before_only_mask)
    max_id = max(s.id for s in slots)
    phys_count = sum(len(s.sites) for s in slots)

    lines: list[str] = [
        "/* Auto-generated Loader v3 sparse logical slot table. Do not edit. */",
        "#ifndef Z52_LOADER_SLOTS_GEN_H",
        "#define Z52_LOADER_SLOTS_GEN_H",
        "",
        f"#define Z52_LOADER_ACTIVE_SLOT_COUNT   {len(slots)}u",
        f"#define Z52_LOADER_MAX_ACTIVE_SLOT_ID  {max_id}u",
        f"#define Z52_LOADER_PHYSICAL_SITE_COUNT {phys_count}u",
        f"#define Z52_LOADER_VALID_SLOT_MASK_LO  {vm_lo:#018x}ULL",
        f"#define Z52_LOADER_VALID_SLOT_MASK_HI  {vm_hi:#018x}ULL",
        f"#define Z52_LOADER_BEFORE_ONLY_MASK_LO {bom_lo:#018x}ULL",
        f"#define Z52_LOADER_BEFORE_ONLY_MASK_HI {bom_hi:#018x}ULL",
        "",
        "/* Active sparse logical slot IDs (0..127; unassigned holes are rejected at runtime) */",
    ]
    for s in slots:
        macro = f"Z52_HOOK_{s.name.upper()}"
        site_desc = f"{len(s.sites)} site{'s' if len(s.sites) != 1 else ''}"
        lines.append(f"#define {macro:<32} {s.id}u /* {s.mode}, {s.tramp_kind}, {site_desc} -> {s.orig_sym} */")
    lines.extend(["", "/* Resident trampoline entry points (defined in gen/z52_loader_tramps_gen.c) */"])
    for s in slots:
        lines.append(f"void {s.tramp_sym}(void);")
    lines.extend(["", "#endif /* Z52_LOADER_SLOTS_GEN_H */", ""])

    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines), encoding="utf-8")
    return out_h


def generate_loader_tramps_source(
    out_c: Path,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> Path:
    """Emit gen/z52_loader_tramps_gen.c instantiating all resident Loader (ABI v3) trampolines."""
    lines: list[str] = [
        "/* Auto-generated Loader v3 resident AArch64 trampolines. Do not edit. */",
        '#include "z52_loader.h"',
        '#include "z52_loader_slots_gen.h"',
        "",
    ]
    for s in slots:
        if s.tramp_kind == "call":
            lines.append(f'Z52_DEFINE_TRAMPOLINE({s.tramp_sym}, "{s.id}", "{s.orig_sym}")')
        elif s.tramp_kind == "tail_regs":
            lines.append(f'Z52_DEFINE_TRAMPOLINE_TAIL_REGS({s.tramp_sym}, "{s.id}", "{s.orig_sym}")')
        elif s.tramp_kind == "cond_skip":
            assert s.orig_insn is not None and s.skip_sym is not None
            lines.append(
                f'Z52_DEFINE_COND_SKIP_TRAMPOLINE({s.tramp_sym}, "{s.id}", '
                f'"{s.orig_insn:#010x}", "{s.orig_sym}", "{s.skip_sym}")'
            )
        else:
            raise ValueError(f"Unsupported tramp_kind: {s.tramp_kind!r}")
    lines.append("")

    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_c.write_text("\n".join(lines), encoding="utf-8")
    return out_c


def resolve_hook_specs_to_slots(
    hook_specs: Iterable[HookSpec],
    *,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Resolve feature HookSpecs onto Loader (ABI v3) logical slots with strict group invariants."""
    site_lookup: dict[int, tuple[LoaderSlotSpec, CallSiteSpec]] = {}
    for slot in slots:
        for site in slot.sites:
            if site.call_va in site_lookup:
                raise ValueError(f"Duplicate physical call_va {site.call_va:#x} in loader slots")
            site_lookup[site.call_va] = (slot, site)

    per_site: dict[int, dict[str, list[tuple[int, int, str]]]] = {
        va: {"before": [], "after": []} for va in site_lookup
    }

    for discovery_order, hs in enumerate(hook_specs):
        if hs.target_va not in site_lookup:
            raise ValueError(
                f"HookSpec targets {hs.target_va:#x} ({hs.fn}) which is not in LOADER_HOOK_SLOTS; "
                "add a fixed trampoline to the resident loader and reflash."
            )
        slot, site = site_lookup[hs.target_va]
        if hs.orig_callee != site.orig_callee:
            raise ValueError(
                f"HookSpec at {hs.target_va:#x} ({hs.fn}) has orig_callee {hs.orig_callee:#x}, "
                f"but loader slot '{slot.name}' site '{site.hook_name}' expects {site.orig_callee:#x}."
            )
        if hs.kind != site.kind:
            raise ValueError(
                f"HookSpec at {hs.target_va:#x} ({hs.fn}) has kind '{hs.kind}', "
                f"but loader slot '{slot.name}' site '{site.hook_name}' expects '{site.kind}'."
            )
        if hs.kind == "b_cond_skip":
            if hs.skip_va != site.skip_va or hs.orig_insn != site.orig_insn:
                raise ValueError(
                    f"HookSpec b_cond_skip at {hs.target_va:#x} ({hs.fn}) skip_va/orig_insn mismatch "
                    f"against loader slot '{slot.name}'."
                )
        if hs.stage == "after" and slot.before_only:
            raise ValueError(
                f"Loader slot '{slot.name}' (id={slot.id}, kind={slot.tramp_kind}) rejects stage='after'."
            )
        per_site[site.call_va][hs.stage].append((hs.priority, discovery_order, hs.fn))

    used_slots: list[str] = []
    hook_regs: list[tuple[int, int, str]] = []

    for slot in sorted(slots, key=lambda s: s.id):
        site_seqs: list[tuple[CallSiteSpec, tuple[str, ...], tuple[str, ...]]] = []
        for site in slot.sites:
            b_sorted = sorted(per_site[site.call_va]["before"], key=lambda t: (t[0], t[1]))
            a_sorted = sorted(per_site[site.call_va]["after"], key=lambda t: (t[0], t[1]))
            b_seq = tuple(fn for _p, _o, fn in b_sorted)
            a_seq = tuple(fn for _p, _o, fn in a_sorted)
            site_seqs.append((site, b_seq, a_seq))

        if all(not b and not a for _site, b, a in site_seqs):
            continue

        ref_site, ref_before, ref_after = site_seqs[0]
        if slot.mode == "shared":
            for other_site, ob, oa in site_seqs[1:]:
                if (ob, oa) != (ref_before, ref_after):
                    raise ValueError(
                        f"Shared loader slot '{slot.name}' (id={slot.id}) has inconsistent subscriptions across "
                        f"sites: '{ref_site.hook_name}' ({ref_site.call_va:#x}) has "
                        f"before={ref_before}, after={ref_after}, but '{other_site.hook_name}' "
                        f"({other_site.call_va:#x}) has before={ob}, after={oa}"
                    )

        used_slots.append(slot.name)
        for fn in ref_before:
            hook_regs.append((slot.id, 0, fn))
        for fn in ref_after:
            hook_regs.append((slot.id, 1, fn))

    return used_slots, hook_regs


def group_single_entry_hook_regs(
    hook_regs: Iterable[tuple[int, int, str]],
) -> list[tuple[int, int, tuple[str, ...]]]:
    """Group resolved (slot_id, stage, fn) registrations into single-entry (slot_id, stage, fns) chains."""
    grouped: dict[tuple[int, int], list[str]] = {}
    order: list[tuple[int, int]] = []
    for sid, stage_id, fn in hook_regs:
        key = (int(sid), int(stage_id))
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(fn)
    return [(sid, st, tuple(grouped[(sid, st)])) for sid, st in order]


def _accepts_target_arg(fn: object) -> bool:
    sig = inspect.signature(fn)  # type: ignore[arg-type]
    params = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(params) >= 1


def resolve_dynamic_hook_registrations(
    features: Iterable[object],
    *,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    img: Image | None = None,
    target: TargetProfile | None = None,
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Collect HookSpecs + declarative PngOverrides from resolved Features and map to Loader slots."""
    feat_list = list(features)
    all_specs: list[HookSpec] = []
    for feat in feat_list:
        if getattr(feat, "static_only", False):
            continue
        hooks_fn = feat.hooks  # type: ignore[attr-defined]
        feat_hooks = list(hooks_fn(target) if (target is not None and _accepts_target_arg(hooks_fn)) else hooks_fn())
        assert_no_direct_png_hooks(feat_hooks, target=target)
        all_specs.extend(feat_hooks)
    all_specs.extend(png_service_hooks(feat_list, img=img, target=target))
    return resolve_hook_specs_to_slots(all_specs, slots=slots)

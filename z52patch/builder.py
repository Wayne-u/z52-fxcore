"""Modular patch builder, allocators, and Feature framework for Z5 II C1.20."""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .hooks import HookSpec, generate_hooks_source
from .image import Image, ROOT, branch, movk, movz, require, sha
from .linker import compile_and_link
from .menu_gen import (
    AssetManagerWidget,
    ChoiceWidget,
    ListWidget,
    PageSpec,
    PanelRowSpec,
    PanelWidget,
    Text,
    TextSlotAllocator,
    ToggleWidget,
    apply_menu_hooks,
    generate_menu_tables_header,
)
from .package import Z52Package
from .png_gen import (
    PNG_SERVICE_RAM_ALIGN,
    PNG_SERVICE_RAM_BYTES,
    PngOverride,
    assert_no_direct_png_hooks,
    collect_png_overrides,
    generate_png_overrides_header,
    png_service_hooks,
)
from .lv_gen import LvPipeRequest
from .settings_gen import SettingSpec, generate_settings_header
from .target import TargetProfile, load_target
from .verify import verify_package_pair

_DEFAULT_TARGET = load_target()
_DEFAULT_BUDGETS = _DEFAULT_TARGET.budgets
CAVE_CODE_START = _DEFAULT_BUDGETS.cave_code_start
CAVE_CODE_LIMIT = _DEFAULT_BUDGETS.cave_code_limit
CAVE_COPY_END = _DEFAULT_BUDGETS.cave_copy_end
CORE_RAM_SIZE = _DEFAULT_BUDGETS.core_ram_size
DISP_VA_RAM_VA = _DEFAULT_BUDGETS.disp_va_ram_va
EXT_RAM_LIMIT_VA = _DEFAULT_BUDGETS.ext_ram_limit_va
EXT_RAM_VA = _DEFAULT_BUDGETS.ext_ram_va
FEATURE_RAM_LIMIT_VA = _DEFAULT_BUDGETS.feature_ram_limit_va
FW_FUNCS = _DEFAULT_TARGET.fw_funcs
ISP_MIPU_RAM_VA = _DEFAULT_BUDGETS.isp_mipu_ram_va
LOADER_BOUNDARY_VA = _DEFAULT_TARGET.loader_boundary_va
LOADER_RAM_VA = _DEFAULT_BUDGETS.loader_ram_va
PATCH_EXT_RAM_LIMIT_VA = _DEFAULT_BUDGETS.patch_ext_ram_limit_va
PATCH_EXT_RAM_VA = _DEFAULT_BUDGETS.patch_ext_ram_va
STATE_RAM_CODE_VA = _DEFAULT_BUDGETS.cave_copy_end
STATE_RAM_SIZE = _DEFAULT_BUDGETS.state_ram_size
STATE_RAM_VA = _DEFAULT_BUDGETS.state_ram_va

if TYPE_CHECKING:
    from .plan import BuildPlan

RUNTIME_DIR = ROOT / "runtime"
RUNTIME_CORE_DIR = RUNTIME_DIR / "core"
RUNTIME_SERVICES_DIR = RUNTIME_DIR / "services"
RUNTIME_DRIVERS_DIR = RUNTIME_DIR / "drivers"
RUNTIME_UI_DIR = RUNTIME_DIR / "ui"
RUNTIME_CODECS_DIR = RUNTIME_DIR / "codecs"
RUNTIME_INCLUDE_DIRS: tuple[Path, ...] = (
    RUNTIME_CORE_DIR,
    RUNTIME_SERVICES_DIR,
    RUNTIME_DRIVERS_DIR,
    RUNTIME_UI_DIR,
    RUNTIME_CODECS_DIR,
)


class CaveAllocator:
    """Sequential, aligned, bounds-checked allocator inside cave_primary."""

    def __init__(self, start_va: int = CAVE_CODE_START, limit_va: int = CAVE_CODE_LIMIT) -> None:
        self.start_va = start_va
        self.cursor = start_va
        self.limit_va = limit_va
        self.allocations: list[dict] = []

    @classmethod
    def from_target(cls, target: TargetProfile, *, limit_va: int | None = None) -> CaveAllocator:
        return cls(
            start_va=target.budgets.cave_code_start,
            limit_va=target.budgets.cave_code_limit if limit_va is None else limit_va,
        )

    def reserve(self, size: int, purpose: str, align: int = 64) -> int:
        require(size > 0 and align > 0 and (align & (align - 1)) == 0, "Invalid cave allocation")
        va = (self.cursor + align - 1) & ~(align - 1)
        if va + size > self.limit_va:
            avail = max(0, self.limit_va - va)
            shortfall = size - avail
            raise ValueError(
                f"Cave exhausted allocating {size}B for {purpose} "
                f"(available {avail}B, shortfall {shortfall}B, limit {self.limit_va:#x})"
            )
        self.cursor = va + size
        self.allocations.append({"va": hex(va), "size": size, "purpose": purpose})
        return va

    @property
    def used_bytes(self) -> int:
        return self.cursor - self.start_va


class RamAllocator:
    """Sequential, aligned, bounds-checked allocator inside the feature arena of RW state RAM.

    Reserves the top 12 KB (+0xD000..+0xFFFF) for fixed Layer-2 driver & loader state slots:
      - +0xD000..+0xDFFF (4 KB): EXPEED 7 ISP MIPU_LV driver (ISP_MIPU_RAM_VA)
      - +0xE000..+0xEFFF (4 KB): EXPEED 7 DISP View Assist driver (DISP_VA_RAM_VA)
      - +0xF000..+0xFFFF (4 KB): Resident flash-once loader (LOADER_RAM_VA)
    Asserts strictly that every feature slot stays below the target's feature RAM limit.
    """

    def __init__(
        self,
        start_va: int = STATE_RAM_VA + CORE_RAM_SIZE,
        limit_va: int = FEATURE_RAM_LIMIT_VA,
        ext_start_va: int = EXT_RAM_VA,
        ext_limit_va: int = EXT_RAM_LIMIT_VA,
        allow_ext: bool = False,
        *,
        state_ram_va: int = STATE_RAM_VA,
        driver_limit_va: int = FEATURE_RAM_LIMIT_VA,
        ext_hard_limit_va: int = EXT_RAM_LIMIT_VA,
        patch_ext_start_va: int = PATCH_EXT_RAM_VA,
        patch_ext_limit_va: int = PATCH_EXT_RAM_LIMIT_VA,
        allow_patch_ext: bool = False,
    ) -> None:
        require(
            limit_va <= driver_limit_va,
            f"RamAllocator limit {limit_va:#x} encroaches on reserved Layer-2 driver slots "
            f"(driver base={driver_limit_va:#x}, ISP_MIPU={ISP_MIPU_RAM_VA:#x}, "
            f"DISP_VA={DISP_VA_RAM_VA:#x}, LOADER={LOADER_RAM_VA:#x})",
        )
        require(
            ext_limit_va <= ext_hard_limit_va,
            f"RamAllocator ext_limit {ext_limit_va:#x} encroaches on UI shared RAM ({ext_hard_limit_va:#x})",
        )
        if allow_patch_ext and patch_ext_limit_va > patch_ext_start_va:
            require(
                patch_ext_limit_va <= ext_start_va,
                f"RamAllocator patch_ext_limit {patch_ext_limit_va:#x} encroaches on EXT_RAM_VA ({ext_start_va:#x})",
            )
        self.state_ram_va = state_ram_va
        self.driver_limit_va = driver_limit_va
        self.ext_hard_limit_va = ext_hard_limit_va
        self.start_va = start_va
        self.cursor = start_va
        self.limit_va = limit_va
        self.ext_start_va = ext_start_va
        self.ext_cursor = ext_start_va
        self.ext_limit_va = ext_limit_va
        self.allow_ext = allow_ext
        self.patch_ext_start_va = patch_ext_start_va
        self.patch_ext_cursor = patch_ext_start_va
        self.patch_ext_limit_va = patch_ext_limit_va
        self.allow_patch_ext = allow_patch_ext and (patch_ext_limit_va > patch_ext_start_va)
        self.slots: dict[str, dict] = {}

    @classmethod
    def from_target(
        cls,
        target: TargetProfile,
        *,
        allow_ext: bool = False,
        allow_patch_ext: bool = False,
    ) -> RamAllocator:
        b = target.budgets
        return cls(
            start_va=b.primary_feature_ram_start_va,
            limit_va=b.feature_ram_limit_va,
            ext_start_va=b.ext_ram_va,
            ext_limit_va=b.ext_ram_limit_va,
            allow_ext=allow_ext,
            state_ram_va=b.state_ram_va,
            driver_limit_va=b.isp_mipu_ram_va,
            ext_hard_limit_va=b.ui_shared_ram_va,
            patch_ext_start_va=b.patch_ext_ram_va,
            patch_ext_limit_va=b.patch_ext_ram_limit_va,
            allow_patch_ext=allow_patch_ext and b.patch_ext_ram_size > 0,
        )

    def reserve(self, name: str, size: int, align: int = 64, arena: str = "auto") -> int:
        require(name not in self.slots, f"Duplicate RAM slot: {name}")
        require(size > 0 and align > 0 and (align & (align - 1)) == 0, "Invalid RAM allocation")
        va = (self.cursor + align - 1) & ~(align - 1)
        fits_primary = (va + size <= self.limit_va and va + size <= self.driver_limit_va)
        if arena == "primary" or (arena == "auto" and (fits_primary or (not self.allow_ext and not self.allow_patch_ext))):
            if not fits_primary:
                avail = max(0, min(self.limit_va, self.driver_limit_va) - va)
                shortfall = size - avail
                raise ValueError(
                    f"State RAM exhausted allocating {size}B for '{name}' "
                    f"(available {avail}B, shortfall {shortfall}B, "
                    f"end {va + size:#x} > limit {min(self.limit_va, self.driver_limit_va):#x})"
                )
            self.cursor = va + size
            self.slots[name] = {
                "va": va,
                "va_hex": hex(va),
                "offset": va - self.state_ram_va,
                "size": size,
                "arena": "primary",
            }
            return va

        if arena in ("ext", "auto") and (self.allow_ext or arena == "ext"):
            eva = (self.ext_cursor + align - 1) & ~(align - 1)
            ext_cap = min(self.ext_limit_va, self.ext_hard_limit_va)
            if eva + size <= ext_cap:
                self.ext_cursor = eva + size
                self.slots[name] = {
                    "va": eva,
                    "va_hex": hex(eva),
                    "offset": eva - self.ext_start_va,
                    "size": size,
                    "arena": "ext",
                }
                return eva
            if arena == "ext" or not self.allow_patch_ext:
                avail = max(0, ext_cap - eva)
                shortfall = size - avail
                raise ValueError(
                    f"Extended State RAM exhausted allocating {size}B for '{name}' "
                    f"(available {avail}B, shortfall {shortfall}B, "
                    f"end {eva + size:#x} > EXT_RAM_LIMIT_VA {ext_cap:#x})"
                )

        pext_kib = (self.patch_ext_limit_va - self.patch_ext_start_va) // 1024
        require(
            self.allow_patch_ext,
            f"Patch-extended ({pext_kib} KiB) RAM disabled allocating {size}B for '{name}'",
        )
        pva = (self.patch_ext_cursor + align - 1) & ~(align - 1)
        if pva + size > self.patch_ext_limit_va:
            avail = max(0, self.patch_ext_limit_va - pva)
            shortfall = size - avail
            raise ValueError(
                f"Patch-Extended ({pext_kib} KiB) RAM exhausted allocating {size}B for '{name}' "
                f"(available {avail}B, shortfall {shortfall}B, "
                f"end {pva + size:#x} > PATCH_EXT_RAM_LIMIT_VA {self.patch_ext_limit_va:#x})"
            )
        self.patch_ext_cursor = pva + size
        self.slots[name] = {
            "va": pva,
            "va_hex": hex(pva),
            "offset": pva - self.patch_ext_start_va,
            "size": size,
            "arena": "patch_ext",
        }
        return pva

    @property
    def used_bytes(self) -> int:
        return self.cursor - self.start_va

    @property
    def ext_used_bytes(self) -> int:
        return self.ext_cursor - self.ext_start_va

    @property
    def patch_ext_used_bytes(self) -> int:
        return self.patch_ext_cursor - self.patch_ext_start_va


def write_ram_slots_header(ram_slots: dict[str, dict], out_h: Path) -> Path:
    """Emit gen/z52_ram_slots.h from reserved RamAllocator slots."""
    lines = [
        "/* Auto-generated feature state RAM slots. Do not edit. */",
        "#ifndef Z52_RAM_SLOTS_H",
        "#define Z52_RAM_SLOTS_H",
    ]
    for fname, info in ram_slots.items():
        macro = fname.upper()
        lines.append(f"#define Z52_RAM_{macro}_VA   {info['va']:#x}ULL")
        lines.append(f"#define Z52_RAM_{macro}_SIZE {info['size']:#x}u")
    lines.append("#endif /* Z52_RAM_SLOTS_H */")
    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_h


def write_memory_map_header(target: TargetProfile, out_h: Path) -> Path:
    """Emit gen/z52_memory_map_gen.h directly from TargetProfile budgets (layout.toml SSOT)."""
    b = target.budgets
    imm0 = b.loader_ram_va & 0xFFFF
    imm1 = (b.loader_ram_va >> 16) & 0xFFFF
    imm2 = (b.loader_ram_va >> 32) & 0xFFFF

    def _ifndef(name: str, expr: str) -> list[str]:
        return [f"#ifndef {name}", f"#define {name} {expr}", "#endif"]

    lines = [
        "/* Auto-generated from firmware/<target>/layout.toml. Do not edit. */",
        "#ifndef Z52_MEMORY_MAP_GEN_H",
        "#define Z52_MEMORY_MAP_GEN_H",
        *_ifndef("Z52_TARGET_ID", f'"{target.id}"'),
        f"#define Z52_MM_CAVE_CODE_START        {b.cave_code_start:#x}ULL",
        f"#define Z52_MM_WL_LOAD_VA             {b.wl_load_va:#x}ULL",
        f"#define Z52_MM_WL_CODE_MAX            {b.wl_code_max:#x}u",
        f"#define Z52_MM_WL_EFFECTIVE_CODE_MAX  {b.effective_wl_code_max:#x}u",
        f"#define Z52_MM_STATE_RAM_VA           {b.state_ram_va:#x}ULL",
        f"#define Z52_MM_STATE_RAM_SIZE         {b.state_ram_size:#x}u",
        f"#define Z52_MM_EXT_RAM_VA             {b.ext_ram_va:#x}ULL",
        f"#define Z52_MM_EXT_RAM_SIZE           {b.ext_ram_size:#x}u",
        f"#define Z52_MM_EXT_RAM_LIMIT_VA       {b.ext_ram_limit_va:#x}ULL",
        f"#define Z52_MM_PATCH_EXT_RAM_CODE_VA  {b.patch_ext_ram_code_va:#x}ULL",
        f"#define Z52_MM_PATCH_EXT_RAM_VA       {b.patch_ext_ram_va:#x}ULL",
        f"#define Z52_MM_PATCH_EXT_RAM_SIZE     {b.patch_ext_ram_size:#x}u",
        f"#define Z52_MM_PATCH_EXT_RAM_LIMIT_VA {b.patch_ext_ram_limit_va:#x}ULL",
        f"#define Z52_MM_SD_STAGING_VA          {b.sd_staging_ram_va:#x}ULL",
        f"#define Z52_MM_SD_STAGING_SIZE        {b.sd_staging_ram_size:#x}u",
        f"#define Z52_MM_UI_SHARED_RAM_VA       {b.ui_shared_ram_va:#x}ULL",
        f"#define Z52_MM_UI_SHARED_RAM_SIZE     {b.ui_shared_ram_size:#x}u",
        f"#define Z52_MM_LUT_POOL_VA            {b.lut_pool_va:#x}ULL",
        f"#define Z52_MM_LUT_POOL_SIZE          {b.lut_pool_size:#x}u",
        f"#define Z52_MM_QSD_MAILBOX_VA         {b.qsd_mailbox_va:#x}ULL",
        f"#define Z52_MM_QSD_MAILBOX_SIZE       {b.qsd_mailbox_size:#x}u",
        f"#define Z52_MM_QSD_VFS_VA             {b.qsd_vfs_va:#x}ULL",
        f"#define Z52_MM_STOCK_VBAR_VA          {b.stock_vbar_va:#x}ULL",
        "",
        "/* Canonical overridable memory-map macros consumed by runtime & features */",
        *_ifndef("Z52_STATE_RAM_VA", f"{b.state_ram_va:#x}ULL"),
        *_ifndef("Z52_STATE_RAM_SIZE", f"{b.state_ram_size:#x}u"),
        *_ifndef("Z52_EXT_RAM_VA", f"{b.ext_ram_va:#x}ULL"),
        *_ifndef("Z52_EXT_RAM_SIZE", f"{b.ext_ram_size:#x}u"),
        *_ifndef("Z52_PATCH_EXT_RAM_VA", f"{b.patch_ext_ram_va:#x}ULL"),
        *_ifndef("Z52_PATCH_EXT_RAM_SIZE", f"{b.patch_ext_ram_size:#x}u"),
        *_ifndef("Z52_SD_STAGING_VA", f"{b.sd_staging_ram_va:#x}ULL"),
        *_ifndef("Z52_SD_STAGING_SIZE", f"{b.sd_staging_ram_size:#x}u"),
        *_ifndef("Z52_SD_CHUNK_SIZE", f"{b.sd_chunk_size:#x}u"),
        *_ifndef("Z52_UI_SHARED_RAM_VA", f"{b.ui_shared_ram_va:#x}ULL"),
        *_ifndef("Z52_UI_SHARED_RAM_SIZE", f"{b.ui_shared_ram_size:#x}u"),
        *_ifndef("Z52_LUT_POOL_VA", f"{b.lut_pool_va:#x}ULL"),
        *_ifndef("Z52_LUT_POOL_SIZE", f"{b.lut_pool_size:#x}u"),
        *_ifndef("Z52_RAM_DRIVER_BASE_VA", f"{b.isp_mipu_ram_va:#x}ULL"),
        *_ifndef("Z52_RAM_ISP_MIPU_VA", f"{b.isp_mipu_ram_va:#x}ULL"),
        *_ifndef("Z52_RAM_ISP_MIPU_SIZE", f"{b.isp_mipu_ram_size:#x}u"),
        *_ifndef("Z52_RAM_DISP_VA_VA", f"{b.disp_va_ram_va:#x}ULL"),
        *_ifndef("Z52_RAM_DISP_VA_SIZE", f"{b.disp_va_ram_size:#x}u"),
        *_ifndef("Z52_RAM_LOADER_VA", f"{b.loader_ram_va:#x}ULL"),
        *_ifndef("Z52_RAM_LOADER_SIZE", f"{b.loader_ram_size:#x}u"),
        f'#define Z52_RAM_LOADER_VA_IMM0        "#{imm0:#06x}"',
        f'#define Z52_RAM_LOADER_VA_IMM1        "#{imm1:#06x}"',
        f'#define Z52_RAM_LOADER_VA_IMM2        "#{imm2:#06x}"',
        *_ifndef("Z52_QEMU_STAGING_VA", f"{b.qsd_mailbox_va:#x}ULL"),
        *_ifndef("Z52_QEMU_STAGING_SIZE", f"{b.qsd_mailbox_size:#x}u"),
        *_ifndef("Z52_QEMU_VFS_VA", f"{b.qsd_vfs_va:#x}ULL"),
        *_ifndef("Z52_WL_LOAD_VA", f"{b.wl_load_va:#x}u"),
        *_ifndef("Z52_WL_CODE_MAX", f"{b.wl_code_max:#x}u"),
        *_ifndef("Z52_WL_DATA_VA", f"{b.wl_data_va:#x}ULL"),
        *_ifndef("Z52_WL_DATA_MAX", f"{b.wl_data_max:#x}u"),
        *_ifndef("Z52_WL_DATA_SAFE_LIMIT", f"{b.wl_data_safe_limit:#x}u"),
        *_ifndef("Z52_WL_VA_TO_RW_OFFSET", f"{b.dram_alias_delta:#x}ULL"),
        *_ifndef("FW_ROM_TEXT_BASE", f"{b.rom_text_base:#x}ULL"),
        *_ifndef("FW_ROM_TEXT_LIMIT", f"{b.rom_text_limit:#x}ULL"),
        *_ifndef("FW_DRAM_BASE", f"{b.dram_base:#x}ULL"),
        *_ifndef("FW_DRAM_LIMIT", f"{b.dram_limit:#x}ULL"),
        *_ifndef("FW_IMG_DRAM_BASE", f"{b.img_dram_base:#x}ULL"),
        *_ifndef("FW_IMG_DRAM_LIMIT", f"{b.img_dram_limit:#x}ULL"),
        *_ifndef("FW_STOCK_VBAR_EL1_VA", f"{b.stock_vbar_va:#x}ULL"),
        *_ifndef("FW_LOADER_CAVE_BASE", f"{b.cave_code_start:#x}ULL"),
        *_ifndef("FW_LOADER_CAVE_LIMIT", f"{b.wl_load_va:#x}ULL"),
        "#endif /* Z52_MEMORY_MAP_GEN_H */",
    ]
    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_h


def write_fw_addrs_header(target: TargetProfile, out_h: Path) -> Path:
    """Emit gen/z52_fw_addrs_gen.h from TargetProfile.fw_data (single source of truth)."""
    fw_data = target.fw_data
    items = (
        dict(vars(fw_data))
        if hasattr(fw_data, "__dict__")
        else {k: getattr(fw_data, k) for k in dir(fw_data) if not k.startswith("_")}
    )
    lines = [
        "/* Auto-generated from firmware/<target>/symbols.py (FW_DATA). Do not edit. */",
        "#ifndef Z52_FW_ADDRS_GEN_H",
        "#define Z52_FW_ADDRS_GEN_H",
    ]
    for key in sorted(items):
        val = items[key]
        if isinstance(val, bool) or not isinstance(val, int):
            continue
        macro = f"FW_{key}"
        suffix = "ULL" if val >= 0x10000000 else "u"
        lines.append(f"#ifndef {macro}")
        lines.append(f"#define {macro} {val:#x}{suffix}")
        lines.append("#endif")
    lines.append("#endif /* Z52_FW_ADDRS_GEN_H */")
    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_h


def emit_target_headers(target: TargetProfile, gen_dir: Path) -> tuple[Path, Path]:
    """Generate both target SSOT C headers (z52_memory_map_gen.h & z52_fw_addrs_gen.h) into gen_dir."""
    gen_dir.mkdir(parents=True, exist_ok=True)
    mm_h = write_memory_map_header(target, gen_dir / "z52_memory_map_gen.h")
    fw_h = write_fw_addrs_header(target, gen_dir / "z52_fw_addrs_gen.h")
    return mm_h, fw_h


@dataclass
class BuildContext:
    """Shared context passed to features during header generation and hook application."""

    builder: PatchBuilder
    gen_dir: Path
    enabled_features: tuple[str, ...]
    profile: str = "release"
    target: TargetProfile = field(default_factory=load_target)
    plan: BuildPlan | None = None
    ram_slots: dict[str, dict] = field(default_factory=dict)
    text_slots: TextSlotAllocator = field(default_factory=TextSlotAllocator)
    allocated_text_slots: dict[str, tuple[int, int]] = field(default_factory=dict)
    menu_items: list[dict] = field(default_factory=list)
    png_overrides: list[dict] = field(default_factory=list)
    settings: list[dict] = field(default_factory=list)
    lv_pipeline: list[dict] = field(default_factory=list)
    hook_chains: list[dict] = field(default_factory=list)
    symbols: dict[str, int] = field(default_factory=dict)

    def get_text_slot(self, owner: str, count: int) -> int:
        """Return pre-allocated start text slot from BuildPlan (forbidding undeclared secondary allocation)."""
        if owner in self.allocated_text_slots:
            start, alloc_count = self.allocated_text_slots[owner]
            if int(count) != alloc_count:
                raise ValueError(
                    f"Text slot request count mismatch for '{owner}': requested {count}, "
                    f"BuildPlan allocated {alloc_count}"
                )
            return start
        if self.plan is not None:
            raise ValueError(
                f"Undeclared text slot request '{owner}' (count={count}) during frozen BuildPlan "
                f"generation; declare it in Feature.text_slot_requests()"
            )
        return self.text_slots.reserve(owner, count)


class Feature:
    """Base class for self-contained firmware patch features."""

    name: str = ""
    domain: str = "core"
    description: str = ""
    debug_only: bool = False
    static_only: bool = False
    resident_core: bool = False
    supported_targets: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    optional_capabilities: tuple[tuple[str, str], ...] = ()
    requires: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    c_sources: tuple[Path, ...] = ()
    include_dirs: tuple[Path, ...] = ()
    patch_init_fn: str | None = None  # Private RAM setup before dynamic callbacks become visible
    tick_fn: str | None = None
    ram_bytes: int = 0
    ram_align: int = 64

    def text_slot_requests(self) -> tuple[tuple[str, int], ...]:
        """Declarative extra dynamic text slot requests allocated once in BuildPlan."""
        return ()

    def menu_items(self) -> list[PageSpec]:
        return []

    def png_overrides(self) -> tuple[PngOverride, ...] | list[PngOverride]:
        return ()

    def settings(self) -> tuple[SettingSpec, ...] | list[SettingSpec]:
        return ()

    def lv_requests(self) -> tuple[LvPipeRequest, ...] | list[LvPipeRequest]:
        return ()

    def hooks(self) -> list[HookSpec]:
        return []

    def generate_headers(self, ctx: BuildContext) -> None:
        return None

    def apply_hooks(self, ctx: BuildContext) -> None:
        return None


class PatchBuilder:
    """High-level builder combining checked Image edits, C compilation, features, and verification."""

    def __init__(
        self,
        stock_path: Path | None = None,
        aes_path: Path | None = None,
        salt_path: Path | None = None,
        *,
        target: TargetProfile | None = None,
    ) -> None:
        target = target or load_target()
        self.target = target
        stock_name = target.stock_filename or "Z5_2_0120.bin"
        self.stock_path = stock_path or (ROOT / "local" / "origin_bin" / stock_name)
        self.aes_path = aes_path or (ROOT / "local" / "keys_backup" / "z52_aes_48b.bin")
        self.salt_path = salt_path or (ROOT / "local" / "keys_backup" / "z52_sha1_salt_8b.bin")

        self.stock_raw = self.stock_path.read_bytes() if self.stock_path.is_file() else b""
        if self.aes_path.is_file() and self.salt_path.is_file() and self.stock_raw:
            self.aes_48b = self.aes_path.read_bytes()
            self.salt_8b = self.salt_path.read_bytes()
            self.pkg: Z52Package | None = Z52Package(self.stock_raw, self.aes_48b, self.salt_8b)
            eg_payload = self.pkg.eg_payload
        else:
            unpacked_eg = ROOT / "local" / "unpacked_z52" / target.stock_eg_filename
            if not unpacked_eg.is_file():
                raise FileNotFoundError(
                    f"Missing keys ({self.aes_path}) and unpacked MAIN ({unpacked_eg})"
                )
            self.aes_48b = b""
            self.salt_8b = b""
            self.pkg = None
            raw_eg = unpacked_eg.read_bytes()
            eg_payload = raw_eg[:-2] if len(raw_eg) == target.main_bytes + 2 else raw_eg

        self.img = Image(eg_payload, target=target)
        self.cave = CaveAllocator.from_target(target)
        self.ram = RamAllocator.from_target(target, allow_ext=True)
        self.symbols: dict[str, int] = dict(target.fw_funcs)
        self.modules: list[dict] = []
        self._loader_extended = False

    def ensure_loader_boundary(self) -> None:
        """Extend the cold-boot .text copy boundary to target.budgets.cave_copy_end."""
        if self._loader_extended:
            return
        copy_end = self.target.budgets.cave_copy_end
        orig_insn = self.target.loader_boundary_orig_insn
        expected_bytes = (
            struct.pack(f"<{len(orig_insn)}I", *orig_insn)
            if orig_insn
            else None
        )
        self.img.put(
            self.target.loader_boundary_va,
            movz(8, copy_end & 0xFFFF) + movk(8, (copy_end >> 16) & 0xFFFF, 16),
            f"extend .text copy boundary to {copy_end:#x} (covers cave + zeroed LUT pool, preserves state RAM)",
            expected=expected_bytes,
        )
        self._loader_extended = True

    def inject_c(
        self,
        sources: Path | list[Path],
        purpose: str,
        *,
        entry: str | None = None,
        external_symbols: dict[str, int] | None = None,
        include_dirs: list[Path] | None = None,
        align: int = 64,
        extra_flags: list[str] | None = None,
    ) -> dict[str, int]:
        """Compile C source(s), link at next cave slot, inject with zero-check, and export symbols."""
        self.ensure_loader_boundary()
        va = (self.cave.cursor + align - 1) & ~(align - 1)
        merged_syms = dict(self.symbols)
        if external_symbols:
            merged_syms.update(external_symbols)

        blob, exported, relocs = compile_and_link(
            sources,
            cave_va=va,
            limit_va=self.cave.limit_va,
            entry=entry,
            external_symbols=merged_syms,
            include_dirs=include_dirs,
            extra_flags=extra_flags,
        )
        alloc_va = self.cave.reserve(len(blob), purpose, align=align)
        require(alloc_va == va, "Cave allocator alignment mismatch")
        self.img.put(va, blob, purpose, zero=True)
        self.symbols.update(exported)
        self.modules.append(
            {
                "purpose": purpose,
                "va": hex(va),
                "bytes": len(blob),
                "entry": hex(exported[entry]) if entry else None,
                "relocations": len(relocs),
                "symbols": {k: hex(v) for k, v in sorted(exported.items())},
            }
        )
        return exported

    def hook_bl(
        self,
        call_va: int,
        orig_target_va: int,
        new_target_va: int,
        purpose: str,
        *,
        link: bool = True,
    ) -> None:
        """Replace a verified BL (link=True) or B (link=False) instruction with a branch to our trampoline."""
        self.img.put(
            call_va,
            branch(call_va, new_target_va, link=link),
            purpose,
            expected=branch(call_va, orig_target_va, link=link),
        )

    def hook_b(self, call_va: int, orig_target_va: int, new_target_va: int, purpose: str) -> None:
        """Replace a verified B tail-branch instruction with a B to our cave trampoline."""
        self.hook_bl(call_va, orig_target_va, new_target_va, purpose, link=False)

    def put_u64(self, va: int, val: int, purpose: str, *, expected: int | None = None) -> None:
        self.img.put(
            va,
            struct.pack("<Q", val),
            purpose,
            expected=struct.pack("<Q", expected) if expected is not None else None,
        )

    def put_u16(self, va: int, val: int, purpose: str, *, expected: int | None = None) -> None:
        self.img.put(
            va,
            struct.pack("<H", val),
            purpose,
            expected=struct.pack("<H", expected) if expected is not None else None,
        )

    def build_features(
        self,
        features: list[Feature],
        out_dir: Path,
        name: str,
        *,
        new_eg_name: str | None = None,
        do_not_flash_suffix: bool = True,
        dry_run: bool = False,
        eg_only: bool = False,
        profile: str = "release",
        plan: BuildPlan | None = None,
    ) -> dict:
        """Compile, link, hook, repack, and verify a resolved list of Feature instances via BuildPlan."""
        from .plan import plan_build

        if not dry_run:
            self.target.assert_flashable("build a flashable static firmware package")
        if not (dry_run or eg_only) and self.pkg is None:
            raise RuntimeError(
                "Encrypted .bin repack requires local/keys_backup/ and stock .bin "
                "(use --eg-only or --dry-run for QEMU eg2270 output)"
            )

        # 1. Freeze BuildPlan ONCE before creating any output directories or files
        active_plan = (
            plan
            if plan is not None
            else plan_build(
                features,
                mode="static",
                profile=profile,
                target=self.target,
                img=self.img,
            )
        )
        require(active_plan.mode == "static", f"PatchBuilder.build_features requires static BuildPlan, got {active_plan.mode!r}")
        require(active_plan.target == self.target, f"BuildPlan target '{active_plan.target.id}' does not match builder target '{self.target.id}'")
        require(active_plan.profile == profile, f"BuildPlan profile '{active_plan.profile}' != requested profile '{profile}'")
        if not dry_run:
            active_plan.target.assert_flashable("build a flashable static firmware package")

        gen_dir = out_dir / "gen"
        gen_dir.mkdir(parents=True, exist_ok=True)
        sdk_dir = self.target.firmware_dir or (ROOT / "firmware" / self.target.id)

        # Consume pre-allocated RAM slots verbatim from BuildPlan (no secondary allocation)
        self.ram = RamAllocator.from_target(self.target, allow_ext=True)
        for slot in active_plan.ram_layout:
            self.ram.slots[slot.owner] = slot.to_slot_dict()
        self.ram.cursor = self.ram.start_va + active_plan.ram_primary_used_bytes
        self.ram.ext_cursor = self.ram.ext_start_va + active_plan.ram_ext_used_bytes
        self.ram.patch_ext_cursor = self.ram.patch_ext_start_va + active_plan.ram_patch_ext_used_bytes
        write_ram_slots_header(self.ram.slots, gen_dir / "z52_ram_slots.h")
        emit_target_headers(self.target, gen_dir)

        seeded_text_alloc = TextSlotAllocator.from_target(self.target)
        seeded_text_alloc.cursor = active_plan.text_slot_item_next
        ctx = BuildContext(
            builder=self,
            gen_dir=gen_dir,
            enabled_features=active_plan.enabled_feature_names,
            profile=active_plan.profile,
            target=self.target,
            plan=active_plan,
            ram_slots=dict(self.ram.slots),
            text_slots=seeded_text_alloc,
            allocated_text_slots=active_plan.text_slot_map,
        )

        # 2. Consume frozen sources, includes, menus, PNG overrides, ticks, and hooks from BuildPlan
        menu_specs = list(active_plan.menu_specs)
        hook_specs = list(active_plan.hook_specs)
        tick_fns = [t.fn for t in active_plan.ticks]
        c_sources: list[Path] = list(active_plan.linked_sources)
        inc_dirs: list[Path] = [sdk_dir, *RUNTIME_INCLUDE_DIRS, gen_dir]
        seen_inc_dirs: set[Path] = {p.resolve() for p in inc_dirs}
        for inc in active_plan.include_dirs:
            rinc = inc.resolve()
            if rinc not in seen_inc_dirs:
                seen_inc_dirs.add(rinc)
                inc_dirs.append(inc)

        if active_plan.png_overrides:
            ctx.png_overrides = generate_png_overrides_header(
                list(active_plan.png_overrides), gen_dir / "z52_png_overrides_gen.h"
            )
        generate_settings_header(active_plan.settings, gen_dir / "z52_settings_gen.h")
        ctx.settings = [s.to_manifest_dict() for s in active_plan.settings]
        ctx.lv_pipeline = [r.to_manifest_dict() for r in active_plan.lv_pipeline]

        # Generate z52_dispatch.c if resident core runtime is present
        has_gate = any(bool(getattr(f, "resident_core", False)) for f in active_plan.active_feature_instances)
        if has_gate:
            disp_lines = [
                "/* Auto-generated periodic tick dispatcher. Do not edit. */",
                *[f"extern void {fn}(void);" for fn in tick_fns],
                "void z52_modules_tick(void) {",
                *[f"    {fn}();" for fn in tick_fns],
                "}",
            ]
            disp_c = gen_dir / "z52_dispatch.c"
            disp_c.write_text("\n".join(disp_lines) + "\n", encoding="utf-8")
            c_sources.append(disp_c)

        # Generate shared BL hook chains (gen/z52_hooks.c) from BuildPlan hooks
        hook_ext_syms: dict[str, int] = {}
        if hook_specs:
            hooks_c = gen_dir / "z52_hooks.c"
            ctx.hook_chains = generate_hooks_source(hook_specs, hooks_c)
            c_sources.append(hooks_c)
            for rec in ctx.hook_chains:
                hook_ext_syms[rec["orig_sym"]] = rec["orig_callee"]
                if rec.get("skip_sym"):
                    hook_ext_syms[rec["skip_sym"]] = rec["skip_va"]

        # Generate native Multi-Domain Menu tables consuming BuildPlan's pre-allocated items (NO re-allocation)
        if menu_specs:
            ctx.menu_items = generate_menu_tables_header(
                self.img,
                menu_specs,
                gen_dir / "z52_menu_gen.h",
                target=self.target,
                allocated_items=active_plan.allocated_menu_dicts,
            )

        # 3. Run per-feature build-time header generators (e.g. LUT math tables)
        for feat in active_plan.active_feature_instances:
            feat.generate_headers(ctx)

        # 4. Compile & link all enabled C sources in one pass
        if c_sources:
            entry = "z52_gate_periodic_trampoline" if has_gate else None
            exported = self.inject_c(
                c_sources,
                f"z52 runtime bundle ({', '.join(ctx.enabled_features)})",
                entry=entry,
                external_symbols=hook_ext_syms or None,
                include_dirs=inc_dirs,
            )
            ctx.symbols = exported

        # 5. Install Multi-Domain Menu .data descriptor hooks (delegated to menu_gen)
        apply_menu_hooks(self, ctx, menu_specs, target=self.target)

        # 6. Install build-time shared BL / B / b_cond_skip hook trampolines
        for rec in ctx.hook_chains:
            fn_names = [h["fn"] for h in rec["before"] + rec["after"]]
            is_link = bool(rec.get("link", True))
            kind_lbl = str(rec.get("kind", "bl" if is_link else "b_call"))
            if kind_lbl == "b_cond_skip":
                self.img.put(
                    rec["target_va"],
                    branch(rec["target_va"], ctx.symbols[rec["trampoline_sym"]], link=False),
                    f"shared b_cond_skip hook {rec['target_va_hex']} -> {rec['trampoline_sym']} ({', '.join(fn_names)})",
                    expected=struct.pack("<I", int(rec["orig_insn"])),
                )
            else:
                self.hook_bl(
                    rec["target_va"],
                    rec["orig_callee"],
                    ctx.symbols[rec["trampoline_sym"]],
                    f"shared {kind_lbl} hook {rec['target_va_hex']} -> {rec['trampoline_sym']} ({', '.join(fn_names)})",
                    link=is_link,
                )

        # 7. Apply per-feature binary hooks
        for feat in active_plan.active_feature_instances:
            feat.apply_hooks(ctx)

        plan_report = active_plan.to_manifest_dict()
        if dry_run:
            self.img.finalize()
            return {
                "name": name,
                "profile": active_plan.profile,
                "dry_run": True,
                "features": list(ctx.enabled_features),
                "cave_used_bytes": self.cave.used_bytes,
                "ram_used_bytes": self.target.budgets.core_ram_size + self.ram.used_bytes,
                "ram_slots": self.ram.slots,
                "menu_items": ctx.menu_items,
                "settings": ctx.settings,
                "png_overrides": ctx.png_overrides,
                "lv_pipeline": ctx.lv_pipeline,
                "hook_chains": ctx.hook_chains,
                "build_plan": plan_report,
                "edit_count": len(self.img.edits),
            }

        return self.build_and_verify(
            out_dir,
            name=name,
            new_eg_name=new_eg_name,
            do_not_flash_suffix=do_not_flash_suffix,
            eg_only=eg_only,
            extra_manifest={
                "profile": active_plan.profile,
                "features": list(ctx.enabled_features),
                "ram_used_bytes": self.target.budgets.core_ram_size + self.ram.used_bytes,
                "ram_slots": self.ram.slots,
                "menu_items": ctx.menu_items,
                "settings": ctx.settings,
                "png_overrides": ctx.png_overrides,
                "lv_pipeline": ctx.lv_pipeline,
                "hook_chains": ctx.hook_chains,
                "build_plan": plan_report,
            },
        )

    def build_and_verify(
        self,
        out_dir: Path,
        name: str,
        *,
        new_eg_name: str | None = None,
        do_not_flash_suffix: bool = True,
        extra_manifest: dict | None = None,
        dry_run: bool = False,
        eg_only: bool = False,
    ) -> dict:
        """Finalize MAIN image, optionally repack/verify encrypted firmware, and write manifest."""
        self.target.assert_flashable("emit a verified flashable firmware package")
        skip_repack = dry_run or eg_only
        if not skip_repack and self.pkg is None:
            raise RuntimeError(
                "Encrypted .bin repack requires local/keys_backup/ and stock .bin "
                "(use --eg-only or --dry-run for QEMU eg2270 output)"
            )
        out_dir.mkdir(parents=True, exist_ok=True)
        patched_main = self.img.finalize()

        eg_prefix = self.target.eg_prefix or "eg2270"
        stock_stem = Path(self.target.stock_filename or "Z5_2_0120.bin").stem
        eg_out = out_dir / f"{eg_prefix}_{name}.bi"
        eg_out.write_bytes(patched_main)

        pkg_out: Path | None = None
        pkg_sha: str | None = None
        verify_report: dict | None = None
        if not skip_repack:
            assert self.pkg is not None
            patched_raw = self.pkg.replace_main(patched_main, new_eg_name=new_eg_name)
            pkg_suffix = ".DO_NOT_FLASH" if do_not_flash_suffix else ""
            pkg_out = out_dir / f"{stock_stem}_{name}.bin{pkg_suffix}"
            pkg_out.write_bytes(patched_raw)
            pkg_sha = sha(patched_raw)

            allowed = [(e["offset"], e["offset"] + e["bytes"]) for e in self.img.edits]
            verify_report = verify_package_pair(
                self.stock_raw,
                patched_raw,
                self.aes_48b,
                self.salt_8b,
                allowed_main_ranges=allowed,
                expected_eg_name=new_eg_name,
            )

        manifest = {
            "name": name,
            "target": self.target.name,
            "target_id": self.target.id,
            "dry_run": dry_run,
            "eg_only": eg_only,
            "eg_output": str(eg_out),
            "eg_sha256": sha(patched_main),
            "package_output": str(pkg_out) if pkg_out is not None else None,
            "package_sha256": pkg_sha,
            "cave_used_bytes": self.cave.used_bytes,
            "state_ram_va": hex(self.target.budgets.state_ram_va),
            "state_ram_size": self.target.budgets.state_ram_size,
            **(extra_manifest or {}),
            "modules": self.modules,
            "edits": self.img.edits,
            "verification": verify_report,
        }
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest

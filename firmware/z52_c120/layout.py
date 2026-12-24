"""Layer 1: Single-source loader & validator for `firmware/z52_c120/layout.toml`."""
from __future__ import annotations

import tomllib
from pathlib import Path

LAYOUT_TOML = Path(__file__).resolve().parent / "layout.toml"

with LAYOUT_TOML.open("rb") as _fh:
    _RAW = tomllib.load(_fh)

_TARGET = _RAW["target"]
_BOUNDS = _RAW["bounds"]
_CAVE = _RAW["cave"]
_WL = _RAW["wl_patch"]
_PRI = _RAW["ram"]["primary"]
_EXT = _RAW["ram"]["ext"]
_PEXT = _RAW["ram"]["patch_ext"]
_LUT = _RAW["ram"]["lut_pool"]
_QSD = _RAW["ram"]["qsd_mailbox"]
_BUD = _RAW["budgets"]

STOCK_FILENAME: str = str(_TARGET["stock_filename"])
STOCK_EG_FILENAME: str = str(_TARGET["stock_eg_filename"])
EG_PREFIX: str = str(_TARGET["eg_prefix"])
EG_VERSION: str = str(_TARGET["eg_version"])
LOADER_BOUNDARY_VA: int = int(_TARGET["loader_boundary_va"])
LOADER_BOUNDARY_ORIG_INSN: tuple[int, ...] = tuple(int(x) for x in _TARGET["loader_boundary_orig_insn"])
STOCK_VBAR_VA: int = int(_TARGET["stock_vbar_va"])
FACE2_VA: int = int(_TARGET["face2_va"])
FACE2_SIZE: int = int(_TARGET["face2_size"])
PANEL_GUARD_VA: int = int(_TARGET["panel_guard_va"])

ROM_TEXT_BASE: int = int(_BOUNDS["rom_text_base"])
ROM_TEXT_LIMIT: int = int(_BOUNDS["rom_text_limit"])
DRAM_BASE: int = int(_BOUNDS["dram_base"])
DRAM_LIMIT: int = int(_BOUNDS["dram_limit"])
IMG_DRAM_BASE: int = int(_BOUNDS["img_dram_base"])
IMG_DRAM_LIMIT: int = int(_BOUNDS["img_dram_limit"])

CAVE_CODE_START: int = int(_CAVE["code_start"])
CAVE_CODE_LIMIT: int = int(_CAVE["code_limit"])
CAVE_COPY_END: int = int(_CAVE["copy_end"])
DRAM_ALIAS_DELTA: int = int(_CAVE["dram_alias_delta"])

WL_LOAD_VA: int = int(_WL["load_va"])
WL_CODE_MAX: int = int(_WL["code_max"])
WL_DATA_VA: int = int(_WL["data_va"])
WL_DATA_MAX: int = int(_WL["data_max"])
WL_DATA_SAFE_LIMIT: int = int(_WL["data_safe_limit"])

STATE_RAM_CODE_VA: int = int(_PRI["code_va"])
STATE_RAM_VA: int = int(_PRI["va"])
STATE_RAM_SIZE: int = int(_PRI["size"])
CORE_RAM_SIZE: int = int(_PRI["core_size"])
ISP_MIPU_RAM_VA: int = STATE_RAM_VA + int(_PRI["isp_mipu_offset"])
ISP_MIPU_RAM_SIZE: int = int(_PRI["isp_mipu_size"])
DISP_VA_RAM_VA: int = STATE_RAM_VA + int(_PRI["disp_va_offset"])
DISP_VA_RAM_SIZE: int = int(_PRI["disp_va_size"])
LOADER_RAM_VA: int = STATE_RAM_VA + int(_PRI["loader_offset"])
LOADER_RAM_SIZE: int = int(_PRI["loader_size"])
FEATURE_RAM_LIMIT_VA: int = ISP_MIPU_RAM_VA

EXT_RAM_VA: int = int(_EXT["va"])
EXT_RAM_SIZE: int = int(_EXT["size"])
UI_SHARED_RAM_SIZE: int = int(_EXT["ui_shared_size"])
UI_SHARED_RAM_VA: int = EXT_RAM_VA + EXT_RAM_SIZE - UI_SHARED_RAM_SIZE
EXT_RAM_LIMIT_VA: int = UI_SHARED_RAM_VA

# Derived automatically from `ram.patch_ext.size` (single-knob resize!)
PATCH_EXT_RAM_SIZE: int = int(_PEXT["size"])
PATCH_EXT_RAM_LIMIT_VA: int = EXT_RAM_VA
PATCH_EXT_RAM_VA: int = PATCH_EXT_RAM_LIMIT_VA - PATCH_EXT_RAM_SIZE
PATCH_EXT_RAM_CODE_VA: int = CAVE_CODE_LIMIT - PATCH_EXT_RAM_SIZE
SD_STAGING_RAM_SIZE: int = int(_PEXT.get("debug_staging_size", 0x10000))
SD_STAGING_RAM_VA: int = PATCH_EXT_RAM_LIMIT_VA - SD_STAGING_RAM_SIZE
SD_CHUNK_SIZE: int = int(_PEXT.get("sd_chunk_size", 0x40000))
PATCH_EXT_ALLOC_LIMIT_VA: int = SD_STAGING_RAM_VA
WL_EFFECTIVE_CODE_MAX: int = min(WL_CODE_MAX, PATCH_EXT_RAM_CODE_VA - WL_LOAD_VA)

QSD_MAILBOX_VA: int = int(_QSD["va"])
QSD_MAILBOX_SIZE: int = int(_QSD["size"])
QSD_VFS_VA: int = QSD_MAILBOX_VA + int(_QSD["vfs_offset"])

LUT_POOL_VA: int = int(_LUT["va"])
LUT_POOL_SIZE: int = int(_LUT["size"])


def _validate_layout() -> None:
    if (PATCH_EXT_RAM_SIZE & 0xFFF) != 0:
        raise ValueError(f"ram.patch_ext.size must be 4 KiB aligned: {PATCH_EXT_RAM_SIZE:#x}")
    if (SD_STAGING_RAM_SIZE & 0xFFF) != 0 or SD_STAGING_RAM_SIZE > PATCH_EXT_RAM_SIZE:
        raise ValueError(
            f"ram.patch_ext.debug_staging_size ({SD_STAGING_RAM_SIZE:#x}) must be 4 KiB aligned "
            f"and <= ram.patch_ext.size ({PATCH_EXT_RAM_SIZE:#x})"
        )
    if PATCH_EXT_RAM_CODE_VA <= WL_LOAD_VA:
        raise ValueError(
            f"ram.patch_ext.size ({PATCH_EXT_RAM_SIZE:#x}) leaves no WL.PATCH code space "
            f"(code_va={PATCH_EXT_RAM_CODE_VA:#x} <= wl_load_va={WL_LOAD_VA:#x})"
        )
    if PATCH_EXT_RAM_VA - PATCH_EXT_RAM_CODE_VA != DRAM_ALIAS_DELTA:
        raise ValueError(
            f"patch_ext DRAM alias mismatch: {PATCH_EXT_RAM_VA:#x} - {PATCH_EXT_RAM_CODE_VA:#x} != {DRAM_ALIAS_DELTA:#x}"
        )
    if STATE_RAM_VA - STATE_RAM_CODE_VA != DRAM_ALIAS_DELTA:
        raise ValueError(
            f"primary state RAM DRAM alias mismatch: {STATE_RAM_VA:#x} - {STATE_RAM_CODE_VA:#x} != {DRAM_ALIAS_DELTA:#x}"
        )
    # Pairwise non-overlap check across ALL cave & RW DRAM regions
    regions = sorted(
        [
            ("resident_loader_rw", CAVE_CODE_START + DRAM_ALIAS_DELTA, WL_LOAD_VA + DRAM_ALIAS_DELTA),
            ("wl_patch_code_rw", WL_LOAD_VA + DRAM_ALIAS_DELTA, PATCH_EXT_RAM_CODE_VA + DRAM_ALIAS_DELTA),
            ("patch_ext_feature_ram", PATCH_EXT_RAM_VA, PATCH_EXT_ALLOC_LIMIT_VA),
            ("sd_staging_ram", SD_STAGING_RAM_VA, PATCH_EXT_RAM_LIMIT_VA),
            ("ext_feature_ram", EXT_RAM_VA, EXT_RAM_LIMIT_VA),
            ("ui_shared_ram", UI_SHARED_RAM_VA, UI_SHARED_RAM_VA + UI_SHARED_RAM_SIZE),
            ("lut_pool", LUT_POOL_VA, LUT_POOL_VA + LUT_POOL_SIZE),
            ("qsd_mailbox", QSD_MAILBOX_VA, QSD_MAILBOX_VA + QSD_MAILBOX_SIZE),
            ("primary_core", STATE_RAM_VA, STATE_RAM_VA + CORE_RAM_SIZE),
            ("primary_feature", STATE_RAM_VA + CORE_RAM_SIZE, FEATURE_RAM_LIMIT_VA),
            ("isp_mipu_drv", ISP_MIPU_RAM_VA, ISP_MIPU_RAM_VA + ISP_MIPU_RAM_SIZE),
            ("disp_va_drv", DISP_VA_RAM_VA, DISP_VA_RAM_VA + DISP_VA_RAM_SIZE),
            ("loader_ram", LOADER_RAM_VA, LOADER_RAM_VA + LOADER_RAM_SIZE),
        ],
        key=lambda r: r[1],
    )
    for n, s, e in regions:
        if s > e:
            raise ValueError(f"Invalid region '{n}': start {s:#x} > end {e:#x}")
    for (n0, s0, e0), (n1, s1, e1) in zip(regions, regions[1:]):
        if e0 > s1:
            raise ValueError(f"Overlapping memory regions '{n0}' ({s0:#x}..{e0:#x}) and '{n1}' ({s1:#x}..{e1:#x})")


_validate_layout()

BUDGETS_SPEC: dict[str, int] = {
    "cave_code_start": CAVE_CODE_START,
    "cave_code_limit": CAVE_CODE_LIMIT,
    "cave_copy_end": CAVE_COPY_END,
    "dram_alias_delta": DRAM_ALIAS_DELTA,
    "wl_load_va": WL_LOAD_VA,
    "wl_code_max": WL_CODE_MAX,
    "wl_data_va": WL_DATA_VA,
    "wl_data_max": WL_DATA_MAX,
    "wl_data_safe_limit": WL_DATA_SAFE_LIMIT,
    "state_ram_va": STATE_RAM_VA,
    "state_ram_size": STATE_RAM_SIZE,
    "core_ram_size": CORE_RAM_SIZE,
    "feature_ram_limit_va": FEATURE_RAM_LIMIT_VA,
    "ext_ram_va": EXT_RAM_VA,
    "ext_ram_size": EXT_RAM_SIZE,
    "ext_ram_limit_va": EXT_RAM_LIMIT_VA,
    "patch_ext_ram_code_va": PATCH_EXT_RAM_CODE_VA,
    "patch_ext_ram_va": PATCH_EXT_RAM_VA,
    "patch_ext_ram_size": PATCH_EXT_RAM_SIZE,
    "patch_ext_ram_limit_va": PATCH_EXT_ALLOC_LIMIT_VA,
    "sd_staging_ram_va": SD_STAGING_RAM_VA,
    "sd_staging_ram_size": SD_STAGING_RAM_SIZE,
    "sd_chunk_size": SD_CHUNK_SIZE,
    "qsd_mailbox_va": QSD_MAILBOX_VA,
    "qsd_mailbox_size": QSD_MAILBOX_SIZE,
    "qsd_vfs_va": QSD_VFS_VA,
    "rom_text_base": ROM_TEXT_BASE,
    "rom_text_limit": ROM_TEXT_LIMIT,
    "dram_base": DRAM_BASE,
    "dram_limit": DRAM_LIMIT,
    "img_dram_base": IMG_DRAM_BASE,
    "img_dram_limit": IMG_DRAM_LIMIT,
    "stock_vbar_va": STOCK_VBAR_VA,
    "face2_va": FACE2_VA,
    "face2_size": FACE2_SIZE,
    "panel_guard_va": PANEL_GUARD_VA,
    "ui_shared_ram_va": UI_SHARED_RAM_VA,
    "ui_shared_ram_size": UI_SHARED_RAM_SIZE,
    "isp_mipu_ram_va": ISP_MIPU_RAM_VA,
    "isp_mipu_ram_size": ISP_MIPU_RAM_SIZE,
    "disp_va_ram_va": DISP_VA_RAM_VA,
    "disp_va_ram_size": DISP_VA_RAM_SIZE,
    "loader_ram_va": LOADER_RAM_VA,
    "loader_ram_size": LOADER_RAM_SIZE,
    "lut_pool_va": LUT_POOL_VA,
    "lut_pool_size": LUT_POOL_SIZE,
    "text_slot_sub_title": int(_BUD["text_slot_sub_title"]),
    "text_slot_sub_opt_base": int(_BUD["text_slot_sub_opt_base"]),
    "text_slot_item_base": int(_BUD["text_slot_item_base"]),
    "text_slot_max": int(_BUD["text_slot_max"]),
    "menu_item_id_base": int(_BUD["menu_item_id_base"]),
    "menu_list_capacity": int(_BUD["menu_list_capacity"]),
    "menu_max_options": int(_BUD["menu_max_options"]),
    "loader_max_slots": int(_BUD["loader_max_slots"]),
    "loader_max_ticks": int(_BUD["loader_max_ticks"]),
}

"""Layer 1: Pure Nikon Z5 II (C1.20) target metadata, capabilities, and resource budgets.

Contains ONLY target facts assembled from the single-source ``firmware/z52_c120/`` modules
(zero Layer-2 imports, zero duplicated address tables). Layer 2 (``z52patch/target.py``)
materializes ``Z52_C120_PROFILE`` from these constants.
"""
from __future__ import annotations

import json

from .layout import (
    BUDGETS_SPEC as Z52_C120_BUDGETS_SPEC,
    EG_PREFIX,
    EG_VERSION,
    LOADER_BOUNDARY_ORIG_INSN,
    STOCK_EG_FILENAME,
    STOCK_FILENAME,
)
from .loader_slots import LOADER_SLOT_DEFS
from .menu_catalog import (
    MENU_SUB_DOMAINS,
    MENU_TARGET_CODES,
    MENU_TARGET_META,
    MENU_VALID_TARGETS,
)
from .png_catalog import PNG_ASSET_HOOK_KEYS, PNG_ICON_GROUPS
from .settings_catalog import SETTINGS_RETIRED_KEY_IDS, SNOR_KEY_LAYOUT, SNOR_WORDS
from .symbols import (
    FIRMWARE_DIR,
    FW_DATA,
    FW_FUNCS,
    FW_HOOKS,
    LOADER_BOUNDARY_VA,
    PACKAGE_JSON,
)

_PKG_DOC = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
_MAIN_LAYOUT = _PKG_DOC["main_layout"]

TARGET_ID = "z52_c120"
TARGET_NAME = "Nikon Z5 II C1.20"

# Canonical capability tags supported by Nikon Z5 II C1.20
Z52_C120_CAPABILITIES: frozenset[str] = frozenset(
    {
        # Portable framework paths wired through TargetProfile in Batch 5
        "png_service",
        "native_menu",
        "resource_alloc",
        "loader_v3",
        "snor_settings",
        "card_cfg",
        # C1.20-specific hardware / ROM bindings (explicitly gated so non-C1.20 targets never enable silently)
        "c120_gate_core",
        "c120_lv_pipe",
        "c120_disp_va",
        "c120_isp_mipu",
        "c120_photo_fx_jpeg",
        "c120_og_nraw",
        "c120_og_h265",
        "c120_pcnnp_af",
        "c120_still_precap",
        "c120_shutter_pcm",
        "c120_ui_zh_rodata",
        "c120_nctg_meta",
    }
)

Z52_C120_TARGET_SPEC: dict[str, object] = {
    "id": TARGET_ID,
    "name": TARGET_NAME,
    "flashable": True,
    "firmware_dir": FIRMWARE_DIR,
    "package_json": PACKAGE_JSON,
    "base_va": int(_MAIN_LAYOUT["base_va"], 16),
    "data_offset": int(_MAIN_LAYOUT["data_offset"], 16),
    "data_va": int(_MAIN_LAYOUT["data_va"], 16),
    "data_bytes": int(_MAIN_LAYOUT["data_bytes"], 16),
    "main_bytes": int(_MAIN_LAYOUT["main_payload_bytes"]),
    "main_sha256": str(_MAIN_LAYOUT["main_payload_sha256"]),
    "loader_boundary_va": LOADER_BOUNDARY_VA,
    "loader_boundary_orig_insn": LOADER_BOUNDARY_ORIG_INSN,
    "stock_filename": STOCK_FILENAME,
    "stock_eg_filename": STOCK_EG_FILENAME,
    "eg_prefix": EG_PREFIX,
    "eg_version": EG_VERSION,
    "fw_funcs": FW_FUNCS,
    "fw_hooks": FW_HOOKS,
    "fw_data": FW_DATA,
    "loader_slot_defs": LOADER_SLOT_DEFS,
    "menu_valid_targets": MENU_VALID_TARGETS,
    "menu_target_codes": MENU_TARGET_CODES,
    "menu_sub_domains": MENU_SUB_DOMAINS,
    "menu_target_meta": MENU_TARGET_META,
    "png_asset_hook_keys": PNG_ASSET_HOOK_KEYS,
    "png_icon_groups": PNG_ICON_GROUPS,
    "snor_words": SNOR_WORDS,
    "snor_key_layout": SNOR_KEY_LAYOUT,
    "settings_retired_key_ids": SETTINGS_RETIRED_KEY_IDS,
    "capabilities": Z52_C120_CAPABILITIES,
    "budgets": Z52_C120_BUDGETS_SPEC,
}

"""Layer 1: Pure Nikon Z5 II (C1.20) LiveView HUD PNG icon group & hook-site catalog.

Contains ONLY target-firmware icon metadata (zero feature or business policy).
Adding a new named icon group for C1.20 requires only adding an entry here;
runtime/drivers/z52_png_service.c and z52patch/png_gen.py never need to change.
"""
from __future__ import annotations

from firmware.z52_c120.symbols import FW_HOOKS

# Physical Slot 43 call sites for fw_png_asset_get (0x40339094)
PNG_ASSET_HOOK_KEYS: tuple[str, ...] = ("png_asset_get_0", "png_asset_get_1")
PNG_ASSET_HOOK_SITES: tuple[tuple[int, int], ...] = tuple(
    (int(FW_HOOKS[k][0]), int(FW_HOOKS[k][1])) for k in PNG_ASSET_HOOK_KEYS
)

# Canonical Z5 II C1.20 LiveView HUD PNG icon groups.
#   - kind == "exact_pair":     scalar solid_id / outline_id (plus Layer-1 C macros from z52_hud_addrs.h)
#   - kind == "u16_table_pair": ROM u16 tables solid_tbl_va / outline_tbl_va of length count
PNG_ICON_GROUPS: dict[str, dict[str, object]] = {
    "nlog": {
        "kind": "exact_pair",
        "solid_id": 2681,
        "outline_id": 2682,
        "solid_macro": "FW_ICON_NLOG_SOLID",
        "outline_macro": "FW_ICON_NLOG_OUTLINE",
    },
    "assist": {
        "kind": "exact_pair",
        "solid_id": 2724,
        "outline_id": 2725,
        "solid_macro": "FW_ICON_ASSIST_SOLID",
        "outline_macro": "FW_ICON_ASSIST_OUTLINE",
    },
    "picture_control": {
        "kind": "u16_table_pair",
        "solid_tbl_va": 0x429BE3DC,
        "outline_tbl_va": 0x429BE530,
        "count": 170,
        "solid_tbl_macro": "FW_HUD_PC_SOLID_TBL_VA",
        "outline_tbl_macro": "FW_HUD_PC_OUTLINE_TBL_VA",
        "count_macro": "FW_HUD_PC_ICON_COUNT",
    },
}

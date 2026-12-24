"""Pure Nikon Z5 II (C1.20) native menu target & leaf sub-page catalog.

Contains ONLY target-firmware UI metadata (no feature or business logic).
Adding support for a new native Nikon menu page requires only adding an entry
here — runtime/z52_menu_kit.c and z52patch/builder.py never need to change.
"""
from __future__ import annotations

from firmware.z52_c120.symbols import FW_DATA

MENU_VALID_TARGETS = ("photo", "video", "setup", "custom", "camera_sounds")

MENU_TARGET_CODES = {
    "photo": "Z52_MENU_TARGET_PHOTO",
    "video": "Z52_MENU_TARGET_VIDEO",
    "setup": "Z52_MENU_TARGET_SETUP",
    "custom": "Z52_MENU_TARGET_CUSTOM",
    "camera_sounds": "Z52_MENU_TARGET_CAM_SOUNDS",
}

# Domain-isolated unused leaf sub-pages (sidebar icon is determined by Page ID range)
MENU_SUB_DOMAINS: dict[str, dict] = {
    "photo": {
        "code": "Z52_SUB_DOMAIN_PHOTO",
        "page_id": FW_DATA.SUB_PHOTO_PAGE_ID,
        "page_va": FW_DATA.SUB_PHOTO_PAGE_VA,
        "entry_ptr_va": FW_DATA.SUB_PHOTO_ENTRY_PTR_VA,
        "fw_entry_key": "fw_sub_photo_entry",
        "fw_ok_key": "fw_sub_photo_ok",
        "hook_entry_sym": "z52_menu_sub_photo_entry",
        "ok_trans_sym": "z52_menu_ok_photo",
    },
    "video": {
        "code": "Z52_SUB_DOMAIN_VIDEO",
        "page_id": FW_DATA.OPEN_SUBPAGE,
        "page_va": FW_DATA.SUB_PAGE_VA,
        "entry_ptr_va": FW_DATA.SUB_ENTRY_PTR_VA,
        "fw_entry_key": "fw_sub_entry",
        "fw_ok_key": "fw_sub_ok",
        "hook_entry_sym": "z52_menu_sub_entry",
        "ok_trans_sym": "z52_menu_ok_video",
    },
    "custom": {
        "code": "Z52_SUB_DOMAIN_CUSTOM",
        "page_id": FW_DATA.SUB_CUSTOM_PAGE_ID,
        "page_va": FW_DATA.SUB_CUSTOM_PAGE_VA,
        "entry_ptr_va": FW_DATA.SUB_CUSTOM_ENTRY_PTR_VA,
        "fw_entry_key": "fw_sub_custom_entry",
        "fw_ok_key": "fw_sub_custom_ok",
        "hook_entry_sym": "z52_menu_sub_custom_entry",
        "ok_trans_sym": "z52_menu_ok_custom_dom",
    },
    "setup": {
        "code": "Z52_SUB_DOMAIN_SETUP",
        "page_id": FW_DATA.SUB_SETUP_PAGE_ID,
        "page_va": FW_DATA.SUB_SETUP_PAGE_VA,
        "entry_ptr_va": FW_DATA.SUB_SETUP_ENTRY_PTR_VA,
        "fw_entry_key": "fw_sub_setup_entry",
        "fw_ok_key": "fw_sub_setup_ok",
        "hook_entry_sym": "z52_menu_sub_setup_entry",
        "ok_trans_sym": "z52_menu_ok_setup",
    },
}

# Supported parent menu tables where features can declaratively insert MenuItemSpec rows
MENU_TARGET_META: dict[str, dict] = {
    "photo": {
        "label": "Photo Shooting Menu (0x01A)",
        "sub_domain": "photo",
        "stock_count": FW_DATA.STOCK_PHOTO_COUNT,
        "rows_ptr_va": FW_DATA.PHOTO_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.PHOTO_EVENTS_PTR_VA,
        "count_va": FW_DATA.PHOTO_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_PHOTO_ROWS,
        "stock_events": FW_DATA.STOCK_PHOTO_EVENTS,
        "entry_ptr_va": FW_DATA.PHOTO_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.PHOTO_REFRESH_PTR_VA,
        "fw_entry_key": "fw_photo_entry",
        "fw_refresh_key": "fw_photo_refresh",
        "tpl_row_idx": 8,          # Tone mode (0x2c83, flags=0x10104d, opens 0x2c)
        "tpl_open_page": 0x2C,
        "unhide_custom_on_entry": False,
        "rows_sym": "z52_menu_photo_rows",
        "events_sym": "z52_menu_photo_events",
        "hook_entry_sym": "z52_menu_photo_entry",
        "hook_refresh_sym": "z52_menu_photo_refresh",
        "has_macro": "Z52_MENU_HAS_PHOTO",
        "total_macro": "Z52_MENU_PHOTO_TOTAL_ROWS",
    },
    "video": {
        "label": "Video Recording Menu (0x105)",
        "sub_domain": "video",
        "stock_count": FW_DATA.STOCK_VIDEO_COUNT,
        "rows_ptr_va": FW_DATA.VIDEO_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.VIDEO_EVENTS_PTR_VA,
        "count_va": FW_DATA.VIDEO_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_VIDEO_ROWS,
        "stock_events": FW_DATA.STOCK_VIDEO_EVENTS,
        "entry_ptr_va": FW_DATA.VIDEO_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.VIDEO_REFRESH_PTR_VA,
        "fw_entry_key": "fw_video_entry",
        "fw_refresh_key": "fw_video_refresh",
        "tpl_row_idx": 9,          # Stock Video quality N-RAW (0x3011, flags=0x10104d, opens 0x114)
        "tpl_open_page": FW_DATA.OPEN_SUBPAGE,
        "restore_stock_sub_row": 9,
        "unhide_custom_on_entry": False,
        "rows_sym": "z52_menu_rows",
        "events_sym": "z52_menu_events",
        "hook_entry_sym": "z52_menu_video_entry",
        "hook_refresh_sym": "z52_menu_video_refresh",
        "has_macro": "Z52_MENU_HAS_VIDEO",
        "total_macro": "Z52_MENU_TOTAL_ROWS",
    },
    "custom": {
        "label": "Custom Settings Menu a..g (0x18A)",
        "sub_domain": "custom",
        "stock_count": FW_DATA.STOCK_CUSTOM_LIST_COUNT,
        "rows_ptr_va": FW_DATA.CUSTOM_LIST_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.CUSTOM_LIST_EVENTS_PTR_VA,
        "count_va": FW_DATA.CUSTOM_LIST_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_CUSTOM_LIST_ROWS,
        "stock_events": FW_DATA.STOCK_CUSTOM_LIST_EVENTS,
        "entry_ptr_va": FW_DATA.CUSTOM_LIST_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.CUSTOM_LIST_REFRESH_PTR_VA,
        "fw_entry_key": "fw_custom_list_entry",
        "fw_refresh_key": "fw_custom_list_refresh",
        "tpl_row_idx": 87,         # Brightness info display (0x34b2, flags=0x101849, r7=0x130013, opens 0x220)
        "tpl_open_page": 0x220,
        # Relocate unused stock hidden g-category placeholder (row 76, item 0x344E) so
        # 0x18A's 0x429E400C lookup table resolves cat=g (native "g Video" title bar!)
        "reuse_hidden_items": ((76, 0x344E),),
        "unhide_custom_on_entry": True,
        "hide_badge_on_refresh": True,
        "rows_sym": "z52_menu_custom_rows",
        "events_sym": "z52_menu_custom_events",
        "hook_entry_sym": "z52_menu_custom_entry",
        "hook_refresh_sym": "z52_menu_custom_refresh",
        "has_macro": "Z52_MENU_HAS_CUSTOM",
        "total_macro": "Z52_MENU_CUSTOM_TOTAL_ROWS",
    },
    "camera_sounds": {
        "label": "Setup -> Camera Sounds (0x2D5)",
        "sub_domain": "setup",
        "stock_count": FW_DATA.STOCK_CAMERA_SOUNDS_COUNT,
        "rows_ptr_va": FW_DATA.CAMERA_SOUNDS_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.CAMERA_SOUNDS_EVENTS_PTR_VA,
        "count_va": FW_DATA.CAMERA_SOUNDS_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_CAMERA_SOUNDS_ROWS,
        "stock_events": FW_DATA.STOCK_CAMERA_SOUNDS_EVENTS,
        "entry_ptr_va": FW_DATA.CAMERA_SOUNDS_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.CAMERA_SOUNDS_REFRESH_PTR_VA,
        "fw_entry_key": "fw_camera_sounds_entry",
        "fw_refresh_key": "fw_camera_sounds_refresh",
        "tpl_row_idx": 2,          # Stock hidden Shutter sound type (0x39cd, flags=0x10104d, opens 0x2d7)
        "tpl_open_page": FW_DATA.SUB_SETUP_PAGE_ID,
        "force_r10": 0x2,          # Match Beep on/off row height/style
        "unhide_custom_on_entry": True,
        "rows_sym": "z52_menu_cam_sounds_rows",
        "events_sym": "z52_menu_cam_sounds_events",
        "hook_entry_sym": "z52_menu_cam_sounds_entry",
        "hook_refresh_sym": "z52_menu_cam_sounds_refresh",
        "has_macro": "Z52_MENU_HAS_CAM_SOUNDS",
        "total_macro": "Z52_MENU_CAM_SOUNDS_TOTAL_ROWS",
    },
    "setup": {
        "label": "Setup Menu (0x297)",
        "sub_domain": "setup",
        "stock_count": FW_DATA.STOCK_SETUP_COUNT,
        "rows_ptr_va": FW_DATA.SETUP_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.SETUP_EVENTS_PTR_VA,
        "count_va": FW_DATA.SETUP_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_SETUP_ROWS,
        "stock_events": FW_DATA.STOCK_SETUP_EVENTS,
        "entry_ptr_va": FW_DATA.SETUP_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.SETUP_REFRESH_PTR_VA,
        "fw_entry_key": "fw_setup_entry",
        "fw_refresh_key": "fw_setup_refresh",
        "tpl_row_idx": 30,         # Camera sounds (0x37ba, opens 0x2d5)
        "tpl_open_page": 0x2D5,
        "unhide_custom_on_entry": False,
        "rows_sym": "z52_menu_setup_rows",
        "events_sym": "z52_menu_setup_events",
        "hook_entry_sym": "z52_menu_setup_entry",
        "hook_refresh_sym": "z52_menu_setup_refresh",
        "has_macro": "Z52_MENU_HAS_SETUP",
        "total_macro": "Z52_MENU_SETUP_TOTAL_ROWS",
    },
}

#include "z52_menu_kit.h"
#include "z52_png_service.h"
#include "z52_ui_bar_pngs_gen.h"

/*
 * Pure read-only native Slot 43 PNG selector for menu row bars & stock toggles (v3).
 *
 * When a custom sub-page with row bars/toggles is active (z52_ui_ram()->bar_active == 1):
 *   - SEGMENTS / RADIO rows resolve virtual icon IDs 0x1324..0x1329 to crisp 108x36
 *     GRAY8 rounded small-block PNGs composited natively by Nikon's menu engine.
 *   - TOGGLE rows dynamically look up Nikon's genuine 4-state stock ROM RGBA toggle
 *     icons (ON / ON_DIM / OFF / OFF_DIM) from FW_PNG_ASSET_TABLE_PTR_VA at runtime
 *     (zero ROM asset bytes redistributed in WL.PATCH).
 * Everywhere else in the camera (bar_active == 0), returns untouched for 100% stock passthrough.
 *
 * ZERO writable .data/.bss, ZERO heap, ZERO libc.
 */

void z52_ui_bar_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    if (!req || !res) {
        return;
    }
    const z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!r->bar_active) {
        return;
    }
    int32_t row = -1;
    for (uint32_t i = 0u; i < Z52_UI_BAR_ICON_SLOTS; i++) {
        if (req->icon_id == (int32_t)k_z52_ui_bar_icon_ids[i]) {
            row = (int32_t)i;
            break;
        }
    }
    if (row < 0) {
        return;
    }
    z52_ui_row_bar_t bar = {0};
    if (!z52_menu_query_row_bar((uint32_t)row, &bar) || bar.mode == Z52_UI_BAR_NONE) {
        return;
    }
    const uint8_t *png_data = (const uint8_t *)0;
    uint32_t png_size = 0u;
    uint16_t png_flags = (uint16_t)FW_PNG_ASSET_FLAGS_GRAY8;
    if (bar.mode == (uint8_t)Z52_UI_BAR_TOGGLE) {
        uint32_t stock_id = (bar.value != 0u)
            ? (bar.disabled ? (uint32_t)FW_ICON_MENU_TOGGLE_ON_DIM  : (uint32_t)FW_ICON_MENU_TOGGLE_ON)
            : (bar.disabled ? (uint32_t)FW_ICON_MENU_TOGGLE_OFF_DIM : (uint32_t)FW_ICON_MENU_TOGGLE_OFF);
        if (!z52_png_lookup_stock_asset(stock_id, &png_data, &png_size, &png_flags)) {
            return;
        }
    } else {
        uint8_t eff_mode = bar.disabled ? (uint8_t)Z52_UI_BAR_SEGMENTS : bar.mode;
        uint8_t eff_val  = bar.disabled ? 0u : bar.value;
        if (!z52_ui_bar_lookup_png(eff_mode, eff_val, bar.count, &png_data, &png_size)) {
            return;
        }
    }
    res->png_data     = png_data;
    res->png_size     = png_size;
    res->flags        = png_flags;
    res->replace      = 1u;
    res->bypass_cache = 1u;
}

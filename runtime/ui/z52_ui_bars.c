#include "z52_menu_kit.h"
#include "z52_png_service.h"
#include "z52_ui_bar_pngs_gen.h"

/*
 * Pure read-only native Slot 43 PNG selector for adaptive small-block menu row bars (v3).
 *
 * When a custom sub-page with row bars is active (z52_ui_ram()->bar_active == 1),
 * virtual icon IDs Z52_UI_BAR_ICON_BASE..+5 (rows 0..5) resolve to crisp 108x36
 * GRAY8 rounded small-block PNGs composited natively by Nikon's menu engine
 * (automatic white/black/disabled tinting, zero VSYNC race, zero tick overhead).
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
    uint8_t eff_mode = bar.disabled ? (uint8_t)Z52_UI_BAR_SEGMENTS : bar.mode;
    uint8_t eff_val  = bar.disabled ? 0u : bar.value;
    if (!z52_ui_bar_lookup_png(eff_mode, eff_val, bar.count, &png_data, &png_size)) {
        return;
    }
    res->png_data     = png_data;
    res->png_size     = png_size;
    res->flags        = (uint16_t)FW_PNG_ASSET_FLAGS_GRAY8;
    res->replace      = 1u;
    res->bypass_cache = 1u;
}

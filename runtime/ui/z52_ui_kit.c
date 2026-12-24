#include "z52_ui_kit.h"

/* ---- 1. UI Formatting Helpers (string primitives live in runtime/services/z52_str.c) ---- */

uint32_t z52_ui_format_bar(char *dst, uint32_t cap, uint32_t filled, uint32_t total, uint32_t lang) {
    if (!dst || cap == 0u) return 0u;
    if (total > 8u) total = 8u;
    if (filled > total) filled = total;
    const char *on_tok = (lang == FW_LANG_ZH) ? "★" : "#";
    (void)z52_strlcpy(dst, "[ ", cap);
    for (uint32_t i = 0u; i < total; i++) {
        (void)z52_strlcat(dst, (i < filled) ? on_tok : "-", cap);
        (void)z52_strlcat(dst, " ", cap);
    }
    return z52_strlcat(dst, "]", cap);
}

/* The formatter returns an empty string for unavailable slots. Freeze the
 * mapping until the next open so a rescan cannot redirect a pending pick. */
void z52_ui_pager_open(const z52_ui_pager_desc_t *desc) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->pager_owner = desc;
    r->count = r->cursor = 0u;
    uint32_t active = desc->get_active();
    for (uint32_t i = 0; i < desc->total_items && i < sizeof(r->slots); ++i) {
        desc->format_item(i, r->row_buf, sizeof(r->row_buf));
        if (!r->row_buf[0]) continue;
        if (i == active) r->cursor = r->count;
        r->slots[r->count++] = (uint8_t)i;
    }
}

void z52_ui_pager_pick(const z52_ui_pager_desc_t *desc, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->pager_owner == desc && row < r->count)
        desc->on_select(r->slots[row]);
}

const char *z52_ui_pager_row_label(const z52_ui_pager_desc_t *desc, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->pager_owner != desc || row >= r->count) return NULL;
    desc->format_item(r->slots[row], r->row_buf, sizeof(r->row_buf));
    return r->row_buf;
}

void z52_ui_ensure_asset_dirs(uint32_t bit, const char *import_dir, const char *lib_dir) {
    z52_ui_shared_ram_t *ram = z52_ui_ram();
    if ((ram->dirs_init_mask & bit) != 0u) return;
    if (z52_fs_is_recording_active() || !z52_fs_is_mounted()) return;
    int32_t r1 = import_dir ? z52_fs_mkdir_p(import_dir, 0) : Z52_FS_OK;
    int32_t r2 = lib_dir    ? z52_fs_mkdir_p(lib_dir, 0)    : Z52_FS_OK;
    if (r1 == Z52_FS_OK && r2 == Z52_FS_OK) {
        ram->dirs_init_mask |= bit;
    }
}

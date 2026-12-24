#ifndef Z52_UI_KIT_H
#define Z52_UI_KIT_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"
#include "z52_str.h"
#include "z52_i18n.h"
#include "z52_view_stack.h"

/*
 * Reusable Model/View + View-Stack UI Kit & Generic Asset Manager for Z5 II C1.20.
 *
 * Pure read-only code module: ZERO writable .data/.bss sections, ZERO heap, ZERO libc.
 * Session RAM lives in the dedicated 16 KiB Layer-2 region at Z52_UI_SHARED_RAM_VA
 * (0x0A1659C000..0x0A1659FFFF), zeroed automatically on cold boot & warm resume.
 *
 * Provides:
 *   1. Name optimization helpers:
 *        - z52_ui_format_name()     : sanitize, strip extension, middle-ellipsis <= 23 chars
 *        - z52_ui_make_short_name() : <= 6 char parent right-column badge
 *   2. Compact selector and manager lists with physical slot IDs.
 */
#define Z52_UI_ROW_TEXT_CAP         96u
#define Z52_UI_EXT_TEXT_SLOTS       75u /* slots 105..179: subtitle + 64 list rows + sub_title + 9 opt rows */
#define Z52_UI_EXT_TEXT_MAX_U16     40u /* 40 UTF-16LE BMP code units + NUL (82 B/slot) */
#define Z52_UI_DISPLAY_NAME_MAX     23u
#define Z52_UI_SHORT_NAME_MAX       6u
#define Z52_UI_MAX_DIR_FILES        64u

/* ---- 1. Name Sanitization & Middle-Ellipsis Helpers (backed by runtime/services/z52_str) ---- */

static inline uint32_t z52_ui_strlcpy(char *dst, const char *src, uint32_t cap) {
    return z52_strlcpy(dst, src, cap);
}

static inline uint32_t z52_ui_strlcat(char *dst, const char *src, uint32_t cap) {
    return z52_strlcat(dst, src, cap);
}

static inline uint32_t z52_ui_fmt_u32(char *dst, uint32_t cap, uint32_t val, uint32_t min_digits) {
    return z52_fmt_u32(dst, cap, val, min_digits);
}

/* Format segmented graphical progress bar: ZH "[ ★ ★ - ]", EN "[ # # - ]" */
uint32_t z52_ui_format_bar(char *dst, uint32_t cap, uint32_t filled, uint32_t total, uint32_t lang);

static inline void z52_ui_format_name(
    const char *raw, char *out, uint32_t out_cap, uint32_t max_len, int strip_ext) {
    z52_format_display_name(raw, out, out_cap, max_len, strip_ext);
}

static inline void z52_ui_make_short_name(const char *display_name, char *out, uint32_t out_cap) {
    z52_make_short_name(display_name, out, out_cap);
}

/* ---- 2. Scrolling Selector Model (for 16-slot Photo LUT / Video LUT / Shutter Sound) ---- */

typedef struct z52_ui_pager_desc {
    uint32_t    total_items; /* e.g. 17 for OFF + Slots 1..16 */
    uint32_t  (*get_active)(void);
    void      (*on_select)(uint32_t item_idx);
    void      (*format_item)(uint32_t item_idx, char *out, uint32_t cap);
} z52_ui_pager_desc_t;

void        z52_ui_pager_open(const z52_ui_pager_desc_t *desc);
void        z52_ui_pager_pick(const z52_ui_pager_desc_t *desc, uint32_t row);
const char *z52_ui_pager_row_label(const z52_ui_pager_desc_t *desc, uint32_t row);

/* ---- 3. Generic Import / Delete Asset Manager ---- */

typedef struct {
    const char *label;
    uint32_t value;
    const char *label_zh;
} z52_import_option_t;

typedef struct z52_asset_mgr_desc {
    const char *import_dir;          /* e.g. "IMPORT\\PHOTO" */
    const char *ext_filter;          /* e.g. ".cube" or ".wav" */
    uint32_t    slot_min;            /* First writable slot (Photo=1, Video=2, Sound=4) */
    uint32_t    slot_max;            /* Last writable slot (16) */
    /* Query slot occupancy (returns 1 if occupied, 0 if empty) and fill name buf. */
    int       (*get_slot_info)(uint32_t slot, char *name_out, uint32_t name_cap);
    /* Import file from `drive` ("A"/"B"/"Q") + `rel_path` into `slot`. Returns 0 on OK, < 0 on err. */
    int32_t   (*import_file)(const z52_fs_dir_item_t *item, char drive, uint32_t slot, uint32_t option);
    /* Delete managed library slot (NEVER touches source file). Returns 0 on OK, < 0 on err. */
    int32_t   (*delete_slot)(uint32_t slot);
    /* Optional hook called before Home opens (e.g. scan library slots). */
    void      (*on_prepare)(void);
    /* Optional per-file choice before the target slot. */
    const char *option_title;
    const char *option_title_zh;
    const z52_import_option_t *options;
    uint32_t option_count;
} z52_asset_mgr_desc_t;

void        z52_ui_ensure_asset_dirs(uint32_t bit, const char *import_dir, const char *lib_dir);

/* ---- Shared Session RAM (16 KiB at Z52_UI_SHARED_RAM_VA) ---- */

typedef struct z52_ui_shared_ram {
    /* 8-byte pad so font_recs aligns to FW_FONT_CACHE_VA (0x...8) mod 16 */
    uint64_t _font_cache_align_pad;
    /* 16-byte stride font cache records (EN/ZH label, title & ZH value styles) */
    uint64_t font_recs[6][2];
    const z52_ui_pager_desc_t *pager_owner;
    const z52_asset_mgr_desc_t *am_owner;
    uint32_t count, cursor;
    uint32_t am_selected_file, am_file_count;
    uint32_t home_row, new_slot, option_row, dirs_init_mask;
    uint32_t active_lang;
    uint8_t  am_pop_to_home;
    uint8_t  confirm_popup_active;
    uint8_t  confirm_sub_domain;
    uint8_t  bar_active;
    uint8_t  bar_item_idx;
    uint8_t  _pad_bar[3];
    uint64_t bar_window;
    uint8_t slots[17];
    char am_drive;
    char am_status[Z52_UI_ROW_TEXT_CAP];
    char confirm_prompt[Z52_UI_ROW_TEXT_CAP]; /* bilingual prompt shown in native 0x021 Yes/No popup */
    char row_buf[Z52_UI_ROW_TEXT_CAP];      /* consumed immediately by fw_text_store_utf8 */
    char title_buf[Z52_UI_ROW_TEXT_CAP];    /* bilingual title/status formatting buffer */
    char subtitle_buf[Z52_UI_ROW_TEXT_CAP]; /* bilingual subtitle formatting buffer */
    char value_buf[Z52_UI_ROW_TEXT_CAP];    /* bilingual parent right-value buffer */
    /* Cached directory listing (64 x 88 B = 5,632 B) */
    z52_fs_dir_item_t dir_items[Z52_UI_MAX_DIR_FILES];
    /* Extended UTF-16LE buffers for sub-page slots 105..179 (75 x 82 B = 6,150 B) */
    uint16_t ext_u16_buf[Z52_UI_EXT_TEXT_SLOTS][Z52_UI_EXT_TEXT_MAX_U16 + 1u];
    /* Enhanced 8-layer ViewStack + edit/confirm state (336 B; total <= 16 KiB) */
    z52_view_stack_t view_stack;
} z52_ui_shared_ram_t;

_Static_assert((offsetof(z52_ui_shared_ram_t, font_recs) & 15u) == 8u,
               "font_recs must match FW_FONT_CACHE_VA (0x...8 mod 16) alignment");
#ifdef FW_FONT_CACHE_VA
_Static_assert((offsetof(z52_ui_shared_ram_t, font_recs) & 15u) == (uint32_t)(FW_FONT_CACHE_VA & 15ULL),
               "font_recs must match FW_FONT_CACHE_VA (mod 16) alignment");
#endif
_Static_assert(sizeof(z52_ui_shared_ram_t) <= Z52_UI_SHARED_RAM_SIZE,
               "z52_ui_shared_ram_t (including 8-layer ViewStack & bilingual cache) must fit in 16 KiB Z52_UI_SHARED_RAM_VA");

static inline z52_ui_shared_ram_t *z52_ui_ram(void) {
    return (z52_ui_shared_ram_t *)(uintptr_t)Z52_UI_SHARED_RAM_VA;
}

static inline z52_view_stack_t *z52_ui_view_stack(void) {
    return &z52_ui_ram()->view_stack;
}

#endif /* Z52_UI_KIT_H */

#ifndef Z52_WIDGETS_H
#define Z52_WIDGETS_H

#include <stdint.h>
#include "z52_i18n.h"
#include "z52_ui_kit.h"
#include "z52_view_stack.h"

/*
 * Declarative UI Widgets & Unified View Snapshot Contract (v3 Batch 6b).
 *
 * Pure read-only code module (ZERO writable .data/.bss, ZERO heap, ZERO libc,
 * ZERO native firmware window offsets or fw_text_* calls).
 *
 * Every declarative widget exposes a z52_widget_page_t (embedding z52_view_page_desc_t
 * as its first member) and builds a uniform z52_ui_view_snapshot_t for the native
 * rendering adapter (runtime/z52_menu_kit.c).
 */

#define Z52_UI_BAR_NONE      0u
#define Z52_UI_BAR_SEGMENTS  1u /* Cumulative rounded small blocks (0..value-1 lit) */
#define Z52_UI_BAR_RADIO     2u /* Discrete rounded small blocks (active index 0..count-1 lit) */
#define Z52_UI_BAR_TOGGLE    3u /* Stock Nikon right-aligned pill toggle switch (0=OFF, 1=ON) */

typedef struct z52_ui_row_bar {
    uint8_t mode;     /* Z52_UI_BAR_* */
    uint8_t value;    /* SEGMENTS: filled count 0..count; RADIO: selected idx 0..count-1 */
    uint8_t count;    /* Total adaptive block count (2..8) */
    uint8_t disabled; /* 1 = dimmed inactive row */
} z52_ui_row_bar_t;

typedef struct z52_ui_view_snapshot {
    const char *title;           /* UTF-8 title or status banner override */
    const char *subtitle;        /* Optional UTF-8 context/hint line, or NULL */
    uint16_t    row_count;       /* Visible valid rows (0..Z52_UI_MAX_DIR_FILES) */
    uint16_t    cursor;          /* Active selected row */
    int32_t     checked_row;     /* >= 0 for native checkmark, -1 for none */
    uint8_t     stays_on_pick;   /* 0 = close sub-page on OK/Right/Touch; 1 = stay on sub-page */
    uint8_t     intercepts_back; /* 1 = route Left/Back to ViewStack pop/cancel */
    uint8_t     intercepts_dial; /* 1 = route Main/Sub dial (0x2C9..0x2CC) to ViewStack ADJUST */
    uint8_t     show_chevrons;   /* 1 = show trailing '>' chevron on branch rows */
    const char *(*format_row)(
        const z52_view_stack_t *vs,
        const z52_view_frame_t *frame,
        uint32_t row,
        uint32_t lang,
        char *buf,
        uint32_t cap,
        const void *ctx);
    uint8_t (*is_row_disabled)(uint32_t row, const void *ctx);
    uint8_t (*get_row_bar)(uint32_t row, const void *ctx, z52_ui_row_bar_t *out);
    const void *row_ctx;
} z52_ui_view_snapshot_t;

typedef struct z52_widget_page {
    z52_view_page_desc_t base;
    void (*build_snapshot)(
        const z52_view_stack_t *vs,
        const z52_view_frame_t *frame,
        uint32_t lang,
        const void *ctx,
        z52_ui_view_snapshot_t *out);
} z52_widget_page_t;

/* ---- 1. Choice / Toggle Widget ---- */

typedef struct z52_widget_choice {
    z52_bilingual_text_t        title;
    const z52_bilingual_text_t *options;
    const z52_bilingual_text_t *short_options;
    uint32_t                    option_count;
    uint32_t                  (*get_value)(void);
    void                      (*on_pick)(uint32_t idx);
    const char               *(*get_short_label)(uint32_t idx);
    z52_bilingual_text_t        confirm_prompt; /* Optional: non-empty en triggers native 0x021 Yes/No popup */
    const z52_ui_row_bar_t     *row_bars;       /* Optional: per-row adaptive block indicator descriptors */
} z52_widget_choice_t;

/* ---- 2. Multi-Row Parameter Panel Widget (composed of declarative Row Controls) ---- */

#define Z52_PANEL_ROW_STEPPER 0u /* Clamped 0..count-1 + SEGMENTS bar (filled = val + 1) */
#define Z52_PANEL_ROW_RADIO   1u /* Cyclic  0..count-1 + RADIO bar (0 = OFF dim, >0 = active block) */
#define Z52_PANEL_ROW_TOGGLE  2u /* Binary 0/1 switch: omits ON/OFF text, right-aligned stock toggle icon */

typedef struct z52_panel_row_desc {
    z52_bilingual_text_t        label;        /* Bilingual row property name, e.g. {"强度", "Strength"} */
    const z52_bilingual_text_t *value_labels; /* Bilingual value names [0..count-1] */
    uint8_t                     kind;         /* Z52_PANEL_ROW_STEPPER | Z52_PANEL_ROW_RADIO */
    uint8_t                     count;        /* Value & adaptive bar block count (2..8) */
    uint8_t                     _pad[2];
    uint32_t                  (*get_val)(void);
    void                      (*set_val)(uint32_t val);
    uint8_t                   (*is_disabled)(void); /* Optional dynamic disable predicate */
} z52_panel_row_desc_t;

typedef struct z52_widget_panel {
    z52_bilingual_text_t        title;
    const z52_panel_row_desc_t *rows;
    const z52_bilingual_text_t *short_options;   /* Optional parent right-value table indexed by get_value() */
    uint32_t                    row_count;
    uint32_t                    short_count;
    uint32_t                  (*get_value)(void);
    const char               *(*get_short_label)(uint32_t val);
} z52_widget_panel_t;

/* ---- 3. Dynamic Scrolling List Widget ---- */

typedef struct z52_widget_list {
    z52_bilingual_text_t        title;
    const z52_bilingual_text_t *fallback_options;
    const z52_bilingual_text_t *fallback_shorts;
    uint32_t                    capacity;
    uint32_t                  (*get_value)(void);
    void                      (*on_pick)(uint32_t row);
    void                      (*on_open)(void);
    const char               *(*get_option_label)(uint32_t row);
    const char               *(*get_short_label)(uint32_t val);
} z52_widget_list_t;

/* ---- 4. Reusable SD FilePicker Widget ---- */

typedef struct z52_widget_file_picker {
    z52_bilingual_text_t title;
    const char          *dir;
    const char          *ext_filter;
    z52_view_result_t  (*on_file_picked)(
        uint32_t idx, const z52_fs_dir_item_t *item, char drive, const void *user_ctx);
    const void          *user_ctx;
} z52_widget_file_picker_t;

/* ---- 5. Multi-Layer Asset Manager Orchestrator (composes FilePicker + Confirm + Slots) ---- */

typedef struct z52_widget_asset_mgr {
    z52_bilingual_text_t        title;
    const z52_asset_mgr_desc_t *desc;
} z52_widget_asset_mgr_t;

/* Built-in pure-RO declarative widget page descriptors */
extern const z52_widget_page_t k_z52_widget_choice_page;
extern const z52_widget_page_t k_z52_widget_panel_page;
extern const z52_widget_page_t k_z52_widget_list_page;
extern const z52_widget_page_t k_z52_widget_file_picker_page;
extern const z52_widget_page_t k_z52_widget_am_home_page;

/* Reusable FilePicker helpers (runtime/ui/widgets/file_picker.c) */
uint32_t z52_ui_file_picker_scan(const char *dir, const char *ext_filter);
void     z52_ui_file_picker_format_name(const char *name, char *buf, uint32_t cap);
void     z52_ui_file_picker_format_dir(const char *dir, char *buf, uint32_t cap);

/* Parent-row right-column summary formatters (one per widget type) */
const char *z52_widget_choice_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap);
const char *z52_widget_panel_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap);
const char *z52_widget_list_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap);
const char *z52_widget_am_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap);

/* Query uniform view snapshot for the current top ViewStack frame */
int z52_widget_build_top_snapshot(
    const z52_view_stack_t *vs,
    uint32_t lang,
    const void *ctx,
    z52_ui_view_snapshot_t *out);

/* Post-dispatch housekeeping (e.g. unwind multi-layer asset manager to Home after commit) */
void z52_widget_post_dispatch(z52_view_stack_t *vs, void *ctx);

/* Reusable Confirmation Dialog state & prompt helpers (runtime/ui/widgets/confirm.c) */
void        z52_ui_confirm_set_prompt(const char *prompt);
void        z52_ui_confirm_set_slot_prompt(const z52_bilingual_text_t *prefix, uint32_t slot, uint32_t lang);
const char *z52_ui_confirm_get_prompt(void);
void        z52_ui_confirm_activate(uint32_t sub_domain);
int         z52_ui_confirm_is_active(void);
uint32_t    z52_ui_confirm_take_domain(void);
void        z52_ui_confirm_clear(void);

#endif /* Z52_WIDGETS_H */

#include "z52_menu_kit.h"
#include "z52_mem.h"

#define Z52_FN(f) ((uint64_t)(uintptr_t)(f))

/* Internal generic dispatchers invoked by generated trampolines in z52_menu_gen.h */
static uint64_t z52_menu_parent_entry(
    void *window, uint32_t target, uint64_t (*stock_entry)(void *), uint32_t unhide_custom);
static uint64_t z52_menu_parent_refresh(
    void *window, uint32_t target, uint64_t (*stock_refresh)(void *));
static uint64_t z52_menu_sub_entry_domain(
    void *window, uint32_t sub_domain, uint64_t (*stock_entry)(void *));
static void     z52_menu_open_custom(uint32_t item_idx);
void            z52_menu_restore_stock_sub(struct z52_nav *n);
uint32_t        z52_menu_guard_custom(void);
uint32_t        z52_menu_guard_parent(void);
void            z52_menu_pick_custom(struct z52_nav *n);
void            z52_menu_back_custom(struct z52_nav *n);
void            z52_menu_dial_dec_custom(struct z52_nav *n);
void            z52_menu_dial_inc_custom(struct z52_nav *n);
void            z52_menu_panel_up_custom(struct z52_nav *n);
void            z52_menu_panel_down_custom(struct z52_nav *n);
void            z52_menu_panel_ok_custom(struct z52_nav *n);
uint64_t        z52_menu_confirm_entry(void *window);
void            z52_menu_confirm_yes(struct z52_nav *n);
void            z52_menu_confirm_no(struct z52_nav *n);

#include "z52_menu_gen.h"

static const uint64_t k_sub_page_va[Z52_SUB_DOMAIN_COUNT] = {
    FW_SUB_PHOTO_PAGE_VA,   /* Z52_SUB_DOMAIN_PHOTO  (0x0BC) */
    FW_SUB_PAGE_VA,         /* Z52_SUB_DOMAIN_VIDEO  (0x114) */
    FW_SUB_CUSTOM_PAGE_VA,  /* Z52_SUB_DOMAIN_CUSTOM (0x23F) */
    FW_SUB_SETUP_PAGE_VA,   /* Z52_SUB_DOMAIN_SETUP  (0x2D7) */
};

static const uint32_t k_sub_page_id[Z52_SUB_DOMAIN_COUNT] = {
    0x0BCu,
    0x114u,
    0x23Fu,
    0x2D7u,
};

/* ---- Bilingual UTF-8 (mode=4) Text Storage & Per-Script Font Binding ---- */

static void apply_font_record(uint32_t slot, uint32_t rec_idx, uint32_t base_style, uint32_t lang, int keep_size_align) {
    if (slot < Z52_MENU_SLOT_FONT_FIRST || slot > Z52_MENU_SLOT_FONT_LAST || rec_idx >= 6u) {
        return;
    }
    uint64_t cache = fw_font_cache();
    uint64_t record = (uint64_t)(uintptr_t)&z52_ui_ram()->font_recs[rec_idx][0];
    if (cache != FW_FONT_CACHE_VA || record < cache ||
        ((record - cache) & 15u) != 0u || ((record - cache) >> 4) > 0x7FFFFFFFull) {
        return;
    }
    uint32_t face = fw_font_face(lang, FW_MENU_REF_LABEL_ID);
    if (face >= 24u) {
        return;
    }
    const volatile uint64_t *from = (const volatile uint64_t *)(uintptr_t)(cache + (uint64_t)base_style * 16u);
    uint64_t lo = from[0];
    uint64_t hi = from[1];
    if (lo == 0ULL && hi == 0ULL) {
        return;
    }
    if (keep_size_align) {
        /* Preserve stock style's size & alignment (e.g. title or right-aligned 0x46 value), swap face only */
        lo = (lo & ~0xFFull) | (uint64_t)face;
    } else {
        uint32_t size = fw_font_size(lang, FW_MENU_REF_LABEL_ID);
        uint8_t horiz = 0u, vert = 0u;
        fw_font_align(lang, FW_MENU_REF_LABEL_ID, &horiz, &vert);
        if (!size || size > 64u || !horiz || vert != 100u) {
            return;
        }
        lo = (lo & ~0xFFFFFFull) | (uint64_t)face | ((uint64_t)size << 8) | ((uint64_t)horiz << 16);
    }
    volatile uint64_t *to = (volatile uint64_t *)(uintptr_t)record;
    to[0] = lo;
    to[1] = hi;
    z52_mem_wmb();
    *(volatile uint32_t *)(uintptr_t)(FW_STYLE_WORDS_VA + (uint64_t)slot * 24u + 16u) =
        (uint32_t)((record - cache) >> 4);
}

void z52_menu_bind_utf8(void *w, uint32_t slot) {
    if (!w) return;
    /* C1.20 0x40331034 forbids direct 2/3 -> 4 transitions; re-init to mode=0 first. */
    if (*(volatile const uint32_t *)((const uint8_t *)w + 0x0Cu) != 4u) {
        fw_widget_clear_text(w);
        fw_widget_init_dyn_text(w);
        fw_widget_set_text_mode(w, 4u, slot);
    } else {
        fw_widget_set_text_mode(w, 4u, 0u);
        fw_widget_set_text_mode(w, 4u, slot);
    }
}

static inline void menu_bind_utf8(void *w, uint32_t slot) {
    z52_menu_bind_utf8(w, slot);
}

static void menu_store_utf8_ext(const char *s, uint32_t slot, uint32_t style) {
    if (slot >= Z52_LIST_SUBTITLE && slot < Z52_LIST_SUBTITLE + Z52_UI_EXT_TEXT_SLOTS) {
        /* Let stock fw_text_store_utf8 initialize the style cache & descriptor +0x10,
         * then point the slot's UTF-16LE buffer to our 40-char ext_u16_buf. */
        fw_text_store_utf8("", slot, style);
        uint16_t *dst = z52_ui_ram()->ext_u16_buf[slot - Z52_LIST_SUBTITLE];
        uint32_t n = 0u;
        const char *p = s;
        while (*p != '\0' && n < Z52_UI_EXT_TEXT_MAX_U16) {
            uint32_t cp = z52_ui_utf8_next(&p);
            dst[n++] = (cp <= 0xFFFFu) ? (uint16_t)cp : (uint16_t)'?';
        }
        dst[n] = 0u;
        z52_mem_wmb();
        uint64_t desc = FW_STYLE_WORDS_VA + (uint64_t)slot * 24u;
        *(volatile uint64_t *)(uintptr_t)(desc + 8u) = (uint64_t)(uintptr_t)dst;
        *(volatile uint32_t *)(uintptr_t)(desc + 0u) = n;
        z52_mem_wmb();
    } else {
        fw_text_store_utf8(s, slot, style);
    }
}

void z52_menu_set_label(const char *text, uint32_t slot) {
    const char *s = text ? text : "";
    menu_store_utf8_ext(s, slot, FW_TEXT_STYLE_LABEL);
    if (z52_ui_has_non_ascii(s)) {
        apply_font_record(slot, 1u, FW_TEXT_STYLE_LABEL, FW_LANG_ZH, 0);
    } else {
        apply_font_record(slot, 0u, FW_TEXT_STYLE_LABEL, FW_LANG_EN, 0);
    }
}

void z52_menu_set_title(const char *text, uint32_t slot) {
    const char *s = text ? text : "";
    menu_store_utf8_ext(s, slot, FW_TEXT_STYLE_TITLE);
    if (z52_ui_has_non_ascii(s)) {
        apply_font_record(slot, 3u, FW_TEXT_STYLE_TITLE, FW_LANG_ZH, 1);
    } else {
        apply_font_record(slot, 2u, FW_TEXT_STYLE_TITLE, FW_LANG_EN, 1);
    }
}

/* Right-column parent row summary value: stock compact style 0x46 for ASCII,
 * cloned 0x46 with ZH face for CJK so values never collide with '>' chevron. */
void z52_menu_set_value(const char *short_text, uint32_t slot) {
    const char *s = short_text ? short_text : "";
    fw_text_store_utf8(s, slot, FW_TEXT_STYLE_VALUE);
    if (z52_ui_has_non_ascii(s)) {
        apply_font_record(slot, 4u, FW_TEXT_STYLE_VALUE, FW_LANG_ZH, 1);
    }
}

void z52_menu_refresh_all_texts(void) {
    uint32_t lang = z52_ui_effective_lang();
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->active_lang = lang;
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        const z52_menu_entry_t *entry = &k_z52_menu_entries[i];
        const char *title_txt = z52_ui_tr(&entry->title, lang);
        const char *val_txt = entry->format_parent_value
            ? entry->format_parent_value(entry->page_ctx, lang, r->value_buf, sizeof(r->value_buf))
            : "";
        z52_menu_set_label(title_txt, entry->label_slot);
        z52_menu_set_value(val_txt, entry->value_slot);
    }
}

/* ---- Native Sub-Page Descriptor & Event Table Helpers ---- */

__attribute__((noinline)) static void set_sub_descriptor_for(
    uint32_t sub_domain, uint64_t elements, uint64_t items, uint64_t events, uint16_t count, uint32_t clean_hdr) {
    if (sub_domain >= Z52_SUB_DOMAIN_COUNT) {
        return;
    }
    uint64_t page_va = k_sub_page_va[sub_domain];
    if (clean_hdr) {
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x00ULL) = FW_SUB_HDR_CLEAN_LIST;
    }
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x08ULL) = elements;
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x10ULL) = items;
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x18ULL) = events;
    if (clean_hdr) {
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x20ULL) = FW_SUB_GEOM_CLEAN_20 | (uint64_t)count;
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x28ULL) = FW_SUB_GEOM_CLEAN_28;
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x30ULL) = FW_SUB_GEOM_CLEAN_30;
    } else {
        *(volatile uint16_t *)(uintptr_t)(page_va + 0x20ULL) = count;
    }
    z52_mem_wmb();
}

static const uint64_t *select_events_for_snapshot(const z52_ui_view_snapshot_t *snap) {
    if (snap->intercepts_back) {
        return z52_menu_ev_nested;
    }
    if (snap->intercepts_dial) {
        return z52_menu_ev_panel;
    }
    if (snap->stays_on_pick) {
        return z52_menu_ev_stay;
    }
    return z52_menu_ev_ok_exit;
}

static int find_active_custom_item_in_domain(uint32_t sub_domain) {
    if (sub_domain >= Z52_SUB_DOMAIN_COUNT) {
        return -1;
    }
    uint64_t page_va   = k_sub_page_va[sub_domain];
    uint64_t cur_items = *(volatile const uint64_t *)(uintptr_t)(page_va + 0x10ULL);
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        if (k_z52_menu_entries[i].sub_domain == sub_domain &&
            cur_items == (uint64_t)(uintptr_t)k_z52_menu_entries[i].sub_items) {
            return (int)i;
        }
    }
    return -1;
}

/* ---- Parent Menu Entry & Refresh Hooks ---- */

static void bind_target_rows(void *window, uint32_t target, int do_refresh) {
    if (do_refresh) {
        z52_menu_refresh_all_texts();
    }
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        const z52_menu_entry_t *entry = &k_z52_menu_entries[i];
        if (entry->target != target) {
            continue;
        }
        void *val_w = fw_row_value(window, entry->parent_item_id, FW_MENU_VALUE_WIDGET);
        if (val_w) {
            menu_bind_utf8(val_w, entry->value_slot);
        }
        if (target == Z52_MENU_TARGET_CUSTOM) {
            void *badge_w = fw_row_value(window, entry->parent_item_id, FW_MENU_BADGE_WIDGET);
            if (badge_w) {
                fw_widget_show(badge_w, 0u);
            }
        }
        void *row_w = fw_widget_find(entry->parent_item_id, (uint8_t *)window + 0x18);
        if (row_w) {
            menu_bind_utf8(row_w, entry->label_slot);
            fw_widget_set_enabled(row_w, 1u);
        }
        if (entry->on_parent_refresh) {
            entry->on_parent_refresh(window);
        }
    }
}

static void restore_confirm_popup_state(void) {
    z52_ui_confirm_clear();
#ifdef Z52_CONFIRM_DESC_VA
    *(volatile uint64_t *)(uintptr_t)(Z52_CONFIRM_DESC_VA + 0x08ULL) = Z52_CONFIRM_STOCK_ELEMS_VA;
    z52_mem_wmb();
#endif
}

static uint64_t z52_menu_parent_entry(
    void *window, uint32_t target, uint64_t (*stock_entry)(void *), uint32_t unhide_custom) {
    restore_confirm_popup_state();
    z52_ui_ram()->bar_active = 0u;
    z52_menu_state()->video_entry_cnt++;
    z52_menu_refresh_all_texts();
    uint64_t ret = stock_entry ? stock_entry(window) : 0ULL;
    if (unhide_custom) {
        for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
            const z52_menu_entry_t *entry = &k_z52_menu_entries[i];
            if (entry->target != target) {
                continue;
            }
            int32_t ridx = fw_row_index(window, entry->parent_item_id);
            if (ridx >= 0) {
                fw_hide_row(window, (uint32_t)ridx, 0u);
            }
        }
    }
    bind_target_rows(window, target, 0);
    return ret;
}

static uint64_t z52_menu_parent_refresh(
    void *window, uint32_t target, uint64_t (*stock_refresh)(void *)) {
    z52_ui_ram()->bar_active = 0u;
    uint64_t ret = stock_refresh ? stock_refresh(window) : 0ULL;
    z52_menu_state()->video_refresh_cnt++;
    bind_target_rows(window, target, 1);
    return ret;
}

/* ---- Unified ViewStack -> Native Sub-Page Renderer ---- */

static uint32_t find_first_enabled_row(const z52_ui_view_snapshot_t *snap, uint32_t visible) {
    if (!snap || visible == 0u || !snap->is_row_disabled) {
        return 0u;
    }
    for (uint32_t i = 0u; i < visible; i++) {
        if (!snap->is_row_disabled(i, snap->row_ctx)) {
            return i;
        }
    }
    return 0u;
}

static uint32_t step_enabled_row(
    const z52_ui_view_snapshot_t *snap, uint32_t visible, uint32_t cur, int dir) {
    if (!snap || visible <= 1u) {
        return (visible > 0u && cur < visible) ? cur : 0u;
    }
    uint32_t base = (cur < visible) ? cur : 0u;
    for (uint32_t step = 1u; step < visible; step++) {
        uint32_t cand = (dir > 0)
            ? ((base + step) % visible)
            : ((base + visible - step) % visible);
        if (!snap->is_row_disabled || !snap->is_row_disabled(cand, snap->row_ctx)) {
            return cand;
        }
    }
    if (!snap->is_row_disabled || !snap->is_row_disabled(base, snap->row_ctx)) {
        return base;
    }
    return find_first_enabled_row(snap, visible);
}

static void render_view_snapshot(void *window, const z52_menu_entry_t *entry, const z52_ui_view_snapshot_t *snap, int is_entry) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    uint64_t page = k_sub_page_va[entry->sub_domain];
    uint32_t lang = r->active_lang;

    /* 1. Update event table for current ViewStack layer */
    *(volatile uint64_t *)(uintptr_t)(page + 0x18u) = (uintptr_t)select_events_for_snapshot(snap);

    /* 2. Bind bilingual title (mode=4 UTF-16LE) */
    z52_menu_set_title(snap->title, Z52_SLOT_SUB_TITLE);
    void *tw = fw_widget_find(FW_MENU_TITLE_WIDGET, (uint8_t *)window + 0x18);
    if (tw) {
        menu_bind_utf8(tw, Z52_SLOT_SUB_TITLE);
        fw_widget_show(tw, 1u);
    }

    /* 3. Optional subtitle (has_subtitle==1 top bar) or bottom-right key hint (has_subtitle==2) */
    if (entry->has_subtitle != 0u) {
        void *sub = fw_widget_find(Z52_LIST_SUBTITLE_WIDGET, (uint8_t *)window + 0x18);
        if (sub) {
            if (snap->subtitle && snap->subtitle[0] != '\0') {
                if (entry->has_subtitle == 2u) {
                    z52_menu_set_value(snap->subtitle, Z52_LIST_SUBTITLE);
                } else {
                    z52_menu_set_label(snap->subtitle, Z52_LIST_SUBTITLE);
                }
                menu_bind_utf8(sub, Z52_LIST_SUBTITLE);
                fw_widget_show(sub, 1u);
            } else {
                fw_widget_show(sub, 0u);
            }
        }
    }

    /* 4. Bind visible rows & hide unused tail (prevents wrap-around or stale ghost rows) */
    uint32_t visible = (snap->row_count <= entry->capacity) ? (uint32_t)snap->row_count : entry->capacity;
    const z52_view_stack_t *vs = z52_ui_view_stack();
    const z52_view_frame_t *top = z52_view_current(vs);
    for (uint32_t i = 0u; i < entry->capacity; i++) {
        if (entry->has_subtitle == 1u) {
            fw_hide_row(window, i, (i >= visible) ? 1u : 0u);
        }
        if (i >= visible) {
            continue;
        }
        if (entry->has_subtitle == 1u) {
            void *arrow = fw_row_value(window, entry->opt_item_base + i, FW_MENU_CHEVRON_WIDGET);
            if (arrow) {
                fw_widget_show(arrow, snap->show_chevrons ? 1u : 0u);
            }
        }
        const char *lbl = snap->format_row
            ? snap->format_row(vs, top, i, lang, r->row_buf, sizeof(r->row_buf), snap->row_ctx)
            : "";
        z52_menu_set_label(lbl, entry->row_slot_base + i);
        void *rw = fw_widget_find(entry->opt_item_base + i, (uint8_t *)window + 0x18);
        if (rw) {
            menu_bind_utf8(rw, entry->row_slot_base + i);
            uint32_t disabled = (snap->is_row_disabled && snap->is_row_disabled(i, snap->row_ctx)) ? 1u : 0u;
            fw_menu_set_item_disabled(window, entry->opt_item_base + i, disabled);
            fw_widget_set_enabled(rw, disabled ? 0u : 1u);
        }
    }
    *(volatile uint16_t *)(uintptr_t)(page + 0x20u) = (uint16_t)visible;
    z52_mem_wmb();

    /* 5. Cursor & optional checkmark (never leave focus on a disabled row) */
    uint32_t cursor = (visible > 0u && snap->cursor < visible) ? (uint32_t)snap->cursor : 0u;
    if (visible > 0u && snap->is_row_disabled && snap->is_row_disabled(cursor, snap->row_ctx)) {
        cursor = find_first_enabled_row(snap, visible);
    }
    if (is_entry) {
        if (fw_entry_guard() != 1u) {
            uint64_t w = (uint64_t)(uintptr_t)window;
            *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = 0u;
            *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
            fw_set_cursor(window, entry->opt_item_base + cursor);
        }
        if (snap->checked_row >= 0 && (uint32_t)snap->checked_row < visible) {
            (void)fw_set_mark(window, entry->opt_item_base + (uint32_t)snap->checked_row, 1u);
        }
    } else {
        fw_set_cursor(window, entry->opt_item_base + cursor);
    }
}

static void redraw_active_subpage(void *window, const z52_menu_entry_t *entry, const z52_ui_view_snapshot_t *snap) {
    uint8_t *w = (uint8_t *)window;
    uint32_t old_row = (uint32_t)*(volatile uint16_t *)(w + 0x32) +
                       (uint32_t)*(volatile uint16_t *)(w + 0x58);
    uint32_t visible = (snap->row_count <= entry->capacity) ? (uint32_t)snap->row_count : entry->capacity;
    uint32_t cur = (visible > 0u && snap->cursor < visible) ? (uint32_t)snap->cursor : 0u;
    if (old_row < entry->capacity && (visible == 0u || old_row != cur)) {
        fw_menu_highlight(window, old_row, 0u);
    }
    render_view_snapshot(window, entry, snap, 0);
    if (visible > 0u) {
        fw_menu_highlight(window, cur, 1u);
    }
    fw_menu_layout_rows(window);
    fw_menu_layout_view(window);
    fw_menu_scroll_cursor(window);
    fw_menu_scrollbar(window);
    fw_menu_draw_list((uint8_t *)window + 0x18, fw_menu_list_predicate);
    fw_menu_present(fw_menu_frame_predicate, 3u, 7u);
}

static const void *select_sub_elements(uint8_t has_subtitle) {
    if (has_subtitle == 2u) return (const void *)z52_menu_sub_elements_panel;
    if (has_subtitle == 1u) return (const void *)z52_menu_sub_elements_sub;
    return (const void *)z52_menu_sub_elements;
}

static void recover_root_subpage(void *window, uint32_t item_idx, const z52_menu_entry_t *entry, uint32_t lang);

static uint64_t z52_menu_sub_entry_domain(
    void *window, uint32_t sub_domain, uint64_t (*stock_entry)(void *)) {
    restore_confirm_popup_state();
    int idx = find_active_custom_item_in_domain(sub_domain);
    if (idx < 0) {
        z52_ui_ram()->bar_active = 0u;
        return stock_entry ? stock_entry(window) : 0ULL;
    }
    const z52_menu_entry_t *entry = &k_z52_menu_entries[(uint32_t)idx];
    z52_menu_state()->sub_entry_cnt++;

    uint32_t lang = z52_ui_effective_lang();
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->active_lang = lang;
    z52_view_stack_t *vs = z52_ui_view_stack();
    z52_ui_view_snapshot_t snap;
    if (!z52_widget_build_top_snapshot(vs, lang, entry->page_ctx, &snap)) {
        /* Card swap / wake cleared ViewStack while returning from 0x021 -> rebuild root page */
        const void *elements = select_sub_elements(entry->has_subtitle);
        set_sub_descriptor_for(
            entry->sub_domain,
            (uint64_t)(uintptr_t)elements,
            (uint64_t)(uintptr_t)entry->sub_items,
            (uint64_t)(uintptr_t)z52_menu_ev_ok_exit,
            entry->capacity,
            1u
        );
        r->bar_active = 0u;
        recover_root_subpage(window, (uint32_t)idx, entry, lang);
        return 0ULL;
    }
    const void *elements = select_sub_elements(entry->has_subtitle);
    uint16_t clamped_rows = (snap.row_count <= entry->capacity) ? snap.row_count : (uint16_t)entry->capacity;
    uint16_t init_count = (entry->has_subtitle == 1u) ? (uint16_t)entry->capacity : clamped_rows;
    set_sub_descriptor_for(
        entry->sub_domain,
        (uint64_t)(uintptr_t)elements,
        (uint64_t)(uintptr_t)entry->sub_items,
        (uint64_t)(uintptr_t)select_events_for_snapshot(&snap),
        init_count,
        1u
    );
    render_view_snapshot(window, entry, &snap, 1);
    if (snap.get_row_bar) {
        r->bar_window   = (uint64_t)(uintptr_t)window;
        r->bar_item_idx = (uint8_t)idx;
        r->bar_active   = 1u;
    } else {
        r->bar_active   = 0u;
    }
    return 0ULL;
}

/* Restore stock Video sub-page 0x114 descriptor if the stock row is ever opened */
void z52_menu_restore_stock_sub(struct z52_nav *n) {
    (void)n;
    z52_ui_ram()->bar_active = 0u;
    z52_menu_state()->active_custom_idx = 0xFFFFFFFFu;
    set_sub_descriptor_for(
        Z52_SUB_DOMAIN_VIDEO,
        FW_STOCK_SUB_ELEMENTS,
        FW_STOCK_SUB_ITEMS,
        FW_STOCK_SUB_EVENTS,
        2u,
        0u
    );
}

static char detect_mounted_drive(uint32_t *out_gen) {
    static const char k_drives[3] = { 'Q', 'A', 'B' };
    for (uint32_t i = 0u; i < 3u; i++) {
        uint32_t g = z52_fs_mount_gen(k_drives[i]);
        if ((g & 1u) != 0u) {
            if (out_gen) *out_gen = g;
            return k_drives[i];
        }
    }
    if (out_gen) *out_gen = 0u;
    return '\0';
}

/* Generic open callback invoked by generated z52_menu_open_item_<k> trampolines */
static void z52_menu_open_custom(uint32_t item_idx) {
    if (item_idx >= Z52_MENU_ITEM_COUNT) {
        return;
    }
    restore_confirm_popup_state();
    const z52_menu_entry_t *entry = &k_z52_menu_entries[item_idx];
    volatile z52_menu_state_t *mst = z52_menu_state();
    mst->open_custom_cnt++;
    mst->active_custom_idx = item_idx;

    uint32_t lang = z52_ui_effective_lang();
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->active_lang = lang;

    /* Initialize 8-layer ViewStack locked to live (drive, mount_gen) and push root page */
    uint32_t mgen = 0u;
    char drv = detect_mounted_drive(&mgen);
    z52_view_stack_t *vs = z52_ui_view_stack();
    z52_view_stack_init(vs, (uint8_t)entry->sub_domain, drv, mgen, (uint8_t)lang);
    (void)z52_view_push(vs, &entry->root_page->base, item_idx, (void *)entry->page_ctx);

    z52_ui_view_snapshot_t snap;
    if (!z52_widget_build_top_snapshot(vs, lang, entry->page_ctx, &snap)) {
        return;
    }

    const void *elements = select_sub_elements(entry->has_subtitle);
    uint16_t clamped_rows = (snap.row_count <= entry->capacity) ? snap.row_count : (uint16_t)entry->capacity;
    uint16_t init_count = (entry->has_subtitle == 1u) ? (uint16_t)entry->capacity : clamped_rows;
    set_sub_descriptor_for(
        entry->sub_domain,
        (uint64_t)(uintptr_t)elements,
        (uint64_t)(uintptr_t)entry->sub_items,
        (uint64_t)(uintptr_t)select_events_for_snapshot(&snap),
        init_count,
        1u
    );

    /* Pre-populate row text slots before native sub-page entry creates widgets */
    uint32_t visible = (snap.row_count <= entry->capacity) ? (uint32_t)snap.row_count : entry->capacity;
    const z52_view_frame_t *top = z52_view_current(vs);
    for (uint32_t i = 0u; i < visible; i++) {
        const char *lbl = snap.format_row
            ? snap.format_row(vs, top, i, lang, r->row_buf, sizeof(r->row_buf), snap.row_ctx)
            : "";
        z52_menu_set_label(lbl, entry->row_slot_base + i);
    }
    if (snap.get_row_bar) {
        r->bar_item_idx = (uint8_t)item_idx;
        r->bar_active   = 1u;
    } else {
        r->bar_active   = 0u;
    }
}

uint32_t z52_menu_guard_custom(void) {
    return 1u;
}

uint32_t z52_menu_guard_parent(void) {
    return fw_parent_guard();
}

static void recover_root_subpage(void *window, uint32_t item_idx, const z52_menu_entry_t *entry, uint32_t lang) {
    uint32_t mgen = 0u;
    char drv = detect_mounted_drive(&mgen);
    z52_view_stack_t *vs = z52_ui_view_stack();
    z52_view_stack_init(vs, (uint8_t)entry->sub_domain, drv, mgen, (uint8_t)lang);
    (void)z52_view_push(vs, &entry->root_page->base, item_idx, (void *)entry->page_ctx);
    z52_ui_view_snapshot_t snap;
    if (z52_widget_build_top_snapshot(vs, lang, entry->page_ctx, &snap)) {
        redraw_active_subpage(window, entry, &snap);
    }
}

/* ---- Unified Native Event -> ViewStack Dispatch ---- */

static void dispatch_subpage_fw_event(struct z52_nav *n, uint32_t fw_evt, int16_t dial_steps) {
    if (!n || !n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint64_t page_va = *(volatile const uint64_t *)(uintptr_t)(w + 0x50u);

    int sub_domain = -1;
    for (uint32_t d = 0u; d < Z52_SUB_DOMAIN_COUNT; d++) {
        if (page_va == k_sub_page_va[d]) {
            sub_domain = (int)d;
            break;
        }
    }
    if (sub_domain < 0) {
        return;
    }
    int idx = find_active_custom_item_in_domain((uint32_t)sub_domain);
    if (idx < 0) {
        return;
    }
    const z52_menu_entry_t *entry = &k_z52_menu_entries[(uint32_t)idx];
    uint32_t lang = z52_ui_effective_lang();
    z52_ui_ram()->active_lang = lang;
    z52_view_stack_t *vs = z52_ui_view_stack();
    const z52_view_frame_t *ctop = z52_view_current(vs);
    if (!ctop) {
        /* P0-2: Warm resume cleared ViewStack while sub-page stayed open -> recover Layer 0 so Left exits */
        recover_root_subpage(n->window, (uint32_t)idx, entry, lang);
        return;
    }

    uint32_t visible = *(volatile const uint16_t *)(uintptr_t)(page_va + 0x20ULL);
    uint32_t row = (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x32u) +
                   (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x58u);
    if (fw_evt != Z52_FW_EVT_LEFT) {
        if (visible == 0u || row >= visible || row >= entry->capacity) {
            return;
        }
        if (entry->sub_items[row][6] != entry->opt_item_base + row) {
            return;
        }
    } else if (visible == 0u || row >= visible) {
        row = 0u;
    }

    /* Sync native cursor position into top ViewStack frame before dispatching */
    z52_view_frame_t *mut_top = &vs->frames[vs->depth - 1u];
    mut_top->row = (uint16_t)row;
    mut_top->scroll_top = *(volatile const uint16_t *)(uintptr_t)(w + 0x58u);

    if (fw_evt == Z52_FW_EVT_OK) {
        volatile z52_menu_state_t *mst = z52_menu_state();
        mst->pick_cnt++;
        mst->last_picked_item = (uint32_t)idx;
        mst->last_picked_row  = row;
    }

    z52_ui_action_t act;
    if (!z52_view_normalize_fw_event(
            fw_evt, dial_steps, vs->domain, vs->session_gen, mut_top->page_gen, vs->bound_mount_gen, &act)) {
        return;
    }

    /* P0-2: Query live mount_gen from resident SD tracker to catch hot-unplug / card swap */
    uint32_t cur_gen = vs->bound_drive ? z52_fs_mount_gen((char)vs->bound_drive) : 0u;
    int outcome = z52_view_dispatch_event(vs, &act, cur_gen, (void *)entry->page_ctx);
    if (outcome == Z52_VIEW_EVT_DROPPED_STALE && vs->depth == 0u) {
        /* Card swap reset CARD_BOUND stack -> restore Layer 0 so user is never trapped on nested event table */
        recover_root_subpage(n->window, (uint32_t)idx, entry, lang);
    } else if (outcome == Z52_VIEW_EVT_CONSUMED || outcome == Z52_VIEW_EVT_COMMIT_FAILED) {
        if (vs->edit.mode == Z52_VIEW_EDIT_CONFIRM) {
            /* Open native Z5 II Yes/No confirmation popup (Page 0x021) with dynamic bilingual prompt */
            z52_ui_confirm_activate((uint32_t)sub_domain);
#ifdef Z52_CONFIRM_DESC_VA
            *(volatile uint64_t *)(uintptr_t)(Z52_CONFIRM_DESC_VA + 0x08ULL) =
                (uint64_t)(uintptr_t)z52_confirm_elements;
            z52_mem_wmb();
#endif
            fw_menu_goto_page(FW_CONFIRM_PAGE_ID);
            return;
        }
        z52_widget_post_dispatch(vs, (void *)entry->page_ctx);
        z52_ui_view_snapshot_t snap;
        if (z52_widget_build_top_snapshot(vs, lang, entry->page_ctx, &snap)) {
            uint32_t vis = (snap.row_count <= entry->capacity) ? (uint32_t)snap.row_count : entry->capacity;
            if (vis > 0u && snap.cursor < vis && snap.is_row_disabled &&
                snap.is_row_disabled(snap.cursor, snap.row_ctx)) {
                uint32_t fb = find_first_enabled_row(&snap, vis);
                if (vs->depth > 0u) {
                    vs->frames[vs->depth - 1u].row = (uint16_t)fb;
                }
                snap.cursor = (uint16_t)fb;
            }
            if (snap.stays_on_pick || fw_evt != Z52_FW_EVT_OK) {
                redraw_active_subpage(n->window, entry, &snap);
            }
        }
    }
    z52_menu_refresh_all_texts();
}

/* ---- Native Yes/No Confirmation Popup Adapter (Page 0x021) ---- */

uint64_t z52_menu_confirm_entry(void *window) {
    z52_ui_ram()->bar_active = 0u;
    if (!z52_ui_confirm_is_active()) {
        return fw_confirm_entry(window);
    }
    uint32_t lang = z52_ui_effective_lang();
    z52_ui_ram()->active_lang = lang;
    z52_menu_set_label(z52_ui_confirm_get_prompt(), Z52_LIST_SUBTITLE);
    void *box = fw_widget_find(0x4B1Fu, (uint8_t *)window + 0x18);
    void **msg_slot = box ? (void **)fw_widget_subfind(box, FW_CONFIRM_MSG_WIDGET) : NULL;
    if (msg_slot && *msg_slot) {
        menu_bind_utf8(*msg_slot, Z52_LIST_SUBTITLE);
        fw_widget_show(*msg_slot, 1u);
    }
    /* Default highlight to "No" (0x2AA4) to prevent accidental destructive confirm */
    fw_set_cursor(window, FW_CONFIRM_NO_ITEM);
    return 0ULL;
}

static void confirm_popup_finish(uint32_t fw_evt) {
    uint32_t sub_domain = z52_ui_confirm_take_domain();
    restore_confirm_popup_state();
    int idx = find_active_custom_item_in_domain(sub_domain);
    if (idx >= 0) {
        const z52_menu_entry_t *entry = &k_z52_menu_entries[(uint32_t)idx];
        uint32_t lang = z52_ui_effective_lang();
        z52_ui_ram()->active_lang = lang;
        z52_view_stack_t *vs = z52_ui_view_stack();
        const z52_view_frame_t *ctop = z52_view_current(vs);
        if (ctop) {
            z52_ui_action_t act;
            if (z52_view_normalize_fw_event(
                    fw_evt, 0, vs->domain, vs->session_gen, ctop->page_gen, vs->bound_mount_gen, &act)) {
                uint32_t cur_gen = vs->bound_drive ? z52_fs_mount_gen((char)vs->bound_drive) : 0u;
                (void)z52_view_dispatch_event(vs, &act, cur_gen, (void *)entry->page_ctx);
                z52_widget_post_dispatch(vs, (void *)entry->page_ctx);
            }
        }
        z52_menu_refresh_all_texts();
    }
    if (sub_domain < Z52_SUB_DOMAIN_COUNT) {
        fw_menu_goto_page(k_sub_page_id[sub_domain]);
    }
}

void z52_menu_confirm_yes(struct z52_nav *n) {
    if (!z52_ui_confirm_is_active()) {
        fw_confirm_yes(n);
        fw_menu_goto_page(0x6E3u);
        return;
    }
    confirm_popup_finish(Z52_FW_EVT_OK);
}

void z52_menu_confirm_no(struct z52_nav *n) {
    (void)n;
    if (!z52_ui_confirm_is_active()) {
        fw_menu_goto_page(0x6E3u);
        return;
    }
    confirm_popup_finish(Z52_FW_EVT_LEFT);
}

void z52_menu_pick_custom(struct z52_nav *n) {
    dispatch_subpage_fw_event(n, Z52_FW_EVT_OK, 0);
}

void z52_menu_back_custom(struct z52_nav *n) {
    dispatch_subpage_fw_event(n, Z52_FW_EVT_LEFT, 0);
}

void z52_menu_dial_dec_custom(struct z52_nav *n) {
    dispatch_subpage_fw_event(n, Z52_FW_EVT_MAIN_DIAL_L, 1);
}

void z52_menu_dial_inc_custom(struct z52_nav *n) {
    dispatch_subpage_fw_event(n, Z52_FW_EVT_MAIN_DIAL_R, 1);
}

static int resolve_active_panel(
    struct z52_nav *n,
    const z52_menu_entry_t **out_entry,
    z52_view_stack_t **out_vs,
    z52_ui_view_snapshot_t *out_snap,
    uint32_t *out_visible,
    uint32_t *out_row) {
    if (!n || !n->window) {
        return 0;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint64_t page_va = *(volatile const uint64_t *)(uintptr_t)(w + 0x50u);
    int sub_domain = -1;
    for (uint32_t d = 0u; d < Z52_SUB_DOMAIN_COUNT; d++) {
        if (page_va == k_sub_page_va[d]) {
            sub_domain = (int)d;
            break;
        }
    }
    if (sub_domain < 0) {
        return 0;
    }
    int idx = find_active_custom_item_in_domain((uint32_t)sub_domain);
    if (idx < 0) {
        return 0;
    }
    const z52_menu_entry_t *entry = &k_z52_menu_entries[(uint32_t)idx];
    uint32_t lang = z52_ui_effective_lang();
    z52_ui_ram()->active_lang = lang;
    z52_view_stack_t *vs = z52_ui_view_stack();
    if (!z52_view_current(vs)) {
        recover_root_subpage(n->window, (uint32_t)idx, entry, lang);
        return 0;
    }
    if (!z52_widget_build_top_snapshot(vs, lang, entry->page_ctx, out_snap)) {
        return 0;
    }
    uint32_t visible = (out_snap->row_count <= entry->capacity)
        ? (uint32_t)out_snap->row_count : entry->capacity;
    uint32_t row = (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x32u) +
                   (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x58u);
    *out_entry   = entry;
    *out_vs      = vs;
    *out_visible = visible;
    *out_row     = row;
    return 1;
}

static void z52_menu_panel_move(struct z52_nav *n, int dir) {
    const z52_menu_entry_t *entry = (const z52_menu_entry_t *)0;
    z52_view_stack_t *vs = (z52_view_stack_t *)0;
    z52_ui_view_snapshot_t snap;
    uint32_t visible = 0u, cur = 0u;
    if (!resolve_active_panel(n, &entry, &vs, &snap, &visible, &cur) || visible == 0u) {
        return;
    }
    uint32_t next = step_enabled_row(&snap, visible, cur, dir);
    int cur_ok = (cur < visible) && (!snap.is_row_disabled || !snap.is_row_disabled(cur, snap.row_ctx));
    if (next == cur && cur_ok) {
        return;
    }
    vs->frames[vs->depth - 1u].row = (uint16_t)next;
    snap.cursor = (uint16_t)next;
    redraw_active_subpage(n->window, entry, &snap);
}

void z52_menu_panel_up_custom(struct z52_nav *n) {
    z52_menu_panel_move(n, -1);
}

void z52_menu_panel_down_custom(struct z52_nav *n) {
    z52_menu_panel_move(n, 1);
}

void z52_menu_panel_ok_custom(struct z52_nav *n) {
    const z52_menu_entry_t *entry = (const z52_menu_entry_t *)0;
    z52_view_stack_t *vs = (z52_view_stack_t *)0;
    z52_ui_view_snapshot_t snap;
    uint32_t visible = 0u, row = 0u;
    if (!resolve_active_panel(n, &entry, &vs, &snap, &visible, &row)) {
        fw_menu_goto_page(0x6E3u);
        return;
    }
    if (visible > 0u && row < visible && snap.is_row_disabled &&
        snap.is_row_disabled(row, snap.row_ctx)) {
        /* Disabled row tapped or OK'd: stay on panel and snap highlight to an enabled row. */
        uint32_t fb = find_first_enabled_row(&snap, visible);
        vs->frames[vs->depth - 1u].row = (uint16_t)fb;
        snap.cursor = (uint16_t)fb;
        redraw_active_subpage(n->window, entry, &snap);
        return;
    }
    fw_menu_goto_page(0x6E3u);
}

int z52_menu_query_row_bar(uint32_t row, z52_ui_row_bar_t *out) {
    if (!out) {
        return 0;
    }
    const z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!r->bar_active || r->bar_item_idx >= Z52_MENU_ITEM_COUNT) {
        return 0;
    }
    const z52_menu_entry_t *entry = &k_z52_menu_entries[r->bar_item_idx];
    if (find_active_custom_item_in_domain(entry->sub_domain) != (int)r->bar_item_idx) {
        return 0;
    }
    const z52_view_stack_t *vs = z52_ui_view_stack();
    z52_ui_view_snapshot_t snap;
    if (!z52_widget_build_top_snapshot(vs, r->active_lang, entry->page_ctx, &snap) || !snap.get_row_bar) {
        return 0;
    }
    if (row >= snap.row_count) {
        return 0;
    }
    return snap.get_row_bar(row, snap.row_ctx, out) ? 1 : 0;
}

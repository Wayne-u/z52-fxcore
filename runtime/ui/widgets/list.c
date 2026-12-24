#include "z52_widgets.h"

/*
 * Pure read-only Dynamic Scrolling List Widget (v3).
 * Used for 16-slot Photo LUT / Video LUT / Shutter Sound selectors.
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

static void list_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_list_t *w = (const z52_widget_list_t *)ctx;
    if (!frame || !w) return;
    if (w->on_open) {
        w->on_open();
    }
    z52_ui_shared_ram_t *r = z52_ui_ram();
    uint16_t cnt = (uint16_t)((r->count <= w->capacity) ? r->count : w->capacity);
    uint16_t cur = (cnt > 0u && r->cursor < cnt) ? (uint16_t)r->cursor : 0u;
    uint32_t item_id = (cnt > 0u && cur < sizeof(r->slots)) ? ((uint32_t)r->slots[cur] + 1u) : 0u;
    z52_view_frame_set_list(frame, cnt, cur, item_id, 0u);
}

static z52_view_result_t list_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    (void)ctx;
    z52_view_result_t r = {0};
    if (!frame || !act) return r;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        r.op = Z52_VIEW_RES_COMMIT;
        r.item_id = frame->selected_item_id;
        r.value = (int32_t)frame->row;
        r.dirty_mask = Z52_VIEW_DIRTY_ROW;
        return r;
    }
    r.op = Z52_VIEW_RES_DEFAULT;
    return r;
}

static int list_on_commit(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx) {
    (void)frame;
    const z52_widget_list_t *w = (const z52_widget_list_t *)ctx;
    if (!w || !commit) return -1;
    if (w->on_pick) {
        w->on_pick(commit->row);
    }
    return 0;
}

static const char *list_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)buf;
    (void)cap;
    const z52_widget_list_t *w = (const z52_widget_list_t *)ctx;
    if (!w) return "";
    if (w->get_option_label) {
        const char *lbl = w->get_option_label(row);
        if (lbl && lbl[0] != '\0') return lbl;
    }
    if (w->fallback_options && row < w->capacity) {
        return z52_ui_tr(&w->fallback_options[row], lang);
    }
    return "";
}

static void list_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_list_t *w = (const z52_widget_list_t *)ctx;
    uint16_t cnt = frame ? frame->item_count : 0u;
    uint16_t cur = frame ? frame->row : 0u;
    out->title = z52_ui_tr(&w->title, lang);
    out->subtitle = NULL;
    out->row_count = cnt;
    out->cursor = cur;
    out->checked_row = (cnt > 0u) ? (int32_t)cur : -1;
    out->stays_on_pick = 0u;
    out->intercepts_back = 0u;
    out->intercepts_dial = 0u;
    out->show_chevrons = 0u;
    out->format_row = list_format_row;
    out->is_row_disabled = NULL;
    out->row_ctx = ctx;
}

const char *z52_widget_list_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap) {
    (void)buf;
    (void)cap;
    const z52_widget_list_t *w = (const z52_widget_list_t *)ctx;
    if (!w) return "";
    uint32_t val = w->get_value ? w->get_value() : 0u;
    if (w->get_short_label) {
        const char *dyn = w->get_short_label(val);
        if (dyn && dyn[0] != '\0') return dyn;
    }
    if (w->fallback_shorts && val < w->capacity) {
        return z52_ui_tr(&w->fallback_shorts[val], lang);
    }
    return "";
}

const z52_widget_page_t k_z52_widget_list_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 3u,
        .flags = Z52_VIEW_PAGE_F_IMMEDIATE,
        .viewport_rows = 6u,
        .on_enter = list_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = list_on_event,
        .on_commit = list_on_commit,
        .resolve_item_row = NULL,
    },
    .build_snapshot = list_build_snapshot,
};

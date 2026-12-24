#include "z52_widgets.h"

/*
 * Pure read-only Choice / Toggle Widget (v3).
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

static uint32_t choice_clamped_val(const z52_widget_choice_t *w) {
    if (!w || w->option_count == 0u) return 0u;
    uint32_t v = w->get_value ? w->get_value() : 0u;
    return (v < w->option_count) ? v : 0u;
}

static void choice_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    if (!frame || !w) return;
    uint32_t cur = choice_clamped_val(w);
    z52_view_frame_set_list(frame, (uint16_t)w->option_count, (uint16_t)cur, cur + 1u, 0u);
}

static z52_view_result_t choice_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    z52_view_result_t r = {0};
    if (!frame || !act) return r;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        if (w && w->confirm_prompt.en && w->confirm_prompt.en[0] != '\0') {
            uint32_t lang = z52_ui_ram()->active_lang;
            z52_ui_confirm_set_prompt(z52_ui_tr(&w->confirm_prompt, lang));
            r.op = Z52_VIEW_RES_BEGIN_CONFIRM;
            r.param = (uint32_t)frame->row;
            r.item_id = (uint32_t)frame->row + 1u;
            r.value = (int32_t)frame->row;
            r.dirty_mask = Z52_VIEW_DIRTY_ROW;
            return r;
        }
        r.op = Z52_VIEW_RES_COMMIT;
        r.item_id = (uint32_t)frame->row + 1u;
        r.value = (int32_t)frame->row;
        r.dirty_mask = Z52_VIEW_DIRTY_ROW;
        return r;
    }
    r.op = Z52_VIEW_RES_DEFAULT;
    return r;
}

static int choice_on_commit(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx) {
    (void)frame;
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    if (!w || !commit || commit->row >= w->option_count) return -1;
    if (w->on_pick) {
        w->on_pick(commit->row);
    }
    return 0;
}

static const char *choice_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)buf;
    (void)cap;
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    if (!w || !w->options || row >= w->option_count) return "";
    return z52_ui_tr(&w->options[row], lang);
}

static uint8_t choice_get_row_bar(uint32_t row, const void *ctx, z52_ui_row_bar_t *out) {
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    if (!w || !w->row_bars || !out || row >= w->option_count) return 0u;
    *out = w->row_bars[row];
    return (out->mode != Z52_UI_BAR_NONE) ? 1u : 0u;
}

static void choice_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    uint32_t cur = choice_clamped_val(w);
    out->title = z52_ui_tr(&w->title, lang);
    out->subtitle = NULL;
    out->row_count = (uint16_t)w->option_count;
    out->cursor = frame ? frame->row : (uint16_t)cur;
    out->checked_row = (int32_t)cur;
    out->stays_on_pick = 0u;
    out->intercepts_back = 0u;
    out->intercepts_dial = 0u;
    out->show_chevrons = 0u;
    out->format_row = choice_format_row;
    out->is_row_disabled = NULL;
    out->get_row_bar = w->row_bars ? choice_get_row_bar : NULL;
    out->row_ctx = ctx;
}

const char *z52_widget_choice_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap) {
    (void)buf;
    (void)cap;
    const z52_widget_choice_t *w = (const z52_widget_choice_t *)ctx;
    if (!w || w->option_count == 0u) return "";
    uint32_t cur = choice_clamped_val(w);
    if (w->get_short_label) {
        const char *dyn = w->get_short_label(cur);
        if (dyn && dyn[0] != '\0') return dyn;
    }
    if (w->short_options) return z52_ui_tr(&w->short_options[cur], lang);
    if (w->options) return z52_ui_tr(&w->options[cur], lang);
    return "";
}

const z52_widget_page_t k_z52_widget_choice_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 1u,
        .flags = Z52_VIEW_PAGE_F_IMMEDIATE,
        .viewport_rows = 6u,
        .on_enter = choice_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = choice_on_event,
        .on_commit = choice_on_commit,
        .resolve_item_row = NULL,
    },
    .build_snapshot = choice_build_snapshot,
};

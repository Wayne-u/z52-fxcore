#include "z52_widgets.h"

/*
 * Pure read-only Multi-Row Parameter Panel Widget composed of declarative Row Controls (v3).
 *
 * Each row is an independent Pure-RO z52_panel_row_desc_t (STEPPER or RADIO) that owns its
 * bilingual label, value list, getter/setter, adaptive small-block bar, and optional disabled
 * predicate. Features never hand-write if(row==0)/else if(row==1) label or adjust boilerplate.
 *
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

static const z52_bilingual_text_t k_str_panel_hint = {
    "← → 调节  [OK] 确认",
    "L/R Adjust  [OK] Set",
};

static uint32_t row_cur_val(const z52_panel_row_desc_t *rd) {
    if (!rd || rd->count == 0u) return 0u;
    uint32_t v = rd->get_val ? rd->get_val() : 0u;
    return (v < rd->count) ? v : 0u;
}

static uint8_t row_disabled(const z52_panel_row_desc_t *rd) {
    return (rd && rd->is_disabled && rd->is_disabled()) ? 1u : 0u;
}

static void panel_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!frame || !w) return;
    z52_view_frame_set_list(frame, (uint16_t)w->row_count, 0u, 1u, 0u);
}

static z52_view_result_t panel_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    z52_view_result_t r = {0};
    if (!frame || !act) return r;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT || act->kind == Z52_UI_ACT_ADJUST) {
        if (w && w->rows && frame->row < w->row_count && row_disabled(&w->rows[frame->row])) {
            r.op = Z52_VIEW_RES_CONSUMED;
            return r;
        }
        r.op = Z52_VIEW_RES_COMMIT;
        r.item_id = (uint32_t)frame->row + 1u;
        r.value = (act->kind == Z52_UI_ACT_ADJUST) ? (int32_t)act->delta : 1;
        r.dirty_mask = Z52_VIEW_DIRTY_FULL;
        return r;
    }
    r.op = Z52_VIEW_RES_DEFAULT;
    return r;
}

static int panel_on_commit(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx) {
    (void)frame;
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!w || !w->rows || !commit || commit->row >= w->row_count) return -1;
    const z52_panel_row_desc_t *rd = &w->rows[commit->row];
    if (!rd->set_val || rd->count == 0u || row_disabled(rd)) return 0;

    uint32_t cur = row_cur_val(rd);
    int32_t delta = (commit->value != 0) ? commit->value : 1;
    uint32_t nxt = cur;
    if (rd->kind == Z52_PANEL_ROW_TOGGLE) {
        nxt = cur ^ 1u;
    } else if (rd->kind == Z52_PANEL_ROW_RADIO) {
        int32_t d = delta % (int32_t)rd->count;
        if (d < 0) d += (int32_t)rd->count;
        nxt = (cur + (uint32_t)d) % (uint32_t)rd->count;
    } else {
        int32_t v = (int32_t)cur + delta;
        if (v < 0) v = 0;
        if (v >= (int32_t)rd->count) v = (int32_t)rd->count - 1;
        nxt = (uint32_t)v;
    }
    if (nxt != cur) {
        rd->set_val(nxt);
    }
    return 0;
}

static const char *panel_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!w || !w->rows || row >= w->row_count || !buf || cap == 0u) return "";
    const z52_panel_row_desc_t *rd = &w->rows[row];
    uint32_t cur = row_cur_val(rd);
    z52_ui_strlcpy(buf, z52_ui_tr(&rd->label, lang), cap);
    if (rd->kind != Z52_PANEL_ROW_TOGGLE && rd->value_labels && cur < rd->count) {
        z52_ui_strlcat(buf, ": ", cap);
        z52_ui_strlcat(buf, z52_ui_tr(&rd->value_labels[cur], lang), cap);
    }
    return buf;
}

static uint8_t panel_is_row_disabled(uint32_t row, const void *ctx) {
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!w || !w->rows || row >= w->row_count) return 0u;
    return row_disabled(&w->rows[row]);
}

static uint8_t panel_get_row_bar(uint32_t row, const void *ctx, z52_ui_row_bar_t *out) {
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!w || !w->rows || !out || row >= w->row_count) return 0u;
    const z52_panel_row_desc_t *rd = &w->rows[row];
    if (rd->kind == Z52_PANEL_ROW_TOGGLE) {
        uint32_t cur = row_cur_val(rd);
        out->mode     = Z52_UI_BAR_TOGGLE;
        out->value    = (cur != 0u) ? 1u : 0u;
        out->count    = 2u;
        out->disabled = row_disabled(rd);
        return 1u;
    }
    if (rd->count < 2u || rd->count > 8u) return 0u;
    uint32_t cur = row_cur_val(rd);
    out->mode     = (rd->kind == Z52_PANEL_ROW_RADIO) ? Z52_UI_BAR_RADIO : Z52_UI_BAR_SEGMENTS;
    out->value    = (rd->kind == Z52_PANEL_ROW_RADIO) ? (uint8_t)cur : (uint8_t)(cur + 1u);
    out->count    = rd->count;
    out->disabled = row_disabled(rd);
    return 1u;
}

static void panel_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    out->title = z52_ui_tr(&w->title, lang);
    out->subtitle = z52_ui_tr(&k_str_panel_hint, lang);
    out->row_count = (uint16_t)w->row_count;
    out->cursor = frame ? frame->row : 0u;
    out->checked_row = -1;
    out->stays_on_pick = 1u;
    out->intercepts_back = 0u;
    out->intercepts_dial = 1u;
    out->show_chevrons = 0u;
    out->format_row = panel_format_row;
    out->is_row_disabled = panel_is_row_disabled;
    out->get_row_bar = panel_get_row_bar;
    out->row_ctx = ctx;
}

const char *z52_widget_panel_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap) {
    (void)buf;
    (void)cap;
    const z52_widget_panel_t *w = (const z52_widget_panel_t *)ctx;
    if (!w) return "";
    uint32_t val = w->get_value ? w->get_value() : 0u;
    if (w->get_short_label) {
        const char *dyn = w->get_short_label(val);
        if (dyn && dyn[0] != '\0') return dyn;
    }
    if (w->short_options && val < w->short_count) {
        return z52_ui_tr(&w->short_options[val], lang);
    }
    return "";
}

const z52_widget_page_t k_z52_widget_panel_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 2u,
        .flags = Z52_VIEW_PAGE_F_IMMEDIATE,
        .viewport_rows = 6u,
        .on_enter = panel_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = panel_on_event,
        .on_commit = panel_on_commit,
        .resolve_item_row = NULL,
    },
    .build_snapshot = panel_build_snapshot,
};

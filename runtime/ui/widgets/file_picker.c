#include "z52_widgets.h"

/*
 * Pure read-only reusable SD FilePicker Widget (v3).
 *
 * Split out of asset_mgr.c so any future feature can browse an SD directory
 * filtered by extension and receive the picked file without pulling in the
 * 16-slot Asset Manager workflow.
 *
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

static const z52_bilingual_text_t k_fp_select_file = { "选择文件", "Select file" };
static const z52_bilingual_text_t k_fp_unnamed     = { "(未命名)", "(Unnamed)" };

uint32_t z52_ui_file_picker_scan(const char *dir, const char *ext_filter) {
    z52_ui_shared_ram_t *ram = z52_ui_ram();
    ram->am_file_count = 0u;
    ram->am_drive = '\0';
    if (!dir) return 0u;
    uint32_t pre_a = z52_fs_mount_gen('A');
    uint32_t pre_b = z52_fs_mount_gen('B');
    uint32_t pre_q = z52_fs_mount_gen('Q');
    uint32_t cnt = 0u;
    char drv = '\0';
    int32_t rc = z52_fs_list_dir(
        dir, ext_filter,
        ram->dir_items, Z52_UI_MAX_DIR_FILES, &cnt, &drv);
    if (rc == Z52_FS_OK) {
        uint32_t pre_gen = (drv == 'A') ? pre_a : (drv == 'B') ? pre_b : (drv == 'Q') ? pre_q : 0u;
        uint32_t post_gen = (drv != '\0') ? z52_fs_mount_gen(drv) : 0u;
        if (drv != '\0' && (post_gen & 1u) != 0u && post_gen == pre_gen) {
            ram->am_file_count = cnt;
            ram->am_drive = drv;
            /* Lock ViewStack to the scanned volume & its verified mount_gen */
            z52_view_stack_t *vs = z52_ui_view_stack();
            if (vs->magic == Z52_VIEW_STACK_MAGIC) {
                vs->bound_drive = (uint8_t)drv;
                vs->bound_mount_gen = post_gen;
            }
        }
    }
    return ram->am_file_count;
}

void z52_ui_file_picker_format_name(const char *name, char *buf, uint32_t cap) {
    if (!buf || cap == 0u) return;
    uint32_t limit = 38u;
    if (cap > 1u && limit >= cap) limit = cap - 1u;
    do {
        z52_ui_format_name(name, buf, cap, limit, 1);
        if (z52_ui_utf8_px_width(buf) <= 980u && z52_ui_utf8_u16_len(buf) <= 38u) {
            break;
        }
        uint32_t cp_len = z52_ui_utf8_u16_len(buf);
        if (cp_len <= 1u) break;
        limit = cp_len - 1u;
    } while (limit > 0u);
}

void z52_ui_file_picker_format_dir(const char *dir, char *buf, uint32_t cap) {
    z52_ui_strlcpy(buf, "SD:/", cap);
    if (dir) {
        z52_ui_strlcat(buf, dir, cap);
    }
    for (char *p = buf; *p; ++p) {
        if (*p == '\\') *p = '/';
    }
}

/* ---- Reusable FilePicker ViewStack Page ---- */

static void fp_on_enter(z52_view_frame_t *frame, void *ctx) {
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame) return;
    uint16_t cnt = (uint16_t)r->am_file_count;
    uint16_t cur = (cnt > 0u && r->am_selected_file < cnt) ? (uint16_t)r->am_selected_file : 0u;
    z52_view_frame_set_list(frame, cnt, cur, (cnt > 0u) ? ((uint32_t)cur + 1u) : 0u, 0u);
}

static void fp_on_resume(z52_view_frame_t *frame, void *ctx) {
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame) return;
    frame->item_count = (uint16_t)r->am_file_count;
}

static int fp_resolve_row(
    const z52_view_frame_t *frame, uint32_t item_id,
    uint32_t *out_row, uint32_t *out_count, void *ctx) {
    (void)frame;
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (out_count) *out_count = r->am_file_count;
    if (item_id > 0u && (item_id - 1u) < r->am_file_count) {
        if (out_row) *out_row = item_id - 1u;
        return 1;
    }
    return 0;
}

static z52_view_result_t fp_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    const z52_widget_file_picker_t *fp = (const z52_widget_file_picker_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_view_result_t res = {0};
    if (!frame || !act) return res;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        if (frame->row >= r->am_file_count) {
            res.op = Z52_VIEW_RES_CONSUMED;
            return res;
        }
        r->am_selected_file = frame->row;
        ((z52_view_frame_t *)frame)->selected_item_id = (uint32_t)frame->row + 1u;
        if (fp && fp->on_file_picked) {
            return fp->on_file_picked(frame->row, &r->dir_items[frame->row], r->am_drive, fp->user_ctx);
        }
        res.op = Z52_VIEW_RES_CONSUMED;
        return res;
    }
    if (act->kind == Z52_UI_ACT_BACK || act->kind == Z52_UI_ACT_MOVE_LEFT) {
        r->am_selected_file = frame->row;
        res.op = Z52_VIEW_RES_POP;
        res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
        return res;
    }
    res.op = Z52_VIEW_RES_DEFAULT;
    return res;
}

static const char *fp_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (row >= r->am_file_count) return "";
    z52_ui_file_picker_format_name(r->dir_items[row].name, buf, cap);
    return buf[0] ? buf : z52_ui_tr(&k_fp_unnamed, lang);
}

static void fp_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_file_picker_t *fp = (const z52_widget_file_picker_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    out->title = (fp && fp->title.en && fp->title.en[0] != '\0')
        ? z52_ui_tr(&fp->title, lang)
        : z52_ui_tr(&k_fp_select_file, lang);
    if (frame && frame->item_count <= 6u && fp && fp->dir) {
        z52_ui_file_picker_format_dir(fp->dir, r->subtitle_buf, sizeof(r->subtitle_buf));
        out->subtitle = r->subtitle_buf;
    } else {
        out->subtitle = NULL;
    }
    out->row_count = frame ? frame->item_count : 0u;
    out->cursor = frame ? frame->row : 0u;
    out->checked_row = -1;
    out->stays_on_pick = 1u;
    out->intercepts_back = 1u;
    out->intercepts_dial = 0u;
    out->show_chevrons = 1u;
    out->format_row = fp_format_row;
    out->row_ctx = ctx;
}

const z52_widget_page_t k_z52_widget_file_picker_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 11u,
        .flags = Z52_VIEW_PAGE_F_CARD_BOUND,
        .viewport_rows = 6u,
        .on_enter = fp_on_enter,
        .on_pause = NULL,
        .on_resume = fp_on_resume,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = fp_on_event,
        .on_commit = NULL,
        .resolve_item_row = fp_resolve_row,
    },
    .build_snapshot = fp_build_snapshot,
};

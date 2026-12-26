#include "z52_widgets.h"

/*
 * Pure read-only multi-layer Asset Manager / FileBrowser widget (v3).
 * Split out of z52_widgets.c; ZERO writable .data/.bss, ZERO heap, ZERO libc.
 */

/* ---- Bilingual Asset Manager UI strings (all ZH glyphs verified in C1.20 face[2]) ---- */

static const z52_bilingual_text_t k_str_import_sd    = { "从 SD 导入",       "Import from SD" };
static const z52_bilingual_text_t k_str_delete       = { "删除",             "Delete" };
static const z52_bilingual_text_t k_str_select_file  = { "选择文件",         "Select file" };
static const z52_bilingual_text_t k_str_save_slot    = { "保存到槽位",       "Save to slot" };
static const z52_bilingual_text_t k_str_del_library  = { "删除槽位",         "Delete from library" };
static const z52_bilingual_text_t k_str_sel_del_slot = { "选择要删除的槽位", "Select slot to delete" };
static const z52_bilingual_text_t k_str_unnamed      = { "(未命名)",         "(Unnamed)" };
static const z52_bilingual_text_t k_str_no_files     = { "无文件: ",         "No files in " };
static const z52_bilingual_text_t k_str_saved_s      = { "已保存 S",         "Saved S" };
static const z52_bilingual_text_t k_str_deleted_s    = { "已删除 S",         "Deleted S" };
static const z52_bilingual_text_t k_str_error        = { "错误 ",            "Error " };
static const z52_bilingual_text_t k_str_cfm_del      = { "确认删除 S",       "Confirm delete S" };
static const z52_bilingual_text_t k_str_cfm_rep      = { "确认覆盖 S",       "Confirm replace S" };
static const z52_bilingual_text_t k_str_new_slot     = { "    + 新建",       "    + New" };

static const z52_widget_page_t k_am_files_page;
static const z52_widget_page_t k_am_options_page;
static const z52_widget_page_t k_am_import_slots_page;
static const z52_widget_page_t k_am_delete_slots_page;


/* =========================================================================
 * 4. Multi-Layer Asset Manager / FileBrowser Widget (Real ViewStack Layers!)
 *    Layer 0: Home (Import / Delete)
 *    Layer 1: FileBrowser (SD file list)  OR  DeleteSlots (with Confirm)
 *    Layer 2: ImportOptions (optional)    OR  ImportSlots (with Confirm)
 *    Layer 3: ImportSlots (when ImportOptions present, with Confirm)
 * ========================================================================= */

static uint32_t amw_slot_count(const z52_asset_mgr_desc_t *desc) {
    if (!desc || desc->slot_max < desc->slot_min) return 0u;
    return (desc->slot_max - desc->slot_min) + 1u;
}

static uint32_t amw_count_occupied(const z52_asset_mgr_desc_t *desc) {
    uint32_t occ = 0u;
    if (!desc || !desc->get_slot_info) return 0u;
    char tmp[32];
    for (uint32_t s = desc->slot_min; s <= desc->slot_max; s++) {
        if (desc->get_slot_info(s, tmp, sizeof(tmp))) occ++;
    }
    return occ;
}

static void amw_rescan_files(const z52_asset_mgr_desc_t *desc) {
    if (!desc) return;
    (void)z52_ui_file_picker_scan(desc->import_dir, desc->ext_filter);
}

static void amw_file_label(const char *name, char *buf, uint32_t cap) {
    z52_ui_file_picker_format_name(name, buf, cap);
}

static void amw_format_sd_dir_subtitle(const z52_asset_mgr_desc_t *d, char *buf, uint32_t cap) {
    z52_ui_file_picker_format_dir(d ? d->import_dir : NULL, buf, cap);
}

static uint32_t amw_populate_slots(const z52_asset_mgr_desc_t *d, int for_import) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->count = 0u;
    r->new_slot = 0u;
    int have_new = 0;
    if (!d) return 0u;
    for (uint32_t s = d->slot_min; s <= d->slot_max && s <= 16u; ++s) {
        if (d->get_slot_info && d->get_slot_info(s, NULL, 0u)) {
            r->slots[r->count++] = (uint8_t)s;
        } else if (for_import && !have_new) {
            r->new_slot = s;
            have_new = 1;
        }
    }
    if (for_import && have_new) {
        for (uint32_t i = r->count; i > 0u; --i) {
            r->slots[i] = r->slots[i - 1u];
        }
        r->slots[0] = (uint8_t)r->new_slot;
        r->count++;
    }
    return r->count;
}

/* ---- Layer 0: Asset Manager Home ---- */

static void amw_home_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame || !w || !w->desc) return;
    if (r->am_owner != w->desc) {
        r->am_owner = w->desc;
        r->home_row = 0u;
        r->am_selected_file = 0u;
    }
    if (w->desc->on_prepare) {
        w->desc->on_prepare();
    }
    r->option_row = 0u;
    r->pager_owner = NULL;
    r->am_status[0] = '\0';
    r->am_pop_to_home = 0u;
    uint16_t cnt = amw_count_occupied(w->desc) ? 2u : 1u;
    uint16_t cur = (r->home_row < cnt) ? (uint16_t)r->home_row : 0u;
    z52_view_frame_set_list(frame, cnt, cur, (uint32_t)cur + 1u, 0u);
}

static void amw_home_on_resume(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    if (!frame || !w || !w->desc) return;
    uint16_t cnt = amw_count_occupied(w->desc) ? 2u : 1u;
    uint16_t cur = (frame->row < cnt) ? frame->row : 0u;
    z52_view_frame_set_list(frame, cnt, cur, (uint32_t)cur + 1u, 0u);
}

static z52_view_result_t amw_home_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_view_result_t res = {0};
    if (!frame || !act || !w || !w->desc) return res;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        r->am_status[0] = '\0';
        r->home_row = frame->row;
        if (frame->row == 1u) {
            if (amw_populate_slots(w->desc, 0) > 0u) {
                /* Bind delete-slot ViewStack session to currently mounted library volume */
                z52_view_stack_t *vs = z52_ui_view_stack();
                if (vs->magic == Z52_VIEW_STACK_MAGIC) {
                    static const char k_lib_drvs[3] = { 'Q', 'A', 'B' };
                    for (uint32_t di = 0u; di < 3u; di++) {
                        uint32_t dg = z52_fs_mount_gen(k_lib_drvs[di]);
                        if ((dg & 1u) != 0u) {
                            vs->bound_drive = (uint8_t)k_lib_drvs[di];
                            vs->bound_mount_gen = dg;
                            break;
                        }
                    }
                }
                res.op = Z52_VIEW_RES_PUSH;
                res.next_page = &k_am_delete_slots_page.base;
                res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
                return res;
            }
            res.op = Z52_VIEW_RES_CONSUMED;
            res.dirty_mask = Z52_VIEW_DIRTY_FULL;
            return res;
        }
        amw_rescan_files(w->desc);
        if (r->am_file_count > 0u) {
            res.op = Z52_VIEW_RES_PUSH;
            res.next_page = &k_am_files_page.base;
            res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
            return res;
        }
        z52_ui_strlcpy(r->am_status, z52_ui_tr(&k_str_no_files, r->active_lang), sizeof(r->am_status));
        z52_ui_strlcat(r->am_status, w->desc->import_dir, sizeof(r->am_status));
        res.op = Z52_VIEW_RES_CONSUMED;
        res.dirty_mask = Z52_VIEW_DIRTY_TITLE | Z52_VIEW_DIRTY_STATUS;
        return res;
    }
    res.op = Z52_VIEW_RES_DEFAULT;
    return res;
}

static const char *amw_home_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)buf;
    (void)cap;
    (void)ctx;
    return row ? z52_ui_tr(&k_str_delete, lang) : z52_ui_tr(&k_str_import_sd, lang);
}

static void amw_home_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    out->title = r->am_status[0] ? r->am_status : z52_ui_tr(&w->title, lang);
    amw_format_sd_dir_subtitle(w->desc, r->subtitle_buf, sizeof(r->subtitle_buf));
    out->subtitle = r->subtitle_buf;
    out->row_count = frame ? frame->item_count : 0u;
    out->cursor = frame ? frame->row : 0u;
    out->checked_row = -1;
    out->stays_on_pick = 1u;
    out->intercepts_back = 0u; /* Layer 0 Left/Back exits to parent menu */
    out->intercepts_dial = 0u;
    out->show_chevrons = 1u;
    out->format_row = amw_home_format_row;
    out->row_ctx = ctx;
}

const z52_widget_page_t k_z52_widget_am_home_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 10u,
        .flags = 0u,
        .viewport_rows = 6u,
        .on_enter = amw_home_on_enter,
        .on_pause = NULL,
        .on_resume = amw_home_on_resume,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = amw_home_on_event,
        .on_commit = NULL,
        .resolve_item_row = NULL,
    },
    .build_snapshot = amw_home_build_snapshot,
};

/* ---- Layer 1: FileBrowser (SD file list) ---- */

static void amw_files_on_enter(z52_view_frame_t *frame, void *ctx) {
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame) return;
    uint16_t cnt = (uint16_t)r->am_file_count;
    uint16_t cur = (cnt > 0u && r->am_selected_file < cnt) ? (uint16_t)r->am_selected_file : 0u;
    z52_view_frame_set_list(frame, cnt, cur, (cnt > 0u) ? ((uint32_t)cur + 1u) : 0u, 0u);
}

static void amw_files_on_resume(z52_view_frame_t *frame, void *ctx) {
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame) return;
    frame->item_count = (uint16_t)r->am_file_count;
}

static int amw_files_resolve_row(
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

static z52_view_result_t amw_files_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_view_result_t res = {0};
    if (!frame || !act || !w || !w->desc) return res;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        if (frame->row >= r->am_file_count) {
            res.op = Z52_VIEW_RES_CONSUMED;
            return res;
        }
        if (r->am_selected_file != frame->row) {
            r->option_row = 0u;
        }
        r->am_selected_file = frame->row;
        /* Update selected_item_id on current frame so pop restores exact file row */
        ((z52_view_frame_t *)frame)->selected_item_id = (uint32_t)frame->row + 1u;
        res.op = Z52_VIEW_RES_PUSH;
        res.next_page = (w->desc->option_count > 0u)
            ? &k_am_options_page.base
            : &k_am_import_slots_page.base;
        res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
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

static const char *amw_files_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (row >= r->am_file_count) return "";
    amw_file_label(r->dir_items[row].name, buf, cap);
    return buf[0] ? buf : z52_ui_tr(&k_str_unnamed, lang);
}

static void amw_files_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    out->title = z52_ui_tr(&k_str_select_file, lang);
    if (frame && frame->item_count <= 6u) {
        amw_format_sd_dir_subtitle(w->desc, r->subtitle_buf, sizeof(r->subtitle_buf));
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
    out->format_row = amw_files_format_row;
    out->row_ctx = ctx;
}

static const z52_widget_page_t k_am_files_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 11u,
        .flags = Z52_VIEW_PAGE_F_CARD_BOUND,
        .viewport_rows = 6u,
        .on_enter = amw_files_on_enter,
        .on_pause = NULL,
        .on_resume = amw_files_on_resume,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = amw_files_on_event,
        .on_commit = NULL,
        .resolve_item_row = amw_files_resolve_row,
    },
    .build_snapshot = amw_files_build_snapshot,
};

/* ---- Layer 2 (optional): Import Options ---- */

static void amw_options_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!frame || !w || !w->desc) return;
    uint16_t cnt = (uint16_t)w->desc->option_count;
    uint16_t cur = (cnt > 0u && r->option_row < cnt) ? (uint16_t)r->option_row : 0u;
    z52_view_frame_set_list(frame, cnt, cur, (uint32_t)cur + 1u, 0u);
}

static z52_view_result_t amw_options_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    (void)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_view_result_t res = {0};
    if (!frame || !act) return res;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        r->option_row = frame->row;
        ((z52_view_frame_t *)frame)->selected_item_id = (uint32_t)frame->row + 1u;
        res.op = Z52_VIEW_RES_PUSH;
        res.next_page = &k_am_import_slots_page.base;
        res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
        return res;
    }
    if (act->kind == Z52_UI_ACT_BACK || act->kind == Z52_UI_ACT_MOVE_LEFT) {
        res.op = Z52_VIEW_RES_POP;
        res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
        return res;
    }
    res.op = Z52_VIEW_RES_DEFAULT;
    return res;
}

static const char *amw_options_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    (void)vs;
    (void)frame;
    (void)buf;
    (void)cap;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    if (!w || !w->desc || !w->desc->options || row >= w->desc->option_count) return "";
    const z52_import_option_t *opt = &w->desc->options[row];
    if (lang == FW_LANG_ZH && opt->label_zh && opt->label_zh[0] != '\0') {
        return opt->label_zh;
    }
    return opt->label ? opt->label : "";
}

static void amw_options_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (lang == FW_LANG_ZH && w->desc->option_title_zh && w->desc->option_title_zh[0] != '\0') {
        out->title = w->desc->option_title_zh;
    } else {
        out->title = w->desc->option_title ? w->desc->option_title : z52_ui_tr(&w->title, lang);
    }
    if (frame && frame->item_count <= 6u && r->am_selected_file < r->am_file_count) {
        amw_file_label(r->dir_items[r->am_selected_file].name, r->subtitle_buf, sizeof(r->subtitle_buf));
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
    out->format_row = amw_options_format_row;
    out->row_ctx = ctx;
}

static const z52_widget_page_t k_am_options_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 12u,
        .flags = Z52_VIEW_PAGE_F_CARD_BOUND,
        .viewport_rows = 6u,
        .on_enter = amw_options_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = amw_options_on_event,
        .on_commit = NULL,
        .resolve_item_row = NULL,
    },
    .build_snapshot = amw_options_build_snapshot,
};

/* ---- Layer 2/3: Target Import Slots & Delete Slots (with ViewStack In-Place Confirm!) ---- */

static void amw_import_slots_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    if (!frame || !w || !w->desc) return;
    uint32_t cnt = amw_populate_slots(w->desc, 1);
    z52_view_frame_set_list(frame, (uint16_t)cnt, 0u, (cnt > 0u) ? (uint32_t)z52_ui_ram()->slots[0] : 0u, 0u);
}

static void amw_delete_slots_on_enter(z52_view_frame_t *frame, void *ctx) {
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    if (!frame || !w || !w->desc) return;
    uint32_t cnt = amw_populate_slots(w->desc, 0);
    z52_view_frame_set_list(frame, (uint16_t)cnt, 0u, (cnt > 0u) ? (uint32_t)z52_ui_ram()->slots[0] : 0u, 0u);
}

static z52_view_result_t amw_slots_on_event_common(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, int deleting) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_view_result_t res = {0};
    if (!frame || !act) return res;
    if (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_MOVE_RIGHT) {
        if (frame->row >= r->count) {
            res.op = Z52_VIEW_RES_CONSUMED;
            return res;
        }
        uint32_t slot = r->slots[frame->row];
        if (!deleting && slot == r->new_slot) {
            /* Empty slot: import directly without overwrite confirm */
            res.op = Z52_VIEW_RES_COMMIT;
            res.param = slot;
            res.item_id = slot;
            res.value = 0;
            res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_STATUS;
            return res;
        }
        /* Occupied slot or delete: format prompt via reusable confirm module & enter confirm state */
        z52_ui_confirm_set_slot_prompt(deleting ? &k_str_cfm_del : &k_str_cfm_rep, slot, r->active_lang);
        res.op = Z52_VIEW_RES_BEGIN_CONFIRM;
        res.param = slot;
        res.item_id = slot;
        res.value = deleting ? 1 : 0;
        res.dirty_mask = Z52_VIEW_DIRTY_ROW | Z52_VIEW_DIRTY_STATUS;
        return res;
    }
    if (act->kind == Z52_UI_ACT_BACK || act->kind == Z52_UI_ACT_MOVE_LEFT) {
        res.op = Z52_VIEW_RES_POP;
        res.dirty_mask = Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE;
        return res;
    }
    res.op = Z52_VIEW_RES_DEFAULT;
    return res;
}

static z52_view_result_t amw_import_slots_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    (void)ctx;
    return amw_slots_on_event_common(frame, act, 0);
}

static z52_view_result_t amw_delete_slots_on_event(
    const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx) {
    (void)ctx;
    return amw_slots_on_event_common(frame, act, 1);
}

static int amw_slots_on_commit_common(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx, int deleting) {
    (void)frame;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!w || !w->desc || !commit) return -1;
    uint32_t slot = commit->target_slot;
    int32_t rc = -1;
    if (deleting) {
        if (!w->desc->delete_slot) return -1;
        rc = w->desc->delete_slot(slot);
    } else {
        if (!w->desc->import_file || r->am_selected_file >= r->am_file_count) return -1;
        if (w->desc->option_count > 0u && (!w->desc->options || r->option_row >= w->desc->option_count)) return -1;
        rc = w->desc->import_file(
            &r->dir_items[r->am_selected_file],
            r->am_drive,
            slot,
            w->desc->option_count ? w->desc->options[r->option_row].value : 0u);
    }
    char num[12];
    const z52_bilingual_text_t *prefix = rc
        ? &k_str_error
        : (deleting ? &k_str_deleted_s : &k_str_saved_s);
    z52_ui_strlcpy(r->am_status, z52_ui_tr(prefix, r->active_lang), sizeof(r->am_status));
    if (rc < 0) z52_ui_strlcat(r->am_status, "-", sizeof(r->am_status));
    z52_ui_fmt_u32(num, sizeof(num), rc ? (rc < 0 ? 0u - (uint32_t)rc : (uint32_t)rc) : slot, 2u);
    z52_ui_strlcat(r->am_status, num, sizeof(r->am_status));
    r->am_pop_to_home = 1u;
    return 0;
}

static int amw_import_slots_on_commit(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx) {
    return amw_slots_on_commit_common(frame, commit, ctx, 0);
}

static int amw_delete_slots_on_commit(
    const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx) {
    return amw_slots_on_commit_common(frame, commit, ctx, 1);
}

static const char *amw_slots_format_row_common(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx, int deleting) {
    (void)frame;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!w || !w->desc || row >= r->count) return "";
    uint32_t slot = r->slots[row];
    int confirm = (vs && vs->edit.mode == Z52_VIEW_EDIT_CONFIRM && vs->edit.target_slot == slot);
    char name[32] = {0};
    uint32_t prefix = z52_ui_strlcpy(
        buf,
        confirm ? z52_ui_tr(deleting ? &k_str_cfm_del : &k_str_cfm_rep, lang) : "S",
        cap);
    z52_ui_fmt_u32(buf + prefix, cap - prefix, slot, 2u);
    if (confirm) {
        z52_ui_strlcat(buf, "?", cap);
    } else if (!deleting && slot == r->new_slot) {
        z52_ui_strlcat(buf, z52_ui_tr(&k_str_new_slot, lang), cap);
    } else {
        if (w->desc->get_slot_info) {
            w->desc->get_slot_info(slot, name, sizeof(name));
        }
        z52_ui_strlcat(buf, "    ", cap);
        z52_ui_strlcat(buf, name, cap);
    }
    return buf;
}

static const char *amw_import_slots_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    return amw_slots_format_row_common(vs, frame, row, lang, buf, cap, ctx, 0);
}

static const char *amw_delete_slots_format_row(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t row, uint32_t lang, char *buf, uint32_t cap, const void *ctx) {
    return amw_slots_format_row_common(vs, frame, row, lang, buf, cap, ctx, 1);
}

static void amw_import_slots_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    z52_ui_shared_ram_t *r = z52_ui_ram();
    out->title = z52_ui_tr(&k_str_save_slot, lang);
    if (frame && frame->item_count <= 6u && r->am_selected_file < r->am_file_count) {
        amw_file_label(r->dir_items[r->am_selected_file].name, r->subtitle_buf, sizeof(r->subtitle_buf));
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
    out->show_chevrons = 0u;
    out->format_row = amw_import_slots_format_row;
    out->row_ctx = ctx;
}

static void amw_delete_slots_build_snapshot(
    const z52_view_stack_t *vs, const z52_view_frame_t *frame,
    uint32_t lang, const void *ctx, z52_ui_view_snapshot_t *out) {
    (void)vs;
    out->title = z52_ui_tr(&k_str_del_library, lang);
    out->subtitle = (frame && frame->item_count <= 6u) ? z52_ui_tr(&k_str_sel_del_slot, lang) : NULL;
    out->row_count = frame ? frame->item_count : 0u;
    out->cursor = frame ? frame->row : 0u;
    out->checked_row = -1;
    out->stays_on_pick = 1u;
    out->intercepts_back = 1u;
    out->intercepts_dial = 0u;
    out->show_chevrons = 0u;
    out->format_row = amw_delete_slots_format_row;
    out->row_ctx = ctx;
}

static const z52_widget_page_t k_am_import_slots_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 13u,
        .flags = Z52_VIEW_PAGE_F_CARD_BOUND,
        .viewport_rows = 6u,
        .on_enter = amw_import_slots_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = amw_import_slots_on_event,
        .on_commit = amw_import_slots_on_commit,
        .resolve_item_row = NULL,
    },
    .build_snapshot = amw_import_slots_build_snapshot,
};

static const z52_widget_page_t k_am_delete_slots_page = {
    .base = {
        .feature_id = 0u,
        .page_id = 14u,
        .flags = Z52_VIEW_PAGE_F_CARD_BOUND,
        .viewport_rows = 6u,
        .on_enter = amw_delete_slots_on_enter,
        .on_pause = NULL,
        .on_resume = NULL,
        .on_exit = NULL,
        .on_refresh = NULL,
        .on_event = amw_delete_slots_on_event,
        .on_commit = amw_delete_slots_on_commit,
        .resolve_item_row = NULL,
    },
    .build_snapshot = amw_delete_slots_build_snapshot,
};

const char *z52_widget_am_parent_value(const void *ctx, uint32_t lang, char *buf, uint32_t cap) {
    (void)lang;
    const z52_widget_asset_mgr_t *w = (const z52_widget_asset_mgr_t *)ctx;
    if (!w || !w->desc || !buf || cap == 0u) return "";
    char num[8];
    z52_ui_fmt_u32(num, sizeof(num), amw_count_occupied(w->desc), 1u);
    z52_ui_strlcpy(buf, num, cap);
    z52_ui_strlcat(buf, "/", cap);
    z52_ui_fmt_u32(num, sizeof(num), amw_slot_count(w->desc), 1u);
    z52_ui_strlcat(buf, num, cap);
    return buf;
}


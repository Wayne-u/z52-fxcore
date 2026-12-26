#include "z52_view_stack.h"

static void vs_zero_bytes(uint8_t *dst, uint32_t n) {
    volatile uint8_t *p = dst;
    for (uint32_t i = 0u; i < n; i++) {
        p[i] = 0u;
    }
}

static const z52_view_page_desc_t *frame_desc(const z52_view_frame_t *f) {
    if (!f || f->desc_va == 0ULL) {
        return (const z52_view_page_desc_t *)0;
    }
    return (const z52_view_page_desc_t *)(uintptr_t)f->desc_va;
}

static uint16_t page_viewport(const z52_view_page_desc_t *desc) {
    return (desc && desc->viewport_rows > 0u) ? desc->viewport_rows : 6u;
}

static void clamp_scroll(z52_view_frame_t *f, const z52_view_page_desc_t *desc) {
    if (f->item_count == 0u) {
        f->row = 0u;
        f->scroll_top = 0u;
        f->flags |= Z52_VIEW_FRAME_F_EMPTY;
        return;
    }
    f->flags &= (uint16_t)~Z52_VIEW_FRAME_F_EMPTY;
    if (f->row >= f->item_count) {
        f->row = (uint16_t)(f->item_count - 1u);
    }
    uint16_t vp = page_viewport(desc);
    if (f->row < f->scroll_top) {
        f->scroll_top = f->row;
    } else if ((uint32_t)f->row >= (uint32_t)f->scroll_top + (uint32_t)vp) {
        f->scroll_top = (uint16_t)(f->row - vp + 1u);
    }
    if (f->item_count <= vp) {
        f->scroll_top = 0u;
    } else if (f->scroll_top > (uint16_t)(f->item_count - vp)) {
        f->scroll_top = (uint16_t)(f->item_count - vp);
    }
}

static void clear_edit_state(z52_view_stack_t *vs) {
    vs_zero_bytes((uint8_t *)&vs->edit, (uint32_t)sizeof(vs->edit));
}

static uint32_t alloc_page_gen(z52_view_stack_t *vs) {
    vs->next_page_gen++;
    if (vs->next_page_gen == 0u) {
        vs->next_page_gen = 1u;
    }
    return vs->next_page_gen;
}

static uint32_t bump_session_gen(z52_view_stack_t *vs) {
    vs->session_gen++;
    if (vs->session_gen == 0u) {
        vs->session_gen = 1u;
    }
    return vs->session_gen;
}

void z52_view_frame_set_list(
    z52_view_frame_t *frame, uint16_t item_count, uint16_t row, uint32_t selected_item_id, uint16_t scroll_top) {
    if (!frame) return;
    frame->item_count = item_count;
    frame->row = row;
    frame->selected_item_id = selected_item_id;
    frame->scroll_top = scroll_top;
    clamp_scroll(frame, frame_desc(frame));
}

void z52_view_stack_init(
    z52_view_stack_t *vs, uint8_t domain, char drive, uint32_t mount_gen, uint8_t language) {
    if (!vs) return;
    uint32_t prev_sess = (vs->magic == Z52_VIEW_STACK_MAGIC) ? vs->session_gen : 0u;
    uint32_t prev_pgen = (vs->magic == Z52_VIEW_STACK_MAGIC) ? vs->next_page_gen : 0u;
    vs_zero_bytes((uint8_t *)vs, (uint32_t)sizeof(*vs));
    vs->magic = Z52_VIEW_STACK_MAGIC;
    vs->domain = domain;
    vs->bound_drive = (uint8_t)drive;
    vs->bound_mount_gen = mount_gen;
    vs->language = language;
    vs->session_gen = prev_sess;
    vs->next_page_gen = prev_pgen;
    (void)bump_session_gen(vs);
}

int z52_view_push(
    z52_view_stack_t *vs, const z52_view_page_desc_t *page, uint32_t param, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC || !page) {
        return Z52_VIEW_ERR_ARG;
    }
    if (vs->dispatch_lock != 0u) {
        vs->recursive_blocks++;
        return Z52_VIEW_ERR_RECURSIVE;
    }
    if (vs->depth >= Z52_VIEW_STACK_MAX_DEPTH) {
        vs->stack_full_count++;
        vs->pending_dirty |= Z52_VIEW_DIRTY_STATUS;
        return Z52_VIEW_ERR_STACK_FULL;
    }

    clear_edit_state(vs);

    if (vs->depth > 0u) {
        z52_view_frame_t *parent = &vs->frames[vs->depth - 1u];
        const z52_view_page_desc_t *pdesc = frame_desc(parent);
        parent->flags |= Z52_VIEW_FRAME_F_PAUSED;
        if (pdesc && pdesc->on_pause) {
            vs->dispatch_lock = 1u;
            pdesc->on_pause(parent, ctx);
            vs->dispatch_lock = 0u;
        }
    }

    z52_view_frame_t *child = &vs->frames[vs->depth];
    vs_zero_bytes((uint8_t *)child, (uint32_t)sizeof(*child));
    child->feature_id = page->feature_id;
    child->page_id = page->page_id;
    child->flags = (page->flags & Z52_VIEW_PAGE_F_CARD_BOUND) ? Z52_VIEW_FRAME_F_CARD_BOUND : 0u;
    child->page_gen = alloc_page_gen(vs);
    child->param = param;
    child->desc_va = (uint64_t)(uintptr_t)page;
    vs->depth++;

    if (page->on_enter) {
        vs->dispatch_lock = 1u;
        page->on_enter(child, ctx);
        vs->dispatch_lock = 0u;
    }
    clamp_scroll(child, page);
    vs->pending_dirty |= (Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE);
    return Z52_VIEW_OK;
}

int z52_view_pop(z52_view_stack_t *vs, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC) {
        return Z52_VIEW_ERR_ARG;
    }
    if (vs->dispatch_lock != 0u) {
        vs->recursive_blocks++;
        return Z52_VIEW_ERR_RECURSIVE;
    }
    if (vs->depth == 0u || vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        return Z52_VIEW_ERR_STACK_EMPTY;
    }

    clear_edit_state(vs);

    z52_view_frame_t *top = &vs->frames[vs->depth - 1u];
    const z52_view_page_desc_t *tdesc = frame_desc(top);
    if (tdesc && tdesc->on_exit) {
        vs->dispatch_lock = 1u;
        tdesc->on_exit(top, ctx);
        vs->dispatch_lock = 0u;
    }
    vs_zero_bytes((uint8_t *)top, (uint32_t)sizeof(*top));
    vs->depth--;

    if (vs->depth > 0u) {
        z52_view_frame_t *parent = &vs->frames[vs->depth - 1u];
        const z52_view_page_desc_t *pdesc = frame_desc(parent);
        uint16_t saved_row = parent->row;
        uint16_t saved_scroll = parent->scroll_top;
        uint32_t saved_item_id = parent->selected_item_id;
        parent->flags &= (uint16_t)~Z52_VIEW_FRAME_F_PAUSED;

        if (pdesc && pdesc->on_resume) {
            vs->dispatch_lock = 1u;
            pdesc->on_resume(parent, ctx);
            vs->dispatch_lock = 0u;
        }
        /* Restore position by stable item_id first; fallback to nearest valid row or empty-safe state. */
        if (pdesc && pdesc->resolve_item_row) {
            uint32_t resolved_row = saved_row;
            uint32_t resolved_cnt = parent->item_count;
            vs->dispatch_lock = 1u;
            int found = pdesc->resolve_item_row(parent, saved_item_id, &resolved_row, &resolved_cnt, ctx);
            vs->dispatch_lock = 0u;
            parent->item_count = (resolved_cnt > 0xFFFFu) ? 0xFFFFu : (uint16_t)resolved_cnt;
            if (parent->item_count == 0u) {
                parent->row = 0u;
                parent->scroll_top = 0u;
                parent->selected_item_id = 0u;
            } else if (found && resolved_row < parent->item_count) {
                parent->row = (uint16_t)resolved_row;
                parent->scroll_top = saved_scroll;
            } else {
                parent->row = (saved_row < parent->item_count)
                    ? saved_row
                    : (uint16_t)(parent->item_count - 1u);
                parent->scroll_top = saved_scroll;
                parent->selected_item_id = 0u; /* Clear stale deleted item_id */
            }
        }
        clamp_scroll(parent, pdesc);
        vs->pending_dirty |= (Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE);
    }
    return Z52_VIEW_OK;
}

int z52_view_replace(
    z52_view_stack_t *vs, const z52_view_page_desc_t *page, uint32_t param, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC || !page) {
        return Z52_VIEW_ERR_ARG;
    }
    if (vs->dispatch_lock != 0u) {
        vs->recursive_blocks++;
        return Z52_VIEW_ERR_RECURSIVE;
    }
    if (vs->depth == 0u || vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        return Z52_VIEW_ERR_STACK_EMPTY;
    }

    clear_edit_state(vs);

    z52_view_frame_t *slot = &vs->frames[vs->depth - 1u];
    const z52_view_page_desc_t *old_desc = frame_desc(slot);
    if (old_desc && old_desc->on_exit) {
        vs->dispatch_lock = 1u;
        old_desc->on_exit(slot, ctx);
        vs->dispatch_lock = 0u;
    }

    vs_zero_bytes((uint8_t *)slot, (uint32_t)sizeof(*slot));
    slot->feature_id = page->feature_id;
    slot->page_id = page->page_id;
    slot->flags = (page->flags & Z52_VIEW_PAGE_F_CARD_BOUND) ? Z52_VIEW_FRAME_F_CARD_BOUND : 0u;
    slot->page_gen = alloc_page_gen(vs);
    slot->param = param;
    slot->desc_va = (uint64_t)(uintptr_t)page;

    if (page->on_enter) {
        vs->dispatch_lock = 1u;
        page->on_enter(slot, ctx);
        vs->dispatch_lock = 0u;
    }
    clamp_scroll(slot, page);
    vs->pending_dirty |= (Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE);
    return Z52_VIEW_OK;
}

const z52_view_frame_t *z52_view_current(const z52_view_stack_t *vs) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC || vs->depth == 0u || vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        return (const z52_view_frame_t *)0;
    }
    return &vs->frames[vs->depth - 1u];
}

uint32_t z52_view_refresh(z52_view_stack_t *vs, uint32_t dirty_mask, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC) {
        return Z52_VIEW_DIRTY_NONE;
    }
    uint32_t merged = dirty_mask | (uint32_t)vs->pending_dirty;
    vs->pending_dirty = 0u;
    if (merged == Z52_VIEW_DIRTY_NONE || vs->depth == 0u || vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        return Z52_VIEW_DIRTY_NONE;
    }
    const z52_view_frame_t *top = &vs->frames[vs->depth - 1u];
    const z52_view_page_desc_t *desc = frame_desc(top);
    if (!desc || !desc->on_refresh) {
        return merged;
    }
    uint32_t applied = merged;
    uint8_t prev_lock = vs->dispatch_lock;
    vs->dispatch_lock = 1u;
    applied = desc->on_refresh(top, merged, ctx);
    vs->dispatch_lock = prev_lock;
    return applied;
}

void z52_view_reset(z52_view_stack_t *vs, uint32_t reason, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC) {
        return;
    }
    if (vs->dispatch_lock != 0u) {
        vs->recursive_blocks++;
        return;
    }
    clear_edit_state(vs);

    if (vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        vs->depth = Z52_VIEW_STACK_MAX_DEPTH;
    }
    if (reason == Z52_VIEW_RESET_NORMAL) {
        /* Unwind top-to-bottom calling each page's on_exit exactly once (never on_resume). */
        while (vs->depth > 0u) {
            z52_view_frame_t *top = &vs->frames[vs->depth - 1u];
            const z52_view_page_desc_t *desc = frame_desc(top);
            if (desc && desc->on_exit) {
                vs->dispatch_lock = 1u;
                desc->on_exit(top, ctx);
                vs->dispatch_lock = 0u;
            }
            vs_zero_bytes((uint8_t *)top, (uint32_t)sizeof(*top));
            vs->depth--;
        }
    } else {
        /* Warm resume or card swap: immediately invalidate stale frames without dereferencing windows. */
        vs_zero_bytes((uint8_t *)vs->frames, (uint32_t)sizeof(vs->frames));
        vs->depth = 0u;
    }

    vs->pending_dirty = 0u;
    (void)bump_session_gen(vs);
}

uint32_t z52_view_on_language_change(z52_view_stack_t *vs, uint8_t new_language, void *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC) {
        return Z52_VIEW_DIRTY_NONE;
    }
    vs->language = new_language;
    /* Never clears the stack or alters settings; refreshes current view only. */
    return z52_view_refresh(vs, Z52_VIEW_DIRTY_LANGUAGE | Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_TITLE, ctx);
}

/* ---- Native C1.20 event normalization & unified event router ---- */

int z52_view_normalize_fw_event(
    uint32_t fw_event_code,
    int16_t  dial_steps,
    uint8_t  domain,
    uint32_t session_gen,
    uint32_t page_gen,
    uint32_t mount_gen,
    z52_ui_action_t *out_act) {
    if (!out_act) return 0;
    vs_zero_bytes((uint8_t *)out_act, (uint32_t)sizeof(*out_act));
    out_act->domain = domain;
    out_act->session_gen = session_gen;
    out_act->page_gen = page_gen;
    out_act->mount_gen = mount_gen;

    int32_t abs_steps = (dial_steps > 0)
        ? (int32_t)dial_steps
        : (dial_steps < 0 ? -(int32_t)dial_steps : 1);
    int16_t steps = (abs_steps > 32767) ? (int16_t)32767 : (int16_t)abs_steps;

    switch (fw_event_code) {
        case Z52_FW_EVT_UP:
            out_act->kind = Z52_UI_ACT_MOVE_UP;
            out_act->source = Z52_UI_SRC_KEY;
            out_act->delta = -1;
            return 1;
        case Z52_FW_EVT_DOWN:
            out_act->kind = Z52_UI_ACT_MOVE_DOWN;
            out_act->source = Z52_UI_SRC_KEY;
            out_act->delta = 1;
            return 1;
        case Z52_FW_EVT_LEFT:
            out_act->kind = Z52_UI_ACT_MOVE_LEFT;
            out_act->source = Z52_UI_SRC_KEY;
            out_act->delta = -1;
            return 1;
        case Z52_FW_EVT_RIGHT:
            out_act->kind = Z52_UI_ACT_MOVE_RIGHT;
            out_act->source = Z52_UI_SRC_KEY;
            out_act->delta = 1;
            return 1;
        case Z52_FW_EVT_OK:
            out_act->kind = Z52_UI_ACT_CONFIRM;
            out_act->source = Z52_UI_SRC_KEY;
            return 1;
        case Z52_FW_EVT_TOUCH_OK:
            out_act->kind = Z52_UI_ACT_CONFIRM;
            out_act->source = Z52_UI_SRC_TOUCH;
            return 1;
        case Z52_FW_EVT_TOUCH_DOWN:
            out_act->kind = Z52_UI_ACT_TOUCH_HIT;
            out_act->source = Z52_UI_SRC_TOUCH;
            return 1;
        case Z52_FW_EVT_BACK:
            out_act->kind = Z52_UI_ACT_BACK;
            out_act->source = Z52_UI_SRC_KEY;
            return 1;
        case Z52_FW_EVT_MAIN_DIAL_L:
            out_act->kind = Z52_UI_ACT_ADJUST;
            out_act->source = Z52_UI_SRC_DIAL_MAIN;
            out_act->delta = (int16_t)-steps;
            return 1;
        case Z52_FW_EVT_MAIN_DIAL_R:
            out_act->kind = Z52_UI_ACT_ADJUST;
            out_act->source = Z52_UI_SRC_DIAL_MAIN;
            out_act->delta = steps;
            return 1;
        case Z52_FW_EVT_SUB_DIAL_L:
            out_act->kind = Z52_UI_ACT_ADJUST;
            out_act->source = Z52_UI_SRC_DIAL_SUB;
            out_act->delta = (int16_t)-steps;
            return 1;
        case Z52_FW_EVT_SUB_DIAL_R:
            out_act->kind = Z52_UI_ACT_ADJUST;
            out_act->source = Z52_UI_SRC_DIAL_SUB;
            out_act->delta = steps;
            return 1;
        case Z52_FW_EVT_MENU:
        case Z52_FW_EVT_HALF_PRESS_EXIT:
            out_act->kind = Z52_UI_ACT_EXIT;
            out_act->source = Z52_UI_SRC_KEY;
            return 1;
        default:
            out_act->kind = Z52_UI_ACT_NONE;
            return 0; /* Unmanaged native event -> passthrough */
    }
}

static int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static int invoke_commit(
    z52_view_stack_t *vs,
    const z52_view_frame_t *top,
    const z52_view_page_desc_t *desc,
    const z52_view_commit_t *commit,
    void *ctx) {
    if (!desc || !desc->on_commit) {
        vs->commit_count++;
        return 0;
    }
    vs->dispatch_lock = 1u;
    int rc = desc->on_commit(top, commit, ctx);
    vs->dispatch_lock = 0u;
    if (rc == 0) {
        vs->commit_count++;
    }
    return rc;
}

int z52_view_dispatch_event(
    z52_view_stack_t      *vs,
    const z52_ui_action_t *act,
    uint32_t               current_mount_gen,
    void                  *ctx) {
    if (!vs || vs->magic != Z52_VIEW_STACK_MAGIC || !act) {
        return Z52_VIEW_EVT_PASSTHROUGH;
    }
    if (act->kind == Z52_UI_ACT_NONE) {
        return Z52_VIEW_EVT_PASSTHROUGH;
    }
    if (vs->dispatch_lock != 0u) {
        vs->recursive_blocks++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }
    if (vs->depth == 0u || vs->depth > Z52_VIEW_STACK_MAX_DEPTH) {
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }

    z52_view_frame_t *top = &vs->frames[vs->depth - 1u];
    const z52_view_page_desc_t *desc = frame_desc(top);
    if (!desc) {
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }

    /* 1. Card-swap / mount_gen invalidation check (stale card session dropped with 0 commits) */
    if (vs->bound_mount_gen != 0u &&
        ((top->flags & Z52_VIEW_FRAME_F_CARD_BOUND) != 0u || vs->edit.mode == Z52_VIEW_EDIT_CONFIRM) &&
        current_mount_gen != vs->bound_mount_gen) {
        z52_view_reset(vs, Z52_VIEW_RESET_CARD_SWAP, ctx);
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }

    /* 2. Ownership & generation validation */
    if (act->domain != vs->domain ||
        act->session_gen != vs->session_gen ||
        act->page_gen != top->page_gen) {
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }
    if (act->feature_id != 0u && act->feature_id != top->feature_id) {
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }
    if (act->mount_gen != 0u && vs->bound_mount_gen != 0u && act->mount_gen != vs->bound_mount_gen) {
        vs->dropped_events++;
        return Z52_VIEW_EVT_DROPPED_STALE;
    }
    if (act->has_row) {
        if (top->item_count == 0u || act->row >= top->item_count) {
            vs->dropped_events++;
            return Z52_VIEW_EVT_DROPPED_STALE;
        }
    }

    /* Global exit action (MENU / half-press shutter) */
    if (act->kind == Z52_UI_ACT_EXIT) {
        z52_view_reset(vs, Z52_VIEW_RESET_NORMAL, ctx);
        return Z52_VIEW_EVT_CONSUMED;
    }

    /* 3. Highest priority: active in-place confirmation (Back ONLY cancels confirm, never pops page) */
    if (vs->edit.mode == Z52_VIEW_EDIT_CONFIRM) {
        if (vs->edit.page_gen != top->page_gen ||
            (vs->bound_mount_gen != 0u && vs->edit.mount_gen != current_mount_gen)) {
            clear_edit_state(vs);
            vs->dropped_events++;
            return Z52_VIEW_EVT_DROPPED_STALE;
        }
        if (act->kind == Z52_UI_ACT_BACK || act->kind == Z52_UI_ACT_MOVE_LEFT) {
            clear_edit_state(vs);
            (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_ROW | Z52_VIEW_DIRTY_STATUS, ctx);
            return Z52_VIEW_EVT_CONSUMED;
        }
        if (act->kind == Z52_UI_ACT_CONFIRM) {
            /* P0-1: If cursor or target row/item moved away from pending confirmation, NEVER commit
             * the old slot. Cancel stale confirmation and fall through to normal dispatch. */
            if (top->row != vs->edit.target_row ||
                (act->has_row && act->row != vs->edit.target_row) ||
                (act->has_row && act->hit_item_id != 0u && vs->edit.target_item_id != 0u &&
                 act->hit_item_id != vs->edit.target_item_id)) {
                clear_edit_state(vs);
            } else {
                /* Re-verify target row bounds before committing destructive action */
                if (top->item_count == 0u || vs->edit.target_row >= top->item_count) {
                    clear_edit_state(vs);
                    vs->dropped_events++;
                    return Z52_VIEW_EVT_DROPPED_STALE;
                }
                z52_view_commit_t c = {
                    Z52_VIEW_COMMIT_CONFIRM,
                    {0u, 0u, 0u},
                    vs->edit.target_row,
                    vs->edit.target_item_id,
                    vs->edit.target_slot,
                    vs->edit.staged_val,
                };
                int rc = invoke_commit(vs, top, desc, &c, ctx);
                if (rc == 0) {
                    clear_edit_state(vs);
                    (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_FULL | Z52_VIEW_DIRTY_STATUS, ctx);
                    return Z52_VIEW_EVT_CONSUMED;
                }
                /* Save failed: retain retryable confirmation state & surface error status */
                (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_STATUS, ctx);
                return Z52_VIEW_EVT_COMMIT_FAILED;
            }
        } else {
            /* Consume other keys without leaking while confirming */
            return Z52_VIEW_EVT_CONSUMED;
        }
    }

    /* 4. Second priority: active in-place numeric edit (adjust stages only; Back cancels; OK commits once) */
    if (vs->edit.mode == Z52_VIEW_EDIT_NUMBER) {
        if (vs->edit.page_gen != top->page_gen ||
            (vs->bound_mount_gen != 0u && vs->edit.mount_gen != 0u &&
             vs->edit.mount_gen != current_mount_gen)) {
            clear_edit_state(vs);
            vs->dropped_events++;
            return Z52_VIEW_EVT_DROPPED_STALE;
        }
        if (act->kind == Z52_UI_ACT_BACK) {
            /* Discard staged value with 0 writes */
            clear_edit_state(vs);
            (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_ROW, ctx);
            return Z52_VIEW_EVT_CONSUMED;
        }
        if (act->kind == Z52_UI_ACT_ADJUST ||
            act->kind == Z52_UI_ACT_MOVE_UP ||
            act->kind == Z52_UI_ACT_MOVE_DOWN ||
            act->kind == Z52_UI_ACT_MOVE_LEFT ||
            act->kind == Z52_UI_ACT_MOVE_RIGHT) {
            int32_t d = (act->kind == Z52_UI_ACT_MOVE_UP || act->kind == Z52_UI_ACT_MOVE_RIGHT)
                ? 1
                : ((act->kind == Z52_UI_ACT_MOVE_DOWN || act->kind == Z52_UI_ACT_MOVE_LEFT)
                    ? -1
                    : (int32_t)act->delta);
            int32_t step = (vs->edit.step > 0) ? vs->edit.step : 1;
            int64_t next64 = (int64_t)vs->edit.staged_val + (int64_t)d * (int64_t)step;
            if (next64 < (int64_t)vs->edit.min_val) next64 = (int64_t)vs->edit.min_val;
            if (next64 > (int64_t)vs->edit.max_val) next64 = (int64_t)vs->edit.max_val;
            vs->edit.staged_val = (int32_t)next64;
            vs->edit.dirty = (vs->edit.staged_val != vs->edit.orig_val) ? 1u : 0u;
            (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_ROW, ctx);
            return Z52_VIEW_EVT_CONSUMED;
        }
        if (act->kind == Z52_UI_ACT_CONFIRM) {
            int32_t final_val = clamp_i32(vs->edit.staged_val, vs->edit.min_val, vs->edit.max_val);
            z52_view_commit_t c = {
                Z52_VIEW_COMMIT_EDIT,
                {0u, 0u, 0u},
                vs->edit.target_row,
                vs->edit.target_item_id,
                vs->edit.target_slot,
                final_val,
            };
            int rc = invoke_commit(vs, top, desc, &c, ctx);
            if (rc == 0) {
                clear_edit_state(vs);
                (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_ROW | Z52_VIEW_DIRTY_STATUS, ctx);
                return Z52_VIEW_EVT_CONSUMED;
            }
            (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_STATUS, ctx);
            return Z52_VIEW_EVT_COMMIT_FAILED;
        }
        return Z52_VIEW_EVT_CONSUMED;
    }

    /* 5. Empty list safety: disable selection/confirm cleanly */
    if (top->item_count == 0u &&
        (act->kind == Z52_UI_ACT_CONFIRM || act->kind == Z52_UI_ACT_TOUCH_HIT)) {
        return Z52_VIEW_EVT_CONSUMED;
    }

    /* Update cursor on valid touch-hit before page on_event */
    uint16_t touch_prev_row = top->row;
    uint32_t touch_prev_item_id = top->selected_item_id;
    uint16_t touch_prev_scroll = top->scroll_top;
    int did_touch_update = 0;
    if (act->kind == Z52_UI_ACT_TOUCH_HIT && act->has_row) {
        top->row = (uint16_t)act->row;
        top->selected_item_id = act->hit_item_id;
        clamp_scroll(top, desc);
        did_touch_update = 1;
    }

    /* 6. Dispatch to top page on_event under dispatch_lock (forbids recursive stack mutation) */
    z52_view_result_t res;
    vs_zero_bytes((uint8_t *)&res, (uint32_t)sizeof(res));
    res.op = Z52_VIEW_RES_DEFAULT;

    if (desc->on_event) {
        vs->dispatch_lock = 1u;
        res = desc->on_event(top, act, ctx);
        vs->dispatch_lock = 0u;
    }

    /* 7. Apply single deferred transition + single merged refresh */
    switch (res.op) {
        case Z52_VIEW_RES_PASSTHROUGH:
            if (did_touch_update) {
                top->row = touch_prev_row;
                top->selected_item_id = touch_prev_item_id;
                top->scroll_top = touch_prev_scroll;
            }
            return Z52_VIEW_EVT_PASSTHROUGH;

        case Z52_VIEW_RES_CONSUMED:
            (void)z52_view_refresh(vs, res.dirty_mask, ctx);
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_PUSH:
            if (z52_view_push(vs, res.next_page, res.param, ctx) == Z52_VIEW_OK) {
                (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_FULL, ctx);
            } else {
                (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_STATUS, ctx);
            }
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_POP:
            (void)z52_view_pop(vs, ctx);
            if (vs->depth > 0u) {
                (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_FULL, ctx);
            }
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_REPLACE:
            if (z52_view_replace(vs, res.next_page, res.param, ctx) == Z52_VIEW_OK) {
                (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_FULL, ctx);
            }
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_COMMIT: {
            z52_view_commit_t c = {
                Z52_VIEW_COMMIT_DIRECT,
                {0u, 0u, 0u},
                top->row,
                res.item_id ? res.item_id : top->selected_item_id,
                res.param,
                res.value,
            };
            int rc = invoke_commit(vs, top, desc, &c, ctx);
            if (rc == 0) {
                (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_ROW, ctx);
                return Z52_VIEW_EVT_CONSUMED;
            }
            (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_STATUS, ctx);
            return Z52_VIEW_EVT_COMMIT_FAILED;
        }

        case Z52_VIEW_RES_BEGIN_EDIT: {
            int32_t step = (res.step > 0) ? res.step : 1;
            clear_edit_state(vs);
            vs->edit.mode = Z52_VIEW_EDIT_NUMBER;
            vs->edit.target_row = top->row;
            vs->edit.target_item_id = res.item_id ? res.item_id : top->selected_item_id;
            vs->edit.min_val = res.min_val;
            vs->edit.max_val = (res.max_val >= res.min_val) ? res.max_val : res.min_val;
            vs->edit.orig_val = clamp_i32(res.value, vs->edit.min_val, vs->edit.max_val);
            vs->edit.staged_val = vs->edit.orig_val;
            vs->edit.step = step;
            vs->edit.target_slot = res.param;
            vs->edit.page_gen = top->page_gen;
            vs->edit.mount_gen = vs->bound_mount_gen;
            (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_ROW, ctx);
            return Z52_VIEW_EVT_CONSUMED;
        }

        case Z52_VIEW_RES_BEGIN_CONFIRM:
            clear_edit_state(vs);
            vs->edit.mode = Z52_VIEW_EDIT_CONFIRM;
            vs->edit.target_row = top->row;
            vs->edit.target_item_id = res.item_id ? res.item_id : top->selected_item_id;
            vs->edit.target_slot = res.param;
            vs->edit.staged_val = res.value;
            vs->edit.page_gen = top->page_gen;
            vs->edit.mount_gen = vs->bound_mount_gen;
            (void)z52_view_refresh(vs, res.dirty_mask | Z52_VIEW_DIRTY_ROW | Z52_VIEW_DIRTY_STATUS, ctx);
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_RESET:
            z52_view_reset(vs, Z52_VIEW_RESET_NORMAL, ctx);
            return Z52_VIEW_EVT_CONSUMED;

        case Z52_VIEW_RES_DEFAULT:
        default:
            if (act->kind == Z52_UI_ACT_MOVE_UP && top->item_count > 0u) {
                uint16_t prev_scroll = top->scroll_top;
                top->row = (top->row == 0u) ? (uint16_t)(top->item_count - 1u) : (uint16_t)(top->row - 1u);
                top->selected_item_id = 0u;
                clamp_scroll(top, desc);
                (void)z52_view_refresh(
                    vs, (top->scroll_top != prev_scroll) ? Z52_VIEW_DIRTY_FULL : Z52_VIEW_DIRTY_ROW, ctx);
                return Z52_VIEW_EVT_CONSUMED;
            }
            if (act->kind == Z52_UI_ACT_MOVE_DOWN && top->item_count > 0u) {
                uint16_t prev_scroll = top->scroll_top;
                top->row = (uint16_t)((top->row + 1u) % top->item_count);
                top->selected_item_id = 0u;
                clamp_scroll(top, desc);
                (void)z52_view_refresh(
                    vs, (top->scroll_top != prev_scroll) ? Z52_VIEW_DIRTY_FULL : Z52_VIEW_DIRTY_ROW, ctx);
                return Z52_VIEW_EVT_CONSUMED;
            }
            if (act->kind == Z52_UI_ACT_TOUCH_HIT && act->has_row && top->item_count > 0u) {
                (void)z52_view_refresh(
                    vs, (top->scroll_top != touch_prev_scroll) ? Z52_VIEW_DIRTY_FULL : Z52_VIEW_DIRTY_ROW, ctx);
                return Z52_VIEW_EVT_CONSUMED;
            }
            if (act->kind == Z52_UI_ACT_BACK || act->kind == Z52_UI_ACT_MOVE_LEFT) {
                (void)z52_view_pop(vs, ctx);
                if (vs->depth > 0u) {
                    (void)z52_view_refresh(vs, Z52_VIEW_DIRTY_FULL, ctx);
                }
                return Z52_VIEW_EVT_CONSUMED;
            }
            return Z52_VIEW_EVT_PASSTHROUGH;
    }
}

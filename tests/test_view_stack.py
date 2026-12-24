"""Batch 6a host tests: 8-layer ViewStack lifecycle, RAM budget assertions, and unified event routing."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.helpers import compile_and_run_host_c  # noqa: E402


class TestViewStackAndEventRoutingHostC(unittest.TestCase):
    """Compile and execute runtime/ui/z52_view_stack.c with real z52_ui_kit.h budget assertions."""

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_lifecycle_stack_bounds_edit_confirm_stale_events_and_pop_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            harness = td_path / "test_view_stack_main.c"
            harness.write_text(
                r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "z52_ui_kit.h"

/* Verify Section 6.2 hard memory budgets explicitly on host */
_Static_assert(sizeof(z52_view_frame_t) <= 32u, "frame <= 32 B");
_Static_assert(sizeof(z52_view_frame_t) * Z52_VIEW_STACK_MAX_DEPTH <= 256u, "8 frames <= 256 B");
_Static_assert(sizeof(z52_ui_shared_ram_t) <= Z52_UI_SHARED_RAM_SIZE, "shared UI RAM <= 8 KiB");

typedef struct test_ctx {
    z52_view_stack_t *vs;
    char log[1024];
    uint32_t refresh_count;
    uint32_t last_dirty;
    uint32_t commit_calls;
    int32_t  last_commit_val;
    uint32_t last_commit_kind;
    uint32_t last_commit_slot;
    int      fail_next_commit;
    int      try_recursive_push;
    /* Dynamic list items for pop-restore & deletion tests */
    uint32_t list_ids[8];
    uint32_t list_count;
    const z52_view_page_desc_t *push_target;
    const z52_view_page_desc_t *replace_target;
} test_ctx_t;

static void log_evt(test_ctx_t *tc, const char *tag, uint16_t pid) {
    char tmp[32];
    snprintf(tmp, sizeof(tmp), "%s:%u;", tag, (unsigned)pid);
    strncat(tc->log, tmp, sizeof(tc->log) - strlen(tc->log) - 1u);
}

static void cb_enter(z52_view_frame_t *f, void *u) {
    test_ctx_t *tc = (test_ctx_t *)u;
    log_evt(tc, "enter", f->page_id);
    if (f->page_id == 100u) {
        z52_view_frame_set_list(f, (uint16_t)tc->list_count, 2u, tc->list_ids[2], 0u);
    } else if (f->page_id == 200u) {
        z52_view_frame_set_list(f, 0u, 0u, 0u, 0u); /* empty list */
    } else {
        z52_view_frame_set_list(f, 5u, 0u, 10u, 0u);
    }
}
static void cb_pause(z52_view_frame_t *f, void *u) { log_evt((test_ctx_t *)u, "pause", f->page_id); }
static void cb_resume(z52_view_frame_t *f, void *u) { log_evt((test_ctx_t *)u, "resume", f->page_id); }
static void cb_exit(z52_view_frame_t *f, void *u) { log_evt((test_ctx_t *)u, "exit", f->page_id); }

static uint32_t cb_refresh(const z52_view_frame_t *f, uint32_t dirty, void *u) {
    (void)f;
    test_ctx_t *tc = (test_ctx_t *)u;
    tc->refresh_count++;
    tc->last_dirty = dirty;
    return dirty;
}

static int cb_commit(const z52_view_frame_t *f, const z52_view_commit_t *c, void *u) {
    (void)f;
    test_ctx_t *tc = (test_ctx_t *)u;
    if (tc->fail_next_commit) {
        tc->fail_next_commit = 0;
        return -1;
    }
    tc->commit_calls++;
    tc->last_commit_val = c->value;
    tc->last_commit_kind = c->kind;
    tc->last_commit_slot = c->target_slot;
    return 0;
}

static int cb_resolve_row(
    const z52_view_frame_t *f, uint32_t item_id, uint32_t *out_row, uint32_t *out_count, void *u) {
    (void)f;
    test_ctx_t *tc = (test_ctx_t *)u;
    *out_count = tc->list_count;
    for (uint32_t i = 0u; i < tc->list_count; i++) {
        if (tc->list_ids[i] == item_id) {
            *out_row = i;
            return 1;
        }
    }
    return 0;
}

static z52_view_result_t cb_event(const z52_view_frame_t *f, const z52_ui_action_t *a, void *u) {
    test_ctx_t *tc = (test_ctx_t *)u;
    z52_view_result_t r;
    memset(&r, 0, sizeof(r));
    r.op = Z52_VIEW_RES_DEFAULT;

    if (tc->try_recursive_push && tc->push_target) {
        tc->try_recursive_push = 0;
        /* Must be rejected cleanly with Z52_VIEW_ERR_RECURSIVE! */
        assert(z52_view_push(tc->vs, tc->push_target, 0u, tc) == Z52_VIEW_ERR_RECURSIVE);
        assert(z52_view_pop(tc->vs, tc) == Z52_VIEW_ERR_RECURSIVE);
        r.op = Z52_VIEW_RES_CONSUMED;
        return r;
    }

    if (a->kind == Z52_UI_ACT_CONFIRM) {
        if (f->page_id == 10u) {
            /* Enter in-place numeric edit (0..100, step 5, start 50) */
            r.op = Z52_VIEW_RES_BEGIN_EDIT;
            r.item_id = 10u;
            r.value = 50;
            r.min_val = 0;
            r.max_val = 100;
            r.step = 5;
            return r;
        }
        if (f->page_id == 20u) {
            /* Enter in-place confirmation (0 stack layers) */
            r.op = Z52_VIEW_RES_BEGIN_CONFIRM;
            r.item_id = 77u;
            r.param = 4u; /* target slot 4 */
            r.value = 1;
            return r;
        }
        if (f->page_id == 30u && tc->replace_target) {
            r.op = Z52_VIEW_RES_REPLACE;
            r.next_page = tc->replace_target;
            return r;
        }
        r.op = Z52_VIEW_RES_COMMIT;
        r.item_id = f->selected_item_id;
        r.value = (int32_t)f->row;
        return r;
    }
    return r;
}

static z52_view_page_desc_t make_page(uint16_t fid, uint16_t pid, uint16_t flags) {
    z52_view_page_desc_t p = {
        fid, pid, flags, 4u,
        cb_enter, cb_pause, cb_resume, cb_exit,
        cb_refresh, cb_event, cb_commit, cb_resolve_row
    };
    return p;
}

int main(void) {
    z52_view_stack_t vs;
    test_ctx_t tc;
    memset(&tc, 0, sizeof(tc));
    tc.vs = &vs;

    /* 1. Push 1..8 succeeds; 9th push rejected keeping depth=8 and top page intact */
    z52_view_page_desc_t pages[9];
    for (uint16_t i = 0u; i < 9u; i++) {
        pages[i] = make_page(1u, (uint16_t)(1u + i), 0u);
    }
    z52_view_stack_init(&vs, 0u, 'A', 1u, 1u);
    assert(z52_view_current(&vs) == NULL);

    for (uint16_t i = 0u; i < 8u; i++) {
        assert(z52_view_push(&vs, &pages[i], i, &tc) == Z52_VIEW_OK);
        assert(vs.depth == (uint8_t)(i + 1u));
    }
    assert(z52_view_current(&vs)->page_id == 8u);
    uint32_t top_gen_before = z52_view_current(&vs)->page_gen;
    assert(z52_view_push(&vs, &pages[8], 99u, &tc) == Z52_VIEW_ERR_STACK_FULL);
    assert(vs.depth == 8u);
    assert(vs.stack_full_count == 1u);
    assert(z52_view_current(&vs)->page_id == 8u);
    assert(z52_view_current(&vs)->page_gen == top_gen_before);

    /* In-place confirmation works even at depth == 8 (occupies 0 stack layers) */
    z52_view_page_desc_t p_confirm = make_page(1u, 20u, Z52_VIEW_PAGE_F_CARD_BOUND);
    assert(z52_view_replace(&vs, &p_confirm, 0u, &tc) == Z52_VIEW_OK);
    assert(vs.depth == 8u && z52_view_current(&vs)->page_id == 20u);

    z52_ui_action_t act;
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_CONFIRM && vs.depth == 8u && tc.commit_calls == 0u);

    /* BACK while confirming ONLY cancels confirmation (does NOT pop page, 0 commits) */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_BACK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_NONE && vs.depth == 8u && tc.commit_calls == 0u);

    /* Re-enter confirm, test failed commit retains retryable state, then touch-OK commits exactly once */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    tc.fail_next_commit = 1;
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_TOUCH_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_COMMIT_FAILED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_CONFIRM && tc.commit_calls == 0u);

    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_NONE && tc.commit_calls == 1u);
    assert(tc.last_commit_kind == Z52_VIEW_COMMIT_CONFIRM && tc.last_commit_slot == 4u);

    /* 2. Normal reset calls on_exit exactly once per page (8..1), 0 on_resume */
    tc.log[0] = '\0';
    z52_view_reset(&vs, Z52_VIEW_RESET_NORMAL, &tc);
    assert(vs.depth == 0u && z52_view_current(&vs) == NULL);
    assert(strcmp(tc.log, "exit:20;exit:7;exit:6;exit:5;exit:4;exit:3;exit:2;exit:1;") == 0);

    /* 3. Warm resume reset invokes ZERO callbacks & invalidates old session events */
    z52_view_page_desc_t p_edit = make_page(2u, 10u, 0u);
    assert(z52_view_push(&vs, &p_edit, 0u, &tc) == Z52_VIEW_OK);
    uint32_t old_sess = vs.session_gen;
    uint32_t old_pgen = z52_view_current(&vs)->page_gen;
    tc.log[0] = '\0';
    z52_view_reset(&vs, Z52_VIEW_RESET_WARM_RESUME, &tc);
    assert(tc.log[0] == '\0' && vs.depth == 0u && vs.session_gen != old_sess);

    /* Re-open page & replay stale event from before warm resume -> dropped with 0 commits */
    assert(z52_view_push(&vs, &p_edit, 0u, &tc) == Z52_VIEW_OK);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, old_sess, old_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_DROPPED_STALE);
    assert(vs.dropped_events == 1u && vs.edit.mode == Z52_VIEW_EDIT_NONE);

    /* 4. Dial edit + cancel (0 writes) vs dial edit + confirm (1 commit) */
    uint32_t cur_pgen = z52_view_current(&vs)->page_gen;
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_NUMBER && vs.edit.staged_val == 50);

    /* Sub-dial right +3 steps => 65, no commit */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_SUB_DIAL_R, 3, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.staged_val == 65 && vs.edit.dirty == 1u && tc.commit_calls == 1u);

    /* Cancel with BACK => discards staged value, 0 new commits */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_BACK, 0, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_NONE && tc.commit_calls == 1u);

    /* Re-enter edit, dial +20 steps (clamped to max=100), confirm => commits 100 once */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_MAIN_DIAL_R, 20, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.staged_val == 100);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.edit.mode == Z52_VIEW_EDIT_NONE && tc.commit_calls == 2u && tc.last_commit_val == 100);

    /* 5. Recursive stack mutation blocked during on_event */
    tc.try_recursive_push = 1;
    tc.push_target = &pages[0];
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, cur_pgen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(vs.recursive_blocks == 2u);

    /* 6. Language change refreshes WITHOUT clearing stack or altering commits */
    uint32_t commits_before_lang = tc.commit_calls;
    uint32_t dirty_applied = z52_view_on_language_change(&vs, 8u, &tc);
    assert((dirty_applied & Z52_VIEW_DIRTY_LANGUAGE) != 0u);
    assert(vs.depth == 1u && vs.language == 8u && tc.commit_calls == commits_before_lang);

    /* 7. Pop position restore: stable item ID, deleted item clamps to nearest valid row, empty list disables selection */
    z52_view_reset(&vs, Z52_VIEW_RESET_NORMAL, &tc);
    tc.list_ids[0] = 101u; tc.list_ids[1] = 102u; tc.list_ids[2] = 103u; tc.list_ids[3] = 104u;
    tc.list_count = 4u;
    z52_view_page_desc_t p_list = make_page(3u, 100u, 0u);
    z52_view_page_desc_t p_sub = make_page(3u, 101u, 0u);
    assert(z52_view_push(&vs, &p_list, 0u, &tc) == Z52_VIEW_OK);
    assert(z52_view_current(&vs)->row == 2u && z52_view_current(&vs)->selected_item_id == 103u);

    /* Push child, shift item 103 to index 1, pop -> restores row 1 by item_id! */
    assert(z52_view_push(&vs, &p_sub, 0u, &tc) == Z52_VIEW_OK);
    tc.list_ids[0] = 102u; tc.list_ids[1] = 103u; tc.list_ids[2] = 104u; tc.list_count = 3u;
    assert(z52_view_pop(&vs, &tc) == Z52_VIEW_OK);
    assert(z52_view_current(&vs)->row == 1u && z52_view_current(&vs)->selected_item_id == 103u);

    /* Push child, delete item 103 & shrink list to 1 item -> clamps safely to row 0 and clears stale selected_item_id */
    assert(z52_view_push(&vs, &p_sub, 0u, &tc) == Z52_VIEW_OK);
    tc.list_ids[0] = 104u; tc.list_count = 1u;
    assert(z52_view_pop(&vs, &tc) == Z52_VIEW_OK);
    assert(z52_view_current(&vs)->row == 0u && z52_view_current(&vs)->item_count == 1u);
    assert(z52_view_current(&vs)->selected_item_id == 0u);

    /* 7b. Default MOVE_UP/MOVE_DOWN scrolling marks Z52_VIEW_DIRTY_FULL when scroll_top shifts,
     * and valid Z52_UI_ACT_TOUCH_HIT on default page updates cursor + refreshes + consumes. */
    z52_view_reset(&vs, Z52_VIEW_RESET_NORMAL, &tc);
    z52_view_page_desc_t p_scroll = make_page(4u, 200u, 0u);
    p_scroll.viewport_rows = 2u;
    p_scroll.on_event = NULL; /* exercise pure Z52_VIEW_RES_DEFAULT path */
    assert(z52_view_push(&vs, &p_scroll, 0u, &tc) == Z52_VIEW_OK);
    (void)z52_view_refresh(&vs, 0u, &tc); /* Flush initial push DIRTY_FULL */
    vs.frames[0].item_count = 4u;
    vs.frames[0].row = 0u;
    vs.frames[0].scroll_top = 0u;
    uint32_t pgen_s = z52_view_current(&vs)->page_gen;
    /* Move down 0 -> 1 (within viewport 2): DIRTY_ROW only */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_DOWN, 0, 0u, vs.session_gen, pgen_s, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(z52_view_current(&vs)->row == 1u && z52_view_current(&vs)->scroll_top == 0u);
    assert((tc.last_dirty & Z52_VIEW_DIRTY_ROW) != 0u && (tc.last_dirty & Z52_VIEW_DIRTY_FULL) == 0u);
    /* Move down 1 -> 2 (scrolls viewport to scroll_top=1): upgrades to DIRTY_FULL */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_DOWN, 0, 0u, vs.session_gen, pgen_s, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(z52_view_current(&vs)->row == 2u && z52_view_current(&vs)->scroll_top == 1u);
    assert((tc.last_dirty & Z52_VIEW_DIRTY_FULL) != 0u);
    /* Touch hit on row 3 -> updates row, selected_item_id, consumes, and refreshes */
    memset(&act, 0, sizeof(act));
    act.kind = Z52_UI_ACT_TOUCH_HIT;
    act.source = Z52_UI_SRC_TOUCH;
    act.domain = 0u;
    act.has_row = 1u;
    act.row = 3u;
    act.hit_item_id = 999u;
    act.session_gen = vs.session_gen;
    act.page_gen = pgen_s;
    act.mount_gen = 1u;
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(z52_view_current(&vs)->row == 3u && z52_view_current(&vs)->selected_item_id == 999u);
    /* Out-of-bounds touch hit rejected as stale */
    act.row = 4u;
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_DROPPED_STALE);
    /* Ownership mismatch (wrong feature_id / domain) rejected as stale */
    act.row = 1u; act.feature_id = 99u;
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_DROPPED_STALE);
    act.feature_id = 0u; act.domain = 2u;
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_DROPPED_STALE);

    /* 7c. INT16_MIN dial step clamps cleanly without signed overflow */
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_MAIN_DIAL_R, -32768, 0u, vs.session_gen, pgen_s, 1u, &act) == 1);
    assert(act.kind == Z52_UI_ACT_ADJUST && act.delta == 32767);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_MAIN_DIAL_L, -32768, 0u, vs.session_gen, pgen_s, 1u, &act) == 1);
    assert(act.kind == Z52_UI_ACT_ADJUST && act.delta == -32767);

    /* 7d. Deferred Z52_VIEW_RES_REPLACE via on_event */
    z52_view_page_desc_t p_rep_src = make_page(4u, 30u, 0u);
    z52_view_page_desc_t p_rep_dst = make_page(4u, 31u, 0u);
    tc.replace_target = &p_rep_dst;
    assert(z52_view_push(&vs, &p_rep_src, 0u, &tc) == Z52_VIEW_OK);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(z52_view_current(&vs)->page_id == 31u);

    /* Re-push p_list for empty-list check */
    z52_view_reset(&vs, Z52_VIEW_RESET_NORMAL, &tc);
    tc.list_ids[0] = 104u; tc.list_count = 1u;
    assert(z52_view_push(&vs, &p_list, 0u, &tc) == Z52_VIEW_OK);

    /* Push child, delete last item -> empty list disables confirm (0 commits) */
    assert(z52_view_push(&vs, &p_sub, 0u, &tc) == Z52_VIEW_OK);
    tc.list_count = 0u;
    assert(z52_view_pop(&vs, &tc) == Z52_VIEW_OK);
    assert(z52_view_current(&vs)->item_count == 0u && (z52_view_current(&vs)->flags & Z52_VIEW_FRAME_F_EMPTY) != 0u);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_CONSUMED);
    assert(tc.commit_calls == commits_before_lang);

    /* 8. Card swap during card-bound page invalidates session & drops event with 0 commits */
    assert(z52_view_push(&vs, &p_confirm, 0u, &tc) == Z52_VIEW_OK);
    assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, 0u, vs.session_gen, z52_view_current(&vs)->page_gen, 1u, &act) == 1);
    assert(z52_view_dispatch_event(&vs, &act, 3u /* swapped mount_gen! */, &tc) == Z52_VIEW_EVT_DROPPED_STALE);
    assert(vs.depth == 0u && tc.commit_calls == commits_before_lang);

    /* 9. Unknown native event code returns passthrough */
    assert(z52_view_normalize_fw_event(0x9999u, 0, 0u, vs.session_gen, 1u, 1u, &act) == 0);
    assert(z52_view_dispatch_event(&vs, &act, 1u, &tc) == Z52_VIEW_EVT_PASSTHROUGH);

    return 0;
}
""",
                encoding="utf-8",
            )
            compile_and_run_host_c(
                self,
                [ROOT / "runtime" / "ui" / "z52_view_stack.c", harness],
                work_dir=td_path,
                exe_name="test_view_stack",
            )


if __name__ == "__main__":
    unittest.main()

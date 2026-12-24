#include "z52_widgets.h"

/*
 * Pure read-only declarative widget dispatch & post-dispatch housekeeping (v3).
 * Concrete widget implementations live under runtime/ui/widgets/ (linked on demand).
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

int z52_widget_build_top_snapshot(
    const z52_view_stack_t *vs,
    uint32_t lang,
    const void *ctx,
    z52_ui_view_snapshot_t *out) {
    if (!vs || !out) return 0;
    const z52_view_frame_t *top = z52_view_current(vs);
    if (!top || top->desc_va == 0ULL) return 0;
    const z52_widget_page_t *wp = (const z52_widget_page_t *)(uintptr_t)top->desc_va;
    if (!wp->build_snapshot) return 0;
    *out = (z52_ui_view_snapshot_t){0};
    out->checked_row = -1;
    wp->build_snapshot(vs, top, lang, ctx, out);
    return 1;
}

void z52_widget_post_dispatch(z52_view_stack_t *vs, void *ctx) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (!vs || !r->am_pop_to_home) return;
    r->am_pop_to_home = 0u;
    while (vs->depth > 1u) {
        if (z52_view_pop(vs, ctx) != Z52_VIEW_OK) {
            break;
        }
    }
}

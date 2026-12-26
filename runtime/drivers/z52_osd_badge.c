#include "z52_osd_badge.h"
#include "z52_mem.h"

/* Pure-RO LiveView OSD badge engine (zero writable .data/.bss). */

static void badge_record_plane(volatile uintptr_t ring[3], uintptr_t plane) {
    if (!plane || ring[0] == plane) {
        return;
    }
    if (ring[1] == plane) {
        ring[1] = ring[0];
        ring[0] = plane;
        return;
    }
    ring[2] = ring[1];
    ring[1] = ring[0];
    ring[0] = plane;
}

static void badge_sync_surface(
    volatile uintptr_t             ring[Z52_OSD_BADGE_PLANES_PER_DISP],
    const z52_osd_surface_t       *s_in,
    const z52_osd_badge_spec_t    *spec,
    const z52_osd_badge_draw_t    *draw) {
    uint32_t tag_id = (draw->tag_id <= Z52_OSD_BADGE_TAG_MAX) ? (uint32_t)draw->tag_id : 0u;
    uint32_t x = spec->x ? (uint32_t)spec->x : Z52_OSD_BADGE_DEFAULT_X;
    uint32_t y = spec->y ? (uint32_t)spec->y : Z52_OSD_BADGE_SLOT_Y(spec->slot);
    uint32_t w = spec->w ? (uint32_t)spec->w : Z52_OSD_BADGE_DEFAULT_W;
    uint32_t h = spec->h ? (uint32_t)spec->h : Z52_OSD_BADGE_DEFAULT_H;
    uint32_t alpha_base = Z52_OSD_BADGE_SLOT_ALPHA(spec->slot);

    z52_osd_surface_t s = *s_in;
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, (size_t)s.astride * (size_t)(y + h));
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, (size_t)s.stride * (size_t)(y + h));
    if (!s.alpha || !s.color) {
        return;
    }

    /* Retire a plane only when it is current. Never follow a stale DMA pointer. */
    uintptr_t plane = (uintptr_t)s.alpha;
    uint32_t pslot = 0u;
    while (pslot < Z52_OSD_BADGE_PLANES_PER_DISP && ring[pslot] != plane) {
        pslot++;
    }
    if (tag_id == 0u && pslot == Z52_OSD_BADGE_PLANES_PER_DISP) {
        return;
    }

    for (uint32_t row = y; row < y + h; row++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.alpha + (size_t)row * s.astride + x), w);
    }
    z52_mem_dsb_sy();

    uint8_t first = 0u;
    int occupied = 0;
    for (uint32_t row = y; row < y + h; row++) {
        volatile uint8_t *a = s.alpha + (size_t)row * s.astride + x;
        if (row == y) {
            first = a[0];
        }
        for (uint32_t col = 0u; col < w; col++) {
            occupied |= (a[col] != first);
        }
    }

    /* Never draw over native UI/overlays; only claim transparent rect or our own alpha tag. */
    if (occupied || (first && (pslot == Z52_OSD_BADGE_PLANES_PER_DISP ||
                               first <= alpha_base ||
                               first > alpha_base + Z52_OSD_BADGE_TAG_MAX))) {
        if (pslot < Z52_OSD_BADGE_PLANES_PER_DISP) {
            ring[pslot] = (uintptr_t)0;
        }
        return;
    }

    if (tag_id == 0u) {
        if (first) {
            z52_osd_clear_rect(&s, x, y, w, h);
        }
        ring[pslot] = (uintptr_t)0;
        return;
    }

    uint8_t tag = (uint8_t)(alpha_base + tag_id);
    if (first == tag) {
        return;
    }

    badge_record_plane(ring, plane);
    for (uint32_t row = y; row < y + h; row++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.color + (size_t)row * s.stride + x * 2u), w * 2u);
    }
    z52_mem_dsb_sy();

    z52_yuva_t fg = draw->fg;
    z52_yuva_t bg = draw->bg;
    fg.a = tag;
    bg.a = tag;
    z52_osd_fill_box(&s, x, y, w, h, bg, fg);
    if (draw->text && draw->text[0] != '\0') {
        uint32_t tx = x + (draw->text_x_off ? (uint32_t)draw->text_x_off : 8u);
        uint32_t ty = y + (draw->text_y_off ? (uint32_t)draw->text_y_off : 8u);
        z52_osd_draw_text_2x(&s, tx, ty, draw->text, fg);
    }
    if (draw->extra_draw) {
        draw->extra_draw(&s, x, y, w, h, fg, bg, draw->extra_user);
    }
}

static void badge_sync_locked(
    volatile z52_osd_badge_state_t *state,
    const z52_osd_badge_spec_t     *spec,
    const z52_osd_badge_draw_t     *draw) {
    uint32_t tag_id = (draw->tag_id <= Z52_OSD_BADGE_TAG_MAX) ? (uint32_t)draw->tag_id : 0u;
    uint32_t x = spec->x ? (uint32_t)spec->x : Z52_OSD_BADGE_DEFAULT_X;
    uint32_t y = spec->y ? (uint32_t)spec->y : Z52_OSD_BADGE_SLOT_Y(spec->slot);
    uint32_t w = spec->w ? (uint32_t)spec->w : Z52_OSD_BADGE_DEFAULT_W;
    uint32_t h = spec->h ? (uint32_t)spec->h : Z52_OSD_BADGE_DEFAULT_H;

#ifdef __aarch64__
    /* Track LCD (DISP1 -> planes[0..2]) and EVF (DISP0 -> planes[3..5]) independently
     * so simultaneous/rapid EVF<->LCD transitions never leak stale badges. */
    static const uint64_t k_disp_units[2] = { FW_DISP1_BASE, FW_DISP0_BASE };
    for (uint32_t u = 0u; u < 2u; u++) {
        volatile uintptr_t *ring = &state->planes[u * Z52_OSD_BADGE_PLANES_PER_DISP];
        if (tag_id == 0u && !ring[0] && !ring[1] && !ring[2]) {
            continue;
        }
        z52_osd_surface_t s;
        if (!z52_osd_acquire_unit(k_disp_units[u], &s, x + w, y + h)) {
            continue;
        }
        badge_sync_surface(ring, &s, spec, draw);
    }
#else
    volatile uintptr_t *ring = &state->planes[0];
    if (tag_id == 0u && !ring[0] && !ring[1] && !ring[2]) {
        return;
    }
    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, x + w, y + h)) {
        return;
    }
    badge_sync_surface(ring, &s, spec, draw);
#endif
}

void z52_osd_badge_sync(
    volatile z52_osd_badge_state_t *state,
    const z52_osd_badge_spec_t     *spec,
    const z52_osd_badge_draw_t     *draw) {
    if (!state || !spec || !draw || (uint32_t)spec->slot >= Z52_OSD_BADGE_SLOT_COUNT) {
        return;
    }
    /* Non-blocking exclusion: never stall the LiveView display task waiting for a tick. */
    if (__atomic_exchange_n(&state->busy, 1u, __ATOMIC_ACQUIRE)) {
        return;
    }
    badge_sync_locked(state, spec, draw);
    __atomic_store_n(&state->busy, 0u, __ATOMIC_RELEASE);
}

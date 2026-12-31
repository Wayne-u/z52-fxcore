#include "z52_osd_badge.h"
#include "z52_mem.h"

#if defined(__aarch64__) || defined(Z52_RTOS_HOST_HOOKS)
#  include "z52_cam_state.h"
#  include "z52_rtos.h"
#  ifndef Z52_RAM_OSD_BADGE_VA
#    error "Z52_RAM_OSD_BADGE_VA must be provided by generated z52_ram_slots.h"
#  endif
#endif

/* Pure-RO LiveView OSD badge engine + shared 2 ms RTOS keeper (zero writable .data/.bss). */

#if defined(__aarch64__) || defined(Z52_RTOS_HOST_HOOKS)

#define Z52_OSD_BADGE_KEEPER_MAGIC   0x5A354247u /* "Z5BG" */
#define Z52_OSD_BADGE_KEEPER_INITING 0x5A35494Eu /* "Z5IN" */
#define Z52_OSD_BADGE_KEEPER_STACK   2048u

typedef struct z52_osd_badge_keeper_slot {
    z52_osd_badge_refresh_fn_t refresh_fn;
    void                      *ctx;
    uint32_t                   active;
    uint32_t                   _pad0;
} z52_osd_badge_keeper_slot_t;

typedef struct z52_osd_badge_keeper {
    uint32_t                    magic;
    uint32_t                    _pad0;
    z52_rtos_task_t             task;
    z52_osd_badge_keeper_slot_t slots[Z52_OSD_BADGE_SLOT_COUNT];
    uint8_t                     stack[Z52_OSD_BADGE_KEEPER_STACK] __attribute__((aligned(16)));
} z52_osd_badge_keeper_t;

#ifdef Z52_RAM_OSD_BADGE_SIZE
_Static_assert(sizeof(z52_osd_badge_keeper_t) <= Z52_RAM_OSD_BADGE_SIZE,
               "z52_osd_badge_keeper_t exceeds Z52_RAM_OSD_BADGE_SIZE");
#endif

static inline z52_osd_badge_keeper_t *badge_keeper(void) {
    return (z52_osd_badge_keeper_t *)(uintptr_t)Z52_RAM_OSD_BADGE_VA;
}

static void badge_keeper_entry(uintptr_t exinf) {
    z52_osd_badge_keeper_t *k = (z52_osd_badge_keeper_t *)exinf;
    for (;;) {
        uint32_t any_active = 0u;
        for (uint32_t i = 0u; i < (uint32_t)Z52_OSD_BADGE_SLOT_COUNT; i++) {
            if (!__atomic_load_n(&k->slots[i].active, __ATOMIC_ACQUIRE)) {
                continue;
            }
            z52_osd_badge_refresh_fn_t fn =
                __atomic_load_n(&k->slots[i].refresh_fn, __ATOMIC_ACQUIRE);
            void *ctx = __atomic_load_n(&k->slots[i].ctx, __ATOMIC_ACQUIRE);
            if (fn) {
                any_active = 1u;
                fn(ctx);
            }
        }
        /* 2 ms (500 Hz) in active LiveView beats scanline y=132 (~3.2 ms) even at
         * 10 fps dark/lens-cap LV or during Wave5 encode; 20 ms off-LV, 50 ms idle. */
        uint32_t sleep_ms = 50u;
        if (any_active) {
            sleep_ms = z52_cam_is_lv_visible() ? 2u : 20u;
        }
        z52_rtos_sleep_ms(sleep_ms);
    }
}

void z52_osd_badge_keep(
    z52_osd_badge_slot_t       slot,
    z52_osd_badge_refresh_fn_t refresh_fn,
    void                      *ctx,
    int                        active) {
    if ((uint32_t)slot >= (uint32_t)Z52_OSD_BADGE_SLOT_COUNT) {
        return;
    }
    z52_osd_badge_keeper_t *k = badge_keeper();
    uint32_t m = __atomic_load_n(&k->magic, __ATOMIC_ACQUIRE);
    if (m != Z52_OSD_BADGE_KEEPER_MAGIC) {
        uint32_t expected = m;
        if (expected != Z52_OSD_BADGE_KEEPER_INITING &&
            __atomic_compare_exchange_n(&k->magic, &expected, Z52_OSD_BADGE_KEEPER_INITING,
                                         0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            for (uint32_t i = 0u; i < (uint32_t)Z52_OSD_BADGE_SLOT_COUNT; i++) {
                __atomic_store_n(&k->slots[i].refresh_fn, (z52_osd_badge_refresh_fn_t)0, __ATOMIC_RELAXED);
                __atomic_store_n(&k->slots[i].ctx, (void *)0, __ATOMIC_RELAXED);
                __atomic_store_n(&k->slots[i].active, 0u, __ATOMIC_RELAXED);
            }
            k->task.id    = 0;
            k->task.state = Z52_RTOS_TASK_IDLE;
            __atomic_store_n(&k->magic, Z52_OSD_BADGE_KEEPER_MAGIC, __ATOMIC_RELEASE);
        } else {
            uint32_t spins = 0u;
            while (__atomic_load_n(&k->magic, __ATOMIC_ACQUIRE) != Z52_OSD_BADGE_KEEPER_MAGIC) {
                if (++spins >= 4096u) {
                    return;
                }
#if defined(__aarch64__)
                __asm__ volatile("yield" ::: "memory");
#endif
            }
        }
    }

    uint32_t want = (active && refresh_fn) ? 1u : 0u;
    if (want) {
        if (__atomic_load_n(&k->slots[slot].ctx, __ATOMIC_RELAXED) != ctx) {
            __atomic_store_n(&k->slots[slot].ctx, ctx, __ATOMIC_RELEASE);
        }
        if (__atomic_load_n(&k->slots[slot].refresh_fn, __ATOMIC_RELAXED) != refresh_fn) {
            __atomic_store_n(&k->slots[slot].refresh_fn, refresh_fn, __ATOMIC_RELEASE);
        }
        if (!__atomic_load_n(&k->slots[slot].active, __ATOMIC_RELAXED)) {
            __atomic_store_n(&k->slots[slot].active, 1u, __ATOMIC_RELEASE);
        }
        if (!z52_rtos_task_is_running(&k->task)) {
            const z52_rtos_task_cfg_t cfg = {
                .entry       = badge_keeper_entry,
                .ctx         = (uintptr_t)k,
                .stack       = k->stack,
                .stack_bytes = sizeof(k->stack),
                .prio        = (FW_RTOS_PRIO_BG_REALTIME > 1u) ? (FW_RTOS_PRIO_BG_REALTIME - 1u) : FW_RTOS_PRIO_BG_REALTIME,
                .cpu_hint    = FW_RTOS_CPU_WORKER,
                .pin_cpu     = 0,
            };
            (void)z52_rtos_task_spawn_once(&k->task, &cfg);
        }
    } else if (__atomic_load_n(&k->slots[slot].active, __ATOMIC_RELAXED)) {
        __atomic_store_n(&k->slots[slot].active, 0u, __ATOMIC_RELEASE);
    }
}

#else

void z52_osd_badge_keep(
    z52_osd_badge_slot_t       slot,
    z52_osd_badge_refresh_fn_t refresh_fn,
    void                      *ctx,
    int                        active) {
    (void)slot;
    (void)refresh_fn;
    (void)ctx;
    (void)active;
}

#endif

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

static void badge_sync_locked(
    volatile z52_osd_badge_state_t *state,
    const z52_osd_badge_spec_t     *spec,
    const z52_osd_badge_draw_t     *draw) {
    uint32_t tag_id = (draw->tag_id <= Z52_OSD_BADGE_TAG_MAX) ? (uint32_t)draw->tag_id : 0u;
    if (tag_id == 0u && !state->planes[0] && !state->planes[1] && !state->planes[2]) {
        return;
    }

    uint32_t x = spec->x ? (uint32_t)spec->x : Z52_OSD_BADGE_DEFAULT_X;
    uint32_t y = spec->y ? (uint32_t)spec->y : Z52_OSD_BADGE_SLOT_Y(spec->slot);
    uint32_t w = spec->w ? (uint32_t)spec->w : Z52_OSD_BADGE_DEFAULT_W;
    uint32_t h = spec->h ? (uint32_t)spec->h : Z52_OSD_BADGE_DEFAULT_H;
    uint32_t alpha_base = Z52_OSD_BADGE_SLOT_ALPHA(spec->slot);

    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, x + w, y + h)) {
        return;
    }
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
    while (pslot < 3u && state->planes[pslot] != plane) {
        pslot++;
    }
    if (tag_id == 0u && pslot == 3u) {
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
    if (occupied || (first && (pslot == 3u || first <= alpha_base || first > alpha_base + Z52_OSD_BADGE_TAG_MAX))) {
        if (pslot < 3u) {
            state->planes[pslot] = (uintptr_t)0;
        }
        return;
    }

    if (tag_id == 0u) {
        if (first) {
            z52_osd_clear_rect(&s, x, y, w, h);
        }
        state->planes[pslot] = (uintptr_t)0;
        return;
    }

    uint8_t tag = (uint8_t)(alpha_base + tag_id);
    if (first == tag) {
        return;
    }

    badge_record_plane(state->planes, plane);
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

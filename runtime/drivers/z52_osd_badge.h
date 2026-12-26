#ifndef Z52_OSD_BADGE_H
#define Z52_OSD_BADGE_H

#include <stddef.h>
#include <stdint.h>

#include "z52_osd.h"

/*
 * Layer 2 (runtime/drivers/): Reusable LiveView OSD Status Badge Engine (Pure-RO, linked on demand).
 *
 * Centralizes left-column fixed badge coordinates and per-slot alpha tags so
 * independent features never collide on screen or across Nikon's triple-buffered
 * OSD alpha planes. Built strictly on top of frozen resident z52_osd.{h,c}.
 */

#define Z52_OSD_BADGE_DEFAULT_X        8u
#define Z52_OSD_BADGE_DEFAULT_W        68u
#define Z52_OSD_BADGE_DEFAULT_H        30u
#define Z52_OSD_BADGE_SLOT_Y_BASE      132u
#define Z52_OSD_BADGE_SLOT_Y_STRIDE    36u
#define Z52_OSD_BADGE_ALPHA_BASE       224u
#define Z52_OSD_BADGE_ALPHA_STRIDE     4u
#define Z52_OSD_BADGE_TAG_MAX          3u

#define Z52_OSD_BADGE_SLOT_Y(slot)     (Z52_OSD_BADGE_SLOT_Y_BASE + (uint32_t)(slot) * Z52_OSD_BADGE_SLOT_Y_STRIDE)
#define Z52_OSD_BADGE_SLOT_ALPHA(slot) (Z52_OSD_BADGE_ALPHA_BASE + (uint32_t)(slot) * Z52_OSD_BADGE_ALPHA_STRIDE)

/* Fixed left-column slots (zero coordinate/alpha overlap across features). */
typedef enum z52_osd_badge_slot {
    Z52_OSD_BADGE_SLOT_0 = 0, /* y=132, alpha=224..227 (photo_fx: MIST / GRN / M+G) */
    Z52_OSD_BADGE_SLOT_1 = 1, /* y=168, alpha=228..231 (live_photo: LIVE) */
    Z52_OSD_BADGE_SLOT_2 = 2, /* y=204, alpha=232..235 (live_photo_pb: Playback ◎ LIVE) */
    Z52_OSD_BADGE_SLOT_3 = 3, /* y=240, alpha=236..239 (reserved) */
    Z52_OSD_BADGE_SLOT_COUNT
} z52_osd_badge_slot_t;

#define Z52_OSD_BADGE_PLANES_PER_DISP  3u
#define Z52_OSD_BADGE_MAX_PLANES       6u /* 3 LCD (DISP1) + 3 EVF (DISP0) */

/* Per-feature badge tracking state (stored in each feature's own RamAllocator slot). */
typedef struct z52_osd_badge_state {
    uint32_t  busy;       /* Non-blocking atomic exclusion lock */
    uint32_t  _pad0;
    uintptr_t planes[Z52_OSD_BADGE_MAX_PLANES]; /* [0..2]=LCD/DISP1, [3..5]=EVF/DISP0 */
} z52_osd_badge_state_t;

/* Optional custom overlay callback invoked after fill_box and draw_text_2x. */
typedef void (*z52_osd_badge_extra_fn_t)(
    const z52_osd_surface_t *surf,
    uint32_t x, uint32_t y, uint32_t w, uint32_t h,
    z52_yuva_t fg, z52_yuva_t bg,
    void *user);

/* Static badge geometry & slot assignment (0 fields use left-column defaults). */
typedef struct z52_osd_badge_spec {
    z52_osd_badge_slot_t slot;
    uint16_t             x;
    uint16_t             y;
    uint16_t             w;
    uint16_t             h;
} z52_osd_badge_spec_t;

/* Dynamic frame draw parameters for z52_osd_badge_sync(). */
typedef struct z52_osd_badge_draw {
    uint8_t                  tag_id;     /* 0 = hide/erase; 1..3 = visible variant */
    uint8_t                  text_x_off; /* X offset inside badge (0 -> default 8) */
    uint8_t                  text_y_off; /* Y offset inside badge (0 -> default 8) */
    uint8_t                  _pad0;
    const char              *text;       /* Uppercase ASCII string rendered at 2x */
    z52_yuva_t               fg;         /* Border/text color (.a overwritten with slot tag) */
    z52_yuva_t               bg;         /* Fill color (.a overwritten with slot tag) */
    z52_osd_badge_extra_fn_t extra_draw; /* Optional custom overlay (NULL if none) */
    void                    *extra_user; /* Opaque context forwarded to extra_draw */
} z52_osd_badge_draw_t;

/* Synchronize badge on the currently active OSD plane (non-blocking, collision-safe). */
void z52_osd_badge_sync(
    volatile z52_osd_badge_state_t *state,
    const z52_osd_badge_spec_t     *spec,
    const z52_osd_badge_draw_t     *draw);

#endif /* Z52_OSD_BADGE_H */

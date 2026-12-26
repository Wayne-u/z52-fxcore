#ifndef Z52_FEAT_FALSE_COLOR_H
#define Z52_FEAT_FALSE_COLOR_H

#include <stdint.h>
#include "z52_gate.h"

#define Z52_FC_MAGIC            0x5A353246u  /* "Z52F" */
#define Z52_FC_VERSION          1u

#define Z52_FC_MODE_OFF         0u
#define Z52_FC_MODE_ARRI        1u
#define Z52_FC_MODE_SMALLHD     2u
#define Z52_FC_MODE_MAX         2u

/* Sentinel alpha value written only to transparent pixels (0x00) or our own pixels (0xD0).
 * Native Nikon HUD text, icons, AF boxes, histograms, and menus use 0xFF and are never touched. */
#define Z52_FC_ALPHA            0xD0u

/* Throttle to ~10-12 Hz at ~140 Hz periodic_tick */
#define Z52_FC_TICK_DIV         12u

/* 4x4 center OSD alpha coverage heuristic threshold (>= 0xF0 hits >= 6 => menu open) */
#define Z52_FC_MENU_ALPHA_MIN   0xF0u
#define Z52_FC_MENU_HIT_THRESH  6u

/* Display Unit MMIO bases (FW_DISP0_BASE / FW_DISP1_BASE come from z52_fw_addrs_gen.h via fw_api.h) */

typedef struct z52_false_color_state {
    uint32_t magic;          /* +0x00: Z52_FC_MAGIC (0x5A353246) */
    uint32_t version;        /* +0x04: Z52_FC_VERSION (1) */
    uint32_t mode;           /* +0x08: 0=OFF, 1=ARRI IRE, 2=SmallHD IRE */
    uint32_t active_frames;  /* +0x0C: rendered false-color frame counter */
    uint32_t last_w;         /* +0x10: last rendered width (pixels) */
    uint32_t last_h;         /* +0x14: last rendered height (pixels) */
    uint32_t menu_paused;    /* +0x18: 1 while paused due to menu-open heuristic */
    uint32_t persist_loaded; /* +0x1C: 1 once SNOR-persisted setting has been synced */
    uint32_t persist_saves;  /* +0x20: number of SNOR save requests issued */
    uint32_t tick_counter;   /* +0x24: periodic tick divider counter */
    uint32_t overlay_dirty;  /* +0x28: 1 if sentinel alpha 0xD0 pixels may be on OSD */
    uint32_t active_disp;    /* +0x2C: 1=DISP1 (LCD), 0=DISP0 (EVF), 0xFFFFFFFF=none */
    uint32_t menu_hits;      /* +0x30: last 4x4 center alpha >= 0xF0 sample count */
    uint32_t clear_count;    /* +0x34: number of sentinel-alpha clears performed */
    uint32_t last_astride;   /* +0x38: alpha stride of recorded OSD ring */
    uint32_t _reserved[1];   /* +0x3C..+0x3F: padded to 64 bytes */
} z52_false_color_state_t;

_Static_assert(sizeof(z52_false_color_state_t) == 64u, "z52_false_color_state_t must be 64 bytes");
#ifdef Z52_RAM_FALSE_COLOR_SIZE
_Static_assert(sizeof(z52_false_color_state_t) <= Z52_RAM_FALSE_COLOR_SIZE,
               "z52_false_color_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_false_color_state_t *z52_false_color_state(void) {
    return (volatile z52_false_color_state_t *)(uintptr_t)Z52_RAM_FALSE_COLOR_VA;
}

extern const uint32_t k_z52_fc_lut_arri[256];
extern const uint32_t k_z52_fc_lut_smallhd[256];

void     z52_false_color_tick(void);
void     z52_false_color_sync_from_persist(void);
uint32_t z52_false_color_menu_get(void);
void     z52_false_color_menu_pick(uint32_t mode);
uint32_t z52_false_color_photo_menu_get(void);
void     z52_false_color_photo_menu_pick(uint32_t en);

#endif /* Z52_FEAT_FALSE_COLOR_H */

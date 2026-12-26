#ifndef Z52_FEAT_LV_SCOPES_H
#define Z52_FEAT_LV_SCOPES_H

#include <stddef.h>
#include <stdint.h>
#include "z52_gate.h"
#include "z52_ram.h"

#define Z52_LV_SCOPES_MAGIC         0x5A354C53u /* "Z5LS" */
#define Z52_LV_SCOPES_VERSION       1u

#define Z52_LV_ZEBRA_OFF            0u
#define Z52_LV_ZEBRA_70             1u
#define Z52_LV_ZEBRA_95             2u
#define Z52_LV_ZEBRA_100            3u
#define Z52_LV_ZEBRA_MAX            3u

/* Sentinel alpha tags strictly < 0xF0 and disjoint from FC(208)/LUT(209)/Badges(224..239). */
#define Z52_LV_SCOPES_ALPHA_HIST    218u /* 0xDA */
#define Z52_LV_SCOPES_ALPHA_ZEBRA   219u /* 0xDB */

#define Z52_LV_SCOPES_BINS          64u
#define Z52_LV_SCOPES_GRID_COLS     32u
#define Z52_LV_SCOPES_GRID_ROWS     18u

/* Histogram placed below OSD badge slots 0..3 (y=132..270) */
#define Z52_LV_HIST_X               8u
#define Z52_LV_HIST_Y               276u
#define Z52_LV_HIST_W               132u /* 2 px border + 64 * 2 px bars + 2 px border */
#define Z52_LV_HIST_H               52u

/* Zebra 32x18 grid overlay (each cell = 12x12 px -> 384x216 at x=128..512, y=52..268;
 * zero overlap with Badges x=8..98,y=132..270 or Histogram x=8..140,y=276..328) */
#define Z52_LV_ZEBRA_X              128u
#define Z52_LV_ZEBRA_Y              52u
#define Z52_LV_ZEBRA_CELL           12u
#define Z52_LV_ZEBRA_W              (Z52_LV_SCOPES_GRID_COLS * Z52_LV_ZEBRA_CELL)
#define Z52_LV_ZEBRA_H              (Z52_LV_SCOPES_GRID_ROWS * Z52_LV_ZEBRA_CELL)

/* ~10 Hz throttle for read-only Y sampling */
#define Z52_LV_SCOPES_SAMPLE_US     100000ULL

typedef struct z52_lv_scopes_state {
    uint32_t  magic;                                    /* +0x000 */
    uint32_t  version;                                  /* +0x004 */
    uint32_t  zebra_mode;                               /* +0x008: 0=OFF, 1=70%, 2=95%, 3=100% */
    uint32_t  hist_en;                                  /* +0x00C: 0=OFF, 1=ON */
    uint32_t  persist_loaded;                           /* +0x010: bit0=zebra, bit1=hist */
    uint32_t  persist_saves;                            /* +0x014 */
    uint32_t  sample_count;                             /* +0x018 */
    uint32_t  draw_count;                               /* +0x01C */
    uint32_t  last_w;                                   /* +0x020 */
    uint32_t  last_h;                                   /* +0x024 */
    uint64_t  last_sample_us;                           /* +0x028 */
    uint32_t  sample_busy;                              /* +0x030: atomic non-blocking lock */
    uint32_t  hist_dirty;                               /* +0x034: atomic sequence bumped on sample */
    uint32_t  osd_hist_active;                          /* +0x038 */
    uint32_t  osd_zebra_active;                         /* +0x03C */
    uint16_t  bins[Z52_LV_SCOPES_BINS];                 /* +0x040..+0x0BF (128 B) */
    uintptr_t lcd_planes[3];                            /* +0x0C0..+0x0D7 (24 B) */
    uintptr_t evf_planes[3];                            /* +0x0D8..+0x0EF (24 B) */
    uint32_t  zebra_rows[Z52_LV_SCOPES_GRID_ROWS];      /* +0x0F0..+0x137 (72 B, 32-bit cols) */
    uint32_t  hist_peak;                                /* +0x138 */
    uint32_t  zebra_thresh;                             /* +0x13C */
    uint32_t  zebra_hits;                               /* +0x140 */
    uint32_t  _reserved[1];                             /* +0x144..+0x147 (328 B total <= 512 B) */
} z52_lv_scopes_state_t;

_Static_assert(sizeof(z52_lv_scopes_state_t) <= 512u, "z52_lv_scopes_state_t exceeds 512 B");
#ifdef Z52_RAM_LV_SCOPES_SIZE
_Static_assert(sizeof(z52_lv_scopes_state_t) <= Z52_RAM_LV_SCOPES_SIZE,
               "z52_lv_scopes_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_lv_scopes_state_t *z52_lv_scopes_state(void) {
    return (volatile z52_lv_scopes_state_t *)(uintptr_t)Z52_RAM_LV_SCOPES_VA;
}

void     z52_lv_scopes_tick(void);
void     z52_lv_scopes_lv_submit_before(uint64_t *regs);
uint32_t z52_lv_scopes_zebra_menu_get(void);
void     z52_lv_scopes_zebra_menu_pick(uint32_t mode);
uint32_t z52_lv_scopes_hist_menu_get(void);
void     z52_lv_scopes_hist_menu_pick(uint32_t en);

#endif /* Z52_FEAT_LV_SCOPES_H */

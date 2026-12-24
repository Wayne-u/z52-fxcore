#ifndef Z52_OSD_H
#define Z52_OSD_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Reusable LiveView OSD drawing primitives for Display Unit 0 (EVF: 0x15480000)
 * and Display Unit 1 (LCD: 0x15484000) Slot 0
 * (Format 6: 4:2:2 Y0 Y1 U V + A8 alpha plane).
 */

#define Z52_DISP_EVF_BASE         FW_DISP0_BASE
#define Z52_DISP_LCD_BASE         FW_DISP1_BASE

/* Display Unit OSD Slot 0 MMIO register offsets */
#define Z52_DISP_R_CONTROL        0x1200u
#define Z52_DISP_R_FORMAT         0x2200u
#define Z52_DISP_R_ADDR0_LO       0x2440u
#define Z52_DISP_R_ADDR0_HI       0x2444u
#define Z52_DISP_R_ALPHA_LO       0x2500u
#define Z52_DISP_R_ALPHA_HI       0x2504u
#define Z52_DISP_R_STRIDE         0x2580u
#define Z52_DISP_R_ASTRIDE        0x25C0u
#define Z52_DISP_R_ROIEN          0x2640u

typedef struct z52_osd_surface {
    volatile uint8_t *color;
    volatile uint8_t *alpha;
    uint32_t          stride;
    uint32_t          astride;
} z52_osd_surface_t;

typedef struct z52_yuva {
    uint8_t y;
    uint8_t u;
    uint8_t v;
    uint8_t a;
} z52_yuva_t;

/* Acquire OSD surface on a specific display unit (FW_DISP1_BASE=LCD or FW_DISP0_BASE=EVF).
 * Inline so WL.PATCH modules can use dual-display without requiring a loader reflash. */
static inline int z52_osd_acquire_unit(
    uint64_t disp_base, z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h) {
    if (!out || min_w == 0u || min_h == 0u) {
        return 0;
    }
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_CONTROL) & 3u) != 3u) return 0;
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_FORMAT)  & 7u) != 6u) return 0;
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ROIEN)   & 1u) == 0u) return 0;

    uint32_t stride  = *(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_STRIDE)  & 0xFFFFu;
    uint32_t astride = *(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ASTRIDE) & 0xFFFFu;
    if (stride < min_w * 2u || astride < min_w) {
        return 0;
    }

    uint64_t cbus = (uint64_t)*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ADDR0_LO) |
                    ((uint64_t)(*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ADDR0_HI) & 0xFu) << 32);
    uint64_t abus = (uint64_t)*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ALPHA_LO) |
                    ((uint64_t)(*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ALPHA_HI) & 0xFu) << 32);

    uint64_t clen = (uint64_t)stride  * (uint64_t)min_h;
    uint64_t alen = (uint64_t)astride * (uint64_t)min_h;
    if ((cbus >> 34) == 3ULL) cbus -= 0x400000000ULL;
    if ((abus >> 34) == 3ULL) abus -= 0x400000000ULL;
    if (cbus < FW_DRAM_BASE || cbus + clen > FW_DRAM_LIMIT || cbus + clen < cbus) return 0;
    if (abus < FW_DRAM_BASE || abus + alen > FW_DRAM_LIMIT || abus + alen < abus) return 0;

    out->color   = (volatile uint8_t *)(uintptr_t)cbus;
    out->alpha   = (volatile uint8_t *)(uintptr_t)abus;
    out->stride  = stride;
    out->astride = astride;
    return 1;
}

/* Overlay ownership bits in z52_core_ram()->osd.active_mask (priority: FC > LOG_LUT > PHOTO_LUT) */
#define Z52_OSD_OWNER_FC          (1u << 0)
#define Z52_OSD_OWNER_LOG_LUT     (1u << 1)
#define Z52_OSD_OWNER_PHOTO_LUT   (1u << 2)

/* Clean D-cache to Point of Coherency (64B lines) over a rectangular OSD region so
 * DISP0/DISP1 DMA always observes CPU writes on real Cortex-A53 hardware. */
static inline void z52_osd_flush_rect(
    const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h) {
    if (!s || !s->color || !s->alpha || w == 0u || h == 0u) {
        return;
    }
#ifdef __aarch64__
    uint32_t cx_byte = (x0 & ~1u) * 2u;
    uint32_t cw_byte = ((w + (x0 & 1u) + 1u) & ~1u) * 2u;
    for (uint32_t y = y0; y < y0 + h; y++) {
        uintptr_t c_start = ((uintptr_t)(s->color + (uint64_t)y * s->stride + cx_byte)) & ~63ULL;
        uintptr_t c_end   = (uintptr_t)(s->color + (uint64_t)y * s->stride + cx_byte + cw_byte);
        for (uintptr_t p = c_start; p < c_end; p += 64u) {
            __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
        }
        uintptr_t a_start = ((uintptr_t)(s->alpha + (uint64_t)y * s->astride + x0)) & ~63ULL;
        uintptr_t a_end   = (uintptr_t)(s->alpha + (uint64_t)y * s->astride + x0 + w);
        for (uintptr_t p = a_start; p < a_end; p += 64u) {
            __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
        }
    }
    __asm__ volatile("dsb sy" ::: "memory");
#else
    (void)x0; (void)y0; (void)w; (void)h;
#endif
}

/* Record the active OSD alpha plane PA in a 3-slot MRU ring (Nikon triple-buffers OSD). */
static inline void z52_osd_record_alpha_ring(volatile uint64_t ring[3], uint64_t alpha_pa) {
    if (!alpha_pa) {
        return;
    }
    if (ring[0] == alpha_pa) {
        return;
    }
    if (ring[1] == alpha_pa) {
        ring[1] = ring[0];
        ring[0] = alpha_pa;
        return;
    }
    ring[2] = ring[1];
    ring[1] = ring[0];
    ring[0] = alpha_pa;
}

/* Detect whether Nikon flipped to a different OSD buffer or cleared our sentinel in place. */
static inline int z52_osd_needs_immediate_paint(
    const z52_osd_surface_t *s, uint32_t w, uint32_t h,
    uint8_t sentinel, uint64_t last_alpha_pa) {
    uint64_t cur_pa = (uint64_t)(uintptr_t)s->alpha;
    if (cur_pa != last_alpha_pa) {
        return 1;
    }
    /* Sample 4 interior points; if any transparent background pixel lacks our sentinel, repaint now */
    static const uint32_t k_rx[4] = { 1u, 3u, 5u, 7u };
    for (uint32_t i = 0u; i < 4u; i++) {
        uint32_t sx = (w * k_rx[i]) >> 3;
        uint32_t sy = (h * (2u + (i & 3u))) >> 3;
        if (sx < w && sy < h) {
            uint8_t a = s->alpha[(uint64_t)sy * s->astride + sx];
            if (a == 0u) {
                return 1;
            }
            if (a == sentinel) {
                return 0;
            }
        }
    }
    return 0;
}

/* Wipe sentinel alpha across ALL recorded triple-buffered OSD alpha planes (eliminates ghost frames). */
static inline void z52_osd_clear_sentinel_ring(
    volatile uint64_t ring[3], uint32_t astride, uint32_t w, uint32_t h, uint8_t sentinel) {
    if (astride < w || w == 0u || h == 0u) {
        return;
    }
    uint64_t alen = (uint64_t)astride * (uint64_t)h;
    for (uint32_t i = 0u; i < 3u; i++) {
        uint64_t apa = ring[i];
        ring[i] = 0ULL;
        if (apa < FW_DRAM_BASE || apa + alen > FW_DRAM_LIMIT || apa + alen < apa) {
            continue;
        }
        volatile uint8_t *alpha = (volatile uint8_t *)(uintptr_t)apa;
        uint32_t dirty = 0u;
        for (uint32_t y = 0u; y < h; y++) {
            volatile uint8_t *arow = alpha + (uint64_t)y * astride;
            for (uint32_t x = 0u; x < w; x++) {
                if (arow[x] == sentinel) {
                    arow[x] = 0u;
                    dirty = 1u;
                }
            }
        }
        if (dirty) {
#ifdef __aarch64__
            for (uint32_t y = 0u; y < h; y++) {
                uintptr_t a_start = ((uintptr_t)(alpha + (uint64_t)y * astride)) & ~63ULL;
                uintptr_t a_end   = (uintptr_t)(alpha + (uint64_t)y * astride + w);
                for (uintptr_t p = a_start; p < a_end; p += 64u) {
                    __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
                }
            }
            __asm__ volatile("dsb sy" ::: "memory");
#endif
        }
    }
}

/* Acquire active OSD surface (tries DISP1/LCD first, then falls back to DISP0/EVF).
 * Returns 1 on success. Signature preserved for loader ABI v1 compatibility. */
int  z52_osd_acquire(z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h);

/* Clear alpha channel to 0 across rectangle [x0..x0+w, y0..y0+h] and clean D-cache. */
void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h);

/* Fill a solid rectangle with optional 2px border (x0 and w must be even) and clean D-cache. */
void z52_osd_fill_box(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, uint32_t w, uint32_t h,
    z52_yuva_t fill, z52_yuva_t border);

/* Render an uppercase ASCII string at 2x scale using the built-in 5x7 bitmap font and clean D-cache. */
void z52_osd_draw_text_2x(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, const char *text, z52_yuva_t color);

#endif /* Z52_OSD_H */

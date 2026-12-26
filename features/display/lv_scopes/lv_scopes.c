#include "lv_scopes.h"
#include "z52_cam_state.h"
#include "z52_lv_pipe.h"
#include "z52_mem.h"
#include "z52_osd.h"
#include "z52_settings.h"

/*
 * Pure-RO LiveView Luma Histogram & Zebra Stripes Overlay.
 *
 * - Read-only Y-plane sampling via Slot 53 (read_only_analysis stage, priority 80).
 * - Never modifies Y/UV planes and never overwrites opaque native UI/HUD/badge pixels:
 *   only claims alpha == 0 or our own sentinel tags (218 histogram, 219 zebra).
 * - Tracks LCD (DISP1) and EVF (DISP0) triple-buffered OSD planes independently.
 * - Zero writable .data/.bss, zero libc/libm, zero heap.
 */

static uint32_t scopes_zebra_threshold(uint32_t mode) {
    if (mode == Z52_LV_ZEBRA_70)  return 178u; /* ~70% IRE */
    if (mode == Z52_LV_ZEBRA_95)  return 242u; /* ~95% IRE */
    if (mode == Z52_LV_ZEBRA_100) return 252u; /* ~100% IRE */
    return 256u;
}

static void scopes_init_if_needed(volatile z52_lv_scopes_state_t *st) {
    if (st->magic == Z52_LV_SCOPES_MAGIC && st->version == Z52_LV_SCOPES_VERSION) {
        return;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < (uint32_t)sizeof(*st); i++) raw[i] = 0u;
    st->version      = Z52_LV_SCOPES_VERSION;
    st->zebra_thresh = 256u;
    z52_mem_wmb();
    st->magic = Z52_LV_SCOPES_MAGIC;
}

static void scopes_sync_from_persist(volatile z52_lv_scopes_state_t *st) {
    if ((st->persist_loaded & 1u) == 0u) {
        uint32_t z = Z52_LV_ZEBRA_OFF;
        if (z52_setting_read_lv_scopes_zebra(&z) == Z52_SETTING_STATUS_VALID) {
            st->zebra_mode     = (z <= Z52_LV_ZEBRA_MAX) ? z : Z52_LV_ZEBRA_OFF;
            st->zebra_thresh   = scopes_zebra_threshold(st->zebra_mode);
            st->persist_loaded |= 1u;
            z52_mem_wmb();
            if (st->zebra_mode != Z52_LV_ZEBRA_OFF) {
                z52_gate_arm_from_menu();
            }
        }
    }
    if ((st->persist_loaded & 2u) == 0u) {
        uint32_t h = 0u;
        if (z52_setting_read_lv_scopes_hist(&h) == Z52_SETTING_STATUS_VALID) {
            st->hist_en        = h ? 1u : 0u;
            st->persist_loaded |= 2u;
            z52_mem_wmb();
            if (st->hist_en != 0u) {
                z52_gate_arm_from_menu();
            }
        }
    }
}

static void scopes_record_plane(volatile uintptr_t ring[3], uintptr_t plane) {
    if (!plane || ring[0] == plane) return;
    if (ring[1] == plane) {
        ring[1] = ring[0];
        ring[0] = plane;
        return;
    }
    ring[2] = ring[1];
    ring[1] = ring[0];
    ring[0] = plane;
}

static int scopes_plane_tracked(volatile uintptr_t ring[3], uintptr_t plane) {
    return (ring[0] == plane || ring[1] == plane || ring[2] == plane) ? 1 : 0;
}

static inline void scopes_put_px(const z52_osd_surface_t *s, uint32_t x, uint32_t y, z52_yuva_t c) {
    volatile uint8_t *pair = s->color + (size_t)y * s->stride + (size_t)(x & ~1u) * 2u;
    pair[x & 1u] = c.y;
    pair[2]      = c.u;
    pair[3]      = c.v;
    s->alpha[(size_t)y * s->astride + x] = c.a;
}

/* Read-only Slot 53 sampler (32x18 grid = 576 luma taps, ~10 Hz). */
void z52_lv_scopes_lv_submit_before(uint64_t *regs) {
    if (!regs) return;
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    if (st->magic != Z52_LV_SCOPES_MAGIC) return;

    uint32_t zmode = st->zebra_mode;
    uint32_t hen   = st->hist_en;
    if ((zmode == Z52_LV_ZEBRA_OFF && hen == 0u) ||
        !z52_feature_enabled(Z52_FEAT_OSD_OVERLAY) ||
        z52_lv_pipe_fc_active()) {
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) {
        return;
    }
    /* Only cmd_type == 0 (LiveView Direct Input) */
    if (*(volatile const uint32_t *)(uintptr_t)req != 0u) {
        return;
    }

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(req, &g);
    if (g.disp_state > 1u) {
        return;
    }

    uint64_t now = z52_mem_now_us();
    if (st->last_sample_us != 0ULL && now >= st->last_sample_us &&
        (now - st->last_sample_us) < Z52_LV_SCOPES_SAMPLE_US) {
        return;
    }
    if (__atomic_exchange_n(&st->sample_busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }

    uint64_t raw_y = 0ULL, y_pa = 0ULL, y_va = 0ULL, y_bytes = 0ULL;
    if (!z52_lv_validate_8bit_y(req + 0x08ULL, &g, &raw_y, &y_pa, &y_va, &y_bytes)) {
        __atomic_store_n(&st->sample_busy, 0u, __ATOMIC_RELEASE);
        return;
    }

    const uint8_t *y_base = (const uint8_t *)(uintptr_t)y_va + g.crop_x0;
    uint32_t w = g.crop_w;
    uint32_t h = g.crop_h;
    uint32_t thresh = scopes_zebra_threshold(zmode);
    uint16_t local_bins[Z52_LV_SCOPES_BINS];
    for (uint32_t i = 0u; i < Z52_LV_SCOPES_BINS; i++) local_bins[i] = 0u;
    uint32_t peak = 0u;
    uint32_t hits = 0u;

    for (uint32_t gy = 0u; gy < Z52_LV_SCOPES_GRID_ROWS; gy++) {
        uint32_t sy = ((gy * 2u + 1u) * h) / (Z52_LV_SCOPES_GRID_ROWS * 2u);
        const uint8_t *row_ptr = y_base + (size_t)sy * g.ystride;
        z52_mem_dcache_inv_nodsb(row_ptr, w);
        z52_mem_dsb_sy();
        uint32_t mask = 0u;
        for (uint32_t gx = 0u; gx < Z52_LV_SCOPES_GRID_COLS; gx++) {
            uint32_t sx = ((gx * 2u + 1u) * w) / (Z52_LV_SCOPES_GRID_COLS * 2u);
            uint8_t yv = row_ptr[sx];
            uint32_t bin = (uint32_t)(yv >> 2u);
            uint16_t cnt = (uint16_t)(local_bins[bin] + 1u);
            local_bins[bin] = cnt;
            if (cnt > peak) peak = cnt;
            if (zmode != Z52_LV_ZEBRA_OFF && (uint32_t)yv >= thresh) {
                mask |= (1u << gx);
                hits++;
            }
        }
        st->zebra_rows[gy] = mask;
    }
    for (uint32_t i = 0u; i < Z52_LV_SCOPES_BINS; i++) {
        st->bins[i] = local_bins[i];
    }
    st->hist_peak      = peak;
    st->zebra_thresh   = thresh;
    st->zebra_hits     = hits;
    st->last_w         = w;
    st->last_h         = h;
    st->last_sample_us = now;
    st->sample_count++;
    z52_mem_wmb();
    __atomic_fetch_add(&st->hist_dirty, 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->sample_busy, 0u, __ATOMIC_RELEASE);
}

static void scopes_clear_rect_tagged(const z52_osd_surface_t *s, uint32_t x0, uint32_t y0,
                                     uint32_t w, uint32_t h, uint8_t tag) {
    for (uint32_t y = y0; y < y0 + h; y++) {
        volatile uint8_t *arow = s->alpha + (size_t)y * s->astride + x0;
        z52_mem_dcache_inv_nodsb((const void *)arow, w);
        z52_mem_dsb_sy();
        int dirty = 0;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == tag) {
                arow[x] = 0u;
                dirty = 1;
            }
        }
        if (dirty) {
            z52_mem_dcache_clean((const void *)arow, w);
        }
    }
}

static void scopes_draw_hist_unit(volatile z52_lv_scopes_state_t *st,
                                  const z52_osd_surface_t *s,
                                  int show) {
    const uint32_t x0 = Z52_LV_HIST_X;
    const uint32_t y0 = Z52_LV_HIST_Y;
    const uint32_t w  = Z52_LV_HIST_W;
    const uint32_t h  = Z52_LV_HIST_H;
    const uint8_t tag = Z52_LV_SCOPES_ALPHA_HIST;

    if (!show) {
        scopes_clear_rect_tagged(s, x0, y0, w, h, tag);
        return;
    }

    /* Inspect box first: bail out if any opaque native UI/badge pixel overlaps. */
    for (uint32_t y = y0; y < y0 + h; y++) {
        volatile uint8_t *arow = s->alpha + (size_t)y * s->astride + x0;
        z52_mem_dcache_inv_nodsb((const void *)arow, w);
        z52_mem_dsb_sy();
        for (uint32_t x = 0u; x < w; x++) {
            uint8_t a = arow[x];
            if (a != 0u && a != tag) {
                return;
            }
        }
    }

    uint32_t peak = st->hist_peak;
    if (peak == 0u) peak = 1u;
    const z52_yuva_t bg     = { 16u,  128u, 128u, tag };
    const z52_yuva_t border = { 180u, 128u, 128u, tag };
    const z52_yuva_t bar    = { 235u, 128u, 128u, tag };
    const z52_yuva_t clip   = { 120u, 100u, 220u, tag };
    const uint32_t inner_h  = h - 4u;

    for (uint32_t dy = 0u; dy < h; dy++) {
        int is_by = (dy < 2u || dy >= h - 2u);
        uint32_t py = y0 + dy;
        for (uint32_t dx = 0u; dx < w; dx += 2u) {
            int is_bx = (dx < 2u || dx + 1u >= w - 2u);
            z52_yuva_t c = (is_by || is_bx) ? border : bg;
            if (!is_by && !is_bx) {
                uint32_t bin = (dx - 2u) >> 1u;
                if (bin < Z52_LV_SCOPES_BINS) {
                    uint32_t bh = ((uint32_t)st->bins[bin] * inner_h) / peak;
                    if (bh > inner_h) bh = inner_h;
                    uint32_t row_from_bot = (h - 3u) - dy;
                    if (row_from_bot < bh) {
                        c = (bin >= Z52_LV_SCOPES_BINS - 2u) ? clip : bar;
                    }
                }
            }
            scopes_put_px(s, x0 + dx,      py, c);
            scopes_put_px(s, x0 + dx + 1u, py, c);
        }
    }
    z52_osd_flush_rect(s, x0, y0, w, h);
    st->draw_count++;
}

static void scopes_draw_zebra_unit(volatile z52_lv_scopes_state_t *st,
                                   const z52_osd_surface_t *s,
                                   int show) {
    const uint32_t x0   = Z52_LV_ZEBRA_X;
    const uint32_t y0   = Z52_LV_ZEBRA_Y;
    const uint32_t w    = Z52_LV_ZEBRA_W;
    const uint32_t h    = Z52_LV_ZEBRA_H;
    const uint32_t cell = Z52_LV_ZEBRA_CELL;
    const uint8_t tag   = Z52_LV_SCOPES_ALPHA_ZEBRA;

    if (!show) {
        scopes_clear_rect_tagged(s, x0, y0, w, h, tag);
        return;
    }

    const z52_yuva_t stripe_hi = { 235u, 128u, 128u, tag };
    for (uint32_t gy = 0u; gy < Z52_LV_SCOPES_GRID_ROWS; gy++) {
        uint32_t mask = st->zebra_rows[gy];
        for (uint32_t cy = 0u; cy < cell; cy++) {
            uint32_t py = y0 + gy * cell + cy;
            volatile uint8_t *arow = s->alpha + (size_t)py * s->astride + x0;
            z52_mem_dcache_inv_nodsb((const void *)arow, w);
            z52_mem_dsb_sy();
            int dirty = 0;
            for (uint32_t gx = 0u; gx < Z52_LV_SCOPES_GRID_COLS; gx++) {
                int hit = ((mask >> gx) & 1u) != 0u;
                for (uint32_t cx = 0u; cx < cell; cx++) {
                    uint32_t dx = gx * cell + cx;
                    uint8_t cur_a = arow[dx];
                    if (cur_a != 0u && cur_a != tag) {
                        continue; /* Never touch native HUD/badges/histogram */
                    }
                    int on_stripe = hit && (((cx + cy) & 7u) < 2u);
                    if (on_stripe) {
                        scopes_put_px(s, x0 + dx, py, stripe_hi);
                        dirty = 1;
                    } else if (cur_a == tag) {
                        arow[dx] = 0u;
                        dirty = 1;
                    }
                }
            }
            if (dirty) {
                z52_osd_flush_rect(s, x0, py, w, 1u);
            }
        }
    }
}

static void scopes_sync_unit(volatile z52_lv_scopes_state_t *st,
                             uint64_t disp_base,
                             volatile uintptr_t ring[3],
                             int show_hist,
                             int show_zebra) {
    uint32_t min_w = Z52_LV_ZEBRA_X + Z52_LV_ZEBRA_W;
    uint32_t min_h = Z52_LV_HIST_Y + Z52_LV_HIST_H;
    if (Z52_LV_ZEBRA_Y + Z52_LV_ZEBRA_H > min_h) {
        min_h = Z52_LV_ZEBRA_Y + Z52_LV_ZEBRA_H;
    }

    z52_osd_surface_t s;
    if (!z52_osd_acquire_unit(disp_base, &s, min_w, min_h)) {
        return;
    }
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, (size_t)s.astride * (size_t)min_h);
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, (size_t)s.stride * (size_t)min_h);
    if (!s.alpha || !s.color) {
        return;
    }

    uintptr_t plane = (uintptr_t)s.alpha;
    int tracked = scopes_plane_tracked(ring, plane);
    if (!show_hist && !show_zebra && !tracked) {
        return;
    }
    if (show_hist || show_zebra) {
        scopes_record_plane(ring, plane);
    }

    scopes_draw_hist_unit(st, &s, show_hist);
    scopes_draw_zebra_unit(st, &s, show_zebra);

    if (!show_hist && !show_zebra) {
        for (uint32_t i = 0u; i < 3u; i++) {
            if (ring[i] == plane) ring[i] = (uintptr_t)0;
        }
    }
}

void z52_lv_scopes_tick(void) {
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    scopes_init_if_needed(st);
    scopes_sync_from_persist(st);

    int enabled = z52_feature_enabled(Z52_FEAT_OSD_OVERLAY) &&
                  z52_cam_disp_state() <= 1u &&
                  !z52_lv_pipe_fc_active();
    int show_hist  = (enabled && st->hist_en != 0u && st->sample_count != 0u);
    int show_zebra = (enabled && st->zebra_mode != Z52_LV_ZEBRA_OFF && st->sample_count != 0u);

    if (!show_hist && !show_zebra && !st->osd_hist_active && !st->osd_zebra_active) {
        return;
    }
    if (__atomic_exchange_n(&st->sample_busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }
    scopes_sync_unit(st, FW_DISP1_BASE, st->lcd_planes, show_hist, show_zebra);
    scopes_sync_unit(st, FW_DISP0_BASE, st->evf_planes, show_hist, show_zebra);
    st->osd_hist_active  = show_hist ? 1u : 0u;
    st->osd_zebra_active = show_zebra ? 1u : 0u;
    __atomic_store_n(&st->sample_busy, 0u, __ATOMIC_RELEASE);
}

/* ---- Native menu callbacks ---- */

uint32_t z52_lv_scopes_zebra_menu_get(void) {
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    scopes_init_if_needed(st);
    scopes_sync_from_persist(st);
    uint32_t z = st->zebra_mode;
    return (z <= Z52_LV_ZEBRA_MAX) ? z : Z52_LV_ZEBRA_OFF;
}

void z52_lv_scopes_zebra_menu_pick(uint32_t mode) {
    if (mode > Z52_LV_ZEBRA_MAX) mode = Z52_LV_ZEBRA_OFF;
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    scopes_init_if_needed(st);
    st->zebra_mode     = mode;
    st->zebra_thresh   = scopes_zebra_threshold(mode);
    st->persist_loaded |= 1u;
    z52_mem_wmb();
    if (mode != Z52_LV_ZEBRA_OFF) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_lv_scopes_zebra(mode);
    st->persist_saves++;
}

uint32_t z52_lv_scopes_hist_menu_get(void) {
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    scopes_init_if_needed(st);
    scopes_sync_from_persist(st);
    return st->hist_en ? 1u : 0u;
}

void z52_lv_scopes_hist_menu_pick(uint32_t en) {
    uint32_t val = en ? 1u : 0u;
    volatile z52_lv_scopes_state_t *st = z52_lv_scopes_state();
    scopes_init_if_needed(st);
    st->hist_en        = val;
    st->persist_loaded |= 2u;
    z52_mem_wmb();
    if (val != 0u) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_lv_scopes_hist(val);
    st->persist_saves++;
}

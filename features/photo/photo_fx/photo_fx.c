#include "photo_fx.h"
#include "z52_i18n.h"
#include "z52_lv_pipe.h"
#include "z52_osd.h"
#include "z52_mem.h"
#include "z52_settings.h"
#include "z52_still_addrs.h"

/* Pure-RO Layer-3 Single-Shot Soft Focus (White/Black Mist) & Film Grain module.
 *
 * Hooks the existing canonical Loader v3 JPEG pre-encode slots 0 & 1
 * (0x40C9C89C / 0x40C9C8E4 -> fw_jpeg_kick) with ZERO Loader changes:
 *   - 0% CPU overhead when both Mist and Grain are OFF
 *   - Auto-bypasses HSFC+ C15/C30 bursts for JPEG and LiveView preview/badge
 *     (FW_STILL_IMB_LAYOUT_SEL_VA == 1), resuming preview when switching back
 *   - Auto-bypasses Video mode and Playback/Retouch (disp_state == 2 || 3)
 *   - Stack-only 5-row sliding-strip 32x32 bloom (~2.6 KiB stack, 0 DRAM pool)
 *   - Single Write-Back cacheable Y-plane pass fusing Mist + Correlated Grain
 */

#define FX_JPEG_R_MODE        0x0000u
#define FX_JPEG_R_Y_STRIDE    0x0410u
#define FX_JPEG_R_UV_STRIDE   0x0414u
#define FX_JPEG_R_WIDTH       0x0418u
#define FX_JPEG_R_HEIGHT      0x041Cu
#define FX_JPEG_R_Y_ADDR      0x0430u

#define FX_JPEG_MODE_ENCODE   0x31u
#define FX_JPEG_MAX_W         8192u
#define FX_JPEG_MAX_H         6144u
#define FX_JPEG_MAX_STRIDE    16384u
#define FX_JPEG_MAX_PLANE     (64ULL * 1024ULL * 1024ULL)

static inline void fx_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline uint32_t fx_mmio_rd32(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

static void fx_init_if_needed(volatile z52_photo_fx_state_t *st) {
    if (st->magic == Z52_PHOTO_FX_MAGIC && st->version == Z52_PHOTO_FX_VERSION) {
        return;
    }
    st->version          = Z52_PHOTO_FX_VERSION;
    st->mist_mode        = Z52_PHOTO_FX_MIST_OFF;
    st->grain_mode       = Z52_PHOTO_FX_GRAIN_OFF;
    st->processed_frames = 0u;
    st->skipped_frames   = 0u;
    st->hsfc_bypasses    = 0u;
    st->frame_seq        = 1u;
    st->last_y_pa        = 0ULL;
    st->dedup_ttl        = 0u;
    st->dedup_cfg        = 0u;
    st->last_w           = 0u;
    st->last_h           = 0u;
    st->lv_inflight      = 0u;
    st->persist_loaded   = 0u;
    st->lv_frames        = 0u;
    st->mist_strength    = 1u; /* Default 1/2 */
    st->grain_strength   = 1u; /* Default Med */
    st->badge_busy       = 0u;
    st->last_lv_y_pa     = 0ULL;
    for (uint32_t i = 0u; i < 3u; i++) st->badge_planes[i] = 0;
    st->lv_fallbacks     = 0u;
    st->pending_desc     = 0ULL;
    st->lv_delayed       = 0u;
    st->held_desc = st->input_y = 0;
    fx_dmb_ishst();
    st->magic = Z52_PHOTO_FX_MAGIC;
}

static void fx_sync_from_persist(volatile z52_photo_fx_state_t *st) {
    if (st->persist_loaded) {
        return;
    }
    uint32_t mist = Z52_PHOTO_FX_MIST_OFF;
    uint32_t grain = Z52_PHOTO_FX_GRAIN_OFF;
    int st_m = z52_setting_read_photo_fx_mist(&mist);
    int st_g = z52_setting_read_photo_fx_grain(&grain);
    if ((st_m != Z52_SETTING_STATUS_VALID && st_m != Z52_SETTING_STATUS_OUT_OF_RANGE) ||
        (st_g != Z52_SETTING_STATUS_VALID && st_g != Z52_SETTING_STATUS_OUT_OF_RANGE)) {
        return;
    }
    st->mist_mode  = mist;
    st->grain_mode = grain;
    if (mist != Z52_PHOTO_FX_MIST_OFF) {
        st->mist_strength = (mist - 1u) % 3u;
    }
    if (grain != Z52_PHOTO_FX_GRAIN_OFF) {
        st->grain_strength = (grain - 1u) % 3u;
    }
    st->persist_loaded = 1u;
    fx_dmb_ishst();
    if (mist != Z52_PHOTO_FX_MIST_OFF || grain != Z52_PHOTO_FX_GRAIN_OFF) {
        z52_gate_arm_from_menu();
    }
}


static void fx_update_badge(volatile z52_photo_fx_state_t *st);

#ifndef fx_dcache_inv_nodsb
#define fx_dcache_inv_nodsb z52_mem_dcache_inv_nodsb
#endif
#ifndef fx_dsb_sy
#define fx_dsb_sy           z52_mem_dsb_sy
#endif

static inline uint32_t fx_fnv1a_byte(uint32_t h, uint8_t b) {
    h ^= (uint32_t)b;
    return h * 16777619u;
}

/* 8-point (2 rows x 4 cols x 4 bytes) Y-plane FNV-1a fingerprint inside the active crop box.
 * Invalidates at most 8 cache lines when inv_first != 0 (< 1 us). */
static uint32_t fx_lv_sample_fp(
    const uint8_t *y_crop, uint32_t w, uint32_t h, uint32_t stride, int inv_first) {
    uint32_t ys[2];
    ys[0] = (h >> 2) & ~1u;
    ys[1] = ((h * 3u) >> 2) & ~1u;

    uint32_t xs[4];
    xs[0] = (w >> 3) & ~3u;
    xs[1] = ((w * 3u) >> 3) & ~3u;
    xs[2] = ((w * 5u) >> 3) & ~3u;
    xs[3] = ((w * 7u) >> 3) & ~3u;

    if (inv_first) {
        for (uint32_t r = 0u; r < 2u; r++) {
            const uint8_t *yr = y_crop + (uint64_t)ys[r] * stride;
            for (uint32_t c = 0u; c < 4u; c++) {
                fx_dcache_inv_nodsb(yr + xs[c], 4u);
            }
        }
        fx_dsb_sy();
    }

    uint32_t hash = 2166136261u;
    for (uint32_t r = 0u; r < 2u; r++) {
        const uint8_t *yr = y_crop + (uint64_t)ys[r] * stride;
        for (uint32_t c = 0u; c < 4u; c++) {
            uint32_t x = xs[c];
            hash = fx_fnv1a_byte(hash, yr[x]);
            hash = fx_fnv1a_byte(hash, yr[x + 1u]);
            hash = fx_fnv1a_byte(hash, yr[x + 2u]);
            hash = fx_fnv1a_byte(hash, yr[x + 3u]);
        }
    }
    return hash;
}

/* Same coefficient tables and seed sequence as JPEG. Scale only the
 * sampling grid for the smaller display input, as in the original preview. */
static inline uint32_t fx_seed(uint32_t seq) {
    return (seq * 0x9E3779B1u) ^ 0x5A35F11Au;
}

/* HSFC+ C15/C30 uses IMB layout 1; normal shooting and H+/CH+ use layout 4. */
static inline int fx_hsfc_c15_c30_active(void) {
    return *(volatile const uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA == 1u;
}

/* Clear frame pairing on C15/C30 entry. Leave lv_inflight/cache->busy to
 * slot 17 after, which releases any already-submitted display descriptor. */
static void fx_lv_reset_pair_state(volatile z52_photo_fx_state_t *st) {
    st->held_desc    = 0ULL;
    st->pending_desc = 0ULL;
    st->input_y      = 0ULL;
    st->input_uv     = 0ULL;
    st->held_y       = 0ULL;
    st->held_uv      = 0ULL;
    st->dim          = 0u;
    st->strides      = 0u;
    st->origin       = 0u;
    st->end          = 0u;
    st->fmt          = 0u;
    st->cfg          = 0u;
}

static void fx_apply_preview(uint8_t *y, uint32_t w, uint32_t h, uint32_t stride,
                             uint32_t mist, uint32_t grain, uint32_t seq) {
    z52_photo_fx_apply_y_plane_shift(y, w, h, stride, mist, grain, fx_seed(seq), w >= 2048u ? 4u : 3u);
}

void z52_photo_fx_lv_disp_after(uint64_t *regs) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC) return;
    if (!__atomic_exchange_n(&st->lv_inflight, 0u, __ATOMIC_ACQ_REL)) return;
    if (regs && (regs[0] & 1u)) {
        st->lv_delayed++;
    } else st->input_y = 0;
    z52_lv_pipe_release_borrow();
}

static int fx_lv_grade_frame(
    volatile z52_photo_fx_state_t *st,
    uint64_t desc, uint64_t *disp_regs,
    z52_lv_geom_t *g) {
    int task_submit = !disp_regs;
    uint32_t lv_mist  = st->mist_mode;
    uint32_t lv_grain = st->grain_mode;
    if (lv_mist == Z52_PHOTO_FX_MIST_OFF && lv_grain == Z52_PHOTO_FX_GRAIN_OFF) {
        return 0;
    }

    /* Photo LiveView only (shoot_mode == 0, disp_state <= 1, never collide with False Color) */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (shoot_mode != 0u || disp_state > 1u || z52_lv_pipe_fc_active()) {
        if (task_submit) {
            fx_lv_reset_pair_state(st);
        }
        /* Never overwrite active Video LV (FC / 3D LUT) diagnostics on shared slots 53/17. */
        if (shoot_mode != 0u) {
            if (!z52_lv_pipe_video_active()) {
                z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_WRONG_SHOOT_MODE);
            }
        } else if (disp_state > 1u) {
            z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_DISP_STATE);
        } else {
            z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_FC_PRIORITY);
        }
        return 0;
    }

    uint64_t raw_y = 0ULL, y_pa = 0ULL, y_va = 0ULL, y_bytes = 0ULL;
    if (!z52_lv_validate_8bit_y(desc, g, &raw_y, &y_pa, &y_va, &y_bytes)) {
        z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_INVALID_GEOM);
        return -1;
    }

    /* Serialize access to the shared LV display ring via Layer-2 driver borrow lock. */
    z52_lv_pipe_cache_t *cache = NULL;
    if (!z52_lv_pipe_try_acquire_borrow(&cache)) {
        return -1;
    }

    uint32_t uy0      = (uint32_t)g->crop_y0;
    uint32_t fmt      = g->fmt;
    uint32_t ystride  = g->ystride;
    uint32_t uvstride = g->uvstride;
    uint32_t crop_x0  = g->crop_x0;
    uint32_t crop_w   = g->crop_w;
    uint32_t crop_h   = g->crop_h;
    uint32_t cfg_key  = lv_mist | (lv_grain << 8);
    uint32_t crop_xy  = crop_x0 | (crop_w << 16);
    uint32_t crop_wh  = crop_h | (fmt << 16);
    uint64_t uv       = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_UV_VA_OFF);
    uint32_t dim      = g->buf_w | (g->buf_h << 16);
    uint32_t strides  = ystride | (uvstride << 16);
    uint32_t origin   = crop_x0 | (uy0 << 16);
    uint32_t end      = g->crop_x1 | (g->crop_y1 << 16);
    int same = st->input_y && st->dim == dim && st->strides == strides &&
               st->origin == origin && st->end == end && st->fmt == fmt && st->cfg == cfg_key;
    uint64_t old_y = task_submit ? st->input_y : st->held_y;
    uint64_t old_uv = task_submit ? st->input_uv : st->held_uv;
    uint64_t rows = fmt == FW_LV_FMT_NV12_8BIT ? (g->crop_y1 + 1u) / 2u : g->crop_y1;
    uint64_t uv_bytes = rows * uvstride;
    uint64_t uv_pa = z52_mem_to_pa(uv, uv_bytes);
    if (task_submit) {
        st->held_desc = 0;
        st->pending_desc = 0;
        st->dim = dim;
        st->strides = strides;
        st->origin = origin;
        st->end = end;
        st->fmt = fmt;
        st->cfg = cfg_key;
        st->input_uv = uv;
        st->input_y = uv && uv_pa && uvstride >= g->crop_x1 && uvstride <= 4096u ? raw_y : 0;
    } else {
        same = same && st->held_desc == desc && st->input_y == raw_y && st->input_uv == uv;
        st->held_desc = 0;
    }

    /* The incoming frame may still be under DMA. Verify the previous pair
     * at both hooks. Never change the producer's descriptor or recycle list. */
    int delayed = 0;
    if (same && st->input_y && z52_lv_retained(old_y, old_uv, fmt)) {
        uint64_t addr = old_y + (uint64_t)ystride * uy0;
        uint64_t prev = z52_mem_to_pa(addr, y_bytes);
        uint64_t prev_va = z52_mem_to_cacheable(addr, y_bytes);
        uint64_t prev_uv = z52_mem_to_pa(old_uv, uv_bytes);
        if (prev && prev_va && prev_uv &&
            (prev + y_bytes <= y_pa || y_pa + y_bytes <= prev) &&
            (prev_uv + uv_bytes <= uv_pa || uv_pa + uv_bytes <= prev_uv) &&
            (prev + y_bytes <= uv_pa || uv_pa + uv_bytes <= prev) &&
            (prev + y_bytes <= prev_uv || prev_uv + uv_bytes <= prev)) {
            if (task_submit) {
                st->held_y = old_y;
                st->held_uv = old_uv;
                st->held_desc = desc;
            } else {
                delayed = 1;
            }
            y_va = prev_va;
            y_pa = prev;
            /* Prime the delay by repeating the active frame once, read-only. */
            if (prev == z52_lv_direct_y_pa(FW_DISP0_BASE) ||
                prev == z52_lv_direct_y_pa(FW_DISP1_BASE)) {
                z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_SCANOUT_PROTECT);
                goto submit;
            }
        }
    }
    uint8_t *y_crop = (uint8_t *)(uintptr_t)y_va + crop_x0;
    uint32_t pre_fp  = fx_lv_sample_fp(y_crop, crop_w, crop_h, ystride, 1);

    /* C1.20 passes req + 8 to the final submit. Mist may change only edges
     * outside the sample points. Accept equal pre/post hashes for this pair
     * only, so a fresh frame at the same PA still gets processed next time. */
    int paired = !task_submit && st->pending_desc == desc && st->last_lv_y_pa == y_pa;
    st->pending_desc = task_submit ? desc : 0ULL;

    /* 8-slot ring guard: skip duplicate VSYNC / EVF+LCD re-submits without skipping fresh frames */
    if (z52_lv_pipe_guard_check_y(cache, Z52_LV_OWNER_PHOTO_FX, y_pa, cfg_key, crop_xy, crop_wh, ystride, pre_fp, paired)) {
        z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_GUARD_DEDUP);
        goto submit;
    }

    fx_apply_preview(y_crop, crop_w, crop_h, ystride, lv_mist, lv_grain, st->lv_frames);

    uint32_t post_fp = fx_lv_sample_fp(y_crop, crop_w, crop_h, ystride, 0);
    z52_lv_pipe_guard_record_y(cache, Z52_LV_OWNER_PHOTO_FX, y_pa, cfg_key, crop_xy, crop_wh, ystride, pre_fp, post_fp);

    if (!task_submit) {
        st->lv_fallbacks++;
    }
    st->last_lv_y_pa = y_pa;
    st->lv_frames++;
submit:
    if (delayed && z52_lv_retained(old_y, old_uv, fmt)) {
        disp_regs[0] = z52_lv_direct_desc(cache, fmt, old_y, old_uv);
        __atomic_store_n(&st->lv_inflight, 1u, __ATOMIC_RELEASE);
        return 0; /* slot 17 after releases busy, including errors */
    }
    z52_lv_pipe_release_borrow();
    /* On lever changes LV submissions can resume before periodic ticks. */
    if (task_submit) fx_update_badge(st);
    return 0;
}

void z52_photo_fx_lv_submit_before(uint64_t *regs) {
    if (!regs) {
        return;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC || !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    if (st->mist_mode == Z52_PHOTO_FX_MIST_OFF && st->grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }
    if (fx_hsfc_c15_c30_active()) {
        fx_lv_reset_pair_state(st);
        z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_HSFC_PRECAP);
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) {
        return;
    }
    /* Only cmd_type == 0 is LiveView Direct Input (never touch OSD/graphics commands 1..4) */
    if (*(volatile const uint32_t *)(uintptr_t)req != 0u) {
        return;
    }

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(req, &g);
    if (fx_lv_grade_frame(st, req + 0x08ULL, NULL, &g) != 0) {
        st->held_desc = st->input_y = 0;
    }
}

/* Slot 17 sees the committed geometry. Recheck the current Y fingerprint
 * even after slot 53 ran, as the buffer may have been refilled since then. */
void z52_photo_fx_lv_disp_before(uint64_t *regs) {
    if (!regs) {
        return;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC ||
        !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    if (st->mist_mode == Z52_PHOTO_FX_MIST_OFF && st->grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }
    if (fx_hsfc_c15_c30_active()) {
        fx_lv_reset_pair_state(st);
        z52_lv_pipe_note_bypass(Z52_LV_OWNER_PHOTO_FX, Z52_LV_BYPASS_HSFC_PRECAP);
        return;
    }

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(0ULL, &g);
    (void)fx_lv_grade_frame(st, regs[0], regs, &g);
}

/* Keep the Assist row and all capture buffers untouched. Only claim a fully
 * transparent rectangle on the active OSD. A distinct alpha per effect lets
 * us recognize our own pixels across Nikon's buffer flips. */
enum { FX_X = 8, FX_Y = 132, FX_W = 68, FX_H = 30, FX_ALPHA = 224 };

static void fx_paint_badge(volatile z52_photo_fx_state_t *st) {
    uint32_t badge = 0u;
    if ((st->mist_mode || st->grain_mode) && z52_feature_enabled(Z52_FEAT_PHOTO_FX) &&
        !fx_hsfc_c15_c30_active() &&
        *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA == 0u &&
        *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA <= 1u &&
        !z52_lv_pipe_fc_active()) {
        badge = (st->mist_mode ? 1u : 0u) | (st->grain_mode ? 2u : 0u);
    }
    if (!badge && !st->badge_planes[0] && !st->badge_planes[1] && !st->badge_planes[2]) return;

    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, FX_X + FX_W, FX_Y + FX_H)) return;
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, s.astride * (FX_Y + FX_H));
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, s.stride * (FX_Y + FX_H));
    if (!s.alpha || !s.color) return;

    /* Retire a plane only when it is current. Never follow a stale DMA pointer. */
    uint64_t plane = (uintptr_t)s.alpha;
    unsigned slot = 0;
    while (slot < 3 && st->badge_planes[slot] != plane) ++slot;
    if (!badge && slot == 3) return;

    uint8_t first = 0;
    int occupied = 0;
    for (unsigned y = FX_Y; y < FX_Y + FX_H; ++y) {
        fx_dcache_inv_nodsb((const void *)(s.alpha + y * s.astride + FX_X), FX_W);
    }
    fx_dsb_sy();
    for (unsigned y = FX_Y; y < FX_Y + FX_H; ++y) {
        volatile uint8_t *a = s.alpha + y * s.astride + FX_X;
        if (y == FX_Y) first = a[0];
        for (unsigned x = 0; x < FX_W; ++x) occupied |= a[x] != first;
    }
    if (occupied || (first && (slot == 3 || first <= FX_ALPHA || first > FX_ALPHA + 3))) {
        if (slot < 3) st->badge_planes[slot] = 0;
        return;
    }
    if (!badge) {
        if (first) z52_osd_clear_rect(&s, FX_X, FX_Y, FX_W, FX_H);
        st->badge_planes[slot] = 0;
        return;
    }
    uint8_t tag = (uint8_t)(FX_ALPHA + badge);
    if (first == tag) return;
    z52_osd_record_alpha_ring(st->badge_planes, plane);
    for (unsigned y = FX_Y; y < FX_Y + FX_H; ++y)
        fx_dcache_inv_nodsb((const void *)(s.color + y * s.stride + FX_X * 2), FX_W * 2);
    fx_dsb_sy();

    z52_yuva_t white = {235, 128, 128, tag};
    z52_yuva_t black = {16, 128, 128, tag};
    z52_osd_fill_box(&s, FX_X, FX_Y, FX_W, FX_H, black, white);
    const char *label = badge == 1 ? "MIST" : badge == 2 ? "GRN" : "M G";
    z52_osd_draw_text_2x(&s, FX_X + (badge == 1 ? 8 : 15), FX_Y + 8, label, white);
    if (badge == 3) {
        z52_osd_fill_box(&s, FX_X + 28, FX_Y + 14, 12, 2, white, white);
        z52_osd_fill_box(&s, FX_X + 32, FX_Y + 10, 2, 10, white, white);
    }
}

static void fx_update_badge(volatile z52_photo_fx_state_t *st) {
    /* Never stall the display task waiting for a concurrent tick. */
    if (__atomic_exchange_n(&st->badge_busy, 1u, __ATOMIC_ACQUIRE)) return;
    fx_paint_badge(st);
    __atomic_store_n(&st->badge_busy, 0u, __ATOMIC_RELEASE);
}

static uint64_t fx_resolve_jpeg_mmio(const uint64_t *regs) {
    if (!regs) {
        return 0ULL;
    }
    uint64_t desc = regs[0];
    if (desc >= FW_DRAM_BASE && desc + 16ULL <= FW_DRAM_LIMIT) {
        uint64_t c0 = *(volatile const uint64_t *)(uintptr_t)desc;
        if (c0 == Z52_PHOTO_FX_JPEG0_MMIO || c0 == Z52_PHOTO_FX_JPEG1_MMIO) {
            return c0;
        }
        uint64_t c1 = *(volatile const uint64_t *)(uintptr_t)(desc + 8ULL);
        if (c1 == Z52_PHOTO_FX_JPEG0_MMIO || c1 == Z52_PHOTO_FX_JPEG1_MMIO) {
            return c1;
        }
    }
    return 0ULL;
}

void z52_photo_fx_tick(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);

    if (st->dedup_ttl > 0u) {
        uint32_t next_ttl = st->dedup_ttl - 1u;
        st->dedup_ttl = next_ttl;
        if (next_ttl == 0u) {
            st->last_y_pa = 0ULL;
            st->dedup_cfg = 0u;
        }
    }

    fx_update_badge(st);
}

void z52_photo_fx_pre_jpeg(uint64_t *regs) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC || !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    uint32_t mist_mode  = st->mist_mode;
    uint32_t grain_mode = st->grain_mode;
    if (mist_mode == Z52_PHOTO_FX_MIST_OFF && grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }

    /* Strictly gate to Photo mode (0) and non-Playback (disp_state != 2 && != 3) */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (shoot_mode != 0u || disp_state == 2u || disp_state == 3u) {
        return;
    }

    /* Auto-bypass HSFC+ C15/C30 high-speed bursts (IMB layout selector == 1) */
    if (fx_hsfc_c15_c30_active()) {
        st->hsfc_bypasses++;
        return;
    }

    uint64_t mmio = fx_resolve_jpeg_mmio(regs);
    if (!mmio) {
        return;
    }
    if ((fx_mmio_rd32(mmio, FX_JPEG_R_MODE) & 0xFFu) != FX_JPEG_MODE_ENCODE) {
        return;
    }

    uint32_t stride   = fx_mmio_rd32(mmio, FX_JPEG_R_Y_STRIDE);
    uint32_t uvstride = fx_mmio_rd32(mmio, FX_JPEG_R_UV_STRIDE);
    uint32_t w        = fx_mmio_rd32(mmio, FX_JPEG_R_WIDTH);
    uint32_t h        = fx_mmio_rd32(mmio, FX_JPEG_R_HEIGHT);
    uint64_t y_bus    = (uint64_t)fx_mmio_rd32(mmio, FX_JPEG_R_Y_ADDR) << 4;

    if (w == 0u || w > FX_JPEG_MAX_W || (w & 1u) != 0u ||
        h == 0u || h > FX_JPEG_MAX_H || (h & 1u) != 0u ||
        stride < w || stride > FX_JPEG_MAX_STRIDE || uvstride != stride) {
        st->skipped_frames++;
        return;
    }

    uint64_t plane = (uint64_t)stride * (uint64_t)h;
    if (plane == 0ULL || plane > FX_JPEG_MAX_PLANE) {
        st->skipped_frames++;
        return;
    }

    uint64_t y_pa = z52_mem_to_pa(y_bus, plane);
    if (!y_pa) {
        st->skipped_frames++;
        return;
    }
    uint64_t y_va = z52_mem_to_cacheable(y_pa, plane);
    if (!y_va) {
        st->skipped_frames++;
        return;
    }

    uint32_t cfg = (mist_mode & 0xFFu) | ((grain_mode & 0xFFu) << 8);
    if (st->dedup_ttl > 0u && st->dedup_cfg == cfg && st->last_y_pa == y_pa) {
        st->skipped_frames++;
        return;
    }

    uint32_t seq  = st->frame_seq++;
    uint32_t seed = fx_seed(seq);

    /* Unified NEON + L1D/L2 streaming dcache inv/clean_inv (~35-65 ms on 24 MP JPEG) */
    z52_photo_fx_apply_y_plane((uint8_t *)(uintptr_t)y_va, w, h, stride, mist_mode, grain_mode, seed);

    st->last_y_pa        = y_pa;
    st->dedup_cfg        = cfg;
    st->dedup_ttl        = Z52_PHOTO_FX_DEDUP_TICKS;
    st->last_w           = w;
    st->last_h           = h;
    st->processed_frames++;
    fx_dmb_ishst();
}

/* ---- Native Menu Callbacks ---- */

uint32_t z52_photo_fx_mist_menu_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t m = st->mist_mode;
    return (m <= Z52_PHOTO_FX_MIST_MAX) ? m : Z52_PHOTO_FX_MIST_OFF;
}

void z52_photo_fx_mist_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_FX_MIST_MAX) {
        mode = Z52_PHOTO_FX_MIST_OFF;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    st->persist_loaded = 1u;
    st->held_desc = st->input_y = 0;
    st->mist_mode = mode;
    if (mode != Z52_PHOTO_FX_MIST_OFF) {
        st->mist_strength = (mode - 1u) % 3u;
    }
    st->last_y_pa = 0ULL;
    st->dedup_ttl = 0u;
    if (mode != Z52_PHOTO_FX_MIST_OFF) {
        z52_gate_arm_from_menu();
    }
    fx_dmb_ishst();
    (void)z52_setting_set_photo_fx_mist(mode);
}

uint32_t z52_photo_fx_grain_menu_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t m = st->grain_mode;
    return (m <= Z52_PHOTO_FX_GRAIN_MAX) ? m : Z52_PHOTO_FX_GRAIN_OFF;
}

void z52_photo_fx_grain_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_FX_GRAIN_MAX) {
        mode = Z52_PHOTO_FX_GRAIN_OFF;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    st->persist_loaded = 1u;
    st->held_desc = st->input_y = 0;
    st->grain_mode = mode;
    if (mode != Z52_PHOTO_FX_GRAIN_OFF) {
        st->grain_strength = (mode - 1u) % 3u;
    }
    st->last_y_pa  = 0ULL;
    st->dedup_ttl  = 0u;
    if (mode != Z52_PHOTO_FX_GRAIN_OFF) {
        z52_gate_arm_from_menu();
    }
    fx_dmb_ishst();
    (void)z52_setting_set_photo_fx_grain(mode);
}

/* ---- Declarative PanelRow getter/setter callbacks ("Mist filter" & "Film grain") ---- */

static const char *const k_mist_shorts_en[7] = {
    "OFF", "W 1/4", "W 1/2", "W 1", "B 1/4", "B 1/2", "B 1",
};

static const char *const k_mist_shorts_zh[7] = {
    "关", "白1/4", "白1/2", "白1", "黑1/4", "黑1/2", "黑1",
};

static const char *const k_grain_shorts_en[7] = {
    "OFF", "F400 L", "F400 M", "F400 H", "HP5 L", "HP5 M", "HP5 H",
};

static const char *const k_grain_shorts_zh[7] = {
    "关", "F400弱", "F400中", "F400强", "HP5弱", "HP5中", "HP5强",
};

static inline uint32_t mist_type_from_mode(uint32_t mode) {
    if (mode >= Z52_PHOTO_FX_MIST_BLACK_20 && mode <= Z52_PHOTO_FX_MIST_BLACK_50) return 2u;
    if (mode >= Z52_PHOTO_FX_MIST_WHITE_20 && mode <= Z52_PHOTO_FX_MIST_WHITE_50) return 1u;
    return 0u;
}

static inline uint32_t grain_style_from_mode(uint32_t mode) {
    if (mode >= Z52_PHOTO_FX_GRAIN_HP5_LO && mode <= Z52_PHOTO_FX_GRAIN_HP5_HI) return 2u;
    if (mode >= Z52_PHOTO_FX_GRAIN_FUJI_LO && mode <= Z52_PHOTO_FX_GRAIN_FUJI_HI) return 1u;
    return 0u;
}

uint32_t z52_photo_fx_mist_type_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    return mist_type_from_mode(st->mist_mode);
}

void z52_photo_fx_mist_type_set(uint32_t type) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t str = (st->mist_strength <= 2u) ? st->mist_strength : 1u;
    uint32_t mode = (type == 0u) ? Z52_PHOTO_FX_MIST_OFF
                  : (type == 1u) ? (Z52_PHOTO_FX_MIST_WHITE_20 + str)
                                 : (Z52_PHOTO_FX_MIST_BLACK_20 + str);
    z52_photo_fx_mist_menu_pick(mode);
}

uint32_t z52_photo_fx_mist_str_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    return (st->mist_strength <= 2u) ? st->mist_strength : 1u;
}

void z52_photo_fx_mist_str_set(uint32_t str) {
    if (str > 2u) str = 2u;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    st->mist_strength = str;
    uint32_t type = mist_type_from_mode(st->mist_mode);
    if (type != 0u) {
        uint32_t mode = (type == 1u) ? (Z52_PHOTO_FX_MIST_WHITE_20 + str)
                                     : (Z52_PHOTO_FX_MIST_BLACK_20 + str);
        z52_photo_fx_mist_menu_pick(mode);
    }
    fx_dmb_ishst();
}

uint8_t z52_photo_fx_mist_is_off(void) {
    return (z52_photo_fx_mist_type_get() == 0u) ? 1u : 0u;
}

const char *z52_photo_fx_mist_panel_short_label(uint32_t unused) {
    (void)unused;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t m = (st->mist_mode <= Z52_PHOTO_FX_MIST_MAX) ? st->mist_mode : 0u;
    return (z52_ui_effective_lang() == FW_LANG_ZH) ? k_mist_shorts_zh[m] : k_mist_shorts_en[m];
}

uint32_t z52_photo_fx_grain_style_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    return grain_style_from_mode(st->grain_mode);
}

void z52_photo_fx_grain_style_set(uint32_t style) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t str = (st->grain_strength <= 2u) ? st->grain_strength : 1u;
    uint32_t mode = (style == 0u) ? Z52_PHOTO_FX_GRAIN_OFF
                  : (style == 1u) ? (Z52_PHOTO_FX_GRAIN_FUJI_LO + str)
                                  : (Z52_PHOTO_FX_GRAIN_HP5_LO + str);
    z52_photo_fx_grain_menu_pick(mode);
}

uint32_t z52_photo_fx_grain_str_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    return (st->grain_strength <= 2u) ? st->grain_strength : 1u;
}

void z52_photo_fx_grain_str_set(uint32_t str) {
    if (str > 2u) str = 2u;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    st->grain_strength = str;
    uint32_t style = grain_style_from_mode(st->grain_mode);
    if (style != 0u) {
        uint32_t mode = (style == 1u) ? (Z52_PHOTO_FX_GRAIN_FUJI_LO + str)
                                      : (Z52_PHOTO_FX_GRAIN_HP5_LO + str);
        z52_photo_fx_grain_menu_pick(mode);
    }
    fx_dmb_ishst();
}

uint8_t z52_photo_fx_grain_is_off(void) {
    return (z52_photo_fx_grain_style_get() == 0u) ? 1u : 0u;
}

const char *z52_photo_fx_grain_panel_short_label(uint32_t unused) {
    (void)unused;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    fx_sync_from_persist(st);
    uint32_t m = (st->grain_mode <= Z52_PHOTO_FX_GRAIN_MAX) ? st->grain_mode : 0u;
    return (z52_ui_effective_lang() == FW_LANG_ZH) ? k_grain_shorts_zh[m] : k_grain_shorts_en[m];
}

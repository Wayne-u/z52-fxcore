#include "live_photo_internal.h"
#include "z52_lv_pipe.h"
#include "z52_osd.h"
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

static void lp_copy_fast_neon(uint8_t *dst, const uint8_t *src, uint32_t n) {
    uint32_t i = 0u;
#if defined(__aarch64__)
    for (; i + 64u <= n; i += 64u) {
        uint8x16_t a = vld1q_u8(src + i);
        uint8x16_t b = vld1q_u8(src + i + 16u);
        uint8x16_t c = vld1q_u8(src + i + 32u);
        uint8x16_t d = vld1q_u8(src + i + 48u);
        vst1q_u8(dst + i, a);
        vst1q_u8(dst + i + 16u, b);
        vst1q_u8(dst + i + 32u, c);
        vst1q_u8(dst + i + 48u, d);
    }
    for (; i + 16u <= n; i += 16u) {
        vst1q_u8(dst + i, vld1q_u8(src + i));
    }
#endif
    if (i < n) z52_mem_copy64(dst + i, src + i, n - i);
}

/* ---- Hook callbacks ---- */
void z52_live_photo_audio_post_before(uint64_t *regs) {
    if (!regs || !regs[1]) return;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) return;
    if (!z52_audio_rec_should_preempt(&st->aud, (const void *)(uintptr_t)regs[1])) return;
    z52_lp_preempt_all(st);
}

void z52_live_photo_dcf_dir_filter_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    if ((uint32_t)regs[1] != 5u) return;
    const char *s = (const char *)(uintptr_t)regs[0];
    if (s[0] == 'L' && s[1] == 'I' && s[2] == 'V' && s[3] == 'E' && s[4] == '_') {
        static const char k_invalid_dcf_suffix[6] = "\x01\x01\x01\x01\x01";
        regs[0] = (uint64_t)(uintptr_t)k_invalid_dcf_suffix;
        z52_live_photo_state_t *st = lp_state();
        if (st->magic == Z52_LIVE_PHOTO_MAGIC) st->dcf_filtered++;
    }
}

void z52_live_photo_w5_bringup_before(uint64_t *regs) {
    if (!regs) return;
    /* Ignore our own client 4 bringup */
    if ((uint32_t)regs[0] == FW_W5_LIVE_CLIENT) return;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    z52_lp_preempt_all(st);
}

void z52_live_photo_imb_layout_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    uint32_t req_layout = *(const volatile uint32_t *)(uintptr_t)regs[0];
    uint32_t cur_layout = *(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA;
    if (req_layout == cur_layout) return;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    z52_lp_preempt_all(st);
}

void z52_live_photo_exposure_before(uint64_t *regs) {
    (void)regs;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (!st->active || st->mode == Z52_LIVE_MODE_OFF) return;
    /* Single-flight capture: single-tap in S/CL/CH triggers normally; overlapping
     * rapid burst frames coalesce cleanly without corrupting clip-to-JPEG pairing. */
    uint32_t expected = Z52_LIVE_CAP_IDLE;
    if (!__atomic_compare_exchange_n(&st->capture_state, &expected, Z52_LIVE_CAP_ARMING,
                                     0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        st->burst_skipped++;
        return;
    }
    st->press_ts_us = z52_mem_now_us();
    __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
    st->exposures++;
    __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_POST, __ATOMIC_RELEASE);
}

void z52_live_photo_file_write_before(uint64_t *regs) {
    if (!regs) return;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (st->mode == Z52_LIVE_MODE_OFF) return;
    /* w0 = group (0=G1 SD), w1 = write_mode (0=JPEG), x2 = entry+0x48 (first u32 = file_id) */
    if ((uint32_t)regs[0] == 0u && (uint32_t)regs[1] == 0u && regs[2] != 0ULL) {
        st->pending_write_payload = regs[2];
        st->pending_write_id = *(const volatile uint32_t *)(uintptr_t)regs[2];
        st->pending_write_mode = 1u;
    }
}

void z52_live_photo_file_write_after(uint64_t *regs) {
    if (!regs) return;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (!st->pending_write_mode || regs[2] != st->pending_write_payload) return;
    st->pending_write_mode = 0u;
    st->pending_write_payload = 0ULL;
    uint32_t fid = st->pending_write_id;
    /* Ignore failed writes (w0 != 0) or disabled state */
    if ((uint32_t)regs[0] != 0u || !fid || st->mode == Z52_LIVE_MODE_OFF) return;

    uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
    if (cstate == Z52_LIVE_CAP_POST || cstate == Z52_LIVE_CAP_READY) {
        /* Bind only the first completed JPEG (ignores backup slot B or extra burst JPEGs) */
        uint32_t zero_fid = 0u;
        (void)__atomic_compare_exchange_n(&st->capture_file_id, &zero_fid, fid,
                                          0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return;
    }
    /* Fallback trigger when normal still path did not traverse Slot 48 */
    if (cstate == Z52_LIVE_CAP_IDLE && st->active) {
        uint32_t expected = Z52_LIVE_CAP_IDLE;
        if (__atomic_compare_exchange_n(&st->capture_state, &expected, Z52_LIVE_CAP_ARMING,
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            uint64_t now = z52_mem_now_us();
            st->press_ts_us = (now > 350000ULL) ? (now - 350000ULL) : now;
            __atomic_store_n(&st->capture_file_id, fid, __ATOMIC_RELEASE);
            st->exposures++;
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_POST, __ATOMIC_RELEASE);
        }
    }
}

void z52_live_photo_lv_submit_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (!st->active || st->mode == Z52_LIVE_MODE_OFF) return;
    if (*(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA != 0u ||
        *(const volatile uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA > 1u) {
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) return;
    /* Only cmd_type == 0 is LiveView Direct Input */
    if (*(const volatile uint32_t *)(uintptr_t)req != 0u) return;

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(req, &g);
    uint64_t desc = req + 0x08ULL;
    uint64_t raw_y = 0ULL, y_pa = 0ULL, y_va = 0ULL, y_bytes = 0ULL;
    if (!z52_lv_validate_8bit_y(desc, &g, &raw_y, &y_pa, &y_va, &y_bytes)) return;
    if (g.crop_w < 320u || g.crop_h < 200u || g.uvstride < g.crop_w) return;

    uint64_t raw_uv = *(const volatile uint64_t *)(uintptr_t)(desc + FW_LV_DESC_UV_VA_OFF);
    if (!raw_uv) return;
    uint32_t is_nv12 = (g.fmt == FW_LV_FMT_NV12_8BIT) ? 1u : 0u;
    uint32_t uv_y0 = is_nv12 ? ((uint32_t)g.crop_y0 >> 1) : (uint32_t)g.crop_y0;
    uint32_t uv_h = is_nv12 ? (g.crop_h >> 1) : g.crop_h;
    uint64_t uv_addr = raw_uv + (uint64_t)g.uvstride * uv_y0 + (uint64_t)g.crop_x0;
    uint64_t uv_va = z52_mem_to_cacheable(uv_addr, (uint64_t)g.uvstride * uv_h);
    if (!uv_va) return;

    uint64_t now = z52_mem_now_us();
    /* Throttle snapshot copy to 30 fps so 60 fps AF LiveView stays smooth */
    if (st->lv_mbox.last_tap_us != 0ULL && (now - st->lv_mbox.last_tap_us) < 31000ULL) {
        return;
    }
    if (!st->ring_pa || __atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE)) return;

    uint32_t y_plane_sz = g.crop_w * g.crop_h;
    uint32_t uv_plane_sz = g.crop_w * uv_h;
    if (y_plane_sz + uv_plane_sz > Z52_LIVE_SNAP_SLOT_BYTES) return;

    /* Pick a ping-pong slot not currently read by worker */
    uint32_t busy_slot = __atomic_load_n(&st->lv_mbox.worker_reading_slot, __ATOMIC_ACQUIRE);
    uint32_t slot = (busy_slot == 0u) ? 1u : 0u;
    uint8_t *dst_y = z52_lp_snap_slot_va(st, slot);
    uint8_t *dst_uv = dst_y + y_plane_sz;

    /* Synchronously snapshot completed LV frame via WB cacheable alias.
     * Batch DC CIVAC across each plane with ONE DSB SY per plane (2 barriers total
     * instead of 341-682 per-row barriers) so 60 fps half-press AF never stalls. */
    const uint8_t *src_y = (const uint8_t *)(uintptr_t)(y_va + (uint64_t)g.crop_x0);
    const uint8_t *src_uv = (const uint8_t *)(uintptr_t)uv_va;
    if (g.ystride == g.crop_w) {
        z52_mem_dcache_clean_inv_nodsb(src_y, y_plane_sz);
        z52_mem_dsb_sy();
        lp_copy_fast_neon(dst_y, src_y, y_plane_sz);
    } else {
        for (uint32_t r = 0u; r < g.crop_h; r++) {
            z52_mem_dcache_clean_inv_nodsb(src_y + (size_t)r * g.ystride, g.crop_w);
        }
        z52_mem_dsb_sy();
        for (uint32_t r = 0u; r < g.crop_h; r++) {
            lp_copy_fast_neon(dst_y + (size_t)r * g.crop_w, src_y + (size_t)r * g.ystride, g.crop_w);
        }
    }
    if (g.uvstride == g.crop_w) {
        z52_mem_dcache_clean_inv_nodsb(src_uv, uv_plane_sz);
        z52_mem_dsb_sy();
        lp_copy_fast_neon(dst_uv, src_uv, uv_plane_sz);
    } else {
        for (uint32_t r = 0u; r < uv_h; r++) {
            z52_mem_dcache_clean_inv_nodsb(src_uv + (size_t)r * g.uvstride, g.crop_w);
        }
        z52_mem_dsb_sy();
        for (uint32_t r = 0u; r < uv_h; r++) {
            lp_copy_fast_neon(dst_uv + (size_t)r * g.crop_w, src_uv + (size_t)r * g.uvstride, g.crop_w);
        }
    }

    uint32_t next_seq = st->lv_mbox.seq + 1u;
    st->lv_mbox.y_va = (uint64_t)(uintptr_t)dst_y;
    st->lv_mbox.uv_va = (uint64_t)(uintptr_t)dst_uv;
    st->lv_mbox.width = g.crop_w;
    st->lv_mbox.height = g.crop_h;
    st->lv_mbox.y_stride = g.crop_w;
    st->lv_mbox.uv_stride = g.crop_w;
    st->lv_mbox.is_nv12 = is_nv12;
    st->lv_mbox.ts_us = now;
    st->lv_mbox.last_tap_us = now;
    st->lv_mbox.snap_slot = slot;
    __atomic_store_n(&st->lv_mbox.seq, next_seq, __ATOMIC_RELEASE);
}

/* ---- LiveView OSD LIVE badge (sits below photo_fx MIST/GRN at y=168..198) ---- */
enum { LP_BADGE_X = 8u, LP_BADGE_Y = 168u, LP_BADGE_W = 68u, LP_BADGE_H = 30u, LP_BADGE_ALPHA = 228u };

static void lp_paint_badge(z52_live_photo_state_t *st) {
    uint32_t badge = 0u;
    if (st->mode != Z52_LIVE_MODE_OFF &&
        st->active &&
        !__atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE) &&
        z52_feature_enabled(Z52_FEAT_LIVE_PHOTO) &&
        *(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA == 0u &&
        *(const volatile uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA <= 1u &&
        *(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA != FW_IMB_LAYOUT_HSFC) {
        uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
        badge = (cstate != Z52_LIVE_CAP_IDLE) ? 2u : 1u;
    }
    if (!badge && !st->badge_planes[0] && !st->badge_planes[1] && !st->badge_planes[2]) return;

    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, LP_BADGE_X + LP_BADGE_W, LP_BADGE_Y + LP_BADGE_H)) return;
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, (uint64_t)s.astride * (LP_BADGE_Y + LP_BADGE_H));
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, (uint64_t)s.stride * (LP_BADGE_Y + LP_BADGE_H));
    if (!s.alpha || !s.color) return;

    uint64_t plane = (uint64_t)(uintptr_t)s.alpha;
    uint32_t slot = 0u;
    while (slot < 3u && st->badge_planes[slot] != plane) slot++;
    if (!badge && slot == 3u) return;

    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.alpha + (size_t)y * s.astride + LP_BADGE_X), LP_BADGE_W);
    }
    z52_mem_dsb_sy();

    uint8_t first = 0u;
    int occupied = 0;
    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        volatile uint8_t *a = s.alpha + (size_t)y * s.astride + LP_BADGE_X;
        if (y == LP_BADGE_Y) first = a[0];
        for (uint32_t x = 0u; x < LP_BADGE_W; x++) occupied |= (a[x] != first);
    }
    /* Never draw over native UI/overlays; only claim transparent rect or our own alpha tag */
    if (occupied || (first && (slot == 3u || first <= LP_BADGE_ALPHA || first > LP_BADGE_ALPHA + 2u))) {
        if (slot < 3u) st->badge_planes[slot] = 0ULL;
        return;
    }
    if (!badge) {
        if (first) z52_osd_clear_rect(&s, LP_BADGE_X, LP_BADGE_Y, LP_BADGE_W, LP_BADGE_H);
        st->badge_planes[slot] = 0ULL;
        return;
    }

    uint8_t tag = (uint8_t)(LP_BADGE_ALPHA + badge);
    if (first == tag) return;
    z52_osd_record_alpha_ring(st->badge_planes, plane);
    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.color + (size_t)y * s.stride + LP_BADGE_X * 2u), LP_BADGE_W * 2u);
    }
    z52_mem_dsb_sy();

    /* White when armed/rolling; warm yellow highlight while post-rolling or muxing */
    z52_yuva_t fg = (badge == 2u)
        ? (z52_yuva_t){ 210u, 16u, 146u, tag }
        : (z52_yuva_t){ 235u, 128u, 128u, tag };
    z52_yuva_t bg = { 16u, 128u, 128u, tag };
    z52_osd_fill_box(&s, LP_BADGE_X, LP_BADGE_Y, LP_BADGE_W, LP_BADGE_H, bg, fg);
    z52_osd_draw_text_2x(&s, LP_BADGE_X + 8u, LP_BADGE_Y + 8u, "LIVE", fg);
}

void z52_lp_update_badge(z52_live_photo_state_t *st) {
    if (__atomic_exchange_n(&st->badge_busy, 1u, __ATOMIC_ACQUIRE)) return;
    lp_paint_badge(st);
    __atomic_store_n(&st->badge_busy, 0u, __ATOMIC_RELEASE);
}

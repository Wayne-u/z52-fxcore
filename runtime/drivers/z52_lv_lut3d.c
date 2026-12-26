#include "z52_lv_pipe.h"
#include "z52_mem.h"

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

/*
 * 1/4-Grid 17^3 Tetrahedral YUV->YUV 3D LUT + Full-Res 1D Y NEON Kernel
 * (Pure-RO, ZERO writable .data/.bss; called from runtime/drivers/z52_lv_pipe.c).
 */

static inline uint8_t lv_v3d_add_sat_u8(uint8_t y, int8_t dy) {
    int32_t v = (int32_t)y + (int32_t)dy;
    if (v < 0) return 0u;
    if (v > 255) return 255u;
    return (uint8_t)v;
}

/* Pure integer Q4 SWAR tetrahedral interpolation over 17^3 { dy+128, cb, cr, 0 } table.
 * 4 aligned 32-bit loads + SWAR dual-lane multiply-add (computes dy+128 & cr together). */
static inline void lv_v3d_eval_tetra(
    const uint8_t table[Z52_V3D_ENTRIES][4],
    uint32_t y_avg,
    uint32_t cb,
    uint32_t cr,
    int log_chroma_window,
    int8_t  *dy_out,
    uint8_t *cb_out,
    uint8_t *cr_out) {
    uint32_t y_q4 = (y_avg * 257u + 128u) >> 8u; /* [0..256] */
    uint32_t u_q4, v_q4;
    if (log_chroma_window) {
        uint32_t uc = (cb <= 64u) ? 0u : ((cb >= 192u) ? 128u : (cb - 64u));
        uint32_t vc = (cr <= 64u) ? 0u : ((cr >= 192u) ? 128u : (cr - 64u));
        u_q4 = uc << 1u; /* [0..256] */
        v_q4 = vc << 1u;
    } else {
        u_q4 = (cb * 257u + 128u) >> 8u;
        v_q4 = (cr * 257u + 128u) >> 8u;
    }

    uint32_t y0 = y_q4 >> 4u, fy = y_q4 & 15u;
    uint32_t u0 = u_q4 >> 4u, fu = u_q4 & 15u;
    uint32_t v0 = v_q4 >> 4u, fv = v_q4 & 15u;
    if (y0 >= 16u) { y0 = 15u; fy = 16u; }
    if (u0 >= 16u) { u0 = 15u; fu = 16u; }
    if (v0 >= 16u) { v0 = 15u; fv = 16u; }

    const uint32_t SY = 289u;
    const uint32_t SU = 17u;
    const uint32_t SV = 1u;
    const uint32_t *t32 = (const uint32_t *)(const void *)table;
    uint32_t base = (y0 * 17u + u0) * 17u + v0;

    uint32_t p0 = t32[base];
    uint32_t p1 = t32[base + SY + SU + SV];
    uint32_t pa, pb;
    uint32_t w0, wa, wb, w1;

    if (fy >= fu) {
        if (fu >= fv) {
            pa = t32[base + SY];
            pb = t32[base + SY + SU];
            w0 = 16u - fy; wa = fy - fu; wb = fu - fv; w1 = fv;
        } else if (fy >= fv) {
            pa = t32[base + SY];
            pb = t32[base + SY + SV];
            w0 = 16u - fy; wa = fy - fv; wb = fv - fu; w1 = fu;
        } else {
            pa = t32[base + SV];
            pb = t32[base + SY + SV];
            w0 = 16u - fv; wa = fv - fy; wb = fy - fu; w1 = fu;
        }
    } else {
        if (fv >= fu) {
            pa = t32[base + SV];
            pb = t32[base + SU + SV];
            w0 = 16u - fv; wa = fv - fu; wb = fu - fy; w1 = fy;
        } else if (fv >= fy) {
            pa = t32[base + SU];
            pb = t32[base + SU + SV];
            w0 = 16u - fu; wa = fu - fv; wb = fv - fy; w1 = fy;
        } else {
            pa = t32[base + SU];
            pb = t32[base + SY + SU];
            w0 = 16u - fu; wa = fu - fy; wb = fy - fv; w1 = fv;
        }
    }

    /* SWAR: lane 0 = (dy+128), lane 2 = cr; max sum per 16-bit lane = 16 * 255 = 4080 (zero carry). */
    uint32_t ac = (p0 & 0x00FF00FFu) * w0 + (pa & 0x00FF00FFu) * wa +
                  (pb & 0x00FF00FFu) * wb + (p1 & 0x00FF00FFu) * w1 + 0x00080008u;
    uint32_t b  = ((p0 >> 8u) & 0xFFu) * w0 + ((pa >> 8u) & 0xFFu) * wa +
                  ((pb >> 8u) & 0xFFu) * wb + ((p1 >> 8u) & 0xFFu) * w1 + 8u;

    int32_t dy = (int32_t)((ac >> 4u) & 0xFFu) - 128;
    if (dy < -127) dy = -127;
    if (dy > 127)  dy = 127;
    *dy_out = (int8_t)dy;
    *cb_out = (uint8_t)(b >> 4u);
    *cr_out = (uint8_t)((ac >> 20u) & 0xFFu);
}

#if defined(__aarch64__) && defined(__ARM_NEON)

/* Full-res NEON 1D luma table + 2x2-broadcast signed delta saturation add on 2 NV12 rows. */
static void lv_v3d_y_pair_neon(
    uint8_t *yr0,
    uint8_t *yr1,
    uint32_t w,
    const uint8_t *y1d,
    const int8_t *dy_buf) {
    const uint8x16x4_t b0 = vld1q_u8_x4(y1d +   0u);
    const uint8x16x4_t b1 = vld1q_u8_x4(y1d +  64u);
    const uint8x16x4_t b2 = vld1q_u8_x4(y1d + 128u);
    const uint8x16x4_t b3 = vld1q_u8_x4(y1d + 192u);
    const uint8x16_t   c64 = vdupq_n_u8(64u);
    const int8x16_t    z0  = vdupq_n_s8(0);

    uint32_t x = 0u;
    for (; x + 16u <= w; x += 16u) {
        uint8x16_t a  = vld1q_u8(yr0 + x);
        uint8x16_t b  = vld1q_u8(yr1 + x);
        uint8x16_t ra = vqtbl4q_u8(b0, a);
        uint8x16_t rb = vqtbl4q_u8(b0, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b1, a);
        rb = vqtbx4q_u8(rb, b1, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b2, a);
        rb = vqtbx4q_u8(rb, b2, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b3, a);
        rb = vqtbx4q_u8(rb, b3, b);

        int8x8_t  d8  = vld1_s8(dy_buf + (x >> 1));
        int8x16_t d16 = vcombine_s8(vzip1_s8(d8, d8), vzip2_s8(d8, d8));
        uint8x16_t pos = vreinterpretq_u8_s8(vmaxq_s8(d16, z0));
        uint8x16_t neg = vreinterpretq_u8_s8(vabsq_s8(vminq_s8(d16, z0)));
        ra = vqsubq_u8(vqaddq_u8(ra, pos), neg);
        rb = vqsubq_u8(vqaddq_u8(rb, pos), neg);

        vst1q_u8(yr0 + x, ra);
        vst1q_u8(yr1 + x, rb);
    }

    for (; x + 1u < w; x += 2u) {
        int8_t d = dy_buf[x >> 1];
        yr0[x]      = lv_v3d_add_sat_u8(y1d[yr0[x]], d);
        yr0[x + 1u] = lv_v3d_add_sat_u8(y1d[yr0[x + 1u]], d);
        yr1[x]      = lv_v3d_add_sat_u8(y1d[yr1[x]], d);
        yr1[x + 1u] = lv_v3d_add_sat_u8(y1d[yr1[x + 1u]], d);
    }
}

static void lv_v3d_y_row_neon(
    uint8_t *yr,
    uint32_t w,
    const uint8_t *y1d,
    const int8_t *dy_buf) {
    const uint8x16x4_t b0 = vld1q_u8_x4(y1d +   0u);
    const uint8x16x4_t b1 = vld1q_u8_x4(y1d +  64u);
    const uint8x16x4_t b2 = vld1q_u8_x4(y1d + 128u);
    const uint8x16x4_t b3 = vld1q_u8_x4(y1d + 192u);
    const uint8x16_t   c64 = vdupq_n_u8(64u);
    const int8x16_t    z0  = vdupq_n_s8(0);

    uint32_t x = 0u;
    for (; x + 16u <= w; x += 16u) {
        uint8x16_t a  = vld1q_u8(yr + x);
        uint8x16_t ra = vqtbl4q_u8(b0, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b1, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b2, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b3, a);

        int8x8_t  d8  = vld1_s8(dy_buf + (x >> 1));
        int8x16_t d16 = vcombine_s8(vzip1_s8(d8, d8), vzip2_s8(d8, d8));
        uint8x16_t pos = vreinterpretq_u8_s8(vmaxq_s8(d16, z0));
        uint8x16_t neg = vreinterpretq_u8_s8(vabsq_s8(vminq_s8(d16, z0)));
        ra = vqsubq_u8(vqaddq_u8(ra, pos), neg);

        vst1q_u8(yr + x, ra);
    }

    for (; x + 1u < w; x += 2u) {
        int8_t d = dy_buf[x >> 1];
        yr[x]      = lv_v3d_add_sat_u8(y1d[yr[x]], d);
        yr[x + 1u] = lv_v3d_add_sat_u8(y1d[yr[x + 1u]], d);
    }
}

#endif

void z52_lv_pipe_apply_video_3dlut(
    uint8_t *y_crop, uint8_t *uv_crop,
    uint32_t w, uint32_t h,
    uint32_t ystride, uint32_t uvstride,
    int is_nv12,
    const z52_video_3dlut_t *v3d) {
    if (!y_crop || !uv_crop || !v3d || w < 2u || w > 2048u || h == 0u) return;
    int8_t dy_buf[1024]; /* up to w <= 2048 -> 1024 chroma pairs (1 KB stack) */
    int log_win = (v3d->c_lo == Z52_V3D_LOG_C_LO && v3d->c_hi == Z52_V3D_LOG_C_HI);

    if (is_nv12) {
        for (uint32_t y = 0u; y + 1u < h; y += 2u) {
            uint8_t *yr0 = y_crop + (uint64_t)y * ystride;
            uint8_t *yr1 = yr0 + ystride;
            uint8_t *uvr = uv_crop + (uint64_t)(y >> 1) * uvstride;
#if defined(__aarch64__) && defined(__ARM_NEON)
            z52_mem_dcache_inv_nodsb(yr0, w);
            z52_mem_dcache_inv_nodsb(yr1, w);
            z52_mem_dcache_inv_nodsb(uvr, w);
            z52_mem_dsb_sy();
#endif
            /* 4x2 chroma sub-grid (1/8 pixel 3D LUT lookups + horizontal interpolation)
             * keeps total frame time ~1.2-1.5 ms (60/120fps safe) while Y stays full-res. */
            uint32_t x = 0u;
            int8_t  prev_dy = 0;
            uint8_t prev_cb = 128u, prev_cr = 128u;
            if (w >= 2u) {
                lv_v3d_eval_tetra(v3d->table, yr0[0], uvr[0], uvr[1], log_win, &prev_dy, &prev_cb, &prev_cr);
                uvr[0] = prev_cb;
                uvr[1] = prev_cr;
                dy_buf[0] = prev_dy;
                x = 4u;
            }
            for (; x + 1u < w; x += 4u) {
                int8_t  cur_dy;
                uint8_t cur_cb, cur_cr;
                lv_v3d_eval_tetra(v3d->table, yr0[x], uvr[x], uvr[x + 1u], log_win, &cur_dy, &cur_cb, &cur_cr);
                uvr[x - 2u]            = (uint8_t)(((uint32_t)prev_cb + (uint32_t)cur_cb + 1u) >> 1u);
                uvr[x - 1u]            = (uint8_t)(((uint32_t)prev_cr + (uint32_t)cur_cr + 1u) >> 1u);
                dy_buf[(x >> 1u) - 1u] = (int8_t)(((int32_t)prev_dy + (int32_t)cur_dy) >> 1);
                uvr[x]                 = cur_cb;
                uvr[x + 1u]            = cur_cr;
                dy_buf[x >> 1u]        = cur_dy;
                prev_dy = cur_dy;
                prev_cb = cur_cb;
                prev_cr = cur_cr;
            }
            if (x >= 2u && x - 2u + 1u < w) {
                uvr[x - 2u]            = prev_cb;
                uvr[x - 1u]            = prev_cr;
                dy_buf[(x >> 1u) - 1u] = prev_dy;
            }
#if defined(__aarch64__) && defined(__ARM_NEON)
            lv_v3d_y_pair_neon(yr0, yr1, w, v3d->y1d, dy_buf);
            z52_mem_dcache_clean_inv_nodsb(yr0, w);
            z52_mem_dcache_clean_inv_nodsb(yr1, w);
            z52_mem_dcache_clean_inv_nodsb(uvr, w);
#else
            for (uint32_t x = 0u; x + 1u < w; x += 2u) {
                int8_t d = dy_buf[x >> 1u];
                yr0[x]      = lv_v3d_add_sat_u8(v3d->y1d[yr0[x]], d);
                yr0[x + 1u] = lv_v3d_add_sat_u8(v3d->y1d[yr0[x + 1u]], d);
                yr1[x]      = lv_v3d_add_sat_u8(v3d->y1d[yr1[x]], d);
                yr1[x + 1u] = lv_v3d_add_sat_u8(v3d->y1d[yr1[x + 1u]], d);
            }
#endif
        }
    } else {
        for (uint32_t y = 0u; y < h; y++) {
            uint8_t *yr  = y_crop + (uint64_t)y * ystride;
            uint8_t *uvr = uv_crop + (uint64_t)y * uvstride;
#if defined(__aarch64__) && defined(__ARM_NEON)
            z52_mem_dcache_inv_nodsb(yr, w);
            z52_mem_dcache_inv_nodsb(uvr, w);
            z52_mem_dsb_sy();
#endif
            uint32_t x = 0u;
            int8_t  prev_dy = 0;
            uint8_t prev_cb = 128u, prev_cr = 128u;
            if (w >= 2u) {
                lv_v3d_eval_tetra(v3d->table, yr[0], uvr[0], uvr[1], log_win, &prev_dy, &prev_cb, &prev_cr);
                uvr[0] = prev_cb;
                uvr[1] = prev_cr;
                dy_buf[0] = prev_dy;
                x = 4u;
            }
            for (; x + 1u < w; x += 4u) {
                int8_t  cur_dy;
                uint8_t cur_cb, cur_cr;
                lv_v3d_eval_tetra(v3d->table, yr[x], uvr[x], uvr[x + 1u], log_win, &cur_dy, &cur_cb, &cur_cr);
                uvr[x - 2u]            = (uint8_t)(((uint32_t)prev_cb + (uint32_t)cur_cb + 1u) >> 1u);
                uvr[x - 1u]            = (uint8_t)(((uint32_t)prev_cr + (uint32_t)cur_cr + 1u) >> 1u);
                dy_buf[(x >> 1u) - 1u] = (int8_t)(((int32_t)prev_dy + (int32_t)cur_dy) >> 1);
                uvr[x]                 = cur_cb;
                uvr[x + 1u]            = cur_cr;
                dy_buf[x >> 1u]        = cur_dy;
                prev_dy = cur_dy;
                prev_cb = cur_cb;
                prev_cr = cur_cr;
            }
            if (x >= 2u && x - 2u + 1u < w) {
                uvr[x - 2u]            = prev_cb;
                uvr[x - 1u]            = prev_cr;
                dy_buf[(x >> 1u) - 1u] = prev_dy;
            }
#if defined(__aarch64__) && defined(__ARM_NEON)
            lv_v3d_y_row_neon(yr, w, v3d->y1d, dy_buf);
            z52_mem_dcache_clean_inv_nodsb(yr, w);
            z52_mem_dcache_clean_inv_nodsb(uvr, w);
#else
            for (uint32_t x = 0u; x + 1u < w; x += 2u) {
                int8_t d = dy_buf[x >> 1u];
                yr[x]      = lv_v3d_add_sat_u8(v3d->y1d[yr[x]], d);
                yr[x + 1u] = lv_v3d_add_sat_u8(v3d->y1d[yr[x + 1u]], d);
            }
#endif
        }
    }
#if defined(__aarch64__) && defined(__ARM_NEON)
    z52_mem_dsb_sy();
#endif
}

#include "photo_fx.h"
#include "z52_mem.h"

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

/* Pure-RO AArch64 NEON + L1D-Hot Streaming Mist & Film Grain DSP Kernel
 * (ZERO writable .data/.bss; split from features/photo/photo_fx/photo_fx.c). */

#define FX_JPEG_MAX_W         8192u
#define FX_CELL_SHIFT         5u       /* 32x32 pixel downsampling cells */
#define FX_CELL_SIZE          (1u << FX_CELL_SHIFT)
#define FX_MAX_GRID_W         (FX_JPEG_MAX_W >> FX_CELL_SHIFT) /* 256 */
#define FX_BLACK_MIST_THRESH  176u     /* Highlight extraction threshold for Black Mist */

static inline uint8_t fx_clamp_u8(int32_t v) {
    if (v < 0) {
        return 0u;
    }
    if (v > 255) {
        return 255u;
    }
    return (uint8_t)v;
}

static void fx_vblur_row(
    const uint16_t *r_prev, const uint16_t *r_cur, const uint16_t *r_next,
    uint32_t gw, uint16_t *dst) {
    for (uint32_t bx = 0u; bx < gw; bx++) {
        uint32_t v = (uint32_t)r_prev[bx] + ((uint32_t)r_cur[bx] << 1) + (uint32_t)r_next[bx] + 2u;
        dst[bx] = (uint16_t)(v >> 2);
    }
}

/* ---- Unified AArch64 NEON + L1D-Hot Streaming Mist & Film Grain Engine ----
 *
 * Shared by LiveView (slots 53/17) and Still JPEG (slots 0/1). */


/* Zero-mean 512+16 byte signed film grain noise tile in .rodata (16B wrap tail). */
static const int8_t k_fx_grain_tile[528] = {
     -80,   96,  103,  -55,  -66,  -34,   23,    7,  -63,  119,   -6, -114,  124, -107,  103, -125,
      88,  -13,  -92,   97,  103,  112,  111,  -12,  -51,  125,  -93,  -41,  -45,   50,   89,   92,
       5,  -63,   42,   68,  -95,  -55,   52,  102,   17,   88,    5, -115, -115,  125, -101,  -64,
      -4,  -80,  -93,  124,  -59, -126,  -73,  -32,  114,  -76,  -78,   82,  -86, -126,  -45,  -65,
    -112,  -62,   98,   71,  -72,   80,  125, -113,   27,   75,   63,   90,  -12, -101, -119,   62,
     -22,   74,  -67,   37,   94,   98,  -92,   91,  -55,  -55,  -80,  123,  107,    3,  -81,  -83,
    -120, -105,  -55, -108,   36, -112,    7, -116,  -33,  110,   16,   -1,  -77,  -49,   19,  -88,
       5,   47,    1,   32,   -4,   18,   87,  114,  117,   36,  -68,  -56,  -24,  -69,  -28,   57,
    -123,  117, -118,   99,  -91,   14,    2,  111,  121,  -35,  -88,  -50,    8,   -5,    8, -126,
      39,  123,   59,  116,  112,   -2,   36,  -99,   38,   87,  127,  -83, -104,   76, -125,  -17,
    -115,   57,  -76,   24,   76,  -15,   56,   -7,   22,   57, -117,  114,  -12,  114,  -72,    4,
    -125,  -20,   61,  102,  -67,  -63,  -18,   12,   31,    6,   42,  -17,  103,  106,  -30,   66,
     121,  -74,   60,  105,  115,  -41, -124,   83,  -58,   79,    0,   -9,   19,  104,    8,  -86,
     -89,  -64,  -47,   -8,  -84,  -75,    0,   89,  -15,  111, -112,  -94,   50,  -81,  -43,  -69,
     125,  -58,   33, -124,    7,  108,  -20,  -38,   92,   45, -100,  -79,   86,    1,    9,   58,
      98,  114,  -67,  -47,   28,   75,    1,  -69,  -31,  -19,   90,   -6,   18,  -24,  -85,  -89,
      22,    4,  -69,   37,  -54,  -23,  107,   12,   -2,  113,  -87,   65,   80,   84,  -42,   99,
     -65,  -17,  -24,  -36,   45,   70,   68,    9,  -53,   50,  -32,    1, -118,  -43,  107, -123,
      47,   12,  -50,  -24,  101,  -18,  125,  112,  -87,  -23,   92,   24, -101,    1,  -97,   36,
     -84,  -73,   85,   62,   66,   57,   53,   47,   22,   30,   79, -121,  -20,   51,  -91,  -22,
     125,   -3,  -72, -118,   71,  121,   65,  -60,  -45,  -40,  112,   26,   15,  -40,   -1,  -41,
      49,  -79,    3,   59, -124,   26,  -20, -125,  -55,   33, -120,   13,  -37,   58,   32,  -68,
    -124,   40, -119,  -24,   64,  -33, -127, -117,  -91,   50,  -22,   57, -111,  -71,  -87,  115,
      23, -115,   96,  -38,  -58,   20, -102,  -62,   19,  121,   64,   26,   80,   10,  104,   78,
     -28,   79,  125,  -24, -107,  -98,  -11,  -38, -105,  -32,  -87,   42,  124,  118,   -9,   39,
      16,  -17, -112,  -80,   46,  -45, -124,   64,  -31,    1,  -87,  123,   30,  -81,  -20,  -84,
       0,  109,   41,  -49, -122,   82,   54,  -99,   74,  112,  -18,  -60,   51, -101,  -64,  -78,
     -29,  110,   14,  -94,  -14,  120,  -24,   64,  -70,   28,   54,   59,   80,  -94,  100,   97,
      31, -121,   39,    8,   82,  -73,   76,    1,  -57,  111,   14,  -91,   24,   66,  -90,   -9,
     -94, -100,   96,   65,  -67,  117,   61,  -89,  -87,  106,  110,   86,  -41,  -78,  -20,   -2,
      58,   10,  -50,   75,  -93,   28, -121,   -1,    0,  -24,  -21,  -87,   38,  -36,   27,   91,
      67,  -35,   96,  107,   54,  -98,   59,    9,  -74,  -77,   -6,  107,  -10,   18,   57,    8,
     -80,   96,  103,  -55,  -66,  -34,   23,    7,  -63,  119,   -6, -114,  124, -107,  103, -125,
};

static inline uint32_t fx_row_hash_off(uint32_t y, uint32_t seed) {
    uint32_t h = (y * 0x165667B1u) ^ seed;
    h ^= h >> 15;
    h *= 0x85EBCA6Bu;
    return (h >> 16) & 511u;
}

/* Row-level 64B cache maintenance aliases backed by Layer-2 z52_mem.h primitives. */
#define fx_dcache_inv_nodsb       z52_mem_dcache_inv_nodsb
#define fx_dcache_clean_inv_nodsb z52_mem_dcache_clean_inv_nodsb
#define fx_dsb_sy                 z52_mem_dsb_sy

static inline void fx_inv_band(
    const uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t by, uint32_t cell_shift) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t y0 = by << cell_shift;
    uint32_t y1 = y0 + cell_size;
    if (y1 > h) {
        y1 = h;
    }
    for (uint32_t yy = y0; yy < y1; yy++) {
        fx_dcache_inv_nodsb(y_buf + (uint64_t)yy * (uint64_t)stride, w);
    }
    fx_dsb_sy();
}

/* Fast band downsampler for:
 *   - cell_shift=3 (8x8 LV:    4 rows x  8 cols =  32 px/cell -> sum<<3)
 *   - cell_shift=4 (16x16 LV:  4 rows x 16 cols =  64 px/cell -> sum<<2)
 *   - cell_shift=5 (32x32 JPG: 8 rows x 32 cols = 256 px/cell -> sum<<0)
 * Zero division in NEON, followed by 2-pass horizontal [1,2,1]/4 blur. */
static void fx_build_band_row_fast(
    const uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t by, uint32_t gw, uint32_t cell_shift, int is_black_mist, uint16_t *out_row) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t y0 = by << cell_shift;
    uint32_t y1 = y0 + cell_size;
    if (y1 > h) {
        y1 = h;
    }
    uint32_t bx = 0u;

#if defined(__aarch64__) && defined(__ARM_NEON)
    if (y1 - y0 == cell_size && cell_shift == 3u) {
        const uint8_t *r0 = y_buf + (uint64_t)(y0 + 0u) * (uint64_t)stride;
        const uint8_t *r2 = y_buf + (uint64_t)(y0 + 2u) * (uint64_t)stride;
        const uint8_t *r4 = y_buf + (uint64_t)(y0 + 4u) * (uint64_t)stride;
        const uint8_t *r6 = y_buf + (uint64_t)(y0 + 6u) * (uint64_t)stride;
        const uint8x16_t v_thr = vdupq_n_u8(FX_BLACK_MIST_THRESH);

        for (; (bx + 2u) <= gw && ((bx + 2u) << 3) <= w; bx += 2u) {
            uint32_t x0 = bx << 3;
            uint8x16_t v0 = vld1q_u8(r0 + x0);
            uint8x16_t v2 = vld1q_u8(r2 + x0);
            uint8x16_t v4 = vld1q_u8(r4 + x0);
            uint8x16_t v6 = vld1q_u8(r6 + x0);
            if (is_black_mist) {
                uint8x16_t d0 = vqsubq_u8(v0, v_thr);
                uint8x16_t d2 = vqsubq_u8(v2, v_thr);
                uint8x16_t d4 = vqsubq_u8(v4, v_thr);
                uint8x16_t d6 = vqsubq_u8(v6, v_thr);
                v0 = vqaddq_u8(vqaddq_u8(d0, d0), d0);
                v2 = vqaddq_u8(vqaddq_u8(d2, d2), d2);
                v4 = vqaddq_u8(vqaddq_u8(d4, d4), d4);
                v6 = vqaddq_u8(vqaddq_u8(d6, d6), d6);
            }
            uint16x8_t s = vpadalq_u8(vpaddlq_u8(v0), v2);
            s = vpadalq_u8(s, v4);
            s = vpadalq_u8(s, v6);
            /* Each half sums 32 bytes, so even 255 * 32 << 3 fits u16. */
            uint16x4_t sums = vpadd_u16(vget_low_u16(s), vget_high_u16(s));
            sums = vshl_n_u16(vpadd_u16(sums, sums), 3);
            out_row[bx] = vget_lane_u16(sums, 0);
            out_row[bx + 1u] = vget_lane_u16(sums, 1);
        }
    } else if (y1 - y0 == cell_size && (cell_shift == 4u || cell_shift == 5u)) {
        const uint8x16_t v_thr = vdupq_n_u8(FX_BLACK_MIST_THRESH);
        uint32_t y_step = 4u;
        uint32_t q8_shift = (cell_shift == 4u) ? 2u : 0u; /* 64 px -> <<2; 256 px -> <<0 */
        for (; bx < gw && ((bx + 1u) << cell_shift) <= w; bx++) {
            uint32_t x0 = bx << cell_shift;
            uint32x4_t acc32 = vdupq_n_u32(0u);
            for (uint32_t yy = y0; yy < y1; yy += y_step) {
                const uint8_t *row = y_buf + (uint64_t)yy * (uint64_t)stride + x0;
                uint8x16_t v0 = vld1q_u8(row);
                if (is_black_mist) {
                    uint8x16_t d0 = vqsubq_u8(v0, v_thr);
                    v0 = vqaddq_u8(vqaddq_u8(d0, d0), d0);
                }
                uint16x8_t s16 = vpaddlq_u8(v0);
                if (cell_shift == 5u) {
                    uint8x16_t v1 = vld1q_u8(row + 16u);
                    if (is_black_mist) {
                        uint8x16_t d1 = vqsubq_u8(v1, v_thr);
                        v1 = vqaddq_u8(vqaddq_u8(d1, d1), d1);
                    }
                    s16 = vpadalq_u8(s16, v1);
                }
                acc32 = vpadalq_u16(acc32, s16);
            }
            uint64x2_t s64 = vpaddlq_u32(acc32);
            uint32_t sum = (uint32_t)(vgetq_lane_u64(s64, 0) + vgetq_lane_u64(s64, 1));
            uint32_t avg_q8 = sum << q8_shift;
            out_row[bx] = (uint16_t)((avg_q8 > 65280u) ? 65280u : avg_q8);
        }
    }
#endif

    for (; bx < gw; bx++) {
        uint32_t x0 = bx << cell_shift;
        uint32_t x1 = x0 + cell_size;
        if (x1 > w) {
            x1 = w;
        }
        uint32_t sum = 0u;
        uint32_t cnt = 0u;
        uint32_t y_step = (cell_shift == 3u) ? 2u : 4u;
        for (uint32_t yy = y0; yy < y1; yy += y_step) {
            const uint8_t *row = y_buf + (uint64_t)yy * (uint64_t)stride;
            for (uint32_t xx = x0; xx < x1; xx++) {
                uint32_t p = (uint32_t)row[xx];
                if (is_black_mist) {
                    if (p > FX_BLACK_MIST_THRESH) {
                        uint32_t hi = (p - FX_BLACK_MIST_THRESH) * 3u;
                        sum += (hi > 255u) ? 255u : hi;
                    }
                } else {
                    sum += p;
                }
                cnt++;
            }
        }
        if (cnt == 0u) {
            cnt = 1u;
        }
        uint32_t avg_q8 = (sum << 8) / cnt;
        out_row[bx] = (uint16_t)((avg_q8 > 65280u) ? 65280u : avg_q8);
    }

    if (gw > 1u) {
        for (uint32_t pass = 0u; pass < 2u; pass++) {
            uint32_t prev = (uint32_t)out_row[0];
            uint32_t i = 0;
#if defined(__aarch64__) && defined(__ARM_NEON)
            if (cell_shift == 3u) {
                /* Preserve the unfiltered left neighbor across in-place stores.
                 * Round only the second half-add to match (l+2*c+r+2)>>2. */
                uint16x8_t left = vdupq_n_u16((uint16_t)prev);
                for (; i + 8u < gw; i += 8u) {
                    uint16x8_t cur = vld1q_u16(out_row + i);
                    uint16x8_t right = vld1q_u16(out_row + i + 1u);
                    uint16x8_t sides = vhaddq_u16(vextq_u16(left, cur, 7), right);
                    vst1q_u16(out_row + i, vrhaddq_u16(sides, cur));
                    left = cur;
                }
                prev = vgetq_lane_u16(left, 7);
            }
#endif
            for (; i < gw; i++) {
                uint32_t cur = (uint32_t)out_row[i];
                uint32_t nxt = (i + 1u < gw) ? (uint32_t)out_row[i + 1u] : cur;
                out_row[i] = (uint16_t)((prev + (cur << 1) + nxt + 2u) >> 2);
                prev = cur;
            }
        }
    }
}

#if defined(__aarch64__) && defined(__ARM_NEON)
static inline uint8x16_t fx_grain16_neon(
    uint8x16_t p, uint32_t x, uint32_t fine_off, uint32_t clump_off,
    int is_hp5, uint8x8_t v_amp) {
    uint8x16_t inv_p = vmvnq_u8(p);
    uint16x8_t e_lo = vmull_u8(vget_low_u8(p), vget_low_u8(inv_p));
    uint16x8_t e_hi = vmull_high_u8(p, inv_p);
    uint8x16_t env = vuzp2q_u8(vreinterpretq_u8_u16(e_lo), vreinterpretq_u8_u16(e_hi));

    int8x16_t fine = vld1q_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
    int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
    int8x16_t c16 = vcombine_s8(c8, c8);
    int8x16_t clump = vzip1q_s8(c16, c16);
    int8x16_t n = is_hp5
        ? vrhaddq_s8(clump, vrhaddq_s8(clump, fine))
        : vrhaddq_s8(fine, clump);

    int16x8_t sc_lo = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(vget_low_u8(env), v_amp), 4));
    int16x8_t sc_hi = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(vget_high_u8(env), v_amp), 4));
    int16x8_t d_lo = vshrq_n_s16(vmulq_s16(vmovl_s8(vget_low_s8(n)), sc_lo), 9);
    int16x8_t d_hi = vshrq_n_s16(vmulq_s16(vmovl_high_s8(n), sc_hi), 9);

    uint8x8_t out_lo = vqmovun_s16(vaddq_s16(vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(p))), d_lo));
    uint8x8_t out_hi = vqmovun_s16(vaddq_s16(vreinterpretq_s16_u16(vmovl_high_u8(p)), d_hi));
    return vcombine_u8(out_lo, out_hi);
}

/* Interpolate two adjacent 8-pixel cells independently. Retain the original
 * middle anchor and rounding of the 8-wide path. */
static inline uint8x16_t fx_lv_mist16_neon(
    uint8x16_t p, const uint8_t *anchors, uint8x8_t wx, uint8x8_t iwx,
    int black, uint8x8_t alpha) {
    uint8x8_t l = vdup_n_u8(anchors[0]);
    uint8x8_t m = vdup_n_u8(anchors[1]);
    uint8x8_t r = vdup_n_u8(anchors[2]);
    uint16x8_t lo = vmlal_u8(vmull_u8(l, iwx), m, wx);
    uint16x8_t hi = vmlal_u8(vmull_u8(m, iwx), r, wx);
    uint8x16_t bloom = vrshrn_high_n_u16(vrshrn_n_u16(lo, 3), hi, 3);
    if (black) {
        uint8x16_t inv = vmvnq_u8(p);
        lo = vmull_u8(vget_low_u8(inv), vget_low_u8(bloom));
        hi = vmull_high_u8(inv, bloom);
        uint8x16_t t = vuzp2q_u8(vreinterpretq_u8_u16(lo), vreinterpretq_u8_u16(hi));
        lo = vmull_u8(vget_low_u8(t), alpha);
        hi = vmull_u8(vget_high_u8(t), alpha);
        return vaddq_u8(p, vuzp2q_u8(vreinterpretq_u8_u16(lo), vreinterpretq_u8_u16(hi)));
    }
    /* p + floor((bloom-p)*alpha/256), with no intermediate rounding. */
    if (vget_lane_u8(alpha, 0) == 128u) return vhaddq_u8(p, bloom);
    uint8x8_t keep = vsub_u8(vdup_n_u8(0), alpha);
    lo = vmlal_u8(vmull_u8(vget_low_u8(p), keep), vget_low_u8(bloom), alpha);
    hi = vmlal_u8(vmull_u8(vget_high_u8(p), keep), vget_high_u8(bloom), alpha);
    return vuzp2q_u8(vreinterpretq_u8_u16(lo), vreinterpretq_u8_u16(hi));
}
#endif

/* Fast L1D-hot streaming Grain-only pass (NEON 16 px/iter; shared by LiveView & 24 MP JPEG). */
static __attribute__((noinline)) void fx_apply_grain_only_fast(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    int is_hp5, int32_t grain_amp, uint32_t seed) {
#if defined(__aarch64__) && defined(__ARM_NEON)
    const uint8x8_t v_amp = vdup_n_u8((uint8_t)grain_amp);
#endif
    for (uint32_t y = 0u; y < h; y += 2u) {
        uint32_t rows = (y + 1u < h) ? 2u : 1u;
        uint8_t *r0 = y_buf + (uint64_t)y * (uint64_t)stride;
        fx_dcache_inv_nodsb(r0, w);
        if (rows == 2u) {
            fx_dcache_inv_nodsb(r0 + stride, w);
        }
        fx_dsb_sy();

        uint32_t clump_off = fx_row_hash_off(y >> 1, seed ^ 0xA5A55A5Au);
        for (uint32_t ri = 0u; ri < rows; ri++) {
            uint8_t *row = r0 + (uint64_t)ri * (uint64_t)stride;
            uint32_t fine_off = fx_row_hash_off(y + ri, seed);
            uint32_t x = 0u;
#if defined(__aarch64__) && defined(__ARM_NEON)
            for (; x + 16u <= w; x += 16u) {
                uint8x16_t p = vld1q_u8(row + x);
                vst1q_u8(row + x, fx_grain16_neon(p, x, fine_off, clump_off, is_hp5, v_amp));
            }
#endif
            for (; x < w; x++) {
                int32_t p = (int32_t)row[x];
                int32_t env = (p * (255 - p)) >> 8;
                int32_t fine = (int32_t)k_fx_grain_tile[(x + fine_off) & 511u];
                int32_t clump = (int32_t)k_fx_grain_tile[((x >> 1) + clump_off) & 511u];
                int32_t n = is_hp5 ? ((clump * 3 + fine + 2) >> 2) : ((clump + fine + 1) >> 1);
                int32_t sc = (env * grain_amp) >> 4;
                row[x] = fx_clamp_u8(p + ((n * sc) >> 9));
            }
            fx_dcache_clean_inv_nodsb(row, w);
        }
    }
    fx_dsb_sy();
}

#if defined(__aarch64__) && defined(__ARM_NEON)
/* Apply Mist (+ optional fused Grain) to 8 horizontal pixels interpolating b0 -> b1 over 8 px. */
static inline void fx_mist_span8_neon(
    uint8_t *dst, uint32_t x, uint8_t b0_u8, uint8_t b1_u8,
    uint8x8_t v_wx8, uint8x8_t v_iwx8,
    int is_black_mist, int16x8_t v_alpha_s16, uint8x8_t v_alpha_u8,
    int use_grain, int is_hp5, uint8x8_t v_amp,
    uint32_t fine_off, uint32_t clump_off) {
    uint8x8_t b0 = vdup_n_u8(b0_u8);
    uint8x8_t b1 = vdup_n_u8(b1_u8);
    uint8x8_t bloom = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx8), b1, v_wx8), 3);

    uint8x8_t p = vld1_u8(dst);
    int16x8_t out16;
    if (is_black_mist) {
        uint8x8_t t = vshrn_n_u16(vmull_u8(vmvn_u8(p), bloom), 8);
        uint8x8_t add = vshrn_n_u16(vmull_u8(t, v_alpha_u8), 8);
        out16 = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p, add)));
    } else {
        int16x8_t p16 = vreinterpretq_s16_u16(vmovl_u8(p));
        int16x8_t diff = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bloom)), p16);
        out16 = vaddq_s16(p16, vshrq_n_s16(vmulq_s16(diff, v_alpha_s16), 8));
    }

    if (use_grain) {
        uint8x8_t cy = vqmovun_s16(out16);
        uint8x8_t env = vshrn_n_u16(vmull_u8(cy, vmvn_u8(cy)), 8);
        int8x8_t fine = vld1_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
        int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
        int8x8_t clump = vzip1_s8(c8, c8);
        int8x8_t n = is_hp5
            ? vrhadd_s8(clump, vrhadd_s8(clump, fine))
            : vrhadd_s8(fine, clump);
        int16x8_t sc = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env, v_amp), 4));
        out16 = vaddq_s16(out16, vshrq_n_s16(vmulq_s16(vmovl_s8(n), sc), 9));
    }

    vst1_u8(dst, vqmovun_s16(out16));
}

/* Apply Mist (+ optional fused Grain) to 16 horizontal pixels interpolating b0 -> b1 over 16 px. */
static inline void fx_mist_span16_neon(
    uint8_t *dst, uint32_t x, uint8_t b0_u8, uint8_t b1_u8,
    uint8x8_t v_wx_lo, uint8x8_t v_iwx_lo, uint8x8_t v_wx_hi, uint8x8_t v_iwx_hi,
    int is_black_mist, int16x8_t v_alpha_s16, uint8x8_t v_alpha_u8,
    int use_grain, int is_hp5, uint8x8_t v_amp,
    uint32_t fine_off, uint32_t clump_off) {
    uint8x8_t b0 = vdup_n_u8(b0_u8);
    uint8x8_t b1 = vdup_n_u8(b1_u8);
    uint8x8_t bl_lo = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx_lo), b1, v_wx_lo), 4);
    uint8x8_t bl_hi = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx_hi), b1, v_wx_hi), 4);

    uint8x16_t p16 = vld1q_u8(dst);
    uint8x8_t p_lo = vget_low_u8(p16);
    uint8x8_t p_hi = vget_high_u8(p16);

    int16x8_t o_lo, o_hi;
    if (is_black_mist) {
        uint8x8_t t_lo = vshrn_n_u16(vmull_u8(vmvn_u8(p_lo), bl_lo), 8);
        uint8x8_t t_hi = vshrn_n_u16(vmull_u8(vmvn_u8(p_hi), bl_hi), 8);
        uint8x8_t a_lo = vshrn_n_u16(vmull_u8(t_lo, v_alpha_u8), 8);
        uint8x8_t a_hi = vshrn_n_u16(vmull_u8(t_hi, v_alpha_u8), 8);
        o_lo = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p_lo, a_lo)));
        o_hi = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p_hi, a_hi)));
    } else {
        int16x8_t ps_lo = vreinterpretq_s16_u16(vmovl_u8(p_lo));
        int16x8_t ps_hi = vreinterpretq_s16_u16(vmovl_u8(p_hi));
        int16x8_t d_lo  = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bl_lo)), ps_lo);
        int16x8_t d_hi  = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bl_hi)), ps_hi);
        o_lo = vaddq_s16(ps_lo, vshrq_n_s16(vmulq_s16(d_lo, v_alpha_s16), 8));
        o_hi = vaddq_s16(ps_hi, vshrq_n_s16(vmulq_s16(d_hi, v_alpha_s16), 8));
    }

    if (use_grain) {
        uint8x8_t cy_lo = vqmovun_s16(o_lo);
        uint8x8_t cy_hi = vqmovun_s16(o_hi);
        uint8x8_t env_lo = vshrn_n_u16(vmull_u8(cy_lo, vmvn_u8(cy_lo)), 8);
        uint8x8_t env_hi = vshrn_n_u16(vmull_u8(cy_hi, vmvn_u8(cy_hi)), 8);

        int8x16_t fine = vld1q_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
        int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
        int8x16_t c16 = vcombine_s8(c8, c8);
        int8x16_t clump = vzip1q_s8(c16, c16);
        int8x16_t n = is_hp5
            ? vrhaddq_s8(clump, vrhaddq_s8(clump, fine))
            : vrhaddq_s8(fine, clump);

        int16x8_t sc_lo = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env_lo, v_amp), 4));
        int16x8_t sc_hi = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env_hi, v_amp), 4));
        o_lo = vaddq_s16(o_lo, vshrq_n_s16(vmulq_s16(vmovl_s8(vget_low_s8(n)), sc_lo), 9));
        o_hi = vaddq_s16(o_hi, vshrq_n_s16(vmulq_s16(vmovl_high_s8(n), sc_hi), 9));
    }

    vst1q_u8(dst, vcombine_u8(vqmovun_s16(o_lo), vqmovun_s16(o_hi)));
}
#endif

/* Band-streaming Mist and optional Grain. LV uses 8x8 or 16x16 cells, JPEG 32x32. */
static __attribute__((noinline)) void fx_apply_mist_fast(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t cell_shift, int is_black_mist, int32_t mist_alpha,
    int use_grain, int is_hp5, int32_t grain_amp, uint32_t seed) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t cell_mask = cell_size - 1u;
    uint32_t v_shift   = cell_shift + 8u;
    uint32_t v_round   = 1u << (v_shift - 1u);
    uint32_t gw = (w + cell_size - 1u) >> cell_shift;
    uint32_t gh = (h + cell_size - 1u) >> cell_shift;
    if (gw == 0u || gw > FX_MAX_GRID_W || gh == 0u) {
        return;
    }

    uint16_t hrow[3][FX_MAX_GRID_W];
    uint16_t vrow[2][FX_MAX_GRID_W];
    uint8_t  row_bloom[FX_MAX_GRID_W + 2u];

    fx_inv_band(y_buf, w, h, stride, 0u, cell_shift);
    fx_build_band_row_fast(y_buf, w, h, stride, 0u, gw, cell_shift, is_black_mist, hrow[0]);
    if (gh > 1u) {
        fx_inv_band(y_buf, w, h, stride, 1u, cell_shift);
        fx_build_band_row_fast(y_buf, w, h, stride, 1u, gw, cell_shift, is_black_mist, hrow[1]);
    } else {
        for (uint32_t bx = 0u; bx < gw; bx++) {
            hrow[1][bx] = hrow[0][bx];
        }
    }
    fx_vblur_row(hrow[0], hrow[0], hrow[1], gw, vrow[0]);

#if defined(__aarch64__) && defined(__ARM_NEON)
    static const uint8_t k_wx8[8]    = { 0u,  1u,  2u,  3u,  4u,  5u,  6u,  7u};
    static const uint8_t k_iwx8[8]   = { 8u,  7u,  6u,  5u,  4u,  3u,  2u,  1u};
    static const uint8_t k_wx_lo[8]  = { 0u,  1u,  2u,  3u,  4u,  5u,  6u,  7u};
    static const uint8_t k_iwx_lo[8] = {16u, 15u, 14u, 13u, 12u, 11u, 10u,  9u};
    static const uint8_t k_wx_hi[8]  = { 8u,  9u, 10u, 11u, 12u, 13u, 14u, 15u};
    static const uint8_t k_iwx_hi[8] = { 8u,  7u,  6u,  5u,  4u,  3u,  2u,  1u};
    const uint8x8_t v_wx8       = vld1_u8(k_wx8);
    const uint8x8_t v_iwx8      = vld1_u8(k_iwx8);
    const uint8x8_t v_wx_lo     = vld1_u8(k_wx_lo);
    const uint8x8_t v_iwx_lo    = vld1_u8(k_iwx_lo);
    const uint8x8_t v_wx_hi     = vld1_u8(k_wx_hi);
    const uint8x8_t v_iwx_hi    = vld1_u8(k_iwx_hi);
    const int16x8_t v_alpha_s16 = vdupq_n_s16((int16_t)mist_alpha);
    const uint8x8_t v_alpha_u8  = vdup_n_u8((uint8_t)mist_alpha);
    const uint8x8_t v_amp       = vdup_n_u8((uint8_t)grain_amp);
#endif

    for (uint32_t by = 0u; by < gh; by++) {
        uint32_t cur_slot  = by % 3u;
        uint32_t next_slot = (by + 1u) % 3u;
        uint32_t n2_slot   = (by + 2u) % 3u;

        if (by + 2u < gh) {
            fx_inv_band(y_buf, w, h, stride, by + 2u, cell_shift);
            fx_build_band_row_fast(y_buf, w, h, stride, by + 2u, gw, cell_shift, is_black_mist, hrow[n2_slot]);
            fx_vblur_row(hrow[cur_slot], hrow[next_slot], hrow[n2_slot], gw, vrow[(by + 1u) & 1u]);
        } else if (by + 1u < gh) {
            fx_vblur_row(hrow[cur_slot], hrow[next_slot], hrow[next_slot], gw, vrow[(by + 1u) & 1u]);
        } else {
            for (uint32_t bx = 0u; bx < gw; bx++) {
                vrow[(by + 1u) & 1u][bx] = vrow[by & 1u][bx];
            }
        }

        const uint16_t *vr0 = vrow[by & 1u];
        const uint16_t *vr1 = vrow[(by + 1u) & 1u];

        uint32_t y0 = by << cell_shift;
        uint32_t y1 = y0 + cell_size;
        if (y1 > h) {
            y1 = h;
        }

        for (uint32_t y = y0; y < y1; y++) {
            uint8_t *row = y_buf + (uint64_t)y * (uint64_t)stride;
            uint32_t wy  = y - y0;
            uint32_t iwy = cell_size - wy;

            uint32_t col = 0;
#if defined(__aarch64__) && defined(__ARM_NEON)
            if (cell_shift == 3u) {
                for (; col + 8u <= gw; col += 8u) {
                    uint16x8_t a = vld1q_u16(vr0 + col), b = vld1q_u16(vr1 + col);
                    uint32x4_t lo = vmull_n_u16(vget_low_u16(a), (uint16_t)iwy);
                    uint32x4_t hi = vmull_high_n_u16(a, (uint16_t)iwy);
                    lo = vmlal_n_u16(lo, vget_low_u16(b), (uint16_t)wy);
                    hi = vmlal_high_n_u16(hi, b, (uint16_t)wy);
                    uint16x8_t v = vrshrn_high_n_u32(vrshrn_n_u32(lo, 11), hi, 11);
                    vst1_u8(row_bloom + col, vmovn_u16(v));
                }
            }
#endif
            for (uint32_t bx = col; bx < gw; bx++) {
                uint32_t v = ((uint32_t)vr0[bx] * iwy + (uint32_t)vr1[bx] * wy + v_round) >> v_shift;
                row_bloom[bx] = (uint8_t)((v > 255u) ? 255u : v);
            }
            row_bloom[gw] = row_bloom[gw - 1u];

            uint32_t fine_off  = use_grain ? fx_row_hash_off(y, seed) : 0u;
            uint32_t clump_off = use_grain ? fx_row_hash_off(y >> 1, seed ^ 0xA5A55A5Au) : 0u;
            uint32_t x = 0u;

#if defined(__aarch64__) && defined(__ARM_NEON)
            if (cell_shift == 3u) {
                for (; x + 16u <= w; x += 16u) {
                    uint8x16_t p = fx_lv_mist16_neon(vld1q_u8(row + x), row_bloom + (x >> 3),
                                                     v_wx8, v_iwx8, is_black_mist, v_alpha_u8);
                    if (use_grain) p = fx_grain16_neon(p, x, fine_off, clump_off, is_hp5, v_amp);
                    vst1q_u8(row + x, p);
                }
                if (x + 8u <= w) {
                    uint32_t bx = x >> 3;
                    fx_mist_span8_neon(
                        row + x, x, row_bloom[bx], row_bloom[bx + 1u],
                        v_wx8, v_iwx8,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                    x += 8u;
                }
            } else if (cell_shift == 4u) {
                for (uint32_t bx = 0u; x + 16u <= w; x += 16u, bx++) {
                    fx_mist_span16_neon(
                        row + x, x, row_bloom[bx], row_bloom[bx + 1u],
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                }
            } else if (cell_shift == 5u) {
                for (uint32_t bx = 0u; x + 32u <= w; x += 32u, bx++) {
                    uint8_t b0 = row_bloom[bx];
                    uint8_t b1 = row_bloom[bx + 1u];
                    uint8_t bm = (uint8_t)(((uint32_t)b0 + (uint32_t)b1 + 1u) >> 1);
                    fx_mist_span16_neon(
                        row + x, x, b0, bm,
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                    fx_mist_span16_neon(
                        row + x + 16u, x + 16u, bm, b1,
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                }
            }
#endif
            for (; x < w; x++) {
                uint32_t bx0 = x >> cell_shift;
                uint32_t wx  = x & cell_mask;
                uint32_t iwx = cell_size - wx;
                int32_t bloom = (int32_t)(((uint32_t)row_bloom[bx0] * iwx +
                                           (uint32_t)row_bloom[bx0 + 1u] * wx + (cell_size >> 1)) >> cell_shift);
                int32_t p = (int32_t)row[x];
                int32_t out_y;
                if (is_black_mist) {
                    int32_t add = ((((255 - p) * bloom) >> 8) * mist_alpha) >> 8;
                    out_y = p + add;
                } else {
                    out_y = p + ((mist_alpha * (bloom - p)) >> 8);
                }
                if (use_grain) {
                    int32_t cy = (out_y < 0) ? 0 : ((out_y > 255) ? 255 : out_y);
                    int32_t env = (cy * (255 - cy)) >> 8;
                    int32_t fine = (int32_t)k_fx_grain_tile[(x + fine_off) & 511u];
                    int32_t clump = (int32_t)k_fx_grain_tile[((x >> 1) + clump_off) & 511u];
                    int32_t n = is_hp5 ? ((clump * 3 + fine + 2) >> 2) : ((clump + fine + 1) >> 1);
                    int32_t sc = (env * grain_amp) >> 4;
                    out_y += (n * sc) >> 9;
                }
                row[x] = fx_clamp_u8(out_y);
            }
            fx_dcache_clean_inv_nodsb(row, w);
        }
    }
    fx_dsb_sy();
}

void z52_photo_fx_apply_y_plane_shift(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t mist_mode, uint32_t grain_mode, uint32_t seed, uint32_t cell_shift) {
    if (!y_buf || w == 0u || h == 0u || stride < w) {
        return;
    }
    int use_mist = (mist_mode != Z52_PHOTO_FX_MIST_OFF && mist_mode <= Z52_PHOTO_FX_MIST_MAX) ? 1 : 0;
    int is_black_mist = (mist_mode >= Z52_PHOTO_FX_MIST_BLACK_20) ? 1 : 0;
    int32_t mist_alpha = 0;
    switch (mist_mode) {
        case Z52_PHOTO_FX_MIST_WHITE_20: mist_alpha = 51;  break;
        case Z52_PHOTO_FX_MIST_WHITE_35: mist_alpha = 90;  break;
        case Z52_PHOTO_FX_MIST_WHITE_50: mist_alpha = 128; break;
        case Z52_PHOTO_FX_MIST_BLACK_20: mist_alpha = 90;  break;
        case Z52_PHOTO_FX_MIST_BLACK_35: mist_alpha = 155; break;
        case Z52_PHOTO_FX_MIST_BLACK_50: mist_alpha = 220; break;
        default: mist_alpha = 0; break;
    }

    int use_grain = (grain_mode != Z52_PHOTO_FX_GRAIN_OFF && grain_mode <= Z52_PHOTO_FX_GRAIN_MAX) ? 1 : 0;
    int is_hp5 = (grain_mode >= Z52_PHOTO_FX_GRAIN_HP5_LO) ? 1 : 0;
    int32_t grain_amp = 0;
    switch (grain_mode) {
        case Z52_PHOTO_FX_GRAIN_FUJI_LO: grain_amp = 10; break;
        case Z52_PHOTO_FX_GRAIN_FUJI_MD: grain_amp = 18; break;
        case Z52_PHOTO_FX_GRAIN_FUJI_HI: grain_amp = 28; break;
        case Z52_PHOTO_FX_GRAIN_HP5_LO:  grain_amp = 14; break;
        case Z52_PHOTO_FX_GRAIN_HP5_MD:  grain_amp = 24; break;
        case Z52_PHOTO_FX_GRAIN_HP5_HI:  grain_amp = 38; break;
        default: grain_amp = 0; break;
    }

    if (!use_mist && !use_grain) {
        return;
    }
    if (!use_mist) {
        fx_apply_grain_only_fast(y_buf, w, h, stride, is_hp5, grain_amp, seed);
    } else {
        fx_apply_mist_fast(y_buf, w, h, stride, cell_shift, is_black_mist, mist_alpha,
                           use_grain, is_hp5, grain_amp, seed);
    }
}

void z52_photo_fx_apply_y_plane(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t mist_mode, uint32_t grain_mode, uint32_t seed) {
    z52_photo_fx_apply_y_plane_shift(y_buf, w, h, stride, mist_mode, grain_mode, seed, FX_CELL_SHIFT);
}

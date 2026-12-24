#ifndef Z52_CUBE_FIT_INTERNAL_H
#define Z52_CUBE_FIT_INTERNAL_H

#include "z52_cube_fit.h"
#include "z52_str.h"
#include "z52_lut_io.h"

/*
 * Internal helpers shared across the three pure-RO cube-fitting units:
 *   - runtime/codecs/z52_cube_fit.c       : streaming .cube parser, CRC32, 3x3 solver, shared math
 *   - runtime/codecs/z52_cube_fit_video.c : 17^3 YUV 3D LUT baker & .ZVL v3 library I/O
 *   - runtime/codecs/z52_cube_fit_photo.c : MIPU 2A 4-strength OKLab fitter & .ZPL library I/O
 */

/* Shared 16 KiB fitting workspace in the unused upper half of the 128 KiB
 * photo LUT pool (0x0A165B1000..0x0A165B4FFF: after 16x4 KiB live photo slots
 * and the 4 KiB .ZPL staging buffer). Always guarded by Z52_LUT_SCRATCH_LOCK_VA. */
#ifndef Z52_CUBE_FIT_WORK_VA
#define Z52_CUBE_FIT_WORK_VA   (Z52_LUT_PHOTO_POOL_VA + 17u * 4096u)
#endif
#define Z52_CUBE_FIT_WORK_SIZE 16384u

/* Stock 33-node sRGB EOTF table (0..8192) from EXPEED 7 DISP Curve A */
extern const uint16_t z52_cf_srgb_eotf33[33];

static inline float cf_clamp01(float x) {
    return (x < 0.0f) ? 0.0f : ((x > 1.0f) ? 1.0f : x);
}

static inline float cf_fabs(float x) {
    return (x < 0.0f) ? -x : x;
}

static inline int32_t cf_iround(float x) {
    return (x >= 0.0f) ? (int32_t)(x + 0.5f) : (int32_t)(x - 0.5f);
}

static inline float cf_sqrtf(float x) {
    if (x <= 0.0f) return 0.0f;
#if defined(__aarch64__)
    float res;
    __asm__("fsqrt %s0, %s1" : "=w"(res) : "w"(x));
    return res;
#else
    /* Portable Newton-Raphson fallback for host builds */
    union { float f; uint32_t u; } v = { .f = x };
    v.u = (v.u >> 1u) + 0x1FC00000u;
    float y = v.f;
    y = 0.5f * (y + x / y);
    y = 0.5f * (y + x / y);
    y = 0.5f * (y + x / y);
    return y;
#endif
}

/* Fast IEEE-754 cbrt(x) for x >= 0: ~1e-6 accuracy in 2 Newton iterations, zero libm */
static inline float cf_cbrtf(float x) {
    if (x <= 1e-12f) return 0.0f;
    union { float f; uint32_t u; } v = { .f = x };
    v.u = v.u / 3u + 0x2A517D3Cu;
    float y = v.f;
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    return y;
}


/* Fast piecewise-linear sRGB EOTF using z52_cf_srgb_eotf33 (zero powf, <0.0003 error) */
static inline float cf_srgb_eotf(float v) {
    v = cf_clamp01(v);
    float p = v * 32.0f;
    uint32_t i = (uint32_t)p;
    if (i >= 32u) return 1.0f;
    float f = p - (float)i;
    return ((float)z52_cf_srgb_eotf33[i] + ((float)z52_cf_srgb_eotf33[i + 1u] - (float)z52_cf_srgb_eotf33[i]) * f) * (1.0f / 8192.0f);
}

/* Fast sRGB OETF via binary search on z52_cf_srgb_eotf33 (exact inverse of cf_srgb_eotf!) */
static inline float cf_srgb_oetf(float lin) {
    lin = cf_clamp01(lin);
    float y = lin * 8192.0f;
    uint32_t lo = 0u, hi = 32u;
    while (hi - lo > 1u) {
        uint32_t mid = (lo + hi) >> 1u;
        if (y < (float)z52_cf_srgb_eotf33[mid]) hi = mid;
        else lo = mid;
    }
    float y0 = (float)z52_cf_srgb_eotf33[lo];
    float dy = (float)z52_cf_srgb_eotf33[hi] - y0;
    float t = (dy > 1e-5f) ? ((y - y0) / dy) : 0.0f;
    return ((float)lo + t) * (1.0f / 32.0f);
}

typedef struct cf_oklab {
    float L, a, b;
} cf_oklab_t;

static inline cf_oklab_t cf_srgb_to_oklab(float r, float g, float b) {
    float lr = cf_srgb_eotf(r);
    float lg = cf_srgb_eotf(g);
    float lb = cf_srgb_eotf(b);
    float l = 0.41222147f * lr + 0.53633254f * lg + 0.05144599f * lb;
    float m = 0.21190350f * lr + 0.68069955f * lg + 0.10739696f * lb;
    float s = 0.08830246f * lr + 0.28171884f * lg + 0.62997870f * lb;
    float l_ = cf_cbrtf(l);
    float m_ = cf_cbrtf(m);
    float s_ = cf_cbrtf(s);
    cf_oklab_t o;
    o.L = 0.21045426f * l_ + 0.79361779f * m_ - 0.00407205f * s_;
    o.a = 1.97799850f * l_ - 2.42859221f * m_ + 0.45059371f * s_;
    o.b = 0.02590404f * l_ + 0.78277177f * m_ - 0.80867577f * s_;
    return o;
}

static inline float cf_oklab_dist(cf_oklab_t x, cf_oklab_t y) {
    float dL = x.L - y.L;
    float da = x.a - y.a;
    float db = x.b - y.b;
    return cf_sqrtf(dL * dL + da * da + db * db);
}

static inline void cf_rgb_to_ycbcr(float r, float g, float b, float *y, float *cb, float *cr) {
    *y  = (0.299f * r + 0.587f * g + 0.114f * b) * 255.0f;
    *cb = 128.0f + (-0.168736f * r - 0.331264f * g + 0.5f * b) * 255.0f;
    *cr = 128.0f + (0.5f * r - 0.418688f * g - 0.081312f * b) * 255.0f;
}

static inline void cf_ycbcr_to_rgb(float y, float cb, float cr, float *r, float *g, float *b) {
    float u = cb - 128.0f;
    float v = cr - 128.0f;
    *r = cf_clamp01((y + 1.402f * v) * (1.0f / 255.0f));
    *g = cf_clamp01((y - 0.344136f * u - 0.714136f * v) * (1.0f / 255.0f));
    *b = cf_clamp01((y + 1.772f * u) * (1.0f / 255.0f));
}


/* Shared compiled helpers in runtime/z52_cube_fit.c */
void     z52_cf_copy_bytes(void *dst, const void *src, uint32_t len);
uint32_t z52_cf_crc32(const uint8_t *data, uint32_t len);
int      z52_cf_solve3x3(const float A[3][3], const float b[3], float out[3]);
void     z52_cf_eval_rgb17(const uint8_t *rgb17, float r, float g, float b,
                           float *or_, float *og, float *ob);
int32_t  z52_cf_stream_parse_cube(
    const char              *sub_dir,
    const z52_fs_dir_item_t *item,
    char                     drive,
    uint8_t                 *rgb17_out,
    char                    *title_out,
    uint32_t                 title_cap,
    uint16_t                *size_out);
void     z52_cf_choose_name(
    const char *cube_title,
    const char *filename,
    char       *name_out,
    uint32_t    name_cap,
    char       *short_out,
    uint32_t    short_cap);

#endif /* Z52_CUBE_FIT_INTERNAL_H */

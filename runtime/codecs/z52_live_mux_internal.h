#ifndef Z52_LIVE_MUX_INTERNAL_H
#define Z52_LIVE_MUX_INTERNAL_H

#include "z52_live_mux.h"

#define MUX_TAG(a, b, c, d) \
    (((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | ((uint32_t)(c) << 8) | (uint32_t)(d))

static inline void mux_copy(void *dst, const void *src, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    uint32_t i = 0u;
    if ((((uintptr_t)d | (uintptr_t)s) & 7u) == 0u) {
        uint64_t *d64 = (uint64_t *)(void *)d;
        const uint64_t *s64 = (const uint64_t *)(const void *)s;
        uint32_t n64 = n >> 3;
        uint32_t k = 0u;
        for (; k + 4u <= n64; k += 4u) {
            uint64_t a = s64[k], b = s64[k + 1u], c = s64[k + 2u], e = s64[k + 3u];
            d64[k] = a; d64[k + 1u] = b; d64[k + 2u] = c; d64[k + 3u] = e;
        }
        for (; k < n64; k++) d64[k] = s64[k];
        i = n64 << 3;
    }
    for (; i < n; i++) d[i] = s[i];
}

static inline void mux_zero(void *dst, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n--) *d++ = 0u;
}

static inline uint32_t mux_strlen(const char *s) {
    uint32_t n = 0u;
    while (s[n]) n++;
    return n;
}

static inline void mux_put_be(uint8_t *p, uint32_t v, uint32_t n) {
    while (n--) {
        p[n] = (uint8_t)(v & 0xFFu);
        v >>= 8;
    }
}

static inline void mux_put_le(uint8_t *p, uint32_t v, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        p[i] = (uint8_t)(v & 0xFFu);
        v >>= 8;
    }
}

static inline uint32_t mux_get_u(const uint8_t *p, uint32_t n, int big) {
    uint32_t v = 0u;
    for (uint32_t i = 0u; i < n; i++) {
        v |= (uint32_t)p[i] << (big ? 8u * (n - 1u - i) : 8u * i);
    }
    return v;
}

static inline void mux_put_u(uint8_t *p, uint32_t v, uint32_t n, int big) {
    if (big) mux_put_be(p, v, n);
    else mux_put_le(p, v, n);
}

/* ---- Buffered writer ---- */
typedef struct mux_out {
    const z52_live_io_ops_t *io;
    int      fd;
    uint8_t *buf;
    uint32_t cap;
    uint32_t used;
    int      ok;
} mux_out_t;

/* ---- ISO BMFF / QuickTime box builder ---- */
typedef struct mux_box {
    uint8_t *b;
    uint32_t n;
    uint32_t cap;
} mux_box_t;

/* ---- Annex-B NAL parser ---- */
typedef struct mux_nal {
    const uint8_t *ptr;
    uint32_t       len;
} mux_nal_t;

typedef struct mux_sample {
    uint32_t first_nal;
    uint32_t nal_count;
    uint32_t bytes;
    uint32_t dur_ticks;
    uint32_t is_idr;
} mux_sample_t;

typedef struct mux_parsed {
    mux_nal_t    *nals;
    mux_sample_t *samples;
    mux_nal_t     vps;
    mux_nal_t     sps;
    mux_nal_t     pps;
    uint32_t      nal_count;
    uint32_t      sample_count;
    uint32_t      video_payload;
    uint32_t      total_ticks;
    uint32_t      press_ticks;
} mux_parsed_t;

/* Shared core primitives implemented in z52_live_mux.c */
void z52_live_mux_out_flush(mux_out_t *o);
void z52_live_mux_out_write(mux_out_t *o, const void *src, uint32_t n);
void z52_live_mux_write_nal_stream(mux_out_t *o, const mux_parsed_t *m);

void z52_live_mux_bw(mux_box_t *o, uint32_t v, uint32_t n);
void z52_live_mux_bw0(mux_box_t *o, uint32_t n);
void z52_live_mux_bbytes(mux_box_t *o, const void *p, uint32_t n);
uint32_t z52_live_mux_bopen(mux_box_t *o, uint32_t tag);
void z52_live_mux_bclose(mux_box_t *o, uint32_t at);
void z52_live_mux_bmatrix(mux_box_t *o, uint32_t turn);

int z52_live_mux_parse_hevc_aus(const z52_live_au_t *aus, uint32_t count,
                                uint64_t press_pts_us,
                                mux_parsed_t *m,
                                mux_nal_t *nal_buf, uint32_t max_nals,
                                mux_sample_t *samp_buf, uint32_t max_samps);

void z52_live_mux_write_video_trak(mux_box_t *o, const mux_parsed_t *m,
                                   uint32_t width, uint32_t height,
                                   uint32_t turn, uint32_t mdat_data_off,
                                   int is_apple_mov);

#endif /* Z52_LIVE_MUX_INTERNAL_H */

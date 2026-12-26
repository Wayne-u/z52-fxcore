/*
 * Layer 2 (runtime/codecs/): Pure-RO Nikon Z5 II container helpers:
 *   1. HEVC SPS conformance_window cropper (e.g. 1280x864 -> 1280x852)
 *   2. Exact HEVC SPS PTL -> 23-byte hvcC configuration parser
 *   3. Nikon udta/NCDT emitter (NCHD + NCTG + 4x 4:2:2 baseline JPEGs + NCDB)
 *
 * Pure-RO (zero writable .data/.bss, zero libc, zero runtime/ui dependency,
 * low stack footprint: all large buffers live in caller-provided scratch).
 */
#include "z52_live_mux_internal.h"

#define SPS_MAX_BYTES 1024u

typedef struct sps_rd {
    const uint8_t *p;
    uint32_t       pos;
    uint32_t       end;
    int            bad;
} sps_rd_t;

static inline uint32_t sps_bit_at(const uint8_t *p, uint32_t bit) {
    return (uint32_t)((p[bit >> 3] >> (7u - (bit & 7u))) & 1u);
}

static uint32_t sps_rbits(sps_rd_t *r, uint32_t n) {
    uint32_t v = 0u;
    if (n > 32u || r->pos > r->end || n > r->end - r->pos) {
        r->bad = 1;
        return 0u;
    }
    while (n--) {
        v = (v << 1) | sps_bit_at(r->p, r->pos++);
    }
    return v;
}

static uint32_t sps_rue(sps_rd_t *r) {
    uint32_t z = 0u;
    while (!r->bad && !sps_rbits(r, 1u)) {
        if (++z > 24u) {
            r->bad = 1;
            return 0u;
        }
    }
    return r->bad ? 0u : (((1u << z) - 1u) + sps_rbits(r, z));
}

static inline void sps_pbit(uint8_t *p, uint32_t *pos, uint32_t b) {
    if (b) p[*pos >> 3] |= (uint8_t)(0x80u >> (*pos & 7u));
    (*pos)++;
}

static void sps_pue(uint8_t *p, uint32_t *pos, uint32_t v) {
    uint32_t x = v + 1u;
    uint32_t n = 0u;
    while ((x >> n) > 1u) n++;
    for (uint32_t i = 0u; i < n; i++) sps_pbit(p, pos, 0u);
    for (int i = (int)n; i >= 0; i--) sps_pbit(p, pos, (x >> (uint32_t)i) & 1u);
}

static int sps_unescape(const uint8_t *nal, uint32_t n, uint8_t *rbsp, uint32_t *out_len) {
    uint32_t zeros = 0u, k = 0u;
    for (uint32_t i = 2u; i < n; i++) {
        uint8_t v = nal[i];
        if (zeros == 2u && v <= 3u) {
            if (v != 3u) return -1;
            zeros = 0u;
            continue;
        }
        if (k >= SPS_MAX_BYTES) return -1;
        rbsp[k++] = v;
        zeros = (v == 0u) ? (zeros + 1u) : 0u;
    }
    *out_len = k;
    return 0;
}

/* Patch HEVC SPS conformance_window_flag/offsets to crop coded W x H to target_w x target_h.
 * scratch_3k must be at least 3072 bytes (3 x 1024B). */
int z52_live_hevc_sps_crop(const uint8_t *nal, uint32_t n,
                           uint32_t target_w, uint32_t target_h,
                           uint8_t *out, uint32_t cap, uint32_t *out_len,
                           uint8_t *scratch_3k) {
    if (!nal || !out || !out_len || !scratch_3k || n < 4u || n > SPS_MAX_BYTES) return -1;
    if (((nal[0] >> 1) & 63u) != 33u || (nal[0] & 0x81u) != 0u || (nal[1] & 7u) != 1u) return -1;

    uint8_t *rbsp = scratch_3k;
    uint8_t *o    = scratch_3k + SPS_MAX_BYTES;
    uint8_t *ebsp = scratch_3k + 2u * SPS_MAX_BYTES;
    uint32_t size = 0u;
    if (sps_unescape(nal, n, rbsp, &size) != 0 || size < 14u || rbsp[size - 1u] == 0u) return -1;

    uint32_t bits = size * 8u;
    while (bits > 0u && !sps_bit_at(rbsp, bits - 1u)) bits--;
    if (bits < 112u) return -1;

    sps_rd_t r = { rbsp, 0u, bits - 1u, 0 };
    (void)sps_rbits(&r, 4u);
    uint32_t sub = sps_rbits(&r, 3u);
    (void)sps_rbits(&r, 1u);
    if (sub > 6u) return -1;
    (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 32u); /* 96b PTL */
    uint8_t pp[8], lp[8];
    for (uint32_t i = 0u; i < 8u; i++) { pp[i] = 0u; lp[i] = 0u; }
    for (uint32_t i = 0u; i < sub; i++) {
        pp[i] = (uint8_t)sps_rbits(&r, 1u);
        lp[i] = (uint8_t)sps_rbits(&r, 1u);
    }
    if (sub) {
        for (uint32_t i = sub; i < 8u; i++) (void)sps_rbits(&r, 2u);
    }
    for (uint32_t i = 0u; i < sub; i++) {
        if (pp[i]) { (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 24u); }
        if (lp[i]) (void)sps_rbits(&r, 8u);
    }
    (void)sps_rue(&r);
    uint32_t chroma = sps_rue(&r);
    uint32_t coded_w = sps_rue(&r);
    uint32_t coded_h = sps_rue(&r);
    if (r.bad || chroma != 1u || target_w > coded_w || target_h > coded_h ||
        ((coded_w - target_w) & 1u) != 0u || ((coded_h - target_h) & 1u) != 0u ||
        (coded_w - target_w) >= 64u || (coded_h - target_h) >= 64u) {
        return -1;
    }

    uint32_t start = r.pos;
    uint32_t off[4] = { 0u, 0u, 0u, 0u };
    if (sps_rbits(&r, 1u)) {
        for (uint32_t i = 0u; i < 4u; i++) off[i] = sps_rue(&r);
    }
    uint32_t tail = r.pos;
    uint32_t dl = sps_rue(&r);
    uint32_t dc = sps_rue(&r);
    if (r.bad || dl != 0u || dc != 0u) return -1;

    uint32_t want_r = (coded_w - target_w) / 2u;
    uint32_t want_b = (coded_h - target_h) / 2u;
    if (off[0] == 0u && off[2] == 0u && off[1] == want_r && off[3] == want_b) {
        if (cap < n) return -1;
        z52_mem_copy64(out, nal, n);
        *out_len = n;
        return 0;
    }
    if (off[0] || off[1] || off[2] || off[3]) return -1;

    if (start + 32u > SPS_MAX_BYTES * 8u) return -1;
    z52_mem_zero(o, SPS_MAX_BYTES);
    uint32_t pos = 0u;
    for (uint32_t i = 0u; i < start; i++) sps_pbit(o, &pos, sps_bit_at(rbsp, i));
    if (want_r || want_b) {
        sps_pbit(o, &pos, 1u);
        sps_pue(o, &pos, 0u);
        sps_pue(o, &pos, want_r);
        sps_pue(o, &pos, 0u);
        sps_pue(o, &pos, want_b);
    } else {
        sps_pbit(o, &pos, 0u);
    }
    if (pos + (bits - tail) > SPS_MAX_BYTES * 8u) return -1;
    for (uint32_t i = tail; i < bits; i++) sps_pbit(o, &pos, sps_bit_at(rbsp, i));

    uint32_t len = 2u, zeros = 0u;
    ebsp[0] = nal[0];
    ebsp[1] = nal[1];
    uint32_t o_bytes = (pos + 7u) / 8u;
    for (uint32_t i = 0u; i < o_bytes; i++) {
        uint8_t v = o[i];
        if (zeros == 2u && v <= 3u) {
            if (len >= SPS_MAX_BYTES) return -1;
            ebsp[len++] = 3u;
            zeros = 0u;
        }
        if (len >= SPS_MAX_BYTES) return -1;
        ebsp[len++] = v;
        zeros = (v == 0u) ? (zeros + 1u) : 0u;
    }
    if (cap < len) return -1;
    z52_mem_copy64(out, ebsp, len);
    *out_len = len;
    return 0;
}

/* Parse actual profile/tier/compatibility/constraints/level from SPS into 23-byte hvcC header.
 * scratch_1k must be at least 1024 bytes. */
int z52_live_hevc_parse_ptl(const uint8_t *sps_nal, uint32_t sps_len,
                            uint8_t out_hvcc[23], uint8_t *scratch_1k) {
    if (!sps_nal || !out_hvcc || !scratch_1k || sps_len < 16u || sps_len > SPS_MAX_BYTES) return -1;
    uint32_t n = 0u;
    if (sps_unescape(sps_nal, sps_len, scratch_1k, &n) != 0 || n < 13u) return -1;

    sps_rd_t r = { scratch_1k, 0u, n * 8u, 0 };
    (void)sps_rbits(&r, 4u);
    uint32_t sub = sps_rbits(&r, 3u);
    uint32_t nested = sps_rbits(&r, 1u);
    if (r.bad || sub > 6u) return -1;

    z52_mem_zero(out_hvcc, 23u);
    out_hvcc[0] = 1u;
    z52_mem_copy64(out_hvcc + 1u, scratch_1k + 1u, 12u);
    r.pos += 96u;

    uint8_t pp[8], lp[8];
    for (uint32_t i = 0u; i < 8u; i++) { pp[i] = 0u; lp[i] = 0u; }
    for (uint32_t i = 0u; i < sub; i++) {
        pp[i] = (uint8_t)sps_rbits(&r, 1u);
        lp[i] = (uint8_t)sps_rbits(&r, 1u);
    }
    if (sub) {
        for (uint32_t i = sub; i < 8u; i++) (void)sps_rbits(&r, 2u);
    }
    for (uint32_t i = 0u; i < sub; i++) {
        if (pp[i]) { (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 32u); (void)sps_rbits(&r, 24u); }
        if (lp[i]) (void)sps_rbits(&r, 8u);
    }
    (void)sps_rue(&r);
    uint32_t chroma = sps_rue(&r);
    if (chroma == 3u) (void)sps_rbits(&r, 1u);
    (void)sps_rue(&r); (void)sps_rue(&r); /* width, height */
    if (sps_rbits(&r, 1u)) {
        (void)sps_rue(&r); (void)sps_rue(&r); (void)sps_rue(&r); (void)sps_rue(&r);
    }
    uint32_t luma_d = sps_rue(&r);
    uint32_t chroma_d = sps_rue(&r);
    if (r.bad || chroma > 3u || luma_d > 7u || chroma_d > 7u) return -1;

    out_hvcc[13] = 0xF0u;
    out_hvcc[14] = 0x00u;
    out_hvcc[15] = 0xFCu;
    out_hvcc[16] = (uint8_t)(0xFCu | chroma);
    out_hvcc[17] = (uint8_t)(0xF8u | luma_d);
    out_hvcc[18] = (uint8_t)(0xF8u | chroma_d);
    out_hvcc[19] = 0x00u;
    out_hvcc[20] = 0x00u;
    out_hvcc[21] = (uint8_t)(((sub + 1u) << 3) | (nested << 2) | 3u);
    out_hvcc[22] = 3u; /* 3 arrays: VPS, SPS, PPS */
    return 0;
}

/* =========================================================================
 * Compact Pure-RO 4:2:2 Baseline JPEG Encoder for Nikon udta/NCDT Previews
 * (Zero heap, zero static writable data, < 512 B stack: state in scratch_8k)
 * ========================================================================= */

static const uint8_t k_zigzag[64] = {
     0,  1,  8, 16,  9,  2,  3, 10, 17, 24, 32, 25, 18, 11,  4,  5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13,  6,  7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63
};

static const uint8_t k_base_q[2][64] = {
    { 16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
      14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
      18, 22, 37, 56, 68,109,103, 77, 24, 35, 55, 64, 81,104,113, 92,
      49, 64, 78, 87,103,121,120,101, 72, 92, 95, 98,112,100,103, 99 },
    { 17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99,
      24, 26, 56, 99, 99, 99, 99, 99, 47, 66, 99, 99, 99, 99, 99, 99,
      99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
      99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99 }
};

static const uint8_t k_dc_bits[16] = { 0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0 };
static const uint8_t k_ac_bits[16] = { 0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7d };
static const uint8_t k_ac_vals[162] = {
    0x01,0x02,0x03,0x00,0x04,0x11,0x05,0x12,0x21,0x31,0x41,0x06,0x13,0x51,0x61,0x07,0x22,0x71,
    0x14,0x32,0x81,0x91,0xa1,0x08,0x23,0x42,0xb1,0xc1,0x15,0x52,0xd1,0xf0,0x24,0x33,0x62,0x72,
    0x82,0x09,0x0a,0x16,0x17,0x18,0x19,0x1a,0x25,0x26,0x27,0x28,0x29,0x2a,0x34,0x35,0x36,0x37,
    0x38,0x39,0x3a,0x43,0x44,0x45,0x46,0x47,0x48,0x49,0x4a,0x53,0x54,0x55,0x56,0x57,0x58,0x59,
    0x5a,0x63,0x64,0x65,0x66,0x67,0x68,0x69,0x6a,0x73,0x74,0x75,0x76,0x77,0x78,0x79,0x7a,0x83,
    0x84,0x85,0x86,0x87,0x88,0x89,0x8a,0x92,0x93,0x94,0x95,0x96,0x97,0x98,0x99,0x9a,0xa2,0xa3,
    0xa4,0xa5,0xa6,0xa7,0xa8,0xa9,0xaa,0xb2,0xb3,0xb4,0xb5,0xb6,0xb7,0xb8,0xb9,0xba,0xc2,0xc3,
    0xc4,0xc5,0xc6,0xc7,0xc8,0xc9,0xca,0xd2,0xd3,0xd4,0xd5,0xd6,0xd7,0xd8,0xd9,0xda,0xe1,0xe2,
    0xe3,0xe4,0xe5,0xe6,0xe7,0xe8,0xe9,0xea,0xf1,0xf2,0xf3,0xf4,0xf5,0xf6,0xf7,0xf8,0xf9,0xfa
};

typedef struct jenc {
    uint8_t *dst;
    uint32_t pos;
    uint32_t cap;
    uint64_t acc;
    int      bits;
    int      failed;
    uint16_t dc_code[12], ac_code[256];
    uint8_t  dc_size[12], ac_size[256];
    uint16_t qz[2][64];
    uint32_t qz_recip[2][64];
    int16_t  sx_y[1936];
    int16_t  sx_c[968];
} jenc_t;

_Static_assert(sizeof(jenc_t) <= MUX_NIKON_SCR_BYTES, "jenc_t exceeds MUX_NIKON_SCR_BYTES");

static inline void j_byte(jenc_t *e, uint32_t v) {
    if (e->pos >= e->cap) { e->failed = 1; return; }
    e->dst[e->pos++] = (uint8_t)v;
}

static inline void j_bytes(jenc_t *e, const uint8_t *p, uint32_t n) {
    if (e->pos + n > e->cap) { e->failed = 1; return; }
    z52_mem_copy64(e->dst + e->pos, p, n);
    e->pos += n;
}

static inline void j_marker(jenc_t *e, uint32_t m, uint32_t payload) {
    j_byte(e, 0xFFu);
    j_byte(e, m);
    j_byte(e, (payload + 2u) >> 8);
    j_byte(e, (payload + 2u) & 0xFFu);
}

static inline void j_flush_bits(jenc_t *e) {
    while (e->bits >= 8) {
        uint32_t v = (uint32_t)(e->acc >> (e->bits - 8)) & 0xFFu;
        e->bits -= 8;
        j_byte(e, v);
        if (v == 0xFFu) j_byte(e, 0u);
    }
}

static inline void j_put_bits(jenc_t *e, uint32_t code, int n) {
    e->acc = (e->acc << n) | (code & ((1u << n) - 1u));
    e->bits += n;
    if (e->bits >= 24) j_flush_bits(e);
}

static void j_build_huff(const uint8_t *bits, const uint8_t *vals, uint32_t count,
                         uint16_t *code, uint8_t *size) {
    uint32_t k = 0u, c = 0u;
    for (uint32_t len = 1u; len <= 16u; len++) {
        for (uint32_t i = 0u; i < bits[len - 1u] && k < count; i++, k++) {
            uint32_t v = vals ? (uint32_t)vals[k] : k;
            code[v] = (uint16_t)c++;
            size[v] = (uint8_t)len;
        }
        c <<= 1;
    }
}

#define J_MUL(v, c)     ((v) * (int32_t)(c))
#define J_DESCALE(v, n) (((v) + (1 << ((n) - 1))) >> (n))

static void j_fdct_row(int32_t *p) {
    int32_t p0 = p[0], p1 = p[1], p2 = p[2], p3 = p[3], p4 = p[4], p5 = p[5], p6 = p[6], p7 = p[7];
    if (((p0 ^ p1) | (p0 ^ p2) | (p0 ^ p3) | (p0 ^ p4) | (p0 ^ p5) | (p0 ^ p6) | (p0 ^ p7)) == 0) {
        p[0] = p0 * 32;
        p[1] = 0; p[2] = 0; p[3] = 0; p[4] = 0; p[5] = 0; p[6] = 0; p[7] = 0;
        return;
    }
    int32_t t0 = p0 + p7, t7 = p0 - p7, t1 = p1 + p6, t6 = p1 - p6;
    int32_t t2 = p2 + p5, t5 = p2 - p5, t3 = p3 + p4, t4 = p3 - p4;
    int32_t t10 = t0 + t3, t13 = t0 - t3, t11 = t1 + t2, t12 = t1 - t2;
    p[0] = (t10 + t11) * 4;
    p[4] = (t10 - t11) * 4;
    int32_t z1 = J_MUL(t12 + t13, 4433);
    p[2] = J_DESCALE(z1 + J_MUL(t13, 6270), 11);
    p[6] = J_DESCALE(z1 - J_MUL(t12, 15137), 11);
    int32_t z2, z3, z4, z5;
    z1 = t4 + t7; z2 = t5 + t6; z3 = t4 + t6; z4 = t5 + t7; z5 = J_MUL(z3 + z4, 9633);
    t4 = J_MUL(t4, 2446); t5 = J_MUL(t5, 16819); t6 = J_MUL(t6, 25172); t7 = J_MUL(t7, 12299);
    z1 = J_MUL(z1, -7373); z2 = J_MUL(z2, -20995); z3 = J_MUL(z3, -16069) + z5; z4 = J_MUL(z4, -3196) + z5;
    p[7] = J_DESCALE(t4 + z1 + z3, 11);
    p[5] = J_DESCALE(t5 + z2 + z4, 11);
    p[3] = J_DESCALE(t6 + z2 + z3, 11);
    p[1] = J_DESCALE(t7 + z1 + z4, 11);
}

static void j_fdct_col(int32_t *p) {
    int32_t p0 = p[0], p1 = p[8], p2 = p[16], p3 = p[24], p4 = p[32], p5 = p[40], p6 = p[48], p7 = p[56];
    if ((p0 | p1 | p2 | p3 | p4 | p5 | p6 | p7) == 0) return;
    int32_t t0 = p0 + p7, t7 = p0 - p7, t1 = p1 + p6, t6 = p1 - p6;
    int32_t t2 = p2 + p5, t5 = p2 - p5, t3 = p3 + p4, t4 = p3 - p4;
    int32_t t10 = t0 + t3, t13 = t0 - t3, t11 = t1 + t2, t12 = t1 - t2;
    p[0]  = J_DESCALE(t10 + t11, 2);
    p[32] = J_DESCALE(t10 - t11, 2);
    int32_t z1 = J_MUL(t12 + t13, 4433);
    p[16] = J_DESCALE(z1 + J_MUL(t13, 6270), 15);
    p[48] = J_DESCALE(z1 - J_MUL(t12, 15137), 15);
    int32_t z2, z3, z4, z5;
    z1 = t4 + t7; z2 = t5 + t6; z3 = t4 + t6; z4 = t5 + t7; z5 = J_MUL(z3 + z4, 9633);
    t4 = J_MUL(t4, 2446); t5 = J_MUL(t5, 16819); t6 = J_MUL(t6, 25172); t7 = J_MUL(t7, 12299);
    z1 = J_MUL(z1, -7373); z2 = J_MUL(z2, -20995); z3 = J_MUL(z3, -16069) + z5; z4 = J_MUL(z4, -3196) + z5;
    p[56] = J_DESCALE(t4 + z1 + z3, 15);
    p[40] = J_DESCALE(t5 + z2 + z4, 15);
    p[24] = J_DESCALE(t6 + z2 + z3, 15);
    p[8]  = J_DESCALE(t7 + z1 + z4, 15);
}

static inline uint32_t j_mag(int32_t v) {
    uint32_t a = (uint32_t)(v < 0 ? -v : v);
    return a ? (32u - (uint32_t)__builtin_clz(a)) : 0u;
}

static inline void j_emit_dc_only(jenc_t *e, int32_t v, int32_t *dc) {
    int32_t diff = v - *dc;
    *dc = v;
    uint32_t s = j_mag(diff);
    j_put_bits(e, e->dc_code[s], (int)e->dc_size[s]);
    if (s) j_put_bits(e, (uint32_t)(diff < 0 ? diff - 1 : diff), (int)s);
    j_put_bits(e, e->ac_code[0], (int)e->ac_size[0]);
}

static void j_block_encode(jenc_t *e, const uint8_t *const rows[8], int row_state,
                           const int16_t *sx, uint32_t table, int32_t *dc) {
    int sx_out = (sx[0] < 0 && sx[7] < 0);
    if (sx_out || row_state == 0) {
        int32_t dc_val = 0;
        if (table == 0u) {
            int32_t q0 = (int32_t)e->qz[0][0], half0 = q0 >> 1;
            uint32_t a = 64u * 128u;
            dc_val = -(int32_t)(((uint64_t)((a + (uint32_t)half0) >> 3) * e->qz_recip[0][0]) >> 31);
        }
        j_emit_dc_only(e, dc_val, dc);
        return;
    }

    int32_t d[64];
    int32_t def_s = table ? 0 : -128;
    for (uint32_t y = 0u; y < 8u; y++) {
        const uint8_t *r = rows[y];
        int32_t *dp = d + y * 8u;
        if (y > 0u && r == rows[y - 1u]) {
            const int32_t *sp = dp - 8u;
            for (uint32_t x = 0u; x < 8u; x++) dp[x] = sp[x];
        } else if (!r) {
            dp[0] = def_s * 32;
            for (uint32_t x = 1u; x < 8u; x++) dp[x] = 0;
        } else {
            for (uint32_t x = 0u; x < 8u; x++) {
                int16_t s = sx[x];
                dp[x] = (s >= 0) ? ((int32_t)r[s] - 128) : def_s;
            }
            j_fdct_row(dp);
        }
    }
    for (uint32_t i = 0u; i < 8u; i++) j_fdct_col(d + i);

    const uint16_t *qz = e->qz[table];
    const uint32_t *qr = e->qz_recip[table];
    {
        int32_t q = (int32_t)qz[0], half = q >> 1, v = d[0];
        uint32_t a = (uint32_t)(v < 0 ? -v : v);
        int32_t qv = (int32_t)(((uint64_t)((a + (uint32_t)half) >> 3) * qr[0]) >> 31);
        if (v < 0) qv = -qv;
        int32_t diff = qv - *dc;
        *dc = qv;
        uint32_t s = j_mag(diff);
        j_put_bits(e, e->dc_code[s], (int)e->dc_size[s]);
        if (s) j_put_bits(e, (uint32_t)(diff < 0 ? diff - 1 : diff), (int)s);
    }
    uint32_t run = 0u;
    for (uint32_t k = 1u; k < 64u; k++) {
        int32_t v = d[k_zigzag[k]];
        int32_t q = (int32_t)qz[k], half = q >> 1;
        if ((uint32_t)(v + half - 1) < (uint32_t)(q - 1)) { run++; continue; }
        uint32_t a = (uint32_t)(v < 0 ? -v : v);
        int32_t qv = (int32_t)(((uint64_t)((a + (uint32_t)half) >> 3) * qr[k]) >> 31);
        if (v < 0) qv = -qv;
        while (run > 15u) {
            j_put_bits(e, e->ac_code[0xF0u], (int)e->ac_size[0xF0u]);
            run -= 16u;
        }
        uint32_t s = j_mag(qv);
        if (s > 10u) { s = 10u; qv = (qv < 0) ? -1023 : 1023; }
        uint32_t sym = (run << 4) | s;
        j_put_bits(e, e->ac_code[sym], (int)e->ac_size[sym]);
        j_put_bits(e, (uint32_t)(qv < 0 ? qv - 1 : qv), (int)s);
        run = 0u;
    }
    if (run) j_put_bits(e, e->ac_code[0], (int)e->ac_size[0]);
}

/* Encode one 4:2:2 baseline JPEG directly into dst[0..cap) matching Nikon NCDT format.
 * When preview == NULL, emits an ultra-compact DC-only neutral 4:2:2 JPEG (~3-10 KiB). */
static int j_encode_422(jenc_t *e, const z52_live_preview_t *preview,
                        uint32_t width, uint32_t height, uint32_t quality,
                        uint8_t *dst, uint32_t cap, uint32_t *out_len,
                        const z52_live_io_ops_t *io) {
    if (!e || !dst || cap < 1024u || width > 1920u || height > 1080u) return -1;
    e->dst = dst;
    e->pos = 0u;
    e->cap = cap;
    e->acc = 0ULL;
    e->bits = 0;
    e->failed = 0;

    z52_mem_zero(e->ac_size, (uint32_t)sizeof(e->ac_size));
    j_build_huff(k_dc_bits, (const uint8_t *)0, 12u, e->dc_code, e->dc_size);
    j_build_huff(k_ac_bits, k_ac_vals, 162u, e->ac_code, e->ac_size);

    if (quality == 0u) quality = 1u;
    if (quality > 100u) quality = 100u;
    uint32_t scale = (quality < 50u) ? (5000u / quality) : (200u - 2u * quality);
    /* SOI + JFIF APP0 */
    j_byte(e, 0xFFu); j_byte(e, 0xD8u);
    static const uint8_t jfif[14] = { 'J','F','I','F', 0, 1, 1, 0, 0, 1, 0, 1, 0, 0 };
    j_marker(e, 0xE0u, 14u);
    j_bytes(e, jfif, 14u);

    /* Separate DQT per table (matches Nikon native 4:2:2 preview JPEGs) */
    for (uint32_t t = 0u; t < 2u; t++) {
        j_marker(e, 0xDBu, 65u);
        j_byte(e, t);
        uint8_t tbl[64];
        for (uint32_t i = 0u; i < 64u; i++) {
            uint32_t v = (k_base_q[t][i] * scale + 50u) / 100u;
            if (v < 1u) v = 1u;
            if (v > 255u) v = 255u;
            tbl[i] = (uint8_t)v;
        }
        for (uint32_t i = 0u; i < 64u; i++) {
            uint32_t v = tbl[k_zigzag[i]];
            j_byte(e, v);
            e->qz[t][i] = (uint16_t)(v * 8u);
            e->qz_recip[t][i] = (v == 1u) ? 0x80000000u : (uint32_t)((1ULL << 31) / v + 1u);
        }
    }

    /* SOF0: 8-bit baseline 4:2:2 (Y 2x1, Cb 1x1, Cr 1x1) */
    j_marker(e, 0xC0u, 15u);
    j_byte(e, 8u);
    j_byte(e, height >> 8); j_byte(e, height & 0xFFu);
    j_byte(e, width >> 8);  j_byte(e, width & 0xFFu);
    j_byte(e, 3u);
    j_byte(e, 1u); j_byte(e, 0x21u); j_byte(e, 0u);
    j_byte(e, 2u); j_byte(e, 0x11u); j_byte(e, 1u);
    j_byte(e, 3u); j_byte(e, 0x11u); j_byte(e, 1u);

    /* Separate DHT for table 0 (luma) & table 1 (chroma) */
    for (uint32_t t = 0u; t < 2u; t++) {
        j_marker(e, 0xC4u, 1u + 16u + 12u);
        j_byte(e, t);
        j_bytes(e, k_dc_bits, 16u);
        for (uint32_t i = 0u; i < 12u; i++) j_byte(e, i);
        j_marker(e, 0xC4u, 1u + 16u + 162u);
        j_byte(e, 0x10u | t);
        j_bytes(e, k_ac_bits, 16u);
        j_bytes(e, k_ac_vals, 162u);
    }

    /* SOS */
    j_marker(e, 0xDAu, 10u);
    j_byte(e, 3u);
    j_byte(e, 1u); j_byte(e, 0x00u);
    j_byte(e, 2u); j_byte(e, 0x11u);
    j_byte(e, 3u); j_byte(e, 0x11u);
    j_byte(e, 0u); j_byte(e, 63u); j_byte(e, 0u);

    int32_t dc[3] = { 0, 0, 0 };
    if (!preview || !preview->i420 || preview->width < 16u || preview->height < 16u ||
        (preview->width & 1u) != 0u || (preview->height & 1u) != 0u) {
        /* Ultra-fast neutral dark-grey DC-only fallback (no preview captured) */
        for (uint32_t my = 0u; my < height && !e->failed; my += 8u) {
            for (uint32_t mx = 0u; mx < width && !e->failed; mx += 16u) {
                j_emit_dc_only(e, 0, &dc[0]);
                j_emit_dc_only(e, 0, &dc[0]);
                j_emit_dc_only(e, 0, &dc[1]);
                j_emit_dc_only(e, 0, &dc[2]);
            }
        }
    } else {
        uint32_t sw = preview->width;
        uint32_t sh = preview->height;
        uint32_t fit_w, fit_h;
        if (sw * height > width * sh) {
            fit_w = width;
            fit_h = (sh * width / sw) & ~1u;
        } else {
            fit_h = height;
            fit_w = (sw * height / sh) & ~1u;
        }
        if (!fit_w || !fit_h) return -1;
        uint32_t left = ((width - fit_w) / 2u) & ~1u;
        uint32_t top  = ((height - fit_h) / 2u) & ~1u;

        uint32_t mw  = (width + 15u) & ~15u;
        uint32_t cw  = width / 2u, mcw = mw / 2u;
        uint32_t csw = sw / 2u, csh = sh / 2u;
        uint32_t cfw = fit_w / 2u, cleft = left / 2u;
        for (uint32_t x = 0u; x < mw; x++) {
            uint32_t xx = (x < width) ? x : (width - 1u);
            e->sx_y[x] = (xx >= left && xx - left < fit_w)
                             ? (int16_t)((xx - left) * sw / fit_w) : (int16_t)-1;
        }
        for (uint32_t x = 0u; x < mcw; x++) {
            uint32_t xx = (x < cw) ? x : (cw - 1u);
            e->sx_c[x] = (xx >= cleft && xx - cleft < cfw)
                             ? (int16_t)((xx - cleft) * csw / cfw) : (int16_t)-1;
        }

        const uint8_t *y_pl = preview->i420;
        const uint8_t *u_pl = y_pl + (size_t)sw * sh;
        const uint8_t *v_pl = u_pl + (size_t)csw * csh;
        for (uint32_t my = 0u; my < height && !e->failed; my += 8u) {
            if (io && io->cancelled && io->cancelled(io->ctx)) { e->failed = 1; break; }
            const uint8_t *yr[8], *ur[8], *vr[8];
            int y_cnt = 0;
            for (uint32_t r = 0u; r < 8u; r++) {
                uint32_t yy = (my + r < height) ? (my + r) : (height - 1u);
                if (yy >= top && yy - top < fit_h) {
                    uint32_t sy = (yy - top) * sh / fit_h;
                    yr[r] = y_pl + (size_t)sy * sw;
                    size_t coff = (size_t)(sy >> 1) * csw;
                    ur[r] = u_pl + coff;
                    vr[r] = v_pl + coff;
                    y_cnt++;
                } else {
                    yr[r] = (const uint8_t *)0;
                    ur[r] = (const uint8_t *)0;
                    vr[r] = (const uint8_t *)0;
                }
            }
            int rs = (y_cnt == 8) ? 2 : (y_cnt ? 1 : 0);
            for (uint32_t mx = 0u; mx < width && !e->failed; mx += 16u) {
                j_block_encode(e, yr, rs, e->sx_y + mx,      0u, &dc[0]);
                j_block_encode(e, yr, rs, e->sx_y + mx + 8u, 0u, &dc[0]);
                j_block_encode(e, ur, rs, e->sx_c + mx / 2u, 1u, &dc[1]);
                j_block_encode(e, vr, rs, e->sx_c + mx / 2u, 1u, &dc[2]);
            }
            if (io && io->yield && ((my >> 3) & 15u) == 15u) io->yield(io->ctx);
        }
    }

    j_flush_bits(e);
    if (e->bits > 0) {
        j_put_bits(e, 0x7Fu, 8 - e->bits);
        j_flush_bits(e);
    }
    j_byte(e, 0xFFu); j_byte(e, 0xD9u);
    if (e->failed) return -1;
    *out_len = e->pos;
    return 0;
}

static void nctg_tag_hdr(mux_box_t *o, uint32_t id, uint32_t type, uint32_t count) {
    z52_live_mux_bw(o, id, 4u);
    z52_live_mux_bw(o, type, 2u);
    z52_live_mux_bw(o, count, 2u);
}

/* Emit Nikon udta/NCDT (NCHD + NCTG + NCTH/NCVW/NCM1/NCM2 + NCDB) into box builder o.
 * audio_codec: MUX_NIKON_AUD_NONE (0), MUX_NIKON_AUD_LPCM (1), MUX_NIKON_AUD_AAC (2). */
int z52_live_nikon_write_udta(mux_box_t *o,
                              uint32_t width, uint32_t height,
                              uint32_t frames, uint32_t orient,
                              uint32_t audio_codec,
                              const z52_live_preview_t *preview,
                              uint8_t *scratch_8k,
                              const z52_live_io_ops_t *io) {
    if (!o || !scratch_8k || width == 0u || height == 0u || frames == 0u) return -1;
    static const char k_maker[18]   = "NIKON CORPORATION";
    static const char k_model[16]   = "NIKON Z 5_2";
    static const char k_version[32] = "NIKON Z 5_2 Ver.01.20";
    static const uint16_t k_sizes[4][2] = {
        { 160u, 120u }, { 1280u, 720u }, { 640u, 360u }, { 1920u, 1080u }
    };
    static const uint32_t k_tags[4] = {
        MUX_TAG('N', 'C', 'T', 'H'),
        MUX_TAG('N', 'C', 'V', 'W'),
        MUX_TAG('N', 'C', 'M', '1'),
        MUX_TAG('N', 'C', 'M', '2'),
    };

    uint32_t ud = z52_live_mux_bopen(o, MUX_TAG('u', 'd', 't', 'a'));
    uint32_t nd = z52_live_mux_bopen(o, MUX_TAG('N', 'C', 'D', 'T'));

    /* NCHD (18 B) */
    uint32_t nh = z52_live_mux_bopen(o, MUX_TAG('N', 'C', 'H', 'D'));
    static const uint8_t k_nchd_body[10] = { 'N','i','k','o','n', 0u, 2u, 0u, 0u, 0u };
    z52_live_mux_bbytes(o, k_nchd_body, 10u);
    z52_live_mux_bclose(o, nh);

    /* NCTG */
    uint32_t ng = z52_live_mux_bopen(o, MUX_TAG('N', 'C', 'T', 'G'));
    nctg_tag_hdr(o, 0x0001u, 2u, 18u); z52_live_mux_bbytes(o, k_maker, 18u);
    nctg_tag_hdr(o, 0x0002u, 2u, 16u); z52_live_mux_bbytes(o, k_model, 16u);
    nctg_tag_hdr(o, 0x0003u, 2u, 32u); z52_live_mux_bbytes(o, k_version, 32u);
    nctg_tag_hdr(o, 0x0013u, 4u, 2u);  z52_live_mux_bw(o, frames, 4u); z52_live_mux_bw(o, 0u, 4u);
    nctg_tag_hdr(o, 0x0016u, 5u, 1u);  z52_live_mux_bw(o, 30000u, 4u); z52_live_mux_bw(o, 1001u, 4u);
    nctg_tag_hdr(o, 0x0017u, 5u, 1u);  z52_live_mux_bw(o, 30000u, 4u); z52_live_mux_bw(o, 1001u, 4u);
    uint32_t ori = (orient >= 1u && orient <= 8u) ? orient : 1u;
    nctg_tag_hdr(o, 0x0018u, 3u, 1u);  z52_live_mux_bw(o, ori, 2u);
    nctg_tag_hdr(o, 0x0021u, 3u, 1u);  z52_live_mux_bw(o, 3u, 2u);      /* HEVC */
    nctg_tag_hdr(o, 0x0022u, 3u, 1u);  z52_live_mux_bw(o, width, 2u);
    nctg_tag_hdr(o, 0x0023u, 3u, 1u);  z52_live_mux_bw(o, height, 2u);
    nctg_tag_hdr(o, 0x0024u, 3u, 1u);  z52_live_mux_bw(o, 1u, 2u);      /* 4:2:0 */
    nctg_tag_hdr(o, 0x0025u, 3u, 1u);  z52_live_mux_bw(o, 8u, 2u);      /* 8-bit */
    nctg_tag_hdr(o, 0x0026u, 3u, 1u);  z52_live_mux_bw(o, 1u, 2u);      /* SDR */
    uint32_t aud_ch   = (audio_codec != MUX_NIKON_AUD_NONE) ? 2u : 0u;
    uint32_t aud_bits = (audio_codec == MUX_NIKON_AUD_LPCM) ? 24u
                      : (audio_codec == MUX_NIKON_AUD_AAC)  ? 16u : 0u;
    uint32_t aud_rate = (audio_codec != MUX_NIKON_AUD_NONE) ? 48000u : 0u;
    nctg_tag_hdr(o, 0x0031u, 3u, 1u);  z52_live_mux_bw(o, audio_codec, 2u);
    nctg_tag_hdr(o, 0x0032u, 3u, 1u);  z52_live_mux_bw(o, aud_ch, 2u);
    nctg_tag_hdr(o, 0x0033u, 3u, 1u);  z52_live_mux_bw(o, aud_bits, 2u);
    nctg_tag_hdr(o, 0x0034u, 3u, 1u);  z52_live_mux_bw(o, aud_rate, 2u);
    nctg_tag_hdr(o, 0x0101u, 3u, 4u);
    for (uint32_t i = 0u; i < 2u; i++) {
        z52_live_mux_bw(o, k_sizes[i][0], 2u);
        z52_live_mux_bw(o, k_sizes[i][1], 2u);
    }
    nctg_tag_hdr(o, 0x0102u, 3u, 8u);
    for (uint32_t i = 2u; i < 4u; i++) {
        z52_live_mux_bw(o, k_sizes[i][0], 2u);
        z52_live_mux_bw(o, k_sizes[i][1], 2u);
    }
    z52_live_mux_bw0(o, 8u);
    z52_live_mux_bclose(o, ng);

    /* Four 4:2:2 baseline JPEGs (NCTH, NCVW, NCM1, NCM2).
     * Use real preview at Q=30 when >= 120 KiB headroom remains, else compact DC-only fallback. */
    jenc_t *je = (jenc_t *)(void *)scratch_8k;
    const z52_live_preview_t *use_prev = (preview && o->cap > o->n + (120u * 1024u)) ? preview : (const z52_live_preview_t *)0;
    for (uint32_t i = 0u; i < 4u; i++) {
        if (o->n + 2048u >= o->cap) return -2;
        uint32_t jb = z52_live_mux_bopen(o, k_tags[i]);
        uint32_t remain = o->cap - o->n;
        /* Keep >= 4 KiB reserved for remaining boxes + meta/mebx */
        uint32_t jcap = (remain > 8192u) ? (remain - 4096u) : 0u;
        uint32_t jlen = 0u;
        int rc = (jcap >= 1024u)
                     ? j_encode_422(je, use_prev, k_sizes[i][0], k_sizes[i][1], 30u,
                                    o->b + o->n, jcap, &jlen, io)
                     : -1;
        if (rc != 0 && use_prev != (const z52_live_preview_t *)0) {
            /* Graceful fallback to neutral DC-only if busy scene exceeded headroom */
            rc = j_encode_422(je, (const z52_live_preview_t *)0, k_sizes[i][0], k_sizes[i][1], 30u,
                              o->b + o->n, jcap, &jlen, io);
        }
        if (rc != 0) return -3;
        o->n += jlen;
        z52_live_mux_bclose(o, jb);
    }

    /* NCDB (empty 8B sentinel box) */
    uint32_t nb = z52_live_mux_bopen(o, MUX_TAG('N', 'C', 'D', 'B'));
    z52_live_mux_bclose(o, nb);

    z52_live_mux_bclose(o, nd);
    z52_live_mux_bclose(o, ud);
    return (o->n <= o->cap) ? 0 : -4;
}

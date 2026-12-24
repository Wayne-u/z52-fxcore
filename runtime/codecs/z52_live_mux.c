#include "z52_live_mux.h"

#define MUX_TAG(a, b, c, d) \
    (((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | ((uint32_t)(c) << 8) | (uint32_t)(d))

static void m_copy(void *dst, const void *src, uint32_t n) {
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

static void m_zero(void *dst, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n--) *d++ = 0u;
}

static uint32_t m_strlen(const char *s) {
    uint32_t n = 0u;
    while (s[n]) n++;
    return n;
}

static void put_be(uint8_t *p, uint32_t v, uint32_t n) {
    while (n--) {
        p[n] = (uint8_t)(v & 0xFFu);
        v >>= 8;
    }
}

static void put_le(uint8_t *p, uint32_t v, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        p[i] = (uint8_t)(v & 0xFFu);
        v >>= 8;
    }
}

static uint32_t get_u(const uint8_t *p, uint32_t n, int big) {
    uint32_t v = 0u;
    for (uint32_t i = 0u; i < n; i++) {
        v |= (uint32_t)p[i] << (big ? 8u * (n - 1u - i) : 8u * i);
    }
    return v;
}

static void put_u(uint8_t *p, uint32_t v, uint32_t n, int big) {
    if (big) put_be(p, v, n);
    else put_le(p, v, n);
}

void z52_live_format_uuid(char out_37[37], uint64_t seed_hi, uint64_t seed_lo) {
    static const char hex[17] = "0123456789ABCDEF";
    uint8_t b[16];
    for (uint32_t i = 0u; i < 8u; i++) {
        b[i] = (uint8_t)((seed_hi >> (56u - i * 8u)) & 0xFFu);
        b[8u + i] = (uint8_t)((seed_lo >> (56u - i * 8u)) & 0xFFu);
    }
    /* RFC 4122 v4 variant bits */
    b[6] = (uint8_t)((b[6] & 0x0Fu) | 0x40u);
    b[8] = (uint8_t)((b[8] & 0x3Fu) | 0x80u);
    uint32_t pos = 0u;
    for (uint32_t i = 0u; i < 16u; i++) {
        if (i == 4u || i == 6u || i == 8u || i == 10u) out_37[pos++] = '-';
        out_37[pos++] = hex[b[i] >> 4];
        out_37[pos++] = hex[b[i] & 0x0Fu];
    }
    out_37[36] = '\0';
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

static void out_flush(mux_out_t *o) {
    if (!o->ok || o->used == 0u) return;
    if (o->io->cancelled && o->io->cancelled(o->io->ctx)) {
        o->ok = 0;
        return;
    }
    uint32_t put = 0u;
    if (o->io->write(o->io->ctx, o->fd, o->buf, o->used, &put) != 0 || put != o->used) {
        o->ok = 0;
    }
    o->used = 0u;
    if (o->io->yield) o->io->yield(o->io->ctx);
}

static void out_write(mux_out_t *o, const void *src, uint32_t n) {
    const uint8_t *p = (const uint8_t *)src;
    while (n && o->ok) {
        uint32_t k = o->cap - o->used;
        if (k > n) k = n;
        m_copy(o->buf + o->used, p, k);
        o->used += k;
        p += k;
        n -= k;
        if (o->used == o->cap) out_flush(o);
    }
}

/* ---- ISO BMFF / QuickTime box builder ---- */
typedef struct mux_box {
    uint8_t *b;
    uint32_t n;
    uint32_t cap;
} mux_box_t;

static void bw(mux_box_t *o, uint32_t v, uint32_t n) {
    if (o->n + n <= o->cap) put_be(o->b + o->n, v, n);
    o->n += n;
}
static void bw0(mux_box_t *o, uint32_t n) {
    while (n--) bw(o, 0u, 1u);
}
static void bbytes(mux_box_t *o, const void *p, uint32_t n) {
    const uint8_t *s = (const uint8_t *)p;
    while (n--) bw(o, *s++, 1u);
}
static uint32_t bopen(mux_box_t *o, uint32_t tag) {
    uint32_t at = o->n;
    bw(o, 0u, 4u);
    bw(o, tag, 4u);
    return at;
}
static void bclose(mux_box_t *o, uint32_t at) {
    if (o->n <= o->cap && o->n >= at + 8u) put_be(o->b + at, o->n - at, 4u);
}

static void bmatrix(mux_box_t *o, uint32_t turn) {
    const uint32_t one = 0x00010000u, minus = 0xFFFF0000u;
    bw(o, turn == 3u ? minus : (turn == 6u || turn == 8u) ? 0u : one, 4u);
    bw(o, turn == 6u ? one : turn == 8u ? minus : 0u, 4u);
    bw0(o, 4u);
    bw(o, turn == 6u ? minus : turn == 8u ? one : 0u, 4u);
    bw(o, turn == 3u ? minus : (turn == 6u || turn == 8u) ? 0u : one, 4u);
    bw0(o, 4u);
    bw0(o, 8u);
    bw(o, 0x40000000u, 4u);
}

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

static int next_nal(const uint8_t *b, uint32_t n, uint32_t *at_io, mux_nal_t *out) {
    uint32_t at = *at_io;
    while (at + 3u <= n && !(b[at] == 0u && b[at + 1u] == 0u && b[at + 2u] == 1u)) at++;
    if (at + 3u >= n) return 0;
    uint32_t from = at + 3u;
    uint32_t to = from;
    while (to + 3u <= n && !(b[to] == 0u && b[to + 1u] == 0u && b[to + 2u] <= 1u)) to++;
    uint32_t end = (to + 3u <= n) ? to : n;
    *at_io = end;
    while (end > from && b[end - 1u] == 0u) end--;
    out->ptr = b + from;
    out->len = end - from;
    return out->len > 0u;
}

static int parse_hevc_aus(const z52_live_au_t *aus, uint32_t count,
                          uint64_t press_pts_us,
                          mux_parsed_t *m,
                          mux_nal_t *nal_buf, uint32_t max_nals,
                          mux_sample_t *samp_buf, uint32_t max_samps) {
    if (!aus || count == 0u || count > max_samps) return -1;
    m_zero(m, (uint32_t)sizeof(*m));
    m->nals = nal_buf;
    m->samples = samp_buf;

    /* Timescale = 1,000,000 (microseconds) for exact PTS fidelity */
    uint32_t used_nals = 0u;
    uint64_t base_pts = aus[0].pts_us;
    for (uint32_t i = 0u; i < count; i++) {
        if (!aus[i].data || aus[i].bytes == 0u) return -2;
        if (i > 0u && aus[i].pts_us <= aus[i - 1u].pts_us) return -3;
        mux_sample_t *q = &samp_buf[i];
        q->first_nal = used_nals;
        q->nal_count = 0u;
        q->bytes = 0u;
        q->is_idr = 0u;

        uint32_t at = 0u;
        mux_nal_t u;
        while (next_nal(aus[i].data, aus[i].bytes, &at, &u)) {
            /* HEVC NAL unit type: (hdr0 >> 1) & 0x3F */
            uint8_t ntype = (uint8_t)((u.ptr[0] >> 1) & 0x3Fu);
            if (ntype == 32u && m->vps.len == 0u) {
                m->vps = u;
            } else if (ntype == 33u && m->sps.len == 0u) {
                m->sps = u;
            } else if (ntype == 34u && m->pps.len == 0u) {
                m->pps = u;
            } else if (ntype <= 21u) {
                /* VCL NAL units (TRAIL 0..1, CRA 21, IDR_W_RADL 19, IDR_N_LP 20, etc.) */
                if (used_nals >= max_nals) return -4;
                nal_buf[used_nals++] = u;
                q->nal_count++;
                q->bytes += 4u + u.len;
                if (ntype >= 16u && ntype <= 21u) q->is_idr = 1u;
            }
        }
        if (q->nal_count == 0u) return -5;
        if (i == 0u && !q->is_idr) return -6;
        m->video_payload += q->bytes;
    }
    if (m->vps.len < 4u || m->vps.len > 1024u ||
        m->sps.len < 4u || m->sps.len > 1024u ||
        m->pps.len < 2u || m->pps.len > 1024u) return -7;

    uint32_t last_dur = 33333u;
    uint32_t total = 0u;
    for (uint32_t i = 0u; i < count; i++) {
        uint32_t dur = last_dur;
        if (i + 1u < count) {
            uint64_t dt = aus[i + 1u].pts_us - aus[i].pts_us;
            if (dt == 0ULL || dt > 1000000ULL) dt = 33333ULL;
            dur = (uint32_t)dt;
            last_dur = dur;
        }
        samp_buf[i].dur_ticks = dur;
        total += dur;
    }

    uint64_t press_rel = (press_pts_us > base_pts) ? (press_pts_us - base_pts) : 0ULL;
    if (press_rel >= total) press_rel = (total > last_dur) ? (total - last_dur) : 0ULL;

    m->nal_count = used_nals;
    m->sample_count = count;
    m->total_ticks = total;
    m->press_ticks = (uint32_t)press_rel;
    return 0;
}

static void write_video_trak(mux_box_t *o, const mux_parsed_t *m,
                             uint32_t width, uint32_t height,
                             uint32_t turn, uint32_t mdat_data_off,
                             int is_apple_mov) {
    uint32_t tr = bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t = bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    bw(o, 0x00000003u, 4u); bw0(o, 8u); bw(o, 1u, 4u); bw0(o, 4u);
    bw(o, m->total_ticks, 4u); bw0(o, 16u);
    bmatrix(o, turn);
    bw(o, width << 16, 4u); bw(o, height << 16, 4u);
    bclose(o, t);

    if (is_apple_mov) {
        uint32_t ed = bopen(o, MUX_TAG('e', 'd', 't', 's'));
        t = bopen(o, MUX_TAG('e', 'l', 's', 't'));
        bw0(o, 4u); bw(o, 1u, 4u);
        bw(o, m->total_ticks, 4u); bw(o, 0u, 4u); bw(o, 0x00010000u, 4u);
        bclose(o, t);
        bclose(o, ed);
    }

    uint32_t md = bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    bw0(o, 12u); bw(o, 1000000u, 4u); bw(o, m->total_ticks, 4u); bw(o, 0x55C4u, 2u); bw0(o, 2u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    bw0(o, 4u);
    if (is_apple_mov) bw(o, MUX_TAG('m', 'h', 'l', 'r'), 4u);
    else bw0(o, 4u);
    bw(o, MUX_TAG('v', 'i', 'd', 'e'), 4u);
    bw0(o, 13u);
    bclose(o, t);

    uint32_t mi = bopen(o, MUX_TAG('m', 'i', 'n', 'f'));
    t = bopen(o, MUX_TAG('v', 'm', 'h', 'd'));
    bw(o, 1u, 4u); bw0(o, 8u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('d', 'i', 'n', 'f'));
    uint32_t dr = bopen(o, MUX_TAG('d', 'r', 'e', 'f'));
    bw0(o, 4u); bw(o, 1u, 4u);
    uint32_t ur = bopen(o, MUX_TAG('u', 'r', 'l', ' '));
    bw(o, 1u, 4u);
    bclose(o, ur); bclose(o, dr); bclose(o, t);

    uint32_t st = bopen(o, MUX_TAG('s', 't', 'b', 'l'));
    uint32_t sd = bopen(o, MUX_TAG('s', 't', 's', 'd'));
    bw0(o, 4u); bw(o, 1u, 4u);
    uint32_t av = bopen(o, MUX_TAG('h', 'v', 'c', '1'));
    bw0(o, 6u); bw(o, 1u, 2u); bw0(o, 16u);
    bw(o, width, 2u); bw(o, height, 2u);
    bw(o, 0x00480000u, 4u); bw(o, 0x00480000u, 4u);
    bw0(o, 4u); bw(o, 1u, 2u); bw0(o, 32u); bw(o, 24u, 2u); bw(o, 0xFFFFu, 2u);

    /* ISO/IEC 14496-15 HEVCDecoderConfigurationRecord (hvcC): Main 8-bit 4:2:0 Level 4.0 */
    t = bopen(o, MUX_TAG('h', 'v', 'c', 'C'));
    bw(o, 1u, 1u);                /* configurationVersion = 1 */
    bw(o, 0x01u, 1u);             /* general_profile_space=0, tier=0, profile_idc=1 (Main) */
    bw(o, 0x60000000u, 4u);       /* general_profile_compatibility_flags */
    bw(o, 0x90000000u, 4u);       /* general_constraint_indicator_flags hi */
    bw(o, 0x0000u, 2u);           /* general_constraint_indicator_flags lo */
    bw(o, 120u, 1u);              /* general_level_idc = 120 (Level 4.0) */
    bw(o, 0xF000u, 2u);           /* min_spatial_segmentation_idc */
    bw(o, 0xFCu, 1u);             /* parallelismType */
    bw(o, 0xFDu, 1u);             /* chromaFormat = 1 (4:2:0) */
    bw(o, 0xF8u, 1u);             /* bitDepthLumaMinus8 = 0 (8-bit) */
    bw(o, 0xF8u, 1u);             /* bitDepthChromaMinus8 = 0 (8-bit) */
    bw(o, 0u, 2u);                /* avgFrameRate = 0 */
    bw(o, 0x0Fu, 1u);             /* constantFrameRate=0, numTemporalLayers=1, temporalIdNested=1, lengthSizeMinusOne=3 (4B) */
    bw(o, 3u, 1u);                /* numOfArrays = 3 (VPS, SPS, PPS) */
    /* Array 0: VPS (type 32) */
    bw(o, 0x80u | 32u, 1u); bw(o, 1u, 2u); bw(o, m->vps.len, 2u); bbytes(o, m->vps.ptr, m->vps.len);
    /* Array 1: SPS (type 33) */
    bw(o, 0x80u | 33u, 1u); bw(o, 1u, 2u); bw(o, m->sps.len, 2u); bbytes(o, m->sps.ptr, m->sps.len);
    /* Array 2: PPS (type 34) */
    bw(o, 0x80u | 34u, 1u); bw(o, 1u, 2u); bw(o, m->pps.len, 2u); bbytes(o, m->pps.ptr, m->pps.len);
    bclose(o, t);
    bclose(o, av);
    bclose(o, sd);

    t = bopen(o, MUX_TAG('s', 't', 't', 's'));
    bw0(o, 4u); bw(o, m->sample_count, 4u);
    for (uint32_t i = 0u; i < m->sample_count; i++) {
        bw(o, 1u, 4u);
        bw(o, m->samples[i].dur_ticks, 4u);
    }
    bclose(o, t);

    uint32_t idr_cnt = 0u;
    for (uint32_t i = 0u; i < m->sample_count; i++) idr_cnt += m->samples[i].is_idr;
    t = bopen(o, MUX_TAG('s', 't', 's', 's'));
    bw0(o, 4u); bw(o, idr_cnt, 4u);
    for (uint32_t i = 0u; i < m->sample_count; i++) {
        if (m->samples[i].is_idr) bw(o, i + 1u, 4u);
    }
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 's', 'c'));
    bw0(o, 4u); bw(o, 1u, 4u); bw(o, 1u, 4u); bw(o, m->sample_count, 4u); bw(o, 1u, 4u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 's', 'z'));
    bw0(o, 8u); bw(o, m->sample_count, 4u);
    for (uint32_t i = 0u; i < m->sample_count; i++) bw(o, m->samples[i].bytes, 4u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    bw0(o, 4u); bw(o, 1u, 4u); bw(o, mdat_data_off, 4u);
    bclose(o, t);

    bclose(o, st);
    bclose(o, mi);
    bclose(o, md);
    bclose(o, tr);
}

static void write_apple_mebx_trak(mux_box_t *o, const mux_parsed_t *m, uint32_t mebx_off) {
    static const char key_still[] = "com.apple.quicktime.still-image-time";
    uint32_t tr = bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t = bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    bw(o, 0x00000003u, 4u); bw0(o, 8u); bw(o, 2u, 4u); bw0(o, 4u);
    bw(o, m->total_ticks, 4u); bw0(o, 16u);
    bmatrix(o, 1u); bw0(o, 8u);
    bclose(o, t);

    uint32_t md = bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    bw0(o, 12u); bw(o, 1000000u, 4u); bw(o, m->total_ticks, 4u); bw(o, 0x55C4u, 2u); bw0(o, 2u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    bw0(o, 4u); bw(o, MUX_TAG('m', 'h', 'l', 'r'), 4u);
    bw(o, MUX_TAG('m', 'e', 't', 'a'), 4u); bw0(o, 13u);
    bclose(o, t);

    uint32_t mi = bopen(o, MUX_TAG('m', 'i', 'n', 'f'));
    t = bopen(o, MUX_TAG('n', 'm', 'h', 'd'));
    bw0(o, 4u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('d', 'i', 'n', 'f'));
    uint32_t dr = bopen(o, MUX_TAG('d', 'r', 'e', 'f'));
    bw0(o, 4u); bw(o, 1u, 4u);
    uint32_t ur = bopen(o, MUX_TAG('u', 'r', 'l', ' '));
    bw(o, 1u, 4u);
    bclose(o, ur); bclose(o, dr); bclose(o, t);

    uint32_t st = bopen(o, MUX_TAG('s', 't', 'b', 'l'));
    uint32_t sd = bopen(o, MUX_TAG('s', 't', 's', 'd'));
    bw0(o, 4u); bw(o, 1u, 4u);
    uint32_t mb = bopen(o, MUX_TAG('m', 'e', 'b', 'x'));
    bw0(o, 6u); bw(o, 1u, 2u);
    uint32_t ke = bopen(o, MUX_TAG('k', 'e', 'y', 's'));
    uint32_t kd = bopen(o, 1u); /* local ID = 1 */
    uint32_t ki = bopen(o, MUX_TAG('k', 'e', 'y', 'd'));
    bw(o, MUX_TAG('m', 'd', 't', 'a'), 4u);
    bbytes(o, key_still, (uint32_t)(sizeof(key_still) - 1u));
    bclose(o, ki);
    uint32_t dt = bopen(o, MUX_TAG('d', 'a', 't', 'd'));
    bw(o, 0u, 4u); bw(o, 65u, 4u); /* signed 8-bit integer dtype 65 */
    bclose(o, dt);
    bclose(o, kd);
    bclose(o, ke);
    bclose(o, mb);
    bclose(o, sd);

    /* Two samples: [0 .. press_ticks] empty? Single timed sample at press_ticks via stts */
    uint32_t pre = m->press_ticks ? m->press_ticks : 1u;
    uint32_t post = (m->total_ticks > pre) ? (m->total_ticks - pre) : 1u;
    t = bopen(o, MUX_TAG('s', 't', 't', 's'));
    bw0(o, 4u); bw(o, 2u, 4u);
    bw(o, 1u, 4u); bw(o, pre, 4u);
    bw(o, 1u, 4u); bw(o, post, 4u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 's', 'c'));
    bw0(o, 4u); bw(o, 1u, 4u); bw(o, 1u, 4u); bw(o, 2u, 4u); bw(o, 1u, 4u);
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 's', 'z'));
    bw0(o, 8u); bw(o, 2u, 4u);
    bw(o, 0u, 4u);
    bw(o, 9u, 4u); /* 9-byte mebx sample payload: 00000009 00000001 FF */
    bclose(o, t);

    t = bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    bw0(o, 4u); bw(o, 1u, 4u); bw(o, mebx_off, 4u);
    bclose(o, t);

    bclose(o, st);
    bclose(o, mi);
    bclose(o, md);
    bclose(o, tr);
}

static void write_apple_meta(mux_box_t *o, const char *uuid_36) {
    static const char key_cid[] = "com.apple.quicktime.content.identifier";
    uint32_t ulen = m_strlen(uuid_36);
    uint32_t me = bopen(o, MUX_TAG('m', 'e', 't', 'a'));
    uint32_t h = bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    bw0(o, 8u); bw(o, MUX_TAG('m', 'd', 't', 'a'), 4u); bw0(o, 13u);
    bclose(o, h);

    uint32_t ks = bopen(o, MUX_TAG('k', 'e', 'y', 's'));
    bw0(o, 4u); bw(o, 1u, 4u);
    uint32_t k1 = bopen(o, MUX_TAG('m', 'd', 't', 'a'));
    bbytes(o, key_cid, (uint32_t)(sizeof(key_cid) - 1u));
    bclose(o, k1);
    bclose(o, ks);

    uint32_t il = bopen(o, MUX_TAG('i', 'l', 's', 't'));
    uint32_t it = bopen(o, 1u);
    uint32_t da = bopen(o, MUX_TAG('d', 'a', 't', 'a'));
    bw(o, 1u, 4u); /* UTF-8 */
    bw0(o, 4u);
    bbytes(o, uuid_36, ulen);
    bclose(o, da);
    bclose(o, it);
    bclose(o, il);
    bclose(o, me);
}

int z52_live_mux_apple_mov(const z52_live_io_ops_t *io,
                           const char *mov_path,
                           const z52_live_au_t *aus,
                           uint32_t au_count,
                           uint32_t width,
                           uint32_t height,
                           uint32_t orientation,
                           uint64_t press_pts_us,
                           const char *uuid_36,
                           uint8_t *work_buf,
                           uint32_t work_bytes,
                           uint8_t *io_buf,
                           uint32_t io_bytes) {
    if (!io || !mov_path || !uuid_36 || !work_buf || !io_buf) return -1;
    if (work_bytes < Z52_LIVE_MUX_WORK_MIN || io_bytes < Z52_LIVE_MUX_IO_BUF_MIN) return -2;

    mux_nal_t *nals = (mux_nal_t *)work_buf;
    mux_sample_t *samps = (mux_sample_t *)(work_buf + Z52_LIVE_MUX_MAX_NALS * sizeof(mux_nal_t));
    uint32_t moov_off_in_work = (uint32_t)(Z52_LIVE_MUX_MAX_NALS * sizeof(mux_nal_t) +
                                           Z52_LIVE_MUX_MAX_FRAMES * sizeof(mux_sample_t));
    if (moov_off_in_work + 8192u > work_bytes) return -3;

    mux_parsed_t m;
    int prc = parse_hevc_aus(aus, au_count, press_pts_us, &m,
                             nals, Z52_LIVE_MUX_MAX_NALS,
                             samps, Z52_LIVE_MUX_MAX_FRAMES);
    if (prc != 0) return prc;

    /* Layout: ftyp (20 B) + mdat header (8 B) + video_payload + mebx_sample (9 B) + moov */
    const uint32_t ftyp_sz = 20u;
    const uint32_t mdat_hdr_sz = 8u;
    const uint32_t mdat_data_off = ftyp_sz + mdat_hdr_sz;
    const uint32_t mebx_off = mdat_data_off + m.video_payload;
    const uint32_t mdat_total = mdat_hdr_sz + m.video_payload + 9u;

    mux_box_t b = { work_buf + moov_off_in_work, 0u, work_bytes - moov_off_in_work };
    uint32_t mv = bopen(&b, MUX_TAG('m', 'o', 'o', 'v'));
    uint32_t mh = bopen(&b, MUX_TAG('m', 'v', 'h', 'd'));
    bw0(&b, 12u); bw(&b, 1000000u, 4u); bw(&b, m.total_ticks, 4u);
    bw(&b, 0x00010000u, 4u); bw(&b, 0x0100u, 2u); bw0(&b, 10u);
    bmatrix(&b, 1u); bw0(&b, 24u); bw(&b, 3u, 4u);
    bclose(&b, mh);
    write_apple_meta(&b, uuid_36);
    write_video_trak(&b, &m, width, height, orientation ? orientation : 1u, mdat_data_off, 1);
    write_apple_mebx_trak(&b, &m, mebx_off);
    bclose(&b, mv);
    if (b.n > b.cap) return -10;

    int fd = -1;
    if (io->create_excl(io->ctx, mov_path, &fd) != 0 || fd < 0) return -11;

    mux_out_t o = { io, fd, io_buf, io_bytes, 0u, 1 };
    uint8_t hdr[28];
    put_be(hdr + 0, ftyp_sz, 4u);
    put_be(hdr + 4, MUX_TAG('f', 't', 'y', 'p'), 4u);
    put_be(hdr + 8, MUX_TAG('q', 't', ' ', ' '), 4u);
    put_be(hdr + 12, 0u, 4u);
    put_be(hdr + 16, MUX_TAG('q', 't', ' ', ' '), 4u);
    put_be(hdr + 20, mdat_total, 4u);
    put_be(hdr + 24, MUX_TAG('m', 'd', 'a', 't'), 4u);
    out_write(&o, hdr, 28u);

    for (uint32_t i = 0u; i < m.sample_count && o.ok; i++) {
        for (uint32_t k = 0u; k < m.samples[i].nal_count && o.ok; k++) {
            const mux_nal_t *u = &m.nals[m.samples[i].first_nal + k];
            uint8_t nl[4];
            put_be(nl, u->len, 4u);
            out_write(&o, nl, 4u);
            out_write(&o, u->ptr, u->len);
        }
    }
    static const uint8_t mebx_sample[9] = { 0, 0, 0, 9, 0, 0, 0, 1, 0xFFu };
    out_write(&o, mebx_sample, 9u);
    out_write(&o, b.b, b.n);
    out_flush(&o);

    int crc = io->close(io->ctx, fd);
    if (!o.ok || crc != 0) {
        if (io->remove) (void)io->remove(io->ctx, mov_path);
        return -12;
    }
    return 0;
}

/* ---- EXIF MakerNote in-place Apple 0x0011 patcher (zero length change, MPO-safe) ---- */
static int patch_exif_apple_uuid(uint8_t *seg, uint32_t seg_len, const char *uuid_36, uint32_t *out_orient) {
    if (seg_len < 32u || seg[0] != 0xFFu || seg[1] != 0xE1u) return -1;
    if (seg[4] != 'E' || seg[5] != 'x' || seg[6] != 'i' || seg[7] != 'f' || seg[8] != 0u || seg[9] != 0u) return -1;

    uint8_t *t = seg + 10u;
    uint32_t n = seg_len - 10u;
    int big = (t[0] == 'M' && t[1] == 'M') ? 1 : (t[0] == 'I' && t[1] == 'I') ? 0 : -1;
    if (big < 0) return -2;

    uint32_t ifd = get_u(t + 4u, 4u, big);
    uint32_t exif_ifd = 0u;
    uint32_t orient = 1u;

    for (uint32_t pass = 0u; pass < 2u; pass++) {
        if (ifd + 2u > n) break;
        uint32_t cnt = get_u(t + ifd, 2u, big);
        for (uint32_t i = 0u; i < cnt && i < 128u; i++) {
            uint32_t e = ifd + 2u + i * 12u;
            if (e + 12u > n) break;
            uint32_t tag = get_u(t + e, 2u, big);
            if (pass == 0u && tag == 0x0112u) {
                orient = get_u(t + e + 8u, 2u, big);
            } else if (pass == 0u && tag == 0x8769u) {
                exif_ifd = get_u(t + e + 8u, 4u, big);
            } else if (pass == 1u && tag == 0x927Cu) {
                /* MakerNote found: overwrite in-place with Apple iOS MakerNote (tag 0x0011 = UUID) */
                uint32_t mn_len = get_u(t + e + 4u, 4u, big);
                uint32_t mn_off = get_u(t + e + 8u, 4u, big);
                /* Need: "Apple iOS\0\0\1MM" (14) + count(2) + entry(12) + next(4) + uuid(37) = 69 B */
                if (mn_len < 72u || mn_off + mn_len > n) return -3;
                uint8_t *mn = t + mn_off;
                m_zero(mn, mn_len);
                static const uint8_t apple_hdr[14] = {
                    'A','p','p','l','e',' ','i','O','S', 0, 0, 1, 'M', 'M'
                };
                m_copy(mn, apple_hdr, 14u);
                put_be(mn + 14u, 1u, 2u);           /* 1 IFD entry */
                put_be(mn + 16u, 0x0011u, 2u);      /* Tag 0x0011: ContentIdentifier */
                put_be(mn + 18u, 2u, 2u);           /* Type 2 = ASCII */
                put_be(mn + 20u, 37u, 4u);          /* 36 chars + NUL */
                put_be(mn + 24u, 32u, 4u);          /* Offset relative to mn */
                put_be(mn + 28u, 0u, 4u);           /* Next IFD = 0 */
                m_copy(mn + 32u, uuid_36, 36u);
                mn[68] = '\0';
                /* Keep MakerNote entry length unchanged so all TIFF/MPO offsets remain exact */
                if (out_orient) *out_orient = orient;
                return 0;
            }
        }
        if (pass == 0u) {
            if (!exif_ifd) break;
            ifd = exif_ifd;
        }
    }
    if (out_orient) *out_orient = orient;
    return -4; /* No MakerNote found */
}

int z52_live_mux_apple_jpeg_copy(const z52_live_io_ops_t *io,
                                 const char *src_jpg,
                                 const char *dst_jpg,
                                 const char *uuid_36,
                                 uint8_t *io_buf,
                                 uint32_t io_bytes,
                                 uint32_t *out_orientation) {
    if (!io || !src_jpg || !dst_jpg || !uuid_36 || !io_buf || io_bytes < Z52_LIVE_MUX_IO_BUF_MIN) return -1;
    int sfd = -1, dfd = -1;
    if (io->open_read(io->ctx, src_jpg, &sfd) != 0 || sfd < 0) return -2;

    /* Read initial chunk (up to io_bytes, e.g. 192 KiB) so full 64 KiB APP1 EXIF fits */
    uint32_t got = 0u;
    if (io->read(io->ctx, sfd, io_buf, io_bytes, &got) != 0 || got < 64u) {
        (void)io->close(io->ctx, sfd);
        return -3;
    }
    if (io_buf[0] != 0xFFu || io_buf[1] != 0xD8u) {
        (void)io->close(io->ctx, sfd);
        return -4;
    }

    uint32_t off = 2u;
    int patched = 0;
    while (off + 4u <= got && io_buf[off] == 0xFFu) {
        uint8_t marker = io_buf[off + 1u];
        if (marker == 0xDAu) break; /* SOS */
        uint32_t seglen = 2u + get_u(io_buf + off + 2u, 2u, 1);
        if (off + seglen > got) break;
        if (marker == 0xE1u && seglen >= 32u &&
            io_buf[off + 4u] == 'E' && io_buf[off + 5u] == 'x' &&
            io_buf[off + 6u] == 'i' && io_buf[off + 7u] == 'f') {
            if (patch_exif_apple_uuid(io_buf + off, seglen, uuid_36, out_orientation) == 0) {
                patched = 1;
            }
            break;
        }
        off += seglen;
    }
    if (!patched) {
        (void)io->close(io->ctx, sfd);
        return -5;
    }

    if (io->create_excl(io->ctx, dst_jpg, &dfd) != 0 || dfd < 0) {
        (void)io->close(io->ctx, sfd);
        return -6;
    }

    int ok = 1;
    uint32_t put = 0u;
    if (io->write(io->ctx, dfd, io_buf, got, &put) != 0 || put != got) ok = 0;
    while (ok) {
        if (io->cancelled && io->cancelled(io->ctx)) { ok = 0; break; }
        got = 0u;
        if (io->read(io->ctx, sfd, io_buf, io_bytes, &got) != 0) { ok = 0; break; }
        if (got == 0u) break;
        put = 0u;
        if (io->write(io->ctx, dfd, io_buf, got, &put) != 0 || put != got) { ok = 0; break; }
        if (io->yield) io->yield(io->ctx);
    }

    (void)io->close(io->ctx, sfd);
    if (io->close(io->ctx, dfd) != 0) ok = 0;
    if (!ok) {
        if (io->remove) (void)io->remove(io->ctx, dst_jpg);
        return -7;
    }
    return 0;
}

/* ---- Android Motion Photo (single-file JPEG + Google XMP + MP4 + Samsung SEFT + OPPO) ---- */
static uint32_t fmt_dec(uint8_t *p, uint32_t v) {
    uint8_t d[12];
    uint32_t n = 0u;
    do { d[n++] = (uint8_t)('0' + (v % 10u)); v /= 10u; } while (v);
    for (uint32_t i = 0u; i < n; i++) p[i] = d[n - 1u - i];
    return n;
}

static uint32_t build_motion_xmp(uint8_t *out, uint32_t mp4_bytes, uint32_t press_us) {
    static const char p0[] =
        "http://ns.adobe.com/xap/1.0/\0"
        "<x:xmpmeta xmlns:x=\"adobe:ns:meta/\">"
        "<rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">"
        "<rdf:Description rdf:about=\"\" "
        "xmlns:GCamera=\"http://ns.google.com/photos/1.0/camera/\" "
        "xmlns:Container=\"http://ns.google.com/photos/1.0/container/\" "
        "xmlns:Item=\"http://ns.google.com/photos/1.0/container/item/\" "
        "GCamera:MotionPhoto=\"1\" GCamera:MotionPhotoVersion=\"1\" "
        "GCamera:MotionPhotoPresentationTimestampUs=\"";
    static const char p1[] =
        "\"><Container:Directory><rdf:Seq>"
        "<rdf:li rdf:parseType=\"Resource\"><Container:Item Item:Mime=\"image/jpeg\" Item:Semantic=\"Primary\"/></rdf:li>"
        "<rdf:li rdf:parseType=\"Resource\"><Container:Item Item:Mime=\"video/mp4\" Item:Semantic=\"MotionPhoto\" Item:Length=\"";
    static const char p2[] =
        "\" Item:Padding=\"0\"/></rdf:li>"
        "</rdf:Seq></Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>";

    uint32_t n = 4u;
    put_be(out, 0xFFE10000u, 4u);
    m_copy(out + n, p0, (uint32_t)(sizeof(p0) - 1u)); n += (uint32_t)(sizeof(p0) - 1u);
    n += fmt_dec(out + n, press_us);
    m_copy(out + n, p1, (uint32_t)(sizeof(p1) - 1u)); n += (uint32_t)(sizeof(p1) - 1u);
    n += fmt_dec(out + n, mp4_bytes + 32u); /* includes 32-byte Samsung SEFT trailer */
    m_copy(out + n, p2, (uint32_t)(sizeof(p2) - 1u)); n += (uint32_t)(sizeof(p2) - 1u);
    put_be(out + 2u, n - 2u, 2u);
    return n;
}

static uint32_t patch_exif_android_oppo(uint8_t *seg, uint32_t seg_len) {
    if (seg_len < 32u) return 1u;
    uint8_t *t = seg + 10u;
    uint32_t n = seg_len - 10u;
    int big = (t[0] == 'M' && t[1] == 'M') ? 1 : (t[0] == 'I' && t[1] == 'I') ? 0 : -1;
    if (big < 0) return 1u;
    uint32_t ifd = get_u(t + 4u, 4u, big), sub = 0u, turn = 1u;
    for (uint32_t pass = 0u; pass < 2u; pass++) {
        if (ifd + 2u > n) break;
        uint32_t cnt = get_u(t + ifd, 2u, big);
        for (uint32_t i = 0u; i < cnt && i < 128u; i++) {
            uint32_t e = ifd + 2u + i * 12u;
            if (e + 12u > n) break;
            uint32_t tag = get_u(t + e, 2u, big);
            if (pass == 0u && tag == 0x0112u) turn = get_u(t + e + 8u, 2u, big);
            else if (pass == 0u && tag == 0x8769u) sub = get_u(t + e + 8u, 4u, big);
            else if (pass == 1u && tag == 0x9286u) {
                uint32_t sz = get_u(t + e + 4u, 4u, big);
                uint32_t at = get_u(t + e + 8u, 4u, big);
                if (sz >= 21u && at + sz <= n) {
                    int blank = 1;
                    for (uint32_t k = 8u; k < sz; k++) {
                        if (t[at + k] != 0u && t[at + k] != ' ') { blank = 0; break; }
                    }
                    if (blank) {
                        put_u(t + e + 4u, 21u, 4u, big);
                        static const uint8_t oppo[21] = {
                            'A','S','C','I','I', 0, 0, 0,
                            'o','p','l','u','s','_','8','3','8','8','6','0','8'
                        };
                        m_copy(t + at, oppo, 21u);
                    }
                }
            }
        }
        if (pass == 0u) {
            if (!sub) break;
            ifd = sub;
        }
    }
    return turn;
}

int z52_live_mux_android_jpeg(const z52_live_io_ops_t *io,
                              const char *src_jpg,
                              const char *dst_jpg,
                              const z52_live_au_t *aus,
                              uint32_t au_count,
                              uint32_t width,
                              uint32_t height,
                              uint64_t press_pts_us,
                              uint8_t *work_buf,
                              uint32_t work_bytes,
                              uint8_t *io_buf,
                              uint32_t io_bytes) {
    if (!io || !src_jpg || !dst_jpg || !work_buf || !io_buf) return -1;
    if (work_bytes < Z52_LIVE_MUX_WORK_MIN || io_bytes < Z52_LIVE_MUX_IO_BUF_MIN) return -2;

    mux_nal_t *nals = (mux_nal_t *)work_buf;
    mux_sample_t *samps = (mux_sample_t *)(work_buf + Z52_LIVE_MUX_MAX_NALS * sizeof(mux_nal_t));
    uint32_t moov_off_in_work = (uint32_t)(Z52_LIVE_MUX_MAX_NALS * sizeof(mux_nal_t) +
                                           Z52_LIVE_MUX_MAX_FRAMES * sizeof(mux_sample_t));
    if (moov_off_in_work + 8192u > work_bytes) return -3;

    mux_parsed_t m;
    int prc = parse_hevc_aus(aus, au_count, press_pts_us, &m,
                             nals, Z52_LIVE_MUX_MAX_NALS,
                             samps, Z52_LIVE_MUX_MAX_FRAMES);
    if (prc != 0) return prc;

    /* Use balanced 50/50 read+write chunks (e.g. 1 MiB + 1 MiB) when io_bytes >= 512 KiB
     * to minimize FAT32/SD small-block overhead while still keeping >= 256 KiB header window. */
    uint32_t wcap = (io_bytes >= 524288u) ? (io_bytes >> 1)
                  : (io_bytes > 65536u)   ? 32768u
                  : (io_bytes >> 1);
    uint32_t rcap = io_bytes - wcap;
    uint8_t *rbuf = io_buf;
    uint8_t *wbuf = io_buf + rcap;

    int sfd = -1;
    if (io->open_read(io->ctx, src_jpg, &sfd) != 0 || sfd < 0) return -4;

    uint32_t got = 0u;
    if (io->read(io->ctx, sfd, rbuf, rcap, &got) != 0 || got < 64u || rbuf[0] != 0xFFu || rbuf[1] != 0xD8u) {
        (void)io->close(io->ctx, sfd);
        return -5;
    }

    /* Scan header segments inside first read window for EXIF orientation & SOS offset */
    uint32_t off = 2u, scan_off = 0u, turn = 1u;
    while (off + 4u <= got && rbuf[off] == 0xFFu) {
        uint8_t mk = rbuf[off + 1u];
        if (mk == 0xDAu) { scan_off = off; break; }
        uint32_t seglen = 2u + get_u(rbuf + off + 2u, 2u, 1);
        if (off + seglen > got) break;
        if (mk == 0xE1u && seglen >= 32u &&
            rbuf[off + 4u] == 'E' && rbuf[off + 5u] == 'x' &&
            rbuf[off + 6u] == 'i' && rbuf[off + 7u] == 'f') {
            turn = patch_exif_android_oppo(rbuf + off, seglen);
        }
        off += seglen;
    }
    if (!scan_off) {
        (void)io->close(io->ctx, sfd);
        return -6;
    }

    /* Build MP4 moov (ftyp 32 B + mdat hdr 8 B = offset 40) */
    mux_box_t b = { work_buf + moov_off_in_work, 0u, work_bytes - moov_off_in_work - 2048u };
    uint32_t mv = bopen(&b, MUX_TAG('m', 'o', 'o', 'v'));
    uint32_t mh = bopen(&b, MUX_TAG('m', 'v', 'h', 'd'));
    bw0(&b, 12u); bw(&b, 1000000u, 4u); bw(&b, m.total_ticks, 4u);
    bw(&b, 0x00010000u, 4u); bw(&b, 0x0100u, 2u); bw0(&b, 10u);
    bmatrix(&b, 1u); bw0(&b, 24u); bw(&b, 2u, 4u);
    bclose(&b, mh);
    write_video_trak(&b, &m, width, height, turn, 40u, 0);
    bclose(&b, mv);
    if (b.n > b.cap) {
        (void)io->close(io->ctx, sfd);
        return -7;
    }

    uint32_t mp4_bytes = 40u + m.video_payload + b.n;
    uint8_t *xmp_buf = work_buf + work_bytes - 2048u;
    uint32_t xmp_len = build_motion_xmp(xmp_buf, mp4_bytes, m.press_ticks);

    int dfd = -1;
    if (io->create_excl(io->ctx, dst_jpg, &dfd) != 0 || dfd < 0) {
        (void)io->close(io->ctx, sfd);
        return -8;
    }

    mux_out_t o = { io, dfd, wbuf, wcap, 0u, 1 };
    uint8_t soi[2] = { 0xFFu, 0xD8u };
    out_write(&o, soi, 2u);
    out_write(&o, xmp_buf, xmp_len);

    /* Copy stock segments before SOS, skipping duplicate XMP and stale MPF */
    for (off = 2u; off < scan_off && o.ok; ) {
        uint8_t mk = rbuf[off + 1u];
        uint32_t seglen = 2u + get_u(rbuf + off + 2u, 2u, 1);
        uint32_t tag = (seglen >= 8u) ? get_u(rbuf + off + 4u, 4u, 1) : 0u;
        int skip = (mk == 0xE1u && tag == MUX_TAG('h', 't', 't', 'p')) ||
                   (mk == 0xE2u && tag == MUX_TAG('M', 'P', 'F', 0));
        if (!skip) out_write(&o, rbuf + off, seglen);
        off += seglen;
    }

    /* Copy primary JPEG entropy scan up to EOI (0xFF 0xD9), dropping trailing MPF previews */
    uint8_t last = 0u;
    int eoi = 0;
    uint32_t pos = scan_off;
    while (o.ok && !eoi) {
        if (pos >= got) {
            got = 0u;
            if (io->read(io->ctx, sfd, rbuf, rcap, &got) != 0 || got == 0u) { o.ok = 0; break; }
            pos = 0u;
        }
        uint32_t start = pos;
        while (pos < got && !eoi) {
            uint8_t c = rbuf[pos++];
            if (last == 0xFFu && c == 0xD9u) eoi = 1;
            last = c;
        }
        out_write(&o, rbuf + start, pos - start);
    }

    /* Samsung SEF block header + MP4 + SEFT trailer */
    uint8_t tail[32];
    put_le(tail + 0, 0x0A300000u, 4u);
    put_le(tail + 4, 16u, 4u);
    m_copy(tail + 8, "MotionPhoto_Data", 16u);
    out_write(&o, tail, 24u);

    uint8_t mp4h[40];
    put_be(mp4h + 0, 32u, 4u); put_be(mp4h + 4, MUX_TAG('f', 't', 'y', 'p'), 4u);
    put_be(mp4h + 8, MUX_TAG('i', 's', 'o', 'm'), 4u); put_be(mp4h + 12, 512u, 4u);
    put_be(mp4h + 16, MUX_TAG('i', 's', 'o', 'm'), 4u); put_be(mp4h + 20, MUX_TAG('i', 's', 'o', '2'), 4u);
    put_be(mp4h + 24, MUX_TAG('h', 'v', 'c', '1'), 4u); put_be(mp4h + 28, MUX_TAG('m', 'p', '4', '1'), 4u);
    put_be(mp4h + 32, 8u + m.video_payload, 4u); put_be(mp4h + 36, MUX_TAG('m', 'd', 'a', 't'), 4u);
    out_write(&o, mp4h, 40u);

    for (uint32_t i = 0u; i < m.sample_count && o.ok; i++) {
        for (uint32_t k = 0u; k < m.samples[i].nal_count && o.ok; k++) {
            const mux_nal_t *u = &m.nals[m.samples[i].first_nal + k];
            uint8_t nl[4];
            put_be(nl, u->len, 4u);
            out_write(&o, nl, 4u);
            out_write(&o, u->ptr, u->len);
        }
    }
    out_write(&o, b.b, b.n);

    put_be(tail + 0, MUX_TAG('S', 'E', 'F', 'H'), 4u);
    put_le(tail + 4, 107u, 4u);
    put_le(tail + 8, 1u, 4u);
    put_le(tail + 12, 0x0A300000u, 4u);
    put_le(tail + 16, 24u + mp4_bytes, 4u);
    put_le(tail + 20, 24u + mp4_bytes, 4u);
    put_le(tail + 24, 24u, 4u);
    put_be(tail + 28, MUX_TAG('S', 'E', 'F', 'T'), 4u);
    out_write(&o, tail, 32u);
    out_flush(&o);

    (void)io->close(io->ctx, sfd);
    if (io->close(io->ctx, dfd) != 0) o.ok = 0;
    if (!o.ok) {
        if (io->remove) (void)io->remove(io->ctx, dst_jpg);
        return -9;
    }
    return 0;
}

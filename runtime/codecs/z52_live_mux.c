#include "z52_live_mux_internal.h"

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
void z52_live_mux_out_flush(mux_out_t *o) {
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

void z52_live_mux_out_write(mux_out_t *o, const void *src, uint32_t n) {
    const uint8_t *p = (const uint8_t *)src;
    while (n && o->ok) {
        uint32_t k = o->cap - o->used;
        if (k > n) k = n;
        z52_mem_copy64(o->buf + o->used, p, k);
        o->used += k;
        p += k;
        n -= k;
        if (o->used == o->cap) z52_live_mux_out_flush(o);
    }
}

/* Emit HVCC length-prefixed samples with exactly one 3-byte HEVC AUD per sample
 * (Nikon MOVFS_P splits GOP chunks on AUD boundaries). */
void z52_live_mux_write_nal_stream(mux_out_t *o, const mux_parsed_t *m) {
    for (uint32_t i = 0u; i < m->sample_count && o->ok; i++) {
        if (o->io->cancelled && o->io->cancelled(o->io->ctx)) {
            o->ok = 0;
            break;
        }
        uint8_t aud[7] = {
            0u, 0u, 0u, 3u,
            0x46u, 0x01u, m->samples[i].is_idr ? 0x10u : 0x30u
        };
        z52_live_mux_out_write(o, aud, 7u);
        for (uint32_t k = 0u; k < m->samples[i].nal_count && o->ok; k++) {
            const mux_nal_t *u = &m->nals[m->samples[i].first_nal + k];
            uint8_t nl[4];
            mux_put_be(nl, u->len, 4u);
            z52_live_mux_out_write(o, nl, 4u);
            z52_live_mux_out_write(o, u->ptr, u->len);
        }
    }
}

/* ---- ISO BMFF / QuickTime box builder ---- */
void z52_live_mux_bw(mux_box_t *o, uint32_t v, uint32_t n) {
    if (o->n + n <= o->cap) mux_put_be(o->b + o->n, v, n);
    o->n += n;
}

void z52_live_mux_bw0(mux_box_t *o, uint32_t n) {
    while (n--) z52_live_mux_bw(o, 0u, 1u);
}

void z52_live_mux_bbytes(mux_box_t *o, const void *p, uint32_t n) {
    const uint8_t *s = (const uint8_t *)p;
    while (n--) z52_live_mux_bw(o, *s++, 1u);
}

uint32_t z52_live_mux_bopen(mux_box_t *o, uint32_t tag) {
    uint32_t at = o->n;
    z52_live_mux_bw(o, 0u, 4u);
    z52_live_mux_bw(o, tag, 4u);
    return at;
}

void z52_live_mux_bclose(mux_box_t *o, uint32_t at) {
    if (o->n <= o->cap && o->n >= at + 8u) mux_put_be(o->b + at, o->n - at, 4u);
}

void z52_live_mux_bmatrix_o(mux_box_t *o, uint32_t turn, uint32_t w, uint32_t h) {
    uint32_t a[9] = { 0x00010000u, 0u, 0u, 0u, 0x00010000u, 0u, 0u, 0u, 0x40000000u };
    if (turn == 6u) {
        a[0] = 0u; a[1] = 0x00010000u; a[3] = 0xFFFF0000u; a[4] = 0u; a[6] = h << 16;
    } else if (turn == 8u) {
        a[0] = 0u; a[1] = 0xFFFF0000u; a[3] = 0x00010000u; a[4] = 0u; a[7] = w << 16;
    } else if (turn == 3u) {
        a[0] = 0xFFFF0000u; a[4] = 0xFFFF0000u; a[6] = w << 16; a[7] = h << 16;
    }
    for (uint32_t i = 0u; i < 9u; i++) z52_live_mux_bw(o, a[i], 4u);
}

void z52_live_mux_bmatrix(mux_box_t *o, uint32_t turn) {
    z52_live_mux_bmatrix_o(o, turn, 0u, 0u);
}

/* ---- Annex-B NAL parser ---- */
static int next_nal(const uint8_t *b, uint32_t n, uint32_t *at_io, mux_nal_t *out) {
    uint32_t at = *at_io;
    for (;;) {
        while (at + 3u <= n && !(b[at] == 0u && b[at + 1u] == 0u && b[at + 2u] == 1u)) at++;
        if (at + 3u >= n) {
            *at_io = n;
            return 0;
        }
        uint32_t from = at + 3u;
        uint32_t to = from;
        while (to + 3u <= n && !(b[to] == 0u && b[to + 1u] == 0u && b[to + 2u] <= 1u)) to++;
        uint32_t end = (to + 3u <= n) ? to : n;
        *at_io = end;
        at = end;
        while (end > from && b[end - 1u] == 0u) end--;
        if (end > from) {
            out->ptr = b + from;
            out->len = end - from;
            return 1;
        }
    }
}

int z52_live_mux_parse_hevc_aus(const z52_live_au_t *aus, uint32_t count,
                                uint32_t width, uint32_t height,
                                uint64_t press_pts_us,
                                mux_parsed_t *m,
                                mux_nal_t *nal_buf, uint32_t max_nals,
                                mux_sample_t *samp_buf, uint32_t max_samps,
                                uint8_t *sps_crop_buf, uint32_t sps_crop_cap,
                                uint8_t *scratch_3k) {
    if (!aus || count == 0u || count > max_samps) return -1;
    z52_mem_zero(m, (uint32_t)sizeof(*m));
    m->nals = nal_buf;
    m->samples = samp_buf;

    uint32_t used_nals = 0u;
    uint64_t base_pts = aus[0].pts_us;
    for (uint32_t i = 0u; i < count; i++) {
        if (!aus[i].data || aus[i].bytes == 0u) return -2;
        if (i > 0u && aus[i].pts_us <= aus[i - 1u].pts_us) return -3;
        mux_sample_t *q = &samp_buf[i];
        q->first_nal = used_nals;
        q->nal_count = 0u;
        q->bytes = 7u; /* Mandatory 3-byte HEVC AUD (4B length + 3B AUD NAL) */
        q->is_idr = 0u;

        uint32_t at = 0u;
        mux_nal_t u;
        while (next_nal(aus[i].data, aus[i].bytes, &at, &u)) {
            uint8_t ntype = (uint8_t)((u.ptr[0] >> 1) & 0x3Fu);
            if (ntype == 32u && m->vps.len == 0u) {
                m->vps = u;
            } else if (ntype == 33u && m->sps.len == 0u) {
                m->sps = u;
            } else if (ntype == 34u && m->pps.len == 0u) {
                m->pps = u;
            } else if (ntype <= 21u) {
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

    /* Crop SPS conformance_window (e.g. Wave5 coded 1280x864 -> 1280x852) into caller buffer */
    if (sps_crop_buf && sps_crop_cap >= m->sps.len && scratch_3k && width > 0u && height > 0u) {
        uint32_t cropped_len = 0u;
        if (z52_live_hevc_sps_crop(m->sps.ptr, m->sps.len, width, height,
                                   sps_crop_buf, sps_crop_cap, &cropped_len, scratch_3k) == 0 &&
            cropped_len >= 4u) {
            m->sps.ptr = sps_crop_buf;
            m->sps.len = cropped_len;
        }
    }

    /* Extract exact 23-byte hvcC configuration from SPS PTL; fall back to Main 8-bit 4:2:0 L4.0 */
    if (!scratch_3k || z52_live_hevc_parse_ptl(m->sps.ptr, m->sps.len, m->hevc_config, scratch_3k) != 0) {
        static const uint8_t k_hvcc_fallback[23] = {
            0x01u, 0x01u,
            0x60u, 0x00u, 0x00u, 0x00u,
            0x90u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u,
            120u,
            0xF0u, 0x00u, 0xFCu, 0xFDu, 0xF8u, 0xF8u,
            0x00u, 0x00u, 0x0Fu, 0x03u
        };
        z52_mem_copy64(m->hevc_config, k_hvcc_fallback, 23u);
    }

    /* Detect nominal 29.97/30 fps capture to emit native Nikon 30000/1001 CFR mdhd/stts */
    uint64_t avg_dt = (count > 1u) ? ((aus[count - 1u].pts_us - base_pts) / (uint64_t)(count - 1u)) : 33367ULL;
    if (avg_dt >= 25000ULL && avg_dt <= 42000ULL) {
        m->is_cfr_30000 = 1u;
        uint32_t total = (uint32_t)(((uint64_t)count * 1001000ULL + 15ULL) / 30ULL);
        uint32_t press_idx = 0u;
        for (uint32_t i = 0u; i < count; i++) {
            samp_buf[i].dur_ticks = 33367u;
            if (aus[i].pts_us <= press_pts_us) press_idx = i;
        }
        uint32_t press_rel = (uint32_t)(((uint64_t)press_idx * 1001000ULL + 15ULL) / 30ULL);
        if (press_rel >= total) press_rel = (total > 33367u) ? (total - 33367u) : 0u;
        m->total_ticks = total;
        m->press_ticks = press_rel;
        m->press_dur   = 33367u;
    } else {
        m->is_cfr_30000 = 0u;
        uint32_t last_dur = 33333u;
        uint32_t total = 0u;
        uint32_t press_idx = 0u;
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
            if (aus[i].pts_us <= press_pts_us) press_idx = i;
        }
        uint64_t press_rel = (press_pts_us > base_pts) ? (press_pts_us - base_pts) : 0ULL;
        if (press_rel >= total) press_rel = (total > last_dur) ? (total - last_dur) : 0ULL;
        m->total_ticks = total;
        m->press_ticks = (uint32_t)press_rel;
        m->press_dur   = samp_buf[press_idx].dur_ticks;
    }

    m->nal_count = used_nals;
    m->sample_count = count;
    return 0;
}

void z52_live_mux_write_video_trak(mux_box_t *o, const mux_parsed_t *m,
                                   uint32_t width, uint32_t height,
                                   uint32_t turn, uint32_t mdat_data_off,
                                   int is_apple_mov) {
    uint32_t tr = z52_live_mux_bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t = z52_live_mux_bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    z52_live_mux_bw(o, 0x00000003u, 4u); z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, m->total_ticks, 4u); z52_live_mux_bw0(o, 16u);
    z52_live_mux_bmatrix_o(o, turn, width, height);
    z52_live_mux_bw(o, width << 16, 4u); z52_live_mux_bw(o, height << 16, 4u);
    z52_live_mux_bclose(o, t);

    uint32_t md = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    z52_live_mux_bw0(o, 12u);
    if (m->is_cfr_30000) {
        z52_live_mux_bw(o, 30000u, 4u);
        z52_live_mux_bw(o, m->sample_count * 1001u, 4u);
    } else {
        z52_live_mux_bw(o, 1000000u, 4u);
        z52_live_mux_bw(o, m->total_ticks, 4u);
    }
    z52_live_mux_bw(o, 0x55C4u, 2u); z52_live_mux_bw0(o, 2u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    z52_live_mux_bw0(o, 4u);
    if (is_apple_mov) z52_live_mux_bw(o, MUX_TAG('m', 'h', 'l', 'r'), 4u);
    else z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, MUX_TAG('v', 'i', 'd', 'e'), 4u);
    z52_live_mux_bw0(o, 13u);
    z52_live_mux_bclose(o, t);

    uint32_t mi = z52_live_mux_bopen(o, MUX_TAG('m', 'i', 'n', 'f'));
    t = z52_live_mux_bopen(o, MUX_TAG('v', 'm', 'h', 'd'));
    z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw0(o, 8u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('d', 'i', 'n', 'f'));
    uint32_t dr = z52_live_mux_bopen(o, MUX_TAG('d', 'r', 'e', 'f'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    uint32_t ur = z52_live_mux_bopen(o, MUX_TAG('u', 'r', 'l', ' '));
    z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, ur); z52_live_mux_bclose(o, dr); z52_live_mux_bclose(o, t);

    uint32_t st = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'b', 'l'));
    uint32_t sd = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'd'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    uint32_t av = z52_live_mux_bopen(o, MUX_TAG('h', 'v', 'c', '1'));
    z52_live_mux_bw0(o, 6u); z52_live_mux_bw(o, 1u, 2u); z52_live_mux_bw0(o, 16u);
    z52_live_mux_bw(o, width, 2u); z52_live_mux_bw(o, height, 2u);
    z52_live_mux_bw(o, 0x00480000u, 4u); z52_live_mux_bw(o, 0x00480000u, 4u);
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 2u); z52_live_mux_bw0(o, 32u);
    z52_live_mux_bw(o, 24u, 2u); z52_live_mux_bw(o, 0xFFFFu, 2u);

    /* Exact-PTL ISO/IEC 14496-15 HEVCDecoderConfigurationRecord (hvcC) */
    t = z52_live_mux_bopen(o, MUX_TAG('h', 'v', 'c', 'C'));
    z52_live_mux_bbytes(o, m->hevc_config, 23u);
    /* Array 0: VPS (type 32) */
    z52_live_mux_bw(o, 0x80u | 32u, 1u); z52_live_mux_bw(o, 1u, 2u);
    z52_live_mux_bw(o, m->vps.len, 2u); z52_live_mux_bbytes(o, m->vps.ptr, m->vps.len);
    /* Array 1: SPS (type 33, cropped to target width x height) */
    z52_live_mux_bw(o, 0x80u | 33u, 1u); z52_live_mux_bw(o, 1u, 2u);
    z52_live_mux_bw(o, m->sps.len, 2u); z52_live_mux_bbytes(o, m->sps.ptr, m->sps.len);
    /* Array 2: PPS (type 34) */
    z52_live_mux_bw(o, 0x80u | 34u, 1u); z52_live_mux_bw(o, 1u, 2u);
    z52_live_mux_bw(o, m->pps.len, 2u); z52_live_mux_bbytes(o, m->pps.ptr, m->pps.len);
    z52_live_mux_bclose(o, t);
    z52_live_mux_bclose(o, av);
    z52_live_mux_bclose(o, sd);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 't', 's'));
    z52_live_mux_bw0(o, 4u);
    if (m->is_cfr_30000) {
        z52_live_mux_bw(o, 1u, 4u);
        z52_live_mux_bw(o, m->sample_count, 4u);
        z52_live_mux_bw(o, 1001u, 4u);
    } else {
        z52_live_mux_bw(o, m->sample_count, 4u);
        for (uint32_t i = 0u; i < m->sample_count; i++) {
            z52_live_mux_bw(o, 1u, 4u);
            z52_live_mux_bw(o, m->samples[i].dur_ticks, 4u);
        }
    }
    z52_live_mux_bclose(o, t);

    /* GOP-aligned chunks (one chunk per IDR) matching Nikon MOVFS_P expectations */
    uint32_t chunks = 0u;
    for (uint32_t i = 0u; i < m->sample_count; i++) {
        if (i == 0u || m->samples[i].is_idr) chunks++;
    }

    /* Count distinct stsc run-length entries in O(N) with zero stack arrays */
    uint32_t stsc_entries = 0u;
    uint32_t prev_spc = 0u;
    uint32_t chunk_idx = 0u;
    for (uint32_t i = 0u; i < m->sample_count; ) {
        uint32_t j = i + 1u;
        while (j < m->sample_count && !m->samples[j].is_idr) j++;
        uint32_t spc = j - i;
        if (chunk_idx == 0u || spc != prev_spc || chunk_idx + 1u == chunks) {
            stsc_entries++;
            prev_spc = spc;
        }
        chunk_idx++;
        i = j;
    }

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'c'));
    z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, stsc_entries, 4u);
    prev_spc = 0u;
    chunk_idx = 0u;
    for (uint32_t i = 0u; i < m->sample_count; ) {
        uint32_t j = i + 1u;
        while (j < m->sample_count && !m->samples[j].is_idr) j++;
        uint32_t spc = j - i;
        if (chunk_idx == 0u || spc != prev_spc || chunk_idx + 1u == chunks) {
            z52_live_mux_bw(o, chunk_idx + 1u, 4u);
            z52_live_mux_bw(o, spc, 4u);
            z52_live_mux_bw(o, 1u, 4u);
            prev_spc = spc;
        }
        chunk_idx++;
        i = j;
    }
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'z'));
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, m->sample_count, 4u);
    for (uint32_t i = 0u; i < m->sample_count; i++) z52_live_mux_bw(o, m->samples[i].bytes, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, chunks, 4u);
    uint32_t cur_off = mdat_data_off;
    for (uint32_t i = 0u; i < m->sample_count; i++) {
        if (i == 0u || m->samples[i].is_idr) {
            z52_live_mux_bw(o, cur_off, 4u);
        }
        cur_off += m->samples[i].bytes;
    }
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 's'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, chunks, 4u);
    for (uint32_t i = 0u; i < m->sample_count; i++) {
        if (i == 0u || m->samples[i].is_idr) z52_live_mux_bw(o, i + 1u, 4u);
    }
    z52_live_mux_bclose(o, t);

    z52_live_mux_bclose(o, st);
    z52_live_mux_bclose(o, mi);
    z52_live_mux_bclose(o, md);
    z52_live_mux_bclose(o, tr);
}

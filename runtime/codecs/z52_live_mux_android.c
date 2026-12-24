#include "z52_live_mux_internal.h"
#include "z52_aac_enc.h"

static void write_android_aac_trak(mux_box_t *o,
                                   const uint16_t *frame_sizes,
                                   uint32_t aac_frames,
                                   uint32_t aac_offset) {
    uint32_t total_samples = aac_frames * Z52_AAC_FRAME_SAMPLES;
    uint32_t dur_us = (uint32_t)(((uint64_t)total_samples * 1000000ULL + 47999ULL) / 48000ULL);

    uint32_t tr = z52_live_mux_bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t  = z52_live_mux_bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    z52_live_mux_bw(o, 3u, 4u); z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, 2u, 4u);
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, dur_us, 4u);
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 0x0100u, 2u); z52_live_mux_bw0(o, 2u);
    z52_live_mux_bmatrix(o, 1u); z52_live_mux_bw0(o, 8u);
    z52_live_mux_bclose(o, t);

    uint32_t md = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    z52_live_mux_bw0(o, 12u); z52_live_mux_bw(o, 48000u, 4u);
    z52_live_mux_bw(o, total_samples, 4u); z52_live_mux_bw0(o, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, MUX_TAG('s', 'o', 'u', 'n'), 4u); z52_live_mux_bw0(o, 12u);
    static const char hname[] = "SoundHandler";
    z52_live_mux_bbytes(o, hname, (uint32_t)sizeof(hname));
    z52_live_mux_bclose(o, t);

    uint32_t mi = z52_live_mux_bopen(o, MUX_TAG('m', 'i', 'n', 'f'));
    t = z52_live_mux_bopen(o, MUX_TAG('s', 'm', 'h', 'd')); z52_live_mux_bw0(o, 8u); z52_live_mux_bclose(o, t);
    t = z52_live_mux_bopen(o, MUX_TAG('d', 'i', 'n', 'f'));
    uint32_t dr = z52_live_mux_bopen(o, MUX_TAG('d', 'r', 'e', 'f'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    uint32_t ur = z52_live_mux_bopen(o, MUX_TAG('u', 'r', 'l', ' '));
    z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, ur); z52_live_mux_bclose(o, dr); z52_live_mux_bclose(o, t);

    uint32_t st = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'b', 'l'));
    uint32_t sd = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'd'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    uint32_t mp4a = z52_live_mux_bopen(o, MUX_TAG('m', 'p', '4', 'a'));
    z52_live_mux_bw0(o, 6u); z52_live_mux_bw(o, 1u, 2u);   /* data_reference_index = 1 */
    z52_live_mux_bw0(o, 8u);
    z52_live_mux_bw(o, 2u, 2u);               /* channelcount = 2 */
    z52_live_mux_bw(o, 16u, 2u);              /* samplesize = 16 */
    z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, 48000u << 16, 4u);     /* samplerate 16.16 fixed */
    uint32_t esds = z52_live_mux_bopen(o, MUX_TAG('e', 's', 'd', 's'));
    z52_live_mux_bw0(o, 4u);                  /* version/flags */
    /* ES_Descriptor (tag 0x03) -> DecoderConfigDescriptor (0x04, objectType=0x40 AAC)
     * -> DecoderSpecificInfo (0x05, 0x11 0x90 = AAC-LC 48 kHz stereo) -> SLConfig (0x06) */
    static const uint8_t esds_body[27] = {
        0x03u, 25u, 0x00u, 0x02u, 0x00u,
        0x04u, 17u, 0x40u, 0x15u, 0x00u, 0x06u, 0x00u,
        0x00u, 0x01u, 0xF4u, 0x00u, /* maxBitrate = 128000 */
        0x00u, 0x01u, 0xF4u, 0x00u, /* avgBitrate = 128000 */
        0x05u, 2u, 0x11u, 0x90u,    /* AudioSpecificConfig: AAC-LC, 48000 Hz, 2ch */
        0x06u, 1u, 0x02u
    };
    z52_live_mux_bbytes(o, esds_body, 27u);
    z52_live_mux_bclose(o, esds);
    z52_live_mux_bclose(o, mp4a);
    z52_live_mux_bclose(o, sd);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 't', 's'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bw(o, aac_frames, 4u); z52_live_mux_bw(o, Z52_AAC_FRAME_SAMPLES, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'c'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bw(o, aac_frames, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'z'));
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, aac_frames, 4u);
    for (uint32_t i = 0u; i < aac_frames; i++) {
        z52_live_mux_bw(o, frame_sizes[i], 4u);
    }
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, aac_offset, 4u);
    z52_live_mux_bclose(o, t);

    z52_live_mux_bclose(o, st);
    z52_live_mux_bclose(o, mi);
    z52_live_mux_bclose(o, md);
    z52_live_mux_bclose(o, tr);
}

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
    mux_put_be(out, 0xFFE10000u, 4u);
    z52_mem_copy64(out + n, p0, (uint32_t)(sizeof(p0) - 1u)); n += (uint32_t)(sizeof(p0) - 1u);
    n += fmt_dec(out + n, press_us);
    z52_mem_copy64(out + n, p1, (uint32_t)(sizeof(p1) - 1u)); n += (uint32_t)(sizeof(p1) - 1u);
    n += fmt_dec(out + n, mp4_bytes + 32u); /* includes 32-byte Samsung SEFT trailer */
    z52_mem_copy64(out + n, p2, (uint32_t)(sizeof(p2) - 1u)); n += (uint32_t)(sizeof(p2) - 1u);
    mux_put_be(out + 2u, n - 2u, 2u);
    return n;
}

static uint32_t patch_exif_android_oppo(uint8_t *seg, uint32_t seg_len) {
    if (seg_len < 32u) return 1u;
    uint8_t *t = seg + 10u;
    uint32_t n = seg_len - 10u;
    int big = (t[0] == 'M' && t[1] == 'M') ? 1 : (t[0] == 'I' && t[1] == 'I') ? 0 : -1;
    if (big < 0) return 1u;
    uint32_t ifd = mux_get_u(t + 4u, 4u, big), sub = 0u, turn = 1u;
    for (uint32_t pass = 0u; pass < 2u; pass++) {
        if (ifd + 2u > n) break;
        uint32_t cnt = mux_get_u(t + ifd, 2u, big);
        for (uint32_t i = 0u; i < cnt && i < 128u; i++) {
            uint32_t e = ifd + 2u + i * 12u;
            if (e + 12u > n) break;
            uint32_t tag = mux_get_u(t + e, 2u, big);
            if (pass == 0u && tag == 0x0112u) turn = mux_get_u(t + e + 8u, 2u, big);
            else if (pass == 0u && tag == 0x8769u) sub = mux_get_u(t + e + 8u, 4u, big);
            else if (pass == 1u && tag == 0x9286u) {
                uint32_t sz = mux_get_u(t + e + 4u, 4u, big);
                uint32_t at = mux_get_u(t + e + 8u, 4u, big);
                if (sz >= 21u && at + sz <= n) {
                    int blank = 1;
                    for (uint32_t k = 8u; k < sz; k++) {
                        if (t[at + k] != 0u && t[at + k] != ' ') { blank = 0; break; }
                    }
                    if (blank) {
                        mux_put_u(t + e + 4u, 21u, 4u, big);
                        static const uint8_t oppo[21] = {
                            'A','S','C','I','I', 0, 0, 0,
                            'o','p','l','u','s','_','8','3','8','8','6','0','8'
                        };
                        z52_mem_copy64(t + at, oppo, 21u);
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
                              const z52_live_pcm_t *pcm,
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
    int prc = z52_live_mux_parse_hevc_aus(aus, au_count, press_pts_us, &m,
                                          nals, Z52_LIVE_MUX_MAX_NALS,
                                          samps, Z52_LIVE_MUX_MAX_FRAMES);
    if (prc != 0) return prc;

    /* Optional AAC-LC encoding into upper work_buf region when caller provides >= 224 KiB.
     * Keep aac_sizes[256] inside work_buf (zero stack bloat) and yield every 4 frames. */
    uint8_t *aac_stream = NULL;
    uint16_t *aac_sizes = NULL;
    uint32_t aac_frames = 0u;
    uint32_t aac_total_bytes = 0u;
    uint32_t moov_cap = work_bytes - moov_off_in_work - 2048u;

    if (pcm && pcm->samples && pcm->frames >= Z52_AAC_FRAME_SAMPLES &&
        work_bytes >= Z52_LIVE_MUX_AAC_WORK_MIN) {
        uint32_t sizes_off = (moov_off_in_work + 16384u + 15u) & ~15u;
        uint32_t enc_off   = (sizes_off + 256u * (uint32_t)sizeof(uint16_t) + 15u) & ~15u;
        uint32_t aac_off   = (enc_off + (uint32_t)sizeof(z52_aac_enc_t) + 15u) & ~15u;
        uint32_t xmp_reserve = 2048u;
        if (aac_off + xmp_reserve < work_bytes) {
            aac_sizes = (uint16_t *)(void *)(work_buf + sizes_off);
            z52_aac_enc_t *enc = (z52_aac_enc_t *)(work_buf + enc_off);
            aac_stream = work_buf + aac_off;
            uint32_t aac_cap = work_bytes - xmp_reserve - aac_off;
            uint32_t want = pcm->frames / Z52_AAC_FRAME_SAMPLES;
            if (want > 256u) want = 256u;
            z52_aac_enc_init(enc);
            for (uint32_t i = 0u; i < want; i++) {
                if (io->cancelled && io->cancelled(io->ctx)) return -20;
                if (aac_total_bytes + Z52_AAC_MAX_FRAME_OUT > aac_cap) break;
                int n = z52_aac_enc_frame(enc,
                                          pcm->samples + (uint64_t)i * Z52_AAC_FRAME_SAMPLES * 2u,
                                          aac_stream + aac_total_bytes,
                                          aac_cap - aac_total_bytes);
                if (n <= 0 || n > 65535) { aac_frames = 0u; aac_total_bytes = 0u; break; }
                aac_sizes[i] = (uint16_t)n;
                aac_total_bytes += (uint32_t)n;
                aac_frames++;
                if (io->yield && (i & 3u) == 3u) io->yield(io->ctx);
            }
            if (aac_frames > 0u) {
                moov_cap = sizes_off - moov_off_in_work;
            }
        }
    }

    /* Balanced 50/50 read+write chunks (e.g. 1 MiB + 1 MiB) when io_bytes >= 512 KiB */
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
        uint32_t seglen = 2u + mux_get_u(rbuf + off + 2u, 2u, 1);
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
    mux_box_t b = { work_buf + moov_off_in_work, 0u, moov_cap };
    uint32_t mv = z52_live_mux_bopen(&b, MUX_TAG('m', 'o', 'o', 'v'));
    uint32_t mh = z52_live_mux_bopen(&b, MUX_TAG('m', 'v', 'h', 'd'));
    z52_live_mux_bw0(&b, 12u); z52_live_mux_bw(&b, 1000000u, 4u); z52_live_mux_bw(&b, m.total_ticks, 4u);
    z52_live_mux_bw(&b, 0x00010000u, 4u); z52_live_mux_bw(&b, 0x0100u, 2u); z52_live_mux_bw0(&b, 10u);
    z52_live_mux_bmatrix(&b, 1u); z52_live_mux_bw0(&b, 24u);
    z52_live_mux_bw(&b, (aac_frames > 0u) ? 3u : 2u, 4u);
    z52_live_mux_bclose(&b, mh);
    z52_live_mux_write_video_trak(&b, &m, width, height, turn, 40u, 0);
    if (aac_frames > 0u) {
        write_android_aac_trak(&b, aac_sizes, aac_frames, 40u + m.video_payload);
    }
    z52_live_mux_bclose(&b, mv);
    if (b.n > b.cap) {
        (void)io->close(io->ctx, sfd);
        return -7;
    }

    uint32_t mp4_bytes = 40u + m.video_payload + aac_total_bytes + b.n;
    uint8_t *xmp_buf = work_buf + work_bytes - 2048u;
    uint32_t xmp_len = build_motion_xmp(xmp_buf, mp4_bytes, m.press_ticks);

    int dfd = -1;
    if (io->create_excl(io->ctx, dst_jpg, &dfd) != 0 || dfd < 0) {
        (void)io->close(io->ctx, sfd);
        return -8;
    }

    mux_out_t o = { io, dfd, wbuf, wcap, 0u, 1 };
    uint8_t soi[2] = { 0xFFu, 0xD8u };
    z52_live_mux_out_write(&o, soi, 2u);
    z52_live_mux_out_write(&o, xmp_buf, xmp_len);

    /* Copy stock segments before SOS, skipping duplicate XMP and stale MPF */
    for (off = 2u; off < scan_off && o.ok; ) {
        uint8_t mk = rbuf[off + 1u];
        uint32_t seglen = 2u + mux_get_u(rbuf + off + 2u, 2u, 1);
        uint32_t tag = (seglen >= 8u) ? mux_get_u(rbuf + off + 4u, 4u, 1) : 0u;
        int skip = (mk == 0xE1u && tag == MUX_TAG('h', 't', 't', 'p')) ||
                   (mk == 0xE2u && tag == MUX_TAG('M', 'P', 'F', 0));
        if (!skip) z52_live_mux_out_write(&o, rbuf + off, seglen);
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
        z52_live_mux_out_write(&o, rbuf + start, pos - start);
    }

    /* Samsung SEF block header + MP4 + SEFT trailer */
    uint8_t tail[32];
    mux_put_le(tail + 0, 0x0A300000u, 4u);
    mux_put_le(tail + 4, 16u, 4u);
    z52_mem_copy64(tail + 8, "MotionPhoto_Data", 16u);
    z52_live_mux_out_write(&o, tail, 24u);

    uint8_t mp4h[40];
    mux_put_be(mp4h + 0, 32u, 4u); mux_put_be(mp4h + 4, MUX_TAG('f', 't', 'y', 'p'), 4u);
    mux_put_be(mp4h + 8, MUX_TAG('i', 's', 'o', 'm'), 4u); mux_put_be(mp4h + 12, 512u, 4u);
    mux_put_be(mp4h + 16, MUX_TAG('i', 's', 'o', 'm'), 4u); mux_put_be(mp4h + 20, MUX_TAG('i', 's', 'o', '2'), 4u);
    mux_put_be(mp4h + 24, MUX_TAG('h', 'v', 'c', '1'), 4u); mux_put_be(mp4h + 28, MUX_TAG('m', 'p', '4', '1'), 4u);
    mux_put_be(mp4h + 32, 8u + m.video_payload + aac_total_bytes, 4u);
    mux_put_be(mp4h + 36, MUX_TAG('m', 'd', 'a', 't'), 4u);
    z52_live_mux_out_write(&o, mp4h, 40u);

    z52_live_mux_write_nal_stream(&o, &m);
    if (aac_frames > 0u && aac_total_bytes > 0u && o.ok) {
        z52_live_mux_out_write(&o, aac_stream, aac_total_bytes);
    }
    z52_live_mux_out_write(&o, b.b, b.n);

    mux_put_be(tail + 0, MUX_TAG('S', 'E', 'F', 'H'), 4u);
    mux_put_le(tail + 4, 107u, 4u);
    mux_put_le(tail + 8, 1u, 4u);
    mux_put_le(tail + 12, 0x0A300000u, 4u);
    mux_put_le(tail + 16, 24u + mp4_bytes, 4u);
    mux_put_le(tail + 20, 24u + mp4_bytes, 4u);
    mux_put_le(tail + 24, 24u, 4u);
    mux_put_be(tail + 28, MUX_TAG('S', 'E', 'F', 'T'), 4u);
    z52_live_mux_out_write(&o, tail, 32u);
    z52_live_mux_out_flush(&o);

    (void)io->close(io->ctx, sfd);
    if (io->close(io->ctx, dfd) != 0) o.ok = 0;
    if (!o.ok) {
        if (io->remove) (void)io->remove(io->ctx, dst_jpg);
        return -9;
    }
    return 0;
}

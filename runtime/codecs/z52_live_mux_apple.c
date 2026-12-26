#include "z52_live_mux_internal.h"

/* Apple Live Photo still-image-time metadata track (strictly emitted as LAST child of moov
 * so Nikon MOVFS_P can trim it in RAM while iPhone/macOS Photos reads full Live Photo). */
static void write_apple_mebx_trak(mux_box_t *o, const mux_parsed_t *m,
                                  uint32_t track_id, uint32_t mebx_off) {
    static const char key_still[] = "com.apple.quicktime.still-image-time";
    uint32_t start = m->press_ticks;
    uint32_t delta = m->press_dur ? m->press_dur : 33367u;
    uint32_t tr = z52_live_mux_bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t = z52_live_mux_bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    z52_live_mux_bw(o, 0x00000003u, 4u); z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, track_id, 4u); z52_live_mux_bw0(o, 4u);
    z52_live_mux_bw(o, start + delta, 4u); z52_live_mux_bw0(o, 16u);
    z52_live_mux_bmatrix(o, 1u); z52_live_mux_bw0(o, 8u);
    z52_live_mux_bclose(o, t);

    uint32_t tf = z52_live_mux_bopen(o, MUX_TAG('t', 'r', 'e', 'f'));
    t = z52_live_mux_bopen(o, MUX_TAG('c', 'd', 's', 'c'));
    z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, t);
    z52_live_mux_bclose(o, tf);

    uint32_t ed = z52_live_mux_bopen(o, MUX_TAG('e', 'd', 't', 's'));
    t = z52_live_mux_bopen(o, MUX_TAG('e', 'l', 's', 't'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, start ? 2u : 1u, 4u);
    if (start) {
        z52_live_mux_bw(o, start, 4u);
        z52_live_mux_bw(o, 0xFFFFFFFFu, 4u);
        z52_live_mux_bw(o, 0x00010000u, 4u);
    }
    z52_live_mux_bw(o, delta, 4u);
    z52_live_mux_bw(o, 0u, 4u);
    z52_live_mux_bw(o, 0x00010000u, 4u);
    z52_live_mux_bclose(o, t);
    z52_live_mux_bclose(o, ed);

    uint32_t md = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    z52_live_mux_bw0(o, 12u); z52_live_mux_bw(o, 1000000u, 4u); z52_live_mux_bw(o, delta, 4u);
    z52_live_mux_bw(o, 0x55C4u, 2u); z52_live_mux_bw0(o, 2u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, MUX_TAG('m', 'h', 'l', 'r'), 4u);
    z52_live_mux_bw(o, MUX_TAG('m', 'e', 't', 'a'), 4u); z52_live_mux_bw0(o, 13u);
    z52_live_mux_bclose(o, t);

    uint32_t mi = z52_live_mux_bopen(o, MUX_TAG('m', 'i', 'n', 'f'));
    t = z52_live_mux_bopen(o, MUX_TAG('n', 'm', 'h', 'd'));
    z52_live_mux_bw0(o, 4u);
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
    uint32_t mb = z52_live_mux_bopen(o, MUX_TAG('m', 'e', 'b', 'x'));
    z52_live_mux_bw0(o, 6u); z52_live_mux_bw(o, 1u, 2u);
    uint32_t ke = z52_live_mux_bopen(o, MUX_TAG('k', 'e', 'y', 's'));
    uint32_t kd = z52_live_mux_bopen(o, 1u);
    uint32_t ki = z52_live_mux_bopen(o, MUX_TAG('k', 'e', 'y', 'd'));
    z52_live_mux_bw(o, MUX_TAG('m', 'd', 't', 'a'), 4u);
    z52_live_mux_bbytes(o, key_still, (uint32_t)(sizeof(key_still) - 1u));
    z52_live_mux_bclose(o, ki);
    uint32_t dt = z52_live_mux_bopen(o, MUX_TAG('d', 't', 'y', 'p'));
    z52_live_mux_bw(o, 0u, 4u); z52_live_mux_bw(o, 65u, 4u); /* signed 8-bit integer dtype 65 */
    z52_live_mux_bclose(o, dt);
    z52_live_mux_bclose(o, kd);
    z52_live_mux_bclose(o, ke);
    z52_live_mux_bclose(o, mb);
    z52_live_mux_bclose(o, sd);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 't', 's'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, delta, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'c'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'z'));
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bw(o, 9u, 4u); /* 9-byte mebx sample payload: 00000009 00000001 FF */
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, mebx_off, 4u);
    z52_live_mux_bclose(o, t);

    z52_live_mux_bclose(o, st);
    z52_live_mux_bclose(o, mi);
    z52_live_mux_bclose(o, md);
    z52_live_mux_bclose(o, tr);
}

static void write_apple_meta(mux_box_t *o, const char *uuid_36) {
    static const char key_cid[] = "com.apple.quicktime.content.identifier";
    uint32_t ulen = mux_strlen(uuid_36);
    uint32_t me = z52_live_mux_bopen(o, MUX_TAG('m', 'e', 't', 'a'));
    uint32_t h = z52_live_mux_bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, MUX_TAG('m', 'd', 't', 'a'), 4u); z52_live_mux_bw0(o, 13u);
    z52_live_mux_bclose(o, h);

    uint32_t ks = z52_live_mux_bopen(o, MUX_TAG('k', 'e', 'y', 's'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u);
    uint32_t k1 = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 't', 'a'));
    z52_live_mux_bbytes(o, key_cid, (uint32_t)(sizeof(key_cid) - 1u));
    z52_live_mux_bclose(o, k1);
    z52_live_mux_bclose(o, ks);

    uint32_t il = z52_live_mux_bopen(o, MUX_TAG('i', 'l', 's', 't'));
    uint32_t it = z52_live_mux_bopen(o, 1u);
    uint32_t da = z52_live_mux_bopen(o, MUX_TAG('d', 'a', 't', 'a'));
    z52_live_mux_bw(o, 1u, 4u); /* UTF-8 */
    z52_live_mux_bw0(o, 4u);
    z52_live_mux_bbytes(o, uuid_36, ulen);
    z52_live_mux_bclose(o, da);
    z52_live_mux_bclose(o, it);
    z52_live_mux_bclose(o, il);
    z52_live_mux_bclose(o, me);
}

static void write_apple_lpcm_trak(mux_box_t *o,
                                  const z52_live_pcm_t *pcm,
                                  uint64_t video_first_us,
                                  uint32_t pcm_offset) {
    uint32_t frames = pcm->frames;
    uint64_t delay_us = (pcm->first_us > video_first_us) ? (pcm->first_us - video_first_us) : 0ULL;
    if (delay_us > 1000000ULL) delay_us = 0ULL;
    uint32_t dur_us = (uint32_t)(((uint64_t)frames * 1000000ULL + 47999ULL) / 48000ULL);
    uint32_t total_us = dur_us + (uint32_t)delay_us;

    uint32_t tr = z52_live_mux_bopen(o, MUX_TAG('t', 'r', 'a', 'k'));
    uint32_t t  = z52_live_mux_bopen(o, MUX_TAG('t', 'k', 'h', 'd'));
    z52_live_mux_bw(o, 7u, 4u); z52_live_mux_bw0(o, 8u); z52_live_mux_bw(o, 2u, 4u);
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, total_us, 4u);
    z52_live_mux_bw0(o, 8u); z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 0x0100u, 2u); z52_live_mux_bw0(o, 2u);
    z52_live_mux_bmatrix(o, 1u); z52_live_mux_bw0(o, 8u);
    z52_live_mux_bclose(o, t);

    if (delay_us > 0ULL) {
        uint32_t ed = z52_live_mux_bopen(o, MUX_TAG('e', 'd', 't', 's'));
        uint32_t el = z52_live_mux_bopen(o, MUX_TAG('e', 'l', 's', 't'));
        z52_live_mux_bw(o, 0u, 4u); z52_live_mux_bw(o, 2u, 4u);
        z52_live_mux_bw(o, (uint32_t)delay_us, 4u); z52_live_mux_bw(o, 0xFFFFFFFFu, 4u);
        z52_live_mux_bw(o, 1u, 2u); z52_live_mux_bw(o, 0u, 2u);
        z52_live_mux_bw(o, dur_us, 4u); z52_live_mux_bw(o, 0u, 4u);
        z52_live_mux_bw(o, 1u, 2u); z52_live_mux_bw(o, 0u, 2u);
        z52_live_mux_bclose(o, el); z52_live_mux_bclose(o, ed);
    }

    uint32_t md = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'i', 'a'));
    t = z52_live_mux_bopen(o, MUX_TAG('m', 'd', 'h', 'd'));
    z52_live_mux_bw0(o, 12u); z52_live_mux_bw(o, 48000u, 4u); z52_live_mux_bw(o, frames, 4u); z52_live_mux_bw0(o, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('h', 'd', 'l', 'r'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, MUX_TAG('m', 'h', 'l', 'r'), 4u);
    z52_live_mux_bw(o, MUX_TAG('s', 'o', 'u', 'n'), 4u); z52_live_mux_bw0(o, 12u);
    static const uint8_t hname[11] = { 10u, 'L','i','v','e',' ','a','u','d','i','o' };
    z52_live_mux_bbytes(o, hname, 11u);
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
    /* Standard QuickTime 48 kHz 2ch 24-bit signed LE lpcm SoundSampleDescription v2 */
    static const uint8_t lpcm_desc[72] = {
        0,0,0,72, 'l','p','c','m', 0,0,0,0, 0,0,0,1, 0,2,0,0, 0,0,0,0,
        0,3,0,16, 255,254,0,0, 0,1,0,0, 0,0,0,72, 64,231,112,0, 0,0,0,0,
        0,0,0,2, 127,0,0,0, 0,0,0,24, 0,0,0,12, 0,0,0,6, 0,0,0,1
    };
    z52_live_mux_bbytes(o, lpcm_desc, 72u);
    z52_live_mux_bclose(o, sd);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 't', 's'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, frames, 4u); z52_live_mux_bw(o, 1u, 4u);
    z52_live_mux_bclose(o, t);

    uint32_t chunks = (frames + 24023u) / 24024u;
    uint32_t last = frames - (chunks - 1u) * 24024u;
    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'c'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, (chunks > 1u && last != 24024u) ? 2u : 1u, 4u);
    z52_live_mux_bw(o, 1u, 4u); z52_live_mux_bw(o, (chunks == 1u) ? last : 24024u, 4u); z52_live_mux_bw(o, 1u, 4u);
    if (chunks > 1u && last != 24024u) {
        z52_live_mux_bw(o, chunks, 4u); z52_live_mux_bw(o, last, 4u); z52_live_mux_bw(o, 1u, 4u);
    }
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 's', 'z'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, 6u, 4u); z52_live_mux_bw(o, frames, 4u);
    z52_live_mux_bclose(o, t);

    t = z52_live_mux_bopen(o, MUX_TAG('s', 't', 'c', 'o'));
    z52_live_mux_bw0(o, 4u); z52_live_mux_bw(o, chunks, 4u);
    for (uint32_t j = 0u; j < chunks; j++) {
        z52_live_mux_bw(o, pcm_offset + j * 24024u * 6u, 4u);
    }
    z52_live_mux_bclose(o, t);

    z52_live_mux_bclose(o, st);
    z52_live_mux_bclose(o, mi);
    z52_live_mux_bclose(o, md);
    z52_live_mux_bclose(o, tr);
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
                           const z52_live_pcm_t *pcm,
                           const z52_live_preview_t *preview,
                           uint8_t *work_buf,
                           uint32_t work_bytes,
                           uint8_t *io_buf,
                           uint32_t io_bytes) {
    if (!io || !mov_path || !uuid_36 || !work_buf || !io_buf) return -1;
    if (work_bytes < Z52_LIVE_MUX_WORK_MIN || io_bytes < Z52_LIVE_MUX_IO_BUF_MIN) return -2;

    uint32_t off = 0u;
    mux_nal_t *nals = (mux_nal_t *)(void *)(work_buf + off);
    off += (uint32_t)(Z52_LIVE_MUX_MAX_NALS * sizeof(mux_nal_t));
    mux_sample_t *samps = (mux_sample_t *)(void *)(work_buf + off);
    off += (uint32_t)(Z52_LIVE_MUX_MAX_FRAMES * sizeof(mux_sample_t));
    off = (off + 15u) & ~15u;
    uint8_t *sps_crop_buf = work_buf + off;
    off += MUX_SPS_BUF_BYTES;
    uint8_t *nikon_scr = work_buf + off;
    off += MUX_NIKON_SCR_BYTES;
    uint32_t moov_off_in_work = off;
    if (moov_off_in_work + 24576u > work_bytes) return -3;

    mux_parsed_t m;
    int prc = z52_live_mux_parse_hevc_aus(aus, au_count, width, height, press_pts_us, &m,
                                          nals, Z52_LIVE_MUX_MAX_NALS,
                                          samps, Z52_LIVE_MUX_MAX_FRAMES,
                                          sps_crop_buf, MUX_SPS_BUF_BYTES, nikon_scr);
    if (prc != 0) return prc;

    int has_audio = (pcm && pcm->samples && pcm->frames > 0u && pcm->frames <= 240000u) ? 1 : 0;
    uint32_t audio_bytes = has_audio ? (pcm->frames * 6u) : 0u;
    uint32_t turn = (orientation >= 1u && orientation <= 8u) ? orientation : 1u;

    /* Nikon MOV layout:
     *   ftyp (24 B: 'qt  ', 0, 'qt  ', 'niko') + mdat hdr (8 B)
     *   + video_payload + [lpcm] + mebx_sample (9 B)
     *   + moov: [mvhd][trak(vide)][trak(soun)][udta/NCDT][meta UUID][trak(mebx) LAST] */
    const uint32_t ftyp_sz = 24u;
    const uint32_t mdat_hdr_sz = 8u;
    const uint32_t mdat_data_off = ftyp_sz + mdat_hdr_sz;
    const uint32_t audio_off = mdat_data_off + m.video_payload;
    const uint32_t mebx_off = audio_off + audio_bytes;
    const uint32_t mdat_total = mdat_hdr_sz + m.video_payload + audio_bytes + 9u;

    mux_box_t b = { work_buf + moov_off_in_work, 0u, work_bytes - moov_off_in_work };
    uint32_t mv = z52_live_mux_bopen(&b, MUX_TAG('m', 'o', 'o', 'v'));
    uint32_t mh = z52_live_mux_bopen(&b, MUX_TAG('m', 'v', 'h', 'd'));
    z52_live_mux_bw0(&b, 12u); z52_live_mux_bw(&b, 1000000u, 4u); z52_live_mux_bw(&b, m.total_ticks, 4u);
    z52_live_mux_bw(&b, 0x00010000u, 4u); z52_live_mux_bw(&b, 0x0100u, 2u); z52_live_mux_bw0(&b, 10u);
    z52_live_mux_bmatrix(&b, 1u); z52_live_mux_bw0(&b, 24u); z52_live_mux_bw(&b, has_audio ? 4u : 3u, 4u);
    z52_live_mux_bclose(&b, mh);

    z52_live_mux_write_video_trak(&b, &m, width, height, turn, mdat_data_off, 1);
    if (has_audio) {
        write_apple_lpcm_trak(&b, pcm, aus[0].pts_us, audio_off);
    }
    if (z52_live_nikon_write_udta(&b, width, height, m.sample_count, turn,
                                  has_audio ? MUX_NIKON_AUD_LPCM : MUX_NIKON_AUD_NONE,
                                  preview, nikon_scr, io) != 0) {
        return -9;
    }
    write_apple_meta(&b, uuid_36);
    write_apple_mebx_trak(&b, &m, has_audio ? 3u : 2u, mebx_off);
    z52_live_mux_bclose(&b, mv);
    if (b.n > b.cap) return -10;

    if (io->cancelled && io->cancelled(io->ctx)) return -20;
    int fd = -1;
    if (io->create_excl(io->ctx, mov_path, &fd) != 0 || fd < 0) return -11;

    uint32_t chunk_cap = (io_bytes > 262144u) ? 262144u : io_bytes;
    mux_out_t o = { io, fd, io_buf, chunk_cap, 0u, 1 };
    uint8_t hdr[32];
    mux_put_be(hdr + 0,  ftyp_sz, 4u);
    mux_put_be(hdr + 4,  MUX_TAG('f', 't', 'y', 'p'), 4u);
    mux_put_be(hdr + 8,  MUX_TAG('q', 't', ' ', ' '), 4u);
    mux_put_be(hdr + 12, 0u, 4u);
    mux_put_be(hdr + 16, MUX_TAG('q', 't', ' ', ' '), 4u);
    mux_put_be(hdr + 20, MUX_TAG('n', 'i', 'k', 'o'), 4u);
    mux_put_be(hdr + 24, mdat_total, 4u);
    mux_put_be(hdr + 28, MUX_TAG('m', 'd', 'a', 't'), 4u);
    z52_live_mux_out_write(&o, hdr, 32u);

    z52_live_mux_write_nal_stream(&o, &m);

    if (has_audio && o.ok) {
        /* Losslessly pack s16le stereo -> signed LE24 (6 bytes/frame, 192 B stack) */
        uint8_t pk[32u * 6u];
        uint32_t rem = pcm->frames;
        uint32_t iter = 0u;
        const int16_t *sp = pcm->samples;
        while (rem > 0u && o.ok) {
            if (io->cancelled && io->cancelled(io->ctx)) { o.ok = 0; break; }
            uint32_t n = (rem > 32u) ? 32u : rem;
            for (uint32_t j = 0u; j < n; j++) {
                uint16_t l = (uint16_t)sp[2u * j];
                uint16_t r = (uint16_t)sp[2u * j + 1u];
                uint32_t q = j * 6u;
                pk[q + 0u] = 0u; pk[q + 1u] = (uint8_t)(l & 0xFFu); pk[q + 2u] = (uint8_t)(l >> 8);
                pk[q + 3u] = 0u; pk[q + 4u] = (uint8_t)(r & 0xFFu); pk[q + 5u] = (uint8_t)(r >> 8);
            }
            z52_live_mux_out_write(&o, pk, n * 6u);
            sp += n * 2u;
            rem -= n;
            if (io->yield && ((++iter) & 63u) == 0u) io->yield(io->ctx);
        }
    }

    static const uint8_t mebx_sample[9] = { 0, 0, 0, 9, 0, 0, 0, 1, 0xFFu };
    z52_live_mux_out_write(&o, mebx_sample, 9u);

    z52_live_mux_out_write(&o, b.b, b.n);
    z52_live_mux_out_flush(&o);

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

    uint32_t ifd = mux_get_u(t + 4u, 4u, big);
    uint32_t exif_ifd = 0u;
    uint32_t orient = 1u;

    for (uint32_t pass = 0u; pass < 2u; pass++) {
        if (n < 2u || ifd > n - 2u) break;
        uint32_t cnt = mux_get_u(t + ifd, 2u, big);
        for (uint32_t i = 0u; i < cnt && i < 128u; i++) {
            uint32_t e = ifd + 2u + i * 12u;
            if (n < 12u || e > n - 12u) break;
            uint32_t tag = mux_get_u(t + e, 2u, big);
            if (pass == 0u && tag == 0x0112u) {
                orient = mux_get_u(t + e + 8u, 2u, big);
            } else if (pass == 0u && tag == 0x8769u) {
                exif_ifd = mux_get_u(t + e + 8u, 4u, big);
            } else if (pass == 1u && tag == 0x927Cu) {
                /* MakerNote found: overwrite in-place with Apple iOS MakerNote (tag 0x0011 = UUID) */
                uint32_t mn_len = mux_get_u(t + e + 4u, 4u, big);
                uint32_t mn_off = mux_get_u(t + e + 8u, 4u, big);
                /* Need: "Apple iOS\0\0\1MM" (14) + count(2) + entry(12) + next(4) + uuid(37) = 69 B */
                if (mn_len < 72u || mn_off > n || mn_len > n - mn_off) return -3;
                uint8_t *mn = t + mn_off;
                z52_mem_zero(mn, mn_len);
                static const uint8_t apple_hdr[14] = {
                    'A','p','p','l','e',' ','i','O','S', 0, 0, 1, 'M', 'M'
                };
                z52_mem_copy64(mn, apple_hdr, 14u);
                mux_put_be(mn + 14u, 1u, 2u);           /* 1 IFD entry */
                mux_put_be(mn + 16u, 0x0011u, 2u);      /* Tag 0x0011: ContentIdentifier */
                mux_put_be(mn + 18u, 2u, 2u);           /* Type 2 = ASCII */
                mux_put_be(mn + 20u, 37u, 4u);          /* 36 chars + NUL */
                mux_put_be(mn + 24u, 32u, 4u);          /* Offset relative to mn */
                mux_put_be(mn + 28u, 0u, 4u);           /* Next IFD = 0 */
                z52_mem_copy64(mn + 32u, uuid_36, 36u);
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
    if (io->cancelled && io->cancelled(io->ctx)) return -20;
    /* Cap each read/write burst to 256 KiB so preemption (Playback/Movie switch) cancels in <20 ms
     * while easily fitting the max 64 KiB APP1 EXIF segment in the initial read. */
    uint32_t chunk = (io_bytes > 262144u) ? 262144u : io_bytes;
    int sfd = -1, dfd = -1;
    if (io->open_read(io->ctx, src_jpg, &sfd) != 0 || sfd < 0) return -2;

    uint32_t got = 0u;
    if (io->read(io->ctx, sfd, io_buf, chunk, &got) != 0 || got < 64u) {
        (void)io->close(io->ctx, sfd);
        return -3;
    }
    if (io_buf[0] != 0xFFu || io_buf[1] != 0xD8u) {
        (void)io->close(io->ctx, sfd);
        return -4;
    }

    uint32_t off = 2u;
    int patched = 0;
    while (off + 2u <= got && io_buf[off] == 0xFFu) {
        while (off + 1u < got && io_buf[off + 1u] == 0xFFu) off++;
        if (off + 2u > got) break;
        uint8_t marker = io_buf[off + 1u];
        if (marker == 0xDAu || marker == 0xD9u) break; /* SOS / EOI */
        if (marker == 0x01u || (marker >= 0xD0u && marker <= 0xD8u)) {
            off += 2u;
            continue;
        }
        if (off + 4u > got) break;
        uint32_t seglen = 2u + mux_get_u(io_buf + off + 2u, 2u, 1);
        if (seglen < 4u || seglen > got - off) break;
        if (marker == 0xE1u && seglen >= 32u &&
            io_buf[off + 4u] == 'E' && io_buf[off + 5u] == 'x' &&
            io_buf[off + 6u] == 'i' && io_buf[off + 7u] == 'f' &&
            io_buf[off + 8u] == 0u && io_buf[off + 9u] == 0u) {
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

    if (io->cancelled && io->cancelled(io->ctx)) {
        (void)io->close(io->ctx, sfd);
        return -20;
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
        if (io->read(io->ctx, sfd, io_buf, chunk, &got) != 0) { ok = 0; break; }
        if (got == 0u) break;
        if (io->cancelled && io->cancelled(io->ctx)) { ok = 0; break; }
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

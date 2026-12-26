#include "z52_wav_io.h"
#include "z52_crc32.h"
#include "z52_str.h"
#include "z52_lut_io.h"

static uint16_t rd_u16_le(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8u);
}

static uint32_t rd_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8u) |
           ((uint32_t)p[2] << 16u) | ((uint32_t)p[3] << 24u);
}

static void wr_i16_le(uint8_t *p, int16_t v) {
    uint16_t u = (uint16_t)v;
    p[0] = (uint8_t)(u & 0xFFu);
    p[1] = (uint8_t)((u >> 8u) & 0xFFu);
}

static int16_t rd_i16_le(const uint8_t *p) {
    return (int16_t)rd_u16_le(p);
}

void z52_zsm_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_strlcpy(out, "Z52\\LIB\\SOUND\\S", cap);
    z52_fmt_u32(num, sizeof(num), slot, 2u);
    z52_strlcat(out, num, cap);
    z52_strlcat(out, ".ZSM", cap);
}

static int16_t decode_sample(const uint8_t *p, uint16_t bits) {
    if (bits == 8u) {
        return (int16_t)(((int32_t)p[0] - 128) << 8);
    }
    if (bits == 16u) {
        return (int16_t)rd_u16_le(p);
    }
    /* 24-bit signed LE: take top 16 bits */
    return (int16_t)((uint16_t)p[1] | ((uint16_t)p[2] << 8u));
}

static void wr_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8u) & 0xFFu);
    p[2] = (uint8_t)((v >> 16u) & 0xFFu);
    p[3] = (uint8_t)((v >> 24u) & 0xFFu);
}

static void wr_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8u) & 0xFFu);
}

static void zsm_unpack_header(const uint8_t *raw, z52_zsm_header_t *h) {
    h->magic        = rd_u32_le(raw + 0u);
    h->version      = rd_u16_le(raw + 4u);
    h->flags        = rd_u16_le(raw + 6u);
    h->pcm_bytes    = rd_u32_le(raw + 8u);
    h->pcm_crc32    = rd_u32_le(raw + 12u);
    for (uint32_t i = 0u; i < Z52_ZSM_NAME_MAX; i++)  h->name[i] = (char)raw[16u + i];
    for (uint32_t i = 0u; i < Z52_ZSM_SHORT_MAX; i++) h->short_name[i] = (char)raw[40u + i];
    h->src_rate     = rd_u32_le(raw + 48u);
    h->src_channels = rd_u16_le(raw + 52u);
    h->src_bits     = rd_u16_le(raw + 54u);
    for (uint32_t i = 0u; i < 2u; i++)                h->reserved[i] = rd_u32_le(raw + 56u + i * 4u);
}

static void zsm_pack_header(uint8_t *raw, const z52_zsm_header_t *h) {
    for (uint32_t i = 0u; i < Z52_ZSM_HDR_SIZE; i++) raw[i] = 0u;
    wr_u32_le(raw + 0u,  h->magic);
    wr_u16_le(raw + 4u,  h->version);
    wr_u16_le(raw + 6u,  h->flags);
    wr_u32_le(raw + 8u,  h->pcm_bytes);
    wr_u32_le(raw + 12u, h->pcm_crc32);
    for (uint32_t i = 0u; i < Z52_ZSM_NAME_MAX; i++)  raw[16u + i] = (uint8_t)h->name[i];
    for (uint32_t i = 0u; i < Z52_ZSM_SHORT_MAX; i++) raw[40u + i] = (uint8_t)h->short_name[i];
    wr_u32_le(raw + 48u, h->src_rate);
    wr_u16_le(raw + 52u, h->src_channels);
    wr_u16_le(raw + 54u, h->src_bits);
}

static int wav_slot_ready(char drv) {
    if (drv != 'A' && drv != 'B') return 0;
    if ((z52_fs_mount_gen(drv) & 1u) == 0u) return 0;
#if defined(__aarch64__)
    uint32_t slot = (drv == 'B') ? 1u : 0u;
    if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)slot) == 0u) {
        return 0;
    }
#endif
    return 1;
}

static int32_t wav_open_rel(const char *rel, char pref_drive, char *out_drv) {
    char drives[2];
    uint32_t nd = 0u;
    if (pref_drive == 'A' || pref_drive == 'B') {
        drives[nd++] = pref_drive;
    } else if (pref_drive == 'Q') {
        /* Native firmware FS cannot open QSD2 virtual files directly. */
        return -1;
    } else {
        drives[nd++] = 'A';
        drives[nd++] = 'B';
    }
    char full[112];
    for (uint32_t i = 0u; i < nd; i++) {
        if (!wav_slot_ready(drives[i])) continue;
        full[0] = drives[i];
        full[1] = ':';
        full[2] = '\\';
        full[3] = '\0';
        z52_strlcat(full, rel, sizeof(full));
        int32_t fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
        if (fd >= 0) {
            if (out_drv) *out_drv = drives[i];
            return fd;
        }
    }
    return -1;
}

static uint32_t wav_read_chunk(int32_t fd, uint8_t *buf, uint32_t want) {
    if (want == 0u) return 0u;
    uint32_t got = 0u;
    z52_fs_dcache_clean(buf, want);
    int32_t rc = fw_fs_read(fd, buf, want, &got);
    if (rc != 0 || got == 0u) return 0u;
    if (got > want) got = want;
    z52_fs_dcache_inv(buf, got);
    return got;
}

static int zsm_header_valid(const z52_zsm_header_t *h) {
    return h &&
           h->magic == Z52_ZSM_MAGIC &&
           h->version == Z52_ZSM_VERSION &&
           h->pcm_bytes >= 4u &&
           h->pcm_bytes <= Z52_ZSM_PCM_BYTES_MAX &&
           (h->pcm_bytes & 3u) == 0u;
}

int32_t z52_wav_import_to_slot(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    uint8_t                 *zsm_staging,
    char                    *out_name,
    uint32_t                 out_name_cap,
    char                    *out_short,
    uint32_t                 out_short_cap) {
    if (!item || !zsm_staging || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;

    if (!z52_lut_scratch_try_lock()) {
        return Z52_WAV_ERR_OPEN;
    }

    /* Stay strictly inside Z52_LUT_SCRATCH_SIZE (16,380 B) AND below Z52_FS_DIR_CTX_VA (+0x3FC0). */
    uint8_t *wav_buf = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    const uint32_t wav_cap = 0x3FC0u;

    char rel[96];
    z52_strlcpy(rel, "IMPORT\\SOUND\\", sizeof(rel));
    z52_strlcat(rel, item->name, sizeof(rel));
    char used_drv = src_drive;
    int32_t fd = wav_open_rel(rel, src_drive, &used_drv);
    if (fd < 0 && item->short_name[0] != '\0') {
        z52_strlcpy(rel, "IMPORT\\SOUND\\", sizeof(rel));
        z52_strlcat(rel, item->short_name, sizeof(rel));
        fd = wav_open_rel(rel, src_drive, &used_drv);
    }
    if (fd < 0) {
        z52_lut_scratch_unlock();
        return Z52_WAV_ERR_OPEN;
    }

    uint32_t rd_len = wav_read_chunk(fd, wav_buf, wav_cap);
    if (rd_len < 44u) {
        (void)fw_fs_close(fd);
        z52_lut_scratch_unlock();
        return Z52_WAV_ERR_OPEN;
    }

    if (rd_u32_le(wav_buf + 0u) != 0x46464952u || /* "RIFF" */
        rd_u32_le(wav_buf + 8u) != 0x45564157u) { /* "WAVE" */
        (void)fw_fs_close(fd);
        z52_lut_scratch_unlock();
        return Z52_WAV_ERR_FORMAT;
    }

    uint16_t audio_fmt = 0u, channels = 0u, bits = 0u;
    uint32_t sample_rate = 0u;
    int have_fmt = 0, have_data = 0;
    uint32_t data_off = 0u, data_bytes = 0u;
    uint32_t pos = 12u;
    while (pos + 8u <= rd_len) {
        uint32_t cid = rd_u32_le(wav_buf + pos);
        uint32_t csz = rd_u32_le(wav_buf + pos + 4u);
        uint32_t cbody = pos + 8u;
        if (cid == 0x20746D66u && csz >= 16u && cbody + 16u <= rd_len) { /* "fmt " */
            audio_fmt   = rd_u16_le(wav_buf + cbody + 0u);
            channels    = rd_u16_le(wav_buf + cbody + 2u);
            sample_rate = rd_u32_le(wav_buf + cbody + 4u);
            bits        = rd_u16_le(wav_buf + cbody + 14u);
            have_fmt    = 1;
        } else if (cid == 0x61746164u) { /* "data" */
            data_off   = cbody;
            data_bytes = csz;
            have_data  = 1;
        }
        if (have_fmt && have_data) {
            break;
        }
        if (csz > 0xFFFFFFF6u) break; /* Prevent uint32 wraparound on 8 + csz + (csz & 1) */
        uint32_t step = 8u + csz + (csz & 1u);
        if (step < 8u || pos > 0xFFFFFFFFu - step) break;
        pos += step;
    }

    if (!have_fmt || !have_data ||
        audio_fmt != 1u || (channels != 1u && channels != 2u) ||
        (bits != 8u && bits != 16u && bits != 24u) ||
        sample_rate < 8000u || sample_rate > 192000u ||
        data_off == 0u || data_off >= rd_len) {
        (void)fw_fs_close(fd);
        z52_lut_scratch_unlock();
        return Z52_WAV_ERR_FORMAT;
    }

    uint32_t bps = (uint32_t)(bits / 8u);
    uint32_t frame_bytes = bps * (uint32_t)channels;
    uint32_t total_src_frames = data_bytes / frame_bytes;
    if (total_src_frames == 0u) {
        (void)fw_fs_close(fd);
        z52_lut_scratch_unlock();
        return Z52_WAV_ERR_FORMAT;
    }

    /* Shift initial PCM payload to offset 0 of wav_buf for clean streaming refills */
    uint32_t buf_bytes = rd_len - data_off;
    if (buf_bytes > data_bytes) buf_bytes = data_bytes;
    for (uint32_t k = 0u; k < buf_bytes; k++) {
        wav_buf[k] = wav_buf[data_off + k];
    }
    uint32_t data_read_total = buf_bytes;
    uint32_t win_start_frame = 0u;
    uint32_t win_frames = buf_bytes / frame_bytes;
    uint32_t leftover = buf_bytes - win_frames * frame_bytes;
    int eof = (data_read_total >= data_bytes) ? 1 : 0;

    /* Compute output frame count (clamped to [Z52_ZSM_PCM_FRAMES, Z52_ZSM_PCM_FRAMES_MAX]) */
    uint64_t step_q16 = (((uint64_t)sample_rate) << 16u) / 48000ULL;
    if (step_q16 == 0ULL) step_q16 = 1ULL;
    uint64_t est_out = (((uint64_t)total_src_frames) * 48000ULL) / (uint64_t)sample_rate;
    uint32_t out_frames = (est_out > (uint64_t)Z52_ZSM_PCM_FRAMES_MAX)
        ? Z52_ZSM_PCM_FRAMES_MAX
        : (uint32_t)est_out;
    if (out_frames < Z52_ZSM_PCM_FRAMES) {
        out_frames = Z52_ZSM_PCM_FRAMES;
    }

    uint8_t *dst_pcm = zsm_staging + Z52_ZSM_HDR_SIZE;
    int32_t peak = 0;

    for (uint32_t i = 0u; i < out_frames; i++) {
        uint64_t pos_q16 = (uint64_t)i * step_q16;
        uint32_t idx = (uint32_t)(pos_q16 >> 16u);
        uint32_t frac = (uint32_t)(pos_q16 & 0xFFFFu);

        /* Refill sliding window when needed */
        while (!eof && idx + 1u >= win_start_frame + win_frames) {
            uint32_t keep_from = (idx > win_start_frame) ? (idx - win_start_frame) : 0u;
            if (keep_from > win_frames) keep_from = win_frames;
            uint32_t keep_bytes = (win_frames - keep_from) * frame_bytes + leftover;
            uint32_t src_off = keep_from * frame_bytes;
            for (uint32_t k = 0u; k < keep_bytes; k++) {
                wav_buf[k] = wav_buf[src_off + k];
            }
            win_start_frame += keep_from;
            uint32_t rem_data = data_bytes - data_read_total;
            uint32_t want = wav_cap - keep_bytes;
            if (want > rem_data) want = rem_data;
            uint32_t got = wav_read_chunk(fd, wav_buf + keep_bytes, want);
            if (got == 0u) {
                eof = 1;
                buf_bytes = keep_bytes;
                win_frames = buf_bytes / frame_bytes;
                leftover = buf_bytes - win_frames * frame_bytes;
                break;
            }
            data_read_total += got;
            if (data_read_total >= data_bytes) eof = 1;
            buf_bytes = keep_bytes + got;
            win_frames = buf_bytes / frame_bytes;
            leftover = buf_bytes - win_frames * frame_bytes;
        }

        int32_t l = 0, r = 0;
        if (idx >= win_start_frame && idx < win_start_frame + win_frames) {
            uint32_t rel_idx = idx - win_start_frame;
            const uint8_t *f0 = wav_buf + rel_idx * frame_bytes;
            int32_t l0 = decode_sample(f0, bits);
            int32_t r0 = (channels == 2u) ? decode_sample(f0 + bps, bits) : l0;
            if (rel_idx + 1u < win_frames) {
                const uint8_t *f1 = f0 + frame_bytes;
                int32_t l1 = decode_sample(f1, bits);
                int32_t r1 = (channels == 2u) ? decode_sample(f1 + bps, bits) : l1;
                l = l0 + (int32_t)(((int64_t)(l1 - l0) * (int64_t)frac) >> 16u);
                r = r0 + (int32_t)(((int64_t)(r1 - r0) * (int64_t)frac) >> 16u);
            } else {
                l = l0;
                r = r0;
            }
        }
        if (l < -32768) l = -32768;
        if (l > 32767)  l = 32767;
        if (r < -32768) r = -32768;
        if (r > 32767)  r = 32767;
        int32_t al = (l < 0) ? -l : l;
        int32_t ar = (r < 0) ? -r : r;
        if (al > peak) peak = al;
        if (ar > peak) peak = ar;
        wr_i16_le(dst_pcm + i * 4u, (int16_t)l);
        wr_i16_le(dst_pcm + i * 4u + 2u, (int16_t)r);
    }
    (void)fw_fs_close(fd);

    /* Normalize to 98% full-scale (32112 / 32767) so quiet WAVs play loudly */
    if (peak > 0 && peak != 32112) {
        for (uint32_t i = 0u; i < out_frames; i++) {
            int32_t l = (int32_t)rd_i16_le(dst_pcm + i * 4u);
            int32_t r = (int32_t)rd_i16_le(dst_pcm + i * 4u + 2u);
            l = (int32_t)(((int64_t)l * 32112LL) / (int64_t)peak);
            r = (int32_t)(((int64_t)r * 32112LL) / (int64_t)peak);
            if (l < -32768) l = -32768;
            if (l > 32767)  l = 32767;
            if (r < -32768) r = -32768;
            if (r > 32767)  r = 32767;
            wr_i16_le(dst_pcm + i * 4u, (int16_t)l);
            wr_i16_le(dst_pcm + i * 4u + 2u, (int16_t)r);
        }
    }

    /* Trim trailing silence below ~-48 dB (128) while keeping >= 40 ms min + 64-frame tail */
    uint32_t last_audible = Z52_ZSM_PCM_FRAMES;
    for (uint32_t i = out_frames; i > Z52_ZSM_PCM_FRAMES; i--) {
        int32_t l = (int32_t)rd_i16_le(dst_pcm + (i - 1u) * 4u);
        int32_t r = (int32_t)rd_i16_le(dst_pcm + (i - 1u) * 4u + 2u);
        if (l < 0) l = -l;
        if (r < 0) r = -r;
        if (l >= 128 || r >= 128) {
            last_audible = i + 64u;
            break;
        }
    }
    if (last_audible < out_frames) {
        out_frames = last_audible;
    }

    /* Gentle 64-frame tail fade-out to eliminate click/pop */
    for (uint32_t i = out_frames - 64u; i < out_frames; i++) {
        int32_t rem = (int32_t)(out_frames - 1u - i);
        int32_t l = ((int32_t)rd_i16_le(dst_pcm + i * 4u) * rem) / 64;
        int32_t r = ((int32_t)rd_i16_le(dst_pcm + i * 4u + 2u) * rem) / 64;
        wr_i16_le(dst_pcm + i * 4u, (int16_t)l);
        wr_i16_le(dst_pcm + i * 4u + 2u, (int16_t)r);
    }

    uint32_t out_pcm_bytes = out_frames * 4u;

    /* Populate 64-byte .ZSM header without strict-aliasing / alignment casts */
    z52_zsm_header_t hdr;
    for (uint32_t k = 0u; k < (uint32_t)sizeof(hdr); k++) ((uint8_t *)&hdr)[k] = 0u;
    hdr.magic        = Z52_ZSM_MAGIC;
    hdr.version      = Z52_ZSM_VERSION;
    hdr.flags        = 0u;
    hdr.pcm_bytes    = out_pcm_bytes;
    hdr.pcm_crc32    = z52_crc32(dst_pcm, out_pcm_bytes);
    hdr.src_rate     = sample_rate;
    hdr.src_channels = channels;
    hdr.src_bits     = bits;
    z52_format_display_name(item->name, hdr.name, sizeof(hdr.name), Z52_STR_DISPLAY_NAME_MAX, 1);
    z52_make_short_name(hdr.name, hdr.short_name, sizeof(hdr.short_name));
    zsm_pack_header(zsm_staging, &hdr);

    if (out_name && out_name_cap > 0u) z52_strlcpy(out_name, hdr.name, out_name_cap);
    if (out_short && out_short_cap > 0u) z52_strlcpy(out_short, hdr.short_name, out_short_cap);

    /* Ensure SD:/Z52/LIB/SOUND exists and write Sxx.ZSM */
    char dst_path[48];
    z52_zsm_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\SOUND", used_drv);
    int32_t wrc = z52_fs_replace_file(dst_path, zsm_staging, Z52_ZSM_HDR_SIZE + out_pcm_bytes, used_drv);

    z52_lut_scratch_unlock();
    return (wrc == Z52_FS_OK) ? Z52_WAV_OK : Z52_WAV_ERR_WRITE;
}

int32_t z52_zsm_read_header(uint32_t slot, z52_zsm_header_t *out_hdr) {
    if (!out_hdr || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));

    if (!z52_lut_scratch_try_lock()) {
        return Z52_WAV_ERR_OPEN;
    }
    uint8_t *scratch = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    int32_t fd = wav_open_rel(path, 0, NULL);
    uint32_t rd = 0u;
    uint8_t buf[Z52_ZSM_HDR_SIZE];
    if (fd >= 0) {
        rd = wav_read_chunk(fd, scratch, Z52_ZSM_HDR_SIZE);
        (void)fw_fs_close(fd);
        if (rd == Z52_ZSM_HDR_SIZE) {
            for (uint32_t i = 0u; i < Z52_ZSM_HDR_SIZE; i++) buf[i] = scratch[i];
        }
    }
    z52_lut_scratch_unlock();

    if (rd != Z52_ZSM_HDR_SIZE) return Z52_WAV_ERR_OPEN;
    z52_zsm_header_t h;
    zsm_unpack_header(buf, &h);
    if (!zsm_header_valid(&h)) {
        return Z52_WAV_ERR_FORMAT;
    }
    *out_hdr = h;
    out_hdr->name[Z52_ZSM_NAME_MAX - 1u] = '\0';
    out_hdr->short_name[Z52_ZSM_SHORT_MAX - 1u] = '\0';
    return Z52_WAV_OK;
}

int32_t z52_zsm_load_slot(
    uint32_t          slot,
    uint8_t          *zsm_staging,
    uint32_t         *out_pcm_bytes,
    z52_zsm_header_t *out_hdr) {
    if (!zsm_staging || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));

    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, zsm_staging, Z52_ZSM_FILE_SIZE_MAX, &rd, NULL);
    if (rc != Z52_FS_OK || rd < Z52_ZSM_HDR_SIZE + 4u) {
        return Z52_WAV_ERR_OPEN;
    }
    z52_zsm_header_t h;
    zsm_unpack_header(zsm_staging, &h);
    if (!zsm_header_valid(&h) || rd != Z52_ZSM_HDR_SIZE + h.pcm_bytes) {
        return Z52_WAV_ERR_FORMAT;
    }
    const uint8_t *pcm = zsm_staging + Z52_ZSM_HDR_SIZE;
    if (z52_crc32(pcm, h.pcm_bytes) != h.pcm_crc32) {
        return Z52_WAV_ERR_CRC;
    }
    if (out_pcm_bytes) *out_pcm_bytes = h.pcm_bytes;
    if (out_hdr) {
        *out_hdr = h;
        out_hdr->name[Z52_ZSM_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_ZSM_SHORT_MAX - 1u] = '\0';
    }
    return Z52_WAV_OK;
}

int32_t z52_zsm_delete_slot(uint32_t slot) {
    if (slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));
    int32_t rc = z52_fs_unlink(path, 0);
    return (rc == Z52_FS_OK) ? Z52_WAV_OK : Z52_WAV_ERR_WRITE;
}

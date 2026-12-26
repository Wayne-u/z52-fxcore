#include "z52_audio_rec.h"
#include "z52_audio_rec_addrs.h"
#include "z52_mem.h"

#define Z52_AUD_MAGIC            0x5A354152u /* "Z5AR" */
#define Z52_AUD_CB_CLOSED        0x80000000u

#define AUD_FN(addr, type)       ((type)(uintptr_t)(addr))
#define AUD_LOAD(p)              __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define AUD_STORE(p, v)          __atomic_store_n((p), (v), __ATOMIC_RELEASE)

/* Observed SoundTest payload images (16-bit 48 kHz stereo PCM). */
static const uint8_t k_aud_format[0x28] = {
    0, 0, 0, 0, 5, 0, 0, 0, 0, 0, 0, 0, 5
};
static const uint8_t k_aud_channels[8]  = { 0, 1, 0, 1, 1, 0, 0, 0 };
static const uint8_t k_aud_route[0x10]  = { 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0 };
static const uint8_t k_aud_mode[0x10]   = { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0 };
static const uint8_t k_aud_go[8]        = { 0, 0, 0, 0, 1, 1, 1, 0 };
static const uint8_t k_aud_stop[8]      = { 1, 0, 0, 0, 0, 0, 0, 0 };

static int aud_native_post(z52_aud_msg_t *m) {
#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    return AUD_FN(FW_AUDIO_POST_VA, int (*)(z52_aud_msg_t *))(m) & 1;
#else
    (void)m;
    return 0;
#endif
}

static int aud_native_codec_read(uint32_t reg, uint16_t *val) {
#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    return AUD_FN(FW_CODEC_READ_VA, int (*)(uint32_t, uint16_t *))(reg, val);
#else
    (void)reg;
    if (val) *val = 0u;
    return -1;
#endif
}

static int aud_native_codec_write(uint32_t reg, uint32_t val) {
#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    return AUD_FN(FW_CODEC_WRITE_VA, int (*)(uint32_t, uint32_t))(reg, val);
#else
    (void)reg; (void)val;
    return -1;
#endif
}

static uint32_t aud_service_state(void) {
#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    return *(const volatile uint32_t *)(uintptr_t)FW_AUDIO_SERVICE_STATE_VA;
#else
    return 0u;
#endif
}

static void aud_prep_msg(z52_audio_rec_t *r, uint32_t idx, uint32_t id, void *payload) {
    z52_aud_msg_t *m = &r->msg[idx];
    z52_mem_zero(m, (uint32_t)sizeof(*m));
    m->id = id;
    m->payload = payload;
}

static void aud_restore_codec(z52_audio_rec_t *r) {
    if (!r->unmuted) return;
    for (uint32_t c = 0u; c < 2u; c++) {
        uint32_t v = r->saved_valid
                         ? ((uint32_t)r->saved_vol[c] | FW_WM8962_ADC_VOL_MUTE)
                         : FW_WM8962_ADC_VOL_MUTE;
        if (aud_native_codec_write(FW_WM8962_REG_ADC_VOL_L + c, v) != 0) {
            r->codec_errors++;
        }
    }
    r->unmuted = 0u;
}

static void aud_start_complete_cb(uint32_t event, void *ctx) {
    z52_audio_rec_t *r = (z52_audio_rec_t *)ctx;
    if (r && event == FW_AUDIO_MSG_GO) {
        AUD_STORE(&r->go[7], 1u);
    }
}

static void aud_stop_complete_cb(uint32_t event, void *ctx) {
    z52_audio_rec_t *r = (z52_audio_rec_t *)ctx;
    if (r && event == FW_AUDIO_MSG_STOP) {
        AUD_STORE(&r->stop_ack, 1u);
    }
}

void z52_audio_rec_init(z52_audio_rec_t *r, uint8_t *buf_base, uint32_t adc_volume) {
    if (!r) return;
    z52_mem_zero(r, (uint32_t)sizeof(*r));
    r->magic = Z52_AUD_MAGIC;
    r->phase = Z52_AUD_PHASE_IDLE;
    r->closed = Z52_AUD_CB_CLOSED;
    r->adc_volume = adc_volume ? adc_volume : FW_WM8962_ADC_VOL_0DB;
    if (buf_base) {
        r->stage_buf = buf_base;
        r->pcm_ring  = (int16_t *)(buf_base + Z52_AUD_STAGE_BYTES);
    }
}

int z52_audio_rec_is_own_msg(const z52_audio_rec_t *r, const void *msg_ptr) {
    if (!r || r->magic != Z52_AUD_MAGIC || !msg_ptr) return 0;
    uintptr_t p  = (uintptr_t)msg_ptr;
    uintptr_t lo = (uintptr_t)&r->msg[0];
    uintptr_t hi = (uintptr_t)&r->msg[7];
    return (p >= lo && p < hi) ? 1 : 0;
}

int z52_audio_rec_should_preempt(const z52_audio_rec_t *r, const void *msg_ptr) {
    if (!r || r->magic != Z52_AUD_MAGIC || r->phase == Z52_AUD_PHASE_IDLE || !msg_ptr) return 0;
    if (z52_audio_rec_is_own_msg(r, msg_ptr)) return 0;
    const z52_aud_msg_t *msg = (const z52_aud_msg_t *)msg_ptr;
    return (msg->id >= FW_AUDIO_MSG_BASE && msg->id < FW_AUDIO_MSG_SHUTTER_BEEP) ? 1 : 0;
}

int z52_audio_rec_start(z52_audio_rec_t *r) {
    if (!r || r->magic != Z52_AUD_MAGIC || r->phase != Z52_AUD_PHASE_IDLE) return -1;
    if (!r->stage_buf || !r->pcm_ring) return -2;
    if (aud_service_state() != 1u) return -3;

#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    const volatile uint64_t *desc = (const volatile uint64_t *)(uintptr_t)FW_AUDIO_RING_DESC_VA;
    uint64_t dma_ring = desc[0];
    uint32_t count    = (uint32_t)desc[2]; /* +0x10 = ring_count */
#else
    uint64_t dma_ring = 0ULL;
    uint32_t count = 0u;
#endif
    if (!dma_ring || count < 2u || count > 8u) return -4;

    z52_mem_copy64(r->format, k_aud_format, (uint32_t)sizeof(r->format));
    z52_mem_copy64(r->channels, k_aud_channels, (uint32_t)sizeof(r->channels));
    z52_mem_copy64(r->route, k_aud_route, (uint32_t)sizeof(r->route));
    z52_mem_copy64(r->mode, k_aud_mode, (uint32_t)sizeof(r->mode));
    z52_mem_copy64(r->go, k_aud_go, (uint32_t)sizeof(r->go));
    z52_mem_copy64(r->stop_payload, k_aud_stop, (uint32_t)sizeof(r->stop_payload));

    z52_mem_zero(&r->ring_pl, (uint32_t)sizeof(r->ring_pl));
    r->ring_pl.ring_count   = count;
    r->ring_pl.block_bytes  = Z52_AUD_BLOCK_BYTES;
    r->ring_pl.block_frames = Z52_AUD_BLOCK_FRAMES;
    r->ring_pl.enable       = 1u;
    r->ring_pl.ring         = dma_ring;
    r->ring_pl.callback     = (uint64_t)(uintptr_t)z52_audio_rec_block;

    r->stop_posted = 0u;
    AUD_STORE(&r->stop_ack, 0u);
    r->stop_t_us = 0ULL;
    AUD_STORE(&r->head, 0u);
    AUD_STORE(&r->tail, 0u);
    AUD_STORE(&r->overrun, 0u);
    r->anchor_us = 0ULL;
    r->total_frames = 0ULL;
    r->ring_first_us = 0ULL;
    r->ring_total_pushed = 0ULL;
    r->ring_wr_frame = 0u;
    r->ring_valid_frames = 0u;
    r->unmuted = 0u;
    r->saved_valid = 0u;
    AUD_STORE(&r->closed, 0u);
    r->phase = Z52_AUD_PHASE_STARTING;

    static const uint32_t k_ids[6] = {
        FW_AUDIO_MSG_FORMAT,
        FW_AUDIO_MSG_CHANNELS,
        FW_AUDIO_MSG_ROUTE,
        FW_AUDIO_MSG_MODE,
        FW_AUDIO_MSG_RING,
        FW_AUDIO_MSG_GO,
    };
    void *pls[6] = {
        r->format, r->channels, r->route, r->mode, &r->ring_pl, r->go
    };

    for (uint32_t i = 0u; i < 6u; i++) {
        aud_prep_msg(r, i, k_ids[i], pls[i]);
        if (i == 5u) {
            r->msg[i].param = (uint64_t)(uintptr_t)aud_start_complete_cb;
            r->msg[i].tail  = (uint64_t)(uintptr_t)r;
        }
        if (!aud_native_post(&r->msg[i])) {
            __atomic_fetch_or(&r->closed, Z52_AUD_CB_CLOSED, __ATOMIC_ACQ_REL);
            if (i == 0u) r->phase = Z52_AUD_PHASE_IDLE;
            else r->phase = Z52_AUD_PHASE_STOPPING;
            return -5;
        }
    }
    r->phase = Z52_AUD_PHASE_RUNNING;
    return 0;
}

void z52_audio_rec_abort_irq(z52_audio_rec_t *r) {
    if (!r || r->magic != Z52_AUD_MAGIC) return;
    __atomic_fetch_or(&r->closed, Z52_AUD_CB_CLOSED, __ATOMIC_ACQ_REL);
}

int z52_audio_rec_stop(z52_audio_rec_t *r) {
    if (!r || r->magic != Z52_AUD_MAGIC) return 0;
    uint32_t gate = __atomic_fetch_or(&r->closed, Z52_AUD_CB_CLOSED, __ATOMIC_ACQ_REL);
    if (r->phase == Z52_AUD_PHASE_IDLE) {
        return (gate & ~Z52_AUD_CB_CLOSED) ? 1 : 0;
    }
    r->phase = Z52_AUD_PHASE_STOPPING;
    uint64_t now = z52_mem_now_us();

    if (!r->stop_posted) {
        if (r->stop_t_us && (now - r->stop_t_us) < 20000ULL) return 1;
        aud_prep_msg(r, 6u, FW_AUDIO_MSG_STOP, r->stop_payload);
        r->msg[6].param = (uint64_t)(uintptr_t)aud_stop_complete_cb;
        r->msg[6].tail  = (uint64_t)(uintptr_t)r;
        AUD_STORE(&r->stop_ack, 0u);
        r->stop_t_us = now;
        if (!aud_native_post(&r->msg[6])) {
            r->stop_timeouts++;
            return 1;
        }
        r->stop_posted = 1u;
    }

    if (!AUD_LOAD(&r->stop_ack)) {
        if (now - r->stop_t_us >= 2000000ULL) {
            r->stop_timeouts++;
            r->stop_posted = 0u; /* Allow retry instead of wedging in STOPPING forever */
            r->stop_t_us = now;
        }
        return 1;
    }
    if (aud_service_state() != 1u) {
        if (now - r->stop_t_us >= 20000ULL) {
            r->stop_posted = 0u;
            r->stop_t_us = 0ULL;
        }
        return 1;
    }
    if (AUD_LOAD(&r->closed) & ~Z52_AUD_CB_CLOSED) return 1;

    aud_restore_codec(r);
    r->phase = Z52_AUD_PHASE_IDLE;
    r->stop_posted = 0u;
    return 0;
}

void z52_audio_rec_block(const void *pcm, uint32_t bytes) {
    z52_audio_rec_t *r = z52_audio_rec_context();
    if (!r || r->magic != Z52_AUD_MAGIC) return;

    uint32_t gate = AUD_LOAD(&r->closed);
    do {
        if (gate & Z52_AUD_CB_CLOSED) return;
    } while (!__atomic_compare_exchange_n(&r->closed, &gate, gate + 1u, 0,
                                          __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE));

    if (!r->stage_buf || !pcm) goto done;
    if (bytes != Z52_AUD_BLOCK_BYTES) {
        r->blocks_dropped++;
        goto done;
    }
    uint32_t h = AUD_LOAD(&r->head);
    uint32_t t = AUD_LOAD(&r->tail);
    if ((h - t) >= Z52_AUD_STAGE_SLOTS) {
        AUD_STORE(&r->overrun, 1u);
        r->blocks_dropped++;
        goto done;
    }
    uint32_t slot = h % Z52_AUD_STAGE_SLOTS;
    r->stage_ts_us[slot] = z52_mem_now_us();
    z52_mem_copy64(r->stage_buf + slot * Z52_AUD_BLOCK_BYTES, pcm, Z52_AUD_BLOCK_BYTES);
    AUD_STORE(&r->head, h + 1u);

done:
    __atomic_fetch_sub(&r->closed, 1u, __ATOMIC_RELEASE);
}

static void aud_ring_push_block(z52_audio_rec_t *r, const int16_t *pcm, uint64_t first_us) {
    if (r->ring_valid_frames == 0u) {
        r->ring_first_us = first_us;
        r->ring_total_pushed = 0ULL;
        r->ring_wr_frame = 0u;
    }
    uint32_t rem = Z52_AUD_BLOCK_FRAMES;
    const int16_t *src = pcm;
    while (rem > 0u) {
        uint32_t space = Z52_AUD_RING_FRAMES - r->ring_wr_frame;
        uint32_t chunk = (rem < space) ? rem : space;
        z52_mem_copy64(r->pcm_ring + (uint64_t)r->ring_wr_frame * 2u, src, chunk * Z52_AUD_FRAME_BYTES);
        r->ring_wr_frame += chunk;
        if (r->ring_wr_frame >= Z52_AUD_RING_FRAMES) r->ring_wr_frame = 0u;
        src += chunk * 2u;
        rem -= chunk;
    }
    r->ring_total_pushed += Z52_AUD_BLOCK_FRAMES;
    if (r->ring_valid_frames + Z52_AUD_BLOCK_FRAMES <= Z52_AUD_RING_FRAMES) {
        r->ring_valid_frames += Z52_AUD_BLOCK_FRAMES;
    } else {
        r->ring_valid_frames = Z52_AUD_RING_FRAMES;
    }
}

void z52_audio_rec_poll(z52_audio_rec_t *r) {
    if (!r || r->magic != Z52_AUD_MAGIC || r->phase != Z52_AUD_PHASE_RUNNING) return;
    uint32_t h = AUD_LOAD(&r->head);
    uint32_t t = AUD_LOAD(&r->tail);

    if (!r->unmuted && AUD_LOAD(&r->go[7])) {
        if (!r->go[6] || aud_service_state() != 5u) return;
        int bad = 0;
        for (uint32_t c = 0u; c < 2u; c++) {
            if (aud_native_codec_read(FW_WM8962_REG_ADC_VOL_L + c, &r->saved_vol[c]) != 0) bad = 1;
        }
        r->saved_valid = bad ? 0u : 1u;
        if (bad) r->codec_errors++;
        for (uint32_t c = 0u; c < 2u; c++) {
            if (aud_native_codec_write(FW_WM8962_REG_ADC_VOL_L + c, r->adc_volume) != 0) {
                r->codec_errors++;
            }
        }
        r->unmuted = 1u;
        r->zero_blocks = 0u;
        r->anchor_us = z52_mem_now_us();
        r->total_frames = 0ULL;
        r->ring_valid_frames = 0u;
        AUD_STORE(&r->tail, h);
        return;
    }
    if (!r->unmuted) return;

    if (AUD_LOAD(&r->overrun)) {
        AUD_STORE(&r->overrun, 0u);
        h = AUD_LOAD(&r->head);
        AUD_STORE(&r->tail, h);
        r->total_frames = 0ULL;
        r->anchor_us = z52_mem_now_us();
        r->ring_valid_frames = 0u;
        return;
    }

    uint32_t budget = 4u;
    while (t != h && budget-- > 0u) {
        uint32_t slot = t % Z52_AUD_STAGE_SLOTS;
        if (r->total_frames == 0ULL) {
            if (r->stage_ts_us[slot] < r->anchor_us + Z52_AUD_BLOCK_US) {
                AUD_STORE(&r->tail, ++t);
                continue;
            }
            r->anchor_us = r->stage_ts_us[slot] - Z52_AUD_BLOCK_US;
        }
        uint64_t first_us = r->anchor_us +
                            (r->total_frames / Z52_AUD_RATE) * 1000000ULL +
                            ((r->total_frames % Z52_AUD_RATE) * 1000000ULL) / Z52_AUD_RATE;
        const int16_t *pcm = (const int16_t *)(r->stage_buf + slot * Z52_AUD_BLOCK_BYTES);
        /* Self-heal if stock shutter/beep/playback silently re-mutes WM8962 R21/R22 to 0x000:
         * an unmuted live ADC always has thermal noise (~500/512 nonzero samples). */
        uint32_t nz = 0u;
        for (uint32_t k = 0u; k < 64u; k++) {
            if (pcm[k] != 0) { nz = 1u; break; }
        }
        if (nz) {
            r->zero_blocks = 0u;
        } else {
            r->zero_blocks++;
            if (r->zero_blocks >= 4u && ((r->zero_blocks - 4u) % 10u) == 0u &&
                aud_service_state() == 5u) {
                for (uint32_t c = 0u; c < 2u; c++) {
                    if (aud_native_codec_write(FW_WM8962_REG_ADC_VOL_L + c, r->adc_volume) != 0) {
                        r->codec_errors++;
                    }
                }
            }
        }
        aud_ring_push_block(r, pcm, first_us);
        r->total_frames += Z52_AUD_BLOCK_FRAMES;
        r->blocks_ok++;
        AUD_STORE(&r->tail, ++t);
    }
}

int z52_audio_rec_freeze_window(const z52_audio_rec_t *r,
                                uint64_t begin_us,
                                uint64_t end_us,
                                int16_t *dst_pcm,
                                uint32_t max_frames,
                                uint32_t *out_frames,
                                uint64_t *out_first_us) {
    if (out_frames) *out_frames = 0u;
    if (out_first_us) *out_first_us = begin_us;
    if (!r || r->magic != Z52_AUD_MAGIC || !r->pcm_ring || !dst_pcm || max_frames == 0u) return -1;
    if (r->ring_valid_frames == 0u || end_us <= begin_us) return -2;

    uint64_t oldest_idx = r->ring_total_pushed - (uint64_t)r->ring_valid_frames;
    uint64_t oldest_us  = r->ring_first_us +
                          (oldest_idx / Z52_AUD_RATE) * 1000000ULL +
                          ((oldest_idx % Z52_AUD_RATE) * 1000000ULL) / Z52_AUD_RATE;
    uint64_t newest_us  = r->ring_first_us +
                          (r->ring_total_pushed / Z52_AUD_RATE) * 1000000ULL +
                          ((r->ring_total_pushed % Z52_AUD_RATE) * 1000000ULL) / Z52_AUD_RATE;

    if (end_us <= oldest_us || begin_us >= newest_us) return -3;

    uint64_t clip_beg = (begin_us > oldest_us) ? begin_us : oldest_us;
    uint64_t clip_end = (end_us < newest_us) ? end_us : newest_us;
    if (clip_end <= clip_beg) return -4;

    uint64_t start_off = ((clip_beg - oldest_us) * Z52_AUD_RATE) / 1000000ULL;
    uint64_t want_cnt  = ((clip_end - clip_beg) * Z52_AUD_RATE) / 1000000ULL;
    if (start_off >= r->ring_valid_frames) return -5;
    if (start_off + want_cnt > r->ring_valid_frames) {
        want_cnt = r->ring_valid_frames - start_off;
    }
    if (want_cnt > max_frames) want_cnt = max_frames;
    if (want_cnt < 1024u) return -6; /* Need at least 1 AAC frame */

    uint32_t oldest_ring_pos = (r->ring_wr_frame + Z52_AUD_RING_FRAMES - r->ring_valid_frames) % Z52_AUD_RING_FRAMES;
    uint32_t rd_pos = (uint32_t)((oldest_ring_pos + start_off) % Z52_AUD_RING_FRAMES);
    uint32_t rem = (uint32_t)want_cnt;
    int16_t *dst = dst_pcm;
    while (rem > 0u) {
        uint32_t avail = Z52_AUD_RING_FRAMES - rd_pos;
        uint32_t chunk = (rem < avail) ? rem : avail;
        z52_mem_copy64(dst, r->pcm_ring + (uint64_t)rd_pos * 2u, chunk * Z52_AUD_FRAME_BYTES);
        dst += chunk * 2u;
        rd_pos += chunk;
        if (rd_pos >= Z52_AUD_RING_FRAMES) rd_pos = 0u;
        rem -= chunk;
    }

    if (out_frames) *out_frames = (uint32_t)want_cnt;
    if (out_first_us) *out_first_us = clip_beg;
    return 0;
}

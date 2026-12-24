#ifndef Z52_AUDIO_REC_H
#define Z52_AUDIO_REC_H

/*
 * Layer 2 (runtime/drivers/): Pure-RO 48 kHz stereo 16-bit PCM photo-mode
 * audio capture driver for Nikon Z5 II (C1.20) EXPEED 7 + WM8962.
 *
 * Replays the stock SoundTest audio driver message sequence (0x42030101..10B)
 * reusing the stock fixed DMA ring (0x0A03352BF0), with lock-free callback
 * staging and worker-thread WM8962 R21/R22 un-mute/restore.
 *
 * Zero writable .data/.bss, zero libc, zero runtime/ui dependency.
 */

#include <stdint.h>

#define Z52_AUD_RATE               48000u
#define Z52_AUD_CHANNELS           2u
#define Z52_AUD_FRAME_BYTES        4u       /* s16le stereo */
#define Z52_AUD_BLOCK_FRAMES       2400u    /* 50 ms per DMA callback */
#define Z52_AUD_BLOCK_BYTES        (Z52_AUD_BLOCK_FRAMES * Z52_AUD_FRAME_BYTES) /* 9600 B */
#define Z52_AUD_BLOCK_US           50000ULL /* 50,000 us */
#define Z52_AUD_STAGE_SLOTS        40u      /* 2.0 s callback staging */
#define Z52_AUD_STAGE_BYTES        (Z52_AUD_STAGE_SLOTS * Z52_AUD_BLOCK_BYTES)  /* 384 KiB */
#define Z52_AUD_RING_FRAMES        (6u * Z52_AUD_RATE) /* 6.0 s continuous PCM ring */
#define Z52_AUD_RING_BYTES         (Z52_AUD_RING_FRAMES * Z52_AUD_FRAME_BYTES)  /* 1152 KiB */
#define Z52_AUD_FROZEN_MAX_FRAMES  (4u * Z52_AUD_RATE) /* 4.0 s max frozen clip */
#define Z52_AUD_FROZEN_BYTES       (Z52_AUD_FROZEN_MAX_FRAMES * Z52_AUD_FRAME_BYTES) /* 768 KiB */
#define Z52_AUD_TOTAL_BUF_BYTES    (Z52_AUD_STAGE_BYTES + Z52_AUD_RING_BYTES + Z52_AUD_FROZEN_BYTES)

#define Z52_AUD_PHASE_IDLE         0u
#define Z52_AUD_PHASE_STARTING     1u
#define Z52_AUD_PHASE_RUNNING      2u
#define Z52_AUD_PHASE_STOPPING     3u

/* Stock 0x38-byte RTOS audio driver message */
typedef struct z52_aud_msg {
    uint64_t link[3];
    uint64_t param;     /* completion callback fn ptr */
    uint32_t id;        /* 0x42030101..0x4203010B */
    uint32_t pad;
    void    *payload;
    uint64_t tail;      /* completion callback context */
} z52_aud_msg_t;

typedef struct z52_aud_ring_payload {
    uint32_t ring_count;
    uint32_t block_bytes;
    uint32_t zero;
    uint32_t block_frames;
    uint8_t  enable;
    uint8_t  pad[7];
    uint64_t ring;
    uint64_t callback;
    uint64_t tail;
    uint8_t  result;
    uint8_t  pad_result[7];
} z52_aud_ring_payload_t;

typedef struct z52_audio_rec {
    uint32_t magic;
    uint32_t phase;
    uint32_t closed;          /* bit 31 = CALLBACK_CLOSED, bits 0..30 = active callbacks */
    uint32_t head;            /* monotonic staging write slot */
    uint32_t tail;            /* monotonic staging read slot */
    uint32_t overrun;
    uint32_t unmuted;
    uint32_t saved_valid;
    uint16_t saved_vol[2];
    uint32_t adc_volume;
    uint32_t stop_posted;
    uint32_t stop_ack;
    uint32_t zero_blocks;     /* Consecutive all-zero 50 ms blocks -> triggers WM8962 re-unmute */
    uint64_t stop_t_us;
    uint64_t anchor_us;
    uint64_t total_frames;

    /* Continuous PCM ring (s16le stereo) */
    uint8_t *stage_buf;       /* Z52_AUD_STAGE_BYTES */
    int16_t *pcm_ring;        /* Z52_AUD_RING_FRAMES * 2 int16_t */
    uint64_t ring_first_us;
    uint64_t ring_total_pushed;
    uint32_t ring_wr_frame;
    uint32_t ring_valid_frames;

    /* Diagnostics */
    uint32_t blocks_ok;
    uint32_t blocks_dropped;
    uint32_t stop_timeouts;
    uint32_t codec_errors;

    uint64_t stage_ts_us[Z52_AUD_STAGE_SLOTS];

    /* Persistent message & payload storage (must remain valid until audio task consumes) */
    z52_aud_msg_t          msg[7];
    uint8_t                format[0x28];
    uint8_t                channels[8];
    uint8_t                route[0x10];
    uint8_t                mode[0x10];
    uint8_t                go[8];
    uint8_t                stop_payload[8];
    z52_aud_ring_payload_t ring_pl;
} z52_audio_rec_t;

/* Integrator provides active audio_rec instance for the stock DMA callback (NULL = no-op). */
z52_audio_rec_t *z52_audio_rec_context(void);

/* Initialize state using caller-supplied contiguous buffer (>= Z52_AUD_TOTAL_BUF_BYTES). */
void z52_audio_rec_init(z52_audio_rec_t *r, uint8_t *buf_base, uint32_t adc_volume);

/* Start 48 kHz stereo capture in photo mode (returns 0 on queued, <0 if busy/unavailable). */
int z52_audio_rec_start(z52_audio_rec_t *r);

/* Non-blocking stop; call repeatedly in worker until returns 0 (1 = busy/draining). */
int z52_audio_rec_stop(z52_audio_rec_t *r);

/* IRQ/hook-safe immediate close of callback gate (call from preemption hook). */
void z52_audio_rec_abort_irq(z52_audio_rec_t *r);

/* Worker-only poll: un-mutes WM8962 after GO ACK and drains staged DMA blocks into PCM ring. */
void z52_audio_rec_poll(z52_audio_rec_t *r);

/* Stock DMA callback entry point (registered in 0x42030109 ring payload). */
void z52_audio_rec_block(const void *pcm, uint32_t bytes);

/* Freeze [begin_us, end_us] from the rolling PCM ring into dst_pcm (s16le stereo).
 * Returns 0 on success with *out_frames > 0 and *out_first_us set; <0 if insufficient audio. */
int z52_audio_rec_freeze_window(const z52_audio_rec_t *r,
                                uint64_t begin_us,
                                uint64_t end_us,
                                int16_t *dst_pcm,
                                uint32_t max_frames,
                                uint32_t *out_frames,
                                uint64_t *out_first_us);

/* Returns 1 if msg_ptr belongs to our own z52_audio_rec_t->msg[0..6] array. */
int z52_audio_rec_is_own_msg(const z52_audio_rec_t *r, const void *msg_ptr);

/* Returns 1 if an incoming audio_post message represents a competing stock audio
 * session (0x42030101..0x4203010E) that must preempt our photo capture.
 * Allows our own messages, stock shutter/beep TX (0x4203010F), and internal DMA/ISR
 * notifications (>= 0x42030110). */
int z52_audio_rec_should_preempt(const z52_audio_rec_t *r, const void *msg_ptr);

#endif /* Z52_AUDIO_REC_H */

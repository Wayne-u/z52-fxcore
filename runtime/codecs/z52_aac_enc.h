#ifndef Z52_AAC_ENC_H
#define Z52_AAC_ENC_H

/*
 * Layer 2 (runtime/codecs/): Freestanding Pure-RO ISO/IEC 14496-3 AAC-LC
 * stereo 48 kHz encoder for Android Motion Photo MP4 (mp4a + esds).
 *
 * - AudioSpecificConfig (2 B): 0x11, 0x90 (AAC-LC, 48000 Hz, 2ch stereo)
 * - Frame size: 1024 stereo s16le samples per AAC access unit
 * - Zero writable .data/.bss, zero libc/libm, zero dynamic allocation, <256B stack.
 */

#include <stdint.h>

#define Z52_AAC_SAMPLE_RATE    48000u
#define Z52_AAC_CHANNELS       2u
#define Z52_AAC_FRAME_SAMPLES  1024u
#define Z52_AAC_MAX_FRAME_OUT  1536u  /* Max bytes for one stereo AAC-LC raw_data_block */

typedef struct z52_aac_enc {
    float prev[2][1024];
    float cur[2][1024];
    float re[512];
    float im[512];
    float spec[2][1024];
    int16_t q[2][1024];
    uint32_t initialized;
} z52_aac_enc_t;

void z52_aac_enc_init(z52_aac_enc_t *enc);

/* Encode 1024 stereo interleaved s16le samples (2048 int16_t values) into one
 * ISO 14496-3 AAC-LC raw_data_block.
 * Returns encoded byte length (>0) on success, or <=0 on error. */
int z52_aac_enc_frame(z52_aac_enc_t *enc,
                      const int16_t *pcm_1024_stereo,
                      uint8_t *out_buf,
                      uint32_t out_cap);

#endif /* Z52_AAC_ENC_H */

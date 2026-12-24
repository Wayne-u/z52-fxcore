#ifndef Z52_WAV_IO_H
#define Z52_WAV_IO_H

#include <stdint.h>
#include "z52_fs.h"

/*
 * Pure-RO In-Camera WAV -> .ZSM Shutter Sound Importer & Library Reader.
 *
 * Stream-converts any standard PCM RIFF/WAVE file (8/16/24-bit, mono/stereo,
 * 8000..192000 Hz) from SD:/IMPORT/SOUND/ into a managed .ZSM binary
 * (64 B header + up to 96,000 B = 500 ms 48 kHz 16-bit stereo PCM, peak-normalized
 * to 98% with trailing silence trimmed and 64-frame fade-out) saved to
 * SD:/Z52/LIB/SOUND/Sxx.ZSM.
 *
 * Zero heap, zero writable .data/.bss, zero libc/libm.
 */

#define Z52_ZSM_MAGIC           0x314D535Au  /* "ZSM1" LE */
#define Z52_ZSM_VERSION         1u
#define Z52_ZSM_HDR_SIZE        64u
#define Z52_ZSM_PCM_BYTES       7712u        /* 1,928 stereo 48 kHz 16-bit frames (~40.17 ms min) */
#define Z52_ZSM_PCM_FRAMES      1928u
#define Z52_ZSM_PCM_FRAMES_MAX  24000u       /* 500 ms @ 48 kHz stereo */
#define Z52_ZSM_PCM_BYTES_MAX   (Z52_ZSM_PCM_FRAMES_MAX * 4u) /* 96,000 B */
#define Z52_ZSM_FILE_SIZE       (Z52_ZSM_HDR_SIZE + Z52_ZSM_PCM_BYTES)
#define Z52_ZSM_FILE_SIZE_MAX   (Z52_ZSM_HDR_SIZE + Z52_ZSM_PCM_BYTES_MAX) /* 96,064 B */
#define Z52_ZSM_NAME_MAX        24u
#define Z52_ZSM_SHORT_MAX       8u

#define Z52_WAV_OK              0
#define Z52_WAV_ERR_ARG        (-1)
#define Z52_WAV_ERR_OPEN       (-2)
#define Z52_WAV_ERR_FORMAT     (-3)
#define Z52_WAV_ERR_WRITE      (-4)
#define Z52_WAV_ERR_CRC        (-5)

typedef struct z52_zsm_header {
    uint32_t magic;                      /* +0x00: Z52_ZSM_MAGIC */
    uint16_t version;                    /* +0x04: 1 */
    uint16_t flags;                      /* +0x06: 0 */
    uint32_t pcm_bytes;                  /* +0x08: 7712 */
    uint32_t pcm_crc32;                  /* +0x0C: IEEE CRC32 of PCM payload */
    char     name[Z52_ZSM_NAME_MAX];     /* +0x10..+0x27: sanitized <=23 char display name */
    char     short_name[Z52_ZSM_SHORT_MAX]; /* +0x28..+0x2F: <=6 char parent short badge */
    uint32_t src_rate;                   /* +0x30: original WAV sample rate */
    uint16_t src_channels;               /* +0x34: 1 or 2 */
    uint16_t src_bits;                   /* +0x36: 8, 16, or 24 */
    uint32_t reserved[2];                /* +0x38..+0x3F: 0 */
} z52_zsm_header_t;

_Static_assert(sizeof(z52_zsm_header_t) == Z52_ZSM_HDR_SIZE, "z52_zsm_header_t must be 64 B");

/* Format managed library path "Z52\\LIB\\SOUND\\Sxx.ZSM" for slot 4..16. */
void z52_zsm_slot_path(uint32_t slot, char *out, uint32_t cap);

/*
 * Stream-parse a .wav file from SD:/IMPORT/SOUND/<item->name>, resample up to
 * 500 ms (96,000 B) of 48 kHz 16-bit stereo with 98% peak normalization and
 * trailing-silence trim into caller-provided zsm_staging (Z52_ZSM_FILE_SIZE_MAX B),
 * and write SD:/Z52/LIB/SOUND/Sxx.ZSM. Never modifies or deletes the source WAV.
 */
int32_t z52_wav_import_to_slot(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    uint8_t                 *zsm_staging,
    char                    *out_name,
    uint32_t                 out_name_cap,
    char                    *out_short,
    uint32_t                 out_short_cap);

/* Read only the 64-byte header of a managed .ZSM slot (fast metadata scan). */
int32_t z52_zsm_read_header(uint32_t slot, z52_zsm_header_t *out_hdr);

/* Load and CRC-verify a managed .ZSM slot (up to 96,000 B PCM) into zsm_staging
 * (header at +0, PCM payload at +64). Writes actual PCM byte length to *out_pcm_bytes. */
int32_t z52_zsm_load_slot(
    uint32_t          slot,
    uint8_t          *zsm_staging,
    uint32_t         *out_pcm_bytes,
    z52_zsm_header_t *out_hdr);

/* Delete managed .ZSM file for `slot` (never touches SD:/IMPORT/SOUND/). */
int32_t z52_zsm_delete_slot(uint32_t slot);

#endif /* Z52_WAV_IO_H */

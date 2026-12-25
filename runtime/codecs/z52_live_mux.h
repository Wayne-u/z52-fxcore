#ifndef Z52_LIVE_MUX_H
#define Z52_LIVE_MUX_H

#include <stddef.h>
#include <stdint.h>

/*
 * Layer 2 (runtime/codecs/): Pure-RO dual-format HEVC + Audio Live Photo muxer.
 *
 * Consumes one HEVC (H.265) Annex-B AU ring snapshot + optional 48 kHz stereo
 * s16le PCM clip + optional planar I420 preview frame + stock JPEG path and emits:
 *   1. Apple Live Photo:   Nikon-compatible .MOV (24B ftyp 'niko', cropped 1280x852 SPS,
 *                          exact-PTL hvcC, 3B HEVC AUD/frame, GOP-aligned stsc/stco,
 *                          optional 48 kHz 24-bit LE lpcm, udta/NCDT with 4:2:2 JPEGs,
 *                          Apple meta UUID + trailing trak(mebx) still-image-time)
 *                          + JPEG copy with in-place EXIF MakerNote Apple 0x0011 UUID
 *                          (zero re-encode, identical length, preserves MPO previews).
 *   2. Android Motion Photo: single-file JPEG (zero re-encode primary scan + Google XMP
 *                          + appended Nikon-compatible 28B-ftyp HEVC MP4 + optional
 *                          48 kHz stereo mp4a AAC-LC track + udta/NCDT
 *                          + Samsung SEFT trailer + OPPO oplus_8388608).
 *
 * Zero writable .data/.bss, zero libc, zero runtime/ui dependency.
 */

#define Z52_LIVE_MUX_MAX_FRAMES   128u
#define Z52_LIVE_MUX_MAX_NALS     512u
#define Z52_LIVE_MUX_IO_BUF_MIN   (64u * 1024u)
#define Z52_LIVE_MUX_WORK_MIN     (64u * 1024u)
#define Z52_LIVE_MUX_AAC_WORK_MIN (256u * 1024u) /* work_bytes needed to enable Android AAC-LC */

typedef struct z52_live_au {
    const uint8_t *data;
    uint32_t       bytes;
    uint64_t       pts_us;
    uint32_t       is_idr;
} z52_live_au_t;

typedef struct z52_live_pcm {
    const int16_t *samples;  /* Interleaved 48 kHz stereo s16le (2 int16_t per frame) */
    uint32_t       frames;   /* Total stereo frames (0 = video-only fallback) */
    uint64_t       first_us; /* Timestamp of first audio sample (same CNTPCT epoch as video) */
} z52_live_pcm_t;

typedef struct z52_live_preview {
    const uint8_t *i420;     /* Contiguous Y (w*h) + U (w/2*h/2) + V (w/2*h/2) */
    uint32_t       width;    /* Even width (e.g. 320) */
    uint32_t       height;   /* Even height (e.g. 212) */
} z52_live_preview_t;

typedef struct z52_live_io_ops {
    void *ctx;
    int (*open_read)(void *ctx, const char *path, int *out_fd);
    int (*create_excl)(void *ctx, const char *path, int *out_fd);
    int (*read)(void *ctx, int fd, void *buf, uint32_t len, uint32_t *out_got);
    int (*write)(void *ctx, int fd, const void *buf, uint32_t len, uint32_t *out_put);
    int (*seek)(void *ctx, int fd, uint64_t off, uint64_t *out_pos);
    int (*close)(void *ctx, int fd);
    int (*remove)(void *ctx, const char *path);
    int (*cancelled)(void *ctx);
    void (*yield)(void *ctx);
} z52_live_io_ops_t;

/* Format a deterministic 36-char uppercase UUID string from two 64-bit seeds. */
void z52_live_format_uuid(char out_37[37], uint64_t seed_hi, uint64_t seed_lo);

/* Write a Nikon-compatible Apple Live Photo .MOV file from Annex-B HEVC AUs + optional PCM/preview.
 * pcm and preview may be NULL for video-only / neutral-preview fallback. */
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
                           uint32_t io_bytes);

/* Copy src_jpg to dst_jpg while patching EXIF MakerNote in-place with Apple 0x0011 UUID.
 * Returns 0 on success (dst_jpg length == src_jpg length, MPO intact), <0 on error
 * (and removes incomplete dst_jpg on failure). */
int z52_live_mux_apple_jpeg_copy(const z52_live_io_ops_t *io,
                                 const char *src_jpg,
                                 const char *dst_jpg,
                                 const char *uuid_36,
                                 uint8_t *io_buf,
                                 uint32_t io_bytes,
                                 uint32_t *out_orientation);

/* Write an Android Motion Photo single-file JPEG (LVP_####.JPG) combining
 * src_jpg primary scan + Google XMP + Nikon-compatible MP4 (+ optional AAC-LC track when
 * pcm != NULL and work_bytes >= Z52_LIVE_MUX_AAC_WORK_MIN) + Samsung SEFT + OPPO UserComment. */
int z52_live_mux_android_jpeg(const z52_live_io_ops_t *io,
                              const char *src_jpg,
                              const char *dst_jpg,
                              const z52_live_au_t *aus,
                              uint32_t au_count,
                              uint32_t width,
                              uint32_t height,
                              uint64_t press_pts_us,
                              const z52_live_pcm_t *pcm,
                              const z52_live_preview_t *preview,
                              uint8_t *work_buf,
                              uint32_t work_bytes,
                              uint8_t *io_buf,
                              uint32_t io_bytes);

#endif /* Z52_LIVE_MUX_H */

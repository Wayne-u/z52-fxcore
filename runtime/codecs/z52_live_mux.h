#ifndef Z52_LIVE_MUX_H
#define Z52_LIVE_MUX_H

#include <stddef.h>
#include <stdint.h>

/*
 * Layer 2 (runtime/codecs/): Pure-RO dual-format HEVC Live Photo muxer.
 *
 * Consumes one HEVC (H.265) Annex-B AU ring snapshot + stock JPEG path and emits:
 *   1. Apple Live Photo:   .MOV (hvc1 + hvcC + Apple UUID + mebx still-image-time)
 *                          + JPEG copy with in-place EXIF MakerNote Apple 0x0011 UUID
 *                          (zero re-encode, identical length, preserves MPO previews).
 *   2. Android Motion Photo: single-file JPEG (zero re-encode primary scan + Google XMP
 *                          + appended HEVC MP4 + Samsung SEFT trailer + OPPO oplus_8388608).
 *
 * Zero writable .data/.bss, zero libc, zero runtime/ui dependency.
 */

#define Z52_LIVE_MUX_MAX_FRAMES  128u
#define Z52_LIVE_MUX_MAX_NALS    512u
#define Z52_LIVE_MUX_IO_BUF_MIN  (64u * 1024u)
#define Z52_LIVE_MUX_WORK_MIN    (32u * 1024u)

typedef struct z52_live_au {
    const uint8_t *data;
    uint32_t       bytes;
    uint64_t       pts_us;
    uint32_t       is_idr;
} z52_live_au_t;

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

/* Write an Apple Live Photo .MOV file from Annex-B H.264 AUs.
 * work_buf >= Z52_LIVE_MUX_WORK_MIN, io_buf >= Z52_LIVE_MUX_IO_BUF_MIN. */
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
 * src_jpg primary scan + Google XMP + MP4 + Samsung SEFT + OPPO UserComment. */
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
                              uint32_t io_bytes);

#endif /* Z52_LIVE_MUX_H */

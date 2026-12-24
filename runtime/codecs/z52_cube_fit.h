#ifndef Z52_CUBE_FIT_H
#define Z52_CUBE_FIT_H

#include <stdint.h>
#include "z52_fs.h"
#include "z52_lut_io.h"
#include "z52_isp_mipu.h"

/*
 * Pure-RO In-Camera Streaming .cube Parser & OKLab Perceptual Fitters.
 *
 * - Zero heap, zero writable .data/.bss, zero libc/libm.
 * - Streams 17^3 / 33^3 / 65^3 Adobe .cube files in 4 KB chunks from SD:/IMPORT/
 *   and downsamples on-the-fly to a 17^3 RGB table (14,739 B) in Z52_LUT_SCRATCH_VA.
 * - Display name = filename (generic Resolve TITLE ignored), fallback to TITLE and formats
 *   <=23 char middle-ellipsized names + <=6 char parent short badges.
 * - Video LUT (.ZVL v3, 20,036 B): 17^3 YUV->YUV tetrahedral 3D LUT baker
 *   (fixed Log [64..192] chroma window + 256 B neutral y1d) -> SD:/Z52/LIB/VIDEO/S02..S16.ZVL.
 * - Photo LUT (.ZPL, 3,264 B): OKLab MIPU 2A fitter (4 strengths 25/50/75/100%,
 *   continuous 32-sector CPXS + M1 coordinate descent + Neutral Stage-0 base)
 *   -> SD:/Z52/LIB/PHOTO/S01.ZPL..S16.ZPL.
 */

#define Z52_ZVL_MAGIC           0x314C565Au  /* "ZVL1" LE */
#define Z52_ZVL_VERSION         3u
#define Z52_ZVL_HDR_SIZE        64u

#define Z52_ZVL_FILE_SIZE       (Z52_ZVL_HDR_SIZE + sizeof(z52_video_3dlut_t)) /* 20,036 B */

#define Z52_ZPL_MAGIC           0x314C505Au  /* "ZPL1" LE */
#define Z52_ZPL_VERSION         1u
#define Z52_ZPL_HDR_SIZE        64u
#define Z52_ZPL_GRADE_COUNT     4u
#define Z52_ZPL_PAYLOAD_SIZE    (Z52_ZPL_GRADE_COUNT * sizeof(z52_mipu_grade_t)) /* 3,200 B */
#define Z52_ZPL_FILE_SIZE       (Z52_ZPL_HDR_SIZE + Z52_ZPL_PAYLOAD_SIZE)        /* 3,264 B */

#define Z52_CUBE_NAME_MAX       24u
#define Z52_CUBE_SHORT_MAX      8u
#define Z52_CUBE_RGB17_BYTES    14739u       /* 17 * 17 * 17 * 3 */

#define Z52_CUBE_OK             0
#define Z52_CUBE_ERR_ARG       (-1)
#define Z52_CUBE_ERR_BUSY      (-2)
#define Z52_CUBE_ERR_OPEN      (-3)
#define Z52_CUBE_ERR_FORMAT    (-4)
#define Z52_CUBE_ERR_WRITE     (-5)
#define Z52_CUBE_ERR_CRC       (-6)

typedef struct z52_zvl_header {
    uint32_t magic;                       /* +0x00: Z52_ZVL_MAGIC */
    uint16_t version;                     /* +0x04: 1 */
    uint16_t cube_size;                   /* +0x06: original .cube grid size */
    uint32_t va_crc32;                    /* +0x08: IEEE CRC32 of z52_video_3dlut_t payload */
    uint32_t flags;                       /* +0x0C: 0 */
    char     name[Z52_CUBE_NAME_MAX];     /* +0x10..+0x27: <=23 char display name */
    char     short_name[Z52_CUBE_SHORT_MAX]; /* +0x28..+0x2F: <=6 char parent short badge */
    uint32_t reserved[4];                 /* +0x30..+0x3F: 0 */
} z52_zvl_header_t;

_Static_assert(sizeof(z52_zvl_header_t) == Z52_ZVL_HDR_SIZE, "z52_zvl_header_t must be 64 B");

typedef struct z52_zpl_header {
    uint32_t magic;                       /* +0x00: Z52_ZPL_MAGIC */
    uint16_t version;                     /* +0x04: 1 */
    uint8_t  grade_count;                 /* +0x06: 4 (25/50/75/100%) */
    uint8_t  base_profile;                /* +0x07: Z52_ZLUT_BASE_NEUTRAL (1) */
    uint32_t payload_crc32;               /* +0x08: IEEE CRC32 of 3,200 B payload */
    uint16_t cube_size;                   /* +0x0C: original .cube grid size */
    uint16_t flags;                       /* +0x0E: 0 */
    char     name[Z52_CUBE_NAME_MAX];     /* +0x10..+0x27: <=23 char display name */
    char     short_name[Z52_CUBE_SHORT_MAX]; /* +0x28..+0x2F: <=6 char parent short badge */
    uint32_t reserved[4];                 /* +0x30..+0x3F: 0 */
} z52_zpl_header_t;

_Static_assert(sizeof(z52_zpl_header_t) == Z52_ZPL_HDR_SIZE, "z52_zpl_header_t must be 64 B");

/* Managed library slot path formatters */
void z52_zvl_slot_path(uint32_t slot, char *out, uint32_t cap);
void z52_zpl_slot_path(uint32_t slot, char *out, uint32_t cap);

/* Direct fitters (callable from host tests or in-camera importers) */
/* Match the host --input-log sample profiles (explicit input curve required). */
enum {
    Z52_INPUT_LINEAR = 0, Z52_INPUT_SDR = 1, Z52_INPUT_SLOG3 = 2,
    Z52_INPUT_NLOG = 3, Z52_INPUT_LOG3G10 = 4
};
void z52_cube_bake_video_3dlut(const uint8_t *rgb17, uint32_t slot, z52_video_3dlut_t *out_v3d);
void z52_cube_fit_mipu_grades(const uint8_t *rgb17, z52_mipu_grade_t out_grades[4]);

/* Video LUT managed library I/O (SD:/IMPORT/VIDEO .cube -> SD:/Z52/LIB/VIDEO/Sxx.ZVL) */
int32_t z52_zvl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    z52_zvl_header_t        *out_hdr,
    z52_video_3dlut_t       *out_v3d);

int32_t z52_zvl_load_slot(uint32_t slot, z52_zvl_header_t *out_hdr, z52_video_3dlut_t *out_v3d);
int32_t z52_zvl_delete_slot(uint32_t slot);

/* Photo LUT managed library I/O (SD:/IMPORT/PHOTO .cube -> SD:/Z52/LIB/PHOTO/Sxx.ZPL) */
int32_t z52_zpl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    z52_zpl_header_t        *out_hdr,
    z52_mipu_grade_t         out_grades[4]);

int32_t z52_zpl_load_slot(uint32_t slot, z52_zpl_header_t *out_hdr, z52_mipu_grade_t out_grades[4]);
int32_t z52_zpl_delete_slot(uint32_t slot);

#endif /* Z52_CUBE_FIT_H */

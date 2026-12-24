#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"

/*
 * Shared Fixed 256 KB DRAM LUT Pool Layout & Scratch Lock Helpers (Pure-RO Header).
 *
 * Fixed 256 KB DRAM Pool (linear RW alias of unused cave_primary 0x40BA0000..0x40BDFFFF):
 *   - 0x0A165A0000..0x0A165AFFFF (64 KB) : Photo LUT Slots 1..16 (4 KB stride, .ZPL 3,264 B)
 *   - 0x0A165B0000..0x0A165B0FFF (4 KB)  : Photo .ZPL import staging buffer
 *   - 0x0A165B1000..0x0A165BFFFF (60 KB) : In-camera cube fitter scratch workspace (z52_cube_fit_internal.h)
 *   - 0x0A165C0000..0x0A165C1FFF (8 KB)  : Reserved (former DISP bundle slots)
 *   - 0x0A165C2000..0x0A165C7FFF (24 KB) : Active Video 17^3 YUV 3D LUT (z52_video_3dlut_t, 19,972 B)
 *   - 0x0A165C8000..0x0A165CDFFF (24 KB) : .ZVL v3 import/load staging buffer (under lut_scratch_lock)
 *   - 0x0A165DC000..0x0A165DFFFB (16380 B): Shared 17^3 RGB / WAV scratch buffer
 *   - 0x0A165F0098..0x0A165F009B (4 B)   : Atomic try-lock in z52_core_ram_t (zeroed on boot/resume)
 */

/* ---- Fixed 256 KB DRAM LUT Pool (Z52_LUT_POOL_VA/SIZE from z52_memory_map_gen.h) ---- */
#define Z52_LUT_PHOTO_POOL_VA       (Z52_LUT_POOL_VA + 0x00000ULL)
#define Z52_LUT_VIDEO_POOL_VA       (Z52_LUT_POOL_VA + 0x20000ULL)
#define Z52_LUT_VIDEO_3D_VA         (Z52_LUT_POOL_VA + 0x22000ULL)
#define Z52_LUT_VIDEO_3D_SIZE       0x00006000u  /* 24 KB */
#define Z52_LUT_VIDEO_3D_STAGE_VA   (Z52_LUT_POOL_VA + 0x28000ULL)
#define Z52_LUT_VIDEO_3D_STAGE_SIZE 0x00006000u  /* 24 KB */

#define Z52_LUT_SCRATCH_VA          (Z52_LUT_POOL_VA + 0x3C000ULL)
#define Z52_LUT_SCRATCH_SIZE        0x00003FFCu  /* 16,380 B */
/* Placed in zeroed-on-boot/resume core state RAM (z52_core_ram_t.lut_scratch_lock at +0x98),
 * because Loader-mode cold boot only copies ROM up to 0x40900000 and leaves 0x0A165A0000..0x0A165DFFFF
 * uninitialized on real LPDDR4 hardware. */
#define Z52_LUT_SCRATCH_LOCK_VA   (Z52_STATE_RAM_VA + 0x98ULL)

/* ---- Shared LUT Metadata Constants ---- */
#define Z52_ZLUT_TABLE_BYTES      14739u       /* 17 * 17 * 17 * 3 */

#define Z52_ZLUT_BASE_ANY         0u
#define Z52_ZLUT_BASE_NEUTRAL     1u
#define Z52_ZLUT_BASE_FLAT        2u
#define Z52_ZLUT_BASE_STANDARD    3u
#define Z52_ZLUT_BASE_CUSTOM_LOG  4u

#define Z52_LUT_SRC_NONE          0u
#define Z52_LUT_SRC_BUILTIN       1u
#define Z52_LUT_SRC_SD_A          2u
#define Z52_LUT_SRC_SD_B          3u
#define Z52_LUT_SRC_QEMU_VFS      4u           /* QSD2 / QSD1 */

/* Read QSD2 VFS generation counter directly (0 if QSD2 is absent). */
static inline uint32_t z52_lut_vfs_generation(void) {
    return z52_qemu_vfs_generation();
}

/* ---- Canonical 17^3 Video 3D LUT Structure (shared by codecs & lv_pipe driver) ---- */
#ifndef Z52_VIDEO_3DLUT_DEFINED
#define Z52_VIDEO_3DLUT_DEFINED
#define Z52_V3D_MAGIC           0x31443356u  /* "V3D1" LE */
#define Z52_V3D_GRID            17u
#define Z52_V3D_ENTRIES         (17u * 17u * 17u) /* 4,913 */
#define Z52_V3D_LOG_C_LO        64u
#define Z52_V3D_LOG_C_HI        192u

typedef struct z52_video_3dlut {
    uint32_t magic;                       /* +0x000: Z52_V3D_MAGIC */
    uint32_t crc32;                       /* +0x004: IEEE CRC32 of y1d[256] + table[4913][4] */
    uint16_t grid;                        /* +0x008: 17 */
    uint8_t  c_lo;                        /* +0x00A: chroma low bound (64 Log / 0 SDR) */
    uint8_t  c_hi;                        /* +0x00B: chroma high bound (192 Log / 255 SDR) */
    uint32_t slot;                        /* +0x00C: slot number (2..16) */
    uint32_t reserved[12];                /* +0x010..+0x03F: pad to 64 B */
    uint8_t  y1d[256];                    /* +0x040..+0x13F: neutral-axis 1D luma curve */
    uint8_t  table[Z52_V3D_ENTRIES][4];   /* +0x140..+0x4E03: { (u8)(i8)dy, cb, cr, 0 } */
} z52_video_3dlut_t;

_Static_assert(sizeof(z52_video_3dlut_t) == 19972u, "z52_video_3dlut_t must be 19,972 B");
#endif

/* ---- Shared LUT Scratch Atomic Try-Lock (z52_core_ram_t.lut_scratch_lock) ---- */

static inline int z52_lut_scratch_try_lock(void) {
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    return (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) == 0u) ? 1 : 0;
}

static inline void z52_lut_scratch_unlock(void) {
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
}

#endif /* Z52_LUT_IO_H */

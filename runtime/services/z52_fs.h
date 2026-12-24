#ifndef Z52_FS_H
#define Z52_FS_H

#include <stddef.h>
#include <stdint.h>
#include "z52_memory_map_gen.h"

/*
 * Nikon Z5 II (C1.20) SD Card File I/O Wrapper & QEMU SD-RAM-Staging Mailbox.
 *
 * Wraps the disassembly-verified native EXPEED 7 FS IPC functions:
 *   - fw_fs_open        : 0x402E3E94
 *   - fw_fs_close       : 0x402E3EF4
 *   - fw_fs_read        : 0x402E3F94
 *   - fw_fs_write       : 0x402E4000
 *   - fw_fs_stat        : 0x402E423C
 *   - fw_fs_mkdir       : 0x402E4338
 *   - fw_fs_file_exists : 0x402E45F4
 *   - fw_dcache_clean   : 0x40D30B3C
 *   - fw_dcache_inv     : 0x40D30BC4
 *   - fw_sd_active_slot : 0x40883B18
 *   - fw_sd_is_mounted  : 0x40883C50
 *
 * All relative paths (e.g. "Z52\\WL.PATCH") automatically try Slot 1 ("A:\\...")
 * first and fall back to Slot 2 ("B:\\...").
 */

#define Z52_FS_OPEN_READ        0x000u
#define Z52_FS_ATTR_NONE        0x00u
#define Z52_FS_OPEN_WRITE_CREAT 0x101u
#define Z52_FS_ATTR_ARCHIVE     0x20u

#define Z52_FS_OK               0
#define Z52_FS_ERR_ARG          (-1)
#define Z52_FS_ERR_NOT_MOUNTED  (-2)
#define Z52_FS_ERR_OPEN         (-3)
#define Z52_FS_ERR_STAT         (-4)
#define Z52_FS_ERR_TOO_LARGE    (-5)
#define Z52_FS_ERR_READ         (-6)
#define Z52_FS_ERR_WRITE        (-7)
#define Z52_FS_ERR_STALE_MOUNT  (-8)

/*
 * QEMU SD-RAM-Staging Mailbox ("QSD1").
 *
 * Lives at the top 64 KB of the RW patch arena (0x0A165E0000..0x0A165EFFFF),
 * immediately below STATE_RAM_VA (0x0A165F0000).
 *
 * In QEMU (before full SDHCI is wired), a test harness can inject a real
 * Z52/WL.PATCH binary into DRAM, fill this 64-byte header with magic "QSD1"
 * and flags = Z52_QEMU_SD_FLAG_READY, and exercise the EXACT same loader
 * header/CRC32/dual-view-copy/icache-sync/execution path as real hardware.
 */
/* Z52_QEMU_STAGING_VA comes from z52_memory_map_gen.h */
#define Z52_QEMU_STAGING_INLINE_MAX 0x0000FFC0u  /* 64 KB - 64 B header */
#define Z52_QEMU_SD_MAGIC           0x51534431u  /* "QSD1" */

#define Z52_QEMU_SD_FLAG_READY      (1u << 0)    /* Staged file is ready to read */
#define Z52_QEMU_SD_FLAG_SKIP       (1u << 1)    /* Simulate Z52\WL.SKIP present */
#define Z52_QEMU_SD_FLAG_CONSUMED   (1u << 2)    /* Set by loader after reading */

typedef struct z52_qemu_sd_mailbox {
    uint32_t magic;         /* +0x00: Z52_QEMU_SD_MAGIC ("QSD1") */
    uint32_t flags;         /* +0x04: Z52_QEMU_SD_FLAG_* */
    uint32_t payload_size;  /* +0x08: exact byte length of staged file */
    uint32_t reserved;      /* +0x0C: 0 */
    uint64_t payload_va;    /* +0x10: 0 = inline at +0x40; else DRAM VA of payload */
    uint64_t reserved2;     /* +0x18: 0 */
    char     rel_path[32];  /* +0x20: NUL-terminated rel path (empty => "Z52\\WL.PATCH") */
} z52_qemu_sd_mailbox_t;

_Static_assert(sizeof(z52_qemu_sd_mailbox_t) == 64u, "QEMU SD mailbox header must be 64 bytes");

static inline volatile z52_qemu_sd_mailbox_t *z52_qemu_sd_mailbox(void) {
    return (volatile z52_qemu_sd_mailbox_t *)(uintptr_t)Z52_QEMU_STAGING_VA;
}

/*
 * Companion QEMU Multi-File Virtual FS ("QSD2") at the top 4 KB of the staging page
 * (0x0A165EF000..0x0A165EFFFF), keeping "QSD1" at 0x0A165E0000 100% unchanged.
 *
 * Host tools stage up to 32 files (e.g., 8 Photo + 7 Video .ZLUT v3 files) in DRAM
 * (0x0A18200000+) and populate this 2,112-byte directory, bumping `generation` on update.
 */
/* Z52_QEMU_VFS_VA comes from z52_memory_map_gen.h */
#define Z52_QEMU_VFS_MAGIC          0x51534432u  /* "QSD2" */
#define Z52_QEMU_VFS_MAX_FILES      32u
#define Z52_QEMU_VFS_PATH_MAX       48u
#define Z52_QEMU_VFS_FLAG_VALID     (1u << 0)
#define Z52_QEMU_VFS_FLAG_DISABLED  (1u << 1)

typedef struct z52_qemu_vfs_entry {
    uint64_t payload_va;                      /* +0x00: DRAM VA of staged file bytes */
    uint32_t payload_size;                    /* +0x08: exact byte length */
    uint32_t flags;                           /* +0x0C: Z52_QEMU_VFS_FLAG_* */
    char     rel_path[Z52_QEMU_VFS_PATH_MAX]; /* +0x10: NUL-terminated relative path */
} z52_qemu_vfs_entry_t;

_Static_assert(sizeof(z52_qemu_vfs_entry_t) == 64u, "QSD2 entry must be 64 bytes");

typedef struct z52_qemu_vfs {
    uint32_t             magic;                            /* +0x00: Z52_QEMU_VFS_MAGIC ("QSD2") */
    uint32_t             count;                            /* +0x04: active entry count (0..32) */
    uint32_t             generation;                       /* +0x08: incremented by host on update */
    uint32_t             reserved[13];                     /* +0x0C..+0x3F: 0 */
    z52_qemu_vfs_entry_t entries[Z52_QEMU_VFS_MAX_FILES];  /* +0x40..+0x83F (2048 B) */
} z52_qemu_vfs_t;

_Static_assert(sizeof(z52_qemu_vfs_t) == 2112u, "QSD2 VFS directory must be 2112 bytes");

static inline volatile z52_qemu_vfs_t *z52_qemu_vfs(void) {
    return (volatile z52_qemu_vfs_t *)(uintptr_t)Z52_QEMU_VFS_VA;
}

static inline uint32_t z52_qemu_vfs_generation(void) {
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    return (vfs->magic == Z52_QEMU_VFS_MAGIC) ? vfs->generation : 0u;
}

/* Native cache maintenance wrappers (verified EXPEED 7 ROM/RTOS symbols). */
void     z52_fs_dcache_clean(const void *buf, uint32_t len);
void     z52_fs_dcache_inv(void *buf, uint32_t len);

/* Returns 1 if an SD card is mounted OR a valid QEMU staging mailbox is active. */
int      z52_fs_is_mounted(void);

/*
 * Return monotonic odd/even mount generation for a specific drive ('A', 'B', 'Q').
 *   - Odd non-zero value => drive is currently online/mounted (1, 3, 5, ...).
 *   - Even or 0          => drive is unmounted / transitioning / unknown.
 * Backed by resident Loader v3 sd_mount_state tracking for 'A'/'B' and QSD2/QSD1 for 'Q'.
 */
uint32_t z52_fs_mount_gen(char drive);

/* Strict single-drive existence check (never falls back across cards or to QSD). */
int      z52_fs_exists_on_drive(char drive, const char *rel_path);

/* Returns 1 if file exists (strictly honours explicit A:/B:/Q: drive prefix; else QSD -> A -> B). */
int      z52_fs_exists(const char *rel_path);

/* Query file size in bytes (strictly honours explicit A:/B:/Q: drive prefix). Returns Z52_FS_OK on success. */
int32_t  z52_fs_stat_size(const char *rel_path, uint32_t *out_size);

/*
 * Strict drive + mount_gen bound read.
 * Refuses cross-card or QSD fallback, requires odd expected_gen matching
 * z52_fs_mount_gen(drive) before and after I/O, else returns Z52_FS_ERR_STALE_MOUNT.
 */
int32_t  z52_fs_read_file_gen(
    char        drive,
    uint32_t    expected_gen,
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len);

/*
 * Strict drive + mount_gen bound write.
 * Refuses writes when recording is active or mount_gen(drive) != expected_gen
 * (returns Z52_FS_ERR_STALE_MOUNT). Never falls back to another drive.
 */
int32_t  z52_fs_write_file_gen(
    char        drive,
    uint32_t    expected_gen,
    const char *rel_path,
    const void *src,
    uint32_t    len);

/*
 * Read entire file into `dst` (up to `max_len` bytes).
 * Sets `*out_len` to actual bytes read and (if non-NULL) `*out_drive` to
 * 'Q' (QEMU mailbox), 'A' (Slot 1), or 'B' (Slot 2).
 * Returns Z52_FS_OK (0) on success, < 0 on error.
 */
int32_t  z52_fs_read_file(
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len,
    char       *out_drive);

/*
 * Write `len` bytes from `src` to `rel_path` (trying preferred_drive 'A'/'B' first,
 * or 'A' then 'B' if preferred_drive == 0). No-op returning Z52_FS_OK if drive == 'Q'.
 */
int32_t  z52_fs_write_file(
    const char *rel_path,
    const void *src,
    uint32_t    len,
    char        preferred_drive);

/*
 * Replace a fixed-size managed asset file, then verify the entire file on the same drive.
 * Explicit drive prefixes ("A:\\..."/"B:\\...") stay strictly locked to that drive;
 * relative paths preserve legacy A-before-B existing-slot overwrite semantics to avoid shadow copies.
 */
int32_t z52_fs_replace_file(const char *path, const void *src, uint32_t len, char preferred_drive);

/* Ensure directory exists on drive ('A' or 'B'). */
int32_t  z52_fs_mkdir(const char *rel_path, char drive);

/* Ensure nested directories exist (e.g. "Z52\\LIB\\PHOTO") on drive ('A'/'B', or 0 = A then B). */
int32_t  z52_fs_mkdir_p(const char *rel_path, char preferred_drive);

/* Delete a file at rel_path (trying preferred_drive 'A'/'B', or 'A' then 'B' if 0). */
int32_t  z52_fs_unlink(const char *rel_path, char preferred_drive);

/* Directory entry returned by z52_fs_list_dir(). */
#define Z52_FS_DIR_NAME_MAX     64u
#define Z52_FS_DIR_SHORT_MAX    16u
#define Z52_FS_DIR_ATTR_FILES   0x27u  /* ARCHIVE|SYSTEM|HIDDEN|READONLY (files only) */

typedef struct z52_fs_dir_item {
    char     name[Z52_FS_DIR_NAME_MAX];        /* LFN (ASCII-sanitized) or 8.3 fallback */
    char     short_name[Z52_FS_DIR_SHORT_MAX]; /* 8.3 short name (for FAT32 open fallback) */
    uint32_t size;                             /* File size in bytes (clamped to u32) */
    uint32_t flags;                            /* Bit 0: has_lfn */
} z52_fs_dir_item_t;

/*
 * Enumerate regular files in `rel_dir` (e.g. "IMPORT\\PHOTO"), optionally filtered by
 * case-insensitive extension `ext_filter` (e.g. ".cube", ".wav", or NULL for all).
 * Skips directories and macOS "._*" metadata files.
 * Uses lut_scratch_lock internally (pure-RO, zero writable .data/.bss).
 * Sets `*out_count` (0..max_items) and optionally `*out_drive` ('Q', 'A', or 'B').
 */
int32_t  z52_fs_list_dir(
    const char        *rel_dir,
    const char        *ext_filter,
    z52_fs_dir_item_t *out_items,
    uint32_t           max_items,
    uint32_t          *out_count,
    char              *out_drive);

/* Return 1 while stock movie recording is active (state >= 2), so background
 * tick handlers can defer SD scans/reads and avoid contending with N-RAW/video writes. */
static inline int z52_fs_is_recording_active(void) {
#ifdef FW_MOVIE_REC_STATE_VA
    return (*(const volatile uint32_t *)(uintptr_t)FW_MOVIE_REC_STATE_VA >= 2u) ? 1 : 0;
#else
    return 0;
#endif
}

#endif /* Z52_FS_H */

#include "z52_fs.h"
#include "fw_api.h"

#define Z52_FS_READ_CHUNK         0x10000u  /* 64 KiB DMA read chunks */
#define Z52_FS_PATH_MAX           128u

static int fs_streq_nocase(const char *a, const char *b) {
    while (*a != '\0' && *b != '\0') {
        char ca = *a++;
        char cb = *b++;
        if (ca >= 'a' && ca <= 'z') ca = (char)(ca - ('a' - 'A'));
        if (cb >= 'a' && cb <= 'z') cb = (char)(cb - ('a' - 'A'));
        if (ca == '/') ca = '\\';
        if (cb == '/') cb = '\\';
        if (ca != cb) return 0;
    }
    return (*a == '\0' && *b == '\0') ? 1 : 0;
}

static char fs_norm_drive(char c) {
    if (c >= 'a' && c <= 'z') c = (char)(c - ('a' - 'A'));
    if (c == 'A' || c == 'B' || c == 'Q') return c;
    return '\0';
}

static char fs_parse_explicit_drive(const char *path, int *has_colon) {
    if (path && path[0] != '\0' && path[1] == ':') {
        if (has_colon) *has_colon = 1;
        return fs_norm_drive(path[0]);
    }
    if (has_colon) *has_colon = 0;
    return '\0';
}

static const char *fs_strip_drive_prefix(const char *rel_path) {
    if (rel_path[0] != '\0' && rel_path[1] == ':') {
        rel_path += 2;
    }
    while (*rel_path == '\\' || *rel_path == '/') {
        rel_path++;
    }
    return rel_path;
}

static int fs_dram_range_ok(uint64_t va, uint32_t size) {
    uint64_t end = va + (uint64_t)size;
    if (end < va) {
        return 0;
    }
    if (va >= FW_DRAM_BASE && end <= FW_DRAM_LIMIT) {
        return 1;
    }
    if (va >= FW_IMG_DRAM_BASE && end <= FW_IMG_DRAM_LIMIT) {
        return 1;
    }
    return 0;
}

static int fs_build_path(char *out, uint32_t out_cap, char drive, const char *rel_path) {
    if (!out || !rel_path || out_cap < 5u) return 0;
    drive = fs_norm_drive(drive);
    if (drive != 'A' && drive != 'B') return 0;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv != drive) return 0;
        rel_path += 2;
    }
    while (*rel_path == '\\' || *rel_path == '/') {
        rel_path++;
    }
    if (*rel_path == '\0') return 0;
    out[0] = drive;
    out[1] = ':';
    out[2] = '\\';
    uint32_t pos = 3u;
    while (*rel_path != '\0') {
        if (pos + 1u >= out_cap) return 0;
        char c = *rel_path++;
        out[pos++] = (c == '/') ? '\\' : c;
    }
    out[pos] = '\0';
    return 1;
}

static int qemu_vfs_matches(const char *rel_path, uint32_t *out_size, uintptr_t *out_src_va) {
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic != Z52_QEMU_VFS_MAGIC) {
        return 0;
    }
    uint32_t count = vfs->count;
    if (count == 0u || count > Z52_QEMU_VFS_MAX_FILES) {
        return 0;
    }
    const char *norm = fs_strip_drive_prefix(rel_path);
    for (uint32_t i = 0u; i < count; i++) {
        volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
        if ((e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) {
            continue;
        }
        uint64_t va = e->payload_va;
        uint32_t sz = e->payload_size;
        if (va == 0ULL || !fs_dram_range_ok(va, sz)) {
            continue;
        }
        char entry_path[Z52_QEMU_VFS_PATH_MAX];
        for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX - 1u; k++) {
            entry_path[k] = e->rel_path[k];
        }
        entry_path[Z52_QEMU_VFS_PATH_MAX - 1u] = '\0';
        if (entry_path[0] == '\0') {
            continue;
        }
        if (fs_streq_nocase(norm, fs_strip_drive_prefix(entry_path))) {
            if (out_size) *out_size = sz;
            if (out_src_va) *out_src_va = (uintptr_t)va;
            return 1;
        }
    }
    return 0;
}

static int qemu_mailbox_matches(const char *rel_path, uint32_t *out_size, uintptr_t *out_src_va) {
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic != Z52_QEMU_SD_MAGIC) {
        return 0;
    }
    rel_path = fs_strip_drive_prefix(rel_path);

    if ((mb->flags & Z52_QEMU_SD_FLAG_SKIP) != 0u && fs_streq_nocase(rel_path, "Z52\\WL.SKIP")) {
        if (out_size) *out_size = 0u;
        if (out_src_va) *out_src_va = 0u;
        return 1;
    }
    if ((mb->flags & Z52_QEMU_SD_FLAG_READY) == 0u) {
        return 0;
    }

    char expected[32];
    for (uint32_t i = 0u; i < 31u; i++) {
        expected[i] = mb->rel_path[i];
    }
    expected[31] = '\0';
    const char *target = (expected[0] != '\0') ? fs_strip_drive_prefix(expected) : "Z52\\WL.PATCH";
    if (!fs_streq_nocase(rel_path, target)) {
        return 0;
    }

    uint32_t sz = mb->payload_size;
    uint64_t src = mb->payload_va;
    if (src == 0ULL) {
        if (sz > Z52_QEMU_STAGING_INLINE_MAX) return 0;
        src = Z52_QEMU_STAGING_VA + sizeof(z52_qemu_sd_mailbox_t);
    }
    if (out_size) *out_size = sz;
    if (out_src_va) *out_src_va = (uintptr_t)src;
    return 1;
}

void z52_fs_dcache_clean(const void *buf, uint32_t len) {
    if (!buf || len == 0u) return;
    fw_dcache_clean(buf, len);
}

void z52_fs_dcache_inv(void *buf, uint32_t len) {
    if (!buf || len == 0u) return;
    fw_dcache_inv(buf, len);
}

static int fs_slot_is_ready(uint32_t slot) {
    if (slot > 1u) {
        return 0;
    }
    /* Non-blocking check of stock boot card-init-complete flag (0x40878E60 / 0x4087D914)
     * before querying mount state, so we never poke a slot mid-initialization. */
    if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)slot) == 0u) {
        return 0;
    }
    uint8_t mounted = 0u;
    if (fw_sd_slot_is_mounted(slot, 0u, &mounted) == FW_SD_STATUS_OK && mounted != 0u) {
        return 1;
    }
    return 0;
}

/* Weak hook overridden by resident Loader v3 (z52_loader.c) via sd_mount_state tracking. */
__attribute__((weak))
uint32_t z52_loader_get_mount_gen(uint32_t slot) {
    return fs_slot_is_ready(slot) ? 1u : 0u;
}

uint32_t z52_fs_mount_gen(char drive) {
    char drv = fs_norm_drive(drive);
    if (drv == 'A') {
        return z52_loader_get_mount_gen(0u);
    }
    if (drv == 'B') {
        return z52_loader_get_mount_gen(1u);
    }
    if (drv == 'Q') {
        volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
        if (vfs->magic == Z52_QEMU_VFS_MAGIC &&
            vfs->count > 0u && vfs->count <= Z52_QEMU_VFS_MAX_FILES) {
            return (vfs->generation << 1) | 1u;
        }
        volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
        if (mb->magic == Z52_QEMU_SD_MAGIC &&
            (mb->flags & (Z52_QEMU_SD_FLAG_READY | Z52_QEMU_SD_FLAG_SKIP)) != 0u) {
            return 1u;
        }
        return 0u;
    }
    return 0u;
}

int z52_fs_is_mounted(void) {
    if (z52_fs_mount_gen('Q') != 0u) {
        return 1;
    }
    /* Check both Slot 1 (0) and Slot 2 (1) non-blockingly once boot init has completed */
    return (fs_slot_is_ready(0u) || fs_slot_is_ready(1u)) ? 1 : 0;
}

int z52_fs_exists_on_drive(char drive, const char *rel_path) {
    if (!rel_path || rel_path[0] == '\0') return 0;
    char drv = fs_norm_drive(drive);
    if (drv == '\0') return 0;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon && pdrv != drv) return 0;

    if (drv == 'Q') {
        if (qemu_vfs_matches(rel_path, NULL, NULL)) return 1;
        if (qemu_mailbox_matches(rel_path, NULL, NULL)) return 1;
        return 0;
    }
    uint32_t slot = (drv == 'B') ? 1u : 0u;
    if (!fs_slot_is_ready(slot)) return 0;
    char full[Z52_FS_PATH_MAX];
    if (!fs_build_path(full, sizeof(full), drv, rel_path)) return 0;
    return (fw_fs_file_exists(full) >= 0) ? 1 : 0;
}

int z52_fs_exists(const char *rel_path) {
    if (!rel_path || rel_path[0] == '\0') return 0;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        return pdrv ? z52_fs_exists_on_drive(pdrv, rel_path) : 0;
    }
    if (z52_fs_exists_on_drive('Q', rel_path)) return 1;
    if (z52_fs_exists_on_drive('A', rel_path)) return 1;
    if (z52_fs_exists_on_drive('B', rel_path)) return 1;
    return 0;
}

static int32_t fs_stat_one(const char *full_path, uint32_t *out_size) {
    uint8_t stat_buf[FW_FS_STAT_BUF_SIZE];
    for (uint32_t i = 0u; i < sizeof(stat_buf); i++) {
        stat_buf[i] = 0u;
    }
    int32_t rc = fw_fs_stat(full_path, stat_buf);
    if (rc != 0) {
        return Z52_FS_ERR_STAT;
    }
    /* Verified Z5 II stat layout: u64 file size at +0x218 (lo32) and +0x21C (hi32). */
    uint32_t lo = (uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 0u]
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 1u] << 8)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 2u] << 16)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 3u] << 24);
    uint32_t hi = (uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 0u]
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 1u] << 8)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 2u] << 16)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 3u] << 24);
    if (hi != 0u) {
        return Z52_FS_ERR_TOO_LARGE;
    }
    if (out_size) *out_size = lo;
    return Z52_FS_OK;
}

int32_t z52_fs_stat_size(const char *rel_path, uint32_t *out_size) {
    if (!rel_path || !out_size) return Z52_FS_ERR_ARG;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv == '\0') return Z52_FS_ERR_ARG;
        if (pdrv == 'Q') {
            uint32_t qsz = 0u;
            if (qemu_vfs_matches(rel_path, &qsz, NULL) ||
                qemu_mailbox_matches(rel_path, &qsz, NULL)) {
                *out_size = qsz;
                return Z52_FS_OK;
            }
            return Z52_FS_ERR_STAT;
        }
        uint32_t slot = (pdrv == 'B') ? 1u : 0u;
        if (!fs_slot_is_ready(slot)) return Z52_FS_ERR_NOT_MOUNTED;
        char full[Z52_FS_PATH_MAX];
        if (!fs_build_path(full, sizeof(full), pdrv, rel_path)) return Z52_FS_ERR_ARG;
        return fs_stat_one(full, out_size);
    }

    uint32_t qsz = 0u;
    if (qemu_vfs_matches(rel_path, &qsz, NULL)) {
        *out_size = qsz;
        return Z52_FS_OK;
    }
    if (qemu_mailbox_matches(rel_path, &qsz, NULL)) {
        *out_size = qsz;
        return Z52_FS_OK;
    }
    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < 2u; i++) {
        if (!fs_slot_is_ready(i)) continue;
        if (!fs_build_path(full, sizeof(full), (i == 0u) ? 'A' : 'B', rel_path)) continue;
        if (fs_stat_one(full, out_size) == Z52_FS_OK) {
            return Z52_FS_OK;
        }
    }
    return Z52_FS_ERR_STAT;
}

static int32_t fs_read_from_qemu(
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len) {
    uint32_t qsz = 0u;
    uintptr_t qsrc = 0u;
    if (qemu_vfs_matches(rel_path, &qsz, &qsrc)) {
        if (qsz > max_len) return Z52_FS_ERR_TOO_LARGE;
        const volatile uint8_t *s = (const volatile uint8_t *)qsrc;
        uint8_t *d = (uint8_t *)dst;
        for (uint32_t i = 0u; i < qsz; i++) {
            d[i] = s[i];
        }
        *out_len = qsz;
        return Z52_FS_OK;
    }
    if (qemu_mailbox_matches(rel_path, &qsz, &qsrc)) {
        if (qsz > max_len) return Z52_FS_ERR_TOO_LARGE;
        const volatile uint8_t *s = (const volatile uint8_t *)qsrc;
        uint8_t *d = (uint8_t *)dst;
        for (uint32_t i = 0u; i < qsz; i++) {
            d[i] = s[i];
        }
        *out_len = qsz;
        volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
        mb->flags |= Z52_QEMU_SD_FLAG_CONSUMED;
        return Z52_FS_OK;
    }
    return Z52_FS_ERR_OPEN;
}

static int32_t fs_read_from_slot(
    uint32_t    slot,
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len) {
    char drv = (slot == 1u) ? 'B' : 'A';
    if (!fs_slot_is_ready(slot)) {
        return Z52_FS_ERR_NOT_MOUNTED;
    }
    char full[Z52_FS_PATH_MAX];
    if (!fs_build_path(full, sizeof(full), drv, rel_path)) {
        return Z52_FS_ERR_ARG;
    }
    uint32_t file_sz = 0u;
    int32_t st = fs_stat_one(full, &file_sz);
    if (st == Z52_FS_ERR_TOO_LARGE) return Z52_FS_ERR_TOO_LARGE;
    if (st != Z52_FS_OK) return Z52_FS_ERR_OPEN;
    if (file_sz > max_len) return Z52_FS_ERR_TOO_LARGE;

    int32_t fd = fw_fs_open(full, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
    if (fd < 0) return Z52_FS_ERR_OPEN;

    uint8_t *out = (uint8_t *)dst;
    uint32_t total = 0u;
    int32_t err = Z52_FS_OK;
    while (total < file_sz) {
        uint32_t want = file_sz - total;
        if (want > Z52_FS_READ_CHUNK) want = Z52_FS_READ_CHUNK;
        /* Clean dirty lines before DMA RX, then invalidate after fw_fs_read completes */
        z52_fs_dcache_clean(out + total, want);
        uint32_t got = 0u;
        int32_t rrc = fw_fs_read(fd, out + total, want, &got);
        if (rrc != 0 || got == 0u) {
            err = Z52_FS_ERR_READ;
            break;
        }
        z52_fs_dcache_inv(out + total, got);
        total += got;
    }
    (void)fw_fs_close(fd);
    if (err != Z52_FS_OK || total != file_sz) {
        return Z52_FS_ERR_READ;
    }
    *out_len = total;
    return Z52_FS_OK;
}

int32_t z52_fs_read_file(
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len,
    char       *out_drive) {
    if (!rel_path || !dst || max_len == 0u || !out_len) {
        return Z52_FS_ERR_ARG;
    }
    *out_len = 0u;

    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv == '\0') return Z52_FS_ERR_ARG;
        int32_t rc = (pdrv == 'Q')
                   ? fs_read_from_qemu(rel_path, dst, max_len, out_len)
                   : fs_read_from_slot((pdrv == 'B') ? 1u : 0u, rel_path, dst, max_len, out_len);
        if (rc == Z52_FS_OK && out_drive) *out_drive = pdrv;
        return rc;
    }

    /* 1. QEMU Multi-File VFS ("QSD2") / Single-File Mailbox ("QSD1") fast path */
    int32_t qrc = fs_read_from_qemu(rel_path, dst, max_len, out_len);
    if (qrc == Z52_FS_OK) {
        if (out_drive) *out_drive = 'Q';
        return Z52_FS_OK;
    }
    if (qrc == Z52_FS_ERR_TOO_LARGE) {
        return Z52_FS_ERR_TOO_LARGE;
    }

    /* 2. Native SD Card Slots: try mounted & init-complete A:\ first, then B:\ */
    for (uint32_t d_idx = 0u; d_idx < 2u; d_idx++) {
        int32_t rc = fs_read_from_slot(d_idx, rel_path, dst, max_len, out_len);
        if (rc == Z52_FS_OK) {
            if (out_drive) *out_drive = (d_idx == 0u) ? 'A' : 'B';
            return Z52_FS_OK;
        }
        if (rc == Z52_FS_ERR_TOO_LARGE || rc == Z52_FS_ERR_READ) {
            return rc;
        }
    }

    return Z52_FS_ERR_OPEN;
}

int32_t z52_fs_read_file_gen(
    char        drive,
    uint32_t    expected_gen,
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len) {
    if (!rel_path || !dst || max_len == 0u || !out_len) {
        return Z52_FS_ERR_ARG;
    }
    *out_len = 0u;
    char drv = fs_norm_drive(drive);
    if (drv == '\0') {
        return Z52_FS_ERR_ARG;
    }
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon && pdrv != drv) {
        return Z52_FS_ERR_ARG;
    }
    if ((expected_gen & 1u) == 0u || z52_fs_mount_gen(drv) != expected_gen) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    int32_t rc = (drv == 'Q')
               ? fs_read_from_qemu(rel_path, dst, max_len, out_len)
               : fs_read_from_slot((drv == 'B') ? 1u : 0u, rel_path, dst, max_len, out_len);
    if (z52_fs_mount_gen(drv) != expected_gen) {
        *out_len = 0u;
        return Z52_FS_ERR_STALE_MOUNT;
    }
    return rc;
}

static int32_t fs_write_to_slot(uint32_t slot, const char *rel_path, const void *src, uint32_t len) {
    char drv = (slot == 1u) ? 'B' : 'A';
    if (!fs_slot_is_ready(slot)) return Z52_FS_ERR_NOT_MOUNTED;
    char full[Z52_FS_PATH_MAX];
    if (!fs_build_path(full, sizeof(full), drv, rel_path)) return Z52_FS_ERR_ARG;
    /* Use FW_FS_O_REPLACE (0x301 = O_CREAT|O_TRUNC|O_WRONLY) so shorter overwrites never leave stale tail bytes. */
    int32_t fd = fw_fs_open(full, FW_FS_O_REPLACE, FW_FS_ATTR_ARCHIVE);
    if (fd < 0) return Z52_FS_ERR_OPEN;

    if (len > 0u) {
        z52_fs_dcache_clean(src, len);
    }
    uint32_t written = 0u;
    int32_t wrc = (len > 0u) ? fw_fs_write(fd, src, len, &written) : 0;
    int32_t crc = fw_fs_close(fd);
    if (wrc == 0 && crc == 0 && written == len) {
        return Z52_FS_OK;
    }
    return Z52_FS_ERR_WRITE;
}

int32_t z52_fs_write_file(
    const char *rel_path,
    const void *src,
    uint32_t    len,
    char        preferred_drive) {
    if (!rel_path || (!src && len > 0u)) return Z52_FS_ERR_ARG;
    char pref = fs_norm_drive(preferred_drive);
    if (preferred_drive != '\0' && pref == '\0') return Z52_FS_ERR_ARG;

    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv == '\0') return Z52_FS_ERR_ARG;
        if (pref != '\0' && pref != pdrv) return Z52_FS_ERR_ARG;
        pref = pdrv;
    }
    if (pref == 'Q') {
        /* QEMU staging mode has no writable FAT card; succeed quietly. */
        return Z52_FS_OK;
    }
    if (pref == 'A' || pref == 'B') {
        return fs_write_to_slot((pref == 'B') ? 1u : 0u, rel_path, src, len);
    }

    for (uint32_t i = 0u; i < 2u; i++) {
        int32_t rc = fs_write_to_slot(i, rel_path, src, len);
        if (rc == Z52_FS_OK || rc == Z52_FS_ERR_WRITE) {
            return rc;
        }
    }
    return Z52_FS_ERR_OPEN;
}

int32_t z52_fs_write_file_gen(
    char        drive,
    uint32_t    expected_gen,
    const char *rel_path,
    const void *src,
    uint32_t    len) {
    if (!rel_path || (!src && len > 0u)) return Z52_FS_ERR_ARG;
    char drv = fs_norm_drive(drive);
    if (drv == '\0') return Z52_FS_ERR_ARG;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon && pdrv != drv) return Z52_FS_ERR_ARG;
    if (z52_fs_is_recording_active()) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    if ((expected_gen & 1u) == 0u || z52_fs_mount_gen(drv) != expected_gen) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    if (drv == 'Q') {
        return Z52_FS_OK;
    }
    int32_t rc = fs_write_to_slot((drv == 'B') ? 1u : 0u, rel_path, src, len);
    if (z52_fs_mount_gen(drv) != expected_gen) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    return rc;
}

int32_t z52_fs_mkdir(const char *rel_path, char drive) {
    if (!rel_path) return Z52_FS_ERR_ARG;
    char drv = fs_norm_drive(drive);
    if (drv == '\0') return Z52_FS_ERR_ARG;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon && pdrv != drv) return Z52_FS_ERR_ARG;
    if (drv == 'Q') return Z52_FS_OK;
    if (!fs_slot_is_ready((drv == 'B') ? 1u : 0u)) return Z52_FS_ERR_NOT_MOUNTED;
    char full[Z52_FS_PATH_MAX];
    if (!fs_build_path(full, sizeof(full), drv, rel_path)) {
        return Z52_FS_ERR_ARG;
    }
    return fw_fs_mkdir(full);
}

int32_t z52_fs_mkdir_p(const char *rel_path, char preferred_drive) {
    if (!rel_path || rel_path[0] == '\0') return Z52_FS_ERR_ARG;
    char drv = fs_norm_drive(preferred_drive);
    if (preferred_drive != '\0' && drv == '\0') return Z52_FS_ERR_ARG;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv == '\0') return Z52_FS_ERR_ARG;
        if (drv != '\0' && drv != pdrv) return Z52_FS_ERR_ARG;
        drv = pdrv;
    }
    if (drv == 'Q') return Z52_FS_OK;

    if (drv == 'A' || drv == 'B') {
        if (!fs_slot_is_ready((drv == 'B') ? 1u : 0u)) {
            return Z52_FS_ERR_NOT_MOUNTED;
        }
    } else {
        if (fs_slot_is_ready(0u)) {
            drv = 'A';
        } else if (fs_slot_is_ready(1u)) {
            drv = 'B';
        } else {
            return Z52_FS_ERR_NOT_MOUNTED;
        }
    }

    const char *norm = fs_strip_drive_prefix(rel_path);
    char part[Z52_FS_PATH_MAX];
    char full[Z52_FS_PATH_MAX];
    uint32_t plen = 0u;

    for (uint32_t i = 0u; ; i++) {
        char c = norm[i];
        if (c == '\\' || c == '/' || c == '\0') {
            if (plen > 0u) {
                part[plen] = '\0';
                if (!fs_build_path(full, sizeof(full), drv, part)) {
                    return Z52_FS_ERR_ARG;
                }
                if (fw_fs_dir_exists(full) != 0) {
                    int32_t mrc = fw_fs_mkdir(full);
                    if (mrc != 0 && fw_fs_dir_exists(full) != 0) {
                        return Z52_FS_ERR_OPEN;
                    }
                }
            }
            if (c == '\0') break;
            if (plen + 1u < sizeof(part)) {
                part[plen++] = '\\';
            }
        } else if (plen + 1u < sizeof(part)) {
            part[plen++] = c;
        }
    }
    return Z52_FS_OK;
}

int32_t z52_fs_unlink(const char *rel_path, char preferred_drive) {
    if (!rel_path) return Z52_FS_ERR_ARG;
    char pref = fs_norm_drive(preferred_drive);
    if (preferred_drive != '\0' && pref == '\0') return Z52_FS_ERR_ARG;
    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_path, &has_colon);
    if (has_colon) {
        if (pdrv == '\0') return Z52_FS_ERR_ARG;
        if (pref != '\0' && pref != pdrv) return Z52_FS_ERR_ARG;
        pref = pdrv;
    }
    if (pref == 'Q') return Z52_FS_OK;

    char drives[2];
    uint32_t count = 2u;
    if (pref == 'A' || pref == 'B') {
        drives[0] = pref;
        count = 1u;
    } else {
        drives[0] = 'A';
        drives[1] = 'B';
    }

    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < count; i++) {
        uint32_t slot = (drives[i] == 'B') ? 1u : 0u;
        if (!fs_slot_is_ready(slot)) continue;
        if (!fs_build_path(full, sizeof(full), drives[i], rel_path)) continue;
        if (fw_fs_file_exists(full) < 0) continue;
        int32_t rc = fw_fs_unlink(full);
        return (rc == 0) ? Z52_FS_OK : Z52_FS_ERR_WRITE;
    }
    return Z52_FS_ERR_OPEN;
}

/* ---- Directory enumeration (pure-RO via lut_scratch_lock + tail ctx of LUT pool) ---- */
#define Z52_FS_DIR_CTX_VA   (Z52_LUT_POOL_VA + Z52_LUT_POOL_SIZE - 0x40ULL)
#define Z52_FS_DIR_LOCK_VA  (Z52_STATE_RAM_VA + 0x98ULL)

typedef struct z52_fs_dir_ctx {
    z52_fs_dir_item_t *out_items;
    const char        *ext_filter;
    uint32_t           max_items;
    uint32_t           count;
} z52_fs_dir_ctx_t;

static int fs_ends_with_nocase(const char *s, const char *suffix) {
    if (!suffix || suffix[0] == '\0') return 1;
    uint32_t sl = 0u, xl = 0u;
    while (s[sl] != '\0') sl++;
    while (suffix[xl] != '\0') xl++;
    if (sl < xl) return 0;
    for (uint32_t i = 0u; i < xl; i++) {
        char a = s[sl - xl + i];
        char b = suffix[i];
        if (a >= 'a' && a <= 'z') a = (char)(a - ('a' - 'A'));
        if (b >= 'a' && b <= 'z') b = (char)(b - ('a' - 'A'));
        if (a != b) return 0;
    }
    return 1;
}

static int32_t fs_dir_enum_cb(const void *entry) {
    volatile z52_fs_dir_ctx_t *ctx = (volatile z52_fs_dir_ctx_t *)(uintptr_t)Z52_FS_DIR_CTX_VA;
    if (!entry || !ctx->out_items || ctx->count >= ctx->max_items) {
        return 1; /* Stop enumeration */
    }
    const uint8_t *e = (const uint8_t *)entry;
    uint8_t attr = e[0x20E];
    if ((attr & 0x10u) != 0u) {
        return 0; /* Skip directories */
    }

    char short_buf[Z52_FS_DIR_SHORT_MAX];
    uint32_t si = 0u;
    while (si + 1u < sizeof(short_buf) && e[si] != 0u) {
        short_buf[si] = (char)e[si];
        si++;
    }
    short_buf[si] = '\0';

    char name_buf[Z52_FS_DIR_NAME_MAX];
    uint32_t has_lfn = 0u;
    uint16_t first_u16 = (uint16_t)e[0x0E] | ((uint16_t)e[0x0F] << 8u);
    if (first_u16 != 0u) {
        has_lfn = 1u;
        uint32_t ni = 0u;
        for (uint32_t k = 0u; k < 255u && ni + 1u < sizeof(name_buf); k++) {
            uint16_t ch = (uint16_t)e[0x0E + k * 2u] | ((uint16_t)e[0x0F + k * 2u] << 8u);
            if (ch == 0u) break;
            if (ch >= 0x20u && ch <= 0x7Eu) {
                name_buf[ni++] = (char)ch;
            } else {
                name_buf[ni++] = '_';
            }
        }
        name_buf[ni] = '\0';
    } else {
        for (uint32_t k = 0u; k <= si && k < sizeof(name_buf); k++) {
            name_buf[k] = short_buf[k];
        }
        name_buf[sizeof(name_buf) - 1u] = '\0';
    }

    if (name_buf[0] == '\0') return 0;
    /* Skip "." / ".." and macOS AppleDouble "._*" files */
    if (name_buf[0] == '.' && (name_buf[1] == '\0' || name_buf[1] == '.' || name_buf[1] == '_')) {
        return 0;
    }
    if (ctx->ext_filter && !fs_ends_with_nocase(name_buf, ctx->ext_filter) &&
        !fs_ends_with_nocase(short_buf, ctx->ext_filter)) {
        return 0;
    }

    z52_fs_dir_item_t *dst = &ctx->out_items[ctx->count];
    for (uint32_t k = 0u; k < sizeof(dst->name); k++) {
        dst->name[k] = name_buf[k];
    }
    for (uint32_t k = 0u; k < sizeof(dst->short_name); k++) {
        dst->short_name[k] = short_buf[k];
    }
    uint64_t fsz = 0ULL;
    for (uint32_t b = 0u; b < 8u; b++) {
        fsz |= ((uint64_t)e[0x218u + b]) << (b * 8u);
    }
    dst->size  = (fsz > 0xFFFFFFFFULL) ? 0xFFFFFFFFu : (uint32_t)fsz;
    dst->flags = has_lfn;
    ctx->count++;
    return (ctx->count >= ctx->max_items) ? 1 : 0;
}

int32_t z52_fs_list_dir(
    const char        *rel_dir,
    const char        *ext_filter,
    z52_fs_dir_item_t *out_items,
    uint32_t           max_items,
    uint32_t          *out_count,
    char              *out_drive) {
    if (!rel_dir || !out_items || max_items == 0u || !out_count) {
        return Z52_FS_ERR_ARG;
    }
    *out_count = 0u;
    if (out_drive) *out_drive = '\0';

    int has_colon = 0;
    char pdrv = fs_parse_explicit_drive(rel_dir, &has_colon);
    if (has_colon && pdrv == '\0') {
        return Z52_FS_ERR_ARG;
    }

    /* 1. QEMU QSD2 VFS directory scan (only for relative paths or explicit Q:) */
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if ((!has_colon || pdrv == 'Q') && vfs->magic == Z52_QEMU_VFS_MAGIC) {
        const char *norm_dir = fs_strip_drive_prefix(rel_dir);
        uint32_t dlen = 0u;
        while (norm_dir[dlen] != '\0') dlen++;
        while (dlen > 0u && (norm_dir[dlen - 1u] == '\\' || norm_dir[dlen - 1u] == '/')) dlen--;

        uint32_t cnt = vfs->count;
        if (cnt > Z52_QEMU_VFS_MAX_FILES) cnt = Z52_QEMU_VFS_MAX_FILES;
        uint32_t found = 0u;
        for (uint32_t i = 0u; i < cnt && found < max_items; i++) {
            volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
            if ((e->flags & Z52_QEMU_VFS_FLAG_VALID) == 0u ||
                (e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) {
                continue;
            }
            char ep[Z52_QEMU_VFS_PATH_MAX];
            for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX; k++) {
                ep[k] = e->rel_path[k];
            }
            ep[Z52_QEMU_VFS_PATH_MAX - 1u] = '\0';
            const char *en = fs_strip_drive_prefix(ep);
            /* Match prefix "<norm_dir>\" */
            uint32_t ok = 1u;
            for (uint32_t k = 0u; k < dlen; k++) {
                char a = norm_dir[k];
                char b = en[k];
                if (a == '/') a = '\\';
                if (b == '/') b = '\\';
                if (a >= 'a' && a <= 'z') a = (char)(a - ('a' - 'A'));
                if (b >= 'a' && b <= 'z') b = (char)(b - ('a' - 'A'));
                if (a != b) { ok = 0u; break; }
            }
            if (!ok || (en[dlen] != '\\' && en[dlen] != '/')) continue;
            const char *fname = en + dlen + 1u;
            /* Ignore nested subdirectories */
            uint32_t has_sep = 0u;
            for (uint32_t k = 0u; fname[k] != '\0'; k++) {
                if (fname[k] == '\\' || fname[k] == '/') { has_sep = 1u; break; }
            }
            if (has_sep || fname[0] == '\0') continue;
            if (ext_filter && !fs_ends_with_nocase(fname, ext_filter)) continue;

            z52_fs_dir_item_t *dst = &out_items[found++];
            uint32_t k = 0u;
            while (k + 1u < sizeof(dst->name) && fname[k] != '\0') {
                dst->name[k] = fname[k];
                k++;
            }
            dst->name[k] = '\0';
            dst->short_name[0] = '\0';
            dst->size  = e->payload_size;
            dst->flags = 1u;
        }
        *out_count = found;
        if (out_drive && found > 0u) *out_drive = 'Q';
        return Z52_FS_OK;
    }
    if (pdrv == 'Q') {
        return Z52_FS_ERR_OPEN;
    }

    /* 2. Real EXPEED 7 SD Slot(s) */
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_FS_DIR_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return Z52_FS_ERR_OPEN;
    }

    char full[Z52_FS_PATH_MAX];
    int32_t ret = Z52_FS_ERR_OPEN;
    uint32_t start_slot = (pdrv == 'B') ? 1u : 0u;
    uint32_t end_slot   = (pdrv == 'A') ? 1u : 2u;
    for (uint32_t d_idx = start_slot; d_idx < end_slot; d_idx++) {
        char drv = (d_idx == 0u) ? 'A' : 'B';
        if (!fs_slot_is_ready(d_idx)) continue;
        if (!fs_build_path(full, sizeof(full), drv, rel_dir)) continue;
        if (fw_fs_dir_exists(full) != 0) continue;

        volatile z52_fs_dir_ctx_t *ctx = (volatile z52_fs_dir_ctx_t *)(uintptr_t)Z52_FS_DIR_CTX_VA;
        ctx->out_items  = out_items;
        ctx->ext_filter = ext_filter;
        ctx->max_items  = max_items;
        ctx->count      = 0u;
#if defined(__aarch64__)
        __asm__ volatile("dmb ishst" ::: "memory");
#else
        __atomic_thread_fence(__ATOMIC_RELEASE);
#endif

        int32_t erc = fw_fs_enum_dir(full, Z52_FS_DIR_ATTR_FILES, fs_dir_enum_cb);
        if (erc == 0 || (uint32_t)erc == 0x80000030u) {
            *out_count = ctx->count;
            if (out_drive) *out_drive = drv;
            ret = Z52_FS_OK;
            if (ctx->count > 0u) break;
        }
    }

    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return ret;
}

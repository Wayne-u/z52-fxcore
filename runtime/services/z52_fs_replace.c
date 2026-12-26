/* Patch-only full file replacement. The resident log writer stays unchanged. */
#include "z52_fs.h"
#include "fw_api.h"

static void replace_derive_sib_path(const char *full, const char *ext, char out[128]) {
    uint32_t len = 0u;
    int32_t dot = -1;
    int32_t last_sep = -1;
    while (full[len] != '\0' && len + 5u < 128u) {
        char c = full[len];
        out[len] = c;
        if (c == '\\') last_sep = (int32_t)len;
        if (c == '.') dot = (int32_t)len;
        len++;
    }
    uint32_t base_end = (dot > last_sep && dot > 0) ? (uint32_t)dot : len;
    if (base_end + 4u >= 128u) {
        base_end = 123u;
    }
    for (uint32_t i = 0u; i < 4u; i++) {
        out[base_end + i] = ext[i];
    }
    out[base_end + 4u] = '\0';
}

static int32_t replace_write_and_verify(const char *path, const void *src, uint32_t len) {
    int32_t fd = fw_fs_open(path, FW_FS_O_REPLACE, FW_FS_ATTR_ARCHIVE);
    if (fd < 0) return Z52_FS_ERR_OPEN;

    const uint8_t *bytes = (const uint8_t *)src;
    uint32_t total_written = 0u;
    int32_t rc = Z52_FS_OK;
    while (total_written < len) {
        uint32_t want = len - total_written;
        if (want > 65536u) want = 65536u;
        uint32_t written = 0u;
        z52_fs_dcache_clean(bytes + total_written, want);
        int32_t wrc = fw_fs_write(fd, bytes + total_written, want, &written);
        if (wrc != 0 || written == 0u || written > want) {
            rc = Z52_FS_ERR_WRITE;
            break;
        }
        total_written += written;
    }
    if (fw_fs_close(fd) != 0 || rc != Z52_FS_OK || total_written != len) {
        return Z52_FS_ERR_WRITE;
    }

    uint32_t size = 0u;
    if (z52_fs_stat_size(path, &size) != Z52_FS_OK || size != len) {
        return Z52_FS_ERR_WRITE;
    }

    fd = fw_fs_open(path, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
    if (fd < 0) return Z52_FS_ERR_READ;
    _Alignas(64) uint8_t block[512];
    for (uint32_t off = 0u; off < len && rc == Z52_FS_OK;) {
        uint32_t want = len - off, got = 0u;
        if (want > sizeof(block)) want = sizeof(block);
        z52_fs_dcache_clean(block, want);
        if (fw_fs_read(fd, block, want, &got) != 0 || got == 0u || got > want) {
            rc = Z52_FS_ERR_READ;
            break;
        }
        z52_fs_dcache_inv(block, got);
        for (uint32_t j = 0u; j < got; j++) {
            if (block[j] != bytes[off + j]) {
                rc = Z52_FS_ERR_WRITE;
                break;
            }
        }
        off += got;
    }
    return fw_fs_close(fd) == 0 ? rc : Z52_FS_ERR_READ;
}

int32_t z52_fs_replace_file(const char *path, const void *src, uint32_t len, char drive) {
    if (!path || !src || !len) return Z52_FS_ERR_ARG;
    if (drive >= 'a' && drive <= 'z') drive = (char)(drive - ('a' - 'A'));
    if (drive == 'Q') return Z52_FS_OK; /* QSD2 has no writable FAT. */
    if (drive != 'A' && drive != 'B') return Z52_FS_ERR_ARG;
    if (z52_fs_is_recording_active()) return Z52_FS_ERR_WRITE;

    /* If caller passed an explicit drive prefix, enforce it strictly without cross-card scan. */
    int explicit_drv = 0;
    if (path[0] != '\0' && path[1] == ':') {
        char pdrv = path[0];
        if (pdrv >= 'a' && pdrv <= 'z') pdrv = (char)(pdrv - ('a' - 'A'));
        if (pdrv != drive) return Z52_FS_ERR_ARG;
        explicit_drv = 1;
        path += 2;
    }
    while (*path == '\\' || *path == '/') path++;
    if (*path == '\0') return Z52_FS_ERR_ARG;

    /* For relative managed asset paths, match the reader's A-before-B order so an
     * existing slot on the other card is updated in place without leaving a shadow copy. */
    char full[128];
    full[1] = ':';
    full[2] = '\\';
    uint32_t n = 3u;
    while (*path && n + 1u < sizeof(full)) {
        char c = *path++;
        full[n++] = (c == '/') ? '\\' : c;
    }
    if (*path) return Z52_FS_ERR_ARG;
    full[n] = '\0';
    uint32_t size = 0u;
    if (!explicit_drv) {
        for (uint32_t i = 0u; i < 2u; ++i) {
            full[0] = i ? 'B' : 'A';
            if (z52_fs_exists(full) && z52_fs_stat_size(full, &size) == Z52_FS_OK) {
                drive = full[0];
                break;
            }
        }
    }
    if ((z52_fs_mount_gen(drive) & 1u) == 0u) return Z52_FS_ERR_OPEN;
#if defined(__aarch64__)
    {
        uint32_t slot = (drive == 'B') ? 1u : 0u;
        if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)slot) == 0u) {
            return Z52_FS_ERR_OPEN;
        }
    }
#endif
    full[0] = drive;

    /* Atomic temp-file write + full readback verify + rollback-safe rename */
    char tmp_path[128];
    char bak_path[128];
    replace_derive_sib_path(full, ".TMP", tmp_path);
    replace_derive_sib_path(full, ".BAK", bak_path);

    int32_t wrc = replace_write_and_verify(tmp_path, src, len);
    if (wrc != Z52_FS_OK) {
        (void)fw_fs_unlink(tmp_path);
        return wrc;
    }

    int had_orig = (fw_fs_file_exists(full) >= 0);
    if (!had_orig) {
        if (fw_fs_rename(tmp_path, full) == 0) {
            return Z52_FS_OK;
        }
        (void)fw_fs_unlink(tmp_path);
        return Z52_FS_ERR_WRITE;
    }

    (void)fw_fs_unlink(bak_path);
    if (fw_fs_rename(full, bak_path) != 0) {
        (void)fw_fs_unlink(tmp_path);
        return Z52_FS_ERR_WRITE;
    }
    if (fw_fs_rename(tmp_path, full) != 0) {
        (void)fw_fs_rename(bak_path, full); /* Roll back original file */
        (void)fw_fs_unlink(tmp_path);
        return Z52_FS_ERR_WRITE;
    }
    (void)fw_fs_unlink(bak_path);
    return Z52_FS_OK;
}

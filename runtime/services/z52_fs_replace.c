/* Patch-only full file replacement. The resident log writer stays unchanged. */
#include "z52_fs.h"
#include "fw_api.h"

int32_t z52_fs_replace_file(const char *path, const void *src, uint32_t len, char drive) {
    if (!path || !src || !len) return Z52_FS_ERR_ARG;
    if (drive >= 'a' && drive <= 'z') drive = (char)(drive - ('a' - 'A'));
    if (drive == 'Q') return Z52_FS_OK; /* QSD2 has no writable FAT. */
    if (drive != 'A' && drive != 'B') return Z52_FS_ERR_ARG;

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
    uint32_t n = 3;
    while (*path && n + 1 < sizeof(full)) {
        char c = *path++;
        full[n++] = (c == '/') ? '\\' : c;
    }
    if (*path) return Z52_FS_ERR_ARG;
    full[n] = 0;
    uint32_t size;
    if (!explicit_drv) {
        for (uint32_t i = 0; i < 2; ++i) {
            full[0] = i ? 'B' : 'A';
            if (z52_fs_exists(full) && z52_fs_stat_size(full, &size) == Z52_FS_OK) {
                drive = full[0];
                break;
            }
        }
    }
    full[0] = drive;
    int32_t fd = fw_fs_open(full, FW_FS_O_REPLACE, FW_FS_ATTR_ARCHIVE);
    if (fd < 0) return Z52_FS_ERR_OPEN;
    z52_fs_dcache_clean(src, len);
    uint32_t written = 0;
    int32_t rc = fw_fs_write(fd, src, len, &written);
    if (fw_fs_close(fd) != 0 || rc || written != len ||
        z52_fs_stat_size(full, &size) != Z52_FS_OK || size != len) return Z52_FS_ERR_WRITE;

    fd = fw_fs_open(full, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
    if (fd < 0) return Z52_FS_ERR_READ;
    _Alignas(64) uint8_t block[512];
    for (uint32_t off = 0; off < len && !rc;) {
        uint32_t want = len - off, got = 0;
        if (want > sizeof(block)) want = sizeof(block);
        z52_fs_dcache_clean(block, want);
        if (fw_fs_read(fd, block, want, &got) || !got || got > want) {
            rc = Z52_FS_ERR_READ;
            break;
        }
        z52_fs_dcache_inv(block, got);
        for (uint32_t j = 0; j < got; ++j) {
            if (block[j] != ((const uint8_t *)src)[off+j]) rc = Z52_FS_ERR_WRITE;
        }
        off += got;
    }
    return fw_fs_close(fd) == 0 ? rc : Z52_FS_ERR_READ;
}

#include "live_photo_internal.h"

/* ---- Native FS adapter for z52_live_mux (strict exclusive create + D-cache maintenance) ---- */
static int lp_io_open_read(void *v, const char *path, int *out_fd) {
    (void)v;
    int32_t fd = fw_fs_open(path, 0u, 0x20u);
    if (fd < 0) return -1;
    *out_fd = (int)fd;
    return 0;
}

static int lp_io_create_excl(void *v, const char *path, int *out_fd) {
    (void)v;
    /* Belt-and-suspenders: refuse if file already exists, then request exclusive 0x101 */
    if (fw_fs_file_exists(path) >= 0) return -1;
    int32_t fd = fw_fs_open(path, 0x101u, 0x20u);
    if (fd < 0) return -2;
    *out_fd = (int)fd;
    return 0;
}

static int lp_io_read(void *v, int fd, void *buf, uint32_t len, uint32_t *out_got) {
    (void)v;
    uint32_t got = 0u;
    uint64_t pa = z52_mem_to_pa((uint64_t)(uintptr_t)buf, len ? len : 1u);
    if (len > 0u) fw_dcache_clean(buf, len);
    int32_t rc = fw_fs_read((int32_t)fd, (void *)(uintptr_t)(pa ? pa : (uint64_t)(uintptr_t)buf), len, &got);
    if (got > 0u) fw_dcache_inv(buf, got);
    *out_got = got;
    return (rc == 0) ? 0 : -1;
}

static int lp_io_write(void *v, int fd, const void *buf, uint32_t len, uint32_t *out_put) {
    (void)v;
    uint32_t put = 0u;
    uint64_t pa = z52_mem_to_pa((uint64_t)(uintptr_t)buf, len ? len : 1u);
    if (len > 0u) fw_dcache_clean(buf, len);
    int32_t rc = fw_fs_write((int32_t)fd, (const void *)(uintptr_t)(pa ? pa : (uint64_t)(uintptr_t)buf), len, &put);
    *out_put = put;
    return (rc == 0) ? 0 : -1;
}

static int lp_io_seek(void *v, int fd, uint64_t off, uint64_t *out_pos) {
    (void)v;
    uint32_t pos = 0u;
    uint32_t ok = fw_fs_seek((int32_t)fd, (uint32_t)off, 0u, &pos);
    if (out_pos) *out_pos = (uint64_t)pos;
    return ok ? 0 : -1;
}

static int lp_io_close(void *v, int fd) {
    (void)v;
    return (fw_fs_close((int32_t)fd) == 0) ? 0 : -1;
}

static int lp_io_remove(void *v, const char *path) {
    (void)v;
    return (fw_fs_unlink(path) == 0) ? 0 : -1;
}

static int lp_io_cancelled(void *v) {
    lp_fs_ctx_t *c = (lp_fs_ctx_t *)v;
    if (__atomic_load_n(&c->st->release_req, __ATOMIC_ACQUIRE)) return 1;
    if (__atomic_load_n(&c->st->mux_cancel, __ATOMIC_ACQUIRE)) return 1;
    if (c->st->mode == Z52_LIVE_MODE_OFF) return 1;
    if (z52_fs_mount_gen(c->drive) != c->mount_gen) return 1;
    return 0;
}

static void lp_io_yield(void *v) {
    (void)v;
    z52_rtos_yield();
}

void z52_lp_init_io_ops(z52_live_io_ops_t *io, lp_fs_ctx_t *fctx,
                        z52_live_photo_state_t *st, char drive, uint32_t mount_gen) {
    fctx->st = st;
    fctx->drive = drive;
    fctx->mount_gen = mount_gen;
    io->ctx = fctx;
    io->open_read = lp_io_open_read;
    io->create_excl = lp_io_create_excl;
    io->read = lp_io_read;
    io->write = lp_io_write;
    io->seek = lp_io_seek;
    io->close = lp_io_close;
    io->remove = lp_io_remove;
    io->cancelled = lp_io_cancelled;
    io->yield = lp_io_yield;
}

/* Decode C1.20 packed DCF file_id (verified at 0x40888128..0x408881A4):
 *   slot     = bits[30:29] (0='A', 1='B')
 *   dir_num  = bits[28:19] (100..999)
 *   file_num = bits[18:5]  (1..9999)
 *   ext_type = bits[3:0]   (< 9)
 *   reserved = bits[31:30] & bit[4] must be 0.
 */
int z52_lp_decode_file_id(uint32_t fid, char *out_drive, uint32_t *out_dir_num, uint32_t *out_file_num) {
    if ((fid & 0xC0000010u) != 0u) return 0;
    uint32_t slot = (fid >> 29) & 3u;
    uint32_t dir_num = (fid >> 19) & 0x3FFu;
    uint32_t file_num = (fid >> 5) & 0x3FFFu;
    uint32_t ext_type = fid & 0xFu;
    if (slot > 1u || dir_num < 100u || dir_num > 999u ||
        file_num < 1u || file_num > 9999u || ext_type >= 9u) {
        return 0;
    }
    *out_drive = (slot == 1u) ? 'B' : 'A';
    *out_dir_num = dir_num;
    *out_file_num = file_num;
    return 1;
}

static int32_t lp_enum_dcim_dir_cb(const void *entry) {
    if (!entry) return 1;
    const uint8_t *e = (const uint8_t *)entry;
    if ((e[0x20Eu] & 0x10u) == 0u) return 0; /* Directories only */
    char name[16];
    uint32_t n = 0u;
    while (n < 12u && e[n] != 0u) { name[n] = (char)e[n]; n++; }
    name[n] = '\0';
    if (n != 8u) return 0;
    /* Skip our own 100LIVE_ directory */
    if (name[0] == '1' && name[1] == '0' && name[2] == '0' &&
        (name[3] == 'L' || name[3] == 'l') && (name[4] == 'I' || name[4] == 'i') &&
        (name[5] == 'V' || name[5] == 'v') && (name[6] == 'E' || name[6] == 'e')) {
        return 0;
    }
    if (name[0] < '0' || name[0] > '9' || name[1] < '0' || name[1] > '9' ||
        name[2] < '0' || name[2] > '9') {
        return 0;
    }
    uint32_t num = (uint32_t)(name[0] - '0') * 100u +
                   (uint32_t)(name[1] - '0') * 10u +
                   (uint32_t)(name[2] - '0');
    z52_live_photo_state_t *st = lp_state();
    if (st->scan_want_dir_num != 0u) {
        if (num == st->scan_want_dir_num && st->scan_best_dir[0] == '\0') {
            st->scan_best_dir_num = num;
            z52_mem_copy64(st->scan_best_dir, name, 9u);
        }
    } else if (num >= st->scan_best_dir_num) {
        st->scan_best_dir_num = num;
        z52_mem_copy64(st->scan_best_dir, name, 9u);
    }
    return 0;
}

static int32_t lp_enum_dcim_file_cb(const void *entry) {
    if (!entry) return 1;
    const uint8_t *e = (const uint8_t *)entry;
    if ((e[0x20Eu] & 0x10u) != 0u) return 0; /* Regular files only */
    char name[16];
    uint32_t n = 0u;
    while (n < 13u && e[n] != 0u) { name[n] = (char)e[n]; n++; }
    name[n] = '\0';
    if (n != 12u || name[8] != '.') return 0;
    /* Require .JPG and skip our own LVP_####.JPG */
    char e0 = name[9], e1 = name[10], e2 = name[11];
    if (!((e0 == 'J' || e0 == 'j') && (e1 == 'P' || e1 == 'p') && (e2 == 'G' || e2 == 'g'))) {
        return 0;
    }
    if ((name[0] == 'L' || name[0] == 'l') && (name[1] == 'V' || name[1] == 'v') &&
        (name[2] == 'P' || name[2] == 'p') && name[3] == '_') {
        return 0;
    }
    uint32_t num = 0u;
    for (uint32_t i = 0u; i < 4u; i++) {
        char c = name[4u + i];
        if (c < '0' || c > '9') return 0;
        num = num * 10u + (uint32_t)(c - '0');
    }
    z52_live_photo_state_t *st = lp_state();
    if (st->scan_want_file_num != 0u) {
        if (num == st->scan_want_file_num && st->scan_best_file[0] == '\0') {
            st->scan_best_file_num = num;
            z52_mem_copy64(st->scan_best_file, name, 13u);
        }
    } else if (num >= st->scan_best_file_num) {
        st->scan_best_file_num = num;
        z52_mem_copy64(st->scan_best_file, name, 13u);
    }
    return 0;
}

static int lp_scan_dcim_jpeg(z52_live_photo_state_t *st, char drive,
                             uint32_t want_dir_num, uint32_t want_file_num,
                             char out_path[64], char out_digits[5]) {
    st->scan_want_dir_num = want_dir_num;
    st->scan_want_file_num = want_file_num;
    st->scan_best_dir_num = 0u;
    st->scan_best_dir[0] = '\0';
    st->scan_best_file_num = 0u;
    st->scan_best_file[0] = '\0';

    char dcim[16];
    dcim[0] = drive; dcim[1] = ':'; dcim[2] = '\\';
    z52_mem_copy64(dcim + 3, "DCIM", 5u);
    (void)fw_fs_enum_dir(dcim, 0x10u, lp_enum_dcim_dir_cb);
    if (st->scan_best_dir[0] == '\0') return -1;

    char subdir[32];
    z52_mem_copy64(subdir, dcim, 7u);
    subdir[7] = '\\';
    z52_mem_copy64(subdir + 8, st->scan_best_dir, 9u);
    (void)fw_fs_enum_dir(subdir, 0x20u, lp_enum_dcim_file_cb);
    if (st->scan_best_file[0] == '\0') return -2;

    z52_mem_copy64(out_path, subdir, 16u);
    out_path[16] = '\\';
    z52_mem_copy64(out_path + 17, st->scan_best_file, 13u);
    for (uint32_t i = 0u; i < 4u; i++) out_digits[i] = st->scan_best_file[4u + i];
    out_digits[4] = '\0';
    return 0;
}

int z52_lp_find_still_jpeg(z52_live_photo_state_t *st, uint32_t file_id,
                           char *out_drive, char out_path[64], char out_digits[5]) {
    char drive = 'A';
    uint32_t want_dir = 0u, want_file = 0u;
    if (z52_lp_decode_file_id(file_id, &drive, &want_dir, &want_file)) {
        if ((z52_fs_mount_gen(drive) & 1u) != 0u &&
            lp_scan_dcim_jpeg(st, drive, want_dir, want_file, out_path, out_digits) == 0) {
            *out_drive = drive;
            return 0;
        }
        /* Exact DCF coordinate failed (deleted photo or unmounted card): NEVER fall back to
         * an unrelated photo and unlink/overwrite its companions. */
        return -5;
    }
    /* Fallback to latest scan on mounted slot ONLY if file_id was non-DCF */
    drive = (z52_fs_mount_gen('A') & 1u) ? 'A' : ((z52_fs_mount_gen('B') & 1u) ? 'B' : 'A');
    if ((z52_fs_mount_gen(drive) & 1u) == 0u) return -3;
    if (lp_scan_dcim_jpeg(st, drive, 0u, 0u, out_path, out_digits) != 0) return -4;
    *out_drive = drive;
    return 0;
}

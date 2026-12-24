#include "live_photo.h"
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_ram.h"
#include "z52_mem.h"
#include "z52_fs.h"
#include "z52_lv_pipe.h"
#include "z52_osd.h"
#include "z52_settings_gen.h"
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

#ifdef Z52_RAM_LIVE_PHOTO_SIZE
_Static_assert(sizeof(z52_live_photo_state_t) <= Z52_RAM_LIVE_PHOTO_SIZE,
               "z52_live_photo_state_t exceeds ram_bytes allocation");
#endif

static inline z52_live_photo_state_t *lp_state(void) {
#ifdef Z52_RAM_LIVE_PHOTO_VA
    return (z52_live_photo_state_t *)(uintptr_t)Z52_RAM_LIVE_PHOTO_VA;
#else
#  error "Z52_RAM_LIVE_PHOTO_VA must be provided by generated z52_ram_slots.h"
#endif
}

static void lp_zero(void *p, uint32_t n) {
    uint8_t *d = (uint8_t *)p;
    while (n--) *d++ = 0u;
}

static void lp_copy(void *dst, const void *src, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n--) *d++ = *s++;
}

static uint64_t lp_now_us(void) {
#if defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__)
    uint64_t n = 0ULL, f = 0ULL;
    __asm__ volatile("mrs %0, cntpct_el0\n\tmrs %1, cntfrq_el0" : "=r"(n), "=r"(f));
    return f ? (n / f) * 1000000ULL + ((n % f) * 1000000ULL) / f : 0ULL;
#else
    uint64_t ts = 0ULL;
    fw_rtos_log_ts(&ts);
    return ts;
#endif
}

static z52_live_photo_state_t *lp_init_if_needed(void) {
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) {
        lp_zero(st, (uint32_t)sizeof(*st));
        st->magic = Z52_LIVE_PHOTO_MAGIC;
        st->mode = z52_setting_get_live_photo_mode();
        if (st->mode > Z52_LIVE_MODE_BOTH) st->mode = Z52_LIVE_MODE_OFF;
    }
    return st;
}

/* ---- Native FS adapter for z52_live_mux (strict exclusive create + D-cache maintenance) ---- */
typedef struct lp_fs_ctx {
    z52_live_photo_state_t *st;
    char drive;
    uint32_t mount_gen;
} lp_fs_ctx_t;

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
    if (z52_fs_mount_gen(c->drive) != c->mount_gen) return 1;
    return 0;
}

static void lp_io_yield(void *v) {
    (void)v;
    fw_dly_tsk(1u);
}

/* ---- Ring buffer borrow / release from PID 0x29 ---- */
static uint32_t lp_ring_total_bytes(void) {
    return Z52_LIVE_RING_BYTES + Z52_LIVE_FROZEN_BYTES + Z52_LIVE_AUX_BYTES +
           (Z52_LIVE_SNAP_SLOTS * Z52_LIVE_SNAP_SLOT_BYTES);
}

static uint8_t *lp_snap_slot_va(const z52_live_photo_state_t *st, uint32_t slot);

static void lp_copy_fast64(uint8_t *dst, const uint8_t *src, uint32_t n) {
    uint32_t i = 0u;
#if defined(__aarch64__)
    for (; i + 64u <= n; i += 64u) {
        uint8x16_t a = vld1q_u8(src + i);
        uint8x16_t b = vld1q_u8(src + i + 16u);
        uint8x16_t c = vld1q_u8(src + i + 32u);
        uint8x16_t d = vld1q_u8(src + i + 48u);
        vst1q_u8(dst + i, a);
        vst1q_u8(dst + i + 16u, b);
        vst1q_u8(dst + i + 32u, c);
        vst1q_u8(dst + i + 48u, d);
    }
    for (; i + 16u <= n; i += 16u) {
        vst1q_u8(dst + i, vld1q_u8(src + i));
    }
#else
    if ((((uintptr_t)dst | (uintptr_t)src) & 7u) == 0u) {
        uint64_t *d64 = (uint64_t *)(void *)dst;
        const uint64_t *s64 = (const uint64_t *)(const void *)src;
        uint32_t n64 = n >> 3;
        uint32_t k = 0u;
        for (; k + 4u <= n64; k += 4u) {
            uint64_t a = s64[k], b = s64[k + 1u], c = s64[k + 2u], d = s64[k + 3u];
            d64[k] = a; d64[k + 1u] = b; d64[k + 2u] = c; d64[k + 3u] = d;
        }
        for (; k < n64; k++) d64[k] = s64[k];
        i = n64 << 3;
    }
#endif
    for (; i < n; i++) dst[i] = src[i];
}

static int lp_is_photo_imb_ready(void) {
    if (*(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA != 0u) return 0;
    if (*(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA == FW_IMB_LAYOUT_HSFC) return 0;
    return fw_imb_pid_active(FW_IMB_PID_RAW_WORK) ? 1 : 0;
}

static int lp_ring_acquire(z52_live_photo_state_t *st) {
    if (st->ring_desc) return 0;
    if (!lp_is_photo_imb_ready()) {
        return -1;
    }
    uint32_t need = lp_ring_total_bytes();
    void *d = fw_imb_alloc(0x4C505247u /* "LPRG" */, FW_IMB_PID_RAW_WORK, need);
    if (!d) return -3;
    const uint64_t *rec = *(const uint64_t *const *)((const uint8_t *)d + 8u);
    if (!rec || (uint32_t)rec[1] < need) {
        fw_imb_free(d);
        return -4;
    }
    st->ring_desc = d;
    st->ring_pa = rec[0];
    st->ring_head = 0u;
    st->ring_byte_wr = 0u;
    st->frozen_count = 0u;
    st->frozen_ready = 0u;
    st->lv_mbox.worker_reading_slot = 0xFFFFFFFFu;
    st->lv_mbox.last_tap_us = 0ULL;
    return 0;
}

static void lp_ring_release(z52_live_photo_state_t *st) {
    if (st->ring_desc) {
        fw_imb_free(st->ring_desc);
        st->ring_desc = (void *)0;
    }
    st->ring_pa = 0ULL;
    st->ring_head = 0u;
    st->ring_byte_wr = 0u;
    st->frozen_count = 0u;
    st->frozen_ready = 0u;
    __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
    st->active = 0u;
}

static uint8_t *lp_ring_base_va(const z52_live_photo_state_t *st) {
    uint64_t wb = z52_mem_to_cacheable(st->ring_pa, lp_ring_total_bytes());
    return (uint8_t *)(uintptr_t)(wb ? wb : st->ring_pa);
}

static uint8_t *lp_snap_slot_va(const z52_live_photo_state_t *st, uint32_t slot) {
    return lp_ring_base_va(st) + Z52_LIVE_RING_BYTES + Z52_LIVE_FROZEN_BYTES +
           Z52_LIVE_AUX_BYTES + (size_t)(slot % Z52_LIVE_SNAP_SLOTS) * Z52_LIVE_SNAP_SLOT_BYTES;
}

/* Freeze [press - 1.5s .. press + 1.5s] starting at an IDR into the frozen arena. */
static int lp_freeze_window(z52_live_photo_state_t *st) {
    uint32_t head = st->ring_head;
    if (head < Z52_LIVE_MIN_FRAMES) return -1;
    uint32_t avail = (head < Z52_LIVE_RING_SLOTS) ? head : Z52_LIVE_RING_SLOTS;
    uint32_t oldest = head - avail;
    uint64_t want_start = (st->press_ts_us > Z52_LIVE_PRE_US) ? (st->press_ts_us - Z52_LIVE_PRE_US) : 0ULL;

    /* Find the latest IDR at or before want_start, or earliest IDR in ring */
    uint32_t start_idx = head;
    for (uint32_t i = oldest; i < head; i++) {
        const z52_lp_au_meta_t *m = &st->ring_meta[i % Z52_LIVE_RING_SLOTS];
        if (!m->is_idr) continue;
        if (start_idx == head || m->pts_us <= want_start) {
            start_idx = i;
        }
    }
    if (start_idx == head || (head - start_idx) < Z52_LIVE_MIN_FRAMES) return -2;

    uint8_t *ring_va = lp_ring_base_va(st);
    uint8_t *frz_va = ring_va + Z52_LIVE_RING_BYTES;
    uint32_t f_off = 0u, f_cnt = 0u;
    for (uint32_t i = start_idx; i < head && f_cnt < Z52_LIVE_RING_SLOTS; i++) {
        const z52_lp_au_meta_t *src = &st->ring_meta[i % Z52_LIVE_RING_SLOTS];
        if (f_off + src->bytes > Z52_LIVE_FROZEN_BYTES) break;
        lp_copy(frz_va + f_off, ring_va + src->off, src->bytes);
        st->frozen_meta[f_cnt].off = f_off;
        st->frozen_meta[f_cnt].bytes = src->bytes;
        st->frozen_meta[f_cnt].pts_us = src->pts_us;
        st->frozen_meta[f_cnt].is_idr = src->is_idr;
        f_off += src->bytes;
        f_cnt++;
    }
    if (f_cnt < Z52_LIVE_MIN_FRAMES) return -3;
    st->frozen_count = f_cnt;
    st->frozen_press_us = st->press_ts_us;
    st->frozen_ready = 1u;
    return 0;
}

/* Decode C1.20 packed DCF file_id (verified at 0x40888128..0x408881A4):
 *   slot     = bits[30:29] (0='A', 1='B')
 *   dir_num  = bits[28:19] (100..999)
 *   file_num = bits[18:5]  (1..9999)
 *   ext_type = bits[3:0]   (< 9)
 *   reserved = bits[31:30] & bit[4] must be 0.
 */
static int lp_decode_file_id(uint32_t fid, char *out_drive, uint32_t *out_dir_num, uint32_t *out_file_num) {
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
            lp_copy(st->scan_best_dir, name, 9u);
        }
    } else if (num >= st->scan_best_dir_num) {
        st->scan_best_dir_num = num;
        lp_copy(st->scan_best_dir, name, 9u);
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
            lp_copy(st->scan_best_file, name, 13u);
        }
    } else if (num >= st->scan_best_file_num) {
        st->scan_best_file_num = num;
        lp_copy(st->scan_best_file, name, 13u);
    }
    return 0;
}

static int lp_scan_dcim_jpeg(z52_live_photo_state_t *st, char drive,
                             uint32_t want_dir_num, uint32_t want_file_num,
                             char out_path[64], char out_digits[5], uint32_t *out_dir_len) {
    st->scan_want_dir_num = want_dir_num;
    st->scan_want_file_num = want_file_num;
    st->scan_best_dir_num = 0u;
    st->scan_best_dir[0] = '\0';
    st->scan_best_file_num = 0u;
    st->scan_best_file[0] = '\0';

    char dcim[16];
    dcim[0] = drive; dcim[1] = ':'; dcim[2] = '\\';
    lp_copy(dcim + 3, "DCIM", 5u);
    (void)fw_fs_enum_dir(dcim, 0x10u, lp_enum_dcim_dir_cb);
    if (st->scan_best_dir[0] == '\0') return -1;

    char subdir[32];
    lp_copy(subdir, dcim, 7u);
    subdir[7] = '\\';
    lp_copy(subdir + 8, st->scan_best_dir, 9u);
    (void)fw_fs_enum_dir(subdir, 0x20u, lp_enum_dcim_file_cb);
    if (st->scan_best_file[0] == '\0') return -2;

    lp_copy(out_path, subdir, 16u);
    out_path[16] = '\\';
    lp_copy(out_path + 17, st->scan_best_file, 13u);
    for (uint32_t i = 0u; i < 4u; i++) out_digits[i] = st->scan_best_file[4u + i];
    out_digits[4] = '\0';
    *out_dir_len = 17u;
    return 0;
}

static int lp_find_still_jpeg(z52_live_photo_state_t *st, uint32_t file_id,
                              char *out_drive, char out_path[64],
                              char out_digits[5], uint32_t *out_dir_len) {
    char drive = 'A';
    uint32_t want_dir = 0u, want_file = 0u;
    if (lp_decode_file_id(file_id, &drive, &want_dir, &want_file)) {
        if ((z52_fs_mount_gen(drive) & 1u) != 0u &&
            lp_scan_dcim_jpeg(st, drive, want_dir, want_file, out_path, out_digits, out_dir_len) == 0) {
            *out_drive = drive;
            return 0;
        }
    }
    /* Fallback to latest scan on mounted slot if file_id was non-DCF */
    drive = (z52_fs_mount_gen('A') & 1u) ? 'A' : ((z52_fs_mount_gen('B') & 1u) ? 'B' : 'A');
    if ((z52_fs_mount_gen(drive) & 1u) == 0u) return -3;
    if (lp_scan_dcim_jpeg(st, drive, 0u, 0u, out_path, out_digits, out_dir_len) != 0) return -4;
    *out_drive = drive;
    return 0;
}

static void lp_mux_ticket(z52_live_photo_state_t *st, uint32_t file_id) {
    char drive = 'A';
    char src_path[64];
    char digits[5];
    uint32_t dir_len = 0u;
    if (lp_find_still_jpeg(st, file_id, &drive, src_path, digits, &dir_len) != 0) {
        st->last_err = (uint32_t)(-401);
        st->clips_failed++;
        return;
    }

    uint32_t mgen = z52_fs_mount_gen(drive);
    if ((mgen & 1u) == 0u) return;

    uint8_t *ring_va = lp_ring_base_va(st);
    uint8_t *frz_va = ring_va + Z52_LIVE_RING_BYTES;
    uint8_t *aux_va = frz_va + Z52_LIVE_FROZEN_BYTES;
    /* Place AU table in borrowed AUX memory (0..4 KiB) to keep RTOS task stack tiny */
    z52_live_au_t *aus = (z52_live_au_t *)(void *)aux_va;
    uint8_t *work_buf = aux_va + (4u * 1024u);
    uint8_t *io_buf = aux_va + (64u * 1024u);

    uint32_t cnt = st->frozen_count;
    if (cnt > Z52_LIVE_RING_SLOTS) cnt = Z52_LIVE_RING_SLOTS;
    for (uint32_t i = 0u; i < cnt; i++) {
        aus[i].data = frz_va + st->frozen_meta[i].off;
        aus[i].bytes = st->frozen_meta[i].bytes;
        aus[i].pts_us = st->frozen_meta[i].pts_us;
        aus[i].is_idr = st->frozen_meta[i].is_idr;
    }

    lp_fs_ctx_t fctx = { st, drive, mgen };
    z52_live_io_ops_t io = {
        &fctx, lp_io_open_read, lp_io_create_excl, lp_io_read, lp_io_write,
        lp_io_seek, lp_io_close, lp_io_remove, lp_io_cancelled, lp_io_yield
    };

    int ok = 1;
    uint64_t mux_t0 = lp_now_us();
    uint32_t mode = st->mode;
    if (mode == Z52_LIVE_MODE_APPLE || mode == Z52_LIVE_MODE_BOTH) {
        char dir_apple[32];
        dir_apple[0] = drive; dir_apple[1] = ':'; dir_apple[2] = '\\';
        lp_copy(dir_apple + 3, "DCIM\\100LIVE_", 14u);
        (void)fw_fs_mkdir(dir_apple);

        char dst_jpg[48], dst_mov[48], uuid[37];
        z52_live_format_uuid(uuid, st->frozen_press_us ^ ((uint64_t)file_id << 32),
                             ((uint64_t)st->exposures << 32) | st->clips_saved);
        lp_copy(dst_jpg, dir_apple, 16u);
        lp_copy(dst_jpg + 16, "\\LIVE", 5u);
        lp_copy(dst_jpg + 21, digits, 4u);
        lp_copy(dst_jpg + 25, ".JPG", 5u);

        lp_copy(dst_mov, dst_jpg, 26u);
        lp_copy(dst_mov + 26, "MOV", 4u);

        uint32_t orient = 1u;
        int jrc = z52_live_mux_apple_jpeg_copy(&io, src_path, dst_jpg, uuid,
                                               io_buf, Z52_LIVE_IO_BUF_BYTES, &orient);
        int mrc = (jrc == 0)
                      ? z52_live_mux_apple_mov(&io, dst_mov, aus, cnt, Z52_W5_WIDTH, Z52_W5_HEIGHT,
                                               orient, st->frozen_press_us, uuid,
                                               work_buf, 60u * 1024u, io_buf, Z52_LIVE_IO_BUF_BYTES)
                      : jrc;
        if (mrc != 0) {
            if (jrc == 0) (void)fw_fs_unlink(dst_jpg);
            st->last_err = (jrc != 0) ? (uint32_t)(1000 - jrc) : (uint32_t)(2000 - mrc);
            ok = 0;
        }
    }

    if (ok && (mode == Z52_LIVE_MODE_ANDROID || mode == Z52_LIVE_MODE_BOTH)) {
        char dst_and[64];
        lp_copy(dst_and, src_path, dir_len);
        lp_copy(dst_and + dir_len, "LVP_", 4u);
        lp_copy(dst_and + dir_len + 4u, digits, 4u);
        lp_copy(dst_and + dir_len + 8u, ".JPG", 5u);
        int arc = z52_live_mux_android_jpeg(&io, src_path, dst_and, aus, cnt,
                                            Z52_W5_WIDTH, Z52_W5_HEIGHT,
                                            st->frozen_press_us,
                                            work_buf, 60u * 1024u, io_buf, Z52_LIVE_IO_BUF_BYTES);
        if (arc != 0) {
            st->last_err = (uint32_t)(3000 - arc);
            ok = 0;
        }
    }

    st->last_mux_ms = (uint32_t)((lp_now_us() - mux_t0) / 1000ULL);
    if (ok) st->clips_saved++;
    else st->clips_failed++;
}

static void lp_worker_step_capture(z52_live_photo_state_t *st, uint64_t now) {
    uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
    if (cstate == Z52_LIVE_CAP_POST) {
        if (now - st->press_ts_us >= Z52_LIVE_POST_US) {
            if (lp_freeze_window(st) == 0) {
                __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_READY, __ATOMIC_RELEASE);
                cstate = Z52_LIVE_CAP_READY;
            } else {
                __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
                __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
                return;
            }
        }
    }
    if (cstate == Z52_LIVE_CAP_READY) {
        uint32_t fid = __atomic_load_n(&st->capture_file_id, __ATOMIC_ACQUIRE);
        if (fid != 0u) {
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_MUXING, __ATOMIC_RELEASE);
            lp_mux_ticket(st, fid);
            st->frozen_ready = 0u;
            __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
        } else if (now - st->press_ts_us >= Z52_LIVE_JPG_WAIT_US) {
            /* RAW-only or failed JPEG write: drop frozen clip and return cleanly to IDLE */
            st->raw_only_expired++;
            st->frozen_ready = 0u;
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
        }
    }
}

/* ---- Background RTOS worker task (lowest capture priority, preemptible) ---- */
static void lp_worker_entry(uint64_t exinf) {
    z52_live_photo_state_t *st = (z52_live_photo_state_t *)(uintptr_t)exinf;
    uint32_t last_seq = 0u;
    for (;;) {
        if (__atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE) ||
            st->mode == Z52_LIVE_MODE_OFF ||
            !z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
            if (st->active || st->ring_desc || st->w5.magic) {
                z52_w5_close(&st->w5);
                lp_ring_release(st);
            }
            __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
            fw_dly_tsk(20u);
            continue;
        }

        /* Only operate in Photo mode (non-HSFC+ IMB layout with PID 0x29 active) & SD mounted */
        if (!lp_is_photo_imb_ready() || !z52_fs_is_mounted() ||
            (st->preempt_until_us != 0ULL && lp_now_us() < st->preempt_until_us)) {
            if (st->active) {
                z52_w5_close(&st->w5);
                lp_ring_release(st);
            }
            fw_dly_tsk(25u);
            continue;
        }

        __atomic_store_n(&st->worker_busy, 1u, __ATOMIC_RELEASE);

        if (!st->active) {
            int rrc = lp_ring_acquire(st);
            int wrc = (rrc == 0) ? z52_w5_open(&st->w5) : 0;
            if (rrc == 0 && wrc == 0) {
                st->active = 1u;
                st->last_idr_us = 0ULL;
                st->last_err = 0u;
            } else {
                st->last_err = (rrc != 0) ? (uint32_t)(rrc - 100) : (uint32_t)(wrc - 200);
                lp_ring_release(st);
                __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
                fw_dly_tsk(100u);
                continue;
            }
        }

        /* 1. Encode latest tear-free snapshot from ping-pong buffer if new */
        uint32_t seq = __atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE);
        if (seq != last_seq && st->lv_mbox.y_va && st->lv_mbox.uv_va) {
            uint32_t slot = st->lv_mbox.snap_slot;
            __atomic_store_n(&st->lv_mbox.worker_reading_slot, slot, __ATOMIC_RELEASE);
            z52_lp_lv_mbox_t snap = st->lv_mbox;
            if (__atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE) == seq && snap.snap_slot == slot) {
                last_seq = seq;
                uint64_t now = lp_now_us();
                int force_idr = (st->last_idr_us == 0ULL || (now - st->last_idr_us) >= Z52_LIVE_IDR_PERIOD_US) ? 1 : 0;

                if (st->ring_byte_wr + (512u * 1024u) > Z52_LIVE_RING_BYTES) {
                    st->ring_byte_wr = 0u;
                }
                uint8_t *dst_au = lp_ring_base_va(st) + st->ring_byte_wr;
                uint32_t au_bytes = 0u;
                int is_idr = 0;
                /* Encode from our exclusive ping-pong snapshot buffer (100% tear-free) */
                int erc = z52_w5_encode_nv(&st->w5,
                                           (const uint8_t *)(uintptr_t)snap.y_va,
                                           (const uint8_t *)(uintptr_t)snap.uv_va,
                                           snap.width, snap.height,
                                           snap.y_stride, snap.uv_stride,
                                           (int)snap.is_nv12, force_idr,
                                           dst_au, 512u * 1024u,
                                           &au_bytes, &is_idr);
                if (erc == 0 && au_bytes > 0u) {
                    uint32_t idx = st->ring_head % Z52_LIVE_RING_SLOTS;
                    st->ring_meta[idx].off = st->ring_byte_wr;
                    st->ring_meta[idx].bytes = au_bytes;
                    st->ring_meta[idx].pts_us = now;
                    st->ring_meta[idx].is_idr = (uint32_t)is_idr;
                    st->ring_byte_wr = (st->ring_byte_wr + au_bytes + 63u) & ~63u;
                    st->ring_head++;
                    if (is_idr) st->last_idr_us = now;
                } else if (erc != 0) {
                    st->last_err = (uint32_t)(erc - 300);
                }
            }
            __atomic_store_n(&st->lv_mbox.worker_reading_slot, 0xFFFFFFFFu, __ATOMIC_RELEASE);
        }

        /* 2 & 3. Advance single-flight post-roll freeze, JPEG pairing & async mux */
        lp_worker_step_capture(st, lp_now_us());

        __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
        /* Yield minimally if a fresh snapshot is already queued; otherwise poll at 3 ms */
        fw_dly_tsk((__atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE) != last_seq) ? 1u : 3u);
    }
}

static void lp_ensure_worker(z52_live_photo_state_t *st) {
    if (st->task_started) return;
    /* TOPPERS/FMP 56-byte task descriptor (matches ptp_debug / fw_cre_tsk ABI) */
    struct {
        uint32_t attr;
        uint32_t _pad0;
        uint64_t exinf;
        uint64_t entry;
        uint32_t pri;
        uint32_t _pad1;
        uint64_t stksz;
        uint64_t stk;
        uint32_t prcid;
        uint32_t affinity;
    } ctsk;
    lp_zero(&ctsk, (uint32_t)sizeof(ctsk));
    ctsk.exinf = (uint64_t)(uintptr_t)st;
    ctsk.entry = (uint64_t)(uintptr_t)lp_worker_entry;
    ctsk.pri = 181u; /* Low background priority (1..256; never starves LV/AF/UI/WDT) */
    ctsk.stksz = Z52_LIVE_WORKER_STACK_SZ;
    ctsk.stk = (uint64_t)(uintptr_t)st->worker_stack;
    ctsk.prcid = 3u;
    ctsk.affinity = 0xFFFFFFFFu;
    int32_t tid = fw_cre_tsk(&ctsk);
    if (tid > 0 && fw_sta_tsk(tid, (uint64_t)(uintptr_t)st) == 0) {
        st->task_id = tid;
        st->task_started = 1u;
    }
}

/* ---- Shared preemption routine (Slot 14 w5_bringup & Slot 46 imb_layout_check) ---- */
static void lp_preempt_all(z52_live_photo_state_t *st) {
    if (!st->active && !st->ring_desc && !st->w5.magic) return;
    __atomic_store_n(&st->release_req, 1u, __ATOMIC_RELEASE);
    st->preempt_count++;
    z52_w5_preempt(&st->w5);
    uint64_t t0 = lp_now_us();
    while (__atomic_load_n(&st->worker_busy, __ATOMIC_ACQUIRE) != 0u &&
           (lp_now_us() - t0) < 500000ULL) {
        fw_dly_tsk(1u);
    }
    lp_ring_release(st);
    st->preempt_until_us = lp_now_us() + 2000000ULL;
    __atomic_store_n(&st->release_req, 0u, __ATOMIC_RELEASE);
}

/* ---- Hook callbacks ---- */
void z52_live_photo_w5_bringup_before(uint64_t *regs) {
    if (!regs) return;
    /* Ignore our own client 4 bringup */
    if ((uint32_t)regs[0] == FW_W5_LIVE_CLIENT) return;
    z52_live_photo_state_t *st = lp_init_if_needed();
    lp_preempt_all(st);
}

void z52_live_photo_imb_layout_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    uint32_t req_layout = *(const volatile uint32_t *)(uintptr_t)regs[0];
    uint32_t cur_layout = *(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA;
    if (req_layout == cur_layout) return;
    z52_live_photo_state_t *st = lp_init_if_needed();
    lp_preempt_all(st);
}

void z52_live_photo_exposure_before(uint64_t *regs) {
    (void)regs;
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (!st->active || st->mode == Z52_LIVE_MODE_OFF) return;
    /* Single-flight capture: single-tap in S/CL/CH triggers normally; overlapping
     * rapid burst frames coalesce cleanly without corrupting clip-to-JPEG pairing. */
    uint32_t expected = Z52_LIVE_CAP_IDLE;
    if (!__atomic_compare_exchange_n(&st->capture_state, &expected, Z52_LIVE_CAP_ARMING,
                                     0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        st->burst_skipped++;
        return;
    }
    st->press_ts_us = lp_now_us();
    __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
    st->exposures++;
    __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_POST, __ATOMIC_RELEASE);
}

void z52_live_photo_file_write_before(uint64_t *regs) {
    if (!regs) return;
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (st->mode == Z52_LIVE_MODE_OFF) return;
    /* w0 = group (0=G1 SD), w1 = write_mode (0=JPEG), x2 = entry+0x48 (first u32 = file_id) */
    if ((uint32_t)regs[0] == 0u && (uint32_t)regs[1] == 0u && regs[2] != 0ULL) {
        st->pending_write_payload = regs[2];
        st->pending_write_id = *(const volatile uint32_t *)(uintptr_t)regs[2];
        st->pending_write_mode = 1u;
    }
}

void z52_live_photo_file_write_after(uint64_t *regs) {
    if (!regs) return;
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (!st->pending_write_mode || regs[2] != st->pending_write_payload) return;
    st->pending_write_mode = 0u;
    st->pending_write_payload = 0ULL;
    uint32_t fid = st->pending_write_id;
    /* Ignore failed writes (w0 != 0) or disabled state */
    if ((uint32_t)regs[0] != 0u || !fid || st->mode == Z52_LIVE_MODE_OFF) return;

    uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
    if (cstate == Z52_LIVE_CAP_POST || cstate == Z52_LIVE_CAP_READY) {
        /* Bind only the first completed JPEG (ignores backup slot B or extra burst JPEGs) */
        uint32_t zero_fid = 0u;
        (void)__atomic_compare_exchange_n(&st->capture_file_id, &zero_fid, fid,
                                          0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return;
    }
    /* Fallback trigger when normal still path did not traverse Slot 48 */
    if (cstate == Z52_LIVE_CAP_IDLE && st->active) {
        uint32_t expected = Z52_LIVE_CAP_IDLE;
        if (__atomic_compare_exchange_n(&st->capture_state, &expected, Z52_LIVE_CAP_ARMING,
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            uint64_t now = lp_now_us();
            st->press_ts_us = (now > 350000ULL) ? (now - 350000ULL) : now;
            __atomic_store_n(&st->capture_file_id, fid, __ATOMIC_RELEASE);
            st->exposures++;
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_POST, __ATOMIC_RELEASE);
        }
    }
}

void z52_live_photo_lv_submit_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (!st->active || st->mode == Z52_LIVE_MODE_OFF) return;
    if (*(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA != 0u ||
        *(const volatile uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA > 1u) {
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) return;
    /* Only cmd_type == 0 is LiveView Direct Input */
    if (*(const volatile uint32_t *)(uintptr_t)req != 0u) return;

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(req, &g);
    uint64_t desc = req + 0x08ULL;
    uint64_t raw_y = 0ULL, y_pa = 0ULL, y_va = 0ULL, y_bytes = 0ULL;
    if (!z52_lv_validate_8bit_y(desc, &g, &raw_y, &y_pa, &y_va, &y_bytes)) return;
    if (g.crop_w < 320u || g.crop_h < 200u || g.uvstride < g.crop_w) return;

    uint64_t raw_uv = *(const volatile uint64_t *)(uintptr_t)(desc + FW_LV_DESC_UV_VA_OFF);
    if (!raw_uv) return;
    uint32_t is_nv12 = (g.fmt == FW_LV_FMT_NV12_8BIT) ? 1u : 0u;
    uint32_t uv_y0 = is_nv12 ? ((uint32_t)g.crop_y0 >> 1) : (uint32_t)g.crop_y0;
    uint32_t uv_h = is_nv12 ? (g.crop_h >> 1) : g.crop_h;
    uint64_t uv_addr = raw_uv + (uint64_t)g.uvstride * uv_y0 + (uint64_t)g.crop_x0;
    uint64_t uv_va = z52_mem_to_cacheable(uv_addr, (uint64_t)g.uvstride * uv_h);
    if (!uv_va) return;

    uint64_t now = lp_now_us();
    /* Throttle snapshot copy to 30 fps so 60 fps AF LiveView stays smooth */
    if (st->lv_mbox.last_tap_us != 0ULL && (now - st->lv_mbox.last_tap_us) < 31000ULL) {
        return;
    }
    if (!st->ring_pa || __atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE)) return;

    uint32_t y_plane_sz = g.crop_w * g.crop_h;
    uint32_t uv_plane_sz = g.crop_w * uv_h;
    if (y_plane_sz + uv_plane_sz > Z52_LIVE_SNAP_SLOT_BYTES) return;

    /* Pick a ping-pong slot not currently read by worker */
    uint32_t busy_slot = __atomic_load_n(&st->lv_mbox.worker_reading_slot, __ATOMIC_ACQUIRE);
    uint32_t slot = (busy_slot == 0u) ? 1u : 0u;
    uint8_t *dst_y = lp_snap_slot_va(st, slot);
    uint8_t *dst_uv = dst_y + y_plane_sz;

    /* Synchronously snapshot completed LV frame via WB cacheable alias.
     * Batch DC CIVAC across each plane with ONE DSB SY per plane (2 barriers total
     * instead of 341-682 per-row barriers) so 60 fps half-press AF never stalls. */
    const uint8_t *src_y = (const uint8_t *)(uintptr_t)(y_va + (uint64_t)g.crop_x0);
    const uint8_t *src_uv = (const uint8_t *)(uintptr_t)uv_va;
    if (g.ystride == g.crop_w) {
        z52_mem_dcache_clean_inv_nodsb(src_y, y_plane_sz);
        z52_mem_dsb_sy();
        lp_copy_fast64(dst_y, src_y, y_plane_sz);
    } else {
        for (uint32_t r = 0u; r < g.crop_h; r++) {
            z52_mem_dcache_clean_inv_nodsb(src_y + (size_t)r * g.ystride, g.crop_w);
        }
        z52_mem_dsb_sy();
        for (uint32_t r = 0u; r < g.crop_h; r++) {
            lp_copy_fast64(dst_y + (size_t)r * g.crop_w, src_y + (size_t)r * g.ystride, g.crop_w);
        }
    }
    if (g.uvstride == g.crop_w) {
        z52_mem_dcache_clean_inv_nodsb(src_uv, uv_plane_sz);
        z52_mem_dsb_sy();
        lp_copy_fast64(dst_uv, src_uv, uv_plane_sz);
    } else {
        for (uint32_t r = 0u; r < uv_h; r++) {
            z52_mem_dcache_clean_inv_nodsb(src_uv + (size_t)r * g.uvstride, g.crop_w);
        }
        z52_mem_dsb_sy();
        for (uint32_t r = 0u; r < uv_h; r++) {
            lp_copy_fast64(dst_uv + (size_t)r * g.crop_w, src_uv + (size_t)r * g.uvstride, g.crop_w);
        }
    }

    uint32_t next_seq = st->lv_mbox.seq + 1u;
    st->lv_mbox.y_va = (uint64_t)(uintptr_t)dst_y;
    st->lv_mbox.uv_va = (uint64_t)(uintptr_t)dst_uv;
    st->lv_mbox.width = g.crop_w;
    st->lv_mbox.height = g.crop_h;
    st->lv_mbox.y_stride = g.crop_w;
    st->lv_mbox.uv_stride = g.crop_w;
    st->lv_mbox.is_nv12 = is_nv12;
    st->lv_mbox.ts_us = now;
    st->lv_mbox.last_tap_us = now;
    st->lv_mbox.snap_slot = slot;
    __atomic_store_n(&st->lv_mbox.seq, next_seq, __ATOMIC_RELEASE);
}

/* ---- LiveView OSD LIVE badge (sits below photo_fx MIST/GRN at y=168..198) ---- */
enum { LP_BADGE_X = 8u, LP_BADGE_Y = 168u, LP_BADGE_W = 68u, LP_BADGE_H = 30u, LP_BADGE_ALPHA = 228u };

static void lp_paint_badge(z52_live_photo_state_t *st) {
    uint32_t badge = 0u;
    if (st->mode != Z52_LIVE_MODE_OFF &&
        st->active &&
        !__atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE) &&
        z52_feature_enabled(Z52_FEAT_LIVE_PHOTO) &&
        *(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA == 0u &&
        *(const volatile uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA <= 1u &&
        *(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA != FW_IMB_LAYOUT_HSFC) {
        uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
        badge = (cstate != Z52_LIVE_CAP_IDLE) ? 2u : 1u;
    }
    if (!badge && !st->badge_planes[0] && !st->badge_planes[1] && !st->badge_planes[2]) return;

    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, LP_BADGE_X + LP_BADGE_W, LP_BADGE_Y + LP_BADGE_H)) return;
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, (uint64_t)s.astride * (LP_BADGE_Y + LP_BADGE_H));
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, (uint64_t)s.stride * (LP_BADGE_Y + LP_BADGE_H));
    if (!s.alpha || !s.color) return;

    uint64_t plane = (uint64_t)(uintptr_t)s.alpha;
    uint32_t slot = 0u;
    while (slot < 3u && st->badge_planes[slot] != plane) slot++;
    if (!badge && slot == 3u) return;

    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.alpha + (size_t)y * s.astride + LP_BADGE_X), LP_BADGE_W);
    }
    z52_mem_dsb_sy();

    uint8_t first = 0u;
    int occupied = 0;
    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        volatile uint8_t *a = s.alpha + (size_t)y * s.astride + LP_BADGE_X;
        if (y == LP_BADGE_Y) first = a[0];
        for (uint32_t x = 0u; x < LP_BADGE_W; x++) occupied |= (a[x] != first);
    }
    /* Never draw over native UI/overlays; only claim transparent rect or our own alpha tag */
    if (occupied || (first && (slot == 3u || first <= LP_BADGE_ALPHA || first > LP_BADGE_ALPHA + 2u))) {
        if (slot < 3u) st->badge_planes[slot] = 0ULL;
        return;
    }
    if (!badge) {
        if (first) z52_osd_clear_rect(&s, LP_BADGE_X, LP_BADGE_Y, LP_BADGE_W, LP_BADGE_H);
        st->badge_planes[slot] = 0ULL;
        return;
    }

    uint8_t tag = (uint8_t)(LP_BADGE_ALPHA + badge);
    if (first == tag) return;
    z52_osd_record_alpha_ring(st->badge_planes, plane);
    for (uint32_t y = LP_BADGE_Y; y < LP_BADGE_Y + LP_BADGE_H; y++) {
        z52_mem_dcache_inv_nodsb((const void *)(s.color + (size_t)y * s.stride + LP_BADGE_X * 2u), LP_BADGE_W * 2u);
    }
    z52_mem_dsb_sy();

    /* White when armed/rolling; warm yellow highlight while post-rolling or muxing */
    z52_yuva_t fg = (badge == 2u)
        ? (z52_yuva_t){ 210u, 16u, 146u, tag }
        : (z52_yuva_t){ 235u, 128u, 128u, tag };
    z52_yuva_t bg = { 16u, 128u, 128u, tag };
    z52_osd_fill_box(&s, LP_BADGE_X, LP_BADGE_Y, LP_BADGE_W, LP_BADGE_H, bg, fg);
    z52_osd_draw_text_2x(&s, LP_BADGE_X + 8u, LP_BADGE_Y + 8u, "LIVE", fg);
}

static void lp_update_badge(z52_live_photo_state_t *st) {
    if (__atomic_exchange_n(&st->badge_busy, 1u, __ATOMIC_ACQUIRE)) return;
    lp_paint_badge(st);
    __atomic_store_n(&st->badge_busy, 0u, __ATOMIC_RELEASE);
}

/* ---- Periodic tick & Menu callbacks ---- */
void z52_live_photo_tick(void) {
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (st->mode != Z52_LIVE_MODE_OFF && z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
        lp_ensure_worker(st);
    }
    lp_update_badge(st);
}

uint32_t z52_live_photo_menu_get(void) {
    return lp_init_if_needed()->mode;
}

void z52_live_photo_menu_pick(uint32_t idx) {
    z52_live_photo_state_t *st = lp_init_if_needed();
    if (idx > Z52_LIVE_MODE_BOTH) idx = Z52_LIVE_MODE_OFF;
    st->mode = idx;
    z52_setting_set_live_photo_mode((uint8_t)idx);
    if (idx != Z52_LIVE_MODE_OFF) {
        z52_gate_arm_from_menu();
        lp_ensure_worker(st);
    }
}

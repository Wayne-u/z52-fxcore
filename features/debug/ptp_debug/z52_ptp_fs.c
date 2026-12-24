/*
 * Nikon Z5 II (C1.20) `--profile debug` SD Card Directory Listing, 256 KiB Bulk
 * Streaming I/O, and In-Camera Physical Readback CRC32 Verification.
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm). All bulk I/O runs strictly on the
 * background RTOS task via the reserved 256 KiB Z52_SD_STAGING_VA buffer.
 */
#include "z52_ptp_internal.h"

#define Z52_PTP_FS_LIST_MAX_PER_PAGE \
    ((FXP2_MAX_RESP_BODY - (uint32_t)sizeof(fxp2_fs_list_resp_hdr_t)) / (uint32_t)sizeof(fxp2_fs_dir_entry_t))

/* Pure-RO 4-bit nibble IEEE 802.3 CRC32 table (64 B .rodata; zero writable state) */
static const uint32_t k_ptp_crc32_nib[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu,
    0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu,
    0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu,
};

static uint32_t ptp_crc32_update(uint32_t crc, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        uint8_t b = buf[i];
        crc ^= (uint32_t)b;
        crc = (crc >> 4) ^ k_ptp_crc32_nib[crc & 0xFu];
        crc = (crc >> 4) ^ k_ptp_crc32_nib[crc & 0xFu];
    }
    return crc;
}

static int ptp_fs_norm_and_check_path(const char *raw_in, char out[FXP2_FS_LIST_PATH_MAX], int allow_root) {
    if (!raw_in || raw_in[0] == '\0') return 0;
    uint32_t plen = 0u;
    while (raw_in[plen] != '\0' && plen + 1u < FXP2_FS_LIST_PATH_MAX) {
        char c = raw_in[plen];
        if ((uint8_t)c < 0x20u || (uint8_t)c > 0x7Eu) return 0;
        out[plen] = (c == '/') ? '\\' : c;
        plen++;
    }
    if (raw_in[plen] != '\0') return 0; /* truncated */
    out[plen] = '\0';
    while (plen > 3u && out[plen - 1u] == '\\') {
        out[--plen] = '\0';
    }
    if (plen < 2u || out[1] != ':') return 0;
    if (out[0] >= 'a' && out[0] <= 'z') {
        out[0] = (char)(out[0] - ('a' - 'A'));
    }
    if (out[0] != 'A' && out[0] != 'B') return 0;
    if (plen == 2u) {
        out[2] = '\\';
        out[3] = '\0';
        plen = 3u;
    } else if (out[2] != '\\') {
        return 0;
    }
    if (!allow_root && plen <= 3u) return 0;

    /* Reject empty, ".", and ".." traversal segments */
    uint32_t i = 3u;
    while (i < plen) {
        uint32_t seg_start = i;
        while (i < plen && out[i] != '\\') i++;
        uint32_t seg_len = i - seg_start;
        if (seg_len == 0u) return 0;
        if (seg_len == 1u && out[seg_start] == '.') return 0;
        if (seg_len == 2u && out[seg_start] == '.' && out[seg_start + 1u] == '.') return 0;
        if (i < plen && out[i] == '\\') i++;
    }
    return 1;
}

static int ptp_fs_slot_ready(char drive) {
    if ((z52_fs_mount_gen(drive) & 1u) == 0u) return 0;
#ifndef Z52_PTP_HOST_TEST
    uint32_t sd_slot = (drive == 'B') ? 1u : 0u;
    if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)sd_slot) == 0u) {
        return 0;
    }
#endif
    return 1;
}

int z52_ptp_fs_is_recording(void) {
#ifdef Z52_PTP_HOST_TEST
    return 0;
#else
    return z52_cam_is_recording();
#endif
}

static inline int ptp_fs_is_recording(void) {
    return z52_ptp_fs_is_recording();
}

static int32_t ptp_fs_list_enum_cb(const void *entry) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (!entry) return 1;

    const uint8_t *e = (const uint8_t *)entry;
    char short_buf[16];
    char name_buf[48];
    z52_mem_zero(short_buf, sizeof(short_buf));
    z52_mem_zero(name_buf, sizeof(name_buf));
    uint32_t si = 0u;
    /* 8.3 short name field occupies bytes +0x00..+0x0C (max 12 chars + NUL); never read +0x0E LFN */
    while (si < 13u && e[si] != 0u) {
        short_buf[si] = (char)e[si];
        si++;
    }
    short_buf[si] = '\0';

    uint32_t has_lfn = 0u;
    uint16_t first_u16 = (uint16_t)e[0x0E] | ((uint16_t)e[0x0F] << 8u);
    if (first_u16 != 0u) {
        has_lfn = FXP2_FS_ENTRY_FLAG_LFN;
        uint32_t ni = 0u;
        for (uint32_t k = 0u; k < 255u && ni + 1u < sizeof(name_buf); k++) {
            uint16_t ch = (uint16_t)e[0x0E + k * 2u] | ((uint16_t)e[0x0F + k * 2u] << 8u);
            if (ch == 0u) break;
            name_buf[ni++] = (ch >= 0x20u && ch <= 0x7Eu) ? (char)ch : '_';
        }
        name_buf[ni] = '\0';
    } else {
        for (uint32_t k = 0u; k <= si && k < sizeof(name_buf); k++) {
            name_buf[k] = short_buf[k];
        }
        name_buf[sizeof(name_buf) - 1u] = '\0';
    }
    if (name_buf[0] == '\0') return 0;

    uint32_t idx = st->fs_list_seen++;
    if (idx < st->fs_list_start) {
        return 0;
    }
    if (st->fs_list_returned >= Z52_PTP_FS_LIST_MAX_PER_PAGE) {
        st->fs_list_has_more = 1u;
        return 1; /* Page full; stop enumeration cleanly */
    }

    fxp2_fs_dir_entry_t rec;
    z52_mem_zero(&rec, sizeof(rec));
    uint64_t fsz = 0ULL;
    for (uint32_t b = 0u; b < 8u; b++) {
        fsz |= ((uint64_t)e[0x218u + b]) << (b * 8u);
    }
    rec.size  = fsz;
    rec.attr  = (uint32_t)e[0x20E];
    rec.flags = has_lfn;
    z52_mem_copy64(rec.short_name, short_buf, sizeof(rec.short_name));
    z52_mem_copy64(rec.name, name_buf, sizeof(rec.name));

    uint32_t dst_off = (uint32_t)sizeof(fxp2_fs_list_resp_hdr_t)
                     + st->fs_list_returned * (uint32_t)sizeof(fxp2_fs_dir_entry_t);
    z52_mem_copy64(st->resp_buf + dst_off, &rec, sizeof(rec));
    st->fs_list_returned++;
    return 0;
}

static void ptp_fs_reset_pipeline_state(z52_ptp_debug_ram_t *st) {
    __atomic_store_n(&st->fs_pipe_slot_st[0], 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->fs_pipe_slot_st[1], 0u, __ATOMIC_RELEASE);
    st->fs_pipe_slot_len[0] = 0u;
    st->fs_pipe_slot_len[1] = 0u;
    st->fs_pipe_slot_off[0] = 0ULL;
    st->fs_pipe_slot_off[1] = 0ULL;
    st->fs_pipe_prod        = 0u;
    st->fs_pipe_cons        = 0u;
    st->fs_pipe_queued_off  = 0ULL;
    __atomic_store_n(&st->fs_pipe_err, 0u, __ATOMIC_RELEASE);
    st->fs_rd_prefetch      = 0u;
    st->fs_rd_pre_state     = 0u;
    st->fs_rd_pre_slot      = 0u;
    st->fs_rd_pre_len       = 0u;
    st->fs_rd_pre_crc       = 0xFFFFFFFFu;
    __atomic_store_n(&st->fs_rd_pre_busy, 0u, __ATOMIC_RELEASE);
    st->fs_rd_pre_off       = 0ULL;
    st->resp_bulk_slot      = 0u;
}

int z52_ptp_fs_pipe_has_work(const z52_ptp_debug_ram_t *st) {
    uint32_t slot = st->fs_pipe_cons & 1u;
    return (__atomic_load_n(&st->fs_pipe_slot_st[slot], __ATOMIC_ACQUIRE) == 1u) ? 1 : 0;
}

int z52_ptp_fs_can_prefetch(const z52_ptp_debug_ram_t *st) {
    if (st->fs_fd < 0 || st->fs_mode != FXP2_FS_OPEN_MODE_RDONLY || st->fs_rd_prefetch == 0u) {
        return 0;
    }
    if (st->fs_rd_pre_state != 0u || st->fs_offset >= st->fs_file_size) {
        return 0;
    }
    if (__atomic_load_n(&st->fs_close_pending, __ATOMIC_ACQUIRE) != 0u ||
        __atomic_load_n(&st->cancel_req, __ATOMIC_ACQUIRE) != 0u ||
        !ptp_gate_is_open(st) ||
        ptp_fw_session_id() != st->fs_session) {
        return 0;
    }
    return 1;
}

void z52_ptp_fs_drain_pipe_one(z52_ptp_debug_ram_t *st) {
    uint32_t slot = st->fs_pipe_cons & 1u;
    if (__atomic_load_n(&st->fs_pipe_slot_st[slot], __ATOMIC_ACQUIRE) != 1u) {
        return;
    }
    __atomic_store_n(&st->fs_pipe_slot_st[slot], 2u, __ATOMIC_RELEASE);

    uint32_t len = st->fs_pipe_slot_len[slot];
    uint64_t off = st->fs_pipe_slot_off[slot];
    uint32_t err = __atomic_load_n(&st->fs_pipe_err, __ATOMIC_ACQUIRE);

    if (err == 0u) {
        if (st->fs_fd < 0 || st->fs_mode != FXP2_FS_OPEN_MODE_REPLACE ||
            !ptp_write_is_authorized(st, st->fs_session) ||
            ptp_fs_is_recording() ||
            st->fs_mount_gen == 0u ||
            z52_fs_mount_gen((char)st->fs_drive) != st->fs_mount_gen ||
            off != st->fs_offset ||
            len > Z52_SD_CHUNK_SIZE) {
            err = FXP2_ST_ERR_FAULT;
        } else if (len > 0u) {
            uint8_t *buf = ptp_sd_staging_slot(slot);
            fw_dcache_clean(buf, len);
            uint32_t written = 0u;
            int32_t rc = fw_fs_write(st->fs_fd, buf, len, &written);
            if (rc != 0 || written != len) {
                err = FXP2_ST_ERR_FAULT;
            } else {
                st->fs_crc_state = ptp_crc32_update(st->fs_crc_state, buf, written);
                st->fs_offset += (uint64_t)written;
            }
        }
        if (err != 0u) {
            __atomic_store_n(&st->fs_pipe_err, err, __ATOMIC_RELEASE);
            if (st->fs_fd >= 0) {
                (void)fw_fs_close(st->fs_fd);
                st->fs_fd = -1;
            }
        }
    }

    st->fs_pipe_cons++;
    __atomic_store_n(&st->fs_pipe_slot_st[slot], 0u, __ATOMIC_RELEASE);
}

void z52_ptp_fs_drain_pipe_all(z52_ptp_debug_ram_t *st) {
    for (uint32_t guard = 0u; guard < 4u && z52_ptp_fs_pipe_has_work(st); guard++) {
        z52_ptp_fs_drain_pipe_one(st);
    }
}

void z52_ptp_fs_prefetch_one(z52_ptp_debug_ram_t *st) {
    if (st->fs_fd < 0 || st->fs_mode != FXP2_FS_OPEN_MODE_RDONLY || st->fs_rd_prefetch == 0u) {
        return;
    }
    if (st->fs_rd_pre_state != 0u) {
        return;
    }
    if (st->fs_offset >= st->fs_file_size) {
        st->fs_rd_pre_len   = 0u;
        st->fs_rd_pre_crc   = st->fs_crc_state;
        st->fs_rd_pre_off   = st->fs_offset;
        st->fs_rd_pre_state = 2u; /* EOF (skip past-EOF fw_fs_read) */
        return;
    }
    if (!z52_ptp_fs_can_prefetch(st)) {
        return;
    }
    if (st->fs_mount_gen == 0u || z52_fs_mount_gen((char)st->fs_drive) != st->fs_mount_gen) {
        st->fs_rd_pre_state = 3u;
        return;
    }
    /* Pick a slot guaranteed disjoint from the slot currently exposed to USB FETCH */
    uint32_t rstate = __atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE);
    uint32_t next_slot;
    if (rstate == Z52_PTP_REQ_READY && st->resp_bulk_len > 0u) {
        next_slot = st->resp_bulk_slot ^ 1u;
    } else {
        next_slot = st->fs_rd_pre_slot ^ 1u;
    }

    __atomic_store_n(&st->fs_rd_pre_busy, 1u, __ATOMIC_RELEASE);
    uint8_t *buf = ptp_sd_staging_slot(next_slot);
    fw_dcache_clean(buf, Z52_SD_CHUNK_SIZE);
    uint32_t got = 0u;
    int32_t rc = fw_fs_read(st->fs_fd, buf, Z52_SD_CHUNK_SIZE, &got);
    if (rc != 0 || got > Z52_SD_CHUNK_SIZE) {
        st->fs_rd_pre_state = 3u;
        __atomic_store_n(&st->fs_rd_pre_busy, 0u, __ATOMIC_RELEASE);
        return;
    }
    if (got > 0u) {
        fw_dcache_inv(buf, got);
        /* M2: Do NOT commit st->fs_crc_state / st->fs_offset until exec_fs_read consumes chunk */
        st->fs_rd_pre_slot  = next_slot;
        st->fs_rd_pre_len   = got;
        st->fs_rd_pre_crc   = ptp_crc32_update(st->fs_crc_state, buf, got);
        st->fs_rd_pre_off   = st->fs_offset + (uint64_t)got;
        st->fs_rd_pre_state = 1u; /* READY */
    } else {
        st->fs_rd_pre_len   = 0u;
        st->fs_rd_pre_crc   = st->fs_crc_state;
        st->fs_rd_pre_off   = st->fs_offset;
        st->fs_rd_pre_state = 2u; /* EOF */
    }
    __atomic_store_n(&st->fs_rd_pre_busy, 0u, __ATOMIC_RELEASE);
}

int32_t z52_ptp_fs_close_active(z52_ptp_debug_ram_t *st) {
    /* C1: Block new USB async FS_WRITE FILLING and wait for any in-flight 256 KiB memcpy */
    __atomic_store_n(&st->fs_pipe_err, FXP2_ST_ERR_FAULT, __ATOMIC_RELEASE);
    for (uint32_t spin = 0u; spin < 1000000u; spin++) {
        if (__atomic_load_n(&st->fs_pipe_slot_st[0], __ATOMIC_ACQUIRE) != 3u &&
            __atomic_load_n(&st->fs_pipe_slot_st[1], __ATOMIC_ACQUIRE) != 3u) {
            break;
        }
#ifndef Z52_PTP_HOST_TEST
        __asm__ volatile("yield" ::: "memory");
#endif
    }
    int32_t rc = 0;
    if (st->fs_fd >= 0) {
        rc = fw_fs_close(st->fs_fd);
        st->fs_fd = -1;
    }
    st->fs_mode      = 0u;
    st->fs_session   = 0u;
    st->fs_drive     = 0u;
    st->fs_mount_gen = 0u;
    st->fs_offset    = 0ULL;
    st->fs_file_size = 0ULL;
    st->fs_crc_state = 0xFFFFFFFFu;
    ptp_fs_reset_pipeline_state(st);
    return rc;
}

uint32_t z52_ptp_exec_fs_list(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (st->req_len < sizeof(fxp2_fs_list_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_list_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    req.dir_path[FXP2_FS_LIST_PATH_MAX - 1u] = '\0';

    char path[FXP2_FS_LIST_PATH_MAX];
    if (!ptp_fs_norm_and_check_path(req.dir_path, path, 1)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (!ptp_fs_slot_ready(path[0])) {
        return FXP2_ST_ERR_FAULT;
    }

    uint8_t attr_mask = (req.attr_mask == 0u)
                      ? (uint8_t)FXP2_FS_LIST_DEFAULT_ATTR
                      : (uint8_t)(req.attr_mask & 0xFFu);

    st->fs_list_start    = req.start_index;
    st->fs_list_seen     = 0u;
    st->fs_list_returned = 0u;
    st->fs_list_has_more = 0u;

#ifdef Z52_PTP_HOST_TEST
    int32_t erc = z52_ptp_host_fs_enum_dir(path, attr_mask, ptp_fs_list_enum_cb);
#else
    int32_t erc = fw_fs_enum_dir(path, attr_mask, ptp_fs_list_enum_cb);
#endif

    fxp2_fs_list_resp_hdr_t hdr;
    z52_mem_zero(&hdr, sizeof(hdr));
    hdr.total_seen  = st->fs_list_seen;
    hdr.returned    = st->fs_list_returned;
    hdr.has_more    = st->fs_list_has_more;
    hdr.fs_rc       = erc;
    hdr.start_index = req.start_index;

    z52_mem_copy64(st->resp_buf, &hdr, sizeof(hdr));
    *out_len = (uint32_t)sizeof(hdr) + st->fs_list_returned * (uint32_t)sizeof(fxp2_fs_dir_entry_t);
    if (erc != 0 && (uint32_t)erc != 0x80000030u) {
        return FXP2_ST_ERR_FAULT;
    }
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_fs_open(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (st->req_len < sizeof(fxp2_fs_open_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_open_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    req.path[FXP2_FS_LIST_PATH_MAX - 1u] = '\0';
    if (req.mode != FXP2_FS_OPEN_MODE_RDONLY && req.mode != FXP2_FS_OPEN_MODE_REPLACE) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (req.mode == FXP2_FS_OPEN_MODE_REPLACE) {
        if (!ptp_write_is_authorized(st, st->req_session)) {
            return FXP2_ST_ERR_READ_ONLY;
        }
        if (ptp_fs_is_recording()) {
            return FXP2_ST_ERR_DEVICE_FORBID;
        }
    }

    char path[FXP2_FS_LIST_PATH_MAX];
    if (!ptp_fs_norm_and_check_path(req.path, path, 0)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (!ptp_fs_slot_ready(path[0])) {
        return FXP2_ST_ERR_FAULT;
    }

    (void)z52_ptp_fs_close_active(st);

    if (req.mode == FXP2_FS_OPEN_MODE_REPLACE && (req.flags & FXP2_FS_OPEN_FLAG_MKDIRS) != 0u) {
        char dirbuf[FXP2_FS_LIST_PATH_MAX];
        z52_mem_copy64(dirbuf, path, sizeof(dirbuf));
        for (uint32_t i = 3u; dirbuf[i] != '\0'; i++) {
            if (dirbuf[i] == '\\') {
                dirbuf[i] = '\0';
                if (fw_fs_dir_exists(dirbuf) != 0) {
                    (void)fw_fs_mkdir(dirbuf);
                }
                dirbuf[i] = '\\';
            }
        }
    }

    uint64_t fsz = 0ULL;
    if (req.mode == FXP2_FS_OPEN_MODE_RDONLY) {
        uint8_t stat_buf[FW_FS_STAT_BUF_SIZE];
        z52_mem_zero(stat_buf, sizeof(stat_buf));
        if (fw_fs_stat(path, stat_buf) != 0) {
            return FXP2_ST_ERR_FAULT;
        }
        /* M3: Reject opening a directory as a file stream */
        if ((stat_buf[0x20E] & 0x10u) != 0u) {
            return FXP2_ST_ERR_BAD_ARG;
        }
        for (uint32_t b = 0u; b < 8u; b++) {
            fsz |= ((uint64_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + b]) << (b * 8u);
        }
    }

    uint32_t mgen = z52_fs_mount_gen(path[0]);
    if ((mgen & 1u) == 0u) {
        return FXP2_ST_ERR_FAULT;
    }

    uint32_t oflags = (req.mode == FXP2_FS_OPEN_MODE_REPLACE) ? FW_FS_O_REPLACE : FW_FS_O_RDONLY;
    uint32_t oattr  = (req.mode == FXP2_FS_OPEN_MODE_REPLACE) ? FW_FS_ATTR_ARCHIVE : FW_FS_ATTR_NONE;
    int32_t fd = fw_fs_open(path, oflags, oattr);
    if (fd < 0) {
        return FXP2_ST_ERR_FAULT;
    }

    st->fs_fd        = fd;
    st->fs_mode      = req.mode;
    st->fs_session   = st->req_session;
    st->fs_drive     = (uint32_t)(uint8_t)path[0];
    st->fs_mount_gen = mgen;
    st->fs_offset    = 0ULL;
    st->fs_file_size = fsz;
    st->fs_crc_state = 0xFFFFFFFFu;
    ptp_fs_reset_pipeline_state(st);
    if (req.mode == FXP2_FS_OPEN_MODE_RDONLY && (req.flags & FXP2_FS_OPEN_FLAG_PREFETCH) != 0u && fsz > 0ULL) {
        st->fs_rd_prefetch = 1u;
    }

    fxp2_fs_open_resp_t resp;
    resp.fd        = fd;
    resp.max_chunk = Z52_SD_CHUNK_SIZE;
    resp.file_size = fsz;
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_fs_write(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    z52_ptp_fs_drain_pipe_all(st);
    if (__atomic_load_n(&st->fs_pipe_err, __ATOMIC_ACQUIRE) != 0u) {
        return FXP2_ST_ERR_FAULT;
    }
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    if (ptp_fs_is_recording()) {
        return FXP2_ST_ERR_DEVICE_FORBID;
    }
    if (st->fs_fd < 0 || st->fs_mode != FXP2_FS_OPEN_MODE_REPLACE || st->fs_session != st->req_session) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    /* M3: Enforce per-stream drive & mount generation binding (never write across card swap) */
    if (st->fs_mount_gen == 0u || z52_fs_mount_gen((char)st->fs_drive) != st->fs_mount_gen) {
        (void)z52_ptp_fs_close_active(st);
        return FXP2_ST_ERR_FAULT;
    }
    if (st->req_len < sizeof(fxp2_fs_write_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_write_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    if (req.chunk_len != st->req_bulk_len || req.chunk_len > Z52_SD_CHUNK_SIZE) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (req.expected_off != st->fs_offset) {
        return FXP2_ST_ERR_BAD_ARG;
    }

    uint32_t written = 0u;
    if (req.chunk_len > 0u) {
        uint8_t *buf = ptp_sd_staging_slot(0u);
        fw_dcache_clean(buf, req.chunk_len);
        int32_t rc = fw_fs_write(st->fs_fd, buf, req.chunk_len, &written);
        if (rc != 0 || written != req.chunk_len) {
            return FXP2_ST_ERR_FAULT;
        }
        st->fs_crc_state = ptp_crc32_update(st->fs_crc_state, buf, written);
        st->fs_offset += (uint64_t)written;
        st->fs_pipe_queued_off = st->fs_offset;
    }

    fxp2_fs_write_resp_t resp;
    resp.written = written;
    resp.crc32   = ~st->fs_crc_state;
    resp.new_off = st->fs_offset;
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_fs_read(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    st->resp_bulk_len = 0u;
    st->resp_bulk_slot = 0u;
    if (st->fs_fd < 0 || st->fs_mode != FXP2_FS_OPEN_MODE_RDONLY || st->fs_session != st->req_session) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (st->fs_mount_gen == 0u || z52_fs_mount_gen((char)st->fs_drive) != st->fs_mount_gen) {
        (void)z52_ptp_fs_close_active(st);
        return FXP2_ST_ERR_FAULT;
    }
    if (st->req_len < sizeof(fxp2_fs_read_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_read_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    if (req.max_len == 0u || req.max_len > Z52_SD_CHUNK_SIZE) {
        return FXP2_ST_ERR_BAD_ARG;
    }

    if (st->fs_rd_prefetch != 0u) {
        if (req.max_len != Z52_SD_CHUNK_SIZE) {
            return FXP2_ST_ERR_BAD_ARG;
        }
        if (st->fs_rd_pre_state == 0u) {
            z52_ptp_fs_prefetch_one(st);
        }
        if (st->fs_rd_pre_state == 3u) {
            return FXP2_ST_ERR_FAULT;
        }
        fxp2_fs_read_resp_t resp;
        if (st->fs_rd_pre_state == 2u) {
            resp.got     = 0u;
            resp.crc32   = ~st->fs_crc_state;
            resp.new_off = st->fs_offset;
            z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
            *out_len = (uint32_t)sizeof(resp);
            return FXP2_ST_OK;
        }
        /* Zero-copy instant hit: commit prefetched chunk stats strictly on delivery */
        st->fs_crc_state = st->fs_rd_pre_crc;
        st->fs_offset    = st->fs_rd_pre_off;
        uint32_t got_pre = st->fs_rd_pre_len;
        resp.got     = got_pre;
        resp.crc32   = ~st->fs_crc_state;
        resp.new_off = st->fs_offset;
        st->resp_bulk_slot  = st->fs_rd_pre_slot;
        st->resp_bulk_len   = got_pre;
        if (st->fs_offset >= st->fs_file_size || got_pre < Z52_SD_CHUNK_SIZE) {
            st->fs_rd_pre_state = 2u; /* EOF reached; avoid wasteful past-EOF prefetch */
        } else {
            st->fs_rd_pre_state = 0u; /* Allow worker to prefetch next chunk into other slot */
        }
        z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
        *out_len = (uint32_t)sizeof(resp);
        return FXP2_ST_OK;
    }

    uint8_t *buf = ptp_sd_staging_slot(0u);
    fw_dcache_clean(buf, req.max_len);
    uint32_t got = 0u;
    int32_t rc = fw_fs_read(st->fs_fd, buf, req.max_len, &got);
    if (rc != 0 || got > req.max_len) {
        return FXP2_ST_ERR_FAULT;
    }
    if (got > 0u) {
        fw_dcache_inv(buf, got);
        st->fs_crc_state = ptp_crc32_update(st->fs_crc_state, buf, got);
        st->fs_offset += (uint64_t)got;
    }

    fxp2_fs_read_resp_t resp;
    resp.got     = got;
    resp.crc32   = ~st->fs_crc_state;
    resp.new_off = st->fs_offset;
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    st->resp_bulk_slot = 0u;
    st->resp_bulk_len = got;
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_fs_close(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    z52_ptp_fs_drain_pipe_all(st);
    uint32_t pipe_err = __atomic_load_n(&st->fs_pipe_err, __ATOMIC_ACQUIRE);
    if (st->fs_fd < 0 && pipe_err == 0u) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (st->fs_fd >= 0 && st->fs_session != st->req_session) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_close_resp_t resp;
    resp.total_bytes = st->fs_offset;
    resp.crc32       = ~st->fs_crc_state;
    resp.close_rc    = z52_ptp_fs_close_active(st);
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    if (pipe_err != 0u) {
        return pipe_err;
    }
    return (resp.close_rc == 0) ? FXP2_ST_OK : FXP2_ST_ERR_FAULT;
}

uint32_t z52_ptp_exec_fs_crc32(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    /* C1: Never clobber ptp_sd_staging() while an open streaming fd/pipeline owns it */
    z52_ptp_fs_drain_pipe_all(st);
    if (st->fs_fd >= 0) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    st->fs_rd_pre_state = 0u;
    if (st->req_len < sizeof(fxp2_fs_crc32_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_fs_crc32_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    req.path[FXP2_FS_LIST_PATH_MAX - 1u] = '\0';

    char path[FXP2_FS_LIST_PATH_MAX];
    if (!ptp_fs_norm_and_check_path(req.path, path, 0)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (!ptp_fs_slot_ready(path[0])) {
        return FXP2_ST_ERR_FAULT;
    }
    uint32_t mgen = z52_fs_mount_gen(path[0]);

    uint8_t stat_buf[FW_FS_STAT_BUF_SIZE];
    z52_mem_zero(stat_buf, sizeof(stat_buf));
    if (fw_fs_stat(path, stat_buf) != 0) {
        return FXP2_ST_ERR_FAULT;
    }
    if ((stat_buf[0x20E] & 0x10u) != 0u) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    uint64_t fsz = 0ULL;
    for (uint32_t b = 0u; b < 8u; b++) {
        fsz |= ((uint64_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + b]) << (b * 8u);
    }

    int32_t fd = fw_fs_open(path, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
    if (fd < 0) {
        return FXP2_ST_ERR_FAULT;
    }

    uint8_t *buf = ptp_sd_staging();
    uint64_t rem = fsz;
    uint32_t crc = 0xFFFFFFFFu;
    int32_t rc = 0;
    while (rem > 0ULL) {
        /* CRITICAL 1: Poll cancel/session/gate/watchpoint-disarm/card-swap every 256 KiB
         * so a multi-second CRC32 aborts within ~5-15 ms without starving disconnect cleanup. */
        if (__atomic_load_n(&st->cancel_req, __ATOMIC_ACQUIRE) != 0u ||
            st->generation != st->req_gen ||
            ptp_fw_session_id() != st->req_session ||
            !ptp_gate_is_open(st) ||
            __atomic_load_n(&st->wp_disarm_pending, __ATOMIC_ACQUIRE) != 0u ||
            z52_fs_mount_gen(path[0]) != mgen) {
            rc = -2;
            break;
        }
        uint32_t want = (rem > (uint64_t)Z52_SD_CHUNK_SIZE) ? Z52_SD_CHUNK_SIZE : (uint32_t)rem;
        fw_dcache_clean(buf, want);
        uint32_t got = 0u;
        rc = fw_fs_read(fd, buf, want, &got);
        if (rc != 0 || got == 0u || got > want) {
            if (rc == 0) rc = -1;
            break;
        }
        fw_dcache_inv(buf, got);
        crc = ptp_crc32_update(crc, buf, got);
        rem -= (uint64_t)got;
    }
    int32_t close_rc = fw_fs_close(fd);
    if (rc == 0 && close_rc != 0) {
        rc = close_rc;
    }

    fxp2_fs_crc32_resp_t resp;
    resp.file_size = fsz;
    resp.crc32     = ~crc;
    resp.fs_rc     = rc;
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return (rc == 0 && rem == 0ULL) ? FXP2_ST_OK : FXP2_ST_ERR_FAULT;
}

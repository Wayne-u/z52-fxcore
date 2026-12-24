#include "z52_card_cfg.h"
#ifndef Z52_CARD_CFG_HOST_STANDALONE
#include "z52_fs.h"
#include "z52_loader.h"
#endif

static void cfg_zero_bytes(uint8_t *dst, uint32_t n) {
    volatile uint8_t *p = dst;
    for (uint32_t i = 0u; i < n; i++) {
        p[i] = 0u;
    }
}

static void cfg_copy_bytes(uint8_t *dst, const uint8_t *src, uint32_t n) {
    volatile uint8_t *d = dst;
    for (uint32_t i = 0u; i < n; i++) {
        d[i] = src[i];
    }
}

static int cfg_bytes_equal(const uint8_t *a, const uint8_t *b, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        if (a[i] != b[i]) return 0;
    }
    return 1;
}

static uint16_t rd_u16_le(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8u));
}

static uint32_t rd_u32_le(const uint8_t *p) {
    return (uint32_t)p[0]
        | ((uint32_t)p[1] << 8u)
        | ((uint32_t)p[2] << 16u)
        | ((uint32_t)p[3] << 24u);
}

static void wr_u16_le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8u) & 0xFFu);
}

static void wr_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8u) & 0xFFu);
    p[2] = (uint8_t)((v >> 16u) & 0xFFu);
    p[3] = (uint8_t)((v >> 24u) & 0xFFu);
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = (uint32_t)-(int32_t)(crc & 1u);
            crc = (crc >> 1u) ^ (0xEDB88320u & mask);
        }
    }
    return crc;
}

uint32_t z52_card_cfg_crc32(const uint8_t *hdr_body_12, const uint8_t *payload, uint32_t payload_len) {
    uint32_t crc = 0xFFFFFFFFu;
    if (hdr_body_12) {
        crc = crc32_update(crc, hdr_body_12, 12u);
    }
    if (payload && payload_len > 0u) {
        crc = crc32_update(crc, payload, payload_len);
    }
    return ~crc;
}

int z52_card_cfg_seq_is_newer(uint32_t seq_a, uint32_t seq_b) {
    uint32_t diff = seq_a - seq_b;
    return (diff != 0u && diff < 0x80000000u) ? 1 : 0;
}

static int cfg_valid_type_len(uint8_t val_type, uint8_t val_len) {
    if (val_type == Z52_CARD_CFG_TYPE_U8) return val_len == 1u;
    if (val_type == Z52_CARD_CFG_TYPE_U16) return val_len == 2u;
    if (val_type == Z52_CARD_CFG_TYPE_U32) return val_len == 4u;
    if (val_type == Z52_CARD_CFG_TYPE_BYTES) return 1;
    return 0;
}

static int cfg_validate_payload(const uint8_t *payload, uint32_t payload_len) {
    if (payload_len > Z52_CARD_CFG_MAX_PAYLOAD) {
        return 0;
    }
    uint32_t pos = 0u;
    int32_t prev_key = 0; /* Reject key_id == 0 and non-strictly-increasing keys */
    while (pos < payload_len) {
        if (payload_len - pos < Z52_CARD_CFG_TLV_HDR_BYTES) {
            return 0;
        }
        uint16_t key_id = rd_u16_le(payload + pos);
        uint8_t val_type = payload[pos + 2u];
        uint8_t val_len = payload[pos + 3u];
        pos += Z52_CARD_CFG_TLV_HDR_BYTES;
        if (payload_len - pos < (uint32_t)val_len) {
            return 0;
        }
        if ((int32_t)key_id <= prev_key) {
            return 0;
        }
        if (!cfg_valid_type_len(val_type, val_len)) {
            return 0;
        }
        pos += (uint32_t)val_len;
        prev_key = (int32_t)key_id;
    }
    return 1;
}

int z52_card_cfg_decode_copy(
    const uint8_t *raw,
    uint32_t       raw_len,
    uint32_t      *out_seq,
    const uint8_t **out_payload,
    uint32_t      *out_payload_len) {
    if (!raw || raw_len < Z52_CARD_CFG_HDR_BYTES || raw_len > Z52_CARD_CFG_MAX_FILE) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    if (raw[0] != (uint8_t)Z52_CARD_CFG_MAGIC_0 ||
        raw[1] != (uint8_t)Z52_CARD_CFG_MAGIC_1 ||
        raw[2] != (uint8_t)Z52_CARD_CFG_MAGIC_2 ||
        raw[3] != (uint8_t)Z52_CARD_CFG_MAGIC_3) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    uint16_t ver = rd_u16_le(raw + 4u);
    uint32_t seq = rd_u32_le(raw + 8u);
    uint32_t payload_len = rd_u32_le(raw + 12u);
    uint32_t stored_crc = rd_u32_le(raw + 16u);

    if (payload_len > Z52_CARD_CFG_MAX_PAYLOAD ||
        raw_len != Z52_CARD_CFG_HDR_BYTES + payload_len) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    const uint8_t *payload = raw + Z52_CARD_CFG_HDR_BYTES;
    /* MUST verify CRC32 BEFORE checking format_version so torn writes never lock out as unsupported. */
    uint32_t calc_crc = z52_card_cfg_crc32(raw + 4u, payload, payload_len);
    if (calc_crc != stored_crc) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    if (ver == 0u) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    if (ver != Z52_CARD_CFG_FORMAT_VERSION) {
        return Z52_CARD_CFG_COPY_UNSUPPORTED;
    }
    if (!cfg_validate_payload(payload, payload_len)) {
        return Z52_CARD_CFG_COPY_CORRUPT;
    }
    if (out_seq) *out_seq = seq;
    if (out_payload) *out_payload = payload;
    if (out_payload_len) *out_payload_len = payload_len;
    return Z52_CARD_CFG_COPY_VALID;
}

int32_t z52_card_cfg_encode_copy(
    uint32_t       seq,
    const uint8_t *payload,
    uint32_t       payload_len,
    uint8_t       *dst,
    uint32_t       dst_cap,
    uint32_t      *out_len) {
    if (!dst || !out_len || payload_len > Z52_CARD_CFG_MAX_PAYLOAD) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    if (payload_len > 0u && !payload) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    uint32_t total = Z52_CARD_CFG_HDR_BYTES + payload_len;
    if (total > dst_cap) {
        return Z52_CARD_CFG_ERR_NO_SPACE;
    }
    if (payload_len > 0u && !cfg_validate_payload(payload, payload_len)) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    dst[0] = (uint8_t)Z52_CARD_CFG_MAGIC_0;
    dst[1] = (uint8_t)Z52_CARD_CFG_MAGIC_1;
    dst[2] = (uint8_t)Z52_CARD_CFG_MAGIC_2;
    dst[3] = (uint8_t)Z52_CARD_CFG_MAGIC_3;
    wr_u16_le(dst + 4u, (uint16_t)Z52_CARD_CFG_FORMAT_VERSION);
    wr_u16_le(dst + 6u, 0u);
    wr_u32_le(dst + 8u, seq);
    wr_u32_le(dst + 12u, payload_len);
    if (payload_len > 0u) {
        cfg_copy_bytes(dst + Z52_CARD_CFG_HDR_BYTES, payload, payload_len);
    }
    uint32_t crc = z52_card_cfg_crc32(dst + 4u, dst + Z52_CARD_CFG_HDR_BYTES, payload_len);
    wr_u32_le(dst + 16u, crc);
    *out_len = total;
    return Z52_CARD_CFG_OK;
}

/* ---- I/O dispatch helpers (no static fn-ptr struct => guaranteed zero .data.rel.ro) ---- */

static uint32_t io_mount_gen(const z52_card_cfg_io_t *io, char drive) {
    if (io && io->mount_gen) return io->mount_gen(io->user, drive);
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return z52_fs_mount_gen(drive);
#else
    (void)drive;
    return 0u;
#endif
}

static int io_is_recording(const z52_card_cfg_io_t *io) {
    if (io && io->is_recording) return io->is_recording(io->user);
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return z52_fs_is_recording_active();
#else
    return 0;
#endif
}

static int32_t io_ensure_dir(
    const z52_card_cfg_io_t *io, char drive, uint32_t expected_gen, const char *rel_dir) {
    if (io) {
        return io->ensure_dir ? io->ensure_dir(io->user, drive, expected_gen, rel_dir) : 0;
    }
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    if ((expected_gen & 1u) == 0u || z52_fs_mount_gen(drive) != expected_gen) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    (void)z52_fs_mkdir(rel_dir, drive);
    if (z52_fs_mount_gen(drive) != expected_gen) {
        return Z52_FS_ERR_STALE_MOUNT;
    }
    return Z52_FS_OK;
#else
    (void)drive;
    (void)expected_gen;
    (void)rel_dir;
    return 0;
#endif
}

static int32_t io_read_file_gen(
    const z52_card_cfg_io_t *io, char drive, uint32_t expected_gen, const char *rel_path,
    void *dst, uint32_t max_len, uint32_t *out_len) {
    if (io && io->read_file_gen) {
        return io->read_file_gen(io->user, drive, expected_gen, rel_path, dst, max_len, out_len);
    }
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return z52_fs_read_file_gen(drive, expected_gen, rel_path, dst, max_len, out_len);
#else
    (void)drive;
    (void)expected_gen;
    (void)rel_path;
    (void)dst;
    (void)max_len;
    if (out_len) *out_len = 0u;
    return -1;
#endif
}

static int32_t io_write_file_gen(
    const z52_card_cfg_io_t *io, char drive, uint32_t expected_gen, const char *rel_path,
    const void *src, uint32_t len) {
    if (io && io->write_file_gen) {
        return io->write_file_gen(io->user, drive, expected_gen, rel_path, src, len);
    }
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return z52_fs_write_file_gen(drive, expected_gen, rel_path, src, len);
#else
    (void)drive;
    (void)expected_gen;
    (void)rel_path;
    (void)src;
    (void)len;
    return -1;
#endif
}

static int io_has_read(const z52_card_cfg_io_t *io) {
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return (!io || (io->mount_gen && io->read_file_gen)) ? 1 : 0;
#else
    return (io && io->mount_gen && io->read_file_gen) ? 1 : 0;
#endif
}

static int io_has_write(const z52_card_cfg_io_t *io) {
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    return (!io || (io->mount_gen && io->read_file_gen && io->write_file_gen)) ? 1 : 0;
#else
    return (io && io->mount_gen && io->read_file_gen && io->write_file_gen) ? 1 : 0;
#endif
}

static char norm_drive(char d) {
    if (d >= 'a' && d <= 'z') d = (char)(d - ('a' - 'A'));
    if (d == 'A' || d == 'B' || d == 'Q') return d;
    return '\0';
}

static const char *slot_path(uint8_t slot) {
    return (slot == 0u) ? "Z52\\CFG0.BIN" : "Z52\\CFG1.BIN";
}

void z52_card_cfg_init(z52_card_cfg_ctx_t *ctx) {
    if (!ctx) return;
    cfg_zero_bytes((uint8_t *)ctx, (uint32_t)sizeof(*ctx));
    ctx->magic = Z52_CARD_CFG_CTX_MAGIC;
    ctx->status = Z52_CARD_CFG_ST_UNBOUND;
    ctx->active_slot = Z52_CARD_CFG_SLOT_NONE;
}

static void invalidate_stale(z52_card_cfg_ctx_t *ctx) {
    if (ctx->dirty) {
        ctx->stale_drops++;
    }
    ctx->dirty = 0u;
    ctx->allow_overwrite = 0u;
    ctx->status = Z52_CARD_CFG_ST_STALE_MOUNT;
    ctx->last_error = Z52_CARD_CFG_ERR_STALE_MOUNT;
}

int32_t z52_card_cfg_check_session(z52_card_cfg_ctx_t *ctx, const z52_card_cfg_io_t *io) {
    if (!ctx || ctx->magic != Z52_CARD_CFG_CTX_MAGIC || !io_has_read(io)) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    if (ctx->drive == 0u || (ctx->bound_mount_gen & 1u) == 0u) {
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    uint32_t cur_gen = io_mount_gen(io, (char)ctx->drive);
    if ((cur_gen & 1u) == 0u || cur_gen != ctx->bound_mount_gen) {
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_load(
    z52_card_cfg_ctx_t      *ctx,
    char                     drive,
    uint32_t                 expected_gen,
    const z52_card_cfg_io_t *io) {
    if (!ctx || !io_has_read(io)) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    uint32_t prev_loads = (ctx->magic == Z52_CARD_CFG_CTX_MAGIC) ? ctx->load_count : 0u;
    uint32_t prev_commits = (ctx->magic == Z52_CARD_CFG_CTX_MAGIC) ? ctx->commit_count : 0u;
    uint32_t prev_errors = (ctx->magic == Z52_CARD_CFG_CTX_MAGIC) ? ctx->commit_errors : 0u;
    uint32_t prev_drops = (ctx->magic == Z52_CARD_CFG_CTX_MAGIC) ? ctx->stale_drops : 0u;
    if (ctx->magic == Z52_CARD_CFG_CTX_MAGIC && ctx->dirty) {
        prev_drops++;
    }

    z52_card_cfg_init(ctx);
    ctx->load_count = prev_loads;
    ctx->commit_count = prev_commits;
    ctx->commit_errors = prev_errors;
    ctx->stale_drops = prev_drops;

    char drv = norm_drive(drive);
    if (drv == '\0' || (expected_gen & 1u) == 0u) {
        ctx->status = Z52_CARD_CFG_ST_STALE_MOUNT;
        ctx->last_error = Z52_CARD_CFG_ERR_STALE_MOUNT;
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    if (io_mount_gen(io, drv) != expected_gen) {
        ctx->status = Z52_CARD_CFG_ST_STALE_MOUNT;
        ctx->last_error = Z52_CARD_CFG_ERR_STALE_MOUNT;
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }

    ctx->drive = (uint8_t)drv;
    ctx->bound_mount_gen = expected_gen;

    int copy_st[2] = {Z52_CARD_CFG_COPY_MISSING, Z52_CARD_CFG_COPY_MISSING};
    uint32_t copy_seq[2] = {0u, 0u};
    uint32_t copy_plen[2] = {0u, 0u};

    /* Slot 0 -> io_buf; Slot 1 -> verify_buf so both valid payloads remain available until selection. */
    uint8_t *slot_bufs[2] = {ctx->io_buf, ctx->verify_buf};
    const uint8_t *slot_payloads[2] = {(const uint8_t *)0, (const uint8_t *)0};

    for (uint8_t s = 0u; s < 2u; s++) {
        uint32_t got_len = 0u;
        int32_t rc = io_read_file_gen(
            io, drv, expected_gen, slot_path(s),
            slot_bufs[s], Z52_CARD_CFG_MAX_FILE, &got_len);
        if (rc == (-8)) { /* Z52_FS_ERR_STALE_MOUNT */
            invalidate_stale(ctx);
            return Z52_CARD_CFG_ERR_STALE_MOUNT;
        }
        if (rc == (-3)) { /* Z52_FS_ERR_OPEN => file absent */
            copy_st[s] = Z52_CARD_CFG_COPY_MISSING;
            continue;
        }
        if (rc != 0) { /* TOO_LARGE / READ / NOT_MOUNTED / other I/O error => treat copy corrupt */
            copy_st[s] = Z52_CARD_CFG_COPY_CORRUPT;
            continue;
        }
        copy_st[s] = z52_card_cfg_decode_copy(
            slot_bufs[s], got_len, &copy_seq[s], &slot_payloads[s], &copy_plen[s]);
    }

    /* Post-read mount_gen re-check prevents accepting data across a mid-load card swap. */
    if (io_mount_gen(io, drv) != expected_gen) {
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }

    ctx->load_count++;

    if (copy_st[0] == Z52_CARD_CFG_COPY_UNSUPPORTED ||
        copy_st[1] == Z52_CARD_CFG_COPY_UNSUPPORTED) {
        ctx->status = Z52_CARD_CFG_ST_UNSUPPORTED;
        ctx->active_slot = Z52_CARD_CFG_SLOT_NONE;
        ctx->allow_overwrite = 0u;
        ctx->payload_len = 0u;
        ctx->last_error = Z52_CARD_CFG_ERR_LOCKED;
        return Z52_CARD_CFG_OK;
    }

    if (copy_st[0] == Z52_CARD_CFG_COPY_VALID && copy_st[1] == Z52_CARD_CFG_COPY_VALID) {
        uint8_t pick = z52_card_cfg_seq_is_newer(copy_seq[1], copy_seq[0]) ? 1u : 0u;
        ctx->status = Z52_CARD_CFG_ST_OK;
        ctx->active_slot = pick;
        ctx->active_seq = copy_seq[pick];
        ctx->payload_len = copy_plen[pick];
        ctx->allow_overwrite = 1u;
        if (copy_plen[pick] > 0u) {
            cfg_copy_bytes(ctx->payload, slot_payloads[pick], copy_plen[pick]);
        }
        ctx->last_error = Z52_CARD_CFG_OK;
        return Z52_CARD_CFG_OK;
    }

    if (copy_st[0] == Z52_CARD_CFG_COPY_VALID || copy_st[1] == Z52_CARD_CFG_COPY_VALID) {
        uint8_t pick = (copy_st[0] == Z52_CARD_CFG_COPY_VALID) ? 0u : 1u;
        ctx->status = Z52_CARD_CFG_ST_OK_SINGLE_COPY;
        ctx->active_slot = pick;
        ctx->active_seq = copy_seq[pick];
        ctx->payload_len = copy_plen[pick];
        ctx->allow_overwrite = 1u;
        if (copy_plen[pick] > 0u) {
            cfg_copy_bytes(ctx->payload, slot_payloads[pick], copy_plen[pick]);
        }
        ctx->last_error = Z52_CARD_CFG_OK;
        return Z52_CARD_CFG_OK;
    }

    if (copy_st[0] == Z52_CARD_CFG_COPY_MISSING && copy_st[1] == Z52_CARD_CFG_COPY_MISSING) {
        ctx->status = Z52_CARD_CFG_ST_EMPTY;
        ctx->active_slot = Z52_CARD_CFG_SLOT_NONE;
        ctx->active_seq = 0u;
        ctx->payload_len = 0u;
        ctx->allow_overwrite = 1u;
        ctx->last_error = Z52_CARD_CFG_OK;
        return Z52_CARD_CFG_OK;
    }

    ctx->status = Z52_CARD_CFG_ST_ALL_CORRUPT;
    ctx->active_slot = Z52_CARD_CFG_SLOT_NONE;
    ctx->active_seq = 0u;
    ctx->payload_len = 0u;
    ctx->allow_overwrite = 0u;
    ctx->last_error = Z52_CARD_CFG_ERR_LOCKED;
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_load_from_loader(z52_card_cfg_ctx_t *ctx, const z52_card_cfg_io_t *io) {
#ifndef Z52_CARD_CFG_HOST_STANDALONE
    volatile const z52_loader_ram_t *lram =
        (volatile const z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
    if (lram->st.magic == Z52_LOADER_MAGIC) {
        /* Dynamic Loader v3 is active: strictly bind to the activated patch source volume,
         * never fall back to probing arbitrary drives while loaded == 0. */
        if (__atomic_load_n(&lram->st.loaded, __ATOMIC_ACQUIRE) != 0u) {
            char drv = (char)(lram->patch_drive & 0xFFu);
            uint32_t gen = lram->patch_mount_gen;
            return z52_card_cfg_load(ctx, drv, gen, io);
        }
        if (ctx) {
            z52_card_cfg_init(ctx);
            ctx->status = Z52_CARD_CFG_ST_STALE_MOUNT;
            ctx->last_error = Z52_CARD_CFG_ERR_STALE_MOUNT;
        }
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    /* Static build fallback: bind to first online mounted slot without cross-card merge */
    if (io_has_read(io)) {
        static const char k_drives[3] = {'Q', 'A', 'B'};
        for (uint32_t i = 0u; i < 3u; i++) {
            uint32_t g = io_mount_gen(io, k_drives[i]);
            if ((g & 1u) != 0u) {
                return z52_card_cfg_load(ctx, k_drives[i], g, io);
            }
        }
    }
#else
    (void)ctx;
    (void)io;
#endif
    if (ctx) {
        z52_card_cfg_init(ctx);
        ctx->status = Z52_CARD_CFG_ST_STALE_MOUNT;
        ctx->last_error = Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    return Z52_CARD_CFG_ERR_STALE_MOUNT;
}

int32_t z52_card_cfg_commit(z52_card_cfg_ctx_t *ctx, const z52_card_cfg_io_t *io) {
    if (!ctx || ctx->magic != Z52_CARD_CFG_CTX_MAGIC || !io_has_write(io)) {
        return Z52_CARD_CFG_ERR_ARG;
    }

    int32_t sess = z52_card_cfg_check_session(ctx, io);
    if (sess != Z52_CARD_CFG_OK) {
        return sess;
    }

    /* No dirty changes => do NOT create or touch CFG files on card. */
    if (!ctx->dirty) {
        ctx->last_error = Z52_CARD_CFG_OK;
        return Z52_CARD_CFG_OK;
    }

    if (!ctx->allow_overwrite) {
        ctx->commit_errors++;
        ctx->last_error = Z52_CARD_CFG_ERR_LOCKED;
        return Z52_CARD_CFG_ERR_LOCKED;
    }

    if (io_is_recording(io)) {
        /* Pause writes while recording; keep dirty bit for later commit on same mount. */
        ctx->last_error = Z52_CARD_CFG_ERR_RECORDING;
        return Z52_CARD_CFG_ERR_RECORDING;
    }

    uint8_t next_slot = (ctx->active_slot == 0u) ? 1u : 0u;
    uint32_t next_seq = (ctx->active_slot == Z52_CARD_CFG_SLOT_NONE) ? 1u : (ctx->active_seq + 1u);
    uint32_t file_len = 0u;

    int32_t enc_rc = z52_card_cfg_encode_copy(
        next_seq, ctx->payload, ctx->payload_len,
        ctx->io_buf, Z52_CARD_CFG_MAX_FILE, &file_len);
    if (enc_rc != Z52_CARD_CFG_OK) {
        ctx->commit_errors++;
        ctx->last_error = enc_rc;
        return enc_rc;
    }

    {
        int32_t drc = io_ensure_dir(io, (char)ctx->drive, ctx->bound_mount_gen, "Z52");
        if (drc == (-8)) {
            invalidate_stale(ctx);
            return Z52_CARD_CFG_ERR_STALE_MOUNT;
        }
    }

    const char *path = slot_path(next_slot);
    int32_t wrc = io_write_file_gen(
        io, (char)ctx->drive, ctx->bound_mount_gen, path, ctx->io_buf, file_len);
    if (wrc == (-8)) {
        if (io_is_recording(io) && io_mount_gen(io, (char)ctx->drive) == ctx->bound_mount_gen) {
            /* Recording started mid-commit on the same mount: pause write, preserve dirty. */
            ctx->last_error = Z52_CARD_CFG_ERR_RECORDING;
            return Z52_CARD_CFG_ERR_RECORDING;
        }
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    if (wrc != 0) {
        ctx->commit_errors++;
        ctx->last_error = Z52_CARD_CFG_ERR_IO;
        return Z52_CARD_CFG_ERR_IO;
    }

    /* Mandatory readback & full byte + CRC verification on the same (drive, mount_gen). */
    uint32_t rb_len = 0u;
    int32_t rrc = io_read_file_gen(
        io, (char)ctx->drive, ctx->bound_mount_gen, path,
        ctx->verify_buf, Z52_CARD_CFG_MAX_FILE, &rb_len);
    if (rrc == (-8)) {
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }
    if (rrc != 0 || rb_len != file_len || !cfg_bytes_equal(ctx->verify_buf, ctx->io_buf, file_len)) {
        ctx->commit_errors++;
        ctx->last_error = Z52_CARD_CFG_ERR_VERIFY;
        return Z52_CARD_CFG_ERR_VERIFY;
    }
    uint32_t decoded_seq = 0u;
    if (z52_card_cfg_decode_copy(ctx->verify_buf, rb_len, &decoded_seq, (const uint8_t **)0, (uint32_t *)0)
            != Z52_CARD_CFG_COPY_VALID ||
        decoded_seq != next_seq) {
        ctx->commit_errors++;
        ctx->last_error = Z52_CARD_CFG_ERR_VERIFY;
        return Z52_CARD_CFG_ERR_VERIFY;
    }

    if (io_mount_gen(io, (char)ctx->drive) != ctx->bound_mount_gen) {
        invalidate_stale(ctx);
        return Z52_CARD_CFG_ERR_STALE_MOUNT;
    }

    ctx->active_slot = next_slot;
    ctx->active_seq = next_seq;
    ctx->status = Z52_CARD_CFG_ST_OK;
    ctx->dirty = 0u;
    ctx->commit_count++;
    ctx->last_error = Z52_CARD_CFG_OK;
    return Z52_CARD_CFG_OK;
}

/* ---- Typed TLV lookup & sorted in-RAM merge (preserves unknown/disabled keys) ---- */

static int cfg_find_tlv(
    const z52_card_cfg_ctx_t *ctx,
    uint16_t                  key_id,
    uint8_t                  *out_type,
    const uint8_t           **out_val,
    uint8_t                  *out_len) {
    if (!ctx || ctx->magic != Z52_CARD_CFG_CTX_MAGIC || key_id == 0u) {
        return 0;
    }
    uint32_t pos = 0u;
    while (pos + Z52_CARD_CFG_TLV_HDR_BYTES <= ctx->payload_len) {
        uint16_t k = rd_u16_le(ctx->payload + pos);
        uint8_t t = ctx->payload[pos + 2u];
        uint8_t l = ctx->payload[pos + 3u];
        pos += Z52_CARD_CFG_TLV_HDR_BYTES;
        if (pos + (uint32_t)l > ctx->payload_len) {
            return 0;
        }
        if (k == key_id) {
            if (out_type) *out_type = t;
            if (out_val) *out_val = ctx->payload + pos;
            if (out_len) *out_len = l;
            return 1;
        }
        if (k > key_id) {
            return 0;
        }
        pos += (uint32_t)l;
    }
    return 0;
}

static int32_t cfg_upsert_tlv(
    z52_card_cfg_ctx_t *ctx,
    uint16_t            key_id,
    uint8_t             val_type,
    const uint8_t      *val_bytes,
    uint8_t             val_len) {
    if (!ctx || ctx->magic != Z52_CARD_CFG_CTX_MAGIC || key_id == 0u) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    if (val_len > 0u && !val_bytes) {
        return Z52_CARD_CFG_ERR_ARG;
    }
    if (!cfg_valid_type_len(val_type, val_len)) {
        return Z52_CARD_CFG_ERR_TYPE;
    }
    if (!ctx->allow_overwrite) {
        return Z52_CARD_CFG_ERR_LOCKED;
    }

    /* Rebuild sorted payload into ctx->io_buf while preserving all other keys verbatim. */
    uint8_t *dst = ctx->io_buf;
    uint32_t out_pos = 0u;
    uint32_t pos = 0u;
    int inserted = 0;

    while (pos < ctx->payload_len) {
        if (ctx->payload_len - pos < Z52_CARD_CFG_TLV_HDR_BYTES) {
            return Z52_CARD_CFG_ERR_ARG;
        }
        uint16_t k = rd_u16_le(ctx->payload + pos);
        uint8_t l = ctx->payload[pos + 3u];
        uint32_t entry_len = Z52_CARD_CFG_TLV_HDR_BYTES + (uint32_t)l;
        if (pos + entry_len > ctx->payload_len) {
            return Z52_CARD_CFG_ERR_ARG;
        }

        if (!inserted && key_id <= k) {
            uint32_t new_len = Z52_CARD_CFG_TLV_HDR_BYTES + (uint32_t)val_len;
            if (out_pos + new_len > Z52_CARD_CFG_MAX_PAYLOAD) {
                return Z52_CARD_CFG_ERR_NO_SPACE;
            }
            wr_u16_le(dst + out_pos, key_id);
            dst[out_pos + 2u] = val_type;
            dst[out_pos + 3u] = val_len;
            if (val_len > 0u) {
                cfg_copy_bytes(dst + out_pos + Z52_CARD_CFG_TLV_HDR_BYTES, val_bytes, val_len);
            }
            out_pos += new_len;
            inserted = 1;
            if (key_id == k) {
                pos += entry_len; /* replaced existing key */
                continue;
            }
        }

        if (out_pos + entry_len > Z52_CARD_CFG_MAX_PAYLOAD) {
            return Z52_CARD_CFG_ERR_NO_SPACE;
        }
        cfg_copy_bytes(dst + out_pos, ctx->payload + pos, entry_len);
        out_pos += entry_len;
        pos += entry_len;
    }

    if (!inserted) {
        uint32_t new_len = Z52_CARD_CFG_TLV_HDR_BYTES + (uint32_t)val_len;
        if (out_pos + new_len > Z52_CARD_CFG_MAX_PAYLOAD) {
            return Z52_CARD_CFG_ERR_NO_SPACE;
        }
        wr_u16_le(dst + out_pos, key_id);
        dst[out_pos + 2u] = val_type;
        dst[out_pos + 3u] = val_len;
        if (val_len > 0u) {
            cfg_copy_bytes(dst + out_pos + Z52_CARD_CFG_TLV_HDR_BYTES, val_bytes, val_len);
        }
        out_pos += new_len;
    }

    if (out_pos == ctx->payload_len && cfg_bytes_equal(ctx->payload, dst, out_pos)) {
        return Z52_CARD_CFG_OK; /* Value unchanged; do not dirty */
    }
    cfg_copy_bytes(ctx->payload, dst, out_pos);
    ctx->payload_len = out_pos;
    ctx->dirty = 1u;
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_get_u8(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint8_t *out_val) {
    if (!out_val) return Z52_CARD_CFG_ERR_ARG;
    uint8_t t = 0u, l = 0u;
    const uint8_t *p = (const uint8_t *)0;
    if (!cfg_find_tlv(ctx, key_id, &t, &p, &l)) return Z52_CARD_CFG_ERR_NOT_FOUND;
    if (t != Z52_CARD_CFG_TYPE_U8 || l != 1u) return Z52_CARD_CFG_ERR_TYPE;
    *out_val = p[0];
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_get_u16(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint16_t *out_val) {
    if (!out_val) return Z52_CARD_CFG_ERR_ARG;
    uint8_t t = 0u, l = 0u;
    const uint8_t *p = (const uint8_t *)0;
    if (!cfg_find_tlv(ctx, key_id, &t, &p, &l)) return Z52_CARD_CFG_ERR_NOT_FOUND;
    if (t != Z52_CARD_CFG_TYPE_U16 || l != 2u) return Z52_CARD_CFG_ERR_TYPE;
    *out_val = rd_u16_le(p);
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_get_u32(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint32_t *out_val) {
    if (!out_val) return Z52_CARD_CFG_ERR_ARG;
    uint8_t t = 0u, l = 0u;
    const uint8_t *p = (const uint8_t *)0;
    if (!cfg_find_tlv(ctx, key_id, &t, &p, &l)) return Z52_CARD_CFG_ERR_NOT_FOUND;
    if (t != Z52_CARD_CFG_TYPE_U32 || l != 4u) return Z52_CARD_CFG_ERR_TYPE;
    *out_val = rd_u32_le(p);
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_get_bytes(
    const z52_card_cfg_ctx_t *ctx, uint16_t key_id, void *dst, uint32_t cap, uint32_t *out_len) {
    if (!out_len) return Z52_CARD_CFG_ERR_ARG;
    uint8_t t = 0u, l = 0u;
    const uint8_t *p = (const uint8_t *)0;
    if (!cfg_find_tlv(ctx, key_id, &t, &p, &l)) return Z52_CARD_CFG_ERR_NOT_FOUND;
    if (t != Z52_CARD_CFG_TYPE_BYTES) return Z52_CARD_CFG_ERR_TYPE;
    if ((uint32_t)l > cap) return Z52_CARD_CFG_ERR_NO_SPACE;
    if (l > 0u) {
        if (!dst) return Z52_CARD_CFG_ERR_ARG;
        cfg_copy_bytes((uint8_t *)dst, p, l);
    }
    *out_len = (uint32_t)l;
    return Z52_CARD_CFG_OK;
}

int32_t z52_card_cfg_set_u8(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint8_t val) {
    return cfg_upsert_tlv(ctx, key_id, Z52_CARD_CFG_TYPE_U8, &val, 1u);
}

int32_t z52_card_cfg_set_u16(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint16_t val) {
    uint8_t buf[2];
    wr_u16_le(buf, val);
    return cfg_upsert_tlv(ctx, key_id, Z52_CARD_CFG_TYPE_U16, buf, 2u);
}

int32_t z52_card_cfg_set_u32(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint32_t val) {
    uint8_t buf[4];
    wr_u32_le(buf, val);
    return cfg_upsert_tlv(ctx, key_id, Z52_CARD_CFG_TYPE_U32, buf, 4u);
}

int32_t z52_card_cfg_set_bytes(
    z52_card_cfg_ctx_t *ctx, uint16_t key_id, const void *src, uint32_t len) {
    if (len > 255u) return Z52_CARD_CFG_ERR_ARG;
    return cfg_upsert_tlv(ctx, key_id, Z52_CARD_CFG_TYPE_BYTES, (const uint8_t *)src, (uint8_t)len);
}

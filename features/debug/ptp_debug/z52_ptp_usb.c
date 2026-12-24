/*
 * Nikon Z5 II (C1.20) `--profile debug` FXP2 USB/PTP Opcode Callbacks (0x95E0..0x95E3)
 * and Loader Debug-Only Hook Entry Points (Slots 64..67).
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm). USB callbacks ONLY validate, enqueue,
 * and reply; heavy execution always runs on the independent background RTOS task.
 */
#include "z52_ptp_internal.h"

static inline uint32_t ptp_cmd_param(const void *cmd, uint32_t idx) {
    const uint8_t *p = (const uint8_t *)cmd;
    uint32_t off = 12u + idx * 4u;
    return (uint32_t)p[off]
         | ((uint32_t)p[off + 1u] << 8)
         | ((uint32_t)p[off + 2u] << 16)
         | ((uint32_t)p[off + 3u] << 24);
}

/* ---- USB/PTP Descriptor Callbacks (Lightweight: Enqueue / Reply ONLY) ---- */
static uint32_t ptp_cb_preflight_ok(void *ctx, void *cmd) {
    (void)ctx;
    (void)cmd;
    return 1u;
}

static uint32_t ptp_cb_out_buffer(void *ctx, void *cmd, void **out_buf, uint32_t *out_cap) {
    (void)ctx;
    (void)cmd;
    *out_buf = fw_ptp_payload();
    *out_cap = fw_ptp_capacity();
    return 1u;
}

static uint32_t ptp_cb_hello_exec(void *ctx, void *cmd) {
    (void)ctx;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (!ptp_gate_is_open(st)) {
        st->gate_reject_cnt++;
        fw_ptp_response(cmd, FW_PTP_RC_OP_NOT_SUPPORTED, 0u, NULL, 0u);
        return 1u;
    }
    st->hello_cnt++;

    uint32_t cur_sid = ptp_fw_session_id();
    if (cur_sid != st->session_id) {
        z52_ptp_on_session_change(st, cur_sid);
    }

    volatile z52_loader_state_t *lst = z52_loader_state();
    fxp2_hello_t hello;
    z52_mem_zero(&hello, sizeof(hello));
    hello.magic = FXP2_MAGIC;
    hello.proto_ver = FXP2_PROTO_VERSION;
    hello.flags = FXP2_HELLO_FLAG_GATE_ACTIVE
                | (z52_rtos_task_is_running(&st->task) ? FXP2_HELLO_FLAG_TASK_RUNNING : 0u)
                | (ptp_write_is_authorized(st, cur_sid) ? FXP2_HELLO_FLAG_WRITE_UNLOCKED : 0u);
    hello.session_id = cur_sid;
    hello.generation = st->generation;
    hello.max_req_bytes = FXP2_MAX_REQ_BODY;
    hello.max_resp_bytes = FXP2_MAX_RESP_BODY;
    hello.loader_id = lst->loader_id;
    hello.task_ticks = st->task_ticks;
    hello.caps = FXP2_CAP_IDENTITY | FXP2_CAP_STATUS | FXP2_CAP_SYSREGS
               | FXP2_CAP_TRANSLATE | FXP2_CAP_MEM_READ | FXP2_CAP_MEM_WRITE
               | FXP2_CAP_NATIVE_CALL | FXP2_CAP_CRASH_DUMP | FXP2_CAP_LOG_STREAM
               | FXP2_CAP_WATCHPOINT | FXP2_CAP_FS_LIST | FXP2_CAP_FS_STREAM
               | FXP2_CAP_HW_BREAKPOINT | FXP2_CAP_FS_PIPELINE
               | __atomic_load_n(&st->ext_caps, __ATOMIC_ACQUIRE);

    void *buf = fw_ptp_payload();
    z52_mem_copy64(buf, &hello, sizeof(hello));
    uint32_t ok = fw_ptp_send(cmd, buf, (uint32_t)sizeof(hello), FW_PTP_SEND_TIMEOUT_MS);
    if (ok & 1u) {
        fw_ptp_response(cmd, FW_PTP_RC_OK, 0u, NULL, 0u);
    } else {
        fw_ptp_response(cmd, FW_PTP_RC_INCOMPLETE_TRANSFER, 0u, NULL, 1u);
    }
    return ok & 1u;
}

static uint32_t ptp_cb_submit_exec(void *ctx, void *cmd) {
    (void)ctx;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (!ptp_gate_is_open(st)) {
        st->gate_reject_cnt++;
        fw_ptp_response(cmd, FW_PTP_RC_OP_NOT_SUPPORTED, 0u, NULL, 0u);
        return 1u;
    }
    st->submit_cnt++;

    const uint32_t *inc = fw_ptp_incoming();
    uint32_t total_len = inc ? inc[0] : 0u;
    if (total_len < 12u + (uint32_t)sizeof(fxp2_req_hdr_t)) {
        fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
        return 1u;
    }
    uint32_t payload_len = total_len - 12u;
    const uint8_t *payload = (const uint8_t *)fw_ptp_payload();
    fxp2_req_hdr_t hdr;
    z52_mem_copy64(&hdr, payload, sizeof(hdr));

    uint32_t cur_sid = ptp_fw_session_id();
    int is_bulk_write = (hdr.cmd == FXP2_CMD_FS_WRITE);
    uint32_t max_body = is_bulk_write
                      ? ((uint32_t)sizeof(fxp2_fs_write_req_t) + Z52_SD_CHUNK_SIZE)
                      : FXP2_MAX_REQ_BODY;
    if (hdr.magic != FXP2_MAGIC ||
        hdr.request_id == 0u ||
        hdr.session_id != cur_sid ||
        hdr.generation != st->generation ||
        hdr.body_len > max_body ||
        (uint32_t)sizeof(fxp2_req_hdr_t) + hdr.body_len > fw_ptp_capacity() ||
        payload_len != (uint32_t)sizeof(fxp2_req_hdr_t) + hdr.body_len) {
        fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
        return 1u;
    }
    if (is_bulk_write && hdr.body_len < (uint32_t)sizeof(fxp2_fs_write_req_t)) {
        fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
        return 1u;
    }
    if (z52_ptp_tombstone_seen(st, hdr.request_id)) {
        fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
        return 1u;
    }

    /* Opt 3: Pipelined async FS_WRITE fast path (2x256 KiB SPSC ping-pong, no FETCH needed).
     * Allows USB to receive chunk N+1 into slot^1 while worker writes chunk N to SD card.
     * C1: Gate on req_state == IDLE and use 4-state CAS (0=FREE -> 3=FILLING -> 1=QUEUED)
     * so concurrent FS_CLOSE/FS_OPEN/FS_CRC32/session-change can never race with staging DMA. */
    if (is_bulk_write && (hdr.flags & FXP2_FS_WRITE_FLAG_ASYNC) != 0u) {
        if (__atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE) != Z52_PTP_REQ_IDLE) {
            fw_ptp_response(cmd, FW_PTP_RC_DEVICE_BUSY, 0u, NULL, 0u);
            return 1u;
        }
        uint32_t hdr_sz = (uint32_t)sizeof(fxp2_fs_write_req_t);
        uint32_t bulk_sz = hdr.body_len - hdr_sz;
        fxp2_fs_write_req_t wreq;
        z52_mem_copy64(&wreq, payload + sizeof(fxp2_req_hdr_t), hdr_sz);
        if (__atomic_load_n(&st->fs_pipe_err, __ATOMIC_ACQUIRE) != 0u ||
            __atomic_load_n(&st->fs_close_pending, __ATOMIC_ACQUIRE) != 0u ||
            !ptp_write_is_authorized(st, cur_sid) ||
            z52_ptp_fs_is_recording() ||
            st->fs_fd < 0 ||
            st->fs_mode != FXP2_FS_OPEN_MODE_REPLACE ||
            st->fs_session != cur_sid ||
            st->fs_mount_gen == 0u ||
            z52_fs_mount_gen((char)st->fs_drive) != st->fs_mount_gen ||
            wreq.chunk_len != bulk_sz ||
            bulk_sz > Z52_SD_CHUNK_SIZE ||
            wreq.expected_off != st->fs_pipe_queued_off) {
            fw_ptp_response(cmd, FW_PTP_RC_GENERAL_ERROR, 0u, NULL, 0u);
            return 1u;
        }
        uint32_t slot = st->fs_pipe_prod & 1u;
        uint32_t free_st = 0u;
        if (!__atomic_compare_exchange_n(
                &st->fs_pipe_slot_st[slot], &free_st, 3u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            (void)z52_rtos_signal(z52_rtos_task_id(&st->task));
            fw_ptp_response(cmd, FW_PTP_RC_DEVICE_BUSY, 0u, NULL, 0u);
            return 1u;
        }
        /* Re-validate after claiming FILLING (3) to close SMP TOCTOU with close_active/session-change */
        if (__atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE) != Z52_PTP_REQ_IDLE ||
            __atomic_load_n(&st->fs_pipe_err, __ATOMIC_ACQUIRE) != 0u ||
            __atomic_load_n(&st->fs_close_pending, __ATOMIC_ACQUIRE) != 0u ||
            st->fs_fd < 0 ||
            st->fs_mode != FXP2_FS_OPEN_MODE_REPLACE ||
            st->fs_session != cur_sid) {
            __atomic_store_n(&st->fs_pipe_slot_st[slot], 0u, __ATOMIC_RELEASE);
            fw_ptp_response(cmd, FW_PTP_RC_GENERAL_ERROR, 0u, NULL, 0u);
            return 1u;
        }
        if (bulk_sz > 0u) {
            z52_mem_copy64(ptp_sd_staging_slot(slot), payload + sizeof(fxp2_req_hdr_t) + hdr_sz, bulk_sz);
        }
        st->fs_pipe_slot_len[slot] = bulk_sz;
        st->fs_pipe_slot_off[slot] = wreq.expected_off;
        st->fs_pipe_queued_off    += (uint64_t)bulk_sz;
        st->fs_pipe_prod++;
        __atomic_store_n(&st->fs_pipe_slot_st[slot], 1u, __ATOMIC_RELEASE);
        z52_ptp_tombstone_record(st, hdr.request_id);
        (void)z52_rtos_signal(z52_rtos_task_id(&st->task));
        uint32_t rparams[1] = { hdr.request_id };
        fw_ptp_response(cmd, FW_PTP_RC_OK, 1u, rparams, 0u);
        return 1u;
    }

    if (__atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE) != Z52_PTP_REQ_IDLE) {
        fw_ptp_response(cmd, FW_PTP_RC_DEVICE_BUSY, 0u, NULL, 0u);
        return 1u;
    }
    /* C1: Never overwrite ptp_sd_staging_slot(0) while async write slots or read prefetch DMA is active */
    if (is_bulk_write &&
        (__atomic_load_n(&st->fs_pipe_slot_st[0], __ATOMIC_ACQUIRE) != 0u ||
         __atomic_load_n(&st->fs_pipe_slot_st[1], __ATOMIC_ACQUIRE) != 0u ||
         __atomic_load_n(&st->fs_rd_pre_busy, __ATOMIC_ACQUIRE) != 0u)) {
        (void)z52_rtos_signal(z52_rtos_task_id(&st->task));
        fw_ptp_response(cmd, FW_PTP_RC_DEVICE_BUSY, 0u, NULL, 0u);
        return 1u;
    }

    st->req_id = hdr.request_id;
    st->req_session = hdr.session_id;
    st->req_gen = hdr.generation;
    st->req_cmd = hdr.cmd;
    st->req_flags = hdr.flags;
    if (is_bulk_write) {
        uint32_t hdr_sz = (uint32_t)sizeof(fxp2_fs_write_req_t);
        uint32_t bulk_sz = hdr.body_len - hdr_sz;
        st->req_len = hdr_sz;
        st->req_bulk_len = bulk_sz;
        z52_mem_copy64(st->req_buf, payload + sizeof(fxp2_req_hdr_t), hdr_sz);
        if (bulk_sz > 0u) {
            z52_mem_copy64(ptp_sd_staging_slot(0u), payload + sizeof(fxp2_req_hdr_t) + hdr_sz, bulk_sz);
        }
    } else {
        st->req_len = hdr.body_len;
        st->req_bulk_len = 0u;
        if (hdr.body_len > 0u) {
            z52_mem_copy64(st->req_buf, payload + sizeof(fxp2_req_hdr_t), hdr.body_len);
        }
    }
    __atomic_store_n(&st->req_state, Z52_PTP_REQ_PENDING, __ATOMIC_RELEASE);
    (void)z52_rtos_signal(z52_rtos_task_id(&st->task));

    uint32_t rparams[1] = { hdr.request_id };
    fw_ptp_response(cmd, FW_PTP_RC_OK, 1u, rparams, 0u);
    return 1u;
}

static uint32_t ptp_cb_fetch_exec(void *ctx, void *cmd) {
    (void)ctx;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (!ptp_gate_is_open(st)) {
        st->gate_reject_cnt++;
        fw_ptp_response(cmd, FW_PTP_RC_OP_NOT_SUPPORTED, 0u, NULL, 0u);
        return 1u;
    }
    st->fetch_cnt++;

    uint32_t want_id = ptp_cmd_param(cmd, 0u);
    uint32_t rstate = __atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE);
    if (rstate == Z52_PTP_REQ_PENDING || rstate == Z52_PTP_REQ_RUNNING) {
        fw_ptp_response(cmd, FW_PTP_RC_DEVICE_BUSY, 0u, NULL, 0u);
        return 1u;
    }
    if (rstate != Z52_PTP_REQ_READY || (want_id != 0u && want_id != st->resp_id)) {
        fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
        return 1u;
    }

    uint32_t bulk_len = st->resp_bulk_len;
    uint32_t bulk_slot = st->resp_bulk_slot;
    if (bulk_len > Z52_SD_CHUNK_SIZE ||
        (uint32_t)sizeof(fxp2_resp_hdr_t) + st->resp_len + bulk_len > fw_ptp_capacity()) {
        /* M4: Never silently truncate bulk payload while claiming FXP2_ST_OK */
        st->resp_bulk_len = 0u;
        __atomic_store_n(&st->req_state, Z52_PTP_REQ_IDLE, __ATOMIC_RELEASE);
        fw_ptp_response(cmd, FW_PTP_RC_GENERAL_ERROR, 0u, NULL, 0u);
        return 1u;
    }

    fxp2_resp_hdr_t rhdr;
    rhdr.magic = FXP2_MAGIC;
    rhdr.request_id = st->resp_id;
    rhdr.session_id = st->resp_session;
    rhdr.generation = st->resp_gen;
    rhdr.status = st->resp_status;
    rhdr.body_len = st->resp_len + bulk_len;

    uint8_t *buf = (uint8_t *)fw_ptp_payload();
    z52_mem_copy64(buf, &rhdr, sizeof(rhdr));
    if (st->resp_len > 0u) {
        z52_mem_copy64(buf + sizeof(rhdr), st->resp_buf, st->resp_len);
    }
    if (bulk_len > 0u) {
        z52_mem_copy64(buf + sizeof(rhdr) + st->resp_len, ptp_sd_staging_slot(bulk_slot), bulk_len);
    }
    uint32_t total = (uint32_t)sizeof(rhdr) + rhdr.body_len;
    uint32_t ok = fw_ptp_send(cmd, buf, total, FW_PTP_SEND_TIMEOUT_MS);
    if (ok & 1u) {
        z52_ptp_tombstone_record(st, rhdr.request_id);
        st->resp_bulk_len = 0u;
        __atomic_store_n(&st->req_state, Z52_PTP_REQ_IDLE, __ATOMIC_RELEASE);
        if (st->fs_rd_prefetch != 0u) {
            (void)z52_rtos_signal(z52_rtos_task_id(&st->task));
        }
        uint32_t rparams[2] = { rhdr.status, rhdr.body_len };
        fw_ptp_response(cmd, FW_PTP_RC_OK, 2u, rparams, 0u);
    } else {
        fw_ptp_response(cmd, FW_PTP_RC_INCOMPLETE_TRANSFER, 0u, NULL, 1u);
    }
    return ok & 1u;
}

static uint32_t ptp_cb_control_exec(void *ctx, void *cmd) {
    (void)ctx;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (!ptp_gate_is_open(st)) {
        st->gate_reject_cnt++;
        fw_ptp_response(cmd, FW_PTP_RC_OP_NOT_SUPPORTED, 0u, NULL, 0u);
        return 1u;
    }
    st->ctrl_cnt++;

    uint32_t op = ptp_cmd_param(cmd, 0u);
    uint32_t arg0 = ptp_cmd_param(cmd, 1u);
    uint32_t cur_sid = ptp_fw_session_id();
    if (cur_sid != st->session_id) {
        z52_ptp_on_session_change(st, cur_sid);
    }

    if (op == FXP2_CTRL_UNLOCK_WRITE) {
        if (arg0 != FXP2_UNLOCK_MAGIC || cur_sid == 0u) {
            fw_ptp_response(cmd, FW_PTP_RC_INVALID_PARAM, 0u, NULL, 0u);
            return 1u;
        }
        __atomic_store_n(&st->write_unlock_session, cur_sid, __ATOMIC_RELEASE);
        __atomic_store_n(&st->write_unlocked, 1u, __ATOMIC_RELEASE);
    } else if (op == FXP2_CTRL_LOCK_WRITE) {
        __atomic_store_n(&st->write_unlocked, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&st->write_unlock_session, 0u, __ATOMIC_RELEASE);
    } else if (op == FXP2_CTRL_CANCEL) {
        uint32_t next_gen = st->generation + 1u;
        if (next_gen == 0u) next_gen = 1u;
        st->generation = next_gen;
        z52_ptp_cancel_mailbox_safe(st);
        (void)z52_rtos_signal(z52_rtos_task_id(&st->task));
    } else {
        fw_ptp_response(cmd, FW_PTP_RC_PARAM_NOT_SUPPORTED, 0u, NULL, 0u);
        return 1u;
    }

    uint32_t rparams[3] = {
        ptp_write_is_authorized(st, cur_sid) ? 1u : 0u,
        st->generation,
        st->task_ticks,
    };
    fw_ptp_response(cmd, FW_PTP_RC_OK, 3u, rparams, 0u);
    return 1u;
}

/* Pure-RO 64-byte PTP descriptors for 0x95E0..0x95E3 (ALWAYS valid once WL.PATCH is loaded) */
static const fw_ptp_desc_t k_ptp_descs[4] = {
    {
        .opcode       = FXP2_OP_HELLO,
        .direction    = FW_PTP_DESC_DIR_IN,
        .allow_nosess = 0u,
        .buffer_fn    = NULL,
        .preflight_fn = ptp_cb_preflight_ok,
        .execute_fn   = ptp_cb_hello_exec,
        .cleanup_fn   = NULL,
    },
    {
        .opcode       = FXP2_OP_SUBMIT,
        .direction    = FW_PTP_DESC_DIR_OUT,
        .allow_nosess = 0u,
        .buffer_fn    = ptp_cb_out_buffer,
        .preflight_fn = ptp_cb_preflight_ok,
        .execute_fn   = ptp_cb_submit_exec,
        .cleanup_fn   = NULL,
    },
    {
        .opcode       = FXP2_OP_FETCH,
        .direction    = FW_PTP_DESC_DIR_IN,
        .allow_nosess = 0u,
        .buffer_fn    = NULL,
        .preflight_fn = ptp_cb_preflight_ok,
        .execute_fn   = ptp_cb_fetch_exec,
        .cleanup_fn   = NULL,
    },
    {
        .opcode       = FXP2_OP_CONTROL,
        .direction    = FW_PTP_DESC_DIR_NONE,
        .allow_nosess = 0u,
        .buffer_fn    = NULL,
        .preflight_fn = ptp_cb_preflight_ok,
        .execute_fn   = ptp_cb_control_exec,
        .cleanup_fn   = NULL,
    },
};

/* ---- Loader Debug-Only Hook Entry Points (Slots 64..67) ---- */
void z52_ptp_lookup_before(uint64_t *regs) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) return;
    uint32_t op = (uint32_t)regs[0];
    if (op >= FXP2_OP_HELLO && op <= FXP2_OP_CONTROL) {
        st->last_lookup_op = op;
    } else {
        st->last_lookup_op = 0u;
    }
}

void z52_ptp_lookup_after(uint64_t *regs) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) return;
    uint32_t op = st->last_lookup_op;
    st->last_lookup_op = 0u;
    if (regs[0] == 0ULL && op >= FXP2_OP_HELLO && op <= FXP2_OP_CONTROL) {
        /* ALWAYS return stable .rodata descriptor (prevents preflight->execute NULL race). */
        const fw_ptp_desc_t *desc = &k_ptp_descs[op - FXP2_OP_HELLO];
        regs[0] = (uint64_t)(uintptr_t)desc;
        *(volatile uint64_t *)(uintptr_t)FW_PTP_LAST_DESC_VA = regs[0];
    }
}

void z52_ptp_session_open_after(uint64_t *regs) {
    (void)regs;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) return;
    z52_ptp_on_session_change(st, ptp_fw_session_id());
}

void z52_ptp_session_clear_after(uint64_t *regs) {
    (void)regs;
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) return;
    z52_ptp_on_session_change(st, 0u);
}

void z52_ptp_operations_before(uint64_t *regs) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) return;
    if (!ptp_gate_is_open(st)) {
        return; /* 100% stock 130 operations when WL.DBG is absent */
    }
    const uint32_t *stock_tbl = (const uint32_t *)(uintptr_t)regs[2];
    if (!stock_tbl) return;
    uint32_t count = stock_tbl[0];
    if (count > 250u) return;

    uint32_t *dst = st->ops_buf;
    uint16_t *dst_ops = (uint16_t *)(dst + 1);
    const uint16_t *src_ops = (const uint16_t *)(stock_tbl + 1);

    uint32_t out_cnt = count;
    int has_fxp2 = 0;
    for (uint32_t i = 0u; i < count; i++) {
        dst_ops[i] = src_ops[i];
        if (src_ops[i] == FXP2_OP_HELLO) {
            has_fxp2 = 1;
        }
    }
    if (!has_fxp2 && out_cnt + 4u <= 284u) {
        dst_ops[out_cnt++] = FXP2_OP_HELLO;
        dst_ops[out_cnt++] = FXP2_OP_SUBMIT;
        dst_ops[out_cnt++] = FXP2_OP_FETCH;
        dst_ops[out_cnt++] = FXP2_OP_CONTROL;
    }
    dst[0] = out_cnt;
    regs[2] = (uint64_t)(uintptr_t)dst;
}

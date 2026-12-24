/*
 * Nikon Z5 II (C1.20) `--profile debug` FXP2 USB/PTP Debug Channel & Safe EL1 Monitor.
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm). All mutable state (<= 16 KiB,
 * including the 8 KiB background RTOS task stack) lives in Z52_RAM_PTP_DEBUG_VA.
 *
 * Threading model:
 *   - USB/PTP callbacks (z52_ptp_usb.c, Slots 64..67) ONLY validate, enqueue, and reply.
 *   - An independent low-priority RTOS task (created via fw_cre_tsk/fw_sta_tsk
 *     during z52_ptp_debug_init) runs `z52_ptp_poll()` + `fw_tslp_tsk(2)` so the
 *     debug channel stays online in LiveView, Menu, Playback, and USB states
 *     without depending on periodic_tick.
 */
#include "z52_ptp_internal.h"

/* ---- WL.DBG Gate Check (bound to patch_drive + patch_mount_gen) ---- */
static void ptp_refresh_gate(z52_ptp_debug_ram_t *st) {
    volatile z52_loader_ram_t *lram = (volatile z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
    char drv = (char)(lram->patch_drive & 0xFFu);
    uint32_t locked_gen = lram->patch_mount_gen;
    uint32_t active = 0u;

    if (drv != 0 && (locked_gen & 1u) != 0u) {
        uint32_t cur_gen = z52_fs_mount_gen(drv);
        int mount_ok = 0;
        if (drv == 'Q') {
            /* QSD2 VFS generation advances when host stages Z52\WL.DBG at runtime */
            mount_ok = ((cur_gen & 1u) != 0u);
        } else if (drv == 'A' || drv == 'B') {
            /* Physical SD card: strictly locked to exact odd mount generation */
            mount_ok = (cur_gen == locked_gen);
        }
        if (mount_ok) {
#ifndef Z52_PTP_HOST_TEST
            /* M6: Avoid SD IPC polling during active movie recording; preserve last gate state */
            if (*(const volatile uint32_t *)(uintptr_t)FW_MOVIE_REC_STATE_VA >= 2u) {
                active = __atomic_load_n(&st->dbg_gate_active, __ATOMIC_ACQUIRE);
            } else
#endif
            if (z52_fs_exists_on_drive(drv, "Z52\\WL.DBG")) {
                active = 1u;
            }
        }
    }

    uint32_t was_active = __atomic_load_n(&st->dbg_gate_active, __ATOMIC_ACQUIRE);
    st->dbg_gate_drive = (uint32_t)(uint8_t)drv;
    st->dbg_gate_mount_gen = locked_gen;
    if (active == 0u) {
        __atomic_store_n(&st->write_unlocked, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&st->write_unlock_session, 0u, __ATOMIC_RELEASE);
        if (st->fs_fd >= 0) {
            __atomic_store_n(&st->fs_close_pending, 1u, __ATOMIC_RELEASE);
        }
        if (was_active != 0u ||
            __atomic_load_n(&ptp_bb()->wp_ctrl.active_mask, __ATOMIC_ACQUIRE) != 0u) {
            z52_ptp_wp_request_disarm(st);
        }
    }
    __atomic_store_n(&st->dbg_gate_active, active, __ATOMIC_RELEASE);
}

/* CRITICAL 1: Never force RUNNING -> IDLE from USB callback (would race with SD DMA
 * on ptp_sd_staging()); only CAS PENDING/READY -> IDLE and signal cancel_req for RUNNING. */
void z52_ptp_cancel_mailbox_safe(z52_ptp_debug_ram_t *st) {
    __atomic_store_n(&st->cancel_req, 1u, __ATOMIC_RELEASE);
    uint32_t cur = __atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE);
    if (cur == Z52_PTP_REQ_PENDING || cur == Z52_PTP_REQ_READY) {
        (void)__atomic_compare_exchange_n(
            &st->req_state, &cur, Z52_PTP_REQ_IDLE, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
    }
}

void z52_ptp_on_session_change(z52_ptp_debug_ram_t *st, uint32_t new_sid) {
    st->session_id = new_sid;
    uint32_t next_gen = st->generation + 1u;
    if (next_gen == 0u) next_gen = 1u;
    st->generation = next_gen;
    __atomic_store_n(&st->write_unlocked, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->write_unlock_session, 0u, __ATOMIC_RELEASE);
    z52_ptp_cancel_mailbox_safe(st);
    for (uint32_t i = 0u; i < Z52_PTP_TOMBSTONE_COUNT; i++) {
        st->tombstones[i] = 0u;
    }
    st->tombstone_pos = 0u;
    /* C2: Auto-disarm all hardware watchpoints & close any open SD stream on session change */
    z52_ptp_wp_request_disarm(st);
    __atomic_store_n(&st->fs_close_pending, 1u, __ATOMIC_RELEASE);
    ptp_wake_worker(st);
    z52_ptp_ext_session_fn_t sess_fn = __atomic_load_n(&st->ext_sess_fn, __ATOMIC_ACQUIRE);
    if (sess_fn) {
        sess_fn(new_sid);
    }
}

void z52_ptp_register_ext(
    z52_ptp_ext_cmd_fn_t cmd_fn,
    z52_ptp_ext_session_fn_t sess_fn,
    uint32_t extra_caps) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) {
        return;
    }
    __atomic_store_n(&st->ext_cmd_fn, cmd_fn, __ATOMIC_RELEASE);
    __atomic_store_n(&st->ext_sess_fn, sess_fn, __ATOMIC_RELEASE);
    __atomic_store_n(&st->ext_caps, extra_caps, __ATOMIC_RELEASE);
}

int z52_ptp_tombstone_seen(const z52_ptp_debug_ram_t *st, uint32_t req_id) {
    for (uint32_t i = 0u; i < Z52_PTP_TOMBSTONE_COUNT; i++) {
        if (st->tombstones[i] == req_id) {
            return 1;
        }
    }
    return 0;
}

void z52_ptp_tombstone_record(z52_ptp_debug_ram_t *st, uint32_t req_id) {
    uint32_t pos = st->tombstone_pos % Z52_PTP_TOMBSTONE_COUNT;
    st->tombstones[pos] = req_id;
    st->tombstone_pos = (pos + 1u) % Z52_PTP_TOMBSTONE_COUNT;
}

/* ---- Core Identity / Status / Log Command Handlers ---- */
static uint32_t ptp_exec_identity(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    volatile z52_loader_state_t *lst = z52_loader_state();
    fxp2_identity_resp_t resp;
    ptp_memzero(&resp, sizeof(resp));
    resp.magic = FXP2_MAGIC;
    resp.abi_version = lst->abi_version;
    resp.loader_id = lst->loader_id;
    resp.profile = lst->profile;
    resp.feature_mask = lst->feature_mask;
    resp.task_id = (uint32_t)st->task_id;
    resp.task_ticks = st->task_ticks;
#ifdef Z52_PTP_HOST_TEST
    resp.max_tskid = 513u;
#else
    resp.max_tskid = *(const volatile uint32_t *)(uintptr_t)FW_RTOS_MAX_TSKID_VA;
#endif
    resp.tcb_table_va = FW_RTOS_TCB_PTR_TABLE_VA;
    resp.state_ram_va = Z52_STATE_RAM_VA;
    const char tag[9] = "z52_c120";
    ptp_memcpy(resp.target, tag, 9u);
    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

static uint32_t ptp_exec_status(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    volatile z52_loader_state_t *lst = z52_loader_state();
    fxp2_status_resp_t resp;
    ptp_memzero(&resp, sizeof(resp));
    resp.session_id = ptp_fw_session_id();
    resp.generation = st->generation;
    resp.write_unlocked = st->write_unlocked;
    resp.dbg_gate_active = st->dbg_gate_active;
    resp.task_ticks = st->task_ticks;
    resp.req_state = st->req_state;
    resp.hello_cnt = st->hello_cnt;
    resp.submit_cnt = st->submit_cnt;
    resp.fetch_cnt = st->fetch_cnt;
    resp.ctrl_cnt = st->ctrl_cnt;
    resp.exec_cnt = st->exec_cnt;
    resp.err_cnt = st->err_cnt;
    resp.gate_reject_cnt = st->gate_reject_cnt;
#ifdef Z52_PTP_HOST_TEST
    resp.shoot_mode = 0u;
    resp.disp_va_state = 1u;
#else
    resp.shoot_mode = *(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    resp.disp_va_state = *(const volatile uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
#endif
    resp.loader_loaded = lst->loaded;
    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

static uint32_t ptp_exec_log_read(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    fxp2_log_req_t req;
    ptp_memzero(&req, sizeof(req));
    if (st->req_len >= sizeof(fxp2_log_req_t)) {
        ptp_memcpy(&req, st->req_buf, sizeof(req));
    }
    uint32_t max_payload = FXP2_MAX_RESP_BODY - (uint32_t)sizeof(fxp2_log_resp_t);
    uint32_t want = (req.max_bytes == 0u || req.max_bytes > max_payload) ? max_payload : req.max_bytes;

    fxp2_log_resp_t hdr;
    ptp_memzero(&hdr, sizeof(hdr));
    uint32_t n = z52_ptp_rtos_log_read(
        req.from_seq,
        want,
        st->resp_buf + sizeof(fxp2_log_resp_t),
        &hdr.next_seq,
        &hdr.total_written,
        &hdr.dropped_bytes,
        &hdr.entry_count);
    hdr.chunk_len = n;
    ptp_memcpy(st->resp_buf, &hdr, sizeof(hdr));
    *out_len = (uint32_t)sizeof(hdr) + n;
    return FXP2_ST_OK;
}

/* ---- Background RTOS Monitor Poll Loop & Dispatch ---- */
static int ptp_should_refresh_gate(z52_ptp_debug_ram_t *st) {
#ifdef Z52_PTP_HOST_TEST
    return ((st->task_ticks % Z52_PTP_GATE_POLL_PERIOD) == 1u) ? 1 : 0;
#else
    uint64_t now = 0ULL;
    uint64_t freq = 0ULL;
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(now));
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(freq));
    uint64_t interval = (freq >= 20ULL) ? (freq / 20ULL) : 1200000ULL; /* ~50 ms */
    if (st->gate_next_cnt == 0ULL || now >= st->gate_next_cnt) {
        st->gate_next_cnt = now + interval;
        return 1;
    }
    return 0;
#endif
}

void z52_ptp_poll(void) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic != Z52_PTP_DEBUG_MAGIC) {
        return;
    }
    st->task_ticks++;
    z52_ptp_vbar_ensure_local();
    if (ptp_should_refresh_gate(st)) {
        ptp_refresh_gate(st);
    }
    /* C2: Complete pending SMP hardware watchpoint disarm & SD fd cleanup in RTOS task context */
    if (__atomic_exchange_n(&st->wp_disarm_pending, 0u, __ATOMIC_ACQ_REL) != 0u) {
        z52_ptp_wp_sync_all_cores(ptp_bb());
    }
    /* C1: Keep fs_close_pending raised throughout close_active so USB async FS_WRITE stays gated */
    if (__atomic_load_n(&st->fs_close_pending, __ATOMIC_ACQUIRE) != 0u) {
        (void)z52_ptp_fs_close_active(st);
        __atomic_store_n(&st->fs_close_pending, 0u, __ATOMIC_RELEASE);
    }

    /* Opt 3: Drain one queued ping-pong async SD write chunk before dispatching next command */
    z52_ptp_fs_drain_pipe_one(st);

    uint32_t pend = Z52_PTP_REQ_PENDING;
    if (!__atomic_compare_exchange_n(
            &st->req_state, &pend, Z52_PTP_REQ_RUNNING, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        /* No pending RPC: opportunistically prefetch next 256 KiB SD read chunk into inactive slot */
        z52_ptp_fs_prefetch_one(st);
        return;
    }
    __atomic_store_n(&st->cancel_req, 0u, __ATOMIC_RELEASE);
    st->resp_bulk_len = 0u;
    st->resp_bulk_slot = 0u;

    uint32_t out_len = 0u;
    uint32_t status = FXP2_ST_ERR_BAD_CMD;
    if (!ptp_gate_is_open(st)) {
        status = FXP2_ST_ERR_READ_ONLY;
    } else {
        switch (st->req_cmd) {
        case FXP2_CMD_IDENTITY:    status = ptp_exec_identity(st, &out_len); break;
        case FXP2_CMD_STATUS:      status = ptp_exec_status(st, &out_len); break;
        case FXP2_CMD_SYSREGS:     status = z52_ptp_exec_sysregs(st, &out_len); break;
        case FXP2_CMD_TRANSLATE:   status = z52_ptp_exec_translate(st, &out_len); break;
        case FXP2_CMD_MEM_READ:    status = z52_ptp_exec_mem_read(st, &out_len); break;
        case FXP2_CMD_MEM_WRITE:   status = z52_ptp_exec_mem_write(st, &out_len); break;
        case FXP2_CMD_NATIVE_CALL: status = z52_ptp_exec_native_call(st, &out_len); break;
        case FXP2_CMD_CRASH_DUMP:  status = z52_ptp_exec_crash_dump(st, &out_len); break;
        case FXP2_CMD_LOG_READ:    status = ptp_exec_log_read(st, &out_len); break;
        case FXP2_CMD_WP_SET:      status = z52_ptp_exec_wp_set(st, &out_len); break;
        case FXP2_CMD_WP_CLEAR:    status = z52_ptp_exec_wp_clear(st, &out_len); break;
        case FXP2_CMD_WP_READ:     status = z52_ptp_exec_wp_read(st, &out_len); break;
        case FXP2_CMD_FS_LIST:     status = z52_ptp_exec_fs_list(st, &out_len); break;
        case FXP2_CMD_FS_OPEN:     status = z52_ptp_exec_fs_open(st, &out_len); break;
        case FXP2_CMD_FS_WRITE:    status = z52_ptp_exec_fs_write(st, &out_len); break;
        case FXP2_CMD_FS_READ:     status = z52_ptp_exec_fs_read(st, &out_len); break;
        case FXP2_CMD_FS_CLOSE:    status = z52_ptp_exec_fs_close(st, &out_len); break;
        case FXP2_CMD_FS_CRC32:    status = z52_ptp_exec_fs_crc32(st, &out_len); break;
        case FXP2_CMD_BP_SET:      status = z52_ptp_exec_bp_set(st, &out_len); break;
        case FXP2_CMD_BP_CLEAR:    status = z52_ptp_exec_bp_clear(st, &out_len); break;
        case FXP2_CMD_DBG_SNAP:    status = z52_ptp_exec_dbg_snap(st, &out_len); break;
        default: {
            z52_ptp_ext_cmd_fn_t ext_fn = __atomic_load_n(&st->ext_cmd_fn, __ATOMIC_ACQUIRE);
            if (ext_fn) {
                int w_auth = ptp_write_is_authorized(st, st->req_session);
                status = ext_fn(
                    st->req_cmd,
                    st->req_flags,
                    w_auth,
                    st->req_buf,
                    st->req_len,
                    st->resp_buf,
                    FXP2_MAX_RESP_BODY,
                    &out_len);
            } else {
                status = FXP2_ST_ERR_BAD_CMD;
            }
            break;
        }
        }
    }

    st->exec_cnt++;
    if (status != FXP2_ST_OK) {
        st->err_cnt++;
    }
    st->resp_id = st->req_id;
    st->resp_session = st->req_session;
    st->resp_gen = st->req_gen;
    st->resp_status = status;
    st->resp_len = (out_len <= FXP2_MAX_RESP_BODY) ? out_len : 0u;

    /* CRITICAL 1: If cancelled or session/generation changed while RUNNING, discard result
     * and release mailbox back to IDLE (never publish stale READY). */
    uint32_t next_state = Z52_PTP_REQ_READY;
    if (__atomic_load_n(&st->cancel_req, __ATOMIC_ACQUIRE) != 0u ||
        st->req_gen != st->generation ||
        ptp_fw_session_id() != st->req_session) {
        st->resp_bulk_len = 0u;
        next_state = Z52_PTP_REQ_IDLE;
    }
    uint32_t expected = Z52_PTP_REQ_RUNNING;
    (void)__atomic_compare_exchange_n(
        &st->req_state, &expected, next_state, 0, __ATOMIC_RELEASE, __ATOMIC_RELAXED);

    /* Opt 3: Immediately prefetch next 256 KiB read chunk into the OTHER slot while USB sends resp_bulk_slot */
    if (next_state == Z52_PTP_REQ_READY && z52_ptp_fs_can_prefetch(st)) {
        z52_ptp_fs_prefetch_one(st);
    }
}

static int z52_ptp_has_immediate_work(const z52_ptp_debug_ram_t *st) {
    if (__atomic_load_n(&st->req_state, __ATOMIC_ACQUIRE) == Z52_PTP_REQ_PENDING) return 1;
    if (__atomic_load_n(&st->wp_disarm_pending, __ATOMIC_ACQUIRE) != 0u) return 1;
    if (__atomic_load_n(&st->fs_close_pending, __ATOMIC_ACQUIRE) != 0u) return 1;
    if (z52_ptp_fs_pipe_has_work(st)) return 1;
    if (z52_ptp_fs_can_prefetch(st)) return 1;
    return 0;
}

static void z52_ptp_task_entry(uint64_t exinf) {
    (void)exinf;
    z52_ptp_debug_ram_t *st = ptp_ram();
    z52_ptp_vbar_sync_all_cores();
    ptp_refresh_gate(st);
    uint32_t burst = 0u;
    for (;;) {
        z52_ptp_poll();
        /* Opt 4: Sleep up to 2 ms via fw_tslp_tsk(2); woken immediately (<10 us) by fw_wup_tsk on SUBMIT/FETCH.
         * Cap continuous non-sleeping bursts at 32 iterations (~8 MiB) so prio > 180 tasks never starve. */
        if (!z52_ptp_has_immediate_work(st)) {
            burst = 0u;
            (void)fw_tslp_tsk(2);
        } else if (++burst >= 32u) {
            burst = 0u;
            (void)fw_dly_tsk(1u);
        }
    }
}

/* ---- Patch Initialization: Initialize RAM & Spawn Independent RTOS Task ---- */
void z52_ptp_debug_init(void) {
    z52_ptp_debug_ram_t *st = ptp_ram();
    if (st->magic == Z52_PTP_DEBUG_MAGIC && st->task_started != 0u) {
        return;
    }
    ptp_memzero(st, sizeof(*st));
    st->generation = 1u;
    st->session_id = ptp_fw_session_id();
    st->fs_fd = -1;
    st->fs_crc_state = 0xFFFFFFFFu;
    st->magic = Z52_PTP_DEBUG_MAGIC;

    /* Initialize 5 KiB Crash Blackbox (preserve existing crash snapshot across warm re-init if valid) */
    z52_ptp_blackbox_t *bb = ptp_bb();
    if (bb->magic != Z52_PTP_BB_MAGIC) {
        ptp_memzero(bb, sizeof(*bb));
        bb->magic = Z52_PTP_BB_MAGIC;
        bb->version = Z52_PTP_BB_VERSION;
    } else {
        /* Clear transient per-CPU scratch/in_dump & WP step flags while keeping recorded crash */
        ptp_memzero(bb->cpu_scratch, sizeof(bb->cpu_scratch));
        ptp_memzero(&bb->wp_ctrl, sizeof(bb->wp_ctrl));
        bb->vbar_installed_mask = 0u;
    }
    /* All CPUs start synced at config_gen=1 with watchpoints disarmed (IRQ fast path) */
    bb->wp_ctrl.config_gen = 1u;
    for (uint32_t c = 0u; c < 4u; c++) {
        bb->wp_ctrl.cpu_synced_gen[c] = 1u;
    }
    bb->wp_ctrl.synced_cpu_mask = 0xFu;
    z52_ptp_vbar_ensure_local();

    /* Initialize 16 KiB rtos_printf ring buffer */
    z52_ptp_rtos_log_init();

    ptp_refresh_gate(st);

    fw_rtos_task_attr_t attr;
    ptp_memzero(&attr, sizeof(attr));
    attr.attr        = 0u;
    attr.exinf       = 0ULL;
    attr.entry       = (uint64_t)(uintptr_t)z52_ptp_task_entry;
    attr.prio        = Z52_PTP_TASK_PRIO;
    attr.stack_bytes = Z52_PTP_TASK_STACK_BYTES;
    attr.stack       = (uint64_t)(uintptr_t)st->task_stack;
    attr.processor   = Z52_PTP_TASK_CPU;
    attr.affinity    = -1;

    int32_t tid = fw_cre_tsk(&attr);
    if (tid > 0) {
        st->task_id = tid;
        if (fw_sta_tsk(tid, 0ULL) == 0) {
            st->task_started = 1u;
        }
    }
}

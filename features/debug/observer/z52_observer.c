/*
 * Nikon Z5 II (C1.20) `--profile debug` Lightweight Observer Core (Init, EventTrace, Dispatch).
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm, zero SHA-256, zero in-camera call stack).
 * All mutable state fits inside Z52_RAM_OBSERVER_VA (<= 64 KiB):
 *   - EventTrace : 48 KiB fixed 64 B ring (768 entries), ABA-safe accepting generation
 *                  + callbacks refcount quiesce, bit-level IEEE CRC32 transport check.
 *   - FrameSample: z52_obs_sample.c
 *   - Hot-Probe  : z52_obs_hotprobe.c + z52_hotprobe_tramp.S
 */
#include "z52_observer_internal.h"

/* Extension registration hook exported by ptp_debug (zero cross-feature #include). */
typedef uint32_t (*z52_obs_ext_cmd_fn_t)(
    uint16_t cmd,
    uint16_t flags,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);
typedef void (*z52_obs_ext_session_fn_t)(uint32_t new_session_id);

extern void z52_ptp_register_ext(
    z52_obs_ext_cmd_fn_t cmd_fn,
    z52_obs_ext_session_fn_t sess_fn,
    uint32_t extra_caps);

/* Bit-level IEEE 802.3 CRC32 (matches Python zlib.crc32; zero table overhead). */
uint32_t z52_obs_crc32(const uint8_t *data, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1u));
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

/* ==========================================================================
 * 1. EventTrace (ABA-safe accepting generation + callbacks quiesce, 48 KiB ring)
 * ========================================================================== */

static inline int obs_slot_enabled(const z52_obs_trace_ctrl_t *tr, uint16_t slot_id) {
    if ((slot_id & Z52_OBS_SLOT_HOTPROBE_FLAG) != 0u) {
        uint32_t idx = (uint32_t)(slot_id & 0x7FFFu);
        if (idx >= Z52_OBS_HOTPROBE_SLOTS) return 0;
        return ((tr->probe_mask >> idx) & 1u) != 0u;
    }
    if (slot_id < 64u) {
        return ((tr->slot_mask_lo >> slot_id) & 1ULL) != 0ULL;
    }
    if (slot_id < 128u) {
        return ((tr->slot_mask_hi >> (slot_id - 64u)) & 1ULL) != 0ULL;
    }
    return 0;
}

#if defined(__aarch64__) && defined(__clang__)
__attribute__((target("arch=armv8-a+nofp+nosimd")))
#endif
void z52_obs_trace_emit(
    uint16_t slot_id,
    uint8_t stage,
    uint64_t sp_approx,
    uint64_t arg0,
    uint64_t arg1,
    uint64_t arg2,
    uint64_t arg3) {
    z52_observer_ram_t *obs = obs_ram();
    if (obs->magic != Z52_OBS_MAGIC) {
        return;
    }
    z52_obs_trace_ctrl_t *tr = &obs->trace;

    /* Fast path: stopped (even accepting) -> single acquire load & return */
    uint32_t gen = __atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE);
    if ((gen & 1u) == 0u) {
        return;
    }
    if (!obs_slot_enabled(tr, slot_id)) {
        return;
    }

    /* Dekker + ABA-safe generation gate:
     * 1) Increment callbacks refcount (ACQ_REL)
     * 2) Full seq_cst fence
     * 3) Re-verify accepting == exact same odd generation `gen` (ACQUIRE)
     * If STOP (or STOP + RE-ARM to gen+2) raced, accepting != gen -> abort cleanly. */
    __atomic_fetch_add(&tr->callbacks, 1u, __ATOMIC_ACQ_REL);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (__atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE) != gen) {
        __atomic_fetch_sub(&tr->callbacks, 1u, __ATOMIC_RELEASE);
        return;
    }

    uint32_t seq = __atomic_fetch_add(&tr->write_seq, 1u, __ATOMIC_ACQ_REL) + 1u;
    if (seq > Z52_OBS_TRACE_CAP) {
        __atomic_fetch_add(&tr->dropped_events, 1u, __ATOMIC_RELAXED);
    }

    uint32_t idx = (seq - 1u) % Z52_OBS_TRACE_CAP;
    z52_obs_event_t *ev = &obs->events[idx];

    /* Seqlock-style publication: clear seq -> write payload -> publish seq (RELEASE) */
    __atomic_store_n(&ev->seq, 0u, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    ev->slot_id    = slot_id;
    ev->stage      = stage;
    ev->cpu_id     = (uint8_t)z52_rtos_cpu_id();
    ev->cntpct_el0 = obs_read_cntpct();
    ev->tpidr_el1  = obs_read_tpidr();
    ev->sp_approx  = sp_approx;
    ev->arg0       = arg0;
    ev->arg1       = arg1;
    ev->arg2       = arg2;
    ev->arg3       = arg3;
    __atomic_store_n(&ev->seq, seq, __ATOMIC_RELEASE);

    __atomic_fetch_sub(&tr->callbacks, 1u, __ATOMIC_RELEASE);
}

/* Auto-instrumented dispatcher entry point called by z52_wl_entry.c in --profile debug. */
#if defined(__aarch64__) && defined(__clang__)
__attribute__((target("arch=armv8-a+nofp+nosimd")))
#endif
void z52_obs_trace_slot(uint32_t slot_id, uint32_t stage, const uint64_t *regs) {
    uint64_t a0 = regs ? regs[0] : 0ULL;
    uint64_t a1 = regs ? regs[1] : 0ULL;
    uint64_t a2 = regs ? regs[2] : 0ULL;
    uint64_t a3 = regs ? regs[3] : 0ULL;
    z52_obs_trace_emit((uint16_t)(slot_id & 0x7Fu), (uint8_t)(stage & 0xFFu), obs_read_sp(), a0, a1, a2, a3);
}

/* Stop accepting and wait for all in-flight callbacks to drain to 0 (returns 1 if quiesced). */
static int obs_trace_stop_quiesce(z52_obs_trace_ctrl_t *tr) {
    uint32_t g = __atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE);
    if ((g & 1u) != 0u) {
        uint32_t next_even = g + 1u;
        if (next_even == 0u) next_even = 2u; /* never wrap back to 0 */
        __atomic_store_n(&tr->accepting, next_even, __ATOMIC_RELEASE);
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
    }

#ifdef Z52_OBS_HOST_TEST
    const uint32_t max_tries = 100000u;
#else
    const uint32_t max_tries = 200u;
#endif
    for (uint32_t tries = 0u; tries < max_tries; tries++) {
        if (__atomic_load_n(&tr->callbacks, __ATOMIC_ACQUIRE) == 0u) {
            return 1;
        }
#ifdef Z52_OBS_HOST_TEST
        z52_obs_host_yield();
#else
        z52_rtos_sleep_ms(1u);
#endif
    }
    tr->quiesce_timeouts++;
    return 0;
}

static void obs_trace_clear_ring_quiesced(z52_observer_ram_t *obs) {
    __atomic_store_n(&obs->trace.write_seq, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&obs->trace.dropped_events, 0u, __ATOMIC_RELAXED);
    for (uint32_t i = 0u; i < Z52_OBS_TRACE_CAP; i++) {
        obs->events[i].seq = 0u;
    }
    __atomic_thread_fence(__ATOMIC_RELEASE);
}

static uint32_t obs_cmd_trace_ctrl(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    if (req_len < sizeof(z52_obs_trace_ctrl_req_t) || max_resp_len < sizeof(z52_obs_trace_ctrl_resp_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_trace_ctrl_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));
    z52_obs_trace_ctrl_t *tr = &obs->trace;

    if (req.op == Z52_OBS_TRACE_OP_STOP) {
        if (!obs_trace_stop_quiesce(tr)) {
            return Z52_OBS_ST_ERR_FAULT;
        }
    } else if (req.op == Z52_OBS_TRACE_OP_RESET) {
        if (!obs_trace_stop_quiesce(tr)) {
            return Z52_OBS_ST_ERR_FAULT;
        }
        obs_trace_clear_ring_quiesced(obs);
    } else if (req.op == Z52_OBS_TRACE_OP_START) {
        if (!obs_trace_stop_quiesce(tr)) {
            return Z52_OBS_ST_ERR_FAULT;
        }
        obs_trace_clear_ring_quiesced(obs);
        tr->slot_mask_lo = req.slot_mask_lo;
        tr->slot_mask_hi = req.slot_mask_hi;
        tr->probe_mask   = req.probe_mask & 0xFFFFu;
        tr->cntfrq_el0   = obs_read_cntfrq();
        tr->start_cntpct = obs_read_cntpct();
        uint32_t cur_even = __atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE);
        uint32_t next_odd = cur_even + 1u;
        if ((next_odd & 1u) == 0u) next_odd += 1u;
        __atomic_store_n(&tr->accepting, next_odd, __ATOMIC_RELEASE);
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
    } else if (req.op != Z52_OBS_TRACE_OP_STATUS) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }

    z52_obs_trace_ctrl_resp_t resp;
    z52_mem_zero(&resp, sizeof(resp));
    resp.accepting        = __atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE);
    resp.callbacks        = __atomic_load_n(&tr->callbacks, __ATOMIC_ACQUIRE);
    resp.write_seq        = __atomic_load_n(&tr->write_seq, __ATOMIC_ACQUIRE);
    resp.dropped_events   = __atomic_load_n(&tr->dropped_events, __ATOMIC_ACQUIRE);
    resp.capacity         = Z52_OBS_TRACE_CAP;
    resp.cntfrq_el0       = tr->cntfrq_el0;
    resp.slot_mask_lo     = tr->slot_mask_lo;
    resp.slot_mask_hi     = tr->slot_mask_hi;
    resp.probe_mask       = tr->probe_mask;
    resp.quiesce_timeouts = tr->quiesce_timeouts;
    z52_mem_copy64(resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return Z52_OBS_ST_OK;
}

static uint32_t obs_cmd_trace_read(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    if (req_len < sizeof(z52_obs_trace_read_req_t) || max_resp_len < sizeof(z52_obs_trace_read_resp_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_trace_read_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));

    uint32_t max_fit = (max_resp_len - (uint32_t)sizeof(z52_obs_trace_read_resp_t)) / (uint32_t)sizeof(z52_obs_event_t);
    uint32_t want = (req.max_events == 0u || req.max_events > max_fit) ? max_fit : req.max_events;

    z52_obs_trace_ctrl_t *tr = &obs->trace;
    uint32_t cur_write = __atomic_load_n(&tr->write_seq, __ATOMIC_ACQUIRE);
    uint32_t oldest = (cur_write > Z52_OBS_TRACE_CAP) ? (cur_write - Z52_OBS_TRACE_CAP + 1u) : 1u;
    uint32_t cursor = req.from_seq;
    if (cursor == 0u || cursor < oldest) {
        cursor = oldest;
    }

    uint8_t *dst = resp_buf + sizeof(z52_obs_trace_read_resp_t);
    uint32_t copied = 0u;
    while (copied < want && cursor <= cur_write) {
        uint32_t idx = (cursor - 1u) % Z52_OBS_TRACE_CAP;
        const z52_obs_event_t *src = &obs->events[idx];
        uint32_t s1 = __atomic_load_n(&src->seq, __ATOMIC_ACQUIRE);
        if (s1 != cursor) {
            /* Slot overwritten or still being written by concurrent producer */
            uint32_t w2 = __atomic_load_n(&tr->write_seq, __ATOMIC_ACQUIRE);
            uint32_t o2 = (w2 > Z52_OBS_TRACE_CAP) ? (w2 - Z52_OBS_TRACE_CAP + 1u) : 1u;
            if (cursor < o2) {
                cursor = o2;
                cur_write = w2;
                oldest = o2;
                continue;
            }
            break;
        }
        z52_obs_event_t snap;
        z52_mem_copy64(&snap, src, sizeof(snap));
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint32_t s2 = __atomic_load_n(&src->seq, __ATOMIC_ACQUIRE);
        if (s2 != cursor) {
            break;
        }
        z52_mem_copy64(dst + copied * (uint32_t)sizeof(z52_obs_event_t), &snap, sizeof(snap));
        copied++;
        cursor++;
    }

    z52_obs_trace_read_resp_t hdr;
    z52_mem_zero(&hdr, sizeof(hdr));
    hdr.next_seq       = cursor;
    hdr.write_seq      = cur_write;
    hdr.oldest_seq     = (cur_write == 0u) ? 0u : oldest;
    hdr.dropped_events = __atomic_load_n(&tr->dropped_events, __ATOMIC_ACQUIRE);
    hdr.count          = copied;
    hdr.payload_crc32  = z52_obs_crc32(dst, copied * (uint32_t)sizeof(z52_obs_event_t));
    hdr.accepting      = __atomic_load_n(&tr->accepting, __ATOMIC_ACQUIRE);
    hdr.cntfrq_el0     = tr->cntfrq_el0;

    z52_mem_copy64(resp_buf, &hdr, sizeof(hdr));
    *out_len = (uint32_t)sizeof(hdr) + copied * (uint32_t)sizeof(z52_obs_event_t);
    return Z52_OBS_ST_OK;
}

/* ==========================================================================
 * 2. FXP2 Extension Dispatch, Session Disconnect Hook, and Passive LV Hooks
 * ========================================================================== */

static uint32_t obs_handle_fxp2_cmd(
    uint16_t cmd,
    uint16_t flags,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    (void)flags;
    z52_observer_ram_t *obs = obs_ram();
    if (obs->magic != Z52_OBS_MAGIC) {
        return Z52_OBS_ST_ERR_FAULT;
    }
    switch (cmd) {
    case Z52_OBS_CMD_TRACE_CTRL:
        return obs_cmd_trace_ctrl(obs, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_TRACE_READ:
        return obs_cmd_trace_read(obs, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_SAMPLE_ARM:
        return z52_obs_cmd_sample_arm(obs, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_SAMPLE_READ:
        return z52_obs_cmd_sample_read(obs, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_PROBE_ATTACH:
        return z52_obs_cmd_probe_attach(obs, write_authorized, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_PROBE_DETACH:
        return z52_obs_cmd_probe_detach(obs, write_authorized, req_buf, req_len, resp_buf, max_resp_len, out_len);
    case Z52_OBS_CMD_PROBE_LIST:
        return z52_obs_cmd_probe_list(obs, resp_buf, max_resp_len, out_len);
    default:
        return Z52_OBS_ST_ERR_BAD_CMD;
    }
}

/* Auto-detach any probes configured with auto_detach=1 on ANY PTP session change (disconnect or new session). */
static void obs_on_session_change(uint32_t new_session_id) {
    (void)new_session_id;
    z52_observer_ram_t *obs = obs_ram();
    if (obs->magic != Z52_OBS_MAGIC) {
        return;
    }
    z52_obs_hotprobe_on_session_change(obs);
}

/* Passive LiveView hooks (Slot 53 lv_disp_task_submit & Slot 5 lv_window_0) */
void z52_obs_lv_task_before(uint64_t *regs) {
    if (regs) {
        z52_obs_capture_frame_sample(regs[0]);
    }
}

void z52_obs_lv_task_after(uint64_t *regs) {
    (void)regs;
}

void z52_obs_lv_window_before(uint64_t *regs) {
    (void)regs;
}

void z52_obs_lv_window_after(uint64_t *regs) {
    (void)regs;
}

void z52_observer_init(void) {
    z52_observer_ram_t *obs = obs_ram();
    if (obs->magic != Z52_OBS_MAGIC) {
        z52_mem_zero(obs, (uint32_t)sizeof(*obs));
        obs->version          = 1u;
        obs->trace.accepting  = 0u; /* Even = stopped */
        obs->trace.cntfrq_el0 = obs_read_cntfrq();
        obs->frame.magic      = Z52_OBS_FS_MAGIC;
        obs->frame.state      = Z52_OBS_FS_IDLE;
        __atomic_thread_fence(__ATOMIC_RELEASE);
        obs->magic            = Z52_OBS_MAGIC;
    }
    z52_ptp_register_ext(
        obs_handle_fxp2_cmd,
        obs_on_session_change,
        Z52_OBS_CAP_EVENT_TRACE | Z52_OBS_CAP_FRAME_SAMPLE | Z52_OBS_CAP_HOT_PROBE);

#ifndef Z52_OBS_HOST_TEST
    /* Optional opt-in early capture (for capturing LiveView Slot 53 / FrameSample before
     * USB/PTP attaches): requires BOTH Z52\WL.DBG and Z52\WL.OBS on the locked patch drive. */
    volatile z52_loader_ram_t *lram = (volatile z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
    char drv = (char)(lram->patch_drive & 0xFFu);
    if ((drv == 'Q' || drv == 'A' || drv == 'B') &&
        z52_fs_exists_on_drive(drv, "Z52\\WL.DBG") &&
        z52_fs_exists_on_drive(drv, "Z52\\WL.OBS")) {
        obs->req_roi_x          = 0u;
        obs->req_roi_y          = 0u;
        obs->req_roi_w          = 64u;
        obs->req_roi_h          = 64u;
        obs->req_include_uv     = 1u;
        __atomic_store_n(&obs->frame.state, Z52_OBS_FS_ARMED, __ATOMIC_RELEASE);

        obs->trace.slot_mask_lo = (1ULL << 53) | (1ULL << 5);
        obs->trace.slot_mask_hi = 0ULL;
        obs->trace.probe_mask   = 0xFFFFu;
        obs->trace.cntfrq_el0   = obs_read_cntfrq();
        obs->trace.start_cntpct = obs_read_cntpct();
        __atomic_store_n(&obs->trace.accepting, 1u, __ATOMIC_RELEASE);
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
    }
#endif
}

#ifndef Z52_PTP_INTERNAL_H
#define Z52_PTP_INTERNAL_H

#include <stddef.h>
#include <stdint.h>

#include "fw_api.h"
#include "z52_fs.h"
#include "z52_loader.h"
#include "z52_ptp_bb.h"
#include "z52_ptp_proto.h"
#include "z52_ram_slots.h"

#define Z52_PTP_DEBUG_MAGIC       0x5A355054u  /* "Z5PT" */
#define Z52_PTP_TASK_STACK_BYTES  8192u
#define Z52_PTP_TASK_PRIO         180u         /* Low priority (1..256; never starves LV/UI/USB) */
#define Z52_PTP_TASK_CPU          1u           /* Initial processor ID 1 (CPU0), affinity=-1 (any) */
#define Z52_PTP_GATE_POLL_PERIOD  25u          /* Refresh WL.DBG gate every ~50 ms (25 * 2 ms) */
#define Z52_PTP_TOMBSTONE_COUNT   8u

#define Z52_PTP_REQ_IDLE          0u
#define Z52_PTP_REQ_PENDING       1u
#define Z52_PTP_REQ_RUNNING       2u
#define Z52_PTP_REQ_READY         3u

typedef uint32_t (*z52_ptp_ext_cmd_fn_t)(
    uint16_t cmd,
    uint16_t flags,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);
typedef void (*z52_ptp_ext_session_fn_t)(uint32_t new_session_id);

typedef struct z52_ptp_debug_ram {
    /* 16-byte aligned 8 KiB stack for the independent background RTOS task */
    uint8_t  task_stack[Z52_PTP_TASK_STACK_BYTES] __attribute__((aligned(16)));

    /* Scratch copy of PTP operations table ({u32 count; u16 ops[];}) */
    uint32_t ops_buf[144];

    /* Runtime state & gate */
    uint32_t magic;
    int32_t  task_id;
    uint32_t task_started;
    uint32_t task_ticks;
    uint32_t dbg_gate_active;
    uint32_t dbg_gate_drive;
    uint32_t dbg_gate_mount_gen;
    uint32_t last_lookup_op;

    /* Session & security state */
    uint32_t session_id;
    uint32_t generation;
    uint32_t write_unlocked;
    uint32_t write_unlock_session;

    /* Single-slot FXP2 request/response mailbox */
    uint32_t req_state;
    uint32_t req_id;
    uint32_t req_session;
    uint32_t req_gen;
    uint16_t req_cmd;
    uint16_t req_flags;
    uint32_t req_len;

    uint32_t resp_id;
    uint32_t resp_session;
    uint32_t resp_gen;
    uint32_t resp_status;
    uint32_t resp_len;

    /* Replay protection tombstone ring */
    uint32_t tombstones[Z52_PTP_TOMBSTONE_COUNT];
    uint32_t tombstone_pos;

    /* Diagnostics counters */
    uint32_t hello_cnt;
    uint32_t submit_cnt;
    uint32_t fetch_cnt;
    uint32_t ctrl_cnt;
    uint32_t exec_cnt;
    uint32_t err_cnt;
    uint32_t gate_reject_cnt;
    uint32_t ext_caps;

    /* Optional runtime extension handler (registered by observer; zero cross-feature #include) */
    z52_ptp_ext_cmd_fn_t     ext_cmd_fn;
    z52_ptp_ext_session_fn_t ext_sess_fn;

    /* Scratch cursor for synchronous single-threaded FXP2_CMD_FS_LIST callback */
    uint32_t fs_list_start;
    uint32_t fs_list_seen;
    uint32_t fs_list_returned;
    uint32_t fs_list_has_more;

    /* Pending SMP hardware watchpoint disarm & cooperative task cancel flag */
    uint32_t wp_disarm_pending;
    uint32_t cancel_req;

    /* High-speed bulk SD streaming state (uses 2x256 KiB Z52_SD_STAGING_VA ping-pong buffers) */
    int32_t  fs_fd;
    uint32_t fs_mode;
    uint32_t fs_session;
    uint32_t fs_crc_state;
    uint64_t fs_offset;
    uint64_t fs_file_size;       /* Total file size from stat() on RDONLY open (avoids past-EOF prefetch) */
    uint32_t fs_drive;
    uint32_t fs_mount_gen;
    uint32_t fs_close_pending;
    uint32_t req_bulk_len;
    uint32_t resp_bulk_len;
    uint32_t resp_bulk_slot;     /* 0 or 1: ping-pong slot currently exposed to USB FETCH */

    /* SPSC async write ping-pong ring (USB producer -> worker consumer) */
    uint32_t fs_pipe_prod;       /* Producer counter (USB callback only while slot is FILLING) */
    uint32_t fs_pipe_cons;       /* Consumer counter (worker task only) */
    uint32_t fs_pipe_err;        /* Latched error status (0 = OK) */
    uint32_t fs_pipe_slot_st[2]; /* 0=FREE, 1=QUEUED, 2=WRITING, 3=FILLING */
    uint32_t fs_pipe_slot_len[2];
    uint64_t fs_pipe_slot_off[2];
    uint64_t fs_pipe_queued_off; /* Next expected offset at USB producer */

    /* Background read-ahead prefetch state (worker task only; fs_rd_pre_busy is atomic) */
    uint32_t fs_rd_prefetch;     /* 1 when RDONLY stream opened with FXP2_FS_OPEN_FLAG_PREFETCH */
    uint32_t fs_rd_pre_state;    /* 0=EMPTY, 1=READY, 2=EOF, 3=ERR */
    uint32_t fs_rd_pre_slot;     /* 0 or 1: staging slot holding prefetched chunk */
    uint32_t fs_rd_pre_len;
    uint32_t fs_rd_pre_crc;      /* Raw running CRC state AFTER prefetched chunk (committed on read) */
    uint32_t fs_rd_pre_busy;     /* Atomic 1 while worker is executing fw_fs_read prefetch DMA */
    uint64_t fs_rd_pre_off;      /* New file offset AFTER prefetched chunk (committed on read) */

    /* Real-time CNTPCT_EL0 deadline for WL.DBG gate refresh (~50 ms pacing under Opt 4 wakeup) */
    uint64_t gate_next_cnt;

    /* Request & response payload buffers */
    uint8_t  req_buf[FXP2_MAX_REQ_BODY];
    uint8_t  resp_buf[FXP2_MAX_RESP_BODY];
} z52_ptp_debug_ram_t;

typedef struct z52_ptp_ram_layout {
    union {
        z52_ptp_debug_ram_t core;
        uint8_t             core_slot[Z52_PTP_CORE_SIZE];
    };
    union {
        z52_ptp_blackbox_t  bb;
        uint8_t             bb_slot[Z52_PTP_BB_SIZE];
    };
    union {
        z52_ptp_log_ring_t  log;
        uint8_t             log_slot[Z52_PTP_LOG_SIZE];
    };
} z52_ptp_ram_layout_t;

_Static_assert(sizeof(z52_ptp_debug_ram_t) <= Z52_PTP_CORE_SIZE,
               "z52_ptp_debug_ram_t must fit within 16 KiB core RAM budget");
_Static_assert(offsetof(z52_ptp_ram_layout_t, core) == 0u,
               "z52_ptp_ram_layout_t.core must start at +0x0000");
_Static_assert(offsetof(z52_ptp_ram_layout_t, bb) == 0x4000u,
               "z52_ptp_ram_layout_t.bb must start at +0x4000 (z52_vbar_vec.S contract)");
_Static_assert(offsetof(z52_ptp_ram_layout_t, log) == 0x5400u,
               "z52_ptp_ram_layout_t.log must start at +0x5400");
_Static_assert(sizeof(z52_ptp_ram_layout_t) <= Z52_RAM_PTP_DEBUG_SIZE,
               "z52_ptp_ram_layout_t (37 KiB) exceeds allocated Z52_RAM_PTP_DEBUG_SIZE");
_Static_assert((offsetof(z52_ptp_debug_ram_t, task_stack) & 15u) == 0u,
               "task_stack must be 16-byte aligned");

#ifndef Z52_PTP_SD_STAGING_VA
#define Z52_PTP_SD_STAGING_VA Z52_SD_STAGING_VA
#endif

static inline z52_ptp_ram_layout_t *ptp_ram_layout(void) {
    return (z52_ptp_ram_layout_t *)(uintptr_t)Z52_RAM_PTP_DEBUG_VA;
}

static inline z52_ptp_debug_ram_t *ptp_ram(void) {
    return &ptp_ram_layout()->core;
}

static inline z52_ptp_blackbox_t *ptp_bb(void) {
    return &ptp_ram_layout()->bb;
}

static inline z52_ptp_log_ring_t *ptp_log_ring(void) {
    return &ptp_ram_layout()->log;
}

static inline uint8_t *ptp_sd_staging(void) {
    return (uint8_t *)(uintptr_t)Z52_PTP_SD_STAGING_VA;
}

static inline uint8_t *ptp_sd_staging_slot(uint32_t slot) {
    return ptp_sd_staging() + ((slot & 1u) * (uint32_t)Z52_SD_CHUNK_SIZE);
}

static inline uint32_t ptp_fw_session_id(void) {
    return *(const volatile uint32_t *)(uintptr_t)FW_PTP_SESSION_VA;
}

static inline int ptp_valid_width(uint32_t width) {
    return (width == 1u || width == 2u || width == 4u || width == 8u) ? 1 : 0;
}

static inline int ptp_write_is_authorized(const z52_ptp_debug_ram_t *st, uint32_t req_session) {
    uint32_t unlocked = __atomic_load_n(&st->write_unlocked, __ATOMIC_ACQUIRE);
    uint32_t unlock_sid = __atomic_load_n(&st->write_unlock_session, __ATOMIC_ACQUIRE);
    uint32_t cur_sid = ptp_fw_session_id();
    return (unlocked != 0u &&
            unlock_sid != 0u &&
            unlock_sid == req_session &&
            cur_sid == req_session) ? 1 : 0;
}

typedef uint64_t ptp_u64_alias_t __attribute__((__may_alias__));
typedef uint32_t ptp_u32_alias_t __attribute__((__may_alias__));

static inline void ptp_memzero(void *dst, uint32_t len) {
    uint8_t *p = (uint8_t *)dst;
    for (uint32_t i = 0u; i < len; i++) {
        p[i] = 0u;
    }
}

static inline void ptp_memcpy(void *dst, const void *src, uint32_t len) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    uintptr_t mis = (uintptr_t)d | (uintptr_t)s;
    if ((mis & 7u) == 0u) {
        ptp_u64_alias_t *d64 = (ptp_u64_alias_t *)d;
        const ptp_u64_alias_t *s64 = (const ptp_u64_alias_t *)s;
        uint32_t n64 = len >> 3;
        for (uint32_t i = 0u; i < n64; i++) {
            d64[i] = s64[i];
        }
        uint32_t done = n64 << 3;
        d += done;
        s += done;
        len -= done;
    } else if ((mis & 3u) == 0u) {
        /* M1: Stock fw_ptp_payload() returns 4 mod 8; 4-byte fast path gives 4x bulk speed */
        ptp_u32_alias_t *d32 = (ptp_u32_alias_t *)d;
        const ptp_u32_alias_t *s32 = (const ptp_u32_alias_t *)s;
        uint32_t n32 = len >> 2;
        for (uint32_t i = 0u; i < n32; i++) {
            d32[i] = s32[i];
        }
        uint32_t done = n32 << 2;
        d += done;
        s += done;
        len -= done;
    }
    for (uint32_t i = 0u; i < len; i++) {
        d[i] = s[i];
    }
}

static inline int ptp_gate_is_open(const z52_ptp_debug_ram_t *st) {
    return (__atomic_load_n(&st->dbg_gate_active, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
}

static inline void ptp_wake_worker(z52_ptp_debug_ram_t *st) {
#ifndef Z52_PTP_HOST_TEST
    int32_t tid = __atomic_load_n(&st->task_id, __ATOMIC_ACQUIRE);
    if (tid > 0) {
        (void)fw_wup_tsk(tid);
    }
#else
    (void)st;
#endif
}

#ifdef Z52_PTP_HOST_TEST
extern void z52_ptp_host_translate(uint64_t va, uint32_t is_write, fxp2_translate_resp_t *out);
extern void z52_ptp_host_read_sysregs(fxp2_sysregs_resp_t *out);
extern int32_t z52_ptp_host_fs_enum_dir(const char *path, uint8_t attr_mask, int32_t (*cb)(const void *entry));
extern void z52_ptp_host_dcache_clean(uint64_t va, uint32_t len);
extern int  z52_ptp_host_safe_read(uint64_t va, uint32_t width, void *out);
extern int  z52_ptp_host_safe_write(uint64_t va, uint32_t width, uint64_t val);
#endif

/* Core task/session/mailbox submodule (z52_ptp_debug.c) */
void     z52_ptp_cancel_mailbox_safe(z52_ptp_debug_ram_t *st);
void     z52_ptp_on_session_change(z52_ptp_debug_ram_t *st, uint32_t new_sid);
int      z52_ptp_tombstone_seen(const z52_ptp_debug_ram_t *st, uint32_t req_id);
void     z52_ptp_tombstone_record(z52_ptp_debug_ram_t *st, uint32_t req_id);
void     z52_ptp_poll(void);
void     z52_ptp_debug_init(void);

/* Memory, VBAR, AT, sysregs, native_call, and crash_dump submodule (z52_ptp_mem.c) */
int      z52_ptp_is_flash_addr(uint64_t va, uint64_t pa);
void     z52_ptp_vbar_sync_all_cores(void);
uint32_t z52_ptp_exec_sysregs(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_translate(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_mem_read(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_mem_write(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_native_call(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_crash_dump(z52_ptp_debug_ram_t *st, uint32_t *out_len);

/* USB/PTP opcode descriptors & hook slots 64..67 (z52_ptp_usb.c) */
void     z52_ptp_lookup_before(uint64_t *regs);
void     z52_ptp_lookup_after(uint64_t *regs);
void     z52_ptp_session_open_after(uint64_t *regs);
void     z52_ptp_session_clear_after(uint64_t *regs);
void     z52_ptp_operations_before(uint64_t *regs);

/* Watchpoint & Hardware Breakpoint submodule (z52_ptp_wp.c) */
void     z52_ptp_wp_apply_local(const z52_ptp_blackbox_t *bb);
void     z52_ptp_wp_sync_all_cores(z52_ptp_blackbox_t *bb);
void     z52_ptp_wp_request_disarm(z52_ptp_debug_ram_t *st);
uint32_t z52_ptp_exec_wp_set(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_wp_clear(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_wp_read(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_bp_set(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_bp_clear(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_dbg_snap(z52_ptp_debug_ram_t *st, uint32_t *out_len);

/* SD File I/O submodule (z52_ptp_fs.c) */
int      z52_ptp_fs_is_recording(void);
int      z52_ptp_fs_pipe_has_work(const z52_ptp_debug_ram_t *st);
int      z52_ptp_fs_can_prefetch(const z52_ptp_debug_ram_t *st);
void     z52_ptp_fs_drain_pipe_one(z52_ptp_debug_ram_t *st);
void     z52_ptp_fs_drain_pipe_all(z52_ptp_debug_ram_t *st);
void     z52_ptp_fs_prefetch_one(z52_ptp_debug_ram_t *st);
int32_t  z52_ptp_fs_close_active(z52_ptp_debug_ram_t *st);
uint32_t z52_ptp_exec_fs_list(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_fs_open(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_fs_write(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_fs_read(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_fs_close(z52_ptp_debug_ram_t *st, uint32_t *out_len);
uint32_t z52_ptp_exec_fs_crc32(z52_ptp_debug_ram_t *st, uint32_t *out_len);

#endif /* Z52_PTP_INTERNAL_H */

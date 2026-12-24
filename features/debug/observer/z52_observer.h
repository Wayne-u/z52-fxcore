#ifndef Z52_OBSERVER_H
#define Z52_OBSERVER_H

#include <stddef.h>
#include <stdint.h>

/*
 * Stage 3 `--profile debug` Observer (EventTrace + FrameSample + Hot-Probe).
 *
 * Strictly Pure-RO (data=0 B, bss=0 B). All mutable state fits inside the
 * 64 KiB (0x10000 B) extended RAM budget at Z52_RAM_OBSERVER_VA:
 *   - 48 KiB (49,152 B): 768 x 64 B fixed-size EventTrace ring buffer
 *   - <= 16 KiB        : EventTrace ABA-safe control + 16 Hot-Probe slots + FrameSample ROI buffer
 *
 * NOTE: Zero cross-feature #includes (does not #include any header from ptp_debug).
 *       Wire command/status numbers mirror FXP2 protocol conventions.
 */

#define Z52_OBS_MAGIC               0x53424F5Au  /* "ZOBS" */
#define Z52_OBS_FS_MAGIC            0x5346355Au  /* "Z5FS" */
#define Z52_OBS_TRACE_CAP           768u         /* 768 * 64 B = 49,152 B = 48 KiB exact */
#define Z52_OBS_HOTPROBE_SLOTS      16u
#define Z52_OBS_FRAME_BUF_MAX       14336u       /* 14 KiB ROI buffer (fits total <= 64 KiB) */
#define Z52_OBS_RAM_BUDGET          65536u       /* Hard 64 KiB cap */

/* FXP2 extension command IDs handled by observer */
#define Z52_OBS_CMD_TRACE_CTRL      0x0010u
#define Z52_OBS_CMD_TRACE_READ      0x0011u
#define Z52_OBS_CMD_SAMPLE_ARM      0x0012u
#define Z52_OBS_CMD_SAMPLE_READ     0x0013u
#define Z52_OBS_CMD_PROBE_ATTACH    0x0014u
#define Z52_OBS_CMD_PROBE_DETACH    0x0015u
#define Z52_OBS_CMD_PROBE_LIST      0x0016u

/* FXP2 capability bits advertised via z52_ptp_register_ext */
#define Z52_OBS_CAP_EVENT_TRACE     (1u << 9)
#define Z52_OBS_CAP_FRAME_SAMPLE    (1u << 10)
#define Z52_OBS_CAP_HOT_PROBE       (1u << 11)

/* FXP2 response status codes (must match z52_ptp_proto.h) */
#define Z52_OBS_ST_OK               0u
#define Z52_OBS_ST_ERR_BAD_CMD      1u
#define Z52_OBS_ST_ERR_BAD_ARG      2u
#define Z52_OBS_ST_ERR_READ_ONLY    3u
#define Z52_OBS_ST_ERR_FAULT        4u
#define Z52_OBS_ST_ERR_ALIGN        5u
#define Z52_OBS_ST_ERR_WIDTH        6u
#define Z52_OBS_ST_ERR_FLASH_FORBID 7u
#define Z52_OBS_ST_ERR_DEV_FORBID   8u
#define Z52_OBS_ST_ERR_OVERFLOW     9u

/* EventTrace stage codes */
#define Z52_OBS_STAGE_BEFORE        0u
#define Z52_OBS_STAGE_AFTER         1u
#define Z52_OBS_STAGE_HOTPROBE_B    2u
#define Z52_OBS_STAGE_HOTPROBE_BL   3u
#define Z52_OBS_SLOT_HOTPROBE_FLAG  0x8000u

/* TRACE_CTRL operations */
#define Z52_OBS_TRACE_OP_STATUS     0u
#define Z52_OBS_TRACE_OP_START      1u
#define Z52_OBS_TRACE_OP_STOP       2u
#define Z52_OBS_TRACE_OP_RESET      3u

/* FrameSample states */
#define Z52_OBS_FS_IDLE             0u
#define Z52_OBS_FS_ARMED            1u
#define Z52_OBS_FS_CAPTURING        2u
#define Z52_OBS_FS_READY            3u

/* SAMPLE_ARM operations */
#define Z52_OBS_SAMPLE_OP_STATUS    0u
#define Z52_OBS_SAMPLE_OP_ARM       1u
#define Z52_OBS_SAMPLE_OP_CANCEL    2u

/* PROBE_ATTACH flags:
 *   bit 0:    NO_AUTO_DETACH (do not auto-detach on PTP disconnect)
 *   bit 1:    COUNT_ONLY     (increment hit_count only; skip EventTrace emit)
 *   bit 2:    FILTER_X0_EQ   (emit EventTrace only when x0 == filter_x0)
 *   bit 3:    FILTER_X0_NE   (emit EventTrace only when x0 != filter_x0)
 *   bits 8..31: skip_n       (skip EventTrace emit for the first skip_n hits)
 */
#define Z52_OBS_PROBE_FLAG_NO_AUTO_DETACH (1u << 0)
#define Z52_OBS_PROBE_FLAG_COUNT_ONLY     (1u << 1)
#define Z52_OBS_PROBE_FLAG_FILTER_X0_EQ   (1u << 2)
#define Z52_OBS_PROBE_FLAG_FILTER_X0_NE   (1u << 3)
#define Z52_OBS_PROBE_SKIP_SHIFT          8u
#define Z52_OBS_PROBE_SKIP_MASK           0x00FFFFFFu

typedef struct z52_obs_probe_filter {
    uint32_t flags;           /* +0x00: Z52_OBS_PROBE_FLAG_* filter bits */
    uint32_t skip_hits;       /* +0x04: skip EventTrace while hit_count <= skip_hits */
    uint64_t filter_x0;       /* +0x08: expected x0 value for FILTER_X0_EQ / NE */
} z52_obs_probe_filter_t;

_Static_assert(sizeof(z52_obs_probe_filter_t) == 16u, "z52_obs_probe_filter_t must be 16 bytes");

/* ---- Fixed 64-Byte EventTrace Record ---- */
typedef struct z52_obs_event {
    uint32_t seq;         /* +0x00: monotonic 1-based sequence (0 = empty/in-progress) */
    uint16_t slot_id;     /* +0x04: 0..127 Loader slot, or 0x8000 | probe_idx (0..15) */
    uint8_t  stage;       /* +0x06: Z52_OBS_STAGE_* */
    uint8_t  cpu_id;      /* +0x07: MPIDR_EL1 & 3 */
    uint64_t cntpct_el0;  /* +0x08: CNTPCT_EL0 counter */
    uint64_t tpidr_el1;   /* +0x10: TPIDR_EL1 task/kernel context */
    uint64_t sp_approx;   /* +0x18: approximate SP at hook/probe entry */
    uint64_t arg0;        /* +0x20: regs[0] (or return x0 on after) */
    uint64_t arg1;        /* +0x28: regs[1] */
    uint64_t arg2;        /* +0x30: regs[2] */
    uint64_t arg3;        /* +0x38: regs[3] */
} z52_obs_event_t;

_Static_assert(sizeof(z52_obs_event_t) == 64u, "z52_obs_event_t must be 64 bytes");

/* ---- ABA-Safe EventTrace Control Block (128 B) ---- */
typedef struct z52_obs_trace_ctrl {
    uint32_t accepting;       /* Even = stopped, Odd = armed; monotonic (ABA-safe) */
    uint32_t callbacks;       /* Active in-flight producers refcount */
    uint32_t write_seq;       /* Monotonic total events written in current run */
    uint32_t dropped_events;  /* Events dropped/overwritten */
    uint64_t slot_mask_lo;    /* Slots 0..63 enable bitmap */
    uint64_t slot_mask_hi;    /* Slots 64..127 enable bitmap */
    uint32_t probe_mask;      /* Hot-Probe slots 0..15 enable bitmap */
    uint32_t cntfrq_el0;      /* Cached CNTFRQ_EL0 (Hz) for host latency conversion */
    uint64_t start_cntpct;    /* CNTPCT_EL0 when trace started */
    uint32_t quiesce_timeouts;/* Number of times stop timed out waiting for callbacks */
    uint32_t reserved[19];
} z52_obs_trace_ctrl_t;

_Static_assert(sizeof(z52_obs_trace_ctrl_t) == 128u, "z52_obs_trace_ctrl_t must be 128 bytes");

/* ---- Hot-Probe Slot Descriptor (64 B x 16 = 1024 B) ---- */
typedef struct z52_obs_probe_slot {
    uint64_t callsite_va;     /* +0x00: RX VA of patched B/BL instruction */
    uint64_t rw_va;           /* +0x08: System DRAM WB RW alias VA (pa + 0x400000000) */
    uint64_t phys_pa;         /* +0x10: Verified System DRAM PA (0x0A00000000..0x0A3FFFFFFF) */
    uint64_t orig_target;     /* +0x18: Decoded original branch target VA */
    uint32_t orig_insn;       /* +0x20: Exact original 32-bit B/BL instruction */
    uint32_t patched_insn;    /* +0x24: Patched 32-bit B/BL instruction to trampoline */
    uint32_t active;          /* +0x28: 1 if currently attached, 0 if free */
    uint32_t is_link;         /* +0x2C: 1 = BL, 0 = B */
    uint32_t auto_detach;     /* +0x30: 1 = auto-restore on PTP session disconnect */
    uint32_t in_flight;       /* +0x34: active trampoline execution refcount */
    uint64_t hit_count;       /* +0x38: total hits observed */
} z52_obs_probe_slot_t;

_Static_assert(sizeof(z52_obs_probe_slot_t) == 64u, "z52_obs_probe_slot_t must be 64 bytes");

/* ---- FrameSample Snapshot Header (128 B) ---- */
typedef struct z52_obs_frame_hdr {
    uint32_t magic;           /* +0x00: Z52_OBS_FS_MAGIC */
    uint32_t state;           /* +0x04: Z52_OBS_FS_* */
    uint32_t frame_seq;       /* +0x08: monotonic captured frame count */
    uint32_t disp_state;      /* +0x0C: DISP VA state */
    uint64_t cntpct_el0;      /* +0x10: timestamp at capture */
    uint32_t fmt;             /* +0x18: 3=NV16 8-bit, 4=NV12 8-bit */
    uint32_t buf_w;           /* +0x1C */
    uint32_t buf_h;           /* +0x20 */
    uint32_t ystride;         /* +0x24 */
    uint32_t uvstride;        /* +0x28 */
    uint32_t crop_x0;         /* +0x2C */
    int32_t  crop_y0;         /* +0x30 */
    uint32_t crop_w;          /* +0x34 */
    uint32_t crop_h;          /* +0x38 */
    uint32_t roi_x;           /* +0x3C */
    uint32_t roi_y;           /* +0x40 */
    uint32_t roi_w;           /* +0x44 */
    uint32_t roi_h;           /* +0x48 */
    uint32_t include_uv;      /* +0x4C */
    uint64_t raw_y_va;        /* +0x50 */
    uint64_t raw_uv_va;       /* +0x58 */
    uint64_t y_pa;            /* +0x60 */
    uint64_t uv_pa;           /* +0x68 */
    uint32_t y_bytes;         /* +0x70 */
    uint32_t uv_bytes;        /* +0x74 */
    uint32_t total_bytes;     /* +0x78 */
    uint32_t crc32;           /* +0x7C: IEEE 802.3 CRC32 over roi_buf[0..total_bytes) */
} z52_obs_frame_hdr_t;

_Static_assert(sizeof(z52_obs_frame_hdr_t) == 128u, "z52_obs_frame_hdr_t must be 128 bytes");

/* ---- Complete Observer Extended RAM Layout (<= 64 KiB) ---- */
typedef struct z52_observer_ram {
    uint32_t magic;                                    /* +0x0000 */
    uint32_t version;                                  /* +0x0004 */
    uint32_t req_roi_x;                                /* +0x0008 */
    uint32_t req_roi_y;                                /* +0x000C */
    uint32_t req_roi_w;                                /* +0x0010 */
    uint32_t req_roi_h;                                /* +0x0014 */
    uint32_t req_include_uv;                           /* +0x0018 */
    uint32_t active_probe_count;                       /* +0x001C */
    uint32_t probe_attach_total;                       /* +0x0020 */
    uint32_t probe_detach_total;                       /* +0x0024 */
    uint32_t _hdr_pad[6];                              /* +0x0028..+0x003F (64 B) */

    z52_obs_trace_ctrl_t trace;                        /* +0x0040..+0x00BF (128 B) */
    z52_obs_probe_slot_t probes[Z52_OBS_HOTPROBE_SLOTS]; /* +0x00C0..+0x04BF (1024 B) */
    z52_obs_frame_hdr_t  frame;                        /* +0x04C0..+0x053F (128 B) */

    uint8_t frame_buf[Z52_OBS_FRAME_BUF_MAX];          /* +0x0540..+0x3D3F (14,336 B) */
    z52_obs_event_t events[Z52_OBS_TRACE_CAP];         /* +0x3D40..+0xFD3F (49,152 B = 48 KiB) */
    z52_obs_probe_filter_t probe_filters[Z52_OBS_HOTPROBE_SLOTS]; /* +0xFD40..+0xFE3F (256 B) */
} z52_observer_ram_t;

_Static_assert(sizeof(z52_observer_ram_t) <= Z52_OBS_RAM_BUDGET,
               "z52_observer_ram_t exceeds 64 KiB observer RAM budget");

/* ---- FXP2 Wire Request / Response Structs ---- */
typedef struct z52_obs_trace_ctrl_req {
    uint32_t op;              /* Z52_OBS_TRACE_OP_* */
    uint32_t probe_mask;      /* 16-bit Hot-Probe enable mask */
    uint64_t slot_mask_lo;    /* Slots 0..63 enable mask */
    uint64_t slot_mask_hi;    /* Slots 64..127 enable mask */
} z52_obs_trace_ctrl_req_t;

_Static_assert(sizeof(z52_obs_trace_ctrl_req_t) == 24u, "trace_ctrl_req must be 24 B");

typedef struct z52_obs_trace_ctrl_resp {
    uint32_t accepting;
    uint32_t callbacks;
    uint32_t write_seq;
    uint32_t dropped_events;
    uint32_t capacity;
    uint32_t cntfrq_el0;
    uint64_t slot_mask_lo;
    uint64_t slot_mask_hi;
    uint32_t probe_mask;
    uint32_t quiesce_timeouts;
} z52_obs_trace_ctrl_resp_t;

_Static_assert(sizeof(z52_obs_trace_ctrl_resp_t) == 48u, "trace_ctrl_resp must be 48 B");

typedef struct z52_obs_trace_read_req {
    uint32_t from_seq;        /* 1-based next sequence (0 = oldest retained) */
    uint32_t max_events;      /* capped to 60 per FXP2 fetch */
} z52_obs_trace_read_req_t;

_Static_assert(sizeof(z52_obs_trace_read_req_t) == 8u, "trace_read_req must be 8 B");

typedef struct z52_obs_trace_read_resp {
    uint32_t next_seq;
    uint32_t write_seq;
    uint32_t oldest_seq;
    uint32_t dropped_events;
    uint32_t count;           /* number of 64-byte z52_obs_event_t following */
    uint32_t payload_crc32;   /* IEEE 802.3 CRC32 over count * 64 bytes */
    uint32_t accepting;
    uint32_t cntfrq_el0;
} z52_obs_trace_read_resp_t;

_Static_assert(sizeof(z52_obs_trace_read_resp_t) == 32u, "trace_read_resp must be 32 B");

typedef struct z52_obs_sample_arm_req {
    uint32_t op;              /* Z52_OBS_SAMPLE_OP_* */
    uint32_t roi_x;
    uint32_t roi_y;
    uint32_t roi_w;
    uint32_t roi_h;
    uint32_t include_uv;
} z52_obs_sample_arm_req_t;

_Static_assert(sizeof(z52_obs_sample_arm_req_t) == 24u, "sample_arm_req must be 24 B");

typedef struct z52_obs_sample_read_req {
    uint32_t offset;
    uint32_t max_bytes;
} z52_obs_sample_read_req_t;

_Static_assert(sizeof(z52_obs_sample_read_req_t) == 8u, "sample_read_req must be 8 B");

typedef struct z52_obs_sample_read_resp {
    uint32_t offset;
    uint32_t chunk_len;
    uint32_t total_bytes;
    uint32_t chunk_crc32;     /* IEEE 802.3 CRC32 over chunk_len bytes following */
    uint32_t sample_crc32;    /* IEEE 802.3 CRC32 over entire roi_buf[0..total_bytes) */
    uint32_t state;
} z52_obs_sample_read_resp_t;

_Static_assert(sizeof(z52_obs_sample_read_resp_t) == 24u, "sample_read_resp must be 24 B");

typedef struct z52_obs_probe_attach_req {
    uint64_t callsite_va;
    uint32_t expected_orig_insn;
    uint32_t flags;           /* Z52_OBS_PROBE_FLAG_* */
} z52_obs_probe_attach_req_t;

_Static_assert(sizeof(z52_obs_probe_attach_req_t) == 16u, "probe_attach_req must be 16 B");

typedef struct z52_obs_probe_attach_resp {
    uint32_t probe_id;
    uint32_t is_link;
    uint64_t callsite_va;
    uint64_t phys_pa;
    uint64_t tramp_va;
    uint64_t orig_target;
    uint32_t orig_insn;
    uint32_t patched_insn;
} z52_obs_probe_attach_resp_t;

_Static_assert(sizeof(z52_obs_probe_attach_resp_t) == 48u, "probe_attach_resp must be 48 B");

typedef struct z52_obs_probe_detach_req {
    uint32_t probe_id;        /* 0..15, or 0xFFFFFFFF to detach all active probes */
    uint32_t reserved;
} z52_obs_probe_detach_req_t;

_Static_assert(sizeof(z52_obs_probe_detach_req_t) == 8u, "probe_detach_req must be 8 B");

typedef struct z52_obs_probe_detach_resp {
    uint32_t detached_count;
    uint32_t active_remaining;
} z52_obs_probe_detach_resp_t;

_Static_assert(sizeof(z52_obs_probe_detach_resp_t) == 8u, "probe_detach_resp must be 8 B");

typedef struct z52_obs_probe_list_hdr {
    uint32_t slot_count;      /* Z52_OBS_HOTPROBE_SLOTS (16) */
    uint32_t active_count;
    uint32_t attach_total;
    uint32_t detach_total;
} z52_obs_probe_list_hdr_t;

_Static_assert(sizeof(z52_obs_probe_list_hdr_t) == 16u, "probe_list_hdr must be 16 B");

/* Public entry points */
void z52_observer_init(void);
void z52_obs_trace_slot(uint32_t slot_id, uint32_t stage, const uint64_t *regs);
void z52_obs_lv_task_before(uint64_t *regs);
void z52_obs_lv_task_after(uint64_t *regs);
void z52_obs_lv_window_before(uint64_t *regs);
void z52_obs_lv_window_after(uint64_t *regs);

/* Assembly trampoline entry table (16 fixed-stride 16-byte stubs in .text) */
#ifndef Z52_OBS_HOST_TEST
extern const char z52_hp_tramp_base[];
extern uint64_t z52_hp_on_hit(uint32_t probe_idx, const uint64_t *saved_regs, uint64_t orig_sp);
#endif

#endif /* Z52_OBSERVER_H */

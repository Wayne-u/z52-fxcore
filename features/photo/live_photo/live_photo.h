#ifndef Z52_LIVE_PHOTO_H
#define Z52_LIVE_PHOTO_H

#include <stdint.h>
#include "z52_wave5.h"
#include "z52_live_mux.h"

#define Z52_LIVE_PHOTO_MAGIC       0x5A354C50u /* "Z5LP" */
#define Z52_LIVE_MODE_OFF          0u
#define Z52_LIVE_MODE_APPLE        1u
#define Z52_LIVE_MODE_ANDROID      2u
#define Z52_LIVE_MODE_BOTH         3u

#define Z52_LIVE_PRE_US            1500000ULL  /* 1.5 s pre-roll */
#define Z52_LIVE_POST_US           1500000ULL  /* 1.5 s post-roll */
#define Z52_LIVE_JPG_WAIT_US       5000000ULL  /* 5.0 s max wait after exposure (catches RAW-only) */
#define Z52_LIVE_IDR_PERIOD_US     500000ULL   /* IDR every 0.5 s */
#define Z52_LIVE_MIN_FRAMES        12u
#define Z52_LIVE_RING_SLOTS        96u         /* ~3.2 s @ 30 fps */
#define Z52_LIVE_RING_BYTES        (16u * 1024u * 1024u)
#define Z52_LIVE_FROZEN_BYTES      (10u * 1024u * 1024u)
#define Z52_LIVE_IO_BUF_BYTES      (2u * 1024u * 1024u)
#define Z52_LIVE_AUX_BYTES         ((64u * 1024u) + Z52_LIVE_IO_BUF_BYTES) /* aus+work(64K) + io_buf(2M) */
#define Z52_LIVE_SNAP_SLOTS        2u             /* Ping-pong tear-free LV snapshot buffers */
#define Z52_LIVE_SNAP_SLOT_BYTES   (2u * 1024u * 1024u)
#define Z52_LIVE_WORKER_STACK_SZ   (6u * 1024u)

/* Single-flight capture state machine (eliminates burst ticket drift & RAW-only hang) */
#define Z52_LIVE_CAP_IDLE          0u
#define Z52_LIVE_CAP_ARMING        1u
#define Z52_LIVE_CAP_POST          2u
#define Z52_LIVE_CAP_READY         3u
#define Z52_LIVE_CAP_MUXING        4u

typedef struct z52_lp_au_meta {
    uint32_t off;
    uint32_t bytes;
    uint64_t pts_us;
    uint32_t is_idr;
    uint32_t _pad;
} z52_lp_au_meta_t;

typedef struct z52_lp_lv_mbox {
    uint64_t y_va;
    uint64_t uv_va;
    uint64_t ts_us;
    uint64_t last_tap_us;
    uint32_t width;
    uint32_t height;
    uint32_t y_stride;
    uint32_t uv_stride;
    uint32_t is_nv12;
    uint32_t seq;
    uint32_t snap_slot;
    uint32_t worker_reading_slot; /* 0xFFFFFFFFu when idle */
} z52_lp_lv_mbox_t;

typedef struct z52_live_photo_state {
    uint32_t magic;
    uint32_t mode;              /* 0=OFF, 1=Apple, 2=Android, 3=Both */
    uint32_t task_started;
    int32_t  task_id;
    uint32_t active;            /* 1 while ring + Wave5 are active */
    uint32_t release_req;       /* 1 while layout/w5 preemption requested */
    uint32_t worker_busy;       /* 1 while worker holds ring_desc / muxing */
    uint32_t capture_state;     /* Z52_LIVE_CAP_* single-flight state */
    uint64_t press_ts_us;
    uint64_t last_idr_us;
    uint64_t preempt_until_us;  /* Cooldown after preempt so stock completes layout switch */

    /* Targeted DCIM scan scratch (used by fw_fs_enum_dir callbacks, Pure-RO) */
    uint32_t scan_want_dir_num;  /* 0 = latest scan; 100..999 = exact DCF dir match */
    uint32_t scan_want_file_num; /* 0 = latest scan; 1..9999 = exact DCF file match */
    uint32_t scan_best_dir_num;
    uint32_t scan_best_file_num;
    char     scan_best_dir[16];
    char     scan_best_file[16];

    /* Ring buffer borrowed from PID 0x29 */
    void    *ring_desc;
    uint64_t ring_pa;
    uint32_t ring_head;         /* monotonic AU write index */
    uint32_t ring_byte_wr;      /* write offset inside ring_bytes */
    uint32_t frozen_count;
    uint32_t frozen_ready;
    uint64_t frozen_press_us;

    /* Single-flight Slot 34 JPEG write tracking & bound file_id */
    uint64_t pending_write_payload;
    uint32_t pending_write_id;
    uint32_t pending_write_mode;
    uint32_t capture_file_id;
    uint32_t burst_skipped;
    uint32_t raw_only_expired;
    uint32_t _pad1;

    /* LiveView OSD LIVE badge state (3-plane MRU ring matching photo_fx) */
    uint32_t badge_busy;
    uint32_t _pad2;
    uint64_t badge_planes[3];

    /* Diagnostics */
    uint32_t exposures;
    uint32_t clips_saved;
    uint32_t clips_failed;
    uint32_t preempt_count;
    uint32_t last_err;
    uint32_t last_mux_ms;

    z52_lp_lv_mbox_t lv_mbox;
    z52_w5_ctx_t     w5;
    z52_lp_au_meta_t ring_meta[Z52_LIVE_RING_SLOTS];
    z52_lp_au_meta_t frozen_meta[Z52_LIVE_RING_SLOTS];

    uint8_t worker_stack[Z52_LIVE_WORKER_STACK_SZ] __attribute__((aligned(16)));
} z52_live_photo_state_t;

/* Public feature callbacks */
void z52_live_photo_tick(void);
uint32_t z52_live_photo_menu_get(void);
void z52_live_photo_menu_pick(uint32_t idx);

void z52_live_photo_w5_bringup_before(uint64_t *regs);
void z52_live_photo_imb_layout_before(uint64_t *regs);
void z52_live_photo_exposure_before(uint64_t *regs);
void z52_live_photo_file_write_before(uint64_t *regs);
void z52_live_photo_file_write_after(uint64_t *regs);
void z52_live_photo_lv_submit_before(uint64_t *regs);

#endif /* Z52_LIVE_PHOTO_H */

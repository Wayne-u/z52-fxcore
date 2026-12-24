#ifndef Z52_LIVE_PHOTO_H
#define Z52_LIVE_PHOTO_H

#include <stdint.h>
#include "z52_rtos.h"
#include "z52_wave5.h"
#include "z52_audio_rec.h"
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
#define Z52_LIVE_RING_BYTES        (10u * 1024u * 1024u)
#define Z52_LIVE_FROZEN_BYTES      (8u * 1024u * 1024u)
#define Z52_LIVE_WORK_BYTES        (256u * 1024u) /* aus(4K) + mux/AAC-LC enc+stream(252K) */
#define Z52_LIVE_IO_BUF_BYTES      (2u * 1024u * 1024u)
#define Z52_LIVE_AUX_BYTES         (Z52_LIVE_WORK_BYTES + Z52_LIVE_IO_BUF_BYTES)
#define Z52_LIVE_SNAP_SLOTS        2u             /* Ping-pong tear-free LV snapshot buffers */
#define Z52_LIVE_SNAP_SLOT_BYTES   (2u * 1024u * 1024u)
#define Z52_LIVE_CAP_STACK_SZ      4864u          /* Realtime Wave5 + audio capture stack (+1.1 KiB margin) */
#define Z52_LIVE_MUX_STACK_SZ      4096u          /* Async AAC-LC + SD mux stack (+1.6 KiB margin) */

/* Lock-free atomic state machine for cap_task -> mux_task handoff (zero UAF) */
#define Z52_LIVE_MUX_IDLE          0u
#define Z52_LIVE_MUX_PENDING       1u
#define Z52_LIVE_MUX_RUNNING       2u

/* Single-flight capture state machine (eliminates burst ticket drift & RAW-only hang) */
#define Z52_LIVE_CAP_IDLE          0u
#define Z52_LIVE_CAP_ARMING        1u
#define Z52_LIVE_CAP_POST          2u
#define Z52_LIVE_CAP_READY         3u
#define Z52_LIVE_CAP_MUXING        4u

#define Z52_LP_AU_IDR_BIT          0x80000000u
#define Z52_LP_AU_LEN_MASK         0x7FFFFFFFu

typedef struct z52_lp_au_meta {
    uint32_t off;
    uint32_t bytes_idr;         /* bit 31 = is_idr, bits 30..0 = AU byte length */
    uint64_t pts_us;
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
    uint32_t audio_off;         /* 0=Audio ON (default), 1=Audio OFF */
    uint32_t shutter_mute_off;  /* 0=Mute Shutter ON (default), 1=OFF */
    uint32_t shutter_muted;     /* 1 while we hold FW_SHUTTER_VOL_VA muted */
    uint32_t saved_shutter_vol; /* Saved stock FW_SHUTTER_VOL_VA value */
    z52_rtos_task_t cap_task;   /* Independent 3-state realtime Wave5 + audio capture task */
    z52_rtos_task_t mux_task;   /* Independent 3-state async AAC-LC + SD mux task */
    uint32_t mux_state;         /* Z52_LIVE_MUX_IDLE / PENDING / RUNNING (CAS-guarded) */
    uint32_t mux_cancel;        /* 1 to abort in-flight mux_task cleanly */
    uint32_t mux_job_fid;       /* file_id published before MUX_PENDING */
    uint32_t active;            /* 1 while ring + Wave5 are active */
    uint32_t release_req;       /* 1 while layout/w5/audio preemption requested */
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
    uint32_t frozen_aud_frames;
    uint32_t _pad_aud;
    uint64_t frozen_aud_first_us;

    /* Single-flight Slot 34 JPEG write tracking & bound file_id */
    uint64_t pending_write_payload;
    uint32_t pending_write_id;
    uint32_t pending_write_mode;
    uint32_t capture_file_id;
    uint32_t burst_skipped;
    uint32_t raw_only_expired;
    uint32_t dcf_filtered;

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
    z52_audio_rec_t  aud;
    z52_lp_au_meta_t ring_meta[Z52_LIVE_RING_SLOTS];
    z52_lp_au_meta_t frozen_meta[Z52_LIVE_RING_SLOTS];

    uint8_t cap_stack[Z52_LIVE_CAP_STACK_SZ] __attribute__((aligned(16)));
    uint8_t mux_stack[Z52_LIVE_MUX_STACK_SZ] __attribute__((aligned(16)));
} z52_live_photo_state_t;

/* Public feature callbacks */
void z52_live_photo_tick(void);
uint32_t z52_live_photo_menu_get(void);
void z52_live_photo_menu_pick(uint32_t idx);
uint32_t z52_live_photo_audio_get(void);
void z52_live_photo_audio_set(uint32_t idx);
uint32_t z52_live_photo_mute_get(void);
void z52_live_photo_mute_set(uint32_t idx);
uint8_t z52_live_photo_is_off(void);
const char *z52_live_photo_summary(uint32_t unused);

void z52_live_photo_audio_post_before(uint64_t *regs);
void z52_live_photo_dcf_dir_filter_before(uint64_t *regs);
void z52_live_photo_w5_bringup_before(uint64_t *regs);
void z52_live_photo_imb_layout_before(uint64_t *regs);
void z52_live_photo_exposure_before(uint64_t *regs);
void z52_live_photo_file_write_before(uint64_t *regs);
void z52_live_photo_file_write_after(uint64_t *regs);
void z52_live_photo_lv_submit_before(uint64_t *regs);

#endif /* Z52_LIVE_PHOTO_H */

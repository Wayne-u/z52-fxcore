#ifndef Z52_RAW_PRECAPTURE_H
#define Z52_RAW_PRECAPTURE_H

#include <stddef.h>
#include <stdint.h>
#include "z52_gate.h"
#include "z52_ram.h"
#include "z52_still.h"

#define Z52_RAW_PRECAP_MAGIC          0x5A355250u  /* "Z5RP" */
#define Z52_RAW_PRECAP_VERSION        2u
#define Z52_RAW_PRECAP_MAX_SLOTS      48u
#define Z52_RAW_PRECAP_LOG_CAP        32u
#define Z52_RAW_PRECAP_RAM_BUDGET     5888u

/* Default pool backpressure headroom thresholds (R5 / D0) */
#define Z52_RP_DEFAULT_MIN_FREE_35    2u
#define Z52_RP_DEFAULT_MIN_FREE_3F    2u
#define Z52_RP_DEFAULT_MIN_FREE_3E    2u
#define Z52_RP_DEFAULT_MIN_FREE_29    1u

/* Frame decision dimension */
#define Z52_RP_DEC_STOCK              0u
#define Z52_RP_DEC_CANDIDATE          1u
#define Z52_RP_DEC_COMMITTED          2u

/* E strip ownership dimension */
#define Z52_RP_OWNER_STOCK            0u
#define Z52_RP_OWNER_PATCH_OWNED      1u
#define Z52_RP_OWNER_FREEING          2u
#define Z52_RP_OWNER_FREED            3u

/* Independent reader bitmask */
#define Z52_RP_READER_TDEC            (1u << 0)
#define Z52_RP_READER_PREP            (1u << 1)
#define Z52_RP_READER_G1_IO           (1u << 2)
#define Z52_RP_READER_BACKUP_IO       (1u << 3)
#define Z52_RP_READER_G1_AWAIT        (1u << 4)
#define Z52_RP_READER_BACKUP_AWAIT    (1u << 5)
#define Z52_RP_READER_ACTIVE_IO_MASK  (Z52_RP_READER_PREP | Z52_RP_READER_G1_IO | Z52_RP_READER_BACKUP_IO)

/* Per-member status */
#define Z52_RP_MEM_NONE               0u
#define Z52_RP_MEM_RESERVED           1u
#define Z52_RP_MEM_PREPARED           2u
#define Z52_RP_MEM_WRITING            3u
#define Z52_RP_MEM_DONE               4u
#define Z52_RP_MEM_FAILED             5u

/* Frame flags */
#define Z52_RP_FLAG_OLD_PRECAP        (1u << 0)
#define Z52_RP_FLAG_META_FIXED        (1u << 1)

/* Diagnostic error codes */
#define Z52_RP_ERR_NONE               0u
#define Z52_RP_ERR_INVALID_STRIP      1u
#define Z52_RP_ERR_POOL_LOW           2u
#define Z52_RP_ERR_TABLE_FULL         3u
#define Z52_RP_ERR_RESERVE_FAIL       4u
#define Z52_RP_ERR_PARTIAL_RESERVE    5u
#define Z52_RP_ERR_PREVIEW_NOT_READY  6u
#define Z52_RP_ERR_PREP_FAIL          7u
#define Z52_RP_ERR_WRITE_FAIL         8u

/* Ring log event codes */
#define Z52_RP_EVT_ADMIT              1u
#define Z52_RP_EVT_REJECT             2u
#define Z52_RP_EVT_SUBMIT             3u
#define Z52_RP_EVT_RESERVE_OK         4u
#define Z52_RP_EVT_RESERVE_FAIL       5u
#define Z52_RP_EVT_TDEC_SKIP          6u
#define Z52_RP_EVT_PREP_OK            7u
#define Z52_RP_EVT_PREP_FAIL          8u
#define Z52_RP_EVT_WRITE_RETRY        9u
#define Z52_RP_EVT_WRITE_DONE         10u
#define Z52_RP_EVT_FREE_E             11u
#define Z52_RP_EVT_DTOR_DEFER         12u
#define Z52_RP_EVT_DTOR_DOUBLE_GUARD  13u
#define Z52_RP_EVT_OBSERVE            14u

typedef struct z52_rp_frame {
    uint64_t r_ptr;
    uint64_t m_ptr;
    uint64_t e_ptr;
    uint32_t batch_gen;
    uint32_t frame_seq;
    uint32_t g1_raw_id;
    uint32_t g1_jpg_id;

    uint8_t  in_use;
    uint8_t  decision;
    uint8_t  target_mode;
    uint8_t  e_owner;
    uint8_t  reader_mask;
    uint8_t  raw_status;
    uint8_t  jpg_status;
    uint8_t  dtor_seen;

    uint32_t nef_header_bytes;
    int32_t  write_rc;
    uint32_t g1_backup_raw_id;  /* HE byte length is already in raw_desc[6]. */
    uint32_t flags;

    /* Persistent 32-byte Y+0x58-compatible HE descriptor (NEVER stack-allocated!) */
    uint32_t raw_desc[8];
} z52_rp_frame_t;

_Static_assert(sizeof(z52_rp_frame_t) == 96u, "z52_rp_frame_t must be 96 bytes");

typedef struct z52_rp_log_entry {
    uint32_t seq;
    uint16_t event;
    uint16_t detail;
    uint32_t batch_gen;
    uint32_t aux;
} z52_rp_log_entry_t;

_Static_assert(sizeof(z52_rp_log_entry_t) == 16u, "z52_rp_log_entry_t must be 16 bytes");

typedef struct z52_rp_io_ctx {
    uint64_t entry_ptr;
    uint32_t slot_idx;
    uint32_t file_id;
    uint16_t write_mode;
    uint16_t active;
} z52_rp_io_ctx_t;

typedef struct z52_rp_diag {
    uint32_t admitted;
    uint32_t rejected_total;
    uint32_t rej_gate;
    uint32_t rej_mode;
    uint32_t rej_area;
    uint32_t rej_route;
    uint32_t rej_sdr;
    uint32_t rej_pool;
    uint32_t rej_table_full;
    uint32_t rej_invalid_strip;
    uint32_t rej_pref_jpg;
    uint32_t reserved_ok;
    uint32_t partial_fail;
    uint32_t prep_ok;
    uint32_t prep_fail;
    uint32_t writes_ok;
    uint32_t write_fail;
    uint32_t retries;
    uint32_t tdec_skips;
    uint32_t deferred_frees;
    uint32_t stock_dtor_frees;
    uint32_t dtor_uaf_prevented;
    uint32_t double_free_prevented;
    uint32_t active_count;
    uint32_t peak_active;
    uint32_t dropped_logs;
    uint32_t first_error;
    uint32_t first_error_batch;
    uint32_t first_error_seq;
    uint32_t last_free_3f;
    uint32_t last_free_3e;
    uint32_t last_free_29;
    uint32_t last_free_35;
    uint32_t warm_init_count;
} z52_rp_diag_t;

typedef struct z52_raw_precap_state {
    uint32_t magic;
    uint32_t version;
    uint32_t observe_only;       /* 0=active, 1=O1-B read-only telemetry mode */
    uint32_t batch_gen;
    uint32_t batch_active;
    uint32_t batch_mode;
    uint32_t batch_speed;
    uint32_t last_submit_seq;
    uint32_t log_head;
    uint32_t log_seq;
    uint32_t bit_code_override;  /* 0=auto from E+0x34, 3=12b, 5=14b */
    uint32_t min_free_35;
    uint32_t min_free_3f;
    uint32_t min_free_3e;
    uint32_t min_free_29;
    uint32_t _hdr_pad;

    z52_rp_diag_t diag;

    /* Transient before->after contexts (serial CaptureService & per-group G1/G2) */
    uint64_t handoff_m_ptr;
    uint32_t handoff_active;
    uint32_t hud_qual_overridden;
    uint64_t qual_menu_win;

    uint64_t reserve_param_ptr;
    uint64_t reserve_orig_q_ptr;
    uint64_t reserve_g1_ptr;
    uint32_t reserve_slot_idx;
    uint16_t reserve_modified_q;
    uint16_t reserve_active;
    uint32_t reserve_q_buf[Z52_STILL_Q_WORDS];

    z52_rp_io_ctx_t prep_ctx[2];
    z52_rp_io_ctx_t write_ctx[2];

    z52_rp_frame_t     frames[Z52_RAW_PRECAP_MAX_SLOTS];
    z52_rp_log_entry_t log[Z52_RAW_PRECAP_LOG_CAP];
} z52_raw_precap_state_t;

_Static_assert(sizeof(z52_raw_precap_state_t) <= Z52_RAW_PRECAP_RAM_BUDGET,
               "z52_raw_precap_state_t exceeds 5888 B State RAM budget");
#ifdef Z52_RAM_RAW_PRECAPTURE_SIZE
_Static_assert(sizeof(z52_raw_precap_state_t) <= Z52_RAM_RAW_PRECAPTURE_SIZE,
               "z52_raw_precap_state_t exceeds allocated RAM slot");
#endif

#ifdef Z52_STILL_HOST_TEST
extern z52_raw_precap_state_t *z52_raw_precap_host_state(void);
#endif

/* Periodic tick (ensures lazy initialization after boot/warm-resume) */
void z52_raw_precap_tick(void);

/* Hook callbacks covering all 7 Loader v3 still logical slots (30..36) */
void z52_raw_precap_handoff_before(uint64_t *regs);
void z52_raw_precap_handoff_after(uint64_t *regs);
void z52_raw_precap_submit_before(uint64_t *regs);
void z52_raw_precap_reserve_before(uint64_t *regs);
void z52_raw_precap_reserve_after(uint64_t *regs);
void z52_raw_precap_tdec_e_rel_before(uint64_t *regs);
void z52_raw_precap_file_prep_before(uint64_t *regs);
void z52_raw_precap_file_prep_after(uint64_t *regs);
void z52_raw_precap_file_write_before(uint64_t *regs);
void z52_raw_precap_file_write_after(uint64_t *regs);
void z52_raw_precap_frame_dtor_e_before(uint64_t *regs);

/* Hook callbacks covering UI Restriction / Quality Menu Hiding / LiveView HUD slots (37..42) */
void z52_raw_precap_flag_pred_before(uint64_t *regs);
void z52_raw_precap_qual_menu_hide_before(uint64_t *regs);
void z52_raw_precap_qual_menu_hide_after(uint64_t *regs);
void z52_raw_precap_imenu_qual_before(uint64_t *regs);
void z52_raw_precap_lv_hud_qual_after(uint64_t *regs);
void z52_raw_precap_qual_pref_idx_after(uint64_t *regs);

#endif /* Z52_RAW_PRECAPTURE_H */

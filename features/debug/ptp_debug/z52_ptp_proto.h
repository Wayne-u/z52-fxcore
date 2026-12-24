#ifndef Z52_PTP_PROTO_H
#define Z52_PTP_PROTO_H

#include <stdint.h>

/*
 * FXP2 (Fenestra-inspired simplified v1) USB/PTP wire protocol for Nikon Z5 II C1.20.
 *
 * Vendor PTP opcodes (verified unused in stock C1.20 130-op table 0x1001..0x9535):
 *   - 0x95E0: FXP2_OP_HELLO   (DIR_IN)   -> 40-byte fxp2_hello_t
 *   - 0x95E1: FXP2_OP_SUBMIT  (DIR_OUT)  -> 24-byte fxp2_req_hdr_t + body
 *   - 0x95E2: FXP2_OP_FETCH   (DIR_IN)   -> 24-byte fxp2_resp_hdr_t + body (0x2019 while busy)
 *   - 0x95E3: FXP2_OP_CONTROL (DIR_NONE) -> param0=ctrl_op, param1=arg0, param2=arg1
 */

#define FXP2_MAGIC                  0x32505846u  /* "FXP2" LE */
#define FXP2_PROTO_VERSION          1u

#define FXP2_OP_HELLO               0x95E0u
#define FXP2_OP_SUBMIT              0x95E1u
#define FXP2_OP_FETCH               0x95E2u
#define FXP2_OP_CONTROL             0x95E3u

/* FXP2_OP_CONTROL sub-operations */
#define FXP2_CTRL_UNLOCK_WRITE      1u           /* param1 must be FXP2_UNLOCK_MAGIC */
#define FXP2_CTRL_LOCK_WRITE        2u
#define FXP2_CTRL_CANCEL            3u
#define FXP2_UNLOCK_MAGIC           0x57524954u  /* "WRIT" */

/* FXP2_HELLO flags */
#define FXP2_HELLO_FLAG_WRITE_UNLOCKED (1u << 0)
#define FXP2_HELLO_FLAG_TASK_RUNNING   (1u << 1)
#define FXP2_HELLO_FLAG_GATE_ACTIVE    (1u << 2)

/* FXP2 monitor command IDs (executed ONLY in the independent RTOS background task) */
#define FXP2_CMD_IDENTITY           0x0001u
#define FXP2_CMD_STATUS             0x0002u
#define FXP2_CMD_SYSREGS            0x0003u
#define FXP2_CMD_TRANSLATE          0x0004u
#define FXP2_CMD_MEM_READ           0x0005u
#define FXP2_CMD_MEM_WRITE          0x0006u
#define FXP2_CMD_NATIVE_CALL        0x0007u
#define FXP2_CMD_CRASH_DUMP         0x0008u
#define FXP2_CMD_LOG_READ           0x0009u
#define FXP2_CMD_WP_SET             0x000Au
#define FXP2_CMD_WP_CLEAR           0x000Bu
#define FXP2_CMD_WP_READ            0x000Cu
#define FXP2_CMD_FS_LIST            0x000Du
#define FXP2_CMD_FS_OPEN            0x000Eu
#define FXP2_CMD_FS_WRITE           0x000Fu
#define FXP2_CMD_TRACE_CTRL         0x0010u
#define FXP2_CMD_TRACE_READ         0x0011u
#define FXP2_CMD_SAMPLE_ARM         0x0012u
#define FXP2_CMD_SAMPLE_READ        0x0013u
#define FXP2_CMD_PROBE_ATTACH       0x0014u
#define FXP2_CMD_PROBE_DETACH       0x0015u
#define FXP2_CMD_PROBE_LIST         0x0016u
#define FXP2_CMD_FS_READ            0x0018u
#define FXP2_CMD_FS_CLOSE           0x0019u
#define FXP2_CMD_FS_CRC32           0x001Au
#define FXP2_CMD_BP_SET             0x001Bu
#define FXP2_CMD_BP_CLEAR           0x001Cu
#define FXP2_CMD_DBG_SNAP           0x001Du

/* FXP2 capability bits advertised in HELLO */
#define FXP2_CAP_IDENTITY           (1u << 0)
#define FXP2_CAP_STATUS             (1u << 1)
#define FXP2_CAP_SYSREGS            (1u << 2)
#define FXP2_CAP_TRANSLATE          (1u << 3)
#define FXP2_CAP_MEM_READ           (1u << 4)
#define FXP2_CAP_MEM_WRITE          (1u << 5)
#define FXP2_CAP_NATIVE_CALL        (1u << 6)
#define FXP2_CAP_CRASH_DUMP         (1u << 7)
#define FXP2_CAP_LOG_STREAM         (1u << 8)
#define FXP2_CAP_EVENT_TRACE        (1u << 9)
#define FXP2_CAP_FRAME_SAMPLE       (1u << 10)
#define FXP2_CAP_HOT_PROBE          (1u << 11)
#define FXP2_CAP_WATCHPOINT         (1u << 12)
#define FXP2_CAP_FS_LIST            (1u << 13)
#define FXP2_CAP_FS_STREAM          (1u << 14)
#define FXP2_CAP_HW_BREAKPOINT      (1u << 15)
#define FXP2_CAP_FS_PIPELINE        (1u << 16)

/* FXP2 response status codes */
#define FXP2_ST_OK                  0u
#define FXP2_ST_ERR_BAD_CMD         1u
#define FXP2_ST_ERR_BAD_ARG         2u
#define FXP2_ST_ERR_READ_ONLY       3u
#define FXP2_ST_ERR_FAULT           4u
#define FXP2_ST_ERR_ALIGN           5u
#define FXP2_ST_ERR_WIDTH           6u
#define FXP2_ST_ERR_FLASH_FORBIDDEN 7u
#define FXP2_ST_ERR_DEVICE_FORBID   8u
#define FXP2_ST_ERR_OVERFLOW        9u

/* MEM_READ / MEM_WRITE flags */
#define FXP2_MEM_FLAG_ALLOW_DEV8       (1u << 0)  /* explicit opt-in for 1-byte Device read */
#define FXP2_MEM_FLAG_ALLOW_DEV_WRITE  (1u << 1)  /* explicit opt-in for Device write (still forbids width=1 & Flash) */
#define FXP2_MEM_FLAG_DC_CLEAN         (1u << 2)  /* clean D-cache to PoC after Normal write */
#define FXP2_MEM_FLAG_BYPASS_TRANSLATE (1u << 3)  /* MEM_READ only: skip AT S1E1R pre-check to test VBAR_EL1 Data Abort recovery */

#define FXP2_CRASH_DUMP_FLAG_CLEAR     (1u << 0)  /* clear crash_valid + probe fault counters after reading */

#define FXP2_MAX_REQ_BODY           2048u
#define FXP2_MAX_RESP_BODY          4096u
#define FXP2_MAX_MEM_READ           4000u
#define FXP2_MAX_MEM_WRITE          1984u

typedef struct fxp2_hello {
    uint32_t magic;          /* +0x00: FXP2_MAGIC */
    uint32_t proto_ver;      /* +0x04: FXP2_PROTO_VERSION */
    uint32_t flags;          /* +0x08: FXP2_HELLO_FLAG_* */
    uint32_t session_id;     /* +0x0C: current PTP session_id */
    uint32_t generation;     /* +0x10: monotonic session/cancel generation */
    uint32_t max_req_bytes;  /* +0x14: FXP2_MAX_REQ_BODY */
    uint32_t max_resp_bytes; /* +0x18: FXP2_MAX_RESP_BODY */
    uint32_t loader_id;      /* +0x1C: resident loader_id */
    uint32_t task_ticks;     /* +0x20: background RTOS task heartbeat */
    uint32_t caps;           /* +0x24: FXP2_CAP_* */
} fxp2_hello_t;

_Static_assert(sizeof(fxp2_hello_t) == 40u, "fxp2_hello_t must be 40 bytes");

typedef struct fxp2_req_hdr {
    uint32_t magic;          /* +0x00: FXP2_MAGIC */
    uint32_t request_id;     /* +0x04: non-zero host request id (checked against tombstone) */
    uint32_t session_id;     /* +0x08: must match current PTP session_id */
    uint32_t generation;     /* +0x0C: must match current generation */
    uint16_t cmd;            /* +0x10: FXP2_CMD_* */
    uint16_t flags;          /* +0x12: command flags */
    uint32_t body_len;       /* +0x14: bytes following header (<= FXP2_MAX_REQ_BODY) */
} fxp2_req_hdr_t;

_Static_assert(sizeof(fxp2_req_hdr_t) == 24u, "fxp2_req_hdr_t must be 24 bytes");

typedef struct fxp2_resp_hdr {
    uint32_t magic;          /* +0x00: FXP2_MAGIC */
    uint32_t request_id;     /* +0x04: echoed request_id */
    uint32_t session_id;     /* +0x08: session_id at execution */
    uint32_t generation;     /* +0x0C: generation at execution */
    uint32_t status;         /* +0x10: FXP2_ST_* */
    uint32_t body_len;       /* +0x14: bytes following header (<= FXP2_MAX_RESP_BODY) */
} fxp2_resp_hdr_t;

_Static_assert(sizeof(fxp2_resp_hdr_t) == 24u, "fxp2_resp_hdr_t must be 24 bytes");

typedef struct fxp2_identity_resp {
    uint32_t magic;          /* +0x00: FXP2_MAGIC */
    uint32_t abi_version;    /* +0x04 */
    uint32_t loader_id;      /* +0x08 */
    uint32_t profile;        /* +0x0C */
    uint32_t feature_mask;   /* +0x10 */
    uint32_t task_id;        /* +0x14 */
    uint32_t task_ticks;     /* +0x18 */
    uint32_t max_tskid;      /* +0x1C */
    uint64_t tcb_table_va;   /* +0x20 */
    uint64_t state_ram_va;   /* +0x28 */
    char     target[16];     /* +0x30: "z52_c120" */
} fxp2_identity_resp_t;

_Static_assert(sizeof(fxp2_identity_resp_t) == 64u, "fxp2_identity_resp_t must be 64 bytes");

typedef struct fxp2_status_resp {
    uint32_t session_id;
    uint32_t generation;
    uint32_t write_unlocked;
    uint32_t dbg_gate_active;
    uint32_t task_ticks;
    uint32_t req_state;
    uint32_t hello_cnt;
    uint32_t submit_cnt;
    uint32_t fetch_cnt;
    uint32_t ctrl_cnt;
    uint32_t exec_cnt;
    uint32_t err_cnt;
    uint32_t gate_reject_cnt;
    uint32_t shoot_mode;
    uint32_t disp_va_state;
    uint32_t loader_loaded;
} fxp2_status_resp_t;

_Static_assert(sizeof(fxp2_status_resp_t) == 64u, "fxp2_status_resp_t must be 64 bytes");

typedef struct fxp2_sysregs_resp {
    uint64_t current_el;
    uint64_t sctlr_el1;
    uint64_t tcr_el1;
    uint64_t ttbr0_el1;
    uint64_t ttbr1_el1;
    uint64_t mair_el1;
    uint64_t vbar_el1;
    uint64_t midr_el1;
    uint64_t mpidr_el1;
    uint64_t tpidr_el1;
    uint64_t id_aa64dfr0_el1;
    uint64_t oslsr_el1;
} fxp2_sysregs_resp_t;

_Static_assert(sizeof(fxp2_sysregs_resp_t) == 96u, "fxp2_sysregs_resp_t must be 96 bytes");

typedef struct fxp2_translate_req {
    uint64_t va;
    uint32_t write_check;
    uint32_t reserved;
} fxp2_translate_req_t;

_Static_assert(sizeof(fxp2_translate_req_t) == 16u, "fxp2_translate_req_t must be 16 bytes");

typedef struct fxp2_translate_resp {
    uint64_t va;
    uint64_t par_el1;
    uint64_t pa;
    uint32_t fault;
    uint32_t attr;
    uint32_t is_device;
    uint32_t is_flash;
} fxp2_translate_resp_t;

_Static_assert(sizeof(fxp2_translate_resp_t) == 40u, "fxp2_translate_resp_t must be 40 bytes");

typedef struct fxp2_mem_req {
    uint64_t va;
    uint32_t len;
    uint32_t width;
    uint32_t flags;
    uint32_t reserved;
} fxp2_mem_req_t;

_Static_assert(sizeof(fxp2_mem_req_t) == 24u, "fxp2_mem_req_t must be 24 bytes");

typedef struct fxp2_call_req {
    uint64_t fn_va;
    uint64_t args[8];
} fxp2_call_req_t;

_Static_assert(sizeof(fxp2_call_req_t) == 72u, "fxp2_call_req_t must be 72 bytes");

typedef struct fxp2_call_resp {
    uint64_t ret_x0;
} fxp2_call_resp_t;

_Static_assert(sizeof(fxp2_call_resp_t) == 8u, "fxp2_call_resp_t must be 8 bytes");

typedef struct fxp2_crash_dump_req {
    uint32_t flags;          /* bit0: FXP2_CRASH_DUMP_FLAG_CLEAR */
    uint32_t reserved;
} fxp2_crash_dump_req_t;

_Static_assert(sizeof(fxp2_crash_dump_req_t) == 8u, "fxp2_crash_dump_req_t must be 8 bytes");

typedef struct fxp2_crash_dump_resp {
    uint32_t magic;                /* +0x000: Z52_PTP_BB_MAGIC ("Z5BB") */
    uint32_t version;              /* +0x004: 1 */
    uint32_t vbar_installed_mask;  /* +0x008: bitmask of CPUs 0..3 */
    uint32_t crash_valid;          /* +0x00C */
    uint32_t crash_count;          /* +0x010 */
    uint32_t crash_cpu;            /* +0x014 */
    uint32_t stack_valid;          /* +0x018: 0 or 512 */
    uint32_t probe_fault_total;    /* +0x01C: sum of per-CPU Data Abort probe recoveries */
    uint64_t vbar_active_va;       /* +0x020 */
    uint64_t last_fault_esr;       /* +0x028 */
    uint64_t last_fault_far;       /* +0x030 */
    uint64_t last_fault_elr;       /* +0x038 */
    uint64_t esr_el1;              /* +0x040 */
    uint64_t far_el1;              /* +0x048 */
    uint64_t elr_el1;              /* +0x050 */
    uint64_t spsr_el1;             /* +0x058 */
    uint64_t sp;                   /* +0x060 */
    uint64_t tpidr_el1;            /* +0x068 */
    uint64_t regs[31];             /* +0x070..+0x167: x0..x30 */
    uint8_t  stack_dump[512];      /* +0x168..+0x367 */
} fxp2_crash_dump_resp_t;

_Static_assert(sizeof(fxp2_crash_dump_resp_t) == 872u, "fxp2_crash_dump_resp_t must be 872 bytes");

typedef struct fxp2_log_req {
    uint64_t from_seq;       /* monotonic byte cursor (0 = from oldest retained byte) */
    uint32_t max_bytes;      /* capped to FXP2_MAX_RESP_BODY - sizeof(fxp2_log_resp_t) */
    uint32_t flags;          /* reserved (0) */
} fxp2_log_req_t;

_Static_assert(sizeof(fxp2_log_req_t) == 16u, "fxp2_log_req_t must be 16 bytes");

typedef struct fxp2_log_resp {
    uint64_t next_seq;       /* next byte cursor to pass on subsequent poll */
    uint64_t total_written;  /* monotonic total bytes ever written to ring */
    uint64_t dropped_bytes;  /* total bytes dropped due to ring full/contention/lag */
    uint32_t chunk_len;      /* bytes of UTF-8/ASCII log text following this header */
    uint32_t entry_count;    /* total rtos_printf invocations captured */
} fxp2_log_resp_t;

_Static_assert(sizeof(fxp2_log_resp_t) == 32u, "fxp2_log_resp_t must be 32 bytes");

/* Hardware breakpoint/watchpoint hit filter flags (packed in wp_set/bp_set `flags`):
 *   bit 0:    ONCE       (disarm after capturing first non-skipped hit snapshot)
 *   bit 1:    COUNT_ONLY (increment hit_seq only; skip wp_hits ring & full GPR snap)
 *   bits 8..31: skip_n   (skip ring & snap capture for the first skip_n hits)
 */
#define FXP2_DBG_FLAG_ONCE       (1u << 0)
#define FXP2_DBG_FLAG_COUNT_ONLY (1u << 1)
#define FXP2_DBG_SKIP_SHIFT      8u
#define FXP2_DBG_SKIP_MASK       0x00FFFFFFu

typedef struct fxp2_wp_set_req {
    uint64_t addr;           /* watched VA (aligned to width) */
    uint32_t slot;           /* hardware watchpoint slot 0..3 */
    uint32_t width;          /* 1, 2, 4, or 8 bytes */
    uint32_t mode;           /* 1=read, 2=write, 3=rw */
    uint32_t flags;          /* FXP2_DBG_FLAG_* | (skip_n << 8) */
} fxp2_wp_set_req_t;

_Static_assert(sizeof(fxp2_wp_set_req_t) == 24u, "fxp2_wp_set_req_t must be 24 bytes");

typedef struct fxp2_wp_clear_req {
    uint32_t slot;           /* 0..3, or 0xFFFFFFFF to clear all */
    uint32_t reset_hits;     /* 1 = also zero hit ring & counters */
} fxp2_wp_clear_req_t;

_Static_assert(sizeof(fxp2_wp_clear_req_t) == 8u, "fxp2_wp_clear_req_t must be 8 bytes");

typedef struct fxp2_wp_read_hdr {
    uint32_t active_mask;
    uint32_t hit_seq;
    uint32_t synced_cpu_mask;
    uint32_t hit_count;      /* number of 64 B z52_ptp_wp_hit_t following slots[4] */
    uint32_t step_total;     /* sum of single-step re-arms across CPUs 0..3 */
    uint32_t reserved;
} fxp2_wp_read_hdr_t;

_Static_assert(sizeof(fxp2_wp_read_hdr_t) == 24u, "fxp2_wp_read_hdr_t must be 24 bytes");

#define FXP2_FS_LIST_PATH_MAX       128u
#define FXP2_FS_LIST_DEFAULT_ATTR   0x37u  /* RO|HID|SYS|DIR|ARCH (all files & subdirs) */
#define FXP2_FS_ENTRY_FLAG_LFN      (1u << 0)

typedef struct fxp2_fs_list_req {
    char     dir_path[FXP2_FS_LIST_PATH_MAX]; /* NUL-terminated path, e.g. "A:\\Z52" */
    uint32_t start_index;    /* pagination offset (0-based) */
    uint32_t attr_mask;      /* 0 -> FXP2_FS_LIST_DEFAULT_ATTR (0x37) */
    uint32_t reserved[2];
} fxp2_fs_list_req_t;

_Static_assert(sizeof(fxp2_fs_list_req_t) == 144u, "fxp2_fs_list_req_t must be 144 bytes");

typedef struct fxp2_fs_list_resp_hdr {
    uint32_t total_seen;     /* entries visited before stopping (<= start_index + returned + has_more) */
    uint32_t returned;       /* number of fxp2_fs_dir_entry_t records following */
    uint32_t has_more;       /* 1 if more entries remain at start_index + returned */
    int32_t  fs_rc;          /* raw fw_fs_enum_dir return code */
    uint32_t start_index;    /* echoed start_index */
    uint32_t reserved;
} fxp2_fs_list_resp_hdr_t;

_Static_assert(sizeof(fxp2_fs_list_resp_hdr_t) == 24u, "fxp2_fs_list_resp_hdr_t must be 24 bytes");

typedef struct fxp2_fs_dir_entry {
    uint64_t size;           /* +0x00: 64-bit file size in bytes (0 for dirs) */
    uint32_t attr;           /* +0x08: FAT attribute byte (0x10 = directory) */
    uint32_t flags;          /* +0x0C: FXP2_FS_ENTRY_FLAG_* */
    char     short_name[16]; /* +0x10: NUL-terminated 8.3 short name */
    char     name[48];       /* +0x20: NUL-terminated display name (LFN or short) */
} fxp2_fs_dir_entry_t;

_Static_assert(sizeof(fxp2_fs_dir_entry_t) == 80u, "fxp2_fs_dir_entry_t must be 80 bytes");

/* High-speed bulk SD streaming commands (up to Z52_SD_CHUNK_SIZE = 256 KiB per chunk; 2x ping-pong) */
#define FXP2_FS_OPEN_MODE_RDONLY    0u
#define FXP2_FS_OPEN_MODE_REPLACE   1u
#define FXP2_FS_OPEN_FLAG_MKDIRS    (1u << 0)
#define FXP2_FS_OPEN_FLAG_PREFETCH  (1u << 1)
#define FXP2_FS_WRITE_FLAG_ASYNC    (1u << 0)

typedef struct fxp2_fs_open_req {
    char     path[FXP2_FS_LIST_PATH_MAX]; /* NUL-terminated full path, e.g. "A:\\Z52\\WL.PATCH" */
    uint32_t mode;                        /* 0=RDONLY (read-only), 1=REPLACE (write unlocked + not recording) */
    uint32_t flags;                       /* FXP2_FS_OPEN_FLAG_* */
    uint32_t reserved[2];
} fxp2_fs_open_req_t;

_Static_assert(sizeof(fxp2_fs_open_req_t) == 144u, "fxp2_fs_open_req_t must be 144 bytes");

typedef struct fxp2_fs_open_resp {
    int32_t  fd;
    uint32_t max_chunk;                   /* Z52_SD_CHUNK_SIZE (262144 B) */
    uint64_t file_size;                   /* populated for RDONLY, 0 for REPLACE */
} fxp2_fs_open_resp_t;

_Static_assert(sizeof(fxp2_fs_open_resp_t) == 16u, "fxp2_fs_open_resp_t must be 16 bytes");

typedef struct fxp2_fs_write_req {
    uint32_t chunk_len;                   /* 0..Z52_SD_CHUNK_SIZE bytes following this header */
    uint32_t flags;                       /* FXP2_FS_WRITE_FLAG_* */
    uint64_t expected_off;                /* must match camera stream offset */
} fxp2_fs_write_req_t;

_Static_assert(sizeof(fxp2_fs_write_req_t) == 16u, "fxp2_fs_write_req_t must be 16 bytes");

typedef struct fxp2_fs_write_resp {
    uint32_t written;
    uint32_t crc32;                       /* running IEEE 802.3 CRC32 */
    uint64_t new_off;
} fxp2_fs_write_resp_t;

_Static_assert(sizeof(fxp2_fs_write_resp_t) == 16u, "fxp2_fs_write_resp_t must be 16 bytes");

typedef struct fxp2_fs_read_req {
    uint32_t max_len;                     /* 1..Z52_SD_CHUNK_SIZE */
    uint32_t flags;                       /* reserved (0) */
    uint64_t reserved;
} fxp2_fs_read_req_t;

_Static_assert(sizeof(fxp2_fs_read_req_t) == 16u, "fxp2_fs_read_req_t must be 16 bytes");

typedef struct fxp2_fs_read_resp {
    uint32_t got;                         /* bytes following this header in bulk FETCH response */
    uint32_t crc32;                       /* running IEEE 802.3 CRC32 */
    uint64_t new_off;
} fxp2_fs_read_resp_t;

_Static_assert(sizeof(fxp2_fs_read_resp_t) == 16u, "fxp2_fs_read_resp_t must be 16 bytes");

typedef struct fxp2_fs_close_resp {
    int32_t  close_rc;
    uint32_t crc32;                       /* final IEEE 802.3 CRC32 of streamed bytes */
    uint64_t total_bytes;
} fxp2_fs_close_resp_t;

_Static_assert(sizeof(fxp2_fs_close_resp_t) == 16u, "fxp2_fs_close_resp_t must be 16 bytes");

typedef struct fxp2_fs_crc32_req {
    char     path[FXP2_FS_LIST_PATH_MAX]; /* NUL-terminated full path */
} fxp2_fs_crc32_req_t;

_Static_assert(sizeof(fxp2_fs_crc32_req_t) == 128u, "fxp2_fs_crc32_req_t must be 128 bytes");

typedef struct fxp2_fs_crc32_resp {
    uint64_t file_size;
    uint32_t crc32;
    int32_t  fs_rc;
} fxp2_fs_crc32_resp_t;

_Static_assert(sizeof(fxp2_fs_crc32_resp_t) == 16u, "fxp2_fs_crc32_resp_t must be 16 bytes");

typedef struct fxp2_bp_set_req {
    uint64_t addr;           /* 4B-aligned instruction VA (ROM or DRAM) */
    uint32_t slot;           /* hardware breakpoint slot 0..5 */
    uint32_t flags;          /* FXP2_DBG_FLAG_* | (skip_n << 8) */
} fxp2_bp_set_req_t;

_Static_assert(sizeof(fxp2_bp_set_req_t) == 16u, "fxp2_bp_set_req_t must be 16 bytes");

typedef struct fxp2_bp_clear_req {
    uint32_t slot;           /* 0..5, or 0xFFFFFFFF to clear all HW breakpoints */
    uint32_t reset_hits;     /* 1 = zero hit ring & snap when no WP/BP remains active */
} fxp2_bp_clear_req_t;

_Static_assert(sizeof(fxp2_bp_clear_req_t) == 8u, "fxp2_bp_clear_req_t must be 8 bytes");

typedef struct fxp2_dbg_snap_hdr {
    uint32_t active_mask;    /* bits 0..3 WP + bits 4..9 BP */
    uint32_t hit_seq;        /* monotonic total WP+BP hits */
    uint32_t synced_cpu_mask;
    uint32_t step_total;
} fxp2_dbg_snap_hdr_t;

_Static_assert(sizeof(fxp2_dbg_snap_hdr_t) == 16u, "fxp2_dbg_snap_hdr_t must be 16 bytes");

#endif /* Z52_PTP_PROTO_H */

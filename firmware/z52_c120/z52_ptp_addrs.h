#ifndef Z52_PTP_ADDRS_H
#define Z52_PTP_ADDRS_H

#include <stdint.h>
#include "z52_memory_map_gen.h"
#include "z52_fw_addrs_gen.h"

/*
 * Layer-1 verified Nikon Z5 II (C1.20) USB/PTP & RTOS Task addresses.
 *
 * Disassembly-verified against stock eg2270_0120i0.bi.
 * Used exclusively by `--profile debug` features (`features/debug/ptp_debug/`).
 */

/* ---- Stock PTP runtime globals ---- */
#define FW_PTP_SESSION_VA         0x0A04A1C03CULL /* u32 current PTP session_id (0 = closed) */
#define FW_PTP_LAST_DESC_VA       0x0A04A1C0A8ULL /* const void * cached last descriptor lookup */
#define FW_PTP_OPERATIONS_VA      0x0A04A1C8C8ULL /* { u32 count; u16 ops[]; } (capacity 0x200 B) */
#define FW_PTP_OPERATIONS_CAP     0x200u

/* ---- Stock PTP 64-byte descriptor layout (tables at 0x43F7D860 / 0x43F7DD20 / 0x43F80460) ---- */
#define FW_PTP_DESC_DIR_NONE      0u
#define FW_PTP_DESC_DIR_IN        1u              /* Device -> Host */
#define FW_PTP_DESC_DIR_OUT       2u              /* Host -> Device */

#define FW_PTP_SEND_TIMEOUT_MS    5000u

/* Standard PTP 1.1 response codes */
#define FW_PTP_RC_OK                    0x2001u
#define FW_PTP_RC_GENERAL_ERROR         0x2002u
#define FW_PTP_RC_SESSION_NOT_OPEN      0x2003u
#define FW_PTP_RC_OP_NOT_SUPPORTED      0x2005u
#define FW_PTP_RC_PARAM_NOT_SUPPORTED   0x2006u
#define FW_PTP_RC_INCOMPLETE_TRANSFER   0x2007u
#define FW_PTP_RC_DEVICE_BUSY           0x2019u
#define FW_PTP_RC_INVALID_PARAM         0x201Du

typedef struct fw_ptp_desc {
    uint32_t opcode;      /* +0x00 */
    uint32_t direction;   /* +0x04: 0=NONE, 1=IN, 2=OUT */
    uint32_t allow_nosess;/* +0x08: 1 if allowed without open session */
    uint32_t reserved0;   /* +0x0C */
    uint64_t reserved1;   /* +0x10 */
    uint64_t reserved2;   /* +0x18 */
    uint32_t (*buffer_fn)(void *ctx, void *cmd, void **out_buf, uint32_t *out_cap); /* +0x20 */
    uint32_t (*preflight_fn)(void *ctx, void *cmd);                                 /* +0x28 */
    uint32_t (*execute_fn)(void *ctx, void *cmd);                                   /* +0x30 */
    void     (*cleanup_fn)(void *ctx, void *cmd);                                   /* +0x38 */
} fw_ptp_desc_t;

_Static_assert(sizeof(fw_ptp_desc_t) == 64u, "fw_ptp_desc_t must be 64 bytes");

/* ---- Stock RTOS (SOLID-OS / TOPPERS-FMP) task creation & TCB table ---- */
/* FW_RTOS_MAX_TSKID_VA & FW_RTOS_TCB_PTR_TABLE_VA come from z52_fw_addrs_gen.h */

typedef struct fw_rtos_task_attr {
    uint32_t attr;        /* +0x00: task attributes (0 = TA_NULL) */
    uint32_t pad0;        /* +0x04 */
    uint64_t exinf;       /* +0x08: extended info / context arg passed to entry(exinf) */
    uint64_t entry;       /* +0x10: void (*entry)(uint64_t exinf) */
    uint32_t prio;        /* +0x18: task priority (higher number = lower priority) */
    uint32_t pad1;        /* +0x1C */
    uint64_t stack_bytes; /* +0x20: stack size in bytes */
    uint64_t stack;       /* +0x28: 16-byte aligned stack base VA */
    uint32_t processor;   /* +0x30: initial processor (1..4, or 0) */
    int32_t  affinity;    /* +0x34: processor affinity mask (-1 = any) */
} fw_rtos_task_attr_t;

_Static_assert(sizeof(fw_rtos_task_attr_t) == 56u, "fw_rtos_task_attr_t must be 56 bytes");

/* ---- Hard-forbidden Flash / NOR / NAND / BootROM write regions (VA & PA) ---- */
#define FW_BOOTROM_BASE           0x00000000ULL
#define FW_BOOTROM_LIMIT          0x01000000ULL
#define FW_NOR_CTRL_BASE          0x0E000000ULL
#define FW_NOR_CTRL_LIMIT         0x0E010000ULL
#define FW_NAND_CTRL_BASE         0x17800000ULL
#define FW_NAND_CTRL_LIMIT        0x17810000ULL
#define FW_NOR_FLASH_WIN_BASE     0x40000000ULL
#define FW_NOR_FLASH_WIN_LIMIT    0x50000000ULL /* covers NOR image + SNOR_USER (0x45980000..0x48000000) */

/* ---- Stock EL1 Exception Vector Table & Resident Loader Cave (BP redlines) ---- */
/* FW_STOCK_VBAR_EL1_VA, FW_LOADER_CAVE_BASE & FW_LOADER_CAVE_LIMIT come from z52_memory_map_gen.h */
#define FW_STOCK_VBAR_EL1_LIMIT   (FW_STOCK_VBAR_EL1_VA + 0x800ULL)

#endif /* Z52_PTP_ADDRS_H */

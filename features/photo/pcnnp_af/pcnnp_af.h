#ifndef Z52_FEAT_PCNNP_AF_H
#define Z52_FEAT_PCNNP_AF_H

#include <stdint.h>
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_settings.h"
#include "z52_pcnnp_addrs.h"
#include "z52_mem.h"
#include "z52_fs.h"

#define Z52_PCNNP_MAGIC             0x5A353250u  /* "Z52P" */
#define Z52_PCNNP_VERSION           1u

/* AI Subject Detection AF optimization presets (persisted in SNOR Word 2 bits 3..4) */
#define Z52_PCNNP_MODE_STOCK        0u  /* 100% stock XM6 thresholds + stock ROM PCNNP blobs */
#define Z52_PCNNP_MODE_HIGH_SENS    1u  /* Lower Animal/Vehicle/Bird/Plane thresholds (far / low-light) */
#define Z52_PCNNP_MODE_STRICT       2u  /* Higher thresholds (anti-false-lock in cluttered scenes) */
#define Z52_PCNNP_MODE_SD_HIGH_SENS 3u  /* High-Sens thresholds + SD:/Z52/PCNNP/SLOT00..09.PCN override */

/* Validation error codes for SD-card PCNNP v2.01 blobs */
#define Z52_PCNNP_ERR_OK            0u
#define Z52_PCNNP_ERR_BAD_SIZE      1u
#define Z52_PCNNP_ERR_BAD_MAGIC     2u
#define Z52_PCNNP_ERR_BAD_VER       3u
#define Z52_PCNNP_ERR_WORK_OVERFLOW 4u
#define Z52_PCNNP_ERR_SHAPE_MISMATCH 5u
#define Z52_PCNNP_ERR_IO_FAIL       6u
#define Z52_PCNNP_ERR_NO_NPU_POOL   7u

typedef struct z52_pcnnp_af_state {
    uint32_t magic;                 /* +0x000: Z52_PCNNP_MAGIC (0x5A353250) */
    uint32_t version;               /* +0x004: Z52_PCNNP_VERSION (1) */
    uint32_t mode;                  /* +0x008: 0=Stock, 1=High-Sens, 2=Strict, 3=SD+High-Sens */
    uint32_t applied_mode;          /* +0x00C: currently applied XM6 threshold mode */
    uint32_t persist_loaded;        /* +0x010: 1 once SNOR mode synced */
    uint32_t xm6_elf_loaded;        /* +0x014: 1 once XM6 AI ELF (0x417998E0) observed */
    uint32_t xm6_backup_ready;      /* +0x018: 1 once stock XM6 threshold tables backed up */
    uint32_t xm6_patch_count;       /* +0x01C: cumulative live XM6 threshold updates */
    uint32_t xm6_foreign;           /* +0x020: non-zero if XM6 DRAM signature unexpected */
    uint32_t pcnnp_load_calls;      /* +0x024: number of 0x40C9B680 loader hooks observed */
    uint32_t sd_scan_done;          /* +0x028: 1 once SD:/Z52/PCNNP scanned for current mount_gen */
    uint32_t sd_rescan_req;         /* +0x02C: set to 1 to force re-scan / reload from SD */
    uint32_t sd_last_mount_gen;     /* +0x030: last scanned SD mount generation */
    uint32_t sd_loaded_mask;        /* +0x034: bitmask of slots 0..9 currently overridden from SD */
    uint32_t sd_reject_mask;        /* +0x038: bitmask of slots 0..9 rejected by validator */
    uint32_t last_error;            /* +0x03C: Z52_PCNNP_ERR_* */
    uint32_t force_apply;           /* +0x040: 1 = allow QEMU/ctl testing without XM6 ELF hook */
    uint32_t sd_restore_pending;    /* +0x044: 1 if Mode 3 left active SD blobs awaiting next pcnnp_load */
    uint64_t xm6_animal_eff_va;     /* +0x048: resolved A53 DRAM VA for Animal ClassEffectiveTh */
    uint64_t xm6_vehicle_eff_va;    /* +0x050: resolved A53 DRAM VA for Vehicle ClassEffectiveTh */
    /* Exact stock backups of CEVA-XM6 AI post-processing threshold tables */
    int16_t  stock_animal_eff[FW_XM6_ANIMAL_EFF_TH_CNT];   /* 20 B */
    int16_t  stock_animal_ref[FW_XM6_ANIMAL_REF_TH_CNT];   /* 20 B */
    uint32_t stock_animal_th[FW_XM6_ANIMAL_THRESH_CNT];    /* 12 B (IEEE-754 float bits) */
    int16_t  stock_vehicle_eff[FW_XM6_VEHICLE_EFF_TH_CNT]; /* 16 B */
    int16_t  stock_vehicle_ref[FW_XM6_VEHICLE_REF_TH_CNT]; /* 16 B */
    uint32_t stock_vehicle_th[FW_XM6_VEHICLE_THRESH_CNT];  /* 12 B (IEEE-754 float bits) */
    /* Per-CPU before->after handoff for xm6_elf_load */
    uint8_t  xm6_elf_is_ai[4];      /* +0x0B8 */
    uint32_t sd_slot_bytes[FW_PCNNP_SLOT_COUNT]; /* +0x0BC..+0x0E3: loaded custom size per slot */
} z52_pcnnp_af_state_t;

_Static_assert(sizeof(z52_pcnnp_af_state_t) <= 512u, "z52_pcnnp_af_state_t must fit in 512 B");

#include "z52_ram_slots.h"
#ifndef Z52_RAM_PCNNP_AF_VA
#error "Z52_RAM_PCNNP_AF_VA missing from z52_ram_slots.h (BuildPlan RAM allocation required)"
#endif
#ifdef Z52_RAM_PCNNP_AF_SIZE
_Static_assert(sizeof(z52_pcnnp_af_state_t) <= Z52_RAM_PCNNP_AF_SIZE,
               "z52_pcnnp_af_state_t exceeds allocated RAM slot");
#endif
#define Z52_PCNNP_AF_STATE_VA Z52_RAM_PCNNP_AF_VA

static inline volatile z52_pcnnp_af_state_t *z52_pcnnp_af_state(void) {
    return (volatile z52_pcnnp_af_state_t *)(uintptr_t)Z52_PCNNP_AF_STATE_VA;
}

/* External stock firmware DMA & cache clean helpers (linked via FW_FUNCS) */
extern void fw_pcnnp_dma(uint32_t ch, uint64_t dst, uint64_t src, uint32_t len);
extern void fw_pcnnp_dcache_clean(uint64_t va, uint32_t len);

/* Pure validator for PCNNP v2.01 binary headers (host-testable & zero-heap) */
uint32_t z52_pcnnp_validate_header(
    const uint8_t *stock_hdr, uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr, uint32_t cand_hdr_len,
    uint32_t cand_file_size);

/* Pure CEVA-XM6 threshold preset applicator (returns 1 if applied, 0 if foreign/skipped) */
uint32_t z52_pcnnp_apply_xm6_tables(volatile z52_pcnnp_af_state_t *st, uint32_t mode);

/* Lifecycle & menu entry points */
void     z52_pcnnp_init(void);
void     z52_pcnnp_tick(void);
uint32_t z52_pcnnp_menu_get(void);
void     z52_pcnnp_menu_pick(uint32_t idx);

/* ROM hook callbacks (Slots 78 & 79) */
void z52_pcnnp_load_before(uint64_t *regs);
void z52_pcnnp_load_after(uint64_t *regs);
void z52_pcnnp_xm6_elf_before(uint64_t *regs);
void z52_pcnnp_xm6_elf_after(uint64_t *regs);

#endif /* Z52_FEAT_PCNNP_AF_H */

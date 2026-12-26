#ifndef Z52_FEAT_PCNNP_AF_H
#define Z52_FEAT_PCNNP_AF_H

#include <stddef.h>
#include <stdint.h>

#include "fw_api.h"
#include "z52_gate.h"
#include "z52_settings.h"
#include "z52_pcnnp_addrs.h"
#include "z52_mem.h"
#include "z52_fs.h"
#include "z52_rtos.h"
#include "z52_cam_state.h"

#define Z52_PCNNP_MAGIC              0x5A353250u
#define Z52_PCNNP_VERSION            3u

/*
 * SNOR Word 2, bits 3..4. Keep this encoding stable.
 * applied_mode represents the effective XM6 threshold mode only.
 */
#define Z52_PCNNP_MODE_STOCK         0u
#define Z52_PCNNP_MODE_HIGH_SENS     1u
#define Z52_PCNNP_MODE_STRICT        2u
#define Z52_PCNNP_MODE_SD_STOCK      3u

/*
 * Verification-only by default.
 *
 * A nonzero latch is an explicit assertion by the integration environment
 * that NPU access is quiesced for the complete commit/rollback operation.
 * The loader hook alone does not establish that guarantee.
 */
#ifndef Z52_PCNNP_ALLOW_LIVE_NPU_WRITE
#define Z52_PCNNP_ALLOW_LIVE_NPU_WRITE 0u
#endif

#define Z52_PCNNP_Z8M1_MAGIC         0x314D385Au
#define Z52_PCNNP_Z8M1_VERSION       1u
#define Z52_PCNNP_Z8M1_HEADER_SIZE   0x40u

#define Z52_PCNNP_ERR_OK             0u
#define Z52_PCNNP_ERR_BAD_SIZE       1u
#define Z52_PCNNP_ERR_BAD_MAGIC      2u
#define Z52_PCNNP_ERR_BAD_VER        3u
#define Z52_PCNNP_ERR_WORK_OVERFLOW  4u
#define Z52_PCNNP_ERR_SHAPE_MISMATCH 5u
#define Z52_PCNNP_ERR_IO_FAIL        6u
#define Z52_PCNNP_ERR_NO_NPU_POOL    7u
#define Z52_PCNNP_ERR_BAD_CRC        8u
#define Z52_PCNNP_ERR_NOT_QUIESCED   9u
#define Z52_PCNNP_ERR_NO_DMA_CH      10u
#define Z52_PCNNP_ERR_BAD_PADDING    11u
#define Z52_PCNNP_ERR_ROLLBACK_FAIL  12u
#define Z52_PCNNP_ERR_RECORDING      13u

typedef struct z52_pcnnp_af_state {
    uint32_t magic;                 /* +0x000 */
    uint32_t version;               /* +0x004 */
    uint32_t mode;                  /* +0x008 */
    uint32_t applied_mode;          /* +0x00C */
    uint32_t persist_loaded;        /* +0x010 */
    uint32_t xm6_elf_loaded;        /* +0x014 */
    uint32_t xm6_backup_ready;      /* +0x018 */
    uint32_t xm6_patch_count;       /* +0x01C */
    uint32_t xm6_foreign;           /* +0x020 */
    uint32_t pcnnp_load_calls;      /* +0x024 */
    uint32_t sd_scan_done;          /* +0x028 */
    uint32_t sd_rescan_req;         /* +0x02C */
    uint32_t sd_last_mount_gen;     /* +0x030 */
    uint32_t sd_loaded_mask;        /* +0x034 */
    uint32_t sd_reject_mask;        /* +0x038 */
    uint32_t last_error;            /* +0x03C */
    uint32_t force_apply;           /* +0x040 */
    uint32_t sd_restore_pending;    /* +0x044 */

    uint64_t xm6_animal_eff_va;     /* +0x048 */
    uint64_t xm6_vehicle_eff_va;    /* +0x050 */

    int16_t stock_animal_eff[FW_XM6_ANIMAL_EFF_TH_CNT];  /* +0x058 */
    int16_t stock_animal_ref[FW_XM6_ANIMAL_REF_TH_CNT];  /* +0x06C */
    uint32_t stock_animal_th[FW_XM6_ANIMAL_THRESH_CNT];  /* +0x080 */
    int16_t stock_vehicle_eff[FW_XM6_VEHICLE_EFF_TH_CNT]; /* +0x08C */
    int16_t stock_vehicle_ref[FW_XM6_VEHICLE_REF_TH_CNT]; /* +0x09C */
    uint32_t stock_vehicle_th[FW_XM6_VEHICLE_THRESH_CNT]; /* +0x0AC */

    uint8_t xm6_elf_is_ai[4];                     /* +0x0B8 */
    uint32_t sd_slot_bytes[FW_PCNNP_SLOT_COUNT];  /* +0x0BC */

    uint32_t allow_npu_write;       /* +0x0E4 */
    uint32_t sd_verified_mask;      /* +0x0E8 */
    uint32_t sd_corrupt_mask;       /* +0x0EC */
    uint32_t xm6_busy;              /* +0x0F0 */

    uint8_t sd_slot_err[FW_PCNNP_SLOT_COUNT];     /* +0x0F4 */
    uint8_t xm6_reload_pending;     /* +0x0FE */
    uint8_t sd_busy;                /* +0x0FF */

    uint32_t load_step_before[4];   /* +0x100 */
    uint8_t load_step_valid[4];     /* +0x110 */
    uint32_t pcnnp_load_completed;  /* +0x114 */
    uint32_t load_step_skips;       /* +0x118 */
    uint32_t sd_rec_skips;          /* +0x11C */
} z52_pcnnp_af_state_t;

_Static_assert(FW_PCNNP_SLOT_COUNT == 10u, "PCNNP state ABI requires ten slots");
_Static_assert(sizeof(z52_pcnnp_af_state_t) == 288u,
               "Unexpected PCNNP state ABI size");
_Static_assert(sizeof(z52_pcnnp_af_state_t) <= 512u,
               "z52_pcnnp_af_state_t must fit in 512 B");

#define PCNNP_OFFSET_CHECK(member, offset) \
    _Static_assert(offsetof(z52_pcnnp_af_state_t, member) == (offset), \
                   "PCNNP state offset mismatch: " #member)

PCNNP_OFFSET_CHECK(magic, 0x000u);
PCNNP_OFFSET_CHECK(version, 0x004u);
PCNNP_OFFSET_CHECK(mode, 0x008u);
PCNNP_OFFSET_CHECK(applied_mode, 0x00Cu);
PCNNP_OFFSET_CHECK(persist_loaded, 0x010u);
PCNNP_OFFSET_CHECK(xm6_elf_loaded, 0x014u);
PCNNP_OFFSET_CHECK(xm6_backup_ready, 0x018u);
PCNNP_OFFSET_CHECK(xm6_patch_count, 0x01Cu);
PCNNP_OFFSET_CHECK(xm6_foreign, 0x020u);
PCNNP_OFFSET_CHECK(pcnnp_load_calls, 0x024u);
PCNNP_OFFSET_CHECK(sd_scan_done, 0x028u);
PCNNP_OFFSET_CHECK(sd_rescan_req, 0x02Cu);
PCNNP_OFFSET_CHECK(sd_last_mount_gen, 0x030u);
PCNNP_OFFSET_CHECK(sd_loaded_mask, 0x034u);
PCNNP_OFFSET_CHECK(sd_reject_mask, 0x038u);
PCNNP_OFFSET_CHECK(last_error, 0x03Cu);
PCNNP_OFFSET_CHECK(force_apply, 0x040u);
PCNNP_OFFSET_CHECK(sd_restore_pending, 0x044u);
PCNNP_OFFSET_CHECK(xm6_animal_eff_va, 0x048u);
PCNNP_OFFSET_CHECK(xm6_vehicle_eff_va, 0x050u);
PCNNP_OFFSET_CHECK(stock_animal_eff, 0x058u);
PCNNP_OFFSET_CHECK(stock_animal_ref, 0x06Cu);
PCNNP_OFFSET_CHECK(stock_animal_th, 0x080u);
PCNNP_OFFSET_CHECK(stock_vehicle_eff, 0x08Cu);
PCNNP_OFFSET_CHECK(stock_vehicle_ref, 0x09Cu);
PCNNP_OFFSET_CHECK(stock_vehicle_th, 0x0ACu);
PCNNP_OFFSET_CHECK(xm6_elf_is_ai, 0x0B8u);
PCNNP_OFFSET_CHECK(sd_slot_bytes, 0x0BCu);
PCNNP_OFFSET_CHECK(allow_npu_write, 0x0E4u);
PCNNP_OFFSET_CHECK(sd_verified_mask, 0x0E8u);
PCNNP_OFFSET_CHECK(sd_corrupt_mask, 0x0ECu);
PCNNP_OFFSET_CHECK(xm6_busy, 0x0F0u);
PCNNP_OFFSET_CHECK(sd_slot_err, 0x0F4u);
PCNNP_OFFSET_CHECK(xm6_reload_pending, 0x0FEu);
PCNNP_OFFSET_CHECK(sd_busy, 0x0FFu);
PCNNP_OFFSET_CHECK(load_step_before, 0x100u);
PCNNP_OFFSET_CHECK(load_step_valid, 0x110u);
PCNNP_OFFSET_CHECK(pcnnp_load_completed, 0x114u);
PCNNP_OFFSET_CHECK(load_step_skips, 0x118u);
PCNNP_OFFSET_CHECK(sd_rec_skips, 0x11Cu);

#undef PCNNP_OFFSET_CHECK

#include "z52_ram_slots.h"

#ifndef Z52_RAM_PCNNP_AF_VA
#error "Z52_RAM_PCNNP_AF_VA missing from z52_ram_slots.h"
#endif

#ifdef Z52_RAM_PCNNP_AF_SIZE
_Static_assert(sizeof(z52_pcnnp_af_state_t) <= Z52_RAM_PCNNP_AF_SIZE,
               "z52_pcnnp_af_state_t exceeds allocated RAM slot");
#endif

#define Z52_PCNNP_AF_STATE_VA Z52_RAM_PCNNP_AF_VA

static inline volatile z52_pcnnp_af_state_t *z52_pcnnp_af_state(void) {
    return (volatile z52_pcnnp_af_state_t *)(uintptr_t)Z52_PCNNP_AF_STATE_VA;
}

extern void fw_pcnnp_dma(
    uint32_t ch, uint64_t dst, uint64_t src, uint32_t len);
extern void fw_pcnnp_dcache_clean(uint64_t va, uint32_t len);

/* Incremental CRC uses zlib-compatible, finalized input and output values. */
uint32_t z52_pcnnp_crc32_update(
    uint32_t crc, const uint8_t *buf, uint32_t len);

uint32_t z52_pcnnp_crc32(const uint8_t *buf, uint32_t len);

uint32_t z52_pcnnp_validate_header(
    const uint8_t *stock_hdr,
    uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr,
    uint32_t cand_hdr_len,
    uint32_t cand_file_size);

uint32_t z52_pcnnp_validate_z8m1_header(
    const uint8_t *stock_hdr,
    uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr,
    uint32_t cand_hdr_len,
    uint32_t cand_file_size,
    uint32_t *out_payload_len,
    uint32_t *out_payload_crc,
    uint32_t *out_stock_hdr_end,
    uint32_t *out_stock_tot);

uint32_t z52_pcnnp_apply_xm6_tables(
    volatile z52_pcnnp_af_state_t *st, uint32_t mode);

void z52_pcnnp_init(void);
void z52_pcnnp_tick(void);
uint32_t z52_pcnnp_menu_get(void);
void z52_pcnnp_menu_pick(uint32_t idx);

void z52_pcnnp_load_before(uint64_t *regs);
void z52_pcnnp_load_after(uint64_t *regs);
void z52_pcnnp_xm6_elf_before(uint64_t *regs);
void z52_pcnnp_xm6_elf_after(uint64_t *regs);

#endif /* Z52_FEAT_PCNNP_AF_H */

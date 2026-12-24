#ifndef Z52_MMU_ADDRS_H
#define Z52_MMU_ADDRS_H

#include "z52_fw_addrs_gen.h"

/*
 * Nikon Z5 II (C1.20) verified AArch64 MMU address map & LiveView Display Driver
 * geometry constants (Layer 1 target definitions).
 *
 * Verified from local/dumps/pt_head.bin, local/dumps/page_tables.bin, and MAIR_EL1 @ 0x401606D0
 * (= 0x00000044ffbb0400: AttrIndx=3 -> 0xFF Normal WB-RWA, AttrIndx=4 -> 0x44 Normal NC):
 *
 *   Image Bank DRAM (BUFFER_EXT, 3 GiB, PA 0x08_4000_0000..0x08_FFFF_FFFF):
 *     - L1[32]     0x08_0000_0000..0x08_3FFF_FFFF : UNMAPPED
 *     - L1[33..35] 0x08_4000_0000..0x08_FFFF_FFFF : Normal Non-Cacheable (AttrIndx=4)
 *     - L1[36..39] 0x09_0000_0000..0x09_FFFF_FFFF : UNMAPPED
 *     - L1[48]     0x0C_0000_0000..0x0C_3FFF_FFFF : UNMAPPED
 *     - L1[49..51] 0x0C_4000_0000..0x0C_FFFF_FFFF : Normal Write-Back Cacheable (AttrIndx=3)
 *     - L1[52..55] 0x0D_0000_0000..0x0D_FFFF_FFFF : UNMAPPED
 *
 *   System DRAM (1 GiB, PA 0x0A_0000_0000..0x0A_3FFF_FFFF):
 *     - L1[40]     0x0A_0000_0000..0x0A_3FFF_FFFF : L2 mixed (0x0A_1940_0000..0x0A_3FFF_FFFF NC)
 *     - L1[41..47] 0x0A_4000_0000..0x0B_FFFF_FFFF : UNMAPPED
 *     - L1[56]     0x0E_0000_0000..0x0E_3FFF_FFFF : Normal Write-Back Cacheable (AttrIndx=3, flat 1 GiB)
 *     - L1[57..63] 0x0E_4000_0000..0x0F_FFFF_FFFF : UNMAPPED
 *
 *   Cacheable alias offset (matches ROM 0x41156444 / 0x4115645C): +0x4_0000_0000ULL.
 */

#define FW_MMU_CACHE_ALIAS_OFFSET  0x400000000ULL

/* Mapped Image Bank DRAM (L1[33..35] NC <-> L1[49..51] WB Cacheable, 3 GiB) */
#define FW_MMU_IMG_PA_BASE         0x0840000000ULL
#define FW_MMU_IMG_PA_LIMIT        0x0900000000ULL
#define FW_MMU_IMG_CACHE_BASE      0x0C40000000ULL
#define FW_MMU_IMG_CACHE_LIMIT     0x0D00000000ULL

/* Mapped System DRAM (L1[40] mixed <-> L1[56] WB Cacheable, 1 GiB) */
#define FW_MMU_SYS_PA_BASE         0x0A00000000ULL
#define FW_MMU_SYS_PA_LIMIT        0x0A40000000ULL
#define FW_MMU_SYS_CACHE_BASE      0x0E00000000ULL
#define FW_MMU_SYS_CACHE_LIMIT     0x0E40000000ULL

/* LiveView Display Driver struct (0x0A02F8DE40) crop & geometry fields (verified 0x402D9094) */
#define FW_DISP_DRV_CROP_X0_VA     0x0A02F8E144ULL /* u16: active crop left (DISP +0x274, even) */
#define FW_DISP_DRV_CROP_Y0_VA     0x0A02F8E146ULL /* int16_t: active crop top (row offset) */
#define FW_DISP_DRV_CROP_X1_VA     0x0A02F8E148ULL /* u16: active crop right (crop_w = x1 - x0) */
#define FW_DISP_DRV_CROP_Y1_VA     0x0A02F8E14AULL /* u16: active crop bottom (crop_h = y1 - y0) */

/* C1.20 40cda350..364 builds the node ring, 40cda740..7d4 rotates it.
 * FW_LV_QUEUE_VA & FW_LV_RELEASE_FN are generated into z52_fw_addrs_gen.h. */
#define FW_LV_QUEUE_STRIDE         0xA70u
#define FW_LV_QUEUE_FIRST          0x1E0u
#define FW_LV_QUEUE_NODE_SIZE      0xB8u
#define FW_LV_QUEUE_PREV           0xA60u

/* Frame descriptor (x0 at 0x402D9094) offsets & format codes (table 0x416808E0) */
#define FW_LV_DESC_MIN_SIZE        0x120ULL
#define FW_LV_DESC_FMT_OFF         0x000ULL        /* u32: format index */
#define FW_LV_DESC_Y_VA_OFF        0x108ULL        /* u64: Y plane base address */
#define FW_LV_DESC_UV_VA_OFF       0x110ULL        /* u64: UV plane base address */
#define FW_LV_FMT_NV16_8BIT        3u              /* DISP +0x200 = 3: 8-bit 4:2:2 semi-planar */
#define FW_LV_FMT_NV12_8BIT        4u              /* DISP +0x200 = 4: 8-bit 4:2:0 semi-planar */
#define FW_LV_FMT_NV12_10BIT       5u              /* DISP +0x200 = 7: 10-bit 4:2:0 (NOT 8-bit) */

#endif /* Z52_MMU_ADDRS_H */

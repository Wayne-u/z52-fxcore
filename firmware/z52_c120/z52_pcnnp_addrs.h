#ifndef Z52_PCNNP_ADDRS_H
#define Z52_PCNNP_ADDRS_H

#include <stdint.h>

/*
 * Nikon Z5 II C1.20 PCNNP AI Subject Detection and CEVA-XM6 CDNN
 * post-processing addresses.
 *
 * Stock image: local/unpacked_z52/eg2270_0120i0.bi
 *
 * Ten PCNNP v2.01 model blobs are loaded into NPU DRAM by
 * 0x40C9B680 via DMA 0x40CABFB8 and cache clean 0x40D30C4C.
 *
 * The CEVA-XM6 AI ELF at 0x417998E0 is loaded by 0x40C92E64.
 * XM6 virtual addresses are translated using MMU slot 0x60.
 */

/* PCNNP model descriptor and status tables. */
#define FW_PCNNP_TABLE_VA           0x0A02813840ULL
#define FW_PCNNP_TABLE_STRIDE       0x18u
#define FW_PCNNP_STATUS_VA          0x0A02813930ULL
#define FW_PCNNP_STATUS_STRIDE      0x14u
#define FW_PCNNP_SLOT_COUNT         10u

/* Runtime NPU DRAM pool and DMA channel configuration. */
#define FW_PCNNP_NPU_BASE_PTR_VA    0x0A02FBD798ULL
#define FW_PCNNP_NPU_CFG_PTR_VA     0x0A02FBD818ULL
#define FW_PCNNP_LOADER_STEP_VA     0x0A02FBD820ULL
#define FW_PCNNP_LOADER_STEP_DONE   15u
#define FW_PCNNP_DMA_CH_TBL_PTR_VA  0x0A02C17010ULL
#define FW_PCNNP_DMA_CH_INDEX       2u
#define FW_PCNNP_DMA_CH_BIAS        0x1BFu

/* PCNNP v2.01 binary header constants. */
#define FW_PCNNP_MAGIC_LO           0x4E4E4350u
#define FW_PCNNP_MAGIC_HI           0x00000050u
#define FW_PCNNP_HDR_SIZE           0x48u
#define FW_PCNNP_VERSION            0x0201u

/* CEVA-XM6 AI ELF and VA-to-DRAM translation table. */
#define FW_XM6_ELF_AI_ROM_VA        0x417998E0ULL
#define FW_XM6_MMU_TBL_VA           0x0A02814940ULL
#define FW_XM6_MMU_SLOT_EXT         0x60u
#define FW_XM6_MMU_ENTRY_STRIDE     0x18u
#define FW_XM6_DRAM_WIN_LO          0x0A01800000ULL
#define FW_XM6_DRAM_WIN_HI          0x0A02800000ULL

/* Animal and Bird detection tables. */
#define FW_XM6_ANIMAL_EFF_TH_VA     0x421F17A8u
#define FW_XM6_ANIMAL_EFF_TH_CNT    10u
#define FW_XM6_ANIMAL_REF_TH_VA     0x421F17BCu
#define FW_XM6_ANIMAL_REF_TH_CNT    10u
#define FW_XM6_ANIMAL_THRESH_VA     0x421F17D0u
#define FW_XM6_ANIMAL_THRESH_CNT    3u
#define FW_XM6_ANIMAL_TBL_BYTES     52u

/* Vehicle and Airplane detection tables. */
#define FW_XM6_VEHICLE_EFF_TH_VA    0x421FD388u
#define FW_XM6_VEHICLE_EFF_TH_CNT   8u
#define FW_XM6_VEHICLE_REF_TH_VA    0x421FD398u
#define FW_XM6_VEHICLE_REF_TH_CNT   8u
#define FW_XM6_VEHICLE_THRESH_VA    0x421FD3A8u
#define FW_XM6_VEHICLE_THRESH_CNT   3u
#define FW_XM6_VEHICLE_TBL_BYTES    44u

/* Verified ROM function addresses. */
#define FW_PCNNP_FN_LOAD            0x40C9B680ULL
#define FW_PCNNP_FN_DMA             0x40CABFB8ULL
#define FW_PCNNP_FN_DCACHE_CLEAN    0x40D30C4CULL
#define FW_XM6_FN_ELF_LOAD          0x40C92E64ULL
#define FW_XM6_FN_VA_TO_DRAM        0x40CB8EE4ULL

#endif /* Z52_PCNNP_ADDRS_H */

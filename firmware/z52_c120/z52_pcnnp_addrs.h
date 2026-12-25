#ifndef Z52_PCNNP_ADDRS_H
#define Z52_PCNNP_ADDRS_H

#include <stdint.h>

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) PCNNP AI Subject Detection
 * & CEVA-XM6 CDNN post-processing addresses.
 *
 * Verified directly against stock local/unpacked_z52/eg2270_0120i0.bi:
 *   - 10 PCNNP v2.01 neural network blobs (0x42040000..0x428D0000) loaded into
 *     NPU DRAM by 0x40C9B680 via DMA 0x40CABFB8 + cache clean 0x40D30C4C.
 *   - Unstripped CEVA-XM6 AI ELF at 0x417998E0 loaded into XM6 DRAM by
 *     0x40C92E64 (via XM6->A53 VA table at 0x0A02814940, slot 0x60).
 */

/* ---- PCNNP v2.01 Model Descriptor Table (.data, 10 slots, stride 0x18) ---- */
#define FW_PCNNP_TABLE_VA           0x0A02813840ULL  /* [i]: {u64 src_va, u64 end_va, u32 len, u32 pad} */
#define FW_PCNNP_TABLE_STRIDE       0x18u
#define FW_PCNNP_STATUS_VA          0x0A02813930ULL  /* [i]: {u32 id, u32 sub, u32 type, u32 idx, u32 loaded} */
#define FW_PCNNP_STATUS_STRIDE      0x14u
#define FW_PCNNP_SLOT_COUNT         10u

/* Runtime NPU DRAM destination pool pointers read by 0x40C9B680 */
#define FW_PCNNP_NPU_BASE_PTR_VA    0x0A02FBD798ULL  /* *(uint64_t*) = NPU model DRAM base */
#define FW_PCNNP_NPU_CFG_PTR_VA     0x0A02FBD818ULL  /* *(uint64_t*) -> +0x80 u32 = PCNNP sub-pool offset */
#define FW_PCNNP_LOADER_STEP_VA     0x0A02FBD820ULL  /* u32: current step counter (0..15) in 0x40C9B680 */
#define FW_PCNNP_DMA_CH_TBL_PTR_VA  0x0A02C17010ULL  /* *(uint32_t**) -> [2] - 0x1BF = runtime DMA channel (0x40C00500) */
#define FW_PCNNP_DMA_CH_INDEX       2u
#define FW_PCNNP_DMA_CH_BIAS        0x1BFu

/* PCNNP v2.01 binary header constants */
#define FW_PCNNP_MAGIC_LO           0x4E4E4350u      /* "PCNN" */
#define FW_PCNNP_MAGIC_HI           0x00000050u      /* "P\0\0\0" */
#define FW_PCNNP_HDR_SIZE           0x48u
#define FW_PCNNP_VERSION            0x0201u

/* ---- CEVA-XM6 AI ELF & VA->DRAM Translation Table (.data) ---- */
#define FW_XM6_ELF_AI_ROM_VA        0x417998E0ULL    /* Unstripped XM6 AI ELF (CAnimal/CVehicleDetectionApi) */
#define FW_XM6_MMU_TBL_VA           0x0A02814940ULL  /* 0xC1 entries x 0x18B: {u32 ?, u32 xm6_base, u64 dram_base, u16 mb} */
#define FW_XM6_MMU_SLOT_EXT         0x60u            /* External DRAM window used by 0x40C92F40 */
#define FW_XM6_MMU_ENTRY_STRIDE     0x18u
#define FW_XM6_DRAM_WIN_LO          0x0A01800000ULL  /* Verified valid XM6 DRAM bounds in 0x40C92EC0 */
#define FW_XM6_DRAM_WIN_HI          0x0A02800000ULL

/* ---- Unstripped CEVA-XM6 AI Detection Post-Process Tables (XM6 Virtual Addresses) ---- */
/* Animal / Bird Detection (10 classes) */
#define FW_XM6_ANIMAL_EFF_TH_VA     0x421F17A8u      /* int16_t[10]: stock {941,941,801,801,801,801,941,941,801,801} */
#define FW_XM6_ANIMAL_EFF_TH_CNT    10u
#define FW_XM6_ANIMAL_REF_TH_VA     0x421F17BCu      /* int16_t[10]: stock {300 x 10} */
#define FW_XM6_ANIMAL_REF_TH_CNT    10u
#define FW_XM6_ANIMAL_THRESH_VA     0x421F17D0u      /* float[3]:    stock {0.3f, 0.5f, 0.8f} */
#define FW_XM6_ANIMAL_THRESH_CNT    3u

/* Vehicle / Airplane Detection (8 classes) */
#define FW_XM6_VEHICLE_EFF_TH_VA    0x421FD388u      /* int16_t[8]:  stock {981 x 8} */
#define FW_XM6_VEHICLE_EFF_TH_CNT   8u
#define FW_XM6_VEHICLE_REF_TH_VA    0x421FD398u      /* int16_t[8]:  stock {300 x 8} */
#define FW_XM6_VEHICLE_REF_TH_CNT   8u
#define FW_XM6_VEHICLE_THRESH_VA    0x421FD3A8u      /* float[3]:    stock {0.3f, 0.5f, 0.8f} */
#define FW_XM6_VEHICLE_THRESH_CNT   3u

/* ---- Verified ROM function addresses (reference) ---- */
#define FW_PCNNP_FN_LOAD            0x40C9B680ULL    /* BL callers: 0x40C9ADB8, 0x40C9B580 */
#define FW_PCNNP_FN_DMA             0x40CABFB8ULL    /* (ch=x0, dst=x1, src=x2, len=w3) */
#define FW_PCNNP_FN_DCACHE_CLEAN    0x40D30C4CULL    /* (addr=x0, len=w1) */
#define FW_XM6_FN_ELF_LOAD          0x40C92E64ULL    /* BL caller: 0x40C92CC4 (with x0=0x417998E0) */
#define FW_XM6_FN_VA_TO_DRAM        0x40CB8EE4ULL    /* int (slot=w0, xm6_va=w1, uint64_t *out=x2) */

#endif /* Z52_PCNNP_ADDRS_H */

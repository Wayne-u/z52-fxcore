#ifndef Z52_H265_OG_ADDRS_H
#define Z52_H265_OG_ADDRS_H

#include <stdint.h>

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) H.265 3:2 OpenGate (3840x2560)
 * firmware target addresses, pool descriptors, and settings VAs.
 *
 * Verified directly against stock local/unpacked_z52/eg2270_0120i0.bi
 * (1-to-1 structural counterpart of z63patch/open_gate_hevc.c).
 */

/* ---- Movie settings & Video File Type RAM words (.data / Group 0x0F) ---- */
#define FW_HV_VIDEO_FILE_TYPE_VA    0x0A03EA2360ULL  /* 0x06000F06: 2=H.265 8-bit, 3=H.265 10-bit */
#ifndef FW_OG_SHOOT_MODE_VA
#define FW_OG_SHOOT_MODE_VA         0x0A03EB4A24ULL  /* 0x0200068E: 0=Photo, 1=Movie (FW_DATA.SHOOT_MODE_VA) */
#endif
#define FW_HV_SIZE8_VA              0x0A03EA2444ULL  /* 0x07000F3F: H.265 8-bit size (2=UHD) */
#define FW_HV_RATE8_VA              0x0A03EA2448ULL  /* 0x07000F40: H.265 8-bit rate (6=30p,7=25p,8=24p) */
#define FW_HV_SIZE10_VA             0x0A03EA244CULL  /* 0x07000F41: H.265 10-bit size (2=UHD) */
#define FW_HV_RATE10_VA             0x0A03EA2450ULL  /* 0x07000F42: H.265 10-bit rate (6=30p,7=25p,8=24p) */
#define FW_HV_IMG_AREA_VA           0x0A03EA2358ULL  /* 0x07000F04: Video image area (0=FX, 1=DX) */
#define FW_HV_EVR_VA                0x0A03EA23FCULL  /* 0x07000F2D: Electronic VR (0=OFF, 1=ON) */
#define FW_HV_HIRES_ZOOM_VA         0x0A03EA25D0ULL  /* 0x06000F5E: Hi-Res Zoom (0=OFF, 1=ON) */

#define FW_HV_VFT_H265_8BIT         2u
#define FW_HV_VFT_H265_10BIT        3u
#define FW_HV_SIZE_UHD              2u
#define FW_HV_IMG_AREA_FX           0u
#define FW_HV_CFG_AREA_FX           2u               /* Movie cfg +0x08 resolved area: 2=FX, 3=DX */

/* ---- Mode-2 Image Bank Pool 0x50 (HEVC bitstream ring) & Pool 0x49 (input surfaces) ---- */
#define FW_HV_MODE_VA               0x0A0408F4D0ULL  /* Active Image Bank layout mode (2=Movie) */
#define FW_HV_TABLE2_VA             0x0A0408F0C8ULL  /* Pointer to Mode-2 layout table (0x0A02982AD8) */
#define FW_HV_BASE_WORD_VA          0x0A0408F360ULL  /* 0x0A0408F0E0 + 0x280: Pool 0x50 DRAM base */
#define FW_HV_FLAG_VA               0x0A0408F603ULL  /* 0x0A0408F5F0 + 0x13: Pool 0x50 reserved flag */
#define FW_HV_HANDLE_VA             0x0A0408F658ULL  /* 0x0A0408F60C + 0x4C: Pool 0x50 handle */
#define FW_HV_POOL50_VA             0x0A032D6FE8ULL  /* 0x0A032D4CE8 + 0x50 * 0x70: Pool 0x50 table */

#define FW_HV_REC49_AT              0x248u           /* Mode-2 table offset for Pool 0x49 */
#define FW_HV_REC49_VA              0x0A02B47578ULL  /* Pool 0x49 descriptor (slot=0xFC0000, cnt=42) */
#define FW_HV_REC50_AT              0x280u           /* Mode-2 table offset for Pool 0x50 */
#define FW_HV_REC50_VA              0x0A02B476B8ULL  /* Pool 0x50 descriptor (total=0x31C0400) */
#define FW_HV_SLOT_WORD_VA          (FW_HV_REC50_VA + 8ULL) /* 0x0A02B476C0 */

#define FW_HV_SLOT_STOCK            0x009F3400u      /* 5 x 0x9F3400 = 0x31C0400 */
#define FW_HV_SLOT_OPEN             0x00BB5600u      /* 4 x 0xBB5600 = 0x2ED5800 <= 0x31C0400 */
#define FW_HV_COUNT_STOCK           5u
#define FW_HV_COUNT_OPEN            4u

/* ---- NCTG Tag 0x101 getter (.data function-pointer slot) ---- */
#define FW_HV_NCTG_101_PTR_VA       0x0A02987EF0ULL  /* Stock value: 0x406DB824 */
#define FW_HV_NCTG_101_STOCK_VA     0x406DB824ULL

/* ---- Verified ROM function addresses (reference) ---- */
#define FW_HV_FN_RESV               0x410272DCULL
#define FW_HV_FN_PAIR               0x4103A784ULL
#define FW_HV_FN_WRITER             0x40C71CACULL
#define FW_HV_FN_STOP_CALLEE        0x40CC59B4ULL
#define FW_HV_FN_EAD0               0x4103E850ULL
#define FW_HV_FN_EB14               0x4103E894ULL
#define FW_HV_FN_RATE               0x402FCEACULL

#endif /* Z52_H265_OG_ADDRS_H */

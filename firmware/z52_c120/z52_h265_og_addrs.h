#ifndef Z52_H265_OG_ADDRS_H
#define Z52_H265_OG_ADDRS_H

#include <stdint.h>

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) H.265 3:2 OpenGate
 * (3840x2560) firmware target addresses, pool descriptors and settings VAs.
 *
 * Stock image: local/unpacked_z52/eg2270_0120i0.bi
 */

/* ---- Movie settings and Video File Type RAM words ---- */

#define FW_HV_VIDEO_FILE_TYPE_VA    0x0A03EA2360ULL
#ifndef FW_OG_SHOOT_MODE_VA
#define FW_OG_SHOOT_MODE_VA         0x0A03EB4A24ULL
#endif
#define FW_HV_SIZE8_VA              0x0A03EA2444ULL
#define FW_HV_RATE8_VA              0x0A03EA2448ULL
#define FW_HV_SIZE10_VA             0x0A03EA244CULL
#define FW_HV_RATE10_VA             0x0A03EA2450ULL
#define FW_HV_IMG_AREA_VA           0x0A03EA2358ULL
#define FW_HV_EVR_VA                0x0A03EA23FCULL
#define FW_HV_HIRES_ZOOM_VA         0x0A03EA25D0ULL

#define FW_HV_VFT_H265_8BIT         2u
#define FW_HV_VFT_H265_10BIT        3u
#define FW_HV_SIZE_UHD              2u
#define FW_HV_IMG_AREA_FX           0u
#define FW_HV_CFG_AREA_FX           2u

/* ---- Mode-2 Image Bank ---- */

#define FW_HV_MODE_VA               0x0A0408F4D0ULL
#define FW_HV_TABLE2_VA             0x0A0408F0C8ULL
#define FW_HV_BASE_WORD_VA          0x0A0408F360ULL
#define FW_HV_FLAG_VA               0x0A0408F603ULL
#define FW_HV_HANDLE_VA             0x0A0408F658ULL
#define FW_HV_POOL50_VA             0x0A032D6FE8ULL

/*
 * Pool 0x49: HEVC input surface planes.
 *
 * The stock Mode-2 descriptor contains 42 slots of 0x00FC0000 bytes.
 *
 * Stock 10-bit UHD:
 *     Luma    = 0x00A8C000
 *     Chroma  = 0x00546000
 *     Sum     = 0x00FD2000 > 0x00FC0000
 *
 * Even the stock UHD planes cannot occupy one packed 0x00FC0000 slot.
 * Under the verified separate-plane allocation layout, the larger plane
 * determines the minimum required individual slot size.
 *
 * OpenGate 10-bit:
 *     Luma    = 0x00C80000 <= 0x00FC0000
 *     Chroma  = 0x00640000 <= 0x00FC0000
 *
 * Validate the runtime table pointer and slot capacity before changing
 * Pool 0x50 for a 10-bit reservation. Pool 0x49 remains unmodified.
 */
#define FW_HV_REC49_AT              0x248u
#define FW_HV_REC49_VA              0x0A02B47578ULL
#define FW_HV_REC49_SLOT_WORD_VA    (FW_HV_REC49_VA + 8ULL)
#define FW_HV_REC49_SLOT_STOCK      0x00FC0000u
#define FW_HV_10BIT_LUMA_OPEN       0x00C80000u

/* Pool 0x50: HEVC bitstream ring. */
#define FW_HV_REC50_AT              0x280u
#define FW_HV_REC50_VA              0x0A02B476B8ULL
#define FW_HV_SLOT_WORD_VA          (FW_HV_REC50_VA + 8ULL)

#define FW_HV_SLOT_STOCK            0x009F3400u
#define FW_HV_SLOT_OPEN             0x00BB5600u
#define FW_HV_COUNT_STOCK           5u
#define FW_HV_COUNT_OPEN            4u

/*
 * Stock:    5 x 0x009F3400 = 0x031C0400
 * OpenGate: 4 x 0x00BB5600 = 0x02ED5800
 */
_Static_assert(FW_HV_SLOT_OPEN * FW_HV_COUNT_OPEN <=
               FW_HV_SLOT_STOCK * FW_HV_COUNT_STOCK,
               "OpenGate Pool 0x50 exceeds stock capacity");

_Static_assert(FW_HV_10BIT_LUMA_OPEN <= FW_HV_REC49_SLOT_STOCK,
               "OpenGate 10-bit luma exceeds stock Pool 0x49 slot");

_Static_assert(0x00640000u <= FW_HV_REC49_SLOT_STOCK,
               "OpenGate 10-bit chroma exceeds stock Pool 0x49 slot");

_Static_assert(0x00A8C000u + 0x00546000u > FW_HV_REC49_SLOT_STOCK,
               "Unexpected stock 10-bit plane capacity calculation");

/* ---- NCTG Tag 0x101 getter pointer ---- */

#define FW_HV_NCTG_101_PTR_VA       0x0A02987EF0ULL
#define FW_HV_NCTG_101_STOCK_VA     0x406DB824ULL

/* ---- Verified ROM function addresses ---- */

/*
 * FW_HV_FN_RESV has one verified ROM caller, the BL at 0x40E5D6D4.
 * Slot 70 brackets that call with reservation before/after callbacks.
 */
#define FW_HV_FN_RESV               0x410272DCULL
#define FW_HV_FN_PAIR               0x4103A784ULL
#define FW_HV_FN_WRITER             0x40C71CACULL
#define FW_HV_FN_STOP_CALLEE        0x40CC59B4ULL
#define FW_HV_FN_EAD0               0x4103E850ULL
#define FW_HV_FN_EB14               0x4103E894ULL
#define FW_HV_FN_RATE               0x402FCEACULL

#endif /* Z52_H265_OG_ADDRS_H */

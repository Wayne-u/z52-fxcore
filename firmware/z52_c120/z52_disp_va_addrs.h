#ifndef Z52_DISP_VA_ADDRS_H
#define Z52_DISP_VA_ADDRS_H

#include "fw_api.h"

/*
 * Layer 1 — Verified Nikon Z5 II (C1.20) EXPEED 7 DISP Direct Input View Assist
 * hardware addresses and register limits.
 *
 * Disassembly-verified against stock eg2270_0120i0.bi:
 *   - 0x402D9620 (VA 3x3 matrix upload -> 0x402B32F0 w1=1, w2=2 -> MMIO +0x548..+0x55F)
 *   - 0x402D9774 (Curve A/B enable 0x402B3748 -> MMIO +0x540; Curve A 0x402B6314; Curve B 0x402B61E8)
 *   - 0x402D9B60 (YCbCr->RGB matrix 0x0A02810A84 = BT.601 full-range Q12)
 *   - Pointer tables: 0x4167EB80 (PB), 0x4167EB90 (M0), 0x4167EBD0 (M1),
 *                     0x4167EC50/EC90 (M0 CurA/B), 0x4167ECD0/ECF0 (M1 CurA/B)
 */

/* ---- Mode-1 (N-Log View Assist, m1=1, P0=0, m0<=1) Curve A .data tables (128 B each) ---- */
#ifndef FW_DATA_VA_CURA_LCD_VA
#define FW_DATA_VA_CURA_LCD_VA      0x0A02810F38ULL /* IX=0 LCD (sRGB EOTF) */
#endif
#ifndef FW_DATA_VA_CURA_EVF_VA
#define FW_DATA_VA_CURA_EVF_VA      0x0A02810FB8ULL /* IX=0 EVF (sRGB EOTF) */
#endif
#ifndef FW_DATA_VA_CURA_LCD1_VA
#define FW_DATA_VA_CURA_LCD1_VA     0x0A02811438ULL /* IX=1 LCD (sRGB EOTF) */
#endif
#ifndef FW_DATA_VA_CURA_EVF1_VA
#define FW_DATA_VA_CURA_EVF1_VA     0x0A028114B8ULL /* IX=1 EVF (sRGB EOTF) */
#endif

/* ---- Mode-0 (Video SDR / N-Log VA-OFF, m1=0, m0=0|1, IX=0|1) .data tables ---- */
/* m0=0, IX=0 */
#ifndef FW_DATA_VA_MAT_M0_LCD_VA
#define FW_DATA_VA_MAT_M0_LCD_VA      0x0A02810B40ULL /* 24 B  (m1=0 m0=0 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_MAT_M0_EVF_VA
#define FW_DATA_VA_MAT_M0_EVF_VA      0x0A02810B58ULL /* 24 B  (m1=0 m0=0 IX=0 EVF) */
#endif
#ifndef FW_DATA_VA_CURA_M0_LCD_VA
#define FW_DATA_VA_CURA_M0_LCD_VA     0x0A02810D38ULL /* 128 B (m1=0 m0=0 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_CURA_M0_EVF_VA
#define FW_DATA_VA_CURA_M0_EVF_VA     0x0A02810DB8ULL /* 128 B (m1=0 m0=0 IX=0 EVF) */
#endif
#ifndef FW_DATA_VA_CURB_M0_LCD_VA
#define FW_DATA_VA_CURB_M0_LCD_VA     0x0A02811738ULL /* 128 B (m1=0 m0=0 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_CURB_M0_EVF_VA
#define FW_DATA_VA_CURB_M0_EVF_VA     0x0A028117B8ULL /* 128 B (m1=0 m0=0 IX=0 EVF) */
#endif

/* m0=1, IX=0 */
#ifndef FW_DATA_VA_MAT_M0_1_LCD_VA
#define FW_DATA_VA_MAT_M0_1_LCD_VA    0x0A02810B70ULL /* 24 B  (m1=0 m0=1 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_MAT_M0_1_EVF_VA
#define FW_DATA_VA_MAT_M0_1_EVF_VA    0x0A02810B88ULL /* 24 B  (m1=0 m0=1 IX=0 EVF) */
#endif
#ifndef FW_DATA_VA_CURA_M0_1_LCD_VA
#define FW_DATA_VA_CURA_M0_1_LCD_VA   0x0A02810E38ULL /* 128 B (m1=0 m0=1 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_CURA_M0_1_EVF_VA
#define FW_DATA_VA_CURA_M0_1_EVF_VA   0x0A02810EB8ULL /* 128 B (m1=0 m0=1 IX=0 EVF) */
#endif
#ifndef FW_DATA_VA_CURB_M0_1_LCD_VA
#define FW_DATA_VA_CURB_M0_1_LCD_VA   0x0A02811838ULL /* 128 B (m1=0 m0=1 IX=0 LCD) */
#endif
#ifndef FW_DATA_VA_CURB_M0_1_EVF_VA
#define FW_DATA_VA_CURB_M0_1_EVF_VA   0x0A028118B8ULL /* 128 B (m1=0 m0=1 IX=0 EVF) */
#endif

/* m0=0, IX=1 */
#ifndef FW_DATA_VA_MAT_M0_IX1_LCD_VA
#define FW_DATA_VA_MAT_M0_IX1_LCD_VA  0x0A02810C48ULL /* 24 B  (m1=0 m0=0 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_MAT_M0_IX1_EVF_VA
#define FW_DATA_VA_MAT_M0_IX1_EVF_VA  0x0A02810C60ULL /* 24 B  (m1=0 m0=0 IX=1 EVF) */
#endif
#ifndef FW_DATA_VA_CURA_M0_IX1_LCD_VA
#define FW_DATA_VA_CURA_M0_IX1_LCD_VA 0x0A02811238ULL /* 128 B (m1=0 m0=0 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_CURA_M0_IX1_EVF_VA
#define FW_DATA_VA_CURA_M0_IX1_EVF_VA 0x0A028112B8ULL /* 128 B (m1=0 m0=0 IX=1 EVF) */
#endif
#ifndef FW_DATA_VA_CURB_M0_IX1_LCD_VA
#define FW_DATA_VA_CURB_M0_IX1_LCD_VA 0x0A02811C38ULL /* 128 B (m1=0 m0=0 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_CURB_M0_IX1_EVF_VA
#define FW_DATA_VA_CURB_M0_IX1_EVF_VA 0x0A02811CB8ULL /* 128 B (m1=0 m0=0 IX=1 EVF) */
#endif

/* m0=1, IX=1 */
#ifndef FW_DATA_VA_MAT_M0_1_IX1_LCD_VA
#define FW_DATA_VA_MAT_M0_1_IX1_LCD_VA  0x0A02810C78ULL /* 24 B  (m1=0 m0=1 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_MAT_M0_1_IX1_EVF_VA
#define FW_DATA_VA_MAT_M0_1_IX1_EVF_VA  0x0A02810C90ULL /* 24 B  (m1=0 m0=1 IX=1 EVF) */
#endif
#ifndef FW_DATA_VA_CURA_M0_1_IX1_LCD_VA
#define FW_DATA_VA_CURA_M0_1_IX1_LCD_VA 0x0A02811338ULL /* 128 B (m1=0 m0=1 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_CURA_M0_1_IX1_EVF_VA
#define FW_DATA_VA_CURA_M0_1_IX1_EVF_VA 0x0A028113B8ULL /* 128 B (m1=0 m0=1 IX=1 EVF) */
#endif
#ifndef FW_DATA_VA_CURB_M0_1_IX1_LCD_VA
#define FW_DATA_VA_CURB_M0_1_IX1_LCD_VA 0x0A02811D38ULL /* 128 B (m1=0 m0=1 IX=1 LCD) */
#endif
#ifndef FW_DATA_VA_CURB_M0_1_IX1_EVF_VA
#define FW_DATA_VA_CURB_M0_1_IX1_EVF_VA 0x0A02811DB8ULL /* 128 B (m1=0 m0=1 IX=1 EVF) */
#endif

/* ---- DISP View Assist runtime state & per-codec video tone RAM items ---- */
#ifndef FW_VA_IX_VA
#define FW_VA_IX_VA                 0x0A02F8DF9EULL /* u8:  current display color index IX (0=normal, 1=warm/red) */
#endif
#ifndef FW_VA_VARIANT_VA
#define FW_VA_VARIANT_VA            0x0A028104C4ULL /* u32: active display variant (0=LCD, 1=EVF) */
#endif
#ifndef FW_VA_G14_ITEM_VA
#define FW_VA_G14_ITEM_VA           0x0A03EA4F14ULL /* u8:  Custom Setting g14 View Assist (0=OFF, 1=ON) */
#endif
#ifndef FW_TONE_H265_MP4_VA
#define FW_TONE_H265_MP4_VA         0x0A03EA243CULL /* u32: item 0x0f3d (0=SDR, 1=HLG, 2=N-Log) */
#endif
#ifndef FW_TONE_H265_MOV_VA
#define FW_TONE_H265_MOV_VA         0x0A03EA2440ULL /* u32: item 0x0f3e (0=SDR, 1=HLG, 2=N-Log) */
#endif
#ifndef FW_TONE_NRAW_VA
#define FW_TONE_NRAW_VA             0x0A03EA2588ULL /* u32: item 0x0f4c (0=SDR, 1=HLG, 2=N-Log) */
#endif
#ifndef FW_TONE_RAW2_VA
#define FW_TONE_RAW2_VA             0x0A03EA258CULL /* u32: item 0x0f4d (0=SDR, 1=HLG, 2=N-Log) */
#endif
#ifndef FW_TONE_MODE_NLOG
#define FW_TONE_MODE_NLOG           2u
#endif

/* ---- Hardware register bitfield limits (verified from 0x402B350C / 0x402B6314 / 0x402B61E8) ---- */
#define FW_VA_MAT_Q10_MIN           (-2048)         /* 12-bit signed two's complement Q10 */
#define FW_VA_MAT_Q10_MAX           2047
#define FW_VA_CURA_Y_MAX            8192u           /* 14-bit masked, nominal 13-bit [0..8192] */
#define FW_VA_CURB_Y_MAX            8190u           /* 14-bit masked, stock max 8190 */

#endif /* Z52_DISP_VA_ADDRS_H */

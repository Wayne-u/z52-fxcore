#ifndef Z52_ISP_MIPU_ADDRS_H
#define Z52_ISP_MIPU_ADDRS_H

#include "z52_fw_addrs_gen.h"

/*
 * Nikon Z5 II (C1.20) verified EXPEED 7 ISP MIPU / MIPU_LV hardware addresses,
 * LiveView-only BL call sites, and parameter block offsets (Layer 1 target defs).
 *
 * Disassembly-verified against stock eg2270_0120i0.bi:
 *   - Hardware engines (device descriptor table 0x0A028086A8..0x0A028086FF):
 *       * dev 0x1CF : MIPU    (Still Capture) @ 0x15100000 (DMA buf 0x0A1B6A1B00)
 *       * dev 0x1D0 : MIPU_LV (LiveView)      @ 0x15140000 (DMA buf 0x0A1B6A8B00)
 *
 *   - Strict LiveView vs Still Capture separation:
 *       * LiveView Stage 1 (M1 linear CMAT + M2 YCC) in 0x40E5F63C:
 *           - Single-pipe : 0x40E5F74C -> BL 0x4102B80C -> 0x410EB474 -> 0x410EBBAC -> 0x410EE0A4
 *           - Dual-pipe   : 0x40E5F724 -> BL 0x4102B910 -> 0x410EB478 -> 0x410EC08C -> 0x410F0498/E4
 *       * LiveView Stage 2 (RGB65 3x65 + 32-sector CPXS HSL) in 0x40E5F76C:
 *           - Single-pipe : 0x40E5F8FC -> BL 0x4102BCFC -> 0x410EB484 -> 0x410EC578 -> 0x410F328C
 *           - Dual-pipe   : 0x40E5F8E0 -> BL 0x4102BE14 -> 0x410EB488 -> 0x410EC64C -> 0x410F75A8/817C
 *       * Still Capture (MIPU Main @ 0x15100000) parameter builders (verified against 0x40E4DDF0 & 0x40E4FE50):
 *           - Frontend Stage 1 : 0x40E62114 -> BL 0x4102C9D4 -> 0x410EB480 -> 0x410EC220 -> 0x410EE0A4
 *           - Frontend Stage 2 : 0x40E622B4 -> BL 0x4102CC88 -> 0x410EB48C -> 0x410EC778 -> 0x410F328C
 *           - Backend  Stage 1 : 0x40E7538C -> BL 0x4102C9D4 (Regular BE 0x40E75664 & TDEC C15/C30 0x40E76448)
 *           - Backend  Stage 2 : 0x40E75544 -> BL 0x4102CC88 (x0[0] = R, M = [R+0x710], HEIF = [M+0x2FC])
 *
 *   - Hardware descriptor uploaders (verified in 0x40E4DDF0..0x40E4E258 & 0x40E4FBCC..0x40E50054):
 *       * Stage 1 primary color sub-block = out_s1 + 0x1D8 (LV single/dual-A & Still; dual-B = out_s1_b + 0x014)
 *           +0x012 : M1 linear 3x3 CMAT (9 x int16_t, Q10, row-sum = 1024)
 *           +0x070 : M2 post-gamma RGB->YCbCr 3x3 (9 x int16_t, Q9)
 *       * Stage 2 LV primary color sub-block = out_s2 + 0x0794, dirty flags = out_s2 + 0x3C6D
 *         (dual secondary color sub-block = out_s2_b + 0x0000, dirty flags = out_s2_b + 0x34D0)
 *       * Stage 2 Still color sub-block = out_s2 + 0x087C, dirty flags = out_s2 + 0x3D5A (struct 0x3D80 B)
 *         (uploaded by identical 0x40E4FE50 at 0x40E4E1A8..0x40E4E1B8):
 *           +0x0040..+0x02C0 (stride 0x80) : 6 x 32 int16_t CPXS HSL (Q8, flags [1,3,5,7,9,11])
 *           +0x09DE / +0x0A60 / +0x0AE2    : 3 x 65 uint16_t RGB65 R/G/B (0..4095, flags [14,15,16])
 */

/* EXPEED 7 Hardware MIPU MMIO Bases */
#define FW_MIPU_MAIN_MMIO_BASE        0x15100000ULL /* dev 0x1CF: Still Capture MIPU */
#define FW_MIPU_LV_MMIO_BASE          0x15140000ULL /* dev 0x1D0: LiveView MIPU_LV */

/* Full 0x158-byte Picture Control recipe & 578-byte custom curve block offsets:
 *   - LV Stage-0 (0x4102B394): x21 = *(u64*)(x0 + 0x00), LV_meta = *(u64*)(x21 + 0xA58),
 *     recipe = LV_meta + 0x3D0 (0x158 B), curve_ptr = *(u64*)(LV_meta + 0x4F0).
 *   - Still FE Stage-0 (0x4102C37C, [x0]==0): x21 = *(u64*)(x0 + 0x38), LV_meta = *(u64*)(x21 + 0xA58),
 *     recipe = LV_meta + 0x3D0 (0x158 B), curve_ptr = *(u64*)(LV_meta + 0x4F0).
 *   - Still BE Stage-0 (0x4102C37C, [x0]!=0): R = *(u64*)(x0 + 0x00), M = *(u64*)(R + 0x710),
 *     recipe = M + 0x300 (0x158 B), curve_ptr = *(u64*)(M + 0x420).
 *   - S2 curve pointer: LV S2 (0x4102BCFC/BE14) reads [*(u64*)(x0+0x08) + 0x4F0];
 *     Still S2 (0x4102CC88) reads [*(u64*)(R+0x710) + 0x420] when R!=0 else [*(u64*)(*(u64*)(x0+0x40)+0xA58) + 0x4F0].
 *   - S2 257-pt curve cache gate: LV S2 gate = *(u8*)(x0 + 0x38), Still S2 gate = *(u8*)(x0 + 0x30). */
#define FW_PC_RECIPE_SIZE             0x0158u
#define FW_PC_RECIPE_CURVE_PTR_OFF    0x0120u
#define FW_PC_RECIPE_CURVE_GEN_OFF    0x0128u
#define FW_PC_CURVE_BLOCK_SIZE        578u          /* 64 B header + 257 x u16 LE points */
#define FW_PC_LV_OBJ_META_OFF         0x0A58u
#define FW_PC_LV_META_RECIPE_OFF      0x03D0u
#define FW_PC_LV_META_CURVE_PTR_OFF   0x04F0u       /* 0x3D0 + 0x120 */
#define FW_PC_STILL_FE_X0_LV_OBJ_OFF  0x0038u       /* Stage-0 [x0+0x38] when [x0]==0 */
#define FW_PC_STILL_S2_X0_LV_OBJ_OFF  0x0040u       /* Stage-2 [x0+0x40] when [x0]==0 */
#define FW_PC_STILL_M_RECIPE_OFF      0x0300u
#define FW_PC_STILL_M_CURVE_PTR_OFF   0x0420u       /* 0x300 + 0x120 */
#define FW_MIPU_LV_S2_IN_META_PTR_OFF 0x0008u
#define FW_MIPU_LV_S2_IN_GATE_OFF     0x0038u
#define FW_MIPU_STILL_S2_IN_GATE_OFF  0x0030u

/* Stage 1 output struct offsets (out_s1 -> color sub-block -> M1/M2) */
#define FW_MIPU_S1_PRIMARY_COL_OFF    0x01D8u       /* Single-pipe, dual-pipe A, & Still color block */
#define FW_MIPU_S1_SECOND_COL_OFF     0x0014u       /* Dual-pipe B color block */
#define FW_MIPU_S1_M1_OFF             0x0012u       /* 9 x int16_t Q10 linear CMAT */
#define FW_MIPU_S1_M2_OFF             0x0070u       /* 9 x int16_t Q9 RGB->YCbCr matrix */
#define FW_MIPU_S1_MIN_BYTES          0x0300u

/* Stage 2 output struct offsets (out_s2 -> color sub-block & dirty flags) */
#define FW_MIPU_S2_PRIMARY_COL_OFF    0x0794u       /* LV single-pipe & dual-pipe A color block */
#define FW_MIPU_S2_PRIMARY_FLG_OFF    0x3C6Du       /* 22-byte upload flag array (LV primary) */
#define FW_MIPU_S2_PRIMARY_MIN_BYTES  0x3C90u
#define FW_MIPU_S2_SECOND_COL_OFF     0x0000u       /* LV dual-pipe B color block */
#define FW_MIPU_S2_SECOND_FLG_OFF     0x34D0u       /* 22-byte upload flag array (LV secondary) */
#define FW_MIPU_S2_SECOND_MIN_BYTES   0x34F0u
#define FW_MIPU_S2_STILL_COL_OFF      0x087Cu       /* Still Capture color block (verified 0x40E4E1AC) */
#define FW_MIPU_S2_STILL_FLG_OFF      0x3D5Au       /* 22-byte upload flag array (Still, verified 0x40E4E1A8) */
#define FW_MIPU_S2_STILL_MIN_BYTES    0x3D80u       /* Full Still S2 struct size (verified 0x40E7262C) */

/* Still Backend metadata offsets (R = *(u64*)x0 at 0x40E75544, M = *(u64*)(R + 0x710)) */
#define FW_MIPU_STILL_R_META_OFF      0x0710u
#define FW_MIPU_STILL_M_CAT_OFF       0x0000u       /* u32: capture category (0=Normal, 3=HSFC+) */
#define FW_MIPU_STILL_M_HEIF_OFF      0x02FCu       /* u32: non-zero = 10-bit HEIF/HLG */

/* CPXS 32-sector per-hue HSL matrix offsets inside s2_col (6 x 32 int16_t, Q8) */
#define FW_MIPU_S2_CPXS_A_OFF         0x0040u       /* Cb -> Cb (identity 256), flag [1] */
#define FW_MIPU_S2_CPXS_B_OFF         0x00C0u       /* Cr -> Cb (identity   0), flag [3] */
#define FW_MIPU_S2_CPXS_C_OFF         0x0140u       /* Cb -> Cr (identity   0), flag [5] */
#define FW_MIPU_S2_CPXS_D_OFF         0x01C0u       /* Cr -> Cr (identity 256), flag [7] */
#define FW_MIPU_S2_CPXS_E_OFF         0x0240u       /* Cb -> dY (identity   0), flag [9] */
#define FW_MIPU_S2_CPXS_F_OFF         0x02C0u       /* Cr -> dY (identity   0), flag [11] */
#define FW_MIPU_S2_CPXS_ROW_STRIDE    0x0080u
#define FW_MIPU_S2_CPXS_SECTORS       32u
#define FW_MIPU_S2_CPXS_ROWS          6u

/* Post-gamma 65-point per-channel RGB curves inside s2_col (3 x 65 uint16_t, 0..4095) */
#define FW_MIPU_S2_RGB65_R_OFF        0x09DEu       /* Red   65-pt curve, flag [14] (0x0E) */
#define FW_MIPU_S2_RGB65_G_OFF        0x0A60u       /* Green 65-pt curve, flag [15] (0x0F) */
#define FW_MIPU_S2_RGB65_B_OFF        0x0AE2u       /* Blue  65-pt curve, flag [16] (0x10) */
#define FW_MIPU_S2_RGB65_CH_STRIDE    0x0082u       /* 65 * 2 = 130 bytes */
#define FW_MIPU_S2_RGB65_POINTS       65u
#define FW_MIPU_S2_RGB65_MAX          4095u

/* Stage 2 dirty/upload flag byte indices inside s2_flg (verified 0x40E4FE50..0x40E50044) */
#define FW_MIPU_FLG_CPXS_A            0x01u
#define FW_MIPU_FLG_CPXS_B            0x03u
#define FW_MIPU_FLG_CPXS_C            0x05u
#define FW_MIPU_FLG_CPXS_D            0x07u
#define FW_MIPU_FLG_CPXS_E            0x09u
#define FW_MIPU_FLG_CPXS_F            0x0Bu
#define FW_MIPU_FLG_RGB65_R           0x0Eu
#define FW_MIPU_FLG_RGB65_G           0x0Fu
#define FW_MIPU_FLG_RGB65_B           0x10u

/* Stock .data 65-point identity ramp (0, 64, ..., 4095) for verification */
#define FW_MIPU_STOCK_RGB65_ID_VA     0x0A029C8D28ULL

#endif /* Z52_ISP_MIPU_ADDRS_H */

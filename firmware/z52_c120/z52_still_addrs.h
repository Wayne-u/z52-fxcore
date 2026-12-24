#ifndef Z52_STILL_ADDRS_H
#define Z52_STILL_ADDRS_H

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) Still / HSFC+ Pre-Release
 * Capture / TENC / TDEC / File Service / IMB Pool addresses & struct offsets.
 *
 * Every address and offset below is verified against stock eg2270_0120i0.bi
 * (SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c)
 * in docs/archive/raw_precapture/{R1..R5,D0,D0_STATIC_CLOSURE}.md.
 *
 * Pure target constants only — zero business logic.
 */

/* ---- Verified Property IDs & Direct-Read RAM VAs (R1, D0_STATIC_CLOSURE §4.3) ---- */
#define FW_PROP_ID_USER_IMG_AREA      0x07000501u /* 0=FX, 1=DX */
#define FW_PROP_ID_USER_QUAL          0x06000502u /* Normal user quality preference (preserved across C15/C30) */
#define FW_PROP_ID_USER_JPG_QUAL      0x06000503u /* 0=Fine, 1=Normal, 2=Basic */
#define FW_PROP_ID_USER_JPG_SIZE      0x06000504u /* 0=L, 1=M, 2=S */
#define FW_PROP_ID_EFF_JPG_QUAL       0x2019u     /* Effective JPEG quality */
#define FW_PROP_ID_EFF_QUAL           0x201Au     /* Effective quality mode */
#define FW_PROP_ID_EFF_JPG_SIZE       0x201Cu     /* Effective JPEG size */
#define FW_PROP_ID_EFF_IMG_AREA       0x2024u     /* Effective image area */
#define FW_PROP_ID_HSFC_SPEED         0x2026u     /* 3=C30, 4=C120, 5=C60, 6=C15 */
#define FW_PROP_ID_SPECIAL_CAP        0x208Cu     /* Non-zero overrides HSFC+ (forces A+0=1) */
#define FW_PROP_ID_HSFC_ENABLE        0x2100u     /* 1=HSFC+ active */
#define FW_PROP_ID_ASPECT             0x04001A0Cu /* 0=3:2 */
#define FW_PROP_ID_TONE_MODE          0x040020E7u /* 0=SDR, 1=HLG */

#define FW_PROP_USER_IMG_AREA_VA      0x0A03E9CFF4ULL /* 0x07000501 (u32): 0=FX, 1=DX */
#define FW_PROP_USER_QUAL_VA          0x0A03E9CFF8ULL /* 0x06000502 (u32): user normal quality pref */
#define FW_PROP_USER_JPG_QUAL_VA      0x0A03E9CFFCULL /* 0x06000503 (u32): 0=Fine, 1=Normal, 2=Basic */
#define FW_PROP_USER_JPG_SIZE_VA      0x0A03E9D000ULL /* 0x06000504 (u32): 0=L, 1=M, 2=S */
#define FW_PROP_EFF_JPG_QUAL_VA       0x0A03EB4B24ULL /* 0x2019 (u32) */
#define FW_PROP_EFF_QUAL_VA           0x0A03EB4B28ULL /* 0x201A (u32) */
#define FW_PROP_EFF_JPG_SIZE_VA       0x0A03EB4B30ULL /* 0x201C (u32) */
#define FW_PROP_EFF_IMG_AREA_VA       0x0A03EB4B5CULL /* 0x2024 (u32) */
#define FW_PROP_HSFC_SPEED_VA         0x0A03EB4B64ULL /* 0x2026 (u32): 3=C30, 4=C120, 5=C60, 6=C15 */

/* ---- Verified Enum Values (R1, R4) ---- */
#define FW_HSFC_SPEED_C30             3u
#define FW_HSFC_SPEED_C120            4u
#define FW_HSFC_SPEED_C60             5u
#define FW_HSFC_SPEED_C15             6u

#define FW_IMG_AREA_FX                0u
#define FW_IMG_AREA_DX                1u

#define FW_JPG_QUAL_FINE              0u
#define FW_JPG_QUAL_NORMAL            1u
#define FW_JPG_QUAL_BASIC             2u

#define FW_STILL_CAT_NORMAL           0u
#define FW_STILL_CAT_SPECIAL          2u
#define FW_STILL_CAT_HSFC             3u

#define FW_STILL_MODE_RAW_JPG         0u /* JPEG + RAW */
#define FW_STILL_MODE_RAW             1u /* RAW only */
#define FW_STILL_MODE_JPG             3u /* JPEG only */

#define FW_STILL_REQ_HE_PRECAP        0x0Cu /* C+0x10 request type for HSFC+ HE strip */
#define FW_STILL_META_RAW_COMP_HE     2u    /* M+0x2AC value for HE NEF MakerNote 0x0051 -> 13 */
#define FW_STILL_FILE_WRITE_MODE_NEF  1u    /* x1 write_mode passed to 0x406D49C4 / 0x406D49C8 */

/* ---- Verified Global Runtime State / Queue / Table VAs (R1-R5) ---- */
#define FW_STILL_HE_CAP_TBL_VA        0x0A02B46D40ULL /* 4 x u32 indexed by (speed - 3): C30/C120/C60/C15 */
#define FW_STILL_TENC_CFG_B_VA        0x0A03CCA380ULL /* Frontend TENC config struct B */
#define FW_STILL_TENC_FREE_Q_VA       0x0A03CC8F48ULL /* Frontend HE strip free queue */
#define FW_STILL_TENC_INFLIGHT_Q_VA   0x0A03CC8F88ULL /* Frontend HE strip in-flight queue */
#define FW_STILL_TENC_LAST_LEN_VA     0x0A03CE0CF0ULL /* Last TENC CBR length cache (u32, stale across bursts) */
#define FW_STILL_PRECAP_RING_VA       0x0A03D1B0E8ULL /* Pre-release capture frame ring */
#define FW_STILL_PRECAP_DEPTH_VA      0x0A03D1FC84ULL /* Active pre-release ring depth (u32; 0 = d3 OFF) */
#define FW_STILL_HSFC_SPEED_CUR_VA    0x0A03D1FC98ULL /* Current HSFC+ speed code (u32) */
#define FW_STILL_MOVIE_REC_STATE_VA   0x0A03D1C07CULL /* >= 2 while movie recording is active */
#define FW_STILL_BE_ACTIVE_CNT_VA     0x0A03D1F650ULL /* Active BE_RECPC job counter */
#define FW_STILL_SLEEP_INHIBIT_VA     0x0A0304E228ULL /* System sleep inhibit bitmask */
#define FW_STILL_G1_INFLIGHT_JOB_VA   0x0A03CE6B50ULL /* Group 1 (SD slots 0/1) in-flight job ptr */
#define FW_STILL_G2_INFLIGHT_JOB_VA   0x0A03CE6B58ULL /* Group 2 ("P:" PTP) in-flight job ptr */
#define FW_STILL_IMB_LAYOUT_SEL_VA    0x0A0408F4D0ULL /* Active IMB layout selector (1=HSFC+, 4=Normal) */
#define FW_STILL_IMB_DESC_BASE_VA     0x0A029822F8ULL /* 5 IMB layouts, stride 0x3F0 */

/* ---- Verified Image Bank (IMB) Pool IDs & Capacities (R4, R5, D0_STATIC_CLOSURE) ---- */
#define FW_IMB_PID_RAW_WORK           0x29u       /* Raw working pool (Mode 1: 24 x 5.856 MiB; Mode 4: 303 x 5.856 MiB) */
#define FW_IMB_PID_RAW_WORK_UNIT_BYTES 0x005DB400u /* Single granule in PID 0x29 (6,140,928 B) */
#define FW_IMB_LAYOUT_HSFC            1u          /* IMB layout selector for HSFC+ C15/C30 */
#define FW_IMB_LAYOUT_NORMAL          4u          /* IMB layout selector for Normal Still Capture */
#define FW_IMB_PID_FILE_G1            0x35u       /* Type-0 fixed 8 x 512 KiB (G1 SD slots 0/1) */
#define FW_IMB_PID_FILE_G2            0x36u       /* G2 ("P:" PTP) file pool */
#define FW_IMB_PID_Y_STREAM           0x3Eu       /* File stream Y pool (unit 0x0041A000 B) */
#define FW_IMB_PID_HE_STRIP           0x3Fu       /* Mode 1 HE strip pool (450 x 0x00470400 B) */
#define FW_IMB_PID_HE_UNIT_BYTES      0x00470400u /* Single physical slot in PID 0x3F */
#define FW_IMB_PID_Y_UNIT_BYTES       0x0041A000u /* Single physical unit in PID 0x3E */
#define FW_IMB_HE_STRIP_CAP_FX        0x008E0800u /* 2 x 0x470400 = 9,308,160 B (C30/C15) */
#define FW_IMB_PID_FILE_G1_SLOTS      8u          /* Fixed Type-0 block count for PID 0x35 */

/* ---- Verified Struct Offsets: Frontend C / A, Backend J / R / M / Q / E / Y ---- */
/* Frontend capture frame C */
#define FW_C_OFF_REQ_TYPE             0x010u /* u32: 0x0C = HSFC+ HE strip */
#define FW_C_OFF_PHASE                0x044u /* u32: 1 = half-press ring, 2 = full-press */
#define FW_C_OFF_HE_STRIP_E           0x100u /* void *: E object pointer */
#define FW_C_OFF_PARAMS_A             0xA58u /* void *: frontend params A */

/* Frontend parameter block A */
#define FW_A_OFF_CAT                  0x000u /* u32: shoot category (3 = HSFC+) */
#define FW_A_OFF_GEOM_IDX             0x008u /* u32: sensor geometry index */
#define FW_A_OFF_HSFC_SPEED           0x04Cu /* u32: prop[0x2026] speed code (3..6) */
#define FW_A_OFF_IMG_AREA             0x378u /* u32: prop[0x2024] (0=FX, 1=DX) */
#define FW_A_OFF_FILE_MODE            0x3B8u /* u32: prop[0x201A] */
#define FW_A_OFF_HEIF_FLAG            0x3C8u /* u32: HEIF 10-bit flag */

/* Backend job J */
#define FW_J_OFF_PIPELINE_CTX         0x0008u /* void *: DAG pipeline context (+0x568 = pause flag) */
#define FW_J_OFF_FRAME_R              0x0018u /* void *: backend frame R */
#define FW_J_OFF_G1_COUNT             0x00BCu /* u32: Group 1 member count */
#define FW_J_OFF_G1_ENTRIES           0x00C0u /* void *: Group 1 entry array (stride 0x2D8) */
#define FW_J_OFF_G2_COUNT             0x0C20u /* u32: Group 2 member count */
#define FW_J_OFF_G2_ENTRIES           0x0C28u /* void *: Group 2 entry array (stride 0x2D8) */
#define FW_J_OFF_DESC40_PTR           0x6560u /* void *: 40-byte descriptor pointer (NOT a boolean!) */

/* Backend frame R */
#define FW_R_OFF_TYPE                 0x010u /* u32: frame type */
#define FW_R_OFF_G1_IDS               0x014u /* Group 1 (SD slots 0/1) reservation result */
#define FW_R_OFF_G2_IDS               0x038u /* Group 2 ("P:" PTP) reservation result */
#define FW_R_OFF_FILE_Y               0x620u /* void *: file stream object Y */
#define FW_R_OFF_HE_STRIP_E           0x6C0u /* void *: HE strip object E (PID 0x3F) */
#define FW_R_OFF_META_M               0x710u /* void *: backend metadata M */

/* Backend metadata M (Q = M + 0x26C) */
#define FW_M_OFF_CAT                  0x0000u /* u32: shoot category (3 = HSFC+) */
#define FW_M_OFF_FRAME_SEQ            0x0120u /* u32: pre/post capture sequence */
#define FW_M_OFF_SPECIAL_FLAG         0x0130u /* u8: special mode flag */
#define FW_M_OFF_SKIP_FILE            0x0131u /* u8: non-zero skips file prep */
#define FW_M_OFF_Q_BASE               0x026Cu /* Q sub-struct start (Q+0x00 = img_area) */
#define FW_M_OFF_CROP_OUT             0x0270u /* 14 x u16 output of fw_calc_crop_area(0x41032324) */
#define FW_M_OFF_ASPECT               0x028Cu /* u32: aspect ratio (0 = 3:2) */
#define FW_M_OFF_JPG_QUAL             0x0290u /* u32: 0=Fine, 1=Normal, 2=Basic */
#define FW_M_OFF_FILE_MODE            0x0294u /* u32: Q+0x28 (0=RAW+JPG, 1=RAW, 3=JPG) */
#define FW_M_OFF_RAW_COMP             0x02A4u /* u32: RAW compression (4 = HE) */
#define FW_M_OFF_NEF_COMP_TAG         0x02ACu /* u32: MakerNote RAW comp tag (2 = HE) */
#define FW_M_OFF_HEIF_FLAG            0x02FCu /* u32: Q+0x90 (1 = HEIF 10-bit) */
#define FW_M_OFF_GROUP_ROUTE          0x2494u /* u32: 0=G1 SD only, 1=G2 PTP only, 2=both */
#define FW_M_OFF_HSFC_ACTIVE          0x249Cu /* u32: 1 = HSFC+ */
#define FW_M_OFF_HSFC_SPEED           0x24A0u /* u32: speed code (3=C30, 6=C15) */

#define FW_Q_OFF_IMG_AREA             0x00u
#define FW_Q_OFF_FILE_MODE            0x28u
#define FW_Q_OFF_HEIF_FLAG            0x90u

/* HE strip object E (PID 0x3F) */
#define FW_E_OFF_HDR                  0x30u /* 32-byte descriptor header E+0x30..+0x4F */
#define FW_E_OFF_WIDTH                0x38u /* u16: coded width (e.g. 6064 FX, 4000 DX) */
#define FW_E_OFF_HEIGHT               0x3Au /* u16: coded height (e.g. 4040 FX, 2672 DX) */
#define FW_E_OFF_DATA_PTR             0x40u /* u64: 512B-aligned HE bitstream base VA */
#define FW_E_OFF_HW_LEN               0x48u /* u32: always 0 on C1.20 (no HW length writeback) */

/* File stream object Y (PID 0x3E) */
#define FW_Y_OFF_DONE_FULL_JPG        0x018u /* u8: Y+0x38 completion flag */
#define FW_Y_OFF_DONE_PREV_640        0x01Bu /* u8: Y+0xA0 completion flag */
#define FW_Y_OFF_DONE_PREV_1620       0x01Du /* u8: Y+0xC0 completion flag */
#define FW_Y_OFF_DESC_FULL_JPG        0x038u /* 32B desc: full-size Normal JPEG */
#define FW_Y_OFF_DESC_RAW             0x058u /* 32B desc: RAW payload */
#define FW_Y_OFF_DESC_PREV_640        0x0A0u /* 32B desc: 640x424 preview */
#define FW_Y_OFF_DESC_PREV_1620       0x0C0u /* 32B desc: 1620x1080 preview */
#define FW_Y_OFF_DESC_THUMB_160       0x0E0u /* 32B desc: 160x120 thumbnail */
#define FW_Y_OFF_DESC_PREV_FULL       0x100u /* 32B desc: NEF embedded full preview */

/* File reserve parameter block (x0 at P2 fw_still_reserve) */
#define FW_RESERVE_PARAM_OFF_M        0x18u /* void *: M pointer */
#define FW_RESERVE_PARAM_OFF_Q        0x20u /* void *: Q pointer */

/* File service entry layout (G1/G2 stage 8/23, x2 = entry + 0x48 at P3/P4) */
#define FW_FILE_ENTRY_STRIDE          0x2D8u
#define FW_FILE_ENTRY_PAYLOAD_OFF     0x048u

/* ---- Verified P1..P6b Still Hook Call-Site VAs & Stock Words (D0_STATIC_CLOSURE §4) ---- */
/* P1: TDEC early E release conditional skip (position-independent ldr x0, [x23, #0x6c0]) */
#define FW_STILL_P1_TDEC_E_REL_VA          0x40E765DCULL
#define FW_STILL_P1_TDEC_E_REL_ORIG_INSN   0xF94362E0u
#define FW_STILL_P1_TDEC_E_REL_FALLTHROUGH 0x40E765E0ULL
#define FW_STILL_P1_TDEC_E_REL_SKIP        0x40E765E8ULL

/* P5: Frame destructor E release conditional skip (position-independent ldr x0, [x19, #0x6c0]) */
#define FW_STILL_P5_FRAME_DTOR_E_VA          0x40E719F0ULL
#define FW_STILL_P5_FRAME_DTOR_E_ORIG_INSN   0xF9436260u
#define FW_STILL_P5_FRAME_DTOR_E_FALLTHROUGH 0x40E719F4ULL
#define FW_STILL_P5_FRAME_DTOR_E_SKIP        0x40E71A00ULL

/* Standard BL sites (P2, P3a/b, P4a/b, P6a, P6b_1/2) */
#define FW_STILL_P2_RESERVE_VA        0x40F66554ULL /* bl 0x40F57710 (fw_still_reserve) */
#define FW_STILL_P3_FILE_PREP_0_VA    0x40E7EAE0ULL /* bl 0x406D49C4 (fw_file_prep, G1) */
#define FW_STILL_P3_FILE_PREP_1_VA    0x40E7F104ULL /* bl 0x406D49C4 (fw_file_prep, G2) */
#define FW_STILL_P4_FILE_WRITE_0_VA   0x40E70CA0ULL /* bl 0x406D49C8 (fw_file_write, G1) */
#define FW_STILL_P4_FILE_WRITE_1_VA   0x40E70E84ULL /* bl 0x406D49C8 (fw_file_write, G2) */
#define FW_STILL_P6A_FE_BE_HANDOFF_VA 0x40F431B8ULL /* bl 0x41031CB8 (fw_fe_be_handoff) */
#define FW_STILL_P6B_PRECAP_SUB_0_VA  0x40F436CCULL /* bl 0x40F663B0 (fw_precap_submit, ring) */
#define FW_STILL_P6B_PRECAP_SUB_1_VA  0x40F43774ULL /* bl 0x40F663B0 (fw_precap_submit, live) */

#endif /* Z52_STILL_ADDRS_H */

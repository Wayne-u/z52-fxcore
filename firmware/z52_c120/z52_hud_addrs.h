#ifndef Z52_HUD_ADDRS_H
#define Z52_HUD_ADDRS_H

/* 0x40FF5258..5268: switch buffer, 0x40FF56D0..56F4: report +0x10,
 * 0x40FF5940..5960: merge bit 27 and publish SW1 at buffer +4. */
#define FW_UI_SW1_VA                 0x0A03FB48CCULL
#define FW_UI_SW1_RELEASE_MODE       (1u << 27)

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) LiveView HUD & UI
 * Restriction / Graying addresses, icon codes, item IDs, and hook sites.
 *
 * Every address, table pointer, and instruction word below is verified against
 * stock eg2270_0120i0.bi (SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c).
 *
 * Pure target constants only — zero business logic.
 */

/* ---- LiveView HUD Quality Property 0x2403 Values (computed by 0x406B1054 -> [0x0A029806B0]) ---- */
#define FW_PROP_ID_LV_HUD_QUAL        0x2403u /* LiveView HUD effective quality (0..7) */
#define FW_PROP_ID_LV_HUD_QUAL_STAR   0x2404u /* LiveView HUD JPEG star priority (0/1) */
#define FW_LV_HUD_QUAL_RAW_FINE       0u      /* RAW + JPEG Fine */
#define FW_LV_HUD_QUAL_RAW_NORM       1u      /* RAW + JPEG Normal */
#define FW_LV_HUD_QUAL_RAW_BASIC      2u      /* RAW + JPEG Basic */
#define FW_LV_HUD_QUAL_RAW            3u      /* RAW only */
#define FW_LV_HUD_QUAL_TIFF           4u      /* TIFF */
#define FW_LV_HUD_QUAL_FINE           5u      /* JPEG Fine */
#define FW_LV_HUD_QUAL_NORM           6u      /* JPEG Normal */
#define FW_LV_HUD_QUAL_BASIC          7u      /* JPEG Basic */
#define FW_LV_HUD_QUAL_CACHE_VA       0x0A029806B0ULL /* u32: cached 0x2403 value */

/* ---- UI Flag Restriction Engine (0x403A8D28) ---- */
/* Predicate array pointers in x25 at 0x403A8D98 uniquely identifying each flag */
#define FW_UI_FLAG_1B_PREDS_VA        0x42CC53F4ULL /* Flag 0x1B (Photo Menu / 0x02D / i-menu quality lock) */
#define FW_UI_FLAG_20E_PREDS_VA       0x42CC6528ULL /* Flag 0x20E (Secondary quality lock) */
#define FW_UI_PRED_HSFC_ID            0x2Fu         /* pred[0x2F] @ 0x403AFB30: 0x2100==1 && 0x2026 in 3..6 */

/* ---- Photo Shooting Menu -> Image Quality Leaf Page (0x02D) Item IDs ---- */
#define FW_QUAL_ITEM_RAW_FINE_STAR    0x2986u
#define FW_QUAL_ITEM_RAW_FINE         0x286Bu
#define FW_QUAL_ITEM_RAW_NORM_STAR    0x2987u
#define FW_QUAL_ITEM_RAW_NORM         0x286Cu
#define FW_QUAL_ITEM_RAW_BASIC_STAR   0x2988u
#define FW_QUAL_ITEM_RAW_BASIC        0x286Du
#define FW_QUAL_ITEM_RAW              0x286Eu
#define FW_QUAL_ITEM_FINE_STAR        0x2989u
#define FW_QUAL_ITEM_FINE             0x2870u
#define FW_QUAL_ITEM_NORM_STAR        0x298Au
#define FW_QUAL_ITEM_NORM             0x2871u
#define FW_QUAL_ITEM_BASIC_STAR       0x298Bu
#define FW_QUAL_ITEM_BASIC            0x2872u

/* ---- i-Menu (LCD 0x404607EC & EVF 0x4049A0EC) Image Quality Option Indices (0..12) ---- */
#define FW_IMENU_QUAL_IDX_RAW_FINE_S  0u
#define FW_IMENU_QUAL_IDX_RAW_FINE    1u
#define FW_IMENU_QUAL_IDX_RAW_NORM_S  2u
#define FW_IMENU_QUAL_IDX_RAW_NORM    3u
#define FW_IMENU_QUAL_IDX_RAW_BASIC_S 4u
#define FW_IMENU_QUAL_IDX_RAW_BASIC   5u
#define FW_IMENU_QUAL_IDX_RAW         6u
#define FW_IMENU_QUAL_IDX_FINE_S      7u
#define FW_IMENU_QUAL_IDX_FINE        8u
#define FW_IMENU_QUAL_IDX_NORM_S      9u
#define FW_IMENU_QUAL_IDX_NORM        10u
#define FW_IMENU_QUAL_IDX_BASIC_S     11u
#define FW_IMENU_QUAL_IDX_BASIC       12u
#define FW_IMENU_QUAL_IDX_MAX         12u

/* Photo Menu (0x01A) & Image Quality (0x02D) preference index values (returned by 0x405EEAF4) */
#define FW_QUAL_PREF_IDX_RAW_NORM     3u   /* 0x01A label 0x0D33, 0x02D item 0x286C */
#define FW_QUAL_PREF_IDX_NORM         9u   /* 0x01A label 0x0B38, 0x02D item 0x2871 */
#define FW_QUAL_PREF_IDX_RAW          13u  /* 0x01A label 0x0D34, 0x02D item 0x286E */

/* ---- Verified UI / HUD Hook Call-Site VAs & Stock Words (Slots 37..43) ---- */
/* Slot 37: UI flag predicate evaluation (position-independent ldr x8, [x24, x22, lsl #3]) */
#define FW_UI_FLAG_PRED_VA            0x403A8D98ULL
#define FW_UI_FLAG_PRED_ORIG_INSN     0xF8767B08u
#define FW_UI_FLAG_PRED_FALLTHROUGH   0x403A8D9CULL
#define FW_UI_FLAG_PRED_SKIP          0x403A8DA8ULL

/* Slot 38: Image Quality 0x02D entry row-hide site (bl 0x403BCB68 after hiding 0x286F/0x2BC3) */
#define FW_UI_QUAL_MENU_HIDE_VA       0x405EEF90ULL

/* Slot 39: LCD i-menu quality per-option gray check (position-independent cmp w0, #0xc) */
#define FW_UI_IMENU_QUAL_LCD_VA          0x404607ECULL
#define FW_UI_IMENU_QUAL_LCD_ORIG_INSN   0x7100301Fu
#define FW_UI_IMENU_QUAL_LCD_FALLTHROUGH 0x404607F0ULL
#define FW_UI_IMENU_QUAL_LCD_SKIP        0x40460824ULL

/* Slot 40: EVF i-menu quality per-option gray check (position-independent cmp w0, #0xc) */
#define FW_UI_IMENU_QUAL_EVF_VA          0x4049A0ECULL
#define FW_UI_IMENU_QUAL_EVF_ORIG_INSN   0x7100301Fu
#define FW_UI_IMENU_QUAL_EVF_FALLTHROUGH 0x4049A0F0ULL
#define FW_UI_IMENU_QUAL_EVF_SKIP        0x4049A114ULL

/* Slot 41: LiveView HUD quality property 0x2403 readers (all 3 bl fw_prop_get sites) */
#define FW_LV_HUD_QUAL_0_VA           0x404DA05CULL /* JPEG size [L]/[M]/[S] widget dimming */
#define FW_LV_HUD_QUAL_1_VA           0x404DA168ULL /* RAW size [L]/[M]/[S] widget dimming */
#define FW_LV_HUD_QUAL_2_VA           0x404E9530ULL /* Top-right NORM/RAW/RAW+N icon mapper */

/* Slot 42: Photo Menu (0x01A) right-hand quality label & 0x02D initial cursor/mark (0x405EEAF4) */
#define FW_UI_QUAL_PREF_IDX_0_VA      0x405EDD30ULL /* 0x01A Photo Shooting Menu refresh */
#define FW_UI_QUAL_PREF_IDX_1_VA      0x405EEF34ULL /* 0x02D Image Quality leaf page entry */

/* ---- LiveView HUD Video Frame Size / Frame Rate Property 0x243E (computed by 0x406B2F68 -> [0x0A02980778]) ---- */
#define FW_PROP_ID_LV_HUD_VID_FMT       0x243Eu /* LiveView HUD video resolution/fps icon index */
#define FW_LV_HUD_VID_FMT_CACHE_VA      0x0A02980778ULL
#define FW_LV_HUD_VID_FMT_6K_30_STAR    96u     /* 6.0K P* 30 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_6K_30         97u     /* 6.0K P  30 (16:9) */
#define FW_LV_HUD_VID_FMT_6K_25_STAR    98u     /* 6.0K P* 25 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_6K_25         99u     /* 6.0K P  25 (16:9) */
#define FW_LV_HUD_VID_FMT_6K_24_STAR    100u    /* 6.0K P* 24 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_6K_24         101u    /* 6.0K P  24 (16:9) */
#define FW_LV_HUD_VID_FMT_4K_30_STAR    106u    /* 4.0K P* 30 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_4K_30         107u    /* 4.0K P  30 (16:9) */
#define FW_LV_HUD_VID_FMT_4K_25_STAR    108u    /* 4.0K P* 25 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_4K_25         109u    /* 4.0K P  25 (16:9) */
#define FW_LV_HUD_VID_FMT_4K_24_STAR    110u    /* 4.0K P* 24 (OpenGate 3:2) */
#define FW_LV_HUD_VID_FMT_4K_24         111u    /* 4.0K P  24 (16:9) */

/* ---- Stock Z5 II C1.20 PNG Icon Resource Table & Lookup Engine (verified against stock MAIN) ---- */
#define FW_PNG_ASSET_TABLE_VA           0x4316BEB8ULL /* 6640 x 24 B descriptors: {u16 flags, u32 size, ..., u64 png_ptr} */
#define FW_PNG_ASSET_COUNT_VA           0x0A02822518ULL
#define FW_PNG_ASSET_TABLE_PTR_VA       0x0A03058E38ULL /* RAM ptr -> 0x4316BEB8 (registered by 0x40339064) */
#define FW_PNG_ASSET_MAP_PTR_VA         0x0A03058E40ULL /* RAM ptr -> icon_id->idx map (registered by 0x4033907C) */
#define FW_PNG_ASSET_GET_VA             0x40339094ULL /* void (int *idx_ptr, asset_out_t *out) */
#define FW_PNG_ASSET_GET_MAPPED_VA      0x403390FCULL /* void (u32 icon_id, u32 *sz_out, u64 *ptr_out) */
#define FW_HUD_VID_FMT_COMPUTE_VA       0x406B2F68ULL /* prop 0x243E compute fn (5 ptrs at 0x0A0296C6A8..C848) */

/* ---- Stock Z5 II C1.20 Native 72x36 PNG Icon IDs (0x4316BEB8) & Video Menu 0x105 Item IDs ---- */
#define FW_VIDEO_MENU_ITEM_FSFR         0x2D41u /* 0x105 Frame size/frame rate row */
#define FW_ICON_6K_30_STAR              6188u   /* 6.0K P* 30 */
#define FW_ICON_6K_30                   6189u   /* 6.0K P  30 */
#define FW_ICON_6K_25_STAR              6190u   /* 6.0K P* 25 */
#define FW_ICON_6K_25                   6191u   /* 6.0K P  25 */
#define FW_ICON_6K_24_STAR              6192u   /* 6.0K P* 24 */
#define FW_ICON_6K_24                   6193u   /* 6.0K P  24 */
#define FW_ICON_4K_30_STAR              6198u   /* 4.0K P* 30 */
#define FW_ICON_4K_30                   6199u   /* 4.0K P  30 */
#define FW_ICON_4K_25_STAR              6200u   /* 4.0K P* 25 */
#define FW_ICON_4K_25                   6201u   /* 4.0K P  25 */
#define FW_ICON_4K_24_STAR              6202u   /* 4.0K P* 24 */
#define FW_ICON_4K_24                   6203u   /* 4.0K P  24 */

/* ---- Stock Z5 II C1.20 LiveView HUD N-LOG & ASSIST Icon IDs (0x4316BEB8, flags=0x0100) ---- */
#define FW_PNG_ASSET_FLAGS_GRAY8        0x0100u /* 8-bit grayscale PNG descriptor flags */
#define FW_ICON_MENU_TOGGLE_ON          0x1259u /* 96x46 RGBA (flags=0): stock ON switch (yellow LED) */
#define FW_ICON_MENU_TOGGLE_ON_DIM      0x125Au /* 96x46 RGBA (flags=0): stock ON switch (disabled) */
#define FW_ICON_MENU_TOGGLE_OFF         0x125Bu /* 96x46 RGBA (flags=0): stock OFF switch (grey LED) */
#define FW_ICON_MENU_TOGGLE_OFF_DIM     0x125Cu /* 96x46 RGBA (flags=0): stock OFF switch (disabled) */
#define FW_ICON_NLOG_SOLID              2681u   /* 0x0A79: 64x32 N-LOG solid (white fg) */
#define FW_ICON_NLOG_OUTLINE            2682u   /* 0x0A7A: 68x36 N-LOG outline (black 2px halo) */
#define FW_ICON_ASSIST_SOLID            2724u   /* 0x0AA4: 64x32 (ASSIST) solid (white fg) */
#define FW_ICON_ASSIST_OUTLINE          2725u   /* 0x0AA5: 68x36 (ASSIST) outline (black 2px halo) */
#define FW_ICON_ASSIST_IMENU            5955u   /* 0x1743: 72x36 (ASSIST) i-menu icon */

/* ---- Stock Z5 II C1.20 LiveView HUD ASSIST Slot Visibility (Slots 43, 44, 63) ---- */
#define FW_HUD_SLOT_VIEW_ASSIST_STATE   0x15u   /* HUD state slot: View Assist active boolean */
#define FW_HUD_SLOT_ASSIST              0x45u   /* HUD icon slot: (ASSIST) badge below A */
#define FW_HUD_STATE_ASSIST_VIS_VA      0x0A03435E28ULL /* [0x0A03435E08 + 0x20]: cached View Assist vis */
#define FW_HUD_STATE_G11_VA             0x0A03435F49ULL /* [0x0A03435E08 + 0x141]: cached g11 flag */
#define FW_HUD_PREV_G11_VA              0x0A03436605ULL /* [0x0A034364C4 + 0x141]: prev g11 dirty compare */
#define FW_HUD_SLOT_45_DIRTY_VA         0x0A02835BD8ULL /* slot 0x45 dirty flag (checked by 0x40431c24) */
#define FW_HUD_SLOT_45_E0_VA            0x0A0283FD80ULL /* slot 0x45 outline entry: +0=dirty, +1=visible */
#define FW_HUD_SLOT_45_E1_VA            0x0A0283FDD0ULL /* slot 0x45 solid entry:   +0=dirty, +1=visible */
#define FW_HUD_SET_SLOT_VIS_VA          0x4041B1DCULL   /* void (u32 slot, u32 vis) */
#define FW_HUD_GET_SLOT_VIS_VA          0x404197F4ULL   /* u32 (u32 slot) */

/* ---- Stock Z5 II C1.20 LiveView HUD Picture Control Icon Tables (0x429BE3DC/530) ---- */
#define FW_HUD_PC_SOLID_TBL_VA          0x429BE3DCULL /* 170 x u16: 64x32 solid white PC HUD icons */
#define FW_HUD_PC_OUTLINE_TBL_VA        0x429BE530ULL /* 170 x u16: 68x36 outline black PC HUD icons */
#define FW_HUD_PC_ICON_COUNT            170u

/* ---- Stock Z5 II C1.20 Decoded PNG Bitmap Cache (0x402fbbcc -> 0x0A02FBA6B8 + 0x10) ---- */
#define FW_PNG_CACHE_LIST_VA            0x0A02FBA6C8ULL /* Linked list of {u32 icon_id, ...} */

#endif /* Z52_HUD_ADDRS_H */

#ifndef Z52_OG_ADDRS_H
#define Z52_OG_ADDRS_H

#include <stdint.h>

/* Stock AVC proxy SPS, 24 bytes each, ordered by rate code 6/7/8. */
#define FW_OG_SPS_30_VA 0x428D11F8ULL
#define FW_OG_SPS_25_VA 0x428D1214ULL
#define FW_OG_SPS_24_VA 0x428D122CULL

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) OpenGate 6K/4K 3:2
 * firmware target addresses, table VAs, and hardware constants.
 *
 * Verified directly against stock local/unpacked_z52/eg2270_0120i0.bi
 * (base VA = 0x40160000, .data VA = 0x0A02808000).
 *
 * All addresses live here so Layer 2 (runtime/z52_loader.*) and Layer 3
 * (features/video/nraw_opengate/) contain zero raw Z5 II addresses.
 */

/* ---- Settings & N-RAW state words (.data / RAM, resolved via 0x40FE9B64) ---- */
#define FW_OG_SHOOT_MODE_VA         0x0A03EB4A24ULL  /* key 0x00000003: 0=Photo, 1=Video */
/* Outer power state (single writer 0x40D643BC -> 0x40D645AC): 1=RUNNING, 2=SHUTTING_DOWN, 3=RESUMING. */
#define FW_OG_POWER_STATE_VA        0x0A035B1458ULL
#define FW_OG_POWER_SHUTDOWN        2u
/* LiveView comparison early exits at 0x40F55CF8..0x40F55D00. */
#define FW_OG_LV_MODE_VA            0x0A03D1B184ULL
#define FW_OG_LV_PHASE_VA           0x0A03D1B198ULL
#define FW_OG_VIDEO_FILE_TYPE_VA    0x0A03EA2360ULL  /* key 0x06000F06: 6=N-RAW */
#define FW_OG_NRAW_SIZE_VA          0x0A03EA2590ULL  /* key 0x05000F4E: 4=4K FX, 5=4K DX, 6=6K FX */
#define FW_OG_NRAW_RATE_VA          0x0A03EA2598ULL  /* key 0x05000F50: 4=60p,5=50p,6=30p,7=25p,8=24p */

/* Settings group 0x10, constructed by 0x40FEB1BC and 0x40FEB2B0. */
#define FW_OG_SETTINGS_BASE       0x0A03E9C3E0ULL
#define FW_OG_SETTINGS_LEN        0x18638u
#define FW_OG_SETTINGS_TABLE      0x0A02961038ULL
#define FW_OG_SETTINGS_COUNT      154u
#define FW_OG_BANK_FIRST          25u
#define FW_OG_BANK_BASE           0x0A03EA2348ULL
#define FW_OG_BANK_COUNT          6u
#define FW_OG_BANK_BYTES          0x2C0u
#define FW_OG_GLOBAL_RATE_ROW_VA    0x0A0331F188ULL  /* 24B global N-RAW rate row (caller 0x40D24468) */

#define FW_PROP_NRAW_SIZE           0x05000F4Eu
#define FW_PROP_NRAW_RATE           0x05000F50u

/* ---- EXPEED 7 TENC compression factor tables & N-RAW ring budget (.data) ---- */
#define FW_OG_TENC_FACTOR_TBL0_VA   0x0A02AF52C0ULL  /* 9 x u32: {10,20,30,40,50,60,70,15,25} */
#define FW_OG_TENC_FACTOR_TBL1_VA   0x0A02AF5310ULL  /* 9 x u32: read by 0x40E550DC (nraw_budget) */
#define FW_OG_RING_PLAN_VA          0x0A02B47A1CULL  /* total=1350841344, slot=7763456, count=174 */
#define FW_OG_RING_SLOT_BYTES       7763456ULL       /* 0x00767600 bytes per N-RAW ring slot */
#define FW_OG_NRAW_BUDGET_TYPE      10u              /* Movie N-RAW request type (never still HE type 12) */
#define FW_OG_HIGH_INDEX_6K         8u               /* Factor index 8 = 2.5 bpp (7,650,816 B @ 6060x4040) */

/* ---- FX 4K N-RAW mode dimension table (.data) ---- */
#define FW_OG_NRAW_FX_DIMS_VA       0x0A02996190ULL  /* 3 x {u16 pad, u16 fps, u16 h=2268, u16 w=4032} */
#define FW_OG_NRAW_FX_DIMS_COUNT    3u               /* 30p, 25p, 24p */

/* ---- NCTG metadata descriptor function-pointer slots (.data) ---- */
#define FW_OG_NCTG_WIDTH_PTR_VA     0x0A02987CB0ULL  /* stock 0x406DB514 -> writes [a1 + 0xA4] */
#define FW_OG_NCTG_HEIGHT_PTR_VA    0x0A02987CF0ULL  /* stock 0x406DB594 -> writes [a1 + 0xA6] */
#define FW_OG_NCTG_PROXY_PTR_VA     0x0A02988070ULL  /* stock 0x406DB9D4 -> writes [a1 + 0x102..0x104] */
#define FW_OG_NCTG_CROP_PTR_VA      0x0A02988670ULL  /* stock 0x406DC2AC -> writes [a1 + 0x336..0x344] */

/* ---- Sensor plan records, frontend blocks & geometry .data tables ---- */
#define FW_OG_REC6_VA               0x0A029842B8ULL  /* 6K plan record: +2/+0x19E/+0x1F4=3432, +0x202=16B block */
#define FW_OG_REC4_VA               0x0A029844D4ULL  /* 4K plan record: +2/+0x19E=3432, +0x1F4=2288, +0x202=16B block */
#define FW_OG_BLOCK_OPEN_VA         0x0A02BB3058ULL  /* 16B 3:2 photo sensor frontend block */
#define FW_OG_BLOCK_STOCK_VA        0x0A02BB3078ULL  /* 16B 16:9 stock movie sensor frontend block */

/* Sensor setup's two memcpy destinations in 0x4108AD8C..0x4108ADC0 */
#define FW_OG_SENS_COPY1_VA         0x0A04A1B030ULL  /* 0x1C bytes copied from rec + 0x000 */
#define FW_OG_SENS_COPY2_VA         0x0A04A1B04CULL  /* 0x78 bytes copied from rec + 0x19C */
#define FW_OG_SENS_COPY2_LEN        0x78u

/* 10 static .data u16 words swapped atomically by og_sync (6K vs 4K separated) */
#define FW_OG_RAW_ROWS_VA           0x0A02BB28D6ULL  /* area 2 RAW source rows: 3432 <-> 4040 (kind != 0) */
#define FW_OG_READOUT_ROWS_VA       0x0A02BB2902ULL  /* area 2 readout rows:    3432 <-> 4040 (kind != 0) */
#define FW_OG_ACTIVE_ROWS_VA        0x0A02BB292EULL  /* area 2 active rows:     3402 <-> 4032 (kind == 6) */
#define FW_OG_SZ_RECT_ROWS_VA       0x0A02BB30DEULL  /* size rect rows (+0x06): 3432 <-> 4040 (kind != 0) */
#define FW_OG_SZ_6K_TOP_VA          0x0A02BB30E2ULL  /* 6K active top offset:     14 <->    4 (kind == 6) */
#define FW_OG_SZ_6K_ROWS_VA         0x0A02BB30E6ULL  /* 6K active rows:         3402 <-> 4032 (kind == 6) */
#define FW_OG_SZ_4K_TOP_VA          0x0A02BB3112ULL  /* 4K active top offset:     10 <->    2 (kind == 4) */
/* Note: 4K active rows (2268) is an inline immediate `mov w16, #0x8dc` at 0x4103D6A8 on Z5 II,
 * patched via the register-preserving B-tail hook at 0x4103D6C8 -> 0x4103E070 (og_size_4k). */

/* ---- Verified Z5 II C1.20 firmware function addresses (reference) ---- */
#define FW_OG_FN_PLAN               0x4103D000ULL  /* Sensor plan selector (BL 0x4103B3BC, B 0x4103AEB4) */
#define FW_OG_FN_PLAN_TYPE_MOV      0x4103E540ULL  /* Movie plan-type chooser (B 0x4103BB48 in 0x4103BAE0) */
#define FW_OG_FN_DIMS               0x4103B37CULL  /* Sensor dims query (5 BL callers) */
#define FW_OG_FN_MEMCPY             0x4124E400ULL  /* Firmware memcpy (BL 0x4108ADC0 in sensor setup) */
#define FW_OG_FN_SIZE_6K_TARGET     0x4103DB28ULL  /* Target of 6K size-block tail B at 0x4103D638 */
#define FW_OG_FN_SIZE_4K_TARGET     0x4103E070ULL  /* Target of 4K size-block tail B at 0x4103D6C8 */
#define FW_OG_FN_CLASSIFY           0x41143EECULL  /* Sensor-mode classifier (17 BL callers; type 5 FX 9 -> 8) */
#define FW_OG_FN_NRAW_BUDGET        0x40E550DCULL  /* TENC N-RAW frame budget (2 BL: 0x40E54C74, 0x40E54DE8) */
#define FW_OG_FN_NRAW_HEADER        0x4107C468ULL  /* NRAW box header builder (2 BL: 0x40E66FD8, 0x40E67040) */

#endif /* Z52_OG_ADDRS_H */

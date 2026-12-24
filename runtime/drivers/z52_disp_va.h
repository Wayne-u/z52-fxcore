#ifndef Z52_DISP_VA_H
#define Z52_DISP_VA_H

#include <stddef.h>
#include <stdint.h>
#include "z52_disp_va_addrs.h"
#include "z52_lut_io.h"
#include "z52_ram.h"

/*
 * Layer 2 — Reusable EXPEED 7 DISP Direct Input View Assist Driver (Pure-RO).
 *
 * ZERO feature policy, ZERO feature-to-feature coupling, ZERO writable .data/.bss.
 * Provides:
 *   1. Stock Mode-1 & Mode-0 backup/restore and atomic CB cache invalidation (0x0A02F8DFA1 -> 0xFF).
 *   2. Priority-arbitrated Mode-1 ownership:
 *        - Baseline layer (e.g. Multi-Log N-Log / S-Log3 / Log3G10 tables + tag)
 *        - Custom override layer (e.g. Video Log LUT .ZVL fitted bundle)
 *      Updates to baseline while custom override is active are stored without clobbering
 *      live hardware tables, and restored automatically when custom override clears.
 *   3. Arbitrated Mode-0 ownership (Video SDR / Photo LV clients) with clean stock restoration.
 *   4. Applies pre-fitted .ZVL (Curve A + 3x3 Q10 Matrix + Curve B) LCD + EVF OLED
 *      hardware bundles with zero runtime fitting cost.
 */

#define Z52_DISP_VA_MAGIC           0x5A355641u /* "Z5VA" */
#define Z52_DISP_VA_VERSION         1u

/* Mode-0 custom owner IDs (non-zero) */
#define Z52_DISP_VA_M0_OWNER_NONE      0u
#define Z52_DISP_VA_M0_OWNER_VIDEO_SDR 1u
#define Z52_DISP_VA_M0_OWNER_PHOTO_LV  2u

/* LiveView HUD ASSIST/LUT/FC badge state (shared between Layer-3 policy & HUD hooks).
 * Priority: False Color (FC) > Video Log LUT (LUT) > Stock g11 (ASSIST). */
#define Z52_LUT_HUD_STOCK              0u /* FC OFF & LUT OFF -> stock g11 / (ASSIST) */
#define Z52_LUT_HUD_SHOW_LUT           1u /* FC OFF & Video Log LUT ON -> show (LUT) */
#define Z52_LUT_HUD_SHOW_FC            2u /* False Color ON (highest priority) -> show (FC) */

/* Dedicated Layer-2 state RAM slot (1,024 B <= 4,096 B; Z52_RAM_DISP_VA_VA/SIZE via z52_ram.h). */

typedef struct z52_disp_va_state {
    uint32_t magic;                  /* +0x00: Z52_DISP_VA_MAGIC */
    uint32_t version;                /* +0x04: Z52_DISP_VA_VERSION */
    uint32_t backup_ready;           /* +0x08: 1 once stock Mode-1 tables backed up */
    uint32_t baseline_tag;           /* +0x0C: active baseline ID (e.g. 0=N-Log, 1=S-Log3, 2=Log3G10) */
    uint32_t m1_override_active;     /* +0x10: 1 while Mode-1 custom override owns HW tables */
    uint32_t m0_owner;               /* +0x14: Z52_DISP_VA_M0_OWNER_* */
    uint32_t upload_count;           /* +0x18: total hardware .data write/restore events */
    uint32_t cb_inv_count;           /* +0x1C: total CB invalidations issued */
    uint64_t base_mat_lcd_va;        /* +0x20: registered Mode-1 baseline LCD mat (0 = stock backup) */
    uint64_t base_mat_evf_va;        /* +0x28: registered Mode-1 baseline EVF mat (0 = stock backup) */
    uint64_t base_curb_lcd_va;       /* +0x30: registered Mode-1 baseline LCD curb (0 = stock backup) */
    uint64_t base_curb_evf_va;       /* +0x38: registered Mode-1 baseline EVF curb (0 = stock backup) */
    /* Stock Mode-1 .data backup (608 B) captured before first write */
    uint8_t  stock_m1_mat_lcd[24];
    uint8_t  stock_m1_mat_evf[24];
    uint8_t  stock_m1_mat_lcd1[24];
    uint8_t  stock_m1_mat_evf1[24];
    uint8_t  stock_m1_curb_lcd[128];
    uint8_t  stock_m1_curb_evf[128];
    uint8_t  stock_m1_curb_lcd1[128];
    uint8_t  stock_m1_curb_evf1[128];
    /* Stock Mode-0 .data backup (m0=0|1, IX=0|1: 192 B mat + 1024 B curb = 1216 B) */
    uint8_t  m0_backup_ready;
    uint8_t  _m0_pad[3];
    uint8_t  stock_m0_mat[8][24];
    uint8_t  stock_m0_curb[8][128];
    /* LiveView HUD state (fits cleanly within 4 KiB DISP VA page) */
    uint32_t lut_hud_state;
    uint32_t lut_hud_forced;
    uint32_t lut_hud_gen;
    uint32_t lut_hud_applied_gen;
} z52_disp_va_state_t;

_Static_assert(sizeof(z52_disp_va_state_t) <= Z52_RAM_DISP_VA_SIZE,
               "z52_disp_va_state_t exceeds Z52_RAM_DISP_VA_SIZE");

static inline volatile z52_disp_va_state_t *z52_disp_va_state(void) {
    return (volatile z52_disp_va_state_t *)(uintptr_t)Z52_RAM_DISP_VA_VA;
}

/* Atomically invalidate EXPEED 7 DISP View Assist cache byte CB (0x0A02F8DFA1 -> 0xFF). */
void     z52_disp_va_invalidate_cb(void);

/* Ensure stock Mode-1 hardware View Assist tables are backed up once. */
void     z52_disp_va_ensure_backup(void);

/* Register/update the Mode-1 baseline (pass NULL pointers to select stock backup).
 * Applies immediately to hardware ONLY if no Mode-1 custom override is currently active. */
void     z52_disp_va_set_m1_baseline(
    uint32_t       tag,
    const uint8_t *mat_lcd_24,
    const uint8_t *mat_evf_24,
    const uint8_t *curb_lcd_128,
    const uint8_t *curb_evf_128);

/* Query the currently registered Mode-1 baseline tag (0 = stock). */
uint32_t z52_disp_va_get_baseline_tag(void);

/* Query whether a Mode-1 custom override currently owns hardware View Assist tables. */
uint32_t z52_disp_va_get_m1_override(void);

/* Return 1 iff the active Video File Type (0x06000F06) supports Log and its
 * per-codec Tone Mode (0x06000F3E/0F3D/0x04000F4D/0F4C) is N-Log (2), matching
 * stock C1.20 0x403A9A70. Returns 0 for H.264, H.265 8-bit, SDR, and HLG. */
uint32_t z52_disp_va_is_video_log_tone(void);

/* Set Mode-1 to SDR passthrough (LCD identity bypass + stock EVF OLED calibration)
 * for Video 3D LUT mode so DISP does not double-apply Log->Rec.709. */
void     z52_disp_va_set_m1_passthrough(void);

/* Release Mode-1 custom override and restore the active Mode-1 baseline (stock or registered). */
void     z52_disp_va_clear_m1_custom(void);

/* Apply the active Mode-1 baseline (stock N-Log / Multi-Log Rec.709) to Mode-0 (all m0=0|1, IX=0|1),
 * allowing Video LUT Slot 1 (Rec.709) to take effect even when stock g14 View Assist is OFF. */
void     z52_disp_va_set_m0_from_m1_baseline(uint32_t owner);

/* Release Mode-0 custom override for `owner` and restore exact stock Z5 II Mode-0 tables. */
void     z52_disp_va_clear_m0_custom(uint32_t owner);

/* Update/query LiveView HUD ASSIST/LUT badge state (Z52_LUT_HUD_*). */
void     z52_disp_va_set_lut_hud_state(uint32_t hud_state);
uint32_t z52_disp_va_get_lut_hud_state(void);
void     z52_disp_va_set_lut_hud_forced(uint32_t forced);
uint32_t z52_disp_va_get_lut_hud_forced(void);
uint32_t z52_disp_va_consume_lut_hud_dirty(void);

/* Evict a decoded PNG bitmap entry from Nikon's secondary PNG cache (0x0A02FBA6C8). */
void     z52_disp_va_png_cache_evict(uint32_t icon_id);

#endif /* Z52_DISP_VA_H */

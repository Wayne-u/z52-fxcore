#ifndef Z52_ISP_MIPU_H
#define Z52_ISP_MIPU_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_isp_mipu_addrs.h"
#include "z52_ram.h"

/*
 * Reusable EXPEED 7 ISP MIPU_LV (LiveView) & MIPU Main (Still Capture)
 * Hardware Color Pipeline Driver (Layer 2, Pure-RO).
 *
 * Drives EXPEED 7's hardware ISP engines:
 *   - LiveView : MIPU_LV @ 0x15140000 (Stage 1 M1 CMAT + Stage 2 RGB65 & 32-sector CPXS)
 *   - Still    : MIPU    @ 0x15100000 (Stage 1 M1 CMAT + Stage 2 RGB65 & 32-sector CPXS)
 * providing 0%-CPU hardware color grading in both LiveView and Still Capture (2A)
 * while keeping RAW/NEF sensor data 100% stock and untouched.
 *
 * Pure-RO code module: ZERO writable .data/.bss/.data.rel.ro globals; ZERO feature policy.
 */

#define Z52_ISP_MIPU_MAGIC         0x5A354D50u  /* "Z5MP" */
#define Z52_ISP_MIPU_VERSION       2u

/* Shoot-mode bitmask for gating hardware grading (bit 0 = Photo, bit 1 = Video) */
#define Z52_MIPU_SHOOT_PHOTO_ONLY  (1u << 0)
#define Z52_MIPU_SHOOT_VIDEO_ONLY  (1u << 1)
#define Z52_MIPU_SHOOT_ALL         (Z52_MIPU_SHOOT_PHOTO_ONLY | Z52_MIPU_SHOOT_VIDEO_ONLY)

/* Still Capture MIPU stage & path enable bitmask (runtime-tunable for staged verification) */
#define Z52_MIPU_STILL_EN_RGB65    (1u << 0)
#define Z52_MIPU_STILL_EN_CPXS     (1u << 1)
#define Z52_MIPU_STILL_EN_M1       (1u << 2)
#define Z52_MIPU_STILL_EN_FE       (1u << 3)
#define Z52_MIPU_STILL_EN_BE       (1u << 4)
#define Z52_MIPU_STILL_EN_RGB65_ONLY (Z52_MIPU_STILL_EN_RGB65 | Z52_MIPU_STILL_EN_FE | Z52_MIPU_STILL_EN_BE)
#define Z52_MIPU_STILL_EN_ALL      (Z52_MIPU_STILL_EN_RGB65 | Z52_MIPU_STILL_EN_CPXS | \
                                    Z52_MIPU_STILL_EN_M1 | Z52_MIPU_STILL_EN_FE | Z52_MIPU_STILL_EN_BE)

/* Grade descriptor flags */
#define Z52_MIPU_GRADE_VALID       (1u << 0)
#define Z52_MIPU_GRADE_MONO        (1u << 1)

/* Non-destructive per-frame Base Picture Control modes */
#define Z52_MIPU_BASE_STOCK        0u  /* Respect user's Nikon Picture Control */
#define Z52_MIPU_BASE_NEUTRAL      1u  /* Full native Stage-0 Neutral (0x03C2) recipe injection */

/* Native PC injection control flags (native_pc_flags @ +0x9DC) */
#define Z52_MIPU_NPC_BYPASS_2A     (1u << 0) /* Inject native PC only; bypass 2A M1/RGB65/CPXS */

/* Stock snapshot flags per pipe */
#define Z52_MIPU_SNAP_RGB65        (1u << 0)
#define Z52_MIPU_SNAP_CPXS         (1u << 1)

/* Dedicated Layer-2 state RAM slot (3,392 B <= 4,096 B; Z52_RAM_ISP_MIPU_VA/SIZE via z52_ram.h). */

/* Fitted EXPEED 7 MIPU_LV hardware color grade (800 B). */
typedef struct z52_mipu_grade {
    int16_t  cmat[9];                                                  /* +0x000: Q10 linear 3x3 (row-sum=1024) */
    uint16_t _pad0;                                                    /* +0x012 */
    uint16_t rgb65[3][FW_MIPU_S2_RGB65_POINTS];                        /* +0x014: 3 x 65 post-gamma sRGB (0..4095) */
    uint16_t _pad1;                                                    /* +0x19A */
    int16_t  cpxs[FW_MIPU_S2_CPXS_ROWS][FW_MIPU_S2_CPXS_SECTORS];      /* +0x19C: 6 x 32 Q8 per-hue HSL */
    uint32_t flags;                                                    /* +0x31C: Z52_MIPU_GRADE_* */
} z52_mipu_grade_t;

_Static_assert(sizeof(z52_mipu_grade_t) == 800u, "z52_mipu_grade_t must be 800 bytes");

/* Per-pipe (0 = primary single/dual-A, 1 = dual-B) stock snapshot & state (792 B). */
typedef struct z52_mipu_pipe_snap {
    uint32_t snap_flags;                                               /* +0x000: Z52_MIPU_SNAP_* */
    uint32_t applied_gen;                                              /* +0x004: last grade_gen applied */
    uint32_t was_applied;                                              /* +0x008: 1 if HW currently holds custom grade */
    uint32_t _pad0;                                                    /* +0x00C */
    uint16_t stock_rgb65[3][FW_MIPU_S2_RGB65_POINTS];                  /* +0x010: snapshot of Nikon RGB65 */
    uint16_t _pad1;                                                    /* +0x196 */
    int16_t  stock_cpxs[FW_MIPU_S2_CPXS_ROWS][FW_MIPU_S2_CPXS_SECTORS];/* +0x198: snapshot of Nikon CPXS */
} z52_mipu_pipe_snap_t;

_Static_assert(sizeof(z52_mipu_pipe_snap_t) == 792u, "z52_mipu_pipe_snap_t must be 792 bytes");

/* Unified Layer-2 MIPU_LV + MIPU Still driver state in RW state RAM (3,392 B <= 4,096 B). */
typedef struct z52_isp_mipu_ram {
    uint32_t magic;                /* +0x000: Z52_ISP_MIPU_MAGIC */
    uint32_t version;              /* +0x004: Z52_ISP_MIPU_VERSION (2) */
    uint32_t active;               /* +0x008: 1 when custom grade is enabled */
    uint32_t shoot_mode_mask;      /* +0x00C: Z52_MIPU_SHOOT_* bitmask */
    uint64_t fitted_src_va;        /* +0x010: source 17^3 ZLUT table VA currently fitted */
    uint32_t fitted_src_gen;       /* +0x018: source lut_gen when fitted */
    uint32_t grade_gen;            /* +0x01C: monotonically bumped on grade/active change */
    uint32_t fit_count;            /* +0x020: number of on-camera 3D LUT fits performed */
    uint32_t s1_apply_count;       /* +0x024: LV Stage 1 (CMAT) hardware applications */
    uint32_t s2_apply_count;       /* +0x028: LV Stage 2 (RGB65+CPXS) hardware applications */
    uint32_t restore_count;        /* +0x02C: LV clean stock restores on OFF / mode switch */
    uint32_t _hdr_pad[4];          /* +0x030..+0x03F */
    z52_mipu_grade_t     grade;    /* +0x040..+0x35F (800 B) */
    z52_mipu_pipe_snap_t pipe[2];  /* +0x360..+0x98F (1,584 B, LV primary & dual-B) */
    /* Still Capture MIPU (0x15100000) control & diagnostics (+0x990..+0x9FF, 112 B) */
    uint32_t still_enable;         /* +0x990: Z52_MIPU_STILL_EN_* bitmask */
    uint32_t still_fe_s1_hits;     /* +0x994: Frontend S1 hook hits (0x40E62114) */
    uint32_t still_fe_s2_hits;     /* +0x998: Frontend S2 hook hits (0x40E622B4) */
    uint32_t still_be_s1_hits;     /* +0x99C: Backend S1 hook hits (0x40E7538C) */
    uint32_t still_be_s2_hits;     /* +0x9A0: Backend S2 hook hits (0x40E75544) */
    uint32_t still_s1_apply_count; /* +0x9A4: Still Stage 1 (M1 CMAT) hardware applications */
    uint32_t still_s2_apply_count; /* +0x9A8: Still Stage 2 (RGB65/CPXS) hardware applications */
    uint32_t still_restore_count;  /* +0x9AC: Still clean stock restores */
    uint32_t still_bypass_count;   /* +0x9B0: Still bypasses (HEIF/Playback/non-Photo) */
    uint32_t still_last_cat;       /* +0x9B4: Last observed Backend M+0x000 category */
    uint32_t still_last_heif;      /* +0x9B8: Last observed Backend M+0x2FC HEIF flag */
    uint32_t still_last_flags;     /* +0x9BC: Last observed Still S2 stock dirty mask */
    uint32_t base_profile;         /* +0x9C0: Z52_MIPU_BASE_* (0=stock, 1=Neutral native injection) */
    uint32_t base_override_count;  /* +0x9C4: Reserved (0; legacy Neutral/Flat override removed) */
    uint64_t native_pc_recipe_va;  /* +0x9C8: Pointer to 344 B pure-RO native PC recipe */
    uint64_t native_pc_curve_va;   /* +0x9D0: Pointer to 578 B pure-RO 257-pt curve block */
    uint32_t native_pc_gen;        /* +0x9D8: Monotonic generation for native PC cache invalidation */
    uint32_t native_pc_flags;      /* +0x9DC: Z52_MIPU_NPC_* control flags */
    uint32_t lv_s0_inject_count;   /* +0x9E0: LiveView Stage-0 recipe injections */
    uint32_t still_s0_inject_count;/* +0x9E4: Still FE/BE Stage-0 recipe injections */
    uint32_t s2_curve_inject_count;/* +0x9E8: Stage-2 257-pt curve pointer injections */
    uint32_t native_pc_bypass_count;/* +0x9EC: Native PC bypasses (missing data / contention / HEIF) */
    uint32_t lv_s0_in_use;         /* +0x9F0: Atomic guard for lv_s0_saved_recipe */
    uint32_t still_s0_in_use;      /* +0x9F4: Atomic guard for still_s0_saved_recipe */
    uint32_t lv_npc_last_gen;      /* +0x9F8: Last native_pc_gen applied on LV S2 (0 = stock) */
    uint32_t still_npc_last_gen;   /* +0x9FC: Last native_pc_gen applied on Still S2 (0 = stock) */
    z52_mipu_pipe_snap_t still_pipe; /* +0xA00..+0xD17 (792 B, Still MIPU stock snapshot) */
    uint32_t lv_s0_ok;             /* +0xD18: 1 if last LV Stage-0 injected native PC cleanly */
    uint32_t still_s0_ok;          /* +0xD1C: 1 if last Still Stage-0 injected native PC cleanly */
    uint8_t  lv_s0_saved_recipe[FW_PC_RECIPE_SIZE];    /* +0xD20..+0xE77 (344 B) */
    uint8_t  still_s0_saved_recipe[FW_PC_RECIPE_SIZE]; /* +0xE78..+0xFCF (344 B) */
    uint8_t  _tail_pad[48];        /* +0xFD0..+0xFFF -> total 4,096 B */
} z52_isp_mipu_ram_t;

_Static_assert(sizeof(z52_isp_mipu_ram_t) == 4096u, "z52_isp_mipu_ram_t must be 4096 bytes");
_Static_assert(sizeof(z52_isp_mipu_ram_t) <= Z52_RAM_ISP_MIPU_SIZE,
               "z52_isp_mipu_ram_t exceeds Z52_RAM_ISP_MIPU_SIZE");
_Static_assert(offsetof(z52_isp_mipu_ram_t, still_enable) == 0x990u, "still_enable offset");
_Static_assert(offsetof(z52_isp_mipu_ram_t, still_pipe)   == 0xA00u, "still_pipe offset");

static inline volatile z52_isp_mipu_ram_t *z52_isp_mipu_ram(void) {
    return (volatile z52_isp_mipu_ram_t *)(uintptr_t)Z52_RAM_ISP_MIPU_VA;
}

/* ---- Control API ---- */

/* Publish a pre-fitted 800 B EXPEED 7 MIPU 2A grade directly (0 on-camera fitting; O(1) no-op if unchanged). */
void z52_isp_mipu_set_grade(const z52_mipu_grade_t *grade, uint32_t grade_key, uint32_t shoot_mode_mask);

/* Configure Still MIPU stage/path enable bitmask (Z52_MIPU_STILL_EN_*). */
void z52_isp_mipu_set_still_mask(uint32_t still_mask);

/* Configure non-destructive per-frame Auto Base Picture Control (Z52_MIPU_BASE_*). */
void z52_isp_mipu_set_base_profile(uint32_t base_profile);

/* Bind pure-RO native Picture Control recipe (344 B) and curve (578 B) for Stage-0/Stage-2 injection.
 * Passing (NULL, NULL) disables native PC injection and triggers Stage-2 stock curve reload. */
void z52_isp_mipu_set_native_pc(const uint8_t *recipe_344, const uint8_t *curve_578);

/* Configure native PC injection flags (Z52_MIPU_NPC_*). */
void z52_isp_mipu_set_native_pc_flags(uint32_t flags);

/* Picture Control Stage-0 HookSpec Callbacks (LV & Still FE/BE, before + after) */
void z52_isp_pc_lv_stage0_before(uint64_t *regs);
void z52_isp_pc_lv_stage0_after(uint64_t *regs);
void z52_isp_pc_still_stage0_before(uint64_t *regs);
void z52_isp_pc_still_stage0_after(uint64_t *regs);

/* Disable LiveView + Still hardware grading and schedule clean stock table restore. */
void z52_isp_mipu_clear(void);

/* Diagnostic helpers: total Stage 2 MIPU_LV and Still MIPU hardware applications. */
uint32_t z52_isp_mipu_apply_count(void);
uint32_t z52_isp_mipu_still_apply_count(void);

/* ---- LiveView HookSpec Callbacks (4 verified BL sites, before + after) ---- */

void z52_isp_mipu_s1_single_before(uint64_t *regs);
void z52_isp_mipu_s1_single_after(uint64_t *regs);
void z52_isp_mipu_s1_dual_before(uint64_t *regs);
void z52_isp_mipu_s1_dual_after(uint64_t *regs);

void z52_isp_mipu_s2_single_before(uint64_t *regs);
void z52_isp_mipu_s2_single_after(uint64_t *regs);
void z52_isp_mipu_s2_dual_before(uint64_t *regs);
void z52_isp_mipu_s2_dual_after(uint64_t *regs);

/* ---- Still Capture HookSpec Callbacks (4 verified BL sites, before + after) ---- */

void z52_isp_mipu_still_fe_s1_before(uint64_t *regs);
void z52_isp_mipu_still_fe_s1_after(uint64_t *regs);
void z52_isp_mipu_still_fe_s2_before(uint64_t *regs);
void z52_isp_mipu_still_fe_s2_after(uint64_t *regs);

void z52_isp_mipu_still_be_s1_before(uint64_t *regs);
void z52_isp_mipu_still_be_s1_after(uint64_t *regs);
void z52_isp_mipu_still_be_s2_before(uint64_t *regs);
void z52_isp_mipu_still_be_s2_after(uint64_t *regs);

#endif /* Z52_ISP_MIPU_H */

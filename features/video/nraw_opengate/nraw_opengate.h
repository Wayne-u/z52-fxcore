#ifndef Z52_FEAT_NRAW_OPENGATE_H
#define Z52_FEAT_NRAW_OPENGATE_H

#include <stdint.h>
#include "z52_gate.h"
#include "z52_settings.h"
#include "z52_og_addrs.h"

#define Z52_NRAW_OG_MAGIC          0x5A35324Eu  /* "Z52N" */
#define Z52_NRAW_OG_VERSION        3u

/* Quality tiers (TENC compression factor = bpp * 10) */
#define Z52_NRAW_QUAL_NORMAL_15    0u  /* Stock 1.5 bpp (factor 15) */
#define Z52_NRAW_QUAL_BASIC_10     1u  /* Basic 1.0 bpp (factor 10, V60 safe 4K/4K OG) */
#define Z52_NRAW_QUAL_LOW_08       2u  /* Low   0.8 bpp (factor  8, V60 safe 4K OG & 6K 16:9 24p) */
#define Z52_NRAW_QUAL_FINE_20      3u  /* Fine  2.0 bpp (factor 20, fast V60/V90) */

/* N-RAW frame format modes */
#define Z52_NRAW_FMT_4K_16_9       0u  /* Stock FX 4032x2268 */
#define Z52_NRAW_FMT_4K_3_2_OG     1u  /* 4K 3:2 OpenGate 4032x2688 */
#define Z52_NRAW_FMT_6K_16_9       2u  /* 6K 16:9 6048x3402 */
#define Z52_NRAW_FMT_6K_3_2_OG     3u  /* 6K 3:2 OpenGate 6048x4032 */

/* Layer-1 address aliases (all concrete Z5 II VAs live in firmware/z52_c120/z52_og_addrs.h) */
#ifndef FW_TENC_FACTOR_TBL0_VA
#define FW_TENC_FACTOR_TBL0_VA     FW_OG_TENC_FACTOR_TBL0_VA
#endif
#ifndef FW_TENC_FACTOR_TBL1_VA
#define FW_TENC_FACTOR_TBL1_VA     FW_OG_TENC_FACTOR_TBL1_VA
#endif
#ifndef FW_VIDEO_FILE_TYPE_VA
#define FW_VIDEO_FILE_TYPE_VA      FW_OG_VIDEO_FILE_TYPE_VA
#endif

#define Z52_TENC_NORMAL_IDX        7u
#define Z52_VIDEO_FILE_TYPE_NRAW   6u

#define Z52_DATA_NRAW_FX_DIMS_VA   FW_OG_NRAW_FX_DIMS_VA
#define Z52_DATA_NRAW_FX_COUNT     FW_OG_NRAW_FX_DIMS_COUNT

#define Z52_NCTG_WIDTH_PTR_VA      FW_OG_NCTG_WIDTH_PTR_VA
#define Z52_NCTG_HEIGHT_PTR_VA     FW_OG_NCTG_HEIGHT_PTR_VA
#define Z52_NCTG_PROXY_PTR_VA      FW_OG_NCTG_PROXY_PTR_VA
#define Z52_NCTG_CROP_PTR_VA       FW_OG_NCTG_CROP_PTR_VA

/* 24-byte N-RAW rate row in .rodata / RAM */
typedef struct z52_nraw_rate_row {
    uint16_t width;
    uint16_t height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t flags;
    uint64_t bits_per_second;
} z52_nraw_rate_row_t;

_Static_assert(sizeof(z52_nraw_rate_row_t) == 24u, "z52_nraw_rate_row_t must be 24 bytes");

typedef struct {
    uint64_t header[4];
    uint64_t descriptors[FW_OG_SETTINGS_COUNT][3];
    uint32_t banks[FW_OG_BANK_COUNT][FW_OG_BANK_BYTES / 4];
} z52_og_snapshot_t;

typedef struct z52_nraw_opengate_state {
    uint32_t magic;                     /* +0x000: Z52_NRAW_OG_MAGIC (0x5A35324E) */
    uint32_t version;                   /* +0x004: Z52_NRAW_OG_VERSION (3) */
    uint32_t quality_mode;              /* +0x008: 0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0 */
    uint32_t format_mode;               /* +0x00C: 0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG */
    uint32_t applied_tenc_factor;       /* +0x010: active TENC factor at idx 7 (15/10/8/20) */
    uint32_t applied_format;            /* +0x014: currently applied format_mode in .data */
    uint32_t active_w;                  /* +0x018: active width (4032 or 6048) */
    uint32_t active_h;                  /* +0x01C: active height (2268, 2688, 3402, or 4032) */
    uint32_t est_mbps;                  /* +0x020: estimated 24p bitrate in Mbps */
    uint32_t est_mb_per_s;              /* +0x024: estimated 24p write rate in MB/s */
    uint32_t v60_safe;                  /* +0x028: 1 if est_mb_per_s <= 60 MB/s, else 0 */
    uint32_t force_apply;               /* +0x02C: 1 = bypass shoot-mode/N-RAW check (QEMU/ctl testing) */
    uint32_t backup_ready;              /* +0x030: 1 once stock .data values are saved */
    uint32_t apply_count;               /* +0x034: number of .data apply transitions */
    uint32_t restore_count;             /* +0x038: number of stock restorations */
    uint32_t persist_loaded;            /* +0x03C: 1 once SNOR-persisted values synced */
    uint32_t hook_hits;                 /* +0x040: cumulative hook hit counter */
    uint32_t stock_tenc0_idx7;          /* +0x044: saved stock TENC0[7] (15) */
    uint32_t stock_tenc1_idx7;          /* +0x048: saved stock TENC1[7] (15) */
    uint32_t nctg_swapped;              /* +0x04C: 1 when NCTG .data pointers point to our wrappers */
    uint64_t stock_nctg_height_fn;      /* +0x050: saved height NCTG getter */
    uint64_t stock_nctg_proxy_fn;       /* +0x058: saved proxy NCTG writer */
    uint64_t stock_nctg_crop_fn;        /* +0x060: saved crop NCTG getter */
    uint16_t stock_mode_dims[6];        /* +0x068: saved 3x (h, w) from FW_OG_NRAW_FX_DIMS_VA */
    uint32_t cached_nraw_tone;          /* +0x074: synced tone mode between 0x04000F4C and 0x04000F4D */
    uint32_t vft_entry_cnt;             /* +0x078: Video file type (0x111) entry counter */
    uint32_t fsfr_entry_cnt;            /* +0x07C: Frame size/frame rate (0x113) entry counter */
    uint64_t stock_nctg_width_fn;       /* +0x080: saved width NCTG getter */
    uint64_t saved_rate_row_ptr[4];     /* +0x088..+0x0A7: per-CPU x1 (out_row) */
    uint64_t saved_active_geom_ptr[4];  /* +0x0A8..+0x0C7: per-CPU x1 (out_wh[2]) */
    uint64_t saved_coded_geom_ptr[4];   /* +0x0C8..+0x0E7: per-CPU x1 (out_wh[2]) */
    uint64_t saved_reduced_geom_ptr[4]; /* +0x0E8..+0x107: per-CPU x1 (out_wh[2]) */
    uint8_t  og_tables_swapped;         /* +0x108 */
    uint8_t  window_og;                 /* +0x109: last monitor selection */
    uint16_t proxy_fixes;               /* +0x10A: avcC SPS replacements */
    uint32_t og_synced_kind;            /* +0x10C: 0=stock, 4=4K 3:2, 6=6K 3:2 */
    uint16_t stock_og_u16[13];          /* +0x110..+0x129: saved stock sensor/plan/size row halfwords */
    uint8_t  stock_rec6_block[16];      /* +0x12A..+0x139: saved REC6+0x202 16B frontend block */
    uint8_t  stock_rec4_block[16];      /* +0x13A..+0x149: saved REC4+0x202 16B frontend block */
    uint16_t window_fixes;              /* +0x14A */
    uint8_t  rate_normal[4];            /* +0x14C: per CPU stock quality selector */
    uint32_t budget_caps;               /* +0x150: nraw_budget ring-slot cap hits */
    uint32_t hdr_fixes;                 /* +0x154: NRAW container header fix hits */
    uint32_t cls_fixes;                 /* +0x158: sensor-mode classifier (9 -> 8) fix hits */
    uint32_t size_fixes;                /* +0x15C: size-function tail-branch fix hits */
    uint32_t sens_fixes;                /* +0x160: sensor setup memcpy race-fix hits */
    uint32_t dims_fixes;                /* +0x164: dims query race-fix hits */
    uint32_t plan_type_fixes;           /* +0x168: 6K plan-type chooser fix hits */
    uint32_t og_sync_foreign;           /* +0x16C: non-zero if CAS saw unexpected value */
    uint64_t saved_active_in[4];        /* +0x170..+0x18F: per-CPU x0 for active_geom */
    uint64_t saved_coded_in[4];         /* +0x190..+0x1AF: per-CPU x0 for coded_geom */
    uint64_t saved_reduced_in[4];       /* +0x1B0..+0x1CF: per-CPU x0 for reduced_geom */
    uint64_t saved_plan_spec[4];        /* +0x1D0..+0x1EF: per-CPU x2 (spec) for og_plan */
    uint64_t saved_plan_type_ctx[4];    /* +0x1F0..+0x20F: per-CPU x0 (ctx) for plan_type_mov */
    uint64_t saved_dims_spec[4];        /* +0x210..+0x22F: per-CPU x0 (spec) for og_dims */
    uint64_t saved_dims_out[4];         /* +0x230..+0x24F: per-CPU x1 (out) for og_dims */
    uint64_t saved_sens_dst[4];         /* +0x250..+0x26F: per-CPU x0 (dst) for og_sens_copy */
    uint64_t saved_sens_src[4];         /* +0x270..+0x28F: per-CPU x1 (src) for og_sens_copy */
    uint64_t saved_cls_in[4];           /* +0x290..+0x2AF: per-CPU x0 (in) for og_cls */
    uint64_t saved_nraw_hdr_out[4];     /* +0x2B0..+0x2CF: per-CPU x3 (out) for og_nraw_header */
    uint32_t saved_sens_len[4];         /* +0x2D0..+0x2DF: per-CPU w2 (len) for og_sens_copy */
    uint32_t saved_nraw_hdr_mode[4];    /* +0x2E0..+0x2EF: per-CPU w0 (mode) for og_nraw_header */
    uint32_t pending_format;            /* +0x2F0: format + 1 during native FSFR OK, zero otherwise */
    uint32_t persist_failures;          /* +0x2F4: settings retained in RAM only */
    uint8_t  compare_format[4];         /* +0x2F8: per CPU candidate + 1 */
    uint8_t  replan_mark;               /* +0x2FC: one request per transition */
    uint8_t  replan_requests;
    uint8_t  lv_applies;
    uint8_t  plan_fallbacks;
    uint32_t restore_checked;           /* +0x300 */
    uint32_t restore_requests;
    uint32_t restore_result;
    uint32_t shadow_saves;
    z52_og_snapshot_t snapshots[4];
} z52_nraw_opengate_state_t;

_Static_assert(sizeof(z52_nraw_opengate_state_t) == 32592u, "update feature RAM size");
#ifdef Z52_RAM_NRAW_OPENGATE_SIZE
_Static_assert(sizeof(z52_nraw_opengate_state_t) <= Z52_RAM_NRAW_OPENGATE_SIZE,
               "z52_nraw_opengate_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_nraw_opengate_state_t *z52_nraw_og_state(void) {
#ifdef Z52_RAM_NRAW_OPENGATE_VA
    return (volatile z52_nraw_opengate_state_t *)(uintptr_t)Z52_RAM_NRAW_OPENGATE_VA;
#else
#  error "Z52_RAM_NRAW_OPENGATE_VA must be provided by generated z52_ram_slots.h"
#endif
}

void     z52_nraw_opengate_init(void);
void     z52_nraw_opengate_tick(void);
uint32_t z52_nraw_quality_menu_get(void);
void     z52_nraw_quality_menu_pick(uint32_t mode);
uint32_t z52_nraw_format_menu_get(void);
void     z52_nraw_format_menu_pick(uint32_t mode);

/* Native Frame size/frame rate (0x113) integration (unified z63patch-style [FX 3:2] rows) */
uint64_t z52_fsfr_entry(void *window);
void     z52_fsfr_pick_nraw(void *nav);

/* Shared HookSpec callbacks (BL, tail-call B, and register-preserving tail B) */
void     z52_nraw_rate_row_before(uint64_t *regs);
void     z52_nraw_rate_row_after(uint64_t *regs);
void     z52_og_active_geom_before(uint64_t *regs);
void     z52_og_settings_before(uint64_t *regs);
void     z52_og_ui_restore_before(uint64_t *regs);
void     z52_og_compare_before(uint64_t *regs);
void     z52_og_compare_after(uint64_t *regs);
void     z52_og_apply_before(uint64_t *regs);
void     z52_og_window_before(uint64_t *regs);
void     z52_og_view_mask_before(uint64_t *regs);
void     z52_og_proxy_sps_before(uint64_t *regs);
void     z52_og_active_geom_after(uint64_t *regs);
void     z52_og_coded_geom_before(uint64_t *regs);
void     z52_og_coded_geom_after(uint64_t *regs);
void     z52_og_reduced_geom_before(uint64_t *regs);
void     z52_og_reduced_geom_after(uint64_t *regs);
void     z52_og_plan_before(uint64_t *regs);
void     z52_og_plan_after(uint64_t *regs);
void     z52_og_plan_type_mov_before(uint64_t *regs);
void     z52_og_plan_type_mov_after(uint64_t *regs);
void     z52_og_dims_before(uint64_t *regs);
void     z52_og_dims_after(uint64_t *regs);
void     z52_og_sens_copy_before(uint64_t *regs);
void     z52_og_sens_copy_after(uint64_t *regs);
void     z52_og_size_6k_tail(uint64_t *regs);
void     z52_og_size_4k_tail(uint64_t *regs);
void     z52_og_cls_before(uint64_t *regs);
void     z52_og_cls_after(uint64_t *regs);
void     z52_og_budget_before(uint64_t *regs);
void     z52_og_nraw_header_before(uint64_t *regs);
void     z52_og_nraw_header_after(uint64_t *regs);

void     z52_nraw_video_menu_refresh(void *window);

#endif /* Z52_FEAT_NRAW_OPENGATE_H */

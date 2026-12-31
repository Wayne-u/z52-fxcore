#ifndef Z52_LV_PIPE_H
#define Z52_LV_PIPE_H

#include <stdint.h>
#include "z52_ram.h"
#include "z52_mem.h"
#include "z52_cam_state.h"
#include "z52_lut_io.h"

/* Passive check only. Never take a writable pointer from a DISP register.
 * The bus may carry the WB alias, even for a non-cacheable descriptor. */
static inline uint64_t z52_lv_direct_y_pa(uint64_t base) {
    volatile const uint32_t *r = (volatile const uint32_t *)(uintptr_t)base;
    if ((r[FW_DISP_DIRECT_CTRL / 4] & 3u) != 3u) return 0;
    uint64_t lo = r[FW_DISP_DIRECT_Y / 4];
    uint64_t hi = r[FW_DISP_DIRECT_Y / 4 + 1] & 15u;
    return z52_mem_to_pa(lo | (hi << 32), 1);
}

/*
 * 60-FPS Frame-Synchronized LiveView NV12/NV16 Display Pipeline (Pure-RO).
 *
 * Hooks Nikon Z5 II's LiveView Display Driver frame-submit call site
 * (0x402D5C28 -> bl 0x402D9094, stage="before") and applies AArch64 NEON
 * False Color grading in-place on the display-only Y/UV planes through the
 * Write-Back Cacheable MMU alias (0x0C40..0x0CFF / 0x0E00..0x0E3F via z52_mem.h)
 * BEFORE DISP0/DISP1 hardware scanout.
 *
 * Key properties:
 *   - Cacheable DRAM access + dc ivac / dc cvac (~1.0-1.5 ms/frame on Cortex-A53)
 *   - Hand-tuned AArch64 NEON vqtbl4q_u8/vqtbx4q_u8 planar 256-byte LUT kernel
 *   - Strict 8-bit format gating (fmt==3 NV16, fmt==4 NV12; 10-bit/packed skipped)
 *   - Exact active crop-box bounds (crop_x0/y0/x1/y1 from 0x0A02F8E144..E14A)
 *   - 4-slot double-apply ring guard (zero flicker on EVF+LCD / RSZ ring re-submits)
 *   - Zero recording / Still JPEG contamination (strictly display-out buffer)
 *
 * Note: Photo LiveView LUT runs in 0%-CPU hardware (ISP MIPU_LV); Video Log LUT
 * Slot 01 (Rec.709) runs in 0%-CPU hardware (DISP View Assist), while user slots
 * S02..S16 run 17^3 SWAR 4x2 + NEON Y 3D LUT through this shared pipeline.
 */

#define Z52_LV_OWNER_NONE       0u
#define Z52_LV_OWNER_FC         1u
#define Z52_LV_OWNER_LOG_LUT    2u
#define Z52_LV_OWNER_PHOTO_FX   4u

/* LiveView pipeline stage identifiers (read_only_analysis & display_geom reserved for future consumers). */
#define Z52_LV_STAGE_PRE_DISPLAY_PIXEL 1u
#define Z52_LV_STAGE_RO_ANALYSIS       2u
#define Z52_LV_STAGE_DISPLAY_GEOM      3u

/* Diagnostic bypass reason codes recorded per frame in z52_lv_pipe_cache_t.last_bypass_reason. */
#define Z52_LV_BYPASS_NONE                0u
#define Z52_LV_BYPASS_NO_REQUEST          1u
#define Z52_LV_BYPASS_WRONG_SHOOT_MODE    2u
#define Z52_LV_BYPASS_DISP_STATE          3u
#define Z52_LV_BYPASS_NOT_ISP_QUEUE       4u
#define Z52_LV_BYPASS_INVALID_DESC        5u
#define Z52_LV_BYPASS_UNSUPPORTED_FMT     6u
#define Z52_LV_BYPASS_INVALID_GEOM        7u
#define Z52_LV_BYPASS_UNMAPPED_BUF        8u
#define Z52_LV_BYPASS_BUSY_CONTENTION     9u
#define Z52_LV_BYPASS_TASK_ACTIVE_SLOT17 10u
#define Z52_LV_BYPASS_RETAIN_PRIMING     11u
#define Z52_LV_BYPASS_SCANOUT_PROTECT    12u
#define Z52_LV_BYPASS_GUARD_DEDUP        13u
#define Z52_LV_BYPASS_HSFC_PRECAP        14u
#define Z52_LV_BYPASS_FC_PRIORITY        15u

#define Z52_LV_CACHE_MAGIC      0x5A354C56u  /* "Z5LV" */
#define Z52_LV_GUARD_SLOTS      8u
#define Z52_LV_FC_MAX_BANDS     6u

/* Compact 5-byte contiguous constant color band descriptor for grayscale-base FC LUTs. */
typedef struct z52_lv_fc_band {
    uint8_t lo;
    uint8_t hi;
    uint8_t y;
    uint8_t cb;
    uint8_t cr;
} z52_lv_fc_band_t;

_Static_assert(sizeof(z52_lv_fc_band_t) == 5u, "z52_lv_fc_band_t must be 5 bytes");

/* Per-buffer double-grade guard slot (48 B x 8 = 384 B, covers 6-buffer RSZ rings). */
typedef struct z52_lv_guard_entry {
    uint64_t y_pa;       /* +0x00: canonical physical Y plane address (at crop_y0) */
    uint64_t uv_pa;      /* +0x08: canonical physical UV plane address (at crop_y0) */
    uint64_t active_va;  /* +0x10: active False Color LUT VA */
    uint32_t owner;      /* +0x18: Z52_LV_OWNER_* */
    uint32_t gen;        /* +0x1C: lv->lut_gen */
    uint32_t pre_fp;     /* +0x20: 8-point FNV-1a pixel fingerprint BEFORE grading */
    uint32_t post_fp;    /* +0x24: 8-point FNV-1a pixel fingerprint AFTER grading */
    uint32_t crop_xy;    /* +0x28: crop_x0 | (crop_w << 16) */
    uint32_t crop_wh;    /* +0x2C: crop_h | (is_nv12 << 16) */
} z52_lv_guard_entry_t;

_Static_assert(sizeof(z52_lv_guard_entry_t) == 48u, "z52_lv_guard_entry_t must be 48 bytes");

/* 1,600 B RAM block allocated via GateFeature.ram_bytes (Z52_RAM_GATE_VA).
 * Houses the 8-slot ring guard, 64-byte-aligned split 256-byte NEON Y/Cb/Cr
 * False Color LUTs, synchronous direct-submit descriptor, and retained-pair
 * state in L1D-hot cacheable RAM. */
typedef struct z52_lv_pipe_cache {
    uint32_t magic;                             /* +0x000: Z52_LV_CACHE_MAGIC */
    uint32_t guard_next;                        /* +0x004: next eviction index in guard[0..7] */
    uint64_t fc_cache_va;                       /* +0x008: unpacked source fc_lut_va */
    uint32_t fc_cache_gen;                      /* +0x010: lv->lut_gen when unpacked */
    uint32_t busy;                              /* +0x014: atomic in-progress lock (prevents overlap) */
    uint32_t task_active;                       /* +0x018: 1 once unlocked hook (0x402BF514) ran */
    uint8_t  fc_fast_banded;                    /* +0x01C: 1 if grayscale-base LUT with <=6 constant bands */
    uint8_t  fc_band_count;                     /* +0x01D: active constant color band count (0..6) */
    z52_lv_fc_band_t fc_bands[Z52_LV_FC_MAX_BANDS]; /* +0x01E..+0x03B: 30 B compact band table */
    uint32_t _hdr_pad;                          /* +0x03C..+0x03F: pad header to 64 B */
    z52_lv_guard_entry_t guard[Z52_LV_GUARD_SLOTS]; /* +0x040..+0x1BF: 384 B (8 x 48 B) */
    uint8_t  fc_y[256];                         /* +0x1C0..+0x2BF: 64B-aligned Y LUT */
    uint8_t  fc_cb[256];                        /* +0x2C0..+0x3BF: 64B-aligned Cb LUT */
    uint8_t  fc_cr[256];                        /* +0x3C0..+0x4BF: 64B-aligned Cr LUT */
    uint64_t direct_desc[FW_LV_DESC_MIN_SIZE / 8]; /* +0x4C0..+0x5DF: 288 B sync submit desc */
    uint64_t fc_input_y;                        /* +0x5E0: latest incoming raw Y VA */
    uint64_t fc_input_uv;                       /* +0x5E8: latest incoming raw UV VA */
    uint64_t fc_held_y;                         /* +0x5F0: retained (+0xA60) Y VA for slot 17 */
    uint64_t fc_held_uv;                        /* +0x5F8: retained (+0xA60) UV VA for slot 17 */
    uint64_t fc_held_desc;                      /* +0x600: paired slot-53 desc VA */
    uint32_t fc_dim;                            /* +0x608: buf_w | (buf_h << 16) */
    uint32_t fc_strides;                        /* +0x60C: ystride | (uvstride << 16) */
    uint32_t fc_origin;                         /* +0x610: crop_x0 | (crop_y0 << 16) */
    uint32_t fc_end;                            /* +0x614: crop_x1 | (crop_y1 << 16) */
    uint32_t fc_fmt;                            /* +0x618: format code (3 or 4) */
    uint32_t fc_inflight;                       /* +0x61C: 1 while slot 17 holds busy for FC */
    uint32_t fc_delayed;                        /* +0x620: count of delayed-frame FC submits */
    uint32_t fc_no_retain_streak;               /* +0x624: consecutive frames without +0xA60 retain */
    uint32_t frame_seq;                         /* +0x628: monotonic frame evaluation sequence */
    uint32_t last_owner;                        /* +0x62C: last resolved Z52_LV_OWNER_* */
    uint32_t last_bypass_reason;                /* +0x630: Z52_LV_BYPASS_* for latest frame */
    uint32_t pb_lut_inhibit_mask;               /* +0x634: bitmask suppressing Playback/MoviePlay LUT (e.g. Live Photo) */
    uint32_t menu_exit_state;                   /* +0x638: atomic 0=IDLE, 1=ARMED, 2=CONSUMED (fail-closed Frame 0) */
    uint32_t _reserved[1];                      /* +0x63C..+0x63F: pad to 1,600 B (0x640) */
} z52_lv_pipe_cache_t;

_Static_assert(sizeof(z52_lv_pipe_cache_t) == 1600u, "z52_lv_pipe_cache_t must be 1600 bytes");
_Static_assert(offsetof(z52_lv_pipe_cache_t, guard) == 0x40u, "guard must remain 64B-aligned at +0x40");
#ifdef Z52_RAM_GATE_SIZE
_Static_assert(sizeof(z52_lv_pipe_cache_t) <= Z52_RAM_GATE_SIZE, "z52_lv_pipe_cache_t exceeds gate RAM");
#endif

static inline z52_lv_pipe_cache_t *z52_lv_pipe_cache(void) {
#ifdef Z52_RAM_GATE_VA
    return (z52_lv_pipe_cache_t *)(uintptr_t)Z52_RAM_GATE_VA;
#else
#  error "Z52_RAM_GATE_VA must be provided by generated z52_ram_slots.h"
#endif
}

static inline int z52_lv_node_matches(uintptr_t base, uintptr_t node,
                                      uint64_t y, uint64_t uv, uint32_t fmt) {
    uintptr_t offset = node - (base + FW_LV_QUEUE_FIRST);
    if (offset >= 8u * FW_LV_QUEUE_NODE_SIZE || offset % FW_LV_QUEUE_NODE_SIZE) return 0;
    return *(volatile const uint8_t *)node == 1 &&
           *(volatile const uint64_t *)(node + 0xb0) == FW_LV_RELEASE_FN &&
           *(volatile const uint64_t *)(node + 0x20) == y &&
           *(volatile const uint64_t *)(node + 0x28) == uv &&
           *(volatile const uint32_t *)(node + 0x30) == fmt;
}

/* Only accept the last observed pair while the producer still owns it.
 * At submission +A58 has moved to +A60. +A68 is next for release. */
static inline int z52_lv_retained(uint64_t y, uint64_t uv, uint32_t fmt) {
    /* 40CDA718..734 maps queue 3 to selector 2. Queue 1 bypasses slot 53. */
    for (unsigned i = 0; i < 4; ++i) {
        if (i == 1) continue;
        uintptr_t base = FW_LV_QUEUE_VA + i * FW_LV_QUEUE_STRIDE;
        volatile const uint64_t *prev = (volatile const uint64_t *)(base + FW_LV_QUEUE_PREV);
        if (prev[-1]) continue; /* +A58 must be clear during submission */
        uintptr_t node = *prev;
        if (z52_lv_node_matches(base, node, y, uv, fmt) && *prev == node && !prev[-1]) return 1;
    }
    return 0;
}

/* Returns 1 if (y, uv, fmt) belongs to an active ISP LiveView queue node (release_fn ==
 * FW_LV_RELEASE_FN), distinguishing LiveView behind a menu overlay (disp_state == 2) from
 * Playback frames (which never use the ISP LiveView queue). */
static inline int z52_lv_is_isp_queue_frame(uint64_t y, uint64_t uv, uint32_t fmt) {
    for (unsigned i = 0; i < 4; ++i) {
        if (i == 1) continue;
        uintptr_t base = FW_LV_QUEUE_VA + i * FW_LV_QUEUE_STRIDE;
        volatile const uint64_t *prev = (volatile const uint64_t *)(base + FW_LV_QUEUE_PREV);
        if (z52_lv_node_matches(base, prev[-1], y, uv, fmt) ||
            z52_lv_node_matches(base, prev[0], y, uv, fmt)) {
            return 1;
        }
        /* Scan the 8-node ring in case +A58/+A60 already rotated */
        for (unsigned n = 0; n < 8u; ++n) {
            uintptr_t node = base + FW_LV_QUEUE_FIRST + n * FW_LV_QUEUE_NODE_SIZE;
            if (z52_lv_node_matches(base, node, y, uv, fmt)) return 1;
        }
    }
    return 0;
}

/* 402D9094 consumes fmt, Y and UV synchronously. Hold busy through return. */
static inline uint64_t z52_lv_direct_desc(z52_lv_pipe_cache_t *cache, uint32_t fmt,
                                          uint64_t y, uint64_t uv) {
    cache->direct_desc[FW_LV_DESC_FMT_OFF / 8] = fmt;
    cache->direct_desc[FW_LV_DESC_Y_VA_OFF / 8] = y;
    cache->direct_desc[FW_LV_DESC_UV_VA_OFF / 8] = uv;
    return (uintptr_t)cache->direct_desc;
}

/* Snapshot of LiveView display-driver geometry (committed or pre-commit task request). */
typedef struct z52_lv_geom {
    uint32_t buf_w;
    uint32_t buf_h;
    uint32_t ystride;
    uint32_t uvstride;
    uint32_t crop_x0;
    int32_t  crop_y0;
    uint32_t crop_x1;
    uint32_t crop_y1;
    uint32_t crop_w;
    uint32_t crop_h;
    uint32_t fmt;
    uint32_t disp_state;
} z52_lv_geom_t;

/* Read current DISP driver geometry, applying pre-commit request overrides when
 * `req != 0` (slot 53). Pass `req == 0` in slot 17 where driver fields are committed. */
static inline void z52_lv_read_drv_geom(uint64_t req, z52_lv_geom_t *g) {
    uint32_t dim = *(volatile const uint32_t *)(uintptr_t)FW_DISP_DRV_DIM_VA;
    g->buf_w      = dim & 0xFFFFu;
    g->buf_h      = (dim >> 16) & 0x3FFFu;
    g->ystride    = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_Y_STRIDE_VA;
    g->uvstride   = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_UV_STRIDE_VA;
    g->crop_x0    = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X0_VA;
    g->crop_y0    = (int32_t)*(volatile const int16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y0_VA;
    g->crop_x1    = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X1_VA;
    g->crop_y1    = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y1_VA;
    g->crop_w     = 0u;
    g->crop_h     = 0u;
    g->fmt        = 0u;
    g->disp_state = z52_cam_disp_state();
    if (req != 0ULL) {
        /* 0x402D5D48..54 commits *(u32*)(req + 0x0C) into FW_DISP_VA_STATE_VA AFTER
         * slot 17 (0x402D5C28). Reading req+0x0C here detects the returning LiveView
         * Frame 0 while global disp_state is still 2 (menu), preventing a gray flash. */
        g->disp_state = *(volatile const uint32_t *)(uintptr_t)(req + 0x0CULL);
        if (*(volatile const uint8_t *)(uintptr_t)(req + 0x14ULL) != 0u) {
            g->buf_w    = *(volatile const uint16_t *)(uintptr_t)(req + 0x16ULL);
            g->buf_h    = *(volatile const uint16_t *)(uintptr_t)(req + 0x18ULL);
            g->ystride  = *(volatile const uint16_t *)(uintptr_t)(req + 0x1AULL);
            g->uvstride = *(volatile const uint16_t *)(uintptr_t)(req + 0x1CULL);
        }
        if (*(volatile const uint8_t *)(uintptr_t)(req + 0x1EULL) != 0u) {
            g->crop_x0 = *(volatile const uint16_t *)(uintptr_t)(req + 0x20ULL);
            g->crop_y0 = (int32_t)*(volatile const int16_t *)(uintptr_t)(req + 0x22ULL);
            g->crop_x1 = *(volatile const uint16_t *)(uintptr_t)(req + 0x24ULL);
            g->crop_y1 = *(volatile const uint16_t *)(uintptr_t)(req + 0x26ULL);
        }
    }
}

/* Validate an 8-bit NV16/NV12 LiveView frame descriptor & resolve cropped Y plane
 * canonical PA + WB cacheable VA. Returns 1 on success, 0 if unsupported/invalid. */
static inline int z52_lv_validate_8bit_y(
    uint64_t desc, z52_lv_geom_t *g,
    uint64_t *raw_y_out, uint64_t *y_pa_out, uint64_t *y_va_out, uint64_t *y_bytes_out) {
    if ((desc & 3ULL) != 0ULL || z52_mem_to_pa(desc, FW_LV_DESC_MIN_SIZE) == 0ULL) {
        return 0;
    }
    uint32_t fmt = *(volatile const uint32_t *)(uintptr_t)(desc + FW_LV_DESC_FMT_OFF);
    if (fmt != FW_LV_FMT_NV16_8BIT && fmt != FW_LV_FMT_NV12_8BIT) {
        return 0;
    }
    if (g->crop_y0 < 0 || (g->crop_x0 & 1u)) {
        return 0;
    }
    uint32_t uy0 = (uint32_t)g->crop_y0;
    if (g->crop_x1 <= g->crop_x0 || g->crop_y1 <= uy0) {
        return 0;
    }
    uint32_t crop_w = g->crop_x1 - g->crop_x0;
    uint32_t crop_h = g->crop_y1 - uy0;
    if (crop_w < 64u || crop_w > 2048u || crop_h < 64u || crop_h > 1536u) {
        return 0;
    }
    if (g->ystride == 0u || g->ystride > 4096u || g->crop_x0 + crop_w > g->ystride) {
        return 0;
    }
    if ((g->buf_w != 0u && g->crop_x0 + crop_w > g->buf_w) ||
        (g->buf_h != 0u && uy0 + crop_h > g->buf_h)) {
        return 0;
    }
    uint64_t raw_y   = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_Y_VA_OFF);
    uint64_t y_addr  = raw_y + (uint64_t)g->ystride * (uint64_t)uy0;
    uint64_t y_bytes = (uint64_t)g->ystride * (uint64_t)crop_h;
    if (y_addr < raw_y) {
        return 0;
    }
    uint64_t y_pa = z52_mem_to_pa(y_addr, y_bytes);
    uint64_t y_va = z52_mem_to_cacheable(y_addr, y_bytes);
    if (!y_pa || !y_va) {
        return 0;
    }
    g->fmt       = fmt;
    g->crop_w    = crop_w;
    g->crop_h    = crop_h;
    *raw_y_out   = raw_y;
    *y_pa_out    = y_pa;
    *y_va_out    = y_va;
    *y_bytes_out = y_bytes;
    return 1;
}

/* Lazy-initialize the shared 8-slot LiveView double-grade guard ring. */
static inline void z52_lv_guard_init(z52_lv_pipe_cache_t *c) {
    if (c->magic == Z52_LV_CACHE_MAGIC) {
        return;
    }
    c->guard_next = 0u;
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        c->guard[i].y_pa      = 0ULL;
        c->guard[i].uv_pa     = 0ULL;
        c->guard[i].active_va = 0ULL;
        c->guard[i].owner     = Z52_LV_OWNER_NONE;
        c->guard[i].gen       = 0u;
        c->guard[i].pre_fp    = 0u;
        c->guard[i].post_fp   = 0u;
        c->guard[i].crop_xy   = 0u;
        c->guard[i].crop_wh   = 0u;
    }
    c->fc_cache_va    = 0ULL;
    c->fc_cache_gen   = 0u;
    c->fc_fast_banded = 0u;
    c->fc_band_count  = 0u;
    c->fc_input_y   = 0ULL;
    c->fc_input_uv  = 0ULL;
    c->fc_held_y    = 0ULL;
    c->fc_held_uv   = 0ULL;
    c->fc_held_desc = 0ULL;
    c->fc_dim       = 0u;
    c->fc_strides   = 0u;
    c->fc_origin    = 0u;
    c->fc_end       = 0u;
    c->fc_fmt       = 0u;
    c->fc_inflight         = 0u;
    c->fc_delayed          = 0u;
    c->fc_no_retain_streak = 0u;
    c->frame_seq           = 0u;
    c->last_owner          = Z52_LV_OWNER_NONE;
    c->last_bypass_reason  = Z52_LV_BYPASS_NONE;
    c->pb_lut_inhibit_mask = 0u;
    c->menu_exit_state     = 0u;
    z52_mem_wmb();
    c->magic = Z52_LV_CACHE_MAGIC;
}

/* Playback/MoviePlay Video 3D LUT inhibit bitmask (e.g. Live Photo borrowed-shell playback). */
#define Z52_LV_PB_INHIBIT_LIVE_PHOTO (1u << 0)

static inline void z52_lv_pipe_set_pb_lut_inhibit(uint32_t mask) {
    if (mask == 0u) return;
    z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    z52_lv_guard_init(c);
    (void)__atomic_or_fetch(&c->pb_lut_inhibit_mask, mask, __ATOMIC_ACQ_REL);
}

static inline void z52_lv_pipe_clear_pb_lut_inhibit(uint32_t mask) {
    if (mask == 0u) return;
    z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    if (c->magic == Z52_LV_CACHE_MAGIC) {
        (void)__atomic_and_fetch(&c->pb_lut_inhibit_mask, ~mask, __ATOMIC_ACQ_REL);
    }
}

static inline int z52_lv_pipe_pb_lut_inhibited(void) {
    const z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    if (c->magic != Z52_LV_CACHE_MAGIC) {
        return 0;
    }
    return (__atomic_load_n(&c->pb_lut_inhibit_mask, __ATOMIC_ACQUIRE) != 0u) ? 1 : 0;
}

/* Pure Layer-2 NCTG Log clip classifier (shared by z52_lv_pipe & z52_mp_disp):
 *   - tone_tag == 2 (N-Log): native N-Log (.MOV / .NEV / .MP4 proxy)
 *   - tone_tag == 1 (SDR) AND Picture Control name starts with "S-LOG3" or "LOG3G10":
 *     Multi-Log H.265 .MOV (whose +0xB0 was written as 1 by z52_nctg_tone_tag)
 *   - All other SDR (1), HLG (3), or unknown clips return 0 (bypass). */
static inline int z52_nctg_is_log_clip_raw(
    uint32_t tone_tag, const volatile uint8_t *pc_name_20) {
    if (tone_tag == 2u) {
        return 1;
    }
    if (tone_tag == 1u && pc_name_20 != (const volatile uint8_t *)0) {
        uint8_t c0 = pc_name_20[0];
        if (c0 == (uint8_t)'S' &&
            pc_name_20[1] == (uint8_t)'-' &&
            pc_name_20[2] == (uint8_t)'L' &&
            pc_name_20[3] == (uint8_t)'O' &&
            pc_name_20[4] == (uint8_t)'G' &&
            pc_name_20[5] == (uint8_t)'3') {
            return 1;
        }
        if (c0 == (uint8_t)'L' &&
            pc_name_20[1] == (uint8_t)'O' &&
            pc_name_20[2] == (uint8_t)'G' &&
            pc_name_20[3] == (uint8_t)'3' &&
            pc_name_20[4] == (uint8_t)'G' &&
            pc_name_20[5] == (uint8_t)'1' &&
            pc_name_20[6] == (uint8_t)'0') {
            return 1;
        }
    }
    return 0;
}

/* ---- Public Layer-2 Request, Statistics, Borrow & Guard APIs (Layer-3 features use ONLY these) ---- */

typedef struct z52_lv_pipe_stats {
    uint32_t fc_frames;
    uint32_t log_lut_frames;
    uint32_t last_w;
    uint32_t last_h;
    uint32_t active_owner;
    uint32_t skip_count;
    uint32_t frame_seq;
    uint32_t last_bypass_reason;
} z52_lv_pipe_stats_t;

/* Query whether False Color currently holds a pre-display pixel request. */
static inline int z52_lv_pipe_fc_active(void) {
    return (z52_core_ram()->lv.fc_lut_va != 0ULL) ? 1 : 0;
}

/* Query whether any Video pre-display pixel consumer (FC or Video 3D LUT) is active. */
static inline int z52_lv_pipe_video_active(void) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    return (lv->fc_lut_va != 0ULL || lv->log_lut_va != 0ULL) ? 1 : 0;
}

/* Submit or update the active False Color 256-entry LUT. Returns 1 if changed. */
static inline int z52_lv_pipe_set_fc_lut(const uint32_t *fc_lut) {
    uint64_t va = (uint64_t)(uintptr_t)fc_lut;
    if ((va & 3ULL) != 0ULL) {
        return 0;
    }
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    if (lv->fc_lut_va != va) {
        z52_mem_wmb(); /* ensure caller table writes are visible before pointer publish */
        lv->fc_lut_va = va;
        lv->lut_gen++;
        z52_mem_wmb();
        return 1;
    }
    return 0;
}

/* Clear the active False Color request. Returns 1 if previously active. */
static inline int z52_lv_pipe_clear_fc_lut(void) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    if (lv->fc_lut_va != 0ULL) {
        lv->fc_lut_va = 0ULL;
        lv->lut_gen++;
        z52_mem_wmb();
        return 1;
    }
    return 0;
}

/* Submit a validated 17^3 Video 3D LUT for pre-display pixel grading. Returns 1 on success. */
static inline int z52_lv_pipe_set_video_3dlut(const z52_video_3dlut_t *v3d) {
    uint64_t va = (uint64_t)(uintptr_t)v3d;
    if (!v3d || (va & 3ULL) != 0ULL ||
        v3d->magic != Z52_V3D_MAGIC || v3d->grid != Z52_V3D_GRID) {
        return 0;
    }
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    if (lv->log_lut_va != va) {
        z52_mem_wmb(); /* ensure 3D LUT contents are visible before pointer publish */
        lv->log_lut_va = va;
        lv->lut_gen++;
        z52_mem_wmb();
    }
    return 1;
}

/* Clear the active Video 3D LUT request. */
static inline void z52_lv_pipe_clear_video_3dlut(void) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    if (lv->log_lut_va != 0ULL) {
        lv->log_lut_va = 0ULL;
        lv->lut_gen++;
        z52_mem_wmb();
    }
}

/* Bump or read the shared LUT generation counter (used on slot reload / grade updates). */
static inline uint32_t z52_lv_pipe_bump_lut_gen(void) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    uint32_t next = lv->lut_gen + 1u;
    lv->lut_gen = next;
    z52_mem_wmb();
    return next;
}

static inline uint32_t z52_lv_pipe_get_lut_gen(void) {
    return z52_core_ram()->lv.lut_gen;
}

/* Read a consistent snapshot of LiveView pipeline frame statistics & diagnostics. */
static inline void z52_lv_pipe_get_stats(z52_lv_pipe_stats_t *out) {
    if (!out) return;
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    const z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    out->fc_frames          = lv->fc_frames;
    out->log_lut_frames     = lv->log_lut_frames;
    out->last_w             = lv->last_w;
    out->last_h             = lv->last_h;
    out->active_owner       = lv->active_owner;
    out->skip_count         = lv->skip_count;
    out->frame_seq          = (c->magic == Z52_LV_CACHE_MAGIC) ? c->frame_seq : 0u;
    out->last_bypass_reason = (c->magic == Z52_LV_CACHE_MAGIC) ? c->last_bypass_reason : Z52_LV_BYPASS_NONE;
}

/* Record frame arbitration owner & bypass reason for external stage consumers (e.g. photo_fx). */
static inline void z52_lv_pipe_note_bypass(uint32_t owner, uint32_t reason) {
    z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    if (c->magic == Z52_LV_CACHE_MAGIC) {
        c->last_owner         = owner;
        c->last_bypass_reason = reason;
    }
}

/* Acquire non-blocking exclusive frame-borrow lock for a pre-display Y-plane writer.
 * Initializes the shared 8-slot guard ring on first use. Returns 1 on success, 0 if busy. */
static inline int z52_lv_pipe_try_acquire_borrow(z52_lv_pipe_cache_t **out_cache) {
    z52_lv_pipe_cache_t *c = z52_lv_pipe_cache();
    if (__atomic_exchange_n(&c->busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        if (c->magic == Z52_LV_CACHE_MAGIC) {
            c->last_bypass_reason = Z52_LV_BYPASS_BUSY_CONTENTION;
        }
        return 0;
    }
    z52_lv_guard_init(c);
    if (out_cache) {
        *out_cache = c;
    }
    return 1;
}

/* Release the exclusive frame-borrow lock acquired via z52_lv_pipe_try_acquire_borrow(). */
static inline void z52_lv_pipe_release_borrow(void) {
    __atomic_store_n(&z52_lv_pipe_cache()->busy, 0u, __ATOMIC_RELEASE);
}

/* Driver-owned 8-slot double-grade guard check for Y-plane display writers (e.g. photo_fx). */
static inline int z52_lv_pipe_guard_check_y(
    const z52_lv_pipe_cache_t *c,
    uint32_t owner,
    uint64_t y_pa,
    uint64_t cfg_key,
    uint32_t crop_xy,
    uint32_t crop_wh,
    uint32_t stride,
    uint32_t pre_fp,
    int      paired) {
    if (!c || c->magic != Z52_LV_CACHE_MAGIC) {
        return 0;
    }
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        const z52_lv_guard_entry_t *e = &c->guard[i];
        if (e->y_pa == y_pa &&
            e->uv_pa == 0ULL &&
            e->owner == owner &&
            e->active_va == cfg_key &&
            e->crop_xy == crop_xy &&
            e->crop_wh == crop_wh &&
            e->gen == stride &&
            (paired || e->post_fp != e->pre_fp) &&
            pre_fp == e->post_fp) {
            return 1;
        }
    }
    return 0;
}

/* Driver-owned 8-slot double-grade guard recorder for Y-plane display writers (e.g. photo_fx). */
static inline void z52_lv_pipe_guard_record_y(
    z52_lv_pipe_cache_t *c,
    uint32_t owner,
    uint64_t y_pa,
    uint64_t cfg_key,
    uint32_t crop_xy,
    uint32_t crop_wh,
    uint32_t stride,
    uint32_t pre_fp,
    uint32_t post_fp) {
    if (!c || c->magic != Z52_LV_CACHE_MAGIC) return;
    uint32_t slot = Z52_LV_GUARD_SLOTS;
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        if (c->guard[i].y_pa == y_pa && c->guard[i].owner == owner) {
            slot = i;
            break;
        }
    }
    if (slot >= Z52_LV_GUARD_SLOTS) {
        slot = c->guard_next & (Z52_LV_GUARD_SLOTS - 1u);
        c->guard_next = (slot + 1u) & (Z52_LV_GUARD_SLOTS - 1u);
    }
    z52_lv_guard_entry_t *e = &c->guard[slot];
    e->y_pa      = y_pa;
    e->uv_pa     = 0ULL;
    e->active_va = cfg_key;
    e->owner     = owner;
    e->gen       = stride;
    e->pre_fp    = pre_fp;
    e->post_fp   = post_fp;
    e->crop_xy   = crop_xy;
    e->crop_wh   = crop_wh;
    c->frame_seq++;
    c->last_owner         = owner;
    c->last_bypass_reason = Z52_LV_BYPASS_NONE;
}

/* 17^3 tetrahedral YUV->YUV 3D LUT + full-res 1D Y NEON kernel (z52_lv_lut3d.c). */
void z52_lv_pipe_apply_video_3dlut(
    uint8_t *y_crop, uint8_t *uv_crop,
    uint32_t w, uint32_t h,
    uint32_t ystride, uint32_t uvstride,
    int is_nv12,
    const z52_video_3dlut_t *v3d);

/* HookSpec callback installed at 0x402BF514 -> b 0x402D5978 (unlocked, BEFORE 0x402D5A14). */
void z52_lv_pipe_task_submit_before(uint64_t *regs);

/* HookSpec callback installed at 0x402D5C28 -> bl 0x402D9094 (before: redirect retained frame / fallback). */
void z52_lv_pipe_submit_before(uint64_t *regs);

/* HookSpec callback installed at 0x402D5C28 -> bl 0x402D9094 (after: release direct_desc busy lock). */
void z52_lv_pipe_submit_after(uint64_t *regs);

#endif /* Z52_LV_PIPE_H */

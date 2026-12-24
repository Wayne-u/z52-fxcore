#include "nraw_internal.h"

typedef uint64_t (*nctg_fn_t)(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/*
 * Swap an aligned u16 .data word only between its verified stock & open values
 * (returns 1 if foreign).
 *
 * NOTE: Do NOT use ldaxrh/stlxrh here — on real Cortex-A53 EXPEED 7 silicon,
 * exclusive stores to Non-Cacheable DRAM fail unconditionally without an
 * external global monitor. A 2-byte aligned strh is already single-copy atomic
 * on ARMv8-A.
 */
static uint32_t og_swap16(uint64_t va, uint32_t stock_v, uint32_t open_v, uint32_t enable) {
    uint32_t want  = enable ? open_v : stock_v;
    uint32_t other = enable ? stock_v : open_v;
    uint32_t cur   = (uint32_t)rd16(va);
    if (cur == want) {
        return 0u;
    }
    if (cur == other) {
        wr16(va, (uint16_t)want);
        __asm__ volatile("dmb ishst" ::: "memory");
        return ((uint32_t)rd16(va) == want) ? 0u : 1u;
    }
    return 1u;
}

/* Estimate 24p (23.976 fps) bitrate in Mbps & MB/s including ~6% container/audio overhead. */
static void update_bitrate_estimate(volatile z52_nraw_opengate_state_t *st, uint32_t w, uint32_t h, uint32_t factor) {
    uint64_t raw_bps = ((uint64_t)w * (uint64_t)h * 24ULL * (uint64_t)factor * 106ULL) / 1000ULL;
    uint32_t mbps = (uint32_t)((raw_bps + 500000ULL) / 1000000ULL);
    uint32_t mb_s = (uint32_t)((mbps + 4u) / 8u);
    st->active_w     = w;
    st->active_h     = h;
    st->est_mbps     = mbps;
    st->est_mb_per_s = mb_s;
    st->v60_safe     = (mb_s <= 60u) ? 1u : 0u;
}

void z52_nraw_og_init_if_needed(volatile z52_nraw_opengate_state_t *st) {
    if (st->magic == Z52_NRAW_OG_MAGIC && st->version == Z52_NRAW_OG_VERSION) {
        return;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < __builtin_offsetof(z52_nraw_opengate_state_t, snapshots); i++) {
        raw[i] = 0u;
    }
    st->version             = Z52_NRAW_OG_VERSION;
    st->quality_mode        = Z52_NRAW_QUAL_NORMAL_15;
    st->format_mode         = Z52_NRAW_FMT_4K_16_9;
    st->applied_tenc_factor = 15u;
    st->applied_format      = Z52_NRAW_FMT_4K_16_9;
    st->stock_tenc0_idx7    = 15u;
    st->stock_tenc1_idx7    = 15u;
    update_bitrate_estimate(st, 4032u, 2268u, 15u);
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_NRAW_OG_MAGIC;
}

void z52_nraw_opengate_init(void) {
    z52_nraw_og_init_if_needed(z52_nraw_og_state());
}

void z52_nraw_og_sync_from_persist(volatile z52_nraw_opengate_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)) {
        return;
    }
    uint32_t q = Z52_NRAW_QUAL_NORMAL_15;
    uint32_t f = Z52_NRAW_FMT_4K_16_9;
    if (z52_setting_read_nraw_opengate_quality(&q) == Z52_SETTING_STATUS_VALID &&
        z52_setting_read_nraw_opengate_format(&f) == Z52_SETTING_STATUS_VALID) {
        st->quality_mode = q;
        st->format_mode = f;
        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
        if (q != Z52_NRAW_QUAL_NORMAL_15 || f != Z52_NRAW_FMT_4K_16_9) {
            z52_gate_arm_from_menu();
        }
    }
}

/* ---- Runtime NCTG metadata wrappers (swapped via .data pointers when in Movie N-RAW) ---- */
static int nctg_should_patch(
    uint64_t a0, uint64_t a1, uint64_t out_need,
    volatile const z52_nraw_opengate_state_t *st) {
    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9) {
        return 0;
    }
    if (!dram_ptr_ok(a1, out_need)) {
        return 0;
    }
    if (st->force_apply != 0u) {
        return 1;
    }
    if (dram_ptr_ok(a0, 0x40ULL)) {
        return (rd32(a0 + 0x20ULL) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
    }
    return (rd32(FW_OG_VIDEO_FILE_TYPE_VA) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
}

static uint64_t z52_og_nctg_width_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_width_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x100ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur = rd16(a1 + 0xA4ULL);
        if (cur == 4032u || cur == 6048u) {
            wr16(a1 + 0xA4ULL, (uint16_t)target_w);
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_height_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_height_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x100ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur_h = rd16(a1 + 0xA6ULL);
        if (cur_h == 2268u || cur_h == 3402u) {
            wr16(a1 + 0xA6ULL, (uint16_t)target_h);
            uint16_t cur_w = rd16(a1 + 0xA4ULL);
            if (cur_w == 4032u || cur_w == 6048u) {
                wr16(a1 + 0xA4ULL, (uint16_t)target_w);
            }
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_proxy_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_proxy_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x200ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur_w = rd16(a1 + 0x102ULL);
        uint16_t cur_h = rd16(a1 + 0x104ULL);
        if ((cur_w == 4032u && cur_h == 2268u) || (cur_w == 6048u && cur_h == 3402u)) {
            wr16(a1 + 0x102ULL, (uint16_t)target_w);
            wr16(a1 + 0x104ULL, (uint16_t)target_h);
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_crop_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_crop_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x400ULL, st) && og_active_32_kind(st) != 0u) {
        /* Main file only (proxy flag at [a0 + 0xEC] clear, or force_apply) */
        if (st->force_apply != 0u || (dram_ptr_ok(a0, 0xF0ULL) && rd8(a0 + 0xECULL) == 0u)) {
            volatile uint16_t *crop = (volatile uint16_t *)(uintptr_t)(a1 + 0x336ULL);
            crop[0] = 11u;
            crop[1] = 6064u;
            crop[2] = 4040u;
            crop[3] = 6064u;
            crop[4] = 4040u;
            crop[5] = 0u;
            crop[6] = 0u;
            st->hook_hits++;
        }
    }
    return r;
}

/* ---- Separated 6K vs 4K atomic .data table sync (matches z63patch::og_sync) ---- */

static void og_sync_data_tables(volatile z52_nraw_opengate_state_t *st, uint32_t kind) {
    /* Strict safety guard: never mutate sensor tables in Photo mode */
    if (kind != 0u && !og_in_movie_nraw(st)) {
        kind = 0u;
    }

    uint32_t bad = 0u;
    uint32_t on_any = (kind != 0u) ? 1u : 0u;
    uint32_t on_6k  = (kind == 6u) ? 1u : 0u;
    uint32_t on_4k  = (kind == 4u) ? 1u : 0u;

    /* Shared 3:2 sensor readout & size rectangle rows */
    bad |= og_swap16(FW_OG_RAW_ROWS_VA,     3432u, 4040u, on_any);
    bad |= og_swap16(FW_OG_READOUT_ROWS_VA, 3432u, 4040u, on_any);
    bad |= og_swap16(FW_OG_SZ_RECT_ROWS_VA, 3432u, 4040u, on_any);

    /* 6K-only .data words */
    bad |= og_swap16(FW_OG_ACTIVE_ROWS_VA,  3402u, 4032u, on_6k);
    bad |= og_swap16(FW_OG_SZ_6K_TOP_VA,      14u,    4u, on_6k);
    bad |= og_swap16(FW_OG_SZ_6K_ROWS_VA,   3402u, 4032u, on_6k);

    /* 4K-only .data words (REC4 rows are never rewritten by stock og_plan) */
    bad |= og_swap16(FW_OG_REC4_VA + 0x002ULL, 3432u, 4038u, on_4k);
    bad |= og_swap16(FW_OG_REC4_VA + 0x19EULL, 3432u, 4038u, on_4k);
    bad |= og_swap16(FW_OG_REC4_VA + 0x1F4ULL, 2288u, 2692u, on_4k);
    bad |= og_swap16(FW_OG_SZ_4K_TOP_VA,         10u,    2u, on_4k);

    /* Retire the previous record even on direct 6K <-> 4K OpenGate switches. */
    if (!on_6k && st->og_synced_kind == 6u) {
        (void)og_swap16(FW_OG_REC6_VA + 0x002ULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x19EULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x1F4ULL, 3432u, 4040u, 0u);
        if (og_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
            og_copy_block16(FW_OG_REC6_VA + 0x202ULL, FW_OG_BLOCK_STOCK_VA);
        }
    }
    if (!on_4k && st->og_synced_kind == 4u) {
        if (og_block_mixed(FW_OG_REC4_VA + 0x202ULL)) {
            og_copy_block16(FW_OG_REC4_VA + 0x202ULL, FW_OG_BLOCK_STOCK_VA);
        }
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    st->og_sync_foreign   = bad;
    st->og_synced_kind    = kind;
    st->og_tables_swapped = (kind != 0u) ? 1u : 0u;
}

static void nraw_og_backup_stock(volatile z52_nraw_opengate_state_t *st) {
    if (st->backup_ready) {
        return;
    }
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    st->stock_tenc0_idx7 = t0[Z52_TENC_NORMAL_IDX];
    st->stock_tenc1_idx7 = t1[Z52_TENC_NORMAL_IDX];

    st->stock_nctg_width_fn  = rd64(Z52_NCTG_WIDTH_PTR_VA);
    st->stock_nctg_height_fn = rd64(Z52_NCTG_HEIGHT_PTR_VA);
    st->stock_nctg_proxy_fn  = rd64(Z52_NCTG_PROXY_PTR_VA);
    st->stock_nctg_crop_fn   = rd64(Z52_NCTG_CROP_PTR_VA);

    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        st->stock_mode_dims[i * 2u + 0u] = dims[i * 4u + 2u]; /* height */
        st->stock_mode_dims[i * 2u + 1u] = dims[i * 4u + 3u]; /* width  */
    }

    st->stock_og_u16[0]  = rd16(FW_OG_RAW_ROWS_VA);
    st->stock_og_u16[1]  = rd16(FW_OG_READOUT_ROWS_VA);
    st->stock_og_u16[2]  = rd16(FW_OG_ACTIVE_ROWS_VA);
    st->stock_og_u16[3]  = rd16(FW_OG_SZ_RECT_ROWS_VA);
    st->stock_og_u16[4]  = rd16(FW_OG_SZ_6K_TOP_VA);
    st->stock_og_u16[5]  = rd16(FW_OG_SZ_6K_ROWS_VA);
    st->stock_og_u16[6]  = rd16(FW_OG_SZ_4K_TOP_VA);
    st->stock_og_u16[7]  = rd16(FW_OG_REC6_VA + 0x002ULL);
    st->stock_og_u16[8]  = rd16(FW_OG_REC6_VA + 0x19EULL);
    st->stock_og_u16[9]  = rd16(FW_OG_REC6_VA + 0x1F4ULL);
    st->stock_og_u16[10] = rd16(FW_OG_REC4_VA + 0x002ULL);
    st->stock_og_u16[11] = rd16(FW_OG_REC4_VA + 0x19EULL);
    st->stock_og_u16[12] = rd16(FW_OG_REC4_VA + 0x1F4ULL);

    for (uint32_t i = 0u; i < 16u; i++) {
        st->stock_rec6_block[i] = rd8(FW_OG_REC6_VA + 0x202ULL + i);
        st->stock_rec4_block[i] = rd8(FW_OG_REC4_VA + 0x202ULL + i);
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->backup_ready = 1u;
}

static void write_tenc_factor(uint32_t factor0, uint32_t factor1) {
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    t0[Z52_TENC_NORMAL_IDX] = factor0;
    t1[Z52_TENC_NORMAL_IDX] = factor1;
}

static void write_fx_mode_dims(uint16_t w, uint16_t h) {
    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        dims[i * 4u + 2u] = h;
        dims[i * 4u + 3u] = w;
    }
}

static void restore_fx_mode_dims(volatile const z52_nraw_opengate_state_t *st) {
    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        dims[i * 4u + 2u] = st->stock_mode_dims[i * 2u + 0u];
        dims[i * 4u + 3u] = st->stock_mode_dims[i * 2u + 1u];
    }
}

static void set_nctg_hooks(volatile z52_nraw_opengate_state_t *st, uint32_t enable) {
    if (enable && !st->nctg_swapped) {
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_WIDTH_PTR_VA  = (uint64_t)(uintptr_t)&z52_og_nctg_width_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA = (uint64_t)(uintptr_t)&z52_og_nctg_height_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA  = (uint64_t)(uintptr_t)&z52_og_nctg_proxy_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA   = (uint64_t)(uintptr_t)&z52_og_nctg_crop_wrap;
        st->nctg_swapped = 1u;
    } else if (!enable && st->nctg_swapped) {
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_WIDTH_PTR_VA  = st->stock_nctg_width_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA = st->stock_nctg_height_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA  = st->stock_nctg_proxy_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA   = st->stock_nctg_crop_fn;
        st->nctg_swapped = 0u;
    }
}

static void og_apply_format(volatile z52_nraw_opengate_state_t *st, uint32_t fmt) {
    uint32_t kind = fmt_to_og_kind(fmt);
    if (fmt == st->applied_format && kind == st->og_synced_kind) return;
    nraw_og_backup_stock(st);
    og_sync_data_tables(st, kind);
    if (kind && st->og_sync_foreign) {
        og_sync_data_tables(st, 0u);
        st->og_sync_foreign = 1u;
        fmt = Z52_NRAW_FMT_4K_16_9;
    }
    if (fmt == Z52_NRAW_FMT_4K_16_9) {
        restore_fx_mode_dims(st);
        set_nctg_hooks(st, 0u);
        st->restore_count++;
    } else {
        uint32_t w, h;
        format_to_dims(fmt, &w, &h);
        write_fx_mode_dims((uint16_t)w, (uint16_t)h);
        set_nctg_hooks(st, 1u);
        st->apply_count++;
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->applied_format = fmt;
}

/* C1.20 compares and writes individual blocks via x2. Keep x1, all dirty
 * flags, and every live property intact. Only substitute private block data. */
enum {
    OG_SIZE = (FW_OG_NRAW_SIZE_VA - FW_OG_BANK_BASE) / 4,
    OG_RATE = (FW_OG_NRAW_RATE_VA - FW_OG_BANK_BASE) / 4,
    OG_FORMAT = (FW_PERSIST_WORD_VA - FW_OG_BANK_BASE) / 4,
    OG_RESTORE = (FW_PERSIST_WORD2_VA - FW_OG_BANK_BASE) / 4
};

static int og_bank_needs_shadow(
    volatile const uint32_t *src, int og_enabled,
    uint32_t *out_size, uint32_t *out_rate, uint32_t *out_prev, uint32_t *out_tag) {
    uint32_t fmt = 0u, prev = 0u;
    (void)z52_setting_extract_nraw_opengate_format(src[OG_FORMAT], &fmt);
    uint32_t size = src[OG_SIZE], rate = src[OG_RATE];
    (void)z52_setting_extract_nraw_opengate_restore_tag(src[OG_RESTORE], &prev);
    uint32_t tag  = og_restore_tag(fmt, rate);

    if (size != 6u) {
        if (size != 4u) return 0;
        /* An inactive user bank may already contain a serialized 6K choice. */
        if (fmt >= Z52_NRAW_FMT_6K_16_9 && prev != tag) tag = 0u;
        /* When OpenGate is disabled/DISARMED, avoid creating a new tag on an
         * already-safe size=4 bank; still clear stale tags. */
        if (!og_enabled && fmt == Z52_NRAW_FMT_4K_3_2_OG && prev == 0u) return 0;
        if (prev == tag) return 0;
    } else if (fmt < Z52_NRAW_FMT_6K_16_9) {
        tag = 0u;
    }

    *out_size = size;
    *out_rate = rate;
    *out_prev = prev;
    *out_tag  = tag;
    return 1;
}

static void og_shadow_bank_apply(
    volatile uint32_t *dst, volatile const uint32_t *src,
    uint32_t size, uint32_t rate, uint32_t prev, uint32_t tag) {
    for (unsigned j = 0; j < FW_OG_BANK_BYTES / 4; j++) dst[j] = src[j];
    dst[OG_SIZE] = 4u;
    if (size == 6u && (rate < 6u || rate > 8u)) dst[OG_RATE] = 6u;
    if (prev != tag) {
        dst[OG_RESTORE] = z52_setting_update_word_nraw_opengate_restore_tag(src[OG_RESTORE], tag);
    }
}

static void og_live_bank_normalize(
    volatile uint32_t *bank, uint32_t size, uint32_t rate, uint32_t prev, uint32_t tag) {
    bank[OG_SIZE] = 4u;
    if (size == 6u && (rate < 6u || rate > 8u)) bank[OG_RATE] = 6u;
    if (prev != tag) {
        bank[OG_RESTORE] = z52_setting_update_word_nraw_opengate_restore_tag(bank[OG_RESTORE], tag);
    }
}

void z52_og_settings_before(uint64_t *regs) {
    uint64_t image = regs[1], hdr = regs[2];
    if ((uint32_t)regs[0] != 0x10u || ((image | hdr) & 7u) ||
        !dram_ptr_ok(image, 16) || !dram_ptr_ok(hdr, 32) ||
        rd64(image) != FW_OG_SETTINGS_BASE || rd32(image + 8) != FW_OG_SETTINGS_LEN ||
        rd32(hdr) != FW_OG_SETTINGS_COUNT || rd64(hdr + 8) != FW_OG_SETTINGS_TABLE) return;

    int og_enabled = z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW);
    uint32_t b_size[FW_OG_BANK_COUNT], b_rate[FW_OG_BANK_COUNT];
    uint32_t b_prev[FW_OG_BANK_COUNT], b_tag[FW_OG_BANK_COUNT];
    unsigned need_mask = 0u;

    /* Pass 1: zero-copy validation & read-only scan of all 6 settings banks. */
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        uint64_t desc_va = FW_OG_SETTINGS_TABLE + 24u * (FW_OG_BANK_FIRST + i);
        uint64_t bank_va = rd64(desc_va);
        uint32_t bank_sz = (uint32_t)rd64(desc_va + 8u);
        if (bank_va != FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES ||
            bank_sz != FW_OG_BANK_BYTES) return;
        if (og_bank_needs_shadow((volatile const uint32_t *)(uintptr_t)bank_va, og_enabled,
                                 &b_size[i], &b_rate[i], &b_prev[i], &b_tag[i])) {
            need_mask |= (1u << i);
        }
    }
    if (!need_mask) return; /* Fast path: 0 bytes copied, 100% stock save */

    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);

    /* During shutdown (0x40D64B88 -> power_state == 2), UI and the property
     * subsystem are already stopped. Normalize live banks in-place so the stock
     * settings save runs unmodified AND an aborted-shutdown quick restart
     * (0x40D64A3C) resumes with stock-compatible size=4 in DRAM. */
    if (rd32(FW_OG_POWER_STATE_VA) == FW_OG_POWER_SHUTDOWN) {
        for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
            if ((need_mask & (1u << i)) != 0u) {
                volatile uint32_t *bank =
                    (volatile uint32_t *)(uintptr_t)(FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES);
                og_live_bank_normalize(bank, b_size[i], b_rate[i], b_prev[i], b_tag[i]);
            }
        }
        __atomic_store_n(&st->restore_checked, 0u, __ATOMIC_RELEASE);
        st->shadow_saves++;
        __asm__ volatile("dmb ishst" ::: "memory");
        return;
    }

    /* Runtime save: copy descriptors and only the bank(s) needing compatibility conversion. */
    volatile z52_og_snapshot_t *s = &st->snapshots[nraw_og_cpu_slot()];
    for (unsigned i = 0; i < FW_OG_SETTINGS_COUNT; i++)
        for (unsigned j = 0; j < 3; j++)
            s->descriptors[i][j] = rd64(FW_OG_SETTINGS_TABLE + 24u * i + 8u * j);
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        if ((need_mask & (1u << i)) != 0u) {
            volatile uint64_t *block = s->descriptors[FW_OG_BANK_FIRST + i];
            og_shadow_bank_apply(s->banks[i], (volatile const uint32_t *)(uintptr_t)block[0],
                                 b_size[i], b_rate[i], b_prev[i], b_tag[i]);
            block[0] = (uintptr_t)s->banks[i];
        }
    }
    for (unsigned i = 0; i < 4; i++) s->header[i] = rd64(hdr + 8u * i);
    s->header[1] = (uintptr_t)s->descriptors;
    st->shadow_saves++;
    __asm__ volatile("dmb ishst" ::: "memory");
    regs[2] = (uintptr_t)s->header;
}

static int og_release_held(void) {
    return (rd32(FW_UI_SW1_VA) & FW_UI_SW1_RELEASE_MODE) != 0u;
}

static void og_restore_once(volatile z52_nraw_opengate_state_t *st) {
    if (__atomic_load_n(&st->restore_checked, __ATOMIC_ACQUIRE) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) || st->pending_format ||
        rd32(FW_OG_POWER_STATE_VA) >= FW_OG_POWER_SHUTDOWN ||
        rd32(FW_OG_LV_MODE_VA) == 7u || rd32(FW_OG_LV_PHASE_VA) == 3u ||
        rd32(FW_STILL_MOVIE_REC_STATE_VA) >= 2u || og_release_held()) return;

    uint32_t size = rd32(FW_OG_NRAW_SIZE_VA), rate = rd32(FW_OG_NRAW_RATE_VA);
    if (!rate || (size != 6u && (size != 4u || rd32(FW_OG_SHOOT_MODE_VA) != 1u ||
        rd32(FW_OG_VIDEO_FILE_TYPE_VA) != Z52_VIDEO_FILE_TYPE_NRAW ||
        !__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)))) return;
    uint32_t tag = og_restore_tag(st->format_mode, rate);
    uint32_t saved = z52_setting_get_nraw_opengate_restore_tag();
    /* A transient rate or incomplete settings bank must not consume the request. */
    if (size == 4u && (st->format_mode < Z52_NRAW_FMT_6K_16_9 || !tag || saved != tag)) return;
    if (__atomic_exchange_n(&st->restore_checked, 1u, __ATOMIC_ACQ_REL)) return;
    if (size == 6u) {
        /* A retained live 6K size does not by itself prove a legacy bank. */
        if (st->format_mode < Z52_NRAW_FMT_6K_16_9 || !tag || saved != tag)
            fw_save_settings();
        return;
    }
    const uint32_t keys[] = {FW_PROP_NRAW_SIZE, FW_PROP_NRAW_RATE};
    const uint32_t values[] = {6u, rate};
    st->restore_requests++;
    st->restore_result = fw_prop_set_batch(keys, values, 2u);
}

/* Slot 37 (flag_pred_eval, 0x403A8D98): run 6K batch property restoration on
 * the native UI thread (all 125 stock callers of 0x403F8D74 are in UI) instead
 * of the pipeline worker tick at 0x41013668. Never modifies regs[]. */
void z52_og_ui_restore_before(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC ||
        __atomic_load_n(&st->restore_checked, __ATOMIC_ACQUIRE) ||
        rd32(FW_OG_POWER_STATE_VA) >= FW_OG_POWER_SHUTDOWN) return;
    z52_nraw_og_sync_from_persist(st);
    og_restore_once(st);
}

static void nraw_sync_hud_vid_fmt(volatile z52_nraw_opengate_state_t *st) {
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) {
        return;
    }
    uint32_t sz   = rd32(FW_OG_NRAW_SIZE_VA);
    uint32_t rate = rd32(FW_OG_NRAW_RATE_VA);
    if (rate < 6u || rate > 8u) {
        return;
    }
    uint32_t fmt = (st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG)
        ? st->format_mode : Z52_NRAW_FMT_4K_16_9;
    uint32_t ridx = rate - 6u; /* 0=30p, 1=25p, 2=24p */
    uint32_t desired = 0u;
    if (sz == 6u) {
        desired = (fmt == Z52_NRAW_FMT_6K_3_2_OG)
            ? (FW_LV_HUD_VID_FMT_6K_30_STAR + ridx * 2u)
            : (FW_LV_HUD_VID_FMT_6K_30      + ridx * 2u);
    } else if (sz == 4u) {
        desired = (fmt == Z52_NRAW_FMT_4K_3_2_OG)
            ? (FW_LV_HUD_VID_FMT_4K_30_STAR + ridx * 2u)
            : (FW_LV_HUD_VID_FMT_4K_30      + ridx * 2u);
    } else {
        return;
    }
    if (fw_prop_get(FW_PROP_ID_LV_HUD_VID_FMT) != desired) {
        fw_prop_set(FW_PROP_ID_LV_HUD_VID_FMT, desired);
    }
}

void z52_nraw_video_menu_refresh(void *window) {
    if (!window) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    if (fw_prop_get(FW_PROP_VIDEO_FILE_TYPE) != Z52_VIDEO_FILE_TYPE_NRAW) {
        return;
    }
    uint32_t sz   = fw_prop_get(FW_PROP_NRAW_SIZE);
    uint32_t rate = fw_prop_get(FW_PROP_NRAW_RATE);
    if (rate < 6u || rate > 8u) {
        return;
    }
    uint32_t fmt  = z52_nraw_format_menu_get();
    uint32_t ridx = rate - 6u;
    uint32_t icon = 0u;
    if (sz == 6u) {
        icon = (fmt == Z52_NRAW_FMT_6K_3_2_OG)
            ? (FW_ICON_6K_30_STAR + ridx * 2u)
            : (FW_ICON_6K_30      + ridx * 2u);
    } else if (sz == 4u) {
        icon = (fmt == Z52_NRAW_FMT_4K_3_2_OG)
            ? (FW_ICON_4K_30_STAR + ridx * 2u)
            : (FW_ICON_4K_30      + ridx * 2u);
    } else {
        return;
    }
    void *fsfr_w = fw_row_value(window, FW_VIDEO_MENU_ITEM_FSFR, FW_MENU_VALUE_WIDGET);
    if (fsfr_w) {
        fw_text_bind(fsfr_w, icon);
    }
    nraw_sync_hud_vid_fmt(st);
}

void z52_nraw_opengate_tick(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    uint32_t q = z52_feature_enabled(Z52_FEAT_NRAW_TIERS) ? st->quality_mode : 0u;
    uint32_t factor = og_in_movie_nraw(st) ? quality_to_tenc_factor(q) : 15u;
    uint32_t prev_factor = st->applied_tenc_factor;
    if (factor != prev_factor) {
        nraw_og_backup_stock(st);
        write_tenc_factor(factor == 15u ? st->stock_tenc0_idx7 : factor,
                          factor == 15u ? st->stock_tenc1_idx7 : factor);
        st->applied_tenc_factor = factor;
    }
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) {
        og_apply_format(st, Z52_NRAW_FMT_4K_16_9);
        st->replan_mark = 0u;
    } else if (st->force_apply && st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG) {
        og_apply_format(st, st->format_mode); /* QEMU only */
    }
    uint32_t w, h;
    format_to_dims(st->applied_format, &w, &h);
    if (w != st->active_w || h != st->active_h || factor != prev_factor) {
        update_bitrate_estimate(st, w, h, factor);
    }
    nraw_sync_hud_vid_fmt(st);
}

/* Only the second comparison decides the rebuild. Capture the decision
 * before stock clobbers x1. Leave native differences and overrides intact. */
void z52_og_compare_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    st->compare_format[cpu] = 0u;
    uint64_t old = regs[0], next = regs[1];
    if (!og_in_movie_nraw(st) || st->force_apply ||
        !dram_ptr_ok(old, 0x390u) || !dram_ptr_ok(next, 0x390u) ||
        rd32(old) != 1u || rd32(next) != 1u || rd32(old + 4u) || rd32(next + 4u) ||
        rd32(old + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW ||
        rd32(next + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW ||
        rd32(old + 0x37Cu) != rd32(next + 0x37Cu) ||
        rd32(old + 0x380u) != rd32(next + 0x380u)) return;
    uint32_t size = rd32(next + 0x37Cu);
    if (size != 4u && size != 6u) return;
    uint32_t want = og_requested_format(st, next);
    if (want == st->applied_format) {
        st->replan_mark = 0u;
        return;
    }
    /* The first native plan can precede patch activation. */
    if ((want >= Z52_NRAW_FMT_6K_16_9) != (size == 6u) ||
        (st->lv_applies && (st->applied_format >= Z52_NRAW_FMT_6K_16_9) != (size == 6u))) return;
    st->compare_format[cpu] = (uint8_t)(want + 1u);
}

void z52_og_compare_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    uint8_t mark = st->compare_format[cpu];
    st->compare_format[cpu] = 0u;
    if (!mark || (regs[0] & 1u) || mark == st->replan_mark || og_release_held() ||
        !og_in_movie_nraw(st) || rd32(FW_OG_LV_MODE_VA) == 7u ||
        rd32(FW_OG_LV_PHASE_VA) == 3u) return;
    st->replan_mark = mark;
    st->replan_requests++;
    regs[0] = 1u;
}

/* The view pass precedes the sensor-plan latch. Both the change mask
 * and the rectangle lookup must see the same requested aspect. */
static uint32_t og_monitor_open(volatile const z52_nraw_opengate_state_t *st) {
    uint32_t pending = st->pending_format;
    uint32_t kind = fmt_to_og_kind(pending ? pending - 1u : st->format_mode);
    return !st->og_sync_foreign && kind && kind == rd32(FW_OG_NRAW_SIZE_VA);
}

void z52_og_view_mask_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return;
    /* Native area override sets bit 3, shared by both window masks
     * (0x5d and 0x6e). Keep it pending until output 0 actually refreshes. */
    if (!og_release_held() && og_monitor_open(st) != st->window_og) regs[24] |= 8u;
}

void z52_og_window_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    /* Cover main display outputs: 0=LCD (1024x682), 1=EVF std (1280x852), 2=EVF small (1024x682).
     * Leave external HDMI outputs (4..8) untouched. */
    if (st->magic != Z52_NRAW_OG_MAGIC || (uint32_t)regs[0] > 2u ||
        (uint32_t)regs[1] != 1u) return;
    uint32_t open = og_in_movie_nraw(st) && z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) &&
                    og_monitor_open(st);
    if (open) {
        regs[1] = 0u;
        st->window_fixes++;
    }
    st->window_og = open;
}

/* AVC sample entry only. Match all 24 bytes of C1.20's three FX proxy
 * SPS variants, including copies in RAM. The MP4 stts supplies timing.
 * Replace only the source of the avcC copy, never the encoder buffer. */
void z52_og_proxy_sps_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    uint64_t src = regs[1];
    if ((uint32_t)regs[2] != 24u || !og_active_32_kind(st)) return;
    if (src != FW_OG_SPS_30_VA && src != FW_OG_SPS_25_VA &&
        src != FW_OG_SPS_24_VA && !dram_ptr_ok(src, 24u)) return;
    static const uint8_t sar_27_32[24] = {
        0x67,0x64,0x00,0x2a,0xac,0xd3,0x01,0xe0,0x08,0x9f,0x97,0xff,
        0x00,0x1b,0x00,0x20,0x6e,0x02,0x02,0x02,0x0f,0x1c,0x31,0x96
    };
    if (rbe32(src) != 0x6764002au || rbe32(src+4) != 0xacd301e0u ||
        rbe32(src+8) != 0x089f966eu || rbe32(src+12) != 0x02020280u) return;
    uint32_t a = rbe32(src+16), b = rbe32(src+20);
    if ((a == 0x0001f480u && (b == 0x00753042u || b == 0x005dc042u)) ||
        (a == 0x0001f400u && b == 0x0061a842u)) {
        regs[1] = (uint64_t)(uintptr_t)sar_27_32;
        st->proxy_fixes++;
    }
}

void z52_og_apply_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    uint64_t ctx = regs[0];
    if (!dram_ptr_ok(ctx, 0x390u)) return;
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    if (st->force_apply) return;
    uint32_t fmt = og_requested_format(st, ctx);
    if (rd32(ctx) == 1u && rd32(ctx + 0x38Cu) == Z52_VIDEO_FILE_TYPE_NRAW &&
        rd32(ctx + 0x37Cu) == 6u && fmt == Z52_NRAW_FMT_4K_16_9) st->plan_fallbacks++;
    og_apply_format(st, fmt);
    st->replan_mark = 0u;
    st->lv_applies++;
}


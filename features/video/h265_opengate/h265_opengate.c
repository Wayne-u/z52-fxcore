#include "h265_opengate.h"

typedef uint64_t (*hv_nctg_fn_t)(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

static inline uint32_t hv_row_mixed(uint64_t va) {
    uint16_t v = hv_rd16(va);
    return (v == 3432u || v == 4040u) ? 1u : 0u;
}

static inline uint32_t hv_block_mixed(uint64_t va) {
    uint32_t ok = 1u;
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        uint16_t v = hv_rd16(va + i);
        ok &= (v == hv_rd16(FW_OG_BLOCK_STOCK_VA + i) ||
               v == hv_rd16(FW_OG_BLOCK_OPEN_VA + i)) ? 1u : 0u;
    }
    return ok;
}

static inline void hv_copy_block16(uint64_t dst_va, uint64_t src_va) {
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        hv_wr16(dst_va + i, hv_rd16(src_va + i));
    }
}

static void hv_init_if_needed(volatile z52_h265_og_state_t *st) {
    if (st->magic == Z52_H265_OG_MAGIC && st->version == Z52_H265_OG_VERSION) {
        return;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_h265_og_state_t); i++) {
        raw[i] = 0u;
    }
    st->version = Z52_H265_OG_VERSION;
    st->mode    = Z52_H265_OG_OFF;
    hv_dmb_st();
    st->magic   = Z52_H265_OG_MAGIC;
}

static void hv_sync_from_persist(volatile z52_h265_og_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)) {
        return;
    }
    uint32_t m = Z52_H265_OG_OFF;
    if (z52_setting_read_h265_opengate_mode(&m) == Z52_SETTING_STATUS_VALID) {
        st->mode = (m == Z52_H265_OG_3840_2560) ? Z52_H265_OG_3840_2560 : Z52_H265_OG_OFF;
        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
        if (st->mode != Z52_H265_OG_OFF) {
            z52_gate_arm_from_menu();
        }
    }
}

/* True when Movie mode + H.265 8/10-bit + UHD (size==2) + 30/25/24p (rate 6..8) + user enabled. */
uint32_t z52_hv_is_eligible(volatile const z52_h265_og_state_t *st) {
    if (st->magic != Z52_H265_OG_MAGIC || st->foreign_table != 0u) {
        return 0u;
    }
    if (st->mode != Z52_H265_OG_3840_2560 || !z52_feature_enabled(Z52_FEAT_OPENGATE_H265)) {
        return 0u;
    }
    if (st->force_apply != 0u) {
        return 1u;
    }
    if (hv_rd32(FW_OG_SHOOT_MODE_VA) != 1u) {
        return 0u;
    }
    /* Match Zf real-camera safety contract: FX full-frame only, Electronic VR & Hi-Res Zoom OFF. */
    if (hv_rd32(FW_HV_IMG_AREA_VA) != FW_HV_IMG_AREA_FX ||
        hv_rd32(FW_HV_EVR_VA) != 0u ||
        hv_rd32(FW_HV_HIRES_ZOOM_VA) != 0u) {
        return 0u;
    }
    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    uint32_t sz = 0u, rate = 0u;
    if (vft == FW_HV_VFT_H265_8BIT) {
        sz   = hv_rd32(FW_HV_SIZE8_VA);
        rate = hv_rd32(FW_HV_RATE8_VA);
    } else if (vft == FW_HV_VFT_H265_10BIT) {
        sz   = hv_rd32(FW_HV_SIZE10_VA);
        rate = hv_rd32(FW_HV_RATE10_VA);
    } else {
        return 0u;
    }
    return (sz == FW_HV_SIZE_UHD && rate >= 6u && rate <= 8u) ? 1u : 0u;
}

/* Active HEVC 3:2 session: either Pool 0x50 4-slot latch is live (verified handle) or force_apply. */
uint32_t z52_hv_session_active(volatile const z52_h265_og_state_t *st) {
    if (!z52_hv_is_eligible(st)) {
        return 0u;
    }
    if (st->force_apply != 0u) {
        return 1u;
    }
    if (st->latch == 0u || st->token == 0u) {
        return 0u;
    }
    if (hv_rd8(FW_HV_FLAG_VA) != 1u || hv_rd32(FW_HV_HANDLE_VA) != st->token) {
        return 0u;
    }
    return 1u;
}

/* Safely swap REC6 (6064x3432 <-> 6064x4040 + BLOCK_OPEN) without touching static readout tables. */
void z52_hv_sync_rec6(volatile z52_h265_og_state_t *st, uint32_t enable) {
    if (enable && st->rec6_swapped) {
        return;
    }
    if (!enable && !st->rec6_swapped) {
        return;
    }
    if (hv_rd16(FW_OG_REC6_VA + 6ULL) != 6064u ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x002ULL) ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x19EULL) ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x1F4ULL) ||
        !hv_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
        st->foreign_table = 1u;
        return;
    }
    uint16_t rows = enable ? 4040u : 3432u;
    uint64_t blk  = enable ? FW_OG_BLOCK_OPEN_VA : FW_OG_BLOCK_STOCK_VA;
    hv_wr16(FW_OG_REC6_VA + 0x002ULL, rows);
    hv_wr16(FW_OG_REC6_VA + 0x19EULL, rows);
    hv_wr16(FW_OG_REC6_VA + 0x1F4ULL, rows);
    hv_copy_block16(FW_OG_REC6_VA + 0x202ULL, blk);
    hv_dmb_st();
    st->rec6_swapped = enable ? 1u : 0u;
}

/* ---- NCTG Tag 0x101 getter wrapper (.data pointer at FW_HV_NCTG_101_PTR_VA) ---- */
static uint64_t z52_hv_nctg_101_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint32_t mode  = hv_dram_ok(a0, 0xF0ULL) ? hv_rd32(a0 + 0x0CULL) : 0u;
    uint32_t proxy = hv_dram_ok(a0, 0xF0ULL) ? (uint32_t)hv_rd8(a0 + 0xECULL) : 1u;
    hv_nctg_fn_t orig = (hv_nctg_fn_t)(uintptr_t)st->stock_nctg_101_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (hv_dram_ok(a1, 0xD0ULL) && proxy == 0u && mode == FW_HV_SIZE_UHD &&
        z52_hv_session_active(st) && hv_rd32(a1 + 0xC4ULL) == 0x08700F00u) {
        hv_wr32(a1 + 0xC4ULL, 0x0A000F00u);
        st->nctg_fixes++;
    }
    return r;
}

static void hv_set_nctg_hook(volatile z52_h265_og_state_t *st, uint32_t enable) {
    if (enable && !st->nctg_swapped) {
        uint64_t cur = hv_rd64(FW_HV_NCTG_101_PTR_VA);
        if (cur == FW_HV_NCTG_101_STOCK_VA) {
            st->stock_nctg_101_fn = cur;
            hv_wr64(FW_HV_NCTG_101_PTR_VA, (uint64_t)(uintptr_t)&z52_hv_nctg_101_wrap);
            hv_dmb_st();
            st->nctg_swapped = 1u;
        }
    } else if (!enable && st->nctg_swapped) {
        if (st->stock_nctg_101_fn != 0ULL) {
            hv_wr64(FW_HV_NCTG_101_PTR_VA, st->stock_nctg_101_fn);
            hv_dmb_st();
        }
        st->nctg_swapped = 0u;
    }
}

void z52_hv_init(void) {
    hv_init_if_needed(z52_h265_og_state());
}

void z52_hv_tick(void) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    hv_init_if_needed(st);
    hv_sync_from_persist(st);

    uint32_t eligible = z52_hv_is_eligible(st);
    if (!eligible) {
        if (st->latch) {
            st->latch = 0u;
            st->token = 0u;
        }
        z52_hv_sync_rec6(st, 0u);
        hv_set_nctg_hook(st, 0u);
        st->replan_mark = 0u;
    } else {
        hv_set_nctg_hook(st, 1u);
        if (st->force_apply) {
            z52_hv_sync_rec6(st, 1u);
        }
    }
}

uint32_t z52_hv_menu_get(void) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    hv_init_if_needed(st);
    hv_sync_from_persist(st);
    return (st->mode == Z52_H265_OG_3840_2560) ? Z52_H265_OG_3840_2560 : Z52_H265_OG_OFF;
}

void z52_hv_menu_pick(uint32_t idx) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    hv_init_if_needed(st);
    uint32_t next = (idx == Z52_H265_OG_3840_2560) ? Z52_H265_OG_3840_2560 : Z52_H265_OG_OFF;
    st->mode = next;
    st->replan_mark = 0u;
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    if (next != Z52_H265_OG_OFF) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_h265_opengate_mode(next);
}

/* ---- LiveView compare / apply / 3:2 monitor window coordination (Movie H.265 only) ---- */
void z52_hv_compare_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    st->compare_mark[cpu] = 0u;
    if (st->force_apply != 0u || !hv_dram_ok(regs[0], 0x390ULL) || !hv_dram_ok(regs[1], 0x390ULL)) {
        return;
    }
    uint32_t vft0 = hv_rd32(regs[0] + 0x38CULL);
    uint32_t vft1 = hv_rd32(regs[1] + 0x38CULL);
    if ((vft0 != FW_HV_VFT_H265_8BIT && vft0 != FW_HV_VFT_H265_10BIT) || vft0 != vft1) {
        return;
    }
    uint32_t want = z52_hv_is_eligible(st);
    if (want != st->rec6_swapped) {
        st->compare_mark[cpu] = (uint8_t)(want + 1u);
    }
}

void z52_hv_compare_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint8_t mark = st->compare_mark[cpu];
    st->compare_mark[cpu] = 0u;
    if (!mark || (regs[0] & 1ULL) || mark == st->replan_mark ||
        hv_rd32(FW_OG_LV_MODE_VA) == 7u || hv_rd32(FW_OG_LV_PHASE_VA) == 3u) {
        return;
    }
    st->replan_mark = mark;
    st->replan_requests++;
    regs[0] = 1ULL;
}

/* Priority 40 (before nraw_opengate @ 50): relinquish REC6/NCTG when leaving H.265. */
void z52_hv_apply_release(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    hv_init_if_needed(st);
    hv_sync_from_persist(st);
    if (!hv_dram_ok(regs[0], 0x390ULL) || st->force_apply != 0u) {
        return;
    }
    uint32_t vft = hv_rd32(regs[0] + 0x38CULL);
    if (vft != FW_HV_VFT_H265_8BIT && vft != FW_HV_VFT_H265_10BIT) {
        if (st->latch) {
            st->latch = 0u;
            st->token = 0u;
        }
        if (st->rec6_swapped) {
            z52_hv_sync_rec6(st, 0u);
        }
        if (st->nctg_swapped) {
            hv_set_nctg_hook(st, 0u);
        }
        st->replan_mark = 0u;
    }
}

/* Priority 60 (after nraw_opengate @ 50): apply or disarm H.265 REC6/NCTG state. */
void z52_hv_apply_acquire(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    hv_init_if_needed(st);
    hv_sync_from_persist(st);
    if (!hv_dram_ok(regs[0], 0x390ULL) || st->force_apply != 0u) {
        return;
    }
    uint32_t vft = hv_rd32(regs[0] + 0x38CULL);
    if (vft == FW_HV_VFT_H265_8BIT || vft == FW_HV_VFT_H265_10BIT) {
        uint32_t want = z52_hv_is_eligible(st);
        if (!want && st->latch) {
            st->latch = 0u;
            st->token = 0u;
        }
        z52_hv_sync_rec6(st, want);
        hv_set_nctg_hook(st, want);
        st->replan_mark = 0u;
    }
}

void z52_hv_view_mask_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    if (vft != FW_HV_VFT_H265_8BIT && vft != FW_HV_VFT_H265_10BIT) {
        return;
    }
    uint32_t open = z52_hv_is_eligible(st);
    if (open != st->window_og) {
        regs[24] |= 8ULL;
    }
}

void z52_hv_window_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC || (uint32_t)regs[0] > 2u || (uint32_t)regs[1] != 1u) {
        return;
    }
    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    if (vft != FW_HV_VFT_H265_8BIT && vft != FW_HV_VFT_H265_10BIT) {
        return;
    }
    uint32_t open = z52_hv_is_eligible(st);
    if (open) {
        regs[1] = 0ULL;
        st->window_fixes++;
    }
    st->window_og = open;
}

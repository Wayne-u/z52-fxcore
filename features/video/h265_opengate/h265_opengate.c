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
    if (st->magic == Z52_H265_OG_MAGIC &&
        st->version == Z52_H265_OG_VERSION) {
        return;
    }

    volatile uint8_t *raw = (volatile uint8_t *)st;

    for (uint32_t i = 0u; i < sizeof(z52_h265_og_state_t); i++) {
        raw[i] = 0u;
    }

    st->version = Z52_H265_OG_VERSION;
    st->mode = Z52_H265_OG_OFF;
    z52_mem_wmb();
    st->magic = Z52_H265_OG_MAGIC;
}

static void hv_sync_from_persist(volatile z52_h265_og_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }

    uint32_t m = Z52_H265_OG_OFF;

    if (z52_setting_read_h265_opengate_mode(&m) ==
        Z52_SETTING_STATUS_VALID) {
        st->mode = (m == Z52_H265_OG_3840_2560)
                       ? Z52_H265_OG_3840_2560
                       : Z52_H265_OG_OFF;

        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);

        if (st->mode != Z52_H265_OG_OFF) {
            z52_gate_arm_from_menu();
        }
    }
}

static inline void hv_clear_session(
    volatile z52_h265_og_state_t *st) {
    st->latch = 0u;
    st->token = 0u;

    /*
     * Preserve active_stop_latch until stock releases Pool 0x50.
     * An already-created 2560-row surface can still reach hv_stop.
     */
}

/*
 * Movie H.265 UHD, 24/25/30p, FX, electronic VR off and Hi-Res Zoom off.
 * force_apply retains its diagnostic bypass semantics.
 */
uint32_t z52_hv_is_eligible(
    volatile const z52_h265_og_state_t *st) {
    if (st->magic != Z52_H265_OG_MAGIC || st->foreign_table != 0u) {
        return 0u;
    }

    if (st->mode != Z52_H265_OG_3840_2560 ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_H265)) {
        return 0u;
    }

    if (st->force_apply != 0u) {
        return 1u;
    }

    if (st->dx_blocked != 0u || !z52_cam_is_video_mode()) {
        return 0u;
    }

    if (hv_rd32(FW_HV_IMG_AREA_VA) != FW_HV_IMG_AREA_FX ||
        hv_rd32(FW_HV_EVR_VA) != 0u ||
        hv_rd32(FW_HV_HIRES_ZOOM_VA) != 0u) {
        return 0u;
    }

    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    uint32_t sz;
    uint32_t rate;

    if (vft == FW_HV_VFT_H265_8BIT) {
        sz = hv_rd32(FW_HV_SIZE8_VA);
        rate = hv_rd32(FW_HV_RATE8_VA);
    } else if (vft == FW_HV_VFT_H265_10BIT) {
        sz = hv_rd32(FW_HV_SIZE10_VA);
        rate = hv_rd32(FW_HV_RATE10_VA);
    } else {
        return 0u;
    }

    return (sz == FW_HV_SIZE_UHD && rate >= 6u && rate <= 8u)
               ? 1u
               : 0u;
}

uint32_t z52_hv_session_active(
    volatile const z52_h265_og_state_t *st) {
    if (!z52_hv_is_eligible(st)) {
        return 0u;
    }

    if (st->force_apply != 0u) {
        return 1u;
    }

    if (st->latch == 0u || st->token == 0u) {
        return 0u;
    }

    if (hv_rd8(FW_HV_FLAG_VA) != 1u ||
        hv_rd32(FW_HV_HANDLE_VA) != st->token) {
        return 0u;
    }

    return 1u;
}

/*
 * Keep the sensor, REC6 and monitor window synchronized with the encoder.
 * Stock may retain its five-slot Pool 0x50 across a LiveView replan.
 * Only a validated four-slot session permits normal OpenGate activation.
 */
uint32_t z52_hv_frontend_active(
    volatile const z52_h265_og_state_t *st) {
    return z52_hv_session_active(st);
}

/*
 * Coordinate the shared REC6 record without modifying static readout
 * tables. A foreign record permanently disables this feature until
 * its RAM state is initialized again.
 */
void z52_hv_sync_rec6(
    volatile z52_h265_og_state_t *st,
    uint32_t enable) {
    if (enable && st->foreign_table != 0u) {
        return;
    }

    if (!enable && st->rec6_swapped == 0u) {
        return;
    }

    /*
     * Validate even an already-swapped record before treating it as
     * usable. Another owner may have changed it since the last apply.
     */
    if (hv_rd16(FW_OG_REC6_VA + 6ULL) != 6064u ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x002ULL) ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x19EULL) ||
        !hv_row_mixed(FW_OG_REC6_VA + 0x1F4ULL) ||
        !hv_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
        st->foreign_table = 1u;
        return;
    }

    if (enable && st->rec6_swapped != 0u) {
        return;
    }

    uint16_t rows = enable ? 4040u : 3432u;
    uint64_t blk = enable ? FW_OG_BLOCK_OPEN_VA
                          : FW_OG_BLOCK_STOCK_VA;

    hv_wr16(FW_OG_REC6_VA + 0x002ULL, rows);
    hv_wr16(FW_OG_REC6_VA + 0x19EULL, rows);
    hv_wr16(FW_OG_REC6_VA + 0x1F4ULL, rows);

    hv_copy_block16(FW_OG_REC6_VA + 0x202ULL, blk);
    z52_mem_wmb();

    st->rec6_swapped = enable ? 1u : 0u;
}

/* ---- NCTG Tag 0x101 getter ---- */

static uint64_t z52_hv_nctg_101_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    uint32_t valid = hv_dram_ok(a0, 0xF0ULL);
    uint32_t mode = valid ? hv_rd32(a0 + 0x0CULL) : 0u;
    uint32_t proxy = valid ? (uint32_t)hv_rd8(a0 + 0xECULL) : 1u;

    uint64_t stock = __atomic_load_n(
        &st->stock_nctg_101_fn, __ATOMIC_ACQUIRE);

    hv_nctg_fn_t orig = (hv_nctg_fn_t)(uintptr_t)stock;

    uint64_t r = orig
                     ? orig(a0, a1, a2, a3, a4, a5, a6, a7)
                     : 0ULL;

    if (hv_dram_ok(a1, 0xD0ULL) &&
        proxy == 0u &&
        mode == FW_HV_SIZE_UHD &&
        z52_hv_session_active(st) &&
        hv_rd32(a1 + 0xC4ULL) == 0x08700F00u) {
        hv_wr32(a1 + 0xC4ULL, 0x0A000F00u);
        st->nctg_fixes++;
    }

    return r;
}

static void hv_set_nctg_hook(
    volatile z52_h265_og_state_t *st,
    uint32_t enable) {
    uint64_t wrapper = (uint64_t)(uintptr_t)&z52_hv_nctg_101_wrap;

    if (enable) {
        if (st->foreign_table != 0u) {
            return;
        }

        uint64_t cur = hv_rd64(FW_HV_NCTG_101_PTR_VA);

        if (cur == wrapper) {
            st->nctg_swapped =
                (__atomic_load_n(&st->stock_nctg_101_fn,
                                 __ATOMIC_ACQUIRE) != 0ULL)
                    ? 1u
                    : 0u;
            return;
        }

        if (cur != FW_HV_NCTG_101_STOCK_VA) {
            st->nctg_swapped = 0u;
            return;
        }

        /*
         * Publish the original function before exposing the wrapper.
         * The wrapper loads the saved pointer with acquire ordering.
         */
        __atomic_store_n(&st->stock_nctg_101_fn,
                         cur, __ATOMIC_RELEASE);
        z52_mem_wmb();

        hv_wr64(FW_HV_NCTG_101_PTR_VA, wrapper);
        z52_mem_wmb();

        st->nctg_swapped = 1u;
        return;
    }

    /*
     * Restore only a pointer still owned by this wrapper.
     * Keep the saved stock pointer available to callers already inside
     * the wrapper during teardown.
     */
    if (st->nctg_swapped != 0u) {
        uint64_t stock = __atomic_load_n(
            &st->stock_nctg_101_fn, __ATOMIC_ACQUIRE);

        if (hv_rd64(FW_HV_NCTG_101_PTR_VA) == wrapper &&
            stock != 0ULL) {
            hv_wr64(FW_HV_NCTG_101_PTR_VA, stock);
            z52_mem_wmb();
        }
    }

    st->nctg_swapped = 0u;
}

/*
 * Recover a stale OpenGate slot only while the reservation lock is idle.
 * Claim the lock and recheck the word to avoid overwriting a reservation
 * that started between the initial observation and recovery.
 */
static void hv_recover_idle_slot(
    volatile z52_h265_og_state_t *st) {
    if (__atomic_load_n(&st->resv_in_flight,
                        __ATOMIC_ACQUIRE) != 0u ||
        !hv_dram_ok(FW_HV_SLOT_WORD_VA, 4ULL) ||
        hv_rd32(FW_HV_SLOT_WORD_VA) != FW_HV_SLOT_OPEN) {
        return;
    }

    uint32_t expected = 0u;

    if (!__atomic_compare_exchange_n(
            &st->resv_in_flight,
            &expected,
            1u,
            0,
            __ATOMIC_ACQUIRE,
            __ATOMIC_RELAXED)) {
        return;
    }

    if (hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN) {
        hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_STOCK);
        z52_mem_wmb();
        st->slot_recoveries++;
    }

    hv_resv_unlock(st);
}

void z52_hv_init(void) {
    hv_init_if_needed(z52_h265_og_state());
}

void z52_hv_tick(void) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    hv_init_if_needed(st);
    hv_sync_from_persist(st);
    hv_recover_idle_slot(st);

    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    uint32_t in_h265_video =
        hv_is_h265_vft(vft) &&
        (st->force_apply != 0u || z52_cam_is_video_mode());
    uint32_t active = in_h265_video && z52_hv_frontend_active(st);

    if (!in_h265_video) {
        st->window_og = 0u;
    }

    if (!active) {
        /*
         * Remember the pending OFF transition before restoring REC6.
         * This also handles loss of a previously latched Pool 0x50.
         */
        if (st->rec6_swapped != 0u || st->applied_og != 0u) {
            if (st->replan_needed == 0u ||
                st->replan_mark == 2u) {
                hv_request_replan(st);
            }
        }

        hv_clear_session(st);
        z52_hv_sync_rec6(st, 0u);
        hv_set_nctg_hook(st, 0u);
    } else {
        /*
         * Force mode may synchronously acquire REC6 for diagnostics.
         * Normal LiveView acquisition is handled by lv_apply.
         */
        if (st->force_apply != 0u) {
            z52_hv_sync_rec6(st, 1u);
        }

        if (st->foreign_table != 0u ||
            st->rec6_swapped == 0u) {
            hv_set_nctg_hook(st, 0u);
        } else {
            hv_set_nctg_hook(st, 1u);
        }
    }

    if (hv_rd8(FW_HV_FLAG_VA) == 0u &&
        !z52_hv_session_active(st)) {
        st->active_stop_latch = 0u;
    }
}

uint32_t z52_hv_menu_get(void) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    hv_init_if_needed(st);
    hv_sync_from_persist(st);

    return (st->mode == Z52_H265_OG_3840_2560)
               ? Z52_H265_OG_3840_2560
               : Z52_H265_OG_OFF;
}

void z52_hv_menu_pick(uint32_t idx) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    hv_init_if_needed(st);

    uint32_t next = (idx == Z52_H265_OG_3840_2560)
                        ? Z52_H265_OG_3840_2560
                        : Z52_H265_OG_OFF;

    if (next != st->mode || next != st->applied_og) {
        hv_request_replan(st);
    }

    /*
     * A menu selection carries no resolved image-area information.
     * Retain the DX guard across OFF/ON toggles until a configuration
     * observation establishes the effective crop.
     */
    st->mode = next;

    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);

    if (next != Z52_H265_OG_OFF) {
        z52_gate_arm_from_menu();
    }

    (void)z52_setting_set_h265_opengate_mode(next);
}

/* ---- LiveView compare and apply ---- */

void z52_hv_compare_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    st->compare_mark[cpu] = 0u;

    if (st->force_apply != 0u ||
        !hv_dram_ok(regs[0], 0x390ULL) ||
        !hv_dram_ok(regs[1], 0x390ULL)) {
        return;
    }

    uint32_t vft0 = hv_rd32(regs[0] + 0x38CULL);
    uint32_t vft1 = hv_rd32(regs[1] + 0x38CULL);

    if (!hv_is_h265_vft(vft0) || vft0 != vft1) {
        return;
    }

    /* The incoming configuration contains the next resolved crop. */
    hv_refresh_dx_blocked(st, regs[1]);

    uint32_t want = z52_hv_frontend_active(st);

    /*
     * Permit one eligible menu-triggered replan before reservation.
     * A stock apply consumes that request even if the pool stays held.
     * A subsequent latch or loss of ownership changes the desired state.
     */
    if ((want != st->applied_og || want != st->rec6_swapped) ||
        (st->replan_needed != 0u &&
         (z52_hv_is_eligible(st) ||
          st->applied_og != 0u ||
          st->rec6_swapped != 0u))) {
        st->compare_mark[cpu] = (uint8_t)(want + 1u);
    }
}

void z52_hv_compare_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint8_t mark = st->compare_mark[cpu];

    st->compare_mark[cpu] = 0u;

    if (mark == 0u ||
        (regs[0] & 1ULL) != 0ULL ||
        mark == st->replan_mark ||
        hv_rd32(FW_OG_LV_MODE_VA) == 7u ||
        hv_rd32(FW_OG_LV_PHASE_VA) == 3u) {
        return;
    }

    st->replan_mark = mark;
    st->replan_requests++;
    regs[0] = 1ULL;
}

/*
 * Priority 40, before nraw_opengate at priority 50.
 * Release shared ownership when leaving H.265 or video mode.
 * Photo mode may retain the previous movie file type.
 */
void z52_hv_apply_release(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    hv_init_if_needed(st);
    hv_sync_from_persist(st);

    if (!hv_dram_ok(regs[0], 0x390ULL)) {
        return;
    }

    uint32_t vft = hv_rd32(regs[0] + 0x38CULL);

    if (!hv_is_h265_vft(vft) ||
        (st->force_apply == 0u && !z52_cam_is_video_mode())) {
        hv_clear_session(st);

        z52_hv_sync_rec6(st, 0u);
        hv_set_nctg_hook(st, 0u);

        st->dx_blocked = 0u;
        st->window_og = 0u;
        st->applied_og = 0u;
        st->replan_mark = 0u;
        st->replan_needed = 0u;
        return;
    }

    hv_refresh_dx_blocked(st, regs[0]);
}

/*
 * Priority 60, after nraw_opengate at priority 50.
 * Commit the actual REC6 result before clearing the pending replan.
 * An eligible configuration without a latched pool stays at stock 16:9.
 */
void z52_hv_apply_acquire(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    hv_init_if_needed(st);
    hv_sync_from_persist(st);

    if (!hv_dram_ok(regs[0], 0x390ULL) ||
        st->force_apply != 0u) {
        return;
    }

    uint32_t vft = hv_rd32(regs[0] + 0x38CULL);

    if (!hv_is_h265_vft(vft) || !z52_cam_is_video_mode()) {
        return;
    }

    hv_refresh_dx_blocked(st, regs[0]);

    uint32_t want = z52_hv_frontend_active(st);

    if (!want) {
        hv_clear_session(st);
    }

    z52_hv_sync_rec6(st, want);

    if (want && (st->foreign_table != 0u ||
                 st->rec6_swapped == 0u)) {
        hv_set_nctg_hook(st, 0u);
        hv_clear_session(st);
        st->applied_og = 0u;
    } else {
        hv_set_nctg_hook(st, want);
        st->applied_og = want;
    }

    st->replan_mark = 0u;
    st->replan_needed = 0u;
}

/* ---- LCD and EVF monitor window ---- */

void z52_hv_view_mask_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    uint32_t in_h265_video =
        hv_is_h265_vft(vft) &&
        (st->force_apply != 0u || z52_cam_is_video_mode());

    if (!in_h265_video) {
        st->window_og = 0u;
        return;
    }

    uint32_t open = z52_hv_frontend_active(st);

    if (open != st->window_og) {
        regs[24] |= 8ULL;
    }
}

void z52_hv_window_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);
    uint32_t in_h265_video =
        hv_is_h265_vft(vft) &&
        (st->force_apply != 0u || z52_cam_is_video_mode());

    /*
     * Photo mode can supply regs[1] == 0 while the movie file type
     * still indicates H.265. Clear ownership before filtering arguments.
     */
    if (!in_h265_video) {
        st->window_og = 0u;
        return;
    }

    if ((uint32_t)regs[0] > 2u ||
        (uint32_t)regs[1] != 1u) {
        return;
    }

    uint32_t open = z52_hv_frontend_active(st);

    if (open) {
        regs[1] = 0ULL;
        st->window_fixes++;
    }

    st->window_og = open;
}

#include "h265_opengate.h"

/* Pure-RO class-2 UHD width and height pair. */
static const uint16_t z52_hv_pair_3840x2560[2] = {
    0x0F00u, 0x0A00u
};

static inline uint32_t hv_apart(uint64_t in_va, uint64_t out_va) {
    return (in_va != 0ULL &&
            out_va != 0ULL &&
            (out_va + 4ULL <= in_va ||
             out_va >= in_va + 0x28ULL))
               ? 1u
               : 0u;
}

static inline uint32_t hv_node_ok(uint32_t h) {
    if (((h >> 16u) & 0xFFu) != 0x50u ||
        (h & 0xFFFFu) >= 10u) {
        return 0u;
    }

    uint64_t node = hv_rd64(
        FW_HV_POOL50_VA + 8ULL +
        8ULL * (uint64_t)(h & 0xFFFFu));

    if (!hv_dram_ok(node, 0x20ULL) ||
        hv_rd32(node) != h) {
        return 0u;
    }

    return (hv_rd64(node + 8ULL) ==
                hv_rd64(FW_HV_BASE_WORD_VA) &&
            hv_rd32(node + 0x10ULL) ==
                FW_HV_SLOT_OPEN * FW_HV_COUNT_OPEN &&
            hv_rd32(node + 0x18ULL) == FW_HV_SLOT_OPEN &&
            hv_rd32(node + 0x1CULL) == FW_HV_COUNT_OPEN)
               ? 1u
               : 0u;
}

/* ---- Slot 70: Pool 0x50 reservation ---- */

/*
 * Consume one pending nested return without underflow.
 *
 * This counter implements inner-first unwinding. It carries no individual
 * call identity, so arbitrary concurrent return ordering would require
 * additional trampoline-provided per-invocation storage.
 */
static inline uint32_t hv_consume_contended(
    volatile z52_h265_og_state_t *st) {
    uint32_t pending = __atomic_load_n(
        &st->resv_contended, __ATOMIC_ACQUIRE);

    while (pending != 0u) {
        if (__atomic_compare_exchange_n(
                &st->resv_contended,
                &pending,
                pending - 1u,
                0,
                __ATOMIC_ACQ_REL,
                __ATOMIC_ACQUIRE)) {
            return 1u;
        }
    }

    return 0u;
}

/*
 * BL 0x40E5D6D4 -> 0x410272DC(cfg, count).
 * This is the only verified ROM caller of FW_HV_FN_RESV.
 */
void z52_hv_resv_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    if (__atomic_exchange_n(&st->resv_in_flight,
                            1u, __ATOMIC_ACQUIRE) != 0u) {
        /*
         * Preserve all outer transaction fields, including same-CPU
         * resv_armed, the saved slot, owner, session latch and token.
         */
        (void)__atomic_add_fetch(
            &st->resv_contended, 1u, __ATOMIC_ACQ_REL);

        hv_guard_skip(st);

        if ((uint32_t)regs[1] == FW_HV_COUNT_STOCK &&
            hv_dram_ok(FW_HV_SLOT_WORD_VA, 4ULL) &&
            hv_rd32(FW_HV_SLOT_WORD_VA) == FW_HV_SLOT_OPEN) {
            regs[1] = FW_HV_COUNT_OPEN;
        }

        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t cfg = regs[0];

    /*
     * Observe the resolved crop even when stock already holds the pool.
     * A valid FX configuration can clear an earlier DX block.
     */
    hv_refresh_dx_blocked(st, cfg);

    /*
     * A previously flagged pool makes the stock reservation a no-op.
     * Preserve the active session and its stop-path latch.
     */
    if (hv_rd8(FW_HV_FLAG_VA) != 0u) {
        goto release;
    }

    st->resv_armed[cpu] = 0u;
    st->latch = 0u;
    st->token = 0u;
    st->active_stop_latch = 0u;
    z52_mem_wmb();

    uint32_t count = (uint32_t)regs[1];
    uint32_t cfg_ok = hv_dram_ok(cfg, 0x390ULL);

    if (!z52_hv_is_eligible(st)) {
        if (st->mode == Z52_H265_OG_3840_2560 &&
            z52_feature_enabled(Z52_FEAT_OPENGATE_H265) &&
            (st->dx_blocked != 0u ||
             hv_rd32(FW_HV_IMG_AREA_VA) != FW_HV_IMG_AREA_FX ||
             hv_rd32(FW_HV_EVR_VA) != 0u ||
             hv_rd32(FW_HV_HIRES_ZOOM_VA) != 0u)) {
            hv_guard_skip(st);
        }

        goto release;
    }

    if (count != FW_HV_COUNT_STOCK || cfg_ok == 0u) {
        goto release;
    }

    uint32_t cfg_vft = hv_rd32(cfg + 0x38CULL);

    if (!hv_is_h265_vft(cfg_vft) ||
        (st->force_apply == 0u &&
         cfg_vft != hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA))) {
        hv_guard_skip(st);
        goto release;
    }

    if (hv_rd32(FW_HV_MODE_VA) != 2u) {
        goto release;
    }

    uint64_t tbl2 = hv_rd64(FW_HV_TABLE2_VA);

    if (!hv_dram_ok(tbl2, 0x288ULL)) {
        hv_guard_skip(st);
        goto release;
    }

    /*
     * Pool 0x49 uses separate image-plane allocations.
     * The 10-bit OpenGate luma plane is the largest required plane.
     */
    if (cfg_vft == FW_HV_VFT_H265_10BIT &&
        (hv_rd64(tbl2 + FW_HV_REC49_AT) != FW_HV_REC49_VA ||
         !hv_dram_ok(FW_HV_REC49_SLOT_WORD_VA, 4ULL) ||
         hv_rd32(FW_HV_REC49_SLOT_WORD_VA) <
             FW_HV_10BIT_LUMA_OPEN)) {
        hv_guard_skip(st);
        goto release;
    }

    if (hv_rd64(tbl2 + FW_HV_REC50_AT) != FW_HV_REC50_VA ||
        !hv_dram_ok(FW_HV_SLOT_WORD_VA, 4ULL) ||
        hv_rd32(FW_HV_SLOT_WORD_VA) != FW_HV_SLOT_STOCK) {
        hv_guard_skip(st);
        goto release;
    }

    /*
     * Publish transaction restoration information before changing the
     * shared descriptor. The lock remains held across the stock call.
     */
    st->resv_saved_slot = FW_HV_SLOT_STOCK;
    st->resv_tx_owner = cpu;
    st->resv_armed[cpu] = 1u;
    z52_mem_wmb();

    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_OPEN);
    z52_mem_wmb();

    regs[1] = FW_HV_COUNT_OPEN;
    return;

release:
    hv_resv_unlock(st);
}

void z52_hv_resv_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC ||
        __atomic_load_n(&st->resv_in_flight,
                        __ATOMIC_ACQUIRE) == 0u) {
        return;
    }

    if (hv_consume_contended(st)) {
        return;
    }

    /*
     * Do not require the current CPU to match the initiating CPU.
     * The stock reservation may return after task migration.
     */
    uint32_t owner = st->resv_tx_owner & 3u;
    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint32_t saved = st->resv_saved_slot;

    /*
     * A short-lived recovery or eligibility check may hold the lock
     * without having armed a stock reservation.
     */
    if (st->resv_armed[owner] == 0u && saved == 0u) {
        return;
    }

    hv_wr32(FW_HV_SLOT_WORD_VA,
            saved != 0u ? saved : FW_HV_SLOT_STOCK);
    z52_mem_wmb();

    st->resv_armed[owner] = 0u;
    st->resv_armed[cpu] = 0u;
    st->resv_saved_slot = 0u;

    uint32_t h = hv_rd32(FW_HV_HANDLE_VA);

    if ((regs[0] & 1ULL) != 0ULL &&
        hv_rd8(FW_HV_FLAG_VA) == 1u &&
        h != 0u &&
        hv_node_ok(h)) {
        st->token = h;
        z52_mem_wmb();

        st->latch = 1u;
        st->active_stop_latch = 1u;
        st->resv_fixes++;

        /*
         * The preceding LiveView apply may have retained stock geometry.
         * Synchronize REC6, NCTG and the monitor window with the new pool.
         */
        if (st->applied_og == 0u || st->rec6_swapped == 0u) {
            hv_request_replan(st);
        }
    }

    hv_resv_unlock(st);
}

/* ---- Slot 71: Class to width and height pair ---- */

void z52_hv_pair_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    st->pair_cls[z52_rtos_cpu_id() & 3u] =
        (uint8_t)((uint32_t)regs[0] & 0xFFu);
}

void z52_hv_pair_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint32_t cls = st->pair_cls[cpu];

    st->pair_cls[cpu] = 0xFFu;

    if (cls == FW_HV_SIZE_UHD && z52_hv_session_active(st)) {
        regs[0] = (uint64_t)(uintptr_t)z52_hv_pair_3840x2560;
        st->pair_fixes++;
    }
}

/* ---- Slot 72: HEVC encoder table registration ---- */

/*
 * The caller at 0x40CC67E0 supplies a stack descriptor.
 * Validate the entire stock tuple before modifying any field.
 */
void z52_hv_reg_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t desc = regs[1];

    if (!z52_hv_session_active(st) ||
        !hv_dram_ok(desc, 0x38ULL)) {
        return;
    }

    uint16_t h = hv_rd16(desc + 0x30ULL);
    uint16_t stride = hv_rd16(desc + 0x24ULL);
    uint32_t luma = hv_rd32(desc + 0x20ULL);
    uint32_t chroma = hv_rd32(desc + 0x28ULL);

    uint32_t new_luma;
    uint32_t new_chroma;

    if (h == 0x0870u &&
        stride == 0x0F00u &&
        luma == 0x007E9000u &&
        chroma == 0x00438000u) {
        new_luma = 0x00960000u;
        new_chroma = 0x00500000u;
    } else if (h == 0x0870u &&
               stride == 0x1400u &&
               luma == 0x00A8C000u &&
               chroma == 0x00546000u) {
        new_luma = FW_HV_10BIT_LUMA_OPEN;
        new_chroma = 0x00640000u;
    } else {
        return;
    }

    hv_wr32(desc + 0x20ULL, new_luma);
    hv_wr32(desc + 0x28ULL, new_chroma);
    hv_wr16(desc + 0x30ULL, 0x0A00u);

    st->active_stop_latch = 1u;
    st->reg_fixes++;
}

/* ---- Slot 73: HEVC encoder table builder ---- */

/*
 * The caller at 0x40CC6050 supplies a stack descriptor.
 * Source and destination sizes must belong to the same bit depth.
 */
void z52_hv_bld_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t desc = regs[1];

    if (!z52_hv_session_active(st) ||
        !hv_dram_ok(desc, 0x38ULL)) {
        return;
    }

    uint32_t h = hv_rd32(desc + 0x30ULL);
    uint32_t s = hv_rd32(desc + 0x20ULL);
    uint32_t d = hv_rd32(desc + 0x28ULL);

    if (h != 0x0870u && h != 0x0880u) {
        return;
    }

    uint32_t new_s;
    uint32_t new_d;

    if (s == 0x00440000u &&
        (d == 0x007E9000u || d == 0x007F8000u)) {
        new_s = 0x00500000u;
        new_d = 0x00960000u;
    } else if (s == 0x00550000u &&
               (d == 0x00A8C000u || d == 0x00AA0000u)) {
        new_s = 0x00640000u;
        new_d = FW_HV_10BIT_LUMA_OPEN;
    } else {
        return;
    }

    hv_wr32(desc + 0x20ULL, new_s);
    hv_wr32(desc + 0x28ULL, new_d);
    hv_wr32(desc + 0x30ULL, 0x0A00u);

    st->active_stop_latch = 1u;
    st->bld_fixes++;
}

/* ---- Slot 74: Stop-path height classifier ---- */

/*
 * Existing b_cond_skip trampoline replays mov w2, wzr.
 * Keep the original hook kind and trampoline behavior.
 */
void z52_hv_stop_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t surf = regs[23];

    if (st->magic != Z52_H265_OG_MAGIC ||
        (uint32_t)regs[1] != 3u ||
        !hv_dram_ok(surf, 0x20ULL)) {
        return;
    }

    if (!z52_hv_session_active(st) &&
        st->active_stop_latch == 0u) {
        return;
    }

    if (hv_rd32(surf + 4ULL) == (uint32_t)regs[0] &&
        hv_rd16(surf + 0x12ULL) == 0x0A00u) {
        regs[1] = FW_HV_SIZE_UHD;
        st->stop_fixes++;
    }
}

/* ---- Slot 75: Readout leaf 0x4103E850 ---- */

void z52_hv_ead0_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t in = regs[0];
    uint64_t out = regs[1];

    uint32_t ok = (hv_apart(in, out) &&
                   hv_dram_ok(in, 0x0CULL) &&
                   hv_rd32(in + 8ULL) == 0u &&
                   hv_rd32(in + 4ULL) == 2u)
                      ? 1u
                      : 0u;

    st->ead0_match[cpu] = (uint8_t)ok;
    st->saved_ead0_out[cpu] = ok ? out : 0ULL;
}

void z52_hv_ead0_after(uint64_t *regs) {
    (void)regs;

    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint32_t ok = st->ead0_match[cpu];
    uint64_t out = st->saved_ead0_out[cpu];

    st->ead0_match[cpu] = 0u;
    st->saved_ead0_out[cpu] = 0ULL;

    if (ok &&
        z52_hv_session_active(st) &&
        hv_dram_ok(out, 4ULL) &&
        hv_rd16(out) == 6064u &&
        hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->readout_fixes++;
    }
}

/* ---- Slot 76: RAW-source leaf 0x4103E894 ---- */

void z52_hv_eb14_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t in = regs[0];
    uint64_t out = regs[1];

    uint32_t ok = (hv_apart(in, out) &&
                   hv_dram_ok(in, 0x08ULL) &&
                   hv_rd32(in + 4ULL) == 2u)
                      ? 1u
                      : 0u;

    st->eb14_match[cpu] = (uint8_t)ok;
    st->saved_eb14_out[cpu] = ok ? out : 0ULL;
}

void z52_hv_eb14_after(uint64_t *regs) {
    (void)regs;

    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint32_t ok = st->eb14_match[cpu];
    uint64_t out = st->saved_eb14_out[cpu];

    st->eb14_match[cpu] = 0u;
    st->saved_eb14_out[cpu] = 0ULL;

    if (ok &&
        z52_hv_session_active(st) &&
        hv_dram_ok(out, 4ULL) &&
        hv_rd16(out) == 6064u &&
        hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->readout_fixes++;
    }
}

/* ---- Slot 77: H.265 rate-row selector ---- */

void z52_hv_rate_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t key = regs[0];
    uint64_t dst = regs[1];
    uint32_t ok = 0u;

    if (hv_dram_ok(key, 16ULL) &&
        hv_dram_ok(dst, 36ULL)) {
        uint32_t k0 = hv_rd32(key);
        uint32_t k1 = hv_rd32(key + 4ULL);
        uint32_t k2 = hv_rd32(key + 8ULL);
        uint32_t k3 = hv_rd32(key + 12ULL);

        if (k0 == 1u &&
            k1 <= 1u &&
            k2 == FW_HV_SIZE_UHD &&
            k3 >= 6u &&
            k3 <= 8u) {
            ok = 1u;
        }
    }

    st->rate_match[cpu] = (uint8_t)ok;
    st->saved_rate_dst[cpu] = ok ? dst : 0ULL;
}

void z52_hv_rate_after(uint64_t *regs) {
    (void)regs;

    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint32_t ok = st->rate_match[cpu];
    uint64_t dst = st->saved_rate_dst[cpu];

    st->rate_match[cpu] = 0u;
    st->saved_rate_dst[cpu] = 0ULL;

    if (ok &&
        z52_hv_session_active(st) &&
        hv_dram_ok(dst, 36ULL) &&
        hv_rd32(dst + 8ULL) == 0x0870u) {
        hv_wr32(dst + 8ULL, 0x0A00u);
        st->rate_fixes++;
    }
}

/* ---- Shared sensor and AF hooks ---- */

static uint32_t hv_spec_is_fx6k(uint64_t spec) {
    if (!hv_dram_ok(spec, 8ULL)) {
        return 0u;
    }

    uint32_t t = hv_rd32(spec);
    uint32_t area = hv_rd32(spec + 4ULL);

    return (area == 4u && (t == 6u || t == 9u))
               ? 1u
               : 0u;
}

void z52_hv_plan_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    st->saved_plan_spec[z52_rtos_cpu_id() & 3u] =
        z52_hv_frontend_active(st) ? regs[2] : 0ULL;
}

void z52_hv_plan_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t spec = st->saved_plan_spec[cpu];

    st->saved_plan_spec[cpu] = 0ULL;

    /*
     * REC6 is shared with N-RAW. This explicit format guard applies
     * even when force_apply bypasses normal eligibility checks.
     */
    uint32_t vft = hv_rd32(FW_HV_VIDEO_FILE_TYPE_VA);

    if ((vft != FW_HV_VFT_H265_8BIT &&
         vft != FW_HV_VFT_H265_10BIT) ||
        !z52_hv_frontend_active(st) ||
        regs[0] != FW_OG_REC6_VA) {
        return;
    }

    if (hv_spec_is_fx6k(spec) || st->force_apply != 0u) {
        z52_hv_sync_rec6(st, 1u);

        if (st->foreign_table == 0u &&
            st->rec6_swapped != 0u) {
            st->sensor_fixes++;
        }
    }
}

void z52_hv_dims_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);

    if (z52_hv_frontend_active(st)) {
        st->saved_dims_spec[cpu] = regs[0];
        st->saved_dims_out[cpu] = regs[1];
    } else {
        st->saved_dims_spec[cpu] = 0ULL;
        st->saved_dims_out[cpu] = 0ULL;
    }
}

void z52_hv_dims_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t spec = st->saved_dims_spec[cpu];
    uint64_t out = st->saved_dims_out[cpu];

    st->saved_dims_spec[cpu] = 0ULL;
    st->saved_dims_out[cpu] = 0ULL;

    if ((uint32_t)regs[0] == 0u ||
        !z52_hv_frontend_active(st) ||
        !hv_dram_ok(out, 4ULL)) {
        return;
    }

    if ((hv_spec_is_fx6k(spec) || st->force_apply != 0u) &&
        hv_rd16(out) == 6064u &&
        hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->sensor_fixes++;
    }
}

void z52_hv_sens_copy_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);

    if (z52_hv_frontend_active(st)) {
        st->saved_sens_dst[cpu] = regs[0];
        st->saved_sens_src[cpu] = regs[1];
        st->saved_sens_len[cpu] = (uint32_t)regs[2];
    } else {
        st->saved_sens_dst[cpu] = 0ULL;
        st->saved_sens_src[cpu] = 0ULL;
        st->saved_sens_len[cpu] = 0u;
    }
}

void z52_hv_sens_copy_after(uint64_t *regs) {
    (void)regs;

    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t dst = st->saved_sens_dst[cpu];
    uint64_t src = st->saved_sens_src[cpu];
    uint32_t len = st->saved_sens_len[cpu];

    st->saved_sens_dst[cpu] = 0ULL;
    st->saved_sens_src[cpu] = 0ULL;
    st->saved_sens_len[cpu] = 0u;

    if (!z52_hv_frontend_active(st) ||
        dst != FW_OG_SENS_COPY2_VA ||
        len != FW_OG_SENS_COPY2_LEN ||
        src != FW_OG_REC6_VA + 0x19CULL) {
        return;
    }

    if (hv_rd16(FW_OG_SENS_COPY1_VA + 6ULL) == 6064u) {
        hv_wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4040u);
        hv_wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4040u);
        hv_wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 4040u);

        for (uint32_t i = 0u; i < 16u; i += 2u) {
            hv_wr16(FW_OG_SENS_COPY2_VA + 0x66ULL + i,
                    hv_rd16(FW_OG_BLOCK_OPEN_VA + i));
        }

        st->sensor_fixes++;
    }
}

void z52_hv_size_6k_tail(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (!z52_hv_frontend_active(st)) {
        return;
    }

    regs[20] = 4040ULL;
    regs[14] = 4ULL;
    regs[16] = 4032ULL;
    regs[2] = 2560ULL;

    uint64_t mid_h = ((uint32_t)regs[17] == 5760u)
                         ? 3840ULL
                         : 3598ULL;

    regs[1] = mid_h;
    regs[3] = mid_h;

    st->sensor_fixes++;
}

void z52_hv_cls_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    st->saved_cls_in[z52_rtos_cpu_id() & 3u] =
        z52_hv_frontend_active(st) ? regs[0] : 0ULL;
}

void z52_hv_cls_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();

    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }

    uint32_t cpu = (z52_rtos_cpu_id() & 3u);
    uint64_t in = st->saved_cls_in[cpu];

    st->saved_cls_in[cpu] = 0ULL;

    if (!z52_hv_frontend_active(st) ||
        (uint32_t)regs[0] != 9u ||
        !hv_dram_ok(in, 8ULL)) {
        return;
    }

    if (hv_rd32(in) == 5u &&
        (hv_rd32(in + 4ULL) - 3u) >= 4u) {
        regs[0] = 8ULL;
        st->sensor_fixes++;
    }
}

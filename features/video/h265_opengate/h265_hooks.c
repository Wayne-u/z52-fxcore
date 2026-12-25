#include "h265_opengate.h"

/* Pure-RO 3:2 UHD {width, height} pair returned by hv_pair for class 2 */
static const uint16_t z52_hv_pair_3840x2560[2] = {0x0F00u, 0x0A00u};

static inline uint32_t hv_apart(uint64_t in_va, uint64_t out_va) {
    return (in_va != 0ULL && out_va != 0ULL &&
            (out_va + 4ULL <= in_va || out_va >= in_va + 0x28ULL)) ? 1u : 0u;
}

static inline uint32_t hv_node_ok(uint32_t h) {
    if (((h >> 16u) & 0xFFu) != 0x50u || (h & 0xFFFFu) >= 10u) {
        return 0u;
    }
    uint64_t node = hv_rd64(FW_HV_POOL50_VA + 8ULL + 8ULL * (uint64_t)(h & 0xFFFFu));
    if (!hv_dram_ok(node, 0x20ULL) || hv_rd32(node) != h) {
        return 0u;
    }
    return (hv_rd64(node + 8ULL) == hv_rd64(FW_HV_BASE_WORD_VA) &&
            hv_rd32(node + 0x10ULL) == (FW_HV_SLOT_OPEN * FW_HV_COUNT_OPEN) &&
            hv_rd32(node + 0x18ULL) == FW_HV_SLOT_OPEN &&
            hv_rd32(node + 0x1CULL) == FW_HV_COUNT_OPEN) ? 1u : 0u;
}

/* ---- Slot 70: Pool 0x50 reservation (BL 0x40E5D6D4 -> 0x410272DC(cfg, count)) ---- */
void z52_hv_resv_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    st->resv_armed[cpu] = 0u;

    /* If Pool 0x50 flag is already set, stock is a no-op; preserve active latch. */
    if (hv_rd8(FW_HV_FLAG_VA) != 0u) {
        return;
    }

    st->latch = 0u;
    st->token = 0u;
    hv_dmb_st();

    uint64_t cfg   = regs[0];
    uint32_t count = (uint32_t)regs[1];
    if (!z52_hv_is_eligible(st)) {
        if (st->mode == Z52_H265_OG_3840_2560 && z52_feature_enabled(Z52_FEAT_OPENGATE_H265) &&
            (hv_rd32(FW_HV_IMG_AREA_VA) != FW_HV_IMG_AREA_FX ||
             hv_rd32(FW_HV_EVR_VA) != 0u ||
             hv_rd32(FW_HV_HIRES_ZOOM_VA) != 0u)) {
            st->guard_skips++;
        }
        return;
    }
    if (count != FW_HV_COUNT_STOCK || !hv_dram_ok(cfg, 0x390ULL)) {
        return;
    }
    /* Runtime DX lens auto-crop guard: movie cfg +0x08 must be FX (2). */
    if (st->force_apply == 0u && hv_rd32(cfg + 0x008ULL) != FW_HV_CFG_AREA_FX) {
        st->guard_skips++;
        return;
    }
    if (hv_rd32(FW_HV_MODE_VA) != 2u || hv_rd32(cfg + 0x38CULL) == 5u) {
        return;
    }
    uint64_t tbl2 = hv_rd64(FW_HV_TABLE2_VA);
    if (!hv_dram_ok(tbl2, 0x288ULL) ||
        hv_rd64(tbl2 + FW_HV_REC50_AT) != FW_HV_REC50_VA ||
        hv_rd32(FW_HV_SLOT_WORD_VA) != FW_HV_SLOT_STOCK) {
        return;
    }

    /* Temporarily switch Pool 0x50 record slot 0x9F3400 -> 0xBB5600 and request 4 slots. */
    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_OPEN);
    hv_dmb_st();
    regs[1] = FW_HV_COUNT_OPEN;
    st->resv_armed[cpu] = 1u;
}

void z52_hv_resv_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    if (st->resv_armed[cpu] == 0u) {
        return;
    }
    st->resv_armed[cpu] = 0u;

    /* Always restore Pool 0x50 slot word immediately. */
    hv_wr32(FW_HV_SLOT_WORD_VA, FW_HV_SLOT_STOCK);
    hv_dmb_st();

    uint32_t h = hv_rd32(FW_HV_HANDLE_VA);
    if ((regs[0] & 1ULL) != 0ULL && hv_rd8(FW_HV_FLAG_VA) == 1u && h != 0u && hv_node_ok(h)) {
        st->token = h;
        hv_dmb_st();
        st->latch = 1u;
        st->resv_fixes++;
    }
}

/* ---- Slot 71: Class -> {w, h} pair lookup (8 sites -> 0x4103A784) ---- */
void z52_hv_pair_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    st->pair_cls[hv_cpu_slot()] = (uint8_t)((uint32_t)regs[0] & 0xFFu);
}

void z52_hv_pair_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint32_t cls = st->pair_cls[cpu];
    st->pair_cls[cpu] = 0xFFu;
    if (cls == FW_HV_SIZE_UHD && z52_hv_session_active(st)) {
        regs[0] = (uint64_t)(uintptr_t)z52_hv_pair_3840x2560;
        st->pair_fixes++;
    }
}

/* ---- Slot 72: HEVC encoder table registration (BL 0x40CC67E0 -> 0x40C71CAC) ---- */
void z52_hv_reg_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t desc = regs[1];
    if (!z52_hv_session_active(st) || !hv_dram_ok(desc, 0x38ULL)) {
        return;
    }
    if (hv_rd16(desc + 0x30ULL) != 0x0870u) {
        return;
    }
    uint16_t stride = hv_rd16(desc + 0x24ULL);
    uint32_t luma   = hv_rd32(desc + 0x20ULL);
    if (stride == 0x0F00u && luma == 0x007E9000u) {
        /* 8-bit UHD: 3840 x 2160 -> 3840 x 2560 */
        hv_wr32(desc + 0x20ULL, 0x00960000u);
        hv_wr32(desc + 0x28ULL, 0x00500000u);
        hv_wr16(desc + 0x30ULL, 0x0A00u);
        st->reg_fixes++;
    } else if (stride == 0x1400u && luma == 0x00A8C000u) {
        /* 10-bit UHD: stride 0x1400 x 2160 -> 0x1400 x 2560 */
        hv_wr32(desc + 0x20ULL, 0x00C80000u);
        hv_wr32(desc + 0x28ULL, 0x00640000u);
        hv_wr16(desc + 0x30ULL, 0x0A00u);
        st->reg_fixes++;
    }
}

/* ---- Slot 73: HEVC encoder table builder (BL 0x40CC6050 -> 0x40C71CAC) ---- */
static uint32_t hv_bld_scaled_dst(uint32_t v) {
    if (v == 0x00A8C000u || v == 0x00AA0000u) {
        return 0x00C80000u;
    }
    if (v == 0x007E9000u || v == 0x007F8000u) {
        return 0x00960000u;
    }
    return 0u;
}

void z52_hv_bld_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t desc = regs[1];
    if (!z52_hv_session_active(st) || !hv_dram_ok(desc, 0x38ULL)) {
        return;
    }
    uint32_t h = hv_rd32(desc + 0x30ULL);
    uint32_t s = hv_rd32(desc + 0x20ULL);
    uint32_t d = hv_bld_scaled_dst(hv_rd32(desc + 0x28ULL));
    if ((h == 0x0870u || h == 0x0880u) && (s == 0x00440000u || s == 0x00550000u) && d != 0u) {
        hv_wr32(desc + 0x20ULL, (s == 0x00440000u) ? 0x00500000u : 0x00640000u);
        hv_wr32(desc + 0x28ULL, d);
        hv_wr32(desc + 0x30ULL, 0x0A00u);
        st->bld_fixes++;
    }
}

/* ---- Slot 74: Stop-path height classifier (b_cond_skip @ 0x40E481E0 before BL 0x40CC59B4) ---- */
/*
 * At 0x40E481E0 (`mov w2, wzr`), regs[0]=w0 ([x23+4]), regs[1]=w1 (class), regs[23]=x23 (surface).
 * Stock maps 0x870 -> 2, 0x10E0 -> 1, anything else (including 0xA00 = 2560) -> 3.
 * Rewrite w1 = 2 when surface height [x23+0x12] == 0xA00 and session is active.
 */
void z52_hv_stop_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    uint64_t surf = regs[23];
    if ((uint32_t)regs[1] != 3u || !z52_hv_session_active(st) || !hv_dram_ok(surf, 0x20ULL)) {
        return;
    }
    if (hv_rd32(surf + 4ULL) == (uint32_t)regs[0] && hv_rd16(surf + 0x12ULL) == 0x0A00u) {
        regs[1] = FW_HV_SIZE_UHD;
        st->stop_fixes++;
    }
}

/* ---- Slot 75: Readout leaf 0x4103E850 (5 BL callers; Z5 II area 2 = {6064, 3432}) ---- */
void z52_hv_ead0_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint64_t in  = regs[0];
    uint64_t out = regs[1];
    uint32_t ok = (hv_apart(in, out) && hv_dram_ok(in, 0x0CULL) &&
                   hv_rd32(in + 8ULL) == 0u && hv_rd32(in + 4ULL) == 2u) ? 1u : 0u;
    st->ead0_match[cpu]     = (uint8_t)ok;
    st->saved_ead0_out[cpu] = ok ? out : 0ULL;
}

void z52_hv_ead0_after(uint64_t *regs) {
    (void)regs;
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint32_t ok  = st->ead0_match[cpu];
    uint64_t out = st->saved_ead0_out[cpu];
    st->ead0_match[cpu]     = 0u;
    st->saved_ead0_out[cpu] = 0ULL;
    if (ok && z52_hv_session_active(st) && hv_dram_ok(out, 4ULL) &&
        hv_rd16(out) == 6064u && hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->readout_fixes++;
    }
}

/* ---- Slot 76: RAW-source leaf 0x4103E894 (2 BL callers; Z5 II area 2 = {6064, 3432}) ---- */
void z52_hv_eb14_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint64_t in  = regs[0];
    uint64_t out = regs[1];
    uint32_t ok = (hv_apart(in, out) && hv_dram_ok(in, 0x08ULL) &&
                   hv_rd32(in + 4ULL) == 2u) ? 1u : 0u;
    st->eb14_match[cpu]     = (uint8_t)ok;
    st->saved_eb14_out[cpu] = ok ? out : 0ULL;
}

void z52_hv_eb14_after(uint64_t *regs) {
    (void)regs;
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint32_t ok  = st->eb14_match[cpu];
    uint64_t out = st->saved_eb14_out[cpu];
    st->eb14_match[cpu]     = 0u;
    st->saved_eb14_out[cpu] = 0ULL;
    if (ok && z52_hv_session_active(st) && hv_dram_ok(out, 4ULL) &&
        hv_rd16(out) == 6064u && hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->readout_fixes++;
    }
}

/* ---- Slot 77: H.265 rate-row selector (4 sites -> 0x402FCEAC(key, dst)) ---- */
void z52_hv_rate_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint64_t key = regs[0];
    uint64_t dst = regs[1];
    uint32_t ok = 0u;
    if (hv_dram_ok(key, 16ULL) && hv_dram_ok(dst, 36ULL)) {
        uint32_t k0 = hv_rd32(key + 0ULL);  /* 1 = HEVC */
        uint32_t k1 = hv_rd32(key + 4ULL);  /* 0 = 8-bit, 1 = 10-bit */
        uint32_t k2 = hv_rd32(key + 8ULL);  /* 2 = UHD */
        uint32_t k3 = hv_rd32(key + 12ULL); /* 6..8 = 30/25/24p */
        if (k0 == 1u && k1 <= 1u && k2 == FW_HV_SIZE_UHD && k3 >= 6u && k3 <= 8u) {
            ok = 1u;
        }
    }
    st->rate_match[cpu]     = (uint8_t)ok;
    st->saved_rate_dst[cpu] = ok ? dst : 0ULL;
}

void z52_hv_rate_after(uint64_t *regs) {
    (void)regs;
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint32_t ok  = st->rate_match[cpu];
    uint64_t dst = st->saved_rate_dst[cpu];
    st->rate_match[cpu]     = 0u;
    st->saved_rate_dst[cpu] = 0ULL;
    if (ok && z52_hv_session_active(st) && hv_dram_ok(dst, 36ULL) &&
        hv_rd32(dst + 8ULL) == 0x0870u) {
        hv_wr32(dst + 8ULL, 0x0A00u);
        st->rate_fixes++;
    }
}

/* ---- Shared Sensor / AF 3:2 Hooks (active ONLY in Movie H.265 3:2, zero N-RAW conflict) ---- */
static uint32_t hv_spec_is_fx6k(uint64_t spec) {
    if (!hv_dram_ok(spec, 8ULL)) {
        return 0u;
    }
    uint32_t t    = hv_rd32(spec + 0ULL);
    uint32_t area = hv_rd32(spec + 4ULL);
    return (area == 4u && (t == 6u || t == 9u)) ? 1u : 0u;
}

void z52_hv_plan_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    st->saved_plan_spec[hv_cpu_slot()] = z52_hv_is_eligible(st) ? regs[2] : 0ULL;
}

void z52_hv_plan_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = hv_cpu_slot();
    uint64_t spec = st->saved_plan_spec[cpu];
    st->saved_plan_spec[cpu] = 0ULL;
    if (!z52_hv_is_eligible(st) || regs[0] != FW_OG_REC6_VA) {
        return;
    }
    if (hv_spec_is_fx6k(spec) || st->force_apply != 0u) {
        z52_hv_sync_rec6(st, 1u);
        st->sensor_fixes++;
    }
}

void z52_hv_dims_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    if (z52_hv_is_eligible(st)) {
        st->saved_dims_spec[cpu] = regs[0];
        st->saved_dims_out[cpu]  = regs[1];
    } else {
        st->saved_dims_spec[cpu] = 0ULL;
        st->saved_dims_out[cpu]  = 0ULL;
    }
}

void z52_hv_dims_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = hv_cpu_slot();
    uint64_t spec = st->saved_dims_spec[cpu];
    uint64_t out  = st->saved_dims_out[cpu];
    st->saved_dims_spec[cpu] = 0ULL;
    st->saved_dims_out[cpu]  = 0ULL;
    if ((uint32_t)regs[0] == 0u || !z52_hv_is_eligible(st) || !hv_dram_ok(out, 4ULL)) {
        return;
    }
    if ((hv_spec_is_fx6k(spec) || st->force_apply != 0u) &&
        hv_rd16(out) == 6064u && hv_rd16(out + 2ULL) == 3432u) {
        hv_wr16(out + 2ULL, 4040u);
        st->sensor_fixes++;
    }
}

void z52_hv_sens_copy_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    if (z52_hv_is_eligible(st)) {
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
    uint32_t cpu = hv_cpu_slot();
    uint64_t dst = st->saved_sens_dst[cpu];
    uint64_t src = st->saved_sens_src[cpu];
    uint32_t len = st->saved_sens_len[cpu];
    st->saved_sens_dst[cpu] = 0ULL;
    st->saved_sens_src[cpu] = 0ULL;
    st->saved_sens_len[cpu] = 0u;
    if (!z52_hv_is_eligible(st) || dst != FW_OG_SENS_COPY2_VA ||
        len != FW_OG_SENS_COPY2_LEN || src != FW_OG_REC6_VA + 0x19CULL) {
        return;
    }
    if (hv_rd16(FW_OG_SENS_COPY1_VA + 6ULL) == 6064u) {
        hv_wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4040u);
        hv_wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4040u);
        hv_wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 4040u);
        for (uint32_t i = 0u; i < 16u; i += 2u) {
            hv_wr16(FW_OG_SENS_COPY2_VA + 0x66ULL + i, hv_rd16(FW_OG_BLOCK_OPEN_VA + i));
        }
        st->sensor_fixes++;
    }
}

void z52_hv_size_6k_tail(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (!z52_hv_is_eligible(st)) {
        return;
    }
    regs[20] = 4040ULL; /* readout rows: 3432 -> 4040 */
    regs[14] = 4ULL;    /* top offset:   14 -> 4 */
    regs[16] = 4032ULL; /* active rows:  3402 -> 4032 */
    regs[2]  = 2560ULL; /* 3:2 output height: 2160 -> 2560 (3840x2560) */
    uint64_t mid_h = ((uint32_t)regs[17] == 5760u) ? 3840ULL : 3598ULL;
    regs[1]  = mid_h;
    regs[3]  = mid_h;
    st->sensor_fixes++;
}

void z52_hv_cls_before(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    st->saved_cls_in[hv_cpu_slot()] = z52_hv_is_eligible(st) ? regs[0] : 0ULL;
}

void z52_hv_cls_after(uint64_t *regs) {
    volatile z52_h265_og_state_t *st = z52_h265_og_state();
    if (st->magic != Z52_H265_OG_MAGIC) {
        return;
    }
    uint32_t cpu = hv_cpu_slot();
    uint64_t in  = st->saved_cls_in[cpu];
    st->saved_cls_in[cpu] = 0ULL;
    if (!z52_hv_is_eligible(st) || (uint32_t)regs[0] != 9u || !hv_dram_ok(in, 8ULL)) {
        return;
    }
    if (hv_rd32(in + 0ULL) == 5u && (hv_rd32(in + 4ULL) - 3u) >= 4u) {
        regs[0] = 8ULL;
        st->sensor_fixes++;
    }
}

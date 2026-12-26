#include "z52_isp_mipu_internal.h"

/*
 * EXPEED 7 Still Capture (MIPU Main @ 0x15100000) Stage 1 & Stage 2 Composition
 * (Pure-RO, ZERO writable .data/.bss; split from runtime/drivers/z52_isp_mipu.c).
 */

static inline int mipu_still_env_ok(volatile const z52_isp_mipu_ram_t *st, uint32_t path_bit) {
    if (!mipu_is_active_now(st)) {
        return 0;
    }
    if ((st->still_enable & path_bit) == 0u) {
        return 0;
    }
    /* Never grade Playback / Retouch in-camera develop (disp_state == 2 or 3) */
    if (z52_cam_is_menu_or_pb()) {
        return 0;
    }
    return 1;
}

static void mipu_apply_still_s1(uint64_t out_s1, uint32_t path_bit) {
    if (!mipu_ptr_valid(out_s1, FW_MIPU_S1_MIN_BYTES)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);
    if (!mipu_still_env_ok(st, path_bit) || !mipu_grade_allowed(st, 1)) {
        return;
    }
    if ((st->still_enable & Z52_MIPU_STILL_EN_M1) == 0u) {
        return;
    }
    z52_isp_mipu_compose_m1_cmat(st, out_s1, FW_MIPU_S1_PRIMARY_COL_OFF);
    st->still_s1_apply_count++;
}

static void mipu_apply_still_s2(uint64_t out_s2, uint32_t path_bit, int force_bypass) {
    if (!mipu_ptr_valid(out_s2, FW_MIPU_S2_STILL_MIN_BYTES)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);

    volatile z52_mipu_pipe_snap_t *pipe = &st->still_pipe;
    uint64_t s2_col = out_s2 + (uint64_t)FW_MIPU_S2_STILL_COL_OFF;
    volatile uint8_t *s2_flg = (volatile uint8_t *)(uintptr_t)(out_s2 + (uint64_t)FW_MIPU_S2_STILL_FLG_OFF);

    int fw_wrote_rgb65 = (s2_flg[FW_MIPU_FLG_RGB65_R] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_G] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_B] != 0u) ? 1 : 0;
    int fw_wrote_cpxs  = (s2_flg[FW_MIPU_FLG_CPXS_A] != 0u ||
                          s2_flg[FW_MIPU_FLG_CPXS_D] != 0u) ? 1 : 0;
    st->still_last_flags = ((uint32_t)fw_wrote_rgb65) | ((uint32_t)fw_wrote_cpxs << 1);

    /* 1. Snapshot Nikon's stock Still RGB65 & CPXS whenever stock firmware writes them */
    if (fw_wrote_rgb65) {
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile const uint16_t *src =
                (volatile const uint16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                pipe->stock_rgb65[ch][k] = src[k];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_RGB65;
    }
    if (fw_wrote_cpxs) {
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            volatile const int16_t *src =
                (volatile const int16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_cpxs_col_offs[r]);
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                pipe->stock_cpxs[r][s] = src[s];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_CPXS;
    }

    uint32_t mask = st->still_enable;
    int en_rgb65 = ((mask & Z52_MIPU_STILL_EN_RGB65) != 0u) ? 1 : 0;
    int en_cpxs  = ((mask & Z52_MIPU_STILL_EN_CPXS) != 0u) ? 1 : 0;
    int active   = (!force_bypass) && mipu_still_env_ok(st, path_bit) &&
                   mipu_grade_allowed(st, 1) && (en_rgb65 || en_cpxs);
    uint32_t cur_gen = st->grade_gen;

    /* 2. Inactive or bypassed -> restore stock tables once if MIPU SRAM held custom grade */
    if (!active) {
        if (force_bypass) {
            st->still_bypass_count++;
        }
        if (pipe->was_applied != 0u) {
            if (!fw_wrote_rgb65) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
                for (uint32_t ch = 0u; ch < 3u; ch++) {
                    volatile uint16_t *dst =
                        (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_rgb65_col_offs[ch]);
                    for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                        uint16_t id_v = (k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6);
                        dst[k] = have_snap ? pipe->stock_rgb65[ch][k] : id_v;
                    }
                    s2_flg[z52_isp_mipu_rgb65_flg_idx[ch]] = 1u;
                }
            }
            if (!fw_wrote_cpxs) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
                for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
                    volatile int16_t *dst =
                        (volatile int16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_cpxs_col_offs[r]);
                    int16_t id_v = (r == 0u || r == 3u) ? 256 : 0;
                    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                        dst[s] = have_snap ? pipe->stock_cpxs[r][s] : id_v;
                    }
                    s2_flg[z52_isp_mipu_cpxs_flg_idx[r]] = 1u;
                }
            }
            pipe->was_applied = 0u;
            st->still_restore_count++;
        }
        return;
    }

    /* 3. Active -> restore any individually disabled stage, and upload enabled stages */
    int need_upload = (fw_wrote_rgb65 || fw_wrote_cpxs ||
                       pipe->was_applied == 0u || pipe->applied_gen != cur_gen) ? 1 : 0;
    if (!need_upload) {
        return;
    }

    if (!en_rgb65 && pipe->was_applied != 0u && !fw_wrote_rgb65) {
        int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile uint16_t *dst =
                (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                uint16_t id_v = (k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6);
                dst[k] = have_snap ? pipe->stock_rgb65[ch][k] : id_v;
            }
            s2_flg[z52_isp_mipu_rgb65_flg_idx[ch]] = 1u;
        }
    }
    if (!en_cpxs && pipe->was_applied != 0u && !fw_wrote_cpxs) {
        int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            volatile int16_t *dst =
                (volatile int16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_cpxs_col_offs[r]);
            int16_t id_v = (r == 0u || r == 3u) ? 256 : 0;
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                dst[s] = have_snap ? pipe->stock_cpxs[r][s] : id_v;
            }
            s2_flg[z52_isp_mipu_cpxs_flg_idx[r]] = 1u;
        }
    }

    /* 3a. Compose RGB65 if enabled */
    if (en_rgb65) {
        int have_rgb_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile uint16_t *dst =
                (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)z52_isp_mipu_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                uint16_t base_v = have_rgb_snap
                    ? pipe->stock_rgb65[ch][k]
                    : ((k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6));
                dst[k] = eval_rgb65_u12(st->grade.rgb65[ch], base_v);
            }
            s2_flg[z52_isp_mipu_rgb65_flg_idx[ch]] = 1u;
        }
    }

    /* 3b. Compose 32-sector CPXS HSL if enabled */
    if (en_cpxs) {
        int is_mono = ((st->grade.flags & Z52_MIPU_GRADE_MONO) != 0u);
        int have_cpxs_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
        volatile int16_t *d0 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_A_OFF);
        volatile int16_t *d1 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_B_OFF);
        volatile int16_t *d2 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_C_OFF);
        volatile int16_t *d3 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_D_OFF);
        volatile int16_t *d4 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_E_OFF);
        volatile int16_t *d5 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_F_OFF);

        for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
            if (is_mono) {
                d0[s] = 256; d1[s] = 0; d2[s] = 0; d3[s] = 256; d4[s] = 0; d5[s] = 0;
                continue;
            }
            int32_t sa = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[0][s] : 256;
            int32_t sb = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[1][s] : 0;
            int32_t sc = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[2][s] : 0;
            int32_t sd = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[3][s] : 256;
            int32_t se = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[4][s] : 0;
            int32_t sf = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[5][s] : 0;

            int32_t la = (int32_t)st->grade.cpxs[0][s];
            int32_t lb = (int32_t)st->grade.cpxs[1][s];
            int32_t lc = (int32_t)st->grade.cpxs[2][s];
            int32_t ld = (int32_t)st->grade.cpxs[3][s];
            int32_t le = (int32_t)st->grade.cpxs[4][s];
            int32_t lf = (int32_t)st->grade.cpxs[5][s];

            int32_t oa = (la * sa + lb * sc);
            int32_t ob = (la * sb + lb * sd);
            int32_t oc = (lc * sa + ld * sc);
            int32_t od = (lc * sb + ld * sd);
            int32_t oe = (le * sa + lf * sc);
            int32_t of = (le * sb + lf * sd);

            oa = (oa >= 0) ? ((oa + 128) >> 8) : -((-oa + 128) >> 8);
            ob = (ob >= 0) ? ((ob + 128) >> 8) : -((-ob + 128) >> 8);
            oc = (oc >= 0) ? ((oc + 128) >> 8) : -((-oc + 128) >> 8);
            od = (od >= 0) ? ((od + 128) >> 8) : -((-od + 128) >> 8);
            oe = se + ((oe >= 0) ? ((oe + 128) >> 8) : -((-oe + 128) >> 8));
            of = sf + ((of >= 0) ? ((of + 128) >> 8) : -((-of + 128) >> 8));

            d0[s] = (int16_t)clamp_i32(oa, -1024, 1024);
            d1[s] = (int16_t)clamp_i32(ob, -1024, 1024);
            d2[s] = (int16_t)clamp_i32(oc, -1024, 1024);
            d3[s] = (int16_t)clamp_i32(od, -1024, 1024);
            d4[s] = (int16_t)clamp_i32(oe, -512,  512);
            d5[s] = (int16_t)clamp_i32(of, -512,  512);
        }
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            s2_flg[z52_isp_mipu_cpxs_flg_idx[r]] = 1u;
        }
    }

    pipe->was_applied = 1u;
    pipe->applied_gen = cur_gen;
    st->still_s2_apply_count++;
}

/* ---- Still Capture HookSpec Callbacks ---- */

void z52_isp_mipu_still_fe_s1_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);
    st->still_fe_s1_hits++;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
}

void z52_isp_mipu_still_fe_s1_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_still_s1(regs[6], Z52_MIPU_STILL_EN_FE);
    }
}

void z52_isp_mipu_still_fe_s2_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);
    st->still_fe_s2_hits++;
    if (mipu_ptr_valid(regs[1], 8ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
    }
    z52_isp_mipu_native_curve_s2_before(regs, 1, Z52_MIPU_STILL_EN_FE, 0);
}

void z52_isp_mipu_still_fe_s2_after(uint64_t *regs) {
    z52_isp_mipu_native_curve_s2_after(regs);
    if (regs[6] != 0ULL) {
        mipu_apply_still_s2(regs[6], Z52_MIPU_STILL_EN_FE, 0);
    }
}

void z52_isp_mipu_still_be_s1_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);
    st->still_be_s1_hits++;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
}

void z52_isp_mipu_still_be_s1_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_still_s1(regs[6], Z52_MIPU_STILL_EN_BE);
    }
}

void z52_isp_mipu_still_be_s2_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    z52_isp_mipu_init_if_needed(st);
    st->still_be_s2_hits++;
    if (mipu_ptr_valid(regs[1], 8ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
    }
    int is_heif = 0;
    if (mipu_ptr_valid(regs[0], 8ULL)) {
        regs[7] = *(volatile const uint64_t *)(uintptr_t)regs[0]; /* Backend frame R */
        if (regs[7] != 0ULL && mipu_ptr_valid(regs[7], FW_MIPU_STILL_R_META_OFF + 8ULL)) {
            uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(regs[7] + FW_MIPU_STILL_R_META_OFF);
            if (mipu_ptr_valid(meta_m, FW_MIPU_STILL_M_HEIF_OFF + 4ULL)) {
                uint32_t heif = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_HEIF_OFF);
                if (heif != 0u) {
                    is_heif = 1;
                }
            }
        }
    }
    z52_isp_mipu_native_curve_s2_before(regs, 1, Z52_MIPU_STILL_EN_BE, is_heif);
}

void z52_isp_mipu_still_be_s2_after(uint64_t *regs) {
    z52_isp_mipu_native_curve_s2_after(regs);
    if (regs[6] == 0ULL) {
        return;
    }
    int force_bypass = 0;
    if (regs[7] != 0ULL && mipu_ptr_valid(regs[7], FW_MIPU_STILL_R_META_OFF + 8ULL)) {
        uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(regs[7] + FW_MIPU_STILL_R_META_OFF);
        if (mipu_ptr_valid(meta_m, FW_MIPU_STILL_M_HEIF_OFF + 4ULL)) {
            uint32_t cat  = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_CAT_OFF);
            uint32_t heif = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_HEIF_OFF);
            volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
            st->still_last_cat  = cat;
            st->still_last_heif = heif;
            if (heif != 0u) {
                force_bypass = 1;
            }
        }
    }
    mipu_apply_still_s2(regs[6], Z52_MIPU_STILL_EN_BE, force_bypass);
}

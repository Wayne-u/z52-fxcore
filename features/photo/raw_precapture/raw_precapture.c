#include "raw_precapture.h"
#include "z52_hud.h"
#include "z52_loader_api.h"

#ifdef Z52_STILL_HOST_TEST
static inline z52_raw_precap_state_t *rp_state(void) {
    return z52_raw_precap_host_state();
}
#else
#  ifndef Z52_RAM_RAW_PRECAPTURE_VA
#    error "Z52_RAM_RAW_PRECAPTURE_VA must be provided by generated z52_ram_slots.h"
#  endif
static inline z52_raw_precap_state_t *rp_state(void) {
    return (z52_raw_precap_state_t *)(uintptr_t)Z52_RAM_RAW_PRECAPTURE_VA;
}
#endif

static inline void rp_dmb_st(void) {
#if defined(__aarch64__)
    __asm__ volatile("dmb ishst" ::: "memory");
#endif
}

static inline uint32_t rp_rd32(uint64_t base, uint32_t off) {
    return *(const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

static inline uint64_t rp_rd64(uint64_t base, uint32_t off) {
    return *(const uint64_t *)(uintptr_t)(base + (uint64_t)off);
}

static inline uint8_t rp_rd8(uint64_t base, uint32_t off) {
    return *(const uint8_t *)(uintptr_t)(base + (uint64_t)off);
}

static inline void rp_wr64(uint64_t base, uint32_t off, uint64_t v) {
    *(volatile uint64_t *)(uintptr_t)(base + (uint64_t)off) = v;
}

static void rp_zero_words(uint32_t *dst, uint32_t count) {
    for (uint32_t i = 0u; i < count; i++) {
        dst[i] = 0u;
    }
}

static z52_raw_precap_state_t *rp_init_if_needed(void) {
    z52_raw_precap_state_t *st = rp_state();
    if (st->magic == Z52_RAW_PRECAP_MAGIC && st->version == Z52_RAW_PRECAP_VERSION) {
        return st;
    }
    rp_zero_words((uint32_t *)st, (uint32_t)(sizeof(*st) / sizeof(uint32_t)));
    st->version     = Z52_RAW_PRECAP_VERSION;
    st->min_free_35 = Z52_RP_DEFAULT_MIN_FREE_35;
    st->min_free_3f = Z52_RP_DEFAULT_MIN_FREE_3F;
    st->min_free_3e = Z52_RP_DEFAULT_MIN_FREE_3E;
    st->min_free_29 = Z52_RP_DEFAULT_MIN_FREE_29;
    st->diag.warm_init_count = 1u;
    rp_dmb_st();
    st->magic = Z52_RAW_PRECAP_MAGIC;
    return st;
}

static void rp_log(z52_raw_precap_state_t *st, uint16_t evt, uint16_t detail, uint32_t bgen, uint32_t aux) {
    uint32_t seq = ++st->log_seq;
    if (seq > Z52_RAW_PRECAP_LOG_CAP) {
        st->diag.dropped_logs++;
    }
    uint32_t idx = st->log_head & (Z52_RAW_PRECAP_LOG_CAP - 1u);
    st->log_head = (idx + 1u) & (Z52_RAW_PRECAP_LOG_CAP - 1u);
    st->log[idx].seq       = seq;
    st->log[idx].event     = evt;
    st->log[idx].detail    = detail;
    st->log[idx].batch_gen = bgen;
    st->log[idx].aux       = aux;
}

static void rp_record_first_err(z52_raw_precap_state_t *st, uint32_t err, uint32_t bgen, uint32_t fseq) {
    if (st->diag.first_error == Z52_RP_ERR_NONE) {
        st->diag.first_error       = err;
        st->diag.first_error_batch = bgen;
        st->diag.first_error_seq   = fseq;
    }
}

static z52_rp_frame_t *rp_alloc_slot(z52_raw_precap_state_t *st) {
    for (uint32_t i = 0u; i < Z52_RAW_PRECAP_MAX_SLOTS; i++) {
        if (st->frames[i].in_use == 0u) {
            rp_zero_words((uint32_t *)&st->frames[i], (uint32_t)(sizeof(z52_rp_frame_t) / sizeof(uint32_t)));
            st->frames[i].in_use    = 1u;
            st->frames[i].g1_raw_id = Z52_STILL_FILE_ID_INVALID;
            st->frames[i].g1_backup_raw_id = Z52_STILL_FILE_ID_INVALID;
            st->frames[i].g1_jpg_id = Z52_STILL_FILE_ID_INVALID;
            st->diag.active_count++;
            if (st->diag.active_count > st->diag.peak_active) {
                st->diag.peak_active = st->diag.active_count;
            }
            return &st->frames[i];
        }
    }
    return (z52_rp_frame_t *)0;
}

static void rp_reclaim_slot(z52_raw_precap_state_t *st, z52_rp_frame_t *rec) {
    if (!rec || rec->in_use == 0u) {
        return;
    }
    if (st->diag.active_count > 0u) {
        st->diag.active_count--;
    }
    rp_zero_words((uint32_t *)rec, (uint32_t)(sizeof(z52_rp_frame_t) / sizeof(uint32_t)));
}

static z52_rp_frame_t *rp_find_by_m(z52_raw_precap_state_t *st, uint64_t m_ptr, uint8_t dec) {
    for (uint32_t i = 0u; i < Z52_RAW_PRECAP_MAX_SLOTS; i++) {
        z52_rp_frame_t *f = &st->frames[i];
        if (f->in_use && f->m_ptr == m_ptr && f->decision == dec) {
            return f;
        }
    }
    return (z52_rp_frame_t *)0;
}

static z52_rp_frame_t *rp_find_by_r_e(z52_raw_precap_state_t *st, uint64_t r_ptr, uint64_t e_ptr) {
    for (uint32_t i = 0u; i < Z52_RAW_PRECAP_MAX_SLOTS; i++) {
        z52_rp_frame_t *f = &st->frames[i];
        if (f->in_use && f->r_ptr == r_ptr && f->e_ptr == e_ptr) {
            return f;
        }
    }
    return (z52_rp_frame_t *)0;
}

static uint32_t rp_slot_index(const z52_raw_precap_state_t *st, const z52_rp_frame_t *rec) {
    return (uint32_t)(rec - st->frames);
}

/* Single-owner release of E when PATCH_OWNED and all readers have exited. */
static void rp_release_e_if_done(z52_raw_precap_state_t *st, z52_rp_frame_t *rec) {
    if (!rec || !rec->in_use) {
        return;
    }
    if (rec->e_owner != Z52_RP_OWNER_PATCH_OWNED || rec->reader_mask != 0u) {
        return;
    }
    uint64_t e_ptr = rec->e_ptr;
    uint64_t r_ptr = rec->r_ptr;
    uint8_t  dtor  = rec->dtor_seen;
    uint32_t bgen  = rec->batch_gen;
    uint32_t fseq  = rec->frame_seq;

    rec->e_owner = Z52_RP_OWNER_FREEING;
    /* Clear [R+0x6C0] only when R is guaranteed alive (early dtor already cleared it). */
    if (dtor == 0u && r_ptr != 0ULL) {
        rp_wr64(r_ptr, FW_R_OFF_HE_STRIP_E, 0ULL);
    }
    /* Detach before the allocator can wake another user of this strip. */
    (void)z52_still_free_he_strip((void *)(uintptr_t)e_ptr);
    if (dtor != 0u) {
        st->diag.deferred_frees++;
    }
    rec->e_owner = Z52_RP_OWNER_FREED;
    rp_log(st, Z52_RP_EVT_FREE_E, (uint16_t)dtor, bgen, fseq);
    rp_reclaim_slot(st, rec);
}

static int rp_ui_hsfc_active(void);

void z52_raw_precap_tick(void) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (rp_ui_hsfc_active()) {
        uint32_t desired = z52_hud_map_normal_qual_prop(z52_still_read_normal_quality_pref());
        (void)z52_hud_sync_prop_u32(FW_PROP_ID_LV_HUD_QUAL, desired);
        st->hud_qual_overridden = 1u;
    } else if (st->hud_qual_overridden != 0u) {
        st->hud_qual_overridden = 0u;
        uint32_t stock_val = z52_hud_map_eff_qual_prop(
            fw_prop_get_u32(FW_PROP_ID_EFF_QUAL),
            fw_prop_get_u32(FW_PROP_ID_EFF_JPG_QUAL));
        (void)z52_hud_sync_prop_u32(FW_PROP_ID_LV_HUD_QUAL, stock_val);
    }
}

/* ---- Slot 35: fe_be_handoff (0x40F431B8 -> 0x41031CB8, before + after) ---- */

void z52_raw_precap_handoff_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    st->handoff_m_ptr  = regs[1];
    st->handoff_active = 1u;
}

void z52_raw_precap_handoff_after(uint64_t *regs) {
    (void)regs;
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (st->handoff_active == 0u) {
        return;
    }
    uint64_t m_ptr = st->handoff_m_ptr;
    st->handoff_active = 0u;
    if (m_ptr == 0ULL) {
        return;
    }

    /* Full R1 9-condition admission check */
    if (!z52_feature_enabled(Z52_FEAT_RAW_PRECAP)) {
        st->diag.rej_gate++;
        st->diag.rejected_total++;
        return;
    }
    uint32_t cat      = rp_rd32(m_ptr, FW_M_OFF_CAT);
    uint32_t hsfc_on  = rp_rd32(m_ptr, FW_M_OFF_HSFC_ACTIVE);
    uint32_t speed    = rp_rd32(m_ptr, FW_M_OFF_HSFC_SPEED);
    uint8_t  skip_f   = rp_rd8(m_ptr, FW_M_OFF_SKIP_FILE);
    uint32_t mov_rec  = z52_still_read_movie_rec_state();

    /* Admit both HSFC+ C15/C30 pre-release capture (d3 > 0) and normal burst (d3 == 0). */
    if (cat != FW_STILL_CAT_HSFC || hsfc_on != 1u ||
        (speed != FW_HSFC_SPEED_C15 && speed != FW_HSFC_SPEED_C30) ||
        skip_f != 0u || mov_rec >= 2u) {
        st->diag.rej_mode++;
        st->diag.rejected_total++;
        return;
    }

    uint32_t img_area = rp_rd32(m_ptr, FW_M_OFF_Q_BASE + FW_Q_OFF_IMG_AREA);
    uint32_t aspect   = rp_rd32(m_ptr, FW_M_OFF_ASPECT);
    if (img_area != FW_IMG_AREA_FX || aspect != 0u) {
        st->diag.rej_area++;
        st->diag.rejected_total++;
        return;
    }

    uint32_t heif = rp_rd32(m_ptr, FW_M_OFF_HEIF_FLAG);
    if (heif != 0u) {
        st->diag.rej_sdr++;
        st->diag.rejected_total++;
        return;
    }

    uint32_t route = rp_rd32(m_ptr, FW_M_OFF_GROUP_ROUTE);
    if (route != 0u) {
        st->diag.rej_route++;
        st->diag.rejected_total++;
        return;
    }

    /* Native 0x06000502 quality preference linkage (Fine/Normal/Basic RAW+JPEG all have pref==0) */
    uint32_t qual_pref = z52_still_read_normal_quality_pref();
    uint8_t  target_mode;
    if (qual_pref == FW_STILL_MODE_RAW_JPG) {
        target_mode = (uint8_t)FW_STILL_MODE_RAW_JPG;
    } else if (qual_pref == FW_STILL_MODE_RAW) {
        target_mode = (uint8_t)FW_STILL_MODE_RAW;
    } else {
        st->diag.rej_pref_jpg++;
        st->diag.rejected_total++;
        return;
    }

    z52_rp_frame_t *rec = rp_find_by_m(st, m_ptr, Z52_RP_DEC_CANDIDATE);
    if (!rec) {
        rec = rp_alloc_slot(st);
        if (!rec) {
            st->diag.rej_table_full++;
            st->diag.rejected_total++;
            rp_record_first_err(st, Z52_RP_ERR_TABLE_FULL, st->batch_gen, 0u);
            rp_log(st, Z52_RP_EVT_REJECT, (uint16_t)Z52_RP_ERR_TABLE_FULL, st->batch_gen, 0u);
            return;
        }
    }
    rec->m_ptr       = m_ptr;
    rec->decision    = Z52_RP_DEC_CANDIDATE;
    rec->target_mode = target_mode;
    rec->e_owner     = Z52_RP_OWNER_STOCK;

    if (st->observe_only == 0u) {
        if (z52_still_fix_cat3_metadata((void *)(uintptr_t)m_ptr,
                                        (const void *)(uintptr_t)(m_ptr + FW_M_OFF_Q_BASE))) {
            rec->flags |= Z52_RP_FLAG_META_FIXED;
        }
    }
    st->diag.admitted++;
    rp_log(st, st->observe_only ? Z52_RP_EVT_OBSERVE : Z52_RP_EVT_ADMIT,
           (uint16_t)target_mode, st->batch_gen, speed);
}

/* ---- Slot 36: precap_submit (0x40F436CC / 0x40F43774 -> 0x40F663B0, before) ---- */

void z52_raw_precap_submit_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint64_t r_ptr = regs[0];
    if (r_ptr == 0ULL) {
        return;
    }
    uint64_t m_ptr = rp_rd64(r_ptr, FW_R_OFF_META_M);
    uint64_t e_ptr = rp_rd64(r_ptr, FW_R_OFF_HE_STRIP_E);
    if (m_ptr == 0ULL) {
        return;
    }

    z52_rp_frame_t *rec = rp_find_by_m(st, m_ptr, Z52_RP_DEC_CANDIDATE);
    if (!rec) {
        return;
    }

    uint32_t frame_seq = rp_rd32(m_ptr, FW_M_OFF_FRAME_SEQ);
    uint8_t  is_old    = rp_rd8(m_ptr, Z52_M_OFF_OLD_PRECAP);
    if (st->batch_gen == 0u || (frame_seq > 0u && frame_seq <= st->last_submit_seq)) {
        st->batch_gen++;
        st->batch_active = 1u;
        st->batch_mode   = rec->target_mode;
        st->batch_speed  = rp_rd32(m_ptr, FW_M_OFF_HSFC_SPEED);
    }
    if (frame_seq > 0u) {
        st->last_submit_seq = frame_seq;
    }

    z52_he_strip_view_t view;
    if (!z52_still_validate_he_strip((const void *)(uintptr_t)e_ptr, FW_STILL_REQ_HE_PRECAP, &view)) {
        st->diag.rej_invalid_strip++;
        st->diag.rejected_total++;
        rp_record_first_err(st, Z52_RP_ERR_INVALID_STRIP, st->batch_gen, frame_seq);
        rp_log(st, Z52_RP_EVT_REJECT, (uint16_t)Z52_RP_ERR_INVALID_STRIP, st->batch_gen, frame_seq);
        rp_reclaim_slot(st, rec);
        return;
    }

    uint32_t bit_code = st->bit_code_override;
    if (bit_code != Z52_STILL_BIT_CODE_12 && bit_code != Z52_STILL_BIT_CODE_14) {
        bit_code = (view.bit_code == Z52_STILL_BIT_CODE_12 || view.bit_code == Z52_STILL_BIT_CODE_14)
                 ? view.bit_code
                 : Z52_STILL_BIT_CODE_14;
    }
    if (!z52_still_build_raw_desc(rec->raw_desc, &view, bit_code)) {
        st->diag.rej_invalid_strip++;
        st->diag.rejected_total++;
        rp_reclaim_slot(st, rec);
        return;
    }

    rec->r_ptr        = r_ptr;
    rec->e_ptr        = e_ptr;
    rec->batch_gen    = st->batch_gen;
    rec->frame_seq    = frame_seq;
    if (is_old != 0u) {
        rec->flags |= Z52_RP_FLAG_OLD_PRECAP;
    }
    rp_log(st, Z52_RP_EVT_SUBMIT, (uint16_t)is_old, rec->batch_gen, frame_seq);
}

/* ---- Slot 32: still_reserve (0x40F66554 -> 0x40F57710, before + after) ---- */

void z52_raw_precap_reserve_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    st->reserve_active     = 0u;
    st->reserve_modified_q = 0u;

    uint64_t param  = regs[0];
    uint64_t g1_ptr = regs[1];
    if (param == 0ULL || g1_ptr < FW_R_OFF_G1_IDS) {
        return;
    }
    uint64_t m_ptr = rp_rd64(param, FW_RESERVE_PARAM_OFF_M);
    uint64_t q_ptr = rp_rd64(param, FW_RESERVE_PARAM_OFF_Q);
    uint64_t r_ptr = g1_ptr - FW_R_OFF_G1_IDS;
    if (m_ptr == 0ULL || q_ptr == 0ULL) {
        return;
    }

    z52_rp_frame_t *rec = rp_find_by_m(st, m_ptr, Z52_RP_DEC_CANDIDATE);
    if (!rec || rec->r_ptr != r_ptr || rec->e_ptr == 0ULL) {
        return;
    }

    /* Gate check blocks NEW reservations only (already-committed frames drain cleanly) */
    if (!z52_feature_enabled(Z52_FEAT_RAW_PRECAP)) {
        st->diag.rej_gate++;
        st->diag.rejected_total++;
        rp_reclaim_slot(st, rec);
        return;
    }

    z52_still_pool_status_t pools;
    z52_still_query_pools(&pools);
    st->diag.last_free_3f = pools.free_3f;
    st->diag.last_free_3e = pools.free_3e;
    st->diag.last_free_29 = pools.free_29;
    st->diag.last_free_35 = pools.free_35;

    if (pools.free_35 < st->min_free_35 || pools.free_3f < st->min_free_3f ||
        pools.free_3e < st->min_free_3e || pools.free_29 < st->min_free_29) {
        st->diag.rej_pool++;
        st->diag.rejected_total++;
        rp_record_first_err(st, Z52_RP_ERR_POOL_LOW, rec->batch_gen, rec->frame_seq);
        rp_log(st, Z52_RP_EVT_REJECT, (uint16_t)Z52_RP_ERR_POOL_LOW, rec->batch_gen, pools.free_35);
        rp_reclaim_slot(st, rec);
        return;
    }

    st->reserve_param_ptr  = param;
    st->reserve_orig_q_ptr = q_ptr;
    st->reserve_g1_ptr     = g1_ptr;
    st->reserve_slot_idx   = rp_slot_index(st, rec);
    st->reserve_active     = 1u;

    if (st->observe_only == 0u) {
        /* Copy Q into State RAM buffer with Q+0x28 overridden; M+0x294 stays 3! */
        z52_still_copy_q_override_mode(st->reserve_q_buf, (const void *)(uintptr_t)q_ptr, rec->target_mode);
        rp_wr64(param, FW_RESERVE_PARAM_OFF_Q, (uint64_t)(uintptr_t)st->reserve_q_buf);
        st->reserve_modified_q = 1u;
    }
}

void z52_raw_precap_reserve_after(uint64_t *regs) {
    (void)regs;
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (st->reserve_active == 0u) {
        return;
    }
    if (st->reserve_modified_q != 0u) {
        rp_wr64(st->reserve_param_ptr, FW_RESERVE_PARAM_OFF_Q, st->reserve_orig_q_ptr);
        st->reserve_modified_q = 0u;
    }
    uint32_t sidx = st->reserve_slot_idx;
    uint64_t g1   = st->reserve_g1_ptr;
    st->reserve_active = 0u;
    if (sidx >= Z52_RAW_PRECAP_MAX_SLOTS) {
        return;
    }
    z52_rp_frame_t *rec = &st->frames[sidx];
    if (!rec->in_use) {
        return;
    }

    if (st->observe_only != 0u) {
        rp_log(st, Z52_RP_EVT_OBSERVE, 1u, rec->batch_gen, rec->frame_seq);
        rp_reclaim_slot(st, rec);
        return;
    }

    z52_still_id_summary_t ids;
    z52_still_parse_id_group((const void *)(uintptr_t)g1, &ids);
    if (ids.group_count == 0u || ids.raw_count == 0u || ids.raw_id == Z52_STILL_FILE_ID_INVALID) {
        st->diag.partial_fail++;
        rp_record_first_err(st, Z52_RP_ERR_RESERVE_FAIL, rec->batch_gen, rec->frame_seq);
        rp_log(st, Z52_RP_EVT_RESERVE_FAIL, (uint16_t)ids.group_count, rec->batch_gen, rec->frame_seq);
        rp_reclaim_slot(st, rec);
        return;
    }
    if (rec->target_mode == FW_STILL_MODE_RAW_JPG && ids.jpg_count == 0u) {
        st->diag.partial_fail++;
        rp_record_first_err(st, Z52_RP_ERR_PARTIAL_RESERVE, rec->batch_gen, rec->frame_seq);
    }

    rec->decision    = Z52_RP_DEC_COMMITTED;
    rec->g1_raw_id   = ids.raw_id;
    rec->g1_backup_raw_id = ids.backup_raw_id;
    rec->g1_jpg_id   = ids.jpg_id;
    rec->raw_status  = Z52_RP_MEM_RESERVED;
    rec->jpg_status  = (ids.jpg_count > 0u) ? Z52_RP_MEM_RESERVED : Z52_RP_MEM_NONE;
    rec->reader_mask = (uint8_t)(Z52_RP_READER_TDEC | Z52_RP_READER_G1_AWAIT);
    if (ids.backup_raw_id != Z52_STILL_FILE_ID_INVALID) {
        rec->reader_mask |= Z52_RP_READER_BACKUP_AWAIT;
    }
    st->diag.reserved_ok++;
    rp_log(st, Z52_RP_EVT_RESERVE_OK, (uint16_t)rec->target_mode, rec->batch_gen, ids.raw_id);
}

/* ---- Slot 30: tdec_e_rel (0x40E765DC, b_cond_skip before) ---- */

void z52_raw_precap_tdec_e_rel_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (st->observe_only != 0u) {
        return;
    }
    uint64_t r_ptr = regs[23];
    if (r_ptr == 0ULL) {
        return;
    }
    uint64_t e_ptr = rp_rd64(r_ptr, FW_R_OFF_HE_STRIP_E);
    if (e_ptr == 0ULL) {
        return;
    }
    /* Note: gate revocation MUST NOT skip draining already-committed frames! */
    z52_rp_frame_t *rec = rp_find_by_r_e(st, r_ptr, e_ptr);
    if (!rec || rec->decision != Z52_RP_DEC_COMMITTED) {
        return;
    }
    rec->reader_mask = (uint8_t)(rec->reader_mask & ~Z52_RP_READER_TDEC);
    if (rec->reader_mask != 0u) {
        rec->e_owner = Z52_RP_OWNER_PATCH_OWNED;
        regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        st->diag.tdec_skips++;
        rp_log(st, Z52_RP_EVT_TDEC_SKIP, (uint16_t)rec->reader_mask, rec->batch_gen, rec->frame_seq);
    } else {
        /* No pending readers remain: allow stock TDEC release (skip = 0) and reclaim slot. */
        rec->e_owner = Z52_RP_OWNER_FREED;
        rp_reclaim_slot(st, rec);
    }
}

/* ---- Slot 33: file_prep (0x40E7EAE0 / 0x40E7F104 -> 0x406D49C4, before + after) ---- */

static z52_rp_frame_t *rp_find_committed_for_entry(
    z52_raw_precap_state_t *st, uint32_t grp, uint64_t m_ptr, uint32_t file_id, uint32_t write_mode
) {
    /* The admitted route is SD only. Both physical cards are G1. G2 is PTP. */
    if (grp != 0u || file_id == Z52_STILL_FILE_ID_INVALID) {
        return (z52_rp_frame_t *)0;
    }
    for (uint32_t i = 0u; i < Z52_RAW_PRECAP_MAX_SLOTS; i++) {
        z52_rp_frame_t *f = &st->frames[i];
        if (!f->in_use || f->decision != Z52_RP_DEC_COMMITTED || f->m_ptr != m_ptr) {
            continue;
        }
        if ((write_mode == FW_STILL_FILE_WRITE_MODE_NEF &&
             (f->g1_raw_id == file_id || f->g1_backup_raw_id == file_id)) ||
            (write_mode == 0u && f->g1_jpg_id == file_id)) {
            return f;
        }
    }
    return (z52_rp_frame_t *)0;
}

static uint8_t rp_await_bit(const z52_rp_frame_t *rec, uint32_t fid) {
    return rec->g1_raw_id == fid ? Z52_RP_READER_G1_AWAIT : Z52_RP_READER_BACKUP_AWAIT;
}

static uint8_t rp_io_bit(const z52_rp_frame_t *rec, uint32_t fid) {
    return rec->g1_raw_id == fid ? Z52_RP_READER_G1_IO : Z52_RP_READER_BACKUP_IO;
}

void z52_raw_precap_file_prep_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint32_t grp        = (uint32_t)regs[0];
    uint32_t write_mode = (uint32_t)regs[1];
    uint64_t payload    = regs[2];
    if (grp > 1u || payload < FW_FILE_ENTRY_PAYLOAD_OFF) {
        return;
    }
    st->prep_ctx[grp].active = 0u;
    if (st->observe_only != 0u) {
        return;
    }

    uint64_t entry   = payload - FW_FILE_ENTRY_PAYLOAD_OFF;
    uint32_t file_id = rp_rd32(entry, Z52_ENTRY_OFF_FILE_ID);
    uint64_t m_ptr   = rp_rd64(entry, Z52_ENTRY_OFF_META_M);
    if (m_ptr == 0ULL) {
        return;
    }

    z52_rp_frame_t *rec = rp_find_committed_for_entry(st, grp, m_ptr, file_id, write_mode);
    if (!rec) {
        return;
    }

    if (write_mode != FW_STILL_FILE_WRITE_MODE_NEF) {
        rec->jpg_status = Z52_RP_MEM_PREPARED;
        return;
    }

    uint64_t thumb_desc = rp_rd64(entry, 0x18u);
    if (thumb_desc < FW_Y_OFF_DESC_THUMB_160) {
        st->diag.prep_fail++;
        rec->raw_status = Z52_RP_MEM_FAILED;
        rp_record_first_err(st, Z52_RP_ERR_PREVIEW_NOT_READY, rec->batch_gen, rec->frame_seq);
        return;
    }
    uint64_t y_ptr = thumb_desc - FW_Y_OFF_DESC_THUMB_160;

    if ((rec->flags & Z52_RP_FLAG_META_FIXED) == 0u) {
        if (z52_still_fix_cat3_metadata((void *)(uintptr_t)m_ptr,
                                        (const void *)(uintptr_t)(m_ptr + FW_M_OFF_Q_BASE))) {
            rec->flags |= Z52_RP_FLAG_META_FIXED;
        }
    }

    if (!z52_still_redirect_nef_entry((void *)(uintptr_t)entry, (void *)(uintptr_t)y_ptr, rec->raw_desc)) {
        st->diag.prep_fail++;
        rec->raw_status = Z52_RP_MEM_FAILED;
        rp_record_first_err(st, Z52_RP_ERR_PREVIEW_NOT_READY, rec->batch_gen, rec->frame_seq);
        rp_log(st, Z52_RP_EVT_PREP_FAIL, (uint16_t)Z52_RP_ERR_PREVIEW_NOT_READY, rec->batch_gen, file_id);
        return;
    }

    rec->reader_mask = (uint8_t)((rec->reader_mask & ~rp_await_bit(rec, file_id)) |
                                 Z52_RP_READER_PREP | rp_io_bit(rec, file_id));

    st->prep_ctx[grp].entry_ptr  = entry;
    st->prep_ctx[grp].slot_idx   = rp_slot_index(st, rec);
    st->prep_ctx[grp].file_id    = file_id;
    st->prep_ctx[grp].write_mode = (uint16_t)write_mode;
    st->prep_ctx[grp].active     = 1u;
}

void z52_raw_precap_file_prep_after(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint64_t payload = regs[2];
    if (payload < FW_FILE_ENTRY_PAYLOAD_OFF) {
        return;
    }
    uint64_t entry = payload - FW_FILE_ENTRY_PAYLOAD_OFF;
    uint32_t grp   = 2u;
    for (uint32_t g = 0u; g < 2u; g++) {
        if (st->prep_ctx[g].active && st->prep_ctx[g].entry_ptr == entry) {
            grp = g;
            break;
        }
    }
    if (grp > 1u) {
        return;
    }
    uint32_t sidx = st->prep_ctx[grp].slot_idx;
    uint32_t fid  = st->prep_ctx[grp].file_id;
    st->prep_ctx[grp].active = 0u;
    if (sidx >= Z52_RAW_PRECAP_MAX_SLOTS) {
        return;
    }
    z52_rp_frame_t *rec = &st->frames[sidx];
    if (!rec->in_use) {
        return;
    }

    /* NEF mode returns the aligned header length (0x406CC300..30C, 0x406CCD70).
     * Stock discards w0 and can still issue P4. Even a bad length must not
     * invalidate entry[0] or free E while the writer can still read them. */
    uint32_t len = (uint32_t)regs[0];
    rec->nef_header_bytes = len;
    rec->reader_mask &= (uint8_t)~Z52_RP_READER_PREP;
    if (len == 0u || (len & 0x1ffu) != 0u) {
        rec->raw_status = Z52_RP_MEM_FAILED;
        st->diag.prep_fail++;
        rp_record_first_err(st, Z52_RP_ERR_PREP_FAIL, rec->batch_gen, rec->frame_seq);
        rp_log(st, Z52_RP_EVT_PREP_FAIL, (uint16_t)grp, rec->batch_gen, len);
    } else {
        rec->raw_status = Z52_RP_MEM_PREPARED;
        st->diag.prep_ok++;
        rp_log(st, Z52_RP_EVT_PREP_OK, (uint16_t)grp, rec->batch_gen, fid);
    }
}

/* ---- Slot 34: file_write (0x40E70CA0 / 0x40E70E84 -> 0x406D49C8, before + after) ---- */

void z52_raw_precap_file_write_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint32_t grp        = (uint32_t)regs[0];
    uint32_t write_mode = (uint32_t)regs[1];
    uint64_t payload    = regs[2];
    if (grp > 1u || payload < FW_FILE_ENTRY_PAYLOAD_OFF) {
        return;
    }
    st->write_ctx[grp].active = 0u;
    if (st->observe_only != 0u) {
        return;
    }

    uint64_t entry   = payload - FW_FILE_ENTRY_PAYLOAD_OFF;
    uint32_t file_id = rp_rd32(entry, Z52_ENTRY_OFF_FILE_ID);
    uint64_t m_ptr   = rp_rd64(entry, Z52_ENTRY_OFF_META_M);
    if (m_ptr == 0ULL) {
        return;
    }

    z52_rp_frame_t *rec = rp_find_committed_for_entry(st, grp, m_ptr, file_id, write_mode);
    if (!rec) {
        return;
    }

    if (write_mode == FW_STILL_FILE_WRITE_MODE_NEF) {
        rec->reader_mask = (uint8_t)((rec->reader_mask & ~rp_await_bit(rec, file_id)) |
                                     rp_io_bit(rec, file_id));
        rec->raw_status  = Z52_RP_MEM_WRITING;
    } else {
        rec->jpg_status  = Z52_RP_MEM_WRITING;
    }

    st->write_ctx[grp].entry_ptr  = entry;
    st->write_ctx[grp].slot_idx   = rp_slot_index(st, rec);
    st->write_ctx[grp].file_id    = file_id;
    st->write_ctx[grp].write_mode = (uint16_t)write_mode;
    st->write_ctx[grp].active     = 1u;
}

void z52_raw_precap_file_write_after(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint64_t payload = regs[2];
    if (payload < FW_FILE_ENTRY_PAYLOAD_OFF) {
        return;
    }
    uint64_t entry = payload - FW_FILE_ENTRY_PAYLOAD_OFF;
    uint32_t grp   = 2u;
    for (uint32_t g = 0u; g < 2u; g++) {
        if (st->write_ctx[g].active && st->write_ctx[g].entry_ptr == entry) {
            grp = g;
            break;
        }
    }
    if (grp > 1u) {
        return;
    }
    uint32_t sidx       = st->write_ctx[grp].slot_idx;
    uint32_t write_mode = st->write_ctx[grp].write_mode;
    uint32_t fid        = st->write_ctx[grp].file_id;
    st->write_ctx[grp].active = 0u;
    if (sidx >= Z52_RAW_PRECAP_MAX_SLOTS) {
        return;
    }
    z52_rp_frame_t *rec = &st->frames[sidx];
    if (!rec->in_use) {
        return;
    }

    uint32_t rc = (uint32_t)regs[0];
    if (write_mode != FW_STILL_FILE_WRITE_MODE_NEF) {
        rec->jpg_status = (rc == 0u) ? Z52_RP_MEM_DONE : Z52_RP_MEM_FAILED;
        return;
    }

    /* 0x40E70CA4..0D18 consumes every G1 result, including 2. Only the
     * separate PTP worker retries 2, and its route is excluded at admission. */
    rec->write_rc = (int32_t)rc;
    rec->reader_mask &= (uint8_t)~rp_io_bit(rec, fid);
    if (rc == 0u) {
        rec->raw_status = Z52_RP_MEM_DONE;
        st->diag.writes_ok++;
    } else {
        rec->raw_status = Z52_RP_MEM_FAILED;
        st->diag.write_fail++;
        rp_record_first_err(st, Z52_RP_ERR_WRITE_FAIL, rec->batch_gen, rec->frame_seq);
    }
    rp_log(st, Z52_RP_EVT_WRITE_DONE, (uint16_t)rc, rec->batch_gen, fid);
    rp_release_e_if_done(st, rec);
}

/* ---- Slot 31: frame_dtor_e (0x40E719F0, b_cond_skip before) ---- */

void z52_raw_precap_frame_dtor_e_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (st->observe_only != 0u) {
        return;
    }
    uint64_t r_ptr = regs[19];
    if (r_ptr == 0ULL) {
        return;
    }
    /* NEVER read Y here — Stage 10 already freed Y before 0x40E7190C! */
    uint64_t e_ptr = rp_rd64(r_ptr, FW_R_OFF_HE_STRIP_E);
    uint64_t m_ptr = rp_rd64(r_ptr, FW_R_OFF_META_M);

    z52_rp_frame_t *rec = (e_ptr != 0ULL) ? rp_find_by_r_e(st, r_ptr, e_ptr) : (z52_rp_frame_t *)0;
    if (!rec && m_ptr != 0ULL) {
        /* Half-press ring eviction/cancel: reclaim unsubmitted CANDIDATE with skip=0 */
        z52_rp_frame_t *cand = rp_find_by_m(st, m_ptr, Z52_RP_DEC_CANDIDATE);
        if (cand && cand->e_owner == Z52_RP_OWNER_STOCK) {
            rp_reclaim_slot(st, cand);
        }
        return;
    }
    if (!rec) {
        return;
    }

    if (rec->e_owner == Z52_RP_OWNER_FREED) {
        /* Prevent double-free when E was already freed by patch */
        regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        rp_wr64(r_ptr, FW_R_OFF_HE_STRIP_E, 0ULL);
        st->diag.double_free_prevented++;
        rp_log(st, Z52_RP_EVT_DTOR_DOUBLE_GUARD, 0u, rec->batch_gen, rec->frame_seq);
        rp_reclaim_slot(st, rec);
        return;
    }

    if ((rec->reader_mask & Z52_RP_READER_ACTIVE_IO_MASK) != 0u) {
        /* Early destructor while file prep/write IO is in-flight: skip stock free to prevent UAF! */
        /* Unprepared reservations die with R. Keep both outstanding write references. */
        rec->reader_mask &= (uint8_t)~(Z52_RP_READER_G1_AWAIT | Z52_RP_READER_BACKUP_AWAIT);
        rec->dtor_seen = 1u;
        regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        rp_wr64(r_ptr, FW_R_OFF_HE_STRIP_E, 0ULL);
        st->diag.dtor_uaf_prevented++;
        rp_log(st, Z52_RP_EVT_DTOR_DEFER, (uint16_t)rec->reader_mask, rec->batch_gen, rec->frame_seq);
        return;
    }

    if (rec->e_owner == Z52_RP_OWNER_PATCH_OWNED) {
        /* No active IO readers remain (e.g. cancelled before prep): let stock 0x40E719F8 free E once. */
        rec->reader_mask = 0u;
        rec->e_owner     = Z52_RP_OWNER_FREED;
        st->diag.stock_dtor_frees++;
        rp_reclaim_slot(st, rec);
        return;
    }

    /* STOCK owner (cancelled before TDEC): let stock free E (skip = 0) and reclaim slot. */
    rp_reclaim_slot(st, rec);
}

/* ---- Slots 37..43: C15/C30 Image Quality Unlock, Row Hiding, Parent Sync & LiveView HUD ---- */

static int rp_ui_hsfc_active(void) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    if (st->observe_only != 0u || !z52_feature_enabled(Z52_FEAT_RAW_PRECAP)) {
        return 0;
    }
    return z52_still_is_hsfc_c15_c30_eligible();
}

/* Slot 37: flag_pred_eval (0x403A8D98, b_cond_skip before) */
void z52_raw_precap_flag_pred_before(uint64_t *regs) {
    if (!z52_ui_flag_pred_matches(regs, FW_UI_FLAG_1B_PREDS_VA, FW_UI_PRED_HSFC_ID) &&
        !z52_ui_flag_pred_matches(regs, FW_UI_FLAG_20E_PREDS_VA, FW_UI_PRED_HSFC_ID)) {
        return;
    }
    if (rp_ui_hsfc_active()) {
        z52_ui_flag_pred_skip(regs);
    }
}

/* Slot 38: qual_menu_hide (0x405EEF90 -> 0x403BCB68, before + after) */
void z52_raw_precap_qual_menu_hide_before(uint64_t *regs) {
    z52_raw_precap_state_t *st = rp_init_if_needed();
    st->qual_menu_win = regs[0];
}

void z52_raw_precap_qual_menu_hide_after(uint64_t *regs) {
    (void)regs;
    z52_raw_precap_state_t *st = rp_init_if_needed();
    uint64_t win = st->qual_menu_win;
    st->qual_menu_win = 0ULL;
    if (win == 0ULL) {
        return;
    }
    uint32_t mask = rp_ui_hsfc_active() ? Z52_QUAL_MASK_HSFC_NORMAL : Z52_QUAL_MASK_ALL;
    z52_ui_hide_qual_menu_mask((void *)(uintptr_t)win, mask);
}

/* Slots 39 & 40: imenu_qual_lcd (0x404607EC) & imenu_qual_evf (0x4049A0EC), b_cond_skip before */
void z52_raw_precap_imenu_qual_before(uint64_t *regs) {
    if (rp_ui_hsfc_active()) {
        z52_ui_imenu_apply_qual_mask(regs, Z52_QUAL_MASK_HSFC_NORMAL);
    }
}

/* Slot 41: lv_hud_qual (0x404DA05C, 0x404DA168, 0x404E9530 -> fw_prop_get(0x2403), after) */
void z52_raw_precap_lv_hud_qual_after(uint64_t *regs) {
    if (rp_ui_hsfc_active()) {
        regs[0] = (uint64_t)z52_hud_map_normal_qual_prop(z52_still_read_normal_quality_pref());
    }
}

/* Slot 42: qual_pref_idx (0x405EDD30 & 0x405EEF34 -> 0x405EEAF4, after) */
void z52_raw_precap_qual_pref_idx_after(uint64_t *regs) {
    if (rp_ui_hsfc_active()) {
        regs[0] = (uint64_t)z52_ui_map_normal_qual_pref_idx(z52_still_read_normal_quality_pref());
    }
}

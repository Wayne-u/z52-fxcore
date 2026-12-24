#include "log.h"
#include "z52_disp_va.h"
#include "z52_hud_addrs.h"
#include "z52_log_hud_icons.h"
#include "z52_settings.h"
#include "z52_log_tables.h"

/*
 * Layer 3 — Multi-Log (N-Log / S-Log3 / Log3G10) Feature Policy.
 * Owns ISP recording pipeline swap + NCTG metadata tags + Video Menu callbacks;
 * delegates all DISP View Assist hardware writes and arbitration to Layer-2 runtime/z52_disp_va.
 */

static void z52_log_init_if_needed(volatile z52_log_state_t *st) {
    if (st->magic == Z52_LOG_MAGIC) {
        return;
    }
    st->version          = Z52_LOG_VERSION;
    st->requested_mode   = Z52_LOG_MODE_NLOG;
    st->applied_mode     = Z52_LOG_MODE_NLOG;
    st->view_assist_mode = Z52_LOG_MODE_NLOG;
    st->backup_ready     = 0u;
    st->apply_count      = 0u;
    st->restore_count    = 0u;
    st->persist_loaded   = 0u;
    st->persist_saves    = 0u;
    st->nctg_tag_count   = 0u;
    st->nctg_name_count  = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_MAGIC;
}

void z52_log_sync_from_persist(void) {
    volatile z52_log_state_t *st = z52_log_state();
    z52_log_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }
    uint32_t mode = Z52_LOG_MODE_NLOG;
    if (z52_setting_read_log_mode(&mode) == Z52_SETTING_STATUS_VALID) {
        st->persist_loaded = 1u;
        st->requested_mode = mode;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (mode != Z52_LOG_MODE_NLOG) {
            z52_gate_arm_from_menu();
        }
    }
}

/* ---- ISP recording pipeline .data copy helpers ---- */
static void copy_i16(volatile int16_t *dst, const int16_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) dst[i] = src[i];
}
static void copy_i16_from_vol(int16_t *dst, volatile const int16_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) dst[i] = src[i];
}
static void copy_u16(volatile uint16_t *dst, const uint16_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) dst[i] = src[i];
}
static void copy_u16_from_vol(uint16_t *dst, volatile const uint16_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) dst[i] = src[i];
}

static void z52_log_backup_stock_isp(void) {
    z52_log_backup_t *bk = z52_log_backup();
    copy_i16_from_vol(bk->m1_nlog, (volatile const int16_t *)(uintptr_t)FW_DATA_M1_NLOG_VA,     9u);
    copy_u16_from_vol(bk->rgb15,   (volatile const uint16_t *)(uintptr_t)FW_DATA_RGB15_NLOG_VA, 3u * 229u);
    copy_u16_from_vol(bk->nlg12,   (volatile const uint16_t *)(uintptr_t)FW_DATA_NLG12_NLOG_VA, 229u);
    copy_i16_from_vol(bk->m2_nlog, (volatile const int16_t *)(uintptr_t)FW_DATA_M2_NLOG_VA,     9u);
    copy_i16_from_vol(bk->cpxs,    (volatile const int16_t *)(uintptr_t)FW_DATA_CPXS_VA,        32u * 6u);
    /* Layer-2 DISP VA driver owns stock View Assist backup */
    z52_disp_va_ensure_backup();
}

static void z52_log_restore_stock(void) {
    const z52_log_backup_t *bk = z52_log_backup();
    copy_i16((volatile int16_t *)(uintptr_t)FW_DATA_M1_NLOG_VA,     bk->m1_nlog, 9u);
    copy_u16((volatile uint16_t *)(uintptr_t)FW_DATA_RGB15_NLOG_VA, bk->rgb15,   3u * 229u);
    copy_u16((volatile uint16_t *)(uintptr_t)FW_DATA_NLG12_NLOG_VA,  bk->nlg12,   229u);
    copy_u16((volatile uint16_t *)(uintptr_t)FW_DATA_NLG12_NLOG2_VA, bk->nlg12,   229u);
    copy_i16((volatile int16_t *)(uintptr_t)FW_DATA_M2_NLOG_VA,     bk->m2_nlog, 9u);
    copy_i16((volatile int16_t *)(uintptr_t)FW_DATA_CPXS_VA,        bk->cpxs,    32u * 6u);
    __asm__ volatile("dmb ishst" ::: "memory");

    /* Register Stock N-Log baseline with Layer-2 DISP VA driver (arbitrated safely) */
    z52_disp_va_set_m1_baseline(Z52_LOG_MODE_NLOG, NULL, NULL, NULL, NULL);
}

static void z52_log_apply_custom(uint32_t mode) {
    const int16_t  *m1      = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_m1_slog3          : k_z52_m1_log3g10;
    const uint16_t *rgb15   = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_rgb15       : k_z52_log3g10_rgb15;
    const uint16_t *nlg12   = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_nlg12       : k_z52_log3g10_nlg12;
    const uint8_t  *va_mlcd = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_mat_slog3_lcd  : k_z52_va_mat_log3g10_lcd;
    const uint8_t  *va_mevf = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_mat_slog3_evf  : k_z52_va_mat_log3g10_evf;
    const uint8_t  *va_blcd = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_curb_slog3_lcd : k_z52_va_curb_log3g10_lcd;
    const uint8_t  *va_bevf = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_curb_slog3_evf : k_z52_va_curb_log3g10_evf;

    /* 1. Recording ISP pipeline: M1, 3x RGB15, NLG12, M2, CPXS */
    copy_i16((volatile int16_t *)(uintptr_t)FW_DATA_M1_NLOG_VA, m1, 9u);
    for (uint32_t ch = 0u; ch < 3u; ch++) {
        copy_u16((volatile uint16_t *)(uintptr_t)(FW_DATA_RGB15_NLOG_VA + ch * 0x1CAu), rgb15, 229u);
    }
    copy_u16((volatile uint16_t *)(uintptr_t)FW_DATA_NLG12_NLOG_VA,  nlg12, 229u);
    copy_u16((volatile uint16_t *)(uintptr_t)FW_DATA_NLG12_NLOG2_VA, nlg12, 229u);
    copy_i16((volatile int16_t *)(uintptr_t)FW_DATA_M2_NLOG_VA,     k_z52_m2_bt709, 9u);

    volatile int16_t *cpxs = (volatile int16_t *)(uintptr_t)FW_DATA_CPXS_VA;
    for (uint32_t node = 0u; node < 32u; node++) {
        for (uint32_t k = 0u; k < 6u; k++) {
            cpxs[node * 6u + k] = k_z52_cpxs_const[k];
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    /* 2. Register S-Log3 / Log3G10 View Assist baseline via Layer-2 DISP VA driver */
    z52_disp_va_set_m1_baseline(mode, va_mlcd, va_mevf, va_blcd, va_bevf);
}

void z52_log_tick(void) {
    volatile z52_log_state_t *st = z52_log_state();
    z52_log_init_if_needed(st);
    z52_log_sync_from_persist();

    uint32_t target = Z52_LOG_MODE_NLOG;
    if (z52_feature_enabled(Z52_FEAT_LOG_CURVES)) {
        uint32_t req = st->requested_mode;
        if (req == Z52_LOG_MODE_SLOG3 || req == Z52_LOG_MODE_LOG3G10) {
            target = req;
        }
    }

    if (target != st->applied_mode) {
        if (target == Z52_LOG_MODE_NLOG) {
            if (st->backup_ready) {
                z52_log_restore_stock();
                st->restore_count++;
            }
            st->applied_mode = Z52_LOG_MODE_NLOG;
            if (z52_disp_va_get_m1_override() == 0u) {
                st->view_assist_mode = Z52_LOG_MODE_NLOG;
            }
        } else {
            if (!st->backup_ready) {
                z52_log_backup_stock_isp();
                st->backup_ready = 1u;
            }
            z52_log_apply_custom(target);
            st->applied_mode = target;
            if (z52_disp_va_get_m1_override() == 0u) {
                st->view_assist_mode = target;
            }
            st->apply_count++;
        }
        z52_disp_va_png_cache_evict(FW_ICON_NLOG_SOLID);
        z52_disp_va_png_cache_evict(FW_ICON_NLOG_OUTLINE);
    }
}

/* ---- Native Video Recording Menu callbacks (registered via PageSpec) ---- */

uint32_t z52_log_menu_get(void) {
    z52_log_sync_from_persist();
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC) {
        return Z52_LOG_MODE_NLOG;
    }
    uint32_t m = st->requested_mode;
    return (m <= Z52_LOG_MODE_LOG3G10) ? m : Z52_LOG_MODE_NLOG;
}

void z52_log_menu_pick(uint32_t mode) {
    if (mode > Z52_LOG_MODE_LOG3G10) {
        mode = Z52_LOG_MODE_NLOG;
    }
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC) {
        z52_log_tick();
    }
    st->persist_loaded = 1u;
    st->requested_mode = mode;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (mode != Z52_LOG_MODE_NLOG) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_log_mode(mode);
    st->persist_saves++;
    z52_disp_va_png_cache_evict(FW_ICON_NLOG_SOLID);
    z52_disp_va_png_cache_evict(FW_ICON_NLOG_OUTLINE);
    z52_log_tick();
}

/* ---- NCTG colour metadata hooks (.data function pointers) ---- */

static uint32_t z52_log_active_mode(void) {
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC || !z52_feature_enabled(Z52_FEAT_LOG_CURVES)) {
        return Z52_LOG_MODE_NLOG;
    }
    uint32_t m = st->applied_mode;
    return (m == Z52_LOG_MODE_SLOG3 || m == Z52_LOG_MODE_LOG3G10) ? m : Z52_LOG_MODE_NLOG;
}

uint64_t z52_nctg_tone_tag(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    uint64_t r = fw_nctg_tone_tag(a0, a1, a2, a3, a4, a5, a6, a7);
    if (!a0 || !a1) {
        return r;
    }
    if (z52_log_active_mode() != Z52_LOG_MODE_NLOG) {
        volatile uint32_t *tag = (volatile uint32_t *)(uintptr_t)(a1 + 0xB0u);
        uint32_t file_class    = *(volatile const uint32_t *)(uintptr_t)(a0 + 0x20u);
        if (*tag == 2u && file_class < 5u) {
            *tag = 1u;
            z52_log_state()->nctg_tag_count++;
        }
    }
    return r;
}

uint64_t z52_nctg_pc_name(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    static const char k_nctg_names[2][8] = { "S-LOG3", "LOG3G10" };
    uint64_t r = fw_nctg_pc_name(a0, a1, a2, a3, a4, a5, a6, a7);
    if (!a0 || !a1) {
        return r;
    }
    uint32_t mode = z52_log_active_mode();
    if (mode != Z52_LOG_MODE_NLOG) {
        const volatile uint8_t *dsc = (const volatile uint8_t *)(uintptr_t)(a0 + 0x30u);
        uint32_t tone = (uint32_t)dsc[0] | ((uint32_t)dsc[1] << 8u) |
                        ((uint32_t)dsc[2] << 16u) | ((uint32_t)dsc[3] << 24u);
        if (tone == 2u) {
            volatile uint8_t *name = (volatile uint8_t *)(uintptr_t)(a1 + 0x360u);
            for (uint32_t i = 0u; i < 20u; i++) {
                name[i] = (i < 8u) ? (uint8_t)k_nctg_names[mode - 1u][i] : 0u;
            }
            z52_log_state()->nctg_name_count++;
        }
    }
    return r;
}

/* ---- LiveView HUD N-LOG Icon Selector (Slot 43 common PNG service) ---- */

void z52_log_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    if (!req || !res) {
        return;
    }
    /* Force 0x402fa424 (cmn w23, #1) to bypass Nikon's decoded-PNG cache so
     * switching N-Log <-> S-Log3 <-> Log3G10 always decodes the active PNG fresh. */
    res->bypass_cache = 1u;
    uint32_t mode = z52_log_active_mode();
    const uint8_t *png = NULL;
    uint32_t       sz  = 0u;
    if (mode == Z52_LOG_MODE_SLOG3) {
        if (req->variant == Z52_PNG_VARIANT_SOLID) {
            png = k_z52_png_slog3_solid;
            sz  = (uint32_t)sizeof(k_z52_png_slog3_solid);
        } else {
            png = k_z52_png_slog3_outline;
            sz  = (uint32_t)sizeof(k_z52_png_slog3_outline);
        }
    } else if (mode == Z52_LOG_MODE_LOG3G10) {
        if (req->variant == Z52_PNG_VARIANT_SOLID) {
            png = k_z52_png_log3g10_solid;
            sz  = (uint32_t)sizeof(k_z52_png_log3g10_solid);
        } else {
            png = k_z52_png_log3g10_outline;
            sz  = (uint32_t)sizeof(k_z52_png_log3g10_outline);
        }
    }
    if (png && sz) {
        res->png_data = png;
        res->png_size = sz;
        res->flags    = FW_PNG_ASSET_FLAGS_GRAY8;
        res->replace  = 1u;
    }
}

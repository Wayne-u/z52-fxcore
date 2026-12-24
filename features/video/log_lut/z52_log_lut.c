#include "z52_log_lut.h"
#include "z52_log_lut_tables.h"
#include "z52_lut_hud_icons.h"
#include "z52_cube_fit.h"
#include "z52_disp_va.h"
#include "z52_gate.h"
#include "z52_hud_addrs.h"
#include "z52_i18n.h"
#include "z52_lv_pipe.h"
#include "z52_osd.h"
#include "z52_settings.h"
#include "z52_ui_kit.h"

static void copy_cstr_to_vol(volatile char *dst, const char *src, uint32_t cap) {
    if (cap == 0u) return;
    uint32_t i = 0u;
    if (src) {
        while (src[i] != '\0' && i < cap - 1u) {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) dst[i++] = '\0';
}

static void log_lut_set_empty_slot(volatile z52_log_lut_state_t *st, uint32_t slot) {
    if (slot < Z52_LOG_LUT_USER_MIN || slot > Z52_LOG_LUT_USER_MAX) return;
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->loaded_mask   &= ~bit;
    st->imported_mask &= ~bit;
    st->slot_crc[idx]  = 0u;
    st->slot_src[idx]  = Z52_LUT_SRC_NONE;
    if (st->v3d_loaded_slot == slot) {
        st->v3d_loaded_slot = 0u;
        st->v3d_loaded_crc  = 0u;
    }

    char shrt[8], num[8];
    z52_ui_strlcpy(shrt, "S", sizeof(shrt));
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(shrt, num, sizeof(shrt));
    copy_cstr_to_vol(st->slot_names[idx], "", Z52_LOG_LUT_NAME_CAP);
    copy_cstr_to_vol(st->slot_shorts[idx], shrt, Z52_LOG_LUT_SHORT_CAP);
}

static void log_lut_init_if_needed(volatile z52_log_lut_state_t *st) {
    if (st->magic == Z52_LOG_LUT_MAGIC && st->version == Z52_LOG_LUT_VERSION) return;

    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_log_lut_state_t); i++) raw[i] = 0u;

    st->version     = Z52_LOG_LUT_VERSION;
    st->mode        = Z52_LOG_LUT_MODE_OFF;
    st->active_disp = 0xFFFFFFFFu;
    st->last_mode   = Z52_LOG_LUT_MODE_OFF;
    st->hw_va_mode  = Z52_LOG_LUT_HW_VA_NONE;

    /* Slot 1: built-in Rec.709 (always available) */
    st->loaded_mask = 1u;
    st->slot_src[0] = Z52_LUT_SRC_BUILTIN;
    st->slot_crc[0] = z52_lut_crc32(k_z52_log_lut_slot1_rec709, Z52_ZLUT_TABLE_BYTES);
    copy_cstr_to_vol(st->slot_names[0], "Rec.709", Z52_LOG_LUT_NAME_CAP);
    copy_cstr_to_vol(st->slot_shorts[0], "709", Z52_LOG_LUT_SHORT_CAP);

    for (uint32_t slot = Z52_LOG_LUT_USER_MIN; slot <= Z52_LOG_LUT_USER_MAX; slot++) {
        log_lut_set_empty_slot(st, slot);
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_LUT_MAGIC;
}

static void log_lut_sync_from_persist(volatile z52_log_lut_state_t *st) {
    if (st->persist_loaded != 0u) return;
    uint32_t saved = Z52_LOG_LUT_MODE_OFF;
    int status = z52_setting_read_log_lut_slot(&saved);
    if (status == Z52_SETTING_STATUS_VALID || status == Z52_SETTING_STATUS_OUT_OF_RANGE) {
        st->persist_loaded = 1u;
        st->mode           = saved;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (saved != Z52_LOG_LUT_MODE_OFF) z52_gate_arm_from_menu();
    }
}

static uint32_t log_lut_active_log_curve(void) {
    uint32_t tag = z52_disp_va_get_baseline_tag();
    return (tag < Z52_LOG_LUT_CURVE_CNT) ? tag : 0u;
}

static const uint8_t *log_lut_slot1_table(uint32_t curve) {
    return k_z52_log_lut_slot1_curves[(curve < Z52_LOG_LUT_CURVE_CNT) ? curve : 0u];
}

static void log_lut_update_active_va(volatile z52_log_lut_state_t *st) {
    uint32_t mode = st->mode;
    if (mode == Z52_LOG_LUT_MODE_REC709) {
        st->sd_lut_va = (uint64_t)(uintptr_t)log_lut_slot1_table(log_lut_active_log_curve());
    } else if (mode >= Z52_LOG_LUT_USER_MIN && mode <= Z52_LOG_LUT_USER_MAX &&
               (st->loaded_mask & (1u << (mode - 1u))) != 0u) {
        st->sd_lut_va = Z52_LUT_VIDEO_3D_VA;
    } else {
        st->sd_lut_va = 0ULL;
    }
}

/* Scan managed SD:/Z52/LIB/VIDEO/S02..S16.ZVL slots */
static void log_lut_scan_slots(volatile z52_log_lut_state_t *st) {
    uint32_t vfs_gen = z52_lut_vfs_generation();
    st->rescan_req   = 0u;
    st->last_vfs_gen = vfs_gen;

    for (uint32_t slot = Z52_LOG_LUT_USER_MIN; slot <= Z52_LOG_LUT_USER_MAX; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_zvl_header_t hdr;
        int32_t rc = z52_zvl_load_slot(slot, &hdr, NULL);
        if (rc == Z52_CUBE_OK) {
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            if (st->v3d_loaded_slot == slot && st->slot_crc[idx] != hdr.va_crc32) {
                st->v3d_loaded_slot = 0u;
                st->v3d_loaded_crc  = 0u;
            }
            st->slot_crc[idx]  = hdr.va_crc32;
            st->slot_src[idx]  = Z52_LUT_SRC_SD_A;
            copy_cstr_to_vol(st->slot_names[idx], hdr.name, Z52_LOG_LUT_NAME_CAP);
            copy_cstr_to_vol(st->slot_shorts[idx], hdr.short_name, Z52_LOG_LUT_SHORT_CAP);
        } else {
            if (rc != Z52_CUBE_ERR_OPEN) st->load_errors++;
            log_lut_set_empty_slot(st, slot);
        }
    }

    st->scan_done      = 1u;
    st->sd_probe_done  = 1u;
    st->sd_slot_loaded = (st->imported_mask != 0u) ? 1u : 0u;
    log_lut_update_active_va(st);
    __asm__ volatile("dmb ishst" ::: "memory");
}

static void log_lut_hw_va_teardown(volatile z52_log_lut_state_t *st) {
    if (st->hw_va_mode != Z52_LOG_LUT_HW_VA_NONE) {
        z52_disp_va_clear_m1_custom();
        z52_disp_va_clear_m0_custom(Z52_DISP_VA_M0_OWNER_VIDEO_SDR);
        st->hw_va_uploads++;
    }
    st->g14_auto_on = 0u;
    st->hw_va_mode  = Z52_LOG_LUT_HW_VA_NONE;
    st->hw_va_slot  = 0u;
    st->hw_va_crc   = 0u;
    st->osd_painted = 0u;
}

static uint32_t compute_target_hw_va(
    volatile z52_log_lut_state_t *st,
    uint32_t                      mode,
    uint32_t                      fc_active,
    uint32_t                      display,
    uint32_t                      is_log_tone) {
    if (!z52_feature_enabled(Z52_FEAT_LOG_LUT) || mode == Z52_LOG_LUT_MODE_OFF || fc_active != 0u) {
        return Z52_LOG_LUT_HW_VA_NONE;
    }
    int usable = (mode == Z52_LOG_LUT_MODE_REC709) ||
                 (mode >= Z52_LOG_LUT_USER_MIN && mode <= Z52_LOG_LUT_USER_MAX &&
                  (st->loaded_mask & (1u << (mode - 1u))) != 0u);
    if (!usable) return Z52_LOG_LUT_HW_VA_NONE;

    if (st->force_preview == 0u) {
        uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
        uint8_t  hdr_flag   = *(volatile const uint8_t  *)(uintptr_t)FW_DISP_VA_HDR_VA;
        /* C1.20 uses separate menu/playback tables in state 2. Keep DISP passthrough
         * primed across menu open/close (display == 2) when a 3D LUT slot is active
         * so returning to LiveView never flashes a double-graded Frame 0 (3D LUT +
         * stock Log->Rec.709 baseline) before the next periodic tick / VSYNC. */
        int keep_in_menu = (display == 2u) &&
                           (st->pending_preview != 0u || mode >= Z52_LOG_LUT_USER_MIN);
        if (shoot_mode != 1u || is_log_tone == 0u || (display > 1u && !keep_in_menu) || hdr_flag != 0u) {
            return Z52_LOG_LUT_HW_VA_NONE;
        }
    }
    return (mode == Z52_LOG_LUT_MODE_REC709) ? Z52_LOG_LUT_HW_VA_M1_SLOT1 : Z52_LOG_LUT_HW_VA_PASSTHROUGH;
}

static int log_lut_ensure_v3d_ready(volatile z52_log_lut_state_t *st, uint32_t slot) {
    if (slot < Z52_LOG_LUT_USER_MIN || slot > Z52_LOG_LUT_USER_MAX) return 0;
    if ((st->loaded_mask & (1u << (slot - 1u))) == 0u) return 0;
    z52_video_3dlut_t *v3d = (z52_video_3dlut_t *)(uintptr_t)Z52_LUT_VIDEO_3D_VA;
    if (st->v3d_loaded_slot == slot &&
        v3d->magic == Z52_V3D_MAGIC &&
        v3d->grid == Z52_V3D_GRID &&
        v3d->crc32 == st->v3d_loaded_crc) {
        return 1;
    }
    if (z52_fs_is_recording_active()) {
        return 0;
    }
    if (z52_zvl_load_slot(slot, NULL, v3d) == Z52_CUBE_OK) {
        st->v3d_loaded_slot = slot;
        st->v3d_loaded_crc  = v3d->crc32;
        (void)z52_lv_pipe_bump_lut_gen();
        return 1;
    }
    return 0;
}

void z52_log_lut_tick(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);

    z52_lv_pipe_stats_t lv_st;
    z52_lv_pipe_get_stats(&lv_st);
    z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_LOG_LUT;
    st->lv_frames = lv_st.log_lut_frames;
    st->tick_div  = 0u;

    z52_ui_ensure_asset_dirs(1u << 0, "IMPORT\\VIDEO", "Z52\\LIB\\VIDEO");

    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (!z52_fs_is_recording_active() &&
        (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
         (st->scan_done == 0u && st->mode >= Z52_LOG_LUT_USER_MIN && z52_fs_is_mounted()))) {
        log_lut_scan_slots(st);
    }

    uint32_t mode = st->mode;
    if (mode > Z52_LOG_LUT_MODE_MAX) {
        mode = Z52_LOG_LUT_MODE_OFF;
        st->mode = mode;
    }
    if (mode != st->last_mode) {
        st->last_mode = mode;
        log_lut_update_active_va(st);
    }

    uint32_t cur_curve = log_lut_active_log_curve();
    int curve_changed = 0;
    if (cur_curve != st->last_log_curve) {
        st->last_log_curve = cur_curve;
        st->slot_crc[0]    = z52_lut_crc32(log_lut_slot1_table(cur_curve), Z52_ZLUT_TABLE_BYTES);
        log_lut_update_active_va(st);
        curve_changed = 1;
    }

    uint32_t fc_active = ((z52_core_ram()->osd.active_mask & Z52_OSD_OWNER_FC) != 0u ||
                          z52_lv_pipe_fc_active()) ? 1u : 0u;
    uint32_t display     = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    uint32_t shoot_mode  = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint8_t  hdr_flag    = *(volatile const uint8_t  *)(uintptr_t)FW_DISP_VA_HDR_VA;
    uint32_t is_log_tone = z52_disp_va_is_video_log_tone();
    uint32_t target      = compute_target_hw_va(st, mode, fc_active, display, is_log_tone);

    /* User slots (S02..S16) always run 17^3 NEON 3D LUT when False Color is OFF
     * and the active video codec is in Log tone mode (N-Log / S-Log3 / Log3G10).
     * Keep the Video 3D LUT request armed even in menu state (display > 1) when shoot_mode == 1 so
     * LiveView resumes with zero tick latency (z52_lv_pipe.c gates pixel writes on disp_state <= 1). */
    int want_v3d = (z52_feature_enabled(Z52_FEAT_LOG_LUT) &&
                    fc_active == 0u &&
                    mode >= Z52_LOG_LUT_USER_MIN && mode <= Z52_LOG_LUT_USER_MAX &&
                    (st->loaded_mask & (1u << (mode - 1u))) != 0u &&
                    (st->force_preview != 0u || (shoot_mode == 1u && hdr_flag == 0u && is_log_tone != 0u)));
    if (want_v3d && log_lut_ensure_v3d_ready(st, mode) &&
        z52_lv_pipe_set_video_3dlut((const z52_video_3dlut_t *)(uintptr_t)Z52_LUT_VIDEO_3D_VA)) {
        /* Armed via Layer-2 LV pipeline driver */
    } else {
        z52_lv_pipe_clear_video_3dlut();
        if (target == Z52_LOG_LUT_HW_VA_PASSTHROUGH) {
            target = Z52_LOG_LUT_HW_VA_NONE;
        }
    }

    if (target == Z52_LOG_LUT_HW_VA_NONE) {
        if (st->hw_va_mode != Z52_LOG_LUT_HW_VA_NONE) log_lut_hw_va_teardown(st);
        st->pending_preview = 0u;
        st->menu_paused = fc_active;
        st->osd_painted = 0u;
        uint32_t show_fc = (fc_active != 0u && (shoot_mode == 1u || st->force_preview != 0u)) ? 1u : 0u;
        z52_disp_va_set_lut_hud_state(show_fc ? Z52_LUT_HUD_SHOW_FC : Z52_LUT_HUD_STOCK);
        return;
    }

    if (display == 2u && st->pending_preview == 0u) {
        /* Entering menu without changing LUT slot: prime passthrough + CB invalidation
         * identically to log_lut_select_slot() so returning to LiveView never flashes. */
        st->pending_preview = 1u;
        st->hw_va_slot = 0u;
    }
    if (display <= 1u && st->pending_preview) {
        /* The menu may have consumed the previous invalidation. Repeat once
         * on LiveView entry, even for identically encoded input curves. */
        st->pending_preview = 0u;
        st->hw_va_slot = 0u;
    }
    uint32_t desired_crc = (mode >= 1u && mode <= Z52_LOG_LUT_SLOT_COUNT) ? st->slot_crc[mode - 1u] : 0u;
    if (target == st->hw_va_mode && mode == st->hw_va_slot && desired_crc == st->hw_va_crc &&
        !(target == Z52_LOG_LUT_HW_VA_M1_SLOT1 && curve_changed)) {
        st->menu_paused = 0u;
        st->osd_painted = 1u;
        z52_disp_va_set_lut_hud_state(Z52_LUT_HUD_SHOW_LUT);
        return;
    }

    if (target == Z52_LOG_LUT_HW_VA_M1_SLOT1) {
        z52_disp_va_clear_m1_custom();
        z52_disp_va_set_m0_from_m1_baseline(Z52_DISP_VA_M0_OWNER_VIDEO_SDR);
        st->hw_va_uploads++;
    } else if (target == Z52_LOG_LUT_HW_VA_PASSTHROUGH) {
        z52_disp_va_set_m1_passthrough();
        z52_disp_va_clear_m0_custom(Z52_DISP_VA_M0_OWNER_VIDEO_SDR);
        st->hw_va_uploads++;
    }

    st->hw_va_mode  = target;
    st->hw_va_slot  = mode;
    st->hw_va_crc   = desired_crc;
    st->menu_paused = 0u;
    st->osd_painted = 1u;
    st->active_disp = 1u;
    z52_disp_va_set_lut_hud_state(Z52_LUT_HUD_SHOW_LUT);
}

/* ---- 16-slot Scrolling Selector & Asset Manager ---- */

static void log_lut_select_slot(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx > Z52_LOG_LUT_MODE_MAX) idx = Z52_LOG_LUT_MODE_OFF;
    if (idx >= Z52_LOG_LUT_USER_MIN && (st->loaded_mask & (1u << (idx - 1u))) == 0u) {
        return; /* Ignore empty slot */
    }
    st->persist_loaded = 1u;
    st->mode           = idx;
    st->pending_preview = idx != Z52_LOG_LUT_MODE_OFF;
    st->hw_va_slot = 0u;
    log_lut_update_active_va(st);
    z52_lv_pipe_clear_video_3dlut();
    z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_LOG_LUT;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (idx != Z52_LOG_LUT_MODE_OFF) z52_gate_arm_from_menu();
    else log_lut_hw_va_teardown(st);

    (void)z52_setting_set_log_lut_slot(idx);
    st->persist_saves++;
    z52_log_lut_tick();
}

static uint32_t log_lut_pager_active(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    return (st->mode <= Z52_LOG_LUT_MODE_MAX) ? st->mode : 0u;
}

static void log_lut_pager_format(uint32_t item_idx, char *out, uint32_t cap) {
    if (item_idx == 0u) {
        z52_ui_strlcpy(out, (z52_ui_effective_lang() == FW_LANG_ZH) ? "关闭" : "OFF", cap);
        return;
    }
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    char num[8];
    z52_ui_fmt_u32(num, sizeof(num), item_idx, 2u);
    z52_ui_strlcpy(out, num, cap);
    z52_ui_strlcat(out, ": ", cap);
    if (item_idx == 1u) { z52_ui_strlcat(out, "Rec.709", cap); return; }
    uint32_t idx = item_idx - 1u;
    if ((st->loaded_mask & (1u << idx)) != 0u && st->slot_names[idx][0] != '\0') {
        char tmp[Z52_LOG_LUT_NAME_CAP];
        for (uint32_t k = 0u; k < Z52_LOG_LUT_NAME_CAP; k++) tmp[k] = st->slot_names[idx][k];
        tmp[Z52_LOG_LUT_NAME_CAP - 1u] = '\0';
        z52_ui_strlcat(out, tmp, cap);
    } else {
        out[0] = 0;
    }
}

static const z52_ui_pager_desc_t k_log_lut_pager = {
    .total_items = Z52_LOG_LUT_MODE_MAX + 1u,
    .get_active  = log_lut_pager_active,
    .on_select   = log_lut_select_slot,
    .format_item = log_lut_pager_format,
};

uint32_t z52_log_lut_menu_get(void) {
    uint32_t m = log_lut_pager_active();
    return m;
}

void z52_log_lut_menu_open(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    log_lut_scan_slots(st);
    z52_ui_pager_open(&k_log_lut_pager);
}

void z52_log_lut_menu_pick(uint32_t row) {
    z52_ui_pager_pick(&k_log_lut_pager, row);
}

const char *z52_log_lut_menu_option_label(uint32_t row) {
    return z52_ui_pager_row_label(&k_log_lut_pager, row);
}

const char *z52_log_lut_menu_short_label(uint32_t idx) {
    static const char k_slot_numbers[][4] = {
        "S02", "S03", "S04", "S05", "S06", "S07", "S08", "S09",
        "S10", "S11", "S12", "S13", "S14", "S15", "S16"
    };
    (void)idx;
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    uint32_t m = st->mode;
    if (st->scan_done == 0u && m >= Z52_LOG_LUT_USER_MIN && m <= Z52_LOG_LUT_USER_MAX) {
        log_lut_scan_slots(st);
    }
    if (m == 0u) return (z52_ui_effective_lang() == FW_LANG_ZH) ? "关" : "OFF";
    if (m == 1u) return "709";
    if (m >= Z52_LOG_LUT_USER_MIN && m <= Z52_LOG_LUT_USER_MAX) {
        /* Several LUT packs share their entire six-character short name. */
        const volatile char *label = st->slot_shorts[m - 1u];
        for (uint32_t i = 1u; i < Z52_LOG_LUT_SLOT_COUNT; ++i) {
            if (i == m - 1u || !(st->loaded_mask & (1u << i))) continue;
            uint32_t j = 0;
            while (j < Z52_LOG_LUT_SHORT_CAP && label[j] == st->slot_shorts[i][j]) {
                if (!label[j]) return k_slot_numbers[m - 2u];
                ++j;
            }
        }
        return (const char *)(uintptr_t)label;
    }
    return (z52_ui_effective_lang() == FW_LANG_ZH) ? "关" : "OFF";
}

/* ---- Asset Manager for "Import Video LUT" ---- */

static int log_lut_mgr_get_slot_info(uint32_t slot, char *name_out, uint32_t name_cap) {
    if (slot < Z52_LOG_LUT_USER_MIN || slot > Z52_LOG_LUT_USER_MAX) return 0;
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (st->scan_done == 0u && !z52_fs_is_recording_active() && z52_fs_is_mounted()) {
        log_lut_scan_slots(st);
    }
    uint32_t idx = slot - 1u;
    if ((st->loaded_mask & (1u << idx)) == 0u) return 0;
    if (name_out && name_cap > 0u) {
        uint32_t k = 0u;
        while (k + 1u < name_cap && k < Z52_LOG_LUT_NAME_CAP && st->slot_names[idx][k] != '\0') {
            name_out[k] = st->slot_names[idx][k];
            k++;
        }
        name_out[k] = '\0';
    }
    return 1;
}

static int32_t log_lut_mgr_import_file(const z52_fs_dir_item_t *item, char drive, uint32_t slot, uint32_t option) {
    (void)option;
    z52_zvl_header_t hdr;
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    z52_video_3dlut_t *dst_v3d = (st->mode == slot)
        ? (z52_video_3dlut_t *)(uintptr_t)Z52_LUT_VIDEO_3D_VA
        : NULL;
    int32_t rc = z52_zvl_import_cube(item, drive, slot, &hdr, dst_v3d);
    if (rc == Z52_CUBE_OK && slot >= Z52_LOG_LUT_USER_MIN && slot <= Z52_LOG_LUT_USER_MAX) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        st->loaded_mask   |= bit;
        st->imported_mask |= bit;
        if (dst_v3d) {
            st->v3d_loaded_slot = slot;
            st->v3d_loaded_crc  = dst_v3d->crc32;
            (void)z52_lv_pipe_bump_lut_gen();
        } else if (st->v3d_loaded_slot == slot) {
            st->v3d_loaded_slot = 0u;
            st->v3d_loaded_crc  = 0u;
        }
        st->slot_crc[idx]  = hdr.va_crc32;
        st->slot_src[idx]  = Z52_LUT_SRC_SD_A;
        st->sd_slot_loaded = 1u;
        st->fit_count++;
        copy_cstr_to_vol(st->slot_names[idx], hdr.name, Z52_LOG_LUT_NAME_CAP);
        copy_cstr_to_vol(st->slot_shorts[idx], hdr.short_name, Z52_LOG_LUT_SHORT_CAP);
        if (st->mode == slot) {
            log_lut_update_active_va(st);
            st->pending_preview = 1u;
            st->hw_va_slot = 0u;
            z52_log_lut_tick();
        }
        __asm__ volatile("dmb ishst" ::: "memory");
    }
    return rc;
}

static int32_t log_lut_mgr_delete_slot(uint32_t slot) {
    if (slot < Z52_LOG_LUT_USER_MIN || slot > Z52_LOG_LUT_USER_MAX) return -1;
    int32_t rc = z52_zvl_delete_slot(slot);
    if (rc != 0) return rc;
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_set_empty_slot(st, slot);
    st->sd_slot_loaded = (st->imported_mask != 0u) ? 1u : 0u;
    if (st->mode == slot) log_lut_select_slot(Z52_LOG_LUT_MODE_OFF);
    return rc;
}

static void log_lut_mgr_prepare(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_scan_slots(st);
}

const z52_asset_mgr_desc_t z52_log_lut_mgr_desc = {
    .import_dir    = "IMPORT\\VIDEO",
    .ext_filter    = ".cube",
    .slot_min      = Z52_LOG_LUT_USER_MIN,
    .slot_max      = Z52_LOG_LUT_USER_MAX,
    .get_slot_info = log_lut_mgr_get_slot_info,
    .import_file   = log_lut_mgr_import_file,
    .delete_slot   = log_lut_mgr_delete_slot,
    .on_prepare    = log_lut_mgr_prepare,
};

/* ---- LiveView HUD (ASSIST) -> (LUT) Icon Selector & Visibility Hooks (Slots 43, 44, 63) ---- */

void z52_log_lut_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    if (!req || !res) return;
    res->bypass_cache = 1u;
    uint32_t hud_st = z52_disp_va_get_lut_hud_state();
    if (hud_st == Z52_LUT_HUD_STOCK) return;
    const uint8_t *png = NULL;
    uint32_t       sz  = 0u;
    if (hud_st == Z52_LUT_HUD_SHOW_FC) {
        if (req->variant == Z52_PNG_VARIANT_SOLID) { png = k_z52_png_fc_solid; sz = (uint32_t)sizeof(k_z52_png_fc_solid); }
        else { png = k_z52_png_fc_outline; sz = (uint32_t)sizeof(k_z52_png_fc_outline); }
    } else if (hud_st == Z52_LUT_HUD_SHOW_LUT) {
        if (req->variant == Z52_PNG_VARIANT_SOLID) { png = k_z52_png_lut_solid; sz = (uint32_t)sizeof(k_z52_png_lut_solid); }
        else { png = k_z52_png_lut_outline; sz = (uint32_t)sizeof(k_z52_png_lut_outline); }
    }
    if (png && sz) {
        res->png_data = png;
        res->png_size = sz;
        res->flags    = FW_PNG_ASSET_FLAGS_GRAY8;
        res->replace  = 1u;
    }
}

void z52_log_lut_assist_vis_set_before(uint64_t *regs) {
    if (!regs) return;
    uint32_t hud_st = z52_disp_va_get_lut_hud_state();
    if (hud_st == Z52_LUT_HUD_STOCK) return;
    regs[1] = 1ULL;
    if ((uint32_t)regs[0] == FW_HUD_SLOT_VIEW_ASSIST_STATE) {
        *(volatile uint8_t *)(uintptr_t)FW_HUD_STATE_ASSIST_VIS_VA = 1u;
    }
}

void z52_log_lut_slot45_commit_before(uint64_t *regs) {
    (void)regs;
    uint32_t hud_st  = z52_disp_va_get_lut_hud_state();
    uint32_t changed = z52_disp_va_consume_lut_hud_dirty();
    if (hud_st == Z52_LUT_HUD_SHOW_LUT || hud_st == Z52_LUT_HUD_SHOW_FC) {
        if (changed != 0u || *(volatile uint8_t *)(uintptr_t)(FW_HUD_SLOT_45_E1_VA + 1u) == 0u) {
            *(volatile uint16_t *)(uintptr_t)FW_HUD_SLOT_45_E0_VA = 0x0101u;
            *(volatile uint16_t *)(uintptr_t)FW_HUD_SLOT_45_E1_VA = 0x0101u;
        }
        z52_disp_va_set_lut_hud_forced(1u);
    } else if (z52_disp_va_get_lut_hud_forced() != 0u || changed != 0u) {
        z52_disp_va_set_lut_hud_forced(0u);
        *(volatile uint8_t *)(uintptr_t)FW_HUD_PREV_G11_VA   = 0xFFu;
        *(volatile uint8_t *)(uintptr_t)FW_HUD_SLOT_45_E0_VA = 1u;
        *(volatile uint8_t *)(uintptr_t)FW_HUD_SLOT_45_E1_VA = 1u;
    }
}

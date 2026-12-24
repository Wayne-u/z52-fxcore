#include "photo_lut.h"
#include "photo_lut_neutral.h"
#include "z52_pc_lut_icon.h"
#include "z52_cube_fit.h"
#include "z52_i18n.h"
#include "z52_isp_mipu.h"
#include "z52_lv_pipe.h"
#include "z52_mem.h"
#include "z52_osd.h"
#include "z52_ui_kit.h"

/* Pure-RO Layer-3 16-Slot Photo 3D LUT (Pure 2A Hardware MIPU + Native Neutral Stage-0).
 * All 16 slots are user-managed .ZPL files imported in-camera from SD:/IMPORT/PHOTO .cube
 * into SD:/Z52/LIB/PHOTO/S01.ZPL..S16.ZPL. No built-in presets, no legacy .ZPLUT scanning.
 */

static inline void photo_lut_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static void copy_str_vol(volatile char *dst, uint32_t cap, const char *src) {
    uint32_t i = 0u;
    if (src) {
        while (i + 1u < cap && src[i] != '\0') {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) dst[i++] = '\0';
}

static void photo_lut_set_empty_slot(volatile z52_photo_lut_state_t *st, uint32_t slot) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) return;
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->loaded_mask   &= ~bit;
    st->imported_mask &= ~bit;
    st->slot_crc[idx]  = 0u;
    st->slot_src[idx]  = Z52_LUT_SRC_NONE;

    char shrt[8], num[8];
    z52_ui_strlcpy(shrt, "S", sizeof(shrt));
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(shrt, num, sizeof(shrt));
    copy_str_vol(st->slot_names[idx], Z52_PHOTO_LUT_NAME_CAP, "");
    copy_str_vol(st->slot_shorts[idx], Z52_PHOTO_LUT_SHORT_CAP, shrt);
}

static void photo_lut_init_if_needed(volatile z52_photo_lut_state_t *st) {
    if (st->magic == Z52_PHOTO_LUT_MAGIC && st->version == Z52_PHOTO_LUT_VERSION) return;
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_photo_lut_state_t); i++) raw[i] = 0u;

    st->version       = Z52_PHOTO_LUT_VERSION;
    st->mode          = Z52_PHOTO_LUT_MODE_OFF;
    st->active_disp   = 0xFFFFFFFFu;
    st->last_mode     = Z52_PHOTO_LUT_MODE_OFF;
    st->strength      = Z52_PHOTO_LUT_STRENGTH_100;
    st->last_strength = Z52_PHOTO_LUT_STRENGTH_100;
    for (uint32_t s = 1u; s <= Z52_PHOTO_LUT_SLOTS; s++) {
        photo_lut_set_empty_slot(st, s);
    }
    photo_lut_dmb_ishst();
    st->magic = Z52_PHOTO_LUT_MAGIC;
}

static inline uint32_t photo_lut_strength_to_persist(uint32_t s) {
    return (s <= Z52_PHOTO_LUT_STRENGTH_MAX) ? ((s + 1u) & 3u) : 0u;
}

static inline uint32_t photo_lut_strength_from_persist(uint32_t enc) {
    return (enc + 3u) & 3u;
}

static void photo_lut_sync_from_persist(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (st->persist_loaded) return;

    int any_ok = 0;
    uint32_t m = Z52_PHOTO_LUT_MODE_OFF;
    int st_slot = z52_setting_read_photo_lut_slot(&m);
    if (st_slot == Z52_SETTING_STATUS_VALID || st_slot == Z52_SETTING_STATUS_OUT_OF_RANGE) {
        st->mode     = m;
        st->tick_div = 0u;
        any_ok       = 1;
        if (m != Z52_PHOTO_LUT_MODE_OFF) z52_gate_arm_from_menu();
    }

    uint32_t enc = 0u;
    if (z52_setting_read_photo_lut_strength(&enc) == Z52_SETTING_STATUS_VALID) {
        uint32_t s   = photo_lut_strength_from_persist(enc);
        st->strength      = s;
        st->last_strength = s;
        st->tick_div      = 0u;
        any_ok            = 1;
    }

    if (any_ok) {
        st->persist_loaded = 1u;
        photo_lut_dmb_ishst();
    }
}

static void photo_lut_scan_slots(volatile z52_photo_lut_state_t *st) {
    uint32_t vfs_gen = z52_lut_vfs_generation();
    for (uint32_t slot = 1u; slot <= Z52_PHOTO_LUT_SLOTS; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_zpl_header_t hdr;
        z52_mipu_grade_t *grades = z52_photo_lut_slot_grades(slot);
        int32_t rc = z52_zpl_load_slot(slot, &hdr, grades);
        if (rc == Z52_CUBE_OK) {
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            st->slot_crc[idx]  = hdr.payload_crc32;
            st->slot_src[idx]  = Z52_LUT_SRC_SD_A;
            copy_str_vol(st->slot_names[idx], Z52_PHOTO_LUT_NAME_CAP, hdr.name);
            copy_str_vol(st->slot_shorts[idx], Z52_PHOTO_LUT_SHORT_CAP, hdr.short_name);
        } else {
            if (rc != Z52_CUBE_ERR_OPEN) st->load_errors++;
            photo_lut_set_empty_slot(st, slot);
        }
    }
    st->last_vfs_gen = vfs_gen;
    st->scan_done    = 1u;
    st->rescan_req   = 0u;
    st->tick_div     = 0u;
    photo_lut_dmb_ishst();
}

static const z52_mipu_grade_t *photo_lut_get_grade(
    volatile const z52_photo_lut_state_t *st, uint32_t mode, uint32_t strength) {
    if (mode < 1u || mode > Z52_PHOTO_LUT_SLOTS) return NULL;
    if ((st->loaded_mask & (1u << (mode - 1u))) == 0u) return NULL;
    if (strength > Z52_PHOTO_LUT_STRENGTH_MAX) strength = Z52_PHOTO_LUT_STRENGTH_100;
    const z52_mipu_grade_t *grades = z52_photo_lut_slot_grades(mode);
    if (!grades) return NULL;
    const z52_mipu_grade_t *g = &grades[strength];
    if ((g->flags & Z52_MIPU_GRADE_VALID) == 0u) return NULL;
    return g;
}

static void photo_lut_publish_grade(volatile z52_photo_lut_state_t *st, uint32_t mode, uint32_t strength) {
    const z52_mipu_grade_t *grade = photo_lut_get_grade(st, mode, strength);
    if (grade != NULL) {
        uint32_t grade_key = (z52_lv_pipe_get_lut_gen() << 2) | (strength & 3u);
        z52_isp_mipu_set_native_pc(k_z52_neutral_recipe, NULL);
        z52_isp_mipu_set_base_profile(Z52_MIPU_BASE_NEUTRAL);
        z52_isp_mipu_set_grade(grade, grade_key, Z52_MIPU_SHOOT_PHOTO_ONLY);
    } else {
        z52_isp_mipu_clear();
    }
}

void z52_photo_lut_tick(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();

    if (!z52_feature_enabled(Z52_FEAT_PHOTO_LUT)) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->osd_painted = 0u;
        return;
    }

    z52_ui_ensure_asset_dirs(1u << 1, "IMPORT\\PHOTO", "Z52\\LIB\\PHOTO");

    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (!z52_fs_is_recording_active() &&
        (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
         (st->scan_done == 0u && st->mode >= 1u && z52_fs_is_mounted()))) {
        photo_lut_scan_slots(st);
    }

    uint32_t mode = st->mode;
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
        st->mode = mode;
    }
    uint32_t strength = st->strength;
    if (strength > Z52_PHOTO_LUT_STRENGTH_MAX) {
        strength = Z52_PHOTO_LUT_STRENGTH_100;
        st->strength = strength;
    }

    if (mode == Z52_PHOTO_LUT_MODE_OFF) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->osd_painted = 0u;
        st->last_mode   = mode;
        return;
    }

    if (mode != st->last_mode || strength != st->last_strength ||
        z52_isp_mipu_ram()->active == 0u) {
        st->last_mode     = mode;
        st->last_strength = strength;
        (void)z52_lv_pipe_bump_lut_gen();
        photo_lut_publish_grade(st, mode, strength);
    }
}

void z52_photo_lut_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_LUT_MODE_MAX) mode = Z52_PHOTO_LUT_MODE_OFF;
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    if (mode >= 1u && (st->loaded_mask & (1u << (mode - 1u))) == 0u) {
        return; /* Ignore empty slot */
    }

    st->persist_loaded = 1u;
    st->mode           = mode;
    st->last_mode      = mode;
    st->tick_div       = 0u;
    (void)z52_lv_pipe_bump_lut_gen();

    if (mode == Z52_PHOTO_LUT_MODE_OFF) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->osd_painted = 0u;
    } else {
        z52_gate_arm_from_menu();
        uint32_t strength = st->strength;
        if (strength > Z52_PHOTO_LUT_STRENGTH_MAX) strength = Z52_PHOTO_LUT_STRENGTH_100;
        photo_lut_publish_grade(st, mode, strength);
    }
    photo_lut_dmb_ishst();

    (void)z52_setting_set_photo_lut_slot(mode);
    st->persist_saves++;
}

/* ---- 16-Slot Scrolling Selector ---- */

static uint32_t photo_lut_pager_active(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    return (st->mode <= Z52_PHOTO_LUT_MODE_MAX) ? st->mode : 0u;
}

static void photo_lut_pager_format(uint32_t item_idx, char *out, uint32_t cap) {
    if (item_idx == 0u) {
        z52_ui_strlcpy(out, (z52_ui_effective_lang() == FW_LANG_ZH) ? "关闭" : "OFF", cap);
        return;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    char num[8];
    z52_ui_fmt_u32(num, sizeof(num), item_idx, 2u);
    z52_ui_strlcpy(out, num, cap);
    z52_ui_strlcat(out, ": ", cap);
    uint32_t idx = item_idx - 1u;
    if ((st->loaded_mask & (1u << idx)) != 0u && st->slot_names[idx][0] != '\0') {
        char tmp[Z52_PHOTO_LUT_NAME_CAP];
        for (uint32_t k = 0u; k < Z52_PHOTO_LUT_NAME_CAP; k++) tmp[k] = st->slot_names[idx][k];
        tmp[Z52_PHOTO_LUT_NAME_CAP - 1u] = '\0';
        z52_ui_strlcat(out, tmp, cap);
    } else {
        out[0] = 0;
    }
}

static const z52_ui_pager_desc_t k_photo_lut_pager = {
    .total_items = Z52_PHOTO_LUT_SLOTS + 1u,
    .get_active  = photo_lut_pager_active,
    .on_select   = z52_photo_lut_menu_pick,
    .format_item = photo_lut_pager_format,
};

uint32_t z52_photo_lut_menu_get(void) {
    uint32_t m = photo_lut_pager_active();
    return m;
}

void z52_photo_lut_menu_on_open(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    photo_lut_scan_slots(st);
    z52_ui_pager_open(&k_photo_lut_pager);
}

void z52_photo_lut_select_slot(uint32_t row) {
    z52_ui_pager_pick(&k_photo_lut_pager, row);
}

const char *z52_photo_lut_menu_option_label(uint32_t row) {
    return z52_ui_pager_row_label(&k_photo_lut_pager, row);
}

const char *z52_photo_lut_menu_short_label(uint32_t idx) {
    (void)idx;
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    uint32_t m = st->mode;
    if (m == 0u) return (z52_ui_effective_lang() == FW_LANG_ZH) ? "关" : "OFF";
    if (!st->scan_done) photo_lut_scan_slots(st);
    if (m <= Z52_PHOTO_LUT_SLOTS) {
        const char *p = (const char *)(uintptr_t)&st->slot_shorts[m - 1u][0];
        if (p[0] != '\0') return p;
    }
    return "LUT";
}

/* ---- Strength Menu ---- */

uint32_t z52_photo_lut_strength_menu_get(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    uint32_t s = st->strength;
    return (s <= Z52_PHOTO_LUT_STRENGTH_MAX) ? s : Z52_PHOTO_LUT_STRENGTH_100;
}

void z52_photo_lut_strength_menu_pick(uint32_t idx) {
    if (idx > Z52_PHOTO_LUT_STRENGTH_MAX) idx = Z52_PHOTO_LUT_STRENGTH_100;
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    st->persist_loaded = 1u;
    st->strength       = idx;
    st->last_strength  = idx;
    st->tick_div       = 0u;
    (void)z52_lv_pipe_bump_lut_gen();
    if (st->mode != Z52_PHOTO_LUT_MODE_OFF) {
        photo_lut_publish_grade(st, st->mode, idx);
    }
    photo_lut_dmb_ishst();
    (void)z52_setting_set_photo_lut_strength(photo_lut_strength_to_persist(idx));
    st->persist_saves++;
}

/* ---- Asset Manager for "Import Photo LUT" ---- */

static int photo_lut_mgr_get_slot_info(uint32_t slot, char *name_out, uint32_t name_cap) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) return 0;
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (st->scan_done == 0u && !z52_fs_is_recording_active() && z52_fs_is_mounted()) {
        photo_lut_scan_slots(st);
    }
    uint32_t idx = slot - 1u;
    if ((st->loaded_mask & (1u << idx)) == 0u) return 0;
    if (name_out && name_cap > 0u) {
        uint32_t k = 0u;
        while (k + 1u < name_cap && k < Z52_PHOTO_LUT_NAME_CAP && st->slot_names[idx][k] != '\0') {
            name_out[k] = st->slot_names[idx][k];
            k++;
        }
        name_out[k] = '\0';
    }
    return 1;
}

static int32_t photo_lut_mgr_import_file(const z52_fs_dir_item_t *item, char drive, uint32_t slot, uint32_t option) {
    (void)option;
    z52_zpl_header_t hdr;
    z52_mipu_grade_t *grades = z52_photo_lut_slot_grades(slot);
    int32_t rc = z52_zpl_import_cube(item, drive, slot, &hdr, grades);
    if (rc == Z52_CUBE_OK && slot >= 1u && slot <= Z52_PHOTO_LUT_SLOTS) {
        volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        st->loaded_mask   |= bit;
        st->imported_mask |= bit;
        st->slot_crc[idx]  = hdr.payload_crc32;
        st->slot_src[idx]  = Z52_LUT_SRC_SD_A;
        copy_str_vol(st->slot_names[idx], Z52_PHOTO_LUT_NAME_CAP, hdr.name);
        copy_str_vol(st->slot_shorts[idx], Z52_PHOTO_LUT_SHORT_CAP, hdr.short_name);
        if (st->mode == slot) {
            (void)z52_lv_pipe_bump_lut_gen();
            photo_lut_publish_grade(st, slot, st->strength);
        }
        photo_lut_dmb_ishst();
    }
    return rc;
}

static int32_t photo_lut_mgr_delete_slot(uint32_t slot) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) return -1;
    int32_t rc = z52_zpl_delete_slot(slot);
    if (rc != 0) return rc;
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_set_empty_slot(st, slot);
    if (st->mode == slot) {
        z52_photo_lut_menu_pick(Z52_PHOTO_LUT_MODE_OFF);
    }
    return rc;
}

static void photo_lut_mgr_prepare(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_scan_slots(st);
}

const z52_asset_mgr_desc_t z52_photo_lut_mgr_desc = {
    .import_dir    = "IMPORT\\PHOTO",
    .ext_filter    = ".cube",
    .slot_min      = 1u,
    .slot_max      = Z52_PHOTO_LUT_SLOTS,
    .get_slot_info = photo_lut_mgr_get_slot_info,
    .import_file   = photo_lut_mgr_import_file,
    .delete_slot   = photo_lut_mgr_delete_slot,
    .on_prepare    = photo_lut_mgr_prepare,
};

/* ---- LiveView HUD Picture Control -> [PC] LUT Icon Selector (Slot 43 common PNG service) ---- */

void z52_photo_lut_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res) {
    if (!req || !res) return;
    res->bypass_cache = 1u;

    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    if (shoot_mode != 0u) return;
    volatile z52_isp_mipu_ram_t *mipu = z52_isp_mipu_ram();
    if (mipu->magic != Z52_ISP_MIPU_MAGIC || mipu->active == 0u) return;

    int is_solid = (req->variant == Z52_PNG_VARIANT_SOLID);
    res->png_data = is_solid ? k_z52_png_pc_lut_solid : k_z52_png_pc_lut_outline;
    res->png_size = is_solid ? (uint32_t)sizeof(k_z52_png_pc_lut_solid)
                             : (uint32_t)sizeof(k_z52_png_pc_lut_outline);
    res->flags    = FW_PNG_ASSET_FLAGS_GRAY8;
    res->replace  = 1u;
}

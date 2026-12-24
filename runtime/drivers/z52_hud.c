#include "z52_hud.h"

void z52_ui_set_menu_item_disabled(void *window, uint32_t item_id, uint32_t disabled) {
    if (!window) {
        return;
    }
#ifdef Z52_STILL_HOST_TEST
    z52_ui_host_set_item_disabled(window, item_id, disabled ? 1u : 0u);
#else
    fw_menu_set_item_disabled(window, item_id, disabled ? 1u : 0u);
#endif
}

void z52_ui_set_menu_item_hidden(void *window, uint32_t item_id, uint32_t hide) {
    if (!window) {
        return;
    }
#ifdef Z52_STILL_HOST_TEST
    z52_ui_host_set_item_hidden(window, item_id, hide ? 1u : 0u);
#else
    int32_t row = fw_row_index(window, item_id);
    if (row >= 0) {
        fw_hide_row(window, (uint32_t)row, hide ? 1u : 0u);
    }
#endif
}

static const uint16_t k_qual_02d_items[13] = {
    FW_QUAL_ITEM_RAW_FINE_STAR,
    FW_QUAL_ITEM_RAW_FINE,
    FW_QUAL_ITEM_RAW_NORM_STAR,
    FW_QUAL_ITEM_RAW_NORM,
    FW_QUAL_ITEM_RAW_BASIC_STAR,
    FW_QUAL_ITEM_RAW_BASIC,
    FW_QUAL_ITEM_RAW,
    FW_QUAL_ITEM_FINE_STAR,
    FW_QUAL_ITEM_FINE,
    FW_QUAL_ITEM_NORM_STAR,
    FW_QUAL_ITEM_NORM,
    FW_QUAL_ITEM_BASIC_STAR,
    FW_QUAL_ITEM_BASIC,
};

void z52_ui_apply_qual_menu_mask(void *window, uint32_t enabled_mask) {
    if (!window) {
        return;
    }
    for (uint32_t i = 0u; i < 13u; i++) {
        uint32_t disabled = ((enabled_mask & (1u << i)) != 0u) ? 0u : 1u;
        z52_ui_set_menu_item_disabled(window, (uint32_t)k_qual_02d_items[i], disabled);
    }
}

void z52_ui_hide_qual_menu_mask(void *window, uint32_t visible_mask) {
    if (!window) {
        return;
    }
    for (uint32_t i = 0u; i < 13u; i++) {
        uint32_t hide = ((visible_mask & (1u << i)) != 0u) ? 0u : 1u;
        z52_ui_set_menu_item_hidden(window, (uint32_t)k_qual_02d_items[i], hide);
    }
}

void z52_ui_restore_qual_menu_jpeg_rows(void *window) {
    if (!window) {
        return;
    }
    static const uint16_t k_jpg_items[6] = {
        FW_QUAL_ITEM_FINE_STAR,
        FW_QUAL_ITEM_FINE,
        FW_QUAL_ITEM_NORM_STAR,
        FW_QUAL_ITEM_NORM,
        FW_QUAL_ITEM_BASIC_STAR,
        FW_QUAL_ITEM_BASIC,
    };
    for (uint32_t i = 0u; i < 6u; i++) {
        z52_ui_set_menu_item_disabled(window, (uint32_t)k_jpg_items[i], 0u);
    }
}

void z52_ui_imenu_apply_qual_mask(uint64_t *regs, uint32_t enabled_mask) {
    if (!regs) {
        return;
    }
    uint32_t idx = (uint32_t)regs[0];
    if (idx > FW_IMENU_QUAL_IDX_MAX) {
        return;
    }
    if ((enabled_mask & (1u << idx)) == 0u) {
        regs[0] = 1ULL;
        regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
    }
}

uint32_t z52_ui_map_normal_qual_pref_idx(uint32_t user_qual_mode) {
    if (user_qual_mode == FW_STILL_MODE_RAW_JPG) {
        return FW_QUAL_PREF_IDX_RAW_NORM;
    }
    if (user_qual_mode == FW_STILL_MODE_RAW) {
        return FW_QUAL_PREF_IDX_RAW;
    }
    return FW_QUAL_PREF_IDX_NORM;
}

uint32_t z52_hud_map_normal_qual_prop(uint32_t user_qual_mode) {
    if (user_qual_mode == FW_STILL_MODE_RAW_JPG) {
        return FW_LV_HUD_QUAL_RAW_NORM;
    }
    if (user_qual_mode == FW_STILL_MODE_RAW) {
        return FW_LV_HUD_QUAL_RAW;
    }
    return FW_LV_HUD_QUAL_NORM;
}

uint32_t z52_hud_map_eff_qual_prop(uint32_t eff_qual, uint32_t eff_jpg_qual) {
    if (eff_qual == FW_STILL_MODE_RAW_JPG) {
        return (eff_jpg_qual < 3u) ? eff_jpg_qual : FW_LV_HUD_QUAL_RAW_NORM;
    }
    if (eff_qual == FW_STILL_MODE_RAW) {
        return FW_LV_HUD_QUAL_RAW;
    }
    if (eff_qual == 2u) {
        return FW_LV_HUD_QUAL_TIFF;
    }
    if (eff_qual == FW_STILL_MODE_JPG) {
        return (eff_jpg_qual < 3u) ? (eff_jpg_qual + 5u) : FW_LV_HUD_QUAL_NORM;
    }
    return FW_LV_HUD_QUAL_NORM;
}

int z52_hud_sync_prop_u32(uint32_t prop_id, uint32_t desired_val) {
    if (fw_prop_get_u32(prop_id) == desired_val) {
        return 0;
    }
#ifdef Z52_STILL_HOST_TEST
    z52_hud_host_prop_set(prop_id, desired_val);
#else
    fw_prop_set(prop_id, desired_val);
#endif
    return 1;
}

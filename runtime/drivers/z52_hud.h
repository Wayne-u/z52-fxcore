#ifndef Z52_HUD_H
#define Z52_HUD_H

#include <stdint.h>
#include "fw_api.h"
#include "z52_loader_api.h"

/*
 * Layer 2: Reusable Nikon Z5 II (C1.20) LiveView HUD & Native UI Graying Helpers.
 *
 * Constraints:
 *   - Pure read-only (.data = 0 B, .bss = 0 B, zero .data.rel.ro, zero libc/libm).
 *   - Zero hardcoded target addresses (all VAs/item IDs/icon codes come from Layer 1 z52_hud_addrs.h).
 *   - NEVER linked into the resident flash-once Loader; linked only by features that use it.
 */

/* Unified 13-bit Image Quality bitmask (bit index == i-menu index 0..12, mapped to 0x02D item IDs) */
#define Z52_QUAL_MASK_RAW_FINE_STAR   (1u << FW_IMENU_QUAL_IDX_RAW_FINE_S)
#define Z52_QUAL_MASK_RAW_FINE        (1u << FW_IMENU_QUAL_IDX_RAW_FINE)
#define Z52_QUAL_MASK_RAW_NORM_STAR   (1u << FW_IMENU_QUAL_IDX_RAW_NORM_S)
#define Z52_QUAL_MASK_RAW_NORM        (1u << FW_IMENU_QUAL_IDX_RAW_NORM)
#define Z52_QUAL_MASK_RAW_BASIC_STAR  (1u << FW_IMENU_QUAL_IDX_RAW_BASIC_S)
#define Z52_QUAL_MASK_RAW_BASIC       (1u << FW_IMENU_QUAL_IDX_RAW_BASIC)
#define Z52_QUAL_MASK_RAW             (1u << FW_IMENU_QUAL_IDX_RAW)
#define Z52_QUAL_MASK_FINE_STAR       (1u << FW_IMENU_QUAL_IDX_FINE_S)
#define Z52_QUAL_MASK_FINE            (1u << FW_IMENU_QUAL_IDX_FINE)
#define Z52_QUAL_MASK_NORM_STAR       (1u << FW_IMENU_QUAL_IDX_NORM_S)
#define Z52_QUAL_MASK_NORM            (1u << FW_IMENU_QUAL_IDX_NORM)
#define Z52_QUAL_MASK_BASIC_STAR      (1u << FW_IMENU_QUAL_IDX_BASIC_S)
#define Z52_QUAL_MASK_BASIC           (1u << FW_IMENU_QUAL_IDX_BASIC)
#define Z52_QUAL_MASK_ALL             0x1FFFu

/* Formats actually supported by HSFC+ C15/C30 (Normal JPEG + HE RAW) */
#define Z52_QUAL_MASK_HSFC_NORMAL     (Z52_QUAL_MASK_RAW_NORM | Z52_QUAL_MASK_RAW | Z52_QUAL_MASK_NORM)

/* Check if Slot 37 (flag_pred_eval) is evaluating pred_id inside flag_preds_va */
static inline int z52_ui_flag_pred_matches(
    const uint64_t *regs, uint64_t flag_preds_va, uint32_t pred_id
) {
    return (regs != (const uint64_t *)0 &&
            regs[25] == flag_preds_va &&
            (uint32_t)regs[22] == pred_id) ? 1 : 0;
}

/* Request Slot 37 (flag_pred_eval) b_cond_skip to bypass the current predicate (treat as 0 / allowed) */
static inline void z52_ui_flag_pred_skip(uint64_t *regs) {
    if (regs != (uint64_t *)0) {
        regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
    }
}

/* Wrapper around fw_menu_set_item_disabled (0x403BC6A8); mockable under Z52_STILL_HOST_TEST */
void z52_ui_set_menu_item_disabled(void *window, uint32_t item_id, uint32_t disabled);

/* Wrapper around fw_row_index (0x403BA0A8) + fw_hide_row (0x403BCB68); mockable under Z52_STILL_HOST_TEST */
void z52_ui_set_menu_item_hidden(void *window, uint32_t item_id, uint32_t hide);

/* Apply 13-bit enabled_mask to all 13 visible rows of Photo Shooting Menu -> Image Quality (0x02D).
 * Bit = 1 -> enabled (disabled=0); bit = 0 -> grayed out (disabled=1). */
void z52_ui_apply_qual_menu_mask(void *window, uint32_t enabled_mask);

/* Hide/show all 13 visible rows of Image Quality (0x02D) according to 13-bit visible_mask.
 * Bit = 1 -> visible (hide=0); bit = 0 -> removed from list (hide=1). */
void z52_ui_hide_qual_menu_mask(void *window, uint32_t visible_mask);

/* Ensure the 6 JPEG-only rows of 0x02D (which stock 0x405EEFC8 never resets) are enabled (disabled=0). */
void z52_ui_restore_qual_menu_jpeg_rows(void *window);

/* Apply 13-bit enabled_mask inside Slot 39/40 (imenu_qual_lcd / imenu_qual_evf) b_cond_skip hook.
 * If idx (regs[0]) is in 0..12 and bit idx is 0, sets regs[0]=1 (disabled) and skip=1. */
void z52_ui_imenu_apply_qual_mask(uint64_t *regs, uint32_t enabled_mask);

/* Map user normal quality preference (0x06000502: 0=RAW+JPG, 1=RAW, 3=JPG) to Photo Menu (0x01A)
 * right-hand label & 0x02D cursor index (3=RAW+N, 13=RAW, 9=NORM). */
uint32_t z52_ui_map_normal_qual_pref_idx(uint32_t user_qual_mode);

/* Map user normal quality preference (0x06000502: 0=RAW+JPG, 1=RAW, 3=JPG) to LiveView HUD
 * property 0x2403 value for HSFC+ Normal-JPEG modes (1=RAW+N, 3=RAW, 6=NORM). */
uint32_t z52_hud_map_normal_qual_prop(uint32_t user_qual_mode);

/* Map stock effective quality properties (0x201A file mode, 0x2019 JPEG quality) to LiveView HUD
 * property 0x2403 value (exact mirror of stock 0x406B1054). */
uint32_t z52_hud_map_eff_qual_prop(uint32_t eff_qual, uint32_t eff_jpg_qual);

/* Reusable HUD property sync: writes prop_id via fw_prop_set only when current value differs.
 * Returns 1 if a write was issued, 0 if already equal. */
int z52_hud_sync_prop_u32(uint32_t prop_id, uint32_t desired_val);

#ifdef Z52_STILL_HOST_TEST
extern void z52_ui_host_set_item_disabled(void *window, uint32_t item_id, uint32_t disabled);
extern void z52_ui_host_set_item_hidden(void *window, uint32_t item_id, uint32_t hide);
extern void z52_hud_host_prop_set(uint32_t prop_id, uint32_t val);
#endif

#endif /* Z52_HUD_H */

#include "nraw_internal.h"
#include "z52_menu_kit.h"
#include "z52_nraw_vft_fsfr_gen.h"

/* ---- Native Video Menu callbacks ---- */

uint32_t z52_nraw_quality_menu_get(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    return (st->quality_mode <= Z52_NRAW_QUAL_FINE_20) ? st->quality_mode : 0u;
}

void z52_nraw_quality_menu_pick(uint32_t mode) {
    if (mode > Z52_NRAW_QUAL_FINE_20) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    st->quality_mode = mode;
    if (mode != Z52_NRAW_QUAL_NORMAL_15) {
        z52_gate_arm_from_menu();
    }
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    if (!z52_setting_try_set_nraw_opengate_quality(mode)) {
        st->persist_failures++;
    }
    z52_nraw_opengate_tick();
}

/* Ordered bitrate steps (0=0.8 .. 3=2.0 bpp) mapped to SNOR enum values (0=NORM, 1=BASC, 2=LOW, 3=FINE) */
static const uint8_t k_nraw_step_to_mode[4] = {
    Z52_NRAW_QUAL_LOW_08,
    Z52_NRAW_QUAL_BASIC_10,
    Z52_NRAW_QUAL_NORMAL_15,
    Z52_NRAW_QUAL_FINE_20,
};

static const uint8_t k_nraw_mode_to_step[4] = {
    2u, /* Z52_NRAW_QUAL_NORMAL_15 -> step 2 (3/4) */
    1u, /* Z52_NRAW_QUAL_BASIC_10  -> step 1 (2/4) */
    0u, /* Z52_NRAW_QUAL_LOW_08    -> step 0 (1/4) */
    3u, /* Z52_NRAW_QUAL_FINE_20   -> step 3 (4/4) */
};

uint32_t z52_nraw_quality_step_get(void) {
    return (uint32_t)k_nraw_mode_to_step[z52_nraw_quality_menu_get() & 3u];
}

void z52_nraw_quality_step_set(uint32_t step) {
    z52_nraw_quality_menu_pick((uint32_t)k_nraw_step_to_mode[step & 3u]);
}

uint32_t z52_nraw_format_menu_get(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    return (st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG) ? st->format_mode : 0u;
}

void z52_nraw_format_menu_pick(uint32_t mode) {
    if (mode > Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    /* Manual selection wins over deferred restore. */
    __atomic_store_n(&st->restore_checked, 1u, __ATOMIC_RELEASE);
    st->format_mode = mode;
    if (mode != Z52_NRAW_FMT_4K_16_9) {
        z52_gate_arm_from_menu();
    }
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    /* The save snapshot is not the bank retained on a quick power cycle.
     * Publish the rate tag in the live bank too, even for a rate-only edit. */
    int dirty = 0;
    uint32_t tag = og_restore_tag(mode, rd32(FW_OG_NRAW_RATE_VA));
    int tagged = z52_setting_try_stage_nraw_opengate_restore_tag(tag, &dirty);
    if (!z52_setting_try_flush_nraw_opengate_format(mode, dirty) || !tagged) {
        st->persist_failures++;
    }
    z52_nraw_opengate_tick();
}

/* ---- Native Frame size/frame rate (0x113) integration (z63patch-style unified list) ---- */

static void show_and_enable_item(void *window, uint32_t item_id, uint32_t hide) {
    int32_t ridx = fw_row_index(window, item_id);
    if (ridx >= 0) {
        fw_hide_row(window, (uint32_t)ridx, hide);
    }
    if (!hide) {
        void *rw = fw_widget_find(item_id, (uint8_t *)window + 0x18);
        if (rw) {
            fw_widget_set_enabled(rw, 1u);
        }
    }
}

static const char *const k_fsfr_labels[9] = {
    "[FX 3:2] 6048x4032;  30p",
    "[FX 3:2] 6048x4032;  25p",
    "[FX 3:2] 6048x4032;  24p",
    "[FX] 6048x3402;  30p",
    "[FX] 6048x3402;  25p",
    "[FX] 6048x3402;  24p",
    "[FX 3:2] 4032x2688;  30p",
    "[FX 3:2] 4032x2688;  25p",
    "[FX 3:2] 4032x2688;  24p",
};

static uint32_t fsfr_slot_for_idx(uint32_t i) {
    if (i < 3u) return Z52_SLOT_FSFR_32_BASE + i;
    if (i < 6u) return Z52_SLOT_FSFR_6K_BASE + (i - 3u);
    return Z52_SLOT_FSFR_32_BASE + (i - 3u);
}

uint64_t z52_fsfr_entry(void *window) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    st->fsfr_entry_cnt++;

    uint32_t vft = fw_prop_get(FW_PROP_VIDEO_FILE_TYPE);
    if (vft == Z52_VIDEO_FILE_TYPE_NRAW) {
        for (uint32_t i = 0u; i < 9u; i++) {
            z52_menu_set_label(k_fsfr_labels[i], fsfr_slot_for_idx(i));
        }
    }

    uint64_t ret = fw_fsfr_entry(window);
    if (vft != Z52_VIDEO_FILE_TYPE_NRAW) {
        return ret;
    }

    /* Unhide & bind the 9 custom-labeled FX rows:
     *   0x2FEE..0x2FF0 (6K 3:2 OpenGate), 0x305E..0x3060 (6K 16:9), 0x2FF5..0x2FF7 (4K 3:2 OpenGate).
     *   Stock 4K 16:9 (0x3063..0x3065) and DX 4K (0x3066..0x306C) remain natively visible. */
    static const uint32_t k_fsfr_items[9] = {
        0x2FEEu, 0x2FEFu, 0x2FF0u,
        0x305Eu, 0x305Fu, 0x3060u,
        0x2FF5u, 0x2FF6u, 0x2FF7u,
    };
    for (uint32_t i = 0u; i < 9u; i++) {
        show_and_enable_item(window, k_fsfr_items[i], 0u);
        void *rw = fw_widget_find(k_fsfr_items[i], (uint8_t *)window + 0x18);
        if (rw) {
            z52_menu_bind_utf8(rw, fsfr_slot_for_idx(i));
        }
    }

    /* When an [FX 3:2] OpenGate format is active, move the stock checkmark & cursor
     * from the 16:9 twin row onto the matching [FX 3:2] twin row (matches z63patch ENT). */
    uint32_t fmt  = z52_nraw_format_menu_get();
    uint32_t sz   = fw_prop_get(FW_PROP_NRAW_SIZE);
    uint32_t rate = fw_prop_get(FW_PROP_NRAW_RATE);
    if (rate >= 6u && rate <= 8u) {
        uint32_t ridx = rate - 6u; /* 0=30p, 1=25p, 2=24p */
        if (sz == 6u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            fw_set_mark(window, 0x305Eu + ridx, 0u);
            if (fw_entry_guard() != 1u) {
                fw_set_cursor(window, 0x2FEEu + ridx);
            }
            fw_set_mark(window, 0x2FEEu + ridx, 1u);
        } else if (sz == 4u && fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            fw_set_mark(window, 0x3063u + ridx, 0u);
            if (fw_entry_guard() != 1u) {
                fw_set_cursor(window, 0x2FF5u + ridx);
            }
            fw_set_mark(window, 0x2FF5u + ridx, 1u);
        }
    }
    return ret;
}

void z52_fsfr_pick_nraw(void *nav) {
    if (!nav) {
        return;
    }
    struct z52_nav *n = (struct z52_nav *)nav;
    if (!n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint32_t row = (uint32_t)rd16(w + 0x32ULL) + (uint32_t)rd16(w + 0x58ULL);

    uint32_t next_fmt = Z52_NRAW_FMT_4K_16_9;
    if (row >= 70u && row <= 72u) {
        next_fmt = Z52_NRAW_FMT_6K_3_2_OG;  /* [FX 3:2] 6048x4032; 30/25/24p (size=6) */
    } else if (row >= 75u && row <= 77u) {
        next_fmt = Z52_NRAW_FMT_6K_16_9;    /* [FX]     6048x3402; 30/25/24p (size=6) */
    } else if (row >= 82u && row <= 84u) {
        next_fmt = Z52_NRAW_FMT_4K_3_2_OG;  /* [FX 3:2] 4032x2688; 30/25/24p (size=4) */
    } else {
        next_fmt = Z52_NRAW_FMT_4K_16_9;    /* [FX] 4K 16:9 (87..89) or [DX] 4K (95..101) */
    }

    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    z52_nraw_og_init_if_needed(st);
    z52_nraw_og_sync_from_persist(st);
    if (next_fmt != Z52_NRAW_FMT_4K_16_9) z52_gate_arm_from_menu();
    /* Cancel deferred restore before the stock OK handler. */
    __atomic_store_n(&st->restore_checked, 1u, __ATOMIC_RELEASE);
    st->pending_format = next_fmt + 1u;
    __asm__ volatile("dmb ish" ::: "memory");
    fw_fsfr_ok(nav);
    st->format_mode = next_fmt;
    st->pending_format = 0u;
    z52_nraw_format_menu_pick(next_fmt);
}


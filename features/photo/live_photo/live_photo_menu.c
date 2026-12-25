#include "live_photo_internal.h"
#include "z52_settings_gen.h"

/* ---- Periodic tick & Declarative Panel Menu callbacks ---- */
void z52_live_photo_tick(void) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
        /* Always spawn mux_task on boot so Stage 3A/3B/3C stays alive in Playback
         * (periodic_tick 0x41013668 only fires in LiveView, NOT in Playback/Menu). */
        if (st->mode != Z52_LIVE_MODE_OFF) {
            z52_lp_ensure_worker(st);
        } else {
            z52_lp_ensure_mux_task(st);
        }
    }
    z52_lp_update_badge(st);
    z52_lp_pb_tick(st);
}

uint32_t z52_live_photo_menu_get(void) {
    return z52_lp_init_if_needed()->mode;
}

void z52_live_photo_menu_pick(uint32_t idx) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (idx > Z52_LIVE_MODE_BOTH) idx = Z52_LIVE_MODE_OFF;
    st->mode = idx;
    z52_setting_set_live_photo_mode((uint8_t)idx);
    if (idx != Z52_LIVE_MODE_OFF) {
        z52_gate_arm_from_menu();
        z52_lp_ensure_worker(st);
    }
}

/* Z52_PANEL_ROW_TOGGLE uses 0=OFF, 1=ON; SNOR stores *_off (default 0 => ON). */
uint32_t z52_live_photo_audio_get(void) {
    return z52_lp_init_if_needed()->audio_off ? 0u : 1u;
}

void z52_live_photo_audio_set(uint32_t on) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    uint32_t off = on ? 0u : 1u;
    st->audio_off = off;
    z52_setting_set_live_photo_audio_off((uint8_t)off);
}

uint32_t z52_live_photo_mute_get(void) {
    return z52_lp_init_if_needed()->shutter_mute_off ? 0u : 1u;
}

void z52_live_photo_mute_set(uint32_t on) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    uint32_t off = on ? 0u : 1u;
    st->shutter_mute_off = off;
    z52_setting_set_live_photo_shutter_mute_off((uint8_t)off);
}

uint8_t z52_live_photo_is_off(void) {
    return (z52_lp_init_if_needed()->mode == Z52_LIVE_MODE_OFF) ? 1u : 0u;
}

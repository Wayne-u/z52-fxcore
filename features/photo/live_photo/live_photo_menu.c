#include "live_photo_internal.h"
#include "z52_i18n.h"
#include "z52_settings_gen.h"

/* ---- Periodic tick & Declarative Panel Menu callbacks ---- */
void z52_live_photo_tick(void) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    if (st->mode != Z52_LIVE_MODE_OFF && z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
        z52_lp_ensure_worker(st);
    }
    z52_lp_update_badge(st);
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

uint32_t z52_live_photo_audio_get(void) {
    return z52_lp_init_if_needed()->audio_off ? 1u : 0u;
}

void z52_live_photo_audio_set(uint32_t idx) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    uint32_t v = idx ? 1u : 0u;
    st->audio_off = v;
    z52_setting_set_live_photo_audio_off((uint8_t)v);
}

uint32_t z52_live_photo_mute_get(void) {
    return z52_lp_init_if_needed()->shutter_mute_off ? 1u : 0u;
}

void z52_live_photo_mute_set(uint32_t idx) {
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    uint32_t v = idx ? 1u : 0u;
    st->shutter_mute_off = v;
    z52_setting_set_live_photo_shutter_mute_off((uint8_t)v);
}

uint8_t z52_live_photo_is_off(void) {
    return (z52_lp_init_if_needed()->mode == Z52_LIVE_MODE_OFF) ? 1u : 0u;
}

const char *z52_live_photo_summary(uint32_t unused) {
    (void)unused;
    z52_live_photo_state_t *st = z52_lp_init_if_needed();
    int zh = (z52_ui_effective_lang() == FW_LANG_ZH) ? 1 : 0;
    if (st->mode == Z52_LIVE_MODE_OFF) return zh ? "关" : "OFF";
    if (st->mode == Z52_LIVE_MODE_APPLE) return st->audio_off ? "Apple" : "Apple+A";
    if (st->mode == Z52_LIVE_MODE_ANDROID) return st->audio_off ? "Android" : "And+A";
    return zh ? (st->audio_off ? "双格式" : "双格式+音") : (st->audio_off ? "Both" : "Both+A");
}

#include "z52_widgets.h"

/*
 * Pure read-only reusable Confirmation Dialog state & prompt helpers (v3).
 * Decouples any widget/page requesting a native 0x021 Yes/No confirmation popup
 * from direct z52_ui_shared_ram_t field manipulation.
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO firmware window offsets.
 */

void z52_ui_confirm_set_prompt(const char *prompt) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    z52_ui_strlcpy(r->confirm_prompt, prompt ? prompt : "?", sizeof(r->confirm_prompt));
}

void z52_ui_confirm_set_slot_prompt(const z52_bilingual_text_t *prefix, uint32_t slot, uint32_t lang) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    char num[8];
    z52_ui_strlcpy(r->confirm_prompt, prefix ? z52_ui_tr(prefix, lang) : "", sizeof(r->confirm_prompt));
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(r->confirm_prompt, num, sizeof(r->confirm_prompt));
    z52_ui_strlcat(r->confirm_prompt, "?", sizeof(r->confirm_prompt));
}

const char *z52_ui_confirm_get_prompt(void) {
    const z52_ui_shared_ram_t *r = z52_ui_ram();
    return r->confirm_prompt[0] ? r->confirm_prompt : "?";
}

void z52_ui_confirm_activate(uint32_t sub_domain) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->confirm_popup_active = 1u;
    r->confirm_sub_domain = (uint8_t)sub_domain;
}

int z52_ui_confirm_is_active(void) {
    return z52_ui_ram()->confirm_popup_active != 0u;
}

uint32_t z52_ui_confirm_take_domain(void) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    uint32_t dom = (uint32_t)r->confirm_sub_domain;
    r->confirm_popup_active = 0u;
    return dom;
}

void z52_ui_confirm_clear(void) {
    z52_ui_ram()->confirm_popup_active = 0u;
}

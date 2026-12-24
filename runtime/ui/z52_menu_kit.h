#ifndef Z52_MENU_KIT_H
#define Z52_MENU_KIT_H

#include <stdint.h>
#include "z52_ram.h"
#include "z52_i18n.h"
#include "z52_widgets.h"

/*
 * Native Nikon Z5 II Multi-Domain Menu Rendering & Event Adapter (v3 Batch 6b).
 *
 * Pure read-only code module (ZERO writable .data/.bss, ZERO heap, ZERO libc).
 * All sub-page navigation, multi-layer push/pop, in-place confirmation, and
 * bilingual formatting are driven uniformly by z52_view_stack_t + z52_widget_page_t.
 *
 * Domain-isolated leaf sub-pages:
 *   - Photo Shooting Menu (0x01A)         -> Photo leaf sub-page 0x0BC
 *   - Video Recording Menu (0x105)        -> Video leaf sub-page 0x114
 *   - Custom Settings a..g (0x18A)        -> Custom leaf sub-page 0x23F
 *   - Setup -> Camera sounds (0x2D5)      -> Setup leaf sub-page 0x2D7
 *   - Setup Menu (0x297)                  -> Setup leaf sub-page 0x2D7
 */

struct z52_nav {
    void    *window;
    uint32_t code;
    uint32_t next;
};

#define Z52_MENU_TARGET_PHOTO       0u
#define Z52_MENU_TARGET_VIDEO       1u
#define Z52_MENU_TARGET_SETUP       2u
#define Z52_MENU_TARGET_CUSTOM      3u
#define Z52_MENU_TARGET_CAM_SOUNDS  4u
#define Z52_MENU_TARGET_COUNT       5u

/* 4 domain-isolated leaf sub-pages */
#define Z52_SUB_DOMAIN_PHOTO        0u /* 0x0BC */
#define Z52_SUB_DOMAIN_VIDEO        1u /* 0x114 */
#define Z52_SUB_DOMAIN_CUSTOM       2u /* 0x23F */
#define Z52_SUB_DOMAIN_SETUP        3u /* 0x2D7 */
#define Z52_SUB_DOMAIN_COUNT        4u

/* Uniform declarative menu entry descriptor (ZERO kind= or feature-specific fields) */
typedef struct z52_menu_entry {
    z52_bilingual_text_t     title;
    uint32_t                 target;
    uint32_t                 sub_domain;
    uint32_t                 parent_item_id;
    uint32_t                 opt_item_base;
    uint32_t                 label_slot;
    uint32_t                 value_slot;
    uint32_t                 capacity;       /* allocated sub-page widget row capacity */
    uint32_t                 row_slot_base;  /* dynamic text slot base for sub-page rows */
    uint8_t                  has_subtitle;   /* 1 if sub-page uses 5-element subtitle layout */
    uint8_t                  _pad[3];
    const uint32_t         (*sub_items)[11];
    const z52_widget_page_t *root_page;
    const void              *page_ctx;
    const char            *(*format_parent_value)(const void *ctx, uint32_t lang, char *buf, uint32_t cap);
    void                   (*on_parent_refresh)(void *window);
} z52_menu_entry_t;

static inline volatile z52_menu_state_t *z52_menu_state(void) {
    return &z52_core_ram()->menu;
}

void z52_menu_refresh_all_texts(void);
void z52_menu_bind_utf8(void *w, uint32_t slot);
void z52_menu_set_label(const char *text, uint32_t slot);
void z52_menu_set_value(const char *short_text, uint32_t slot);
void z52_menu_set_title(const char *text, uint32_t slot);
int  z52_menu_query_row_bar(uint32_t row, z52_ui_row_bar_t *out);

#endif /* Z52_MENU_KIT_H */

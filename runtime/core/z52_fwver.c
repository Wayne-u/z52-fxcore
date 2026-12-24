#include "z52_fwver.h"
#include "fw_api.h"
#include "z52_loader.h"

#if defined(__has_include)
#  if __has_include("z52_fwver_meta.h")
#    include "z52_fwver_meta.h"
#  endif
#endif

#ifndef Z52_FWVER_STATIC_TAG
#  define Z52_FWVER_STATIC_TAG "Z52 CFW Static"
#endif

/* Dynamic text slots reserved strictly below z52_menu_kit (271..299) and well above
 * stock fwver_entry's 0..24 range. */
#define Z52_FWVER_SLOT_BADGE 268u
#define Z52_FWVER_SLOT_TEXT  269u

static uint32_t fwver_append_str(char *dst, uint32_t pos, uint32_t cap, const char *s) {
    if (!s) {
        return pos;
    }
    while (*s != '\0' && pos + 1u < cap) {
        dst[pos++] = *s++;
    }
    dst[pos] = '\0';
    return pos;
}

static uint32_t fwver_append_u32(char *dst, uint32_t pos, uint32_t cap, uint32_t v) {
    char tmp[12];
    uint32_t n = 0u;
    if (v == 0u) {
        tmp[n++] = '0';
    } else {
        while (v > 0u && n < sizeof(tmp)) {
            tmp[n++] = (char)('0' + (v % 10u));
            v /= 10u;
        }
    }
    while (n > 0u && pos + 1u < cap) {
        dst[pos++] = tmp[--n];
    }
    dst[pos] = '\0';
    return pos;
}

static void fwver_show_widget(
    void *wlist,
    uint32_t wid,
    const char *text,
    uint32_t slot,
    uint32_t style,
    uint32_t fg,
    uint32_t bg) {
    void *w = fw_widget_find(wid, wlist);
    if (!w) {
        return;
    }
    fw_text_store(text, slot, style);
    fw_text_bind(w, slot);
    fw_widget_set_fg(w, 0u, fg);
    fw_widget_set_bg(w, 0u, bg);
    fw_widget_show(w, 1u);
}

uint64_t z52_fwver_entry(void *window) {
    uint64_t ret = fw_fwver_entry(window);
    if (!window) {
        return ret;
    }

    /* Preserve official SD firmware-update confirmation layout untouched */
    if (fw_fwver_is_update(FW_FWVER_PROP_UPDATE) != 0u) {
        return ret;
    }

    void *wlist = (uint8_t *)window + 0x18u;
    char badge[8];
    char line[48];
    badge[0] = '\0';
    line[0]  = '\0';

    volatile const z52_loader_state_t *ls = z52_loader_state();
    if (ls->magic == Z52_LOADER_MAGIC) {
        fwver_append_str(badge, 0u, sizeof(badge), "WL");

        int is_dbg = (ls->profile == Z52_LOADER_PROFILE_DEBUG);
        uint32_t p = fwver_append_str(line, 0u, sizeof(line), "Loader v");
        p = fwver_append_u32(line, p, sizeof(line), ls->abi_version ? ls->abi_version : Z52_LOADER_ABI_VERSION);
        if (is_dbg) {
            p = fwver_append_str(line, p, sizeof(line), " [DBG]");
        }

        if (ls->loaded != 0u) {
            p = fwver_append_str(line, p, sizeof(line), is_dbg ? " OK (" : " + Patch OK (");
            p = fwver_append_u32(line, p, sizeof(line), ls->tick_count);
            p = fwver_append_str(line, p, sizeof(line), "T/");
            p = fwver_append_u32(line, p, sizeof(line), ls->hook_count);
            p = fwver_append_str(line, p, sizeof(line), "H)");
        } else {
            uint32_t st = ls->last_status;
            if (st == Z52_LOADER_ST_SKIPPED) {
                (void)fwver_append_str(line, p, sizeof(line), " (WL.SKIP)");
            } else if (st == Z52_LOADER_ST_BAD_ID) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: BAD ID)");
            } else if (st == Z52_LOADER_ST_BAD_CRC) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: BAD CRC)");
            } else if (st == Z52_LOADER_ST_BAD_ABI) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: BAD ABI)");
            } else if (st == Z52_LOADER_ST_BAD_HDR) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: BAD HDR)");
            } else if (st == Z52_LOADER_ST_READ_ERR) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: READ)");
            } else if (st == Z52_LOADER_ST_INIT_FAIL) {
                (void)fwver_append_str(line, p, sizeof(line), " (ERR: INIT)");
            } else {
                (void)fwver_append_str(line, p, sizeof(line), " (No Patch)");
            }
        }
    } else {
        fwver_append_str(badge, 0u, sizeof(badge), "CF");
        (void)fwver_append_str(line, 0u, sizeof(line), Z52_FWVER_STATIC_TAG);
    }

    fwver_show_widget(
        wlist,
        FW_FWVER_BADGE_WID,
        badge,
        Z52_FWVER_SLOT_BADGE,
        FW_FWVER_STYLE_BADGE,
        FW_FWVER_COLOR_BLACK,
        FW_FWVER_COLOR_WHITE
    );
    fwver_show_widget(
        wlist,
        FW_FWVER_TEXT_WID,
        line,
        Z52_FWVER_SLOT_TEXT,
        FW_FWVER_STYLE_TEXT,
        FW_FWVER_COLOR_WHITE,
        FW_FWVER_COLOR_BLACK
    );
    return ret;
}

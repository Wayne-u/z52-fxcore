#ifndef Z52_I18N_H
#define Z52_I18N_H

#include <stdint.h>

/*
 * Bilingual Text & UTF-8 Codepoint Helpers for Z5 II C1.20 (Batch 6b).
 *
 * Pure read-only header (ZERO writable .data/.bss, ZERO heap, ZERO libc).
 * Supports Simplified Chinese (ZH = FW_LANG_ZH) and English (EN = FW_LANG_EN),
 * falling back to English for all other camera UI languages.
 * Under static `ui_zh`, lang[0] (JP) is redirected to ZH in ROM, which
 * z52_ui_effective_lang() detects via FW_LANG_OFFSET_PTRS_VA.
 */

typedef struct z52_bilingual_text {
    const char *zh;
    const char *en;
} z52_bilingual_text_t;

#ifndef Z52_I18N_HOST_TEST
#include "fw_api.h"

static inline uint32_t z52_ui_effective_lang(void) {
    uint32_t raw = fw_language();
    if (raw == FW_LANG_ZH) {
        return FW_LANG_ZH;
    }
    if (raw == FW_LANG_JP &&
        *(const volatile uint64_t *)(uintptr_t)FW_LANG_OFFSET_PTRS_VA == FW_LANG_ZH_OFFSET_TBL) {
        return FW_LANG_ZH;
    }
    return FW_LANG_EN;
}
#else
#ifndef FW_LANG_EN
#define FW_LANG_EN 1u
#endif
#ifndef FW_LANG_ZH
#define FW_LANG_ZH 8u
#endif
extern uint32_t z52_ui_effective_lang(void);
#endif

static inline const char *z52_ui_tr(const z52_bilingual_text_t *t, uint32_t lang) {
    if (!t) {
        return "";
    }
    if (lang == FW_LANG_ZH && t->zh && t->zh[0] != '\0') {
        return t->zh;
    }
    return (t->en && t->en[0] != '\0') ? t->en : (t->zh ? t->zh : "");
}

static inline int z52_ui_has_non_ascii(const char *s) {
    if (!s) {
        return 0;
    }
    for (const unsigned char *p = (const unsigned char *)s; *p != 0u; ++p) {
        if (*p >= 0x80u) {
            return 1;
        }
    }
    return 0;
}

/* Decode one UTF-8 codepoint starting at *p. Advances *p safely; invalid bytes yield '?'. */
static inline uint32_t z52_ui_utf8_next(const char **p) {
    const unsigned char *s = (const unsigned char *)(*p);
    unsigned char b0 = s[0];
    if (b0 == 0u) {
        return 0u;
    }
    if (b0 < 0x80u) {
        *p = (const char *)(s + 1);
        return (uint32_t)b0;
    }
    if ((b0 & 0xE0u) == 0xC0u && (s[1] & 0xC0u) == 0x80u) {
        uint32_t cp = ((uint32_t)(b0 & 0x1Fu) << 6) | (uint32_t)(s[1] & 0x3Fu);
        *p = (const char *)(s + 2);
        return (cp >= 0x80u) ? cp : (uint32_t)'?';
    }
    if ((b0 & 0xF0u) == 0xE0u && (s[1] & 0xC0u) == 0x80u && (s[2] & 0xC0u) == 0x80u) {
        uint32_t cp = ((uint32_t)(b0 & 0x0Fu) << 12) |
                      ((uint32_t)(s[1] & 0x3Fu) << 6) |
                      (uint32_t)(s[2] & 0x3Fu);
        *p = (const char *)(s + 3);
        return (cp >= 0x800u && !(cp >= 0xD800u && cp <= 0xDFFFu)) ? cp : (uint32_t)'?';
    }
    if ((b0 & 0xF8u) == 0xF0u && (s[1] & 0xC0u) == 0x80u &&
        (s[2] & 0xC0u) == 0x80u && (s[3] & 0xC0u) == 0x80u) {
        /* Non-BMP: advance 4 bytes, represent as '?' for BMP-only fw_text_store_utf8 */
        *p = (const char *)(s + 4);
        return (uint32_t)'?';
    }
    *p = (const char *)(s + 1);
    return (uint32_t)'?';
}

/* Approximate pixel width on Z5 II 1024-wide LCD (CJK >= 0x2E80 ~ 38 px; Latin proportional). */
static inline uint32_t z52_ui_cp_px_width(uint32_t cp) {
    if (cp >= 0x2E80u) {
        return 38u;
    }
    if (cp == 'i' || cp == 'l' || cp == 'I' || cp == '.' || cp == ' ' || cp == '!') {
        return 14u;
    }
    if (cp == 'm' || cp == 'W' || cp == 'M' || cp == 'w' || cp == '@') {
        return 42u;
    }
    if (cp >= 'A' && cp <= 'Z') {
        return 32u;
    }
    return 27u;
}

static inline uint32_t z52_ui_utf8_px_width(const char *s) {
    if (!s) {
        return 0u;
    }
    uint32_t w = 0u;
    const char *p = s;
    while (*p != '\0') {
        uint32_t cp = z52_ui_utf8_next(&p);
        w += z52_ui_cp_px_width(cp);
    }
    return w;
}

static inline uint32_t z52_ui_utf8_u16_len(const char *s) {
    if (!s) {
        return 0u;
    }
    uint32_t n = 0u;
    const char *p = s;
    while (*p != '\0') {
        (void)z52_ui_utf8_next(&p);
        n++;
    }
    return n;
}

#endif /* Z52_I18N_H */

#ifndef Z52_STR_H
#define Z52_STR_H

#include <stdint.h>

/*
 * Layer 2 — Pure-RO UTF-8 String & Display-Name Formatting Primitives.
 *
 * ZERO writable .data/.bss, ZERO heap, ZERO libc, ZERO UI dependencies.
 * Shared by Layer-2 codecs (runtime/codecs/), services (runtime/services/),
 * and UI (runtime/ui/) so codecs never depend on runtime/ui/.
 */

#define Z52_STR_DISPLAY_NAME_MAX    23u
#define Z52_STR_SHORT_NAME_MAX      6u

/* Decode one UTF-8 codepoint starting at *p. Advances *p safely; invalid bytes yield '?'. */
static inline uint32_t z52_str_utf8_next(const char **p) {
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
        uint32_t cp = ((uint32_t)(b0 & 0x07u) << 18) |
                      ((uint32_t)(s[1] & 0x3Fu) << 12) |
                      ((uint32_t)(s[2] & 0x3Fu) << 6) |
                      (uint32_t)(s[3] & 0x3Fu);
        *p = (const char *)(s + 4);
        return (cp >= 0x10000u && cp <= 0x10FFFFu) ? cp : (uint32_t)'?';
    }
    *p = (const char *)(s + 1);
    return (uint32_t)'?';
}

/* Copy string safely (always NUL-terminated; trims partial trailing UTF-8 sequence). */
uint32_t z52_strlcpy(char *dst, const char *src, uint32_t cap);

/* Append string safely (always NUL-terminated; trims partial trailing UTF-8 sequence). */
uint32_t z52_strlcat(char *dst, const char *src, uint32_t cap);

/* Format unsigned integer (0..9999) as decimal ASCII with zero-padding to min_digits. */
uint32_t z52_fmt_u32(char *dst, uint32_t cap, uint32_t val, uint32_t min_digits);

/* Sanitize a raw title or filename into a UTF-8 codepoint-safe display name (middle-ellipsized). */
void z52_format_display_name(
    const char *raw, char *out, uint32_t out_cap, uint32_t max_len, int strip_ext);

/* Build a compact <=6-char ASCII short badge (strips spaces, underscores, and dashes). */
void z52_make_short_name(const char *display_name, char *out, uint32_t out_cap);

#endif /* Z52_STR_H */

#include "z52_str.h"

/* Pure-RO UTF-8 string & display-name helpers (zero writable .data/.bss, zero libc). */

static uint32_t str_trim_utf8_tail(char *dst, uint32_t len) {
    if (len == 0u) return 0u;
    uint32_t end = len;
    while (end > 0u && ((unsigned char)dst[end - 1u] & 0xC0u) == 0x80u) {
        end--;
    }
    if (end > 0u) {
        unsigned char lead = (unsigned char)dst[end - 1u];
        uint32_t need = 1u;
        if ((lead & 0xE0u) == 0xC0u) need = 2u;
        else if ((lead & 0xF0u) == 0xE0u) need = 3u;
        else if ((lead & 0xF8u) == 0xF0u) need = 4u;
        if (need > 1u && (len - (end - 1u)) < need) {
            len = end - 1u;
        }
    }
    dst[len] = '\0';
    return len;
}

uint32_t z52_strlcpy(char *dst, const char *src, uint32_t cap) {
    if (!dst || cap == 0u) return 0u;
    if (!src) {
        dst[0] = '\0';
        return 0u;
    }
    uint32_t i = 0u;
    while (i + 1u < cap && src[i] != '\0') {
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
    if (src[i] != '\0') {
        i = str_trim_utf8_tail(dst, i);
    }
    return i;
}

uint32_t z52_strlcat(char *dst, const char *src, uint32_t cap) {
    if (!dst || cap == 0u) return 0u;
    uint32_t len = 0u;
    while (len + 1u < cap && dst[len] != '\0') len++;
    if (!src) return len;
    uint32_t i = 0u;
    while (len + 1u < cap && src[i] != '\0') {
        dst[len++] = src[i++];
    }
    dst[len] = '\0';
    if (src[i] != '\0') {
        len = str_trim_utf8_tail(dst, len);
    }
    return len;
}

uint32_t z52_fmt_u32(char *dst, uint32_t cap, uint32_t val, uint32_t min_digits) {
    if (!dst || cap == 0u) return 0u;
    char tmp[12];
    uint32_t n = 0u;
    do {
        tmp[n++] = (char)('0' + (val % 10u));
        val /= 10u;
    } while (val > 0u && n < sizeof(tmp));
    while (n < min_digits && n < sizeof(tmp)) {
        tmp[n++] = '0';
    }
    uint32_t out = 0u;
    while (n > 0u && out + 1u < cap) {
        dst[out++] = tmp[--n];
    }
    dst[out] = '\0';
    return out;
}

static uint32_t str_cp_utf8_bytes(uint32_t cp) {
    if (cp < 0x80u) return 1u;
    if (cp < 0x800u) return 2u;
    return 3u;
}

static uint32_t str_encode_utf8(uint32_t cp, char *out, uint32_t avail) {
    if (cp < 0x80u) {
        if (avail < 1u) return 0u;
        out[0] = (char)cp;
        return 1u;
    }
    if (cp < 0x800u) {
        if (avail < 2u) return 0u;
        out[0] = (char)(0xC0u | (cp >> 6));
        out[1] = (char)(0x80u | (cp & 0x3Fu));
        return 2u;
    }
    if (cp <= 0xFFFFu) {
        if (avail < 3u) return 0u;
        out[0] = (char)(0xE0u | (cp >> 12));
        out[1] = (char)(0x80u | ((cp >> 6) & 0x3Fu));
        out[2] = (char)(0x80u | (cp & 0x3Fu));
        return 3u;
    }
    return 0u;
}

void z52_format_display_name(
    const char *raw, char *out, uint32_t out_cap, uint32_t max_len, int strip_ext) {
    if (!out || out_cap == 0u) return;
    out[0] = '\0';
    if (!raw) return;

    /* Decode into BMP codepoints so truncation/ellipsis NEVER splits a UTF-8 sequence. */
    uint16_t cps[64];
    uint32_t len = 0u;
    int truncated = 0;
    const char *p = raw;
    while (*p == ' ' || *p == '\t' || *p == '"' || *p == '\'') p++;
    while (*p != '\0') {
        if (len >= 64u) {
            if (*p != '\r' && *p != '\n' && *p != '"' && *p != '\'') {
                truncated = 1;
            }
            break;
        }
        uint32_t cp = z52_str_utf8_next(&p);
        if (cp == '\r' || cp == '\n') break;
        if (cp == '"' || cp == '\'') continue;
        if (cp < 0x20u || cp == 0x7Fu) {
            cps[len++] = (uint16_t)'_';
        } else if (cp <= 0xFFFFu) {
            cps[len++] = (uint16_t)cp;
        } else {
            cps[len++] = (uint16_t)'_';
        }
    }
    while (len > 0u && (cps[len - 1u] == ' ' || cps[len - 1u] == '\t')) {
        len--;
    }

    /* Optionally strip trailing file extension (only when input was not truncated past 64 cps) */
    if (strip_ext && !truncated && len > 1u) {
        int32_t dot = -1;
        for (int32_t i = (int32_t)len - 1; i > 0 && (int32_t)len - i <= 6; i--) {
            if (cps[i] == (uint16_t)'.') {
                dot = i;
                break;
            }
        }
        if (dot > 0) {
            len = (uint32_t)dot;
        }
    }

    /* Cap codepoint count to max_len and extended 40-BMP-code-unit UI slot limit */
    uint32_t limit = max_len;
    if (limit == 0u || limit > 40u) limit = 40u;
    uint32_t byte_cap = out_cap - 1u;

    uint32_t total_bytes = 0u;
    for (uint32_t i = 0u; i < len; i++) {
        total_bytes += str_cp_utf8_bytes(cps[i]);
    }

    uint32_t byte_pos = 0u;
    if (len <= limit && total_bytes <= byte_cap) {
        for (uint32_t i = 0u; i < len; i++) {
            uint32_t n = str_encode_utf8(cps[i], out + byte_pos, byte_cap - byte_pos);
            if (n == 0u) break;
            byte_pos += n;
        }
        out[byte_pos] = '\0';
        return;
    }

    /* Middle-ellipsis truncation respecting BOTH codepoint limit AND UTF-8 byte budget */
    if (limit <= 5u || byte_cap <= 5u) {
        for (uint32_t i = 0u; i < len && i < limit; i++) {
            uint32_t n = str_encode_utf8(cps[i], out + byte_pos, byte_cap - byte_pos);
            if (n == 0u) break;
            byte_pos += n;
        }
        out[byte_pos] = '\0';
        return;
    }

    uint32_t cp_budget = limit - 3u;
    uint32_t b_budget = byte_cap - 3u;
    uint32_t want_tail_cp = cp_budget / 3u;
    if (want_tail_cp < 4u && limit >= 12u) want_tail_cp = 4u;
    if (want_tail_cp >= cp_budget) want_tail_cp = (cp_budget > 1u) ? (cp_budget / 2u) : 1u;
    uint32_t want_tail_bytes = (b_budget + 2u) / 3u;
    if (want_tail_bytes < 4u && b_budget >= 8u) want_tail_bytes = 4u;

    uint32_t tail = 0u;
    uint32_t tail_bytes = 0u;
    while (tail < want_tail_cp && tail < len) {
        uint32_t nb = str_cp_utf8_bytes(cps[len - 1u - tail]);
        if (tail_bytes + nb > want_tail_bytes && tail > 0u) break;
        if (tail_bytes + nb > b_budget) break;
        tail_bytes += nb;
        tail++;
    }

    uint32_t head_cp_max = cp_budget - tail;
    uint32_t head_b_max = b_budget - tail_bytes;
    uint32_t head = 0u;
    uint32_t head_bytes = 0u;
    while (head < head_cp_max && head + tail < len) {
        uint32_t nb = str_cp_utf8_bytes(cps[head]);
        if (head_bytes + nb > head_b_max) break;
        head_bytes += nb;
        head++;
    }

    for (uint32_t i = 0u; i < head; i++) {
        uint32_t n = str_encode_utf8(cps[i], out + byte_pos, byte_cap - byte_pos);
        if (n == 0u) break;
        byte_pos += n;
    }
    for (uint32_t i = 0u; i < 3u && byte_pos < byte_cap; i++) {
        out[byte_pos++] = '.';
    }
    for (uint32_t i = 0u; i < tail; i++) {
        uint32_t n = str_encode_utf8(cps[len - tail + i], out + byte_pos, byte_cap - byte_pos);
        if (n == 0u) break;
        byte_pos += n;
    }
    out[byte_pos] = '\0';
}

void z52_make_short_name(const char *display_name, char *out, uint32_t out_cap) {
    if (!out || out_cap == 0u) return;
    out[0] = '\0';
    if (!display_name) return;
    uint32_t limit = Z52_STR_SHORT_NAME_MAX;
    if (limit >= out_cap) limit = out_cap - 1u;
    uint32_t o = 0u;
    for (uint32_t i = 0u; display_name[i] != '\0' && o < limit; i++) {
        char c = display_name[i];
        if (c == ' ' || c == '_' || c == '-') continue;
        if ((unsigned char)c >= 0x21u && (unsigned char)c <= 0x7Eu) {
            out[o++] = c;
        }
    }
    out[o] = '\0';
}

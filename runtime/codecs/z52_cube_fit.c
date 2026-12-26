#include "z52_cube_fit_internal.h"

/* ============================================================================
 * 1. Shared Pure-RO Tables, CRC32, 3x3 Solver & Trilinear 17^3 Evaluator
 * ============================================================================ */

/* Stock 33-node sRGB EOTF table (0..8192) from EXPEED 7 DISP Curve A */
const uint16_t z52_cf_srgb_eotf33[33] = {
    0, 20, 42, 74, 118, 172, 240, 322, 416, 526, 652, 792, 950, 1124, 1316, 1526,
    1754, 2000, 2266, 2550, 2854, 3180, 3526, 3892, 4280, 4690, 5122, 5576, 6052, 6552, 7076, 7622, 8192,
};


void z52_cf_copy_bytes(void *dst, const void *src, uint32_t len) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0u; i < len; i++) d[i] = s[i];
}

int z52_cf_solve3x3(const float A[3][3], const float b[3], float out[3]) {
    float M[3][4];
    for (int i = 0; i < 3; i++) {
        for (int j = 0; j < 3; j++) M[i][j] = A[i][j];
        M[i][3] = b[i];
    }
    for (int i = 0; i < 3; i++) {
        int piv = i;
        float best = cf_fabs(M[i][i]);
        for (int r = i + 1; r < 3; r++) {
            float v = cf_fabs(M[r][i]);
            if (v > best) { best = v; piv = r; }
        }
        if (best < 1e-10f) return 0;
        if (piv != i) {
            for (int j = i; j < 4; j++) {
                float t = M[i][j]; M[i][j] = M[piv][j]; M[piv][j] = t;
            }
        }
        float inv = 1.0f / M[i][i];
        for (int j = i; j < 4; j++) M[i][j] *= inv;
        for (int k = 0; k < 3; k++) {
            if (k == i) continue;
            float f = M[k][i];
            for (int j = i; j < 4; j++) M[k][j] -= f * M[i][j];
        }
    }
    out[0] = M[0][3]; out[1] = M[1][3]; out[2] = M[2][3];
    return 1;
}

/* Trilinear evaluation on 17x17x17 uint8 RGB table (indexed [((ir*17+ig)*17+ib)*3]) */
void z52_cf_eval_rgb17(const uint8_t *rgb17, float r, float g, float b, float *or_, float *og, float *ob) {
    float fr = cf_clamp01(r) * 16.0f;
    float fg = cf_clamp01(g) * 16.0f;
    float fb = cf_clamp01(b) * 16.0f;
    uint32_t r0 = (uint32_t)fr; if (r0 > 15u) r0 = 15u;
    uint32_t g0 = (uint32_t)fg; if (g0 > 15u) g0 = 15u;
    uint32_t b0 = (uint32_t)fb; if (b0 > 15u) b0 = 15u;
    float dr = fr - (float)r0;
    float dg = fg - (float)g0;
    float db = fb - (float)b0;
    float r1w = dr, r0w = 1.0f - dr;
    float g1w = dg, g0w = 1.0f - dg;
    float b1w = db, b0w = 1.0f - db;

    const uint8_t *c000 = rgb17 + (((r0 * 17u + g0) * 17u + b0) * 3u);
    const uint8_t *c001 = c000 + 3u;
    const uint8_t *c010 = c000 + 17u * 3u;
    const uint8_t *c011 = c010 + 3u;
    const uint8_t *c100 = c000 + 289u * 3u;
    const uint8_t *c101 = c100 + 3u;
    const uint8_t *c110 = c100 + 17u * 3u;
    const uint8_t *c111 = c110 + 3u;

    float w000 = r0w * g0w * b0w, w001 = r0w * g0w * b1w;
    float w010 = r0w * g1w * b0w, w011 = r0w * g1w * b1w;
    float w100 = r1w * g0w * b0w, w101 = r1w * g0w * b1w;
    float w110 = r1w * g1w * b0w, w111 = r1w * g1w * b1w;

    float s = 1.0f / 255.0f;
    *or_ = (w000*c000[0] + w001*c001[0] + w010*c010[0] + w011*c011[0] +
            w100*c100[0] + w101*c101[0] + w110*c110[0] + w111*c111[0]) * s;
    *og  = (w000*c000[1] + w001*c001[1] + w010*c010[1] + w011*c011[1] +
            w100*c100[1] + w101*c101[1] + w110*c110[1] + w111*c111[1]) * s;
    *ob  = (w000*c000[2] + w001*c001[2] + w010*c010[2] + w011*c011[2] +
            w100*c100[2] + w101*c101[2] + w110*c110[2] + w111*c111[2]) * s;
}


/* ============================================================================
 * 2. Streaming Adobe .cube Parser (4 KB chunks -> 17^3 uint8 RGB + TITLE)
 * ============================================================================ */

static int cf_parse_f32(const char *s, const char **end_out, float *val_out) {
    while (*s == ' ' || *s == '\t') s++;
    int neg = 0;
    if (*s == '-') { neg = 1; s++; }
    else if (*s == '+') { s++; }
    if ((*s < '0' || *s > '9') && *s != '.') return 0;

    uint32_t ipart = 0u;
    int has_digit = 0;
    while (*s >= '0' && *s <= '9') {
        has_digit = 1;
        if (ipart < 10000000u) ipart = ipart * 10u + (uint32_t)(*s - '0');
        s++;
    }
    float val = (float)ipart;
    if (*s == '.') {
        s++;
        float scale = 0.1f;
        while (*s >= '0' && *s <= '9') {
            has_digit = 1;
            val += (float)(*s - '0') * scale;
            scale *= 0.1f;
            s++;
        }
    }
    if (!has_digit) return 0;
    if (*s == 'e' || *s == 'E') {
        s++;
        int eneg = 0;
        if (*s == '-') { eneg = 1; s++; }
        else if (*s == '+') { s++; }
        if (*s < '0' || *s > '9') return 0;
        int expv = 0;
        while (*s >= '0' && *s <= '9') {
            if (expv < 30) expv = expv * 10 + (*s - '0');
            s++;
        }
        float mul = 1.0f;
        for (int k = 0; k < expv; k++) mul *= 10.0f;
        val = eneg ? (val / mul) : (val * mul);
    }
    *val_out = neg ? -val : val;
    if (end_out) *end_out = s;
    return 1;
}

static int cf_keyword_match(const char *s, const char *kw, const char **after_out) {
    while (*kw) {
        char a = *s++;
        char b = *kw++;
        if (a >= 'a' && a <= 'z') a = (char)(a - ('a' - 'A'));
        if (b >= 'a' && b <= 'z') b = (char)(b - ('a' - 'A'));
        if (a != b) return 0;
    }
    if (*s != ' ' && *s != '\t' && *s != '\0') return 0;
    if (after_out) *after_out = s;
    return 1;
}

typedef struct cf_cube_parser {
    uint32_t size;
    uint32_t total;
    uint32_t seen;
    int32_t  err;
    uint8_t  has_domain;
    uint8_t  line_overflow;
    uint8_t  idx_map[66];  /* maps 0..size-1 -> 0..16, or 0xFF if skipped */
    float    dom_min[3];
    float    dom_max[3];
    uint8_t *dst_rgb17;
    char    *out_title;
    uint32_t title_cap;
    char     line[128];
    uint32_t line_len;
} cf_cube_parser_t;

static void cf_parser_setup_map(cf_cube_parser_t *p, uint32_t n) {
    p->size = n;
    p->total = n * n * n;
    for (uint32_t i = 0u; i < 66u; i++) p->idx_map[i] = 0xFFu;
    if (n < 17u) {
        for (uint32_t i = 0; i < n; ++i) p->idx_map[i] = (uint8_t)i;
        return;
    }
    for (uint32_t k = 0u; k < 17u; k++) {
        uint32_t idx = (k * (n - 1u) + 8u) / 16u;
        if (idx < n) p->idx_map[idx] = (uint8_t)k;
    }
}

static void cf_parser_process_line(cf_cube_parser_t *p) {
    if (p->err != Z52_CUBE_OK) return;
    p->line[p->line_len] = '\0';
    const char *s = p->line;
    while (*s == ' ' || *s == '\t') s++;
    if (*s == '\0' || *s == '#') return;

    const char *rest = NULL;
    if (cf_keyword_match(s, "TITLE", &rest)) {
        while (*rest == ' ' || *rest == '\t') rest++;
        if (p->out_title && p->title_cap > 0u && *rest != '\0') {
            z52_strlcpy(p->out_title, rest, p->title_cap);
        }
        return;
    }
    if (cf_keyword_match(s, "LUT_1D_SIZE", &rest)) {
        p->err = Z52_CUBE_ERR_FORMAT;
        return;
    }
    if (cf_keyword_match(s, "DOMAIN_MIN", &rest)) {
        float d0 = 0.0f, d1 = 0.0f, d2 = 0.0f;
        if (!cf_parse_f32(rest, &rest, &d0) || !cf_parse_f32(rest, &rest, &d1) || !cf_parse_f32(rest, &rest, &d2)) {
            p->err = Z52_CUBE_ERR_FORMAT;
            return;
        }
        p->dom_min[0] = d0; p->dom_min[1] = d1; p->dom_min[2] = d2;
        p->has_domain |= 1u;
        return;
    }
    if (cf_keyword_match(s, "DOMAIN_MAX", &rest)) {
        float d0 = 1.0f, d1 = 1.0f, d2 = 1.0f;
        if (!cf_parse_f32(rest, &rest, &d0) || !cf_parse_f32(rest, &rest, &d1) || !cf_parse_f32(rest, &rest, &d2)) {
            p->err = Z52_CUBE_ERR_FORMAT;
            return;
        }
        p->dom_max[0] = d0; p->dom_max[1] = d1; p->dom_max[2] = d2;
        p->has_domain |= 2u;
        return;
    }
    if (cf_keyword_match(s, "LUT_3D_SIZE", &rest)) {
        if (p->size != 0u) {
            p->err = Z52_CUBE_ERR_FORMAT; /* Duplicate LUT_3D_SIZE */
            return;
        }
        while (*rest == ' ' || *rest == '\t') rest++;
        uint32_t n = 0u;
        int has_n = 0;
        while (*rest >= '0' && *rest <= '9') {
            has_n = 1;
            n = n * 10u + (uint32_t)(*rest - '0');
            rest++;
        }
        if (has_n && n >= 2u && n <= 65u) {
            cf_parser_setup_map(p, n);
        } else {
            p->err = Z52_CUBE_ERR_FORMAT;
        }
        return;
    }
    if (p->size == 0u || p->seen >= p->total) return;

    /* Data triple: R G B (R fastest in Adobe .cube spec!) */
    if ((*s >= '0' && *s <= '9') || *s == '-' || *s == '+' || *s == '.') {
        float r = 0.0f, g = 0.0f, b = 0.0f;
        const char *q = s;
        if (!cf_parse_f32(q, &q, &r) || !cf_parse_f32(q, &q, &g) || !cf_parse_f32(q, &q, &b)) {
            p->err = Z52_CUBE_ERR_FORMAT;
            return;
        }
        uint32_t n = p->size;
        uint32_t idx = p->seen++;
        uint32_t ir = idx % n;
        uint32_t tmp = idx / n;
        uint32_t ig = tmp % n;
        uint32_t ib = tmp / n;
        uint8_t kr = p->idx_map[ir];
        uint8_t kg = p->idx_map[ig];
        uint8_t kb = p->idx_map[ib];
        if (kr == 0xFFu || kg == 0xFFu || kb == 0xFFu) return;

        if (p->has_domain == 3u) {
            float sr = p->dom_max[0] - p->dom_min[0];
            float sg = p->dom_max[1] - p->dom_min[1];
            float sb = p->dom_max[2] - p->dom_min[2];
            if (sr > 1e-6f && sg > 1e-6f && sb > 1e-6f) {
                r = (r - p->dom_min[0]) / sr;
                g = (g - p->dom_min[1]) / sg;
                b = (b - p->dom_min[2]) / sb;
            } else {
                p->err = Z52_CUBE_ERR_FORMAT;
                return;
            }
        }
        uint8_t *dst = p->dst_rgb17 + (((uint32_t)kr * 17u + (uint32_t)kg) * 17u + (uint32_t)kb) * 3u;
        dst[0] = (uint8_t)cf_iround(cf_clamp01(r) * 255.0f);
        dst[1] = (uint8_t)cf_iround(cf_clamp01(g) * 255.0f);
        dst[2] = (uint8_t)cf_iround(cf_clamp01(b) * 255.0f);
    }
}

static void cf_parser_feed(cf_cube_parser_t *p, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len && p->err == Z52_CUBE_OK; i++) {
        char c = (char)buf[i];
        if (c == '\n' || c == '\r') {
            if (p->line_overflow) {
                p->err = Z52_CUBE_ERR_FORMAT;
                p->line_overflow = 0u;
                p->line_len = 0u;
                return;
            }
            if (p->line_len > 0u) {
                cf_parser_process_line(p);
                p->line_len = 0u;
            }
        } else if (p->line_len + 1u < sizeof(p->line)) {
            p->line[p->line_len++] = c;
        } else {
            p->line_overflow = 1u;
        }
    }
}

/* Small grids occupy the low corner of the 17^3 scratch table. Expand
 * backwards so every interpolation reads only still-intact source nodes. */
static int32_t cf_parser_finish(cf_cube_parser_t *p, uint16_t *out_size) {
    if (p->err != Z52_CUBE_OK) return p->err;
    if (p->line_overflow) return Z52_CUBE_ERR_FORMAT;
    if (p->line_len) cf_parser_process_line(p);
    if (p->err != Z52_CUBE_OK) return p->err;
    if (p->size < 2u || p->seen != p->total) return Z52_CUBE_ERR_FORMAT;
    if (p->size < 17u) {
        float scale = (float)(p->size - 1u) / 256.0f;
        for (uint32_t i = 17u * 17u * 17u; i-- > 0u;) {
            float rgb[3];
            z52_cf_eval_rgb17(p->dst_rgb17, (i / 289u) * scale, (i / 17u % 17u) * scale,
                              (i % 17u) * scale, &rgb[0], &rgb[1], &rgb[2]);
            for (uint32_t c = 0; c < 3; ++c)
                p->dst_rgb17[3u*i+c] = (uint8_t)cf_iround(rgb[c] * 255.0f);
        }
    }
    if (out_size) *out_size = (uint16_t)p->size;
    return Z52_CUBE_OK;
}

/* Stream .cube from SD (or QEMU QSD2 VFS) into dst_rgb17 (14,739 B). */
int32_t z52_cf_stream_parse_cube(
    const char *rel_dir,
    const z52_fs_dir_item_t *item,
    char        src_drive,
    uint8_t    *dst_rgb17,
    char       *out_title,
    uint32_t    title_cap,
    uint16_t   *out_size) {
    if (!rel_dir || !item || !dst_rgb17) return Z52_CUBE_ERR_ARG;
    if (out_title && title_cap > 0u) out_title[0] = '\0';

    /* Identity fallback init */
    for (uint32_t r = 0u; r < 17u; r++) {
        for (uint32_t g = 0u; g < 17u; g++) {
            for (uint32_t b = 0u; b < 17u; b++) {
                uint8_t *d = dst_rgb17 + (((r * 17u + g) * 17u + b) * 3u);
                d[0] = (uint8_t)((r * 255u + 8u) / 16u);
                d[1] = (uint8_t)((g * 255u + 8u) / 16u);
                d[2] = (uint8_t)((b * 255u + 8u) / 16u);
            }
        }
    }

    cf_cube_parser_t p;
    for (uint32_t i = 0u; i < sizeof(p); i++) ((uint8_t *)&p)[i] = 0u;
    p.dst_rgb17 = dst_rgb17;
    p.out_title = out_title;
    p.title_cap = title_cap;

    char rel[112];
    z52_strlcpy(rel, rel_dir, sizeof(rel));
    z52_strlcat(rel, "\\", sizeof(rel));
    z52_strlcat(rel, item->name, sizeof(rel));

    /* Check QEMU QSD2 VFS first */
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic == Z52_QEMU_VFS_MAGIC && src_drive == 'Q') {
        uint32_t cnt = vfs->count;
        if (cnt > Z52_QEMU_VFS_MAX_FILES) cnt = Z52_QEMU_VFS_MAX_FILES;
        for (uint32_t i = 0u; i < cnt; i++) {
            volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
            if ((e->flags & Z52_QEMU_VFS_FLAG_VALID) == 0u ||
                (e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) continue;
            /* Compare case-insensitively */
            uint32_t eq = 1u;
            for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX; k++) {
                char a = rel[k], b = e->rel_path[k];
                if (a == '/') a = '\\';
                if (b == '/') b = '\\';
                if (a >= 'a' && a <= 'z') a = (char)(a - 32);
                if (b >= 'a' && b <= 'z') b = (char)(b - 32);
                if (a != b) { eq = 0u; break; }
                if (a == '\0') break;
            }
            if (eq && e->payload_va != 0ULL && e->payload_size > 0u) {
                cf_parser_feed(&p, (const uint8_t *)(uintptr_t)e->payload_va, e->payload_size);
                return cf_parser_finish(&p, out_size);
            }
        }
        return Z52_CUBE_ERR_OPEN;
    }

    /* Real SD card: validate drive & slot readiness before fw_fs_open() */
    if (src_drive != 'A' && src_drive != 'B') return Z52_CUBE_ERR_OPEN;
    if ((z52_fs_mount_gen(src_drive) & 1u) == 0u) return Z52_CUBE_ERR_OPEN;
#if defined(__aarch64__)
    {
        uint32_t sd_slot = (src_drive == 'B') ? 1u : 0u;
        if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)sd_slot) == 0u) {
            return Z52_CUBE_ERR_OPEN;
        }
    }
#endif
    char full[120];
    char drv = src_drive;
    full[0] = drv; full[1] = ':'; full[2] = '\\'; full[3] = '\0';
    z52_strlcat(full, rel, sizeof(full));

    int32_t fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
    if (fd < 0 && item->short_name[0] != '\0') {
        full[0] = drv; full[1] = ':'; full[2] = '\\'; full[3] = '\0';
        z52_strlcat(full, rel_dir, sizeof(full));
        z52_strlcat(full, "\\", sizeof(full));
        z52_strlcat(full, item->short_name, sizeof(full));
        fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
    }
    if (fd < 0) return Z52_CUBE_ERR_OPEN;

    __attribute__((aligned(64))) uint8_t chunk[1024];
    int32_t read_err = Z52_CUBE_OK;
    for (;;) {
        uint32_t got = 0u;
        z52_fs_dcache_clean(chunk, sizeof(chunk));
        int32_t rrc = fw_fs_read(fd, chunk, sizeof(chunk), &got);
        if (rrc != 0) { read_err = Z52_CUBE_ERR_OPEN; break; }
        if (got == 0u) break;
        if (got > sizeof(chunk)) { read_err = Z52_CUBE_ERR_OPEN; break; }
        z52_fs_dcache_inv(chunk, got);
        cf_parser_feed(&p, chunk, got);
        if (p.err != Z52_CUBE_OK) break;
        if (p.size >= 2u && p.seen >= p.total) break;
    }
    (void)fw_fs_close(fd);
    if (read_err != Z52_CUBE_OK) return read_err;
    return cf_parser_finish(&p, out_size);
}


void z52_cf_choose_name(const char *cube_title, const char *filename, char *name_out, uint32_t name_cap, char *short_out, uint32_t short_cap) {
    /* Priority: filename without extension (DaVinci Resolve etc. write a generic
     * TITLE "Generated by Resolve" for every LUT), then .cube TITLE as fallback. */
    char formatted[32];
    formatted[0] = '\0';
    if (filename && filename[0] != '\0') {
        z52_format_display_name(filename, formatted, sizeof(formatted), Z52_STR_DISPLAY_NAME_MAX, 1);
    }
    if (formatted[0] == '\0' && cube_title && cube_title[0] != '\0') {
        z52_format_display_name(cube_title, formatted, sizeof(formatted), Z52_STR_DISPLAY_NAME_MAX, 0);
    }
    if (formatted[0] == '\0') {
        z52_strlcpy(formatted, "LUT", sizeof(formatted));
    }
    z52_strlcpy(name_out, formatted, name_cap);
    z52_make_short_name(formatted, short_out, short_cap);
    if (short_out[0] == '\0') z52_strlcpy(short_out, "LUT", short_cap);
}

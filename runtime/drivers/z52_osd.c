#include "z52_osd.h"

int z52_osd_acquire(z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h) {
    if (z52_osd_acquire_unit(FW_DISP1_BASE, out, min_w, min_h)) {
        return 1;
    }
    return z52_osd_acquire_unit(FW_DISP0_BASE, out, min_w, min_h);
}

static inline void put_px(const z52_osd_surface_t *s, uint32_t x, uint32_t y, z52_yuva_t c) {
    volatile uint8_t *pair = s->color + y * s->stride + (x & ~1u) * 2u;
    pair[x & 1u] = c.y;
    pair[2]      = c.u;
    pair[3]      = c.v;
    s->alpha[y * s->astride + x] = c.a;
}

void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h) {
    for (uint32_t y = y0; y < y0 + h; y++) {
        volatile uint8_t *arow = s->alpha + y * s->astride;
        for (uint32_t x = x0; x < x0 + w; x++) {
            arow[x] = 0u;
        }
    }
    z52_osd_flush_rect(s, x0, y0, w, h);
}

void z52_osd_fill_box(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, uint32_t w, uint32_t h,
    z52_yuva_t fill, z52_yuva_t border) {
    for (uint32_t y = y0; y < y0 + h; y++) {
        int is_by = (y < y0 + 2u || y >= y0 + h - 2u);
        for (uint32_t x = x0; x < x0 + w; x += 2u) {
            int is_bx = (x < x0 + 2u || x + 1u >= x0 + w - 2u);
            z52_yuva_t c = (is_by || is_bx) ? border : fill;
            put_px(s, x,     y, c);
            put_px(s, x + 1, y, c);
        }
    }
    z52_osd_flush_rect(s, x0, y0, w, h);
    z52_core_ram()->osd.draw_count++;
}

/* Compact 5x7 uppercase + digits + common punctuation bitmap font (LSB = left pixel) */
static const uint8_t *glyph_5x7(char c) {
    static const uint8_t g_space[7] = {0x00,0x00,0x00,0x00,0x00,0x00,0x00};
    static const uint8_t g_dash[7]  = {0x00,0x00,0x00,0x1F,0x00,0x00,0x00};
    static const uint8_t g_dot[7]   = {0x00,0x00,0x00,0x00,0x00,0x06,0x06};
    static const uint8_t g_colon[7] = {0x00,0x06,0x06,0x00,0x06,0x06,0x00};
    static const uint8_t g_0[7]     = {0x0E,0x11,0x19,0x15,0x13,0x11,0x0E};
    static const uint8_t g_1[7]     = {0x04,0x06,0x04,0x04,0x04,0x04,0x0E};
    static const uint8_t g_2[7]     = {0x0E,0x11,0x10,0x0C,0x02,0x01,0x1F};
    static const uint8_t g_3[7]     = {0x0E,0x11,0x10,0x0C,0x10,0x11,0x0E};
    static const uint8_t g_4[7]     = {0x08,0x0C,0x0A,0x09,0x1F,0x08,0x08};
    static const uint8_t g_5[7]     = {0x1F,0x01,0x0F,0x10,0x10,0x11,0x0E};
    static const uint8_t g_6[7]     = {0x0C,0x02,0x01,0x0F,0x11,0x11,0x0E};
    static const uint8_t g_7[7]     = {0x1F,0x10,0x08,0x04,0x02,0x02,0x02};
    static const uint8_t g_8[7]     = {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E};
    static const uint8_t g_9[7]     = {0x0E,0x11,0x11,0x1E,0x10,0x08,0x06};
    static const uint8_t g_A[7]     = {0x04,0x0A,0x11,0x11,0x1F,0x11,0x11};
    static const uint8_t g_B[7]     = {0x0F,0x11,0x11,0x0F,0x11,0x11,0x0F};
    static const uint8_t g_C[7]     = {0x0E,0x11,0x01,0x01,0x01,0x11,0x0E};
    static const uint8_t g_D[7]     = {0x07,0x09,0x11,0x11,0x11,0x09,0x07};
    static const uint8_t g_E[7]     = {0x1F,0x01,0x01,0x0F,0x01,0x01,0x1F};
    static const uint8_t g_F[7]     = {0x1F,0x01,0x01,0x0F,0x01,0x01,0x01};
    static const uint8_t g_G[7]     = {0x0E,0x11,0x01,0x1D,0x11,0x11,0x0E};
    static const uint8_t g_H[7]     = {0x11,0x11,0x11,0x1F,0x11,0x11,0x11};
    static const uint8_t g_I[7]     = {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E};
    static const uint8_t g_L[7]     = {0x01,0x01,0x01,0x01,0x01,0x01,0x1F};
    static const uint8_t g_M[7]     = {0x11,0x1B,0x15,0x15,0x11,0x11,0x11};
    static const uint8_t g_N[7]     = {0x11,0x13,0x15,0x19,0x11,0x11,0x11};
    static const uint8_t g_O[7]     = {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E};
    static const uint8_t g_P[7]     = {0x0F,0x11,0x11,0x0F,0x01,0x01,0x01};
    static const uint8_t g_R[7]     = {0x0F,0x11,0x11,0x0F,0x05,0x09,0x11};
    static const uint8_t g_S[7]     = {0x1E,0x01,0x01,0x0E,0x10,0x10,0x0F};
    static const uint8_t g_T[7]     = {0x1F,0x04,0x04,0x04,0x04,0x04,0x04};
    static const uint8_t g_U[7]     = {0x11,0x11,0x11,0x11,0x11,0x11,0x0E};
    static const uint8_t g_V[7]     = {0x11,0x11,0x11,0x11,0x11,0x0A,0x04};
    static const uint8_t g_W[7]     = {0x11,0x11,0x11,0x15,0x15,0x1B,0x11};
    static const uint8_t g_X[7]     = {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11};
    switch (c) {
        case '-': return g_dash;  case '.': return g_dot;   case ':': return g_colon;
        case '0': return g_0;     case '1': return g_1;     case '2': return g_2;
        case '3': return g_3;     case '4': return g_4;     case '5': return g_5;
        case '6': return g_6;     case '7': return g_7;     case '8': return g_8;
        case '9': return g_9;     case 'A': return g_A;     case 'B': return g_B;
        case 'C': return g_C;     case 'D': return g_D;     case 'E': return g_E;
        case 'F': return g_F;     case 'G': return g_G;     case 'H': return g_H;
        case 'I': return g_I;     case 'L': return g_L;     case 'M': return g_M;
        case 'N': return g_N;     case 'O': return g_O;     case 'P': return g_P;
        case 'R': return g_R;     case 'S': return g_S;     case 'T': return g_T;
        case 'U': return g_U;     case 'V': return g_V;     case 'W': return g_W;
        case 'X': return g_X;
        default:  return g_space;
    }
}

void z52_osd_draw_text_2x(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, const char *text, z52_yuva_t color) {
    uint32_t cx = x0;
    for (; *text; text++) {
        const uint8_t *g = glyph_5x7(*text);
        for (uint32_t row = 0u; row < 7u; row++) {
            uint8_t bits = g[row];
            for (uint32_t col = 0u; col < 5u; col++) {
                if ((bits >> col) & 1u) {
                    uint32_t px = cx + col * 2u;
                    uint32_t py = y0 + row * 2u;
                    put_px(s, px,     py,     color);
                    put_px(s, px + 1, py,     color);
                    put_px(s, px,     py + 1, color);
                    put_px(s, px + 1, py + 1, color);
                }
            }
        }
        cx += 14u;
    }
    if (cx > x0) {
        z52_osd_flush_rect(s, x0, y0, cx - x0, 14u);
    }
}

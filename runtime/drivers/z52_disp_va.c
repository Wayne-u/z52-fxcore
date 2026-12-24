#include "z52_disp_va.h"
#include "fw_api.h"
#include "z52_hud_addrs.h"

/*
 * Layer 2 — Reusable EXPEED 7 DISP Direct Input View Assist Driver (Pure-RO).
 * ZERO writable .data/.bss/.data.rel.ro, ZERO heap, ZERO libc/libm, ZERO feature policy.
 */

#define VA_CURVE_NODES      33u

/* Exact stock Z5 II C1.20 Mode-0 (m1=0, m0=0, IX=0) .data restore tables */
static const uint8_t k_z52_va_mat_m0_lcd_stock[24] = {
    0x00u, 0x00u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x01u, 0x00u, 0x00u, 0x00u,
};

/* Mode-1 LCD identity passthrough with enB=1, enA=1 so 0x402D9774 actively uploads
 * sRGB EOTF (Curve A) -> Identity 3x3 -> sRGB OETF (Curve B) into DISP LUT-RAM,
 * overwriting any prior N-Log Curve B when stock View Assist (g11) is ON. */
static const uint8_t k_z52_va_mat_m1_lcd_passthrough[24] = {
    0x01u, 0x01u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x01u, 0x00u, 0x00u, 0x00u,
};

static const uint8_t k_z52_va_mat_m0_evf_stock[24] = {
    0x01u, 0x01u, 0x7Cu, 0x03u, 0x7Bu, 0x00u, 0x09u, 0x00u,
    0x06u, 0x00u, 0x11u, 0x04u, 0xE9u, 0xFFu, 0x06u, 0x00u,
    0xEDu, 0xFFu, 0x0Du, 0x04u, 0x01u, 0x00u, 0x00u, 0x00u,
};

/* Stock Z5 II sRGB EOTF Curve A (exact FW_DATA_VA_CURA_LCD_VA / FW_DATA_VA_CURA_M0_LCD_VA) */
static const uint16_t k_z52_va_cra_srgb_y[VA_CURVE_NODES] = {
       0u,   20u,   42u,   74u,  118u,  172u,  240u,  322u,
     416u,  526u,  652u,  792u,  950u, 1124u, 1316u, 1526u,
    1754u, 2000u, 2266u, 2550u, 2854u, 3180u, 3526u, 3892u,
    4280u, 4690u, 5122u, 5576u, 6052u, 6552u, 7076u, 7622u,
    8192u,
};

static const uint16_t k_z52_va_cra_x_stock[31] = {
      32u,  64u,  96u, 128u, 160u, 192u, 224u, 256u,
     288u, 320u, 352u, 384u, 416u, 448u, 480u, 512u,
     544u, 576u, 608u, 640u, 672u, 704u, 736u, 768u,
     800u, 832u, 864u, 896u, 928u, 960u, 992u,
};

static const uint16_t k_z52_va_crb_x_stock[31] = {
       2u,    4u,    6u,    8u,   12u,   16u,   24u,   32u,
      48u,   64u,   96u,  128u,  192u,  256u,  384u,  512u,
     768u, 1024u, 1536u, 2048u, 2560u, 3072u, 3584u, 4096u,
    4608u, 5120u, 5632u, 6144u, 6656u, 7168u, 7680u,
};

static const uint16_t k_z52_va_crb_m0_lcd_y[VA_CURVE_NODES] = {
       0u,   26u,   52u,   78u,  104u,  156u,  206u,  310u,
     406u,  564u,  694u,  904u, 1078u, 1358u, 1588u, 1964u,
    2272u, 2772u, 3184u, 3852u, 4400u, 4872u, 5292u, 5674u,
    6024u, 6350u, 6654u, 6942u, 7216u, 7476u, 7724u, 7962u,
    8190u,
};

static const uint16_t k_z52_va_crb_m0_evf_y[VA_CURVE_NODES] = {
       0u,  256u,  342u,  404u,  456u,  540u,  608u,  720u,
     812u,  962u, 1084u, 1284u, 1448u, 1714u, 1934u, 2288u,
    2580u, 3056u, 3444u, 4078u, 4598u, 5046u, 5444u, 5804u,
    6138u, 6446u, 6736u, 7008u, 7266u, 7514u, 7748u, 7974u,
    8190u,
};

/* ---- Byte-copy & curve packing helpers ---- */

static void copy_u8_to_vol(volatile uint8_t *dst, const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

static void copy_vol_to_vol(volatile uint8_t *dst, volatile const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

static void pack_curve128(uint8_t out[128], const uint16_t ys[33], const uint16_t xs[31]) {
    for (uint32_t i = 0u; i < 33u; i++) {
        uint16_t v = ys[i];
        out[i * 2u]      = (uint8_t)(v & 0xFFu);
        out[i * 2u + 1u] = (uint8_t)((v >> 8) & 0xFFu);
    }
    for (uint32_t i = 0u; i < 31u; i++) {
        uint16_t v = xs[i];
        out[66u + i * 2u]      = (uint8_t)(v & 0xFFu);
        out[66u + i * 2u + 1u] = (uint8_t)((v >> 8) & 0xFFu);
    }
}

/* ---- State Initialization, Backup & Hardware Table Writes ---- */

static volatile z52_disp_va_state_t *disp_va_init_if_needed(void) {
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    if (st->magic == Z52_DISP_VA_MAGIC && st->version == Z52_DISP_VA_VERSION) {
        return st;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_disp_va_state_t); i++) {
        raw[i] = 0u;
    }
    st->version = Z52_DISP_VA_VERSION;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_DISP_VA_MAGIC;
    return st;
}

void z52_disp_va_invalidate_cb(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_VA_CB_WORD_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = old_w | 0xFF00u;
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
    st->cb_inv_count++;
}

void z52_disp_va_ensure_backup(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    if (st->backup_ready != 0u) {
        return;
    }
    copy_vol_to_vol(st->stock_m1_mat_lcd,   (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   24u);
    copy_vol_to_vol(st->stock_m1_mat_evf,   (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   24u);
    copy_vol_to_vol(st->stock_m1_mat_lcd1,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  24u);
    copy_vol_to_vol(st->stock_m1_mat_evf1,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  24u);
    copy_vol_to_vol(st->stock_m1_curb_lcd,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  128u);
    copy_vol_to_vol(st->stock_m1_curb_evf,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  128u);
    copy_vol_to_vol(st->stock_m1_curb_lcd1, (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, 128u);
    copy_vol_to_vol(st->stock_m1_curb_evf1, (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");
    st->backup_ready = 1u;
}

static void disp_va_write_m1_stock_cura(void) {
    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_srgb_y, k_z52_va_cra_x_stock);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD_VA,  cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF_VA,  cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD1_VA, cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF1_VA, cra_stock, 128u);
}

static void disp_va_apply_m1_baseline_hw(volatile z52_disp_va_state_t *st) {
    disp_va_write_m1_stock_cura();
    if (st->base_mat_lcd_va != 0ULL && st->base_mat_evf_va != 0ULL &&
        st->base_curb_lcd_va != 0ULL && st->base_curb_evf_va != 0ULL) {
        const uint8_t *ml = (const uint8_t *)(uintptr_t)st->base_mat_lcd_va;
        const uint8_t *me = (const uint8_t *)(uintptr_t)st->base_mat_evf_va;
        const uint8_t *bl = (const uint8_t *)(uintptr_t)st->base_curb_lcd_va;
        const uint8_t *be = (const uint8_t *)(uintptr_t)st->base_curb_evf_va;
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   ml, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   me, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  ml, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  me, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  bl, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  be, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, bl, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, be, 128u);
    } else if (st->backup_ready != 0u) {
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   st->stock_m1_mat_lcd,   24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   st->stock_m1_mat_evf,   24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  st->stock_m1_mat_lcd1,  24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  st->stock_m1_mat_evf1,  24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  st->stock_m1_curb_lcd,  128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  st->stock_m1_curb_evf,  128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, st->stock_m1_curb_lcd1, 128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, st->stock_m1_curb_evf1, 128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_set_m1_baseline(
    uint32_t       tag,
    const uint8_t *mat_lcd_24,
    const uint8_t *mat_evf_24,
    const uint8_t *curb_lcd_128,
    const uint8_t *curb_evf_128) {
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->baseline_tag     = tag;
    st->base_mat_lcd_va  = (uint64_t)(uintptr_t)mat_lcd_24;
    st->base_mat_evf_va  = (uint64_t)(uintptr_t)mat_evf_24;
    st->base_curb_lcd_va = (uint64_t)(uintptr_t)curb_lcd_128;
    st->base_curb_evf_va = (uint64_t)(uintptr_t)curb_evf_128;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (st->m1_override_active == 0u) {
        disp_va_apply_m1_baseline_hw(st);
    }
}

uint32_t z52_disp_va_get_baseline_tag(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    return st->baseline_tag;
}

uint32_t z52_disp_va_get_m1_override(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    return st->m1_override_active;
}

uint32_t z52_disp_va_is_video_log_tone(void) {
    uint32_t vft = fw_prop_get_u32(FW_PROP_VIDEO_FILE_TYPE);
    uint32_t tone = 0u;
    switch (vft) {
    case 3u: tone = fw_prop_get_u32(FW_PROP_TONE_H265_MOV);  break;
    case 4u: tone = fw_prop_get_u32(FW_PROP_TONE_H265_MP4);  break;
    case 5u: tone = fw_prop_get_u32(FW_PROP_TONE_RAW2);      break;
    case 6u: tone = fw_prop_get_u32(FW_PROP_NRAW_TONE_MODE); break;
    default: return 0u;
    }
    return (tone == FW_TONE_MODE_NLOG) ? 1u : 0u;
}

void z52_disp_va_set_m1_passthrough(void) {
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->m1_override_active = 1u;

    disp_va_write_m1_stock_cura();

    uint8_t curb_lcd[128];
    uint8_t curb_evf[128];
    pack_curve128(curb_lcd, k_z52_va_crb_m0_lcd_y, k_z52_va_crb_x_stock);
    pack_curve128(curb_evf, k_z52_va_crb_m0_evf_y, k_z52_va_crb_x_stock);

    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   k_z52_va_mat_m1_lcd_passthrough, 24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   k_z52_va_mat_m0_evf_stock,       24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  k_z52_va_mat_m1_lcd_passthrough, 24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  k_z52_va_mat_m0_evf_stock,       24u);

    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  curb_lcd, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  curb_evf, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, curb_lcd, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, curb_evf, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");

    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_clear_m1_custom(void) {
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->m1_override_active = 0u;
    disp_va_apply_m1_baseline_hw(st);
}

static const uint64_t k_z52_va_m0_mat_vas[8] = {
    FW_DATA_VA_MAT_M0_LCD_VA,
    FW_DATA_VA_MAT_M0_EVF_VA,
    FW_DATA_VA_MAT_M0_1_LCD_VA,
    FW_DATA_VA_MAT_M0_1_EVF_VA,
    FW_DATA_VA_MAT_M0_IX1_LCD_VA,
    FW_DATA_VA_MAT_M0_IX1_EVF_VA,
    FW_DATA_VA_MAT_M0_1_IX1_LCD_VA,
    FW_DATA_VA_MAT_M0_1_IX1_EVF_VA,
};

static const uint64_t k_z52_va_m0_cura_vas[8] = {
    FW_DATA_VA_CURA_M0_LCD_VA,
    FW_DATA_VA_CURA_M0_EVF_VA,
    FW_DATA_VA_CURA_M0_1_LCD_VA,
    FW_DATA_VA_CURA_M0_1_EVF_VA,
    FW_DATA_VA_CURA_M0_IX1_LCD_VA,
    FW_DATA_VA_CURA_M0_IX1_EVF_VA,
    FW_DATA_VA_CURA_M0_1_IX1_LCD_VA,
    FW_DATA_VA_CURA_M0_1_IX1_EVF_VA,
};

static const uint64_t k_z52_va_m0_curb_vas[8] = {
    FW_DATA_VA_CURB_M0_LCD_VA,
    FW_DATA_VA_CURB_M0_EVF_VA,
    FW_DATA_VA_CURB_M0_1_LCD_VA,
    FW_DATA_VA_CURB_M0_1_EVF_VA,
    FW_DATA_VA_CURB_M0_IX1_LCD_VA,
    FW_DATA_VA_CURB_M0_IX1_EVF_VA,
    FW_DATA_VA_CURB_M0_1_IX1_LCD_VA,
    FW_DATA_VA_CURB_M0_1_IX1_EVF_VA,
};

static void disp_va_ensure_m0_backup(volatile z52_disp_va_state_t *st) {
    if (st->m0_backup_ready != 0u) {
        return;
    }
    for (uint32_t i = 0u; i < 8u; i++) {
        copy_vol_to_vol(st->stock_m0_mat[i],  (volatile const uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  24u);
        copy_vol_to_vol(st->stock_m0_curb[i], (volatile const uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], 128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->m0_backup_ready = 1u;
}

void z52_disp_va_set_m0_from_m1_baseline(uint32_t owner) {
    if (owner == Z52_DISP_VA_M0_OWNER_NONE) {
        return;
    }
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    disp_va_ensure_m0_backup(st);
    st->m0_owner = owner;

    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_srgb_y, k_z52_va_cra_x_stock);

    int has_custom_base = (st->base_mat_lcd_va != 0ULL && st->base_mat_evf_va != 0ULL &&
                           st->base_curb_lcd_va != 0ULL && st->base_curb_evf_va != 0ULL);

    for (uint32_t i = 0u; i < 8u; i++) {
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_cura_vas[i], cra_stock, 128u);
        if (has_custom_base) {
            const uint8_t *ml = (const uint8_t *)(uintptr_t)(((i & 1u) == 0u) ? st->base_mat_lcd_va  : st->base_mat_evf_va);
            const uint8_t *bl = (const uint8_t *)(uintptr_t)(((i & 1u) == 0u) ? st->base_curb_lcd_va : st->base_curb_evf_va);
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  ml,  24u);
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], bl, 128u);
        } else {
            volatile const uint8_t *ml = ((i & 1u) == 0u) ? st->stock_m1_mat_lcd  : st->stock_m1_mat_evf;
            volatile const uint8_t *bl = ((i & 1u) == 0u) ? st->stock_m1_curb_lcd : st->stock_m1_curb_evf;
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  ml,  24u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], bl, 128u);
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_clear_m0_custom(uint32_t owner) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    if (st->m0_owner != owner && owner != Z52_DISP_VA_M0_OWNER_NONE) {
        return;
    }
    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_srgb_y, k_z52_va_cra_x_stock);

    if (st->m0_backup_ready != 0u) {
        for (uint32_t i = 0u; i < 8u; i++) {
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_cura_vas[i], cra_stock,          128u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  st->stock_m0_mat[i],  24u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], st->stock_m0_curb[i], 128u);
        }
    } else {
        uint8_t crb_lcd_stock[128];
        uint8_t crb_evf_stock[128];
        pack_curve128(crb_lcd_stock, k_z52_va_crb_m0_lcd_y, k_z52_va_crb_x_stock);
        pack_curve128(crb_evf_stock, k_z52_va_crb_m0_evf_y, k_z52_va_crb_x_stock);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_M0_LCD_VA, cra_stock,                128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_M0_EVF_VA, cra_stock,                128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_M0_LCD_VA,  k_z52_va_mat_m0_lcd_stock, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_M0_EVF_VA,  k_z52_va_mat_m0_evf_stock, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_M0_LCD_VA, crb_lcd_stock,            128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_M0_EVF_VA, crb_evf_stock,            128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    st->m0_owner = Z52_DISP_VA_M0_OWNER_NONE;
    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_png_cache_evict(uint32_t icon_id) {
    void *list = (void *)(uintptr_t)FW_PNG_CACHE_LIST_VA;
    if (fw_list_is_empty(list) != 0u) {
        return;
    }
    int32_t count = fw_list_count(list);
    if (count < 1 || count > 512) {
        return;
    }
    void *iter = fw_list_begin(list);
    for (int32_t i = 0; i < count; i++) {
        uint32_t *node = (uint32_t *)fw_list_next(list, &iter);
        if (!node) {
            break;
        }
        if (*node == icon_id) {
            *node = 0xFFFFFFFFu;
        }
    }
}

void z52_disp_va_set_lut_hud_state(uint32_t hud_state) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    if (st->lut_hud_state != hud_state) {
        st->lut_hud_state = hud_state;
        st->lut_hud_gen++;
        z52_disp_va_png_cache_evict(FW_ICON_ASSIST_SOLID);
        z52_disp_va_png_cache_evict(FW_ICON_ASSIST_OUTLINE);
    }
}

uint32_t z52_disp_va_get_lut_hud_state(void) {
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    if (st->magic != Z52_DISP_VA_MAGIC || st->version != Z52_DISP_VA_VERSION) {
        return Z52_LUT_HUD_STOCK;
    }
    return st->lut_hud_state;
}

void z52_disp_va_set_lut_hud_forced(uint32_t forced) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    st->lut_hud_forced = forced;
}

uint32_t z52_disp_va_get_lut_hud_forced(void) {
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    if (st->magic != Z52_DISP_VA_MAGIC || st->version != Z52_DISP_VA_VERSION) {
        return 0u;
    }
    return st->lut_hud_forced;
}

uint32_t z52_disp_va_consume_lut_hud_dirty(void) {
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    if (st->magic != Z52_DISP_VA_MAGIC || st->version != Z52_DISP_VA_VERSION) {
        return 0u;
    }
    if (st->lut_hud_gen != st->lut_hud_applied_gen) {
        st->lut_hud_applied_gen = st->lut_hud_gen;
        return 1u;
    }
    return 0u;
}

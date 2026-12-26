#include "false_color.h"
#include "z52_cam_state.h"
#include "z52_lv_pipe.h"
#include "z52_mem.h"
#include "z52_osd.h"
#include "z52_settings.h"

/*
 * Precomputed 256-entry YUV422 LUTs in .rodata (little-endian {Y0, Y1, U, V},
 * BT.601 full-range YUV). Consumed frame-synchronously by runtime/z52_lv_pipe.c
 * on the LiveView NV12/NV16 display submit pipeline (0x402D5C28 -> 0x402D9094),
 * leaving Format 6 OSD 100% untouched for Nikon's native hardware-composited HUD.
 *
 * ARRI IRE bands:
 *   0.0 -  2.5 IRE (  0..  6): Purple    RGB(130,   0, 210)  underexposure clip
 *   2.5 -  4.0 IRE (  7.. 10): Blue      RGB(  0,  60, 235)  deep shadow
 *   4.0 - 38.0 IRE ( 11.. 97): Grayscale RGB(  L,   L,   L)
 *  38.0 - 42.0 IRE ( 98..107): Green     RGB( 30, 215,  50)  18% middle gray
 *  42.0 - 52.0 IRE (108..132): Grayscale RGB(  L,   L,   L)
 *  52.0 - 56.0 IRE (133..143): Pink      RGB(245, 115, 185)  skin tone (+1 stop)
 *  56.0 - 97.0 IRE (144..247): Grayscale RGB(  L,   L,   L)
 *  97.0 - 99.0 IRE (248..252): Yellow    RGB(250, 230,   0)  near-clip warning
 *  99.0 -100.0 IRE (253..255): Red       RGB(240,  20,  20)  highlight clip
 */
const uint32_t k_z52_fc_lut_arri[256] = {
    0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0x54E23E3Eu,
    0x54E23E3Eu, 0x54E23E3Eu, 0x54E23E3Eu, 0x80800B0Bu, 0x80800C0Cu, 0x80800D0Du, 0x80800E0Eu, 0x80800F0Fu,
    0x80801010u, 0x80801111u, 0x80801212u, 0x80801313u, 0x80801414u, 0x80801515u, 0x80801616u, 0x80801717u,
    0x80801818u, 0x80801919u, 0x80801A1Au, 0x80801B1Bu, 0x80801C1Cu, 0x80801D1Du, 0x80801E1Eu, 0x80801F1Fu,
    0x80802020u, 0x80802121u, 0x80802222u, 0x80802323u, 0x80802424u, 0x80802525u, 0x80802626u, 0x80802727u,
    0x80802828u, 0x80802929u, 0x80802A2Au, 0x80802B2Bu, 0x80802C2Cu, 0x80802D2Du, 0x80802E2Eu, 0x80802F2Fu,
    0x80803030u, 0x80803131u, 0x80803232u, 0x80803333u, 0x80803434u, 0x80803535u, 0x80803636u, 0x80803737u,
    0x80803838u, 0x80803939u, 0x80803A3Au, 0x80803B3Bu, 0x80803C3Cu, 0x80803D3Du, 0x80803E3Eu, 0x80803F3Fu,
    0x80804040u, 0x80804141u, 0x80804242u, 0x80804343u, 0x80804444u, 0x80804545u, 0x80804646u, 0x80804747u,
    0x80804848u, 0x80804949u, 0x80804A4Au, 0x80804B4Bu, 0x80804C4Cu, 0x80804D4Du, 0x80804E4Eu, 0x80804F4Fu,
    0x80805050u, 0x80805151u, 0x80805252u, 0x80805353u, 0x80805454u, 0x80805555u, 0x80805656u, 0x80805757u,
    0x80805858u, 0x80805959u, 0x80805A5Au, 0x80805B5Bu, 0x80805C5Cu, 0x80805D5Du, 0x80805E5Eu, 0x80805F5Fu,
    0x80806060u, 0x80806161u, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du,
    0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x80806C6Cu, 0x80806D6Du, 0x80806E6Eu, 0x80806F6Fu,
    0x80807070u, 0x80807171u, 0x80807272u, 0x80807373u, 0x80807474u, 0x80807575u, 0x80807676u, 0x80807777u,
    0x80807878u, 0x80807979u, 0x80807A7Au, 0x80807B7Bu, 0x80807C7Cu, 0x80807D7Du, 0x80807E7Eu, 0x80807F7Fu,
    0x80808080u, 0x80808181u, 0x80808282u, 0x80808383u, 0x80808484u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u,
    0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u,
    0x80809090u, 0x80809191u, 0x80809292u, 0x80809393u, 0x80809494u, 0x80809595u, 0x80809696u, 0x80809797u,
    0x80809898u, 0x80809999u, 0x80809A9Au, 0x80809B9Bu, 0x80809C9Cu, 0x80809D9Du, 0x80809E9Eu, 0x80809F9Fu,
    0x8080A0A0u, 0x8080A1A1u, 0x8080A2A2u, 0x8080A3A3u, 0x8080A4A4u, 0x8080A5A5u, 0x8080A6A6u, 0x8080A7A7u,
    0x8080A8A8u, 0x8080A9A9u, 0x8080AAAAu, 0x8080ABABu, 0x8080ACACu, 0x8080ADADu, 0x8080AEAEu, 0x8080AFAFu,
    0x8080B0B0u, 0x8080B1B1u, 0x8080B2B2u, 0x8080B3B3u, 0x8080B4B4u, 0x8080B5B5u, 0x8080B6B6u, 0x8080B7B7u,
    0x8080B8B8u, 0x8080B9B9u, 0x8080BABAu, 0x8080BBBBu, 0x8080BCBCu, 0x8080BDBDu, 0x8080BEBEu, 0x8080BFBFu,
    0x8080C0C0u, 0x8080C1C1u, 0x8080C2C2u, 0x8080C3C3u, 0x8080C4C4u, 0x8080C5C5u, 0x8080C6C6u, 0x8080C7C7u,
    0x8080C8C8u, 0x8080C9C9u, 0x8080CACAu, 0x8080CBCBu, 0x8080CCCCu, 0x8080CDCDu, 0x8080CECEu, 0x8080CFCFu,
    0x8080D0D0u, 0x8080D1D1u, 0x8080D2D2u, 0x8080D3D3u, 0x8080D4D4u, 0x8080D5D5u, 0x8080D6D6u, 0x8080D7D7u,
    0x8080D8D8u, 0x8080D9D9u, 0x8080DADAu, 0x8080DBDBu, 0x8080DCDCu, 0x8080DDDDu, 0x8080DEDEu, 0x8080DFDFu,
    0x8080E0E0u, 0x8080E1E1u, 0x8080E2E2u, 0x8080E3E3u, 0x8080E4E4u, 0x8080E5E5u, 0x8080E6E6u, 0x8080E7E7u,
    0x8080E8E8u, 0x8080E9E9u, 0x8080EAEAu, 0x8080EBEBu, 0x8080ECECu, 0x8080EDEDu, 0x8080EEEEu, 0x8080EFEFu,
    0x8080F0F0u, 0x8080F1F1u, 0x8080F2F2u, 0x8080F3F3u, 0x8080F4F4u, 0x8080F5F5u, 0x8080F6F6u, 0x8080F7F7u,
    0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0xEE5B5656u, 0xEE5B5656u, 0xEE5B5656u,
};

/*
 * SmallHD IRE 12-band spectrum LUT:
 *    0 -  5 IRE (  0.. 12): Deep Purple RGB( 95,   0, 165)
 *    5 - 10 IRE ( 13.. 25): Dark Blue   RGB( 20,  35, 195)
 *   10 - 20 IRE ( 26.. 51): Blue        RGB( 25, 115, 240)
 *   20 - 30 IRE ( 52.. 76): Cyan        RGB(  0, 195, 220)
 *   30 - 40 IRE ( 77..102): Dark Green  RGB( 25, 155,  55)
 *   40 - 48 IRE (103..122): Green       RGB( 60, 225,  55)  18% middle gray
 *   48 - 56 IRE (123..143): Mid Gray    RGB(155, 155, 155)
 *   56 - 65 IRE (144..165): Pink        RGB(245, 125, 185)  skin tone
 *   65 - 75 IRE (166..191): Light Gray  RGB(195, 195, 195)
 *   75 - 85 IRE (192..216): Yellow      RGB(245, 230,  30)
 *   85 - 95 IRE (217..242): Orange      RGB(250, 130,  15)
 *   95 -100 IRE (243..255): Red         RGB(235,  20,  20)  highlight clip
 */
const uint32_t k_z52_fc_lut_smallhd[256] = {
    0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu,
    0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u,
    0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u,
    0x6BD33131u, 0x6BD33131u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u,
    0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u,
};

static void fc_init_if_needed(volatile z52_false_color_state_t *st) {
    if (st->magic == Z52_FC_MAGIC) {
        return;
    }
    st->version        = Z52_FC_VERSION;
    st->mode           = Z52_FC_MODE_OFF;
    st->active_frames  = 0u;
    st->last_w         = 0u;
    st->last_h         = 0u;
    st->menu_paused    = 0u;
    st->persist_loaded = 0u;
    st->persist_saves  = 0u;
    st->tick_counter   = 0u;
    st->overlay_dirty  = 0u;
    st->active_disp    = 0xFFFFFFFFu;
    st->menu_hits      = 0u;
    st->clear_count    = 0u;
    st->last_astride   = 0u;
    st->_reserved[0]   = 0u;
    (void)z52_lv_pipe_clear_fc_lut();
    z52_mem_wmb();
    st->magic = Z52_FC_MAGIC;
}

void z52_false_color_sync_from_persist(void) {
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);
    if (!st->persist_loaded) {
        uint32_t mode = Z52_FC_MODE_OFF;
        if (z52_setting_read_false_color_mode(&mode) == Z52_SETTING_STATUS_VALID) {
            st->persist_loaded = 1u;
            st->mode           = mode;
            z52_mem_wmb();
            if (mode != Z52_FC_MODE_OFF) {
                z52_gate_arm_from_menu();
            }
        }
    }
    if ((st->_reserved[0] & 2u) == 0u) {
        uint32_t pen = 0u;
        if (z52_setting_read_false_color_photo_en(&pen) == Z52_SETTING_STATUS_VALID) {
            st->_reserved[0] = (pen ? 1u : 0u) | 2u;
            z52_mem_wmb();
        }
    }
}

void z52_false_color_tick(void) {
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);
    z52_false_color_sync_from_persist();

    uint32_t target = Z52_FC_MODE_OFF;
    if (z52_feature_enabled(Z52_FEAT_OSD_OVERLAY)) {
        uint32_t req = st->mode;
        if (req == Z52_FC_MODE_ARRI || req == Z52_FC_MODE_SMALLHD) {
            target = req;
        }
    }

    uint32_t photo_en   = (st->_reserved[0] & 1u);
    uint32_t shoot_mode = z52_cam_shoot_mode();
    uint32_t disp_state = z52_cam_disp_state();
    z52_lv_pipe_set_fc_allow_photo((int)photo_en);

    int mode_ok = (shoot_mode == 1u) || (photo_en && shoot_mode == 0u);
    if (target == Z52_FC_MODE_OFF || !mode_ok) {
        if (z52_lv_pipe_clear_fc_lut()) {
            st->clear_count++;
        }
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_FC;
        st->menu_paused   = 0u;
        st->overlay_dirty = 0u;
        return;
    }

    const uint32_t *lut = (target == Z52_FC_MODE_ARRI)
        ? k_z52_fc_lut_arri
        : k_z52_fc_lut_smallhd;

    (void)z52_lv_pipe_set_fc_lut(lut);

    /* Keep the FC request armed while in menu / EVF-LCD transition (disp_state > 1)
     * so z52_lv_pipe.c resumes immediately on the first LiveView frame without
     * waiting for the periodic tick; z52_lv_pipe.c gates pixel writes on disp_state <= 1. */
    if (disp_state > 1u) {
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_FC;
        st->menu_paused   = 1u;
        st->overlay_dirty = 0u;
        return;
    }
    z52_core_ram()->osd.active_mask |= Z52_OSD_OWNER_FC;
    st->menu_paused   = 0u;
    st->overlay_dirty = 1u;
    st->active_disp   = 1u;
    z52_lv_pipe_stats_t lv_st;
    z52_lv_pipe_get_stats(&lv_st);
    st->active_frames = lv_st.fc_frames;
    if (lv_st.last_w != 0u && lv_st.last_h != 0u) {
        st->last_w = lv_st.last_w;
        st->last_h = lv_st.last_h;
    }
}

/* ---- Native Video Recording Menu callbacks (registered via PageSpec) ---- */

uint32_t z52_false_color_menu_get(void) {
    z52_false_color_sync_from_persist();
    volatile z52_false_color_state_t *st = z52_false_color_state();
    if (st->magic != Z52_FC_MAGIC) {
        return Z52_FC_MODE_OFF;
    }
    uint32_t m = st->mode;
    return (m <= Z52_FC_MODE_MAX) ? m : Z52_FC_MODE_OFF;
}

void z52_false_color_menu_pick(uint32_t mode) {
    if (mode > Z52_FC_MODE_MAX) {
        mode = Z52_FC_MODE_OFF;
    }
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);

    st->persist_loaded = 1u;
    st->mode           = mode;
    st->tick_counter   = Z52_FC_TICK_DIV;
    z52_mem_wmb();

    if (mode != Z52_FC_MODE_OFF) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_false_color_mode(mode);
    st->persist_saves++;
    z52_false_color_tick();
}

uint32_t z52_false_color_photo_menu_get(void) {
    z52_false_color_sync_from_persist();
    volatile z52_false_color_state_t *st = z52_false_color_state();
    if (st->magic != Z52_FC_MAGIC) {
        return 0u;
    }
    return (st->_reserved[0] & 1u);
}

void z52_false_color_photo_menu_pick(uint32_t en) {
    uint32_t val = en ? 1u : 0u;
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);

    st->_reserved[0] = val | 2u;
    if (val != 0u) {
        if (st->mode == Z52_FC_MODE_OFF) {
            st->persist_loaded = 1u;
            st->mode           = Z52_FC_MODE_ARRI;
            (void)z52_setting_set_false_color_mode(Z52_FC_MODE_ARRI);
        }
        z52_gate_arm_from_menu();
    }
    z52_mem_wmb();
    (void)z52_setting_set_false_color_photo_en(val);
    st->persist_saves++;
    z52_false_color_tick();
}

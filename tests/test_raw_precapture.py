"""Host C fault-injection, pure-RO ELF, ROM audit, and static/dynamic build tests for raw_precapture."""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from features import ALL_FEATURES, PRESETS, REGISTRY, resolve_features
from firmware.z52_c120.symbols import FW_FUNCS, STATE_RAM_VA
from tests.helpers import assert_aarch64_pure_ro, compile_and_run_host_c
from z52patch.builder import PatchBuilder, RamAllocator
from z52patch.image import Image, branch
from z52patch.slots import LOADER_HOOK_SLOTS, resolve_dynamic_hook_registrations

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "z52_c120"
RUNTIME_DIR = ROOT / "runtime"
FEAT_DIR = ROOT / "features" / "photo" / "raw_precapture"
STOCK_MAIN_BI = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"

HOST_C_HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "raw_precapture.h"
#include "z52_hud.h"
#include "z52_loader_api.h"

/* ---- Mock firmware / runtime state ---- */
static z52_raw_precap_state_t g_state;
static int      g_gate_enabled = 1;
static uint32_t g_user_qual    = FW_STILL_MODE_RAW_JPG;
static uint32_t g_movie_rec    = 0u;
static uint32_t g_precap_depth = 15u;
static uint32_t g_pool_free_3f = 100u;
static uint32_t g_pool_free_3e = 30u;
static uint32_t g_pool_free_29 = 4u;
static uint32_t g_pool_free_35 = 6u;

static uint32_t g_crop_calls   = 0u;
static uint32_t g_last_crop_q_mode = 99u;
static uint32_t g_free_calls   = 0u;
static int      g_backup = 0;
static void    *g_last_freed_e = NULL;

/* Live UI/HUD mock properties & recorded hide/disable calls */
static uint32_t g_prop_hsfc_en   = 1u;
static uint32_t g_prop_hsfc_spd  = FW_HSFC_SPEED_C15;
static uint32_t g_prop_special   = 0u;
static uint32_t g_prop_img_area  = FW_IMG_AREA_FX;
static uint32_t g_prop_aspect    = 0u;
static uint32_t g_prop_tone_mode = 0u;
static uint32_t g_prop_eff_qual  = FW_STILL_MODE_JPG;
static uint32_t g_prop_eff_jpg_q = FW_JPG_QUAL_NORMAL;
static uint32_t g_hidden_items[32];
static uint32_t g_hidden_vals[32];
static uint32_t g_hidden_count   = 0u;
static uint32_t g_prop_lv_hud_qual = FW_LV_HUD_QUAL_NORM;

z52_raw_precap_state_t *z52_raw_precap_host_state(void) { return &g_state; }
int z52_feature_enabled(uint32_t bit) { return (bit == Z52_FEAT_RAW_PRECAP) ? g_gate_enabled : 1; }
uint32_t z52_still_host_movie_rec_state(void) { return g_movie_rec; }
uint32_t z52_still_host_precap_depth(void) { return g_precap_depth; }

void z52_ui_host_set_item_disabled(void *window, uint32_t item_id, uint32_t disabled) {
    (void)window; (void)item_id; (void)disabled;
}

void z52_ui_host_set_item_hidden(void *window, uint32_t item_id, uint32_t hide) {
    (void)window;
    assert(g_hidden_count < 32u);
    g_hidden_items[g_hidden_count] = item_id;
    g_hidden_vals[g_hidden_count]  = hide;
    g_hidden_count++;
}

void z52_hud_host_prop_set(uint32_t prop_id, uint32_t val) {
    assert(prop_id == FW_PROP_ID_LV_HUD_QUAL);
    g_prop_lv_hud_qual = val;
}

uint32_t fw_prop_get_u32(uint32_t prop_id) {
    switch (prop_id) {
        case FW_PROP_ID_USER_QUAL:    return g_user_qual;
        case FW_PROP_ID_HSFC_ENABLE:  return g_prop_hsfc_en;
        case FW_PROP_ID_HSFC_SPEED:   return g_prop_hsfc_spd;
        case FW_PROP_ID_SPECIAL_CAP:  return g_prop_special;
        case FW_PROP_ID_EFF_IMG_AREA: return g_prop_img_area;
        case FW_PROP_ID_ASPECT:       return g_prop_aspect;
        case FW_PROP_ID_TONE_MODE:    return g_prop_tone_mode;
        case FW_PROP_ID_EFF_QUAL:     return g_prop_eff_qual;
        case FW_PROP_ID_EFF_JPG_QUAL: return g_prop_eff_jpg_q;
        case FW_PROP_ID_LV_HUD_QUAL:  return g_prop_lv_hud_qual;
        default: assert(0 && "unexpected prop_id"); return 0u;
    }
}

uint32_t fw_he_strip_free(void *e_obj) {
    assert(e_obj != NULL); /* Stock 0x4101F670 crashes on NULL */
    g_free_calls++;
    g_last_freed_e = e_obj;
    return 1u;
}

uint32_t fw_imb_pool_free_query(uint32_t pid, uint32_t req_sz) {
    (void)req_sz;
    if (pid == FW_IMB_PID_HE_STRIP) return g_pool_free_3f;
    if (pid == FW_IMB_PID_Y_STREAM) return g_pool_free_3e;
    if (pid == FW_IMB_PID_RAW_WORK) return g_pool_free_29;
    if (pid == FW_IMB_PID_FILE_G1)  return g_pool_free_35;
    return 0u;
}

void fw_calc_crop_area(const void *q_ptr, void *out_28b) {
    g_crop_calls++;
    uint32_t mode = *(const uint32_t *)((const uint8_t *)q_ptr + FW_Q_OFF_FILE_MODE);
    uint32_t area = *(const uint32_t *)((const uint8_t *)q_ptr + FW_Q_OFF_IMG_AREA);
    g_last_crop_q_mode = mode;
    uint16_t *o = (uint16_t *)out_28b;
    memset(o, 0, 28u);
    if (mode <= 1u) {
        o[8]  = 8u;
        o[9]  = (area == FW_IMG_AREA_DX) ? 8u : 4u;
        o[10] = (area == FW_IMG_AREA_DX) ? 3992u : 6056u;
        o[11] = (area == FW_IMG_AREA_DX) ? 2664u : 4036u;
    }
}

/* ---- Synthetic frame fixtures ---- */
typedef struct sim_alloc {
    uint64_t raw_base;
    uint32_t raw_cap;
    uint32_t pad;
} sim_alloc_t;

typedef struct sim_frame {
    uint8_t     A[0x400];
    uint8_t     M[0x2600];
    uint8_t     R[0x800];
    uint8_t     E[0x80];
    sim_alloc_t E_alloc;
    uint8_t     Y[0x200];
    uint8_t     entry_raw[0x2D8];
    uint8_t     entry_jpg[0x2D8];
    uint8_t     param[0x40];
} sim_frame_t;

static void wr32(void *p, uint32_t off, uint32_t v) { *(uint32_t *)((uint8_t *)p + off) = v; }
static void wr16(void *p, uint32_t off, uint16_t v) { *(uint16_t *)((uint8_t *)p + off) = v; }
static void wr64(void *p, uint32_t off, uint64_t v) { *(uint64_t *)((uint8_t *)p + off) = v; }
static uint32_t rd32(const void *p, uint32_t off) { return *(const uint32_t *)((const uint8_t *)p + off); }
static uint64_t rd64(const void *p, uint32_t off) { return *(const uint64_t *)((const uint8_t *)p + off); }

static void reset_env(void) {
    memset(&g_state, 0, sizeof(g_state));
    g_gate_enabled = 1;
    g_user_qual    = FW_STILL_MODE_RAW_JPG;
    g_movie_rec    = 0u;
    g_precap_depth = 15u;
    g_pool_free_3f = 100u;
    g_pool_free_3e = 30u;
    g_pool_free_29 = 4u;
    g_pool_free_35 = 6u;
    g_crop_calls   = 0u;
    g_last_crop_q_mode = 99u;
    g_free_calls   = 0u;
    g_backup = 0;
    g_prop_hsfc_en   = 1u;
    g_prop_hsfc_spd  = FW_HSFC_SPEED_C15;
    g_prop_special   = 0u;
    g_prop_img_area  = FW_IMG_AREA_FX;
    g_prop_aspect    = 0u;
    g_prop_tone_mode = 0u;
    g_prop_eff_qual  = FW_STILL_MODE_JPG;
    g_prop_eff_jpg_q = FW_JPG_QUAL_NORMAL;
    g_hidden_count   = 0u;
    g_prop_lv_hud_qual = FW_LV_HUD_QUAL_NORM;
    g_last_freed_e = NULL;
}

static void init_frame(sim_frame_t *f, uint32_t speed, uint32_t seq, uint8_t is_old) {
    memset(f, 0, sizeof(*f));
    /* M: valid FX 3:2 HSFC+ C15/C30 SDR SD-only cat=3 mode=3 */
    wr32(f->M, FW_M_OFF_CAT,         FW_STILL_CAT_HSFC);
    wr32(f->M, FW_M_OFF_FRAME_SEQ,   seq);
    f->M[Z52_M_OFF_OLD_PRECAP] = is_old;
    wr32(f->M, FW_M_OFF_Q_BASE + FW_Q_OFF_IMG_AREA, FW_IMG_AREA_FX);
    wr32(f->M, FW_M_OFF_ASPECT,      0u);
    wr32(f->M, FW_M_OFF_JPG_QUAL,    FW_JPG_QUAL_NORMAL);
    wr32(f->M, FW_M_OFF_FILE_MODE,   FW_STILL_MODE_JPG); /* Backend stays mode=3! */
    wr32(f->M, FW_M_OFF_HEIF_FLAG,   0u);
    wr32(f->M, FW_M_OFF_GROUP_ROUTE, 0u);
    wr32(f->M, FW_M_OFF_HSFC_ACTIVE, 1u);
    wr32(f->M, FW_M_OFF_HSFC_SPEED,  speed);

    /* E: valid FX 6064x4040 HE strip in Image Bank PA 0x0840000000 */
    f->E_alloc.raw_base = FW_MMU_IMG_PA_BASE + 0x00100000ULL;
    f->E_alloc.raw_cap  = FW_IMB_HE_STRIP_CAP_FX;
    wr64(f->E, Z52_E_OFF_ALLOC_INFO, (uint64_t)(uintptr_t)&f->E_alloc);
    wr32(f->E, Z52_E_OFF_COMP,       Z52_STILL_RAW_COMP_HE);
    wr32(f->E, Z52_E_OFF_BIT_CODE,   Z52_STILL_BIT_CODE_14);
    wr16(f->E, FW_E_OFF_WIDTH,       6064u);
    wr16(f->E, FW_E_OFF_HEIGHT,      4040u);
    wr64(f->E, FW_E_OFF_DATA_PTR,    f->E_alloc.raw_base);

    /* R: links M & E */
    wr64(f->R, FW_R_OFF_META_M,      (uint64_t)(uintptr_t)f->M);
    wr64(f->R, FW_R_OFF_HE_STRIP_E,  (uint64_t)(uintptr_t)f->E);
    wr64(f->R, FW_R_OFF_FILE_Y,      (uint64_t)(uintptr_t)f->Y);

    /* Y: all 4 previews populated & done */
    f->Y[Z52_Y_OFF_DONE_FULL] = 1u;
    f->Y[Z52_Y_OFF_DONE_640]  = 1u;
    f->Y[Z52_Y_OFF_DONE_1620] = 1u;
    f->Y[Z52_Y_OFF_DONE_160]  = 1u;
    wr64(f->Y, FW_Y_OFF_DESC_FULL_JPG  + Z52_Y_JPG_DESC_OFF_PTR, FW_MMU_IMG_PA_BASE + 0x02000000ULL);
    wr32(f->Y, FW_Y_OFF_DESC_FULL_JPG  + Z52_Y_JPG_DESC_OFF_LEN, 0x54321u);
    wr64(f->Y, FW_Y_OFF_DESC_PREV_640  + Z52_Y_JPG_DESC_OFF_PTR, FW_MMU_IMG_PA_BASE + 0x02100000ULL);
    wr32(f->Y, FW_Y_OFF_DESC_PREV_640  + Z52_Y_JPG_DESC_OFF_LEN, 0x3000u);
    wr64(f->Y, FW_Y_OFF_DESC_PREV_1620 + Z52_Y_JPG_DESC_OFF_PTR, FW_MMU_IMG_PA_BASE + 0x02200000ULL);
    wr32(f->Y, FW_Y_OFF_DESC_PREV_1620 + Z52_Y_JPG_DESC_OFF_LEN, 0x12345u);
    wr64(f->Y, FW_Y_OFF_DESC_THUMB_160 + Z52_Y_JPG_DESC_OFF_PTR, FW_MMU_IMG_PA_BASE + 0x02300000ULL);
    wr32(f->Y, FW_Y_OFF_DESC_THUMB_160 + Z52_Y_JPG_DESC_OFF_LEN, 0x100u);

    /* Reserve param block */
    wr64(f->param, FW_RESERVE_PARAM_OFF_M, (uint64_t)(uintptr_t)f->M);
    wr64(f->param, FW_RESERVE_PARAM_OFF_Q, (uint64_t)(uintptr_t)(f->M + FW_M_OFF_Q_BASE));
}

static void call_handoff(sim_frame_t *f) {
    uint64_t regs[8] = { (uint64_t)(uintptr_t)f->A, (uint64_t)(uintptr_t)f->M };
    z52_raw_precap_handoff_before(regs);
    z52_raw_precap_handoff_after(regs);
}

static void call_submit(sim_frame_t *f) {
    uint64_t regs[8] = { (uint64_t)(uintptr_t)f->R, 1u };
    z52_raw_precap_submit_before(regs);
}

/* Simulates stock 0x40F57710 honoring param->Q+0x28 (or atomic rollback if fail_reserve!=0). */
static uint32_t call_reserve(sim_frame_t *f, uint32_t base_fid, int fail_reserve) {
    uint64_t regs[8] = {
        (uint64_t)(uintptr_t)f->param,
        (uint64_t)(uintptr_t)(f->R + FW_R_OFF_G1_IDS),
        (uint64_t)(uintptr_t)(f->R + FW_R_OFF_G2_IDS),
    };
    z52_raw_precap_reserve_before(regs);

    /* Inspect Q passed to stock 0x40F57710 */
    uint64_t q_used_va = rd64(f->param, FW_RESERVE_PARAM_OFF_Q);
    uint32_t seen_mode = rd32((const void *)(uintptr_t)q_used_va, FW_Q_OFF_FILE_MODE);

    uint8_t *g1 = f->R + FW_R_OFF_G1_IDS;
    memset(g1, 0, 36u);
    if (!fail_reserve) {
        wr32(g1, 0x00u, 1u);
        if (seen_mode == FW_STILL_MODE_RAW_JPG) {
            wr32(g1, 0x04u, 2u);
            wr32(g1, 0x08u, (base_fid << 5) | Z52_STILL_FILE_KIND_JPEG);
            wr32(g1, 0x0Cu, (base_fid << 5) | Z52_STILL_FILE_KIND_RAW);
        } else if (seen_mode == FW_STILL_MODE_RAW) {
            wr32(g1, 0x04u, 1u);
            wr32(g1, 0x08u, (base_fid << 5) | Z52_STILL_FILE_KIND_RAW);
        } else {
            wr32(g1, 0x04u, 1u);
            wr32(g1, 0x08u, (base_fid << 5) | Z52_STILL_FILE_KIND_JPEG);
        }
        if (g_backup) {
            wr32(g1, 0u, 2u);
            wr32(g1, 16u, rd32(g1, 4u));
            for (uint32_t j = 0; j < rd32(g1, 4u); j++) {
                wr32(g1, 20u + 4u*j, rd32(g1, 8u + 4u*j) | (1u << 29));
            }
        }
    }
    z52_raw_precap_reserve_after(regs);
    /* Verify Q pointer restored to original M+0x26C and M+0x294 stayed 3 */
    assert(rd64(f->param, FW_RESERVE_PARAM_OFF_Q) == (uint64_t)(uintptr_t)(f->M + FW_M_OFF_Q_BASE));
    assert(rd32(f->M, FW_M_OFF_FILE_MODE) == FW_STILL_MODE_JPG);
    return seen_mode;
}

static uint64_t call_tdec_e_rel(sim_frame_t *f) {
    uint64_t regs[Z52_COND_SKIP_REGS_COUNT];
    memset(regs, 0, sizeof(regs));
    regs[23] = (uint64_t)(uintptr_t)f->R;
    z52_raw_precap_tdec_e_rel_before(regs);
    if (regs[Z52_COND_SKIP_REG_IDX] == 0ULL) {
        uint64_t e = rd64(f->R, FW_R_OFF_HE_STRIP_E);
        if (e != 0ULL) {
            fw_he_strip_free((void *)(uintptr_t)e);
            wr64(f->R, FW_R_OFF_HE_STRIP_E, 0ULL);
        }
    }
    return regs[Z52_COND_SKIP_REG_IDX];
}

static void setup_nef_entry(sim_frame_t *f, uint32_t file_id) {
    memset(f->entry_raw, 0, sizeof(f->entry_raw));
    wr64(f->entry_raw, 0x00u, (uint64_t)(uintptr_t)(f->Y + FW_Y_OFF_DESC_RAW));
    wr64(f->entry_raw, 0x18u, (uint64_t)(uintptr_t)(f->Y + FW_Y_OFF_DESC_THUMB_160));
    wr32(f->entry_raw, Z52_ENTRY_OFF_FILE_ID, file_id);
    wr64(f->entry_raw, Z52_ENTRY_OFF_META_M,  (uint64_t)(uintptr_t)f->M);
}

/* R4 GoodD/GoodE. NEF prep returns the aligned header size, not a status. */
#define NEF_HEADER_BYTES 0xD600u
static void call_file_prep(sim_frame_t *f, uint32_t grp, uint32_t mode, uint32_t header_bytes) {
    uint8_t *ent = (mode == FW_STILL_FILE_WRITE_MODE_NEF) ? f->entry_raw : f->entry_jpg;
    uint64_t regs[8] = { grp, mode, (uint64_t)(uintptr_t)(ent + FW_FILE_ENTRY_PAYLOAD_OFF) };
    z52_raw_precap_file_prep_before(regs);
    regs[0] = header_bytes; /* Trampoline overwrites regs[0..1], preserves regs[2..7] */
    regs[1] = 0ULL;
    z52_raw_precap_file_prep_after(regs);
}

static void write_entry(uint8_t *ent, uint32_t grp, uint32_t mode, uint32_t rc) {
    uint64_t regs[8] = { grp, mode, (uint64_t)(uintptr_t)(ent + FW_FILE_ENTRY_PAYLOAD_OFF) };
    z52_raw_precap_file_write_before(regs);
    regs[0] = rc;
    regs[1] = 0ULL;
    z52_raw_precap_file_write_after(regs);
}

static void call_file_write(sim_frame_t *f, uint32_t grp, uint32_t mode, uint32_t rc) {
    write_entry(mode == FW_STILL_FILE_WRITE_MODE_NEF ? f->entry_raw : f->entry_jpg, grp, mode, rc);
}

static uint64_t call_frame_dtor(sim_frame_t *f) {
    uint64_t regs[Z52_COND_SKIP_REGS_COUNT];
    memset(regs, 0, sizeof(regs));
    regs[19] = (uint64_t)(uintptr_t)f->R;
    z52_raw_precap_frame_dtor_e_before(regs);
    if (regs[Z52_COND_SKIP_REG_IDX] == 0ULL) {
        uint64_t e = rd64(f->R, FW_R_OFF_HE_STRIP_E);
        if (e != 0ULL) {
            fw_he_strip_free((void *)(uintptr_t)e);
            wr64(f->R, FW_R_OFF_HE_STRIP_E, 0ULL);
        }
    }
    return regs[Z52_COND_SKIP_REG_IDX];
}

/* ---- Layer 2 unit checks ---- */
static void test_layer2_helpers(void) {
    /* Exact CBR lengths & overflow rejection */
    assert(z52_still_compute_tenc_len(6064u, 4040u, 30u, 0x0Cu) == 0x008C2E00u);
    assert(z52_still_compute_tenc_len(4000u, 2256u, 30u, 0x0Cu) == 0x0033A200u);
    assert(z52_still_compute_tenc_len(6064u, 4040u, 40u, 0x0Au) == 0x00BAEA00u);
    assert(z52_still_compute_tenc_len(0u, 4040u, 30u, 0x0Cu) == 0u);
    assert(z52_still_compute_tenc_len(65535u, 65535u, 30u, 0x0Cu) == 0u); /* 32-bit overflow */
    assert(z52_still_compute_tenc_len(6064u, 4040u, 30u, 0x99u) == 0u);   /* unknown req */

    /* HE strip validation positive & negative cases */
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    z52_he_strip_view_t v;
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 1);
    assert(v.tenc_len == 0x008C2E00u && v.usable_cap == FW_IMB_HE_STRIP_CAP_FX);

    /* Unaligned raw_base (+0x40 -> aligned +0x200) within slack: PASS */
    f.E_alloc.raw_base = FW_MMU_IMG_PA_BASE + 0x40ULL;
    wr64(f.E, FW_E_OFF_DATA_PTR, FW_MMU_IMG_PA_BASE + 0x200ULL);
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 1);
    assert(v.usable_cap == FW_IMB_HE_STRIP_CAP_FX - 0x1C0u);

    /* Post-align insufficient space: FAIL */
    f.E_alloc.raw_cap = 0x008C2E00u;
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 0);

    /* Req 0x0A, NULL, OOB addr, u64 wrap, unaligned E+0x40: all FAIL */
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    assert(z52_still_validate_he_strip(NULL, 0x0Cu, &v) == 0);
    assert(z52_still_validate_he_strip(f.E, 0x0Au, &v) == 0);
    f.E_alloc.raw_base = 0x0800000000ULL; /* unmapped gap < 0x0840000000 */
    wr64(f.E, FW_E_OFF_DATA_PTR, 0x0800000000ULL);
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 0);
    f.E_alloc.raw_base = 0xFFFFFFFFFFFFFE80ULL;
    wr64(f.E, FW_E_OFF_DATA_PTR, 0ULL);
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 0);
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    wr64(f.E, FW_E_OFF_DATA_PTR, f.E_alloc.raw_base + 4ULL); /* unaligned E+0x40 */
    assert(z52_still_validate_he_strip(f.E, 0x0Cu, &v) == 0);
    assert(z52_still_free_he_strip(NULL) == 0u && g_free_calls == 0u);
}

/* ---- Scenarios 1 & 2: Normal C15/C30 RAW+JPEG Normal & RAW-only ---- */
static void test_normal_c15_c30_raw_jpg_and_raw_only(void) {
    static const struct { uint32_t speed; uint32_t pref; uint32_t exp_mode; } cases[] = {
        { FW_HSFC_SPEED_C15, FW_STILL_MODE_RAW_JPG, FW_STILL_MODE_RAW_JPG },
        { FW_HSFC_SPEED_C30, FW_STILL_MODE_RAW_JPG, FW_STILL_MODE_RAW_JPG },
        { FW_HSFC_SPEED_C15, FW_STILL_MODE_RAW,     FW_STILL_MODE_RAW     },
        { FW_HSFC_SPEED_C30, FW_STILL_MODE_RAW,     FW_STILL_MODE_RAW     },
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        reset_env();
        g_user_qual = cases[i].pref;
        sim_frame_t f;
        init_frame(&f, cases[i].speed, 1u, 1u);
        uint8_t y_snap[sizeof(f.Y)];
        memcpy(y_snap, f.Y, sizeof(y_snap));

        call_handoff(&f);
        assert(rd32(f.M, FW_M_OFF_NEF_COMP_TAG) == FW_STILL_META_RAW_COMP_HE);
        assert(g_crop_calls == 1u && g_last_crop_q_mode == FW_STILL_MODE_RAW_JPG);
        assert(rd32(f.M, FW_M_OFF_FILE_MODE) == FW_STILL_MODE_JPG);

        call_submit(&f);
        uint32_t seen_mode = call_reserve(&f, 100u + (uint32_t)i, 0);
        assert(seen_mode == cases[i].exp_mode);
        assert(g_state.diag.reserved_ok == 1u);

        uint32_t raw_id = ((100u + (uint32_t)i) << 5) | Z52_STILL_FILE_KIND_RAW;
        if (cases[i].exp_mode == FW_STILL_MODE_RAW) {
            assert(g_state.frames[0].g1_jpg_id == Z52_STILL_FILE_ID_INVALID);
        } else {
            assert(g_state.frames[0].g1_jpg_id == (((100u + (uint32_t)i) << 5) | Z52_STILL_FILE_KIND_JPEG));
        }

        /* TDEC skips early free and transfers E to PATCH_OWNED */
        assert(call_tdec_e_rel(&f) == 1ULL);
        assert(g_free_calls == 0u && rd64(f.R, FW_R_OFF_HE_STRIP_E) == (uint64_t)(uintptr_t)f.E);

        /* File prep redirects entry[0..6] with zero mutation of shared Y */
        setup_nef_entry(&f, raw_id);
        call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);
        assert(g_free_calls == 0u && g_state.diag.active_count == 1u);
        assert(g_state.diag.prep_ok == 1u && g_state.diag.prep_fail == 0u);
        assert(g_state.frames[0].nef_header_bytes == NEF_HEADER_BYTES);
        assert(memcmp(f.Y, y_snap, sizeof(y_snap)) == 0);
        assert(rd64(f.entry_raw, 0x00u) == (uint64_t)(uintptr_t)g_state.frames[0].raw_desc);
        assert(rd64(f.entry_raw, 0x08u) == (uint64_t)(uintptr_t)(f.Y + FW_Y_OFF_DESC_PREV_640));
        assert(rd64(f.entry_raw, 0x10u) == (uint64_t)(uintptr_t)(f.Y + FW_Y_OFF_DESC_PREV_1620));
        assert(rd64(f.entry_raw, 0x18u) == (uint64_t)(uintptr_t)(f.Y + FW_Y_OFF_DESC_THUMB_160));
        assert(rd64(f.entry_raw, 0x20u) == (uint64_t)(uintptr_t)(f.Y + FW_Y_OFF_DESC_FULL_JPG));
        assert(rd64(f.entry_raw, 0x28u) == 0ULL && rd64(f.entry_raw, 0x30u) == 0ULL);
        assert(g_state.frames[0].raw_desc[0] == 3u && g_state.frames[0].raw_desc[6] == 0x008C2E00u);

        /* File write finishes -> frees E exactly ONCE, clears [R+0x6C0], reclaims slot */
        call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
        assert(g_free_calls == 1u && g_last_freed_e == f.E);
        assert(rd64(f.R, FW_R_OFF_HE_STRIP_E) == 0ULL);
        assert(g_state.diag.active_count == 0u && g_state.diag.writes_ok == 1u);

        /* Subsequent destructor is a clean no-op (still 1 free total) */
        assert(call_frame_dtor(&f) == 0ULL);
        assert(g_free_calls == 1u);
    }
}

/* ---- Scenarios 3 & 4: JPEG passthrough & full rejection matrix ---- */
static void test_jpeg_passthrough_and_rejection_matrix(void) {
    /* Scenario 3: JPEG preference passthrough */
    reset_env();
    g_user_qual = FW_STILL_MODE_JPG;
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    call_handoff(&f);
    assert(g_state.diag.rej_pref_jpg == 1u && g_state.diag.admitted == 0u && g_crop_calls == 0u);
    call_submit(&f);
    assert(call_reserve(&f, 200u, 0) == FW_STILL_MODE_JPG);
    assert(call_tdec_e_rel(&f) == 0ULL && g_free_calls == 1u);

    /* Scenario 4: Table-driven rejection matrix (note: d3=OFF / depth=0 is now ADMITTED for C15/C30 normal burst!) */
    enum { R_DX, R_ASPECT, R_HEIF, R_TETHER, R_MOVREC, R_C120, R_C60, R_CHP, R_DEMO, R_BADSTRIP };
    for (int kind = R_DX; kind <= R_BADSTRIP; kind++) {
        reset_env();
        init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
        switch (kind) {
            case R_DX:       wr32(f.M, FW_M_OFF_Q_BASE + FW_Q_OFF_IMG_AREA, FW_IMG_AREA_DX); break;
            case R_ASPECT:   wr32(f.M, FW_M_OFF_ASPECT, 1u); break;
            case R_HEIF:     wr32(f.M, FW_M_OFF_HEIF_FLAG, 1u); break;
            case R_TETHER:   wr32(f.M, FW_M_OFF_GROUP_ROUTE, 2u); break;
            case R_MOVREC:   g_movie_rec = 2u; break;
            case R_C120:     wr32(f.M, FW_M_OFF_HSFC_SPEED, FW_HSFC_SPEED_C120); break;
            case R_C60:      wr32(f.M, FW_M_OFF_HSFC_SPEED, FW_HSFC_SPEED_C60); break;
            case R_CHP:      wr32(f.M, FW_M_OFF_HSFC_SPEED, 2u); break;
            case R_DEMO:     f.M[FW_M_OFF_SKIP_FILE] = 1u; break;
            case R_BADSTRIP: f.E_alloc.raw_cap = 0x1000u; break; /* smaller than L_tenc */
        }
        call_handoff(&f);
        call_submit(&f);
        assert(call_reserve(&f, 300u + (uint32_t)kind, 0) == FW_STILL_MODE_JPG);
        assert(g_state.diag.reserved_ok == 0u && g_state.diag.active_count == 0u);
        assert(g_state.diag.rejected_total >= 1u);
        if (kind == R_DX || kind == R_ASPECT) assert(g_state.diag.rej_area == 1u);
        if (kind == R_HEIF)     assert(g_state.diag.rej_sdr == 1u);
        if (kind == R_TETHER)   assert(g_state.diag.rej_route == 1u);
        if (kind == R_BADSTRIP) assert(g_state.diag.rej_invalid_strip == 1u);
        if (kind >= R_MOVREC && kind <= R_DEMO) assert(g_state.diag.rej_mode == 1u);
        assert(call_tdec_e_rel(&f) == 0ULL && g_free_calls == 1u);
    }
}

/* ---- Scenario 5: Gate revocation mid-flight ---- */
static void test_gate_revocation_mid_flight(void) {
    reset_env();
    sim_frame_t f1, f2;
    init_frame(&f1, FW_HSFC_SPEED_C30, 1u, 1u);
    init_frame(&f2, FW_HSFC_SPEED_C30, 2u, 0u);

    /* Frame 1 admitted & committed while gate=1 */
    call_handoff(&f1);
    call_submit(&f1);
    assert(call_reserve(&f1, 401u, 0) == FW_STILL_MODE_RAW_JPG);

    /* Revoke gate mid-burst! */
    g_gate_enabled = 0;

    /* Frame 2 MUST be rejected */
    call_handoff(&f2);
    assert(g_state.diag.rej_gate == 1u);
    call_submit(&f2);
    assert(call_reserve(&f2, 402u, 0) == FW_STILL_MODE_JPG);

    /* Already-committed Frame 1 MUST still drain cleanly through TDEC/prep/write/free! */
    assert(call_tdec_e_rel(&f1) == 1ULL);
    setup_nef_entry(&f1, (401u << 5) | Z52_STILL_FILE_KIND_RAW);
    call_file_prep(&f1, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);
    call_file_write(&f1, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
    assert(g_free_calls == 1u && g_last_freed_e == f1.E && g_state.diag.active_count == 0u);
}

/* ---- Scenarios 6 & 7: Reservation failure & file_prep failure ---- */
static void test_reserve_and_prep_failures(void) {
    /* Scenario 6: Atomic G1 rollback zeroes [R+0x14] -> does NOT hold E */
    reset_env();
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    call_handoff(&f);
    call_submit(&f);
    assert(call_reserve(&f, 501u, 1 /* fail */) == FW_STILL_MODE_RAW_JPG);
    assert(g_state.diag.partial_fail == 1u && g_state.diag.reserved_ok == 0u && g_state.diag.active_count == 0u);
    assert(call_tdec_e_rel(&f) == 0ULL && g_free_calls == 1u);

    /* Scenario 7: stock discards a zero header length and may still call write. */
    reset_env();
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    call_handoff(&f);
    call_submit(&f);
    assert(call_reserve(&f, 502u, 0) == FW_STILL_MODE_RAW_JPG);
    assert(call_tdec_e_rel(&f) == 1ULL);
    setup_nef_entry(&f, (502u << 5) | Z52_STILL_FILE_KIND_RAW);
    call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
    assert(g_state.diag.prep_fail == 1u && g_state.diag.first_error == Z52_RP_ERR_PREP_FAIL);
    assert(g_free_calls == 0u && g_state.diag.active_count == 1u);
    assert(g_state.frames[0].raw_desc[6] == 0x008C2E00u);
    call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 1u);
    assert(g_state.diag.write_fail == 1u);
    assert(g_free_calls == 1u && g_last_freed_e == f.E && g_state.diag.active_count == 0u);
    assert(call_frame_dtor(&f) == 0ULL && g_free_calls == 1u);
}

/* ---- Scenarios 8 & 9: Early dtor while IO in-flight & G1/G2 isolation ---- */
static void test_early_dtor_and_group_isolation(void) {
    /* Scenario 8: Early destructor during active IO -> skip=1, deferred free in file_write after */
    reset_env();
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C30, 1u, 1u);
    call_handoff(&f);
    call_submit(&f);
    assert(call_reserve(&f, 601u, 0) == FW_STILL_MODE_RAW_JPG);
    assert(call_tdec_e_rel(&f) == 1ULL);
    setup_nef_entry(&f, (601u << 5) | Z52_STILL_FILE_KIND_RAW);
    call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);

    /* Wipe Y pointer in R to prove destructor NEVER reads Y (Stage 10 already freed Y) */
    wr64(f.R, FW_R_OFF_FILE_Y, 0ULL);
    assert(call_frame_dtor(&f) == 1ULL); /* UAF prevented! */
    assert(g_free_calls == 0u && g_state.diag.dtor_uaf_prevented == 1u && g_state.diag.active_count == 1u);

    /* Now file_write completes -> performs deferred single free */
    call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
    assert(g_free_calls == 1u && g_last_freed_e == f.E);
    assert(g_state.diag.deferred_frees == 1u && g_state.diag.active_count == 0u);

    /* Scenario 9: PTP retries never consume an SD reader. G1 has no retry loop. */
    reset_env();
    init_frame(&f, FW_HSFC_SPEED_C30, 1u, 0u);
    call_handoff(&f);
    call_submit(&f);
    assert(call_reserve(&f, 602u, 0) == FW_STILL_MODE_RAW_JPG);
    assert(call_tdec_e_rel(&f) == 1ULL);
    setup_nef_entry(&f, (602u << 5) | Z52_STILL_FILE_KIND_RAW);
    call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);
    call_file_write(&f, 1u, FW_STILL_FILE_WRITE_MODE_NEF, 2u);
    call_file_write(&f, 1u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
    assert(g_free_calls == 0u && g_state.diag.writes_ok == 0u);
    call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 2u);
    assert(g_free_calls == 1u && g_state.diag.write_fail == 1u && g_state.diag.active_count == 0u);
}

static void test_backup_and_pending_writes(void) {
    for (uint32_t reverse = 0u; reverse < 2u; reverse++) {
        reset_env();
        sim_frame_t f, next;
        g_backup = 1;
        init_frame(&f, FW_HSFC_SPEED_C30, 1u, 1u);
        call_handoff(&f);
        call_submit(&f);
        assert(call_reserve(&f, 603u, 0) == FW_STILL_MODE_RAW_JPG);
        assert(call_tdec_e_rel(&f) == 1ULL);
        uint32_t primary = (603u << 5) | Z52_STILL_FILE_KIND_RAW;
        uint32_t backup = primary | (1u << 29);
        uint64_t desc = (uint64_t)(uintptr_t)g_state.frames[0].raw_desc;
        setup_nef_entry(&f, primary);
        call_file_prep(&f, 0u, 1u, NEF_HEADER_BYTES);
        assert(rd64(f.entry_raw, 0) == desc);
        uint8_t primary_entry[sizeof(f.entry_raw)];
        memcpy(primary_entry, f.entry_raw, sizeof(primary_entry));
        setup_nef_entry(&f, backup);
        call_file_prep(&f, 0u, 1u, NEF_HEADER_BYTES + 512u);
        assert(rd64(f.entry_raw, 0) == desc && g_state.diag.prep_ok == 2u);
        write_entry(reverse ? f.entry_raw : primary_entry, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
        assert(g_free_calls == 0u && g_state.diag.active_count == 1u);
        init_frame(&next, FW_HSFC_SPEED_C30, 2u, 0u);
        call_handoff(&next);
        assert(g_state.diag.active_count == 2u);
        assert(rd64((void *)(uintptr_t)desc, 16u) == f.E_alloc.raw_base);
        assert(rd32((void *)(uintptr_t)desc, 24u) == 9186816u);
        write_entry(reverse ? primary_entry : f.entry_raw, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
        assert(g_free_calls == 1u && g_state.diag.writes_ok == 2u);
        assert(call_frame_dtor(&f) == 0ULL && g_free_calls == 1u);
        assert(call_frame_dtor(&next) == 0ULL && g_state.diag.active_count == 0u);
    }
}

/* ---- Scenario 10: Same-address R/E reuse across batches + double-free guard ---- */
static void test_same_addr_reuse_and_double_free_guard(void) {
    reset_env();
    sim_frame_t f;
    for (uint32_t batch = 1u; batch <= 3u; batch++) {
        init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u); /* Reuses exact same &f.R, &f.M, &f.E! */
        call_handoff(&f);
        call_submit(&f);
        assert(g_state.batch_gen == batch);
        assert(call_reserve(&f, 700u + batch, 0) == FW_STILL_MODE_RAW_JPG);
        assert(call_tdec_e_rel(&f) == 1ULL);
        setup_nef_entry(&f, ((700u + batch) << 5) | Z52_STILL_FILE_KIND_RAW);
        call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);
        call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
        assert(g_free_calls == batch && g_state.diag.active_count == 0u);
    }

    /* Fault-inject a record left in FREED state with stale [R+0x6C0] -> double-free guard skips */
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    g_state.frames[0].in_use = 1u;
    g_state.frames[0].r_ptr  = (uint64_t)(uintptr_t)f.R;
    g_state.frames[0].e_ptr  = (uint64_t)(uintptr_t)f.E;
    g_state.frames[0].e_owner = Z52_RP_OWNER_FREED;
    g_state.diag.active_count = 1u;
    assert(call_frame_dtor(&f) == 1ULL);
    assert(g_state.diag.double_free_prevented == 1u && g_free_calls == 3u);
    assert(rd64(f.R, FW_R_OFF_HE_STRIP_E) == 0ULL && g_state.diag.active_count == 0u);
}

/* ---- Scenario 11: Backpressure & 48-slot table exhaustion ---- */
static void test_backpressure_and_table_exhaustion(void) {
    /* Low PID 0x35 headroom blocks reservation without mutating Q */
    reset_env();
    g_pool_free_35 = 1u; /* < default min_free_35 (2) */
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C30, 1u, 1u);
    call_handoff(&f);
    call_submit(&f);
    assert(call_reserve(&f, 801u, 0) == FW_STILL_MODE_JPG);
    assert(g_state.diag.rej_pool == 1u && g_state.diag.reserved_ok == 0u && g_state.diag.active_count == 0u);

    /* 48-slot table exhaustion: 49th frame rejected cleanly without overwriting slots 0..47 */
    reset_env();
    static sim_frame_t pool[Z52_RAW_PRECAP_MAX_SLOTS + 1u];
    for (uint32_t i = 0u; i < Z52_RAW_PRECAP_MAX_SLOTS; i++) {
        init_frame(&pool[i], FW_HSFC_SPEED_C30, i + 1u, 0u);
        call_handoff(&pool[i]);
        call_submit(&pool[i]);
        assert(call_reserve(&pool[i], 900u + i, 0) == FW_STILL_MODE_RAW_JPG);
    }
    assert(g_state.diag.active_count == Z52_RAW_PRECAP_MAX_SLOTS);
    assert(g_state.diag.peak_active == Z52_RAW_PRECAP_MAX_SLOTS);
    uint64_t slot0_m = g_state.frames[0].m_ptr;

    init_frame(&pool[Z52_RAW_PRECAP_MAX_SLOTS], FW_HSFC_SPEED_C30, 49u, 0u);
    call_handoff(&pool[Z52_RAW_PRECAP_MAX_SLOTS]);
    assert(g_state.diag.rej_table_full == 1u);
    assert(g_state.diag.active_count == Z52_RAW_PRECAP_MAX_SLOTS);
    assert(g_state.frames[0].m_ptr == slot0_m); /* Active record untouched! */
}

/* ---- Scenarios 12 & 13: Observe-only telemetry & warm-wake RAM zeroing ---- */
static void test_observe_only_and_warm_wake(void) {
    /* Scenario 12: observe_only=1 logs telemetry with ZERO mutations/skips */
    reset_env();
    z52_raw_precap_tick();
    g_state.observe_only = 1u;

    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C15, 1u, 1u);
    call_handoff(&f);
    assert(rd32(f.M, FW_M_OFF_NEF_COMP_TAG) == 0u && g_crop_calls == 0u);
    assert(g_state.diag.admitted == 1u);

    call_submit(&f);
    assert(call_reserve(&f, 1001u, 0) == FW_STILL_MODE_JPG); /* Q untouched! */
    assert(g_state.diag.active_count == 0u && g_state.log_seq >= 3u);
    assert(call_tdec_e_rel(&f) == 0ULL && g_free_calls == 1u);

    /* Scenario 13: Warm-wake zeroes State RAM -> clean re-init with zero dangling pointers */
    memset(&g_state, 0, sizeof(g_state));
    assert(g_state.magic == 0u);
    z52_raw_precap_tick();
    assert(g_state.magic == Z52_RAW_PRECAP_MAGIC);
    assert(g_state.diag.warm_init_count == 1u);
    assert(g_state.diag.active_count == 0u);
    assert(g_state.min_free_35 == Z52_RP_DEFAULT_MIN_FREE_35);
    assert(g_state.observe_only == 0u);
}

/* ---- Scenario 14: C15/C30 normal burst (d3=OFF) + UI hiding/unlock + parent label + HUD ---- */
static void test_normal_burst_and_ui_hud(void) {
    /* 14a: C15/C30 normal burst (precap_depth == 0, is_old == 0) admitted and commits cleanly */
    reset_env();
    g_precap_depth = 0u;
    g_user_qual = FW_STILL_MODE_RAW;
    sim_frame_t f;
    init_frame(&f, FW_HSFC_SPEED_C30, 1u, 0u);
    call_handoff(&f);
    assert(g_state.diag.admitted == 1u);
    call_submit(&f);
    assert(call_reserve(&f, 1101u, 0) == FW_STILL_MODE_RAW);
    assert(call_tdec_e_rel(&f) == 1ULL);
    setup_nef_entry(&f, (1101u << 5) | Z52_STILL_FILE_KIND_RAW);
    call_file_prep(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, NEF_HEADER_BYTES);
    call_file_write(&f, 0u, FW_STILL_FILE_WRITE_MODE_NEF, 0u);
    assert(g_free_calls == 1u && g_state.diag.active_count == 0u);

    /* 14b: Slot 37 flag_pred_eval skips ONLY Flag 0x1B/0x20E pred[0x2F] when eligible */
    reset_env();
    uint64_t regs[Z52_COND_SKIP_REGS_COUNT];
    memset(regs, 0, sizeof(regs));
    regs[25] = FW_UI_FLAG_1B_PREDS_VA;
    regs[22] = FW_UI_PRED_HSFC_ID;
    z52_raw_precap_flag_pred_before(regs);
    assert(regs[Z52_COND_SKIP_REG_IDX] == 1ULL);

    memset(regs, 0, sizeof(regs));
    regs[25] = FW_UI_FLAG_20E_PREDS_VA;
    regs[22] = FW_UI_PRED_HSFC_ID;
    z52_raw_precap_flag_pred_before(regs);
    assert(regs[Z52_COND_SKIP_REG_IDX] == 1ULL);

    /* Other predicate of Flag 0x1B or other flag -> NOT skipped */
    memset(regs, 0, sizeof(regs));
    regs[25] = FW_UI_FLAG_1B_PREDS_VA;
    regs[22] = 0x07u;
    z52_raw_precap_flag_pred_before(regs);
    assert(regs[Z52_COND_SKIP_REG_IDX] == 0ULL);

    memset(regs, 0, sizeof(regs));
    regs[25] = 0x42CC9999ULL;
    regs[22] = FW_UI_PRED_HSFC_ID;
    z52_raw_precap_flag_pred_before(regs);
    assert(regs[Z52_COND_SKIP_REG_IDX] == 0ULL);

    /* Ineligible (HLG) -> NOT skipped */
    g_prop_tone_mode = 1u;
    memset(regs, 0, sizeof(regs));
    regs[25] = FW_UI_FLAG_1B_PREDS_VA;
    regs[22] = FW_UI_PRED_HSFC_ID;
    z52_raw_precap_flag_pred_before(regs);
    assert(regs[Z52_COND_SKIP_REG_IDX] == 0ULL);

    /* 14c: Slot 38 qual_menu_hide hides 10 unsupported rows in C15/C30, shows all 13 outside */
    reset_env();
    uint64_t wregs[8] = { 0x12345678ULL, 0, 0, 0, 0, 0, 0, 0 };
    z52_raw_precap_qual_menu_hide_before(wregs);
    z52_raw_precap_qual_menu_hide_after(wregs);
    assert(g_hidden_count == 13u);
    uint32_t visible_cnt = 0u;
    for (uint32_t i = 0u; i < 13u; i++) {
        uint32_t id = g_hidden_items[i];
        int exp_vis = (id == FW_QUAL_ITEM_RAW_NORM || id == FW_QUAL_ITEM_RAW || id == FW_QUAL_ITEM_NORM);
        assert(g_hidden_vals[i] == (exp_vis ? 0u : 1u));
        if (g_hidden_vals[i] == 0u) visible_cnt++;
    }
    assert(visible_cnt == 3u);

    /* Exit C15/C30 -> all 13 rows restored visible */
    g_prop_hsfc_en = 0u;
    g_hidden_count = 0u;
    z52_raw_precap_qual_menu_hide_before(wregs);
    z52_raw_precap_qual_menu_hide_after(wregs);
    assert(g_hidden_count == 13u);
    for (uint32_t i = 0u; i < 13u; i++) {
        assert(g_hidden_vals[i] == 0u);
    }

    /* 14d: Slots 39 & 40 i-menu LCD/EVF filter */
    reset_env();
    for (uint32_t idx = 0u; idx <= FW_IMENU_QUAL_IDX_MAX; idx++) {
        memset(regs, 0, sizeof(regs));
        regs[0] = idx;
        z52_raw_precap_imenu_qual_before(regs);
        int allowed = (idx == FW_IMENU_QUAL_IDX_RAW_NORM || idx == FW_IMENU_QUAL_IDX_RAW || idx == FW_IMENU_QUAL_IDX_NORM);
        assert(regs[Z52_COND_SKIP_REG_IDX] == (allowed ? 0ULL : 1ULL));
        if (!allowed) assert(regs[0] == 1ULL);
    }

    /* 14e: Slots 41 & 42 LiveView HUD 0x2403 and 0x01A/0x02D pref index sync */
    reset_env();
    uint64_t hregs[8] = { FW_LV_HUD_QUAL_NORM, 0 };
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_lv_hud_qual_after(hregs);
    assert(hregs[0] == FW_LV_HUD_QUAL_RAW_NORM);
    hregs[0] = 0ULL;
    z52_raw_precap_qual_pref_idx_after(hregs);
    assert(hregs[0] == FW_QUAL_PREF_IDX_RAW_NORM);

    g_user_qual = FW_STILL_MODE_RAW;
    hregs[0] = FW_LV_HUD_QUAL_NORM;
    z52_raw_precap_lv_hud_qual_after(hregs);
    assert(hregs[0] == FW_LV_HUD_QUAL_RAW);
    hregs[0] = 0ULL;
    z52_raw_precap_qual_pref_idx_after(hregs);
    assert(hregs[0] == FW_QUAL_PREF_IDX_RAW);

    g_user_qual = FW_STILL_MODE_JPG;
    hregs[0] = FW_LV_HUD_QUAL_RAW;
    z52_raw_precap_lv_hud_qual_after(hregs);
    assert(hregs[0] == FW_LV_HUD_QUAL_NORM);
    hregs[0] = 0ULL;
    z52_raw_precap_qual_pref_idx_after(hregs);
    assert(hregs[0] == FW_QUAL_PREF_IDX_NORM);

    /* Tick syncs prop[0x2403] live and restores NORM if gate disabled while still in C15/C30 */
    g_user_qual = FW_STILL_MODE_RAW;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW);
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_NORM);

    /* Feature disabled while still in C15/C30 (eff=JPG Normal) -> tick restores NORM */
    g_gate_enabled = 0;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_NORM);
    g_user_qual = FW_STILL_MODE_RAW;
    hregs[0] = FW_LV_HUD_QUAL_NORM;
    z52_raw_precap_lv_hud_qual_after(hregs);
    assert(hregs[0] == FW_LV_HUD_QUAL_NORM);

    /* 14f: C15/C30 -> CH/CL/HLG/Single must restore stock effective 0x2403 (e.g. RAW+F), NEVER NORM! */
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_RAW_JPG, FW_JPG_QUAL_FINE)   == FW_LV_HUD_QUAL_RAW_FINE);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_RAW_JPG, FW_JPG_QUAL_NORMAL) == FW_LV_HUD_QUAL_RAW_NORM);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_RAW_JPG, FW_JPG_QUAL_BASIC)  == FW_LV_HUD_QUAL_RAW_BASIC);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_RAW,     FW_JPG_QUAL_FINE)   == FW_LV_HUD_QUAL_RAW);
    assert(z52_hud_map_eff_qual_prop(2u,                    FW_JPG_QUAL_FINE)   == FW_LV_HUD_QUAL_TIFF);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_JPG,     FW_JPG_QUAL_FINE)   == FW_LV_HUD_QUAL_FINE);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_JPG,     FW_JPG_QUAL_NORMAL) == FW_LV_HUD_QUAL_NORM);
    assert(z52_hud_map_eff_qual_prop(FW_STILL_MODE_JPG,     FW_JPG_QUAL_BASIC)  == FW_LV_HUD_QUAL_BASIC);

    /* C15 -> CH (0x2100 stays 1, 0x2026=1, stock restores 0x201A=0/0x2019=0 RAW+F) */
    reset_env();
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_NORM);
    g_prop_hsfc_en   = 1u; /* Continuous mode flag stays 1 in CL/CH/CH+! */
    g_prop_hsfc_spd  = 1u; /* CH */
    g_prop_eff_qual  = FW_STILL_MODE_RAW_JPG;
    g_prop_eff_jpg_q = FW_JPG_QUAL_FINE;
    g_prop_lv_hud_qual = FW_LV_HUD_QUAL_RAW_FINE; /* Stock 0x406B1054 already updated HUD to RAW+F */
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_FINE); /* Must NOT clobber to NORM! */

    /* C30 -> CL (even if tick runs before 0x406B1054 updates 0x2403, tick restores RAW+F) */
    reset_env();
    g_prop_hsfc_spd = FW_HSFC_SPEED_C30;
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_NORM);
    g_prop_hsfc_en   = 1u;
    g_prop_hsfc_spd  = 0u; /* CL */
    g_prop_eff_qual  = FW_STILL_MODE_RAW_JPG;
    g_prop_eff_jpg_q = FW_JPG_QUAL_FINE;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_FINE);

    /* C15 -> HLG (stock downgrades 0x2026 to CH=1 with 0x2100=1, 0x040020E7=1, 0x201A=0/0x2019=0) */
    reset_env();
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_NORM);
    g_prop_tone_mode = 1u;
    g_prop_hsfc_en   = 1u;
    g_prop_hsfc_spd  = 1u;
    g_prop_eff_qual  = FW_STILL_MODE_RAW_JPG;
    g_prop_eff_jpg_q = FW_JPG_QUAL_FINE;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_FINE);

    /* C15 -> DX (still in C15 HSFC+, stock effective stays JPG Normal) -> restores NORM */
    reset_env();
    g_user_qual = FW_STILL_MODE_RAW_JPG;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_RAW_NORM);
    g_prop_img_area = FW_IMG_AREA_DX;
    g_prop_eff_qual = FW_STILL_MODE_JPG;
    g_prop_eff_jpg_q = FW_JPG_QUAL_NORMAL;
    z52_raw_precap_tick();
    assert(g_prop_lv_hud_qual == FW_LV_HUD_QUAL_NORM);
}

int main(void) {
    test_layer2_helpers();
    test_normal_c15_c30_raw_jpg_and_raw_only();
    test_jpeg_passthrough_and_rejection_matrix();
    test_gate_revocation_mid_flight();
    test_reserve_and_prep_failures();
    test_early_dtor_and_group_isolation();
    test_backup_and_pending_writes();
    test_same_addr_reuse_and_double_free_guard();
    test_backpressure_and_table_exhaustion();
    test_observe_only_and_warm_wake();
    test_normal_burst_and_ui_hud();
    puts("ALL_14_RAW_PRECAP_HOST_TESTS_PASS");
    return 0;
}
"""


class TestRawPrecaptureHostAndBuild(unittest.TestCase):
    def test_feature_registration_ram_budget_and_slot_resolution(self) -> None:
        self.assertIn("raw_precapture", REGISTRY)
        self.assertIn(REGISTRY["raw_precapture"], ALL_FEATURES)
        self.assertIn("raw_precapture", PRESETS["full"])

        feat = REGISTRY["raw_precapture"]()
        self.assertEqual(feat.domain, "photo")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.menu_items(), [])
        self.assertEqual(feat.ram_bytes, 5888)
        self.assertEqual(feat.ram_align, 64)
        self.assertEqual(len(feat.hooks()), 26)

        # Verify RamAllocator total for full + raw_precapture stays strictly <= +0xD000 primary (overflows to ext RAM)
        combo = resolve_features([*PRESETS["full"], "raw_precapture"])
        ram = RamAllocator(allow_ext=True)
        for f in combo:
            if f.ram_bytes > 0:
                ram.reserve(f.name, f.ram_bytes, align=f.ram_align)
        self.assertLessEqual(ram.cursor - STATE_RAM_VA, 0xD000)

        # Verify dynamic logical slot resolution: 7 still + 6 UI/HUD slots (18 regs) + 64 other registrations
        used_only, regs_only = resolve_dynamic_hook_registrations([feat], slots=LOADER_HOOK_SLOTS)
        self.assertEqual(
            used_only,
            [
                "tdec_e_rel", "frame_dtor_e", "still_reserve", "file_prep", "file_write",
                "fe_be_handoff", "precap_submit",
                "flag_pred_eval", "qual_menu_hide", "imenu_qual_lcd", "imenu_qual_evf",
                "lv_hud_qual", "qual_pref_idx",
            ],
        )
        self.assertEqual(len(regs_only), 18)

        used_combo, regs_combo = resolve_dynamic_hook_registrations(combo, slots=LOADER_HOOK_SLOTS)
        self.assertEqual(len(regs_combo), 75 + 18)
        for sname in used_only:
            self.assertIn(sname, used_combo)

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "stock MAIN required")
    def test_all_10_still_hook_sites_match_stock_rom(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        feat = REGISTRY["raw_precapture"]()
        checked_vas: set[int] = set()
        for hs in feat.hooks():
            if hs.target_va in checked_vas:
                continue
            checked_vas.add(hs.target_va)
            if hs.kind == "b_cond_skip":
                assert hs.orig_insn is not None
                self.assertEqual(img.read(hs.target_va, 4), struct.pack("<I", hs.orig_insn))
            else:
                self.assertEqual(img.read(hs.target_va, 4), branch(hs.target_va, hs.orig_callee, link=hs.link))
        self.assertEqual(len(checked_vas), 19)
        # C1.20 NEF preparation returns a byte count. Stock discards it and
        # dereferences the RAW descriptor again when assembling chunk 4.
        for va, insn in {
            0x406CC300: 0x92775916,  # and x22, x8, ... (512-byte alignment)
            0x406CC30C: 0xB9000F56,  # str w22, [x26, #0xc]
            0x406CCD70: 0x2A1603E0,  # mov w0, w22
            0x40E7EAE4: 0x321A03E0,  # overwrite w0 after G1 prep
            0x406D6834: 0xF9400909,  # ldr x9, [x8, #0x10]
        }.items():
            self.assertEqual(img.read(va, 4), struct.pack("<I", insn))

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_host_c_fault_injection_all_14_scenarios(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        assert cc is not None
        with tempfile.TemporaryDirectory() as td:
            harness_c = Path(td) / "harness.c"
            harness_c.write_text(HOST_C_HARNESS, encoding="utf-8")
            out = compile_and_run_host_c(
                self,
                [
                    RUNTIME_DIR / "drivers" / "z52_still.c",
                    RUNTIME_DIR / "drivers" / "z52_hud.c",
                    FEAT_DIR / "raw_precapture.c",
                    harness_c,
                ],
                include_dirs=[FEAT_DIR],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-DZ52_STILL_HOST_TEST"),
                work_dir=Path(td),
                ram_slots={"raw_precapture": (0x0A165FB900, 5888)},
                compiler=cc,
                exe_name="harness",
            )
            self.assertIn("ALL_14_RAW_PRECAP_HOST_TESTS_PASS", out.stdout)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aarch64_pure_ro_elf_for_z52_still_and_raw_precapture(self) -> None:
        specs = (
            (RUNTIME_DIR / "drivers" / "z52_still.c", ("fw_",)),
            (RUNTIME_DIR / "drivers" / "z52_hud.c", ("fw_",)),
            (FEAT_DIR / "raw_precapture.c", ("z52_still_", "z52_ui_", "z52_hud_", "z52_feature_enabled", "fw_prop_get_u32")),
        )
        undef_map = assert_aarch64_pure_ro(
            self,
            [src for src, _ in specs],
            include_dirs=[FW_DIR, RUNTIME_DIR / "core", RUNTIME_DIR / "services", RUNTIME_DIR / "drivers", FEAT_DIR],
            ram_slots={"raw_precapture": (0x0A165FB900, 5888)},
        )
        for src, allowed_prefixes in specs:
            with self.subTest(src=src.name):
                for sym in undef_map[src.name]:
                    self.assertTrue(
                        any(sym.startswith(p) for p in allowed_prefixes),
                        f"Disallowed undefined symbol '{sym}' in {src.name}",
                    )
                    if sym.startswith("fw_"):
                        self.assertIn(sym, FW_FUNCS)

    @unittest.skipUnless(STOCK_MAIN_BI.exists() and shutil.which("clang"), "stock MAIN and clang required")
    def test_end_to_end_static_full_plus_raw_precapture_dry_run(self) -> None:
        with tempfile.TemporaryDirectory(prefix="z52_rp_e2e_") as td:
            static_dir = Path(td) / "static"
            combo = resolve_features([*PRESETS["full"], "raw_precapture"])
            res = PatchBuilder().build_features(combo, out_dir=static_dir, name="full_rp", dry_run=True)
            self.assertLessEqual(res["ram_used_bytes"], 0xD000)
            hooks_c = (static_dir / "gen" / "z52_hooks.c").read_text(encoding="utf-8")
            self.assertIn("z52_raw_precap_tdec_e_rel_before", hooks_c)
            self.assertIn("z52_raw_precap_frame_dtor_e_before", hooks_c)


if __name__ == "__main__":
    unittest.main()

#ifndef Z52_FEAT_PHOTO_LUT_H
#define Z52_FEAT_PHOTO_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_isp_mipu.h"
#include "z52_lut_io.h"
#include "z52_settings.h"
#include "z52_png_service.h"

#define Z52_PHOTO_LUT_MAGIC         0x5A353250u  /* "Z52P" */
#define Z52_PHOTO_LUT_VERSION       3u

#define Z52_PHOTO_LUT_SLOTS         16u
#define Z52_PHOTO_LUT_MODE_OFF      0u
#define Z52_PHOTO_LUT_MODE_MAX      16u
#define Z52_PHOTO_LUT_NAME_CAP      24u
#define Z52_PHOTO_LUT_SHORT_CAP     8u
#define Z52_PHOTO_LUT_POOL_STRIDE   4096u /* 4 x 800 B grades = 3,200 B; 16 slots = 64 KB <= 128 KB */

#define Z52_PHOTO_LUT_STRENGTH_25   0u
#define Z52_PHOTO_LUT_STRENGTH_50   1u
#define Z52_PHOTO_LUT_STRENGTH_75   2u
#define Z52_PHOTO_LUT_STRENGTH_100  3u
#define Z52_PHOTO_LUT_STRENGTH_MAX  3u

/* Optional per-slot custom base Picture Control sidecar (SD:/Z52/LIB/PHOTO/Sxx.ZPC) */
#define Z52_PHOTO_LUT_BASE_NEUTRAL  0u  /* Neutral recipe or optional Sxx.ZPC sidecar */
#define Z52_PHOTO_LUT_BASE_STOCK    1u  /* Respect camera's native Nikon Picture Control */
#define Z52_ZPC_MAGIC               0x3143505Au /* "ZPC1" LE */
#define Z52_ZPC_VERSION             1u
#define Z52_ZPC_FLAG_RECIPE         (1u << 0)
#define Z52_ZPC_FLAG_CURVE          (1u << 1)
#define Z52_ZPC_HDR_SIZE            64u
#define Z52_ZPC_RECIPE_SIZE         FW_PC_RECIPE_SIZE
#define Z52_ZPC_CURVE_SIZE          FW_PC_CURVE_BLOCK_SIZE
#define Z52_ZPC_PAYLOAD_SIZE        (Z52_ZPC_RECIPE_SIZE + Z52_ZPC_CURVE_SIZE) /* 922 B */
#define Z52_ZPC_FILE_SIZE           (Z52_ZPC_HDR_SIZE + Z52_ZPC_PAYLOAD_SIZE)  /* 986 B */

#define Z52_PHOTO_LUT_ALPHA         0xD1u
#define Z52_PHOTO_LUT_TICK_DIV      14u
#define Z52_PHOTO_LUT_DEDUP_TICKS   4u

typedef struct z52_photo_lut_state {
    uint32_t magic;                                                  /* +0x00 */
    uint32_t version;                                                /* +0x04 */
    uint32_t mode;                                                   /* +0x08: 0=OFF, 1..16=Slot */
    uint32_t lv_frames;                                              /* +0x0C */
    uint32_t jpeg_bakes;                                             /* +0x10 */
    uint32_t last_w;                                                 /* +0x14 */
    uint32_t last_h;                                                 /* +0x18 */
    uint32_t menu_paused;                                            /* +0x1C */
    uint32_t persist_loaded;                                         /* +0x20 */
    uint32_t persist_saves;                                          /* +0x24 */
    uint32_t osd_painted;                                            /* +0x28 */
    uint32_t tick_div;                                               /* +0x2C */
    uint64_t last_graded_y;                                          /* +0x30 */
    uint64_t last_graded_uv;                                         /* +0x38 */
    uint32_t jpeg_skips;                                             /* +0x40 */
    uint32_t loaded_mask;                                            /* +0x44: bits 0..15 */
    uint32_t imported_mask;                                          /* +0x48: bits 0..15 */
    uint32_t scan_done;                                              /* +0x4C */
    uint32_t rescan_req;                                             /* +0x50 */
    uint32_t last_vfs_gen;                                           /* +0x54 */
    uint32_t load_errors;                                            /* +0x58 */
    uint32_t active_disp;                                            /* +0x5C */
    uint32_t last_mode;                                              /* +0x60 */
    uint32_t jpeg_dedup_ttl;                                         /* +0x64 */
    uint32_t jpeg_dedup_mode;                                        /* +0x68 */
    uint32_t strength;                                               /* +0x6C: 0=25%, 1=50%, 2=75%, 3=100% */
    uint32_t last_strength;                                          /* +0x70 */
    uint32_t _pad0[3];                                               /* +0x74..+0x7F */
    uint32_t slot_crc[Z52_PHOTO_LUT_SLOTS];                          /* +0x80 (64 B) */
    uint8_t  slot_src[Z52_PHOTO_LUT_SLOTS];                          /* +0xC0 (16 B) */
    char     slot_names[Z52_PHOTO_LUT_SLOTS][Z52_PHOTO_LUT_NAME_CAP];/* +0xD0 (384 B) */
    char     slot_shorts[Z52_PHOTO_LUT_SLOTS][Z52_PHOTO_LUT_SHORT_CAP]; /* +0x250 (128 B) */
} z52_photo_lut_state_t;

_Static_assert(sizeof(z52_photo_lut_state_t) <= 1024u, "z52_photo_lut_state_t must fit in 1024 B");

#ifdef Z52_RAM_PHOTO_LUT_SIZE
_Static_assert(sizeof(z52_photo_lut_state_t) <= Z52_RAM_PHOTO_LUT_SIZE,
               "z52_photo_lut_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_photo_lut_state_t *z52_photo_lut_state(void) {
    return (volatile z52_photo_lut_state_t *)(uintptr_t)Z52_RAM_PHOTO_LUT_VA;
}

static inline z52_mipu_grade_t *z52_photo_lut_slot_grades(uint32_t slot) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) return NULL;
    return (z52_mipu_grade_t *)(uintptr_t)(
        Z52_LUT_PHOTO_POOL_VA + (uint64_t)(slot - 1u) * Z52_PHOTO_LUT_POOL_STRIDE);
}

void        z52_photo_lut_tick(void);
uint32_t    z52_photo_lut_menu_get(void);
void        z52_photo_lut_menu_pick(uint32_t mode);
void        z52_photo_lut_menu_on_open(void);
const char *z52_photo_lut_menu_option_label(uint32_t row);
const char *z52_photo_lut_menu_short_label(uint32_t idx);
uint32_t    z52_photo_lut_strength_menu_get(void);
void        z52_photo_lut_strength_menu_pick(uint32_t idx);
uint32_t    z52_photo_lut_base_menu_get(void);
void        z52_photo_lut_base_menu_pick(uint32_t mode);
void        z52_photo_lut_select_slot(uint32_t row);

uint32_t    z52_photo_lut_mgr_menu_get(void);
void        z52_photo_lut_mgr_menu_open(void);
void        z52_photo_lut_mgr_menu_pick(uint32_t row);
const char *z52_photo_lut_mgr_menu_option_label(uint32_t row);
const char *z52_photo_lut_mgr_menu_short_label(uint32_t idx);

void        z52_photo_lut_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res);

#endif /* Z52_FEAT_PHOTO_LUT_H */

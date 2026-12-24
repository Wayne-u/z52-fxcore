#ifndef Z52_LOG_LUT_H
#define Z52_LOG_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "z52_disp_va_addrs.h"
#include "z52_ram.h"
#include "z52_lut_io.h"
#include "z52_disp_va.h"
#include "z52_png_service.h"

/*
 * 16-Slot Customizable Video Log Monitor LUT (monitoring-only).
 *
 * Slots:
 *   0     : OFF
 *   1     : 01: Rec.709 (0% CPU via EXPEED 7 DISP VA: stock N-Log / Multi-Log S-Log3 / Log3G10)
 *   2..16 : Managed .ZVL v3 library imported in-camera from SD:/IMPORT/VIDEO (.cube)
 *           into SD:/Z52/LIB/VIDEO/S02.ZVL..S16.ZVL (20,036 B 17^3 3D LUT, lazy-loaded
 *           into Z52_LUT_VIDEO_3D_VA = 0x0A165C2000).
 */

#define Z52_LOG_LUT_MAGIC       0x5A353256u /* "Z52V" */
#define Z52_LOG_LUT_VERSION     3u
#define Z52_LOG_LUT_ALPHA       0xD2u

#define Z52_LOG_LUT_MODE_OFF    0u
#define Z52_LOG_LUT_MODE_REC709 1u
#define Z52_LOG_LUT_USER_MIN    2u
#define Z52_LOG_LUT_USER_MAX    16u
#define Z52_LOG_LUT_MODE_MAX    16u
#define Z52_LOG_LUT_SLOT_COUNT  16u
#define Z52_LOG_LUT_NAME_CAP    24u
#define Z52_LOG_LUT_SHORT_CAP   8u

#define Z52_LOG_LUT_HW_VA_NONE        0u
#define Z52_LOG_LUT_HW_VA_M1_SLOT1    1u
#define Z52_LOG_LUT_HW_VA_PASSTHROUGH 2u

typedef struct z52_log_lut_state {
    uint32_t magic;                                                    /* +0x00 */
    uint32_t version;                                                  /* +0x04 */
    uint32_t mode;                                                     /* +0x08: 0=OFF, 1=Rec.709, 2..16=User */
    uint32_t lv_frames;                                                /* +0x0C */
    uint32_t sd_slot_loaded;                                           /* +0x10 */
    uint32_t last_w;                                                   /* +0x14 */
    uint32_t last_h;                                                   /* +0x18 */
    uint32_t menu_paused;                                              /* +0x1C */
    uint32_t force_preview;                                            /* +0x20 */
    uint32_t osd_painted;                                              /* +0x24 */
    uint32_t tick_div;                                                 /* +0x28 */
    uint32_t sd_probe_done;                                            /* +0x2C */
    uint64_t sd_lut_va;                                                /* +0x30 */
    uint32_t persist_loaded;                                           /* +0x38 */
    uint32_t persist_saves;                                            /* +0x3C */
    uint32_t loaded_mask;                                              /* +0x40: bits 0..15 */
    uint32_t imported_mask;                                            /* +0x44: bits 1..15 */
    uint32_t scan_done;                                                /* +0x48 */
    uint32_t rescan_req;                                               /* +0x4C */
    uint32_t last_vfs_gen;                                             /* +0x50 */
    uint32_t load_errors;                                              /* +0x54 */
    uint32_t active_disp;                                              /* +0x58 */
    uint32_t last_mode;                                                /* +0x5C */
    uint32_t last_log_curve;                                           /* +0x60 */
    uint32_t hw_va_mode;                                               /* +0x64 */
    uint32_t hw_va_slot;                                               /* +0x68 */
    uint32_t hw_va_crc;                                                /* +0x6C */
    uint32_t hw_va_uploads;                                            /* +0x70 */
    uint32_t g14_auto_on;                                              /* +0x74 */
    uint32_t fit_count;                                                /* +0x78 */
    uint32_t pending_preview;                                                    /* +0x7C */
    uint32_t slot_crc[Z52_LOG_LUT_SLOT_COUNT];                         /* +0x80 (64 B) */
    uint8_t  slot_src[Z52_LOG_LUT_SLOT_COUNT];                         /* +0xC0 (16 B) */
    char     slot_names[Z52_LOG_LUT_SLOT_COUNT][Z52_LOG_LUT_NAME_CAP]; /* +0xD0 (384 B) */
    char     slot_shorts[Z52_LOG_LUT_SLOT_COUNT][Z52_LOG_LUT_SHORT_CAP];/* +0x250 (128 B) */
    uint32_t v3d_loaded_slot;                                          /* +0x2D0: slot loaded in VIDEO_3D_VA */
    uint32_t v3d_loaded_crc;                                           /* +0x2D4: CRC of loaded 3D table */
} z52_log_lut_state_t;

_Static_assert(sizeof(z52_log_lut_state_t) <= 1024u, "z52_log_lut_state_t must fit in 1024 B");

#ifdef Z52_RAM_LOG_LUT_SIZE
_Static_assert(sizeof(z52_log_lut_state_t) <= Z52_RAM_LOG_LUT_SIZE,
               "z52_log_lut_state_t exceeds allocated RAM slot");
#endif

#ifndef Z52_RAM_LOG_LUT_VA
#  error "Z52_RAM_LOG_LUT_VA must be provided by generated z52_ram_slots.h"
#endif

static inline volatile z52_log_lut_state_t *z52_log_lut_state(void) {
    return (volatile z52_log_lut_state_t *)(uintptr_t)Z52_RAM_LOG_LUT_VA;
}

void        z52_log_lut_tick(void);
uint32_t    z52_log_lut_menu_get(void);
void        z52_log_lut_menu_pick(uint32_t row);
void        z52_log_lut_menu_open(void);
const char *z52_log_lut_menu_option_label(uint32_t row);
const char *z52_log_lut_menu_short_label(uint32_t idx);

uint32_t    z52_log_lut_mgr_menu_get(void);
void        z52_log_lut_mgr_menu_pick(uint32_t row);
void        z52_log_lut_mgr_menu_open(void);
const char *z52_log_lut_mgr_menu_option_label(uint32_t row);
const char *z52_log_lut_mgr_menu_short_label(uint32_t idx);

void        z52_log_lut_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res);
void        z52_log_lut_assist_vis_set_before(uint64_t *regs);
void        z52_log_lut_slot45_commit_before(uint64_t *regs);

#endif /* Z52_LOG_LUT_H */

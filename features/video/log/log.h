#ifndef Z52_FEAT_LOG_H
#define Z52_FEAT_LOG_H

#include <stdint.h>
#include "z52_gate.h"
#include "z52_png_service.h"

#define Z52_LOG_MAGIC         0x5A35324Cu  /* "Z52L" */
#define Z52_LOG_VERSION       2u

#define Z52_LOG_MODE_NLOG     0u  /* Stock Nikon N-Log / BT.2020 */
#define Z52_LOG_MODE_SLOG3    1u  /* Sony S-Log3 / S-Gamut3.Cine */
#define Z52_LOG_MODE_LOG3G10  2u  /* RED Log3G10 / REDWideGamutRGB */

typedef struct z52_log_state {
    uint32_t magic;            /* +0x00: Z52_LOG_MAGIC */
    uint32_t version;          /* +0x04: Z52_LOG_VERSION */
    uint32_t requested_mode;   /* +0x08: 0=N-Log, 1=S-Log3, 2=Log3G10 */
    uint32_t applied_mode;     /* +0x0C: currently active mode in .data */
    uint32_t view_assist_mode; /* +0x10: active View Assist LUT mode */
    uint32_t backup_ready;     /* +0x14: 1 once stock ISP .data tables are backed up */
    uint32_t apply_count;      /* +0x18: number of custom Log swaps applied */
    uint32_t restore_count;    /* +0x1C: number of restorations back to stock */
    uint32_t persist_loaded;   /* +0x20: 1 once SNOR-persisted setting has been synced */
    uint32_t persist_saves;    /* +0x24: number of SNOR save requests issued */
    uint32_t nctg_tag_count;   /* +0x28: number of NCTG tone-tag overrides applied */
    uint32_t nctg_name_count;  /* +0x2C: number of NCTG picture-control name overrides applied */
} z52_log_state_t;

typedef struct z52_log_backup {
    int16_t  m1_nlog[9];
    uint16_t rgb15[3 * 229];
    uint16_t nlg12[229];
    int16_t  m2_nlog[9];
    int16_t  cpxs[32 * 6];
    uint8_t  va_mat_lcd[24];
    uint8_t  va_mat_evf[24];
    uint8_t  va_mat_lcd1[24];
    uint8_t  va_mat_evf1[24];
    uint8_t  va_curb_lcd[128];
    uint8_t  va_curb_evf[128];
    uint8_t  va_curb_lcd1[128];
    uint8_t  va_curb_evf1[128];
} z52_log_backup_t;

typedef struct z52_log_ram {
    z52_log_state_t  state;
    uint32_t         _pad[4];
    z52_log_backup_t backup;
} z52_log_ram_t;

#ifdef Z52_RAM_LOG_SIZE
_Static_assert(sizeof(z52_log_ram_t) <= Z52_RAM_LOG_SIZE, "z52_log_ram_t exceeds allocated RAM slot");
#endif

static inline volatile z52_log_state_t *z52_log_state(void) {
    return &((volatile z52_log_ram_t *)(uintptr_t)Z52_RAM_LOG_VA)->state;
}

static inline z52_log_backup_t *z52_log_backup(void) {
    return &((z52_log_ram_t *)(uintptr_t)Z52_RAM_LOG_VA)->backup;
}

void     z52_log_tick(void);
void     z52_log_sync_from_persist(void);
uint32_t z52_log_menu_get(void);
void     z52_log_menu_pick(uint32_t mode);
void     z52_log_select_png(const z52_png_select_req_t *req, z52_png_select_res_t *res);

#endif /* Z52_FEAT_LOG_H */

#ifndef Z52_LIVE_PHOTO_INTERNAL_H
#define Z52_LIVE_PHOTO_INTERNAL_H

#include "live_photo.h"
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_ram.h"
#include "z52_mem.h"
#include "z52_rtos.h"
#include "z52_cam_state.h"
#include "z52_fs.h"

static inline z52_live_photo_state_t *lp_state(void) {
#ifdef Z52_RAM_LIVE_PHOTO_VA
    return (z52_live_photo_state_t *)(uintptr_t)Z52_RAM_LIVE_PHOTO_VA;
#else
#  error "Z52_RAM_LIVE_PHOTO_VA must be provided by generated z52_ram_slots.h"
#endif
}

typedef struct lp_fs_ctx {
    z52_live_photo_state_t *st;
    char drive;
    uint32_t mount_gen;
} lp_fs_ctx_t;

/* Core (live_photo.c) */
z52_live_photo_state_t *z52_lp_init_if_needed(void);
void     z52_lp_ensure_worker(z52_live_photo_state_t *st);
void     z52_lp_preempt_all(z52_live_photo_state_t *st);
uint8_t *z52_lp_snap_slot_va(const z52_live_photo_state_t *st, uint32_t slot);

/* DCIM scan & native FS adapter (live_photo_dcim.c) */
void z52_lp_init_io_ops(z52_live_io_ops_t *io, lp_fs_ctx_t *fctx,
                        z52_live_photo_state_t *st, char drive, uint32_t mount_gen);
int  z52_lp_decode_file_id(uint32_t fid, char *out_drive,
                           uint32_t *out_dir_num, uint32_t *out_file_num);
int  z52_lp_find_still_jpeg(z52_live_photo_state_t *st, uint32_t file_id,
                            char *out_drive, char out_path[64], char out_digits[5]);

/* Hooks & LiveView OSD badge (live_photo_hooks.c) */
void z52_lp_update_badge(z52_live_photo_state_t *st);

#endif /* Z52_LIVE_PHOTO_INTERNAL_H */

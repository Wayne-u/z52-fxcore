#ifndef Z52_RAM_H
#define Z52_RAM_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_memory_map_gen.h"

/*
 * Unified 64 KB RW state RAM layout at Z52_STATE_RAM_VA (0x0A165F0000).
 *
 *   +0x0000 .. +0x00FF (256 B)    : Fixed core runtime services (z52_core_ram_t)
 *   +0x0100 .. +0xAFFF (43.75 KB) : Feature state arena allocated by PatchBuilder
 *                                   (emitted into build/<name>/gen/z52_ram_slots.h;
 *                                    RamAllocator strictly asserts < +0xB000)
 *   +0xB000 .. +0xCFFF (8 KB)     : Resident Loader async worker stack (Z52_RAM_LOADER_STACK_VA)
 *   +0xD000 .. +0xDFFF (4 KB)     : Layer-2 EXPEED 7 ISP MIPU_LV driver (Z52_RAM_ISP_MIPU_VA)
 *   +0xE000 .. +0xEFFF (4 KB)     : Layer-2 EXPEED 7 DISP View Assist driver (Z52_RAM_DISP_VA_VA)
 *   +0xF000 .. +0xFFFF (4 KB)     : Resident Flash-Once Loader (Z52_RAM_LOADER_VA)
 */

/* Fixed Layer-2 driver and resident loader slots come from z52_memory_map_gen.h */

#if defined(__aarch64__)
_Static_assert((Z52_RAM_LOADER_STACK_VA & 15ULL) == 0ULL,
               "Loader stack VA must be 16-byte aligned");
_Static_assert(Z52_RAM_LOADER_STACK_SIZE >= 4096u,
               "Loader stack size must be at least 4 KiB");
_Static_assert(Z52_RAM_LOADER_STACK_VA + Z52_RAM_LOADER_STACK_SIZE <= Z52_RAM_ISP_MIPU_VA,
               "Loader stack slot overlaps ISP MIPU slot");
_Static_assert(Z52_RAM_ISP_MIPU_VA + Z52_RAM_ISP_MIPU_SIZE <= Z52_RAM_DISP_VA_VA,
               "ISP MIPU RAM slot overlaps DISP VA slot");
_Static_assert(Z52_RAM_DISP_VA_VA + Z52_RAM_DISP_VA_SIZE <= Z52_RAM_LOADER_VA,
               "DISP VA RAM slot overlaps Loader slot");
_Static_assert(Z52_RAM_LOADER_VA + Z52_RAM_LOADER_SIZE <= Z52_STATE_RAM_VA + Z52_STATE_RAM_SIZE,
               "Loader RAM slot exceeds Z52_STATE_RAM_SIZE");
#endif

typedef struct z52_gate_state {
    uint32_t magic;          /* +0x00: Z52_GATE_MAGIC once initialized */
    uint32_t version;        /* +0x04: Z52_GATE_VERSION */
    uint32_t state;          /* +0x08: Z52_STATE_* */
    uint32_t cmd;            /* +0x0C: Z52_CMD_* (consumed by z52_gate_poll) */
    uint32_t feature_mask;   /* +0x10: enabled feature bits when ARMED */
    uint32_t arm_source;     /* +0x14: Z52_ARM_SRC_* */
    uint32_t ever_armed;     /* +0x18: latched 1 once armed; blocks FW update */
    uint32_t poll_count;     /* +0x1C: heartbeat incremented by z52_gate_poll */
    uint32_t last_probe_rc;      /* +0x20: last SD .arm probe status */
    uint32_t slot37_demand_mask; /* +0x24: active owners requiring Slot 37 (flag_pred_eval) */
    uint64_t slot37_entry_va;    /* +0x28: Pure-RO Slot 37 dispatcher VA (armed on demand only) */
    uint32_t slot37_pub_state;   /* +0x30: bit0=LOCKED, bit1=DIRTY for single-publisher Slot 37 sync */
    uint32_t reserved[3];        /* +0x34..+0x3F: padded to 64 bytes */
} z52_gate_state_t;

typedef struct z52_persist_state {
    uint32_t valid;          /* +0x00: 1 if valid persisted word decoded */
    uint32_t last_payload;   /* +0x04: last 16-bit payload read/written */
    uint32_t save_count;     /* +0x08: number of SNOR flush requests */
    uint32_t reserved[5];    /* +0x0C..+0x1F: padded to 32 bytes */
} z52_persist_state_t;

typedef struct z52_menu_state {
    uint32_t video_entry_cnt;    /* +0x00 */
    uint32_t video_refresh_cnt;  /* +0x04 */
    uint32_t open_custom_cnt;    /* +0x08 */
    uint32_t sub_entry_cnt;      /* +0x0C */
    uint32_t pick_cnt;           /* +0x10 */
    uint32_t active_custom_idx;  /* +0x14: 0..N-1 or 0xFFFFFFFFu (stock) */
    uint32_t last_picked_item;   /* +0x18 */
    uint32_t last_picked_row;    /* +0x1C */
} z52_menu_state_t;

typedef struct z52_osd_state {
    uint32_t active_mask;      /* +0x00: bitmask of active OSD overlays (Z52_OSD_OWNER_*) */
    uint32_t draw_count;       /* +0x04 */
    uint64_t fc_alpha_ring[3]; /* +0x08..+0x1F: triple-buffered OSD alpha PAs seen by False Color */
} z52_osd_state_t;

typedef struct z52_lv_pipe_ctrl {
    uint64_t fc_lut_va;        /* +0x00: non-zero => False Color active (const uint32_t[256] Y0Y1UV) */
    uint64_t log_lut_va;       /* +0x08: non-zero => Video Log LUT active (const uint8_t[14739]) */
    uint64_t photo_lut_va;     /* +0x10: non-zero => Photo 3D LUT active (const uint8_t[14739]) */
    uint32_t fc_frames;        /* +0x18: NV12 frames graded by False Color */
    uint32_t log_lut_frames;   /* +0x1C: NV12 frames graded by Video Log LUT */
    uint32_t photo_lut_frames; /* +0x20: NV12 frames graded by Photo 3D LUT */
    uint32_t last_w;           /* +0x24: last processed LiveView width */
    uint32_t last_h;           /* +0x28: last processed LiveView height */
    uint32_t lut_gen;          /* +0x2C: bumped by features when a LUT slot is updated/rescanned */
    uint32_t active_owner;     /* +0x30: 0=none, 1=FC, 2=Video Log LUT, 3=Photo 3D LUT */
    uint32_t skip_count;       /* +0x34: double-grade guard skips */
    uint64_t last_y_va;        /* +0x38: last graded Y plane DRAM VA */
} z52_lv_pipe_ctrl_t;

_Static_assert(sizeof(z52_lv_pipe_ctrl_t) == 64u, "z52_lv_pipe_ctrl_t must be 64 bytes");

typedef struct z52_core_ram {
    z52_gate_state_t    gate;             /* +0x00 (64 B) */
    z52_persist_state_t persist;          /* +0x40 (32 B) */
    z52_menu_state_t    menu;             /* +0x60 (32 B) */
    uint64_t            _pad_font_pre;    /* +0x80 (8 B) -> aligns menu_font_rec to +0x88 */
    uint64_t            menu_font_rec[2]; /* +0x88 (16 B): ((va - FW_FONT_CACHE_VA) & 15) == 0 */
    uint32_t            lut_scratch_lock; /* +0x98 (4 B): atomic try-lock for LUT scratch (zeroed on boot/resume) */
    uint32_t            _pad_font_post;   /* +0x9C (4 B) */
    z52_osd_state_t     osd;              /* +0xA0 (32 B) */
    z52_lv_pipe_ctrl_t  lv;               /* +0xC0..+0xFF (64 B) */
} z52_core_ram_t;

_Static_assert(offsetof(z52_core_ram_t, gate) == 0x00u, "gate offset");
_Static_assert(offsetof(z52_core_ram_t, persist) == 0x40u, "persist offset");
_Static_assert(offsetof(z52_core_ram_t, menu) == 0x60u, "menu offset");
_Static_assert((offsetof(z52_core_ram_t, menu_font_rec) & 15u) == 8u, "font record must match FW_FONT_CACHE_VA mod 16 == 8");
_Static_assert(offsetof(z52_core_ram_t, osd) == 0xA0u, "osd offset");
_Static_assert(offsetof(z52_core_ram_t, lv) == 0xC0u, "lv offset");
_Static_assert(sizeof(z52_core_ram_t) == 0x100u, "core RAM block must be 256 bytes");

static inline volatile z52_core_ram_t *z52_core_ram(void) {
    return (volatile z52_core_ram_t *)(uintptr_t)Z52_STATE_RAM_VA;
}

#if defined(__has_include)
#  if __has_include("z52_ram_slots.h")
#    include "z52_ram_slots.h"
#  endif
#endif

#endif /* Z52_RAM_H */

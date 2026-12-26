#ifndef Z52_FEAT_H265_OPENGATE_H
#define Z52_FEAT_H265_OPENGATE_H

#include <stddef.h>
#include <stdint.h>

#include "z52_gate.h"
#include "z52_settings.h"
#include "z52_og_addrs.h"
#include "z52_h265_og_addrs.h"
#include "z52_mem.h"
#include "z52_rtos.h"
#include "z52_cam_state.h"

#define Z52_H265_OG_MAGIC           0x5A353248u
#define Z52_H265_OG_VERSION         1u

#define Z52_H265_OG_OFF             0u
#define Z52_H265_OG_3840_2560       1u

typedef struct z52_h265_og_state {
    /*
     * Stable z52_ctl.py ABI.
     * The first 26 uint32_t words occupy +0x000 through +0x067.
     * Do not reorder, resize or insert fields in this prefix.
     */
    uint32_t magic;                 /* +0x000 */
    uint32_t version;               /* +0x004 */
    uint32_t mode;                  /* +0x008 */
    uint32_t latch;                 /* +0x00C */
    uint32_t token;                 /* +0x010 */
    uint32_t force_apply;           /* +0x014 */
    uint32_t persist_loaded;        /* +0x018 */
    uint32_t rec6_swapped;          /* +0x01C */
    uint32_t nctg_swapped;          /* +0x020 */
    uint32_t foreign_table;         /* +0x024 */
    uint32_t resv_fixes;            /* +0x028 */
    uint32_t pair_fixes;            /* +0x02C */
    uint32_t reg_fixes;             /* +0x030 */
    uint32_t bld_fixes;             /* +0x034 */
    uint32_t stop_fixes;            /* +0x038 */
    uint32_t readout_fixes;         /* +0x03C */
    uint32_t rate_fixes;            /* +0x040 */
    uint32_t nctg_fixes;            /* +0x044 */
    uint32_t sensor_fixes;          /* +0x048 */
    uint32_t window_fixes;          /* +0x04C */
    uint32_t window_og;             /* +0x050 */
    uint32_t replan_requests;       /* +0x054 */
    uint32_t replan_mark;           /* +0x058 */
    uint32_t guard_skips;           /* +0x05C */
    uint64_t stock_nctg_101_fn;     /* +0x060 */

    /* Existing four-core callback handoff storage. */
    uint8_t  resv_armed[4];         /* +0x068 */
    uint8_t  pair_cls[4];           /* +0x06C */
    uint8_t  ead0_match[4];         /* +0x070 */
    uint8_t  eb14_match[4];         /* +0x074 */
    uint8_t  rate_match[4];         /* +0x078 */
    uint8_t  compare_mark[4];       /* +0x07C */

    uint64_t saved_ead0_out[4];     /* +0x080 */
    uint64_t saved_eb14_out[4];     /* +0x0A0 */
    uint64_t saved_rate_dst[4];     /* +0x0C0 */
    uint64_t saved_plan_spec[4];    /* +0x0E0 */
    uint64_t saved_dims_spec[4];    /* +0x100 */
    uint64_t saved_dims_out[4];     /* +0x120 */
    uint64_t saved_sens_dst[4];     /* +0x140 */
    uint64_t saved_sens_src[4];     /* +0x160 */
    uint32_t saved_sens_len[4];     /* +0x180 */
    uint64_t saved_cls_in[4];       /* +0x190 */

    /* Pool 0x50 transaction state. */
    uint32_t resv_in_flight;        /* +0x1B0: atomic transaction lock */
    uint32_t resv_tx_owner;         /* +0x1B4: initiating CPU slot */
    uint32_t resv_saved_slot;       /* +0x1B8: stock slot to restore */
    uint32_t resv_contended;        /* +0x1BC: nested callbacks pending */
    uint32_t slot_recoveries;       /* +0x1C0: idle slot recoveries */

    /* Session teardown, runtime guards and LiveView coordination. */
    uint32_t active_stop_latch;     /* +0x1C4 */
    uint32_t dx_blocked;            /* +0x1C8 */
    uint32_t applied_og;            /* +0x1CC */
    uint32_t replan_needed;         /* +0x1D0 */
} z52_h265_og_state_t;

_Static_assert(offsetof(z52_h265_og_state_t, magic) == 0x000u,
               "H.265 state magic ABI changed");
_Static_assert(offsetof(z52_h265_og_state_t, guard_skips) == 0x05Cu,
               "H.265 guard_skips ABI changed");
_Static_assert(offsetof(z52_h265_og_state_t, stock_nctg_101_fn) == 0x060u,
               "H.265 NCTG pointer ABI changed");
_Static_assert(offsetof(z52_h265_og_state_t, resv_armed) ==
               26u * sizeof(uint32_t),
               "H.265 z52_ctl.py ABI prefix changed");
_Static_assert(offsetof(z52_h265_og_state_t, saved_cls_in) == 0x190u,
               "H.265 callback handoff layout changed");
_Static_assert(offsetof(z52_h265_og_state_t, resv_in_flight) == 0x1B0u,
               "H.265 transaction fields must follow saved_cls_in");
_Static_assert(sizeof(z52_h265_og_state_t) <= 512u,
               "z52_h265_og_state_t must fit in 512 B");

#include "z52_ram_slots.h"

#ifndef Z52_RAM_H265_OPENGATE_VA
#error "Z52_RAM_H265_OPENGATE_VA missing from z52_ram_slots.h (BuildPlan RAM allocation required)"
#endif

#ifdef Z52_RAM_H265_OPENGATE_SIZE
_Static_assert(sizeof(z52_h265_og_state_t) <= Z52_RAM_H265_OPENGATE_SIZE,
               "z52_h265_og_state_t exceeds allocated RAM slot");
#endif

#define Z52_H265_OG_STATE_VA Z52_RAM_H265_OPENGATE_VA

static inline volatile z52_h265_og_state_t *z52_h265_og_state(void) {
    return (volatile z52_h265_og_state_t *)(uintptr_t)Z52_H265_OG_STATE_VA;
}

/* Lifecycle and menu entry points. */
void     z52_hv_init(void);
void     z52_hv_tick(void);
uint32_t z52_hv_menu_get(void);
void     z52_hv_menu_pick(uint32_t idx);

/* H.265 ROM hook callbacks, slots 70 through 77. */
void z52_hv_resv_before(uint64_t *regs);
void z52_hv_resv_after(uint64_t *regs);
void z52_hv_pair_before(uint64_t *regs);
void z52_hv_pair_after(uint64_t *regs);
void z52_hv_reg_before(uint64_t *regs);
void z52_hv_bld_before(uint64_t *regs);
void z52_hv_stop_before(uint64_t *regs);
void z52_hv_ead0_before(uint64_t *regs);
void z52_hv_ead0_after(uint64_t *regs);
void z52_hv_eb14_before(uint64_t *regs);
void z52_hv_eb14_after(uint64_t *regs);
void z52_hv_rate_before(uint64_t *regs);
void z52_hv_rate_after(uint64_t *regs);

/* Shared sensor, AF and LiveView callbacks. */
void z52_hv_plan_before(uint64_t *regs);
void z52_hv_plan_after(uint64_t *regs);
void z52_hv_dims_before(uint64_t *regs);
void z52_hv_dims_after(uint64_t *regs);
void z52_hv_sens_copy_before(uint64_t *regs);
void z52_hv_sens_copy_after(uint64_t *regs);
void z52_hv_size_6k_tail(uint64_t *regs);
void z52_hv_cls_before(uint64_t *regs);
void z52_hv_cls_after(uint64_t *regs);
void z52_hv_compare_before(uint64_t *regs);
void z52_hv_compare_after(uint64_t *regs);
void z52_hv_apply_release(uint64_t *regs);
void z52_hv_apply_acquire(uint64_t *regs);
void z52_hv_window_before(uint64_t *regs);
void z52_hv_view_mask_before(uint64_t *regs);

/* Shared internal helpers. */

static inline uint32_t hv_dram_ok(uint64_t va, uint64_t len) {
    return z52_mem_to_pa(va, len) != 0ULL ? 1u : 0u;
}

static inline uint8_t hv_rd8(uint64_t va) {
    return *(volatile const uint8_t *)(uintptr_t)va;
}

static inline uint16_t hv_rd16(uint64_t va) {
    return *(volatile const uint16_t *)(uintptr_t)va;
}

static inline void hv_wr16(uint64_t va, uint16_t v) {
    *(volatile uint16_t *)(uintptr_t)va = v;
}

static inline uint32_t hv_rd32(uint64_t va) {
    return *(volatile const uint32_t *)(uintptr_t)va;
}

static inline void hv_wr32(uint64_t va, uint32_t v) {
    *(volatile uint32_t *)(uintptr_t)va = v;
}

static inline uint64_t hv_rd64(uint64_t va) {
    return *(volatile const uint64_t *)(uintptr_t)va;
}

static inline void hv_wr64(uint64_t va, uint64_t v) {
    *(volatile uint64_t *)(uintptr_t)va = v;
}

static inline uint32_t hv_is_h265_vft(uint32_t vft) {
    return (vft == FW_HV_VFT_H265_8BIT ||
            vft == FW_HV_VFT_H265_10BIT) ? 1u : 0u;
}

/*
 * The resolved configuration includes automatic DX lens cropping.
 * Preserve the last observation until another valid configuration
 * supplies the effective image area or the H.265 session is released.
 */
static inline void hv_refresh_dx_blocked(
    volatile z52_h265_og_state_t *st,
    uint64_t cfg) {
    if (st->force_apply == 0u && hv_dram_ok(cfg, 0x390ULL)) {
        st->dx_blocked =
            (hv_rd32(cfg + 0x008ULL) != FW_HV_CFG_AREA_FX)
                ? 1u
                : 0u;
    }
}

static inline void hv_request_replan(
    volatile z52_h265_og_state_t *st) {
    st->replan_needed = 1u;
    st->replan_mark = 0u;
}

static inline void hv_guard_skip(volatile z52_h265_og_state_t *st) {
    (void)__atomic_add_fetch(&st->guard_skips, 1u, __ATOMIC_RELAXED);
}

static inline void hv_resv_unlock(volatile z52_h265_og_state_t *st) {
    __atomic_store_n(&st->resv_in_flight, 0u, __ATOMIC_RELEASE);
}

uint32_t z52_hv_is_eligible(volatile const z52_h265_og_state_t *st);
uint32_t z52_hv_session_active(volatile const z52_h265_og_state_t *st);
uint32_t z52_hv_frontend_active(volatile const z52_h265_og_state_t *st);
void z52_hv_sync_rec6(volatile z52_h265_og_state_t *st, uint32_t enable);

#endif /* Z52_FEAT_H265_OPENGATE_H */

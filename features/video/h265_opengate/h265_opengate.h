#ifndef Z52_FEAT_H265_OPENGATE_H
#define Z52_FEAT_H265_OPENGATE_H

#include <stdint.h>
#include "z52_gate.h"
#include "z52_settings.h"
#include "z52_og_addrs.h"
#include "z52_h265_og_addrs.h"
#include "z52_mem.h"

#define Z52_H265_OG_MAGIC           0x5A353248u  /* "Z52H" */
#define Z52_H265_OG_VERSION         1u

#define Z52_H265_OG_OFF             0u  /* Stock 16:9 UHD 3840x2160 */
#define Z52_H265_OG_3840_2560       1u  /* 3:2 OpenGate 3840x2560 (8/10-bit 24/25/30p) */

typedef struct z52_h265_og_state {
    uint32_t magic;                 /* +0x000: Z52_H265_OG_MAGIC (0x5A353248) */
    uint32_t version;               /* +0x004: Z52_H265_OG_VERSION (1) */
    uint32_t mode;                  /* +0x008: 0=OFF, 1=3840x2560 3:2 */
    uint32_t latch;                 /* +0x00C: 1 while 4-slot Pool 0x50 3:2 session is latched */
    uint32_t token;                 /* +0x010: latched Pool 0x50 handle */
    uint32_t force_apply;           /* +0x014: 1 = QEMU/ctl bypass for testing */
    uint32_t persist_loaded;        /* +0x018: 1 once SNOR mode synced */
    uint32_t rec6_swapped;          /* +0x01C: 1 while REC6 is switched to 6064x4040 + BLOCK_OPEN */
    uint32_t nctg_swapped;          /* +0x020: 1 while FW_HV_NCTG_101_PTR_VA points to wrapper */
    uint32_t foreign_table;         /* +0x024: non-zero if stock REC6 / slot table unexpected */
    uint32_t resv_fixes;            /* +0x028: Pool 0x50 4-slot 0xBB5600 reservations */
    uint32_t pair_fixes;            /* +0x02C: hv_pair class 2 -> {3840, 2560} hits */
    uint32_t reg_fixes;             /* +0x030: hv_reg descriptor 0x870 -> 0xA00 hits */
    uint32_t bld_fixes;             /* +0x034: hv_bld descriptor 0x870/0x880 -> 0xA00 hits */
    uint32_t stop_fixes;            /* +0x038: hv_stop class 3 -> 2 (2560-row surface) hits */
    uint32_t readout_fixes;         /* +0x03C: hv_ead0 / hv_eb14 3432 -> 4040 hits */
    uint32_t rate_fixes;            /* +0x040: hv_rate 0x870 -> 0xA00 hits */
    uint32_t nctg_fixes;            /* +0x044: NCTG tag 0x101 0x08700F00 -> 0x0A000F00 hits */
    uint32_t sensor_fixes;          /* +0x048: plan/dims/sens/size/cls hits in H.265 3:2 */
    uint32_t window_fixes;          /* +0x04C: LCD/EVF 3:2 monitor window fixes */
    uint32_t window_og;             /* +0x050: last applied monitor 3:2 flag */
    uint32_t replan_requests;       /* +0x054: extra LiveView compare rebuilds */
    uint32_t replan_mark;           /* +0x058: dedup mark for compare rebuild */
    uint32_t guard_skips;           /* +0x05C: safe fallbacks due to DX / e-VR / Hi-Res Zoom */
    uint64_t stock_nctg_101_fn;     /* +0x060: saved stock FW_HV_NCTG_101_PTR_VA */
    /* Per-CPU before->after handoff slots (4 cores) */
    uint8_t  resv_armed[4];         /* +0x068: 1 if hv_resv_before wrote HV_SLOT_OPEN */
    uint8_t  pair_cls[4];           /* +0x06C: saved w0 for hv_pair */
    uint8_t  ead0_match[4];         /* +0x070: saved (sel==0 && idx==2) for hv_ead0 */
    uint8_t  eb14_match[4];         /* +0x074: saved (idx==2) for hv_eb14 */
    uint8_t  rate_match[4];         /* +0x078: saved UHD 8/10-bit 24/25/30p match */
    uint8_t  compare_mark[4];       /* +0x07C: saved compare trigger */
    uint64_t saved_ead0_out[4];     /* +0x080..+0x09F */
    uint64_t saved_eb14_out[4];     /* +0x0A0..+0x0BF */
    uint64_t saved_rate_dst[4];     /* +0x0C0..+0x0DF */
    uint64_t saved_plan_spec[4];    /* +0x0E0..+0x0FF */
    uint64_t saved_dims_spec[4];    /* +0x100..+0x11F */
    uint64_t saved_dims_out[4];     /* +0x120..+0x13F */
    uint64_t saved_sens_dst[4];     /* +0x140..+0x15F */
    uint64_t saved_sens_src[4];     /* +0x160..+0x17F */
    uint32_t saved_sens_len[4];     /* +0x180..+0x18F */
    uint64_t saved_cls_in[4];       /* +0x190..+0x1AF */
} z52_h265_og_state_t;

_Static_assert(sizeof(z52_h265_og_state_t) <= 512u, "z52_h265_og_state_t must fit in 512 B");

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

/* Lifecycle & menu entry points */
void     z52_hv_init(void);
void     z52_hv_tick(void);
uint32_t z52_hv_menu_get(void);
void     z52_hv_menu_pick(uint32_t idx);

/* H.265 3:2 ROM hook callbacks (Slots 70..77) */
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

/* Shared sensor/AF/LiveView 3:2 hook callbacks (active only in Movie H.265 3:2) */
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

/* Internal helpers shared between h265_opengate.c and h265_hooks.c */
static inline void hv_dmb_st(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline uint32_t hv_cpu_slot(void) {
#ifdef __aarch64__
    uint64_t mpidr = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return (uint32_t)(mpidr & 3ULL);
#else
    return 0u;
#endif
}

static inline uint32_t hv_dram_ok(uint64_t va, uint64_t len) {
    return (z52_mem_to_pa(va, len) != 0ULL) ? 1u : 0u;
}

static inline uint8_t  hv_rd8(uint64_t va)  { return *(volatile const uint8_t *)(uintptr_t)va; }
static inline uint16_t hv_rd16(uint64_t va) { return *(volatile const uint16_t *)(uintptr_t)va; }
static inline void     hv_wr16(uint64_t va, uint16_t v) { *(volatile uint16_t *)(uintptr_t)va = v; }
static inline uint32_t hv_rd32(uint64_t va) { return *(volatile const uint32_t *)(uintptr_t)va; }
static inline void     hv_wr32(uint64_t va, uint32_t v) { *(volatile uint32_t *)(uintptr_t)va = v; }
static inline uint64_t hv_rd64(uint64_t va) { return *(volatile const uint64_t *)(uintptr_t)va; }
static inline void     hv_wr64(uint64_t va, uint64_t v) { *(volatile uint64_t *)(uintptr_t)va = v; }

uint32_t z52_hv_is_eligible(volatile const z52_h265_og_state_t *st);
uint32_t z52_hv_session_active(volatile const z52_h265_og_state_t *st);
void     z52_hv_sync_rec6(volatile z52_h265_og_state_t *st, uint32_t enable);

#endif /* Z52_FEAT_H265_OPENGATE_H */

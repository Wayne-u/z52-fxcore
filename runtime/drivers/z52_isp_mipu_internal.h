#ifndef Z52_ISP_MIPU_INTERNAL_H
#define Z52_ISP_MIPU_INTERNAL_H

#include "z52_isp_mipu.h"
#include "z52_mem.h"

/* Driver-internal helpers shared between z52_isp_mipu.c (LiveView / Stage-0 / control)
 * and z52_isp_mipu_still.c (MIPU Main still capture). */

extern const uint16_t z52_isp_mipu_cpxs_col_offs[FW_MIPU_S2_CPXS_ROWS];
extern const uint8_t  z52_isp_mipu_cpxs_flg_idx[FW_MIPU_S2_CPXS_ROWS];
extern const uint16_t z52_isp_mipu_rgb65_col_offs[3];
extern const uint8_t  z52_isp_mipu_rgb65_flg_idx[3];

static inline void mipu_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline int mipu_ptr_valid(uint64_t ptr, uint64_t len) {
    if (ptr == 0ULL || (ptr & 3ULL) != 0ULL) {
        return 0;
    }
#ifdef __aarch64__
    return z52_mem_to_pa(ptr, len) != 0ULL;
#else
    (void)len;
    return 1;
#endif
}

static inline int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* Evaluate a 65-point curve (0..4095) at integer 12-bit input x in 0..4095. */
static inline uint16_t eval_rgb65_u12(const volatile uint16_t curve[65], uint16_t x) {
    if (x >= FW_MIPU_S2_RGB65_MAX) {
        return curve[64];
    }
    uint32_t idx  = (uint32_t)x >> 6;
    uint32_t frac = (uint32_t)x & 63u;
    if (idx >= 64u) {
        return curve[64];
    }
    uint32_t v0 = curve[idx];
    uint32_t v1 = curve[idx + 1u];
    uint32_t v  = (v0 * (64u - frac) + v1 * frac + 32u) >> 6;
    return (uint16_t)(v > FW_MIPU_S2_RGB65_MAX ? FW_MIPU_S2_RGB65_MAX : v);
}

static inline int mipu_is_active_now(volatile const z52_isp_mipu_ram_t *st) {
    if (st->magic != Z52_ISP_MIPU_MAGIC ||
        st->active == 0u ||
        (st->grade.flags & Z52_MIPU_GRADE_VALID) == 0u) {
        return 0;
    }
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    if (shoot_mode >= 31u) {
        return 0;
    }
    return ((st->shoot_mode_mask & (1u << shoot_mode)) != 0u) ? 1 : 0;
}

static inline int mipu_native_pc_ready(volatile const z52_isp_mipu_ram_t *st) {
    return (st->base_profile == Z52_MIPU_BASE_NEUTRAL &&
            st->native_pc_recipe_va != 0ULL) ? 1 : 0;
}

static inline int mipu_grade_allowed(volatile const z52_isp_mipu_ram_t *st, int is_still) {
    if ((st->native_pc_flags & Z52_MIPU_NPC_BYPASS_2A) != 0u) {
        return 0;
    }
    if (st->base_profile == Z52_MIPU_BASE_NEUTRAL) {
        if (!mipu_native_pc_ready(st)) {
            return 0;
        }
        uint32_t ok = is_still ? st->still_s0_ok : st->lv_s0_ok;
        if (ok == 0u) {
            return 0;
        }
    }
    return 1;
}

void z52_isp_mipu_init_if_needed(volatile z52_isp_mipu_ram_t *st);
void z52_isp_mipu_compose_m1_cmat(
    volatile const z52_isp_mipu_ram_t *st, uint64_t out_s1, uint32_t col_off);
int  z52_isp_mipu_native_curve_s2_before(
    uint64_t *regs, int is_still, uint32_t path_bit, int force_bypass);
void z52_isp_mipu_native_curve_s2_after(uint64_t *regs);

#endif /* Z52_ISP_MIPU_INTERNAL_H */

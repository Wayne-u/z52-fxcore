#ifndef Z52_NRAW_INTERNAL_H
#define Z52_NRAW_INTERNAL_H

#include "nraw_opengate.h"
#include "nraw_plan.h"
#include "z52_hud_addrs.h"
#include "z52_mem.h"

/* Feature-internal helpers shared across nraw_opengate.c, nraw_menu.c, and nraw_hooks.c. */

static inline uint32_t dram_ptr_ok(uint64_t va, uint64_t len) {
    return (z52_mem_to_pa(va, len) != 0ULL) ? 1u : 0u;
}

static inline uint8_t rd8(uint64_t va) {
    return *(volatile const uint8_t *)(uintptr_t)va;
}

static inline void wr8(uint64_t va, uint8_t v) {
    *(volatile uint8_t *)(uintptr_t)va = v;
}

static inline uint16_t rd16(uint64_t va) {
    return *(volatile const uint16_t *)(uintptr_t)va;
}

static inline void wr16(uint64_t va, uint16_t v) {
    *(volatile uint16_t *)(uintptr_t)va = v;
}

static inline uint32_t rd32(uint64_t va) {
    return *(volatile const uint32_t *)(uintptr_t)va;
}

static inline void wr32(uint64_t va, uint32_t v) {
    *(volatile uint32_t *)(uintptr_t)va = v;
}

static inline uint64_t rd64(uint64_t va) {
    return *(volatile const uint64_t *)(uintptr_t)va;
}

static inline uint32_t rbe32(uint64_t va) {
    return ((uint32_t)rd8(va) << 24)
         | ((uint32_t)rd8(va + 1ULL) << 16)
         | ((uint32_t)rd8(va + 2ULL) << 8)
         | (uint32_t)rd8(va + 3ULL);
}

static inline uint32_t rle16_u(uint64_t va) {
    return (uint32_t)rd8(va) | ((uint32_t)rd8(va + 1ULL) << 8);
}

static inline void wle16_u(uint64_t va, uint32_t v) {
    wr8(va, (uint8_t)(v & 0xFFu));
    wr8(va + 1ULL, (uint8_t)((v >> 8) & 0xFFu));
}

static inline uint32_t rle32_u(uint64_t va) {
    return rle16_u(va) | (rle16_u(va + 2ULL) << 16);
}

static inline uint32_t nraw_og_cpu_slot(void) {
#ifdef __aarch64__
    uint64_t mpidr = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return (uint32_t)(mpidr & 3ULL);
#else
    return 0u;
#endif
}

static inline uint32_t og_block_mixed(uint64_t va) {
    uint32_t ok = 1u;
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        uint16_t v = rd16(va + i);
        ok &= (v == rd16(FW_OG_BLOCK_STOCK_VA + i) || v == rd16(FW_OG_BLOCK_OPEN_VA + i)) ? 1u : 0u;
    }
    return ok;
}

static inline void og_copy_block16(uint64_t dst_va, uint64_t src_va) {
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        wr16(dst_va + i, rd16(src_va + i));
    }
}

static inline uint32_t og_row_mixed(uint64_t va) {
    uint16_t v = rd16(va);
    return (v == 3432u || v == 4040u) ? 1u : 0u;
}

static inline uint32_t og_apart(uint64_t in_va, uint64_t out_va) {
    return (in_va != 0ULL && out_va != 0ULL && (out_va + 4ULL <= in_va || out_va >= in_va + 0x30ULL)) ? 1u : 0u;
}

static inline uint32_t quality_to_tenc_factor(uint32_t q) {
    switch (q) {
        case Z52_NRAW_QUAL_BASIC_10: return 10u;
        case Z52_NRAW_QUAL_LOW_08:   return 8u;
        case Z52_NRAW_QUAL_FINE_20:  return 20u;
        default:                     return 15u;
    }
}

static inline void format_to_dims(uint32_t fmt, uint32_t *w, uint32_t *h) {
    switch (fmt) {
        case Z52_NRAW_FMT_4K_3_2_OG: *w = 4032u; *h = 2688u; break;
        case Z52_NRAW_FMT_6K_16_9:   *w = 6048u; *h = 3402u; break;
        case Z52_NRAW_FMT_6K_3_2_OG: *w = 6048u; *h = 4032u; break;
        default:                     *w = 4032u; *h = 2268u; break;
    }
}

static inline void format_to_coded_dims(uint32_t fmt, uint16_t *w, uint16_t *h) {
    switch (fmt) {
        case Z52_NRAW_FMT_4K_3_2_OG: *w = 4040u; *h = 2692u; break;
        case Z52_NRAW_FMT_6K_16_9:   *w = 6060u; *h = 3410u; break;
        case Z52_NRAW_FMT_6K_3_2_OG: *w = 6060u; *h = 4040u; break;
        default:                     *w = 4040u; *h = 2276u; break;
    }
}

static inline uint32_t fmt_to_og_kind(uint32_t fmt) {
    if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        return 6u;
    }
    if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
        return 4u;
    }
    return 0u;
}

static inline uint32_t og_dims_open(uint32_t w, uint32_t h) {
    return ((h == 4040u && w >= 4000u && w <= 6064u) ||
            (w >= 4032u && w <= 4040u && h >= 2688u && h <= 2692u)) ? 1u : 0u;
}

static inline uint32_t og_in_movie_nraw(volatile const z52_nraw_opengate_state_t *st) {
    if (st->force_apply != 0u) {
        return 1u;
    }
    if (rd32(FW_OG_SHOOT_MODE_VA) != 1u) {
        return 0u;
    }
    return (rd32(FW_OG_VIDEO_FILE_TYPE_VA) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1u : 0u;
}

static inline uint32_t og_effective_format(volatile const z52_nraw_opengate_state_t *st) {
    if (st->magic != Z52_NRAW_OG_MAGIC || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return Z52_NRAW_FMT_4K_16_9;
    return st->applied_format;
}

static inline uint32_t og_requested_format(volatile const z52_nraw_opengate_state_t *st, uint64_t ctx) {
    if (!dram_ptr_ok(ctx, 0x390u) || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) ||
        rd32(ctx) != 1u || rd32(ctx + 4u) != 0u ||
        rd32(ctx + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW) return Z52_NRAW_FMT_4K_16_9;
    uint32_t pending = st->pending_format;
    uint32_t fmt = pending ? pending - 1u : st->format_mode;
    uint32_t size = rd32(ctx + 0x37Cu);
    if (size == 6u) {
        if (!og_6k_plan(ctx)) return Z52_NRAW_FMT_4K_16_9;
        return fmt == Z52_NRAW_FMT_6K_3_2_OG ? fmt : Z52_NRAW_FMT_6K_16_9;
    }
    return size == 4u && fmt == Z52_NRAW_FMT_4K_3_2_OG ? fmt : Z52_NRAW_FMT_4K_16_9;
}

static inline uint32_t og_active_32_kind(volatile const z52_nraw_opengate_state_t *st) {
    return fmt_to_og_kind(og_effective_format(st));
}

static inline uint32_t og_restore_tag(uint32_t fmt, uint32_t rate) {
    return fmt && rate >= 6u && rate <= 8u ? 16u | ((rate - 6u) << 2) | fmt : 0u;
}

void z52_nraw_og_init_if_needed(volatile z52_nraw_opengate_state_t *st);
void z52_nraw_og_sync_from_persist(volatile z52_nraw_opengate_state_t *st);

#endif /* Z52_NRAW_INTERNAL_H */

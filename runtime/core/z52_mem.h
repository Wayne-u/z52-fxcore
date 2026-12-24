#ifndef Z52_MEM_H
#define Z52_MEM_H

#include <stddef.h>
#include <stdint.h>
#include "z52_mmu_addrs.h"

/*
 * Reusable EXPEED 7 / AArch64 MMU Cacheable-DRAM Alias & D-Cache Maintenance Helpers
 * (Layer 2 pure-header hardware primitive, ZERO writable state, ZERO feature policy).
 *
 * Translates any valid mapped DRAM address (Image Bank or System DRAM, whether passed as
 * non-cacheable PA 0x0840..0x08FF / 0x0A00..0x0A3F or cacheable VA 0x0C40..0x0CFF /
 * 0x0E00..0x0E3F) into:
 *   - z52_mem_to_pa()        : canonical physical address (0x0840..0x08FF or 0x0A00..0x0A3F)
 *   - z52_mem_to_cacheable() : guaranteed Write-Back Cacheable VA (0x0C40..0x0CFF or 0x0E00..0x0E3F)
 *
 * Rejects unmapped L1 gaps (0x0800..0x083F, 0x0900..0x09FF, 0x0A40..0x0BFF,
 * 0x0C00..0x0C3F, 0x0D00..0x0DFF, 0x0E40..0x0FFF) and address wraparounds cleanly.
 *
 * Always pair DMA buffer reads/writes through z52_mem_to_cacheable() with:
 *   1. z52_mem_dcache_inv(va, len)   before CPU reads DMA-written pixels
 *   2. z52_mem_dcache_clean(va, len) after CPU writes before hardware DMA reads pixels
 */

static inline uint64_t z52_mem_to_pa(uint64_t addr, uint64_t len) {
    if (len == 0ULL) {
        return 0ULL;
    }
    if ((addr >> 34) == 3ULL) {
        addr -= FW_MMU_CACHE_ALIAS_OFFSET;
    }
    uint64_t end = addr + len;
    if (end < addr) {
        return 0ULL;
    }
    if (addr >= FW_MMU_IMG_PA_BASE && end <= FW_MMU_IMG_PA_LIMIT) {
        return addr;
    }
    if (addr >= FW_MMU_SYS_PA_BASE && end <= FW_MMU_SYS_PA_LIMIT) {
        return addr;
    }
    return 0ULL;
}

static inline uint64_t z52_mem_to_cacheable(uint64_t addr, uint64_t len) {
    uint64_t pa = z52_mem_to_pa(addr, len);
    if (pa == 0ULL) {
        return 0ULL;
    }
    return pa + FW_MMU_CACHE_ALIAS_OFFSET;
}

static inline void *z52_mem_to_cacheable_ptr(uint64_t addr, uint64_t len) {
    return (void *)(uintptr_t)z52_mem_to_cacheable(addr, len);
}

/* ---- 64-Byte Cache-Line D-Cache Maintenance Helpers (AArch64 Cortex-A53) ---- */

/* Clean D-cache to PoC over [addr, addr + len) (safe for any alignment). */
static inline void z52_mem_dcache_clean(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) {
        return;
    }
#if defined(__aarch64__)
    uintptr_t start = ((uintptr_t)addr) & ~63ULL;
    uintptr_t end   = (uintptr_t)addr + (uintptr_t)len;
    if (end < (uintptr_t)addr) {
        return;
    }
    for (uintptr_t p = start; p < end; p += 64u) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
#else
    (void)addr;
    (void)len;
#endif
}

/* Full-system data synchronization barrier for pairing with *_nodsb() loops. */
static inline void z52_mem_dsb_sy(void) {
#if defined(__aarch64__)
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

/* Clean & invalidate D-cache without trailing dsb sy (caller batches z52_mem_dsb_sy()). */
static inline void z52_mem_dcache_clean_inv_nodsb(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) {
        return;
    }
#if defined(__aarch64__)
    uintptr_t start = ((uintptr_t)addr) & ~63ULL;
    uintptr_t end   = (uintptr_t)addr + (uintptr_t)len;
    if (end < (uintptr_t)addr) {
        return;
    }
    for (uintptr_t p = start; p < end; p += 64u) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

/* Invalidate D-cache without trailing dsb sy (caller batches z52_mem_dsb_sy()).
 * Uses dc civac on partial edge cache lines so adjacent dirty bytes are never lost,
 * and dc ivac on all fully-covered interior 64B cache lines. */
static inline void z52_mem_dcache_inv_nodsb(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) {
        return;
    }
#if defined(__aarch64__)
    uintptr_t raw_start = (uintptr_t)addr;
    uintptr_t raw_end   = raw_start + (uintptr_t)len;
    if (raw_end < raw_start) {
        return;
    }
    uintptr_t p = raw_start & ~63ULL;
    if (p < raw_start) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    uintptr_t full_end = raw_end & ~63ULL;
    while (p < full_end) {
        __asm__ volatile("dc ivac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    if (p < raw_end) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

/* Clean & invalidate D-cache to PoC over [addr, addr + len) (safe for any alignment). */
static inline void z52_mem_dcache_clean_inv(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) {
        return;
    }
    z52_mem_dcache_clean_inv_nodsb(addr, len);
    z52_mem_dsb_sy();
}

/* Invalidate D-cache over [addr, addr + len) before CPU reads DMA-written RAM. */
static inline void z52_mem_dcache_inv(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) {
        return;
    }
    z52_mem_dcache_inv_nodsb(addr, len);
    z52_mem_dsb_sy();
}

#endif /* Z52_MEM_H */

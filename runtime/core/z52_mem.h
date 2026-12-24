#ifndef Z52_MEM_H
#define Z52_MEM_H

#include <stddef.h>
#include <stdint.h>

#include "fw_platform_backend.h"

/*
 * Cross-Platform (EXPEED 6/7) Memory, Cache, Barrier, MMIO & Timer Primitives
 * (Layer 2 pure-header hardware primitive, ZERO writable state, ZERO feature policy).
 *
 * All architecture/MMU/cache details are delegated to target `fw_platform_backend.h`.
 * Always pair DMA buffer reads/writes through z52_mem_to_cacheable() with:
 *   1. z52_mem_dcache_inv(va, len)   before CPU reads DMA-written memory
 *   2. z52_mem_dcache_clean(va, len) after CPU writes before hardware DMA reads memory
 */

/* ---- Cacheable-DRAM Alias Translation ---- */

static inline z52_pa_t z52_mem_to_pa(uintptr_t addr, size_t len) {
    return fw_be_to_pa(addr, len);
}

static inline uintptr_t z52_mem_to_cacheable(uintptr_t addr, size_t len) {
    return fw_be_to_cacheable(addr, len);
}

static inline void *z52_mem_to_cacheable_ptr(uintptr_t addr, size_t len) {
    return (void *)fw_be_to_cacheable(addr, len);
}

/* ---- D-Cache Maintenance & Memory Barriers ---- */

static inline void z52_mem_dsb_sy(void) {
    fw_be_dsb_sy();
}

static inline void z52_mem_dcache_clean_nodsb(const void *addr, size_t len) {
    fw_be_dcache_clean_nodsb(addr, len);
}

static inline void z52_mem_dcache_clean(const void *addr, size_t len) {
    fw_be_dcache_clean(addr, len);
}

static inline void z52_mem_dcache_clean_inv_nodsb(const void *addr, size_t len) {
    fw_be_dcache_clean_inv_nodsb(addr, len);
}

static inline void z52_mem_dcache_clean_inv(const void *addr, size_t len) {
    fw_be_dcache_clean_inv(addr, len);
}

static inline void z52_mem_dcache_inv_nodsb(const void *addr, size_t len) {
    fw_be_dcache_inv_nodsb(addr, len);
}

static inline void z52_mem_dcache_inv(const void *addr, size_t len) {
    fw_be_dcache_inv(addr, len);
}

static inline void z52_mem_wmb(void) {
    fw_be_wmb();
}

static inline void z52_mem_mb(void) {
    fw_be_mb();
}

static inline void z52_mem_rmb(void) {
    fw_be_rmb();
}

/* ---- Monotonic Timer Primitives (optional Z52_MEM_HOST_TIMER_HOOKS) ---- */

#ifdef Z52_MEM_HOST_TIMER_HOOKS
extern uint64_t z52_mem_host_cntpct(void);
extern uint64_t z52_mem_host_cntfrq(void);
#endif

static inline uint64_t z52_mem_cntpct(void) {
#ifdef Z52_MEM_HOST_TIMER_HOOKS
    return z52_mem_host_cntpct();
#else
    return fw_be_cntpct();
#endif
}

static inline uint64_t z52_mem_cntfrq(void) {
#ifdef Z52_MEM_HOST_TIMER_HOOKS
    return z52_mem_host_cntfrq();
#else
    return fw_be_cntfrq();
#endif
}

static inline uint64_t z52_mem_now_us(void) {
    uint64_t n = z52_mem_cntpct();
    uint64_t f = z52_mem_cntfrq();
    return f ? (n / f) * 1000000ULL + ((n % f) * 1000000ULL) / f : 0ULL;
}

/* ---- Pure-GPR Freestanding Copy & Zero Primitives (strict-aliasing safe, zero libc) ---- */

typedef uint64_t __attribute__((__may_alias__)) z52_u64_alias_t;
typedef uint32_t __attribute__((__may_alias__)) z52_u32_alias_t;

static inline void z52_mem_zero(void *dst, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n--) {
        *d++ = 0u;
    }
}

/* Freestanding copy with strict-aliasing-safe 64-bit (8B) and 32-bit (4B) fast paths. */
static inline void z52_mem_copy64(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    uintptr_t mis = (uintptr_t)d | (uintptr_t)s;
    if ((mis & 7u) == 0u) {
        z52_u64_alias_t *d64 = (z52_u64_alias_t *)d;
        const z52_u64_alias_t *s64 = (const z52_u64_alias_t *)s;
        size_t n64 = n >> 3;
        size_t i = 0u;
        for (; i + 4u <= n64; i += 4u) {
            uint64_t a = s64[i], b = s64[i + 1u], c = s64[i + 2u], e = s64[i + 3u];
            d64[i] = a; d64[i + 1u] = b; d64[i + 2u] = c; d64[i + 3u] = e;
        }
        for (; i < n64; i++) {
            d64[i] = s64[i];
        }
        d += (n64 << 3);
        s += (n64 << 3);
        n &= 7u;
    } else if ((mis & 3u) == 0u) {
        z52_u32_alias_t *d32 = (z52_u32_alias_t *)d;
        const z52_u32_alias_t *s32 = (const z52_u32_alias_t *)s;
        size_t n32 = n >> 2;
        size_t i = 0u;
        for (; i + 4u <= n32; i += 4u) {
            uint32_t a = s32[i], b = s32[i + 1u], c = s32[i + 2u], e = s32[i + 3u];
            d32[i] = a; d32[i + 1u] = b; d32[i + 2u] = c; d32[i + 3u] = e;
        }
        for (; i < n32; i++) {
            d32[i] = s32[i];
        }
        d += (n32 << 2);
        s += (n32 << 2);
        n &= 3u;
    }
    while (n--) {
        *d++ = *s++;
    }
}

/* ---- Volatile-Safe Copy & Zero Helpers ---- */

static inline void z52_mem_copy_to_vol(volatile void *dst, const void *src, size_t n) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (size_t i = 0u; i < n; i++) {
        d[i] = s[i];
    }
}

static inline void z52_mem_copy_from_vol(void *dst, const volatile void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const volatile uint8_t *s = (const volatile uint8_t *)src;
    for (size_t i = 0u; i < n; i++) {
        d[i] = s[i];
    }
}

static inline void z52_mem_copy_vol(volatile void *dst, const volatile void *src, size_t n) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const volatile uint8_t *s = (const volatile uint8_t *)src;
    for (size_t i = 0u; i < n; i++) {
        d[i] = s[i];
    }
}

static inline void z52_mem_zero_vol(volatile void *dst, size_t n) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    for (size_t i = 0u; i < n; i++) {
        d[i] = 0u;
    }
}

/* ---- Typed MMIO Accessors ---- */

static inline uint8_t  z52_mmio_rd8(uintptr_t addr)  { return *(const volatile uint8_t  *)addr; }
static inline uint16_t z52_mmio_rd16(uintptr_t addr) { return *(const volatile uint16_t *)addr; }
static inline uint32_t z52_mmio_rd32(uintptr_t addr) { return *(const volatile uint32_t *)addr; }
static inline uint64_t z52_mmio_rd64(uintptr_t addr) { return *(const volatile uint64_t *)addr; }

static inline void z52_mmio_wr8(uintptr_t addr, uint8_t v)   { *(volatile uint8_t  *)addr = v; }
static inline void z52_mmio_wr16(uintptr_t addr, uint16_t v) { *(volatile uint16_t *)addr = v; }
static inline void z52_mmio_wr32(uintptr_t addr, uint32_t v) { *(volatile uint32_t *)addr = v; }
static inline void z52_mmio_wr64(uintptr_t addr, uint64_t v) { *(volatile uint64_t *)addr = v; }

#endif /* Z52_MEM_H */

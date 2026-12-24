#ifndef Z52_FW_PLATFORM_BACKEND_H
#define Z52_FW_PLATFORM_BACKEND_H

#include <stddef.h>
#include <stdint.h>

#include "fw_api.h"
#include "z52_mmu_addrs.h"

/*
 * Layer 1 Platform Backend for Nikon Z5 II C1.20 (EXPEED 7 / AArch64 / TOPPERS-FMP).
 *
 * Encapsulates architecture, MMU alias, D-Cache, memory barrier, CPU/IRQ, timer,
 * and RTOS task primitives behind a thin target-replaceable interface shared with
 * future EXPEED 6 (ARMv7 32-bit + uITRON/TOPPERS) targets.
 */

#if (defined(__aarch64__) || defined(__arm__)) && !defined(__linux__) && !defined(__APPLE__) && !defined(_WIN32)
#define FW_BE_BARE_METAL 1
#else
#define FW_BE_BARE_METAL 0
#endif

typedef uint64_t z52_pa_t;
typedef uint64_t z52_irq_flags_t;

#define FW_DCACHE_LINE_BYTES      64u
#define FW_RTOS_ONLINE_CPUS       3u   /* Z5 II EXPEED 7 online cores: CPU0..CPU2 */
#define FW_RTOS_CPU_SLOTS         4u   /* MPIDR_EL1 & 3 array bound */
#define FW_RTOS_CPU_MAIN          0u   /* 0-based logical CPU0 -> TOPPERS prcid 1 */
#define FW_RTOS_CPU_WORKER        2u   /* 0-based logical CPU2 -> TOPPERS prcid 3 */
#define FW_RTOS_PRIO_BG_REALTIME  180u
#define FW_RTOS_PRIO_BG_NORMAL    180u
#define FW_RTOS_PRIO_BG_LOW       185u

/* ---- MMU Cacheable-DRAM Alias Translation ---- */

static inline z52_pa_t fw_be_to_pa(uintptr_t addr, size_t len) {
    if (len == 0u) return (z52_pa_t)0;
    uint64_t a = (uint64_t)addr;
    if ((a >> 34) == 3ULL) a -= FW_MMU_CACHE_ALIAS_OFFSET;
    uint64_t end = a + (uint64_t)len;
    if (end < a) return (z52_pa_t)0;
    if (a >= FW_MMU_IMG_PA_BASE && end <= FW_MMU_IMG_PA_LIMIT) return (z52_pa_t)a;
    if (a >= FW_MMU_SYS_PA_BASE && end <= FW_MMU_SYS_PA_LIMIT) return (z52_pa_t)a;
    return (z52_pa_t)0;
}

static inline uintptr_t fw_be_to_cacheable(uintptr_t addr, size_t len) {
    z52_pa_t pa = fw_be_to_pa(addr, len);
    return (pa != (z52_pa_t)0) ? (uintptr_t)(pa + FW_MMU_CACHE_ALIAS_OFFSET) : (uintptr_t)0;
}

/* ---- D-Cache Maintenance & Memory Barriers ---- */

static inline void fw_be_dsb_sy(void) {
#if defined(__aarch64__) || defined(__arm__)
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

static inline void fw_be_dcache_clean_nodsb(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
#if defined(__aarch64__)
    uintptr_t start = ((uintptr_t)addr) & ~(uintptr_t)(FW_DCACHE_LINE_BYTES - 1u);
    uintptr_t end   = (uintptr_t)addr + len;
    if (end < (uintptr_t)addr) return;
    for (uintptr_t p = start; p < end; p += FW_DCACHE_LINE_BYTES) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

static inline void fw_be_dcache_clean(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
    fw_be_dcache_clean_nodsb(addr, len);
    fw_be_dsb_sy();
}

static inline void fw_be_dcache_clean_inv_nodsb(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
#if defined(__aarch64__)
    uintptr_t start = ((uintptr_t)addr) & ~(uintptr_t)(FW_DCACHE_LINE_BYTES - 1u);
    uintptr_t end   = (uintptr_t)addr + len;
    if (end < (uintptr_t)addr) return;
    for (uintptr_t p = start; p < end; p += FW_DCACHE_LINE_BYTES) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

static inline void fw_be_dcache_clean_inv(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
    fw_be_dcache_clean_inv_nodsb(addr, len);
    fw_be_dsb_sy();
}

static inline void fw_be_dcache_inv_nodsb(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
#if defined(__aarch64__)
    uintptr_t raw_start = (uintptr_t)addr;
    uintptr_t raw_end   = raw_start + len;
    if (raw_end < raw_start) return;
    uintptr_t mask = ~(uintptr_t)(FW_DCACHE_LINE_BYTES - 1u);
    uintptr_t p = raw_start & mask;
    if (p < raw_start) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
        p += FW_DCACHE_LINE_BYTES;
    }
    uintptr_t full_end = raw_end & mask;
    while (p < full_end) {
        __asm__ volatile("dc ivac, %0" :: "r"(p) : "memory");
        p += FW_DCACHE_LINE_BYTES;
    }
    if (p < raw_end) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

static inline void fw_be_dcache_inv(const void *addr, size_t len) {
    if (!addr || len == 0u) return;
    fw_be_dcache_inv_nodsb(addr, len);
    fw_be_dsb_sy();
}

static inline void fw_be_wmb(void) {
#if defined(__aarch64__) || defined(__arm__)
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline void fw_be_mb(void) {
#if defined(__aarch64__) || defined(__arm__)
    __asm__ volatile("dmb ish" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
#endif
}

static inline void fw_be_rmb(void) {
#if defined(__aarch64__)
    __asm__ volatile("dmb ishld" ::: "memory");
#elif defined(__arm__)
    __asm__ volatile("dmb ish" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
#endif
}

/* ---- CPU / IRQ Critical Section / Monotonic Timer ---- */

static inline z52_irq_flags_t fw_be_irq_save(void) {
#if FW_BE_BARE_METAL && defined(__aarch64__)
    z52_irq_flags_t f = 0ULL;
    __asm__ volatile("mrs %0, daif\n\tmsr daifset, #0xf\n\tisb" : "=&r"(f) :: "memory");
    return f;
#else
    return (z52_irq_flags_t)0;
#endif
}

static inline void fw_be_irq_restore(z52_irq_flags_t flags) {
#if FW_BE_BARE_METAL && defined(__aarch64__)
    __asm__ volatile("msr daif, %0" :: "r"(flags) : "memory");
#else
    (void)flags;
#endif
}

static inline uint32_t fw_be_cpu_id(void) {
#if FW_BE_BARE_METAL && defined(__aarch64__)
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(v));
    return (uint32_t)(v & 3ULL);
#else
    return 0u;
#endif
}

static inline uint64_t fw_be_cntpct(void) {
#if FW_BE_BARE_METAL && defined(__aarch64__)
    uint64_t v = 0ULL;
    __asm__ volatile("isb\n\tmrs %0, cntpct_el0" : "=r"(v) :: "memory");
    return v;
#else
    return 0ULL;
#endif
}

static inline uint64_t fw_be_cntfrq(void) {
#if FW_BE_BARE_METAL && defined(__aarch64__)
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
    return v;
#else
    return 0ULL;
#endif
}

/* ---- TOPPERS-FMP RTOS Task Backend (0-based cpu_hint -> 1-based prcid) ---- */

static inline int fw_be_rtos_create_and_start(
    void (*entry)(uintptr_t ctx),
    uintptr_t ctx,
    void *stack,
    size_t stack_bytes,
    uint32_t prio,
    uint32_t cpu_hint,
    int pin_cpu,
    int32_t *out_id) {
    fw_rtos_task_attr_t attr;
    uint8_t *p = (uint8_t *)&attr;
    for (size_t i = 0u; i < sizeof(attr); i++) p[i] = 0u;
    uint32_t prcid = (cpu_hint < FW_RTOS_ONLINE_CPUS) ? (cpu_hint + 1u) : 1u;
    attr.attr        = 0u;
    attr.exinf       = (uint64_t)ctx;
    attr.entry       = (uint64_t)(uintptr_t)entry;
    attr.prio        = prio;
    attr.stack_bytes = (uint64_t)stack_bytes;
    attr.stack       = (uint64_t)(uintptr_t)stack;
    attr.processor   = prcid;
    attr.affinity    = pin_cpu ? (int32_t)(1u << (prcid - 1u)) : -1;
    int32_t tid = fw_cre_tsk(&attr);
    if (tid <= 0) return -1;
    if (fw_sta_tsk(tid, (uint64_t)ctx) != 0) return -2;
    if (out_id) *out_id = tid;
    return 0;
}

static inline void fw_be_rtos_sleep_ms(uint32_t ms) {
#if FW_BE_BARE_METAL
    (void)fw_dly_tsk(ms);
#else
    (void)ms;
#endif
}

static inline int fw_be_rtos_wait_signal_ms(uint32_t timeout_ms) {
#if FW_BE_BARE_METAL
    return (int)fw_tslp_tsk((int32_t)timeout_ms);
#else
    (void)timeout_ms;
    return 0;
#endif
}

static inline int fw_be_rtos_signal(int32_t task_id) {
#if FW_BE_BARE_METAL
    return (task_id > 0) ? (int)fw_wup_tsk(task_id) : -1;
#else
    (void)task_id;
    return 0;
#endif
}

#endif /* Z52_FW_PLATFORM_BACKEND_H */

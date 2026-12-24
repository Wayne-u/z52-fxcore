#ifndef Z52_RTOS_H
#define Z52_RTOS_H

#include <stddef.h>
#include <stdint.h>

#include "fw_platform_backend.h"
#include "z52_mem.h"

/*
 * Cross-Platform (EXPEED 6/7) RTOS Task, Timing, Lightweight Sync & IRQ Primitives
 * (Layer 2 pure header, ZERO writable globals, ZERO stock kernel sync objects).
 *
 * CRITICAL CONTEXT RULE:
 *   All sleep/signal/wait/mutex/sem/event primitives below are STRICTLY for RTOS
 *   task context. NEVER invoke z52_rtos_signal() (wup_tsk) or any blocking call
 *   from a real hardware ISR (VSYNC/DMA/IRQ exception handler).
 */

#ifdef Z52_RTOS_HOST_HOOKS
extern int  z52_rtos_host_create_and_start(
    void (*entry)(uintptr_t), uintptr_t ctx, void *stack, size_t stack_bytes,
    uint32_t prio, uint32_t cpu_hint, int pin_cpu, int32_t *out_id);
extern void z52_rtos_host_sleep_ms(uint32_t ms);
extern int  z52_rtos_host_wait_signal_ms(uint32_t timeout_ms);
extern int  z52_rtos_host_signal(int32_t task_id);
extern uint32_t z52_rtos_host_cpu_id(void);
extern z52_irq_flags_t z52_rtos_host_irq_save(void);
extern void z52_rtos_host_irq_restore(z52_irq_flags_t flags);
#endif

/* ---- CPU & IRQ Critical Sections ---- */

static inline uint32_t z52_rtos_cpu_id(void) {
#ifdef Z52_RTOS_HOST_HOOKS
    return z52_rtos_host_cpu_id();
#else
    return fw_be_cpu_id();
#endif
}

static inline uint32_t z52_rtos_online_cpus(void) {
    return FW_RTOS_ONLINE_CPUS;
}

static inline z52_irq_flags_t z52_rtos_irq_save(void) {
#ifdef Z52_RTOS_HOST_HOOKS
    return z52_rtos_host_irq_save();
#else
    return fw_be_irq_save();
#endif
}

static inline void z52_rtos_irq_restore(z52_irq_flags_t flags) {
#ifdef Z52_RTOS_HOST_HOOKS
    z52_rtos_host_irq_restore(flags);
#else
    fw_be_irq_restore(flags);
#endif
}

/* ---- Sleep, Wake & Timed Polling (Task Context Only) ---- */

static inline void z52_rtos_sleep_ms(uint32_t ms) {
#ifdef Z52_RTOS_HOST_HOOKS
    z52_rtos_host_sleep_ms(ms);
#else
    fw_be_rtos_sleep_ms(ms);
#endif
}

static inline void z52_rtos_yield(void) {
    z52_rtos_sleep_ms(1u);
}

static inline int z52_rtos_wait_signal_ms(uint32_t timeout_ms) {
#ifdef Z52_RTOS_HOST_HOOKS
    return z52_rtos_host_wait_signal_ms(timeout_ms);
#else
    return fw_be_rtos_wait_signal_ms(timeout_ms);
#endif
}

/* Wake a sleeping task (TASK CONTEXT ONLY — NEVER call from a hardware ISR). */
static inline int z52_rtos_signal(int32_t task_id) {
#ifdef Z52_RTOS_HOST_HOOKS
    return z52_rtos_host_signal(task_id);
#else
    return fw_be_rtos_signal(task_id);
#endif
}

#define Z52_RTOS_WAIT_UNTIL_US(cond, timeout_us, step_ms)                            \
    do {                                                                             \
        uint64_t _z52_wt0 = z52_mem_now_us();                                        \
        while (!(cond) && (z52_mem_now_us() - _z52_wt0) < (uint64_t)(timeout_us)) {  \
            z52_rtos_sleep_ms(step_ms);                                              \
        }                                                                            \
    } while (0)

/* ---- Idempotent 3-State Task Creation ---- */

#define Z52_RTOS_TASK_IDLE       0u
#define Z52_RTOS_TASK_STARTING   1u
#define Z52_RTOS_TASK_RUNNING    2u
#define Z52_RTOS_MIN_STACK_BYTES 1024u

typedef void (*z52_rtos_entry_t)(uintptr_t ctx);

typedef struct z52_rtos_task {
    int32_t  id;
    uint32_t state;
} z52_rtos_task_t;

typedef struct z52_rtos_task_cfg {
    z52_rtos_entry_t entry;
    uintptr_t        ctx;
    void            *stack;
    size_t           stack_bytes;
    uint32_t         prio;
    uint32_t         cpu_hint;
    int              pin_cpu;
} z52_rtos_task_cfg_t;

static inline int z52_rtos_task_is_running(const z52_rtos_task_t *t) {
    return (t && __atomic_load_n(&t->state, __ATOMIC_ACQUIRE) == Z52_RTOS_TASK_RUNNING) ? 1 : 0;
}

static inline int32_t z52_rtos_task_id(const z52_rtos_task_t *t) {
    if (!z52_rtos_task_is_running(t)) return 0;
    return __atomic_load_n(&t->id, __ATOMIC_ACQUIRE);
}

/* Returns 0 when running (newly spawned or already running), 1 if concurrent STARTING, <0 on error. */
static inline int z52_rtos_task_spawn_once(z52_rtos_task_t *t, const z52_rtos_task_cfg_t *cfg) {
    if (!t || !cfg || !cfg->entry || !cfg->stack) return -1;
    if ((((uintptr_t)cfg->stack) & 15u) != 0u || cfg->stack_bytes < Z52_RTOS_MIN_STACK_BYTES) {
        return -2;
    }
    uint32_t cur = __atomic_load_n(&t->state, __ATOMIC_ACQUIRE);
    if (cur == Z52_RTOS_TASK_RUNNING) return 0;
    if (cur == Z52_RTOS_TASK_STARTING) return 1;

    uint32_t exp = Z52_RTOS_TASK_IDLE;
    if (!__atomic_compare_exchange_n(&t->state, &exp, Z52_RTOS_TASK_STARTING, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return (exp == Z52_RTOS_TASK_RUNNING) ? 0 : 1;
    }

    int32_t tid = 0;
#ifdef Z52_RTOS_HOST_HOOKS
    int rc = z52_rtos_host_create_and_start(
        cfg->entry, cfg->ctx, cfg->stack, cfg->stack_bytes,
        cfg->prio, cfg->cpu_hint, cfg->pin_cpu, &tid);
#else
    int rc = fw_be_rtos_create_and_start(
        cfg->entry, cfg->ctx, cfg->stack, cfg->stack_bytes,
        cfg->prio, cfg->cpu_hint, cfg->pin_cpu, &tid);
#endif
    if (rc == 0 && tid > 0) {
        __atomic_store_n(&t->id, tid, __ATOMIC_RELEASE);
        __atomic_store_n(&t->state, Z52_RTOS_TASK_RUNNING, __ATOMIC_RELEASE);
        return 0;
    }
    __atomic_store_n(&t->id, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&t->state, Z52_RTOS_TASK_IDLE, __ATOMIC_RELEASE);
    return (rc < 0) ? rc : -3;
}

/* ---- Zero-Kernel-Object Lightweight Sync (Task Context Only) ---- */

typedef struct z52_rtos_trylock {
    uint32_t locked;
} z52_rtos_trylock_t;

static inline int z52_rtos_trylock_try_lock(z52_rtos_trylock_t *lk) {
    uint32_t exp = 0u;
    return __atomic_compare_exchange_n(&lk->locked, &exp, 1u, 0,
                                       __ATOMIC_ACQUIRE, __ATOMIC_RELAXED) ? 1 : 0;
}

static inline void z52_rtos_trylock_unlock(z52_rtos_trylock_t *lk) {
    __atomic_store_n(&lk->locked, 0u, __ATOMIC_RELEASE);
}

typedef struct z52_rtos_mutex {
    uint32_t locked;
} z52_rtos_mutex_t;

static inline int z52_rtos_mutex_try_lock(z52_rtos_mutex_t *m) {
    uint32_t exp = 0u;
    return __atomic_compare_exchange_n(&m->locked, &exp, 1u, 0,
                                       __ATOMIC_ACQUIRE, __ATOMIC_RELAXED) ? 1 : 0;
}

static inline int z52_rtos_mutex_lock_timeout_ms(z52_rtos_mutex_t *m, uint32_t timeout_ms) {
    if (z52_rtos_mutex_try_lock(m)) return 1;
    if (timeout_ms == 0u) return 0;
    uint64_t t0 = z52_mem_now_us();
    uint64_t limit_us = (uint64_t)timeout_ms * 1000ULL;
    for (uint32_t spins = 0u; ; spins++) {
        z52_rtos_sleep_ms(1u);
        if (z52_rtos_mutex_try_lock(m)) return 1;
        uint64_t dt = z52_mem_now_us() - t0;
        if (dt >= limit_us || (dt == 0ULL && spins + 1u >= timeout_ms)) return 0;
    }
}

static inline void z52_rtos_mutex_unlock(z52_rtos_mutex_t *m) {
    __atomic_store_n(&m->locked, 0u, __ATOMIC_RELEASE);
}

/* Single-consumer semaphore (TASK CONTEXT ONLY). */
typedef struct z52_rtos_sem {
    uint32_t count;
    int32_t  waiter_tid;
} z52_rtos_sem_t;

static inline void z52_rtos_sem_post(z52_rtos_sem_t *s) {
    __atomic_fetch_add(&s->count, 1u, __ATOMIC_SEQ_CST);
    int32_t w = __atomic_load_n(&s->waiter_tid, __ATOMIC_ACQUIRE);
    if (w > 0) (void)z52_rtos_signal(w);
}

static inline int z52_rtos_sem_try_wait(z52_rtos_sem_t *s) {
    uint32_t c = __atomic_load_n(&s->count, __ATOMIC_ACQUIRE);
    while (c > 0u) {
        if (__atomic_compare_exchange_n(&s->count, &c, c - 1u, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return 1;
        }
    }
    return 0;
}

static inline int z52_rtos_sem_wait_ms(z52_rtos_sem_t *s, int32_t self_tid, uint32_t timeout_ms) {
    if (z52_rtos_sem_try_wait(s)) return 1;
    if (timeout_ms == 0u) return 0;
    __atomic_store_n(&s->waiter_tid, self_tid, __ATOMIC_RELEASE);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    uint64_t t0 = z52_mem_now_us();
    uint64_t limit_us = (uint64_t)timeout_ms * 1000ULL;
    int got = 0;
    for (uint32_t it = 0u; ; it++) {
        if (z52_rtos_sem_try_wait(s)) { got = 1; break; }
        uint64_t dt = z52_mem_now_us() - t0;
        if (dt >= limit_us || (dt == 0ULL && it >= timeout_ms)) break;
        uint32_t rem_ms = (dt < limit_us) ? (uint32_t)((limit_us - dt + 999ULL) / 1000ULL) : 1u;
        if (rem_ms > 5u) rem_ms = 5u;
        if (self_tid > 0) (void)z52_rtos_wait_signal_ms(rem_ms);
        else z52_rtos_sleep_ms(1u);
    }
    __atomic_store_n(&s->waiter_tid, 0, __ATOMIC_RELEASE);
    return got;
}

/* Single-consumer 32-bit event flags (TASK CONTEXT ONLY). */
typedef struct z52_rtos_event {
    uint32_t bits;
    int32_t  waiter_tid;
} z52_rtos_event_t;

static inline void z52_rtos_event_set_bits(z52_rtos_event_t *e, uint32_t mask) {
    __atomic_fetch_or(&e->bits, mask, __ATOMIC_SEQ_CST);
    int32_t w = __atomic_load_n(&e->waiter_tid, __ATOMIC_ACQUIRE);
    if (w > 0) (void)z52_rtos_signal(w);
}

static inline uint32_t z52_rtos_event_try_take(z52_rtos_event_t *e, uint32_t mask) {
    uint32_t cur = __atomic_load_n(&e->bits, __ATOMIC_ACQUIRE);
    while ((cur & mask) != 0u) {
        uint32_t hit = cur & mask;
        if (__atomic_compare_exchange_n(&e->bits, &cur, cur & ~hit, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return hit;
        }
    }
    return 0u;
}

static inline uint32_t z52_rtos_event_wait_any_ms(
    z52_rtos_event_t *e, int32_t self_tid, uint32_t mask, uint32_t timeout_ms) {
    uint32_t hit = z52_rtos_event_try_take(e, mask);
    if (hit != 0u || timeout_ms == 0u) return hit;
    __atomic_store_n(&e->waiter_tid, self_tid, __ATOMIC_RELEASE);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    uint64_t t0 = z52_mem_now_us();
    uint64_t limit_us = (uint64_t)timeout_ms * 1000ULL;
    for (uint32_t it = 0u; ; it++) {
        hit = z52_rtos_event_try_take(e, mask);
        if (hit != 0u) break;
        uint64_t dt = z52_mem_now_us() - t0;
        if (dt >= limit_us || (dt == 0ULL && it >= timeout_ms)) break;
        uint32_t rem_ms = (dt < limit_us) ? (uint32_t)((limit_us - dt + 999ULL) / 1000ULL) : 1u;
        if (rem_ms > 5u) rem_ms = 5u;
        if (self_tid > 0) (void)z52_rtos_wait_signal_ms(rem_ms);
        else z52_rtos_sleep_ms(1u);
    }
    __atomic_store_n(&e->waiter_tid, 0, __ATOMIC_RELEASE);
    return hit;
}

#endif /* Z52_RTOS_H */

/*
 * Nikon Z5 II (C1.20) `--profile debug` Stock `rtos_printf` Real-Time Log Stream.
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm, ZERO floating-point/SIMD instructions).
 * Uses the 16 KiB `log` sub-region inside `z52_ptp_ram_layout_t`.
 *
 * Hook points (debug-only Slots 68 & 69; 0 indirect references in stock ROM):
 *   - Slot 68 (`0x40C053C0` -> `fw_rtos_log_emit`):
 *       x0 = tid, x1 = tag, x2 = const char *fmt, x3 = const z52_aapcs64_va_list_t *ap
 *   - Slot 69 (`0x40C0578C` -> `fw_rtos_log_alt`):
 *       x0 = const char *fmt, x1 = const z52_aapcs64_va_list_t *ap
 *
 * Zero-interference guarantees:
 *   - Copies the 32-byte AAPCS64 va_list by value onto the local stack; NEVER mutates
 *     the caller's va_list or stack frame.
 *   - Formats strictly with integer GPRs (never touches q0..q31 / v0..v31 / d0..d31).
 *   - Ring writes use a short DAIF-masked CAS spinlock with bounded retries (64 spins);
 *     on contention or full ring, drops safely and increments `dropped_bytes` instead of
 *     ever blocking or overflowing.
 */
#include <stddef.h>
#include <stdint.h>

#include "z52_ptp_internal.h"

#if defined(__aarch64__) && defined(__clang__)
#pragma clang attribute push (__attribute__((target("arch=armv8-a+nofp+nosimd"))), apply_to = function)
#endif

#define Z52_LOG_LINE_MAX      192u
#define Z52_LOG_LOCK_SPINS    64u

/* Standard AAPCS64 va_list layout (32 bytes) built by stock fw_rtos_printf (0x40C05710) */
typedef struct z52_aapcs64_va_list {
    uint64_t stack;     /* +0x00: next stack argument pointer */
    uint64_t gr_top;    /* +0x08: end of GP register save area */
    uint64_t vr_top;    /* +0x10: end of FP/SIMD register save area */
    int32_t  gr_offs;   /* +0x18: negative offset from gr_top to next GP arg */
    int32_t  vr_offs;   /* +0x1C: negative offset from vr_top to next FP arg */
} z52_aapcs64_va_list_t;

_Static_assert(sizeof(z52_aapcs64_va_list_t) == 32u, "AAPCS64 va_list must be 32 B");

static inline z52_ptp_log_ring_t *log_ring(void) {
    return ptp_log_ring();
}

static inline uint64_t log_irq_save(void) {
#ifdef Z52_PTP_HOST_TEST
    return 0ULL;
#else
    uint64_t daif = 0ULL;
    __asm__ volatile(
        "mrs %0, daif\n"
        "msr daifset, #0xf\n"
        : "=&r"(daif)
        :
        : "memory"
    );
    return daif;
#endif
}

static inline void log_irq_restore(uint64_t daif) {
#ifdef Z52_PTP_HOST_TEST
    (void)daif;
#else
    __asm__ volatile("msr daif, %0\n" :: "r"(daif) : "memory");
#endif
}

static int log_try_lock(z52_ptp_log_ring_t *r) {
    for (uint32_t i = 0u; i < Z52_LOG_LOCK_SPINS; i++) {
        uint32_t expected = 0u;
        if (__atomic_compare_exchange_n(
                &r->lock, &expected, 1u, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
            return 1;
        }
    }
    return 0;
}

static void log_unlock(z52_ptp_log_ring_t *r) {
    __atomic_store_n(&r->lock, 0u, __ATOMIC_RELEASE);
}

/* Safe pointer check for `%s` / `fmt` so a corrupt pointer cannot fault inside log hook */
static int log_ptr_plausible(uint64_t p) {
#ifdef Z52_PTP_HOST_TEST
    return (p != 0ULL);
#else
    /* Stock ROM .rodata or DRAM bounds from target fw_api.h */
    if (p >= FW_ROM_TEXT_BASE && p < FW_ROM_TEXT_LIMIT) return 1;
    if (p >= FW_DRAM_BASE && p < FW_DRAM_LIMIT) return 1;
    return 0;
#endif
}

/* Pull next 64-bit integer argument from a local copy of AAPCS64 va_list (zero FP regs) */
static uint64_t va_next_gp64(z52_aapcs64_va_list_t *ap) {
    int32_t offs = ap->gr_offs;
    if (offs < 0) {
        int32_t next_offs = offs + 8;
        ap->gr_offs = next_offs;
        if (next_offs <= 0) {
            uint64_t addr = (uint64_t)((int64_t)ap->gr_top + (int64_t)offs);
            if (log_ptr_plausible(addr)) {
                return *(const uint64_t *)(uintptr_t)addr;
            }
            return 0ULL;
        }
    }
    uint64_t stk = (ap->stack + 7ULL) & ~7ULL;
    ap->stack = stk + 8ULL;
    if (log_ptr_plausible(stk)) {
        return *(const uint64_t *)(uintptr_t)stk;
    }
    return 0ULL;
}

/* Skip a floating-point argument in AAPCS64 va_list without touching any FP/SIMD register */
static void va_skip_fp(z52_aapcs64_va_list_t *ap) {
    int32_t offs = ap->vr_offs;
    if (offs < 0) {
        int32_t next_offs = offs + 16;
        ap->vr_offs = next_offs;
        if (next_offs <= 0) {
            return;
        }
    }
    uint64_t stk = (ap->stack + 7ULL) & ~7ULL;
    ap->stack = stk + 8ULL;
}

typedef struct log_buf_out {
    char    *dst;
    uint32_t cap;
    uint32_t len;
} log_buf_out_t;

static void out_putc(log_buf_out_t *o, char c) {
    if (o->len < o->cap) {
        o->dst[o->len++] = c;
    }
}

static void out_puts(log_buf_out_t *o, const char *s, uint32_t max_len) {
    for (uint32_t i = 0u; i < max_len && s[i] != '\0'; i++) {
        out_putc(o, s[i]);
    }
}

static void out_uint(
    log_buf_out_t *o,
    uint64_t val,
    uint32_t base,
    int upper,
    uint32_t width,
    char pad_ch,
    int neg) {
    static const char k_lo[17] = "0123456789abcdef";
    static const char k_hi[17] = "0123456789ABCDEF";
    const char *digits = upper ? k_hi : k_lo;
    char tmp[24];
    uint32_t n = 0u;
    if (val == 0ULL) {
        tmp[n++] = '0';
    } else {
        while (val != 0ULL && n < sizeof(tmp)) {
            uint64_t q = val / (uint64_t)base;
            uint32_t r = (uint32_t)(val - q * (uint64_t)base);
            tmp[n++] = digits[r];
            val = q;
        }
    }
    uint32_t total = n + (neg ? 1u : 0u);
    if (neg && pad_ch == '0') {
        out_putc(o, '-');
    }
    while (total < width) {
        out_putc(o, pad_ch);
        total++;
    }
    if (neg && pad_ch != '0') {
        out_putc(o, '-');
    }
    while (n > 0u) {
        out_putc(o, tmp[--n]);
    }
}

typedef uint64_t (*log_next_gp64_fn)(void *ctx);
typedef void (*log_skip_fp_fn)(void *ctx);

static uint64_t aapcs64_next_gp64_cb(void *ctx) {
    return va_next_gp64((z52_aapcs64_va_list_t *)ctx);
}

static void aapcs64_skip_fp_cb(void *ctx) {
    va_skip_fp((z52_aapcs64_va_list_t *)ctx);
}

#ifdef Z52_PTP_HOST_TEST
typedef struct host_va_wrap {
    __builtin_va_list ap;
} host_va_wrap_t;

static uint64_t host_next_gp64_cb(void *ctx) {
    host_va_wrap_t *w = (host_va_wrap_t *)ctx;
    return __builtin_va_arg(w->ap, uint64_t);
}

static void host_skip_fp_cb(void *ctx) {
    host_va_wrap_t *w = (host_va_wrap_t *)ctx;
    (void)__builtin_va_arg(w->ap, double);
}
#endif

static uint32_t rtos_format_body(
    log_buf_out_t *o,
    uint32_t total_cap,
    const char *fmt,
    log_next_gp64_fn next_gp64,
    log_skip_fp_fn skip_fp,
    void *va_ctx) {
    for (uint32_t i = 0u; i < 256u && fmt[i] != '\0' && o->len < o->cap; i++) {
        char c = fmt[i];
        if (c != '%') {
            out_putc(o, c);
            continue;
        }
        i++;
        if (fmt[i] == '\0') break;
        if (fmt[i] == '%') {
            out_putc(o, '%');
            continue;
        }

        char pad_ch = ' ';
        if (fmt[i] == '-' || fmt[i] == '+' || fmt[i] == ' ' || fmt[i] == '#') {
            i++;
        }
        if (fmt[i] == '0') {
            pad_ch = '0';
            i++;
        }
        uint32_t width = 0u;
        while (fmt[i] >= '0' && fmt[i] <= '9') {
            width = width * 10u + (uint32_t)(fmt[i] - '0');
            if (width > 32u) width = 32u;
            i++;
        }
        if (fmt[i] == '.') {
            i++;
            while (fmt[i] >= '0' && fmt[i] <= '9') {
                i++;
            }
        }
        int is_long = 0;
        if (fmt[i] == 'l') {
            is_long = 1;
            i++;
            if (fmt[i] == 'l') i++;
        } else if (fmt[i] == 'z' || fmt[i] == 't') {
            is_long = 1;
            i++;
        } else if (fmt[i] == 'h') {
            i++;
            if (fmt[i] == 'h') i++;
        }

        char spec = fmt[i];
        if (spec == '\0') break;

        if (spec == 's') {
            uint64_t p = next_gp64(va_ctx);
            if (log_ptr_plausible(p)) {
                out_puts(o, (const char *)(uintptr_t)p, 96u);
            } else {
                out_puts(o, "(null)", 6u);
            }
        } else if (spec == 'c') {
            uint64_t v = next_gp64(va_ctx);
            char ch = (char)(v & 0x7Fu);
            out_putc(o, (ch >= 32 || ch == '\n' || ch == '\t') ? ch : '?');
        } else if (spec == 'd' || spec == 'i') {
            uint64_t raw = next_gp64(va_ctx);
            int64_t sv = is_long ? (int64_t)raw : (int64_t)(int32_t)raw;
            int neg = (sv < 0);
            uint64_t uv = neg ? (uint64_t)(-(sv + 1)) + 1ULL : (uint64_t)sv;
            out_uint(o, uv, 10u, 0, width, pad_ch, neg);
        } else if (spec == 'u') {
            uint64_t raw = next_gp64(va_ctx);
            uint64_t uv = is_long ? raw : (uint64_t)(uint32_t)raw;
            out_uint(o, uv, 10u, 0, width, pad_ch, 0);
        } else if (spec == 'x' || spec == 'X') {
            uint64_t raw = next_gp64(va_ctx);
            uint64_t uv = is_long ? raw : (uint64_t)(uint32_t)raw;
            out_uint(o, uv, 16u, (spec == 'X'), width, pad_ch, 0);
        } else if (spec == 'p') {
            uint64_t raw = next_gp64(va_ctx);
            out_putc(o, '0');
            out_putc(o, 'x');
            out_uint(o, raw, 16u, 0, width, pad_ch, 0);
        } else if (spec == 'f' || spec == 'F' || spec == 'e' || spec == 'E' || spec == 'g' || spec == 'G') {
            skip_fp(va_ctx);
            out_puts(o, "<f>", 3u);
        } else {
            out_putc(o, '%');
            out_putc(o, spec);
        }
    }

    /* Ensure every captured log entry terminates cleanly with '\n' */
    if (o->len == 0u || o->dst[o->len - 1u] != '\n') {
        if (o->len < total_cap) {
            o->dst[o->len++] = '\n';
        } else if (total_cap > 0u) {
            o->dst[total_cap - 1u] = '\n';
        }
    }
    return o->len;
}

/* Pure-GPR formatter over a local copy of AAPCS64 va_list (never mutates caller's va_list) */
uint32_t z52_ptp_rtos_format_va(
    char *dst,
    uint32_t cap,
    uint32_t tid,
    uint32_t tag,
    const char *fmt,
    const void *va_list_ptr) {
    if (!dst || cap == 0u || !fmt || !log_ptr_plausible((uint64_t)(uintptr_t)fmt)) {
        return 0u;
    }

    z52_aapcs64_va_list_t ap;
    if (va_list_ptr && log_ptr_plausible((uint64_t)(uintptr_t)va_list_ptr)) {
        const uint8_t *src = (const uint8_t *)va_list_ptr;
        uint8_t *dp = (uint8_t *)&ap;
        for (uint32_t i = 0u; i < sizeof(ap); i++) {
            dp[i] = src[i];
        }
    } else {
        ap.stack = 0ULL;
        ap.gr_top = 0ULL;
        ap.vr_top = 0ULL;
        ap.gr_offs = 0;
        ap.vr_offs = 0;
    }

    log_buf_out_t o = { .dst = dst, .cap = (cap > 1u ? cap - 1u : 0u), .len = 0u };

    /* Prefix with "[t<tid> <tag>] " */
    out_putc(&o, '[');
    out_putc(&o, 't');
    out_uint(&o, tid, 10u, 0, 0u, ' ', 0);
    if (tag != 0u) {
        out_putc(&o, ' ');
        out_uint(&o, tag, 16u, 0, 0u, '0', 0);
    }
    out_putc(&o, ']');
    out_putc(&o, ' ');

    return rtos_format_body(&o, cap, fmt, aapcs64_next_gp64_cb, aapcs64_skip_fp_cb, &ap);
}

void z52_ptp_rtos_log_write(const uint8_t *data, uint32_t len) {
    if (!data || len == 0u) return;
    z52_ptp_log_ring_t *r = log_ring();
    if (r->magic != Z52_PTP_LOG_MAGIC || r->cap == 0u || r->cap > Z52_PTP_LOG_RING_CAP) {
        return;
    }

    uint64_t daif = log_irq_save();
    if (!log_try_lock(r)) {
        log_irq_restore(daif);
        __atomic_fetch_add(&r->dropped_bytes, (uint64_t)len, __ATOMIC_RELAXED);
        return;
    }

    uint32_t cap = r->cap;
    uint32_t to_copy = len;
    const uint8_t *src = data;
    if (to_copy > cap) {
        uint32_t skip = to_copy - cap;
        __atomic_fetch_add(&r->dropped_bytes, (uint64_t)skip, __ATOMIC_RELAXED);
        src += skip;
        to_copy = cap;
    }

    uint64_t wseq = r->write_seq;
    for (uint32_t i = 0u; i < to_copy; i++) {
        r->buf[(uint32_t)((wseq + (uint64_t)i) % (uint64_t)cap)] = src[i];
    }
    wseq += (uint64_t)to_copy;
    r->write_seq = wseq;
    if (wseq > r->oldest_seq + (uint64_t)cap) {
        uint64_t new_oldest = wseq - (uint64_t)cap;
        __atomic_fetch_add(&r->dropped_bytes, new_oldest - r->oldest_seq, __ATOMIC_RELAXED);
        r->oldest_seq = new_oldest;
    }
    r->entry_count++;

    log_unlock(r);
    log_irq_restore(daif);
}

void z52_ptp_rtos_log_init(void) {
    z52_ptp_log_ring_t *r = log_ring();
    uint8_t *p = (uint8_t *)r;
    for (uint32_t i = 0u; i < (uint32_t)sizeof(*r); i++) {
        p[i] = 0u;
    }
    r->cap = Z52_PTP_LOG_RING_CAP;
    __atomic_store_n(&r->magic, Z52_PTP_LOG_MAGIC, __ATOMIC_RELEASE);
}

uint32_t z52_ptp_rtos_log_read(
    uint64_t from_seq,
    uint32_t max_bytes,
    uint8_t *dst,
    uint64_t *out_next_seq,
    uint64_t *out_total_written,
    uint64_t *out_dropped_bytes,
    uint32_t *out_entry_count) {
    z52_ptp_log_ring_t *r = log_ring();
    if (r->magic != Z52_PTP_LOG_MAGIC || r->cap == 0u || r->cap > Z52_PTP_LOG_RING_CAP) {
        *out_next_seq = from_seq;
        *out_total_written = 0ULL;
        *out_dropped_bytes = 0ULL;
        *out_entry_count = 0u;
        return 0u;
    }

    uint64_t daif = log_irq_save();
    if (!log_try_lock(r)) {
        log_irq_restore(daif);
        *out_next_seq = from_seq;
        *out_total_written = r->write_seq;
        *out_dropped_bytes = r->dropped_bytes;
        *out_entry_count = r->entry_count;
        return 0u;
    }

    uint32_t cap = r->cap;
    uint64_t wseq = r->write_seq;
    uint64_t oseq = r->oldest_seq;
    uint64_t cursor = from_seq;
    if (cursor < oseq) {
        cursor = oseq;
    }
    if (cursor > wseq) {
        cursor = wseq;
    }

    uint64_t avail = wseq - cursor;
    uint32_t n = (avail > (uint64_t)max_bytes) ? max_bytes : (uint32_t)avail;
    if (dst && n > 0u) {
        for (uint32_t i = 0u; i < n; i++) {
            dst[i] = r->buf[(uint32_t)((cursor + (uint64_t)i) % (uint64_t)cap)];
        }
    }

    *out_next_seq = cursor + (uint64_t)n;
    *out_total_written = wseq;
    *out_dropped_bytes = r->dropped_bytes;
    *out_entry_count = r->entry_count;

    log_unlock(r);
    log_irq_restore(daif);
    return n;
}

/* ---- Debug-Only Hook Entry Points (Slots 68 & 69) & Z52_DBG_PRINTF Bridge ---- */

/* Feature-side debug printf bridged from runtime/services/z52_dbg_log.h (`Z52_DBG_PRINTF`) */
void z52_dbg_printf(const char *fmt, ...) {
    if (!fmt || !log_ptr_plausible((uint64_t)(uintptr_t)fmt)) {
        return;
    }
    z52_ptp_log_ring_t *r = log_ring();
    if (r->magic != Z52_PTP_LOG_MAGIC || r->cap == 0u || r->cap > Z52_PTP_LOG_RING_CAP) {
        return;
    }
    char line[Z52_LOG_LINE_MAX];
    log_buf_out_t o = { .dst = line, .cap = (uint32_t)sizeof(line) - 1u, .len = 0u };
    out_puts(&o, "[FX] ", 5u);

#ifdef Z52_PTP_HOST_TEST
    host_va_wrap_t wrap;
    __builtin_va_start(wrap.ap, fmt);
    uint32_t len = rtos_format_body(&o, (uint32_t)sizeof(line), fmt, host_next_gp64_cb, host_skip_fp_cb, &wrap);
    __builtin_va_end(wrap.ap);
#else
#if defined(__aarch64__)
    _Static_assert(sizeof(__builtin_va_list) == sizeof(z52_aapcs64_va_list_t),
                   "AArch64 __builtin_va_list must match z52_aapcs64_va_list_t (32 B)");
#endif
    __builtin_va_list raw_ap;
    __builtin_va_start(raw_ap, fmt);
    z52_aapcs64_va_list_t ap_copy;
    const uint8_t *src = (const uint8_t *)&raw_ap;
    uint8_t *dp = (uint8_t *)&ap_copy;
    for (uint32_t i = 0u; i < (uint32_t)sizeof(ap_copy); i++) {
        dp[i] = src[i];
    }
    __builtin_va_end(raw_ap);
    uint32_t len = rtos_format_body(&o, (uint32_t)sizeof(line), fmt, aapcs64_next_gp64_cb, aapcs64_skip_fp_cb, &ap_copy);
#endif
    if (len > 0u) {
        z52_ptp_rtos_log_write((const uint8_t *)line, len);
    }
}

/* Slot 68: 0x40C053C0 -> fw_rtos_log_emit(x0=tid, x1=tag, x2=fmt, x3=va_list_ptr) */
void z52_ptp_rtos_log_before(uint64_t *regs) {
    z52_ptp_vbar_ensure_local();
    char line[Z52_LOG_LINE_MAX];
    uint32_t tid = (uint32_t)regs[0];
    uint32_t tag = (uint32_t)regs[1];
    const char *fmt = (const char *)(uintptr_t)regs[2];
    const void *ap = (const void *)(uintptr_t)regs[3];
    uint32_t len = z52_ptp_rtos_format_va(line, sizeof(line), tid, tag, fmt, ap);
    if (len > 0u) {
        z52_ptp_rtos_log_write((const uint8_t *)line, len);
    }
}

/* Slot 69: 0x40C06D54 -> fw_rtos_log_ts(x0 = &sp_40c06cfc[8]) inside stock 82-module sink 0x40C06CFC */
void z52_ptp_rtos_mod_log_after(uint64_t *regs) {
    z52_ptp_vbar_ensure_local();
    uint64_t ts_ptr = regs[0];
    if (!log_ptr_plausible(ts_ptr) || (ts_ptr & 7ULL) != 0ULL) {
        return;
    }
    uint64_t ts_us = *(const uint64_t *)(uintptr_t)ts_ptr;
    uint64_t caller_va = *(const uint64_t *)(uintptr_t)(ts_ptr + 0x40ULL);

    char line[64];
    log_buf_out_t o = { .dst = line, .cap = (uint32_t)sizeof(line) - 1u, .len = 0u };
    out_puts(&o, "[mod ts=", 8u);
    out_uint(&o, ts_us, 10u, 0, 0u, ' ', 0);
    out_puts(&o, " from=0x", 8u);
    out_uint(&o, caller_va, 16u, 0, 8u, '0', 0);
    out_putc(&o, ']');
    out_putc(&o, '\n');
    z52_ptp_rtos_log_write((const uint8_t *)line, o.len);
}

#if defined(__aarch64__) && defined(__clang__)
#pragma clang attribute pop
#endif

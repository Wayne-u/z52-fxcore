#ifndef Z52_IMB_H
#define Z52_IMB_H

#include <stddef.h>
#include <stdint.h>

#include "fw_api.h"
#include "fw_platform_backend.h"
#include "z52_cam_state.h"
#include "z52_mem.h"

/*
 * Layer 2 (runtime/drivers/): Pure-header IMB DRAM pool borrow/release wrapper.
 *
 * Explicitly separates hardware DMA physical address (.pa) from Write-Back
 * cacheable CPU pointer (.va) with zero hardcoded 64-bit address parameters
 * in public signatures. Always release on close or IMB layout preemption.
 */

typedef struct z52_imb_buf {
    void    *desc;   /* Opaque firmware IMB descriptor (NULL when unowned) */
    z52_pa_t pa;     /* Hardware DMA physical address (0 when unowned) */
    uint8_t *va;     /* Write-Back cacheable CPU pointer (NULL when unowned) */
    uint32_t bytes;  /* Usable capacity in bytes (0 when unowned) */
} z52_imb_buf_t;

/* Return 1 iff camera is in normal Photo mode (non-HSFC+) and IMB `pid` is active. */
static inline int z52_imb_photo_pool_ready(uint32_t pid) {
    if (!z52_cam_is_photo_mode() || z52_cam_is_hsfc_active()) {
        return 0;
    }
    return fw_imb_pid_active(pid) ? 1 : 0;
}

/* Query free units/bytes reported by firmware IMB pool `pid`. */
static inline uint32_t z52_imb_pool_free(uint32_t pid) {
    return fw_imb_pool_free_query(pid, 0u);
}

/* Borrow `bytes` from active photo-mode IMB pool `pid` under 4-byte `tag`.
 * Returns 0 on success (populating *out with valid .desc/.pa/.va/.bytes), <0 on failure. */
static inline int z52_imb_borrow(
    z52_imb_buf_t *out, uint32_t tag, uint32_t pid, uint32_t bytes) {
    if (!out || bytes == 0u) {
        return -1;
    }
    out->desc  = (void *)0;
    out->pa    = (z52_pa_t)0;
    out->va    = (uint8_t *)0;
    out->bytes = 0u;

    if (!z52_imb_photo_pool_ready(pid)) {
        return -2;
    }
    void *d = fw_imb_alloc(tag, pid, bytes);
    if (!d) {
        return -3;
    }
    const uint64_t *rec = *(const uint64_t *const *)((const uint8_t *)d + 8u);
    if (!rec || rec[0] == 0ULL || (uint32_t)rec[1] < bytes) {
        fw_imb_free(d);
        return -4;
    }

    z52_pa_t pa = (z52_pa_t)rec[0];
    uint32_t actual = (uint32_t)rec[1];
    uintptr_t wb = z52_mem_to_cacheable((uintptr_t)pa, (size_t)bytes);
    out->desc  = d;
    out->pa    = pa;
    out->va    = (uint8_t *)(wb ? wb : (uintptr_t)pa);
    out->bytes = actual;
    return 0;
}

/* Idempotent, thread-safe, NULL-safe release of a borrowed IMB buffer (zeroes *buf). */
static inline void z52_imb_release(z52_imb_buf_t *buf) {
    if (!buf) {
        return;
    }
    void *d = __atomic_exchange_n(&buf->desc, (void *)0, __ATOMIC_ACQ_REL);
    buf->pa    = (z52_pa_t)0;
    buf->va    = (uint8_t *)0;
    buf->bytes = 0u;
    if (d) {
        fw_imb_free(d);
    }
}

#endif /* Z52_IMB_H */

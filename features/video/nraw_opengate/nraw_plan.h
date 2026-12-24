#ifndef Z52_NRAW_PLAN_H
#define Z52_NRAW_PLAN_H

#include <stdint.h>

/* The chooser itself requires a readable movie context through +0x38f.
 * Used only by the active patch. */
static inline uint32_t og_6k_plan(uint64_t ctx) {
    volatile const uint32_t *p = (volatile const uint32_t *)(uintptr_t)ctx;
    if (p[0] != 1u || p[1] || p[2] != 2u || p[0x38C/4] != 6u ||
        p[0x37C/4] != 6u) return 0u;
    uint32_t rate = p[0x380/4];
    if (rate < 6u || rate > 8u) return 0u;
    return p[0x368/4] || (p[3] & 255u) ? 9u : 6u;
}

#endif

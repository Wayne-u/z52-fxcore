#include "z52_lut_io.h"
#include "z52_ram.h"

_Static_assert(Z52_LUT_SCRATCH_LOCK_VA == Z52_STATE_RAM_VA + offsetof(z52_core_ram_t, lut_scratch_lock),
               "Z52_LUT_SCRATCH_LOCK_VA must match z52_core_ram_t.lut_scratch_lock");

/* Pure-RO module: zero writable .data/.bss sections.
 * Managed 16-slot .ZVL/.ZPL I/O now lives in runtime/z52_cube_fit.c;
 * this unit provides the shared IEEE 802.3 CRC32 helper. */

uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

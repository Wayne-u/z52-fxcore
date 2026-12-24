#ifndef Z52_CRC32_H
#define Z52_CRC32_H

#include <stddef.h>
#include <stdint.h>

/*
 * Layer 2 (runtime/services/): Pure-RO Streaming IEEE 802.3 CRC32 Service.
 *
 * Uses the hardware-verified 64-byte .rodata 4-bit nibble lookup table
 * (polynomial 0xEDB88320, matches Python zlib.crc32). Zero writable state.
 *
 * Streaming usage:
 *   uint32_t st = Z52_CRC32_INIT;
 *   st = z52_crc32_update(st, chunk0, len0);
 *   st = z52_crc32_update(st, chunk1, len1);
 *   uint32_t crc = z52_crc32_final(st);
 *
 * One-shot usage:
 *   uint32_t crc = z52_crc32(buf, len);
 */

#define Z52_CRC32_INIT 0xFFFFFFFFu

/* Update running pre-inverted CRC32 state over `len` bytes. */
uint32_t z52_crc32_update(uint32_t crc_state, const void *buf, size_t len);

/* Finalize running CRC32 state into standard IEEE 802.3 CRC32. */
static inline uint32_t z52_crc32_final(uint32_t crc_state) {
    return ~crc_state;
}

/* Compute one-shot IEEE 802.3 CRC32 over `len` bytes. */
uint32_t z52_crc32(const void *buf, size_t len);

#endif /* Z52_CRC32_H */

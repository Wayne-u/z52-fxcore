#include "z52_crc32.h"

/* Pure-RO 4-bit nibble IEEE 802.3 CRC32 table (64 B .rodata; zero writable state) */
static const uint32_t k_z52_crc32_nib[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu,
    0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu,
    0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu,
};

uint32_t z52_crc32_update(uint32_t crc_state, const void *buf, size_t len) {
    if (!buf || len == 0u) {
        return crc_state;
    }
    const uint8_t *p = (const uint8_t *)buf;
    uint32_t crc = crc_state;
    for (size_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)p[i];
        crc = (crc >> 4u) ^ k_z52_crc32_nib[crc & 0xFu];
        crc = (crc >> 4u) ^ k_z52_crc32_nib[crc & 0xFu];
    }
    return crc;
}

uint32_t z52_crc32(const void *buf, size_t len) {
    return z52_crc32_final(z52_crc32_update(Z52_CRC32_INIT, buf, len));
}

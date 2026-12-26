#ifndef Z52_PERSIST_H
#define Z52_PERSIST_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Shared SNOR persistence service using the upper 24 bits of Nikon
 * 1-byte-in-4-byte settings items in Group 0x0F:
 *   - Word 1: item 0x0F0B at FW_PERSIST_WORD_VA  (0x0A03EA2374)
 *   - Word 2: item 0x0F20 at FW_PERSIST_WORD2_VA (0x0A03EA23C8)
 *   - Word 3: item 0x0F2C at FW_PERSIST_WORD3_VA (0x0A03EA23F8)
 *   - Word 4: item 0x0F4B at FW_PERSIST_WORD4_VA (0x0A03EA2584)
 *
 * Every host item must be a u8 property (descriptor type 0, read with ldrb).
 * u32 items read all 32 bits, so a payload changes the stock setting value.
 *
 * Common 32-bit word layout (all words):
 *   bits  0.. 7 : Nikon stock setting byte (NEVER modified)
 *   bits  8..23 : 16-bit patch payload:
 *                   bits 13..15 = magic 0xA000 (101b)
 *                   bits  0..12 = 13-bit feature payload
 *   bits 24..31 : CRC-8 (poly 0x07) over the 16-bit payload
 *
 * Word 1 (0x0F0B) 13-bit payload allocation:
 *   bits  0.. 1 : False color mode     (Z52_PERSIST_FC_*)
 *   bits  2.. 5 : Reserved (4 bits free)
 *   bits  6.. 7 : N-RAW bitrate tier   (Z52_PERSIST_NRAW_TIER_*)
 *   bits  8.. 9 : Multi-Log mode       (Z52_PERSIST_LOG_*)
 *   bits 10..11 : N-RAW OpenGate mode  (Z52_PERSIST_OPENGATE_*)
 *   bit  12     : Reserved (1 bit free)
 *
 * Word 2 (0x0F20) 13-bit payload allocation:
 *   bit   0     : Live Photo audio_off       (0=ON default, 1=OFF)
 *   bit   1     : Live Photo shutter_mute_off(0=ON default, 1=OFF)
 *   bit   2     : Reserved (PR #3: h265_opengate.mode)
 *   bits  3.. 4 : Reserved (PR #3: pcnnp_af.mode)
 *   bits  5.. 7 : Free (3 bits)
 *   bits  8..12 : N-RAW restore (format, rate index, valid)
 *
 * Word 3 (0x0F2C) 13-bit payload allocation:
 *   bits  0.. 2 : Photo Mist filter    (0=OFF, 1..3=White 1/4..1, 4..6=Black 1/4..1)
 *   bits  3.. 5 : Photo Film grain     (0=OFF, 1..3=Fuji400 L/M/H, 4..6=HP5 L/M/H)
 *   bits  6.. 7 : Photo LUT strength   (0=100% default, 1=25%, 2=50%, 3=75%)
 *   bits  8..12 : Shutter sound        (0=unset, n=mode n-1: 0=Stock, 1..3=Builtin, 4..16=WAV)
 *
 * Word 4 (0x0F4B) 13-bit payload allocation:
 *   bits  0.. 4 : Photo LUT slot       (0=OFF, 1..16)
 *   bits  5.. 9 : Video Log LUT slot   (0=OFF, 1=Rec.709, 2..16)
 *   bits 10..12 : Live Photo mode      (0=OFF, 1=Apple, 2=Android, 3=Both)
 */

#define Z52_PERSIST_MAGIC_MASK  0xE000u
#define Z52_PERSIST_MAGIC_VAL   0xA000u

/* Word 1 (0x0F0B) field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
#define Z52_PERSIST_FC_SHIFT        0u
#define Z52_PERSIST_FC_MASK         0x3u
#define Z52_PERSIST_NRAW_TIER_SHIFT 6u
#define Z52_PERSIST_NRAW_TIER_MASK  0x3u
#define Z52_PERSIST_LOG_SHIFT       8u
#define Z52_PERSIST_LOG_MASK        0x3u
#define Z52_PERSIST_OPENGATE_SHIFT  10u
#define Z52_PERSIST_OPENGATE_MASK   0x3u

/* Word 2 (0x0F20) field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
#define Z52_PERSIST2_NRAW_SHIFT      8u
#define Z52_PERSIST2_NRAW_MASK       0x1Fu

/* Word 3 (0x0F2C) field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
#define Z52_PERSIST3_MIST_SHIFT      0u
#define Z52_PERSIST3_MIST_MASK       0x7u
#define Z52_PERSIST3_GRAIN_SHIFT     3u
#define Z52_PERSIST3_GRAIN_MASK      0x7u
#define Z52_PERSIST3_LUT_STR_SHIFT   6u
#define Z52_PERSIST3_LUT_STR_MASK    0x3u
#define Z52_PERSIST3_SHUTTER_SHIFT   8u
#define Z52_PERSIST3_SHUTTER_MASK    0x1Fu  /* stored as mode + 1; 0 = never saved */

/* Word 4 (0x0F4B) field slices (16-slot Photo & Video LUT) */
#define Z52_PERSIST4_PHOTO_LUT_SHIFT 0u
#define Z52_PERSIST4_PHOTO_LUT_MASK  0x1Fu  /* 0=OFF, 1..16=Slot 1..16 */
#define Z52_PERSIST4_LOG_LUT_SHIFT   5u
#define Z52_PERSIST4_LOG_LUT_MASK    0x1Fu  /* 0=OFF, 1=Rec.709, 2..16=Slot 2..16 */

/* Shared CRC-8 and word encode/decode helpers (inline so Word 2 needs no loader reflash) */
static inline uint32_t z52_persist_crc8_16(uint32_t payload) {
    uint32_t crc = 0u;
    for (uint32_t i = 0u; i < 2u; i++) {
        crc ^= (payload >> (i * 8u)) & 0xFFu;
        for (uint32_t b = 0u; b < 8u; b++) {
            crc = ((crc << 1u) ^ ((crc & 0x80u) ? 0x07u : 0u)) & 0xFFu;
        }
    }
    return crc;
}

static inline int z52_persist_decode_word(uint32_t word, uint16_t *out_payload) {
    if ((word >> 8u) == 0u) {
        return 0; /* Factory empty */
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & Z52_PERSIST_MAGIC_MASK) != Z52_PERSIST_MAGIC_VAL) {
        return 0;
    }
    if (z52_persist_crc8_16(payload) != chk) {
        return 0;
    }
    if (out_payload) {
        *out_payload = (uint16_t)payload;
    }
    return 1;
}

static inline uint32_t z52_persist_encode_word(uint32_t old_word, uint16_t payload) {
    uint32_t p   = ((uint32_t)payload & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL;
    uint32_t chk = z52_persist_crc8_16(p);
    return (old_word & 0xFFu) | (p << 8u) | (chk << 24u);
}

/* ---- Word 1 (0x0F0B) API (resident in z52_persist.c) ---- */

/* Returns 1 if a valid Z52 persisted payload is present and writes it to *out_payload. */
int      z52_persist_read_raw(uint16_t *out_payload);

/* Read a bit-field from persisted payload, returning default_val if factory-empty/invalid. */
uint32_t z52_persist_get_field(uint32_t shift, uint32_t mask, uint32_t default_val);

/* Atomically update a bit-field (preserving stock bits 0..7 and all other fields) and flush to SNOR. */
void     z52_persist_set_field(uint32_t shift, uint32_t mask, uint32_t val);

/* Patch-side bounded update for menu callbacks. A strong CAS may retry
 * STXR indefinitely inside one attempt. Weak CAS lets the caller fall
 * back to RAM-only settings when the exclusive store cannot complete. */
static inline int z52_persist_try_flush_field(
    uint32_t shift, uint32_t mask, uint32_t val, int other_dirty) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    uint32_t old = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (unsigned tries = 0; tries < 8; ++tries) {
        uint16_t payload = Z52_PERSIST_MAGIC_VAL;
        z52_persist_decode_word(old, &payload);
        payload = (uint16_t)((payload & ~(mask << shift)) | ((val & mask) << shift));
        payload = (uint16_t)((payload & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL);
        uint32_t next = z52_persist_encode_word(old, payload);
        if (next == old && !other_dirty) return 1;
        if (next == old || __atomic_compare_exchange_n(slot, &old, next, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            (void)z52_persist_read_raw((uint16_t *)0);
            z52_core_ram()->persist.save_count++;
            fw_save_settings();
            return 1;
        }
    }
    return 0;
}

static inline int z52_persist_try_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    return z52_persist_try_flush_field(shift, mask, val, 0);
}

/* Word classification states (distinguish factory-empty, valid, and corrupt CRC/magic) */
#define Z52_PERSIST_WORD_CORRUPT (-1)
#define Z52_PERSIST_WORD_EMPTY    0
#define Z52_PERSIST_WORD_VALID    1

/* Classify a persisted SNOR word without altering stock low byte semantics. */
static inline int z52_persist_classify_word(uint32_t word, uint16_t *out_payload) {
    if ((word >> 8u) == 0u) {
        return Z52_PERSIST_WORD_EMPTY;
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & Z52_PERSIST_MAGIC_MASK) != Z52_PERSIST_MAGIC_VAL ||
        z52_persist_crc8_16(payload) != chk) {
        return Z52_PERSIST_WORD_CORRUPT;
    }
    if (out_payload) {
        *out_payload = (uint16_t)payload;
    }
    return Z52_PERSIST_WORD_VALID;
}

/* Return the existing valid Word 2 payload, or a fresh magic-only base payload. */
static inline uint16_t z52_persist2_seed_payload(uint32_t word2) {
    uint16_t payload2 = Z52_PERSIST_MAGIC_VAL;
    if (z52_persist_classify_word(word2, &payload2) == Z52_PERSIST_WORD_VALID) {
        return payload2;
    }
    return Z52_PERSIST_MAGIC_VAL;
}

/* Compute an updated Word 2 preserving stock low 8 bits, other fields, magic, and CRC-8. */
static inline uint32_t z52_persist2_update_word(
    uint32_t old_word2, uint32_t shift, uint32_t mask, uint32_t val) {
    uint16_t base_payload = z52_persist2_seed_payload(old_word2);
    uint32_t updated = ((uint32_t)base_payload & ~(mask << shift)) | ((val & mask) << shift);
    uint16_t final_payload = (uint16_t)((updated & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL);
    return z52_persist_encode_word(old_word2, final_payload);
}

/* ---- Generic inline word helpers (work in both static builds and WL.PATCH without reflash) ---- */

static inline int z52_persist_word_read_raw(uint64_t va, uint16_t *out_payload) {
    uint32_t word = *(volatile const uint32_t *)(uintptr_t)va;
    return z52_persist_decode_word(word, out_payload);
}

static inline uint32_t z52_persist_word_get_field(
    uint64_t va, uint32_t shift, uint32_t mask, uint32_t default_val) {
    uint16_t payload = 0u;
    if (!z52_persist_word_read_raw(va, &payload)) {
        return default_val;
    }
    return ((uint32_t)payload >> shift) & mask;
}

/* Update one field in RAM only. Returns 1 if the word changed. */
static inline int z52_persist_word_update_field(
    uint64_t va, uint32_t shift, uint32_t mask, uint32_t val) {
    uint32_t *slot = (uint32_t *)(uintptr_t)va;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);

    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = z52_persist2_update_word(old_w, shift, mask, val);
        if (new_w == old_w) {
            return 0;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            return 1;
        }
    }
    return 0;
}

static inline void z52_persist_word_set_field(
    uint64_t va, uint32_t shift, uint32_t mask, uint32_t val) {
    (void)z52_persist_word_update_field(va, shift, mask, val);
    z52_core_ram()->persist.save_count++;
    fw_save_settings();
}

/* ---- Word 2 (0x0F20) API ---- */

/* Returns 1 if Word 2 (0x0F20) contains a valid magic+CRC-8 payload. */
static inline int z52_persist2_read_raw(uint16_t *out_payload) {
    return z52_persist_word_read_raw(FW_PERSIST_WORD2_VA, out_payload);
}

/* Read a bit-field from Word 2, returning default_val if factory-empty/invalid. */
static inline uint32_t z52_persist2_get_field(uint32_t shift, uint32_t mask, uint32_t default_val) {
    return z52_persist_word_get_field(FW_PERSIST_WORD2_VA, shift, mask, default_val);
}

/* Stage a companion field before a single settings flush. Preserve the original
 * word when clearing an absent field. Each CAS is bounded independently. */
static inline int z52_persist2_try_stage_field(
    uint32_t shift, uint32_t mask, uint32_t val, int *dirty) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD2_VA;
    uint32_t old = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    *dirty = 0;
    for (unsigned i = 0; i < 8; ++i) {
        uint16_t payload = z52_persist2_seed_payload(old);
        if (((payload >> shift) & mask) == (val & mask)) return 1;
        uint32_t next = z52_persist2_update_word(old, shift, mask, val);
        if (__atomic_compare_exchange_n(slot, &old, next, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            *dirty = 1;
            return 1;
        }
    }
    return 0;
}

/* Atomically update a bit-field in Word 2 (preserving stock bits 0..7 and other fields)
 * and flush SNOR. */
static inline void z52_persist2_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    z52_persist_word_set_field(FW_PERSIST_WORD2_VA, shift, mask, val);
}

/* ---- Word 3 (0x0F2C) API ---- */
#ifdef FW_PERSIST_WORD3_VA
static inline int z52_persist3_read_raw(uint16_t *out_payload) {
    return z52_persist_word_read_raw(FW_PERSIST_WORD3_VA, out_payload);
}

static inline uint32_t z52_persist3_get_field(uint32_t shift, uint32_t mask, uint32_t default_val) {
    return z52_persist_word_get_field(FW_PERSIST_WORD3_VA, shift, mask, default_val);
}

static inline void z52_persist3_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    z52_persist_word_set_field(FW_PERSIST_WORD3_VA, shift, mask, val);
}
#endif

/* ---- Word 4 (0x0F4B) API ---- */
#ifdef FW_PERSIST_WORD4_VA
static inline int z52_persist4_read_raw(uint16_t *out_payload) {
    return z52_persist_word_read_raw(FW_PERSIST_WORD4_VA, out_payload);
}

static inline uint32_t z52_persist4_get_field(uint32_t shift, uint32_t mask, uint32_t default_val) {
    return z52_persist_word_get_field(FW_PERSIST_WORD4_VA, shift, mask, default_val);
}

static inline void z52_persist4_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    z52_persist_word_set_field(FW_PERSIST_WORD4_VA, shift, mask, val);
}
#endif

#endif /* Z52_PERSIST_H */

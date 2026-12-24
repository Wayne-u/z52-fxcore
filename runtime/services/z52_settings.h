#ifndef Z52_SETTINGS_H
#define Z52_SETTINGS_H

#include <stddef.h>
#include <stdint.h>
#include "z52_persist.h"

/*
 * Patch-side Typed Settings Service (v3 Batch 6a).
 *
 * Pure read-only code module (ZERO writable .data/.bss, ZERO heap, ZERO libc).
 * Built on top of the frozen resident SNOR primitives (z52_persist.h) without
 * modifying resident Loader sources (loader_id stays unchanged).
 *
 * 4-state SNOR classification:
 *   - Z52_SETTING_STATUS_EMPTY          : factory-empty upper 24 bits (word >> 8 == 0)
 *   - Z52_SETTING_STATUS_VALID          : expected 3-bit magic + valid CRC-8 + in range
 *   - Z52_SETTING_STATUS_UNKNOWN_FORMAT : non-zero upper 24 bits with unrecognized magic
 *                                         (returns default; NEVER auto-cleared at boot)
 *   - Z52_SETTING_STATUS_CORRUPT        : expected magic with bad CRC-8 (returns default)
 *   - Z52_SETTING_STATUS_UNSET          : valid word, but biased field encodes 0 (never saved)
 *   - Z52_SETTING_STATUS_OUT_OF_RANGE   : valid word, decoded value outside [min, max]
 */

#define Z52_SETTING_STATUS_EMPTY           0
#define Z52_SETTING_STATUS_VALID           1
#define Z52_SETTING_STATUS_UNKNOWN_FORMAT  (-1)
#define Z52_SETTING_STATUS_CORRUPT         (-2)
#define Z52_SETTING_STATUS_UNSET           (-3)
#define Z52_SETTING_STATUS_OUT_OF_RANGE    (-4)

#define Z52_SET_TYPE_U8                    1u
#define Z52_SET_TYPE_U16                   2u
#define Z52_SET_TYPE_U32                   3u
#define Z52_SET_TYPE_BYTES                 4u

#define Z52_SET_STORAGE_SNOR               1u
#define Z52_SET_STORAGE_CARD               2u
#define Z52_SET_STORAGE_SESSION            3u

#define Z52_SET_FLAG_USE_W1_API            (1u << 0)

typedef struct z52_setting_desc {
    uint16_t key_id;
    uint8_t  value_type;
    uint8_t  storage;
    uint16_t encoding_version;
    uint32_t min_val;
    uint32_t max_val;
    uint32_t default_val;
    uint32_t snor_bias;
    uint32_t snor_word;
    uint32_t snor_shift;
    uint32_t snor_mask;
    uint32_t snor_magic;
    uint32_t flags;
    uint64_t snor_va;
} z52_setting_desc_t;

/* Pure-RO descriptor table emitted into z52_settings.c via gen/z52_settings_gen.h */
extern const z52_setting_desc_t k_z52_settings[];
extern const uint32_t k_z52_settings_count;

const z52_setting_desc_t *z52_settings_find(uint16_t key_id);

/* ---- 4-state SNOR classification & typed field primitives ---- */

static inline int z52_snor_classify_ex(uint32_t word, uint32_t expected_magic, uint16_t *out_payload) {
    if ((word >> 8u) == 0u) {
        return Z52_SETTING_STATUS_EMPTY;
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & Z52_PERSIST_MAGIC_MASK) != (expected_magic & Z52_PERSIST_MAGIC_MASK)) {
        return Z52_SETTING_STATUS_UNKNOWN_FORMAT;
    }
    if (z52_persist_crc8_16(payload) != chk) {
        return Z52_SETTING_STATUS_CORRUPT;
    }
    if (out_payload) {
        *out_payload = (uint16_t)payload;
    }
    return Z52_SETTING_STATUS_VALID;
}

static inline uint32_t z52_snor_encode_ex(uint32_t old_word, uint16_t payload, uint32_t magic) {
    uint32_t p   = ((uint32_t)payload & ~Z52_PERSIST_MAGIC_MASK) | (magic & Z52_PERSIST_MAGIC_MASK);
    uint32_t chk = z52_persist_crc8_16(p);
    return (old_word & 0xFFu) | (p << 8u) | (chk << 24u);
}

static inline uint32_t z52_snor_update_word_ex(
    uint32_t old_word, uint32_t shift, uint32_t mask, uint32_t magic, uint32_t raw_val) {
    uint16_t base = (uint16_t)(magic & Z52_PERSIST_MAGIC_MASK);
    if (z52_snor_classify_ex(old_word, magic, &base) != Z52_SETTING_STATUS_VALID) {
        base = (uint16_t)(magic & Z52_PERSIST_MAGIC_MASK);
    }
    uint32_t updated = ((uint32_t)base & ~(mask << shift)) | ((raw_val & mask) << shift);
    return z52_snor_encode_ex(old_word, (uint16_t)updated, magic);
}

static inline int z52_snor_extract_field_ex(
    uint32_t word,
    uint32_t shift,
    uint32_t mask,
    uint32_t magic,
    uint32_t min_val,
    uint32_t max_val,
    uint32_t default_val,
    uint32_t bias,
    uint32_t *out_val) {
    uint16_t payload = 0u;
    int st = z52_snor_classify_ex(word, magic, &payload);
    if (st != Z52_SETTING_STATUS_VALID) {
        if (out_val) *out_val = default_val;
        return st;
    }
    uint32_t raw = ((uint32_t)payload >> shift) & mask;
    if (bias != 0u) {
        if (raw < bias) {
            if (out_val) *out_val = default_val;
            return Z52_SETTING_STATUS_UNSET;
        }
        raw -= bias;
    }
    if (raw < min_val || raw > max_val) {
        if (out_val) *out_val = default_val;
        return Z52_SETTING_STATUS_OUT_OF_RANGE;
    }
    if (out_val) *out_val = raw;
    return Z52_SETTING_STATUS_VALID;
}

static inline int z52_snor_read_field_ex(
    uint64_t va,
    uint32_t shift,
    uint32_t mask,
    uint32_t magic,
    uint32_t min_val,
    uint32_t max_val,
    uint32_t default_val,
    uint32_t bias,
    uint32_t *out_val) {
    uint32_t word = *(volatile const uint32_t *)(uintptr_t)va;
#ifdef Z52_RAM_LOADER_VA
    if (va == FW_PERSIST_WORD_VA && magic == Z52_PERSIST_MAGIC_VAL) {
        uint16_t payload = 0u;
        int cls = z52_snor_classify_ex(word, magic, &payload);
        if (cls == Z52_SETTING_STATUS_VALID) {
            z52_core_ram()->persist.valid = 1u;
            z52_core_ram()->persist.last_payload = payload;
        } else {
            z52_core_ram()->persist.valid = 0u;
        }
    }
#endif
    return z52_snor_extract_field_ex(
        word, shift, mask, magic, min_val, max_val, default_val, bias, out_val);
}

static inline int z52_snor_write_field_ex(
    uint64_t va,
    uint32_t shift,
    uint32_t mask,
    uint32_t magic,
    uint32_t min_val,
    uint32_t max_val,
    uint32_t bias,
    int      use_w1_api,
    uint32_t val) {
    if (val < min_val || val > max_val) {
        return 0;
    }
    if (bias > mask || val > mask - bias) {
        return 0;
    }
    uint32_t raw = val + bias;
    if (use_w1_api && magic == Z52_PERSIST_MAGIC_VAL && va == FW_PERSIST_WORD_VA) {
        z52_persist_set_field(shift, mask, raw);
        return 1;
    }
    uint32_t *slot = (uint32_t *)(uintptr_t)va;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    int committed = 0;
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = z52_snor_update_word_ex(old_w, shift, mask, magic, raw);
        if (new_w == old_w ||
            __atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            committed = 1;
            break;
        }
    }
    if (!committed) {
        return 0;
    }
    z52_core_ram()->persist.save_count++;
    fw_save_settings();
    return 1;
}

static inline int z52_snor_try_stage_field_ex(
    uint64_t va,
    uint32_t shift,
    uint32_t mask,
    uint32_t magic,
    uint32_t min_val,
    uint32_t max_val,
    uint32_t bias,
    uint32_t val,
    int     *dirty) {
    if (dirty) *dirty = 0;
    if (val < min_val || val > max_val) {
        return 0;
    }
    if (bias > mask || val > mask - bias) {
        return 0;
    }
    uint32_t raw = val + bias;
    uint32_t *slot = (uint32_t *)(uintptr_t)va;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint16_t payload = (uint16_t)(magic & Z52_PERSIST_MAGIC_MASK);
        if (z52_snor_classify_ex(old_w, magic, &payload) != Z52_SETTING_STATUS_VALID) {
            payload = (uint16_t)(magic & Z52_PERSIST_MAGIC_MASK);
        }
        if (((payload >> shift) & mask) == (raw & mask)) {
            return 1;
        }
        uint32_t next_w = z52_snor_update_word_ex(old_w, shift, mask, magic, raw);
        if (__atomic_compare_exchange_n(slot, &old_w, next_w, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            if (dirty) *dirty = 1;
            return 1;
        }
    }
    return 0;
}

static inline int z52_snor_try_flush_field_ex(
    uint64_t va,
    uint32_t shift,
    uint32_t mask,
    uint32_t magic,
    uint32_t min_val,
    uint32_t max_val,
    uint32_t bias,
    int      use_w1_api,
    uint32_t val,
    int      other_dirty) {
    if (val < min_val || val > max_val) {
        return 0;
    }
    if (bias > mask || val > mask - bias) {
        return 0;
    }
    uint32_t raw = val + bias;
    uint32_t *slot = (uint32_t *)(uintptr_t)va;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t next_w = z52_snor_update_word_ex(old_w, shift, mask, magic, raw);
        if (next_w == old_w && !other_dirty) {
            return 1;
        }
        if (next_w == old_w ||
            __atomic_compare_exchange_n(slot, &old_w, next_w, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            if (use_w1_api && magic == Z52_PERSIST_MAGIC_VAL && va == FW_PERSIST_WORD_VA) {
                (void)z52_persist_read_raw((uint16_t *)0);
            }
            z52_core_ram()->persist.save_count++;
            fw_save_settings();
            return 1;
        }
    }
    return 0;
}

/* Pull in build-generated typed setting IDs & accessors whenever available */
#if defined(__has_include)
#  if __has_include("z52_settings_gen.h")
#    include "z52_settings_gen.h"
#  endif
#endif

#endif /* Z52_SETTINGS_H */

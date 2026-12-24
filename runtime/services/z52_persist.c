#include "z52_persist.h"

int z52_persist_read_raw(uint16_t *out_payload) {
    uint32_t word = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    uint16_t payload = 0u;
    if (!z52_persist_decode_word(word, &payload)) {
        return 0;
    }
    volatile z52_persist_state_t *pst = &z52_core_ram()->persist;
    pst->valid = 1u;
    pst->last_payload = payload;
    if (out_payload) {
        *out_payload = payload;
    }
    return 1;
}

uint32_t z52_persist_get_field(uint32_t shift, uint32_t mask, uint32_t default_val) {
    uint16_t payload = 0u;
    if (!z52_persist_read_raw(&payload)) {
        return default_val;
    }
    return ((uint32_t)payload >> shift) & mask;
}

void z52_persist_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    uint16_t final_payload = Z52_PERSIST_MAGIC_VAL;

    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint16_t base_payload = Z52_PERSIST_MAGIC_VAL;
        z52_persist_decode_word(old_w, &base_payload);

        uint32_t updated = ((uint32_t)base_payload & ~(mask << shift)) | ((val & mask) << shift);
        final_payload = (uint16_t)((updated & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL);
        uint32_t new_w = z52_persist_encode_word(old_w, final_payload);
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }

    volatile z52_persist_state_t *pst = &z52_core_ram()->persist;
    pst->valid = 1u;
    pst->last_payload = final_payload;
    pst->save_count++;
    fw_save_settings();
}

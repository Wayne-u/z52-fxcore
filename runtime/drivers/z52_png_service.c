#include "z52_png_service.h"
#include "z52_png_overrides_gen.h"

#ifndef Z52_RAM_PNG_SERVICE_VA
#error "Z52_RAM_PNG_SERVICE_VA must be defined when compiling z52_png_service.c"
#endif

#define PNG_SLOT_FREE         0u
#define PNG_SLOT_LOCKED       1u
#define PNG_SLOT_READY        2u

static volatile z52_png_service_state_t *png_service_ensure_init(void) {
    volatile z52_png_service_state_t *st = z52_png_service_state();
    if (__atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) == Z52_PNG_SERVICE_MAGIC &&
        st->version == Z52_PNG_SERVICE_VERSION) {
        return st;
    }
    uint32_t expected = 0u;
    if (__atomic_compare_exchange_n(
            &st->magic, &expected, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
            st->slots[i].in_use     = PNG_SLOT_FREE;
            st->slots[i].icon_id    = -1;
            st->slots[i].desc_idx   = 0u;
            st->slots[i].variant    = 0u;
            __atomic_store_n(&st->slots[i].call_token, 0ULL, __ATOMIC_RELAXED);
            st->slots[i].idx_va     = 0ULL;
            st->slots[i].out_va     = 0ULL;
        }
        st->before_calls   = 0u;
        st->after_calls    = 0u;
        st->matched_calls  = 0u;
        st->paired_after   = 0u;
        st->replaced_calls = 0u;
        st->passthru_after = 0u;
        st->overflow_skips = 0u;
        st->invalid_before = 0u;
        st->active_count   = 0u;
        st->max_depth_seen = 0u;
        st->version        = Z52_PNG_SERVICE_VERSION;
        __atomic_store_n(&st->magic, Z52_PNG_SERVICE_MAGIC, __ATOMIC_RELEASE);
        return st;
    }
    return (volatile z52_png_service_state_t *)0;
}

static int png_match_override(int32_t icon_id, uint32_t *desc_idx_out, uint32_t *variant_out) {
    if (icon_id < 0 || icon_id > 0xFFFF) {
        return 0;
    }
    uint32_t uid = (uint32_t)icon_id;
    for (uint32_t d = 0u; d < Z52_PNG_OVERRIDE_COUNT; d++) {
        const z52_png_override_desc_t *desc = &k_z52_png_overrides[d];
        if (desc->match_kind == Z52_PNG_MATCH_EXACT_PAIR) {
            if (desc->solid_id != Z52_PNG_ICON_NONE && uid == desc->solid_id) {
                *desc_idx_out = d;
                *variant_out  = Z52_PNG_VARIANT_SOLID;
                return 1;
            }
            if (desc->outline_id != Z52_PNG_ICON_NONE && uid == desc->outline_id) {
                *desc_idx_out = d;
                *variant_out  = Z52_PNG_VARIANT_OUTLINE;
                return 1;
            }
        } else if (desc->match_kind == Z52_PNG_MATCH_U16_TABLES) {
            if (desc->solid_tbl != (const uint16_t *)0) {
                for (uint32_t i = 0u; i < desc->solid_count; i++) {
                    if ((uint32_t)desc->solid_tbl[i] == uid) {
                        *desc_idx_out = d;
                        *variant_out  = Z52_PNG_VARIANT_SOLID;
                        return 1;
                    }
                }
            }
            if (desc->outline_tbl != (const uint16_t *)0) {
                for (uint32_t i = 0u; i < desc->outline_count; i++) {
                    if ((uint32_t)desc->outline_tbl[i] == uid) {
                        *desc_idx_out = d;
                        *variant_out  = Z52_PNG_VARIANT_OUTLINE;
                        return 1;
                    }
                }
            }
        }
    }
    return 0;
}

static void png_update_max_depth(volatile z52_png_service_state_t *st, uint32_t depth) {
    uint32_t prev = __atomic_load_n(&st->max_depth_seen, __ATOMIC_RELAXED);
    while (depth > prev) {
        if (__atomic_compare_exchange_n(
                &st->max_depth_seen, &prev, depth, 1, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
            break;
        }
    }
}

static void png_release_stale_token(volatile z52_png_service_state_t *st, uint64_t token) {
    if (__atomic_load_n(&st->active_count, __ATOMIC_ACQUIRE) == 0u) {
        return;
    }
    for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
        volatile z52_png_call_slot_t *s = &st->slots[i];
        if (__atomic_load_n(&s->in_use, __ATOMIC_ACQUIRE) == PNG_SLOT_READY &&
            __atomic_load_n(&s->call_token, __ATOMIC_RELAXED) == token) {
            uint32_t exp = PNG_SLOT_READY;
            if (__atomic_compare_exchange_n(
                    &s->in_use, &exp, PNG_SLOT_LOCKED, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                if (__atomic_load_n(&s->call_token, __ATOMIC_RELAXED) != token) {
                    __atomic_store_n(&s->in_use, PNG_SLOT_READY, __ATOMIC_RELEASE);
                    continue;
                }
                s->icon_id  = -1;
                s->desc_idx = 0u;
                s->variant  = 0u;
                __atomic_store_n(&s->call_token, 0ULL, __ATOMIC_RELAXED);
                s->idx_va   = 0ULL;
                s->out_va   = 0ULL;
                __atomic_sub_fetch(&st->active_count, 1u, __ATOMIC_RELAXED);
                __atomic_store_n(&s->in_use, PNG_SLOT_FREE, __ATOMIC_RELEASE);
            }
        }
    }
}

void z52_png_service_before(uint64_t *regs) {
    volatile z52_png_service_state_t *st = png_service_ensure_init();
    if (!st) {
        return;
    }
    __atomic_fetch_add(&st->before_calls, 1u, __ATOMIC_RELAXED);
    if (!regs) {
        __atomic_fetch_add(&st->invalid_before, 1u, __ATOMIC_RELAXED);
        return;
    }
    uint64_t token = (uint64_t)(uintptr_t)regs;
    if (regs[0] == 0ULL || regs[1] == 0ULL) {
        png_release_stale_token(st, token);
        __atomic_fetch_add(&st->invalid_before, 1u, __ATOMIC_RELAXED);
        return;
    }

    uint64_t idx_va = regs[0];
    uint64_t out_va = regs[1];
    int32_t  idx    = *(const volatile int32_t *)(uintptr_t)idx_va;

    uint32_t desc_idx = 0u;
    uint32_t variant  = 0u;
    if (!png_match_override(idx, &desc_idx, &variant)) {
        png_release_stale_token(st, token);
        return;
    }

    __atomic_fetch_add(&st->matched_calls, 1u, __ATOMIC_RELAXED);

    /* First reclaim any stale slot carrying the exact same stack token (defensive). */
    for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
        volatile z52_png_call_slot_t *s = &st->slots[i];
        if (__atomic_load_n(&s->in_use, __ATOMIC_ACQUIRE) == PNG_SLOT_READY &&
            __atomic_load_n(&s->call_token, __ATOMIC_RELAXED) == token) {
            uint32_t exp = PNG_SLOT_READY;
            if (__atomic_compare_exchange_n(
                    &s->in_use, &exp, PNG_SLOT_LOCKED, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                if (__atomic_load_n(&s->call_token, __ATOMIC_RELAXED) != token) {
                    __atomic_store_n(&s->in_use, PNG_SLOT_READY, __ATOMIC_RELEASE);
                    continue;
                }
                s->icon_id  = idx;
                s->desc_idx = desc_idx;
                s->variant  = variant;
                __atomic_store_n(&s->call_token, token, __ATOMIC_RELAXED);
                s->idx_va   = idx_va;
                s->out_va   = out_va;
                __atomic_store_n(&s->in_use, PNG_SLOT_READY, __ATOMIC_RELEASE);
                return;
            }
        }
    }

    /* Acquire a free capture slot atomically (0 -> 1 -> populate -> 2). */
    for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
        volatile z52_png_call_slot_t *s = &st->slots[i];
        uint32_t exp = PNG_SLOT_FREE;
        if (__atomic_compare_exchange_n(
                &s->in_use, &exp, PNG_SLOT_LOCKED, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
            s->icon_id  = idx;
            s->desc_idx = desc_idx;
            s->variant  = variant;
            __atomic_store_n(&s->call_token, token, __ATOMIC_RELAXED);
            s->idx_va   = idx_va;
            s->out_va   = out_va;
            uint32_t depth = __atomic_add_fetch(&st->active_count, 1u, __ATOMIC_RELAXED);
            png_update_max_depth(st, depth);
            __atomic_store_n(&s->in_use, PNG_SLOT_READY, __ATOMIC_RELEASE);
            return;
        }
    }

    /* Table full: leave unpaired so after cleanly passes through stock. */
    __atomic_fetch_add(&st->overflow_skips, 1u, __ATOMIC_RELAXED);
}

void z52_png_service_after(uint64_t *regs) {
    volatile z52_png_service_state_t *st = png_service_ensure_init();
    if (!st) {
        return;
    }
    __atomic_fetch_add(&st->after_calls, 1u, __ATOMIC_RELAXED);
    if (!regs) {
        __atomic_fetch_add(&st->passthru_after, 1u, __ATOMIC_RELAXED);
        return;
    }

    uint64_t token    = (uint64_t)(uintptr_t)regs;
    int32_t  icon_id  = -1;
    uint32_t desc_idx = 0u;
    uint32_t variant  = 0u;
    uint64_t idx_va   = 0ULL;
    uint64_t out_va   = 0ULL;
    int      found    = 0;

    for (uint32_t i = 0u; i < Z52_PNG_MAX_ACTIVE_CALLS; i++) {
        volatile z52_png_call_slot_t *s = &st->slots[i];
        if (__atomic_load_n(&s->in_use, __ATOMIC_ACQUIRE) != PNG_SLOT_READY) {
            continue;
        }
        if (__atomic_load_n(&s->call_token, __ATOMIC_RELAXED) != token) {
            continue;
        }
        uint32_t exp = PNG_SLOT_READY;
        if (!__atomic_compare_exchange_n(
                &s->in_use, &exp, PNG_SLOT_LOCKED, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
            continue;
        }
        if (__atomic_load_n(&s->call_token, __ATOMIC_RELAXED) != token) {
            __atomic_store_n(&s->in_use, PNG_SLOT_READY, __ATOMIC_RELEASE);
            continue;
        }
        /* Copy captured context to stack locals and immediately clear/release slot. */
        icon_id     = s->icon_id;
        desc_idx    = s->desc_idx;
        variant     = s->variant;
        idx_va      = s->idx_va;
        out_va      = s->out_va;
        s->icon_id  = -1;
        s->desc_idx = 0u;
        s->variant  = 0u;
        __atomic_store_n(&s->call_token, 0ULL, __ATOMIC_RELAXED);
        s->idx_va   = 0ULL;
        s->out_va   = 0ULL;
        __atomic_sub_fetch(&st->active_count, 1u, __ATOMIC_RELAXED);
        __atomic_store_n(&s->in_use, PNG_SLOT_FREE, __ATOMIC_RELEASE);
        found = 1;
        break;
    }

    if (!found || desc_idx >= Z52_PNG_OVERRIDE_COUNT || out_va == 0ULL) {
        __atomic_fetch_add(&st->passthru_after, 1u, __ATOMIC_RELAXED);
        return;
    }

    __atomic_fetch_add(&st->paired_after, 1u, __ATOMIC_RELAXED);
    const z52_png_override_desc_t *desc = &k_z52_png_overrides[desc_idx];
    if (!desc->select_fn) {
        return;
    }

    z52_png_select_req_t req;
    req.icon_id  = icon_id;
    req.variant  = variant;
    req.group_id = desc->group_id;

    z52_png_select_res_t res;
    res.png_data     = (const uint8_t *)0;
    res.png_size     = 0u;
    res.flags        = (uint16_t)FW_PNG_ASSET_FLAGS_GRAY8;
    res.replace      = 0u;
    res.bypass_cache = 0u;

    desc->select_fn(&req, &res);

    if (res.bypass_cache != 0u && idx_va != 0ULL) {
        *(volatile int32_t *)(uintptr_t)idx_va = -1;
    }
    if (res.replace != 0u && res.png_data != (const uint8_t *)0 && res.png_size != 0u) {
        *(volatile uint16_t *)(uintptr_t)(out_va + 0x00u) = res.flags;
        *(volatile uint32_t *)(uintptr_t)(out_va + 0x04u) = res.png_size;
        *(volatile uint64_t *)(uintptr_t)(out_va + 0x10u) = (uint64_t)(uintptr_t)res.png_data;
        __atomic_fetch_add(&st->replaced_calls, 1u, __ATOMIC_RELAXED);
    }
}

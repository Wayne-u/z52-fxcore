#ifndef Z52_GATE_H
#define Z52_GATE_H

#include <stdint.h>
#include "z52_ram.h"

#define Z52_GATE_MAGIC          0x5A353247u  /* "Z52G" */
#define Z52_GATE_VERSION        1u

/* Gate lifecycle states */
#define Z52_STATE_INERT         0u  /* Default: 100% stock behaviour */
#define Z52_STATE_ARMED         1u  /* Active: enabled features are live */
#define Z52_STATE_DISARMED      2u  /* Safely disarmed; stays inert until next arm */

/* Control commands (written by SD .arm probe or QMP/debugger during testing) */
#define Z52_CMD_NONE            0u
#define Z52_CMD_ARM             1u
#define Z52_CMD_DISARM          2u

/* Activation source */
#define Z52_ARM_SRC_NONE        0u
#define Z52_ARM_SRC_SD_FILE     1u
#define Z52_ARM_SRC_CMD         2u
#define Z52_ARM_SRC_MENU        3u

/* Feature bitmask (for modular enable/disable) */
#define Z52_FEAT_ALL            0xFFFFFFFFu
#define Z52_FEAT_H265_BITRATE   (1u << 0)
#define Z52_FEAT_NRAW_TIERS     (1u << 1)
#define Z52_FEAT_LOG_CURVES     (1u << 2)
#define Z52_FEAT_DESQUEEZE      (1u << 3)
#define Z52_FEAT_OSD_OVERLAY    (1u << 4)
#define Z52_FEAT_STILL_CROPS    (1u << 5)
#define Z52_FEAT_SDR_HEIF       (1u << 6)
#define Z52_FEAT_RAW_PRECAP     (1u << 7)
#define Z52_FEAT_OPENGATE_NRAW  (1u << 8)
#define Z52_FEAT_SHUTTER_SOUND  (1u << 9)
#define Z52_FEAT_PHOTO_LUT      (1u << 10)
#define Z52_FEAT_LOG_LUT        (1u << 11)
#define Z52_FEAT_PHOTO_FX       (1u << 12)
#define Z52_FEAT_LIVE_PHOTO     (1u << 13)
#define Z52_FEAT_OPENGATE_H265  (1u << 14)
#define Z52_FEAT_PCNNP_AF       (1u << 15)

static inline volatile z52_gate_state_t *z52_gate_state(void) {
    return &z52_core_ram()->gate;
}

#define Z52_SLOT37_OWNER_NRAW       (1u << 0)
#define Z52_SLOT37_OWNER_RAW_PRECAP (1u << 1)

#define Z52_SLOT37_PUB_LOCKED       (1u << 0)
#define Z52_SLOT37_PUB_DIRTY        (1u << 1)

/*
 * Dynamically arm/disarm hot Slot 37 (flag_pred_eval, 0x403A8D98) on demand.
 *
 * Keeping loader hooks[37][0] == NULL whenever no owner needs it lets the resident
 * b_cond_skip trampoline take its 8-instruction zero-FP fast path instead of saving/restoring
 * 416 B + q0..q8 thousands of times/sec during LiveView AF/HUD updates.
 *
 * Synchronization contract:
 *   - Writers update slot37_demand_mask atomically first, then coordinate hooks[37][0]
 *     publication via a lock+dirty single-publisher flat-combining handshake in
 *     slot37_pub_state (non-blocking for contenders; converges once the active publisher
 *     completes under finite contention): ONLY the unique holder of Z52_SLOT37_PUB_LOCKED
 *     ever writes hooks[37][0], and re-checks Z52_SLOT37_PUB_DIRTY before releasing so a
 *     stale value can never overwrite a newer publication.
 *   - Under frozen ABI v3, resident readers perform naturally aligned 64-bit loads of
 *     hooks[37][0], which only ever transitions between 0 and the immutable Pure-RO
 *     slot37_entry_va (best-effort dynamic activation; no resident loader changes).
 */
static inline void z52_slot37_set_demand(uint32_t owner_bit, int active) {
#if (defined(__aarch64__) && !defined(__linux__) && !defined(__APPLE__) && !defined(_WIN32)) || defined(Z52_GATE_HOST_SLOT37_TEST)
    volatile z52_gate_state_t *gst = z52_gate_state();
    volatile uint64_t *slot37_before =
        (volatile uint64_t *)(uintptr_t)(Z52_RAM_LOADER_VA + 0x0C0u + 37u * 16u);
    uint32_t cur_mask = __atomic_load_n(&gst->slot37_demand_mask, __ATOMIC_ACQUIRE);
    uint64_t cur_hook = __atomic_load_n(slot37_before, __ATOMIC_ACQUIRE);
    uint64_t entry_va = __atomic_load_n(&gst->slot37_entry_va, __ATOMIC_ACQUIRE);
    uint32_t want_mask = active ? (cur_mask | owner_bit) : (cur_mask & ~owner_bit);
    uint64_t want_hook = (want_mask != 0u) ? entry_va : 0ULL;
    if (want_mask == cur_mask &&
        cur_hook == want_hook &&
        __atomic_load_n(&gst->slot37_pub_state, __ATOMIC_ACQUIRE) == 0u) {
        return;
    }

    uint32_t prev_mask = active
        ? __atomic_fetch_or(&gst->slot37_demand_mask, owner_bit, __ATOMIC_SEQ_CST)
        : __atomic_fetch_and(&gst->slot37_demand_mask, ~owner_bit, __ATOMIC_SEQ_CST);
    uint32_t next_mask = active ? (prev_mask | owner_bit) : (prev_mask & ~owner_bit);

    /* Avoid redundantly setting DIRTY when our bit did not change and a publisher
     * already owns LOCKED (prevents redundant no-op calls from extending its loop). */
    if (next_mask == prev_mask &&
        (__atomic_load_n(&gst->slot37_pub_state, __ATOMIC_ACQUIRE) & Z52_SLOT37_PUB_LOCKED) != 0u) {
        return;
    }

    /* Publish DIRTY and attempt non-blocking ownership of LOCKED. If another writer
     * already owns LOCKED, it is guaranteed to observe DIRTY before releasing and
     * republish the latest slot37_demand_mask. */
    uint32_t prev_pub = __atomic_fetch_or(
        &gst->slot37_pub_state,
        Z52_SLOT37_PUB_LOCKED | Z52_SLOT37_PUB_DIRTY,
        __ATOMIC_SEQ_CST);
    if ((prev_pub & Z52_SLOT37_PUB_LOCKED) != 0u) {
        return;
    }

    for (;;) {
        (void)__atomic_fetch_and(&gst->slot37_pub_state, ~Z52_SLOT37_PUB_DIRTY, __ATOMIC_SEQ_CST);
        uint32_t final_mask = __atomic_load_n(&gst->slot37_demand_mask, __ATOMIC_SEQ_CST);
        uint64_t target = (final_mask != 0u)
            ? __atomic_load_n(&gst->slot37_entry_va, __ATOMIC_ACQUIRE)
            : 0ULL;
        __atomic_store_n(slot37_before, target, __ATOMIC_RELEASE);
#if defined(Z52_GATE_HOST_SLOT37_TEST) && defined(Z52_GATE_HOST_SLOT37_PAUSE_HOOK)
        Z52_GATE_HOST_SLOT37_PAUSE_HOOK();
#endif

        uint32_t expected = Z52_SLOT37_PUB_LOCKED;
        if (__atomic_compare_exchange_n(
                &gst->slot37_pub_state, &expected, 0u,
                0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) {
            break;
        }
    }
#else
    (void)owner_bit;
    (void)active;
#endif
}

void z52_gate_poll(void);
void z52_gate_arm_from_menu(void);
int  z52_is_armed(void);
int  z52_feature_enabled(uint32_t feat_bit);

#endif /* Z52_GATE_H */

/*
 * Nikon Z5 II (C1.20) `--profile debug` Observer 16-Slot Runtime Hot-Probe submodule.
 *
 * 16 read-only RX trampolines in WL.PATCH, strict single 32-bit B/BL atomic patching
 * in System DRAM (AT S1E1R PA in 0x0A00000000..0x0A3FFFFFFF), expected_orig_insn check,
 * +-128 MiB check, UNLOCK_WRITE gated, dc cvau + dsb ish + ic ialluis + dsb ish + isb,
 * lossless restore. Keeps its own independent AT/Flash guard (zero cross-feature #include).
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm).
 */
#include "z52_observer_internal.h"

/* ---- Independent Flash / AT Guard (no cross-feature dependency on ptp_debug) ---- */
static int obs_addr_in_flash(uint64_t addr) {
    if (addr >= FW_BOOTROM_BASE && addr < FW_BOOTROM_LIMIT) return 1;
    if (addr >= FW_NOR_CTRL_BASE && addr < FW_NOR_CTRL_LIMIT) return 1;
    if (addr >= FW_NAND_CTRL_BASE && addr < FW_NAND_CTRL_LIMIT) return 1;
    if (addr >= FW_NOR_FLASH_WIN_BASE && addr < FW_NOR_FLASH_WIN_LIMIT) return 1;
    return 0;
}

typedef struct obs_at_result {
    uint64_t pa;
    uint32_t fault;
    uint32_t is_device;
} obs_at_result_t;

static void obs_translate_va(uint64_t va, uint32_t is_write, obs_at_result_t *out) {
#ifdef Z52_OBS_HOST_TEST
    uint64_t pa = 0ULL;
    uint32_t fault = 1u;
    uint32_t is_dev = 0u;
    z52_obs_host_translate(va, is_write, &pa, &fault, &is_dev);
    out->pa = pa;
    out->fault = fault;
    out->is_device = is_dev;
#else
    uint64_t saved_daif = 0ULL;
    uint64_t saved_par = 0ULL;
    uint64_t par = 0ULL;

    __asm__ volatile(
        "mrs %0, daif\n"
        "msr daifset, #0xf\n"
        "isb\n"
        "mrs %1, par_el1\n"
        : "=&r"(saved_daif), "=&r"(saved_par)
        :
        : "memory"
    );

    if (is_write) {
        __asm__ volatile(
            "at s1e1w, %1\n"
            "isb\n"
            "mrs %0, par_el1\n"
            : "=r"(par)
            : "r"(va)
            : "memory"
        );
    } else {
        __asm__ volatile(
            "at s1e1r, %1\n"
            "isb\n"
            "mrs %0, par_el1\n"
            : "=r"(par)
            : "r"(va)
            : "memory"
        );
    }

    __asm__ volatile(
        "msr par_el1, %0\n"
        "isb\n"
        "msr daif, %1\n"
        :
        : "r"(saved_par), "r"(saved_daif)
        : "memory"
    );

    out->fault = (uint32_t)(par & 1ULL);
    if (out->fault == 0u) {
        out->pa = (par & 0x0000FFFFFFFFF000ULL) | (va & 0xFFFULL);
        uint32_t attr = (uint32_t)((par >> 56) & 0xFFULL);
        out->is_device = ((attr & 0xF0u) == 0u) ? 1u : 0u;
    } else {
        out->pa = 0ULL;
        out->is_device = 0u;
    }
#endif
}

/* ---- Hot-Probe Trampoline, Patch/Restore, and FXP2 Commands ---- */

static inline uint64_t obs_hp_tramp_va(uint32_t idx) {
#ifdef Z52_OBS_HOST_TEST
    return z52_obs_host_tramp_va(idx);
#else
    return (uint64_t)(uintptr_t)z52_hp_tramp_base + (uint64_t)idx * 16ULL;
#endif
}

static inline uint64_t obs_hp_pa_to_rw(uint64_t pa) {
#ifdef Z52_OBS_HOST_TEST
    return z52_obs_host_rw_alias(pa);
#else
    return pa + FW_MMU_CACHE_ALIAS_OFFSET;
#endif
}

static inline void obs_hp_patch_word(uint64_t rw_va, uint64_t exec_va, uint32_t new_insn) {
    __atomic_store_n((volatile uint32_t *)(uintptr_t)rw_va, new_insn, __ATOMIC_RELEASE);
#ifdef Z52_OBS_HOST_TEST
    z52_obs_host_icache_sync(rw_va, exec_va);
#else
    __asm__ volatile(
        "dc cvau, %0\n"
        "dc cvau, %1\n"
        "dsb ish\n"
        "ic ialluis\n"
        "dsb ish\n"
        "isb\n"
        :: "r"(rw_va), "r"(exec_va)
        : "memory"
    );
#endif
}

/* Called from z52_hp_tramp_common (compiled +nofp+nosimd so zero FP/SIMD regs touched). */
#if defined(__aarch64__) && defined(__clang__)
__attribute__((target("arch=armv8-a+nofp+nosimd")))
#endif
uint64_t z52_hp_on_hit(uint32_t probe_idx, const uint64_t *saved_regs, uint64_t orig_sp) {
    z52_observer_ram_t *obs = obs_ram();
    if (probe_idx >= Z52_OBS_HOTPROBE_SLOTS) {
        return 0ULL;
    }
    z52_obs_probe_slot_t *slot = &obs->probes[probe_idx];
    __atomic_fetch_add(&slot->in_flight, 1u, __ATOMIC_ACQ_REL);
    uint64_t target = __atomic_load_n(&slot->orig_target, __ATOMIC_ACQUIRE);

    if (__atomic_load_n(&slot->active, __ATOMIC_ACQUIRE) == 1u) {
        uint64_t hits = __atomic_add_fetch(&slot->hit_count, 1ULL, __ATOMIC_RELAXED);
        const z52_obs_probe_filter_t *flt = &obs->probe_filters[probe_idx];
        uint32_t fflags = flt->flags;
        if ((fflags & Z52_OBS_PROBE_FLAG_COUNT_ONLY) == 0u && hits > (uint64_t)flt->skip_hits) {
            uint64_t a0 = saved_regs ? saved_regs[0] : 0ULL;
            int pass = 1;
            if ((fflags & Z52_OBS_PROBE_FLAG_FILTER_X0_EQ) != 0u) {
                pass = (a0 == flt->filter_x0);
            } else if ((fflags & Z52_OBS_PROBE_FLAG_FILTER_X0_NE) != 0u) {
                pass = (a0 != flt->filter_x0);
            }
            if (pass) {
                uint8_t stage = slot->is_link ? Z52_OBS_STAGE_HOTPROBE_BL : Z52_OBS_STAGE_HOTPROBE_B;
                uint64_t a1 = saved_regs ? saved_regs[1] : 0ULL;
                uint64_t a2 = saved_regs ? saved_regs[2] : 0ULL;
                uint64_t a3 = saved_regs ? saved_regs[3] : 0ULL;
                z52_obs_trace_emit((uint16_t)(Z52_OBS_SLOT_HOTPROBE_FLAG | probe_idx), stage, orig_sp, a0, a1, a2, a3);
            }
        }
    }

    __atomic_fetch_sub(&slot->in_flight, 1u, __ATOMIC_RELEASE);
    return target;
}

static int obs_is_uncond_branch_insn(uint32_t insn, uint32_t *out_is_link) {
    uint32_t op = insn & 0xFC000000u;
    if (op == 0x14000000u) {
        *out_is_link = 0u;
        return 1;
    }
    if (op == 0x94000000u) {
        *out_is_link = 1u;
        return 1;
    }
    return 0;
}

/* 3-state atomic slot->active lifecycle: 0 = FREE, 1 = ACTIVE, 2 = BUSY (attaching/detaching) */
#define Z52_OBS_PROBE_ST_FREE   0u
#define Z52_OBS_PROBE_ST_ACTIVE 1u
#define Z52_OBS_PROBE_ST_BUSY   2u

static uint32_t obs_detach_slot(z52_observer_ram_t *obs, uint32_t idx, int allow_delay) {
    if (idx >= Z52_OBS_HOTPROBE_SLOTS) {
        return 0u;
    }
    z52_obs_probe_slot_t *slot = &obs->probes[idx];
    uint32_t expected = Z52_OBS_PROBE_ST_ACTIVE;
    if (!__atomic_compare_exchange_n(
            &slot->active, &expected, Z52_OBS_PROBE_ST_BUSY, 0,
            __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        return 0u;
    }

    /* 1) Atomically restore exact original 32-bit B/BL instruction + full I/D-cache sync */
    obs_hp_patch_word(slot->rw_va, slot->callsite_va, slot->orig_insn);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);

    /* 2) Wait for any in-flight trampoline executions on other cores to drain (orig_target stays intact) */
    int drained = 0;
    for (uint32_t tries = 0u; tries < 200u; tries++) {
        if (__atomic_load_n(&slot->in_flight, __ATOMIC_ACQUIRE) == 0u) {
            drained = 1;
            break;
        }
#ifndef Z52_OBS_HOST_TEST
        if (allow_delay) {
            z52_rtos_sleep_ms(1u);
        } else {
            __asm__ volatile("yield" ::: "memory");
        }
#else
        (void)allow_delay;
#endif
    }

    __atomic_fetch_sub(&obs->active_probe_count, 1u, __ATOMIC_RELAXED);
    __atomic_fetch_add(&obs->probe_detach_total, 1u, __ATOMIC_RELAXED);
    /* 3) Only free slot once drained; otherwise keep BUSY to avoid reusing orig_target under a preempted core */
    if (drained) {
        __atomic_store_n(&slot->active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
    }
    return 1u;
}

void z52_obs_hotprobe_on_session_change(z52_observer_ram_t *obs) {
    for (uint32_t i = 0u; i < Z52_OBS_HOTPROBE_SLOTS; i++) {
        if (__atomic_load_n(&obs->probes[i].active, __ATOMIC_ACQUIRE) == Z52_OBS_PROBE_ST_ACTIVE &&
            obs->probes[i].auto_detach != 0u) {
            (void)obs_detach_slot(obs, i, 0);
        }
    }
}

uint32_t z52_obs_cmd_probe_attach(
    z52_observer_ram_t *obs,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    /* Redline 5: Must be gated by session UNLOCK_WRITE */
    if (!write_authorized) {
        return Z52_OBS_ST_ERR_READ_ONLY;
    }
    if (req_len < sizeof(z52_obs_probe_attach_req_t) || max_resp_len < sizeof(z52_obs_probe_attach_resp_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_probe_attach_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));

    /* Alignment check */
    if (req.callsite_va == 0ULL || (req.callsite_va & 3ULL) != 0ULL) {
        return Z52_OBS_ST_ERR_ALIGN;
    }

    /* Redline 1: Only single 32-bit unconditional B or BL allowed */
    uint32_t is_link = 0u;
    if (!obs_is_uncond_branch_insn(req.expected_orig_insn, &is_link)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }

    /* Note: Do NOT reject 0x40xxxxxx VAs before AT S1E1R because C1.20 remaps .text VAs
     * into System DRAM (PA 0x0A00000000..0x0A3FFFFFFF). Unremapped NOR Flash VAs (e.g.
     * 0x45980000) translate to PA in 0x40000000..0x48000000 and are rejected below. */

    /* Reject duplicate attachment on same callsite & claim a free slot atomically (0 -> BUSY) */
    for (uint32_t i = 0u; i < Z52_OBS_HOTPROBE_SLOTS; i++) {
        if (__atomic_load_n(&obs->probes[i].active, __ATOMIC_ACQUIRE) == Z52_OBS_PROBE_ST_ACTIVE &&
            obs->probes[i].callsite_va == req.callsite_va) {
            return Z52_OBS_ST_ERR_BAD_ARG;
        }
    }
    uint32_t free_idx = Z52_OBS_HOTPROBE_SLOTS;
    for (uint32_t i = 0u; i < Z52_OBS_HOTPROBE_SLOTS; i++) {
        uint32_t exp_free = Z52_OBS_PROBE_ST_FREE;
        if (__atomic_load_n(&obs->probes[i].in_flight, __ATOMIC_ACQUIRE) == 0u &&
            __atomic_compare_exchange_n(
                &obs->probes[i].active, &exp_free, Z52_OBS_PROBE_ST_BUSY, 0,
                __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
            free_idx = i;
            break;
        }
    }
    if (free_idx >= Z52_OBS_HOTPROBE_SLOTS) {
        return Z52_OBS_ST_ERR_OVERFLOW;
    }

    /* Redline 3: AT S1E1R must confirm PA is strictly inside System DRAM (0x0A00000000..0x0A3FFFFFFF) */
    obs_at_result_t tr_rx;
    obs_translate_va(req.callsite_va, 0u, &tr_rx);
    if (tr_rx.fault != 0u) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_FAULT;
    }
    if (tr_rx.is_device != 0u || obs_addr_in_flash(tr_rx.pa)) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_FLASH_FORBID;
    }
    if (tr_rx.pa < FW_MMU_SYS_PA_BASE ||
        tr_rx.pa + 4ULL < tr_rx.pa ||
        tr_rx.pa + 4ULL > FW_MMU_SYS_PA_LIMIT ||
        (tr_rx.pa & 3ULL) != 0ULL) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_FLASH_FORBID;
    }

    /* Verify RW alias mapping via AT S1E1W resolves to exact same System DRAM PA */
    uint64_t rw_va = obs_hp_pa_to_rw(tr_rx.pa);
    obs_at_result_t tr_rw;
    obs_translate_va(rw_va, 1u, &tr_rw);
    if (tr_rw.fault != 0u || tr_rw.is_device != 0u || tr_rw.pa != tr_rx.pa) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_FAULT;
    }

    /* Redline 2: Verify live instruction matches expected_orig_insn (both RX and RW views) */
    uint32_t live_rx = *(volatile const uint32_t *)(uintptr_t)req.callsite_va;
    uint32_t live_rw = *(volatile const uint32_t *)(uintptr_t)rw_va;
    if (live_rx != req.expected_orig_insn || live_rw != req.expected_orig_insn) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_BAD_ARG;
    }

    /* Redline 1 (range): Target trampoline must be within +-128 MiB of callsite_va */
    uint64_t tramp_va = obs_hp_tramp_va(free_idx);
    int64_t diff = (int64_t)tramp_va - (int64_t)req.callsite_va;
    if ((diff & 3LL) != 0LL || diff < -0x08000000LL || diff > 0x07FFFFFCLL) {
        __atomic_store_n(&obs->probes[free_idx].active, Z52_OBS_PROBE_ST_FREE, __ATOMIC_RELEASE);
        return Z52_OBS_ST_ERR_OVERFLOW;
    }

    /* Decode original branch target & encode new B/BL to trampoline */
    int32_t orig_imm26 = (int32_t)(req.expected_orig_insn << 6) >> 6;
    uint64_t orig_target = (uint64_t)((int64_t)req.callsite_va + ((int64_t)orig_imm26 * 4LL));
    uint32_t new_imm26 = (uint32_t)(diff >> 2) & 0x03FFFFFFu;
    uint32_t patched_insn = (is_link ? 0x94000000u : 0x14000000u) | new_imm26;

    /* Publish slot metadata & filter BEFORE patching the branch instruction (transition BUSY -> ACTIVE) */
    z52_obs_probe_slot_t *slot = &obs->probes[free_idx];
    z52_obs_probe_filter_t *flt = &obs->probe_filters[free_idx];
    uint64_t filter_x0 = 0ULL;
    if (req_len >= (uint32_t)(sizeof(z52_obs_probe_attach_req_t) + sizeof(uint64_t))) {
        z52_mem_copy64(&filter_x0, req_buf + sizeof(z52_obs_probe_attach_req_t), (uint32_t)sizeof(filter_x0));
    }
    flt->flags = req.flags & (Z52_OBS_PROBE_FLAG_COUNT_ONLY | Z52_OBS_PROBE_FLAG_FILTER_X0_EQ | Z52_OBS_PROBE_FLAG_FILTER_X0_NE);
    flt->skip_hits = (req.flags >> Z52_OBS_PROBE_SKIP_SHIFT) & Z52_OBS_PROBE_SKIP_MASK;
    flt->filter_x0 = filter_x0;
    slot->callsite_va  = req.callsite_va;
    slot->rw_va        = rw_va;
    slot->phys_pa      = tr_rx.pa;
    slot->orig_target  = orig_target;
    slot->orig_insn    = req.expected_orig_insn;
    slot->patched_insn = patched_insn;
    slot->is_link      = is_link;
    slot->auto_detach  = ((req.flags & Z52_OBS_PROBE_FLAG_NO_AUTO_DETACH) == 0u) ? 1u : 0u;
    slot->hit_count    = 0ULL;
    __atomic_fetch_add(&obs->active_probe_count, 1u, __ATOMIC_RELAXED);
    __atomic_fetch_add(&obs->probe_attach_total, 1u, __ATOMIC_RELAXED);
    __atomic_store_n(&slot->active, Z52_OBS_PROBE_ST_ACTIVE, __ATOMIC_RELEASE);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);

    /* Redline 4: Atomic 32-bit write + dc cvau + dsb ish + ic ialluis + dsb ish + isb */
    obs_hp_patch_word(rw_va, req.callsite_va, patched_insn);

    z52_obs_probe_attach_resp_t resp;
    resp.probe_id     = free_idx;
    resp.is_link      = is_link;
    resp.callsite_va  = req.callsite_va;
    resp.phys_pa      = tr_rx.pa;
    resp.tramp_va     = tramp_va;
    resp.orig_target  = orig_target;
    resp.orig_insn    = req.expected_orig_insn;
    resp.patched_insn = patched_insn;
    z52_mem_copy64(resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return Z52_OBS_ST_OK;
}

uint32_t z52_obs_cmd_probe_detach(
    z52_observer_ram_t *obs,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    /* Redline 5: Must be gated by session UNLOCK_WRITE */
    if (!write_authorized) {
        return Z52_OBS_ST_ERR_READ_ONLY;
    }
    if (req_len < sizeof(z52_obs_probe_detach_req_t) || max_resp_len < sizeof(z52_obs_probe_detach_resp_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_probe_detach_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));

    uint32_t detached = 0u;
    if (req.probe_id == 0xFFFFFFFFu) {
        for (uint32_t i = 0u; i < Z52_OBS_HOTPROBE_SLOTS; i++) {
            detached += obs_detach_slot(obs, i, 1);
        }
    } else if (req.probe_id < Z52_OBS_HOTPROBE_SLOTS) {
        detached = obs_detach_slot(obs, req.probe_id, 1);
        if (detached == 0u) {
            return Z52_OBS_ST_ERR_BAD_ARG;
        }
    } else {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }

    z52_obs_probe_detach_resp_t resp;
    resp.detached_count   = detached;
    resp.active_remaining = __atomic_load_n(&obs->active_probe_count, __ATOMIC_ACQUIRE);
    z52_mem_copy64(resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return Z52_OBS_ST_OK;
}

uint32_t z52_obs_cmd_probe_list(
    z52_observer_ram_t *obs,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    uint32_t need = (uint32_t)sizeof(z52_obs_probe_list_hdr_t)
                  + Z52_OBS_HOTPROBE_SLOTS * (uint32_t)sizeof(z52_obs_probe_slot_t);
    if (max_resp_len < need) {
        return Z52_OBS_ST_ERR_OVERFLOW;
    }
    z52_obs_probe_list_hdr_t hdr;
    hdr.slot_count   = Z52_OBS_HOTPROBE_SLOTS;
    hdr.active_count = __atomic_load_n(&obs->active_probe_count, __ATOMIC_ACQUIRE);
    hdr.attach_total = __atomic_load_n(&obs->probe_attach_total, __ATOMIC_ACQUIRE);
    hdr.detach_total = __atomic_load_n(&obs->probe_detach_total, __ATOMIC_ACQUIRE);
    z52_mem_copy64(resp_buf, &hdr, sizeof(hdr));
    z52_mem_copy64(resp_buf + sizeof(hdr), obs->probes, Z52_OBS_HOTPROBE_SLOTS * (uint32_t)sizeof(z52_obs_probe_slot_t));
    *out_len = need;
    return Z52_OBS_ST_OK;
}

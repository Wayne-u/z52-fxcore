/*
 * Nikon Z5 II (C1.20) `--profile debug` Stage 3C Non-Halting EL1 Hardware Watchpoint Control.
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm). Coordinates with z52_vbar_vec.S
 * (+0x000/+0x200 EC=0x35/EC=0x33 and +0x080/+0x280 multi-core IRQ sync & SPSR.D=0).
 */
#include "z52_ptp_internal.h"

void z52_ptp_wp_apply_local(const z52_ptp_blackbox_t *bb) {
#ifdef Z52_PTP_HOST_TEST
    (void)bb;
#else
    z52_ptp_vbar_ensure_local();
    z52_irq_flags_t saved_daif = z52_rtos_irq_save();
    __asm__ volatile(
        "msr oslar_el1, xzr\n"
        "isb\n"
        ::: "memory"
    );

    uint32_t cpu_id = z52_rtos_cpu_id();
    uint32_t snap_gen = __atomic_load_n(&bb->wp_ctrl.config_gen, __ATOMIC_ACQUIRE);

    uint64_t wvr0 = bb->wp_ctrl.slots[0].wvr;
    uint64_t wcr0 = bb->wp_ctrl.slots[0].enabled ? (uint64_t)bb->wp_ctrl.slots[0].wcr : 0ULL;
    uint64_t wvr1 = bb->wp_ctrl.slots[1].wvr;
    uint64_t wcr1 = bb->wp_ctrl.slots[1].enabled ? (uint64_t)bb->wp_ctrl.slots[1].wcr : 0ULL;
    uint64_t wvr2 = bb->wp_ctrl.slots[2].wvr;
    uint64_t wcr2 = bb->wp_ctrl.slots[2].enabled ? (uint64_t)bb->wp_ctrl.slots[2].wcr : 0ULL;
    uint64_t wvr3 = bb->wp_ctrl.slots[3].wvr;
    uint64_t wcr3 = bb->wp_ctrl.slots[3].enabled ? (uint64_t)bb->wp_ctrl.slots[3].wcr : 0ULL;

    uint64_t bvr0 = bb->bp_slots[0].addr;
    uint64_t bcr0 = bb->bp_slots[0].enabled ? (uint64_t)bb->bp_slots[0].bcr : 0ULL;
    uint64_t bvr1 = bb->bp_slots[1].addr;
    uint64_t bcr1 = bb->bp_slots[1].enabled ? (uint64_t)bb->bp_slots[1].bcr : 0ULL;
    uint64_t bvr2 = bb->bp_slots[2].addr;
    uint64_t bcr2 = bb->bp_slots[2].enabled ? (uint64_t)bb->bp_slots[2].bcr : 0ULL;
    uint64_t bvr3 = bb->bp_slots[3].addr;
    uint64_t bcr3 = bb->bp_slots[3].enabled ? (uint64_t)bb->bp_slots[3].bcr : 0ULL;
    uint64_t bvr4 = bb->bp_slots[4].addr;
    uint64_t bcr4 = bb->bp_slots[4].enabled ? (uint64_t)bb->bp_slots[4].bcr : 0ULL;
    uint64_t bvr5 = bb->bp_slots[5].addr;
    uint64_t bcr5 = bb->bp_slots[5].enabled ? (uint64_t)bb->bp_slots[5].bcr : 0ULL;

    uint32_t any_en = ((wcr0 | wcr1 | wcr2 | wcr3 | bcr0 | bcr1 | bcr2 | bcr3 | bcr4 | bcr5) != 0ULL) ? 1u : 0u;

    /* H4: Never arm hardware watchpoints/breakpoints if VBAR_EL1 wrapper is not installed on this CPU */
    uint32_t vbar_mask = __atomic_load_n(&bb->vbar_installed_mask, __ATOMIC_ACQUIRE);
    if (any_en && (vbar_mask & (1u << cpu_id)) == 0u) {
        wcr0 = wcr1 = wcr2 = wcr3 = 0ULL;
        bcr0 = bcr1 = bcr2 = bcr3 = bcr4 = bcr5 = 0ULL;
        any_en = 0u;
    }

    __asm__ volatile(
        "msr dbgwcr0_el1, xzr\n"
        "msr dbgwcr1_el1, xzr\n"
        "msr dbgwcr2_el1, xzr\n"
        "msr dbgwcr3_el1, xzr\n"
        "msr dbgbcr0_el1, xzr\n"
        "msr dbgbcr1_el1, xzr\n"
        "msr dbgbcr2_el1, xzr\n"
        "msr dbgbcr3_el1, xzr\n"
        "msr dbgbcr4_el1, xzr\n"
        "msr dbgbcr5_el1, xzr\n"
        "isb\n"
        "msr dbgwvr0_el1, %0\n"
        "msr dbgwvr1_el1, %1\n"
        "msr dbgwvr2_el1, %2\n"
        "msr dbgwvr3_el1, %3\n"
        "isb\n"
        :: "r"(wvr0), "r"(wvr1), "r"(wvr2), "r"(wvr3)
        : "memory"
    );
    __asm__ volatile(
        "msr dbgbvr0_el1, %0\n"
        "msr dbgbvr1_el1, %1\n"
        "msr dbgbvr2_el1, %2\n"
        "msr dbgbvr3_el1, %3\n"
        "msr dbgbvr4_el1, %4\n"
        "msr dbgbvr5_el1, %5\n"
        "isb\n"
        :: "r"(bvr0), "r"(bvr1), "r"(bvr2), "r"(bvr3), "r"(bvr4), "r"(bvr5)
        : "memory"
    );
    __asm__ volatile(
        "msr dbgwcr0_el1, %0\n"
        "msr dbgwcr1_el1, %1\n"
        "msr dbgwcr2_el1, %2\n"
        "msr dbgwcr3_el1, %3\n"
        "isb\n"
        :: "r"(wcr0), "r"(wcr1), "r"(wcr2), "r"(wcr3)
        : "memory"
    );
    __asm__ volatile(
        "msr dbgbcr0_el1, %0\n"
        "msr dbgbcr1_el1, %1\n"
        "msr dbgbcr2_el1, %2\n"
        "msr dbgbcr3_el1, %3\n"
        "msr dbgbcr4_el1, %4\n"
        "msr dbgbcr5_el1, %5\n"
        "isb\n"
        :: "r"(bcr0), "r"(bcr1), "r"(bcr2), "r"(bcr3), "r"(bcr4), "r"(bcr5)
        : "memory"
    );

    uint64_t mdscr = 0ULL;
    __asm__ volatile("mrs %0, mdscr_el1" : "=r"(mdscr));
    mdscr &= ~1ULL; /* SS = 0 */
    if (any_en) {
        mdscr |= (1ULL << 15) | (1ULL << 13); /* MDE = 1, KDE = 1 */
    } else {
        mdscr &= ~(1ULL << 15);               /* MDE = 0 */
        __atomic_store_n(&((z52_ptp_blackbox_t *)bb)->wp_ctrl.cpu_step[cpu_id].active, 0u, __ATOMIC_RELEASE);
    }
    __asm__ volatile("msr mdscr_el1, %0\nisb\n" :: "r"(mdscr) : "memory");

    __atomic_store_n(&((z52_ptp_blackbox_t *)bb)->wp_ctrl.cpu_synced_gen[cpu_id], snap_gen, __ATOMIC_RELEASE);

    /* Clear PSTATE.D (bit 9) when watchpoints are active so EL1 debug exceptions are unmasked */
    if (any_en) {
        saved_daif &= ~(1ULL << 9);
    }
    z52_rtos_irq_restore(saved_daif);
#endif
}

static uint32_t ptp_wp_compute_synced_mask(z52_ptp_blackbox_t *bb) {
    uint32_t cur_gen = __atomic_load_n(&bb->wp_ctrl.config_gen, __ATOMIC_ACQUIRE);
    uint32_t mask = 0u;
    for (uint32_t c = 0u; c < 4u; c++) {
        if (__atomic_load_n(&bb->wp_ctrl.cpu_synced_gen[c], __ATOMIC_ACQUIRE) == cur_gen) {
            mask |= (1u << c);
        }
    }
    __atomic_store_n(&bb->wp_ctrl.synced_cpu_mask, mask, __ATOMIC_RELEASE);
    return mask;
}

void z52_ptp_wp_sync_all_cores(z52_ptp_blackbox_t *bb) {
    /* CRITICAL 3: Monotonic config_gen eliminates synced_cpu_mask lost-update race */
    uint32_t new_gen = __atomic_add_fetch(&bb->wp_ctrl.config_gen, 1u, __ATOMIC_ACQ_REL);
    if (new_gen == 0u) {
        new_gen = __atomic_add_fetch(&bb->wp_ctrl.config_gen, 1u, __ATOMIC_ACQ_REL);
    }
    z52_ptp_wp_apply_local(bb);
#ifndef Z52_PTP_HOST_TEST
    /* All online EXPEED 7 cores (CPU0/1/2) sync automatically on their next 1 ms tick
     * via z52_ptp_vbar_irq_common (+0x080/+0x280); wait briefly so remote cores settle. */
    z52_rtos_sleep_ms(8u);
#else
    bb->wp_ctrl.cpu_synced_gen[0] = new_gen;
#endif
    (void)ptp_wp_compute_synced_mask(bb);
}

void z52_ptp_wp_request_disarm(z52_ptp_debug_ram_t *st) {
    z52_ptp_blackbox_t *bb = ptp_bb();
    for (uint32_t i = 0u; i < Z52_PTP_WP_MAX_SLOTS; i++) {
        bb->wp_ctrl.slots[i].enabled = 0u;
        bb->wp_ctrl.slots[i].wcr = 0u;
    }
    for (uint32_t i = 0u; i < Z52_PTP_BP_MAX_SLOTS; i++) {
        bb->bp_slots[i].enabled = 0u;
        bb->bp_slots[i].bcr = 0u;
    }
    /* Always clear active_mask & schedule full-core sweep (closes wp/bp_set vs disconnect race) */
    __atomic_store_n(&bb->wp_ctrl.active_mask, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->wp_disarm_pending, 1u, __ATOMIC_RELEASE);
}

uint32_t z52_ptp_exec_wp_set(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    if (st->req_len < sizeof(fxp2_wp_set_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_wp_set_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    if (req.slot >= Z52_PTP_WP_MAX_SLOTS || req.mode < 1u || req.mode > 3u) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (!ptp_valid_width(req.width)) {
        return FXP2_ST_ERR_WIDTH;
    }
    if (req.addr == 0ULL || (req.addr & (uint64_t)(req.width - 1u)) != 0ULL) {
        return FXP2_ST_ERR_ALIGN;
    }
    /* H3: Reject watching ANY PTP debug RAM (stack, req_state, blackbox, log ring)
     * or resident Loader RAM — avoids VBAR handler recursion and LDXR/STXR livelocks. */
    uint64_t ptp_base = (uint64_t)Z52_RAM_PTP_DEBUG_VA;
    uint64_t ptp_end  = ptp_base + (uint64_t)sizeof(z52_ptp_ram_layout_t);
    uint64_t ldr_base = (uint64_t)Z52_RAM_LOADER_VA;
    uint64_t ldr_end  = ldr_base + 0x1000ULL;
    uint64_t wp_end   = req.addr + (uint64_t)req.width;
    if (wp_end < req.addr) {
        return FXP2_ST_ERR_OVERFLOW;
    }
    if ((req.addr < ptp_end && wp_end > ptp_base) ||
        (req.addr < ldr_end && wp_end > ldr_base)) {
        return FXP2_ST_ERR_BAD_ARG;
    }

    uint64_t wvr = req.addr & ~7ULL;
    uint32_t byte_off = (uint32_t)(req.addr & 7ULL);
    uint32_t bas = (((1u << req.width) - 1u) << byte_off) & 0xFFu;
    /* DBGWCR_EL1: E=1 (bit0), PAC=0b11 (EL1+EL0, bits[2:1]), LSC=mode (bits[4:3]), BAS (bits[12:5]) */
    uint32_t wcr = 1u | (3u << 1) | (req.mode << 3) | (bas << 5);

    z52_ptp_blackbox_t *bb = ptp_bb();
    z52_ptp_wp_slot_t *sl = &bb->wp_ctrl.slots[req.slot];
    sl->addr    = req.addr;
    sl->wvr     = wvr;
    sl->wcr     = wcr;
    sl->width   = req.width;
    sl->mode    = req.mode;
    sl->enabled = 1u;
    uint32_t prev_mask = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    if (req.flags != 0u || prev_mask == 0u) {
        uint32_t fflags = req.flags & (FXP2_DBG_FLAG_ONCE | FXP2_DBG_FLAG_COUNT_ONLY);
        uint32_t skip_n = (req.flags >> FXP2_DBG_SKIP_SHIFT) & FXP2_DBG_SKIP_MASK;
        uint32_t base_seq = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
        __atomic_store_n(&bb->wp_ctrl.filter_flags, fflags, __ATOMIC_RELEASE);
        __atomic_store_n(&bb->wp_ctrl.skip_hits, skip_n ? (base_seq + skip_n) : 0u, __ATOMIC_RELEASE);
    }
    __atomic_fetch_or(&bb->wp_ctrl.active_mask, (1u << req.slot), __ATOMIC_RELEASE);
    /* Re-verify write authorization after publishing slot to close disconnect vs wp_set race */
    if (!ptp_write_is_authorized(st, st->req_session)) {
        z52_ptp_wp_request_disarm(st);
        z52_ptp_wp_sync_all_cores(bb);
        return FXP2_ST_ERR_READ_ONLY;
    }
    z52_ptp_wp_sync_all_cores(bb);

    fxp2_wp_read_hdr_t resp;
    z52_mem_zero(&resp, sizeof(resp));
    resp.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    resp.hit_seq         = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    resp.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_wp_clear(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    fxp2_wp_clear_req_t req = { 0xFFFFFFFFu, 0u };
    if (st->req_len >= sizeof(fxp2_wp_clear_req_t)) {
        z52_mem_copy64(&req, st->req_buf, sizeof(req));
    }
    z52_ptp_blackbox_t *bb = ptp_bb();
    uint32_t cur_mask = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    uint32_t new_mask = cur_mask;
    if (req.slot == 0xFFFFFFFFu) {
        for (uint32_t i = 0u; i < Z52_PTP_WP_MAX_SLOTS; i++) {
            bb->wp_ctrl.slots[i].enabled = 0u;
            bb->wp_ctrl.slots[i].wcr = 0u;
        }
        new_mask = cur_mask & ~Z52_PTP_WP_MASK_BITS;
    } else if (req.slot < Z52_PTP_WP_MAX_SLOTS) {
        bb->wp_ctrl.slots[req.slot].enabled = 0u;
        bb->wp_ctrl.slots[req.slot].wcr = 0u;
        new_mask = cur_mask & ~(1u << req.slot);
    } else {
        return FXP2_ST_ERR_BAD_ARG;
    }
    /* C1: Disarm hardware DBGWCR/MDE across all online cores BEFORE clearing active_mask */
    z52_ptp_wp_sync_all_cores(bb);
    __atomic_store_n(&bb->wp_ctrl.active_mask, new_mask, __ATOMIC_RELEASE);
    if (new_mask == 0u) {
        __atomic_store_n(&bb->wp_ctrl.filter_flags, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&bb->wp_ctrl.skip_hits, 0u, __ATOMIC_RELEASE);
    }
    /* Only clear hit ring & snapshot when ALL watchpoints & breakpoints are disarmed */
    if (req.reset_hits != 0u && new_mask == 0u) {
        __atomic_store_n(&bb->wp_ctrl.hit_seq, 0u, __ATOMIC_RELEASE);
        z52_mem_zero(bb->wp_hits, (uint32_t)sizeof(bb->wp_hits));
        z52_mem_zero(&bb->hit_snap, (uint32_t)sizeof(bb->hit_snap));
        for (uint32_t i = 0u; i < 4u; i++) {
            bb->wp_ctrl.cpu_step[i].step_count = 0u;
        }
    }
    fxp2_wp_read_hdr_t resp;
    z52_mem_zero(&resp, sizeof(resp));
    resp.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    resp.hit_seq         = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    resp.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_wp_read(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    z52_ptp_blackbox_t *bb = ptp_bb();
    uint32_t cur_seq = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    uint32_t oldest = (cur_seq > Z52_PTP_WP_RING_CAP) ? (cur_seq - Z52_PTP_WP_RING_CAP + 1u) : 1u;
    uint32_t step_sum = 0u;
    for (uint32_t i = 0u; i < 4u; i++) {
        step_sum += bb->wp_ctrl.cpu_step[i].step_count;
    }

    uint32_t hdr_sz = (uint32_t)sizeof(fxp2_wp_read_hdr_t);
    uint32_t slots_sz = Z52_PTP_WP_MAX_SLOTS * (uint32_t)sizeof(z52_ptp_wp_slot_t);
    uint8_t *hits_dst = st->resp_buf + hdr_sz + slots_sz;
    uint32_t copied = 0u;
    if (cur_seq > 0u) {
        for (uint64_t s64 = (uint64_t)oldest; s64 <= (uint64_t)cur_seq && copied < Z52_PTP_WP_RING_CAP; s64++) {
            uint32_t s = (uint32_t)s64;
            const z52_ptp_wp_hit_t *src = &bb->wp_hits[(s - 1u) & (Z52_PTP_WP_RING_CAP - 1u)];
            uint32_t s1 = __atomic_load_n(&src->seq, __ATOMIC_ACQUIRE);
            if (s1 != s) continue;
            z52_ptp_wp_hit_t snap;
            z52_mem_copy64(&snap, src, sizeof(snap));
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            if (__atomic_load_n(&src->seq, __ATOMIC_ACQUIRE) != s) continue;
            z52_mem_copy64(hits_dst + copied * (uint32_t)sizeof(snap), &snap, sizeof(snap));
            copied++;
        }
    }

    fxp2_wp_read_hdr_t hdr;
    z52_mem_zero(&hdr, sizeof(hdr));
    hdr.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    hdr.hit_seq         = cur_seq;
    hdr.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    hdr.hit_count       = copied;
    hdr.step_total      = step_sum;

    z52_mem_copy64(st->resp_buf, &hdr, hdr_sz);
    z52_mem_copy64(st->resp_buf + hdr_sz, bb->wp_ctrl.slots, slots_sz);
    *out_len = hdr_sz + slots_sz + copied * (uint32_t)sizeof(z52_ptp_wp_hit_t);
    return FXP2_ST_OK;
}

/* ==========================================================================
 * Hardware Execution Breakpoints (DBGBVR0..5_EL1 / EC=0x31) & Full Hit Snap
 * ========================================================================== */

uint32_t z52_ptp_exec_bp_set(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    if (st->req_len < sizeof(fxp2_bp_set_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_bp_set_req_t req;
    z52_mem_copy64(&req, st->req_buf, sizeof(req));
    if (req.slot >= Z52_PTP_BP_MAX_SLOTS) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (req.addr == 0ULL || (req.addr & 3ULL) != 0ULL) {
        return FXP2_ST_ERR_ALIGN;
    }
    /* Never allow setting a hardware breakpoint inside resident Loader cave,
     * stock VBAR_EL1 table, or our own `.text.vbar` (2 KiB) / `.text` VBAR
     * exception handlers (prevents recursive debug-exception fault loops). */
    if (req.addr >= FW_LOADER_CAVE_BASE && req.addr < FW_LOADER_CAVE_LIMIT) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (req.addr >= FW_STOCK_VBAR_EL1_VA && req.addr < FW_STOCK_VBAR_EL1_LIMIT) {
        return FXP2_ST_ERR_BAD_ARG;
    }
#ifndef Z52_PTP_HOST_TEST
    uint64_t vbar_tbl_lo = (uint64_t)(uintptr_t)&z52_ptp_vbar_table[0];
    uint64_t vbar_tbl_hi = vbar_tbl_lo + 0x800ULL;
    if (req.addr >= vbar_tbl_lo && req.addr < vbar_tbl_hi) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    uint64_t vbar_code_lo = (uint64_t)(uintptr_t)&z52_ptp_vbar_code_start[0];
    uint64_t vbar_code_hi = (uint64_t)(uintptr_t)&z52_ptp_vbar_end[0];
    if (req.addr >= vbar_code_lo && req.addr < vbar_code_hi) {
        return FXP2_ST_ERR_BAD_ARG;
    }
#endif

    /* DBGBCR_EL1: E=1 (bit0), PMC=0b11 (EL1+EL0, bits[2:1]), BAS=0xF (bits[8:5]) -> 0x1E7 */
    const uint32_t bcr = 1u | (3u << 1) | (0xFu << 5);
    z52_ptp_blackbox_t *bb = ptp_bb();
    z52_ptp_bp_slot_t *sl = &bb->bp_slots[req.slot];
    sl->addr    = req.addr;
    sl->bcr     = bcr;
    sl->enabled = 1u;
    uint32_t prev_mask = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    if (req.flags != 0u || prev_mask == 0u) {
        uint32_t fflags = req.flags & (FXP2_DBG_FLAG_ONCE | FXP2_DBG_FLAG_COUNT_ONLY);
        uint32_t skip_n = (req.flags >> FXP2_DBG_SKIP_SHIFT) & FXP2_DBG_SKIP_MASK;
        uint32_t base_seq = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
        __atomic_store_n(&bb->wp_ctrl.filter_flags, fflags, __ATOMIC_RELEASE);
        __atomic_store_n(&bb->wp_ctrl.skip_hits, skip_n ? (base_seq + skip_n) : 0u, __ATOMIC_RELEASE);
    }
    __atomic_fetch_or(&bb->wp_ctrl.active_mask, (1u << (4u + req.slot)), __ATOMIC_RELEASE);
    if (!ptp_write_is_authorized(st, st->req_session)) {
        z52_ptp_wp_request_disarm(st);
        z52_ptp_wp_sync_all_cores(bb);
        return FXP2_ST_ERR_READ_ONLY;
    }
    z52_ptp_wp_sync_all_cores(bb);

    fxp2_wp_read_hdr_t resp;
    z52_mem_zero(&resp, sizeof(resp));
    resp.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    resp.hit_seq         = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    resp.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_bp_clear(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    fxp2_bp_clear_req_t req = { 0xFFFFFFFFu, 0u };
    if (st->req_len >= sizeof(fxp2_bp_clear_req_t)) {
        z52_mem_copy64(&req, st->req_buf, sizeof(req));
    }
    z52_ptp_blackbox_t *bb = ptp_bb();
    uint32_t cur_mask = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    uint32_t new_mask = cur_mask;
    if (req.slot == 0xFFFFFFFFu) {
        for (uint32_t i = 0u; i < Z52_PTP_BP_MAX_SLOTS; i++) {
            bb->bp_slots[i].enabled = 0u;
            bb->bp_slots[i].bcr = 0u;
        }
        new_mask = cur_mask & ~Z52_PTP_BP_MASK_BITS;
    } else if (req.slot < Z52_PTP_BP_MAX_SLOTS) {
        bb->bp_slots[req.slot].enabled = 0u;
        bb->bp_slots[req.slot].bcr = 0u;
        new_mask = cur_mask & ~(1u << (4u + req.slot));
    } else {
        return FXP2_ST_ERR_BAD_ARG;
    }
    z52_ptp_wp_sync_all_cores(bb);
    __atomic_store_n(&bb->wp_ctrl.active_mask, new_mask, __ATOMIC_RELEASE);
    if (new_mask == 0u) {
        __atomic_store_n(&bb->wp_ctrl.filter_flags, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&bb->wp_ctrl.skip_hits, 0u, __ATOMIC_RELEASE);
    }
    if (req.reset_hits != 0u && new_mask == 0u) {
        __atomic_store_n(&bb->wp_ctrl.hit_seq, 0u, __ATOMIC_RELEASE);
        z52_mem_zero(bb->wp_hits, (uint32_t)sizeof(bb->wp_hits));
        z52_mem_zero(&bb->hit_snap, (uint32_t)sizeof(bb->hit_snap));
        for (uint32_t i = 0u; i < 4u; i++) {
            bb->wp_ctrl.cpu_step[i].step_count = 0u;
        }
    }
    fxp2_wp_read_hdr_t resp;
    z52_mem_zero(&resp, sizeof(resp));
    resp.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    resp.hit_seq         = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    resp.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    z52_mem_copy64(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_dbg_snap(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    z52_ptp_blackbox_t *bb = ptp_bb();
    uint32_t step_sum = 0u;
    for (uint32_t i = 0u; i < 4u; i++) {
        step_sum += bb->wp_ctrl.cpu_step[i].step_count;
    }

    z52_ptp_dbg_snap_t snap;
    z52_mem_zero(&snap, sizeof(snap));
    for (uint32_t attempt = 0u; attempt < 4u; attempt++) {
        uint32_t s1 = __atomic_load_n(&bb->hit_snap.seq, __ATOMIC_ACQUIRE);
        if (s1 == 0u) {
            continue;
        }
        z52_mem_copy64(&snap, &bb->hit_snap, sizeof(snap));
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint32_t s2 = __atomic_load_n(&bb->hit_snap.seq, __ATOMIC_ACQUIRE);
        if (s1 == s2 && __atomic_load_n(&bb->wp_ctrl.snap_lock, __ATOMIC_ACQUIRE) == 0u) {
            break;
        }
        z52_mem_zero(&snap, sizeof(snap));
    }

    fxp2_dbg_snap_hdr_t hdr;
    hdr.active_mask     = __atomic_load_n(&bb->wp_ctrl.active_mask, __ATOMIC_ACQUIRE);
    hdr.hit_seq         = __atomic_load_n(&bb->wp_ctrl.hit_seq, __ATOMIC_ACQUIRE);
    hdr.synced_cpu_mask = ptp_wp_compute_synced_mask(bb);
    hdr.step_total      = step_sum;

    uint32_t hdr_sz = (uint32_t)sizeof(hdr);
    uint32_t bp_sz  = Z52_PTP_BP_MAX_SLOTS * (uint32_t)sizeof(z52_ptp_bp_slot_t);
    uint32_t sn_sz  = (uint32_t)sizeof(snap);
    z52_mem_copy64(st->resp_buf, &hdr, hdr_sz);
    z52_mem_copy64(st->resp_buf + hdr_sz, bb->bp_slots, bp_sz);
    z52_mem_copy64(st->resp_buf + hdr_sz + bp_sz, &snap, sn_sz);
    *out_len = hdr_sz + bp_sz + sn_sz;
    return FXP2_ST_OK;
}

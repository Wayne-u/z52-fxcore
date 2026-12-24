/*
 * Nikon Z5 II (C1.20) `--profile debug` FXP2 Memory, VBAR, AT, Sysregs,
 * Native Call, and Crash Dump submodule.
 *
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm).
 */
#include "z52_ptp_internal.h"

/* Pure-RO constant read by z52_vbar_vec.S via ADRP+LDR (zero .data/.bss) */
const uint64_t z52_ptp_bb_va_const =
    (uint64_t)Z52_RAM_PTP_DEBUG_VA + (uint64_t)offsetof(z52_ptp_ram_layout_t, bb);

/* ---- Hard Flash / NOR / NAND / BootROM write protection ---- */
static int ptp_addr_in_flash(uint64_t addr) {
    if (addr >= FW_BOOTROM_BASE && addr < FW_BOOTROM_LIMIT) return 1;
    if (addr >= FW_NOR_CTRL_BASE && addr < FW_NOR_CTRL_LIMIT) return 1;
    if (addr >= FW_NAND_CTRL_BASE && addr < FW_NAND_CTRL_LIMIT) return 1;
    if (addr >= FW_NOR_FLASH_WIN_BASE && addr < FW_NOR_FLASH_WIN_LIMIT) return 1;
    return 0;
}

int z52_ptp_is_flash_addr(uint64_t va, uint64_t pa) {
    return ptp_addr_in_flash(va) || ptp_addr_in_flash(pa);
}

/* ---- EL1 VBAR_EL1 Installation & Multi-Core Sync ---- */

#if defined(__aarch64__) && defined(__clang__)
__attribute__((target("arch=armv8-a+nofp+nosimd")))
#endif
void z52_ptp_vbar_ensure_local(void) {
#ifdef Z52_PTP_HOST_TEST
    z52_ptp_blackbox_t *bb = ptp_bb();
    if (bb->magic == Z52_PTP_BB_MAGIC) {
        bb->vbar_installed_mask |= 1u;
    }
#else
    z52_ptp_blackbox_t *bb = ptp_bb();
    if (bb->magic != Z52_PTP_BB_MAGIC) {
        return;
    }
    uint64_t target = (uint64_t)(uintptr_t)z52_ptp_vbar_table;
    if ((target & 0x7FFULL) != 0ULL) {
        return; /* Refuse to install non-2KiB-aligned VBAR_EL1 */
    }
    /* Mask DAIF so preemption/core-migration cannot split VBAR_EL1 install and MPIDR_EL1 mask update */
    uint64_t saved_daif = 0ULL;
    uint64_t cur = 0ULL;
    uint64_t mpidr = 0ULL;
    __asm__ volatile(
        "mrs %0, daif\n"
        "msr daifset, #0xf\n"
        "isb\n"
        "mrs %1, vbar_el1\n"
        : "=&r"(saved_daif), "=&r"(cur)
        :
        : "memory"
    );
    if (cur != target) {
        __asm__ volatile(
            "msr vbar_el1, %0\n"
            "isb\n"
            :
            : "r"(target)
            : "memory"
        );
    }
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    uint32_t cpu_id = (uint32_t)(mpidr & 3ULL);
    bb->vbar_active_va = target;
    __atomic_fetch_or(&bb->vbar_installed_mask, (1u << cpu_id), __ATOMIC_RELEASE);
    __asm__ volatile("msr daif, %0\n" :: "r"(saved_daif) : "memory");
#endif
}

void z52_ptp_vbar_sync_all_cores(void) {
    z52_ptp_vbar_ensure_local();
#ifndef Z52_PTP_HOST_TEST
    /* Visit every online TOPPERS-FMP processor ID (1..4) once to install VBAR_EL1 on all 4 A53 cores */
    for (uint32_t prc = 1u; prc <= 4u; prc++) {
        if (fw_mig_tsk(0, prc) == 0) {
            z52_ptp_vbar_ensure_local();
        }
    }
    (void)fw_mig_tsk(0, Z52_PTP_TASK_CPU);
    z52_ptp_vbar_ensure_local();
#endif
}

/* ---- Fault-Safe Memory Access & EL1 Address Translation ---- */

static int ptp_safe_read_unit(uint64_t va, uint32_t width, uint8_t *dst) {
#ifdef Z52_PTP_HOST_TEST
    return z52_ptp_host_safe_read(va, width, dst);
#else
    if (width == 1u) {
        uint8_t v = 0u;
        if (z52_ptp_safe_read8(va, &v) != 0) return -1;
        dst[0] = v;
        return 0;
    } else if (width == 2u) {
        uint16_t v = 0u;
        if (z52_ptp_safe_read16(va, &v) != 0) return -1;
        ptp_memcpy(dst, &v, 2u);
        return 0;
    } else if (width == 4u) {
        uint32_t v = 0u;
        if (z52_ptp_safe_read32(va, &v) != 0) return -1;
        ptp_memcpy(dst, &v, 4u);
        return 0;
    } else {
        uint64_t v = 0ULL;
        if (z52_ptp_safe_read64(va, &v) != 0) return -1;
        ptp_memcpy(dst, &v, 8u);
        return 0;
    }
#endif
}

static int ptp_safe_write_unit(uint64_t va, uint32_t width, const uint8_t *src) {
#ifdef Z52_PTP_HOST_TEST
    uint64_t v = 0ULL;
    ptp_memcpy(&v, src, width);
    return z52_ptp_host_safe_write(va, width, v);
#else
    if (width == 1u) {
        return z52_ptp_safe_write8(va, src[0]);
    } else if (width == 2u) {
        uint16_t v = 0u;
        ptp_memcpy(&v, src, 2u);
        return z52_ptp_safe_write16(va, v);
    } else if (width == 4u) {
        uint32_t v = 0u;
        ptp_memcpy(&v, src, 4u);
        return z52_ptp_safe_write32(va, v);
    } else {
        uint64_t v = 0ULL;
        ptp_memcpy(&v, src, 8u);
        return z52_ptp_safe_write64(va, v);
    }
#endif
}

static void ptp_translate_va(uint64_t va, uint32_t is_write, fxp2_translate_resp_t *out) {
#ifdef Z52_PTP_HOST_TEST
    z52_ptp_host_translate(va, is_write, out);
    out->is_flash = (uint32_t)z52_ptp_is_flash_addr(va, out->pa);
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

    out->va = va;
    out->par_el1 = par;
    out->fault = (uint32_t)(par & 1ULL);
    if (out->fault == 0u) {
        out->pa = (par & 0x0000FFFFFFFFF000ULL) | (va & 0xFFFULL);
        out->attr = (uint32_t)((par >> 56) & 0xFFULL);
        /* ARMv8 MAIR_EL1: upper nibble 0x0 => Device memory (nGnRnE/nGnRE/nGRE/GRE) */
        out->is_device = ((out->attr & 0xF0u) == 0u) ? 1u : 0u;
    } else {
        out->pa = 0ULL;
        out->attr = 0u;
        out->is_device = 0u;
    }
    out->is_flash = (uint32_t)z52_ptp_is_flash_addr(va, out->pa);
#endif
}

static void ptp_read_sysregs(fxp2_sysregs_resp_t *out) {
#ifdef Z52_PTP_HOST_TEST
    z52_ptp_host_read_sysregs(out);
#else
    __asm__ volatile("mrs %0, CurrentEL"       : "=r"(out->current_el));
    __asm__ volatile("mrs %0, sctlr_el1"       : "=r"(out->sctlr_el1));
    __asm__ volatile("mrs %0, tcr_el1"         : "=r"(out->tcr_el1));
    __asm__ volatile("mrs %0, ttbr0_el1"       : "=r"(out->ttbr0_el1));
    __asm__ volatile("mrs %0, ttbr1_el1"       : "=r"(out->ttbr1_el1));
    __asm__ volatile("mrs %0, mair_el1"        : "=r"(out->mair_el1));
    __asm__ volatile("mrs %0, vbar_el1"        : "=r"(out->vbar_el1));
    __asm__ volatile("mrs %0, midr_el1"        : "=r"(out->midr_el1));
    __asm__ volatile("mrs %0, mpidr_el1"       : "=r"(out->mpidr_el1));
    __asm__ volatile("mrs %0, tpidr_el1"       : "=r"(out->tpidr_el1));
    __asm__ volatile("mrs %0, id_aa64dfr0_el1" : "=r"(out->id_aa64dfr0_el1));
    __asm__ volatile("mrs %0, oslsr_el1"       : "=r"(out->oslsr_el1));
#endif
}

static void ptp_dcache_clean_range(uint64_t va, uint32_t len) {
#ifdef Z52_PTP_HOST_TEST
    z52_ptp_host_dcache_clean(va, len);
#else
    uint64_t ctr = 0ULL;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uint64_t dline = 4ULL << ((ctr >> 16) & 0xFu);
    if (dline == 0ULL) dline = 64ULL;
    uint64_t p = va & ~(dline - 1ULL);
    uint64_t end = va + (uint64_t)len;
    while (p < end) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
        p += dline;
    }
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

/* ---- FXP2 Memory, Sysregs, Native Call, and Crash Dump Handlers ---- */

uint32_t z52_ptp_exec_sysregs(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    fxp2_sysregs_resp_t resp;
    ptp_memzero(&resp, sizeof(resp));
    ptp_read_sysregs(&resp);
    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_translate(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    if (st->req_len < sizeof(fxp2_translate_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_translate_req_t req;
    ptp_memcpy(&req, st->req_buf, sizeof(req));
    fxp2_translate_resp_t resp;
    ptp_memzero(&resp, sizeof(resp));
    ptp_translate_va(req.va, req.write_check ? 1u : 0u, &resp);
    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_mem_read(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    if (st->req_len < sizeof(fxp2_mem_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_mem_req_t req;
    ptp_memcpy(&req, st->req_buf, sizeof(req));
    if (!ptp_valid_width(req.width)) {
        return FXP2_ST_ERR_WIDTH;
    }
    if (req.len == 0u || req.len > FXP2_MAX_MEM_READ) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if ((req.va & (uint64_t)(req.width - 1u)) != 0ULL || (req.len & (req.width - 1u)) != 0u) {
        return FXP2_ST_ERR_ALIGN;
    }
    uint64_t end_va = req.va + (uint64_t)req.len;
    if (end_va < req.va) {
        return FXP2_ST_ERR_OVERFLOW;
    }

    /* Ensure VBAR_EL1 Data Abort recovery is active on this core before probing memory */
    z52_ptp_vbar_ensure_local();

    /* Validate every 4 KiB page spanned by [va, va + len) unless explicitly bypassed for fault testing */
    if ((req.flags & FXP2_MEM_FLAG_BYPASS_TRANSLATE) == 0u) {
        uint64_t page = req.va & ~0xFFFULL;
        uint64_t last_page = (end_va - 1ULL) & ~0xFFFULL;
        for (;;) {
            fxp2_translate_resp_t tr;
            ptp_memzero(&tr, sizeof(tr));
            ptp_translate_va(page, 0u, &tr);
            if (tr.fault != 0u) {
                return FXP2_ST_ERR_FAULT;
            }
            if (tr.is_device && req.width == 1u && (req.flags & FXP2_MEM_FLAG_ALLOW_DEV8) == 0u) {
                return FXP2_ST_ERR_DEVICE_FORBID;
            }
            if (page == last_page) break;
            page += 0x1000ULL;
        }
    }

    uint32_t off = 0u;
    while (off < req.len) {
        if (ptp_safe_read_unit(req.va + (uint64_t)off, req.width, st->resp_buf + off) != 0) {
            *out_len = 0u;
            return FXP2_ST_ERR_FAULT;
        }
        off += req.width;
    }
    *out_len = req.len;
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_mem_write(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    if (st->req_len < sizeof(fxp2_mem_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_mem_req_t req;
    ptp_memcpy(&req, st->req_buf, sizeof(req));
    if (!ptp_valid_width(req.width)) {
        return FXP2_ST_ERR_WIDTH;
    }
    if (req.len == 0u || req.len > FXP2_MAX_MEM_WRITE) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if (st->req_len != (uint32_t)sizeof(fxp2_mem_req_t) + req.len) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    if ((req.va & (uint64_t)(req.width - 1u)) != 0ULL || (req.len & (req.width - 1u)) != 0u) {
        return FXP2_ST_ERR_ALIGN;
    }
    uint64_t end_va = req.va + (uint64_t)req.len;
    if (end_va < req.va) {
        return FXP2_ST_ERR_OVERFLOW;
    }

    int any_normal = 0;
    uint64_t page = req.va & ~0xFFFULL;
    uint64_t last_page = (end_va - 1ULL) & ~0xFFFULL;
    for (;;) {
        /* Hard-forbid ANY Flash/NOR/NAND/BootROM VA BEFORE translation (even if mapped RO) */
        if (ptp_addr_in_flash(page)) {
            return FXP2_ST_ERR_FLASH_FORBIDDEN;
        }
        fxp2_translate_resp_t tr;
        ptp_memzero(&tr, sizeof(tr));
        ptp_translate_va(page, 1u, &tr);
        if (tr.fault != 0u) {
            return FXP2_ST_ERR_FAULT;
        }
        /* Also hard-forbid any VA whose translated PA lands in Flash/NOR/NAND/BootROM */
        if (tr.is_flash != 0u || z52_ptp_is_flash_addr(page, tr.pa)) {
            return FXP2_ST_ERR_FLASH_FORBIDDEN;
        }
        if (tr.is_device) {
            if (req.width == 1u || (req.flags & FXP2_MEM_FLAG_ALLOW_DEV_WRITE) == 0u) {
                return FXP2_ST_ERR_DEVICE_FORBID;
            }
        } else {
            any_normal = 1;
        }
        if (page == last_page) break;
        page += 0x1000ULL;
    }

    z52_ptp_vbar_ensure_local();

    const uint8_t *src = st->req_buf + sizeof(fxp2_mem_req_t);
    uint32_t off = 0u;
    while (off < req.len) {
        if (ptp_safe_write_unit(req.va + (uint64_t)off, req.width, src + off) != 0) {
            return FXP2_ST_ERR_FAULT;
        }
        off += req.width;
    }

#ifndef Z52_PTP_HOST_TEST
    __asm__ volatile("dsb sy" ::: "memory");
#endif
    if (any_normal && (req.flags & FXP2_MEM_FLAG_DC_CLEAN) != 0u) {
        ptp_dcache_clean_range(req.va, req.len);
    }
    return FXP2_ST_OK;
}

typedef uint64_t (*ptp_native_fn_t)(
    uint64_t, uint64_t, uint64_t, uint64_t,
    uint64_t, uint64_t, uint64_t, uint64_t);

uint32_t z52_ptp_exec_native_call(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    *out_len = 0u;
    if (!ptp_write_is_authorized(st, st->req_session)) {
        return FXP2_ST_ERR_READ_ONLY;
    }
    if (st->req_len < sizeof(fxp2_call_req_t)) {
        return FXP2_ST_ERR_BAD_ARG;
    }
    fxp2_call_req_t req;
    ptp_memcpy(&req, st->req_buf, sizeof(req));
    if (req.fn_va == 0ULL || (req.fn_va & 3ULL) != 0ULL) {
        return FXP2_ST_ERR_ALIGN;
    }
    fxp2_translate_resp_t tr;
    ptp_memzero(&tr, sizeof(tr));
    ptp_translate_va(req.fn_va, 0u, &tr);
    if (tr.fault != 0u) {
        return FXP2_ST_ERR_FAULT;
    }

    ptp_native_fn_t fn = (ptp_native_fn_t)(uintptr_t)req.fn_va;
    fxp2_call_resp_t resp;
    resp.ret_x0 = fn(
        req.args[0], req.args[1], req.args[2], req.args[3],
        req.args[4], req.args[5], req.args[6], req.args[7]);
    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

uint32_t z52_ptp_exec_crash_dump(z52_ptp_debug_ram_t *st, uint32_t *out_len) {
    uint32_t req_flags = 0u;
    if (st->req_len >= sizeof(fxp2_crash_dump_req_t)) {
        fxp2_crash_dump_req_t req;
        ptp_memcpy(&req, st->req_buf, sizeof(req));
        req_flags = req.flags;
    }

    z52_ptp_blackbox_t *bb = ptp_bb();
    fxp2_crash_dump_resp_t resp;
    ptp_memzero(&resp, sizeof(resp));

    resp.magic = bb->magic;
    resp.version = bb->version;
    resp.vbar_installed_mask = __atomic_load_n(&bb->vbar_installed_mask, __ATOMIC_ACQUIRE);
    resp.crash_valid = bb->crash_valid;
    resp.crash_count = bb->crash_count;
    resp.crash_cpu = bb->crash_cpu;
    resp.stack_valid = (bb->stack_valid <= 512u) ? bb->stack_valid : 0u;
    resp.vbar_active_va = bb->vbar_active_va;

    uint32_t fault_total = 0u;
    for (uint32_t i = 0u; i < 4u; i++) {
        uint32_t c = bb->cpu_fault[i].fault_count;
        fault_total += c;
        if (c > 0u) {
            resp.last_fault_esr = bb->cpu_fault[i].fault_esr;
            resp.last_fault_far = bb->cpu_fault[i].fault_far;
            resp.last_fault_elr = bb->cpu_fault[i].fault_elr;
        }
    }
    resp.probe_fault_total = fault_total;

    resp.esr_el1 = bb->esr_el1;
    resp.far_el1 = bb->far_el1;
    resp.elr_el1 = bb->elr_el1;
    resp.spsr_el1 = bb->spsr_el1;
    resp.sp = bb->sp;
    resp.tpidr_el1 = bb->tpidr_el1;
    ptp_memcpy(resp.regs, bb->regs, sizeof(resp.regs));
    if (resp.stack_valid > 0u) {
        ptp_memcpy(resp.stack_dump, bb->stack_dump, resp.stack_valid);
    }

    if ((req_flags & FXP2_CRASH_DUMP_FLAG_CLEAR) != 0u) {
        bb->crash_valid = 0u;
        bb->stack_valid = 0u;
        for (uint32_t i = 0u; i < 4u; i++) {
            bb->cpu_fault[i].fault_count = 0u;
            bb->cpu_fault[i].fault_esr = 0ULL;
            bb->cpu_fault[i].fault_far = 0ULL;
            bb->cpu_fault[i].fault_elr = 0ULL;
        }
    }

    ptp_memcpy(st->resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp);
    return FXP2_ST_OK;
}

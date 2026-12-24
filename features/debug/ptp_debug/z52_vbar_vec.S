/*
 * Nikon Z5 II (C1.20) `--profile debug` VBAR_EL1 Exception Wrapper Table,
 * Safe Memory Probe Leaves, and Double-Fault-Safe Crash Blackbox.
 *
 * Pure-RO (.text.vbar + .text; data=0 B, bss=0 B).
 *
 * Vector table contract (ARMv8-A EL1):
 *   - Strictly 2 KiB (0x800) aligned in `.text.vbar`.
 *   - All 16 slots at exact 0x80-byte spacing (0x000..0x780).
 *   - 12 unintercepted slots branch directly to stock VBAR_EL1 (stock_vbar_va + offset)
 *     with ZERO register or flag pollution (single `b fw_vbar_slot_<off>` instruction).
 *   - Slots +0x000 (EL1t SP_EL0 Sync) and +0x200 (EL1h SP_EL1 Sync):
 *       1) Uses TPIDR_EL0 / TPIDRRO_EL0 (verified 0 MSR/MRS in stock C1.20 ROM) +
 *          per-CPU scratch in Blackbox RAM (+0xE00 + cpu_id*64) -> zero stack touch.
 *       2) Fast path: ONLY when ELR_EL1 is strictly in [z52_ptp_probe_start, z52_ptp_probe_end)
 *          AND ESR_EL1.EC == 0x25 (Data Abort, current EL), records per-CPU fault
 *          ESR/FAR/ELR/count and redirects ELR_EL1 -> z52_ptp_probe_fault_recover -> eret.
 *       3) Slow path (unexpected crash): guarded by per-CPU `in_dump` against double-fault,
 *          records ESR/FAR/ELR/SPSR/SP/TPIDR_EL1/x0..x30 and (after checking alignment +
 *          AT S1E1R Normal-memory mapping for both sp and sp+511) copies top 512 B of stack,
 *          then restores all registers losslessly and branches to stock VBAR_EL1 (fw_vbar_slot_000 / fw_vbar_slot_200).
 */

    .section .text.vbar, "ax", @progbits
    .balign 2048
    .global z52_ptp_vbar_table
z52_ptp_vbar_table:
    /* ---- Current EL with SP0 (0x000..0x180) ---- */
    .balign 128
    b    z52_ptp_vbar_sync_common /* +0x000: Synchronous (EL1t tasks, SP_EL0) */
    .balign 128
    b    z52_ptp_vbar_irq_common  /* +0x080: IRQ (EL1t -> WP 3-core sync & SPSR.D=0) */
    .balign 128
    b    fw_vbar_slot_100         /* +0x100: FIQ */
    .balign 128
    b    fw_vbar_slot_180         /* +0x180: SError */

    /* ---- Current EL with SPx (0x200..0x380) ---- */
    .balign 128
    b    z52_ptp_vbar_sync_common /* +0x200: Synchronous (EL1h kernel/ISR, SP_EL1) */
    .balign 128
    b    z52_ptp_vbar_irq_common  /* +0x280: IRQ (EL1h -> WP 3-core sync & SPSR.D=0) */
    .balign 128
    b    fw_vbar_slot_300         /* +0x300: FIQ */
    .balign 128
    b    fw_vbar_slot_380         /* +0x380: SError */

    /* ---- Lower EL using AArch64 (0x400..0x580) ---- */
    .balign 128
    b    fw_vbar_slot_400         /* +0x400: Synchronous */
    .balign 128
    b    fw_vbar_slot_480         /* +0x480: IRQ */
    .balign 128
    b    fw_vbar_slot_500         /* +0x500: FIQ */
    .balign 128
    b    fw_vbar_slot_580         /* +0x580: SError */

    /* ---- Lower EL using AArch32 (0x600..0x780) ---- */
    .balign 128
    b    fw_vbar_slot_600         /* +0x600: Synchronous */
    .balign 128
    b    fw_vbar_slot_680         /* +0x680: IRQ */
    .balign 128
    b    fw_vbar_slot_700         /* +0x700: FIQ */
    .balign 128
    b    fw_vbar_slot_780         /* +0x780: SError */
    .balign 128                   /* Total vector table size == 0x800 (2048 B) */

    .section .text, "ax", @progbits
    .balign 16
    .global z52_ptp_vbar_code_start
z52_ptp_vbar_code_start:

/*
 * Stage 3C Multi-Core Watchpoint Sync & Stock-Task PSTATE.D=0 Unmask IRQ Wrapper.
 *
 * Fast path (watchpoints inactive & this core already synced): ~10 insns -> stock IRQ.
 * Active/unsynced path (zero stack touch, zero FP/SIMD, lossless x0..x30):
 *   1) If (wp_ctrl.synced_cpu_mask & (1 << cpu_id)) == 0, programs local DBGWVR0..3,
 *      DBGWCR0..3, OSLAR_EL1=0, and MDSCR_EL1.MDE/KDE directly on this core (no
 *      fw_mig_tsk needed -> syncs all 3 EXPEED 7 cores within 1 tick IRQ!).
 *   2) If wp_ctrl.active_mask != 0, clears SPSR_EL1.D (bit 9) of the interrupted
 *      stock RTOS task so it will take EL1 hardware watchpoints upon IRQ return.
 */
z52_ptp_vbar_irq_common:
    msr  tpidr_el0, x0
    msr  tpidrro_el0, x1

    adrp x1, z52_ptp_bb_va_const
    ldr  x1, [x1, :lo12:z52_ptp_bb_va_const]
    mrs  x0, mpidr_el1
    and  x0, x0, #3               /* cpu_id in 0..3 */
    add  x1, x1, #0xE00
    add  x1, x1, x0, lsl #6       /* x1 = &bb->cpu_scratch[cpu_id] */
    stp  x2, x3, [x1, #0x00]
    stp  x4, x5, [x1, #0x10]

    adrp x4, z52_ptp_bb_va_const
    ldr  x4, [x4, :lo12:z52_ptp_bb_va_const]
    add  x4, x4, #0xC00           /* x4 = &bb->wp_ctrl */
    ldar w2, [x4]                 /* wp_ctrl.active_mask */
    add  x5, x4, #0x0C
    ldar w3, [x5]                 /* wp_ctrl.config_gen */
    add  x5, x4, #0xD0
    add  x5, x5, x0, lsl #2       /* &wp_ctrl.cpu_synced_gen[cpu_id] */
    ldr  w5, [x5]
    cmp  w3, w5
    b.eq .L_irq_check_d

    /* Slow path (once per core per config_gen change): sync local DBGWVR/DBGWCR/MDSCR.
     * Uses monotonic config_gen -> zero lost-update race even if CPU0 bumps config_gen
     * concurrently while this core is programming registers! */
    stp  x6, x7, [x1, #0x30]
    mov  w5, w3                   /* save snapshot gen in w5 across slot programming */

    msr  oslar_el1, xzr
    isb
    msr  dbgwcr0_el1, xzr
    msr  dbgwcr1_el1, xzr
    msr  dbgwcr2_el1, xzr
    msr  dbgwcr3_el1, xzr
    msr  dbgbcr0_el1, xzr
    msr  dbgbcr1_el1, xzr
    msr  dbgbcr2_el1, xzr
    msr  dbgbcr3_el1, xzr
    msr  dbgbcr4_el1, xzr
    msr  dbgbcr5_el1, xzr
    isb

    add  x6, x4, #0x50            /* x6 = &wp_ctrl.slots[0] (stride 32 B) */
    mov  w7, #0                   /* w7 = OR of enabled WCRs/BCRs (any_en) */

    /* Watchpoint Slot 0..3 */
    ldr  x2, [x6, #0x08]          /* wvr */
    msr  dbgwvr0_el1, x2
    ldr  w3, [x6, #0x1C]          /* enabled */
    ldr  w2, [x6, #0x10]          /* wcr */
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgwcr0_el1, x2

    ldr  x2, [x6, #0x28]
    msr  dbgwvr1_el1, x2
    ldr  w3, [x6, #0x3C]
    ldr  w2, [x6, #0x30]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgwcr1_el1, x2

    ldr  x2, [x6, #0x48]
    msr  dbgwvr2_el1, x2
    ldr  w3, [x6, #0x5C]
    ldr  w2, [x6, #0x50]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgwcr2_el1, x2

    ldr  x2, [x6, #0x68]
    msr  dbgwvr3_el1, x2
    ldr  w3, [x6, #0x7C]
    ldr  w2, [x6, #0x70]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgwcr3_el1, x2

    /* Hardware Execution Breakpoint Slot 0..5 (bb + 0xD00 == x4 + 0x100, stride 16 B) */
    add  x6, x4, #0x100
    ldr  x2, [x6, #0x00]
    msr  dbgbvr0_el1, x2
    ldr  w3, [x6, #0x0C]
    ldr  w2, [x6, #0x08]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr0_el1, x2

    ldr  x2, [x6, #0x10]
    msr  dbgbvr1_el1, x2
    ldr  w3, [x6, #0x1C]
    ldr  w2, [x6, #0x18]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr1_el1, x2

    ldr  x2, [x6, #0x20]
    msr  dbgbvr2_el1, x2
    ldr  w3, [x6, #0x2C]
    ldr  w2, [x6, #0x28]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr2_el1, x2

    ldr  x2, [x6, #0x30]
    msr  dbgbvr3_el1, x2
    ldr  w3, [x6, #0x3C]
    ldr  w2, [x6, #0x38]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr3_el1, x2

    ldr  x2, [x6, #0x40]
    msr  dbgbvr4_el1, x2
    ldr  w3, [x6, #0x4C]
    ldr  w2, [x6, #0x48]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr4_el1, x2

    ldr  x2, [x6, #0x50]
    msr  dbgbvr5_el1, x2
    ldr  w3, [x6, #0x5C]
    ldr  w2, [x6, #0x58]
    cmp  w3, #0
    csel w2, w2, wzr, ne
    orr  w7, w7, w2
    msr  dbgbcr5_el1, x2
    isb

    mrs  x2, mdscr_el1
    bic  x2, x2, #1               /* SS = 0 */
    cbz  w7, .L_irq_disarm_mde
    orr  x2, x2, #(1 << 15)       /* MDE = 1 */
    orr  x2, x2, #(1 << 13)       /* KDE = 1 */
    b    .L_irq_set_mdscr
.L_irq_disarm_mde:
    bic  x2, x2, #(1 << 15)       /* MDE = 0 */
    add  x6, x4, #0x10
    add  x6, x6, x0, lsl #4       /* &wp_ctrl.cpu_step[cpu_id] */
    stlr wzr, [x6]                /* active = 0 */
.L_irq_set_mdscr:
    msr  mdscr_el1, x2
    isb

    /* Publish cpu_synced_gen[cpu_id] = snapshot gen (w5) with release semantics */
    add  x6, x4, #0xD0
    add  x6, x6, x0, lsl #2
    stlr w5, [x6]

    ldp  x6, x7, [x1, #0x30]
    ldar w2, [x4]                 /* reload active_mask */

.L_irq_check_d:
    /* M8: If any watchpoint is active AND we interrupted an EL1t RTOS task
     * (SPSR_EL1.M[0] == 0, never EL1h kernel/ISR), clear SPSR_EL1.D (bit 9). */
    cbz  w2, .L_irq_forward
    mrs  x3, spsr_el1
    tbnz x3, #0, .L_irq_forward
    bic  x3, x3, #(1 << 9)
    msr  spsr_el1, x3

.L_irq_forward:
    mrs  x2, spsr_el1
    tbnz x2, #0, .L_irq_fwd_spx
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    b    fw_vbar_slot_080         /* EL1t (+0x080) stock IRQ handler */
.L_irq_fwd_spx:
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    b    fw_vbar_slot_280         /* EL1h (+0x280) stock IRQ handler */

/*
 * Current EL Synchronous handler (shared by +0x000 EL1t and +0x200 EL1h).
 * Never touches SP before validating SP alignment and page-table mapping.
 */
z52_ptp_vbar_sync_common:
    msr  tpidr_el0, x0
    msr  tpidrro_el0, x1

    adrp x1, z52_ptp_bb_va_const
    ldr  x1, [x1, :lo12:z52_ptp_bb_va_const]
    mrs  x0, mpidr_el1
    and  x0, x0, #3               /* cpu_id in 0..3 */
    add  x1, x1, #0xE00
    add  x1, x1, x0, lsl #6       /* x1 = &bb->cpu_scratch[cpu_id] */

    stp  x2, x3, [x1, #0x00]
    stp  x4, x5, [x1, #0x10]

    /* Fast path 1: check ELR_EL1 in [z52_ptp_probe_start, z52_ptp_probe_end) */
    mrs  x2, elr_el1
    adrp x3, z52_ptp_probe_start
    add  x3, x3, :lo12:z52_ptp_probe_start
    adrp x4, z52_ptp_probe_end
    add  x4, x4, :lo12:z52_ptp_probe_end
    cmp  x2, x3
    b.lo .L_check_wp_or_step
    cmp  x2, x4
    b.hs .L_check_wp_or_step

    /* Verify ESR_EL1.EC == 0x25 (Data Abort taken without change in EL) */
    mrs  x3, esr_el1
    lsr  x4, x3, #26
    and  x4, x4, #0x3F
    cmp  x4, #0x25
    b.ne .L_check_wp_or_step

    /* Record per-CPU probe fault ESR / FAR / ELR / fault_count++ */
    adrp x4, z52_ptp_bb_va_const
    ldr  x4, [x4, :lo12:z52_ptp_bb_va_const]
    add  x4, x4, #0x360           /* &bb->cpu_fault[0] */
    add  x4, x4, x0, lsl #5       /* &bb->cpu_fault[cpu_id] */
    mrs  x5, far_el1
    stp  x3, x5, [x4, #0x00]      /* fault_esr, fault_far */
    str  x2, [x4, #0x10]          /* fault_elr */
    ldr  w5, [x4, #0x18]
    add  w5, w5, #1
    str  w5, [x4, #0x18]          /* fault_count++ */

    /* Redirect ELR_EL1 to leaf recovery stub and return via eret */
    adrp x2, z52_ptp_probe_fault_recover
    add  x2, x2, :lo12:z52_ptp_probe_fault_recover
    msr  elr_el1, x2

    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    eret

/*
 * Fast path 2 & 3 (Stage 3C): Non-Halting Hardware Watchpoint (EC=0x35) &
 * Single-Step Re-Arm (EC=0x33). Zero stack touch, zero FP/SIMD regs, lossless GPRs.
 */
.L_check_wp_or_step:
    mrs  x3, esr_el1
    lsr  x4, x3, #26
    and  x4, x4, #0x3F
    cmp  x4, #0x35                /* Watchpoint taken without change in EL */
    b.eq .L_handle_watchpoint
    cmp  x4, #0x31                /* Hardware Breakpoint taken without change in EL */
    b.eq .L_handle_watchpoint
    cmp  x4, #0x33                /* Software Step taken without change in EL */
    b.eq .L_handle_sw_step
    b    .L_not_probe

.L_handle_watchpoint:
    adrp x4, z52_ptp_bb_va_const
    ldr  x4, [x4, :lo12:z52_ptp_bb_va_const]
    add  x5, x4, #0xC00           /* x5 = &bb->wp_ctrl */
    ldar w2, [x5, #0x00]          /* wp_ctrl.active_mask (WP bits 0..3 | BP bits 4..9) */
    cbnz w2, .L_wp_is_active

    /* C1 SMP-safe self-disarm: if active_mask == 0 while MDE is still set on this
     * core, disarm local DBGWCR0..3, DBGBCR0..5 & MDE cleanly and eret. */
    mrs  x2, mdscr_el1
    tbz  x2, #15, .L_not_probe
    msr  dbgwcr0_el1, xzr
    msr  dbgwcr1_el1, xzr
    msr  dbgwcr2_el1, xzr
    msr  dbgwcr3_el1, xzr
    msr  dbgbcr0_el1, xzr
    msr  dbgbcr1_el1, xzr
    msr  dbgbcr2_el1, xzr
    msr  dbgbcr3_el1, xzr
    msr  dbgbcr4_el1, xzr
    msr  dbgbcr5_el1, xzr
    bic  x2, x2, #(1 << 15)       /* MDE = 0 */
    bic  x2, x2, #1               /* SS  = 0 */
    msr  mdscr_el1, x2
    isb
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    eret

.L_wp_is_active:
    stp  x6, x7, [x1, #0x30]

    /* Atomic hit_seq++ (ldxr/stxr on wp_ctrl.hit_seq @ +0x04) */
    add  x6, x5, #0x04
.L_wp_seq_retry:
    ldaxr w2, [x6]
    add   w2, w2, #1
    stlxr w7, w2, [x6]
    cbnz  w7, .L_wp_seq_retry

    /* Hit filter: COUNT_ONLY (bit 1) or hit_seq <= skip_hits -> skip ring & snap capture */
    ldr  w7, [x5, #0xE4]          /* wp_ctrl.filter_flags */
    tbnz w7, #1, .L_wp_skip_snap  /* COUNT_ONLY: count in hit_seq only */
    ldr  w6, [x5, #0xE8]          /* wp_ctrl.skip_hits */
    cbz  w6, .L_wp_do_capture
    cmp  w2, w6
    b.ls .L_wp_skip_snap          /* hit_seq <= skip_hits: skip ring & snap */
.L_wp_do_capture:
    add  x6, x5, #0xEC
.L_wp_cap_retry:
    ldaxr w7, [x6]
    add   w7, w7, #1
    stlxr w5, w7, [x6]
    cbnz  w5, .L_wp_cap_retry
    add  x5, x4, #0xC00

    /* Write 64-byte z52_ptp_wp_hit_t at bb + 0x400 + ((seq - 1) & 31) * 64 */
    sub  w7, w2, #1
    and  w7, w7, #31
    add  x6, x4, #0x400
    add  x6, x6, x7, lsl #6       /* x6 = &bb->wp_hits[idx] */

    str  wzr, [x6, #0x00]         /* clear seq while populating */
    dmb  ishst                    /* H6: ensure seq=0 is visible before payload writes */
    str  w0,  [x6, #0x04]         /* cpu_id */
    mrs  x7, cntpct_el0
    str  x7,  [x6, #0x08]         /* cntpct_el0 */
    mrs  x7, elr_el1
    str  x7,  [x6, #0x10]         /* elr_el1 (exact PC) */
    /* For EC=0x31 (Breakpoint), FAR_EL1 is UNKNOWN -> record elr_el1 in far_el1 */
    lsr  x5, x3, #26
    and  x5, x5, #0x3F
    cmp  x5, #0x31
    b.eq .L_wp_far_is_elr
    mrs  x7, far_el1
.L_wp_far_is_elr:
    stp  x7, x3, [x6, #0x18]      /* far_el1, esr_el1 */
    mrs  x7, tpidr_el1
    stp  x7, x30, [x6, #0x28]     /* tpidr_el1, lr */
    mrs  x7, tpidr_el0            /* original x0 */
    str  x7,  [x6, #0x38]         /* x0 */
    stlr w2,  [x6, #0x00]         /* publish seq with release semantics */

    /* Non-blocking try-lock to capture full 320-byte GPR snapshot at bb + 0x1000 */
    add   x5, x4, #0xC00
    add   x6, x5, #0xE0           /* &wp_ctrl.snap_lock */
    ldaxr w7, [x6]
    cbnz  w7, .L_wp_skip_snap
    mov   w7, #1
    stlxr w5, w7, [x6]            /* status in w5, value in w7 (distinct regs) */
    cbnz  w5, .L_wp_skip_snap_reload

    add  x6, x4, #0x1000          /* x6 = &bb->hit_snap */
    str  wzr, [x6, #0x00]         /* seqlock = 0 while writing */
    dmb  ishst
    str  w0,  [x6, #0x04]         /* cpu_id */
    mrs  x7, cntpct_el0
    str  x7,  [x6, #0x08]         /* cntpct_el0 */
    mrs  x7, elr_el1
    str  x7,  [x6, #0x10]         /* elr_el1 */
    lsr  x5, x3, #26
    and  x5, x5, #0x3F
    cmp  x5, #0x31
    b.eq .L_snap_far_is_elr
    mrs  x7, far_el1
.L_snap_far_is_elr:
    stp  x7, x3, [x6, #0x18]      /* far_el1, esr_el1 */
    mrs  x7, spsr_el1
    tbnz x7, #0, .L_snap_sp_el1
    mrs  x5, sp_el0
    b    .L_snap_sp_got
.L_snap_sp_el1:
    mov  x5, sp
.L_snap_sp_got:
    stp  x7, x5, [x6, #0x28]      /* spsr_el1, sp */
    mrs  x7, tpidr_el1
    str  x7,  [x6, #0x38]         /* tpidr_el1 */

    /* Save exact pre-exception x0..x30 into hit_snap.regs[0..30] (+0x40..+0x137) */
    mrs  x5, tpidr_el0
    mrs  x7, tpidrro_el0
    stp  x5, x7, [x6, #0x40]      /* x0, x1 */
    ldp  x5, x7, [x1, #0x00]
    stp  x5, x7, [x6, #0x50]      /* x2, x3 */
    ldp  x5, x7, [x1, #0x10]
    stp  x5, x7, [x6, #0x60]      /* x4, x5 */
    ldp  x5, x7, [x1, #0x30]
    stp  x5, x7, [x6, #0x70]      /* x6, x7 */
    stp  x8,  x9,  [x6, #0x80]
    stp  x10, x11, [x6, #0x90]
    stp  x12, x13, [x6, #0xA0]
    stp  x14, x15, [x6, #0xB0]
    stp  x16, x17, [x6, #0xC0]
    stp  x18, x19, [x6, #0xD0]
    stp  x20, x21, [x6, #0xE0]
    stp  x22, x23, [x6, #0xF0]
    stp  x24, x25, [x6, #0x100]
    stp  x26, x27, [x6, #0x110]
    stp  x28, x29, [x6, #0x120]
    str  x30, [x6, #0x130]
    stlr w2,  [x6, #0x00]         /* publish hit_snap.seq with release semantics */

    add  x5, x4, #0xC00
    add  x6, x5, #0xE0
    stlr wzr, [x6]                /* release snap_lock */

    /* ONCE mode (filter_flags bit 0): immediately disarm HW debug on this core and clear active_mask */
    ldr  w7, [x5, #0xE4]
    tbz  w7, #0, .L_wp_skip_snap
    stlr wzr, [x5, #0x00]         /* active_mask = 0 (other cores self-disarm on next hit/IRQ) */
    msr  dbgwcr0_el1, xzr
    msr  dbgwcr1_el1, xzr
    msr  dbgwcr2_el1, xzr
    msr  dbgwcr3_el1, xzr
    msr  dbgbcr0_el1, xzr
    msr  dbgbcr1_el1, xzr
    msr  dbgbcr2_el1, xzr
    msr  dbgbcr3_el1, xzr
    msr  dbgbcr4_el1, xzr
    msr  dbgbcr5_el1, xzr
    mrs  x2, mdscr_el1
    bic  x2, x2, #(1 << 15)       /* MDE = 0 */
    bic  x2, x2, #1               /* SS  = 0 */
    msr  mdscr_el1, x2
    isb
    ldp  x6, x7, [x1, #0x30]
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    eret
    b    .L_wp_skip_snap

.L_wp_skip_snap_reload:
    add  x5, x4, #0xC00
.L_wp_skip_snap:

    /* Mark per-CPU single-step state at &wp_ctrl.cpu_step[cpu_id] (+0x10 + cpu_id*16) */
    add  x6, x5, #0x10
    add  x6, x6, x0, lsl #4
    mrs  x7, spsr_el1
    str  x7, [x6, #0x08]          /* saved_spsr */
    mov  w2, #1
    stlr w2, [x6, #0x00]          /* active = 1 */

    /* Disable MDE (bit 15), enable SS (bit 0) + KDE (bit 13) in MDSCR_EL1 */
    mrs  x2, mdscr_el1
    bic  x2, x2, #(1 << 15)       /* MDE = 0 (allow the single watched insn to execute) */
    orr  x2, x2, #(1 << 13)       /* KDE = 1 */
    orr  x2, x2, #1               /* SS  = 1 */
    msr  mdscr_el1, x2
    isb

    /* Arm PSTATE.SS (bit 21), mask IRQ+FIQ (bits 7:6) for 1 insn, clear D (bit 9) in SPSR_EL1 */
    orr  x7, x7, #(1 << 21)       /* SPSR.SS = 1 */
    orr  x7, x7, #(3 << 6)        /* C4: SPSR.I=1 & SPSR.F=1 (no IRQ/FIQ during single-step) */
    bic  x7, x7, #(1 << 9)        /* SPSR.D  = 0 (allow Software Step exception) */
    msr  spsr_el1, x7

    ldp  x6, x7, [x1, #0x30]
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    eret

.L_handle_sw_step:
    adrp x4, z52_ptp_bb_va_const
    ldr  x4, [x4, :lo12:z52_ptp_bb_va_const]
    add  x5, x4, #0xC00           /* x5 = &bb->wp_ctrl */
    add  x3, x5, #0x10
    add  x3, x3, x0, lsl #4       /* x3 = &wp_ctrl.cpu_step[cpu_id] */
    ldar w2, [x3, #0x00]          /* cpu_step.active */
    cbz  w2, .L_not_probe

    /* Clear active & increment step_count */
    stlr wzr, [x3, #0x00]
    ldr  w2, [x3, #0x04]
    add  w2, w2, #1
    str  w2, [x3, #0x04]

    /* Clear MDSCR_EL1.SS (bit 0); re-arm MDE (bit 15) if wp_ctrl.active_mask != 0 */
    mrs  x2, mdscr_el1
    bic  x2, x2, #1               /* SS = 0 */
    ldar w4, [x5, #0x00]          /* wp_ctrl.active_mask */
    cbz  w4, .L_step_no_rearm
    orr  x2, x2, #(1 << 15)       /* MDE = 1 */
    orr  x2, x2, #(1 << 13)       /* KDE = 1 */
    b    .L_step_write_mdscr
.L_step_no_rearm:
    bic  x2, x2, #(1 << 15)
.L_step_write_mdscr:
    msr  mdscr_el1, x2
    isb

    /* Clear SPSR_EL1.SS (bit 21) and restore original IRQ+FIQ mask (bits 7:6) */
    mrs  x2, spsr_el1
    bic  x2, x2, #(1 << 21)       /* SPSR.SS = 0 */
    bic  x2, x2, #(3 << 6)        /* C4: clear synthetic I & F */
    ldr  x4, [x3, #0x08]          /* saved_spsr */
    and  x4, x4, #(3 << 6)        /* original I & F bits */
    orr  x2, x2, x4
    msr  spsr_el1, x2

    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    eret

.L_not_probe:
    /* C4: If a synchronous fault occurred on the single-stepped watched instruction,
     * unwind synthetic SS / I+F bits before recording crash blackbox & forwarding. */
    adrp x2, z52_ptp_bb_va_const
    ldr  x2, [x2, :lo12:z52_ptp_bb_va_const]
    add  x3, x2, #0xC10
    add  x3, x3, x0, lsl #4       /* &bb->wp_ctrl.cpu_step[cpu_id] */
    ldar w4, [x3, #0x00]
    cbz  w4, .L_not_probe_clean
    stlr wzr, [x3, #0x00]
    mrs  x4, mdscr_el1
    bic  x4, x4, #1               /* MDSCR.SS = 0 */
    bic  x4, x4, #(1 << 15)       /* MDSCR.MDE = 0 (avoid re-trigger inside stock handler) */
    msr  mdscr_el1, x4
    isb
    mrs  x4, spsr_el1
    bic  x4, x4, #(1 << 21)       /* SPSR.SS = 0 */
    bic  x4, x4, #(3 << 6)
    ldr  x5, [x3, #0x08]          /* saved_spsr */
    and  x5, x5, #(3 << 6)
    orr  x4, x4, x5
    msr  spsr_el1, x4
.L_not_probe_clean:
    /* Double-fault re-entrancy guard (per-CPU in_dump flag at scratch+0x28) */
    ldr  w2, [x1, #0x28]
    cbnz w2, .L_forward_stock
    mov  w2, #1
    str  w2, [x1, #0x28]

    stp  x6, x7, [x1, #0x30]

    adrp x2, z52_ptp_bb_va_const
    ldr  x2, [x2, :lo12:z52_ptp_bb_va_const]

    /* Write crash header */
    movz w3, #0x355A
    movk w3, #0x4242, lsl #16     /* "Z5BB" */
    str  w3, [x2, #0x00]
    mov  w3, #1
    str  w3, [x2, #0x04]          /* version = 1 */
    str  w3, [x2, #0x0C]          /* crash_valid = 1 */
    ldr  w3, [x2, #0x10]
    add  w3, w3, #1
    str  w3, [x2, #0x10]          /* crash_count++ */
    str  w0, [x2, #0x14]          /* crash_cpu */
    str  wzr, [x2, #0x18]         /* stack_valid = 0 */

    /* Save EL1 exception syndrome & context registers */
    mrs  x3, esr_el1
    mrs  x4, far_el1
    stp  x3, x4, [x2, #0x28]      /* esr_el1, far_el1 */
    mrs  x3, elr_el1
    mrs  x4, spsr_el1
    stp  x3, x4, [x2, #0x38]      /* elr_el1, spsr_el1 */
    /* Select crashing SP based on SPSR_EL1.M[0] (0=EL1t SP_EL0, 1=EL1h SP_EL1) */
    tbnz x4, #0, .L_sp_el1
    mrs  x3, sp_el0
    b    .L_sp_got
.L_sp_el1:
    mov  x3, sp
.L_sp_got:
    mrs  x4, tpidr_el1
    stp  x3, x4, [x2, #0x48]      /* sp, tpidr_el1 */

    /* Save exact pre-exception x0..x30 into bb->regs[0..30] (+0x60) */
    mrs  x4, tpidr_el0
    mrs  x5, tpidrro_el0
    stp  x4, x5, [x2, #0x60]      /* x0, x1 */
    ldp  x4, x5, [x1, #0x00]
    stp  x4, x5, [x2, #0x70]      /* x2, x3 */
    ldp  x4, x5, [x1, #0x10]
    stp  x4, x5, [x2, #0x80]      /* x4, x5 */
    ldp  x4, x5, [x1, #0x30]
    stp  x4, x5, [x2, #0x90]      /* x6, x7 */
    stp  x8,  x9,  [x2, #0xA0]
    stp  x10, x11, [x2, #0xB0]
    stp  x12, x13, [x2, #0xC0]
    stp  x14, x15, [x2, #0xD0]
    stp  x16, x17, [x2, #0xE0]
    stp  x18, x19, [x2, #0xF0]
    stp  x20, x21, [x2, #0x100]
    stp  x22, x23, [x2, #0x110]
    stp  x24, x25, [x2, #0x120]
    stp  x26, x27, [x2, #0x130]
    stp  x28, x29, [x2, #0x140]
    str  x30, [x2, #0x150]

    /* Safe stack top 512 B capture: check non-zero, 8B align, no wrap, AT S1E1R Normal */
    cbz  x3, .L_dump_done
    tst  x3, #7
    b.ne .L_dump_done
    adds x4, x3, #511
    b.cs .L_dump_done

    mrs  x5, par_el1
    str  x5, [x1, #0x20]

    at   s1e1r, x3
    isb
    mrs  x6, par_el1
    tbnz x6, #0, .L_restore_par_skip
    ubfx x7, x6, #56, #8
    tst  x7, #0xF0
    b.eq .L_restore_par_skip      /* Device memory -> do not read as stack */

    at   s1e1r, x4
    isb
    mrs  x6, par_el1
    tbnz x6, #0, .L_restore_par_skip
    ubfx x7, x6, #56, #8
    tst  x7, #0xF0
    b.eq .L_restore_par_skip

    ldr  x5, [x1, #0x20]
    msr  par_el1, x5
    isb

    add  x4, x2, #0x160           /* bb->stack_dump[0] */
    mov  w5, #64                  /* 64 * 8 B = 512 B */
.L_stk_copy_loop:
    ldr  x6, [x3], #8
    str  x6, [x4], #8
    subs w5, w5, #1
    b.ne .L_stk_copy_loop
    mov  w5, #512
    str  w5, [x2, #0x18]          /* stack_valid = 512 */
    b    .L_dump_done

.L_restore_par_skip:
    ldr  x5, [x1, #0x20]
    msr  par_el1, x5
    isb

.L_dump_done:
    dsb  sy
    ldp  x6, x7, [x1, #0x30]
    str  wzr, [x1, #0x28]         /* clear in_dump */

.L_forward_stock:
    mrs  x2, spsr_el1
    tbnz x2, #0, .L_fwd_spx
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    b    fw_vbar_slot_000         /* EL1t (+0x000) stock handler */
.L_fwd_spx:
    ldp  x4, x5, [x1, #0x10]
    ldp  x2, x3, [x1, #0x00]
    mrs  x1, tpidrro_el0
    mrs  x0, tpidr_el0
    b    fw_vbar_slot_200         /* EL1h (+0x200) stock handler */

/*
 * Safe EL1 Memory Probe Leaf Functions (never touch SP or x19..x30).
 * Return 0 on success, -1 if the single probe ldr/str triggers Data Abort (EC=0x25).
 */
    .balign 16
    .global z52_ptp_safe_read8
    .global z52_ptp_safe_read16
    .global z52_ptp_safe_read32
    .global z52_ptp_safe_read64
    .global z52_ptp_safe_write8
    .global z52_ptp_safe_write16
    .global z52_ptp_safe_write32
    .global z52_ptp_safe_write64
z52_ptp_safe_read8:
    b    .L_probe_r8
z52_ptp_safe_read16:
    b    .L_probe_r16
z52_ptp_safe_read32:
    b    .L_probe_r32
z52_ptp_safe_read64:
    b    .L_probe_r64
z52_ptp_safe_write8:
    b    .L_probe_w8
z52_ptp_safe_write16:
    b    .L_probe_w16
z52_ptp_safe_write32:
    b    .L_probe_w32
z52_ptp_safe_write64:
    b    .L_probe_w64

    .global z52_ptp_probe_start
    .global z52_ptp_probe_end
z52_ptp_probe_start:
.L_probe_r8:
    ldrb w2, [x0]
    b    .L_probe_r8_ok
.L_probe_r16:
    ldrh w2, [x0]
    b    .L_probe_r16_ok
.L_probe_r32:
    ldr  w2, [x0]
    b    .L_probe_r32_ok
.L_probe_r64:
    ldr  x2, [x0]
    b    .L_probe_r64_ok
.L_probe_w8:
    strb w1, [x0]
    b    .L_probe_w_ok
.L_probe_w16:
    strh w1, [x0]
    b    .L_probe_w_ok
.L_probe_w32:
    str  w1, [x0]
    b    .L_probe_w_ok
.L_probe_w64:
    str  x1, [x0]
    b    .L_probe_w_ok
z52_ptp_probe_end:

.L_probe_r8_ok:
    strb w2, [x1]
    mov  w0, #0
    ret
.L_probe_r16_ok:
    strh w2, [x1]
    mov  w0, #0
    ret
.L_probe_r32_ok:
    str  w2, [x1]
    mov  w0, #0
    ret
.L_probe_r64_ok:
    str  x2, [x1]
    mov  w0, #0
    ret
.L_probe_w_ok:
    mov  w0, #0
    ret

    .global z52_ptp_probe_fault_recover
z52_ptp_probe_fault_recover:
    mov  w0, #-1
    ret

    .global z52_ptp_vbar_end
z52_ptp_vbar_end:

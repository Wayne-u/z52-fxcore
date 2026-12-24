/*
 * Nikon Z5 II (C1.20) `--profile debug` Runtime Hot-Probe Read-Only Trampolines.
 *
 * Pure-RO (.text only; data=0 B, bss=0 B).
 *
 * Pre-allocates 16 generic trampoline entry points at exact 16-byte stride
 * (`z52_hp_tramp_base + idx * 16`). When a single 32-bit `B` or `BL` in System
 * DRAM `.text` is atomically patched to branch to slot `i`:
 *   1. Saves caller-saved GPRs x0..x18 plus x29/x30 (zero FP/SIMD usage in
 *      z52_hp_on_hit, which is compiled with +nofp+nosimd).
 *   2. Calls `uint64_t z52_hp_on_hit(uint32_t idx, const uint64_t *regs, uint64_t orig_sp)`
 *      which logs an EventTrace record and returns the original branch target VA in x0.
 *   3. Moves target VA into x16 (AAPCS64 IP0), restores x0..x15, x17, x18, x29, x30,
 *      restores SP, and tail-branches via `br x16`.
 *   4. Works identically for both `BL` (x30 holds callsite+4) and `B` (x30 holds caller LR).
 */

    .section .text, "ax", @progbits
    .balign 16
    .global z52_hp_tramp_base
z52_hp_tramp_base:
    .macro HP_SLOT idx
    .balign 16
    .global z52_hp_tramp_\idx
z52_hp_tramp_\idx:
    sub  sp, sp, #192
    stp  x0, x1, [sp, #0]
    mov  w0, #\idx
    b    z52_hp_tramp_common
    .endm

    HP_SLOT 0
    HP_SLOT 1
    HP_SLOT 2
    HP_SLOT 3
    HP_SLOT 4
    HP_SLOT 5
    HP_SLOT 6
    HP_SLOT 7
    HP_SLOT 8
    HP_SLOT 9
    HP_SLOT 10
    HP_SLOT 11
    HP_SLOT 12
    HP_SLOT 13
    HP_SLOT 14
    HP_SLOT 15

    .balign 16
z52_hp_tramp_common:
    /* sp already decremented by 192; [sp, #0..15] holds original x0, x1; w0 holds probe_idx */
    stp  x2,  x3,  [sp, #16]
    stp  x4,  x5,  [sp, #32]
    stp  x6,  x7,  [sp, #48]
    stp  x8,  x9,  [sp, #64]
    stp  x10, x11, [sp, #80]
    stp  x12, x13, [sp, #96]
    stp  x14, x15, [sp, #112]
    stp  x17, x18, [sp, #128]
    stp  x29, x30, [sp, #144]

    /* Set up frame record and call z52_hp_on_hit(probe_idx, saved_regs, orig_sp) */
    add  x29, sp, #144
    mov  x1, sp                   /* saved_regs pointer: regs[0..7] == x0..x7 */
    add  x2, sp, #192             /* orig_sp at callsite */
    bl   z52_hp_on_hit            /* returns orig_target VA in x0 */
    mov  x16, x0                  /* IP0 = orig_target VA */

    /* Restore all saved registers losslessly and tail-branch to orig_target */
    ldp  x29, x30, [sp, #144]
    ldp  x17, x18, [sp, #128]
    ldp  x14, x15, [sp, #112]
    ldp  x12, x13, [sp, #96]
    ldp  x10, x11, [sp, #80]
    ldp  x8,  x9,  [sp, #64]
    ldp  x6,  x7,  [sp, #48]
    ldp  x4,  x5,  [sp, #32]
    ldp  x2,  x3,  [sp, #16]
    ldp  x0,  x1,  [sp, #0]
    add  sp, sp, #192
    br   x16

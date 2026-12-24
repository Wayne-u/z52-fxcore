#ifndef Z52_LOADER_H
#define Z52_LOADER_H

#include <stddef.h>
#include <stdint.h>
#include "z52_loader_api.h"

/*
 * Resident Flash-Once Loader (v3) runtime state & generic trampoline macros.
 *
 * Lives in the top 4 KB of STATE_RAM_VA (0x0A165FF000..0x0A165FFFFF),
 * guaranteed disjoint from z52_core_ram_t (+0x0000..+0x00FF), feature arena
 * (+0x0100..+0xCFFF), ISP MIPU_LV (+0xD000), and DISP VA (+0xE000).
 */

/* Z52_RAM_LOADER_VA comes from z52_memory_map_gen.h (via z52_loader_api.h) */
#define Z52_LOADER_MAGIC          0x5A353244u  /* "Z52D" */

#define Z52_LOADER_MAX_TICKS      16u

/* Fixed offsets verified by _Static_assert below (used by b_cond_skip fast-path asm & z52_ctl.py) */
#define Z52_LOADER_ST_LOADED_OFF  0x008u
#define Z52_LOADER_RAM_HOOKS_OFF  0x0C0u
#define Z52_LOADER_RAM_API_OFF    0x8C0u
#define Z52_LOADER_RAM_TAIL_OFF   0x980u

/* Loader source codes */
#define Z52_LOADER_SRC_NONE       0u
#define Z52_LOADER_SRC_SD_A       1u
#define Z52_LOADER_SRC_SD_B       2u
#define Z52_LOADER_SRC_QEMU_MB    3u
#define Z52_LOADER_SRC_SKIPPED    4u

/* Loader diagnostic status codes (mirrors wonder-lantern-z30 WL.LOG convention) */
#define Z52_LOADER_ST_IDLE        0x00u
#define Z52_LOADER_ST_OK          0x01u
#define Z52_LOADER_ST_NO_FILE     0x02u
#define Z52_LOADER_ST_READ_ERR    0x03u
#define Z52_LOADER_ST_BAD_HDR     0x04u
#define Z52_LOADER_ST_BAD_ABI     0x05u
#define Z52_LOADER_ST_BAD_ID      0x06u
#define Z52_LOADER_ST_BAD_CRC     0x07u
#define Z52_LOADER_ST_INIT_FAIL   0x0Eu
#define Z52_LOADER_ST_SKIPPED     0x0Fu

/* First 64 bytes: canonical Loader v3 status header read by tools/z52_ctl.py & z52_fwver.c */
typedef struct z52_loader_state {
    uint32_t magic;          /* +0x00: Z52_LOADER_MAGIC ("Z52D") */
    uint32_t abi_version;    /* +0x04: Z52_LOADER_ABI_VERSION (3) */
    uint32_t loaded;         /* +0x08: 1 once WL.PATCH verified & initialized */
    uint32_t source;         /* +0x0C: Z52_LOADER_SRC_* */
    uint32_t patch_crc32;    /* +0x10: verified CRC32 of loaded WL.PATCH */
    uint32_t patch_size;     /* +0x14: total byte size of loaded WL.PATCH */
    uint32_t feature_mask;   /* +0x18: feature_mask from WL52 header */
    uint32_t tick_count;     /* +0x1C: number of registered tick callbacks */
    uint32_t hook_count;     /* +0x20: number of registered single-entry hook callbacks */
    uint32_t profile;        /* +0x24: Z52_LOADER_PROFILE_RELEASE (0) or DEBUG (1) */
    uint32_t load_errors;    /* +0x28: cumulative load/validation error count */
    uint32_t last_status;    /* +0x2C: Z52_LOADER_ST_* */
    uint32_t probe_ticks;    /* +0x30: heartbeat ticks observed */
    uint32_t done;           /* +0x34: 1 once probing finished (loaded/skipped/timeout) */
    uint32_t loader_id;      /* +0x38: resident loader_id (non-zero) */
    uint32_t active_slots;   /* +0x3C: active logical slot count */
} z52_loader_state_t;

_Static_assert(sizeof(z52_loader_state_t) == 64u, "z52_loader_state_t must be 64 bytes");

typedef struct z52_loader_ram {
    z52_loader_state_t st;                                /* +0x000 (64 B) */
    z52_tick_cb_t      ticks[Z52_LOADER_MAX_TICKS];       /* +0x040 (128 B) */
    z52_hook_cb_t      hooks[Z52_LOADER_MAX_SLOTS][2];    /* +0x0C0 (2048 B) */
    z52_loader_api_t   api;                               /* +0x8C0 (192 B) */
    uint32_t           no_file_retries;                   /* +0x980 */
    uint32_t           read_err_retries;                  /* +0x984 */
    uint32_t           load_in_progress;                  /* +0x988 */
    uint32_t           mounted_mask;                      /* +0x98C: bit0=A, bit1=B */
    uint32_t           mount_gen[2];                      /* +0x990..+0x997: odd=mounted, even=unmounted */
    uint32_t           last_probe_gen[2];                 /* +0x998..+0x99F: last probed odd gen per slot */
    uint32_t           patch_mount_gen;                   /* +0x9A0: locked gen of active WL.PATCH */
    uint32_t           patch_drive;                       /* +0x9A4: locked drive ('A'/'B'/'Q'/0) */
    uint32_t           qsd_probe_gen;                     /* +0x9A8: last probed odd gen for 'Q' */
    uint32_t           reserved_tail;                     /* +0x9AC */
} z52_loader_ram_t;

#if defined(__aarch64__) || defined(__LP64__)
_Static_assert(offsetof(z52_loader_ram_t, st.loaded) == Z52_LOADER_ST_LOADED_OFF,
               "st.loaded offset changed (update b_cond_skip fast-path asm)");
_Static_assert(offsetof(z52_loader_ram_t, hooks) == Z52_LOADER_RAM_HOOKS_OFF,
               "hooks offset changed (update b_cond_skip fast-path asm)");
_Static_assert(offsetof(z52_loader_ram_t, api) == Z52_LOADER_RAM_API_OFF,
               "api offset changed (update z52_ctl.py)");
_Static_assert(offsetof(z52_loader_ram_t, no_file_retries) == Z52_LOADER_RAM_TAIL_OFF,
               "tail state offset changed (update z52_ctl.py)");
_Static_assert(sizeof(z52_loader_ram_t) == 0x9B0u,
               "z52_loader_ram_t size changed (update v3 layout docs & z52_ctl.py)");
#endif
#if defined(__aarch64__)
_Static_assert((Z52_RAM_LOADER_VA >> 48) == 0ULL,
               "Z52_RAM_LOADER_VA must fit in 48-bit movz/movk");
#endif
_Static_assert(sizeof(z52_loader_ram_t) <= 0x1000u, "z52_loader_ram_t must fit within 4 KB");

static inline volatile z52_loader_state_t *z52_loader_state(void) {
    return &((volatile z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA)->st;
}

/* Periodic tick called by z52_gate_poll(): probes/loads WL.PATCH and runs registered ticks. */
void z52_loader_tick(void);

/* Immediate load attempt (returns Z52_LOADER_ST_*). Safe to call once SD/mailbox is ready. */
uint32_t z52_loader_try_load(void);

/* Passive SD mount-state tracking service trampoline (0 logical slots; intercepts fw_sd_mount_set_state). */
void z52_loader_sd_mount_trampoline(void *mount_obj, uint32_t new_state);

/* Query tracked odd/even mount generation for physical SD slot 0 ('A') or 1 ('B'). */
uint32_t z52_loader_get_mount_gen(uint32_t slot);

/* Registration functions exposed in z52_loader_api_t */
int z52_loader_register_tick(z52_tick_cb_t fn);
int z52_loader_register_hook(uint32_t slot_id, uint32_t stage, z52_hook_cb_t fn);

/* Trampoline dispatcher helper called by all fixed resident AArch64 trampolines */
void z52_loader_dispatch_hook(uint32_t slot_id, uint32_t stage, uint64_t *regs);

/*
 * Generic Layer-2 AArch64 trampoline templates (instantiated in gen/z52_loader_tramps_gen.c).
 * Zero business policy, zero target-specific knowledge.
 *
 * 1) Z52_DEFINE_TRAMPOLINE ("bl" and "b_call"):
 *    Saves x29/x30 and x0..x7, dispatches stage=0 (before), reloads x0..x7,
 *    calls the original stock callee via BL, saves x0..x1, dispatches stage=1
 *    (after), reloads x0..x1, restores x29/x30, and returns cleanly.
 *
 * 2) Z52_DEFINE_TRAMPOLINE_TAIL_REGS ("b_tail_regs"):
 *    For intra-function straight-line block-tail B sites where arbitrary GPRs
 *    (x0..x28) and FP/SIMD regs (q0..q8) are live across the jump. Saves x29/x30,
 *    x0..x28, and q0..q8, dispatches stage=0 with regs=&x0..x28, reloads all
 *    registers (including modifications to regs[0..28]), and leaves via B.
 *
 * 3) Z52_DEFINE_COND_SKIP_TRAMPOLINE ("b_cond_skip"):
 *    Replaces a single position-independent stock instruction with `B tramp`.
 *    - Fast-path (loaded == 0 OR hooks[slot_id][0] == NULL): executes `.inst orig_insn`
 *      directly and branches to fallthrough_sym with ZERO register or NZCV clobber.
 *      Single-entry pointer offset is 0xC0 + slot_id * 16 (in [0xC0, 0x8B0], 8B-aligned).
 *    - Active path: saves x29/x30, x0..x28, PSTATE.NZCV (regs[29]), skip=0 (regs[30]),
 *      and q0..q8; dispatches stage=0 (before) with regs=&x0; restores q0..q8, NZCV,
 *      x0..x28, x29/x30, and SP; if skip != 0 branches to skip_sym, else executes
 *      `.inst orig_insn` and branches to fallthrough_sym.
 */
#define Z52_DEFINE_TRAMPOLINE(fn_name, slot_id_str, orig_sym)               \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            "sub sp, sp, #80\n"                                             \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "bl " orig_sym "\n"                                             \
            "stp x0, x1, [sp, #16]\n"                                       \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #1\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #80\n"                                             \
            "ret\n"                                                         \
        );                                                                  \
    }

#define Z52_DEFINE_TRAMPOLINE_TAIL_REGS(fn_name, slot_id_str, orig_sym)     \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            "sub sp, sp, #400\n"                                            \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "stp x8, x9, [sp, #80]\n"                                       \
            "stp x10, x11, [sp, #96]\n"                                     \
            "stp x12, x13, [sp, #112]\n"                                    \
            "stp x14, x15, [sp, #128]\n"                                    \
            "stp x16, x17, [sp, #144]\n"                                    \
            "stp x18, x19, [sp, #160]\n"                                    \
            "stp x20, x21, [sp, #176]\n"                                    \
            "stp x22, x23, [sp, #192]\n"                                    \
            "stp x24, x25, [sp, #208]\n"                                    \
            "stp x26, x27, [sp, #224]\n"                                    \
            "str x28, [sp, #240]\n"                                         \
            "stp q0, q1, [sp, #256]\n"                                      \
            "stp q2, q3, [sp, #288]\n"                                      \
            "stp q4, q5, [sp, #320]\n"                                      \
            "stp q6, q7, [sp, #352]\n"                                      \
            "str q8, [sp, #384]\n"                                          \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldr q8, [sp, #384]\n"                                          \
            "ldp q6, q7, [sp, #352]\n"                                      \
            "ldp q4, q5, [sp, #320]\n"                                      \
            "ldp q2, q3, [sp, #288]\n"                                      \
            "ldp q0, q1, [sp, #256]\n"                                      \
            "ldr x28, [sp, #240]\n"                                         \
            "ldp x26, x27, [sp, #224]\n"                                    \
            "ldp x24, x25, [sp, #208]\n"                                    \
            "ldp x22, x23, [sp, #192]\n"                                    \
            "ldp x20, x21, [sp, #176]\n"                                    \
            "ldp x18, x19, [sp, #160]\n"                                    \
            "ldp x16, x17, [sp, #144]\n"                                    \
            "ldp x14, x15, [sp, #128]\n"                                    \
            "ldp x12, x13, [sp, #112]\n"                                    \
            "ldp x10, x11, [sp, #96]\n"                                     \
            "ldp x8, x9, [sp, #80]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #400\n"                                            \
            "b " orig_sym "\n"                                              \
        );                                                                  \
    }

#define Z52_DEFINE_COND_SKIP_TRAMPOLINE(fn_name, slot_id_str, orig_insn_hex, fallthrough_sym, skip_sym) \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            /* Fast-path check: zero register & zero NZCV clobber */        \
            "stp x16, x17, [sp, #-16]!\n"                                   \
            "movz x16, " Z52_RAM_LOADER_VA_IMM0 "\n"                        \
            "movk x16, " Z52_RAM_LOADER_VA_IMM1 ", lsl #16\n"               \
            "movk x16, " Z52_RAM_LOADER_VA_IMM2 ", lsl #32\n"               \
            "ldr w17, [x16, #8]\n"                                          \
            "cbz w17, 1f\n"                                                 \
            "dmb ishld\n"                                                   \
            "ldr x17, [x16, #(0xC0 + (" slot_id_str " * 16))]\n"            \
            "cbz x17, 1f\n"                                                 \
            "ldp x16, x17, [sp], #16\n"                                     \
            /* Active path: save full GPR/NZCV/skip/FP frame (416 B) */     \
            "sub sp, sp, #416\n"                                            \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "stp x8, x9, [sp, #80]\n"                                       \
            "stp x10, x11, [sp, #96]\n"                                     \
            "stp x12, x13, [sp, #112]\n"                                    \
            "stp x14, x15, [sp, #128]\n"                                    \
            "stp x16, x17, [sp, #144]\n"                                    \
            "stp x18, x19, [sp, #160]\n"                                    \
            "stp x20, x21, [sp, #176]\n"                                    \
            "stp x22, x23, [sp, #192]\n"                                    \
            "stp x24, x25, [sp, #208]\n"                                    \
            "stp x26, x27, [sp, #224]\n"                                    \
            "mrs x0, nzcv\n"                                                \
            "stp x28, x0, [sp, #240]\n"                                     \
            "stp xzr, xzr, [sp, #256]\n"                                    \
            "stp q0, q1, [sp, #272]\n"                                      \
            "stp q2, q3, [sp, #304]\n"                                      \
            "stp q4, q5, [sp, #336]\n"                                      \
            "stp q6, q7, [sp, #368]\n"                                      \
            "str q8, [sp, #400]\n"                                          \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldr q8, [sp, #400]\n"                                          \
            "ldp q6, q7, [sp, #368]\n"                                      \
            "ldp q4, q5, [sp, #336]\n"                                      \
            "ldp q2, q3, [sp, #304]\n"                                      \
            "ldp q0, q1, [sp, #272]\n"                                      \
            "ldr x0, [sp, #248]\n"                                          \
            "msr nzcv, x0\n"                                                \
            "ldr x28, [sp, #240]\n"                                         \
            "ldp x26, x27, [sp, #224]\n"                                    \
            "ldp x24, x25, [sp, #208]\n"                                    \
            "ldp x22, x23, [sp, #192]\n"                                    \
            "ldp x20, x21, [sp, #176]\n"                                    \
            "ldp x18, x19, [sp, #160]\n"                                    \
            "ldp x16, x17, [sp, #144]\n"                                    \
            "ldp x14, x15, [sp, #128]\n"                                    \
            "ldp x12, x13, [sp, #112]\n"                                    \
            "ldp x10, x11, [sp, #96]\n"                                     \
            "ldp x8, x9, [sp, #80]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldr x0, [sp, #256]\n"                                          \
            "cbnz x0, 2f\n"                                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #416\n"                                            \
            ".inst " orig_insn_hex "\n"                                     \
            "b " fallthrough_sym "\n"                                       \
            "1:\n"                                                          \
            "ldp x16, x17, [sp], #16\n"                                     \
            ".inst " orig_insn_hex "\n"                                     \
            "b " fallthrough_sym "\n"                                       \
            "2:\n"                                                          \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #416\n"                                            \
            "b " skip_sym "\n"                                              \
        );                                                                  \
    }

#endif /* Z52_LOADER_H */

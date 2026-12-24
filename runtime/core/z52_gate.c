#include "z52_gate.h"

/*
 * Generated z52_dispatch.c provides the strong definition of z52_modules_tick()
 * calling every enabled feature's tick handler; this weak stub allows standalone builds.
 */
__attribute__((weak)) void z52_modules_tick(void) {}

static void z52_gate_init_if_needed(volatile z52_gate_state_t *st) {
    if (st->magic == Z52_GATE_MAGIC) {
        return;
    }
    st->version       = Z52_GATE_VERSION;
    st->state         = Z52_STATE_INERT;
    st->cmd           = Z52_CMD_NONE;
    st->feature_mask  = Z52_FEAT_ALL;
    st->arm_source    = Z52_ARM_SRC_NONE;
    st->ever_armed    = 0u;
    st->poll_count    = 0u;
    st->last_probe_rc = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_GATE_MAGIC;
}

void z52_gate_poll(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    z52_gate_init_if_needed(st);

    st->poll_count++;

    uint32_t cmd = st->cmd;
    if (cmd != Z52_CMD_NONE) {
        st->cmd = Z52_CMD_NONE;
        if (cmd == Z52_CMD_ARM) {
            if (st->state != Z52_STATE_ARMED) {
                st->state = Z52_STATE_ARMED;
                st->arm_source = Z52_ARM_SRC_CMD;
                st->ever_armed = 1u;
            }
        } else if (cmd == Z52_CMD_DISARM) {
            if (st->state == Z52_STATE_ARMED) {
                st->state = Z52_STATE_DISARMED;
                st->arm_source = Z52_ARM_SRC_NONE;
            }
        }
    }

    z52_modules_tick();
}

void z52_gate_arm_from_menu(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    z52_gate_init_if_needed(st);
    if (st->state != Z52_STATE_ARMED) {
        st->state      = Z52_STATE_ARMED;
        st->arm_source = Z52_ARM_SRC_MENU;
        st->ever_armed = 1u;
        __asm__ volatile("dmb ishst" ::: "memory");
    }
}

int z52_is_armed(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    if (st->magic != Z52_GATE_MAGIC) {
        return 0;
    }
    return st->state == Z52_STATE_ARMED ? 1 : 0;
}

int z52_feature_enabled(uint32_t feat_bit) {
    volatile z52_gate_state_t *st = z52_gate_state();
    if (st->magic != Z52_GATE_MAGIC || st->state != Z52_STATE_ARMED) {
        return 0;
    }
    return (st->feature_mask & feat_bit) != 0u ? 1 : 0;
}

/* Steady-state periodic RTOS trampoline (0x41013668 -> fw_periodic_log) */
__attribute__((section(".text.entry")))
uint64_t z52_gate_periodic_trampoline(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    z52_gate_poll();
    return fw_periodic_log(a0, a1, a2, a3, a4, a5, a6, a7);
}

/* Early boot trampoline (0x40E86A04 -> fw_set_batt_temp):
 * Initialize gate RAM only — never run periodic ticks or synchronous SD VFS I/O
 * from the battery/thermal task (prevents dual-task re-entrancy with 0x41013668). */
void z52_gate_boot_trampoline(int temp_c) {
    z52_gate_init_if_needed(z52_gate_state());
    fw_set_batt_temp(temp_c);
}

/*
 * Single-threaded CPU0 boot & warm-resume state reset trampoline (0x40D6C3A0 -> fw_early_boot_remap).
 *
 * On Nikon Z5 II standby/sleep, DDR stays in self-refresh while EXPEED 7 powers down.
 * On wake-up (warm resume), CPU0 re-enters 0x40160000 -> 0x40D6C344 with 0x40200000..0x40C00000
 * initially mapped to NOR Flash (where WL.PATCH at 0x40900000 is all zeros) and .data/.bss reset,
 * while 0x0A165F0000..0x0A165FFFFF (Z52_STATE_RAM_VA) still retains pre-sleep state!
 *
 * Zeroing the entire 64 KB state RAM here — before any RTOS task, tick, or hook trampoline can
 * run — prevents stale loader pointers from jumping into unmapped 0x40900000 (UDF #0 hang) and
 * ensures all core/driver/feature states cleanly re-initialize and re-apply after wake-up.
 */
void z52_gate_early_reset_trampoline(uint32_t warm_resume) {
    volatile uint64_t *p = (volatile uint64_t *)(uintptr_t)Z52_STATE_RAM_VA;
    uint32_t words = Z52_STATE_RAM_SIZE / (uint32_t)sizeof(uint64_t);
    for (uint32_t i = 0u; i < words; i++) {
        p[i] = 0ULL;
    }
    volatile uint64_t *ep = (volatile uint64_t *)(uintptr_t)Z52_EXT_RAM_VA;
    uint32_t ewords = Z52_EXT_RAM_SIZE / (uint32_t)sizeof(uint64_t);
    for (uint32_t i = 0u; i < ewords; i++) {
        ep[i] = 0ULL;
    }
    __asm__ volatile("dsb ish\ndmb ishst\n" ::: "memory");
    fw_early_boot_remap(warm_resume);
}

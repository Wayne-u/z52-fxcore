#ifndef Z52_PTP_BB_H
#define Z52_PTP_BB_H

#include <stddef.h>
#include <stdint.h>

/*
 * Stage 2B/3C RAM sub-region capacities inside `z52_ptp_ram_layout_t` (total 37 KiB = 0x9400):
 *   core (16 KiB): z52_ptp_debug_ram_t (FXP2 core + 8 KiB task stack)
 *   bb   ( 5 KiB): z52_ptp_blackbox_t  (Crash Blackbox + WP/BP + full hit snap, @ +0x4000)
 *   log  (16 KiB): z52_ptp_log_ring_t  (rtos_printf real-time log ring, @ +0x5400)
 */
#define Z52_PTP_CORE_SIZE      0x4000u
#define Z52_PTP_BB_SIZE        0x1400u
#define Z52_PTP_LOG_SIZE       0x4000u

#define Z52_PTP_BB_MAGIC       0x4242355Au /* "Z5BB" */
#define Z52_PTP_BB_VERSION     1u
#define Z52_PTP_LOG_MAGIC      0x474C355Au /* "Z5LG" */
#define Z52_PTP_LOG_RING_CAP   16320u      /* 64 B header + 16320 B ring == 16384 B (16 KiB) */

typedef struct z52_ptp_cpu_fault {
    uint64_t fault_esr;
    uint64_t fault_far;
    uint64_t fault_elr;
    uint32_t fault_count;
    uint32_t reserved;
} z52_ptp_cpu_fault_t;

_Static_assert(sizeof(z52_ptp_cpu_fault_t) == 32u, "z52_ptp_cpu_fault_t must be 32 B");

typedef struct z52_ptp_cpu_scratch {
    uint64_t save_x2;
    uint64_t save_x3;
    uint64_t save_x4;
    uint64_t save_x5;
    uint64_t save_par;
    uint32_t in_dump;
    uint32_t pad;
    uint64_t save_x6;
    uint64_t save_x7;
} z52_ptp_cpu_scratch_t;

_Static_assert(sizeof(z52_ptp_cpu_scratch_t) == 64u, "z52_ptp_cpu_scratch_t must be 64 B");

typedef struct z52_ptp_wp_hit {
    uint32_t seq;        /* +0x00: 1-based monotonic hit sequence */
    uint32_t cpu_id;     /* +0x04: MPIDR_EL1 & 3 */
    uint64_t cntpct_el0; /* +0x08: CNTPCT_EL0 timestamp */
    uint64_t elr_el1;    /* +0x10: exact PC of watched ldr/str instruction */
    uint64_t far_el1;    /* +0x18: exact accessed address */
    uint64_t esr_el1;    /* +0x20: ESR_EL1 (bit 6 WnR: 1=write, 0=read) */
    uint64_t tpidr_el1;  /* +0x28: current RTOS task context */
    uint64_t lr;         /* +0x30: x30 return address */
    uint64_t x0;         /* +0x38: x0 at watchpoint hit */
} z52_ptp_wp_hit_t;

_Static_assert(sizeof(z52_ptp_wp_hit_t) == 64u, "z52_ptp_wp_hit_t must be 64 B");

typedef struct z52_ptp_wp_cpu_step {
    uint32_t active;     /* +0x00: 1 while single-stepping past a watchpoint */
    uint32_t step_count; /* +0x04: total completed single-step re-arms on this CPU */
    uint64_t saved_spsr; /* +0x08: original SPSR_EL1 saved before masking IRQ for 1 step */
} z52_ptp_wp_cpu_step_t;

_Static_assert(sizeof(z52_ptp_wp_cpu_step_t) == 16u, "z52_ptp_wp_cpu_step_t must be 16 B");

typedef struct z52_ptp_wp_slot {
    uint64_t addr;       /* +0x00: requested watched VA */
    uint64_t wvr;        /* +0x08: programmed DBGWVR<n>_EL1 (8B-aligned) */
    uint32_t wcr;        /* +0x10: programmed DBGWCR<n>_EL1 */
    uint32_t width;      /* +0x14: 1, 2, 4, or 8 */
    uint32_t mode;       /* +0x18: 1=read, 2=write, 3=rw */
    uint32_t enabled;    /* +0x1C: 1=active, 0=disabled */
} z52_ptp_wp_slot_t;

_Static_assert(sizeof(z52_ptp_wp_slot_t) == 32u, "z52_ptp_wp_slot_t must be 32 B");

#define Z52_PTP_WP_MAX_SLOTS 4u
#define Z52_PTP_BP_MAX_SLOTS 6u
#define Z52_PTP_WP_RING_CAP  32u
#define Z52_PTP_WP_MASK_BITS 0x0000000Fu  /* bits 0..3: hardware watchpoints 0..3 */
#define Z52_PTP_BP_MASK_BITS 0x000003F0u  /* bits 4..9: hardware breakpoints 0..5 */

typedef struct z52_ptp_bp_slot {
    uint64_t addr;       /* +0x00: 4B-aligned instruction VA (DBGBVR<n>_EL1) */
    uint32_t bcr;        /* +0x08: programmed DBGBCR<n>_EL1 (0x1E7 when enabled) */
    uint32_t enabled;    /* +0x0C: 1=active, 0=disabled */
} z52_ptp_bp_slot_t;

_Static_assert(sizeof(z52_ptp_bp_slot_t) == 16u, "z52_ptp_bp_slot_t must be 16 B");

typedef struct z52_ptp_dbg_snap {
    uint32_t seq;        /* +0x000: seqlock (0 while writing, hit_seq on publish) */
    uint32_t cpu_id;     /* +0x004: MPIDR_EL1 & 3 */
    uint64_t cntpct_el0; /* +0x008: CNTPCT_EL0 timestamp */
    uint64_t elr_el1;    /* +0x010: exact hit PC */
    uint64_t far_el1;    /* +0x018: watched addr (EC=0x35) or elr_el1 (EC=0x31) */
    uint64_t esr_el1;    /* +0x020: ESR_EL1 (EC=0x35 WP, EC=0x31 BP) */
    uint64_t spsr_el1;   /* +0x028: pre-exception SPSR_EL1 */
    uint64_t sp;         /* +0x030: pre-exception SP_EL0 (EL1t) or SP_EL1 (EL1h) */
    uint64_t tpidr_el1;  /* +0x038: RTOS task context */
    uint64_t regs[31];   /* +0x040..+0x137: exact pre-exception x0..x30 */
    uint64_t reserved;   /* +0x138..+0x13F: pad to 320 B */
} z52_ptp_dbg_snap_t;

_Static_assert(sizeof(z52_ptp_dbg_snap_t) == 320u, "z52_ptp_dbg_snap_t must be 320 B");
_Static_assert(offsetof(z52_ptp_dbg_snap_t, regs) == 0x040u, "dbg_snap regs offset mismatch");

typedef struct z52_ptp_wp_ctrl {
    uint32_t active_mask;                   /* +0x00: bits 0..3 WP + bits 4..9 BP */
    uint32_t hit_seq;                       /* +0x04: monotonic total WP+BP hits */
    uint32_t synced_cpu_mask;               /* +0x08: derived snapshot of synced CPUs */
    uint32_t config_gen;                    /* +0x0C: monotonic config generation (zero lost-update) */
    z52_ptp_wp_cpu_step_t cpu_step[4];      /* +0x10..+0x4F: 64 B per-CPU single-step state */
    z52_ptp_wp_slot_t     slots[4];         /* +0x50..+0xCF: 128 B watchpoint configs */
    uint32_t              cpu_synced_gen[4];/* +0xD0..+0xDF: per-CPU last synced config_gen */
    uint32_t              snap_lock;        /* +0xE0: non-blocking try-lock for hit_snap */
    uint32_t              filter_flags;     /* +0xE4: bit0=ONCE, bit1=COUNT_ONLY */
    uint32_t              skip_hits;        /* +0xE8: skip ring/snap capture while hit_seq <= skip_hits */
    uint32_t              cap_hits;         /* +0xEC: total hits captured after filter */
    uint8_t               reserved1[0x10];  /* +0xF0..+0xFF: pad to 256 B */
} z52_ptp_wp_ctrl_t;

_Static_assert(sizeof(z52_ptp_wp_ctrl_t) == 256u, "z52_ptp_wp_ctrl_t must be 256 B");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, synced_cpu_mask) == 0x08u, "synced_cpu_mask offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, config_gen) == 0x0Cu, "config_gen offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, cpu_step) == 0x10u, "cpu_step offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, slots) == 0x50u, "slots offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, cpu_synced_gen) == 0xD0u, "cpu_synced_gen offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, snap_lock) == 0xE0u, "snap_lock offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, filter_flags) == 0xE4u, "filter_flags offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, skip_hits) == 0xE8u, "skip_hits offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_ctrl_t, cap_hits) == 0xECu, "cap_hits offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_slot_t, wvr) == 0x08u, "slot wvr offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_slot_t, wcr) == 0x10u, "slot wcr offset mismatch");
_Static_assert(offsetof(z52_ptp_wp_slot_t, enabled) == 0x1Cu, "slot enabled offset mismatch");

typedef struct z52_ptp_blackbox {
    uint32_t magic;                /* +0x000: Z52_PTP_BB_MAGIC */
    uint32_t version;              /* +0x004: Z52_PTP_BB_VERSION */
    uint32_t vbar_installed_mask;  /* +0x008: bitmask of CPUs 0..3 with VBAR_EL1 installed */
    uint32_t crash_valid;          /* +0x00C: non-zero if unexpected crash was captured */
    uint32_t crash_count;          /* +0x010: total unexpected crashes captured */
    uint32_t crash_cpu;            /* +0x014: MPIDR_EL1 & 3 of crashing CPU */
    uint32_t stack_valid;          /* +0x018: 0 or 512 bytes copied into stack_dump */
    uint32_t reserved0;            /* +0x01C */
    uint64_t vbar_active_va;       /* +0x020: VA of z52_ptp_vbar_table */
    uint64_t esr_el1;              /* +0x028 */
    uint64_t far_el1;              /* +0x030 */
    uint64_t elr_el1;              /* +0x038 */
    uint64_t spsr_el1;             /* +0x040 */
    uint64_t sp;                   /* +0x048 */
    uint64_t tpidr_el1;            /* +0x050 */
    uint64_t reserved1;            /* +0x058 */
    uint64_t regs[31];             /* +0x060..+0x157: x0..x30 */
    uint64_t reserved2;            /* +0x158 */
    uint8_t  stack_dump[512];      /* +0x160..+0x35F */
    z52_ptp_cpu_fault_t cpu_fault[4]; /* +0x360..+0x3DF */
    uint8_t  reserved_gap0[0x400u - 0x3E0u]; /* +0x3E0..+0x3FF (32 B) */
    z52_ptp_wp_hit_t wp_hits[Z52_PTP_WP_RING_CAP]; /* +0x400..+0xBFF (2048 B) */
    z52_ptp_wp_ctrl_t wp_ctrl;        /* +0xC00..+0xCFF (256 B) */
    z52_ptp_bp_slot_t bp_slots[Z52_PTP_BP_MAX_SLOTS]; /* +0xD00..+0xD5F (96 B) */
    uint8_t  reserved_gap1[0xE00u - 0xD60u]; /* +0xD60..+0xDFF (160 B) */
    z52_ptp_cpu_scratch_t cpu_scratch[4]; /* +0xE00..+0xEFF (256 B) */
    uint8_t  reserved_gap2[0x1000u - 0xF00u]; /* +0xF00..+0xFFF (256 B) */
    z52_ptp_dbg_snap_t hit_snap;      /* +0x1000..+0x113F (320 B: latest full GPR hit snapshot) */
} z52_ptp_blackbox_t;

_Static_assert(sizeof(z52_ptp_blackbox_t) <= Z52_PTP_BB_SIZE, "blackbox must fit in 5 KiB");
_Static_assert(offsetof(z52_ptp_blackbox_t, esr_el1) == 0x028u, "esr_el1 offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, regs) == 0x060u, "regs offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, stack_dump) == 0x160u, "stack_dump offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, cpu_fault) == 0x360u, "cpu_fault offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, wp_hits) == 0x400u, "wp_hits offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, wp_ctrl) == 0xC00u, "wp_ctrl offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, bp_slots) == 0xD00u, "bp_slots offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, cpu_scratch) == 0xE00u, "cpu_scratch offset mismatch");
_Static_assert(offsetof(z52_ptp_blackbox_t, hit_snap) == 0x1000u, "hit_snap offset mismatch");

typedef struct z52_ptp_log_ring {
    uint32_t magic;         /* +0x00: Z52_PTP_LOG_MAGIC */
    uint32_t lock;          /* +0x04: short DAIF-masked CAS spinlock */
    uint64_t write_seq;     /* +0x08: monotonic total bytes written */
    uint64_t oldest_seq;    /* +0x10: oldest byte sequence still retained in ring */
    uint64_t dropped_bytes; /* +0x18: bytes dropped due to ring overwrite or lock contention */
    uint32_t entry_count;   /* +0x20: total rtos_printf invocations captured */
    uint32_t cap;           /* +0x24: Z52_PTP_LOG_RING_CAP */
    uint64_t reserved[3];   /* +0x28..+0x3F: pad header to 64 B */
    uint8_t  buf[Z52_PTP_LOG_RING_CAP];
} z52_ptp_log_ring_t;

_Static_assert(offsetof(z52_ptp_log_ring_t, buf) == 64u, "log ring header must be 64 B");
_Static_assert(sizeof(z52_ptp_log_ring_t) <= Z52_PTP_LOG_SIZE, "log ring must fit in 16 KiB");

/* Assembly symbols from z52_vbar_vec.S (AArch64 target only) */
#ifndef Z52_PTP_HOST_TEST
extern const char z52_ptp_vbar_table[];
extern const char z52_ptp_vbar_code_start[];
extern const char z52_ptp_vbar_end[];
extern int z52_ptp_safe_read8(uint64_t va, uint8_t *out);
extern int z52_ptp_safe_read16(uint64_t va, uint16_t *out);
extern int z52_ptp_safe_read32(uint64_t va, uint32_t *out);
extern int z52_ptp_safe_read64(uint64_t va, uint64_t *out);
extern int z52_ptp_safe_write8(uint64_t va, uint8_t val);
extern int z52_ptp_safe_write16(uint64_t va, uint16_t val);
extern int z52_ptp_safe_write32(uint64_t va, uint32_t val);
extern int z52_ptp_safe_write64(uint64_t va, uint64_t val);
#endif

/* Shared helpers implemented in z52_ptp_mem.c / z52_rtos_log.c */
extern const uint64_t z52_ptp_bb_va_const;
void z52_ptp_vbar_ensure_local(void);
void z52_ptp_rtos_log_init(void);
uint32_t z52_ptp_rtos_log_read(
    uint64_t from_seq,
    uint32_t max_bytes,
    uint8_t *dst,
    uint64_t *out_next_seq,
    uint64_t *out_total_written,
    uint64_t *out_dropped_bytes,
    uint32_t *out_entry_count);

#endif /* Z52_PTP_BB_H */

#ifndef Z52_OBSERVER_INTERNAL_H
#define Z52_OBSERVER_INTERNAL_H

#include <stddef.h>
#include <stdint.h>

#include "fw_api.h"
#include "z52_fs.h"
#include "z52_loader.h"
#include "z52_lv_pipe.h"
#include "z52_mem.h"
#include "z52_observer.h"
#include "z52_ram_slots.h"

#ifdef Z52_RAM_OBSERVER_SIZE
_Static_assert(sizeof(z52_observer_ram_t) <= Z52_RAM_OBSERVER_SIZE,
               "z52_observer_ram_t exceeds allocated Z52_RAM_OBSERVER_SIZE");
#endif

#ifdef Z52_OBS_HOST_TEST
extern void     z52_obs_host_translate(uint64_t va, uint32_t is_write, uint64_t *out_pa, uint32_t *out_fault, uint32_t *out_is_device);
extern uint64_t z52_obs_host_tramp_va(uint32_t idx);
extern uint64_t z52_obs_host_rw_alias(uint64_t pa);
extern void     z52_obs_host_icache_sync(uint64_t rw_va, uint64_t exec_va);
extern uint64_t z52_obs_host_cntpct(void);
extern uint32_t z52_obs_host_cntfrq(void);
extern uint64_t z52_obs_host_tpidr(void);
extern void     z52_obs_host_note_dcache_inv(const void *addr, uint64_t len);
extern void     z52_obs_host_yield(void);
#endif

static inline z52_observer_ram_t *obs_ram(void) {
    return (z52_observer_ram_t *)(uintptr_t)Z52_RAM_OBSERVER_VA;
}

static inline void obs_memzero(void *dst, uint32_t len) {
    uint8_t *p = (uint8_t *)dst;
    for (uint32_t i = 0u; i < len; i++) {
        p[i] = 0u;
    }
}

static inline void obs_memcpy(void *dst, const void *src, uint32_t len) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0u; i < len; i++) {
        d[i] = s[i];
    }
}

static inline uint64_t obs_read_cntpct(void) {
#ifdef Z52_OBS_HOST_TEST
    return z52_obs_host_cntpct();
#else
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(v));
    return v;
#endif
}

static inline uint32_t obs_read_cntfrq(void) {
#ifdef Z52_OBS_HOST_TEST
    return z52_obs_host_cntfrq();
#else
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
    return (uint32_t)v;
#endif
}

static inline uint64_t obs_read_tpidr(void) {
#ifdef Z52_OBS_HOST_TEST
    return z52_obs_host_tpidr();
#else
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, tpidr_el1" : "=r"(v));
    return v;
#endif
}

static inline uint8_t obs_read_cpu_id(void) {
#ifdef Z52_OBS_HOST_TEST
    return 0u;
#else
    uint64_t v = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(v));
    return (uint8_t)(v & 3ULL);
#endif
}

static inline uint64_t obs_read_sp(void) {
#ifdef Z52_OBS_HOST_TEST
    return 0x0A05001230ULL;
#else
    uint64_t v = 0ULL;
    __asm__ volatile("mov %0, sp" : "=r"(v));
    return v;
#endif
}

/* Core EventTrace & CRC32 submodule (z52_observer.c) */
uint32_t z52_obs_crc32(const uint8_t *data, uint32_t len);
void     z52_obs_trace_emit(
    uint16_t slot_id,
    uint8_t stage,
    uint64_t sp_approx,
    uint64_t arg0,
    uint64_t arg1,
    uint64_t arg2,
    uint64_t arg3);

/* NV12/NV16 FrameSample submodule (z52_obs_sample.c) */
void     z52_obs_capture_frame_sample(uint64_t req);
uint32_t z52_obs_cmd_sample_arm(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);
uint32_t z52_obs_cmd_sample_read(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);

/* 16-slot Hot-Probe submodule (z52_obs_hotprobe.c) */
void     z52_obs_hotprobe_on_session_change(z52_observer_ram_t *obs);
uint32_t z52_obs_cmd_probe_attach(
    z52_observer_ram_t *obs,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);
uint32_t z52_obs_cmd_probe_detach(
    z52_observer_ram_t *obs,
    int write_authorized,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);
uint32_t z52_obs_cmd_probe_list(
    z52_observer_ram_t *obs,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len);

#endif /* Z52_OBSERVER_INTERNAL_H */

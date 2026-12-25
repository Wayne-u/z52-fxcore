#ifndef Z52_WAVE5_H
#define Z52_WAVE5_H

#include <stddef.h>
#include <stdint.h>
#include "z52_imb.h"

/*
 * Layer 2 (runtime/drivers/): Pure-RO EXPEED 7 Wave5 hardware HEVC encoder driver
 * for Nikon Z5 II (C1.20).
 *
 * Uses verified stock Wave5 service APIs (z52_wave5_addrs.h) on unused client 4
 * (1280x852 @ 30 fps 20 Mbps HEVC Main 8-bit). All DMA memory is dynamically
 * borrowed from PID 0x29 (FW_IMB_PID_RAW_WORK) and released atomically on close
 * or preemption (Slot 14 w5_bringup / Slot 46 imb_layout_check).
 *
 * Zero writable .data/.bss, zero libc, zero runtime/ui dependency.
 */

#define Z52_W5_MAGIC        0x57355A32u /* "W5Z2" */
#define Z52_W5_WIDTH        1280u
#define Z52_W5_HEIGHT       852u
#define Z52_W5_STRIDE       1280u
#define Z52_W5_KBPS         20000u
#define Z52_W5_SLOTS        4u
#define Z52_W5_HDR_MAX      512u

enum {
    Z52_W5_R_FRAME = 0,
    Z52_W5_R_SUB1,
    Z52_W5_R_SUB2,
    Z52_W5_R_BS0,
    Z52_W5_R_BS1,
    Z52_W5_R_AUX,
    Z52_W5_R_REF0,
    Z52_W5_R_REF1,
    Z52_W5_R_EXT0,
    Z52_W5_R_EXT1,
    Z52_W5_R_USER,
    Z52_W5_R_COUNT
};

typedef struct z52_w5_ctx {
    uint32_t magic;
    uint32_t stream;
    uint32_t width;
    uint32_t height;
    uint32_t slot_bytes;
    uint32_t hw_index;
    uint32_t frames;
    uint32_t busy;
    uint32_t release_req;
    uint32_t close_lock;
    uint32_t preempts;
    uint32_t opens;
    uint32_t closes;
    uint32_t err_count;
    uint32_t hdr_bytes;
    uint32_t _pad0;
    uint64_t arena_pa;
    uint64_t block_pa;
    uint64_t region[Z52_W5_R_COUNT];
    uint64_t slot[Z52_W5_SLOTS];
    z52_imb_buf_t arena_buf;
    z52_imb_buf_t block_buf;
    uint64_t native_instance;
    uint8_t  hdr_buf[Z52_W5_HDR_MAX];   /* Cached VPS+SPS+PPS Annex-B headers */
} z52_w5_ctx_t;

/* Query if our Wave5 hardware instance is currently alive and owned by client 4. */
int z52_w5_is_alive(const z52_w5_ctx_t *w);

/* Open Wave5 HEVC encoder (1280x852, 20 Mbps) borrowing PID 0x29 memory.
 * Returns 0 on success, <0 on failure (all resources cleanly rolled back). */
int z52_w5_open(z52_w5_ctx_t *w);

/* Downscale source NV12/NV16 frame directly into Wave5 input slot (via WB alias
 * + D-cache clean), trigger HW HEVC encode, and copy the resulting Annex-B AU
 * into dst_au (prepending VPS/SPS/PPS on IDR frames).
 * Returns 0 on success, <0 on error/preempt. */
int z52_w5_encode_nv(z52_w5_ctx_t *w,
                     const uint8_t *src_y,
                     const uint8_t *src_uv,
                     uint32_t src_w,
                     uint32_t src_h,
                     uint32_t y_stride,
                     uint32_t uv_stride,
                     int is_nv12,
                     int force_idr,
                     uint8_t *dst_au,
                     uint32_t dst_cap,
                     uint32_t *out_bytes,
                     int *out_is_idr);

/* Gracefully stop, finish, exit Wave5 and release PID 0x29 blocks. */
void z52_w5_close(z52_w5_ctx_t *w);

/* Preemption handler called from Slot 14 (w5_bringup) or Slot 46 (imb_layout_check).
 * Signals active encode to abort, waits bounded time for busy==0, then closes cleanly. */
void z52_w5_preempt(z52_w5_ctx_t *w);

#endif /* Z52_WAVE5_H */

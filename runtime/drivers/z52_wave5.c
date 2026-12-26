#include "z52_wave5.h"
#include "fw_api.h"
#include "z52_mem.h"
#include "z52_rtos.h"
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

#define W5_RD32(va) (*(volatile uint32_t *)(uintptr_t)(va))
#define W5_RD64(va) (*(volatile uint64_t *)(uintptr_t)(va))
#define W5_RD8(va)  (*(volatile uint8_t *)(uintptr_t)(va))

#define W5_SLOT_USED(s)    W5_RD32(FW_W5_SLOT_USED_VA + (uint64_t)(s) * FW_W5_SLOT_USED_STRIDE)
#define W5_EOS_DONE(s)     W5_RD32(FW_W5_EOS_DONE_VA + (uint64_t)(s) * 4u)
#define W5_WSTATE(s)       W5_RD32(FW_W5_WSTATE_VA + (uint64_t)(s) * 4u)
#define W5_INST_PTR(s)     W5_RD64(FW_W5_INST_PTR_VA + (uint64_t)(s) * 8u)
#define W5_CLIENT_STR(c)   W5_RD8(FW_W5_CLIENT_STREAM_VA + (uint64_t)(c))
#define W5_INFO(s, i)      ((volatile uint8_t *)(uintptr_t)(FW_W5_INFO_BASE_VA + \
                            (uint64_t)(s) * FW_W5_INFO_STREAM_STRIDE + \
                            (uint64_t)(i) * FW_W5_INFO_ENTRY_STRIDE))

#define W5_IMB_TAG         0x4C505735u /* "LPW5" */
#define W5_WAIT_US         300000u
#define W5_PREEMPT_WAIT_US 500000u
#define W5_HDR_REPLY_OFF   0x720u

typedef struct w5_hdr_reply {
    uint64_t data;
    uint32_t bytes;
    uint32_t lens[4];
} w5_hdr_reply_t;

static void w5_put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static void w5_put64(uint8_t *p, uint64_t v) {
    w5_put32(p, (uint32_t)(v & 0xFFFFFFFFULL));
    w5_put32(p + 4u, (uint32_t)(v >> 32));
}

int z52_w5_is_alive(const z52_w5_ctx_t *w) {
    if (!w || w->magic != Z52_W5_MAGIC || w->stream > 1u) return 0;
    return (W5_RD64(FW_W5_VDI_BASE_VA) == FW_W5_MMIO_UP &&
            W5_CLIENT_STR(FW_W5_LIVE_CLIENT) == w->stream &&
            W5_SLOT_USED(w->stream) != 0u) ? 1 : 0;
}

/* Build 0xF0-byte buffer registration table accepted by fw_w5_register (0x40C32ED0). */
static void w5_build_reg_table(const z52_w5_ctx_t *w, uint8_t *t, const uint32_t *rsz) {
    uint32_t hi = (uint32_t)(w->arena_pa >> 32);
    z52_mem_zero(t, 0xF0u);
    w5_put32(t + 0x00u, hi);
    w5_put32(t + 0x04u, FW_W5_LIVE_ARENA_BYTES);
    w5_put64(t + 0x08u, w->arena_pa);
    /* Single regions: FRAME, SUB1, SUB2, EXT0, EXT1 */
    w5_put32(t + 0x10u, rsz[Z52_W5_R_FRAME]); w5_put64(t + 0x18u, w->region[Z52_W5_R_FRAME]);
    w5_put32(t + 0x20u, rsz[Z52_W5_R_SUB1]);  w5_put64(t + 0x28u, w->region[Z52_W5_R_SUB1]);
    w5_put32(t + 0x30u, rsz[Z52_W5_R_SUB2]);  w5_put64(t + 0x38u, w->region[Z52_W5_R_SUB2]);
    w5_put32(t + 0xC8u, rsz[Z52_W5_R_EXT0]);  w5_put64(t + 0xD0u, w->region[Z52_W5_R_EXT0]);
    w5_put32(t + 0xD8u, rsz[Z52_W5_R_EXT1]);  w5_put64(t + 0xE0u, w->region[Z52_W5_R_EXT1]);
    /* Dual bitstream rings: BS0, BS1 */
    w5_put32(t + 0x40u, 2u);
    w5_put32(t + 0x44u, rsz[Z52_W5_R_BS0]);
    w5_put64(t + 0x48u, w->region[Z52_W5_R_BS0]);
    w5_put64(t + 0x50u, w->region[Z52_W5_R_BS1]);
    /* AUX + Dual REF0/REF1 */
    w5_put32(t + 0x68u, hi); w5_put32(t + 0x6Cu, rsz[Z52_W5_R_AUX]); w5_put64(t + 0x70u, w->region[Z52_W5_R_AUX]);
    w5_put32(t + 0x78u, hi); w5_put32(t + 0x7Cu, 2u);
    w5_put32(t + 0x80u, rsz[Z52_W5_R_REF0]);
    w5_put64(t + 0x88u, w->region[Z52_W5_R_REF0]);
    w5_put64(t + 0x90u, w->region[Z52_W5_R_REF1]);
    w5_put32(t + 0xE8u, hi);
}

int z52_w5_open(z52_w5_ctx_t *w) {
    if (!w) return -1;
    if (z52_w5_is_alive(w)) return 0;
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&w->busy, &expected, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return -2;
    }
    if (__atomic_load_n(&w->release_req, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
        return -2;
    }

    /* Region sizes matching EXPEED 7 Wave5 HEVC Main 8-bit 1280x852 */
    static const uint32_t rsz[Z52_W5_R_COUNT] = {
        0x01400000u, /* R_FRAME: 20 MiB */
        0x00080000u, /* R_SUB1:  512 KiB */
        0x00500000u, /* R_SUB2:  5 MiB */
        0x00200000u, /* R_BS0:   2 MiB */
        0x00200000u, /* R_BS1:   2 MiB */
        0x00400000u, /* R_AUX:   4 MiB */
        0x00200000u, /* R_REF0:  2 MiB */
        0x00200000u, /* R_REF1:  2 MiB */
        0x00200000u, /* R_EXT0:  2 MiB */
        0x00200000u, /* R_EXT1:  2 MiB */
        0x00080000u  /* R_USER:  512 KiB (service scratch + header reply) */
    };

    uint32_t slot_h = (Z52_W5_HEIGHT + 31u) & ~31u;
    uint32_t slot_sz = (Z52_W5_STRIDE * slot_h * 3u / 2u + 0xFFFu) & ~0xFFFu;
    uint32_t total_block = 0u;
    for (uint32_t i = 0u; i < Z52_W5_R_COUNT; i++) total_block += rsz[i];
    total_block += slot_sz * Z52_W5_SLOTS;

    /* 1. Ensure Wave5 is not already held by stock video/playback */
    if (W5_RD64(FW_W5_VDI_BASE_VA) != 0ULL) {
        __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
        return -2;
    }

    if (z52_imb_borrow(&w->arena_buf, W5_IMB_TAG, FW_IMB_PID_RAW_WORK,
                       FW_W5_LIVE_ARENA_BYTES + 0x1000u) != 0) {
        __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
        return -3;
    }
    if (z52_imb_borrow(&w->block_buf, W5_IMB_TAG, FW_IMB_PID_RAW_WORK,
                       total_block + 0x1000u) != 0) {
        z52_imb_release(&w->arena_buf);
        w->arena_pa = 0ULL;
        __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
        return -4;
    }
    w->arena_pa = ((uint64_t)w->arena_buf.pa + 0xFFFULL) & ~0xFFFULL;
    w->block_pa = ((uint64_t)w->block_buf.pa + 0xFFFULL) & ~0xFFFULL;

    uint64_t cur = w->block_pa;
    for (uint32_t i = 0u; i < Z52_W5_R_COUNT; i++) {
        w->region[i] = cur;
        cur += rsz[i];
    }
    for (uint32_t i = 0u; i < Z52_W5_SLOTS; i++) {
        w->slot[i] = cur;
        cur += slot_sz;
    }
    w->width = Z52_W5_WIDTH;
    w->height = Z52_W5_HEIGHT;
    w->slot_bytes = slot_sz;
    w->hw_index = 0u;
    w->frames = 0u;
    w->hdr_bytes = 0u;

    int fail_rc = -5;

    /* 1. Bring up Wave5 hardware for client 4 (rate=8000; stock returns 1 on success) */
    if (fw_w5_bringup(FW_W5_LIVE_CLIENT, 8000u, w->arena_pa, FW_W5_LIVE_ARENA_BYTES) != 1u) {
        fail_rc = -5;
        goto fail_free;
    }
    uint32_t st = W5_CLIENT_STR(FW_W5_LIVE_CLIENT);
    if (st > 1u) { fail_rc = -6; goto fail_exit; }
    w->stream = st;

    /* 2. Open stream with noop callback */
    if (fw_w5_open(st, FW_W5_NOOP_CB_VA) != 0u) { fail_rc = -7; goto fail_exit; }

    /* Service scratch sits at R_USER + 256 KiB (disjoint from R_USER + 0x000..0x508 scaling list) */
    uint8_t *scr = (uint8_t *)(uintptr_t)(w->region[Z52_W5_R_USER] + 0x40000u);
    z52_mem_zero(scr, 0x1000u);

    /* 3. Configure (codec, w, aligned_h, kbps, 1, 0, 8, 8) + Register 0xF0 buffer table */
    w5_put32(scr + 0x00u, FW_W5_LIVE_CODEC_HEVC);
    w5_put32(scr + 0x04u, Z52_W5_WIDTH);
    w5_put32(scr + 0x08u, (Z52_W5_HEIGHT + 31u) & ~31u);
    w5_put32(scr + 0x0Cu, Z52_W5_KBPS);
    w5_put32(scr + 0x10u, 1u);
    w5_put32(scr + 0x14u, 0u);
    w5_put32(scr + 0x18u, 8u);
    w5_put32(scr + 0x1Cu, 8u);
    if (fw_w5_configure(scr, scr + 0x100u) != 0u) { fail_rc = -8; goto fail_exit; }

    w5_build_reg_table(w, scr + 0x200u, rsz);
    if (fw_w5_register(st, scr + 0x200u) != 0u) { fail_rc = -9; goto fail_exit; }

    /* 4. Build 0x24-byte mode-table entry & set HEVC 20 Mbps encoder parameters */
    uint8_t *mt = scr + 0x300u;
    mt[0x00u] = (uint8_t)FW_W5_LIVE_CODEC_HEVC; mt[0x01u] = 0u;
    mt[0x02u] = 0u; mt[0x03u] = 0u;
    mt[0x04u] = 8u; mt[0x05u] = 0u;
    mt[0x06u] = (uint8_t)(Z52_W5_WIDTH & 0xFFu); mt[0x07u] = (uint8_t)(Z52_W5_WIDTH >> 8);
    mt[0x08u] = (uint8_t)(Z52_W5_HEIGHT & 0xFFu); mt[0x09u] = (uint8_t)(Z52_W5_HEIGHT >> 8);
    mt[0x0Au] = 0u; mt[0x0Bu] = 0u;
    w5_put32(mt + 0x0Cu, 30000u);              /* fps num */
    w5_put32(mt + 0x10u, 1001u);               /* fps den */
    w5_put32(mt + 0x14u, 15u);                 /* GOP = 15 (0.5 s @ 30 fps) */
    w5_put32(mt + 0x18u, 1u);                  /* structure */
    w5_put32(mt + 0x1Cu, Z52_W5_KBPS * 1000u); /* bitrate bps */
    mt[0x20u] = 1u;

    fw_w5_params(mt, 0u, w->region[Z52_W5_R_USER], scr + 0x400u);
    if (fw_w5_set_params(st, scr + 0x400u, 0u) != 0u) { fail_rc = -10; goto fail_exit; }

    /* Wait for native Wave5 worker init completion (WSTATE == 2) */
    {
        uint64_t t0 = z52_mem_now_us();
        while (W5_WSTATE(st) != 2u) {
            if (W5_WSTATE(st) > 2u || __atomic_load_n(&w->release_req, __ATOMIC_ACQUIRE)) {
                fail_rc = -11;
                goto fail_exit;
            }
            if (z52_mem_now_us() - t0 >= 1000000ULL) {
                fail_rc = -12;
                goto fail_exit;
            }
            z52_rtos_sleep_ms(1u);
        }
    }

    /* 5. Extract VPS/SPS/PPS headers into retained R_USER reply slot */
    w5_hdr_reply_t *hr = (w5_hdr_reply_t *)(void *)(scr + W5_HDR_REPLY_OFF);
    z52_mem_zero(hr, (uint32_t)sizeof(*hr));
    if (fw_w5_headers(st, &hr->data, &hr->bytes, hr->lens) != 0u ||
        (hr->data >> 32) != (w->arena_pa >> 32)) {
        fail_rc = -13;
        goto fail_exit;
    }
    if (hr->data && hr->bytes > 0u && hr->bytes <= Z52_W5_HDR_MAX) {
        z52_mem_copy64(w->hdr_buf, (const void *)(uintptr_t)hr->data, hr->bytes);
        w->hdr_bytes = hr->bytes;
    }

    /* 6. Enter RUN state & submit 4-slot manual-trigger NV12 table */
    w5_put32(scr + 0x700u, 1u);
    w5_put32(scr + 0x704u, 1u);
    w5_put32(scr + 0x708u, 15u);
    w5_put32(scr + 0x70Cu, 15u);
    if (fw_w5_run(st, scr + 0x700u) != 0u) { fail_rc = -14; goto fail_exit; }

    {
        uint8_t *list = scr + 0x800u;
        uint64_t luma_span = (uint64_t)Z52_W5_WIDTH * ((Z52_W5_HEIGHT + 31u) & ~31u);
        for (uint32_t i = 0u; i < Z52_W5_SLOTS; i++) {
            w5_put64(list + i * 16u, w->slot[i]);
            w5_put64(list + i * 16u + 8u, w->slot[i] + luma_span);
        }
        if (fw_w5_submit(st, 0u, list) != 0u) { fail_rc = -15; goto fail_exit; }
    }

    w->native_instance = W5_INST_PTR(st);
    w->magic = Z52_W5_MAGIC;
    w->opens++;
    __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
    return 0;

fail_exit:
    (void)fw_w5_exit(FW_W5_LIVE_CLIENT);
fail_free:
    z52_imb_release(&w->block_buf);
    z52_imb_release(&w->arena_buf);
    w->arena_pa = 0ULL;
    w->block_pa = 0ULL;
    w->magic = 0u;
    w->err_count++;
    __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
    return fail_rc;
}

static void w5_copy_row_fast(uint8_t *dst, const uint8_t *src, uint32_t len) {
    uint32_t i = 0u;
    if ((((uintptr_t)dst | (uintptr_t)src) & 7u) == 0u) {
        typedef uint64_t __attribute__((__may_alias__)) w5_u64_a_t;
        w5_u64_a_t *d64 = (w5_u64_a_t *)(void *)dst;
        const w5_u64_a_t *s64 = (const w5_u64_a_t *)(const void *)src;
        uint32_t n64 = len >> 3;
        for (uint32_t k = 0u; k < n64; k++) d64[k] = s64[k];
        i = n64 << 3;
    }
    for (; i < len; i++) dst[i] = src[i];
}

static void w5_interp_row_vert(uint8_t *dst, const uint8_t *r0, const uint8_t *r1,
                               uint32_t len, uint32_t wy) {
    if (wy == 0u || r0 == r1) {
        w5_copy_row_fast(dst, r0, len);
        return;
    }
    uint32_t iwy = 256u - wy;
    uint32_t x = 0u;
#if defined(__aarch64__)
    uint8x8_t v_iwy = vdup_n_u8((uint8_t)iwy);
    uint8x8_t v_wy  = vdup_n_u8((uint8_t)wy);
    for (; x + 16u <= len; x += 16u) {
        uint8x16_t a = vld1q_u8(r0 + x);
        uint8x16_t b = vld1q_u8(r1 + x);
        uint16x8_t lo = vmlal_u8(vmull_u8(vget_low_u8(a), v_iwy), vget_low_u8(b), v_wy);
        uint16x8_t hi = vmlal_u8(vmull_u8(vget_high_u8(a), v_iwy), vget_high_u8(b), v_wy);
        vst1q_u8(dst + x, vcombine_u8(vrshrn_n_u16(lo, 8), vrshrn_n_u16(hi, 8)));
    }
#endif
    for (; x < len; x++) {
        dst[x] = (uint8_t)(((uint32_t)r0[x] * iwy + (uint32_t)r1[x] * wy + 128u) >> 8);
    }
}

#if defined(__aarch64__)
/* Exact 4->5 bilinear horizontal upscale for 1024 -> 1280 Y (15 px per NEON iteration). */
static void w5_scale_horiz_y_1024_to_1280_neon(uint8_t *drow, const uint8_t *vrow) {
    static const uint8_t k_idx_l[16] = { 0,0,1,2,3, 4,4,5,6,7, 8,8,9,10,11, 12 };
    static const uint8_t k_idx_r[16] = { 0,1,2,3,4, 4,5,6,7,8, 8,9,10,11,12, 12 };
    static const uint8_t k_wl[16]    = { 128,51,102,154,205, 128,51,102,154,205, 128,51,102,154,205, 128 };
    static const uint8_t k_wr[16]    = { 128,205,154,102,51, 128,205,154,102,51, 128,205,154,102,51, 128 };
    uint8x16_t idx_l = vld1q_u8(k_idx_l);
    uint8x16_t idx_r = vld1q_u8(k_idx_r);
    uint8x8_t wl_lo  = vld1_u8(k_wl);
    uint8x8_t wl_hi  = vld1_u8(k_wl + 8);
    uint8x8_t wr_lo  = vld1_u8(k_wr);
    uint8x8_t wr_hi  = vld1_u8(k_wr + 8);
    uint32_t sx = 0u, dx = 0u;
    for (; dx + 16u <= 1280u; dx += 15u, sx += 12u) {
        uint8x16_t src = vld1q_u8(vrow + sx);
        uint8x16_t a   = vqtbl1q_u8(src, idx_l);
        uint8x16_t b   = vqtbl1q_u8(src, idx_r);
        uint16x8_t lo  = vmlal_u8(vmull_u8(vget_low_u8(a), wl_lo), vget_low_u8(b), wr_lo);
        uint16x8_t hi  = vmlal_u8(vmull_u8(vget_high_u8(a), wl_hi), vget_high_u8(b), wr_hi);
        vst1q_u8(drow + dx, vcombine_u8(vrshrn_n_u16(lo, 8), vrshrn_n_u16(hi, 8)));
    }
    /* Tail 5 pixels (dx=1275..1279, sx=1020..1023; vrow[1024] == vrow[1023]) */
    drow[1275] = vrow[1020];
    drow[1276] = (uint8_t)(((uint32_t)vrow[1020] * 51u  + (uint32_t)vrow[1021] * 205u + 128u) >> 8);
    drow[1277] = (uint8_t)(((uint32_t)vrow[1021] * 102u + (uint32_t)vrow[1022] * 154u + 128u) >> 8);
    drow[1278] = (uint8_t)(((uint32_t)vrow[1022] * 154u + (uint32_t)vrow[1023] * 102u + 128u) >> 8);
    drow[1279] = (uint8_t)(((uint32_t)vrow[1023] * 205u + (uint32_t)vrow[1024] * 51u  + 128u) >> 8);
}

/* Exact 4->5 bilinear horizontal upscale for 512 -> 640 interleaved UV pairs (1024 -> 1280 B). */
static void w5_scale_horiz_uv_1024_to_1280_neon(uint8_t *drow, const uint8_t *vrow) {
    static const uint8_t k_idx_l[16] = { 0,1, 0,1, 2,3, 4,5, 6,7,  8,9, 8,9, 10,11 };
    static const uint8_t k_idx_r[16] = { 0,1, 2,3, 4,5, 6,7, 8,9,  8,9, 10,11, 12,13 };
    static const uint8_t k_wl[16]    = { 128,128, 51,51, 102,102, 154,154, 205,205, 128,128, 51,51, 102,102 };
    static const uint8_t k_wr[16]    = { 128,128, 205,205, 154,154, 102,102, 51,51, 128,128, 205,205, 154,154 };
    uint8x16_t idx_l = vld1q_u8(k_idx_l);
    uint8x16_t idx_r = vld1q_u8(k_idx_r);
    uint8x8_t wl_lo  = vld1_u8(k_wl);
    uint8x8_t wl_hi  = vld1_u8(k_wl + 8);
    uint8x8_t wr_lo  = vld1_u8(k_wr);
    uint8x8_t wr_hi  = vld1_u8(k_wr + 8);
    uint32_t sx = 0u, dx = 0u;
    for (; dx + 16u <= 1280u; dx += 10u, sx += 8u) {
        uint8x16_t src = vld1q_u8(vrow + sx);
        uint8x16_t a   = vqtbl1q_u8(src, idx_l);
        uint8x16_t b   = vqtbl1q_u8(src, idx_r);
        uint16x8_t lo  = vmlal_u8(vmull_u8(vget_low_u8(a), wl_lo), vget_low_u8(b), wr_lo);
        uint16x8_t hi  = vmlal_u8(vmull_u8(vget_high_u8(a), wl_hi), vget_high_u8(b), wr_hi);
        vst1q_u8(drow + dx, vcombine_u8(vrshrn_n_u16(lo, 8), vrshrn_n_u16(hi, 8)));
    }
    /* Tail 5 UV pairs (dx=1270..1279, sx=1016..1023; vrow[1024..1025] == vrow[1022..1023]) */
    for (uint32_t c = 0u; c < 2u; c++) {
        drow[1270 + c] = vrow[1016 + c];
        drow[1272 + c] = (uint8_t)(((uint32_t)vrow[1016 + c] * 51u  + (uint32_t)vrow[1018 + c] * 205u + 128u) >> 8);
        drow[1274 + c] = (uint8_t)(((uint32_t)vrow[1018 + c] * 102u + (uint32_t)vrow[1020 + c] * 154u + 128u) >> 8);
        drow[1276 + c] = (uint8_t)(((uint32_t)vrow[1020 + c] * 154u + (uint32_t)vrow[1022 + c] * 102u + 128u) >> 8);
        drow[1278 + c] = (uint8_t)(((uint32_t)vrow[1022 + c] * 205u + (uint32_t)vrow[1024 + c] * 51u  + 128u) >> 8);
    }
}
#endif

static void w5_scale_nv_to_slot(uint8_t *dst_nv12,
                                const uint8_t *src_y,
                                const uint8_t *src_uv,
                                uint32_t src_w,
                                uint32_t src_h,
                                uint32_t y_stride,
                                uint32_t uv_stride,
                                int is_nv12) {
    uint32_t coded_h = (Z52_W5_HEIGHT + 15u) & ~15u;
    uint32_t luma_pad_h = (Z52_W5_HEIGHT + 31u) & ~31u;
    uint32_t step_x = ((src_w - 1u) << 16) / (Z52_W5_WIDTH - 1u);
    uint32_t step_y = ((src_h - 1u) << 16) / (Z52_W5_HEIGHT - 1u);

    /* Separable 2-pass bilinear: vertical NEON (16 px) + horizontal NEON/1:1/scalar */
    uint8_t vrow[2048u + 32u] __attribute__((aligned(16)));

    if (src_w == Z52_W5_WIDTH && src_h == Z52_W5_HEIGHT) {
        for (uint32_t y = 0u; y < Z52_W5_HEIGHT; y++) {
            w5_copy_row_fast(dst_nv12 + (size_t)y * Z52_W5_STRIDE, src_y + (size_t)y * y_stride, Z52_W5_WIDTH);
        }
    } else {
        for (uint32_t y = 0u; y < Z52_W5_HEIGHT; y++) {
            uint32_t fy = y * step_y;
            uint32_t sy0 = fy >> 16;
            uint32_t sy1 = (sy0 + 1u < src_h) ? (sy0 + 1u) : (src_h - 1u);
            uint32_t wy = (fy >> 8) & 0xFFu;
            const uint8_t *r0 = src_y + (size_t)sy0 * y_stride;
            const uint8_t *r1 = src_y + (size_t)sy1 * y_stride;
            uint8_t *drow = dst_nv12 + (size_t)y * Z52_W5_STRIDE;
            w5_interp_row_vert(vrow, r0, r1, src_w, wy);
#if defined(__aarch64__)
            if (src_w == 1024u) {
                uint8_t last = vrow[1023u];
                for (uint32_t k = 0u; k < 16u; k++) vrow[1024u + k] = last;
                w5_scale_horiz_y_1024_to_1280_neon(drow, vrow);
                continue;
            }
#endif
            if (src_w == Z52_W5_WIDTH) {
                w5_copy_row_fast(drow, vrow, Z52_W5_WIDTH);
            } else {
                uint32_t fx = 0u;
                for (uint32_t x = 0u; x < Z52_W5_WIDTH; x++) {
                    uint32_t sx0 = fx >> 16;
                    uint32_t sx1 = (sx0 + 1u < src_w) ? (sx0 + 1u) : (src_w - 1u);
                    uint32_t wx = (fx >> 8) & 0xFFu;
                    drow[x] = (uint8_t)(((uint32_t)vrow[sx0] * (256u - wx) + (uint32_t)vrow[sx1] * wx + 128u) >> 8);
                    fx += step_x;
                }
            }
        }
    }
    const uint8_t *last_y = dst_nv12 + (size_t)(Z52_W5_HEIGHT - 1u) * Z52_W5_STRIDE;
    for (uint32_t py = Z52_W5_HEIGHT; py < coded_h; py++) {
        w5_copy_row_fast(dst_nv12 + (size_t)py * Z52_W5_STRIDE, last_y, Z52_W5_STRIDE);
    }

    uint8_t *dst_uv = dst_nv12 + (size_t)Z52_W5_STRIDE * luma_pad_h;
    uint32_t uv_src_h = is_nv12 ? (src_h >> 1) : src_h;
    uint32_t uv_src_cw = src_w >> 1;
    uint32_t dst_ch = Z52_W5_HEIGHT >> 1;
    uint32_t coded_ch = coded_h >> 1;
    uint32_t dst_cw = Z52_W5_WIDTH >> 1;
    uint32_t step_cx = ((uv_src_cw - 1u) << 16) / (dst_cw - 1u);
    uint32_t step_cy = ((uv_src_h - 1u) << 16) / (dst_ch - 1u);

    if (src_w == Z52_W5_WIDTH && src_h == Z52_W5_HEIGHT && is_nv12) {
        for (uint32_t cy = 0u; cy < dst_ch; cy++) {
            w5_copy_row_fast(dst_uv + (size_t)cy * Z52_W5_STRIDE, src_uv + (size_t)cy * uv_stride, Z52_W5_WIDTH);
        }
    } else {
        for (uint32_t cy = 0u; cy < dst_ch; cy++) {
            uint32_t fy = cy * step_cy;
            uint32_t sy0 = fy >> 16;
            uint32_t sy1 = (sy0 + 1u < uv_src_h) ? (sy0 + 1u) : (uv_src_h - 1u);
            uint32_t wy = (fy >> 8) & 0xFFu;
            const uint8_t *r0 = src_uv + (size_t)sy0 * uv_stride;
            const uint8_t *r1 = src_uv + (size_t)sy1 * uv_stride;
            uint8_t *drow = dst_uv + (size_t)cy * Z52_W5_STRIDE;
            w5_interp_row_vert(vrow, r0, r1, src_w, wy);
#if defined(__aarch64__)
            if (src_w == 1024u) {
                uint8_t lu = vrow[1022u], lv = vrow[1023u];
                for (uint32_t k = 0u; k < 16u; k += 2u) { vrow[1024u + k] = lu; vrow[1025u + k] = lv; }
                w5_scale_horiz_uv_1024_to_1280_neon(drow, vrow);
                continue;
            }
#endif
            if (src_w == Z52_W5_WIDTH) {
                w5_copy_row_fast(drow, vrow, Z52_W5_WIDTH);
            } else {
                uint32_t fx = 0u;
                for (uint32_t cx = 0u; cx < dst_cw; cx++) {
                    uint32_t sx0 = fx >> 16;
                    uint32_t sx1 = (sx0 + 1u < uv_src_cw) ? (sx0 + 1u) : (uv_src_cw - 1u);
                    uint32_t wx = (fx >> 8) & 0xFFu;
                    uint32_t iwx = 256u - wx;
                    uint32_t o0 = sx0 << 1, o1 = sx1 << 1;
                    drow[cx << 1]        = (uint8_t)(((uint32_t)vrow[o0] * iwx + (uint32_t)vrow[o1] * wx + 128u) >> 8);
                    drow[(cx << 1) + 1u] = (uint8_t)(((uint32_t)vrow[o0 + 1u] * iwx + (uint32_t)vrow[o1 + 1u] * wx + 128u) >> 8);
                    fx += step_cx;
                }
            }
        }
    }
    const uint8_t *last_uv = dst_uv + (size_t)(dst_ch - 1u) * Z52_W5_STRIDE;
    for (uint32_t pcy = dst_ch; pcy < coded_ch; pcy++) {
        w5_copy_row_fast(dst_uv + (size_t)pcy * Z52_W5_STRIDE, last_uv, Z52_W5_STRIDE);
    }
}

static int w5_au_is_hevc_idr(const uint8_t *buf, uint32_t len) {
    uint32_t i = 0u;
    while (i + 4u < len) {
        if (buf[i] == 0u && buf[i + 1u] == 0u) {
            uint32_t sc = 0u;
            if (buf[i + 2u] == 1u) sc = 3u;
            else if (buf[i + 2u] == 0u && buf[i + 3u] == 1u) sc = 4u;
            if (sc != 0u && i + sc < len) {
                uint8_t ntype = (uint8_t)((buf[i + sc] >> 1) & 0x3Fu);
                if (ntype >= 16u && ntype <= 21u) return 1;
                i += sc;
                continue;
            }
        }
        i++;
    }
    return 0;
}

static void w5_copy_from_bs(uint8_t *dst, uint64_t pa, uint32_t len) {
    uint64_t wb = z52_mem_to_cacheable(pa, len);
    const uint8_t *src = (const uint8_t *)(uintptr_t)(wb ? wb : pa);
    if (wb) {
        fw_dcache_inv((void *)(uintptr_t)wb, len);
    }
    w5_copy_row_fast(dst, src, len);
}

static void w5_move_down_fast(uint8_t *dst, const uint8_t *src, uint32_t len) {
    /* dst < src always; forward 64-bit copy is safe when (src - dst) >= 8 */
    uint32_t i = 0u;
    if ((uintptr_t)(src - dst) >= 8u && ((((uintptr_t)dst | (uintptr_t)src) & 7u) == 0u)) {
        typedef uint64_t __attribute__((__may_alias__)) w5_u64_a_t;
        w5_u64_a_t *d64 = (w5_u64_a_t *)(void *)dst;
        const w5_u64_a_t *s64 = (const w5_u64_a_t *)(const void *)src;
        uint32_t n64 = len >> 3;
        for (uint32_t k = 0u; k < n64; k++) d64[k] = s64[k];
        i = n64 << 3;
    }
    for (; i < len; i++) dst[i] = src[i];
}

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
                     int *out_is_idr) {
    if (!w || !src_y || !src_uv || !dst_au || !out_bytes ||
        src_w < 2u || src_w > 2048u || src_h < 2u ||
        y_stride < src_w || uv_stride < src_w) return -1;
    if (!z52_w5_is_alive(w)) return -2;
    if (__atomic_load_n(&w->release_req, __ATOMIC_ACQUIRE)) return -3;

    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&w->busy, &expected, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return -4;
    }
    /* Re-verify alive & release_req AFTER acquiring busy=1 (closes close/preempt TOCTOU) */
    if (!z52_w5_is_alive(w) || __atomic_load_n(&w->release_req, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
        return -3;
    }

    int rc = 0;
    uint32_t slot_idx = w->frames % Z52_W5_SLOTS;
    uint64_t slot_pa = w->slot[slot_idx];
    uint64_t slot_wb = z52_mem_to_cacheable(slot_pa, w->slot_bytes);
    uint8_t *slot_va = (uint8_t *)(uintptr_t)(slot_wb ? slot_wb : slot_pa);

    w5_scale_nv_to_slot(slot_va, src_y, src_uv, src_w, src_h, y_stride, uv_stride, is_nv12);
    if (slot_wb) {
        fw_dcache_clean(slot_va, w->slot_bytes);
    }

    uint32_t info_idx = w->hw_index % FW_W5_INFO_RING_COUNT;
    volatile uint8_t *info = W5_INFO(w->stream, info_idx);
    uint32_t stamp = w->hw_index * 3000u;

    uint32_t req_force = (w->frames == 0u || force_idr) ? 1u : 0u;
    if (fw_w5_trigger(w->stream, 0u, slot_idx, 0u, req_force) != 0u) {
        rc = -5;
        goto done;
    }

    /* Bounded poll for hardware completion in INFO(stream, info_idx) matching stamp */
    uint64_t t0 = z52_mem_now_us();
    uint32_t bs_bytes = 0u;
    uint64_t bs_addr = 0ULL;
    while (1) {
        uint64_t a = *(volatile uint64_t *)(info + 0x00u);
        uint32_t sz = *(volatile uint32_t *)(info + 0x08u);
        uint32_t pts90 = *(volatile uint32_t *)(info + 0x60u);
        if (pts90 == stamp && sz != 0u && (a >> 32) == (w->arena_pa >> 32)) {
            bs_addr = a;
            bs_bytes = sz;
            break;
        }
        if (__atomic_load_n(&w->release_req, __ATOMIC_ACQUIRE)) { rc = -6; goto done; }
        if (z52_mem_now_us() - t0 > W5_WAIT_US) { rc = -7; goto done; }
        z52_rtos_sleep_ms(1u);
    }

    uint64_t bs0 = w->region[Z52_W5_R_BS0];
    uint64_t bs_end = w->region[Z52_W5_R_BS1] + 0x200000u;
    int wrapped = (*(volatile uint32_t *)(info + 0x0Cu) != 0u) ? 1 : 0;
    if (bs_addr < bs0 || bs_addr >= bs_end ||
        w->hdr_bytes > dst_cap || bs_bytes > dst_cap - w->hdr_bytes ||
        (!wrapped && bs_bytes > bs_end - bs_addr)) {
        *(volatile uint32_t *)(info + 0x08u) = 0u;
        w->hw_index++;
        w->frames++;
        rc = -8;
        goto done;
    }

    /* Copy bitstream (handling 4 MiB ring wrap when info+0x0c != 0) into dst_au */
    uint32_t hdr_room = w->hdr_bytes;
    uint8_t *raw_dst = dst_au + hdr_room;
    if (wrapped) {
        uint64_t a1 = *(volatile uint64_t *)(info + 0x10u);
        uint32_t n1 = *(volatile uint32_t *)(info + 0x18u);
        uint64_t a2 = *(volatile uint64_t *)(info + 0x20u);
        uint32_t n2 = *(volatile uint32_t *)(info + 0x28u);
        if (a1 < bs0 || a1 >= bs_end || n1 > bs_end - a1 ||
            a2 < bs0 || a2 >= bs_end || n2 > bs_end - a2 ||
            n1 > bs_bytes || bs_bytes - n1 != n2) {
            *(volatile uint32_t *)(info + 0x08u) = 0u;
            w->hw_index++;
            w->frames++;
            rc = -9;
            goto done;
        }
        w5_copy_from_bs(raw_dst, a1, n1);
        w5_copy_from_bs(raw_dst + n1, a2, n2);
    } else {
        w5_copy_from_bs(raw_dst, bs_addr, bs_bytes);
    }
    *(volatile uint32_t *)(info + 0x08u) = 0u;

    int is_idr = w5_au_is_hevc_idr(raw_dst, bs_bytes);
    uint32_t written = 0u;
    if (is_idr && hdr_room > 0u) {
        z52_mem_copy64(dst_au, w->hdr_buf, hdr_room);
        written = hdr_room + bs_bytes;
    } else {
        /* Shift down to dst_au[0] when no header prefix needed */
        if (hdr_room > 0u) {
            w5_move_down_fast(dst_au, raw_dst, bs_bytes);
        }
        written = bs_bytes;
    }

    *out_bytes = written;
    if (out_is_idr) *out_is_idr = is_idr;
    w->hw_index++;
    w->frames++;

done:
    if (rc != 0) w->err_count++;
    __atomic_store_n(&w->busy, 0u, __ATOMIC_RELEASE);
    return rc;
}

void z52_w5_close(z52_w5_ctx_t *w) {
    if (!w) return;
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&w->close_lock, &expected, 1u, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        /* Another thread is already tearing down Wave5 + PID 0x29: wait until teardown finishes
         * so preemption callers never return into stock bringup mid-close. */
        Z52_RTOS_WAIT_UNTIL_US(
            __atomic_load_n(&w->close_lock, __ATOMIC_ACQUIRE) == 0u, W5_PREEMPT_WAIT_US, 1u);
        return;
    }
    if (z52_w5_is_alive(w)) {
        uint32_t st = w->stream;
        uint32_t k = w->frames % Z52_W5_SLOTS;
        if (fw_w5_stop(st) == 0u) {
            uint32_t st0[9];
            uint64_t ad0[9];
            for (uint32_t i = 0u; i < 9u; i++) {
                volatile uint8_t *e = W5_INFO(st, i);
                st0[i] = *(volatile uint32_t *)(e + 0x60u);
                ad0[i] = *(volatile uint64_t *)(e + 0x00u);
            }
            if (fw_w5_trigger(st, 0u, k, 0u, 0u) == 0u) {
                uint64_t t0 = z52_mem_now_us();
                int done = 0;
                while (!done && (z52_mem_now_us() - t0) < 500000ULL) {
                    for (uint32_t i = 0u; i < 9u; i++) {
                        volatile uint8_t *e = W5_INFO(st, i);
                        if (*(volatile uint32_t *)(e + 0x08u) != 0u &&
                            (*(volatile uint32_t *)(e + 0x60u) != st0[i] ||
                             *(volatile uint64_t *)(e + 0x00u) != ad0[i])) {
                            done = 1;
                            break;
                        }
                    }
                    if (!done) z52_rtos_sleep_ms(1u);
                }
            }
            (void)fw_w5_trigger(st, 0u, (k + 1u) % Z52_W5_SLOTS, 0u, 0u);
            Z52_RTOS_WAIT_UNTIL_US(W5_WSTATE(st) == 5u, 1000000ULL, 1u);
        }
        (void)fw_w5_finish(st);
        (void)fw_w5_exit(FW_W5_LIVE_CLIENT);
        Z52_RTOS_WAIT_UNTIL_US(W5_RD64(FW_W5_VDI_BASE_VA) == 0ULL, 1000000ULL, 1u);
        w->closes++;
    }
    z52_imb_release(&w->block_buf);
    z52_imb_release(&w->arena_buf);
    w->arena_pa = 0ULL;
    w->block_pa = 0ULL;
    w->magic = 0u;
    w->native_instance = 0ULL;
    __atomic_store_n(&w->release_req, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&w->close_lock, 0u, __ATOMIC_RELEASE);
}

void z52_w5_preempt(z52_w5_ctx_t *w) {
    if (!w) return;
    __atomic_store_n(&w->release_req, 1u, __ATOMIC_RELEASE);
    if (!w->magic && !w->arena_buf.desc && !w->block_buf.desc &&
        !__atomic_load_n(&w->busy, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&w->release_req, 0u, __ATOMIC_RELEASE);
        return;
    }
    w->preempts++;
    Z52_RTOS_WAIT_UNTIL_US(
        __atomic_load_n(&w->busy, __ATOMIC_ACQUIRE) == 0u, W5_PREEMPT_WAIT_US, 1u);
    if (__atomic_load_n(&w->busy, __ATOMIC_ACQUIRE) == 0u) {
        z52_w5_close(w);
    }
}

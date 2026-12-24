/*
 * Nikon Z5 II (C1.20) `--profile debug` Observer FrameSample submodule.
 *
 * Bounded LiveView descriptor + NV12/NV16 YUV ROI snapshot via z52_mem_to_cacheable()
 * + dcache_inv before every DMA read + IEEE 802.3 CRC32.
 * Pure-RO (data=0 B, bss=0 B, zero libc/libm).
 */
#include "z52_observer_internal.h"

static inline void obs_dcache_inv_nodsb(const void *addr, uint64_t len) {
#ifdef Z52_OBS_HOST_TEST
    z52_obs_host_note_dcache_inv(addr, len);
#else
    z52_mem_dcache_inv_nodsb(addr, len);
#endif
}

static inline void obs_dsb_sy(void) {
#ifndef Z52_OBS_HOST_TEST
    z52_mem_dsb_sy();
#endif
}

void z52_obs_capture_frame_sample(uint64_t req) {
    z52_observer_ram_t *obs = obs_ram();
    if (obs->magic != Z52_OBS_MAGIC) {
        return;
    }
    if (__atomic_load_n(&obs->frame.state, __ATOMIC_ACQUIRE) != Z52_OBS_FS_ARMED) {
        return;
    }
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) {
        return;
    }
    /* Only sample cmd_type == 0 (LiveView Direct Input) */
    if (*(volatile const uint32_t *)(uintptr_t)req != 0u) {
        return;
    }

    z52_lv_geom_t g;
    z52_lv_read_drv_geom(req, &g);
    uint64_t desc = req + 0x08ULL;
    uint64_t raw_y = 0ULL, y_pa = 0ULL, y_va = 0ULL, y_bytes = 0ULL;
    if (!z52_lv_validate_8bit_y(desc, &g, &raw_y, &y_pa, &y_va, &y_bytes)) {
        return;
    }

    uint32_t expected = Z52_OBS_FS_ARMED;
    if (!__atomic_compare_exchange_n(
            &obs->frame.state, &expected, Z52_OBS_FS_CAPTURING, 0,
            __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        return;
    }

    /* Compute bounded ROI strictly inside active crop box and Z52_OBS_FRAME_BUF_MAX */
    uint32_t roi_w = obs->req_roi_w ? obs->req_roi_w : 64u;
    uint32_t roi_h = obs->req_roi_h ? obs->req_roi_h : 64u;
    uint32_t roi_x = obs->req_roi_x & ~1u;
    uint32_t roi_y = obs->req_roi_y & ~1u;
    uint32_t inc_uv = obs->req_include_uv ? 1u : 0u;

    if (roi_w > g.crop_w) roi_w = g.crop_w;
    if (roi_h > g.crop_h) roi_h = g.crop_h;
    roi_w &= ~1u;
    roi_h &= ~1u;
    if (roi_w < 2u) roi_w = 2u;
    if (roi_h < 2u) roi_h = 2u;
    if (roi_x > g.crop_w - roi_w) roi_x = (g.crop_w - roi_w) & ~1u;
    if (roi_y > g.crop_h - roi_h) roi_y = (g.crop_h - roi_h) & ~1u;

    int is_nv12 = (g.fmt == FW_LV_FMT_NV12_8BIT) ? 1 : 0;
    /* Shrink roi_h if requested Y(+UV) exceeds 14 KiB buffer */
    while (roi_h > 2u) {
        uint32_t y_need = roi_w * roi_h;
        uint32_t uv_need = inc_uv ? (roi_w * (is_nv12 ? (roi_h >> 1) : roi_h)) : 0u;
        if (y_need + uv_need <= Z52_OBS_FRAME_BUF_MAX) {
            break;
        }
        roi_h -= 2u;
    }
    if (roi_w * roi_h > Z52_OBS_FRAME_BUF_MAX) {
        roi_w = (Z52_OBS_FRAME_BUF_MAX / roi_h) & ~1u;
        if (roi_w < 2u) roi_w = 2u;
    }

    uint32_t y_copied = roi_w * roi_h;
    uint32_t uv_copied = 0u;
    uint64_t raw_uv = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_UV_VA_OFF);
    uint64_t uv_pa = 0ULL;
    uint64_t uv_va = 0ULL;

    /* Copy Y ROI via WB cacheable VA (from z52_mem_to_cacheable) with dcache_inv BEFORE read */
    const uint8_t *y_base = (const uint8_t *)(uintptr_t)y_va;
    for (uint32_t r = 0u; r < roi_h; r++) {
        uint64_t off = (uint64_t)(roi_y + r) * (uint64_t)g.ystride + (uint64_t)g.crop_x0 + (uint64_t)roi_x;
        if (off + roi_w <= y_bytes) {
            obs_dcache_inv_nodsb(y_base + off, roi_w);
        }
    }
    obs_dsb_sy();

    uint32_t dst_off = 0u;
    for (uint32_t r = 0u; r < roi_h; r++) {
        uint64_t off = (uint64_t)(roi_y + r) * (uint64_t)g.ystride + (uint64_t)g.crop_x0 + (uint64_t)roi_x;
        if (off + roi_w <= y_bytes && dst_off + roi_w <= Z52_OBS_FRAME_BUF_MAX) {
            z52_mem_copy64(obs->frame_buf + dst_off, y_base + off, roi_w);
            dst_off += roi_w;
        }
    }
    y_copied = dst_off;

    /* Optional UV ROI via z52_mem_to_cacheable() + dcache_inv BEFORE read */
    if (inc_uv && g.uvstride > 0u && g.uvstride <= 4096u &&
        g.crop_x0 + roi_x + roi_w <= g.uvstride) {
        uint32_t uy0 = (uint32_t)g.crop_y0;
        uint32_t uv_y0 = is_nv12 ? (uy0 >> 1) : uy0;
        uint32_t uv_crop_h = is_nv12 ? ((g.crop_h + 1u) >> 1) : g.crop_h;
        uint32_t uv_roi_y = is_nv12 ? (roi_y >> 1) : roi_y;
        uint32_t uv_roi_h = is_nv12 ? (roi_h >> 1) : roi_h;
        uint64_t uv_addr = raw_uv + (uint64_t)g.uvstride * (uint64_t)uv_y0;
        uint64_t uv_bytes = (uint64_t)g.uvstride * (uint64_t)uv_crop_h;
        if (uv_addr >= raw_uv && uv_bytes > 0ULL &&
            dst_off + roi_w * uv_roi_h <= Z52_OBS_FRAME_BUF_MAX) {
            uv_pa = z52_mem_to_pa(uv_addr, uv_bytes);
            uv_va = z52_mem_to_cacheable(uv_addr, uv_bytes);
            if (uv_pa != 0ULL && uv_va != 0ULL) {
                const uint8_t *uv_base = (const uint8_t *)(uintptr_t)uv_va;
                for (uint32_t r = 0u; r < uv_roi_h; r++) {
                    uint64_t off = (uint64_t)(uv_roi_y + r) * (uint64_t)g.uvstride
                                 + (uint64_t)g.crop_x0 + (uint64_t)roi_x;
                    if (off + roi_w <= uv_bytes) {
                        obs_dcache_inv_nodsb(uv_base + off, roi_w);
                    }
                }
                obs_dsb_sy();
                for (uint32_t r = 0u; r < uv_roi_h; r++) {
                    uint64_t off = (uint64_t)(uv_roi_y + r) * (uint64_t)g.uvstride
                                 + (uint64_t)g.crop_x0 + (uint64_t)roi_x;
                    if (off + roi_w <= uv_bytes && dst_off + roi_w <= Z52_OBS_FRAME_BUF_MAX) {
                        z52_mem_copy64(obs->frame_buf + dst_off, uv_base + off, roi_w);
                        dst_off += roi_w;
                        uv_copied += roi_w;
                    }
                }
            }
        }
    }

    z52_obs_frame_hdr_t *fh = &obs->frame;
    fh->magic       = Z52_OBS_FS_MAGIC;
    fh->frame_seq   = fh->frame_seq + 1u;
    fh->disp_state  = g.disp_state;
    fh->cntpct_el0  = obs_read_cntpct();
    fh->fmt         = g.fmt;
    fh->buf_w       = g.buf_w;
    fh->buf_h       = g.buf_h;
    fh->ystride     = g.ystride;
    fh->uvstride    = g.uvstride;
    fh->crop_x0     = g.crop_x0;
    fh->crop_y0     = g.crop_y0;
    fh->crop_w      = g.crop_w;
    fh->crop_h      = g.crop_h;
    fh->roi_x       = roi_x;
    fh->roi_y       = roi_y;
    fh->roi_w       = roi_w;
    fh->roi_h       = roi_h;
    fh->include_uv  = (uv_copied > 0u) ? 1u : 0u;
    fh->raw_y_va    = raw_y;
    fh->raw_uv_va   = raw_uv;
    fh->y_pa        = y_pa;
    fh->uv_pa       = uv_pa;
    fh->y_bytes     = y_copied;
    fh->uv_bytes    = uv_copied;
    fh->total_bytes = dst_off;
    fh->crc32       = z52_obs_crc32(obs->frame_buf, dst_off);

    __atomic_store_n(&fh->state, Z52_OBS_FS_READY, __ATOMIC_RELEASE);
}

uint32_t z52_obs_cmd_sample_arm(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    if (req_len < sizeof(z52_obs_sample_arm_req_t) || max_resp_len < sizeof(z52_obs_frame_hdr_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_sample_arm_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));

    if (req.op == Z52_OBS_SAMPLE_OP_CANCEL) {
        uint32_t cur = __atomic_load_n(&obs->frame.state, __ATOMIC_ACQUIRE);
        if (cur == Z52_OBS_FS_ARMED) {
            (void)__atomic_compare_exchange_n(
                &obs->frame.state, &cur, Z52_OBS_FS_IDLE, 0,
                __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
        }
    } else if (req.op == Z52_OBS_SAMPLE_OP_ARM) {
        uint32_t cur = __atomic_load_n(&obs->frame.state, __ATOMIC_ACQUIRE);
        if (cur == Z52_OBS_FS_CAPTURING) {
            return Z52_OBS_ST_ERR_FAULT;
        }
        if (cur == Z52_OBS_FS_ARMED) {
            /* Atomically disarm before mutating req_roi_* so LiveView cannot enter CAPTURING concurrently */
            if (!__atomic_compare_exchange_n(
                    &obs->frame.state, &cur, Z52_OBS_FS_IDLE, 0,
                    __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                return Z52_OBS_ST_ERR_FAULT;
            }
        }
        obs->req_roi_x      = req.roi_x;
        obs->req_roi_y      = req.roi_y;
        obs->req_roi_w      = req.roi_w;
        obs->req_roi_h      = req.roi_h;
        obs->req_include_uv = req.include_uv ? 1u : 0u;
        __atomic_store_n(&obs->frame.state, Z52_OBS_FS_ARMED, __ATOMIC_RELEASE);
    } else if (req.op != Z52_OBS_SAMPLE_OP_STATUS) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }

    z52_obs_frame_hdr_t hdr_snap;
    z52_mem_copy64(&hdr_snap, &obs->frame, sizeof(hdr_snap));
    z52_mem_copy64(resp_buf, &hdr_snap, sizeof(hdr_snap));
    *out_len = (uint32_t)sizeof(hdr_snap);
    return Z52_OBS_ST_OK;
}

uint32_t z52_obs_cmd_sample_read(
    z52_observer_ram_t *obs,
    const uint8_t *req_buf,
    uint32_t req_len,
    uint8_t *resp_buf,
    uint32_t max_resp_len,
    uint32_t *out_len) {
    if (req_len < sizeof(z52_obs_sample_read_req_t) || max_resp_len < sizeof(z52_obs_sample_read_resp_t)) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    z52_obs_sample_read_req_t req;
    z52_mem_copy64(&req, req_buf, sizeof(req));

    uint32_t st = __atomic_load_n(&obs->frame.state, __ATOMIC_ACQUIRE);
    if (st != Z52_OBS_FS_READY) {
        z52_obs_sample_read_resp_t empty;
        z52_mem_zero(&empty, sizeof(empty));
        empty.state = st;
        z52_mem_copy64(resp_buf, &empty, sizeof(empty));
        *out_len = (uint32_t)sizeof(empty);
        return Z52_OBS_ST_OK;
    }

    uint32_t total = obs->frame.total_bytes;
    if (total > Z52_OBS_FRAME_BUF_MAX) total = Z52_OBS_FRAME_BUF_MAX;
    if (req.offset > total) {
        return Z52_OBS_ST_ERR_BAD_ARG;
    }
    uint32_t max_chunk = max_resp_len - (uint32_t)sizeof(z52_obs_sample_read_resp_t);
    uint32_t rem = total - req.offset;
    uint32_t want = (req.max_bytes == 0u || req.max_bytes > max_chunk) ? max_chunk : req.max_bytes;
    if (want > rem) want = rem;

    uint8_t *dst = resp_buf + sizeof(z52_obs_sample_read_resp_t);
    if (want > 0u) {
        z52_mem_copy64(dst, obs->frame_buf + req.offset, want);
    }

    z52_obs_sample_read_resp_t resp;
    resp.offset       = req.offset;
    resp.chunk_len    = want;
    resp.total_bytes  = total;
    resp.chunk_crc32  = z52_obs_crc32(dst, want);
    resp.sample_crc32 = obs->frame.crc32;
    resp.state        = st;
    z52_mem_copy64(resp_buf, &resp, sizeof(resp));
    *out_len = (uint32_t)sizeof(resp) + want;
    return Z52_OBS_ST_OK;
}

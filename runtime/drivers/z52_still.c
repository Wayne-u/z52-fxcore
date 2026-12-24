#include "z52_still.h"

static inline uint32_t rd_u32(const void *base, uint32_t off) {
    return *(const uint32_t *)((const uint8_t *)base + off);
}

static inline uint16_t rd_u16(const void *base, uint32_t off) {
    return *(const uint16_t *)((const uint8_t *)base + off);
}

static inline uint64_t rd_u64(const void *base, uint32_t off) {
    return *(const uint64_t *)((const uint8_t *)base + off);
}

static inline uint8_t rd_u8(const void *base, uint32_t off) {
    return *(const uint8_t *)((const uint8_t *)base + off);
}

static inline void wr_u32(void *base, uint32_t off, uint32_t v) {
    *(uint32_t *)((uint8_t *)base + off) = v;
}

static inline void wr_u64(void *base, uint32_t off, uint64_t v) {
    *(uint64_t *)((uint8_t *)base + off) = v;
}

static int addr_range_in_img_bank(uint64_t addr, uint64_t len) {
    if (addr == 0ULL || len == 0ULL) {
        return 0;
    }
    if (addr > UINT64_MAX - len) {
        return 0;
    }
    uint64_t pa = addr;
    if ((pa >> 34) == 3ULL) {
        pa -= FW_MMU_CACHE_ALIAS_OFFSET;
    }
    if (pa < FW_MMU_IMG_PA_BASE || pa > FW_MMU_IMG_PA_LIMIT) {
        return 0;
    }
    if (len > FW_MMU_IMG_PA_LIMIT - pa) {
        return 0;
    }
    return 1;
}

uint32_t z52_still_compute_tenc_len(uint16_t w, uint16_t h, uint32_t k, uint32_t req_type) {
    if (w == 0u || h == 0u || k == 0u) {
        return 0u;
    }
    if (req_type != FW_STILL_REQ_HE_PRECAP && req_type != Z52_STILL_REQ_ALT_0A && req_type != 0u) {
        return 0u;
    }
    uint64_t wh = (uint64_t)w * (uint64_t)h;
    if (wh == 0ULL || (uint64_t)k > (0xFFFFFFFFULL / wh)) {
        return 0u;
    }
    uint32_t prod32 = (uint32_t)(wh * (uint64_t)k);
    /* Exact 0x40E55290..338 division by 80: (prod32 * 0xCCCCCCCD) >> 38 */
    uint32_t q = (uint32_t)(((uint64_t)prod32 * 0xCCCCCCCDULL) >> 38);
    if (req_type == Z52_STILL_REQ_ALT_0A) {
        if (q > 0xFFFFFFFFu - 0x1FFu) {
            return 0u;
        }
        return (q + 0x1FFu) & 0x07FFFE00u;
    }
    return q & 0x03FFFE00u;
}

int z52_still_validate_he_strip(const void *e_obj, uint32_t req_type, z52_he_strip_view_t *out) {
    if (!e_obj || !out || req_type != FW_STILL_REQ_HE_PRECAP) {
        return 0;
    }

    uint64_t alloc_va = rd_u64(e_obj, Z52_E_OFF_ALLOC_INFO);
    if (alloc_va == 0ULL) {
        return 0;
    }
    const void *alloc_info = (const void *)(uintptr_t)alloc_va;
    uint64_t raw_base = rd_u64(alloc_info, Z52_E_ALLOC_OFF_BASE);
    uint32_t raw_cap  = rd_u32(alloc_info, Z52_E_ALLOC_OFF_CAP);
    uint64_t aligned_ptr = rd_u64(e_obj, FW_E_OFF_DATA_PTR);
    uint32_t comp     = rd_u32(e_obj, Z52_E_OFF_COMP);
    uint32_t bit_code = rd_u32(e_obj, Z52_E_OFF_BIT_CODE);
    uint16_t width    = rd_u16(e_obj, FW_E_OFF_WIDTH);
    uint16_t height   = rd_u16(e_obj, FW_E_OFF_HEIGHT);

    if (comp != Z52_STILL_RAW_COMP_HE) {
        return 0;
    }
    /* Match 0x40CC1630 even-dimension TENC bounds */
    if (width < 640u || width > 8542u || (width & 1u) != 0u ||
        height < 64u || height > 8190u || (height & 1u) != 0u) {
        return 0;
    }
    if (raw_base == 0ULL || raw_cap == 0u || aligned_ptr == 0ULL) {
        return 0;
    }
    if (raw_base > UINT64_MAX - 0x1FFULL) {
        return 0;
    }
    if ((aligned_ptr & 0x1FFULL) != 0ULL) {
        return 0;
    }
    uint64_t expected_aligned = (raw_base + 0x1FFULL) & ~0x1FFULL;
    if (aligned_ptr != expected_aligned) {
        return 0;
    }
    if (raw_base > UINT64_MAX - (uint64_t)raw_cap) {
        return 0;
    }
    uint64_t align_delta = aligned_ptr - raw_base;
    if ((uint64_t)raw_cap < align_delta) {
        return 0;
    }
    uint32_t usable_cap = raw_cap - (uint32_t)align_delta;

    uint32_t tenc_len = z52_still_compute_tenc_len(width, height, Z52_STILL_TENC_K_HE, req_type);
    if (tenc_len == 0u || (tenc_len & 0x1FFu) != 0u || tenc_len > usable_cap) {
        return 0;
    }
    if (aligned_ptr > UINT64_MAX - (uint64_t)tenc_len) {
        return 0;
    }
    if (!addr_range_in_img_bank(raw_base, (uint64_t)raw_cap) ||
        !addr_range_in_img_bank(aligned_ptr, (uint64_t)tenc_len)) {
        return 0;
    }

    out->raw_base    = raw_base;
    out->aligned_ptr = aligned_ptr;
    out->raw_cap     = raw_cap;
    out->usable_cap  = usable_cap;
    out->tenc_len    = tenc_len;
    out->comp        = comp;
    out->bit_code    = bit_code;
    out->width       = width;
    out->height      = height;
    return 1;
}

uint32_t z52_still_read_normal_quality_pref(void) {
    return fw_prop_get_u32(FW_PROP_ID_USER_QUAL);
}

uint32_t z52_still_read_movie_rec_state(void) {
#ifdef Z52_STILL_HOST_TEST
    return z52_still_host_movie_rec_state();
#else
    return *(const volatile uint32_t *)(uintptr_t)FW_STILL_MOVIE_REC_STATE_VA;
#endif
}

uint32_t z52_still_read_precap_depth(void) {
#ifdef Z52_STILL_HOST_TEST
    return z52_still_host_precap_depth();
#else
    return *(const volatile uint32_t *)(uintptr_t)FW_STILL_PRECAP_DEPTH_VA;
#endif
}

int z52_still_is_hsfc_c15_c30_eligible(void) {
    if (z52_still_read_movie_rec_state() >= 2u) {
        return 0;
    }
    if (fw_prop_get_u32(FW_PROP_ID_HSFC_ENABLE) != 1u) {
        return 0;
    }
    uint32_t speed = fw_prop_get_u32(FW_PROP_ID_HSFC_SPEED);
    if (speed != FW_HSFC_SPEED_C15 && speed != FW_HSFC_SPEED_C30) {
        return 0;
    }
    if (fw_prop_get_u32(FW_PROP_ID_SPECIAL_CAP) != 0u) {
        return 0;
    }
    if (fw_prop_get_u32(FW_PROP_ID_EFF_IMG_AREA) != FW_IMG_AREA_FX) {
        return 0;
    }
    if (fw_prop_get_u32(FW_PROP_ID_ASPECT) != 0u) {
        return 0;
    }
    if (fw_prop_get_u32(FW_PROP_ID_TONE_MODE) != 0u) {
        return 0;
    }
    return 1;
}

uint32_t z52_still_free_he_strip(void *e_obj) {
    if (!e_obj) {
        return 0u;
    }
    return fw_he_strip_free(e_obj);
}

void z52_still_query_pools(z52_still_pool_status_t *out) {
    if (!out) {
        return;
    }
    out->free_3f = fw_imb_pool_free_query(FW_IMB_PID_HE_STRIP, FW_IMB_HE_STRIP_CAP_FX);
    out->free_3e = fw_imb_pool_free_query(FW_IMB_PID_Y_STREAM, 2u * FW_IMB_PID_Y_UNIT_BYTES);
    out->free_29 = fw_imb_pool_free_query(FW_IMB_PID_RAW_WORK, 0u);
    out->free_35 = fw_imb_pool_free_query(FW_IMB_PID_FILE_G1, 0u);
}

int z52_still_build_raw_desc(uint32_t desc[8], const z52_he_strip_view_t *view, uint32_t bit_code) {
    if (!desc || !view || view->aligned_ptr == 0ULL || view->tenc_len == 0u ||
        view->width == 0u || view->height == 0u) {
        return 0;
    }
    if (bit_code != Z52_STILL_BIT_CODE_12 && bit_code != Z52_STILL_BIT_CODE_14) {
        return 0;
    }
    desc[0] = Z52_STILL_RAW_COMP_HE;
    desc[1] = bit_code;
    desc[2] = (uint32_t)view->width | ((uint32_t)view->height << 16);
    desc[3] = 0u;
    desc[4] = (uint32_t)(view->aligned_ptr & 0xFFFFFFFFULL);
    desc[5] = (uint32_t)(view->aligned_ptr >> 32);
    desc[6] = view->tenc_len;
    desc[7] = 0u;
    return 1;
}

void z52_still_copy_q_override_mode(uint32_t dst_q[Z52_STILL_Q_WORDS], const void *src_q, uint32_t new_mode) {
    if (!dst_q || !src_q) {
        return;
    }
    const uint32_t *src = (const uint32_t *)src_q;
    for (uint32_t i = 0u; i < Z52_STILL_Q_WORDS; i++) {
        dst_q[i] = src[i];
    }
    dst_q[FW_Q_OFF_FILE_MODE / 4u] = new_mode;
}

int z52_still_fix_cat3_metadata(void *m_ptr, const void *q_ptr) {
    if (!m_ptr || !q_ptr) {
        return 0;
    }
    wr_u32(m_ptr, FW_M_OFF_NEF_COMP_TAG, FW_STILL_META_RAW_COMP_HE);
    uint32_t q_mode0[Z52_STILL_Q_WORDS];
    z52_still_copy_q_override_mode(q_mode0, q_ptr, FW_STILL_MODE_RAW_JPG);
    fw_calc_crop_area(q_mode0, (uint8_t *)m_ptr + FW_M_OFF_CROP_OUT);
    return 1;
}

static int y_preview_ready(const void *y_ptr, uint32_t done_off, uint32_t desc_off) {
    if (rd_u8(y_ptr, done_off) == 0u) {
        return 0;
    }
    uint64_t ptr = rd_u64(y_ptr, desc_off + Z52_Y_JPG_DESC_OFF_PTR);
    uint32_t len = rd_u32(y_ptr, desc_off + Z52_Y_JPG_DESC_OFF_LEN);
    return (ptr != 0ULL && len > 0u) ? 1 : 0;
}

int z52_still_redirect_nef_entry(void *entry_ptr, void *y_ptr, const uint32_t raw_desc[8]) {
    if (!entry_ptr || !y_ptr || !raw_desc) {
        return 0;
    }
    uint64_t raw_data_ptr = ((uint64_t)raw_desc[5] << 32) | (uint64_t)raw_desc[4];
    if (raw_desc[0] != Z52_STILL_RAW_COMP_HE || raw_data_ptr == 0ULL || raw_desc[6] == 0u) {
        return 0;
    }
    /* Mandatory previews (R4 §5.2): Y+0x38 (full), Y+0xA0 (640), Y+0xE0 (160) */
    if (!y_preview_ready(y_ptr, Z52_Y_OFF_DONE_FULL, FW_Y_OFF_DESC_FULL_JPG) ||
        !y_preview_ready(y_ptr, Z52_Y_OFF_DONE_640,  FW_Y_OFF_DESC_PREV_640) ||
        !y_preview_ready(y_ptr, Z52_Y_OFF_DONE_160,  FW_Y_OFF_DESC_THUMB_160)) {
        return 0;
    }

    uint64_t y_va = (uint64_t)(uintptr_t)y_ptr;
    uint64_t prev_1620_va = y_preview_ready(y_ptr, Z52_Y_OFF_DONE_1620, FW_Y_OFF_DESC_PREV_1620)
                          ? (y_va + FW_Y_OFF_DESC_PREV_1620)
                          : 0ULL;

    wr_u64(entry_ptr, 0x00u, (uint64_t)(uintptr_t)raw_desc);
    wr_u64(entry_ptr, 0x08u, y_va + FW_Y_OFF_DESC_PREV_640);
    wr_u64(entry_ptr, 0x10u, prev_1620_va);
    wr_u64(entry_ptr, 0x18u, y_va + FW_Y_OFF_DESC_THUMB_160);
    wr_u64(entry_ptr, 0x20u, y_va + FW_Y_OFF_DESC_FULL_JPG);
    wr_u64(entry_ptr, 0x28u, 0ULL);
    wr_u64(entry_ptr, 0x30u, 0ULL);
    return 1;
}

void z52_still_parse_id_group(const void *id_buf, z52_still_id_summary_t *out) {
    if (!out) {
        return;
    }
    out->group_count   = 0u;
    out->total_members = 0u;
    out->raw_id        = Z52_STILL_FILE_ID_INVALID;
    out->backup_raw_id = Z52_STILL_FILE_ID_INVALID;
    out->jpg_id        = Z52_STILL_FILE_ID_INVALID;
    out->raw_count     = 0u;
    out->jpg_count     = 0u;
    if (!id_buf) {
        return;
    }
    uint32_t ng = rd_u32(id_buf, 0x00u);
    if (ng > 2u) {
        ng = 2u;
    }
    out->group_count = ng;
    for (uint32_t g = 0u; g < ng; g++) {
        uint32_t base = 4u + g * 12u;
        uint32_t mc = rd_u32(id_buf, base);
        if (mc > 2u) {
            mc = 2u;
        }
        for (uint32_t j = 0u; j < mc; j++) {
            uint32_t fid = rd_u32(id_buf, base + 4u + j * 4u);
            if (fid == 0u || fid == Z52_STILL_FILE_ID_INVALID) {
                continue;
            }
            out->total_members++;
            uint32_t kind = fid & 0xFu;
            if (kind == Z52_STILL_FILE_KIND_RAW) {
                if (out->raw_id == Z52_STILL_FILE_ID_INVALID) {
                    out->raw_id = fid;
                } else if (fid != out->raw_id && out->backup_raw_id == Z52_STILL_FILE_ID_INVALID) {
                    out->backup_raw_id = fid;
                }
                out->raw_count++;
            } else if (kind == Z52_STILL_FILE_KIND_JPEG) {
                if (out->jpg_id == Z52_STILL_FILE_ID_INVALID) {
                    out->jpg_id = fid;
                }
                out->jpg_count++;
            }
        }
    }
}

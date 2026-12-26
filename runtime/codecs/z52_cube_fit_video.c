#include "z52_cube_fit_internal.h"

/* ============================================================================
 * Video LUT: 17^3 YUV->YUV Tetrahedral 3D LUT Baker & .ZVL Library I/O
 * ============================================================================ */

void z52_zvl_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_strlcpy(out, "Z52\\LIB\\VIDEO\\S", cap);
    z52_fmt_u32(num, sizeof(num), slot, 2u);
    z52_strlcat(out, num, cap);
    z52_strlcat(out, ".ZVL", cap);
}

static inline uint8_t v3d_clamp_u8(int32_t v) {
    if (v < 0) return 0u;
    if (v > 255) return 255u;
    return (uint8_t)v;
}

static inline void v3d_rgb_to_yuv8(float r, float g, float b, uint8_t *y_out, uint8_t *cb_out, uint8_t *cr_out) {
    float yf  = (0.299f * r + 0.587f * g + 0.114f * b) * 255.0f;
    float cbf = (-0.168736f * r - 0.331264f * g + 0.5f * b) * 255.0f + 128.0f;
    float crf = (0.5f * r - 0.418688f * g - 0.081312f * b) * 255.0f + 128.0f;
    *y_out  = v3d_clamp_u8(cf_iround(yf));
    *cb_out = v3d_clamp_u8(cf_iround(cbf));
    *cr_out = v3d_clamp_u8(cf_iround(crf));
}

void z52_cube_bake_video_3dlut(
    const uint8_t     *rgb17,
    uint32_t           slot,
    z52_video_3dlut_t *out_v3d) {
    if (!rgb17 || !out_v3d) return;

    uint8_t *raw = (uint8_t *)out_v3d;
    for (uint32_t i = 0u; i < sizeof(z52_video_3dlut_t); i++) raw[i] = 0u;

    /* Log curves keep chroma compact near 128; focusing [64..192] doubles UV grid resolution. */
    uint8_t c_lo = (uint8_t)Z52_V3D_LOG_C_LO;
    uint8_t c_hi = (uint8_t)Z52_V3D_LOG_C_HI;

    /* 1. Full-resolution neutral-axis 1D luma table (y1d[0..255]) */
    for (uint32_t y = 0u; y < 256u; y++) {
        float yf = (float)y * (1.0f / 255.0f);
        float or_, og_, ob_;
        z52_cf_eval_rgb17(rgb17, yf, yf, yf, &or_, &og_, &ob_);
        uint8_t oy, ocb, ocr;
        v3d_rgb_to_yuv8(or_, og_, ob_, &oy, &ocb, &ocr);
        out_v3d->y1d[y] = oy;
    }

    /* 2. 17^3 YUV->(dY, Cb', Cr') table in BT.601 Full range (matches DISP Direct Input) */
    float c_span = (float)(c_hi - c_lo);
    uint32_t idx = 0u;
    for (uint32_t yi = 0u; yi < Z52_V3D_GRID; yi++) {
        float y8 = (float)yi * (255.0f / 16.0f);
        uint32_t y_ref_idx = (uint32_t)v3d_clamp_u8(cf_iround(y8));
        int32_t y_base = (int32_t)out_v3d->y1d[y_ref_idx];
        float yf = y8 * (1.0f / 255.0f);
        for (uint32_t ui = 0u; ui < Z52_V3D_GRID; ui++) {
            float cbf = ((float)c_lo + (float)ui * (c_span / 16.0f) - 128.0f) * (1.0f / 255.0f);
            for (uint32_t vi = 0u; vi < Z52_V3D_GRID; vi++) {
                float crf = ((float)c_lo + (float)vi * (c_span / 16.0f) - 128.0f) * (1.0f / 255.0f);
                float r_in = cf_clamp01(yf + 1.402f * crf);
                float g_in = cf_clamp01(yf - 0.344136f * cbf - 0.714136f * crf);
                float b_in = cf_clamp01(yf + 1.772f * cbf);
                float or_, og_, ob_;
                z52_cf_eval_rgb17(rgb17, r_in, g_in, b_in, &or_, &og_, &ob_);
                uint8_t oy, ocb, ocr;
                v3d_rgb_to_yuv8(or_, og_, ob_, &oy, &ocb, &ocr);
                int32_t dy = (int32_t)oy - y_base;
                if (dy < -127) dy = -127;
                if (dy > 127)  dy = 127;
                out_v3d->table[idx][0] = (uint8_t)(dy + 128);
                out_v3d->table[idx][1] = ocb;
                out_v3d->table[idx][2] = ocr;
                out_v3d->table[idx][3] = 0u;
                idx++;
            }
        }
    }

    out_v3d->magic = Z52_V3D_MAGIC;
    out_v3d->grid  = (uint16_t)Z52_V3D_GRID;
    out_v3d->c_lo  = c_lo;
    out_v3d->c_hi  = c_hi;
    out_v3d->slot  = slot;
    out_v3d->crc32 = z52_crc32(out_v3d->y1d, sizeof(out_v3d->y1d) + sizeof(out_v3d->table));
}

int32_t z52_zvl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    z52_zvl_header_t        *out_hdr,
    z52_video_3dlut_t       *out_v3d) {
    if (!item || slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;

    if (!z52_lut_scratch_try_lock()) return Z52_CUBE_ERR_BUSY;

    uint8_t *rgb17 = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    char title[64];
    uint16_t cube_sz = 0u;
    int32_t rc = z52_cf_stream_parse_cube("IMPORT\\VIDEO", item, src_drive, rgb17, title, sizeof(title), &cube_sz);
    if (rc != Z52_CUBE_OK) {
        z52_lut_scratch_unlock();
        return rc;
    }

    uint8_t *file_buf = (uint8_t *)(uintptr_t)Z52_LUT_VIDEO_3D_STAGE_VA;
    z52_zvl_header_t hdr;
    for (uint32_t i = 0u; i < (uint32_t)sizeof(hdr); i++) ((uint8_t *)&hdr)[i] = 0u;
    z52_video_3dlut_t *v3d = (z52_video_3dlut_t *)(file_buf + Z52_ZVL_HDR_SIZE);

    z52_cube_bake_video_3dlut(rgb17, slot, v3d);

    hdr.magic     = Z52_ZVL_MAGIC;
    hdr.version   = Z52_ZVL_VERSION;
    hdr.cube_size = cube_sz;
    hdr.va_crc32  = v3d->crc32;
    hdr.flags     = 0u;
    z52_cf_choose_name(title, item->name, hdr.name, sizeof(hdr.name), hdr.short_name, sizeof(hdr.short_name));
    z52_cf_copy_bytes(file_buf, &hdr, sizeof(hdr));

    char dst_path[48];
    z52_zvl_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\VIDEO", src_drive);
    int32_t wrc = z52_fs_replace_file(dst_path, file_buf, (uint32_t)Z52_ZVL_FILE_SIZE, src_drive);

    if (wrc == Z52_FS_OK) {
        if (out_hdr) z52_cf_copy_bytes(out_hdr, &hdr, sizeof(hdr));
        if (out_v3d) {
            /* Clear magic before overwriting so concurrent LV task never sees torn LUT */
            out_v3d->magic = 0u;
            __atomic_thread_fence(__ATOMIC_RELEASE);
            z52_cf_copy_bytes(((uint8_t *)out_v3d) + 4u, ((const uint8_t *)v3d) + 4u, sizeof(*v3d) - 4u);
            __atomic_thread_fence(__ATOMIC_RELEASE);
            out_v3d->magic = v3d->magic;
            __atomic_thread_fence(__ATOMIC_RELEASE);
        }
    }
    z52_lut_scratch_unlock();
    return (wrc == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

int32_t z52_zvl_load_slot(uint32_t slot, z52_zvl_header_t *out_hdr, z52_video_3dlut_t *out_v3d) {
    if (slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;
    if (!z52_lut_scratch_try_lock()) return Z52_CUBE_ERR_BUSY;

    char path[48];
    z52_zvl_slot_path(slot, path, sizeof(path));
    uint8_t *buf = (uint8_t *)(uintptr_t)Z52_LUT_VIDEO_3D_STAGE_VA;
    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, buf, (uint32_t)Z52_ZVL_FILE_SIZE, &rd, NULL);
    if (rc != Z52_FS_OK || rd != Z52_ZVL_FILE_SIZE) {
        z52_lut_scratch_unlock();
        return (rc == Z52_FS_OK) ? Z52_CUBE_ERR_FORMAT : Z52_CUBE_ERR_OPEN;
    }
    z52_zvl_header_t h;
    z52_cf_copy_bytes(&h, buf, sizeof(h));
    const uint8_t *v3d_raw = buf + Z52_ZVL_HDR_SIZE;
    uint8_t v3d_hdr[64];
    z52_cf_copy_bytes(v3d_hdr, v3d_raw, sizeof(v3d_hdr));
    uint32_t v3d_magic = (uint32_t)v3d_hdr[0] | ((uint32_t)v3d_hdr[1] << 8u) |
                         ((uint32_t)v3d_hdr[2] << 16u) | ((uint32_t)v3d_hdr[3] << 24u);
    uint32_t v3d_crc   = (uint32_t)v3d_hdr[4] | ((uint32_t)v3d_hdr[5] << 8u) |
                         ((uint32_t)v3d_hdr[6] << 16u) | ((uint32_t)v3d_hdr[7] << 24u);
    uint16_t v3d_grid  = (uint16_t)v3d_hdr[8] | ((uint16_t)v3d_hdr[9] << 8u);
    uint8_t  v3d_clo   = v3d_hdr[10];
    uint8_t  v3d_chi   = v3d_hdr[11];
    if (h.magic != Z52_ZVL_MAGIC || h.version != Z52_ZVL_VERSION ||
        v3d_magic != Z52_V3D_MAGIC || v3d_grid != Z52_V3D_GRID || v3d_chi <= v3d_clo) {
        z52_lut_scratch_unlock();
        return Z52_CUBE_ERR_FORMAT;
    }
    uint32_t calc = z52_crc32(v3d_raw + offsetof(z52_video_3dlut_t, y1d),
                              sizeof(out_v3d->y1d) + sizeof(out_v3d->table));
    if (calc != v3d_crc || calc != h.va_crc32) {
        z52_lut_scratch_unlock();
        return Z52_CUBE_ERR_CRC;
    }
    if (out_hdr) {
        z52_cf_copy_bytes(out_hdr, &h, sizeof(h));
        out_hdr->name[Z52_CUBE_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_CUBE_SHORT_MAX - 1u] = '\0';
    }
    if (out_v3d) {
        /* Clear magic before overwriting so concurrent LV task never reads a torn 3D LUT */
        out_v3d->magic = 0u;
        __atomic_thread_fence(__ATOMIC_RELEASE);
        z52_cf_copy_bytes(((uint8_t *)out_v3d) + 4u, v3d_raw + 4u, sizeof(*out_v3d) - 4u);
        out_v3d->slot = slot;
        __atomic_thread_fence(__ATOMIC_RELEASE);
        out_v3d->magic = v3d_magic;
        __atomic_thread_fence(__ATOMIC_RELEASE);
    }
    z52_lut_scratch_unlock();
    return Z52_CUBE_OK;
}

int32_t z52_zvl_delete_slot(uint32_t slot) {
    if (slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zvl_slot_path(slot, path, sizeof(path));
    return (z52_fs_unlink(path, 0) == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

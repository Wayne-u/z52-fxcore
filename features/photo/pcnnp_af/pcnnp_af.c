#include "pcnnp_af.h"

/* IEEE-754 float32 bit patterns for Pure-RO threshold tables (zero libm / soft-fp) */
#define F32_0_20  0x3E4CCCCDu  /* 0.20f */
#define F32_0_30  0x3E99999Au  /* 0.30f (stock) */
#define F32_0_35  0x3EB33333u  /* 0.35f */
#define F32_0_38  0x3EC28F5Cu  /* 0.38f */
#define F32_0_50  0x3F000000u  /* 0.50f (stock) */
#define F32_0_58  0x3F147AE1u  /* 0.58f */
#define F32_0_65  0x3F266666u  /* 0.65f */
#define F32_0_80  0x3F4CCCCDu  /* 0.80f (stock) */
#define F32_0_85  0x3F59999Au  /* 0.85f */

static const int16_t k_animal_eff_high[FW_XM6_ANIMAL_EFF_TH_CNT] = {
    820, 820, 680, 680, 680, 680, 820, 820, 680, 680
};
static const int16_t k_animal_eff_strict[FW_XM6_ANIMAL_EFF_TH_CNT] = {
    965, 965, 860, 860, 860, 860, 965, 965, 860, 860
};
static const int16_t k_vehicle_eff_high[FW_XM6_VEHICLE_EFF_TH_CNT] = {
    850, 850, 850, 850, 850, 850, 850, 850
};
static const int16_t k_vehicle_eff_strict[FW_XM6_VEHICLE_EFF_TH_CNT] = {
    995, 995, 995, 995, 995, 995, 995, 995
};

static inline void pcnnp_dmb_st(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline uint32_t pcnnp_cpu_slot(void) {
#ifdef __aarch64__
    uint64_t mpidr = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return (uint32_t)(mpidr & 3ULL);
#else
    return 0u;
#endif
}

static inline uint32_t rd_le32_b(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8u) |
           ((uint32_t)p[2] << 16u) | ((uint32_t)p[3] << 24u);
}

static inline uint16_t pcnnp_rd16(uint64_t va) {
    return *(volatile const uint16_t *)(uintptr_t)va;
}

static inline void pcnnp_wr16(uint64_t va, uint16_t v) {
    *(volatile uint16_t *)(uintptr_t)va = v;
}

static inline uint32_t pcnnp_rd32(uint64_t va) {
    return *(volatile const uint32_t *)(uintptr_t)va;
}

static inline void pcnnp_wr32(uint64_t va, uint32_t v) {
    *(volatile uint32_t *)(uintptr_t)va = v;
}

static inline uint64_t pcnnp_rd64(uint64_t va) {
    return *(volatile const uint64_t *)(uintptr_t)va;
}

/* Pure CEVA-XM6 VA -> A53 DRAM VA lookup mirroring stock 0x40CB8EE4 (slot 0x60). */
static uint64_t xm6_va_to_dram(uint32_t xm6_va) {
    uint64_t entry = FW_XM6_MMU_TBL_VA + (uint64_t)FW_XM6_MMU_SLOT_EXT * (uint64_t)FW_XM6_MMU_ENTRY_STRIDE;
    uint32_t base_xm6 = pcnnp_rd32(entry + 4ULL);
    uint16_t size_mb  = pcnnp_rd16(entry + 0x10ULL);
    if (xm6_va < base_xm6) {
        return 0ULL;
    }
    uint32_t delta = xm6_va - base_xm6;
    if (delta >= ((uint32_t)size_mb << 20u)) {
        return 0ULL;
    }
    uint64_t dram_va = pcnnp_rd64(entry + 8ULL) + (uint64_t)delta;
    if (dram_va < FW_XM6_DRAM_WIN_LO || dram_va >= FW_XM6_DRAM_WIN_HI) {
        return 0ULL;
    }
    return dram_va;
}

/*
 * Pure-RO validator for SD-card PCNNP v2.01 model blobs.
 * Checks magic, header size, version, slot capacity, scratch RAM ceiling, and
 * exact input/output tensor descriptor match against the stock ROM slot header.
 */
uint32_t z52_pcnnp_validate_header(
    const uint8_t *stock_hdr, uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr, uint32_t cand_hdr_len,
    uint32_t cand_file_size) {
    if (!stock_hdr || !cand_hdr || stock_hdr_len < 0x90u || cand_hdr_len < 0x90u) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }
    if (cand_file_size < 0x90u || cand_file_size > slot_capacity) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }
    if (rd_le32_b(cand_hdr + 0x00u) != FW_PCNNP_MAGIC_LO ||
        rd_le32_b(cand_hdr + 0x04u) != FW_PCNNP_MAGIC_HI) {
        return Z52_PCNNP_ERR_BAD_MAGIC;
    }
    if (rd_le32_b(cand_hdr + 0x08u) != FW_PCNNP_HDR_SIZE ||
        rd_le32_b(cand_hdr + 0x10u) != FW_PCNNP_VERSION) {
        return Z52_PCNNP_ERR_BAD_VER;
    }

    uint32_t stock_work = rd_le32_b(stock_hdr + 0x14u);
    uint32_t cand_work  = rd_le32_b(cand_hdr + 0x14u);
    if (cand_work > stock_work) {
        return Z52_PCNNP_ERR_WORK_OVERFLOW;
    }

    uint32_t stock_end = rd_le32_b(stock_hdr + 0x18u);
    uint32_t cand_end  = rd_le32_b(cand_hdr + 0x18u);
    uint32_t cand_tot  = rd_le32_b(cand_hdr + 0x28u);
    if (cand_end != stock_end || cand_end < 0x90u || cand_end > stock_hdr_len ||
        cand_end > cand_hdr_len || cand_tot == 0u || cand_tot > cand_file_size) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    /* Input & output tensor descriptor block (+0x40..+hdr_end) must match stock exactly. */
    for (uint32_t off = 0x40u; off < stock_end; off++) {
        if (cand_hdr[off] != stock_hdr[off]) {
            return Z52_PCNNP_ERR_SHAPE_MISMATCH;
        }
    }
    return Z52_PCNNP_ERR_OK;
}

static void pcnnp_init_if_needed(volatile z52_pcnnp_af_state_t *st) {
    if (st->magic == Z52_PCNNP_MAGIC && st->version == Z52_PCNNP_VERSION) {
        return;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_pcnnp_af_state_t); i++) {
        raw[i] = 0u;
    }
    st->version      = Z52_PCNNP_VERSION;
    st->mode         = Z52_PCNNP_MODE_STOCK;
    st->applied_mode = Z52_PCNNP_MODE_STOCK;
    pcnnp_dmb_st();
    st->magic        = Z52_PCNNP_MAGIC;
}

static void pcnnp_sync_from_persist(volatile z52_pcnnp_af_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)) {
        return;
    }
    uint32_t m = Z52_PCNNP_MODE_STOCK;
    if (z52_setting_read_pcnnp_af_mode(&m) == Z52_SETTING_STATUS_VALID) {
        st->mode = (m <= Z52_PCNNP_MODE_SD_HIGH_SENS) ? m : Z52_PCNNP_MODE_STOCK;
        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
        if (st->mode != Z52_PCNNP_MODE_STOCK) {
            z52_gate_arm_from_menu();
        }
    }
}

/* Resolve & verify stock CEVA-XM6 Animal & Vehicle post-processing tables in DRAM. */
static uint32_t pcnnp_ensure_xm6_backup(volatile z52_pcnnp_af_state_t *st) {
    if (st->xm6_backup_ready != 0u) {
        return (st->xm6_foreign == 0u) ? 1u : 0u;
    }
    uint64_t a_eff = xm6_va_to_dram(FW_XM6_ANIMAL_EFF_TH_VA);
    uint64_t v_eff = xm6_va_to_dram(FW_XM6_VEHICLE_EFF_TH_VA);
    if (a_eff == 0ULL || v_eff == 0ULL) {
        return 0u;
    }
    /* Verify exact stock signature before touching XM6 DRAM:
     * Animal EffTh[0]==941, Threshold[0..2]=={0.3,0.5,0.8};
     * Vehicle EffTh[0]==981, Threshold[0..2]=={0.3,0.5,0.8}. */
    uint64_t a_ref = a_eff + (FW_XM6_ANIMAL_REF_TH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    uint64_t a_th  = a_eff + (FW_XM6_ANIMAL_THRESH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    uint64_t v_ref = v_eff + (FW_XM6_VEHICLE_REF_TH_VA - FW_XM6_VEHICLE_EFF_TH_VA);
    uint64_t v_th  = v_eff + (FW_XM6_VEHICLE_THRESH_VA - FW_XM6_VEHICLE_EFF_TH_VA);

    if ((int16_t)pcnnp_rd16(a_eff) != 941 ||
        pcnnp_rd32(a_th + 0ULL) != F32_0_30 ||
        pcnnp_rd32(a_th + 4ULL) != F32_0_50 ||
        pcnnp_rd32(a_th + 8ULL) != F32_0_80 ||
        (int16_t)pcnnp_rd16(v_eff) != 981 ||
        pcnnp_rd32(v_th + 0ULL) != F32_0_30 ||
        pcnnp_rd32(v_th + 4ULL) != F32_0_50 ||
        pcnnp_rd32(v_th + 8ULL) != F32_0_80) {
        st->xm6_foreign = 1u;
        return 0u;
    }

    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; i++) {
        st->stock_animal_eff[i] = (int16_t)pcnnp_rd16(a_eff + 2ULL * i);
    }
    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_REF_TH_CNT; i++) {
        st->stock_animal_ref[i] = (int16_t)pcnnp_rd16(a_ref + 2ULL * i);
    }
    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_THRESH_CNT; i++) {
        st->stock_animal_th[i] = pcnnp_rd32(a_th + 4ULL * i);
    }
    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; i++) {
        st->stock_vehicle_eff[i] = (int16_t)pcnnp_rd16(v_eff + 2ULL * i);
    }
    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_REF_TH_CNT; i++) {
        st->stock_vehicle_ref[i] = (int16_t)pcnnp_rd16(v_ref + 2ULL * i);
    }
    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_THRESH_CNT; i++) {
        st->stock_vehicle_th[i] = pcnnp_rd32(v_th + 4ULL * i);
    }
    st->xm6_animal_eff_va  = a_eff;
    st->xm6_vehicle_eff_va = v_eff;
    pcnnp_dmb_st();
    st->xm6_backup_ready = 1u;
    return 1u;
}

uint32_t z52_pcnnp_apply_xm6_tables(volatile z52_pcnnp_af_state_t *st, uint32_t mode) {
    if (!pcnnp_ensure_xm6_backup(st)) {
        return 0u;
    }
    uint64_t a_eff = st->xm6_animal_eff_va;
    uint64_t a_ref = a_eff + (FW_XM6_ANIMAL_REF_TH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    uint64_t a_th  = a_eff + (FW_XM6_ANIMAL_THRESH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    uint64_t v_eff = st->xm6_vehicle_eff_va;
    uint64_t v_ref = v_eff + (FW_XM6_VEHICLE_REF_TH_VA - FW_XM6_VEHICLE_EFF_TH_VA);
    uint64_t v_th  = v_eff + (FW_XM6_VEHICLE_THRESH_VA - FW_XM6_VEHICLE_EFF_TH_VA);

    if (mode == Z52_PCNNP_MODE_STOCK) {
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; i++)
            pcnnp_wr16(a_eff + 2ULL * i, (uint16_t)st->stock_animal_eff[i]);
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_REF_TH_CNT; i++)
            pcnnp_wr16(a_ref + 2ULL * i, (uint16_t)st->stock_animal_ref[i]);
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_THRESH_CNT; i++)
            pcnnp_wr32(a_th + 4ULL * i, st->stock_animal_th[i]);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; i++)
            pcnnp_wr16(v_eff + 2ULL * i, (uint16_t)st->stock_vehicle_eff[i]);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_REF_TH_CNT; i++)
            pcnnp_wr16(v_ref + 2ULL * i, (uint16_t)st->stock_vehicle_ref[i]);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_THRESH_CNT; i++)
            pcnnp_wr32(v_th + 4ULL * i, st->stock_vehicle_th[i]);
    } else if (mode == Z52_PCNNP_MODE_HIGH_SENS || mode == Z52_PCNNP_MODE_SD_HIGH_SENS) {
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; i++)
            pcnnp_wr16(a_eff + 2ULL * i, (uint16_t)k_animal_eff_high[i]);
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_REF_TH_CNT; i++)
            pcnnp_wr16(a_ref + 2ULL * i, 220u);
        pcnnp_wr32(a_th + 0ULL, F32_0_20);
        pcnnp_wr32(a_th + 4ULL, F32_0_35);
        pcnnp_wr32(a_th + 8ULL, F32_0_65);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; i++)
            pcnnp_wr16(v_eff + 2ULL * i, (uint16_t)k_vehicle_eff_high[i]);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_REF_TH_CNT; i++)
            pcnnp_wr16(v_ref + 2ULL * i, 220u);
        pcnnp_wr32(v_th + 0ULL, F32_0_20);
        pcnnp_wr32(v_th + 4ULL, F32_0_35);
        pcnnp_wr32(v_th + 8ULL, F32_0_65);
    } else {
        /* Z52_PCNNP_MODE_STRICT */
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; i++)
            pcnnp_wr16(a_eff + 2ULL * i, (uint16_t)k_animal_eff_strict[i]);
        for (uint32_t i = 0u; i < FW_XM6_ANIMAL_REF_TH_CNT; i++)
            pcnnp_wr16(a_ref + 2ULL * i, 360u);
        pcnnp_wr32(a_th + 0ULL, F32_0_38);
        pcnnp_wr32(a_th + 4ULL, F32_0_58);
        pcnnp_wr32(a_th + 8ULL, F32_0_85);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; i++)
            pcnnp_wr16(v_eff + 2ULL * i, (uint16_t)k_vehicle_eff_strict[i]);
        for (uint32_t i = 0u; i < FW_XM6_VEHICLE_REF_TH_CNT; i++)
            pcnnp_wr16(v_ref + 2ULL * i, 360u);
        pcnnp_wr32(v_th + 0ULL, F32_0_38);
        pcnnp_wr32(v_th + 4ULL, F32_0_58);
        pcnnp_wr32(v_th + 8ULL, F32_0_85);
    }

    pcnnp_dmb_st();
    z52_fs_dcache_clean((const void *)(uintptr_t)a_eff, 64u);
    z52_fs_dcache_clean((const void *)(uintptr_t)v_eff, 64u);
    st->applied_mode = mode;
    st->xm6_patch_count++;
    return 1u;
}

/* Compute target NPU DRAM address for PCNNP slot (0..9), mirroring 0x40C9B8F8..0x40C9B92C. */
static uint64_t pcnnp_npu_slot_dst(uint32_t slot, uint32_t *out_cap, uint64_t *out_rom_src) {
    if (slot >= FW_PCNNP_SLOT_COUNT) {
        return 0ULL;
    }
    uint64_t npu_base = pcnnp_rd64(FW_PCNNP_NPU_BASE_PTR_VA);
    uint64_t cfg_ptr  = pcnnp_rd64(FW_PCNNP_NPU_CFG_PTR_VA);
    if (z52_mem_to_pa(npu_base, 0x10000ULL) == 0ULL || z52_mem_to_pa(cfg_ptr, 0x90ULL) == 0ULL) {
        return 0ULL;
    }
    uint32_t sub_off = pcnnp_rd32(cfg_ptr + 0x80ULL);
    uint32_t acc = 0u;
    for (uint32_t i = 0u; i < slot; i++) {
        uint64_t ea = FW_PCNNP_TABLE_VA + (uint64_t)i * (uint64_t)FW_PCNNP_TABLE_STRIDE;
        uint32_t len = pcnnp_rd32(ea + 0x10ULL);
        if (len == 0u) {
            uint64_t s = pcnnp_rd64(ea + 0ULL);
            uint64_t e = pcnnp_rd64(ea + 8ULL);
            len = (e > s) ? (uint32_t)(e - s) : 0u;
        }
        acc += len;
    }
    uint64_t ea  = FW_PCNNP_TABLE_VA + (uint64_t)slot * (uint64_t)FW_PCNNP_TABLE_STRIDE;
    uint64_t src = pcnnp_rd64(ea + 0ULL);
    uint64_t end = pcnnp_rd64(ea + 8ULL);
    uint32_t cap = (end > src) ? (uint32_t)(end - src) : 0u;
    if (out_cap) {
        *out_cap = cap;
    }
    if (out_rom_src) {
        *out_rom_src = src;
    }
    return npu_base + (uint64_t)sub_off + (uint64_t)acc;
}

/* Resolve runtime PCNNP DMA channel mirroring stock 0x40C00500(2):
 *   (*(uint32_t**)0x0A02C17010)[2] - 0x1BF
 * Returns 1 on success and writes *out_ch, or 0 if the channel table is unavailable. */
static uint32_t pcnnp_resolve_dma_ch(uint32_t *out_ch) {
    uint64_t tbl = pcnnp_rd64(FW_PCNNP_DMA_CH_TBL_PTR_VA);
    if (z52_mem_to_pa(tbl, (uint64_t)(FW_PCNNP_DMA_CH_INDEX + 1u) * 4ULL) == 0ULL) {
        return 0u;
    }
    uint32_t raw = pcnnp_rd32(tbl + (uint64_t)FW_PCNNP_DMA_CH_INDEX * 4ULL);
    if (raw < FW_PCNNP_DMA_CH_BIAS) {
        return 0u;
    }
    *out_ch = raw - FW_PCNNP_DMA_CH_BIAS;
    return 1u;
}

#ifndef Z52_PCNNP_HOST_NO_QSD
/* Case-insensitive ASCII path match helper for QSD2/QSD1 prefix reads. */
static uint32_t pcnnp_path_eq_ci(const volatile char *a, const char *b) {
    for (uint32_t i = 0u; i < 48u; i++) {
        char ca = a[i];
        char cb = b[i];
        if (ca == '/') ca = '\\';
        if (cb == '/') cb = '\\';
        if (ca >= 'a' && ca <= 'z') ca = (char)(ca - ('a' - 'A'));
        if (cb >= 'a' && cb <= 'z') cb = (char)(cb - ('a' - 'A'));
        if (ca != cb) return 0u;
        if (ca == '\0') return 1u;
    }
    return 0u;
}
#endif

/*
 * Prefix-read up to `max_len` bytes from `rel_path` without rejecting full-size
 * 192 KiB..1.5 MiB .PCN models (unlike z52_fs_read_file, which enforces file_sz <= max_len).
 * Checks QSD2/QSD1 first (QEMU staging), then Slot 1 ("A:\") and Slot 2 ("B:\") via
 * fw_fs_open / fw_fs_read / fw_fs_close with proper D-cache clean/invalidate.
 */
static int32_t pcnnp_read_header_prefix(
    const char *rel_path,
    uint8_t    *dst,
    uint32_t    max_len,
    uint32_t   *out_len) {
    if (!rel_path || !dst || max_len == 0u || !out_len) {
        return Z52_FS_ERR_ARG;
    }
    *out_len = 0u;

#ifndef Z52_PCNNP_HOST_NO_QSD
    /* 1. QEMU multi-file VFS ("QSD2") prefix copy */
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs && vfs->magic == Z52_QEMU_VFS_MAGIC) {
        uint32_t cnt = vfs->count;
        if (cnt > Z52_QEMU_VFS_MAX_FILES) cnt = Z52_QEMU_VFS_MAX_FILES;
        for (uint32_t i = 0u; i < cnt; i++) {
            volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
            if ((e->flags & Z52_QEMU_VFS_FLAG_VALID) == 0u ||
                (e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) {
                continue;
            }
            if (pcnnp_path_eq_ci(e->rel_path, rel_path) && e->payload_va != 0ULL && e->payload_size > 0u) {
                uint32_t take = (e->payload_size < max_len) ? e->payload_size : max_len;
                const volatile uint8_t *src = (const volatile uint8_t *)(uintptr_t)e->payload_va;
                for (uint32_t j = 0u; j < take; j++) {
                    dst[j] = src[j];
                }
                *out_len = take;
                return Z52_FS_OK;
            }
        }
    }
#endif

    /* 2. Real SD Slot 1 ("A:\") then Slot 2 ("B:\") via direct open/read/close */
    static const char drives[2] = {'A', 'B'};
    char full[48];
    for (uint32_t di = 0u; di < 2u; di++) {
        char drv = drives[di];
        if ((z52_fs_mount_gen(drv) & 1u) == 0u) {
            continue;
        }
        full[0] = drv;
        full[1] = ':';
        full[2] = '\\';
        uint32_t k = 0u;
        while (k < 44u && rel_path[k] != '\0') {
            full[3u + k] = rel_path[k];
            k++;
        }
        full[3u + k] = '\0';

        int32_t fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
        if (fd < 0) {
            continue;
        }
        z52_fs_dcache_clean(dst, max_len);
        uint32_t got = 0u;
        int32_t rrc = fw_fs_read(fd, dst, max_len, &got);
        if (rrc == 0 && got > 0u) {
            z52_fs_dcache_inv(dst, got);
        }
        (void)fw_fs_close(fd);
        if (rrc == 0 && got > 0u) {
            *out_len = got;
            return Z52_FS_OK;
        }
    }
    return Z52_FS_ERR_OPEN;
}

/*
 * Stream validated SD:/Z52/PCNNP/SLOT0X.PCN directly into NPU DRAM (0 KiB extra RAM).
 * MUST ONLY be called synchronously from z52_pcnnp_load_after() right after stock ROM
 * DMA finishes and BEFORE NPU inference begins — NEVER from z52_pcnnp_tick().
 */
static void pcnnp_try_load_sd_slots(volatile z52_pcnnp_af_state_t *st) {
    uint32_t loaded_mask = 0u;
    uint32_t reject_mask = 0u;
    uint8_t  hdr_buf[256];
    char     rel_path[32];

    /* Build "Z52\\PCNNP\\SLOT00.PCN" without libc snprintf */
    static const char tmpl[21] = "Z52\\PCNNP\\SLOT00.PCN";
    for (uint32_t i = 0u; i < 21u; i++) {
        rel_path[i] = tmpl[i];
    }

    for (uint32_t slot = 0u; slot < FW_PCNNP_SLOT_COUNT; slot++) {
        rel_path[15] = (char)('0' + slot);
        uint32_t fsz = 0u;
        if (z52_fs_stat_size(rel_path, &fsz) != 0 || fsz == 0u) {
            continue;
        }
        uint32_t cap = 0u;
        uint64_t rom_src = 0ULL;
        uint64_t dst_va = pcnnp_npu_slot_dst(slot, &cap, &rom_src);
        if (dst_va == 0ULL || cap < 0x1000u || rom_src == 0ULL) {
            st->last_error = Z52_PCNNP_ERR_NO_NPU_POOL;
            reject_mask |= (1u << slot);
            continue;
        }
        uint32_t got = 0u;
        if (pcnnp_read_header_prefix(rel_path, hdr_buf, sizeof(hdr_buf), &got) != Z52_FS_OK || got < 0x90u) {
            st->last_error = Z52_PCNNP_ERR_IO_FAIL;
            reject_mask |= (1u << slot);
            continue;
        }
        uint32_t rc = z52_pcnnp_validate_header(
            (const uint8_t *)(uintptr_t)rom_src, 256u, cap,
            hdr_buf, got, fsz);
        if (rc != Z52_PCNNP_ERR_OK) {
            st->last_error = rc;
            reject_mask |= (1u << slot);
            continue;
        }
        /* Validated! Stream directly into NPU DRAM slot & clean D-cache. */
        uint32_t full = 0u;
        char drv = 0;
        if (z52_fs_read_file(rel_path, (void *)(uintptr_t)dst_va, fsz, &full, &drv) != 0 || full != fsz) {
            /* Atomic rollback to stock ROM blob via runtime-resolved DMA channel (0x40C00500(2)). */
            uint32_t dma_ch = 0u;
            if (pcnnp_resolve_dma_ch(&dma_ch)) {
                fw_pcnnp_dma(dma_ch, dst_va, rom_src, cap);
                fw_pcnnp_dcache_clean(dst_va, cap);
            }
            st->last_error = Z52_PCNNP_ERR_IO_FAIL;
            reject_mask |= (1u << slot);
            continue;
        }
        fw_pcnnp_dcache_clean(dst_va, fsz);
        st->sd_slot_bytes[slot] = fsz;
        loaded_mask |= (1u << slot);
    }

    st->sd_loaded_mask = loaded_mask;
    st->sd_reject_mask = reject_mask;
    st->sd_restore_pending = 0u;
    st->sd_scan_done = 1u;
    st->sd_last_mount_gen = z52_fs_mount_gen('A') ^ (z52_fs_mount_gen('B') << 16u);
    if (loaded_mask != 0u && reject_mask == 0u) {
        st->last_error = Z52_PCNNP_ERR_OK;
    }
}

void z52_pcnnp_init(void) {
    pcnnp_init_if_needed(z52_pcnnp_af_state());
}

void z52_pcnnp_tick(void) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);

    /* Engine A (CEVA-XM6 thresholds) is safe to update live; Engine B (NPU DRAM) is
     * NEVER written from tick context to avoid racing active NPU inference. */
    uint32_t want = z52_feature_enabled(Z52_FEAT_PCNNP_AF) ? st->mode : Z52_PCNNP_MODE_STOCK;
    if ((st->xm6_elf_loaded != 0u || st->force_apply != 0u) && want != st->applied_mode) {
        (void)z52_pcnnp_apply_xm6_tables(st, want);
    }
    if (want != Z52_PCNNP_MODE_SD_HIGH_SENS && st->sd_loaded_mask != 0u) {
        st->sd_restore_pending = 1u;
    }
}

uint32_t z52_pcnnp_menu_get(void) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);
    return (st->mode <= Z52_PCNNP_MODE_SD_HIGH_SENS) ? st->mode : Z52_PCNNP_MODE_STOCK;
}

void z52_pcnnp_menu_pick(uint32_t idx) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    pcnnp_init_if_needed(st);
    uint32_t next = (idx <= Z52_PCNNP_MODE_SD_HIGH_SENS) ? idx : Z52_PCNNP_MODE_STOCK;
    st->mode = next;
    if (next == Z52_PCNNP_MODE_SD_HIGH_SENS) {
        st->sd_rescan_req = 1u;
        st->sd_restore_pending = 0u;
    } else if (st->sd_loaded_mask != 0u) {
        /* Leaving Mode 3 while SD blobs are resident: stock ROM models will be restored
         * cleanly on the next pcnnp_load (or power cycle) without racing active NPU DMA. */
        st->sd_restore_pending = 1u;
    }
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    if (next != Z52_PCNNP_MODE_STOCK) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_pcnnp_af_mode(next);
    if (st->xm6_elf_loaded != 0u) {
        uint32_t want = z52_feature_enabled(Z52_FEAT_PCNNP_AF) ? next : Z52_PCNNP_MODE_STOCK;
        if (want != st->applied_mode) {
            (void)z52_pcnnp_apply_xm6_tables(st, want);
        }
    }
}

/* ---- Slot 78: PCNNP DMA loader (0x40C9ADB8 / 0x40C9B580 -> 0x40C9B680) ---- */
void z52_pcnnp_load_before(uint64_t *regs) {
    (void)regs;
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);
}

void z52_pcnnp_load_after(uint64_t *regs) {
    (void)regs;
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    if (st->magic != Z52_PCNNP_MAGIC) {
        return;
    }
    st->pcnnp_load_calls++;
    /* Stock 0x40C9B680 just DMA'd all stock ROM PCNNP blobs into NPU DRAM and inference
     * has not yet begun: this is the sole synchronized window to override NPU DRAM. */
    if (st->mode == Z52_PCNNP_MODE_SD_HIGH_SENS && z52_feature_enabled(Z52_FEAT_PCNNP_AF)) {
        st->sd_rescan_req = 0u;
        pcnnp_try_load_sd_slots(st);
    } else {
        /* Stock ROM blobs are now live in NPU DRAM; clear any prior SD override flags. */
        st->sd_loaded_mask = 0u;
        st->sd_reject_mask = 0u;
        st->sd_restore_pending = 0u;
        for (uint32_t i = 0u; i < FW_PCNNP_SLOT_COUNT; i++) {
            st->sd_slot_bytes[i] = 0u;
        }
    }
}

/* ---- Slot 79: CEVA-XM6 AI ELF loader (BL 0x40C92CC4 -> 0x40C92E64) ---- */
void z52_pcnnp_xm6_elf_before(uint64_t *regs) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);
    st->xm6_elf_is_ai[pcnnp_cpu_slot()] = (regs[0] == FW_XM6_ELF_AI_ROM_VA) ? 1u : 0u;
}

void z52_pcnnp_xm6_elf_after(uint64_t *regs) {
    (void)regs;
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();
    if (st->magic != Z52_PCNNP_MAGIC) {
        return;
    }
    uint32_t cpu = pcnnp_cpu_slot();
    uint8_t is_ai = st->xm6_elf_is_ai[cpu];
    st->xm6_elf_is_ai[cpu] = 0u;
    if (is_ai == 0u) {
        return;
    }
    st->xm6_elf_loaded = 1u;
    st->xm6_backup_ready = 0u; /* Re-capture fresh DRAM copy after ELF reload */
    uint32_t want = z52_feature_enabled(Z52_FEAT_PCNNP_AF) ? st->mode : Z52_PCNNP_MODE_STOCK;
    (void)z52_pcnnp_apply_xm6_tables(st, want);
}

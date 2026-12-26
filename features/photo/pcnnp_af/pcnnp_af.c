#include "pcnnp_af.h"

#define F32_0_20 0x3E4CCCCDu
#define F32_0_30 0x3E99999Au
#define F32_0_35 0x3EB33333u
#define F32_0_38 0x3EC28F5Cu
#define F32_0_50 0x3F000000u
#define F32_0_58 0x3F147AE1u
#define F32_0_65 0x3F266666u
#define F32_0_80 0x3F4CCCCDu
#define F32_0_85 0x3F59999Au

#define PCNNP_HEADER_BYTES 256u
#define PCNNP_BOUNCE_BYTES 2048u
#define PCNNP_CACHE_LINE   64u

#define PCNNP_SOURCE_SD    0u
#define PCNNP_SOURCE_QSD1  1u
#define PCNNP_SOURCE_QSD2  2u

_Static_assert(
    FW_XM6_ANIMAL_THRESH_VA - FW_XM6_ANIMAL_EFF_TH_VA +
        FW_XM6_ANIMAL_THRESH_CNT * 4u == FW_XM6_ANIMAL_TBL_BYTES,
    "Animal table span mismatch");

_Static_assert(
    FW_XM6_VEHICLE_THRESH_VA - FW_XM6_VEHICLE_EFF_TH_VA +
        FW_XM6_VEHICLE_THRESH_CNT * 4u == FW_XM6_VEHICLE_TBL_BYTES,
    "Vehicle table span mismatch");

_Static_assert(
    FW_XM6_ANIMAL_REF_TH_VA - FW_XM6_ANIMAL_EFF_TH_VA ==
        FW_XM6_ANIMAL_EFF_TH_CNT * 2u,
    "Animal reference table offset mismatch");

_Static_assert(
    FW_XM6_VEHICLE_REF_TH_VA - FW_XM6_VEHICLE_EFF_TH_VA ==
        FW_XM6_VEHICLE_EFF_TH_CNT * 2u,
    "Vehicle reference table offset mismatch");

static const int16_t k_animal_eff_stock[FW_XM6_ANIMAL_EFF_TH_CNT] = {
    941, 941, 801, 801, 801, 801, 941, 941, 801, 801
};

static const int16_t k_animal_eff_high[FW_XM6_ANIMAL_EFF_TH_CNT] = {
    820, 820, 680, 680, 680, 680, 820, 820, 680, 680
};

static const int16_t k_animal_eff_strict[FW_XM6_ANIMAL_EFF_TH_CNT] = {
    965, 965, 860, 860, 860, 860, 965, 965, 860, 860
};

static const uint32_t k_stock_th[3] = {
    F32_0_30, F32_0_50, F32_0_80
};

static const uint32_t k_high_th[3] = {
    F32_0_20, F32_0_35, F32_0_65
};

static const uint32_t k_strict_th[3] = {
    F32_0_38, F32_0_58, F32_0_85
};

/* Reflected CRC-32/ISO-HDLC nibble table, polynomial 0xEDB88320. */
static const uint32_t k_crc32_nibble[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu,
    0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu,
    0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu
};

static inline uint32_t rd_le32_b(const uint8_t *p) {
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8u) |
           ((uint32_t)p[2] << 16u) |
           ((uint32_t)p[3] << 24u);
}

static inline uint16_t pcnnp_rd16(uint64_t va) {
    return *(const volatile uint16_t *)(uintptr_t)va;
}

static inline uint32_t pcnnp_rd32(uint64_t va) {
    return *(const volatile uint32_t *)(uintptr_t)va;
}

static inline uint64_t pcnnp_rd64(uint64_t va) {
    return *(const volatile uint64_t *)(uintptr_t)va;
}

static inline void pcnnp_wr16(uint64_t va, uint16_t value) {
    *(volatile uint16_t *)(uintptr_t)va = value;
}

static inline void pcnnp_wr32(uint64_t va, uint32_t value) {
    *(volatile uint32_t *)(uintptr_t)va = value;
}

static inline uint32_t pcnnp_min_u32(uint32_t a, uint32_t b) {
    return a < b ? a : b;
}

static inline uint64_t pcnnp_align16(uint64_t value) {
    return (value + 15ULL) & ~15ULL;
}

static inline uint32_t pcnnp_add64(
    uint64_t a, uint64_t b, uint64_t *out) {
    if (b > UINT64_MAX - a) {
        return 0u;
    }
    *out = a + b;
    return 1u;
}

/*
 * Volatile byte accesses prevent freestanding optimization into external
 * memcpy, memset or memcmp calls and preserve actual device-visible reads.
 */
static void pcnnp_copy_bytes(
    volatile uint8_t *dst,
    const volatile uint8_t *src,
    uint32_t len) {
    for (uint32_t i = 0u; i < len; ++i) {
        dst[i] = src[i];
    }
}

static void pcnnp_zero_bytes(volatile uint8_t *dst, uint32_t len) {
    for (uint32_t i = 0u; i < len; ++i) {
        dst[i] = 0u;
    }
}

static uint32_t pcnnp_equal_bytes(
    const volatile uint8_t *a,
    const volatile uint8_t *b,
    uint32_t len) {
    uint32_t diff = 0u;
    for (uint32_t i = 0u; i < len; ++i) {
        diff |= (uint32_t)(a[i] ^ b[i]);
    }
    return diff == 0u ? 1u : 0u;
}

uint32_t z52_pcnnp_crc32_update(
    uint32_t crc, const uint8_t *buf, uint32_t len) {
    uint32_t value = crc ^ 0xFFFFFFFFu;

    for (uint32_t i = 0u; i < len; ++i) {
        value ^= (uint32_t)buf[i];
        value = (value >> 4u) ^ k_crc32_nibble[value & 15u];
        value = (value >> 4u) ^ k_crc32_nibble[value & 15u];
    }

    return value ^ 0xFFFFFFFFu;
}

uint32_t z52_pcnnp_crc32(const uint8_t *buf, uint32_t len) {
    return z52_pcnnp_crc32_update(0u, buf, len);
}

/* -------------------------------------------------------------------------
 * PCNNP and Z8M1 validation.
 * ------------------------------------------------------------------------- */

typedef struct pcnnp_stock_info {
    uint32_t end;
    uint32_t payload;
    uint32_t total;
} pcnnp_stock_info_t;

static uint32_t pcnnp_validate_stock(
    const uint8_t *stock,
    uint32_t available,
    uint32_t capacity,
    pcnnp_stock_info_t *info) {
    if (stock == NULL || info == NULL ||
        available < 0x90u || capacity < 0x90u) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    if (rd_le32_b(stock) != FW_PCNNP_MAGIC_LO ||
        rd_le32_b(stock + 4u) != FW_PCNNP_MAGIC_HI) {
        return Z52_PCNNP_ERR_BAD_MAGIC;
    }

    if (rd_le32_b(stock + 0x08u) != FW_PCNNP_HDR_SIZE ||
        rd_le32_b(stock + 0x10u) != FW_PCNNP_VERSION) {
        return Z52_PCNNP_ERR_BAD_VER;
    }

    const uint32_t end = rd_le32_b(stock + 0x18u);
    const uint32_t payload = rd_le32_b(stock + 0x20u);
    const uint32_t total = rd_le32_b(stock + 0x28u);
    const uint32_t inputs = rd_le32_b(stock + 0x40u);
    const uint32_t outputs = rd_le32_b(stock + 0x44u);
    const uint32_t stride = rd_le32_b(stock + 0x48u);

    const uint64_t expected_end =
        0x50ULL + ((uint64_t)inputs + (uint64_t)outputs) * 0x20ULL;

    if (inputs != 1u || outputs == 0u || stride != 0x20u ||
        expected_end != (uint64_t)end ||
        end < 0x90u || end > available ||
        payload == 0u || total <= end || total > capacity ||
        pcnnp_align16((uint64_t)end + payload) != (uint64_t)total) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    info->end = end;
    info->payload = payload;
    info->total = total;
    return Z52_PCNNP_ERR_OK;
}

uint32_t z52_pcnnp_validate_header(
    const uint8_t *stock_hdr,
    uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr,
    uint32_t cand_hdr_len,
    uint32_t cand_file_size) {
    if (stock_hdr == NULL || cand_hdr == NULL ||
        stock_hdr_len < 0x90u || cand_hdr_len < 0x90u ||
        cand_file_size < 0x90u || cand_file_size > slot_capacity) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    if (rd_le32_b(cand_hdr) != FW_PCNNP_MAGIC_LO ||
        rd_le32_b(cand_hdr + 4u) != FW_PCNNP_MAGIC_HI) {
        return Z52_PCNNP_ERR_BAD_MAGIC;
    }

    if (rd_le32_b(cand_hdr + 0x08u) != FW_PCNNP_HDR_SIZE ||
        rd_le32_b(cand_hdr + 0x10u) != FW_PCNNP_VERSION) {
        return Z52_PCNNP_ERR_BAD_VER;
    }

    if (rd_le32_b(cand_hdr + 0x14u) >
        rd_le32_b(stock_hdr + 0x14u)) {
        return Z52_PCNNP_ERR_WORK_OVERFLOW;
    }

    pcnnp_stock_info_t stock;
    uint32_t rc = pcnnp_validate_stock(
        stock_hdr, stock_hdr_len, slot_capacity, &stock);

    if (rc != Z52_PCNNP_ERR_OK) {
        return rc;
    }

    const uint32_t end = rd_le32_b(cand_hdr + 0x18u);
    const uint32_t payload = rd_le32_b(cand_hdr + 0x20u);
    const uint32_t total = rd_le32_b(cand_hdr + 0x28u);

    if (total != cand_file_size) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    if (stock.end > cand_hdr_len ||
        end != stock.end ||
        payload != stock.payload ||
        total != stock.total ||
        pcnnp_align16((uint64_t)end + payload) !=
            (uint64_t)cand_file_size) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    if (pcnnp_equal_bytes(stock_hdr, cand_hdr, stock.end) == 0u) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    return Z52_PCNNP_ERR_OK;
}

uint32_t z52_pcnnp_validate_z8m1_header(
    const uint8_t *stock_hdr,
    uint32_t stock_hdr_len,
    uint32_t slot_capacity,
    const uint8_t *cand_hdr,
    uint32_t cand_hdr_len,
    uint32_t cand_file_size,
    uint32_t *out_payload_len,
    uint32_t *out_payload_crc,
    uint32_t *out_stock_hdr_end,
    uint32_t *out_stock_tot) {
    if (stock_hdr == NULL || cand_hdr == NULL ||
        stock_hdr_len < 0x90u ||
        cand_hdr_len < Z52_PCNNP_Z8M1_HEADER_SIZE ||
        cand_file_size <= Z52_PCNNP_Z8M1_HEADER_SIZE ||
        out_payload_len == NULL || out_payload_crc == NULL ||
        out_stock_hdr_end == NULL || out_stock_tot == NULL) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    if (rd_le32_b(cand_hdr) != Z52_PCNNP_Z8M1_MAGIC) {
        return Z52_PCNNP_ERR_BAD_MAGIC;
    }

    if (z52_pcnnp_crc32(cand_hdr, 0x3Cu) !=
        rd_le32_b(cand_hdr + 0x3Cu)) {
        return Z52_PCNNP_ERR_BAD_CRC;
    }

    if (rd_le32_b(cand_hdr + 0x04u) != Z52_PCNNP_Z8M1_VERSION ||
        rd_le32_b(cand_hdr + 0x0Cu) != 0u ||
        rd_le32_b(cand_hdr + 0x18u) != 0u) {
        return Z52_PCNNP_ERR_BAD_VER;
    }

    for (uint32_t i = 0x24u; i < 0x3Cu; ++i) {
        if (cand_hdr[i] != 0u) {
            return Z52_PCNNP_ERR_BAD_VER;
        }
    }

    if (rd_le32_b(cand_hdr + 0x08u) >= FW_PCNNP_SLOT_COUNT) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    pcnnp_stock_info_t stock;
    uint32_t rc = pcnnp_validate_stock(
        stock_hdr, stock_hdr_len, slot_capacity, &stock);

    if (rc != Z52_PCNNP_ERR_OK) {
        return rc;
    }

    const uint32_t payload = rd_le32_b(cand_hdr + 0x10u);
    const uint32_t stock_end = rd_le32_b(cand_hdr + 0x1Cu);

    if (payload != cand_file_size - Z52_PCNNP_Z8M1_HEADER_SIZE) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    if (stock.end > PCNNP_HEADER_BYTES ||
        stock_end != stock.end ||
        payload != stock.payload ||
        pcnnp_align16((uint64_t)stock_end + payload) != stock.total) {
        return Z52_PCNNP_ERR_SHAPE_MISMATCH;
    }

    *out_payload_len = payload;
    *out_payload_crc = rd_le32_b(cand_hdr + 0x14u);
    *out_stock_hdr_end = stock.end;
    *out_stock_tot = stock.total;

    return Z52_PCNNP_ERR_OK;
}

/* -------------------------------------------------------------------------
 * Feature state and persisted mode.
 * ------------------------------------------------------------------------- */

static uint32_t pcnnp_effective_xm6_mode(uint32_t mode) {
    if (mode == Z52_PCNNP_MODE_HIGH_SENS ||
        mode == Z52_PCNNP_MODE_STRICT) {
        return mode;
    }
    return Z52_PCNNP_MODE_STOCK;
}

static void pcnnp_init_if_needed(volatile z52_pcnnp_af_state_t *st) {
    if (__atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) ==
            Z52_PCNNP_MAGIC &&
        st->version == Z52_PCNNP_VERSION) {
        return;
    }

    pcnnp_zero_bytes((volatile uint8_t *)st, (uint32_t)sizeof(*st));

    st->version = Z52_PCNNP_VERSION;
    st->mode = Z52_PCNNP_MODE_STOCK;
    st->applied_mode = Z52_PCNNP_MODE_STOCK;
    st->allow_npu_write =
        Z52_PCNNP_ALLOW_LIVE_NPU_WRITE != 0u ? 1u : 0u;

    __atomic_store_n(&st->magic, Z52_PCNNP_MAGIC, __ATOMIC_RELEASE);
}

static void pcnnp_sync_from_persist(
    volatile z52_pcnnp_af_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }

    uint32_t mode = Z52_PCNNP_MODE_STOCK;

    if (z52_setting_read_pcnnp_af_mode(&mode) ==
        Z52_SETTING_STATUS_VALID) {
        if (mode > Z52_PCNNP_MODE_SD_STOCK) {
            mode = Z52_PCNNP_MODE_STOCK;
        }

        st->mode = mode;
        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);

        if (mode != Z52_PCNNP_MODE_STOCK) {
            z52_gate_arm_from_menu();
        }
    }
}

static uint32_t pcnnp_selected_mode(
    volatile z52_pcnnp_af_state_t *st) {
    const uint32_t mode = st->mode;

    if (z52_feature_enabled(Z52_FEAT_PCNNP_AF) &&
        mode <= Z52_PCNNP_MODE_SD_STOCK) {
        return mode;
    }

    return Z52_PCNNP_MODE_STOCK;
}

/* -------------------------------------------------------------------------
 * Engine A: XM6 post-processing thresholds.
 * ------------------------------------------------------------------------- */

static uint64_t xm6_va_to_dram(uint32_t xm6_va, uint32_t span_bytes) {
    const uint64_t entry =
        FW_XM6_MMU_TBL_VA +
        (uint64_t)FW_XM6_MMU_SLOT_EXT * FW_XM6_MMU_ENTRY_STRIDE;

    const uint32_t base_xm6 = pcnnp_rd32(entry + 4ULL);
    const uint64_t dram_base = pcnnp_rd64(entry + 8ULL);
    const uint16_t size_mb = pcnnp_rd16(entry + 0x10ULL);

    if (size_mb == 0u || span_bytes == 0u || xm6_va < base_xm6) {
        return 0ULL;
    }

    const uint64_t size_bytes = ((uint64_t)size_mb) << 20ULL;
    const uint64_t delta = (uint64_t)xm6_va - base_xm6;

    uint64_t delta_end;
    uint64_t dram_va;
    uint64_t dram_end;

    if (delta >= size_bytes ||
        pcnnp_add64(delta, span_bytes, &delta_end) == 0u ||
        delta_end > size_bytes ||
        pcnnp_add64(dram_base, delta, &dram_va) == 0u ||
        pcnnp_add64(dram_va, span_bytes, &dram_end) == 0u ||
        dram_va < FW_XM6_DRAM_WIN_LO ||
        dram_end > FW_XM6_DRAM_WIN_HI ||
        dram_end < dram_va ||
        (dram_va & 3ULL) != 0ULL ||
        dram_end > UINT64_MAX - 63ULL) {
        return 0ULL;
    }

    return dram_va;
}

static uint32_t pcnnp_ensure_xm6_backup(
    volatile z52_pcnnp_af_state_t *st) {
    if (st->xm6_foreign != 0u) {
        return 0u;
    }

    if (st->xm6_backup_ready != 0u) {
        return 1u;
    }

    const uint64_t a_eff = xm6_va_to_dram(
        FW_XM6_ANIMAL_EFF_TH_VA, FW_XM6_ANIMAL_TBL_BYTES);
    const uint64_t v_eff = xm6_va_to_dram(
        FW_XM6_VEHICLE_EFF_TH_VA, FW_XM6_VEHICLE_TBL_BYTES);

    if (a_eff == 0ULL || v_eff == 0ULL) {
        return 0u;
    }

    const uint64_t a_ref = a_eff +
        (FW_XM6_ANIMAL_REF_TH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    const uint64_t a_th = a_eff +
        (FW_XM6_ANIMAL_THRESH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    const uint64_t v_ref = v_eff +
        (FW_XM6_VEHICLE_REF_TH_VA - FW_XM6_VEHICLE_EFF_TH_VA);
    const uint64_t v_th = v_eff +
        (FW_XM6_VEHICLE_THRESH_VA - FW_XM6_VEHICLE_EFF_TH_VA);

    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; ++i) {
        if (pcnnp_rd16(a_eff + 2ULL * i) !=
                (uint16_t)k_animal_eff_stock[i] ||
            pcnnp_rd16(a_ref + 2ULL * i) != 300u) {
            st->xm6_foreign = 1u;
            return 0u;
        }
    }

    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; ++i) {
        if (pcnnp_rd16(v_eff + 2ULL * i) != 981u ||
            pcnnp_rd16(v_ref + 2ULL * i) != 300u) {
            st->xm6_foreign = 1u;
            return 0u;
        }
    }

    for (uint32_t i = 0u; i < 3u; ++i) {
        if (pcnnp_rd32(a_th + 4ULL * i) != k_stock_th[i] ||
            pcnnp_rd32(v_th + 4ULL * i) != k_stock_th[i]) {
            st->xm6_foreign = 1u;
            return 0u;
        }
    }

    /*
     * All entries matched. Store their validated values without a second
     * potentially inconsistent read of the live threshold tables.
     */
    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; ++i) {
        st->stock_animal_eff[i] = k_animal_eff_stock[i];
        st->stock_animal_ref[i] = 300;
    }

    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; ++i) {
        st->stock_vehicle_eff[i] = 981;
        st->stock_vehicle_ref[i] = 300;
    }

    for (uint32_t i = 0u; i < 3u; ++i) {
        st->stock_animal_th[i] = k_stock_th[i];
        st->stock_vehicle_th[i] = k_stock_th[i];
    }

    st->xm6_animal_eff_va = a_eff;
    st->xm6_vehicle_eff_va = v_eff;
    z52_mem_wmb();
    st->xm6_backup_ready = 1u;
    st->xm6_elf_loaded = 1u;

    return 1u;
}

static void pcnnp_reset_xm6_reload(
    volatile z52_pcnnp_af_state_t *st) {
    st->xm6_elf_loaded = 1u;
    st->xm6_backup_ready = 0u;
    st->xm6_foreign = 0u;
    st->xm6_animal_eff_va = 0ULL;
    st->xm6_vehicle_eff_va = 0ULL;
    st->applied_mode = Z52_PCNNP_MODE_STOCK;
}

static uint32_t pcnnp_apply_xm6_locked(
    volatile z52_pcnnp_af_state_t *st, uint32_t mode) {
    const uint32_t effective = pcnnp_effective_xm6_mode(mode);

    if (__atomic_exchange_n(
            &st->xm6_reload_pending, 0u, __ATOMIC_ACQ_REL) != 0u) {
        pcnnp_reset_xm6_reload(st);
    }

    /*
     * In particular, Stock and SD Stock must not even resolve the XM6
     * tables when the current thresholds are already stock.
     */
    if (effective == st->applied_mode) {
        return 1u;
    }

    if (pcnnp_ensure_xm6_backup(st) == 0u) {
        return 0u;
    }

    const uint64_t a_eff = st->xm6_animal_eff_va;
    const uint64_t v_eff = st->xm6_vehicle_eff_va;

    /*
     * A changed translation requires a fresh ELF observation and backup.
     * Never reuse an old address after its mapping has changed.
     */
    if (a_eff != xm6_va_to_dram(
            FW_XM6_ANIMAL_EFF_TH_VA, FW_XM6_ANIMAL_TBL_BYTES) ||
        v_eff != xm6_va_to_dram(
            FW_XM6_VEHICLE_EFF_TH_VA, FW_XM6_VEHICLE_TBL_BYTES)) {
        st->xm6_foreign = 1u;
        return 0u;
    }

    const uint64_t a_ref = a_eff +
        (FW_XM6_ANIMAL_REF_TH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    const uint64_t a_th = a_eff +
        (FW_XM6_ANIMAL_THRESH_VA - FW_XM6_ANIMAL_EFF_TH_VA);
    const uint64_t v_ref = v_eff +
        (FW_XM6_VEHICLE_REF_TH_VA - FW_XM6_VEHICLE_EFF_TH_VA);
    const uint64_t v_th = v_eff +
        (FW_XM6_VEHICLE_THRESH_VA - FW_XM6_VEHICLE_EFF_TH_VA);

    const uint32_t stock = effective == Z52_PCNNP_MODE_STOCK;
    const uint32_t high = effective == Z52_PCNNP_MODE_HIGH_SENS;

    const int16_t *animal =
        high != 0u ? k_animal_eff_high : k_animal_eff_strict;
    const uint32_t *thresholds =
        high != 0u ? k_high_th : k_strict_th;

    const uint16_t vehicle = high != 0u ? 850u : 995u;
    const uint16_t reference = high != 0u ? 220u : 360u;

    for (uint32_t i = 0u; i < FW_XM6_ANIMAL_EFF_TH_CNT; ++i) {
        pcnnp_wr16(
            a_eff + 2ULL * i,
            stock != 0u ? (uint16_t)st->stock_animal_eff[i] :
                          (uint16_t)animal[i]);
        pcnnp_wr16(
            a_ref + 2ULL * i,
            stock != 0u ? (uint16_t)st->stock_animal_ref[i] :
                          reference);
    }

    for (uint32_t i = 0u; i < FW_XM6_VEHICLE_EFF_TH_CNT; ++i) {
        pcnnp_wr16(
            v_eff + 2ULL * i,
            stock != 0u ? (uint16_t)st->stock_vehicle_eff[i] :
                          vehicle);
        pcnnp_wr16(
            v_ref + 2ULL * i,
            stock != 0u ? (uint16_t)st->stock_vehicle_ref[i] :
                          reference);
    }

    for (uint32_t i = 0u; i < 3u; ++i) {
        pcnnp_wr32(
            a_th + 4ULL * i,
            stock != 0u ? st->stock_animal_th[i] : thresholds[i]);
        pcnnp_wr32(
            v_th + 4ULL * i,
            stock != 0u ? st->stock_vehicle_th[i] : thresholds[i]);
    }

    const uint64_t a_start = a_eff & ~63ULL;
    const uint64_t a_end =
        (a_eff + FW_XM6_ANIMAL_TBL_BYTES + 63ULL) & ~63ULL;
    const uint64_t v_start = v_eff & ~63ULL;
    const uint64_t v_end =
        (v_eff + FW_XM6_VEHICLE_TBL_BYTES + 63ULL) & ~63ULL;

    z52_mem_wmb();

    z52_mem_dcache_clean(
        (const void *)(uintptr_t)a_start, (size_t)(a_end - a_start));
    z52_mem_dcache_clean(
        (const void *)(uintptr_t)v_start, (size_t)(v_end - v_start));

    z52_mem_dsb_sy();

    st->applied_mode = effective;
    st->xm6_patch_count++;

    return 1u;
}

uint32_t z52_pcnnp_apply_xm6_tables(
    volatile z52_pcnnp_af_state_t *st, uint32_t mode) {
    if (st == NULL || mode > Z52_PCNNP_MODE_SD_STOCK) {
        return 0u;
    }

    if (__atomic_exchange_n(
            &st->xm6_busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return 0u;
    }

    const uint32_t result = pcnnp_apply_xm6_locked(st, mode);

    __atomic_store_n(&st->xm6_busy, 0u, __ATOMIC_RELEASE);
    return result;
}

/* -------------------------------------------------------------------------
 * Engine B: destination resolution and DMA rollback.
 * ------------------------------------------------------------------------- */

static uint64_t pcnnp_npu_slot_dst(
    uint32_t slot, uint32_t *out_cap, uint64_t *out_rom_src) {
    if (out_cap != NULL) {
        *out_cap = 0u;
    }
    if (out_rom_src != NULL) {
        *out_rom_src = 0ULL;
    }

    if (slot >= FW_PCNNP_SLOT_COUNT) {
        return 0ULL;
    }

    const uint64_t npu_base = pcnnp_rd64(FW_PCNNP_NPU_BASE_PTR_VA);
    const uint64_t cfg_ptr = pcnnp_rd64(FW_PCNNP_NPU_CFG_PTR_VA);

    if (npu_base == 0ULL || cfg_ptr == 0ULL ||
        (cfg_ptr & 3ULL) != 0ULL ||
        cfg_ptr > UINT64_MAX - 0x90ULL ||
        z52_mem_to_pa(cfg_ptr, (size_t)0x90u) == 0ULL) {
        return 0ULL;
    }

    const uint32_t sub_off = pcnnp_rd32(cfg_ptr + 0x80ULL);

    uint64_t acc = 0ULL;
    uint64_t rom_src = 0ULL;
    uint32_t cap = 0u;

    for (uint32_t i = 0u; i <= slot; ++i) {
        uint64_t ea;

        if (pcnnp_add64(
                FW_PCNNP_TABLE_VA,
                (uint64_t)i * FW_PCNNP_TABLE_STRIDE,
                &ea) == 0u ||
            ea > UINT64_MAX - 0x18ULL) {
            return 0ULL;
        }

        const uint64_t s = pcnnp_rd64(ea);
        const uint64_t e = pcnnp_rd64(ea + 8ULL);
        const uint32_t len = pcnnp_rd32(ea + 0x10ULL);

        if (s == 0ULL || e <= s || e - s > 0xFFFFFFFFULL) {
            return 0ULL;
        }

        const uint32_t span = (uint32_t)(e - s);

        if (len != 0u && len != span) {
            return 0ULL;
        }

        if (i < slot) {
            if (pcnnp_add64(acc, span, &acc) == 0u) {
                return 0ULL;
            }
        } else {
            rom_src = s;
            cap = span;
        }
    }

    uint64_t dst_va;
    uint64_t dst_end;

    if (rom_src == 0ULL || cap < 0x90u ||
        pcnnp_add64(npu_base, sub_off, &dst_va) == 0u ||
        pcnnp_add64(dst_va, acc, &dst_va) == 0u ||
        pcnnp_add64(dst_va, cap, &dst_end) == 0u ||
        dst_va == 0ULL || dst_end <= dst_va ||
        z52_mem_to_pa(dst_va, (size_t)cap) == 0ULL) {
        return 0ULL;
    }

    if (out_cap != NULL) {
        *out_cap = cap;
    }
    if (out_rom_src != NULL) {
        *out_rom_src = rom_src;
    }

    return dst_va;
}

static uint32_t pcnnp_resolve_dma_ch(uint32_t *out_ch) {
    const uint64_t tbl = pcnnp_rd64(FW_PCNNP_DMA_CH_TBL_PTR_VA);
    const uint64_t bytes =
        ((uint64_t)FW_PCNNP_DMA_CH_INDEX + 1ULL) * 4ULL;

    if (out_ch == NULL || tbl == 0ULL || (tbl & 3ULL) != 0ULL ||
        tbl > UINT64_MAX - bytes ||
        z52_mem_to_pa(tbl, (size_t)bytes) == 0ULL) {
        return 0u;
    }

    const uint32_t raw =
        pcnnp_rd32(tbl + (uint64_t)FW_PCNNP_DMA_CH_INDEX * 4ULL);

    if (raw < FW_PCNNP_DMA_CH_BIAS) {
        return 0u;
    }

    *out_ch = raw - FW_PCNNP_DMA_CH_BIAS;
    return 1u;
}

static uint32_t pcnnp_rollback(
    uint32_t dma_ch,
    uint64_t dst_va,
    uint64_t rom_src,
    uint32_t cap) {
    /*
     * Publish any dirty CPU-written prefix before DMA overwrites it.
     * Invalidate the old CPU view so subsequent verification reads DRAM.
     * This requires the firmware DMA helper to complete synchronously.
     */
    z52_mem_dcache_clean_inv((const void *)(uintptr_t)dst_va, cap);
    z52_mem_dsb_sy();

    fw_pcnnp_dma(dma_ch, dst_va, rom_src, cap);
    z52_mem_dsb_sy();

    z52_mem_dcache_clean_inv((const void *)(uintptr_t)dst_va, cap);
    z52_mem_dsb_sy();

    return pcnnp_equal_bytes(
        (const volatile uint8_t *)(uintptr_t)dst_va,
        (const volatile uint8_t *)(uintptr_t)rom_src,
        cap);
}

/* -------------------------------------------------------------------------
 * Pinned SD/QSD source. A source is selected once for both passes.
 * ------------------------------------------------------------------------- */

typedef struct pcnnp_source {
    char path[32];
    char drive;
    uint32_t kind;
    uint32_t generation;
    uint32_t size;
    uint64_t payload_va;
    uint32_t q_index;
    uint32_t q_generation;
    uint32_t offset;
    int32_t fd;
} pcnnp_source_t;

#ifndef Z52_PCNNP_HOST_NO_QSD

static uint32_t pcnnp_path_eq_ci(
    const volatile char *a, const char *b, uint32_t limit) {
    for (uint32_t i = 0u; i < limit; ++i) {
        char ca = a[i];
        char cb = b[i];

        if (ca == '/') {
            ca = '\\';
        }
        if (cb == '/') {
            cb = '\\';
        }

        if (ca >= 'a' && ca <= 'z') {
            ca = (char)(ca - ('a' - 'A'));
        }
        if (cb >= 'a' && cb <= 'z') {
            cb = (char)(cb - ('a' - 'A'));
        }

        if (ca != cb) {
            return 0u;
        }
        if (ca == '\0') {
            return 1u;
        }
    }

    return 0u;
}

static uint32_t pcnnp_qsd1_address(
    volatile const z52_qemu_sd_mailbox_t *box,
    uint32_t size,
    uint64_t *out) {
    uint64_t va = box->payload_va;

    if (va == 0ULL) {
        if (size > Z52_QEMU_STAGING_INLINE_MAX ||
            pcnnp_add64((uint64_t)(uintptr_t)box, 0x40ULL, &va) == 0u) {
            return 0u;
        }
    }

    if (va == 0ULL || va > UINT64_MAX - size) {
        return 0u;
    }

    *out = va;
    return 1u;
}

static uint32_t pcnnp_pick_qsd(
    pcnnp_source_t *source, const char *rel) {
    const uint32_t generation = z52_fs_mount_gen('Q');

    if ((generation & 1u) == 0u) {
        return 0u;
    }

    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();

    if (vfs != NULL && vfs->magic == Z52_QEMU_VFS_MAGIC) {
        const uint32_t q_generation = vfs->generation;
        const uint32_t count =
            pcnnp_min_u32(vfs->count, Z52_QEMU_VFS_MAX_FILES);

        for (uint32_t i = 0u; i < count; ++i) {
            volatile const z52_qemu_vfs_entry_t *entry =
                &vfs->entries[i];

            const uint32_t flags = entry->flags;

            if ((flags & Z52_QEMU_VFS_FLAG_VALID) == 0u ||
                (flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u ||
                pcnnp_path_eq_ci(
                    entry->rel_path, rel,
                    (uint32_t)sizeof(entry->rel_path)) == 0u) {
                continue;
            }

            source->kind = PCNNP_SOURCE_QSD2;
            source->drive = 'Q';
            source->generation = generation;
            source->q_generation = q_generation;
            source->q_index = i;
            source->payload_va = entry->payload_va;
            source->size = entry->payload_size;

            return 1u;
        }
    }

    volatile z52_qemu_sd_mailbox_t *box = z52_qemu_sd_mailbox();

    if (box != NULL &&
        box->magic == Z52_QEMU_SD_MAGIC &&
        (box->flags & Z52_QEMU_SD_FLAG_READY) != 0u &&
        pcnnp_path_eq_ci(
            box->rel_path, rel, (uint32_t)sizeof(box->rel_path)) != 0u) {
        source->kind = PCNNP_SOURCE_QSD1;
        source->drive = 'Q';
        source->generation = generation;
        source->size = box->payload_size;
        source->payload_va = 0ULL;

        if (pcnnp_qsd1_address(
                box, source->size, &source->payload_va) == 0u) {
            source->payload_va = 0ULL;
        }

        return 1u;
    }

    return 0u;
}

#endif /* Z52_PCNNP_HOST_NO_QSD */

static uint32_t pcnnp_source_current(const pcnnp_source_t *source) {
    if ((source->generation & 1u) == 0u ||
        z52_fs_mount_gen(source->drive) != source->generation) {
        return 0u;
    }

    if (source->kind == PCNNP_SOURCE_SD) {
        return 1u;
    }

#ifndef Z52_PCNNP_HOST_NO_QSD
    if (source->payload_va == 0ULL ||
        source->payload_va > UINT64_MAX - source->size) {
        return 0u;
    }

    if (source->kind == PCNNP_SOURCE_QSD2) {
        volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();

        if (vfs == NULL || vfs->magic != Z52_QEMU_VFS_MAGIC ||
            vfs->generation != source->q_generation ||
            source->q_index >= Z52_QEMU_VFS_MAX_FILES ||
            source->q_index >= vfs->count) {
            return 0u;
        }

        volatile const z52_qemu_vfs_entry_t *entry =
            &vfs->entries[source->q_index];

        const uint32_t flags = entry->flags;

        return ((flags & Z52_QEMU_VFS_FLAG_VALID) != 0u &&
                (flags & Z52_QEMU_VFS_FLAG_DISABLED) == 0u &&
                entry->payload_va == source->payload_va &&
                entry->payload_size == source->size &&
                pcnnp_path_eq_ci(
                    entry->rel_path, source->path + 3u,
                    (uint32_t)sizeof(entry->rel_path)) != 0u) ? 1u : 0u;
    }

    if (source->kind == PCNNP_SOURCE_QSD1) {
        volatile z52_qemu_sd_mailbox_t *box = z52_qemu_sd_mailbox();
        uint64_t va = 0ULL;

        if (box == NULL || box->magic != Z52_QEMU_SD_MAGIC ||
            (box->flags & Z52_QEMU_SD_FLAG_READY) == 0u ||
            box->payload_size != source->size ||
            pcnnp_qsd1_address(box, source->size, &va) == 0u) {
            return 0u;
        }

        return (va == source->payload_va &&
                pcnnp_path_eq_ci(
                    box->rel_path, source->path + 3u,
                    (uint32_t)sizeof(box->rel_path)) != 0u) ? 1u : 0u;
    }
#endif

    return 0u;
}

/*
 * Return 1 for a selected file, 0 for no matching file and -1 for a
 * generation change while selecting an otherwise matching source.
 */
static int32_t pcnnp_select_source(
    pcnnp_source_t *source, uint32_t slot) {
    static const char rel_template[] = "Z52\\PCNNP\\SLOT00.PCN";

    source->fd = -1;
    source->offset = 0u;
    source->kind = PCNNP_SOURCE_SD;
    source->generation = 0u;
    source->size = 0u;
    source->payload_va = 0ULL;
    source->q_generation = 0u;
    source->q_index = 0u;
    source->drive = 'Q';

    source->path[0] = 'Q';
    source->path[1] = ':';
    source->path[2] = '\\';

    pcnnp_copy_bytes(
        (volatile uint8_t *)(source->path + 3u),
        (const volatile uint8_t *)rel_template,
        (uint32_t)sizeof(rel_template));

    source->path[3u + 15u] = (char)('0' + slot);

#ifndef Z52_PCNNP_HOST_NO_QSD
    if (pcnnp_pick_qsd(source, source->path + 3u) != 0u) {
        return pcnnp_source_current(source) != 0u ? 1 : -1;
    }
#endif

    for (uint32_t i = 0u; i < 2u; ++i) {
        const char drive = i == 0u ? 'A' : 'B';
        const uint32_t generation = z52_fs_mount_gen(drive);

        if ((generation & 1u) == 0u) {
            continue;
        }

        source->path[0] = drive;
        uint32_t size = 0u;

        const int32_t rc = z52_fs_stat_size(source->path, &size);

        if (z52_fs_mount_gen(drive) != generation) {
            return -1;
        }

        if (rc != Z52_FS_OK) {
            continue;
        }

        source->kind = PCNNP_SOURCE_SD;
        source->drive = drive;
        source->generation = generation;
        source->size = size;
        return 1;
    }

    return 0;
}

static uint32_t pcnnp_source_open(pcnnp_source_t *source) {
    source->fd = -1;
    source->offset = 0u;

    if (pcnnp_source_current(source) == 0u) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    if (source->kind != PCNNP_SOURCE_SD) {
        return Z52_PCNNP_ERR_OK;
    }

    uint32_t size = 0u;

    if (z52_fs_stat_size(source->path, &size) != Z52_FS_OK ||
        size != source->size ||
        pcnnp_source_current(source) == 0u) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    source->fd = fw_fs_open(
        source->path, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);

    if (source->fd < 0) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    if (pcnnp_source_current(source) == 0u) {
        (void)fw_fs_close(source->fd);
        source->fd = -1;
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    return Z52_PCNNP_ERR_OK;
}

static uint32_t pcnnp_source_close(pcnnp_source_t *source) {
    uint32_t valid = pcnnp_source_current(source);

    if (source->fd >= 0) {
        const int32_t rc = fw_fs_close(source->fd);
        source->fd = -1;

        if (rc != 0) {
            valid = 0u;
        }
    }

    if (pcnnp_source_current(source) == 0u) {
        valid = 0u;
    }

    return valid != 0u ? Z52_PCNNP_ERR_OK : Z52_PCNNP_ERR_IO_FAIL;
}

/*
 * Every SD transfer targets an isolated, cache-line-aligned stack buffer.
 * The caller supplies a buffer with capacity rounded up to 64 bytes.
 */
static int32_t pcnnp_read_header_prefix(
    pcnnp_source_t *source, uint8_t *dst,
    uint32_t max_len, uint32_t *out_len) {
    if (source == NULL || dst == NULL || out_len == NULL ||
        max_len == 0u || max_len > PCNNP_BOUNCE_BYTES ||
        (((uintptr_t)dst & 63u) != 0u) || ((max_len & 63u) != 0u)) {
        return Z52_FS_ERR_ARG;
    }

    *out_len = 0u;

    if (pcnnp_source_current(source) == 0u) {
        return Z52_FS_ERR_STALE_MOUNT;
    }

    if (source->offset >= source->size) {
        return Z52_FS_ERR_READ;
    }

    const uint32_t take =
        pcnnp_min_u32(source->size - source->offset, max_len);

    if (source->kind == PCNNP_SOURCE_SD) {
        if (source->fd < 0) {
            return Z52_FS_ERR_OPEN;
        }

        const uint32_t cache_len = (take + 63u) & ~63u;
        uint32_t got = 0u;

        z52_mem_dcache_clean_inv(dst, cache_len);
        z52_mem_dsb_sy();

        const int32_t rc = fw_fs_read(source->fd, dst, take, &got);

        z52_mem_dsb_sy();
        z52_mem_dcache_clean_inv(dst, cache_len);
        z52_mem_dsb_sy();

        if (rc != 0 || got != take) {
            return Z52_FS_ERR_READ;
        }
    } else {
        pcnnp_copy_bytes(
            dst, (const volatile uint8_t *)(uintptr_t)
                (source->payload_va + source->offset), take);
    }

    if (pcnnp_source_current(source) == 0u) {
        return Z52_FS_ERR_STALE_MOUNT;
    }

    source->offset += take;
    *out_len = take;
    return Z52_FS_OK;
}

static uint32_t pcnnp_read_exact(
    pcnnp_source_t *source, uint8_t *dst,
    uint32_t dst_cap, uint32_t len) {
    if (source == NULL || dst == NULL || len == 0u ||
        dst_cap == 0u || dst_cap > PCNNP_BOUNCE_BYTES ||
        (((uintptr_t)dst & 63u) != 0u) ||
        ((dst_cap & 63u) != 0u) || len > dst_cap ||
        source->offset > source->size ||
        len > source->size - source->offset ||
        pcnnp_source_current(source) == 0u) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    if (source->kind == PCNNP_SOURCE_SD) {
        const uint32_t cache_len = (len + 63u) & ~63u;
        uint32_t got = 0u;

        if (source->fd < 0) {
            return Z52_PCNNP_ERR_IO_FAIL;
        }

        z52_mem_dcache_clean_inv(dst, cache_len);
        z52_mem_dsb_sy();

        const int32_t rc = fw_fs_read(source->fd, dst, len, &got);

        z52_mem_dsb_sy();
        z52_mem_dcache_clean_inv(dst, cache_len);
        z52_mem_dsb_sy();

        if (rc != 0 || got != len) {
            return Z52_PCNNP_ERR_IO_FAIL;
        }
    } else {
        const volatile uint8_t *src =
            (const volatile uint8_t *)(uintptr_t)
                (source->payload_va + source->offset);

        pcnnp_copy_bytes(dst, src, len);
    }

    if (pcnnp_source_current(source) == 0u) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    source->offset += len;
    return Z52_PCNNP_ERR_OK;
}

static uint32_t pcnnp_check_eof(
    pcnnp_source_t *source, uint8_t *bounce) {
    if (source->offset != source->size ||
        pcnnp_source_current(source) == 0u) {
        return Z52_PCNNP_ERR_IO_FAIL;
    }

    if (source->kind == PCNNP_SOURCE_SD) {
        uint32_t got = 0u;

        if (source->fd < 0 || bounce == NULL ||
            ((uintptr_t)bounce & 63u) != 0u) {
            return Z52_PCNNP_ERR_IO_FAIL;
        }

        z52_mem_dcache_clean_inv(bounce, PCNNP_CACHE_LINE);
        z52_mem_dsb_sy();

        const int32_t rc = fw_fs_read(source->fd, bounce, 1u, &got);

        z52_mem_dsb_sy();
        z52_mem_dcache_clean_inv(bounce, PCNNP_CACHE_LINE);
        z52_mem_dsb_sy();

        if (rc != 0 || got != 0u) {
            return Z52_PCNNP_ERR_IO_FAIL;
        }

        uint32_t size = 0u;

        if (pcnnp_source_current(source) == 0u ||
            z52_fs_stat_size(source->path, &size) != Z52_FS_OK ||
            size != source->size) {
            return Z52_PCNNP_ERR_IO_FAIL;
        }
    }

    return pcnnp_source_current(source) != 0u ?
        Z52_PCNNP_ERR_OK : Z52_PCNNP_ERR_IO_FAIL;
}

/* -------------------------------------------------------------------------
 * Two-pass container verification and guarded commit.
 * ------------------------------------------------------------------------- */

typedef struct pcnnp_model {
    uint32_t z8m1;
    uint32_t end;
    uint32_t payload;
    uint32_t total;
    uint32_t expected_crc;
    uint32_t pass1_crc;
    uint32_t header_crc;
} pcnnp_model_t;

static uint32_t pcnnp_parse_model(
    const uint8_t *rom,
    uint32_t cap,
    uint32_t slot,
    const uint8_t *header,
    uint32_t available,
    uint32_t file_size,
    pcnnp_model_t *model) {
    if (available < 4u) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    const uint32_t stock_len = pcnnp_min_u32(cap, PCNNP_HEADER_BYTES);

    model->pass1_crc = 0u;
    model->expected_crc = 0u;

    if (rd_le32_b(header) == Z52_PCNNP_Z8M1_MAGIC) {
        model->z8m1 = 1u;

        const uint32_t rc = z52_pcnnp_validate_z8m1_header(
            rom, stock_len, cap,
            header, available, file_size,
            &model->payload, &model->expected_crc,
            &model->end, &model->total);

        if (rc != Z52_PCNNP_ERR_OK) {
            return rc;
        }

        if (rd_le32_b(header + 0x08u) != slot) {
            return Z52_PCNNP_ERR_SHAPE_MISMATCH;
        }

        model->header_crc = rd_le32_b(header + 0x3Cu);
        return Z52_PCNNP_ERR_OK;
    }

    model->z8m1 = 0u;

    const uint32_t rc = z52_pcnnp_validate_header(
        rom, stock_len, cap, header, available, file_size);

    if (rc != Z52_PCNNP_ERR_OK) {
        return rc;
    }

    model->end = rd_le32_b(rom + 0x18u);
    model->payload = rd_le32_b(rom + 0x20u);
    model->total = rd_le32_b(rom + 0x28u);
    model->header_crc = z52_pcnnp_crc32(header, model->end);

    return Z52_PCNNP_ERR_OK;
}

static uint32_t pcnnp_same_model(
    const pcnnp_model_t *a, const pcnnp_model_t *b) {
    return (a->z8m1 == b->z8m1 &&
            a->end == b->end &&
            a->payload == b->payload &&
            a->total == b->total &&
            a->expected_crc == b->expected_crc &&
            a->header_crc == b->header_crc) ? 1u : 0u;
}

/*
 * Process a contiguous file chunk.
 *
 * For Z8M1, CRC covers only the payload. For raw PCNNP, CRC covers the
 * entire file and is compared between the two passes.
 */
static uint32_t pcnnp_process_chunk(
    const pcnnp_model_t *model,
    const uint8_t *data,
    uint32_t offset,
    uint32_t len,
    uint32_t *crc,
    volatile uint8_t *dst) {
    if (model->z8m1 != 0u) {
        uint32_t skip = 0u;

        if (offset < Z52_PCNNP_Z8M1_HEADER_SIZE) {
            skip = pcnnp_min_u32(
                len, Z52_PCNNP_Z8M1_HEADER_SIZE - offset);
        }

        if (skip < len) {
            const uint32_t payload_off =
                offset + skip - Z52_PCNNP_Z8M1_HEADER_SIZE;
            const uint32_t take = len - skip;

            if (payload_off > model->payload ||
                take > model->payload - payload_off) {
                return Z52_PCNNP_ERR_BAD_SIZE;
            }

            *crc = z52_pcnnp_crc32_update(*crc, data + skip, take);

            if (dst != NULL) {
                pcnnp_copy_bytes(
                    dst + model->end + payload_off, data + skip, take);
            }
        }

        return Z52_PCNNP_ERR_OK;
    }

    if (offset > model->total || len > model->total - offset) {
        return Z52_PCNNP_ERR_BAD_SIZE;
    }

    const uint32_t padding_start = model->end + model->payload;

    if (offset + len > padding_start) {
        const uint32_t first =
            offset < padding_start ? padding_start - offset : 0u;

        for (uint32_t i = first; i < len; ++i) {
            if (data[i] != 0u) {
                return Z52_PCNNP_ERR_BAD_PADDING;
            }
        }
    }

    *crc = z52_pcnnp_crc32_update(*crc, data, len);

    if (dst != NULL) {
        pcnnp_copy_bytes(dst + offset, data, len);
    }

    return Z52_PCNNP_ERR_OK;
}

static uint32_t pcnnp_stream_pass(
    pcnnp_source_t *source,
    const uint8_t *rom,
    uint32_t cap,
    uint32_t slot,
    pcnnp_model_t *verified,
    uint8_t *hdr_buf,
    uint8_t *bounce,
    volatile uint8_t *dst) {
    const uint32_t commit = dst != NULL ? 1u : 0u;
    uint32_t rc = pcnnp_source_open(source);

    if (rc != Z52_PCNNP_ERR_OK) {
        return rc;
    }

    uint32_t crc = 0u;
    pcnnp_model_t current;

    /*
     * Pass 1 reads a dedicated aligned header buffer.
     * Pass 2 starts with a full bounce chunk, allowing a real 4096-byte
     * partial commit after two successful 2048-byte reads.
     */
    uint8_t *first = commit != 0u ? bounce : hdr_buf;

    uint32_t first_len = 0u;

    if (commit == 0u) {
        if (pcnnp_read_header_prefix(
                source, hdr_buf, PCNNP_HEADER_BYTES, &first_len) !=
            Z52_FS_OK) {
            rc = Z52_PCNNP_ERR_IO_FAIL;
            goto finish;
        }
    } else {
        first_len = pcnnp_min_u32(source->size, PCNNP_BOUNCE_BYTES);
        rc = pcnnp_read_exact(
            source, bounce, PCNNP_BOUNCE_BYTES, first_len);
        if (rc != Z52_PCNNP_ERR_OK) {
            goto finish;
        }
    }

    if (first_len < 4u) {
        rc = Z52_PCNNP_ERR_BAD_SIZE;
        goto finish;
    }

    rc = pcnnp_parse_model(
        rom, cap, slot, first,
        pcnnp_min_u32(first_len, PCNNP_HEADER_BYTES),
        source->size, &current);

    if (rc != Z52_PCNNP_ERR_OK) {
        goto finish;
    }

    if (commit != 0u) {
        if (pcnnp_same_model(verified, &current) == 0u) {
            rc = Z52_PCNNP_ERR_BAD_CRC;
            goto finish;
        }

        if (current.z8m1 != 0u &&
            pcnnp_equal_bytes(
                hdr_buf, first, Z52_PCNNP_Z8M1_HEADER_SIZE) == 0u) {
            rc = Z52_PCNNP_ERR_BAD_CRC;
            goto finish;
        }

        if (current.z8m1 != 0u) {
            pcnnp_copy_bytes(dst, rom, current.end);
        }
    }

    rc = pcnnp_process_chunk(
        &current, first, 0u, first_len, &crc, dst);

    if (rc != Z52_PCNNP_ERR_OK) {
        goto finish;
    }

    while (source->offset < source->size) {
        const uint32_t offset = source->offset;
        const uint32_t take =
            pcnnp_min_u32(source->size - offset, PCNNP_BOUNCE_BYTES);

        rc = pcnnp_read_exact(source, bounce, PCNNP_BOUNCE_BYTES, take);
        if (rc != Z52_PCNNP_ERR_OK) {
            goto finish;
        }

        rc = pcnnp_process_chunk(
            &current, bounce, offset, take, &crc, dst);

        if (rc != Z52_PCNNP_ERR_OK) {
            goto finish;
        }
    }

    rc = pcnnp_check_eof(source, bounce);
    if (rc != Z52_PCNNP_ERR_OK) {
        goto finish;
    }

    if ((current.z8m1 != 0u && crc != current.expected_crc) ||
        (commit != 0u && crc != verified->pass1_crc)) {
        rc = Z52_PCNNP_ERR_BAD_CRC;
        goto finish;
    }

    if (commit != 0u && current.z8m1 != 0u) {
        const uint32_t used = current.end + current.payload;
        pcnnp_zero_bytes(dst + used, current.total - used);
    }

    if (commit == 0u) {
        verified->z8m1 = current.z8m1;
        verified->end = current.end;
        verified->payload = current.payload;
        verified->total = current.total;
        verified->expected_crc = current.expected_crc;
        verified->pass1_crc = crc;
        verified->header_crc = current.header_crc;
    }

finish:
    {
        const uint32_t close_rc = pcnnp_source_close(source);

        if (close_rc != Z52_PCNNP_ERR_OK) {
            rc = close_rc;
        }
    }

    return rc;
}

static void pcnnp_clear_sd_results(
    volatile z52_pcnnp_af_state_t *st) {
    st->sd_loaded_mask = 0u;
    st->sd_reject_mask = 0u;
    st->sd_verified_mask = 0u;
    st->sd_corrupt_mask = 0u;
    st->sd_restore_pending = 0u;
    st->sd_scan_done = 0u;
    st->sd_last_mount_gen = 0u;
    st->last_error = Z52_PCNNP_ERR_OK;

    for (uint32_t i = 0u; i < FW_PCNNP_SLOT_COUNT; ++i) {
        st->sd_slot_bytes[i] = 0u;
        st->sd_slot_err[i] = Z52_PCNNP_ERR_OK;
    }
}

static void pcnnp_record_error(
    volatile z52_pcnnp_af_state_t *st,
    uint32_t slot,
    uint32_t error,
    uint32_t rejected) {
    const uint32_t bit = 1u << slot;

    st->sd_slot_err[slot] = (uint8_t)error;

    /* Preserve the most severe diagnostic across subsequent slot scans. */
    if (st->last_error != Z52_PCNNP_ERR_ROLLBACK_FAIL &&
        (error != Z52_PCNNP_ERR_NOT_QUIESCED ||
         st->last_error == Z52_PCNNP_ERR_OK)) {
        st->last_error = error;
    }

    if (rejected != 0u) {
        st->sd_reject_mask |= bit;
        st->sd_slot_bytes[slot] = 0u;
    }

    if (error == Z52_PCNNP_ERR_ROLLBACK_FAIL) {
        st->sd_corrupt_mask |= bit;
        st->last_error = error;
    }
}

/*
 * The only feature entry point allowed to initiate model commits is the
 * stock loader's after-hook. The independent safety latch defaults to zero.
 */
static void pcnnp_try_load_sd_slots(
    volatile z52_pcnnp_af_state_t *st) {
    if (z52_cam_is_recording() != 0) {
        st->sd_rec_skips++;
        if (st->last_error != Z52_PCNNP_ERR_ROLLBACK_FAIL) {
            st->last_error = Z52_PCNNP_ERR_RECORDING;
        }
        return;
    }

    uint8_t hdr_buf[256] __attribute__((aligned(64)));
    uint8_t bounce[2048] __attribute__((aligned(64)));

    pcnnp_clear_sd_results(st);

    for (uint32_t slot = 0u; slot < FW_PCNNP_SLOT_COUNT; ++slot) {
        const uint32_t bit = 1u << slot;
        pcnnp_source_t source;

        const int32_t selected = pcnnp_select_source(&source, slot);

        if (selected == 0) {
            continue;
        }

        if (selected < 0) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_IO_FAIL, 1u);
            continue;
        }

        uint32_t cap = 0u;
        uint64_t rom_src = 0ULL;

        const uint64_t dst_va =
            pcnnp_npu_slot_dst(slot, &cap, &rom_src);

        if (dst_va == 0ULL || rom_src == 0ULL || cap < 0x90u) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_NO_NPU_POOL, 1u);
            continue;
        }

        if (source.size < Z52_PCNNP_Z8M1_HEADER_SIZE ||
            source.size > cap) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_BAD_SIZE, 1u);
            continue;
        }

        const uint8_t *rom = (const uint8_t *)(uintptr_t)rom_src;
        pcnnp_model_t verified;

        /* Pass 1 never writes or reads the NPU destination. */
        uint32_t rc = pcnnp_stream_pass(
            &source, rom, cap, slot, &verified,
            hdr_buf, bounce, NULL);

        if (rc != Z52_PCNNP_ERR_OK) {
            pcnnp_record_error(st, slot, rc, 1u);
            continue;
        }

        st->sd_verified_mask |= bit;
        st->sd_slot_bytes[slot] = verified.total;

        if (__atomic_load_n(
                &st->allow_npu_write, __ATOMIC_ACQUIRE) == 0u) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_NOT_QUIESCED, 0u);
            continue;
        }

        uint32_t dma_ch = 0u;

        if (pcnnp_resolve_dma_ch(&dma_ch) == 0u) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_NO_DMA_CH, 1u);
            continue;
        }

        /*
         * Recheck the destination descriptor and mapping after potentially
         * lengthy SD verification. A changed destination is not writable.
         */
        uint32_t current_cap = 0u;
        uint64_t current_rom = 0ULL;

        const uint64_t current_dst =
            pcnnp_npu_slot_dst(slot, &current_cap, &current_rom);

        if (current_dst != dst_va ||
            current_cap != cap || current_rom != rom_src) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_NO_NPU_POOL, 1u);
            continue;
        }

        if (__atomic_load_n(
                &st->allow_npu_write, __ATOMIC_ACQUIRE) == 0u ||
            pcnnp_selected_mode(st) != Z52_PCNNP_MODE_SD_STOCK) {
            pcnnp_record_error(
                st, slot, Z52_PCNNP_ERR_NOT_QUIESCED, 0u);
            continue;
        }

        /*
         * Pass 2 reopens only the previously pinned source.
         * Any failure requires full-slot rollback with the resolved channel.
         */
        rc = pcnnp_stream_pass(
            &source, rom, cap, slot, &verified,
            hdr_buf, bounce, (volatile uint8_t *)(uintptr_t)dst_va);

        if (rc != Z52_PCNNP_ERR_OK) {
            if (pcnnp_rollback(dma_ch, dst_va, rom_src, cap) == 0u) {
                rc = Z52_PCNNP_ERR_ROLLBACK_FAIL;
            }

            pcnnp_record_error(st, slot, rc, 1u);
            continue;
        }

        z52_mem_dsb_sy();
        fw_pcnnp_dcache_clean(dst_va, verified.total);
        z52_mem_dsb_sy();

        st->sd_loaded_mask |= bit;
        st->sd_slot_err[slot] = Z52_PCNNP_ERR_OK;
    }

    st->sd_last_mount_gen =
        z52_fs_mount_gen('A') ^
        (z52_fs_mount_gen('B') << 16u) ^
        (z52_fs_mount_gen('Q') << 8u);

    st->sd_scan_done = 1u;

    if (pcnnp_selected_mode(st) != Z52_PCNNP_MODE_SD_STOCK &&
        (st->sd_loaded_mask | st->sd_corrupt_mask) != 0u) {
        st->sd_restore_pending = 1u;
    }
}

/* -------------------------------------------------------------------------
 * Lifecycle and menu.
 * ------------------------------------------------------------------------- */

void z52_pcnnp_init(void) {
    pcnnp_init_if_needed(z52_pcnnp_af_state());
}

void z52_pcnnp_tick(void) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);

    const uint32_t want = pcnnp_selected_mode(st);
    const uint32_t want_xm6 = pcnnp_effective_xm6_mode(want);

    const uint32_t reload_pending = __atomic_load_n(
        &st->xm6_reload_pending, __ATOMIC_ACQUIRE);

    if (reload_pending != 0u ||
        (want_xm6 != st->applied_mode && st->xm6_foreign == 0u)) {
        (void)z52_pcnnp_apply_xm6_tables(st, want_xm6);
    }

    /*
     * Model restoration is deferred to the next stock ROM loader call.
     * No filesystem access or NPU writes are permitted from tick.
     */
    if (want != Z52_PCNNP_MODE_SD_STOCK &&
        (st->sd_loaded_mask | st->sd_corrupt_mask) != 0u) {
        st->sd_restore_pending = 1u;
    }
}

uint32_t z52_pcnnp_menu_get(void) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);

    const uint32_t mode = st->mode;

    return mode <= Z52_PCNNP_MODE_SD_STOCK ?
        mode : Z52_PCNNP_MODE_STOCK;
}

void z52_pcnnp_menu_pick(uint32_t idx) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    pcnnp_init_if_needed(st);

    const uint32_t next = idx <= Z52_PCNNP_MODE_SD_STOCK ?
        idx : Z52_PCNNP_MODE_STOCK;

    st->mode = next;

    if (next == Z52_PCNNP_MODE_SD_STOCK) {
        st->sd_rescan_req = 1u;
        st->sd_restore_pending = 0u;
    } else {
        st->sd_rescan_req = 0u;

        if ((st->sd_loaded_mask | st->sd_corrupt_mask) != 0u) {
            st->sd_restore_pending = 1u;
        }
    }

    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);

    if (next != Z52_PCNNP_MODE_STOCK) {
        z52_gate_arm_from_menu();
    }

    if (z52_setting_set_pcnnp_af_mode(next) <= 0) {
        if (st->last_error != Z52_PCNNP_ERR_ROLLBACK_FAIL) {
            st->last_error = Z52_PCNNP_ERR_IO_FAIL;
        }
    }

    const uint32_t want_xm6 =
        pcnnp_effective_xm6_mode(pcnnp_selected_mode(st));

    const uint32_t reload_pending = __atomic_load_n(
        &st->xm6_reload_pending, __ATOMIC_ACQUIRE);

    if (reload_pending != 0u ||
        (want_xm6 != st->applied_mode && st->xm6_foreign == 0u)) {
        (void)z52_pcnnp_apply_xm6_tables(st, want_xm6);
    }
}

/* Slot 78: stock PCNNP DMA loader. */

void z52_pcnnp_load_before(uint64_t *regs) {
    (void)regs;

    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);

    const uint32_t cpu = z52_rtos_cpu_id() & 3u;
    st->load_step_before[cpu] = pcnnp_rd32(FW_PCNNP_LOADER_STEP_VA);
    z52_mem_wmb();
    st->load_step_valid[cpu] = 1u;
}

void z52_pcnnp_load_after(uint64_t *regs) {
    (void)regs;

    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    if (__atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) !=
            Z52_PCNNP_MAGIC ||
        st->version != Z52_PCNNP_VERSION) {
        return;
    }

    const uint32_t cpu = z52_rtos_cpu_id() & 3u;
    const uint8_t valid = st->load_step_valid[cpu];
    const uint32_t step_before = st->load_step_before[cpu];
    st->load_step_valid[cpu] = 0u;
    const uint32_t step_after = pcnnp_rd32(FW_PCNNP_LOADER_STEP_VA);

    st->pcnnp_load_calls++;

    if (valid == 0u ||
        step_before >= FW_PCNNP_LOADER_STEP_DONE ||
        step_after < FW_PCNNP_LOADER_STEP_DONE) {
        st->load_step_skips++;
        return;
    }

    if (__atomic_exchange_n(&st->sd_busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }

    st->pcnnp_load_completed++;
    st->sd_rescan_req = 0u;

    if (pcnnp_selected_mode(st) == Z52_PCNNP_MODE_SD_STOCK) {
        pcnnp_try_load_sd_slots(st);
    } else {
        /*
         * The stock loader has supplied the ROM models. Discard the
         * previous scan's slot diagnostics and restoration request.
         */
        pcnnp_clear_sd_results(st);
    }

    __atomic_store_n(&st->sd_busy, 0u, __ATOMIC_RELEASE);
}

/* Slot 79: CEVA-XM6 AI ELF loader. */

void z52_pcnnp_xm6_elf_before(uint64_t *regs) {
    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    pcnnp_init_if_needed(st);
    pcnnp_sync_from_persist(st);

    st->xm6_elf_is_ai[z52_rtos_cpu_id() & 3u] =
        regs != NULL && regs[0] == FW_XM6_ELF_AI_ROM_VA ? 1u : 0u;
}

void z52_pcnnp_xm6_elf_after(uint64_t *regs) {
    (void)regs;

    volatile z52_pcnnp_af_state_t *st = z52_pcnnp_af_state();

    if (__atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) !=
            Z52_PCNNP_MAGIC ||
        st->version != Z52_PCNNP_VERSION) {
        return;
    }

    const uint32_t cpu = z52_rtos_cpu_id() & 3u;
    const uint8_t is_ai = st->xm6_elf_is_ai[cpu];

    st->xm6_elf_is_ai[cpu] = 0u;

    if (is_ai == 0u) {
        return;
    }

    /*
     * Reset the backup, foreign flag and effective mode under xm6_busy.
     * A busy applicator leaves this request pending for the next tick.
     */
    __atomic_store_n(&st->xm6_reload_pending, 1u, __ATOMIC_RELEASE);

    const uint32_t want_xm6 =
        pcnnp_effective_xm6_mode(pcnnp_selected_mode(st));

    (void)z52_pcnnp_apply_xm6_tables(st, want_xm6);
}

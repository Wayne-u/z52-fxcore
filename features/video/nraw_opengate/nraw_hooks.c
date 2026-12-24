#include "nraw_internal.h"

/* ---- Hook 1: Movie plan-type chooser (0x4103BB48: b 0x4103E540) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x4103E540(x0 = movie state):
 *   [x0 + 0x38C] == 6 (N-RAW) && [x0 + 0x37C] == 6 (6K FX N-RAW):
 *   Stock Z5 II rejects size == 6 via `and w8, w1, #~1; cmp w8, #4; b.ne 0x4103e5a0`
 *   and falls back to plan type 3 (1138-row FHD binning).
 *   Returning plan type 6 (or 9 when [x0+0x0C] != 0) routes all 34 callers of 0x4103BAE0
 *   into Z5 II's native 6064x3432 REC6 6K sensor/ISP/size path!
 */
void z52_og_plan_type_mov_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t fmt = og_effective_format(st);
    if (fmt != Z52_NRAW_FMT_6K_16_9 && fmt != Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    st->saved_plan_type_ctx[nraw_og_cpu_slot()] = regs[0];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_plan_type_mov_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t ctx = st->saved_plan_type_ctx[cpu];
    st->saved_plan_type_ctx[cpu] = 0ULL;
    if (!dram_ptr_ok(ctx, 0x390ULL)) {
        return;
    }
    uint32_t fmt = og_effective_format(st);
    if (fmt != Z52_NRAW_FMT_6K_16_9 && fmt != Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    uint32_t plan = og_6k_plan(ctx);
    if ((uint32_t)regs[0] == 3u && plan) {
        regs[0] = plan;
        st->plan_type_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 2: Sensor plan selector (0x4103B3BC BL & 0x4103AEB4 B-tail -> 0x4103D000) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x4103D000 jump table 0x0A02BB21D0:
 *   area == 4 && (type == 6 || type == 9)   -> 6K REC6 (0x0A029842B8)
 *   area == 4 && (type == 11 || type == 13) -> 4K REC4 (0x0A029844D4)
 */
static uint32_t og_plan_path(uint64_t spec) {
    if (!dram_ptr_ok(spec, 0x10ULL)) {
        return 0u;
    }
    uint32_t t    = rd32(spec + 0x0ULL);
    uint32_t area = rd32(spec + 0x4ULL);
    if (area != 4u) {
        return 0u;
    }
    if (t == 6u || t == 9u) {
        return 6u;
    }
    if (t == 11u || t == 13u) {
        return 4u;
    }
    return 0u;
}

void z52_og_plan_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    if (og_active_32_kind(st) != 0u) {
        st->saved_plan_spec[nraw_og_cpu_slot()] = regs[2];
        __asm__ volatile("dmb ishst" ::: "memory");
    }
}

void z52_og_plan_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint64_t spec = st->saved_plan_spec[cpu];
    st->saved_plan_spec[cpu] = 0ULL;

    uint32_t kind = og_active_32_kind(st);
    uint32_t path = og_plan_path(spec);

    /* Only the applier owns shared geometry. A late query must not swap it back. */
    if (!kind || st->og_synced_kind != kind || st->og_sync_foreign ||
        (path != kind && !st->force_apply)) {
        return;
    }

    uint64_t rec = regs[0];
    if (kind == 6u && rec == FW_OG_REC6_VA) {
        if (rd16(FW_OG_REC6_VA + 6ULL) == 6064u &&
            og_row_mixed(FW_OG_REC6_VA + 0x002ULL) &&
            og_row_mixed(FW_OG_REC6_VA + 0x19EULL) &&
            og_row_mixed(FW_OG_REC6_VA + 0x1F4ULL) &&
            og_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
            wr16(FW_OG_REC6_VA + 0x002ULL, 4040u);
            wr16(FW_OG_REC6_VA + 0x19EULL, 4040u);
            wr16(FW_OG_REC6_VA + 0x1F4ULL, 4040u);
            og_copy_block16(FW_OG_REC6_VA + 0x202ULL, FW_OG_BLOCK_OPEN_VA);
            st->hook_hits++;
        }
    } else if (kind == 4u && rec == FW_OG_REC4_VA) {
        if (og_block_mixed(FW_OG_REC4_VA + 0x202ULL)) {
            wr16(FW_OG_REC4_VA + 0x002ULL, 4038u);
            wr16(FW_OG_REC4_VA + 0x19EULL, 4038u);
            wr16(FW_OG_REC4_VA + 0x1F4ULL, 2692u);
            og_copy_block16(FW_OG_REC4_VA + 0x202ULL, FW_OG_BLOCK_OPEN_VA);
            st->hook_hits++;
        }
    }
}

/* ---- Hook 3: Dims query race-fix (5 BL callers -> 0x4103B37C, matches z63patch::g10_dims) ---- */
void z52_og_dims_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 6u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_dims_spec[cpu] = regs[0];
    st->saved_dims_out[cpu]  = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_dims_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint64_t spec = st->saved_dims_spec[cpu];
    uint64_t out  = st->saved_dims_out[cpu];
    st->saved_dims_spec[cpu] = 0ULL;
    st->saved_dims_out[cpu]  = 0ULL;

    if ((uint32_t)regs[0] == 0u || og_active_32_kind(st) != 6u) {
        return;
    }
    if (!dram_ptr_ok(out, 4ULL) || (out & 1ULL) != 0ULL) {
        return;
    }
    if (og_plan_path(spec) != 6u && st->force_apply == 0u) {
        return;
    }
    if (rd16(out) == 6064u && rd16(out + 2ULL) == 3432u) {
        wr16(out + 2ULL, 4040u);
        st->dims_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 4: Sensor setup memcpy race-fix (0x4108ADC0 -> fw_memcpy, matches z63patch::g10_sens) ---- */
void z52_og_sens_copy_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_sens_dst[cpu] = regs[0];
    st->saved_sens_src[cpu] = regs[1];
    st->saved_sens_len[cpu] = (uint32_t)regs[2];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_sens_copy_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t dst = st->saved_sens_dst[cpu];
    uint64_t src = st->saved_sens_src[cpu];
    uint32_t len = st->saved_sens_len[cpu];
    st->saved_sens_dst[cpu] = 0ULL;
    st->saved_sens_src[cpu] = 0ULL;
    st->saved_sens_len[cpu] = 0u;

    uint32_t kind = og_active_32_kind(st);
    if (kind == 0u || dst != FW_OG_SENS_COPY2_VA || len != FW_OG_SENS_COPY2_LEN) {
        return;
    }
    if (kind == 6u && src == FW_OG_REC6_VA + 0x19CULL) {
        if (rd16(FW_OG_SENS_COPY1_VA + 6ULL) == 6064u &&
            og_row_mixed(FW_OG_SENS_COPY1_VA + 2ULL) &&
            og_row_mixed(FW_OG_SENS_COPY2_VA + 2ULL) &&
            og_row_mixed(FW_OG_SENS_COPY2_VA + 0x58ULL) &&
            og_block_mixed(FW_OG_SENS_COPY2_VA + 0x66ULL)) {
            wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4040u);
            wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4040u);
            wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 4040u);
            og_copy_block16(FW_OG_SENS_COPY2_VA + 0x66ULL, FW_OG_BLOCK_OPEN_VA);
            st->sens_fixes++;
            st->hook_hits++;
        }
    } else if (kind == 4u && src == FW_OG_REC4_VA + 0x19CULL) {
        if (og_block_mixed(FW_OG_SENS_COPY2_VA + 0x66ULL)) {
            uint16_t c1_r = rd16(FW_OG_SENS_COPY1_VA + 2ULL);
            uint16_t c2_r = rd16(FW_OG_SENS_COPY2_VA + 2ULL);
            uint16_t c2_o = rd16(FW_OG_SENS_COPY2_VA + 0x58ULL);
            if (c1_r == 3432u || c1_r == 4038u) wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4038u);
            if (c2_r == 3432u || c2_r == 4038u) wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4038u);
            if (c2_o == 2288u || c2_o == 2692u) wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 2692u);
            og_copy_block16(FW_OG_SENS_COPY2_VA + 0x66ULL, FW_OG_BLOCK_OPEN_VA);
            st->sens_fixes++;
            st->hook_hits++;
        }
    }
}

/* ---- Hook 5: Size function (~0x4103D4F4) 6K & 4K register-preserving tail B hooks ---- */
/*
 * Disassembly-verified Z5 II C1.20 straight-line blocks (zero mid-block targets, dead NZCV):
 *   All 8 callers of 0x4103D42C live in the AF/subject-detection coordinate-transform library
 *   (0x4102E000..0x41031FFF). In 0x4102F86C (sensor -> 6048x4032 full-frame), area=4 adds
 *   ((out_w * 2/3) - out_h) / 2 to Y; keeping w2/w1/w3 at 16:9 (2160/1080) injects a +200/+100
 *   letterbox Y-offset and 32:27 aspect distortion into face/eye detection boxes.
 *   6K branch (0x4103D614..0x4103D638 -> b 0x4103DB28):
 *     w20 = 3432 -> 4040, w14 = 14 -> 4, w16 = 3402 -> 4032,
 *     w2 = 2160 -> 2560 (3840x2560 3:2), w1/w3 = 3240 -> 3840 (5760x3840 3:2; e-VR -> 3598)
 *   4K branch (0x4103D698..0x4103D6C8 -> b 0x4103E070):
 *     w23 = 3432 -> 4040, w20 = 2288 -> 2692, w16 = 2268 -> 2688,
 *     w2/w1/w3 = 1080 -> 1280 (1920x1280 3:2)
 */
void z52_og_size_6k_tail(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 6u) {
        return;
    }
    regs[20] = 4040ULL; /* w20: readout rows 3432 -> 4040 */
    regs[14] = 4ULL;    /* w14: 6K top offset  14 -> 4 */
    regs[16] = 4032ULL; /* w16: 6K active rows 3402 -> 4032 */
    regs[2]  = 2560ULL; /* w2:  3:2 output height 2160 -> 2560 (3840x2560) */
    uint64_t mid_h = ((uint32_t)regs[17] == 5760u) ? 3840ULL : 3598ULL;
    regs[1]  = mid_h;   /* w1:  3:2 intermediate height 3240 -> 3840 */
    regs[3]  = mid_h;   /* w3:  3:2 stage-2 input height 3240 -> 3840 */
    st->size_fixes++;
    st->hook_hits++;
}

void z52_og_size_4k_tail(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 4u) {
        return;
    }
    regs[23] = 4040ULL; /* w23: sensor raw rows 3432 -> 4040 */
    regs[20] = 2692ULL; /* w20: 4K reduced rows 2288 -> 2692 */
    regs[16] = 2688ULL; /* w16: 4K active rows  2268 -> 2688 */
    regs[2]  = 1280ULL; /* w2:  3:2 output height 1080 -> 1280 (1920x1280) */
    regs[1]  = 1280ULL; /* w1:  3:2 intermediate height 1080 -> 1280 */
    regs[3]  = 1280ULL; /* w3:  3:2 stage-2 input height 1080 -> 1280 */
    st->size_fixes++;
    st->hook_hits++;
}

/* ---- Hook 6: Sensor-mode classifier (17 BL callers -> 0x41143EEC) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x41143EEC (jump table 0x0A02BB46D0):
 *   type [x0] == 5 -> 0x41143FCC:
 *     sub w9, [x0+4], #3; cmp w9, #4; b.hs 0x41143ffc (mov w0, #9; ret)
 *   On Z5 II, FX movie area is 2 -> returns 9 (FX 16:9 movie); 3:2 photo mode is 8!
 *   (Note: Z6 III had 10 -> 8 because its area indices were shifted +1.)
 */
void z52_og_cls_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    st->saved_cls_in[nraw_og_cpu_slot()] = regs[0];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_cls_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t in  = st->saved_cls_in[cpu];
    st->saved_cls_in[cpu] = 0ULL;

    if (og_active_32_kind(st) == 0u || (uint32_t)regs[0] != 9u || !dram_ptr_ok(in, 8ULL)) {
        return;
    }
    if (rd32(in + 0x0ULL) == 5u && (rd32(in + 0x4ULL) - 3u) >= 4u) {
        regs[0] = 8ULL;
        st->cls_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 7: N-RAW TENC frame budget ring-slot cap (2 BL callers -> 0x40E550DC) ---- */
/*
 * PASS-safe ring-slot cap (matches z63patch::og_budget_cap):
 *   - Request type [req + 0x00] MUST be 10 (movie N-RAW; never touches still HE type 12!).
 *   - Primary buffer ([req+0x30] != 0) dims at +0x1A/+0x1C; else secondary ([req+0x80] != 0) at +0x78/+0x7A.
 *   - Factor index at [req + 0xB8], table FW_OG_TENC_FACTOR_TBL1_VA (0x0A02AF5310).
 *   - If received dims satisfy og_dims_open(w, h) and rounded-up budget > 7,763,456 B,
 *     caps factor index to 8 (2.5 bpp = 7,650,816 B at 6060x4040).
 */
void z52_og_budget_before(uint64_t *regs) {
    uint64_t req = regs[0];
    if (!dram_ptr_ok(req, 0xC0ULL)) {
        return;
    }
    if (rd32(req + 0x00ULL) != FW_OG_NRAW_BUDGET_TYPE) {
        return; /* Movie N-RAW only; never alter still HE (type 12) */
    }
    uint32_t w = 0u, h = 0u;
    if (rd64(req + 0x30ULL) != 0ULL) {
        w = rd16(req + 0x1AULL);
        h = rd16(req + 0x1CULL);
    } else if (rd64(req + 0x80ULL) != 0ULL) {
        w = rd16(req + 0x78ULL);
        h = rd16(req + 0x7AULL);
    } else {
        return;
    }
    if (!og_dims_open(w, h)) {
        return;
    }
    uint32_t idx = rd32(req + 0xB8ULL);
    if (idx > 8u) {
        return;
    }
    uint64_t factor = (uint64_t)rd32(FW_OG_TENC_FACTOR_TBL1_VA + 4ULL * (uint64_t)idx);
    uint64_t bytes  = ((factor * (uint64_t)w * (uint64_t)h) / 80ULL + 511ULL) & ~511ULL;
    if (bytes > FW_OG_RING_SLOT_BYTES) {
        wr32(req + 0xB8ULL, FW_OG_HIGH_INDEX_6K);
        volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
        if (st->magic == Z52_NRAW_OG_MAGIC) {
            st->budget_caps++;
            st->hook_hits++;
        }
    }
}

/* ---- Hook 8: NRAW container header box fixer (2 BL callers -> 0x4107C468) ---- */
/*
 * Matches z63patch::g10_nraw_header:
 *   When w0 == 4, 0x4107C468 fills a 0x400-byte NRAW box at [x3+0x18] (size [x3+0x20]).
 *   Walks NRAW -> NRFM(12) -> NRFH -> NRMT tags:
 *     0x01100101 (coded rows: 3410 -> 4040 / 2276 -> 2692)
 *     0x0190000B (margins [L,R,T,B]: 4K [4,4,4,4] -> [4,4,2,2]; 6K already [6,6,4,4])
 *     0x02000001 (IFD tag 0x45 (x,y,w,h): 6K active rows 3402 -> 4032; 4K y 4 -> 2, active rows 2268 -> 2688)
 */
#define OG_FOURCC(a, b, c, d) \
    (((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | ((uint32_t)(c) << 8) | (uint32_t)(d))

static uint32_t og_ifd_type_size(uint32_t type) {
    if (type == 1u || type == 2u || type == 6u || type == 7u) return 1u;
    if (type == 3u || type == 8u) return 2u;
    if (type == 4u || type == 9u || type == 11u) return 4u;
    if (type == 5u || type == 10u || type == 12u) return 8u;
    return 0u;
}

static uint64_t og_find_ifd_45(uint64_t v, uint32_t n) {
    if (n < 3u || rd8(v) != 0u || rd8(v + 1ULL) != (uint8_t)'I' || rd8(v + 2ULL) != (uint8_t)'I') {
        return 0ULL;
    }
    uint64_t at  = v + 3ULL;
    uint64_t end = v + (uint64_t)n;
    uint64_t ifd = 0ULL;
    for (uint32_t step = 0u; step < 16u && at < end; step++) {
        if (end - at < 8ULL) {
            return 0ULL;
        }
        uint32_t tag   = rle16_u(at);
        uint32_t type  = rle16_u(at + 2ULL);
        uint32_t count = rle32_u(at + 4ULL);
        uint32_t sz    = og_ifd_type_size(type);
        if (sz == 0u || count > 0x400u || (uint64_t)count * (uint64_t)sz > end - at - 8ULL) {
            return 0ULL;
        }
        if (tag == 0x45u) {
            if (ifd != 0ULL || type != 3u || count != 4u) {
                return 0ULL;
            }
            ifd = at + 8ULL;
        }
        at += 8ULL + (uint64_t)count * (uint64_t)sz;
    }
    return (at == end) ? ifd : 0ULL;
}

static uint32_t og_nraw_header_fix(uint64_t buf, uint32_t kind) {
    if (!dram_ptr_ok(buf, 0x400ULL)) {
        return 0u;
    }
    /* The box spans the header plus the JPEG XS payload. Only the first
     * 1024 bytes are in this buffer, irrespective of the declared size. */
    uint32_t total = rbe32(buf);
    if (total < 0x400u || total > FW_OG_RING_SLOT_BYTES ||
        rbe32(buf + 4ULL) != OG_FOURCC('N', 'R', 'A', 'W')) {
        return 0u;
    }
    if (rbe32(buf + 8ULL) != 12u || rbe32(buf + 12ULL) != OG_FOURCC('N', 'R', 'F', 'M')) {
        return 0u;
    }
    uint32_t fh = rbe32(buf + 0x14ULL);
    if (rbe32(buf + 0x18ULL) != OG_FOURCC('N', 'R', 'F', 'H') || fh < 8u || fh > 0x400u - 0x14u) {
        return 0u;
    }

    uint64_t at    = buf + 0x1CULL;
    uint64_t end   = buf + 0x14ULL + (uint64_t)fh;
    uint64_t rows  = 0ULL;
    uint64_t ratio = 0ULL;
    uint64_t ifd   = 0ULL;
    uint32_t seen  = 0u;

    for (uint32_t step = 0u; step < 24u && at < end; step++) {
        if (end - at < 8ULL) {
            return 0u;
        }
        uint32_t sz = rbe32(at);
        if (sz < 8u || (uint64_t)sz > end - at) {
            return 0u;
        }
        if (rbe32(at + 4ULL) == OG_FOURCC('N', 'R', 'M', 'T')) {
            if (sz < 12u) {
                return 0u;
            }
            uint32_t tag = rbe32(at + 8ULL);
            uint32_t n   = sz - 12u;
            uint64_t v   = at + 12ULL;
            if (tag == 0x01100101u) {
                if ((seen & 1u) || n != 5u) return 0u;
                seen |= 1u;
                rows = v;
            } else if (tag == 0x0190000Bu) {
                if ((seen & 2u) || n != 5u) return 0u;
                seen |= 2u;
                ratio = v;
            } else if (tag == 0x02000001u) {
                if (seen & 4u) return 0u;
                seen |= 4u;
                ifd = og_find_ifd_45(v, n);
                if (ifd == 0ULL) return 0u;
            }
        }
        at += (uint64_t)sz;
    }
    if (at != end || seen != 7u) {
        return 0u;
    }

    uint32_t h = ((uint32_t)rd8(rows + 3ULL) << 8) | (uint32_t)rd8(rows + 4ULL);
    uint32_t a = (uint32_t)rd8(ratio + 1ULL);
    uint32_t ok = (rd8(rows) == 0u && rd8(rows + 1ULL) == 0u && rd8(rows + 2ULL) == 0u &&
                   rd8(ratio) == 0u && rd8(ratio + 2ULL) == a &&
                   rd8(ratio + 3ULL) == 4u && rd8(ratio + 4ULL) == 4u &&
                   rle16_u(ifd + 2ULL) == 4u) ? 1u : 0u;
    if (kind == 6u) {
        ok &= (h == 3410u && a == 6u &&
               rle16_u(ifd) == 6u && rle16_u(ifd + 4ULL) == 6048u && rle16_u(ifd + 6ULL) == 3402u) ? 1u : 0u;
    } else if (kind == 4u) {
        ok &= (h == 2276u && a == 4u &&
               rle16_u(ifd) == 4u && rle16_u(ifd + 4ULL) == 4032u && rle16_u(ifd + 6ULL) == 2268u) ? 1u : 0u;
    } else {
        ok = 0u;
    }
    if (!ok) {
        return 0u;
    }

    uint32_t open_coded  = (kind == 6u) ? 4040u : 2692u;
    uint32_t open_active = (kind == 6u) ? 4032u : 2688u;
    wr8(rows + 3ULL, (uint8_t)(open_coded >> 8));
    wr8(rows + 4ULL, (uint8_t)(open_coded & 0xFFu));
    if (kind == 4u) {
        wr8(ratio + 3ULL, 2u);
        wr8(ratio + 4ULL, 2u);
        wle16_u(ifd + 2ULL, 2u);
    }
    wle16_u(ifd + 6ULL, open_active);
    return kind;
}

void z52_og_nraw_header_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_nraw_hdr_mode[cpu] = (uint32_t)regs[0];
    st->saved_nraw_hdr_out[cpu]  = regs[3];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_nraw_header_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint32_t mode = st->saved_nraw_hdr_mode[cpu];
    uint64_t out  = st->saved_nraw_hdr_out[cpu];
    st->saved_nraw_hdr_mode[cpu] = 0u;
    st->saved_nraw_hdr_out[cpu]  = 0ULL;

    uint32_t kind = og_active_32_kind(st);
    if (kind == 0u || mode != 4u || !dram_ptr_ok(out, 0x28ULL)) {
        return;
    }
    uint64_t buf = rd64(out + 0x18ULL);
    uint32_t sz  = rd32(out + 0x20ULL);
    if (sz == 0x400u && og_nraw_header_fix(buf, kind) != 0u) {
        st->hdr_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 9: N-RAW high/normal rate-row copies ---- */
static uint64_t scale_rate_bps(
    uint64_t stock_bps,
    uint32_t stock_w, uint32_t stock_h,
    uint32_t new_w, uint32_t new_h,
    uint32_t stock_factor, uint32_t tenc_factor) {
    if (stock_bps == 0ULL) {
        return 0ULL;
    }
    uint64_t stock_px = (uint64_t)stock_w * (uint64_t)stock_h;
    uint64_t new_px   = (uint64_t)new_w * (uint64_t)new_h;
    if (stock_px == 0ULL) {
        return stock_bps;
    }
    uint64_t kbps = stock_bps / 1000ULL;
    uint64_t denom = stock_px * stock_factor;
    uint64_t scaled_kbps = (kbps * new_px * (uint64_t)tenc_factor + (denom >> 1u)) / denom;
    return scaled_kbps * 1000ULL;
}

void z52_nraw_rate_row_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_rate_row_ptr[cpu] = 0ULL;
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) ||
        !dram_ptr_ok(regs[0], 16u)) return;
    /* The native indexer selects High (0) or Normal (1) at request +12. */
    uint32_t normal = rd32(regs[0] + 12u);
    if (normal > 1u) return;
    st->rate_normal[cpu] = (uint8_t)normal;
    st->saved_rate_row_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_nraw_rate_row_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t row_va = st->saved_rate_row_ptr[cpu];
    st->saved_rate_row_ptr[cpu] = 0ULL;
    if (!dram_ptr_ok(row_va, sizeof(z52_nraw_rate_row_t)) || (row_va & 7u) ||
        !og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return;

    volatile z52_nraw_rate_row_t *row = (volatile z52_nraw_rate_row_t *)(uintptr_t)row_va;
    uint32_t fmt = og_effective_format(st);
    uint16_t w, h;
    format_to_coded_dims(fmt, &w, &h);
    uint16_t stock_h = w == 6060u ? 3410u : 2276u;
    if (row->flags != 1u || row->width != w || row->height != stock_h ||
        !row->bits_per_second) return;
    /* Only Normal uses the adjustable factor. High is capped for 6K OG. */
    uint32_t normal = st->rate_normal[cpu];
    uint32_t stock = normal ? 15u : 30u;
    uint32_t fac = normal ? st->applied_tenc_factor :
                   (fmt == Z52_NRAW_FMT_6K_3_2_OG ? 25u : 30u);
    if (h == stock_h && fac == stock) return;
    row->height = h;
    row->bits_per_second = scale_rate_bps(row->bits_per_second, w, stock_h, w, h, stock, fac);
    st->hook_hits++;
}

/* ---- Hook 10-12: Geometry leaves (0x4103E994, 0x4103E934, 0x4103E8C0) ---- */
/*
 * Disassembly-verified Z5 II C1.20 FX N-RAW leaf predicate:
 *   [in + 0x00] == 0, [in + 0x14] == 1, [in + 0x24] in 3..4, [in + 0x04] == 2 (FX movie area!)
 */
static inline uint32_t og_z52_leaf_nraw_fx(uint64_t in_va, uint32_t fmt) {
    if (!dram_ptr_ok(in_va, 0x28ULL)) {
        return 0u;
    }
    uint32_t size = fmt == Z52_NRAW_FMT_4K_3_2_OG ? 4u : 6u;
    return (rd8(in_va) == 0u && rd32(in_va + 0x20u) == size &&
            rd32(in_va + 0x14ULL) == 1u &&
            (rd32(in_va + 0x24ULL) - 3u) <= 1u &&
            rd32(in_va + 0x04ULL) == 2u) ? 1u : 0u;
}

void z52_og_active_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_active_in[cpu]       = regs[0];
    st->saved_active_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_active_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_active_in[cpu];
    uint64_t out_va = st->saved_active_geom_ptr[cpu];
    st->saved_active_in[cpu]       = 0ULL;
    st->saved_active_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4032u && cur_h == 2268u) {
        uint32_t new_w = 4032u, new_h = 2268u;
        format_to_dims(fmt, &new_w, &new_h);
        wr16(out_va, (uint16_t)new_w);
        wr16(out_va + 2ULL, (uint16_t)new_h);
        st->hook_hits++;
    } else if (cur_w == 3466u && cur_h == 2268u) {
        if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            wr16(out_va + 2ULL, 2688u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_16_9) {
            wr16(out_va, 5200u);
            wr16(out_va + 2ULL, 3402u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            wr16(out_va, 5200u);
            wr16(out_va + 2ULL, 4032u);
            st->hook_hits++;
        }
    } else if (cur_w == 6048u && cur_h == 3402u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        wr16(out_va + 2ULL, 4032u);
        st->hook_hits++;
    }
}

void z52_og_coded_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_coded_in[cpu]       = regs[0];
    st->saved_coded_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_coded_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_coded_in[cpu];
    uint64_t out_va = st->saved_coded_geom_ptr[cpu];
    st->saved_coded_in[cpu]       = 0ULL;
    st->saved_coded_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4040u && cur_h == 2276u) {
        uint16_t new_w = 4040u, new_h = 2276u;
        format_to_coded_dims(fmt, &new_w, &new_h);
        wr16(out_va, new_w);
        wr16(out_va + 2ULL, new_h);
        st->hook_hits++;
    } else if (cur_w == 6060u && cur_h == 3410u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        wr16(out_va + 2ULL, 4040u);
        st->hook_hits++;
    }
}

void z52_og_reduced_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_reduced_in[cpu]       = regs[0];
    st->saved_reduced_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_reduced_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_reduced_in[cpu];
    uint64_t out_va = st->saved_reduced_geom_ptr[cpu];
    st->saved_reduced_in[cpu]       = 0ULL;
    st->saved_reduced_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    /* Guarantee sensor readout >= active geometry so (sensor - active) >> 1 never underflows */
    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4040u && cur_h == 2288u) {
        if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            wr16(out_va, 4040u);
            wr16(out_va + 2ULL, 2692u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_16_9) {
            wr16(out_va, 6064u);
            wr16(out_va + 2ULL, 3432u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            wr16(out_va, 6064u);
            wr16(out_va + 2ULL, 4040u);
            st->hook_hits++;
        }
    } else if (cur_w == 6064u && cur_h == 3432u &&
               (fmt == Z52_NRAW_FMT_4K_3_2_OG || fmt == Z52_NRAW_FMT_6K_3_2_OG)) {
        wr16(out_va + 2ULL, 4040u);
        st->hook_hits++;
    }
}

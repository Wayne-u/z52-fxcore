#ifndef Z52_STILL_H
#define Z52_STILL_H

#include <stdint.h>
#include "fw_api.h"

/*
 * Layer 2: Reusable Nikon Z5 II (C1.20) Still / HSFC+ HE-Strip / IMB Pool /
 * NEF Descriptor Helpers.
 *
 * Constraints:
 *   - Pure read-only (.data = 0 B, .bss = 0 B, zero .data.rel.ro, zero libc/libm).
 *   - Zero hardcoded target addresses (all VAs/offsets from Layer 1 fw_api.h / z52_still_addrs.h).
 *   - NEVER linked into the resident flash-once Loader; linked only by features that use it.
 */

#define Z52_STILL_TENC_K_HE           30u         /* 0x0A02AF5310[2]: 3.0 bpp HE CBR factor */
#define Z52_STILL_REQ_ALT_0A          0x0Au       /* Alternate req type (ceil-512, embedded buf) */
#define Z52_STILL_RAW_COMP_HE         3u          /* Y+0x58 + 0x00: HE/HE* compression tag */
#define Z52_STILL_BIT_CODE_12         3u          /* 12-bit RAW bit_code */
#define Z52_STILL_BIT_CODE_14         5u          /* 14-bit RAW bit_code */

#define Z52_STILL_FILE_KIND_JPEG      0u
#define Z52_STILL_FILE_KIND_RAW       2u
#define Z52_STILL_FILE_ID_INVALID     0xFFFFFFFFu

#define Z52_STILL_Q_WORDS             40u         /* 0xA0 bytes (Q = M + 0x26C) */

/* Portable struct-field offsets derived from Layer 1 still ABI (R1-R4) */
#define Z52_E_OFF_ALLOC_INFO          0x08u       /* ptr -> { u64 raw_base; u32 raw_cap; } */
#define Z52_E_ALLOC_OFF_BASE          0x00u
#define Z52_E_ALLOC_OFF_CAP           0x08u
#define Z52_E_OFF_COMP                (FW_E_OFF_HDR + 0x00u)
#define Z52_E_OFF_BIT_CODE            (FW_E_OFF_HDR + 0x04u)

#define Z52_Y_OFF_DONE_FULL           FW_Y_OFF_DONE_FULL_JPG          /* +0x18: Y+0x38 */
#define Z52_Y_OFF_DONE_640            FW_Y_OFF_DONE_PREV_640          /* +0x1B: Y+0xA0 */
#define Z52_Y_OFF_DONE_1620           (FW_Y_OFF_DONE_PREV_640 + 1u)   /* +0x1C: Y+0xC0 */
#define Z52_Y_OFF_DONE_160            FW_Y_OFF_DONE_PREV_1620         /* +0x1D: Y+0xE0 */
#define Z52_Y_JPG_DESC_OFF_PTR        0x08u
#define Z52_Y_JPG_DESC_OFF_LEN        0x10u

#define Z52_M_OFF_OLD_PRECAP          0x150u      /* u8: 1=precap ring frame, 0=live/post frame */

#define Z52_ENTRY_OFF_FILE_ID         FW_FILE_ENTRY_PAYLOAD_OFF        /* +0x48 */
#define Z52_ENTRY_OFF_META_M          (FW_FILE_ENTRY_PAYLOAD_OFF + 8u) /* +0x50 */

typedef struct z52_he_strip_view {
    uint64_t raw_base;     /* [[E+0x08] + 0x00] allocator base VA */
    uint64_t aligned_ptr;  /* E+0x40: 512B-aligned HE bitstream VA */
    uint32_t raw_cap;      /* [[E+0x08] + 0x08] allocation capacity (bytes) */
    uint32_t usable_cap;   /* raw_cap - (aligned_ptr - raw_base) */
    uint32_t tenc_len;     /* Validated CBR length L_tenc(E) */
    uint32_t comp;         /* E+0x30 (3 = HE) */
    uint32_t bit_code;     /* E+0x34 (3 = 12-bit, 5 = 14-bit) */
    uint16_t width;        /* E+0x38 */
    uint16_t height;       /* E+0x3A */
} z52_he_strip_view_t;

typedef struct z52_still_pool_status {
    uint32_t free_3f;      /* PID 0x3F free FX HE strip slots */
    uint32_t free_3e;      /* PID 0x3E free Normal mode=3 Y stream slots (2 units) */
    uint32_t free_29;      /* PID 0x29 free raw work slots */
    uint32_t free_35;      /* PID 0x35 free Type-0 512 KiB G1 file slots */
} z52_still_pool_status_t;

typedef struct z52_still_id_summary {
    uint32_t group_count;
    uint32_t total_members;
    uint32_t raw_id;       /* First valid RAW (kind==2) ID or Z52_STILL_FILE_ID_INVALID */
    uint32_t backup_raw_id; /* Second SD slot can reserve another NEF in G1 */
    uint32_t jpg_id;       /* First valid JPEG (kind==0) ID or Z52_STILL_FILE_ID_INVALID */
    uint32_t raw_count;
    uint32_t jpg_count;
} z52_still_id_summary_t;

/* Exact stock 0x40E550DC CBR target length; returns 0 on zero input, bad req_type, or u32 overflow. */
uint32_t z52_still_compute_tenc_len(uint16_t w, uint16_t h, uint32_t k, uint32_t req_type);

/* Validate HE strip object E for req_type==0x0C; returns 1 on valid strip, 0 on any violation. */
int z52_still_validate_he_strip(const void *e_obj, uint32_t req_type, z52_he_strip_view_t *out);

/* Read stock normal quality preference (0x06000502: 0=RAW+JPG, 1=RAW, 3=JPG). */
uint32_t z52_still_read_normal_quality_pref(void);

/* Read verified runtime still globals (mockable under Z52_STILL_HOST_TEST). */
uint32_t z52_still_read_movie_rec_state(void);
uint32_t z52_still_read_precap_depth(void);

/* Check live camera state for HSFC+ C15/C30 FX 3:2 SDR eligibility (matches capture admission). */
int z52_still_is_hsfc_c15_c30_eligible(void);

/* Safe NULL-guarded wrapper around fw_he_strip_free (0x41026488 crashes on NULL). */
uint32_t z52_still_free_he_strip(void *e_obj);

/* Query PID 0x3F / 0x3E / 0x29 / 0x35 free headroom without double-counting precap ring. */
void z52_still_query_pools(z52_still_pool_status_t *out);

/* Build 32-byte Y+0x58-compatible HE descriptor matching R4 GoodD/GoodE. */
int z52_still_build_raw_desc(uint32_t desc[8], const z52_he_strip_view_t *view, uint32_t bit_code);

/* Fix cat=3/mode=3 metadata defects: M+0x2AC = 2 and fw_calc_crop_area(q_mode0, M+0x270). */
int z52_still_fix_cat3_metadata(void *m_ptr, const void *q_ptr);

/* Reentrant per-entry redirection of entry[0..6] with zero mutation of shared Y. */
int z52_still_redirect_nef_entry(void *entry_ptr, void *y_ptr, const uint32_t raw_desc[8]);

/* Copy Q (0xA0 B) word-by-word with Q+0x28 overridden to new_mode (no libc memcpy). */
void z52_still_copy_q_override_mode(uint32_t dst_q[Z52_STILL_Q_WORDS], const void *src_q, uint32_t new_mode);

/* Parse reserved file ID structure at R+0x14 / R+0x38. */
void z52_still_parse_id_group(const void *id_buf, z52_still_id_summary_t *out);

#ifdef Z52_STILL_HOST_TEST
/* Host test hooks for global RAM reads without fixed-address mmap. */
extern uint32_t z52_still_host_movie_rec_state(void);
extern uint32_t z52_still_host_precap_depth(void);
#endif

#endif /* Z52_STILL_H */

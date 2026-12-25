#ifndef Z52_PNG_SERVICE_H
#define Z52_PNG_SERVICE_H

#include <stddef.h>
#include <stdint.h>
#include "z52_hud_addrs.h"
#include "z52_ram.h"

/*
 * Layer 2: Common Slot 43 (fw_png_asset_get) LiveView HUD PNG Icon Override Service.
 *
 * Constraints:
 *   - Pure read-only (.data = 0 B, .bss = 0 B, zero .data.rel.ro, zero libc/libm).
 *   - Zero feature-specific knowledge or cross-feature dependencies: driven strictly by
 *     the build-generated descriptor table in gen/z52_png_overrides_gen.h.
 *   - Per-invocation before/after pairing via trampoline regs stack token with immediate
 *     reference cleanup; unpaired or overflowing calls cleanly pass through stock.
 *   - NEVER linked into the resident flash-once Loader.
 */

#define Z52_PNG_SERVICE_MAGIC      0x5A35504Eu  /* "Z5PN" */
#define Z52_PNG_SERVICE_VERSION    1u
#define Z52_PNG_MAX_ACTIVE_CALLS   8u

#define Z52_PNG_ICON_NONE          0xFFFFFFFFu

#define Z52_PNG_VARIANT_SOLID      0u
#define Z52_PNG_VARIANT_OUTLINE    1u

#define Z52_PNG_MATCH_EXACT_PAIR   0u
#define Z52_PNG_MATCH_U16_TABLES   1u

#ifndef Z52_PNG_TBL_PTR
#define Z52_PNG_TBL_PTR(va)        ((const uint16_t *)(uintptr_t)(va))
#endif

typedef struct z52_png_select_req {
    int32_t  icon_id;   /* Matched stock PNG icon ID */
    uint32_t variant;   /* Z52_PNG_VARIANT_SOLID (0) or Z52_PNG_VARIANT_OUTLINE (1) */
    uint32_t group_id;  /* Build-assigned descriptor index */
} z52_png_select_req_t;

typedef struct z52_png_select_res {
    const uint8_t *png_data;     /* Replacement PNG bytes (NULL => keep stock) */
    uint32_t       png_size;     /* Byte length of png_data */
    uint16_t       flags;        /* Descriptor flags (pre-init FW_PNG_ASSET_FLAGS_GRAY8; set 0 for RGBA) */
    uint8_t        replace;      /* 1 => write out_va fields, 0 => keep stock asset */
    uint8_t        bypass_cache; /* 1 => set *idx_va = -1 to bypass decoded-PNG cache */
} z52_png_select_res_t;

typedef void (*z52_png_select_fn_t)(
    const z52_png_select_req_t *req,
    z52_png_select_res_t       *res
);

typedef struct z52_png_override_desc {
    uint32_t            group_id;
    uint32_t            match_kind;
    uint32_t            solid_id;
    uint32_t            outline_id;
    const uint16_t     *solid_tbl;
    const uint16_t     *outline_tbl;
    uint32_t            solid_count;
    uint32_t            outline_count;
    z52_png_select_fn_t select_fn;
} z52_png_override_desc_t;

typedef struct z52_png_call_slot {
    uint32_t in_use;      /* +0x00: atomic 0=free, 1=transitioning, 2=ready */
    int32_t  icon_id;     /* +0x04: captured *idx_ptr */
    uint32_t desc_idx;    /* +0x08: matched index into k_z52_png_overrides */
    uint32_t variant;     /* +0x0C: Z52_PNG_VARIANT_SOLID / OUTLINE */
    uint64_t call_token;  /* +0x10: (uint64_t)(uintptr_t)regs for invocation pairing */
    uint64_t idx_va;      /* +0x18: captured regs[0] (int32_t *idx_ptr) */
    uint64_t out_va;      /* +0x20: captured regs[1] (z52_png_asset_t *out) */
} z52_png_call_slot_t;

_Static_assert(sizeof(z52_png_call_slot_t) == 40u, "z52_png_call_slot_t must be 40 bytes");

typedef struct z52_png_service_state {
    uint32_t            magic;          /* +0x00: Z52_PNG_SERVICE_MAGIC */
    uint32_t            version;        /* +0x04: Z52_PNG_SERVICE_VERSION */
    uint32_t            before_calls;   /* +0x08: total before entries */
    uint32_t            after_calls;    /* +0x0C: total after entries */
    uint32_t            matched_calls;  /* +0x10: before calls matching a registered group */
    uint32_t            paired_after;   /* +0x14: after calls successfully paired with before */
    uint32_t            replaced_calls; /* +0x18: paired calls that wrote a custom PNG */
    uint32_t            passthru_after; /* +0x1C: after calls with no active match (passthrough) */
    uint32_t            overflow_skips; /* +0x20: matched calls dropped due to full slot table */
    uint32_t            invalid_before; /* +0x24: before calls with NULL regs/idx_ptr/out_ptr */
    uint32_t            active_count;   /* +0x28: currently active paired captures */
    uint32_t            max_depth_seen; /* +0x2C: high-water mark of simultaneous active calls */
    uint32_t            _reserved[4];   /* +0x30..+0x3F: pad header to 64 bytes */
    z52_png_call_slot_t slots[Z52_PNG_MAX_ACTIVE_CALLS]; /* +0x40..+0x17F (320 B) */
} z52_png_service_state_t;

_Static_assert(offsetof(z52_png_service_state_t, slots) == 0x40u, "slots offset must be 0x40");
_Static_assert(sizeof(z52_png_service_state_t) == 384u, "z52_png_service_state_t must be 384 bytes");

#ifdef Z52_RAM_PNG_SERVICE_SIZE
_Static_assert(sizeof(z52_png_service_state_t) <= Z52_RAM_PNG_SERVICE_SIZE,
               "z52_png_service_state_t exceeds allocated RAM slot");
#endif

#ifdef Z52_RAM_PNG_SERVICE_VA
static inline volatile z52_png_service_state_t *z52_png_service_state(void) {
    return (volatile z52_png_service_state_t *)(uintptr_t)Z52_RAM_PNG_SERVICE_VA;
}
#endif

#if defined(FW_PNG_ASSET_COUNT_VA) && defined(FW_PNG_ASSET_TABLE_PTR_VA)
/* Look up a stock ROM PNG asset directly from Nikon's registered descriptor table (zero ROM copy). */
static inline int z52_png_lookup_stock_asset(
    uint32_t icon_id,
    const uint8_t **out_data,
    uint32_t *out_size,
    uint16_t *out_flags) {
    if (!out_data || !out_size || !out_flags) {
        return 0;
    }
    uint32_t count = *(const volatile uint32_t *)(uintptr_t)FW_PNG_ASSET_COUNT_VA;
    uint64_t tbl   = *(const volatile uint64_t *)(uintptr_t)FW_PNG_ASSET_TABLE_PTR_VA;
    if (tbl == 0ULL || icon_id >= count) {
        return 0;
    }
    uint64_t ent   = tbl + (uint64_t)icon_id * 24ULL;
    uint16_t flags = *(const volatile uint16_t *)(uintptr_t)(ent + 0x00u);
    uint32_t size  = *(const volatile uint32_t *)(uintptr_t)(ent + 0x04u);
    uint64_t ptr   = *(const volatile uint64_t *)(uintptr_t)(ent + 0x10u);
    if (ptr == 0ULL || size == 0u) {
        return 0;
    }
    *out_data  = (const uint8_t *)(uintptr_t)ptr;
    *out_size  = size;
    *out_flags = flags;
    return 1;
}
#endif

/* Unified Slot 43 (fw_png_asset_get) before/after hook entry points */
void z52_png_service_before(uint64_t *regs);
void z52_png_service_after(uint64_t *regs);

#endif /* Z52_PNG_SERVICE_H */

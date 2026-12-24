#ifndef Z52_VIEW_STACK_H
#define Z52_VIEW_STACK_H

#include <stddef.h>
#include <stdint.h>

/*
 * Enhanced 8-Layer ViewStack, Lifecycle & Unified Event Routing Foundation (v3 Batch 6a).
 *
 * Pure read-only code module (ZERO writable .data/.bss, ZERO heap, ZERO libc).
 * Embedded inside the 16 KiB Layer-2 UI shared session RAM (Z52_UI_SHARED_RAM_VA),
 * which is zeroed automatically on cold boot and warm resume.
 *
 * Hard invariants (Section 6.2 & 6.3):
 *   - Fixed 8-layer stack (Z52_VIEW_STACK_MAX_DEPTH = 8), each frame <= 32 B (<= 256 B total).
 *   - Native menu entry and in-place confirmation/editing NEVER consume a stack layer.
 *   - Frames store ONLY lightweight IDs, cursor/scroll, page_gen, flags, and RO descriptor VA
 *     (never file lists, strings, or native window pointers).
 *   - Callbacks return deferred actions; stack mutations execute once after callback return,
 *     and recursive stack mutations from inside callbacks are rejected.
 *   - Every event is filtered by domain, feature_id, session_gen, page_gen, mount_gen,
 *     and valid row bounds; stale or warm-resume/card-swap events are dropped with 0 commits.
 */

#define Z52_VIEW_STACK_MAGIC          0x5A355653u  /* "Z5VS" */
#define Z52_VIEW_STACK_MAX_DEPTH      8u
#define Z52_VIEW_DOMAIN_NONE          0xFFu

/* Verified C1.20 native menu input event codes (Batch 1 V3_BATCH1_FREEZE.md Section 2.3) */
#ifndef Z52_FW_EVT_MENU
#define Z52_FW_EVT_MENU               0x2AAu
#endif
#ifndef Z52_FW_EVT_BACK
#define Z52_FW_EVT_BACK               0x2ABu
#endif
#ifndef Z52_FW_EVT_UP
#define Z52_FW_EVT_UP                 0x2AFu
#endif
#ifndef Z52_FW_EVT_DOWN
#define Z52_FW_EVT_DOWN               0x2B0u
#endif
#ifndef Z52_FW_EVT_LEFT
#define Z52_FW_EVT_LEFT               0x2B1u
#endif
#ifndef Z52_FW_EVT_RIGHT
#define Z52_FW_EVT_RIGHT              0x2B2u
#endif
#ifndef Z52_FW_EVT_OK
#define Z52_FW_EVT_OK                 0x2B7u
#endif
#ifndef Z52_FW_EVT_MAIN_DIAL_L
#define Z52_FW_EVT_MAIN_DIAL_L        0x2C9u
#endif
#ifndef Z52_FW_EVT_MAIN_DIAL_R
#define Z52_FW_EVT_MAIN_DIAL_R        0x2CAu
#endif
#ifndef Z52_FW_EVT_SUB_DIAL_L
#define Z52_FW_EVT_SUB_DIAL_L         0x2CBu
#endif
#ifndef Z52_FW_EVT_SUB_DIAL_R
#define Z52_FW_EVT_SUB_DIAL_R         0x2CCu
#endif
#ifndef Z52_FW_EVT_TOUCH_OK
#define Z52_FW_EVT_TOUCH_OK           0x2DAu
#endif
#ifndef Z52_FW_EVT_HALF_PRESS_EXIT
#define Z52_FW_EVT_HALF_PRESS_EXIT    0x2F8u
#endif
#ifndef Z52_FW_EVT_TOUCH_DOWN
#define Z52_FW_EVT_TOUCH_DOWN         0x330u
#endif

/* Normalized UI action kinds */
#define Z52_UI_ACT_NONE               0u
#define Z52_UI_ACT_MOVE_UP            1u
#define Z52_UI_ACT_MOVE_DOWN          2u
#define Z52_UI_ACT_MOVE_LEFT          3u
#define Z52_UI_ACT_MOVE_RIGHT         4u
#define Z52_UI_ACT_CONFIRM            5u  /* Physical OK 0x2B7 or Touch OK 0x2DA */
#define Z52_UI_ACT_BACK               6u  /* Back 0x2AB / Left */
#define Z52_UI_ACT_ADJUST             7u  /* Main/Sub dial with signed step delta */
#define Z52_UI_ACT_TOUCH_HIT          8u  /* Touch row hit carrying hit_item_id & row */
#define Z52_UI_ACT_EXIT               9u  /* Menu 0x2AA / Half-press shutter 0x2F8 */

/* Input source tags */
#define Z52_UI_SRC_KEY                0u
#define Z52_UI_SRC_TOUCH              1u
#define Z52_UI_SRC_DIAL_MAIN          2u
#define Z52_UI_SRC_DIAL_SUB           3u

/* Frame status flags */
#define Z52_VIEW_FRAME_F_EMPTY        (1u << 0)  /* List has 0 items; selection disabled */
#define Z52_VIEW_FRAME_F_CARD_BOUND   (1u << 1)  /* Invalidated immediately on card swap */
#define Z52_VIEW_FRAME_F_PAUSED       (1u << 2)  /* Beneath another pushed page */

/* Page descriptor flags */
#define Z52_VIEW_PAGE_F_CARD_BOUND    (1u << 0)
#define Z52_VIEW_PAGE_F_IMMEDIATE     (1u << 1)

/* Dirty / refresh flags (merged per dispatch cycle) */
#define Z52_VIEW_DIRTY_NONE           0u
#define Z52_VIEW_DIRTY_ROW            (1u << 0)
#define Z52_VIEW_DIRTY_FULL           (1u << 1)
#define Z52_VIEW_DIRTY_TITLE          (1u << 2)
#define Z52_VIEW_DIRTY_STATUS         (1u << 3)
#define Z52_VIEW_DIRTY_LANGUAGE       (1u << 4)

/* In-place edit / confirmation modes (occupy 0 stack layers) */
#define Z52_VIEW_EDIT_NONE            0u
#define Z52_VIEW_EDIT_NUMBER          1u
#define Z52_VIEW_EDIT_CONFIRM         2u

/* Reset reasons */
#define Z52_VIEW_RESET_NORMAL         0u  /* Unwind top->bottom calling each on_exit once */
#define Z52_VIEW_RESET_WARM_RESUME    1u  /* Invalidate stale session without invoking callbacks */
#define Z52_VIEW_RESET_CARD_SWAP      2u  /* Invalidate stale card-bound session immediately */

/* Stack API status / error codes */
#define Z52_VIEW_OK                   0
#define Z52_VIEW_ERR_ARG              (-1)
#define Z52_VIEW_ERR_STACK_FULL       (-2)
#define Z52_VIEW_ERR_STACK_EMPTY      (-3)
#define Z52_VIEW_ERR_RECURSIVE        (-4)
#define Z52_VIEW_ERR_COMMIT_FAILED    (-5)

/* Dispatch outcomes */
#define Z52_VIEW_EVT_PASSTHROUGH      0
#define Z52_VIEW_EVT_CONSUMED         1
#define Z52_VIEW_EVT_DROPPED_STALE    2
#define Z52_VIEW_EVT_COMMIT_FAILED    3

/* Deferred action kinds returned by page on_event() */
#define Z52_VIEW_RES_DEFAULT          0u  /* Run framework default navigation (up/down/back) */
#define Z52_VIEW_RES_CONSUMED         1u  /* Consumed; refresh dirty_mask only */
#define Z52_VIEW_RES_PASSTHROUGH      2u  /* Let native firmware handle event */
#define Z52_VIEW_RES_PUSH             3u  /* Push next_page */
#define Z52_VIEW_RES_POP              4u  /* Pop current page */
#define Z52_VIEW_RES_REPLACE          5u  /* Replace current page (same depth) */
#define Z52_VIEW_RES_COMMIT           6u  /* Single commit call via on_commit() */
#define Z52_VIEW_RES_BEGIN_EDIT       7u  /* Enter in-place numeric edit */
#define Z52_VIEW_RES_BEGIN_CONFIRM    8u  /* Enter in-place destructive/overwrite confirm */
#define Z52_VIEW_RES_RESET            9u  /* Normal stack unwind exit */

/* Commit kinds passed to page on_commit() */
#define Z52_VIEW_COMMIT_DIRECT        0u  /* Choice/Toggle/Action immediate commit */
#define Z52_VIEW_COMMIT_EDIT          1u  /* Confirmed in-place number edit */
#define Z52_VIEW_COMMIT_CONFIRM       2u  /* Confirmed in-place overwrite/delete */

struct z52_view_page_desc;

typedef struct z52_view_frame {
    uint16_t feature_id;       /* +0x00: owning feature ID */
    uint16_t page_id;          /* +0x02: owning page ID */
    uint32_t selected_item_id; /* +0x04: stable item ID for pop position restore */
    uint16_t row;              /* +0x08: absolute selected row */
    uint16_t scroll_top;       /* +0x0A: viewport scroll top row */
    uint16_t item_count;       /* +0x0C: valid row count */
    uint16_t flags;            /* +0x0E: Z52_VIEW_FRAME_F_* */
    uint32_t page_gen;         /* +0x10: monotonic page instance generation */
    uint32_t param;            /* +0x14: lightweight caller parameter */
    uint64_t desc_va;          /* +0x18: pointer to const z52_view_page_desc_t */
} z52_view_frame_t;

_Static_assert(sizeof(z52_view_frame_t) <= 32u, "z52_view_frame_t must be <= 32 B");
_Static_assert(sizeof(z52_view_frame_t) * Z52_VIEW_STACK_MAX_DEPTH <= 256u,
               "8-layer ViewStack frames must be <= 256 B total");

typedef struct z52_view_edit_state {
    uint8_t  mode;             /* Z52_VIEW_EDIT_* */
    uint8_t  dirty;            /* 1 if staged_val != orig_val */
    uint16_t target_row;       /* row targeted by edit/confirm */
    uint32_t target_item_id;   /* stable item ID re-verified on confirm */
    int32_t  orig_val;         /* value before edit */
    int32_t  staged_val;       /* current staged edit value */
    int32_t  min_val;          /* lower bound */
    int32_t  max_val;          /* upper bound */
    int32_t  step;             /* step size (> 0) */
    uint32_t target_slot;      /* target resource/slot re-verified on confirm */
    uint32_t page_gen;         /* page_gen when edit/confirm started */
    uint32_t mount_gen;        /* mount_gen snapshot when edit/confirm started */
} z52_view_edit_state_t;

typedef struct z52_ui_action {
    uint8_t  kind;             /* Z52_UI_ACT_* */
    uint8_t  source;           /* Z52_UI_SRC_* */
    uint8_t  domain;           /* active native menu domain */
    uint8_t  has_row;          /* 1 if row/hit_item_id is valid (touch/row-addressed) */
    int16_t  delta;            /* signed dial/adjust steps */
    uint16_t feature_id;       /* 0 = wildcard, else must match top frame */
    uint32_t session_gen;      /* must match stack->session_gen */
    uint32_t page_gen;         /* must match top->page_gen */
    uint32_t mount_gen;        /* 0 = wildcard, else must match bound_mount_gen */
    uint32_t row;              /* hit row when has_row != 0 */
    uint32_t hit_item_id;      /* hit item ID when source == TOUCH */
} z52_ui_action_t;

typedef struct z52_view_commit {
    uint8_t  kind;             /* Z52_VIEW_COMMIT_* */
    uint8_t  reserved[3];
    uint32_t row;
    uint32_t item_id;
    uint32_t target_slot;
    int32_t  value;
} z52_view_commit_t;

typedef struct z52_view_result {
    uint8_t  op;               /* Z52_VIEW_RES_* */
    uint8_t  reserved[3];
    uint32_t dirty_mask;       /* Z52_VIEW_DIRTY_* */
    const struct z52_view_page_desc *next_page; /* for PUSH / REPLACE */
    uint32_t param;            /* param for PUSH/REPLACE, or target_slot for CONFIRM/COMMIT */
    uint32_t item_id;          /* item_id for EDIT/CONFIRM/COMMIT */
    int32_t  value;            /* initial/commit value */
    int32_t  min_val;          /* for BEGIN_EDIT */
    int32_t  max_val;          /* for BEGIN_EDIT */
    int32_t  step;             /* for BEGIN_EDIT */
} z52_view_result_t;

typedef struct z52_view_page_desc {
    uint16_t feature_id;
    uint16_t page_id;
    uint16_t flags;            /* Z52_VIEW_PAGE_F_* */
    uint16_t viewport_rows;    /* visible rows (default 6 if 0) */
    void (*on_enter)(z52_view_frame_t *frame, void *ctx);
    void (*on_pause)(z52_view_frame_t *frame, void *ctx);
    void (*on_resume)(z52_view_frame_t *frame, void *ctx);
    void (*on_exit)(z52_view_frame_t *frame, void *ctx);
    uint32_t (*on_refresh)(const z52_view_frame_t *frame, uint32_t dirty_mask, void *ctx);
    z52_view_result_t (*on_event)(
        const z52_view_frame_t *frame, const z52_ui_action_t *act, void *ctx);
    int (*on_commit)(
        const z52_view_frame_t *frame, const z52_view_commit_t *commit, void *ctx);
    /* Optional: resolves stable selected_item_id after pop/resume.
     * Return 1 if item_id still exists (writing *out_row and *out_count),
     * or 0 if deleted (writing updated *out_count so framework clamps to nearest valid row). */
    int (*resolve_item_row)(
        const z52_view_frame_t *frame, uint32_t item_id,
        uint32_t *out_row, uint32_t *out_count, void *ctx);
} z52_view_page_desc_t;

typedef struct z52_view_stack {
    uint32_t magic;            /* +0x00: Z52_VIEW_STACK_MAGIC */
    uint8_t  depth;            /* +0x04: 0..8 */
    uint8_t  domain;           /* +0x05: active native menu domain */
    uint8_t  dispatch_lock;    /* +0x06: non-zero inside callback (blocks recursive stack ops) */
    uint8_t  last_status;      /* +0x07: last operation status code */
    uint32_t session_gen;      /* +0x08: monotonic session generation */
    uint32_t next_page_gen;    /* +0x0C: monotonic page generation allocator */
    uint32_t bound_mount_gen;  /* +0x10: optional locked card mount_gen (0 = unbound) */
    uint8_t  bound_drive;      /* +0x14: locked drive ('A'/'B'/'Q'/0) */
    uint8_t  language;         /* +0x15: active effective UI language */
    uint16_t pending_dirty;    /* +0x16: merged dirty bits pending refresh */
    uint32_t commit_count;     /* +0x18: total successful commits */
    uint32_t dropped_events;   /* +0x1C: total stale/mismatched events rejected */
    uint32_t stack_full_count; /* +0x20: total rejected pushes at depth == 8 */
    uint32_t recursive_blocks; /* +0x24: total blocked recursive stack mutations */
    z52_view_edit_state_t edit;                         /* +0x28 (40 B) */
    z52_view_frame_t frames[Z52_VIEW_STACK_MAX_DEPTH];  /* +0x50 (256 B) */
} z52_view_stack_t;

_Static_assert(sizeof(z52_view_stack_t) <= 384u, "z52_view_stack_t must stay compact (<= 384 B)");

/* ---- Core 6 ViewStack lifecycle APIs ---- */

void z52_view_stack_init(
    z52_view_stack_t *vs, uint8_t domain, char drive, uint32_t mount_gen, uint8_t language);
int z52_view_push(
    z52_view_stack_t *vs, const z52_view_page_desc_t *page, uint32_t param, void *ctx);
int z52_view_pop(z52_view_stack_t *vs, void *ctx);
int z52_view_replace(
    z52_view_stack_t *vs, const z52_view_page_desc_t *page, uint32_t param, void *ctx);
const z52_view_frame_t *z52_view_current(const z52_view_stack_t *vs);
uint32_t z52_view_refresh(z52_view_stack_t *vs, uint32_t dirty_mask, void *ctx);
void z52_view_reset(z52_view_stack_t *vs, uint32_t reason, void *ctx);

/* Language switch refreshes top page without clearing stack or altering settings */
uint32_t z52_view_on_language_change(z52_view_stack_t *vs, uint8_t new_language, void *ctx);

/* Update top frame selection metadata safely (e.g. from on_enter/on_resume) */
void z52_view_frame_set_list(
    z52_view_frame_t *frame, uint16_t item_count, uint16_t row, uint32_t selected_item_id, uint16_t scroll_top);

/* ---- Native C1.20 input normalization & unified event router ---- */

int z52_view_normalize_fw_event(
    uint32_t fw_event_code,
    int16_t  dial_steps,
    uint8_t  domain,
    uint32_t session_gen,
    uint32_t page_gen,
    uint32_t mount_gen,
    z52_ui_action_t *out_act);

int z52_view_dispatch_event(
    z52_view_stack_t      *vs,
    const z52_ui_action_t *act,
    uint32_t               current_mount_gen,
    void                  *ctx);

#endif /* Z52_VIEW_STACK_H */

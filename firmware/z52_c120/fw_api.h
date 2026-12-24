#ifndef Z52_FW_API_H
#define Z52_FW_API_H

#include <stdint.h>
#include "z52_memory_map_gen.h"
#include "z52_fw_addrs_gen.h"

/*
 * Nikon Z5 II (C1.20) verified firmware SDK.
 *
 * Memory map constants (Z52_*_RAM_*, Z52_SD_*, FW_ROM_TEXT_*, FW_DRAM_*) come from
 * gen/z52_memory_map_gen.h (layout.toml SSOT); FW_DATA addresses come from
 * gen/z52_fw_addrs_gen.h (symbols.py SSOT); function prototypes below are resolved
 * by z52patch/linker.py via FW_FUNCS.
 */

/* Persist words must be u8 items (descriptor type 0, ldrb at 0x40FE9C18).
 * Never use 0x0F2D (0x0A03EA23FC) or 0x0F2E (0x0A03EA2400) — they are u32 video items. */

/* ---- Native Menus & Domain-Isolated Leaf Sub-pages ---- */
#define FW_SUB_HDR_CLEAN_LIST     0x80001008ULL   /* Full-height sidebar list layout */

#define FW_MENU_TITLE_WIDGET      0x07FBu
#define FW_MENU_SUBTITLE_WIDGET   0x06A2u         /* Frame size/frame rate (0x113) subtitle */
#define FW_MENU_VALUE_WIDGET      0x4B19u
#define FW_MENU_CHEVRON_WIDGET    0x4B1Au         /* Standard menu row trailing '>' chevron widget */
#define FW_MENU_BADGE_WIDGET      0x4B1Du         /* Custom Settings (0x18A) row left badge widget */
#define FW_LANG_JP                0u              /* Japanese language index (redirected to ZH under static ui_zh) */
#define FW_LANG_EN                1u              /* English language index in 29-lang table */
#define FW_LANG_ZH                8u              /* Simplified Chinese language index in 29-lang table */
#define FW_MENU_REF_LABEL_ID      1268u           /* "Video file type" native font reference */
#define FW_TEXT_STYLE_TITLE       3u
#define FW_TEXT_STYLE_LABEL       4u
#define FW_TEXT_STYLE_VALUE       0x46u           /* Native compact right-aligned row value style */

/* Clean list-page descriptor geometry copied from Video leaf sub-page 0x114
 * (+0x20: count|x=76|y=58|w=708, +0x28: h=480|x2=76|y2=58|w2=708, +0x30: h2=480).
 * Required because stock 0x0BC has 0x0 viewport rects and 0x23F/0x2D7 use shifted rects. */
#define FW_SUB_GEOM_CLEAN_20      0x02C4003A004C0000ULL
#define FW_SUB_GEOM_CLEAN_28      0x02C4003A004C01E0ULL
#define FW_SUB_GEOM_CLEAN_30      0x00000000000001E0ULL
#define FW_PROP_VIDEO_FILE_TYPE   0x06000F06u
#define FW_PROP_TONE_H265_MP4     0x06000F3Du
#define FW_PROP_TONE_H265_MOV     0x06000F3Eu
#define FW_PROP_NRAW_TONE_MODE    0x04000F4Cu
#define FW_PROP_TONE_RAW2         0x04000F4Du

/* ---- ISP N-Log secondary table copy (not in FW_DATA) ---- */
#define FW_DATA_NLG12_NLOG2_VA    0x0A02A10212ULL /* 229 x uint16_t (2nd ISP N-Log 12-bit copy @ 0x41103228) */

/* ---- LiveView Display Submit & View Assist properties ---- */
#define FW_DISP_LV_SUBMIT_SITE       0x402D5C28ULL   /* bl 0x402D9094 (VSYNC ISR display submit) */
#define FW_DISP_LV_SUBMIT_FN         0x402D9094ULL
#define FW_DISP_LV_TASK_SUBMIT_SITE  0x402BF514ULL   /* b 0x402D5978 (unlocked display submit BEFORE 0x402D5A14) */
#define FW_DISP_LV_TASK_SUBMIT_FN    0x402D5978ULL
#define FW_PROP_VIEW_ASSIST_G14      0x040018C6u     /* Custom Setting g14 View Assist */

/* ---- Electronic Shutter Sound slot count ---- */
#define FW_SHUTTER_SLOT_COUNT     8u

/* ---- Firmware function prototypes (resolved via FW_FUNCS) ---- */

/* RTOS / Boot / Periodic / Persistence */
extern uint64_t fw_periodic_log(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern void fw_early_boot_remap(uint32_t warm_resume);
extern void fw_set_batt_temp(int temp_c);
extern void fw_save_settings(void);

/* NCTG metadata writers */
extern uint64_t fw_nctg_tone_tag(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern uint64_t fw_nctg_pc_name(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/* Native UI / Multi-Menu / Font engine */
extern uint64_t fw_photo_entry(void *window);
extern uint64_t fw_photo_refresh(void *window);
extern uint64_t fw_sub_photo_entry(void *window);
extern uint64_t fw_video_entry(void *window);
extern uint64_t fw_video_refresh(void *window);
extern uint64_t fw_vft_entry(void *window);
extern uint64_t fw_vft_refresh(void *window);
extern void     fw_vft_ok(void *nav);
extern uint64_t fw_fsfr_entry(void *window);
extern uint64_t fw_fsfr_refresh(void *window);
extern void     fw_fsfr_ok(void *nav);
extern uint64_t fw_sub_entry(void *window);
extern uint64_t fw_custom_list_entry(void *window);
extern uint64_t fw_custom_list_refresh(void *window);
extern uint64_t fw_sub_custom_entry(void *window);
extern uint64_t fw_setup_entry(void *window);
extern uint64_t fw_setup_refresh(void *window);
extern uint64_t fw_camera_sounds_entry(void *window);
extern uint64_t fw_camera_sounds_refresh(void *window);
extern uint64_t fw_sub_setup_entry(void *window);
extern uint64_t fw_custom_entry(void *window);
extern uint64_t fw_custom_refresh(void *window);
extern int32_t  fw_row_index(void *window, uint32_t item_id);
extern void     fw_hide_row(void *window, uint32_t row_idx, uint32_t hide);
extern uint32_t fw_prop_get(uint32_t prop_id);
extern void     fw_prop_set(uint32_t prop_id, uint32_t val);
extern uint32_t fw_list_is_empty(void *list);
extern int32_t  fw_list_count(void *list);
extern void    *fw_list_begin(void *list);
extern void    *fw_list_next(void *list, void **iter);
extern void    *fw_row_value(void *window, uint32_t item, uint32_t widget);
extern void     fw_text_store(const char *text, uint32_t slot, uint32_t style);
extern void     fw_text_store_utf8(const char *utf8_text, uint32_t slot, uint32_t style);
extern void     fw_widget_clear_text(void *widget);
extern void     fw_widget_init_dyn_text(void *widget);
extern void     fw_widget_set_text_mode(void *widget, uint32_t mode, uint32_t id);
extern void     fw_text_bind(void *widget, uint32_t slot);
extern void    *fw_widget_find(uint32_t id, void *list);
extern void    *fw_widget_subfind(void *widget, uint32_t sub_id);
extern void     fw_widget_show(void *widget, uint32_t on);
extern void     fw_widget_set_enabled(void *widget, uint32_t enabled);
extern void     fw_widget_set_fg(void *widget, uint32_t idx, uint32_t color);
extern void     fw_widget_set_bg(void *widget, uint32_t idx, uint32_t color);
extern uint64_t fw_fwver_entry(void *window);
extern uint32_t fw_fwver_is_update(uint32_t flag_id);
extern void     fw_menu_goto_page(uint32_t page_id);
extern uint64_t fw_confirm_entry(void *window);
extern void     fw_confirm_yes(void *nav);

/* Native Yes/No confirmation popup dialog (Page ID 0x021; hdr=0x80001108) */
#define FW_CONFIRM_MSG_WIDGET     0x017Cu
#define FW_CONFIRM_YES_ITEM       0x2AA3u
#define FW_CONFIRM_NO_ITEM        0x2AA4u

/* Firmware Version page (0x2ED) bottom-row widgets (Row 4, right above Done button;
 * never collides with top-left [C] 0x1037/0x1038 or top-right [LF] Lens 0x1039/0x103A). */
#define FW_FWVER_BADGE_WID        0x0CFEu  /* (143,254)-(183,290): aligned under [C] */
#define FW_FWVER_TEXT_WID         0x105Cu  /* (236,262)-(652,290): 416px wide status line */
#define FW_FWVER_STYLE_BADGE      0x0208u  /* Compact white-box badge font */
#define FW_FWVER_STYLE_TEXT       0x0228u  /* Compact status text font */
#define FW_FWVER_PROP_UPDATE      0x0111u  /* Non-zero only on SD update confirm screen */
#define FW_FWVER_COLOR_BLACK      0x00u
#define FW_FWVER_COLOR_WHITE      0x3Au
extern void     fw_row_enable(void *row, uint32_t selected);
extern uint32_t fw_entry_guard(void);
extern void     fw_menu_highlight(void *window, uint32_t row, uint32_t selected);
extern void     fw_menu_layout_rows(void *window);
extern void     fw_menu_layout_view(void *window);
extern void     fw_menu_scroll_cursor(void *window);
extern void     fw_menu_scrollbar(void *window);
extern void     fw_set_cursor(void *window, uint32_t item);
extern uint32_t fw_menu_list_predicate(void);
extern uint32_t fw_menu_frame_predicate(void);
extern void     fw_menu_draw_list(void *list, uint32_t (*predicate)(void));
extern void     fw_menu_present(uint32_t (*predicate)(void), uint32_t layers, uint32_t outputs);
extern uint64_t fw_set_mark(void *window, uint32_t item, uint32_t on);
extern uint32_t fw_parent_guard(void);
extern uint64_t fw_font_cache(void);
extern uint32_t fw_language(void);
extern uint32_t fw_font_face(uint32_t language, uint32_t label);
extern uint32_t fw_font_size(uint32_t language, uint32_t label);
extern void     fw_font_align(uint32_t language, uint32_t label, uint8_t *h, uint8_t *v);

/* SD Card File I/O API (A:\ Slot 1, B:\ Slot 2) */
#define FW_FS_O_RDONLY            0x000u
/* C1.20 full-file write at 0x40C076C8, followed by write and close. */
#define FW_FS_O_REPLACE           0x301u
#define FW_FS_O_CREAT_WRONLY      0x101u
#define FW_FS_ATTR_NONE           0x00u
#define FW_FS_ATTR_ARCHIVE        0x20u
#define FW_FS_STAT_BUF_SIZE       0x240u
#define FW_FS_STAT_SIZE_LO_OFF    0x218u
#define FW_FS_STAT_SIZE_HI_OFF    0x21Cu

extern int32_t  fw_fs_open(const char *path, uint32_t flags, uint32_t attr);
extern int32_t  fw_fs_close(int32_t fd);
extern int32_t  fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out_read);
extern int32_t  fw_fs_write(int32_t fd, const void *buf, uint32_t len, uint32_t *out_written);
extern uint32_t fw_fs_seek(int32_t fd, uint32_t offset, uint32_t whence, uint32_t *out_pos);
extern int32_t  fw_fs_rename(const char *old_path, const char *new_path);
extern int32_t  fw_fs_unlink(const char *path);
extern int32_t  fw_fs_stat(const char *path, void *stat_buf_0x240);
extern int32_t  fw_fs_mkdir(const char *path);
extern int32_t  fw_fs_rmdir(const char *path);
extern int32_t  fw_fs_enum_dir(const char *dir_path, uint8_t attr_mask, int32_t (*cb)(const void *entry));
extern int32_t  fw_fs_dir_exists(const char *path);
extern int32_t  fw_fs_file_exists(const char *path);

/* Cache maintenance, RTOS heap & SD slot helpers */
extern void     fw_dcache_clean(const void *buf, uint32_t len);
extern void     fw_dcache_inv(void *buf, uint32_t len);
extern void    *fw_heap_alloc(uint32_t size, uint32_t flags);
extern void     fw_heap_free(void *ptr);
extern uint32_t fw_sd_active_slot(void);
extern uint32_t fw_sd_is_mounted(uint32_t flag, uint8_t *out_mounted);
extern uint32_t fw_sd_slot_is_mounted(uint32_t slot, uint32_t flag, uint8_t *out_mounted);
extern void     fw_sd_mount_set_state(void *mount_obj, uint32_t new_state);

/* Resident trampoline original callee symbols (resolved via FW_FUNCS) */
extern void     fw_jpeg_kick(void);
extern void     fw_disp_lv_submit(void);
extern void     fw_disp_lv_task_submit(void);
extern void     fw_nraw_rate_row(void);
extern void     fw_og_active_geom(void);
extern void     fw_og_coded_geom(void);
extern void     fw_og_reduced_geom(void);
extern void     fw_og_plan(void);
extern void     fw_lv_compare(void);
extern void     fw_lv_apply(void);
extern void     fw_lv_window(void);
extern uint32_t fw_og_plan_type_mov(uint64_t ctx);
extern void     fw_lv_mask_join(void);
extern void     fw_avcc_copy(void);
extern void     fw_settings_save(void);
extern uint32_t fw_prop_set_batch(const uint32_t *keys, const uint32_t *values, uint32_t count);
extern void     fw_og_dims(void);
extern void     fw_memcpy(void);
extern void     fw_og_size_6k_target(void);
extern void     fw_og_size_4k_target(void);
extern void     fw_og_classify(void);
extern void     fw_og_nraw_budget(void);
extern void     fw_og_nraw_header(void);
extern void     fw_mipu_lv_s1_single(void);
extern void     fw_mipu_lv_s1_dual(void);
extern void     fw_mipu_lv_s2_single(void);
extern void     fw_mipu_lv_s2_dual(void);

/* Verified Still / Pre-Release Capture / IMB helpers (docs/archive/raw_precapture/D0_STATIC_CLOSURE.md §4) */
extern uint32_t fw_prop_get_u32(uint32_t prop_id);
extern uint32_t fw_he_strip_free(void *e_obj);
extern uint32_t fw_imb_pool_free_query(uint32_t pid, uint32_t req_sz);
extern uint32_t fw_imb_pool_total_query(uint32_t pid, uint32_t req_sz);
extern uint32_t fw_imb_layout_check(const uint32_t *req_layout);
extern void    *fw_imb_alloc(uint32_t tag, uint32_t pid, uint32_t bytes);
extern void     fw_imb_free(void *desc);
extern uint32_t fw_imb_pid_active(uint32_t pid);
extern uint32_t fw_w5_bringup(uint32_t client, uint32_t rate, uint64_t arena, uint32_t bytes);
extern uint64_t fw_w5_exit(uint32_t client);
extern void     fw_w5_params(void *mode_table, uint32_t flag, uint64_t r_user_pa, void *out_params);
extern uint32_t fw_w5_configure(void *cfg, void *out);
extern uint32_t fw_w5_register(uint32_t stream, void *buf_table);
extern uint32_t fw_w5_open(uint32_t stream, uint64_t cb_va);
extern uint32_t fw_w5_set_params(uint32_t stream, void *params, uint32_t flag);
extern uint32_t fw_w5_headers(uint32_t stream, uint64_t *data, uint32_t *bytes, uint32_t *lens);
extern uint32_t fw_w5_submit(uint32_t stream, uint32_t count, void *submit_desc);
extern uint32_t fw_w5_trigger(uint32_t stream, uint32_t a, uint32_t b, uint32_t c, uint32_t d);
extern uint32_t fw_w5_stop(uint32_t stream);
extern uint32_t fw_w5_finish(uint32_t stream);
extern uint32_t fw_w5_run(uint32_t stream, void *run_desc);
extern void     fw_calc_crop_area(const void *q_ptr, void *out_28b);
extern void     fw_still_reserve(void);
extern void     fw_file_prep(void);
extern void     fw_file_write(void);
extern void     fw_fe_be_handoff(void);
extern void     fw_precap_submit(void);
extern void     fw_tdec_e_rel_fallthrough(void);
extern void     fw_tdec_e_rel_skip(void);
extern void     fw_frame_dtor_e_fallthrough(void);
extern void     fw_frame_dtor_e_skip(void);

/* Verified UI Restriction / Quality Menu Hiding / LiveView HUD helpers (Slots 37..42) */
extern void     fw_menu_set_item_disabled(void *window, uint32_t item_id, uint32_t disabled);
extern uint32_t fw_qual_pref_idx(void);
extern void     fw_flag_pred_fallthrough(void);
extern void     fw_flag_pred_skip(void);
extern void     fw_imenu_qual_lcd_fallthrough(void);
extern void     fw_imenu_qual_lcd_skip(void);
extern void     fw_imenu_qual_evf_fallthrough(void);
extern void     fw_imenu_qual_evf_skip(void);

/* Verified USB/PTP runtime & RTOS task primitives (--profile debug; Slots 64..67) */
extern const void *fw_ptp_lookup(uint32_t opcode);
extern void        fw_ptp_session(uint32_t session_id);
extern void        fw_ptp_session_clear(void);
extern uint32_t    fw_ptp_operations(void *buf, uint32_t cap, const void *ops_tbl);
extern void       *fw_ptp_payload(void);
extern uint32_t    fw_ptp_capacity(void);
extern const uint32_t *fw_ptp_incoming(void);
extern void        fw_ptp_response(void *cmd, uint32_t code, uint32_t nparams, const uint32_t *params, uint32_t flags);
extern uint32_t    fw_ptp_send(void *cmd, const void *buf, uint32_t len, uint32_t timeout_ms);
typedef struct fw_rtos_task_attr {
    uint32_t attr;        /* +0x00: task attributes (0 = TA_NULL) */
    uint32_t pad0;        /* +0x04 */
    uint64_t exinf;       /* +0x08: extended info / context arg passed to entry(exinf) */
    uint64_t entry;       /* +0x10: void (*entry)(uint64_t exinf) */
    uint32_t prio;        /* +0x18: task priority (higher number = lower priority) */
    uint32_t pad1;        /* +0x1C */
    uint64_t stack_bytes; /* +0x20: stack size in bytes */
    uint64_t stack;       /* +0x28: 16-byte aligned stack base VA */
    uint32_t processor;   /* +0x30: initial processor (1..4, or 0) */
    int32_t  affinity;    /* +0x34: processor affinity mask (-1 = any) */
} fw_rtos_task_attr_t;

_Static_assert(sizeof(fw_rtos_task_attr_t) == 56u, "fw_rtos_task_attr_t must be 56 bytes");

extern int32_t     fw_cre_tsk(const void *pk_ctsk);
extern int32_t     fw_sta_tsk(int32_t tskid, uint64_t stacd);
extern int32_t     fw_tslp_tsk(int32_t tmout_ms);
extern int32_t     fw_wup_tsk(int32_t tskid);
extern int32_t     fw_dly_tsk(uint32_t dlytim_ms);
extern int32_t     fw_ref_tsk(int32_t tskid, void *pk_rtsk);
extern int32_t     fw_mig_tsk(int32_t tskid, uint32_t prcid);
extern void        fw_rtos_log_emit(uint32_t tid, uint32_t tag, const char *fmt, const void *va_list_ptr);
extern void        fw_rtos_log_ts(uint64_t *out_us);

/* Layer-1 subsystem address headers (MMU, DISP View Assist, ISP MIPU_LV, OpenGate, Still, Wave5, Audio, HUD/UI, PTP/RTOS) */
#include "z52_mmu_addrs.h"
#include "z52_disp_va_addrs.h"
#include "z52_isp_mipu_addrs.h"
#include "z52_og_addrs.h"
#include "z52_still_addrs.h"
#include "z52_wave5_addrs.h"
#include "z52_audio_rec_addrs.h"
#include "z52_hud_addrs.h"
#include "z52_ptp_addrs.h"

#endif /* Z52_FW_API_H */

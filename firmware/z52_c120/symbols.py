"""Single source of truth for verified Nikon Z5 II (C1.20) addresses and symbols.

All addresses below are disassembly-verified against stock eg2270_0120i0.bi
(SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

FIRMWARE_DIR = Path(__file__).resolve().parent
PACKAGE_JSON = FIRMWARE_DIR / "package.json"

# ---------------------------------------------------------------------------
# Code cave & RW state RAM layout (single source of truth: layout.toml)
# ---------------------------------------------------------------------------
from .layout import (  # noqa: E402
    CAVE_CODE_LIMIT,
    CAVE_CODE_START,
    CAVE_COPY_END,
    CORE_RAM_SIZE,
    DISP_VA_RAM_SIZE,
    DISP_VA_RAM_VA,
    EXT_RAM_LIMIT_VA,
    EXT_RAM_SIZE,
    EXT_RAM_VA,
    FEATURE_RAM_LIMIT_VA,
    ISP_MIPU_RAM_SIZE,
    ISP_MIPU_RAM_VA,
    LOADER_BOUNDARY_VA,
    LOADER_RAM_SIZE,
    LOADER_RAM_VA,
    LUT_POOL_SIZE,
    LUT_POOL_VA,
    PATCH_EXT_RAM_CODE_VA,
    PATCH_EXT_RAM_LIMIT_VA,
    PATCH_EXT_RAM_SIZE,
    PATCH_EXT_RAM_VA,
    STATE_RAM_CODE_VA,
    STATE_RAM_SIZE,
    STATE_RAM_VA,
    STOCK_VBAR_VA,
    UI_SHARED_RAM_SIZE,
    UI_SHARED_RAM_VA,
)

# ---------------------------------------------------------------------------
# Verified stock firmware functions (passed to linker as named external_symbols)
# ---------------------------------------------------------------------------
FW_FUNCS: dict[str, int] = {
    # RTOS / Boot / Periodic / Settings persistence
    "fw_early_boot_remap": 0x41158598,  # Early CPU0 boot/warm-resume MMU remap (before any RTOS task)
    "fw_periodic_log":    0x40F11720,  # Steady-state periodic RTOS log wrapper
    "fw_set_batt_temp":   0x40C8F574,  # Early boot battery temperature setter
    "fw_save_settings":   0x40FE721C,  # Requests SNOR flush (sets bit 0x1000 -> 0x40FE6A64(0))
    "fw_fwchk_clear_ctx": 0x411641AC,  # Firmware checker context clear (used in selftest)

    # NCTG video metadata writers
    "fw_nctg_tone_tag":   0x406DB6DC,  # NCTG desc[17]+0x18 tone tag writer
    "fw_nctg_pc_name":    0x406DC41C,  # NCTG desc[56]+0x18 picture-control name writer

    # Native UI / Photo, Video, Custom (0x18A), Setup & Camera Sounds (0x2D5) / Sub-pages / Font engine
    "fw_photo_entry":           0x405ED834,  # Photo Shooting Menu (0x01A) entry handler
    "fw_photo_refresh":         0x405EDA64,  # Photo Shooting Menu (0x01A) refresh handler
    "fw_sub_photo_entry":       0x4060A56C,  # Photo leaf sub-page 0x0BC entry handler
    "fw_sub_photo_ok":          0x4060A580,  # Photo leaf sub-page 0x0BC stock OK handler
    "fw_video_entry":           0x4057DAFC,  # Video Recording Menu (0x105) entry handler
    "fw_video_refresh":         0x4057DE04,  # Video Recording Menu (0x105) refresh handler
    "fw_vft_entry":             0x405779B8,  # Video file type (0x111) entry handler
    "fw_vft_refresh":           0x40577DDC,  # Video file type (0x111) refresh handler
    "fw_vft_ok":                0x40578308,  # Video file type (0x111) OK handler
    "fw_fsfr_entry":            0x40576ECC,  # Frame size/frame rate (0x113) entry handler
    "fw_fsfr_refresh":          0x40577874,  # Frame size/frame rate (0x113) refresh handler
    "fw_fsfr_ok":               0x4057B400,  # Frame size/frame rate (0x113) OK handler
    "fw_sub_entry":             0x40577910,  # Video leaf sub-page 0x114 entry handler
    "fw_sub_ok":                0x4057797C,  # Video leaf sub-page 0x114 stock OK handler
    "fw_custom_list_entry":     0x40523D70,  # Custom Settings unified list (0x18A, a..g) entry handler
    "fw_custom_list_refresh":   0x40524688,  # Custom Settings unified list (0x18A, a..g) refresh handler
    "fw_sub_custom_entry":      0x4054172C,  # Custom Settings leaf sub-page 0x23F entry handler
    "fw_sub_custom_ok":         0x40522140,  # Custom Settings leaf sub-page 0x23F stock OK handler
    "fw_setup_entry":           0x405A8938,  # Setup Menu (0x297) entry handler
    "fw_setup_refresh":         0x405A8BF8,  # Setup Menu (0x297) refresh handler
    "fw_camera_sounds_entry":   0x405B3B30,  # Setup -> Camera sounds (0x2D5) entry handler
    "fw_camera_sounds_refresh": 0x405B3BB4,  # Setup -> Camera sounds (0x2D5) refresh handler
    "fw_sub_setup_entry":       0x405B3E68,  # Setup -> Camera sounds -> Shutter type (0x2D7) entry handler
    "fw_sub_setup_ok":          0x405B3EEC,  # Setup -> Camera sounds -> Shutter type (0x2D7) OK handler
    "fw_custom_entry":          0x4058C680,  # My Menu Add-Items (0x3ED) entry handler
    "fw_custom_refresh":        0x4058C708,  # My Menu Add-Items (0x3ED) refresh handler
    "fw_row_index":             0x403BA0A8,  # int32_t (window, item_id) -> row index or -1
    "fw_hide_row":              0x403BCB68,  # void (window, row_idx, hide: 1=hide, 0=show)
    "fw_prop_get":              0x403F8D44,  # uint32_t (prop_id)
    "fw_prop_set":              0x403F8D48,  # void (prop_id, val)
    "fw_row_value":             0x40515C7C,  # Lookup value widget for a menu row item
    "fw_text_store":            0x403FF600,  # Store ASCII string into dynamic text slot
    "fw_text_store_utf8":       0x403FF82C,  # Store UTF-8 string (converted to UTF-16LE) into dynamic text slot (mode=4)
    "fw_widget_clear_text":     0x404030A4,  # Clear widget previous static/icon text state
    "fw_widget_init_dyn_text":  0x403FE724,  # Initialize widget as dynamic text widget (mode=0)
    "fw_widget_set_text_mode":  0x40402FC0,  # Set widget text mode (3=dynamic slot 0..299) & bind ID
    "fw_text_bind":             0x40403228,  # Bind text/slot ID to widget (preserves widget text mode)
    "fw_widget_find":           0x403A71AC,  # Find widget by ID in window widget list
    "fw_widget_subfind":        0x403FE7AC,  # Find child widget slot pointer by sub-ID (e.g. 0x2D6 in 0x4B1F dialog)
    "fw_widget_show":           0x40402FF0,  # Show/hide widget ([w+0x28]: 1=visible, 0=hidden)
    "fw_widget_set_enabled":    0x40402FFC,  # Set widget enabled state ([w+0x29]: 1=enabled, 0=disabled/grayed)
    "fw_widget_set_fg":         0x40403028,  # Set widget foreground color (w, idx, color)
    "fw_widget_set_bg":         0x40403030,  # Set widget background color (w, idx, color)
    "fw_fwver_entry":           0x405B07A8,  # Firmware Version page (0x2ED) stock entry handler
    "fw_fwver_is_update":       0x403F8D2C,  # Query UI flag (0x111: non-zero on SD update confirm)
    "fw_row_enable":            0x403FE3DC,  # Set menu row selected/highlight state ([w+0x2a]: 1=yellow, 0=normal)
    "fw_entry_guard":           0x403B89FC,  # Sub-page entry cursor guard
    "fw_menu_highlight": 0x403BA7C0,  # cursor move pair at 403BB054/80
    "fw_menu_layout_rows": 0x403B90B4,
    "fw_menu_layout_view": 0x403B9378,
    "fw_menu_scroll_cursor": 0x403B9464,
    "fw_menu_scrollbar": 0x403B95CC,
    "fw_set_cursor":            0x403BA890,  # Set cursor position on menu item
    "fw_menu_goto_page":        0x403B9D74,  # Navigate/push native menu page by Page ID (or 0x6E3 to pop)
    "fw_confirm_entry":         0x40617408,  # Native Yes/No confirm dialog (0x021) stock entry handler
    "fw_confirm_yes":           0x4061741C,  # Native Yes/No confirm dialog (0x021) stock Yes handler
    "fw_menu_draw_list":         0x403A71E4,  # window + 0x18, predicate (403BBED4)
    "fw_menu_list_predicate":    0x403FC9E8,
    "fw_menu_present":           0x403FCA78,  # predicate, 3, 7 (403BBEF0)
    "fw_menu_frame_predicate":   0x403FCA14,
    "fw_set_mark":              0x403BA900,  # Set active checkmark on menu item
    "fw_parent_guard":          0x403BC8F4,  # Stock parent transition guard
    "fw_event_guard_2ae":       0x403BC8EC,  # Stock guard for event code 0x2AE
    "fw_font_cache":            0x40339478,  # Return font cache base VA (0x0A03425358)
    "fw_language":              0x40338F84,  # Return current UI language index (0..28)
    "fw_font_face":             0x403395D0,  # Query native font face for (lang, label_id)
    "fw_font_size":             0x403396D4,  # Query native font size for (lang, label_id)
    "fw_font_align":            0x40339798,  # Query native font alignment for (lang, label_id)

    # Hardware JPEG encoder kick, LiveView display submit & N-RAW OpenGate geometry/bitrate hooks
    "fw_jpeg_kick":       0x40C0D800,  # EXPEED 7 HW JPEG encode kick
    "fw_disp_lv_submit":       0x402D9094,  # LiveView Display Driver NV12/NV16 plane submit
    "fw_disp_lv_task_submit":  0x402D5978,  # LiveView Display Driver unlocked entry (BEFORE 0x402D5A14 DISP lock)
    "fw_nraw_rate_row":   0x40D2167C,  # N-RAW bitrate/geometry table lookup
    "fw_og_active_geom":  0x4103E994,  # Sensor active geometry lookup
    "fw_og_coded_geom":   0x4103E934,  # Coded stream geometry lookup
    "fw_og_reduced_geom": 0x4103E8C0,  # 4K reduced / sensor readout geometry lookup
    "fw_og_plan":         0x4103D000,  # Sensor plan record selector (OG_REC6 / OG_REC4)
    "fw_lv_compare":      0x40F55CB0,
    "fw_lv_apply":        0x40F5631C,
    "fw_lv_window":       0x41157E9C,
    "fw_lv_mask_join":    0x40EFEC40,
    "fw_avcc_copy":       0x40CE6680,
    "fw_settings_save":   0x40D6F958,
    "fw_prop_set_batch":  0x403F8D74,  # FSFR OK @ 0x4057B5B0
    # EXPEED 7 ISP MIPU_LV LiveView & MIPU Still Capture color parameter builders
    "fw_pc_lv_stage0":      0x4102B394,  # LiveView Picture Control Stage-0 recipe compiler
    "fw_pc_still_stage0":   0x4102C37C,  # Still FE/BE Picture Control Stage-0 recipe compiler
    "fw_mipu_lv_s1_single": 0x4102B80C,  # MIPU_LV Stage-1 single-pipe M1 CMAT builder
    "fw_mipu_lv_s1_dual":   0x4102B910,  # MIPU_LV Stage-1 dual-pipe M1 CMAT builder
    "fw_mipu_lv_s2_single": 0x4102BCFC,  # MIPU_LV Stage-2 single-pipe RGB65+CPXS builder
    "fw_mipu_lv_s2_dual":   0x4102BE14,  # MIPU_LV Stage-2 dual-pipe RGB65+CPXS builder
    "fw_mipu_still_s1":     0x4102C9D4,  # MIPU Main Still Stage-1 M1 CMAT builder
    "fw_mipu_still_s2":     0x4102CC88,  # MIPU Main Still Stage-2 RGB65+CPXS builder

    # SD Card File I/O API (A:\ Slot 1, B:\ Slot 2; IPC wrappers around 0x402E3CD4)
    "fw_fs_open":         0x402E3E94,  # int32_t (path, flags, attr) -> fd >= 0
    "fw_fs_close":        0x402E3EF4,  # int32_t (fd) -> 0
    "fw_fs_read":         0x402E3F94,  # int32_t (fd, buf, len, &out_read) -> 0
    "fw_fs_write":        0x402E4000,  # int32_t (fd, buf, len, &out_written) -> 0
    "fw_fs_seek":         0x402E406C,  # uint32_t (fd, off, whence, &out_pos) -> 1
    "fw_fs_rename":       0x402E41A0,  # int32_t (old_path, new_path) -> 0
    "fw_fs_unlink":       0x402E41F0,  # int32_t (path) -> 0
    "fw_fs_stat":         0x402E423C,  # int32_t (path, stat_buf_0x240) -> 0 (u64 size @ +0x218)
    "fw_fs_mkdir":        0x402E4338,  # int32_t (path) -> 0
    "fw_fs_rmdir":        0x402E4388,  # int32_t (path) -> 0
    "fw_fs_enum_dir":     0x402E44E4,  # int32_t (dir_path, attr_mask, cb(const void *entry)) -> 0 / 0x80000030
    "fw_fs_dir_exists":   0x402E45A8,  # int32_t (path) -> 0 if exists
    "fw_fs_file_exists":  0x402E45F4,  # int32_t (path) -> >= 0 if exists

    # Cache maintenance, RTOS heap & SD slot mount helpers
    "fw_dcache_clean":    0x40D30B3C,  # void (buf, len)
    "fw_dcache_inv":      0x40D30BC4,  # void (buf, len)
    "fw_heap_alloc":      0x40D3168C,  # void *(size, flags)
    "fw_heap_free":       0x40D316CC,  # void (ptr)
    "fw_sd_active_slot":     0x40883B18,  # uint32_t () -> 0 (A:\) or 1 (B:\)
    "fw_sd_is_mounted":      0x40883C50,  # uint32_t (flag, &mounted) -> 0x04320080 on OK
    "fw_sd_slot_is_mounted": 0x40883CEC,  # uint32_t (slot 0|1, flag, &mounted) -> 0x04320080 on OK
    "fw_sd_mount_set_state": 0x4088C364,  # void (void *mount_obj, uint32_t state) -> str w1, [x0, #0x3c]; ret

    # Still / Pre-Release Capture / TENC / TDEC / File Service / IMB helpers (docs/archive/raw_precapture/D0_STATIC_CLOSURE.md §4)
    "fw_still_reserve":           0x40F57710,  # P2: file ID reservation (x0=param, x1=R+0x14, x2=R+0x38)
    "fw_file_prep":               0x406D49C4,  # P3: file service entry prepare (w0=grp, w1=mode, x2=entry+0x48)
    "fw_file_write":              0x406D49C8,  # P4: file service entry write (w0=grp, w1=mode, x2=entry+0x48)
    "fw_fe_be_handoff":           0x41031CB8,  # P6a: FE->BE metadata handoff (x0=A, x1=M)
    "fw_precap_submit":           0x40F663B0,  # P6b: precap ring/live submit (x0=R, w1=seq)
    "fw_prop_get_u32":            0x40FE72AC,  # Lock-free scalar property getter (CaptureService/BE safe)
    "fw_he_strip_free":           0x41026488,  # uint32_t (void *e_obj); NEVER pass NULL
    "fw_imb_pool_free_query":     0x41025700,  # uint32_t (uint32_t pid, uint32_t req_sz)
    "fw_imb_pool_total_query":    0x41025744,  # uint32_t (uint32_t pid, uint32_t req_sz)
    "fw_imb_layout_check":        0x4101EAF8,  # uint32_t (const uint32_t *req_layout) -> 1 if all pools empty
    "fw_imb_alloc":               0x4101F3F8,  # void *(uint32_t tag, uint32_t pid, uint32_t bytes)
    "fw_imb_free":                0x4101F65C,  # void (void *desc); NEVER pass NULL
    "fw_imb_pid_active":          0x4101F794,  # uint32_t (uint32_t pid) -> 1 if active in current layout
    # Verified EXPEED 7 Wave5 hardware HEVC/AVC encoder service API (C1.20)
    "fw_w5_bringup":              0x402FC9A0,  # uint32_t (client, rate_8000, arena_pa, bytes) -> 1 on success
    "fw_w5_exit":                 0x402FCCCC,  # uint64_t (client)
    "fw_w5_params":               0x40300AAC,  # void (mode_table_0x24, flag, r_user_pa, out_params)
    "fw_w5_configure":            0x40C32E20,  # uint32_t (cfg, out)
    "fw_w5_register":             0x40C32ED0,  # uint32_t (stream, buf_table_0xf0)
    "fw_w5_open":                 0x40C33284,  # uint32_t (stream, cb_va)
    "fw_w5_set_params":           0x40C332FC,  # uint32_t (stream, params, flag)
    "fw_w5_headers":              0x40C337E8,  # uint32_t (stream, &data, &bytes, lens[4])
    "fw_w5_submit":               0x40C33884,  # uint32_t (stream, count, submit_desc)
    "fw_w5_trigger":              0x40C33A00,  # uint32_t (stream, a, b, c, d)
    "fw_w5_stop":                 0x40C33AC8,  # uint32_t (stream)
    "fw_w5_finish":               0x40C33B38,  # uint32_t (stream)
    "fw_w5_run":                  0x40C33BB4,  # uint32_t (stream, run_desc)
    "fw_calc_crop_area":          0x41032324,  # void (const void *q_ptr, void *out_28b)
    "fw_tdec_e_rel_fallthrough":  0x40E765E0,  # P1 b_cond_skip fallthrough (bl 0x41026488)
    "fw_tdec_e_rel_skip":         0x40E765E8,  # P1 b_cond_skip skip target (mov x0, sp)
    "fw_frame_dtor_e_fallthrough": 0x40E719F4,  # P5 b_cond_skip fallthrough (cbz x0, 0x40E71A00)
    "fw_frame_dtor_e_skip":       0x40E71A00,  # P5 b_cond_skip skip target (ldr x0, [x19, #0x3f0])

    # Verified UI Restriction / Quality Menu Hiding / LiveView HUD helpers (Slots 37..42)
    "fw_menu_set_item_disabled":      0x403BC6A8,  # void (void *win, uint32_t item_id, uint32_t disabled)
    "fw_qual_pref_idx":               0x405EEAF4,  # uint32_t () -> 0..13 index for 0x01A label & 0x02D cursor
    "fw_flag_pred_fallthrough":       0x403A8D9C,  # Slot 37 b_cond_skip fallthrough (mov x0, x19; blr x8)
    "fw_flag_pred_skip":              0x403A8DA8,  # Slot 37 b_cond_skip skip target (add x21, x21, #1)
    "fw_imenu_qual_lcd_fallthrough":  0x404607F0,  # Slot 39 b_cond_skip fallthrough (b.hi 0x40460820)
    "fw_imenu_qual_lcd_skip":         0x40460824,  # Slot 39 b_cond_skip skip target (ret)
    "fw_imenu_qual_evf_fallthrough":  0x4049A0F0,  # Slot 40 b_cond_skip fallthrough (b.hi 0x4049A110)
    "fw_imenu_qual_evf_skip":         0x4049A114,  # Slot 40 b_cond_skip skip target (ret)

    # Verified LiveView HUD PNG asset lookup & ASSIST slot visibility helpers (Slots 43, 44, 63)
    "fw_png_asset_get":               0x40339094,  # void (int32_t *idx_ptr, z52_png_asset_t *out)
    "fw_hud_set_slot_vis":            0x4041B1DC,  # void (uint32_t slot, uint32_t vis)
    "fw_hud_slot_commit":             0x40439A28,  # void (uint32_t slot) called at end of slot vis update
    "fw_list_is_empty":               0x40C7A680,  # uint32_t (void *list)
    "fw_list_count":                  0x40C7A768,  # int32_t (void *list)
    "fw_list_begin":                  0x40C7AB18,  # void *(void *list)
    "fw_list_next":                   0x40C7A8D4,  # void *(void *list, void **iter)

    # Verified USB/PTP runtime & RTOS task primitives (--profile debug; Slots 64..67)
    "fw_ptp_lookup":                  0x40803B7C,  # const fw_ptp_desc_t *(uint32_t opcode)
    "fw_ptp_session":                 0x408025CC,  # void (uint32_t session_id)
    "fw_ptp_session_clear":           0x40802684,  # void (void)
    "fw_ptp_operations":              0x40362798,  # uint32_t (void *buf, uint32_t cap, const void *ops_tbl)
    "fw_ptp_payload":                 0x4080414C,  # void *(void) -> PTP data payload buffer
    "fw_ptp_capacity":                0x40804188,  # uint32_t (void) -> 0x1FFFF8
    "fw_ptp_incoming":                0x40804230,  # const uint32_t *(void) -> incoming PTP container header
    "fw_ptp_response":                0x4080423C,  # void (void *cmd, uint32_t code, uint32_t nparams, const uint32_t *params, uint32_t flags)
    "fw_ptp_send":                    0x4080452C,  # uint32_t (void *cmd, const void *buf, uint32_t len, uint32_t timeout_ms)
    "fw_cre_tsk":                     0x4018507C,  # int32_t (const fw_rtos_task_attr_t *pk_ctsk) -> tskid > 0
    "fw_sta_tsk":                     0x401855F8,  # int32_t (int32_t tskid, uint64_t stacd)
    "fw_tslp_tsk":                    0x40186F2C,  # int32_t (int32_t tmout_ms) -> TOPPERS/FMP timed sleep
    "fw_wup_tsk":                     0x401870B8,  # int32_t (int32_t tskid) -> TOPPERS/FMP task wakeup
    "fw_dly_tsk":                     0x40187B18,  # int32_t (uint32_t dlytim_ms)
    "fw_ref_tsk":                     0x40186630,  # int32_t (int32_t tskid, void *pk_rtsk)
    "fw_mig_tsk":                     0x401858E8,  # int32_t (int32_t tskid, uint32_t prcid)
    "fw_rtos_log_emit":               0x40C09044,  # void (uint32_t tid, uint32_t tag, const char *fmt, const void *ap)
    "fw_rtos_log_ts":                 0x40C7CBDC,  # void (uint64_t *out_us) timestamp helper inside 0x40C06CFC

    # OpenGate 6K/4K 3:2 stock callees / branch targets
    "fw_og_plan_type_mov":            0x4103E540,  # Movie plan-type chooser (enables 6K N-RAW size==6 -> type 6)
    "fw_og_dims":                     0x4103B37C,  # Sensor dims query (5 BL callers)
    "fw_memcpy":                      0x4124E400,  # Firmware memcpy (sensor setup copy at 0x4108ADC0)
    "fw_og_size_6k_target":           0x4103DB28,  # 6K size-function tail target (B from 0x4103D638)
    "fw_og_size_4k_target":           0x4103E070,  # 4K size-function tail target (B from 0x4103D6C8)
    "fw_og_classify":                 0x41143EEC,  # Sensor-mode classifier (17 BL callers; type 5 FX: 9 -> 8)
    "fw_og_nraw_budget":              0x40E550DC,  # N-RAW TENC frame budget (2 BL callers; 7,763,456 B cap)
    "fw_og_nraw_header":              0x4107C468,  # NRAW container header builder (2 BL callers; w0 == 4)

    # Live Photo Stage 2/3 verified stock callees (Slots 10, 15, 18, 21, 22, 23)
    "fw_snd_mbx_audio":               0x40C00BAC,  # RTOS mailbox send inside audio_post (0x40C80BE4)
    "fw_dcf_check_suffix":            0x4088EBB8,  # uint32_t (const char *s, uint32_t len) DCF 5-char suffix validator
    "fw_key_decode":                  0x40F068E0,  # MCU key packet decoder (body[9] = REC button)
    "fw_dcf_ref_to_record":           0x406C4B84,  # void *(void *dcf_ref) -> DCF record ptr inside MovieInfo lookup
    "fw_fs_rpc":                      0x402E3CD4,  # Underlying FS request dispatcher inside fw_fs_open / fw_fs_stat

    # H.265 3:2 OpenGate (3840x2560 8/10-bit 24/25/30p) verified ROM callees (--profile debug; Slots 70..77)
    "fw_hv_resv":                     0x410272DC,  # Pool 0x50 reservation (cfg, count)
    "fw_hv_pair":                     0x4103A784,  # Class -> {w, h} pair pointer
    "fw_hv_writer":                   0x40C71CAC,  # HEVC encoder table writer
    "fw_hv_stop_fallthrough":         0x40E481E4,  # Stop-path BL 0x40CC59B4 right after mov w2, wzr @ 0x40E481E0
    "fw_hv_stop_skip":                0x40E481E4,  # Never skips (only rewrites regs[1]=2 when [x23+0x12]==0xA00)
    "fw_hv_ead0":                     0x4103E850,  # Sensor readout pair leaf (tables 0x28F8 / 0x28A0)
    "fw_hv_eb14":                     0x4103E894,  # Sensor RAW source pair leaf (table 0x28CC)
    "fw_hv_rate":                     0x402FCEAC,  # H.264/H.265 36B rate-row selector (key, dst)
    "fw_hv_nctg_101":                 0x406DB824,  # NCTG tag 0x101 getter (stock .data ptr @ 0x0A02987EF0)
}
for _vbar_off in range(0, 0x800, 0x80):
    FW_FUNCS[f"fw_vbar_slot_{_vbar_off:03x}"] = STOCK_VBAR_VA + _vbar_off

# ---------------------------------------------------------------------------
# Verified BL / B / b_cond_skip call-site hook targets:
#   - (call_va, orig_callee_va)                                 -> kind="bl"
#   - (call_va, orig_callee_va, kind)                           -> "bl" | "b_call" | "b_tail_regs"
#   - (call_va, fallthrough_va, "b_cond_skip", skip_va, insn)   -> kind="b_cond_skip"
# ---------------------------------------------------------------------------
FW_HOOKS: dict[
    str,
    tuple[int, int] | tuple[int, int, str] | tuple[int, int, str, int, int],
] = {
    "early_boot_remap": (0x40D6C3A0, FW_FUNCS["fw_early_boot_remap"]),
    "periodic_tick":  (0x41013668, FW_FUNCS["fw_periodic_log"]),
    "boot_batt_temp": (0x40E86A04, FW_FUNCS["fw_set_batt_temp"]),
    # Loader v3 passive SD mount-state tracking service (0 logical slots; all 6 BL sites of 0x4088C364)
    "sd_mount_state_0": (0x408791A8, FW_FUNCS["fw_sd_mount_set_state"]),
    "sd_mount_state_1": (0x408797D0, FW_FUNCS["fw_sd_mount_set_state"]),
    "sd_mount_state_2": (0x408799A8, FW_FUNCS["fw_sd_mount_set_state"]),
    "sd_mount_state_3": (0x40879A0C, FW_FUNCS["fw_sd_mount_set_state"]),
    "sd_mount_state_4": (0x40879A94, FW_FUNCS["fw_sd_mount_set_state"]),
    "sd_mount_state_5": (0x4087D8B0, FW_FUNCS["fw_sd_mount_set_state"]),
    "jpeg_kick_0":    (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
    "jpeg_kick_1":    (0x40C9C8E4, FW_FUNCS["fw_jpeg_kick"]),
    "nraw_rate_0":    (0x40D20214, FW_FUNCS["fw_nraw_rate_row"]),
    "nraw_rate_1":    (0x40D215E0, FW_FUNCS["fw_nraw_rate_row"]),
    "nraw_rate_2":    (0x40D2444C, FW_FUNCS["fw_nraw_rate_row"]),
    "og_active_0":    (0x41034D24, FW_FUNCS["fw_og_active_geom"]),
    "og_active_1":    (0x41034D4C, FW_FUNCS["fw_og_active_geom"]),
    "og_active_2":    (0x4103ECDC, FW_FUNCS["fw_og_active_geom"]),
    "og_coded_0":     (0x410354FC, FW_FUNCS["fw_og_coded_geom"]),
    "og_coded_1":     (0x41035700, FW_FUNCS["fw_og_coded_geom"]),
    "og_reduced_0":   (0x41034888, FW_FUNCS["fw_og_reduced_geom"]),
    "og_reduced_1":   (0x41034AB4, FW_FUNCS["fw_og_reduced_geom"]),
    "og_reduced_2":   (0x41035488, FW_FUNCS["fw_og_reduced_geom"]),
    "og_reduced_3":   (0x410356F0, FW_FUNCS["fw_og_reduced_geom"]),
    "og_reduced_4":   (0x410368B4, FW_FUNCS["fw_og_reduced_geom"]),
    "og_plan_0":      (0x4103B3BC, FW_FUNCS["fw_og_plan"]),
    "lv_compare":     (0x40F4F034, FW_FUNCS["fw_lv_compare"]),
    "lv_apply":       (0x40F4F3A0, FW_FUNCS["fw_lv_apply"]),
    "lv_window_0":    (0x40F01118, FW_FUNCS["fw_lv_window"]),
    "lv_window_1":    (0x40F011C8, FW_FUNCS["fw_lv_window"]),
    "lv_window_2":    (0x40F03854, FW_FUNCS["fw_lv_window"]),
    "lv_window_3":    (0x40F038CC, FW_FUNCS["fw_lv_window"]),
    "lv_mask_0":      (0x40EFEC0C, FW_FUNCS["fw_lv_mask_join"], "b_tail_regs"),
    "lv_mask_1":      (0x40EFEC34, FW_FUNCS["fw_lv_mask_join"], "b_tail_regs"),
    "avcc_sps":       (0x40CF0174, FW_FUNCS["fw_avcc_copy"]),
    "settings_save":  (0x40FE6AB8, FW_FUNCS["fw_settings_save"]),
    "lv_disp_submit": (0x402D5C28, FW_FUNCS["fw_disp_lv_submit"]),
    "lv_disp_task_submit": (0x402BF514, FW_FUNCS["fw_disp_lv_task_submit"], "b_call"),
    "pc_lv_stage0":      (0x40E5F2D4, FW_FUNCS["fw_pc_lv_stage0"]),
    "pc_still_fe_stage0": (0x40E61F98, FW_FUNCS["fw_pc_still_stage0"]),
    "pc_still_be_stage0": (0x40E75124, FW_FUNCS["fw_pc_still_stage0"]),
    "mipu_lv_s1_single": (0x40E5F74C, FW_FUNCS["fw_mipu_lv_s1_single"]),
    "mipu_lv_s1_dual":   (0x40E5F724, FW_FUNCS["fw_mipu_lv_s1_dual"]),
    "mipu_lv_s2_single": (0x40E5F8FC, FW_FUNCS["fw_mipu_lv_s2_single"]),
    "mipu_lv_s2_dual":   (0x40E5F8E0, FW_FUNCS["fw_mipu_lv_s2_dual"]),
    "mipu_still_fe_s1":  (0x40E62114, FW_FUNCS["fw_mipu_still_s1"]),
    "mipu_still_fe_s2":  (0x40E622B4, FW_FUNCS["fw_mipu_still_s2"]),
    "mipu_still_be_s1":  (0x40E7538C, FW_FUNCS["fw_mipu_still_s1"]),
    "mipu_still_be_s2":  (0x40E75544, FW_FUNCS["fw_mipu_still_s2"]),
    # Verified Still / Pre-Release Capture P1..P6b physical sites (docs/archive/raw_precapture/D0_STATIC_CLOSURE.md §4)
    "tdec_e_rel":        (0x40E765DC, FW_FUNCS["fw_tdec_e_rel_fallthrough"], "b_cond_skip", FW_FUNCS["fw_tdec_e_rel_skip"], 0xF94362E0),
    "frame_dtor_e":      (0x40E719F0, FW_FUNCS["fw_frame_dtor_e_fallthrough"], "b_cond_skip", FW_FUNCS["fw_frame_dtor_e_skip"], 0xF9436260),
    "still_reserve":     (0x40F66554, FW_FUNCS["fw_still_reserve"]),
    "file_prep_0":       (0x40E7EAE0, FW_FUNCS["fw_file_prep"]),
    "file_prep_1":       (0x40E7F104, FW_FUNCS["fw_file_prep"]),
    "file_write_0":      (0x40E70CA0, FW_FUNCS["fw_file_write"]),
    "file_write_1":      (0x40E70E84, FW_FUNCS["fw_file_write"]),
    "fe_be_handoff":     (0x40F431B8, FW_FUNCS["fw_fe_be_handoff"]),
    "precap_submit_0":   (0x40F436CC, FW_FUNCS["fw_precap_submit"]),
    "precap_submit_1":   (0x40F43774, FW_FUNCS["fw_precap_submit"]),
    # Verified IMB layout-switch guard, Wave5 bringup preemption & normal-still FE->BE handoff sites (Slots 14, 46, 48)
    "w5_bringup_0":         (0x40CFBEC8, FW_FUNCS["fw_w5_bringup"]),
    "w5_bringup_1":         (0x40D0A49C, FW_FUNCS["fw_w5_bringup"]),
    "imb_layout_check_0":   (0x4101E380, FW_FUNCS["fw_imb_layout_check"]),
    "imb_layout_check_1":   (0x40F4D48C, FW_FUNCS["fw_imb_layout_check"]),
    "still_fe_be_handoff":  (0x40F54300, FW_FUNCS["fw_fe_be_handoff"]),
    # Verified Live Photo Stage 2/3 audio preemption, DCF 100LIVE_ filter & playback bridge sites (Slots 10, 15, 18, 21, 22, 23)
    "audio_post_preempt":   (0x40C80C00, FW_FUNCS["fw_snd_mbx_audio"]),
    "dcf_dir_filter":       (0x4088719C, FW_FUNCS["fw_dcf_check_suffix"]),
    "pb_key_decode":        (0x40EA2CD0, FW_FUNCS["fw_key_decode"], "b_call"),
    "pb_info_record":       (0x4071EC38, FW_FUNCS["fw_dcf_ref_to_record"]),
    "pb_fs_open":           (0x402E3EDC, FW_FUNCS["fw_fs_rpc"]),
    "pb_fs_stat":           (0x402E427C, FW_FUNCS["fw_fs_rpc"]),
    # Verified UI Restriction / Quality Menu Hiding / LiveView HUD physical sites (Slots 37..42)
    "flag_pred_eval":    (0x403A8D98, FW_FUNCS["fw_flag_pred_fallthrough"], "b_cond_skip", FW_FUNCS["fw_flag_pred_skip"], 0xF8767B08),
    "qual_menu_hide":    (0x405EEF90, FW_FUNCS["fw_hide_row"]),
    "imenu_qual_lcd":    (0x404607EC, FW_FUNCS["fw_imenu_qual_lcd_fallthrough"], "b_cond_skip", FW_FUNCS["fw_imenu_qual_lcd_skip"], 0x7100301F),
    "imenu_qual_evf":    (0x4049A0EC, FW_FUNCS["fw_imenu_qual_evf_fallthrough"], "b_cond_skip", FW_FUNCS["fw_imenu_qual_evf_skip"], 0x7100301F),
    "lv_hud_qual_0":     (0x404DA05C, FW_FUNCS["fw_prop_get"]),
    "lv_hud_qual_1":     (0x404DA168, FW_FUNCS["fw_prop_get"]),
    "lv_hud_qual_2":     (0x404E9530, FW_FUNCS["fw_prop_get"]),
    "qual_pref_idx_0":   (0x405EDD30, FW_FUNCS["fw_qual_pref_idx"]),
    "qual_pref_idx_1":   (0x405EEF34, FW_FUNCS["fw_qual_pref_idx"]),
    # Verified LiveView HUD PNG asset lookup & ASSIST visibility physical sites (Slots 43, 44, 63)
    "png_asset_get_0":      (0x4033626C, FW_FUNCS["fw_png_asset_get"]),
    "png_asset_get_1":      (0x40336404, FW_FUNCS["fw_png_asset_get"]),
    "hud_assist_vis_set_0": (0x40434ED4, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_vis_set_1": (0x40433C2C, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_vis_set_2": (0x404347D8, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_vis_set_3": (0x404485A4, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_vis_set_4": (0x40448620, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_vis_set_5": (0x404486E8, FW_FUNCS["fw_hud_set_slot_vis"]),
    "hud_assist_slot45_commit_0": (0x40448F10, FW_FUNCS["fw_hud_slot_commit"]),
    # Verified USB/PTP debug-only physical call sites (Slots 64..67; 10 sites, 0 indirect refs)
    "ptp_lookup_0":         (0x40803F68, FW_FUNCS["fw_ptp_lookup"], "b_call"),
    "ptp_lookup_1":         (0x40805BE0, FW_FUNCS["fw_ptp_lookup"]),
    "ptp_lookup_2":         (0x40805C94, FW_FUNCS["fw_ptp_lookup"]),
    "ptp_lookup_3":         (0x40805D50, FW_FUNCS["fw_ptp_lookup"]),
    "ptp_lookup_4":         (0x40805E24, FW_FUNCS["fw_ptp_lookup"]),
    "ptp_lookup_5":         (0x40805F88, FW_FUNCS["fw_ptp_lookup"]),
    "ptp_session_open":     (0x40820F20, FW_FUNCS["fw_ptp_session"]),
    "ptp_session_clear_0":  (0x40802734, FW_FUNCS["fw_ptp_session_clear"], "b_call"),
    "ptp_session_clear_1":  (0x40802774, FW_FUNCS["fw_ptp_session_clear"]),
    "ptp_operations":       (0x4080DCB0, FW_FUNCS["fw_ptp_operations"]),
    # Verified rtos_printf / mod_log debug-only physical call sites (Slots 68..69; 2 sites, 0 indirect refs)
    "rtos_printf_log":      (0x40C053C0, FW_FUNCS["fw_rtos_log_emit"]),
    "rtos_mod_log":         (0x40C06D54, FW_FUNCS["fw_rtos_log_ts"]),
    # Verified OpenGate 6K/4K 3:2 hook sites
    "og_plan_1":        (0x4103AEB4, FW_FUNCS["fw_og_plan"], "b_call"),
    "og_plan_type_mov": (0x4103BB48, FW_FUNCS["fw_og_plan_type_mov"], "b_call"),
    "og_dims_0":        (0x4103B314, FW_FUNCS["fw_og_dims"], "bl"),
    "og_dims_1":        (0x4103B414, FW_FUNCS["fw_og_dims"], "bl"),
    "og_dims_2":        (0x4103B49C, FW_FUNCS["fw_og_dims"], "bl"),
    "og_dims_3":        (0x4103B524, FW_FUNCS["fw_og_dims"], "bl"),
    "og_dims_4":        (0x4103B5AC, FW_FUNCS["fw_og_dims"], "bl"),
    "og_sens_copy":     (0x4108ADC0, FW_FUNCS["fw_memcpy"], "bl"),
    "og_size_6k":       (0x4103D638, FW_FUNCS["fw_og_size_6k_target"], "b_tail_regs"),
    "og_size_4k":       (0x4103D6C8, FW_FUNCS["fw_og_size_4k_target"], "b_tail_regs"),
    "og_cls_0":         (0x41131808, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_1":         (0x41131C14, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_2":         (0x411370DC, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_3":         (0x4113A6D0, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_4":         (0x4113A7C4, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_5":         (0x4113A8D0, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_6":         (0x4113AD1C, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_7":         (0x41143DFC, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_8":         (0x4114417C, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_9":         (0x411443C4, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_10":        (0x411468D0, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_11":        (0x41146F0C, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_12":        (0x411470D4, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_13":        (0x411472C0, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_14":        (0x411476F0, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_15":        (0x41147918, FW_FUNCS["fw_og_classify"], "bl"),
    "og_cls_16":        (0x41147D20, FW_FUNCS["fw_og_classify"], "bl"),
    "og_budget_0":      (0x40E54C74, FW_FUNCS["fw_og_nraw_budget"], "bl"),
    "og_budget_1":      (0x40E54DE8, FW_FUNCS["fw_og_nraw_budget"], "bl"),
    "og_nraw_hdr_0":    (0x40E66FD8, FW_FUNCS["fw_og_nraw_header"], "bl"),
    "og_nraw_hdr_1":    (0x40E67040, FW_FUNCS["fw_og_nraw_header"], "bl"),
    # Verified H.265 3:2 OpenGate hook sites (--profile debug; Slots 70..77; 23 physical sites)
    "hv_resv":          (0x40E5D6D4, FW_FUNCS["fw_hv_resv"], "bl"),
    "hv_pair_0":        (0x4040B6B0, FW_FUNCS["fw_hv_pair"], "b_call"),
    "hv_pair_1":        (0x40E6B924, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_2":        (0x41024DD4, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_3":        (0x41038D2C, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_4":        (0x41038EA8, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_5":        (0x4103A3D4, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_6":        (0x4103EBA4, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_pair_7":        (0x4103EEDC, FW_FUNCS["fw_hv_pair"], "bl"),
    "hv_reg":           (0x40CC67E0, FW_FUNCS["fw_hv_writer"], "bl"),
    "hv_bld":           (0x40CC6050, FW_FUNCS["fw_hv_writer"], "bl"),
    "hv_stop":          (0x40E481E0, FW_FUNCS["fw_hv_stop_fallthrough"], "b_cond_skip", FW_FUNCS["fw_hv_stop_skip"], 0x2A1F03E2),
    "hv_ead0_0":        (0x41034770, FW_FUNCS["fw_hv_ead0"], "bl"),
    "hv_ead0_1":        (0x410350A0, FW_FUNCS["fw_hv_ead0"], "bl"),
    "hv_ead0_2":        (0x41035164, FW_FUNCS["fw_hv_ead0"], "bl"),
    "hv_ead0_3":        (0x4103556C, FW_FUNCS["fw_hv_ead0"], "bl"),
    "hv_ead0_4":        (0x410357C8, FW_FUNCS["fw_hv_ead0"], "bl"),
    "hv_eb14_0":        (0x41034FB8, FW_FUNCS["fw_hv_eb14"], "bl"),
    "hv_eb14_1":        (0x41035078, FW_FUNCS["fw_hv_eb14"], "bl"),
    "hv_rate_0":        (0x402FC99C, FW_FUNCS["fw_hv_rate"], "b_call"),
    "hv_rate_1":        (0x402FDCA8, FW_FUNCS["fw_hv_rate"], "bl"),
    "hv_rate_2":        (0x402FE454, FW_FUNCS["fw_hv_rate"], "bl"),
    "hv_rate_3":        (0x40300A58, FW_FUNCS["fw_hv_rate"], "bl"),
}

OG_PLAN_EXTRA_SITES: tuple[tuple[int, str], ...] = ((FW_HOOKS["og_plan_1"][0], "b_call"),)
OG_PLAN_TYPE_MOV_CALLEE = FW_FUNCS["fw_og_plan_type_mov"]
OG_PLAN_TYPE_MOV_SITE = FW_HOOKS["og_plan_type_mov"][0]
OG_DIMS_CALLEE = FW_FUNCS["fw_og_dims"]
OG_DIMS_SITES: tuple[int, ...] = tuple(FW_HOOKS[f"og_dims_{i}"][0] for i in range(5))
OG_SENS_MEMCPY_CALLEE = FW_FUNCS["fw_memcpy"]
OG_SENS_COPY_SITE = FW_HOOKS["og_sens_copy"][0]
OG_SIZE_6K_SITE = FW_HOOKS["og_size_6k"][0]
OG_SIZE_6K_TARGET = FW_FUNCS["fw_og_size_6k_target"]
OG_SIZE_4K_SITE = FW_HOOKS["og_size_4k"][0]
OG_SIZE_4K_TARGET = FW_FUNCS["fw_og_size_4k_target"]
OG_CLASSIFY_CALLEE = FW_FUNCS["fw_og_classify"]
OG_CLASSIFY_SITES: tuple[int, ...] = tuple(FW_HOOKS[f"og_cls_{i}"][0] for i in range(17))
OG_NRAW_BUDGET_CALLEE = FW_FUNCS["fw_og_nraw_budget"]
OG_NRAW_BUDGET_SITES: tuple[int, ...] = (FW_HOOKS["og_budget_0"][0], FW_HOOKS["og_budget_1"][0])
OG_NRAW_HEADER_CALLEE = FW_FUNCS["fw_og_nraw_header"]
OG_NRAW_HEADER_SITES: tuple[int, ...] = (FW_HOOKS["og_nraw_hdr_0"][0], FW_HOOKS["og_nraw_hdr_1"][0])

# ---------------------------------------------------------------------------
# Verified .data / .rodata / MMIO addresses grouped cleanly
# ---------------------------------------------------------------------------
FW_DATA = SimpleNamespace(
    # Setup menu -> Firmware Version page (0x2ED) handler table .data entry pointer
    FWVER_ENTRY_PTR_VA=0x0A028F1F50,  # Stock value: fw_fwver_entry (0x405B07A8)

    # Native Yes/No confirmation popup dialog (Page ID 0x021; hdr=0x80001108)
    CONFIRM_PAGE_ID=0x021,
    CONFIRM_DESC_VA=0x0A028D09B0,
    CONFIRM_EVENTS_PTR_VA=0x0A028D09C8,
    CONFIRM_STOCK_EVENTS=0x43C887C8,
    CONFIRM_ENTRY_PTR_VA=0x0A028EAD18,
    CONFIRM_YES_EVENTS_VA=0x43D1DC90,
    CONFIRM_NO_EVENTS_VA=0x43D1DE30,

    # SNOR-persisted RAM settings words (1-byte-in-4-byte; bits 0..7 stock, 8..31 patch)
    PERSIST_WORD_VA=0x0A03EA2374,   # Item 0x0F0B
    PERSIST_WORD2_VA=0x0A03EA23C8,  # Item 0x0F20 (N-RAW restore; bits 0..7 free)
    PERSIST_WORD3_VA=0x0A03EA23F8,  # Item 0x0F2C (Photo FX, LUT strength & Shutter sound)
    PERSIST_WORD4_VA=0x0A03EA2584,  # Item 0x0F4B (16-slot Photo/Video LUT)
    # Property tables read by 0x40FE9B64: group stride 0x30 (+0x18 first item, +0x1A count),
    # item stride 0x18 {u32 type, u32 size, u64 ptr, ...}; type jump table has 10 entries.
    PROP_GROUP_TABLE_VA=0x43EA1D00,
    PROP_ITEM_TABLE_VA=0x43E85920,
    PROP_TYPE_JUMP_VA=0x0A02BB3188,
    PROP_READ_U8_VA=0x40FE9C18,     # ldrb path (types 0, 1)
    PROP_READ_U32_VA=0x40FE9C08,    # ldr w path (types 3, 7, 9)

    # UI window stack (C1.20 403E6FCC -> 403F63A4), read by QEMU tooling.
    UI_STACK_PTR_VA=0x0A0341AEA8,
    SYS_PA_BASE=0x0A00000000,
    SYS_PA_LIMIT=0x0A40000000,
    SHOOT_MODE_VA=0x0A03EB4A24,
    DISP_DIRECT_CTRL=0x100,
    DISP_DIRECT_Y=0x210,

    # Photo Shooting Menu (Page ID 0x01A) & Photo Leaf Sub-page 0x0BC descriptors
    PHOTO_PAGE_VA=0x0A028D0780,
    PHOTO_ROWS_PTR_VA=0x0A028D0790,
    PHOTO_EVENTS_PTR_VA=0x0A028D0798,
    PHOTO_COUNT_VA=0x0A028D07A0,
    STOCK_PHOTO_ROWS=0x43C87158,
    STOCK_PHOTO_EVENTS=0x43C87998,
    STOCK_PHOTO_COUNT=48,
    PHOTO_ENTRY_PTR_VA=0x0A028EAA98,
    PHOTO_REFRESH_PTR_VA=0x0A028EAAB8,

    SUB_PHOTO_PAGE_ID=0x0BC,
    SUB_PHOTO_PAGE_VA=0x0A028D3A20,
    SUB_PHOTO_ENTRY_PTR_VA=0x0A028EC5F0,

    # Video Recording Menu (Page ID 0x105) & Native Sub-pages 0x111 / 0x113 / 0x114
    VIDEO_PAGE_VA=0x0A028C35D0,
    VIDEO_ROWS_PTR_VA=0x0A028C35E0,
    VIDEO_EVENTS_PTR_VA=0x0A028C35E8,
    VIDEO_COUNT_VA=0x0A028C35F0,
    STOCK_VIDEO_ROWS=0x43A953E0,
    STOCK_VIDEO_EVENTS=0x43A95BC8,
    STOCK_VIDEO_COUNT=46,

    VIDEO_ENTRY_PTR_VA=0x0A028ECF78,
    VIDEO_REFRESH_PTR_VA=0x0A028ECF98,

    VFT_PAGE_VA=0x0A028C3990,
    VFT_ROWS_PTR_VA=0x0A028C39A0,
    VFT_EVENTS_PTR_VA=0x0A028C39A8,
    VFT_COUNT_VA=0x0A028C39B0,
    STOCK_VFT_ROWS=0x43A977F8,
    STOCK_VFT_EVENTS=0x43A979B0,
    STOCK_VFT_COUNT=10,
    VFT_ENTRY_PTR_VA=0x0A028ED2E8,
    VFT_REFRESH_PTR_VA=0x0A028ED308,

    FSFR_PAGE_VA=0x0A028C3A30,
    FSFR_ROWS_PTR_VA=0x0A028C3A40,
    FSFR_EVENTS_PTR_VA=0x0A028C3A48,
    FSFR_COUNT_VA=0x0A028C3A50,
    STOCK_FSFR_ROWS=0x43A97F04,
    STOCK_FSFR_EVENTS=0x43A994D8,
    STOCK_FSFR_COUNT=127,
    FSFR_ENTRY_PTR_VA=0x0A028ED298,
    FSFR_REFRESH_PTR_VA=0x0A028ED2B8,

    # Custom Settings Unified List (Page ID 0x18A, sections a..g) & Leaf Sub-page 0x23F
    CUSTOM_LIST_PAGE_VA=0x0A028BAC50,
    CUSTOM_LIST_ROWS_PTR_VA=0x0A028BAC60,
    CUSTOM_LIST_EVENTS_PTR_VA=0x0A028BAC68,
    CUSTOM_LIST_COUNT_VA=0x0A028BAC70,
    STOCK_CUSTOM_LIST_ROWS=0x4392F040,
    STOCK_CUSTOM_LIST_EVENTS=0x43930010,
    STOCK_CUSTOM_LIST_COUNT=92,
    CUSTOM_LIST_ENTRY_PTR_VA=0x0A028EE5A8,
    CUSTOM_LIST_REFRESH_PTR_VA=0x0A028EE5C8,

    SUB_CUSTOM_PAGE_ID=0x23F,
    SUB_CUSTOM_PAGE_VA=0x0A028BE4E0,
    SUB_CUSTOM_ENTRY_PTR_VA=0x0A028EF430,

    # Setup Menu (Page ID 0x297) & Camera Sounds (0x2D5) & Setup Leaf Sub-page 0x2D7
    SETUP_PAGE_VA=0x0A028CDBC0,
    SETUP_ROWS_PTR_VA=0x0A028CDBD0,
    SETUP_EVENTS_PTR_VA=0x0A028CDBD8,
    SETUP_COUNT_VA=0x0A028CDBE0,
    STOCK_SETUP_ROWS=0x43C06E10,
    STOCK_SETUP_EVENTS=0x43C076D8,
    STOCK_SETUP_COUNT=51,
    SETUP_ENTRY_PTR_VA=0x0A028F0E70,
    SETUP_REFRESH_PTR_VA=0x0A028F0E90,

    CAMERA_SOUNDS_PAGE_VA=0x0A028CEF20,
    CAMERA_SOUNDS_ROWS_PTR_VA=0x0A028CEF30,
    CAMERA_SOUNDS_EVENTS_PTR_VA=0x0A028CEF38,
    CAMERA_SOUNDS_COUNT_VA=0x0A028CEF40,
    STOCK_CAMERA_SOUNDS_ROWS=0x43C13568,
    STOCK_CAMERA_SOUNDS_EVENTS=0x43C13670,
    STOCK_CAMERA_SOUNDS_COUNT=6,
    CAMERA_SOUNDS_ENTRY_PTR_VA=0x0A028F1668,
    CAMERA_SOUNDS_REFRESH_PTR_VA=0x0A028F1688,

    SUB_SETUP_PAGE_ID=0x2D7,
    SUB_SETUP_PAGE_VA=0x0A028CEFC0,
    SUB_SETUP_ENTRY_PTR_VA=0x0A028F16B8,

    # Legacy My Menu Add-Items (Page ID 0x3ED)
    CUSTOM_PAGE_VA=0x0A028C6230,
    CUSTOM_ROWS_PTR_VA=0x0A028C6240,
    CUSTOM_EVENTS_PTR_VA=0x0A028C6248,
    CUSTOM_COUNT_VA=0x0A028C6250,
    STOCK_CUSTOM_ROWS=0x43B15C24,
    STOCK_CUSTOM_EVENTS=0x43B15DB0,
    STOCK_CUSTOM_COUNT=9,
    CUSTOM_ENTRY_PTR_VA=0x0A028F44D0,
    CUSTOM_REFRESH_PTR_VA=0x0A028F44F0,

    SUB_PAGE_VA=0x0A028C3A80,
    SUB_ELEMENTS_VA=0x0A028C3A88,
    SUB_ITEMS_VA=0x0A028C3A90,
    SUB_EVENTS_VA=0x0A028C3A98,
    SUB_COUNT_VA=0x0A028C3AA0,
    SUB_ENTRY_PTR_VA=0x0A028ED2C0,
    STOCK_SUB_ELEMENTS=0x43A998D0,
    STOCK_SUB_ITEMS=0x43A999E0,
    STOCK_SUB_EVENTS=0x43A99A38,
    STOCK_SUB_COUNT=2,

    EVENT_TERM_CODE=1015,     # 0x3F7
    OPEN_SUBPAGE=0x114,
    OK_EVENT_CODE=690,        # 0x2B2

    # UI text / font tables
    STYLE_WORDS_VA=0x0A03423738,
    FONT_CACHE_VA=0x0A03425358,

    # ISP N-Log colour pipeline (.data)
    DATA_M1_NLOG_VA=0x0A029C68E2,
    DATA_RGB15_NLOG_VA=0x0A029C6E84,
    DATA_NLG12_NLOG_VA=0x0A029C82C0,
    DATA_M2_NLOG_VA=0x0A029CB52E,
    DATA_CPXS_VA=0x0A029CBF20,
    DATA_NODES_VA=0x0A02AD552C,

    # View Assist (.data tables for IX=0 & IX=1, plus cache invalidation word)
    DATA_VA_MAT_LCD_VA=0x0A02810BA0,
    DATA_VA_MAT_EVF_VA=0x0A02810BB8,
    DATA_VA_MAT_LCD1_VA=0x0A02810CA8,
    DATA_VA_MAT_EVF1_VA=0x0A02810CC0,
    DATA_VA_CURB_LCD_VA=0x0A02811938,
    DATA_VA_CURB_EVF_VA=0x0A028119B8,
    DATA_VA_CURB_LCD1_VA=0x0A02811E38,
    DATA_VA_CURB_EVF1_VA=0x0A02811EB8,
    VA_CB_WORD_VA=0x0A02F8DFA0,
    DISP_DRV_DIM_VA=0x0A02F8E13C,
    LV_QUEUE_VA=0x0A03069218,
    LV_RELEASE_FN=0x40E678D8,
    DISP_DRV_Y_STRIDE_VA=0x0A02F8E140,
    DISP_DRV_UV_STRIDE_VA=0x0A02F8E142,
    DISP_DRV_Y_OFF_VA=0x0A02F8E146,
    DISP_VA_STATE_VA=0x0A02F8E154,
    DISP_VA_MODE_VA=0x0A02F8E158,
    DISP_VA_HDR_VA=0x0A02F8E15C,

    # NCTG descriptor function pointer slots (.data)
    NCTG_TONE_TAG_PTR_VA=0x0A02987DB0,
    NCTG_PC_NAME_PTR_VA=0x0A02988770,

    # 29-language UI string & font style tables (.rodata)
    LANG_OFFSET_PTRS_VA=0x431F84F0,
    LANG_BLOB_PTRS_VA=0x438777C0,
    LANG_AUX_PTRS_VA=0x4388CE38,
    LANG_JP_OFFSET_TBL=0x431A2E50,
    LANG_ZH_OFFSET_TBL=0x431BA750,
    LANG_JP_BLOB=0x431F85D8,
    LANG_ZH_BLOB=0x433DA960,
    LANG_JP_AUX=0x438778A8,
    LANG_ZH_AUX=0x4387D6E0,
    LANG_FONT_STYLE_BASE=0x429A8400,
    LANG_FONT_STYLE_STRIDE=0xE8,
    LANG_FONT_STYLE_COUNT=18,
    LANG_ZH_INDEX=8,

    # Display Units (EVF=DISP0, LCD=DISP1)
    DISP0_BASE=0x15480000,
    DISP1_BASE=0x15484000,

    # Electronic Shutter Sound PCM (.rodata, DRAM buffers, runtime slots & settings)
    SHUTTER_RODATA_0=0x43E784C8,
    SHUTTER_RODATA_0_LEN=0x1E20,
    SHUTTER_RODATA_1=0x43E7A2E8,
    SHUTTER_RODATA_1_LEN=0x1E40,
    SHUTTER_DRAM_0=0x0A1C317980,
    SHUTTER_DRAM_1=0x0A1C319800,
    SHUTTER_SLOTS_VA=0x0A03A587B0,
    SHUTTER_BEEP_VOL_VA=0x0A03A586A0,
    SHUTTER_VOL_VA=0x0A03A586A4,
    SHUTTER_SND_EN_VA=0x0A03EB4EF0,      # setting 0x220A (CaptureService.c)
    SHUTTER_SND_TYPE_VA=0x0A03EA8E90,    # setting 0x02001BBA (CaptureShutterSound.c)
    SILENT_MODE_VA=0x0A03EA8E70,         # setting 0x06001BB2 (Silent mode 0=OFF, 1=ON)

    # Hardware JPEG Encoder (Still Capture Pre-Encode 3D LUT Hook)
    JPEG0_OBJ_VA=0x0A02808638,
    JPEG1_OBJ_VA=0x0A02808660,
    JPEG0_MMIO=0x15E20000,
    JPEG1_MMIO=0x15E21000,
    JPEG_KICK_SITE_0=0x40C9C89C,
    JPEG_KICK_SITE_1=0x40C9C8E4,
    JPEG_KICK_FN=0x40C0D800,

    # EXPEED 7 ISP MIPU_LV LiveView & MIPU Still Capture Color Parameter Builder Hooks
    PC_LV_STAGE0_SITE=0x40E5F2D4,
    PC_LV_STAGE0_FN=0x4102B394,
    PC_STILL_FE_STAGE0_SITE=0x40E61F98,
    PC_STILL_BE_STAGE0_SITE=0x40E75124,
    PC_STILL_STAGE0_FN=0x4102C37C,
    MIPU_LV_S1_SINGLE_SITE=0x40E5F74C,
    MIPU_LV_S1_SINGLE_FN=0x4102B80C,
    MIPU_LV_S1_DUAL_SITE=0x40E5F724,
    MIPU_LV_S1_DUAL_FN=0x4102B910,
    MIPU_LV_S2_SINGLE_SITE=0x40E5F8FC,
    MIPU_LV_S2_SINGLE_FN=0x4102BCFC,
    MIPU_LV_S2_DUAL_SITE=0x40E5F8E0,
    MIPU_LV_S2_DUAL_FN=0x4102BE14,
    MIPU_STILL_FE_S1_SITE=0x40E62114,
    MIPU_STILL_FE_S2_SITE=0x40E622B4,
    MIPU_STILL_BE_S1_SITE=0x40E7538C,
    MIPU_STILL_BE_S2_SITE=0x40E75544,
    MIPU_STILL_S1_FN=0x4102C9D4,
    MIPU_STILL_S2_FN=0x4102CC88,

    # EXPEED 7 TENC N-RAW Compression Factor Tables (.data, 9 x u32)
    TENC_FACTOR_TBL0_VA=0x0A02AF52C0,
    TENC_FACTOR_TBL1_VA=0x0A02AF5310,
    NRAW_FX_DIMS_VA=0x0A02996190,
    VIDEO_FILE_TYPE_VA=0x0A03EA2360,

    # General memory bounds & RTOS / SD debug addresses (consumed via TargetProfile)
    ROM_TEXT_BASE=0x40160000,
    ROM_TEXT_LIMIT=0x46000000,
    DRAM_BASE=0x0A00000000,
    DRAM_LIMIT=0x0A80000000,
    RTOS_MAX_TSKID_VA=0x0A02BC3488,
    RTOS_TCB_PTR_TABLE_VA=0x0A04C31110,
    SD_SLOT_INIT_DONE_VA=0x0A04A7F980,
    MOVIE_REC_STATE_VA=0x0A03D1C07C,
    SD_STATUS_OK=0x04320080,
    FS_STAT_SIZE_OFF=0x218,
    LOADER_MOUNT_GEN_OFFSET=0x990,
)

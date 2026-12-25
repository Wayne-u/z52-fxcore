#ifndef Z52_PB_BRIDGE_ADDRS_H
#define Z52_PB_BRIDGE_ADDRS_H

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) DCF index, playback UI,
 * and MoviePlay bridge addresses.
 *
 * Verified against stock eg2270_0120i0.bi (ELF64 llvm-objdump-21).
 * Pure target constants only — zero business logic.
 */

/* DCF global lock & reference lookup (C1.20).
 * Locking discipline: FW_DCF_GET_REF, FW_DCF_PUT_REF, and FW_DCF_REF_GET_PATH
 * acquire/release FW_DCF_GLOBAL_LOCK internally — never call them while holding it. */
#define FW_DCF_GLOBAL_LOCK_VA         0x408786DCULL /* void (*)(void) */
#define FW_DCF_GLOBAL_UNLOCK_VA       0x408786F8ULL /* void (*)(void) */
#define FW_DCF_GET_REF_VA             0x40875C34ULL /* void *(*)(uint32_t file_id) */
#define FW_DCF_PUT_REF_VA             0x40875DD0ULL /* void (*)(void *ref) */
#define FW_DCF_REF_GET_PATH_VA        0x40877374ULL /* const char *(*)(void *ref) -> populates ref+0x74 */

/* Stage 3A: In-memory DCF volume / directory table for cold-boot 100LIVE_ eviction
 * (verified on C1.20 ELF64 0x40878B74 / 0x40887F48 / 0x4088E534 and live Z5 II RAM). */
#define FW_DCF_VOL_PTRS_VA            0x0A04A7F970ULL /* void *vol[2]: Slot A (+0x0), Slot B (+0x8) */
#define FW_DCF_VOL_DIRTBL_OFF         0x1B7840u     /* Offset of dir_table inside vol */
#define FW_DCF_DIRTBL_MUTEX_OFF       0x4B9DCu      /* Offset of dir_table mutex (passed to LOCK/UNLOCK) */
#define FW_DCF_DIRTBL_ENTRY100_OFF    0x78u         /* dir_num=100: 100 * 0x158 - 0x85E8 = 0x78 */
#define FW_DCF_DIRENT_COUNT_OFF       0x20u         /* uint16_t file count inside dir entry */
#define FW_DCF_DIRENT_SUFFIX_OFF      0x148u        /* 5-char ASCII dir suffix (e.g. "LIVE_") */
#define FW_DCF_DIRENT_FLAGS_OFF       0x14Du        /* bit0=valid, bit1=visible, bit2=scanned, bit3=init, bit4=mtx */
#define FW_DCF_DIRENT_RESET_VA        0x408870BCULL /* void (*)(void *dirent) -> clears files & bits 0..2, keeps mtx */
#define FW_DCF_DIRTBL_CLR_BIT_VA      0x4088E534ULL /* void (*)(void *dir_table, uint32_t dir_num) */
#define FW_DCF_MUTEX_LOCK_VA          0x40D318F8ULL /* void (*)(void *mutex) */
#define FW_DCF_MUTEX_UNLOCK_VA        0x40D318E4ULL /* void (*)(void *mutex) */
#define FW_DCF_LIVE_DIR_NUM           100u

/* Stage 3C: In-memory DCF node format_mask bit 5 (0x20 = MOV) for clean borrowed-shell
 * MoviePlay without mutating any pinned dcf_ref (verified on C1.20 ELF64 0x4088060C ->
 * 0x4087AE1C -> 0x40879D00 -> 0x40887778 -> 0x40888C20). Call with FW_DCF_GLOBAL_LOCK held. */
#define FW_DCF_SLOT_PTRS_VA           0x0A04A7FEC0ULL /* void *slot[2]: Slot A (+0x0), Slot B (+0x8) */
#define FW_DCF_SLOT_MUTEX_OFF         0x222138u       /* Per-slot mutex inside slot */
#define FW_DCF_SLOT_SPAN_BYTES        0x222188u       /* Bounds span for node pointer validation */
#define FW_DCF_SLOT_LOCK_VA           0x40890CCCULL   /* void (*)(void *mtx, uint32_t 0x64, uint32_t 0x64) */
#define FW_DCF_SLOT_UNLOCK_VA         0x40890D4CULL   /* void (*)(void *mtx) */
#define FW_DCF_SLOT_FIND_DIR_VA       0x40879D00ULL   /* void *(*)(void *slot, uint32_t dir_num) */
#define FW_DCF_DIR_FIND_NODE_VA       0x40887778ULL   /* void *(*)(void *dir, uint32_t fid, void *rec) */
#define FW_DCF_NODE_FMT_MASK_OFF      0x24u           /* uint16_t member format bitmask */
#define FW_DCF_FMT_MOV_BIT            0x0020u         /* 1u << FW_DCF_EXT_MOV (5) */
#define FW_DCF_FMT_MP4_BIT            0x0080u         /* 1u << FW_DCF_EXT_MP4 (7) */

/* Nikon NCTG metadata RAM cache key (verified at 0x406C63BC / 0x406C8DC4):
 * Cleared for mov_fid before/after MoviePlay so 0x406C584C parses the real udta/NCDT
 * from LIVE####.MOV rather than serving a stale cache entry. */
#define FW_NCTG_MUTEX_VA              0x0A0472F548ULL
#define FW_NCTG_CACHE_FID_VA          0x0A0472F5E4ULL /* uint32_t cached file_id key */

/* C1.20 160-byte dcf_ref offsets used by Slot 21 (verified at 0x406C4B84 / 0x4088894C) */
#define FW_DCF_REF_FID_OFF            0x28u         /* uint32_t packed file_id (ext_type = bits[3:0]) */
#define FW_DCF_REF_REC_OFF            0x50u         /* 36-byte DCF record returned by 0x406C4B84 */
#define FW_DCF_EXT_MOV                5u            /* 0=JPG,1=HIF,2=NEF,3=TIF,4=NDF,5=MOV,6=NEV,7=MP4 */
#define FW_DCF_EXT_MP4                7u

/* Playback view / page / UI setting helpers (C1.20) */
#define FW_CURRENT_PAGE_VA            0x403E6FCCULL /* void *(*)(void) -> {u16 kind, u16 page_id} */
#define FW_UI_SETTING_GET_VA          0x403F8D44ULL /* uint32_t (*)(uint32_t id) */
#define FW_UI_SETTING_SET_VA          0x403F8D48ULL /* void (*)(uint32_t id, uint32_t val) (silent store) */
#define FW_UI_SETTING_PB_FILE_ID      0x4810u       /* Active playback DCF file_id */
#define FW_UI_SETTING_PB_RET_VIEW     0x481Bu       /* Single-image view index (0..2) restored after MoviePlay */
#define FW_PB_PAGE_LOCK_VA            0x404096F8ULL /* void (*)(uint32_t lock) */
#define FW_PB_GOTO_PAGE_EX_VA         0x403B7FA8ULL /* void (*)(uint32_t kind, uint32_t page_id) */

/* MoviePlay runtime entry & active flag (C1.20, verified at 0x4064B218..0x4064B690 & 0x4063A7F4) */
#define FW_PB_MOVIEPLAY_START_VA      0x4064B230ULL /* void (*)(void) -> reads 0x4810, starts MoviePlay */
#define FW_PB_MOVIEPLAY_ACTIVE_VA     0x0A0351E8E4ULL /* uint8_t: 1 while MoviePlay session active */

/* Playback page IDs (kind == 3, verified via 0x4062E568 & 0x40643534 event tables):
 *   - 0x05B3..0x05C4: 18 normal single-image photo playback views (None/Basic/Histogram/Data/Overview...)
 *   - 0x05C8..0x05CA & 0x05CC: movie/split single-image playback views
 *   - 0x05CD / 0x05CE / 0x05D4..0x05E2: MoviePlay & pause/trim sub-pages */
#define FW_PB_PAGE_KIND               3u
#define FW_PB_PAGE_PHOTO_SINGLE_MIN   0x05B3u
#define FW_PB_PAGE_PHOTO_SINGLE_MAX   0x05C4u
#define FW_PB_PAGE_SINGLE_MIN         0x05C8u
#define FW_PB_PAGE_SINGLE_MAX         0x05CAu
#define FW_PB_PAGE_SINGLE_ALT         0x05CCu
#define FW_PB_PAGE_MOVIE_PLAY         0x05CDu       /* Primary MoviePlay page (0x4063A800 / 0x406437B4) */
#define FW_PB_PAGE_MOVIE_PLAY_ALT     0x05CEu       /* MoviePlay alternate / overlay view */
#define FW_PB_PAGE_MOVIE_TRIM_MIN     0x05D4u       /* MoviePlay pause / edit / trim sub-pages */
#define FW_PB_PAGE_MOVIE_TRIM_MAX     0x05E2u

/* Playback App Task active handler (writable .data slot in 0x0A02850FE0[+0xE0], 0 resident slots) */
#define FW_PB_APP_ACTIVE_FN_VA        0x0A028510C0ULL /* void (*)(uint32_t msg, void *arg) */
#define FW_PB_APP_ACTIVE_ORIG_VA      0x4062E4F0ULL
#define FW_PB_APP_MSG_EXIT_0          1u
#define FW_PB_APP_MSG_KEY             3u
#define FW_PB_APP_MSG_EXIT_1          14u

/* Live UI key-manager REC ("movie") button state (disassembly 0x403F2468 + QEMU verified) */
#define FW_UI_KEY_REC_MASK_VA         0x0A0341E9EDULL /* uint8_t: bit 5 (0x20) = REC pressed */
#define FW_UI_KEY_REC_BIT             0x20u

/* FS RPC request path pointer offset (Slots 22 & 23: pb_fs_open / pb_fs_stat) */
#define FW_FS_RPC_REQ_PATH_OFF        0x20ULL

/* Wave5 MoviePlay decoder task callback, context & MOVCS_D IMPRSZ source crop in writable RAM:
 * Verified at 0x402FD00C -> 0x40C0020C ([x20+0x48]=0x402FD08C), 0x402FDA58 -> 0x40C3424C
 * (enforces arg.w/h == SPS coded w/h), and 0x40CFA2DC -> 0x40CFA5D4 -> 0x40CA4BA8
 * (hardcodes 1920x1080 IMPRSZ crop_w/h for res_class=3 at 0x0A032E19F4).
 * Wrapping the RAM callback while redirect_active aligns both Wave5 FB geometry and IMPRSZ
 * source crop to true 3:2 1280x852 (coded 1280x864) with zero resident Loader changes. */
#define FW_W5_DEC_CB_SLOT_VA          0x0A02FC5828ULL /* void (*)(uint32_t flags) */
#define FW_W5_DEC_CB_ORIG_VA          0x402FD08CULL
#define FW_W5_DEC_CTX_VA              0x0A02FC5888ULL
#define FW_W5_DEC_CTX_INIT_OFF        0x10u         /* uint8_t: bit 0 = initialized by 0x402FDBA8 */
#define FW_W5_DEC_CTX_WIDTH_OFF       0x8Cu         /* uint32_t: coded width passed to 0x40C3424C */
#define FW_W5_DEC_CTX_HEIGHT_OFF      0x90u         /* uint32_t: aligned height (16B) for FB & 0x40C3424C */
#define FW_W5_DEC_CTX_STRIDE_OFF      0xC0u         /* uint32_t: FB luma stride used at 0x402FD344 */
#define FW_MOVCS_CROP_WH_VA           0x0A032E19F4ULL /* uint16_t[2]: {crop_w, crop_h} for IMPRSZ */

/* MOVFS_P, NCTG & MoviePlay writable RAM file-ops vtables (C1.20):
 *   - FW_NCTG_VTABLE_VA (0x0A0472F560): persistent NCTG reader vtable
 *     (open=0x406C73B0, read=0x406C7498, seek=0x406C75C8) copied into FW_MOVFS_VTABLE_VA
 *     by 0x40CF8A38 -> 0x4034F608.
 *   - FW_MP_VTABLE_VA (0x0A047C0A40): persistent MoviePlay reader vtable initialized
 *     at 0x4071D8E8 (open=0x4071D96C, read=0x4071DB34, seek=0x4071DCB4).
 *   - FW_MOVFS_VTABLE_VA (0x0A032D9BB0): active MOVFS_P vtable copy.
 * Wrapping open/read/seek during active Live Photo redirect provides:
 *   1. Trailing Apple trak(mebx) moov.size trim in RAM (LIVE####.MOV)
 *   2. Virtual tail-view [mp_base .. mp_base + mp_len) slice (Android LVP_####.JPG) */
#define FW_NCTG_VTABLE_VA             0x0A0472F560ULL
#define FW_NCTG_VTABLE_OPEN_ORIG_VA   0x406C73B0ULL
#define FW_NCTG_VTABLE_CLOSE_ORIG_VA  0x406C7434ULL
#define FW_NCTG_VTABLE_READ_ORIG_VA   0x406C7498ULL
#define FW_NCTG_VTABLE_SEEK_ORIG_VA   0x406C75C8ULL
#define FW_MP_VTABLE_VA               0x0A047C0A40ULL
#define FW_MP_VTABLE_OPEN_ORIG_VA     0x4071D96CULL
#define FW_MP_VTABLE_CLOSE_ORIG_VA    0x4071DA48ULL
#define FW_MP_VTABLE_READ_ORIG_VA     0x4071DB34ULL
#define FW_MP_VTABLE_SEEK_ORIG_VA     0x4071DCB4ULL
#define FW_MOVFS_VTABLE_VA            0x0A032D9BB0ULL
#define FW_MOVFS_VTABLE_OPEN_OFF      0x00u         /* int32_t (*)(uint64_t a0, uint32_t mode) */
#define FW_MOVFS_VTABLE_READ_OFF      0x10u         /* int32_t (*)(int32_t fd, void *buf, uint32_t len, uint32_t *got) */
#define FW_MOVFS_VTABLE_SEEK_OFF      0x20u         /* int32_t (*)(int32_t fd, int64_t off, uint32_t whence) */

#endif /* Z52_PB_BRIDGE_ADDRS_H */

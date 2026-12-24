#ifndef Z52_PB_BRIDGE_ADDRS_H
#define Z52_PB_BRIDGE_ADDRS_H

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) DCF index, playback UI,
 * and MoviePlay bridge addresses.
 *
 * Verified against stock eg2270_0120i0.bi (ELF64 llvm-objdump-21).
 * Pure target constants only — zero business logic.
 */

/* DCF global lock & reference lookup (C1.20) */
#define FW_DCF_GLOBAL_LOCK_VA         0x408786DCULL /* void (*)(void) */
#define FW_DCF_GLOBAL_UNLOCK_VA       0x408786F8ULL /* void (*)(void) */
#define FW_DCF_GET_REF_VA             0x40875C34ULL /* void *(*)(uint32_t file_id) */
#define FW_DCF_PUT_REF_VA             0x40875DD0ULL /* void (*)(void *ref) */
#define FW_DCF_REF_TO_RECORD_VA       0x406C4B84ULL /* void *(*)(void *ref) */

/* Playback view / page / UI setting helpers (C1.20) */
#define FW_CURRENT_PAGE_VA            0x403E6FCCULL /* void *(*)(void) -> current page header ptr */
#define FW_CURRENT_PAGE_LIST_VA       0x0A0341AEA8ULL /* Head pointer read by FW_CURRENT_PAGE_VA */
#define FW_UI_SETTING_GET_VA          0x403F8D44ULL /* uint32_t (*)(uint32_t id) */
#define FW_UI_SETTING_SET_VA          0x403F8D48ULL /* void (*)(uint32_t id, uint32_t val) */
#define FW_PB_PAGE_LOCK_VA            0x404096F8ULL /* void (*)(uint32_t lock) */
#define FW_PB_GOTO_PAGE_VA            0x403B9D74ULL /* void (*)(uint32_t page_id) */

/* MoviePlay runtime context (C1.20) */
#define FW_MOVIEPLAY_CTX_VA           0x0A047C0AE0ULL /* [+0x00]=file_id, [+0x14]=valid, [+0x120]=info[196] */
#define FW_PB_MODE_STATE_VA           0x0A0351C65CULL /* Playback sub-mode read by 0x40649554 */

/* Playback page IDs (kind == 3) */
#define FW_PB_PAGE_KIND               3u
#define FW_PB_PAGE_SINGLE_MIN         0x05C8u
#define FW_PB_PAGE_SINGLE_MAX         0x05CAu
#define FW_PB_PAGE_MOVIE_PLAYER       0x06ECu

/* MCU key packet REC button byte offset (body[9] in fw_key_decode 0x40F068E0) */
#define FW_KEY_PKT_BYTES              124u
#define FW_KEY_PKT_REC_OFF            9u

#endif /* Z52_PB_BRIDGE_ADDRS_H */

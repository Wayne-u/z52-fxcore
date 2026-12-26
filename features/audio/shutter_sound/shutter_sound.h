#ifndef Z52_FEAT_SHUTTER_SOUND_H
#define Z52_FEAT_SHUTTER_SOUND_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_gate.h"

#define Z52_SHUTTER_MAGIC         0x5A353253u  /* "Z52S" */
#define Z52_SHUTTER_VERSION       2u

/* Shutter sound modes: 0=OFF(Stock), 1..3=Built-in, 4..16=Imported WAV slots */
#define Z52_SHUTTER_MODE_STOCK    0u  /* OFF / Stock Nikon Z5 II shutter sound */
#define Z52_SHUTTER_MODE_LEICA    1u  /* Leica M (soft damped cloth-curtain click) */
#define Z52_SHUTTER_MODE_DSLR     2u  /* Mech DSLR (crisp mirror-slap + dual-curtain) */
#define Z52_SHUTTER_MODE_FILM     3u  /* Film Click (sharp rangefinder click) */
#define Z52_SHUTTER_WAV_MIN       4u
#define Z52_SHUTTER_WAV_MAX       16u
#define Z52_SHUTTER_WAV_SLOTS     13u /* Slots 4..16 */
#define Z52_SHUTTER_MODE_MAX      Z52_SHUTTER_WAV_MAX

/* Target hardware shutter volume (1..5; 5 = maximum gain for small body speaker) */
#define Z52_SHUTTER_DEFAULT_VOL   5u
#define Z52_SHUTTER_PCM_BUF_BYTES 96000u /* Up to 500 ms @ 48 kHz 16-bit stereo */

/* Feature gate bitmask fallback (if not yet defined in runtime/z52_gate.h) */
#ifndef Z52_FEAT_SHUTTER_SOUND
#define Z52_FEAT_SHUTTER_SOUND    (1u << 9)
#endif

/*
 * Verified Nikon Z5 II (C1.20) Electronic Shutter Sound path:
 *   1. CaptureService.c (0x40F51FB0 / 0x40F406A8) checks setting 0x220A
 *      (FW_SHUTTER_SND_EN_VA = 0x0A03EB4EF0). Stock Z5 II locks this to 0
 *      because the mechanical-shutter body hides Camera Sounds rows 0..2.
 *   2. CaptureShutterSound.c (0x40F6FD5C) reads setting 0x02001BBA
 *      (FW_SHUTTER_SND_TYPE_VA = 0x0A03EA8E90, 0..4) -> sound_id (6,13,17,21,25).
 *      On Z5 II, 0x40E31BA4 only serves sound_id 0..7 (10..25 return NULL),
 *      so type must be 0 (sound_id 6 -> dynamic slot index 7 at +0x70).
 *   3. Audio Manager (0x40E2E148) checks shutter volume FW_SHUTTER_VOL_VA
 *      (0x0A03A586A4, levels 1..5; 0 = muted). Stock syncs this to Beep volume
 *      so turning Beep OFF mutes electronic shutter sound unless overridden.
 *   4. Silent mode (setting 0x06001BB2, FW_SILENT_MODE_VA = 0x0A03EA8E70)
 *      must always be respected: when silent == 1, shutter_en stays 0.
 *   5. Stock DRAM slots 8 & 9 (0x0A1C317980 / 0x0A1C319800) are Beep tones
 *      (AF/UI beeps) and are NOT overwritten; custom PCM lives in our own
 *      64B-aligned DMA-clean buffer inside Z52_STATE_RAM_VA (0x0A165Fxxxx, WB).
 */
#ifndef Z52_SHUTTER_SLOTS_VA
#define Z52_SHUTTER_SLOTS_VA      FW_SHUTTER_SLOTS_VA
#endif
#ifndef Z52_SHUTTER_SLOT_COUNT
#define Z52_SHUTTER_SLOT_COUNT    FW_SHUTTER_SLOT_COUNT
#endif
#ifndef Z52_SHUTTER_VOL_VA
#define Z52_SHUTTER_VOL_VA        FW_SHUTTER_VOL_VA
#endif
#ifndef Z52_SHUTTER_SND_EN_VA
#define Z52_SHUTTER_SND_EN_VA     FW_SHUTTER_SND_EN_VA
#endif
#ifndef Z52_SHUTTER_SND_TYPE_VA
#define Z52_SHUTTER_SND_TYPE_VA   FW_SHUTTER_SND_TYPE_VA
#endif

/* Periodic re-verify divider (~8-9 Hz at ~140 Hz tick) to survive late init / mode switches */
#define Z52_SHUTTER_VERIFY_DIV    16u

/* Dynamic audio slot descriptor (stride 0x10 at Z52_SHUTTER_SLOTS_VA) */
typedef struct z52_shutter_slot_desc {
    uint64_t ptr;       /* +0x00: PCM buffer pointer */
    uint32_t byte_len;  /* +0x08: PCM buffer byte length */
    uint32_t reserved;  /* +0x0C: padding / stock flags */
} z52_shutter_slot_desc_t;

_Static_assert(sizeof(z52_shutter_slot_desc_t) == 16u, "slot descriptor must be 16 bytes");

/* Runtime state header at Z52_RAM_SHUTTER_SOUND_VA (+0x00..+0x2F, 48 bytes; ABI-stable for z52_ctl) */
typedef struct z52_shutter_sound_state {
    uint32_t magic;            /* +0x00: Z52_SHUTTER_MAGIC (0x5A353253) */
    uint32_t version;          /* +0x04: Z52_SHUTTER_VERSION (2) */
    uint32_t mode;             /* +0x08: requested mode (0=Stock, 1=Leica M, 2=Mech DSLR, 3=Film Click) */
    uint32_t applied_mode;     /* +0x0C: currently applied mode */
    uint32_t apply_count;      /* +0x10: number of custom PCM swaps applied */
    uint32_t restore_count;    /* +0x14: number of restorations back to stock */
    uint32_t active_pcm_crc32; /* +0x18: IEEE CRC32 of active custom_pcm buffer (0 when Stock) */
    uint32_t persist_loaded;   /* +0x1C: 1 once SNOR-persisted setting has been synced */
    uint32_t persist_saves;    /* +0x20: number of SNOR save requests issued */
    uint32_t slots_backed_up;  /* +0x24: per-slot backup bitmask (bits 0..7 for non-empty stock slots) */
    uint32_t slots_redirected; /* +0x28: bitmask (bits 0..7) of redirected dynamic slots (0xFF when active) */
    uint32_t verify_div;       /* +0x2C: periodic integrity check divider counter */
} z52_shutter_sound_state_t;

/* Saved stock shutter-sound control registers (+0xB0..+0xBF, 16 bytes) */
typedef struct z52_shutter_saved_ctrl {
    uint32_t shutter_en;       /* +0x00: saved setting 0x220A */
    uint32_t shutter_type;     /* +0x04: saved setting 0x02001BBA */
    uint32_t shutter_vol;      /* +0x08: saved FW_SHUTTER_VOL_VA */
    uint32_t valid;            /* +0x0C: 1 once saved */
} z52_shutter_saved_ctrl_t;

/* Imported WAV slot metadata (36 B per slot x 13 slots = 468 B) */
typedef struct z52_shutter_wav_meta {
    uint8_t  present;
    uint8_t  reserved[3];
    char     name[24];
    char     short_name[8];
} z52_shutter_wav_meta_t;

/* Complete feature state RAM block (<= 98,304 B / 96 KiB slot) */
typedef struct z52_shutter_sound_ram {
    z52_shutter_sound_state_t state;                                /* +0x00..+0x2F (48 B) */
    z52_shutter_slot_desc_t   orig_slots[FW_SHUTTER_SLOT_COUNT];    /* +0x30..+0xAF (128 B) */
    z52_shutter_saved_ctrl_t  saved_ctrl;                           /* +0xB0..+0xBF (16 B) */
    uint8_t                   zsm_hdr_staging[64];                  /* +0xC0..+0xFF (64 B, contiguous with custom_pcm) */
    uint8_t                   custom_pcm[Z52_SHUTTER_PCM_BUF_BYTES];/* +0x100..+0x177FF (96,000 B, 64B aligned) */
    uint32_t                  wav_scanned;                          /* +0x17800: 1 once SD:/Z52/LIB/SOUND scanned */
    uint32_t                  wav_loaded_slot;                      /* +0x17804: slot (4..16) currently in custom_pcm */
    uint32_t                  active_pcm_bytes;                     /* +0x17808: active PCM byte length (<= 96,000 B) */
    uint32_t                  _pad_meta[5];                         /* +0x1780C..+0x1781F */
    z52_shutter_wav_meta_t    wav_slots[Z52_SHUTTER_WAV_SLOTS];     /* 468 B */
} z52_shutter_sound_ram_t;

_Static_assert(offsetof(z52_shutter_sound_ram_t, state) == 0x00u, "state offset");
_Static_assert(offsetof(z52_shutter_sound_ram_t, orig_slots) == 0x30u, "orig_slots offset");
_Static_assert(offsetof(z52_shutter_sound_ram_t, saved_ctrl) == 0xB0u, "saved_ctrl offset");
_Static_assert(offsetof(z52_shutter_sound_ram_t, zsm_hdr_staging) == 0xC0u, "zsm_hdr_staging offset");
_Static_assert(offsetof(z52_shutter_sound_ram_t, custom_pcm) == 0x100u, "custom_pcm must be 64B aligned & contiguous");
_Static_assert(sizeof(z52_shutter_sound_ram_t) <= 98304u, "shutter_sound RAM must fit in 98304 B");

#ifdef Z52_RAM_SHUTTER_SOUND_SIZE
_Static_assert(
    sizeof(z52_shutter_sound_ram_t) <= Z52_RAM_SHUTTER_SOUND_SIZE,
    "z52_shutter_sound_ram_t exceeds allocated RAM slot"
);
#endif

static inline volatile z52_shutter_sound_ram_t *z52_shutter_sound_ram(void) {
    return (volatile z52_shutter_sound_ram_t *)(uintptr_t)Z52_RAM_SHUTTER_SOUND_VA;
}

static inline volatile z52_shutter_sound_state_t *z52_shutter_sound_state(void) {
    return &z52_shutter_sound_ram()->state;
}

void        z52_shutter_sound_tick(void);
void        z52_shutter_sound_sync_from_persist(void);
uint32_t    z52_shutter_sound_menu_get(void);
void        z52_shutter_sound_menu_open(void);
void        z52_shutter_sound_menu_pick(uint32_t row);
uint32_t    z52_shutter_vol_menu_get(void);
void        z52_shutter_vol_menu_pick(uint32_t idx);
const char *z52_shutter_sound_menu_option_label(uint32_t row);
const char *z52_shutter_sound_menu_short_label(uint32_t idx);
uint32_t    z52_shutter_mgr_menu_get(void);
void        z52_shutter_mgr_menu_open(void);
void        z52_shutter_mgr_menu_pick(uint32_t row);
const char *z52_shutter_mgr_menu_option_label(uint32_t row);
const char *z52_shutter_mgr_menu_short_label(uint32_t idx);

#endif /* Z52_FEAT_SHUTTER_SOUND_H */

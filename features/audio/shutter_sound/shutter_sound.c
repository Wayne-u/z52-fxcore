#include "shutter_sound.h"
#include "z52_i18n.h"
#include "z52_mem.h"
#include "z52_settings.h"
#include "z52_ui_kit.h"
#include "z52_wav_io.h"
#include "shutter_pcm.h"

_Static_assert(Z52_SHUTTER_PCM_BYTES <= Z52_SHUTTER_PCM_BUF_BYTES, "Preset PCM exceeds buffer");

/* Portable write memory barrier (no-op on host unit tests, dmb ishst on AArch64) */
static inline void z52_shutter_dmb(void) {
#if defined(__aarch64__)
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __asm__ volatile("" ::: "memory");
#endif
}

/* Volatile byte copy/zero helpers (prevents compiler emitting external memcpy/memset calls) */
static void copy_u8_to_vol(volatile uint8_t *dst, const uint8_t *src, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        dst[i] = src[i];
    }
}

static void zero_u8_vol(volatile uint8_t *dst, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        dst[i] = 0u;
    }
}

/* Standard IEEE 802.3 CRC-32 (polynomial 0xEDB88320, matches Python zlib.crc32) */
static uint32_t z52_shutter_crc32_vol(volatile const uint8_t *data, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1u));
            crc = (crc >> 1u) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

static uint64_t z52_shutter_pcm_buf_va(volatile const z52_shutter_sound_ram_t *ram) {
    return (uint64_t)(uintptr_t)&ram->custom_pcm[0];
}

static void z52_shutter_sound_init_if_needed(volatile z52_shutter_sound_ram_t *ram) {
    volatile z52_shutter_sound_state_t *st = &ram->state;
    if (st->magic == Z52_SHUTTER_MAGIC) {
        return;
    }
    st->version             = Z52_SHUTTER_VERSION;
    st->mode                = Z52_SHUTTER_MODE_STOCK;
    st->applied_mode        = Z52_SHUTTER_MODE_STOCK;
    st->apply_count         = 0u;
    st->restore_count       = 0u;
    st->active_pcm_crc32    = 0u;
    st->persist_loaded      = 0u;
    st->persist_saves       = 0u;
    st->slots_backed_up     = 0u;
    st->slots_redirected    = 0u;
    st->verify_div          = 0u;
    ram->saved_ctrl.valid   = 0u;
    ram->saved_ctrl.shutter_en   = 0u;
    ram->saved_ctrl.shutter_type = 0u;
    ram->saved_ctrl.shutter_vol  = 0u;
    for (uint32_t i = 0u; i < Z52_SHUTTER_SLOT_COUNT; i++) {
        ram->orig_slots[i].ptr      = 0ULL;
        ram->orig_slots[i].byte_len = 0u;
        ram->orig_slots[i].reserved = 0u;
    }
    ram->wav_scanned     = 0u;
    ram->wav_loaded_slot = 0u;
    for (uint32_t i = 0u; i < Z52_SHUTTER_WAV_SLOTS; i++) {
        ram->wav_slots[i].present = 0u;
        ram->wav_slots[i].name[0] = '\0';
        ram->wav_slots[i].short_name[0] = '\0';
    }
    z52_shutter_dmb();
    st->magic = Z52_SHUTTER_MAGIC;
}

static void z52_shutter_scan_wav_slots(volatile z52_shutter_sound_ram_t *ram, int force) {
    if (ram->wav_scanned && !force) return;
    if (!z52_fs_is_mounted()) return;
    for (uint32_t s = Z52_SHUTTER_WAV_MIN; s <= Z52_SHUTTER_WAV_MAX; s++) {
        uint32_t idx = s - Z52_SHUTTER_WAV_MIN;
        z52_zsm_header_t hdr;
        if (z52_zsm_read_header(s, &hdr) == Z52_WAV_OK) {
            ram->wav_slots[idx].present = 1u;
            for (uint32_t k = 0u; k < 24u; k++) ram->wav_slots[idx].name[k] = hdr.name[k];
            for (uint32_t k = 0u; k < 8u; k++)  ram->wav_slots[idx].short_name[k] = hdr.short_name[k];
        } else {
            ram->wav_slots[idx].present = 0u;
            ram->wav_slots[idx].name[0] = '\0';
            ram->wav_slots[idx].short_name[0] = '\0';
        }
    }
    ram->wav_scanned = 1u;
    z52_shutter_dmb();
}

void z52_shutter_sound_sync_from_persist(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    volatile z52_shutter_sound_state_t *st = &ram->state;
    z52_shutter_sound_init_if_needed(ram);
    if (st->persist_loaded) {
        return;
    }
    uint32_t mode = Z52_SHUTTER_MODE_STOCK;
    if (z52_setting_read_shutter_sound_mode(&mode) == Z52_SETTING_STATUS_VALID) {
        st->persist_loaded = 1u;
        st->mode           = mode;
        z52_shutter_dmb();
        if (mode != Z52_SHUTTER_MODE_STOCK) {
            z52_gate_arm_from_menu();
        }
    }
}

/*
 * Lazy per-slot backup: latches any non-zero stock slot descriptor written by
 * Audio Manager (0x40E31958) that is not already our custom_pcm buffer.
 */
static void z52_shutter_sync_slot_backups(volatile z52_shutter_sound_ram_t *ram) {
    volatile const z52_shutter_slot_desc_t *hw_slots =
        (volatile const z52_shutter_slot_desc_t *)(uintptr_t)Z52_SHUTTER_SLOTS_VA;
    uint64_t pcm_va = z52_shutter_pcm_buf_va(ram);
    uint32_t mask = ram->state.slots_backed_up;
    for (uint32_t i = 0u; i < Z52_SHUTTER_SLOT_COUNT; i++) {
        uint64_t cur_ptr = hw_slots[i].ptr;
        uint32_t cur_len = hw_slots[i].byte_len;
        if (cur_ptr != 0ULL && cur_len > 0u && cur_ptr != pcm_va) {
            ram->orig_slots[i].ptr      = cur_ptr;
            ram->orig_slots[i].byte_len = cur_len;
            ram->orig_slots[i].reserved = hw_slots[i].reserved;
            mask |= (1u << i);
        }
    }
    if (mask != ram->state.slots_backed_up) {
        z52_shutter_dmb();
        ram->state.slots_backed_up = mask;
    }
}

/*
 * Redirect ALL 8 dynamic shutter slots 0..7 (including originally empty slots)
 * to our DMA-clean custom_pcm buffer in Z52_STATE_RAM_VA.
 * Sound ID 6 (used by CaptureShutterSound.c when type == 0) reads slot index 7.
 */
static void z52_shutter_redirect_dynamic_slots(volatile z52_shutter_sound_ram_t *ram) {
    volatile z52_shutter_slot_desc_t *hw_slots =
        (volatile z52_shutter_slot_desc_t *)(uintptr_t)Z52_SHUTTER_SLOTS_VA;
    uint64_t pcm_va = z52_shutter_pcm_buf_va(ram);
    uint32_t pcm_len = ram->active_pcm_bytes;
    if (pcm_len == 0u || pcm_len > Z52_SHUTTER_PCM_BUF_BYTES) {
        pcm_len = Z52_SHUTTER_PCM_BYTES;
    }
    uint32_t redir_mask = 0u;
    for (uint32_t i = 0u; i < Z52_SHUTTER_SLOT_COUNT; i++) {
        hw_slots[i].ptr      = pcm_va;
        hw_slots[i].byte_len = pcm_len;
        redir_mask |= (1u << i);
    }
    ram->state.slots_redirected = redir_mask;
    z52_shutter_dmb();
    z52_mem_dcache_clean((const void *)(uintptr_t)Z52_SHUTTER_SLOTS_VA,
                         Z52_SHUTTER_SLOT_COUNT * (uint32_t)sizeof(z52_shutter_slot_desc_t));
}

static void z52_shutter_restore_dynamic_slots(volatile z52_shutter_sound_ram_t *ram) {
    uint32_t redir_mask = ram->state.slots_redirected;
    if (redir_mask == 0u) {
        return;
    }
    uint32_t backed_mask = ram->state.slots_backed_up;
    volatile z52_shutter_slot_desc_t *hw_slots =
        (volatile z52_shutter_slot_desc_t *)(uintptr_t)Z52_SHUTTER_SLOTS_VA;
    for (uint32_t i = 0u; i < Z52_SHUTTER_SLOT_COUNT; i++) {
        if (((redir_mask >> i) & 1u) == 0u) {
            continue;
        }
        if ((backed_mask >> i) & 1u) {
            hw_slots[i].ptr      = ram->orig_slots[i].ptr;
            hw_slots[i].byte_len = ram->orig_slots[i].byte_len;
        } else {
            hw_slots[i].ptr      = 0ULL;
            hw_slots[i].byte_len = 0u;
        }
    }
    ram->state.slots_redirected = 0u;
    z52_shutter_dmb();
    z52_mem_dcache_clean((const void *)(uintptr_t)Z52_SHUTTER_SLOTS_VA,
                         Z52_SHUTTER_SLOT_COUNT * (uint32_t)sizeof(z52_shutter_slot_desc_t));
}

/*
 * Sync stock CaptureService / CaptureShutterSound / Audio Manager controls:
 *   - Always respect Silent mode (0x06001BB2): if silent == 1, keep 0x220A == 0.
 *   - When silent == 0 and custom mode active:
 *       * Set 0x220A (shutter_en)   = 1 so CaptureService triggers playback.
 *       * Set 0x02001BBA (type)     = 0 so CaptureShutterSound selects sound_id 6.
 *       * If shutter_vol (0x86A4) is 0 or >5 (e.g., Beep OFF), set default vol 4.
 */
static void z52_shutter_sync_fw_controls(volatile z52_shutter_sound_ram_t *ram) {
    volatile uint32_t *p_en   = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_SND_EN_VA;
    volatile uint32_t *p_type = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_SND_TYPE_VA;
    volatile uint32_t *p_vol  = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_VOL_VA;
    volatile const uint32_t *p_silent = (volatile const uint32_t *)(uintptr_t)Z52_SILENT_MODE_VA;

    if (!ram->saved_ctrl.valid) {
        ram->saved_ctrl.shutter_en   = *p_en;
        ram->saved_ctrl.shutter_type = *p_type;
        ram->saved_ctrl.shutter_vol  = *p_vol;
        z52_shutter_dmb();
        ram->saved_ctrl.valid = 1u;
    }

    if (*p_silent == 1u) {
        if (*p_en != 0u) {
            *p_en = 0u;
            z52_shutter_dmb();
        }
        return;
    }

    if (*p_en != 1u) {
        *p_en = 1u;
    }
    if (*p_type != 0u) {
        *p_type = 0u;
    }
    if (*p_vol != Z52_SHUTTER_DEFAULT_VOL) {
        *p_vol = Z52_SHUTTER_DEFAULT_VOL;
    }
    z52_shutter_dmb();
}

static void z52_shutter_restore_fw_controls(volatile z52_shutter_sound_ram_t *ram) {
    if (!ram->saved_ctrl.valid) {
        return;
    }
    volatile uint32_t *p_en   = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_SND_EN_VA;
    volatile uint32_t *p_type = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_SND_TYPE_VA;
    volatile uint32_t *p_vol  = (volatile uint32_t *)(uintptr_t)Z52_SHUTTER_VOL_VA;

    *p_en   = ram->saved_ctrl.shutter_en;
    *p_type = ram->saved_ctrl.shutter_type;
    *p_vol  = ram->saved_ctrl.shutter_vol;
    ram->saved_ctrl.valid = 0u;
    z52_shutter_dmb();
}

/*
 * Fast integrity check: returns 1 if custom_pcm was corrupted OR any dynamic
 * shutter slot 0..7 was reverted by late Audio Manager init (0x40E31958).
 */
static int z52_shutter_needs_reapply(volatile const z52_shutter_sound_ram_t *ram, uint32_t mode) {
    if (mode >= Z52_SHUTTER_MODE_LEICA && mode <= Z52_SHUTTER_MODE_FILM) {
        static const uint32_t k_probe_offs[8] = {
            0u, 64u, 512u, 1536u, 3072u, 4608u, 6144u, 7680u,
        };
        const uint8_t *pcm = k_z52_shutter_presets[mode - 1u];
        volatile const uint8_t *buf = &ram->custom_pcm[0];

        for (uint32_t k = 0u; k < 8u; k++) {
            uint32_t off = k_probe_offs[k];
            uint32_t exp = (uint32_t)pcm[off] |
                           ((uint32_t)pcm[off + 1u] << 8u) |
                           ((uint32_t)pcm[off + 2u] << 16u) |
                           ((uint32_t)pcm[off + 3u] << 24u);
            uint32_t got = *(volatile const uint32_t *)(uintptr_t)(buf + off);
            if (got != exp) {
                return 1;
            }
        }
    } else if (ram->wav_loaded_slot != mode) {
        return 1;
    }

    volatile const z52_shutter_slot_desc_t *hw_slots =
        (volatile const z52_shutter_slot_desc_t *)(uintptr_t)Z52_SHUTTER_SLOTS_VA;
    uint64_t pcm_va = z52_shutter_pcm_buf_va(ram);
    uint32_t redir_mask = ram->state.slots_redirected;
    uint32_t expected_len = ram->active_pcm_bytes ? ram->active_pcm_bytes : Z52_SHUTTER_PCM_BYTES;
    for (uint32_t i = 0u; i < Z52_SHUTTER_SLOT_COUNT; i++) {
        if (hw_slots[i].ptr != pcm_va ||
            hw_slots[i].byte_len != expected_len ||
            ((redir_mask >> i) & 1u) == 0u) {
            return 1;
        }
    }
    return 0;
}

static int z52_shutter_apply_mode(volatile z52_shutter_sound_ram_t *ram, uint32_t mode) {
    uint32_t pcm_bytes = Z52_SHUTTER_PCM_BYTES;
    if (mode >= Z52_SHUTTER_MODE_LEICA && mode <= Z52_SHUTTER_MODE_FILM) {
        const uint8_t *pcm = k_z52_shutter_presets[mode - 1u];
        copy_u8_to_vol(&ram->custom_pcm[0], pcm, Z52_SHUTTER_PCM_BYTES);
        ram->wav_loaded_slot = 0u;
    } else if (mode >= Z52_SHUTTER_WAV_MIN && mode <= Z52_SHUTTER_WAV_MAX) {
        if (z52_zsm_load_slot(mode, (uint8_t *)(uintptr_t)&ram->zsm_hdr_staging[0], &pcm_bytes, NULL) != Z52_WAV_OK) {
            return 0;
        }
        ram->wav_loaded_slot = mode;
    } else {
        return 0;
    }
    ram->active_pcm_bytes = pcm_bytes;

    /* 1. Clean D-cache for DMA-safe playback */
    z52_mem_dcache_clean((const void *)(uintptr_t)&ram->custom_pcm[0], pcm_bytes);

    /* 2. Back up any non-empty stock slots & redirect all 8 dynamic slots 0..7 */
    z52_shutter_sync_slot_backups(ram);
    z52_shutter_redirect_dynamic_slots(ram);

    /* 3. Enable stock electronic shutter sound trigger & volume (respecting Silent mode) */
    z52_shutter_sync_fw_controls(ram);

    ram->state.active_pcm_crc32 = z52_shutter_crc32_vol(&ram->custom_pcm[0], pcm_bytes);
    return 1;
}

static void z52_shutter_restore_stock(volatile z52_shutter_sound_ram_t *ram) {
    /* 1. Restore original dynamic slots 0..7 pointers & lengths */
    z52_shutter_restore_dynamic_slots(ram);

    /* 2. Restore stock shutter_en / shutter_type / shutter_vol */
    z52_shutter_restore_fw_controls(ram);

    /* 3. Clear our custom PCM buffer */
    uint32_t clear_len = ram->active_pcm_bytes ? ram->active_pcm_bytes : Z52_SHUTTER_PCM_BYTES;
    if (clear_len > Z52_SHUTTER_PCM_BUF_BYTES) clear_len = Z52_SHUTTER_PCM_BUF_BYTES;
    zero_u8_vol(&ram->custom_pcm[0], clear_len);
    ram->active_pcm_bytes = 0u;
    ram->state.active_pcm_crc32 = 0u;
}

void z52_shutter_sound_tick(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    volatile z52_shutter_sound_state_t *st = &ram->state;

    z52_shutter_sound_init_if_needed(ram);
    z52_shutter_sound_sync_from_persist();

    uint32_t target = Z52_SHUTTER_MODE_STOCK;
    z52_ui_ensure_asset_dirs(1u << 2, "IMPORT\\SOUND", "Z52\\LIB\\SOUND");

    if (z52_feature_enabled(Z52_FEAT_SHUTTER_SOUND)) {
        uint32_t req = st->mode;
        if (req >= Z52_SHUTTER_MODE_LEICA && req <= Z52_SHUTTER_MODE_MAX) {
            target = req;
        }
    }

    if (target != st->applied_mode) {
        if (target == Z52_SHUTTER_MODE_STOCK) {
            z52_shutter_restore_stock(ram);
            ram->wav_loaded_slot = 0u;
            st->applied_mode = Z52_SHUTTER_MODE_STOCK;
            st->restore_count++;
        } else if (target >= Z52_SHUTTER_WAV_MIN && z52_fs_is_recording_active()) {
            /* Defer SD .ZSM load until movie recording stops. */
        } else if (z52_shutter_apply_mode(ram, target)) {
            st->applied_mode = target;
            st->apply_count++;
        }
        st->verify_div = 0u;
        z52_shutter_dmb();
    } else if (target != Z52_SHUTTER_MODE_STOCK) {
        /* Periodically check whether Audio Manager / mode switches reverted slots or controls */
        uint32_t div = st->verify_div + 1u;
        if (div >= Z52_SHUTTER_VERIFY_DIV) {
            st->verify_div = 0u;
            if (z52_shutter_needs_reapply(ram, target)) {
                if (z52_shutter_apply_mode(ram, target)) {
                    st->apply_count++;
                    z52_shutter_dmb();
                }
            } else {
                z52_shutter_sync_fw_controls(ram);
            }
        } else {
            st->verify_div = div;
        }
    }
}

/* ---- 16-slot selector & Asset Manager callbacks ---- */

static void z52_shutter_select_mode(uint32_t mode) {
    if (mode > Z52_SHUTTER_MODE_MAX) {
        mode = Z52_SHUTTER_MODE_STOCK;
    }
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    volatile z52_shutter_sound_state_t *st = &ram->state;
    if (st->magic != Z52_SHUTTER_MAGIC) {
        z52_shutter_sound_tick();
    }
    /* Ignore empty WAV slot selection */
    if (mode >= Z52_SHUTTER_WAV_MIN) {
        z52_shutter_scan_wav_slots(ram, 0);
        if (!ram->wav_slots[mode - Z52_SHUTTER_WAV_MIN].present) {
            return;
        }
    }
    st->persist_loaded = 1u;
    st->mode           = mode;
    z52_shutter_dmb();

    if (mode != Z52_SHUTTER_MODE_STOCK) {
        z52_gate_arm_from_menu();
    }
    (void)z52_setting_set_shutter_sound_mode(mode);
    st->persist_saves++;
    z52_shutter_sound_tick();
}

static uint32_t shutter_pager_get_active(void) {
    z52_shutter_sound_sync_from_persist();
    volatile z52_shutter_sound_state_t *st = z52_shutter_sound_state();
    if (st->magic != Z52_SHUTTER_MAGIC) return Z52_SHUTTER_MODE_STOCK;
    uint32_t m = st->mode;
    return (m <= Z52_SHUTTER_MODE_MAX) ? m : Z52_SHUTTER_MODE_STOCK;
}

static void shutter_pager_format_item(uint32_t item_idx, char *out, uint32_t cap) {
    if (item_idx == 0u) {
        z52_ui_strlcpy(out, (z52_ui_effective_lang() == FW_LANG_ZH) ? "关闭" : "OFF", cap);
        return;
    }
    if (item_idx == 1u) { z52_ui_strlcpy(out, "01: Leica M", cap); return; }
    if (item_idx == 2u) {
        z52_ui_strlcpy(out, (z52_ui_effective_lang() == FW_LANG_ZH) ? "02: 机械单反" : "02: Mech DSLR", cap);
        return;
    }
    if (item_idx == 3u) { z52_ui_strlcpy(out, "03: Film Click", cap); return; }
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    char num[8];
    z52_ui_fmt_u32(num, sizeof(num), item_idx, 2u);
    z52_ui_strlcpy(out, num, cap);
    z52_ui_strlcat(out, ": ", cap);
    if (item_idx >= Z52_SHUTTER_WAV_MIN && item_idx <= Z52_SHUTTER_WAV_MAX) {
        uint32_t idx = item_idx - Z52_SHUTTER_WAV_MIN;
        if (ram->wav_slots[idx].present && ram->wav_slots[idx].name[0] != '\0') {
            char tmp[24];
            for (uint32_t k = 0u; k < 24u; k++) tmp[k] = ram->wav_slots[idx].name[k];
            tmp[23] = '\0';
            z52_ui_strlcat(out, tmp, cap);
            return;
        }
    }
    out[0] = 0;
}

static const z52_ui_pager_desc_t k_shutter_pager = {
    .total_items = Z52_SHUTTER_MODE_MAX + 1u,
    .get_active  = shutter_pager_get_active,
    .on_select   = z52_shutter_select_mode,
    .format_item = shutter_pager_format_item,
};

uint32_t z52_shutter_sound_menu_get(void) {
    uint32_t m = shutter_pager_get_active();
    return m;
}

void z52_shutter_sound_menu_open(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    z52_shutter_sound_init_if_needed(ram);
    z52_shutter_scan_wav_slots(ram, 1);
    z52_ui_pager_open(&k_shutter_pager);
}

void z52_shutter_sound_menu_pick(uint32_t row) {
    z52_ui_pager_pick(&k_shutter_pager, row);
}

const char *z52_shutter_sound_menu_option_label(uint32_t row) {
    return z52_ui_pager_row_label(&k_shutter_pager, row);
}

const char *z52_shutter_sound_menu_short_label(uint32_t idx) {
    (void)idx;
    uint32_t m = shutter_pager_get_active();
    if (m == 0u) return (z52_ui_effective_lang() == FW_LANG_ZH) ? "关" : "OFF";
    if (m == 1u) return "Leica";
    if (m == 2u) return (z52_ui_effective_lang() == FW_LANG_ZH) ? "单反" : "DSLR";
    if (m == 3u) return "Film";
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    z52_shutter_scan_wav_slots(ram, 0);
    if (m >= Z52_SHUTTER_WAV_MIN && m <= Z52_SHUTTER_WAV_MAX) {
        uint32_t widx = m - Z52_SHUTTER_WAV_MIN;
        if (ram->wav_slots[widx].present && ram->wav_slots[widx].short_name[0] != '\0') {
            return (const char *)(uintptr_t)&ram->wav_slots[widx].short_name[0];
        }
    }
    return "WAV";
}

/* ---- Asset Manager descriptor for "Import shutter WAV" ---- */

static int shutter_mgr_get_slot_info(uint32_t slot, char *name_out, uint32_t name_cap) {
    if (slot < Z52_SHUTTER_WAV_MIN || slot > Z52_SHUTTER_WAV_MAX) return 0;
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    z52_shutter_sound_init_if_needed(ram);
    if (!ram->wav_scanned && !z52_fs_is_recording_active()) {
        z52_shutter_scan_wav_slots(ram, 0);
    }
    uint32_t idx = slot - Z52_SHUTTER_WAV_MIN;
    if (!ram->wav_slots[idx].present) return 0;
    if (name_out && name_cap > 0u) {
        uint32_t k = 0u;
        while (k + 1u < name_cap && k < 24u && ram->wav_slots[idx].name[k] != '\0') {
            name_out[k] = ram->wav_slots[idx].name[k];
            k++;
        }
        name_out[k] = '\0';
    }
    return 1;
}

static int32_t shutter_mgr_import_file(const z52_fs_dir_item_t *item, char drive, uint32_t slot, uint32_t option) {
    (void)option;
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    z52_shutter_sound_init_if_needed(ram);
    /* Staging uses zsm_hdr_staging + custom_pcm; force reload on next tick if active */
    ram->wav_loaded_slot = 0u;
    if (ram->state.applied_mode != Z52_SHUTTER_MODE_STOCK) {
        ram->state.applied_mode = Z52_SHUTTER_MODE_STOCK;
    }
    char name[24], sname[8];
    int32_t rc = z52_wav_import_to_slot(
        item, drive, slot,
        (uint8_t *)(uintptr_t)&ram->zsm_hdr_staging[0],
        name, sizeof(name), sname, sizeof(sname));
    if (rc == Z52_WAV_OK && slot >= Z52_SHUTTER_WAV_MIN && slot <= Z52_SHUTTER_WAV_MAX) {
        uint32_t idx = slot - Z52_SHUTTER_WAV_MIN;
        ram->wav_slots[idx].present = 1u;
        for (uint32_t k = 0u; k < 24u; k++) ram->wav_slots[idx].name[k] = name[k];
        for (uint32_t k = 0u; k < 8u; k++)  ram->wav_slots[idx].short_name[k] = sname[k];
        z52_shutter_dmb();
    }
    return rc;
}

static int32_t shutter_mgr_delete_slot(uint32_t slot) {
    if (slot < Z52_SHUTTER_WAV_MIN || slot > Z52_SHUTTER_WAV_MAX) return -1;
    int32_t rc = z52_zsm_delete_slot(slot);
    if (rc != 0) return rc;
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    uint32_t idx = slot - Z52_SHUTTER_WAV_MIN;
    ram->wav_slots[idx].present = 0u;
    ram->wav_slots[idx].name[0] = '\0';
    ram->wav_slots[idx].short_name[0] = '\0';
    if (ram->state.mode == slot) {
        z52_shutter_select_mode(Z52_SHUTTER_MODE_STOCK);
    }
    return rc;
}

static void shutter_mgr_prepare(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    z52_shutter_sound_init_if_needed(ram);
    z52_shutter_scan_wav_slots(ram, 1);
}

const z52_asset_mgr_desc_t z52_shutter_mgr_desc = {
    .import_dir    = "IMPORT\\SOUND",
    .ext_filter    = ".wav",
    .slot_min      = Z52_SHUTTER_WAV_MIN,
    .slot_max      = Z52_SHUTTER_WAV_MAX,
    .get_slot_info = shutter_mgr_get_slot_info,
    .import_file   = shutter_mgr_import_file,
    .delete_slot   = shutter_mgr_delete_slot,
    .on_prepare    = shutter_mgr_prepare,
};

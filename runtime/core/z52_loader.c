#include "z52_loader.h"
#include "z52_fs.h"
#include "z52_gate.h"
#include "z52_persist.h"

/* Generated sparse logical slot table is MANDATORY for building the resident loader.
 * Never fall back to allowing all 128 IDs if the generated header is absent or malformed. */
#include "z52_loader_slots_gen.h"

#ifndef Z52_LOADER_SLOTS_GEN_H
#  error "gen/z52_loader_slots_gen.h is required to build runtime/core/z52_loader.c"
#endif
#ifndef Z52_LOADER_VALID_SLOT_MASK_LO
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_VALID_SLOT_MASK_LO"
#endif
#ifndef Z52_LOADER_VALID_SLOT_MASK_HI
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_VALID_SLOT_MASK_HI"
#endif
#ifndef Z52_LOADER_BEFORE_ONLY_MASK_LO
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_BEFORE_ONLY_MASK_LO"
#endif
#ifndef Z52_LOADER_BEFORE_ONLY_MASK_HI
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_BEFORE_ONLY_MASK_HI"
#endif
#ifndef Z52_LOADER_ACTIVE_SLOT_COUNT
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_ACTIVE_SLOT_COUNT"
#endif

_Static_assert(Z52_LOADER_ACTIVE_SLOT_COUNT > 0u &&
               Z52_LOADER_ACTIVE_SLOT_COUNT <= Z52_LOADER_MAX_SLOTS,
               "Z52_LOADER_ACTIVE_SLOT_COUNT out of bounds");
_Static_assert((Z52_LOADER_VALID_SLOT_MASK_LO | Z52_LOADER_VALID_SLOT_MASK_HI) != 0ULL,
               "Z52_LOADER_VALID_SLOT_MASK cannot be zero");
_Static_assert((Z52_LOADER_BEFORE_ONLY_MASK_LO & ~Z52_LOADER_VALID_SLOT_MASK_LO) == 0ULL &&
               (Z52_LOADER_BEFORE_ONLY_MASK_HI & ~Z52_LOADER_VALID_SLOT_MASK_HI) == 0ULL,
               "Z52_LOADER_BEFORE_ONLY_MASK must be a subset of Z52_LOADER_VALID_SLOT_MASK");

/* Build-time patched .rodata loader_id (strictly non-zero in built eg2270_loader.bi). */
#ifndef Z52_LOADER_ID_VALUE
#define Z52_LOADER_ID_VALUE 0u
#endif
__attribute__((used, aligned(4)))
const volatile uint32_t z52_loader_id_const = Z52_LOADER_ID_VALUE;

/* Build-time profile & capabilities in .rodata (release=0 default, debug=1). */
#ifndef Z52_LOADER_PROFILE_VALUE
#define Z52_LOADER_PROFILE_VALUE Z52_LOADER_PROFILE_RELEASE
#endif
#ifndef Z52_LOADER_CAPS_VALUE
#define Z52_LOADER_CAPS_VALUE (Z52_LOADER_CAP_SINGLE_ENTRY | Z52_LOADER_CAP_MOUNT_GEN)
#endif
__attribute__((used, aligned(4)))
const volatile uint32_t z52_loader_profile_const = Z52_LOADER_PROFILE_VALUE;
__attribute__((used, aligned(4)))
const volatile uint32_t z52_loader_caps_const = Z52_LOADER_CAPS_VALUE;

/* Probe timing (z52_gate_poll runs at ~140 Hz in LiveView on 0x41013668 only) */
#define Z52_LOADER_START_TICKS          210u  /* ~1.5 s after boot (let stock card-init & UI settle) */
#define Z52_LOADER_RETRY_TICKS          70u   /* retry every ~0.5 s */
#define Z52_LOADER_TIMEOUT_TICKS        4200u /* ~30 s timeout */
#define Z52_LOADER_NO_FILE_MAX_RETRIES  10u   /* ~5 s grace after mount (VFS lag / dual-slot race) */
#define Z52_LOADER_READ_ERR_MAX_RETRIES 6u    /* ~3 s grace for transient card-busy read errors */

static inline z52_loader_ram_t *loader_ram(void) {
    return (z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
}

static inline int loader_slot_is_valid(uint32_t slot_id) {
    if (slot_id >= Z52_LOADER_MAX_SLOTS) {
        return 0;
    }
    uint64_t word = (slot_id < 64u) ? Z52_LOADER_VALID_SLOT_MASK_LO : Z52_LOADER_VALID_SLOT_MASK_HI;
    return ((word >> (slot_id & 63u)) & 1ULL) != 0ULL;
}

static inline int loader_slot_is_before_only(uint32_t slot_id) {
    if (slot_id >= Z52_LOADER_MAX_SLOTS) {
        return 0;
    }
    uint64_t word = (slot_id < 64u) ? Z52_LOADER_BEFORE_ONLY_MASK_LO : Z52_LOADER_BEFORE_ONLY_MASK_HI;
    return ((word >> (slot_id & 63u)) & 1ULL) != 0ULL;
}

/*
 * Passive SD mount-state tracking service (0 logical slots; intercepts all 6 BL sites of
 * fw_sd_mount_set_state @ 0x4088C364 in the single-threaded storage management RTOS task).
 *
 * Invariant:
 *   - Odd  mount_gen[slot] (1, 3, 5, ...) => slot is currently mounted (state == 4).
 *   - Even mount_gen[slot] (0, 2, 4, ...) => slot is unmounted / transitioning.
 *   - Never invokes any patch callback or FS I/O; 100% stock passthrough even when loaded=0.
 */
void z52_loader_sd_mount_trampoline(void *mount_obj, uint32_t new_state) {
    z52_loader_ram_t *ram = loader_ram();
    uint32_t slot = 2u;
    if (mount_obj) {
        slot = *(const volatile uint32_t *)mount_obj;
    }

    if (slot < 2u && new_state != 4u) {
        uint32_t g = __atomic_load_n(&ram->mount_gen[slot], __ATOMIC_RELAXED);
        if ((g & 1u) != 0u) {
            uint32_t next_even = g + 1u;
            if (next_even == 0u) {
                next_even = 2u;
            }
            __atomic_store_n(&ram->mount_gen[slot], next_even, __ATOMIC_RELEASE);
            uint32_t mask = __atomic_load_n(&ram->mounted_mask, __ATOMIC_RELAXED) & ~(1u << slot);
            __atomic_store_n(&ram->mounted_mask, mask, __ATOMIC_RELEASE);
            __asm__ volatile("dmb ishst" ::: "memory");
        }
    }

    fw_sd_mount_set_state(mount_obj, new_state);

    if (slot < 2u && new_state == 4u) {
        uint32_t g = __atomic_load_n(&ram->mount_gen[slot], __ATOMIC_RELAXED);
        if ((g & 1u) == 0u) {
            uint32_t next_odd = g + 1u;
            __atomic_store_n(&ram->mount_gen[slot], next_odd, __ATOMIC_RELEASE);
            uint32_t mask = __atomic_load_n(&ram->mounted_mask, __ATOMIC_RELAXED) | (1u << slot);
            __atomic_store_n(&ram->mounted_mask, mask, __ATOMIC_RELEASE);
            __asm__ volatile("dmb ishst" ::: "memory");
        }
    }
}

/* Strong override of z52_fs.c weak hook for physical slots 0 ('A') and 1 ('B'). */
uint32_t z52_loader_get_mount_gen(uint32_t slot) {
    if (slot >= 2u) {
        return 0u;
    }
    return __atomic_load_n(&loader_ram()->mount_gen[slot], __ATOMIC_ACQUIRE);
}

/* IEEE 802.3 CRC32 (compact nibble-free bitwise loop: zero 1 KB LUT bloat in loader) */
static uint32_t crc32_update(uint32_t crc, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return crc;
}

/*
 * ARMv8-A SMP dual-view W^X cache coherency:
 *   Clean D-cache to PoU over [va_rw, va_rw + len), then broadcast
 *   Inner-Shareable I-cache invalidation across all 4 Cortex-A53 cores.
 */
static void z52_sync_icache_alias(uintptr_t va_rw, uint32_t len) {
    uint64_t ctr = 0ULL;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uintptr_t dline = (uintptr_t)4u << ((ctr >> 16) & 0xFu);
    if (dline == 0u) dline = 64u;

    uintptr_t p   = va_rw & ~(dline - 1u);
    uintptr_t end = va_rw + (uintptr_t)len;
    while (p < end) {
        __asm__ volatile("dc cvau, %0" :: "r"(p) : "memory");
        p += dline;
    }
    __asm__ volatile(
        "dsb ish\n"
        "ic ialluis\n"
        "dsb ish\n"
        "isb\n"
        ::: "memory"
    );
}

static void loader_clear_registrations(z52_loader_ram_t *ram) {
    __atomic_store_n(&ram->st.loaded, 0u, __ATOMIC_RELEASE);
    __asm__ volatile("dmb ishst" ::: "memory");

    ram->st.source           = Z52_LOADER_SRC_NONE;
    ram->st.patch_crc32      = 0u;
    ram->st.patch_size       = 0u;
    ram->st.feature_mask     = 0u;
    ram->st.tick_count       = 0u;
    ram->st.hook_count       = 0u;
    ram->patch_mount_gen     = 0u;
    ram->patch_drive         = 0u;
    ram->api.patch_mount_gen = 0u;
    ram->api.patch_drive     = 0u;

    for (uint32_t i = 0u; i < Z52_LOADER_MAX_TICKS; i++) {
        ram->ticks[i] = NULL;
    }
    for (uint32_t s = 0u; s < Z52_LOADER_MAX_SLOTS; s++) {
        ram->hooks[s][0] = NULL;
        ram->hooks[s][1] = NULL;
    }
    __asm__ volatile("dmb ishst" ::: "memory");
}

/*
 * Initialize Loader RAM fields on first tick/call WITHOUT clobbering mount_gen[2] or
 * mounted_mask (which may already have been updated by the storage task via
 * z52_loader_sd_mount_trampoline before the first periodic tick runs).
 */
static void loader_init_ram_if_needed(z52_loader_ram_t *ram) {
    if (ram->st.magic == Z52_LOADER_MAGIC) {
        return;
    }
    uint8_t *st_raw = (uint8_t *)&ram->st;
    for (uint32_t i = 0u; i < sizeof(z52_loader_state_t); i++) {
        st_raw[i] = 0u;
    }
    for (uint32_t i = 0u; i < Z52_LOADER_MAX_TICKS; i++) {
        ram->ticks[i] = NULL;
    }
    for (uint32_t s = 0u; s < Z52_LOADER_MAX_SLOTS; s++) {
        ram->hooks[s][0] = NULL;
        ram->hooks[s][1] = NULL;
    }
    uint8_t *api_raw = (uint8_t *)&ram->api;
    for (uint32_t i = 0u; i < sizeof(z52_loader_api_t); i++) {
        api_raw[i] = 0u;
    }
    ram->no_file_retries   = 0u;
    ram->read_err_retries  = 0u;
    ram->load_in_progress  = 0u;
    ram->last_probe_gen[0] = 0u;
    ram->last_probe_gen[1] = 0u;
    ram->patch_mount_gen   = 0u;
    ram->patch_drive       = 0u;
    ram->qsd_probe_gen     = 0u;
    ram->reserved_tail     = 0u;

    uint32_t lid  = z52_loader_id_const;
    uint32_t prof = z52_loader_profile_const;
    uint32_t caps = z52_loader_caps_const;

    ram->st.abi_version  = Z52_LOADER_ABI_VERSION;
    ram->st.profile      = prof;
    ram->st.last_status  = Z52_LOADER_ST_IDLE;
    ram->st.loader_id    = lid;
    ram->st.active_slots = Z52_LOADER_ACTIVE_SLOT_COUNT;

    ram->api.abi_version         = Z52_LOADER_ABI_VERSION;
    ram->api.struct_size         = (uint32_t)sizeof(z52_loader_api_t);
    ram->api.loader_id           = lid;
    ram->api.hook_slot_count     = Z52_LOADER_ACTIVE_SLOT_COUNT;
    ram->api.capabilities        = caps;
    ram->api.profile             = prof;
    ram->api.patch_mount_gen     = 0u;
    ram->api.patch_drive         = 0u;
    ram->api.slot_valid_mask[0]  = Z52_LOADER_VALID_SLOT_MASK_LO;
    ram->api.slot_valid_mask[1]  = Z52_LOADER_VALID_SLOT_MASK_HI;
    ram->api.before_only_mask[0] = Z52_LOADER_BEFORE_ONLY_MASK_LO;
    ram->api.before_only_mask[1] = Z52_LOADER_BEFORE_ONLY_MASK_HI;
    ram->api.register_tick       = z52_loader_register_tick;
    ram->api.register_hook       = z52_loader_register_hook;
    ram->api.persist_get         = z52_persist_get_field;
    ram->api.persist_set         = z52_persist_set_field;
    ram->api.osd_acquire         = z52_osd_acquire;
    ram->api.osd_fill_box        = z52_osd_fill_box;
    ram->api.osd_clear_rect      = z52_osd_clear_rect;
    ram->api.osd_draw_text_2x    = z52_osd_draw_text_2x;
    ram->api.fs_read_file        = z52_fs_read_file;
    ram->api.fs_write_file       = z52_fs_write_file;
    ram->api.fs_exists           = z52_fs_exists;
    ram->api.fs_mount_gen        = z52_fs_mount_gen;
    ram->api.fs_read_file_gen    = z52_fs_read_file_gen;
    ram->api.fs_write_file_gen   = z52_fs_write_file_gen;
    ram->api.dcache_clean        = z52_fs_dcache_clean;
    ram->api.state_ram_va        = Z52_STATE_RAM_VA;

    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.magic = Z52_LOADER_MAGIC;
}

static char hex_nibble(uint32_t v) {
    v &= 0xFu;
    return (char)(v < 10u ? ('0' + v) : ('A' + (v - 10u)));
}

static uint32_t append_str(char *dst, uint32_t pos, uint32_t cap, const char *s) {
    while (*s != '\0' && pos + 1u < cap) {
        dst[pos++] = *s++;
    }
    return pos;
}

static uint32_t append_hex32(char *dst, uint32_t pos, uint32_t cap, uint32_t val, uint32_t digits) {
    for (uint32_t i = digits; i > 0u && pos + 1u < cap; i--) {
        dst[pos++] = hex_nibble(val >> ((i - 1u) * 4u));
    }
    return pos;
}

static void write_wl_log(char drive, uint32_t locked_gen, uint32_t status, const z52_wl_header_t *hdr) {
    if (drive != 'A' && drive != 'B') {
        return;
    }
    char line[96];
    uint32_t p = 0u;
    p = append_str(line, p, sizeof(line), "WL52 S=");
    p = append_hex32(line, p, sizeof(line), status, 2u);
    p = append_str(line, p, sizeof(line), " ABI=");
    p = append_hex32(line, p, sizeof(line), Z52_LOADER_ABI_VERSION, 4u);
    p = append_str(line, p, sizeof(line), " CODE=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->code_size : 0u, 8u);
    p = append_str(line, p, sizeof(line), " DATA=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->data_size : 0u, 8u);
    p = append_str(line, p, sizeof(line), " CRC=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->crc32 : 0u, 8u);
    p = append_str(line, p, sizeof(line), "\r\n");
    line[p] = '\0';
    (void)z52_fs_write_file_gen(drive, locked_gen, "Z52\\WL.LOG", line, p);
}

int z52_loader_register_tick(z52_tick_cb_t fn) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (!fn || ram->st.tick_count >= Z52_LOADER_MAX_TICKS) {
        return -1;
    }
    ram->ticks[ram->st.tick_count] = fn;
    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.tick_count++;
    return 0;
}

int z52_loader_register_hook(uint32_t slot_id, uint32_t stage, z52_hook_cb_t fn) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (!fn || !loader_slot_is_valid(slot_id) || stage > Z52_HOOK_STAGE_AFTER) {
        return -1;
    }
    if (stage == Z52_HOOK_STAGE_AFTER && loader_slot_is_before_only(slot_id)) {
        return -1;
    }
    /* Loader v3 single-entry contract: duplicate registration on the same (slot, stage) is rejected. */
    if (ram->hooks[slot_id][stage] != NULL) {
        return -1;
    }
    ram->hooks[slot_id][stage] = fn;
    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.hook_count++;
    return 0;
}

void z52_loader_dispatch_hook(uint32_t slot_id, uint32_t stage, uint64_t *regs) {
    z52_loader_ram_t *ram = loader_ram();
    if (ram->st.magic != Z52_LOADER_MAGIC ||
        __atomic_load_n(&ram->st.loaded, __ATOMIC_ACQUIRE) == 0u) {
        return;
    }
    if (!loader_slot_is_valid(slot_id) || stage > Z52_HOOK_STAGE_AFTER) {
        return;
    }
    if (stage == Z52_HOOK_STAGE_AFTER && loader_slot_is_before_only(slot_id)) {
        return;
    }
    z52_hook_cb_t cb = ram->hooks[slot_id][stage];
    if (cb) {
        cb(regs);
    }
}

static uint32_t validate_header(const z52_wl_header_t *hdr, uint32_t total_file_size) {
    if (hdr->magic != Z52_WL_MAGIC) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->abi_version != Z52_LOADER_ABI_VERSION) {
        return Z52_LOADER_ST_BAD_ABI;
    }
    uint32_t expected_id = z52_loader_id_const;
    if (hdr->loader_id == 0u || expected_id == 0u || hdr->loader_id != expected_id) {
        return Z52_LOADER_ST_BAD_ID;
    }
    if (hdr->load_va != Z52_WL_LOAD_VA || hdr->data_va != Z52_WL_DATA_VA) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->code_size == 0u || hdr->code_size > Z52_WL_CODE_MAX || (hdr->code_size & 3u) != 0u) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    /* Loader v3 strictly enforces Pure-RO WL.PATCH (data_size == 0, bss_size == 0). */
    if (hdr->data_size != 0u || hdr->bss_size != 0u) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->entry_va < hdr->load_va ||
        hdr->entry_va >= hdr->load_va + hdr->code_size ||
        (hdr->entry_va & 3u) != 0u) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    uint64_t expected_sz = (uint64_t)sizeof(z52_wl_header_t) + (uint64_t)hdr->code_size;
    if (expected_sz > (uint64_t)Z52_WL_FILE_MAX || (uint64_t)total_file_size != expected_sz) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    return Z52_LOADER_ST_OK;
}

static int loader_skip_requested_on_drive(char drive) {
    if (z52_fs_exists_on_drive(drive, "Z52\\WL.SKIP")) return 1;
    if (z52_fs_exists_on_drive(drive, "Z52\\WL~1.SKI")) return 1;
    if (z52_fs_exists_on_drive(drive, "Z52\\WL.SKI")) return 1;
    return 0;
}

static const char *loader_find_patch_path_on_drive(char drive) {
    /* Try exFAT long filename first, then FAT32 8.3 short-filename fallbacks strictly on `drive`. */
    if (z52_fs_exists_on_drive(drive, "Z52\\WL.PATCH")) return "Z52\\WL.PATCH";
    if (z52_fs_exists_on_drive(drive, "Z52\\WL~1.PAT")) return "Z52\\WL~1.PAT";
    if (z52_fs_exists_on_drive(drive, "Z52\\WL.PAT")) return "Z52\\WL.PAT";
    return NULL;
}

static uint32_t loader_try_load_locked(z52_loader_ram_t *ram) {
    if (ram->st.done != 0u) {
        return ram->st.last_status;
    }

    /*
     * 1. Lock a single source drive & odd mount generation in priority order: 'Q' -> 'A' -> 'B'.
     *    Within each drive, check WL.SKIP (plus FAT32 8.3 fallbacks) BEFORE WL.PATCH (plus 8.3
     *    fallbacks) so another card's skip/short-name can never hijack or mask this volume.
     */
    const char probe_order[3] = { 'Q', 'A', 'B' };
    char locked_drive = 0;
    uint32_t locked_gen = 0u;
    const char *patch_path = NULL;
    int any_online = 0;

    for (uint32_t i = 0u; i < 3u; i++) {
        char drv = probe_order[i];
        uint32_t g = z52_fs_mount_gen(drv);
        if ((g & 1u) == 0u) {
            continue;
        }
        any_online = 1;
        if (loader_skip_requested_on_drive(drv)) {
            if (z52_fs_mount_gen(drv) != g) {
                continue;
            }
            ram->st.source      = Z52_LOADER_SRC_SKIPPED;
            ram->st.last_status = Z52_LOADER_ST_SKIPPED;
            ram->st.done        = 1u;
            return Z52_LOADER_ST_SKIPPED;
        }
        const char *cand = loader_find_patch_path_on_drive(drv);
        if (cand) {
            if (z52_fs_mount_gen(drv) != g) {
                continue;
            }
            locked_drive = drv;
            locked_gen   = g;
            patch_path   = cand;
            break;
        }
    }

    if (!patch_path) {
        if (!any_online) {
            return ram->st.last_status;
        }
        ram->st.last_status = Z52_LOADER_ST_NO_FILE;
        ram->no_file_retries++;
        if (ram->no_file_retries >= Z52_LOADER_NO_FILE_MAX_RETRIES) {
            ram->st.done = 1u;
        }
        return Z52_LOADER_ST_NO_FILE;
    }
    ram->no_file_retries = 0u;

    /*
     * 2. Read entire WL.PATCH strictly from (locked_drive, locked_gen) into the RW alias of
     *    cave_primary (0x0A16300000), verifying mount_gen did not change across the read.
     */
    uintptr_t code_rw = (uintptr_t)Z52_WL_LOAD_VA + (uintptr_t)Z52_WL_VA_TO_RW_OFFSET;
    uint32_t file_len = 0u;
    int32_t rrc = z52_fs_read_file_gen(
        locked_drive, locked_gen, patch_path, (void *)code_rw, Z52_WL_FILE_MAX, &file_len);
    if (rrc == Z52_FS_ERR_STALE_MOUNT) {
        /* Card removed/swapped mid-read: treat as transient without locking out hot-plug retry. */
        ram->st.last_status = Z52_LOADER_ST_READ_ERR;
        return Z52_LOADER_ST_READ_ERR;
    }
    if (rrc != Z52_FS_OK || file_len < sizeof(z52_wl_header_t)) {
        ram->st.load_errors++;
        if (rrc == Z52_FS_ERR_TOO_LARGE) {
            ram->st.last_status = Z52_LOADER_ST_BAD_HDR;
            ram->st.done = 1u;
            write_wl_log(locked_drive, locked_gen, ram->st.last_status, NULL);
            return ram->st.last_status;
        }
        ram->st.last_status = Z52_LOADER_ST_READ_ERR;
        ram->read_err_retries++;
        if (ram->read_err_retries >= Z52_LOADER_READ_ERR_MAX_RETRIES) {
            ram->st.done = 1u;
            write_wl_log(locked_drive, locked_gen, ram->st.last_status, NULL);
        }
        return ram->st.last_status;
    }
    ram->read_err_retries = 0u;

    /* 3. Copy & validate 64-byte WL52 header (strict ABI v3, non-zero loader_id, Pure-RO) */
    z52_wl_header_t hdr;
    const uint8_t *raw_src = (const uint8_t *)code_rw;
    uint8_t *hdr_dst = (uint8_t *)&hdr;
    for (uint32_t i = 0u; i < sizeof(z52_wl_header_t); i++) {
        hdr_dst[i] = raw_src[i];
    }

    uint32_t vst = validate_header(&hdr, file_len);
    if (vst != Z52_LOADER_ST_OK) {
        ram->st.load_errors++;
        ram->st.last_status = vst;
        ram->st.done = 1u;
        write_wl_log(locked_drive, locked_gen, vst, &hdr);
        return vst;
    }

    /* 4. Verify IEEE CRC32 over Pure-RO code payload BEFORE relocating/executing */
    uint32_t crc = ~crc32_update(0xFFFFFFFFu, raw_src + sizeof(z52_wl_header_t), hdr.code_size);
    if (crc != hdr.crc32) {
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_BAD_CRC;
        ram->st.done = 1u;
        write_wl_log(locked_drive, locked_gen, Z52_LOADER_ST_BAD_CRC, &hdr);
        return Z52_LOADER_ST_BAD_CRC;
    }

    /* 5. Shift .text+.rodata down by 64 bytes so offset 0 lands at exact VA_RW (0x0A16300000) */
    uint8_t *code_dst = (uint8_t *)code_rw;
    for (uint32_t i = 0u; i < hdr.code_size; i++) {
        code_dst[i] = code_dst[i + sizeof(z52_wl_header_t)];
    }

    /* 6. SMP D-cache clean + broadcast I-cache invalidate across all 4 Cortex-A53 cores */
    z52_sync_icache_alias(code_rw, hdr.code_size);

    /* 6b. Defense-in-depth: confirm 0x40200000..0x40C00000 has already been remapped from
     *     NOR Flash to DRAM (0x40D6DE48) before branching to hdr.entry_va. */
    uint32_t rw_word   = *(volatile const uint32_t *)code_rw;
    uint32_t exec_word = *(volatile const uint32_t *)(uintptr_t)hdr.load_va;
    if (exec_word != rw_word) {
        return Z52_LOADER_ST_IDLE;
    }

    /* 7. Clean registration tables, publish locked source metadata in api, run wl_patch_init()
     *    while loaded=0, and atomically roll back EVERY partial registration if init fails. */
    loader_clear_registrations(ram);
    if (ram->api.struct_size != (uint32_t)sizeof(z52_loader_api_t)) {
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_INIT_FAIL;
        ram->st.done        = 1u;
        write_wl_log(locked_drive, locked_gen, Z52_LOADER_ST_INIT_FAIL, &hdr);
        return Z52_LOADER_ST_INIT_FAIL;
    }

    ram->patch_drive         = (uint32_t)(uint8_t)locked_drive;
    ram->patch_mount_gen     = locked_gen;
    ram->api.patch_drive     = (uint8_t)locked_drive;
    ram->api.patch_mount_gen = locked_gen;
    __asm__ volatile("dmb ishst" ::: "memory");

    z52_wl_patch_init_fn entry_fn = (z52_wl_patch_init_fn)(uintptr_t)hdr.entry_va;
    int init_rc = entry_fn(&ram->api);
    if (init_rc != 0) {
        loader_clear_registrations(ram);
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_INIT_FAIL;
        ram->st.done        = 1u;
        write_wl_log(locked_drive, locked_gen, Z52_LOADER_ST_INIT_FAIL, &hdr);
        return Z52_LOADER_ST_INIT_FAIL;
    }

    /* 8. Publish patch metadata, barrier, and flip loaded=1 only after full init succeeds. */
    ram->st.source       = (locked_drive == 'Q') ? Z52_LOADER_SRC_QEMU_MB
                         : (locked_drive == 'A') ? Z52_LOADER_SRC_SD_A
                         : (locked_drive == 'B') ? Z52_LOADER_SRC_SD_B : Z52_LOADER_SRC_NONE;
    ram->st.patch_crc32  = hdr.crc32;
    ram->st.patch_size   = file_len;
    ram->st.feature_mask = hdr.feature_mask;

    __asm__ volatile("dmb ishst" ::: "memory");
    __atomic_store_n(&ram->st.loaded, 1u, __ATOMIC_RELEASE);
    ram->st.last_status = Z52_LOADER_ST_OK;
    ram->st.done        = 1u;

    if ((hdr.flags & Z52_WL_FLAG_AUTO_ARM) != 0u) {
        volatile z52_gate_state_t *gst = z52_gate_state();
        if (gst->magic == Z52_GATE_MAGIC) {
            gst->feature_mask = hdr.feature_mask;
            gst->state        = Z52_STATE_ARMED;
            gst->arm_source   = Z52_ARM_SRC_SD_FILE;
            gst->ever_armed   = 1u;
            __asm__ volatile("dmb ishst" ::: "memory");
        }
    }

    write_wl_log(locked_drive, locked_gen, Z52_LOADER_ST_OK, &hdr);
    return Z52_LOADER_ST_OK;
}

uint32_t z52_loader_try_load(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (ram->st.done != 0u) {
        return ram->st.last_status;
    }
    if (__atomic_exchange_n(&ram->load_in_progress, 1u, __ATOMIC_ACQ_REL) != 0u) {
        return ram->st.last_status;
    }
    uint32_t st = loader_try_load_locked(ram);
    __atomic_store_n(&ram->load_in_progress, 0u, __ATOMIC_RELEASE);
    return st;
}

void z52_loader_tick(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    ram->st.probe_ticks++;

    uint32_t t = ram->st.probe_ticks;
    if (t >= Z52_LOADER_START_TICKS && ((t - Z52_LOADER_START_TICKS) % Z52_LOADER_RETRY_TICKS) == 0u) {
        uint32_t g0 = z52_fs_mount_gen('A');
        uint32_t g1 = z52_fs_mount_gen('B');
        uint32_t gq = z52_fs_mount_gen('Q');
        int any_online = (((g0 | g1 | gq) & 1u) != 0u);
        int new_mount = (((g0 & 1u) != 0u && g0 != ram->last_probe_gen[0]) ||
                         ((g1 & 1u) != 0u && g1 != ram->last_probe_gen[1]) ||
                         ((gq & 1u) != 0u && gq != ram->qsd_probe_gen));

        if (ram->st.done == 0u) {
            if (any_online) {
                (void)z52_loader_try_load();
                if (ram->st.done != 0u) {
                    if ((g0 & 1u) != 0u) ram->last_probe_gen[0] = g0;
                    if ((g1 & 1u) != 0u) ram->last_probe_gen[1] = g1;
                    if ((gq & 1u) != 0u) ram->qsd_probe_gen     = gq;
                }
            }
            if (ram->st.done == 0u &&
                ram->st.last_status == Z52_LOADER_ST_IDLE &&
                t >= Z52_LOADER_TIMEOUT_TICKS) {
                ram->st.last_status = Z52_LOADER_ST_NO_FILE;
                ram->st.done = 1u;
            }
        } else if (ram->st.loaded == 0u &&
                   new_mount &&
                   (ram->st.last_status == Z52_LOADER_ST_IDLE ||
                    ram->st.last_status == Z52_LOADER_ST_NO_FILE ||
                    ram->st.last_status == Z52_LOADER_ST_READ_ERR)) {
            /* New odd mount generation on A, B, or Q (async dual-slot mount or hot-swap): re-probe! */
            ram->no_file_retries  = 0u;
            ram->read_err_retries = 0u;
            ram->st.done          = 0u;
            (void)z52_loader_try_load();
            if (ram->st.done != 0u) {
                if ((g0 & 1u) != 0u) ram->last_probe_gen[0] = g0;
                if ((g1 & 1u) != 0u) ram->last_probe_gen[1] = g1;
                if ((gq & 1u) != 0u) ram->qsd_probe_gen     = gq;
            }
        }
    }

    if (__atomic_load_n(&ram->st.loaded, __ATOMIC_ACQUIRE) != 0u) {
        uint32_t cnt = ram->st.tick_count;
        if (cnt > Z52_LOADER_MAX_TICKS) {
            cnt = Z52_LOADER_MAX_TICKS;
        }
        for (uint32_t i = 0u; i < cnt; i++) {
            z52_tick_cb_t fn = ram->ticks[i];
            if (fn) {
                fn();
            }
        }
    }
}

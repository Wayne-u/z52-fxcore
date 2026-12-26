/*
 * Continuous Live Photo — Stage 3B (Playback ◎ LIVE OSD Badge) &
 * Stage 3C (Playback REC -> Native MoviePlay Borrowed-Shell Bridge).
 *
 * Pure-RO (data=0 B, bss=0 B), zero resident Loader modifications:
 *   - Stage 3B: async SD existence probe on mux_task with 16-entry (fid, mount_gen)
 *     LRU cache + collision-safe Playback OSD badge (Slot 2 via z52_osd_badge).
 *   - Stage 3C: wraps writable .data Playback App Task active handler
 *     (FW_PB_APP_ACTIVE_FN_VA) to intercept REC on single-image Playback when a
 *     cached LIVE####.MOV exists, launches stock MoviePlay (0x05CD) via borrowed
 *     DCF ref + Slots 21/22/23, and restores DCF ref & focus cleanly on exit.
 */
#include "z52_pb_bridge_addrs.h"

#ifdef Z52_LP_PB_HOST_PURE_ONLY
#include <stdint.h>
#include "live_photo.h"
#else
#include "live_photo_internal.h"
#include "z52_osd_badge.h"
#endif

/* =========================================================================
 * Pure Stage 3B / 3C Helpers (side-effect-free, compiled directly in host tests)
 * ========================================================================= */

uint32_t z52_lp_pb_make_media_fid(uint32_t orig_fid, uint8_t is_mp4) {
    return (orig_fid & ~0xFu) | (is_mp4 ? FW_DCF_EXT_MP4 : FW_DCF_EXT_MOV);
}

int z52_lp_pb_is_single_page(uint16_t kind, uint16_t page_id) {
    if (kind != FW_PB_PAGE_KIND) return 0;
    if (page_id >= FW_PB_PAGE_PHOTO_SINGLE_MIN && page_id <= FW_PB_PAGE_PHOTO_SINGLE_MAX) return 1;
    if (page_id >= FW_PB_PAGE_SINGLE_MIN && page_id <= FW_PB_PAGE_SINGLE_MAX) return 1;
    if (page_id == FW_PB_PAGE_SINGLE_ALT) return 1;
    return 0;
}

int z52_lp_pb_is_movieplay_page(uint16_t kind, uint16_t page_id) {
    if (kind != FW_PB_PAGE_KIND) return 0;
    if (page_id == FW_PB_PAGE_MOVIE_PLAY || page_id == FW_PB_PAGE_MOVIE_PLAY_ALT) return 1;
    if (page_id >= FW_PB_PAGE_MOVIE_TRIM_MIN && page_id <= FW_PB_PAGE_MOVIE_TRIM_MAX) return 1;
    return 0;
}

int z52_lp_pb_format_real_mov_path(char drive, uint32_t file_num, char out[Z52_LP_PB_REAL_PATH_CAP]) {
    if (!out || (drive != 'A' && drive != 'B') || file_num < 1u || file_num > 9999u) {
        return 0;
    }
    out[0]  = drive;
    out[1]  = ':';  out[2]  = '\\';
    out[3]  = 'D';  out[4]  = 'C';  out[5]  = 'I';  out[6]  = 'M';  out[7]  = '\\';
    out[8]  = '1';  out[9]  = '0';  out[10] = '0';
    out[11] = 'L';  out[12] = 'I';  out[13] = 'V';  out[14] = 'E';  out[15] = '_';
    out[16] = '\\';
    out[17] = 'L';  out[18] = 'I';  out[19] = 'V';  out[20] = 'E';
    out[21] = (char)('0' + ((file_num / 1000u) % 10u));
    out[22] = (char)('0' + ((file_num / 100u) % 10u));
    out[23] = (char)('0' + ((file_num / 10u) % 10u));
    out[24] = (char)('0' + (file_num % 10u));
    out[25] = '.';  out[26] = 'M';  out[27] = 'O';  out[28] = 'V';
    out[29] = '\0';
    return 1;
}

int z52_lp_pb_format_real_android_path(char drive, uint32_t file_num, char out[Z52_LP_PB_REAL_PATH_CAP]) {
    if (!out || (drive != 'A' && drive != 'B') || file_num < 1u || file_num > 9999u) {
        return 0;
    }
    out[0]  = drive;
    out[1]  = ':';  out[2]  = '\\';
    out[3]  = 'D';  out[4]  = 'C';  out[5]  = 'I';  out[6]  = 'M';  out[7]  = '\\';
    out[8]  = '1';  out[9]  = '0';  out[10] = '0';
    out[11] = 'L';  out[12] = 'I';  out[13] = 'V';  out[14] = 'E';  out[15] = '_';
    out[16] = '\\';
    out[17] = 'L';  out[18] = 'V';  out[19] = 'P';  out[20] = '_';
    out[21] = (char)('0' + ((file_num / 1000u) % 10u));
    out[22] = (char)('0' + ((file_num / 100u) % 10u));
    out[23] = (char)('0' + ((file_num / 10u) % 10u));
    out[24] = (char)('0' + (file_num % 10u));
    out[25] = '.';  out[26] = 'J';  out[27] = 'P';  out[28] = 'G';
    out[29] = '\0';
    return 1;
}

int z52_lp_pb_make_virt_path(const char *orig_path, uint8_t is_mp4, char out[Z52_LP_PB_PATH_CAP]) {
    if (!orig_path || !out) return 0;
    uint32_t len = 0u;
    while (len < Z52_LP_PB_PATH_CAP && orig_path[len] != '\0') {
        out[len] = orig_path[len];
        len++;
    }
    if (len < 5u || len >= Z52_LP_PB_PATH_CAP || orig_path[len - 4u] != '.') {
        out[0] = '\0';
        return 0;
    }
    out[len - 3u] = 'M';
    out[len - 2u] = is_mp4 ? 'P' : 'O';
    out[len - 1u] = is_mp4 ? '4' : 'V';
    out[len]      = '\0';
    return 1;
}

static inline uint32_t lp_pb_le32_pure(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* Parse Samsung SEFT 32-byte trailer at EOF of LVP_####.JPG -> embedded MP4 [mp_base, mp_len). */
int z52_lp_pb_parse_seft_tail(const uint8_t tail32[32], uint32_t file_size,
                              uint32_t *out_mp_base, uint32_t *out_mp_len) {
    if (!tail32 || !out_mp_base || !out_mp_len || file_size < 128u) return 0;
    if (tail32[0] != 'S' || tail32[1] != 'E' || tail32[2] != 'F' || tail32[3] != 'H') return 0;
    if (tail32[28] != 'S' || tail32[29] != 'E' || tail32[30] != 'F' || tail32[31] != 'T') return 0;
    uint32_t rec_type = lp_pb_le32_pure(tail32 + 12u);
    uint32_t blk_off  = lp_pb_le32_pure(tail32 + 16u);
    uint32_t blk_len  = lp_pb_le32_pure(tail32 + 20u);
    if (rec_type != 0x0A300000u || blk_off != blk_len || blk_len < 96u) return 0;
    if (blk_len > file_size - 32u) return 0;
    uint32_t sef_start = (file_size - 32u) - blk_len;
    *out_mp_base = sef_start + 24u;
    *out_mp_len  = blk_len - 24u;
    return 1;
}

/* Compute clamped virtual file offset for tail-view seek (SEEK_SET=0, SEEK_CUR=1, SEEK_END=2). */
int z52_lp_pb_tail_seek_calc(uint32_t cur_pos, uint32_t mp_len, int64_t off,
                             uint32_t whence, uint32_t *out_new_pos) {
    if (!out_new_pos) return 0;
    int64_t np = 0;
    if (whence == 0u) {
        np = off;
    } else if (whence == 1u) {
        if ((off > 0 && off > INT64_MAX - (int64_t)cur_pos) ||
            (off < 0 && off < -(int64_t)cur_pos)) return 0;
        np = (int64_t)cur_pos + off;
    } else if (whence == 2u) {
        if ((off > 0 && off > INT64_MAX - (int64_t)mp_len) ||
            (off < 0 && off < -(int64_t)mp_len)) return 0;
        np = (int64_t)mp_len + off;
    } else {
        return 0;
    }
    if (np < 0 || np > (int64_t)mp_len) return 0;
    *out_new_pos = (uint32_t)np;
    return 1;
}

static inline char lp_pb_ascii_upper(char c) {
    return (c >= 'a' && c <= 'z') ? (char)(c - ('a' - 'A')) : c;
}

int z52_lp_pb_path_eq_ci(const char *a, const char *b) {
    if (!a || !b || a[0] == '\0' || b[0] == '\0') return 0;
    for (uint32_t i = 0u; i < 64u; i++) {
        char ca = lp_pb_ascii_upper(a[i]);
        char cb = lp_pb_ascii_upper(b[i]);
        if (ca != cb) return 0;
        if (ca == '\0') return 1;
    }
    return 0;
}

/* Scan read buffer (4B header read or block-cache read) for [moov_sz]['moov'] and
 * trim trailing Apple trak(mebx) bytes from moov.size in place for MOVFS_P.
 * Uses 8-byte SWAR scan for 'm' so non-cacheable DMA read buffers add <5 ms latency. */
static inline int lp_pb_match_and_trim(uint8_t *b, uint32_t i,
                                       uint8_t s0, uint8_t s1, uint8_t s2, uint8_t s3,
                                       uint32_t new_sz) {
    if (b[i + 4u] == 'm' && b[i + 5u] == 'o' && b[i + 6u] == 'o' && b[i + 7u] == 'v' &&
        b[i] == s0 && b[i + 1u] == s1 && b[i + 2u] == s2 && b[i + 3u] == s3) {
        b[i]      = (uint8_t)(new_sz >> 24);
        b[i + 1u] = (uint8_t)(new_sz >> 16);
        b[i + 2u] = (uint8_t)(new_sz >> 8);
        b[i + 3u] = (uint8_t)(new_sz & 0xFFu);
        return 1;
    }
    return 0;
}

int z52_lp_pb_trim_moov_buf(uint8_t *b, uint32_t got, uint32_t moov_sz, uint16_t trim) {
    if (!b || trim == 0u || moov_sz <= (uint32_t)trim + 8u || got < 4u) return 0;
    uint8_t s0 = (uint8_t)(moov_sz >> 24);
    uint8_t s1 = (uint8_t)(moov_sz >> 16);
    uint8_t s2 = (uint8_t)(moov_sz >> 8);
    uint8_t s3 = (uint8_t)(moov_sz & 0xFFu);
    uint32_t new_sz = moov_sz - (uint32_t)trim;
    if (got == 4u) {
        if (b[0] == s0 && b[1] == s1 && b[2] == s2 && b[3] == s3) {
            b[0] = (uint8_t)(new_sz >> 24);
            b[1] = (uint8_t)(new_sz >> 16);
            b[2] = (uint8_t)(new_sz >> 8);
            b[3] = (uint8_t)(new_sz & 0xFFu);
            return 1;
        }
        return 0;
    }
    if (got < 8u) return 0;
    if (lp_pb_match_and_trim(b, 0u, s0, s1, s2, s3, new_sz)) return 1;

    /* Scan b[m_idx] for 'm' where m_idx = i + 4 in [4, got - 4] */
    uint32_t m_idx = 5u;
    uint32_t m_end = got - 3u; /* exclusive upper bound for 'm' position */
    while (m_idx < m_end && (((uintptr_t)(b + m_idx)) & 7u) != 0u) {
        if (b[m_idx] == 'm' && lp_pb_match_and_trim(b, m_idx - 4u, s0, s1, s2, s3, new_sz)) return 1;
        m_idx++;
    }
    while (m_idx + 8u <= m_end) {
        typedef uint64_t __attribute__((__may_alias__)) lp_u64_a_t;
        uint64_t v = *(const lp_u64_a_t *)(const void *)(b + m_idx);
        uint64_t x = v ^ 0x6D6D6D6D6D6D6D6DULL;
        if (((x - 0x0101010101010101ULL) & ~x & 0x8080808080808080ULL) != 0ULL) {
            for (uint32_t k = 0u; k < 8u; k++) {
                if (b[m_idx + k] == 'm' &&
                    lp_pb_match_and_trim(b, m_idx + k - 4u, s0, s1, s2, s3, new_sz)) {
                    return 1;
                }
            }
        }
        m_idx += 8u;
    }
    while (m_idx < m_end) {
        if (b[m_idx] == 'm' && lp_pb_match_and_trim(b, m_idx - 4u, s0, s1, s2, s3, new_sz)) return 1;
        m_idx++;
    }
    return 0;
}

/* Patch 36-byte DCF record copy for 29.97p movie + sound class 1 + FHD/stock dimensions.
 * Matches C1.20 0x4071EC0C / 0x4071E2A0 / 0x40CFD240 / 0x40CB3A24:
 *   rec[4]   = 3 (29.97p)
 *   rec[5]   = bit2=1 (movie flag -> MovieInfo[+0x4]=0), bit3=0 (no chapters)
 *   rec[6]   = bit7=0 (non-proxy)
 *   rec[0xB] = bits[1:0]=1 (sound class 1 -> MovieInfo[+0x28]=1)
 *   rec[0xC..0xF] = map non-stock heights (e.g. 1280x852) to 1920x1080 so 0x4071F020
 *     sets res_class=3 -> 0x40CFD24C table[3]=2 -> 0x40CB3A24 allocates full FHD
 *     2.76 MiB / 5.56 MiB buffers (res_class=0xB falls into case 0 = 512 B buffer!). */
void z52_lp_pb_patch_dcf_record(const uint8_t orig_rec[Z52_LP_PB_REC_BYTES],
                                uint8_t fake_rec[Z52_LP_PB_REC_BYTES],
                                uint16_t width, uint16_t height) {
    for (uint32_t i = 0u; i < Z52_LP_PB_REC_BYTES; i++) {
        fake_rec[i] = orig_rec[i];
    }
    uint16_t rec_w = width;
    uint16_t rec_h = height;
    if (rec_h != 1080u && rec_h != 2160u) {
        rec_w = 1920u;
        rec_h = 1080u;
    }
    fake_rec[0x04] = 3u;
    fake_rec[0x05] = (uint8_t)((fake_rec[0x05] & ~0x08u) | 0x04u);
    fake_rec[0x06] = (uint8_t)(fake_rec[0x06] & ~0x80u);
    fake_rec[0x0B] = (uint8_t)((fake_rec[0x0B] & ~0x03u) | 0x01u);
    fake_rec[0x0C] = (uint8_t)(rec_w & 0xFFu);
    fake_rec[0x0D] = (uint8_t)(rec_w >> 8);
    fake_rec[0x0E] = (uint8_t)(rec_h & 0xFFu);
    fake_rec[0x0F] = (uint8_t)(rec_h >> 8);
}

int z52_lp_pb_cache_lookup(const z52_lp_pb_state_t *pb, uint32_t fid, uint32_t mgen,
                           z52_lp_pb_cache_entry_t *out_ent) {
    if (!pb || fid == 0u || (mgen & 1u) == 0u) return 0;
    for (uint32_t i = 0u; i < Z52_LP_PB_CACHE_SLOTS; i++) {
        const z52_lp_pb_cache_entry_t *e = &pb->cache[i];
        if (!__atomic_load_n(&e->valid, __ATOMIC_ACQUIRE)) continue;
        if (e->fid == fid && e->mount_gen == mgen) {
            z52_lp_pb_cache_entry_t snap = *e;
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            /* Re-verify valid+key after copy to reject concurrent eviction/overwrite */
            if (__atomic_load_n(&e->valid, __ATOMIC_ACQUIRE) &&
                e->fid == fid && e->mount_gen == mgen) {
                if (out_ent) *out_ent = snap;
                return 1;
            }
        }
    }
    return 0;
}

void z52_lp_pb_cache_store(z52_lp_pb_state_t *pb, const z52_lp_pb_cache_entry_t *ent) {
    if (!pb || !ent || ent->fid == 0u || (ent->mount_gen & 1u) == 0u) return;
    uint32_t fid = ent->fid;
    uint32_t mgen = ent->mount_gen;
    uint16_t clk = (uint16_t)(pb->cache_clock + 1u);
    pb->cache_clock = clk;

    uint32_t slot = 0u;
    uint16_t best_age = 0u;
    int have_best = 0;
    int found_empty = 0;
    for (uint32_t i = 0u; i < Z52_LP_PB_CACHE_SLOTS; i++) {
        z52_lp_pb_cache_entry_t *e = &pb->cache[i];
        if (e->valid && e->fid == fid && e->mount_gen == mgen) {
            slot = i;
            found_empty = 1;
            break;
        }
        if (!e->valid || e->mount_gen != mgen) {
            if (!found_empty) {
                slot = i;
                found_empty = 1;
            }
        } else if (!found_empty) {
            uint16_t dist = (uint16_t)(clk - e->age);
            if (!have_best || dist > best_age) {
                best_age = dist;
                have_best = 1;
                slot = i;
            }
        }
    }
    z52_lp_pb_cache_entry_t *dst = &pb->cache[slot];
    /* Clear valid before mutating payload so concurrent readers never observe partial metadata */
    __atomic_store_n(&dst->valid, 0u, __ATOMIC_RELEASE);
    dst->fid       = fid;
    dst->mount_gen = mgen;
    dst->has_mov   = ent->has_mov ? 1u : 0u;
    dst->mov_w     = dst->has_mov ? ent->mov_w : 0u;
    dst->mov_h     = dst->has_mov ? ent->mov_h : 0u;
    dst->moov_size = dst->has_mov ? ent->moov_size : 0u;
    dst->mebx_trim = dst->has_mov ? ent->mebx_trim : 0u;
    dst->mp_base   = dst->has_mov ? ent->mp_base : 0u;
    dst->mp_len    = dst->has_mov ? ent->mp_len : 0u;
    dst->is_mp4    = dst->has_mov ? (ent->is_mp4 ? 1u : 0u) : 0u;
    dst->age       = clk;
    __atomic_store_n(&dst->valid, 1u, __ATOMIC_RELEASE);
}

#ifndef Z52_LP_PB_HOST_PURE_ONLY

/* =========================================================================
 * Target C1.20 Firmware Wrappers (disassembly-verified in z52_pb_bridge_addrs.h)
 * ========================================================================= */

static inline void *lp_fw_current_page(void) {
    return ((void *(*)(void))(uintptr_t)FW_CURRENT_PAGE_VA)();
}

static inline uint32_t lp_fw_ui_get(uint32_t id) {
    return ((uint32_t (*)(uint32_t))(uintptr_t)FW_UI_SETTING_GET_VA)(id);
}

static inline void lp_fw_ui_set_silent(uint32_t id, uint32_t val) {
    ((void (*)(uint32_t, uint32_t))(uintptr_t)FW_UI_SETTING_SET_VA)(id, val);
}

static inline void lp_fw_pb_page_lock(uint32_t lock) {
    ((void (*)(uint32_t))(uintptr_t)FW_PB_PAGE_LOCK_VA)(lock);
}

static inline void lp_fw_pb_goto_page_ex(uint32_t kind, uint32_t page_id) {
    ((void (*)(uint32_t, uint32_t))(uintptr_t)FW_PB_GOTO_PAGE_EX_VA)(kind, page_id);
}

static inline void lp_fw_pb_movieplay_start(void) {
    ((void (*)(void))(uintptr_t)FW_PB_MOVIEPLAY_START_VA)();
}

static inline void lp_fw_dcf_lock(void) {
    ((void (*)(void))(uintptr_t)FW_DCF_GLOBAL_LOCK_VA)();
}

static inline void lp_fw_dcf_unlock(void) {
    ((void (*)(void))(uintptr_t)FW_DCF_GLOBAL_UNLOCK_VA)();
}

static inline void *lp_fw_dcf_get_ref(uint32_t fid) {
    return ((void *(*)(uint32_t))(uintptr_t)FW_DCF_GET_REF_VA)(fid);
}

static inline void lp_fw_dcf_put_ref(void *ref) {
    ((void (*)(void *))(uintptr_t)FW_DCF_PUT_REF_VA)(ref);
}

static inline const char *lp_fw_dcf_ref_get_path(void *ref) {
    return ((const char *(*)(void *))(uintptr_t)FW_DCF_REF_GET_PATH_VA)(ref);
}

static inline void lp_fw_dcf_dirent_reset(void *dirent) {
    ((void (*)(void *))(uintptr_t)FW_DCF_DIRENT_RESET_VA)(dirent);
}

static inline void lp_fw_dcf_dirtbl_clr_bit(void *dir_table, uint32_t dir_num) {
    ((void (*)(void *, uint32_t))(uintptr_t)FW_DCF_DIRTBL_CLR_BIT_VA)(dir_table, dir_num);
}

static inline void lp_fw_dcf_mutex_lock(void *mtx) {
    ((void (*)(void *))(uintptr_t)FW_DCF_MUTEX_LOCK_VA)(mtx);
}

static inline void lp_fw_dcf_mutex_unlock(void *mtx) {
    ((void (*)(void *))(uintptr_t)FW_DCF_MUTEX_UNLOCK_VA)(mtx);
}

/* Stage 3A: Evict DCIM/100LIVE_/ from Nikon's in-memory DCF directory table if cold-boot
 * initial SD scan indexed it before WL.PATCH loaded Slot 15 (zero resident Loader changes). */
static void lp_pb_evict_live_dir(z52_live_photo_state_t *st) {
    void * const volatile *vols = (void * const volatile *)(uintptr_t)FW_DCF_VOL_PTRS_VA;
    for (uint32_t slot = 0u; slot < 2u; slot++) {
        uint8_t *vol = (uint8_t *)vols[slot];
        if (!vol) continue;
        uint8_t *dir_table = vol + FW_DCF_VOL_DIRTBL_OFF;
        uint8_t *e100 = dir_table + FW_DCF_DIRTBL_ENTRY100_OFF;
        const volatile char *suf = (const volatile char *)(e100 + FW_DCF_DIRENT_SUFFIX_OFF);
        if (suf[0] != 'L' || suf[1] != 'I' || suf[2] != 'V' || suf[3] != 'E' || suf[4] != '_') {
            continue;
        }
        uint8_t  flags = *(const volatile uint8_t *)(e100 + FW_DCF_DIRENT_FLAGS_OFF);
        uint16_t fcnt  = *(const volatile uint16_t *)(void *)(e100 + FW_DCF_DIRENT_COUNT_OFF);
        uint32_t bm0   = *(const volatile uint32_t *)(void *)dir_table;
        if ((flags & 0x07u) == 0u && fcnt == 0u && (bm0 & 0x02u) == 0u) {
            continue;
        }
        /* Acquire in stock lock order: outer FW_DCF_GLOBAL_LOCK -> inner dir_table mutex */
        lp_fw_dcf_lock();
        void *mtx = (void *)(dir_table + FW_DCF_DIRTBL_MUTEX_OFF);
        lp_fw_dcf_mutex_lock(mtx);
        if (suf[0] == 'L' && suf[1] == 'I' && suf[2] == 'V' && suf[3] == 'E' && suf[4] == '_') {
            /* Full stock reset (0x408870BC): clears file counts, internal tables, and bits 0..2
             * (valid|visible|scanned) while preserving the entry's mutex-init bit (0x10). */
            lp_fw_dcf_dirent_reset(e100);
            lp_fw_dcf_dirtbl_clr_bit(dir_table, FW_DCF_LIVE_DIR_NUM);
            st->dcf_filtered++;
        }
        lp_fw_dcf_mutex_unlock(mtx);
        lp_fw_dcf_unlock();
    }
}

static inline void lp_fw_dcf_slot_lock(void *mtx) {
    ((void (*)(void *, uint32_t, uint32_t))(uintptr_t)FW_DCF_SLOT_LOCK_VA)(mtx, 0x64u, 0x64u);
}

static inline void lp_fw_dcf_slot_unlock(void *mtx) {
    ((void (*)(void *))(uintptr_t)FW_DCF_SLOT_UNLOCK_VA)(mtx);
}

static inline void *lp_fw_dcf_slot_find_dir(void *slot, uint32_t dir_num) {
    return ((void *(*)(void *, uint32_t))(uintptr_t)FW_DCF_SLOT_FIND_DIR_VA)(slot, dir_num);
}

static inline void *lp_fw_dcf_dir_find_node(void *dir, uint32_t fid) {
    return ((void *(*)(void *, uint32_t, void *))(uintptr_t)FW_DCF_DIR_FIND_NODE_VA)(dir, fid, (void *)0);
}

static inline uint32_t lp_pb_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static int lp_pb_read_at(z52_lp_pb_state_t *pb, int32_t fd, uint32_t off, uint32_t n) {
    uint32_t pos = 0u, got = 0u;
    if (n == 0u || n > sizeof(pb->probe_buf)) return 0;
    if (!fw_fs_seek(fd, off, 0u, &pos) || pos != off) return 0;
    uint64_t pa = z52_mem_to_pa((uint64_t)(uintptr_t)pb->probe_buf, 64u);
    fw_dcache_clean(pb->probe_buf, 64u);
    int32_t rc = fw_fs_read(fd, (void *)(uintptr_t)(pa ? pa : (uint64_t)(uintptr_t)pb->probe_buf), n, &got);
    fw_dcache_inv(pb->probe_buf, 64u);
    return (rc == 0 && got == n) ? 1 : 0;
}

/* Unified Nikon MOV/MP4 box prober over file slice [base .. base + len).
 * Validates ftyp ('niko' at +20 for 24B MOV or +24 for 28B MP4), moov containing
 * udta/NCDT (>= 4096 B), valid video tkhd (16..1920 x 16..1088), and (for MOV)
 * any trailing Apple trak(mebx) so MOVFS_P can trim it in RAM. */
static int lp_pb_probe_box_range(z52_lp_pb_state_t *pb, int32_t fd,
                                 uint32_t base, uint32_t len, uint8_t is_mp4,
                                 uint16_t *out_w, uint16_t *out_h,
                                 uint32_t *out_moov_sz, uint16_t *out_mebx_trim) {
    uint32_t lim = len;
    uint32_t at = 0u, moov_sz = 0u, mebx_trim = 0u;
    uint32_t w = 0u, h = 0u, nikon = 0u;
    for (uint32_t i = 0u; i < 48u && at + 16u <= lim; i++) {
        if (!lp_pb_read_at(pb, fd, base + at, 16u)) break;
        const uint8_t *hdr = pb->probe_buf;
        uint32_t n = lp_pb_be32(hdr);
        uint32_t t = lp_pb_be32(hdr + 4);
        uint32_t head = 8u;
        if (n == 1u) {
            if (lp_pb_be32(hdr + 8) != 0u) break;
            n = lp_pb_be32(hdr + 12);
            head = 16u;
        }
        if (n < head || n > lim - at) break;
        if (at == 0u) {
            if (t != 0x66747970u) break; /* ftyp */
            uint32_t expect_sz = is_mp4 ? 28u : 24u;
            if (n != expect_sz || !lp_pb_read_at(pb, fd, base, expect_sz)) break;
            if (lp_pb_be32(pb->probe_buf + (expect_sz - 4u)) != 0x6E696B6Fu) break; /* 'niko' */
        }
        if (t == 0x6D6F6F76u) { /* moov: descend into children */
            moov_sz = n;
            lim = at + n;
            at += head;
            continue;
        }
        if (t == 0x75647461u && n >= 4096u) { /* udta with Nikon NCDT block */
            nikon = 1u;
        }
        if (t == 0x7472616Bu && n >= head + 92u) { /* trak -> tkhd */
            uint32_t q = at + head;
            if (lp_pb_read_at(pb, fd, base + q, 8u) && lp_pb_be32(pb->probe_buf + 4) == 0x746B6864u) {
                uint32_t tk_sz = lp_pb_be32(pb->probe_buf);
                if (tk_sz >= 92u && tk_sz <= n - head) {
                    uint32_t e = q + tk_sz - 8u;
                    if (lp_pb_read_at(pb, fd, base + e, 8u)) {
                    uint32_t tw = lp_pb_be32(pb->probe_buf) >> 16;
                    uint32_t th = lp_pb_be32(pb->probe_buf + 4) >> 16;
                    if (w == 0u && tw != 0u && th != 0u) {
                        w = tw;
                        h = th;
                    } else if (!is_mp4 && nikon && tw == 0u && th == 0u &&
                               at + n == lim && n <= 4096u) {
                        /* Trailing Apple metadata trak(mebx) after udta at end of moov */
                        mebx_trim = n;
                    }
                    }
                }
            }
        }
        at += n;
    }

    if (nikon && w >= 16u && w <= 1920u && h >= 16u && h <= 1088u) {
        *out_w = (uint16_t)w;
        *out_h = (uint16_t)h;
        if (out_moov_sz) *out_moov_sz = moov_sz;
        if (out_mebx_trim) *out_mebx_trim = (uint16_t)mebx_trim;
        return 1;
    }
    return 0;
}

/* Probe LIVE####.MOV off the UI thread (mux_task). */
static int lp_pb_probe_mov(z52_lp_pb_state_t *pb, const char *path,
                           uint16_t *out_w, uint16_t *out_h,
                           uint32_t *out_moov_sz, uint16_t *out_mebx_trim) {
    *out_w = 0u;
    *out_h = 0u;
    if (out_moov_sz) *out_moov_sz = 0u;
    if (out_mebx_trim) *out_mebx_trim = 0u;
    int32_t fd = fw_fs_open(path, 0u, 0x20u);
    if (fd < 0) return 0;

    uint32_t lim = 0u;
    int ok = 0;
    if (fw_fs_seek(fd, 0u, 2u, &lim) && lim >= 64u) {
        ok = lp_pb_probe_box_range(pb, fd, 0u, lim, 0u, out_w, out_h, out_moov_sz, out_mebx_trim);
    }
    fw_fs_close(fd);
    return ok;
}

/* Probe pure-Android LVP_####.JPG off the UI thread (mux_task): parse SEFT trailer ->
 * validate embedded Nikon-compatible 28B-ftyp MP4 slice [mp_base .. mp_base + mp_len). */
static int lp_pb_probe_android_jpg(z52_lp_pb_state_t *pb, const char *path,
                                   uint16_t *out_w, uint16_t *out_h,
                                   uint32_t *out_mp_base, uint32_t *out_mp_len) {
    *out_w = 0u;
    *out_h = 0u;
    if (out_mp_base) *out_mp_base = 0u;
    if (out_mp_len) *out_mp_len = 0u;
    int32_t fd = fw_fs_open(path, 0u, 0x20u);
    if (fd < 0) return 0;

    uint32_t flen = 0u, mp_base = 0u, mp_len = 0u;
    int ok = 0;
    if (fw_fs_seek(fd, 0u, 2u, &flen) && flen >= 128u &&
        lp_pb_read_at(pb, fd, flen - 32u, 32u) &&
        z52_lp_pb_parse_seft_tail(pb->probe_buf, flen, &mp_base, &mp_len)) {
        ok = lp_pb_probe_box_range(pb, fd, mp_base, mp_len, 1u, out_w, out_h,
                                   (uint32_t *)0, (uint16_t *)0);
        if (ok) {
            if (out_mp_base) *out_mp_base = mp_base;
            if (out_mp_len) *out_mp_len = mp_len;
        }
    }
    fw_fs_close(fd);
    return ok;
}

/* Toggle bit 5 (0x20 = MOV) or bit 7 (0x80 = MP4) in the stock DCF node's format_mask (+0x24)
 * under DCF lock + slot mutex. Never borrows a real MOV/MP4 member; clears only the exact node set. */
static uint16_t *lp_pb_nb_mask(z52_lp_pb_state_t *pb, uint32_t orig_fid, uint16_t fmt_bit, int set) {
    uint32_t card = (orig_fid >> 29) & 3u;
    if (card > 1u) return (uint16_t *)0;
    uintptr_t slot = ((const volatile uintptr_t *)(uintptr_t)FW_DCF_SLOT_PTRS_VA)[card];
    if ((slot & 7u) != 0u || z52_mem_to_pa((uint64_t)slot, FW_DCF_SLOT_SPAN_BYTES) == 0ULL) {
        return (uint16_t *)0;
    }
    void *mtx = (void *)(slot + FW_DCF_SLOT_MUTEX_OFF);
    lp_fw_dcf_slot_lock(mtx);
    void *dir = lp_fw_dcf_slot_find_dir((void *)slot, (orig_fid >> 19) & 0x3FFu);
    uintptr_t node = dir ? (uintptr_t)lp_fw_dcf_dir_find_node(dir, orig_fid) : 0u;
    uint16_t *m = (node >= slot && node <= slot + FW_DCF_SLOT_SPAN_BYTES - 0x26u)
                      ? (uint16_t *)(node + FW_DCF_NODE_FMT_MASK_OFF)
                      : (uint16_t *)0;
    if (m) {
        if (set) {
            if ((*m & fmt_bit) != 0u) {
                m = (uint16_t *)0; /* real MOV/MP4 already exists in this DCF group */
            } else {
                *m = (uint16_t)(*m | fmt_bit);
            }
        } else if ((uint64_t)(uintptr_t)m == pb->nb_node &&
                   pb->redirect_mgen == z52_fs_mount_gen(pb->saved_drive)) {
            *m = (uint16_t)(*m & (uint16_t)~fmt_bit);
        }
    }
    lp_fw_dcf_slot_unlock(mtx);
    return m;
}

static void lp_pb_clear_nctg_cache(uint32_t mov_fid) {
    void *mtx = (void *)(uintptr_t)FW_NCTG_MUTEX_VA;
    volatile uint32_t *fid_slot = (volatile uint32_t *)(uintptr_t)FW_NCTG_CACHE_FID_VA;
    lp_fw_dcf_mutex_lock(mtx);
    if (*fid_slot == mov_fid) {
        *fid_slot = 0u;
    }
    lp_fw_dcf_mutex_unlock(mtx);
}

static int lp_pb_read_page(uint16_t *out_kind, uint16_t *out_id) {
    void *pg = lp_fw_current_page();
    if (!pg) {
        *out_kind = 0u;
        *out_id = 0u;
        return 0;
    }
    const volatile uint16_t *h = (const volatile uint16_t *)pg;
    *out_kind = h[0];
    *out_id   = h[1];
    return 1;
}

static inline uint8_t lp_pb_movieplay_active(void) {
    return *(const volatile uint8_t *)(uintptr_t)FW_PB_MOVIEPLAY_ACTIVE_VA;
}

static inline int lp_pb_w5_busy(void) {
    return (*(const volatile uint64_t *)(uintptr_t)FW_W5_VDI_BASE_VA != 0ULL) ? 1 : 0;
}

int z52_lp_pb_is_in_playback_or_mp(void) {
    if (lp_pb_movieplay_active() != 0u) return 1;
    uint16_t kind = 0u, page_id = 0u;
    if (lp_pb_read_page(&kind, &page_id) && kind == FW_PB_PAGE_KIND) return 1;
    return 0;
}

/* =========================================================================
 * Stage 3B: Playback ◎ LIVE OSD Badge (Slot 2 via z52_osd_badge)
 * ========================================================================= */

static inline void lp_pb_put_px(const z52_osd_surface_t *s, uint32_t x, uint32_t y, z52_yuva_t c) {
    volatile uint8_t *pair = s->color + (size_t)y * s->stride + (size_t)(x & ~1u) * 2u;
    pair[x & 1u] = c.y;
    pair[2]      = c.u;
    pair[3]      = c.v;
    s->alpha[(size_t)y * s->astride + x] = c.a;
}

/* Draw concentric ◎ Live Photo icon at (x+15, y+15) inside the 90x30 Playback badge. */
static void lp_pb_draw_live_icon(
    const z52_osd_surface_t *surf,
    uint32_t x, uint32_t y, uint32_t w, uint32_t h,
    z52_yuva_t fg, z52_yuva_t bg, void *user) {
    (void)w; (void)h; (void)bg; (void)user;
    int32_t cx = (int32_t)(x + 15u);
    int32_t cy = (int32_t)(y + 15u);
    for (int32_t dy = -7; dy <= 7; dy++) {
        for (int32_t dx = -7; dx <= 7; dx++) {
            int32_t r2 = dx * dx + dy * dy;
            /* Outer ring (r ~ 6..7) + inner ring/dot (r <= 2) */
            if ((r2 >= 32 && r2 <= 50) || r2 <= 5) {
                lp_pb_put_px(surf, (uint32_t)(cx + dx), (uint32_t)(cy + dy), fg);
            }
        }
    }
    z52_osd_flush_rect(surf, x + 6u, y + 6u, 18u, 18u);
}

static void lp_pb_sync_badge(z52_live_photo_state_t *st, uint8_t show) {
    /* Use Slot 2's dedicated non-overlapping row (y=204, alpha=232..235) so Playback
     * ◎ LIVE never collides with LiveView Slot 1 LIVE (y=168, alpha=228..231) across
     * Nikon's triple-buffered OSD planes. */
    static const z52_osd_badge_spec_t k_pb_badge_spec = {
        .slot = Z52_OSD_BADGE_SLOT_2,
        .x    = 8u,
        .y    = 0u,
        .w    = 90u,
        .h    = 30u,
    };
    const z52_osd_badge_draw_t draw = {
        .tag_id     = show ? 1u : 0u,
        .text_x_off = 30u,
        .text_y_off = 8u,
        .text       = "LIVE",
        .fg         = { 220u, 22u, 146u, 0u }, /* Warm Live gold */
        .bg         = { 16u, 128u, 128u, 0u },
        .extra_draw = show ? lp_pb_draw_live_icon : (z52_osd_badge_extra_fn_t)0,
        .extra_user = (void *)0,
    };
    z52_osd_badge_sync(&st->pb.badge, &k_pb_badge_spec, &draw);
}

void z52_lp_pb_cache_invalidate(z52_live_photo_state_t *st, uint32_t fid) {
    if (!st || fid == 0u) return;
    z52_lp_pb_state_t *pb = &st->pb;
    uint32_t stem = fid & ~0xFu;
    for (uint32_t i = 0u; i < Z52_LP_PB_CACHE_SLOTS; i++) {
        if (pb->cache[i].valid && (pb->cache[i].fid & ~0xFu) == stem) {
            pb->cache[i].valid = 0u;
        }
    }
    if ((pb->cur_fid & ~0xFu) == stem) {
        pb->cur_has_mov = 0u;
    }
}

/* =========================================================================
 * Stage 3C: Borrowed-Shell MoviePlay Enter / Exit / Slot 21-23 Hooks
 * ========================================================================= */

/* Silently restore 0x4810 -> orig_fid once MoviePlay leaves 0x05CD.
 * NEVER issue a nested lp_fw_pb_goto_page_ex / page_lock on exit (double-posting
 * goto_page_ex on top of stock 0x4063A824 while Wave5 is tearing down deadlocks
 * the Playback state machine and triggers a watchdog reboot). */
static void lp_pb_restore_fid_now(z52_lp_pb_state_t *pb) {
    if (__atomic_exchange_n(&pb->fid_restored, 1u, __ATOMIC_ACQ_REL) != 0u) return;
    uint32_t orig_fid = pb->orig_fid;
    uint32_t mov_fid  = pb->mov_fid;
    if (orig_fid != 0u && lp_fw_ui_get(FW_UI_SETTING_PB_FILE_ID) == mov_fid) {
        lp_fw_ui_set_silent(FW_UI_SETTING_PB_FILE_ID, orig_fid);
    }
}

/* Pure-RAM Wave5 MoviePlay decoder callback wrapper (FW_W5_DEC_CB_SLOT_VA).
 * Installed strictly while redirect_active==1, restored unconditionally on exit.
 * Aligns both Wave5 coded width/height/stride (0x40C342CC) and MOVCS_D's IMPRSZ
 * source crop (FW_MOVCS_CROP_WH_VA, set to 1920x1080 for res_class=3 by 0x40CFA2DC)
 * to true 3:2 1280x852, and marks moov parsing complete so mdat reads skip scanning. */
static void lp_pb_w5_dec_cb_wrap(uint32_t flags) {
    void (*orig)(uint32_t) = (void (*)(uint32_t))(uintptr_t)FW_W5_DEC_CB_ORIG_VA;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic == Z52_LIVE_PHOTO_MAGIC && (flags & 1u) != 0u) {
        z52_lp_pb_state_t *pb = &st->pb;
        if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_ACTIVE) {
            __atomic_store_n(&pb->mp_moov_done, 1u, __ATOMIC_RELEASE);
            uint32_t dec_w = pb->mov_w;
            uint32_t dec_h = (pb->mov_h + 15u) & ~15u;
            if (dec_w >= 256u && dec_w <= 1920u && dec_h >= 128u && dec_h <= 1088u &&
                (dec_w != 1920u || dec_h != 1088u)) {
                volatile uint8_t *w5d = (volatile uint8_t *)(uintptr_t)FW_W5_DEC_CTX_VA;
                if ((w5d[FW_W5_DEC_CTX_INIT_OFF] & 1u) != 0u) {
                    *(volatile uint32_t *)(void *)(w5d + FW_W5_DEC_CTX_WIDTH_OFF)  = dec_w;
                    *(volatile uint32_t *)(void *)(w5d + FW_W5_DEC_CTX_HEIGHT_OFF) = dec_h;
                    *(volatile uint32_t *)(void *)(w5d + FW_W5_DEC_CTX_STRIDE_OFF) = dec_w;
                    volatile uint16_t *crop = (volatile uint16_t *)(uintptr_t)FW_MOVCS_CROP_WH_VA;
                    crop[0] = (uint16_t)pb->mov_w;
                    crop[1] = (uint16_t)pb->mov_h;
                    pb->w5_dec_patches++;
                }
            }
        }
    }
    orig(flags);
}

static inline int32_t lp_pb_open_wrap_common(uint64_t open_orig_va, uint64_t close_orig_va,
                                             uint64_t seek_orig_va, int is_nctg,
                                             uint64_t a0, uint32_t mode) {
    int32_t (*orig_open)(uint64_t, uint32_t) = (int32_t (*)(uint64_t, uint32_t))(uintptr_t)open_orig_va;
    int32_t (*orig_close)(int32_t) = (int32_t (*)(int32_t))(uintptr_t)close_orig_va;
    int32_t (*orig_seek)(int32_t, int64_t, uint32_t) =
        (int32_t (*)(int32_t, int64_t, uint32_t))(uintptr_t)seek_orig_va;
    int32_t fd = orig_open(a0, mode);
    if (fd >= 0 && fd < 2) {
        z52_live_photo_state_t *st = lp_state();
        if (st->magic == Z52_LIVE_PHOTO_MAGIC) {
            z52_lp_pb_state_t *pb = &st->pb;
            if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_ACTIVE) {
                uint32_t mp_base = pb->mp_base;
                if (mp_base != 0u) {
                    uint32_t *pos = is_nctg ? pb->nctg_pos : pb->mp_pos;
                    pos[fd] = 0u;
                    if (orig_seek(fd, (int64_t)mp_base, 0u) != 0) {
                        (void)orig_close(fd);
                        return -1;
                    }
                }
            }
        }
    }
    return fd;
}

static inline int32_t lp_pb_seek_wrap_common(uint64_t seek_orig_va, int is_nctg,
                                             int32_t fd, int64_t off, uint32_t whence) {
    int32_t (*orig_seek)(int32_t, int64_t, uint32_t) =
        (int32_t (*)(int32_t, int64_t, uint32_t))(uintptr_t)seek_orig_va;
    if (fd >= 0 && fd < 2) {
        z52_live_photo_state_t *st = lp_state();
        if (st->magic == Z52_LIVE_PHOTO_MAGIC) {
            z52_lp_pb_state_t *pb = &st->pb;
            if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_ACTIVE) {
                uint32_t mp_base = pb->mp_base;
                uint32_t mp_len  = pb->mp_len;
                if (mp_base != 0u && mp_len != 0u) {
                    uint32_t *pos = is_nctg ? pb->nctg_pos : pb->mp_pos;
                    uint32_t new_pos = 0u;
                    if (!z52_lp_pb_tail_seek_calc(pos[fd], mp_len, off, whence, &new_pos)) {
                        return -1;
                    }
                    int32_t rc = orig_seek(fd, (int64_t)mp_base + (int64_t)new_pos, 0u);
                    if (rc == 0) pos[fd] = new_pos;
                    return rc;
                }
            }
        }
    }
    return orig_seek(fd, off, whence);
}

static inline int32_t lp_pb_read_wrap_common(uint64_t orig_va, int is_nctg, int32_t fd,
                                             void *buf, uint32_t len, uint32_t *out_got) {
    int32_t (*orig)(int32_t, void *, uint32_t, uint32_t *) =
        (int32_t (*)(int32_t, void *, uint32_t, uint32_t *))(uintptr_t)orig_va;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic == Z52_LIVE_PHOTO_MAGIC) {
        z52_lp_pb_state_t *pb = &st->pb;
        if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_ACTIVE) {
            uint32_t mp_base = pb->mp_base;
            uint32_t mp_len  = pb->mp_len;
            if (mp_base != 0u && mp_len != 0u && fd >= 0 && fd < 2) {
                uint32_t *pos = is_nctg ? pb->nctg_pos : pb->mp_pos;
                uint32_t avail = (pos[fd] < mp_len) ? (mp_len - pos[fd]) : 0u;
                if (avail == 0u) {
                    if (out_got) *out_got = 0u;
                    return 0;
                }
                if (len > avail) len = avail;
                int32_t rc = orig(fd, buf, len, out_got);
                if (rc == 0 && out_got) pos[fd] += *out_got;
                return rc;
            }
            int32_t rc = orig(fd, buf, len, out_got);
            if (rc == 0 && buf && out_got && *out_got >= 4u &&
                pb->mov_mebx_trim != 0u &&
                !__atomic_load_n(&pb->mp_moov_done, __ATOMIC_ACQUIRE)) {
                if (z52_lp_pb_trim_moov_buf((uint8_t *)buf, *out_got, pb->mov_moov_size, pb->mov_mebx_trim)) {
                    pb->mebx_trims++;
                }
            }
            return rc;
        }
    }
    return orig(fd, buf, len, out_got);
}

/* NCTG reader vtable wrappers (FW_NCTG_VTABLE_VA: open=0x406C73B0, read=0x406C7498, seek=0x406C75C8) */
static int32_t lp_pb_nctg_open_wrap(uint64_t a0, uint32_t mode) {
    return lp_pb_open_wrap_common(FW_NCTG_VTABLE_OPEN_ORIG_VA, FW_NCTG_VTABLE_CLOSE_ORIG_VA,
                                  FW_NCTG_VTABLE_SEEK_ORIG_VA, 1, a0, mode);
}
static int32_t lp_pb_nctg_read_wrap(int32_t fd, void *buf, uint32_t len, uint32_t *out_got) {
    return lp_pb_read_wrap_common(FW_NCTG_VTABLE_READ_ORIG_VA, 1, fd, buf, len, out_got);
}
static int32_t lp_pb_nctg_seek_wrap(int32_t fd, int64_t off, uint32_t whence) {
    return lp_pb_seek_wrap_common(FW_NCTG_VTABLE_SEEK_ORIG_VA, 1, fd, off, whence);
}

/* MoviePlay reader vtable wrappers (FW_MP_VTABLE_VA -> FW_MOVFS_VTABLE_VA) */
static int32_t lp_pb_mp_open_wrap(uint64_t a0, uint32_t mode) {
    return lp_pb_open_wrap_common(FW_MP_VTABLE_OPEN_ORIG_VA, FW_MP_VTABLE_CLOSE_ORIG_VA,
                                  FW_MP_VTABLE_SEEK_ORIG_VA, 0, a0, mode);
}
static int32_t lp_pb_movfs_read_wrap(int32_t fd, void *buf, uint32_t len, uint32_t *out_got) {
    return lp_pb_read_wrap_common(FW_MP_VTABLE_READ_ORIG_VA, 0, fd, buf, len, out_got);
}
static int32_t lp_pb_mp_seek_wrap(int32_t fd, int64_t off, uint32_t whence) {
    return lp_pb_seek_wrap_common(FW_MP_VTABLE_SEEK_ORIG_VA, 0, fd, off, whence);
}

static inline void lp_pb_restore_slot(uint64_t va, uint64_t wrap_a, uint64_t wrap_b,
                                      uint64_t orig_a, uint64_t orig_b) {
    volatile uint64_t *p = (volatile uint64_t *)(uintptr_t)va;
    uint64_t cur = __atomic_load_n(p, __ATOMIC_ACQUIRE);
    if (cur == wrap_a) __atomic_store_n(p, orig_a, __ATOMIC_RELEASE);
    else if (wrap_b && cur == wrap_b) __atomic_store_n(p, orig_b, __ATOMIC_RELEASE);
}

static void lp_pb_restore_redirect(z52_live_photo_state_t *st) {
    z52_lp_pb_state_t *pb = &st->pb;
    /* 3-state CAS (ACTIVE -> RESTORING -> IDLE) prevents launch/restore overlap and
     * keeps cap_task blocked until teardown finishes + 1.0 s cooldown elapses. */
    uint32_t expected = Z52_LP_PB_REDIR_ACTIVE;
    if (!__atomic_compare_exchange_n(&pb->redirect_active, &expected, Z52_LP_PB_REDIR_RESTORING,
                                     0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return;
    }
    {
        uint64_t want = z52_mem_now_us() + 1000000ULL;
        uint64_t cur = __atomic_load_n(&st->preempt_until_us, __ATOMIC_ACQUIRE);
        while (want > cur && !__atomic_compare_exchange_n(&st->preempt_until_us, &cur, want, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {}
    }

    /* Restore pure-RAM Wave5 decoder callback & NCTG/MP/MOVFS_P vtable pointers first */
    if (pb->w5_dec_hook_installed) {
        volatile uint64_t *w5slot = (volatile uint64_t *)(uintptr_t)FW_W5_DEC_CB_SLOT_VA;
        if (*w5slot == (uint64_t)(uintptr_t)&lp_pb_w5_dec_cb_wrap) {
            __atomic_store_n(w5slot, FW_W5_DEC_CB_ORIG_VA, __ATOMIC_RELEASE);
        }
        pb->w5_dec_hook_installed = 0u;
    }
    {
        uint64_t n_op = (uint64_t)(uintptr_t)&lp_pb_nctg_open_wrap;
        uint64_t n_rd = (uint64_t)(uintptr_t)&lp_pb_nctg_read_wrap;
        uint64_t n_sk = (uint64_t)(uintptr_t)&lp_pb_nctg_seek_wrap;
        uint64_t m_op = (uint64_t)(uintptr_t)&lp_pb_mp_open_wrap;
        uint64_t m_rd = (uint64_t)(uintptr_t)&lp_pb_movfs_read_wrap;
        uint64_t m_sk = (uint64_t)(uintptr_t)&lp_pb_mp_seek_wrap;
        lp_pb_restore_slot(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_OPEN_OFF, n_op, 0ULL, FW_NCTG_VTABLE_OPEN_ORIG_VA, 0ULL);
        lp_pb_restore_slot(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_READ_OFF, n_rd, 0ULL, FW_NCTG_VTABLE_READ_ORIG_VA, 0ULL);
        lp_pb_restore_slot(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_SEEK_OFF, n_sk, 0ULL, FW_NCTG_VTABLE_SEEK_ORIG_VA, 0ULL);
        lp_pb_restore_slot(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_OPEN_OFF, m_op, 0ULL, FW_MP_VTABLE_OPEN_ORIG_VA,   0ULL);
        lp_pb_restore_slot(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_READ_OFF, m_rd, 0ULL, FW_MP_VTABLE_READ_ORIG_VA,   0ULL);
        lp_pb_restore_slot(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_SEEK_OFF, m_sk, 0ULL, FW_MP_VTABLE_SEEK_ORIG_VA,   0ULL);
        lp_pb_restore_slot(FW_MOVFS_VTABLE_VA + FW_MOVFS_VTABLE_OPEN_OFF, m_op, n_op, FW_MP_VTABLE_OPEN_ORIG_VA, FW_NCTG_VTABLE_OPEN_ORIG_VA);
        lp_pb_restore_slot(FW_MOVFS_VTABLE_VA + FW_MOVFS_VTABLE_READ_OFF, m_rd, n_rd, FW_MP_VTABLE_READ_ORIG_VA, FW_NCTG_VTABLE_READ_ORIG_VA);
        lp_pb_restore_slot(FW_MOVFS_VTABLE_VA + FW_MOVFS_VTABLE_SEEK_OFF, m_sk, n_sk, FW_MP_VTABLE_SEEK_ORIG_VA, FW_NCTG_VTABLE_SEEK_ORIG_VA);
        __atomic_store_n(&pb->mp_moov_done, 0u, __ATOMIC_RELEASE);
    }

    uint32_t orig_fid = pb->orig_fid;
    uint32_t mov_fid  = pb->mov_fid;
    uint16_t fmt_bit  = pb->is_mp4 ? FW_DCF_FMT_MP4_BIT : FW_DCF_FMT_MOV_BIT;

    lp_fw_dcf_lock();
    if (pb->nb_node != 0ULL) {
        (void)lp_pb_nb_mask(pb, orig_fid, fmt_bit, 0);
        pb->nb_node = 0ULL;
    }
    lp_fw_dcf_unlock();

    lp_pb_clear_nctg_cache(mov_fid);
    __atomic_store_n(&pb->seen_mp_active, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->exit_seen_us, 0ULL, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->leave_pb_ts_us, 0ULL, __ATOMIC_RELEASE);
    pb->mp_base = 0u;
    pb->mp_len  = 0u;
    pb->is_mp4  = 0u;

    lp_pb_restore_fid_now(pb);
    {
        uint64_t want = z52_mem_now_us() + 1000000ULL;
        uint64_t cur = __atomic_load_n(&st->preempt_until_us, __ATOMIC_ACQUIRE);
        while (want > cur && !__atomic_compare_exchange_n(&st->preempt_until_us, &cur, want, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {}
    }
    __atomic_store_n(&pb->redirect_active, Z52_LP_PB_REDIR_IDLE, __ATOMIC_RELEASE);
}

static void lp_pb_check_exit(z52_live_photo_state_t *st) {
    z52_lp_pb_state_t *pb = &st->pb;
    if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) != Z52_LP_PB_REDIR_ACTIVE) {
        return;
    }

    uint16_t kind = 0u, page_id = 0u;
    int has_pg = lp_pb_read_page(&kind, &page_id);
    int in_pb  = (has_pg && kind == FW_PB_PAGE_KIND) ? 1 : 0;
    int in_mp  = (has_pg && z52_lp_pb_is_movieplay_page(kind, page_id)) ? 1 : 0;
    int mp_act = (lp_pb_movieplay_active() != 0u) ? 1 : 0;
    int w5_act = lp_pb_w5_busy();
    uint64_t now = z52_mem_now_us();

    if (in_mp || mp_act) {
        __atomic_store_n(&pb->seen_mp_active, 1u, __ATOMIC_RELEASE);
        __atomic_store_n(&pb->exit_seen_us, 0ULL, __ATOMIC_RELEASE);
    }

    /* Card unmounted / swapped -> restore immediately */
    uint32_t cur_mgen = z52_fs_mount_gen(pb->saved_drive);
    if ((cur_mgen & 1u) == 0u || cur_mgen != pb->redirect_mgen) {
        lp_pb_restore_redirect(st);
        return;
    }

    /* Exited Playback mode (e.g. half-shutter from MoviePlay -> LiveView):
     * Wait until BOTH MoviePlay (!mp_act) AND Wave5 HW (!w5_act) have fully closed
     * + 250 ms grace (with 3.0 s safety ceiling) before restoring vtables/nb_mask. */
    if (!in_pb) {
        lp_pb_restore_fid_now(pb);
        uint64_t lts = __atomic_load_n(&pb->leave_pb_ts_us, __ATOMIC_ACQUIRE);
        if (lts == 0ULL) {
            lts = now;
            __atomic_store_n(&pb->leave_pb_ts_us, lts, __ATOMIC_RELEASE);
        }
        if (!mp_act && !w5_act) {
            uint64_t es = __atomic_load_n(&pb->exit_seen_us, __ATOMIC_ACQUIRE);
            if (es == 0ULL) {
                __atomic_store_n(&pb->exit_seen_us, now, __ATOMIC_RELEASE);
            } else if (now - es >= 250000ULL) {
                lp_pb_restore_redirect(st);
            }
        } else if (now - lts >= 3000000ULL) {
            lp_pb_restore_redirect(st);
        }
        return;
    }

    /* Launch failed / timed out without ever entering MoviePlay -> restore cleanly */
    if (!__atomic_load_n(&pb->seen_mp_active, __ATOMIC_ACQUIRE)) {
        if (now - pb->launch_ts_us >= 3000000ULL) {
            pb->last_pb_err = 9u;
            lp_pb_restore_redirect(st);
        }
        return;
    }

    /* MoviePlay has stopped and page left MoviePlay:
     * Restore 0x4810 -> orig_fid silently right away, then keep vtables/nb_mask/Slots 21-23
     * intact until Wave5 hardware (!w5_act) has fully closed + 250 ms grace (3.0 s ceiling). */
    if (!in_mp && !mp_act) {
        lp_pb_restore_fid_now(pb);
        uint64_t lts = __atomic_load_n(&pb->leave_pb_ts_us, __ATOMIC_ACQUIRE);
        if (lts == 0ULL) {
            lts = now;
            __atomic_store_n(&pb->leave_pb_ts_us, lts, __ATOMIC_RELEASE);
        }
        if (!w5_act) {
            uint64_t es = __atomic_load_n(&pb->exit_seen_us, __ATOMIC_ACQUIRE);
            if (es == 0ULL) {
                __atomic_store_n(&pb->exit_seen_us, now, __ATOMIC_RELEASE);
            } else if (now - es >= 250000ULL) {
                lp_pb_restore_redirect(st);
            }
        } else if (now - lts >= 3000000ULL) {
            lp_pb_restore_redirect(st);
        }
    } else {
        __atomic_store_n(&pb->leave_pb_ts_us, 0ULL, __ATOMIC_RELEASE);
    }
}

/* Executes strictly on the Playback App Task thread (identical context to stock MoviePlay launch). */
static void lp_pb_launch_movieplay(z52_live_photo_state_t *st, uint32_t orig_fid,
                                   char drive, uint32_t file_num, uint16_t cur_page_id,
                                   uint32_t mgen, const z52_lp_pb_cache_entry_t *ent) {
    z52_lp_pb_state_t *pb = &st->pb;
    if (!ent || __atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE)) return;

    /* 1. Release Live Photo Wave5 + WM8962 audio before MoviePlay brings up decoder/audio */
    z52_lp_preempt_all(st);
    lp_pb_sync_badge(st, 0u);

    uint8_t is_mp4 = ent->is_mp4 ? 1u : 0u;
    char real_path[Z52_LP_PB_REAL_PATH_CAP];
    int real_ok = is_mp4 ? z52_lp_pb_format_real_android_path(drive, file_num, real_path)
                         : z52_lp_pb_format_real_mov_path(drive, file_num, real_path);
    if (!real_ok) {
        pb->last_pb_err = 1u;
        pb->plays_failed++;
        return;
    }

    /* 2. Read ASCII path of orig_fid via stock DCF ref, then release ref immediately
     * (never mutate or pin a stock dcf_ref across MoviePlay!). */
    void *ref = lp_fw_dcf_get_ref(orig_fid);
    if (!ref) {
        pb->last_pb_err = 2u;
        pb->plays_failed++;
        return;
    }
    const char *orig_path = lp_fw_dcf_ref_get_path(ref);
    char virt_path[Z52_LP_PB_PATH_CAP];
    int path_ok = (orig_path && z52_lp_pb_make_virt_path(orig_path, is_mp4, virt_path)) ? 1 : 0;
    lp_fw_dcf_put_ref(ref);
    if (!path_ok) {
        pb->last_pb_err = 3u;
        pb->plays_failed++;
        return;
    }

    uint32_t mov_fid = z52_lp_pb_make_media_fid(orig_fid, is_mp4);
    uint16_t fmt_bit = is_mp4 ? FW_DCF_FMT_MP4_BIT : FW_DCF_FMT_MOV_BIT;

    /* 3. Under DCF global lock, set bit 5 (MOV) or bit 7 (MP4) on the DCF node format_mask (+0x24)
     * and publish redirect state BEFORE releasing lock (identical to Z8 nb_start). */
    lp_fw_dcf_lock();
    uint16_t *mask_ptr = (z52_fs_mount_gen(drive) == mgen) ? lp_pb_nb_mask(pb, orig_fid, fmt_bit, 1) : (uint16_t *)0;
    if (!mask_ptr) {
        lp_fw_dcf_unlock();
        pb->last_pb_err = 4u;
        pb->plays_failed++;
        return;
    }
    pb->nb_node        = (uint64_t)(uintptr_t)mask_ptr;
    pb->orig_fid       = orig_fid;
    pb->mov_fid        = mov_fid;
    pb->redirect_mgen  = mgen;
    pb->mov_moov_size  = ent->moov_size;
    pb->mov_mebx_trim  = ent->mebx_trim;
    pb->mp_base        = is_mp4 ? ent->mp_base : 0u;
    pb->mp_len         = is_mp4 ? ent->mp_len : 0u;
    pb->is_mp4         = is_mp4;
    pb->nctg_pos[0]    = 0u;
    pb->nctg_pos[1]    = 0u;
    pb->mp_pos[0]      = 0u;
    pb->mp_pos[1]      = 0u;
    pb->mov_w          = ent->mov_w;
    pb->mov_h          = ent->mov_h;
    pb->saved_drive    = drive;
    __atomic_store_n(&pb->seen_mp_active, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->fid_restored, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->mp_moov_done, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->exit_seen_us, 0ULL, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->leave_pb_ts_us, 0ULL, __ATOMIC_RELEASE);
    pb->launch_ts_us   = z52_mem_now_us();
    z52_mem_copy64(pb->virt_path, virt_path, Z52_LP_PB_PATH_CAP);
    z52_mem_copy64(pb->real_path, real_path, Z52_LP_PB_REAL_PATH_CAP);
    /* Install Wave5 decoder geometry & persistent NCTG/MoviePlay vtable RAM wrappers */
    {
        volatile uint64_t *w5slot = (volatile uint64_t *)(uintptr_t)FW_W5_DEC_CB_SLOT_VA;
        if (*w5slot == FW_W5_DEC_CB_ORIG_VA) {
            __atomic_store_n(w5slot, (uint64_t)(uintptr_t)&lp_pb_w5_dec_cb_wrap, __ATOMIC_RELEASE);
            pb->w5_dec_hook_installed = 1u;
        }
        if (is_mp4) {
            volatile uint64_t *n_op = (volatile uint64_t *)(uintptr_t)(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_OPEN_OFF);
            volatile uint64_t *n_rd = (volatile uint64_t *)(uintptr_t)(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_READ_OFF);
            volatile uint64_t *n_sk = (volatile uint64_t *)(uintptr_t)(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_SEEK_OFF);
            volatile uint64_t *m_op = (volatile uint64_t *)(uintptr_t)(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_OPEN_OFF);
            volatile uint64_t *m_rd = (volatile uint64_t *)(uintptr_t)(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_READ_OFF);
            volatile uint64_t *m_sk = (volatile uint64_t *)(uintptr_t)(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_SEEK_OFF);
            if (*n_op == FW_NCTG_VTABLE_OPEN_ORIG_VA) __atomic_store_n(n_op, (uint64_t)(uintptr_t)&lp_pb_nctg_open_wrap,  __ATOMIC_RELEASE);
            if (*n_rd == FW_NCTG_VTABLE_READ_ORIG_VA) __atomic_store_n(n_rd, (uint64_t)(uintptr_t)&lp_pb_nctg_read_wrap,  __ATOMIC_RELEASE);
            if (*n_sk == FW_NCTG_VTABLE_SEEK_ORIG_VA) __atomic_store_n(n_sk, (uint64_t)(uintptr_t)&lp_pb_nctg_seek_wrap,  __ATOMIC_RELEASE);
            if (*m_op == FW_MP_VTABLE_OPEN_ORIG_VA)   __atomic_store_n(m_op, (uint64_t)(uintptr_t)&lp_pb_mp_open_wrap,    __ATOMIC_RELEASE);
            if (*m_rd == FW_MP_VTABLE_READ_ORIG_VA)   __atomic_store_n(m_rd, (uint64_t)(uintptr_t)&lp_pb_movfs_read_wrap, __ATOMIC_RELEASE);
            if (*m_sk == FW_MP_VTABLE_SEEK_ORIG_VA)   __atomic_store_n(m_sk, (uint64_t)(uintptr_t)&lp_pb_mp_seek_wrap,    __ATOMIC_RELEASE);
        } else if (ent->mebx_trim != 0u) {
            volatile uint64_t *n_rd = (volatile uint64_t *)(uintptr_t)(FW_NCTG_VTABLE_VA + FW_MOVFS_VTABLE_READ_OFF);
            volatile uint64_t *m_rd = (volatile uint64_t *)(uintptr_t)(FW_MP_VTABLE_VA   + FW_MOVFS_VTABLE_READ_OFF);
            if (*n_rd == FW_NCTG_VTABLE_READ_ORIG_VA) __atomic_store_n(n_rd, (uint64_t)(uintptr_t)&lp_pb_nctg_read_wrap,  __ATOMIC_RELEASE);
            if (*m_rd == FW_MP_VTABLE_READ_ORIG_VA)   __atomic_store_n(m_rd, (uint64_t)(uintptr_t)&lp_pb_movfs_read_wrap, __ATOMIC_RELEASE);
        }
    }
    __atomic_store_n(&pb->redirect_active, Z52_LP_PB_REDIR_ACTIVE, __ATOMIC_RELEASE);
    lp_fw_dcf_unlock();

    /* 4. Clear any stale NCTG cache entry for mov_fid so 0x406C584C parses the real
     * udta/NCDT block inside LIVE####.MOV or LVP_####.JPG via Slots 22/23. */
    lp_pb_clear_nctg_cache(mov_fid);

    /* 5. Exact stock MoviePlay launch sequence (verified at 0x4063A7F4..0x4063A810) */
    uint32_t ret_view = (cur_page_id >= FW_PB_PAGE_SINGLE_MIN && cur_page_id <= FW_PB_PAGE_SINGLE_MAX)
                            ? (uint32_t)(cur_page_id - FW_PB_PAGE_SINGLE_MIN) : 0u;
    lp_fw_ui_set_silent(FW_UI_SETTING_PB_RET_VIEW, ret_view);
    lp_fw_ui_set_silent(FW_UI_SETTING_PB_FILE_ID, mov_fid);
    lp_fw_pb_movieplay_start();
    lp_fw_pb_page_lock(1u);
    lp_fw_pb_goto_page_ex(FW_PB_PAGE_KIND, FW_PB_PAGE_MOVIE_PLAY);
    lp_fw_pb_page_lock(0u);

    pb->last_pb_err = 0u;
    pb->plays_started++;
}

/* Writable .data wrapper installed at FW_PB_APP_ACTIVE_FN_VA (replaces 0x4062E4F0). */
static void lp_pb_app_active_wrap(uint32_t msg, void *arg) {
    void (*orig)(uint32_t, void *) = (void (*)(uint32_t, void *))(uintptr_t)FW_PB_APP_ACTIVE_ORIG_VA;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) {
        orig(msg, arg);
        return;
    }

    z52_lp_pb_state_t *pb = &st->pb;

    /* Handle Playback exit messages cleanly: never queue page transitions on exit;
     * let mux_task finish vtable/nb_mask teardown once !mp_act && !w5_act + 250 ms. */
    if (msg == FW_PB_APP_MSG_EXIT_0 || msg == FW_PB_APP_MSG_EXIT_1) {
        orig(msg, arg);
        if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_ACTIVE) {
            __atomic_store_n(&st->preempt_until_us, z52_mem_now_us() + 1500000ULL, __ATOMIC_RELEASE);
            lp_pb_restore_fid_now(pb);
        }
        return;
    }

    /* Intercept physical REC button press on single-image Playback for cached Live Photos */
    if (msg == FW_PB_APP_MSG_KEY && z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
        uint8_t rec_down = (*(const volatile uint8_t *)(uintptr_t)FW_UI_KEY_REC_MASK_VA & FW_UI_KEY_REC_BIT) ? 1u : 0u;
        if (!rec_down) {
            pb->rec_latched = 0u;
        } else if (!pb->rec_latched &&
                   __atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_IDLE) {
            uint16_t kind = 0u, page_id = 0u;
            if (lp_pb_read_page(&kind, &page_id) && z52_lp_pb_is_single_page(kind, page_id)) {
                uint32_t fid = lp_fw_ui_get(FW_UI_SETTING_PB_FILE_ID);
                char drive = 'A';
                uint32_t dir_num = 0u, file_num = 0u;
                if ((fid & 0xFu) <= 3u && z52_lp_decode_file_id(fid, &drive, &dir_num, &file_num)) {
                    uint32_t mgen = z52_fs_mount_gen(drive);
                    z52_lp_pb_cache_entry_t snap_ent;
                    if ((mgen & 1u) != 0u &&
                        z52_lp_pb_cache_lookup(pb, fid, mgen, &snap_ent) &&
                        snap_ent.has_mov && snap_ent.mov_w != 0u && snap_ent.mov_h != 0u) {
                        pb->rec_latched = 1u;
                        /* Acknowledge/consume key event just like 0x4062EC68 */
                        if (arg) *(volatile uint8_t *)arg = 0u;
                        lp_pb_launch_movieplay(st, fid, drive, file_num, page_id, mgen, &snap_ent);
                        return;
                    }
                }
            }
        }
    }

    orig(msg, arg);
    lp_pb_check_exit(st);
}

static void lp_pb_sync_app_hook(z52_live_photo_state_t *st, int want_enabled) {
    z52_lp_pb_state_t *pb = &st->pb;
    volatile uint64_t *slot = (volatile uint64_t *)(uintptr_t)FW_PB_APP_ACTIVE_FN_VA;
    uint64_t wrap_va = (uint64_t)(uintptr_t)&lp_pb_app_active_wrap;
    if (want_enabled) {
        if (!__atomic_load_n(&pb->app_hook_installed, __ATOMIC_ACQUIRE)) {
            uint64_t exp = FW_PB_APP_ACTIVE_ORIG_VA;
            if (__atomic_compare_exchange_n(slot, &exp, wrap_va, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                __atomic_store_n(&pb->app_hook_installed, 1u, __ATOMIC_RELEASE);
            }
        }
    } else if (__atomic_load_n(&pb->app_hook_installed, __ATOMIC_ACQUIRE) &&
               __atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) == Z52_LP_PB_REDIR_IDLE) {
        uint64_t exp = wrap_va;
        (void)__atomic_compare_exchange_n(slot, &exp, FW_PB_APP_ACTIVE_ORIG_VA, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        __atomic_store_n(&pb->app_hook_installed, 0u, __ATOMIC_RELEASE);
    }
}

/* LiveView periodic tick: lock-free PB app hook sync ONLY (never acquire DCF/NCTG
 * mutexes on the LiveView tick thread; exit cleanup & 100LIVE_ eviction run on mux_task). */
void z52_lp_pb_tick(z52_live_photo_state_t *st) {
    if (!st) return;
    int enabled = z52_feature_enabled(Z52_FEAT_LIVE_PHOTO) ? 1 : 0;
    lp_pb_sync_app_hook(st, enabled);
}

/* Independent RTOS mux_task loop step (runs in LiveView, Playback, AND MoviePlay!).
 * Returns 1 when currently in Playback mode so mux_task uses a crisp 15 ms cadence. */
int z52_lp_pb_bg_step(z52_live_photo_state_t *st) {
    if (!st) return 0;
    z52_lp_pb_state_t *pb = &st->pb;
    int enabled = z52_feature_enabled(Z52_FEAT_LIVE_PHOTO) ? 1 : 0;

    lp_pb_check_exit(st);
    lp_pb_sync_app_hook(st, enabled);
    if (enabled) {
        lp_pb_evict_live_dir(st);
    }

    if ((*(const volatile uint8_t *)(uintptr_t)FW_UI_KEY_REC_MASK_VA & FW_UI_KEY_REC_BIT) == 0u) {
        pb->rec_latched = 0u;
    }

    uint16_t kind = 0u, page_id = 0u;
    int has_pg = lp_pb_read_page(&kind, &page_id);
    int in_pb = (has_pg && kind == FW_PB_PAGE_KIND) ? 1 : 0;

    if (!enabled || __atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) ||
        !has_pg || !z52_lp_pb_is_single_page(kind, page_id)) {
        lp_pb_sync_badge(st, 0u);
        return in_pb;
    }

    uint32_t fid = lp_fw_ui_get(FW_UI_SETTING_PB_FILE_ID);
    char drive = 'A';
    uint32_t dir_num = 0u, file_num = 0u;
    if ((fid & 0xFu) > 3u || !z52_lp_decode_file_id(fid, &drive, &dir_num, &file_num)) {
        __atomic_store_n(&pb->cur_fid, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&pb->cur_has_mov, 0u, __ATOMIC_RELEASE);
        lp_pb_sync_badge(st, 0u);
        return 1;
    }

    uint32_t mgen = z52_fs_mount_gen(drive);
    if ((mgen & 1u) == 0u) {
        __atomic_store_n(&pb->cur_fid, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&pb->cur_has_mov, 0u, __ATOMIC_RELEASE);
        lp_pb_sync_badge(st, 0u);
        return 1;
    }

    z52_lp_pb_cache_entry_t ent;
    uint8_t has_mov = 0u;
    if (z52_lp_pb_cache_lookup(pb, fid, mgen, &ent)) {
        has_mov = ent.has_mov;
    } else {
        /* We are on the background mux_task (never the UI thread), so perform SD probe directly.
         * Prefer LIVE####.MOV (Apple/Both); fall back to LVP_####.JPG (pure Android tail-view). */
        char path[Z52_LP_PB_REAL_PATH_CAP];
        z52_mem_zero(&ent, (uint32_t)sizeof(ent));
        ent.fid = fid;
        ent.mount_gen = mgen;
        if (z52_lp_pb_format_real_mov_path(drive, file_num, path) &&
            lp_pb_probe_mov(pb, path, &ent.mov_w, &ent.mov_h, &ent.moov_size, &ent.mebx_trim)) {
            ent.has_mov = 1u;
        } else if (z52_lp_pb_format_real_android_path(drive, file_num, path) &&
                   lp_pb_probe_android_jpg(pb, path, &ent.mov_w, &ent.mov_h, &ent.mp_base, &ent.mp_len)) {
            ent.has_mov = 1u;
            ent.is_mp4  = 1u;
        }
        if (z52_fs_mount_gen(drive) == mgen) {
            z52_lp_pb_cache_store(pb, &ent);
            has_mov = ent.has_mov;
        }
    }

    __atomic_store_n(&pb->cur_fid, fid, __ATOMIC_RELEASE);
    __atomic_store_n(&pb->cur_has_mov, (uint32_t)has_mov, __ATOMIC_RELEASE);
    lp_pb_sync_badge(st, has_mov);
    return 1;
}

/* =========================================================================
 * Frozen Loader v3 Slot 21 / 22 / 23 Callbacks (0 resident changes)
 * ========================================================================= */

/* Slot 21 (pb_info_record, after): return patched 36B record copy for our active mov_fid ONLY. */
void z52_live_photo_pb_info_record_after(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) return;
    z52_lp_pb_state_t *pb = &st->pb;
    if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) != Z52_LP_PB_REDIR_ACTIVE) return;

    /* regs[0] is ref + FW_DCF_REF_REC_OFF (0x50); check ref->fid at ref + 0x28 */
    uintptr_t rec_va = (uintptr_t)regs[0];
    if (rec_va < FW_DCF_REF_REC_OFF) return;
    uint32_t rec_fid = *(const volatile uint32_t *)(rec_va - FW_DCF_REF_REC_OFF + FW_DCF_REF_FID_OFF);
    if (rec_fid != pb->mov_fid) return;

    z52_lp_pb_patch_dcf_record((const uint8_t *)rec_va, pb->fake_rec, pb->mov_w, pb->mov_h);
    regs[0] = (uint64_t)(uintptr_t)pb->fake_rec;
}

/* Slots 22 & 23 (pb_fs_open / pb_fs_stat, before): redirect virtual <stem>.MOV/MP4 -> LIVE####.MOV / LVP_####.JPG. */
void z52_live_photo_pb_fs_redirect_before(uint64_t *regs) {
    if (!regs || !regs[0]) return;
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) return;
    z52_lp_pb_state_t *pb = &st->pb;
    if (__atomic_load_n(&pb->redirect_active, __ATOMIC_ACQUIRE) != Z52_LP_PB_REDIR_ACTIVE) return;

    const char **path_slot = (const char **)(uintptr_t)(regs[0] + FW_FS_RPC_REQ_PATH_OFF);
    const char *path = *path_slot;
    if (path && z52_lp_pb_path_eq_ci(path, pb->virt_path)) {
        *path_slot = pb->real_path;
    }
}

#endif /* !Z52_LP_PB_HOST_PURE_ONLY */

#ifndef Z52_CARD_CFG_H
#define Z52_CARD_CFG_H

#include <stddef.h>
#include <stdint.h>

/*
 * On-Card Dual-Copy Configuration Service (Z52/CFG0.BIN & Z52/CFG1.BIN) — v3 Batch 6a.
 *
 * Pure read-only code module (ZERO writable .data/.bss, ZERO heap, ZERO libc).
 * Strictly locked to the patch source volume and mount generation (drive, mount_gen).
 * NEVER falls back across cards or to QSD; NEVER auto-overwrites corrupt or unknown-version
 * files; NEVER creates CFG files when no card setting is dirty.
 *
 * Binary record format (Z5CF v1 dual-copy TLV record):
 *   20-byte header (little-endian):
 *     +0x00 (4 B): magic          = "Z5CF" (0x4643355A LE)
 *     +0x04 (2 B): format_version = 1 (0 => CORRUPT, != 1 => UNSUPPORTED_VERSION)
 *     +0x06 (2 B): flags          = 0
 *     +0x08 (4 B): seq            = 32-bit wrapping sequence number
 *     +0x0C (4 B): payload_len    = byte length of TLV payload
 *     +0x10 (4 B): crc32          = IEEE 802.3 CRC32 over bytes [4..15] || payload
 *   Payload:
 *     Zero or more TLV entries in strictly ascending key_id order (no duplicates):
 *       +0x00 (2 B): key_id   (u16 LE, >= 1)
 *       +0x02 (1 B): val_type (1=U8, 2=U16, 3=U32, 4=BYTES)
 *       +0x03 (1 B): val_len  (1/2/4 for fixed types, 0..255 for BYTES)
 *       +0x04 (val_len B): value bytes (LE for U16/U32)
 */

#define Z52_CARD_CFG_MAGIC_0            'Z'
#define Z52_CARD_CFG_MAGIC_1            '5'
#define Z52_CARD_CFG_MAGIC_2            'C'
#define Z52_CARD_CFG_MAGIC_3            'F'
#define Z52_CARD_CFG_FORMAT_VERSION     1u
#define Z52_CARD_CFG_HDR_BYTES          20u
#define Z52_CARD_CFG_TLV_HDR_BYTES      4u

#define Z52_CARD_CFG_TYPE_U8            1u
#define Z52_CARD_CFG_TYPE_U16           2u
#define Z52_CARD_CFG_TYPE_U32           3u
#define Z52_CARD_CFG_TYPE_BYTES         4u

#define Z52_CARD_CFG_MAX_PAYLOAD        512u
#define Z52_CARD_CFG_MAX_FILE           (Z52_CARD_CFG_HDR_BYTES + Z52_CARD_CFG_MAX_PAYLOAD)
#define Z52_CARD_CFG_CTX_MAGIC          0x43464733u  /* "CFG3" */
#define Z52_CARD_CFG_SLOT_NONE          0xFFu

/* Per-copy decode classification (CRC checked BEFORE format_version) */
#define Z52_CARD_CFG_COPY_MISSING       0
#define Z52_CARD_CFG_COPY_VALID         1
#define Z52_CARD_CFG_COPY_UNSUPPORTED   2
#define Z52_CARD_CFG_COPY_CORRUPT       3

/* Session / repository state */
#define Z52_CARD_CFG_ST_UNBOUND         0u
#define Z52_CARD_CFG_ST_EMPTY           1u  /* Both copies missing; valid empty session */
#define Z52_CARD_CFG_ST_OK              2u  /* Both copies valid (or committed cleanly) */
#define Z52_CARD_CFG_ST_OK_SINGLE_COPY  3u  /* One copy valid, other missing/corrupt */
#define Z52_CARD_CFG_ST_ALL_CORRUPT     4u  /* Defaults used; overwrite locked out */
#define Z52_CARD_CFG_ST_UNSUPPORTED     5u  /* Newer/unknown format_version; overwrite locked out */
#define Z52_CARD_CFG_ST_STALE_MOUNT     6u  /* Card removed or swapped; dirty dropped */

/* API return codes */
#define Z52_CARD_CFG_OK                 0
#define Z52_CARD_CFG_ERR_ARG            (-1)
#define Z52_CARD_CFG_ERR_NOT_FOUND      (-2)
#define Z52_CARD_CFG_ERR_TYPE           (-3)
#define Z52_CARD_CFG_ERR_NO_SPACE       (-4)
#define Z52_CARD_CFG_ERR_STALE_MOUNT    (-5)
#define Z52_CARD_CFG_ERR_RECORDING      (-6)
#define Z52_CARD_CFG_ERR_LOCKED         (-7)
#define Z52_CARD_CFG_ERR_IO             (-8)
#define Z52_CARD_CFG_ERR_VERIFY         (-9)

typedef struct z52_card_cfg_io {
    uint32_t (*mount_gen)(void *user, char drive);
    int      (*is_recording)(void *user);
    int32_t  (*ensure_dir)(void *user, char drive, uint32_t expected_gen, const char *rel_dir);
    int32_t  (*read_file_gen)(
        void *user, char drive, uint32_t expected_gen, const char *rel_path,
        void *dst, uint32_t max_len, uint32_t *out_len);
    int32_t  (*write_file_gen)(
        void *user, char drive, uint32_t expected_gen, const char *rel_path,
        const void *src, uint32_t len);
    void *user;
} z52_card_cfg_io_t;

typedef struct z52_card_cfg_ctx {
    uint32_t magic;            /* +0x00: Z52_CARD_CFG_CTX_MAGIC */
    uint32_t status;           /* +0x04: Z52_CARD_CFG_ST_* */
    uint8_t  drive;            /* +0x08: locked drive ('A'/'B'/'Q'/0) */
    uint8_t  active_slot;      /* +0x09: 0, 1, or Z52_CARD_CFG_SLOT_NONE */
    uint8_t  allow_overwrite;  /* +0x0A: 1 if writes allowed, 0 if corrupt/unsupported/stale */
    uint8_t  dirty;            /* +0x0B: 1 if RAM has uncommitted changes */
    uint32_t bound_mount_gen;  /* +0x0C: locked odd mount generation */
    uint32_t active_seq;       /* +0x10: sequence number of active copy (0 if empty) */
    uint32_t payload_len;      /* +0x14: active sorted TLV payload byte length */
    uint32_t load_count;       /* +0x18 */
    uint32_t commit_count;     /* +0x1C */
    uint32_t commit_errors;    /* +0x20 */
    int32_t  last_error;       /* +0x24 */
    uint32_t stale_drops;      /* +0x28: dirty sessions invalidated by eject/card-swap */
    uint32_t reserved[5];      /* +0x2C..+0x3F: padded to 64 B */
    uint8_t  payload[Z52_CARD_CFG_MAX_PAYLOAD];
    uint8_t  io_buf[Z52_CARD_CFG_MAX_FILE];
    uint8_t  verify_buf[Z52_CARD_CFG_MAX_FILE];
} z52_card_cfg_ctx_t;

_Static_assert(offsetof(z52_card_cfg_ctx_t, payload) == 64u, "z52_card_cfg_ctx_t header must be 64 B");
_Static_assert(sizeof(z52_card_cfg_ctx_t) <= 2048u, "z52_card_cfg_ctx_t must fit in 2048 B RAM slot");

#if defined(__has_include)
#if __has_include("z52_ram_slots.h")
#include "z52_ram_slots.h"
#endif
#endif

#ifdef Z52_RAM_CARD_CFG_VA
static inline z52_card_cfg_ctx_t *z52_card_cfg_global(void) {
    return (z52_card_cfg_ctx_t *)(uintptr_t)Z52_RAM_CARD_CFG_VA;
}
#endif

/* ---- Low-level codec helpers ---- */

uint32_t z52_card_cfg_crc32(const uint8_t *hdr_body_12, const uint8_t *payload, uint32_t payload_len);
int      z52_card_cfg_seq_is_newer(uint32_t seq_a, uint32_t seq_b);
int      z52_card_cfg_decode_copy(
    const uint8_t *raw,
    uint32_t       raw_len,
    uint32_t      *out_seq,
    const uint8_t **out_payload,
    uint32_t      *out_payload_len);
int32_t  z52_card_cfg_encode_copy(
    uint32_t       seq,
    const uint8_t *payload,
    uint32_t       payload_len,
    uint8_t       *dst,
    uint32_t       dst_cap,
    uint32_t      *out_len);

/* ---- Session lifecycle: init, load, check_session, update, commit ---- */

void    z52_card_cfg_init(z52_card_cfg_ctx_t *ctx);
int32_t z52_card_cfg_load(
    z52_card_cfg_ctx_t       *ctx,
    char                      drive,
    uint32_t                  expected_gen,
    const z52_card_cfg_io_t  *io);
int32_t z52_card_cfg_check_session(
    z52_card_cfg_ctx_t       *ctx,
    const z52_card_cfg_io_t  *io);
int32_t z52_card_cfg_commit(
    z52_card_cfg_ctx_t       *ctx,
    const z52_card_cfg_io_t  *io);

/* Convenience: bind & load strictly from resident Loader's locked (patch_drive, patch_mount_gen) */
int32_t z52_card_cfg_load_from_loader(z52_card_cfg_ctx_t *ctx, const z52_card_cfg_io_t *io);

/* ---- Typed RAM key read/update (update preserves unknown/disabled keys & sets dirty=1) ---- */

int32_t z52_card_cfg_get_u8(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint8_t *out_val);
int32_t z52_card_cfg_get_u16(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint16_t *out_val);
int32_t z52_card_cfg_get_u32(const z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint32_t *out_val);
int32_t z52_card_cfg_get_bytes(
    const z52_card_cfg_ctx_t *ctx, uint16_t key_id, void *dst, uint32_t cap, uint32_t *out_len);

int32_t z52_card_cfg_set_u8(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint8_t val);
int32_t z52_card_cfg_set_u16(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint16_t val);
int32_t z52_card_cfg_set_u32(z52_card_cfg_ctx_t *ctx, uint16_t key_id, uint32_t val);
int32_t z52_card_cfg_set_bytes(
    z52_card_cfg_ctx_t *ctx, uint16_t key_id, const void *src, uint32_t len);

#endif /* Z52_CARD_CFG_H */

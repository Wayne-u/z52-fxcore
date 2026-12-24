#ifndef Z52_WAVE5_ADDRS_H
#define Z52_WAVE5_ADDRS_H

/*
 * Layer 1: Disassembly-verified Nikon Z5 II (C1.20) EXPEED 7 Wave5 HEVC/AVC
 * hardware encoder service addresses & shared-state offsets.
 *
 * Verified against stock eg2270_0120i0.bi (SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c).
 * Pure target constants only — zero business logic.
 */

#define FW_W5_MMIO_UP                 0x16010000u   /* Active Wave5 VDI MMIO register base */
#define FW_W5_NOOP_CB_VA              0x4124F110ULL /* `mov w0, #0; ret` callback stub */

/* Wave5 service shared runtime state VAs (C1.20) */
#define FW_W5_SLOT_USED_VA            0x0A02E4A4F8ULL /* stride 0x0C: {used, coreA, coreB} */
#define FW_W5_SLOT_USED_STRIDE        0x0Cu
#define FW_W5_EOS_DONE_VA             0x0A02E4B448ULL /* u32[stream] EOS completion flag */
#define FW_W5_WSTATE_VA               0x0A02E4CB2CULL /* u32[stream]: 4=run, 5=EOS, 0=free */
#define FW_W5_INST_PTR_VA             0x0A02E4CB38ULL /* u64[stream]: retained Wave5 instance ptr */
#define FW_W5_INFO_BASE_VA            0x0A02E52F78ULL /* INFO(stream, i): stream*0x2400 + i*0x480 */
#define FW_W5_INFO_STREAM_STRIDE      0x2400u
#define FW_W5_INFO_ENTRY_STRIDE       0x0480u
#define FW_W5_INFO_RING_COUNT         9u
#define FW_W5_VDI_STRUCT_VA           0x0A02E57D08ULL /* VDI driver struct base */
#define FW_W5_VDI_ARENA_BASE_VA       0x0A02E57D30ULL /* VDI_STRUCT + 0x28 */
#define FW_W5_VDI_BASE_VA             0x0A02E57D60ULL /* VDI_STRUCT + 0x58 (== FW_W5_MMIO_UP when up) */
#define FW_W5_CLIENT_STREAM_VA        0x0A02FC57C0ULL /* u8[client]: mapped stream index (0xFF=none) */

/* Wave5 Live Photo client & geometry defaults */
#define FW_W5_LIVE_CLIENT             4u              /* Unused stock client slot */
#define FW_W5_LIVE_CODEC_HEVC         1u              /* HEVC Main 8-bit */
#define FW_W5_LIVE_ARENA_BYTES        0x01000000u     /* 16 MiB Wave5 working arena */

#endif /* Z52_WAVE5_ADDRS_H */

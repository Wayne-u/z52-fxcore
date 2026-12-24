#ifndef Z52_AUDIO_REC_ADDRS_H
#define Z52_AUDIO_REC_ADDRS_H

/*
 * Layer 1: Disassembly- & hardware-verified Nikon Z5 II (C1.20) EXPEED 7
 * photo-mode 48 kHz stereo PCM capture & WM8962 codec addresses.
 *
 * Verified against stock eg2270_0120i0.bi (ELF64 llvm-objdump-21) and live
 * Z5 II C1.20 PTP readback (service_state=1, ring_desc=0x0A1D6FE400 5x200KB).
 * Pure target constants only — zero business logic.
 */

/* SoundTest / Audio driver mailbox queue & message IDs (0x42030101..0x4203010B) */
#define FW_AUDIO_MSG_BASE             0x42030101u
#define FW_AUDIO_MSG_ROUTE            (FW_AUDIO_MSG_BASE + 0u)   /* 0x42030101 */
#define FW_AUDIO_MSG_MODE             (FW_AUDIO_MSG_BASE + 1u)   /* 0x42030102 */
#define FW_AUDIO_MSG_FORMAT           (FW_AUDIO_MSG_BASE + 3u)   /* 0x42030104 */
#define FW_AUDIO_MSG_GO               (FW_AUDIO_MSG_BASE + 5u)   /* 0x42030106 */
#define FW_AUDIO_MSG_STOP             (FW_AUDIO_MSG_BASE + 7u)   /* 0x42030108 */
#define FW_AUDIO_MSG_RING             (FW_AUDIO_MSG_BASE + 8u)   /* 0x42030109 */
#define FW_AUDIO_MSG_CHANNELS         (FW_AUDIO_MSG_BASE + 10u)  /* 0x4203010B */
#define FW_AUDIO_MSG_SHUTTER_BEEP     0x4203010Fu                /* Stock shutter/beep TX (never drop!) */

/* Audio driver native entry points & globals (C1.20) */
#define FW_AUDIO_POST_VA              0x40C80BE4ULL /* int (*)(void *msg_0x38) -> bit0=queued */
#define FW_AUDIO_GET_STATE_VA         0x40C80D08ULL /* int (*)(uint32_t *out_state) */
#define FW_AUDIO_SERVICE_STATE_VA     0x0A02E68938ULL /* u32: 1=idle, 3/5=capturing/busy */
#define FW_AUDIO_RING_DESC_VA         0x0A03352BF0ULL /* [0]=dma_ring_va, [+8]=cap, [+12]=blk, [+16]=count */

/* WM8962 audio codec 16-bit register I/O (C1.20) */
#define FW_CODEC_WRITE_VA             0x40C7FCDCULL /* int (*)(uint32_t reg, uint32_t val) -> 0=ok */
#define FW_CODEC_READ_VA              0x40C801C0ULL /* int (*)(uint32_t reg, uint16_t *val) -> 0=ok */
#define FW_WM8962_REG_ADC_VOL_L       0x0015u       /* R21: Left ADC volume (0x1C0 = 0 dB + VU) */
#define FW_WM8962_REG_ADC_VOL_R       0x0016u       /* R22: Right ADC volume (0x1C0 = 0 dB + VU) */
#define FW_WM8962_ADC_VOL_0DB         0x01C0u       /* 0 dB + VU bit */
#define FW_WM8962_ADC_VOL_MUTE        0x0100u       /* Mute + VU bit */

#endif /* Z52_AUDIO_REC_ADDRS_H */

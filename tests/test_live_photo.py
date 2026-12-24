"""Host unit tests for Continuous Live Photo (Wave5 HEVC driver + Apple/Android dual mux)."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from features.photo.live_photo.feature import LivePhotoFeature
from z52patch.image import ROOT
from z52patch.plan import plan_build
from z52patch.target import Z52_C120_PROFILE

from tests.helpers import (
    assert_aarch64_pure_ro,
    compile_and_run_host_c,
    prepare_target_gen_dir,
    write_mock_ram_slots,
)

MUX_C = ROOT / "runtime" / "codecs" / "z52_live_mux.c"
MUX_APPLE_C = ROOT / "runtime" / "codecs" / "z52_live_mux_apple.c"
MUX_ANDROID_C = ROOT / "runtime" / "codecs" / "z52_live_mux_android.c"
AAC_C = ROOT / "runtime" / "codecs" / "z52_aac_enc.c"
AUD_C = ROOT / "runtime" / "drivers" / "z52_audio_rec.c"
W5_C = ROOT / "runtime" / "drivers" / "z52_wave5.c"
BADGE_C = ROOT / "runtime" / "drivers" / "z52_osd_badge.c"
LP_DIR = ROOT / "features" / "photo" / "live_photo"
LP_SOURCES = (
    LP_DIR / "live_photo.c",
    LP_DIR / "live_photo_dcim.c",
    LP_DIR / "live_photo_hooks.c",
    LP_DIR / "live_photo_menu.c",
)


class TestLivePhotoFeature(unittest.TestCase):
    def test_feature_plan_metadata_and_lv_arbitration(self) -> None:
        plan = plan_build(["gate", "photo_fx", "live_photo"], mode="dynamic", profile="release", target=Z52_C120_PROFILE)
        ram_slots = plan.ram_slots_dict
        self.assertIn("live_photo", ram_slots)
        self.assertEqual(ram_slots["live_photo"]["size"], LivePhotoFeature.ram_bytes)
        keys = {s.spec.key for s in plan.settings}
        self.assertIn("live_photo.mode", keys)
        self.assertIn("live_photo.audio_off", keys)
        self.assertIn("live_photo.shutter_mute_off", keys)
        lv_feats = {r.feature: (r.stage, r.access) for r in plan.lv_pipeline}
        self.assertEqual(lv_feats["live_photo"], ("read_only_analysis", "read_only"))

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_live_photo_aarch64_pure_ro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gen_dir = prepare_target_gen_dir(Path(td))
            write_mock_ram_slots(
                gen_dir,
                {"gate": (0x0A165F0100, 0x640), "live_photo": (0x0A164C0000, LivePhotoFeature.ram_bytes)},
            )
            (gen_dir / "z52_settings_gen.h").write_text(
                "#ifndef Z52_SETTINGS_GEN_H\n#define Z52_SETTINGS_GEN_H\n"
                "#include <stdint.h>\n"
                "static inline uint8_t z52_setting_get_live_photo_mode(void) { return 0; }\n"
                "static inline void z52_setting_set_live_photo_mode(uint8_t v) { (void)v; }\n"
                "static inline uint8_t z52_setting_get_live_photo_audio_off(void) { return 0; }\n"
                "static inline void z52_setting_set_live_photo_audio_off(uint8_t v) { (void)v; }\n"
                "static inline uint8_t z52_setting_get_live_photo_shutter_mute_off(void) { return 0; }\n"
                "static inline void z52_setting_set_live_photo_shutter_mute_off(uint8_t v) { (void)v; }\n"
                "#endif\n",
                encoding="utf-8",
            )
            assert_aarch64_pure_ro(
                self,
                [MUX_C, MUX_APPLE_C, MUX_ANDROID_C, AAC_C, AUD_C, W5_C, BADGE_C, *LP_SOURCES],
                include_dirs=[
                    gen_dir,
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "services",
                    ROOT / "runtime" / "drivers",
                    ROOT / "runtime" / "codecs",
                    ROOT / "runtime" / "ui",
                    ROOT / "features" / "photo" / "live_photo",
                ],
            )

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_hevc_apple_and_android_mux_roundtrip_and_failure_cleanup(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "z52_live_mux.h"

#define MAX_FILES 8
#define MAX_FSIZE (256 * 1024)

typedef struct {
    char     name[64];
    uint8_t  data[MAX_FSIZE];
    uint32_t size;
    uint32_t pos;
    int      used;
    int      open;
} mem_file_t;

typedef struct {
    mem_file_t files[MAX_FILES];
    int fail_write_after;
    int writes_seen;
} mem_fs_t;

static mem_file_t *find_file(mem_fs_t *fs, const char *p) {
    for (int i = 0; i < MAX_FILES; i++) {
        if (fs->files[i].used && strcmp(fs->files[i].name, p) == 0) return &fs->files[i];
    }
    return NULL;
}

static int m_open_read(void *ctx, const char *p, int *out_fd) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    mem_file_t *f = find_file(fs, p);
    if (!f) return -1;
    f->pos = 0; f->open = 1;
    *out_fd = (int)(f - fs->files);
    return 0;
}

static int m_create_excl(void *ctx, const char *p, int *out_fd) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    if (find_file(fs, p)) return -1; /* atomic exclusive reject */
    for (int i = 0; i < MAX_FILES; i++) {
        if (!fs->files[i].used) {
            memset(&fs->files[i], 0, sizeof(fs->files[i]));
            strncpy(fs->files[i].name, p, sizeof(fs->files[i].name) - 1);
            fs->files[i].used = 1;
            fs->files[i].open = 1;
            *out_fd = i;
            return 0;
        }
    }
    return -2;
}

static int m_read(void *ctx, int fd, void *buf, uint32_t len, uint32_t *out_got) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    mem_file_t *f = &fs->files[fd];
    uint32_t avail = (f->pos < f->size) ? (f->size - f->pos) : 0;
    if (avail > len) avail = len;
    memcpy(buf, f->data + f->pos, avail);
    f->pos += avail;
    *out_got = avail;
    return 0;
}

static int m_write(void *ctx, int fd, const void *buf, uint32_t len, uint32_t *out_put) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    if (fs->fail_write_after > 0 && ++fs->writes_seen >= fs->fail_write_after) {
        *out_put = 0;
        return -1;
    }
    mem_file_t *f = &fs->files[fd];
    if (f->pos + len > MAX_FSIZE) return -1;
    memcpy(f->data + f->pos, buf, len);
    f->pos += len;
    if (f->pos > f->size) f->size = f->pos;
    *out_put = len;
    return 0;
}

static int m_seek(void *ctx, int fd, uint64_t off, uint64_t *out_pos) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    fs->files[fd].pos = (uint32_t)off;
    if (out_pos) *out_pos = off;
    return 0;
}

static int m_close(void *ctx, int fd) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    fs->files[fd].open = 0;
    return 0;
}

static int m_remove(void *ctx, const char *p) {
    mem_fs_t *fs = (mem_fs_t *)ctx;
    mem_file_t *f = find_file(fs, p);
    if (!f) return -1;
    f->used = 0;
    return 0;
}

static int contains_bytes(const uint8_t *hay, uint32_t hlen, const void *needle, uint32_t nlen) {
    if (nlen == 0 || nlen > hlen) return 0;
    for (uint32_t i = 0; i + nlen <= hlen; i++) {
        if (memcmp(hay + i, needle, nlen) == 0) return 1;
    }
    return 0;
}

/* Build a minimal stock-like JPEG with EXIF (Orientation + MakerNote 128B + blank UserComment 32B) + SOS + EOI + MPO tail */
static uint32_t make_stock_jpeg(uint8_t *buf) {
    uint32_t p = 0;
    buf[p++] = 0xFF; buf[p++] = 0xD8; /* SOI */
    uint32_t app1_pos = p;
    buf[p++] = 0xFF; buf[p++] = 0xE1;
    buf[p++] = 0; buf[p++] = 0; /* length patched later */
    memcpy(buf + p, "Exif\0\0", 6); p += 6;
    uint32_t tiff = p;
    /* Big-endian TIFF header */
    buf[p++] = 'M'; buf[p++] = 'M'; buf[p++] = 0; buf[p++] = 42;
    buf[p++] = 0; buf[p++] = 0; buf[p++] = 0; buf[p++] = 8;
    /* IFD0: 2 entries (0x0112 Orientation=6, 0x8769 ExifIFD) */
    buf[p++] = 0; buf[p++] = 2;
    uint8_t e_orient[12] = { 0x01,0x12, 0x00,0x03, 0,0,0,1, 0x00,0x06, 0,0 };
    memcpy(buf + p, e_orient, 12); p += 12;
    uint32_t exif_ifd_off = 8 + 2 + 24 + 4;
    uint8_t e_exif[12] = { 0x87,0x69, 0x00,0x04, 0,0,0,1, 0,0,0,(uint8_t)exif_ifd_off };
    memcpy(buf + p, e_exif, 12); p += 12;
    memset(buf + p, 0, 4); p += 4;
    /* ExifIFD: 2 entries (0x927C MakerNote 128B, 0x9286 UserComment 32B) */
    uint32_t mn_off = exif_ifd_off + 2 + 24 + 4;
    uint32_t uc_off = mn_off + 128;
    buf[p++] = 0; buf[p++] = 2;
    uint8_t e_mn[12] = { 0x92,0x7C, 0x00,0x07, 0,0,0,128, 0,0,0,(uint8_t)mn_off };
    memcpy(buf + p, e_mn, 12); p += 12;
    uint8_t e_uc[12] = { 0x92,0x86, 0x00,0x07, 0,0,0,32, 0,0,0,(uint8_t)uc_off };
    memcpy(buf + p, e_uc, 12); p += 12;
    memset(buf + p, 0, 4); p += 4;
    memcpy(buf + tiff + mn_off, "Nikon\0\2\0", 8);
    memset(buf + tiff + uc_off, ' ', 32);
    p = tiff + uc_off + 32;
    uint32_t seglen = p - (app1_pos + 2);
    buf[app1_pos + 2] = (uint8_t)(seglen >> 8);
    buf[app1_pos + 3] = (uint8_t)(seglen & 0xFF);
    /* SOS + dummy scan + EOI */
    buf[p++] = 0xFF; buf[p++] = 0xDA; buf[p++] = 0; buf[p++] = 6; buf[p++] = 1; buf[p++] = 2; buf[p++] = 3; buf[p++] = 4;
    buf[p++] = 0x11; buf[p++] = 0x22; buf[p++] = 0x33;
    buf[p++] = 0xFF; buf[p++] = 0xD9; /* EOI */
    /* Trailing MPO preview bytes */
    memcpy(buf + p, "MPOTAIL_KEEP_ME!", 16); p += 16;
    return p;
}

int main(void) {
    static mem_fs_t fs;
    static uint8_t work[320 * 1024];
    static uint8_t iobuf[128 * 1024];
    static int16_t pcm_samples[4096 * 2];
    memset(&fs, 0, sizeof(fs));

    /* Synthesize 4096 frames (~85 ms) of 48 kHz stereo tone */
    for (uint32_t i = 0; i < 4096u; i++) {
        int32_t l = (int32_t)((i * 37u) & 255u) * 80 - 10240;
        int32_t r = (int32_t)((i * 53u) & 255u) * 80 - 10240;
        pcm_samples[i * 2u] = (int16_t)l;
        pcm_samples[i * 2u + 1u] = (int16_t)r;
    }
    z52_live_pcm_t pcm = { pcm_samples, 4096u, 1000000ULL };

    /* Seed stock JPEG */
    strcpy(fs.files[0].name, "A:\\DCIM\\100NCZ52\\DSC_0042.JPG");
    fs.files[0].used = 1;
    fs.files[0].size = make_stock_jpeg(fs.files[0].data);

    /* Synthetic HEVC Annex-B AUs: AU0 has VPS(32)+SPS(33)+PPS(34)+IDR(19), AU1..2 have TRAIL(1) */
    static const uint8_t au0[] = {
        0,0,0,1, 0x40,0x01, 0x0C,0x01,0xFF,0xFF, /* VPS type 32 */
        0,0,0,1, 0x42,0x01, 0x01,0x01,0x60,0x00, /* SPS type 33 */
        0,0,0,1, 0x44,0x01, 0xC1,0x73,           /* PPS type 34 */
        0,0,0,1, 0x26,0x01, 0xAA,0xBB,0xCC,0xDD  /* IDR_W_RADL type 19 */
    };
    static const uint8_t au1[] = { 0,0,0,1, 0x02,0x01, 0x11,0x22,0x33 };
    static const uint8_t au2[] = { 0,0,0,1, 0x02,0x01, 0x44,0x55,0x66 };
    z52_live_au_t aus[3] = {
        { au0, sizeof(au0), 1000000ULL, 1u },
        { au1, sizeof(au1), 1033333ULL, 0u },
        { au2, sizeof(au2), 1066666ULL, 0u },
    };

    z52_live_io_ops_t io = {
        &fs, m_open_read, m_create_excl, m_read, m_write, m_seek, m_close, m_remove, NULL, NULL
    };

    char uuid[37];
    z52_live_format_uuid(uuid, 0x1122334455667788ULL, 0x99AABBCCDDEEFF00ULL);
    assert(strlen(uuid) == 36 && uuid[8] == '-' && uuid[13] == '-' && uuid[18] == '-' && uuid[23] == '-');

    /* 1. Apple Live Photo JPEG + MOV (with 48 kHz 24-bit LE lpcm track) */
    uint32_t orient = 0;
    assert(z52_live_mux_apple_jpeg_copy(&io, "A:\\DCIM\\100NCZ52\\DSC_0042.JPG",
                                        "A:\\DCIM\\100LIVE_\\LIVE0042.JPG", uuid,
                                        iobuf, sizeof(iobuf), &orient) == 0);
    assert(orient == 6u);
    mem_file_t *ajpg = find_file(&fs, "A:\\DCIM\\100LIVE_\\LIVE0042.JPG");
    assert(ajpg != NULL && ajpg->size == fs.files[0].size);
    assert(contains_bytes(ajpg->data, ajpg->size, "Apple iOS", 9));
    assert(contains_bytes(ajpg->data, ajpg->size, uuid, 36));
    assert(contains_bytes(ajpg->data, ajpg->size, "MPOTAIL_KEEP_ME!", 16));

    assert(z52_live_mux_apple_mov(&io, "A:\\DCIM\\100LIVE_\\LIVE0042.MOV",
                                  aus, 3, 1280, 852, orient, 1033333ULL, uuid, &pcm,
                                  work, sizeof(work), iobuf, sizeof(iobuf)) == 0);
    mem_file_t *amov = find_file(&fs, "A:\\DCIM\\100LIVE_\\LIVE0042.MOV");
    assert(amov != NULL && amov->size > 4096u * 6u);
    assert(contains_bytes(amov->data, amov->size, "hvc1", 4));
    assert(contains_bytes(amov->data, amov->size, "hvcC", 4));
    assert(contains_bytes(amov->data, amov->size, "mebx", 4));
    assert(contains_bytes(amov->data, amov->size, "soun", 4));
    assert(contains_bytes(amov->data, amov->size, "lpcm", 4));
    assert(contains_bytes(amov->data, amov->size, "com.apple.quicktime.content.identifier", 38));
    assert(contains_bytes(amov->data, amov->size, "com.apple.quicktime.still-image-time", 36));
    assert(contains_bytes(amov->data, amov->size, uuid, 36));

    /* Video-only fallback when pcm == NULL */
    assert(z52_live_mux_apple_mov(&io, "A:\\DCIM\\100LIVE_\\LIVE0043.MOV",
                                  aus, 3, 1280, 852, orient, 1033333ULL, uuid, NULL,
                                  work, sizeof(work), iobuf, sizeof(iobuf)) == 0);
    mem_file_t *amov_vo = find_file(&fs, "A:\\DCIM\\100LIVE_\\LIVE0043.MOV");
    assert(amov_vo != NULL && !contains_bytes(amov_vo->data, amov_vo->size, "lpcm", 4));

    /* Exclusive create refuses overwriting existing file */
    assert(z52_live_mux_apple_mov(&io, "A:\\DCIM\\100LIVE_\\LIVE0042.MOV",
                                  aus, 3, 1280, 852, orient, 1033333ULL, uuid, &pcm,
                                  work, sizeof(work), iobuf, sizeof(iobuf)) < 0);

    /* 2. Android Motion Photo single-file JPEG (with 48 kHz stereo mp4a AAC-LC track) */
    assert(z52_live_mux_android_jpeg(&io, "A:\\DCIM\\100NCZ52\\DSC_0042.JPG",
                                     "A:\\DCIM\\100NCZ52\\LVP_0042.JPG",
                                     aus, 3, 1280, 852, 1033333ULL, &pcm,
                                     work, sizeof(work), iobuf, sizeof(iobuf)) == 0);
    mem_file_t *andf = find_file(&fs, "A:\\DCIM\\100NCZ52\\LVP_0042.JPG");
    assert(andf != NULL && andf->size > fs.files[0].size);
    assert(contains_bytes(andf->data, andf->size, "GCamera:MotionPhoto=\"1\"", 23));
    assert(contains_bytes(andf->data, andf->size, "oplus_8388608", 13));
    assert(contains_bytes(andf->data, andf->size, "hvc1", 4));
    assert(contains_bytes(andf->data, andf->size, "mp4a", 4));
    assert(contains_bytes(andf->data, andf->size, "esds", 4));
    static const uint8_t asc_48k_stereo[2] = { 0x11, 0x90 };
    assert(contains_bytes(andf->data, andf->size, asc_48k_stereo, 2));
    assert(contains_bytes(andf->data, andf->size, "SEFT", 4));

    /* Android video-only fallback when pcm == NULL */
    assert(z52_live_mux_android_jpeg(&io, "A:\\DCIM\\100NCZ52\\DSC_0042.JPG",
                                     "A:\\DCIM\\100NCZ52\\LVP_0043.JPG",
                                     aus, 3, 1280, 852, 1033333ULL, NULL,
                                     work, sizeof(work), iobuf, sizeof(iobuf)) == 0);
    mem_file_t *andf_vo = find_file(&fs, "A:\\DCIM\\100NCZ52\\LVP_0043.JPG");
    assert(andf_vo != NULL && !contains_bytes(andf_vo->data, andf_vo->size, "mp4a", 4));

    /* 3. Write failure cleans up incomplete file */
    fs.fail_write_after = 1;
    fs.writes_seen = 0;
    assert(z52_live_mux_apple_mov(&io, "A:\\DCIM\\100LIVE_\\LIVE0099.MOV",
                                  aus, 3, 1280, 852, 1, 1033333ULL, uuid, &pcm,
                                  work, sizeof(work), iobuf, sizeof(iobuf)) < 0);
    assert(find_file(&fs, "A:\\DCIM\\100LIVE_\\LIVE0099.MOV") == NULL);

    printf("LIVE_PHOTO_MUX_OK\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            hpath = Path(td) / "harness.c"
            hpath.write_text(harness, encoding="utf-8")
            res = compile_and_run_host_c(
                self,
                [hpath, MUX_C, MUX_APPLE_C, MUX_ANDROID_C, AAC_C],
                include_dirs=[ROOT / "runtime" / "codecs"],
            )
        self.assertIn("LIVE_PHOTO_MUX_OK", res.stdout)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_aac_encoder_and_audio_ring_freeze(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "z52_aac_enc.h"
#include "z52_audio_rec.h"

z52_audio_rec_t *z52_audio_rec_context(void) { return NULL; }

int main(void) {
    static z52_aac_enc_t enc;
    static int16_t pcm[1024 * 2];
    static uint8_t out1[Z52_AAC_MAX_FRAME_OUT];
    static uint8_t out2[Z52_AAC_MAX_FRAME_OUT];

    /* 1. Silence frame */
    z52_aac_enc_init(&enc);
    memset(pcm, 0, sizeof(pcm));
    int n1 = z52_aac_enc_frame(&enc, pcm, out1, sizeof(out1));
    assert(n1 > 4 && n1 <= (int)Z52_AAC_MAX_FRAME_OUT);
    assert((out1[0] >> 5) == 1u); /* ID_CPE = 0b001 */

    /* 2. Stereo tone frames (verify MDCT overlap-add energy & non-silence bitrate) */
    for (uint32_t i = 0; i < 1024u; i++) {
        pcm[i * 2u]     = (int16_t)(((i * 19u) & 255u) * 100 - 12800);
        pcm[i * 2u + 1u] = (int16_t)(((i * 41u) & 255u) * 100 - 12800);
    }
    int n2 = z52_aac_enc_frame(&enc, pcm, out2, sizeof(out2));
    assert(n2 > n1 && n2 >= 120 && n2 <= (int)Z52_AAC_MAX_FRAME_OUT);
    assert((out2[0] >> 5) == 1u);
    int n3 = z52_aac_enc_frame(&enc, pcm, out2, sizeof(out2));
    assert(n3 >= 120 && n3 <= (int)Z52_AAC_MAX_FRAME_OUT);

    /* 3. Audio preemption filter contract (allow own, 0x4203010F shutter/beep, >=0x42030110 ISR) */
    static z52_audio_rec_t rec;
    static uint8_t stage_dummy[16];
    static int16_t ring[Z52_AUD_RING_FRAMES * 2u];
    static int16_t frozen[4096u * 2u];
    z52_audio_rec_init(&rec, stage_dummy, 0x1C0u);
    z52_aud_msg_t foreign;
    memset(&foreign, 0, sizeof(foreign));
    foreign.id = 0x42030106u; /* GO */
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 0); /* IDLE never preempts */
    rec.phase = Z52_AUD_PHASE_RUNNING;
    assert(z52_audio_rec_should_preempt(&rec, &rec.msg[0]) == 0); /* own message allowed */
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 1);    /* competing session preempts */
    foreign.id = 0x42030101u;
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 1);
    foreign.id = 0x4203010Eu;
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 1);
    foreign.id = 0x4203010Fu; /* stock shutter/beep TX must NEVER preempt */
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 0);
    foreign.id = 0x42030116u; /* audio DMA ISR notification must NEVER preempt */
    assert(z52_audio_rec_should_preempt(&rec, &foreign) == 0);

    /* 4. Audio ring freeze across wraparound boundary */
    rec.pcm_ring = ring;
    /* Place 48000 valid frames wrapping across ring end: start at RING_FRAMES - 2000 */
    uint32_t wr = 46000u;
    rec.ring_wr_frame = wr;
    rec.ring_valid_frames = 48000u;
    rec.ring_total_pushed = 48000ULL;
    rec.ring_first_us = 1000000ULL; /* covers [1000000, 2000000) us */
    uint32_t base_idx = (wr + Z52_AUD_RING_FRAMES - rec.ring_valid_frames) % Z52_AUD_RING_FRAMES;
    for (uint32_t i = 0; i < 48000u; i++) {
        uint32_t idx = (base_idx + i) % Z52_AUD_RING_FRAMES;
        ring[idx * 2u] = (int16_t)(i & 0x7FFF);
        ring[idx * 2u + 1u] = (int16_t)(-(int32_t)(i & 0x7FFF));
    }
    /* Freeze 2000..4000 frames crossing the wraparound at frame 2000 */
    uint64_t t_start = 1000000ULL + (1500ULL * 1000000ULL) / 48000ULL;
    uint64_t t_end   = 1000000ULL + (3500ULL * 1000000ULL) / 48000ULL;
    uint32_t got = 0;
    uint64_t out_first = 0;
    assert(z52_audio_rec_freeze_window(&rec, t_start, t_end, frozen, 4096u, &got, &out_first) == 0);
    assert(got >= 1998u && got <= 2002u);
    assert(frozen[0] >= 1499 && frozen[0] <= 1501);
    assert(frozen[0] == -frozen[1]);
    /* Sample 600 into frozen is past the ring boundary (frame ~2100) */
    assert(frozen[600 * 2] == (int16_t)(frozen[0] + 600));

    printf("AAC_AND_AUDIO_RING_OK\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            gen_dir = prepare_target_gen_dir(Path(td))
            hpath = Path(td) / "harness_aac.c"
            hpath.write_text(harness, encoding="utf-8")
            res = compile_and_run_host_c(
                self,
                [hpath, AAC_C, AUD_C],
                include_dirs=[
                    gen_dir,
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "drivers",
                    ROOT / "runtime" / "codecs",
                ],
            )
        self.assertIn("AAC_AND_AUDIO_RING_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()

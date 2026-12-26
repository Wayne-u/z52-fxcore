"""Unit tests for Custom Shutter Sound (prepare_wav.py, ShutterSoundFeature, PCM bounds & AArch64 build)."""
from __future__ import annotations

import math
import re
import struct
import subprocess
import tempfile
import unittest
import wave
import zlib
from pathlib import Path

from features.audio.shutter_sound.feature import ShutterSoundFeature
from firmware.z52_c120.symbols import FW_FUNCS
from tests.helpers import compile_and_run_host_c, prepare_target_gen_dir, write_mock_ram_slots
from tools import prepare_wav
from z52patch.linker import compile_and_link
from z52patch.menu_gen import allocate_menu_items

ROOT = Path(__file__).resolve().parents[1]
SHUTTER_DIR = ROOT / "features" / "audio" / "shutter_sound"


def _write_test_wav(
    path: Path,
    *,
    channels: int,
    sampwidth: int,
    framerate: int,
    n_frames: int,
    freq_hz: float = 1000.0,
) -> None:
    buf = bytearray()
    for i in range(n_frames):
        s = math.sin(2.0 * math.pi * freq_hz * (i / framerate))
        for ch in range(channels):
            val = s * (0.8 if ch == 0 else 0.5)
            if sampwidth == 1:
                buf.append(max(0, min(255, int(round(val * 127.0 + 128.0)))))
            elif sampwidth == 2:
                buf.extend(struct.pack("<h", max(-32768, min(32767, int(round(val * 32767.0))))))
            else:
                raise ValueError(f"Unsupported test sampwidth: {sampwidth}")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(bytes(buf))


class TestPrepareWav(unittest.TestCase):
    def test_mono_8bit_22050hz_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "mono8.wav"
            _write_test_wav(wav_path, channels=1, sampwidth=1, framerate=22050, n_frames=500, freq_hz=880.0)
            pcm, meta = prepare_wav.convert_wav_to_pcm(wav_path)
            self.assertEqual(len(pcm), prepare_wav.SLOT8_MAX_BYTES)
            self.assertLessEqual(len(pcm), 7712)
            self.assertEqual(meta["out_rate"], 48000)
            self.assertEqual(meta["out_frames"], 1928)
            self.assertEqual(meta["crc32"], zlib.crc32(pcm) & 0xFFFFFFFF)
            # Mono input should produce L == R across all stereo frames
            non_zero = 0
            for i in range(0, len(pcm), 4):
                l, r = struct.unpack_from("<hh", pcm, i)
                self.assertEqual(l, r)
                if l != 0:
                    non_zero += 1
            self.assertGreater(non_zero, 100)

    def test_stereo_16bit_44100hz_truncation_and_fade(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "long_stereo16.wav"
            # 100 ms @ 44.1 kHz -> must truncate to 7,712 B (40.17 ms @ 48 kHz)
            _write_test_wav(wav_path, channels=2, sampwidth=2, framerate=44100, n_frames=4410, freq_hz=600.0)
            pcm, meta = prepare_wav.convert_wav_to_pcm(wav_path)
            self.assertEqual(len(pcm), 7712)
            self.assertEqual(meta["out_bytes"], 7712)
            # Last stereo frame should be faded down to ~0
            last_l, last_r = struct.unpack_from("<hh", pcm, len(pcm) - 4)
            self.assertLessEqual(abs(last_l), 2)
            self.assertLessEqual(abs(last_r), 2)
            # Stereo channels remain distinct earlier in the clip
            l0, r0 = struct.unpack_from("<hh", pcm, 40)
            self.assertNotEqual(l0, r0)

    def test_short_wav_no_pad_and_cli_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            wav_path = td_path / "short.wav"
            out_bin = td_path / "out.pcm"
            out_hdr = td_path / "out.h"
            _write_test_wav(wav_path, channels=1, sampwidth=2, framerate=48000, n_frames=400, freq_hz=1200.0)

            rc = prepare_wav.main([
                str(wav_path),
                "--out-bin", str(out_bin),
                "--out-header", str(out_hdr),
                "--symbol", "k_test_pcm",
                "--no-pad",
            ])
            self.assertEqual(rc, 0)
            raw = out_bin.read_bytes()
            self.assertEqual(len(raw), 400 * 4)
            self.assertLessEqual(len(raw), 7712)
            hdr_text = out_hdr.read_text(encoding="utf-8")
            self.assertIn("k_test_pcm[1600]", hdr_text)
            self.assertIn(f"0x{zlib.crc32(raw) & 0xFFFFFFFF:08X}u", hdr_text)

    def test_builtin_presets_distinct_and_within_bounds(self) -> None:
        leica = prepare_wav.synthesize_leica_m()
        dslr = prepare_wav.synthesize_mech_dslr()
        film = prepare_wav.synthesize_film_click()

        for name, buf in (("leica", leica), ("dslr", dslr), ("film", film)):
            self.assertEqual(len(buf), 7712, f"{name} must be exact 7,712 B")
            self.assertLessEqual(len(buf), 7712)
            self.assertTrue(any(b != 0 for b in buf), f"{name} must be non-silent")

        crcs = {zlib.crc32(b) & 0xFFFFFFFF for b in (leica, dslr, film)}
        self.assertEqual(len(crcs), 3, "All 3 built-in presets must have distinct waveforms")

        # Verify committed shutter_pcm.h matches freshly generated header
        hdr_path = SHUTTER_DIR / "shutter_pcm.h"
        self.assertTrue(hdr_path.is_file(), "features/audio/shutter_sound/shutter_pcm.h missing")
        hdr_text = hdr_path.read_text(encoding="utf-8")
        self.assertIn("#define Z52_SHUTTER_PCM_BYTES   7712u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(leica) & 0xFFFFFFFF:08X}u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(dslr) & 0xFFFFFFFF:08X}u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(film) & 0xFFFFFFFF:08X}u", hdr_text)
        # Verify each C array dimension is <= 7712
        dims = [int(m) for m in re.findall(r"k_z52_shutter_pcm_\w+\[(\d+)\]", hdr_text)]
        self.assertEqual(dims, [7712, 7712, 7712])


class TestShutterSoundFeature(unittest.TestCase):
    def test_feature_metadata_and_menu_spec(self) -> None:
        feat = ShutterSoundFeature()
        self.assertEqual(feat.name, "shutter_sound")
        self.assertEqual(feat.domain, "audio")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_shutter_sound_tick")
        self.assertEqual(feat.ram_bytes, 98304)
        self.assertEqual(feat.MENU_ITEM_ID, 12183)
        self.assertEqual(feat.MENU_LABEL_EN, "Shutter sound")
        self.assertEqual(feat.MENU_LABEL_ZH, "自定义快门音")

        items = feat.menu_items()
        self.assertEqual(len(items), 3)
        spec = items[0]
        self.assertEqual(spec.id, "shutter_sound")
        self.assertEqual(spec.title.en, "Shutter sound")
        self.assertEqual(spec.title.zh, "自定义快门音")
        self.assertEqual(tuple(o.en for o in spec.widget.options[:4]), ("OFF", "Leica M", "Mech DSLR", "Film Click"))
        self.assertEqual(spec.widget.get_fn, "z52_shutter_sound_menu_get")
        self.assertEqual(spec.widget.pick_fn, "z52_shutter_sound_menu_pick")
        self.assertEqual(items[1].id, "shutter_sound_vol")
        self.assertEqual(items[1].widget_kind, "choice")
        self.assertEqual(items[2].id, "shutter_sound_mgr")
        self.assertEqual(items[2].widget_kind, "asset_manager")

        alloc = allocate_menu_items(items, stock_count=46)
        self.assertEqual(len(alloc), 3)
        self.assertEqual(alloc[0]["capacity"], 17)
        self.assertEqual(alloc[1]["capacity"], 5)
        self.assertEqual(alloc[2]["capacity"], 64)

    def test_aarch64_compile_and_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gen_dir = prepare_target_gen_dir(Path(td))
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([ShutterSoundFeature()], target=Z52_C120_PROFILE),
                gen_dir / "z52_settings_gen.h",
            )
            write_mock_ram_slots(gen_dir, {"shutter_sound": (0x0A16580000, 0x18000)})
            stub_c = gen_dir / "dispatch_stub.c"
            stub_c.write_text("void z52_modules_tick(void) {}\n", encoding="utf-8")

            blob, syms, _relocs = compile_and_link(
                [
                    ROOT / "runtime" / "core" / "z52_gate.c",
                    ROOT / "runtime" / "services" / "z52_persist.c",
                    ROOT / "runtime" / "services" / "z52_fs.c",
                    ROOT / "runtime" / "services" / "z52_fs_replace.c",
                    ROOT / "runtime" / "services" / "z52_crc32.c",
                    ROOT / "runtime" / "services" / "z52_str.c",
                    ROOT / "runtime" / "ui" / "z52_ui_kit.c",
                    ROOT / "runtime" / "codecs" / "z52_wav_io.c",
                    SHUTTER_DIR / "shutter_sound.c",
                    stub_c,
                ],
                cave_va=0x408D4000,
                limit_va=0x40900000,
                external_symbols=FW_FUNCS,
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime" / "core",
                    ROOT / "runtime" / "services",
                    ROOT / "runtime" / "drivers",
                    ROOT / "runtime" / "ui",
                    ROOT / "runtime" / "codecs",
                    SHUTTER_DIR,
                    gen_dir,
                ],
            )
            self.assertGreater(len(blob), 3 * 7712)
            self.assertIn("z52_shutter_sound_tick", syms)
            self.assertIn("z52_shutter_sound_menu_get", syms)
            self.assertIn("z52_shutter_sound_menu_pick", syms)

    def test_host_runtime_behavior_controls_slots_and_silent_mode(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "fw_api.h"
#undef FW_MOVIE_REC_STATE_VA
#include "z52_fs.h"
#include "z52_wav_io.h"
#undef Z52_UI_SHARED_RAM_VA
#undef FW_PERSIST_WORD_VA
#undef FW_PERSIST_WORD3_VA
#undef Z52_STATE_RAM_VA

static uint8_t  g_core_ram[0x100] __attribute__((aligned(64)));
static uint32_t g_persist_word1 = 0u;
static uint32_t g_persist_word3 = 0u;
#define Z52_STATE_RAM_VA           ((uintptr_t)g_core_ram)
#define FW_PERSIST_WORD_VA         ((uintptr_t)&g_persist_word1)
#define FW_PERSIST_WORD3_VA        ((uintptr_t)&g_persist_word3)

static uint8_t  g_state_ram[0x18000] __attribute__((aligned(64)));
static uint8_t  g_ui_ram[0x4000] __attribute__((aligned(64)));
static uint64_t g_slots_mem[16] __attribute__((aligned(64)));
static uint32_t g_shutter_en   = 0u;
static uint32_t g_shutter_type = 2u;
static uint32_t g_shutter_vol  = 0u;
static uint32_t g_silent_mode  = 0u;
static int      g_armed        = 0;
static uint16_t g_persist_raw  = 0u;

#define Z52_RAM_SHUTTER_SOUND_VA   ((uintptr_t)g_state_ram)
#define Z52_RAM_SHUTTER_SOUND_SIZE 0x18000u
#define Z52_UI_SHARED_RAM_VA       ((uintptr_t)g_ui_ram)
#define Z52_SHUTTER_SLOTS_VA       ((uintptr_t)g_slots_mem)
#define Z52_SHUTTER_SND_EN_VA      ((uintptr_t)&g_shutter_en)
#define Z52_SHUTTER_SND_TYPE_VA    ((uintptr_t)&g_shutter_type)
#define Z52_SHUTTER_VOL_VA         ((uintptr_t)&g_shutter_vol)
#undef FW_SILENT_MODE_VA
#define FW_SILENT_MODE_VA          ((uintptr_t)&g_silent_mode)

/* Stubs for gate, persist, fs, wav_io */
void z52_gate_arm_from_menu(void) { g_armed = 1; }
int  z52_feature_enabled(uint32_t bit) { (void)bit; return g_armed; }
int  z52_persist_read_raw(uint16_t *out) { *out = g_persist_raw; return 1; }
void z52_persist_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    g_persist_raw = (uint16_t)((g_persist_raw & ~(mask << shift)) | ((val & mask) << shift));
}
void fw_save_settings(void) {}
uint32_t z52_ui_effective_lang(void) { return 1u; }
int  z52_fs_is_mounted(void) { return 0; }
int32_t z52_fs_mkdir_p(const char *p, char d) { (void)p; (void)d; return 0; }
int32_t z52_fs_list_dir(const char *d, const char *e, z52_fs_dir_item_t *o, uint32_t m, uint32_t *c, char *dr) {
    (void)d; (void)e; (void)o; (void)m; if (c) *c = 0u; if (dr) *dr = 0; return 0;
}
#include "z52_crc32.c"
#include "z52_str.c"
#include "z52_ui_kit.c"
int32_t z52_zsm_read_header(uint32_t s, z52_zsm_header_t *h) { (void)s; (void)h; return -2; }
int32_t z52_zsm_load_slot(uint32_t s, uint8_t *p, uint32_t *len, z52_zsm_header_t *h) { (void)s; (void)p; (void)len; (void)h; return -2; }
int32_t z52_zsm_delete_slot(uint32_t s) { (void)s; return 0; }
int32_t z52_wav_import_to_slot(const z52_fs_dir_item_t *i, char d, uint32_t s, uint8_t *st, char *n, uint32_t nc, char *sn, uint32_t snc) {
    (void)i; (void)d; (void)s; (void)st; (void)n; (void)nc; (void)sn; (void)snc; return -2;
}

#include "shutter_sound.c"

int main(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    volatile z52_shutter_slot_desc_t *hw  = (volatile z52_shutter_slot_desc_t *)g_slots_mem;

    /* 1. Initial tick in Stock mode: slots remain empty, stock controls untouched */
    z52_shutter_sound_tick();
    assert(ram->state.applied_mode == Z52_SHUTTER_MODE_STOCK);
    assert(g_shutter_en == 0u);
    assert(g_shutter_type == 2u);
    assert(g_shutter_vol == 0u);
    assert(hw[7].ptr == 0ULL && hw[7].byte_len == 0u);

    /* 2. Pick Leica M with empty stock slots & beep OFF (vol==0) */
    z52_shutter_sound_menu_open();
    z52_shutter_sound_menu_pick(Z52_SHUTTER_MODE_LEICA);
    assert(g_armed == 1);
    assert(ram->state.applied_mode == Z52_SHUTTER_MODE_LEICA);
    assert(ram->state.slots_redirected == 0xFFu);
    assert(ram->state.active_pcm_crc32 == Z52_SHUTTER_CRC_LEICA);
    assert(g_shutter_en == 1u);
    assert(g_shutter_type == 0u);
    assert(g_shutter_vol == Z52_SHUTTER_DEFAULT_VOL);
    uint64_t expected_buf = (uint64_t)(uintptr_t)&ram->custom_pcm[0];
    for (int i = 0; i < 8; i++) {
        assert(hw[i].ptr == expected_buf);
        assert(hw[i].byte_len == Z52_SHUTTER_PCM_BYTES);
    }

    /* 3. Silent mode ON must suppress shutter_en (0x220A) after periodic verify */
    g_silent_mode = 1u;
    for (uint32_t t = 0u; t < Z52_SHUTTER_VERIFY_DIV; t++) {
        z52_shutter_sound_tick();
    }
    assert(g_shutter_en == 0u);

    /* 4. Silent mode OFF restores shutter_en=1; late Audio Manager overwrite self-heals & backs up */
    g_silent_mode = 0u;
    hw[7].ptr = 0x0A05555000ULL;
    hw[7].byte_len = 4096u;
    for (uint32_t t = 0u; t < Z52_SHUTTER_VERIFY_DIV; t++) {
        z52_shutter_sound_tick();
    }
    assert(g_shutter_en == 1u);
    assert((ram->state.slots_backed_up & (1u << 7)) != 0u);
    assert(hw[7].ptr == expected_buf && hw[7].byte_len == Z52_SHUTTER_PCM_BYTES);

    /* 5. Pick Stock restores backed-up slot 7, clears empty slots 0..6, and restores controls */
    z52_shutter_sound_menu_pick(Z52_SHUTTER_MODE_STOCK);
    assert(ram->state.applied_mode == Z52_SHUTTER_MODE_STOCK);
    assert(ram->state.slots_redirected == 0u);
    assert(ram->state.active_pcm_crc32 == 0u);
    assert(hw[7].ptr == 0x0A05555000ULL && hw[7].byte_len == 4096u);
    assert(hw[0].ptr == 0ULL && hw[0].byte_len == 0u);
    assert(g_shutter_en == 0u);
    assert(g_shutter_type == 2u);
    assert(g_shutter_vol == 0u);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            from z52patch.settings_gen import collect_and_validate_settings, generate_settings_header
            from z52patch.target import Z52_C120_PROFILE
            generate_settings_header(
                collect_and_validate_settings([ShutterSoundFeature()], target=Z52_C120_PROFILE),
                td_path / "z52_settings_gen.h",
            )
            compile_and_run_host_c(
                self,
                harness,
                include_dirs=[td_path, SHUTTER_DIR],
                extra_flags=("-Wall", "-Wextra", "-DZ52_I18N_HOST_TEST"),
                work_dir=td_path,
                exe_name="host_test",
            )


if __name__ == "__main__":
    unittest.main()

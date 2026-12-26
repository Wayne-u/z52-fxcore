"""Layer 1: Pure Nikon Z5 II (C1.20) SNOR host word & typed settings layout catalog.

Contains ONLY target-firmware storage facts (verified u8 host items in Group 0x0F,
fixed bit slices, format magic, and retired key IDs). Zero Layer-2 imports.

All 4 host items are verified u8 properties (descriptor type 0, size 1, read with ldrb):
  - Word 1: 0x0F0B @ FW_PERSIST_WORD_VA  (0x0A03EA2374)
  - Word 2: 0x0F20 @ FW_PERSIST_WORD2_VA (0x0A03EA23C8)
  - Word 3: 0x0F2C @ FW_PERSIST_WORD3_VA (0x0A03EA23F8)
  - Word 4: 0x0F4B @ FW_PERSIST_WORD4_VA (0x0A03EA2584)

Production format magic stays 0xA000 (101b) because the 4-word bit layout is unchanged
and frozen inside resident Loader v3 (z52_persist.c). Any
unknown 3-bit format tag is classified as UNKNOWN_FORMAT and falls back to defaults
without auto-clearing or overwriting SNOR at boot.
"""
from __future__ import annotations

from .symbols import FW_DATA

SNOR_MAGIC_MASK: int = 0xE000
SNOR_MAGIC_VAL: int = 0xA000
SNOR_PAYLOAD_BITS: int = 13
SNOR_PAYLOAD_MASK: int = (1 << SNOR_PAYLOAD_BITS) - 1

SNOR_WORDS: dict[int, dict[str, object]] = {
    1: {
        "word": 1,
        "host_item": 0x0F0B,
        "va": FW_DATA.PERSIST_WORD_VA,
        "va_macro": "FW_PERSIST_WORD_VA",
        "magic": SNOR_MAGIC_VAL,
        "payload_bits": SNOR_PAYLOAD_BITS,
        "use_w1_api": True,
    },
    2: {
        "word": 2,
        "host_item": 0x0F20,
        "va": FW_DATA.PERSIST_WORD2_VA,
        "va_macro": "FW_PERSIST_WORD2_VA",
        "magic": SNOR_MAGIC_VAL,
        "payload_bits": SNOR_PAYLOAD_BITS,
        "use_w1_api": False,
    },
    3: {
        "word": 3,
        "host_item": 0x0F2C,
        "va": FW_DATA.PERSIST_WORD3_VA,
        "va_macro": "FW_PERSIST_WORD3_VA",
        "magic": SNOR_MAGIC_VAL,
        "payload_bits": SNOR_PAYLOAD_BITS,
        "use_w1_api": False,
    },
    4: {
        "word": 4,
        "host_item": 0x0F4B,
        "va": FW_DATA.PERSIST_WORD4_VA,
        "va_macro": "FW_PERSIST_WORD4_VA",
        "magic": SNOR_MAGIC_VAL,
        "payload_bits": SNOR_PAYLOAD_BITS,
        "use_w1_api": False,
    },
}

# Canonical SNOR bit-slice assignments for C1.20 body-bound settings.
# Every registered SNOR SettingSpec resolves its (word, shift, mask) from this table.
SNOR_KEY_LAYOUT: dict[str, dict[str, int]] = {
    # Word 1 (0x0F0B)
    "false_color.mode": {"word": 1, "shift": 0, "mask": 0x3, "encoding_version": 1},
    "shutter_sound.volume": {"word": 1, "shift": 2, "mask": 0x7, "encoding_version": 1},
    "false_color.photo_en": {"word": 1, "shift": 5, "mask": 0x1, "encoding_version": 1},
    "nraw_opengate.quality": {"word": 1, "shift": 6, "mask": 0x3, "encoding_version": 1},
    "log.mode": {"word": 1, "shift": 8, "mask": 0x3, "encoding_version": 1},
    "nraw_opengate.format": {"word": 1, "shift": 10, "mask": 0x3, "encoding_version": 1},
    "photo_lut.base_mode": {"word": 1, "shift": 12, "mask": 0x1, "encoding_version": 1},
    # Word 2 (0x0F20)
    "live_photo.audio_off": {"word": 2, "shift": 0, "mask": 0x1, "encoding_version": 1},
    "live_photo.shutter_mute_off": {"word": 2, "shift": 1, "mask": 0x1, "encoding_version": 1},
    # Reserved for PR #3 (not yet registered):
    #   bit  2     : h265_opengate.mode (shift=2, mask=0x1)
    #   bits 3..4  : pcnnp_af.mode      (shift=3, mask=0x3)
    "lv_scopes.zebra": {"word": 2, "shift": 5, "mask": 0x3, "encoding_version": 1},
    "lv_scopes.hist": {"word": 2, "shift": 7, "mask": 0x1, "encoding_version": 1},
    "nraw_opengate.restore_tag": {"word": 2, "shift": 8, "mask": 0x1F, "encoding_version": 1},
    # Word 3 (0x0F2C)
    "photo_fx.mist": {"word": 3, "shift": 0, "mask": 0x7, "encoding_version": 1},
    "photo_fx.grain": {"word": 3, "shift": 3, "mask": 0x7, "encoding_version": 1},
    "photo_lut.strength": {"word": 3, "shift": 6, "mask": 0x3, "encoding_version": 1},
    "shutter_sound.mode": {"word": 3, "shift": 8, "mask": 0x1F, "encoding_version": 1},
    # Word 4 (0x0F4B)
    "photo_lut.slot": {"word": 4, "shift": 0, "mask": 0x1F, "encoding_version": 1},
    "log_lut.slot": {"word": 4, "shift": 5, "mask": 0x1F, "encoding_version": 1},
    "live_photo.mode": {"word": 4, "shift": 10, "mask": 0x7, "encoding_version": 1},
}

# Permanently retired / reserved setting key IDs that may NEVER be reused.
#   0x0001: legacy Word 1 shutter_sound 2-bit slot (migrated to Word 3)
#   0x0002: legacy Word 2 4-bit photo_lut slot (migrated to Word 4)
#   0x0003: legacy Word 2 4-bit log_lut slot (migrated to Word 4)
SETTINGS_RETIRED_KEY_IDS: frozenset[int] = frozenset({0x0001, 0x0002, 0x0003})

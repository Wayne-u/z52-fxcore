"""Zero-recompression HSFC+ C15/C30 HE RAW Pre-Release Capture feature.

Native Nikon UI linkage (zero new menus, zero new SNOR bits):
- Reads stock normal image quality preference (0x06000502: RAW / RAW+JPEG / JPEG).
- Keeps backend pipeline at M+0x294 == 3 (zero secondary TENC, all 4 previews intact).
- Uses all 7 verified Loader v3 still logical slots (IDs 30..36, 10 physical ROM sites).
- All concrete C1.20 addresses come strictly from Layer 1 (firmware/z52_c120/symbols.py).
"""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent


class RawPrecaptureFeature(Feature):
    name = "raw_precapture"
    domain = "photo"
    description = "Zero-recompression HSFC+ C15/C30 HE RAW Pre-Release Capture (native quality linkage)"
    supported_targets = ("z52_c120",)
    required_capabilities = ("c120_still_precap",)
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_still.c",
        ROOT / "runtime" / "drivers" / "z52_hud.c",
        FEAT_DIR / "raw_precapture.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_raw_precap_tick"
    ram_bytes = 5888
    ram_align = 64

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        h = lambda key, fn, stage="before", purpose="": t.make_hook(
            key, fn, stage=stage, priority=50, purpose=purpose, feature=self.name
        )
        return [
            # Slot 30 (P1): TDEC early E release conditional skip
            h("tdec_e_rel", "z52_raw_precap_tdec_e_rel_before", "before", "TDEC early E release ownership transfer"),
            # Slot 31 (P5): Frame destructor E release conditional skip
            h("frame_dtor_e", "z52_raw_precap_frame_dtor_e_before", "before", "Frame destructor E UAF / double-free guard"),
            # Slot 32 (P2): Still file ID reservation
            h("still_reserve", "z52_raw_precap_reserve_before", "before", "Backpressure check & local Q mode override for RAW/RAW+JPEG"),
            h("still_reserve", "z52_raw_precap_reserve_after", "after", "Restore Q & commit actual reserved G1 file IDs"),
            # Slot 33 (P3a/P3b shared): File service entry prepare
            h("file_prep_0", "z52_raw_precap_file_prep_before", "before", "G1 NEF entry[0..6] descriptor redirection"),
            h("file_prep_1", "z52_raw_precap_file_prep_before", "before", "Pass through PTP file preparation"),
            h("file_prep_0", "z52_raw_precap_file_prep_after", "after", "Capture G1 NEF header length"),
            h("file_prep_1", "z52_raw_precap_file_prep_after", "after", "Pass through excluded PTP route"),
            # Slot 34 (P4a/P4b shared): File service write & retry tracking
            h("file_write_0", "z52_raw_precap_file_write_before", "before", "Track G1 file write start"),
            h("file_write_1", "z52_raw_precap_file_write_before", "before", "Pass through PTP write start"),
            h("file_write_0", "z52_raw_precap_file_write_after", "after", "Track G1 write completion & single-owner E release"),
            h("file_write_1", "z52_raw_precap_file_write_after", "after", "Pass through PTP writes and retries"),
            # Slot 35 (P6a): FE->BE metadata handoff
            h("fe_be_handoff", "z52_raw_precap_handoff_before", "before", "Capture FE->BE handoff A/M pointers"),
            h("fe_be_handoff", "z52_raw_precap_handoff_after", "after", "Evaluate R1 admission matrix & fix cat=3 metadata"),
            # Slot 36 (P6b_1/P6b_2 shared): Precap full-press ring/live submit
            h("precap_submit_0", "z52_raw_precap_submit_before", "before", "Validate HE strip & bind ring precap frame to batch"),
            h("precap_submit_1", "z52_raw_precap_submit_before", "before", "Validate HE strip & bind live/post frame to batch"),
            # Slot 37: Unlock Flag 0x1B / 0x20E HSFC+ predicate 0x2F in C15/C30
            h("flag_pred_eval", "z52_raw_precap_flag_pred_before", "before", "Bypass Flag 0x1B/0x20E pred[0x2F] when C15/C30 FX SDR eligible"),
            # Slot 38: Image Quality 0x02D unsupported row removal / restore
            h("qual_menu_hide", "z52_raw_precap_qual_menu_hide_before", "before", "Capture 0x02D window pointer before row hide"),
            h("qual_menu_hide", "z52_raw_precap_qual_menu_hide_after", "after", "Hide unsupported formats in 0x02D during C15/C30 and restore outside"),
            # Slots 39 & 40: LCD & EVF i-menu quality unsupported option filter
            h("imenu_qual_lcd", "z52_raw_precap_imenu_qual_before", "before", "Disable unsupported formats in LCD i-menu during C15/C30"),
            h("imenu_qual_evf", "z52_raw_precap_imenu_qual_before", "before", "Disable unsupported formats in EVF i-menu during C15/C30"),
            # Slot 41: LiveView HUD real quality property 0x2403 (RAW+N=1, RAW=3, NORM=6)
            *(
                h(f"lv_hud_qual_{i}", "z52_raw_precap_lv_hud_qual_after", "after",
                  "Report real C15/C30 format to LiveView HUD quality & size widgets")
                for i in range(3)
            ),
            # Slot 42: Photo Menu 0x01A right-hand label & 0x02D cursor sync
            *(
                h(f"qual_pref_idx_{i}", "z52_raw_precap_qual_pref_idx_after", "after",
                  "Sync 0x01A parent quality label and 0x02D cursor with real C15/C30 format")
                for i in range(2)
            ),
        ]

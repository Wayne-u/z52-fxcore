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


def _bl_pair(t: TargetProfile, hook_key: str) -> tuple[int, int]:
    entry = t.require_hook(hook_key, feature="raw_precapture")
    return int(entry[0]), int(entry[1])


def _cond_skip_tuple(t: TargetProfile, hook_key: str) -> tuple[int, int, int, int]:
    entry = t.require_hook(hook_key, feature="raw_precapture")
    assert len(entry) == 5 and entry[2] == "b_cond_skip"
    return int(entry[0]), int(entry[1]), int(entry[3]), int(entry[4])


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
        p1_va, p1_ft, p1_skip, p1_insn = _cond_skip_tuple(t, "tdec_e_rel")
        p5_va, p5_ft, p5_skip, p5_insn = _cond_skip_tuple(t, "frame_dtor_e")
        p2_va, p2_fn = _bl_pair(t, "still_reserve")
        p3a_va, p3a_fn = _bl_pair(t, "file_prep_0")
        p3b_va, p3b_fn = _bl_pair(t, "file_prep_1")
        p4a_va, p4a_fn = _bl_pair(t, "file_write_0")
        p4b_va, p4b_fn = _bl_pair(t, "file_write_1")
        p6a_va, p6a_fn = _bl_pair(t, "fe_be_handoff")
        p6b0_va, p6b0_fn = _bl_pair(t, "precap_submit_0")
        p6b1_va, p6b1_fn = _bl_pair(t, "precap_submit_1")

        # UI / HUD slots 37..42
        u_flag_va, u_flag_ft, u_flag_skip, u_flag_insn = _cond_skip_tuple(t, "flag_pred_eval")
        u_hide_va, u_hide_fn = _bl_pair(t, "qual_menu_hide")
        u_im_lcd_va, u_im_lcd_ft, u_im_lcd_skip, u_im_lcd_insn = _cond_skip_tuple(t, "imenu_qual_lcd")
        u_im_evf_va, u_im_evf_ft, u_im_evf_skip, u_im_evf_insn = _cond_skip_tuple(t, "imenu_qual_evf")
        u_lv_hud_sites = [_bl_pair(t, f"lv_hud_qual_{i}") for i in range(3)]
        u_pref_idx_sites = [_bl_pair(t, f"qual_pref_idx_{i}") for i in range(2)]

        return [
            # Slot 30 (P1): TDEC early E release conditional skip
            HookSpec(
                target_va=p1_va,
                orig_callee=p1_ft,
                fn="z52_raw_precap_tdec_e_rel_before",
                stage="before",
                priority=50,
                purpose="TDEC early E release ownership transfer",
                kind="b_cond_skip",
                skip_va=p1_skip,
                orig_insn=p1_insn,
            ),
            # Slot 31 (P5): Frame destructor E release conditional skip
            HookSpec(
                target_va=p5_va,
                orig_callee=p5_ft,
                fn="z52_raw_precap_frame_dtor_e_before",
                stage="before",
                priority=50,
                purpose="Frame destructor E UAF / double-free guard",
                kind="b_cond_skip",
                skip_va=p5_skip,
                orig_insn=p5_insn,
            ),
            # Slot 32 (P2): Still file ID reservation
            HookSpec(
                target_va=p2_va,
                orig_callee=p2_fn,
                fn="z52_raw_precap_reserve_before",
                stage="before",
                priority=50,
                purpose="Backpressure check & local Q mode override for RAW/RAW+JPEG",
            ),
            HookSpec(
                target_va=p2_va,
                orig_callee=p2_fn,
                fn="z52_raw_precap_reserve_after",
                stage="after",
                priority=50,
                purpose="Restore Q & commit actual reserved G1 file IDs",
            ),
            # Slot 33 (P3a/P3b shared): File service entry prepare
            HookSpec(
                target_va=p3a_va,
                orig_callee=p3a_fn,
                fn="z52_raw_precap_file_prep_before",
                stage="before",
                priority=50,
                purpose="G1 NEF entry[0..6] descriptor redirection",
            ),
            HookSpec(
                target_va=p3b_va,
                orig_callee=p3b_fn,
                fn="z52_raw_precap_file_prep_before",
                stage="before",
                priority=50,
                purpose="Pass through PTP file preparation",
            ),
            HookSpec(
                target_va=p3a_va,
                orig_callee=p3a_fn,
                fn="z52_raw_precap_file_prep_after",
                stage="after",
                priority=50,
                purpose="Capture G1 NEF header length",
            ),
            HookSpec(
                target_va=p3b_va,
                orig_callee=p3b_fn,
                fn="z52_raw_precap_file_prep_after",
                stage="after",
                priority=50,
                purpose="Pass through excluded PTP route",
            ),
            # Slot 34 (P4a/P4b shared): File service write & retry tracking
            HookSpec(
                target_va=p4a_va,
                orig_callee=p4a_fn,
                fn="z52_raw_precap_file_write_before",
                stage="before",
                priority=50,
                purpose="Track G1 file write start",
            ),
            HookSpec(
                target_va=p4b_va,
                orig_callee=p4b_fn,
                fn="z52_raw_precap_file_write_before",
                stage="before",
                priority=50,
                purpose="Pass through PTP write start",
            ),
            HookSpec(
                target_va=p4a_va,
                orig_callee=p4a_fn,
                fn="z52_raw_precap_file_write_after",
                stage="after",
                priority=50,
                purpose="Track G1 write completion & single-owner E release",
            ),
            HookSpec(
                target_va=p4b_va,
                orig_callee=p4b_fn,
                fn="z52_raw_precap_file_write_after",
                stage="after",
                priority=50,
                purpose="Pass through PTP writes and retries",
            ),
            # Slot 35 (P6a): FE->BE metadata handoff
            HookSpec(
                target_va=p6a_va,
                orig_callee=p6a_fn,
                fn="z52_raw_precap_handoff_before",
                stage="before",
                priority=50,
                purpose="Capture FE->BE handoff A/M pointers",
            ),
            HookSpec(
                target_va=p6a_va,
                orig_callee=p6a_fn,
                fn="z52_raw_precap_handoff_after",
                stage="after",
                priority=50,
                purpose="Evaluate R1 admission matrix & fix cat=3 metadata",
            ),
            # Slot 36 (P6b_1/P6b_2 shared): Precap full-press ring/live submit
            HookSpec(
                target_va=p6b0_va,
                orig_callee=p6b0_fn,
                fn="z52_raw_precap_submit_before",
                stage="before",
                priority=50,
                purpose="Validate HE strip & bind ring precap frame to batch",
            ),
            HookSpec(
                target_va=p6b1_va,
                orig_callee=p6b1_fn,
                fn="z52_raw_precap_submit_before",
                stage="before",
                priority=50,
                purpose="Validate HE strip & bind live/post frame to batch",
            ),
            # Slot 37: Unlock Flag 0x1B / 0x20E HSFC+ predicate 0x2F in C15/C30
            HookSpec(
                target_va=u_flag_va,
                orig_callee=u_flag_ft,
                fn="z52_raw_precap_flag_pred_before",
                stage="before",
                priority=50,
                purpose="Bypass Flag 0x1B/0x20E pred[0x2F] when C15/C30 FX SDR eligible",
                kind="b_cond_skip",
                skip_va=u_flag_skip,
                orig_insn=u_flag_insn,
            ),
            # Slot 38: Image Quality 0x02D unsupported row removal / restore
            HookSpec(
                target_va=u_hide_va,
                orig_callee=u_hide_fn,
                fn="z52_raw_precap_qual_menu_hide_before",
                stage="before",
                priority=50,
                purpose="Capture 0x02D window pointer before row hide",
            ),
            HookSpec(
                target_va=u_hide_va,
                orig_callee=u_hide_fn,
                fn="z52_raw_precap_qual_menu_hide_after",
                stage="after",
                priority=50,
                purpose="Hide unsupported formats in 0x02D during C15/C30 and restore outside",
            ),
            # Slots 39 & 40: LCD & EVF i-menu quality unsupported option filter
            HookSpec(
                target_va=u_im_lcd_va,
                orig_callee=u_im_lcd_ft,
                fn="z52_raw_precap_imenu_qual_before",
                stage="before",
                priority=50,
                purpose="Disable unsupported formats in LCD i-menu during C15/C30",
                kind="b_cond_skip",
                skip_va=u_im_lcd_skip,
                orig_insn=u_im_lcd_insn,
            ),
            HookSpec(
                target_va=u_im_evf_va,
                orig_callee=u_im_evf_ft,
                fn="z52_raw_precap_imenu_qual_before",
                stage="before",
                priority=50,
                purpose="Disable unsupported formats in EVF i-menu during C15/C30",
                kind="b_cond_skip",
                skip_va=u_im_evf_skip,
                orig_insn=u_im_evf_insn,
            ),
            # Slot 41: LiveView HUD real quality property 0x2403 (RAW+N=1, RAW=3, NORM=6)
            *[
                HookSpec(
                    target_va=va,
                    orig_callee=callee,
                    fn="z52_raw_precap_lv_hud_qual_after",
                    stage="after",
                    priority=50,
                    purpose="Report real C15/C30 format to LiveView HUD quality & size widgets",
                )
                for va, callee in u_lv_hud_sites
            ],
            # Slot 42: Photo Menu 0x01A right-hand label & 0x02D cursor sync
            *[
                HookSpec(
                    target_va=va,
                    orig_callee=callee,
                    fn="z52_raw_precap_qual_pref_idx_after",
                    stage="after",
                    priority=50,
                    purpose="Sync 0x01A parent quality label and 0x02D cursor with real C15/C30 format",
                )
                for va, callee in u_pref_idx_sites
            ],
        ]

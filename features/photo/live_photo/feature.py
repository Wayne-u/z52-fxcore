"""Continuous Live Photo feature (Wave5 HW HEVC 1280x852 + 48 kHz Audio + Apple/Android dual mux).

Uses Loader v3 slots:
  - Slot 10 (audio_post_preempt, before): preempt photo audio capture before stock movie/playback audio
  - Slot 14 (w5_bringup, before):         preempt Wave5 before stock movie/playback bringup
  - Slot 15 (dcf_dir_filter, before):     hide DCIM/100LIVE_/ from stock in-camera playback index
  - Slot 46 (imb_layout_check, before):   release PID 0x29 blocks before IMB layout switch
  - Slot 48 (still_fe_be_handoff, before): capture true normal-still exposure timestamp
  - Slot 34 (file_write, before/after):   receive completed JPEG file_id for async mux
  - Slot 53 (lv_disp_task_submit, read-only): tap LiveView NV12/NV16
"""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, LvPipeRequest, SettingSpec
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import PageSpec, PanelRowSpec, PanelWidget, Text
from z52patch.target import TargetProfile, load_target

FEAT_DIR = Path(__file__).resolve().parent

LIVE_TITLE = Text("实况照片", "Live Photo")
LIVE_PANEL_ROWS = (
    PanelRowSpec(
        id="mode",
        label=Text("格式", "Format"),
        values=(
            Text("关", "OFF"),
            Text("Apple", "Apple"),
            Text("Android", "And"),
            Text("双格式", "Both"),
        ),
        get_fn="z52_live_photo_menu_get",
        set_fn="z52_live_photo_menu_pick",
        kind="radio",
    ),
    PanelRowSpec(
        id="audio",
        label=Text("实况录音", "Audio Rec"),
        values=(Text("开", "ON"), Text("关", "OFF")),
        get_fn="z52_live_photo_audio_get",
        set_fn="z52_live_photo_audio_set",
        kind="stepper",
        is_disabled_fn="z52_live_photo_is_off",
    ),
    PanelRowSpec(
        id="shutter_mute",
        label=Text("快门静音", "Mute Shutter"),
        values=(Text("开", "ON"), Text("关", "OFF")),
        get_fn="z52_live_photo_mute_get",
        set_fn="z52_live_photo_mute_set",
        kind="stepper",
        is_disabled_fn="z52_live_photo_is_off",
    ),
)


class LivePhotoFeature(Feature):
    name = "live_photo"
    domain = "photo"
    description = "Continuous Live Photo (EXPEED 7 Wave5 HEVC + 48 kHz Audio + Apple/Android dual mux)"
    required_capabilities = ("native_menu", "c120_lv_pipe", "c120_still_precap")
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "drivers" / "z52_osd.c",
        ROOT / "runtime" / "drivers" / "z52_wave5.c",
        ROOT / "runtime" / "drivers" / "z52_audio_rec.c",
        ROOT / "runtime" / "codecs" / "z52_aac_enc.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux_apple.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux_android.c",
        FEAT_DIR / "live_photo.c",
        FEAT_DIR / "live_photo_dcim.c",
        FEAT_DIR / "live_photo_hooks.c",
        FEAT_DIR / "live_photo_menu.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_live_photo_tick"
    ram_bytes = 14336
    ram_align = 64

    def lv_requests(self) -> tuple[LvPipeRequest, ...]:
        return (
            LvPipeRequest(
                stage="read_only_analysis",
                access="read_only",
                resource="lv_yuv_buf",
                shoot_modes=("photo",),
                priority=70,
                arbitration="read_only",
                callback_fn="z52_live_photo_lv_submit_before",
                purpose="Photo LiveView NV12/NV16 read-only frame tap for Wave5 Live Photo ring",
            ),
        )

    def settings(self) -> tuple[SettingSpec, ...]:
        return (
            SettingSpec(
                key_id=0x0801,
                key="live_photo.mode",
                c_name="live_photo_mode",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=3,
            ),
            SettingSpec(
                key_id=0x0802,
                key="live_photo.audio_off",
                c_name="live_photo_audio_off",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=1,
            ),
            SettingSpec(
                key_id=0x0803,
                key="live_photo.shutter_mute_off",
                c_name="live_photo_shutter_mute_off",
                value_type="u8",
                storage="snor",
                default=0,
                min_val=0,
                max_val=1,
            ),
        )

    def menu_items(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="live_photo_mode",
                title=LIVE_TITLE,
                widget=PanelWidget(
                    rows=LIVE_PANEL_ROWS,
                    get_fn="z52_live_photo_menu_get",
                    get_short_label_fn="z52_live_photo_summary",
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        aud_p = t.require_hook("audio_post_preempt", feature=self.name)
        dcf_f = t.require_hook("dcf_dir_filter", feature=self.name)
        w5_0 = t.require_hook("w5_bringup_0", feature=self.name)
        w5_1 = t.require_hook("w5_bringup_1", feature=self.name)
        imb_0 = t.require_hook("imb_layout_check_0", feature=self.name)
        imb_1 = t.require_hook("imb_layout_check_1", feature=self.name)
        handoff = t.require_hook("still_fe_be_handoff", feature=self.name)
        fw0 = t.require_hook("file_write_0", feature=self.name)
        fw1 = t.require_hook("file_write_1", feature=self.name)
        lv_task = t.require_hook("lv_disp_task_submit", feature=self.name)
        return [
            # Slot 10: Audio driver preemption guard
            HookSpec(
                target_va=int(aud_p[0]),  # type: ignore[arg-type]
                orig_callee=int(aud_p[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_audio_post_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo audio capture before stock movie/playback audio post",
            ),
            # Slot 15: DCF 100LIVE_ directory filter (hides duplicate Apple pairs in camera playback)
            HookSpec(
                target_va=int(dcf_f[0]),  # type: ignore[arg-type]
                orig_callee=int(dcf_f[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_dcf_dir_filter_before",
                stage="before",
                priority=10,
                purpose="Hide DCIM/100LIVE_/ from stock in-camera DCF playback index",
            ),
            # Slot 14: Wave5 bringup preemption guard
            HookSpec(
                target_va=int(w5_0[0]),  # type: ignore[arg-type]
                orig_callee=int(w5_0[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_w5_bringup_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo Wave5 before stock movie/playback bringup (site 0)",
            ),
            HookSpec(
                target_va=int(w5_1[0]),  # type: ignore[arg-type]
                orig_callee=int(w5_1[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_w5_bringup_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo Wave5 before stock movie/playback bringup (site 1)",
            ),
            # Slot 46: IMB layout switch guard
            HookSpec(
                target_va=int(imb_0[0]),  # type: ignore[arg-type]
                orig_callee=int(imb_0[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_imb_layout_before",
                stage="before",
                priority=10,
                purpose="Release PID 0x29 & Wave5 before IMB layout change (site 0)",
            ),
            HookSpec(
                target_va=int(imb_1[0]),  # type: ignore[arg-type]
                orig_callee=int(imb_1[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_imb_layout_before",
                stage="before",
                priority=10,
                purpose="Release PID 0x29 & Wave5 before IMB layout change (site 1)",
            ),
            # Slot 48: Normal still capture FE->BE handoff (true exposure timestamp)
            HookSpec(
                target_va=int(handoff[0]),  # type: ignore[arg-type]
                orig_callee=int(handoff[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_exposure_before",
                stage="before",
                priority=40,
                purpose="Record true normal-still exposure timestamp for Live Photo window",
            ),
            # Slot 34: Still file write completion (shared with raw_precapture)
            HookSpec(
                target_va=int(fw0[0]),  # type: ignore[arg-type]
                orig_callee=int(fw0[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_file_write_before",
                stage="before",
                priority=60,
                purpose="Capture still JPEG file_id before G1 write (site 0)",
            ),
            HookSpec(
                target_va=int(fw1[0]),  # type: ignore[arg-type]
                orig_callee=int(fw1[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_file_write_before",
                stage="before",
                priority=60,
                purpose="Capture still JPEG file_id before G1 write (site 1)",
            ),
            HookSpec(
                target_va=int(fw0[0]),  # type: ignore[arg-type]
                orig_callee=int(fw0[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_file_write_after",
                stage="after",
                priority=60,
                purpose="Enqueue Live Photo mux once stock JPEG write finishes (site 0)",
            ),
            HookSpec(
                target_va=int(fw1[0]),  # type: ignore[arg-type]
                orig_callee=int(fw1[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_file_write_after",
                stage="after",
                priority=60,
                purpose="Enqueue Live Photo mux once stock JPEG write finishes (site 1)",
            ),
            # Slot 53: LiveView display task submit (read-only tap via lv_requests)
            HookSpec(
                target_va=int(lv_task[0]),  # type: ignore[arg-type]
                orig_callee=int(lv_task[1]),  # type: ignore[arg-type]
                fn="z52_live_photo_lv_submit_before",
                stage="before",
                kind="b_call",
                priority=70,
                purpose="Read-only tap of LiveView NV12/NV16 frame for Live Photo ring",
            ),
        ]

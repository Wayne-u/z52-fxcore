"""Continuous Live Photo feature (Wave5 HW HEVC 1280x852 + 48 kHz Audio + Apple/Android dual mux).

Uses Loader v3 slots:
  - Slot 10 (audio_post_preempt, before): preempt photo audio capture before stock movie/playback audio
  - Slot 14 (w5_bringup, before):         preempt Wave5 before stock movie/playback bringup
  - Slot 15 (dcf_dir_filter, before):     hide DCIM/100LIVE_/ from stock in-camera playback index
  - Slot 21 (pb_info_record, after):      patch borrowed DCF record for MoviePlay (1280x852 30p audio)
  - Slot 22 (pb_fs_open, before):         redirect virtual <stem>.MOV open to DCIM/100LIVE_/LIVE####.MOV
  - Slot 23 (pb_fs_stat, before):         redirect virtual <stem>.MOV stat to DCIM/100LIVE_/LIVE####.MOV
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
            Text("安卓", "Android"),
            Text("双格式", "Both"),
        ),
        get_fn="z52_live_photo_menu_get",
        set_fn="z52_live_photo_menu_pick",
        kind="radio",
    ),
    PanelRowSpec(
        id="audio",
        label=Text("实况录音", "Audio Rec"),
        values=(Text("关", "OFF"), Text("开", "ON")),
        get_fn="z52_live_photo_audio_get",
        set_fn="z52_live_photo_audio_set",
        kind="toggle",
        is_disabled_fn="z52_live_photo_is_off",
    ),
    PanelRowSpec(
        id="shutter_mute",
        label=Text("快门静音", "Mute Shutter"),
        values=(Text("关", "OFF"), Text("开", "ON")),
        get_fn="z52_live_photo_mute_get",
        set_fn="z52_live_photo_mute_set",
        kind="toggle",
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
        ROOT / "runtime" / "drivers" / "z52_osd_badge.c",
        ROOT / "runtime" / "drivers" / "z52_wave5.c",
        ROOT / "runtime" / "drivers" / "z52_audio_rec.c",
        ROOT / "runtime" / "codecs" / "z52_aac_enc.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux_nikon.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux_apple.c",
        ROOT / "runtime" / "codecs" / "z52_live_mux_android.c",
        FEAT_DIR / "live_photo.c",
        FEAT_DIR / "live_photo_dcim.c",
        FEAT_DIR / "live_photo_hooks.c",
        FEAT_DIR / "live_photo_menu.c",
        FEAT_DIR / "live_photo_pb.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_live_photo_tick"
    ram_bytes = 16384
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
                    short_options=(
                        Text("关", "OFF"),
                        Text("Apple", "Apple"),
                        Text("安卓", "And"),
                        Text("双模", "Both"),
                    ),
                ),
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
        ]

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        return [
            # Slot 10: Audio driver preemption guard
            t.make_hook(
                "audio_post_preempt",
                "z52_live_photo_audio_post_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo audio capture before stock movie/playback audio post",
                feature=self.name,
            ),
            # Slot 15: DCF 100LIVE_ directory filter (hides duplicate Apple pairs in camera playback)
            t.make_hook(
                "dcf_dir_filter",
                "z52_live_photo_dcf_dir_filter_before",
                stage="before",
                priority=10,
                purpose="Hide DCIM/100LIVE_/ from stock in-camera DCF playback index",
                feature=self.name,
            ),
            # Slot 14: Wave5 bringup preemption guard
            t.make_hook(
                "w5_bringup_0",
                "z52_live_photo_w5_bringup_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo Wave5 before stock movie/playback bringup (site 0)",
                feature=self.name,
            ),
            t.make_hook(
                "w5_bringup_1",
                "z52_live_photo_w5_bringup_before",
                stage="before",
                priority=10,
                purpose="Preempt Live Photo Wave5 before stock movie/playback bringup (site 1)",
                feature=self.name,
            ),
            # Slot 46: IMB layout switch guard
            t.make_hook(
                "imb_layout_check_0",
                "z52_live_photo_imb_layout_before",
                stage="before",
                priority=10,
                purpose="Release PID 0x29 & Wave5 before IMB layout change (site 0)",
                feature=self.name,
            ),
            t.make_hook(
                "imb_layout_check_1",
                "z52_live_photo_imb_layout_before",
                stage="before",
                priority=10,
                purpose="Release PID 0x29 & Wave5 before IMB layout change (site 1)",
                feature=self.name,
            ),
            # Slot 48: Normal still capture FE->BE handoff (true exposure timestamp)
            t.make_hook(
                "still_fe_be_handoff",
                "z52_live_photo_exposure_before",
                stage="before",
                priority=40,
                purpose="Record true normal-still exposure timestamp for Live Photo window",
                feature=self.name,
            ),
            # Slot 34: Still file write completion (shared with raw_precapture)
            t.make_hook(
                "file_write_0",
                "z52_live_photo_file_write_before",
                stage="before",
                priority=60,
                purpose="Capture still JPEG file_id before G1 write (site 0)",
                feature=self.name,
            ),
            t.make_hook(
                "file_write_1",
                "z52_live_photo_file_write_before",
                stage="before",
                priority=60,
                purpose="Capture still JPEG file_id before G1 write (site 1)",
                feature=self.name,
            ),
            t.make_hook(
                "file_write_0",
                "z52_live_photo_file_write_after",
                stage="after",
                priority=60,
                purpose="Enqueue Live Photo mux once stock JPEG write finishes (site 0)",
                feature=self.name,
            ),
            t.make_hook(
                "file_write_1",
                "z52_live_photo_file_write_after",
                stage="after",
                priority=60,
                purpose="Enqueue Live Photo mux once stock JPEG write finishes (site 1)",
                feature=self.name,
            ),
            # Slot 53: LiveView display task submit (read-only tap via lv_requests)
            t.make_hook(
                "lv_disp_task_submit",
                "z52_live_photo_lv_submit_before",
                stage="before",
                priority=70,
                purpose="Read-only tap of LiveView NV12/NV16 frame for Live Photo ring",
                feature=self.name,
            ),
            # Slot 21: Playback MovieInfo DCF record patch (borrowed-shell Live Photo playback)
            t.make_hook(
                "pb_info_record",
                "z52_live_photo_pb_info_record_after",
                stage="after",
                priority=20,
                purpose="Return patched DCF record copy (1280x852 29.97p audio) during Live Photo MoviePlay",
                feature=self.name,
            ),
            # Slots 22 & 23: Playback FS open/stat virtual <stem>.MOV -> DCIM/100LIVE_/LIVE####.MOV
            t.make_hook(
                "pb_fs_open",
                "z52_live_photo_pb_fs_redirect_before",
                stage="before",
                priority=20,
                purpose="Redirect borrowed virtual MOV open to DCIM/100LIVE_/LIVE####.MOV during MoviePlay",
                feature=self.name,
            ),
            t.make_hook(
                "pb_fs_stat",
                "z52_live_photo_pb_fs_redirect_before",
                stage="before",
                priority=20,
                purpose="Redirect borrowed virtual MOV stat to DCIM/100LIVE_/LIVE####.MOV during MoviePlay",
                feature=self.name,
            ),
        ]

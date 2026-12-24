"""Lightweight structured observer (EventTrace + FrameSample) and runtime Hot-Probe (`--profile debug`)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.target import TargetProfile, load_target

_HERE = Path(__file__).resolve().parent


def _hook(t: TargetProfile, key: str, fn: str, stage: str, *, priority: int = 90) -> HookSpec:
    entry = t.require_hook(key, feature="observer")
    if len(entry) == 3:
        va, orig, kind = int(entry[0]), int(entry[1]), str(entry[2])
    else:
        va, orig, kind = int(entry[0]), int(entry[1]), "bl"
    return HookSpec(
        target_va=va,
        orig_callee=orig,
        fn=fn,
        stage=stage,
        kind=kind,
        priority=priority,
        purpose=f"observer {key} ({stage})",
    )


class ObserverFeature(Feature):
    name = "observer"
    domain = "debug"
    description = "Lightweight EventTrace + FrameSample + runtime Hot-Probe (--profile debug, <=64 KiB RAM)"
    debug_only = True
    supported_targets = ("z52_c120",)
    required_capabilities = ("loader_debug_profile",)
    requires = ("gate", "ptp_debug")
    c_sources = (
        _HERE / "z52_observer.c",
        _HERE / "z52_obs_sample.c",
        _HERE / "z52_obs_hotprobe.c",
        _HERE / "z52_hotprobe_tramp.S",
    )
    include_dirs = (_HERE,)
    patch_init_fn = "z52_observer_init"
    tick_fn = None  # Driven by ptp_debug independent RTOS task & passive hooks
    ram_bytes = 0x10000  # Exact 64 KiB budget (48 KiB EventTrace ring + <=16 KiB FrameSample & control)
    ram_align = 64

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        # Passive read-only observers on Slot 53 (lv_disp_task_submit) & Slot 5 (lv_window_0)
        # so EventTrace and FrameSample always have live LiveView frames even in minimal debug builds.
        return [
            _hook(t, "lv_disp_task_submit", "z52_obs_lv_task_before", "before", priority=95),
            _hook(t, "lv_disp_task_submit", "z52_obs_lv_task_after", "after", priority=95),
            _hook(t, "lv_window_0", "z52_obs_lv_window_before", "before", priority=95),
            _hook(t, "lv_window_0", "z52_obs_lv_window_after", "after", priority=95),
        ]

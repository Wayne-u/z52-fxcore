"""FXP2 USB/PTP debug channel and safe EL1 monitor feature (`--profile debug`)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.target import TargetProfile, load_target

_HERE = Path(__file__).resolve().parent


def _hook(t: TargetProfile, key: str, fn: str, stage: str) -> HookSpec:
    entry = t.require_hook(key, feature="ptp_debug")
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
        purpose=f"ptp_debug {key} ({stage})",
    )


class PtpDebugFeature(Feature):
    name = "ptp_debug"
    domain = "debug"
    description = "FXP2 USB/PTP debug channel (0x95E0..0x95E3) + independent RTOS EL1 monitor (--profile debug)"
    debug_only = True
    supported_targets = ("z52_c120",)
    required_capabilities = ("loader_debug_profile",)
    requires = ("gate",)
    c_sources = (
        _HERE / "z52_ptp_debug.c",
        _HERE / "z52_ptp_mem.c",
        _HERE / "z52_ptp_usb.c",
        _HERE / "z52_ptp_wp.c",
        _HERE / "z52_ptp_fs.c",
        _HERE / "z52_rtos_log.c",
        _HERE / "z52_vbar_vec.S",
    )
    include_dirs = (_HERE,)
    patch_init_fn = "z52_ptp_debug_init"
    tick_fn = None  # Driven by independent RTOS task (fw_cre_tsk/fw_sta_tsk), NEVER periodic_tick
    ram_bytes = 0x9400  # 37 KiB (16 KiB FXP2+stack + 5 KiB Blackbox/WP/BP/snap + 16 KiB rtos_printf ring)
    ram_align = 64

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        specs: list[HookSpec] = []
        # Slot 64: ptp_lookup (shared across 6 physical sites)
        for i in range(6):
            specs.append(_hook(t, f"ptp_lookup_{i}", "z52_ptp_lookup_before", "before"))
            specs.append(_hook(t, f"ptp_lookup_{i}", "z52_ptp_lookup_after", "after"))
        # Slot 65: ptp_session_open
        specs.append(_hook(t, "ptp_session_open", "z52_ptp_session_open_after", "after"))
        # Slot 66: ptp_session_clear (shared across 2 physical sites)
        specs.append(_hook(t, "ptp_session_clear_0", "z52_ptp_session_clear_after", "after"))
        specs.append(_hook(t, "ptp_session_clear_1", "z52_ptp_session_clear_after", "after"))
        # Slot 67: ptp_operations
        specs.append(_hook(t, "ptp_operations", "z52_ptp_operations_before", "before"))
        # Slots 68..69: rtos_printf & 82-module stock log sink real-time stream
        specs.append(_hook(t, "rtos_printf_log", "z52_ptp_rtos_log_before", "before"))
        specs.append(_hook(t, "rtos_mod_log", "z52_ptp_rtos_mod_log_after", "after"))
        return specs

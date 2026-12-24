"""Base runtime safety gate + shared SNOR persistence core feature."""
from __future__ import annotations

import struct

from z52patch.builder import BuildContext, Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.target import TargetProfile, load_target


class GateFeature(Feature):
    name = "gate"
    domain = "core"
    description = "Base runtime safety gate (INERT by default) + shared SNOR persistence & NV12 LiveView pipeline"
    resident_core = True
    required_capabilities = ("c120_gate_core", "c120_lv_pipe")
    c_sources = (
        ROOT / "runtime" / "core" / "z52_gate.c",
        ROOT / "runtime" / "services" / "z52_persist.c",
        ROOT / "runtime" / "drivers" / "z52_lv_pipe.c",
        ROOT / "runtime" / "drivers" / "z52_lv_lut3d.c",
        ROOT / "runtime" / "core" / "z52_fwver.c",
    )
    ram_bytes = 1600  # z52_lv_pipe_cache_t (64 B hdr + 384 B guard[8] + 768 B NEON FC LUT + 288 B direct_desc + 96 B FC retained state)

    def generate_headers(self, ctx: BuildContext) -> None:
        n_feats = len(ctx.enabled_features)
        if n_feats >= 8:
            tag = f"Z52 CFW Full ({n_feats}F)"
        elif n_feats == 1:
            tag = "Z52 CFW Base (1F)"
        else:
            tag = f"Z52 CFW Static ({n_feats}F)"
        if ctx.profile == "debug":
            tag = f"{tag} [DBG]"
        (ctx.gen_dir / "z52_fwver_meta.h").write_text(
            "/* Auto-generated Firmware Version page build tag. */\n"
            "#ifndef Z52_FWVER_META_H\n"
            "#define Z52_FWVER_META_H\n"
            f'#define Z52_FWVER_STATIC_TAG "{tag}"\n'
            "#endif /* Z52_FWVER_META_H */\n",
            encoding="utf-8",
        )

    def hooks(self, target: TargetProfile | None = None) -> list[HookSpec]:
        t = target or load_target()
        lv_entry = t.require_hook("lv_disp_submit", feature=self.name)
        task_entry = t.require_hook("lv_disp_task_submit", feature=self.name)
        call_lv, orig_lv = int(lv_entry[0]), int(lv_entry[1])  # type: ignore[arg-type]
        call_task, orig_task, kind_task = int(task_entry[0]), int(task_entry[1]), str(task_entry[2])  # type: ignore[arg-type]
        return [
            HookSpec(
                target_va=call_task,
                orig_callee=orig_task,
                fn="z52_lv_pipe_task_submit_before",
                stage="before",
                priority=50,
                kind=kind_task,
                purpose="Unlocked pre-DISP-lock NV12/NV16 LiveView display pipeline (False Color)",
            ),
            HookSpec(
                target_va=call_lv,
                orig_callee=orig_lv,
                fn="z52_lv_pipe_submit_before",
                stage="before",
                priority=50,
                purpose="NV12/NV16 LiveView display submit redirect (retained frame) / fallback",
            ),
            HookSpec(
                target_va=call_lv,
                orig_callee=orig_lv,
                fn="z52_lv_pipe_submit_after",
                stage="after",
                priority=50,
                purpose="Release direct_desc busy lock after synchronous False Color submit",
            ),
        ]

    def apply_hooks(self, ctx: BuildContext) -> None:
        t = ctx.target
        call_early, orig_early = t.require_hook("early_boot_remap", feature=self.name)[:2]
        ctx.builder.hook_bl(
            int(call_early),  # type: ignore[arg-type]
            int(orig_early),  # type: ignore[arg-type]
            ctx.symbols["z52_gate_early_reset_trampoline"],
            f"hook early boot/warm-resume {int(call_early):#x} -> z52_gate_early_reset_trampoline",
        )
        call_tick, orig_tick = t.require_hook("periodic_tick", feature=self.name)[:2]
        ctx.builder.hook_bl(
            int(call_tick),  # type: ignore[arg-type]
            int(orig_tick),  # type: ignore[arg-type]
            ctx.symbols["z52_gate_periodic_trampoline"],
            f"hook steady-state periodic call {int(call_tick):#x} -> z52_gate_periodic_trampoline",
        )
        call_boot, orig_boot = t.require_hook("boot_batt_temp", feature=self.name)[:2]
        ctx.builder.hook_bl(
            int(call_boot),  # type: ignore[arg-type]
            int(orig_boot),  # type: ignore[arg-type]
            ctx.symbols["z52_gate_boot_trampoline"],
            f"hook early battery-temp call {int(call_boot):#x} -> z52_gate_boot_trampoline",
        )
        ctx.builder.img.put(
            int(t.require_data("FWVER_ENTRY_PTR_VA", feature=self.name)),  # type: ignore[arg-type]
            struct.pack("<Q", ctx.symbols["z52_fwver_entry"]),
            "hook Firmware Version page (0x2ED) entry -> z52_fwver_entry",
            expected=struct.pack("<Q", t.require_func("fw_fwver_entry", feature=self.name)),
        )

"""Base runtime safety gate + shared SNOR persistence core feature."""
from __future__ import annotations

import struct

from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS, FW_HOOKS
from z52patch.builder import BuildContext, Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT


class GateFeature(Feature):
    name = "gate"
    domain = "core"
    description = "Base runtime safety gate (INERT by default) + shared SNOR persistence & NV12 LiveView pipeline"
    c_sources = (
        ROOT / "runtime" / "z52_gate.c",
        ROOT / "runtime" / "z52_persist.c",
        ROOT / "runtime" / "z52_lv_pipe.c",
        ROOT / "runtime" / "z52_fwver.c",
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
        (ctx.gen_dir / "z52_fwver_meta.h").write_text(
            "/* Auto-generated Firmware Version page build tag. */\n"
            "#ifndef Z52_FWVER_META_H\n"
            "#define Z52_FWVER_META_H\n"
            f'#define Z52_FWVER_STATIC_TAG "{tag}"\n'
            "#endif /* Z52_FWVER_META_H */\n",
            encoding="utf-8",
        )

    def hooks(self) -> list[HookSpec]:
        call_lv, orig_lv = FW_HOOKS["lv_disp_submit"]
        call_task, orig_task, kind_task = FW_HOOKS["lv_disp_task_submit"]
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
        call_early, orig_early = FW_HOOKS["early_boot_remap"]
        ctx.builder.hook_bl(
            call_early,
            orig_early,
            ctx.symbols["z52_gate_early_reset_trampoline"],
            f"hook early boot/warm-resume {call_early:#x} -> z52_gate_early_reset_trampoline",
        )
        call_tick, orig_tick = FW_HOOKS["periodic_tick"]
        ctx.builder.hook_bl(
            call_tick,
            orig_tick,
            ctx.symbols["z52_gate_periodic_trampoline"],
            f"hook steady-state periodic call {call_tick:#x} -> z52_gate_periodic_trampoline",
        )
        call_boot, orig_boot = FW_HOOKS["boot_batt_temp"]
        ctx.builder.hook_bl(
            call_boot,
            orig_boot,
            ctx.symbols["z52_gate_boot_trampoline"],
            f"hook early battery-temp call {call_boot:#x} -> z52_gate_boot_trampoline",
        )
        ctx.builder.img.put(
            FW_DATA.FWVER_ENTRY_PTR_VA,
            struct.pack("<Q", ctx.symbols["z52_fwver_entry"]),
            "hook Firmware Version page (0x2ED) entry -> z52_fwver_entry",
            expected=struct.pack("<Q", FW_FUNCS["fw_fwver_entry"]),
        )

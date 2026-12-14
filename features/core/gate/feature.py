"""Base runtime safety gate + shared SNOR persistence core feature."""
from __future__ import annotations

from firmware.z52_c120.symbols import FW_HOOKS
from z52patch.builder import BuildContext, Feature
from z52patch.image import ROOT


class GateFeature(Feature):
    name = "gate"
    domain = "core"
    description = "Base runtime safety gate (INERT by default) + shared SNOR persistence service"
    c_sources = (
        ROOT / "runtime" / "z52_gate.c",
        ROOT / "runtime" / "z52_persist.c",
    )

    def apply_hooks(self, ctx: BuildContext) -> None:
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

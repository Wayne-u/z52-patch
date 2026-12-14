#!/usr/bin/env python3
"""Build Nikon Z5 II C1.20 firmware with z52_gate + Multi-Log (S-Log3 / Log3G10) module.

Compiles and links runtime/z52_gate.c + runtime/z52_log.c together into cave_primary,
extends the loader .text boundary to 0x40BF0000, hooks the verified steady-state
periodic call (0x41013668) and early boot call (0x40E86A04), repacks the full
encrypted firmware, and runs independent verification.

Outputs (in build/log/):
  - eg2270_log.bi
  - Z5_2_0120_log.bin.DO_NOT_FLASH
  - manifest.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from z52patch import PatchBuilder


def main() -> None:
    out_dir = ROOT / "build" / "log"
    runtime_dir = ROOT / "runtime"

    if not (runtime_dir / "z52_log_tables.h").exists():
        raise FileNotFoundError("Missing runtime/z52_log_tables.h; run tools/gen_z52_log_tables.py first")

    builder = PatchBuilder()

    print("[1/3] Compiling & linking runtime/z52_gate.c + runtime/z52_log.c into cave_primary...")
    syms = builder.inject_c(
        [runtime_dir / "z52_gate.c", runtime_dir / "z52_log.c"],
        "z52_gate + z52_log (S-Log3 / Log3G10 / View Assist) runtime",
        entry="z52_gate_periodic_trampoline",
        include_dirs=[runtime_dir],
    )
    print(f"      Exported {len(syms)} symbols (entry={syms['z52_gate_periodic_trampoline']:#x}, z52_log_tick={syms['z52_log_tick']:#x})")

    print("[2/3] Installing verified BL hooks...")
    builder.hook_bl(
        0x41013668,
        0x40F11720,
        syms["z52_gate_periodic_trampoline"],
        "hook steady-state periodic call 0x41013668 -> z52_gate_periodic_trampoline",
    )
    builder.hook_bl(
        0x40E86A04,
        0x40C8F574,
        syms["z52_gate_boot_trampoline"],
        "hook early battery-temp call 0x40E86A04 -> z52_gate_boot_trampoline",
    )

    print("[3/3] Finalizing, repacking, and running independent verification...")
    manifest = builder.build_and_verify(
        out_dir,
        name="log",
        new_eg_name="eg2270_0120l0.bi",
        do_not_flash_suffix=True,
    )
    print(json.dumps(manifest["verification"], indent=2))
    print(f"\n[+] Built & verified: {manifest['eg_output']}")
    print(f"    Package:          {manifest['package_output']}")
    print(f"    Cave used:        {manifest['cave_used_bytes']} bytes")


if __name__ == "__main__":
    main()

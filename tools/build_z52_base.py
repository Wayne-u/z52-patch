#!/usr/bin/env python3
"""Build the Nikon Z5 II C1.20 base infrastructure firmware (z52_gate runtime).

Injects runtime/z52_gate.c into cave_primary (0x408D4000), reserves the 64 KB
linear DRAM RW state page at 0x0A165F0000 (alias of 0x40BF0000..0x40C00000),
and hooks:
  - 0x40C8F2E0 (TEMPSRV periodic loop -> z52_gate_tempsrv_trampoline)
  - 0x40E86A04 (early battery-temp setter -> z52_gate_boot_trampoline)

Outputs (in build/base/):
  - eg2270_base.bi                   (decrypted MAIN for QEMU)
  - Z5_2_0120_base.bin.DO_NOT_FLASH  (full encrypted package, verified)
  - manifest.json                    (symbols, edits, SHA-256, verification report)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from z52patch import PatchBuilder


def main() -> None:
    out_dir = ROOT / "build" / "base"
    runtime_dir = ROOT / "runtime"

    builder = PatchBuilder()

    print("[1/3] Compiling & injecting runtime/z52_gate.c into cave_primary...")
    syms = builder.inject_c(
        runtime_dir / "z52_gate.c",
        "z52_gate core runtime state machine",
        entry="z52_gate_periodic_trampoline",
        include_dirs=[runtime_dir],
    )
    print(f"      Exported symbols: {', '.join(f'{k}={v:#x}' for k, v in sorted(syms.items()))}")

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
        name="base",
        new_eg_name="eg2270_0120b0.bi",
        do_not_flash_suffix=True,
    )
    print(json.dumps(manifest["verification"], indent=2))
    print(f"\n[+] Built & verified: {manifest['eg_output']}")
    print(f"    Package:          {manifest['package_output']}")
    print(f"    Cave used:        {manifest['cave_used_bytes']} bytes")
    print(f"    State RAM VA:     {manifest['state_ram_va']} ({manifest['state_ram_size']} bytes)")


if __name__ == "__main__":
    main()

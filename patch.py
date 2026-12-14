#!/usr/bin/env python3
"""Unified Nikon Z5 II (C1.20) custom firmware patch builder.

Examples:
  python3 patch.py --list
  python3 patch.py --preset default
  python3 patch.py --features gate
  python3 patch.py --features log,ui_zh --name log_zh
  python3 patch.py --features log --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from features import PRESETS, REGISTRY, resolve_features  # noqa: E402
from z52patch import PatchBuilder  # noqa: E402


def cmd_list() -> None:
    print("Available features:")
    for name, cls in REGISTRY.items():
        deps = f" (requires: {', '.join(cls.requires)})" if cls.requires else ""
        confl = f" (conflicts: {', '.join(cls.conflicts)})" if cls.conflicts else ""
        print(f"  - [{cls.domain:<7}] {name:<12} {cls.description}{deps}{confl}")
    print("\nPresets:")
    for pname, feats in PRESETS.items():
        print(f"  - {pname:<12} {', '.join(feats)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & verify modular Nikon Z5 II C1.20 custom firmware.")
    ap.add_argument("--list", action="store_true", help="List available features and presets")
    ap.add_argument("--preset", choices=sorted(PRESETS), help="Named feature preset")
    ap.add_argument("--features", help="Comma-separated feature names (e.g. log,ui_zh)")
    ap.add_argument("--name", help="Output build directory & filename tag (default: preset or feature list)")
    ap.add_argument("--eg-tag", default="p", help="Single lowercase letter/digit for eg2270_0120<tag>0.bi (default: p)")
    ap.add_argument("--out-dir", type=Path, help="Override output directory (default: build/<name>)")
    ap.add_argument("--dry-run", action="store_true", help="Compile, link, and check edits without repacking .bin")
    ap.add_argument(
        "--allow-flash",
        action="store_true",
        help="Omit .DO_NOT_FLASH suffix from encrypted package output (use only after QEMU verification!)",
    )
    args = ap.parse_args()

    if args.list:
        cmd_list()
        return

    requested: list[str] = []
    if args.preset:
        requested.extend(PRESETS[args.preset])
    if args.features:
        requested.extend(tok.strip() for tok in args.features.split(",") if tok.strip())
    if not requested:
        requested = list(PRESETS["default"])

    features = resolve_features(requested)
    build_name = args.name or args.preset or "_".join(f.name for f in features)
    out_dir = args.out_dir or (ROOT / "build" / build_name)
    eg_name = f"eg2270_0120{args.eg_tag}0.bi"

    print(f"[*] Target:   Nikon Z5 II C1.20 ({eg_name})")
    print(f"[*] Features: {', '.join(f.name for f in features)}")
    print(f"[*] Output:   {out_dir}")

    builder = PatchBuilder()
    result = builder.build_features(
        features,
        out_dir=out_dir,
        name=build_name,
        new_eg_name=eg_name,
        do_not_flash_suffix=not args.allow_flash,
        dry_run=args.dry_run,
    )

    if args.dry_run:
        print(json.dumps(result, indent=2))
        print("\n[+] Dry-run PASSED!")
        return

    print(json.dumps(result["verification"], indent=2))
    print(f"\n[+] Built & verified: {result['eg_output']}")
    print(f"    Package:          {result['package_output']}")
    print(f"    Cave used:        {result['cave_used_bytes']} bytes")
    print(f"    State RAM used:   {result['ram_used_bytes']} / {result['state_ram_size']} bytes")
    if result.get("menu_items"):
        titles = ", ".join(f"{m['title']} (id={m['parent_item_id']})" for m in result["menu_items"])
        print(f"    Video Menu items: {titles}")


if __name__ == "__main__":
    main()

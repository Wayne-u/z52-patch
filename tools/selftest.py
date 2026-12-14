#!/usr/bin/env python3
"""End-to-end self-test for the Z5 II modular patch toolchain.

Verifies:
  1. Host unit tests under tests/ (feature registry/conflicts, allocators, hook bus, menu_gen)
  2. Clang AArch64 compilation & ELF relocation with named FW_FUNCS symbols
  3. Checked Image edits (zero-check, expected-bytes check, non-overlap check)
  4. AES-256-CTR + salted SHA-1 + CRC16 repacking & independent verification
  5. Feature dependency resolution + multi-feature dry-run (base, log, default)
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from features import PRESETS, resolve_features  # noqa: E402
from firmware.z52_c120.symbols import FW_FUNCS  # noqa: E402
from z52patch import Image, PatchBuilder, Z52Package, compile_and_link  # noqa: E402
from z52patch.verify import verify_package_pair  # noqa: E402

SAMPLE_C = r"""
extern void fw_fwchk_clear_ctx(void);

__attribute__((section(".text.entry")))
unsigned int z52_selftest_entry(unsigned int x) {
    if (x == 0xDEADBEEFu) {
        fw_fwchk_clear_ctx();
    }
    return x + 0x120u;
}
"""


def main() -> None:
    print("[1/5] Running host unit tests under tests/...")
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=1)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)

    fw_path = ROOT / "origin_bin" / "Z5_2_0120.bin"
    aes_path = ROOT / "keys_backup" / "z52_aes_48b.bin"
    salt_path = ROOT / "keys_backup" / "z52_sha1_salt_8b.bin"

    stock_raw = fw_path.read_bytes()
    aes_48b = aes_path.read_bytes()
    salt_8b = salt_path.read_bytes()

    print("[2/5] Compiling & linking AArch64 C unit with named FW_FUNCS symbols...")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "selftest.c"
        src.write_text(SAMPLE_C, encoding="utf-8")
        blob, syms, relocs = compile_and_link(
            src,
            cave_va=0x408D4000,
            limit_va=0x408E0000,
            entry="z52_selftest_entry",
            external_symbols=FW_FUNCS,
        )
    print(f"      Linked {len(blob)} bytes, relocs={len(relocs)}, entry={syms['z52_selftest_entry']:#x}")

    print("[3/5] Applying checked cave edit + repacking + independent verification...")
    pkg = Z52Package(stock_raw, aes_48b, salt_8b)
    img = Image(pkg.eg_payload)
    img.put(0x408D4000, blob, "selftest cave injection", zero=True)
    patched_main = img.finalize()
    patched_raw = pkg.replace_main(patched_main, new_eg_name="eg2270_0120t0.bi")
    allowed = [(e["offset"], e["offset"] + e["bytes"]) for e in img.edits]
    report = verify_package_pair(
        stock_raw,
        patched_raw,
        aes_48b,
        salt_8b,
        allowed_main_ranges=allowed,
        expected_eg_name="eg2270_0120t0.bi",
    )
    print(json.dumps(report, indent=2))

    print("[4/5] Dry-run verifying all feature presets (base, log, default)...")
    with tempfile.TemporaryDirectory() as td:
        for preset_name, feat_names in PRESETS.items():
            builder = PatchBuilder()
            res = builder.build_features(
                resolve_features(list(feat_names)),
                out_dir=Path(td) / preset_name,
                name=preset_name,
                dry_run=True,
            )
            print(
                f"      preset={preset_name:<8} features={res['features']} "
                f"cave={res['cave_used_bytes']}B ram={res['ram_used_bytes']}B edits={res['edit_count']}"
            )

    print("[5/5] ALL Z5 II TOOLCHAIN & MODULAR FEATURE CHECKS PASSED!")


if __name__ == "__main__":
    main()

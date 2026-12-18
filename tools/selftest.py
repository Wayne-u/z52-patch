#!/usr/bin/env python3
"""End-to-end self-test for the Z5 II modular patch toolchain.

Verifies:
  1. Host unit tests under tests/ (incl. Loader v2 108 MB verify_package_pair, full dry-run, Unicorn)
  2. Clang AArch64 compilation & ELF relocation with named FW_FUNCS symbols
  3. Markdown links/anchors and FEATURE_STATUS vs build/loader manifest (tools/check_docs.py)
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import FW_FUNCS  # noqa: E402
from tools import check_docs  # noqa: E402
from z52patch import compile_and_link  # noqa: E402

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
    print("[1/3] Running host unit tests under tests/...")
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
    if not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful():
        sys.exit(1)

    print("[2/3] Compiling & linking AArch64 C unit with named FW_FUNCS symbols...")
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

    print("[3/3] Checking documentation links and FEATURE_STATUS consistency...")
    if check_docs.main([]) != 0:
        sys.exit(1)
    print("ALL Z5 II TOOLCHAIN & MODULAR FEATURE CHECKS PASSED!")


if __name__ == "__main__":
    main()

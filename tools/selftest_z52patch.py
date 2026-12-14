#!/usr/bin/env python3
"""End-to-end self-test for the Z5 II patch toolchain:
1. Compile an AArch64 C hook with host clang (--target=aarch64-none-elf)
2. Link into Z5 II cave_primary (0x408D4000) with external firmware symbol resolution
3. Apply checked edits via z52patch.Image (zero-check + overlap-check)
4. Repack with AES-256-CTR + outer salted SHA-1 via z52patch.Z52Package
5. Independently verify via z52patch.verify.verify_package_pair
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from z52patch import Image, Z52Package, compile_and_link
from z52patch.verify import verify_package_pair

SAMPLE_C = r"""
extern void original_411641ac(void);

__attribute__((section(".text.entry")))
unsigned int z52_selftest_entry(unsigned int x) {
    if (x == 0xDEADBEEFu) {
        original_411641ac();
    }
    return x + 0x120u;
}
"""


def main() -> None:
    fw_path = ROOT / "origin_bin" / "Z5_2_0120.bin"
    aes_path = ROOT / "keys_backup" / "z52_aes_48b.bin"
    salt_path = ROOT / "keys_backup" / "z52_sha1_salt_8b.bin"

    stock_raw = fw_path.read_bytes()
    aes_48b = aes_path.read_bytes()
    salt_8b = salt_path.read_bytes()

    print("[1/4] Compiling & linking AArch64 C test unit into 0x408D4000...")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "selftest.c"
        src.write_text(SAMPLE_C, encoding="utf-8")
        blob, syms, relocs = compile_and_link(
            src,
            cave_va=0x408D4000,
            limit_va=0x408E0000,
            entry="z52_selftest_entry",
        )
    print(f"      Linked {len(blob)} bytes, symbols={ {k: hex(v) for k, v in syms.items()} }, relocs={len(relocs)}")

    print("[2/4] Loading stock Z5 II C1.20 package & applying checked cave edit...")
    pkg = Z52Package(stock_raw, aes_48b, salt_8b)
    img = Image(pkg.eg_payload)
    img.put(0x408D4000, blob, "selftest cave injection", zero=True)
    patched_main = img.finalize()

    print("[3/4] Repacking patched firmware (AES-256-CTR + salted SHA-1 + CRC16)...")
    patched_raw = pkg.replace_main(patched_main, new_eg_name="eg2270_0120t0.bi")

    print("[4/4] Running independent verification...")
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
    print("\n[+] ALL Z5 II TOOLCHAIN CHECKS PASSED!")


if __name__ == "__main__":
    main()

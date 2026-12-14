#!/usr/bin/env python3
"""Minimal end-to-end Hello World patch for Nikon Z5 II C1.20.

Demonstrates and verifies the full development loop:
  1. Compile AArch64 C code with host clang and link into cave_primary (0x408D4000).
  2. Extend the loader .text copy boundary at 0x41158498 (0x408D3458 -> 0x40C00000).
  3. Hook the battery-temp setter call at 0x40E86A04 (BL 0x40C8F574 -> BL 0x408D4000)
     so our C trampoline executes during boot and forwards to 0x40C8F574 unchanged.
  4. Repack a full flashable-format Z5_2_0120.bin (AES-256-CTR + outer salted SHA-1)
     and run independent verification via z52patch.verify.
  5. Also write the decrypted patched eg2270_hello.bi for direct QEMU boot testing.
"""
from __future__ import annotations

import json
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from z52patch import Image, Z52Package, compile_and_link
from z52patch.image import branch, movk, movz
from z52patch.verify import verify_package_pair

HELLO_C = r"""
extern void original_40c8f574(int temp_c);

__attribute__((section(".text.entry")))
void z52_hello_hook(int temp_c) {
    /* Benign pass-through hook proving C code in cave_primary (0x408D4000)
     * executes cleanly inside the Z5 II RTOS during normal boot. */
    original_40c8f574(temp_c);
}
"""


def encode_bl(pc: int, target: int) -> bytes:
    delta = target - pc
    assert (delta & 3) == 0 and -(1 << 27) <= delta < (1 << 27), f"BL out of range: {delta:#x}"
    insn = 0x94000000 | ((delta >> 2) & 0x03FFFFFF)
    return struct.pack("<I", insn)


def main() -> None:
    out_dir = ROOT / "build" / "hello_world"
    out_dir.mkdir(parents=True, exist_ok=True)

    stock_raw = (ROOT / "origin_bin" / "Z5_2_0120.bin").read_bytes()
    aes_48b = (ROOT / "keys_backup" / "z52_aes_48b.bin").read_bytes()
    salt_8b = (ROOT / "keys_backup" / "z52_sha1_salt_8b.bin").read_bytes()

    print("[1/5] Compiling & linking AArch64 C hook into cave_primary (0x408D4000)...")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "hello_hook.c"
        src.write_text(HELLO_C, encoding="utf-8")
        blob, syms, relocs = compile_and_link(
            src,
            cave_va=0x408D4000,
            limit_va=0x408E0000,
            entry="z52_hello_hook",
        )
    print(f"      Linked {len(blob)} bytes, entry={hex(syms['z52_hello_hook'])}, relocs={len(relocs)}")

    print("[2/5] Applying checked edits to eg2270_0120i0.bi...")
    pkg = Z52Package(stock_raw, aes_48b, salt_8b)
    img = Image(pkg.eg_payload)

    # 1. Inject compiled C code into cave_primary (verifies target is zero-filled)
    img.put(0x408D4000, blob, "hello_world C hook in cave_primary", zero=True)

    # 2. Extend loader .text copy boundary at 0x41158498: MOVZ/MOVK X8, 0x408D3458 -> 0x40C00000
    img.put(
        0x41158498,
        movz(8, 0x0000) + movk(8, 0x40C0, 16),
        "extend .text copy end to cover cave_primary",
        expected=movz(8, 0x3458) + movk(8, 0x408D, 16),
    )

    # 3. Redirect BL 0x40C8F574 at 0x40E86A04 -> BL 0x408D4000
    img.put(
        0x40E86A04,
        branch(0x40E86A04, 0x408D4000, link=True),
        "hook battery-temp call at 0x40E86A04 -> 0x408D4000",
        expected=branch(0x40E86A04, 0x40C8F574, link=True),
    )

    patched_main = img.finalize()
    eg_out = out_dir / "eg2270_hello.bi"
    eg_out.write_bytes(patched_main)
    print(f"      Wrote decrypted QEMU image: {eg_out} ({len(patched_main):,} bytes)")

    print("[3/5] Repacking full encrypted Z5_2_0120_hello.bin...")
    patched_raw = pkg.replace_main(patched_main, new_eg_name="eg2270_0120h0.bi")
    pkg_out = out_dir / "Z5_2_0120_hello.bin"
    pkg_out.write_bytes(patched_raw)
    print(f"      Wrote encrypted package:    {pkg_out} ({len(patched_raw):,} bytes)")

    print("[4/5] Running independent verification...")
    allowed = [(e["offset"], e["offset"] + e["bytes"]) for e in img.edits]
    report = verify_package_pair(
        stock_raw,
        patched_raw,
        aes_48b,
        salt_8b,
        allowed_main_ranges=allowed,
        expected_eg_name="eg2270_0120h0.bi",
    )
    print(json.dumps(report, indent=2))
    print("\n[5/5] Build & verify PASSED! Ready to boot build/hello_world/eg2270_hello.bi in QEMU.")


if __name__ == "__main__":
    main()

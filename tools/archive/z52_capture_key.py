#!/usr/bin/env python3
"""
Z5 II Automated Firmware Key Capture Tool

1. Monitors USB WPD for the Z5 II to be unplugged (if currently connected) and re-plugged.
2. Immediately dumps the Z5 II RTOS<->Linux shared memory allocator table (0x0A02FC0B90)
   and the active/recent shared memory data buffers (around 0x0A14F49E00+).
3. Automatically scans the captured memory against origin_bin/Z5_2_0111.bin for the
   RSA-2048 private key and/or 48-byte AES-256-CTR Key+IV material.
"""

from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nikon_fw_tool as nft
import nikon_ptp_mem as ptp

SHM_CTRL_ADDR = 0x0A02FC0B90
SHM_CTRL_SIZE = 0x2000  # Covers header + 128 * 0x28 (0x1400) slots + margin
SHM_SLOTS_OFFSET = 0x50  # 0x0A02FC0BE0 - 0x0A02FC0B90
SLOT_SIZE = 0x28
NUM_SLOTS = 128


def parse_shm_slots(ctrl_bytes: bytes):
    shm_base = struct.unpack_from("<Q", ctrl_bytes, 0x08)[0]
    slot_count = struct.unpack_from("<I", ctrl_bytes, 0x2C)[0]
    alloc_count = struct.unpack_from("<Q", ctrl_bytes, 0x30)[0]
    slots = []
    for i in range(min(slot_count or NUM_SLOTS, (len(ctrl_bytes) - SHM_SLOTS_OFFSET) // SLOT_SIZE)):
        off = SHM_SLOTS_OFFSET + i * SLOT_SIZE
        state = struct.unpack_from("<Q", ctrl_bytes, off)[0]
        addr = struct.unpack_from("<Q", ctrl_bytes, off + 0x18)[0]
        rem = struct.unpack_from("<Q", ctrl_bytes, off + 0x20)[0]
        if addr != 0:
            slots.append((i, state, addr, rem))
    return shm_base, alloc_count, slots


def capture_once(fw_path: Path, out_dir: Path, window_before: int, window_after: int, wait_replug: bool) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)

    if wait_replug:
        # If currently connected, wait for unplug first
        try:
            ptp.find_nikon_device()
            print("[1/3] Camera currently connected. Please UNPLUG the USB cable now...")
            while True:
                try:
                    ptp.find_nikon_device()
                    time.sleep(0.15)
                except RuntimeError:
                    break
            print("      USB unplugged!")
        except RuntimeError:
            pass

        print("[2/3] On the camera (with Z5_2_0111.bin on SD card):")
        print("      -> Open Menu -> Setup -> Firmware Version (wait until version screen appears)")
        print("      -> IMMEDIATELY plug the USB cable back in!")
        while True:
            try:
                dev_id, name, mfg = ptp.find_nikon_device()
                break
            except RuntimeError:
                time.sleep(0.1)
    else:
        dev_id, name, mfg = ptp.find_nikon_device()

    t0 = time.monotonic()
    print(f"[3/3] Detected {name} ({mfg})! Capturing shared memory immediately...")

    with ptp.NikonPtpDevice(dev_id) as cam:
        cam.init_ext()
        ctrl = cam.read_memory(SHM_CTRL_ADDR, SHM_CTRL_SIZE, progress=False)
        shm_base, alloc_count, slots = parse_shm_slots(ctrl)
        print(f"      SHM base=0x{shm_base:010X}, active_slots={alloc_count}, parsed={len(slots)}")

        # Find frontier (highest address in slot table, usually the free-list tail)
        frontier = max((s[2] for s in slots), default=0x0A14F49E00)
        print(f"      SHM frontier=0x{frontier:010X}")
        for idx, state, addr, rem in slots[-8:]:
            print(f"        slot[{idx:3d}] state={state} addr=0x{addr:010X} rem=0x{rem:X}")

        dump_start = max(shm_base, (frontier - window_before) & ~0xFFF)
        dump_size = window_before + window_after
        print(f"      Dumping 0x{dump_size:X} ({dump_size // 1024} KB) from 0x{dump_start:010X}...")
        shm_win = cam.read_memory(dump_start, dump_size, progress=True)
        cam.cleanup_ext()

    dt = time.monotonic() - t0
    ctrl_file = out_dir / "shm_ctrl_capture.bin"
    win_file = out_dir / "shm_window_capture.bin"
    ctrl_file.write_bytes(ctrl)
    win_file.write_bytes(shm_win)
    print(f"      Capture complete in {dt:.2f}s! Saved to {win_file}")

    # Immediately scan for RSA / AES keys against the firmware
    print("\nScanning captured shared memory for RSA private key or 48-byte AES Key+IV...")
    args = argparse.Namespace(
        dump=str(win_file),
        firmware=str(fw_path),
        step=4,
        skip_aes_scan=False,
        save_aes=str(out_dir / "z52_aes_48b.bin"),
        save_rsa=str(out_dir / "z52_rsa_priv.pem"),
    )
    rc = nft.cmd_scan_dump(args)
    if rc == 0:
        print("\nSUCCESS! Key recovered and verified against Z5_2_0111.bin!")
    else:
        print("\nKey not found in this window. Try increasing --window-before/--window-after or plugging in faster.")
    return rc


def main() -> int:
    p = argparse.ArgumentParser(description="Z5 II Automated Shared-Memory Key Capture")
    p.add_argument("--firmware", default=r"d:\Z52_CUSTOM_FIRMWARE\origin_bin\Z5_2_0111.bin")
    p.add_argument("--out-dir", default=r"d:\Z52_CUSTOM_FIRMWARE\dumps\key_capture")
    p.add_argument("--window-before", type=lambda s: int(s, 0), default=0x20000, help="Bytes before frontier (default 128KB)")
    p.add_argument("--window-after", type=lambda s: int(s, 0), default=0x60000, help="Bytes after frontier (default 384KB)")
    p.add_argument("--now", action="store_true", help="Capture immediately without waiting for unplug/replug")
    args = p.parse_args()

    hr = ptp.ole32.CoInitializeEx(None, ptp.COINIT_MULTITHREADED)
    need_uninit = hr in (0, 1)
    try:
        return capture_once(
            Path(args.firmware),
            Path(args.out_dir),
            args.window_before,
            args.window_after,
            wait_replug=not args.now,
        )
    finally:
        if need_uninit:
            ctypes.windll.ole32.CoUninitialize()


if __name__ == "__main__":
    raise SystemExit(main())

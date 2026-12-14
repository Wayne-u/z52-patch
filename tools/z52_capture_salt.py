#!/usr/bin/env python3
"""Capture the 8-byte outer SHA-1 salt from Nikon Z5 II DRAM (0x0A04D90CD8) via USB PTP.

Background (verified from Z5 II C1.20 eg2270_0120i0.bi):
- FirmwareChkLib context lives at VA/PA 0x0A04D90CD8 (64 bytes):
    +0x00: u64 plaintext_buf
    +0x08: u32 plaintext_len
    +0x10: u64 salt_transform_cb (0x40FFE05C -> 0x41163FA4)
    +0x18: 8B  salt8 (initialized from LOADER 0x4000250C, then transformed in-place
                      into the final 8-byte SHA-1 trailing salt by 0x41163FA4)
    +0x20: u32 param
    +0x2c: 20B expected_sha1
- Caller 0x40FFDEA0 clears the context BEFORE verifying, and NEVER clears it AFTER.
- Once triggered on the camera, reading 0x0A04D90CD8 over USB PTP immediately yields
  the final 8-byte trailing salt without hardware NOR Flash dumping.
"""

import argparse
import hashlib
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nikon_ptp_mem as ptp
import nikon_fw_tool as fwt

CTX_ADDR = 0x0A04D90CD8
CTX_READ_ADDR = 0x0A04D90CC0
CTX_READ_SIZE = 0x80


def verify_salt_against_firmware(fw_path: Path, aes_file: Path, salt8: bytes) -> tuple[bool, str, str]:
    raw = fw_path.read_bytes()
    expected = raw[0x240:0x254]
    aes_material = aes_file.read_bytes()
    key, iv = aes_material[:32], aes_material[32:48]
    # Decrypt inner plaintext starting at 0x260 (first 32B plaintext, 0x280+ AES-CTR with IV+2)
    inner_plain = raw[0x260:0x280] + fwt.aes_ctr_crypt(key, iv, raw[0x280:], block_offset=2)
    actual = hashlib.sha1(inner_plain + salt8).digest()
    return actual == expected, actual.hex(), expected.hex()


def read_ctx_once(fw_path: Path, aes_file: Path, out_dir: Path) -> bool:
    devs = ptp.list_wpd_devices()
    if not devs:
        return False
    dev_id, name, mfg = devs[0]
    print(f"Connected to {name} ({mfg})")
    with ptp.NikonPtpDevice(dev_id) as cam:
        cam.init_ext()
        try:
            data = cam.read_memory(CTX_READ_ADDR, CTX_READ_SIZE, progress=False)
        finally:
            try:
                cam.cleanup_ext()
            except Exception:
                pass
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "fwchk_ctx.bin").write_bytes(data)

    ctx = data[0x18:0x18 + 0x40]  # 0x0A04D90CD8
    buf, length, _pad, cb, salt_u64, param = struct.unpack_from("<QIIQQI", ctx, 0)
    salt8 = ctx[0x18:0x20]
    exp_sha1 = ctx[0x2C:0x40]

    print(f"ctx @ {CTX_ADDR:#x}:")
    print(f"  buf      = {buf:#x}")
    print(f"  len      = {length:#x} ({length})")
    print(f"  cb       = {cb:#x}")
    print(f"  salt8    = {salt8.hex()}  (u64 LE: {salt_u64:#018x})")
    print(f"  param    = {param:#010x}")
    print(f"  exp_sha1 = {exp_sha1.hex()}")

    if salt8 == b"\x00" * 8:
        print("[-] Context is still all zeros (FirmwareChkLib verify has not run since boot).")
        return False

    print("[*] Verifying candidate 8-byte salt against official firmware SHA-1...")
    ok, actual_hex, expected_hex = verify_salt_against_firmware(fw_path, aes_file, salt8)
    print(f"  expected: {expected_hex}")
    print(f"  actual  : {actual_hex}")
    if ok:
        salt_file = out_dir / "z52_sha1_salt_8b.bin"
        salt_file.write_bytes(salt8)
        print(f"[+] SUCCESS! Outer SHA-1 matches 100%! Saved 8-byte salt to {salt_file}")
        return True

    # Also test byte-reversed salt8 just in case
    ok_rev, actual_rev, _ = verify_salt_against_firmware(fw_path, aes_file, salt8[::-1])
    if ok_rev:
        salt_file = out_dir / "z52_sha1_salt_8b.bin"
        salt_file.write_bytes(salt8[::-1])
        print(f"[+] SUCCESS (byte-reversed)! Saved 8-byte salt to {salt_file}")
        return True

    print("[-] Salt did not match outer SHA-1 yet (maybe raw seed before transform?).")
    return False


def main():
    ap = argparse.ArgumentParser(description="Capture Z5 II 8-byte outer SHA-1 salt from DRAM")
    ap.add_argument("--fw", type=Path, default=Path(r"d:\Z52_CUSTOM_FIRMWARE\origin_bin\Z5_2_0120.bin"))
    ap.add_argument("--aes-file", type=Path, default=Path(r"d:\Z52_CUSTOM_FIRMWARE\dumps\key_capture\z52_aes_48b.bin"))
    ap.add_argument("--out-dir", type=Path, default=Path(r"d:\Z52_CUSTOM_FIRMWARE\dumps\key_capture"))
    ap.add_argument("--watch", action="store_true", help="Wait for USB unplug -> replug, then read immediately")
    args = ap.parse_args()

    ptp.ole32.CoInitializeEx(None, ptp.COINIT_MULTITHREADED)
    if not args.watch:
        ok = read_ctx_once(args.fw, args.aes_file, args.out_dir)
        sys.exit(0 if ok else 1)

    print("Watching USB... Please UNPLUG USB, trigger Firmware Version/Check on Z5 II, then REPLUG USB.")
    saw_unplug = not bool(ptp.list_wpd_devices())
    while True:
        devs = ptp.list_wpd_devices()
        if not saw_unplug:
            if not devs:
                saw_unplug = True
                print("[*] Camera unplugged. Trigger firmware check on camera, then plug USB back in...")
        else:
            if devs:
                print("[*] Camera reconnected! Waiting 1.5s for MTP/PTP ready...")
                time.sleep(1.5)
                try:
                    ok = read_ctx_once(args.fw, args.aes_file, args.out_dir)
                    sys.exit(0 if ok else 1)
                except Exception as e:
                    print(f"[!] Read failed ({e}), retrying in 1.5s...")
                    time.sleep(1.5)
                    ok = read_ctx_once(args.fw, args.aes_file, args.out_dir)
                    sys.exit(0 if ok else 1)
        time.sleep(0.5)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Nikon EXPEED 7 New-Container Firmware Tool (Z5 II / Z6 III / Zf / Z50 II / ZR)

Implements the container specification documented in Ran-ying/Z63:
  - Container inspection (`info`)
  - Offline decryption & unpacking (`unpack`) with 48-byte AES-256-CTR material or RSA-2048 private key
  - Automated key recovery from RAM / PTP dumps (`scan-dump`) tested directly against the firmware header
  - Component & whole-package CRC16/XMODEM verification (`verify`)
  - Firmware repacking (`repack`) with CRC16 recalculation, optional 16-byte alignment, and salted SHA-1

Dependencies: Python 3.10+ and `cryptography`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

OUTER_HEADER_SIZE = 0x260
PREFIX_OFFSET = 0x260
PREFIX_SIZE = 0x20
DIR_OFFSET = 0x280
DIR_HEADER_SIZE = 0x10
COMP_REC_SIZE = 0x20
TRAILER_SIZE = 0x10
RSA_SLOT_A_OFFSET = 0x020
RSA_SLOT_A_SIZE = 0x100
RSA_SLOT_B_OFFSET = 0x120
RSA_SLOT_B_SIZE = 0x100
MIRROR_OFFSET = 0x220
SHA1_OFFSET = 0x240
SHA1_SIZE = 0x14

EXPECTED_PREFIX = b" " * PREFIX_SIZE


def crc16_xmodem(data: bytes | memoryview, init: int = 0x0000) -> int:
    """CRC16/XMODEM (poly=0x1021, init=0x0000, refin=False, refout=False, xorout=0x0000)."""
    crc = init & 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


# Precompute 256-entry lookup table for fast CRC16/XMODEM over ~100MB firmware files
_CRC16_TABLE = [crc16_xmodem(bytes([i])) for i in range(256)]


def crc16_xmodem_fast(data: bytes | bytearray | memoryview, init: int = 0x0000) -> int:
    """Table-driven CRC16/XMODEM (~10x faster for large firmware components)."""
    crc = init & 0xFFFF
    table = _CRC16_TABLE
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ table[((crc >> 8) ^ b) & 0xFF]
    return crc


def iv_add(iv16: bytes, block_offset: int) -> bytes:
    """Increment 128-bit big-endian AES-CTR counter by `block_offset` blocks."""
    val = (int.from_bytes(iv16, "big") + block_offset) & ((1 << 128) - 1)
    return val.to_bytes(16, "big")


def aes_ctr_crypt(key32: bytes, iv16: bytes, data: bytes, block_offset: int = 2) -> bytes:
    """
    Encrypt/decrypt data starting at file offset 0x260 + block_offset*16.
    Per Ran-ying/Z63: counter zero-point (IV+0) is at 0x260; 0x260..0x27F is plaintext,
    so 0x280 starts at IV+2.
    """
    ctr_iv = iv_add(iv16, block_offset)
    cipher = Cipher(algorithms.AES(key32), modes.CTR(ctr_iv))
    ctx = cipher.encryptor()
    return ctx.update(data) + ctx.finalize()


def load_aes_material(
    aes_hex: Optional[str] = None,
    aes_file: Optional[str] = None,
    rsa_key_path: Optional[str] = None,
    fw_data: Optional[bytes] = None,
) -> tuple[bytes, bytes]:
    """Load (key32, iv16) from hex string, binary/hex file, or RSA-2048 private key + Slot A."""
    if aes_hex:
        raw = bytes.fromhex(re.sub(r"\s+", "", aes_hex))
        if len(raw) != 48:
            raise ValueError(f"--aes-hex must decode to 48 bytes (got {len(raw)})")
        return raw[:32], raw[32:48]

    if aes_file:
        content = Path(aes_file).read_bytes()
        if len(content) == 48:
            return content[:32], content[32:48]
        # Try hex text
        text = content.decode("ascii", errors="ignore")
        cleaned = re.sub(r"[^0-9a-fA-F]", "", text)
        if len(cleaned) == 96:
            raw = bytes.fromhex(cleaned)
            return raw[:32], raw[32:48]
        raise ValueError(
            f"AES key file {aes_file!r} must be 48 raw bytes or 96 hex characters (got {len(content)} bytes)"
        )

    if rsa_key_path:
        if fw_data is None:
            raise ValueError("Firmware data is required to decrypt RSA Slot A")
        key_bytes = Path(rsa_key_path).read_bytes()
        if b"-----BEGIN" in key_bytes:
            priv_key = serialization.load_pem_private_key(key_bytes, password=None)
        else:
            priv_key = serialization.load_der_private_key(key_bytes, password=None)

        slot_a = fw_data[RSA_SLOT_A_OFFSET : RSA_SLOT_A_OFFSET + RSA_SLOT_A_SIZE]
        decrypted = priv_key.decrypt(slot_a, asym_padding.PKCS1v15())
        if len(decrypted) != 48:
            raise ValueError(f"RSA Slot A decrypted to {len(decrypted)} bytes (expected 48)")
        return decrypted[:32], decrypted[32:48]

    raise ValueError("Must provide one of --aes-hex, --aes-file, or --rsa-key")


def validate_dir_header(plain16: bytes) -> Optional[tuple[int, int]]:
    """
    Validate a decrypted 16-byte directory header (0x280..0x28F).
    Returns (component_count, directory_size) if valid, else None.
    """
    rsv0, count, dir_size, rsv1, rsv2 = struct.unpack(">HHIII", plain16)
    if rsv0 != 0 or rsv1 != 0 or rsv2 != 0:
        return None
    if not (1 <= count <= 32):
        return None
    if dir_size != 48 + 32 * count:
        return None
    return count, dir_size


def parse_outer_header(fw_data: bytes) -> dict:
    if len(fw_data) < DIR_OFFSET + DIR_HEADER_SIZE + TRAILER_SIZE:
        raise ValueError("File too small to be a Nikon EXPEED 7 firmware container")

    hdr = fw_data[0x000:0x020]
    mirror = fw_data[MIRROR_OFFSET : MIRROR_OFFSET + 0x20]
    sha1 = fw_data[SHA1_OFFSET : SHA1_OFFSET + SHA1_SIZE]
    other = fw_data[0x254:0x260]
    prefix = fw_data[PREFIX_OFFSET : PREFIX_OFFSET + PREFIX_SIZE]

    return {
        "file_size": len(fw_data),
        "header_hex": hdr.hex(),
        "mirror_ok": mirror == hdr[::-1],
        "mirror_first_byte": f"0x{mirror[0]:02X}",
        "outer_sha1": sha1.hex(),
        "other_header_hex": other.hex(),
        "prefix_ok": prefix == EXPECTED_PREFIX,
    }


def cmd_info(args: argparse.Namespace) -> int:
    fw_path = Path(args.firmware)
    data = fw_path.read_bytes()
    info = parse_outer_header(data)
    print(f"File:              {fw_path}")
    print(f"Size:              {info['file_size']:,} bytes (0x{info['file_size']:X})")
    print(f"Outer Header:      {info['header_hex']}")
    print(f"Mirror OK:         {info['mirror_ok']} (first byte {info['mirror_first_byte']})")
    print(f"Outer SHA-1:       {info['outer_sha1']}")
    print(f"Other 0x254-0x25F: {info['other_header_hex']}")
    print(f"0x260 Prefix OK:   {info['prefix_ok']} (32 ASCII spaces)")
    return 0


def decrypt_and_parse(fw_data: bytes, key32: bytes, iv16: bytes) -> dict:
    info = parse_outer_header(fw_data)
    if not info["mirror_ok"] or not info["prefix_ok"]:
        raise ValueError("Outer container header validation failed")

    # Quick check on directory header first
    dir_hdr_plain = aes_ctr_crypt(key32, iv16, fw_data[DIR_OFFSET : DIR_OFFSET + DIR_HEADER_SIZE], block_offset=2)
    parsed_hdr = validate_dir_header(dir_hdr_plain)
    if parsed_hdr is None:
        raise ValueError(
            f"AES key/IV failed directory header validation! Decrypted 0x280..0x28F = {dir_hdr_plain.hex()}"
        )
    count, dir_size = parsed_hdr

    # Decrypt everything from 0x280 to EOF
    enc_body = fw_data[DIR_OFFSET:]
    dec_body = aes_ctr_crypt(key32, iv16, enc_body, block_offset=2)

    # Full inner plaintext starts at 0x260 (32 plaintext spaces + decrypted 0x280..EOF)
    inner_plain = fw_data[PREFIX_OFFSET:DIR_OFFSET] + dec_body

    # Parse component records (offset 0x30 inside inner_plain = 0x290 in file)
    components = []
    for i in range(count):
        rec_off = 0x30 + i * COMP_REC_SIZE
        rec = inner_plain[rec_off : rec_off + COMP_REC_SIZE]
        name_raw, rel_off, length, rsv = struct.unpack(">16sIIQ", rec)
        name = name_raw.rstrip(b"\x00").decode("ascii", errors="replace")
        comp_bytes = inner_plain[rel_off : rel_off + length]
        comp_crc_rem = crc16_xmodem_fast(comp_bytes)
        comp_stored_crc = struct.unpack(">H", comp_bytes[-2:])[0] if len(comp_bytes) >= 2 else -1
        components.append(
            {
                "index": i,
                "name": name,
                "rel_offset": rel_off,
                "file_offset": PREFIX_OFFSET + rel_off,
                "length": length,
                "crc16_ok": comp_crc_rem == 0,
                "crc16_stored": f"0x{comp_stored_crc:04X}",
                "data": comp_bytes,
            }
        )

    # Whole-package CRC16: trailer is last 16 bytes of inner_plain
    trailer = inner_plain[-TRAILER_SIZE:]
    pkg_stored_crc = struct.unpack(">H", trailer[:2])[0]
    pkg_calc_crc = crc16_xmodem_fast(inner_plain[:-TRAILER_SIZE])
    pkg_crc_ok = pkg_stored_crc == pkg_calc_crc

    # Detect alignment padding between components
    alignment = 1
    for i in range(len(components)):
        end_off = components[i]["rel_offset"] + components[i]["length"]
        next_off = components[i + 1]["rel_offset"] if i + 1 < len(components) else len(inner_plain) - TRAILER_SIZE
        gap = next_off - end_off
        if gap > 0:
            alignment = 16

    return {
        "outer": info,
        "component_count": count,
        "directory_size": dir_size,
        "alignment": alignment,
        "components": components,
        "trailer": trailer,
        "pkg_crc_ok": pkg_crc_ok,
        "pkg_crc_stored": f"0x{pkg_stored_crc:04X}",
        "pkg_crc_calc": f"0x{pkg_calc_crc:04X}",
        "inner_plain": inner_plain,
    }


def cmd_unpack(args: argparse.Namespace) -> int:
    fw_path = Path(args.firmware)
    fw_data = fw_path.read_bytes()
    key32, iv16 = load_aes_material(args.aes_hex, args.aes_file, args.rsa_key, fw_data)

    print(f"AES-256 Key: {key32.hex()}")
    print(f"AES-CTR IV:  {iv16.hex()}")

    if args.save_aes:
        Path(args.save_aes).write_bytes(key32 + iv16)
        print(f"Saved 48-byte AES material to {args.save_aes}")

    result = decrypt_and_parse(fw_data, key32, iv16)
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(
        f"\nDirectory OK: {result['component_count']} components, "
        f"dir_size={result['directory_size']}, alignment={result['alignment']}B"
    )
    print(
        f"Package CRC16: {'PASS' if result['pkg_crc_ok'] else 'FAIL'} "
        f"(stored={result['pkg_crc_stored']}, calc={result['pkg_crc_calc']})"
    )

    manifest = {
        "source_file": fw_path.name,
        "outer_sha1": result["outer"]["outer_sha1"],
        "alignment": result["alignment"],
        "trailer_reserved_hex": result["trailer"][2:].hex(),
        "components": [],
    }

    print("\nComponents:")
    for comp in result["components"]:
        status = "OK" if comp["crc16_ok"] else "CRC FAIL"
        print(
            f"  [{comp['index']}] {comp['name']:<18} "
            f"offset=0x{comp['file_offset']:08X} ({comp['file_offset']:>10,})  "
            f"len={comp['length']:>10,}  CRC16={comp['crc16_stored']} [{status}]"
        )
        comp_path = out_dir / comp["name"]
        comp_path.write_bytes(comp["data"])
        manifest["components"].append(
            {
                "name": comp["name"],
                "file": comp["name"],
                "orig_rel_offset": comp["rel_offset"],
                "orig_length": comp["length"],
                "crc16_ok": comp["crc16_ok"],
            }
        )

    # Save outer header + inner plaintext (optional) + manifest
    (out_dir / "outer_header.bin").write_bytes(fw_data[:OUTER_HEADER_SIZE])
    if args.save_inner:
        (out_dir / "inner_plain.bin").write_bytes(result["inner_plain"])
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Optional salt verification
    if args.salt_hex:
        salt = bytes.fromhex(re.sub(r"\s+", "", args.salt_hex))
        calc_sha1 = hashlib.sha1(result["inner_plain"] + salt).hexdigest()
        match = calc_sha1 == result["outer"]["outer_sha1"]
        print(f"\nOuter Salted SHA-1: {'PASS' if match else 'FAIL'} (calc={calc_sha1})")

    print(f"\nUnpacked successfully to: {out_dir}")
    return 0


def cmd_repack(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir)
    manifest = json.loads((in_dir / "manifest.json").read_text(encoding="utf-8"))
    outer_header = bytearray((in_dir / "outer_header.bin").read_bytes())
    if len(outer_header) != OUTER_HEADER_SIZE:
        raise ValueError(f"outer_header.bin must be {OUTER_HEADER_SIZE} bytes")

    key32, iv16 = load_aes_material(args.aes_hex, args.aes_file, args.rsa_key, bytes(outer_header))
    alignment = int(manifest.get("alignment", 1))
    trailer_rsv = bytes.fromhex(manifest["trailer_reserved_hex"])
    if len(trailer_rsv) != 14:
        raise ValueError("trailer_reserved_hex must be 14 bytes")

    comp_entries = manifest["components"]
    count = len(comp_entries)
    dir_size = 48 + 32 * count

    # Build inner plaintext starting at 0x260
    inner = bytearray()
    inner.extend(EXPECTED_PREFIX)  # 0x260..0x27F (32 bytes)
    inner.extend(struct.pack(">HHIII", 0, count, dir_size, 0, 0))  # 0x280..0x28F (16 bytes)

    # Placeholder for component records
    rec_start = len(inner)
    inner.extend(b"\x00" * (count * COMP_REC_SIZE))

    # Append component payloads with recomputed CRC16
    records = []
    for entry in comp_entries:
        comp_data = bytearray((in_dir / entry["file"]).read_bytes())
        if len(comp_data) < 2:
            raise ValueError(f"Component {entry['name']} is too small (< 2 bytes)")

        if not args.keep_component_crc:
            new_crc = crc16_xmodem_fast(comp_data[:-2])
            comp_data[-2:] = struct.pack(">H", new_crc)

        if alignment > 1:
            pad = (-len(inner)) % alignment
            if pad:
                inner.extend(b"\x00" * pad)

        rel_off = len(inner)
        inner.extend(comp_data)
        name_bytes = entry["name"].encode("ascii")
        if len(name_bytes) > 16:
            raise ValueError(f"Component name too long (>16 bytes): {entry['name']}")
        records.append((name_bytes.ljust(16, b"\x00"), rel_off, len(comp_data)))

    # Alignment padding before 16-byte trailer if aligned container
    if alignment > 1:
        pad = (-len(inner)) % alignment
        if pad:
            inner.extend(b"\x00" * pad)

    # Write component records into directory
    for idx, (name16, rel_off, length) in enumerate(records):
        off = rec_start + idx * COMP_REC_SIZE
        inner[off : off + COMP_REC_SIZE] = struct.pack(">16sIIQ", name16, rel_off, length, 0)

    # Compute whole-package CRC16 over inner[0 : end_before_trailer]
    pkg_crc = crc16_xmodem_fast(inner)
    inner.extend(struct.pack(">H", pkg_crc))
    inner.extend(trailer_rsv)

    # Outer salted SHA-1
    if args.salt_hex:
        salt = bytes.fromhex(re.sub(r"\s+", "", args.salt_hex))
        if len(salt) != 8:
            raise ValueError(f"Salt must be 8 bytes (got {len(salt)})")
        sha1_digest = hashlib.sha1(bytes(inner) + salt).digest()
        outer_header[SHA1_OFFSET : SHA1_OFFSET + SHA1_SIZE] = sha1_digest
        print(f"Updated outer salted SHA-1: {sha1_digest.hex()}")
    else:
        print(
            "WARNING: --salt-hex not provided; outer SHA-1 (0x240..0x253) was NOT recalculated.\n"
            "         Camera installer will reject modified firmware without a valid outer SHA-1."
        )

    # Re-encrypt from 0x280 (inner[32:]) with IV+2
    enc_body = aes_ctr_crypt(key32, iv16, bytes(inner[PREFIX_SIZE:]), block_offset=2)
    out_bytes = bytes(outer_header) + bytes(inner[:PREFIX_SIZE]) + enc_body

    out_path = Path(args.output)
    out_path.write_bytes(out_bytes)
    print(f"Wrote repacked firmware ({len(out_bytes):,} bytes) to: {out_path}")

    # Offline read-back verification
    print("\nRunning offline read-back verification...")
    verify = decrypt_and_parse(out_bytes, key32, iv16)
    all_comp_ok = all(c["crc16_ok"] for c in verify["components"])
    print(f"  Components CRC16: {'PASS' if all_comp_ok else 'FAIL'}")
    print(f"  Package CRC16:    {'PASS' if verify['pkg_crc_ok'] else 'FAIL'} ({verify['pkg_crc_stored']})")
    if not (all_comp_ok and verify["pkg_crc_ok"]):
        return 1
    return 0


def cmd_scan_dump(args: argparse.Namespace) -> int:
    """
    Scan a binary memory dump (e.g. from PTP 0xF032) for:
      1. PEM or DER RSA-2048 private keys that decrypt Slot A (0x020..0x11F)
      2. Raw 48-byte AES-256-CTR (Key + IV) sequences that decrypt 0x280..0x28F into a valid directory header
    """
    fw_data = Path(args.firmware).read_bytes()
    dump_data = Path(args.dump).read_bytes()
    slot_a = fw_data[RSA_SLOT_A_OFFSET : RSA_SLOT_A_OFFSET + RSA_SLOT_A_SIZE]
    enc_dir_hdr = fw_data[DIR_OFFSET : DIR_OFFSET + DIR_HEADER_SIZE]

    found = False

    # 1. Scan for PEM RSA private keys
    print(f"Scanning {args.dump} ({len(dump_data):,} bytes) for PEM RSA private keys...")
    for m in re.finditer(
        rb"-----BEGIN (?:RSA )?PRIVATE KEY-----.*?-----END (?:RSA )?PRIVATE KEY-----",
        dump_data,
        re.DOTALL,
    ):
        try:
            priv_key = serialization.load_pem_private_key(m.group(0), password=None)
            dec = priv_key.decrypt(slot_a, asym_padding.PKCS1v15())
            if len(dec) == 48:
                plain_hdr = aes_ctr_crypt(dec[:32], dec[32:48], enc_dir_hdr, block_offset=2)
                if validate_dir_header(plain_hdr):
                    print(f"  [MATCH!] Valid PEM RSA private key at dump offset 0x{m.start():X}!")
                    print(f"           AES-256 Key: {dec[:32].hex()}")
                    print(f"           AES-CTR IV:  {dec[32:48].hex()}")
                    if args.save_aes:
                        Path(args.save_aes).write_bytes(dec)
                        print(f"           Saved 48-byte AES material to {args.save_aes}")
                    if args.save_rsa:
                        Path(args.save_rsa).write_bytes(m.group(0))
                        print(f"           Saved RSA PEM key to {args.save_rsa}")
                    found = True
        except Exception:
            pass

    # 1b. Also scan for bare base64 PKCS#1/PKCS#8 bodies starting with MIIEp / MIIEv
    for m in re.finditer(rb"MIIE[pv][A-Za-z0-9+/=\r\n]{1400,2000}", dump_data):
        body = re.sub(rb"[^A-Za-z0-9+/=]", b"", m.group(0))
        for header, footer in [
            (b"-----BEGIN RSA PRIVATE KEY-----\n", b"\n-----END RSA PRIVATE KEY-----\n"),
            (b"-----BEGIN PRIVATE KEY-----\n", b"\n-----END PRIVATE KEY-----\n"),
        ]:
            try:
                pem = header + body + footer
                priv_key = serialization.load_pem_private_key(pem, password=None)
                dec = priv_key.decrypt(slot_a, asym_padding.PKCS1v15())
                if len(dec) == 48:
                    plain_hdr = aes_ctr_crypt(dec[:32], dec[32:48], enc_dir_hdr, block_offset=2)
                    if validate_dir_header(plain_hdr):
                        print(f"  [MATCH!] Valid bare-base64 RSA key at dump offset 0x{m.start():X}!")
                        print(f"           AES-256 Key: {dec[:32].hex()}")
                        print(f"           AES-CTR IV:  {dec[32:48].hex()}")
                        if args.save_aes:
                            Path(args.save_aes).write_bytes(dec)
                        if args.save_rsa:
                            Path(args.save_rsa).write_bytes(pem)
                        found = True
                        break
            except Exception:
                pass

    # 2. Scan for raw 48-byte AES-256-CTR (Key + IV) at step-byte alignment (default 4 bytes)
    step = args.step
    if not args.skip_aes_scan and len(dump_data) >= 48:
        total_steps = (len(dump_data) - 48) // step + 1
        print(f"Scanning for 48-byte AES-256-CTR Key+IV (step={step}, {total_steps:,} positions)...")
        mv = memoryview(dump_data)
        for off in range(0, len(dump_data) - 47, step):
            cand = bytes(mv[off : off + 48])
            # Skip all-zero or low-entropy slices quickly
            if cand[:8] == b"\x00" * 8 or cand[32:40] == b"\x00" * 8:
                continue
            plain_hdr = aes_ctr_crypt(cand[:32], cand[32:48], enc_dir_hdr, block_offset=2)
            parsed = validate_dir_header(plain_hdr)
            if parsed is not None:
                count, dir_size = parsed
                print(
                    f"  [MATCH!] Valid 48-byte AES Key+IV at dump offset 0x{off:X}! "
                    f"(components={count}, dir_size={dir_size})"
                )
                print(f"           AES-256 Key: {cand[:32].hex()}")
                print(f"           AES-CTR IV:  {cand[32:48].hex()}")
                if args.save_aes:
                    Path(args.save_aes).write_bytes(cand)
                    print(f"           Saved 48-byte AES material to {args.save_aes}")
                found = True
                break

    if not found:
        print("No valid RSA private key or 48-byte AES Key+IV found in this dump.")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Nikon EXPEED 7 New-Container Firmware Tool (Z5 II / Z6 III / Zf / Z50 II / ZR)"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Inspect outer container header")
    p_info.add_argument("firmware", help="Path to official .bin firmware file")
    p_info.set_defaults(func=cmd_info)

    p_unpack = sub.add_parser("unpack", help="Decrypt, verify CRC16, and unpack firmware components")
    p_unpack.add_argument("firmware", help="Path to official .bin firmware file")
    p_unpack.add_argument("-o", "--output", required=True, help="Output directory")
    p_unpack.add_argument("--aes-hex", help="96-hex-char AES-256-CTR material (32B key + 16B IV)")
    p_unpack.add_argument("--aes-file", help="Path to 48-byte binary or 96-char hex AES key file")
    p_unpack.add_argument("--rsa-key", help="Path to RSA-2048 private key (PEM or DER)")
    p_unpack.add_argument("--salt-hex", help="Optional 16-hex-char 8-byte SHA-1 salt to verify outer SHA-1")
    p_unpack.add_argument("--save-aes", help="Save extracted 48-byte AES material to file")
    p_unpack.add_argument("--save-inner", action="store_true", help="Also save full inner_plain.bin")
    p_unpack.set_defaults(func=cmd_unpack)

    p_repack = sub.add_parser("repack", help="Repack components into encrypted Nikon firmware container")
    p_repack.add_argument("input_dir", help="Unpacked firmware directory containing manifest.json")
    p_repack.add_argument("-o", "--output", required=True, help="Output .bin firmware file")
    p_repack.add_argument("--aes-hex", help="96-hex-char AES-256-CTR material (32B key + 16B IV)")
    p_repack.add_argument("--aes-file", help="Path to 48-byte binary or 96-char hex AES key file")
    p_repack.add_argument("--rsa-key", help="Path to RSA-2048 private key (PEM or DER)")
    p_repack.add_argument("--salt-hex", help="16-hex-char 8-byte SHA-1 salt for outer header 0x240..0x253")
    p_repack.add_argument(
        "--keep-component-crc",
        action="store_true",
        help="Do not overwrite trailing 2-byte component CRC16",
    )
    p_repack.set_defaults(func=cmd_repack)

    p_scan = sub.add_parser("scan-dump", help="Scan a RAM/PTP dump for RSA or 48-byte AES key")
    p_scan.add_argument("dump", help="Path to raw memory dump file")
    p_scan.add_argument("firmware", help="Path to official .bin firmware file for verification")
    p_scan.add_argument("--step", type=int, default=4, help="Byte alignment step for AES scan (default: 4)")
    p_scan.add_argument("--skip-aes-scan", action="store_true", help="Only scan for RSA keys")
    p_scan.add_argument("--save-aes", help="Save discovered 48-byte AES material to file")
    p_scan.add_argument("--save-rsa", help="Save discovered RSA private key PEM to file")
    p_scan.set_defaults(func=cmd_scan_dump)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

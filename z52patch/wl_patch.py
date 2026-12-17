"""Nikon Z5 II (C1.20) Dynamic SD Patch (`Z52/WL.PATCH`) Builder & Loader ABI Checker.

Implements the flash-once loader + SD card dynamic patch workflow:
  - Compiles and links feature C sources at fixed Dual-View W^X addresses:
      * .text + .rodata -> load_va = 0x40900000 (written via RW alias 0x0A16300000)
      * .data + .bss    -> data_va = 0x0A16580000 (RW- DRAM)
  - Wraps the payload in the 64-byte `WL52` header with IEEE CRC32.
  - Tracks resident loader ABI/trampoline hash in `loader_manifest.json` and
    tells the user unambiguously whether they ONLY need to copy `Z52/WL.PATCH`
    or must reflash `eg2270_loader.bi`.
"""
from __future__ import annotations

import binascii
import hashlib
import json
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from firmware.z52_c120.symbols import FW_HOOKS

from .image import DATA_BYTES, DATA_VA, Image, require
from .linker import (
    R_AARCH64_ABS32,
    R_AARCH64_ABS64,
    R_AARCH64_ADD_ABS_LO12_NC,
    R_AARCH64_ADR_PREL_LO21,
    R_AARCH64_ADR_PREL_PG_HI21,
    R_AARCH64_CALL26,
    R_AARCH64_CONDBR19,
    R_AARCH64_JUMP26,
    R_AARCH64_LDST8_ABS_LO12_NC,
    R_AARCH64_LDST16_ABS_LO12_NC,
    R_AARCH64_LDST32_ABS_LO12_NC,
    R_AARCH64_LDST64_ABS_LO12_NC,
    R_AARCH64_LDST128_ABS_LO12_NC,
    R_AARCH64_PREL32,
    R_AARCH64_TSTBR14,
    _parse_elf,
    _sec_name,
)

# Extra AArch64 relocations emitted under -mcmodel=large for cross-39bit .data/.bss access
R_AARCH64_MOVW_UABS_G0 = 263
R_AARCH64_MOVW_UABS_G0_NC = 264
R_AARCH64_MOVW_UABS_G1 = 265
R_AARCH64_MOVW_UABS_G1_NC = 266
R_AARCH64_MOVW_UABS_G2 = 267
R_AARCH64_MOVW_UABS_G2_NC = 268
R_AARCH64_MOVW_UABS_G3 = 269

# Constants matching runtime/z52_loader_api.h & runtime/z52_loader.h
WL_MAGIC = b"WL52"
WL_MAGIC_U32 = 0x32354C57
LOADER_ABI_VERSION = 1
LOADER_MAX_SLOTS = 64
LOADER_MAX_SUBS = 3

WL_LOAD_VA = 0x40900000
WL_CODE_MAX = 0x00280000       # 2.5 MB: 0x40900000..0x40B7FFFF
WL_FILE_MAX = WL_CODE_MAX      # Max total WL.PATCH file size (64 + code + data)
WL_DATA_VA = 0x0A16580000
WL_DATA_MAX = 0x00060000       # 384 KB loader ABI upper limit
WL_DATA_SAFE_LIMIT = 0x00020000  # 128 KB safe build cap (0x0A16580000..0x0A1659FFFF; preserves 256 KB LUT pool at 0x0A165A0000)
WL_VA_TO_RW_OFFSET = 0x09D5A00000
WL_FLAG_AUTO_ARM = 1 << 0

# Exact 64-byte layout of z52_wl_header_t
WL_HEADER_STRUCT = struct.Struct("<4sIIIIIQIIIII12s")
assert WL_HEADER_STRUCT.size == 64

# Canonical fixed resident trampoline slots (capacity LOADER_MAX_SLOTS = 64; sourced from Layer-1 tables)
_LOADER_SLOT_NAMES: tuple[str, ...] = (
    "jpeg_kick_0",
    "jpeg_kick_1",
    "nraw_rate_0",
    "nraw_rate_1",
    "nraw_rate_2",
    "lv_window_0",
    "og_active_0",
    "og_active_1",
    "og_coded_0",
    "og_coded_1",
    "og_active_2",
    "og_reduced_0",
    "og_reduced_1",
    "og_reduced_2",
    "og_reduced_3",
    "og_reduced_4",
    "og_plan_0",
    "lv_disp_submit",
    "og_plan_1",
    "og_plan_type_mov",
    "og_dims_0",
    "og_dims_1",
    "og_dims_2",
    "og_dims_3",
    "og_dims_4",
    "og_sens_copy",
    "og_size_6k",
    "og_size_4k",
    "og_cls_0",
    "og_cls_1",
    "og_cls_2",
    "og_cls_3",
    "og_cls_4",
    "og_cls_5",
    "og_cls_6",
    "og_cls_7",
    "og_cls_8",
    "og_cls_9",
    "og_cls_10",
    "og_cls_11",
    "og_cls_12",
    "og_cls_13",
    "og_cls_14",
    "og_cls_15",
    "og_cls_16",
    "og_budget_0",
    "og_budget_1",
    "og_nraw_hdr_0",
    "og_nraw_hdr_1",
    "mipu_lv_s1_single",
    "mipu_lv_s1_dual",
    "mipu_lv_s2_single",
    "mipu_lv_s2_dual",
    "lv_disp_task_submit",
    "lv_compare",
    "lv_apply",
    "lv_window_1",
    "lv_window_2",
    "lv_window_3",
    "lv_mask_0",
    "lv_mask_1",
    "avcc_sps",
    "settings_save",
)
assert len(_LOADER_SLOT_NAMES) <= LOADER_MAX_SLOTS


def _resolve_hook_entry(name: str) -> tuple[int, int, str]:
    entry = FW_HOOKS[name]
    if len(entry) >= 3:
        return int(entry[0]), int(entry[1]), str(entry[2])
    return int(entry[0]), int(entry[1]), "bl"


LOADER_HOOK_SLOTS: tuple[dict[str, object], ...] = tuple(
    (
        lambda idx, sname, resolved: {
            "id": idx,
            "name": sname,
            "call_va": resolved[0],
            "orig_callee": resolved[1],
            "kind": resolved[2],
            "link": (resolved[2] == "bl"),
            "tramp_sym": f"z52_tramp_{sname}",
        }
    )(idx, sname, _resolve_hook_entry(sname))
    for idx, sname in enumerate(_LOADER_SLOT_NAMES)
)


@dataclass(frozen=True)
class WlPatchHeader:
    magic: bytes
    abi_version: int
    loader_id: int
    flags: int
    load_va: int
    entry_va: int
    data_va: int
    code_size: int
    data_size: int
    bss_size: int
    crc32: int
    feature_mask: int
    build_tag: str


def _pad4(buf: bytes) -> bytes:
    rem = len(buf) & 3
    return buf if rem == 0 else (buf + bytes(4 - rem))


def _encode_tag(tag: str) -> bytes:
    raw = (tag or "").encode("ascii", errors="replace")[:11]
    return raw + bytes(12 - len(raw))


def pack_wl_patch(
    code_bytes: bytes,
    *,
    entry_va: int,
    data_bytes: bytes = b"",
    bss_size: int = 0,
    abi_version: int = LOADER_ABI_VERSION,
    loader_id: int = 0,
    flags: int = WL_FLAG_AUTO_ARM,
    load_va: int = WL_LOAD_VA,
    data_va: int = WL_DATA_VA,
    feature_mask: int = 0xFFFFFFFF,
    build_tag: str = "z52-dev",
) -> bytes:
    """Pack code + data + bss_size into a verified 64B-header `WL52` binary."""
    code_padded = _pad4(code_bytes)
    data_padded = _pad4(data_bytes)
    require(len(code_padded) > 0, "WL.PATCH code payload cannot be empty")
    require(len(code_padded) <= WL_CODE_MAX, f"WL.PATCH code ({len(code_padded)}B) exceeds {WL_CODE_MAX}B")
    require(
        len(data_padded) + bss_size <= WL_DATA_SAFE_LIMIT,
        f"WL.PATCH data+bss ({len(data_padded) + bss_size}B) exceeds safe 128 KB limit "
        f"({WL_DATA_SAFE_LIMIT}B; protects 256 KB LUT pool at 0x0A165A0000)",
    )
    require(
        WL_HEADER_STRUCT.size + len(code_padded) + len(data_padded) <= WL_FILE_MAX,
        f"WL.PATCH total file size exceeds {WL_FILE_MAX}B loader read window",
    )
    require(
        load_va <= entry_va < load_va + len(code_padded) and (entry_va & 3) == 0,
        f"Invalid entry_va {entry_va:#x} for load_va {load_va:#x} (size {len(code_padded):#x})",
    )

    crc = binascii.crc32(code_padded + data_padded) & 0xFFFFFFFF
    hdr = WL_HEADER_STRUCT.pack(
        WL_MAGIC,
        abi_version,
        loader_id & 0xFFFFFFFF,
        flags & 0xFFFFFFFF,
        load_va & 0xFFFFFFFF,
        entry_va & 0xFFFFFFFF,
        data_va,
        len(code_padded),
        len(data_padded),
        bss_size,
        crc,
        feature_mask & 0xFFFFFFFF,
        _encode_tag(build_tag),
    )
    return hdr + code_padded + data_padded


def unpack_wl_patch(raw: bytes) -> tuple[WlPatchHeader, bytes, bytes]:
    """Unpack a raw `WL52` binary into (header, code_bytes, data_bytes)."""
    require(len(raw) >= WL_HEADER_STRUCT.size, f"WL.PATCH too short ({len(raw)}B)")
    (
        magic,
        abi_version,
        loader_id,
        flags,
        load_va,
        entry_va,
        data_va,
        code_size,
        data_size,
        bss_size,
        crc32_val,
        feature_mask,
        tag_raw,
    ) = WL_HEADER_STRUCT.unpack_from(raw, 0)
    tag = tag_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    hdr = WlPatchHeader(
        magic=magic,
        abi_version=abi_version,
        loader_id=loader_id,
        flags=flags,
        load_va=load_va,
        entry_va=entry_va,
        data_va=data_va,
        code_size=code_size,
        data_size=data_size,
        bss_size=bss_size,
        crc32=crc32_val,
        feature_mask=feature_mask,
        build_tag=tag,
    )
    code_start = WL_HEADER_STRUCT.size
    code_end = code_start + code_size
    data_end = code_end + data_size
    return hdr, raw[code_start:code_end], raw[code_end:data_end]


def validate_wl_patch(
    raw: bytes,
    *,
    expected_abi: int = LOADER_ABI_VERSION,
    expected_loader_id: int = 0,
) -> WlPatchHeader:
    """Validate `WL52` header, ABI version, loader_id, bounds, and IEEE CRC32."""
    hdr, code_bytes, data_bytes = unpack_wl_patch(raw)
    if hdr.magic != WL_MAGIC:
        raise ValueError(f"Bad WL.PATCH magic: {hdr.magic!r} (expected {WL_MAGIC!r})")
    if hdr.abi_version != expected_abi:
        raise ValueError(
            f"WL.PATCH ABI version mismatch: patch has v{hdr.abi_version}, "
            f"resident loader requires v{expected_abi} (reflash loader)"
        )
    if expected_loader_id != 0 and hdr.loader_id != 0 and hdr.loader_id != expected_loader_id:
        raise ValueError(
            f"WL.PATCH loader_id mismatch: patch={hdr.loader_id:#010x}, "
            f"resident={expected_loader_id:#010x} (reflash loader)"
        )
    if hdr.load_va != WL_LOAD_VA or hdr.data_va != WL_DATA_VA:
        raise ValueError(f"Unexpected WL.PATCH VAs: load={hdr.load_va:#x}, data={hdr.data_va:#x}")
    if hdr.code_size == 0 or hdr.code_size > WL_CODE_MAX or (hdr.code_size & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH code_size: {hdr.code_size}")
    if (hdr.data_size & 3) != 0 or hdr.data_size + hdr.bss_size > WL_DATA_MAX:
        raise ValueError(f"Invalid WL.PATCH data/bss sizes: data={hdr.data_size}, bss={hdr.bss_size}")
    if not (hdr.load_va <= hdr.entry_va < hdr.load_va + hdr.code_size) or (hdr.entry_va & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH entry_va: {hdr.entry_va:#x}")
    expected_total = WL_HEADER_STRUCT.size + hdr.code_size + hdr.data_size
    if expected_total > WL_FILE_MAX:
        raise ValueError(f"WL.PATCH total size ({expected_total}B) exceeds {WL_FILE_MAX}B loader read window")
    if len(raw) != expected_total:
        raise ValueError(f"WL.PATCH size mismatch: file={len(raw)}B, header expects={expected_total}B")
    actual_crc = binascii.crc32(code_bytes + data_bytes) & 0xFFFFFFFF
    if actual_crc != hdr.crc32:
        raise ValueError(f"WL.PATCH CRC32 mismatch: actual={actual_crc:#010x}, header={hdr.crc32:#010x}")
    return hdr


def link_wl_patch_elfs(
    raws: list[bytes],
    *,
    load_va: int = WL_LOAD_VA,
    code_max: int = WL_CODE_MAX,
    data_va: int = WL_DATA_VA,
    data_max: int = WL_DATA_SAFE_LIMIT,
    entry: str = "wl_patch_init",
    external_symbols: dict[str, int] | None = None,
) -> tuple[bytes, bytes, int, dict[str, int]]:
    """Link ET_REL AArch64 objects into split ROX (load_va) + RW- (data_va) segments."""
    require(len(raws) > 0, "No ELF objects provided")
    ext_syms = dict(external_symbols or {})
    parsed = [_parse_elf(r) for r in raws]

    ro_secs: list[tuple[int, int, tuple, str]] = []
    rw_secs: list[tuple[int, int, tuple, str]] = []
    bss_secs: list[tuple[int, int, tuple, str]] = []

    for obj_idx, (sections, strtab, _syms) in enumerate(parsed):
        for sec_idx, s in enumerate(sections):
            sh_type, sh_flags, sh_size = s[1], s[2], s[5]
            if not (sh_flags & 2) or sh_size == 0:  # SHF_ALLOC
                continue
            name = _sec_name(strtab, s)
            if sh_type == 8:  # SHT_NOBITS (.bss)
                bss_secs.append((obj_idx, sec_idx, s, name))
            elif sh_type == 1 and (sh_flags & 1):  # SHF_WRITE PROGBITS (.data)
                rw_secs.append((obj_idx, sec_idx, s, name))
            elif sh_type == 1:
                ro_secs.append((obj_idx, sec_idx, s, name))
            else:
                raise ValueError(f"Unsupported allocatable ELF section {name} (type={sh_type})")

    ro_secs.sort(
        key=lambda item: (
            0 if item[3] == ".text.entry" else (1 if item[3].startswith(".text") else 2),
            item[0],
            item[1],
        )
    )

    code_buf = bytearray()
    data_buf = bytearray()
    placed: dict[tuple[int, int], tuple[str, int]] = {}  # (obj, sec) -> (seg, va)

    for obj_idx, sec_idx, s, _name in ro_secs:
        sh_off, sh_size, sh_align = s[4], s[5], max(16, s[8])
        pad = ((len(code_buf) + sh_align - 1) & -sh_align) - len(code_buf)
        code_buf.extend(bytes(pad))
        placed[(obj_idx, sec_idx)] = ("code", load_va + len(code_buf))
        code_buf.extend(raws[obj_idx][sh_off : sh_off + sh_size])

    for obj_idx, sec_idx, s, _name in rw_secs:
        sh_off, sh_size, sh_align = s[4], s[5], max(16, s[8])
        pad = ((len(data_buf) + sh_align - 1) & -sh_align) - len(data_buf)
        data_buf.extend(bytes(pad))
        placed[(obj_idx, sec_idx)] = ("data", data_va + len(data_buf))
        data_buf.extend(raws[obj_idx][sh_off : sh_off + sh_size])

    bss_cursor = len(data_buf)
    for obj_idx, sec_idx, s, _name in bss_secs:
        sh_size, sh_align = s[5], max(16, s[8])
        bss_cursor = (bss_cursor + sh_align - 1) & -sh_align
        placed[(obj_idx, sec_idx)] = ("bss", data_va + bss_cursor)
        bss_cursor += sh_size

    bss_size = bss_cursor - len(data_buf)
    require(len(code_buf) <= code_max, f"WL.PATCH code ({len(code_buf)}B) exceeds {code_max}B")
    require(len(data_buf) + bss_size <= data_max, f"WL.PATCH data+bss ({len(data_buf)+bss_size}B) exceeds {data_max}B")

    global_defs: dict[str, tuple[int, int]] = {}
    exported: dict[str, int] = {}
    for obj_idx, (_sections, _strtab, syms) in enumerate(parsed):
        for sym in syms:
            if (obj_idx, sym["section"]) in placed and sym["name"] and not sym["name"].startswith("$"):
                va = placed[(obj_idx, sym["section"])][1] + sym["val"]
                if sym["bind"] == 1:
                    if sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                        raise ValueError(f"Duplicate global symbol: {sym['name']}")
                    global_defs[sym["name"]] = (va, 1)
                    exported[sym["name"]] = va
                elif sym["bind"] == 2:
                    if sym["name"] not in global_defs:
                        global_defs[sym["name"]] = (va, 2)
                        exported[sym["name"]] = va
                else:
                    exported.setdefault(sym["name"], va)

    for obj_idx, (sections, _strtab, syms) in enumerate(parsed):
        raw = raws[obj_idx]
        for s in sections:
            if s[1] != 4 or s[5] == 0:  # SHT_RELA
                continue
            target_sec = s[7]
            if (obj_idx, target_sec) not in placed:
                continue
            seg_kind, sec_va = placed[(obj_idx, target_sec)]
            require(seg_kind in ("code", "data"), "Cannot apply relocation to .bss")
            out = code_buf if seg_kind == "code" else data_buf
            seg_base = load_va if seg_kind == "code" else data_va

            for at in range(s[4], s[4] + s[5], s[9]):
                r_off, r_info, r_addend = struct.unpack_from("<QQq", raw, at)
                r_type, r_sym = r_info & 0xFFFFFFFF, r_info >> 32
                sym = syms[r_sym]
                if sym["bind"] == 2 and sym["name"] in global_defs and global_defs[sym["name"]][1] == 1:
                    sym_va = global_defs[sym["name"]][0]
                elif (obj_idx, sym["section"]) in placed:
                    sym_va = placed[(obj_idx, sym["section"])][1] + sym["val"]
                elif sym["section"] == 0 and sym["name"] in global_defs:
                    sym_va = global_defs[sym["name"]][0]
                elif sym["section"] == 0 and sym["name"] in ext_syms:
                    sym_va = ext_syms[sym["name"]]
                elif sym["section"] == 0 and sym["name"].startswith("original_"):
                    sym_va = int(sym["name"].removeprefix("original_"), 16)
                else:
                    raise ValueError(f"Unresolved external symbol in WL.PATCH: {sym['name']}")

                p = sec_va + r_off
                target_val = sym_va + r_addend
                buf_off = p - seg_base

                if r_type == R_AARCH64_ABS64:
                    struct.pack_into("<Q", out, buf_off, target_val & 0xFFFFFFFFFFFFFFFF)
                    continue
                if r_type in (R_AARCH64_ABS32, R_AARCH64_PREL32):
                    val = (target_val - p) if r_type == R_AARCH64_PREL32 else target_val
                    struct.pack_into("<I", out, buf_off, val & 0xFFFFFFFF)
                    continue

                word = struct.unpack_from("<I", out, buf_off)[0]
                if r_type in (R_AARCH64_JUMP26, R_AARCH64_CALL26):
                    d = target_val - p
                    require(d % 4 == 0 and -(1 << 27) <= d < (1 << 27), f"Branch out of range at {p:#x}")
                    word = (word & 0xFC000000) | ((d // 4) & 0x3FFFFFF)
                elif r_type in (R_AARCH64_ADR_PREL_LO21, R_AARCH64_ADR_PREL_PG_HI21):
                    d = (target_val - p) if r_type == R_AARCH64_ADR_PREL_LO21 else (((target_val & ~4095) - (p & ~4095)) >> 12)
                    require(-(1 << 20) <= d < (1 << 20), f"ADR/ADRP out of range at {p:#x} (use -mcmodel=large for .data)")
                    word = (word & ~0x60FFFFE0) | ((d & 3) << 29) | (((d >> 2) & 0x7FFFF) << 5)
                elif r_type == R_AARCH64_ADD_ABS_LO12_NC:
                    word = (word & ~0x3FFC00) | ((target_val & 0xFFF) << 10)
                elif r_type in (
                    R_AARCH64_LDST8_ABS_LO12_NC,
                    R_AARCH64_LDST16_ABS_LO12_NC,
                    R_AARCH64_LDST32_ABS_LO12_NC,
                    R_AARCH64_LDST64_ABS_LO12_NC,
                    R_AARCH64_LDST128_ABS_LO12_NC,
                ):
                    shift = {
                        R_AARCH64_LDST8_ABS_LO12_NC: 0,
                        R_AARCH64_LDST16_ABS_LO12_NC: 1,
                        R_AARCH64_LDST32_ABS_LO12_NC: 2,
                        R_AARCH64_LDST64_ABS_LO12_NC: 3,
                        R_AARCH64_LDST128_ABS_LO12_NC: 4,
                    }[r_type]
                    require(target_val % (1 << shift) == 0, f"Unaligned LDST relocation at {p:#x}")
                    word = (word & ~0x3FFC00) | (((target_val & 0xFFF) >> shift) << 10)
                elif r_type == R_AARCH64_CONDBR19:
                    d = target_val - p
                    require(d % 4 == 0 and -(1 << 20) <= d < (1 << 20), f"CONDBR19 out of range at {p:#x}")
                    word = (word & ~(0x7FFFF << 5)) | (((d // 4) & 0x7FFFF) << 5)
                elif r_type == R_AARCH64_TSTBR14:
                    d = target_val - p
                    require(d % 4 == 0 and -(1 << 15) <= d < (1 << 15), f"TSTBR14 out of range at {p:#x}")
                    word = (word & ~(0x3FFF << 5)) | (((d // 4) & 0x3FFF) << 5)
                elif r_type in (
                    R_AARCH64_MOVW_UABS_G0,
                    R_AARCH64_MOVW_UABS_G0_NC,
                    R_AARCH64_MOVW_UABS_G1,
                    R_AARCH64_MOVW_UABS_G1_NC,
                    R_AARCH64_MOVW_UABS_G2,
                    R_AARCH64_MOVW_UABS_G2_NC,
                    R_AARCH64_MOVW_UABS_G3,
                ):
                    shift = {
                        R_AARCH64_MOVW_UABS_G0: 0,
                        R_AARCH64_MOVW_UABS_G0_NC: 0,
                        R_AARCH64_MOVW_UABS_G1: 16,
                        R_AARCH64_MOVW_UABS_G1_NC: 16,
                        R_AARCH64_MOVW_UABS_G2: 32,
                        R_AARCH64_MOVW_UABS_G2_NC: 32,
                        R_AARCH64_MOVW_UABS_G3: 48,
                    }[r_type]
                    imm16 = (target_val >> shift) & 0xFFFF
                    word = (word & ~(0xFFFF << 5)) | (imm16 << 5)
                else:
                    raise ValueError(f"Unsupported AArch64 relocation type in WL.PATCH: {r_type}")
                struct.pack_into("<I", out, buf_off, word)

    require(entry in exported, f"WL.PATCH entry symbol not found: {entry}")
    return bytes(code_buf), bytes(data_buf), bss_size, exported


def build_wl_patch(
    c_sources: list[Path],
    *,
    include_dirs: list[Path] | None = None,
    external_symbols: dict[str, int] | None = None,
    entry: str = "wl_patch_init",
    loader_id: int = 0,
    feature_mask: int = 0xFFFFFFFF,
    build_tag: str = "z52-dev",
    flags: int = WL_FLAG_AUTO_ARM,
    out_path: Path | None = None,
    compiler: str = "clang",
    extra_flags: list[str] | None = None,
) -> tuple[bytes, WlPatchHeader, dict[str, int]]:
    """Compile C feature sources and emit a ready-to-copy `Z52/WL.PATCH` binary."""
    require(len(c_sources) > 0, "No C sources supplied to build_wl_patch")
    with tempfile.TemporaryDirectory() as td:
        raws: list[bytes] = []
        for idx, sp in enumerate(c_sources):
            obj = Path(td) / f"{idx}_{sp.stem}.o"
            cmd = [
                compiler,
                "--target=aarch64-none-elf",
                "-O2",
                "-mcmodel=large",
                "-ffreestanding",
                "-fno-pic",
                "-fno-asynchronous-unwind-tables",
                "-fno-unwind-tables",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-c",
                str(sp),
                "-o",
                str(obj),
            ]
            for inc in include_dirs or []:
                cmd.extend(["-I", str(inc)])
            if extra_flags:
                cmd.extend(extra_flags)
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Clang compile failed for {sp}:\n{res.stderr}")
            raws.append(obj.read_bytes())

        code_bytes, data_bytes, bss_size, syms = link_wl_patch_elfs(
            raws,
            entry=entry,
            external_symbols=external_symbols,
        )
        patch_bytes = pack_wl_patch(
            code_bytes,
            entry_va=syms[entry],
            data_bytes=data_bytes,
            bss_size=bss_size,
            loader_id=loader_id,
            flags=flags,
            feature_mask=feature_mask,
            build_tag=build_tag,
        )
        hdr = validate_wl_patch(patch_bytes, expected_loader_id=loader_id)
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(patch_bytes)
        return patch_bytes, hdr, syms


# ---------------------------------------------------------------------------
# Resident Loader Manifest & Reflash Detection
# ---------------------------------------------------------------------------

def compute_loader_abi_hash(
    loader_bytes: bytes,
    *,
    abi_version: int = LOADER_ABI_VERSION,
    hook_slots: tuple[dict[str, object], ...] = LOADER_HOOK_SLOTS,
) -> tuple[str, int]:
    """Return (sha256_hex, crc32_loader_id) for the resident loader ABI + binary."""
    meta = json.dumps(
        {"abi_version": abi_version, "hook_slots": list(hook_slots)},
        sort_keys=True,
    ).encode("utf-8")
    h = hashlib.sha256()
    h.update(meta)
    h.update(loader_bytes)
    sha_hex = h.hexdigest()
    loader_id = binascii.crc32(meta + loader_bytes) & 0xFFFFFFFF
    return sha_hex, loader_id


def write_loader_manifest(
    manifest_path: Path,
    *,
    loader_hash: str,
    loader_id: int,
    abi_version: int = LOADER_ABI_VERSION,
    hook_slots: tuple[dict[str, object], ...] = LOADER_HOOK_SLOTS,
) -> dict[str, object]:
    """Persist resident loader ABI metadata so future builds know if reflash is needed."""
    doc: dict[str, object] = {
        "abi_version": abi_version,
        "loader_hash": loader_hash,
        "loader_id": f"{loader_id:#010x}",
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "hook_slots": [str(s["name"]) for s in hook_slots],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def check_loader_reflash_needed(
    loader_manifest_path: Path | str,
    current_loader_hash: str,
    *,
    current_abi_version: int = LOADER_ABI_VERSION,
    required_slots: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Compare current loader ABI/hash against the camera's flashed loader manifest.

    Returns (reflash_needed, banner_text) with an unmistakable user-facing message.
    """
    path = Path(loader_manifest_path)
    if not path.exists():
        banner = (
            "========================================================================\n"
            "[ACTION REQUIRED] No flashed loader manifest found.\n"
            "  1) Flash eg2270_loader.bi (Z5_2_0120_loader.bin) ONCE.\n"
            "  2) Copy SD/Z52/WL.PATCH to your SD card.\n"
            "========================================================================"
        )
        return True, banner

    doc = json.loads(path.read_text(encoding="utf-8"))
    prev_abi = int(doc.get("abi_version", -1))
    prev_hash = str(doc.get("loader_hash", ""))
    prev_slots = set(doc.get("hook_slots", []))

    reasons: list[str] = []
    if prev_abi != current_abi_version:
        reasons.append(f"ABI version changed (v{prev_abi} -> v{current_abi_version})")
    if prev_hash != current_loader_hash:
        reasons.append(f"loader hash changed ({prev_hash[:12]} -> {current_loader_hash[:12]})")
    if required_slots:
        missing = [s for s in required_slots if s not in prev_slots]
        if missing:
            reasons.append(f"missing trampoline slot(s): {', '.join(missing)}")

    if reasons:
        reason_str = "; ".join(reasons)
        banner = (
            "========================================================================\n"
            f"[ACTION REQUIRED] Resident loader CHANGED: {reason_str}\n"
            "  1) REFLASH eg2270_loader.bi (Z5_2_0120_loader.bin) on your camera.\n"
            "  2) Copy the new SD/Z52/WL.PATCH to your SD card.\n"
            "========================================================================"
        )
        return True, banner

    banner = (
        "========================================================================\n"
        f"[OK] Resident loader UNCHANGED (ABI v{current_abi_version}, hash {current_loader_hash[:12]}).\n"
        "  -> ONLY copy SD/Z52/WL.PATCH to your SD card. NO firmware reflash needed!\n"
        "========================================================================"
    )
    return False, banner


# ---------------------------------------------------------------------------
# Generic Runtime .data Patch Recorder (for zero-coupling WL.PATCH init)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SymRef:
    """Symbolic reference to a C symbol inside WL.PATCH resolved at link time."""

    name: str


class SymbolicSymMap(dict):
    """Mapping passed as ctx.symbols during WL.PATCH recording; returns SymRef(name)."""

    def __getitem__(self, key: str) -> SymRef:
        require(key.isidentifier(), f"Invalid C symbol name in WL.PATCH hook: {key!r}")
        return SymRef(key)


class RuntimeDataPatcher:
    """Drop-in PatchBuilder proxy that verifies & records writable .data writes for wl_patch_init().

    Allows `apply_menu_hooks()` and every `Feature.apply_hooks(ctx)` to work identically
    for both static flash builds and dynamic `SD:/Z52/WL.PATCH` builds without any
    feature-specific logic in `patch.py`.
    """

    def __init__(self, img: Image) -> None:
        self.img = img
        self.ops: list[tuple[int, int, int | SymRef, str]] = []  # (va, width_bits, val, purpose)

    def _check_data_va(self, va: int, nbytes: int, purpose: str) -> None:
        data_end = DATA_VA + DATA_BYTES
        require(
            DATA_VA <= va and va + nbytes <= data_end,
            f"WL.PATCH runtime patch '{purpose}' at {va:#x} is outside writable .data "
            f"({DATA_VA:#x}..{data_end:#x}); .text patches must use LOADER_HOOK_SLOTS",
        )

    def put_u64(
        self, va: int, val: int | SymRef, purpose: str, *, expected: int | None = None
    ) -> None:
        self._check_data_va(va, 8, purpose)
        if expected is not None:
            actual = struct.unpack("<Q", self.img.read(va, 8))[0]
            require(
                actual == expected,
                f"WL.PATCH .data expected mismatch at {va:#x} ({purpose}): "
                f"got {actual:#x}, expected {expected:#x}",
            )
        self.ops.append((va, 64, val, purpose))

    def put_u32(
        self, va: int, val: int | SymRef, purpose: str, *, expected: int | None = None
    ) -> None:
        self._check_data_va(va, 4, purpose)
        if expected is not None:
            actual = struct.unpack("<I", self.img.read(va, 4))[0]
            require(
                actual == expected,
                f"WL.PATCH .data expected mismatch at {va:#x} ({purpose}): "
                f"got {actual:#x}, expected {expected:#x}",
            )
        self.ops.append((va, 32, val, purpose))

    def put_u16(
        self, va: int, val: int, purpose: str, *, expected: int | None = None
    ) -> None:
        self._check_data_va(va, 2, purpose)
        if expected is not None:
            actual = struct.unpack("<H", self.img.read(va, 2))[0]
            require(
                actual == expected,
                f"WL.PATCH .data expected mismatch at {va:#x} ({purpose}): "
                f"got {actual:#x}, expected {expected:#x}",
            )
        self.ops.append((va, 16, val, purpose))

    def referenced_symbols(self) -> list[str]:
        seen: list[str] = []
        for _va, _bits, val, _purpose in self.ops:
            if isinstance(val, SymRef) and val.name not in seen:
                seen.append(val.name)
        return seen

    def emit_c_decls(self) -> list[str]:
        return [f"extern const char {sym}[];" for sym in self.referenced_symbols()]

    def emit_c_apply_stmts(self) -> list[str]:
        if not self.ops:
            return []
        lines: list[str] = ["    /* Verified runtime .data hooks (menus, native sub-pages, NCTG) */"]
        for va, bits, val, purpose in self.ops:
            ctype = f"uint{bits}_t"
            if isinstance(val, SymRef):
                rhs = f"({ctype})(uintptr_t)(&{val.name})"
            else:
                suffix = "ULL" if bits == 64 else "u"
                rhs = f"{val:#x}{suffix}"
            clean_comment = purpose.replace("*/", "* /")
            lines.append(f"    *(volatile {ctype} *)(uintptr_t){va:#x}ULL = {rhs}; /* {clean_comment} */")
        lines.append('    __asm__ volatile("dmb ishst" ::: "memory");')
        return lines

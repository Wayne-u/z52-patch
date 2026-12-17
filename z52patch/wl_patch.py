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
import os
import struct
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from firmware.z52_c120.symbols import (
    CAVE_CODE_START,
    FW_DATA,
    FW_FUNCS,
    FW_HOOKS,
    LOADER_BOUNDARY_VA,
    LOADER_RAM_VA,
    PACKAGE_JSON,
    STATE_RAM_VA,
)

from .image import DATA_BYTES, DATA_VA, MAIN_BYTES, Image, branch, movk, movz, require, va_to_offset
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
LOADER_TARGET = "z52_c120"
WL_MAGIC = b"WL52"
WL_MAGIC_U32 = 0x32354C57
LOADER_ABI_VERSION = 1
LOADER_MAX_SLOTS = 64
LOADER_MAX_SUBS = 3

_PACKAGE_LAYOUT = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["main_layout"]
ROM_TEXT_VA = int(_PACKAGE_LAYOUT["text_va"], 16)
ROM_TEXT_END_VA = ROM_TEXT_VA + int(_PACKAGE_LAYOUT["text_bytes"], 16)

# Core resident loader symbols expected in every valid loader manifest
REQUIRED_LOADER_SYMBOLS: tuple[str, ...] = (
    "z52_feature_enabled",
    "z52_fs_dcache_clean",
    "z52_fs_dcache_inv",
    "z52_fs_exists",
    "z52_fs_is_mounted",
    "z52_fs_mkdir",
    "z52_fs_read_file",
    "z52_fs_stat_size",
    "z52_fs_write_file",
    "z52_fwver_entry",
    "z52_gate_arm_from_menu",
    "z52_gate_boot_trampoline",
    "z52_gate_early_reset_trampoline",
    "z52_gate_periodic_trampoline",
    "z52_gate_poll",
    "z52_is_armed",
    "z52_loader_dispatch_hook",
    "z52_loader_id_const",
    "z52_loader_register_hook",
    "z52_loader_register_tick",
    "z52_loader_tick",
    "z52_loader_try_load",
    "z52_modules_tick",
    "z52_osd_acquire",
    "z52_osd_clear_rect",
    "z52_osd_draw_text_2x",
    "z52_osd_fill_box",
    "z52_persist_decode_word",
    "z52_persist_get_field",
    "z52_persist_read_raw",
    "z52_persist_set_field",
)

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
    code_max: int = WL_CODE_MAX,
    data_max: int = WL_DATA_SAFE_LIMIT,
    feature_mask: int = 0xFFFFFFFF,
    build_tag: str = "z52-dev",
) -> bytes:
    """Pack code + data + bss_size into a verified 64B-header `WL52` binary."""
    code_padded = _pad4(code_bytes)
    data_padded = _pad4(data_bytes)
    eff_code_max = min(code_max, WL_CODE_MAX)
    eff_data_max = min(data_max, WL_DATA_SAFE_LIMIT)
    eff_file_max = min(WL_FILE_MAX, eff_code_max)
    require(len(code_padded) > 0, "WL.PATCH code payload cannot be empty")
    require(len(code_padded) <= eff_code_max, f"WL.PATCH code ({len(code_padded)}B) exceeds {eff_code_max}B")
    require(
        len(data_padded) + bss_size <= eff_data_max,
        f"WL.PATCH data+bss ({len(data_padded) + bss_size}B) exceeds safe 128 KB limit "
        f"({eff_data_max}B; protects 256 KB LUT pool at 0x0A165A0000)",
    )
    require(
        WL_HEADER_STRUCT.size + len(code_padded) + len(data_padded) <= eff_file_max,
        f"WL.PATCH total file size exceeds {eff_file_max}B loader read window",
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
    require_nonzero_loader_id: bool = False,
    expected_load_va: int = WL_LOAD_VA,
    expected_data_va: int = WL_DATA_VA,
    max_code_size: int = WL_CODE_MAX,
    max_data_size: int = WL_DATA_MAX,
    max_file_size: int = WL_FILE_MAX,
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
    if require_nonzero_loader_id and hdr.loader_id == 0:
        raise ValueError("WL.PATCH loader_id must be non-zero for paired builds")
    if expected_loader_id != 0 and (require_nonzero_loader_id or hdr.loader_id != 0) and hdr.loader_id != expected_loader_id:
        raise ValueError(
            f"WL.PATCH loader_id mismatch: patch={hdr.loader_id:#010x}, "
            f"resident={expected_loader_id:#010x} (reflash loader)"
        )
    if hdr.load_va != expected_load_va or hdr.data_va != expected_data_va:
        raise ValueError(
            f"Unexpected WL.PATCH VAs: load={hdr.load_va:#x} (expected {expected_load_va:#x}), "
            f"data={hdr.data_va:#x} (expected {expected_data_va:#x})"
        )
    if hdr.code_size == 0 or hdr.code_size > max_code_size or (hdr.code_size & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH code_size: {hdr.code_size} (max {max_code_size})")
    if (hdr.data_size & 3) != 0 or hdr.data_size + hdr.bss_size > max_data_size:
        raise ValueError(
            f"Invalid WL.PATCH data/bss sizes: data={hdr.data_size}, bss={hdr.bss_size} (max {max_data_size})"
        )
    if not (hdr.load_va <= hdr.entry_va < hdr.load_va + hdr.code_size) or (hdr.entry_va & 3) != 0:
        raise ValueError(f"Invalid WL.PATCH entry_va: {hdr.entry_va:#x}")
    expected_total = WL_HEADER_STRUCT.size + hdr.code_size + hdr.data_size
    if expected_total > max_file_size:
        raise ValueError(f"WL.PATCH total size ({expected_total}B) exceeds {max_file_size}B loader read window")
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


def atomic_write_bytes(dst: Path, data: bytes) -> None:
    """Atomically write bytes to dst via a same-directory temp file + fsync + os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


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
    load_va: int = WL_LOAD_VA,
    code_max: int = WL_CODE_MAX,
    data_va: int = WL_DATA_VA,
    data_max: int = WL_DATA_SAFE_LIMIT,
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

        eff_code_max = min(code_max, WL_CODE_MAX)
        eff_data_max = min(data_max, WL_DATA_SAFE_LIMIT)
        code_bytes, data_bytes, bss_size, syms = link_wl_patch_elfs(
            raws,
            load_va=load_va,
            code_max=eff_code_max,
            data_va=data_va,
            data_max=eff_data_max,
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
            load_va=load_va,
            data_va=data_va,
            code_max=eff_code_max,
            data_max=eff_data_max,
            feature_mask=feature_mask,
            build_tag=build_tag,
        )
        hdr = validate_wl_patch(
            patch_bytes,
            expected_loader_id=loader_id,
            expected_load_va=load_va,
            expected_data_va=data_va,
            max_code_size=eff_code_max,
            max_data_size=eff_data_max,
            max_file_size=min(WL_FILE_MAX, eff_code_max),
        )
        if out_path is not None:
            atomic_write_bytes(out_path, patch_bytes)
        return patch_bytes, hdr, syms


# ---------------------------------------------------------------------------
# Resident Loader Manifest, Pairing Verification & Reflash Detection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ValidatedLoaderManifest:
    manifest_path: Path
    schema_version: int
    target: str
    abi_version: int
    loader_id: int
    loader_hash: str
    load_va: int
    code_max: int
    data_va: int
    data_max: int
    state_ram_va: int
    loader_ram_va: int
    hook_slots: tuple[str, ...]
    symbols: dict[str, int]
    baseline_source: str
    verified_loader_main: bool
    loader_main_sha256: str | None = None


def _parse_uint(raw: object, field_name: str) -> int:
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Invalid {field_name}: expected integer or hex string, got {raw!r}")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError(f"Invalid {field_name}: empty string")
        try:
            val = int(s, 0)
        except ValueError as exc:
            raise ValueError(f"Invalid {field_name}: cannot parse {raw!r} as integer") from exc
    else:
        raise ValueError(f"Invalid {field_name}: expected integer or hex string, got {type(raw).__name__}")
    if val < 0:
        raise ValueError(f"Invalid {field_name}: negative value {val}")
    return val


def _is_sha256_hex(raw: object) -> bool:
    if not isinstance(raw, str) or len(raw) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in raw)


def _extract_manifest_slots(raw_slots: object) -> tuple[list[str], list[dict[str, object]] | None]:
    """Parse v1 (`list[str]`) or v2 (`list[dict]`) `hook_slots` cleanly."""
    if not isinstance(raw_slots, list) or len(raw_slots) == 0:
        raise ValueError("Loader manifest 'hook_slots' must be a non-empty list")

    first = raw_slots[0]
    if isinstance(first, str):
        names: list[str] = []
        for idx, item in enumerate(raw_slots):
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"Loader manifest hook_slots[{idx}] must be a non-empty string")
            names.append(item)
        return names, None

    if isinstance(first, dict):
        names = []
        structured: list[dict[str, object]] = []
        for idx, item in enumerate(raw_slots):
            if not isinstance(item, dict):
                raise ValueError(f"Loader manifest hook_slots[{idx}] must be an object (mixed slot types forbidden)")
            sname = item.get("name")
            if not isinstance(sname, str) or not sname.strip():
                raise ValueError(f"Loader manifest hook_slots[{idx}] missing valid 'name'")
            names.append(sname)
            structured.append(item)
        return names, structured

    raise ValueError(f"Loader manifest hook_slots[0] has unsupported type: {type(first).__name__}")


def _validate_slot_list(
    raw_slots: object,
    *,
    expected_slots: tuple[dict[str, object], ...] = LOADER_HOOK_SLOTS,
    declared_slot_count: object = None,
    required_slots: Iterable[str] | None = None,
) -> tuple[tuple[str, ...], list[dict[str, object]] | None]:
    """Strictly validate ordered hook_slots against expected_slots (catches count, dupes, unknown, reorder)."""
    got_names, structured = _extract_manifest_slots(raw_slots)
    expected_names = [str(s["name"]) for s in expected_slots]
    expected_set = set(expected_names)

    if declared_slot_count is not None:
        if isinstance(declared_slot_count, bool) or not isinstance(declared_slot_count, int):
            raise ValueError(f"Loader manifest 'slot_count' must be an integer, got {declared_slot_count!r}")
        if declared_slot_count <= 0 or declared_slot_count > LOADER_MAX_SLOTS:
            raise ValueError(f"Loader manifest 'slot_count' out of range: {declared_slot_count}")
        if declared_slot_count != len(got_names):
            raise ValueError(
                f"Loader manifest slot_count ({declared_slot_count}) does not match "
                f"len(hook_slots) ({len(got_names)})"
            )
        if declared_slot_count != len(expected_names):
            raise ValueError(
                f"Loader manifest slot_count mismatch: manifest declares {declared_slot_count} slots, "
                f"expected {len(expected_names)}"
            )

    seen: set[str] = set()
    dups: list[str] = []
    for sname in got_names:
        if sname in seen and sname not in dups:
            dups.append(sname)
        seen.add(sname)
    if dups:
        raise ValueError(f"Loader manifest has duplicate hook slot(s): {', '.join(dups)}")

    unknown = [sname for sname in got_names if sname not in expected_set]
    if unknown:
        raise ValueError(f"Loader manifest has unknown hook slot(s): {', '.join(unknown[:8])}")

    if len(got_names) != len(expected_names):
        missing = [sname for sname in expected_names if sname not in seen]
        suffix = f" (missing: {', '.join(missing[:8])}{', ...' if len(missing) > 8 else ''})" if missing else ""
        raise ValueError(
            f"Loader manifest hook_slots count mismatch: manifest has {len(got_names)} slots, "
            f"expected {len(expected_names)}{suffix}"
        )

    if got_names != expected_names:
        for idx, (got_n, exp_n) in enumerate(zip(got_names, expected_names)):
            if got_n != exp_n:
                raise ValueError(
                    f"Loader manifest hook_slots order mismatch at slot #{idx}: "
                    f"manifest has '{got_n}', expected '{exp_n}'"
                )

    if structured is not None:
        for idx, (entry, exp) in enumerate(zip(structured, expected_slots)):
            if "id" in entry:
                eid = entry["id"]
                if isinstance(eid, bool) or not isinstance(eid, int) or eid != int(exp["id"]):
                    raise ValueError(
                        f"Loader manifest hook_slots[{idx}] ('{exp['name']}') id mismatch: "
                        f"got {eid!r}, expected {exp['id']}"
                    )
            if "call_va" in entry:
                cva = _parse_uint(entry["call_va"], f"hook_slots[{idx}].call_va")
                if cva != int(exp["call_va"]):
                    raise ValueError(
                        f"Loader manifest hook_slots[{idx}] ('{exp['name']}') call_va mismatch: "
                        f"got {cva:#x}, expected {int(exp['call_va']):#x}"
                    )
            if "orig_callee" in entry:
                oc = _parse_uint(entry["orig_callee"], f"hook_slots[{idx}].orig_callee")
                if oc != int(exp["orig_callee"]):
                    raise ValueError(
                        f"Loader manifest hook_slots[{idx}] ('{exp['name']}') orig_callee mismatch: "
                        f"got {oc:#x}, expected {int(exp['orig_callee']):#x}"
                    )
            if "kind" in entry and entry["kind"] != exp["kind"]:
                raise ValueError(
                    f"Loader manifest hook_slots[{idx}] ('{exp['name']}') kind mismatch: "
                    f"got {entry['kind']!r}, expected {exp['kind']!r}"
                )
            if "sites" in entry:
                sites = entry["sites"]
                if not isinstance(sites, list) or len(sites) == 0:
                    raise ValueError(f"Loader manifest hook_slots[{idx}] ('{exp['name']}') has invalid 'sites'")
                for sidx, site in enumerate(sites):
                    if not isinstance(site, dict):
                        raise ValueError(f"Loader manifest hook_slots[{idx}].sites[{sidx}] must be an object")
                    if "call_va" in site:
                        _parse_uint(site["call_va"], f"hook_slots[{idx}].sites[{sidx}].call_va")
                    if "orig_callee" in site:
                        _parse_uint(site["orig_callee"], f"hook_slots[{idx}].sites[{sidx}].orig_callee")

    if required_slots is not None:
        missing_req = [s for s in required_slots if s not in seen]
        if missing_req:
            raise ValueError(f"Loader manifest missing required hook slot(s): {', '.join(missing_req)}")

    return tuple(got_names), structured


def _verify_companion_loader_artifacts(
    manifest_path: Path,
    *,
    abi_version: int,
    loader_id: int,
    loader_hash: str,
    load_va: int,
    hook_slots: tuple[str, ...],
    symbols: dict[str, int],
    expected_slots: tuple[dict[str, object], ...],
    loader_main_path: Path | str | None = None,
) -> tuple[str, bool, str | None]:
    """Cross-verify manifest against sibling eg2270_loader.bi & manifest.json when present."""
    if loader_main_path is not None:
        main_path = Path(loader_main_path)
        if not main_path.is_file():
            raise ValueError(f"Specified loader MAIN binary not found: {main_path}")
    else:
        candidate = manifest_path.parent / "eg2270_loader.bi"
        main_path = candidate if candidate.is_file() else None

    build_manifest_path = (main_path.parent if main_path is not None else manifest_path.parent) / "manifest.json"
    build_doc: dict[str, object] | None = None
    if build_manifest_path.is_file():
        try:
            raw_bdoc = json.loads(build_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Companion loader build manifest is unreadable: {build_manifest_path}: {exc}") from exc
        if isinstance(raw_bdoc, dict) and raw_bdoc.get("mode") == "loader":
            build_doc = raw_bdoc

    if build_doc is not None:
        if build_doc.get("abi_version") != abi_version:
            raise ValueError(
                f"Companion manifest.json abi_version ({build_doc.get('abi_version')!r}) "
                f"disagrees with loader_manifest.json ({abi_version})"
            )
        b_lid = _parse_uint(build_doc.get("loader_id"), "manifest.json loader_id")
        if b_lid != loader_id:
            raise ValueError(
                f"Companion manifest.json loader_id ({b_lid:#010x}) disagrees with "
                f"loader_manifest.json ({loader_id:#010x})"
            )
        if build_doc.get("loader_hash") != loader_hash:
            raise ValueError("Companion manifest.json loader_hash disagrees with loader_manifest.json")
        if isinstance(build_doc.get("hook_slots"), list):
            b_names, _ = _extract_manifest_slots(build_doc["hook_slots"])
            if tuple(b_names) != hook_slots:
                raise ValueError("Companion manifest.json hook_slots disagrees with loader_manifest.json")
        if isinstance(build_doc.get("loader_symbols"), dict):
            for k, v in build_doc["loader_symbols"].items():
                b_va = _parse_uint(v, f"manifest.json symbol '{k}'")
                if k not in symbols or symbols[k] != b_va:
                    raise ValueError(
                        f"Companion manifest.json symbol '{k}' ({b_va:#x}) disagrees with loader_manifest.json"
                    )

    if main_path is None:
        src = "manifest+build_manifest" if build_doc is not None else "manifest_only"
        return src, False, None

    raw_main = main_path.read_bytes()
    if len(raw_main) != MAIN_BYTES:
        raise ValueError(f"Companion loader MAIN size mismatch: got {len(raw_main)}B, expected {MAIN_BYTES}B")
    main_sha = hashlib.sha256(raw_main).hexdigest()

    id_va = symbols["z52_loader_id_const"]
    actual_id = struct.unpack_from("<I", raw_main, va_to_offset(id_va))[0]
    if actual_id != loader_id:
        raise ValueError(
            f"Companion loader MAIN z52_loader_id_const at {id_va:#x} is {actual_id:#010x}, "
            f"expected {loader_id:#010x}"
        )

    bnd_off = va_to_offset(LOADER_BOUNDARY_VA)
    expected_bnd = movz(8, load_va & 0xFFFF) + movk(8, (load_va >> 16) & 0xFFFF, 16)
    if raw_main[bnd_off : bnd_off + 8] != expected_bnd:
        raise ValueError(
            f"Companion loader MAIN boundary at {LOADER_BOUNDARY_VA:#x} does not match load_va {load_va:#x}"
        )

    for hook_key, sym_name in (
        ("early_boot_remap", "z52_gate_early_reset_trampoline"),
        ("periodic_tick", "z52_gate_periodic_trampoline"),
        ("boot_batt_temp", "z52_gate_boot_trampoline"),
    ):
        h_va = int(FW_HOOKS[hook_key][0])
        h_off = va_to_offset(h_va)
        exp_insn = branch(h_va, symbols[sym_name], link=True)
        if raw_main[h_off : h_off + 4] != exp_insn:
            raise ValueError(
                f"Companion loader MAIN core hook '{hook_key}' at {h_va:#x} does not branch to "
                f"{sym_name} ({symbols[sym_name]:#x})"
            )

    fwver_off = va_to_offset(FW_DATA.FWVER_ENTRY_PTR_VA)
    actual_fwver = struct.unpack_from("<Q", raw_main, fwver_off)[0]
    if actual_fwver != symbols["z52_fwver_entry"]:
        raise ValueError(
            f"Companion loader MAIN FWVER_ENTRY_PTR_VA is {actual_fwver:#x}, "
            f"expected z52_fwver_entry ({symbols['z52_fwver_entry']:#x})"
        )

    for slot in expected_slots:
        cva = int(slot["call_va"])
        tsym = str(slot["tramp_sym"])
        exp_insn = branch(cva, symbols[tsym], link=bool(slot["link"]))
        c_off = va_to_offset(cva)
        if raw_main[c_off : c_off + 4] != exp_insn:
            raise ValueError(
                f"Companion loader MAIN slot '{slot['name']}' at {cva:#x} does not branch to "
                f"{tsym} ({symbols[tsym]:#x})"
            )

    if build_doc is not None:
        if build_doc.get("eg_sha256") != main_sha:
            raise ValueError(
                f"Companion loader MAIN SHA-256 ({main_sha[:12]}) does not match manifest.json "
                f"({str(build_doc.get('eg_sha256', ''))[:12]})"
            )
        cave_used = build_doc.get("cave_used_bytes")
        if isinstance(cave_used, int) and not isinstance(cave_used, bool):
            max_cave = load_va - CAVE_CODE_START
            if cave_used <= 0 or cave_used > max_cave:
                raise ValueError(f"Companion manifest.json cave_used_bytes out of range: {cave_used}")
            cave_off = va_to_offset(CAVE_CODE_START)
            blob_pre = bytearray(raw_main[cave_off : cave_off + cave_used])
            rel_id_off = id_va - CAVE_CODE_START
            if rel_id_off < 0 or rel_id_off + 4 > len(blob_pre):
                raise ValueError(f"z52_loader_id_const ({id_va:#x}) outside loader blob ({cave_used}B)")
            struct.pack_into("<I", blob_pre, rel_id_off, 0)
            calc_hash, calc_id = compute_loader_abi_hash(
                bytes(blob_pre), abi_version=abi_version, hook_slots=expected_slots
            )
            if calc_id == 0:
                calc_id = 1
            if calc_hash != loader_hash or calc_id != loader_id:
                raise ValueError(
                    f"Companion loader MAIN cave digest mismatch: computed id={calc_id:#010x} "
                    f"hash={calc_hash[:12]}, manifest has id={loader_id:#010x} hash={loader_hash[:12]}"
                )
        return "manifest+loader_main+build_manifest", True, main_sha

    return "manifest+loader_main", True, main_sha


def verify_loader_manifest(
    loader_manifest_path: Path | str,
    *,
    expected_abi: int = LOADER_ABI_VERSION,
    expected_target: str = LOADER_TARGET,
    expected_slots: tuple[dict[str, object], ...] = LOADER_HOOK_SLOTS,
    required_slots: Iterable[str] | None = None,
    required_symbols: Iterable[str] | None = None,
    verify_companion: bool = True,
    loader_main_path: Path | str | None = None,
) -> ValidatedLoaderManifest:
    """Strictly validate a resident loader manifest before building/pairing `Z52/WL.PATCH`."""
    path = Path(loader_manifest_path)
    if not path.is_file():
        raise ValueError(
            f"Loader manifest not found: {path}. "
            "Pass --loader-manifest <path> for the flashed loader or run `python3 patch.py --build-loader`."
        )

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse loader manifest {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"Loader manifest must be a JSON object: {path}")

    # 1. Schema version (optional in legacy v1, validated if present)
    schema_version = 1
    if "schema_version" in doc:
        sv = doc["schema_version"]
        if isinstance(sv, bool) or not isinstance(sv, int) or sv not in (1, 2):
            raise ValueError(f"Unsupported loader manifest schema_version: {sv!r}")
        schema_version = sv

    # 2. Target (optional in legacy v1, strictly checked if present)
    target = expected_target
    if "target" in doc:
        raw_target = doc["target"]
        if not isinstance(raw_target, str) or raw_target != expected_target:
            raise ValueError(
                f"Loader manifest target mismatch: got {raw_target!r}, expected {expected_target!r}"
            )
        target = raw_target

    # 3. ABI version (required)
    if "abi_version" not in doc:
        raise ValueError("Loader manifest missing required 'abi_version'")
    abi_val = doc["abi_version"]
    if isinstance(abi_val, bool) or not isinstance(abi_val, int):
        raise ValueError(f"Loader manifest 'abi_version' must be an integer, got {abi_val!r}")
    if abi_val != expected_abi:
        raise ValueError(
            f"Loader manifest ABI version mismatch: manifest has v{abi_val}, expected v{expected_abi}"
        )

    # 4. Non-zero uint32 loader_id (required)
    if "loader_id" not in doc:
        raise ValueError("Loader manifest missing required 'loader_id'")
    loader_id = _parse_uint(doc["loader_id"], "loader_id")
    if loader_id == 0 or loader_id > 0xFFFFFFFF:
        raise ValueError(
            f"Loader manifest 'loader_id' must be a non-zero uint32 (1..0xFFFFFFFF), got {loader_id:#x}"
        )

    # 5. SHA-256 loader_hash (required)
    loader_hash = doc.get("loader_hash")
    if not _is_sha256_hex(loader_hash):
        raise ValueError(f"Loader manifest 'loader_hash' must be a 64-char hex SHA-256, got {loader_hash!r}")
    assert isinstance(loader_hash, str)

    # 6. Memory layout & size bounds (supports both v1 load_va/code_max and load_addr/max_size)
    has_load_va = "load_va" in doc
    has_load_addr = "load_addr" in doc
    if not has_load_va and not has_load_addr:
        raise ValueError("Loader manifest missing required 'load_va' / 'load_addr'")
    load_va = _parse_uint(doc["load_va"], "load_va") if has_load_va else _parse_uint(doc["load_addr"], "load_addr")
    if has_load_va and has_load_addr:
        load_addr = _parse_uint(doc["load_addr"], "load_addr")
        if load_addr != load_va:
            raise ValueError(f"Loader manifest load_va ({load_va:#x}) != load_addr ({load_addr:#x})")
    if load_va != WL_LOAD_VA:
        raise ValueError(f"Loader manifest load_va/load_addr out of bounds: got {load_va:#x}, expected {WL_LOAD_VA:#x}")

    has_code_max = "code_max" in doc
    has_max_size = "max_size" in doc
    if not has_code_max and not has_max_size:
        raise ValueError("Loader manifest missing required 'code_max' / 'max_size'")
    code_max = _parse_uint(doc["code_max"], "code_max") if has_code_max else _parse_uint(doc["max_size"], "max_size")
    if has_code_max and has_max_size:
        max_size = _parse_uint(doc["max_size"], "max_size")
        if max_size != code_max:
            raise ValueError(f"Loader manifest code_max ({code_max:#x}) != max_size ({max_size:#x})")
    if code_max == 0 or code_max > WL_CODE_MAX or (code_max & 3) != 0 or load_va + code_max > WL_LOAD_VA + WL_CODE_MAX:
        raise ValueError(
            f"Loader manifest code_max/max_size out of bounds: got {code_max:#x} (allowed 4..{WL_CODE_MAX:#x})"
        )

    if "data_va" not in doc:
        raise ValueError("Loader manifest missing required 'data_va'")
    data_va = _parse_uint(doc["data_va"], "data_va")
    if data_va != WL_DATA_VA:
        raise ValueError(f"Loader manifest data_va out of bounds: got {data_va:#x}, expected {WL_DATA_VA:#x}")

    if "data_max" not in doc:
        raise ValueError("Loader manifest missing required 'data_max'")
    data_max = _parse_uint(doc["data_max"], "data_max")
    if data_max == 0 or data_max > WL_DATA_MAX or (data_max & 3) != 0:
        raise ValueError(
            f"Loader manifest data_max out of bounds: got {data_max:#x} (allowed 4..{WL_DATA_MAX:#x})"
        )

    state_ram_va = STATE_RAM_VA
    if "state_ram_va" in doc:
        state_ram_va = _parse_uint(doc["state_ram_va"], "state_ram_va")
        if state_ram_va != STATE_RAM_VA:
            raise ValueError(
                f"Loader manifest state_ram_va out of bounds: got {state_ram_va:#x}, expected {STATE_RAM_VA:#x}"
            )

    loader_ram_va = LOADER_RAM_VA
    if "loader_ram_va" in doc:
        loader_ram_va = _parse_uint(doc["loader_ram_va"], "loader_ram_va")
        if loader_ram_va != LOADER_RAM_VA:
            raise ValueError(
                f"Loader manifest loader_ram_va out of bounds: got {loader_ram_va:#x}, expected {LOADER_RAM_VA:#x}"
            )

    # 7. Hook slots (exact count, no duplicates/unknowns, exact ordered names, optional v2 struct fields)
    hook_slots, _structured = _validate_slot_list(
        doc.get("hook_slots"),
        expected_slots=expected_slots,
        declared_slot_count=doc.get("slot_count"),
        required_slots=required_slots,
    )

    # 8. Exported symbols (supports 'loader_symbols' and/or 'symbols')
    raw_lsyms = doc.get("loader_symbols")
    raw_syms = doc.get("symbols")
    if raw_lsyms is None and raw_syms is None:
        raise ValueError("Loader manifest missing required 'loader_symbols' / 'symbols' dictionary")
    merged_raw_syms: dict[str, object] = {}
    for field_name, mapping in (("loader_symbols", raw_lsyms), ("symbols", raw_syms)):
        if mapping is None:
            continue
        if not isinstance(mapping, dict) or len(mapping) == 0:
            raise ValueError(f"Loader manifest '{field_name}' must be a non-empty object")
        for sym_name, raw_va in mapping.items():
            if not isinstance(sym_name, str) or not sym_name.isidentifier():
                raise ValueError(f"Loader manifest '{field_name}' has invalid symbol name: {sym_name!r}")
            va = _parse_uint(raw_va, f"{field_name}['{sym_name}']")
            if sym_name in merged_raw_syms and merged_raw_syms[sym_name] != va:
                raise ValueError(
                    f"Loader manifest symbol '{sym_name}' conflicts between loader_symbols and symbols"
                )
            merged_raw_syms[sym_name] = va

    parsed_syms: dict[str, int] = {}
    for sym_name, va_obj in merged_raw_syms.items():
        assert isinstance(va_obj, int)
        va = va_obj
        if va == 0 or (va & 3) != 0:
            raise ValueError(
                f"Loader manifest symbol '{sym_name}' has invalid/unaligned address: {va:#x}"
            )
        if sym_name.startswith("z52_"):
            if not (CAVE_CODE_START <= va < WL_LOAD_VA):
                raise ValueError(
                    f"Loader manifest symbol '{sym_name}' ({va:#x}) outside resident loader cave "
                    f"[{CAVE_CODE_START:#x}, {WL_LOAD_VA:#x})"
                )
        elif sym_name.startswith("fw_"):
            if sym_name in FW_FUNCS:
                if va != FW_FUNCS[sym_name]:
                    raise ValueError(
                        f"Loader manifest FW symbol '{sym_name}' tampered: got {va:#x}, "
                        f"expected {FW_FUNCS[sym_name]:#x}"
                    )
            elif not (ROM_TEXT_VA <= va < ROM_TEXT_END_VA):
                raise ValueError(
                    f"Loader manifest FW symbol '{sym_name}' ({va:#x}) outside ROM .text "
                    f"[{ROM_TEXT_VA:#x}, {ROM_TEXT_END_VA:#x})"
                )
        else:
            if not (ROM_TEXT_VA <= va < ROM_TEXT_END_VA):
                raise ValueError(
                    f"Loader manifest symbol '{sym_name}' ({va:#x}) outside known ROM/cave bounds "
                    f"[{ROM_TEXT_VA:#x}, {ROM_TEXT_END_VA:#x})"
                )
        parsed_syms[sym_name] = va

    needed_syms: list[str] = list(REQUIRED_LOADER_SYMBOLS)
    for slot in expected_slots:
        tsym = str(slot["tramp_sym"])
        if tsym not in needed_syms:
            needed_syms.append(tsym)
    if required_symbols is not None:
        for extra in required_symbols:
            if extra not in needed_syms:
                needed_syms.append(extra)

    missing_syms = [s for s in needed_syms if s not in parsed_syms]
    if missing_syms:
        suffix = ", ..." if len(missing_syms) > 8 else ""
        raise ValueError(
            f"Loader manifest missing required exported symbol(s): {', '.join(missing_syms[:8])}{suffix}"
        )

    # 9. Optional cross-check against companion eg2270_loader.bi and manifest.json
    baseline_source = "manifest_only"
    verified_loader_main = False
    loader_main_sha256: str | None = None
    if verify_companion:
        baseline_source, verified_loader_main, loader_main_sha256 = _verify_companion_loader_artifacts(
            path,
            abi_version=abi_val,
            loader_id=loader_id,
            loader_hash=loader_hash,
            load_va=load_va,
            hook_slots=hook_slots,
            symbols=parsed_syms,
            expected_slots=expected_slots,
            loader_main_path=loader_main_path,
        )

    return ValidatedLoaderManifest(
        manifest_path=path.resolve(),
        schema_version=schema_version,
        target=target,
        abi_version=abi_val,
        loader_id=loader_id,
        loader_hash=loader_hash,
        load_va=load_va,
        code_max=code_max,
        data_va=data_va,
        data_max=data_max,
        state_ram_va=state_ram_va,
        loader_ram_va=loader_ram_va,
        hook_slots=hook_slots,
        symbols=parsed_syms,
        baseline_source=baseline_source,
        verified_loader_main=verified_loader_main,
        loader_main_sha256=loader_main_sha256,
    )


def verify_wl_patch_against_manifest(
    patch_bytes: bytes,
    manifest: ValidatedLoaderManifest,
) -> WlPatchHeader:
    """Verify staged `WL.PATCH` header, CRC32, bounds, and pairing against a validated loader manifest."""
    return validate_wl_patch(
        patch_bytes,
        expected_abi=manifest.abi_version,
        expected_loader_id=manifest.loader_id,
        require_nonzero_loader_id=True,
        expected_load_va=manifest.load_va,
        expected_data_va=manifest.data_va,
        max_code_size=manifest.code_max,
        max_data_size=min(WL_DATA_SAFE_LIMIT, manifest.data_max),
        max_file_size=min(WL_FILE_MAX, manifest.code_max),
    )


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
    target: str = LOADER_TARGET,
    state_ram_va: int = STATE_RAM_VA,
    loader_symbols: dict[str, str] | dict[str, int] | None = None,
) -> dict[str, object]:
    """Persist resident loader ABI metadata so future builds know if reflash is needed."""
    doc: dict[str, object] = {
        "schema_version": 1,
        "target": target,
        "abi_version": abi_version,
        "loader_hash": loader_hash,
        "loader_id": f"{loader_id:#010x}",
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "state_ram_va": f"{state_ram_va:#012x}",
        "slot_count": len(hook_slots),
        "hook_slots": [str(s["name"]) for s in hook_slots],
    }
    if loader_symbols is not None:
        doc["loader_symbols"] = {
            k: (v if isinstance(v, str) else hex(v))
            for k, v in sorted(loader_symbols.items())
        }
    atomic_write_bytes(manifest_path, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
    return doc


def check_loader_reflash_needed(
    loader_manifest_path: Path | str,
    current_loader_hash: str,
    *,
    current_abi_version: int = LOADER_ABI_VERSION,
    expected_target: str = LOADER_TARGET,
    expected_slots: tuple[dict[str, object], ...] = LOADER_HOOK_SLOTS,
    required_slots: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Compare current loader ABI/hash/ordered-slots against a flashed loader manifest.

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

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        banner = (
            "========================================================================\n"
            f"[ACTION REQUIRED] Resident loader manifest unreadable: {exc}\n"
            "  1) REFLASH eg2270_loader.bi (Z5_2_0120_loader.bin) on your camera.\n"
            "  2) Copy the new SD/Z52/WL.PATCH to your SD card.\n"
            "========================================================================"
        )
        return True, banner

    if not isinstance(doc, dict):
        banner = (
            "========================================================================\n"
            "[ACTION REQUIRED] Resident loader manifest is not a JSON object.\n"
            "  1) REFLASH eg2270_loader.bi (Z5_2_0120_loader.bin) on your camera.\n"
            "  2) Copy the new SD/Z52/WL.PATCH to your SD card.\n"
            "========================================================================"
        )
        return True, banner

    reasons: list[str] = []

    if "target" in doc and doc.get("target") != expected_target:
        reasons.append(f"target mismatch ({doc.get('target')!r} != {expected_target!r})")

    raw_abi = doc.get("abi_version", -1)
    if isinstance(raw_abi, bool) or not isinstance(raw_abi, int):
        reasons.append(f"invalid ABI version ({raw_abi!r})")
    elif raw_abi != current_abi_version:
        reasons.append(f"ABI version changed (v{raw_abi} -> v{current_abi_version})")

    try:
        prev_lid = _parse_uint(doc.get("loader_id"), "loader_id")
        if prev_lid == 0 or prev_lid > 0xFFFFFFFF:
            reasons.append(f"invalid loader_id ({prev_lid:#x})")
    except ValueError as exc:
        reasons.append(str(exc))

    prev_hash = str(doc.get("loader_hash", ""))
    if prev_hash != current_loader_hash:
        reasons.append(f"loader hash changed ({prev_hash[:12]} -> {current_loader_hash[:12]})")

    prev_slot_set: set[str] = set()
    try:
        slot_names, _ = _validate_slot_list(
            doc.get("hook_slots"),
            expected_slots=expected_slots,
            declared_slot_count=doc.get("slot_count"),
            required_slots=None,
        )
        prev_slot_set = set(slot_names)
    except ValueError as exc:
        reasons.append(str(exc))
        # Still extract any valid slot names to also report missing required_slots clearly
        try:
            raw_names, _ = _extract_manifest_slots(doc.get("hook_slots"))
            prev_slot_set = set(raw_names)
        except ValueError:
            prev_slot_set = set()

    if required_slots:
        missing = [s for s in required_slots if s not in prev_slot_set]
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

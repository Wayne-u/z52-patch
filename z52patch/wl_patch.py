"""Nikon Z5 II (C1.20) Dynamic SD Patch (`Z52/WL.PATCH`) Builder & Loader v2 ABI Checker.

Implements the flash-once Loader v2 + SD card dynamic patch workflow:
  - Parses Layer-1 canonical sparse logical slots (`firmware/z52_c120/loader_slots.py`)
    into typed `LoaderSlotSpec` / `CallSiteSpec` objects (73 physical sites -> 38 logical slots).
  - Generates `gen/z52_loader_slots_gen.h` and `gen/z52_loader_tramps_gen.c`.
  - Verifies every physical call-site instruction/target against stock C1.20 MAIN.
  - Resolves dynamic feature `HookSpec` subscriptions onto shared/single logical slots.
  - Compiles & links feature C sources at fixed Dual-View W^X addresses:
      * .text + .rodata -> load_va = 0x40900000 (written via RW alias 0x0A16300000)
      * .data + .bss    -> data_va = 0x0A16580000 (RW- DRAM)
  - Wraps the payload in the 64-byte `WL52` header with IEEE CRC32.
  - Enforces strict v2 structured manifest pairing (`loader_manifest.json`) and atomic publish.
"""
from __future__ import annotations

import binascii
import hashlib
import json
import os
import struct
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from firmware.z52_c120.loader_slots import LOADER_SLOT_DEFS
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

from .hooks import HookSpec, is_aarch64_pc_relative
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

# Constants matching runtime/z52_loader_api.h & runtime/z52_loader.h (ABI v2)
LOADER_TARGET = "z52_c120"
WL_MAGIC = b"WL52"
WL_MAGIC_U32 = 0x32354C57
LOADER_ABI_VERSION = 2
LOADER_MANIFEST_SCHEMA_VERSION = 2
LOADER_API_STRUCT_SIZE = 144  # sizeof(z52_loader_api_t) on 64-bit AArch64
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


# ---------------------------------------------------------------------------
# Loader v2 Logical Slot & Physical Call-Site Model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CallSiteSpec:
    """One verified physical ROM call site mapped to a Loader v2 logical slot."""

    hook_name: str               # Key in FW_HOOKS (e.g. "og_cls_0", "tdec_e_rel")
    call_va: int                 # Stock instruction VA
    orig_callee: int             # Verified stock branch target VA (or fallthrough_va for b_cond_skip)
    kind: str                    # "bl" | "b_call" | "b_tail_regs" | "b_cond_skip"
    skip_va: int | None = None   # Only for kind == "b_cond_skip"
    orig_insn: int | None = None # Only for kind == "b_cond_skip" (exact 32-bit stock word)

    @property
    def link(self) -> bool:
        return self.kind == "bl"

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "hook_name": self.hook_name,
            "call_va": f"{self.call_va:#010x}",
            "orig_callee": f"{self.orig_callee:#010x}",
            "kind": self.kind,
        }
        if self.kind == "b_cond_skip":
            assert self.skip_va is not None and self.orig_insn is not None
            d["skip_va"] = f"{self.skip_va:#010x}"
            d["orig_insn"] = f"{self.orig_insn:#010x}"
        return d


@dataclass(frozen=True)
class LoaderSlotSpec:
    """One logical resident Loader v2 trampoline slot (sparse ID in 0..63)."""

    id: int                          # Stable sparse ID in 0..63
    name: str                        # Logical slot name (e.g. "og_cls", "tdec_e_rel")
    mode: str                        # "shared" | "single"
    orig_callee: int                 # Common stock target VA (or fallthrough_va for cond_skip)
    orig_sym: str                    # Linker symbol in FW_FUNCS (or fallthrough_sym for cond_skip)
    tramp_kind: str                  # "call" | "tail_regs" | "cond_skip"
    tramp_sym: str                   # Generated symbol: f"z52_tramp_{name}"
    sites: tuple[CallSiteSpec, ...]  # >=1 physical ROM call sites
    skip_va: int | None = None       # Only for tramp_kind == "cond_skip"
    skip_sym: str | None = None      # Only for tramp_kind == "cond_skip"
    orig_insn: int | None = None     # Only for tramp_kind == "cond_skip"

    @property
    def before_only(self) -> bool:
        return self.tramp_kind in ("tail_regs", "cond_skip")

    def to_manifest_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "tramp_kind": self.tramp_kind,
            "tramp_sym": self.tramp_sym,
            "orig_sym": self.orig_sym,
            "orig_callee": f"{self.orig_callee:#010x}",
            "sites": [site.to_manifest_dict() for site in self.sites],
        }
        if self.tramp_kind == "cond_skip":
            assert self.skip_sym is not None and self.skip_va is not None and self.orig_insn is not None
            d["skip_sym"] = self.skip_sym
            d["skip_va"] = f"{self.skip_va:#010x}"
            d["orig_insn"] = f"{self.orig_insn:#010x}"
        return d


def _resolve_hook_entry(
    hook_name: str,
    fw_hooks: Mapping[str, tuple[object, ...]] = FW_HOOKS,
) -> CallSiteSpec:
    if hook_name not in fw_hooks:
        raise ValueError(f"Unknown FW_HOOKS key in loader slot definition: {hook_name!r}")
    entry = fw_hooks[hook_name]
    if len(entry) == 2:
        call_va, orig_callee = int(entry[0]), int(entry[1])  # type: ignore[arg-type]
        return CallSiteSpec(hook_name=hook_name, call_va=call_va, orig_callee=orig_callee, kind="bl")
    if len(entry) == 3:
        call_va, orig_callee, kind = int(entry[0]), int(entry[1]), str(entry[2])  # type: ignore[arg-type]
        if kind not in ("bl", "b_call", "b_tail_regs"):
            raise ValueError(f"Unsupported 3-tuple hook kind for '{hook_name}': {kind!r}")
        return CallSiteSpec(hook_name=hook_name, call_va=call_va, orig_callee=orig_callee, kind=kind)
    if len(entry) == 5:
        call_va = int(entry[0])       # type: ignore[arg-type]
        fallthrough = int(entry[1])   # type: ignore[arg-type]
        kind = str(entry[2])
        skip_va = int(entry[3])       # type: ignore[arg-type]
        orig_insn = int(entry[4])     # type: ignore[arg-type]
        if kind != "b_cond_skip":
            raise ValueError(f"Unsupported 5-tuple hook kind for '{hook_name}': {kind!r}")
        return CallSiteSpec(
            hook_name=hook_name,
            call_va=call_va,
            orig_callee=fallthrough,
            kind=kind,
            skip_va=skip_va,
            orig_insn=orig_insn,
        )
    raise ValueError(f"Invalid FW_HOOKS tuple length for '{hook_name}': {len(entry)}")


def parse_loader_slots(
    slot_defs: Iterable[Mapping[str, object]],
    *,
    fw_hooks: Mapping[str, tuple[object, ...]] = FW_HOOKS,
    fw_funcs: Mapping[str, int] = FW_FUNCS,
) -> tuple[LoaderSlotSpec, ...]:
    """Parse & strictly validate Layer-1 sparse slot definitions into LoaderSlotSpec tuples."""
    parsed: list[LoaderSlotSpec] = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()
    seen_hooks: set[str] = set()
    seen_vas: dict[int, str] = {}
    prev_id = -1

    for raw in slot_defs:
        sid = raw.get("id")
        if isinstance(sid, bool) or not isinstance(sid, int) or not (0 <= sid < LOADER_MAX_SLOTS):
            raise ValueError(f"Loader slot id out of range (0..{LOADER_MAX_SLOTS - 1}): {sid!r}")
        if sid in seen_ids:
            raise ValueError(f"Duplicate loader slot id: {sid}")
        if sid <= prev_id:
            raise ValueError(f"Loader slot definitions must be strictly sorted by id ({sid} <= {prev_id})")
        prev_id = sid
        seen_ids.add(sid)

        name = raw.get("name")
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError(f"Invalid loader slot name for id={sid}: {name!r}")
        if name in seen_names:
            raise ValueError(f"Duplicate loader slot name: {name!r}")
        seen_names.add(name)

        mode = raw.get("mode")
        if mode not in ("single", "shared"):
            raise ValueError(f"Invalid loader slot mode for '{name}': {mode!r}")

        tramp_kind = raw.get("tramp_kind")
        if tramp_kind not in ("call", "tail_regs", "cond_skip"):
            raise ValueError(f"Invalid loader slot tramp_kind for '{name}': {tramp_kind!r}")

        orig_sym = raw.get("orig_sym")
        if not isinstance(orig_sym, str) or orig_sym not in fw_funcs:
            raise ValueError(f"Loader slot '{name}' orig_sym not found in FW_FUNCS: {orig_sym!r}")
        orig_callee = int(fw_funcs[orig_sym])

        raw_hooks = raw.get("hooks")
        if not isinstance(raw_hooks, (tuple, list)) or len(raw_hooks) == 0:
            raise ValueError(f"Loader slot '{name}' must declare >=1 hook key")
        if mode == "single" and len(raw_hooks) != 1:
            raise ValueError(f"Single loader slot '{name}' must have exactly 1 site, got {len(raw_hooks)}")
        if mode == "shared":
            if tramp_kind != "call":
                raise ValueError(f"Shared loader slot '{name}' only supports tramp_kind='call', got {tramp_kind!r}")
            if len(raw_hooks) < 2:
                raise ValueError(f"Shared loader slot '{name}' must have >=2 sites, got {len(raw_hooks)}")

        sites: list[CallSiteSpec] = []
        for hkey in raw_hooks:
            if not isinstance(hkey, str):
                raise ValueError(f"Loader slot '{name}' has non-string hook key: {hkey!r}")
            if hkey in seen_hooks:
                raise ValueError(f"Duplicate hook key across loader slots: {hkey!r}")
            seen_hooks.add(hkey)
            site = _resolve_hook_entry(hkey, fw_hooks=fw_hooks)
            if (site.call_va & 3) != 0 or (site.orig_callee & 3) != 0:
                raise ValueError(f"Unaligned VA in loader slot '{name}' site '{hkey}'")
            if site.call_va in seen_vas:
                raise ValueError(
                    f"Duplicate physical call_va {site.call_va:#x} across loader slots "
                    f"('{seen_vas[site.call_va]}' and '{hkey}')"
                )
            seen_vas[site.call_va] = hkey
            if site.orig_callee != orig_callee:
                raise ValueError(
                    f"Loader slot '{name}' site '{hkey}' orig_callee {site.orig_callee:#x} != "
                    f"FW_FUNCS['{orig_sym}'] ({orig_callee:#x})"
                )
            if tramp_kind == "call" and site.kind not in ("bl", "b_call"):
                raise ValueError(f"Loader slot '{name}' (call) incompatible with site kind '{site.kind}'")
            if tramp_kind == "tail_regs" and site.kind != "b_tail_regs":
                raise ValueError(f"Loader slot '{name}' (tail_regs) incompatible with site kind '{site.kind}'")
            if tramp_kind == "cond_skip" and site.kind != "b_cond_skip":
                raise ValueError(f"Loader slot '{name}' (cond_skip) incompatible with site kind '{site.kind}'")
            sites.append(site)

        skip_sym: str | None = None
        skip_va: int | None = None
        orig_insn: int | None = None
        if tramp_kind == "cond_skip":
            raw_skip_sym = raw.get("skip_sym")
            if not isinstance(raw_skip_sym, str) or raw_skip_sym not in fw_funcs:
                raise ValueError(f"cond_skip slot '{name}' requires valid skip_sym in FW_FUNCS: {raw_skip_sym!r}")
            skip_sym = raw_skip_sym
            skip_va = int(fw_funcs[skip_sym])
            site0 = sites[0]
            if site0.orig_callee != site0.call_va + 4:
                raise ValueError(
                    f"cond_skip slot '{name}' fallthrough {site0.orig_callee:#x} != call_va+4 ({site0.call_va + 4:#x})"
                )
            if site0.skip_va != skip_va or skip_va == site0.call_va or (skip_va & 3) != 0:
                raise ValueError(
                    f"cond_skip slot '{name}' skip_va {site0.skip_va!r} != FW_FUNCS['{skip_sym}'] ({skip_va:#x})"
                )
            if site0.orig_insn is None or not (0 <= site0.orig_insn <= 0xFFFFFFFF):
                raise ValueError(f"cond_skip slot '{name}' missing valid 32-bit orig_insn")
            if is_aarch64_pc_relative(site0.orig_insn):
                raise ValueError(
                    f"cond_skip slot '{name}' forbids PC-relative orig_insn {site0.orig_insn:#010x}"
                )
            orig_insn = site0.orig_insn
        elif raw.get("skip_sym") is not None:
            raise ValueError(f"Non-cond_skip slot '{name}' must not declare skip_sym")

        parsed.append(
            LoaderSlotSpec(
                id=sid,
                name=name,
                mode=str(mode),
                orig_callee=orig_callee,
                orig_sym=orig_sym,
                tramp_kind=str(tramp_kind),
                tramp_sym=f"z52_tramp_{name}",
                sites=tuple(sites),
                skip_va=skip_va,
                skip_sym=skip_sym,
                orig_insn=orig_insn,
            )
        )

    if not parsed:
        raise ValueError("Loader slot definition list cannot be empty")
    return tuple(parsed)


def compute_slot_valid_mask(slots: Iterable[LoaderSlotSpec]) -> int:
    """Compute the 64-bit sparse valid-slot bitmap for Loader v2."""
    mask = 0
    for s in slots:
        require(0 <= s.id < LOADER_MAX_SLOTS, f"Slot id out of range: {s.id}")
        bit = 1 << s.id
        require((mask & bit) == 0, f"Duplicate slot id in bitmap: {s.id}")
        mask |= bit
    return mask


def compute_before_only_mask(slots: Iterable[LoaderSlotSpec]) -> int:
    """Compute the 64-bit bitmap of slots that only allow stage='before' (tail_regs & cond_skip)."""
    mask = 0
    for s in slots:
        if s.before_only:
            mask |= 1 << s.id
    return mask


LOADER_HOOK_SLOTS: tuple[LoaderSlotSpec, ...] = parse_loader_slots(LOADER_SLOT_DEFS)
LOADER_CALL_SITES: tuple[CallSiteSpec, ...] = tuple(site for s in LOADER_HOOK_SLOTS for site in s.sites)
LOADER_VALID_SLOT_MASK: int = compute_slot_valid_mask(LOADER_HOOK_SLOTS)
LOADER_BEFORE_ONLY_MASK: int = compute_before_only_mask(LOADER_HOOK_SLOTS)
LOADER_SLOT_BY_ID: dict[int, LoaderSlotSpec] = {s.id: s for s in LOADER_HOOK_SLOTS}
LOADER_SLOT_BY_NAME: dict[str, LoaderSlotSpec] = {s.name: s for s in LOADER_HOOK_SLOTS}
LOADER_SLOT_BY_VA: dict[int, tuple[LoaderSlotSpec, CallSiteSpec]] = {
    site.call_va: (s, site) for s in LOADER_HOOK_SLOTS for site in s.sites
}
assert len(LOADER_HOOK_SLOTS) <= LOADER_MAX_SLOTS


def verify_loader_slots_against_image(
    img: Image,
    slots: Iterable[LoaderSlotSpec] = LOADER_HOOK_SLOTS,
) -> None:
    """Verify every physical call site's exact stock 32-bit instruction & target against stock MAIN."""
    seen_vas: dict[int, str] = {}
    for slot in slots:
        for site in slot.sites:
            if site.call_va in seen_vas:
                raise ValueError(
                    f"Duplicate physical call_va {site.call_va:#x}: '{seen_vas[site.call_va]}' vs '{site.hook_name}'"
                )
            seen_vas[site.call_va] = site.hook_name
            actual = img.read(site.call_va, 4)
            if site.kind == "b_cond_skip":
                require(site.orig_insn is not None, f"Missing orig_insn for b_cond_skip '{site.hook_name}'")
                assert site.orig_insn is not None
                require(
                    not is_aarch64_pc_relative(site.orig_insn),
                    f"PC-relative orig_insn forbidden for b_cond_skip '{site.hook_name}': {site.orig_insn:#010x}",
                )
                require(
                    site.orig_callee == site.call_va + 4,
                    f"Invalid fallthrough_va for b_cond_skip '{site.hook_name}': {site.orig_callee:#x}",
                )
                require(
                    site.skip_va is not None and (site.skip_va & 3) == 0 and site.skip_va != site.call_va,
                    f"Invalid skip_va for b_cond_skip '{site.hook_name}': {site.skip_va!r}",
                )
                expected = struct.pack("<I", site.orig_insn)
                if actual != expected:
                    got_w = struct.unpack("<I", actual)[0]
                    raise ValueError(
                        f"Stock instruction mismatch for b_cond_skip '{site.hook_name}' at {site.call_va:#x}: "
                        f"got {got_w:#010x}, expected {site.orig_insn:#010x}"
                    )
            else:
                expected = branch(site.call_va, site.orig_callee, link=site.link)
                if actual != expected:
                    got_w = struct.unpack("<I", actual)[0]
                    exp_w = struct.unpack("<I", expected)[0]
                    raise ValueError(
                        f"Stock branch mismatch for '{site.hook_name}' ({site.kind}) at {site.call_va:#x} -> "
                        f"{site.orig_callee:#x}: got {got_w:#010x}, expected {exp_w:#010x}"
                    )


def generate_loader_slots_header(
    out_h: Path,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> Path:
    """Emit gen/z52_loader_slots_gen.h from the canonical sparse logical slot table."""
    valid_mask = compute_slot_valid_mask(slots)
    before_only_mask = compute_before_only_mask(slots)
    max_id = max(s.id for s in slots)
    phys_count = sum(len(s.sites) for s in slots)

    lines: list[str] = [
        "/* Auto-generated Loader v2 sparse logical slot table. Do not edit. */",
        "#ifndef Z52_LOADER_SLOTS_GEN_H",
        "#define Z52_LOADER_SLOTS_GEN_H",
        "",
        f"#define Z52_LOADER_ACTIVE_SLOT_COUNT   {len(slots)}u",
        f"#define Z52_LOADER_MAX_ACTIVE_SLOT_ID  {max_id}u",
        f"#define Z52_LOADER_PHYSICAL_SITE_COUNT {phys_count}u",
        f"#define Z52_LOADER_VALID_SLOT_MASK     {valid_mask:#018x}ULL",
        f"#define Z52_LOADER_BEFORE_ONLY_MASK    {before_only_mask:#018x}ULL",
        "",
        "/* Active sparse logical slot IDs (0..63; unassigned holes are rejected at runtime) */",
    ]
    for s in slots:
        macro = f"Z52_HOOK_{s.name.upper()}"
        site_desc = f"{len(s.sites)} site{'s' if len(s.sites) != 1 else ''}"
        lines.append(f"#define {macro:<32} {s.id}u /* {s.mode}, {s.tramp_kind}, {site_desc} -> {s.orig_sym} */")
    lines.extend(["", "/* Resident trampoline entry points (defined in gen/z52_loader_tramps_gen.c) */"])
    for s in slots:
        lines.append(f"void {s.tramp_sym}(void);")
    lines.extend(["", "#endif /* Z52_LOADER_SLOTS_GEN_H */", ""])

    out_h.parent.mkdir(parents=True, exist_ok=True)
    out_h.write_text("\n".join(lines), encoding="utf-8")
    return out_h


def generate_loader_tramps_source(
    out_c: Path,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> Path:
    """Emit gen/z52_loader_tramps_gen.c instantiating all resident Loader v2 trampolines."""
    lines: list[str] = [
        "/* Auto-generated Loader v2 resident AArch64 trampolines. Do not edit. */",
        '#include "z52_loader.h"',
        '#include "z52_loader_slots_gen.h"',
        "",
    ]
    for s in slots:
        if s.tramp_kind == "call":
            lines.append(f'Z52_DEFINE_TRAMPOLINE({s.tramp_sym}, "{s.id}", "{s.orig_sym}")')
        elif s.tramp_kind == "tail_regs":
            lines.append(f'Z52_DEFINE_TRAMPOLINE_TAIL_REGS({s.tramp_sym}, "{s.id}", "{s.orig_sym}")')
        elif s.tramp_kind == "cond_skip":
            assert s.orig_insn is not None and s.skip_sym is not None
            lines.append(
                f'Z52_DEFINE_COND_SKIP_TRAMPOLINE({s.tramp_sym}, "{s.id}", '
                f'"{s.orig_insn:#010x}", "{s.orig_sym}", "{s.skip_sym}")'
            )
        else:
            raise ValueError(f"Unsupported tramp_kind: {s.tramp_kind!r}")
    lines.append("")

    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_c.write_text("\n".join(lines), encoding="utf-8")
    return out_c


def resolve_hook_specs_to_slots(
    hook_specs: Iterable[HookSpec],
    *,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Resolve feature HookSpecs onto Loader v2 logical slots with strict group-subscription invariants.

    For every logical slot (in ascending ID order):
      - Sorts each physical site's `before` and `after` subscriptions by `(priority, discovery_order)`
        preserving multiplicity.
      - For `shared` slots, compares the full `(before_seq, after_seq)` across ALL physical sites:
          * All empty -> skip slot.
          * All identical -> register ONE sequence for the logical slot.
          * Any partial subscription, order difference, or multiplicity difference -> raise ValueError.
      - Enforces `<= LOADER_MAX_SUBS` (3) per logical slot per stage (never summing duplicates across
        sites of a shared slot) and rejects `after` on `tail_regs` and `cond_skip` slots.
    """
    site_lookup: dict[int, tuple[LoaderSlotSpec, CallSiteSpec]] = {}
    for slot in slots:
        for site in slot.sites:
            if site.call_va in site_lookup:
                raise ValueError(f"Duplicate physical call_va {site.call_va:#x} in loader slots")
            site_lookup[site.call_va] = (slot, site)

    per_site: dict[int, dict[str, list[tuple[int, int, str]]]] = {
        va: {"before": [], "after": []} for va in site_lookup
    }

    for discovery_order, hs in enumerate(hook_specs):
        if hs.target_va not in site_lookup:
            raise ValueError(
                f"HookSpec targets {hs.target_va:#x} ({hs.fn}) which is not in LOADER_HOOK_SLOTS; "
                "add a fixed trampoline to the resident loader and reflash."
            )
        slot, site = site_lookup[hs.target_va]
        if hs.orig_callee != site.orig_callee:
            raise ValueError(
                f"HookSpec at {hs.target_va:#x} ({hs.fn}) has orig_callee {hs.orig_callee:#x}, "
                f"but loader slot '{slot.name}' site '{site.hook_name}' expects {site.orig_callee:#x}."
            )
        if hs.kind != site.kind:
            raise ValueError(
                f"HookSpec at {hs.target_va:#x} ({hs.fn}) has kind '{hs.kind}', "
                f"but loader slot '{slot.name}' site '{site.hook_name}' expects '{site.kind}'."
            )
        if hs.kind == "b_cond_skip":
            if hs.skip_va != site.skip_va or hs.orig_insn != site.orig_insn:
                raise ValueError(
                    f"HookSpec b_cond_skip at {hs.target_va:#x} ({hs.fn}) skip_va/orig_insn mismatch "
                    f"against loader slot '{slot.name}'."
                )
        if hs.stage == "after" and slot.before_only:
            raise ValueError(
                f"Loader slot '{slot.name}' (id={slot.id}, kind={slot.tramp_kind}) rejects stage='after'."
            )
        per_site[site.call_va][hs.stage].append((hs.priority, discovery_order, hs.fn))

    used_slots: list[str] = []
    hook_regs: list[tuple[int, int, str]] = []

    for slot in sorted(slots, key=lambda s: s.id):
        site_seqs: list[tuple[CallSiteSpec, tuple[str, ...], tuple[str, ...]]] = []
        for site in slot.sites:
            b_sorted = sorted(per_site[site.call_va]["before"], key=lambda t: (t[0], t[1]))
            a_sorted = sorted(per_site[site.call_va]["after"], key=lambda t: (t[0], t[1]))
            b_seq = tuple(fn for _p, _o, fn in b_sorted)
            a_seq = tuple(fn for _p, _o, fn in a_sorted)
            site_seqs.append((site, b_seq, a_seq))

        if all(not b and not a for _site, b, a in site_seqs):
            continue

        ref_site, ref_before, ref_after = site_seqs[0]
        if slot.mode == "shared":
            for other_site, ob, oa in site_seqs[1:]:
                if (ob, oa) != (ref_before, ref_after):
                    raise ValueError(
                        f"Shared loader slot '{slot.name}' (id={slot.id}) has inconsistent subscriptions across "
                        f"sites: '{ref_site.hook_name}' ({ref_site.call_va:#x}) has "
                        f"before={ref_before}, after={ref_after}, but '{other_site.hook_name}' "
                        f"({other_site.call_va:#x}) has before={ob}, after={oa}"
                    )

        if slot.before_only and ref_after:
            raise ValueError(
                f"Loader slot '{slot.name}' (id={slot.id}, kind={slot.tramp_kind}) rejects stage='after'"
            )
        if len(ref_before) > LOADER_MAX_SUBS:
            raise ValueError(
                f"Loader trampoline slot '{slot.name}' (id={slot.id}) stage=before exceeded "
                f"Z52_LOADER_MAX_SUBS ({LOADER_MAX_SUBS}): got {len(ref_before)}"
            )
        if len(ref_after) > LOADER_MAX_SUBS:
            raise ValueError(
                f"Loader trampoline slot '{slot.name}' (id={slot.id}) stage=after exceeded "
                f"Z52_LOADER_MAX_SUBS ({LOADER_MAX_SUBS}): got {len(ref_after)}"
            )

        used_slots.append(slot.name)
        for fn in ref_before:
            hook_regs.append((slot.id, 0, fn))
        for fn in ref_after:
            hook_regs.append((slot.id, 1, fn))

    return used_slots, hook_regs


def resolve_dynamic_hook_registrations(
    features: Iterable[object],
    *,
    slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Collect HookSpecs from resolved Feature objects and map them to Loader v2 logical slots."""
    all_specs: list[HookSpec] = []
    for feat in features:
        all_specs.extend(feat.hooks())  # type: ignore[attr-defined]
    return resolve_hook_specs_to_slots(all_specs, slots=slots)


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
    require_nonzero_loader_id: bool | None = None,
    expected_load_va: int = WL_LOAD_VA,
    expected_data_va: int = WL_DATA_VA,
    max_code_size: int = WL_CODE_MAX,
    max_data_size: int = WL_DATA_MAX,
    max_file_size: int = WL_FILE_MAX,
) -> WlPatchHeader:
    """Validate `WL52` header, ABI version, strict non-zero loader_id (v2), bounds, and IEEE CRC32."""
    hdr, code_bytes, data_bytes = unpack_wl_patch(raw)
    if hdr.magic != WL_MAGIC:
        raise ValueError(f"Bad WL.PATCH magic: {hdr.magic!r} (expected {WL_MAGIC!r})")
    if hdr.abi_version != expected_abi:
        raise ValueError(
            f"WL.PATCH ABI version mismatch: patch has v{hdr.abi_version}, "
            f"resident loader requires v{expected_abi} (reflash loader)"
        )
    enforce_nonzero = (expected_abi >= 2) if require_nonzero_loader_id is None else require_nonzero_loader_id
    if enforce_nonzero and hdr.loader_id == 0:
        raise ValueError("WL.PATCH loader_id must be non-zero in ABI v2 / paired builds")
    if expected_loader_id != 0 and (enforce_nonzero or hdr.loader_id != 0) and hdr.loader_id != expected_loader_id:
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
    abi_version: int = LOADER_ABI_VERSION,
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
            abi_version=abi_version,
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
            expected_abi=abi_version,
            expected_loader_id=loader_id,
            require_nonzero_loader_id=(loader_id != 0),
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
# Resident Loader Manifest (v2 Structured), Pairing Verification & Reflash Detection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ValidatedLoaderManifest:
    manifest_path: Path
    schema_version: int
    target: str
    abi_version: int
    api_size: int
    loader_id: int
    loader_hash: str
    pre_backfill_sha256: str
    pre_backfill_crc32: int
    post_backfill_main_sha256: str | None
    slot_count: int
    slot_valid_mask: int
    before_only_mask: int
    load_va: int
    code_max: int
    data_va: int
    data_max: int
    state_ram_va: int
    loader_ram_va: int
    hook_slots: tuple[str, ...]
    slots: tuple[LoaderSlotSpec, ...]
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


def _extract_manifest_slots(doc: Mapping[str, object]) -> tuple[list[str], list[dict[str, object]] | None]:
    """Extract slot names and optional structured slot dicts from v2 ('slots') or v1 ('hook_slots')."""
    raw_slots = doc.get("slots") if "slots" in doc else doc.get("hook_slots")
    if not isinstance(raw_slots, list) or len(raw_slots) == 0:
        raise ValueError("Loader manifest 'slots' / 'hook_slots' must be a non-empty list")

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
                raise ValueError(f"Loader manifest slots[{idx}] must be an object (mixed slot types forbidden)")
            sname = item.get("name")
            if not isinstance(sname, str) or not sname.strip():
                raise ValueError(f"Loader manifest slots[{idx}] missing valid 'name'")
            names.append(sname)
            structured.append(item)
        return names, structured

    raise ValueError(f"Loader manifest slots[0] has unsupported type: {type(first).__name__}")


def _validate_structured_v2_slots(
    doc: Mapping[str, object],
    *,
    expected_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    required_slots: Iterable[str] | None = None,
) -> tuple[tuple[str, ...], int, int]:
    """Strictly validate v2 structured `slots`, `slot_count`, `slot_valid_mask`, and every physical site."""
    got_names, structured = _extract_manifest_slots(doc)
    if structured is None:
        raise ValueError("Loader v2 manifest must provide structured 'slots' list (flat string list rejected)")

    expected_names = [s.name for s in expected_slots]
    expected_set = set(expected_names)
    expected_valid_mask = compute_slot_valid_mask(expected_slots)
    expected_before_only_mask = compute_before_only_mask(expected_slots)

    declared_count = doc.get("slot_count")
    if isinstance(declared_count, bool) or not isinstance(declared_count, int):
        raise ValueError(f"Loader manifest 'slot_count' must be an integer, got {declared_count!r}")
    if declared_count <= 0 or declared_count > LOADER_MAX_SLOTS:
        raise ValueError(f"Loader manifest 'slot_count' out of range: {declared_count}")
    if declared_count != len(got_names) or declared_count != len(expected_slots):
        raise ValueError(
            f"Loader manifest slot_count mismatch: declared={declared_count}, list={len(got_names)}, "
            f"expected={len(expected_slots)}"
        )

    if "slot_valid_mask" not in doc:
        raise ValueError("Loader v2 manifest missing required 'slot_valid_mask'")
    got_valid_mask = _parse_uint(doc["slot_valid_mask"], "slot_valid_mask")
    if got_valid_mask != expected_valid_mask:
        raise ValueError(
            f"Loader manifest slot_valid_mask mismatch: got {got_valid_mask:#018x}, "
            f"expected {expected_valid_mask:#018x}"
        )

    got_before_only_mask = expected_before_only_mask
    if "before_only_mask" in doc:
        got_before_only_mask = _parse_uint(doc["before_only_mask"], "before_only_mask")
        if got_before_only_mask != expected_before_only_mask:
            raise ValueError(
                f"Loader manifest before_only_mask mismatch: got {got_before_only_mask:#018x}, "
                f"expected {expected_before_only_mask:#018x}"
            )

    seen_names: set[str] = set()
    dups: list[str] = []
    for sname in got_names:
        if sname in seen_names and sname not in dups:
            dups.append(sname)
        seen_names.add(sname)
    if dups:
        raise ValueError(f"Loader manifest has duplicate hook slot(s): {', '.join(dups)}")

    unknown = [sname for sname in got_names if sname not in expected_set]
    if unknown:
        raise ValueError(f"Loader manifest has unknown hook slot(s): {', '.join(unknown[:8])}")

    if got_names != expected_names:
        for idx, (got_n, exp_n) in enumerate(zip(got_names, expected_names)):
            if got_n != exp_n:
                raise ValueError(
                    f"Loader manifest slots order mismatch at index #{idx}: "
                    f"manifest has '{got_n}', expected '{exp_n}'"
                )

    seen_ids: set[int] = set()
    seen_vas: set[int] = set()
    for idx, (entry, exp) in enumerate(zip(structured, expected_slots)):
        eid = entry.get("id")
        if isinstance(eid, bool) or not isinstance(eid, int) or eid != exp.id:
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') id mismatch: got {eid!r}, expected {exp.id}"
            )
        if eid in seen_ids:
            raise ValueError(f"Duplicate slot id {eid} in manifest")
        seen_ids.add(eid)

        if entry.get("mode") != exp.mode:
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') mode mismatch: got {entry.get('mode')!r}, expected {exp.mode!r}"
            )
        if entry.get("tramp_kind") != exp.tramp_kind:
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') tramp_kind mismatch: "
                f"got {entry.get('tramp_kind')!r}, expected {exp.tramp_kind!r}"
            )
        if "tramp_sym" in entry and entry.get("tramp_sym") != exp.tramp_sym:
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') tramp_sym mismatch: "
                f"got {entry.get('tramp_sym')!r}, expected {exp.tramp_sym!r}"
            )
        if entry.get("orig_sym") != exp.orig_sym:
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') orig_sym mismatch: "
                f"got {entry.get('orig_sym')!r}, expected {exp.orig_sym!r}"
            )
        if "orig_callee" in entry:
            oc = _parse_uint(entry["orig_callee"], f"slots[{idx}].orig_callee")
            if oc != exp.orig_callee:
                raise ValueError(
                    f"Loader manifest slots[{idx}] ('{exp.name}') orig_callee mismatch: "
                    f"got {oc:#x}, expected {exp.orig_callee:#x}"
                )
        if exp.tramp_kind == "cond_skip":
            assert exp.skip_va is not None and exp.orig_insn is not None and exp.skip_sym is not None
            if entry.get("skip_sym") != exp.skip_sym:
                raise ValueError(f"Loader manifest slots[{idx}] ('{exp.name}') skip_sym mismatch")
            sv = _parse_uint(entry.get("skip_va"), f"slots[{idx}].skip_va")
            if sv != exp.skip_va:
                raise ValueError(f"Loader manifest slots[{idx}] ('{exp.name}') skip_va mismatch")
            oi = _parse_uint(entry.get("orig_insn"), f"slots[{idx}].orig_insn")
            if oi != exp.orig_insn:
                raise ValueError(f"Loader manifest slots[{idx}] ('{exp.name}') orig_insn mismatch")

        raw_sites = entry.get("sites")
        if not isinstance(raw_sites, list) or len(raw_sites) != len(exp.sites):
            raise ValueError(
                f"Loader manifest slots[{idx}] ('{exp.name}') sites count mismatch: "
                f"got {len(raw_sites) if isinstance(raw_sites, list) else raw_sites!r}, expected {len(exp.sites)}"
            )
        for sidx, (gs, es) in enumerate(zip(raw_sites, exp.sites)):
            if not isinstance(gs, dict):
                raise ValueError(f"Loader manifest slots[{idx}].sites[{sidx}] must be an object")
            if gs.get("hook_name") != es.hook_name:
                raise ValueError(
                    f"Loader manifest slots[{idx}].sites[{sidx}] hook_name mismatch: "
                    f"got {gs.get('hook_name')!r}, expected {es.hook_name!r}"
                )
            cva = _parse_uint(gs.get("call_va"), f"slots[{idx}].sites[{sidx}].call_va")
            if cva != es.call_va:
                raise ValueError(
                    f"Loader manifest slots[{idx}].sites[{sidx}] call_va mismatch: "
                    f"got {cva:#x}, expected {es.call_va:#x}"
                )
            if cva in seen_vas:
                raise ValueError(f"Duplicate physical call_va {cva:#x} in loader manifest")
            seen_vas.add(cva)
            sc = _parse_uint(gs.get("orig_callee"), f"slots[{idx}].sites[{sidx}].orig_callee")
            if sc != es.orig_callee:
                raise ValueError(
                    f"Loader manifest slots[{idx}].sites[{sidx}] orig_callee mismatch: "
                    f"got {sc:#x}, expected {es.orig_callee:#x}"
                )
            if gs.get("kind") != es.kind:
                raise ValueError(
                    f"Loader manifest slots[{idx}].sites[{sidx}] kind mismatch: "
                    f"got {gs.get('kind')!r}, expected {es.kind!r}"
                )
            if es.kind == "b_cond_skip":
                assert es.skip_va is not None and es.orig_insn is not None
                gsv = _parse_uint(gs.get("skip_va"), f"slots[{idx}].sites[{sidx}].skip_va")
                goi = _parse_uint(gs.get("orig_insn"), f"slots[{idx}].sites[{sidx}].orig_insn")
                if gsv != es.skip_va or goi != es.orig_insn:
                    raise ValueError(
                        f"Loader manifest slots[{idx}].sites[{sidx}] b_cond_skip skip_va/orig_insn mismatch"
                    )

    if required_slots is not None:
        missing_req = [s for s in required_slots if s not in seen_names]
        if missing_req:
            raise ValueError(f"Loader manifest missing required hook slot(s): {', '.join(missing_req)}")

    return tuple(got_names), got_valid_mask, got_before_only_mask


def _verify_companion_loader_artifacts(
    manifest_path: Path,
    *,
    abi_version: int,
    api_size: int,
    loader_id: int,
    pre_backfill_sha256: str,
    post_backfill_main_sha256: str | None,
    load_va: int,
    hook_slots: tuple[str, ...],
    symbols: dict[str, int],
    expected_slots: tuple[LoaderSlotSpec, ...],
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
        b_hash = build_doc.get("pre_backfill_sha256", build_doc.get("loader_hash"))
        if b_hash != pre_backfill_sha256:
            raise ValueError("Companion manifest.json pre_backfill_sha256 disagrees with loader_manifest.json")
        if "slots" in build_doc or "hook_slots" in build_doc:
            b_names, _ = _extract_manifest_slots(build_doc)
            if tuple(b_names) != hook_slots:
                raise ValueError("Companion manifest.json slots disagrees with loader_manifest.json")
        b_syms = build_doc.get("symbols") or build_doc.get("loader_symbols")
        if isinstance(b_syms, dict):
            for k, v in b_syms.items():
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

    if post_backfill_main_sha256 is not None and main_sha != post_backfill_main_sha256:
        raise ValueError(
            f"Companion loader MAIN SHA-256 ({main_sha[:12]}) does not match manifest "
            f"post_backfill_main_sha256 ({post_backfill_main_sha256[:12]})"
        )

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

    # Verify EVERY physical site across all 38 logical slots (73 physical sites)
    for slot in expected_slots:
        tsym = slot.tramp_sym
        tramp_va = symbols[tsym]
        for site in slot.sites:
            exp_insn = branch(site.call_va, tramp_va, link=site.link)
            c_off = va_to_offset(site.call_va)
            if raw_main[c_off : c_off + 4] != exp_insn:
                raise ValueError(
                    f"Companion loader MAIN slot '{slot.name}' site '{site.hook_name}' at "
                    f"{site.call_va:#x} does not branch to {tsym} ({tramp_va:#x})"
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
            calc_hash, calc_crc = compute_loader_abi_hash(
                bytes(blob_pre),
                abi_version=abi_version,
                hook_slots=expected_slots,
                api_size=api_size,
            )
            calc_id = 1 if calc_crc == 0 else calc_crc
            if calc_hash != pre_backfill_sha256 or calc_id != loader_id:
                raise ValueError(
                    f"Companion loader MAIN cave digest mismatch: computed id={calc_id:#010x} "
                    f"hash={calc_hash[:12]}, manifest has id={loader_id:#010x} hash={pre_backfill_sha256[:12]}"
                )
        return "manifest+loader_main+build_manifest", True, main_sha

    return "manifest+loader_main", True, main_sha


def verify_loader_manifest(
    loader_manifest_path: Path | str,
    *,
    expected_abi: int = LOADER_ABI_VERSION,
    expected_target: str = LOADER_TARGET,
    expected_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    expected_api_size: int = LOADER_API_STRUCT_SIZE,
    required_slots: Iterable[str] | None = None,
    required_symbols: Iterable[str] | None = None,
    verify_companion: bool = True,
    loader_main_path: Path | str | None = None,
) -> ValidatedLoaderManifest:
    """Strictly validate a resident Loader v2 manifest before building/pairing `Z52/WL.PATCH`."""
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

    # 1. ABI version (checked early so v1/v2 mismatch yields an unmistakable ABI error)
    if "abi_version" not in doc:
        raise ValueError("Loader manifest missing required 'abi_version'")
    abi_val = doc["abi_version"]
    if isinstance(abi_val, bool) or not isinstance(abi_val, int):
        raise ValueError(f"Loader manifest 'abi_version' must be an integer, got {abi_val!r}")
    if abi_val != expected_abi:
        raise ValueError(
            f"Loader manifest ABI version mismatch: manifest has v{abi_val}, expected v{expected_abi} "
            "(strict v1/v2 mutual rejection; reflash matching eg2270_loader.bi)"
        )

    # 2. Schema version (must be 2 for Loader v2)
    sv = doc.get("schema_version")
    if isinstance(sv, bool) or not isinstance(sv, int) or sv != LOADER_MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported loader manifest schema_version: {sv!r} (expected {LOADER_MANIFEST_SCHEMA_VERSION})"
        )
    schema_version = sv

    # 3. Target (required in v2)
    raw_target = doc.get("target")
    if not isinstance(raw_target, str) or raw_target != expected_target:
        raise ValueError(
            f"Loader manifest target mismatch: got {raw_target!r}, expected {expected_target!r}"
        )
    target = raw_target

    # 4. API struct size (required in v2)
    if "api_size" not in doc:
        raise ValueError("Loader v2 manifest missing required 'api_size'")
    api_size = _parse_uint(doc["api_size"], "api_size")
    if api_size != expected_api_size:
        raise ValueError(
            f"Loader manifest api_size mismatch: got {api_size}, expected {expected_api_size}"
        )

    # 5. Non-zero uint32 loader_id (required)
    if "loader_id" not in doc:
        raise ValueError("Loader manifest missing required 'loader_id'")
    loader_id = _parse_uint(doc["loader_id"], "loader_id")
    if loader_id == 0 or loader_id > 0xFFFFFFFF:
        raise ValueError(
            f"Loader manifest 'loader_id' must be a non-zero uint32 (1..0xFFFFFFFF), got {loader_id:#x}"
        )

    # 6. Pre-backfill SHA-256 / CRC32 and optional post-backfill MAIN SHA-256
    pre_sha = doc.get("pre_backfill_sha256")
    if not _is_sha256_hex(pre_sha):
        raise ValueError(f"Loader manifest 'pre_backfill_sha256' must be a 64-char hex SHA-256, got {pre_sha!r}")
    assert isinstance(pre_sha, str)

    loader_hash = doc.get("loader_hash", pre_sha)
    if not _is_sha256_hex(loader_hash) or loader_hash != pre_sha:
        raise ValueError("Loader manifest 'loader_hash' disagrees with 'pre_backfill_sha256'")
    assert isinstance(loader_hash, str)

    if "pre_backfill_crc32" not in doc:
        raise ValueError("Loader v2 manifest missing required 'pre_backfill_crc32'")
    pre_crc32 = _parse_uint(doc["pre_backfill_crc32"], "pre_backfill_crc32")
    if pre_crc32 > 0xFFFFFFFF:
        raise ValueError(f"Loader manifest 'pre_backfill_crc32' out of uint32 range: {pre_crc32:#x}")
    expected_lid_from_crc = 1 if pre_crc32 == 0 else pre_crc32
    if loader_id != expected_lid_from_crc:
        raise ValueError(
            f"Loader manifest loader_id ({loader_id:#010x}) disagrees with pre_backfill_crc32 ({pre_crc32:#010x})"
        )

    post_main_sha: str | None = None
    if "post_backfill_main_sha256" in doc and doc["post_backfill_main_sha256"] is not None:
        raw_post = doc["post_backfill_main_sha256"]
        if not _is_sha256_hex(raw_post):
            raise ValueError(
                f"Loader manifest 'post_backfill_main_sha256' must be a 64-char hex SHA-256, got {raw_post!r}"
            )
        assert isinstance(raw_post, str)
        post_main_sha = raw_post

    # 7. Memory layout & size bounds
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

    if "state_ram_va" not in doc:
        raise ValueError("Loader v2 manifest missing required 'state_ram_va'")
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

    # 8. Structured v2 logical slots, valid mask, and physical sites
    hook_slots, slot_valid_mask, before_only_mask = _validate_structured_v2_slots(
        doc,
        expected_slots=expected_slots,
        required_slots=required_slots,
    )

    # 9. Exported symbols ('symbols' required in v2; also accepts 'loader_symbols' if equal)
    raw_syms = doc.get("symbols")
    raw_lsyms = doc.get("loader_symbols")
    if raw_syms is None and raw_lsyms is None:
        raise ValueError("Loader manifest missing required 'symbols' dictionary")
    merged_raw_syms: dict[str, object] = {}
    for field_name, mapping in (("symbols", raw_syms), ("loader_symbols", raw_lsyms)):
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
                    f"Loader manifest symbol '{sym_name}' conflicts between symbols and loader_symbols"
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
        if slot.tramp_sym not in needed_syms:
            needed_syms.append(slot.tramp_sym)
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

    # 10. Optional cross-check against companion eg2270_loader.bi and manifest.json
    baseline_source = "manifest_only"
    verified_loader_main = False
    loader_main_sha256: str | None = None
    if verify_companion:
        baseline_source, verified_loader_main, loader_main_sha256 = _verify_companion_loader_artifacts(
            path,
            abi_version=abi_val,
            api_size=api_size,
            loader_id=loader_id,
            pre_backfill_sha256=pre_sha,
            post_backfill_main_sha256=post_main_sha,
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
        api_size=api_size,
        loader_id=loader_id,
        loader_hash=loader_hash,
        pre_backfill_sha256=pre_sha,
        pre_backfill_crc32=pre_crc32,
        post_backfill_main_sha256=post_main_sha,
        slot_count=len(hook_slots),
        slot_valid_mask=slot_valid_mask,
        before_only_mask=before_only_mask,
        load_va=load_va,
        code_max=code_max,
        data_va=data_va,
        data_max=data_max,
        state_ram_va=state_ram_va,
        loader_ram_va=loader_ram_va,
        hook_slots=hook_slots,
        slots=expected_slots,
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
    hook_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    api_size: int = LOADER_API_STRUCT_SIZE,
    target: str = LOADER_TARGET,
) -> tuple[str, int]:
    """Return (pre_backfill_sha256, pre_backfill_crc32) for the resident loader ABI + binary."""
    valid_mask = compute_slot_valid_mask(hook_slots)
    before_only_mask = compute_before_only_mask(hook_slots)
    meta = json.dumps(
        {
            "target": target,
            "abi_version": abi_version,
            "api_size": api_size,
            "slot_valid_mask": f"{valid_mask:#018x}",
            "before_only_mask": f"{before_only_mask:#018x}",
            "slots": [s.to_manifest_dict() for s in hook_slots],
        },
        sort_keys=True,
    ).encode("utf-8")
    h = hashlib.sha256()
    h.update(meta)
    h.update(loader_bytes)
    sha_hex = h.hexdigest()
    crc32_val = binascii.crc32(meta + loader_bytes) & 0xFFFFFFFF
    return sha_hex, crc32_val


def write_loader_manifest(
    manifest_path: Path,
    *,
    loader_hash: str,
    loader_id: int,
    abi_version: int = LOADER_ABI_VERSION,
    api_size: int = LOADER_API_STRUCT_SIZE,
    hook_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    target: str = LOADER_TARGET,
    state_ram_va: int = STATE_RAM_VA,
    loader_ram_va: int = LOADER_RAM_VA,
    loader_symbols: dict[str, str] | dict[str, int] | None = None,
    pre_backfill_crc32: int | None = None,
    post_backfill_main_sha256: str | None = None,
) -> dict[str, object]:
    """Persist structured Loader v2 manifest so future builds know if reflash is needed."""
    valid_mask = compute_slot_valid_mask(hook_slots)
    before_only_mask = compute_before_only_mask(hook_slots)
    crc_val = loader_id if pre_backfill_crc32 is None else pre_backfill_crc32
    doc: dict[str, object] = {
        "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
        "target": target,
        "abi_version": abi_version,
        "api_size": api_size,
        "loader_id": f"{loader_id:#010x}",
        "loader_hash": loader_hash,
        "pre_backfill_sha256": loader_hash,
        "pre_backfill_crc32": f"{crc_val:#010x}",
        "post_backfill_main_sha256": post_backfill_main_sha256,
        "slot_count": len(hook_slots),
        "max_slots": LOADER_MAX_SLOTS,
        "physical_site_count": sum(len(s.sites) for s in hook_slots),
        "slot_valid_mask": f"{valid_mask:#018x}",
        "before_only_mask": f"{before_only_mask:#018x}",
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "state_ram_va": f"{state_ram_va:#012x}",
        "loader_ram_va": f"{loader_ram_va:#012x}",
        "slots": [s.to_manifest_dict() for s in hook_slots],
    }
    if loader_symbols is not None:
        doc["symbols"] = {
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
    current_api_size: int = LOADER_API_STRUCT_SIZE,
    expected_target: str = LOADER_TARGET,
    expected_slots: tuple[LoaderSlotSpec, ...] = LOADER_HOOK_SLOTS,
    required_slots: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Compare current Loader v2 ABI/hash/structured-slots against a flashed loader manifest.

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

    if doc.get("schema_version") != LOADER_MANIFEST_SCHEMA_VERSION:
        reasons.append(
            f"manifest schema changed ({doc.get('schema_version')!r} -> {LOADER_MANIFEST_SCHEMA_VERSION})"
        )

    if doc.get("api_size") != current_api_size:
        reasons.append(f"api_size changed ({doc.get('api_size')!r} -> {current_api_size})")

    try:
        prev_lid = _parse_uint(doc.get("loader_id"), "loader_id")
        if prev_lid == 0 or prev_lid > 0xFFFFFFFF:
            reasons.append(f"invalid loader_id ({prev_lid:#x})")
    except ValueError as exc:
        reasons.append(str(exc))

    prev_hash = str(doc.get("pre_backfill_sha256", doc.get("loader_hash", "")))
    if prev_hash != current_loader_hash:
        reasons.append(f"loader hash changed ({prev_hash[:12]} -> {current_loader_hash[:12]})")

    prev_slot_set: set[str] = set()
    try:
        slot_names, _vm, _bom = _validate_structured_v2_slots(
            doc,
            expected_slots=expected_slots,
            required_slots=None,
        )
        prev_slot_set = set(slot_names)
    except ValueError as exc:
        reasons.append(str(exc))
        try:
            raw_names, _ = _extract_manifest_slots(doc)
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

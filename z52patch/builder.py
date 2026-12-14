"""Modular patch builder, allocators, and Feature framework for Z5 II C1.20."""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

from firmware.z52_c120.symbols import (
    CAVE_CODE_LIMIT,
    CAVE_CODE_START,
    CORE_RAM_SIZE,
    FW_DATA,
    FW_FUNCS,
    LOADER_BOUNDARY_VA,
    STATE_RAM_CODE_VA,
    STATE_RAM_SIZE,
    STATE_RAM_VA,
)

from .hooks import HookSpec, generate_hooks_source
from .image import Image, ROOT, branch, movk, movz, require, sha
from .linker import compile_and_link
from .menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_MAX_OPTIONS,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_SUB_OPT_BASE,
    MENU_SLOT_SUB_TITLE,
    MENU_TARGET_META,
    MENU_VALID_TARGETS,
    MenuItemSpec,
    generate_menu_tables_header,
)
from .package import Z52Package
from .verify import verify_package_pair


class CaveAllocator:
    """Sequential, aligned, bounds-checked allocator inside cave_primary."""

    def __init__(self, start_va: int = CAVE_CODE_START, limit_va: int = CAVE_CODE_LIMIT) -> None:
        self.start_va = start_va
        self.cursor = start_va
        self.limit_va = limit_va
        self.allocations: list[dict] = []

    def reserve(self, size: int, purpose: str, align: int = 64) -> int:
        require(size > 0 and align > 0 and (align & (align - 1)) == 0, "Invalid cave allocation")
        va = (self.cursor + align - 1) & ~(align - 1)
        require(va + size <= self.limit_va, f"Cave exhausted allocating {size}B for {purpose}")
        self.cursor = va + size
        self.allocations.append({"va": hex(va), "size": size, "purpose": purpose})
        return va

    @property
    def used_bytes(self) -> int:
        return self.cursor - self.start_va


class RamAllocator:
    """Sequential, aligned, bounds-checked allocator inside the feature arena of RW state RAM."""

    def __init__(
        self,
        start_va: int = STATE_RAM_VA + CORE_RAM_SIZE,
        limit_va: int = STATE_RAM_VA + STATE_RAM_SIZE,
    ) -> None:
        self.start_va = start_va
        self.cursor = start_va
        self.limit_va = limit_va
        self.slots: dict[str, dict] = {}

    def reserve(self, name: str, size: int, align: int = 64) -> int:
        require(name not in self.slots, f"Duplicate RAM slot: {name}")
        require(size > 0 and align > 0 and (align & (align - 1)) == 0, "Invalid RAM allocation")
        va = (self.cursor + align - 1) & ~(align - 1)
        require(va + size <= self.limit_va, f"State RAM exhausted allocating {size}B for {name}")
        self.cursor = va + size
        self.slots[name] = {
            "va": va,
            "va_hex": hex(va),
            "offset": va - STATE_RAM_VA,
            "size": size,
        }
        return va

    @property
    def used_bytes(self) -> int:
        return self.cursor - self.start_va


@dataclass
class BuildContext:
    """Shared context passed to features during header generation and hook application."""

    builder: PatchBuilder
    gen_dir: Path
    enabled_features: tuple[str, ...]
    ram_slots: dict[str, dict] = field(default_factory=dict)
    menu_items: list[dict] = field(default_factory=list)
    hook_chains: list[dict] = field(default_factory=list)
    symbols: dict[str, int] = field(default_factory=dict)


class Feature:
    """Base class for self-contained firmware patch features."""

    name: str = ""
    domain: str = "core"
    description: str = ""
    requires: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    c_sources: tuple[Path, ...] = ()
    include_dirs: tuple[Path, ...] = ()
    tick_fn: str | None = None
    ram_bytes: int = 0
    ram_align: int = 64

    def menu_items(self) -> list[MenuItemSpec]:
        return []

    def hooks(self) -> list[HookSpec]:
        return []

    def generate_headers(self, ctx: BuildContext) -> None:
        return None

    def apply_hooks(self, ctx: BuildContext) -> None:
        return None


class PatchBuilder:
    """High-level builder combining checked Image edits, C compilation, features, and verification."""

    def __init__(
        self,
        stock_path: Path | None = None,
        aes_path: Path | None = None,
        salt_path: Path | None = None,
    ) -> None:
        self.stock_path = stock_path or (ROOT / "origin_bin" / "Z5_2_0120.bin")
        self.aes_path = aes_path or (ROOT / "keys_backup" / "z52_aes_48b.bin")
        self.salt_path = salt_path or (ROOT / "keys_backup" / "z52_sha1_salt_8b.bin")

        self.stock_raw = self.stock_path.read_bytes()
        self.aes_48b = self.aes_path.read_bytes()
        self.salt_8b = self.salt_path.read_bytes()

        self.pkg = Z52Package(self.stock_raw, self.aes_48b, self.salt_8b)
        self.img = Image(self.pkg.eg_payload)
        self.cave = CaveAllocator()
        self.ram = RamAllocator()
        self.symbols: dict[str, int] = dict(FW_FUNCS)
        self.modules: list[dict] = []
        self._loader_extended = False

    def ensure_loader_boundary(self) -> None:
        """Extend the cold-boot .text copy boundary to CAVE_CODE_LIMIT (0x40BF0000).

        Leaving 0x40BF0000..0x40C00000 outside the copy range ensures the cold-boot
        copy loop never overwrites our 64 KB RW state RAM alias at 0x0A165F0000.
        """
        if self._loader_extended:
            return
        self.img.put(
            LOADER_BOUNDARY_VA,
            movz(8, 0x0000) + movk(8, 0x40BF, 16),
            "extend .text copy boundary to 0x40BF0000 (covers cave_primary code, preserves state RAM)",
            expected=movz(8, 0x3458) + movk(8, 0x408D, 16),
        )
        self._loader_extended = True

    def inject_c(
        self,
        sources: Path | list[Path],
        purpose: str,
        *,
        entry: str | None = None,
        external_symbols: dict[str, int] | None = None,
        include_dirs: list[Path] | None = None,
        align: int = 64,
        extra_flags: list[str] | None = None,
    ) -> dict[str, int]:
        """Compile C source(s), link at next cave slot, inject with zero-check, and export symbols."""
        self.ensure_loader_boundary()
        va = (self.cave.cursor + align - 1) & ~(align - 1)
        merged_syms = dict(self.symbols)
        if external_symbols:
            merged_syms.update(external_symbols)

        blob, exported, relocs = compile_and_link(
            sources,
            cave_va=va,
            limit_va=self.cave.limit_va,
            entry=entry,
            external_symbols=merged_syms,
            include_dirs=include_dirs,
            extra_flags=extra_flags,
        )
        alloc_va = self.cave.reserve(len(blob), purpose, align=align)
        require(alloc_va == va, "Cave allocator alignment mismatch")
        self.img.put(va, blob, purpose, zero=True)
        self.symbols.update(exported)
        self.modules.append(
            {
                "purpose": purpose,
                "va": hex(va),
                "bytes": len(blob),
                "entry": hex(exported[entry]) if entry else None,
                "relocations": len(relocs),
                "symbols": {k: hex(v) for k, v in sorted(exported.items())},
            }
        )
        return exported

    def hook_bl(self, call_va: int, orig_target_va: int, new_target_va: int, purpose: str) -> None:
        """Replace a verified BL instruction with a BL to our cave trampoline."""
        self.img.put(
            call_va,
            branch(call_va, new_target_va, link=True),
            purpose,
            expected=branch(call_va, orig_target_va, link=True),
        )

    def put_u64(self, va: int, val: int, purpose: str, *, expected: int | None = None) -> None:
        self.img.put(
            va,
            struct.pack("<Q", val),
            purpose,
            expected=struct.pack("<Q", expected) if expected is not None else None,
        )

    def put_u16(self, va: int, val: int, purpose: str, *, expected: int | None = None) -> None:
        self.img.put(
            va,
            struct.pack("<H", val),
            purpose,
            expected=struct.pack("<H", expected) if expected is not None else None,
        )

    def build_features(
        self,
        features: list[Feature],
        out_dir: Path,
        name: str,
        *,
        new_eg_name: str | None = None,
        do_not_flash_suffix: bool = True,
        dry_run: bool = False,
    ) -> dict:
        """Compile, link, hook, repack, and verify a resolved list of Feature instances."""
        gen_dir = out_dir / "gen"
        gen_dir.mkdir(parents=True, exist_ok=True)
        runtime_dir = ROOT / "runtime"
        sdk_dir = ROOT / "firmware" / "z52_c120"

        # 1. Allocate non-overlapping feature state RAM slices and emit z52_ram_slots.h
        ram_lines = [
            "/* Auto-generated feature state RAM slots. Do not edit. */",
            "#ifndef Z52_RAM_SLOTS_H",
            "#define Z52_RAM_SLOTS_H",
        ]
        for feat in features:
            if feat.ram_bytes > 0:
                va = self.ram.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)
                macro = feat.name.upper()
                ram_lines.append(f"#define Z52_RAM_{macro}_VA   {va:#x}ULL")
                ram_lines.append(f"#define Z52_RAM_{macro}_SIZE {feat.ram_bytes:#x}u")
        ram_lines.append("#endif /* Z52_RAM_SLOTS_H */")
        (gen_dir / "z52_ram_slots.h").write_text("\n".join(ram_lines) + "\n", encoding="utf-8")

        ctx = BuildContext(
            builder=self,
            gen_dir=gen_dir,
            enabled_features=tuple(f.name for f in features),
            ram_slots=dict(self.ram.slots),
        )

        # 2. Collect menu items, shared hook specs, tick handlers, and C sources
        menu_specs: list[MenuItemSpec] = []
        hook_specs: list[HookSpec] = []
        tick_fns: list[str] = []
        c_sources: list[Path] = []
        inc_dirs: list[Path] = [sdk_dir, runtime_dir, gen_dir]

        for feat in features:
            menu_specs.extend(feat.menu_items())
            hook_specs.extend(feat.hooks())
            if feat.tick_fn:
                tick_fns.append(feat.tick_fn)
            for src in feat.c_sources:
                if src not in c_sources:
                    c_sources.append(src)
            for inc in feat.include_dirs:
                if inc not in inc_dirs:
                    inc_dirs.append(inc)

        # Generate z52_dispatch.c if gate runtime is present
        has_gate = any(f.name == "gate" for f in features)
        if has_gate:
            disp_lines = [
                "/* Auto-generated periodic tick dispatcher. Do not edit. */",
                *[f"extern void {fn}(void);" for fn in tick_fns],
                "void z52_modules_tick(void) {",
                *[f"    {fn}();" for fn in tick_fns],
                "}",
            ]
            disp_c = gen_dir / "z52_dispatch.c"
            disp_c.write_text("\n".join(disp_lines) + "\n", encoding="utf-8")
            c_sources.append(disp_c)

        # Generate shared BL hook chains (gen/z52_hooks.c) if any feature subscribed
        hook_ext_syms: dict[str, int] = {}
        if hook_specs:
            hooks_c = gen_dir / "z52_hooks.c"
            ctx.hook_chains = generate_hooks_source(hook_specs, hooks_c)
            c_sources.append(hooks_c)
            for rec in ctx.hook_chains:
                hook_ext_syms[rec["orig_sym"]] = rec["orig_callee"]

        # Generate native Video Recording Menu tables & include z52_menu_kit.c if needed
        if menu_specs:
            ctx.menu_items = generate_menu_tables_header(self.img, menu_specs, gen_dir / "z52_menu_gen.h")
            menu_kit_c = runtime_dir / "z52_menu_kit.c"
            if menu_kit_c not in c_sources:
                c_sources.append(menu_kit_c)

        # 3. Run per-feature build-time header generators (e.g. LUT math tables)
        for feat in features:
            feat.generate_headers(ctx)

        # 4. Compile & link all enabled C sources in one pass
        if c_sources:
            entry = "z52_gate_periodic_trampoline" if has_gate else None
            exported = self.inject_c(
                c_sources,
                f"z52 runtime bundle ({', '.join(ctx.enabled_features)})",
                entry=entry,
                external_symbols=hook_ext_syms or None,
                include_dirs=inc_dirs,
            )
            ctx.symbols = exported

        # 5. Install Multi-Menu (Photo / Video / Setup) .data descriptor hooks if any menu item exists
        if menu_specs:
            counts_by_target = {t: 0 for t in MENU_VALID_TARGETS}
            for spec in menu_specs:
                counts_by_target[spec.target] += 1

            for target in MENU_VALID_TARGETS:
                added = counts_by_target[target]
                if added == 0:
                    continue
                meta = MENU_TARGET_META[target]
                total_rows = meta["stock_count"] + added
                self.put_u64(
                    meta["rows_ptr_va"],
                    ctx.symbols[meta["rows_sym"]],
                    f"{target} menu rows pointer -> {meta['rows_sym']} ({total_rows} rows)",
                    expected=meta["stock_rows"],
                )
                self.put_u64(
                    meta["events_ptr_va"],
                    ctx.symbols[meta["events_sym"]],
                    f"{target} menu events pointer -> {meta['events_sym']} ({total_rows} rows)",
                    expected=meta["stock_events"],
                )
                self.put_u16(
                    meta["count_va"],
                    total_rows,
                    f"{target} menu row count: {meta['stock_count']} -> {total_rows}",
                    expected=meta["stock_count"],
                )
                self.put_u64(
                    meta["entry_ptr_va"],
                    ctx.symbols[meta["hook_entry_sym"]],
                    f"{target} menu entry handler -> {meta['hook_entry_sym']}",
                    expected=FW_FUNCS[meta["fw_entry_key"]],
                )
                self.put_u64(
                    meta["refresh_ptr_va"],
                    ctx.symbols[meta["hook_refresh_sym"]],
                    f"{target} menu refresh handler -> {meta['hook_refresh_sym']}",
                    expected=FW_FUNCS[meta["fw_refresh_key"]],
                )

            self.put_u64(
                FW_DATA.SUB_ENTRY_PTR_VA,
                ctx.symbols["z52_menu_sub_entry"],
                "sub-page 0x114 entry handler -> z52_menu_sub_entry",
                expected=FW_FUNCS["fw_sub_entry"],
            )

        # 6. Install build-time shared BL hook trampolines
        for rec in ctx.hook_chains:
            fn_names = [h["fn"] for h in rec["before"] + rec["after"]]
            self.hook_bl(
                rec["target_va"],
                rec["orig_callee"],
                ctx.symbols[rec["trampoline_sym"]],
                f"shared BL hook {rec['target_va_hex']} -> {rec['trampoline_sym']} ({', '.join(fn_names)})",
            )

        # 7. Apply per-feature binary hooks
        for feat in features:
            feat.apply_hooks(ctx)

        if dry_run:
            self.img.finalize()
            return {
                "name": name,
                "dry_run": True,
                "features": list(ctx.enabled_features),
                "cave_used_bytes": self.cave.used_bytes,
                "ram_used_bytes": CORE_RAM_SIZE + self.ram.used_bytes,
                "ram_slots": self.ram.slots,
                "menu_items": ctx.menu_items,
                "hook_chains": ctx.hook_chains,
                "edit_count": len(self.img.edits),
            }

        return self.build_and_verify(
            out_dir,
            name=name,
            new_eg_name=new_eg_name,
            do_not_flash_suffix=do_not_flash_suffix,
            extra_manifest={
                "features": list(ctx.enabled_features),
                "ram_used_bytes": CORE_RAM_SIZE + self.ram.used_bytes,
                "ram_slots": self.ram.slots,
                "menu_items": ctx.menu_items,
                "hook_chains": ctx.hook_chains,
            },
        )

    def build_and_verify(
        self,
        out_dir: Path,
        name: str,
        *,
        new_eg_name: str | None = None,
        do_not_flash_suffix: bool = True,
        extra_manifest: dict | None = None,
    ) -> dict:
        """Finalize MAIN image, repack encrypted firmware, run independent verifier, and write manifest."""
        out_dir.mkdir(parents=True, exist_ok=True)
        patched_main = self.img.finalize()

        eg_out = out_dir / f"eg2270_{name}.bi"
        eg_out.write_bytes(patched_main)

        patched_raw = self.pkg.replace_main(patched_main, new_eg_name=new_eg_name)
        pkg_suffix = ".DO_NOT_FLASH" if do_not_flash_suffix else ""
        pkg_out = out_dir / f"Z5_2_0120_{name}.bin{pkg_suffix}"
        pkg_out.write_bytes(patched_raw)

        allowed = [(e["offset"], e["offset"] + e["bytes"]) for e in self.img.edits]
        verify_report = verify_package_pair(
            self.stock_raw,
            patched_raw,
            self.aes_48b,
            self.salt_8b,
            allowed_main_ranges=allowed,
            expected_eg_name=new_eg_name,
        )

        manifest = {
            "name": name,
            "target": "Nikon Z5 II C1.20",
            "eg_output": str(eg_out),
            "eg_sha256": sha(patched_main),
            "package_output": str(pkg_out),
            "package_sha256": sha(patched_raw),
            "cave_used_bytes": self.cave.used_bytes,
            "state_ram_va": hex(STATE_RAM_VA),
            "state_ram_size": STATE_RAM_SIZE,
            **(extra_manifest or {}),
            "modules": self.modules,
            "edits": self.img.edits,
            "verification": verify_report,
        }
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest

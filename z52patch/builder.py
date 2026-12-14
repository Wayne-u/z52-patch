"""Modular patch builder & code-cave allocator for Nikon Z5 II C1.20."""
from __future__ import annotations

import json
from pathlib import Path

from .image import Image, ROOT, branch, movk, movz, require, sha
from .linker import compile_and_link
from .package import Z52Package
from .verify import verify_package_pair

# cave_primary: 0x408D4000..0x40C00000 (3,325,952 B)
#   - 0x408D4000..0x40BEFFFF : Read-only executable code & rodata (3.1 MB)
#   - 0x40BF0000..0x40BFFFFF : Reserved zero tail (64 KB) whose linear DRAM alias
#                              at 0x0A165F0000..0x0A165FFFFF is our RW state RAM.
CAVE_CODE_START = 0x408D4000
CAVE_CODE_LIMIT = 0x40BF0000

STATE_RAM_CODE_VA = 0x40BF0000
STATE_RAM_VA = 0x0A165F0000
STATE_RAM_SIZE = 0x10000

LOADER_BOUNDARY_VA = 0x41158498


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


class PatchBuilder:
    """High-level builder combining checked Image edits, C compilation, and verification."""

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
        self.symbols: dict[str, int] = {}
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

    def build_and_verify(
        self,
        out_dir: Path,
        name: str,
        *,
        new_eg_name: str | None = None,
        do_not_flash_suffix: bool = True,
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
            "modules": self.modules,
            "edits": self.img.edits,
            "verification": verify_report,
        }
        (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest

"""Modular patch builder, allocators, menu table generator, and Feature framework for Z5 II C1.20."""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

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

from .image import Image, ROOT, branch, movk, movz, require, sha
from .linker import compile_and_link
from .package import Z52Package
from .verify import verify_package_pair

# Dynamic text slot & unused item ID pools for Video Recording Menu injection
MENU_SLOT_SUB_TITLE = 270
MENU_SLOT_SUB_OPT_BASE = 271   # 271..278: shared across all sub-pages (max 8 options)
MENU_MAX_OPTIONS = 8
MENU_SLOT_ITEM_BASE = 280      # 280..299: 2 slots (label + value) per custom row (max 10 rows)
MENU_ITEM_ID_BASE = 12181      # 0x2F95+, guaranteed unused on Z5 II C1.20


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


@dataclass(frozen=True)
class MenuItemSpec:
    """Declarative Video Recording Menu row + sub-page specification."""

    id: str
    title: str
    options: tuple[str, ...]
    get_fn: str
    pick_fn: str
    after_stock_row: int = 9


@dataclass
class BuildContext:
    """Shared context passed to features during header generation and hook application."""

    builder: PatchBuilder
    gen_dir: Path
    enabled_features: tuple[str, ...]
    ram_slots: dict[str, dict] = field(default_factory=dict)
    menu_items: list[dict] = field(default_factory=list)
    symbols: dict[str, int] = field(default_factory=dict)


class Feature:
    """Base class for self-contained firmware patch features."""

    name: str = ""
    description: str = ""
    requires: tuple[str, ...] = ()
    c_sources: tuple[Path, ...] = ()
    include_dirs: tuple[Path, ...] = ()
    tick_fn: str | None = None
    ram_bytes: int = 0
    ram_align: int = 64

    def menu_items(self) -> list[MenuItemSpec]:
        return []

    def generate_headers(self, ctx: BuildContext) -> None:
        return None

    def apply_hooks(self, ctx: BuildContext) -> None:
        return None


def generate_menu_tables_header(
    img: Image,
    specs: list[MenuItemSpec],
    out_path: Path,
) -> list[dict]:
    """Extract stock Z5 II Video Menu tables and emit build-time gen/z52_menu_gen.h for N items."""
    require(len(specs) > 0, "generate_menu_tables_header called with no menu specs")

    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    def read_event_table(at: int) -> list[tuple[int, int, int, int]]:
        out = []
        for i in range(80):
            r = struct.unpack("<4Q", img.read(at + i * 32, 32))
            out.append(r)
            if r[0] == FW_DATA.EVENT_TERM_CODE:
                return out
        raise ValueError(f"Unterminated event table at {at:#x}")

    # Validate stock Video Recording Menu invariants before deriving any table
    require(u64(FW_DATA.VIDEO_ROWS_PTR_VA) == FW_DATA.STOCK_VIDEO_ROWS, "Unexpected VIDEO_ROWS pointer")
    require(u64(FW_DATA.VIDEO_EVENTS_PTR_VA) == FW_DATA.STOCK_VIDEO_EVENTS, "Unexpected VIDEO_EVENTS pointer")
    require(u16(FW_DATA.VIDEO_COUNT_VA) == FW_DATA.STOCK_VIDEO_COUNT, "Unexpected VIDEO_COUNT")
    require(u64(FW_DATA.SUB_ELEMENTS_VA) == FW_DATA.STOCK_SUB_ELEMENTS, "Unexpected SUB_ELEMENTS")
    require(u64(FW_DATA.SUB_ITEMS_VA) == FW_DATA.STOCK_SUB_ITEMS, "Unexpected SUB_ITEMS")
    require(u64(FW_DATA.SUB_EVENTS_VA) == FW_DATA.STOCK_SUB_EVENTS, "Unexpected SUB_EVENTS")
    require(u16(FW_DATA.SUB_COUNT_VA) == FW_DATA.STOCK_SUB_COUNT, "Unexpected SUB_COUNT")
    require(u64(FW_DATA.VIDEO_ENTRY_PTR_VA) == FW_FUNCS["fw_video_entry"], "Unexpected VIDEO_ENTRY")
    require(u64(FW_DATA.VIDEO_REFRESH_PTR_VA) == FW_FUNCS["fw_video_refresh"], "Unexpected VIDEO_REFRESH")
    require(u64(FW_DATA.SUB_ENTRY_PTR_VA) == FW_FUNCS["fw_sub_entry"], "Unexpected SUB_ENTRY")

    stock_count = FW_DATA.STOCK_VIDEO_COUNT
    rows = [struct.unpack("<11I", img.read(FW_DATA.STOCK_VIDEO_ROWS + i * 44, 44)) for i in range(stock_count)]
    events = list(struct.unpack(f"<{stock_count}Q", img.read(FW_DATA.STOCK_VIDEO_EVENTS, stock_count * 8)))

    require(rows[9][6] == 0x3011, f"Unexpected stock row 9 item id: {rows[9][6]:#x}")
    nraw_trans = read_event_table(events[9])
    parent_guard = FW_FUNCS["fw_parent_guard"]
    opens = [r for r in nraw_trans if r[3] == FW_DATA.OPEN_SUBPAGE]
    require(bool(opens) and all(r[2] in (0, parent_guard) for r in opens), "Unexpected row 9 transitions")

    elements = [struct.unpack("<17I", img.read(FW_DATA.STOCK_SUB_ELEMENTS + i * 68, 68)) for i in range(4)]
    require(sum(1 for e in elements if e[1] == 1) == 1, "Expected exactly 1 title element in SUB_ELEMENTS")

    sub_item0 = struct.unpack("<11I", img.read(FW_DATA.STOCK_SUB_ITEMS, 44))
    sub_ev_ptr = u64(FW_DATA.STOCK_SUB_EVENTS)
    sub_trans = read_event_table(sub_ev_ptr)
    ok_handlers = {r[1] for r in sub_trans if r[0] == FW_DATA.OK_EVENT_CODE}
    require(
        len(ok_handlers) == 1 and next(iter(ok_handlers)) == FW_FUNCS["fw_sub_ok"],
        f"Unexpected sub OK handler: {ok_handlers}",
    )
    sub_ok = next(iter(ok_handlers))

    # Allocate item IDs and dynamic text slots deterministically
    next_item_id = MENU_ITEM_ID_BASE
    allocated: list[dict] = []
    for idx, spec in enumerate(specs):
        require(1 <= len(spec.options) <= MENU_MAX_OPTIONS, f"Menu item {spec.id} must have 1..{MENU_MAX_OPTIONS} options")
        require(0 <= spec.after_stock_row < stock_count, f"Invalid after_stock_row for {spec.id}")
        label_slot = MENU_SLOT_ITEM_BASE + idx * 2
        value_slot = label_slot + 1
        require(value_slot <= 299, "Exceeded dynamic text slot budget (max 299)")
        parent_id = next_item_id
        opt_base = parent_id + 1
        next_item_id = opt_base + len(spec.options)
        allocated.append(
            {
                "index": idx,
                "id": spec.id,
                "title": spec.title,
                "options": list(spec.options),
                "after_stock_row": spec.after_stock_row,
                "parent_item_id": parent_id,
                "opt_item_base": opt_base,
                "label_slot": label_slot,
                "value_slot": value_slot,
                "get_fn": spec.get_fn,
                "pick_fn": spec.pick_fn,
            }
        )

    # Build combined row and event lists (46 + N entries)
    inserts_after: dict[int, list[dict]] = {}
    for item in allocated:
        inserts_after.setdefault(item["after_stock_row"], []).append(item)

    row_template = rows[9]  # Row 9 (N-RAW) has the verified sub-page row layout
    guard_2ae = FW_FUNCS["fw_event_guard_2ae"]
    total_rows = stock_count + len(allocated)

    def fmt_row(vals: Iterable[int]) -> str:
        return "{" + ", ".join(f"{v:#x}u" for v in vals) + "}"

    def fmt_parent_trans(open_fn: str, g0: str, gp: str) -> list[str]:
        out = []
        for e, h, g, f in nraw_trans:
            h_expr = f"Z52_FN({open_fn})" if f == FW_DATA.OPEN_SUBPAGE else f"{h:#x}ull"
            if e == 0x2AE:
                g_expr = f"{guard_2ae:#x}ull"
            elif f == FW_DATA.OPEN_SUBPAGE:
                g_expr = gp if g else g0
            else:
                g_expr = f"{g:#x}ull"
            out.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f:#x}ull}},")
        return out

    lines: list[str] = [
        "/* Auto-generated at build time from stock eg2270_0120i0.bi. Do not edit or commit. */",
        "#ifndef Z52_MENU_GEN_H",
        "#define Z52_MENU_GEN_H",
        "",
        f"#define Z52_MENU_ITEM_COUNT      {len(allocated)}u",
        f"#define Z52_MENU_TOTAL_ROWS      {total_rows}u",
        f"#define Z52_SLOT_SUB_TITLE       {MENU_SLOT_SUB_TITLE}u",
        f"#define Z52_SLOT_SUB_OPT_BASE    {MENU_SLOT_SUB_OPT_BASE}u",
        f"#define Z52_MENU_SLOT_FONT_FIRST {MENU_SLOT_SUB_OPT_BASE}u",
        f"#define Z52_MENU_SLOT_FONT_LAST  {MENU_SLOT_ITEM_BASE + len(allocated) * 2 - 1}u",
        "",
        "/* Feature menu callbacks */",
    ]
    for item in allocated:
        lines.append(f"extern uint32_t {item['get_fn']}(void);")
        lines.append(f"extern void     {item['pick_fn']}(uint32_t idx);")

    lines.extend([
        "",
        "/* Per-item open trampoline declarations */",
    ])
    for item in allocated:
        lines.append(f"static void z52_menu_open_item_{item['index']}(struct z52_nav *n);")

    lines.extend([
        "",
        "/* Parent transition tables */",
        f"static const uint64_t z52_menu_trans_nraw[{len(nraw_trans)}][4] = {{",
        *fmt_parent_trans("z52_menu_open_nraw", "0ull", f"{parent_guard:#x}ull"),
        "};",
    ])
    for item in allocated:
        idx = item["index"]
        lines.extend([
            f"static const uint64_t z52_menu_trans_item_{idx}[{len(nraw_trans)}][4] = {{",
            *fmt_parent_trans(
                f"z52_menu_open_item_{idx}",
                "Z52_FN(z52_menu_guard_custom)",
                "Z52_FN(z52_menu_guard_parent)",
            ),
            "};",
        ])

    lines.extend([
        "",
        f"/* Expanded {total_rows}-row Video Recording Menu table */",
        f"const uint32_t z52_menu_rows[{total_rows}][11] = {{",
    ])
    for i, r in enumerate(rows):
        lines.append(f"    {fmt_row(r)}, /* stock {i} */")
        for item in inserts_after.get(i, ()):
            custom_row = (
                item["label_slot"],
                row_template[1],
                row_template[2],
                row_template[3],
                row_template[4] | 0x200,
                item["value_slot"],
                item["parent_item_id"],
                row_template[7],
                row_template[8],
                row_template[9],
                row_template[10],
            )
            lines.append(f"    {fmt_row(custom_row)}, /* custom: {item['id']} */")
    lines.append("};")
    lines.append(f'_Static_assert(sizeof(z52_menu_rows) == {total_rows}u * 44u, "row table size");')

    lines.extend([
        "",
        f"/* Expanded {total_rows}-entry Video Recording Menu event-table pointer array */",
        f"const uint64_t z52_menu_events[{total_rows}] = {{",
    ])
    for i, ev in enumerate(events):
        if i == 9:
            lines.append("    Z52_FN(z52_menu_trans_nraw), /* stock 9 */")
        else:
            lines.append(f"    {ev:#x}ull, /* stock {i} */")
        for item in inserts_after.get(i, ()):
            lines.append(f"    Z52_FN(z52_menu_trans_item_{item['index']}), /* custom: {item['id']} */")
    lines.append("};")

    lines.extend([
        "",
        "/* Shared sub-page OK transition table */",
        f"static const uint64_t z52_menu_ok_custom[{len(sub_trans)}][4] = {{",
    ])
    for e, h, g, f in sub_trans:
        h_expr = "Z52_FN(z52_menu_pick_custom)" if h == sub_ok else f"{h:#x}ull"
        g_expr = f"{guard_2ae:#x}ull" if e == 0x2AE else f"{g:#x}ull"
        lines.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f:#x}ull}},")
    lines.append("};")

    lines.extend([
        "",
        "/* Shared sub-page visual elements (title bound to Z52_SLOT_SUB_TITLE) */",
        "static const uint32_t z52_menu_sub_elements[4][17] = {",
    ])
    for e in elements:
        patched = (MENU_SLOT_SUB_TITLE if e[1] == 1 else e[0], 2 if e[1] == 1 else e[1], *e[2:])
        lines.append(f"    {fmt_row(patched)},")
    lines.append("};")

    # Per-item option rows, event tables, and string arrays
    for item in allocated:
        idx = item["index"]
        n_opt = len(item["options"])
        lines.append("")
        lines.append(f"/* Custom item {idx}: {item['id']} */")
        lines.append(f"static const uint32_t z52_menu_items_item_{idx}[{n_opt}][11] = {{")
        for oi in range(n_opt):
            opt_row = (
                MENU_SLOT_SUB_OPT_BASE + oi,
                sub_item0[1],
                sub_item0[2],
                sub_item0[3],
                sub_item0[4] | 0x200,
                sub_item0[5],
                item["opt_item_base"] + oi,
                sub_item0[7],
                sub_item0[8],
                sub_item0[9],
                sub_item0[10],
            )
            lines.append(f"    {fmt_row(opt_row)},")
        lines.append("};")
        lines.append(f"static const uint64_t z52_menu_events_item_{idx}[{n_opt}] = {{")
        for _ in range(n_opt):
            lines.append("    Z52_FN(z52_menu_ok_custom),")
        lines.append("};")
        lines.append(f"static const char *const z52_menu_opt_labels_{idx}[{n_opt}] = {{")
        for opt in item["options"]:
            lines.append(f"    {json.dumps(opt)},")
        lines.append("};")

    lines.extend([
        "",
        "/* Master descriptor table for all registered custom Video Menu items */",
        f"static const z52_menu_item_desc_t k_z52_menu_items[{len(allocated)}] = {{",
    ])
    for item in allocated:
        idx = item["index"]
        lines.extend([
            "    {",
            f"        .title          = {json.dumps(item['title'])},",
            f"        .options        = z52_menu_opt_labels_{idx},",
            f"        .option_count   = {len(item['options'])}u,",
            f"        .parent_item_id = {item['parent_item_id']}u,",
            f"        .opt_item_base  = {item['opt_item_base']}u,",
            f"        .label_slot     = {item['label_slot']}u,",
            f"        .value_slot     = {item['value_slot']}u,",
            f"        .sub_items      = z52_menu_items_item_{idx},",
            f"        .sub_events     = z52_menu_events_item_{idx},",
            f"        .get_value      = {item['get_fn']},",
            f"        .on_pick        = {item['pick_fn']},",
            "    },",
        ])
    lines.append("};")
    lines.append("")
    for item in allocated:
        idx = item["index"]
        lines.append(
            f"static void z52_menu_open_item_{idx}(struct z52_nav *n) "
            f"{{ (void)n; z52_menu_open_custom({idx}u); }}"
        )
    lines.append("")
    lines.append("#endif /* Z52_MENU_GEN_H */")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return allocated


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

        # 2. Collect menu items & tick handlers
        menu_specs: list[MenuItemSpec] = []
        tick_fns: list[str] = []
        c_sources: list[Path] = []
        inc_dirs: list[Path] = [sdk_dir, runtime_dir, gen_dir]

        for feat in features:
            menu_specs.extend(feat.menu_items())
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
                include_dirs=inc_dirs,
            )
            ctx.symbols = exported

        # 5. Install generic Video Recording Menu .data descriptor hooks if any menu item exists
        if menu_specs:
            total_rows = FW_DATA.STOCK_VIDEO_COUNT + len(menu_specs)
            self.put_u64(
                FW_DATA.VIDEO_ROWS_PTR_VA,
                ctx.symbols["z52_menu_rows"],
                f"video menu rows pointer -> z52_menu_rows ({total_rows} rows)",
                expected=FW_DATA.STOCK_VIDEO_ROWS,
            )
            self.put_u64(
                FW_DATA.VIDEO_EVENTS_PTR_VA,
                ctx.symbols["z52_menu_events"],
                f"video menu events pointer -> z52_menu_events ({total_rows} rows)",
                expected=FW_DATA.STOCK_VIDEO_EVENTS,
            )
            self.put_u16(
                FW_DATA.VIDEO_COUNT_VA,
                total_rows,
                f"video menu row count: {FW_DATA.STOCK_VIDEO_COUNT} -> {total_rows}",
                expected=FW_DATA.STOCK_VIDEO_COUNT,
            )
            self.put_u64(
                FW_DATA.VIDEO_ENTRY_PTR_VA,
                ctx.symbols["z52_menu_video_entry"],
                "video menu entry handler -> z52_menu_video_entry",
                expected=FW_FUNCS["fw_video_entry"],
            )
            self.put_u64(
                FW_DATA.VIDEO_REFRESH_PTR_VA,
                ctx.symbols["z52_menu_video_refresh"],
                "video menu refresh handler -> z52_menu_video_refresh",
                expected=FW_FUNCS["fw_video_refresh"],
            )
            self.put_u64(
                FW_DATA.SUB_ENTRY_PTR_VA,
                ctx.symbols["z52_menu_sub_entry"],
                "sub-page 0x114 entry handler -> z52_menu_sub_entry",
                expected=FW_FUNCS["fw_sub_entry"],
            )

        # 6. Apply per-feature binary hooks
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

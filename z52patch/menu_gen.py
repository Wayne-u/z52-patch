"""Declarative native Video Recording Menu & Sub-page 0x114 table generator."""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS

from .image import Image, require

# Dynamic text slot & unused item ID pools for Video Recording Menu injection
MENU_SLOT_SUB_TITLE = 270
MENU_SLOT_SUB_OPT_BASE = 271   # 271..278: shared across all sub-pages (max 8 options)
MENU_MAX_OPTIONS = 8
MENU_SLOT_ITEM_BASE = 280      # 280..299: 2 slots (label + value) per custom row (max 10 rows)
MENU_SLOT_MAX = 299
MENU_ITEM_ID_BASE = 12181      # 0x2F95+, guaranteed unused on Z5 II C1.20

MENU_VALID_KINDS = ("choice", "toggle")
MENU_KIND_CODES = {
    "choice": "Z52_MENU_KIND_CHOICE",
    "toggle": "Z52_MENU_KIND_TOGGLE",
}


@dataclass(frozen=True)
class MenuItemSpec:
    """Declarative native Video Recording Menu row + sub-page specification."""

    id: str
    title: str
    options: tuple[str, ...]
    get_fn: str
    pick_fn: str
    after_stock_row: int = 9
    kind: str = "choice"
    category: str = "video"

    def __post_init__(self) -> None:
        require(bool(self.id), "MenuItemSpec.id must not be empty")
        require(bool(self.title), f"MenuItemSpec '{self.id}' title must not be empty")
        require(self.kind in MENU_VALID_KINDS, f"MenuItemSpec '{self.id}' invalid kind: {self.kind!r}")
        require(
            1 <= len(self.options) <= MENU_MAX_OPTIONS,
            f"MenuItemSpec '{self.id}' must have 1..{MENU_MAX_OPTIONS} options",
        )
        if self.kind == "toggle":
            require(
                len(self.options) == 2,
                f"MenuItemSpec '{self.id}' with kind='toggle' must have exactly 2 options",
            )
        require(self.get_fn.isidentifier(), f"MenuItemSpec '{self.id}' invalid get_fn: {self.get_fn!r}")
        require(self.pick_fn.isidentifier(), f"MenuItemSpec '{self.id}' invalid pick_fn: {self.pick_fn!r}")


def allocate_menu_items(specs: list[MenuItemSpec], stock_count: int = FW_DATA.STOCK_VIDEO_COUNT) -> list[dict]:
    """Deterministically allocate item IDs and dynamic text slots for N menu items."""
    require(len(specs) > 0, "allocate_menu_items called with no menu specs")

    seen_ids: set[str] = set()
    next_item_id = MENU_ITEM_ID_BASE
    allocated: list[dict] = []

    for idx, spec in enumerate(specs):
        require(spec.id not in seen_ids, f"Duplicate MenuItemSpec id: '{spec.id}'")
        seen_ids.add(spec.id)
        require(0 <= spec.after_stock_row < stock_count, f"Invalid after_stock_row for {spec.id}")

        label_slot = MENU_SLOT_ITEM_BASE + idx * 2
        value_slot = label_slot + 1
        require(value_slot <= MENU_SLOT_MAX, f"Exceeded dynamic text slot budget (max {MENU_SLOT_MAX})")

        parent_id = next_item_id
        opt_base = parent_id + 1
        next_item_id = opt_base + len(spec.options)

        allocated.append(
            {
                "index": idx,
                "id": spec.id,
                "title": spec.title,
                "kind": spec.kind,
                "category": spec.category,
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

    return allocated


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

    allocated = allocate_menu_items(specs, stock_count=stock_count)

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
        lines.append(f"/* Custom item {idx}: {item['id']} ({item['kind']}) */")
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
        kind_macro = MENU_KIND_CODES[item["kind"]]
        lines.extend([
            "    {",
            f"        .title          = {json.dumps(item['title'])},",
            f"        .options        = z52_menu_opt_labels_{idx},",
            f"        .option_count   = {len(item['options'])}u,",
            f"        .kind           = {kind_macro},",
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

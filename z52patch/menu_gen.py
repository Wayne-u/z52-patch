"""Declarative native Multi-Menu (Photo / Video / Setup) & Sub-page 0x114 table generator."""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS

from .image import Image, require

# Dynamic text slot & unused item ID pools shared across Photo / Video / Setup menus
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

MENU_VALID_TARGETS = ("photo", "video", "setup")
MENU_TARGET_CODES = {
    "photo": "Z52_MENU_TARGET_PHOTO",
    "video": "Z52_MENU_TARGET_VIDEO",
    "setup": "Z52_MENU_TARGET_SETUP",
}

MENU_TARGET_META: dict[str, dict] = {
    "photo": {
        "label": "Photo Shooting Menu (0x01A)",
        "stock_count": FW_DATA.STOCK_PHOTO_COUNT,
        "rows_ptr_va": FW_DATA.PHOTO_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.PHOTO_EVENTS_PTR_VA,
        "count_va": FW_DATA.PHOTO_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_PHOTO_ROWS,
        "stock_events": FW_DATA.STOCK_PHOTO_EVENTS,
        "entry_ptr_va": FW_DATA.PHOTO_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.PHOTO_REFRESH_PTR_VA,
        "fw_entry_key": "fw_photo_entry",
        "fw_refresh_key": "fw_photo_refresh",
        "rows_sym": "z52_menu_photo_rows",
        "events_sym": "z52_menu_photo_events",
        "hook_entry_sym": "z52_menu_photo_entry",
        "hook_refresh_sym": "z52_menu_photo_refresh",
        "has_macro": "Z52_MENU_HAS_PHOTO",
        "total_macro": "Z52_MENU_PHOTO_TOTAL_ROWS",
    },
    "video": {
        "label": "Video Recording Menu (0x105)",
        "stock_count": FW_DATA.STOCK_VIDEO_COUNT,
        "rows_ptr_va": FW_DATA.VIDEO_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.VIDEO_EVENTS_PTR_VA,
        "count_va": FW_DATA.VIDEO_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_VIDEO_ROWS,
        "stock_events": FW_DATA.STOCK_VIDEO_EVENTS,
        "entry_ptr_va": FW_DATA.VIDEO_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.VIDEO_REFRESH_PTR_VA,
        "fw_entry_key": "fw_video_entry",
        "fw_refresh_key": "fw_video_refresh",
        "rows_sym": "z52_menu_rows",
        "events_sym": "z52_menu_events",
        "hook_entry_sym": "z52_menu_video_entry",
        "hook_refresh_sym": "z52_menu_video_refresh",
        "has_macro": "Z52_MENU_HAS_VIDEO",
        "total_macro": "Z52_MENU_TOTAL_ROWS",
    },
    "setup": {
        "label": "Setup Menu (0x297)",
        "stock_count": FW_DATA.STOCK_SETUP_COUNT,
        "rows_ptr_va": FW_DATA.SETUP_ROWS_PTR_VA,
        "events_ptr_va": FW_DATA.SETUP_EVENTS_PTR_VA,
        "count_va": FW_DATA.SETUP_COUNT_VA,
        "stock_rows": FW_DATA.STOCK_SETUP_ROWS,
        "stock_events": FW_DATA.STOCK_SETUP_EVENTS,
        "entry_ptr_va": FW_DATA.SETUP_ENTRY_PTR_VA,
        "refresh_ptr_va": FW_DATA.SETUP_REFRESH_PTR_VA,
        "fw_entry_key": "fw_setup_entry",
        "fw_refresh_key": "fw_setup_refresh",
        "rows_sym": "z52_menu_setup_rows",
        "events_sym": "z52_menu_setup_events",
        "hook_entry_sym": "z52_menu_setup_entry",
        "hook_refresh_sym": "z52_menu_setup_refresh",
        "has_macro": "Z52_MENU_HAS_SETUP",
        "total_macro": "Z52_MENU_SETUP_TOTAL_ROWS",
    },
}


@dataclass(frozen=True)
class MenuItemSpec:
    """Declarative native Photo / Video / Setup Menu row + sub-page specification."""

    id: str
    title: str
    options: tuple[str, ...]
    get_fn: str
    pick_fn: str
    after_stock_row: int = 9
    kind: str = "choice"
    category: str = "video"
    target: str = "video"

    def __post_init__(self) -> None:
        require(bool(self.id), "MenuItemSpec.id must not be empty")
        require(bool(self.title), f"MenuItemSpec '{self.id}' title must not be empty")
        require(self.kind in MENU_VALID_KINDS, f"MenuItemSpec '{self.id}' invalid kind: {self.kind!r}")
        require(self.target in MENU_VALID_TARGETS, f"MenuItemSpec '{self.id}' invalid target: {self.target!r}")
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


def allocate_menu_items(
    specs: list[MenuItemSpec],
    stock_count: int | None = None,
) -> list[dict]:
    """Deterministically allocate globally unique item IDs and text slots across all menu targets."""
    require(len(specs) > 0, "allocate_menu_items called with no menu specs")

    seen_ids: set[str] = set()
    next_item_id = MENU_ITEM_ID_BASE
    allocated: list[dict] = []

    for idx, spec in enumerate(specs):
        require(spec.id not in seen_ids, f"Duplicate MenuItemSpec id: '{spec.id}'")
        seen_ids.add(spec.id)

        target_stock_count = (
            stock_count
            if (stock_count is not None and spec.target == "video")
            else MENU_TARGET_META[spec.target]["stock_count"]
        )
        require(
            0 <= spec.after_stock_row < target_stock_count,
            f"Invalid after_stock_row {spec.after_stock_row} for {spec.id} "
            f"(target='{spec.target}' has {target_stock_count} stock rows)",
        )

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
                "target": spec.target,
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
    """Extract stock Z5 II Photo/Video/Setup Menu tables and emit build-time gen/z52_menu_gen.h."""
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

    # Always validate sub-page 0x114 & Video row 9 template (used as the verified custom row blueprint)
    require(u64(FW_DATA.SUB_ELEMENTS_VA) == FW_DATA.STOCK_SUB_ELEMENTS, "Unexpected SUB_ELEMENTS")
    require(u64(FW_DATA.SUB_ITEMS_VA) == FW_DATA.STOCK_SUB_ITEMS, "Unexpected SUB_ITEMS")
    require(u64(FW_DATA.SUB_EVENTS_VA) == FW_DATA.STOCK_SUB_EVENTS, "Unexpected SUB_EVENTS")
    require(u16(FW_DATA.SUB_COUNT_VA) == FW_DATA.STOCK_SUB_COUNT, "Unexpected SUB_COUNT")
    require(u64(FW_DATA.SUB_ENTRY_PTR_VA) == FW_FUNCS["fw_sub_entry"], "Unexpected SUB_ENTRY")

    video_stock_rows = [
        struct.unpack("<11I", img.read(FW_DATA.STOCK_VIDEO_ROWS + i * 44, 44))
        for i in range(FW_DATA.STOCK_VIDEO_COUNT)
    ]
    video_stock_events = list(
        struct.unpack(
            f"<{FW_DATA.STOCK_VIDEO_COUNT}Q",
            img.read(FW_DATA.STOCK_VIDEO_EVENTS, FW_DATA.STOCK_VIDEO_COUNT * 8),
        )
    )
    require(video_stock_rows[9][6] == 0x3011, f"Unexpected stock video row 9 item id: {video_stock_rows[9][6]:#x}")
    nraw_trans = read_event_table(video_stock_events[9])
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

    allocated = allocate_menu_items(specs)

    by_target: dict[str, list[dict]] = {t: [] for t in MENU_VALID_TARGETS}
    for item in allocated:
        by_target[item["target"]].append(item)

    # Validate invariants for every target menu that has at least 1 custom item
    target_stock_tables: dict[str, tuple[list[tuple[int, ...]], list[int]]] = {}
    for target in MENU_VALID_TARGETS:
        if not by_target[target]:
            continue
        meta = MENU_TARGET_META[target]
        require(u64(meta["rows_ptr_va"]) == meta["stock_rows"], f"Unexpected {target} ROWS pointer")
        require(u64(meta["events_ptr_va"]) == meta["stock_events"], f"Unexpected {target} EVENTS pointer")
        require(u16(meta["count_va"]) == meta["stock_count"], f"Unexpected {target} COUNT")
        require(
            u64(meta["entry_ptr_va"]) == FW_FUNCS[meta["fw_entry_key"]],
            f"Unexpected {target} ENTRY handler",
        )
        require(
            u64(meta["refresh_ptr_va"]) == FW_FUNCS[meta["fw_refresh_key"]],
            f"Unexpected {target} REFRESH handler",
        )
        sc = meta["stock_count"]
        t_rows = [struct.unpack("<11I", img.read(meta["stock_rows"] + i * 44, 44)) for i in range(sc)]
        t_events = list(struct.unpack(f"<{sc}Q", img.read(meta["stock_events"], sc * 8)))
        target_stock_tables[target] = (t_rows, t_events)

    row_template = video_stock_rows[9]  # Row 9 (N-RAW) has the verified sub-page row layout
    guard_2ae = FW_FUNCS["fw_event_guard_2ae"]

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
        f"#define Z52_SLOT_SUB_TITLE       {MENU_SLOT_SUB_TITLE}u",
        f"#define Z52_SLOT_SUB_OPT_BASE    {MENU_SLOT_SUB_OPT_BASE}u",
        f"#define Z52_MENU_SLOT_FONT_FIRST {MENU_SLOT_SUB_OPT_BASE}u",
        f"#define Z52_MENU_SLOT_FONT_LAST  {MENU_SLOT_ITEM_BASE + len(allocated) * 2 - 1}u",
    ]
    for target in MENU_VALID_TARGETS:
        meta = MENU_TARGET_META[target]
        has_t = 1 if by_target[target] else 0
        total_t = meta["stock_count"] + len(by_target[target])
        lines.append(f"#define {meta['has_macro']:<24} {has_t}u")
        lines.append(f"#define {meta['total_macro']:<24} {total_t}u")

    lines.extend(["", "/* Feature menu callbacks */"])
    for item in allocated:
        lines.append(f"extern uint32_t {item['get_fn']}(void);")
        lines.append(f"extern void     {item['pick_fn']}(uint32_t idx);")

    lines.extend(["", "/* Per-item open trampoline declarations */"])
    for item in allocated:
        lines.append(f"static void z52_menu_open_item_{item['index']}(struct z52_nav *n);")

    lines.extend(["", "/* Parent transition tables */"])
    if by_target["video"]:
        lines.extend([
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

    # Emit expanded row & event tables per active menu target
    for target in MENU_VALID_TARGETS:
        t_items = by_target[target]
        if not t_items:
            continue
        meta = MENU_TARGET_META[target]
        t_rows, t_events = target_stock_tables[target]
        total_rows = meta["stock_count"] + len(t_items)

        inserts_after: dict[int, list[dict]] = {}
        for item in t_items:
            inserts_after.setdefault(item["after_stock_row"], []).append(item)

        lines.extend([
            "",
            f"/* Expanded {total_rows}-row {meta['label']} table */",
            f"const uint32_t {meta['rows_sym']}[{total_rows}][11] = {{",
        ])
        for i, r in enumerate(t_rows):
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
        lines.append(f'_Static_assert(sizeof({meta["rows_sym"]}) == {total_rows}u * 44u, "{target} row table size");')

        lines.extend([
            "",
            f"/* Expanded {total_rows}-entry {meta['label']} event-table pointer array */",
            f"const uint64_t {meta['events_sym']}[{total_rows}] = {{",
        ])
        for i, ev in enumerate(t_events):
            if target == "video" and i == 9:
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
        lines.append(f"/* Custom item {idx}: {item['id']} (target={item['target']}, kind={item['kind']}) */")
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
        "/* Master descriptor table for all registered custom menu items */",
        f"static const z52_menu_item_desc_t k_z52_menu_items[{len(allocated)}] = {{",
    ])
    for item in allocated:
        idx = item["index"]
        kind_macro = MENU_KIND_CODES[item["kind"]]
        target_macro = MENU_TARGET_CODES[item["target"]]
        lines.extend([
            "    {",
            f"        .title          = {json.dumps(item['title'])},",
            f"        .options        = z52_menu_opt_labels_{idx},",
            f"        .option_count   = {len(item['options'])}u,",
            f"        .kind           = {kind_macro},",
            f"        .target         = {target_macro},",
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

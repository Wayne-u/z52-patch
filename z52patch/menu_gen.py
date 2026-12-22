"""Generic data-driven native menu table & sub-page generator (zero feature coupling).

Architecture:
- Target firmware menu descriptors live in `firmware/z52_c120/menu_catalog.py`.
- Dynamic text slots (280..299) are managed via `TextSlotAllocator` on `BuildContext`,
  so both declarative `MenuItemSpec` rows and feature-owned native sub-page extensions
  (such as 0x111/0x113, Tone mode, or Image area) share the pool without hardcoded IDs.
- Generic helpers (`read_page_rows_events`, `read_event_table`, `emit_c_event_table`,
  `fmt_c_row`) are exported for any feature extending a native Nikon sub-page.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from firmware.z52_c120.menu_catalog import (
    MENU_SUB_DOMAINS,
    MENU_TARGET_CODES,
    MENU_TARGET_META,
    MENU_VALID_TARGETS,
)
from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS

from .image import Image, require

if TYPE_CHECKING:
    from .builder import BuildContext, PatchBuilder

# Nikon EXPEED 7 dynamic text slot pool (0..299 total; stock uses 0..24;
# 268..269 reserved for z52_fwver.c; 105..267 reserved for patch menu UI)
MENU_SLOT_SUB_TITLE = 170
MENU_SLOT_SUB_OPT_BASE = 171   # 171..179: shared across leaf sub-pages (max 9 options)
MENU_MAX_OPTIONS = 9
MENU_SLOT_ITEM_BASE = 180      # 180..267: dynamically allocated by TextSlotAllocator (88 slots = 44 items)
MENU_SLOT_MAX = 267
assert MENU_SLOT_MAX < 268, "Dynamic menu slots must not collide with fwver (268..269) or FSFR (271..273)"
MENU_ITEM_ID_BASE = 12181      # 0x2F95+, guaranteed unused on Z5 II C1.20

MENU_LIST_CAPACITY = 64
MENU_VALID_KINDS = ("choice", "toggle", "panel", "list", "manager")
MENU_KIND_CODES = {
    "list": "Z52_MENU_KIND_LIST",
    "manager": "Z52_MENU_KIND_MANAGER",
    "choice": "Z52_MENU_KIND_CHOICE",
    "toggle": "Z52_MENU_KIND_TOGGLE",
    "panel":  "Z52_MENU_KIND_PANEL",
}


class TextSlotAllocator:
    """Bump allocator for Nikon's 280..299 dynamic text slot pool (mirrors RamAllocator)."""

    def __init__(self, start: int = MENU_SLOT_ITEM_BASE, limit: int = MENU_SLOT_MAX) -> None:
        self.start = start
        self.limit = limit
        self.cursor = start
        self.allocations: list[dict] = []

    def reserve(self, owner: str, count: int) -> int:
        require(count > 0, f"TextSlotAllocator.reserve({owner!r}) requires count > 0")
        first = self.cursor
        last = first + count - 1
        require(
            last <= self.limit,
            f"Dynamic text slot pool exhausted by '{owner}': need {count} slots at {first}..{last} (max {self.limit})",
        )
        self.cursor = last + 1
        self.allocations.append({"owner": owner, "start": first, "count": count})
        return first


# ---- Generic reusable native-page table extraction helpers for features ----

def read_event_table(img: Image, at: int) -> list[tuple[int, int, int, int]]:
    """Read a 0x3F7-terminated 32-byte-per-entry Nikon menu event transition table."""
    out: list[tuple[int, int, int, int]] = []
    for i in range(120):
        r = struct.unpack("<4Q", img.read(at + i * 32, 32))
        out.append(r)
        if r[0] == FW_DATA.EVENT_TERM_CODE:
            return out
    raise ValueError(f"Unterminated event table at {at:#x}")


def read_page_rows_events(
    img: Image, rows_va: int, events_va: int, count: int
) -> tuple[list[tuple[int, ...]], list[int]]:
    """Read a Nikon menu page's 44-byte row descriptors and 8-byte event table pointers."""
    rows = [struct.unpack("<11I", img.read(rows_va + i * 44, 44)) for i in range(count)]
    events = list(struct.unpack(f"<{count}Q", img.read(events_va, count * 8)))
    return rows, events


def fmt_c_row(vals: Iterable[int]) -> str:
    return "{" + ", ".join(f"{v:#x}u" for v in vals) + "}"


def emit_c_event_table(
    name: str,
    trans: list[tuple[int, int, int, int]],
    replace_handlers: dict[int, str],
) -> list[str]:
    """Emit a C static event transition table replacing specific stock handler VAs."""
    guard_2ae = FW_FUNCS["fw_event_guard_2ae"]
    out = [f"static const uint64_t {name}[{len(trans)}][4] = {{"]
    for e, h, g, f in trans:
        h_expr = f"((uint64_t)(uintptr_t)({replace_handlers[h]}))" if h in replace_handlers else f"{h:#x}ull"
        g_expr = f"{guard_2ae:#x}ull" if e == 0x2AE else f"{g:#x}ull"
        out.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f:#x}ull}},")
    out.append("};")
    return out


# ---- Declarative MenuItemSpec & generic generator ----

@dataclass(frozen=True)
class MenuItemSpec:
    """Declarative native Multi-Domain Menu row + leaf sub-page specification."""

    id: str
    title: str
    options: tuple[str, ...]
    get_fn: str
    pick_fn: str
    after_stock_row: int = 9
    kind: str = "choice"
    category: str = "video"
    target: str = "video"
    short_options: tuple[str, ...] = ()
    on_open_fn: str | None = None
    get_option_label_fn: str | None = None
    get_short_label_fn: str | None = None
    on_parent_refresh_fn: str | None = None

    def __post_init__(self) -> None:
        require(bool(self.id), "MenuItemSpec.id must not be empty")
        require(bool(self.title), f"MenuItemSpec '{self.id}' title must not be empty")
        require(self.kind in MENU_VALID_KINDS, f"MenuItemSpec '{self.id}' invalid kind: {self.kind!r}")
        require(self.target in MENU_VALID_TARGETS, f"MenuItemSpec '{self.id}' invalid target: {self.target!r}")
        limit = 17 if self.kind == "list" else MENU_MAX_OPTIONS
        require(
            1 <= len(self.options) <= limit,
            f"MenuItemSpec '{self.id}' must have 1..{limit} options",
        )
        if self.kind in ("list", "manager"):
            require(bool(self.on_open_fn and self.get_option_label_fn), "Dynamic lists need open and label callbacks")
        if self.short_options:
            require(
                len(self.short_options) == len(self.options),
                f"MenuItemSpec '{self.id}' short_options length ({len(self.short_options)}) "
                f"must match options length ({len(self.options)})",
            )
        if self.kind == "toggle":
            require(
                len(self.options) == 2,
                f"MenuItemSpec '{self.id}' with kind='toggle' must have exactly 2 options",
            )
        require(self.get_fn.isidentifier(), f"MenuItemSpec '{self.id}' invalid get_fn: {self.get_fn!r}")
        require(self.pick_fn.isidentifier(), f"MenuItemSpec '{self.id}' invalid pick_fn: {self.pick_fn!r}")
        if self.on_open_fn is not None:
            require(
                self.on_open_fn.isidentifier(),
                f"MenuItemSpec '{self.id}' invalid on_open_fn: {self.on_open_fn!r}",
            )
        if self.get_option_label_fn is not None:
            require(
                self.get_option_label_fn.isidentifier(),
                f"MenuItemSpec '{self.id}' invalid get_option_label_fn: {self.get_option_label_fn!r}",
            )
        if self.get_short_label_fn is not None:
            require(
                self.get_short_label_fn.isidentifier(),
                f"MenuItemSpec '{self.id}' invalid get_short_label_fn: {self.get_short_label_fn!r}",
            )
        if self.on_parent_refresh_fn is not None:
            require(
                self.on_parent_refresh_fn.isidentifier(),
                f"MenuItemSpec '{self.id}' invalid on_parent_refresh_fn: {self.on_parent_refresh_fn!r}",
            )


def allocate_menu_items(
    specs: list[MenuItemSpec],
    stock_count: int | None = None,
    slot_allocator: TextSlotAllocator | None = None,
) -> list[dict]:
    """Deterministically allocate globally unique item IDs and dynamic text slots."""
    require(len(specs) > 0, "allocate_menu_items called with no menu specs")

    alloc_pool = slot_allocator if slot_allocator is not None else TextSlotAllocator()
    seen_ids: set[str] = set()
    next_item_id = MENU_ITEM_ID_BASE
    hidden_cursor: dict[str, int] = {t: 0 for t in MENU_VALID_TARGETS}
    allocated: list[dict] = []

    for idx, spec in enumerate(specs):
        require(spec.id not in seen_ids, f"Duplicate MenuItemSpec id: '{spec.id}'")
        seen_ids.add(spec.id)

        meta = MENU_TARGET_META[spec.target]
        target_stock_count = (
            stock_count
            if (stock_count is not None and spec.target == "video")
            else meta["stock_count"]
        )
        require(
            0 <= spec.after_stock_row < target_stock_count,
            f"Invalid after_stock_row {spec.after_stock_row} for {spec.id} "
            f"(target='{spec.target}' has {target_stock_count} stock rows)",
        )

        label_slot = alloc_pool.reserve(f"menu:{spec.id}", 2)
        value_slot = label_slot + 1

        capacity = MENU_LIST_CAPACITY if spec.kind == "manager" else len(spec.options)
        reuse_pool = meta.get("reuse_hidden_items", ())
        r_idx = hidden_cursor[spec.target]
        reused_stock_row: int | None = None
        if r_idx < len(reuse_pool):
            reused_stock_row, parent_id = reuse_pool[r_idx]
            hidden_cursor[spec.target] = r_idx + 1
            opt_base = next_item_id
            next_item_id = opt_base + capacity
        else:
            parent_id = next_item_id
            opt_base = parent_id + 1
            next_item_id = opt_base + capacity
        sub_domain = meta["sub_domain"]
        short_opts = list(spec.short_options) if spec.short_options else list(spec.options)

        allocated.append(
            {
                "index": idx,
                "capacity": capacity,
                "id": spec.id,
                "title": spec.title,
                "kind": spec.kind,
                "category": spec.category,
                "target": spec.target,
                "sub_domain": sub_domain,
                "options": list(spec.options),
                "short_options": short_opts,
                "after_stock_row": spec.after_stock_row,
                "reused_stock_row": reused_stock_row,
                "parent_item_id": parent_id,
                "opt_item_base": opt_base,
                "label_slot": label_slot,
                "value_slot": value_slot,
                "get_fn": spec.get_fn,
                "pick_fn": spec.pick_fn,
                "on_open_fn": spec.on_open_fn,
                "get_option_label_fn": spec.get_option_label_fn,
                "get_short_label_fn": spec.get_short_label_fn,
                "on_parent_refresh_fn": spec.on_parent_refresh_fn,
            }
        )

    return allocated


def active_sub_domains(specs: Iterable[MenuItemSpec]) -> list[str]:
    """Return ordered list of active leaf sub-page domains required by specs."""
    seen: list[str] = []
    for spec in specs:
        dom = MENU_TARGET_META[spec.target]["sub_domain"]
        if dom not in seen:
            seen.append(dom)
    return seen


def generate_menu_tables_header(
    img: Image,
    specs: list[MenuItemSpec],
    out_path: Path,
    slot_allocator: TextSlotAllocator | None = None,
) -> list[dict]:
    """Extract stock menu tables from catalog and emit build-time gen/z52_menu_gen.h."""
    require(len(specs) > 0, "generate_menu_tables_header called with no menu specs")

    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    # Validate shared clean leaf sub-page visual elements & option row template
    require(u64(FW_DATA.SUB_ELEMENTS_VA) == FW_DATA.STOCK_SUB_ELEMENTS, "Unexpected SUB_ELEMENTS")
    require(u64(FW_DATA.SUB_ITEMS_VA) == FW_DATA.STOCK_SUB_ITEMS, "Unexpected SUB_ITEMS")
    require(u64(FW_DATA.SUB_EVENTS_VA) == FW_DATA.STOCK_SUB_EVENTS, "Unexpected SUB_EVENTS")
    require(u16(FW_DATA.SUB_COUNT_VA) == FW_DATA.STOCK_SUB_COUNT, "Unexpected SUB_COUNT")
    require(u64(FW_DATA.SUB_ENTRY_PTR_VA) == FW_FUNCS["fw_sub_entry"], "Unexpected SUB_ENTRY")

    elements = [struct.unpack("<17I", img.read(FW_DATA.STOCK_SUB_ELEMENTS + i * 68, 68)) for i in range(4)]
    require(sum(1 for e in elements if e[1] == 1) == 1, "Expected exactly 1 title element in SUB_ELEMENTS")
    sub_item0 = struct.unpack("<11I", img.read(FW_DATA.STOCK_SUB_ITEMS, 44))

    allocated = allocate_menu_items(specs, slot_allocator=slot_allocator)

    by_target: dict[str, list[dict]] = {t: [] for t in MENU_VALID_TARGETS}
    for item in allocated:
        by_target[item["target"]].append(item)

    used_domains = active_sub_domains(specs)

    # Validate & extract stock parent tables + per-target event templates
    target_stock_tables: dict[str, tuple[list[tuple[int, ...]], list[int], list[tuple[int, int, int, int]]]] = {}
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
        t_rows, t_events = read_page_rows_events(
            img, meta["stock_rows"], meta["stock_events"], meta["stock_count"]
        )
        tpl_idx = meta["tpl_row_idx"]
        tpl_trans = read_event_table(img, t_events[tpl_idx])
        tpl_open_page = meta["tpl_open_page"]
        opens = [r for r in tpl_trans if r[3] == tpl_open_page]
        require(bool(opens), f"Template row {tpl_idx} in {target} has no transitions to {tpl_open_page:#x}")
        target_stock_tables[target] = (t_rows, t_events, tpl_trans)

    # Validate active domain leaf sub-page entry handlers, and extract the canonical
    # clean leaf sub-page OK transition table from 0x114 (contains 0x2b2/0x2b7/0x2da
    # -> 0x6e3 pop-back and pure generic 0x403bc8xx navigation handlers; avoids
    # page-specific quirks such as 0x0BC missing hardware OK event 0x2b7).
    for dom in used_domains:
        dm = MENU_SUB_DOMAINS[dom]
        require(
            u64(dm["entry_ptr_va"]) == FW_FUNCS[dm["fw_entry_key"]],
            f"Unexpected {dom} sub-page entry handler",
        )
    sub_ev0 = u64(FW_DATA.STOCK_SUB_EVENTS)
    canonical_sub_tr = read_event_table(img, sub_ev0)
    canonical_ok_fn = FW_FUNCS["fw_sub_ok"]
    require(
        any(r[0] == FW_DATA.OK_EVENT_CODE and r[1] == canonical_ok_fn for r in canonical_sub_tr),
        f"Expected stock OK handler {canonical_ok_fn:#x} on canonical sub-page 0x114",
    )

    guard_2ae = FW_FUNCS["fw_event_guard_2ae"]
    parent_guard = FW_FUNCS["fw_parent_guard"]

    def fmt_parent_trans(
        tpl_trans: list[tuple[int, int, int, int]],
        tpl_open_page: int,
        target_sub_page: int,
        open_fn: str,
        g0: str,
        gp: str,
    ) -> list[str]:
        out = []
        for e, h, g, f in tpl_trans:
            is_open = (f == tpl_open_page)
            h_expr = f"Z52_FN({open_fn})" if is_open else f"{h:#x}ull"
            f_val = target_sub_page if is_open else f
            if e == 0x2AE:
                g_expr = f"{guard_2ae:#x}ull"
            elif is_open:
                g_expr = gp if g else g0
            else:
                g_expr = f"{g:#x}ull"
            out.append(f"    {{{e:#x}ull, {h_expr}, {g_expr}, {f_val:#x}ull}},")
        return out

    leaf_slots = TextSlotAllocator(MENU_SLOT_SUB_TITLE - MENU_LIST_CAPACITY - 1, MENU_SLOT_SUB_TITLE - 1)
    subtitle = leaf_slots.reserve("menu:subtitle", 1)
    list_base = leaf_slots.reserve("menu:scroll", MENU_LIST_CAPACITY)
    managers = any(item["kind"] == "manager" for item in allocated)
    lines: list[str] = [
        f"#define Z52_HAS_MANAGER {int(managers)}",
        f"#define Z52_LIST_BASE {list_base}u",
        f"#define Z52_LIST_SUBTITLE {subtitle}u",
        "#define Z52_LIST_SUBTITLE_WIDGET 0x7fcu",
        "/* Auto-generated at build time from stock eg2270_0120i0.bi. Do not edit or commit. */",
        "#ifndef Z52_MENU_GEN_H",
        "#define Z52_MENU_GEN_H",
        "",
        f"#define Z52_MENU_ITEM_COUNT      {len(allocated)}u",
        f"#define Z52_SLOT_SUB_TITLE       {MENU_SLOT_SUB_TITLE}u",
        f"#define Z52_SLOT_SUB_OPT_BASE    {MENU_SLOT_SUB_OPT_BASE}u",
        f"#define Z52_MENU_SLOT_FONT_FIRST {subtitle}u",
        f"#define Z52_MENU_SLOT_FONT_LAST  {MENU_SLOT_MAX}u",
    ]
    for target in MENU_VALID_TARGETS:
        meta = MENU_TARGET_META[target]
        has_t = 1 if by_target[target] else 0
        reused_cnt = sum(1 for it in by_target[target] if it["reused_stock_row"] is not None)
        total_t = meta["stock_count"] + len(by_target[target]) - reused_cnt
        lines.append(f"#define {meta['has_macro']:<28} {has_t}u")
        lines.append(f"#define {meta['total_macro']:<28} {total_t}u")

    lines.extend(["", "/* Feature menu callbacks */"])
    declared_cbs: set[str] = set()
    for item in allocated:
        if item["get_fn"] not in declared_cbs:
            declared_cbs.add(item["get_fn"])
            lines.append(f"extern uint32_t    {item['get_fn']}(void);")
        if item["pick_fn"] not in declared_cbs:
            declared_cbs.add(item["pick_fn"])
            lines.append(f"extern void        {item['pick_fn']}(uint32_t idx);")
        if item["on_open_fn"] and item["on_open_fn"] not in declared_cbs:
            declared_cbs.add(item["on_open_fn"])
            lines.append(f"extern void        {item['on_open_fn']}(void);")
        if item["get_option_label_fn"] and item["get_option_label_fn"] not in declared_cbs:
            declared_cbs.add(item["get_option_label_fn"])
            lines.append(f"extern const char *{item['get_option_label_fn']}(uint32_t idx);")
        if item["get_short_label_fn"] and item["get_short_label_fn"] not in declared_cbs:
            declared_cbs.add(item["get_short_label_fn"])
            lines.append(f"extern const char *{item['get_short_label_fn']}(uint32_t idx);")
        if item["on_parent_refresh_fn"] and item["on_parent_refresh_fn"] not in declared_cbs:
            declared_cbs.add(item["on_parent_refresh_fn"])
            lines.append(f"extern void        {item['on_parent_refresh_fn']}(void *window);")

    lines.extend(["", "/* Per-item open trampoline declarations */"])
    for item in allocated:
        lines.append(f"static void z52_menu_open_item_{item['index']}(struct z52_nav *n);")

    lines.extend(["", "/* Parent transition tables (strictly domain-isolated) */"])
    for target in MENU_VALID_TARGETS:
        if not by_target[target]:
            continue
        meta = MENU_TARGET_META[target]
        restore_row = meta.get("restore_stock_sub_row")
        if restore_row is not None:
            _, _, tpl_trans = target_stock_tables[target]
            dm = MENU_SUB_DOMAINS[meta["sub_domain"]]
            lines.extend([
                f"static const uint64_t z52_menu_trans_stock_{target}[{len(tpl_trans)}][4] = {{",
                *fmt_parent_trans(
                    tpl_trans,
                    meta["tpl_open_page"],
                    dm["page_id"],
                    "z52_menu_restore_stock_sub",
                    "0ull",
                    f"{parent_guard:#x}ull",
                ),
                "};",
            ])

    for item in allocated:
        idx = item["index"]
        target = item["target"]
        meta = MENU_TARGET_META[target]
        dm = MENU_SUB_DOMAINS[item["sub_domain"]]
        _, _, tpl_trans = target_stock_tables[target]
        lines.extend([
            f"static const uint64_t z52_menu_trans_item_{idx}[{len(tpl_trans)}][4] = {{",
            *fmt_parent_trans(
                tpl_trans,
                meta["tpl_open_page"],
                dm["page_id"],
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
        t_rows, t_events, _ = target_stock_tables[target]
        row_tpl = t_rows[meta["tpl_row_idx"]]
        r10 = meta.get("force_r10", row_tpl[10])
        restore_row = meta.get("restore_stock_sub_row")
        consumed_rows = {it["reused_stock_row"] for it in t_items if it["reused_stock_row"] is not None}
        total_rows = meta["stock_count"] + len(t_items) - len(consumed_rows)

        inserts_after: dict[int, list[dict]] = {}
        for item in t_items:
            inserts_after.setdefault(item["after_stock_row"], []).append(item)

        lines.extend([
            "",
            f"/* Expanded {total_rows}-row {meta['label']} table */",
            f"const uint32_t {meta['rows_sym']}[{total_rows}][11] = {{",
        ])
        for i, r in enumerate(t_rows):
            if i not in consumed_rows:
                lines.append(f"    {fmt_c_row(r)}, /* stock {i} */")
            for item in inserts_after.get(i, ()):
                custom_row = (
                    item["label_slot"],
                    0xFFFF,
                    0xFFFF,
                    row_tpl[3],
                    row_tpl[4] | 0x200 | 0x0D,  # dynamic label slot + right-column value widget
                    item["value_slot"],
                    item["parent_item_id"],
                    row_tpl[7],
                    row_tpl[8],
                    row_tpl[9],
                    r10,
                )
                lines.append(f"    {fmt_c_row(custom_row)}, /* custom: {item['id']} */")
        lines.append("};")
        lines.append(f'_Static_assert(sizeof({meta["rows_sym"]}) == {total_rows}u * 44u, "{target} row table size");')

        lines.extend([
            "",
            f"/* Expanded {total_rows}-entry {meta['label']} event-table pointer array */",
            f"const uint64_t {meta['events_sym']}[{total_rows}] = {{",
        ])
        for i, ev in enumerate(t_events):
            if i not in consumed_rows:
                if restore_row is not None and i == restore_row:
                    lines.append(f"    Z52_FN(z52_menu_trans_stock_{target}), /* stock {i} */")
                else:
                    lines.append(f"    {ev:#x}ull, /* stock {i} */")
            for item in inserts_after.get(i, ()):
                lines.append(f"    Z52_FN(z52_menu_trans_item_{item['index']}), /* custom: {item['id']} */")
        lines.append("};")

    # Emit shared canonical leaf sub-page OK transition tables (used by all 4 domains)
    panel_sub_tr = [
        (e, h, g, 0x6E2 if h == canonical_ok_fn else f)
        for (e, h, g, f) in canonical_sub_tr
    ]
    lines.extend([
        "",
        "/* Canonical leaf sub-page OK transition table (0x2b2/0x2b7/0x2da -> z52_menu_pick_custom -> 0x6e3) */",
        *emit_c_event_table("z52_menu_ok_trans", canonical_sub_tr, {canonical_ok_fn: "z52_menu_pick_custom"}),
        "",
        "/* Cyclic detail panel transition table (stays on sub-page on OK/Right/Touch; Left/MENU exits) */",
        *emit_c_event_table("z52_menu_panel_trans", panel_sub_tr, {canonical_ok_fn: "z52_menu_pick_custom"}),
    ])

    if managers:
        left = next(h for e, h, g, f in panel_sub_tr if e == 0x2B1 and f == 0x6E3)
        nested = [(e, h, g, 0x6E2 if h == left else f) for e, h, g, f in panel_sub_tr]
        lines.extend(emit_c_event_table("z52_nested_trans", nested, {
            canonical_ok_fn: "z52_menu_pick_custom", left: "z52_menu_back_custom"}))
        lines.append(f"static const uint64_t z52_nested_events[{MENU_LIST_CAPACITY}] = {{")
        lines.extend(["    Z52_FN(z52_nested_trans),"] * MENU_LIST_CAPACITY)
        lines.append("};")

    lines.extend([
        "",
        "/* Shared clean leaf sub-page visual elements (title bound to Z52_SLOT_SUB_TITLE) */",
        "static const uint32_t z52_menu_sub_elements[4][17] = {",
    ])
    for e in elements:
        patched = (MENU_SLOT_SUB_TITLE if e[1] == 1 else e[0], 2 if e[1] == 1 else e[1], *e[2:])
        lines.append(f"    {fmt_c_row(patched)},")
    lines.append("};")

    if managers:
        # Reuse the native title element in the spare line above short lists.
        # It is outside the row table, so it can never receive the cursor.
        title = list(next(e for e in elements if e[1] == 1))
        title[0], title[1], title[14] = subtitle, 2, 0x7FC
        for off in (6, 8):
            title[off] += 58 << 16
            title[off + 1] = ((title[off + 1] + (58 << 16)) & 0xFFFF0000) | 704
        lines.append("static const uint32_t z52_manager_elements[5][17] = {")
        for e in elements[:-1]:
            patched = (MENU_SLOT_SUB_TITLE, 2, *e[2:]) if e[1] == 1 else e
            lines.append(f"    {fmt_c_row(patched)},")
        lines.extend([f"    {fmt_c_row(title)},", "    {0},", "};"])

    # Per-item option rows, event tables, and full + short string arrays
    for item in allocated:
        idx = item["index"]
        n_opt = item["capacity"]
        base = list_base if item["kind"] in ("list", "manager") else MENU_SLOT_SUB_OPT_BASE
        ok_sym = "z52_menu_panel_trans" if item["kind"] in ("panel", "manager") else "z52_menu_ok_trans"
        lines.append("")
        lines.append(
            f"/* Custom item {idx}: {item['id']} "
            f"(target={item['target']}, domain={item['sub_domain']}, kind={item['kind']}) */"
        )
        lines.append(f"static const uint32_t z52_menu_items_item_{idx}[{n_opt}][11] = {{")
        # Stock photo reset row has the trailing chevron without a value widget.
        manager = item["kind"] == "manager"
        for oi in range(n_opt):
            opt_row = (
                base + oi,
                sub_item0[1],
                sub_item0[2],
                sub_item0[3],
                sub_item0[4] | 0x200 | (0x40 if manager else 0),
                sub_item0[5],
                item["opt_item_base"] + oi,
                0x40004 if manager else sub_item0[7],
                sub_item0[8],
                sub_item0[9],
                sub_item0[10],
            )
            lines.append(f"    {fmt_c_row(opt_row)},")
        lines.append("};")
        lines.append(f"static const uint64_t z52_menu_events_item_{idx}[{n_opt}] = {{")
        for _ in range(n_opt):
            lines.append(f"    Z52_FN({ok_sym}),")
        lines.append("};")
        lines.append(f"static const char *const z52_menu_opt_labels_{idx}[{n_opt}] = {{")
        for opt in item["options"]:
            lines.append(f"    {json.dumps(opt)},")
        lines.append("};")
        lines.append(f"static const char *const z52_menu_short_labels_{idx}[{n_opt}] = {{")
        for sopt in item["short_options"]:
            lines.append(f"    {json.dumps(sopt)},")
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
        sub_dom_macro = MENU_SUB_DOMAINS[item["sub_domain"]]["code"]
        lines.extend([
            "    {",
            f"        .title          = {json.dumps(item['title'])},",
            f"        .options        = z52_menu_opt_labels_{idx},",
            f"        .short_options  = z52_menu_short_labels_{idx},",
            f"        .option_count   = {len(item['options'])}u,",
            f"        .kind           = {kind_macro},",
            f"        .target         = {target_macro},",
            f"        .sub_domain     = {sub_dom_macro},",
            f"        .parent_item_id = {item['parent_item_id']}u,",
            f"        .opt_item_base  = {item['opt_item_base']}u,",
            f"        .label_slot     = {item['label_slot']}u,",
            f"        .value_slot     = {item['value_slot']}u,",
            f"        .sub_items      = z52_menu_items_item_{idx},",
            f"        .sub_events     = z52_menu_events_item_{idx},",
            f"        .get_value        = {item['get_fn']},",
            f"        .on_pick          = {item['pick_fn']},",
            f"        .on_open          = {item['on_open_fn'] or 'NULL'},",
            f"        .get_option_label  = {item['get_option_label_fn'] or 'NULL'},",
            f"        .get_short_label   = {item['get_short_label_fn'] or 'NULL'},",
            f"        .on_parent_refresh = {item['on_parent_refresh_fn'] or 'NULL'},",
            "    },",
        ])
    lines.append("};")
    lines.append("")

    # Data-driven parent & domain sub-page entry/refresh trampolines (only emitted for active targets!)
    lines.append("/* Active parent menu entry/refresh trampolines */")
    for target in MENU_VALID_TARGETS:
        if not by_target[target]:
            continue
        meta = MENU_TARGET_META[target]
        t_macro = MENU_TARGET_CODES[target]
        unhide_flag = 1 if meta.get("unhide_custom_on_entry") else 0
        lines.append(
            f"uint64_t {meta['hook_entry_sym']}(void *window) "
            f"{{ return z52_menu_parent_entry(window, {t_macro}, {meta['fw_entry_key']}, {unhide_flag}u); }}"
        )
        lines.append(
            f"uint64_t {meta['hook_refresh_sym']}(void *window) "
            f"{{ return z52_menu_parent_refresh(window, {t_macro}, {meta['fw_refresh_key']}); }}"
        )

    lines.append("")
    lines.append("/* Active domain leaf sub-page entry trampolines */")
    for dom in used_domains:
        dm = MENU_SUB_DOMAINS[dom]
        lines.append(
            f"uint64_t {dm['hook_entry_sym']}(void *window) "
            f"{{ return z52_menu_sub_entry_domain(window, {dm['code']}, {dm['fw_entry_key']}); }}"
        )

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


def apply_menu_hooks(builder: PatchBuilder, ctx: BuildContext, menu_specs: list[MenuItemSpec]) -> None:
    """Install .data menu descriptor & handler hooks for all active targets and domains."""
    if not menu_specs:
        return
    counts_by_target = {t: 0 for t in MENU_VALID_TARGETS}
    for spec in menu_specs:
        counts_by_target[spec.target] += 1

    for target in MENU_VALID_TARGETS:
        added = counts_by_target[target]
        if added == 0:
            continue
        meta = MENU_TARGET_META[target]
        reused = min(added, len(meta.get("reuse_hidden_items", ())))
        total_rows = meta["stock_count"] + added - reused
        builder.put_u64(
            meta["rows_ptr_va"],
            ctx.symbols[meta["rows_sym"]],
            f"{target} menu rows pointer -> {meta['rows_sym']} ({total_rows} rows)",
            expected=meta["stock_rows"],
        )
        builder.put_u64(
            meta["events_ptr_va"],
            ctx.symbols[meta["events_sym"]],
            f"{target} menu events pointer -> {meta['events_sym']} ({total_rows} rows)",
            expected=meta["stock_events"],
        )
        if total_rows != meta["stock_count"]:
            builder.put_u16(
                meta["count_va"],
                total_rows,
                f"{target} menu row count: {meta['stock_count']} -> {total_rows}",
                expected=meta["stock_count"],
            )
        builder.put_u64(
            meta["entry_ptr_va"],
            ctx.symbols[meta["hook_entry_sym"]],
            f"{target} menu entry handler -> {meta['hook_entry_sym']}",
            expected=FW_FUNCS[meta["fw_entry_key"]],
        )
        builder.put_u64(
            meta["refresh_ptr_va"],
            ctx.symbols[meta["hook_refresh_sym"]],
            f"{target} menu refresh handler -> {meta['hook_refresh_sym']}",
            expected=FW_FUNCS[meta["fw_refresh_key"]],
        )

    for dom in active_sub_domains(menu_specs):
        dm = MENU_SUB_DOMAINS[dom]
        builder.put_u64(
            dm["entry_ptr_va"],
            ctx.symbols[dm["hook_entry_sym"]],
            f"{dom} leaf sub-page {dm['page_id']:#x} entry handler -> {dm['hook_entry_sym']}",
            expected=FW_FUNCS[dm["fw_entry_key"]],
        )

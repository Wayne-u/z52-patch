#!/usr/bin/env python3
"""Build Nikon Z5 II C1.20 firmware with z52_gate + Multi-Log (S-Log3 / Log3G10) + Video Menu module.

Generates stock-derived menu tables from the stock eg2270_0120i0.bi image, compiles and links
runtime/z52_gate.c + z52_log.c + z52_osd.c + z52_menu.c into cave_primary, extends the loader
.text boundary to 0x40BF0000, installs the verified BL hooks and Video Recording Menu .data
descriptors, repacks the full encrypted firmware, and runs independent verification.

Outputs (in build/log/):
  - eg2270_log.bi
  - Z5_2_0120_log.bin.DO_NOT_FLASH
  - manifest.json
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from z52patch import PatchBuilder

# Z5 II C1.20 verified Video Recording Menu & Sub-page addresses
VIDEO_ROWS_PTR_VA   = 0x0A028C35E0
VIDEO_EVENTS_PTR_VA = 0x0A028C35E8
VIDEO_COUNT_VA      = 0x0A028C35F0
STOCK_VIDEO_ROWS    = 0x43A953E0
STOCK_VIDEO_EVENTS  = 0x43A95BC8
STOCK_VIDEO_COUNT   = 46

VIDEO_ENTRY_PTR_VA   = 0x0A028ECF78
VIDEO_REFRESH_PTR_VA = 0x0A028ECF98
STOCK_VIDEO_ENTRY    = 0x4057DAFC
STOCK_VIDEO_REFRESH  = 0x4057DE04

SUB_PAGE_VA        = 0x0A028C3A80
STOCK_SUB_ELEMENTS = 0x43A998D0
STOCK_SUB_ITEMS    = 0x43A999E0
STOCK_SUB_EVENTS   = 0x43A99A38
STOCK_SUB_COUNT    = 2
SUB_ENTRY_PTR_VA   = 0x0A028ED2C0
STOCK_SUB_ENTRY    = 0x40577910

EVENT_TERM_CODE = 1015  # 0x3F7 on Z5 II C1.20
OPEN_SUBPAGE    = 0x114
OK_EVENT_CODE   = 690   # 0x2B2 on Z5 II C1.20
PARENT_GUARD    = 0x403BC8F4

# Z5 II C1.20 verified NCTG colour metadata descriptor table slots (.data)
NCTG_TONE_TAG_PTR_VA = 0x0A02987DB0
STOCK_NCTG_TONE_TAG  = 0x406DB6DC
NCTG_PC_NAME_PTR_VA  = 0x0A02988770
STOCK_NCTG_PC_NAME   = 0x406DC41C


def generate_menu_stock_header(img, out_path: Path) -> None:
    """Extract and validate stock Z5 II C1.20 Video Menu tables into a build-time C header."""
    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    def read_event_table(at: int) -> list[tuple[int, int, int, int]]:
        out = []
        for i in range(80):
            r = struct.unpack("<4Q", img.read(at + i * 32, 32))
            out.append(r)
            if r[0] == EVENT_TERM_CODE:
                return out
        raise ValueError(f"Unterminated event table at {at:#x}")

    assert u64(VIDEO_ROWS_PTR_VA) == STOCK_VIDEO_ROWS, "Unexpected VIDEO_ROWS pointer"
    assert u64(VIDEO_EVENTS_PTR_VA) == STOCK_VIDEO_EVENTS, "Unexpected VIDEO_EVENTS pointer"
    assert u16(VIDEO_COUNT_VA) == STOCK_VIDEO_COUNT, "Unexpected VIDEO_COUNT"
    assert u64(SUB_PAGE_VA + 8) == STOCK_SUB_ELEMENTS, "Unexpected SUB_ELEMENTS"
    assert u64(SUB_PAGE_VA + 16) == STOCK_SUB_ITEMS, "Unexpected SUB_ITEMS"
    assert u64(SUB_PAGE_VA + 24) == STOCK_SUB_EVENTS, "Unexpected SUB_EVENTS"
    assert u16(SUB_PAGE_VA + 32) == STOCK_SUB_COUNT, "Unexpected SUB_COUNT"
    assert u64(VIDEO_ENTRY_PTR_VA) == STOCK_VIDEO_ENTRY, "Unexpected VIDEO_ENTRY"
    assert u64(VIDEO_REFRESH_PTR_VA) == STOCK_VIDEO_REFRESH, "Unexpected VIDEO_REFRESH"
    assert u64(SUB_ENTRY_PTR_VA) == STOCK_SUB_ENTRY, "Unexpected SUB_ENTRY"

    rows = [struct.unpack("<11I", img.read(STOCK_VIDEO_ROWS + i * 44, 44)) for i in range(STOCK_VIDEO_COUNT)]
    events = list(struct.unpack(f"<{STOCK_VIDEO_COUNT}Q", img.read(STOCK_VIDEO_EVENTS, STOCK_VIDEO_COUNT * 8)))

    assert rows[9][6] == 0x3011, f"Unexpected stock row 9 item id: {rows[9][6]:#x}"
    nraw_trans = read_event_table(events[9])
    opens = [r for r in nraw_trans if r[3] == OPEN_SUBPAGE]
    assert opens and all(r[2] in (0, PARENT_GUARD) for r in opens), "Unexpected row 9 transitions"

    elements = [struct.unpack("<17I", img.read(STOCK_SUB_ELEMENTS + i * 68, 68)) for i in range(4)]
    assert sum(1 for e in elements if e[1] == 1) == 1, "Expected exactly 1 title element in SUB_ELEMENTS"

    sub_item0 = struct.unpack("<11I", img.read(STOCK_SUB_ITEMS, 44))
    sub_ev_ptr = u64(STOCK_SUB_EVENTS)
    sub_trans = read_event_table(sub_ev_ptr)
    ok_handlers = {r[1] for r in sub_trans if r[0] == OK_EVENT_CODE}
    assert len(ok_handlers) == 1 and next(iter(ok_handlers)) == 0x4057797C, f"Unexpected sub OK handler: {ok_handlers}"
    sub_ok = next(iter(ok_handlers))

    u = lambda v: f"{v:#x}u"
    ull = lambda v: f"{v:#x}ull"
    lines = [
        "/* Auto-generated at build time from stock eg2270_0120i0.bi. Do not commit. */",
        "#define Z52_MENU_STOCK_TABLES 1",
    ]
    for i, r in enumerate(rows):
        lines.append(f"#define Z52_MENU_ROW_{i}(X) X({','.join(u(w) for w in r)})")
    for i, e in enumerate(events):
        lines.append(f"#define Z52_MENU_EVENT_{i} {ull(e)}")
    lines.append(f"#define Z52_MENU_NRAW_ROWS {len(nraw_trans)}u")
    lines.append("#define Z52_MENU_NRAW(X) " + " ".join(f"X({','.join(ull(w) for w in r)})" for r in nraw_trans))
    lines.append(f"#define Z52_MENU_SUB_ROWS {len(sub_trans)}u")
    lines.append("#define Z52_MENU_SUB_EVENTS(X) " + " ".join(f"X({','.join(ull(w) for w in r)})" for r in sub_trans))
    lines.append(f"#define Z52_MENU_SUB_OK {ull(sub_ok)}")
    lines.append("#define Z52_MENU_ELEMENTS(X) " + " ".join(f"X({','.join(u(w) for w in e)})" for e in elements))
    lines.append(f"#define Z52_MENU_SUB_ITEM(X,slot,id) X(slot,id,{','.join(u(w) for w in sub_item0)})")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--lang",
        choices=["zh", "stock"],
        default="zh",
        help="Default fallback UI language for lang[0] slot (zh=Simplified Chinese, stock=Japanese)",
    )
    args = ap.parse_args()

    out_dir = ROOT / "build" / "log"
    runtime_dir = ROOT / "runtime"

    if not (runtime_dir / "z52_log_tables.h").exists():
        raise FileNotFoundError("Missing runtime/z52_log_tables.h; run tools/gen_z52_log_tables.py first")

    builder = PatchBuilder()

    print("[1/4] Generating stock-derived Z5 II video menu tables header...")
    stock_hdr = out_dir / "z52_menu_stock_tables.h"
    generate_menu_stock_header(builder.img, stock_hdr)

    print("[2/4] Compiling & linking z52_gate + z52_log + z52_menu into cave_primary...")
    syms = builder.inject_c(
        [
            runtime_dir / "z52_gate.c",
            runtime_dir / "z52_log.c",
            runtime_dir / "z52_menu.c",
        ],
        "z52_gate + z52_log (S-Log3 / Log3G10 / View Assist) + z52_menu (Video Menu Log type)",
        entry="z52_gate_periodic_trampoline",
        include_dirs=[runtime_dir, out_dir],
    )
    print(
        f"      Exported {len(syms)} symbols "
        f"(entry={syms['z52_gate_periodic_trampoline']:#x}, "
        f"z52_log_tick={syms['z52_log_tick']:#x}, "
        f"z52_menu_rows={syms['z52_menu_rows']:#x})"
    )

    print("[3/4] Installing verified BL hooks & Video Recording Menu .data descriptors...")
    builder.hook_bl(
        0x41013668,
        0x40F11720,
        syms["z52_gate_periodic_trampoline"],
        "hook steady-state periodic call 0x41013668 -> z52_gate_periodic_trampoline",
    )
    builder.hook_bl(
        0x40E86A04,
        0x40C8F574,
        syms["z52_gate_boot_trampoline"],
        "hook early battery-temp call 0x40E86A04 -> z52_gate_boot_trampoline",
    )

    # Video Recording Menu: insert Log type row (46 -> 47 rows) + hook entry/refresh/sub_entry
    builder.img.put(
        VIDEO_ROWS_PTR_VA,
        struct.pack("<Q", syms["z52_menu_rows"]),
        "video menu rows pointer -> z52_menu_rows (47 rows)",
        expected=struct.pack("<Q", STOCK_VIDEO_ROWS),
    )
    builder.img.put(
        VIDEO_EVENTS_PTR_VA,
        struct.pack("<Q", syms["z52_menu_events"]),
        "video menu events pointer -> z52_menu_events (47 rows)",
        expected=struct.pack("<Q", STOCK_VIDEO_EVENTS),
    )
    builder.img.put(
        VIDEO_COUNT_VA,
        struct.pack("<H", STOCK_VIDEO_COUNT + 1),
        "video menu row count: 46 -> 47",
        expected=struct.pack("<H", STOCK_VIDEO_COUNT),
    )
    builder.img.put(
        VIDEO_ENTRY_PTR_VA,
        struct.pack("<Q", syms["z52_menu_video_entry"]),
        "video menu entry handler -> z52_menu_video_entry",
        expected=struct.pack("<Q", STOCK_VIDEO_ENTRY),
    )
    builder.img.put(
        VIDEO_REFRESH_PTR_VA,
        struct.pack("<Q", syms["z52_menu_video_refresh"]),
        "video menu refresh handler -> z52_menu_video_refresh",
        expected=struct.pack("<Q", STOCK_VIDEO_REFRESH),
    )
    builder.img.put(
        SUB_ENTRY_PTR_VA,
        struct.pack("<Q", syms["z52_menu_sub_entry"]),
        "sub-page 0x114 entry handler -> z52_menu_sub_entry",
        expected=struct.pack("<Q", STOCK_SUB_ENTRY),
    )

    # NCTG colour metadata hooks (.data function pointers)
    builder.img.put(
        NCTG_TONE_TAG_PTR_VA,
        struct.pack("<Q", syms["z52_nctg_tone_tag"]),
        "NCTG desc[17] tone tag writer -> z52_nctg_tone_tag",
        expected=struct.pack("<Q", STOCK_NCTG_TONE_TAG),
    )
    builder.img.put(
        NCTG_PC_NAME_PTR_VA,
        struct.pack("<Q", syms["z52_nctg_pc_name"]),
        "NCTG desc[56] 0x2000023 picture-control name writer -> z52_nctg_pc_name",
        expected=struct.pack("<Q", STOCK_NCTG_PC_NAME),
    )

    if args.lang == "zh":
        print("      Redirecting default UI language slot[0] (JP) -> slot[8] (Simplified Chinese + SC font)...")
        builder.img.put(
            0x431F84F0,
            struct.pack("<Q", 0x431BA750),
            "default UI language[0] offset table -> Simplified Chinese (lang[8])",
            expected=struct.pack("<Q", 0x431A2E50),
        )
        builder.img.put(
            0x438777C0,
            struct.pack("<Q", 0x433DA960),
            "default UI language[0] string blob -> Simplified Chinese (lang[8])",
            expected=struct.pack("<Q", 0x431F85D8),
        )
        builder.img.put(
            0x4388CE38,
            struct.pack("<Q", 0x4387D6E0),
            "default UI language[0] aux table -> Simplified Chinese (lang[8])",
            expected=struct.pack("<Q", 0x438778A8),
        )
        for i in range(18):
            style_va = 0x429A8400 + i * 0xE8
            jp_desc = builder.img.read(style_va, 8)
            zh_desc = builder.img.read(style_va + 8 * 8, 8)
            if jp_desc != zh_desc:
                builder.img.put(
                    style_va,
                    zh_desc,
                    f"font style[{i}] lang[0] -> Simplified Chinese font (lang[8])",
                    expected=jp_desc,
                )

    print("[4/4] Finalizing, repacking, and running independent verification...")
    manifest = builder.build_and_verify(
        out_dir,
        name="log",
        new_eg_name="eg2270_0120l0.bi",
        do_not_flash_suffix=True,
    )
    print(json.dumps(manifest["verification"], indent=2))
    print(f"\n[+] Built & verified: {manifest['eg_output']}")
    print(f"    Package:          {manifest['package_output']}")
    print(f"    Cave used:        {manifest['cave_used_bytes']} bytes")


if __name__ == "__main__":
    main()

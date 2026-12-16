"""6K/4K OpenGate & 16:9 N-RAW + Low-Bitrate V60 Quality Tiers feature.

Native Nikon Menu Integration (100% self-contained inside this feature module):
- Video file type (0x111): unhides & relabels slot 1 (0x2FE1) as "N-RAW 12-bit 3:2 (NEV)"
  with synced SDR / N-Log tone mode support.
- Frame size/frame rate (0x113): exposes native-icon 6K & 4K FX 30p/25p/24p rows
  (6048x4032 / 4032x2688 for 3:2 OpenGate; 6048x3402 / 4032x2268 for 16:9 N-RAW),
  setting stock size slot 0x05000F4E natively (6 for 6K, 4 for 4K).
- Video Recording Menu (0x105): declares "Video quality (N-RAW)" at stock row 9 position
  with short right-column values (NORM / BASC / LOW / FINE).

All concrete Z5 II C1.20 firmware addresses come strictly from Layer 1
(firmware/z52_c120/symbols.py & firmware/z52_c120/z52_og_addrs.py).
"""
from __future__ import annotations

import struct
from pathlib import Path

from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS, FW_HOOKS
from firmware.z52_c120.z52_og_addrs import (
    OG_CLASSIFY_CALLEE,
    OG_CLASSIFY_SITES,
    OG_DIMS_CALLEE,
    OG_DIMS_SITES,
    OG_NRAW_BUDGET_CALLEE,
    OG_NRAW_BUDGET_SITES,
    OG_NRAW_HEADER_CALLEE,
    OG_NRAW_HEADER_SITES,
    OG_PLAN_EXTRA_SITES,
    OG_PLAN_TYPE_MOV_CALLEE,
    OG_PLAN_TYPE_MOV_SITE,
    OG_SENS_COPY_SITE,
    OG_SENS_MEMCPY_CALLEE,
    OG_SIZE_4K_SITE,
    OG_SIZE_4K_TARGET,
    OG_SIZE_6K_SITE,
    OG_SIZE_6K_TARGET,
)
from z52patch.builder import BuildContext, Feature, MenuItemSpec
from z52patch.hooks import HookSpec
from z52patch.image import Image, require
from z52patch.menu_gen import (
    emit_c_event_table,
    fmt_c_row,
    read_event_table,
    read_page_rows_events,
)

FEAT_DIR = Path(__file__).resolve().parent

# Layer-1 sourced Z5 II C1.20 hook sites (re-exported for tests & manifest)
NRAW_RATE_ROW_CALLEE = FW_FUNCS["fw_nraw_rate_row"]
NRAW_RATE_ROW_SITES = tuple(FW_HOOKS[f"nraw_rate_{i}"][0] for i in range(4))

OG_ACTIVE_GEOM_CALLEE = FW_FUNCS["fw_og_active_geom"]
OG_ACTIVE_GEOM_SITES = tuple(FW_HOOKS[f"og_active_{i}"][0] for i in range(3))

OG_CODED_GEOM_CALLEE = FW_FUNCS["fw_og_coded_geom"]
OG_CODED_GEOM_SITES = tuple(FW_HOOKS[f"og_coded_{i}"][0] for i in range(2))

OG_REDUCED_GEOM_CALLEE = FW_FUNCS["fw_og_reduced_geom"]
OG_REDUCED_GEOM_SITES = tuple(FW_HOOKS[f"og_reduced_{i}"][0] for i in range(5))

OG_PLAN_CALLEE = FW_FUNCS["fw_og_plan"]
OG_PLAN_SITES = (
    (FW_HOOKS["og_plan_0"][0], "bl"),
    *OG_PLAN_EXTRA_SITES,
)

# Row indices in 0x113 (Frame size/frame rate, 127 rows) for FX 6K & 4K N-RAW (30p/25p/24p)
FSFR_FX_6K_ROWS = (75, 76, 77)  # item IDs 0x305E, 0x305F, 0x3060 (native 6K 30/25/24p icons)
FSFR_FX_4K_ROWS = (87, 88, 89)  # item IDs 0x3063, 0x3064, 0x3065 (native 4K 30/25/24p icons)


def estimate_nraw_bitrate(width: int, height: int, factor_x10: int, fps: int = 24) -> tuple[int, int, bool]:
    """Compute (est_mbps, est_mb_per_s, v60_safe) matching nraw_opengate.c integer math."""
    raw_bps = (width * height * fps * factor_x10 * 106) // 1000
    mbps = (raw_bps + 500_000) // 1_000_000
    mb_s = (mbps + 4) // 8
    return mbps, mb_s, (mb_s <= 60)


def generate_vft_fsfr_header(img: Image, out_path: Path, vft_slot: int, fsfr_slot_base: int) -> None:
    """Extract stock 0x111 (Video file type) & 0x113 (Frame size/frame rate) tables and emit C header."""

    def u64(va: int) -> int:
        return struct.unpack("<Q", img.read(va, 8))[0]

    def u16(va: int) -> int:
        return struct.unpack("<H", img.read(va, 2))[0]

    # Validate stock 0x111 (Video file type)
    require(u64(FW_DATA.VFT_ROWS_PTR_VA) == FW_DATA.STOCK_VFT_ROWS, "Unexpected 0x111 VFT_ROWS")
    require(u64(FW_DATA.VFT_EVENTS_PTR_VA) == FW_DATA.STOCK_VFT_EVENTS, "Unexpected 0x111 VFT_EVENTS")
    require(u16(FW_DATA.VFT_COUNT_VA) == FW_DATA.STOCK_VFT_COUNT, "Unexpected 0x111 VFT_COUNT")
    require(u64(FW_DATA.VFT_ENTRY_PTR_VA) == FW_FUNCS["fw_vft_entry"], "Unexpected 0x111 VFT_ENTRY")
    require(u64(FW_DATA.VFT_REFRESH_PTR_VA) == FW_FUNCS["fw_vft_refresh"], "Unexpected 0x111 VFT_REFRESH")

    vft_rows, vft_events = read_page_rows_events(
        img, FW_DATA.STOCK_VFT_ROWS, FW_DATA.STOCK_VFT_EVENTS, FW_DATA.STOCK_VFT_COUNT
    )
    require(vft_rows[0][6] == 0x2FE0 and vft_rows[1][6] == 0x2FE1, "Unexpected 0x111 N-RAW item IDs")
    vft_trans_0 = read_event_table(img, vft_events[0])
    vft_trans_1 = read_event_table(img, vft_events[1])
    fw_vft_ok = FW_FUNCS["fw_vft_ok"]
    require(any(r[1] == fw_vft_ok for r in vft_trans_0), "fw_vft_ok not found in 0x111[0]")
    require(any(r[1] == fw_vft_ok for r in vft_trans_1), "fw_vft_ok not found in 0x111[1]")

    # Validate stock 0x113 (Frame size/frame rate)
    require(u64(FW_DATA.FSFR_ROWS_PTR_VA) == FW_DATA.STOCK_FSFR_ROWS, "Unexpected 0x113 FSFR_ROWS")
    require(u64(FW_DATA.FSFR_EVENTS_PTR_VA) == FW_DATA.STOCK_FSFR_EVENTS, "Unexpected 0x113 FSFR_EVENTS")
    require(u16(FW_DATA.FSFR_COUNT_VA) == FW_DATA.STOCK_FSFR_COUNT, "Unexpected 0x113 FSFR_COUNT")
    require(u64(FW_DATA.FSFR_ENTRY_PTR_VA) == FW_FUNCS["fw_fsfr_entry"], "Unexpected 0x113 FSFR_ENTRY")

    fsfr_rows, fsfr_events = read_page_rows_events(
        img, FW_DATA.STOCK_FSFR_ROWS, FW_DATA.STOCK_FSFR_EVENTS, FW_DATA.STOCK_FSFR_COUNT
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_6K_ROWS) == (0x305E, 0x305F, 0x3060),
        "Unexpected 0x113 6K FX N-RAW item IDs",
    )
    require(
        tuple(fsfr_rows[i][6] for i in FSFR_FX_4K_ROWS) == (0x3063, 0x3064, 0x3065),
        "Unexpected 0x113 4K FX N-RAW item IDs",
    )
    fsfr_trans_87 = read_event_table(img, fsfr_events[87])
    fw_fsfr_ok = FW_FUNCS["fw_fsfr_ok"]
    require(any(r[1] == fw_fsfr_ok for r in fsfr_trans_87), "fw_fsfr_ok not found in 0x113[87]")

    lines: list[str] = [
        "/* Auto-generated native 0x111 (Video file type) & 0x113 (Frame size) tables. Do not edit. */",
        "#ifndef Z52_NRAW_VFT_FSFR_GEN_H",
        "#define Z52_NRAW_VFT_FSFR_GEN_H",
        "",
        f"#define Z52_SLOT_VFT_NRAW_3_2  {vft_slot}u",
        f"#define Z52_SLOT_FSFR_BASE     {fsfr_slot_base}u",
        "",
        *emit_c_event_table("z52_vft_trans_nraw_16_9", vft_trans_0, {fw_vft_ok: "z52_vft_pick_nraw_16_9"}),
        "",
        *emit_c_event_table("z52_vft_trans_nraw_3_2", vft_trans_1, {fw_vft_ok: "z52_vft_pick_nraw_3_2"}),
        "",
        *emit_c_event_table("z52_fsfr_trans_nraw", fsfr_trans_87, {fw_fsfr_ok: "z52_fsfr_pick_nraw"}),
        "",
        f"const uint32_t z52_vft_rows[{FW_DATA.STOCK_VFT_COUNT}][11] = {{",
    ]
    for i, r in enumerate(vft_rows):
        if i == 1:
            patched = (
                vft_slot,
                vft_rows[0][1],
                vft_rows[0][2],
                r[3],
                r[4] | 0x200,
                r[5],
                r[6],
                r[7],
                r[8],
                r[9],
                r[10],
            )
            lines.append(f"    {fmt_c_row(patched)}, /* row 1: N-RAW 12-bit 3:2 (NEV) */")
        else:
            lines.append(f"    {fmt_c_row(r)}, /* stock {i} */")
    lines.append("};")
    lines.append(f"const uint64_t z52_vft_events[{FW_DATA.STOCK_VFT_COUNT}] = {{")
    for i, ev in enumerate(vft_events):
        if i == 0:
            lines.append("    ((uint64_t)(uintptr_t)(z52_vft_trans_nraw_16_9)), /* row 0: N-RAW 16:9 */")
        elif i == 1:
            lines.append("    ((uint64_t)(uintptr_t)(z52_vft_trans_nraw_3_2)), /* row 1: N-RAW 3:2 */")
        else:
            lines.append(f"    {ev:#x}ull, /* stock {i} */")
    lines.append("};")
    lines.append("")

    fsfr_slot_map = {
        75: fsfr_slot_base + 0,
        76: fsfr_slot_base + 1,
        77: fsfr_slot_base + 2,
        87: fsfr_slot_base + 3,
        88: fsfr_slot_base + 4,
        89: fsfr_slot_base + 5,
    }
    lines.append(f"const uint32_t z52_fsfr_rows[{FW_DATA.STOCK_FSFR_COUNT}][11] = {{")
    for i, r in enumerate(fsfr_rows):
        if i in fsfr_slot_map:
            slot = fsfr_slot_map[i]
            patched = (slot, r[1], r[2], r[3], r[4] | 0x200, r[5], r[6], r[7], r[8], r[9], r[10])
            lines.append(f"    {fmt_c_row(patched)}, /* row {i}: FX N-RAW dynamic slot {slot} */")
        else:
            lines.append(f"    {fmt_c_row(r)}, /* stock {i} */")
    fsfr_nraw_rows = set(FSFR_FX_6K_ROWS) | set(FSFR_FX_4K_ROWS)
    lines.append("};")
    lines.append(f"const uint64_t z52_fsfr_events[{FW_DATA.STOCK_FSFR_COUNT}] = {{")
    for i, ev in enumerate(fsfr_events):
        if i in fsfr_nraw_rows:
            lines.append(f"    ((uint64_t)(uintptr_t)(z52_fsfr_trans_nraw)), /* row {i}: FX N-RAW pick */")
        else:
            lines.append(f"    {ev:#x}ull, /* stock {i} */")
    lines.append("};")
    lines.append("")
    lines.append("#endif /* Z52_NRAW_VFT_FSFR_GEN_H */")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class NrawOpengateFeature(Feature):
    name = "nraw_opengate"
    domain = "video"
    description = (
        "Native N-RAW 3:2 OpenGate & 6K in Video file type (0x111) + Frame size (0x113) "
        "+ Video quality (N-RAW) V60 TENC tiers"
    )
    requires = ("gate",)
    c_sources = (FEAT_DIR / "nraw_opengate.c",)
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_nraw_opengate_tick"
    ram_bytes = 768  # z52_nraw_opengate_state_t (exact 768 B, checked by _Static_assert)

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="nraw_quality",
                title="Video quality (N-RAW)",
                options=("Normal (1.5 bpp)", "Basic (1.0 bpp)", "Low (0.8 bpp)", "Fine (2.0 bpp)"),
                short_options=("NORM", "BASC", "LOW", "FINE"),
                get_fn="z52_nraw_quality_menu_get",
                pick_fn="z52_nraw_quality_menu_pick",
                after_stock_row=9,
                category="video",
                target="video",
            ),
        ]

    def generate_headers(self, ctx: BuildContext) -> None:
        vft_slot = ctx.text_slots.reserve("nraw_vft_3_2", 1)
        fsfr_base = ctx.text_slots.reserve("nraw_fsfr_fx", 6)
        generate_vft_fsfr_header(
            ctx.builder.img,
            ctx.gen_dir / "z52_nraw_vft_fsfr_gen.h",
            vft_slot=vft_slot,
            fsfr_slot_base=fsfr_base,
        )

    def apply_hooks(self, ctx: BuildContext) -> None:
        ctx.builder.put_u64(
            FW_DATA.VFT_ROWS_PTR_VA,
            ctx.symbols["z52_vft_rows"],
            "0x111 Video file type rows -> z52_vft_rows (adds N-RAW 12-bit 3:2)",
            expected=FW_DATA.STOCK_VFT_ROWS,
        )
        ctx.builder.put_u64(
            FW_DATA.VFT_EVENTS_PTR_VA,
            ctx.symbols["z52_vft_events"],
            "0x111 Video file type events -> z52_vft_events",
            expected=FW_DATA.STOCK_VFT_EVENTS,
        )
        ctx.builder.put_u64(
            FW_DATA.VFT_ENTRY_PTR_VA,
            ctx.symbols["z52_vft_entry"],
            "0x111 Video file type entry -> z52_vft_entry",
            expected=FW_FUNCS["fw_vft_entry"],
        )
        ctx.builder.put_u64(
            FW_DATA.VFT_REFRESH_PTR_VA,
            ctx.symbols["z52_vft_refresh"],
            "0x111 Video file type refresh -> z52_vft_refresh",
            expected=FW_FUNCS["fw_vft_refresh"],
        )
        ctx.builder.put_u64(
            FW_DATA.FSFR_ROWS_PTR_VA,
            ctx.symbols["z52_fsfr_rows"],
            "0x113 Frame size/frame rate rows -> z52_fsfr_rows (FX 6K & 3:2 OpenGate)",
            expected=FW_DATA.STOCK_FSFR_ROWS,
        )
        ctx.builder.put_u64(
            FW_DATA.FSFR_EVENTS_PTR_VA,
            ctx.symbols["z52_fsfr_events"],
            "0x113 Frame size/frame rate events -> z52_fsfr_events",
            expected=FW_DATA.STOCK_FSFR_EVENTS,
        )
        ctx.builder.put_u64(
            FW_DATA.FSFR_ENTRY_PTR_VA,
            ctx.symbols["z52_fsfr_entry"],
            "0x113 Frame size/frame rate entry -> z52_fsfr_entry",
            expected=FW_FUNCS["fw_fsfr_entry"],
        )

    def hooks(self) -> list[HookSpec]:
        specs: list[HookSpec] = []

        def add_pair(
            site: int,
            callee: int,
            before_fn: str,
            after_fn: str,
            purpose: str,
            kind: str = "bl",
        ) -> None:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=callee,
                    fn=before_fn,
                    stage="before",
                    priority=50,
                    purpose=f"{purpose} (before)",
                    kind=kind,
                )
            )
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=callee,
                    fn=after_fn,
                    stage="after",
                    priority=50,
                    purpose=f"{purpose} (after)",
                    kind=kind,
                )
            )

        for site in NRAW_RATE_ROW_SITES:
            add_pair(site, NRAW_RATE_ROW_CALLEE, "z52_nraw_rate_row_before", "z52_nraw_rate_row_after", "N-RAW rate-row OpenGate & tier")
        for site in OG_ACTIVE_GEOM_SITES:
            add_pair(site, OG_ACTIVE_GEOM_CALLEE, "z52_og_active_geom_before", "z52_og_active_geom_after", "OpenGate 4K/6K active geometry")
        for site in OG_CODED_GEOM_SITES:
            add_pair(site, OG_CODED_GEOM_CALLEE, "z52_og_coded_geom_before", "z52_og_coded_geom_after", "OpenGate 4K/6K coded geometry")
        for site in OG_REDUCED_GEOM_SITES:
            add_pair(site, OG_REDUCED_GEOM_CALLEE, "z52_og_reduced_geom_before", "z52_og_reduced_geom_after", "OpenGate sensor reduced readout")
        for site, kind in OG_PLAN_SITES:
            add_pair(site, OG_PLAN_CALLEE, "z52_og_plan_before", "z52_og_plan_after", "OpenGate sensor plan record", kind=kind)
        add_pair(
            OG_PLAN_TYPE_MOV_SITE,
            OG_PLAN_TYPE_MOV_CALLEE,
            "z52_og_plan_type_mov_before",
            "z52_og_plan_type_mov_after",
            "Native 6K N-RAW movie plan-type chooser",
            kind="b_call",
        )
        for site in OG_DIMS_SITES:
            add_pair(site, OG_DIMS_CALLEE, "z52_og_dims_before", "z52_og_dims_after", "OpenGate dims query multi-core race fix")
        add_pair(
            OG_SENS_COPY_SITE,
            OG_SENS_MEMCPY_CALLEE,
            "z52_og_sens_copy_before",
            "z52_og_sens_copy_after",
            "OpenGate sensor setup memcpy multi-core race fix",
        )
        specs.append(
            HookSpec(
                target_va=OG_SIZE_6K_SITE,
                orig_callee=OG_SIZE_6K_TARGET,
                fn="z52_og_size_6k_tail",
                stage="before",
                priority=50,
                purpose="OpenGate 6K size-function block tail (w20=4040, w14=4, w16=4032)",
                kind="b_tail_regs",
            )
        )
        specs.append(
            HookSpec(
                target_va=OG_SIZE_4K_SITE,
                orig_callee=OG_SIZE_4K_TARGET,
                fn="z52_og_size_4k_tail",
                stage="before",
                priority=50,
                purpose="OpenGate 4K size-function block tail (w23=4040, w20=2692, w16=2688)",
                kind="b_tail_regs",
            )
        )
        for site in OG_CLASSIFY_SITES:
            add_pair(site, OG_CLASSIFY_CALLEE, "z52_og_cls_before", "z52_og_cls_after", "OpenGate sensor-mode classifier (type 5 FX 9 -> 8)")
        for site in OG_NRAW_BUDGET_SITES:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=OG_NRAW_BUDGET_CALLEE,
                    fn="z52_og_budget_before",
                    stage="before",
                    priority=50,
                    purpose="OpenGate N-RAW ring-slot 7,763,456 B budget cap (PASS-safe)",
                )
            )
        for site in OG_NRAW_HEADER_SITES:
            add_pair(
                site,
                OG_NRAW_HEADER_CALLEE,
                "z52_og_nraw_header_before",
                "z52_og_nraw_header_after",
                "OpenGate NRAW box header (NRMT 0x01100101/0x0190000B/IFD 0x45)",
            )
        return specs

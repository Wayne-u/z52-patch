"""6K/4K OpenGate & 16:9 N-RAW + Low-Bitrate V60 Quality Tiers feature."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, MenuItemSpec
from z52patch.hooks import HookSpec

FEAT_DIR = Path(__file__).resolve().parent

# Disassembly-verified Z5 II C1.20 BL hook sites (see z52_opengate_re.md)
NRAW_RATE_ROW_CALLEE = 0x40D218C0
NRAW_RATE_ROW_SITES = (
    0x40D20224,
    0x40D215EC,
    0x40D21C74,
    0x40D24468,
)

OG_ACTIVE_GEOM_CALLEE = 0x4103E994
OG_ACTIVE_GEOM_SITES = (
    0x41034D24,
    0x41034D4C,
)

OG_CODED_GEOM_CALLEE = 0x4103E934
OG_CODED_GEOM_SITES = (
    0x410354FC,
    0x41035700,
)


def estimate_nraw_bitrate(width: int, height: int, factor_x10: int, fps: int = 24) -> tuple[int, int, bool]:
    """Compute (est_mbps, est_mb_per_s, v60_safe) matching nraw_opengate.c integer math."""
    raw_bps = (width * height * fps * factor_x10 * 106) // 1000
    mbps = (raw_bps + 500_000) // 1_000_000
    mb_s = (mbps + 4) // 8
    return mbps, mb_s, (mb_s <= 60)


class NrawOpengateFeature(Feature):
    name = "nraw_opengate"
    domain = "video"
    description = "4K/6K OpenGate (3:2) & 6K 16:9 N-RAW + Low-Bitrate V60 TENC Quality Tiers"
    requires = ("gate",)
    c_sources = (FEAT_DIR / "nraw_opengate.c",)
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_nraw_opengate_tick"
    ram_bytes = 128  # z52_nraw_opengate_state_t (exact 128 B, checked by _Static_assert)

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="nraw_quality",
                title="N-RAW quality",
                options=("Normal 1.5", "Basic 1.0", "Low 0.8", "Fine 2.0"),
                get_fn="z52_nraw_quality_menu_get",
                pick_fn="z52_nraw_quality_menu_pick",
                after_stock_row=9,
                category="video",
            ),
            MenuItemSpec(
                id="nraw_format",
                title="N-RAW format",
                options=("4K 16:9", "4K 3:2 OG", "6K 16:9", "6K 3:2 OG"),
                get_fn="z52_nraw_format_menu_get",
                pick_fn="z52_nraw_format_menu_pick",
                after_stock_row=9,
                category="video",
            ),
        ]

    def hooks(self) -> list[HookSpec]:
        specs: list[HookSpec] = []
        for site in NRAW_RATE_ROW_SITES:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=NRAW_RATE_ROW_CALLEE,
                    fn="z52_nraw_rate_row_after",
                    stage="after",
                    priority=50,
                    purpose="N-RAW rate-row lookup/copy OpenGate & tier post-hook",
                )
            )
        for site in OG_ACTIVE_GEOM_SITES:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=OG_ACTIVE_GEOM_CALLEE,
                    fn="z52_og_active_geom_after",
                    stage="after",
                    priority=50,
                    purpose="OpenGate 4K/6K active geometry leaf post-hook",
                )
            )
        for site in OG_CODED_GEOM_SITES:
            specs.append(
                HookSpec(
                    target_va=site,
                    orig_callee=OG_CODED_GEOM_CALLEE,
                    fn="z52_og_coded_geom_after",
                    stage="after",
                    priority=50,
                    purpose="OpenGate 4K/6K coded geometry leaf post-hook",
                )
            )
        return specs

"""ZR-Style Video Log Multi-Slot LUT Monitor feature (monitoring-only LiveView OSD)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

LOG_LUT_TITLE_EN = "Video Log LUT"
LOG_LUT_OPTIONS = ("OFF", "Rec709", "Film", "HiCon", "Custom")


class VideoLogLutFeature(Feature):
    name = "log_lut"
    domain = "video"
    description = (
        "ZR-style Video Log Multi-Slot LUT Monitor (3 built-in 17^3 viewing LUTs + "
        "SD Slot4 Z52/LUTS/LOG_LUT.ZLUT, strictly monitoring-only)"
    )
    requires = ("gate", "log")
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        FEAT_DIR / "z52_log_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_log_lut_tick"
    ram_bytes = 128

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="log_lut",
                title=LOG_LUT_TITLE_EN,
                options=LOG_LUT_OPTIONS,
                get_fn="z52_log_lut_menu_get",
                pick_fn="z52_log_lut_menu_pick",
                after_stock_row=9,
                kind="choice",
                category="video",
                target="video",
            )
        ]

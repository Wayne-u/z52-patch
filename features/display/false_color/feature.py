"""LiveView False Color (伪色监看) exposure monitor feature for Nikon Z5 II C1.20."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent


class FalseColorFeature(Feature):
    name = "false_color"
    domain = "display"
    description = "LiveView False Color exposure monitor (ARRI IRE / SmallHD IRE)"
    requires = ("gate",)
    c_sources = (FEAT_DIR / "false_color.c",)
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_false_color_tick"
    ram_bytes = 64  # z52_false_color_state_t (64 B, checked by _Static_assert)

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="false_color",
                title="False color",
                options=("OFF", "ARRI IRE", "SmallHD IRE"),
                short_options=("OFF", "ARRI", "SmHD"),
                get_fn="z52_false_color_menu_get",
                pick_fn="z52_false_color_menu_pick",
                after_stock_row=84,
                kind="choice",
                category="display",
                target="custom",
            )
        ]

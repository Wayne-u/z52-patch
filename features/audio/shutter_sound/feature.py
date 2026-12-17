"""Custom Shutter Sound (自定义快门音) feature for Nikon Z5 II (C1.20)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent


class ShutterSoundFeature(Feature):
    name = "shutter_sound"
    domain = "audio"
    description = "Custom shutter sound presets (Leica M / Mech DSLR / Film Click) with DMA-safe DRAM swap"
    requires = ("gate",)
    c_sources = (FEAT_DIR / "shutter_sound.c",)
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_shutter_sound_tick"
    ram_bytes = 8192  # z52_shutter_sound_ram_t (7,904 B incl. 7,712 B DMA PCM buf, checked by _Static_assert)

    # Menu metadata constants (item ID 12183, English & Chinese labels)
    MENU_ITEM_ID = 12183
    MENU_LABEL_EN = "Shutter sound"
    MENU_LABEL_ZH = "自定义快门音"
    MENU_OPTIONS = ("Stock", "Leica M", "Mech DSLR", "Film Click")
    MENU_SHORT_OPTIONS = ("Stock", "Leica", "DSLR", "Film")

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="shutter_sound",
                title=self.MENU_LABEL_EN,
                options=self.MENU_OPTIONS,
                short_options=self.MENU_SHORT_OPTIONS,
                get_fn="z52_shutter_sound_menu_get",
                pick_fn="z52_shutter_sound_menu_pick",
                after_stock_row=2,
                kind="choice",
                category="audio",
                target="camera_sounds",
            )
        ]

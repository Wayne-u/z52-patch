"""Custom Shutter Sound (自定义快门音) feature for Nikon Z5 II (C1.20)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature, MenuItemSpec
from z52patch.image import ROOT

FEAT_DIR = Path(__file__).resolve().parent


class ShutterSoundFeature(Feature):
    name = "shutter_sound"
    domain = "audio"
    description = "16-slot custom shutter sound (3 built-in presets + 13 SD WAV import/delete slots)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_fs.c",
        ROOT / "runtime" / "z52_fs_replace.c",
        ROOT / "runtime" / "z52_ui_kit.c",
        ROOT / "runtime" / "z52_wav_io.c",
        FEAT_DIR / "shutter_sound.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_shutter_sound_tick"
    ram_bytes = 8704  # z52_shutter_sound_ram_t (7,904 B base + 13-slot WAV metadata)

    # Menu metadata constants (item ID 12183, English & Chinese labels)
    MENU_ITEM_ID = 12183
    MENU_LABEL_EN = "Shutter sound"
    MENU_LABEL_ZH = "自定义快门音"
    MENU_OPTIONS = ("OFF", "Leica M", "Mech DSLR", "Film Click", *(f"S{i:02d}" for i in range(4, 17)))
    MENU_SHORT_OPTIONS = ("OFF", "Leica", "DSLR", "Film", *(f"S{i:02d}" for i in range(4, 17)))
    MGR_OPTIONS = ("Import from SD", "Delete")
    MGR_SHORT_OPTIONS = ("0/13",) * 2

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="shutter_sound",
                title=self.MENU_LABEL_EN,
                options=self.MENU_OPTIONS,
                short_options=self.MENU_SHORT_OPTIONS,
                get_fn="z52_shutter_sound_menu_get",
                pick_fn="z52_shutter_sound_menu_pick",
                on_open_fn="z52_shutter_sound_menu_open",
                get_option_label_fn="z52_shutter_sound_menu_option_label",
                get_short_label_fn="z52_shutter_sound_menu_short_label",
                after_stock_row=2,
                kind="list",
                category="audio",
                target="camera_sounds",
            ),
            MenuItemSpec(
                id="shutter_sound_mgr",
                title="Import shutter WAV",
                options=self.MGR_OPTIONS,
                short_options=self.MGR_SHORT_OPTIONS,
                get_fn="z52_shutter_mgr_menu_get",
                pick_fn="z52_shutter_mgr_menu_pick",
                on_open_fn="z52_shutter_mgr_menu_open",
                get_option_label_fn="z52_shutter_mgr_menu_option_label",
                get_short_label_fn="z52_shutter_mgr_menu_short_label",
                after_stock_row=2,
                kind="manager",
                category="audio",
                target="camera_sounds",
            ),
        ]

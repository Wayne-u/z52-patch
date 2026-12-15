"""True 8-slot customizable .cube/.ZLUT 3D Photo LUT feature (LiveView OSD preview + Still JPEG bake)."""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_DATA
from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

# Verified Z5 II C1.20 hardware JPEG encode kick call sites (BL 0x40C0D800) sourced from Layer 1
JPEG_KICK_CALLEE_VA = FW_DATA.JPEG_KICK_FN
JPEG_KICK_CALL_PRIMARY_VA = FW_DATA.JPEG_KICK_SITE_0
JPEG_KICK_CALL_SECONDARY_VA = FW_DATA.JPEG_KICK_SITE_1

PHOTO_LUT_MENU_ITEM_ID = 12184
PHOTO_LUT_TITLE_EN = "Photo 3D LUT"
PHOTO_LUT_TITLE_ZH = "照片3D LUT"
PHOTO_LUT_OPTIONS = (
    "OFF",
    "1: Cine Teal",
    "2: Kodak Warm",
    "3: B&W High",
    "4: (Empty)",
    "5: (Empty)",
    "6: (Empty)",
    "7: (Empty)",
    "8: (Empty)",
)
PHOTO_LUT_SHORT_OPTIONS = ("OFF", "Teal", "Warm", "B&W", "S4", "S5", "S6", "S7", "S8")


class PhotoLutFeature(Feature):
    name = "photo_lut"
    domain = "photo"
    description = "8-slot customizable 17^3 .ZLUT 3D Photo LUT (LiveView OSD preview + Still JPEG pre-encode bake)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        ROOT / "runtime" / "z52_fs.c",
        ROOT / "runtime" / "z52_lut_io.c",
        FEAT_DIR / "photo_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_lut_tick"
    ram_bytes = 512

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="photo_lut",
                title=PHOTO_LUT_TITLE_EN,
                options=PHOTO_LUT_OPTIONS,
                short_options=PHOTO_LUT_SHORT_OPTIONS,
                get_fn="z52_photo_lut_menu_get",
                pick_fn="z52_photo_lut_menu_pick",
                on_open_fn="z52_photo_lut_menu_on_open",
                get_option_label_fn="z52_photo_lut_menu_option_label",
                get_short_label_fn="z52_photo_lut_menu_short_label",
                after_stock_row=16,
                kind="choice",
                category="photo",
                target="photo",
            )
        ]

    def hooks(self) -> list[HookSpec]:
        return [
            HookSpec(
                target_va=JPEG_KICK_CALL_PRIMARY_VA,
                orig_callee=JPEG_KICK_CALLEE_VA,
                fn="z52_photo_lut_pre_jpeg",
                stage="before",
                priority=50,
                purpose="Pre-JPEG-encode 3D LUT bake (primary kick)",
            ),
            HookSpec(
                target_va=JPEG_KICK_CALL_SECONDARY_VA,
                orig_callee=JPEG_KICK_CALLEE_VA,
                fn="z52_photo_lut_pre_jpeg",
                stage="before",
                priority=50,
                purpose="Pre-JPEG-encode 3D LUT bake (secondary kick)",
            ),
        ]

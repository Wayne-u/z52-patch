"""True .cube 3D Photo LUT feature (LiveView OSD preview + Still JPEG pre-encode bake)."""
from __future__ import annotations

from pathlib import Path

from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

# Verified Z5 II C1.20 hardware JPEG encode kick call sites (BL 0x40C0D800)
JPEG_KICK_CALLEE_VA = 0x40C0D800
JPEG_KICK_CALL_PRIMARY_VA = 0x40C9C89C    # 0x97FDC3D9: BL 0x40C0D800
JPEG_KICK_CALL_SECONDARY_VA = 0x40C9C8E4  # 0x97FDC3C7: BL 0x40C0D800

PHOTO_LUT_MENU_ITEM_ID = 12184
PHOTO_LUT_TITLE_EN = "Photo 3D LUT"
PHOTO_LUT_TITLE_ZH = "照片3D LUT"
PHOTO_LUT_OPTIONS = ("OFF", "Cine Teal", "Kodak Warm", "B&W High")


class PhotoLutFeature(Feature):
    name = "photo_lut"
    domain = "photo"
    description = "True 17^3 .cube 3D Photo LUT (LiveView OSD preview + Still JPEG pre-encode bake)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        FEAT_DIR / "photo_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_lut_tick"
    ram_bytes = 128

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="photo_lut",
                title=PHOTO_LUT_TITLE_EN,
                options=PHOTO_LUT_OPTIONS,
                get_fn="z52_photo_lut_menu_get",
                pick_fn="z52_photo_lut_menu_pick",
                after_stock_row=47,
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

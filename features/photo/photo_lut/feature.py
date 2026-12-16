"""True 8-slot customizable .cube/.ZLUT 3D Photo LUT feature.

- Photo LiveView: 0%-CPU EXPEED 7 hardware ISP MIPU_LV (M1 CMAT + RGB65 + 32-sector CPXS HSL)
  strictly on LiveView-only call sites (zero Still Capture / RAW contamination).
- Still Capture JPEG: exact 17^3 tetrahedral 3D LUT bake on Write-Back cacheable DRAM
  (0x0C40.. / 0x0E00..) right before hardware JPEG encode.
"""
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

# Verified Z5 II C1.20 EXPEED 7 ISP MIPU_LV LiveView-only call sites (from z52_isp_mipu_addrs.h)
MIPU_LV_S1_SINGLE_CALL_VA = getattr(FW_DATA, "MIPU_LV_S1_SINGLE_SITE", 0x40E5F74C)
MIPU_LV_S1_SINGLE_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S1_SINGLE_FN", 0x4102B80C)
MIPU_LV_S1_DUAL_CALL_VA = getattr(FW_DATA, "MIPU_LV_S1_DUAL_SITE", 0x40E5F724)
MIPU_LV_S1_DUAL_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S1_DUAL_FN", 0x4102B910)
MIPU_LV_S2_SINGLE_CALL_VA = getattr(FW_DATA, "MIPU_LV_S2_SINGLE_SITE", 0x40E5F8FC)
MIPU_LV_S2_SINGLE_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S2_SINGLE_FN", 0x4102BCFC)
MIPU_LV_S2_DUAL_CALL_VA = getattr(FW_DATA, "MIPU_LV_S2_DUAL_SITE", 0x40E5F8E0)
MIPU_LV_S2_DUAL_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S2_DUAL_FN", 0x4102BE14)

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
    description = "8-slot customizable 17^3 .ZLUT 3D Photo LUT (0%-CPU EXPEED 7 MIPU_LV LiveView + cached Still JPEG bake)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        ROOT / "runtime" / "z52_fs.c",
        ROOT / "runtime" / "z52_lut_io.c",
        ROOT / "runtime" / "z52_isp_mipu.c",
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
            # Path A: 0%-CPU EXPEED 7 ISP MIPU_LV LiveView-only hooks (4 sites x before/after)
            HookSpec(
                target_va=MIPU_LV_S1_SINGLE_CALL_VA,
                orig_callee=MIPU_LV_S1_SINGLE_CALLEE_VA,
                fn="z52_isp_mipu_s1_single_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-1 single-pipe capture output ptr",
            ),
            HookSpec(
                target_va=MIPU_LV_S1_SINGLE_CALL_VA,
                orig_callee=MIPU_LV_S1_SINGLE_CALLEE_VA,
                fn="z52_isp_mipu_s1_single_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-1 single-pipe M1 CMAT grade",
            ),
            HookSpec(
                target_va=MIPU_LV_S1_DUAL_CALL_VA,
                orig_callee=MIPU_LV_S1_DUAL_CALLEE_VA,
                fn="z52_isp_mipu_s1_dual_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-1 dual-pipe capture output ptrs",
            ),
            HookSpec(
                target_va=MIPU_LV_S1_DUAL_CALL_VA,
                orig_callee=MIPU_LV_S1_DUAL_CALLEE_VA,
                fn="z52_isp_mipu_s1_dual_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-1 dual-pipe M1 CMAT grade",
            ),
            HookSpec(
                target_va=MIPU_LV_S2_SINGLE_CALL_VA,
                orig_callee=MIPU_LV_S2_SINGLE_CALLEE_VA,
                fn="z52_isp_mipu_s2_single_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-2 single-pipe capture output ptr",
            ),
            HookSpec(
                target_va=MIPU_LV_S2_SINGLE_CALL_VA,
                orig_callee=MIPU_LV_S2_SINGLE_CALLEE_VA,
                fn="z52_isp_mipu_s2_single_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-2 single-pipe RGB65+CPXS grade",
            ),
            HookSpec(
                target_va=MIPU_LV_S2_DUAL_CALL_VA,
                orig_callee=MIPU_LV_S2_DUAL_CALLEE_VA,
                fn="z52_isp_mipu_s2_dual_before",
                stage="before",
                priority=50,
                purpose="MIPU_LV Stage-2 dual-pipe capture output ptrs",
            ),
            HookSpec(
                target_va=MIPU_LV_S2_DUAL_CALL_VA,
                orig_callee=MIPU_LV_S2_DUAL_CALLEE_VA,
                fn="z52_isp_mipu_s2_dual_after",
                stage="after",
                priority=50,
                purpose="MIPU_LV Stage-2 dual-pipe RGB65+CPXS grade",
            ),
            # Path B: Still Capture pre-JPEG-encode exact 17^3 tetrahedral 3D LUT bake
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

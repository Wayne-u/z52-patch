"""True 8-slot customizable .cube/.ZLUT 3D Photo LUT feature (pure 2A hardware MIPU).

- Photo LiveView: 0%-CPU EXPEED 7 hardware ISP MIPU_LV (M1 CMAT + RGB65 + 32-sector CPXS HSL)
  on LiveView-only call sites (0x40E5F724/74C/8E0/8FC).
- Still Capture: 0%-CPU EXPEED 7 hardware ISP MIPU Main (0x15100000, M1 CMAT + RGB65 + CPXS)
  on verified Still Frontend/Backend call sites (0x40E62114/22B4 & 0x40E7538C/5544),
  eliminating legacy v3 CPU NV16 JPEG tetrahedral baking while keeping RAW/NEF 100% stock.
"""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_DATA, FW_HOOKS
from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

# Verified Z5 II C1.20 Picture Control Stage-0 recipe compiler call sites (before Stage-0.5 / MIPU S1 / S2)
PC_LV_STAGE0_CALL_VA = getattr(FW_DATA, "PC_LV_STAGE0_SITE", 0x40E5F2D4)
PC_LV_STAGE0_CALLEE_VA = getattr(FW_DATA, "PC_LV_STAGE0_FN", 0x4102B394)
PC_STILL_FE_STAGE0_CALL_VA = getattr(FW_DATA, "PC_STILL_FE_STAGE0_SITE", 0x40E61F98)
PC_STILL_BE_STAGE0_CALL_VA = getattr(FW_DATA, "PC_STILL_BE_STAGE0_SITE", 0x40E75124)
PC_STILL_STAGE0_CALLEE_VA = getattr(FW_DATA, "PC_STILL_STAGE0_FN", 0x4102C37C)

# Verified Z5 II C1.20 EXPEED 7 ISP MIPU_LV LiveView call sites (from z52_isp_mipu_addrs.h)
MIPU_LV_S1_SINGLE_CALL_VA = getattr(FW_DATA, "MIPU_LV_S1_SINGLE_SITE", 0x40E5F74C)
MIPU_LV_S1_SINGLE_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S1_SINGLE_FN", 0x4102B80C)
MIPU_LV_S1_DUAL_CALL_VA = getattr(FW_DATA, "MIPU_LV_S1_DUAL_SITE", 0x40E5F724)
MIPU_LV_S1_DUAL_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S1_DUAL_FN", 0x4102B910)
MIPU_LV_S2_SINGLE_CALL_VA = getattr(FW_DATA, "MIPU_LV_S2_SINGLE_SITE", 0x40E5F8FC)
MIPU_LV_S2_SINGLE_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S2_SINGLE_FN", 0x4102BCFC)
MIPU_LV_S2_DUAL_CALL_VA = getattr(FW_DATA, "MIPU_LV_S2_DUAL_SITE", 0x40E5F8E0)
MIPU_LV_S2_DUAL_CALLEE_VA = getattr(FW_DATA, "MIPU_LV_S2_DUAL_FN", 0x4102BE14)

# Verified Z5 II C1.20 EXPEED 7 ISP MIPU Main Still Capture call sites (from z52_isp_mipu_addrs.h)
MIPU_STILL_FE_S1_CALL_VA = getattr(FW_DATA, "MIPU_STILL_FE_S1_SITE", 0x40E62114)
MIPU_STILL_FE_S2_CALL_VA = getattr(FW_DATA, "MIPU_STILL_FE_S2_SITE", 0x40E622B4)
MIPU_STILL_BE_S1_CALL_VA = getattr(FW_DATA, "MIPU_STILL_BE_S1_SITE", 0x40E7538C)
MIPU_STILL_BE_S2_CALL_VA = getattr(FW_DATA, "MIPU_STILL_BE_S2_SITE", 0x40E75544)
MIPU_STILL_S1_CALLEE_VA = getattr(FW_DATA, "MIPU_STILL_S1_FN", 0x4102C9D4)
MIPU_STILL_S2_CALLEE_VA = getattr(FW_DATA, "MIPU_STILL_S2_FN", 0x4102CC88)

PHOTO_LUT_MENU_ITEM_ID = 12184
PHOTO_LUT_TITLE_EN = "Photo LUT"
PHOTO_LUT_TITLE_ZH = "照片 LUT"
PHOTO_LUT_OPTIONS = ("OFF", *(f"S{i:02d}" for i in range(1, 17)))
PHOTO_LUT_SHORT_OPTIONS = ("OFF", *(f"S{i:02d}" for i in range(1, 17)))
PHOTO_LUT_MGR_OPTIONS = ("Import from SD", "Delete")
PHOTO_LUT_MGR_SHORTS = ("0/16",) * 2


class PhotoLutFeature(Feature):
    name = "photo_lut"
    domain = "photo"
    description = "16-slot customizable 3D Photo LUT (0%-CPU EXPEED 7 MIPU_LV/Still 2A + in-camera .cube OKLab import)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        ROOT / "runtime" / "z52_fs.c",
        ROOT / "runtime" / "z52_fs_replace.c",
        ROOT / "runtime" / "z52_lut_io.c",
        ROOT / "runtime" / "z52_disp_va.c",
        ROOT / "runtime" / "z52_isp_mipu.c",
        ROOT / "runtime" / "z52_ui_kit.c",
        ROOT / "runtime" / "z52_cube_fit.c",
        ROOT / "runtime" / "z52_cube_fit_photo.c",
        FEAT_DIR / "photo_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_lut_tick"
    ram_bytes = 1024

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="photo_lut",
                title=PHOTO_LUT_TITLE_EN,
                options=PHOTO_LUT_OPTIONS,
                short_options=PHOTO_LUT_SHORT_OPTIONS,
                get_fn="z52_photo_lut_menu_get",
                pick_fn="z52_photo_lut_select_slot",
                on_open_fn="z52_photo_lut_menu_on_open",
                get_option_label_fn="z52_photo_lut_menu_option_label",
                get_short_label_fn="z52_photo_lut_menu_short_label",
                after_stock_row=16,
                kind="list",
                category="photo",
                target="photo",
            ),
            MenuItemSpec(
                id="photo_lut_strength",
                title="LUT strength",
                options=("25%", "50%", "75%", "100%"),
                get_fn="z52_photo_lut_strength_menu_get",
                pick_fn="z52_photo_lut_strength_menu_pick",
                after_stock_row=16,
                category="photo",
                target="photo",
            ),
            MenuItemSpec(
                id="photo_lut_mgr",
                title="Import Photo LUT",
                options=PHOTO_LUT_MGR_OPTIONS,
                short_options=PHOTO_LUT_MGR_SHORTS,
                get_fn="z52_photo_lut_mgr_menu_get",
                pick_fn="z52_photo_lut_mgr_menu_pick",
                on_open_fn="z52_photo_lut_mgr_menu_open",
                get_option_label_fn="z52_photo_lut_mgr_menu_option_label",
                get_short_label_fn="z52_photo_lut_mgr_menu_short_label",
                after_stock_row=16,
                kind="manager",
                category="photo",
                target="photo",
            ),
        ]

    def hooks(self) -> list[HookSpec]:
        return [
            # Stage-0 native Picture Control recipe injection (LV & Still FE/BE, before Stage-0.5 / S1 / S2)
            HookSpec(
                target_va=PC_LV_STAGE0_CALL_VA,
                orig_callee=PC_LV_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_lv_stage0_before",
                stage="before",
                priority=50,
                purpose="LV Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=PC_LV_STAGE0_CALL_VA,
                orig_callee=PC_LV_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_lv_stage0_after",
                stage="after",
                priority=50,
                purpose="LV Picture Control Stage-0 native recipe restore",
            ),
            HookSpec(
                target_va=PC_STILL_FE_STAGE0_CALL_VA,
                orig_callee=PC_STILL_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_still_stage0_before",
                stage="before",
                priority=50,
                purpose="Still FE Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=PC_STILL_FE_STAGE0_CALL_VA,
                orig_callee=PC_STILL_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_still_stage0_after",
                stage="after",
                priority=50,
                purpose="Still FE Picture Control Stage-0 native recipe restore",
            ),
            HookSpec(
                target_va=PC_STILL_BE_STAGE0_CALL_VA,
                orig_callee=PC_STILL_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_still_stage0_before",
                stage="before",
                priority=50,
                purpose="Still BE Picture Control Stage-0 native recipe swap-in",
            ),
            HookSpec(
                target_va=PC_STILL_BE_STAGE0_CALL_VA,
                orig_callee=PC_STILL_STAGE0_CALLEE_VA,
                fn="z52_isp_pc_still_stage0_after",
                stage="after",
                priority=50,
                purpose="Still BE Picture Control Stage-0 native recipe restore",
            ),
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
            # Path B: 0%-CPU EXPEED 7 ISP MIPU Main Still Capture 2A hooks (4 sites x before/after)
            HookSpec(
                target_va=MIPU_STILL_FE_S1_CALL_VA,
                orig_callee=MIPU_STILL_S1_CALLEE_VA,
                fn="z52_isp_mipu_still_fe_s1_before",
                stage="before",
                priority=50,
                purpose="MIPU Still FE Stage-1 capture output ptr",
            ),
            HookSpec(
                target_va=MIPU_STILL_FE_S1_CALL_VA,
                orig_callee=MIPU_STILL_S1_CALLEE_VA,
                fn="z52_isp_mipu_still_fe_s1_after",
                stage="after",
                priority=50,
                purpose="MIPU Still FE Stage-1 M1 CMAT grade",
            ),
            HookSpec(
                target_va=MIPU_STILL_FE_S2_CALL_VA,
                orig_callee=MIPU_STILL_S2_CALLEE_VA,
                fn="z52_isp_mipu_still_fe_s2_before",
                stage="before",
                priority=50,
                purpose="MIPU Still FE Stage-2 capture output ptr",
            ),
            HookSpec(
                target_va=MIPU_STILL_FE_S2_CALL_VA,
                orig_callee=MIPU_STILL_S2_CALLEE_VA,
                fn="z52_isp_mipu_still_fe_s2_after",
                stage="after",
                priority=50,
                purpose="MIPU Still FE Stage-2 RGB65+CPXS grade",
            ),
            HookSpec(
                target_va=MIPU_STILL_BE_S1_CALL_VA,
                orig_callee=MIPU_STILL_S1_CALLEE_VA,
                fn="z52_isp_mipu_still_be_s1_before",
                stage="before",
                priority=50,
                purpose="MIPU Still BE Stage-1 capture output ptr",
            ),
            HookSpec(
                target_va=MIPU_STILL_BE_S1_CALL_VA,
                orig_callee=MIPU_STILL_S1_CALLEE_VA,
                fn="z52_isp_mipu_still_be_s1_after",
                stage="after",
                priority=50,
                purpose="MIPU Still BE Stage-1 M1 CMAT grade",
            ),
            HookSpec(
                target_va=MIPU_STILL_BE_S2_CALL_VA,
                orig_callee=MIPU_STILL_S2_CALLEE_VA,
                fn="z52_isp_mipu_still_be_s2_before",
                stage="before",
                priority=50,
                purpose="MIPU Still BE Stage-2 capture output ptr & R",
            ),
            HookSpec(
                target_va=MIPU_STILL_BE_S2_CALL_VA,
                orig_callee=MIPU_STILL_S2_CALLEE_VA,
                fn="z52_isp_mipu_still_be_s2_after",
                stage="after",
                priority=50,
                purpose="MIPU Still BE Stage-2 RGB65+CPXS grade (HEIF-safe)",
            ),
            # Path C: LiveView HUD Picture Control -> [PC] LUT icon replacement (Slot 43)
            HookSpec(
                target_va=FW_HOOKS["png_asset_get_0"][0],
                orig_callee=FW_HOOKS["png_asset_get_0"][1],
                fn="z52_photo_lut_png_asset_after",
                stage="after",
                priority=60,
                purpose="LiveView HUD Picture Control -> [PC] LUT icon (site 0)",
            ),
            HookSpec(
                target_va=FW_HOOKS["png_asset_get_1"][0],
                orig_callee=FW_HOOKS["png_asset_get_1"][1],
                fn="z52_photo_lut_png_asset_after",
                stage="after",
                priority=60,
                purpose="LiveView HUD Picture Control -> [PC] LUT icon (site 1)",
            ),
        ]

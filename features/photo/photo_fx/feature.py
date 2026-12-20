"""Single-shot White/Black Mist soft focus & Film Grain feature (JPEG pre-encode).

Reuses the existing canonical Loader v2 JPEG pre-encode slots 0 & 1
(0x40C9C89C / 0x40C9C8E4 -> fw_jpeg_kick) with ZERO Loader changes.
Auto-bypasses HSFC+ C15/C30 bursts for JPEG and LiveView preview/badge so
continuous pre-capture keeps full speed; preview resumes after switching back.
"""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_DATA, FW_HOOKS
from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

MIST_TITLE_EN = "Mist filter"
MIST_PANEL_OPTIONS = (
    "Type                        <  OFF  >",
    "Strength                 <  1/2  >",
)
MIST_PANEL_SHORTS = ("OFF", "W 1/2")

GRAIN_TITLE_EN = "Film grain"
GRAIN_PANEL_OPTIONS = (
    "Style                        <  OFF  >",
    "Strength                 <  Med  >",
)
GRAIN_PANEL_SHORTS = ("OFF", "F400 M")


class PhotoFxFeature(Feature):
    name = "photo_fx"
    domain = "photo"
    description = "White/Black Mist & Fuji 400 / HP5 Film Grain (JPEG pre-encode + LiveView preview)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_osd.c",
        FEAT_DIR / "photo_fx.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_photo_fx_tick"
    ram_bytes = 192

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="photo_fx_mist",
                title=MIST_TITLE_EN,
                options=MIST_PANEL_OPTIONS,
                short_options=MIST_PANEL_SHORTS,
                get_fn="z52_photo_fx_mist_menu_get",
                pick_fn="z52_photo_fx_mist_panel_pick",
                get_option_label_fn="z52_photo_fx_mist_panel_option_label",
                get_short_label_fn="z52_photo_fx_mist_panel_short_label",
                after_stock_row=16,
                kind="panel",
                category="photo",
                target="photo",
            ),
            MenuItemSpec(
                id="photo_fx_grain",
                title=GRAIN_TITLE_EN,
                options=GRAIN_PANEL_OPTIONS,
                short_options=GRAIN_PANEL_SHORTS,
                get_fn="z52_photo_fx_grain_menu_get",
                pick_fn="z52_photo_fx_grain_panel_pick",
                get_option_label_fn="z52_photo_fx_grain_panel_option_label",
                get_short_label_fn="z52_photo_fx_grain_panel_short_label",
                after_stock_row=16,
                kind="panel",
                category="photo",
                target="photo",
            ),
        ]

    def hooks(self) -> list[HookSpec]:
        return [
            HookSpec(
                target_va=FW_DATA.JPEG_KICK_SITE_0,
                orig_callee=FW_DATA.JPEG_KICK_FN,
                fn="z52_photo_fx_pre_jpeg",
                stage="before",
                priority=10,
                purpose="Photo FX Mist/Grain JPEG engine 0 pre-encode",
            ),
            HookSpec(
                target_va=FW_DATA.JPEG_KICK_SITE_1,
                orig_callee=FW_DATA.JPEG_KICK_FN,
                fn="z52_photo_fx_pre_jpeg",
                stage="before",
                priority=10,
                purpose="Photo FX Mist/Grain JPEG engine 1 pre-encode",
            ),
            HookSpec(
                target_va=FW_HOOKS["lv_disp_task_submit"][0],
                orig_callee=FW_HOOKS["lv_disp_task_submit"][1],
                fn="z52_photo_fx_lv_submit_before",
                stage="before",
                priority=60,
                kind="b_call",
                purpose="Mist/Grain LiveView Y-plane real-time preview (Slot 53)",
            ),
            HookSpec(
                target_va=FW_HOOKS["lv_disp_submit"][0],
                orig_callee=FW_HOOKS["lv_disp_submit"][1],
                fn="z52_photo_fx_lv_disp_before",
                stage="before",
                priority=60,
                kind="bl",
                purpose="Mist/Grain LiveView Y-plane fallback preview (Slot 17)",
            ),
            HookSpec(
                target_va=FW_HOOKS["lv_disp_submit"][0],
                orig_callee=FW_HOOKS["lv_disp_submit"][1],
                fn="z52_photo_fx_lv_disp_after",
                stage="after",
                priority=60,
                kind="bl",
                purpose="Release display descriptor after synchronous submit",
            ),
        ]

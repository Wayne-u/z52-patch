"""ZR-Style 8-Slot Customizable Video Log Monitor LUT feature (monitoring-only LiveView OSD)."""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_HOOKS
from z52patch.builder import Feature, HookSpec
from z52patch.image import ROOT
from z52patch.menu_gen import MenuItemSpec

FEAT_DIR = Path(__file__).resolve().parent

LOG_LUT_TITLE_EN = "Video Log LUT"
LOG_LUT_OPTIONS = ("OFF", "01: Rec.709", *(f"S{i:02d}" for i in range(2, 17)))
LOG_LUT_SHORT_OPTIONS = ("OFF", "709", *(f"S{i:02d}" for i in range(2, 17)))
LOG_LUT_MGR_OPTIONS = ("Import from SD", "Delete")
LOG_LUT_MGR_SHORTS = ("0/15",) * 2


class VideoLogLutFeature(Feature):
    name = "log_lut"
    domain = "video"
    description = (
        "16-Slot Customizable Video Log Monitor LUT (0%-CPU EXPEED 7 Hardware DISP "
        "View Assist: Slot 1 exact stock/Multi-Log Rec.709 + Slots 2..16 in-camera .cube "
        "OKLab-fitted .ZVL library with SNOR Word 4 persistence)"
    )
    requires = ("gate", "log")
    c_sources = (
        ROOT / "runtime" / "z52_fs.c",
        ROOT / "runtime" / "z52_fs_replace.c",
        ROOT / "runtime" / "z52_lut_io.c",
        ROOT / "runtime" / "z52_osd.c",
        ROOT / "runtime" / "z52_disp_va.c",
        ROOT / "runtime" / "z52_ui_kit.c",
        ROOT / "runtime" / "z52_cube_fit.c",
        ROOT / "runtime" / "z52_cube_fit_video.c",
        FEAT_DIR / "z52_log_lut.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_log_lut_tick"
    ram_bytes = 1024

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="log_lut",
                title=LOG_LUT_TITLE_EN,
                options=LOG_LUT_OPTIONS,
                short_options=LOG_LUT_SHORT_OPTIONS,
                get_fn="z52_log_lut_menu_get",
                pick_fn="z52_log_lut_menu_pick",
                after_stock_row=7,
                kind="list",
                category="video",
                target="video",
                on_open_fn="z52_log_lut_menu_open",
                get_option_label_fn="z52_log_lut_menu_option_label",
                get_short_label_fn="z52_log_lut_menu_short_label",
            ),
            MenuItemSpec(
                id="log_lut_mgr",
                title="Import Video LUT",
                options=LOG_LUT_MGR_OPTIONS,
                short_options=LOG_LUT_MGR_SHORTS,
                get_fn="z52_log_lut_mgr_menu_get",
                pick_fn="z52_log_lut_mgr_menu_pick",
                after_stock_row=7,
                kind="manager",
                category="video",
                target="video",
                on_open_fn="z52_log_lut_mgr_menu_open",
                get_option_label_fn="z52_log_lut_mgr_menu_option_label",
                get_short_label_fn="z52_log_lut_mgr_menu_short_label",
            ),
        ]

    def hooks(self) -> list[HookSpec]:
        specs: list[HookSpec] = []
        for idx in (0, 1):
            site, target = FW_HOOKS[f"png_asset_get_{idx}"]
            specs.append(HookSpec(site, target, "z52_log_lut_png_asset_after", stage="after", priority=20))
        for idx in range(6):
            site, target = FW_HOOKS[f"hud_assist_vis_set_{idx}"]
            specs.append(HookSpec(site, target, "z52_log_lut_assist_vis_set_before", stage="before", priority=10))
        site, target = FW_HOOKS["hud_assist_slot45_commit_0"]
        specs.append(HookSpec(site, target, "z52_log_lut_slot45_commit_before", stage="before", priority=10))
        return specs

"""Multi-Log (S-Log3 / Log3G10) colour pipeline, View Assist, NCTG metadata, and Video Menu feature."""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS, FW_HOOKS
from z52patch.builder import BuildContext, Feature, HookSpec, MenuItemSpec
from z52patch.image import ROOT

from .tables import generate_log_tables_header

FEAT_DIR = Path(__file__).resolve().parent


class LogFeature(Feature):
    name = "log"
    domain = "video"
    description = "Multi-Log (S-Log3 / Log3G10) ISP curves, View Assist LUTs, NCTG tags & Video Menu"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_disp_va.c",
        FEAT_DIR / "log.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_log_tick"
    ram_bytes = 3584  # z52_log_ram_t (2924 B with IX=0 & IX=1 VA backups, checked by _Static_assert)

    def menu_items(self) -> list[MenuItemSpec]:
        return [
            MenuItemSpec(
                id="log",
                title="Log settings",
                options=(
                    "N-Log / BT.2020",
                    "S-Log3 / S-Gamut3.Cine",
                    "Log3G10 / REDWideGamutRGB",
                ),
                short_options=("N-Log", "S-Log3", "Log3G"),
                get_fn="z52_log_menu_get",
                pick_fn="z52_log_menu_pick",
                after_stock_row=7,
                target="video",
            )
        ]

    def generate_headers(self, ctx: BuildContext) -> None:
        generate_log_tables_header(ctx.builder.img, ctx.gen_dir / "z52_log_tables.h")

    def apply_hooks(self, ctx: BuildContext) -> None:
        ctx.builder.put_u64(
            FW_DATA.NCTG_TONE_TAG_PTR_VA,
            ctx.symbols["z52_nctg_tone_tag"],
            "NCTG desc[17] tone tag writer -> z52_nctg_tone_tag",
            expected=FW_FUNCS["fw_nctg_tone_tag"],
        )
        ctx.builder.put_u64(
            FW_DATA.NCTG_PC_NAME_PTR_VA,
            ctx.symbols["z52_nctg_pc_name"],
            "NCTG desc[56] 0x2000023 picture-control name writer -> z52_nctg_pc_name",
            expected=FW_FUNCS["fw_nctg_pc_name"],
        )

    def hooks(self) -> list[HookSpec]:
        specs: list[HookSpec] = []
        for idx in (0, 1):
            site, target = FW_HOOKS[f"png_asset_get_{idx}"]
            specs.append(HookSpec(site, target, "z52_log_png_asset_before", stage="before", priority=10))
            specs.append(HookSpec(site, target, "z52_log_png_asset_after", stage="after", priority=10))
        return specs

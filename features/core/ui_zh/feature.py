"""Redirect default fallback UI language slot[0] (JP) to Simplified Chinese (lang[8])."""
from __future__ import annotations

from firmware.z52_c120.symbols import FW_DATA
from z52patch.builder import BuildContext, Feature


class UiZhFeature(Feature):
    name = "ui_zh"
    domain = "core"
    description = "Redirect default UI language slot[0] (JP) to Simplified Chinese (lang[8] + SC font)"

    def apply_hooks(self, ctx: BuildContext) -> None:
        b = ctx.builder
        b.put_u64(
            FW_DATA.LANG_OFFSET_PTRS_VA,
            FW_DATA.LANG_ZH_OFFSET_TBL,
            "default UI language[0] offset table -> Simplified Chinese (lang[8])",
            expected=FW_DATA.LANG_JP_OFFSET_TBL,
        )
        b.put_u64(
            FW_DATA.LANG_BLOB_PTRS_VA,
            FW_DATA.LANG_ZH_BLOB,
            "default UI language[0] string blob -> Simplified Chinese (lang[8])",
            expected=FW_DATA.LANG_JP_BLOB,
        )
        b.put_u64(
            FW_DATA.LANG_AUX_PTRS_VA,
            FW_DATA.LANG_ZH_AUX,
            "default UI language[0] aux table -> Simplified Chinese (lang[8])",
            expected=FW_DATA.LANG_JP_AUX,
        )
        for i in range(FW_DATA.LANG_FONT_STYLE_COUNT):
            style_va = FW_DATA.LANG_FONT_STYLE_BASE + i * FW_DATA.LANG_FONT_STYLE_STRIDE
            jp_desc = b.img.read(style_va, 8)
            zh_desc = b.img.read(style_va + FW_DATA.LANG_ZH_INDEX * 8, 8)
            if jp_desc != zh_desc:
                b.img.put(
                    style_va,
                    zh_desc,
                    f"font style[{i}] lang[0] -> Simplified Chinese font (lang[8])",
                    expected=jp_desc,
                )

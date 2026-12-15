"""Host unit tests for FalseColorFeature metadata, MenuItemSpec, LUTs, and AArch64 link."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from features.display.false_color.feature import FalseColorFeature
from firmware.z52_c120.symbols import FW_FUNCS
from z52patch.image import ROOT
from z52patch.linker import compile_and_link
from z52patch.menu_gen import allocate_menu_items

FC_DIR = ROOT / "features" / "display" / "false_color"
FC_C_PATH = FC_DIR / "false_color.c"


def _parse_c_u32_array(c_text: str, sym_name: str) -> list[int]:
    m = re.search(
        rf"const\s+uint32_t\s+{re.escape(sym_name)}\[256\]\s*=\s*\{{([^}}]+)\}};",
        c_text,
        re.S,
    )
    if not m:
        raise AssertionError(f"Could not find 256-entry LUT {sym_name} in {FC_C_PATH}")
    return [int(tok, 16) for tok in re.findall(r"0x[0-9A-Fa-f]+", m.group(1))]


def _unpack_yuv422(word: int) -> tuple[int, int, int, int]:
    y0 = word & 0xFF
    y1 = (word >> 8) & 0xFF
    u = (word >> 16) & 0xFF
    v = (word >> 24) & 0xFF
    return y0, y1, u, v


class TestFalseColorFeature(unittest.TestCase):
    def test_feature_metadata(self) -> None:
        feat = FalseColorFeature()
        self.assertEqual(feat.name, "false_color")
        self.assertEqual(feat.domain, "display")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_false_color_tick")
        self.assertEqual(feat.ram_bytes, 64)
        self.assertEqual(len(feat.c_sources), 1)
        self.assertTrue(feat.c_sources[0].exists())

    def test_menu_spec(self) -> None:
        feat = FalseColorFeature()
        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        spec = items[0]
        self.assertEqual(spec.id, "false_color")
        self.assertEqual(spec.title, "False color")
        self.assertEqual(spec.target, "custom")
        self.assertEqual(spec.after_stock_row, 84)
        self.assertEqual(spec.options, ("OFF", "ARRI IRE", "SmallHD IRE"))
        self.assertEqual(spec.short_options, ("OFF", "ARRI", "SmHD"))
        self.assertEqual(spec.get_fn, "z52_false_color_menu_get")
        self.assertEqual(spec.pick_fn, "z52_false_color_menu_pick")
        self.assertEqual(spec.kind, "choice")

        alloc = allocate_menu_items(items)
        self.assertEqual(len(alloc), 1)
        self.assertEqual(alloc[0]["options"], ["OFF", "ARRI IRE", "SmallHD IRE"])
        self.assertEqual(alloc[0]["short_options"], ["OFF", "ARRI", "SmHD"])
        self.assertEqual(alloc[0]["sub_domain"], "custom")


class TestFalseColorLUTs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        text = FC_C_PATH.read_text(encoding="utf-8")
        cls.arri = _parse_c_u32_array(text, "k_z52_fc_lut_arri")
        cls.smallhd = _parse_c_u32_array(text, "k_z52_fc_lut_smallhd")

    def test_lut_lengths_and_paired_luma(self) -> None:
        self.assertEqual(len(self.arri), 256)
        self.assertEqual(len(self.smallhd), 256)
        for name, lut in (("arri", self.arri), ("smallhd", self.smallhd)):
            for i, word in enumerate(lut):
                y0, y1, _u, _v = _unpack_yuv422(word)
                self.assertEqual(y0, y1, f"{name}[{i}] must pack identical Y0==Y1 for 2x2 pair")

    def test_arri_ire_key_zones(self) -> None:
        # 0 IRE (black clip): Purple -> high U and high V
        _, _, u0, v0 = _unpack_yuv422(self.arri[0])
        self.assertGreater(u0, 180)
        self.assertGreater(v0, 150)

        # ~3 IRE (deep shadow): Blue -> very high U, low V
        _, _, u8, v8 = _unpack_yuv422(self.arri[8])
        self.assertGreater(u8, 200)
        self.assertLess(v8, 100)

        # Mid-shadow grayscale (~25 IRE, luma=64): neutral U=128, V=128, Y=64
        y64, _, u64, v64 = _unpack_yuv422(self.arri[64])
        self.assertEqual((y64, u64, v64), (64, 128, 128))

        # ~40 IRE (18% middle gray, luma=102): Green -> low U and low V
        _, _, u102, v102 = _unpack_yuv422(self.arri[102])
        self.assertLess(u102, 90)
        self.assertLess(v102, 70)

        # ~54 IRE (skin tone, luma=138): Pink -> high V
        _, _, u138, v138 = _unpack_yuv422(self.arri[138])
        self.assertGreater(v138, 165)
        self.assertGreater(u138, 120)

        # ~98 IRE (near-clip, luma=250): Yellow -> very low U, high Y
        y250, _, u250, v250 = _unpack_yuv422(self.arri[250])
        self.assertGreater(y250, 190)
        self.assertLess(u250, 40)
        self.assertGreater(v250, 140)

        # 100 IRE (highlight clip, luma=255): Red -> very high V, low U
        _, _, u255, v255 = _unpack_yuv422(self.arri[255])
        self.assertGreater(v255, 210)
        self.assertLess(u255, 110)

    def test_smallhd_ire_key_zones(self) -> None:
        # 0 IRE: Deep purple
        _, _, u0, v0 = _unpack_yuv422(self.smallhd[0])
        self.assertGreater(u0, 170)
        self.assertGreater(v0, 145)

        # 25 IRE (luma=64): Cyan -> high U, very low V
        _, _, u64, v64 = _unpack_yuv422(self.smallhd[64])
        self.assertGreater(u64, 150)
        self.assertLess(v64, 50)

        # 44 IRE (luma=112): Green (18% gray) -> low U, low V
        _, _, u112, v112 = _unpack_yuv422(self.smallhd[112])
        self.assertLess(u112, 90)
        self.assertLess(v112, 80)

        # 60 IRE (luma=153): Pink -> high V
        _, _, _u153, v153 = _unpack_yuv422(self.smallhd[153])
        self.assertGreater(v153, 165)

        # 80 IRE (luma=204): Yellow -> very low U, high Y
        y204, _, u204, _v204 = _unpack_yuv422(self.smallhd[204])
        self.assertGreater(y204, 190)
        self.assertLess(u204, 50)

        # 100 IRE (luma=255): Red -> very high V
        _, _, u255, v255 = _unpack_yuv422(self.smallhd[255])
        self.assertGreater(v255, 210)
        self.assertLess(u255, 110)

        # SmallHD has >= 10 distinct spectrum colors
        self.assertGreaterEqual(len(set(self.smallhd)), 10)


class TestFalseColorAArch64CompileAndLink(unittest.TestCase):
    def test_compiles_and_links_with_gate_and_persist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)
            (gen_dir / "z52_ram_slots.h").write_text(
                "#ifndef Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_FALSE_COLOR_VA   0x0a165f0d00ULL\n"
                "#define Z52_RAM_FALSE_COLOR_SIZE 0x40u\n"
                "#endif\n",
                encoding="utf-8",
            )
            dispatch_c = gen_dir / "z52_dispatch.c"
            dispatch_c.write_text(
                "extern void z52_false_color_tick(void);\n"
                "void z52_modules_tick(void) { z52_false_color_tick(); }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [
                    ROOT / "runtime" / "z52_gate.c",
                    ROOT / "runtime" / "z52_persist.c",
                    FC_C_PATH,
                    dispatch_c,
                ],
                cave_va=0x408D4000,
                limit_va=0x408F0000,
                entry="z52_gate_periodic_trampoline",
                external_symbols=FW_FUNCS,
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime",
                    FC_DIR,
                    gen_dir,
                ],
            )
            self.assertGreater(len(blob), 2048)
            for sym in (
                "z52_false_color_tick",
                "z52_false_color_sync_from_persist",
                "z52_false_color_menu_get",
                "z52_false_color_menu_pick",
                "k_z52_fc_lut_arri",
                "k_z52_fc_lut_smallhd",
            ):
                self.assertIn(sym, syms)


if __name__ == "__main__":
    unittest.main()

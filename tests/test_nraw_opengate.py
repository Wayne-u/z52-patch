"""Unit tests for features/video/nraw_opengate (OpenGate + Low-Bitrate V60 N-RAW)."""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from features.video.nraw_opengate import NrawOpengateFeature
from features.video.nraw_opengate.feature import (
    NRAW_RATE_ROW_CALLEE,
    NRAW_RATE_ROW_SITES,
    OG_ACTIVE_GEOM_CALLEE,
    OG_ACTIVE_GEOM_SITES,
    OG_CODED_GEOM_CALLEE,
    OG_CODED_GEOM_SITES,
    estimate_nraw_bitrate,
    generate_vft_fsfr_header,
)
from z52patch.image import Image

ROOT = Path(__file__).resolve().parent.parent
NRAW_DIR = ROOT / "features" / "video" / "nraw_opengate"
STOCK_MAIN_BI = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"
BASE_VA = 0x40160000
DATA_OFF = 0x482B000
DATA_VA = 0x0A02808000


def _va_to_off(va: int) -> int:
    return (va - BASE_VA) if va < 0x100000000 else (DATA_OFF + (va - DATA_VA))


class TestNrawOpengateFeature(unittest.TestCase):
    def test_metadata_and_menu_specs(self) -> None:
        feat = NrawOpengateFeature()
        self.assertEqual(feat.name, "nraw_opengate")
        self.assertEqual(feat.domain, "video")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_nraw_opengate_tick")
        self.assertEqual(feat.ram_bytes, 192)

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].id, "nraw_quality")
        self.assertEqual(items[0].title, "Video quality (N-RAW)")
        self.assertEqual(items[0].options, ("Normal (1.5 bpp)", "Basic (1.0 bpp)", "Low (0.8 bpp)", "Fine (2.0 bpp)"))
        self.assertEqual(items[0].short_options, ("NORM", "BASC", "LOW", "FINE"))
        self.assertEqual(items[0].target, "video")
        self.assertEqual(items[0].after_stock_row, 9)

    def test_v60_bitrate_math(self) -> None:
        # 4K 16:9 @ 24p: Basic (1.0) & Low (0.8) & Normal (1.5) fit V60 (<= 60 MB/s)
        _, mb_basic_4k, safe_basic_4k = estimate_nraw_bitrate(4032, 2268, 10, fps=24)
        self.assertTrue(safe_basic_4k)
        self.assertLessEqual(mb_basic_4k, 40)

        # 4K 3:2 OpenGate (4032x2688) @ 24p & 30p: Basic (1.0) and Low (0.8) are strictly V60 safe!
        _, mb_og4k_24_basic, safe_og4k_24_basic = estimate_nraw_bitrate(4032, 2688, 10, fps=24)
        _, mb_og4k_30_basic, safe_og4k_30_basic = estimate_nraw_bitrate(4032, 2688, 10, fps=30)
        _, mb_og4k_30_low, safe_og4k_30_low = estimate_nraw_bitrate(4032, 2688, 8, fps=30)
        self.assertTrue(safe_og4k_24_basic)
        self.assertTrue(safe_og4k_30_basic)
        self.assertTrue(safe_og4k_30_low)
        self.assertLessEqual(mb_og4k_24_basic, 40)
        self.assertLessEqual(mb_og4k_30_basic, 50)
        self.assertLessEqual(mb_og4k_30_low, 40)

        # 6K 16:9 (6048x3402) @ 24p Low (0.8 bpp) fits V60 (<= 60 MB/s)
        _, mb_6k_24_low, safe_6k_24_low = estimate_nraw_bitrate(6048, 3402, 8, fps=24)
        self.assertTrue(safe_6k_24_low)
        self.assertLessEqual(mb_6k_24_low, 60)

        # 6K 3:2 OpenGate (6048x4032) @ 24p Normal (1.5) & Fine (2.0) exceed V60
        _, mb_og6k_norm, safe_og6k_norm = estimate_nraw_bitrate(6048, 4032, 15, fps=24)
        self.assertFalse(safe_og6k_norm)
        self.assertGreater(mb_og6k_norm, 100)

    def test_hooks_count_before_after_pairs_and_alignment(self) -> None:
        feat = NrawOpengateFeature()
        specs = feat.hooks()
        unique_sites = list(NRAW_RATE_ROW_SITES) + list(OG_ACTIVE_GEOM_SITES) + list(OG_CODED_GEOM_SITES)
        self.assertEqual(len(unique_sites), 8)
        self.assertEqual(len(specs), 16)

        by_site: dict[int, dict[str, tuple[int, str]]] = {}
        for s in specs:
            self.assertIn(s.stage, ("before", "after"))
            self.assertEqual(s.target_va & 3, 0)
            self.assertEqual(s.orig_callee & 3, 0)
            by_site.setdefault(s.target_va, {})[s.stage] = (s.orig_callee, s.fn)

        self.assertEqual(set(by_site.keys()), set(unique_sites))
        for site in NRAW_RATE_ROW_SITES:
            self.assertEqual(by_site[site]["before"], (NRAW_RATE_ROW_CALLEE, "z52_nraw_rate_row_before"))
            self.assertEqual(by_site[site]["after"], (NRAW_RATE_ROW_CALLEE, "z52_nraw_rate_row_after"))
        for site in OG_ACTIVE_GEOM_SITES:
            self.assertEqual(by_site[site]["before"], (OG_ACTIVE_GEOM_CALLEE, "z52_og_active_geom_before"))
            self.assertEqual(by_site[site]["after"], (OG_ACTIVE_GEOM_CALLEE, "z52_og_active_geom_after"))
        for site in OG_CODED_GEOM_SITES:
            self.assertEqual(by_site[site]["before"], (OG_CODED_GEOM_CALLEE, "z52_og_coded_geom_before"))
            self.assertEqual(by_site[site]["after"], (OG_CODED_GEOM_CALLEE, "z52_og_coded_geom_after"))

    def test_nctg_output_record_a1_fix_and_hook_implementations(self) -> None:
        src = (NRAW_DIR / "nraw_opengate.c").read_text(encoding="utf-8")

        # All 4 NCTG wrappers must write to output record `a1` (never corrupting input context `a0`)
        self.assertIn("z52_og_nctg_width_wrap", src)
        self.assertIn("a1 + 0xA4ULL", src)
        self.assertIn("a1 + 0xA6ULL", src)
        self.assertIn("a1 + 0x102ULL", src)
        self.assertIn("a1 + 0x104ULL", src)
        self.assertIn("a1 + 0x336ULL", src)
        self.assertIsNone(
            re.search(r"\ba0\s*\+\s*0x(?:A4|A6|102|104|336)\b", src),
            "NCTG wrapper must NEVER write to input context a0",
        )

        # Dual-stage before+after callbacks must capture regs[1] and patch active/coded/rate outputs
        for sym in (
            "z52_nraw_rate_row_before",
            "z52_nraw_rate_row_after",
            "z52_og_active_geom_before",
            "z52_og_active_geom_after",
            "z52_og_coded_geom_before",
            "z52_og_coded_geom_after",
        ):
            self.assertIn(f"void {sym}(uint64_t *regs)", src)
        self.assertIn("saved_rate_row_ptr", src)
        self.assertIn("saved_active_geom_ptr", src)
        self.assertIn("saved_coded_geom_ptr", src)

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_stock_binary_hooks_and_data_tables(self) -> None:
        fw = STOCK_MAIN_BI.read_bytes()

        # 1. Verify all 8 BL hook call sites match expected AArch64 BL encoding
        feat = NrawOpengateFeature()
        for spec in feat.hooks():
            actual = struct.unpack_from("<I", fw, _va_to_off(spec.target_va))[0]
            imm = ((spec.orig_callee - spec.target_va) >> 2) & 0x3FFFFFF
            expected = 0x94000000 | imm
            self.assertEqual(
                actual,
                expected,
                f"BL mismatch at {spec.target_va:#x} -> {spec.orig_callee:#x}",
            )

        # 2. Verify both TENC factor tables in .data
        expected_tenc = (10, 20, 30, 40, 50, 60, 70, 15, 25)
        for tbl_va in (0x0A02AF52C0, 0x0A02AF5310):
            vals = struct.unpack_from("<9I", fw, _va_to_off(tbl_va))
            self.assertEqual(vals, expected_tenc, f"TENC table mismatch at {tbl_va:#x}")

        # 3. Verify FX 4K N-RAW .data mode dimensions (30p/25p/24p = 4032x2268)
        for i, fps in enumerate((30, 25, 24)):
            pad, f, h, w = struct.unpack_from("<4H", fw, _va_to_off(0x0A02996190 + i * 8))
            self.assertEqual((f, h, w), (fps, 2268, 4032))

        # 4. Verify all 4 NCTG .data function pointer slots (width, height, proxy, crop)
        for ptr_va, stock_fn in (
            (0x0A02987CB0, 0x406DB514),
            (0x0A02987CF0, 0x406DB594),
            (0x0A02988070, 0x406DB9D4),
            (0x0A02988670, 0x406DC2AC),
        ):
            actual_fn = struct.unpack_from("<Q", fw, _va_to_off(ptr_va))[0]
            self.assertEqual(actual_fn, stock_fn, f"NCTG slot mismatch at {ptr_va:#x}")

    @unittest.skipUnless(STOCK_MAIN_BI.exists() and shutil.which("clang"), "stock EG and clang required")
    def test_aarch64_clang_compile_clean(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            generate_vft_fsfr_header(img, td_path / "z52_nraw_vft_fsfr_gen.h", vft_slot=292, fsfr_slot_base=293)
            obj = td_path / "nraw_opengate.o"
            cmd = [
                "clang",
                "--target=aarch64-none-elf",
                "-ffreestanding",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-DZ52_RAM_NRAW_OPENGATE_SIZE=192u",
                "-I", str(ROOT / "firmware" / "z52_c120"),
                "-I", str(ROOT / "runtime"),
                "-I", str(NRAW_DIR),
                "-I", str(td_path),
                "-c", str(NRAW_DIR / "nraw_opengate.c"),
                "-o", str(obj),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"clang failed:\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()

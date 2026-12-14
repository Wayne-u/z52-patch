"""Unit tests for features/video/nraw_opengate (OpenGate + Low-Bitrate V60 N-RAW)."""
from __future__ import annotations

import struct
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
)

ROOT = Path(__file__).resolve().parent.parent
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
        self.assertEqual(feat.ram_bytes, 128)

        items = feat.menu_items()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].id, "nraw_quality")
        self.assertEqual(items[0].options, ("Normal 1.5", "Basic 1.0", "Low 0.8", "Fine 2.0"))
        self.assertEqual(items[1].id, "nraw_format")
        self.assertEqual(items[1].options, ("4K 16:9", "4K 3:2 OG", "6K 16:9", "6K 3:2 OG"))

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

    def test_hooks_count_and_alignment(self) -> None:
        feat = NrawOpengateFeature()
        specs = feat.hooks()
        expected_total = len(NRAW_RATE_ROW_SITES) + len(OG_ACTIVE_GEOM_SITES) + len(OG_CODED_GEOM_SITES)
        self.assertEqual(len(specs), expected_total)
        for s in specs:
            self.assertEqual(s.stage, "after")
            self.assertEqual(s.target_va & 3, 0)
            self.assertEqual(s.orig_callee & 3, 0)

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

        # 4. Verify NCTG .data function pointer slots
        for ptr_va, stock_fn in (
            (0x0A02987CF0, 0x406DB594),
            (0x0A02988070, 0x406DB9D4),
            (0x0A02988670, 0x406DC2AC),
        ):
            actual_fn = struct.unpack_from("<Q", fw, _va_to_off(ptr_va))[0]
            self.assertEqual(actual_fn, stock_fn, f"NCTG slot mismatch at {ptr_va:#x}")


if __name__ == "__main__":
    unittest.main()

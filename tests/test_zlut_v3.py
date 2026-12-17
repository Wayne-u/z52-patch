"""Unit tests for .ZLUT v3 host CIEDE2000 DISP VA pre-fitting and runtime v3 parser guards."""
from __future__ import annotations

import struct
import unittest
import zlib
from pathlib import Path

from tools.cube2zlut import (
    ZLUT_FILE_SIZE_V3,
    ZLUT_FLAG_VA_PREFIT,
    ZLUT_FLAG_VIDEO,
    ZLUT_VA_BUNDLE_MAGIC,
    ZLUT_VA_BUNDLE_SIZE,
    ZLUT_VERSION_V3,
    CubeLut,
    cube_to_ycbcr17,
    fit_cube_to_va_bundle,
    pack_zlut_v3,
    unpack_zlut,
)

ROOT = Path(__file__).resolve().parent.parent


def _make_slog3_to_rec709_cube(size: int = 17) -> CubeLut:
    """Synthetic S-Log3 -> Rec.709 cube for testing v3 pre-fit accuracy and packing."""
    import math

    entries = []
    for bi in range(size):
        b = bi / (size - 1)
        for gi in range(size):
            g = gi / (size - 1)
            for ri in range(size):
                r = ri / (size - 1)

                def slog3_to_709(u: float) -> float:
                    c = u * 1023.0
                    if c >= 171.2102946929:
                        lin = max(0.0, (10.0 ** ((c - 420.0) / 261.5)) * 0.19 - 0.01)
                    else:
                        lin = max(0.0, (c - 95.0) * 0.01125 / (171.2102946929 - 95.0))
                    lin = min(1.0, lin * 0.5)
                    return 4.5 * lin if lin < 0.018 else min(1.0, 1.099 * (lin ** 0.45) - 0.099)

                entries.append((slog3_to_709(r), slog3_to_709(g), slog3_to_709(b)))
    return CubeLut("Synthetic SLog3", size, (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), tuple(entries))


class TestZlutV3Prefit(unittest.TestCase):
    def test_v3_roundtrip_and_q10_bounds(self) -> None:
        cube = _make_slog3_to_rec709_cube(17)
        table = cube_to_ycbcr17(cube)
        crc = zlib.crc32(table) & 0xFFFFFFFF

        bundle, prof, mean_de = fit_cube_to_va_bundle(cube, crc, input_log="slog3")
        self.assertEqual(len(bundle), ZLUT_VA_BUNDLE_SIZE)
        self.assertIn(prof, ("slog3", "exp2", "sdr"))
        self.assertLess(mean_de, 2.5, f"Expected accurate S-Log3 pre-fit, got dE00={mean_de:.2f}")

        blob = pack_zlut_v3(table, bundle, name="ARRI Neutral SLog3", short_name="AR_NEU", flags=ZLUT_FLAG_VIDEO)
        self.assertEqual(len(blob), ZLUT_FILE_SIZE_V3)

        zf = unpack_zlut(blob)
        self.assertEqual(zf.version, ZLUT_VERSION_V3)
        self.assertEqual(zf.crc32, crc)
        self.assertTrue(zf.flags & ZLUT_FLAG_VA_PREFIT)
        self.assertEqual(zf.name, "ARRI Neutral SLog3")
        self.assertEqual(zf.short_name, "AR_NEU")
        self.assertEqual(len(zf.va_bundle), ZLUT_VA_BUNDLE_SIZE)

        va_magic, va_crc = struct.unpack_from("<II", zf.va_bundle, 0)
        self.assertEqual(va_magic, ZLUT_VA_BUNDLE_MAGIC)
        self.assertEqual(va_crc, crc)

        # Verify both LCD (+0x92) and EVF (+0xAA) Q10 matrices stay strictly within [-2048, +2047]
        for off in (0x92, 0xAA):
            q10 = struct.unpack_from("<9h", zf.va_bundle, off)
            for v in q10:
                self.assertGreaterEqual(v, -2048)
                self.assertLessEqual(v, 2047)

    def test_v3_corrupt_bundle_rejected(self) -> None:
        cube = _make_slog3_to_rec709_cube(9)
        table = cube_to_ycbcr17(cube)
        crc = zlib.crc32(table) & 0xFFFFFFFF
        bundle, _, _ = fit_cube_to_va_bundle(cube, crc, input_log="auto")
        blob = bytearray(pack_zlut_v3(table, bundle, name="Test", short_name="TST"))
        # Corrupt VA bundle magic
        blob[64 + len(table)] ^= 0xFF
        with self.assertRaises(ValueError):
            unpack_zlut(bytes(blob))

    def test_runtime_lut_io_supports_v3_within_scratch(self) -> None:
        hdr = (ROOT / "runtime" / "z52_lut_io.h").read_text(encoding="utf-8")
        src = (ROOT / "runtime" / "z52_lut_io.c").read_text(encoding="utf-8")
        self.assertIn("Z52_ZLUT_V3_FILE_SIZE", hdr)
        self.assertIn("Z52_ZLUT_VA_BUNDLE_MAGIC", hdr)
        self.assertIn("Z52_ZLUT_FLAG_VA_PREFIT", hdr)
        self.assertIn("Z52_LUT_SCRATCH_LOCK_VA", src)
        self.assertIn("0x3C00u", src)
        self.assertIn("version != 3u", src)
        # Ensure 15,251 B fits inside 16,380 B scratch buffer
        self.assertLessEqual(ZLUT_FILE_SIZE_V3, 0x3FFC)


if __name__ == "__main__":
    unittest.main()

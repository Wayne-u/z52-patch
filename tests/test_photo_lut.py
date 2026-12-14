"""Host unit tests for tools/cube2zlut.py and features/photo/photo_lut."""
from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from features.core.gate.feature import GateFeature
from features.photo.photo_lut.feature import (
    JPEG_KICK_CALL_PRIMARY_VA,
    JPEG_KICK_CALL_SECONDARY_VA,
    JPEG_KICK_CALLEE_VA,
    PHOTO_LUT_OPTIONS,
    PhotoLutFeature,
)
from tools.cube2zlut import (
    BUILTIN_PRESETS,
    GRID_SIZE,
    TABLE_BYTES,
    ZLUT_MAGIC,
    bake_rgb_fn_to_ycbcr17,
    cube_to_ycbcr17,
    eval_ycbcr17_fixed,
    main as cube2zlut_main,
    pack_zlut,
    parse_cube_text,
    rgb_to_ycbcr,
    ycbcr_to_rgb,
)
from z52patch.builder import PatchBuilder
from z52patch.image import ROOT


def _make_identity_cube_text(size: int, title: str = "Identity") -> str:
    lines = [
        "# Synthetic identity 3D LUT",
        f'TITLE "{title}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    denom = float(size - 1)
    for b in range(size):
        for g in range(size):
            for r in range(size):
                lines.append(f"{r / denom:.6f} {g / denom:.6f} {b / denom:.6f}")
    return "\n".join(lines) + "\n"


class TestCube2Zlut(unittest.TestCase):
    def test_parse_cube_17_and_33(self) -> None:
        for sz in (17, 33):
            cube = parse_cube_text(_make_identity_cube_text(sz, f"Id{sz}"))
            self.assertEqual(cube.size, sz)
            self.assertEqual(cube.title, f"Id{sz}")
            self.assertEqual(len(cube.data), sz ** 3)
            self.assertEqual(cube.data[0], (0.0, 0.0, 0.0))
            self.assertEqual(cube.data[-1], (1.0, 1.0, 1.0))

    def test_parse_cube_rejects_invalid(self) -> None:
        with self.assertRaises(ValueError):
            parse_cube_text("TITLE \"NoSize\"\n0.0 0.0 0.0\n")
        with self.assertRaises(ValueError):
            parse_cube_text("LUT_1D_SIZE 17\n")
        with self.assertRaises(ValueError):
            parse_cube_text("LUT_3D_SIZE 17\n0.0 0.0 0.0\n")

    def test_identity_lut_round_trip_accuracy(self) -> None:
        cube = parse_cube_text(_make_identity_cube_text(17))
        table = cube_to_ycbcr17(cube)
        self.assertEqual(len(table), TABLE_BYTES)
        self.assertEqual(TABLE_BYTES, 17 * 17 * 17 * 3)

        # Verify neutral gray axis stays exactly neutral on Cb/Cr
        for y in (0, 32, 64, 128, 192, 240, 255):
            oy, ocb, ocr = eval_ycbcr17_fixed(table, y, 128, 128)
            self.assertLessEqual(abs(oy - y), 2, f"neutral Y={y} -> {oy}")
            self.assertEqual(ocb, 128, f"neutral Cb shifted at Y={y}: {ocb}")
            self.assertEqual(ocr, 128, f"neutral Cr shifted at Y={y}: {ocr}")

        # Verify full RGB cube round-trip within <= 3 LSB in YCbCr
        max_err = 0
        steps = (0.0, 0.25, 0.5, 0.75, 1.0)
        for r in steps:
            for g in steps:
                for b in steps:
                    y, cb, cr = rgb_to_ycbcr(r, g, b)
                    oy, ocb, ocr = eval_ycbcr17_fixed(table, y, cb, cr)
                    err = max(abs(oy - y), abs(ocb - cb), abs(ocr - cr))
                    max_err = max(max_err, err)
        self.assertLessEqual(max_err, 3, f"Identity round-trip max YCbCr error too high: {max_err}")

    def test_pack_zlut_and_cli(self) -> None:
        cube_text = _make_identity_cube_text(17, "CLI Test")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cube_path = td_path / "id.cube"
            zlut_path = td_path / "id.zlut"
            hdr_path = td_path / "id.h"
            cube_path.write_text(cube_text, encoding="utf-8")

            rc1 = cube2zlut_main([str(cube_path), "-o", str(zlut_path)])
            self.assertEqual(rc1, 0)
            raw = zlut_path.read_bytes()
            self.assertEqual(len(raw), 16 + TABLE_BYTES)
            magic, ver, grid, cs, _res, crc = struct.unpack_from("<4sHHHHI", raw, 0)
            self.assertEqual(magic, ZLUT_MAGIC)
            self.assertEqual(ver, 1)
            self.assertEqual(grid, GRID_SIZE)
            self.assertEqual(cs, 1)
            self.assertEqual(crc, zlib.crc32(raw[16:]) & 0xFFFFFFFF)

            rc2 = cube2zlut_main([str(cube_path), "-o", str(hdr_path), "--symbol", "k_test_lut"])
            self.assertEqual(rc2, 0)
            hdr_text = hdr_path.read_text(encoding="utf-8")
            self.assertIn("k_test_lut[14739]", hdr_text)

    def test_builtin_presets_distinct(self) -> None:
        self.assertEqual(len(BUILTIN_PRESETS), 3)
        tables = [bake_rgb_fn_to_ycbcr17(fn) for _, fn in BUILTIN_PRESETS]
        self.assertEqual(len({t for t in tables}), 3)

        # Cine Teal: dark gray -> cool/teal (B > R), bright gray -> warm (R > B)
        cine_sh = ycbcr_to_rgb(*eval_ycbcr17_fixed(tables[0], 48, 128, 128))
        cine_hi = ycbcr_to_rgb(*eval_ycbcr17_fixed(tables[0], 208, 128, 128))
        self.assertGreater(cine_sh[2], cine_sh[0], f"Cine Teal shadows should be teal: {cine_sh}")
        self.assertGreater(cine_hi[0], cine_hi[2], f"Cine Teal highlights should be warm: {cine_hi}")

        # Kodak Warm: bright gray -> warm golden (R > B)
        kodak_hi = ycbcr_to_rgb(*eval_ycbcr17_fixed(tables[1], 200, 128, 128))
        self.assertGreater(kodak_hi[0], kodak_hi[2], f"Kodak Warm highlights should be warm: {kodak_hi}")

        # B&W High: saturated colors collapse near neutral chroma (with subtle selenium tint)
        for rgb in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            y, cb, cr = rgb_to_ycbcr(*rgb)
            _, ocb, ocr = eval_ycbcr17_fixed(tables[2], y, cb, cr)
            self.assertLessEqual(abs(ocb - 128), 12, f"B&W High Cb too saturated for {rgb}: {ocb}")
            self.assertLessEqual(abs(ocr - 128), 12, f"B&W High Cr too saturated for {rgb}: {ocr}")


class TestPhotoLutFeature(unittest.TestCase):
    def test_feature_metadata_menu_and_hooks(self) -> None:
        feat = PhotoLutFeature()
        self.assertEqual(feat.name, "photo_lut")
        self.assertEqual(feat.domain, "photo")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_photo_lut_tick")
        self.assertEqual(feat.ram_bytes, 128)

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].id, "photo_lut")
        self.assertEqual(items[0].options, PHOTO_LUT_OPTIONS)
        self.assertEqual(items[0].get_fn, "z52_photo_lut_menu_get")
        self.assertEqual(items[0].pick_fn, "z52_photo_lut_menu_pick")

        hooks = feat.hooks()
        self.assertEqual(len(hooks), 2)
        self.assertEqual([h.target_va for h in hooks], [JPEG_KICK_CALL_PRIMARY_VA, JPEG_KICK_CALL_SECONDARY_VA])
        for h in hooks:
            self.assertEqual(h.orig_callee, JPEG_KICK_CALLEE_VA)
            self.assertEqual(h.stage, "before")
            self.assertEqual(h.fn, "z52_photo_lut_pre_jpeg")

    def test_dry_run_aarch64_build_and_hook_verification(self) -> None:
        stock_bin = ROOT / "origin_bin" / "Z5_2_0120.bin"
        if not stock_bin.exists():
            self.skipTest("Stock firmware not present")
        builder = PatchBuilder()
        with tempfile.TemporaryDirectory() as td:
            report = builder.build_features(
                [GateFeature(), PhotoLutFeature()],
                Path(td),
                "test_photo_lut",
                dry_run=True,
            )
        self.assertTrue(report["dry_run"])
        self.assertIn("photo_lut", report["ram_slots"])
        self.assertEqual(report["ram_slots"]["photo_lut"]["size"], 128)
        self.assertEqual(len(report["hook_chains"]), 2)
        self.assertEqual(
            [c["target_va"] for c in report["hook_chains"]],
            [JPEG_KICK_CALL_PRIMARY_VA, JPEG_KICK_CALL_SECONDARY_VA],
        )


if __name__ == "__main__":
    unittest.main()

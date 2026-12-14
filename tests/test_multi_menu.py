"""Unit & AArch64 compile tests for Multi-Menu (Photo/Video/Setup) and VideoLogLutFeature."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, REGISTRY, resolve_features
from features.audio.shutter_sound.feature import ShutterSoundFeature
from features.display.false_color.feature import FalseColorFeature
from features.photo.photo_lut.feature import PhotoLutFeature
from features.video.log.feature import LogFeature
from features.video.log_lut.feature import LOG_LUT_OPTIONS, VideoLogLutFeature
from features.video.nraw_opengate.feature import NrawOpengateFeature
from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS
from z52patch.builder import PatchBuilder
from z52patch.image import Image, ROOT, va_to_offset
from z52patch.menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_MAX,
    MENU_TARGET_META,
    MenuItemSpec,
    allocate_menu_items,
    generate_menu_tables_header,
)

STOCK_EG = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"


class TestMultiMenuAndLogLut(unittest.TestCase):
    def test_feature_menu_placement_is_logical(self) -> None:
        self.assertEqual(PhotoLutFeature().menu_items()[0].target, "photo")
        self.assertEqual(LogFeature().menu_items()[0].target, "video")
        self.assertEqual(VideoLogLutFeature().menu_items()[0].target, "video")
        self.assertEqual(NrawOpengateFeature().menu_items()[0].target, "video")
        self.assertEqual(FalseColorFeature().menu_items()[0].target, "setup")
        self.assertEqual(ShutterSoundFeature().menu_items()[0].target, "setup")

        # Setup custom items must be placed after Firmware version (row 48)
        for cls in (FalseColorFeature, ShutterSoundFeature):
            self.assertGreater(cls().menu_items()[0].after_stock_row, 48)

    def test_video_log_lut_metadata_and_tables(self) -> None:
        feat = VideoLogLutFeature()
        self.assertEqual(feat.name, "log_lut")
        self.assertEqual(feat.domain, "video")
        self.assertEqual(feat.requires, ("gate", "log"))
        self.assertEqual(feat.tick_fn, "z52_log_lut_tick")
        self.assertEqual(feat.ram_bytes, 128)
        self.assertIn("log_lut", REGISTRY)

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        spec = items[0]
        self.assertEqual(spec.id, "log_lut")
        self.assertEqual(spec.target, "video")
        self.assertEqual(spec.after_stock_row, 9)
        self.assertEqual(spec.options, LOG_LUT_OPTIONS)
        self.assertEqual(len(spec.options), 5)

        tbl_hdr = LOG_LUT_DIR / "z52_log_lut_tables.h"
        self.assertTrue(tbl_hdr.is_file(), "z52_log_lut_tables.h missing")
        text = tbl_hdr.read_text(encoding="utf-8")
        self.assertIn("k_z52_log_lut_slot1_rec709[14739]", text)
        self.assertIn("k_z52_log_lut_slot2_film[14739]", text)
        self.assertIn("k_z52_log_lut_slot3_hicon[14739]", text)

    def test_multi_menu_slot_and_id_allocation_non_overlapping(self) -> None:
        specs = [
            MenuItemSpec("photo_lut", "Photo 3D LUT", ("OFF", "A", "B"), "g1", "p1", after_stock_row=47, target="photo"),
            MenuItemSpec("log", "Log type", ("N-Log", "LogC3", "S-Log3"), "g2", "p2", after_stock_row=9, target="video"),
            MenuItemSpec("log_lut", "Video Log LUT", LOG_LUT_OPTIONS, "g3", "p3", after_stock_row=9, target="video"),
            MenuItemSpec("false_color", "False color", ("OFF", "ARRI", "SmallHD"), "g4", "p4", after_stock_row=50, target="setup"),
            MenuItemSpec("shutter_sound", "Shutter sound", ("Stock", "Leica M"), "g5", "p5", after_stock_row=50, target="setup"),
        ]
        alloc = allocate_menu_items(specs)
        self.assertEqual(len(alloc), 5)

        used_slots: set[int] = set()
        used_item_ids: set[int] = set()
        for item in alloc:
            for slot in (item["label_slot"], item["value_slot"]):
                self.assertGreaterEqual(slot, MENU_SLOT_ITEM_BASE)
                self.assertLessEqual(slot, MENU_SLOT_MAX)
                self.assertNotIn(slot, used_slots)
                used_slots.add(slot)
            ids = [item["parent_item_id"]] + [
                item["opt_item_base"] + i for i in range(len(item["options"]))
            ]
            for iid in ids:
                self.assertGreaterEqual(iid, MENU_ITEM_ID_BASE)
                self.assertNotIn(iid, used_item_ids)
                used_item_ids.add(iid)

        with self.assertRaises(ValueError):
            MenuItemSpec("bad", "Bad", ("A",), "g", "p", target="invalid")

    def test_multi_menu_codegen_and_aarch64_clang_compile(self) -> None:
        if not STOCK_EG.is_file():
            self.skipTest(f"Stock EG missing: {STOCK_EG}")
        clang = shutil.which("clang")
        if not clang:
            self.skipTest("clang not found")

        img = Image(STOCK_EG.read_bytes()[:-2])
        specs = [
            *PhotoLutFeature().menu_items(),
            *LogFeature().menu_items(),
            *VideoLogLutFeature().menu_items(),
            *FalseColorFeature().menu_items(),
            *ShutterSoundFeature().menu_items(),
        ]

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            gen_h = td_path / "z52_menu_gen.h"
            alloc = generate_menu_tables_header(img, specs, gen_h)
            self.assertEqual(len(alloc), 5)
            hdr = gen_h.read_text(encoding="utf-8")
            self.assertIn("#define Z52_MENU_HAS_PHOTO       1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_VIDEO       1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_SETUP       1u", hdr)
            self.assertIn(f"const uint32_t z52_menu_photo_rows[{FW_DATA.STOCK_PHOTO_COUNT + 1}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_rows[{FW_DATA.STOCK_VIDEO_COUNT + 2}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_setup_rows[{FW_DATA.STOCK_SETUP_COUNT + 2}][11]", hdr)

            base_flags = [
                clang,
                "--target=aarch64-none-elf",
                "-ffreestanding",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-I", str(ROOT / "firmware" / "z52_c120"),
                "-I", str(ROOT / "runtime"),
                "-I", str(td_path),
                "-I", str(LOG_LUT_DIR),
                "-c",
            ]

            for src, obj in [
                (ROOT / "runtime" / "z52_menu_kit.c", td_path / "z52_menu_kit.o"),
                (LOG_LUT_DIR / "z52_log_lut.c", td_path / "z52_log_lut.o"),
            ]:
                res = subprocess.run(
                    [*base_flags, str(src), "-o", str(obj)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"clang failed for {src.name}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
                )

    def test_full_preset_dry_run_patches_all_three_menus(self) -> None:
        stock_pkg = ROOT / "origin_bin" / "Z5_2_0120.bin"
        if not stock_pkg.is_file():
            self.skipTest(f"Stock package missing: {stock_pkg}")

        feats = resolve_features(list(PRESETS["full"]))
        names = [f.name for f in feats]
        self.assertIn("log_lut", names)

        with tempfile.TemporaryDirectory() as td:
            pb = PatchBuilder()
            report = pb.build_features(feats, Path(td), "test_full_multi_menu", dry_run=True)
            self.assertIn("log_lut", report["ram_slots"])
            self.assertEqual(report["ram_slots"]["log_lut"]["size"], 128)

            targets_present = {m["target"] for m in report["menu_items"]}
            self.assertEqual(targets_present, {"photo", "video", "setup"})

            edit_offsets = {e["offset"] for e in pb.img.edits}
            for target in ("photo", "video", "setup"):
                meta = MENU_TARGET_META[target]
                self.assertIn(va_to_offset(meta["rows_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["events_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["count_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["entry_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["refresh_ptr_va"]), edit_offsets)
            self.assertIn(va_to_offset(FW_DATA.SUB_ENTRY_PTR_VA), edit_offsets)


if __name__ == "__main__":
    unittest.main()

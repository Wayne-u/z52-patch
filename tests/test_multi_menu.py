"""Unit & AArch64 compile tests for Multi-Menu (Photo/Video/Custom/Setup), 8-slot VideoLogLutFeature, and SNOR Word 2."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import tools.z52_ctl as z52_ctl
from features import PRESETS, REGISTRY, resolve_features
from features.audio.shutter_sound.feature import ShutterSoundFeature
from features.display.false_color.feature import FalseColorFeature
from features.photo.photo_lut.feature import PhotoLutFeature
from features.video.log.feature import LogFeature
from features.video.log_lut.feature import (
    LOG_LUT_OPTIONS,
    LOG_LUT_SHORT_OPTIONS,
    VideoLogLutFeature,
)
from features.video.nraw_opengate.feature import NrawOpengateFeature
from firmware.z52_c120.symbols import FW_DATA, FW_FUNCS
from z52patch.builder import PatchBuilder
from z52patch.image import Image, ROOT, va_to_offset
from z52patch.linker import _parse_elf
from z52patch.menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_MAX_OPTIONS,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_MAX,
    MENU_SLOT_SUB_OPT_BASE,
    MENU_TARGET_META,
    MenuItemSpec,
    allocate_menu_items,
    generate_menu_tables_header,
)

STOCK_EG = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"


def _assert_pure_ro_elf(tc: unittest.TestCase, obj_bytes: bytes, label: str) -> None:
    sections, _strtab, _syms = _parse_elf(obj_bytes)
    for s in sections:
        sh_type, sh_flags, sh_size = s[1], s[2], s[5]
        if (sh_flags & 2) and sh_size > 0:
            tc.assertEqual(sh_type, 1, f"{label} has non-PROGBITS alloc section (.bss forbidden)")
            tc.assertEqual(sh_flags & 1, 0, f"{label} has writable section (.data forbidden)")


class TestMultiMenuAndLogLut(unittest.TestCase):
    @unittest.skipUnless(STOCK_EG.is_file(), "C1.20 MAIN missing")
    def test_panel_redraw_matches_stock_cursor_path(self) -> None:
        img = Image(STOCK_EG.read_bytes()[:-2])
        for site, name in (
            (0x403BBED4, "fw_menu_draw_list"), (0x403BBEF0, "fw_menu_present"),
            (0x403BB054, "fw_menu_highlight"), (0x403BB080, "fw_menu_highlight"),
            (0x403BB334, "fw_menu_layout_rows"), (0x403BB33C, "fw_menu_layout_view"),
            (0x403BB344, "fw_menu_scroll_cursor"), (0x403BB34C, "fw_menu_scrollbar"),
            (0x40C076D0, "fw_fs_open"), (0x40C076F8, "fw_fs_write"), (0x40C07704, "fw_fs_close"),
        ):
            instruction = int.from_bytes(img.read(site, 4), "little")
            self.assertEqual(instruction, 0x94000000 | (((FW_FUNCS[name] - site) >> 2) & 0x3FFFFFF))
        for site, name in ((0x403BBEC0, "fw_menu_list_predicate"), (0x403BBED8, "fw_menu_frame_predicate")):
            lo = int.from_bytes(img.read(site, 4), "little")
            hi = int.from_bytes(img.read(site + 4, 4), "little")
            self.assertEqual(((hi >> 5 & 0xFFFF) << 16) | (lo >> 5 & 0xFFFF), FW_FUNCS[name])

    def test_feature_menu_placement_is_logical(self) -> None:
        # Photo Shooting Menu (0x01A): Photo 3D LUT right after Set Picture Control (HLG) [16]
        photo_spec = PhotoLutFeature().menu_items()[0]
        self.assertEqual(photo_spec.target, "photo")
        self.assertEqual(photo_spec.after_stock_row, 16)

        # Video Recording Menu (0x105): Log settings & Video Log LUT after Video file type [7],
        # False color & Video quality (N-RAW) at [9] (all on first screen without scrolling)
        log_spec = LogFeature().menu_items()[0]
        self.assertEqual(log_spec.target, "video")
        self.assertEqual(log_spec.title, "Log settings")
        self.assertEqual(log_spec.after_stock_row, 7)

        nraw_spec = NrawOpengateFeature().menu_items()[0]
        self.assertEqual(nraw_spec.target, "video")
        self.assertEqual(nraw_spec.title, "Video quality (N-RAW)")
        self.assertEqual(nraw_spec.after_stock_row, 9)

        lut_spec = VideoLogLutFeature().menu_items()[0]
        self.assertEqual(lut_spec.target, "video")
        self.assertEqual(lut_spec.after_stock_row, 7)

        fc_spec = FalseColorFeature().menu_items()[0]
        self.assertEqual(fc_spec.target, "video")
        self.assertEqual(fc_spec.after_stock_row, 9)

        # Setup -> Camera sounds (0x2D5): Shutter sound integrated directly into Camera sounds
        sh_spec = ShutterSoundFeature().menu_items()[0]
        self.assertEqual(sh_spec.target, "camera_sounds")
        self.assertEqual(sh_spec.after_stock_row, 2)

        # Every custom item must define compact short_options (<= 6 chars) to prevent '>' overlap
        for spec in (photo_spec, log_spec, nraw_spec, lut_spec, fc_spec, sh_spec):
            self.assertEqual(len(spec.short_options), len(spec.options))
            for s in spec.short_options:
                self.assertLessEqual(len(s), 6, f"short_option {s!r} too long for {spec.id}")

    def test_video_log_lut_8slot_metadata_tables_and_ctl_layout(self) -> None:
        feat = VideoLogLutFeature()
        self.assertEqual(feat.name, "log_lut")
        self.assertEqual(feat.domain, "video")
        self.assertEqual(feat.requires, ("gate", "log"))
        self.assertEqual(feat.tick_fn, "z52_log_lut_tick")
        self.assertEqual(feat.ram_bytes, 1024)
        self.assertIn("log_lut", REGISTRY)

        # Shared pure-RO runtime modules wired in c_sources
        src_names = {p.name for p in feat.c_sources}
        self.assertTrue({"z52_fs.c", "z52_lut_io.c", "z52_osd.c", "z52_ui_kit.c", "z52_cube_fit.c", "z52_log_lut.c"}.issubset(src_names))

        # 2 menu items: scrolling 16-slot selector + Import Video LUT manager
        items = feat.menu_items()
        self.assertEqual(len(items), 2)
        spec = items[0]
        self.assertEqual(spec.id, "log_lut")
        self.assertEqual(spec.target, "video")
        self.assertEqual(spec.after_stock_row, 7)
        self.assertEqual(spec.options, LOG_LUT_OPTIONS)
        self.assertEqual(spec.short_options, LOG_LUT_SHORT_OPTIONS)
        self.assertEqual(len(spec.options), 17)
        self.assertEqual(spec.options[0], "OFF")
        self.assertEqual(spec.options[1], "01: Rec.709")
        self.assertEqual(items[1].id, "log_lut_mgr")
        self.assertEqual(spec.on_open_fn, "z52_log_lut_menu_open")
        self.assertEqual(spec.get_option_label_fn, "z52_log_lut_menu_option_label")
        self.assertEqual(spec.get_short_label_fn, "z52_log_lut_menu_short_label")

        # Built-in tables: ONLY Slot 1 Rec.709; zero slot2_film / slot3_hicon anywhere in log_lut/
        slot1_hdr = LOG_LUT_DIR / "tables" / "slot1_rec709.h"
        self.assertTrue(slot1_hdr.is_file(), "tables/slot1_rec709.h missing")
        slot1_text = slot1_hdr.read_text(encoding="utf-8")
        self.assertIn("k_z52_log_lut_slot1_rec709[14739]", slot1_text)

        tbl_hdr = LOG_LUT_DIR / "z52_log_lut_tables.h"
        self.assertTrue(tbl_hdr.is_file(), "z52_log_lut_tables.h missing")
        tbl_text = tbl_hdr.read_text(encoding="utf-8")
        self.assertIn('#include "tables/slot1_rec709.h"', tbl_text)
        self.assertIn("#define Z52_LOG_LUT_BUILTIN_CNT 1u", tbl_text)

        for p in LOG_LUT_DIR.rglob("*.[ch]"):
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("slot2_film", txt, f"Legacy slot2_film still present in {p}")
            self.assertNotIn("slot3_hicon", txt, f"Legacy slot3_hicon still present in {p}")

        # Verify z52_log_lut.c uses managed .ZVL library, SNOR Word 4 persistence, and 0%-CPU hardware DISP VA
        c_text = (LOG_LUT_DIR / "z52_log_lut.c").read_text(encoding="utf-8")
        self.assertNotIn("fw_sd_is_mounted", c_text)
        self.assertNotIn("fw_heap_alloc", c_text)
        self.assertIn("z52_zvl_load_slot", c_text)
        self.assertIn("z52_persist4_read_raw", c_text)
        self.assertIn("z52_persist4_set_field", c_text)
        self.assertIn("z52_disp_va_", c_text)
        self.assertIn("z52_disp_va_set_m0_from_m1_baseline", c_text)
        self.assertIn("lv->log_lut_va = 0ULL", c_text)
        self.assertNotIn("FW_PROP_VIEW_ASSIST_G14", c_text)
        lv_pipe_text = (ROOT / "runtime" / "z52_lv_pipe.c").read_text(encoding="utf-8")
        self.assertIn("z52_mem_to_cacheable", lv_pipe_text)
        self.assertIn("dc ivac", lv_pipe_text)
        self.assertIn("dc civac", lv_pipe_text)
        self.assertIn("vqtbl4q_u8", lv_pipe_text)

        # Verify 16-slot z52_log_lut_state_t header fits <= 1024 B
        hdr_text = (LOG_LUT_DIR / "z52_log_lut.h").read_text(encoding="utf-8")
        self.assertIn("#define Z52_LOG_LUT_SLOT_COUNT  16u", hdr_text)
        self.assertIn("_Static_assert(sizeof(z52_log_lut_state_t) <= 1024u", hdr_text)

    def test_snor_word2_layout_and_crc8_codec(self) -> None:
        self.assertEqual(FW_DATA.PERSIST_WORD2_VA, 0x0A03EA23C8)
        self.assertEqual(z52_ctl.PERSIST_WORD2_VA, 0x0A03EA23C8)
        self.assertEqual(FW_DATA.PERSIST_WORD3_VA, 0x0A03EA23F8)
        self.assertEqual(z52_ctl.PERSIST_WORD3_VA, 0x0A03EA23F8)

        # Encode stock byte 0x5A + photo_lut=7 + log_lut=8 with magic 0xA000 and CRC-8
        stock_byte = 0x5A
        payload = 0xA000 | (7 << 0) | (8 << 4)
        crc = z52_ctl._crc8_16(payload)
        word = stock_byte | (payload << 8) | (crc << 24)
        dec = z52_ctl.decode_persist_word(word)
        self.assertTrue(dec["valid"])
        self.assertEqual(dec["stock_byte"], hex(stock_byte))
        self.assertEqual((dec["payload_int"] >> 0) & 0xF, 7)
        self.assertEqual((dec["payload_int"] >> 4) & 0xF, 8)

        # Factory empty (upper 24 bits zero) and bit-flipped CRC must be rejected
        self.assertFalse(z52_ctl.decode_persist_word(stock_byte)["valid"])
        self.assertFalse(z52_ctl.decode_persist_word(word ^ (1 << 24))["valid"])

    def test_multi_menu_slot_and_id_allocation_non_overlapping(self) -> None:
        self.assertEqual(MENU_MAX_OPTIONS, 9)
        self.assertEqual(MENU_SLOT_SUB_OPT_BASE + MENU_MAX_OPTIONS, MENU_SLOT_ITEM_BASE)

        specs = [
            MenuItemSpec("photo_lut", "Photo 3D LUT", ("OFF", *(f"{i}: P" for i in range(1, 9))), "g1", "p1", after_stock_row=47, target="photo"),
            MenuItemSpec("log", "Log type", ("N-Log", "LogC3", "S-Log3"), "g2", "p2", after_stock_row=9, target="video"),
            MenuItemSpec(
                "log_lut",
                "Video Log LUT",
                LOG_LUT_OPTIONS,
                "g3",
                "p3",
                after_stock_row=9,
                target="video",
                kind="list", short_options=LOG_LUT_SHORT_OPTIONS,
                on_open_fn="z52_log_lut_menu_open",
                get_option_label_fn="z52_log_lut_menu_option_label",
                get_short_label_fn="z52_log_lut_menu_short_label",
            ),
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
            self.assertEqual(len(alloc), 9)
            hdr = gen_h.read_text(encoding="utf-8")
            self.assertIn("#define Z52_MENU_HAS_PHOTO           1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_VIDEO           1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_CUSTOM          0u", hdr)
            self.assertIn("#define Z52_MENU_HAS_CAM_SOUNDS      1u", hdr)
            self.assertIn("#define Z52_MENU_HAS_SETUP           0u", hdr)
            self.assertIn(f"const uint32_t z52_menu_photo_rows[{FW_DATA.STOCK_PHOTO_COUNT + 3}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_rows[{FW_DATA.STOCK_VIDEO_COUNT + 4}][11]", hdr)
            self.assertIn(f"const uint32_t z52_menu_cam_sounds_rows[{FW_DATA.STOCK_CAMERA_SOUNDS_COUNT + 2}][11]", hdr)

            # 17-option list and nested manager transitions
            self.assertIn("z52_log_lut_menu_open", hdr)
            self.assertIn("z52_log_lut_menu_option_label", hdr)
            self.assertIn("z52_log_lut_menu_short_label", hdr)
            self.assertIn(".option_count   = 17u,", hdr)
            self.assertIn("z52_nested_events[64]", hdr)
            self.assertIn("z52_menu_back_custom", hdr)

            base_flags = [
                clang,
                "--target=aarch64-none-elf",
                "-ffreestanding",
                "-fno-pic",
                "-fno-asynchronous-unwind-tables",
                "-fno-unwind-tables",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-DZ52_RAM_LOG_LUT_SIZE=1024u",
                "-I", str(ROOT / "firmware" / "z52_c120"),
                "-I", str(ROOT / "runtime"),
                "-I", str(td_path),
                "-I", str(LOG_LUT_DIR),
                "-c",
            ]

            for src, obj, check_ro in [
                (ROOT / "runtime" / "z52_menu_kit.c", td_path / "z52_menu_kit.o", True),
                (ROOT / "runtime" / "z52_lut_io.c", td_path / "z52_lut_io.o", True),
                (LOG_LUT_DIR / "z52_log_lut.c", td_path / "z52_log_lut.o", True),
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
                if check_ro:
                    _assert_pure_ro_elf(self, obj.read_bytes(), src.name)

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
            self.assertEqual(report["ram_slots"]["log_lut"]["size"], 1024)

            targets_present = {m["target"] for m in report["menu_items"]}
            self.assertEqual(targets_present, {"photo", "video", "camera_sounds"})

            edit_offsets = {e["offset"] for e in pb.img.edits}
            for target in ("photo", "video", "camera_sounds"):
                meta = MENU_TARGET_META[target]
                self.assertIn(va_to_offset(meta["rows_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["events_ptr_va"]), edit_offsets)
                if not meta.get("reuse_hidden_items"):
                    self.assertIn(va_to_offset(meta["count_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["entry_ptr_va"]), edit_offsets)
                self.assertIn(va_to_offset(meta["refresh_ptr_va"]), edit_offsets)
            # Active domain-isolated leaf sub-page entry handlers must be hooked
            for sub_va in (
                FW_DATA.SUB_PHOTO_ENTRY_PTR_VA,
                FW_DATA.SUB_ENTRY_PTR_VA,
                FW_DATA.SUB_SETUP_ENTRY_PTR_VA,
            ):
                self.assertIn(va_to_offset(sub_va), edit_offsets)
            # Native 0x113 (Frame size/frame rate) hooks must be installed (0x111 stays stock like z63patch)
            for nat_va in (
                FW_DATA.FSFR_ROWS_PTR_VA,
                FW_DATA.FSFR_EVENTS_PTR_VA,
                FW_DATA.FSFR_ENTRY_PTR_VA,
            ):
                self.assertIn(va_to_offset(nat_va), edit_offsets)
            self.assertNotIn(va_to_offset(FW_DATA.VFT_ROWS_PTR_VA), edit_offsets)
            # Top-level Setup menu (0x297) must remain 100% stock untouched!
            self.assertNotIn(va_to_offset(FW_DATA.SETUP_COUNT_VA), edit_offsets)

    def test_tick_order_and_dynamic_rec709_curves(self) -> None:
        """False Color must tick before Video Log LUT; Slot 1 Rec.709 must have 3 distinct curve tables."""
        import re
        from features import FEATURE_ORDER

        self.assertLess(
            FEATURE_ORDER.index("false_color"),
            FEATURE_ORDER.index("log_lut"),
            "false_color must run before log_lut in tick order to avoid 1-frame OSD race",
        )
        tables_dir = ROOT / "features" / "video" / "log_lut" / "tables"
        tbls = []
        for fname in ("slot1_rec709.h", "slot1_slog3_rec709.h", "slot1_log3g10_rec709.h"):
            txt = (tables_dir / fname).read_text(encoding="utf-8")
            nums = [int(x) for x in re.findall(r"\b\d+\b", txt.split("{", 1)[1].split("}", 1)[0])]
            self.assertEqual(len(nums), 14739, f"{fname} must be 14,739 bytes")
            # Neutral gray (Cb=128, Cr=128) at mid-luma must remain strictly neutral
            mid_idx = ((6 * 17 + 8) * 17 + 8) * 3
            self.assertEqual((nums[mid_idx + 1], nums[mid_idx + 2]), (128, 128), f"{fname} neutral chroma drift")
            tbls.append(bytes(nums))
        self.assertEqual(len(set(tbls)), 3, "N-Log / S-Log3 / Log3G10 Rec.709 tables must be distinct")


if __name__ == "__main__":
    unittest.main()

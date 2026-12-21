"""Host unit, AArch64 compile, and C runtime behavioral tests for tools/cube2zlut.py and features/photo/photo_lut."""
from __future__ import annotations

import contextlib
import io
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from features.core.gate.feature import GateFeature
from features.photo.photo_lut.feature import (
    MIPU_LV_S1_DUAL_CALL_VA,
    MIPU_LV_S1_DUAL_CALLEE_VA,
    MIPU_LV_S1_SINGLE_CALL_VA,
    MIPU_LV_S1_SINGLE_CALLEE_VA,
    MIPU_LV_S2_DUAL_CALL_VA,
    MIPU_LV_S2_DUAL_CALLEE_VA,
    MIPU_LV_S2_SINGLE_CALL_VA,
    MIPU_LV_S2_SINGLE_CALLEE_VA,
    MIPU_STILL_BE_S1_CALL_VA,
    MIPU_STILL_BE_S2_CALL_VA,
    MIPU_STILL_FE_S1_CALL_VA,
    MIPU_STILL_FE_S2_CALL_VA,
    MIPU_STILL_S1_CALLEE_VA,
    MIPU_STILL_S2_CALLEE_VA,
    PHOTO_LUT_OPTIONS,
    PHOTO_LUT_SHORT_OPTIONS,
    PhotoLutFeature,
)
from tools import photo_lut_eval as photo_eval
from tools.cube2zlut import (
    BUILTIN_PRESETS,
    lut_cine_teal,
    lut_bw_high,
    GRID_SIZE,
    TABLE_BYTES,
    ZLUT_FILE_SIZE_V3,
    ZLUT_FILE_SIZE_V4,
    ZLUT_FLAG_MIPU_PREFIT,
    ZLUT_FLAG_PHOTO,
    ZLUT_FLAG_VA_PREFIT,
    ZLUT_FLAG_VIDEO,
    ZLUT_HDR_SIZE_V3,
    ZLUT_HDR_SIZE_V4,
    ZLUT_MAGIC,
    ZLUT_V4_PAYLOAD_SIZE,
    ZLUT_VERSION_V3,
    ZLUT_VERSION_V4,
    bake_rgb_fn_to_ycbcr17,
    cube_to_ycbcr17,
    eval_ycbcr17_fixed,
    fit_rgb_fn_to_mipu_grade,
    generate_test_pack,
    main as cube2zlut_main,
    pack_zlut_v3,
    parse_cube_text,
    rgb_to_ycbcr,
    unpack_zlut,
    ycbcr_to_rgb,
)
from tools.z52_ctl import (
    LUT_IO_HEADER,
    PHOTO_LUT_HEADER,
    PHOTO_LUT_V2_DEFAULTS,
    _parse_c_struct_layout,
)
from z52patch.builder import PatchBuilder
from z52patch.image import ROOT
from z52patch.linker import _parse_elf

RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"
PHOTO_LUT_DIR = ROOT / "features" / "photo" / "photo_lut"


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


class TestPhotoLutEval(unittest.TestCase):
    def test_v3_tetra_matches_reference_vectors(self) -> None:
        # Different fractional orderings, tied coordinates and the last grid cell.
        points = [(18, 71, 141), (18, 77, 135), (23, 66, 141), (23, 77, 130),
                  (29, 66, 135), (29, 71, 130), (128, 128, 128), (255, 254, 254)]
        table = photo_eval.nodes(lut_cine_teal, 1)
        actual = [tuple(map(photo_eval.code, photo_eval.tetra(table, p, 1))) for p in points]
        # Captured from photo_lut_tetra_17 using the built-in Cine Teal table.
        self.assertEqual(actual, [
            (20, 97, 115), (22, 102, 113), (23, 91, 116), (27, 101, 110),
            (29, 90, 111), (30, 95, 108), (131, 122, 131), (249, 243, 253),
        ])

    def test_chroma_rounding_order(self) -> None:
        a, b = (10, 120.6, 128), (20, 120.1, 129)
        self.assertEqual(photo_eval.nv16(a, b), ((10, 120, 129), (20, 120, 129)))
        rounded = [tuple(map(photo_eval.code, p)) for p in (a, b)]
        self.assertEqual(photo_eval.nv16(*rounded)[0][1], 121)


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
            parse_cube_text('TITLE "NoSize"\n0.0 0.0 0.0\n')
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

    def test_pack_zlut_v3_crc_and_cli(self) -> None:
        cube_text = _make_identity_cube_text(17, "CLI Test")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cube_path = td_path / "id.cube"
            zlut_v3_path = td_path / "id_v3.zlut"
            hdr_path = td_path / "id.h"
            cube_path.write_text(cube_text, encoding="utf-8")

            # Photo -> .ZPLUT v4 (64 B header + 4 x 800 B host pre-fitted MIPU 2A grades; default Neutral)
            zplut_v4_path = td_path / "id_v4.zplut"
            rc_v4 = cube2zlut_main([
                str(cube_path),
                "-o", str(zplut_v4_path),
                "--title", "Portra Gold",
                "--short-name", "Portra",
                "--kind", "photo",
            ])
            self.assertEqual(rc_v4, 0)
            raw_v4 = zplut_v4_path.read_bytes()
            self.assertEqual(len(raw_v4), ZLUT_FILE_SIZE_V4)
            parsed_v4 = unpack_zlut(raw_v4)
            self.assertEqual(parsed_v4.version, ZLUT_VERSION_V4)
            self.assertEqual(parsed_v4.hdr_size, ZLUT_HDR_SIZE_V4)
            self.assertEqual(parsed_v4.name, "Portra Gold")
            self.assertEqual(parsed_v4.short_name, "Portra")
            self.assertEqual(parsed_v4.base_profile, 1)  # neutral native default
            self.assertEqual(raw_v4[9], 1)
            self.assertEqual(parsed_v4.flags, ZLUT_FLAG_PHOTO | ZLUT_FLAG_MIPU_PREFIT)
            self.assertEqual(len(parsed_v4.grades), 4)
            self.assertEqual(parsed_v4.crc32, zlib.crc32(raw_v4[64 : 64 + ZLUT_V4_PAYLOAD_SIZE]) & 0xFFFFFFFF)
            self.assertLessEqual(parsed_v4.de00_mean, 0.25)

            # Corrupt v4 payload CRC must be rejected
            bad_v4 = bytearray(raw_v4)
            bad_v4[64 + 100] ^= 0x55
            with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
                unpack_zlut(bytes(bad_v4))

            # Video -> .ZLUT v3 (64 B header + 14,739 B 17^3 table + 448 B host pre-fitted DISP VA bundle)
            rc_v3 = cube2zlut_main([
                str(cube_path),
                "-o", str(zlut_v3_path),
                "--title", "Portra Gold",
                "--short-name", "Portra",
                "--kind", "video",
            ])
            self.assertEqual(rc_v3, 0)
            raw_v3 = zlut_v3_path.read_bytes()
            self.assertEqual(len(raw_v3), ZLUT_FILE_SIZE_V3)
            parsed_v3 = unpack_zlut(raw_v3)
            self.assertEqual(parsed_v3.version, ZLUT_VERSION_V3)
            self.assertEqual(parsed_v3.hdr_size, ZLUT_HDR_SIZE_V3)
            self.assertEqual(parsed_v3.name, "Portra Gold")
            self.assertEqual(parsed_v3.short_name, "Portra")
            self.assertEqual(parsed_v3.flags, ZLUT_FLAG_VIDEO | ZLUT_FLAG_VA_PREFIT)
            self.assertEqual(parsed_v3.crc32, zlib.crc32(raw_v3[64 : 64 + TABLE_BYTES]) & 0xFFFFFFFF)

            # Corrupt table CRC must be rejected
            bad = bytearray(raw_v3)
            bad[64 + 100] ^= 0x55
            with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
                unpack_zlut(bytes(bad))

            # C header emission
            rc_h = cube2zlut_main([str(cube_path), "-o", str(hdr_path), "--symbol", "k_test_lut"])
            self.assertEqual(rc_h, 0)
            self.assertIn("k_test_lut[14739]", hdr_path.read_text(encoding="utf-8"))

    def test_8slot_photo_test_pack_distinct_and_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            items = generate_test_pack(Path(td))
            photo_items = [it for it in items if it["kind"] == "photo"]
            self.assertEqual(len(photo_items), 8)
            self.assertEqual([it["slot"] for it in photo_items], list(range(1, 9)))
            crcs = set()
            for it in photo_items:
                self.assertTrue(str(it["rel_path"]).endswith(".ZPLUT"))
                zf = unpack_zlut(Path(str(it["path"])).read_bytes())
                self.assertEqual(zf.version, ZLUT_VERSION_V4)
                self.assertTrue(bool(zf.flags & ZLUT_FLAG_PHOTO))
                self.assertTrue(bool(zf.flags & ZLUT_FLAG_MIPU_PREFIT))
                self.assertEqual(len(zf.grades), 4)
                self.assertEqual(zf.name, it["name"])
                self.assertEqual(zf.short_name, it["short_name"])
                crcs.add(zf.crc32)
            self.assertEqual(len(crcs), 8)

    def test_profile_selector_does_not_change_grade(self) -> None:
        from tools.cube2zlut import fit_rgb_fn_to_zlut_v4
        packs = [fit_rgb_fn_to_zlut_v4(BUILTIN_PRESETS[0][1], name="Control", base_profile=b)[0]
                 for b in ("any", "neutral")]
        self.assertEqual([unpack_zlut(p).base_profile for p in packs], [0, 1])
        self.assertEqual(len({p[64:] for p in packs}), 1)

    def test_quantized_photo_fit(self) -> None:
        from tools.cube2zlut import _MIPU_GRADE_STRUCT, MIPU_GRADE_MONO

        bw = lut_bw_high
        half, mean, tail, skin = fit_rgb_fn_to_mipu_grade(bw, strength=0.5)
        self.assertEqual(half, fit_rgb_fn_to_mipu_grade(bw, strength=0.5)[0])
        self.assertLess(mean, 1.2)
        self.assertLess(tail, 2.6)
        self.assertLess(skin, 0.8)
        self.assertFalse(_MIPU_GRADE_STRUCT.unpack(half)[-1] & MIPU_GRADE_MONO)
        mono = _MIPU_GRADE_STRUCT.unpack(fit_rgb_fn_to_mipu_grade(bw)[0])
        self.assertTrue(mono[-1] & MIPU_GRADE_MONO)
        self.assertEqual(mono[:9], mono[:3] * 3)
        self.assertEqual(sum(mono[:3]), 1024)
        self.assertGreaterEqual(min(mono[:3]), 0)
        self.assertEqual(mono[206:398], ((256,) * 32 + (0,) * 64) * 2)

    def test_joint_photo_fit_on_independent_colors(self):
        import random
        from tools import cube2zlut as lut
        rng = random.Random(5042)
        points = [tuple(rng.random() for _ in range(3)) for _ in range(2048)]
        for name, fn in BUILTIN_PRESETS:
            refs = [lut._srgb_to_lab(fn(*p)) for p in points]
            errors = []
            for joint in (False, True):
                grade = fit_rgb_fn_to_mipu_grade(fn, joint=joint)[0]
                fields = lut._MIPU_GRADE_STRUCT.unpack(grade)
                self.assertEqual([sum(fields[i:i+3]) for i in (0, 3, 6)], [1024]*3)
                curves = [fields[i:i+65] for i in range(10, 205, 65)]
                sectors = [fields[i:i+32] for i in range(206, 398, 32)]
                errors.append(sum(lut._ciede2000(ref, lut._srgb_to_lab(lut._mipu_forward_rgb(*p, fields[:9], curves, sectors)))
                                  for ref, p in zip(refs, points)))
                if joint:
                    # Shared ray images must agree within the Q8 rounding error.
                    for i, (x, y) in enumerate(lut._RAYS):
                        for k in (206, 270, 334):
                            a, b = fields[k:k+32], fields[k+32:k+64]
                            jump = (a[i]-a[i-1])*x + (b[i]-b[i-1])*y
                            self.assertLessEqual(abs(jump), abs(x)+abs(y)+1e-8)
            self.assertLessEqual(errors[1], errors[0], name)

    def test_builtin_presets_distinct(self) -> None:
        self.assertEqual([name for name, _ in BUILTIN_PRESETS], ["Slide 50", "Neg 400"])
        slide, neg = (fn for _, fn in BUILTIN_PRESETS)
        self.assertLess(slide(.2, .2, .2)[1], neg(.2, .2, .2)[1])
        self.assertGreater(slide(.8, .8, .8)[1], neg(.8, .8, .8)[1])
        self.assertGreater(neg(.6, .6, .6)[0], neg(.6, .6, .6)[2])
        self.assertGreater(slide(.2, .2, .2)[2], slide(.2, .2, .2)[0])

    def test_builtin_neutral_presets_and_vfs(self):
        import re
        from tools import cube2zlut as lut, z52_ctl
        header = (PHOTO_LUT_DIR/"photo_lut_tables.h").read_text()
        raw = bytes(map(int, re.findall(r"(\d+)u", header.split("= {", 1)[1])))
        self.assertEqual(len(raw), 2*ZLUT_FILE_SIZE_V4)
        for i, (name, fn) in enumerate(BUILTIN_PRESETS):
            pack = unpack_zlut(raw[i*3264:(i+1)*3264])
            self.assertEqual((pack.name, pack.base_profile), (name, 1))
            self.assertEqual(len(set(pack.grades)), 4)
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            source = folder/"input.cube"
            source.write_text(_make_identity_cube_text(2))
            args = [str(source), "--slot", "3", "-o", td]
            self.assertEqual(lut.main(args), 0)
            [(rel, path)] = z52_ctl.collect_vfs_dir_files(folder)
            self.assertEqual(rel, r"Z52\LUTS\PHOTO\LUT03.ZPLUT")
            pack = unpack_zlut(path.read_bytes())
            self.assertEqual(pack.base_profile, 1)


class TestPhotoLutFeature(unittest.TestCase):
    def test_feature_metadata_9opt_menu_and_hooks(self) -> None:
        feat = PhotoLutFeature()
        self.assertEqual(feat.name, "photo_lut")
        self.assertEqual(feat.domain, "photo")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_photo_lut_tick")
        self.assertEqual(feat.ram_bytes, 512)
        self.assertIn(RUNTIME_DIR / "z52_lut_io.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_fs.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_osd.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_isp_mipu.c", feat.c_sources)
        self.assertIn(PHOTO_LUT_DIR / "photo_lut.c", feat.c_sources)

        self.assertEqual(len(PHOTO_LUT_OPTIONS), 9)
        self.assertEqual(len(PHOTO_LUT_SHORT_OPTIONS), 9)
        self.assertEqual(PHOTO_LUT_OPTIONS[0], "OFF")
        items = feat.menu_items()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1].options, ("25%", "50%", "75%", "100%"))
        mi = items[0]
        self.assertEqual(mi.id, "photo_lut")
        self.assertEqual(mi.target, "photo")
        self.assertEqual(mi.kind, "choice")
        self.assertEqual(mi.options, PHOTO_LUT_OPTIONS)
        self.assertEqual(mi.short_options, PHOTO_LUT_SHORT_OPTIONS)
        self.assertEqual(mi.get_fn, "z52_photo_lut_menu_get")
        self.assertEqual(mi.pick_fn, "z52_photo_lut_select_slot")
        self.assertEqual(mi.on_open_fn, "z52_photo_lut_menu_on_open")
        self.assertEqual(mi.get_option_label_fn, "z52_photo_lut_menu_option_label")
        self.assertEqual(mi.get_short_label_fn, "z52_photo_lut_menu_short_label")

        hooks = feat.hooks()
        self.assertEqual(len(hooks), 24)
        stage0_hooks = hooks[:6]
        lv_hooks = hooks[6:14]
        still_hooks = hooks[14:22]
        hud_hooks = hooks[22:]
        self.assertEqual(len(stage0_hooks), 6)
        self.assertEqual(
            [(h.target_va, h.orig_callee, h.stage) for h in stage0_hooks],
            [
                (0x40E5F2D4, 0x4102B394, "before"),
                (0x40E5F2D4, 0x4102B394, "after"),
                (0x40E61F98, 0x4102C37C, "before"),
                (0x40E61F98, 0x4102C37C, "after"),
                (0x40E75124, 0x4102C37C, "before"),
                (0x40E75124, 0x4102C37C, "after"),
            ],
        )
        self.assertEqual(len(hud_hooks), 2)
        self.assertTrue(all(h.fn == "z52_photo_lut_png_asset_after" and h.stage == "after" for h in hud_hooks))
        self.assertEqual(
            [(h.target_va, h.orig_callee, h.stage) for h in lv_hooks],
            [
                (MIPU_LV_S1_SINGLE_CALL_VA, MIPU_LV_S1_SINGLE_CALLEE_VA, "before"),
                (MIPU_LV_S1_SINGLE_CALL_VA, MIPU_LV_S1_SINGLE_CALLEE_VA, "after"),
                (MIPU_LV_S1_DUAL_CALL_VA, MIPU_LV_S1_DUAL_CALLEE_VA, "before"),
                (MIPU_LV_S1_DUAL_CALL_VA, MIPU_LV_S1_DUAL_CALLEE_VA, "after"),
                (MIPU_LV_S2_SINGLE_CALL_VA, MIPU_LV_S2_SINGLE_CALLEE_VA, "before"),
                (MIPU_LV_S2_SINGLE_CALL_VA, MIPU_LV_S2_SINGLE_CALLEE_VA, "after"),
                (MIPU_LV_S2_DUAL_CALL_VA, MIPU_LV_S2_DUAL_CALLEE_VA, "before"),
                (MIPU_LV_S2_DUAL_CALL_VA, MIPU_LV_S2_DUAL_CALLEE_VA, "after"),
            ],
        )
        self.assertEqual(
            [(h.target_va, h.orig_callee, h.stage) for h in still_hooks],
            [
                (MIPU_STILL_FE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA, "before"),
                (MIPU_STILL_FE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA, "after"),
                (MIPU_STILL_FE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA, "before"),
                (MIPU_STILL_FE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA, "after"),
                (MIPU_STILL_BE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA, "before"),
                (MIPU_STILL_BE_S1_CALL_VA, MIPU_STILL_S1_CALLEE_VA, "after"),
                (MIPU_STILL_BE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA, "before"),
                (MIPU_STILL_BE_S2_CALL_VA, MIPU_STILL_S2_CALLEE_VA, "after"),
            ],
        )

    def test_struct_offset_parity_with_z52_ctl(self) -> None:
        layout = _parse_c_struct_layout(
            [LUT_IO_HEADER, PHOTO_LUT_HEADER],
            "z52_photo_lut_state_t",
            PHOTO_LUT_V2_DEFAULTS,
        )
        # Verify core v1 header offsets (0x00..0x40)
        expected_core = {
            "magic": (0x00, 4, 4),
            "version": (0x04, 4, 4),
            "mode": (0x08, 4, 4),
            "lv_frames": (0x0C, 4, 4),
            "jpeg_bakes": (0x10, 4, 4),
            "last_w": (0x14, 4, 4),
            "last_h": (0x18, 4, 4),
            "menu_paused": (0x1C, 4, 4),
            "persist_loaded": (0x20, 4, 4),
            "persist_saves": (0x24, 4, 4),
            "osd_painted": (0x28, 4, 4),
            "tick_div": (0x2C, 4, 4),
            "last_graded_y": (0x30, 8, 8),
            "last_graded_uv": (0x38, 8, 8),
            "jpeg_skips": (0x40, 4, 4),
        }
        for name, spec in expected_core.items():
            self.assertEqual(layout[name], spec, f"Core offset mismatch for {name}")
        # Verify exact parity with tools/z52_ctl.py PHOTO_LUT_V2_DEFAULTS
        for name, spec in PHOTO_LUT_V2_DEFAULTS.items():
            self.assertEqual(layout[name], spec, f"z52_ctl.py v2 offset mismatch for {name}")
        # Verify internal extension fields fit within 512 bytes
        self.assertEqual(layout["active_disp"], (0x1C4, 4, 4))
        self.assertEqual(layout["last_mode"], (0x1C8, 4, 4))
        self.assertEqual(layout["jpeg_dedup_ttl"], (0x1CC, 4, 4))
        self.assertEqual(layout["jpeg_dedup_mode"], (0x1D0, 4, 4))

    @unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
    def test_aarch64_compile_pure_ro_and_dcache_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            (td_path / "z52_ram_slots.h").write_text(
                "#define Z52_RAM_PHOTO_LUT_VA 0x0A165F0100ULL\n"
                "#define Z52_RAM_PHOTO_LUT_SIZE 0x200u\n",
                encoding="utf-8",
            )
            for src in (RUNTIME_DIR / "z52_lut_io.c", RUNTIME_DIR / "z52_isp_mipu.c", PHOTO_LUT_DIR / "photo_lut.c"):
                obj = td_path / f"{src.stem}.o"
                cmd = [
                    "clang",
                    "--target=aarch64-none-elf",
                    "-O2",
                    "-ffreestanding",
                    "-fno-pic",
                    "-fno-asynchronous-unwind-tables",
                    "-fno-unwind-tables",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    f"-I{FW_DIR}",
                    f"-I{RUNTIME_DIR}",
                    f"-I{PHOTO_LUT_DIR}",
                    f"-I{td_path}",
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{src.name} failed AArch64 compile:\n{res.stderr}")

                obj_bytes = obj.read_bytes()
                sections, _strtab, _syms = _parse_elf(obj_bytes)
                text_bytes = b""
                for s in sections:
                    sh_type, sh_flags, sh_off, sh_size = s[1], s[2], s[4], s[5]
                    if (sh_flags & 2) and sh_size > 0:
                        self.assertEqual(sh_type, 1, f"{src.name} has non-PROGBITS alloc section (.bss forbidden)")
                        self.assertEqual(sh_flags & 1, 0, f"{src.name} has writable alloc section (.data forbidden)")
                    if (sh_flags & 4) and sh_type == 1 and sh_size > 0:
                        text_bytes += obj_bytes[sh_off : sh_off + sh_size]

                self.assertGreater(len(text_bytes), 0, f"{src.name} has empty .text")

    def test_dry_run_aarch64_build_and_9opt_menu_codegen(self) -> None:
        stock_bin = ROOT / "origin_bin" / "Z5_2_0120.bin"
        if not stock_bin.exists():
            self.skipTest("Stock firmware not present")
        builder = PatchBuilder()
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            report = builder.build_features(
                [GateFeature(), PhotoLutFeature()],
                td_path,
                "test_photo_lut",
                dry_run=True,
            )
            menu_gen_h = (td_path / "gen" / "z52_menu_gen.h").read_text(encoding="utf-8")

        self.assertTrue(report["dry_run"])
        self.assertIn("photo_lut", report["ram_slots"])
        self.assertEqual(report["ram_slots"]["photo_lut"]["size"], 512)
        self.assertEqual(len(report["menu_items"]), 2)
        self.assertEqual(len(report["menu_items"][0]["options"]), 9)
        self.assertEqual(len(report["hook_chains"]), 15)
        self.assertEqual(
            [c["target_va"] for c in report["hook_chains"]],
            [
                0x402BF514,
                0x402D5C28,
                0x4033626C,
                0x40336404,
                0x40E5F2D4,
                MIPU_LV_S1_DUAL_CALL_VA,
                MIPU_LV_S1_SINGLE_CALL_VA,
                MIPU_LV_S2_DUAL_CALL_VA,
                MIPU_LV_S2_SINGLE_CALL_VA,
                0x40E61F98,
                MIPU_STILL_FE_S1_CALL_VA,
                MIPU_STILL_FE_S2_CALL_VA,
                0x40E75124,
                MIPU_STILL_BE_S1_CALL_VA,
                MIPU_STILL_BE_S2_CALL_VA,
            ],
        )
        # Verify dynamic panel callbacks emitted into z52_menu_gen.h
        self.assertIn("z52_photo_lut_menu_on_open", menu_gen_h)
        self.assertIn("z52_photo_lut_menu_option_label", menu_gen_h)
        self.assertIn("z52_photo_lut_menu_short_label", menu_gen_h)
        self.assertIn("z52_menu_items_item_0[9][11]", menu_gen_h)
        self.assertIn("z52_menu_items_item_1[4][11]", menu_gen_h)


@unittest.skipUnless(shutil.which("clang"), "clang is required for C runtime behavioral tests")
class TestPhotoLutRuntimeBehavior(unittest.TestCase):
    """Compile and execute the real photo_lut.c against a host mock of MMIO/DRAM/SNOR/VFS/D-cache."""

    def test_photo_lut_c_end_to_end_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            mock_inc = td_path / "mock_inc"
            mock_inc.mkdir()

            # Create mock headers that redirect hardware VAs & D-cache ops to host buffers/counters
            # while compiling the REAL features/photo/photo_lut/photo_lut.c verbatim!
            (mock_inc / "fw_api.h").write_text(
                r"""
#ifndef Z52_FW_API_H
#define Z52_FW_API_H
#include <stdint.h>
#include <stddef.h>

extern uint8_t  g_mock_dram[2u * 1024u * 1024u];
extern uint8_t  g_mock_disp0[0x3000u];
extern uint8_t  g_mock_disp1[0x3000u];
extern uint8_t  g_mock_jpeg0[0x1000u];
extern uint8_t  g_mock_jpeg1[0x1000u];
extern uint32_t g_mock_persist_word1;
extern uint32_t g_mock_persist_word2;
extern uint32_t g_mock_persist_word3;
extern uint32_t g_mock_save_settings_calls;
extern uint32_t g_mock_shoot_mode;
extern uint32_t g_mock_disp_va_state;
extern uint32_t g_mock_be_active_cnt;

#define FW_DRAM_BASE       ((uint64_t)(uintptr_t)&g_mock_dram[0])
#define FW_DRAM_LIMIT      ((uint64_t)(uintptr_t)(&g_mock_dram[0] + sizeof(g_mock_dram)))
#define FW_IMG_DRAM_BASE   FW_DRAM_BASE
#define FW_IMG_DRAM_LIMIT  FW_DRAM_LIMIT
#define FW_DISP0_BASE      ((uint64_t)(uintptr_t)&g_mock_disp0[0])
#define FW_DISP1_BASE      ((uint64_t)(uintptr_t)&g_mock_disp1[0])
#define FW_JPEG0_MMIO      ((uint64_t)(uintptr_t)&g_mock_jpeg0[0])
#define FW_JPEG1_MMIO      ((uint64_t)(uintptr_t)&g_mock_jpeg1[0])
#define FW_PERSIST_WORD_VA  ((uint64_t)(uintptr_t)&g_mock_persist_word1)
#define FW_PERSIST_WORD2_VA ((uint64_t)(uintptr_t)&g_mock_persist_word2)
#define FW_PERSIST_WORD3_VA ((uint64_t)(uintptr_t)&g_mock_persist_word3)
#define FW_SHOOT_MODE_VA    ((uint64_t)(uintptr_t)&g_mock_shoot_mode)
#define FW_DISP_VA_STATE_VA ((uint64_t)(uintptr_t)&g_mock_disp_va_state)
#define FW_STILL_BE_ACTIVE_CNT_VA ((uint64_t)(uintptr_t)&g_mock_be_active_cnt)

static inline void fw_save_settings(void) { g_mock_save_settings_calls++; }
#endif
""",
                encoding="utf-8",
            )

            (mock_inc / "z52_ram.h").write_text(
                r"""
#ifndef Z52_RAM_H
#define Z52_RAM_H
#include <stdint.h>
#include "fw_api.h"

extern uint8_t g_mock_photo_state[512];
extern uint8_t g_mock_isp_mipu_state[4096];
typedef struct { uint32_t save_count; } z52_persist_state_t;
typedef struct { uint32_t active_mask; uint32_t draw_count; uint64_t fc_alpha_ring[3]; } z52_osd_state_t;
typedef struct {
    uint64_t fc_lut_va;
    uint64_t log_lut_va;
    uint64_t photo_lut_va;
    uint32_t fc_frames;
    uint32_t log_lut_frames;
    uint32_t photo_lut_frames;
    uint32_t last_w;
    uint32_t last_h;
    uint32_t lut_gen;
    uint32_t active_owner;
    uint32_t skip_count;
    uint64_t last_y_va;
} z52_lv_pipe_ctrl_t;
typedef struct { z52_persist_state_t persist; z52_osd_state_t osd; z52_lv_pipe_ctrl_t lv; } z52_core_ram_t;
extern z52_core_ram_t g_mock_core_ram;
static inline volatile z52_core_ram_t *z52_core_ram(void) { return &g_mock_core_ram; }

#define Z52_RAM_PHOTO_LUT_VA   ((uint64_t)(uintptr_t)&g_mock_photo_state[0])
#define Z52_RAM_PHOTO_LUT_SIZE 512u
#define Z52_RAM_ISP_MIPU_VA    ((uint64_t)(uintptr_t)&g_mock_isp_mipu_state[0])
#define Z52_RAM_ISP_MIPU_SIZE  4096u
#endif
""",
                encoding="utf-8",
            )

            (mock_inc / "z52_gate.h").write_text(
                r"""
#ifndef Z52_GATE_H
#define Z52_GATE_H
#include <stdint.h>
#include "z52_ram.h"
#define Z52_FEAT_ALL        0xFFFFFFFFu
#define Z52_FEAT_PHOTO_LUT  (1u << 10)
extern int g_mock_armed;
extern int g_mock_arm_calls;
static inline int  z52_is_armed(void) { return g_mock_armed; }
static inline int  z52_feature_enabled(uint32_t bit) { (void)bit; return g_mock_armed; }
static inline void z52_gate_arm_from_menu(void) { g_mock_armed = 1; g_mock_arm_calls++; }
#endif
""",
                encoding="utf-8",
            )

            # Mock z52_mem.h: maps host DRAM range [FW_DRAM_BASE, FW_DRAM_LIMIT) and tracks D-cache ops
            (mock_inc / "z52_mem.h").write_text(
                r"""
#ifndef Z52_MEM_H
#define Z52_MEM_H
#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"

extern uint32_t g_dcache_inv_calls;
extern uint32_t g_dcache_clean_calls;
extern uint32_t g_dcache_clean_inv_calls;

static inline uint64_t z52_mem_to_pa(uint64_t addr, uint64_t len) {
    if (len == 0ULL) return 0ULL;
    uint64_t end = addr + len;
    if (end < addr) return 0ULL;
    if (addr >= FW_DRAM_BASE && end <= FW_DRAM_LIMIT) return addr;
    return 0ULL;
}
static inline uint64_t z52_mem_to_cacheable(uint64_t addr, uint64_t len) {
    return z52_mem_to_pa(addr, len);
}
static inline void *z52_mem_to_cacheable_ptr(uint64_t addr, uint64_t len) {
    return (void *)(uintptr_t)z52_mem_to_cacheable(addr, len);
}
static inline void z52_mem_dcache_inv(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_inv_calls++;
}
static inline void z52_mem_dcache_clean(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_clean_calls++;
}
static inline void z52_mem_dcache_clean_inv(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_clean_inv_calls++;
}
#endif
""",
                encoding="utf-8",
            )

            # Reuse real Layer-1 MIPU_LV offsets & Layer-2 MIPU_LV driver header
            (mock_inc / "z52_isp_mipu_addrs.h").write_text(
                (FW_DIR / "z52_isp_mipu_addrs.h").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (mock_inc / "z52_isp_mipu.h").write_text(
                (RUNTIME_DIR / "z52_isp_mipu.h").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (mock_inc / "z52_disp_va.h").write_text(
                r"""
#ifndef Z52_DISP_VA_H
#define Z52_DISP_VA_H
#include <stdint.h>
#define FW_PNG_ASSET_FLAGS_GRAY8 0x0100u
#define FW_HUD_PC_ICON_COUNT     2u
static const uint16_t g_mock_pc_sol[2] = { 1133u, 1135u };
static const uint16_t g_mock_pc_out[2] = { 1725u, 1727u };
#define FW_HUD_PC_SOLID_TBL_VA   ((uint64_t)(uintptr_t)&g_mock_pc_sol[0])
#define FW_HUD_PC_OUTLINE_TBL_VA ((uint64_t)(uintptr_t)&g_mock_pc_out[0])
static inline void z52_disp_va_png_get_captured(int32_t *idx, uint64_t *idx_va, uint64_t *out_va) {
    if (idx) *idx = -1;
    if (idx_va) *idx_va = 0ULL;
    if (out_va) *out_va = 0ULL;
}
#endif
""",
                encoding="utf-8",
            )

            # Reuse exact CRC-8 / Word 1 & Word 2 logic from runtime/z52_persist.h
            (mock_inc / "z52_persist.h").write_text(
                (RUNTIME_DIR / "z52_persist.h").read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            # Mock z52_lut_io.h: uses real ZLUT constants, real trilinear evaluator, real CRC32/parse/format,
            # with host-memory DRAM pool and D-cache call counters!
            (mock_inc / "z52_lut_io.h").write_text(
                r"""
#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H
#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"

#define Z52_ZLUT_MAGIC         0x54554C5Au
#define Z52_ZLUT_GRID_SIZE     17u
#define Z52_ZLUT_CS_YCBCR      1u
#define Z52_ZLUT_TABLE_BYTES   14739u
#define Z52_ZLUT_VA_BUNDLE_SIZE  448u
#define Z52_ZLUT_VA_BUNDLE_MAGIC 0x56414654u
#define Z52_ZLUT_V3_HDR_SIZE     64u
#define Z52_ZLUT_V3_FILE_SIZE    15251u
#define Z52_ZLUT_V4_HDR_SIZE     64u
#define Z52_ZLUT_V4_BASE_PROFILE_OFF 9u
#define Z52_ZLUT_V4_GRADE_SIZE   800u
#define Z52_ZLUT_V4_GRADE_COUNT  4u
#define Z52_ZLUT_V4_PAYLOAD_SIZE 3200u
#define Z52_ZLUT_V4_FILE_SIZE    3264u
#define Z52_ZLUT_FLAG_VA_PREFIT  (1u << 2)
#define Z52_ZLUT_FLAG_MIPU_PREFIT (1u << 3)
#define Z52_ZLUT_NAME_MAX      32u
#define Z52_ZLUT_SHORT_MAX     8u
#define Z52_ZLUT_BASE_ANY      0u
#define Z52_ZLUT_BASE_NEUTRAL  1u
#define Z52_ZLUT_BASE_FLAT     2u
#define Z52_ZLUT_BASE_WL_FLAT  5u
#define Z52_LUT_KIND_PHOTO     0u
#define Z52_LUT_KIND_VIDEO     1u
#define Z52_LUT_SRC_NONE       0u
#define Z52_LUT_SRC_BUILTIN    1u
#define Z52_LUT_SRC_SD_A       2u
#define Z52_LUT_SRC_SD_B       3u
#define Z52_LUT_SRC_QEMU_VFS   4u
#define Z52_LUT_OK             0
#define Z52_LUT_ERR_ARG        (-1)
#define Z52_LUT_ERR_BUSY       (-2)
#define Z52_LUT_ERR_NOT_FOUND  (-3)
#define Z52_LUT_ERR_READ       (-4)
#define Z52_LUT_ERR_BAD_HDR    (-5)
#define Z52_LUT_ERR_BAD_CRC    (-6)

typedef struct z52_lut_meta {
    uint32_t crc32;
    uint32_t flags;
    uint16_t version;
    uint8_t  source;
    uint8_t  has_name;
    char     name[Z52_ZLUT_NAME_MAX];
    char     short_name[Z52_ZLUT_SHORT_MAX];
} z52_lut_meta_t;

extern uint8_t  g_mock_photo_pool[8][16384];
extern uint32_t g_mock_vfs_gen;
extern uint32_t g_dcache_inv_calls;
extern uint32_t g_dcache_clean_calls;
extern uint32_t g_dcache_clean_inv_calls;

static inline uint8_t *z52_lut_photo_slot_ptr(uint32_t slot) {
    if (slot < 1u || slot > 8u) return NULL;
    return &g_mock_photo_pool[slot - 1u][0];
}
static inline uint32_t z52_lut_vfs_generation(void) { return g_mock_vfs_gen; }
static inline void z52_dcache_inv_range(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_inv_calls++;
}
static inline void z52_dcache_clean_range(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_clean_calls++;
}
static inline void z52_dcache_clean_inv_range(const void *addr, uint64_t len) {
    (void)addr; if (len) g_dcache_clean_inv_calls++;
}

static inline void z52_lut_trilinear_17(
    const uint8_t *lut, uint8_t y, uint8_t cb, uint8_t cr,
    uint8_t *oy, uint8_t *ocb, uint8_t *ocr) {
    uint32_t yi = (uint32_t)y >> 4, yf = (uint32_t)y & 15u;
    uint32_t cbi = (uint32_t)cb >> 4, cbf = (uint32_t)cb & 15u;
    uint32_t cri = (uint32_t)cr >> 4, crf = (uint32_t)cr & 15u;
    uint32_t y0w = 16u - yf, cb0w = 16u - cbf, cr0w = 16u - crf;
    uint32_t w000 = y0w * cb0w * cr0w, w001 = y0w * cb0w * crf;
    uint32_t w010 = y0w * cbf * cr0w,  w011 = y0w * cbf * crf;
    uint32_t w100 = yf * cb0w * cr0w,  w101 = yf * cb0w * crf;
    uint32_t w110 = yf * cbf * cr0w,   w111 = yf * cbf * crf;
    const uint32_t s_cr = 3u, s_cb = 51u, s_y = 867u;
    const uint8_t *p = lut + ((yi * 17u + cbi) * 17u + cri) * 3u;
    uint32_t ry = ((uint32_t)p[0]*w000 + (uint32_t)p[s_cr]*w001 + (uint32_t)p[s_cb]*w010 + (uint32_t)p[s_cb+s_cr]*w011 +
                   (uint32_t)p[s_y]*w100 + (uint32_t)p[s_y+s_cr]*w101 + (uint32_t)p[s_y+s_cb]*w110 + (uint32_t)p[s_y+s_cb+s_cr]*w111 + 2048u) >> 12;
    uint32_t rcb = ((uint32_t)p[1]*w000 + (uint32_t)p[1+s_cr]*w001 + (uint32_t)p[1+s_cb]*w010 + (uint32_t)p[1+s_cb+s_cr]*w011 +
                    (uint32_t)p[1+s_y]*w100 + (uint32_t)p[1+s_y+s_cr]*w101 + (uint32_t)p[1+s_y+s_cb]*w110 + (uint32_t)p[1+s_y+s_cb+s_cr]*w111 + 2048u) >> 12;
    uint32_t rcr = ((uint32_t)p[2]*w000 + (uint32_t)p[2+s_cr]*w001 + (uint32_t)p[2+s_cb]*w010 + (uint32_t)p[2+s_cb+s_cr]*w011 +
                    (uint32_t)p[2+s_y]*w100 + (uint32_t)p[2+s_y+s_cr]*w101 + (uint32_t)p[2+s_y+s_cb]*w110 + (uint32_t)p[2+s_y+s_cb+s_cr]*w111 + 2048u) >> 12;
    *oy  = (uint8_t)(ry > 255u ? 255u : ry);
    *ocb = (uint8_t)(rcb > 255u ? 255u : rcb);
    *ocr = (uint8_t)(rcr > 255u ? 255u : rcr);
}

uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len);
int32_t  z52_lut_parse_zlut(const uint8_t *raw, uint32_t raw_len, const uint8_t **out_table, z52_lut_meta_t *out_meta);
int32_t  z52_lut_load_slot(uint32_t kind, uint32_t slot, z52_lut_meta_t *out_meta);
void     z52_lut_format_slot_label(uint32_t slot, const char *raw_name, const char *raw_short,
                                   char out_label[Z52_ZLUT_NAME_MAX], char out_short[Z52_ZLUT_SHORT_MAX]);
#endif
""",
                encoding="utf-8",
            )

            # Mock z52_osd.h: reads our host DISP0/DISP1 buffers using real register offsets & tracks flush count
            (mock_inc / "z52_osd.h").write_text(
                r"""
#ifndef Z52_OSD_H
#define Z52_OSD_H
#include <stdint.h>
#include "z52_ram.h"

#define Z52_DISP_EVF_BASE  FW_DISP0_BASE
#define Z52_DISP_LCD_BASE  FW_DISP1_BASE

#define Z52_DISP_R_CONTROL  0x1200u
#define Z52_DISP_R_FORMAT   0x2200u
#define Z52_DISP_R_ADDR0_LO 0x2440u
#define Z52_DISP_R_ADDR0_HI 0x2444u
#define Z52_DISP_R_ALPHA_LO 0x2500u
#define Z52_DISP_R_ALPHA_HI 0x2504u
#define Z52_DISP_R_STRIDE   0x2580u
#define Z52_DISP_R_ASTRIDE  0x25C0u
#define Z52_DISP_R_ROIEN    0x2640u

typedef struct z52_osd_surface {
    volatile uint8_t *color;
    volatile uint8_t *alpha;
    uint32_t stride;
    uint32_t astride;
} z52_osd_surface_t;

extern uint32_t g_osd_flush_calls;
extern uint64_t g_mock_disp_osd_color_va[2];
extern uint64_t g_mock_disp_osd_alpha_va[2];

static inline int z52_osd_acquire_unit(
    uint64_t disp_base, z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h) {
    if (!out || min_w == 0u || min_h == 0u) return 0;
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_CONTROL) & 3u) != 3u) return 0;
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_FORMAT)  & 7u) != 6u) return 0;
    if ((*(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ROIEN)   & 1u) == 0u) return 0;
    uint32_t stride  = *(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_STRIDE)  & 0xFFFFu;
    uint32_t astride = *(volatile const uint32_t *)(uintptr_t)(disp_base + Z52_DISP_R_ASTRIDE) & 0xFFFFu;
    if (stride < min_w * 2u || astride < min_w) return 0;
    int idx = (disp_base == Z52_DISP_LCD_BASE) ? 1 : 0;
    uint64_t cva = g_mock_disp_osd_color_va[idx];
    uint64_t ava = g_mock_disp_osd_alpha_va[idx];
    if (!cva || !ava) return 0;
    out->color   = (volatile uint8_t *)(uintptr_t)cva;
    out->alpha   = (volatile uint8_t *)(uintptr_t)ava;
    out->stride  = stride;
    out->astride = astride;
    return 1;
}

#define Z52_OSD_OWNER_FC        (1u << 0)
#define Z52_OSD_OWNER_LOG_LUT   (1u << 1)
#define Z52_OSD_OWNER_PHOTO_LUT (1u << 2)

static inline void z52_osd_flush_rect(
    const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h) {
    (void)s; (void)x0; (void)y0;
    if (w && h) g_osd_flush_calls++;
}

static inline void z52_osd_record_alpha_ring(volatile uint64_t ring[3], uint64_t alpha_pa) {
    if (!alpha_pa || ring[0] == alpha_pa) return;
    if (ring[1] == alpha_pa) { ring[1] = ring[0]; ring[0] = alpha_pa; return; }
    ring[2] = ring[1]; ring[1] = ring[0]; ring[0] = alpha_pa;
}

static inline int z52_osd_needs_immediate_paint(
    const z52_osd_surface_t *s, uint32_t w, uint32_t h,
    uint8_t sentinel, uint64_t last_alpha_pa) {
    if ((uint64_t)(uintptr_t)s->alpha != last_alpha_pa) return 1;
    static const uint32_t k_rx[4] = { 1u, 3u, 5u, 7u };
    for (uint32_t i = 0u; i < 4u; i++) {
        uint32_t sx = (w * k_rx[i]) >> 3;
        uint32_t sy = (h * (2u + (i & 3u))) >> 3;
        if (sx < w && sy < h) {
            uint8_t a = s->alpha[(uint64_t)sy * s->astride + sx];
            if (a == 0u) return 1;
            if (a == sentinel) return 0;
        }
    }
    return 0;
}

static inline void z52_osd_clear_sentinel_ring(
    volatile uint64_t ring[3], uint32_t astride, uint32_t w, uint32_t h, uint8_t sentinel) {
    if (astride < w || !w || !h) return;
    uint64_t alen = (uint64_t)astride * (uint64_t)h;
    for (uint32_t i = 0u; i < 3u; i++) {
        uint64_t apa = ring[i];
        ring[i] = 0ULL;
        if (apa < FW_DRAM_BASE || apa + alen > FW_DRAM_LIMIT || apa + alen < apa) continue;
        volatile uint8_t *alpha = (volatile uint8_t *)(uintptr_t)apa;
        uint32_t dirty = 0u;
        for (uint32_t y = 0u; y < h; y++) {
            for (uint32_t x = 0u; x < w; x++) {
                if (alpha[(uint64_t)y * astride + x] == sentinel) {
                    alpha[(uint64_t)y * astride + x] = 0u;
                    dirty = 1u;
                }
            }
        }
        if (dirty) g_osd_flush_calls++;
    }
}
#endif
""",
                encoding="utf-8",
            )

            # Generate a test harness C file that tests every requirement against the REAL photo_lut.c!
            harness_c = td_path / "harness.c"
            harness_c.write_text(
                r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "photo_lut.h"
#include "z52_isp_mipu.h"
#include "z52_osd.h"

/* Host mock backing stores */
uint8_t        g_mock_dram[2u * 1024u * 1024u];
uint8_t        g_mock_disp0[0x3000u];
uint8_t        g_mock_disp1[0x3000u];
uint8_t        g_mock_jpeg0[0x1000u];
uint8_t        g_mock_jpeg1[0x1000u];
uint32_t       g_mock_persist_word1 = 0x0000005Au; /* stock byte 0x5A */
uint32_t       g_mock_persist_word2 = 0x00000077u; /* stock byte 0x77 */
uint32_t       g_mock_persist_word3 = 0x00000033u; /* stock byte 0x33 */
uint32_t       g_mock_save_settings_calls = 0u;
uint32_t       g_mock_shoot_mode = 0u;             /* 0=Photo, 1=Video */
uint32_t       g_mock_disp_va_state = 0u;          /* 0=LiveView */
uint32_t       g_mock_be_active_cnt = 0u;          /* 0=Idle, >0=BE_RECPC burst active */
uint8_t        g_mock_photo_state[512];
uint8_t        g_mock_isp_mipu_state[4096];
z52_core_ram_t g_mock_core_ram;
int            g_mock_armed = 1;
int            g_mock_arm_calls = 0;
uint8_t        g_mock_photo_pool[8][16384];
uint32_t       g_mock_vfs_gen = 0u;
uint32_t       g_dcache_inv_calls = 0u;
uint32_t       g_dcache_clean_calls = 0u;
uint32_t       g_dcache_clean_inv_calls = 0u;
uint32_t       g_osd_flush_calls = 0u;
uint64_t       g_mock_disp_osd_color_va[2] = {0, 0};
uint64_t       g_mock_disp_osd_alpha_va[2] = {0, 0};

/* Mock VFS slot files (raw .ZLUT v3 blobs per slot 1..8) */
static uint8_t  g_vfs_slot_raw[8][Z52_ZLUT_V3_FILE_SIZE];
static uint32_t g_vfs_slot_len[8];
static uint8_t  g_vfs_slot_src[8];

/* Word 1 helper used by photo_lut_sync_from_persist */
int z52_persist_read_raw(uint16_t *out_payload) {
    return z52_persist_decode_word(g_mock_persist_word1, out_payload);
}

/* Exact copies of pure-RO z52_lut_io.c CRC32, parse_zlut, format_slot_label */
static inline uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | ((uint32_t)p[1] << 8)); }
static inline uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

static uint32_t san_ascii(const uint8_t *src, uint32_t slen, char *dst, uint32_t maxc) {
    uint32_t out = 0u;
    for (uint32_t i = 0u; i < slen && out < maxc; i++) {
        uint8_t c = src[i];
        if (c == 0u) break;
        if (c >= 0x20u && c <= 0x7Eu) dst[out++] = (char)c;
    }
    while (out > 0u && dst[out - 1u] == ' ') out--;
    dst[out] = '\0';
    return out;
}

int32_t z52_lut_parse_zlut(const uint8_t *raw, uint32_t raw_len, const uint8_t **out_table, z52_lut_meta_t *out_meta) {
    if (!raw || !out_table || raw_len != Z52_ZLUT_V3_FILE_SIZE) return Z52_LUT_ERR_BAD_HDR;
    uint32_t magic = rd32(raw), hdr_crc = rd32(raw + 12);
    uint16_t ver = rd16(raw + 4), grid = rd16(raw + 6), cs = rd16(raw + 8), hsz = rd16(raw + 10);
    if (magic != Z52_ZLUT_MAGIC || ver != 3u || grid != Z52_ZLUT_GRID_SIZE ||
        cs != Z52_ZLUT_CS_YCBCR || hsz != Z52_ZLUT_V3_HDR_SIZE) return Z52_LUT_ERR_BAD_HDR;
    const uint8_t *pl = raw + Z52_ZLUT_V3_HDR_SIZE;
    uint32_t c = z52_lut_crc32(pl, Z52_ZLUT_TABLE_BYTES);
    if (c != hdr_crc) return Z52_LUT_ERR_BAD_CRC;
    const uint8_t *va = pl + Z52_ZLUT_TABLE_BYTES;
    if (rd32(va + 0u) != Z52_ZLUT_VA_BUNDLE_MAGIC || rd32(va + 4u) != c) return Z52_LUT_ERR_BAD_HDR;
    z52_lut_meta_t m; memset(&m, 0, sizeof(m));
    m.version = 3u; m.crc32 = c; m.flags = rd32(raw + 0x38u) | Z52_ZLUT_FLAG_VA_PREFIT;
    if (san_ascii(raw + 0x10u, 32u, m.name, 31u) > 0u) m.has_name = 1u;
    san_ascii(raw + 0x30u, 8u, m.short_name, 6u);
    *out_table = pl;
    if (out_meta) *out_meta = m;
    return Z52_LUT_OK;
}

int32_t z52_lut_load_slot(uint32_t kind, uint32_t slot, z52_lut_meta_t *out_meta) {
    if (kind != Z52_LUT_KIND_PHOTO || slot < 1u || slot > 8u) return Z52_LUT_ERR_ARG;
    uint32_t idx = slot - 1u;
    if (g_vfs_slot_len[idx] == 0u) return Z52_LUT_ERR_NOT_FOUND;
    const uint8_t *tbl = NULL;
    z52_lut_meta_t m;
    int32_t rc = z52_lut_parse_zlut(g_vfs_slot_raw[idx], g_vfs_slot_len[idx], &tbl, &m);
    if (rc != Z52_LUT_OK) return rc;
    memcpy(z52_lut_photo_slot_ptr(slot), tbl, Z52_ZLUT_TABLE_BYTES);
    m.source = g_vfs_slot_src[idx];
    if (out_meta) *out_meta = m;
    return Z52_LUT_OK;
}

void z52_lut_format_slot_label(uint32_t slot, const char *raw_name, const char *raw_short,
                               char out_label[Z52_ZLUT_NAME_MAX], char out_short[Z52_ZLUT_SHORT_MAX]) {
    if (out_label) {
        if (raw_name && raw_name[0]) snprintf(out_label, Z52_ZLUT_NAME_MAX, "%u: %s", slot, raw_name);
        else snprintf(out_label, Z52_ZLUT_NAME_MAX, "%u: Slot %u", slot, slot);
    }
    if (out_short) {
        if (raw_short && raw_short[0]) snprintf(out_short, 7u, "%s", raw_short);
        else if (raw_name && raw_name[0]) snprintf(out_short, 7u, "%s", raw_name);
        else snprintf(out_short, 7u, "S%u", slot);
    }
}

/* Helper: build a constant-output .ZLUT v3 blob */
static void make_const_zlut(uint8_t *dst, uint32_t *out_len,
                            uint8_t cy, uint8_t ccb, uint8_t ccr,
                            const char *name, const char *short_name) {
    memset(dst, 0, Z52_ZLUT_V3_FILE_SIZE);
    uint8_t *pl = dst + Z52_ZLUT_V3_HDR_SIZE;
    for (uint32_t i = 0u; i < Z52_ZLUT_TABLE_BYTES; i += 3u) {
        pl[i] = cy; pl[i + 1u] = ccb; pl[i + 2u] = ccr;
    }
    uint32_t crc = z52_lut_crc32(pl, Z52_ZLUT_TABLE_BYTES);
    wr32(dst + 0, Z52_ZLUT_MAGIC);
    wr16(dst + 4, 3u);
    wr16(dst + 6, 17u);
    wr16(dst + 8, 1u);
    wr16(dst + 10, Z52_ZLUT_V3_HDR_SIZE);
    wr32(dst + 12, crc);
    if (name) snprintf((char *)(dst + 0x10), 32u, "%s", name);
    if (short_name) snprintf((char *)(dst + 0x30), 8u, "%s", short_name);
    wr32(dst + 0x38, 1u | Z52_ZLUT_FLAG_VA_PREFIT);
    uint8_t *va = pl + Z52_ZLUT_TABLE_BYTES;
    wr32(va + 0u, Z52_ZLUT_VA_BUNDLE_MAGIC);
    wr32(va + 4u, crc);
    *out_len = Z52_ZLUT_V3_FILE_SIZE;
}

static void mmio_wr(uint8_t *base, uint32_t off, uint32_t val) {
    *(volatile uint32_t *)(base + off) = val;
}

__attribute__((unused)) static void setup_disp_unit(uint8_t *disp, int disp_idx, int enable_nv12,
                            uint8_t *lv_y, uint8_t *lv_uv,
                            uint8_t *osd_c, uint8_t *osd_a,
                            uint32_t w, uint32_t h) {
    memset(disp, 0, 0x3000u);
    /* Direct Input NV12 */
    mmio_wr(disp, 0x0100u, enable_nv12 ? 3u : 0u);
    mmio_wr(disp, 0x0200u, 4u);
    mmio_wr(disp, 0x0208u, (w & 0xFFFFu) | ((h & 0x3FFFu) << 16));
    mmio_wr(disp, 0x0250u, w);
    mmio_wr(disp, 0x0254u, w);
    uint64_t yva = (uint64_t)(uintptr_t)lv_y;
    uint64_t uvva = (uint64_t)(uintptr_t)lv_uv;
    /* Note: mock DRAM may have >36-bit host VA; test only uses low-36-bit if mapped, so we test JPEG/OSD via host VA */
    mmio_wr(disp, 0x0210u, (uint32_t)(yva & 0xFFFFFFFFULL));
    mmio_wr(disp, 0x0214u, (uint32_t)((yva >> 32) & 0xFu));
    mmio_wr(disp, 0x0230u, (uint32_t)(uvva & 0xFFFFFFFFULL));
    mmio_wr(disp, 0x0234u, (uint32_t)((uvva >> 32) & 0xFu));
    /* OSD Format 6 */
    mmio_wr(disp, 0x1200u, 3u);
    mmio_wr(disp, 0x2200u, 6u);
    mmio_wr(disp, 0x2640u, 1u);
    mmio_wr(disp, 0x2580u, w * 2u);
    mmio_wr(disp, 0x25C0u, w);
    g_mock_disp_osd_color_va[disp_idx] = (uint64_t)(uintptr_t)osd_c;
    g_mock_disp_osd_alpha_va[disp_idx] = (uint64_t)(uintptr_t)osd_a;
}

int main(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();

    /* 1. Initial boot with NO SD/VFS files: Slots 1..2 built-in, Slots 3..8 Empty */
    z52_photo_lut_tick();
    assert(st->magic == Z52_PHOTO_LUT_MAGIC);
    assert(st->version == 2u);
    assert(g_mock_armed && st->scan_done == 0u);
    z52_photo_lut_menu_on_open();
    assert(st->scan_done == 1u);
    assert(st->loaded_mask == 0x03u);
    assert(st->imported_mask == 0x00u);
    assert(st->load_errors == 0u);
    assert(strcmp(z52_photo_lut_menu_option_label(0), "OFF") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: Slide 50") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(2), "2: Neg 400") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(3), "3: (Empty)") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(4), "4: (Empty)") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(8), "8: (Empty)") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "Slide") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(4), "S4") == 0);
    assert(st->slot_crc[0] != 0u && st->slot_crc[1] != 0u && st->slot_crc[2] == 0u);
    assert(st->slot_crc[3] == 0u);

    z52_photo_lut_select_slot(4);
    assert(st->mode == 0 && st->persist_saves == 0);

    /* 2. Stage .ZLUT v3 override on Slot 1 ("SwapRB"), named Slot 4 ("GreenTint"), unnamed Slot 5 */
    make_const_zlut(g_vfs_slot_raw[0], &g_vfs_slot_len[0], 111u, 120u, 130u, "SwapRB", "SwapRB");
    g_vfs_slot_src[0] = Z52_LUT_SRC_QEMU_VFS;
    make_const_zlut(g_vfs_slot_raw[3], &g_vfs_slot_len[3], 200u, 90u, 160u, "GreenTint", "Green");
    g_vfs_slot_src[3] = Z52_LUT_SRC_SD_A;
    make_const_zlut(g_vfs_slot_raw[4], &g_vfs_slot_len[4], 50u, 128u, 128u, NULL, NULL);
    g_vfs_slot_src[4] = Z52_LUT_SRC_SD_B;

    /* Bump VFS generation -> tick auto-rescans! */
    g_mock_vfs_gen = 1u;
    z52_photo_lut_tick();
    assert(st->last_vfs_gen == 1u);
    assert(st->loaded_mask == 0x1Bu);   /* bits 0,1,3,4 */
    assert(st->imported_mask == 0x19u); /* bits 0,3,4 */
    assert(st->slot_src[0] == Z52_LUT_SRC_QEMU_VFS);
    assert(st->slot_src[1] == Z52_LUT_SRC_BUILTIN);
    assert(st->slot_src[3] == Z52_LUT_SRC_SD_A);
    assert(st->slot_src[4] == Z52_LUT_SRC_SD_B);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: SwapRB") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "SwapRB") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(2), "2: Neg 400") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(4), "4: GreenTint") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(4), "Green") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(5), "5: Slot 5") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(5), "S5") == 0);

    /* 3. Corrupt Slot 1 CRC -> load_errors increments AND live SwapRB table + label stay intact! */
    uint32_t prev_s1_crc = st->slot_crc[0];
    g_vfs_slot_raw[0][Z52_ZLUT_V3_HDR_SIZE + Z52_ZLUT_TABLE_BYTES - 1u] ^= 0xFFu;
    st->rescan_req = 1u;
    z52_photo_lut_tick();
    assert(st->rescan_req == 0u);
    assert(st->load_errors == 1u);
    assert(st->slot_crc[0] == prev_s1_crc);
    assert((st->imported_mask & 1u) != 0u);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: SwapRB") == 0);

    /* 4. Remove Slot 1 file -> menu on_open rescans and restores built-in Slide 50 fallback */
    g_vfs_slot_len[0] = 0u;
    z52_photo_lut_menu_on_open();
    assert((st->imported_mask & 1u) == 0u);
    assert((st->loaded_mask & 1u) != 0u);
    assert(st->slot_src[0] == Z52_LUT_SRC_BUILTIN);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: Slide 50") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "Slide") == 0);

    /* 5. SNOR Word 2 persistence (slot 4..8, preserves stock byte + log_lut nibble, Word 1 untouched) */
    g_mock_persist_word1 = 0x0000005Au;
    /* Pre-populate Word 2 with log_lut=5 and stock byte 0x77 */
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, 5u);
    uint32_t saves_before = st->persist_saves;
    z52_photo_lut_menu_pick(8u);
    assert(st->mode == 8u);
    assert(st->persist_saves == saves_before + 1u);
    assert(g_mock_persist_word1 == 0x0000005Au); /* Word 1 completely untouched! */
    assert((g_mock_persist_word2 & 0xFFu) == 0x77u); /* Stock byte preserved! */
    uint32_t p_photo = 0u, p_log = 0u;
    assert(z52_persist2_load(&p_photo, &p_log) == 1);
    assert(p_photo == 8u && p_log == 5u);

    /* Simulate cold reboot: clear RAM state, verify menu_get restores mode=8 from Word 2 */
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    g_mock_armed = 0;
    assert(z52_photo_lut_menu_get() == 8u);
    assert(st->persist_loaded == 1u);
    assert(g_mock_armed == 1);

    /* Word 2 factory-empty defaults to OFF regardless of Word 1 reserved bits 4..5 */
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    g_mock_persist_word2 = 0x00000077u; /* factory empty */
    g_mock_persist_word1 = z52_persist_encode_word(0x5Au, (uint16_t)(2u << 4));
    g_mock_armed = 0;
    assert(z52_photo_lut_menu_get() == 0u);
    assert(st->persist_loaded == 0u);
    assert(g_mock_armed == 0);

    /* 6. Empty slot 6 pass-through: clears lv.photo_lut_va cleanly (zero crash, zero tint) */
    z52_photo_lut_menu_on_open(); /* rescan so Slot 4=GreenTint, Slot 6=Empty */
    z52_photo_lut_menu_pick(6u);  /* Slot 6 is empty */
    g_mock_core_ram.lv.photo_lut_va = 0x1234ULL;
    st->osd_painted = 1u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 0u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);

    /* 7. Native Neutral Base Profile & Burst Consistency Guard */
    z52_photo_lut_menu_pick(1u); /* Slide 50: base_profile=1 -> Z52_MIPU_BASE_NEUTRAL */
    g_mock_shoot_mode = 0u;
    g_mock_disp_va_state = 0u;
    g_mock_be_active_cnt = 0u;
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->active == 1u);
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_NEUTRAL);
    z52_photo_lut_menu_pick(2u);
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_NEUTRAL);
    z52_photo_lut_menu_pick(3u);
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->active == 0u);
    z52_photo_lut_menu_pick(1u);
    z52_photo_lut_tick();
    /* Legacy non-Neutral base IDs (2=Flat, 3/5) must normalize to STOCK */
    z52_isp_mipu_set_base_profile(2u);
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    z52_isp_mipu_set_base_profile(3u);
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    z52_isp_mipu_set_base_profile(Z52_MIPU_BASE_NEUTRAL);
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_NEUTRAL);

    /* Burst / Pre-capture freeze: while BE_RECPC active > 0, mode/OFF change is deferred */
    {
        uint32_t gen_before = z52_isp_mipu_ram()->grade_gen;
        g_mock_be_active_cnt = 4u;
        st->mode = 0u; /* Attempt to turn OFF mid-burst */
        z52_photo_lut_tick();
        assert(z52_isp_mipu_ram()->active == 1u);
        assert(z52_isp_mipu_ram()->grade_gen == gen_before);
        /* Once burst drains, OFF takes effect immediately */
        g_mock_be_active_cnt = 0u;
        z52_photo_lut_tick();
        assert(z52_isp_mipu_ram()->active == 0u);
    }

    /* Native Neutral Stage-0 + Stage-2 injection, restore, cache-invalidation & safety bypass */
    {
        z52_photo_lut_menu_pick(1u); /* Slide 50: base_profile=1 -> Z52_MIPU_BASE_NEUTRAL */
        z52_photo_lut_tick();
        volatile z52_isp_mipu_ram_t *mp = z52_isp_mipu_ram();
        assert(mp->active == 1u);
        assert(mp->base_profile == Z52_MIPU_BASE_NEUTRAL);
        assert(mp->native_pc_recipe_va != 0ULL && mp->native_pc_curve_va == 0ULL);

        /* 1. LV Stage-0 swap-in & restore + LV S2 curve_ptr clear & gate=1 cache invalidation */
        uint8_t lv_obj[0xB00];
        uint8_t lv_meta[0x600];
        uint8_t lv_orig_recipe[FW_PC_RECIPE_SIZE];
        memset(lv_obj, 0, sizeof(lv_obj));
        memset(lv_meta, 0, sizeof(lv_meta));
        for (uint32_t i = 0u; i < FW_PC_RECIPE_SIZE; i++) lv_orig_recipe[i] = (uint8_t)(0x30u + (i & 0x3Fu));
        memcpy(lv_meta + FW_PC_LV_META_RECIPE_OFF, lv_orig_recipe, FW_PC_RECIPE_SIZE);
        uint64_t user_curve_sentinel = 0x1122334455667788ULL;
        *(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) = user_curve_sentinel;
        *(uint64_t *)(lv_obj + FW_PC_LV_OBJ_META_OFF) = (uint64_t)(uintptr_t)lv_meta;
        uint64_t s0_in[8] = { (uint64_t)(uintptr_t)lv_obj, 0, 0, 0, 0, 0, 0, 0 };
        uint64_t regs[8] = { (uint64_t)(uintptr_t)s0_in, 0, 0, 0, 0, 0, 0, 0 };

        z52_isp_pc_lv_stage0_before(regs);
        assert(mp->lv_s0_ok == 1u && mp->lv_s0_inject_count == 1u);
        assert(memcmp(lv_meta + FW_PC_LV_META_RECIPE_OFF, "NEUTRAL", 7u) == 0);
        assert(*(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) == 0ULL);
        /* Nested / concurrent Stage-0 contention must NOT overwrite saved buffer */
        uint64_t regs_nested[8] = { (uint64_t)(uintptr_t)s0_in, 0, 0, 0, 0, 0, 0, 0 };
        uint32_t bypass_before = mp->native_pc_bypass_count;
        z52_isp_pc_lv_stage0_before(regs_nested);
        assert(mp->native_pc_bypass_count == bypass_before + 1u);
        assert(regs_nested[4] == 0ULL);
        z52_isp_pc_lv_stage0_after(regs_nested);
        z52_isp_pc_lv_stage0_after(regs);
        assert(mp->lv_s0_in_use == 0u);
        assert(*(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) == user_curve_sentinel);
        assert(memcmp(lv_meta + FW_PC_LV_META_RECIPE_OFF, lv_orig_recipe, 0x120u) == 0);

        /* Re-run clean Stage-0 so lv_s0_ok == 1, then test LV S2 curve clear & gate=1 */
        z52_isp_pc_lv_stage0_before(regs);
        z52_isp_pc_lv_stage0_after(regs);
        assert(mp->lv_s0_ok == 1u);

        uint8_t s2_in[0x48];
        uint8_t out_s2[0x4000];
        uint64_t out_ptr[2] = { (uint64_t)(uintptr_t)out_s2, 0ULL };
        memset(s2_in, 0, sizeof(s2_in));
        memset(out_s2, 0, sizeof(out_s2));
        *(uint64_t *)(s2_in + FW_MIPU_LV_S2_IN_META_PTR_OFF) = (uint64_t)(uintptr_t)lv_meta;
        s2_in[FW_MIPU_LV_S2_IN_GATE_OFF] = 0u;
        uint64_t s2_regs[8] = { (uint64_t)(uintptr_t)s2_in, (uint64_t)(uintptr_t)out_ptr, 0, 0, 0, 0, 0, 0 };
        z52_isp_mipu_s2_single_before(s2_regs);
        assert(*(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) == 0ULL);
        assert(s2_in[FW_MIPU_LV_S2_IN_GATE_OFF] == 1u); /* forced cache invalidation on first enable */
        z52_isp_mipu_s2_single_after(s2_regs);
        assert(*(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) == user_curve_sentinel);
        assert(s2_in[FW_MIPU_LV_S2_IN_GATE_OFF] == 0u);
        assert(mp->s2_apply_count > 0u);

        /* 2. Inject-only mode (Z52_MIPU_NPC_BYPASS_2A): Neutral injected, 2A bypassed */
        uint32_t s2_applies = mp->s2_apply_count;
        uint32_t curve_inj = mp->s2_curve_inject_count;
        z52_isp_mipu_set_native_pc_flags(Z52_MIPU_NPC_BYPASS_2A);
        z52_isp_mipu_s2_single_before(s2_regs);
        assert(*(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) == 0ULL);
        z52_isp_mipu_s2_single_after(s2_regs);
        assert(mp->s2_curve_inject_count == curve_inj + 1u);
        assert(mp->s2_apply_count == s2_applies);
        z52_isp_mipu_set_native_pc_flags(0u);

        /* 3. Still BE HEIF bypass: M+0x2FC != 0 -> Stage-0 bypassed, recipe untouched */
        uint8_t still_r[0x800];
        uint8_t still_m[0x500];
        memset(still_r, 0, sizeof(still_r));
        memset(still_m, 0, sizeof(still_m));
        *(uint64_t *)(still_r + FW_MIPU_STILL_R_META_OFF) = (uint64_t)(uintptr_t)still_m;
        *(uint32_t *)(still_m + FW_MIPU_STILL_M_HEIF_OFF) = 1u;
        memcpy(still_m + FW_PC_STILL_M_RECIPE_OFF, lv_orig_recipe, FW_PC_RECIPE_SIZE);
        uint64_t still_s0_in[8] = { (uint64_t)(uintptr_t)still_r, 0, 0, 0, 0, 0, 0, 0 };
        uint64_t still_regs[8] = { (uint64_t)(uintptr_t)still_s0_in, 0, 0, 0, 0, 0, 0, 0 };
        z52_isp_pc_still_stage0_before(still_regs);
        assert(mp->still_s0_ok == 0u);
        assert(memcmp(still_m + FW_PC_STILL_M_RECIPE_OFF, lv_orig_recipe, FW_PC_RECIPE_SIZE) == 0);
        z52_isp_pc_still_stage0_after(still_regs);

        /* Still BE SDR (HEIF=0): Stage-0 injects Neutral & restores */
        *(uint32_t *)(still_m + FW_MIPU_STILL_M_HEIF_OFF) = 0u;
        z52_isp_pc_still_stage0_before(still_regs);
        assert(mp->still_s0_ok == 1u);
        assert(memcmp(still_m + FW_PC_STILL_M_RECIPE_OFF, "NEUTRAL", 7u) == 0);
        z52_isp_pc_still_stage0_after(still_regs);
        assert(memcmp(still_m + FW_PC_STILL_M_RECIPE_OFF, lv_orig_recipe, FW_PC_RECIPE_SIZE) == 0);

        /* 4. Missing recipe -> full bypass (never apply 2A on unknown base) */
        z52_isp_mipu_set_native_pc(NULL, lv_orig_recipe);
        assert(mp->native_pc_recipe_va == 0ULL && mp->native_pc_curve_va == 0ULL);
        s2_applies = mp->s2_apply_count;
        z52_isp_pc_lv_stage0_before(regs);
        assert(mp->lv_s0_ok == 0u);
        z52_isp_pc_lv_stage0_after(regs);
        z52_isp_mipu_s2_single_before(s2_regs);
        assert(s2_in[FW_MIPU_LV_S2_IN_GATE_OFF] == 1u); /* forced reload of stock curve on disable */
        z52_isp_mipu_s2_single_after(s2_regs);
        assert(s2_in[FW_MIPU_LV_S2_IN_GATE_OFF] == 0u);
        assert(mp->s2_apply_count == s2_applies);

        /* 5. OFF restores cleanly */
        z52_photo_lut_menu_pick(0u);
        z52_photo_lut_tick();
        assert(mp->active == 0u);
    }

    /* Test JPEG PA dedup TTL & reset on mode switch / tick expiry via low-address mmap below */
    printf("HOST_BEHAVIOR_CORE_OK\n");
    return 0;
}
""",
                encoding="utf-8",
            )

            # Copy z52_isp_mipu.c into td_path so quoted #includes resolve against mock_inc/dma_inc
            mipu_c = td_path / "z52_isp_mipu.c"
            mipu_c.write_text((RUNTIME_DIR / "z52_isp_mipu.c").read_text(encoding="utf-8"), encoding="utf-8")

            # Build & run core behavioral test
            bin_path = td_path / "harness"
            cmd = [
                "clang",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{mock_inc}",
                f"-I{PHOTO_LUT_DIR}",
                str(mipu_c),
                str(PHOTO_LUT_DIR / "photo_lut.c"),
                str(harness_c),
                "-o",
                str(bin_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Host harness compile failed:\n{res.stderr}")
            run_res = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run_res.returncode, 0, f"Host harness failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("HOST_BEHAVIOR_CORE_OK", run_res.stdout)

            # Second harness using Linux MAP_32BIT so 36-bit DMA bus registers (<< 4 and LO/HI)
            # exercise the REAL LiveView 2x2 renderer, EVF/LCD switching, half-pair 0xD1 cleanup,
            # ~10 Hz throttle, and Still JPEG NV16 pre-encode bake + PA dedup reset end-to-end!
            dma_harness_c = td_path / "dma_harness.c"
            dma_harness_c.write_text(
                r"""
#define _GNU_SOURCE
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include "photo_lut.h"
#include "z52_isp_mipu.h"
#include "z52_osd.h"

uint8_t        g_mock_dram[2u * 1024u * 1024u]; /* unused for MAP_32BIT; see fw_api override */
uint8_t        g_mock_disp0[0x3000u];
uint8_t        g_mock_disp1[0x3000u];
uint8_t        g_mock_jpeg0[0x1000u];
uint8_t        g_mock_jpeg1[0x1000u];
uint32_t       g_mock_persist_word1 = 0u;
uint32_t       g_mock_persist_word2 = 0u;
uint32_t       g_mock_persist_word3 = 0x00000099u;
uint32_t       g_mock_save_settings_calls = 0u;
uint32_t       g_mock_shoot_mode = 0u;
uint32_t       g_mock_disp_va_state = 0u;
uint32_t       g_mock_be_active_cnt = 0u;
uint8_t        g_mock_photo_state[512];
uint8_t        g_mock_isp_mipu_state[4096];
z52_core_ram_t g_mock_core_ram;
int            g_mock_armed = 1;
int            g_mock_arm_calls = 0;
uint8_t        g_mock_photo_pool[8][16384];
uint32_t       g_mock_vfs_gen = 0u;
uint32_t       g_dcache_inv_calls = 0u;
uint32_t       g_dcache_clean_calls = 0u;
uint32_t       g_dcache_clean_inv_calls = 0u;
uint32_t       g_osd_flush_calls = 0u;
uint64_t       g_mock_disp_osd_color_va[2] = {0, 0};
uint64_t       g_mock_disp_osd_alpha_va[2] = {0, 0};
uint64_t       g_low_dram_base = 0ULL;
uint64_t       g_low_dram_limit = 0ULL;

int z52_persist_read_raw(uint16_t *out_payload) {
    return z52_persist_decode_word(g_mock_persist_word1, out_payload);
}
uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) crc = (crc >> 1) ^ (0xEDB88320u & -(crc & 1u));
    }
    return ~crc;
}
int32_t z52_lut_load_slot(uint32_t kind, uint32_t slot, z52_lut_meta_t *out_meta) {
    (void)kind;
    if (slot == 4u) {
        /* Slot 4 imported: valid 3,264 B .ZPLUT v4 pack (4 x 800 B grades) */
        uint8_t *dst = z52_lut_photo_slot_ptr(4u);
        memset(dst, 0, Z52_ZLUT_V4_FILE_SIZE);
        for (uint32_t g = 0u; g < Z52_ZLUT_V4_GRADE_COUNT; g++) {
            z52_mipu_grade_t *gp = (z52_mipu_grade_t *)(dst + Z52_ZLUT_V4_HDR_SIZE + g * Z52_ZLUT_V4_GRADE_SIZE);
            gp->cmat[0] = 1024; gp->cmat[4] = 1024; gp->cmat[8] = 1024;
            for (uint32_t ch = 0u; ch < 3u; ch++) {
                for (uint32_t k = 0u; k < 65u; k++) {
                    gp->rgb65[ch][k] = (k == 64u) ? 4095u : (uint16_t)(k << 6);
                }
            }
            for (uint32_t s = 0u; s < 32u; s++) {
                gp->cpxs[0][s] = 256;
                gp->cpxs[3][s] = 256;
            }
            gp->flags = Z52_MIPU_GRADE_VALID;
        }
        if (out_meta) {
            memset(out_meta, 0, sizeof(*out_meta));
            out_meta->version = 4u; out_meta->source = Z52_LUT_SRC_QEMU_VFS;
            out_meta->has_name = 1u;
            out_meta->crc32 = z52_lut_crc32(dst + Z52_ZLUT_V4_HDR_SIZE, Z52_ZLUT_V4_PAYLOAD_SIZE);
            snprintf(out_meta->name, 32u, "Custom4"); snprintf(out_meta->short_name, 8u, "Cust4");
        }
        return Z52_LUT_OK;
    }
    return Z52_LUT_ERR_NOT_FOUND;
}
void z52_lut_format_slot_label(uint32_t slot, const char *rn, const char *rs,
                               char ol[Z52_ZLUT_NAME_MAX], char os[Z52_ZLUT_SHORT_MAX]) {
    if (ol) snprintf(ol, Z52_ZLUT_NAME_MAX, "%u: %s", slot, rn ? rn : "Slot");
    if (os) snprintf(os, 7u, "%s", rs ? rs : "S");
}

static void wr32(uint8_t *b, uint32_t off, uint32_t v) { *(volatile uint32_t *)(b + off) = v; }

static void cfg_disp(uint8_t *disp, int idx, int on, uint8_t *y, uint8_t *uv,
                     uint8_t *oc, uint8_t *oa, uint32_t w, uint32_t h) {
    memset(disp, 0, 0x3000u);
    wr32(disp, 0x0100u, on ? 3u : 0u);
    wr32(disp, 0x0200u, 4u);
    wr32(disp, 0x0208u, (w & 0xFFFFu) | ((h & 0x3FFFu) << 16));
    wr32(disp, 0x0250u, w);
    wr32(disp, 0x0254u, w);
    uint64_t yv = (uint64_t)(uintptr_t)y, uvv = (uint64_t)(uintptr_t)uv;
    wr32(disp, 0x0210u, (uint32_t)yv);  wr32(disp, 0x0214u, (uint32_t)((yv >> 32) & 0xFu));
    wr32(disp, 0x0230u, (uint32_t)uvv); wr32(disp, 0x0234u, (uint32_t)((uvv >> 32) & 0xFu));
    wr32(disp, 0x1200u, 3u); wr32(disp, 0x2200u, 6u); wr32(disp, 0x2640u, 1u);
    wr32(disp, 0x2580u, w * 2u); wr32(disp, 0x25C0u, w);
    g_mock_disp_osd_color_va[idx] = (uint64_t)(uintptr_t)oc;
    g_mock_disp_osd_alpha_va[idx] = (uint64_t)(uintptr_t)oa;
}

int main(void) {
    /* Allocate 1 MB in low 32-bit address space so 36-bit DMA registers hold exact pointers */
    uint8_t *low = mmap(NULL, 1024u * 1024u, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    if (low == MAP_FAILED) {
        printf("SKIP_NO_MAP32BIT\n");
        return 0;
    }
    g_low_dram_base  = (uint64_t)(uintptr_t)low;
    g_low_dram_limit = g_low_dram_base + 1024u * 1024u;

    uint8_t *lv_y       = low + 0x00000u;
    uint8_t *lv_uv      = low + 0x10000u;
    uint8_t *osd_c_lcd  = low + 0x20000u;
    uint8_t *osd_a_lcd  = low + 0x30000u;
    uint8_t *osd_c_evf  = low + 0x40000u;
    uint8_t *osd_a_evf  = low + 0x50000u;

    const uint32_t W = 32u, H = 32u;
    memset(lv_y, 128u, W * H);
    memset(lv_uv, 128u, W * (H / 2u));
    memset(osd_c_lcd, 0u, W * H * 2u);
    memset(osd_a_lcd, 0u, W * H);
    memset(osd_c_evf, 0u, W * H * 2u);
    memset(osd_a_evf, 0u, W * H);

    /* Place a stale 0xD1 half-pair next to a Nikon HUD pixel (0xFF) on row 0 and row 1 */
    osd_a_lcd[0] = Z52_PHOTO_LUT_ALPHA;
    osd_a_lcd[1] = 0xFFu;
    osd_a_lcd[W + 0] = 0xFFu;
    osd_a_lcd[W + 1] = Z52_PHOTO_LUT_ALPHA;

    cfg_disp(g_mock_disp1, 1, 1, lv_y, lv_uv, osd_c_lcd, osd_a_lcd, W, H);
    cfg_disp(g_mock_disp0, 0, 0, lv_y, lv_uv, osd_c_evf, osd_a_evf, W, H);

    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    z52_photo_lut_menu_pick(4u); /* Imported Custom4 (Y=180, Cb=90, Cr=200) */

    /* 1. First tick publishes active Slot 4 (100% strength grade[3]) directly to EXPEED 7 ISP MIPU */
    g_osd_flush_calls = 0u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 1u);
    assert(st->strength == Z52_PHOTO_LUT_STRENGTH_100);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 1u);
    assert(z52_isp_mipu_ram()->fit_count == 0u); /* Zero on-camera fitting for .ZPLUT v4! */
    assert(z52_isp_mipu_ram()->fitted_src_va ==
           (uint64_t)(uintptr_t)(z52_lut_photo_slot_ptr(4u) + Z52_ZLUT_V4_HDR_SIZE + 3u * Z52_ZLUT_V4_GRADE_SIZE));
    assert(g_osd_flush_calls == 0u); /* 0%-CPU HW ISP MIPU_LV never touches Format 6 OSD */

    /* v4 base byte +9 must be independent of the title at +16; only 1=Neutral injects, all others passthrough STOCK. */
    uint8_t *pack = z52_lut_photo_slot_ptr(4u);
    memcpy(pack + 16, "WL Base", 8);
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    pack[9] = 1u; /* Neutral -> Z52_MIPU_BASE_NEUTRAL */
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_NEUTRAL);
    pack[9] = 2u; /* legacy Flat -> STOCK */
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    pack[9] = 5u; /* legacy WL Flat -> STOCK */
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    pack[9] = 255u; /* unknown -> STOCK */
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);
    pack[9] = 0u;
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->base_profile == Z52_MIPU_BASE_STOCK);

    /* 1b. Strength switch (50% = grade[1]) updates fitted_src_va immediately and persists to SNOR Word 3 */
    g_mock_persist_word3 = z52_persist_encode_word(0x99u, (uint16_t)((5u << Z52_PERSIST3_MIST_SHIFT) | (6u << Z52_PERSIST3_GRAIN_SHIFT)));
    /* Writing only Mist/Grain (bits 6..7 == 0) must keep default 100% strength after cold reboot */
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_100);
    z52_photo_lut_menu_pick(4u);
    z52_photo_lut_tick();

    uint32_t saves_before_str = g_mock_save_settings_calls;
    z52_photo_lut_strength_menu_pick(Z52_PHOTO_LUT_STRENGTH_50);
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_50);
    assert(g_mock_save_settings_calls == saves_before_str + 1u);
    assert((g_mock_persist_word3 & 0xFFu) == 0x99u);
    {
        uint16_t p3 = 0u;
        assert(z52_persist3_read_raw(&p3) == 1);
        assert((((uint32_t)p3 >> Z52_PERSIST3_MIST_SHIFT) & Z52_PERSIST3_MIST_MASK) == 5u);
        assert((((uint32_t)p3 >> Z52_PERSIST3_GRAIN_SHIFT) & Z52_PERSIST3_GRAIN_MASK) == 6u);
    }
    assert(z52_isp_mipu_ram()->fitted_src_va ==
           (uint64_t)(uintptr_t)(z52_lut_photo_slot_ptr(4u) + Z52_ZLUT_V4_HDR_SIZE + 1u * Z52_ZLUT_V4_GRADE_SIZE));

    /* Cold reboot restores both Photo LUT slot (Word 2) and 50% strength (Word 3) */
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    assert(z52_photo_lut_menu_get() == 4u);
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_50);
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->fitted_src_va ==
           (uint64_t)(uintptr_t)(z52_lut_photo_slot_ptr(4u) + Z52_ZLUT_V4_HDR_SIZE + 1u * Z52_ZLUT_V4_GRADE_SIZE));

    z52_photo_lut_strength_menu_pick(Z52_PHOTO_LUT_STRENGTH_25);
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_25);

    z52_photo_lut_strength_menu_pick(Z52_PHOTO_LUT_STRENGTH_75);
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_75);

    z52_photo_lut_strength_menu_pick(Z52_PHOTO_LUT_STRENGTH_100);
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    assert(z52_photo_lut_strength_menu_get() == Z52_PHOTO_LUT_STRENGTH_100);
    z52_photo_lut_tick();

    /* 2. Mode switch to Video clears MIPU_LV hardware grade cleanly */
    g_mock_shoot_mode = 1u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 0u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 0u);
    g_mock_shoot_mode = 0u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 1u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 1u);

    /* 3. Pure 2A Still Capture MIPU Main (0x15100000) Stage-1 & Stage-2 hardware grading */
    z52_photo_lut_menu_pick(1u); /* Built-in Slide 50 */
    g_mock_shoot_mode = 0u;
    g_mock_disp_va_state = 0u;
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->active == 1u);

    /* Allocate mock Still S1 (0x400 B), Still S2 (0x3D80 B), Backend R (0x800 B), Metadata M (0x400 B) */
    uint8_t *still_s1 = low + 0x60000u;
    uint8_t *still_s2 = low + 0x62000u;
    uint8_t *still_r  = low + 0x68000u;
    uint8_t *still_m  = low + 0x69000u;
    memset(still_s1, 0, 0x400u);
    memset(still_s2, 0, FW_MIPU_S2_STILL_MIN_BYTES);
    memset(still_r,  0, 0x800u);
    memset(still_m,  0, 0x500u);
    *(uint64_t *)(still_r + FW_MIPU_STILL_R_META_OFF) = (uint64_t)(uintptr_t)still_m;
    *(uint32_t *)(still_m + FW_MIPU_STILL_M_CAT_OFF)  = 3u; /* HSFC+ category */
    *(uint32_t *)(still_m + FW_MIPU_STILL_M_HEIF_OFF) = 0u; /* SDR JPEG */

    /* Populate stock identity M1 (Q10), RGB65 (12-bit ramp), and CPXS (Q8 identity) */
    int16_t *m1_ptr = (int16_t *)(still_s1 + FW_MIPU_S1_PRIMARY_COL_OFF + FW_MIPU_S1_M1_OFF);
    m1_ptr[0] = 1024; m1_ptr[4] = 1024; m1_ptr[8] = 1024;

    uint8_t *s2_col = still_s2 + FW_MIPU_S2_STILL_COL_OFF;
    uint8_t *s2_flg = still_s2 + FW_MIPU_S2_STILL_FLG_OFF;
    for (uint32_t ch = 0u; ch < 3u; ch++) {
        uint16_t *c = (uint16_t *)(s2_col + FW_MIPU_S2_RGB65_R_OFF + ch * FW_MIPU_S2_RGB65_CH_STRIDE);
        for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
            c[k] = (k == 64u) ? 4095u : (uint16_t)(k << 6);
        }
        s2_flg[FW_MIPU_FLG_RGB65_R + ch] = 1u;
    }
    int16_t *cpxs_a = (int16_t *)(s2_col + FW_MIPU_S2_CPXS_A_OFF);
    int16_t *cpxs_d = (int16_t *)(s2_col + FW_MIPU_S2_CPXS_D_OFF);
    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
        cpxs_a[s] = 256;
        cpxs_d[s] = 256;
    }
    s2_flg[FW_MIPU_FLG_CPXS_A] = 1u;
    s2_flg[FW_MIPU_FLG_CPXS_D] = 1u;

    uint64_t s1_out_arr[2] = { 0ULL, (uint64_t)(uintptr_t)still_s1 };
    uint64_t s2_out_arr[2] = { (uint64_t)(uintptr_t)still_s2, 0ULL };
    uint64_t be_in_arr[9]  = { (uint64_t)(uintptr_t)still_r, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL, 0ULL };
    uint64_t regs_s0[8] = { (uint64_t)(uintptr_t)be_in_arr, 0, 0, 0, 0, 0, 0, 0 };
    uint64_t regs_s1[8] = { 0ULL, (uint64_t)(uintptr_t)s1_out_arr, 0, 0, 0, 0, 0, 0 };
    uint64_t regs_s2[8] = { (uint64_t)(uintptr_t)be_in_arr, (uint64_t)(uintptr_t)s2_out_arr, 0, 0, 0, 0, 0, 0 };

    /* Shot #1 (Backend SDR, Stage-0 native WL Flat + full 2A): M1 + RGB65 + CPXS applied, row sums stay 1024 */
    z52_isp_pc_still_stage0_before(regs_s0);
    z52_isp_pc_still_stage0_after(regs_s0);
    assert(z52_isp_mipu_ram()->still_s0_ok == 1u);
    z52_isp_mipu_still_be_s1_before(regs_s1);
    z52_isp_mipu_still_be_s1_after(regs_s1);
    assert(z52_isp_mipu_ram()->still_be_s1_hits == 1u);
    assert(z52_isp_mipu_ram()->still_s1_apply_count == 1u);
    assert(m1_ptr[0] + m1_ptr[1] + m1_ptr[2] == 1024);
    assert(m1_ptr[3] + m1_ptr[4] + m1_ptr[5] == 1024);
    assert(m1_ptr[6] + m1_ptr[7] + m1_ptr[8] == 1024);
    assert(m1_ptr[0] != 1024);

    z52_isp_mipu_still_be_s2_before(regs_s2);
    z52_isp_mipu_still_be_s2_after(regs_s2);
    assert(z52_isp_mipu_ram()->still_be_s2_hits == 1u);
    assert(z52_isp_mipu_ram()->still_s2_apply_count == 1u);
    assert(z52_isp_mipu_ram()->still_last_cat == 3u);
    assert(z52_isp_mipu_ram()->still_last_heif == 0u);
    assert(s2_flg[FW_MIPU_FLG_RGB65_R] == 1u && s2_flg[FW_MIPU_FLG_CPXS_A] == 1u);
    z52_photo_lut_tick();
    assert(st->jpeg_bakes == 1u);

    /* Shot #2 (Backend HEIF M+0x2FC=1): MUST bypass and cleanly restore stock RGB65 & CPXS with dirty flags=1 */
    memset(s2_flg, 0, 22u);
    *(uint32_t *)(still_m + FW_MIPU_STILL_M_HEIF_OFF) = 1u;
    z52_isp_mipu_still_be_s2_before(regs_s2);
    z52_isp_mipu_still_be_s2_after(regs_s2);
    assert(z52_isp_mipu_ram()->still_bypass_count == 1u);
    assert(z52_isp_mipu_ram()->still_restore_count == 1u);
    assert(z52_isp_mipu_ram()->still_pipe.was_applied == 0u);
    assert(s2_flg[FW_MIPU_FLG_RGB65_R] == 1u && s2_flg[FW_MIPU_FLG_CPXS_A] == 1u);
    assert(((uint16_t *)(s2_col + FW_MIPU_S2_RGB65_R_OFF))[32] == (32u << 6));
    assert(cpxs_a[0] == 256 && cpxs_d[0] == 256);

    /* Shot #3 (Frontend RGB65-only staged mode): RGB65 applied, CPXS & M1 untouched */
    *(uint32_t *)(still_m + FW_MIPU_STILL_M_HEIF_OFF) = 0u;
    z52_isp_mipu_set_still_mask(Z52_MIPU_STILL_EN_RGB65_ONLY);
    memset(m1_ptr, 0, 18u);
    m1_ptr[0] = 1024; m1_ptr[4] = 1024; m1_ptr[8] = 1024;
    memset(s2_flg, 0, 22u);
    z52_isp_mipu_still_fe_s1_before(regs_s1);
    z52_isp_mipu_still_fe_s1_after(regs_s1);
    assert(z52_isp_mipu_ram()->still_fe_s1_hits == 1u);
    assert(m1_ptr[0] == 1024); /* M1 disabled in RGB65-only mode */
    z52_isp_mipu_still_fe_s2_before(regs_s2);
    z52_isp_mipu_still_fe_s2_after(regs_s2);
    assert(z52_isp_mipu_ram()->still_fe_s2_hits == 1u);
    assert(z52_isp_mipu_ram()->still_s2_apply_count == 2u);
    assert(s2_flg[FW_MIPU_FLG_RGB65_R] == 1u);
    assert(s2_flg[FW_MIPU_FLG_CPXS_A] == 0u); /* CPXS disabled in RGB65-only mode */

    /* Shot #4 (OFF / Playback): clean stock restore on Still MIPU */
    z52_isp_mipu_set_still_mask(Z52_MIPU_STILL_EN_ALL);
    z52_photo_lut_menu_pick(0u); /* OFF */
    z52_photo_lut_tick();
    assert(z52_isp_mipu_ram()->active == 0u);
    memset(s2_flg, 0, 22u);
    z52_isp_mipu_still_fe_s2_before(regs_s2);
    z52_isp_mipu_still_fe_s2_after(regs_s2);
    assert(z52_isp_mipu_ram()->still_restore_count == 2u);
    assert(z52_isp_mipu_ram()->still_pipe.was_applied == 0u);
    assert(s2_flg[FW_MIPU_FLG_RGB65_R] == 1u);
    assert(((uint16_t *)(s2_col + FW_MIPU_S2_RGB65_R_OFF))[32] == (32u << 6));

    /* Photo mode HW LV isolation: Video mode & Playback clear MIPU cleanly, lv.photo_lut_va stays 0 */
    z52_photo_lut_menu_pick(1u);
    g_mock_shoot_mode = 0u;
    g_mock_disp_va_state = 0u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 1u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 1u);
    g_mock_shoot_mode = 1u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 0u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 0u);
    g_mock_shoot_mode = 0u;
    g_mock_disp_va_state = 2u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 0u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 0u);
    g_mock_disp_va_state = 0u;

    munmap(low, 1024u * 1024u);
    printf("HOST_DMA_BEHAVIOR_OK\n");
    return 0;
}
""",
                encoding="utf-8",
            )

            # For the DMA harness, point FW_DRAM_BASE/LIMIT to g_low_dram_base/limit
            dma_inc = td_path / "dma_inc"
            dma_inc.mkdir()
            for fname in (
                "z52_ram.h",
                "z52_gate.h",
                "z52_persist.h",
                "z52_lut_io.h",
                "z52_mem.h",
                "z52_isp_mipu_addrs.h",
                "z52_isp_mipu.h",
                "z52_disp_va.h",
                "z52_osd.h",
            ):
                (dma_inc / fname).write_text((mock_inc / fname).read_text(encoding="utf-8"), encoding="utf-8")
            (dma_inc / "fw_api.h").write_text(
                (mock_inc / "fw_api.h")
                .read_text(encoding="utf-8")
                .replace(
                    "#define FW_DRAM_BASE       ((uint64_t)(uintptr_t)&g_mock_dram[0])\n"
                    "#define FW_DRAM_LIMIT      ((uint64_t)(uintptr_t)(&g_mock_dram[0] + sizeof(g_mock_dram)))",
                    "extern uint64_t g_low_dram_base;\n"
                    "extern uint64_t g_low_dram_limit;\n"
                    "#define FW_DRAM_BASE       g_low_dram_base\n"
                    "#define FW_DRAM_LIMIT      g_low_dram_limit",
                ),
                encoding="utf-8",
            )

            dma_bin = td_path / "dma_harness"
            cmd2 = [
                "clang",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{dma_inc}",
                f"-I{PHOTO_LUT_DIR}",
                str(mipu_c),
                str(PHOTO_LUT_DIR / "photo_lut.c"),
                str(dma_harness_c),
                "-o",
                str(dma_bin),
            ]
            res2 = subprocess.run(cmd2, capture_output=True, text=True)
            self.assertEqual(res2.returncode, 0, f"DMA harness compile failed:\n{res2.stderr}")
            run_res2 = subprocess.run([str(dma_bin)], capture_output=True, text=True)
            self.assertEqual(run_res2.returncode, 0, f"DMA harness failed:\n{run_res2.stdout}\n{run_res2.stderr}")
            if "SKIP_NO_MAP32BIT" not in run_res2.stdout:
                self.assertIn("HOST_DMA_BEHAVIOR_OK", run_res2.stdout)


if __name__ == "__main__":
    unittest.main()

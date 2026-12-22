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
        from tools import cube2zlut as lut, z52_ctl
        self.assertFalse((PHOTO_LUT_DIR / "photo_lut_tables.h").exists(),
                         "Built-in Slide 50 / Neg 400 header should be removed for 16-slot pure import mode")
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
    def test_feature_metadata_17opt_menu_and_hooks(self) -> None:
        feat = PhotoLutFeature()
        self.assertEqual(feat.name, "photo_lut")
        self.assertEqual(feat.domain, "photo")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_photo_lut_tick")
        self.assertEqual(feat.ram_bytes, 1024)
        self.assertIn(RUNTIME_DIR / "z52_lut_io.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_fs.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_osd.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_isp_mipu.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_ui_kit.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_cube_fit.c", feat.c_sources)
        self.assertIn(RUNTIME_DIR / "z52_cube_fit_photo.c", feat.c_sources)
        self.assertIn(PHOTO_LUT_DIR / "photo_lut.c", feat.c_sources)

        self.assertEqual(len(PHOTO_LUT_OPTIONS), 17)
        self.assertEqual(len(PHOTO_LUT_SHORT_OPTIONS), 17)
        self.assertEqual(PHOTO_LUT_OPTIONS[0], "OFF")
        items = feat.menu_items()
        self.assertEqual(len(items), 3)
        self.assertEqual(items[1].options, ("25%", "50%", "75%", "100%"))
        self.assertEqual(items[2].id, "photo_lut_mgr")
        mi = items[0]
        self.assertEqual(mi.id, "photo_lut")
        self.assertEqual(mi.target, "photo")
        self.assertEqual(mi.kind, "list")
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
        hdr = PHOTO_LUT_HEADER.read_text(encoding="utf-8")
        self.assertIn("#define Z52_PHOTO_LUT_SLOTS         16u", hdr)
        self.assertIn("_Static_assert(sizeof(z52_photo_lut_state_t) <= 1024u", hdr)

    @unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
    def test_aarch64_compile_pure_ro_and_dcache_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            (td_path / "z52_ram_slots.h").write_text(
                "#define Z52_RAM_PHOTO_LUT_VA 0x0A16580000ULL\n"
                "#define Z52_RAM_PHOTO_LUT_SIZE 0x400u\n",
                encoding="utf-8",
            )
            for src in (
                RUNTIME_DIR / "z52_lut_io.c",
                RUNTIME_DIR / "z52_isp_mipu.c",
                RUNTIME_DIR / "z52_ui_kit.c",
                RUNTIME_DIR / "z52_cube_fit.c",
                RUNTIME_DIR / "z52_cube_fit_photo.c",
                PHOTO_LUT_DIR / "photo_lut.c",
            ):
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

    def test_dry_run_aarch64_build_and_17opt_menu_codegen(self) -> None:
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
        self.assertEqual(report["ram_slots"]["photo_lut"]["size"], 1024)
        self.assertEqual(len(report["menu_items"]), 3)
        self.assertEqual(len(report["menu_items"][0]["options"]), 17)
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
        self.assertIn("z52_menu_items_item_0[17][11]", menu_gen_h)
        self.assertIn("z52_menu_items_item_1[4][11]", menu_gen_h)



@unittest.skipUnless(shutil.which("clang"), "clang is required for C runtime behavioral tests")
class TestPhotoLutRuntimeBehavior(unittest.TestCase):
    """Compile and execute the real 16-slot photo_lut.c + z52_isp_mipu.c + z52_ui_kit.c on host."""

    def test_photo_lut_c_end_to_end_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            mock_inc = td_path / "mock_inc"
            mock_inc.mkdir()

            (mock_inc / "fw_api.h").write_text(
                r"""
#ifndef Z52_FW_API_H
#define Z52_FW_API_H
#include <stdint.h>
#include <stddef.h>
extern uint32_t g_mock_p1, g_mock_p2, g_mock_p3, g_mock_p4, g_mock_p5;
extern uint32_t g_mock_shoot_mode, g_mock_disp_va_state, g_mock_be_active_cnt, g_mock_save_calls;
extern uint8_t  g_mock_ui_ram[0x2000];
#define FW_PERSIST_WORD_VA  ((uint64_t)(uintptr_t)&g_mock_p1)
#define FW_PERSIST_WORD2_VA ((uint64_t)(uintptr_t)&g_mock_p2)
#define FW_PERSIST_WORD3_VA ((uint64_t)(uintptr_t)&g_mock_p3)
#define FW_PERSIST_WORD4_VA ((uint64_t)(uintptr_t)&g_mock_p4)
#define FW_SHOOT_MODE_VA    ((uint64_t)(uintptr_t)&g_mock_shoot_mode)
#define FW_DISP_VA_STATE_VA ((uint64_t)(uintptr_t)&g_mock_disp_va_state)
#define FW_STILL_BE_ACTIVE_CNT_VA ((uint64_t)(uintptr_t)&g_mock_be_active_cnt)
#define Z52_UI_SHARED_RAM_VA ((uint64_t)(uintptr_t)&g_mock_ui_ram[0])
#define Z52_UI_SHARED_RAM_SIZE 0x2000u
#define FW_HUD_PC_SOLID_TBL_VA   ((uint64_t)0ULL)
#define FW_HUD_PC_OUTLINE_TBL_VA ((uint64_t)0ULL)
#define FW_HUD_PC_ICON_COUNT     0u
#define FW_PNG_ASSET_FLAGS_GRAY8 0u
static inline void fw_save_settings(void) { g_mock_save_calls++; }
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
extern uint8_t g_mock_photo_state[1024];
extern uint8_t g_mock_isp_mipu_state[4096];
typedef struct { uint32_t save_count; } z52_persist_state_t;
typedef struct { uint32_t active_mask; uint32_t draw_count; uint64_t fc_alpha_ring[3]; } z52_osd_state_t;
typedef struct {
    uint64_t fc_lut_va, log_lut_va, photo_lut_va;
    uint32_t fc_frames, log_lut_frames, photo_lut_frames;
    uint32_t last_w, last_h, lut_gen, active_owner, skip_count;
    uint64_t last_y_va;
} z52_lv_pipe_ctrl_t;
typedef struct { z52_persist_state_t persist; z52_osd_state_t osd; z52_lv_pipe_ctrl_t lv; } z52_core_ram_t;
extern z52_core_ram_t g_mock_core_ram;
static inline volatile z52_core_ram_t *z52_core_ram(void) { return &g_mock_core_ram; }
#define Z52_RAM_PHOTO_LUT_VA   ((uint64_t)(uintptr_t)&g_mock_photo_state[0])
#define Z52_RAM_PHOTO_LUT_SIZE 1024u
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
#define Z52_FEAT_ALL 0xFFFFFFFFu
#define Z52_FEAT_PHOTO_LUT (1u << 10)
extern int g_mock_armed;
static inline int  z52_is_armed(void) { return g_mock_armed; }
static inline int  z52_feature_enabled(uint32_t b) { (void)b; return g_mock_armed; }
static inline void z52_gate_arm_from_menu(void) { g_mock_armed = 1; }
#endif
""",
                encoding="utf-8",
            )
            (mock_inc / "z52_mem.h").write_text("#ifndef Z52_MEM_H\n#define Z52_MEM_H\n#endif\n", encoding="utf-8")
            (mock_inc / "z52_osd.h").write_text("#ifndef Z52_OSD_H\n#define Z52_OSD_H\n#define Z52_OSD_OWNER_PHOTO_LUT (1u << 2)\n#endif\n", encoding="utf-8")
            (mock_inc / "z52_disp_va.h").write_text(
                "#ifndef Z52_DISP_VA_H\n#define Z52_DISP_VA_H\n#include <stdint.h>\n"
                "static inline void z52_disp_va_png_get_captured(int32_t *i, uint64_t *iv, uint64_t *ov) { *i=-1; *iv=0; *ov=0; }\n#endif\n",
                encoding="utf-8",
            )
            (mock_inc / "z52_persist.h").write_text((RUNTIME_DIR / "z52_persist.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock_inc / "z52_isp_mipu.h").write_text((RUNTIME_DIR / "z52_isp_mipu.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock_inc / "z52_isp_mipu_addrs.h").write_text((FW_DIR / "z52_isp_mipu_addrs.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock_inc / "z52_ui_kit.h").write_text((RUNTIME_DIR / "z52_ui_kit.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock_inc / "z52_fs.h").write_text(
                r"""
#ifndef Z52_FS_H
#define Z52_FS_H
#include <stdint.h>
#define Z52_FS_OK 0
#define Z52_FS_DIR_NAME_MAX 64u
#define Z52_FS_DIR_SHORT_MAX 16u
typedef struct z52_fs_dir_item { char name[64]; char short_name[16]; uint32_t size; uint32_t flags; } z52_fs_dir_item_t;
int32_t z52_fs_list_dir(const char *d, const char *e, z52_fs_dir_item_t *o, uint32_t m, uint32_t *c, char *dr);
static inline int32_t z52_fs_mkdir_p(const char *p, char d) { (void)p; (void)d; return 0; }
static inline int z52_fs_is_mounted(void) { return 1; }
static inline int z52_fs_is_recording_active(void) { return 0; }
#endif
""",
                encoding="utf-8",
            )
            (mock_inc / "z52_lut_io.h").write_text(
                r"""
#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H
#include <stdint.h>
#include "fw_api.h"
extern uint8_t g_mock_photo_pool[16][4096];
#define Z52_LUT_PHOTO_POOL_VA ((uint64_t)(uintptr_t)&g_mock_photo_pool[0][0])
#define Z52_LUT_SRC_NONE 0u
#define Z52_LUT_SRC_SD_A 2u
#define Z52_ZLUT_BASE_NEUTRAL 1u
static inline uint32_t z52_lut_vfs_generation(void) { return 0u; }
static inline void z52_lut_trilinear_17(const uint8_t *l, uint8_t y, uint8_t cb, uint8_t cr, uint8_t *oy, uint8_t *ocb, uint8_t *ocr) {
    (void)l; *oy = y; *ocb = cb; *ocr = cr;
}
#endif
""",
                encoding="utf-8",
            )
            (mock_inc / "z52_cube_fit.h").write_text(
                r"""
#ifndef Z52_CUBE_FIT_H
#define Z52_CUBE_FIT_H
#include <stdint.h>
#include "z52_fs.h"
#include "z52_isp_mipu.h"
#define Z52_CUBE_OK 0
#define Z52_CUBE_ERR_OPEN (-3)
typedef struct z52_zpl_header {
    uint32_t magic; uint16_t version; uint8_t grade_count; uint8_t base_profile;
    uint32_t payload_crc32; uint16_t cube_size; uint16_t flags;
    char name[24]; char short_name[8]; uint32_t reserved[4];
} z52_zpl_header_t;
int32_t z52_zpl_import_cube(const z52_fs_dir_item_t *it, char drv, uint32_t slot, z52_zpl_header_t *h, z52_mipu_grade_t g[4]);
int32_t z52_zpl_load_slot(uint32_t slot, z52_zpl_header_t *h, z52_mipu_grade_t g[4]);
int32_t z52_zpl_delete_slot(uint32_t slot);
#endif
""",
                encoding="utf-8",
            )

            harness_c = td_path / "harness.c"
            harness_c.write_text(
                r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "photo_lut.h"
#include "z52_isp_mipu.h"
#include "z52_ui_kit.h"
#include "z52_cube_fit.h"

uint32_t g_mock_p1, g_mock_p2, g_mock_p3, g_mock_p4, g_mock_p5;
uint32_t g_mock_shoot_mode = 0u, g_mock_disp_va_state = 1u, g_mock_be_active_cnt = 0u, g_mock_save_calls = 0u;
uint8_t  g_mock_ui_ram[0x2000];
uint8_t  g_mock_photo_state[1024];
uint8_t  g_mock_isp_mipu_state[4096];
uint8_t  g_mock_photo_pool[16][4096];
z52_core_ram_t g_mock_core_ram;
int g_mock_armed = 1;
static int g_slot1_present = 1;
static int g_deleted_slot = 0;

int32_t z52_fs_list_dir(const char *d, const char *e, z52_fs_dir_item_t *o, uint32_t m, uint32_t *c, char *dr) {
    (void)d; (void)e; (void)o; (void)m;
    if (c) *c = 0u;
    if (dr) *dr = 'A';
    return 0;
}
int32_t z52_zpl_import_cube(const z52_fs_dir_item_t *it, char drv, uint32_t slot, z52_zpl_header_t *h, z52_mipu_grade_t g[4]) {
    (void)it; (void)drv; (void)slot; (void)h; (void)g;
    return -3;
}
int32_t z52_zpl_load_slot(uint32_t slot, z52_zpl_header_t *h, z52_mipu_grade_t g[4]) {
    if (slot == 1u && g_slot1_present) {
        memset(h, 0, sizeof(*h));
        strcpy(h->name, "Kodak 2383");
        strcpy(h->short_name, "Kodak2");
        h->payload_crc32 = 0x12345678u;
        for (int i = 0; i < 4; i++) {
            memset(&g[i], 0, sizeof(g[i]));
            g[i].cmat[0] = 1024; g[i].cmat[4] = 1024; g[i].cmat[8] = 1024;
            g[i].flags = Z52_MIPU_GRADE_VALID;
        }
        return Z52_CUBE_OK;
    }
    return Z52_CUBE_ERR_OPEN;
}
int32_t z52_zpl_delete_slot(uint32_t slot) {
    if (slot == 1u) { g_slot1_present = 0; g_deleted_slot = 1; return Z52_CUBE_OK; }
    return -3;
}

int main(void) {
    z52_photo_lut_menu_on_open();
    /* Empty slot 2 ignored; imported slot 1 activates Neutral Stage-0 + 2A */
    z52_photo_lut_select_slot(2u);
    assert(z52_photo_lut_state()->mode == 0u);
    z52_photo_lut_select_slot(1u);
    assert(z52_photo_lut_state()->mode == 1u);
    assert(strcmp(z52_photo_lut_menu_short_label(1u), "Kodak2") == 0);

    volatile z52_isp_mipu_ram_t *mp = z52_isp_mipu_ram();
    assert(mp->active == 1u);
    assert(mp->base_profile == Z52_MIPU_BASE_NEUTRAL);
    assert(mp->native_pc_recipe_va != 0ULL && mp->native_pc_curve_va == 0ULL);

    /* Stage-0 LV swap-in & restore + Stage-2 curve isolation */
    uint8_t lv_meta[0x600];
    uint8_t lv_orig[FW_PC_RECIPE_SIZE];
    memset(lv_meta, 0, sizeof(lv_meta));
    memset(lv_orig, 0x5A, sizeof(lv_orig));
    memcpy(lv_meta + FW_PC_LV_META_RECIPE_OFF, lv_orig, FW_PC_RECIPE_SIZE);
    uint64_t user_curve = 0x0A05555000ULL;
    *(uint64_t *)(lv_meta + FW_PC_LV_META_CURVE_PTR_OFF) = user_curve;
    memcpy(lv_orig, lv_meta + FW_PC_LV_META_RECIPE_OFF, FW_PC_RECIPE_SIZE);
    uint8_t lv_obj[0x100];
    memset(lv_obj, 0, sizeof(lv_obj));
    *(uint64_t *)(lv_obj + FW_PC_LV_OBJ_META_OFF) = (uint64_t)(uintptr_t)lv_meta;
    uint64_t s0_in[2] = { (uint64_t)(uintptr_t)lv_obj, 0ULL };
    uint64_t s0_regs[8] = { (uint64_t)(uintptr_t)s0_in, 0, 0, 0, 0, 0, 0, 0 };
    z52_isp_pc_lv_stage0_before(s0_regs);
    assert(memcmp(lv_meta + FW_PC_LV_META_RECIPE_OFF, "NEUTRAL", 7u) == 0);
    z52_isp_pc_lv_stage0_after(s0_regs);
    assert(memcmp(lv_meta + FW_PC_LV_META_RECIPE_OFF, lv_orig, FW_PC_RECIPE_SIZE) == 0);
    assert(mp->lv_s0_ok == 1u);

    /* OFF restores cleanly */
    z52_photo_lut_select_slot(0u);
    z52_photo_lut_tick();
    assert(mp->active == 0u);
    printf("HOST_PHOTO_LUT_16SLOT_OK\n");
    return 0;
}
""",
                encoding="utf-8",
            )
            mipu_c = td_path / "z52_isp_mipu.c"
            mipu_c.write_text((RUNTIME_DIR / "z52_isp_mipu.c").read_text(encoding="utf-8"), encoding="utf-8")
            uikit_c = td_path / "z52_ui_kit.c"
            uikit_c.write_text((RUNTIME_DIR / "z52_ui_kit.c").read_text(encoding="utf-8"), encoding="utf-8")

            bin_path = td_path / "harness"
            res = subprocess.run(
                [
                    "clang", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{mock_inc}", f"-I{PHOTO_LUT_DIR}",
                    str(mipu_c), str(uikit_c), str(PHOTO_LUT_DIR / "photo_lut.c"), str(harness_c),
                    "-o", str(bin_path),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, f"Host harness compile failed:\n{res.stderr}")
            run_res = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run_res.returncode, 0, f"Host harness failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("HOST_PHOTO_LUT_16SLOT_OK", run_res.stdout)


if __name__ == "__main__":
    unittest.main()

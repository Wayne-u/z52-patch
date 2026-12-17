"""Host unit, AArch64 compile, and C runtime behavioral tests for tools/cube2zlut.py and features/photo/photo_lut."""
from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from features.core.gate.feature import GateFeature
from features.photo.photo_lut.feature import (
    JPEG_KICK_CALL_PRIMARY_VA,
    JPEG_KICK_CALL_SECONDARY_VA,
    JPEG_KICK_CALLEE_VA,
    MIPU_LV_S1_DUAL_CALL_VA,
    MIPU_LV_S1_DUAL_CALLEE_VA,
    MIPU_LV_S1_SINGLE_CALL_VA,
    MIPU_LV_S1_SINGLE_CALLEE_VA,
    MIPU_LV_S2_DUAL_CALL_VA,
    MIPU_LV_S2_DUAL_CALLEE_VA,
    MIPU_LV_S2_SINGLE_CALL_VA,
    MIPU_LV_S2_SINGLE_CALLEE_VA,
    PHOTO_LUT_OPTIONS,
    PHOTO_LUT_SHORT_OPTIONS,
    PhotoLutFeature,
)
from tools.cube2zlut import (
    BUILTIN_PRESETS,
    GRID_SIZE,
    TABLE_BYTES,
    ZLUT_FILE_SIZE_V1,
    ZLUT_FILE_SIZE_V2,
    ZLUT_FLAG_PHOTO,
    ZLUT_HDR_SIZE_V2,
    ZLUT_MAGIC,
    bake_rgb_fn_to_ycbcr17,
    cube_to_ycbcr17,
    eval_ycbcr17_fixed,
    generate_test_pack,
    main as cube2zlut_main,
    pack_zlut,
    pack_zlut_v2,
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

    def test_pack_zlut_v1_v2_crc_and_cli(self) -> None:
        cube_text = _make_identity_cube_text(17, "CLI Test")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cube_path = td_path / "id.cube"
            zlut_v1_path = td_path / "id_v1.zlut"
            zlut_v2_path = td_path / "id_v2.zlut"
            hdr_path = td_path / "id.h"
            cube_path.write_text(cube_text, encoding="utf-8")

            # Legacy v1 (--v1)
            rc_v1 = cube2zlut_main([str(cube_path), "--v1", "-o", str(zlut_v1_path)])
            self.assertEqual(rc_v1, 0)
            raw_v1 = zlut_v1_path.read_bytes()
            self.assertEqual(len(raw_v1), ZLUT_FILE_SIZE_V1)
            magic, ver, grid, cs, _res, crc = struct.unpack_from("<4sHHHHI", raw_v1, 0)
            self.assertEqual(magic, ZLUT_MAGIC)
            self.assertEqual(ver, 1)
            self.assertEqual(grid, GRID_SIZE)
            self.assertEqual(cs, 1)
            self.assertEqual(crc, zlib.crc32(raw_v1[16:]) & 0xFFFFFFFF)
            parsed_v1 = unpack_zlut(raw_v1)
            self.assertEqual(parsed_v1.version, 1)
            self.assertEqual(parsed_v1.crc32, crc)

            # Default v2 (64 B header + embedded name/short_name + CRC32)
            rc_v2 = cube2zlut_main([
                str(cube_path),
                "-o", str(zlut_v2_path),
                "--title", "Portra Gold",
                "--short-name", "Portra",
                "--kind", "photo",
            ])
            self.assertEqual(rc_v2, 0)
            raw_v2 = zlut_v2_path.read_bytes()
            self.assertEqual(len(raw_v2), ZLUT_FILE_SIZE_V2)
            parsed_v2 = unpack_zlut(raw_v2)
            self.assertEqual(parsed_v2.version, 2)
            self.assertEqual(parsed_v2.hdr_size, ZLUT_HDR_SIZE_V2)
            self.assertEqual(parsed_v2.name, "Portra Gold")
            self.assertEqual(parsed_v2.short_name, "Portra")
            self.assertEqual(parsed_v2.flags, ZLUT_FLAG_PHOTO)
            self.assertEqual(parsed_v2.crc32, zlib.crc32(raw_v2[64:]) & 0xFFFFFFFF)

            # Corrupt CRC must be rejected
            bad = bytearray(raw_v2)
            bad[-1] ^= 0x55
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
                zf = unpack_zlut(Path(str(it["path"])).read_bytes())
                self.assertEqual(zf.version, 2)
                self.assertTrue(bool(zf.flags & ZLUT_FLAG_PHOTO))
                self.assertEqual(zf.name, it["name"])
                self.assertEqual(zf.short_name, it["short_name"])
                crcs.add(zf.crc32)
            self.assertEqual(len(crcs), 8)

    def test_builtin_presets_distinct(self) -> None:
        self.assertEqual(len(BUILTIN_PRESETS), 3)
        tables = [bake_rgb_fn_to_ycbcr17(fn) for _, fn in BUILTIN_PRESETS]
        self.assertEqual(len(set(tables)), 3)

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
        self.assertEqual(PHOTO_LUT_OPTIONS[4], "4: (Empty)")
        self.assertEqual(PHOTO_LUT_OPTIONS[8], "8: (Empty)")

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        mi = items[0]
        self.assertEqual(mi.id, "photo_lut")
        self.assertEqual(mi.target, "photo")
        self.assertEqual(mi.options, PHOTO_LUT_OPTIONS)
        self.assertEqual(mi.short_options, PHOTO_LUT_SHORT_OPTIONS)
        self.assertEqual(mi.get_fn, "z52_photo_lut_menu_get")
        self.assertEqual(mi.pick_fn, "z52_photo_lut_menu_pick")
        self.assertEqual(mi.on_open_fn, "z52_photo_lut_menu_on_open")
        self.assertEqual(mi.get_option_label_fn, "z52_photo_lut_menu_option_label")
        self.assertEqual(mi.get_short_label_fn, "z52_photo_lut_menu_short_label")

        hooks = feat.hooks()
        self.assertEqual(len(hooks), 10)
        mipu_hooks = hooks[:8]
        jpeg_hooks = hooks[8:]
        self.assertEqual(
            [(h.target_va, h.orig_callee, h.stage) for h in mipu_hooks],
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
        self.assertEqual([h.target_va for h in jpeg_hooks], [JPEG_KICK_CALL_PRIMARY_VA, JPEG_KICK_CALL_SECONDARY_VA])
        for h in jpeg_hooks:
            self.assertEqual(h.orig_callee, JPEG_KICK_CALLEE_VA)
            self.assertEqual(h.stage, "before")
            self.assertEqual(h.fn, "z52_photo_lut_pre_jpeg")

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

                if src.name == "photo_lut.c":
                    # Verify real AArch64 D-cache maintenance instructions are emitted in .text
                    # (Still JPEG pre-encode uses dc ivac + dc civac + dsb sy; LiveView NV12 uses dc cvac in z52_lv_pipe.c)
                    insns = [
                        struct.unpack_from("<I", text_bytes, off)[0]
                        for off in range(0, len(text_bytes) - 3, 4)
                    ]
                    has_dc_ivac = any((w & 0xFFFFFFE0) == 0xD5087620 for w in insns)
                    has_dc_civac = any((w & 0xFFFFFFE0) == 0xD50B7E20 for w in insns)
                    has_dsb_sy = any(w == 0xD5033F9F for w in insns)
                    self.assertTrue(has_dc_ivac, "photo_lut.o missing AArch64 `dc ivac`")
                    self.assertTrue(has_dc_civac, "photo_lut.o missing AArch64 `dc civac`")
                    self.assertTrue(has_dsb_sy, "photo_lut.o missing AArch64 `dsb sy`")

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
        self.assertEqual(len(report["menu_items"]), 1)
        self.assertEqual(len(report["menu_items"][0]["options"]), 9)
        self.assertEqual(len(report["hook_chains"]), 8)
        self.assertEqual(
            [c["target_va"] for c in report["hook_chains"]],
            [
                0x402BF514,
                0x402D5C28,
                JPEG_KICK_CALL_PRIMARY_VA,
                JPEG_KICK_CALL_SECONDARY_VA,
                MIPU_LV_S1_DUAL_CALL_VA,
                MIPU_LV_S1_SINGLE_CALL_VA,
                MIPU_LV_S2_DUAL_CALL_VA,
                MIPU_LV_S2_SINGLE_CALL_VA,
            ],
        )
        # Verify dynamic callbacks & 9 option rows emitted into z52_menu_gen.h
        self.assertIn("z52_photo_lut_menu_on_open", menu_gen_h)
        self.assertIn("z52_photo_lut_menu_option_label", menu_gen_h)
        self.assertIn("z52_photo_lut_menu_short_label", menu_gen_h)
        self.assertIn("z52_menu_items_item_0[9][11]", menu_gen_h)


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
extern uint32_t g_mock_save_settings_calls;
extern uint32_t g_mock_shoot_mode;
extern uint32_t g_mock_disp_va_state;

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
#define FW_SHOOT_MODE_VA    ((uint64_t)(uintptr_t)&g_mock_shoot_mode)
#define FW_DISP_VA_STATE_VA ((uint64_t)(uintptr_t)&g_mock_disp_va_state)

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
#define Z52_ZLUT_V1_HDR_SIZE   16u
#define Z52_ZLUT_V1_FILE_SIZE  14755u
#define Z52_ZLUT_V2_HDR_SIZE   64u
#define Z52_ZLUT_V2_FILE_SIZE  14803u
#define Z52_ZLUT_NAME_MAX      32u
#define Z52_ZLUT_SHORT_MAX     8u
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
uint32_t       g_mock_save_settings_calls = 0u;
uint32_t       g_mock_shoot_mode = 0u;             /* 0=Photo, 1=Video */
uint32_t       g_mock_disp_va_state = 0u;          /* 0=LiveView */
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

/* Mock VFS slot files (raw .ZLUT v1/v2 blobs per slot 1..8) */
static uint8_t  g_vfs_slot_raw[8][Z52_ZLUT_V2_FILE_SIZE];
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
    if (!raw || !out_table || raw_len < Z52_ZLUT_V1_FILE_SIZE) return Z52_LUT_ERR_BAD_HDR;
    uint32_t magic = rd32(raw), hdr_crc = rd32(raw + 12);
    uint16_t ver = rd16(raw + 4), grid = rd16(raw + 6), cs = rd16(raw + 8), hsz = rd16(raw + 10);
    if (magic != Z52_ZLUT_MAGIC || grid != Z52_ZLUT_GRID_SIZE || cs != Z52_ZLUT_CS_YCBCR) return Z52_LUT_ERR_BAD_HDR;
    z52_lut_meta_t m; memset(&m, 0, sizeof(m)); m.version = ver;
    const uint8_t *pl = NULL;
    if (ver == 1u) {
        if (raw_len != Z52_ZLUT_V1_FILE_SIZE || (hsz != 0u && hsz != 16u)) return Z52_LUT_ERR_BAD_HDR;
        pl = raw + 16u;
        uint32_t c = z52_lut_crc32(pl, Z52_ZLUT_TABLE_BYTES);
        if (hdr_crc != 0u && c != hdr_crc) return Z52_LUT_ERR_BAD_CRC;
        m.crc32 = c;
    } else if (ver == 2u) {
        if (raw_len != Z52_ZLUT_V2_FILE_SIZE || hsz != 64u) return Z52_LUT_ERR_BAD_HDR;
        pl = raw + 64u;
        uint32_t c = z52_lut_crc32(pl, Z52_ZLUT_TABLE_BYTES);
        if (c != hdr_crc) return Z52_LUT_ERR_BAD_CRC;
        m.crc32 = c; m.flags = rd32(raw + 0x38u);
        if (san_ascii(raw + 0x10u, 32u, m.name, 31u) > 0u) m.has_name = 1u;
        san_ascii(raw + 0x30u, 8u, m.short_name, 6u);
    } else return Z52_LUT_ERR_BAD_HDR;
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

/* Helper: build a constant-output .ZLUT v2 or v1 blob */
static void make_const_zlut(uint8_t *dst, uint32_t *out_len, int v2,
                            uint8_t cy, uint8_t ccb, uint8_t ccr,
                            const char *name, const char *short_name) {
    uint32_t hsz = v2 ? 64u : 16u;
    memset(dst, 0, hsz + Z52_ZLUT_TABLE_BYTES);
    uint8_t *pl = dst + hsz;
    for (uint32_t i = 0u; i < Z52_ZLUT_TABLE_BYTES; i += 3u) {
        pl[i] = cy; pl[i + 1u] = ccb; pl[i + 2u] = ccr;
    }
    uint32_t crc = z52_lut_crc32(pl, Z52_ZLUT_TABLE_BYTES);
    wr32(dst + 0, Z52_ZLUT_MAGIC);
    wr16(dst + 4, v2 ? 2u : 1u);
    wr16(dst + 6, 17u);
    wr16(dst + 8, 1u);
    wr16(dst + 10, v2 ? 64u : 0u);
    wr32(dst + 12, crc);
    if (v2) {
        if (name) snprintf((char *)(dst + 0x10), 32u, "%s", name);
        if (short_name) snprintf((char *)(dst + 0x30), 8u, "%s", short_name);
        wr32(dst + 0x38, 1u);
    }
    *out_len = hsz + Z52_ZLUT_TABLE_BYTES;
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

    /* 1. Initial boot with NO SD/VFS files: Slots 1..3 built-in, Slots 4..8 Empty */
    z52_photo_lut_tick();
    assert(st->magic == Z52_PHOTO_LUT_MAGIC);
    assert(st->version == 2u);
    assert(st->scan_done == 1u);
    assert(st->loaded_mask == 0x07u);
    assert(st->imported_mask == 0x00u);
    assert(st->load_errors == 0u);
    assert(strcmp(z52_photo_lut_menu_option_label(0), "OFF") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: Cine Teal") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(2), "2: Kodak Warm") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(3), "3: B&W High") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(4), "4: (Empty)") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(8), "8: (Empty)") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "Teal") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(4), "S4") == 0);
    assert(st->slot_crc[0] != 0u && st->slot_crc[1] != 0u && st->slot_crc[2] != 0u);
    assert(st->slot_crc[3] == 0u);

    /* 2. Stage .ZLUT v2 override on Slot 1 ("SwapRB"), .ZLUT v2 on Slot 4 ("GreenTint"), .ZLUT v1 on Slot 5 */
    make_const_zlut(g_vfs_slot_raw[0], &g_vfs_slot_len[0], 1, 111u, 120u, 130u, "SwapRB", "SwapRB");
    g_vfs_slot_src[0] = Z52_LUT_SRC_QEMU_VFS;
    make_const_zlut(g_vfs_slot_raw[3], &g_vfs_slot_len[3], 1, 200u, 90u, 160u, "GreenTint", "Green");
    g_vfs_slot_src[3] = Z52_LUT_SRC_SD_A;
    make_const_zlut(g_vfs_slot_raw[4], &g_vfs_slot_len[4], 0, 50u, 128u, 128u, NULL, NULL);
    g_vfs_slot_src[4] = Z52_LUT_SRC_SD_B;

    /* Bump VFS generation -> tick auto-rescans! */
    g_mock_vfs_gen = 1u;
    z52_photo_lut_tick();
    assert(st->last_vfs_gen == 1u);
    assert(st->loaded_mask == 0x1Fu);   /* bits 0,1,2,3,4 */
    assert(st->imported_mask == 0x19u); /* bits 0,3,4 */
    assert(st->slot_src[0] == Z52_LUT_SRC_QEMU_VFS);
    assert(st->slot_src[1] == Z52_LUT_SRC_BUILTIN);
    assert(st->slot_src[3] == Z52_LUT_SRC_SD_A);
    assert(st->slot_src[4] == Z52_LUT_SRC_SD_B);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: SwapRB") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "SwapRB") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(2), "2: Kodak Warm") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(4), "4: GreenTint") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(4), "Green") == 0);
    assert(strcmp(z52_photo_lut_menu_option_label(5), "5: Slot 5") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(5), "S5") == 0);

    /* 3. Corrupt Slot 1 CRC -> load_errors increments AND live SwapRB table + label stay intact! */
    uint32_t prev_s1_crc = st->slot_crc[0];
    g_vfs_slot_raw[0][Z52_ZLUT_V2_FILE_SIZE - 1u] ^= 0xFFu;
    st->rescan_req = 1u;
    z52_photo_lut_tick();
    assert(st->rescan_req == 0u);
    assert(st->load_errors == 1u);
    assert(st->slot_crc[0] == prev_s1_crc);
    assert((st->imported_mask & 1u) != 0u);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: SwapRB") == 0);

    /* 4. Remove Slot 1 file -> menu on_open rescans and restores built-in Cine Teal fallback */
    g_vfs_slot_len[0] = 0u;
    z52_photo_lut_menu_on_open();
    assert((st->imported_mask & 1u) == 0u);
    assert((st->loaded_mask & 1u) != 0u);
    assert(st->slot_src[0] == Z52_LUT_SRC_BUILTIN);
    assert(strcmp(z52_photo_lut_menu_option_label(1), "1: Cine Teal") == 0);
    assert(strcmp(z52_photo_lut_menu_short_label(1), "Teal") == 0);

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

    /* Simulate legacy Word 1 migration when Word 2 is factory-empty */
    memset(g_mock_photo_state, 0, sizeof(g_mock_photo_state));
    g_mock_persist_word2 = 0x00000077u; /* factory empty */
    g_mock_persist_word1 = z52_persist_encode_word(0x5Au, (uint16_t)(2u << Z52_PERSIST_LUT_SHIFT));
    g_mock_armed = 0;
    assert(z52_photo_lut_menu_get() == 2u);
    assert(st->persist_loaded == 1u);
    assert(g_mock_armed == 1);

    /* 6. Empty slot 6 pass-through: clears lv.photo_lut_va cleanly (zero crash, zero tint) */
    z52_photo_lut_menu_on_open(); /* rescan so Slot 4=GreenTint, Slot 6=Empty */
    z52_photo_lut_menu_pick(6u);  /* Slot 6 is empty */
    g_mock_core_ram.lv.photo_lut_va = 0x1234ULL;
    st->osd_painted = 1u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 0u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);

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
uint32_t       g_mock_save_settings_calls = 0u;
uint32_t       g_mock_shoot_mode = 0u;
uint32_t       g_mock_disp_va_state = 0u;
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
        /* Slot 4 imported: constant Y=180, Cb=90, Cr=200 */
        uint8_t *dst = z52_lut_photo_slot_ptr(4u);
        for (uint32_t i = 0u; i < Z52_ZLUT_TABLE_BYTES; i += 3u) {
            dst[i] = 180u; dst[i + 1u] = 90u; dst[i + 2u] = 200u;
        }
        if (out_meta) {
            memset(out_meta, 0, sizeof(*out_meta));
            out_meta->version = 2u; out_meta->source = Z52_LUT_SRC_QEMU_VFS;
            out_meta->has_name = 1u; out_meta->crc32 = z52_lut_crc32(dst, Z52_ZLUT_TABLE_BYTES);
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
    uint8_t *jpeg_y     = low + 0x60000u; /* 16B aligned */
    uint8_t *jpeg_uv    = low + 0x70000u; /* 16B aligned */
    uint64_t *jpeg_desc = (uint64_t *)(low + 0x80000u);
    jpeg_desc[0] = 0ULL;
    jpeg_desc[1] = FW_JPEG0_MMIO;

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

    /* 1. First tick publishes active Slot 4 to 0%-CPU EXPEED 7 ISP MIPU_LV (lv.photo_lut_va MUST stay 0!) */
    g_osd_flush_calls = 0u;
    z52_photo_lut_tick();
    assert(st->osd_painted == 1u);
    assert(g_mock_core_ram.lv.photo_lut_va == 0ULL);
    assert(z52_isp_mipu_ram()->active == 1u);
    assert(z52_isp_mipu_ram()->fitted_src_va == (uint64_t)(uintptr_t)z52_lut_photo_slot_ptr(4u));
    assert(g_osd_flush_calls == 0u); /* 0%-CPU HW ISP MIPU_LV never touches Format 6 OSD */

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

    /* 5. Still JPEG pre-encode NV16 bake + PA dedup fix + D-cache inv & clean_inv */
    wr32(g_mock_jpeg0, 0x0000u, 0x31u);
    wr32(g_mock_jpeg0, 0x0410u, 16u);
    wr32(g_mock_jpeg0, 0x0414u, 16u);
    wr32(g_mock_jpeg0, 0x0418u, 16u);
    wr32(g_mock_jpeg0, 0x041Cu, 16u);
    wr32(g_mock_jpeg0, 0x0430u, (uint32_t)((uint64_t)(uintptr_t)jpeg_y >> 4));
    wr32(g_mock_jpeg0, 0x0434u, (uint32_t)((uint64_t)(uintptr_t)jpeg_uv >> 4));
    uint64_t regs[8] = { (uint64_t)(uintptr_t)jpeg_desc, 0, 0, 0, 0, 0, 0, 0 };

    /* Shot #1 Kick #1: MUST bake and invoke dcache inv + clean_inv */
    memset(jpeg_y, 64u, 16u * 16u);
    memset(jpeg_uv, 128u, 16u * 16u);
    g_dcache_inv_calls = 0u;
    g_dcache_clean_inv_calls = 0u;
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == 1u);
    assert(st->jpeg_skips == 0u);
    assert(g_dcache_inv_calls == 2u);
    assert(g_dcache_clean_inv_calls == 2u);
    assert(jpeg_y[0] == 180u && jpeg_uv[0] == 90u && jpeg_uv[1] == 200u);

    /* Shot #1 Kick #2 (same shot preflight/encode on same PA, 0 ticks elapsed): MUST dedup! */
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == 1u);
    assert(st->jpeg_skips == 1u);

    /* Shot #2 reusing EXACT SAME (y_pa, uv_pa) after TTL ticks expire: MUST bake! */
    memset(jpeg_y, 50u, 16u * 16u);
    memset(jpeg_uv, 128u, 16u * 16u);
    for (uint32_t t = 0u; t < Z52_PHOTO_LUT_DEDUP_TICKS; t++) {
        z52_photo_lut_tick();
    }
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == 2u);
    assert(jpeg_y[0] == 180u && jpeg_uv[0] == 90u && jpeg_uv[1] == 200u);

    /* Shot #3 reusing EXACT SAME (y_pa, uv_pa) after mode switch (0 ticks elapsed): MUST bake! */
    z52_photo_lut_menu_pick(1u); /* Built-in Cine Teal */
    memset(jpeg_y, 208u, 16u * 16u);
    memset(jpeg_uv, 128u, 16u * 16u);
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == 3u);
    assert(jpeg_y[0] != 208u || jpeg_uv[0] != 128u || jpeg_uv[1] != 128u);

    /* Shot #4 on empty Slot 7: MUST pass through completely untouched! */
    z52_photo_lut_menu_pick(7u);
    memset(jpeg_y, 77u, 16u * 16u);
    memset(jpeg_uv, 123u, 16u * 16u);
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == 3u);
    assert(jpeg_y[0] == 77u && jpeg_uv[0] == 123u);

    /* Photo mode HW LV isolation: Video mode & Playback clear MIPU_LV cleanly, lv.photo_lut_va stays 0 */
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

    /* JPEG pre-encode isolation: MUST NOT bake in Video mode or Playback, and MUST NOT clobber LV last_w/last_h */
    g_mock_core_ram.osd.active_mask = 0u;
    st->last_w = 1024u;
    st->last_h = 768u;
    uint32_t bakes_iso = st->jpeg_bakes;
    /* Video mode -> skip */
    g_mock_shoot_mode = 1u;
    g_mock_disp_va_state = 0u;
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == bakes_iso);
    /* Playback mode -> skip */
    g_mock_shoot_mode = 0u;
    g_mock_disp_va_state = 2u;
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == bakes_iso);
    /* Photo mode + LiveView -> bake and preserve LV last_w/last_h (1024x768) */
    g_mock_disp_va_state = 0u;
    st->jpeg_dedup_ttl = 0u;
    z52_photo_lut_pre_jpeg(regs);
    assert(st->jpeg_bakes == bakes_iso + 1u);
    assert(st->last_w == 1024u && st->last_h == 768u);
    assert(st->last_jpeg_w == 16u && st->last_jpeg_h == 16u);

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

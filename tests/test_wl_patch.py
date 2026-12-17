"""Unit & AArch64 compile tests for the Z5 II Flash-Once Loader & Z52/WL.PATCH system."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from firmware.z52_c120.symbols import FW_FUNCS, LUT_POOL_VA
from z52patch.linker import _parse_elf
from z52patch.wl_patch import (
    LOADER_ABI_VERSION,
    LOADER_HOOK_SLOTS,
    LOADER_MAX_SLOTS,
    LOADER_MAX_SUBS,
    WL_CODE_MAX,
    WL_DATA_SAFE_LIMIT,
    WL_DATA_VA,
    WL_FILE_MAX,
    WL_HEADER_STRUCT,
    WL_LOAD_VA,
    WL_MAGIC,
    RuntimeDataPatcher,
    SymRef,
    SymbolicSymMap,
    build_wl_patch,
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    pack_wl_patch,
    unpack_wl_patch,
    validate_wl_patch,
    write_loader_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"


class TestWlPatchFormat(unittest.TestCase):
    def test_pack_unpack_and_crc32(self) -> None:
        code = b"\xC0\x03\x5F\xD6" * 8  # 32B of AArch64 RET
        data = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        raw = pack_wl_patch(
            code,
            entry_va=WL_LOAD_VA,
            data_bytes=data,
            bss_size=128,
            loader_id=0x12345678,
            feature_mask=0x0000001F,
            build_tag="2026-12-15",
        )
        self.assertEqual(len(raw), WL_HEADER_STRUCT.size + len(code) + len(data))
        hdr = validate_wl_patch(raw, expected_abi=LOADER_ABI_VERSION, expected_loader_id=0x12345678)
        self.assertEqual(hdr.magic, WL_MAGIC)
        self.assertEqual(hdr.abi_version, LOADER_ABI_VERSION)
        self.assertEqual(hdr.load_va, WL_LOAD_VA)
        self.assertEqual(hdr.entry_va, WL_LOAD_VA)
        self.assertEqual(hdr.data_va, WL_DATA_VA)
        self.assertEqual(hdr.code_size, len(code))
        self.assertEqual(hdr.data_size, len(data))
        self.assertEqual(hdr.bss_size, 128)
        self.assertEqual(hdr.feature_mask, 0x1F)
        self.assertEqual(hdr.build_tag, "2026-12-15")

        _, got_code, got_data = unpack_wl_patch(raw)
        self.assertEqual(got_code, code)
        self.assertEqual(got_data, data)

    def test_data_safe_limit_protects_lut_pool(self) -> None:
        # WL.PATCH .data+.bss lives at 0x0A16580000; 128 KB cap prevents touching LUT pool at 0x0A165A0000
        self.assertEqual(WL_DATA_SAFE_LIMIT, 0x20000)
        self.assertEqual(WL_DATA_VA + WL_DATA_SAFE_LIMIT, LUT_POOL_VA)
        self.assertEqual(WL_FILE_MAX, WL_CODE_MAX)

        # Boundary fit succeeds; exceeding 128 KB raises ValueError
        raw_ok = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, bss_size=WL_DATA_SAFE_LIMIT)
        self.assertGreater(len(raw_ok), WL_HEADER_STRUCT.size)
        with self.assertRaisesRegex(ValueError, "128 KB limit"):
            pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, bss_size=WL_DATA_SAFE_LIMIT + 4)

    def test_crc_corruption_rejected(self) -> None:
        raw = bytearray(pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA))
        raw[-1] ^= 0x01
        with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
            validate_wl_patch(bytes(raw))

    def test_abi_mismatch_rejected(self) -> None:
        raw = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, abi_version=LOADER_ABI_VERSION + 1)
        with self.assertRaisesRegex(ValueError, "ABI version mismatch"):
            validate_wl_patch(raw, expected_abi=LOADER_ABI_VERSION)

    def test_loader_id_mismatch_and_universal(self) -> None:
        raw_bound = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0xAABBCCDD)
        with self.assertRaisesRegex(ValueError, "loader_id mismatch"):
            validate_wl_patch(raw_bound, expected_loader_id=0x11223344)

        raw_univ = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0)
        hdr = validate_wl_patch(raw_univ, expected_loader_id=0x11223344)
        self.assertEqual(hdr.loader_id, 0)

    def test_bad_magic_and_truncation_rejected(self) -> None:
        raw = bytearray(pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA))
        bad_magic = b"NOPE" + bytes(raw[4:])
        with self.assertRaisesRegex(ValueError, "Bad WL.PATCH magic"):
            validate_wl_patch(bad_magic)
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            validate_wl_patch(bytes(raw[:-4]))


class TestLoaderReflashDetection(unittest.TestCase):
    def test_reflash_banners(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest = Path(td) / "loader_manifest.json"
            h1, lid1 = compute_loader_abi_hash(b"loader-binary-v1")
            h2, _lid2 = compute_loader_abi_hash(b"loader-binary-v2")

            # 1. No manifest yet -> must flash once
            needed, banner = check_loader_reflash_needed(manifest, h1)
            self.assertTrue(needed)
            self.assertIn("ACTION REQUIRED", banner)

            # 2. Write manifest; same hash -> ONLY copy WL.PATCH
            write_loader_manifest(manifest, loader_hash=h1, loader_id=lid1)
            needed, banner = check_loader_reflash_needed(
                manifest, h1, required_slots=["jpeg_kick_0", "nraw_rate_0"]
            )
            self.assertFalse(needed)
            self.assertIn("ONLY copy SD/Z52/WL.PATCH", banner)
            self.assertIn("NO firmware reflash needed", banner)

            # 3. Hash changed -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h2)
            self.assertTrue(needed)
            self.assertIn("REFLASH", banner)
            self.assertIn("loader hash changed", banner)

            # 4. ABI version bumped -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h1, current_abi_version=LOADER_ABI_VERSION + 1)
            self.assertTrue(needed)
            self.assertIn("ABI version changed", banner)

            # 5. Missing trampoline slot -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h1, required_slots=["future_slot_99"])
            self.assertTrue(needed)
            self.assertIn("missing trampoline slot", banner)

    def test_canonical_hook_slots(self) -> None:
        self.assertEqual(LOADER_MAX_SLOTS, 64)
        self.assertEqual(LOADER_MAX_SUBS, 3)
        self.assertEqual(len(LOADER_HOOK_SLOTS), 63)
        self.assertEqual([s["id"] for s in LOADER_HOOK_SLOTS], list(range(63)))
        self.assertEqual([s["call_va"] for s in LOADER_HOOK_SLOTS[54:59]], [0x40F4F034, 0x40F4F3A0, 0x40F011C8, 0x40F03854, 0x40F038CC])
        self.assertEqual([s["call_va"] for s in LOADER_HOOK_SLOTS[59:]],
                         [0x40EFEC0C, 0x40EFEC34, 0x40CF0174, 0x40FE6AB8])
        self.assertEqual([s["call_va"] for s in LOADER_HOOK_SLOTS[2:6]], [0x40D20214, 0x40D215E0, 0x40D2444C, 0x40F01118])

    def test_runtime_data_patcher_safety_and_codegen(self) -> None:
        stock_eg = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"
        if not stock_eg.is_file():
            self.skipTest(f"Stock EG missing: {stock_eg}")
        from firmware.z52_c120.symbols import FW_DATA
        from z52patch.image import Image

        img = Image(stock_eg.read_bytes()[:-2])
        rec = RuntimeDataPatcher(img)
        syms = SymbolicSymMap()

        # Valid .data write with expected check
        rec.put_u64(FW_DATA.VIDEO_ENTRY_PTR_VA, syms["z52_menu_video_entry"], "video entry", expected=FW_FUNCS["fw_video_entry"])
        rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "video count", expected=FW_DATA.STOCK_VIDEO_COUNT)
        self.assertEqual(rec.referenced_symbols(), ["z52_menu_video_entry"])
        stmts = "\n".join(rec.emit_c_apply_stmts())
        self.assertIn("z52_menu_video_entry", stmts)
        self.assertIn("dmb ishst", stmts)

        # Reject .text writes (must use LOADER_HOOK_SLOTS)
        with self.assertRaisesRegex(ValueError, "outside writable .data"):
            rec.put_u32(0x40C9C89C, 0, "illegal text write")

        # Reject mismatched expected value
        with self.assertRaisesRegex(ValueError, "expected mismatch"):
            rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "bad expected", expected=999)


@unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
class TestAArch64CompileAndBuild(unittest.TestCase):
    def test_compile_runtime_and_log_lut_clean_and_ro(self) -> None:
        sources = [
            RUNTIME_DIR / "z52_fs.c",
            RUNTIME_DIR / "z52_loader.c",
            RUNTIME_DIR / "z52_lut_io.c",
            RUNTIME_DIR / "z52_persist.c",
            RUNTIME_DIR / "z52_osd.c",
            RUNTIME_DIR / "z52_gate.c",
            RUNTIME_DIR / "z52_disp_va.c",
            RUNTIME_DIR / "z52_isp_mipu.c",
            LOG_LUT_DIR / "z52_log_lut.c",
        ]
        with tempfile.TemporaryDirectory() as td:
            for src in sources:
                obj = Path(td) / (src.stem + ".o")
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
                    "-DZ52_RAM_LOG_LUT_SIZE=512u",
                    f"-I{RUNTIME_DIR}",
                    f"-I{FW_DIR}",
                    f"-I{LOG_LUT_DIR}",
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{src.name} failed to compile:\n{res.stderr}")

                # Confirm zero writable PROGBITS (.data) or NOBITS (.bss) sections
                sections, _strtab, _syms = _parse_elf(obj.read_bytes())
                for s in sections:
                    sh_type, sh_flags, sh_size = s[1], s[2], s[5]
                    if (sh_flags & 2) and sh_size > 0:
                        self.assertEqual(sh_type, 1, f"{src.name} has non-PROGBITS alloc section")
                        self.assertEqual(sh_flags & 1, 0, f"{src.name} has writable section (forbidden in cave)")

    def test_build_wl_patch_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample_c = Path(td) / "sample_patch.c"
            sample_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static volatile uint32_t g_init_data = 0x13572468u;\n"
                "static volatile uint32_t g_tick_hits;\n"
                "static void sample_tick(void) { g_init_data++; g_tick_hits += g_init_data; }\n"
                "static void sample_hook(uint64_t *regs) { if (regs) regs[0] ^= 1ULL; }\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;\n"
                "    if (api->register_tick(sample_tick) != 0) return -2;\n"
                "    if (api->register_hook(Z52_HOOK_JPEG_KICK_0, Z52_HOOK_STAGE_BEFORE, sample_hook) != 0) return -3;\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            out_patch = Path(td) / "SD" / "Z52" / "WL.PATCH"
            patch_bytes, hdr, syms = build_wl_patch(
                [sample_c],
                include_dirs=[RUNTIME_DIR, FW_DIR],
                feature_mask=0x5,
                build_tag="test-v1",
                out_path=out_patch,
            )
            self.assertTrue(out_patch.exists())
            self.assertEqual(out_patch.read_bytes(), patch_bytes)
            self.assertEqual(hdr.magic, WL_MAGIC)
            self.assertEqual(hdr.load_va, WL_LOAD_VA)
            self.assertEqual(hdr.entry_va, WL_LOAD_VA)
            self.assertEqual(syms["wl_patch_init"], WL_LOAD_VA)
            self.assertGreater(hdr.code_size, 0)
            self.assertGreaterEqual(hdr.data_size, 4)
            self.assertGreaterEqual(hdr.bss_size, 4)
            self.assertLessEqual(hdr.data_size + hdr.bss_size, WL_DATA_SAFE_LIMIT)
            self.assertEqual(hdr.feature_mask, 0x5)
            self.assertEqual(hdr.build_tag, "test-v1")

    def test_build_wl_patch_with_8slot_log_lut_and_lut_io_zero_data_bss(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            entry_c = Path(td) / "wl_log_lut_entry.c"
            entry_c.write_text(
                '#include "z52_loader_api.h"\n'
                '#include "z52_log_lut.h"\n'
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;\n"
                "    if (api->register_tick(z52_log_lut_tick) != 0) return -2;\n"
                "    (void)z52_log_lut_menu_get();\n"
                "    (void)z52_log_lut_menu_option_label(1u);\n"
                "    (void)z52_log_lut_menu_short_label(1u);\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            ext_syms = dict(FW_FUNCS)
            # Mock resident loader symbols for standalone WL.PATCH link check
            ext_syms.update(
                {
                    "z52_fs_read_file": 0x408D5000,
                    "z52_gate_arm_from_menu": 0x408D5100,
                    "z52_is_armed": 0x408D5200,
                    "z52_feature_enabled": 0x408D5300,
                }
            )
            patch_bytes, hdr, syms = build_wl_patch(
                [entry_c, RUNTIME_DIR / "z52_lut_io.c", RUNTIME_DIR / "z52_disp_va.c", LOG_LUT_DIR / "z52_log_lut.c"],
                include_dirs=[RUNTIME_DIR, FW_DIR, LOG_LUT_DIR],
                external_symbols=ext_syms,
                loader_id=0x11223344,
                build_tag="log-lut-v2",
            )
            verified = validate_wl_patch(patch_bytes, expected_abi=LOADER_ABI_VERSION, expected_loader_id=0x11223344)
            self.assertEqual(verified.code_size, hdr.code_size)
            self.assertEqual(hdr.data_size, 0, "Pure-RO log_lut + lut_io WL.PATCH should have 0 B .data")
            self.assertEqual(hdr.bss_size, 0, "Pure-RO log_lut + lut_io WL.PATCH should have 0 B .bss")
            self.assertIn("z52_log_lut_tick", syms)
            self.assertIn("z52_log_lut_menu_open", syms)
            self.assertIn("z52_log_lut_menu_option_label", syms)
            self.assertIn("z52_log_lut_menu_short_label", syms)
            self.assertIn("z52_lut_load_slot", syms)


if __name__ == "__main__":
    unittest.main()

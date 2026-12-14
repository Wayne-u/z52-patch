"""Unit & AArch64 compile tests for the Z5 II Flash-Once Loader & Z52/WL.PATCH system."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from z52patch.linker import _parse_elf
from z52patch.wl_patch import (
    LOADER_ABI_VERSION,
    LOADER_HOOK_SLOTS,
    WL_DATA_VA,
    WL_HEADER_STRUCT,
    WL_LOAD_VA,
    WL_MAGIC,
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
        self.assertEqual(len(LOADER_HOOK_SLOTS), 10)
        self.assertEqual([s["id"] for s in LOADER_HOOK_SLOTS], list(range(10)))


@unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
class TestAArch64CompileAndBuild(unittest.TestCase):
    def test_compile_z52_fs_and_z52_loader_clean_and_ro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for src_name in ("z52_fs.c", "z52_loader.c"):
                src = RUNTIME_DIR / src_name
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
                    f"-I{RUNTIME_DIR}",
                    f"-I{FW_DIR}",
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{src_name} failed to compile:\n{res.stderr}")

                # Confirm zero writable PROGBITS (.data) or NOBITS (.bss) sections
                sections, strtab, _syms = _parse_elf(obj.read_bytes())
                for s in sections:
                    sh_type, sh_flags, sh_size = s[1], s[2], s[5]
                    if (sh_flags & 2) and sh_size > 0:
                        self.assertEqual(sh_type, 1, f"{src_name} has non-PROGBITS alloc section")
                        self.assertEqual(sh_flags & 1, 0, f"{src_name} has writable section (forbidden in cave)")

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
            self.assertEqual(hdr.feature_mask, 0x5)
            self.assertEqual(hdr.build_tag, "test-v1")


if __name__ == "__main__":
    unittest.main()

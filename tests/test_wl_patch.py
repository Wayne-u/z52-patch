"""Unit & AArch64 compile tests for the Z5 II Flash-Once Loader & Z52/WL.PATCH system."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from firmware.z52_c120.symbols import CAVE_CODE_START, FW_FUNCS, LUT_POOL_VA, STATE_RAM_VA
from z52patch.linker import _parse_elf
from z52patch.wl_patch import (
    LOADER_ABI_VERSION,
    LOADER_HOOK_SLOTS,
    LOADER_MAX_SLOTS,
    LOADER_MAX_SUBS,
    LOADER_TARGET,
    REQUIRED_LOADER_SYMBOLS,
    WL_CODE_MAX,
    WL_DATA_MAX,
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
    verify_loader_manifest,
    verify_wl_patch_against_manifest,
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


def _make_valid_manifest_dict() -> dict[str, object]:
    """Synthesize a clean, valid v1 loader_manifest.json dict for host pairing tests."""
    loader_hash, loader_id = compute_loader_abi_hash(b"synthetic-loader-v1")
    if loader_id == 0:
        loader_id = 1
    syms: dict[str, str] = {}
    va = CAVE_CODE_START
    for sname in REQUIRED_LOADER_SYMBOLS:
        syms[sname] = hex(va)
        va += 0x40
    for slot in LOADER_HOOK_SLOTS:
        syms[str(slot["tramp_sym"])] = hex(va)
        va += 0x40
    return {
        "schema_version": 1,
        "target": LOADER_TARGET,
        "abi_version": LOADER_ABI_VERSION,
        "loader_hash": loader_hash,
        "loader_id": f"{loader_id:#010x}",
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "state_ram_va": f"{STATE_RAM_VA:#012x}",
        "slot_count": len(LOADER_HOOK_SLOTS),
        "hook_slots": [str(s["name"]) for s in LOADER_HOOK_SLOTS],
        "loader_symbols": syms,
    }


class TestH1ManifestPairingAndAtomicPublish(unittest.TestCase):
    """H1: Strict pre-build manifest pairing checks, v2 manifest compatibility, and atomic publish."""

    def _write_doc(self, td: str, doc: dict[str, object], name: str = "loader_manifest.json") -> Path:
        p = Path(td) / name
        p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return p

    def test_valid_v1_and_v2_structured_manifests_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Valid v1 manifest (including legacy v1 omitting optional target/state_ram_va/slot_count/schema_version)
            doc_v1 = _make_valid_manifest_dict()
            doc_v1.pop("schema_version")
            doc_v1.pop("target")
            doc_v1.pop("state_ram_va")
            doc_v1.pop("slot_count")
            p_v1 = self._write_doc(td, doc_v1, "v1.json")
            res = verify_loader_manifest(p_v1, required_slots=["jpeg_kick_0", "settings_save"])
            self.assertEqual(res.abi_version, LOADER_ABI_VERSION)
            self.assertEqual(res.target, LOADER_TARGET)
            self.assertEqual(len(res.hook_slots), 63)
            self.assertEqual(res.baseline_source, "manifest_only")

            # 2. Valid upcoming v2-style structured manifest (uses 'symbols', 'load_addr', 'max_size', dict hook_slots)
            doc_v2 = _make_valid_manifest_dict()
            doc_v2["schema_version"] = 2
            doc_v2["load_addr"] = doc_v2.pop("load_va")
            doc_v2["max_size"] = doc_v2.pop("code_max")
            doc_v2["symbols"] = doc_v2.pop("loader_symbols")
            doc_v2["hook_slots"] = [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "call_va": hex(int(s["call_va"])),
                    "orig_callee": hex(int(s["orig_callee"])),
                    "kind": s["kind"],
                }
                for s in LOADER_HOOK_SLOTS
            ]
            p_v2 = self._write_doc(td, doc_v2, "v2.json")
            res2 = verify_loader_manifest(p_v2)
            self.assertEqual(res2.schema_version, 2)
            self.assertEqual(res2.hook_slots, res.hook_slots)

            # Mutated call_va inside v2 structured slot must be rejected
            doc_v2_bad = json.loads(p_v2.read_text(encoding="utf-8"))
            doc_v2_bad["hook_slots"][0]["call_va"] = "0x40000000"
            p_v2_bad = self._write_doc(td, doc_v2_bad, "v2_bad.json")
            with self.assertRaisesRegex(ValueError, "call_va mismatch"):
                verify_loader_manifest(p_v2_bad)

    def test_reject_missing_and_invalid_loader_id_and_abi_and_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Missing file
            with self.assertRaisesRegex(ValueError, "not found"):
                verify_loader_manifest(Path(td) / "does_not_exist.json")

            # Zero loader_id (string and int) and invalid/non-int loader_id
            for bad_id in ("0x0", "0x00000000", 0, None, True, "not-a-hex", 0x1_0000_0000):
                doc = _make_valid_manifest_dict()
                doc["loader_id"] = bad_id  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaises(ValueError, msg=f"Should reject loader_id={bad_id!r}"):
                    verify_loader_manifest(p)

            # Wrong ABI version
            for bad_abi in (0, LOADER_ABI_VERSION + 1, True, "1"):
                doc = _make_valid_manifest_dict()
                doc["abi_version"] = bad_abi  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, "ABI|abi_version"):
                    verify_loader_manifest(p)

            # Wrong target
            for bad_target in ("z63", "z52_c110", "", 123):
                doc = _make_valid_manifest_dict()
                doc["target"] = bad_target  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, "target mismatch"):
                    verify_loader_manifest(p)

    def test_reject_slot_count_54_vs_63_reordered_duplicate_and_unknown_slots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. 54 vs 63 slot mismatch
            doc_54 = _make_valid_manifest_dict()
            doc_54["hook_slots"] = list(doc_54["hook_slots"])[:54]  # type: ignore[arg-type]
            doc_54.pop("slot_count")
            p_54 = self._write_doc(td, doc_54, "s54.json")
            with self.assertRaisesRegex(ValueError, "count mismatch.*54.*63"):
                verify_loader_manifest(p_54)
            needed, banner = check_loader_reflash_needed(p_54, str(doc_54["loader_hash"]))
            self.assertTrue(needed)
            self.assertIn("count mismatch", banner)

            # Also verify real stale 54-slot build/loader/loader_manifest.json is rejected (read-only)
            stale_manifest = ROOT / "build" / "loader" / "loader_manifest.json"
            if stale_manifest.is_file():
                stale_doc = json.loads(stale_manifest.read_text(encoding="utf-8"))
                if len(stale_doc.get("hook_slots", [])) != len(LOADER_HOOK_SLOTS):
                    with self.assertRaises(ValueError):
                        verify_loader_manifest(stale_manifest)

            # 2. Same 63 names, reordered (slots 0 and 1 swapped) -> MUST fail both verify & check_reflash!
            doc_reord = _make_valid_manifest_dict()
            slots = list(doc_reord["hook_slots"])  # type: ignore[arg-type]
            slots[0], slots[1] = slots[1], slots[0]
            doc_reord["hook_slots"] = slots
            p_reord = self._write_doc(td, doc_reord, "reord.json")
            with self.assertRaisesRegex(ValueError, "order mismatch at slot #0"):
                verify_loader_manifest(p_reord)
            needed, banner = check_loader_reflash_needed(p_reord, str(doc_reord["loader_hash"]))
            self.assertTrue(needed)
            self.assertIn("order mismatch", banner)

            # 3. Duplicate slot
            doc_dup = _make_valid_manifest_dict()
            slots = list(doc_dup["hook_slots"])  # type: ignore[arg-type]
            slots[-1] = slots[0]
            doc_dup["hook_slots"] = slots
            p_dup = self._write_doc(td, doc_dup, "dup.json")
            with self.assertRaisesRegex(ValueError, "duplicate hook slot"):
                verify_loader_manifest(p_dup)

            # 4. Unknown slot
            doc_unk = _make_valid_manifest_dict()
            slots = list(doc_unk["hook_slots"])  # type: ignore[arg-type]
            slots[-1] = "totally_unknown_slot"
            doc_unk["hook_slots"] = slots
            p_unk = self._write_doc(td, doc_unk, "unk.json")
            with self.assertRaisesRegex(ValueError, "unknown hook slot"):
                verify_loader_manifest(p_unk)

            # 5. Declared slot_count mismatch
            doc_cnt = _make_valid_manifest_dict()
            doc_cnt["slot_count"] = 54
            p_cnt = self._write_doc(td, doc_cnt, "cnt.json")
            with self.assertRaisesRegex(ValueError, "slot_count"):
                verify_loader_manifest(p_cnt)

    def test_reject_missing_zero_out_of_range_and_tampered_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Missing required loader symbol
            doc_miss = _make_valid_manifest_dict()
            del doc_miss["loader_symbols"]["z52_fs_read_file"]  # type: ignore[index]
            p_miss = self._write_doc(td, doc_miss, "miss_sym.json")
            with self.assertRaisesRegex(ValueError, "missing required exported symbol.*z52_fs_read_file"):
                verify_loader_manifest(p_miss)

            # 2. Missing trampoline symbol
            doc_tramp = _make_valid_manifest_dict()
            del doc_tramp["loader_symbols"]["z52_tramp_settings_save"]  # type: ignore[index]
            p_tramp = self._write_doc(td, doc_tramp, "miss_tramp.json")
            with self.assertRaisesRegex(ValueError, "missing required exported symbol.*z52_tramp_settings_save"):
                verify_loader_manifest(p_tramp)

            # 3. Zero symbol address
            doc_zero = _make_valid_manifest_dict()
            doc_zero["loader_symbols"]["z52_is_armed"] = "0x0"  # type: ignore[index]
            p_zero = self._write_doc(td, doc_zero, "zero_sym.json")
            with self.assertRaisesRegex(ValueError, "invalid/unaligned"):
                verify_loader_manifest(p_zero)

            # 4. Unaligned symbol address
            doc_unaligned = _make_valid_manifest_dict()
            doc_unaligned["loader_symbols"]["z52_is_armed"] = hex(CAVE_CODE_START + 2)  # type: ignore[index]
            p_unaligned = self._write_doc(td, doc_unaligned, "unaligned_sym.json")
            with self.assertRaisesRegex(ValueError, "invalid/unaligned"):
                verify_loader_manifest(p_unaligned)

            # 5. Out-of-range resident symbol (inside WL_LOAD_VA or below CAVE_CODE_START)
            for bad_va in (CAVE_CODE_START - 4, WL_LOAD_VA, 0x0A165F0000, 0xDEADBEE0):
                doc_oob = _make_valid_manifest_dict()
                doc_oob["loader_symbols"]["z52_is_armed"] = hex(bad_va)  # type: ignore[index]
                p_oob = self._write_doc(td, doc_oob, "oob_sym.json")
                with self.assertRaisesRegex(ValueError, "outside resident loader cave"):
                    verify_loader_manifest(p_oob)

            # 6. Tampered stock fw_* symbol
            doc_fw = _make_valid_manifest_dict()
            doc_fw["loader_symbols"]["fw_save_settings"] = hex(FW_FUNCS["fw_save_settings"] + 4)  # type: ignore[index]
            p_fw = self._write_doc(td, doc_fw, "tampered_fw.json")
            with self.assertRaisesRegex(ValueError, "tampered"):
                verify_loader_manifest(p_fw)

    def test_reject_out_of_bounds_load_addr_max_size_data_and_state_ram(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cases = [
                ("load_va", hex(WL_LOAD_VA + 0x1000), "load_va/load_addr out of bounds"),
                ("load_addr", hex(WL_LOAD_VA - 0x1000), "load_va/load_addr out of bounds"),
                ("code_max", "0x0", "code_max/max_size out of bounds"),
                ("code_max", hex(WL_CODE_MAX + 4), "code_max/max_size out of bounds"),
                ("max_size", hex(WL_CODE_MAX + 0x1000), "code_max/max_size out of bounds"),
                ("data_va", hex(WL_DATA_VA + 0x1000), "data_va out of bounds"),
                ("data_max", "0x0", "data_max out of bounds"),
                ("data_max", hex(WL_DATA_MAX + 4), "data_max out of bounds"),
                ("state_ram_va", hex(STATE_RAM_VA + 0x1000), "state_ram_va out of bounds"),
            ]
            for key, bad_val, pattern in cases:
                doc = _make_valid_manifest_dict()
                if key == "load_addr":
                    doc.pop("load_va")
                if key == "max_size":
                    doc.pop("code_max")
                doc[key] = bad_val
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, pattern, msg=f"Should reject {key}={bad_val}"):
                    verify_loader_manifest(p)

            # Post-build verify_wl_patch_against_manifest rejects zero loader_id & oversized code vs manifest.code_max
            doc_tight = _make_valid_manifest_dict()
            doc_tight["code_max"] = "0x100"
            p_tight = self._write_doc(td, doc_tight, "tight.json")
            m_tight = verify_loader_manifest(p_tight)

            raw_zero_id = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0)
            with self.assertRaisesRegex(ValueError, "non-zero"):
                verify_wl_patch_against_manifest(raw_zero_id, m_tight)

            raw_too_big = pack_wl_patch(
                b"\xC0\x03\x5F\xD6" * 64,  # 256 B code + 64 B header = 320 B > 0x100
                entry_va=WL_LOAD_VA,
                loader_id=m_tight.loader_id,
            )
            with self.assertRaisesRegex(ValueError, "exceeds"):
                verify_wl_patch_against_manifest(raw_too_big, m_tight)

    @unittest.skipUnless(
        (ROOT / "unpacked_z52" / "eg2270_0120i0.bi").is_file() and shutil.which("clang"),
        "stock MAIN and clang required for CLI end-to-end H1 tests",
    )
    def test_cli_v1_loader_invariance_atomic_preservation_and_deterministic_pairing(self) -> None:
        baseline_dir = ROOT / "build" / "nraw-safe" / "loader"
        baseline_manifest = baseline_dir / "loader_manifest.json"
        baseline_bi = baseline_dir / "eg2270_loader.bi"

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            loader_out = td_p / "loader"
            # 1. Build v1 loader into temp dir -> exact loader_id 0x2bad793d & identical resident bytes!
            res_loader = subprocess.run(
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-loader", "--out-dir", str(loader_out)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_loader.returncode, 0, res_loader.stderr + res_loader.stdout)
            built_manifest = loader_out / "loader_manifest.json"
            built_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            self.assertEqual(built_doc["loader_id"], "0x2bad793d")
            self.assertEqual(built_doc["abi_version"], LOADER_ABI_VERSION)
            self.assertEqual(built_doc["target"], LOADER_TARGET)
            self.assertEqual(built_doc["slot_count"], 63)
            if baseline_bi.is_file() and baseline_manifest.is_file():
                base_doc = json.loads(baseline_manifest.read_text(encoding="utf-8"))
                self.assertEqual(built_doc["loader_hash"], base_doc["loader_hash"])
                self.assertEqual(
                    hashlib.sha256((loader_out / "eg2270_loader.bi").read_bytes()).hexdigest(),
                    hashlib.sha256(baseline_bi.read_bytes()).hexdigest(),
                    "v1 resident eg2270_loader.bi bytes must be 100% invariant under H1!",
                )
                # Baseline legacy manifest (without target/slot_count) must also pass companion verification
                v_base = verify_loader_manifest(baseline_manifest)
                self.assertTrue(v_base.verified_loader_main)
                self.assertEqual(v_base.loader_id, 0x2BAD793D)

            # Companion tamper check: corrupting a trampoline symbol in manifest while eg2270_loader.bi is present
            tampered_dir = td_p / "loader_tampered"
            tampered_dir.mkdir()
            shutil.copy2(loader_out / "eg2270_loader.bi", tampered_dir / "eg2270_loader.bi")
            tampered_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tampered_doc["loader_symbols"]["z52_tramp_settings_save"] = hex(
                int(tampered_doc["loader_symbols"]["z52_tramp_settings_save"], 16) + 4
            )
            tampered_manifest = tampered_dir / "loader_manifest.json"
            tampered_manifest.write_text(json.dumps(tampered_doc, indent=2), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Companion loader MAIN slot 'settings_save'"):
                verify_loader_manifest(tampered_manifest)

            # 2. Two clean --build-patch builds produce identical mapping, pairing, and WL.PATCH bytes
            sd_a = td_p / "sd_a"
            sd_b = td_p / "sd_b"
            for out_sd in (sd_a, sd_b):
                res_p = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(ROOT / "patch.py"),
                        "--build-patch",
                        "--preset",
                        "full",
                        "--loader-manifest",
                        str(built_manifest),
                        "--out-dir",
                        str(out_sd),
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res_p.returncode, 0, res_p.stderr + res_p.stdout)

            patch_a = (sd_a / "Z52" / "WL.PATCH").read_bytes()
            patch_b = (sd_b / "Z52" / "WL.PATCH").read_bytes()
            self.assertEqual(patch_a, patch_b, "Two clean WL.PATCH builds should produce identical bytes")
            pm_a = json.loads((sd_a / "patch_manifest.json").read_text(encoding="utf-8"))
            pm_b = json.loads((sd_b / "patch_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(pm_a, pm_b, "Two clean builds should produce identical pairing/mapping metadata")
            self.assertEqual(pm_a["header"]["loader_id"], "0x2bad793d")
            self.assertTrue(pm_a["pairing"]["verified_against_loader_main"])

            # 3. Failed rebuilds MUST preserve pre-existing valid WL.PATCH & patch_manifest.json byte-for-byte!
            orig_patch = patch_a
            orig_pm = (sd_a / "patch_manifest.json").read_bytes()

            bad_manifest = td_p / "bad_manifest.json"
            bad_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            bad_doc["loader_id"] = "0x0"
            bad_manifest.write_text(json.dumps(bad_doc, indent=2), encoding="utf-8")

            reordered_manifest = td_p / "reordered_manifest.json"
            reord_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            reord_doc["hook_slots"][0], reord_doc["hook_slots"][1] = (
                reord_doc["hook_slots"][1],
                reord_doc["hook_slots"][0],
            )
            reordered_manifest.write_text(json.dumps(reord_doc, indent=2), encoding="utf-8")

            # Valid manifest with tight code_max=0x100: passes pre-build check, fails mid-build during staging
            tight_manifest = td_p / "tight_code_max_manifest.json"
            tight_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tight_doc["code_max"] = "0x100"
            tight_manifest.write_text(json.dumps(tight_doc, indent=2), encoding="utf-8")

            orig_gen_files = {
                p.relative_to(sd_a / "gen"): p.read_bytes()
                for p in sorted((sd_a / "gen").rglob("*"))
                if p.is_file()
            }

            fail_cmds = [
                # Omitted --loader-manifest
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--out-dir", str(sd_a)],
                # Nonexistent --loader-manifest
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(td_p / "missing.json"), "--out-dir", str(sd_a),
                ],
                # Zero loader_id
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(bad_manifest), "--out-dir", str(sd_a),
                ],
                # Reordered slots
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(reordered_manifest), "--out-dir", str(sd_a),
                ],
                # Tampered companion manifest
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(tampered_manifest), "--out-dir", str(sd_a),
                ],
                # Mid-build staging failure (passes pre-build manifest check, exceeds manifest code_max during link)
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(tight_manifest), "--out-dir", str(sd_a),
                ],
            ]
            for cmd in fail_cmds:
                r = subprocess.run(cmd, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, f"Expected failure for {cmd}")
                self.assertEqual((sd_a / "Z52" / "WL.PATCH").read_bytes(), orig_patch)
                self.assertEqual((sd_a / "patch_manifest.json").read_bytes(), orig_pm)
                cur_gen_files = {
                    p.relative_to(sd_a / "gen"): p.read_bytes()
                    for p in sorted((sd_a / "gen").rglob("*"))
                    if p.is_file()
                }
                self.assertEqual(cur_gen_files, orig_gen_files)

            # 4. Failed build into a fresh non-existent --out-dir must NOT even create --out-dir!
            fresh_out = td_p / "never_created"
            r_fresh = subprocess.run(
                [
                    sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                    "--loader-manifest", str(bad_manifest), "--out-dir", str(fresh_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_fresh.returncode, 0)
            self.assertFalse(fresh_out.exists(), "Failed pre-build check must not create --out-dir")


if __name__ == "__main__":
    unittest.main()

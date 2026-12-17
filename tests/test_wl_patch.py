"""Unit, AArch64 compile, and Unicorn execution tests for Loader v2 & Z52/WL.PATCH."""
from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, resolve_features
from firmware.z52_c120.loader_slots import LOADER_SLOT_DEFS
from firmware.z52_c120.symbols import (
    CAVE_CODE_START,
    FW_FUNCS,
    FW_HOOKS,
    LOADER_RAM_VA,
    LUT_POOL_VA,
    STATE_RAM_VA,
)
from z52patch.hooks import HookSpec, generate_hooks_source, is_aarch64_pc_relative
from z52patch.image import Image
from z52patch.linker import _parse_elf, compile_and_link
from z52patch.wl_patch import (
    LOADER_ABI_VERSION,
    LOADER_API_STRUCT_SIZE,
    LOADER_BEFORE_ONLY_MASK,
    LOADER_CALL_SITES,
    LOADER_HOOK_SLOTS,
    LOADER_MANIFEST_SCHEMA_VERSION,
    LOADER_MAX_SLOTS,
    LOADER_MAX_SUBS,
    LOADER_SLOT_BY_ID,
    LOADER_SLOT_BY_NAME,
    LOADER_SLOT_BY_VA,
    LOADER_TARGET,
    LOADER_VALID_SLOT_MASK,
    REQUIRED_LOADER_SYMBOLS,
    WL_CODE_MAX,
    WL_DATA_MAX,
    WL_DATA_SAFE_LIMIT,
    WL_DATA_VA,
    WL_FILE_MAX,
    WL_HEADER_STRUCT,
    WL_LOAD_VA,
    WL_MAGIC,
    CallSiteSpec,
    LoaderSlotSpec,
    RuntimeDataPatcher,
    SymRef,
    SymbolicSymMap,
    build_wl_patch,
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    pack_wl_patch,
    parse_loader_slots,
    resolve_dynamic_hook_registrations,
    resolve_hook_specs_to_slots,
    unpack_wl_patch,
    validate_wl_patch,
    verify_loader_manifest,
    verify_loader_slots_against_image,
    verify_wl_patch_against_manifest,
    write_loader_manifest,
)

try:
    import unicorn
    import unicorn.arm64_const as uc_arm64

    _HAS_UNICORN = True
except ImportError:
    _HAS_UNICORN = False

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"
LOG_LUT_DIR = ROOT / "features" / "video" / "log_lut"
STOCK_MAIN_BI = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"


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
            build_tag="2026-12-18",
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
        self.assertEqual(hdr.build_tag, "2026-12-18")

        _, got_code, got_data = unpack_wl_patch(raw)
        self.assertEqual(got_code, code)
        self.assertEqual(got_data, data)

    def test_data_safe_limit_protects_lut_pool(self) -> None:
        self.assertEqual(WL_DATA_SAFE_LIMIT, 0x20000)
        self.assertEqual(WL_DATA_VA + WL_DATA_SAFE_LIMIT, LUT_POOL_VA)
        self.assertEqual(WL_FILE_MAX, WL_CODE_MAX)

        raw_ok = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, bss_size=WL_DATA_SAFE_LIMIT, loader_id=1)
        self.assertGreater(len(raw_ok), WL_HEADER_STRUCT.size)
        with self.assertRaisesRegex(ValueError, "128 KB limit"):
            pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, bss_size=WL_DATA_SAFE_LIMIT + 4, loader_id=1)

    def test_crc_corruption_rejected(self) -> None:
        raw = bytearray(pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0x12345678))
        raw[-1] ^= 0x01
        with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
            validate_wl_patch(bytes(raw), expected_loader_id=0x12345678)

    def test_abi_v1_v2_mutual_rejection(self) -> None:
        self.assertEqual(LOADER_ABI_VERSION, 2)
        raw_v1 = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, abi_version=1, loader_id=0x2BAD793D)
        raw_v2 = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, abi_version=2, loader_id=0x12345678)
        with self.assertRaisesRegex(ValueError, "ABI version mismatch"):
            validate_wl_patch(raw_v1, expected_abi=2, expected_loader_id=0x2BAD793D)
        with self.assertRaisesRegex(ValueError, "ABI version mismatch"):
            validate_wl_patch(raw_v2, expected_abi=1, expected_loader_id=0x12345678)

    def test_loader_id_strict_nonzero_and_mismatch_in_v2(self) -> None:
        raw_bound = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0xAABBCCDD)
        with self.assertRaisesRegex(ValueError, "loader_id mismatch"):
            validate_wl_patch(raw_bound, expected_abi=2, expected_loader_id=0x11223344)

        # ABI v2 strictly rejects loader_id == 0 (no wildcard in v2!)
        raw_zero = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, abi_version=2, loader_id=0)
        with self.assertRaisesRegex(ValueError, "non-zero"):
            validate_wl_patch(raw_zero, expected_abi=2, expected_loader_id=0x11223344)
        with self.assertRaisesRegex(ValueError, "non-zero"):
            validate_wl_patch(raw_zero, expected_abi=2)

    def test_bad_magic_and_truncation_rejected(self) -> None:
        raw = bytearray(pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=1))
        bad_magic = b"NOPE" + bytes(raw[4:])
        with self.assertRaisesRegex(ValueError, "Bad WL.PATCH magic"):
            validate_wl_patch(bad_magic)
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            validate_wl_patch(bytes(raw[:-4]))


class TestLoaderV2SlotsAndGroupResolution(unittest.TestCase):
    def test_canonical_38_logical_73_physical_slots_sparse_ids_and_holes(self) -> None:
        self.assertEqual(LOADER_MAX_SLOTS, 64)
        self.assertEqual(LOADER_MAX_SUBS, 3)
        self.assertEqual(len(LOADER_HOOK_SLOTS), 38)
        self.assertEqual(len(LOADER_CALL_SITES), 73)
        self.assertEqual(len(LOADER_SLOT_BY_VA), 73)

        # 26 unassigned sparse holes (64 - 38), including slot 63!
        holes = [i for i in range(LOADER_MAX_SLOTS) if i not in LOADER_SLOT_BY_ID]
        self.assertEqual(len(holes), 26)
        self.assertIn(63, holes)
        self.assertNotIn(62, holes)
        self.assertNotIn(19, holes)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 62) & 1, 1)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 63) & 1, 0)
        self.assertEqual(LOADER_VALID_SLOT_MASK.bit_count(), 38)

        # Existing single slots keep exact v1 IDs; slot 19 & 62 preserved
        self.assertEqual(LOADER_SLOT_BY_ID[19].name, "og_plan_type_mov")
        self.assertEqual(LOADER_SLOT_BY_ID[62].name, "settings_save")
        self.assertEqual(LOADER_SLOT_BY_ID[16].name, "og_plan")
        self.assertEqual([s.kind for s in LOADER_SLOT_BY_ID[16].sites], ["bl", "b_call"])

        # 7 new verified still logical slots occupy sparse IDs 30..36 (10 physical sites)
        still_ids = list(range(30, 37))
        still_slots = [LOADER_SLOT_BY_ID[i] for i in still_ids]
        self.assertEqual([s.name for s in still_slots], [
            "tdec_e_rel",
            "frame_dtor_e",
            "still_reserve",
            "file_prep",
            "file_write",
            "fe_be_handoff",
            "precap_submit",
        ])
        self.assertEqual(sum(len(s.sites) for s in still_slots), 10)
        self.assertEqual(LOADER_SLOT_BY_ID[30].tramp_kind, "cond_skip")
        self.assertEqual(LOADER_SLOT_BY_ID[30].orig_insn, 0xF94362E0)
        self.assertEqual(LOADER_SLOT_BY_ID[30].skip_va, 0x40E765E8)
        self.assertEqual(LOADER_SLOT_BY_ID[31].tramp_kind, "cond_skip")
        self.assertEqual(LOADER_SLOT_BY_ID[31].orig_insn, 0xF9436260)
        self.assertEqual(LOADER_SLOT_BY_ID[31].skip_va, 0x40E71A00)

        # before_only_mask covers tail_regs (26, 27, 59, 60) + cond_skip (30, 31)
        self.assertEqual(
            LOADER_BEFORE_ONLY_MASK,
            (1 << 26) | (1 << 27) | (1 << 30) | (1 << 31) | (1 << 59) | (1 << 60),
        )

    def test_parse_loader_slots_rejects_dup_va_oob_id_and_pc_relative_cond_skip(self) -> None:
        # 1. Duplicate physical VA across slots rejected
        bad_dup_va_hooks = {
            "h0": (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
            "h1": (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
        }
        with self.assertRaisesRegex(ValueError, "Duplicate physical call_va"):
            parse_loader_slots(
                [
                    {"id": 0, "name": "s0", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_jpeg_kick", "hooks": ("h0",)},
                    {"id": 1, "name": "s1", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_jpeg_kick", "hooks": ("h1",)},
                ],
                fw_hooks=bad_dup_va_hooks,
            )

        # 2. Slot ID 64 (OOB) rejected
        with self.assertRaisesRegex(ValueError, "id out of range"):
            parse_loader_slots(
                [{"id": 64, "name": "oob", "mode": "single", "tramp_kind": "call", "orig_sym": "fw_settings_save", "hooks": ("settings_save",)}]
            )

        # 3. PC-relative orig_insn (cbz x0, +0xc = 0xB4000060 at 0x40E719F4) rejected
        self.assertTrue(is_aarch64_pc_relative(0xB4000060))
        self.assertTrue(is_aarch64_pc_relative(0x9406BFAA))
        self.assertFalse(is_aarch64_pc_relative(0xF94362E0))
        self.assertFalse(is_aarch64_pc_relative(0xF9436260))
        bad_pcr_hooks = {
            "pcr": (0x40E719F4, 0x40E719F8, "b_cond_skip", 0x40E71A00, 0xB4000060),
        }
        bad_pcr_funcs = dict(FW_FUNCS)
        bad_pcr_funcs["fw_pcr_ft"] = 0x40E719F8
        bad_pcr_funcs["fw_pcr_sk"] = 0x40E71A00
        with self.assertRaisesRegex(ValueError, "PC-relative"):
            parse_loader_slots(
                [{"id": 31, "name": "bad_pcr", "mode": "single", "tramp_kind": "cond_skip",
                  "orig_sym": "fw_pcr_ft", "skip_sym": "fw_pcr_sk", "hooks": ("pcr",)}],
                fw_hooks=bad_pcr_hooks,
                fw_funcs=bad_pcr_funcs,
            )

    @unittest.skipUnless(STOCK_MAIN_BI.exists(), "unpacked stock eg2270_0120i0.bi not present")
    def test_verify_all_73_physical_sites_against_stock_main_and_reject_wrong_insn_or_target(self) -> None:
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        # All 73 canonical sites match stock ROM bit-for-bit
        verify_loader_slots_against_image(img, LOADER_HOOK_SLOTS)

        # Wrong branch target on a BL site -> rejected
        bad_bl = LoaderSlotSpec(
            id=62,
            name="bad_save",
            mode="single",
            orig_callee=0x40D6F95C,
            orig_sym="fw_settings_save",
            tramp_kind="call",
            tramp_sym="z52_tramp_bad_save",
            sites=(CallSiteSpec("settings_save", 0x40FE6AB8, 0x40D6F95C, "bl"),),
        )
        with self.assertRaisesRegex(ValueError, "Stock branch mismatch"):
            verify_loader_slots_against_image(img, (bad_bl,))

        # Wrong stock instruction on a b_cond_skip site -> rejected
        bad_cs = LoaderSlotSpec(
            id=30,
            name="bad_tdec",
            mode="single",
            orig_callee=0x40E765E0,
            orig_sym="fw_tdec_e_rel_fallthrough",
            tramp_kind="cond_skip",
            tramp_sym="z52_tramp_bad_tdec",
            sites=(CallSiteSpec("tdec_e_rel", 0x40E765DC, 0x40E765E0, "b_cond_skip", 0x40E765E8, 0xF94362E1),),
            skip_va=0x40E765E8,
            skip_sym="fw_tdec_e_rel_skip",
            orig_insn=0xF94362E1,
        )
        with self.assertRaisesRegex(ValueError, "Stock instruction mismatch"):
            verify_loader_slots_against_image(img, (bad_cs,))

    def test_group_subscription_resolution_invariants(self) -> None:
        # 1. Full preset resolves 109 physical HookSpecs -> exactly 46 logical registrations
        full_feats = resolve_features(list(PRESETS["full"]))
        phys_count = sum(len(f.hooks()) for f in full_feats)
        self.assertEqual(phys_count, 109)
        used_slots, hook_regs = resolve_dynamic_hook_registrations(full_feats, slots=LOADER_HOOK_SLOTS)
        self.assertEqual(len(hook_regs), 46)
        self.assertIn("og_cls", used_slots)
        self.assertIn("og_plan", used_slots)
        self.assertIn("og_plan_type_mov", used_slots)
        self.assertIn("settings_save", used_slots)
        self.assertNotIn("tdec_e_rel", used_slots)

        # 2. All 7 new still slots resolve cleanly when subscribed properly
        still_specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "cb_p1", stage="before", kind="b_cond_skip", skip_va=0x40E765E8, orig_insn=0xF94362E0),
            HookSpec(0x40E719F0, 0x40E719F4, "cb_p5", stage="before", kind="b_cond_skip", skip_va=0x40E71A00, orig_insn=0xF9436260),
            HookSpec(0x40F66554, 0x40F57710, "cb_p2", stage="before"),
            HookSpec(0x40E7EAE0, 0x406D49C4, "cb_p3_b", stage="before"),
            HookSpec(0x40E7F104, 0x406D49C4, "cb_p3_b", stage="before"),
            HookSpec(0x40E7EAE0, 0x406D49C4, "cb_p3_a", stage="after"),
            HookSpec(0x40E7F104, 0x406D49C4, "cb_p3_a", stage="after"),
            HookSpec(0x40E70CA0, 0x406D49C8, "cb_p4_a", stage="after"),
            HookSpec(0x40E70E84, 0x406D49C8, "cb_p4_a", stage="after"),
            HookSpec(0x40F431B8, 0x41031CB8, "cb_p6a", stage="after"),
            HookSpec(0x40F436CC, 0x40F663B0, "cb_p6b", stage="before"),
            HookSpec(0x40F43774, 0x40F663B0, "cb_p6b", stage="before"),
        ]
        s_used, s_regs = resolve_hook_specs_to_slots(still_specs)
        self.assertEqual(s_used, [
            "tdec_e_rel", "frame_dtor_e", "still_reserve", "file_prep", "file_write", "fe_be_handoff", "precap_submit",
        ])
        self.assertEqual(s_regs, [
            (30, 0, "cb_p1"),
            (31, 0, "cb_p5"),
            (32, 0, "cb_p2"),
            (33, 0, "cb_p3_b"),
            (33, 1, "cb_p3_a"),
            (34, 1, "cb_p4_a"),
            (35, 1, "cb_p6a"),
            (36, 0, "cb_p6b"),
        ])

        # 3. Partial shared-group subscription rejected (only 1 of 2 file_prep sites)
        with self.assertRaisesRegex(ValueError, "inconsistent subscriptions"):
            resolve_hook_specs_to_slots([HookSpec(0x40E7EAE0, 0x406D49C4, "cb_only_g1", stage="before")])

        # 4. Reordered same-priority subscriptions across shared sites rejected
        with self.assertRaisesRegex(ValueError, "inconsistent subscriptions"):
            resolve_hook_specs_to_slots([
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_b", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_b", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_a", stage="before", priority=50),
            ])

        # 5. Multiplicity mismatch across shared sites rejected
        with self.assertRaisesRegex(ValueError, "inconsistent subscriptions"):
            resolve_hook_specs_to_slots([
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7EAE0, 0x406D49C4, "fn_a", stage="before", priority=50),
                HookSpec(0x40E7F104, 0x406D49C4, "fn_a", stage="before", priority=50),
            ])

        # 6. <=3 subscribers across all 17 sites of og_cls succeeds (not summed across sites!), 4th rejected
        og_cls_sites = LOADER_SLOT_BY_NAME["og_cls"].sites
        three_subs = [
            HookSpec(site.call_va, site.orig_callee, f"fn_{k}", stage="after", priority=10 + k)
            for k in range(3)
            for site in og_cls_sites
        ]
        u3, r3 = resolve_hook_specs_to_slots(three_subs)
        self.assertEqual(u3, ["og_cls"])
        self.assertEqual(r3, [(28, 1, "fn_0"), (28, 1, "fn_1"), (28, 1, "fn_2")])

        four_subs = three_subs + [
            HookSpec(site.call_va, site.orig_callee, "fn_3", stage="after", priority=99)
            for site in og_cls_sites
        ]
        with self.assertRaisesRegex(ValueError, "exceeded Z52_LOADER_MAX_SUBS"):
            resolve_hook_specs_to_slots(four_subs)

        # 7. after on b_tail_regs & b_cond_skip rejected by HookSpec itself
        with self.assertRaisesRegex(ValueError, "only supports stage='before'"):
            HookSpec(0x4103D638, 0x4103DB28, "fn_bad", stage="after", kind="b_tail_regs")
        with self.assertRaisesRegex(ValueError, "only supports stage='before'"):
            HookSpec(0x40E765DC, 0x40E765E0, "fn_bad", stage="after", kind="b_cond_skip",
                     skip_va=0x40E765E8, orig_insn=0xF94362E0)


class TestLoaderReflashDetection(unittest.TestCase):
    def test_reflash_banners(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest = Path(td) / "loader_manifest.json"
            h1, crc1 = compute_loader_abi_hash(b"loader-binary-v2-a")
            lid1 = 1 if crc1 == 0 else crc1
            h2, _crc2 = compute_loader_abi_hash(b"loader-binary-v2-b")

            # 1. No manifest yet -> must flash once
            needed, banner = check_loader_reflash_needed(manifest, h1)
            self.assertTrue(needed)
            self.assertIn("ACTION REQUIRED", banner)

            # 2. Write v2 manifest; same hash -> ONLY copy WL.PATCH
            write_loader_manifest(manifest, loader_hash=h1, loader_id=lid1, pre_backfill_crc32=crc1)
            needed, banner = check_loader_reflash_needed(
                manifest, h1, required_slots=["jpeg_kick_0", "nraw_rate", "tdec_e_rel"]
            )
            self.assertFalse(needed)
            self.assertIn("ONLY copy SD/Z52/WL.PATCH", banner)
            self.assertIn("NO firmware reflash needed", banner)

            # 3. Hash changed -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h2)
            self.assertTrue(needed)
            self.assertIn("REFLASH", banner)
            self.assertIn("loader hash changed", banner)

            # 4. ABI version changed -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h1, current_abi_version=LOADER_ABI_VERSION + 1)
            self.assertTrue(needed)
            self.assertIn("ABI version changed", banner)

            # 5. Missing trampoline slot -> reflash required
            needed, banner = check_loader_reflash_needed(manifest, h1, required_slots=["future_slot_99"])
            self.assertTrue(needed)
            self.assertIn("missing trampoline slot", banner)

    def test_runtime_data_patcher_safety_and_codegen(self) -> None:
        if not STOCK_MAIN_BI.is_file():
            self.skipTest(f"Stock EG missing: {STOCK_MAIN_BI}")
        from firmware.z52_c120.symbols import FW_DATA

        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        rec = RuntimeDataPatcher(img)
        syms = SymbolicSymMap()

        rec.put_u64(FW_DATA.VIDEO_ENTRY_PTR_VA, syms["z52_menu_video_entry"], "video entry", expected=FW_FUNCS["fw_video_entry"])
        rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "video count", expected=FW_DATA.STOCK_VIDEO_COUNT)
        self.assertEqual(rec.referenced_symbols(), ["z52_menu_video_entry"])
        stmts = "\n".join(rec.emit_c_apply_stmts())
        self.assertIn("z52_menu_video_entry", stmts)
        self.assertIn("dmb ishst", stmts)

        with self.assertRaisesRegex(ValueError, "outside writable .data"):
            rec.put_u32(0x40C9C89C, 0, "illegal text write")

        with self.assertRaisesRegex(ValueError, "expected mismatch"):
            rec.put_u16(FW_DATA.VIDEO_COUNT_VA, 49, "bad expected", expected=999)


@unittest.skipUnless(shutil.which("clang"), "clang is required for AArch64 compile tests")
class TestAArch64CompileAndBuild(unittest.TestCase):
    def test_missing_generated_slots_header_fails_compile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1. Completely missing z52_loader_slots_gen.h -> hard compile error
            res1 = subprocess.run(
                [
                    "clang", "--target=aarch64-none-elf", "-O2", "-ffreestanding", "-fno-pic",
                    f"-I{RUNTIME_DIR}", f"-I{FW_DIR}",
                    "-c", str(RUNTIME_DIR / "z52_loader.c"), "-o", str(td_p / "fail1.o"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res1.returncode, 0, "z52_loader.c MUST fail to compile without z52_loader_slots_gen.h")

            # 2. Empty/malformed z52_loader_slots_gen.h -> #error triggered
            (td_p / "z52_loader_slots_gen.h").write_text("/* empty */\n", encoding="utf-8")
            res2 = subprocess.run(
                [
                    "clang", "--target=aarch64-none-elf", "-O2", "-ffreestanding", "-fno-pic",
                    f"-I{td_p}", f"-I{RUNTIME_DIR}", f"-I{FW_DIR}",
                    "-c", str(RUNTIME_DIR / "z52_loader.c"), "-o", str(td_p / "fail2.o"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res2.returncode, 0, "z52_loader.c MUST #error on malformed z52_loader_slots_gen.h")

    def test_compile_runtime_tramps_and_log_lut_clean_and_ro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            tramps_c = generate_loader_tramps_source(td_p / "z52_loader_tramps_gen.c")

            sources = [
                RUNTIME_DIR / "z52_fs.c",
                RUNTIME_DIR / "z52_loader.c",
                tramps_c,
                RUNTIME_DIR / "z52_lut_io.c",
                RUNTIME_DIR / "z52_persist.c",
                RUNTIME_DIR / "z52_osd.c",
                RUNTIME_DIR / "z52_gate.c",
                RUNTIME_DIR / "z52_disp_va.c",
                RUNTIME_DIR / "z52_isp_mipu.c",
                LOG_LUT_DIR / "z52_log_lut.c",
            ]
            for src in sources:
                obj = td_p / (src.stem + ".o")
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
                    f"-I{td_p}",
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

                # Confirm zero writable PROGBITS (.data/.data.rel.ro) or NOBITS (.bss) sections
                sections, _strtab, syms = _parse_elf(obj.read_bytes())
                for s in sections:
                    sh_type, sh_flags, sh_size = s[1], s[2], s[5]
                    if (sh_flags & 2) and sh_size > 0:
                        self.assertEqual(sh_type, 1, f"{src.name} has non-PROGBITS alloc section")
                        self.assertEqual(sh_flags & 1, 0, f"{src.name} has writable section (forbidden in cave)")
                # Confirm zero undefined libc/libm symbols
                for sym in syms:
                    if sym["section"] == 0 and sym["name"]:
                        self.assertNotIn(
                            sym["name"],
                            ("memcpy", "memset", "memmove", "strlen", "powf", "sqrtf", "expf", "logf"),
                            f"{src.name} has forbidden libc/libm dependency: {sym['name']}",
                        )

    def test_build_wl_patch_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            sample_c = td_p / "sample_patch.c"
            sample_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static volatile uint32_t g_init_data = 0x13572468u;\n"
                "static volatile uint32_t g_tick_hits;\n"
                "static void sample_tick(void) { g_init_data++; g_tick_hits += g_init_data; }\n"
                "static void sample_hook(uint64_t *regs) { if (regs) regs[0] ^= 1ULL; }\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;\n"
                "    if (api->struct_size < sizeof(z52_loader_api_t) || api->loader_id == 0u) return -1;\n"
                "    if (api->register_tick(sample_tick) != 0) return -2;\n"
                "    if (api->register_hook(Z52_HOOK_JPEG_KICK_0, Z52_HOOK_STAGE_BEFORE, sample_hook) != 0) return -3;\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            out_patch = td_p / "SD" / "Z52" / "WL.PATCH"
            patch_bytes, hdr, syms = build_wl_patch(
                [sample_c],
                include_dirs=[td_p, RUNTIME_DIR, FW_DIR],
                loader_id=0x12345678,
                feature_mask=0x5,
                build_tag="test-v2",
                out_path=out_patch,
            )
            self.assertTrue(out_patch.exists())
            self.assertEqual(out_patch.read_bytes(), patch_bytes)
            self.assertEqual(hdr.magic, WL_MAGIC)
            self.assertEqual(hdr.abi_version, 2)
            self.assertEqual(hdr.loader_id, 0x12345678)
            self.assertEqual(hdr.load_va, WL_LOAD_VA)
            self.assertEqual(hdr.entry_va, WL_LOAD_VA)
            self.assertEqual(syms["wl_patch_init"], WL_LOAD_VA)
            self.assertGreater(hdr.code_size, 0)
            self.assertGreaterEqual(hdr.data_size, 4)
            self.assertGreaterEqual(hdr.bss_size, 4)
            self.assertLessEqual(hdr.data_size + hdr.bss_size, WL_DATA_SAFE_LIMIT)
            self.assertEqual(hdr.feature_mask, 0x5)
            self.assertEqual(hdr.build_tag, "test-v2")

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
            self.assertIn("z52_lut_load_slot", syms)


def _make_valid_v2_manifest_dict() -> dict[str, object]:
    """Synthesize a clean, valid v2 structured loader_manifest.json dict for host pairing tests."""
    pre_sha, pre_crc = compute_loader_abi_hash(b"synthetic-loader-v2")
    loader_id = 1 if pre_crc == 0 else pre_crc
    syms: dict[str, str] = {}
    va = CAVE_CODE_START
    for sname in REQUIRED_LOADER_SYMBOLS:
        syms[sname] = hex(va)
        va += 0x40
    for slot in LOADER_HOOK_SLOTS:
        syms[slot.tramp_sym] = hex(va)
        va += 0x40
    return {
        "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
        "target": LOADER_TARGET,
        "abi_version": LOADER_ABI_VERSION,
        "api_size": LOADER_API_STRUCT_SIZE,
        "loader_id": f"{loader_id:#010x}",
        "loader_hash": pre_sha,
        "pre_backfill_sha256": pre_sha,
        "pre_backfill_crc32": f"{pre_crc:#010x}",
        "post_backfill_main_sha256": None,
        "slot_count": len(LOADER_HOOK_SLOTS),
        "max_slots": LOADER_MAX_SLOTS,
        "physical_site_count": len(LOADER_CALL_SITES),
        "slot_valid_mask": f"{LOADER_VALID_SLOT_MASK:#018x}",
        "before_only_mask": f"{LOADER_BEFORE_ONLY_MASK:#018x}",
        "load_va": f"{WL_LOAD_VA:#010x}",
        "code_max": f"{WL_CODE_MAX:#x}",
        "data_va": f"{WL_DATA_VA:#012x}",
        "data_max": f"{WL_DATA_MAX:#x}",
        "state_ram_va": f"{STATE_RAM_VA:#012x}",
        "loader_ram_va": f"{LOADER_RAM_VA:#012x}",
        "slots": [s.to_manifest_dict() for s in LOADER_HOOK_SLOTS],
        "symbols": syms,
    }


class TestH1AndV2ManifestPairingAndAtomicPublish(unittest.TestCase):
    """H1 + Loader v2: Strict pre-build structured manifest pairing checks, v1/v2 rejection, and atomic publish."""

    def _write_doc(self, td: str, doc: dict[str, object], name: str = "loader_manifest.json") -> Path:
        p = Path(td) / name
        p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return p

    def test_valid_v2_structured_manifest_and_v1_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            doc_v2 = _make_valid_v2_manifest_dict()
            p_v2 = self._write_doc(td, doc_v2, "v2.json")
            res = verify_loader_manifest(p_v2, required_slots=["jpeg_kick_0", "og_cls", "tdec_e_rel", "settings_save"])
            self.assertEqual(res.schema_version, 2)
            self.assertEqual(res.abi_version, 2)
            self.assertEqual(res.api_size, LOADER_API_STRUCT_SIZE)
            self.assertEqual(res.slot_count, 38)
            self.assertEqual(res.slot_valid_mask, LOADER_VALID_SLOT_MASK)
            self.assertEqual(res.baseline_source, "manifest_only")

            # Mutated call_va inside v2 structured slot site must be rejected
            doc_bad_va = json.loads(p_v2.read_text(encoding="utf-8"))
            doc_bad_va["slots"][0]["sites"][0]["call_va"] = "0x40000000"
            p_bad_va = self._write_doc(td, doc_bad_va, "bad_va.json")
            with self.assertRaisesRegex(ValueError, "call_va mismatch"):
                verify_loader_manifest(p_bad_va)

            # Mutated slot_valid_mask must be rejected
            doc_bad_mask = json.loads(p_v2.read_text(encoding="utf-8"))
            doc_bad_mask["slot_valid_mask"] = hex(LOADER_VALID_SLOT_MASK | (1 << 63))
            p_bad_mask = self._write_doc(td, doc_bad_mask, "bad_mask.json")
            with self.assertRaisesRegex(ValueError, "slot_valid_mask mismatch"):
                verify_loader_manifest(p_bad_mask)

            # Mutated api_size must be rejected
            doc_bad_api = json.loads(p_v2.read_text(encoding="utf-8"))
            doc_bad_api["api_size"] = 128
            p_bad_api = self._write_doc(td, doc_bad_api, "bad_api.json")
            with self.assertRaisesRegex(ValueError, "api_size mismatch"):
                verify_loader_manifest(p_bad_api)

            # Mutated b_cond_skip orig_insn must be rejected
            doc_bad_insn = json.loads(p_v2.read_text(encoding="utf-8"))
            tdec_entry = next(s for s in doc_bad_insn["slots"] if s["name"] == "tdec_e_rel")
            tdec_entry["orig_insn"] = "0xf94362e1"
            p_bad_insn = self._write_doc(td, doc_bad_insn, "bad_insn.json")
            with self.assertRaisesRegex(ValueError, "orig_insn mismatch"):
                verify_loader_manifest(p_bad_insn)

            # Real stale v1 manifests on disk (read-only!) MUST be rejected cleanly by v2
            for v1_path in (
                ROOT / "build" / "loader" / "loader_manifest.json",
                ROOT / "build" / "nraw-safe" / "loader" / "loader_manifest.json",
            ):
                if v1_path.is_file():
                    with self.assertRaisesRegex(ValueError, "ABI version mismatch"):
                        verify_loader_manifest(v1_path)

    def test_reject_missing_and_invalid_loader_id_and_abi_and_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "not found"):
                verify_loader_manifest(Path(td) / "does_not_exist.json")

            for bad_id in ("0x0", "0x00000000", 0, None, True, "not-a-hex", 0x1_0000_0000):
                doc = _make_valid_v2_manifest_dict()
                doc["loader_id"] = bad_id  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaises(ValueError, msg=f"Should reject loader_id={bad_id!r}"):
                    verify_loader_manifest(p)

            for bad_abi in (0, 1, 3, True, "2"):
                doc = _make_valid_v2_manifest_dict()
                doc["abi_version"] = bad_abi  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, "ABI|abi_version"):
                    verify_loader_manifest(p)

            for bad_target in ("z63", "z52_c110", "", 123):
                doc = _make_valid_v2_manifest_dict()
                doc["target"] = bad_target  # type: ignore[assignment]
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, "target mismatch"):
                    verify_loader_manifest(p)

    def test_reject_slot_count_reordered_duplicate_and_unknown_slots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Truncated slots count mismatch
            doc_trunc = _make_valid_v2_manifest_dict()
            doc_trunc["slots"] = list(doc_trunc["slots"])[:31]  # type: ignore[arg-type]
            doc_trunc["slot_count"] = 31
            p_trunc = self._write_doc(td, doc_trunc, "s31.json")
            with self.assertRaisesRegex(ValueError, "slot_count mismatch"):
                verify_loader_manifest(p_trunc)

            # 2. Same 38 slots, reordered -> MUST fail both verify & check_reflash
            doc_reord = _make_valid_v2_manifest_dict()
            slots = list(doc_reord["slots"])  # type: ignore[arg-type]
            slots[0], slots[1] = slots[1], slots[0]
            doc_reord["slots"] = slots
            p_reord = self._write_doc(td, doc_reord, "reord.json")
            with self.assertRaisesRegex(ValueError, "order mismatch at index #0"):
                verify_loader_manifest(p_reord)
            needed, banner = check_loader_reflash_needed(p_reord, str(doc_reord["pre_backfill_sha256"]))
            self.assertTrue(needed)
            self.assertIn("order mismatch", banner)

            # 3. Duplicate slot
            doc_dup = _make_valid_v2_manifest_dict()
            slots = list(doc_dup["slots"])  # type: ignore[arg-type]
            slots[-1] = slots[0]
            doc_dup["slots"] = slots
            p_dup = self._write_doc(td, doc_dup, "dup.json")
            with self.assertRaisesRegex(ValueError, "duplicate hook slot"):
                verify_loader_manifest(p_dup)

            # 4. Unknown slot
            doc_unk = _make_valid_v2_manifest_dict()
            slots = [dict(s) for s in doc_unk["slots"]]  # type: ignore[union-attr]
            slots[-1]["name"] = "totally_unknown_slot"
            doc_unk["slots"] = slots
            p_unk = self._write_doc(td, doc_unk, "unk.json")
            with self.assertRaisesRegex(ValueError, "unknown hook slot"):
                verify_loader_manifest(p_unk)

    def test_reject_missing_zero_out_of_range_and_tampered_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            doc_miss = _make_valid_v2_manifest_dict()
            del doc_miss["symbols"]["z52_fs_read_file"]  # type: ignore[index]
            p_miss = self._write_doc(td, doc_miss, "miss_sym.json")
            with self.assertRaisesRegex(ValueError, "missing required exported symbol.*z52_fs_read_file"):
                verify_loader_manifest(p_miss)

            doc_tramp = _make_valid_v2_manifest_dict()
            del doc_tramp["symbols"]["z52_tramp_tdec_e_rel"]  # type: ignore[index]
            p_tramp = self._write_doc(td, doc_tramp, "miss_tramp.json")
            with self.assertRaisesRegex(ValueError, "missing required exported symbol.*z52_tramp_tdec_e_rel"):
                verify_loader_manifest(p_tramp)

            doc_zero = _make_valid_v2_manifest_dict()
            doc_zero["symbols"]["z52_is_armed"] = "0x0"  # type: ignore[index]
            p_zero = self._write_doc(td, doc_zero, "zero_sym.json")
            with self.assertRaisesRegex(ValueError, "invalid/unaligned"):
                verify_loader_manifest(p_zero)

            for bad_va in (CAVE_CODE_START - 4, WL_LOAD_VA, 0x0A165F0000, 0xDEADBEE0):
                doc_oob = _make_valid_v2_manifest_dict()
                doc_oob["symbols"]["z52_is_armed"] = hex(bad_va)  # type: ignore[index]
                p_oob = self._write_doc(td, doc_oob, "oob_sym.json")
                with self.assertRaisesRegex(ValueError, "outside resident loader cave"):
                    verify_loader_manifest(p_oob)

            doc_fw = _make_valid_v2_manifest_dict()
            doc_fw["symbols"]["fw_save_settings"] = hex(FW_FUNCS["fw_save_settings"] + 4)  # type: ignore[index]
            p_fw = self._write_doc(td, doc_fw, "tampered_fw.json")
            with self.assertRaisesRegex(ValueError, "tampered"):
                verify_loader_manifest(p_fw)

    def test_reject_out_of_bounds_load_addr_max_size_data_and_state_ram(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cases = [
                ("load_va", hex(WL_LOAD_VA + 0x1000), "load_va/load_addr out of bounds"),
                ("code_max", "0x0", "code_max/max_size out of bounds"),
                ("code_max", hex(WL_CODE_MAX + 4), "code_max/max_size out of bounds"),
                ("data_va", hex(WL_DATA_VA + 0x1000), "data_va out of bounds"),
                ("data_max", "0x0", "data_max out of bounds"),
                ("data_max", hex(WL_DATA_MAX + 4), "data_max out of bounds"),
                ("state_ram_va", hex(STATE_RAM_VA + 0x1000), "state_ram_va out of bounds"),
            ]
            for key, bad_val, pattern in cases:
                doc = _make_valid_v2_manifest_dict()
                doc[key] = bad_val
                p = self._write_doc(td, doc)
                with self.assertRaisesRegex(ValueError, pattern, msg=f"Should reject {key}={bad_val}"):
                    verify_loader_manifest(p)

            doc_tight = _make_valid_v2_manifest_dict()
            doc_tight["code_max"] = "0x100"
            p_tight = self._write_doc(td, doc_tight, "tight.json")
            m_tight = verify_loader_manifest(p_tight)

            raw_zero_id = pack_wl_patch(b"\xC0\x03\x5F\xD6" * 4, entry_va=WL_LOAD_VA, loader_id=0)
            with self.assertRaisesRegex(ValueError, "non-zero"):
                verify_wl_patch_against_manifest(raw_zero_id, m_tight)

            raw_too_big = pack_wl_patch(
                b"\xC0\x03\x5F\xD6" * 64,
                entry_va=WL_LOAD_VA,
                loader_id=m_tight.loader_id,
            )
            with self.assertRaisesRegex(ValueError, "exceeds"):
                verify_wl_patch_against_manifest(raw_too_big, m_tight)

    @unittest.skipUnless(
        STOCK_MAIN_BI.is_file() and shutil.which("clang"),
        "stock MAIN and clang required for CLI end-to-end Loader v2 tests",
    )
    def test_cli_v2_loader_build_deterministic_pairing_and_atomic_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            loader_out = td_p / "loader"
            res_loader = subprocess.run(
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-loader", "--out-dir", str(loader_out)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_loader.returncode, 0, res_loader.stderr + res_loader.stdout)
            built_manifest = loader_out / "loader_manifest.json"
            built_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            self.assertEqual(built_doc["schema_version"], 2)
            self.assertEqual(built_doc["abi_version"], 2)
            self.assertEqual(built_doc["api_size"], LOADER_API_STRUCT_SIZE)
            self.assertEqual(built_doc["target"], LOADER_TARGET)
            self.assertEqual(built_doc["slot_count"], 38)
            self.assertEqual(built_doc["physical_site_count"], 73)
            self.assertEqual(int(built_doc["slot_valid_mask"], 16), LOADER_VALID_SLOT_MASK)
            self.assertNotEqual(int(built_doc["loader_id"], 16), 0)
            self.assertEqual(
                built_doc["post_backfill_main_sha256"],
                hashlib.sha256((loader_out / "eg2270_loader.bi").read_bytes()).hexdigest(),
            )
            # Re-running check_loader_reflash_needed with same hash reports no reflash needed
            needed, banner = check_loader_reflash_needed(built_manifest, built_doc["pre_backfill_sha256"])
            self.assertFalse(needed, banner)

            # Companion tamper check: corrupting a trampoline symbol fails companion verification
            tampered_dir = td_p / "loader_tampered"
            tampered_dir.mkdir()
            shutil.copy2(loader_out / "eg2270_loader.bi", tampered_dir / "eg2270_loader.bi")
            tampered_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tampered_doc["symbols"]["z52_tramp_tdec_e_rel"] = hex(
                int(tampered_doc["symbols"]["z52_tramp_tdec_e_rel"], 16) + 4
            )
            tampered_manifest = tampered_dir / "loader_manifest.json"
            tampered_manifest.write_text(json.dumps(tampered_doc, indent=2), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Companion loader MAIN slot 'tdec_e_rel'"):
                verify_loader_manifest(tampered_manifest)

            # Two clean --build-patch builds produce byte-for-byte identical WL.PATCH (46 hooks, 0 data/bss)
            sd_a = td_p / "sd_a"
            sd_b = td_p / "sd_b"
            for out_sd in (sd_a, sd_b):
                res_p = subprocess.run(
                    [
                        sys.executable, "-B", str(ROOT / "patch.py"),
                        "--build-patch", "--preset", "full",
                        "--loader-manifest", str(built_manifest),
                        "--out-dir", str(out_sd),
                    ],
                    capture_output=True, text=True,
                )
                self.assertEqual(res_p.returncode, 0, res_p.stderr + res_p.stdout)

            patch_a = (sd_a / "Z52" / "WL.PATCH").read_bytes()
            patch_b = (sd_b / "Z52" / "WL.PATCH").read_bytes()
            self.assertEqual(patch_a, patch_b)
            pm_a = json.loads((sd_a / "patch_manifest.json").read_text(encoding="utf-8"))
            pm_b = json.loads((sd_b / "patch_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(pm_a, pm_b)
            self.assertEqual(pm_a["header"]["abi_version"], 2)
            self.assertEqual(pm_a["header"]["loader_id"], built_doc["loader_id"])
            self.assertEqual(pm_a["header"]["data_size"], 0)
            self.assertEqual(pm_a["header"]["bss_size"], 0)
            self.assertEqual(len(pm_a["hooks"]), 46)
            self.assertTrue(pm_a["pairing"]["verified_against_loader_main"])

            # Failed rebuilds MUST preserve pre-existing valid WL.PATCH & patch_manifest.json byte-for-byte
            orig_patch = patch_a
            orig_pm = (sd_a / "patch_manifest.json").read_bytes()
            bad_manifest = td_p / "bad_manifest.json"
            bad_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            bad_doc["loader_id"] = "0x0"
            bad_manifest.write_text(json.dumps(bad_doc, indent=2), encoding="utf-8")

            tight_manifest = td_p / "tight_manifest.json"
            tight_doc = json.loads(built_manifest.read_text(encoding="utf-8"))
            tight_doc["code_max"] = "0x100"
            tight_manifest.write_text(json.dumps(tight_doc, indent=2), encoding="utf-8")

            for bad_cmd in (
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(bad_manifest), "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(tampered_manifest), "--out-dir", str(sd_a)],
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full", "--loader-manifest", str(tight_manifest), "--out-dir", str(sd_a)],
            ):
                r = subprocess.run(bad_cmd, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual((sd_a / "Z52" / "WL.PATCH").read_bytes(), orig_patch)
                self.assertEqual((sd_a / "patch_manifest.json").read_bytes(), orig_pm)

            fresh_out = td_p / "never_created"
            r_fresh = subprocess.run(
                [sys.executable, "-B", str(ROOT / "patch.py"), "--build-patch", "--preset", "full",
                 "--loader-manifest", str(bad_manifest), "--out-dir", str(fresh_out)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(r_fresh.returncode, 0)
            self.assertFalse(fresh_out.exists())


@unittest.skipUnless(_HAS_UNICORN and shutil.which("clang"), "Unicorn 2.1.4 and clang required for AArch64 emulation tests")
class TestLoaderV2UnicornExecution(unittest.TestCase):
    """Real AArch64 Unicorn execution tests for b_cond_skip (dynamic & static) and Loader v2 runtime."""

    def _enable_fp(self, mu: object) -> None:
        # Enable FP/SIMD (CPACR_EL1.FPEN = 0b11) so q0..q8 instructions execute in EL1
        mu.reg_write(uc_arm64.UC_ARM64_REG_CPACR_EL1, 3 << 20)

    def _build_loader_test_blob(self, td_p: Path, extra_c: str, *, loader_id: int = 0xCAFE1234) -> tuple[bytes, dict[str, int]]:
        generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
        tramps_c = generate_loader_tramps_source(td_p / "z52_loader_tramps_gen.c")
        stubs_c = td_p / "stubs.c"
        stubs_c.write_text(
            '#include "z52_loader.h"\n'
            '#include "z52_fs.h"\n'
            '#include "z52_persist.h"\n'
            '#include "z52_osd.h"\n'
            "/* Minimal pure-RO stubs for Unicorn execution */\n"
            "int z52_fs_is_mounted(void) { return 1; }\n"
            "int32_t z52_fs_mkdir(const char *p, char d) { (void)p; (void)d; return 0; }\n"
            "int32_t z52_fs_write_file(const char *p, const void *s, uint32_t l, char d) { (void)p; (void)s; (void)l; (void)d; return 0; }\n"
            "void z52_fs_dcache_clean(const void *b, uint32_t l) { (void)b; (void)l; }\n"
            "void z52_fs_dcache_inv(void *b, uint32_t l) { (void)b; (void)l; }\n"
            "uint32_t z52_persist_get_field(uint32_t s, uint32_t m, uint32_t d) { (void)s; (void)m; return d; }\n"
            "void z52_persist_set_field(uint32_t s, uint32_t m, uint32_t v) { (void)s; (void)m; (void)v; }\n"
            "int z52_osd_acquire(z52_osd_surface_t *o, uint32_t w, uint32_t h) { (void)o; (void)w; (void)h; return 0; }\n"
            "void z52_osd_fill_box(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h, z52_yuva_t f, z52_yuva_t b) { (void)s;(void)x;(void)y;(void)w;(void)h;(void)f;(void)b; }\n"
            "void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x, uint32_t y, uint32_t w, uint32_t h) { (void)s;(void)x;(void)y;(void)w;(void)h; }\n"
            "void z52_osd_draw_text_2x(const z52_osd_surface_t *s, uint32_t x, uint32_t y, const char *t, z52_yuva_t c) { (void)s;(void)x;(void)y;(void)t;(void)c; }\n"
            + extra_c,
            encoding="utf-8",
        )
        blob, syms, _ = compile_and_link(
            [RUNTIME_DIR / "z52_loader.c", tramps_c, stubs_c],
            CAVE_CODE_START,
            WL_LOAD_VA,
            external_symbols=FW_FUNCS,
            include_dirs=[td_p, RUNTIME_DIR, FW_DIR],
            extra_flags=[f"-DZ52_LOADER_ID_VALUE={loader_id:#010x}u"],
        )
        return blob, syms

    def test_unicorn_dynamic_b_cond_skip_p1_p5_all_paths_and_reg_nzcv_preservation(self) -> None:
        # Scratch state page in Unicorn at 0x0A16600000 for subscriber observation & control
        test_ram = 0x0A16600000
        # Scratch R struct at 0x0A16601000 with [R + 0x6c0] = 0xDEADBEEF12345678
        fake_r = 0x0A16601000
        expected_e = 0xDEADBEEF12345678

        extra_c = f"""
        int z52_fs_exists(const char *p) {{ (void)p; return 0; }}
        int32_t z52_fs_read_file(const char *p, void *d, uint32_t m, uint32_t *o, char *dr) {{
            (void)p;(void)d;(void)m;(void)o;(void)dr; return -1;
        }}
        /* Control block at {test_ram:#x}:
         *  +0x00: u64 want_skip (0 or 1)
         *  +0x08: u64 cb1_hits
         *  +0x10: u64 cb2_hits
         *  +0x18: u64 seen_reg_ptr (x23 for P1, x19 for P5)
         *  +0x20: u64 seen_nzcv
         *  +0x28: u64 order_log (shift-in 1 then 2)
         */
        void test_cb1_p1(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[1]++;
            t[3] = regs[23];
            t[4] = regs[29];
            t[5] = (t[5] << 4) | 1ULL;
        }}
        void test_cb2_p1(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[2]++;
            t[5] = (t[5] << 4) | 2ULL;
            if (t[0] != 0ULL) regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        }}
        void test_cb_p5(uint64_t *regs) {{
            volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;
            t[1]++;
            t[3] = regs[19];
            t[4] = regs[29];
            if (t[0] != 0ULL) regs[Z52_COND_SKIP_REG_IDX] = 1ULL;
        }}
        """
        with tempfile.TemporaryDirectory() as td:
            blob, syms = self._build_loader_test_blob(Path(td), extra_c)

        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        self._enable_fp(mu)
        # Map loader cave (0x408D4000..0x40900000), ROM stop targets (0x40E70000..0x40E80000),
        # loader RAM (0x0A165FF000..0x0A16604000), and stack (0x0A16700000..0x0A16710000)
        mu.mem_map(CAVE_CODE_START, 0x30000)
        mu.mem_write(CAVE_CODE_START, blob)
        mu.mem_map(0x40E70000, 0x10000)
        mu.mem_map(LOADER_RAM_VA, 0x10000)
        stack_base = 0x0A16700000
        stack_top = stack_base + 0x8000
        mu.mem_map(stack_base, 0x10000)

        # Write fake E pointer at [fake_r + 0x6c0]
        mu.mem_write(fake_r + 0x6C0, struct.pack("<Q", expected_e))

        gpr_ids = [getattr(uc_arm64, f"UC_ARM64_REG_X{i}") for i in range(29)] + [
            uc_arm64.UC_ARM64_REG_X29,
            uc_arm64.UC_ARM64_REG_X30,
        ]
        q_ids = [getattr(uc_arm64, f"UC_ARM64_REG_Q{i}") for i in range(9)]

        def run_case(
            tramp_va: int,
            ft_va: int,
            skip_va: int,
            base_reg_idx: int,
            loaded: int,
            cbs: list[int],
            want_skip: int,
        ) -> tuple[int, int]:
            # Reset loader RAM + test RAM
            mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
            mu.mem_write(test_ram, bytes(0x100))
            mu.mem_write(test_ram, struct.pack("<Q", want_skip))
            # Initialize loader state header (magic="Z52D", abi=2, loaded=loaded)
            mu.mem_write(LOADER_RAM_VA + 0x00, struct.pack("<III", 0x5A353244, 2, loaded))
            slot_id = 30 if base_reg_idx == 23 else 31
            # Populate hooks[slot_id][0][0..len(cbs)-1] and hook_counts[slot_id][0]
            hooks_off = 0x0C0 + slot_id * 2 * 3 * 8
            for idx, cb_va in enumerate(cbs):
                mu.mem_write(LOADER_RAM_VA + hooks_off + idx * 8, struct.pack("<Q", cb_va))
            mu.mem_write(LOADER_RAM_VA + 0xCC0 + slot_id * 2, bytes([len(cbs)]))

            # Seed deterministic values in ALL x0..x30, q0..q8, SP, and NZCV (N=1, Z=0, C=1, V=1 -> 0xB0000000)
            init_gprs: dict[int, int] = {}
            for i in range(31):
                val = 0x1000_0000_0000_0000 + i * 0x1111_2222_3333
                if i == base_reg_idx:
                    val = fake_r
                init_gprs[i] = val
                mu.reg_write(gpr_ids[i], val)
            init_qs: dict[int, int] = {}
            for i in range(9):
                qval = (0xA0 + i) | ((0xB0 + i) << 64)
                init_qs[i] = qval
                mu.reg_write(q_ids[i], qval)
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_top)
            init_nzcv = 0xB0000000  # N=1, Z=0, C=1, V=1
            mu.reg_write(uc_arm64.UC_ARM64_REG_NZCV, init_nzcv)

            # Stop as soon as PC hits either ft_va or skip_va
            end_pc = [0]

            def stop_hook(uc_inst: object, address: int, size: int, user_data: object) -> None:
                if address in (ft_va, skip_va):
                    end_pc[0] = address
                    uc_inst.emu_stop()

            h = mu.hook_add(unicorn.UC_HOOK_CODE, stop_hook, begin=0x40E70000, end=0x40E80000)
            try:
                mu.emu_start(tramp_va, 0x40E80000, count=2000)
            finally:
                mu.hook_del(h)

            # Verify SP, NZCV, q0..q8, and all GPRs x1..x30 are 100% preserved!
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_SP), stack_top)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_NZCV) & 0xF0000000, init_nzcv)
            for i in range(1, 31):
                self.assertEqual(mu.reg_read(gpr_ids[i]), init_gprs[i], f"x{i} clobbered!")
            for i in range(9):
                self.assertEqual(mu.reg_read(q_ids[i]), init_qs[i], f"q{i} clobbered!")
            return end_pc[0], mu.reg_read(uc_arm64.UC_ARM64_REG_X0)

        p1_tramp = syms["z52_tramp_tdec_e_rel"]
        p1_ft, p1_sk = 0x40E765E0, 0x40E765E8
        # Case 1: P1 loaded=0 fast passthrough -> executes orig_insn (loads E into x0) & lands at fallthrough_va
        pc, x0 = run_case(p1_tramp, p1_ft, p1_sk, 23, loaded=0, cbs=[syms["test_cb1_p1"]], want_skip=1)
        self.assertEqual(pc, p1_ft)
        self.assertEqual(x0, expected_e)
        self.assertEqual(struct.unpack("<Q", mu.mem_read(test_ram + 8, 8))[0], 0)

        # Case 2: P1 loaded=1, before_count=0 fast passthrough
        pc, x0 = run_case(p1_tramp, p1_ft, p1_sk, 23, loaded=1, cbs=[], want_skip=1)
        self.assertEqual(pc, p1_ft)
        self.assertEqual(x0, expected_e)

        # Case 3: P1 loaded=1, 2 subscribers, skip=0 -> runs cb1 then cb2, executes orig_insn, lands at fallthrough_va
        pc, x0 = run_case(p1_tramp, p1_ft, p1_sk, 23, loaded=1, cbs=[syms["test_cb1_p1"], syms["test_cb2_p1"]], want_skip=0)
        self.assertEqual(pc, p1_ft)
        self.assertEqual(x0, expected_e)
        _, h1, h2, seen_r, seen_nzcv, order = struct.unpack("<6Q", mu.mem_read(test_ram, 48))
        self.assertEqual((h1, h2, seen_r, seen_nzcv & 0xF0000000, order), (1, 1, fake_r, 0xB0000000, 0x12))

        # Case 4: P1 loaded=1, 2 subscribers, skip=1 -> runs cb1 then cb2, SKIPS orig_insn (x0 untouched!), lands at skip_va
        pc, x0 = run_case(p1_tramp, p1_ft, p1_sk, 23, loaded=1, cbs=[syms["test_cb1_p1"], syms["test_cb2_p1"]], want_skip=1)
        self.assertEqual(pc, p1_sk)
        self.assertEqual(x0, 0x1000_0000_0000_0000)  # original x0 untouched since ldr was skipped!

        # Case 5 & 6: P5 (frame_dtor_e, slot 31, base x19) skip=0 and skip=1
        p5_tramp = syms["z52_tramp_frame_dtor_e"]
        p5_ft, p5_sk = 0x40E719F4, 0x40E71A00
        pc, x0 = run_case(p5_tramp, p5_ft, p5_sk, 19, loaded=1, cbs=[syms["test_cb_p5"]], want_skip=0)
        self.assertEqual(pc, p5_ft)
        self.assertEqual(x0, expected_e)
        pc, x0 = run_case(p5_tramp, p5_ft, p5_sk, 19, loaded=1, cbs=[syms["test_cb_p5"]], want_skip=1)
        self.assertEqual(pc, p5_sk)
        self.assertEqual(x0, 0x1000_0000_0000_0000)

    def test_unicorn_static_b_cond_skip_both_paths_and_reg_nzcv_preservation(self) -> None:
        test_ram = 0x0A16600000
        fake_r = 0x0A16601000
        expected_e = 0xCAFEBABE87654321
        specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "static_cb", stage="before", kind="b_cond_skip",
                     skip_va=0x40E765E8, orig_insn=0xF94362E0),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            hooks_c = td_p / "z52_hooks.c"
            recs = generate_hooks_source(specs, hooks_c)
            rec = recs[0]
            cb_c = td_p / "cb.c"
            cb_c.write_text(
                f"#include <stdint.h>\n"
                f"void static_cb(uint64_t *regs) {{\n"
                f"    volatile uint64_t *t = (volatile uint64_t *)(uintptr_t){test_ram:#x}ULL;\n"
                f"    t[1] = regs[23];\n"
                f"    if (t[0] != 0ULL) regs[30] = 1ULL;\n"
                f"}}\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, cb_c],
                CAVE_CODE_START,
                WL_LOAD_VA,
                external_symbols={rec["orig_sym"]: rec["orig_callee"], rec["skip_sym"]: rec["skip_va"]},
            )

        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        self._enable_fp(mu)
        mu.mem_map(CAVE_CODE_START, 0x20000)
        mu.mem_write(CAVE_CODE_START, blob)
        mu.mem_map(0x40E70000, 0x10000)
        mu.mem_map(test_ram, 0x10000)
        stack_base = 0x0A16700000
        mu.mem_map(stack_base, 0x10000)
        mu.mem_write(fake_r + 0x6C0, struct.pack("<Q", expected_e))

        for want_skip, exp_pc, exp_x0 in (
            (0, 0x40E765E0, expected_e),
            (1, 0x40E765E8, 0x123456789ABCDEF0),
        ):
            mu.mem_write(test_ram, struct.pack("<QQ", want_skip, 0))
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x8000)
            mu.reg_write(uc_arm64.UC_ARM64_REG_X0, 0x123456789ABCDEF0)
            mu.reg_write(uc_arm64.UC_ARM64_REG_X23, fake_r)
            mu.reg_write(uc_arm64.UC_ARM64_REG_NZCV, 0x50000000)  # N=0, Z=1, C=0, V=1
            end_pc = [0]

            def stop_cb(u: object, addr: int, sz: int, ud: object) -> None:
                if addr in (0x40E765E0, 0x40E765E8):
                    end_pc[0] = addr
                    u.emu_stop()

            h = mu.hook_add(unicorn.UC_HOOK_CODE, stop_cb, begin=0x40E70000, end=0x40E80000)
            try:
                mu.emu_start(syms[rec["trampoline_sym"]], 0x40E80000, count=2000)
            finally:
                mu.hook_del(h)

            self.assertEqual(end_pc[0], exp_pc)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X0), exp_x0)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_X23), fake_r)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_NZCV) & 0xF0000000, 0x50000000)
            self.assertEqual(mu.reg_read(uc_arm64.UC_ARM64_REG_SP), stack_base + 0x8000)
            self.assertEqual(struct.unpack("<Q", mu.mem_read(test_ram + 8, 8))[0], fake_r)

    def test_unicorn_register_hook_sparse_holes_before_only_and_init_rollback(self) -> None:
        # Mock SD file buffer at 0x0A16602000; size at 0x0A16601000
        mock_sz_va = 0x0A16601000
        mock_buf_va = 0x0A16602000
        loader_id = 0xCAFE1234

        extra_c = f"""
        int z52_fs_exists(const char *p) {{
            if (p[4] == 'W' && p[5] == 'L' && p[6] == '.' && p[7] == 'P') return 1;
            return 0;
        }}
        int32_t z52_fs_read_file(const char *p, void *dst, uint32_t max_len, uint32_t *out_len, char *out_drive) {{
            (void)p;
            uint32_t n = *(volatile uint32_t *)(uintptr_t){mock_sz_va:#x}ULL;
            if (n > max_len) return -3;
            const uint8_t *src = (const uint8_t *)(uintptr_t){mock_buf_va:#x}ULL;
            uint8_t *d = (uint8_t *)dst;
            for (uint32_t i = 0; i < n; i++) d[i] = src[i];
            if (out_len) *out_len = n;
            if (out_drive) *out_drive = 'Q';
            return 0;
        }}
        void dummy_cb(uint64_t *r) {{ (void)r; }}
        """
        with tempfile.TemporaryDirectory() as td:
            blob, syms = self._build_loader_test_blob(Path(td), extra_c, loader_id=loader_id)

        mu = unicorn.Uc(unicorn.UC_ARCH_ARM64, unicorn.UC_MODE_ARM)
        self._enable_fp(mu)
        mu.mem_map(CAVE_CODE_START, WL_LOAD_VA - CAVE_CODE_START)
        mu.mem_write(CAVE_CODE_START, blob)
        # Dual-view WL.PATCH memory: both VA_EXEC (0x40900000) and VA_RW (0x0A16300000) mapped!
        mu.mem_map(WL_LOAD_VA, 0x10000)
        mu.mem_map(WL_LOAD_VA + 0x09D5A00000, 0x10000)
        mu.mem_map(WL_DATA_VA, 0x10000)
        mu.mem_map(STATE_RAM_VA, 0x10000)
        mu.mem_map(0x0A16600000, 0x10000)
        stack_base = 0x0A16700000
        mu.mem_map(stack_base, 0x10000)
        # Keep VA_EXEC mirrored with VA_RW on writes to VA_RW (emulating dual-view alias)
        rw_base = WL_LOAD_VA + 0x09D5A00000

        def mirror_rw(uc_inst: object, access: int, addr: int, size: int, val: int, ud: object) -> None:
            exec_addr = addr - 0x09D5A00000
            mask = (1 << (size * 8)) - 1
            uc_inst.mem_write(exec_addr, (val & mask).to_bytes(size, "little"))

        mu.hook_add(unicorn.UC_HOOK_MEM_WRITE, mirror_rw, begin=rw_base, end=rw_base + 0x10000)

        sentinel_lr = WL_LOAD_VA - 0x10

        def call_fn(fn_va: int, *args: int) -> int:
            mu.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x8000)
            mu.reg_write(uc_arm64.UC_ARM64_REG_X30, sentinel_lr)
            for idx, a in enumerate(args):
                mu.reg_write(getattr(uc_arm64, f"UC_ARM64_REG_X{idx}"), a)
            mu.emu_start(fn_va, sentinel_lr, count=200000)
            val = mu.reg_read(uc_arm64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            return val - 0x100000000 if val >= 0x80000000 else val

        # 1. Test z52_loader_register_hook sparse ID, slot 62/63/64, before-only, and >3 subs enforcement
        mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
        reg_fn = syms["z52_loader_register_hook"]
        cb = syms["dummy_cb"]
        # Valid slot 62 (settings_save) before & after -> OK (0)
        self.assertEqual(call_fn(reg_fn, 62, 0, cb), 0)
        self.assertEqual(call_fn(reg_fn, 62, 1, cb), 0)
        # Unassigned sparse holes (3, 4, 29, 37, 63) -> REJECTED (-1)
        for hole in (3, 4, 29, 37, 63):
            self.assertEqual(call_fn(reg_fn, hole, 0, cb), -1, f"Hole slot {hole} must be rejected")
        # OOB slot 64 & 999 -> REJECTED (-1)
        self.assertEqual(call_fn(reg_fn, 64, 0, cb), -1)
        self.assertEqual(call_fn(reg_fn, 999, 0, cb), -1)
        # stage=after on b_tail_regs (26) and b_cond_skip (30, 31) -> REJECTED (-1), stage=before -> OK (0)
        for bo_slot in (26, 30, 31):
            self.assertEqual(call_fn(reg_fn, bo_slot, 1, cb), -1, f"after on before-only slot {bo_slot} must fail")
            self.assertEqual(call_fn(reg_fn, bo_slot, 0, cb), 0, f"before on slot {bo_slot} must succeed")
        # >3 subscribers on slot 0 stage 0 -> 4th rejected (-1)
        self.assertEqual(call_fn(reg_fn, 0, 0, cb), 0)
        self.assertEqual(call_fn(reg_fn, 0, 0, cb), 0)
        self.assertEqual(call_fn(reg_fn, 0, 0, cb), 0)
        self.assertEqual(call_fn(reg_fn, 0, 0, cb), -1)

        # 2. Test z52_loader_try_load strict ABI v1 rejection, loader_id==0 rejection, wrong loader_id rejection
        try_load = syms["z52_loader_try_load"]
        ret_code = b"\x00\x00\x80\x52\xC0\x03\x5F\xD6"  # mov w0, #0; ret

        def run_try_load(raw_patch: bytes) -> tuple[int, int, int, int]:
            mu.mem_write(LOADER_RAM_VA, bytes(0x1000))
            mu.mem_write(mock_sz_va, struct.pack("<I", len(raw_patch)))
            mu.mem_write(mock_buf_va, raw_patch)
            st = call_fn(try_load)
            loaded, tick_cnt, hook_cnt = struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x08, 4))[0], \
                struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x1C, 4))[0], \
                struct.unpack("<I", mu.mem_read(LOADER_RAM_VA + 0x20, 4))[0]
            return st, loaded, tick_cnt, hook_cnt

        # v1 patch rejected with Z52_LOADER_ST_BAD_ABI (0x05)
        st, loaded, _, _ = run_try_load(pack_wl_patch(ret_code, entry_va=WL_LOAD_VA, abi_version=1, loader_id=loader_id))
        self.assertEqual((st, loaded), (0x05, 0))
        # v2 patch with loader_id=0 rejected with Z52_LOADER_ST_BAD_ID (0x06)
        st, loaded, _, _ = run_try_load(pack_wl_patch(ret_code, entry_va=WL_LOAD_VA, abi_version=2, loader_id=0))
        self.assertEqual((st, loaded), (0x06, 0))
        # v2 patch with wrong loader_id rejected with Z52_LOADER_ST_BAD_ID (0x06)
        st, loaded, _, _ = run_try_load(pack_wl_patch(ret_code, entry_va=WL_LOAD_VA, abi_version=2, loader_id=0xDEADBEEF))
        self.assertEqual((st, loaded), (0x06, 0))

        # 3. Test init-failure atomic rollback: compile a real WL.PATCH that registers 1 tick + 2 hooks then returns -9!
        with tempfile.TemporaryDirectory() as td:
            fail_c = Path(td) / "fail_init.c"
            fail_c.write_text(
                '#include "z52_loader_api.h"\n'
                "static void t_fn(void) {}\n"
                "static void h_fn(uint64_t *r) { (void)r; }\n"
                '__attribute__((section(".text.entry")))\n'
                "int wl_patch_init(const z52_loader_api_t *api) {\n"
                "    if (api->register_tick(t_fn) != 0) return -1;\n"
                "    if (api->register_hook(0u, 0u, h_fn) != 0) return -2;\n"
                "    if (api->register_hook(62u, 0u, h_fn) != 0) return -3;\n"
                "    return -9;\n"
                "}\n",
                encoding="utf-8",
            )
            fail_patch, _, _ = build_wl_patch(
                [fail_c],
                include_dirs=[RUNTIME_DIR, FW_DIR],
                loader_id=loader_id,
            )
        st, loaded, tick_cnt, hook_cnt = run_try_load(fail_patch)
        self.assertEqual(st, 0x0E)  # Z52_LOADER_ST_INIT_FAIL
        self.assertEqual(loaded, 0)
        self.assertEqual(tick_cnt, 0)
        self.assertEqual(hook_cnt, 0)
        self.assertEqual(mu.mem_read(LOADER_RAM_VA + 0xCC0, 1)[0], 0)
        self.assertEqual(mu.mem_read(LOADER_RAM_VA + 0xCC0 + 62 * 2, 1)[0], 0)


if __name__ == "__main__":
    unittest.main()

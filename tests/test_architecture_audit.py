"""Comprehensive regression tests for Loader boundary, persistence, N-RAW safe save, and module isolation."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import ALL_FEATURES, PRESETS, resolve_features
from firmware.z52_c120.symbols import CAVE_CODE_START, FW_FUNCS, STATE_RAM_VA
from z52patch import PatchBuilder
from z52patch.builder import RamAllocator
from z52patch.linker import _parse_elf, compile_and_link
from z52patch.wl_patch import (
    LOADER_ABI_VERSION,
    LOADER_BEFORE_ONLY_MASK,
    LOADER_CALL_SITES,
    LOADER_HOOK_SLOTS,
    LOADER_MAX_SLOTS,
    LOADER_SLOT_BY_ID,
    LOADER_VALID_SLOT_MASK,
    WL_LOAD_VA,
    compute_loader_abi_hash,
    generate_loader_slots_header,
    generate_loader_tramps_source,
)

ROOT = Path(__file__).resolve().parent.parent
BASELINE_LOADER_DIR = ROOT / "build" / "nraw-safe" / "loader"
BASELINE_LOADER_MANIFEST = BASELINE_LOADER_DIR / "loader_manifest.json"
BASELINE_LOADER_BI = BASELINE_LOADER_DIR / "eg2270_loader.bi"
STOCK_MAIN_BI = ROOT / "unpacked_z52" / "eg2270_0120i0.bi"


class TestLoaderBoundary(unittest.TestCase):
    """Section 6A: Frozen Loader v2 boundary, ABI v2, 38 sparse logical / 73 physical sites, and FAT32 fallback."""

    def test_canonical_v2_38_logical_73_physical_slots_and_semantics(self) -> None:
        self.assertEqual(LOADER_ABI_VERSION, 2)
        self.assertEqual(LOADER_MAX_SLOTS, 64)
        self.assertEqual(len(LOADER_HOOK_SLOTS), 38)
        self.assertEqual(len(LOADER_CALL_SITES), 73)

        ids = [s.id for s in LOADER_HOOK_SLOTS]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), 38)
        self.assertEqual(LOADER_VALID_SLOT_MASK.bit_count(), 38)

        # Slot 19 must call stock og_plan_type_mov directly (no resident 6K fallback)
        slot19 = LOADER_SLOT_BY_ID[19]
        self.assertEqual(slot19.name, "og_plan_type_mov")
        self.assertEqual(slot19.mode, "single")
        self.assertEqual(slot19.orig_sym, "fw_og_plan_type_mov")
        self.assertEqual(slot19.sites[0].call_va, 0x4103BB48)
        self.assertEqual(slot19.sites[0].orig_callee, 0x4103E540)
        self.assertEqual(slot19.sites[0].kind, "b_call")

        # Slot 62 must be generic settings_save; slot 63 must remain an unassigned sparse hole
        slot62 = LOADER_SLOT_BY_ID[62]
        self.assertEqual(slot62.name, "settings_save")
        self.assertEqual(slot62.mode, "single")
        self.assertEqual(slot62.sites[0].call_va, 0x40FE6AB8)
        self.assertEqual(slot62.sites[0].orig_callee, 0x40D6F958)
        self.assertEqual(slot62.sites[0].kind, "bl")
        self.assertNotIn(63, LOADER_SLOT_BY_ID)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 63) & 1, 0)
        self.assertEqual((LOADER_VALID_SLOT_MASK >> 62) & 1, 1)

        # Verify all 9 shared existing slots keep exact minimum v1 IDs
        for exp_id, exp_name, exp_sites in (
            (2, "nraw_rate", 3),
            (6, "og_active", 3),
            (8, "og_coded", 2),
            (11, "og_reduced", 5),
            (16, "og_plan", 2),
            (20, "og_dims", 5),
            (28, "og_cls", 17),
            (45, "og_budget", 2),
            (47, "og_nraw_hdr", 2),
        ):
            s = LOADER_SLOT_BY_ID[exp_id]
            self.assertEqual(s.name, exp_name)
            self.assertEqual(s.mode, "shared")
            self.assertEqual(len(s.sites), exp_sites)

        # Verify 7 new verified still/precapture slots in sparse IDs 30..36 (10 physical sites)
        for exp_id, exp_name, exp_mode, exp_kind, exp_sites in (
            (30, "tdec_e_rel", "single", "cond_skip", 1),
            (31, "frame_dtor_e", "single", "cond_skip", 1),
            (32, "still_reserve", "single", "call", 1),
            (33, "file_prep", "shared", "call", 2),
            (34, "file_write", "shared", "call", 2),
            (35, "fe_be_handoff", "single", "call", 1),
            (36, "precap_submit", "shared", "call", 2),
        ):
            s = LOADER_SLOT_BY_ID[exp_id]
            self.assertEqual(s.name, exp_name)
            self.assertEqual(s.mode, exp_mode)
            self.assertEqual(s.tramp_kind, exp_kind)
            self.assertEqual(len(s.sites), exp_sites)

        # Verify before_only_mask covers exactly tail_regs (26, 27, 59, 60) + cond_skip (30, 31)
        expected_bom = (1 << 26) | (1 << 27) | (1 << 30) | (1 << 31) | (1 << 59) | (1 << 60)
        self.assertEqual(LOADER_BEFORE_ONLY_MASK, expected_bom)

        # Archived v1 baseline (nraw-safe) must remain untouched as historical v1 reference (strictly rejected by v2)
        if BASELINE_LOADER_MANIFEST.exists():
            doc = json.loads(BASELINE_LOADER_MANIFEST.read_text(encoding="utf-8"))
            self.assertEqual(doc["abi_version"], 1)
            self.assertEqual(doc["loader_id"], "0x2bad793d")

    def test_loader_contains_no_feature_policy_and_preserves_fat32_fallbacks(self) -> None:
        loader_c = (ROOT / "runtime" / "z52_loader.c").read_text(encoding="utf-8")
        # Resident loader must NOT contain feature implementations, resident 6K fallback, or RAW business logic
        for forbidden in (
            "z52_resident_movie_plan",
            "z52_og_settings_before",
            "z52_photo_lut",
            "z52_log_lut",
            "z52_false_color",
            "z52_shutter_sound",
            "raw_precapture",
            "FW_PROP_USER_QUAL",
            "FW_IMB_PID_HE_STRIP",
        ):
            self.assertNotIn(forbidden, loader_c)

        # Must preserve FAT32 8.3 short-name fallbacks for both WL.PATCH and WL.SKIP
        for required in (
            'Z52\\\\WL.PATCH',
            'Z52\\\\WL~1.PAT',
            'Z52\\\\WL.PAT',
            'Z52\\\\WL.SKIP',
            'Z52\\\\WL~1.SKI',
            'Z52\\\\WL.SKI',
            'Z52_LOADER_ST_NO_FILE',
            'Z52_LOADER_ST_SKIPPED',
            'Z52_LOADER_ST_BAD_ID',
            'Z52_LOADER_ST_BAD_ABI',
            'Z52_LOADER_ST_BAD_CRC',
            'Z52_LOADER_ST_INIT_FAIL',
            'Z52_LOADER_ST_OK',
            'Z52_LOADER_VALID_SLOT_MASK',
            'Z52_LOADER_BEFORE_ONLY_MASK',
            'loader_clear_registrations',
        ):
            self.assertIn(required, loader_c)

        # Dispatch hook must immediately return when loaded == 0
        self.assertIn("if (ram->st.magic != Z52_LOADER_MAGIC || ram->st.loaded == 0u)", loader_c)

    @unittest.skipUnless(shutil.which("clang"), "clang required")
    def test_rebuilt_v2_loader_deterministic_hash_id_and_pure_ro(self) -> None:
        blobs: list[bytes] = []
        ids: list[int] = []
        hashes: list[str] = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as td:
                gen_dir = Path(td)
                generate_loader_slots_header(gen_dir / "z52_loader_slots_gen.h")
                tramps_c = generate_loader_tramps_source(gen_dir / "z52_loader_tramps_gen.c")
                dispatch_c = gen_dir / "z52_dispatch.c"
                dispatch_c.write_text(
                    "/* Auto-generated resident loader tick bridge. */\n"
                    '#include "z52_loader.h"\n\n'
                    "void z52_modules_tick(void) {\n"
                    "    z52_loader_tick();\n"
                    "}\n",
                    encoding="utf-8",
                )
                sources = [
                    ROOT / "runtime" / "z52_gate.c",
                    ROOT / "runtime" / "z52_persist.c",
                    ROOT / "runtime" / "z52_fs.c",
                    ROOT / "runtime" / "z52_loader.c",
                    ROOT / "runtime" / "z52_osd.c",
                    ROOT / "runtime" / "z52_fwver.c",
                    tramps_c,
                    dispatch_c,
                ]
                blob_pre, syms, _relocs = compile_and_link(
                    sources,
                    CAVE_CODE_START,
                    WL_LOAD_VA,
                    entry="z52_gate_periodic_trampoline",
                    external_symbols=FW_FUNCS,
                    include_dirs=[gen_dir, ROOT / "runtime", ROOT / "firmware" / "z52_c120"],
                )
                loader_hash, pre_crc = compute_loader_abi_hash(blob_pre)
                loader_id = 1 if pre_crc == 0 else pre_crc
                blobs.append(blob_pre)
                ids.append(loader_id)
                hashes.append(loader_hash)
                for slot in LOADER_HOOK_SLOTS:
                    self.assertIn(slot.tramp_sym, syms)
        self.assertEqual(blobs[0], blobs[1])
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(hashes[0], hashes[1])
        self.assertNotEqual(ids[0], 0)


class TestPersistenceCrossModuleBehavior(unittest.TestCase):
    """Section 6B: Host C behavioral tests for Word 1/Word 2 persistence & legacy migration."""

    @unittest.skipUnless(shutil.which("clang") or shutil.which("cc"), "host C compiler required")
    def test_word2_first_init_legacy_migration_and_isolation(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

#include "z52_persist.h"

static uint32_t g_save_calls = 0u;
void fw_save_settings(void) { g_save_calls++; }

int z52_persist_read_raw(uint16_t *out_payload) {
    uint32_t w = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    return z52_persist_decode_word(w, out_payload);
}

static void wr32(uint64_t va, uint32_t v) { *(volatile uint32_t *)(uintptr_t)va = v; }
static uint32_t rd32(uint64_t va) { return *(volatile const uint32_t *)(uintptr_t)va; }

int main(void) {
    void *base = (void *)(uintptr_t)FW_MMU_SYS_PA_BASE;
    assert(mmap(base, 0x20000000, PROT_READ | PROT_WRITE,
                MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == base);

    /* 1. Word classification: EMPTY vs VALID vs CORRUPT */
    uint16_t p = 0u;
    assert(z52_persist_classify_word(0x0000005Au, &p) == Z52_PERSIST_WORD_EMPTY);
    uint32_t valid_w1 = z52_persist_encode_word(0x5Au, (uint16_t)(2u << Z52_PERSIST_LUT_SHIFT));
    assert(z52_persist_classify_word(valid_w1, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST_LUT_SHIFT) & Z52_PERSIST_LUT_MASK) == 2u);
    assert(z52_persist_classify_word(valid_w1 ^ (1u << 24), &p) == Z52_PERSIST_WORD_CORRUPT);
    assert(z52_persist_classify_word(valid_w1 ^ (1u << 21), &p) == Z52_PERSIST_WORD_CORRUPT);

    /* 2. Word 2 empty + Word 1 has legacy Photo LUT = 2 (Kodak Warm).
     *    Video Log LUT writes Slot 3 FIRST -> Word 2 must preserve Photo LUT = 2 AND stock low byte! */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0x000000C3u); /* factory-empty with stock low byte 0xC3 */
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, 3u);
    uint32_t w2 = rd32(FW_PERSIST_WORD2_VA);
    assert((w2 & 0xFFu) == 0xC3u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 2u);
    assert(((p >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK) == 3u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0u);

    /* 3. Word 2 empty + Word 1 has legacy Photo LUT = 3 (B&W High).
     *    N-RAW initializes Word 2 via z52_persist2_update_word -> preserves Photo LUT = 3! */
    uint32_t w1_bw = z52_persist_encode_word(0x11u, (uint16_t)((3u << Z52_PERSIST_LUT_SHIFT) | (3u << Z52_PERSIST_OPENGATE_SHIFT)));
    uint32_t w2_nraw = z52_persist2_update_word(0x0000007Eu, w1_bw, Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x13u);
    assert((w2_nraw & 0xFFu) == 0x7Eu);
    assert(z52_persist_classify_word(w2_nraw, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 3u);
    assert(((p >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK) == 0u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0x13u);

    /* 4. Explicit Photo LUT = OFF (0) into Word 2, while Word 1 STILL has legacy Photo LUT = 2.
     *    Subsequent Video Log LUT or N-RAW updates MUST NOT resurrect legacy Photo LUT = 2! */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0x00000042u);
    z52_persist2_set_field(Z52_PERSIST2_PHOTO_LUT_SHIFT, Z52_PERSIST2_PHOTO_LUT_MASK, 0u);
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, 5u);
    w2 = rd32(FW_PERSIST_WORD2_VA);
    w2 = z52_persist2_update_word(w2, valid_w1, Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x17u);
    assert((w2 & 0xFFu) == 0x42u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 0u);
    assert(((p >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK) == 5u);
    assert(((p >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0x17u);

    /* 5. Corrupt Word 2 with valid Word 1 -> recovers cleanly, preserves stock low byte & legacy Photo LUT */
    wr32(FW_PERSIST_WORD_VA, valid_w1);
    wr32(FW_PERSIST_WORD2_VA, 0xDEADBE88u); /* bad CRC, stock low byte 0x88 */
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, 1u);
    w2 = rd32(FW_PERSIST_WORD2_VA);
    assert((w2 & 0xFFu) == 0x88u);
    assert(z52_persist_classify_word(w2, &p) == Z52_PERSIST_WORD_VALID);
    assert(((p >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 2u);
    assert(((p >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK) == 1u);

    /* 6. Multiple updates preserve all fields independently */
    z52_persist2_set_field(Z52_PERSIST2_PHOTO_LUT_SHIFT, Z52_PERSIST2_PHOTO_LUT_MASK, 7u);
    z52_persist2_set_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0x1Bu);
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, 4u);
    uint32_t pl = 0u, ll = 0u;
    assert(z52_persist2_load(&pl, &ll) == 1);
    assert(pl == 7u && ll == 4u);
    assert(z52_persist2_get_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0u) == 0x1Bu);
    assert((rd32(FW_PERSIST_WORD2_VA) & 0xFFu) == 0x88u);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "test_persist.c"
            exe = Path(td) / "test_persist"
            src.write_text(harness, encoding="utf-8")
            subprocess.run(
                [
                    cc, "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{ROOT / 'firmware' / 'z52_c120'}",
                    f"-I{ROOT / 'runtime'}",
                    str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)


class TestNrawSaveScopeAndDisarm(unittest.TestCase):
    """Section 6C: N-RAW settings save scope, zero-copy fast path, DISARM safety, and multi-bank isolation."""

    @unittest.skipUnless(
        STOCK_MAIN_BI.exists() and (shutil.which("clang") or shutil.which("cc")),
        "stock MAIN and host C compiler required",
    )
    def test_nraw_save_scope_disarm_and_multibank_c_behavior(self) -> None:
        from features.video.nraw_opengate.feature import generate_vft_fsfr_header
        from z52patch.image import Image

        cc = shutil.which("clang") or shutil.which("cc")
        img = Image(STOCK_MAIN_BI.read_bytes()[:-2])
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

#include "nraw_opengate.c"

static int g_og_enabled = 1;
int z52_feature_enabled(uint32_t bit) { return bit == (1u << 8) ? g_og_enabled : (bit != 0u); }
void z52_gate_arm_from_menu(void) {}
static uint32_t g_saves = 0u, g_restores = 0u;
void fw_save_settings(void) { g_saves++; }
void fw_fsfr_ok(void *nav) { (void)nav; }
uint32_t fw_prop_set_batch(const uint32_t *keys, const uint32_t *vals, uint32_t n) {
    (void)keys; (void)n;
    g_restores++;
    *(volatile uint32_t *)(uintptr_t)FW_OG_NRAW_SIZE_VA = vals[0];
    return 0u;
}

int z52_persist_read_raw(uint16_t *out) {
    return z52_persist_decode_word(rd32(FW_PERSIST_WORD_VA), out);
}

static void setup_banks(uint64_t image, uint64_t hdr) {
    uint64_t *table = (uint64_t *)(uintptr_t)FW_OG_SETTINGS_TABLE;
    *(uint64_t *)(uintptr_t)image = FW_OG_SETTINGS_BASE;
    wr32(image + 8u, FW_OG_SETTINGS_LEN);
    wr32(hdr, FW_OG_SETTINGS_COUNT);
    *(uint64_t *)(uintptr_t)(hdr + 8u) = FW_OG_SETTINGS_TABLE;
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        uint64_t bva = FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES;
        table[3 * (FW_OG_BANK_FIRST + i) + 0] = bva;
        table[3 * (FW_OG_BANK_FIRST + i) + 1] = FW_OG_BANK_BYTES;
        memset((void *)(uintptr_t)bva, 0, FW_OG_BANK_BYTES);
        wr32(bva + 4u * OG_SIZE, 4u);
        wr32(bva + 4u * OG_RATE, 6u);
        wr32(bva + 4u * OG_FORMAT, 0x59u);
        wr32(bva + 4u * OG_RESTORE, 0x42u);
    }
}

int main(void) {
    void *base = (void *)(uintptr_t)FW_MMU_SYS_PA_BASE;
    assert(mmap(base, 0x20000000, PROT_READ | PROT_WRITE,
                MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == base);

    uint64_t image = FW_MMU_SYS_PA_BASE + 0x20000u;
    uint64_t hdr   = image + 64u;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);

    /* 1. Ordinary FX 4K 16:9 across all 6 banks -> zero-copy fast path (regs[2] == hdr, shadow_saves == 0) */
    setup_banks(image, hdr);
    uint64_t args[3] = {0x10u, image, hdr};
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 2. DX (size=5) across all banks -> zero-copy fast path */
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        wr32(FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES + 4u * OG_SIZE, 5u);
    }
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 3. DISARMED + 4K OpenGate (size=4, prev=0) -> safe already, must NOT shadow or create new tag! */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u, (1u << Z52_PERSIST_OPENGATE_SHIFT)));
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] == hdr);
    assert(st->shadow_saves == 0u);

    /* 4. DISARMED + dangerous size=6 in bank 0 + legacy Photo LUT=2 in Word 1 + empty Word 2:
     *    MUST STILL convert size 6 -> 4, write restore tag, AND preserve legacy Photo LUT=2!
     *    Meanwhile bank 2 (inactive U2 with serialized 6K 24p tag) stays untouched! */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_OG_NRAW_SIZE_VA, 6u);
    wr32(FW_OG_NRAW_RATE_VA, 7u); /* 25p */
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u,
         (uint16_t)((2u << Z52_PERSIST_LUT_SHIFT) | (3u << Z52_PERSIST_OPENGATE_SHIFT))));
    wr32(FW_PERSIST_WORD2_VA, 0x000000A5u); /* empty Word 2, stock low byte 0xA5 */
    /* Bank 2: already-serialized 6K 16:9 24p (size=4, rate=8, fmt=2, tag=0x1A) */
    uint64_t b2 = FW_OG_BANK_BASE + 2u * FW_OG_BANK_BYTES;
    wr32(b2 + 4u * OG_SIZE, 4u);
    wr32(b2 + 4u * OG_RATE, 8u);
    wr32(b2 + 4u * OG_FORMAT, z52_persist_encode_word(0x11u, (uint16_t)(2u << Z52_PERSIST_OPENGATE_SHIFT)));
    wr32(b2 + 4u * OG_RESTORE, z52_persist_encode_word(0x22u, (uint16_t)(og_restore_tag(2u, 8u) << Z52_PERSIST2_NRAW_SHIFT)));

    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] != hdr);
    assert(st->shadow_saves == 1u);
    uint64_t *blocks = (uint64_t *)(uintptr_t)rd64(args[2] + 8u) + 3u * FW_OG_BANK_FIRST;
    uint32_t *sb0 = (uint32_t *)(uintptr_t)blocks[0];
    assert(sb0[OG_SIZE] == 4u && sb0[OG_RATE] == 7u);
    assert((sb0[OG_RESTORE] & 0xFFu) == 0xA5u);
    uint16_t p2 = 0u;
    assert(z52_persist_classify_word(sb0[OG_RESTORE], &p2) == Z52_PERSIST_WORD_VALID);
    assert(((p2 >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 2u);
    assert(((p2 >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == og_restore_tag(3u, 7u));
    /* Bank 2 must NOT have been shadowed (original pointer preserved, independent restore info intact) */
    assert(blocks[3u * 2u] == b2);
    /* Live bank 0 in RAM must remain untouched (size still 6) */
    assert(rd32(FW_OG_NRAW_SIZE_VA) == 6u);

    /* 5. DISARMED + stale restore tag on size=4, fmt=0 -> MUST clear stale tag */
    setup_banks(image, hdr);
    g_og_enabled = 0;
    wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x77u, (uint16_t)((0x17u << Z52_PERSIST2_NRAW_SHIFT) | 5u)));
    args[2] = hdr;
    z52_og_settings_before(args);
    assert(args[2] != hdr);
    blocks = (uint64_t *)(uintptr_t)rd64(args[2] + 8u) + 3u * FW_OG_BANK_FIRST;
    sb0 = (uint32_t *)(uintptr_t)blocks[0];
    assert(z52_persist_classify_word(sb0[OG_RESTORE], &p2) == Z52_PERSIST_WORD_VALID);
    assert(((p2 >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) == 0u);
    assert(((p2 >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK) == 5u); /* Photo LUT untouched */
    assert((sb0[OG_RESTORE] & 0xFFu) == 0x77u);

    /* 6. Manual selection overrides deferred auto-restore */
    g_og_enabled = 1;
    g_restores = 0u;
    st->magic = 0u;
    wr32(FW_OG_SHOOT_MODE_VA, 1u);
    wr32(FW_OG_VIDEO_FILE_TYPE_VA, 6u);
    wr32(FW_OG_NRAW_SIZE_VA, 4u);
    wr32(FW_OG_NRAW_RATE_VA, 6u);
    wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59u, (uint16_t)(3u << Z52_PERSIST_OPENGATE_SHIFT)));
    wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x42u, (uint16_t)(og_restore_tag(3u, 6u) << Z52_PERSIST2_NRAW_SHIFT)));
    wr32(FW_OG_LV_PHASE_VA, 3u); /* recording active -> restore deferred */
    z52_nraw_opengate_tick();
    assert(st->restore_checked == 0u && g_restores == 0u);
    /* User manually selects 4K 16:9 -> cancels pending auto-restore */
    z52_nraw_format_menu_pick(Z52_NRAW_FMT_4K_16_9);
    wr32(FW_OG_LV_PHASE_VA, 0u);
    z52_nraw_opengate_tick();
    assert(st->restore_checked == 1u && g_restores == 0u);
    assert(rd32(FW_OG_NRAW_SIZE_VA) == 4u);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            import re
            td_p = Path(td)
            generate_vft_fsfr_header(img, td_p / "z52_nraw_vft_fsfr_gen.h", fsfr_slot_base=292)
            nraw_src = (ROOT / "features" / "video" / "nraw_opengate" / "nraw_opengate.c").read_text(encoding="utf-8")
            (td_p / "nraw_opengate.c").write_text(re.sub(r'"dmb ish(st)?"', '""', nraw_src), encoding="utf-8")
            src = td_p / "test_nraw_scope.c"
            exe = td_p / "test_nraw_scope"
            src.write_text(harness, encoding="utf-8")
            subprocess.run(
                [
                    cc, "-O2", "-Wall", "-Wextra", "-Werror",
                    "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
                    f"-I{td_p}",
                    f"-I{ROOT / 'firmware' / 'z52_c120'}",
                    f"-I{ROOT / 'runtime'}",
                    f"-I{ROOT / 'features' / 'video' / 'nraw_opengate'}",
                    str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)


class TestModuleIsolationAndPresets(unittest.TestCase):
    """Section 6D: Layering, RAM arena bounds, Pure-RO, and all preset builds."""

    def test_zero_cross_feature_c_includes(self) -> None:
        features_root = ROOT / "features"
        feature_headers: dict[str, set[str]] = {}
        for fdir in features_root.glob("*/*"):
            if fdir.is_dir():
                feature_headers[fdir.name] = {p.name for p in fdir.rglob("*.h")}

        for fdir in features_root.glob("*/*"):
            if not fdir.is_dir():
                continue
            own = fdir.name
            other_hdrs = {h for k, hs in feature_headers.items() if k != own for h in hs}
            for src in list(fdir.rglob("*.c")) + list(fdir.rglob("*.h")):
                txt = src.read_text(encoding="utf-8", errors="ignore")
                for oh in other_hdrs:
                    self.assertNotIn(
                        f'#include "{oh}"',
                        txt,
                        f"Cross-feature include detected: {src.relative_to(ROOT)} includes {oh}",
                    )

    def test_ram_allocator_bounds_for_all_presets(self) -> None:
        for pname, feats in PRESETS.items():
            resolved = resolve_features(list(feats))
            ram = RamAllocator()
            for feat in resolved:
                if feat.ram_bytes > 0:
                    ram.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)
            self.assertLessEqual(
                ram.cursor - STATE_RAM_VA,
                0xD000,
                f"Preset '{pname}' RAM {ram.cursor - STATE_RAM_VA:#x} intrudes into +0xD000 driver/loader area",
            )

    @unittest.skipUnless(STOCK_MAIN_BI.exists() and shutil.which("clang"), "stock MAIN and clang required")
    def test_all_presets_dry_run_pure_ro(self) -> None:
        for pname, feats in PRESETS.items():
            resolved = resolve_features(list(feats))
            with tempfile.TemporaryDirectory() as td:
                res = PatchBuilder().build_features(
                    resolved,
                    out_dir=Path(td),
                    name=pname,
                    dry_run=True,
                )
                self.assertGreater(res["cave_used_bytes"], 0)
                self.assertLessEqual(res["ram_used_bytes"], 0xD000)


if __name__ == "__main__":
    unittest.main()

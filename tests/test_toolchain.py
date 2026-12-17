"""Host unit tests for feature resolution, allocators, shared hook bus, and menu_gen."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import FEATURE_ORDER, PRESETS, REGISTRY, resolve_features
from firmware.z52_c120.symbols import (
    CAVE_CODE_LIMIT,
    CAVE_CODE_START,
    CAVE_COPY_END,
    CORE_RAM_SIZE,
    DISP_VA_RAM_SIZE,
    DISP_VA_RAM_VA,
    FEATURE_RAM_LIMIT_VA,
    ISP_MIPU_RAM_SIZE,
    ISP_MIPU_RAM_VA,
    LOADER_RAM_SIZE,
    LOADER_RAM_VA,
    LUT_POOL_SIZE,
    LUT_POOL_VA,
    STATE_RAM_SIZE,
    STATE_RAM_VA,
)
from z52patch.builder import CaveAllocator, Feature, RamAllocator
from z52patch.hooks import HookSpec, generate_hooks_source
from z52patch.linker import compile_and_link
from z52patch.menu_gen import (
    MENU_ITEM_ID_BASE,
    MENU_MAX_OPTIONS,
    MENU_SLOT_ITEM_BASE,
    MENU_SLOT_SUB_OPT_BASE,
    MenuItemSpec,
    allocate_menu_items,
)

ROOT = Path(__file__).resolve().parents[1]


class TestFeatureRegistry(unittest.TestCase):
    def test_deterministic_order_and_dedup(self) -> None:
        a = [f.name for f in resolve_features(["ui_zh", "log", "ui_zh"])]
        b = [f.name for f in resolve_features(["gate", "log", "ui_zh"])]
        self.assertEqual(a, ["gate", "log", "ui_zh"])
        self.assertEqual(a, b)
        full_rev = [f.name for f in resolve_features(list(reversed(FEATURE_ORDER)))]
        self.assertEqual(tuple(full_rev), FEATURE_ORDER)

    def test_presets_resolve_cleanly(self) -> None:
        for pname, feats in PRESETS.items():
            resolved = [f.name for f in resolve_features(list(feats))]
            self.assertGreaterEqual(len(resolved), len(feats), f"preset {pname}")
            for req in feats:
                self.assertIn(req, resolved)

    def test_unknown_feature_rejected(self) -> None:
        with self.assertRaises(ValueError):
            resolve_features(["nonexistent_feature"])

    def test_circular_dependency_rejected(self) -> None:
        class A(Feature):
            name = "a"
            requires = ("b",)

        class B(Feature):
            name = "b"
            requires = ("a",)

        with self.assertRaises(ValueError):
            resolve_features(["a"], registry={"a": A, "b": B})

    def test_conflict_detection(self) -> None:
        class Base(Feature):
            name = "base"

        class ModeA(Feature):
            name = "mode_a"
            requires = ("base",)
            conflicts = ("mode_b",)

        class ModeB(Feature):
            name = "mode_b"
            requires = ("base",)

        reg = {"base": Base, "mode_a": ModeA, "mode_b": ModeB}
        with self.assertRaises(ValueError):
            resolve_features(["mode_a", "mode_b"], registry=reg)
        # Order-independent symmetric conflict check
        with self.assertRaises(ValueError):
            resolve_features(["mode_b", "mode_a"], registry=reg)
        self.assertEqual([f.name for f in resolve_features(["mode_a"], registry=reg)], ["base", "mode_a"])

    def test_domains_present(self) -> None:
        self.assertEqual(REGISTRY["gate"].domain, "core")
        self.assertEqual(REGISTRY["ui_zh"].domain, "core")
        self.assertEqual(REGISTRY["log"].domain, "video")


class TestAllocators(unittest.TestCase):
    def test_cave_allocator_alignment_and_bounds(self) -> None:
        cave = CaveAllocator(start_va=0x408D4000, limit_va=0x408D4100)
        va1 = cave.reserve(12, "a", align=64)
        va2 = cave.reserve(32, "b", align=64)
        self.assertEqual(va1, 0x408D4000)
        self.assertEqual(va2, 0x408D4040)
        self.assertEqual(cave.used_bytes, 0x60)
        with self.assertRaises(ValueError):
            cave.reserve(0x100, "too_big", align=64)
        with self.assertRaises(ValueError):
            cave.reserve(16, "bad_align", align=48)

    def test_cave_code_limit_protects_lut_pool(self) -> None:
        # CAVE_CODE_LIMIT (0x40B80000) keeps static code/rodata strictly below
        # the 256 KB LUT pool alias (0x40BA0000..0x40BDFFFF -> 0x0A165A0000..0x0A165DFFFF)
        self.assertEqual(CAVE_CODE_LIMIT, 0x40B80000)
        self.assertEqual(CAVE_COPY_END, 0x40BF0000)
        self.assertEqual(LUT_POOL_VA, 0x0A165A0000)
        self.assertEqual(LUT_POOL_SIZE, 0x40000)
        self.assertLess(CAVE_CODE_START, CAVE_CODE_LIMIT)
        self.assertLess(CAVE_CODE_LIMIT, CAVE_COPY_END)

        cave = CaveAllocator()
        self.assertEqual(cave.limit_va, CAVE_CODE_LIMIT)

    def test_ram_allocator_duplicates_bounds_and_top_4kb_loader_reservation(self) -> None:
        ram = RamAllocator(start_va=0x0A165F0100, limit_va=0x0A165F0300)
        va1 = ram.reserve("feat1", 100, align=64)
        self.assertEqual(va1, 0x0A165F0100)
        self.assertEqual(ram.slots["feat1"]["offset"], 0x100)
        with self.assertRaises(ValueError):
            ram.reserve("feat1", 64)
        with self.assertRaises(ValueError):
            ram.reserve("feat2", 0x300)

        # Default RamAllocator MUST reserve the top 12 KB (+0xD000..+0xFFFF) for fixed
        # Layer-2 driver slots (ISP_MIPU +0xD000, DISP_VA +0xE000) and resident loader (+0xF000)
        self.assertEqual(ISP_MIPU_RAM_VA, 0x0A165FD000)
        self.assertEqual(ISP_MIPU_RAM_SIZE, 0x1000)
        self.assertEqual(DISP_VA_RAM_VA, 0x0A165FE000)
        self.assertEqual(DISP_VA_RAM_SIZE, 0x1000)
        self.assertEqual(LOADER_RAM_VA, STATE_RAM_VA + STATE_RAM_SIZE - LOADER_RAM_SIZE)
        self.assertEqual(LOADER_RAM_VA, 0x0A165FF000)
        self.assertEqual(LOADER_RAM_SIZE, 0x1000)
        self.assertEqual(FEATURE_RAM_LIMIT_VA, ISP_MIPU_RAM_VA)
        default_ram = RamAllocator()
        self.assertEqual(default_ram.start_va, STATE_RAM_VA + CORE_RAM_SIZE)
        self.assertEqual(default_ram.limit_va, FEATURE_RAM_LIMIT_VA)
        avail = FEATURE_RAM_LIMIT_VA - (STATE_RAM_VA + CORE_RAM_SIZE)
        default_ram.reserve("max_fit", avail, align=64)
        with self.assertRaises(ValueError):
            default_ram.reserve("spills_into_driver_ram", 64, align=64)
        with self.assertRaises(ValueError):
            RamAllocator(limit_va=LOADER_RAM_VA)

    @unittest.skipUnless(shutil.which("clang"), "clang is required for loader_id compile check")
    def test_loader_id_const_in_rodata_and_overridable(self) -> None:
        loader_c = ROOT / "runtime" / "z52_loader.c"
        src = loader_c.read_text(encoding="utf-8")
        self.assertIn("Z52_LOADER_ID_VALUE", src)
        self.assertIn("z52_loader_id_const", src)

        with tempfile.TemporaryDirectory() as td:
            from z52patch.wl_patch import generate_loader_slots_header

            td_p = Path(td)
            generate_loader_slots_header(td_p / "z52_loader_slots_gen.h")
            obj = td_p / "z52_loader_id.o"
            cmd = [
                "clang",
                "--target=aarch64-none-elf",
                "-O2",
                "-ffreestanding",
                "-fno-pic",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-DZ52_LOADER_ID_VALUE=0xCAFEBABEu",
                f"-I{td_p}",
                f"-I{ROOT / 'runtime'}",
                f"-I{ROOT / 'firmware' / 'z52_c120'}",
                "-c",
                str(loader_c),
                "-o",
                str(obj),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"clang failed with Z52_LOADER_ID_VALUE:\n{res.stderr}")
            self.assertIn(b"\xBE\xBA\xFE\xCA", obj.read_bytes())


class TestHookBus(unittest.TestCase):
    def test_hook_spec_validation(self) -> None:
        with self.assertRaises(ValueError):
            HookSpec(0x40E00000, 0x40D00000, "fn_a", stage="middle")
        with self.assertRaises(ValueError):
            HookSpec(0x40E00002, 0x40D00000, "fn_a")
        with self.assertRaises(ValueError):
            HookSpec(0x40E00000, 0x40D00000, "bad-name")

    def test_orig_callee_mismatch_rejected(self) -> None:
        specs = [
            HookSpec(0x40E00000, 0x40D00000, "fn_a", stage="before", priority=10),
            HookSpec(0x40E00000, 0x40D00004, "fn_b", stage="after", priority=20),
        ]
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                generate_hooks_source(specs, Path(td) / "z52_hooks.c")

    def test_shared_hook_codegen_priority_and_aarch64_link(self) -> None:
        specs = [
            HookSpec(0x40E00000, 0x40D00000, "hook_before_late", stage="before", priority=80),
            HookSpec(0x40E00000, 0x40D00000, "hook_before_early", stage="before", priority=10),
            HookSpec(0x40E00000, 0x40D00000, "hook_after_one", stage="after", priority=50),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hooks_c = td_path / "z52_hooks.c"
            records = generate_hooks_source(specs, hooks_c)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual([h["fn"] for h in rec["before"]], ["hook_before_early", "hook_before_late"])
            self.assertEqual([h["fn"] for h in rec["after"]], ["hook_after_one"])

            # Verify generated C compiles & links cleanly for AArch64
            stubs_c = td_path / "stubs.c"
            stubs_c.write_text(
                "#include <stdint.h>\n"
                "void hook_before_early(uint64_t *r) { r[0] += 1; }\n"
                "void hook_before_late(uint64_t *r)  { r[0] += 2; }\n"
                "void hook_after_one(uint64_t *r)    { r[0] += 3; }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, stubs_c],
                cave_va=0x408D4000,
                limit_va=0x408E0000,
                external_symbols={rec["orig_sym"]: rec["orig_callee"]},
            )
            self.assertGreater(len(blob), 0)
            self.assertIn(rec["trampoline_sym"], syms)

    def test_cond_skip_hook_validation_and_static_link(self) -> None:
        # Reject stage="after" on b_cond_skip
        with self.assertRaises(ValueError):
            HookSpec(0x40E765DC, 0x40E765E0, "fn_a", stage="after", kind="b_cond_skip",
                     skip_va=0x40E765E8, orig_insn=0xF94362E0)
        # Reject PC-relative orig_insn (cbz x0, +0xc @ 0x40E719F4)
        with self.assertRaises(ValueError):
            HookSpec(0x40E719F4, 0x40E719F8, "fn_a", stage="before", kind="b_cond_skip",
                     skip_va=0x40E71A00, orig_insn=0xB4000060)
        # Reject wrong fallthrough_va != target_va + 4
        with self.assertRaises(ValueError):
            HookSpec(0x40E765DC, 0x40E765E4, "fn_a", stage="before", kind="b_cond_skip",
                     skip_va=0x40E765E8, orig_insn=0xF94362E0)
        # Valid b_cond_skip compiles & links cleanly for AArch64
        specs = [
            HookSpec(0x40E765DC, 0x40E765E0, "cond_cb", stage="before", priority=20,
                     kind="b_cond_skip", skip_va=0x40E765E8, orig_insn=0xF94362E0),
        ]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hooks_c = td_path / "z52_hooks.c"
            records = generate_hooks_source(specs, hooks_c)
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["kind"], "b_cond_skip")
            self.assertFalse(rec["link"])
            self.assertEqual(rec["skip_va"], 0x40E765E8)
            self.assertEqual(rec["orig_insn"], 0xF94362E0)
            stubs_c = td_path / "stubs.c"
            stubs_c.write_text(
                "#include <stdint.h>\nvoid cond_cb(uint64_t *r) { r[30] = 1ULL; }\n",
                encoding="utf-8",
            )
            blob, syms, _ = compile_and_link(
                [hooks_c, stubs_c],
                cave_va=0x408D4000,
                limit_va=0x408E0000,
                external_symbols={
                    rec["orig_sym"]: rec["orig_callee"],
                    rec["skip_sym"]: rec["skip_va"],
                },
            )
            self.assertGreater(len(blob), 0)
            self.assertIn(rec["trampoline_sym"], syms)


class TestMenuGen(unittest.TestCase):
    def test_spec_validation(self) -> None:
        self.assertEqual(MENU_MAX_OPTIONS, 9)
        self.assertEqual(MENU_SLOT_SUB_OPT_BASE + MENU_MAX_OPTIONS, MENU_SLOT_ITEM_BASE)

        with self.assertRaises(ValueError):
            MenuItemSpec("fc", "False color", ("OFF", "ON", "AUTO"), "g", "p", kind="toggle")

        # 9 options (OFF + Slots 1..8) must succeed; 10 options must raise ValueError
        nine_opts = MenuItemSpec(
            "lut9",
            "8-Slot LUT",
            tuple(str(i) for i in range(9)),
            "g",
            "p",
            on_open_fn="on_open_cb",
            get_option_label_fn="opt_lbl_cb",
            get_short_label_fn="short_lbl_cb",
        )
        self.assertEqual(len(nine_opts.options), 9)
        self.assertEqual(nine_opts.on_open_fn, "on_open_cb")

        with self.assertRaises(ValueError):
            MenuItemSpec("bad", "Too many", tuple(str(i) for i in range(10)), "g", "p")
        with self.assertRaises(ValueError):
            MenuItemSpec("bad_kind", "Title", ("A", "B"), "g", "p", kind="slider")
        with self.assertRaises(ValueError):
            MenuItemSpec("bad_cb", "Title", ("A", "B"), "g", "p", on_open_fn="bad-ident")
        with self.assertRaises(ValueError):
            MenuItemSpec("bad_cb2", "Title", ("A", "B"), "g", "p", get_option_label_fn="1bad")
        with self.assertRaises(ValueError):
            MenuItemSpec("bad_cb3", "Title", ("A", "B"), "g", "p", get_short_label_fn="a b")

    def test_multi_item_allocation_and_duplicate_rejection(self) -> None:
        specs = [
            MenuItemSpec("log", "Log type", ("N-Log", "S-Log3", "Log3G10"), "g1", "p1", after_stock_row=9),
            MenuItemSpec("fc", "False color", ("OFF", "ON"), "g2", "p2", after_stock_row=9, kind="toggle"),
        ]
        alloc = allocate_menu_items(specs, stock_count=46)
        self.assertEqual(len(alloc), 2)
        self.assertEqual(alloc[0]["label_slot"], MENU_SLOT_ITEM_BASE)
        self.assertEqual(alloc[0]["value_slot"], MENU_SLOT_ITEM_BASE + 1)
        self.assertEqual(alloc[0]["parent_item_id"], MENU_ITEM_ID_BASE)
        self.assertEqual(alloc[1]["label_slot"], MENU_SLOT_ITEM_BASE + 2)
        self.assertEqual(alloc[1]["value_slot"], MENU_SLOT_ITEM_BASE + 3)
        self.assertEqual(alloc[1]["parent_item_id"], MENU_ITEM_ID_BASE + 4)  # parent + 3 options

        with self.assertRaises(ValueError):
            allocate_menu_items([specs[0], specs[0]], stock_count=46)

    def test_slot_budget_limit(self) -> None:
        too_many = [
            MenuItemSpec(f"item_{i}", f"Item {i}", ("OFF", "ON"), f"g_{i}", f"p_{i}", kind="toggle")
            for i in range(11)
        ]
        with self.assertRaises(ValueError):
            allocate_menu_items(too_many, stock_count=46)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Unified Nikon Z5 II (C1.20) custom firmware patch builder.

Examples:
  python3 patch.py --list
  python3 patch.py --preset default
  python3 patch.py --preset full
  python3 patch.py --build-loader
  python3 patch.py --build-patch
  python3 patch.py --build-patch --features log,log_lut,photo_lut
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from features import PRESETS, REGISTRY, resolve_features  # noqa: E402
from firmware.z52_c120.symbols import (  # noqa: E402
    CAVE_CODE_START,
    FW_DATA,
    FW_FUNCS,
    FW_HOOKS,
    LOADER_BOUNDARY_VA,
)
from z52patch import PatchBuilder  # noqa: E402
from z52patch.builder import BuildContext, CaveAllocator, RamAllocator  # noqa: E402
from z52patch.image import movk, movz  # noqa: E402
from z52patch.linker import compile_and_link  # noqa: E402
from z52patch.wl_patch import (  # noqa: E402
    LOADER_ABI_VERSION,
    LOADER_HOOK_SLOTS,
    WL_LOAD_VA,
    build_wl_patch,
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    write_loader_manifest,
)

RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"
DEFAULT_LOADER_DIR = ROOT / "build" / "loader"
DEFAULT_SD_DIR = ROOT / "build" / "sd_card"

TARGET_TO_ID = {"photo": 0, "video": 1, "setup": 2}


def cmd_list() -> None:
    print("Available features:")
    for name, cls in REGISTRY.items():
        deps = f" (requires: {', '.join(cls.requires)})" if cls.requires else ""
        confl = f" (conflicts: {', '.join(cls.conflicts)})" if cls.conflicts else ""
        print(f"  - [{cls.domain:<7}] {name:<12} {cls.description}{deps}{confl}")
    print("\nPresets:")
    for pname, feats in PRESETS.items():
        print(f"  - {pname:<12} {', '.join(feats)}")


def _write_empty_menu_gen_h(path: Path) -> None:
    path.write_text(
        "/* Auto-generated empty menu table for minimal flash-once loader. */\n"
        "#ifndef Z52_MENU_GEN_H\n"
        "#define Z52_MENU_GEN_H\n\n"
        "#define Z52_MENU_ITEM_COUNT 0u\n"
        "#define Z52_MENU_SLOT_FONT_FIRST 280u\n"
        "#define Z52_MENU_SLOT_FONT_LAST  299u\n"
        "#define Z52_SLOT_SUB_TITLE       290u\n"
        "#define Z52_SLOT_SUB_OPT_BASE    291u\n\n"
        "static const uint32_t z52_menu_sub_elements[1][11] = {{0}};\n"
        "static const z52_menu_item_desc_t k_z52_menu_items[1] = {{0}};\n\n"
        "#endif /* Z52_MENU_GEN_H */\n",
        encoding="utf-8",
    )


def cmd_build_loader(args: argparse.Namespace) -> None:
    out_dir = args.out_dir or DEFAULT_LOADER_DIR
    gen_dir = out_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    eg_name = f"eg2270_0120{args.eg_tag}0.bi"

    print(f"[*] Mode:     Flash-Once Resident Loader (ABI v{LOADER_ABI_VERSION})")
    print(f"[*] Target:   Nikon Z5 II C1.20 ({eg_name})")
    print(f"[*] Cave:     {CAVE_CODE_START:#x}..{WL_LOAD_VA:#x} ({(WL_LOAD_VA - CAVE_CODE_START) // 1024} KB)")
    print(f"[*] Output:   {out_dir}")

    dispatch_c = gen_dir / "z52_dispatch.c"
    dispatch_c.write_text(
        "/* Auto-generated resident loader tick bridge. */\n"
        '#include "z52_loader.h"\n\n'
        "void z52_modules_tick(void) {\n"
        "    z52_loader_tick();\n"
        "}\n",
        encoding="utf-8",
    )
    _write_empty_menu_gen_h(gen_dir / "z52_menu_gen.h")

    sources = [
        RUNTIME_DIR / "z52_gate.c",
        RUNTIME_DIR / "z52_persist.c",
        RUNTIME_DIR / "z52_fs.c",
        RUNTIME_DIR / "z52_loader.c",
        RUNTIME_DIR / "z52_osd.c",
        RUNTIME_DIR / "z52_menu_kit.c",
        dispatch_c,
    ]

    builder = PatchBuilder()
    builder.cave = CaveAllocator(start_va=CAVE_CODE_START, limit_va=WL_LOAD_VA)

    blob, syms, _relocs = compile_and_link(
        sources,
        CAVE_CODE_START,
        WL_LOAD_VA,
        entry="z52_gate_periodic_trampoline",
        external_symbols=FW_FUNCS,
        include_dirs=[gen_dir, RUNTIME_DIR, FW_DIR],
    )

    cave_va = builder.cave.reserve(len(blob), "resident loader runtime + 10 trampolines", align=64)
    if cave_va != CAVE_CODE_START:
        raise RuntimeError(f"Expected loader at {CAVE_CODE_START:#x}, got {cave_va:#x}")
    builder.img.put(cave_va, blob, "resident flash-once loader code & rodata", expected=bytes(len(blob)))

    # Extend .text cold-boot loader copy boundary ONLY to WL_LOAD_VA (0x40900000),
    # leaving 0x0A16300000..0x0A165FFFFF untouched for WL.PATCH + STATE_RAM_VA.
    builder.img.put(
        LOADER_BOUNDARY_VA,
        movz(8, WL_LOAD_VA & 0xFFFF) + movk(8, (WL_LOAD_VA >> 16) & 0xFFFF, 16),
        f"extend .text loader boundary to {WL_LOAD_VA:#x} (resident loader only)",
        expected=movz(8, 0x3458) + movk(8, 0x408D, 16),
    )

    # Core gate heartbeat + early boot hooks
    p_va, p_orig = FW_HOOKS["periodic_tick"]
    builder.hook_bl(p_va, p_orig, syms["z52_gate_periodic_trampoline"], "loader periodic heartbeat")
    b_va, b_orig = FW_HOOKS["boot_batt_temp"]
    builder.hook_bl(b_va, b_orig, syms["z52_gate_boot_trampoline"], "loader early boot init")

    # Multi-menu entry/refresh/sub-entry hooks (pass through cleanly when WL.PATCH absent)
    menu_hooks = [
        (FW_DATA.PHOTO_ENTRY_PTR_VA,   "fw_photo_entry",   "z52_menu_photo_entry"),
        (FW_DATA.PHOTO_REFRESH_PTR_VA, "fw_photo_refresh", "z52_menu_photo_refresh"),
        (FW_DATA.VIDEO_ENTRY_PTR_VA,   "fw_video_entry",   "z52_menu_video_entry"),
        (FW_DATA.VIDEO_REFRESH_PTR_VA, "fw_video_refresh", "z52_menu_video_refresh"),
        (FW_DATA.SETUP_ENTRY_PTR_VA,   "fw_setup_entry",   "z52_menu_setup_entry"),
        (FW_DATA.SETUP_REFRESH_PTR_VA, "fw_setup_refresh", "z52_menu_setup_refresh"),
        (FW_DATA.SUB_ENTRY_PTR_VA,     "fw_sub_entry",     "z52_menu_sub_entry"),
    ]
    for ptr_va, fw_key, hook_sym in menu_hooks:
        builder.put_u64(ptr_va, syms[hook_sym], f"loader menu hook {hook_sym}", expected=FW_FUNCS[fw_key])

    # Install all 10 fixed resident trampolines
    for slot in LOADER_HOOK_SLOTS:
        builder.hook_bl(
            int(slot["call_va"]),
            int(slot["orig_callee"]),
            syms[str(slot["tramp_sym"])],
            f"loader trampoline slot {slot['id']} ({slot['name']})",
        )

    loader_hash, loader_id = compute_loader_abi_hash(blob)
    exported_loader_syms = {
        k: hex(v) for k, v in sorted(syms.items()) if k.startswith("z52_")
    }

    manifest_path = out_dir / "loader_manifest.json"
    reflash_needed, banner = check_loader_reflash_needed(manifest_path, loader_hash)

    result = builder.build_and_verify(
        out_dir,
        name="loader",
        new_eg_name=eg_name,
        do_not_flash_suffix=not args.allow_flash,
        extra_manifest={
            "mode": "loader",
            "abi_version": LOADER_ABI_VERSION,
            "loader_hash": loader_hash,
            "loader_id": hex(loader_id),
            "hook_slots": [s["name"] for s in LOADER_HOOK_SLOTS],
            "loader_symbols": exported_loader_syms,
        },
    )

    doc = write_loader_manifest(manifest_path, loader_hash=loader_hash, loader_id=loader_id)
    doc["loader_symbols"] = exported_loader_syms
    manifest_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(result["verification"], indent=2))
    print(f"\n[+] Built & verified loader: {result['eg_output']}")
    print(f"    Package:                 {result['package_output']}")
    print(f"    Loader manifest:         {manifest_path}")
    print(f"    Loader ID / ABI:         {loader_id:#010x} (ABI v{LOADER_ABI_VERSION})")
    print(f"    Loader cave used:        {len(blob)} / {WL_LOAD_VA - CAVE_CODE_START} bytes")
    print(f"\n{banner}")
    if not reflash_needed:
        print("    (Existing camera loader already matches this ABI & binary.)")


def cmd_build_patch(args: argparse.Namespace) -> None:
    loader_manifest_path = args.loader_manifest or (DEFAULT_LOADER_DIR / "loader_manifest.json")
    out_dir = args.out_dir or DEFAULT_SD_DIR
    gen_dir = out_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)

    requested: list[str] = []
    if args.preset:
        requested.extend(PRESETS[args.preset])
    if args.features:
        requested.extend(tok.strip() for tok in args.features.split(",") if tok.strip())
    if not requested:
        requested = list(PRESETS["full"])

    resolved = resolve_features(requested)
    # Keep C-based dynamic features (gate lives in resident loader; ui_zh is flash .rodata)
    dyn_features = [f for f in resolved if f.name != "gate" and f.c_sources]
    if not dyn_features:
        raise SystemExit("No dynamic C features selected for WL.PATCH.")

    loader_id = 0
    loader_hash = ""
    loader_syms: dict[str, int] = {}
    if loader_manifest_path.exists():
        ldoc = json.loads(loader_manifest_path.read_text(encoding="utf-8"))
        loader_id = int(str(ldoc.get("loader_id", "0")), 16)
        loader_hash = str(ldoc.get("loader_hash", ""))
        loader_syms = {k: int(v, 16) for k, v in ldoc.get("loader_symbols", {}).items()}

    # Reserve feature RAM slots in STATE_RAM_VA + CORE_RAM_SIZE
    ram = RamAllocator()
    for feat in dyn_features:
        if feat.ram_bytes > 0:
            ram.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)

    ram_lines = ["/* Auto-generated feature RAM slots for WL.PATCH. */", "#ifndef Z52_RAM_SLOTS_H", "#define Z52_RAM_SLOTS_H", ""]
    for fname, info in ram.slots.items():
        macro = f"Z52_RAM_{fname.upper()}_VA"
        ram_lines.append(f"#define {macro:<32} {info['va']:#012x}ULL /* {info['size']} B */")
    ram_lines.extend(["", "#endif /* Z52_RAM_SLOTS_H */", ""])
    (gen_dir / "z52_ram_slots.h").write_text("\n".join(ram_lines), encoding="utf-8")

    # Generate feature headers (e.g. log LUT tables from stock firmware image)
    builder = PatchBuilder()
    ctx = BuildContext(
        builder=builder,
        gen_dir=gen_dir,
        enabled_features=tuple(f.name for f in dyn_features),
        ram_slots=dict(ram.slots),
    )
    for feat in dyn_features:
        feat.generate_headers(ctx)

    # Map HookSpec call sites to resident LOADER_HOOK_SLOTS
    slot_by_va = {int(s["call_va"]): s for s in LOADER_HOOK_SLOTS}
    used_slots: list[str] = []
    hook_regs: list[tuple[int, int, str]] = []
    for feat in dyn_features:
        for hs in feat.hooks():
            if hs.target_va not in slot_by_va:
                raise SystemExit(
                    f"Feature '{feat.name}' hooks {hs.target_va:#x} which is not in LOADER_HOOK_SLOTS; "
                    "add a fixed trampoline to the resident loader and reflash."
                )
            slot = slot_by_va[hs.target_va]
            sname = str(slot["name"])
            if sname not in used_slots:
                used_slots.append(sname)
            stage_id = 0 if hs.stage == "before" else 1
            hook_regs.append((int(slot["id"]), stage_id, hs.fn))

    # Generate gen/z52_wl_entry.c with wl_patch_init(const z52_loader_api_t *api)
    entry_lines = [
        "/* Auto-generated WL.PATCH entry point (registers ticks, hooks, menus dynamically). */",
        '#include "z52_loader_api.h"',
        '#include "z52_menu_kit.h"',
        "",
    ]
    tick_fns: list[str] = []
    for feat in dyn_features:
        if feat.tick_fn:
            tick_fns.append(feat.tick_fn)
            entry_lines.append(f"extern void {feat.tick_fn}(void);")
    seen_hooks: set[str] = set()
    for _sid, _st, hfn in hook_regs:
        if hfn not in seen_hooks:
            seen_hooks.add(hfn)
            entry_lines.append(f"extern void {hfn}(uint64_t *regs);")

    menu_specs = []
    for feat in dyn_features:
        for ms in feat.menu_items():
            menu_specs.append(ms)
            entry_lines.append(f"extern uint32_t {ms.get_fn}(void);")
            entry_lines.append(f"extern void {ms.pick_fn}(uint32_t idx);")

    entry_lines.append("")
    for idx, ms in enumerate(menu_specs):
        opts = ", ".join(json.dumps(o) for o in ms.options)
        entry_lines.append(f"static const char *const k_wl_opts_{idx}[] = {{ {opts} }};")
        kind_val = "Z52_MENU_KIND_TOGGLE" if ms.kind == "toggle" else "Z52_MENU_KIND_CHOICE"
        entry_lines.append(
            f"static const z52_menu_item_t k_wl_item_{idx} = {{ "
            f"{json.dumps(ms.title)}, k_wl_opts_{idx}, {len(ms.options)}u, "
            f"{kind_val}, {ms.get_fn}, {ms.pick_fn} }};"
        )

    entry_lines.extend([
        "",
        '__attribute__((section(".text.entry")))',
        "int wl_patch_init(const z52_loader_api_t *api) {",
        "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;",
    ])
    for tfn in tick_fns:
        entry_lines.append(f"    if (api->register_tick({tfn}) != 0) return -2;")
    for sid, stage_id, hfn in hook_regs:
        entry_lines.append(f"    if (api->register_hook({sid}u, {stage_id}u, {hfn}) != 0) return -3;")
    for idx, ms in enumerate(menu_specs):
        tid = TARGET_TO_ID.get(ms.target, 1)
        entry_lines.append(f"    (void)api->register_menu_item({tid}u, &k_wl_item_{idx});")
    entry_lines.extend([
        "    return 0;",
        "}",
        "",
    ])
    entry_c = gen_dir / "z52_wl_entry.c"
    entry_c.write_text("\n".join(entry_lines), encoding="utf-8")

    # Collect unique C sources (exclude runtime files already resident in loader)
    resident_names = {"z52_gate.c", "z52_persist.c", "z52_fs.c", "z52_loader.c", "z52_osd.c", "z52_menu_kit.c"}
    c_sources: list[Path] = [entry_c]
    inc_dirs: list[Path] = [gen_dir, RUNTIME_DIR, FW_DIR]
    for feat in dyn_features:
        for src in feat.c_sources:
            if src.name in resident_names:
                continue
            if src not in c_sources:
                c_sources.append(src)
        for inc in feat.include_dirs:
            if inc not in inc_dirs:
                inc_dirs.append(inc)

    ext_syms = dict(FW_FUNCS)
    ext_syms.update(loader_syms)

    out_patch = out_dir / "Z52" / "WL.PATCH"
    patch_bytes, hdr, _syms = build_wl_patch(
        c_sources,
        include_dirs=inc_dirs,
        external_symbols=ext_syms,
        entry="wl_patch_init",
        loader_id=loader_id,
        feature_mask=0xFFFFFFFF,
        build_tag=args.name or "z52-sd",
        out_path=out_patch,
    )

    reflash_needed, banner = check_loader_reflash_needed(
        loader_manifest_path,
        loader_hash,
        required_slots=used_slots,
    )

    print(f"[*] Mode:     Dynamic SD Patch (Z52/WL.PATCH)")
    print(f"[*] Features: {', '.join(f.name for f in dyn_features)}")
    print(f"[+] Built:    {out_patch} ({len(patch_bytes)} bytes)")
    print(f"    Header:   magic={hdr.magic.decode()} abi=v{hdr.abi_version} loader_id={hdr.loader_id:#010x}")
    print(f"    Layout:   load_va={hdr.load_va:#x} entry_va={hdr.entry_va:#x} data_va={hdr.data_va:#x}")
    print(f"    Sizes:    code={hdr.code_size}B data={hdr.data_size}B bss={hdr.bss_size}B crc32={hdr.crc32:#010x}")
    print(f"    Dynamic:  {len(tick_fns)} ticks, {len(hook_regs)} hooks, {min(len(menu_specs), 4)}/{len(menu_specs)} menus")
    print(f"\n{banner}")
    if reflash_needed and not loader_manifest_path.exists():
        print("    Tip: run `python3 patch.py --build-loader` first to generate build/loader/loader_manifest.json.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & verify modular Nikon Z5 II C1.20 custom firmware.")
    ap.add_argument("--list", action="store_true", help="List available features and presets")
    ap.add_argument("--build-loader", action="store_true", help="Build flash-once resident loader (eg2270_loader.bi)")
    ap.add_argument("--build-patch", action="store_true", help="Build dynamic SD card patch (SD:/Z52/WL.PATCH)")
    ap.add_argument("--loader-manifest", type=Path, help="Path to flashed loader_manifest.json (for --build-patch)")
    ap.add_argument("--preset", choices=sorted(PRESETS), help="Named feature preset")
    ap.add_argument("--features", help="Comma-separated feature names (e.g. log,ui_zh)")
    ap.add_argument("--name", help="Output build directory & filename tag (default: preset or feature list)")
    ap.add_argument("--eg-tag", default="p", help="Single lowercase letter/digit for eg2270_0120<tag>0.bi (default: p)")
    ap.add_argument("--out-dir", type=Path, help="Override output directory (default: build/<name>)")
    ap.add_argument("--dry-run", action="store_true", help="Compile, link, and check edits without repacking .bin")
    ap.add_argument(
        "--allow-flash",
        action="store_true",
        help="Omit .DO_NOT_FLASH suffix from encrypted package output (use only after QEMU verification!)",
    )
    args = ap.parse_args()

    if args.list:
        cmd_list()
        return
    if args.build_loader:
        cmd_build_loader(args)
        return
    if args.build_patch:
        cmd_build_patch(args)
        return

    requested: list[str] = []
    if args.preset:
        requested.extend(PRESETS[args.preset])
    if args.features:
        requested.extend(tok.strip() for tok in args.features.split(",") if tok.strip())
    if not requested:
        requested = list(PRESETS["default"])

    features = resolve_features(requested)
    build_name = args.name or args.preset or "_".join(f.name for f in features)
    out_dir = args.out_dir or (ROOT / "build" / build_name)
    eg_name = f"eg2270_0120{args.eg_tag}0.bi"

    print(f"[*] Target:   Nikon Z5 II C1.20 ({eg_name})")
    print(f"[*] Features: {', '.join(f.name for f in features)}")
    print(f"[*] Output:   {out_dir}")

    builder = PatchBuilder()
    result = builder.build_features(
        features,
        out_dir=out_dir,
        name=build_name,
        new_eg_name=eg_name,
        do_not_flash_suffix=not args.allow_flash,
        dry_run=args.dry_run,
    )

    if args.dry_run:
        print(json.dumps(result, indent=2))
        print("\n[+] Dry-run PASSED!")
        return

    print(json.dumps(result["verification"], indent=2))
    print(f"\n[+] Built & verified: {result['eg_output']}")
    print(f"    Package:          {result['package_output']}")
    print(f"    Cave used:        {result['cave_used_bytes']} bytes")
    print(f"    State RAM used:   {result['ram_used_bytes']} / {result['state_ram_size']} bytes")
    if result.get("menu_items"):
        titles = ", ".join(f"{m['title']} (target={m.get('target', 'video')}, id={m['parent_item_id']})" for m in result["menu_items"])
        print(f"    Menu items:       {titles}")


if __name__ == "__main__":
    main()

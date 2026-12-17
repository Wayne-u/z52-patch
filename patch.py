#!/usr/bin/env python3
"""Unified Nikon Z5 II (C1.20) custom firmware patch builder.

Examples:
  python3 patch.py --list
  python3 patch.py --preset default
  python3 patch.py --preset full
  python3 patch.py --build-loader
  python3 patch.py --build-patch --loader-manifest build/loader/loader_manifest.json
  python3 patch.py --build-patch --loader-manifest build/loader/loader_manifest.json --features log,log_lut,photo_lut
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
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
from z52patch.image import branch, movk, movz  # noqa: E402
from z52patch.linker import compile_and_link  # noqa: E402
from z52patch.menu_gen import (  # noqa: E402
    apply_menu_hooks,
    generate_menu_tables_header,
)
from z52patch.wl_patch import (  # noqa: E402
    LOADER_ABI_VERSION,
    LOADER_API_STRUCT_SIZE,
    LOADER_BEFORE_ONLY_MASK,
    LOADER_CALL_SITES,
    LOADER_HOOK_SLOTS,
    LOADER_MANIFEST_SCHEMA_VERSION,
    LOADER_MAX_SLOTS,
    LOADER_TARGET,
    LOADER_VALID_SLOT_MASK,
    WL_DATA_SAFE_LIMIT,
    WL_LOAD_VA,
    RuntimeDataPatcher,
    SymbolicSymMap,
    atomic_write_bytes,
    build_wl_patch,
    check_loader_reflash_needed,
    compute_loader_abi_hash,
    generate_loader_slots_header,
    generate_loader_tramps_source,
    resolve_dynamic_hook_registrations,
    verify_loader_manifest,
    verify_loader_slots_against_image,
    verify_wl_patch_against_manifest,
    write_loader_manifest,
)

RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"
DEFAULT_LOADER_DIR = ROOT / "build" / "loader"
DEFAULT_SD_DIR = ROOT / "build" / "sd_card"


def cmd_list() -> None:
    print("Available features:")
    for name, cls in REGISTRY.items():
        deps = f" (requires: {', '.join(cls.requires)})" if cls.requires else ""
        confl = f" (conflicts: {', '.join(cls.conflicts)})" if cls.conflicts else ""
        print(f"  - [{cls.domain:<7}] {name:<12} {cls.description}{deps}{confl}")
    print("\nPresets:")
    for pname, feats in PRESETS.items():
        print(f"  - {pname:<12} {', '.join(feats)}")


def cmd_build_loader(args: argparse.Namespace) -> None:
    out_dir = args.out_dir or DEFAULT_LOADER_DIR
    gen_dir = out_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    eg_name = f"eg2270_0120{args.eg_tag}0.bi"

    print(
        f"[*] Mode:     Flash-Once Resident Loader (ABI v{LOADER_ABI_VERSION}, "
        f"{len(LOADER_HOOK_SLOTS)}/{LOADER_MAX_SLOTS} logical slots, {len(LOADER_CALL_SITES)} physical sites)"
    )
    print(f"[*] Target:   Nikon Z5 II C1.20 ({eg_name})")
    print(f"[*] Cave:     {CAVE_CODE_START:#x}..{WL_LOAD_VA:#x} ({(WL_LOAD_VA - CAVE_CODE_START) // 1024} KB)")
    print(f"[*] Output:   {out_dir}")

    generate_loader_slots_header(gen_dir / "z52_loader_slots_gen.h", LOADER_HOOK_SLOTS)
    tramps_c = generate_loader_tramps_source(gen_dir / "z52_loader_tramps_gen.c", LOADER_HOOK_SLOTS)

    dispatch_c = gen_dir / "z52_dispatch.c"
    dispatch_c.write_text(
        "/* Auto-generated resident loader tick bridge. */\n"
        '#include "z52_loader.h"\n\n'
        "void z52_modules_tick(void) {\n"
        "    z52_loader_tick();\n"
        "}\n",
        encoding="utf-8",
    )

    # Resident loader stays strictly minimal and menu-agnostic: when Z52/WL.PATCH is absent
    # or Z52/WL.SKIP is present, zero feature menus are modified (only the Firmware Version
    # page 0x2ED bottom status row identifies the Loader / WL.PATCH state).
    sources = [
        RUNTIME_DIR / "z52_gate.c",
        RUNTIME_DIR / "z52_persist.c",
        RUNTIME_DIR / "z52_fs.c",
        RUNTIME_DIR / "z52_loader.c",
        RUNTIME_DIR / "z52_osd.c",
        RUNTIME_DIR / "z52_fwver.c",
        tramps_c,
        dispatch_c,
    ]

    builder = PatchBuilder()
    builder.cave = CaveAllocator(start_va=CAVE_CODE_START, limit_va=WL_LOAD_VA)
    verify_loader_slots_against_image(builder.img, LOADER_HOOK_SLOTS)

    blob_pre, syms, _relocs = compile_and_link(
        sources,
        CAVE_CODE_START,
        WL_LOAD_VA,
        entry="z52_gate_periodic_trampoline",
        external_symbols=FW_FUNCS,
        include_dirs=[gen_dir, RUNTIME_DIR, FW_DIR],
    )

    # Compute deterministic non-zero loader_id from the linked loader binary & ABI, then
    # patch z52_loader_id_const in .rodata so validate_header() enforces Z52_LOADER_ST_BAD_ID.
    loader_hash, pre_crc32 = compute_loader_abi_hash(blob_pre)
    loader_id = 1 if pre_crc32 == 0 else pre_crc32
    if "z52_loader_id_const" not in syms:
        raise RuntimeError("Missing z52_loader_id_const symbol in resident loader")
    id_off = syms["z52_loader_id_const"] - CAVE_CODE_START
    if id_off < 0 or id_off + 4 > len(blob_pre):
        raise RuntimeError(f"z52_loader_id_const offset out of range: {id_off:#x}")
    if struct.unpack_from("<I", blob_pre, id_off)[0] != 0:
        raise RuntimeError("Expected z52_loader_id_const to be 0 before build-time patch")
    blob_ba = bytearray(blob_pre)
    struct.pack_into("<I", blob_ba, id_off, loader_id)
    blob = bytes(blob_ba)

    cave_va = builder.cave.reserve(
        len(blob),
        f"resident loader v{LOADER_ABI_VERSION} runtime + {len(LOADER_HOOK_SLOTS)} logical trampolines",
        align=64,
    )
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

    # Core gate heartbeat + early boot/warm-resume reset + Firmware Version page (0x2ED) status badge
    e_va, e_orig = FW_HOOKS["early_boot_remap"]
    builder.hook_bl(e_va, e_orig, syms["z52_gate_early_reset_trampoline"], "loader early boot/warm-resume state reset")
    p_va, p_orig = FW_HOOKS["periodic_tick"]
    builder.hook_bl(p_va, p_orig, syms["z52_gate_periodic_trampoline"], "loader periodic heartbeat")
    b_va, b_orig = FW_HOOKS["boot_batt_temp"]
    builder.hook_bl(b_va, b_orig, syms["z52_gate_boot_trampoline"], "loader early boot init")
    builder.img.put(
        FW_DATA.FWVER_ENTRY_PTR_VA,
        struct.pack("<Q", syms["z52_fwver_entry"]),
        "loader Firmware Version page (0x2ED) entry -> z52_fwver_entry",
        expected=struct.pack("<Q", FW_FUNCS["fw_fwver_entry"]),
    )

    # Install ROM branches for all 73 physical sites -> 38 logical trampolines (100% stock passthrough when loaded=0).
    for slot in LOADER_HOOK_SLOTS:
        tramp_va = syms[slot.tramp_sym]
        for site in slot.sites:
            desc = f"loader v2 slot {slot.id} ({slot.name}/{site.hook_name}, {site.kind})"
            if site.kind == "b_cond_skip":
                assert site.orig_insn is not None
                builder.img.put(
                    site.call_va,
                    branch(site.call_va, tramp_va, link=False),
                    desc,
                    expected=struct.pack("<I", site.orig_insn),
                )
            else:
                builder.hook_bl(
                    site.call_va,
                    site.orig_callee,
                    tramp_va,
                    desc,
                    link=site.link,
                )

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
            "schema_version": LOADER_MANIFEST_SCHEMA_VERSION,
            "target": LOADER_TARGET,
            "abi_version": LOADER_ABI_VERSION,
            "api_size": LOADER_API_STRUCT_SIZE,
            "loader_hash": loader_hash,
            "pre_backfill_sha256": loader_hash,
            "pre_backfill_crc32": f"{pre_crc32:#010x}",
            "loader_id": f"{loader_id:#010x}",
            "slot_count": len(LOADER_HOOK_SLOTS),
            "physical_site_count": len(LOADER_CALL_SITES),
            "slot_valid_mask": f"{LOADER_VALID_SLOT_MASK:#018x}",
            "before_only_mask": f"{LOADER_BEFORE_ONLY_MASK:#018x}",
            "slots": [s.to_manifest_dict() for s in LOADER_HOOK_SLOTS],
            "symbols": exported_loader_syms,
        },
    )

    write_loader_manifest(
        manifest_path,
        loader_hash=loader_hash,
        loader_id=loader_id,
        pre_backfill_crc32=pre_crc32,
        post_backfill_main_sha256=result["eg_sha256"],
        loader_symbols=exported_loader_syms,
    )

    print(json.dumps(result["verification"], indent=2))
    print(f"\n[+] Built & verified loader: {result['eg_output']}")
    print(f"    Package:                 {result['package_output']}")
    print(f"    Loader manifest:         {manifest_path}")
    print(f"    Loader ID / ABI:         {loader_id:#010x} (ABI v{LOADER_ABI_VERSION}, api_size={LOADER_API_STRUCT_SIZE}B)")
    print(
        f"    Logical / Physical:      {len(LOADER_HOOK_SLOTS)}/{LOADER_MAX_SLOTS} logical slots, "
        f"{len(LOADER_CALL_SITES)} physical sites"
    )
    print(f"    Loader cave used:        {len(blob)} / {WL_LOAD_VA - CAVE_CODE_START} bytes")
    print(f"\n{banner}")
    if not reflash_needed:
        print("    (Existing camera loader already matches this ABI & binary.)")


def _publish_wl_patch_outputs(
    *,
    out_dir: Path,
    patch_bytes: bytes,
    patch_manifest_bytes: bytes,
    stage_gen_dir: Path,
) -> tuple[Path, Path]:
    """Atomically publish verified WL.PATCH, patch_manifest.json, and gen/ files into out_dir."""
    out_patch = out_dir / "Z52" / "WL.PATCH"
    out_manifest = out_dir / "patch_manifest.json"
    out_gen = out_dir / "gen"

    # Publish generated headers/sources first, then metadata, then WL.PATCH atomically.
    for src_file in sorted(stage_gen_dir.rglob("*")):
        if src_file.is_file():
            rel = src_file.relative_to(stage_gen_dir)
            atomic_write_bytes(out_gen / rel, src_file.read_bytes())

    atomic_write_bytes(out_manifest, patch_manifest_bytes)
    atomic_write_bytes(out_patch, patch_bytes)
    return out_patch, out_manifest


def cmd_build_patch(args: argparse.Namespace) -> None:
    if args.loader_manifest is None:
        raise SystemExit(
            "ERROR: --build-patch requires explicit --loader-manifest <path> for the target resident loader "
            "(refusing to auto-select build/loader/loader_manifest.json or build with loader_id=0)."
        )
    loader_manifest_path = args.loader_manifest
    out_dir = args.out_dir or DEFAULT_SD_DIR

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

    # Map HookSpec call sites onto Loader v2 logical slots BEFORE touching disk or building
    try:
        used_slots, hook_regs = resolve_dynamic_hook_registrations(resolved, slots=LOADER_HOOK_SLOTS)
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}")

    # Strict pre-build manifest pairing validation (NEVER touch out_dir if this fails!)
    try:
        validated = verify_loader_manifest(
            loader_manifest_path,
            expected_abi=LOADER_ABI_VERSION,
            expected_target=LOADER_TARGET,
            expected_slots=LOADER_HOOK_SLOTS,
            required_slots=used_slots,
        )
    except ValueError as exc:
        raise SystemExit(f"ERROR: Loader manifest pairing check failed: {exc}")

    # Stage ALL generated headers, C entry code, WL.PATCH, and patch_manifest.json in a temp dir first
    build_tag = args.name or "z52-sd"
    with tempfile.TemporaryDirectory(prefix="z52_wl_stage_") as stage_td:
        stage_dir = Path(stage_td)
        stage_gen = stage_dir / "gen"
        stage_gen.mkdir(parents=True, exist_ok=True)
        generate_loader_slots_header(stage_gen / "z52_loader_slots_gen.h", LOADER_HOOK_SLOTS)

        # Reserve feature RAM slots in STATE_RAM_VA + CORE_RAM_SIZE (including gate's NV12 fast_lut cache)
        ram = RamAllocator()
        for feat in resolved:
            if feat.ram_bytes > 0:
                ram.reserve(feat.name, feat.ram_bytes, align=feat.ram_align)

        ram_lines = [
            "/* Auto-generated feature RAM slots for WL.PATCH. */",
            "#ifndef Z52_RAM_SLOTS_H",
            "#define Z52_RAM_SLOTS_H",
            "",
        ]
        for fname, info in ram.slots.items():
            macro = f"Z52_RAM_{fname.upper()}_VA"
            sz_macro = f"Z52_RAM_{fname.upper()}_SIZE"
            ram_lines.append(f"#define {macro:<32} {info['va']:#012x}ULL")
            ram_lines.append(f"#define {sz_macro:<32} {info['size']:#x}u")
        ram_lines.extend(["", "#endif /* Z52_RAM_SLOTS_H */", ""])
        (stage_gen / "z52_ram_slots.h").write_text("\n".join(ram_lines), encoding="utf-8")

        # Collect declarative menu specs from selected dynamic features
        menu_specs = []
        for feat in dyn_features:
            menu_specs.extend(feat.menu_items())

        # Generate multi-domain menu tables & feature headers sharing ctx.text_slots
        builder = PatchBuilder()
        ctx = BuildContext(
            builder=builder,
            gen_dir=stage_gen,
            enabled_features=tuple(f.name for f in dyn_features),
            ram_slots=dict(ram.slots),
        )
        if menu_specs:
            ctx.menu_items = generate_menu_tables_header(
                builder.img,
                menu_specs,
                stage_gen / "z52_menu_gen.h",
                slot_allocator=ctx.text_slots,
            )
        for feat in dyn_features:
            feat.generate_headers(ctx)

        # Record verified runtime .data hooks (menus + feature apply_hooks) via RuntimeDataPatcher
        recorder = RuntimeDataPatcher(builder.img)
        rec_ctx = BuildContext(
            builder=recorder,  # type: ignore[arg-type]
            gen_dir=stage_gen,
            enabled_features=ctx.enabled_features,
            ram_slots=ctx.ram_slots,
            text_slots=ctx.text_slots,
            menu_items=ctx.menu_items,
            symbols=SymbolicSymMap(),
        )
        if menu_specs:
            apply_menu_hooks(recorder, rec_ctx, menu_specs)  # type: ignore[arg-type]
        for feat in dyn_features:
            feat.apply_hooks(rec_ctx)

        # Generate gen/z52_wl_entry.c with wl_patch_init(const z52_loader_api_t *api)
        entry_lines = [
            "/* Auto-generated WL.PATCH entry point (registers ticks, hooks, and runtime .data tables). */",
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
        entry_lines.extend(recorder.emit_c_decls())

        entry_lines.extend([
            "",
            '__attribute__((section(".text.entry")))',
            "int wl_patch_init(const z52_loader_api_t *api) {",
            "    if (!api || api->abi_version != Z52_LOADER_ABI_VERSION) return -1;",
            "    if (api->struct_size < (uint32_t)sizeof(z52_loader_api_t) || api->loader_id == 0u) return -1;",
        ])
        for tfn in tick_fns:
            entry_lines.append(f"    if (api->register_tick({tfn}) != 0) return -2;")
        for sid, stage_id, hfn in hook_regs:
            entry_lines.append(f"    if (api->register_hook({sid}u, {stage_id}u, {hfn}) != 0) return -3;")
        # Apply .data patches LAST so any earlier registration failure leaves stock .data untouched
        entry_lines.extend(recorder.emit_c_apply_stmts())
        if menu_specs:
            entry_lines.append("    z52_menu_refresh_all_texts();")
        entry_lines.extend([
            "    return 0;",
            "}",
            "",
        ])
        entry_c = stage_gen / "z52_wl_entry.c"
        entry_c.write_text("\n".join(entry_lines), encoding="utf-8")

        # Collect unique C sources (z52_menu_kit.c & Layer-2 drivers live inside WL.PATCH so loader stays minimal!)
        resident_names = {"z52_gate.c", "z52_persist.c", "z52_fs.c", "z52_loader.c", "z52_osd.c", "z52_fwver.c"}
        c_sources: list[Path] = [entry_c]
        seen_c_sources: set[Path] = {entry_c.resolve()}
        if menu_specs:
            mk = RUNTIME_DIR / "z52_menu_kit.c"
            c_sources.append(mk)
            seen_c_sources.add(mk.resolve())
        inc_dirs: list[Path] = [stage_gen, RUNTIME_DIR, FW_DIR]
        seen_inc_dirs: set[Path] = {p.resolve() for p in inc_dirs}
        for feat in resolved:
            for src in feat.c_sources:
                if src.name in resident_names:
                    continue
                rsrc = src.resolve()
                if rsrc not in seen_c_sources:
                    seen_c_sources.add(rsrc)
                    c_sources.append(src)
            for inc in feat.include_dirs:
                rinc = inc.resolve()
                if rinc not in seen_inc_dirs:
                    seen_inc_dirs.add(rinc)
                    inc_dirs.append(inc)

        ext_syms = dict(FW_FUNCS)
        ext_syms.update(validated.symbols)

        stage_patch = stage_dir / "Z52" / "WL.PATCH"
        patch_bytes, _hdr, _syms = build_wl_patch(
            c_sources,
            include_dirs=inc_dirs,
            external_symbols=ext_syms,
            entry="wl_patch_init",
            loader_id=validated.loader_id,
            feature_mask=0xFFFFFFFF,
            build_tag=build_tag,
            out_path=stage_patch,
            load_va=validated.load_va,
            code_max=validated.code_max,
            data_va=validated.data_va,
            data_max=min(WL_DATA_SAFE_LIMIT, validated.data_max),
        )

        # Re-read staged artifact and verify WL header/CRC/bounds against the validated loader manifest
        staged_bytes = stage_patch.read_bytes()
        hdr = verify_wl_patch_against_manifest(staged_bytes, validated)

        patch_manifest_doc = {
            "mode": "wl_patch",
            "target": validated.target,
            "build_tag": hdr.build_tag,
            "features": [f.name for f in dyn_features],
            "resolved_features": [f.name for f in resolved],
            "wl_patch_file": "Z52/WL.PATCH",
            "wl_patch_bytes": len(staged_bytes),
            "wl_patch_sha256": hashlib.sha256(staged_bytes).hexdigest(),
            "header": {
                "magic": hdr.magic.decode("ascii"),
                "abi_version": hdr.abi_version,
                "loader_id": f"{hdr.loader_id:#010x}",
                "flags": f"{hdr.flags:#x}",
                "load_va": f"{hdr.load_va:#010x}",
                "entry_va": f"{hdr.entry_va:#010x}",
                "data_va": f"{hdr.data_va:#012x}",
                "code_size": hdr.code_size,
                "data_size": hdr.data_size,
                "bss_size": hdr.bss_size,
                "crc32": f"{hdr.crc32:#010x}",
                "feature_mask": f"{hdr.feature_mask:#010x}",
                "build_tag": hdr.build_tag,
            },
            "pairing": {
                "baseline_source": validated.baseline_source,
                "loader_manifest": str(validated.manifest_path),
                "loader_schema_version": validated.schema_version,
                "loader_abi_version": validated.abi_version,
                "loader_api_size": validated.api_size,
                "loader_id": f"{validated.loader_id:#010x}",
                "loader_hash": validated.loader_hash,
                "loader_slot_count": validated.slot_count,
                "loader_slot_valid_mask": f"{validated.slot_valid_mask:#018x}",
                "used_slots": list(used_slots),
                "verified_against_loader_main": validated.verified_loader_main,
                "loader_main_sha256": validated.loader_main_sha256,
                "camera_installed_state": "unknown",
            },
            "ram_slots": ram.slots,
            "ticks": tick_fns,
            "hooks": [
                {"slot_id": sid, "stage": "before" if st == 0 else "after", "fn": hfn}
                for sid, st, hfn in hook_regs
            ],
            "runtime_data_patch_count": len(recorder.ops),
            "menu_count": len(menu_specs),
        }
        stage_manifest_bytes = (json.dumps(patch_manifest_doc, indent=2) + "\n").encode("utf-8")
        # Sanity-verify serialized metadata before publishing
        if json.loads(stage_manifest_bytes.decode("utf-8"))["wl_patch_sha256"] != patch_manifest_doc["wl_patch_sha256"]:
            raise RuntimeError("Staged patch_manifest.json serialization round-trip failed")

        # Atomically publish into out_dir ONLY after every check passes
        out_patch, out_manifest = _publish_wl_patch_outputs(
            out_dir=out_dir,
            patch_bytes=staged_bytes,
            patch_manifest_bytes=stage_manifest_bytes,
            stage_gen_dir=stage_gen,
        )

    print(f"[*] Mode:     Dynamic SD Patch (Z52/WL.PATCH)")
    print(f"[*] Features: {', '.join(f.name for f in dyn_features)}")
    print(f"[+] Built:    {out_patch} ({len(staged_bytes)} bytes)")
    print(f"    Manifest: {out_manifest}")
    print(f"    Header:   magic={hdr.magic.decode()} abi=v{hdr.abi_version} loader_id={hdr.loader_id:#010x}")
    print(f"    Layout:   load_va={hdr.load_va:#x} entry_va={hdr.entry_va:#x} data_va={hdr.data_va:#x}")
    print(f"    Sizes:    code={hdr.code_size}B data={hdr.data_size}B bss={hdr.bss_size}B crc32={hdr.crc32:#010x}")
    print(
        f"    Dynamic:  {len(tick_fns)} ticks, {len(hook_regs)} hooks, "
        f"{len(menu_specs)} menus, {len(recorder.ops)} runtime .data patches"
    )
    print(
        f"    Pairing:  baseline={validated.baseline_source} loader_id={validated.loader_id:#010x} "
        f"abi=v{validated.abi_version} slots={len(validated.hook_slots)} "
        f"(file pairing verified; camera installed state unknown)"
    )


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

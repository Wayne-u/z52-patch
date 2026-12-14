#!/usr/bin/env python3
"""Convert Adobe .cube 3D LUT files (17^3, 33^3, 65^3) into compact 17^3 YCbCr->YCbCr tables.

Supports:
  - Converting a .cube file to a .zlut binary or C header
  - Generating the 3 built-in Z5 II Photo 3D LUTs into features/photo/photo_lut/photo_lut_tables.h
    via `--gen-builtin`

Grid convention (matches fixed-point C trilinear lookup in photo_lut.c):
  - 17 nodes per axis (Y, Cb, Cr): index k in 0..16 maps to min(k * 16, 255)
    so neutral chroma (Cb=128, Cr=128) sits on an exact grid node (k=8, frac=0).
  - Table layout: flat uint8_t[17 * 17 * 17 * 3] = 14,739 bytes,
    indexed as ((iy * 17 + icb) * 17 + icr) * 3 + ch (ch: 0=Y, 1=Cb, 2=Cr).
"""
from __future__ import annotations

import argparse
import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

GRID_SIZE = 17
TABLE_BYTES = GRID_SIZE * GRID_SIZE * GRID_SIZE * 3  # 14,739 bytes
ZLUT_MAGIC = b"ZLUT"
ZLUT_VERSION = 1
ZLUT_CS_YCBCR_BT601_FULL = 1

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUILTIN_HEADER = ROOT / "features" / "photo" / "photo_lut" / "photo_lut_tables.h"


@dataclass(frozen=True)
class CubeLut:
    """Parsed Adobe .cube 3D LUT."""

    title: str
    size: int
    domain_min: tuple[float, float, float]
    domain_max: tuple[float, float, float]
    # Flat list of (r, g, b) floats in Adobe .cube order: idx = (b * size + g) * size + r
    data: tuple[tuple[float, float, float], ...]


def clamp01(x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x


def clamp255(x: float) -> int:
    v = int(round(x))
    if v < 0:
        return 0
    if v > 255:
        return 255
    return v


def ycbcr_to_rgb_unclamped(y: float, cb: float, cr: float) -> tuple[float, float, float]:
    """Full-range BT.601 (JPEG) YCbCr [0..255] -> unclamped RGB."""
    yf = y / 255.0
    cbf = (cb - 128.0) / 255.0
    crf = (cr - 128.0) / 255.0
    r = yf + 1.402 * crf
    g = yf - 0.344136 * cbf - 0.714136 * crf
    b = yf + 1.772 * cbf
    return (r, g, b)


def ycbcr_to_rgb(y: float, cb: float, cr: float) -> tuple[float, float, float]:
    """Full-range BT.601 (JPEG) YCbCr [0..255] -> clamped RGB [0..1]."""
    r, g, b = ycbcr_to_rgb_unclamped(y, cb, cr)
    return (clamp01(r), clamp01(g), clamp01(b))


def rgb_to_ycbcr(r: float, g: float, b: float, *, clamp_rgb: bool = True) -> tuple[int, int, int]:
    """RGB [0..1] -> full-range BT.601 (JPEG) YCbCr [0..255]."""
    if clamp_rgb:
        r = clamp01(r)
        g = clamp01(g)
        b = clamp01(b)
    y = clamp255((0.299 * r + 0.587 * g + 0.114 * b) * 255.0)
    cb = clamp255(128.0 + (-0.168736 * r - 0.331264 * g + 0.500000 * b) * 255.0)
    cr = clamp255(128.0 + (0.500000 * r - 0.418688 * g - 0.081312 * b) * 255.0)
    return (y, cb, cr)


def parse_cube_text(text: str, default_title: str = "Untitled") -> CubeLut:
    """Parse an Adobe .cube 3D LUT from text."""
    title = default_title
    size: int | None = None
    domain_min = (0.0, 0.0, 0.0)
    domain_max = (1.0, 1.0, 1.0)
    entries: list[tuple[float, float, float]] = []

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline comments if present
        if "#" in line:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue

        upper = line.upper()
        if upper.startswith("TITLE"):
            rest = line[5:].strip()
            if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
                rest = rest[1:-1]
            if rest:
                title = rest
            continue
        if upper.startswith("LUT_3D_SIZE"):
            parts = line.split()
            if len(parts) != 2:
                raise ValueError(f"Line {lineno}: invalid LUT_3D_SIZE directive: {raw_line!r}")
            size = int(parts[1])
            if size < 2 or size > 128:
                raise ValueError(f"Line {lineno}: unsupported LUT_3D_SIZE {size} (expected 2..128)")
            continue
        if upper.startswith("LUT_1D_SIZE"):
            raise ValueError(f"Line {lineno}: 1D .cube LUTs are not supported; expected LUT_3D_SIZE")
        if upper.startswith("DOMAIN_MIN"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Line {lineno}: invalid DOMAIN_MIN: {raw_line!r}")
            domain_min = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if upper.startswith("DOMAIN_MAX"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Line {lineno}: invalid DOMAIN_MAX: {raw_line!r}")
            domain_max = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if upper.startswith(("LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE")):
            continue

        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"Line {lineno}: expected 3 floats, got {raw_line!r}")
        entries.append((float(parts[0]), float(parts[1]), float(parts[2])))

    if size is None:
        raise ValueError("Missing LUT_3D_SIZE directive in .cube file")
    expected = size * size * size
    if len(entries) != expected:
        raise ValueError(f"Expected {expected} entries for {size}^3 LUT, got {len(entries)}")

    return CubeLut(
        title=title,
        size=size,
        domain_min=domain_min,
        domain_max=domain_max,
        data=tuple(entries),
    )


def parse_cube_file(path: Path) -> CubeLut:
    """Parse an Adobe .cube 3D LUT file from disk."""
    return parse_cube_text(path.read_text(encoding="utf-8", errors="replace"), default_title=path.stem)


def eval_cube_rgb(cube: CubeLut, r: float, g: float, b: float) -> tuple[float, float, float]:
    """Trilinearly interpolate an RGB [0..1] triple through a parsed CubeLut."""
    n = cube.size
    dmin = cube.domain_min
    dmax = cube.domain_max
    rn = clamp01((r - dmin[0]) / max(dmax[0] - dmin[0], 1e-9))
    gn = clamp01((g - dmin[1]) / max(dmax[1] - dmin[1], 1e-9))
    bn = clamp01((b - dmin[2]) / max(dmax[2] - dmin[2], 1e-9))

    rx = rn * (n - 1)
    gx = gn * (n - 1)
    bx = bn * (n - 1)

    r0 = min(int(math.floor(rx)), n - 2)
    g0 = min(int(math.floor(gx)), n - 2)
    b0 = min(int(math.floor(bx)), n - 2)
    r1 = r0 + 1
    g1 = g0 + 1
    b1 = b0 + 1

    fr = rx - r0
    fg = gx - g0
    fb = bx - b0

    data = cube.data
    c000 = data[(b0 * n + g0) * n + r0]
    c100 = data[(b0 * n + g0) * n + r1]
    c010 = data[(b0 * n + g1) * n + r0]
    c110 = data[(b0 * n + g1) * n + r1]
    c001 = data[(b1 * n + g0) * n + r0]
    c101 = data[(b1 * n + g0) * n + r1]
    c011 = data[(b1 * n + g1) * n + r0]
    c111 = data[(b1 * n + g1) * n + r1]

    out = [0.0, 0.0, 0.0]
    for ch in range(3):
        c00 = c000[ch] + (c100[ch] - c000[ch]) * fr
        c10 = c010[ch] + (c110[ch] - c010[ch]) * fr
        c01 = c001[ch] + (c101[ch] - c001[ch]) * fr
        c11 = c011[ch] + (c111[ch] - c011[ch]) * fr
        c0 = c00 + (c10 - c00) * fg
        c1 = c01 + (c11 - c01) * fg
        out[ch] = clamp01(c0 + (c1 - c0) * fb)
    return (out[0], out[1], out[2])


def bake_rgb_fn_to_ycbcr17(rgb_fn: Callable[[float, float, float], tuple[float, float, float]]) -> bytes:
    """Bake an RGB->RGB transform into a 17^3 YCbCr->YCbCr lookup table (14,739 bytes).

    Out-of-gamut YCbCr grid nodes extrapolate the boundary RGB delta rather than
    clamping back inside the RGB cube, preserving exact trilinear accuracy along
    saturated RGB gamut edges.
    """
    out = bytearray(TABLE_BYTES)
    pos = 0
    for iy in range(GRID_SIZE):
        y_in = min(iy * 16, 255)
        for icb in range(GRID_SIZE):
            cb_in = min(icb * 16, 255)
            for icr in range(GRID_SIZE):
                cr_in = min(icr * 16, 255)
                rr, gr, br = ycbcr_to_rgb_unclamped(y_in, cb_in, cr_in)
                rc, gc, bc = clamp01(rr), clamp01(gr), clamp01(br)
                ro, go, bo = rgb_fn(rc, gc, bc)
                yo, cbo, cro = rgb_to_ycbcr(
                    rr + (ro - rc),
                    gr + (go - gc),
                    br + (bo - bc),
                    clamp_rgb=False,
                )
                out[pos] = yo
                out[pos + 1] = cbo
                out[pos + 2] = cro
                pos += 3
    return bytes(out)


def cube_to_ycbcr17(cube: CubeLut) -> bytes:
    """Convert a parsed CubeLut to a 17^3 YCbCr->YCbCr table (14,739 bytes)."""
    return bake_rgb_fn_to_ycbcr17(lambda r, g, b: eval_cube_rgb(cube, r, g, b))


def eval_ycbcr17_fixed(table: bytes, y: int, cb: int, cr: int) -> tuple[int, int, int]:
    """Reference Python mirror of the fixed-point C 17^3 trilinear YCbCr lookup."""
    yi = y >> 4
    yf = y & 15
    cbi = cb >> 4
    cbf = cb & 15
    cri = cr >> 4
    crf = cr & 15

    y0w = 16 - yf
    cb0w = 16 - cbf
    cr0w = 16 - crf

    # Precompute 8 trilinear weights summing to 4096 (16^3)
    w000 = y0w * cb0w * cr0w
    w001 = y0w * cb0w * crf
    w010 = y0w * cbf * cr0w
    w011 = y0w * cbf * crf
    w100 = yf * cb0w * cr0w
    w101 = yf * cb0w * crf
    w110 = yf * cbf * cr0w
    w111 = yf * cbf * crf

    base000 = ((yi * 17 + cbi) * 17 + cri) * 3
    s_cr = 3
    s_cb = 17 * 3
    s_y = 17 * 17 * 3

    res = []
    for ch in range(3):
        b = base000 + ch
        acc = (
            table[b] * w000
            + table[b + s_cr] * w001
            + table[b + s_cb] * w010
            + table[b + s_cb + s_cr] * w011
            + table[b + s_y] * w100
            + table[b + s_y + s_cr] * w101
            + table[b + s_y + s_cb] * w110
            + table[b + s_y + s_cb + s_cr] * w111
            + 2048
        ) >> 12
        res.append(min(255, max(0, acc)))
    return (res[0], res[1], res[2])


def pack_zlut(table: bytes) -> bytes:
    """Pack a 17^3 YCbCr table into the .zlut binary container."""
    if len(table) != TABLE_BYTES:
        raise ValueError(f"Expected {TABLE_BYTES} bytes, got {len(table)}")
    crc = zlib.crc32(table) & 0xFFFFFFFF
    header = struct.pack(
        "<4sHHHHI",
        ZLUT_MAGIC,
        ZLUT_VERSION,
        GRID_SIZE,
        ZLUT_CS_YCBCR_BT601_FULL,
        0,
        crc,
    )
    return header + table


# ---- Built-in visually distinct film emulation LUTs ----


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = clamp01((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def _scurve(x: float, strength: float) -> float:
    """Centered S-curve contrast adjustment."""
    s = 0.5 - 0.5 * math.cos(math.pi * clamp01(x))
    return clamp01(x + strength * (s - x))


def lut_cine_teal(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Preset 1: Cine Teal — teal/cyan shadows + warm orange/amber skin highlights."""
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    # Cinematic S-curve contrast with slight black lift
    rc = 0.02 + 0.96 * _scurve(r, 0.35)
    gc = 0.02 + 0.96 * _scurve(g, 0.35)
    bc = 0.02 + 0.96 * _scurve(b, 0.35)

    # Shadow weight (peaks in shadows) and highlight/skin weight (peaks in upper mids)
    sh = 1.0 - _smoothstep(0.05, 0.58, luma)
    hi = _smoothstep(0.32, 0.88, luma)

    # Push shadows toward deep cyan/teal; push highlights toward warm amber-orange
    ro = rc - 0.14 * sh + 0.14 * hi
    go = gc + 0.05 * sh + 0.03 * hi
    bo = bc + 0.16 * sh - 0.13 * hi

    # Subtle saturation boost on warm/cool split
    lo = 0.299 * ro + 0.587 * go + 0.114 * bo
    sat = 1.15
    ro = lo + (ro - lo) * sat
    go = lo + (go - lo) * sat
    bo = lo + (bo - lo) * sat
    return (clamp01(ro), clamp01(go), clamp01(bo))


def lut_kodak_warm(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Preset 2: Kodak Warm — warm golden highlights, rich film contrast, vintage print look."""
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    # Warm film toe lift + rich midtone contrast + gentle highlight roll-off
    rc = 0.03 + 0.94 * _scurve(r, 0.28)
    gc = 0.025 + 0.94 * _scurve(g, 0.28)
    bc = 0.015 + 0.92 * _scurve(b, 0.28)

    hi = _smoothstep(0.25, 0.92, luma)
    mid = 4.0 * luma * (1.0 - luma)

    # Golden warmth in mids/highlights, subtle sepia warmth in shadows
    ro = rc + 0.11 * hi + 0.05 * mid
    go = gc + 0.05 * hi + 0.02 * mid
    bo = bc - 0.12 * hi - 0.05 * mid

    lo = 0.299 * ro + 0.587 * go + 0.114 * bo
    sat = 1.12
    ro = lo + (ro - lo) * sat
    go = lo + (go - lo) * sat
    bo = lo + (bo - lo) * sat
    return (clamp01(ro), clamp01(go), clamp01(bo))


def lut_bw_high(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Preset 3: B&W High — high-contrast monochrome with subtle selenium split tint."""
    # Red-weighted panchromatic luminance for dramatic skies & bright skin
    luma = clamp01(0.36 * r + 0.54 * g + 0.10 * b)
    c = _scurve(luma, 0.65)
    # Slight cool-plum selenium tint in lower midtones, crisp neutral highlights
    sel = 4.0 * c * (1.0 - c) * (1.0 - 0.4 * c)
    ro = c + 0.022 * sel
    go = c - 0.008 * sel
    bo = c + 0.032 * sel
    return (clamp01(ro), clamp01(go), clamp01(bo))


BUILTIN_PRESETS: tuple[tuple[str, Callable[[float, float, float], tuple[float, float, float]]], ...] = (
    ("Cine Teal", lut_cine_teal),
    ("Kodak Warm", lut_kodak_warm),
    ("B&W High", lut_bw_high),
)


def _format_c_array_rows(data: bytes, indent: str = "        ", cols: int = 18) -> list[str]:
    lines: list[str] = []
    for i in range(0, len(data), cols):
        chunk = data[i : i + cols]
        lines.append(indent + ", ".join(f"{b:3d}u" for b in chunk) + ",")
    return lines


def emit_builtin_header(out_path: Path) -> None:
    """Generate features/photo/photo_lut/photo_lut_tables.h with the 3 built-in 17^3 LUTs."""
    tables = [bake_rgb_fn_to_ycbcr17(fn) for _, fn in BUILTIN_PRESETS]
    lines: list[str] = [
        "/* Auto-generated by tools/cube2zlut.py --gen-builtin. Do not edit by hand. */",
        "#ifndef Z52_PHOTO_LUT_TABLES_H",
        "#define Z52_PHOTO_LUT_TABLES_H",
        "",
        "#include <stdint.h>",
        "",
        f"#define Z52_PHOTO_LUT_GRID_SIZE  {GRID_SIZE}u",
        f"#define Z52_PHOTO_LUT_TABLE_SIZE {TABLE_BYTES}u",
        f"#define Z52_PHOTO_LUT_COUNT      {len(BUILTIN_PRESETS)}u",
        "",
        "/* 17^3 YCbCr->YCbCr lookup tables (index 0=Cine Teal, 1=Kodak Warm, 2=B&W High) */",
        f"static const uint8_t k_z52_photo_luts[{len(BUILTIN_PRESETS)}][{TABLE_BYTES}] = {{",
    ]
    for idx, ((name, _), tbl) in enumerate(zip(BUILTIN_PRESETS, tables)):
        lines.append(f"    /* [{idx}] Mode {idx + 1}: {name} */")
        lines.append("    {")
        lines.extend(_format_c_array_rows(tbl))
        lines.append("    },")
    lines.append("};")
    lines.append("")
    lines.append("#endif /* Z52_PHOTO_LUT_TABLES_H */")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def emit_single_c_header(table: bytes, out_path: Path, symbol: str = "k_z52_custom_lut", title: str = "") -> None:
    """Emit a single 17^3 YCbCr table as a standalone C header."""
    lines = [
        f"/* Generated by tools/cube2zlut.py from {title or 'custom .cube'} */",
        "#include <stdint.h>",
        f"static const uint8_t {symbol}[{TABLE_BYTES}] = {{",
        *_format_c_array_rows(table, indent="    "),
        "};",
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert Adobe .cube 3D LUTs to Z5 II 17^3 YCbCr .zlut / C headers.")
    parser.add_argument("input", nargs="?", type=Path, help="Input .cube 3D LUT file")
    parser.add_argument("-o", "--output", type=Path, help="Output file (.zlut binary or .h C header)")
    parser.add_argument("--symbol", default="k_z52_custom_lut", help="C array symbol name when writing .h")
    parser.add_argument(
        "--gen-builtin",
        action="store_true",
        help=f"Generate built-in 3D LUT header (default: {DEFAULT_BUILTIN_HEADER})",
    )
    args = parser.parse_args(argv)

    if args.gen_builtin:
        target = args.output or DEFAULT_BUILTIN_HEADER
        emit_builtin_header(target)
        print(f"Generated {target} ({len(BUILTIN_PRESETS)} x {TABLE_BYTES} B)")
        return 0

    if not args.input or not args.output:
        parser.error("Provide <input.cube> and -o <output.zlut|output.h>, or use --gen-builtin")

    cube = parse_cube_file(args.input)
    table = cube_to_ycbcr17(cube)
    if args.output.suffix.lower() == ".h":
        emit_single_c_header(table, args.output, symbol=args.symbol, title=cube.title)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(pack_zlut(table))
    print(f"Converted {args.input} ({cube.size}^3 '{cube.title}') -> {args.output} ({len(table)} B table)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Convert Adobe .cube 3D LUT files (17^3, 33^3, 65^3) into compact 17^3 YCbCr->YCbCr tables.

Supports:
  - Converting a .cube file to a .ZLUT v2 binary (default, 64 B header + 14,739 B = 14,803 B),
    legacy .ZLUT v1 binary (--v1, 16 B header + 14,739 B = 14,755 B), or C header (.h)
  - Generating the 3 built-in Z5 II Photo 3D LUTs into features/photo/photo_lut/photo_lut_tables.h
    via `--gen-builtin`
  - Generating an automated QA test pack (8 Photo + 7 Video .ZLUT v2 files) via
    `--gen-test-pack <dir>`

Grid convention (matches fixed-point C trilinear lookup in runtime/z52_lut_io.c):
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
ZLUT_MAGIC_U32 = 0x54554C5A
ZLUT_VERSION_V1 = 1
ZLUT_VERSION_V2 = 2
ZLUT_VERSION = ZLUT_VERSION_V2
ZLUT_HDR_SIZE_V1 = 16
ZLUT_HDR_SIZE_V2 = 64
ZLUT_FILE_SIZE_V1 = ZLUT_HDR_SIZE_V1 + TABLE_BYTES  # 14,755 bytes
ZLUT_FILE_SIZE_V2 = ZLUT_HDR_SIZE_V2 + TABLE_BYTES  # 14,803 bytes
ZLUT_CS_YCBCR_BT601_FULL = 1

ZLUT_FLAG_PHOTO = 1 << 0
ZLUT_FLAG_VIDEO = 1 << 1

ZLUT_NAME_FIELD_LEN = 32
ZLUT_NAME_MAX_CHARS = 31
ZLUT_SHORT_FIELD_LEN = 8
ZLUT_SHORT_MAX_CHARS = 6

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


@dataclass(frozen=True)
class ZlutFile:
    """Parsed .ZLUT v1 or v2 binary container."""

    version: int
    grid: int
    cs: int
    hdr_size: int
    crc32: int
    name: str
    short_name: str
    flags: int
    reserved: int
    table: bytes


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
    p = Path(path)
    return parse_cube_text(p.read_text(encoding="utf-8", errors="replace"), default_title=p.stem)


# Backward-compatible alias
parse_cube = parse_cube_file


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


# Backward-compatible alias
bake_ycbcr_lut17 = cube_to_ycbcr17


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


def _sanitize_ascii_str(text: str, max_chars: int) -> str:
    """Filter to printable ASCII (0x20..0x7E), strip outer whitespace, and truncate."""
    cleaned = "".join(ch if 0x20 <= ord(ch) <= 0x7E else " " for ch in text)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_chars]


def derive_short_name(title: str, max_chars: int = ZLUT_SHORT_MAX_CHARS) -> str:
    """Derive a compact <=6-char ASCII short label from a display title."""
    cleaned = _sanitize_ascii_str(title, ZLUT_NAME_MAX_CHARS)
    if not cleaned:
        return "Custom"[:max_chars]
    if len(cleaned) <= max_chars:
        return cleaned
    compact = "".join(ch for ch in cleaned if ch.isalnum())
    if compact:
        return compact[:max_chars]
    return cleaned[:max_chars]


def _encode_fixed_ascii(text: str, field_len: int, max_chars: int) -> bytes:
    encoded = _sanitize_ascii_str(text, max_chars).encode("ascii")
    return encoded + bytes(field_len - len(encoded))


def pack_zlut(table: bytes) -> bytes:
    """Pack a 17^3 YCbCr table into the legacy .ZLUT v1 binary container (14,755 bytes)."""
    if len(table) != TABLE_BYTES:
        raise ValueError(f"Expected {TABLE_BYTES} bytes, got {len(table)}")
    crc = zlib.crc32(table) & 0xFFFFFFFF
    header = struct.pack(
        "<4sHHHHI",
        ZLUT_MAGIC,
        ZLUT_VERSION_V1,
        GRID_SIZE,
        ZLUT_CS_YCBCR_BT601_FULL,
        0,
        crc,
    )
    return header + table


pack_zlut_v1 = pack_zlut


def pack_zlut_v2(
    table: bytes,
    name: str = "",
    short_name: str = "",
    flags: int = ZLUT_FLAG_PHOTO | ZLUT_FLAG_VIDEO,
) -> bytes:
    """Pack a 17^3 YCbCr table into the .ZLUT v2 binary container (64 B header + 14,739 B = 14,803 B).

    Header layout (little-endian, 64 bytes):
      +0x00 u32  magic       = 0x54554C5A ("ZLUT")
      +0x04 u16  version     = 2
      +0x06 u16  grid        = 17
      +0x08 u16  cs          = 1 (BT.601 full-range YCbCr)
      +0x0A u16  hdr_size    = 64
      +0x0C u32  crc32       = IEEE 802.3 CRC-32 over 14,739 B payload
      +0x10 char name[32]    = NUL-terminated ASCII display title
      +0x30 char short_name[8] = <=6 char NUL-terminated ASCII parent label
      +0x38 u32  flags       = bit0=photo, bit1=video
      +0x3C u32  reserved    = 0
    """
    if len(table) != TABLE_BYTES:
        raise ValueError(f"Expected {TABLE_BYTES} bytes, got {len(table)}")
    crc = zlib.crc32(table) & 0xFFFFFFFF
    clean_name = _sanitize_ascii_str(name, ZLUT_NAME_MAX_CHARS)
    clean_short = (
        _sanitize_ascii_str(short_name, ZLUT_SHORT_MAX_CHARS)
        if short_name
        else derive_short_name(clean_name, ZLUT_SHORT_MAX_CHARS)
    )
    name_field = _encode_fixed_ascii(clean_name, ZLUT_NAME_FIELD_LEN, ZLUT_NAME_MAX_CHARS)
    short_field = _encode_fixed_ascii(clean_short, ZLUT_SHORT_FIELD_LEN, ZLUT_SHORT_MAX_CHARS)
    header = struct.pack(
        "<4sHHHHI32s8sII",
        ZLUT_MAGIC,
        ZLUT_VERSION_V2,
        GRID_SIZE,
        ZLUT_CS_YCBCR_BT601_FULL,
        ZLUT_HDR_SIZE_V2,
        crc,
        name_field,
        short_field,
        flags & 0xFFFFFFFF,
        0,
    )
    assert len(header) == ZLUT_HDR_SIZE_V2
    return header + table


def unpack_zlut(raw: bytes) -> ZlutFile:
    """Parse and validate a .ZLUT v1 (14,755 B) or v2 (14,803 B) binary container."""
    if len(raw) < ZLUT_HDR_SIZE_V1:
        raise ValueError(f".ZLUT too small ({len(raw)} B)")
    magic, version, grid, cs, hdr_size, crc = struct.unpack_from("<4sHHHHI", raw, 0)
    if magic != ZLUT_MAGIC:
        raise ValueError(f"Bad .ZLUT magic: {magic!r}")
    if grid != GRID_SIZE:
        raise ValueError(f"Unsupported .ZLUT grid size: {grid} (expected {GRID_SIZE})")
    if cs != ZLUT_CS_YCBCR_BT601_FULL:
        raise ValueError(f"Unsupported .ZLUT colorspace: {cs} (expected {ZLUT_CS_YCBCR_BT601_FULL})")

    if version == ZLUT_VERSION_V1:
        if hdr_size not in (0, ZLUT_HDR_SIZE_V1):
            raise ValueError(f"Invalid v1 hdr_size: {hdr_size}")
        if len(raw) != ZLUT_FILE_SIZE_V1:
            raise ValueError(f"Invalid v1 .ZLUT size: {len(raw)} (expected {ZLUT_FILE_SIZE_V1})")
        name = ""
        short_name = ""
        flags = 0
        reserved = 0
        table = raw[ZLUT_HDR_SIZE_V1:]
    elif version == ZLUT_VERSION_V2:
        if hdr_size != ZLUT_HDR_SIZE_V2:
            raise ValueError(f"Invalid v2 hdr_size: {hdr_size} (expected {ZLUT_HDR_SIZE_V2})")
        if len(raw) != ZLUT_FILE_SIZE_V2:
            raise ValueError(f"Invalid v2 .ZLUT size: {len(raw)} (expected {ZLUT_FILE_SIZE_V2})")
        name_raw, short_raw, flags, reserved = struct.unpack_from("<32s8sII", raw, ZLUT_HDR_SIZE_V1)
        name = name_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        short_name = short_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        table = raw[ZLUT_HDR_SIZE_V2:]
    else:
        raise ValueError(f"Unsupported .ZLUT version: {version}")

    actual_crc = zlib.crc32(table) & 0xFFFFFFFF
    if actual_crc != crc:
        raise ValueError(f".ZLUT CRC32 mismatch: header={crc:#010x} actual={actual_crc:#010x}")

    return ZlutFile(
        version=version,
        grid=grid,
        cs=cs,
        hdr_size=hdr_size,
        crc32=crc,
        name=name,
        short_name=short_name,
        flags=flags,
        reserved=reserved,
        table=table,
    )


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
    rc = 0.02 + 0.96 * _scurve(r, 0.35)
    gc = 0.02 + 0.96 * _scurve(g, 0.35)
    bc = 0.02 + 0.96 * _scurve(b, 0.35)

    sh = 1.0 - _smoothstep(0.05, 0.58, luma)
    hi = _smoothstep(0.32, 0.88, luma)

    ro = rc - 0.14 * sh + 0.14 * hi
    go = gc + 0.05 * sh + 0.03 * hi
    bo = bc + 0.16 * sh - 0.13 * hi

    lo = 0.299 * ro + 0.587 * go + 0.114 * bo
    sat = 1.15
    ro = lo + (ro - lo) * sat
    go = lo + (go - lo) * sat
    bo = lo + (bo - lo) * sat
    return (clamp01(ro), clamp01(go), clamp01(bo))


def lut_kodak_warm(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Preset 2: Kodak Warm — warm golden highlights, rich film contrast, vintage print look."""
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    rc = 0.03 + 0.94 * _scurve(r, 0.28)
    gc = 0.025 + 0.94 * _scurve(g, 0.28)
    bc = 0.015 + 0.92 * _scurve(b, 0.28)

    hi = _smoothstep(0.25, 0.92, luma)
    mid = 4.0 * luma * (1.0 - luma)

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
    luma = clamp01(0.36 * r + 0.54 * g + 0.10 * b)
    c = _scurve(luma, 0.65)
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


# ---- Automated QA Test-Pack Transforms (strong, unmistakably distinct) ----


def _qa_swap_rb(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (clamp01(b), clamp01(g), clamp01(r))


def _qa_warm_gold(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 1.24 + 0.14),
        clamp01(g * 1.04 + 0.04),
        clamp01(b * 0.60 - 0.08),
    )


def _qa_cool_teal(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 0.58 - 0.06),
        clamp01(g * 1.08 + 0.06),
        clamp01(b * 1.28 + 0.14),
    )


def _qa_green_tint(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 0.62 - 0.04),
        clamp01(g * 1.26 + 0.16),
        clamp01(b * 0.62 - 0.04),
    )


def _qa_magenta(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 1.24 + 0.14),
        clamp01(g * 0.56 - 0.06),
        clamp01(b * 1.24 + 0.14),
    )


def _qa_mono_hi(r: float, g: float, b: float) -> tuple[float, float, float]:
    luma = clamp01(0.299 * r + 0.587 * g + 0.114 * b)
    c = _scurve(luma, 0.85)
    return (c, c, c)


def _qa_sepia(r: float, g: float, b: float) -> tuple[float, float, float]:
    luma = _scurve(clamp01(0.299 * r + 0.587 * g + 0.114 * b), 0.25)
    return (
        clamp01(luma * 1.22 + 0.10),
        clamp01(luma * 0.94 + 0.02),
        clamp01(luma * 0.60 - 0.05),
    )


def _qa_invert_ch(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (clamp01(1.0 - r), clamp01(1.0 - g), clamp01(1.0 - b))


def _qa_vid_warm(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(_scurve(r, 0.45) * 1.26 + 0.14),
        clamp01(_scurve(g, 0.45) * 1.02 + 0.03),
        clamp01(_scurve(b, 0.45) * 0.58 - 0.06),
    )


def _qa_vid_teal(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(_scurve(r, 0.45) * 0.56 - 0.06),
        clamp01(_scurve(g, 0.45) * 1.10 + 0.06),
        clamp01(_scurve(b, 0.45) * 1.30 + 0.15),
    )


def _qa_vid_swap_rb(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (clamp01(_scurve(b, 0.30)), clamp01(_scurve(g, 0.30)), clamp01(_scurve(r, 0.30)))


def _qa_vid_green(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 0.58 - 0.04),
        clamp01(g * 1.30 + 0.18),
        clamp01(b * 0.58 - 0.04),
    )


def _qa_vid_magenta(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(r * 1.28 + 0.16),
        clamp01(g * 0.52 - 0.06),
        clamp01(b * 1.28 + 0.16),
    )


def _qa_vid_mono_hi(r: float, g: float, b: float) -> tuple[float, float, float]:
    luma = clamp01(0.32 * r + 0.56 * g + 0.12 * b)
    c = _scurve(luma, 0.90)
    return (c, c, c)


def _qa_vid_invert(r: float, g: float, b: float) -> tuple[float, float, float]:
    return (
        clamp01(1.0 - _scurve(r, 0.35)),
        clamp01(1.0 - _scurve(g, 0.35)),
        clamp01(1.0 - _scurve(b, 0.35)),
    )


# (slot, title, short_name, rgb_fn)
TEST_PACK_PHOTO_PRESETS: tuple[
    tuple[int, str, str, Callable[[float, float, float], tuple[float, float, float]]], ...
] = (
    (1, "SwapRB", "SwapRB", _qa_swap_rb),
    (2, "WarmGold", "WarmGd", _qa_warm_gold),
    (3, "CoolTeal", "CoolTl", _qa_cool_teal),
    (4, "GreenTint", "Green", _qa_green_tint),
    (5, "Magenta", "Magnta", _qa_magenta),
    (6, "MonoHi", "MonoHi", _qa_mono_hi),
    (7, "Sepia", "Sepia", _qa_sepia),
    (8, "InvertCh", "Invert", _qa_invert_ch),
)

TEST_PACK_VIDEO_PRESETS: tuple[
    tuple[int, str, str, Callable[[float, float, float], tuple[float, float, float]]], ...
] = (
    (2, "Cine Warm", "CWarm", _qa_vid_warm),
    (3, "Cine Teal", "CTeal", _qa_vid_teal),
    (4, "Vid SwapRB", "VSwap", _qa_vid_swap_rb),
    (5, "Vid Green", "VGrn", _qa_vid_green),
    (6, "Vid Magenta", "VMag", _qa_vid_magenta),
    (7, "Vid MonoHi", "VMono", _qa_vid_mono_hi),
    (8, "Vid Invert", "VInv", _qa_vid_invert),
)


def generate_test_pack(out_dir: Path) -> list[dict[str, object]]:
    """Generate 8 Photo + 7 Video distinct .ZLUT v2 files under <out_dir>/Z52/LUTS/{PHOTO,VIDEO}/."""
    root = Path(out_dir)
    results: list[dict[str, object]] = []

    for kind, flag, presets in (
        ("photo", ZLUT_FLAG_PHOTO, TEST_PACK_PHOTO_PRESETS),
        ("video", ZLUT_FLAG_VIDEO, TEST_PACK_VIDEO_PRESETS),
    ):
        subdir = "PHOTO" if kind == "photo" else "VIDEO"
        for slot, title, short_name, fn in presets:
            rel_path = f"Z52/LUTS/{subdir}/LUT{slot:02d}.ZLUT"
            dst = root / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            table = bake_rgb_fn_to_ycbcr17(fn)
            blob = pack_zlut_v2(table, name=title, short_name=short_name, flags=flag)
            dst.write_bytes(blob)
            crc = zlib.crc32(table) & 0xFFFFFFFF
            results.append(
                {
                    "kind": kind,
                    "slot": slot,
                    "rel_path": rel_path,
                    "path": str(dst),
                    "name": title,
                    "short_name": short_name,
                    "size": len(blob),
                    "crc32": f"{crc:#010x}",
                }
            )
    return results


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


def _resolve_slot_output_path(output: Path | None, slot: int, kind: str) -> Path:
    subdir = "VIDEO" if kind == "video" else "PHOTO"
    rel = Path("Z52") / "LUTS" / subdir / f"LUT{slot:02d}.ZLUT"
    if output is None:
        return rel
    if output.is_dir() or output.suffix == "":
        return output / rel
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert Adobe .cube 3D LUTs to Z5 II 17^3 YCbCr .ZLUT v2 (or v1 / C headers)."
    )
    parser.add_argument("input", nargs="?", type=Path, help="Input .cube 3D LUT file")
    parser.add_argument(
        "-o",
        "--output",
        "--out-h",
        dest="output",
        type=Path,
        help="Output file (.zlut/.h) or SD root directory when combined with --slot",
    )
    parser.add_argument(
        "--v1",
        action="store_true",
        help="Emit legacy .ZLUT v1 (16 B header, 14,755 B) instead of default v2 (64 B header, 14,803 B)",
    )
    parser.add_argument(
        "--title",
        "--name",
        dest="title",
        default=None,
        help="Display title stored in .ZLUT v2 header (up to 31 ASCII chars; defaults to .cube TITLE)",
    )
    parser.add_argument(
        "--short-name",
        dest="short_name",
        default=None,
        help="Short parent-menu label stored in .ZLUT v2 header (<=6 ASCII chars; auto-derived if omitted)",
    )
    parser.add_argument(
        "--slot",
        type=int,
        choices=range(1, 9),
        metavar="1..8",
        default=None,
        help="Target LUT slot (Photo: 1..8, Video: 2..8). Auto-resolves Z52/LUTS/{PHOTO,VIDEO}/LUT0k.ZLUT.",
    )
    parser.add_argument(
        "--kind",
        choices=("photo", "video"),
        default=None,
        help="Target LUT kind (sets v2 flags bit0=photo / bit1=video and directory for --slot)",
    )
    parser.add_argument("--symbol", default="k_z52_custom_lut", help="C array symbol name when writing .h")
    parser.add_argument(
        "--gen-builtin",
        action="store_true",
        help=f"Generate built-in 3D LUT header (default: {DEFAULT_BUILTIN_HEADER})",
    )
    parser.add_argument(
        "--gen-test-pack",
        type=Path,
        metavar="DIR",
        default=None,
        help="Generate 8 Photo + 7 Video visually distinct .ZLUT v2 QA files under DIR/Z52/LUTS/{PHOTO,VIDEO}/",
    )
    parser.add_argument(
        "--inspect",
        type=Path,
        metavar="ZLUT",
        default=None,
        help="Inspect and verify CRC32 of an existing .ZLUT v1/v2 file",
    )
    args = parser.parse_args(argv)

    if args.inspect is not None:
        zf = unpack_zlut(args.inspect.read_bytes())
        print(
            f"{args.inspect}: v{zf.version} grid={zf.grid} cs={zf.cs} hdr={zf.hdr_size} "
            f"crc32={zf.crc32:#010x} flags={zf.flags:#x} name={zf.name!r} short={zf.short_name!r}"
        )
        return 0

    if args.gen_builtin:
        target = args.output or DEFAULT_BUILTIN_HEADER
        emit_builtin_header(target)
        print(f"Generated {target} ({len(BUILTIN_PRESETS)} x {TABLE_BYTES} B)")
        return 0

    if args.gen_test_pack is not None:
        items = generate_test_pack(args.gen_test_pack)
        for item in items:
            print(
                f"  [{item['kind']:5s} S{item['slot']}] {item['rel_path']} "
                f"({item['size']} B, crc={item['crc32']}, name={item['name']!r}, short={item['short_name']!r})"
            )
        print(f"Generated {len(items)} .ZLUT v2 files under {args.gen_test_pack}")
        return 0

    if not args.input:
        parser.error("Provide <input.cube> (with -o or --slot), or use --gen-builtin / --gen-test-pack / --inspect")

    kind = args.kind
    if args.slot is not None:
        effective_kind = kind or "photo"
        if effective_kind == "video" and args.slot == 1:
            parser.error("--slot 1 is reserved for built-in Rec.709 when --kind video; use --slot 2..8")
        out_path = _resolve_slot_output_path(args.output, args.slot, effective_kind)
    else:
        if args.output is None:
            parser.error("Provide -o <output.zlut|output.h> or --slot <1..8>")
        out_path = args.output
        effective_kind = kind

    cube = parse_cube_file(args.input)
    table = cube_to_ycbcr17(cube)
    title = args.title if args.title is not None else cube.title
    short_name = args.short_name if args.short_name is not None else derive_short_name(title)

    if effective_kind == "photo":
        flags = ZLUT_FLAG_PHOTO
    elif effective_kind == "video":
        flags = ZLUT_FLAG_VIDEO
    else:
        flags = ZLUT_FLAG_PHOTO | ZLUT_FLAG_VIDEO

    if out_path.suffix.lower() == ".h":
        emit_single_c_header(table, out_path, symbol=args.symbol, title=title)
        print(f"Converted {args.input} ({cube.size}^3 '{title}') -> {out_path} ({len(table)} B C header)")
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.v1:
            blob = pack_zlut(table)
            ver_tag = "v1"
        else:
            blob = pack_zlut_v2(table, name=title, short_name=short_name, flags=flags)
            ver_tag = f"v2 name={_sanitize_ascii_str(title, ZLUT_NAME_MAX_CHARS)!r} short={_sanitize_ascii_str(short_name, ZLUT_SHORT_MAX_CHARS)!r}"
        out_path.write_bytes(blob)
        print(f"Converted {args.input} ({cube.size}^3 '{cube.title}') -> {out_path} ({len(blob)} B, {ver_tag})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

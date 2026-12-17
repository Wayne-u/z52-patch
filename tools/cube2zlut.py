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
ZLUT_VERSION_V3 = 3
ZLUT_VERSION = ZLUT_VERSION_V3
ZLUT_HDR_SIZE_V3 = 64
ZLUT_VA_BUNDLE_SIZE = 448
ZLUT_VA_BUNDLE_MAGIC = 0x56414654  # "VAFT"
ZLUT_FILE_SIZE_V3 = ZLUT_HDR_SIZE_V3 + TABLE_BYTES + ZLUT_VA_BUNDLE_SIZE  # 15,251 bytes
ZLUT_CS_YCBCR_BT601_FULL = 1

ZLUT_FLAG_PHOTO = 1 << 0
ZLUT_FLAG_VIDEO = 1 << 1
ZLUT_FLAG_VA_PREFIT = 1 << 2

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
    """Parsed .ZLUT v1, v2, or v3 binary container."""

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
    va_bundle: bytes = b""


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


def pack_zlut_v3(
    table: bytes,
    va_bundle: bytes,
    name: str = "",
    short_name: str = "",
    flags: int = ZLUT_FLAG_VIDEO | ZLUT_FLAG_VA_PREFIT,
) -> bytes:
    """Pack a 17^3 YCbCr table + 448 B host pre-fitted EXPEED 7 DISP VA bundle into .ZLUT v3 (15,251 B)."""
    if len(table) != TABLE_BYTES:
        raise ValueError(f"Expected {TABLE_BYTES} bytes, got {len(table)}")
    if len(va_bundle) != ZLUT_VA_BUNDLE_SIZE:
        raise ValueError(f"Expected {ZLUT_VA_BUNDLE_SIZE}-byte VA bundle, got {len(va_bundle)}")
    crc = zlib.crc32(table) & 0xFFFFFFFF
    va_magic, va_crc = struct.unpack_from("<II", va_bundle, 0)
    if va_magic != ZLUT_VA_BUNDLE_MAGIC or va_crc != crc:
        raise ValueError(f"VA bundle magic/crc mismatch: magic={va_magic:#x} crc={va_crc:#x} != {crc:#x}")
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
        ZLUT_VERSION_V3,
        GRID_SIZE,
        ZLUT_CS_YCBCR_BT601_FULL,
        ZLUT_HDR_SIZE_V3,
        crc,
        name_field,
        short_field,
        (flags | ZLUT_FLAG_VA_PREFIT) & 0xFFFFFFFF,
        0,
    )
    assert len(header) == ZLUT_HDR_SIZE_V3
    return header + table + va_bundle


def unpack_zlut(raw: bytes) -> ZlutFile:
    """Parse and validate a .ZLUT v3 (15,251 B) binary container."""
    if len(raw) != ZLUT_FILE_SIZE_V3:
        raise ValueError(f"Invalid .ZLUT v3 size: {len(raw)} B (expected {ZLUT_FILE_SIZE_V3})")
    magic, version, grid, cs, hdr_size, crc = struct.unpack_from("<4sHHHHI", raw, 0)
    if magic != ZLUT_MAGIC:
        raise ValueError(f"Bad .ZLUT magic: {magic!r}")
    if version != ZLUT_VERSION_V3:
        raise ValueError(f"Unsupported .ZLUT version: {version} (expected {ZLUT_VERSION_V3})")
    if grid != GRID_SIZE:
        raise ValueError(f"Unsupported .ZLUT grid size: {grid} (expected {GRID_SIZE})")
    if cs != ZLUT_CS_YCBCR_BT601_FULL:
        raise ValueError(f"Unsupported .ZLUT colorspace: {cs} (expected {ZLUT_CS_YCBCR_BT601_FULL})")
    if hdr_size != ZLUT_HDR_SIZE_V3:
        raise ValueError(f"Invalid v3 hdr_size: {hdr_size} (expected {ZLUT_HDR_SIZE_V3})")

    name_raw, short_raw, flags, reserved = struct.unpack_from("<32s8sII", raw, 16)
    name = name_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    short_name = short_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    table = raw[ZLUT_HDR_SIZE_V3 : ZLUT_HDR_SIZE_V3 + TABLE_BYTES]
    va_bundle = raw[ZLUT_HDR_SIZE_V3 + TABLE_BYTES :]

    actual_crc = zlib.crc32(table) & 0xFFFFFFFF
    if actual_crc != crc:
        raise ValueError(f".ZLUT CRC32 mismatch: header={crc:#010x} actual={actual_crc:#010x}")

    va_magic, va_crc = struct.unpack_from("<II", va_bundle, 0)
    if va_magic != ZLUT_VA_BUNDLE_MAGIC or va_crc != crc:
        raise ValueError(f"Invalid v3 VA bundle header: magic={va_magic:#x} crc={va_crc:#x}")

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
        va_bundle=va_bundle,
    )


# ---- Offline EXPEED 7 DISP View Assist Pre-Fitter (.ZLUT v3) ----

_VA_CRA_X_STOCK = tuple(32 * i for i in range(1, 32))
_VA_CRB_X_STOCK = (
    2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512,
    768, 1024, 1536, 2048, 2560, 3072, 3584, 4096, 4608, 5120, 5632, 6144, 6656, 7168, 7680,
)
_VA_CRB_KNOTS = (0.0,) + tuple(x / 8192.0 for x in _VA_CRB_X_STOCK) + (1.0,)
_VA_EVF_PANEL_MAT = (
    (892.0 / 1024.0, 123.0 / 1024.0, 9.0 / 1024.0),
    (6.0 / 1024.0, 1041.0 / 1024.0, -23.0 / 1024.0),
    (6.0 / 1024.0, -19.0 / 1024.0, 1037.0 / 1024.0),
)
_VA_CRB_M0_EVF_Y = (
    0, 256, 342, 404, 456, 540, 608, 720, 812, 962, 1084, 1284, 1448, 1714, 1934, 2288,
    2580, 3056, 3444, 4078, 4598, 5046, 5444, 5804, 6138, 6446, 6736, 7008, 7266, 7514, 7748, 7974, 8190,
)
_VA_CRA_SRGB_Y = (
    0, 20, 42, 74, 118, 172, 240, 322, 416, 526, 652, 792, 950, 1124, 1316, 1526,
    1754, 2000, 2266, 2550, 2854, 3180, 3526, 3892, 4280, 4690, 5122, 5576, 6052, 6552, 7076, 7622, 8192,
)
_VA_LOG_PROFILES = {
    "linear":  (0, (0.0, 1.0)),
    "sdr":     (1, (0.0, 1.0)),
    "slog3":   (2, (0.093, 0.90)),
    "nlog":    (3, (0.125, 0.95)),
    "log3g10": (4, (0.00, 0.85)),
    "exp2":    (5, (0.04, 0.95)),
}


def _va_cra_y_for_profile(profile_name: str) -> list[int]:
    if profile_name == "linear":
        return [int(round(8192.0 * i / 32.0)) for i in range(33)]
    if profile_name == "sdr":
        return list(_VA_CRA_SRGB_Y)
    if profile_name == "slog3":
        def eotf(u: float) -> float:
            c = u * 1023.0
            if c >= 171.2102946929:
                return max(0.0, (10.0 ** ((c - 420.0) / 261.5)) * 0.19 - 0.01)
            return max(0.0, (c - 95.0) * 0.01125 / (171.2102946929 - 95.0))
        raw = [eotf(i / 32.0) for i in range(33)]
    elif profile_name == "nlog":
        def eotf(u: float) -> float:
            c = u * 1023.0
            if c < 452.0:
                return max(0.0, (c / 650.0) ** 3.0 - 0.0075)
            return math.exp((c - 619.0) / 150.0)
        raw = [eotf(i / 32.0) for i in range(33)]
    elif profile_name == "log3g10":
        def eotf(u: float) -> float:
            return max(0.0, (10.0 ** (u / 0.224282) - 1.0) / 155.975327 - 0.01)
        raw = [eotf(i / 32.0) for i in range(33)]
    else:  # exp2
        raw = [(10.0 ** (2.0 * i / 32.0) - 1.0) / 99.0 for i in range(33)]
    peak = max(raw[-1], 1e-6)
    out = [min(8192, max(0, int(round(8192.0 * v / peak)))) for v in raw]
    out[0] = 0
    out[-1] = 8192
    return out


def _va_eval_cra(cra_y: list[int], u: float) -> float:
    u = clamp01(u)
    pos = u * 32.0
    i = min(31, int(pos))
    f = pos - i
    return (cra_y[i] + (cra_y[i + 1] - cra_y[i]) * f) / 8192.0


def _va_eval_crb(crb_y: list[float], x: float) -> float:
    if x <= 0.0:
        return crb_y[0]
    if x >= 1.0:
        return crb_y[32]
    # Binary search in _VA_CRB_KNOTS
    lo, hi = 0, 32
    while hi - lo > 1:
        mid = (lo + hi) >> 1
        if x < _VA_CRB_KNOTS[mid]:
            hi = mid
        else:
            lo = mid
    dx = _VA_CRB_KNOTS[hi] - _VA_CRB_KNOTS[lo]
    t = (x - _VA_CRB_KNOTS[lo]) / dx if dx > 0.0 else 0.0
    return crb_y[lo] + (crb_y[hi] - crb_y[lo]) * t


def _va_inv_crb(crb_y: list[float], y: float) -> float:
    if y <= crb_y[0]:
        return _VA_CRB_KNOTS[0]
    if y >= crb_y[32]:
        return _VA_CRB_KNOTS[32]
    for i in range(32):
        y0, y1 = crb_y[i], crb_y[i + 1]
        if y <= y1 or i == 31:
            dy = y1 - y0
            t = (y - y0) / dy if dy > 1e-7 else 0.0
            return _VA_CRB_KNOTS[i] + (_VA_CRB_KNOTS[i + 1] - _VA_CRB_KNOTS[i]) * clamp01(t)
    return 1.0


def _srgb_to_lab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    def to_lin(v: float) -> float:
        v = clamp01(v)
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = to_lin(rgb[0]), to_lin(rgb[1]), to_lin(rgb[2])
    x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = 0.0193339 * r + 0.1191920 * g + 0.9503041 * b
    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t + 16.0 / 116.0)
    fx, fy, fz = f(x / 0.95047), f(y), f(z / 1.08883)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def _ciede2000(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cbar = 0.5 * (C1 + C2)
    G = 0.5 * (1.0 - math.sqrt((Cbar ** 7) / (Cbar ** 7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + G) * a1, (1.0 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360.0 if C1p > 1e-12 else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360.0 if C2p > 1e-12 else 0.0
    dLp, dCp = L2 - L1, C2p - C1p
    if C1p * C2p == 0.0:
        dhp = 0.0
    else:
        dh = h2p - h1p
        if dh > 180.0:
            dh -= 360.0
        elif dh < -180.0:
            dh += 360.0
        dhp = dh
    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp * 0.5))
    Lbarp, Cbarp = 0.5 * (L1 + L2), 0.5 * (C1p + C2p)
    if C1p * C2p == 0.0:
        hbarp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        hbarp = 0.5 * (h1p + h2p)
    elif h1p + h2p < 360.0:
        hbarp = 0.5 * (h1p + h2p + 360.0)
    else:
        hbarp = 0.5 * (h1p + h2p - 360.0)
    T = (
        1.0
        - 0.17 * math.cos(math.radians(hbarp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * hbarp))
        + 0.32 * math.cos(math.radians(3.0 * hbarp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * hbarp - 63.0))
    )
    dtheta = 30.0 * math.exp(-(((hbarp - 275.0) / 25.0) ** 2))
    RC = 2.0 * math.sqrt((Cbarp ** 7) / (Cbarp ** 7 + 25.0 ** 7))
    SL = 1.0 + (0.015 * ((Lbarp - 50.0) ** 2)) / math.sqrt(20.0 + (Lbarp - 50.0) ** 2)
    SC = 1.0 + 0.045 * Cbarp
    SH = 1.0 + 0.015 * Cbarp * T
    RT = -math.sin(math.radians(2.0 * dtheta)) * RC
    return math.sqrt((dLp / SL) ** 2 + (dCp / SC) ** 2 + (dHp / SH) ** 2 + RT * (dCp / SC) * (dHp / SH))


def _solve3x3(A: list[list[float]], b: list[float]) -> list[float]:
    M = [A[i][:] + [b[i]] for i in range(3)]
    for i in range(3):
        piv = max(range(i, 3), key=lambda r: abs(M[r][i]))
        M[i], M[piv] = M[piv], M[i]
        d = M[i][i]
        if abs(d) < 1e-12:
            return [1.0 if k == i else 0.0 for k in range(3)]
        for j in range(i, 4):
            M[i][j] /= d
        for k in range(3):
            if k != i:
                f = M[k][i]
                for j in range(i, 4):
                    M[k][j] -= f * M[i][j]
    return [M[i][3] for i in range(3)]


def _pack_va_curve128(ys_33: list[int], xs_31: tuple[int, ...]) -> bytes:
    return struct.pack("<33H31H", *ys_33, *xs_31)


def _pack_va_mat24_and_rescale(
    mat: list[list[float]],
    crb_y_norm: list[float],
    max_q10: int = 2040,
) -> tuple[bytes, list[float]]:
    peak = max(abs(v) for row in mat for v in row)
    limit = max_q10 / 1024.0
    alpha = (limit / peak) if peak > limit else 1.0
    q10: list[int] = []
    for row in mat:
        for v in row:
            q = max(-2048, min(2047, int(round(v * alpha * 1024.0))))
            q10.append(q)
    if alpha < 1.0:
        crb_out = [_va_eval_crb(crb_y_norm, k / alpha) for k in _VA_CRB_KNOTS]
    else:
        crb_out = list(crb_y_norm)
    mat24 = b"\x01\x01" + struct.pack("<9h", *q10) + b"\x01\x00\x00\x00"
    return mat24, crb_out


_VA_709_TO_SG3C = (
    (0.645721, 0.259112, 0.095167),
    (0.087539, 0.759656, 0.152805),
    (0.036954, 0.129285, 0.833761),
)
_VA_709_TO_2020 = (
    (0.627404, 0.329283, 0.043313),
    (0.069097, 0.919540, 0.011362),
    (0.016391, 0.088013, 0.895595),
)
_VA_709_TO_RWG = (
    (0.544632, 0.371170, 0.084198),
    (0.061394, 0.785051, 0.153555),
    (0.019937, 0.149927, 0.830136),
)

# Real-world Macbeth 18 chromatic + extended skin tones (sRGB 0..1)
_VA_REAL_COLORS_SRGB = (
    # Skin tones (higher weight)
    ((0.451, 0.322, 0.267), 2.5),  # Dark Skin
    ((0.761, 0.588, 0.510), 2.5),  # Light Skin
    ((0.839, 0.659, 0.525), 2.5),  # Warm Skin
    ((0.910, 0.776, 0.698), 2.5),  # Fair Skin
    # Natural & ColorChecker chromatic
    ((0.384, 0.478, 0.616), 1.5),  # Blue Sky
    ((0.341, 0.424, 0.263), 1.5),  # Foliage
    ((0.522, 0.502, 0.694), 1.2),  # Blue Flower
    ((0.404, 0.741, 0.667), 1.2),  # Bluish Green
    ((0.839, 0.494, 0.173), 1.5),  # Orange
    ((0.314, 0.357, 0.651), 1.2),  # Purplish Blue
    ((0.757, 0.353, 0.388), 1.5),  # Moderate Red
    ((0.369, 0.235, 0.424), 1.2),  # Purple
    ((0.616, 0.737, 0.251), 1.5),  # Yellow Green
    ((0.878, 0.639, 0.180), 1.5),  # Orange Yellow
    # Vivid primaries (Rec.709 gamut)
    ((0.784, 0.188, 0.204), 1.2),  # Red
    ((0.220, 0.643, 0.298), 1.2),  # Green
    ((0.188, 0.282, 0.698), 1.2),  # Blue
    ((0.925, 0.808, 0.149), 1.2),  # Yellow
    ((0.125, 0.659, 0.800), 1.2),  # Cyan
    ((0.753, 0.267, 0.596), 1.2),  # Magenta
)


def _va_encode_log_val(mode: str, x: float) -> float:
    x = max(0.0, x)
    if mode == "slog3":
        if x >= 0.01125:
            c = 420.0 + math.log10((x + 0.01) / 0.19) * 261.5
        else:
            c = x * (171.2102946929 - 95.0) / 0.01125 + 95.0
        return clamp01(c / 1023.0)
    if mode == "nlog":
        if x < 0.328:
            c = 650.0 * ((x + 0.0075) ** (1.0 / 3.0))
        else:
            c = 150.0 * math.log(x) + 619.0
        return clamp01(c / 1023.0)
    if mode == "log3g10":
        xp = x + 0.01
        y = xp * 15.1927 if xp < 0.0 else 0.224282 * math.log10(xp * 155.975327 + 1.0)
        return clamp01(y)
    return clamp01(x)


def _va_build_samples(
    rgb_fn: Callable[[float, float, float], tuple[float, float, float]],
    mode: str,
    lo: float,
    hi: float,
) -> list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]]:
    samples: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]] = []

    if mode in ("slog3", "nlog", "log3g10"):
        mat = _VA_709_TO_SG3C if mode == "slog3" else (_VA_709_TO_2020 if mode == "nlog" else _VA_709_TO_RWG)
        # 25 neutral greyscale samples across realistic exposure range (-5 to +5.5 stops)
        for i in range(25):
            u = lo + (hi - lo) * i / 24.0
            rgb_out = rgb_fn(u, u, u)
            samples.append(((u, u, u), rgb_out, _srgb_to_lab(rgb_out), 2.5))
        # Real-world Rec.709/skin/ColorChecker colors across 5 realistic exposure stops (-2 to +2.3 stops)
        for srgb, w_base in _VA_REAL_COLORS_SRGB:
            lin709 = tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in srgb)
            g_lin = (
                mat[0][0] * lin709[0] + mat[0][1] * lin709[1] + mat[0][2] * lin709[2],
                mat[1][0] * lin709[0] + mat[1][1] * lin709[1] + mat[1][2] * lin709[2],
                mat[2][0] * lin709[0] + mat[2][1] * lin709[1] + mat[2][2] * lin709[2],
            )
            for exp_gain, ew in ((0.22, 0.8), (0.55, 1.2), (1.0, 1.5), (2.2, 1.2), (4.8, 0.7)):
                rgb_in = (
                    _va_encode_log_val(mode, g_lin[0] * exp_gain),
                    _va_encode_log_val(mode, g_lin[1] * exp_gain),
                    _va_encode_log_val(mode, g_lin[2] * exp_gain),
                )
                rgb_out = rgb_fn(rgb_in[0], rgb_in[1], rgb_in[2])
                samples.append((rgb_in, rgb_out, _srgb_to_lab(rgb_out), w_base * ew))
        return samples

    # SDR / Linear / Auto-generic: 25 neutral + 5x5x5 RGB cube inside [lo..hi]
    for i in range(25):
        u = lo + (hi - lo) * i / 24.0
        rgb_out = rgb_fn(u, u, u)
        samples.append(((u, u, u), rgb_out, _srgb_to_lab(rgb_out), 2.0))
    pts = [lo + (hi - lo) * i / 4.0 for i in range(5)]
    for r in pts:
        for g in pts:
            for b in pts:
                if abs(r - g) < 1e-6 and abs(g - b) < 1e-6:
                    continue
                rgb_out = rgb_fn(r, g, b)
                samples.append(((r, g, b), rgb_out, _srgb_to_lab(rgb_out), 1.0))
    return samples


def fit_rgb_fn_to_va_bundle(
    rgb_fn: Callable[[float, float, float], tuple[float, float, float]],
    table_crc32: int,
    input_log: str = "auto",
) -> tuple[bytes, str, float]:
    """Offline high-precision EXPEED 7 DISP VA pre-fitter for any RGB->RGB transform.

    Uses real-camera gamut sampling for Log curves (Rec.709/skin/ColorChecker across -2..+2.3
    stops mapped into S-Gamut3.Cine / BT.2020 / REDWideGamutRGB) and jointly optimizes free
    33-node Curve A + 3x3 Q10 Matrix + 33-node Curve B directly on CIEDE2000, with LCD & EVF
    OLED panel compensation and 12-bit Q10 overflow rescaling baked in.

    Returns (bundle_448_bytes, best_profile_name, mean_dE00).
    """
    if input_log == "auto":
        candidates = ["slog3", "nlog", "log3g10", "sdr", "linear", "exp2"]
        sample_mode = "auto"
    elif input_log in _VA_LOG_PROFILES:
        candidates = [input_log, "exp2", "sdr"] if input_log in ("slog3", "nlog", "log3g10") else [input_log, "linear"]
        sample_mode = input_log
    else:
        raise ValueError(f"Unknown input_log: {input_log!r}")

    best_score = 1e9
    best_result: tuple[str, int, list[float], list[list[float]], list[float], float] | None = None

    # Build shared sample set when input_log is explicit so all candidates are scored fairly
    shared_samples = None
    if sample_mode != "auto":
        _, (s_lo, s_hi) = _VA_LOG_PROFILES[sample_mode]
        shared_samples = _va_build_samples(rgb_fn, sample_mode, s_lo, s_hi)

    for pname in candidates:
        pid, (lo, hi) = _VA_LOG_PROFILES[pname]
        cra_f = [v / 8192.0 for v in _va_cra_y_for_profile(pname)]
        samples = shared_samples if shared_samples is not None else _va_build_samples(rgb_fn, pname, lo, hi)

        def eval_cra_f(cf: list[float], u: float) -> float:
            pos = clamp01(u) * 32.0
            i = min(31, int(pos))
            return cf[i] + (cf[i + 1] - cf[i]) * (pos - i)

        a_list = [(eval_cra_f(cra_f, s[0][0]), eval_cra_f(cra_f, s[0][1]), eval_cra_f(cra_f, s[0][2])) for s in samples]

        # Initialize Curve B from neutral samples (first 25)
        M = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        neut_a = [a_list[i][0] for i in range(25)]
        neut_y = [(samples[i][1][0] + samples[i][1][1] + samples[i][1][2]) / 3.0 for i in range(25)]
        crb_y = []
        for k in _VA_CRB_KNOTS:
            if k <= neut_a[0]:
                crb_y.append(neut_y[0])
            elif k >= neut_a[-1]:
                crb_y.append(neut_y[-1])
            else:
                val = neut_y[-1]
                for j in range(24):
                    if k <= neut_a[j + 1]:
                        da = neut_a[j + 1] - neut_a[j]
                        t = (k - neut_a[j]) / da if da > 1e-7 else 0.0
                        val = neut_y[j] + (neut_y[j + 1] - neut_y[j]) * t
                        break
                crb_y.append(clamp01(val))
        for i in range(1, 33):
            if crb_y[i] < crb_y[i - 1]:
                crb_y[i] = crb_y[i - 1]

        # Stage 1: Alternating M + Curve B least-squares (6 iterations)
        for _ in range(6):
            AtA = [[1e-4 if i == j else 0.0 for j in range(3)] for i in range(3)]
            Atb = [[0.0, 0.0, 0.0] for _ in range(3)]
            for a, s in zip(a_list, samples):
                w = s[3]
                yt = (_va_inv_crb(crb_y, s[1][0]), _va_inv_crb(crb_y, s[1][1]), _va_inv_crb(crb_y, s[1][2]))
                for r in range(3):
                    for c in range(3):
                        AtA[r][c] += w * a[r] * a[c]
                    for ch in range(3):
                        Atb[ch][r] += w * a[r] * yt[ch]
            M = [_solve3x3(AtA, Atb[ch]) for ch in range(3)]

            num = [0.0] * 33
            den = [0.0] * 33
            for a, s in zip(a_list, samples):
                w = s[3]
                for ch in range(3):
                    v = clamp01(M[ch][0] * a[0] + M[ch][1] * a[1] + M[ch][2] * a[2])
                    lo_k, hi_k = 0, 32
                    while hi_k - lo_k > 1:
                        mid = (lo_k + hi_k) >> 1
                        if v < _VA_CRB_KNOTS[mid]:
                            hi_k = mid
                        else:
                            lo_k = mid
                    dx = _VA_CRB_KNOTS[hi_k] - _VA_CRB_KNOTS[lo_k]
                    t = (v - _VA_CRB_KNOTS[lo_k]) / dx if dx > 0.0 else 0.0
                    num[lo_k] += w * (1.0 - t) * s[1][ch]
                    den[lo_k] += w * (1.0 - t)
                    num[hi_k] += w * t * s[1][ch]
                    den[hi_k] += w * t
            for k in range(33):
                if den[k] > 1e-6:
                    crb_y[k] = clamp01(0.75 * (num[k] / den[k]) + 0.25 * crb_y[k])
            for k in range(1, 33):
                if crb_y[k] < crb_y[k - 1]:
                    crb_y[k] = crb_y[k - 1]

        # Stage 2: Joint CIEDE2000 perceptual refinement of M, free 33-node Curve B, and free 33-node Curve A
        wtot = sum(s[3] for s in samples)

        def eval_de00_full(cf: list[float], mat: list[list[float]], cb: list[float]) -> float:
            tot = 0.0
            for s in samples:
                a0 = eval_cra_f(cf, s[0][0])
                a1 = eval_cra_f(cf, s[0][1])
                a2 = eval_cra_f(cf, s[0][2])
                r_hat = _va_eval_crb(cb, mat[0][0] * a0 + mat[0][1] * a1 + mat[0][2] * a2)
                g_hat = _va_eval_crb(cb, mat[1][0] * a0 + mat[1][1] * a1 + mat[1][2] * a2)
                b_hat = _va_eval_crb(cb, mat[2][0] * a0 + mat[2][1] * a1 + mat[2][2] * a2)
                tot += s[3] * _ciede2000(s[2], _srgb_to_lab((r_hat, g_hat, b_hat)))
            return tot / wtot

        def eval_de00_cached(al: list[tuple[float, float, float]], mat: list[list[float]], cb: list[float]) -> float:
            tot = 0.0
            for a, s in zip(al, samples):
                r_hat = _va_eval_crb(cb, mat[0][0] * a[0] + mat[0][1] * a[1] + mat[0][2] * a[2])
                g_hat = _va_eval_crb(cb, mat[1][0] * a[0] + mat[1][1] * a[1] + mat[1][2] * a[2])
                b_hat = _va_eval_crb(cb, mat[2][0] * a[0] + mat[2][1] * a[1] + mat[2][2] * a[2])
                tot += s[3] * _ciede2000(s[2], _srgb_to_lab((r_hat, g_hat, b_hat)))
            return tot / wtot

        cur_de = eval_de00_cached(a_list, M, crb_y)
        # Quick M pass for candidate screening
        for step in (0.06, 0.025):
            for r in range(3):
                for c in range(3):
                    orig = M[r][c]
                    for sgn in (-1.0, 1.0):
                        M[r][c] = orig + sgn * step
                        cand_de = eval_de00_cached(a_list, M, crb_y)
                        if cand_de < cur_de - 1e-4:
                            cur_de = cand_de
                            orig = M[r][c]
                    M[r][c] = orig

        if cur_de < best_score:
            best_score = cur_de
            best_result = (pname, pid, list(cra_f), [row[:] for row in M], list(crb_y), cur_de)

    assert best_result is not None
    pname, pid, cra_f, best_M, best_crb_y, cur_de = best_result

    # Deep joint CIEDE2000 polish on the winning candidate (Curve A + M + Curve B)
    _, (w_lo, w_hi) = _VA_LOG_PROFILES[pname]
    samples = shared_samples if shared_samples is not None else _va_build_samples(rgb_fn, pname, w_lo, w_hi)
    wtot = sum(s[3] for s in samples)

    def eval_cra_w(cf: list[float], u: float) -> float:
        pos = clamp01(u) * 32.0
        i = min(31, int(pos))
        return cf[i] + (cf[i + 1] - cf[i]) * (pos - i)

    def eval_de_w(al: list[tuple[float, float, float]], mat: list[list[float]], cb: list[float]) -> float:
        tot = 0.0
        for a, s in zip(al, samples):
            r_hat = _va_eval_crb(cb, mat[0][0] * a[0] + mat[0][1] * a[1] + mat[0][2] * a[2])
            g_hat = _va_eval_crb(cb, mat[1][0] * a[0] + mat[1][1] * a[1] + mat[1][2] * a[2])
            b_hat = _va_eval_crb(cb, mat[2][0] * a[0] + mat[2][1] * a[1] + mat[2][2] * a[2])
            tot += s[3] * _ciede2000(s[2], _srgb_to_lab((r_hat, g_hat, b_hat)))
        return tot / wtot

    a_list = [(eval_cra_w(cra_f, s[0][0]), eval_cra_w(cra_f, s[0][1]), eval_cra_w(cra_f, s[0][2])) for s in samples]
    cur_de = eval_de_w(a_list, best_M, best_crb_y)

    # 2 outer rounds of joint (M -> Curve B -> Curve A) CIEDE2000 optimization
    for outer in range(2):
        # 1. Refine 3x3 M
        for step in ((0.03, 0.012, 0.005) if outer == 0 else (0.012, 0.004)):
            for r in range(3):
                for c in range(3):
                    orig = best_M[r][c]
                    for sgn in (-1.0, 1.0):
                        best_M[r][c] = orig + sgn * step
                        cand = eval_de_w(a_list, best_M, best_crb_y)
                        if cand < cur_de - 1e-4:
                            cur_de = cand
                            orig = best_M[r][c]
                    best_M[r][c] = orig

        # 2. Refine 33-node monotone Curve B directly on CIEDE2000
        for step in ((0.025, 0.010) if outer == 0 else (0.008,)):
            for k in range(33):
                lo_b = 0.0 if k == 0 else best_crb_y[k - 1]
                hi_b = 1.0 if k == 32 else best_crb_y[k + 1]
                orig = best_crb_y[k]
                for sgn in (-1.0, 1.0):
                    nv = max(lo_b, min(hi_b, orig + sgn * step))
                    if abs(nv - orig) < 1e-6:
                        continue
                    best_crb_y[k] = nv
                    cand = eval_de_w(a_list, best_M, best_crb_y)
                    if cand < cur_de - 1e-4:
                        cur_de = cand
                        orig = nv
                best_crb_y[k] = orig

        # 3. Refine 31 interior monotone Curve A nodes directly on CIEDE2000
        for step in ((0.020, 0.008) if outer == 0 else (0.006,)):
            for k in range(1, 32):
                lo_a = cra_f[k - 1]
                hi_a = cra_f[k + 1]
                orig = cra_f[k]
                for sgn in (-1.0, 1.0):
                    nv = max(lo_a, min(hi_a, orig + sgn * step))
                    if abs(nv - orig) < 1e-6:
                        continue
                    cra_f[k] = nv
                    cand_a = [(eval_cra_w(cra_f, s[0][0]), eval_cra_w(cra_f, s[0][1]), eval_cra_w(cra_f, s[0][2])) for s in samples]
                    cand = eval_de_w(cand_a, best_M, best_crb_y)
                    if cand < cur_de - 1e-4:
                        cur_de = cand
                        orig = nv
                        a_list = cand_a
                cra_f[k] = orig

    cra_y = [min(8192, max(0, int(round(v * 8192.0)))) for v in cra_f]
    cra_y[0] = 0
    cra_y[32] = 8192
    mean_de00 = cur_de

    # Pack Curve A (128 B)
    cra_128 = _pack_va_curve128(cra_y, _VA_CRA_X_STOCK)

    # Pack LCD matrix (24 B) + LCD Curve B (128 B) with Q10 overflow rescaling
    mat_lcd_24, crb_lcd_norm = _pack_va_mat24_and_rescale(best_M, best_crb_y)
    crb_lcd_u13 = [min(8190, max(0, int(round(clamp01(y) * 8190.0)))) for y in crb_lcd_norm]
    curb_lcd_128 = _pack_va_curve128(crb_lcd_u13, _VA_CRB_X_STOCK)

    # Pack EVF OLED matrix = K_EVF_PANEL_MAT @ best_M (24 B) + EVF Curve B (128 B)
    M_evf = [
        [sum(_VA_EVF_PANEL_MAT[i][k] * best_M[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]
    mat_evf_24, crb_evf_base = _pack_va_mat24_and_rescale(M_evf, best_crb_y)
    crb_evf_u13 = []
    for yl in crb_evf_base:
        lin = _va_eval_cra(list(_VA_CRA_SRGB_Y), clamp01(yl))
        # Evaluate stock EVF OLED OETF table _VA_CRB_M0_EVF_Y at `lin`
        evf_y = _va_eval_crb([v / 8190.0 for v in _VA_CRB_M0_EVF_Y], lin)
        crb_evf_u13.append(min(8190, max(0, int(round(clamp01(evf_y) * 8190.0)))))
    curb_evf_128 = _pack_va_curve128(crb_evf_u13, _VA_CRB_X_STOCK)

    de_q8 = max(0, min(0xFFFFFFFF, int(round(mean_de00 * 256.0))))
    bundle = (
        struct.pack("<IIII", ZLUT_VA_BUNDLE_MAGIC, table_crc32 & 0xFFFFFFFF, 0x100 | pid, de_q8)
        + cra_128
        + mat_lcd_24
        + mat_evf_24
        + curb_lcd_128
        + curb_evf_128
    )
    assert len(bundle) == ZLUT_VA_BUNDLE_SIZE
    return bundle, pname, mean_de00


def fit_cube_to_va_bundle(
    cube: CubeLut,
    table_crc32: int,
    input_log: str = "auto",
) -> tuple[bytes, str, float]:
    """Offline high-precision EXPEED 7 DISP VA pre-fitter directly from a parsed 33^3/65^3 CubeLut."""
    return fit_rgb_fn_to_va_bundle(lambda r, g, b: eval_cube_rgb(cube, r, g, b), table_crc32, input_log=input_log)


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
            crc = zlib.crc32(table) & 0xFFFFFFFF
            va_bundle, _, _ = fit_rgb_fn_to_va_bundle(fn, crc, input_log="sdr")
            blob = pack_zlut_v3(table, va_bundle, name=title, short_name=short_name, flags=flag | ZLUT_FLAG_VA_PREFIT)
            dst.write_bytes(blob)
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
        "--input-log",
        choices=("auto", "slog3", "nlog", "log3g10", "sdr", "linear"),
        default="auto",
        help="Input Log/SDR curve for host CIEDE2000 DISP VA pre-fitting (default: auto)",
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
        extra = ""
        if zf.version == ZLUT_VERSION_V3 and len(zf.va_bundle) == ZLUT_VA_BUNDLE_SIZE:
            _, _, prof, de_q8 = struct.unpack_from("<IIII", zf.va_bundle, 0)
            extra = f" va_prefit=prof:{prof:#x} dE00={de_q8/256.0:.2f}"
        print(
            f"{args.inspect}: v{zf.version} grid={zf.grid} cs={zf.cs} hdr={zf.hdr_size} "
            f"crc32={zf.crc32:#010x} flags={zf.flags:#x} name={zf.name!r} short={zf.short_name!r}{extra}"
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
        table_crc = zlib.crc32(table) & 0xFFFFFFFF
        va_bundle, best_prof, mean_de00 = fit_cube_to_va_bundle(cube, table_crc, input_log=args.input_log)
        blob = pack_zlut_v3(table, va_bundle, name=title, short_name=short_name, flags=flags | ZLUT_FLAG_VA_PREFIT)
        ver_tag = (
            f"v3 name={_sanitize_ascii_str(title, ZLUT_NAME_MAX_CHARS)!r} "
            f"short={_sanitize_ascii_str(short_name, ZLUT_SHORT_MAX_CHARS)!r} "
            f"prefit={best_prof} dE00={mean_de00:.2f}"
        )
        out_path.write_bytes(blob)
        print(f"Converted {args.input} ({cube.size}^3 '{cube.title}') -> {out_path} ({len(blob)} B, {ver_tag})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

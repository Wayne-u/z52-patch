#!/usr/bin/env python3
"""Convert Adobe .cube 3D LUT files for Z5 II photo and video hardware.

Supports:
  - Four quantized MIPU 2A grades per photo .ZPLUT v4 (3,264 B)
  - Converting a .cube file to a .ZLUT v3 binary (15,251 B: 64 B header + 14,739 B table + 448 B DISP VA bundle) or C header (.h)
  - Generating the two built-in Z5 II Photo 3D LUTs into features/photo/photo_lut/photo_lut_tables.h
    via `--gen-builtin`
  - Generating an automated QA test pack (8 Photo + 7 Video .ZLUT v3 files) via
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
import random
from itertools import product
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
ZLUT_VERSION_V4 = 4
ZLUT_VERSION = ZLUT_VERSION_V3
ZLUT_HDR_SIZE_V3 = 64
ZLUT_HDR_SIZE_V4 = 64
ZLUT_VA_BUNDLE_SIZE = 448
ZLUT_VA_BUNDLE_MAGIC = 0x56414654  # "VAFT"
ZLUT_FILE_SIZE_V3 = ZLUT_HDR_SIZE_V3 + TABLE_BYTES + ZLUT_VA_BUNDLE_SIZE  # 15,251 bytes
ZLUT_MIPU_GRADE_SIZE = 800  # sizeof(z52_mipu_grade_t)
ZLUT_V4_GRADE_COUNT = 4     # 25%, 50%, 75%, 100%
ZLUT_V4_STRENGTHS = (0.25, 0.50, 0.75, 1.00)
ZLUT_V4_PAYLOAD_SIZE = ZLUT_MIPU_GRADE_SIZE * ZLUT_V4_GRADE_COUNT  # 3,200 bytes
ZLUT_FILE_SIZE_V4 = ZLUT_HDR_SIZE_V4 + ZLUT_V4_PAYLOAD_SIZE        # 3,264 bytes
ZLUT_CS_YCBCR_BT601_FULL = 1

ZLUT_FLAG_PHOTO = 1 << 0
ZLUT_FLAG_VIDEO = 1 << 1
ZLUT_FLAG_VA_PREFIT = 1 << 2
ZLUT_FLAG_MIPU_PREFIT = 1 << 3

ZLUT_BASE_PROFILES: dict[str, int] = {
    "any": 0,
    "neutral": 1,
}
ZLUT_BASE_PROFILE_NAMES: dict[int, str] = {
    0: "any",
    1: "neutral",
    2: "flat (legacy)",
    3: "standard (legacy)",
    4: "custom_log (legacy)",
    5: "wl_flat (legacy)",
}

MIPU_GRADE_VALID = 1 << 0
MIPU_GRADE_MONO = 1 << 1
_MIPU_GRADE_STRUCT = struct.Struct("<9hH195HH192hI")
assert _MIPU_GRADE_STRUCT.size == ZLUT_MIPU_GRADE_SIZE
_ZLUT_V4_HDR_STRUCT = struct.Struct("<4sHHBBHI32s8sIHH")
assert _ZLUT_V4_HDR_STRUCT.size == ZLUT_HDR_SIZE_V4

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
    """Parsed .ZLUT v3 (Video/DISP) or v4 (Photo 2A MIPU hardware grade pack) container."""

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
    base_profile: int = 0
    de00_mean: float = 0.0
    de00_p95: float = 0.0
    de00_skin: float = 0.0
    grades: tuple[bytes, ...] = ()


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


def parse_cube_text(text: str, default_title: str = "Untitled", *, full_range: bool = False) -> CubeLut:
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
            if rest and not rest.lower().startswith("generated by"):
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
            if full_range and (not upper.startswith("LUT_3D_INPUT_RANGE") or
                               tuple(map(float, line.split()[1:])) != (0.0, 1.0)):
                raise ValueError(f"Line {lineno}: requires full-range 3D input")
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

    if full_range:
        if domain_min != (0.0,) * 3 or domain_max != (1.0,) * 3:
            raise ValueError("Requires DOMAIN_MIN 0 0 0 and DOMAIN_MAX 1 1 1")
        if any(not math.isfinite(v) for rgb in entries for v in rgb):
            raise ValueError("Requires finite LUT entries")
    return CubeLut(
        title=title,
        size=size,
        domain_min=domain_min,
        domain_max=domain_max,
        data=tuple(entries),
    )


def parse_cube_file(path: Path, *, full_range: bool = False) -> CubeLut:
    """Parse an Adobe .cube 3D LUT file from disk."""
    p = Path(path)
    return parse_cube_text(p.read_text(encoding="utf-8", errors="replace"), default_title=p.stem, full_range=full_range)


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


def pack_zlut_v4(
    grades: tuple[bytes, ...] | list[bytes],
    *,
    name: str = "",
    short_name: str | None = None,
    base_profile: int | str = "any",
    flags: int = ZLUT_FLAG_PHOTO | ZLUT_FLAG_MIPU_PREFIT,
    de00_mean: float = 0.0,
    de00_p95: float = 0.0,
    de00_skin: float = 0.0,
) -> bytes:
    """Pack 4 pre-fitted 800B EXPEED 7 MIPU grades (25/50/75/100%) into .ZLUT v4 (3,264 B)."""
    if len(grades) != ZLUT_V4_GRADE_COUNT:
        raise ValueError(f"Expected {ZLUT_V4_GRADE_COUNT} MIPU grades, got {len(grades)}")
    for idx, g in enumerate(grades):
        if len(g) != ZLUT_MIPU_GRADE_SIZE:
            raise ValueError(f"Grade #{idx} size {len(g)} != {ZLUT_MIPU_GRADE_SIZE}")
    if isinstance(base_profile, str):
        key = base_profile.lower()
        if key not in ZLUT_BASE_PROFILES:
            raise ValueError(f"Unknown base_profile: {base_profile!r}")
        bp_id = ZLUT_BASE_PROFILES[key]
    else:
        bp_id = int(base_profile)
        if bp_id not in ZLUT_BASE_PROFILE_NAMES:
            raise ValueError(f"Invalid base_profile id: {bp_id}")

    payload = b"".join(grades)
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    clean_name = _sanitize_ascii_str(name, ZLUT_NAME_MAX_CHARS)
    clean_short = (
        _sanitize_ascii_str(short_name, ZLUT_SHORT_MAX_CHARS)
        if short_name is not None
        else derive_short_name(clean_name)
    )
    name_bytes = clean_name.encode("ascii").ljust(ZLUT_NAME_FIELD_LEN, b"\x00")
    short_bytes = clean_short.encode("ascii").ljust(ZLUT_SHORT_FIELD_LEN, b"\x00")
    de_m = max(0, min(65535, int(round(de00_mean * 100.0))))
    de_p = max(0, min(65535, int(round(de00_p95 * 100.0))))
    de_s = max(0, min(65535, int(round(de00_skin * 100.0))))
    header = _ZLUT_V4_HDR_STRUCT.pack(
        ZLUT_MAGIC,
        ZLUT_VERSION_V4,
        ZLUT_HDR_SIZE_V4,
        ZLUT_V4_GRADE_COUNT,
        bp_id,
        de_m,
        crc,
        name_bytes,
        short_bytes,
        (flags | ZLUT_FLAG_PHOTO | ZLUT_FLAG_MIPU_PREFIT) & 0xFFFFFFFF,
        de_p,
        de_s,
    )
    assert len(header) == ZLUT_HDR_SIZE_V4
    return header + payload


def unpack_zlut(raw: bytes) -> ZlutFile:
    """Parse and validate a .ZLUT v3 (15,251 B) or .ZLUT v4 (3,264 B) binary container."""
    if len(raw) < 8:
        raise ValueError(f"Truncated .ZLUT file: {len(raw)} B")
    magic, version = struct.unpack_from("<4sH", raw, 0)
    if magic != ZLUT_MAGIC:
        raise ValueError(f"Bad .ZLUT magic: {magic!r}")

    if version == ZLUT_VERSION_V4:
        if len(raw) != ZLUT_FILE_SIZE_V4:
            raise ValueError(f"Invalid .ZLUT v4 size: {len(raw)} B (expected {ZLUT_FILE_SIZE_V4})")
        (
            _m,
            ver,
            hdr_size,
            grade_count,
            base_profile,
            de_m,
            crc,
            name_raw,
            short_raw,
            flags,
            de_p,
            de_s,
        ) = _ZLUT_V4_HDR_STRUCT.unpack_from(raw, 0)
        if hdr_size != ZLUT_HDR_SIZE_V4 or grade_count != ZLUT_V4_GRADE_COUNT:
            raise ValueError(f"Invalid v4 header: hdr_size={hdr_size} grade_count={grade_count}")
        if (flags & (ZLUT_FLAG_PHOTO | ZLUT_FLAG_MIPU_PREFIT)) != (ZLUT_FLAG_PHOTO | ZLUT_FLAG_MIPU_PREFIT):
            raise ValueError(f"Invalid v4 flags: {flags:#x}")
        payload = raw[ZLUT_HDR_SIZE_V4:]
        actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
        if actual_crc != crc:
            raise ValueError(f".ZLUT v4 CRC32 mismatch: header={crc:#010x} actual={actual_crc:#010x}")
        grades = tuple(
            payload[i * ZLUT_MIPU_GRADE_SIZE : (i + 1) * ZLUT_MIPU_GRADE_SIZE]
            for i in range(ZLUT_V4_GRADE_COUNT)
        )
        for idx, gb in enumerate(grades):
            unp = _MIPU_GRADE_STRUCT.unpack(gb)
            cmat = unp[0:9]
            rgb65 = unp[10:205]
            cpxs = unp[206:398]
            gflags = unp[398]
            if (gflags & MIPU_GRADE_VALID) == 0:
                raise ValueError(f"v4 grade #{idx} missing VALID flag")
            for r in range(3):
                if sum(cmat[r * 3 : r * 3 + 3]) != 1024:
                    raise ValueError(f"v4 grade #{idx} M1 row {r} sum != 1024")
            if any(v > 4095 for v in rgb65):
                raise ValueError(f"v4 grade #{idx} RGB65 out of 12-bit range")
            if any(v < -1024 or v > 1024 for v in cpxs[:128]) or any(v < -512 or v > 512 for v in cpxs[128:]):
                raise ValueError(f"v4 grade #{idx} CPXS out of range")
        name = name_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        short_name = short_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        return ZlutFile(
            version=ver,
            grid=0,
            cs=0,
            hdr_size=hdr_size,
            crc32=crc,
            name=name,
            short_name=short_name,
            flags=flags,
            reserved=0,
            table=payload,
            va_bundle=b"",
            base_profile=base_profile,
            de00_mean=de_m / 100.0,
            de00_p95=de_p / 100.0,
            de00_skin=de_s / 100.0,
            grades=grades,
        )

    if version != ZLUT_VERSION_V3:
        raise ValueError(f"Unsupported .ZLUT version: {version} (expected 3 or 4)")
    if len(raw) != ZLUT_FILE_SIZE_V3:
        raise ValueError(f"Invalid .ZLUT v3 size: {len(raw)} B (expected {ZLUT_FILE_SIZE_V3})")
    _magic, version, grid, cs, hdr_size, crc = struct.unpack_from("<4sHHHHI", raw, 0)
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


# ---- Offline EXPEED 7 Photo MIPU 2A Float-RGB Fitter (.ZPLUT / .ZLUT v4) ----

_MIPU_SKIN_ANCHORS: tuple[tuple[float, float, float], ...] = (
    (0.45, 0.32, 0.26),  # dark skin
    (0.76, 0.59, 0.51),  # light skin
    (0.62, 0.45, 0.37),  # medium warm skin
    (0.84, 0.69, 0.60),  # bright fair skin
    (0.55, 0.39, 0.31),  # tan skin
    (0.70, 0.52, 0.43),  # golden skin
    (0.80, 0.63, 0.56),  # rosy skin
    (0.36, 0.25, 0.20),  # deep skin
)

_MIPU_CC24_SRGB: tuple[tuple[float, float, float], ...] = (
    (0.451, 0.322, 0.267), (0.761, 0.588, 0.510), (0.384, 0.478, 0.616), (0.341, 0.424, 0.263),
    (0.522, 0.502, 0.694), (0.404, 0.741, 0.667), (0.839, 0.494, 0.173), (0.314, 0.357, 0.651),
    (0.757, 0.353, 0.388), (0.369, 0.235, 0.424), (0.616, 0.737, 0.251), (0.878, 0.639, 0.180),
    (0.220, 0.239, 0.588), (0.275, 0.580, 0.286), (0.686, 0.212, 0.235), (0.906, 0.780, 0.122),
    (0.733, 0.337, 0.584), (0.031, 0.522, 0.631), (0.953, 0.953, 0.949), (0.784, 0.784, 0.784),
    (0.627, 0.627, 0.627), (0.478, 0.478, 0.478), (0.333, 0.333, 0.333), (0.204, 0.204, 0.204),
)

_MIPU_COS32 = tuple(math.cos((s + 0.5) * 2.0 * math.pi / 32.0) for s in range(32))
_MIPU_SIN32 = tuple(math.sin((s + 0.5) * 2.0 * math.pi / 32.0) for s in range(32))


def _srgb_eotf(x: float) -> float:
    x = clamp01(x)
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


def _srgb_oetf(y: float) -> float:
    y = clamp01(y)
    return 12.92 * y if y <= 0.0031308 else 1.055 * (y ** (1.0 / 2.4)) - 0.055


def _eval_rgb65_f(curve: list[int], x: float) -> float:
    pos = clamp01(x) * 64.0
    idx = int(pos)
    if idx >= 64:
        return curve[64] / 4095.0
    f = pos - idx
    return (curve[idx] + f * (curve[idx + 1] - curve[idx])) / 4095.0


def _invert_rgb65_f(curve: list[int], y: float) -> float:
    tgt = clamp01(y) * 4095.0
    if tgt <= curve[0]:
        return 0.0
    if tgt >= curve[64]:
        return 1.0
    for i in range(64):
        y0, y1 = float(curve[i]), float(curve[i + 1])
        if y0 <= tgt <= y1:
            span = y1 - y0
            return (i + ((tgt - y0) / span if span > 0.5 else 0.0)) / 64.0
    best = min(range(65), key=lambda k: abs(curve[k] - tgt))
    return best / 64.0


def _solve_3x3(a: list[list[float]], b: list[float]) -> list[float] | None:
    m = [row[:] + [rhs] for row, rhs in zip(a, b)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-10:
            return None
        m[col], m[piv] = m[piv], m[col]
        d = m[col][col]
        for j in range(col, 4):
            m[col][j] /= d
        for r in range(3):
            if r == col:
                continue
            fac = m[r][col]
            for j in range(col, 4):
                m[r][j] -= fac * m[col][j]
    return [m[0][3], m[1][3], m[2][3]]


def _rgb_to_ycbcr_f(r: float, g: float, b: float) -> tuple[float, float, float]:
    r, g, b = clamp01(r), clamp01(g), clamp01(b)
    y = (0.299 * r + 0.587 * g + 0.114 * b) * 255.0
    cb = 128.0 + (-0.168736 * r - 0.331264 * g + 0.500000 * b) * 255.0
    cr = 128.0 + (0.500000 * r - 0.418688 * g - 0.081312 * b) * 255.0
    return (y, cb, cr)


def _mipu_forward_rgb(
    r: float,
    g: float,
    b: float,
    cmat: list[int],
    rgb65: list[list[int]],
    cpxs: list[list[int]],
) -> tuple[float, float, float]:
    """Exact quantized EXPEED 7 MIPU hardware forward model: M1 -> OETF -> RGB65 -> YCbCr -> CPXS -> RGB."""
    lr, lg, lb = _srgb_eotf(r), _srgb_eotf(g), _srgb_eotf(b)
    mr = clamp01((cmat[0] * lr + cmat[1] * lg + cmat[2] * lb) / 1024.0)
    mg = clamp01((cmat[3] * lr + cmat[4] * lg + cmat[5] * lb) / 1024.0)
    mb = clamp01((cmat[6] * lr + cmat[7] * lg + cmat[8] * lb) / 1024.0)
    gr = _eval_rgb65_f(rgb65[0], _srgb_oetf(mr))
    gg = _eval_rgb65_f(rgb65[1], _srgb_oetf(mg))
    gb = _eval_rgb65_f(rgb65[2], _srgb_oetf(mb))
    y, cb, cr = _rgb_to_ycbcr_f(gr, gg, gb)
    u, v = cb - 128.0, cr - 128.0
    if u * u + v * v > 1e-6:
        ang = math.atan2(v, u)
        if ang < 0.0:
            ang += 2.0 * math.pi
        sec = int(ang * (32.0 / (2.0 * math.pi))) & 31
        cb2 = 128.0 + (cpxs[0][sec] * u + cpxs[1][sec] * v) / 256.0
        cr2 = 128.0 + (cpxs[2][sec] * u + cpxs[3][sec] * v) / 256.0
        y2 = y + (cpxs[4][sec] * u + cpxs[5][sec] * v) / 256.0
    else:
        y2, cb2, cr2 = y, cb, cr
    return ycbcr_to_rgb(max(0.0, min(255.0, y2)), max(0.0, min(255.0, cb2)), max(0.0, min(255.0, cr2)))


def _fit_cpxs_6dof(
    cmat: list[int],
    rgb65: list[list[int]],
    cpxs_samples: list[tuple[float, float, float, float, float, float, float]],
) -> list[list[int]]:
    """Fit full 6-DOF per-sector CPXS (a,b,c,d,e,f) in Q8 with similarity-regularized ridge + circular smoothing.

    `cpxs_samples` holds pre-evaluated `(r, g, b, wt, yt, ut, vt)` tuples.
    """
    sum_r2 = [0.0] * 32
    sum_dot = [0.0] * 32
    sum_cross = [0.0] * 32
    sum_dy_r = [0.0] * 32
    # Full 2x2 normal equations per sector for (u, v) -> (ut, vt, dy)
    s_uu = [0.0] * 32
    s_uv = [0.0] * 32
    s_vv = [0.0] * 32
    s_uut = [0.0] * 32
    s_vut = [0.0] * 32
    s_uvt = [0.0] * 32
    s_vvt = [0.0] * 32
    s_udy = [0.0] * 32
    s_vdy = [0.0] * 32

    for r, g, b, wt, yt, ut, vt in cpxs_samples:
        lr, lg, lb = _srgb_eotf(r), _srgb_eotf(g), _srgb_eotf(b)
        mr = clamp01((cmat[0] * lr + cmat[1] * lg + cmat[2] * lb) / 1024.0)
        mg = clamp01((cmat[3] * lr + cmat[4] * lg + cmat[5] * lb) / 1024.0)
        mb = clamp01((cmat[6] * lr + cmat[7] * lg + cmat[8] * lb) / 1024.0)
        gr = _eval_rgb65_f(rgb65[0], _srgb_oetf(mr))
        gg = _eval_rgb65_f(rgb65[1], _srgb_oetf(mg))
        gb = _eval_rgb65_f(rgb65[2], _srgb_oetf(mb))
        yh, cbh, crh = _rgb_to_ycbcr_f(gr, gg, gb)
        u, v = cbh - 128.0, crh - 128.0
        r2 = u * u + v * v
        if r2 < 36.0:
            continue
        ang = math.atan2(v, u)
        if ang < 0.0:
            ang += 2.0 * math.pi
        fsec = ang * (32.0 / (2.0 * math.pi)) - 0.5
        s0 = int(math.floor(fsec)) & 31
        s1 = (s0 + 1) & 31
        frac = fsec - math.floor(fsec)
        dot = u * ut + v * vt
        cross = u * vt - v * ut
        dy = yt - yh
        rad = math.sqrt(r2)
        for sec, sw in ((s0, wt * (1.0 - frac)), (s1, wt * frac)):
            sum_r2[sec] += sw * r2
            sum_dot[sec] += sw * dot
            sum_cross[sec] += sw * cross
            sum_dy_r[sec] += sw * dy * rad
            s_uu[sec] += sw * u * u
            s_uv[sec] += sw * u * v
            s_vv[sec] += sw * v * v
            s_uut[sec] += sw * u * ut
            s_vut[sec] += sw * v * ut
            s_uvt[sec] += sw * u * vt
            s_vvt[sec] += sw * v * vt
            s_udy[sec] += sw * u * dy
            s_vdy[sec] += sw * v * dy

    # 1. Compute smooth 2D similarity prior (p, q, ky) per sector
    p_arr = [1.0] * 32
    q_arr = [0.0] * 32
    ky_arr = [0.0] * 32
    reg_sim = 120.0
    for sec in range(32):
        denom = sum_r2[sec] + reg_sim
        p_arr[sec] = max(-2.5, min(2.5, (sum_dot[sec] + reg_sim) / denom))
        q_arr[sec] = max(-2.5, min(2.5, sum_cross[sec] / denom))
        ky_arr[sec] = max(-1.5, min(1.5, sum_dy_r[sec] / (sum_r2[sec] + 400.0)))

    # 2. Solve full 6-DOF affine (a,b,c,d,e,f) regularized toward the similarity prior
    a_arr = [1.0] * 32
    b_arr = [0.0] * 32
    c_arr = [0.0] * 32
    d_arr = [1.0] * 32
    e_arr = [0.0] * 32
    f_arr = [0.0] * 32
    reg_aff = 600.0
    reg_y = 900.0
    for sec in range(32):
        p0, q0 = p_arr[sec], q_arr[sec]
        e0 = ky_arr[sec] * _MIPU_COS32[sec]
        f0 = ky_arr[sec] * _MIPU_SIN32[sec]
        m00 = s_uu[sec] + reg_aff
        m01 = s_uv[sec]
        m11 = s_vv[sec] + reg_aff
        det = m00 * m11 - m01 * m01
        if det > 1e-6:
            inv = 1.0 / det
            rhs_u0 = s_uut[sec] + reg_aff * p0
            rhs_u1 = s_vut[sec] + reg_aff * (-q0)
            a_arr[sec] = max(-3.5, min(3.5, (m11 * rhs_u0 - m01 * rhs_u1) * inv))
            b_arr[sec] = max(-3.5, min(3.5, (-m01 * rhs_u0 + m00 * rhs_u1) * inv))
            rhs_v0 = s_uvt[sec] + reg_aff * q0
            rhs_v1 = s_vvt[sec] + reg_aff * p0
            c_arr[sec] = max(-3.5, min(3.5, (m11 * rhs_v0 - m01 * rhs_v1) * inv))
            d_arr[sec] = max(-3.5, min(3.5, (-m01 * rhs_v0 + m00 * rhs_v1) * inv))
        else:
            a_arr[sec], b_arr[sec], c_arr[sec], d_arr[sec] = p0, -q0, q0, p0

        my00 = s_uu[sec] + reg_y
        my11 = s_vv[sec] + reg_y
        dety = my00 * my11 - m01 * m01
        if dety > 1e-6:
            invy = 1.0 / dety
            ry0 = s_udy[sec] + reg_y * e0
            ry1 = s_vdy[sec] + reg_y * f0
            e_arr[sec] = max(-1.8, min(1.8, (my11 * ry0 - m01 * ry1) * invy))
            f_arr[sec] = max(-1.8, min(1.8, (-m01 * ry0 + my00 * ry1) * invy))
        else:
            e_arr[sec], f_arr[sec] = e0, f0

    # 3. Single pass circular (1, 4, 1)/6 smoothing for smooth sector boundaries without washing out hue precision
    def _smooth(arr: list[float]) -> list[float]:
        return [(arr[(i - 1) & 31] + 4.0 * arr[i] + arr[(i + 1) & 31]) / 6.0 for i in range(32)]

    a_arr, b_arr = _smooth(a_arr), _smooth(b_arr)
    c_arr, d_arr = _smooth(c_arr), _smooth(d_arr)
    e_arr, f_arr = _smooth(e_arr), _smooth(f_arr)

    return [
        [max(-1024, min(1024, int(round(v * 256.0)))) for v in a_arr],
        [max(-1024, min(1024, int(round(v * 256.0)))) for v in b_arr],
        [max(-1024, min(1024, int(round(v * 256.0)))) for v in c_arr],
        [max(-1024, min(1024, int(round(v * 256.0)))) for v in d_arr],
        [max(-512, min(512, int(round(v * 256.0)))) for v in e_arr],
        [max(-512, min(512, int(round(v * 256.0)))) for v in f_arr],
    ]


def _precomp_rgb65_neutral(
    cmat: list[int],
    rgb65: list[list[int]],
    cpxs: list[list[int]],
    neutral_targets: list[tuple[float, float, float]],
) -> None:
    """Damped neutral-axis RGB65 pre-compensation to eliminate CPXS split-tone drift."""
    for _ in range(6):
        for k in range(65):
            t = k / 64.0
            hr, hg, hb = _mipu_forward_rgb(t, t, t, cmat, rgb65, cpxs)
            tr, tg, tb = neutral_targets[k]
            rgb65[0][k] = max(0, min(4095, int(round(rgb65[0][k] + 0.65 * (tr - hr) * 4095.0))))
            rgb65[1][k] = max(0, min(4095, int(round(rgb65[1][k] + 0.65 * (tg - hg) * 4095.0))))
            rgb65[2][k] = max(0, min(4095, int(round(rgb65[2][k] + 0.65 * (tb - hb) * 4095.0))))


# CPXS uses one matrix per sector, with no interpolation at playback. Fit the
# image of each boundary ray once, shared by its two adjacent matrices.
_RAYS = tuple((math.cos(i * math.pi / 16), math.sin(i * math.pi / 16)) for i in range(32))
_RAY_DET = math.sin(math.pi / 16)


def _fit_continuous_cpxs(cm, curves, samples):
    """Weighted least squares on a ring of 32 rays. Outputs are Q8 matrices."""
    # Solve for residuals relative to identity. Each sample touches two nodes.
    diag = [80.] * 32
    edge = [0.] * 32
    rhs = [[0.] * 32 for _ in range(3)]
    for r, g, b, wt, yt, ut, vt in samples:
        lr, lg, lb = _srgb_eotf(r), _srgb_eotf(g), _srgb_eotf(b)
        rgb = [_eval_rgb65_f(curves[i], _srgb_oetf(
            (cm[j]*lr + cm[j+1]*lg + cm[j+2]*lb) / 1024)) for i, j in enumerate((0, 3, 6))]
        y, cb, cr = _rgb_to_ycbcr_f(*rgb)
        u, v = cb - 128, cr - 128
        i = math.floor(math.atan2(v, u) * (16/math.pi)) & 31
        j = (i+1) & 31
        x, z = _RAYS[i]
        xx, zz = _RAYS[j]
        a = (u*zz - v*xx) / _RAY_DET
        b = (v*x - u*z) / _RAY_DET
        weight = wt * 64 / (24 + math.hypot(u, v))
        diag[i] += weight*a*a
        diag[j] += weight*b*b
        edge[i] += weight*a*b
        for row, error in zip(rhs, (ut-u, vt-v, yt-y)):
            row[i] += weight*a*error
            row[j] += weight*b*error

    result = []
    for channel, row in enumerate(rhs):
        # Gauss-Seidel sweeps on the ring, penalizing second differences.
        nodes = [0.] * 32
        for _ in range(12):
            for i in range(32):
                j = (i+1) & 31
                smooth = 4*(nodes[i-1]+nodes[j]) - nodes[i-2] - nodes[(i+2) & 31]
                nodes[i] = (row[i] - edge[i-1]*nodes[i-1] - edge[i]*nodes[j]
                            + 180*smooth) / (diag[i] + 1080)
        limit = 512 if channel == 2 else 1024
        first, second = [], []
        for i, (x, z) in enumerate(_RAYS):
            j = (i+1) & 31
            xx, zz = _RAYS[j]
            du = (nodes[i]*zz - nodes[j]*z) / _RAY_DET
            dv = (nodes[j]*x - nodes[i]*xx) / _RAY_DET
            first.append(max(-limit, min(limit, round(256*(du + (channel == 0))))))
            second.append(max(-limit, min(limit, round(256*(dv + (channel == 1))))))
        result.extend((first, second))
    return result


def _select_mipu_fit(target, cmat, rgb65, cpxs, neutral_targets, is_mono, original_samples, scene):
    """Compare complete quantized fits without consulting the reporting grid."""
    rng = random.Random(120)
    colors = [(rng.random(), rng.random(), rng.random()) for _ in range(768)]
    grays = [(k / 64,) * 3 for k in range(65)]
    color_refs = [_srgb_to_lab(target(*p)) for p in colors]
    skin_refs = [_srgb_to_lab(target(*p)) for p in _MIPU_SKIN_ANCHORS]
    gray_refs = [_srgb_to_lab(v) for v in neutral_targets]

    def score(cm, curves, cx):
        def render(p):
            return _srgb_to_lab(_mipu_forward_rgb(*p, cm, curves, cx))

        errors = sorted(_ciede2000(ref, render(p)) for ref, p in zip(color_refs, colors))
        mean = sum(errors) / len(errors)
        tail = errors[math.ceil(len(errors) * .95) - 1]
        skin = sum(_ciede2000(ref, render(p)) for ref, p in zip(skin_refs, _MIPU_SKIN_ANCHORS))
        skin /= len(skin_refs)
        ramp = [render(p) for p in grays]
        gray = max(_ciede2000(ref, got) for ref, got in zip(gray_refs, ramp))
        drops = sum(max(0., a[0] - b[0]) for a, b in zip(ramp, ramp[1:]))
        return mean, tail, skin, gray, drops

    base_mean, base_tail, base_skin, base_gray, base_drops = score(cmat, rgb65, cpxs)
    best = base_mean + .2 * base_tail + .25 * base_skin

    def accept(cm, curves, cx):
        nonlocal best
        mean, tail, skin, gray, drops = score(cm, curves, cx)
        cost = mean + .2 * tail + .25 * skin
        if (cost >= best or mean > base_mean or tail > base_tail + .05
                or skin > base_skin or gray > max(.5, base_gray) or drops > base_drops):
            return False
        best = cost
        return True

    if is_mono:
        # The device forces identity CPXS in mono. Move Q10 weight between
        # primaries, keeping all rows identical, nonnegative and summing to 1024.
        for step in (64, 32, 16, 8):
            for i, j in ((0, 1), (1, 2), (0, 2)):
                for delta in (step, -step):
                    weights = cmat[:3]
                    weights[i] += delta
                    weights[j] -= delta
                    if min(weights) >= 0 and accept(weights * 3, rgb65, cpxs):
                        cmat = weights * 3
        return cmat, rgb65, cpxs

    # Strong linear-light desaturation distorts encoded luma. Move some of
    # the correction downstream and refit CPXS on interior colors as well.
    original = cmat
    for samples in (_mipu_samples(target, 10, .48), original_samples):
        for factor in (0., .25, .5, .75, 1.):
            cm = [round(v * factor) for v in original]
            for row in range(3):
                cm[row * 4] += 1024 - sum(cm[row * 3:row * 3 + 3])
            if max(map(abs, cm)) > 4096:
                continue
            curves = [[round(v[ch] * 4095) for v in neutral_targets] for ch in range(3)]
            cx = _fit_cpxs_6dof(cm, curves, samples)
            _precomp_rgb65_neutral(cm, curves, cx, neutral_targets)
            if accept(cm, curves, cx):
                cmat, rgb65, cpxs = cm, curves, cx
    if scene:
        # Keep the generic result as fallback. Cap total scene weight so a
        # dense capture cannot overwhelm the uniform grid and skin anchors.
        extra = []
        for p in scene:
            y, cb, cr = _rgb_to_ycbcr_f(*target(*p))
            extra.append((*p, .35 * len(original_samples) / len(scene), y, cb - 128., cr - 128.))
        refs = [_srgb_to_lab(target(*p)) for p in scene]

        def scene_loss(curves, cx):
            return sum(_ciede2000(ref, _srgb_to_lab(_mipu_forward_rgb(*p, cmat, curves, cx)))
                       for ref, p in zip(refs, scene)) / len(scene)

        base_mean, base_tail, base_skin, base_gray, base_drops = score(cmat, rgb65, cpxs)
        best_scene = scene_loss(rgb65, cpxs)
        for scale in (.25, 1.):
            weighted = original_samples + [(*p[:3], p[3]*scale, *p[4:]) for p in extra]
            curves = [[round(v[ch] * 4095) for v in neutral_targets] for ch in range(3)]
            cx = _fit_cpxs_6dof(cmat, curves, weighted)
            _precomp_rgb65_neutral(cmat, curves, cx, neutral_targets)
            loss = scene_loss(curves, cx)
            mean, tail, skin, gray, drops = score(cmat, curves, cx)
            if (loss < best_scene and mean <= base_mean + .02 and tail <= base_tail + .05
                    and skin <= base_skin + .02 and gray <= max(.5, base_gray) and drops <= base_drops):
                best_scene, rgb65, cpxs = loss, curves, cx
    return cmat, rgb65, cpxs


def _refine_mipu_fit(target, cmat, rgb65, cpxs, neutral_targets, scene):
    # Start with the winner of the legacy search. Every proposed M1 move
    # refits the entire ring and corrects the neutral axis before scoring.
    interior = _mipu_samples(target, 10, .48)
    rng = random.Random(2601)
    for p in _MIPU_SKIN_ANCHORS:
        for _ in range(8):
            sample = tuple(x+rng.uniform(-.035, .035) for x in p)
            y, cb, cr = _rgb_to_ycbcr_f(*target(*sample))
            interior.append((*sample, 4., y, cb-128, cr-128))
    if scene:
        for p in scene:
            y, cb, cr = _rgb_to_ycbcr_f(*target(*p))
            interior.append((*p, 350/len(scene), y, cb-128, cr-128))

    # Independent selection colors, plus a dense neutral ramp.
    colors = [tuple(rng.random() for _ in range(3)) for _ in range(768)]
    skin = [tuple(x+rng.uniform(-.03, .03) for x in p)
            for p in _MIPU_SKIN_ANCHORS for _ in range(20)]
    grays = [(i/128,)*3 for i in range(129)]
    guards = list(product((.01, .08, .3, .5, .7, .92, .99), repeat=3))
    refs = [(p, _srgb_to_lab(target(*p))) for p in colors + skin + grays]
    bounds = [(p, target(*p)) for p in guards]
    scene_refs = [(p, _srgb_to_lab(target(*p))) for p in scene]

    def scene_error(cm, curves, cx):
        return sum(_ciede2000(ref, _srgb_to_lab(_mipu_forward_rgb(*p, cm, curves, cx)))
                   for p, ref in scene_refs)

    scene_limit = scene_error(cmat, rgb65, cpxs)

    def score(cm, curves, cx):
        def render(p):
            return _mipu_forward_rgb(*p, cm, curves, cx)

        labs = [_srgb_to_lab(render(p)) for p, _ in refs]
        errors = [_ciede2000(ref, got) for (_, ref), got in zip(refs, labs)]
        general = sorted(errors[:len(colors)])
        faces = errors[len(colors):-len(grays)]
        ramp = labs[-len(grays):]
        drops = sum(max(0., a[0]-b[0]) for a, b in zip(ramp, ramp[1:]))
        # Count only extra endpoint clipping relative to the creative target.
        clips = sum((v == 0 and t > .005) or (v == 1 and t < .995)
                    for p, expected in bounds for v, t in zip(render(p), expected))
        return (sum(general)/len(general), general[math.ceil(.95*len(general))-1],
                sum(faces)/len(faces), max(errors[-len(grays):]), drops, clips)

    def cost(mean, p95, skin, gray, drops, clips):
        return mean + .2*p95 + .4*skin + .002*clips

    base = score(cmat, rgb65, cpxs)
    if base[0] < .01 and base[1] < .03:
        return cmat, rgb65, cpxs
    best = cost(*base)

    def refine(cm):
        nonlocal cmat, rgb65, cpxs, best
        if max(map(abs, cm)) > 4096:
            return
        curves = [[round(v[ch]*4095) for v in neutral_targets] for ch in range(3)]
        cx = _fit_continuous_cpxs(cm, curves, interior)
        _precomp_rgb65_neutral(cm, curves, cx, neutral_targets)
        metrics = score(cm, curves, cx)
        mean, tail, face, gray, drops, clips = metrics
        if (cost(*metrics) < best and mean <= base[0] and tail <= base[1]+.05
                and face <= base[2] and gray <= max(.25, base[3])
                and drops <= base[4]+1e-6 and clips <= base[5]
                and scene_error(cm, curves, cx) <= scene_limit):
            best = cost(*metrics)
            cmat, rgb65, cpxs = cm, curves, cx

    refine(cmat)
    for step in (12, 4, 1):
        for i in (1, 2, 3, 5, 6, 7):
            start = cmat
            for delta in (step, -step):
                cm = start[:]
                cm[i] += delta
                cm[i//3*4] -= delta
                refine(cm)
    return cmat, rgb65, cpxs


def _mipu_samples(target, size, offset):
    """Use a small offset from cell centers to avoid the 6^3 reporting grid."""
    samples = []
    axis = [(i + offset) / (size if offset else size - 1) for i in range(size)]
    for p in product(axis, repeat=3):
        yt, cb, cr = _rgb_to_ycbcr_f(*target(*p))
        samples.append((*p, 1., yt, cb - 128., cr - 128.))
    for p in _MIPU_SKIN_ANCHORS:
        yt, cb, cr = _rgb_to_ycbcr_f(*target(*p))
        samples.append((*p, 3.5, yt, cb - 128., cr - 128.))
    return samples


def fit_rgb_fn_to_mipu_grade(
    rgb_fn: Callable[[float, float, float], tuple[float, float, float]],
    *,
    strength: float = 1.0,
    joint: bool = True,
    scene: tuple[tuple[float, float, float], ...] = (),
) -> tuple[bytes, float, float, float]:
    """Directly fit a floating-point RGB->RGB LUT into an 800 B EXPEED 7 MIPU 2A grade.

    Uses full 6-DOF per-sector CPXS + direct perceptual CIEDE2000 M1 coordinate refinement.
    joint=False reproduces the pre-refinement baseline for offline comparisons.
    Returns grade bytes and modeled mean, P95 and skin-anchor CIEDE2000.
    """
    s_mix = clamp01(strength)

    def target_fn(r: float, g: float, b: float) -> tuple[float, float, float]:
        tr, tg, tb = rgb_fn(r, g, b)
        if s_mix >= 0.9999:
            return (clamp01(tr), clamp01(tg), clamp01(tb))
        return (
            clamp01(r + s_mix * (tr - r)),
            clamp01(g + s_mix * (tg - g)),
            clamp01(b + s_mix * (tb - b)),
        )

    # 1. Neutral 65-point RGB65 curves & monochrome detection
    neutral_targets = [target_fn(k / 64.0, k / 64.0, k / 64.0) for k in range(65)]
    rgb65: list[list[int]] = [[0] * 65 for _ in range(3)]
    for k, (nr, ng, nb) in enumerate(neutral_targets):
        rgb65[0][k] = max(0, min(4095, int(round(nr * 4095.0))))
        rgb65[1][k] = max(0, min(4095, int(round(ng * 4095.0))))
        rgb65[2][k] = max(0, min(4095, int(round(nb * 4095.0))))

    avg_curve = [max(0, min(4095, int(round((rgb65[0][k] + rgb65[1][k] + rgb65[2][k]) / 3.0)))) for k in range(65)]
    sat_probes = (
        (0.85, 0.15, 0.15), (0.15, 0.85, 0.15), (0.15, 0.15, 0.85),
        (0.85, 0.85, 0.15), (0.15, 0.85, 0.85), (0.85, 0.15, 0.85),
    )
    max_chroma = 0.0
    for pr, pg, pb in sat_probes:
        or_, og, ob = target_fn(pr, pg, pb)
        oy, ocb, ocr = _rgb_to_ycbcr_f(or_, og, ob)
        nt = clamp01(oy / 255.0)
        n_r, n_g, n_b = _eval_rgb65_f(rgb65[0], nt), _eval_rgb65_f(rgb65[1], nt), _eval_rgb65_f(rgb65[2], nt)
        _, ncb, ncr = _rgb_to_ycbcr_f(n_r, n_g, n_b)
        max_chroma = max(max_chroma, abs(ocb - ncb), abs(ocr - ncr))
    is_mono = max_chroma <= 5.0

    # 2. Initial linear 3x3 M1 (Q10, exact row-sum = 1024)
    cmat = [1024, 0, 0, 0, 1024, 0, 0, 0, 1024]
    if is_mono:
        cmat = [306, 601, 117, 306, 601, 117, 306, 601, 117]
    else:
        ata = [[0.0, 0.0, 0.0] for _ in range(3)]
        atb = [[0.0, 0.0, 0.0] for _ in range(3)]
        m1_samples: list[tuple[float, float, float, float]] = []
        for ir in range(7):
            for ig in range(7):
                for ib in range(7):
                    m1_samples.append((ir / 6.0, ig / 6.0, ib / 6.0, 1.0))
        for sr, sg, sb in _MIPU_SKIN_ANCHORS:
            m1_samples.append((sr, sg, sb, 2.5))
        for r, g, b, w in m1_samples:
            tr, tg, tb = target_fn(r, g, b)
            ty = 0.299 * tr + 0.587 * tg + 0.114 * tb
            if ty <= 0.03 or ty >= 0.97:
                continue
            nt = _invert_rgb65_f(avg_curve, ty)
            nr, ng, nb = _eval_rgb65_f(rgb65[0], nt), _eval_rgb65_f(rgb65[1], nt), _eval_rgb65_f(rgb65[2], nt)
            na = (nr + ng + nb) / 3.0
            dr, dg, db = clamp01(tr - (nr - na)), clamp01(tg - (ng - na)), clamp01(tb - (nb - na))
            xr = [_srgb_eotf(r), _srgb_eotf(g), _srgb_eotf(b)]
            yr = [
                _srgb_eotf(_invert_rgb65_f(avg_curve, dr)),
                _srgb_eotf(_invert_rgb65_f(avg_curve, dg)),
                _srgb_eotf(_invert_rgb65_f(avg_curve, db)),
            ]
            for i in range(3):
                for j in range(3):
                    ata[i][j] += w * xr[i] * xr[j]
                    atb[i][j] += w * xr[i] * yr[j]
        reg = 0.20
        for i in range(3):
            ata[i][i] += reg
            atb[i][i] += reg
        for row in range(3):
            sol = _solve_3x3(ata, [atb[0][row], atb[1][row], atb[2][row]])
            if sol is None:
                continue
            q = [max(-4096, min(4096, int(round(v * 1024.0)))) for v in sol]
            diff = 1024 - sum(q)
            q[row] = max(-4096, min(4096, q[row] + diff))
            cmat[row * 3 : row * 3 + 3] = q

    # 3. Full 6-DOF 32-sector CPXS HSL + perceptual CIEDE2000 M1 refinement
    cpxs = [
        [256] * 32, [0] * 32,
        [0] * 32, [256] * 32,
        [0] * 32, [0] * 32,
    ]
    cpxs_samples = []
    if not is_mono:
        cpxs_samples = _mipu_samples(target_fn, 9, 0.)
        cpxs = _fit_cpxs_6dof(cmat, rgb65, cpxs_samples)

        # Compact perceptual evaluation set (4^3 cube + 8 skin anchors) for direct M1 CIEDE2000 refinement
        opt_pts: list[tuple[float, float, float, tuple[float, float, float], float]] = []
        for ir in range(4):
            for ig in range(4):
                for ib in range(4):
                    r, g, b = (ir + 0.5) / 4.0, (ig + 0.5) / 4.0, (ib + 0.5) / 4.0
                    opt_pts.append((r, g, b, _srgb_to_lab(target_fn(r, g, b)), 1.0))
        for sr, sg, sb in _MIPU_SKIN_ANCHORS:
            opt_pts.append((sr, sg, sb, _srgb_to_lab(target_fn(sr, sg, sb)), 2.5))

        def _eval_obj(cm: list[int], cx: list[list[int]]) -> float:
            tot = 0.0
            for r, g, b, lab_ref, w in opt_pts:
                got = _mipu_forward_rgb(r, g, b, cm, rgb65, cx)
                tot += w * _ciede2000(lab_ref, _srgb_to_lab(got))
            return tot

        best_loss = _eval_obj(cmat, cpxs)
        # Coordinate descent on the 6 off-diagonal M1 entries (keeping exact row-sum = 1024)
        off_pairs = ((0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1))
        for step in (48, 24, 12, 6):
            improved = False
            for row, col in off_pairs:
                diag_idx = row * 3 + row
                off_idx = row * 3 + col
                for delta in (step, -step):
                    cand_off = cmat[off_idx] + delta
                    cand_diag = cmat[diag_idx] - delta
                    if abs(cand_off) > 2048 or abs(cand_diag) > 3072:
                        continue
                    old_o, old_d = cmat[off_idx], cmat[diag_idx]
                    cmat[off_idx], cmat[diag_idx] = cand_off, cand_diag
                    loss = _eval_obj(cmat, cpxs)
                    if loss + 1e-4 < best_loss:
                        best_loss = loss
                        improved = True
                        break
                    cmat[off_idx], cmat[diag_idx] = old_o, old_d
            if improved:
                # Re-fit 6-DOF CPXS to the improved M1
                cpxs = _fit_cpxs_6dof(cmat, rgb65, cpxs_samples)
                best_loss = _eval_obj(cmat, cpxs)

        # Final damped neutral-axis RGB65 pre-compensation
        _precomp_rgb65_neutral(cmat, rgb65, cpxs, neutral_targets)

    # 4. Select on the complete quantized response before serialization.
    cmat, rgb65, cpxs = _select_mipu_fit(
        target_fn, cmat, rgb65, cpxs, neutral_targets, is_mono, cpxs_samples, scene
    )
    if joint and not is_mono:
        cmat, rgb65, cpxs = _refine_mipu_fit(
            target_fn, cmat, rgb65, cpxs, neutral_targets, scene
        )
    gflags = MIPU_GRADE_VALID | (MIPU_GRADE_MONO if is_mono else 0)
    flat_rgb65 = rgb65[0] + rgb65[1] + rgb65[2]
    flat_cpxs = [v for row in cpxs for v in row]
    grade_bytes = _MIPU_GRADE_STRUCT.pack(*cmat, 0, *flat_rgb65, 0, *flat_cpxs, gflags)

    # 5. Held-out CIEDE2000 validation (off-grid 6^3 + 24 ColorChecker patches)
    val_errs: list[float] = []
    for ir in range(6):
        for ig in range(6):
            for ib in range(6):
                r, g, b = (ir + 0.5) / 6.0, (ig + 0.5) / 6.0, (ib + 0.5) / 6.0
                ref = target_fn(r, g, b)
                got = _mipu_forward_rgb(r, g, b, cmat, rgb65, cpxs)
                val_errs.append(_ciede2000(_srgb_to_lab(ref), _srgb_to_lab(got)))
    for pr, pg, pb in _MIPU_CC24_SRGB:
        ref = target_fn(pr, pg, pb)
        got = _mipu_forward_rgb(pr, pg, pb, cmat, rgb65, cpxs)
        val_errs.append(_ciede2000(_srgb_to_lab(ref), _srgb_to_lab(got)))
    skin_errs: list[float] = []
    for sr, sg, sb in _MIPU_SKIN_ANCHORS:
        ref = target_fn(sr, sg, sb)
        got = _mipu_forward_rgb(sr, sg, sb, cmat, rgb65, cpxs)
        skin_errs.append(_ciede2000(_srgb_to_lab(ref), _srgb_to_lab(got)))

    val_errs.sort()
    mean_de00 = sum(val_errs) / len(val_errs)
    p95_de00 = val_errs[int(round(0.95 * (len(val_errs) - 1)))]
    skin_de00 = sum(skin_errs) / len(skin_errs)
    return grade_bytes, mean_de00, p95_de00, skin_de00


def fit_rgb_fn_to_zlut_v4(
    rgb_fn: Callable[[float, float, float], tuple[float, float, float]],
    *,
    name: str = "",
    short_name: str | None = None,
    base_profile: int | str = "neutral",
    joint: bool = True,
    scene: tuple[tuple[float, float, float], ...] = (),
    report: list[tuple[float, float, float, float]] | None = None,
) -> tuple[bytes, float, float, float]:
    """Fit all 4 strength tiers (25/50/75/100%) and pack a .ZPLUT (.ZLUT v4) container."""
    grades: list[bytes] = []
    mean_100 = p95_100 = skin_100 = 0.0
    for s in ZLUT_V4_STRENGTHS:
        gb, m_de, p_de, s_de = fit_rgb_fn_to_mipu_grade(
            rgb_fn, strength=s, scene=scene, joint=joint
        )
        if report is not None:
            report.append((s, m_de, p_de, s_de))
        grades.append(gb)
        mean_100, p95_100, skin_100 = m_de, p_de, s_de
    blob = pack_zlut_v4(
        grades,
        name=name,
        short_name=short_name,
        base_profile=base_profile,
        de00_mean=mean_100,
        de00_p95=p95_100,
        de00_skin=skin_100,
    )
    return blob, mean_100, p95_100, skin_100


def fit_cube_to_zlut_v4(
    cube: CubeLut,
    *,
    name: str | None = None,
    short_name: str | None = None,
    base_profile: int | str = "neutral",
    scene: tuple[tuple[float, float, float], ...] = (),
    report: list[tuple[float, float, float, float]] | None = None,
) -> tuple[bytes, float, float, float]:
    """Fit a parsed Adobe .cube directly in floating-point RGB into a .ZPLUT (.ZLUT v4) pack."""
    return fit_rgb_fn_to_zlut_v4(
        lambda r, g, b: eval_cube_rgb(cube, r, g, b),
        name=name if name is not None else cube.title,
        short_name=short_name,
        base_profile=base_profile,
        scene=scene,
        report=report,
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


def lut_slide_50(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Daylight reversal film interpretation. Deep greens, blue shadows, clear whites."""
    y = .299*r + .587*g + .114*b
    mid = 4*y*(1-y)
    foliage = max(g-r, 0.) * max(g-b, 0.)
    # Keep the strongest chroma expansion away from warm skin and gamut edges.
    sat = 1 + (.13 - .08*_smoothstep(0., .2, r-b)) * (1 - max(r,g,b) + min(r,g,b))
    tone = [_scurve(x, .34) for x in (r,g,b)]
    luma = .299*tone[0] + .587*tone[1] + .114*tone[2]
    red, green, blue = (luma + sat*(v-luma) for v in tone)
    return (clamp01(red + mid*(.034*y-.014) - .025*foliage),
            clamp01(green + .005*mid - .035*foliage),
            clamp01(blue + mid*(.025-.046*y) + .035*max(b-g, 0.)))


def lut_neg_400(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Scanned portrait negative interpretation. Warm mids, soft shoulder, open shadows."""
    y = .299*r + .587*g + .114*b
    mid = 4*y*(1-y)
    def print_tone(x):
        return .039 + .922*_scurve(x, .15)
    red, green, blue = (print_tone(x) for x in (r,g,b))
    luma = .299*red + .587*green + .114*blue
    return (clamp01(.94*red + .06*luma + .034*mid + .009*y),
            clamp01(.90*green + .10*luma + .009*mid),
            clamp01(.88*blue + .12*luma + .016*(1-y) - .03*mid - .013*y))


BUILTIN_PRESETS: tuple[tuple[str, Callable[[float, float, float], tuple[float, float, float]]], ...] = (
    ("Slide 50", lut_slide_50),
    ("Neg 400", lut_neg_400),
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
    """Generate 8 Photo (.ZPLUT v4) + 7 Video (.ZLUT v3) distinct files under <out_dir>/Z52/LUTS/{PHOTO,VIDEO}/."""
    root = Path(out_dir)
    results: list[dict[str, object]] = []

    for slot, title, short_name, fn in TEST_PACK_PHOTO_PRESETS:
        rel_path = f"Z52/LUTS/PHOTO/LUT{slot:02d}.ZPLUT"
        dst = root / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        blob, mean_de, _, _ = fit_rgb_fn_to_zlut_v4(
            fn, name=title, short_name=short_name, base_profile="neutral"
        )
        crc = zlib.crc32(blob[ZLUT_HDR_SIZE_V4:]) & 0xFFFFFFFF
        dst.write_bytes(blob)
        results.append(
            {
                "kind": "photo",
                "version": ZLUT_VERSION_V4,
                "slot": slot,
                "rel_path": rel_path,
                "path": str(dst),
                "name": title,
                "short_name": short_name,
                "size": len(blob),
                "crc32": f"{crc:#010x}",
                "de00_mean": round(mean_de, 2),
            }
        )

    for slot, title, short_name, fn in TEST_PACK_VIDEO_PRESETS:
        rel_path = f"Z52/LUTS/VIDEO/LUT{slot:02d}.ZLUT"
        dst = root / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        table = bake_rgb_fn_to_ycbcr17(fn)
        crc = zlib.crc32(table) & 0xFFFFFFFF
        va_bundle, _, _ = fit_rgb_fn_to_va_bundle(fn, crc, input_log="sdr")
        blob = pack_zlut_v3(table, va_bundle, name=title, short_name=short_name, flags=ZLUT_FLAG_VIDEO | ZLUT_FLAG_VA_PREFIT)
        dst.write_bytes(blob)
        results.append(
            {
                "kind": "video",
                "version": ZLUT_VERSION_V3,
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
    """Generate features/photo/photo_lut/photo_lut_tables.h with two pre-fitted .ZPLUT (.ZLUT v4) packs."""
    packs = [
        fit_rgb_fn_to_zlut_v4(
            fn, name=name, short_name=short, base_profile="neutral", joint=True
        )[0]
        for (name, fn), short in zip(BUILTIN_PRESETS, ("Slide", "Neg"))
    ]
    lines: list[str] = [
        "/* Auto-generated by tools/cube2zlut.py --gen-builtin. Do not edit by hand. */",
        "#ifndef Z52_PHOTO_LUT_TABLES_H",
        "#define Z52_PHOTO_LUT_TABLES_H",
        "",
        "#include <stdint.h>",
        "",
        f"#define Z52_PHOTO_LUT_V4_PACK_SIZE {ZLUT_FILE_SIZE_V4}u",
        f"#define Z52_PHOTO_LUT_COUNT        {len(BUILTIN_PRESETS)}u",
        "",
        "/* Host pre-fitted .ZPLUT (.ZLUT v4) packs: 64B header + 4x800B MIPU grades (25/50/75/100%).",
        " * Auto-injects native Neutral (0x03C2, base_profile=1): 0=Slide 50, 1=Neg 400. */",
        f"static const uint8_t k_z52_photo_v4_packs[{len(BUILTIN_PRESETS)}][{ZLUT_FILE_SIZE_V4}] = {{",
    ]
    for idx, ((name, _), pack) in enumerate(zip(BUILTIN_PRESETS, packs)):
        lines.append(f"    /* [{idx}] Mode {idx + 1}: {name} */")
        lines.append("    {")
        lines.extend(_format_c_array_rows(pack))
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
    if kind == "video":
        rel = Path("Z52") / "LUTS" / "VIDEO" / f"LUT{slot:02d}.ZLUT"
    else:
        rel = Path("Z52") / "LUTS" / "PHOTO" / f"LUT{slot:02d}.ZPLUT"
    if output is None:
        return rel
    if output.is_dir() or output.suffix == "":
        return output / rel
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert Adobe .cube 3D LUTs to Z5 II 17^3 YCbCr .ZLUT v3 (or C headers)."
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
        help="Display title stored in .ZLUT v3 header (up to 31 ASCII chars; defaults to .cube TITLE)",
    )
    parser.add_argument(
        "--short-name",
        dest="short_name",
        default=None,
        help="Short parent-menu label stored in .ZLUT v3 header (<=6 ASCII chars; auto-derived if omitted)",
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
        help="Target LUT kind: photo -> .ZPLUT (v4 2A MIPU pack), video -> .ZLUT (v3 DISP VA pack)",
    )
    parser.add_argument(
        "--base-profile",
        choices=tuple(ZLUT_BASE_PROFILES.keys()),
        default="neutral",
        help="Photo .ZPLUT base Picture Control (default: neutral native injection; use any for stock passthrough)",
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
        help="Generate 8 Photo + 7 Video visually distinct .ZLUT v3 QA files under DIR/Z52/LUTS/{PHOTO,VIDEO}/",
    )
    parser.add_argument(
        "--inspect",
        type=Path,
        metavar="ZLUT",
        default=None,
        help="Inspect and verify CRC32 and VA pre-fit bundle of an existing .ZLUT v3 file",
    )
    args = parser.parse_args(argv)

    if args.inspect is not None:
        zf = unpack_zlut(args.inspect.read_bytes())
        if zf.version == ZLUT_VERSION_V4:
            bp = ZLUT_BASE_PROFILE_NAMES.get(zf.base_profile, str(zf.base_profile))
            print(
                f"{args.inspect}: v4 (.ZPLUT) grades={len(zf.grades)} base={bp} "
                f"crc32={zf.crc32:#010x} flags={zf.flags:#x} name={zf.name!r} short={zf.short_name!r} "
                f"dE00_mean={zf.de00_mean:.2f} dE00_p95={zf.de00_p95:.2f} dE00_skin={zf.de00_skin:.2f}"
            )
            return 0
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
        print(f"Generated {target} ({len(BUILTIN_PRESETS)} x {ZLUT_FILE_SIZE_V4} B .ZPLUT v4 packs)")
        return 0

    if args.gen_test_pack is not None:
        items = generate_test_pack(args.gen_test_pack)
        for item in items:
            print(
                f"  [{item['kind']:5s} S{item['slot']}] {item['rel_path']} "
                f"({item['size']} B, crc={item['crc32']}, name={item['name']!r}, short={item['short_name']!r})"
            )
        print(f"Generated {len(items)} .ZLUT v3 files under {args.gen_test_pack}")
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

    if out_path.suffix.lower() in (".zplut", ".zpl"):
        effective_kind = effective_kind or "photo"

    try:
        cube = parse_cube_file(args.input)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    title = args.title if args.title is not None else cube.title
    short_name = args.short_name if args.short_name is not None else derive_short_name(title)

    if out_path.suffix.lower() == ".h":
        table = cube_to_ycbcr17(cube)
        emit_single_c_header(table, out_path, symbol=args.symbol, title=title)
        print(f"Converted {args.input} ({cube.size}^3 '{title}') -> {out_path} ({len(table)} B C header)")
    elif effective_kind == "photo":
        out_path.parent.mkdir(parents=True, exist_ok=True)
        report = []
        blob, mean_de, p95_de, skin_de = fit_cube_to_zlut_v4(
            cube,
            name=title,
            short_name=short_name,
            base_profile=args.base_profile,
            report=report,
        )
        out_path.write_bytes(blob)
        for strength, mean, p95, skin in report:
            print(f"  {strength:4.0%} model dE00 mean={mean:.3f} p95={p95:.3f} skin={skin:.3f}")
        print(
            f"Converted {args.input} ({cube.size}^3 '{cube.title}') -> {out_path} "
            f"({len(blob)} B, v4 .ZPLUT name={_sanitize_ascii_str(title, ZLUT_NAME_MAX_CHARS)!r} "
            f"short={_sanitize_ascii_str(short_name, ZLUT_SHORT_MAX_CHARS)!r} "
            f"base={ZLUT_BASE_PROFILE_NAMES[unpack_zlut(blob).base_profile]} dE00_mean={mean_de:.2f} p95={p95_de:.2f} skin={skin_de:.2f})"
        )
    else:
        table = cube_to_ycbcr17(cube)
        flags = ZLUT_FLAG_VIDEO if effective_kind == "video" else (ZLUT_FLAG_PHOTO | ZLUT_FLAG_VIDEO)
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

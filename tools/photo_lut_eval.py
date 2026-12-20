#!/usr/bin/env python3
"""Compare photo LUT operation order on synthetic sRGB pairs, before JPEG compression.

Run python3 tools/photo_lut_eval.py [look.cube ...]. No camera or ISP model.
"""
from __future__ import annotations

import argparse
import math
import random
from functools import partial
from itertools import product
from pathlib import Path

if __package__:
    from . import cube2zlut as lut
else:
    import cube2zlut as lut


def encode(rgb):
    """Full-range BT.601 as in cube2zlut.rgb_to_ycbcr, before rounding."""
    r, g, b = rgb
    return (
        255 * (0.299 * r + 0.587 * g + 0.114 * b),
        128 + 255 * (-0.168736 * r - 0.331264 * g + 0.5 * b),
        128 + 255 * (0.5 * r - 0.418688 * g - 0.081312 * b),
    )


def code(x):
    return max(0, min(255, math.floor(x + 0.5)))


def nv16(a, b):
    """Single rounding after horizontal chroma averaging."""
    cb = code((a[1] + b[1]) / 2)
    cr = code((a[2] + b[2]) / 2)
    return (code(a[0]), cb, cr), (code(b[0]), cb, cr)


def nodes(fn, q):
    if q == 1:
        raw = lut.bake_rgb_fn_to_ycbcr17(fn)
        return [raw[i:i + 3] for i in range(0, len(raw), 3)]
    # Same gamut-boundary extension and last node as the v3 converter.
    table = []
    for point in product([*range(0, 256, 16), 255], repeat=3):
        rgb = lut.ycbcr_to_rgb_unclamped(*point)
        clipped = tuple(map(lut.clamp01, rgb))
        out = fn(*clipped)
        yuv = encode([a + (b - c) for a, b, c in zip(rgb, out, clipped)])
        table.append(tuple(round(max(0, min(255, v)) * q) for v in yuv))
    return table


def tetra(table, point, q):
    """Follow the descending fractional coordinates through the four vertices."""
    steps = (289, 17, 1)
    i = sum((v >> 4) * s for v, s in zip(point, steps))
    order = sorted(zip((v & 15 for v in point), steps), reverse=True)
    acc = [16 * a for a in table[i]]
    for fraction, step in order:
        for k in range(3):
            acc[k] += fraction * (table[i + step][k] - table[i][k])
        i += step
    return tuple(v / (16 * q) for v in acc)


def samples():
    rng = random.Random(52)
    for _ in range(4096):
        a = tuple(rng.random() for _ in range(3))
        b = tuple(rng.random() for _ in range(3))
        yield 'flat', a, a
        yield 'edge', a, b


def evaluate(name, fn):
    u8, q4 = nodes(fn, 1), nodes(fn, 16)
    errors = {}
    for group, a, b in samples():
        ref = nv16(encode(fn(*a)), encode(fn(*b)))
        src = nv16(encode(a), encode(b))
        # v3 rounds each pixel's chroma before averaging, then rounds again.
        lo = [tetra(u8, p, 1) for p in src]
        hi = [tetra(q4, p, 16) for p in src]
        outputs = {
            'v3': nv16(*(tuple(map(code, p)) for p in lo)),
            'Q4': nv16(*(tuple(map(code, p)) for p in hi)),
            'Q4-once': nv16(*hi),
            'float-late': nv16(*(encode(fn(*lut.ycbcr_to_rgb(*p))) for p in src)),
        }
        for n, target in enumerate(ref):
            lab = lut._srgb_to_lab(lut.ycbcr_to_rgb(*target))
            for mode, pair in outputs.items():
                actual = lut._srgb_to_lab(lut.ycbcr_to_rgb(*pair[n]))
                errors.setdefault((group, mode), []).append(lut._ciede2000(lab, actual))
    for (group, mode), values in sorted(errors.items()):
        values.sort()
        mean = sum(values) / len(values)
        p95 = values[math.ceil(0.95 * len(values)) - 1]
        print(f'{name:18} {group:5} {mode:10} {mean:6.3f} {p95:6.3f} {values[-1]:6.3f}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cubes', nargs='*', type=Path)
    args = parser.parse_args()
    print('Look               group mode         mean    P95    max  (delta E 2000)')
    if args.cubes:
        for path in args.cubes:
            evaluate(path.name, partial(lut.eval_cube_rgb, lut.parse_cube_file(path)))
    else:
        for name, fn in lut.BUILTIN_PRESETS:
            evaluate(name, fn)


if __name__ == '__main__':
    main()

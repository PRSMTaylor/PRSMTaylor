"""Generate .cube LUTs: burst effects (invert / bw / flash / hue / scurve) and colour palettes.

Resolve's scripting API cannot add effects but can assign a LUT per clip, so each effect and
palette is baked into a small 3D LUT and applied with TimelineItem.SetLUT.
"""
import colorsys
import hashlib
import json
import os


def clamp(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def luma(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def saturate(c, k):
    y = luma(c)
    return tuple(clamp(y + (v - y) * k) for v in c)


def contrast(c, k):
    return tuple(clamp(0.5 + (v - 0.5) * k) for v in c)


def s_curve(c, k):
    def f(x):
        s = x * x * (3 - 2 * x)
        return clamp(x + (s - x) * min(1.0, (k - 1.0) * 1.5))
    return tuple(f(v) for v in c)


def gain(c, g, lift=0.0):
    return tuple(clamp(v * g[i] + lift) for i, v in enumerate(c))


def hue_rotate(c, deg):
    h, s, v = colorsys.rgb_to_hsv(*c)
    return colorsys.hsv_to_rgb((h + deg / 360.0) % 1.0, s, v)


def split_tone(c, amount):
    y = luma(c) - 0.5
    return (clamp(c[0] + y * amount), clamp(c[1] + abs(y) * amount * 0.1), clamp(c[2] - y * amount))


PALETTES = {
    "natural": lambda c: c,
    "warm_orange": lambda c: saturate(contrast(gain(c, (1.12, 1.0, 0.82)), 1.25), 1.35),
    "golden_hour": lambda c: saturate(contrast(gain(c, (1.1, 1.02, 0.8), 0.02), 1.1), 1.15),
    "teal_orange": lambda c: saturate(contrast(split_tone(c, 0.35), 1.15), 1.2),
    "bleach": lambda c: contrast(saturate(c, 0.45), 1.5),
    "mono_hc": lambda c: contrast((luma(c),) * 3, 1.7),
    "purple_duo": lambda c: contrast(gain((luma(c),) * 3, (0.95 + 0.5 * luma(c), 0.55 + 0.35 * luma(c), 1.25)), 1.5),
    "neon_purple": lambda c: saturate(contrast(gain(c, (1.05, 0.85, 1.2)), 1.2), 1.4),
    "cold_blue": lambda c: saturate(contrast(gain(c, (0.88, 0.98, 1.15)), 1.2), 0.9),
    "acid": lambda c: saturate(contrast(gain(c, (0.95, 1.1, 0.8)), 1.25), 1.5),
    "sepia": lambda c: gain((luma(c),) * 3, (1.1, 0.95, 0.7)),
    "crimson": lambda c: saturate(contrast(gain(c, (1.2, 0.85, 0.85)), 1.3), 1.3),
    "faded": lambda c: saturate(gain(contrast(c, 0.9), (1, 1, 1), 0.06), 0.85),
}

FX_LUT_KINDS = ("invert", "bw", "flash", "hue", "scurve")


def fx_fn(kind, params=None):
    params = params or {}
    if kind == "invert":
        return lambda c: tuple(1.0 - v for v in c)
    if kind == "bw":
        return lambda c: contrast((luma(c),) * 3, 1.4)
    if kind == "flash":
        peak = params.get("peak", 1.0) * 0.9
        return lambda c: tuple(v + (1.0 - v) * peak for v in c)
    if kind == "hue":
        shift = params.get("shift", 120)
        return lambda c: saturate(hue_rotate(c, shift), 1.25)
    if kind == "scurve":
        k = params.get("contrast", 1.6)
        return lambda c: saturate(s_curve(c, k), 1.1)
    return None


def compose(palette, kind, params=None):
    pf = PALETTES.get(palette) if palette else None
    ff = fx_fn(kind, params) if kind else None
    if not pf and not ff:
        return None
    return lambda c: (ff(pf(c) if pf else c) if ff else pf(c))


def write_cube(path, fn, size=17, title="kinetic"):
    lines = ['TITLE "%s"' % title, "LUT_3D_SIZE %d" % size]
    n = float(size - 1)
    for b in range(size):
        for g in range(size):
            for r in range(size):
                o = fn((r / n, g / n, b / n))
                lines.append("%.6f %.6f %.6f" % tuple(clamp(v) for v in o))
    with open(path, "w", encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")


def lut_for(outdir, palette="", kind="", params=None):
    """Path of a (cached) LUT for palette + optional effect, or '' if neither applies."""
    fn = compose(palette, kind if kind in FX_LUT_KINDS else "", params)
    if not fn:
        return ""
    key = json.dumps([palette, kind, sorted((params or {}).items())], sort_keys=True)
    name = "%s_%s_%s.cube" % (palette or "none", kind or "none", hashlib.md5(key.encode()).hexdigest()[:6])
    os.makedirs(outdir, exist_ok=True)
    path = os.path.abspath(os.path.join(outdir, name))
    if not os.path.isfile(path):
        write_cube(path, fn, title=name)
    return path

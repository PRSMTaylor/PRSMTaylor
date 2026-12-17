"""KINETIC Social Suite - one DaVinci Resolve window (Workspace > Scripts > Edit > "Kinetic - Social Suite").

Tabs: Thumbnail, Short form, Lyric video, Sound bed, Color, Workflow, Preflight. Each tab has a list of
actions; pick one, fill the fields, press RUN. Pure helpers (frame scoring, hook/split windows, SFX planning,
CDL matching, font names, PNG overlays, word timings) are plain functions so they can be unit-tested.
"""
import fnmatch
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
for _p in ("/opt/homebrew/bin", "/usr/local/bin"):  # Resolve launches scripts with a minimal PATH
    if os.path.isdir(_p) and _p not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = _p + os.pathsep + os.environ.get("PATH", "")
import kinetic_tools as kt  # noqa: E402
import resolve_compat as rc  # noqa: E402

OUT = os.path.join(HERE, "out", "social_suite")
HUB_CFG = os.path.join(os.path.expanduser("~"), ".kinetic_editor.json")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
FORMATS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080)}
# approximate UI-covered margins as fractions of the frame (top, bottom, left, right)
SAFE_ZONES = {"tiktok": (0.08, 0.20, 0.04, 0.12), "reels": (0.11, 0.22, 0.04, 0.11),
              "shorts": (0.075, 0.19, 0.04, 0.13)}
PRESETS = {"KS YouTube 1080p": (1920, 1080, "H264"), "KS YouTube 4K": (3840, 2160, "H265"),
           "KS Vertical 1080x1920": (1080, 1920, "H264"), "KS Instagram 4x5": (1080, 1350, "H264"),
           "KS Square 1080": (1080, 1080, "H264")}
# platform: (label, aspect, codec, longest upload in seconds or None)
PLATFORMS = {"youtube": ("YouTube", "16:9", "H264", None), "youtube4k": ("YouTube 4K", "16:9", "H265", None),
             "tiktok": ("TikTok", "9:16", "H264", 600), "reels": ("Reels", "9:16", "H264", 180),
             "shorts": ("Shorts", "9:16", "H264", 180), "ig_post": ("Instagram post", "4:5", "H264", 60 * 60),
             "square": ("Square", "1:1", "H264", None), "x": ("X", "16:9", "H264", 140)}
CHAPTER_COLOR = "Cocoa"
BINS = "Footage/A-Roll;Footage/B-Roll;Footage/Drone;Audio/Music;Audio/SFX;Audio/VO;Graphics;Stills;Thumbnails;Exports"
FONT_DIRS = ["/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
             os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts", os.path.expanduser("~/.fonts"),
             os.path.expanduser("~/.local/share/fonts"), os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]
LYRIC_STYLES = ("line", "karaoke", "word pop", "lower third")


# ---------------------------------------------------------------- pure helpers

def frame_stats(rgb, w, h):
    """Sharpness (Laplacian variance), saturation and brightness (0..1) of one rgb24 frame."""
    n = w * h
    gray = [0] * n
    sat = lum = 0
    for i in range(n):
        r, g, b = rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]
        y = (299 * r + 587 * g + 114 * b) // 1000
        gray[i] = y
        lum += y
        sat += max(r, g, b) - min(r, g, b)
    s1 = s2 = 0
    cnt = 0
    for y in range(1, h - 1):
        row = y * w
        for x in range(1, w - 1):
            i = row + x
            v = 4 * gray[i] - gray[i - 1] - gray[i + 1] - gray[i - w] - gray[i + w]
            s1 += v
            s2 += v * v
            cnt += 1
    var = (s2 / cnt - (s1 / cnt) ** 2) if cnt else 0.0
    return {"sharp": var, "sat": sat / (255.0 * n), "bright": lum / (255.0 * n)}


def score_frames(stats):
    """0..1 score per frame: sharpness ranked within the batch, colourfulness, and sensible exposure."""
    order = sorted(range(len(stats)), key=lambda i: stats[i]["sharp"])
    top = max(1, len(stats) - 1)
    rank = {i: (k / top if len(stats) > 1 else 1.0) for k, i in enumerate(order)}
    out = []
    for i, s in enumerate(stats):
        expo = max(0.0, 1.0 - abs(s["bright"] - 0.5) * 2.2)
        usable = 0.0 if s["bright"] < 0.08 or s["bright"] > 0.95 else 1.0
        out.append(usable * (0.45 * rank[i] + 0.3 * min(1.0, s["sat"] * 2.5) + 0.25 * expo))
    return out


def pick_spaced(cands, n, gap):
    """Top `n` of [(score, time_s, payload)] at least `gap` seconds apart."""
    chosen = []
    for c in sorted(cands, key=lambda c: -c[0]):
        if len(chosen) >= n:
            break
        if all(abs(c[1] - o[1]) >= gap for o in chosen):
            chosen.append(c)
    return chosen


def column_interest(rgb, w, h):
    """Per-column 'something interesting here' weight: edge strength plus colourfulness."""
    cols = [0.0] * w
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            i = 3 * (y * w + x)
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            gx = abs(rgb[i + 3] - rgb[i - 3]) + abs(rgb[i + 4] - rgb[i - 2]) + abs(rgb[i + 5] - rgb[i - 1])
            j = 3 * w
            gy = abs(rgb[i + j] - rgb[i - j]) + abs(rgb[i + j + 1] - rgb[i - j + 1]) + abs(rgb[i + j + 2] - rgb[i - j + 2])
            cols[x] += gx + gy + 0.5 * (max(r, g, b) - min(r, g, b))
    return cols


def crop_center(weights, frac):
    """Centre (0..1) of the window covering `frac` of the width that holds the most weight."""
    n = len(weights)
    if n == 0 or frac >= 1:
        return 0.5
    k = max(1, int(round(n * frac)))
    cur = best = sum(weights[:k])
    at = 0
    for s in range(1, n - k + 1):
        cur += weights[s + k - 1] - weights[s - 1]
        if cur > best:
            best, at = cur, s
    return (at + k / 2.0) / n


PAN_CAL = 1.053  # timeline px per Pan unit / fill zoom, measured in Resolve 21 with scaleToCrop timelines


def pan_for(center, src_w, src_h, tl_w, tl_h):
    """Resolve Pan that puts source x=`center` (0..1) in the middle of a fill-cropped frame. Pan is in
    scale-to-fit pixels, so one unit moves the filled image by (fill / fit zoom) * PAN_CAL timeline px."""
    fill = max(tl_w / float(src_w), tl_h / float(src_h))
    fit = min(tl_w / float(src_w), tl_h / float(src_h))
    sw = src_w * fill
    slack = max(0.0, (sw - tl_w) / 2.0)
    px = max(-slack, min(slack, (0.5 - center) * sw))
    return round(px / (fill / fit * PAN_CAL), 1)


def hook_windows(env, rate, length, n=3, min_gap=0.0):
    """Best `n` non-overlapping windows [(start_s, end_s, score)] of `length` s: loud, busy, and with a
    jump in energy right at the start (a good scroll-stopper)."""
    L = int(round(length * rate))
    if not env:
        return []
    if len(env) <= L:
        return [(0.0, len(env) / float(rate), 1.0)]
    mx = max(env) or 1.0
    flux = [0.0] + [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    fm = max(flux) or 1.0
    val = [env[i] / mx + 0.6 * flux[i] / fm for i in range(len(env))]
    pre = [0.0]
    for x in val:
        pre.append(pre[-1] + x)
    epre = [0.0]
    for x in env:
        epre.append(epre[-1] + x)
    r2 = max(1, int(2 * rate))
    step = max(1, int(rate / 4))
    cands = []
    for s in range(0, len(env) - L + 1, step):
        body = (pre[s + L] - pre[s]) / L
        before = (epre[s] - epre[max(0, s - r2)]) / max(1, s - max(0, s - r2)) if s else 0.0
        after = (epre[s + r2] - epre[s]) / r2
        cands.append((body + 0.5 * max(0.0, after - before) / mx, s))
    out = []
    for sc, s in sorted(cands, reverse=True):
        if len(out) >= n:
            break
        a, b = s / float(rate), (s + L) / float(rate)
        if all(b + min_gap <= o[0] or a >= o[1] + min_gap for o in out):
            out.append((a, b, round(sc, 3)))
    return sorted(out)


def snap_back(t, points, tol):
    """Latest point in [t - tol, t] (cut points), else t."""
    best = None
    for p in points:
        if t - tol <= p <= t and (best is None or p > best):
            best = p
    return t if best is None else best


def section_points(env, rate, min_len=10.0, max_n=12, win=4.0):
    """Seconds where the music clearly changes (loudness before vs after over `win` s), at least `min_len` apart
    and away from both ends."""
    n, w = len(env), max(1, int(win * rate))
    if n < 2 * w + 2:
        return []
    pre = [0.0]
    for x in env:
        pre.append(pre[-1] + x)
    nov = [0.0] * n
    for i in range(w, n - w):
        nov[i] = abs((pre[i + w] - pre[i]) - (pre[i] - pre[i - w])) / w
    mx = max(nov)
    if mx <= 0:
        return []
    gap = int(min_len * rate)
    peaks = sorted(((nov[i], i) for i in range(w, n - w)
                    if nov[i] >= 0.25 * mx and nov[i] >= nov[i - 1] and nov[i] >= nov[i + 1]), reverse=True)
    out = []
    for _, i in peaks:
        if len(out) >= max_n:
            break
        if gap <= i <= n - gap and all(abs(i - o) >= gap for o in out):
            out.append(i)
    return sorted(i / float(rate) for i in out)


_SKIP_MARKERS = ("bar", "beat", "hit")
_SKIP_PREFIX = ("THUMB", "HOOK", "PART", "PREFLIGHT", "RENDER RANGE")


def chapter_points(markers, fps, color=CHAPTER_COLOR):
    """[(sec, name)] from tl.GetMarkers(): markers of the chapter colour, else every named marker the kinetic
    tools didn't add themselves (DROP counts)."""
    mine = [(f, m) for f, m in markers.items() if m.get("color") == color]
    if not mine:
        for f, m in markers.items():
            name = (m.get("name") or "").strip()
            if not name or name.lower() in _SKIP_MARKERS or name.upper().startswith(_SKIP_PREFIX):
                continue
            if m.get("customData") and name.upper() != "DROP":
                continue
            mine.append((f, m))
    return sorted((int(f) / float(fps), (m.get("name") or "").strip()) for f, m in mine)


def chapter_list(points, total, min_len=10.0):
    """YouTube rules: first chapter at 0:00, each at least `min_len` s long. Unnamed ones become Part N."""
    pts = sorted((max(0.0, float(t)), (n or "").strip()) for t, n in points)
    if not pts or pts[0][0] >= 0.5:
        pts.insert(0, (0.0, "Intro"))
    else:
        pts[0] = (0.0, pts[0][1] or "Intro")
    out = [pts[0]]
    for t, n in pts[1:]:
        if t - out[-1][0] >= min_len and total - t >= min_len:
            out.append((t, n))
    return [(t, n or "Part %d" % (k + 1)) for k, (t, n) in enumerate(out)]


def chapter_stamp(sec, hours=False):
    s = int(sec)
    if hours:
        return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)
    return "%d:%02d" % (s // 60, s % 60)


def chapter_text(chapters, total):
    return "\n".join("%s %s" % (chapter_stamp(t, total >= 3600), n) for t, n in chapters)


def publish_jobs(platforms, duration=None):
    """Group platforms that need the same file: [(aspect, codec, [keys])] plus warnings for upload limits."""
    groups, warn = {}, []
    for k in platforms:
        label, asp, codec, limit = PLATFORMS[k]
        groups.setdefault((asp, codec), []).append(k)
        if limit and duration and duration > limit:
            warn.append("%s allows %ds, this is %ds" % (label, limit, int(duration)))
    return [(asp, codec, ks) for (asp, codec), ks in groups.items()], warn


def split_windows(total, length, cuts=(), tol=3.0, min_last=5.0):
    """Consecutive [(a, b)] parts of at most `length` s; each end moves back to a cut within `tol` s.
    A tail shorter than `min_last` s is dropped."""
    out, a = [], 0.0
    while total - a > 1e-6:
        b = min(total, a + length)
        if b < total:
            b2 = snap_back(b, [c for c in cuts if c > a + 1.0], tol)
            b = b2 if b2 > a else b
        if b - a < min_last and out:
            break
        out.append((round(a, 3), round(b, 3)))
        a = b
    return out


def word_timings(a, b, text):
    """Spread a line's words over [a, b] by word length: [(start, end, word)]."""
    words = text.split()
    if not words:
        return []
    weights = [len(w) + 1 for w in words]
    tot = float(sum(weights))
    out, t = [], a
    for w, k in zip(words, weights):
        d = (b - a) * k / tot
        out.append((round(t, 3), round(t + d, 3), w))
        t += d
    return out


def lyric_cues(lines, style):
    """Cues [(start, end, text)] for a lyric style: line / lower third, word pop (one word at a time),
    karaoke (the line builds up word by word)."""
    style = (style or "line").lower()
    if style.startswith("word"):
        return [c for a, b, t in lines for c in word_timings(a, b, t)]
    if style.startswith("kara"):
        out = []
        for a, b, t in lines:
            ws = word_timings(a, b, t)
            for k, (wa, _, _) in enumerate(ws):
                end = ws[k + 1][0] if k + 1 < len(ws) else b
                out.append((wa, end, " ".join(w for _, _, w in ws[:k + 1])))
        return out
    return [(a, b, t) for a, b, t in lines]


def plan_sfx(cuts, drop=None, hits=(), total=None, density=1.0, rng=None, lead=0.25, min_gap=0.35):
    """SFX events [(time_s, category, gain_db, anchor)]. anchor 'end' = the sound should END at time_s
    (risers land on the drop). Whooshes lead into cuts, impacts land on the drop and on marked hits."""
    rng = rng or random.Random(0)
    ev = []
    if drop is not None:
        ev += [(drop, "riser", -4, "end"), (drop, "impact", 0, "start"), (drop, "glitch", -9, "start")]
    ev += [(t, "hit", -3, "start") for t in hits]
    last = -1e9
    for t in sorted(cuts):
        if drop is not None and abs(t - drop) < 0.5:
            continue
        if t - last < min_gap:
            continue
        if rng.random() < min(1.0, 0.5 * density):
            ev.append((max(0.0, t - lead), "whoosh", -8, "start"))
            last = t
            if rng.random() < 0.25 * density:
                ev.append((t, "glitch", -12, "start"))
    if total is not None:
        ev = [e for e in ev if 0 <= e[0] < total]
    return sorted(ev)


def flicker_slots(a, b, every=2, ghost=False):
    """[(lo, hi)] spans of [a, b) that show angle B: every other `every`-frame piece, starting with A.
    Ghost = one span over the whole range (B laid over A at reduced opacity)."""
    if b <= a:
        return []
    if ghost:
        return [(a, b)]
    every = max(1, int(every))
    return [(lo, min(lo + every, b)) for lo in range(a + every, b, 2 * every)]


NOTE_DIV = {"1/2": 0.5, "1/4": 1, "1/8": 2, "1/16": 4}


def subdivide(beats, div=1):
    """Beat positions split into `div` equal steps per beat (2 = 1/8 notes, 4 = 1/16); div 0.5 = every other beat."""
    if div < 1:
        return beats[::int(round(1 / div))]
    out = []
    for x, y in zip(beats, beats[1:]):
        out += [x + (y - x) * k / float(div) for k in range(int(div))]
    return out + beats[-1:]


def beat_slots(hits, b, every=2, pieces=2):
    """B spans for a stutter on each hit: `pieces` flashes of `every` frames with A between them,
    cut short by the next hit and the range end."""
    out = []
    for i, h in enumerate(hits):
        stop = min(hits[i + 1] if i + 1 < len(hits) else b, b)
        for k in range(max(1, int(pieces))):
            lo = h + 2 * k * every
            hi = min(lo + every, stop)
            if hi > lo:
                out.append((lo, hi))
    return out


def grid_slots(grid, b):
    """A / B alternating at each grid point (A first)."""
    pts = [g for g in grid if g < b] + [b]
    return [(pts[i], pts[i + 1]) for i in range(1, len(pts) - 1, 2) if pts[i + 1] > pts[i]]


def complement(slots, a, b):
    """The parts of [a, b) not covered by `slots`."""
    out, cur = [], a
    for lo, hi in sorted(slots):
        if lo > cur:
            out.append((cur, lo))
        cur = max(cur, hi)
    if cur < b:
        out.append((cur, b))
    return out


def parse_length(text, fps, bpm=None):
    """Frames for '0.75' (seconds), '4 beats' or '1 bar' (4 beats; needs the bpm)."""
    parts = str(text or "").strip().lower().split()
    try:
        n = float(parts[0]) if parts else 0.75
    except ValueError:
        raise ValueError("Length must be seconds, 'N beats' or 'N bars' (got %r)" % text)
    unit = parts[1] if len(parts) > 1 else "sec"
    if unit.startswith(("beat", "bar")):
        if not bpm:
            raise ValueError("A length in beats needs the BPM")
        n *= (4 if unit.startswith("bar") else 1) * 60.0 / bpm
    return max(1, int(round(n * fps)))

def bounce_slots(a, b, step, advance=0):
    """Boomerang pieces over [a, b): forward, the same piece reversed, forward... each `step` frames (float ok).
    Returns [(lo, hi, src, reverse)] where src = the timeline frame (on the original edit) where the piece's
    footage starts. A reversed piece plays its forward partner's footage backwards, ending where it began.
    advance = how many pieces the footage moves on per bounce (0 = hold the same moment)."""
    edges, k = [], 0
    while True:
        e = a + int(round(k * step))
        if e >= b:
            break
        if not edges or e > edges[-1]:
            edges.append(e)
        k += 1
    edges.append(b)
    out, fl = [], 0
    for i, (lo, hi) in enumerate(zip(edges, edges[1:])):
        org = a + int(round((i // 2) * advance * step))
        if i % 2 == 0:
            fl = hi - lo
            out.append((lo, hi, org, False))
        else:
            out.append((lo, hi, org + fl - (hi - lo), True))
    return out


def wiggle_order(views):
    """View order for wiggle 3D: 2 -> A B, 3 -> A B C B, 4 -> A B C D C B (ping-pong, so it loops smoothly)."""
    views = max(2, int(views))
    return list(range(views)) + list(range(views - 2, 0, -1))


def wiggle_slots(a, b, step, views):
    """[(lo, hi, view)] cycling through wiggle_order(views) every `step` frames (float ok, no drift)."""
    order, out, k = wiggle_order(views), [], 0
    while True:
        lo, hi = a + int(round(k * step)), min(b, a + int(round((k + 1) * step)))
        if lo >= b:
            return out
        if hi > lo:
            out.append((lo, hi, order[k % len(order)]))
        k += 1


def match_shift(a, b, w, h, cx, cy, half, search, step=1, guess=(0, 0), info=None):
    """Where the (2*half)^2 patch of grayscale image `a` centred on (cx, cy) went in `b` (both w x h bytes).
    Searches +-`search` px around `guess`, sampling every `step` px. Returns (dx, dy) with sub-pixel
    refinement, or None when nothing fits. Pass a dict as `info` to get "err": the mean difference at the
    match relative to the patch's own contrast (0 = perfect, around 1 = no real match)."""
    from operator import sub
    half = int(min(half, w // 2 - 1, h // 2 - 1))
    cx = int(min(max(round(cx), half), w - half))
    cy = int(min(max(round(cy), half), h - half))
    x0, y0, n = cx - half, cy - half, 2 * half
    rows = [a[(y0 + r) * w + x0:(y0 + r) * w + x0 + n:step] for r in range(0, n, step)]

    def cost(dx, dy, limit=None):
        if x0 + dx < 0 or y0 + dy < 0 or x0 + dx + n > w or y0 + dy + n > h:
            return None
        c = 0
        for k, r in enumerate(rows):
            o = (y0 + dy + k * step) * w + x0 + dx
            c += sum(map(abs, map(sub, r, b[o:o + n:step])))
            if limit is not None and c >= limit:
                break
        return c

    gx, gy = int(round(guess[0])), int(round(guess[1]))
    best = None
    for dy in range(gy - search, gy + search + 1):
        for dx in range(gx - search, gx + search + 1):
            c = cost(dx, dy, best[0] if best else None)
            if c is not None and (best is None or c < best[0]):
                best = (c, dx, dy)
    if best is None:
        return None
    c0, dx, dy = best
    if info is not None:
        vals = [p for r in rows for p in r]
        mean = sum(vals) / float(len(vals))
        info["err"] = (c0 / float(len(vals))) / max(2.0, sum(abs(p - mean) for p in vals) / len(vals))

    def vertex(cm, cp):
        if cm is None or cp is None or cm + cp - 2 * c0 <= 0:
            return 0.0
        return max(-0.5, min(0.5, 0.5 * (cm - cp) / float(cm + cp - 2 * c0)))
    return (dx + vertex(cost(dx - 1, dy), cost(dx + 1, dy)), dy + vertex(cost(dx, dy - 1), cost(dx, dy + 1)))


def fit_scale(tw, th, sw, sh, mode="scaleToFit"):
    """Timeline px per source px under Resolve's mismatched-resolution setting."""
    mode = str(mode or "")
    if "Crop" in mode and "center" not in mode.lower():
        return max(tw / float(sw), th / float(sh))
    if mode.lower().startswith("center"):
        return 1.0
    return min(tw / float(sw), th / float(sh))


def cdl_slope(ref, cur, lo=0.6, hi=1.6):
    """Per-channel CDL slope that moves `cur` mean RGB (0..1) onto `ref` (white balance + exposure)."""
    return tuple(round(max(lo, min(hi, r / max(c, 1e-3))), 4) for r, c in zip(ref, cur))


def find_gaps(spans, start, end, min_frames=1):
    """Uncovered [(a, b)] frames between `start` and `end` given [(s, e)] spans."""
    gaps, cur = [], start
    for s, e in sorted(spans):
        if s - cur >= min_frames:
            gaps.append((cur, s))
        cur = max(cur, e)
    if end - cur >= min_frames:
        gaps.append((cur, end))
    return gaps


def match_any(name, patterns):
    """Case-insensitive glob match against ';'-separated patterns."""
    pats = [p.strip().lower() for p in (patterns or "").split(";") if p.strip()]
    return any(fnmatch.fnmatch((name or "").lower(), p) for p in pats)


def font_names(path):
    """Lower-case family / full / PostScript names in a .ttf / .otf / .ttc file."""
    names = set()
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12:
            return names
        if head[:4] == b"ttcf":
            count = struct.unpack(">I", head[8:12])[0]
            offs = list(struct.unpack(">%dI" % min(count, 64), f.read(4 * min(count, 64))))
        else:
            offs = [0]
        for off in offs:
            f.seek(off + 4)
            num = struct.unpack(">H", f.read(2))[0]
            f.seek(off + 12)
            table = None
            for _ in range(num):
                tag, _, toff, tlen = struct.unpack(">4sIII", f.read(16))
                if tag == b"name":
                    table = (toff, tlen)
                    break
            if not table:
                continue
            f.seek(table[0])
            data = f.read(table[1])
            if len(data) < 6:
                continue
            _, count, soff = struct.unpack(">HHH", data[:6])
            for k in range(count):
                rec = data[6 + 12 * k:18 + 12 * k]
                if len(rec) < 12:
                    break
                pid, _, _, nid, ln, so = struct.unpack(">HHHHHH", rec)
                if nid not in (1, 4, 6, 16):
                    continue
                raw = data[soff + so:soff + so + ln]
                txt = raw.decode("utf-16-be", "ignore") if pid in (0, 3) else raw.decode("latin-1", "ignore")
                if txt.strip():
                    names.add(txt.strip().lower())
    return names


def safe_zone_rows(w, h, zone, shade=(255, 40, 40, 90), line=(255, 220, 0, 230), thick=4):
    """RGBA rows for a safe-zone guide: shaded where the app UI covers the video, a yellow box around
    the safe area, transparent elsewhere."""
    top, bot, left, right = (int(round(z * d)) for z, d in zip(zone, (h, h, w, w)))
    full = bytes(shade) * w
    clear = bytes((0, 0, 0, 0))
    mid = bytes(shade) * left + bytes(line) * thick + clear * max(0, w - left - right - 2 * thick) + \
        bytes(line) * thick + bytes(shade) * right
    edge = bytes(shade) * left + bytes(line) * max(0, w - left - right) + bytes(shade) * right
    rows = []
    for y in range(h):
        if y < top or y >= h - bot:
            rows.append(full)
        elif y < top + thick or y >= h - bot - thick:
            rows.append(edge)
        else:
            rows.append(mid)
    return rows


def png_bytes(w, h, rows):
    """Minimal RGBA PNG encoder (no Pillow needed)."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def hex_rgb(s, default=(1.0, 1.0, 1.0)):
    s = (s or "").strip().lstrip("#")
    if len(s) != 6:
        return default
    try:
        return tuple(int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return default


# ---------------------------------------------------------------- Resolve helpers

def _yes(v, k, d="yes"):
    return (v.get(k) or d).strip().lower().startswith("y")


def _num(v, k, d):
    try:
        return float(v.get(k) or d)
    except ValueError:
        return float(d)


def _safe(name):
    return "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip() or "timeline"


def _outdir(v, sub):
    d = (v.get("out") or "").strip() or os.path.join(OUT, sub)
    os.makedirs(d, exist_ok=True)
    return d


def _ff(cmd):
    """Run ffmpeg, return (returncode, stdout bytes, stderr text)."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=kt.NOWIN)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg not found - install it (brew install ffmpeg)")
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")


def _pmap(fn, args, workers=None):
    """map() over ffmpeg-bound work on a few threads; results keep the input order."""
    from concurrent.futures import ThreadPoolExecutor
    workers = workers or max(1, min(6, (os.cpu_count() or 2) - 1))
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(fn, args))


def _grab(path, start_s, dur_s, step, w=160, h=90):
    """rgb24 frames every `step` s from `start_s` for `dur_s` s."""
    _, out, _ = _ff(["ffmpeg", "-v", "error", "-ss", "%.3f" % max(0.0, start_s), "-t", "%.3f" % max(0.05, dur_s),
                     "-i", path, "-vf", "fps=1/%g,scale=%d:%d" % (step, w, h), "-an",
                     "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    size = w * h * 3
    return [out[i:i + size] for i in range(0, len(out) - size + 1, size)]


def _grab_one(path, t, w=160, h=90):
    _, out, _ = _ff(["ffmpeg", "-v", "error", "-ss", "%.3f" % max(0.0, t), "-i", path, "-frames:v", "1",
                     "-vf", "scale=%d:%d" % (w, h), "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    return out[:w * h * 3] if len(out) >= w * h * 3 else b""


def _mean_rgb(frame):
    n = len(frame) // 3
    if not n:
        return None
    return tuple(sum(frame[c::3]) / (255.0 * n) for c in range(3))


def _cfps(mpi, fps):
    try:
        return float(mpi.GetClipProperty("FPS") or fps) or fps
    except (TypeError, ValueError):
        return fps


def _res(mpi):
    import re
    m = re.match(r"(\d+)\s*x\s*(\d+)", str(mpi.GetClipProperty("Resolution") or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _src_secs(item, fps):
    """(file path, source start seconds, timeline duration seconds) of a timeline item."""
    mpi = item.GetMediaPoolItem()
    if not mpi:
        return "", 0.0, 0.0
    return kt._path(item), kt._src_start(item) / _cfps(mpi, fps), item.GetDuration() / fps


def _tl_size(tl):
    try:
        return int(tl.GetSetting("timelineResolutionWidth")), int(tl.GetSetting("timelineResolutionHeight"))
    except (TypeError, ValueError):
        return 1920, 1080


def _marker(tl, frame_abs, color, name, note="", dur=1, data="kinetic_social"):
    """Adds a marker, nudging a few frames later when one already sits on that frame."""
    rel = int(frame_abs - tl.GetStartFrame())
    taken = set(int(f) for f in (tl.GetMarkers() or {}))
    for off in range(6):
        if rel + off in taken:
            continue
        try:
            if tl.AddMarker(rel + off, color, name[:60], note, max(1, int(dur) - off), data):
                return True
        except Exception:
            return False
    return False


def _markers(tl):
    """[(abs frame, name, color)] of timeline markers."""
    base = tl.GetStartFrame()
    return sorted((base + int(f), m.get("name", ""), m.get("color", "")) for f, m in (tl.GetMarkers() or {}).items())


def _drop_frame(tl):
    for f, name, _ in _markers(tl):
        if name.strip().upper() == "DROP":
            return f
    return None


def _cuts(tl, track=1):
    return [i.GetStart() for i in kt._video_items(tl, track)][1:]


def _set_format(tl, w, h, fit="scaleToCrop"):
    for k, val in (("useCustomSettings", "1"), ("timelineResolutionWidth", str(w)),
                   ("timelineResolutionHeight", str(h)), ("timelineOutputResolutionWidth", str(w)),
                   ("timelineOutputResolutionHeight", str(h)), ("timelineInputResMismatchBehavior", fit)):
        tl.SetSetting(k, val)


def _all_clips(folder, out=None):
    out = [] if out is None else out
    out += folder.GetClipList() or []
    for sub in folder.GetSubFolderList() or []:
        _all_clips(sub, out)
    return out


def _bin(pool, path):
    """Media pool folder at 'A/B' (created as needed)."""
    cur = pool.GetRootFolder()
    for part in [p for p in path.replace("\\", "/").split("/") if p.strip()]:
        nxt = next((s for s in cur.GetSubFolderList() or [] if s.GetName() == part.strip()), None)
        cur = nxt or pool.AddSubFolder(cur, part.strip())
        if not cur:
            raise RuntimeError("Could not create bin %s" % path)
    return cur


def _import(pool, paths, bin_path=None):
    """Media pool clips for `paths` (reuses clips already in the pool)."""
    have = {}
    for c in _all_clips(pool.GetRootFolder()):
        p = c.GetClipProperty("File Path")
        if p:
            have.setdefault(os.path.abspath(p), c)
    missing = [p for p in paths if os.path.abspath(p) not in have]
    if missing:
        prev = pool.GetCurrentFolder()
        if bin_path:
            pool.SetCurrentFolder(_bin(pool, bin_path))
        stills = [p for p in missing if os.path.splitext(p)[1].lower() in IMAGE_EXT]
        others = [p for p in missing if p not in stills]
        # one call per still: a batch of numbered images comes in as a single image-sequence clip
        for batch in ([others] if others else []) + [[p] for p in stills]:
            for c in pool.ImportMedia(batch) or []:
                have[os.path.abspath(c.GetClipProperty("File Path") or "")] = c
        if bin_path and prev:
            pool.SetCurrentFolder(prev)
    return [have[os.path.abspath(p)] for p in paths if os.path.abspath(p) in have]


def _append(pool, tl, infos):
    """AppendToTimeline with a per-clip retry (Resolve sometimes drops clips from a big batch).
    endFrame in `infos` is inclusive; it is padded when Resolve treats it as exclusive."""
    infos = rc.pad(kt._project(), pool, infos)
    placed = []
    for res in pool.AppendToTimeline(infos) or []:
        if res:
            placed.append(res)
    if len(placed) < len(infos):
        have = {(i.GetTrackTypeAndIndex()[1] if callable(getattr(i, "GetTrackTypeAndIndex", None)) else 0, i.GetStart())
                for i in placed}
        for info in infos:
            if (info.get("trackIndex", 1), info.get("recordFrame")) in have:
                continue
            try:
                got = pool.AppendToTimeline([info]) or []
                placed += [g for g in got if g]
            except Exception:
                pass
    return placed


def _rebuild_range(project, tl, a, b, name):
    """New timeline holding [a, b) (absolute frames) of every clip on every track of `tl`.
    Titles / generators (no media pool clip) are skipped."""
    pool = project.GetMediaPool()
    fps = kt._fps(tl)
    w, h = _tl_size(tl)
    new = pool.CreateEmptyTimeline(kt._unique(project, name))
    if not new:
        raise RuntimeError("Could not create timeline %s" % name)
    project.SetCurrentTimeline(new)
    _set_format(new, w, h, tl.GetSetting("timelineInputResMismatchBehavior") or "scaleToCrop")
    for kind in ("video", "audio"):
        while (new.GetTrackCount(kind) or 0) < (tl.GetTrackCount(kind) or 0):
            if not (new.AddTrack(kind) if kind == "video" else new.AddTrack(kind, "stereo")):
                break
    base = new.GetStartFrame()
    infos, props, skipped = [], [], 0
    for kind, mt in (("video", 1), ("audio", 2)):
        for t in range(1, (tl.GetTrackCount(kind) or 0) + 1):
            for it in tl.GetItemListInTrack(kind, t) or []:
                s, e = it.GetStart(), it.GetEnd()
                if e <= a or s >= b:
                    continue
                mpi = it.GetMediaPoolItem()
                if not mpi:
                    skipped += 1
                    continue
                cf = _cfps(mpi, fps)
                lo, hi = max(s, a), min(e, b)
                src0 = kt._src_start(it) + (lo - s) * cf / fps
                info = {"mediaPoolItem": mpi, "startFrame": int(round(src0)),
                        "endFrame": int(round(src0 + (hi - lo) * cf / fps)) - 1,
                        "mediaType": mt, "trackIndex": t, "recordFrame": base + lo - a}
                infos.append(info)
                props.append((info, it) if kind == "video" else None)
    placed = _append(pool, new, infos)
    keys = ("Pan", "Tilt", "ZoomX", "ZoomY", "RotationAngle", "CropLeft", "CropRight", "CropTop", "CropBottom",
            "Opacity", "FlipX", "FlipY")
    by_pos = {}
    for p in placed:
        by_pos[p.GetStart()] = by_pos.get(p.GetStart(), []) + [p]
    for pr in props:
        if not pr:
            continue
        info, src = pr
        for p in by_pos.get(info["recordFrame"], []):
            if p.GetTrackTypeAndIndex() == ["video", info["trackIndex"]]:
                for k in keys:
                    try:
                        val = src.GetProperty(k)
                        if val is not None:
                            p.SetProperty(k, val)
                    except Exception:
                        pass
    return new, len(placed), len(infos), skipped


def _cut_range(project, tl, a, b, name, in_place=False):
    """Duplicate of `tl` keeping everything (effects, titles, adjustment clips) that touches [a, b)
    (absolute frames), with In/Out set to the range. Returns (timeline, clips kept).
    in_place=True trims `tl` itself (already a copy)."""
    new = tl if in_place else tl.DuplicateTimeline(kt._unique(project, name))
    if not new:
        raise RuntimeError("Could not duplicate the timeline for %s" % name)
    gone, kept = [], 0
    for kind in ("video", "audio", "subtitle"):
        for t in range(1, (new.GetTrackCount(kind) or 0) + 1):
            for it in new.GetItemListInTrack(kind, t) or []:
                if it.GetEnd() <= a or it.GetStart() >= b:
                    gone.append(it)
                else:
                    kept += 1
    if gone:
        new.DeleteClips(gone, False)
    t0 = new.GetStartFrame()
    ra, rb = int(a - t0), int(b - t0)
    new.SetMarkInOut(ra, rb - 1)
    # In/Out set by a script isn't always saved with the project, so also keep the range in a marker
    old = (new.GetMarkers() or {}).get(ra) or {}
    if old:
        new.DeleteMarkerAtFrame(ra)
    new.AddMarker(ra, old.get("color") or "Sand", old.get("name") or "RENDER RANGE",
                  "Render range %d-%d (wf_queue uses it)" % (ra, rb), max(1, rb - ra), "ks_range %d %d" % (ra, rb))
    return new, kept


def _render_range(tl):
    """(first, last) absolute frames to render: In/Out if set, else a ks_range marker, else None."""
    t0 = tl.GetStartFrame()
    io = (tl.GetMarkInOut() or {}).get("video") or {}
    if "in" in io and "out" in io:
        return t0 + int(io["in"]), t0 + int(io["out"])
    for m in (tl.GetMarkers() or {}).values():
        cd = (m.get("customData") or "").split()
        if len(cd) == 3 and cd[0] == "ks_range":
            return t0 + int(cd[1]), t0 + int(cd[2]) - 1
    return None


def _build_part(project, tl, a, b, name, v):
    if (v.get("keep") or "all").strip().lower().startswith("m"):
        new, got, want, _ = _rebuild_range(project, tl, a, b, name)
        return "%s (%d/%d clips)" % (new.GetName(), got, want)
    new, kept = _cut_range(project, tl, a, b, name)
    return "%s (%d clips, In/Out set)" % (new.GetName(), kept)


def _timeline_env(tl, rate=10):
    """Loudness envelope of the longest audio clip, laid out in timeline seconds."""
    import kinetic_dropset as ds
    fps = kt._fps(tl)
    best = None
    for t in range(1, (tl.GetTrackCount("audio") or 0) + 1):
        for it in tl.GetItemListInTrack("audio", t) or []:
            if kt._path(it) and (best is None or it.GetDuration() > best.GetDuration()):
                best = it
    total = (tl.GetEndFrame() - tl.GetStartFrame()) / fps
    arr = [0.0] * int(total * rate + 1)
    if best is None:
        return arr, None
    path, src_s, dur_s = _src_secs(best, fps)
    env = ds._envelope(path, rate=rate, max_sec=src_s + dur_s + 1)
    off = (best.GetStart() - tl.GetStartFrame()) / fps
    for k in range(int(dur_s * rate)):
        i, j = int((off * rate)) + k, int(src_s * rate) + k
        if 0 <= i < len(arr) and j < len(env):
            arr[i] = env[j]
    return arr, best


def _lut_root():
    if sys.platform == "darwin":
        return "/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT"
    if os.name == "nt":
        return os.path.join(os.environ.get("PROGRAMDATA", "C:\\ProgramData"), "Blackmagic Design",
                            "DaVinci Resolve", "Support", "LUT")
    return "/opt/resolve/LUT"


def _install_lut(path):
    """Copy a .cube into Resolve's master LUT folder (SetLUT only accepts LUTs Resolve has discovered)."""
    dst_dir = os.path.join(_lut_root(), "Kinetic")
    try:
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, os.path.basename(path))
        if os.path.abspath(dst) != os.path.abspath(path):
            shutil.copyfile(path, dst)
        kt._project().RefreshLUTList()
        return dst
    except OSError:
        return path


def _graph(item):
    g = getattr(item, "GetNodeGraph", None)
    try:
        return g() if callable(g) else None
    except Exception:
        return None


def _scope_items(tl, scope):
    """Video items for a scope: all / before drop / after drop / track N."""
    scope = (scope or "all").strip().lower()
    drop = _drop_frame(tl)
    out = []
    tracks = range(1, (tl.GetTrackCount("video") or 0) + 1)
    if scope.startswith("track"):
        try:
            tracks = [int(scope.split()[-1])]
        except ValueError:
            pass
    for t in tracks:
        for it in tl.GetItemListInTrack("video", t) or []:
            if not it.GetMediaPoolItem():
                continue
            if scope.startswith("before") and drop is not None and it.GetStart() >= drop:
                continue
            if scope.startswith("after") and drop is not None and it.GetStart() < drop:
                continue
            out.append(it)
    return out


def _maybe_dup(project, tl, v, suffix):
    if _yes(v, "dup"):
        dup = tl.DuplicateTimeline(kt._unique(project, "%s %s" % (tl.GetName(), suffix)))
        if dup:
            project.SetCurrentTimeline(dup)
            return dup
    return tl


def _hub_sfx():
    try:
        with open(HUB_CFG, encoding="utf-8") as f:
            c = json.load(f)
        return ";".join(x for x in (c.get("sfx", ""), c.get("sfx2", "")) if x)
    except Exception:
        return ""


# ---------------------------------------------------------------- Thumbnail

def _contact_sheet(files, dst, cols=4, w=480, h=270):
    """Tile stills of any size (letterboxed) into one image. One input per still, so mixed vertical /
    landscape frames don't reset the filter the way an image sequence does."""
    args, chains, labels = ["ffmpeg", "-y", "-v", "error"], [], []
    for k, f in enumerate(files):
        args += ["-i", f]
        chains.append("[%d:v]scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2,"
                      "setsar=1[s%d]" % (k, w, h, w, h, k))
        labels.append("[s%d]" % k)
    n = len(files)
    pad = (-n) % cols if n > cols else 0
    for k in range(pad):
        chains.append("color=black:s=%dx%d:d=1[b%d]" % (w, h, k))
        labels.append("[b%d]" % k)
    m = n + pad
    if m == 1:
        graph = chains[0].replace("[s0]", "[out]")
    else:
        lay = "|".join("%d_%d" % ((k % cols) * w, (k // cols) * h) for k in range(m))
        graph = ";".join(chains) + ";%sxstack=inputs=%d:layout=%s[out]" % ("".join(labels), m, lay)
    rc, _, _ = _ff(args + ["-filter_complex", graph, "-map", "[out]", "-frames:v", "1", dst])
    return rc == 0 and os.path.isfile(dst)


def th_find(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    items = [i for i in kt._video_items(tl, int(_num(v, "track", 1))) if i.GetMediaPoolItem()]
    total = sum(i.GetDuration() for i in items) / fps
    step = max(_num(v, "step", 1.0), total / 400.0, 0.25)  # cap the work at ~400 samples
    jobs = []
    for it in items:
        path, a, d = _src_secs(it, fps)
        if path and os.path.isfile(path):
            jobs.append((path, a, d, it.GetStart()))
    print("Sampling %d clips..." % len(jobs))
    stats, cands = [], []
    for (path, a, d, start), frames in zip(jobs, _pmap(lambda j: _grab(j[0], j[1], j[2], step), jobs)):
        for k, fr in enumerate(frames):
            stats.append(frame_stats(fr, 160, 90))
            cands.append((path, a + k * step, start + int(round(k * step * fps))))
    if not cands:
        raise RuntimeError("No readable video clips on track %s" % v.get("track", "1"))
    scores = score_frames(stats)
    picks = pick_spaced([(s, c[2] / fps, c) for s, c in zip(scores, cands)], int(_num(v, "count", 8)),
                        _num(v, "gap", 3.0))
    out = _outdir(v, os.path.join("thumbnails", _safe(tl.GetName())))
    for old in os.listdir(out):
        if old.startswith("thumb_") and old.endswith(".png"):
            os.remove(os.path.join(out, old))
    vf = "eq=contrast=1.08:saturation=1.3:brightness=0.02,unsharp=5:5:0.8,vignette=PI/6" if _yes(v, "punch") else "null"
    saved = 0
    for n, (s, _, (path, t, frame)) in enumerate(sorted(picks, key=lambda p: p[2][2])):
        dst = os.path.join(out, "thumb_%02d.png" % (n + 1))
        rc, _, err = _ff(["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % t, "-i", path, "-frames:v", "1",
                          "-vf", vf, dst])
        if rc == 0 and os.path.isfile(dst):
            saved += 1
            if _yes(v, "markers"):
                _marker(tl, frame, "Purple", "THUMB %d" % (n + 1), "score %.2f - %s @ %.2fs" % (s, os.path.basename(path), t))
    sheet = os.path.join(out, "contact_sheet.jpg")
    if os.path.isfile(sheet):
        os.remove(sheet)
    if saved:
        _contact_sheet([os.path.join(out, "thumb_%02d.png" % (n + 1)) for n in range(saved)], sheet)
    _remember("th_build", "stills", out)
    return "Saved %d best frames (from %d samples) to %s%s" % (saved, len(cands), out,
                                                              " + contact_sheet.jpg" if os.path.isfile(sheet) else "")


def _title_comp(item, title, sub, font, size, color, pos):
    """Burn title (+ subtitle) into a clip with a Fusion comp: MediaIn -> Merge(Text+) -> MediaOut."""
    comp = item.AddFusionComp() if callable(getattr(item, "AddFusionComp", None)) else None
    if not comp:
        return False
    mi, mo = comp.FindTool("MediaIn1"), comp.FindTool("MediaOut1")
    if not (mi and mo):
        return False
    y = {"top": 0.82, "center": 0.5, "bottom": 0.18}.get((pos or "bottom").lower(), 0.18)
    r, g, b = hex_rgb(color)
    last = mi
    for k, (text, scale, dy) in enumerate(((title, 1.0, 0.0), (sub, 0.45, -0.09 * (size / 0.12)))):
        if not text:
            continue
        txt = comp.AddTool("TextPlus", 1, 2 + k)
        mg = comp.AddTool("Merge", 2, 2 + k)
        if not (txt and mg):
            return False
        for key, val in (("StyledText", text), ("Font", font or "Arial"), ("Style", "Bold"),
                         ("Size", size * scale), ("Center", {1: 0.5, 2: y + dy}), ("Red1", r), ("Green1", g),
                         ("Blue1", b), ("Enabled2", 1), ("Thickness2", 0.08), ("Red2", 0), ("Green2", 0),
                         ("Blue2", 0), ("Enabled3", 1), ("Red3", 0), ("Green3", 0), ("Blue3", 0)):
            try:
                txt.SetInput(key, val)
            except Exception:
                pass
        mg.ConnectInput("Background", last)
        mg.ConnectInput("Foreground", txt)
        last = mg
    mo.ConnectInput("Input", last)
    return True


def th_build(v):
    import kinetic_dropset as ds
    project = kt._project()
    pool = project.GetMediaPool()
    folder = v.get("stills") or ""
    files = [f for f in ds.files_in(folder, IMAGE_EXT) if not os.path.basename(f).startswith("contact_sheet")]
    if not files:
        raise RuntimeError("No stills in '%s' - run 'Find best frames' first or name a folder" % folder)
    clips = _import(pool, files, "Thumbnails")
    aspects = ["16:9", "9:16"] if (v.get("aspect") or "").lower() == "both" else [v.get("aspect") or "16:9"]
    made = []
    for asp in aspects:
        w, h = FORMATS.get(asp, FORMATS["16:9"])
        tl = pool.CreateEmptyTimeline(kt._unique(project, "Thumbnails %s" % asp.replace(":", "x")))
        if not tl:
            continue
        project.SetCurrentTimeline(tl)
        _set_format(tl, w, h)
        # stills ignore start/end frames and overwrite each other with recordFrame, so append them one by
        # one at their default length
        for c in clips:
            pool.AppendToTimeline([{"mediaPoolItem": c}])
        placed = tl.GetItemListInTrack("video", 1) or []
        titled = 0
        if v.get("title"):
            for it in placed:
                try:
                    if _title_comp(it, v.get("title"), v.get("sub"), v.get("font"), _num(v, "size", 0.12),
                                   v.get("color") or "FFFFFF", v.get("pos")):
                        titled += 1
                except Exception as e:
                    print("title failed: %s" % e)
        made.append("%s (%d stills, %d titled)" % (tl.GetName(), len(placed), titled))
    return "Built %s. Tweak the text on the Fusion page, then use 'Export thumbnails'." % ", ".join(made)


def th_export(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    out = _outdir(v, os.path.join("thumbnails", "export", _safe(tl.GetName())))
    ext = "." + (v.get("format") or "png").lower().strip(".")
    n = 0
    for k, it in enumerate(kt._video_items(tl, 1)):
        frame = it.GetStart() + max(0, it.GetDuration() // 2)
        tl.SetCurrentTimecode(kt._tc(tl, frame, fps))
        dst = os.path.join(out, "%s_%02d%s" % (_safe(tl.GetName()), k + 1, ext))
        if project.ExportCurrentFrameAsStill(dst) or (time.sleep(0.8) or project.ExportCurrentFrameAsStill(dst)):
            n += 1
    return "Exported %d stills to %s" % (n, out)


# ---------------------------------------------------------------- Short form

def sf_reframe(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    asp = v.get("aspect") or "9:16"
    if asp not in FORMATS:
        raise RuntimeError("Aspect must be one of %s" % ", ".join(FORMATS))
    w, h = FORMATS[asp]
    method = (v.get("method") or "smart").lower()
    dup = tl.DuplicateTimeline(kt._unique(project, "%s %s" % (tl.GetName(), asp.replace(":", "x"))))
    if not dup:
        raise RuntimeError("Could not duplicate the timeline")
    project.SetCurrentTimeline(dup)
    _set_format(dup, w, h)
    smart = panned = 0
    for t in range(1, (dup.GetTrackCount("video") or 0) + 1):
        for it in dup.GetItemListInTrack("video", t) or []:
            mpi = it.GetMediaPoolItem()
            if not mpi:
                continue
            sw, sh = _res(mpi)
            if sw and sh and abs(sw / float(sh) - w / float(h)) < 0.05:
                continue  # already the right shape
            if method == "smart":
                try:
                    if it.SmartReframe():
                        smart += 1
                        continue
                except Exception:
                    pass
            if method in ("smart", "subject") and sw and sh:
                path, a, d = _src_secs(it, fps)
                fr = _grab_one(path, a + d / 2) if path and os.path.isfile(path) else b""
                if fr:
                    s = max(w / float(sw), h / float(sh))
                    c = crop_center(column_interest(fr, 160, 90), w / (sw * s))
                    if it.SetProperty("Pan", pan_for(c, sw, sh, w, h)):
                        panned += 1
    return "Made '%s' (%dx%d): %d clips Smart Reframed, %d panned to the subject, rest centre-cropped" % (
        dup.GetName(), w, h, smart, panned)


def seam_slots(lo, b, every=2, flicker=True):
    """Spans of [lo, b) that show the lead-in footage at a loop seam, alternating every `every` frames
    and always ending on it, so the last frame flows into the first. flicker=False = a plain cut at lo."""
    if b <= lo:
        return []
    if not flicker:
        return [(lo, b)]
    out, hi = [], b
    while hi > lo:
        out.append((max(lo, hi - every), hi))
        hi -= 2 * every
    return out[::-1]


def sf_loop(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    start = (v.get("start") or "drop").strip().lower()
    if start.startswith("in"):
        io = _mark_in_out(tl)
        if not io:
            raise RuntimeError("Set an In mark on the timeline first (I key)")
        a = io[0]
    else:
        a = _drop_frame(tl) if start.startswith("drop") else _playhead(tl, fps)
        if a is None:
            raise RuntimeError("No DROP marker on this timeline" if start.startswith("drop") else "Could not read the playhead")
    bars = max(1, int(_num(v, "bars", 8)))
    bpm_text = (v.get("bpm") or "auto").strip().lower()
    a, b, bpm, beats = _beat_range(tl, fps, a, bars * 4, None if bpm_text in ("", "auto") else float(bpm_text))
    if b > tl.GetEndFrame():
        raise RuntimeError("%d bars from %s runs past the end of the timeline" % (bars, kt._tc(tl, a, fps)))
    seam = (v.get("seam") or "flicker").strip().lower()
    base_t = int(_num(v, "track", 1))
    every = max(1, int(_num(v, "every", 2)))
    n = int(round(_num(v, "seam_beats", 1) * 60.0 / bpm * fps)) if not seam.startswith("n") else 0
    slots = seam_slots(b - n, b, every, seam.startswith("f")) if n else []
    # the lead-in: the footage just before the loop's first frame, so the end runs straight into the start
    lead = sum(max(0, min(a, i.GetEnd()) - max(a - n, i.GetStart()))
               for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem())
    lead_ok = lead >= n
    if not lead_ok:
        raise RuntimeError("Not enough footage on track %d before %s for a %d-frame seam; set seam to none "
                           "or start later" % (base_t, kt._tc(tl, a, fps), n))
    name = kt._unique(project, "%s LOOP %d bars" % (tl.GetName(), bars))
    new = tl.DuplicateTimeline(name)
    if not new:
        raise RuntimeError("Could not duplicate the timeline")
    project.SetCurrentTimeline(new)
    done = total = graded = 0
    if slots:
        new_t = _track_above(new, base_t + 1)
        done, total, graded = _overlay(project, new, base_t, new_t, slots, shift=a - b)
    new, kept = _cut_range(project, new, a, b, name, in_place=True)
    _marker(new, b - n if n else b - 1, "Pink", "LOOP SEAM", "lead-in into the first frame", max(1, n))
    project.SetCurrentTimeline(new)
    secs = (b - a) / fps
    limit = "" if secs <= 90 else " Longer than 90s: Reels won't loop it."
    return ("Built '%s': %d bars at %.1f BPM (%.2fs, %s to %s, In/Out set). Seam: %s%s.%s" % (
        new.GetName(), bars, bpm, secs, kt._tc(new, a, fps), kt._tc(new, b, fps),
        "none" if not n else "%s over the last %d frames, %d/%d pieces, grade copied to %d" % (
            "flicker" if seam.startswith("f") else "cut", n, done, total, graded),
        "", limit))


def sf_hooks(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    rate = 10
    env, src = _timeline_env(tl, rate)
    if src is None:
        raise RuntimeError("Needs an audio clip on the timeline to find the loudest / busiest moments")
    length = _num(v, "length", 15)
    wins = hook_windows(env, rate, length, int(_num(v, "count", 3)), 2.0)
    cuts = [(c - tl.GetStartFrame()) / fps for c in _cuts(tl)]
    built = []
    for n, (a, b, sc) in enumerate(wins):
        a2 = snap_back(a, cuts, 1.5)
        b2 = a2 + (b - a)
        fa = tl.GetStartFrame() + int(round(a2 * fps))
        fb = tl.GetStartFrame() + int(round(b2 * fps))
        _marker(tl, fa, "Fuchsia", "HOOK %d" % (n + 1), "score %.2f, %.1fs" % (sc, b2 - a2), fb - fa)
        if _yes(v, "build", "no"):
            built.append(_build_part(project, tl, fa, fb, "%s HOOK %d" % (tl.GetName(), n + 1), v))
    project.SetCurrentTimeline(tl)
    return "Marked %d hooks (%s)%s" % (len(wins), ", ".join("%.1f-%.1fs" % (a, b) for a, b, _ in wins),
                                      ("; built " + ", ".join(built)) if built else "")


def sf_split(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    t0 = tl.GetStartFrame()
    total = (tl.GetEndFrame() - t0) / fps
    cuts = [(c - t0) / fps for c in _cuts(tl)] if _yes(v, "snap") else []
    parts = split_windows(total, _num(v, "length", 60), cuts, _num(v, "tol", 3))
    built = []
    for n, (a, b) in enumerate(parts):
        fa, fb = t0 + int(round(a * fps)), t0 + int(round(b * fps))
        _marker(tl, fa, "Sky", "PART %d" % (n + 1), "%.1f-%.1fs" % (a, b), fb - fa)
        if _yes(v, "build"):
            built.append(_build_part(project, tl, fa, fb, "%s PART %d" % (tl.GetName(), n + 1), v))
    project.SetCurrentTimeline(tl)
    return "%d parts: %s%s" % (len(parts), ", ".join("%.0f-%.0fs" % p for p in parts),
                               ("; built " + ", ".join(built)) if built else "")


SAFE_TRACK = "SAFE ZONE - disable before render"


def _rate(fps):
    """ffmpeg rate string, exact for the NTSC rates."""
    for nominal in (24, 30, 48, 60, 120):
        if abs(fps - nominal * 1000 / 1001.0) < 0.01:
            return "%d000/1001" % nominal
    return ("%.3f" % fps).rstrip("0").rstrip(".")


def sf_safe(v):
    project, tl = kt._need_tl()
    if (v.get("action") or "add").lower().startswith("r"):
        gone = 0
        for t in range((tl.GetTrackCount("video") or 0), 0, -1):
            if "SAFE ZONE" in (tl.GetTrackName("video", t) or "").upper():
                items = tl.GetItemListInTrack("video", t) or []
                if items:
                    tl.DeleteClips(items)
                tl.DeleteTrack("video", t)
                gone += 1
        return "Removed %d safe-zone track(s)" % gone
    plat = (v.get("platform") or "tiktok").lower().split()[0]
    zone = SAFE_ZONES.get(plat)
    if not zone:
        raise RuntimeError("Platform must be one of %s" % ", ".join(SAFE_ZONES))
    w, h = _tl_size(tl)
    d = os.path.join(OUT, "guides")
    os.makedirs(d, exist_ok=True)
    png = os.path.join(d, "safe_%s_%dx%d.png" % (plat, w, h))
    with open(png, "wb") as f:
        f.write(png_bytes(w, h, safe_zone_rows(w, h, zone)))
    fps = kt._fps(tl)
    loop = int(round(60 * fps))
    mov = os.path.join(d, "safe_%s_%dx%d_%s.mov" % (plat, w, h, ("%.3f" % fps).replace(".", "_")))
    if not os.path.isfile(mov):
        # a still can't be trimmed (Resolve gives it the default still length), so loop the guide into a
        # 60 s Animation movie with alpha and lay it end to end with exact source ranges
        rc, _, err = _ff(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", _rate(fps), "-i", png,
                          "-frames:v", str(loop), "-c:v", "qtrle", "-pix_fmt", "argb", mov])
        if rc != 0:
            raise RuntimeError("ffmpeg could not build the guide: %s" % err[-300:])
    pool = project.GetMediaPool()
    clip = (_import(pool, [mov], "Kinetic Guides") or [None])[0]
    if not clip:
        raise RuntimeError("Could not import %s" % mov)
    loop = min(loop, kt._frames_of(clip) or loop)
    tl.AddTrack("video")
    idx = tl.GetTrackCount("video")
    tl.SetTrackName("video", idx, SAFE_TRACK)
    start, end = tl.GetStartFrame(), tl.GetEndFrame()
    infos, pos = [], start
    while pos < end:
        n = min(loop, end - pos)
        infos.append({"mediaPoolItem": clip, "startFrame": 0, "endFrame": n - 1, "trackIndex": idx, "recordFrame": pos})
        pos += n
    _append(pool, tl, infos)
    return "Added %s guide on V%d '%s' (yellow box = safe area). Disable or remove it before rendering." % (
        plat, idx, SAFE_TRACK)


def sf_captions(v):
    project, tl = kt._need_tl()
    r = kt.R()
    lang = (v.get("language") or "auto").strip().upper().replace(" ", "_")
    s = {}
    for key, const in (("SUBTITLE_LANGUAGE", "AUTO_CAPTION_" + lang),
                       ("SUBTITLE_LINE_BREAK", "AUTO_CAPTION_LINE_DOUBLE" if _num(v, "lines", 1) >= 2 else "AUTO_CAPTION_LINE_SINGLE")):
        k, c = getattr(r, key, None), getattr(r, const, None)
        if k is not None and c is not None:
            s[k] = c
    for key, val in (("SUBTITLE_CHARS_PER_LINE", int(_num(v, "chars", 20))), ("SUBTITLE_GAP", int(_num(v, "gap", 0)))):
        k = getattr(r, key, None)
        if k is not None:
            s[k] = val
    if not tl.CreateSubtitlesFromAudio(s):
        raise RuntimeError("Resolve could not create captions (Studio only; needs speech on an audio track)")
    return "Captions added on a subtitle track. Style them in the Inspector (Track Style) or right-click the " \
           "track > Convert Subtitles to Text+."


# ---------------------------------------------------------------- Lyric video

def ly_build(v):
    import kinetic_dropset as ds
    from kinetic_audio import analyze
    project = kt._project()
    pool = project.GetMediaPool()
    song = (v.get("song") or "").strip().strip('"')
    lyr = (v.get("lyrics") or "").strip().strip('"')
    if not os.path.isfile(song):
        raise RuntimeError("Pick the song file")
    if not os.path.isfile(lyr):
        raise RuntimeError("Pick a lyrics file (.lrc, .srt or plain .txt lines)")
    a = analyze(song)
    beats, dur = a["beats"], a["duration"]
    with open(lyr, encoding="utf-8", errors="replace") as f:
        lines = ds.parse_lyrics(f.read(), beats, _num(v, "first", 0.0), int(_num(v, "per", 4)))
    style = (v.get("style") or "line").lower()
    cues = lyric_cues(lines, style)
    asp = v.get("aspect") or "16:9"
    w, h = FORMATS.get(asp, FORMATS["16:9"])
    name = os.path.splitext(os.path.basename(song))[0]
    tl = pool.CreateEmptyTimeline(kt._unique(project, "Lyric Video - %s" % name))
    if not tl:
        raise RuntimeError("Could not create a timeline")
    project.SetCurrentTimeline(tl)
    _set_format(tl, w, h)
    fps = kt._fps(tl)
    base = tl.GetStartFrame()
    end = int(round(dur * fps))
    rng = random.Random(v.get("seed") or None)
    bg = kt._dj_clips(pool, project, v.get("background") or "", "Lyric BG", "") if v.get("background") else []
    segs = []
    if bg:
        every = max(1, int(_num(v, "every", 4)))
        marks = sorted(set([0] + [int(round(t * fps)) for t in beats[every::every]] + [end]))
        deck = []
        for s, e in zip(marks, marks[1:]):
            if e - s < 2:
                continue
            if not deck:
                deck = bg[:]
                rng.shuffle(deck)
            c = deck.pop()
            cf = _cfps(c, fps)
            need = kt._src_len(e - s, fps, cf, False)
            total = kt._frames_of(c)
            need = min(need, total)
            st = rng.randrange(0, max(1, total - need))
            segs.append({"mediaPoolItem": c, "startFrame": st, "endFrame": st + need - 1, "mediaType": 1,
                         "trackIndex": 1, "recordFrame": base + s})
        _append(pool, tl, segs)
        kt._close_gaps(tl, pool, segs)
    s_clip = (_import(pool, [song], "Audio/Music") or [None])[0]
    if s_clip:
        _append(pool, tl, [{"mediaPoolItem": s_clip, "startFrame": 0, "endFrame": end - 1, "mediaType": 2,
                            "trackIndex": 1, "recordFrame": base}])
    out = _outdir(v, "lyrics")
    srt_path = os.path.join(out, "%s_%s.srt" % (_safe(name), style.replace(" ", "_")))
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(ds.srt(cues, 0.0, dur, fps))
    mode = (v.get("titles") or "text+").lower()
    made = 0
    if mode.startswith("mark"):
        for ca, cb, text in cues:
            fr = int(round(ca * fps))
            if fr < end:
                made += _marker(tl, base + fr, "Cyan", text, text, int(round((cb - ca) * fps)))
    elif mode.startswith("text"):
        made = _lyric_titles(project, pool, tl, cues, fps, end, w, h, v, style)
    note = ("Import %s with File > Import > Subtitle for exact timing." % srt_path) if not mode.startswith("sub") else \
        ("Subtitles: File > Import > Subtitle > %s, then drag it onto the timeline." % srt_path)
    return "Built '%s' (%s, %d background cuts, %d %s). %s" % (
        tl.GetName(), style, len(segs), made, "titles" if mode.startswith("text") else "markers", note)


def _clear_clip(project, fps, w, h, frames):
    """Transparent qtrle clip used as a carrier for lyric Text+ comps (trimmable, unlike a still)."""
    out = os.path.join(_outdir({}, "guides"), "clear_%dx%d_%s_%d.mov" % (w, h, _safe(_rate(fps)), frames))
    if not os.path.isfile(out):
        rc, _, err = _ff(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                          "color=c=0x00000000:s=%dx%d:r=%s,format=argb" % (w, h, _rate(fps)),
                          "-frames:v", str(frames), "-c:v", "qtrle", "-pix_fmt", "argb", out])
        if rc != 0 or not os.path.isfile(out):
            raise RuntimeError("ffmpeg could not build the title carrier: %s" % err[-300:])
    return out


def _lyric_titles(project, pool, tl, cues, fps, end, w, h, v, style):
    """One Text+ per cue on V2, each exactly as long as its cue. Titles are laid as transparent clips with a
    Fusion comp because InsertFusionTitleIntoTimeline ripples (splits and pushes) the song."""
    spans = []
    for ca, cb, text in cues:
        a, b = int(round(ca * fps)), min(end, int(round(cb * fps)))
        if b - a >= 2:
            spans.append((a, b, text))
    if not spans:
        return 0
    longest = max(b - a for a, b, _ in spans)
    clip = (_import(pool, [_clear_clip(project, fps, w, h, max(longest, int(fps * 10)))], "Kinetic Guides") or [None])[0]
    if not clip:
        return 0
    while (tl.GetTrackCount("video") or 0) < 2:
        if not tl.AddTrack("video"):
            break
    tl.SetTrackName("video", 2, "Lyrics")
    base = tl.GetStartFrame()
    _append(pool, tl, [{"mediaPoolItem": clip, "startFrame": 0, "endFrame": b - a - 1, "mediaType": 1,
                        "trackIndex": 2, "recordFrame": base + a} for a, b, _ in spans])
    items = {i.GetStart() - base: i for i in tl.GetItemListInTrack("video", 2) or []}
    word = style.startswith("word")
    size = _num(v, "size", 0.16 if word else 0.09)
    pos = "bottom" if style.startswith("lower") else (v.get("pos") or "center")
    made = 0
    for a, b, text in spans:
        it = items.get(a)
        try:
            if it and _title_comp(it, text.upper() if word else text, "", v.get("font") or "Arial", size,
                                  v.get("color") or "FFFFFF", pos):
                made += 1
        except Exception as e:
            print("lyric title failed: %s" % e)
    return made


# ---------------------------------------------------------------- Sound bed

def sb_build(v):
    import kinetic_extras as kx
    import kinetic_dropset as ds
    project, tl = kt._need_tl()
    pool = project.GetMediaPool()
    fps = kt._fps(tl)
    t0 = tl.GetStartFrame()
    total = (tl.GetEndFrame() - t0) / fps
    lib = kx.SfxLibrary(v.get("sfx") or _hub_sfx())
    if not lib:
        raise RuntimeError("No SFX found - set the SFX folder(s) (';' between folders)")
    cuts = [(c - t0) / fps for c in _cuts(tl)] if _yes(v, "cuts") else []
    dmode = (v.get("drop") or "auto").strip().lower()
    drop = None
    if dmode == "auto":
        f = _drop_frame(tl)
        if f is not None:
            drop = (f - t0) / fps
        else:
            env, src = _timeline_env(tl, 4)
            if src is not None:
                drop = ds.find_drop(env, 0.25)
    elif dmode not in ("", "none", "no", "off"):
        drop = _num(v, "drop", 0)
    hits = [(f - t0) / fps for f, name, _ in _markers(tl)
            if _yes(v, "markers") and name.strip().upper() not in ("DROP",) and not name.upper().startswith(("HOOK", "PART", "THUMB"))]
    rng = random.Random(v.get("seed") or None)
    ev = plan_sfx(cuts, drop, hits, total, _num(v, "density", 1.0), rng, _num(v, "lead", 0.25))
    gain = _num(v, "gain", -6)
    items = []
    for t, cat, g, anchor in ev:
        f = lib.pick(cat, rng)
        if not f:
            continue
        d = min(kx.media_duration(f) or 1.0, 6.0 if cat == "riser" else 3.0)
        start = t - d if anchor == "end" else t
        if start < 0:
            continue
        items.append((f, start, d, g + gain))
    if not items:
        raise RuntimeError("Nothing to place (no cuts / drop / markers matched your SFX names)")
    out = _outdir(v, "sfx_beds")
    path = os.path.join(out, "%s_sfx_bed_%s.wav" % (_safe(tl.GetName()), time.strftime("%H%M%S")))
    parts, batch = [], 24
    for n in range(0, len(items), batch):
        part = "%s.part%d.wav" % (path, n)
        if kx._mix(items[n:n + batch], part, total, fps):
            parts.append(part)
    if not parts:
        raise RuntimeError("ffmpeg could not mix the SFX")
    if len(parts) == 1:
        shutil.move(parts[0], path)
    else:
        kx._mix([(p, 0.0, total, 0) for p in parts], path, total, fps)
        for p in parts:
            os.remove(p)
    clip = (_import(pool, [path], "Audio/SFX") or [None])[0]
    if not clip:
        return "Mixed %d SFX into %s (import it manually)" % (len(items), path)
    project.SetCurrentTimeline(tl)
    tl.AddTrack("audio", "stereo")
    idx = tl.GetTrackCount("audio")
    tl.SetTrackName("audio", idx, "SFX BED")
    pool.AppendToTimeline([{"mediaPoolItem": clip, "mediaType": 2, "trackIndex": idx, "recordFrame": t0}])
    counts = {}
    for _, cat, _, _ in ev:
        counts[cat] = counts.get(cat, 0) + 1
    return "SFX bed on A%d: %d sounds (%s)%s -> %s" % (
        idx, len(items), ", ".join("%d %s" % (n, c) for c, n in sorted(counts.items())),
        "" if drop is None else ", drop at %.1fs" % drop, path)


# ---------------------------------------------------------------- Color

def co_look(v):
    import kinetic_lut as kl
    project, tl = kt._need_tl()
    look = (v.get("look") or "teal_orange").strip().strip('"')
    if os.path.isfile(look):
        lut = look
    elif look in kl.PALETTES:
        lut = kl.lut_for(os.path.join(OUT, "luts"), look)
    else:
        raise RuntimeError("Look must be a .cube file or one of: %s" % ", ".join(sorted(kl.PALETTES)))
    lut = _install_lut(lut)
    tl = _maybe_dup(project, tl, v, "graded")
    node = int(_num(v, "node", 1))
    ok = bad = 0
    for it in _scope_items(tl, v.get("scope")):
        g = _graph(it)
        try:
            done = g.SetLUT(node, lut) if g else it.SetLUT(node, lut)
        except Exception:
            done = False
        ok, bad = (ok + 1, bad) if done else (ok, bad + 1)
    return "Look '%s' on %d clips in '%s'%s" % (os.path.basename(lut), ok, tl.GetName(),
                                               (" (%d failed - is the node index right?)" % bad) if bad else "")


def co_match(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    tl = _maybe_dup(project, tl, v, "matched")
    items = _scope_items(tl, v.get("scope"))
    ref_item = _clip_under_playhead(tl, fps) if (v.get("ref") or "current").lower().startswith("c") else None
    ref_item = ref_item or (items[0] if items else None)
    if not ref_item:
        raise RuntimeError("No clips to match")

    def mean(src):
        path, a, d = src
        return _mean_rgb(_grab_one(path, a + d / 2, 32, 18)) if path and os.path.isfile(path) else None

    ref = mean(_src_secs(ref_item, fps))
    if not ref:
        raise RuntimeError("Could not read the reference clip")
    node = int(_num(v, "node", 1))
    n = 0
    items = [it for it in items if it.GetUniqueId() != ref_item.GetUniqueId()]
    for it, cur in zip(items, _pmap(mean, [_src_secs(it, fps) for it in items])):
        if not cur:
            continue
        sl = cdl_slope(ref, cur)
        if it.SetCDL({"NodeIndex": str(node), "Slope": "%g %g %g" % sl, "Offset": "0 0 0", "Power": "1 1 1",
                      "Saturation": "1"}):
            n += 1
    return "Matched %d clips to '%s' (CDL slope on node %d) in '%s'" % (n, ref_item.GetName(), node, tl.GetName())


def co_drx(v):
    project, tl = kt._need_tl()
    path = (v.get("drx") or "").strip().strip('"')
    if not os.path.isfile(path):
        raise RuntimeError("Pick a .drx grade file (Color page > Gallery > right-click a still > Export)")
    tl = _maybe_dup(project, tl, v, "graded")
    mode = {"no keyframes": 0, "source": 1, "timecode": 2}.get((v.get("mode") or "no keyframes").lower(), 0)
    n = 0
    for it in _scope_items(tl, v.get("scope")):
        g = _graph(it)
        if g and g.ApplyGradeFromDRX(path, mode):
            n += 1
    return "Applied %s to %d clips in '%s'" % (os.path.basename(path), n, tl.GetName())


def _playhead(tl, fps):
    """Playhead as an absolute frame (inverse of kt._tc)."""
    try:
        h, m, sec, f = [int(x) for x in tl.GetCurrentTimecode().replace(";", ":").split(":")]
    except (AttributeError, ValueError):
        return None
    return ((h * 60 + m) * 60 + sec) * int(round(fps)) + f


def _clip_under_playhead(tl, fps):
    """The footage clip under the playhead on the lowest track; GetCurrentVideoItem returns the top item,
    which is often an adjustment clip or title with no grade of its own."""
    at = _playhead(tl, fps)
    if at is not None:
        for it in _scope_items(tl, "all"):
            if it.GetStart() <= at < it.GetEnd():
                return it
    cur = tl.GetCurrentVideoItem()
    return cur if cur and cur.GetMediaPoolItem() else None


def _mark_in_out(tl):
    """(in, out) as absolute frames with out exclusive, or None when no In/Out is set."""
    try:
        m = (tl.GetMarkInOut() or {}).get("video") or {}
    except Exception:
        return None
    if "in" not in m or "out" not in m:
        return None
    base = tl.GetStartFrame()
    a, b = base + int(m["in"]), base + int(m["out"]) + 1
    return (a, b) if b > a else None


def _track_above(tl, idx):
    """Inserts an empty video track at `idx` (falls back to a new top track); returns its index."""
    n = tl.GetTrackCount("video") or 0
    if idx <= n:
        try:
            if tl.AddTrack("video", {"index": idx}) and (tl.GetTrackCount("video") or 0) == n + 1 \
                    and not tl.GetItemListInTrack("video", idx):
                return idx
        except Exception:
            pass
        if (tl.GetTrackCount("video") or 0) > n:
            return next(t for t in range(n + 1, 0, -1) if not tl.GetItemListInTrack("video", t))
    if not tl.AddTrack("video"):
        raise RuntimeError("Could not add a video track")
    return tl.GetTrackCount("video")


def _song_beats(tl, fps, lo, hi, bpm=None, pad=6.0):
    """(bpm, beat positions as absolute timeline frames) of the song playing over [lo, hi),
    fitted on that stretch only (with `pad` seconds either side). None when no song is there."""
    import tempfile
    import kinetic_audio as ka
    song = None
    for t in range(1, (tl.GetTrackCount("audio") or 0) + 1):
        for it in tl.GetItemListInTrack("audio", t) or []:
            if kt._path(it) and it.GetStart() < hi and it.GetEnd() > lo \
                    and (song is None or it.GetDuration() > song.GetDuration()):
                song = it
    if song is None:
        return None
    path, src_s, _ = _src_secs(song, fps)
    w0 = max(0.0, src_s + (lo - song.GetStart()) / fps - pad)
    w1 = src_s + (hi - song.GetStart()) / fps + pad
    tmp = tempfile.mkdtemp()
    wav = os.path.join(tmp, "beats.wav")
    try:
        code, _, err = _ff(["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % w0, "-t", "%.3f" % (w1 - w0),
                            "-i", path, "-vn", "-ac", "1", "-ar", "22050", wav])
        if code or not os.path.isfile(wav):
            raise RuntimeError("Could not read the song %s: %s" % (os.path.basename(path), err.strip()[-200:]))
        samples, sr = ka.load_wav_mono(wav)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    flux, dt = ka.onset_strength(samples, sr)
    est = bpm or ka.estimate_tempo(flux, dt)
    beats, got = ka.beat_grid(flux, dt, est, len(samples) / float(sr), refine=0.0 if bpm else 0.03)
    return got, [song.GetStart() + (w0 + t - src_s) * fps for t in beats]


def _overlay(project, tl, src_t, new_t, slots, shift=0, slip=0, look=None):
    """Copies footage from track `src_t` onto track `new_t` for each (lo, hi) record span.
    The footage at record frame x comes from timeline frame x + `shift` (0 = the same spot) and `slip` frames later
    in the source clip (earlier when the clip runs out). Transforms are copied from the source clip, then
    `look` (punch / rotate / nudge / opacity) is added; the source clip's grade is copied over.
    Returns (pieces placed, pieces wanted, pieces graded)."""
    fps = kt._fps(tl)
    look = look or {}
    src_items = [i for i in kt._video_items(tl, src_t) if i.GetMediaPoolItem()]
    infos, owners = [], []
    for lo, hi in slots:
        for it in src_items:
            s, e = it.GetStart() - shift, it.GetEnd() - shift
            x0, x1 = max(lo, s), min(hi, e)
            if x1 <= x0:
                continue
            mpi = it.GetMediaPoolItem()
            cf = _cfps(mpi, fps)
            src0 = kt._src_start(it) + (x0 - s) * cf / fps
            n = rc.src_frames(x1 - x0, fps / cf)
            try:
                frames = int(float(mpi.GetClipProperty("Frames") or 0))
            except (TypeError, ValueError):
                frames = 0
            off = slip * cf / fps
            if frames and src0 + off + n > frames:
                off = -off
            src0 = int(round(max(0.0, src0 + off)))
            infos.append({"mediaPoolItem": mpi, "startFrame": src0, "endFrame": src0 + n - 1, "mediaType": 1,
                          "trackIndex": new_t, "recordFrame": x0})
            owners.append(it)
    placed = _append(project.GetMediaPool(), tl, infos)
    by_pos = {p.GetStart(): p for p in placed if p.GetTrackTypeAndIndex() == ["video", new_t]}
    pairs = [(by_pos[i["recordFrame"]], src) for i, src in zip(infos, owners) if i["recordFrame"] in by_pos]
    return len(pairs), len(infos), _dress(pairs, look)


def _dress(pairs, look=None):
    """For each (new piece, source clip): copy the source's transform, add `look` (punch / rotate / nudge /
    opacity), colour the piece pink and copy the source's grade over. Returns how many were graded."""
    look = look or {}
    keys = ("Pan", "Tilt", "ZoomX", "ZoomY", "RotationAngle", "CropLeft", "CropRight", "CropTop", "CropBottom",
            "FlipX", "FlipY")
    groups = {}
    for p, src in pairs:
        cur = {}
        for k in keys:
            try:
                val = src.GetProperty(k)
                if val is not None:
                    cur[k] = val
                    p.SetProperty(k, val)
            except Exception:
                pass
        if "punch" in look:
            p.SetProperty("ZoomX", float(cur.get("ZoomX", 1.0)) * look["punch"])
            p.SetProperty("ZoomY", float(cur.get("ZoomY", 1.0)) * look["punch"])
            p.SetProperty("RotationAngle", float(cur.get("RotationAngle", 0.0)) + look.get("rotate", 0.0))
            p.SetProperty("Pan", float(cur.get("Pan", 0.0)) + look.get("nudge", 0.0))
            p.SetProperty("Tilt", float(cur.get("Tilt", 0.0)) - look.get("nudge", 0.0) / 2.0)
        if "opacity" in look:
            p.SetProperty("Opacity", look["opacity"])
        try:
            p.SetClipColor("Pink")
        except Exception:
            pass
        groups.setdefault(id(src), (src, []))[1].append(p)
    graded = 0
    for src, items in groups.values():
        try:
            if src.CopyGrades(items):
                graded += len(items)
        except Exception:
            pass
    return graded


def _beat_range(tl, fps, a, beats_wanted, bpm=None):
    """Snaps `a` to the nearest beat of the song and returns (a, b, bpm, beat frames) spanning `beats_wanted` beats."""
    hi = a + int(beats_wanted * 60.0 / 70.0 * fps) + int(2 * fps)
    got = _song_beats(tl, fps, a, hi, bpm)
    if got:
        bpm, beats = got
    elif bpm:
        beats = [a + k * 60.0 / bpm * fps for k in range(int(beats_wanted) + 2)]
    else:
        raise RuntimeError("No song on the timeline there; type the BPM instead of auto")
    step = beats[1] - beats[0] if len(beats) > 1 else 60.0 / bpm * fps
    while beats[0] > a - step:
        beats.insert(0, beats[0] - step)
    i = min(range(len(beats)), key=lambda k: abs(beats[k] - a))
    while len(beats) <= i + beats_wanted:
        beats.append(beats[-1] + step)
    return int(round(beats[i])), int(round(beats[i + int(beats_wanted)])), bpm, beats


def sf_flicker(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    start = (v.get("start") or "playhead").strip().lower()
    sync = (v.get("sync") or "off").strip().lower()
    sync = "off" if sync.startswith(("off", "no")) else ("grid" if sync.startswith("grid") else "beats")
    len_text = (v.get("length") or "0.75").strip()
    in_out = None
    if start.startswith("in"):
        in_out = _mark_in_out(tl)
        if not in_out:
            raise RuntimeError("Set In and Out marks on the timeline first (I / O keys)")
        a = in_out[0]
    else:
        a = _drop_frame(tl) if start.startswith("drop") else _playhead(tl, fps)
        if a is None:
            raise RuntimeError("No DROP marker on this timeline" if start.startswith("drop") else "Could not read the playhead")

    bpm_text = (v.get("bpm") or "auto").strip().lower()
    bpm = None if bpm_text in ("", "auto") else float(bpm_text)
    beats = None
    if sync != "off" or any(u in len_text.lower() for u in ("beat", "bar")):
        hi = in_out[1] if in_out else a + int(20 * fps)
        got = _song_beats(tl, fps, a, hi, bpm)
        if got:
            bpm, beats = got
        elif bpm:
            beats = [a + k * 60.0 / bpm * fps for k in range(int((hi - a) / (60.0 / bpm * fps)) + 2)]
        else:
            raise RuntimeError("No song on the timeline under that range; type the BPM instead of auto")
    if beats:
        step = beats[1] - beats[0] if len(beats) > 1 else 60.0 / bpm * fps
        while beats[0] > a - step:
            beats.insert(0, beats[0] - step)
    note = (v.get("note") or "1/4").strip()
    if note not in NOTE_DIV:
        raise RuntimeError("Note must be one of %s" % " / ".join(NOTE_DIV))
    hits = []
    if sync != "off":
        grid = subdivide(beats, NOTE_DIV[note])
        a = int(round(min(grid, key=lambda g: abs(g - a))))  # start on the beat
    if in_out:
        b = in_out[1]
    else:
        b = a + parse_length(len_text, fps, bpm)
    if sync != "off":
        while grid[-1] < b:
            grid.append(grid[-1] + (grid[-1] - grid[-2]))
        hits = sorted(set(int(round(g)) for g in grid if a <= round(g) < b))

    base_t = int(_num(v, "track", 1))
    angle = (v.get("angle") or "fake").strip().lower()
    fake = not angle.startswith("track")
    b_t = base_t if fake else int(angle.split()[-1])
    if not fake and b_t <= base_t:
        raise RuntimeError("The second camera's track must be above track %d" % base_t)
    ghost = (v.get("style") or "cut").strip().lower().startswith("ghost")
    every = max(1, int(_num(v, "every", 2)))
    slip = int(_num(v, "slip", 2)) if fake else 0
    punch, rot, nudge = _num(v, "punch", 1.08), _num(v, "rotate", 1.5), _num(v, "nudge", 20)
    opacity = _num(v, "opacity", 45)

    # B slots = when angle B shows. fake: B (same clip, punched in) goes over the main track in those slots.
    # real: A goes over the second camera everywhere else, so B shows through in the slots.
    if sync == "beats":
        slots = beat_slots(hits, b, every, int(_num(v, "pieces", 2)))
    elif sync == "grid":
        slots = grid_slots(hits, b)
    else:
        slots = flicker_slots(a, b, every, ghost)
    if not fake:
        slots = complement(slots, a, b) if not (ghost and sync == "off") else slots
    src_t = base_t
    src_items = [i for i in kt._video_items(tl, src_t) if i.GetMediaPoolItem()]
    if not any(i.GetStart() < b and i.GetEnd() > a for i in src_items):
        raise RuntimeError("No footage on track %d between %s and %s" % (src_t, kt._tc(tl, a, fps), kt._tc(tl, b, fps)))
    if not fake and not any(i.GetStart() < b and i.GetEnd() > a for i in kt._video_items(tl, b_t)):
        raise RuntimeError("No second-camera footage on track %d in that range" % b_t)

    tl = _maybe_dup(project, tl, v, "flicker")
    new_t = _track_above(tl, (base_t if fake else b_t) + 1)
    look = {"punch": punch, "rotate": rot, "nudge": nudge} if fake else {}
    if ghost:
        look["opacity"] = opacity
    done, total, graded = _overlay(project, tl, src_t, new_t, slots, slip=slip, look=look)
    tempo = " on %s notes at %.1f BPM (%d hits)" % (note, bpm, len(hits)) if sync != "off" else ""
    _marker(tl, a, "Pink", "FLICKER", "%s, every %d fr%s" % ("ghost" if ghost else "cut", every, tempo), b - a)
    secs = (b - a) / fps
    warn = ""
    if secs > 1.5 and not ghost:
        warn = " Long flicker (%.1fs): keep it short; fast flicker can bother photosensitive viewers." % secs
    return ("%s%s on %s: %d of %d pieces on V%d (%s), %s to %s (%.2fs), grade copied to %d.%s" % (
        "Ghost angle" if ghost else "Flicker cut", tempo, tl.GetName(), done, total, new_t,
        "fake angle %.2fx, %+.1f deg, slip %d fr" % (punch, rot, slip) if fake else "V%d over the 2nd camera on V%d" % (src_t, b_t),
        kt._tc(tl, a, fps), kt._tc(tl, b, fps), secs, graded, warn))


def _shutter_block(comp, src, drop=1, smear=1):
    """Low-shutter-speed look in Fusion: hold every frame for `drop` frames (frame drop / step print) and blend
    the `smear` frames before each held frame (a long exposure). Pure time remaps (no frame-to-frame state),
    so any frame renders the same whenever it's asked for. Comp frames are the clip's own frame rate.
    Returns the last tool."""
    at = comp.GetAttrs() or {}
    s0 = int(at.get("COMPN_RenderStart") or 0)
    g0 = int(min(s0, at.get("COMPN_GlobalStart", s0) or 0))  # handles before the cut: real frames to smear
    hold = "(floor((time-%d)/%d)*%d+%d)" % (s0, drop, drop, s0) if drop > 1 else "time"
    out = None
    for k in range(max(1, smear)):
        ts = comp.AddTool("TimeStretcher", 1, 2 + k)
        if not ts:
            break
        ts.ConnectInput("Input", src)
        ts.SourceTime.SetExpression("max(%d, %s-%d)" % (g0, hold, k))
        try:
            ts.SetInput("InterpolateBetweenFrames", 0)
        except Exception:
            pass
        if out is None:
            out = ts
            continue
        mg = comp.AddTool("Merge", 2, 2 + k)
        if not mg:
            break
        mg.ConnectInput("Background", out)
        mg.ConnectInput("Foreground", ts)
        mg.SetInput("Blend", 1.0 / (k + 1))  # running average: every tap weighs the same
        out = mg
    return out or src


def _fusion_look(item, kind=None, amount=1.0, drop=1, smear=1):
    """Adds a Fusion comp to `item`: an optional frame drop / shutter smear, then halation (warm glow around
    highlights), bloom (white glow) or dark (a darker, punchier 'photo' frame). Tweak it on the Fusion page.
    Returns True when built."""
    if not kind and drop <= 1 and smear <= 1:
        return False
    comp = item.AddFusionComp() if callable(getattr(item, "AddFusionComp", None)) else None
    if not comp:
        return False
    mi, mo = comp.FindTool("MediaIn1"), comp.FindTool("MediaOut1")
    if not (mi and mo):
        return False
    last = _shutter_block(comp, mi, drop, smear) if drop > 1 or smear > 1 else mi
    if kind == "dark":
        tool, sets = "BrightnessContrast", (("Gain", max(0.05, min(1.0, amount))), ("Contrast", 0.2),
                                            ("Saturation", 0.85))
    elif kind:
        warm = kind == "halation"
        tool, sets = "SoftGlow", (("Threshold", 0.6 if warm else 0.7), ("Gain", (0.9 if warm else 0.7) * amount),
                                  ("XGlowSize", 18 if warm else 12), ("RedScale", 1.0),
                                  ("GreenScale", 0.45 if warm else 1.0), ("BlueScale", 0.25 if warm else 1.0))
    if kind:
        t = comp.AddTool(tool, 3, 1)
        if not t:
            return False
        for k, val in sets:
            try:
                t.SetInput(k, val)
            except Exception:
                pass
        t.ConnectInput("Input", last)
        last = t
    mo.ConnectInput("Input", last)
    return True


def _shutter_args(v, drop_default="1"):
    drop = max(1, int(_num(v, "drop", float(drop_default))))
    sm = (v.get("smear") or "match").strip().lower()
    smear = drop if sm.startswith("m") else max(1, int(float(sm or 1)))
    return drop, smear


def sf_bounce(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    start = (v.get("start") or "playhead").strip().lower()
    in_out = None
    if start.startswith("in"):
        in_out = _mark_in_out(tl)
        if not in_out:
            raise RuntimeError("Set In and Out marks on the timeline first (I / O keys)")
        a = in_out[0]
    else:
        a = _drop_frame(tl) if start.startswith("drop") else _playhead(tl, fps)
        if a is None:
            raise RuntimeError("No DROP marker on this timeline" if start.startswith("drop") else "Could not read the playhead")
    piece = (v.get("piece") or "0.2").strip().lower()
    len_text = (v.get("length") or "1.6").strip()
    bpm_text = (v.get("bpm") or "auto").strip().lower()
    bpm = None if bpm_text in ("", "auto") else float(bpm_text)
    if piece in NOTE_DIV or any(u in len_text.lower() for u in ("beat", "bar")):
        snapped, _, bpm, _ = _beat_range(tl, fps, a, 1, bpm)
        if not in_out:
            a = snapped  # start on the beat
    if piece in NOTE_DIV:
        step = 60.0 / bpm * fps / NOTE_DIV[piece]
        how = "%s notes at %.1f BPM" % (piece, bpm)
    else:
        try:
            step = float(piece.split()[0]) * fps
        except ValueError:
            raise RuntimeError("Piece must be seconds (0.2) or a note: %s" % " / ".join(NOTE_DIV))
        how = "%.2fs pieces" % (step / fps)
    if step < 2:
        raise RuntimeError("Pieces that short (%.1f frames) won't read; use 0.1s or longer" % step)
    b = in_out[1] if in_out else a + parse_length(len_text, fps, bpm)
    base_t = int(_num(v, "track", 1))
    if not any(i.GetStart() <= a < i.GetEnd() for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem()):
        raise RuntimeError("No footage on track %d at %s" % (base_t, kt._tc(tl, a, fps)))
    advance = (v.get("travel") or "hold").strip().lower().startswith("adv")
    glow = (v.get("glow") or "halation").strip().lower()
    glow = glow if glow in ("halation", "bloom") else None
    strength, dark = _num(v, "strength", 1.0), _num(v, "dark", 0.6)
    swap = _yes(v, "swap", "no")
    punch = _num(v, "punch", 1.0)
    drop, smear = _shutter_args(v)

    tl = _maybe_dup(project, tl, v, "bounce")
    new_t = _track_above(tl, base_t + 1)
    slots = bounce_slots(a, b, step, 1 if advance else 0)
    src_items = [i for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem()]
    infos, owners = [], []
    for lo, hi, f, rev in slots:
        it = next((i for i in src_items if i.GetStart() <= f < i.GetEnd()), None) \
            or min(src_items, key=lambda i: min(abs(i.GetStart() - f), abs(i.GetEnd() - 1 - f)))
        mpi = it.GetMediaPoolItem()
        cf = _cfps(mpi, fps)
        n = rc.src_frames(hi - lo, fps / cf)
        src0 = kt._src_start(it) + (f - it.GetStart()) * cf / fps
        try:
            frames = int(float(mpi.GetClipProperty("Frames") or 0))
        except (TypeError, ValueError):
            frames = 0
        if frames:
            src0 = min(src0, frames - n)
        src0 = int(round(max(0.0, src0)))
        infos.append({"mediaPoolItem": mpi, "startFrame": src0, "endFrame": src0 + n - 1, "mediaType": 1,
                      "trackIndex": new_t, "recordFrame": lo})
        owners.append((it, rev))
    placed = _append(project.GetMediaPool(), tl, infos)
    by_pos = {p.GetStart(): p for p in placed if p.GetTrackTypeAndIndex() == ["video", new_t]}
    fwd, back, flipped = [], [], 0
    for info, (src, rev) in zip(infos, owners):
        p = by_pos.get(info["recordFrame"])
        if not p:
            continue
        if rev:
            try:
                flipped += bool(p.SetSpeed({"Percentage": -100}))
            except Exception:
                pass
        (back if rev else fwd).append((p, src))
    graded = _dress(fwd) + _dress(back, {"punch": punch, "rotate": 0.0, "nudge": 0.0} if punch != 1.0 else None)
    glow_set, dark_set = (back, fwd) if swap else (fwd, back)
    looked = 0
    for p, _ in glow_set:
        looked += _fusion_look(p, glow, strength, drop, smear)
    for p, _ in dark_set:
        looked += _fusion_look(p, "dark" if dark < 1.0 else None, dark, drop, smear)
    _marker(tl, a, "Pink", "BOUNCE", "%s, %s" % (how, "advancing" if advance else "holding"), b - a)
    secs = (b - a) / fps
    note = ""
    if drop > 1 or smear > 1:
        note += " Frame drop: each frame held %d, %d frames smeared." % (drop, smear)
    if flipped < len(back):
        note += " Only %d of %d pieces reversed (needs Resolve 21's scripting SetSpeed)." % (flipped, len(back))
    if secs > 3:
        note += " Long bounce (%.1fs): it reads best on a short hit." % secs
    return ("Bounce stutter (%s) on %s: %d of %d pieces on V%d, %d reversed, %s to %s (%.2fs). "
            "Looks: %s on %s pieces, dark on %s (%d Fusion comps, tweak on the Fusion page); grade copied to %d.%s" % (
                how, tl.GetName(), len(fwd) + len(back), len(infos), new_t, flipped, kt._tc(tl, a, fps),
                kt._tc(tl, b, fps), secs, glow or "no glow", "reversed" if swap else "forward",
                "forward" if swap else "reversed", looked, graded, note))


def _gray_frames(path, t, count, w, h):
    """`count` consecutive frames from `t` seconds as w x h grayscale bytes."""
    _, out, _ = _ff(["ffmpeg", "-v", "error", "-ss", "%.4f" % max(0.0, t), "-i", path, "-frames:v", str(count),
                     "-vf", "scale=%d:%d" % (w, h), "-an", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    return [out[k * w * h:(k + 1) * w * h] for k in range(len(out) // (w * h))]


def _wiggle_measure(path, src0, cf, sw, sh, pivot, views, gap, target=0.015):
    """Tracks the pivot and four background points from source frame `src0`. Picks the frame gap (when `gap` is
    None) where the background has moved ~`target` of the width relative to the pivot (= the parallax).
    Returns (gap, parallax as a fraction of the width, [pivot shift of each view in source px],
    [mean brightness 0-255 of each view])."""
    W = 320
    H = max(2, int(round(W * sh / float(sw) / 2)) * 2)
    need = 1 + (views - 1) * (gap or 15)
    frames = _gray_frames(path, (src0 - 0.25) / cf, need, W, H)
    if len(frames) < 2:
        raise RuntimeError("Could not read frames from %s" % os.path.basename(path))
    pts = [(pivot[0] * W, pivot[1] * H)] + [(x * W, y * H) for x, y in ((.2, .25), (.8, .25), (.2, .8), (.8, .8))]
    cum, track, par = [(0.0, 0.0)] * len(pts), [[(0.0, 0.0)] * len(pts)], [0.0]
    for f in range(1, len(frames)):
        nxt = []
        for (x, y), (ux, uy) in zip(pts, cum):
            d = match_shift(frames[f - 1], frames[f], W, H, x + ux, y + uy, 16, 8, 2) or (0.0, 0.0)
            nxt.append((ux + d[0], uy + d[1]))
        cum = nxt
        track.append(cum)
        rel = sorted(math.hypot(cx - cum[0][0], cy - cum[0][1]) for cx, cy in cum[1:])
        par.append(rel[-2] / W)
        if gap is None and par[-1] >= target:
            gap = f
            break
    if gap is None:
        gap = max(1, min(6, (len(frames) - 1) // max(1, views - 1)))
    last = (views - 1) * gap
    if last >= len(track):  # extend the pivot track to the last view
        more = _gray_frames(path, (src0 + len(track) - 1 - 0.25) / cf, last - len(track) + 2, W, H)
        x, y = pts[0]
        for f in range(1, len(more)):
            ux, uy = track[-1][0]
            d = match_shift(more[f - 1], more[f], W, H, x + ux, y + uy, 16, 8, 2) or (0.0, 0.0)
            track.append([(ux + d[0], uy + d[1])])
    # match each view straight against view A: the better of the chained track and a wide direct search,
    # then refine at 960 px
    W2 = 960
    H2 = max(2, int(round(W2 * sh / float(sw) / 2)) * 2)
    k2 = W2 / float(W)
    base = _gray_frames(path, (src0 - 0.25) / cf, 1, W2, H2)
    if not base:
        raise RuntimeError("Could not read frames from %s" % os.path.basename(path))
    small0 = frames[0]
    px, py = pivot[0] * W, pivot[1] * H
    shifts, luma, err = [(0.0, 0.0)], [sum(base[0]) / float(len(base[0]))], 0.0
    for k in range(1, views):
        f = min(k * gap, len(track) - 1)
        small = _gray_frames(path, (src0 + k * gap - 0.25) / cf, 1, W, H)
        img = _gray_frames(path, (src0 + k * gap - 0.25) / cf, 1, W2, H2)
        if not small or not img:
            raise RuntimeError("Could not read frames from %s" % os.path.basename(path))
        tries = []
        for guess, search in ((track[f][0], 6), ((0.0, 0.0), int(W * 0.12))):
            i = {}
            d = match_shift(small0, small[0], W, H, px, py, 16, search, 2, guess, i)
            if d:
                tries.append((i["err"], d))
        g = min(tries)[1] if tries else track[f][0]
        i = {}
        d = match_shift(base[0], img[0], W2, H2, pivot[0] * W2, pivot[1] * H2, 48, 4, 3, (g[0] * k2, g[1] * k2), i)
        if d:
            err = max(err, i["err"])
        d = d or (g[0] * k2, g[1] * k2)
        luma.append(sum(img[0]) / float(len(img[0])))
        shifts.append((d[0] * sw / float(W2), d[1] * sh / float(H2)))
    return gap, par[min(gap, len(par) - 1)], shifts, luma, err


def sf_wiggle(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    start = (v.get("start") or "playhead").strip().lower()
    in_out = _mark_in_out(tl) if start.startswith("in") else None
    if start.startswith("in") and not in_out:
        raise RuntimeError("Set In and Out marks on the timeline first (I / O keys)")
    if in_out:
        a = in_out[0]
    else:
        a = _drop_frame(tl) if start.startswith("drop") else _playhead(tl, fps)
        if a is None:
            raise RuntimeError("No DROP marker on this timeline" if start.startswith("drop") else "Could not read the playhead")
    hold = (v.get("hold") or "0.12").strip().lower()
    len_text = (v.get("length") or "1.5").strip()
    bpm_text = (v.get("bpm") or "auto").strip().lower()
    bpm = None if bpm_text in ("", "auto") else float(bpm_text)
    if hold in NOTE_DIV or any(u in len_text.lower() for u in ("beat", "bar")):
        snapped, _, bpm, _ = _beat_range(tl, fps, a, 1, bpm)
        if not in_out:
            a = snapped
    if hold in NOTE_DIV:
        step, how = 60.0 / bpm * fps / NOTE_DIV[hold], "%s notes at %.1f BPM" % (hold, bpm)
    else:
        try:
            step = float(hold.split()[0]) * fps
        except ValueError:
            raise RuntimeError("Hold must be seconds (0.12) or a note: %s" % " / ".join(NOTE_DIV))
        how = "%.2fs per view" % (step / fps)
    step = max(1.0, step)
    b = in_out[1] if in_out else a + parse_length(len_text, fps, bpm)
    views = max(2, min(4, int(_num(v, "views", 2))))
    gap_text = (v.get("gap") or "auto").strip().lower()
    gap = None if gap_text in ("", "auto") else max(1, int(float(gap_text)))
    piv = (v.get("pivot") or "center").strip().lower()
    try:
        pivot = (0.5, 0.5) if piv.startswith("c") else tuple(max(0.05, min(0.95, float(x))) for x in piv.split(","))[:2]
    except ValueError:
        raise RuntimeError("Pivot must be center or x,y fractions of the frame (0.5,0.4)")
    motion = (v.get("motion") or "freeze").strip().lower()
    rev = motion.startswith("rev")
    live = rev or motion.startswith("live")
    looks = (v.get("looks") or "none").strip().lower()
    base_t = int(_num(v, "track", 1))
    it = next((i for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem() and i.GetStart() <= a < i.GetEnd()), None)
    if not it:
        raise RuntimeError("No footage on track %d at %s" % (base_t, kt._tc(tl, a, fps)))
    mpi = it.GetMediaPoolItem()
    cf = _cfps(mpi, fps)
    path = kt._path(it)
    try:
        sw, sh = [int(x) for x in str(mpi.GetClipProperty("Resolution")).lower().split("x")[:2]]
    except ValueError:
        sw, sh = int(tl.GetSetting("timelineResolutionWidth")), int(tl.GetSetting("timelineResolutionHeight"))
    tw, th = int(tl.GetSetting("timelineResolutionWidth")), int(tl.GetSetting("timelineResolutionHeight"))
    src_a = kt._src_start(it) + (a - it.GetStart()) * cf / fps
    gap, par, shifts, luma, err = _wiggle_measure(path, int(round(src_a)), cf, sw, sh, pivot, views, gap)

    tl = _maybe_dup(project, tl, v, "wiggle")
    new_t = _track_above(tl, base_t + 1)
    it = next(i for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem() and i.GetStart() <= a < i.GetEnd())
    try:
        frames = int(float(mpi.GetClipProperty("Frames") or 0))
    except (TypeError, ValueError):
        frames = 0
    slots = rc.fit_slots(wiggle_slots(a, b, step, views), fps / cf)
    infos, which = [], []
    for lo, hi, k, n in slots:
        # reverse rewinds the range: the last slot ends on the first frame
        src0 = src_a + k * gap + ((b - hi) * cf / fps if rev else (lo - a) * cf / fps if live else 0)
        if frames:
            src0 = min(src0, frames - n)
        src0 = int(round(max(0.0, src0)))
        infos.append({"mediaPoolItem": mpi, "startFrame": src0, "endFrame": src0 + n - 1, "mediaType": 1,
                      "trackIndex": new_t, "recordFrame": lo})
        which.append(k)
    placed = _append(project.GetMediaPool(), tl, infos)
    by_pos = {p.GetStart(): p for p in placed if p.GetTrackTypeAndIndex() == ["video", new_t]}
    pieces = [(by_pos[i["recordFrame"]], k) for i, k in zip(infos, which) if i["recordFrame"] in by_pos]
    graded = _dress([(p, it) for p, _ in pieces])
    flipped = 0
    if rev:
        for p, _ in pieces:
            try:
                flipped += bool(p.SetSpeed({"Percentage": -100}))
            except Exception:
                pass

    def prop(k, d):
        try:
            return float(it.GetProperty(k))
        except (TypeError, ValueError):
            return d
    z0, pan0, tilt0 = prop("ZoomX", 1.0), prop("Pan", 0.0), prop("Tilt", 0.0)
    px = fit_scale(tw, th, sw, sh, tl.GetSetting("timelineInputResMismatchBehavior")) * z0
    punch_text = (v.get("punch") or "auto").strip().lower()
    need = max([0.0] + [2 * abs(dx) * px / tw for dx, _ in shifts] + [2 * abs(dy) * px / th for _, dy in shifts])
    punch = min(1.2, 1.0 + need * 1.1 + 0.005) if punch_text in ("", "auto") else max(1.0, float(punch_text))
    for p, k in pieces:
        dx, dy = shifts[k]
        p.SetProperty("ZoomX", z0 * punch)
        p.SetProperty("ZoomY", z0 * punch)
        p.SetProperty("Pan", pan0 - dx * px * punch)
        p.SetProperty("Tilt", tilt0 + dy * px * punch)
    comps = 0
    for p, k in pieces:
        kind = None
        if looks.startswith("glow"):
            kind = "halation" if k == 0 else "dark"
        amount = 1.0 if kind == "halation" else 0.6
        comps += _fusion_look(p, kind, amount, 1 if live else 1000000, 1)
    _marker(tl, a, "Pink", "WIGGLE 3D", "%d views, gap %d fr, %s" % (views, gap, how), b - a)
    warn = ""
    if par < 0.006:
        warn += (" Very little parallax here (%.1f%% of the width): wiggle 3D needs the camera moving sideways "
                 "or orbiting; try a bigger gap or another moment." % (par * 100))
    if rev and flipped < len(pieces):
        warn += " Only %d of %d pieces reversed (needs Resolve 21's scripting SetSpeed)." % (flipped, len(pieces))
    if err > 0.6:
        warn += (" Weak lock on the pivot (blurry or moving there): set the pivot on a sharp, still subject, "
                 "e.g. 0.4,0.6.")
    elif need * 1.1 > 0.195:
        warn += " Big shift between views, so edges may show even at 1.2x: try a smaller gap."
    jump = (max(luma) - min(luma)) / max(1.0, max(luma))
    if jump > 0.15:
        warn += (" The views differ %d%% in brightness (flashing lights?), so it will flicker: try gap %d or "
                 "another moment." % (jump * 100, gap + 1))
        if fps / step > 3 and (b - a) > fps:
            warn += " Over 3 flashes a second for more than a second can bother photosensitive viewers."
    return ("Wiggle 3D on %s: %d views %d frames apart (%.1f%% parallax), %s, %s, %d pieces on V%d, aligned on the "
            "pivot (%s) with a %.3fx punch-in, %s to %s. Grade copied to %d, %d Fusion comps.%s" % (
                tl.GetName(), views, gap, par * 100, how, "reversed" if rev else "live" if live else "frozen", len(pieces), new_t,
                "center" if piv.startswith("c") else "%.2f,%.2f" % pivot, punch, kt._tc(tl, a, fps),
                kt._tc(tl, b, fps), graded, comps, warn))


def sf_shutter(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    start = (v.get("start") or "playhead").strip().lower()
    len_text = (v.get("length") or "1").strip()
    in_out = _mark_in_out(tl) if start.startswith("in") else None
    if start.startswith("in") and not in_out:
        raise RuntimeError("Set In and Out marks on the timeline first (I / O keys)")
    if in_out:
        a, b = in_out
    else:
        a = _drop_frame(tl) if start.startswith("drop") else _playhead(tl, fps)
        if a is None:
            raise RuntimeError("No DROP marker on this timeline" if start.startswith("drop") else "Could not read the playhead")
        bpm = None
        if any(u in len_text.lower() for u in ("beat", "bar")):
            bpm_text = (v.get("bpm") or "auto").strip().lower()
            a, _, bpm, _ = _beat_range(tl, fps, a, 1, None if bpm_text in ("", "auto") else float(bpm_text))
        b = a + parse_length(len_text, fps, bpm)
    drop, smear = _shutter_args(v, "3")
    if drop <= 1 and smear <= 1:
        raise RuntimeError("Set the frame drop above 1 and/or the smear above 1")
    base_t = int(_num(v, "track", 1))
    if not any(i.GetStart() < b and i.GetEnd() > a for i in kt._video_items(tl, base_t) if i.GetMediaPoolItem()):
        raise RuntimeError("No footage on track %d between %s and %s" % (base_t, kt._tc(tl, a, fps), kt._tc(tl, b, fps)))
    tl = _maybe_dup(project, tl, v, "shutter")
    new_t = _track_above(tl, base_t + 1)
    done, total, graded = _overlay(project, tl, base_t, new_t, [(a, b)])
    pieces = [p for p in kt._video_items(tl, new_t) if p.GetStart() < b and p.GetEnd() > a]
    built = sum(_fusion_look(p, None, 1.0, drop, smear) for p in pieces)
    cf = _cfps(pieces[0].GetMediaPoolItem(), fps) if pieces else fps
    _marker(tl, a, "Pink", "SHUTTER", "hold %d, smear %d" % (drop, smear), b - a)
    return ("Frame drop on %s: %s to %s (%.2fs) on V%d, each frame held %d (~%.0f fps look), %d frames smeared "
            "into each (%d Fusion comps on %d of %d pieces; grade copied to %d). Tweak the TimeStretchers / "
            "Merges on the Fusion page." % (tl.GetName(), kt._tc(tl, a, fps), kt._tc(tl, b, fps), (b - a) / fps,
                                            new_t, drop, cf / drop, smear, built, done, total, graded))


def co_copy(v):
    project, tl = kt._need_tl()
    src = _clip_under_playhead(tl, kt._fps(tl))
    if not src:
        raise RuntimeError("Park the playhead on the clip whose grade you want to copy")
    targets = [i for i in _scope_items(tl, v.get("scope")) if i.GetUniqueId() != src.GetUniqueId()]
    if not targets:
        return "No other clips"
    ok = src.CopyGrades(targets)
    return "Copied the grade of '%s' to %d clips%s" % (src.GetName(), len(targets), "" if ok else " (Resolve said no)")


def co_reset(v):
    project, tl = kt._need_tl()
    if not _yes(v, "confirm", "no"):
        return "This removes grades. Type yes in 'Really reset' to go ahead."
    n = 0
    for it in _scope_items(tl, v.get("scope")):
        g = _graph(it)
        if g and g.ResetAllGrades():
            n += 1
    return "Reset grades on %d clips" % n


# ---------------------------------------------------------------- Workflow

# ---------------------------------------------------------------- Long form

def yt_chapters(v):
    project, tl = kt._need_tl()
    fps, t0 = kt._fps(tl), tl.GetStartFrame()
    total = (tl.GetEndFrame() - t0) / fps
    color = (v.get("color") or CHAPTER_COLOR).strip().title()
    min_len = max(10.0, _num(v, "min", 10))
    mode = (v.get("source") or "auto").strip().lower()
    pts = chapter_points(tl.GetMarkers() or {}, fps, color)
    how = "from your markers"
    if mode.startswith("d") or (not mode.startswith("m") and len(pts) < 2):
        env, _ = _timeline_env(tl, rate=10)
        secs = section_points(env, 10, min_len, int(_num(v, "max", 12)))
        drop = _drop_frame(tl)
        pts = []
        if drop is not None:
            ds_ = (drop - t0) / fps
            pts.append((ds_, "Drop"))
            secs = [x for x in secs if abs(x - ds_) >= min_len]
        pts += [(x, "") for x in secs]
        how = "detected from the music"
    chapters = chapter_list(pts, total, min_len)
    marked = 0
    if how.startswith("detected") and _yes(v, "mark"):
        tl.DeleteMarkerByCustomData("ks_chapter")
        for t, n in chapters:
            marked += _marker(tl, t0 + int(round(t * fps)), color, n, "YouTube chapter", 1, "ks_chapter")
    text = chapter_text(chapters, total)
    path = os.path.join(_outdir(v, "chapters"), "%s_chapters.txt" % _safe(tl.GetName()))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    notes = []
    if len(chapters) < 3:
        notes.append("YouTube needs at least 3 chapters (each 10 s+): add %s markers and run again" % color)
    if marked:
        notes.append("added %d %s markers - rename them, then run again with source = markers" % (marked, color))
    return "%d chapters %s -> %s%s\n\nPaste into the YouTube description:\n%s" % (
        len(chapters), how, path, ("\n" + "; ".join(notes)) if notes else "", text)


# ---------------------------------------------------------------- Publish

def _timeline_for(project, tl, asp, method):
    """The timeline to render `asp` from: this one if it already has that size, a matching '<name> WxH'
    timeline you made earlier, else a new reframed copy."""
    w, h = FORMATS[asp]
    if _tl_size(tl) == (w, h):
        return tl, "as is"
    want = "%s %s" % (tl.GetName(), asp.replace(":", "x"))
    for i in range(1, (project.GetTimelineCount() or 0) + 1):
        t = project.GetTimelineByIndex(i)
        if t.GetName() == want and _tl_size(t) == (w, h):
            return t, "existing"
    project.SetCurrentTimeline(tl)
    if method == "fit":
        dup = tl.DuplicateTimeline(kt._unique(project, want))
        project.SetCurrentTimeline(dup)
        _set_format(dup, w, h, "scaleToFit")
        return dup, "new, letterboxed"
    sf_reframe({"aspect": asp, "method": method})
    return project.GetCurrentTimeline(), "new, reframed (%s)" % method


def pb_all(v):
    project, tl = kt._need_tl()
    keys = [k.strip().lower() for k in (v.get("platforms") or "").replace(",", ";").split(";") if k.strip()]
    bad = [k for k in keys if k not in PLATFORMS]
    if bad or not keys:
        raise RuntimeError("Platforms must be from: %s" % ", ".join(PLATFORMS))
    fps = kt._fps(tl)
    rng = _render_range(tl)
    dur = ((rng[1] - rng[0] + 1) if rng else (tl.GetEndFrame() - tl.GetStartFrame())) / fps
    groups, warn = publish_jobs(keys, dur)
    method = (v.get("reframe") or "subject").strip().lower()
    method = method if method in ("smart", "subject", "center", "fit") else "subject"
    out = _outdir(v, "publish")
    codecs = list((project.GetRenderCodecs("mp4") or {}).values())
    base = _safe(tl.GetName())
    jobs, lines, safe_off = [], [], 0
    for asp, codec, ks in groups:
        t, how = _timeline_for(project, tl, asp, method)
        project.SetCurrentTimeline(t)
        for i in range(1, (t.GetTrackCount("video") or 0) + 1):
            if t.GetTrackName("video", i) == SAFE_TRACK and t.GetIsTrackEnabled("video", i):
                t.SetTrackEnable("video", i, False)
                safe_off += 1
        c = codec if codec in codecs else next((x for x in codecs if codec[-3:] in x), codec)
        project.SetCurrentRenderFormatAndCodec("mp4", c)
        w, h = (3840, 2160) if codec == "H265" and asp == "16:9" else FORMATS[asp]
        name = "%s_%s" % (base, "+".join(ks))
        rs = {"TargetDir": out, "CustomName": name, "FormatWidth": w, "FormatHeight": h,
              "ExportVideo": True, "ExportAudio": True}
        r = _render_range(t)
        rs.update({"SelectAllFrames": False, "MarkIn": r[0], "MarkOut": r[1]} if r else {"SelectAllFrames": True})
        project.SetRenderSettings(rs)
        j = project.AddRenderJob()
        if j:
            jobs.append(j)
            lines.append("%s %dx%d %s from '%s' (%s)" % ("/".join(PLATFORMS[k][0] for k in ks), w, h, c, t.GetName(), how))
    project.SetCurrentTimeline(tl)
    if jobs and _yes(v, "start"):
        project.StartRendering(jobs)
    msg = "%s %d render job(s) -> %s\n%s" % ("Rendering" if jobs and _yes(v, "start") else "Queued", len(jobs), out,
                                            "\n".join(lines))
    if safe_off:
        msg += "\nTurned off the safe-zone guide on %d timeline(s)" % safe_off
    if warn:
        msg += "\nToo long: " + "; ".join(warn) + " (use Short form > Split into parts)"
    return msg


def wf_bins(v):
    pool = kt._project().GetMediaPool()
    made = [p for p in (v.get("bins") or BINS).split(";") if p.strip() and _bin(pool, p.strip())]
    return "Bins ready: %s" % ", ".join(made)


def wf_formats(v):
    project, tl = kt._need_tl()
    made = []
    for asp in [a.strip() for a in (v.get("formats") or "9:16;4:5;1:1").replace(",", ";").split(";") if a.strip()]:
        if asp not in FORMATS:
            continue
        w, h = FORMATS[asp]
        if (w, h) == _tl_size(tl):
            continue
        project.SetCurrentTimeline(tl)
        dup = tl.DuplicateTimeline(kt._unique(project, "%s %s" % (tl.GetName(), asp.replace(":", "x"))))
        if dup:
            project.SetCurrentTimeline(dup)
            _set_format(dup, w, h, v.get("fit") or "scaleToCrop")
            made.append(dup.GetName())
    project.SetCurrentTimeline(tl)
    return "Created %s" % (", ".join(made) or "nothing (formats: %s)" % ", ".join(FORMATS))


def wf_presets(v):
    project = kt._project()
    codecs = project.GetRenderCodecs("mp4") or {}
    names = list(codecs.values())
    done = []
    for name, (w, h, codec) in PRESETS.items():
        c = codec if codec in names else next((x for x in names if codec[-3:] in x), codec)
        project.SetCurrentRenderFormatAndCodec("mp4", c)
        project.SetRenderSettings({"FormatWidth": w, "FormatHeight": h, "ExportVideo": True, "ExportAudio": True})
        if name in (project.GetRenderPresetList() or []):
            project.DeleteRenderPreset(name)
        if project.SaveAsNewRenderPreset(name):
            done.append(name)
    return "Saved render presets: %s" % (", ".join(done) or "none")


def wf_queue(v):
    project = kt._project()
    preset = v.get("preset") or "KS Vertical 1080x1920"
    pat = v.get("timelines") or ""
    tls = [project.GetTimelineByIndex(i) for i in range(1, (project.GetTimelineCount() or 0) + 1)]
    tls = [t for t in tls if match_any(t.GetName(), pat)] if pat else [project.GetCurrentTimeline()]
    out = _outdir(v, "renders")
    jobs, ranged = [], 0
    for t in [t for t in tls if t]:
        project.SetCurrentTimeline(t)
        if not project.LoadRenderPreset(preset):
            raise RuntimeError("No render preset '%s' - run 'Save render presets' first" % preset)
        w, h = _tl_size(t)
        rs = {"TargetDir": out, "CustomName": _safe(t.GetName()), "FormatWidth": w, "FormatHeight": h}
        rng = _render_range(t)  # hook / part timelines carry their range
        if rng:
            rs.update({"SelectAllFrames": False, "MarkIn": rng[0], "MarkOut": rng[1]})
            ranged += 1
        else:
            rs["SelectAllFrames"] = True
        project.SetRenderSettings(rs)
        j = project.AddRenderJob()
        if j:
            jobs.append(j)
    if jobs and _yes(v, "start", "no"):
        project.StartRendering(jobs)
    return "Queued %d render job(s) with '%s'%s -> %s" % (
        len(jobs), preset, (" (%d using their part / hook range)" % ranged) if ranged else "", out)


def wf_backup(v):
    pm = kt.R().GetProjectManager()
    project = pm.GetCurrentProject()
    pm.SaveProject()
    d = (v.get("out") or "").strip() or os.path.join(os.path.expanduser("~"), "Movies", "Kinetic Backups")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s_%s.drp" % (_safe(project.GetName()), time.strftime("%Y%m%d_%H%M%S")))
    if not pm.ExportProject(project.GetName(), path, _yes(v, "stills")):
        raise RuntimeError("Resolve could not export the project")
    return "Backed up to %s" % path


def _empty_bins(folder, out):
    for sub in folder.GetSubFolderList() or []:
        _empty_bins(sub, out)
        if not (sub.GetClipList() or []) and all(s in out for s in sub.GetSubFolderList() or []):
            out.append(sub)
    return out


def wf_cleanup(v):
    project = kt._project()
    pool = project.GetMediaPool()
    cur = project.GetCurrentTimeline()
    tls = [project.GetTimelineByIndex(i) for i in range(1, (project.GetTimelineCount() or 0) + 1)]
    doomed = [t for t in tls if t and match_any(t.GetName(), v.get("pattern") or "zz*;t_*")]
    empties = _empty_bins(pool.GetRootFolder(), []) if _yes(v, "bins", "no") else []
    names = ", ".join(t.GetName() for t in doomed[:30]) + (" ..." if len(doomed) > 30 else "")
    if not _yes(v, "confirm", "no"):
        return "Would delete %d timeline(s): %s%s. Type yes in 'Really delete' to go ahead." % (
            len(doomed), names or "-", ("; and %d empty bins" % len(empties)) if empties else "")
    if cur and any(t.GetUniqueId() == cur.GetUniqueId() for t in doomed):
        keep = next((t for t in tls if t and all(t.GetUniqueId() != d.GetUniqueId() for d in doomed)), None)
        if keep:
            project.SetCurrentTimeline(keep)
    ok = pool.DeleteTimelines(doomed) if doomed else True
    if empties:
        pool.DeleteFolders(empties)
    return "Deleted %d timeline(s)%s%s" % (len(doomed), ("; %d empty bins" % len(empties)) if empties else "",
                                          "" if ok else " (Resolve reported a problem)")


# ---------------------------------------------------------------- Preflight

_FONTS = {}


def installed_fonts(dirs=None):
    if _FONTS.get("set") is not None and dirs is None:
        return _FONTS["set"]
    names = set()
    for d in dirs or FONT_DIRS:
        if not d or not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for fn in files:
                if fn.lower().endswith((".ttf", ".otf", ".ttc", ".dfont")):
                    try:
                        names |= font_names(os.path.join(root, fn))
                    except Exception:
                        pass
    if dirs is None:
        _FONTS["set"] = names
    return names


def pf_check(v):
    project, tl = kt._need_tl()
    fps = kt._fps(tl)
    t0, t1 = tl.GetStartFrame(), tl.GetEndFrame()
    tw, th = _tl_size(tl)
    minf = int(_num(v, "minframes", 2))
    probs = []
    offline, small, fps_off = set(), set(), {}
    missing = {}
    fonts = installed_fonts() if _yes(v, "fonts") else None
    for kind in ("video", "audio"):
        for t in range(1, (tl.GetTrackCount(kind) or 0) + 1):
            tag = "%s%d" % (kind[0].upper(), t)
            enabled = tl.GetIsTrackEnabled(kind, t)
            name = tl.GetTrackName(kind, t) or ""
            if kind == "video" and "SAFE ZONE" in name.upper() and enabled:
                probs.append((None, "safe zone", "%s '%s' is still enabled - disable it before rendering" % (tag, name)))
            elif not enabled:
                probs.append((None, "track off", "%s is disabled" % tag))
            items = tl.GetItemListInTrack(kind, t) or []
            for it in items:
                s, d = it.GetStart(), it.GetDuration()
                en = getattr(it, "GetClipEnabled", None)
                if callable(en) and en() is False:
                    probs.append((s, "clip off", "%s: '%s' is disabled" % (tag, it.GetName())))
                if kind == "video" and d < minf:
                    probs.append((s, "flash frame", "%s: '%s' is only %d frame(s)" % (tag, it.GetName(), d)))
                mpi = it.GetMediaPoolItem()
                if mpi:
                    p = mpi.GetClipProperty("File Path") or ""
                    if p and not os.path.exists(p) and p not in offline:
                        offline.add(p)
                        probs.append((s, "offline", "Missing media: %s" % p))
                    if kind == "video" and p:
                        cf = _cfps(mpi, fps)
                        if abs(cf - fps) > 0.02:
                            fps_off[round(cf, 3)] = fps_off.get(round(cf, 3), 0) + 1
                        sw, sh = _res(mpi)
                        if sw and sh and max(tw / float(sw), th / float(sh)) > 1.05 and p not in small:
                            small.add(p)
                            probs.append((s, "upscaled", "%s is %dx%d, upscaled to %dx%d" % (os.path.basename(p), sw, sh, tw, th)))
                elif kind == "video" and fonts is not None:
                    n = it.GetFusionCompCount() if callable(getattr(it, "GetFusionCompCount", None)) else 0
                    for ci in range(1, (n or 0) + 1):
                        comp = it.GetFusionCompByIndex(ci)
                        tools = comp.GetToolList(False, "TextPlus") if comp else None
                        for tool in (tools.values() if isinstance(tools, dict) else tools or []):
                            f = tool.GetInput("Font") or ""
                            if f and f.strip().lower() not in fonts:
                                missing.setdefault(f, []).append(s)
            if kind == "video" and t == 1:
                for a, b in find_gaps([(i.GetStart(), i.GetEnd()) for i in items], t0, t1):
                    probs.append((a, "gap", "Gap on V1: %d frame(s) at %s" % (b - a, kt._tc(tl, a, fps))))
    for f, where in missing.items():
        probs.append((where[0], "font", "Font '%s' is not installed (%d title(s)) - install it or change it" % (f, len(where))))
    for cf, n in fps_off.items():
        probs.append((None, "fps", "%d clip(s) at %g fps in a %g fps timeline" % (n, cf, fps)))
    if _yes(v, "black", "no"):
        for it in kt._video_items(tl, 1):
            path, a, d = _src_secs(it, fps)
            if not path or not os.path.isfile(path):
                continue
            _, _, err = _ff(["ffmpeg", "-v", "info", "-ss", "%.3f" % a, "-t", "%.3f" % d, "-i", path, "-an",
                             "-vf", "scale=160:-2,blackdetect=d=0.04:pix_th=0.06", "-f", "null", "-"])
            for line in err.splitlines():
                if "black_start:" in line:
                    try:
                        bs = float(line.split("black_start:")[1].split()[0])
                    except (IndexError, ValueError):
                        continue
                    probs.append((it.GetStart() + int(bs * fps), "black", "Black frames in '%s'" % it.GetName()))
    marked = 0
    if _yes(v, "markers"):
        for f, kind, text in probs:
            if f is not None and marked < 300 and _marker(tl, f, "Red", "PREFLIGHT " + kind, text):
                marked += 1
    out = _outdir(v, "preflight")
    rep = os.path.join(out, "%s_%s.txt" % (_safe(tl.GetName()), time.strftime("%Y%m%d_%H%M%S")))
    with open(rep, "w", encoding="utf-8") as f:
        f.write("Preflight: %s (%dx%d @ %g fps)\n\n" % (tl.GetName(), tw, th, fps))
        for fr, kind, text in probs:
            f.write("%-12s %-12s %s\n" % (kt._tc(tl, fr, fps) if fr is not None else "-", kind, text))
        if not probs:
            f.write("No problems found.\n")
    counts = {}
    for _, kind, _ in probs:
        counts[kind] = counts.get(kind, 0) + 1
    head = "Preflight OK - nothing found" if not probs else "Preflight: " + ", ".join(
        "%d %s" % (n, k) for k, n in sorted(counts.items()))
    return "%s. %d red markers. Report: %s" % (head, marked, rep)


# ---------------------------------------------------------------- UI

TABS = [
    ("Thumbnail", [
        ("th_find", "Find best frames", "Scores frames on V1 (sharp, colourful, well exposed), saves the best as PNGs + a contact sheet, and marks them. Takes ~30 s for 100 clips - Resolve is busy until it finishes.",
         [("count", "How many", "8"), ("step", "Sample every (sec)", "1"), ("gap", "Min seconds apart", "3"),
          ("punch", "Punch up contrast/colour (yes/no)", "yes"), ("markers", "Add THUMB markers (yes/no)", "yes"),
          ("track", "Video track", "1"), ("out", "Output folder (blank = repo/out)", "")], th_find),
        ("th_build", "Build thumbnail timeline", "Puts the stills on a 16:9 and/or 9:16 timeline with your title burned in (edit it on the Fusion page).",
         [("stills", "Stills folder", ""), ("aspect", "Aspect: 16:9 / 9:16 / both", "16:9"), ("title", "Title text", ""),
          ("sub", "Subtitle (optional)", ""), ("font", "Font", "Arial"), ("size", "Size (0.05-0.3)", "0.12"),
          ("color", "Colour hex", "FFFFFF"), ("pos", "Position: top / center / bottom", "bottom")], th_build),
        ("th_export", "Export thumbnails", "Exports the middle frame of every clip on the current timeline as a still.",
         [("format", "Format: png / jpg / tif", "png"), ("out", "Output folder (blank = repo/out)", "")], th_export),
    ]),
    ("Short form", [
        ("sf_reframe", "Reframe to vertical", "Duplicates the timeline at 9:16 (or 4:5 / 1:1). smart = Resolve Smart Reframe, subject = pan to the busiest area, center = plain crop.",
         [("aspect", "Aspect: 9:16 / 4:5 / 1:1", "9:16"), ("method", "Method: smart / subject / center", "smart")], sf_reframe),
        ("sf_hooks", "Find hooks", "Marks the loudest / busiest moments (with a jump at the start) as HOOK markers; optionally builds a timeline per hook.",
         [("length", "Hook length (sec)", "15"), ("count", "How many", "3"), ("build", "Build timelines (yes/no)", "no"),
          ("keep", "Build keeps: all (effects, titles; In/Out set) / media (clean clips only)", "all")], sf_hooks),
        ("sf_split", "Split into parts", "Cuts a long timeline into parts (Shorts/TikTok limits), ending on a cut when one is close.",
         [("length", "Max part length (sec)", "60"), ("snap", "End on a cut (yes/no)", "yes"),
          ("tol", "Look back for a cut (sec)", "3"), ("build", "Build timelines (yes/no)", "yes"),
          ("keep", "Build keeps: all (effects, titles; In/Out set) / media (clean clips only)", "all")], sf_split),
        ("sf_safe", "Safe-zone guide", "Adds a red/yellow overlay showing where the app UI covers the video, on its own top track.",
         [("platform", "Platform: tiktok / reels / shorts", "tiktok"), ("action", "Action", "add")], sf_safe),
        ("sf_captions", "Auto captions", "Resolve Studio speech-to-text onto a subtitle track, short lines for vertical video.",
         [("language", "Language (auto / english / spanish ...)", "auto"), ("chars", "Characters per line", "20"),
          ("lines", "Lines (1 / 2)", "1"), ("gap", "Gap between captions (frames)", "0")], sf_captions),
        ("sf_loop", "Seamless loop", "Builds a Reel that loops cleanly: a whole number of bars from DROP (snapped to the beat) so the song restarts on the downbeat, and the last beat flickers into the footage from just before the first frame so the restart is invisible. New timeline, In/Out set.",
         [("start", "Start: drop / playhead / in", "drop"), ("bars", "Bars (4 beats each)", "8"),
          ("bpm", "BPM (auto = detect from the song)", "auto"), ("seam", "Seam: flicker / cut / none", "flicker"),
          ("seam_beats", "Seam length (beats)", "1"), ("every", "Flicker flash (frames)", "2"),
          ("track", "Main footage track", "1")], sf_loop),
        ("sf_flicker", "Flicker cut", "Alternates two angles every few frames (a strobe / 2-camera flicker), locked to the song's beat: a stutter on each hit, or switching on every 1/8 or 1/16 note. fake = the same clip punched in, tilted and slipped as angle B; track N = a synced 2nd camera already on track N. Builds on a duplicate.",
         [("start", "Start: playhead / in-out / drop", "playhead"),
          ("length", "Length if not in-out: sec / N beats / N bars", "2 beats"),
          ("sync", "Beat sync: beats (stutter on each hit) / grid (switch on every note) / off", "beats"),
          ("bpm", "BPM (auto = detect from the song)", "auto"), ("note", "Hit on: 1/2 / 1/4 / 1/8 / 1/16 notes", "1/4"),
          ("pieces", "Beats: flashes per hit", "2"),
          ("every", "Flash length (frames)", "2"), ("angle", "Angle B: fake / track N", "fake"),
          ("track", "Main footage track", "1"), ("style", "Style: cut / ghost", "cut"),
          ("punch", "Fake: punch-in (x)", "1.08"), ("rotate", "Fake: rotate (deg)", "1.5"),
          ("nudge", "Fake: nudge (px)", "20"), ("slip", "Fake: slip (frames)", "2"),
          ("opacity", "Ghost opacity (%)", "45"), ("dup", "Work on a duplicate (yes/no)", "yes")], sf_flicker),
        ("sf_bounce", "Bounce stutter", "Boomerang stutter: cuts the clip into short pieces (~0.2s) and plays each one forward, then the same piece reversed, over and over, so it reads like two cameras. Forward pieces get a halation / bloom glow, reversed ones go darker like a photo flash frame (Fusion comps you can tweak). A note value (1/8) locks the pieces to the beat. Builds on a duplicate.",
         [("start", "Start: playhead / in-out / drop", "playhead"),
          ("length", "Length if not in-out: sec / N beats / N bars", "1.6"),
          ("piece", "Piece: seconds (0.2) or note 1/4 / 1/8 / 1/16", "0.2"),
          ("bpm", "BPM for notes / beats (auto = detect)", "auto"),
          ("travel", "Travel: hold (same moment) / advance (creeps forward)", "hold"),
          ("glow", "Glow: halation / bloom / none", "halation"), ("strength", "Glow strength (x)", "1.0"),
          ("dark", "Dark frame gain (0.3-1, 1 = off)", "0.6"), ("swap", "Swap looks (glow on reversed) yes/no", "no"),
          ("punch", "Reversed: punch-in (x, 1 = none)", "1.0"),
          ("drop", "Frame drop: hold each frame N (1 = off)", "1"),
          ("smear", "Shutter smear: frames blended (match = drop, 1 = crisp)", "match"),
          ("track", "Main footage track", "1"), ("dup", "Work on a duplicate (yes/no)", "yes")], sf_bounce),
        ("sf_wiggle", "Wiggle 3D", "Wiggle stereoscopy: flips between 2-4 views of the same moment a few frames apart (a moving camera gives the parallax), frozen and aligned so the subject at the pivot stays locked while the background swings around it. Auto picks the frame gap from the measured parallax. A note value (1/16) locks the wiggle to the beat. Builds on a duplicate.",
         [("start", "Start: playhead / in-out / drop", "playhead"),
          ("length", "Length if not in-out: sec / N beats / N bars", "1.5"),
          ("hold", "Each view: seconds (0.12) or note 1/8 / 1/16", "0.12"),
          ("bpm", "BPM for notes / beats (auto = detect)", "auto"),
          ("views", "Views: 2 (A B) / 3 (A B C B) / 4", "2"),
          ("gap", "Frames between views (auto = from parallax)", "auto"),
          ("pivot", "Pivot: center or x,y (0-1, from top left)", "center"),
          ("motion", "Motion: freeze (classic) / live (keeps playing) / reverse (rewinds)", "freeze"),
          ("punch", "Punch-in to hide edges (auto or x)", "auto"),
          ("looks", "Looks: none / glow-dark (halation on A, dark on the rest)", "none"),
          ("track", "Main footage track", "1"), ("dup", "Work on a duplicate (yes/no)", "yes")], sf_wiggle),
        ("sf_shutter", "Frame drop / shutter drag", "Low-shutter-speed look: holds every frame for N frames (choppy, step-printed motion) and smears the frames before each one into it like a long exposure. Fusion comp on a copy of the range, on its own track. smear 1 = crisp frame drop only.",
         [("start", "Start: playhead / in-out / drop", "playhead"),
          ("length", "Length if not in-out: sec / N beats / N bars", "1"),
          ("bpm", "BPM for beats (auto = detect)", "auto"),
          ("drop", "Hold each frame N (2-6)", "3"),
          ("smear", "Smear: frames blended (match = drop, 1 = crisp)", "match"),
          ("track", "Main footage track", "1"), ("dup", "Work on a duplicate (yes/no)", "yes")], sf_shutter),
    ]),
    ("Long form", [
        ("yt_chapters", "YouTube chapters", "Writes the chapter list for your YouTube description. Uses your %s markers (or any named markers); with none, finds the sections in the music and marks them so you can rename them." % CHAPTER_COLOR,
         [("source", "Source: auto / markers / detect", "auto"), ("color", "Chapter marker colour", CHAPTER_COLOR),
          ("min", "Shortest chapter (sec, 10+)", "10"), ("max", "Most chapters to detect", "12"),
          ("mark", "Add markers for detected chapters (yes/no)", "yes"), ("out", "Output folder (blank = repo/out)", "")], yt_chapters),
    ]),
    ("Lyric video", [
        ("ly_build", "Build lyric video", "New timeline: song on A1, background clips cut on the beat, lyrics as Text+ titles (plus an SRT for exact timing).",
         [("song", "Song file", ""), ("lyrics", "Lyrics file (.lrc / .srt / .txt)", ""),
          ("background", "Background clips: folder, bin:Name or selected", ""),
          ("style", "Style: line / karaoke / word pop / lower third", "line"), ("titles", "Text as: text+ / markers / subtitles", "text+"),
          ("aspect", "Aspect: 16:9 / 9:16 / 4:5 / 1:1", "16:9"), ("font", "Font", "Arial"), ("size", "Size (blank = auto)", ""),
          ("color", "Colour hex", "FFFFFF"), ("pos", "Position: top / center / bottom", "center"),
          ("every", "Cut every N beats", "4"), ("per", "Plain .txt: beats per line", "4"),
          ("first", "Plain .txt: first line at (sec)", "0"), ("seed", "Seed (blank = random)", "")], ly_build),
    ]),
    ("Sound bed", [
        ("sb_build", "Build SFX bed", "Riser into the drop, impact on it, whooshes into cuts, hits on your markers - mixed to one WAV on a new 'SFX BED' track.",
         [("sfx", "SFX folders (blank = hub folders)", ""), ("cuts", "Whooshes on cuts (yes/no)", "yes"),
          ("drop", "Drop: auto / none / seconds", "auto"), ("markers", "Hits on markers (yes/no)", "yes"),
          ("density", "Density (0.5 sparse - 2 busy)", "1"), ("gain", "Bed level (dB)", "-6"),
          ("lead", "Whoosh lead-in (sec)", "0.25"), ("seed", "Seed (blank = random)", "")], sb_build),
    ]),
    ("Color", [
        ("co_look", "Apply a look", "Puts a LUT (kinetic palette or your .cube) on a node of every clip in the scope.",
         [("look", "Look: palette name or .cube path", "teal_orange"), ("scope", "Scope: all / before drop / after drop / track N", "all"),
          ("node", "Node", "1"), ("dup", "Work on a copy of the timeline (yes/no)", "yes")], co_look),
        ("co_match", "Match shots", "Balances every clip to a reference (the clip under the playhead) with a CDL slope - a quick white balance + exposure match.",
         [("ref", "Reference: current / first", "current"), ("scope", "Scope: all / before drop / after drop / track N", "all"),
          ("node", "Node", "1"), ("dup", "Work on a copy of the timeline (yes/no)", "yes")], co_match),
        ("co_drx", "Apply DRX grade", "Applies an exported still/grade (.drx) to every clip in the scope.",
         [("drx", ".drx file", ""), ("mode", "Keyframes: no keyframes / source / timecode", "no keyframes"),
          ("scope", "Scope", "all"), ("dup", "Work on a copy of the timeline (yes/no)", "yes")], co_drx),
        ("co_copy", "Copy grade to all", "Copies the grade of the clip under the playhead to every clip in the scope.",
         [("scope", "Scope", "all")], co_copy),
        ("co_reset", "Reset grades", "Removes all grades from the clips in the scope.",
         [("scope", "Scope", "all"), ("confirm", "Really reset (yes/no)", "no")], co_reset),
    ]),
    ("Workflow", [
        ("wf_bins", "Set up bins", "Creates a standard media pool bin structure (A/B makes a nested bin).",
         [("bins", "Bins (';' separated)", BINS)], wf_bins),
        ("wf_formats", "Format timelines", "Duplicates the current timeline in other aspect ratios (filled + centre-cropped).",
         [("formats", "Formats (; separated)", "9:16;4:5;1:1"), ("fit", "Fit: scaleToCrop / scaleToFit", "scaleToCrop")], wf_formats),
        ("wf_presets", "Save render presets", "Saves 'KS ...' H.264/H.265 MP4 presets: YouTube 1080p/4K, Vertical 1080x1920, Instagram 4:5, Square.",
         [], wf_presets),
        ("wf_queue", "Queue renders", "Adds render jobs for the current timeline (or every timeline matching the pattern) with a KS preset.",
         [("preset", "Preset", "KS Vertical 1080x1920"), ("timelines", "Timelines pattern (blank = current, e.g. *9x16*)", ""),
          ("out", "Output folder (blank = repo/out)", ""), ("start", "Start rendering (yes/no)", "no")], wf_queue),
        ("wf_backup", "Back up project", "Saves, then exports the project as a dated .drp.",
         [("out", "Folder (blank = ~/Movies/Kinetic Backups)", ""), ("stills", "Include stills + LUTs (yes/no)", "yes")], wf_backup),
        ("wf_cleanup", "Clean up timelines", "Deletes timelines whose names match the pattern. Run once to preview, then type yes to delete.",
         [("pattern", "Name pattern (; separated, * wildcard)", "zz*;t_*"), ("bins", "Also delete empty bins (yes/no)", "no"),
          ("confirm", "Really delete (yes/no)", "no")], wf_cleanup),
    ]),
    ("Publish", [
        ("pb_all", "Export for every platform", "One render per file each platform needs (TikTok, Reels and Shorts share one 9:16 file). Reuses your '<name> 9x16' style timelines, otherwise makes a reframed copy. Turns off the safe-zone guide and warns when a platform's length limit is passed.",
         [("platforms", "Platforms (; separated): %s" % " ".join(PLATFORMS), "youtube;tiktok;reels;shorts;ig_post"),
          ("reframe", "New copies: subject / smart / center / fit (letterbox)", "subject"),
          ("start", "Start rendering now (yes/no)", "yes"), ("out", "Output folder (blank = repo/out)", "")], pb_all),
    ]),
    ("Preflight", [
        ("pf_check", "Check timeline", "Offline media, missing fonts in titles, gaps, flash frames, disabled clips/tracks, fps/size mismatches, safe-zone track left on.",
         [("markers", "Red markers at problems (yes/no)", "yes"), ("fonts", "Check fonts (yes/no)", "yes"),
          ("minframes", "Flash frame = shorter than (frames)", "2"), ("black", "Scan for black frames - slow (yes/no)", "no"),
          ("out", "Report folder (blank = repo/out)", "")], pf_check),
    ]),
]
ACTIONS = {a[0]: a for _, acts in TABS for a in acts}


def _remember(akey, field, value):
    data = kt._load()
    s = data.setdefault("social", {})
    s.setdefault(akey, {})[field] = value
    with open(kt.CFG, "w", encoding="utf-8") as f:
        json.dump(data, f)


def run_action(akey, vals):
    """Run one suite action outside the UI (also used by tests / external scripting)."""
    return ACTIONS[akey][4](vals)


try:
    import kinetic_lut as _kl
    _LOOKS = tuple(sorted(_kl.PALETTES))
except Exception:
    _LOOKS = ("teal_orange",)
_FONTS = ("Arial", "Helvetica Neue", "Futura", "Avenir Next", "Impact", "Gill Sans", "Montserrat")
_HEX = ("FFFFFF", "000000", "FFD400", "FF2D55", "C084FC", "22D3EE")
_SCOPES = ("all", "before drop", "after drop", "track 1", "track 2", "track 3")
_PIECES = ("0.1", "0.15", "0.2", "0.3", "1/4", "1/8", "1/16")
_NOTES = ["1/2", "1/4", "1/8", "1/16"]
_HOOK_KEEP = ("all (effects, titles; In/Out set)", "media (clean clips only)")

# Dropdowns for the suite's fields (see kinetic_tools.TOOL_CHOICES for the rules: list = fixed, tuple = editable).
CHOICES = {
    "th_find": {"count": ("4", "8", "12", "16"), "step": ("0.5", "1", "2"), "gap": ("2", "3", "5", "10")},
    "th_build": {"font": _FONTS, "size": ("0.08", "0.12", "0.16", "0.2", "0.25"), "color": _HEX},
    "sf_hooks": {"length": ("7", "15", "30", "60"), "count": ("1", "3", "5", "8")},
    "sf_split": {"length": ("15", "30", "60", "90", "180"), "tol": ("1", "3", "5")},
    "sf_safe": {"action": ["add", "remove"]},
    "sf_captions": {"language": ("auto", "english", "spanish", "french", "german", "portuguese", "italian",
                                 "japanese", "korean", "chinese"),
                    "chars": ("12", "16", "20", "28", "36"), "lines": ["1", "2"], "gap": ("0", "1", "2", "4")},
    "sf_loop": {"bars": ("1", "2", "4", "8", "16"), "seam_beats": ("0.5", "1", "2"), "every": ("1", "2", "3")},
    "sf_flicker": {"note": _NOTES, "pieces": ("1", "2", "3", "4"), "every": ("1", "2", "3"),
                   "angle": ("fake", "track 2", "track 3"), "punch": ("1.05", "1.08", "1.12", "1.2"),
                   "rotate": ("0", "1", "1.5", "3"), "nudge": ("0", "10", "20", "40"), "slip": ("0", "1", "2", "3"),
                   "opacity": ("30", "45", "60")},
    "sf_bounce": {"piece": _PIECES, "strength": ("0.5", "1.0", "1.5", "2.0"), "dark": ("0.4", "0.6", "0.8", "1"),
                  "punch": ("1.0", "1.05", "1.1"), "drop": ("1", "2", "3", "4"), "smear": ("match", "1", "2", "3")},
    "sf_wiggle": {"hold": ("0.08", "0.1", "0.12", "0.16", "0.2", "1/8", "1/16"),
                  "views": ["2 (A B)", "3 (A B C B)", "4 (A B C D C B)"],
                  "gap": ("auto", "1", "2", "3", "4", "6", "8"),
                  "pivot": ("center", "0.33,0.5 (left third)", "0.67,0.5 (right third)", "0.5,0.33 (upper third)",
                            "0.5,0.67 (lower third)"),
                  "punch": ("auto", "1.05", "1.1", "1.2")},
    "sf_shutter": {"drop": ("2", "3", "4", "5", "6"), "smear": ("match", "1", "2", "3", "4")},
    "yt_chapters": {"color": kt.MARKER_COLORS, "min": ("10", "20", "30", "60"), "max": ("6", "12", "20")},
    "ly_build": {"font": _FONTS, "size": ("(auto)", "0.06", "0.08", "0.12"), "color": _HEX,
                 "every": ("1", "2", "4", "8"), "per": ("2", "4", "8"), "first": ("0",), "seed": ("(random)",)},
    "sb_build": {"drop": ("auto", "none"), "density": ("0.5", "1", "1.5", "2"), "gain": ("-12", "-6", "-3", "0"),
                 "lead": ("0.15", "0.25", "0.4"), "seed": ("(random)",)},
    "co_look": {"look": _LOOKS, "scope": _SCOPES, "node": ("1", "2", "3")},
    "co_match": {"scope": _SCOPES, "node": ("1", "2", "3")},
    "co_drx": {"scope": _SCOPES},
    "co_copy": {"scope": _SCOPES},
    "co_reset": {"scope": _SCOPES},
    "wf_formats": {"formats": ("9:16;4:5;1:1", "9:16", "9:16;1:1", "4:5")},
    "wf_queue": {"preset": list(PRESETS)},
    "pf_check": {"minframes": ("1", "2", "3")},
}


def _rows(ui, akey, fields, saved, combos, cols=2):
    return kt._field_rows(ui, fields, saved, cols, "f_%s_" % akey, CHOICES.get(akey), combos)


def run_suite():
    ui = kt._env["fusion"].UIManager
    disp = kt.guard_dispatch(kt._env["bmd"].UIDispatcher(ui))
    saved = kt._load().get("social", {})
    if not (saved.get("th_build") or {}).get("stills"):
        saved.setdefault("th_build", {})["stills"] = os.path.join(OUT, "thumbnails")
    if not (saved.get("sb_build") or {}).get("sfx"):
        saved.setdefault("sb_build", {})["sfx"] = _hub_sfx()
    pages, combos = [], {}
    for ti, (tab, acts) in enumerate(TABS):
        sub = [ui.VGroup({"Spacing": 4}, _rows(ui, a[0], a[3], saved.get(a[0], {}), combos) +
                         [ui.Label({"Text": "", "Weight": 1})]) for a in acts]
        pages.append(ui.VGroup({"Spacing": 4}, [
            ui.HGroup({"Weight": 0}, [ui.Label({"Text": "Action", "Weight": 0}), ui.ComboBox({"ID": "act_%d" % ti})]),
            ui.Label({"ID": "about_%d" % ti, "Text": "", "WordWrap": True, "Weight": 0}),
            ui.Stack({"ID": "st_%d" % ti, "Weight": 1}, sub)]))
    win = disp.AddWindow({"ID": "kt_social", "WindowTitle": "KINETIC - Social Suite", "StyleSheet": kt.CSS,
                          "Geometry": [140, 60, 820, 600]}, [
        ui.VGroup({"Spacing": 6}, [
            ui.Label({"ObjectName": "title", "Text": "SOCIAL SUITE", "Weight": 0}),
            ui.TabBar({"ID": "tabs", "Weight": 0}),
            ui.Stack({"ID": "pages", "Weight": 1}, pages),
            ui.Button({"ID": "go", "Text": "RUN", "Weight": 0}),
            ui.Label({"ID": "status", "Text": "Pick a tab and an action.", "WordWrap": True, "Weight": 0,
                      "MinimumSize": [200, 54]})])])
    items = win.GetItems()
    kt._fill_combos(items, combos)
    for ti, (tab, acts) in enumerate(TABS):
        items["tabs"].AddTab(tab)
        items["act_%d" % ti].AddItems([a[1] for a in acts])
        items["act_%d" % ti].CurrentIndex = min(len(acts) - 1, int(saved.get("_act_%d" % ti, 0)))

    def show(ti):
        idx = items["act_%d" % ti].CurrentIndex
        items["st_%d" % ti].CurrentIndex = idx
        items["about_%d" % ti].Text = TABS[ti][1][idx][2]

    def on_tab(ev):
        items["pages"].CurrentIndex = ev["Index"]
        show(ev["Index"])

    def go(ev):
        ti = items["tabs"].CurrentIndex  # Stack.CurrentIndex reads back garbage on macOS (Resolve 21)
        ai = items["act_%d" % ti].CurrentIndex
        akey, label, _, fields, fn = TABS[ti][1][ai]
        vals = {k: kt._field_value(items, "f_%s_%s" % (akey, k), combos) for k, _, _ in fields}
        data = kt._load()
        s = data.setdefault("social", {})
        s[akey] = vals
        s["_tab"], s["_act_%d" % ti] = ti, ai
        with open(kt.CFG, "w", encoding="utf-8") as f:
            json.dump(data, f)
        items["status"].Text = "Working on '%s'... (Workspace > Console shows progress)" % label
        try:
            items["status"].Text = fn(vals)
        except Exception as e:  # shown to the user instead of a silent failure
            items["status"].Text = "Error: %s" % e
        print(items["status"].Text)
        if akey == "th_find":  # the stills folder for the next step
            items["f_th_build_stills"].Text = kt._load().get("social", {}).get("th_build", {}).get("stills", "")

    win.On.tabs.CurrentChanged = on_tab
    for ti in range(len(TABS)):
        win.On["act_%d" % ti].CurrentIndexChanged = (lambda t: (lambda ev: show(t)))(ti)
    win.On.go.Clicked = go
    win.On.kt_social.Close = lambda ev: disp.ExitLoop()
    start = min(len(TABS) - 1, int(saved.get("_tab", 0)))
    items["tabs"].CurrentIndex = start
    items["pages"].CurrentIndex = start
    for ti in range(len(TABS)):
        show(ti)
    win.Show()
    disp.RunLoop()
    win.Hide()

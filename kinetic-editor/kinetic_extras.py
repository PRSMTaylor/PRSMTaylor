"""Extras: drum-pattern bursts, SFX library layering, overlay packs, footage folders, preview strip."""
import os
import re
import shutil
import subprocess

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".mxf")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
AUDIO_EXT = (".wav", ".mp3", ".aif", ".aiff", ".flac", ".ogg", ".m4a")

# ---------------------------------------------------------------- drum patterns
# 16 steps per bar (16th notes). K kick, S snare, h hat, '.' rest. Each hit starts a new cut.
DRUMS = {
    "break": "K.hKS.h.hKK.S.hh",
    "trap": "K..hS.hhK.h.S.hh",
    "four": "KhhhShhhKhhhShhh",
    "dnb": "K..hS..hh.K.S.h.",
    "stutter": "KKhKSShKKhKKSShS",
    "roll": "K.h.S.h.KhKhShSh",
}
VOICE_FX = {"K": ["invert", "flash"], "S": ["hue", "rgb_split", "scurve"], "h": ["bw", "dirblur", "scurve"]}


def drum_segments(pattern, total, step, rng, lo=1, start_step=None):
    """Split `total` frames into cuts that land on the hits of a 16-step drum pattern.
    Returns [(frames, voice)]. `step` is frames per 16th note."""
    if start_step is None:
        start_step = rng.choice([0, 0, 4, 8])
    hits = [(0, pattern[start_step % 16] if pattern[start_step % 16] != "." else "K")]
    for k in range(1, 64):
        pos = int(round(k * step))
        if pos >= total:
            break
        v = pattern[(start_step + k) % 16]
        if v != "." and pos - hits[-1][0] >= lo:
            hits.append((pos, v))
    out = []
    for i, (pos, v) in enumerate(hits):
        nxt = hits[i + 1][0] if i + 1 < len(hits) else total
        if nxt - pos > 0:
            out.append((nxt - pos, v))
    return out


# ---------------------------------------------------------------- media probing

_dur_cache = {}


def media_duration(path):
    """Seconds via ffprobe (cached); 0.0 if unknown."""
    if path in _dur_cache:
        return _dur_cache[path]
    d = 0.0
    if shutil.which("ffprobe") and os.path.isfile(path):
        try:
            d = float(subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                 "default=nw=1:nk=1", path], text=True,
                creationflags=0x08000000 if os.name == "nt" else 0).strip() or 0)
        except Exception:
            d = 0.0
    _dur_cache[path] = d
    return d


def scan_media(folder, exts):
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != "__MACOSX" and not d.startswith(".")]
        out += [os.path.join(root, f) for f in sorted(files)
                if f.lower().endswith(exts) and not f.startswith("._")]
    return out


def expand_footage(spec):
    """'a.mp4;b.mp4' / a folder / single file -> list of file paths."""
    paths = []
    for part in [p.strip().strip('"') for p in re.split(r";", spec or "") if p.strip()]:
        if os.path.isdir(part):
            paths += scan_media(part, VIDEO_EXT)
        else:
            paths.append(part)
    return paths


# ---------------------------------------------------------------- SFX library

ALIASES = {
    "impact": ["impact", "boom", "hit", "slam", "thud", "punch", "sub"],
    "hit": ["hit", "impact", "punch", "slam"],
    "riser": ["riser", "rise", "build", "sweep_up", "uplifter"],
    "glitch": ["glitch", "stutter", "digital", "static", "data"],
    "whoosh": ["whoosh", "swoosh", "swish", "sweep", "air", "pass"],
    "foley": ["foley", "cloth", "texture", "rattle", "tail"],
    "gear": ["gear", "shift", "engine", "ratchet", "mechanic", "clunk", "turbo"],
}
# layers per marker kind: (category, frame offset in beats-of-a-frame units: seconds, gain dB)
LAYERS = {
    "impact": [("impact", 0.0, 0), ("whoosh", -0.25, -6), ("glitch", 0.04, -9), ("foley", 0.1, -12)],
    "hit": [("hit", 0.0, 0), ("glitch", 0.0, -8), ("whoosh", -0.2, -9)],
    "riser": [("riser", 0.0, -3), ("foley", 0.0, -12)],
    "glitch": [("glitch", 0.0, -2), ("foley", 0.05, -10)],
    "whoosh": [("whoosh", 0.0, -2)],
    "gear": [("gear", 0.0, -3), ("whoosh", 0.0, -8)],
}


def split_dirs(spec):
    """'a;b' -> existing folders only."""
    return [p.strip().strip('"') for p in (spec or "").split(";") if os.path.isdir(p.strip().strip('"'))]


def split_audio_files(spec):
    """'a;b' -> single audio files named directly (the rest of the spec are folders)."""
    parts = [p.strip().strip('"') for p in (spec or "").split(";")]
    return [p for p in parts if os.path.isfile(p) and p.lower().endswith(AUDIO_EXT)]


class SfxLibrary:
    def __init__(self, folder):
        self.by_cat = {c: [] for c in ALIASES}
        self.generic = []  # files whose names match no category are used for any hit
        files = []
        for root in split_dirs(folder):  # several folders may be given, separated by ';'
            files += [(f, root) for f in scan_media(root, AUDIO_EXT)]
        files += [(f, os.path.dirname(f)) for f in split_audio_files(folder)]
        for f, root in files:
            rel = os.path.relpath(f, root).lower()
            for cat, words in ALIASES.items():
                if any(w in rel for w in words):
                    self.by_cat[cat].append(f)
                    break
            else:
                self.generic.append(f)

    def __bool__(self):
        return any(self.by_cat.values()) or bool(self.generic)

    def pick(self, cat, rng):
        pool = self.by_cat.get(cat) or []
        if not pool and cat == "gear":
            pool = self.by_cat.get("whoosh") or []
        if not pool and cat == "hit":
            pool = self.by_cat.get("impact") or []
        if not pool and cat in ("impact", "hit", "glitch", "whoosh", "riser", "gear"):
            pool = self.generic
        return rng.choice(pool) if pool else None


def rhythm_markers(clips, markers, fps, rng, dens=None):
    """Extra SFX markers driven by the cut pattern: impacts on cuts, gear shifts through runs
    of fast cuts, and risers ahead of cut-density build-ups. Returns new Marker objects.
    `dens` = {"all","impact","gear","riser"} multipliers (1 = default, 0 = off, 2 = double)."""
    from kinetic_timeline import Marker
    dens = dens or {}
    base = max(0.0, float(dens.get("all", 1.0)))
    d_imp, d_gear, d_riser = (base * max(0.0, float(dens.get(k, 1.0))) for k in ("impact", "gear", "riser"))
    taken = [m.frame for m in markers]
    new = []

    def free(f, w=2):
        return all(abs(f - t) > w for t in taken)

    def add(f, name, dur=0):
        f = max(0, int(f))
        if free(f):
            taken.append(f)
            new.append(Marker(f, "sfx", name, dur, "rhythm"))

    fast = int(round(0.25 * fps))  # cuts at or under ~1/4s count as "fast"
    n = len(clips)
    i = 0
    while i < n and d_gear > 0:  # gear shifts: start of every run of 4+ fast cuts, then every few cuts
        if clips[i].rec_dur <= fast:
            j = i
            while j < n and clips[j].rec_dur <= fast:
                j += 1
            if j - i >= 4:
                add(clips[i].rec_in, "gear", clips[j - 1].rec_out - clips[i].rec_in)
                k = i + 4
                while k < j:
                    add(clips[k].rec_in, "gear", fast)
                    k += max(1, int(round(rng.choice([3, 4, 5]) / d_gear)))
            i = j
        else:
            i += 1
    for k, c in enumerate(clips):  # impact on cuts; every long cut, a sparser share of fast ones
        if k == 0:
            continue
        p = 1.0 if c.rec_dur > fast * 2 else (0.5 if c.rec_dur > fast else 0.25)
        if rng.random() < min(1.0, p * d_imp):
            add(c.rec_in, "impact" if c.rec_dur > fast else "hit", min(c.rec_dur, int(fps)))
    w, rl = 6, int(round(1.2 * fps))
    last_riser = -10 ** 9
    ratio, gap = min(0.95, 0.6 * d_riser), 3 * fps / max(d_riser, 0.01)
    for k in range(w, n - w if d_riser > 0 else 0):  # energy build: cuts much shorter than the ones before
        before = sum(c.rec_dur for c in clips[k - w:k]) / w
        after = sum(c.rec_dur for c in clips[k:k + w]) / w
        start = clips[k].rec_in
        if after < before * ratio and start - last_riser > gap and start >= rl:
            add(start - rl, "riser", rl)
            last_riser = start
    return new


def paddy_markers(clips, markers, fps, rng, add_fn=None, dens=1.0):
    """Paddy-Cartwright-style sound design, built from the cut structure:
    - a riser that lands exactly on the burst -> sustained-hold transition, then a hard impact on it
    - whoosh swells leading into speed ramps, crash zooms and whips
    - a texture/foley bed under long holds so the sustained shot never goes dead
    - low ticks on every cut inside a fast burst so the cuts read as a drum pattern."""
    from kinetic_timeline import Marker
    taken = [m.frame for m in markers]
    new = []

    def add(f, name, dur=0):
        f = max(0, int(f))
        if all(abs(f - t) > 1 for t in taken):
            taken.append(f)
            new.append(Marker(f, "sfx", name, dur, "paddy"))

    fast, rl = int(round(0.25 * fps)), int(round(0.8 * fps))
    for k, c in enumerate(clips):
        prev_fast = k > 0 and clips[k - 1].rec_dur <= fast
        if c.rec_dur > fast * 2 and prev_fast and rng.random() < min(1.0, dens):
            add(c.rec_in - rl, "riser", rl)  # builds through the burst, peaks at the hold
            add(c.rec_in, "impact", min(c.rec_dur, int(fps)))
            if c.rec_dur >= int(1.5 * fps):
                add(c.rec_in + c.rec_dur // 2, "foley", c.rec_dur // 2)
        if c.speed_keys and c.rec_dur >= int(0.5 * fps) and rng.random() < min(1.0, 0.8 * dens):
            add(c.rec_in - int(0.15 * fps), "whoosh", int(0.4 * fps))
        for e in c.effects:
            if e.kind in ("crash_zoom", "whip") and rng.random() < min(1.0, dens):
                add(c.rec_in + e.offset - int(0.1 * fps), "whoosh", e.dur)
        if c.rec_dur <= fast and prev_fast and rng.random() < min(1.0, 0.6 * dens):
            add(c.rec_in, "hit", c.rec_dur)
    return new


def place_sfx(markers, lib, fps, rng, max_layers=3):
    """Turn SFX markers into layered audio clips: [{file, frame, dur, lane, category, gain_db}].
    One lane per category so layers stack like a sound designer's session."""
    lanes = {c: i + 1 for i, c in enumerate(ALIASES)}
    out = []
    for m in markers:
        for cat, off_s, gain_db in LAYERS.get(m.name, [(m.name, 0.0, 0)])[:max(1, max_layers)]:
            f = lib.pick(cat, rng)
            if not f:
                continue
            frame = max(0, m.frame + int(round(off_s * fps)))
            dur = int(round(min(media_duration(f) or 1.0, 4.0) * fps))
            out.append({"file": f, "frame": frame, "dur": max(1, dur), "lane": lanes.get(cat, 6),
                        "category": cat, "gain_db": gain_db})
    return out


# ---------------------------------------------------------------- overlays

def place_overlays(clips, folder, fps, rng, density=0.5):
    """Drop overlay files (grain, scratches, light leaks, glitches) on bursts and some holds."""
    files = scan_media(folder, VIDEO_EXT + IMAGE_EXT) if folder and os.path.isdir(folder) else []
    out = []
    if not files:
        return out
    for c in clips:
        if c.tag == "stutter" and c.rec_dur >= 2 and rng.random() < density * 0.4:
            f = rng.choice(files)
            out.append({"file": f, "frame": c.rec_in, "dur": c.rec_dur, "opacity": round(rng.uniform(0.5, 0.9), 2)})
        elif c.tag != "stutter" and c.rec_dur >= 16 and rng.random() < density:
            f = rng.choice(files)
            dur = min(c.rec_dur, int(round((media_duration(f) or 2.0) * fps)) if f.lower().endswith(VIDEO_EXT) else c.rec_dur)
            out.append({"file": f, "frame": c.rec_in, "dur": max(1, dur), "opacity": round(rng.uniform(0.25, 0.6), 2)})
    return out


# ---------------------------------------------------------------- preview

def _ffmpeg(cmd):
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        subprocess.check_call(cmd, creationflags=flags, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        pass
    if "-/filter_complex" in cmd:  # older ffmpeg spells it differently
        cmd = list(cmd)
        cmd[cmd.index("-/filter_complex")] = "-filter_complex_script"
        try:
            subprocess.check_call(cmd, creationflags=flags, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    return False


def _mix(items, path, total, fps):
    """items: [(file, start_s, dur_s, gain_db)] -> stereo wav `path` of length `total` seconds."""
    parts, ins = [], []
    for i, (f, start, dur, gain) in enumerate(items):
        ins += ["-i", f]
        ms = int(round(start * 1000))
        parts.append("[%d:a]atrim=0:%.3f,asetpts=PTS-STARTPTS,aformat=sample_rates=44100:channel_layouts=stereo,"
                     "volume=%gdB,adelay=%d|%d[a%d]" % (i, max(0.05, dur), gain, ms, ms, i))
    parts.append("%samix=inputs=%d:normalize=0:duration=longest,alimiter=limit=0.95,apad=whole_dur=%.3f[out]"
                 % ("".join("[a%d]" % i for i in range(len(items))), len(items), total))
    script = path + ".filter.txt"
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(";\n".join(parts))
    ok = _ffmpeg(["ffmpeg", "-y", "-v", "error"] + ins + ["-/filter_complex", script, "-map", "[out]",
                                                           "-t", "%.3f" % total, "-ar", "44100", path])
    try:
        os.remove(script)
    except OSError:
        pass
    return ok


def render_sfx_bed(tl, path, batch=24):
    """Mix every placed SFX into one stereo wav (silence elsewhere) so Resolve only needs one clip.
    Mixed in small batches (Windows command lines are length-limited) and unreadable files are skipped."""
    if not tl.sfx_clips or not shutil.which("ffmpeg"):
        return ""
    fps = float(tl.fps)
    total = tl.total_frames / fps
    items = [(s["file"], s["frame"] / fps, s["dur"] / fps, s.get("gain_db", 0)) for s in tl.sfx_clips]
    partials = []
    for n in range(0, len(items), batch):
        chunk, part = items[n:n + batch], "%s.part%d.wav" % (path, n // batch)
        if _mix(chunk, part, total, fps):
            partials.append(part)
            continue
        for k, it in enumerate(chunk):  # a bad file broke the batch: keep the good ones
            one = "%s.part%d_%d.wav" % (path, n // batch, k)
            if _mix([it], one, total, fps):
                partials.append(one)
    if not partials:
        print("could not mix SFX bed: no readable SFX files")
        return ""
    ok = True
    if len(partials) == 1:
        shutil.copyfile(partials[0], path)
    else:
        ok = _mix([(p, 0.0, total, 0) for p in partials], path, total, fps)
    for p in partials + [path + ".filter.txt"]:
        try:
            os.remove(p)
        except OSError:
            pass
    if not ok:
        print("could not mix SFX bed: final mix failed")
        return ""
    return path

def preview_strip(tl, width=48):
    """Two-line text view of the rhythm: top = cuts (# burst, - hold, ~ ramp), bottom = SFX."""
    total = max(1, tl.total_frames)
    top, bot = [" "] * width, [" "] * width
    for c in tl.clips:
        a = int(c.rec_in * width / total)
        b = max(a + 1, int(c.rec_out * width / total))
        ch = "#" if c.tag == "stutter" else ("~" if c.speed_keys else "-")
        for i in range(a, min(b, width)):
            if top[i] != "#":
                top[i] = ch
    for m in tl.markers:
        i = min(width - 1, int(m.frame * width / total))
        bot[i] = {"riser": "^", "impact": "!", "hit": "!", "glitch": "x", "whoosh": ")"}.get(m.name, "*")
    secs = total / tl.fps
    return "%s\n%s\n0s%s%.0fs" % ("".join(top), "".join(bot), " " * (width - 2 - len("%.0f" % secs) - 1), secs)

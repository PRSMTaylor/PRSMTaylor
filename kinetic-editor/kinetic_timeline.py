"""Pure-data timeline model, presets and the kinetic/cinematic generator."""
import copy
import json
import math
import os
import random
from dataclasses import dataclass, field, asdict

from kinetic_extras import DRUMS, VOICE_FX, SfxLibrary, drum_segments, paddy_markers, place_overlays, place_sfx, rhythm_markers

# ---------------------------------------------------------------- easing

EASES = {
    "linear": lambda t: t,
    "ease_in": lambda t: t * t,
    "ease_out": lambda t: 1 - (1 - t) * (1 - t),
    "ease_in_out": lambda t: t * t * (3 - 2 * t),
    "expo": lambda t: t if t <= 0 else (1 - 2 ** (-10 * t)) if t < 1 else 1.0,
}


def speed_at(keys, ease, u):
    """Speed multiplier at normalised clip position u (0..1). keys=[[u, speed], ...]."""
    keys = sorted(keys)
    if u <= keys[0][0]:
        return keys[0][1]
    for (u0, s0), (u1, s1) in zip(keys, keys[1:]):
        if u <= u1:
            t = (u - u0) / (u1 - u0) if u1 > u0 else 1.0
            return s0 + (s1 - s0) * EASES[ease](t)
    return keys[-1][1]


def source_frames(keys, ease, rec_dur):
    """Source frames consumed by `rec_dur` timeline frames under a speed ramp."""
    total = sum(speed_at(keys, ease, (i + 0.5) / rec_dur) for i in range(rec_dur))
    return max(1, int(round(total)))


# ---------------------------------------------------------------- model

@dataclass
class Source:
    path: str
    duration: float  # seconds
    name: str = ""
    fps: float = 0.0  # 0 = same as timeline
    width: int = 0
    height: int = 0
    tc: float = 0.0  # source start timecode in seconds (Resolve needs it to find the media)


@dataclass
class Effect:
    kind: str  # flash | invert | glow | shake | punch
    offset: int  # frames from clip start
    dur: int
    params: dict = field(default_factory=dict)


@dataclass
class Clip:
    source: int  # index into Timeline.sources
    src_in: int  # frames
    src_dur: int  # frames of source consumed
    rec_in: int  # timeline frame
    rec_dur: int
    tag: str = "cut"  # cut | stutter
    speed_keys: list = None  # [[u, speed], ...] or None for 1x
    ease: str = "linear"
    motion_blur: bool = False
    effects: list = field(default_factory=list)
    palette: str = ""

    @property
    def rec_out(self):
        return self.rec_in + self.rec_dur


@dataclass
class Marker:
    frame: int
    kind: str  # sfx
    name: str  # impact | riser | glitch | whoosh | hit
    dur: int = 0
    note: str = ""


@dataclass
class Timeline:
    fps: float
    width: int
    height: int
    preset: str
    bpm: float
    total_frames: int
    sources: list
    clips: list
    markers: list
    grade: dict
    letterbox: float
    grain: float
    overlays: list
    sfx_clips: list = field(default_factory=list)
    overlay_clips: list = field(default_factory=list)
    def to_dict(self):
        return asdict(self)

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def from_dict(cls, d):
        d = copy.deepcopy(d)
        d["sources"] = [Source(**s) for s in d["sources"]]
        clips = []
        for c in d["clips"]:
            c["effects"] = [Effect(**e) for e in c.get("effects", [])]
            clips.append(Clip(**c))
        d["clips"] = clips
        d["markers"] = [Marker(**m) for m in d["markers"]]
        return cls(**d)

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


# ---------------------------------------------------------------- presets

PRESETS = {
    "kinetic": {
        "cut_every_beats": 1, "bar_beats": 4, "min_cut_frames": 4,
        "stutter_prob": 0.35, "stutter_len": [2, 6], "stutter_repeats": [2, 4],
        "ramp_prob": 0.3, "ramp_min_frames": 12,
        "ramp_keys": [[0, 1.0], [0.4, 0.3], [0.6, 3.0], [1, 1.0]],
        "ramp_ease": "ease_in_out", "motion_blur": True,
        "transition_prob": 0.6,
        "transitions": {"flash": 3, "invert": 1, "glow": 2, "shake": 3, "punch": 2},
        "punch_on_downbeat": True,
        "sfx": True, "sfx_prob": 0.8, "riser_every_bars": 4, "riser_beats": 4,
        "grade": {"lut": "", "contrast": 1.15, "saturation": 1.2, "temperature": 0},
        "letterbox": 0.0, "grain": 0.15, "overlays": ["scratches"],
        "rhythm": "golden", "palette": ["natural", "teal_orange", "warm_orange"],
        "drum": ["break", "four", "roll"],
    },
    # Modelled on reference/kinetic.mp4: 145 BPM, 4:5 vertical, long holds broken by
    # bursts of 1-3 frame cuts, B&W/invert strobes, light-streak glow, crushed blacks, grain.
    "festival": {
        "cut_every_beats": 4, "bar_beats": 4, "min_cut_frames": 8,
        "burst_prob": 0.45, "burst_len": [1, 3], "burst_cuts": [4, 12],
        "stutter_prob": 0.15, "stutter_len": [2, 4], "stutter_repeats": [2, 4],
        "ramp_prob": 0.15, "ramp_min_frames": 16,
        "ramp_keys": [[0, 1.0], [0.4, 0.4], [0.6, 2.5], [1, 1.0]],
        "ramp_ease": "ease_in_out", "motion_blur": True,
        "transition_prob": 0.5,
        "transitions": {"flash": 3, "invert": 3, "glow": 3, "shake": 2, "punch": 1},
        "punch_on_downbeat": True,
        "sfx": True, "sfx_prob": 0.7, "riser_every_bars": 4, "riser_beats": 4,
        "grade": {"lut": "", "contrast": 1.3, "saturation": 0.85, "temperature": -4},
        "letterbox": 0.0, "grain": 0.3, "overlays": ["scratches"],
        "rhythm": "golden", "palette": ["bleach", "neon_purple", "cold_blue"],
        "drum": ["trap", "dnb", "stutter"],
    },
    "cinematic": {
        "cut_every_beats": 4, "bar_beats": 4, "min_cut_frames": 12,
        "stutter_prob": 0.04, "stutter_len": [3, 6], "stutter_repeats": [2, 3],
        "ramp_prob": 0.2, "ramp_min_frames": 24,
        "ramp_keys": [[0, 1.0], [0.5, 0.5], [1, 1.0]],
        "ramp_ease": "ease_in_out", "motion_blur": True,
        "transition_prob": 0.15,
        "transitions": {"glow": 3, "flash": 1},
        "punch_on_downbeat": False,
        "sfx": True, "sfx_prob": 0.4, "riser_every_bars": 4, "riser_beats": 8,
        "grade": {"lut": "cinematic_teal_orange", "contrast": 1.05, "saturation": 0.9,
                  "temperature": -5},
        "letterbox": 0.0, "grain": 0.35, "overlays": [],
    },
    "hybrid": {
        "cut_every_beats": 2, "bar_beats": 4, "min_cut_frames": 6,
        "stutter_prob": 0.2, "stutter_len": [2, 5], "stutter_repeats": [2, 3],
        "ramp_prob": 0.25, "ramp_min_frames": 16,
        "ramp_keys": [[0, 1.0], [0.45, 0.4], [0.6, 2.5], [1, 1.0]],
        "ramp_ease": "ease_in_out", "motion_blur": True,
        "transition_prob": 0.35,
        "transitions": {"flash": 3, "glow": 2, "shake": 2, "punch": 2, "invert": 1},
        "punch_on_downbeat": True,
        "sfx": True, "sfx_prob": 0.6, "riser_every_bars": 4, "riser_beats": 4,
        "grade": {"lut": "cinematic_teal_orange", "contrast": 1.1, "saturation": 1.0,
                  "temperature": -3},
        "letterbox": 0.0, "grain": 0.25, "overlays": ["scratches"],
        "rhythm": "golden", "palette": ["teal_orange", "golden_hour", "faded"],
        "drum": ["random"],
    },
}


PRESET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets")


def list_presets():
    """Built-in names plus any presets/*.json styles."""
    names = list(PRESETS)
    if os.path.isdir(PRESET_DIR):
        names += sorted(os.path.splitext(f)[0] for f in os.listdir(PRESET_DIR) if f.endswith(".json"))
    return names


def save_style(name, base, seed, preset_dir=None):
    """Save the look of a build you liked as presets/<name>.json (same base style, frozen phrases)."""
    name = "".join(ch for ch in name.strip().lower().replace(" ", "_") if ch.isalnum() or ch == "_")
    if not name or name in PRESETS:
        raise ValueError("pick a different style name")
    d = preset_dir or PRESET_DIR
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"base": base, "name": name, "keep_seed": int(seed), "locks": "all"}, f, indent=2)
    return path


def resolve_preset(preset):
    """`preset` may be a name (built-in or presets/<name>.json), a path to a JSON file, or a
    dict. A JSON/dict may set "base": "<preset name>" and override individual keys."""
    if isinstance(preset, str):
        if preset in PRESETS:
            out = copy.deepcopy(PRESETS[preset])
            out["name"] = preset
            return out
        local = os.path.join(PRESET_DIR, preset + ".json")
        if not os.path.isfile(preset) and os.path.isfile(local):
            preset = local
        with open(preset, "r", encoding="utf-8") as f:
            preset = json.load(f)
    base = resolve_preset(preset.get("base", "hybrid"))
    base.update({k: v for k, v in preset.items() if k != "base"})
    base["name"] = preset.get("name", "custom")
    return base


# ---------------------------------------------------------------- generator

def _weighted(rng, weights):
    total = sum(weights.values())
    r = rng.random() * total
    for k, w in weights.items():
        r -= w
        if r <= 0:
            return k
    return k


def make_effect(kind, rng, max_dur):
    if kind == "flash":
        e = Effect("flash", 0, rng.randint(1, 2), {"color": "white", "peak": 1.0})
    elif kind == "invert":
        e = Effect("invert", 0, rng.randint(1, 2))
    elif kind == "glow":
        e = Effect("glow", 0, rng.randint(3, 6), {"intensity": 1.5, "radius": 40})
    elif kind == "shake":
        e = Effect("shake", 0, rng.randint(4, 8), {"amplitude_px": rng.randint(20, 60)})
    else:
        e = Effect("punch", 0, 6, {"scale": 1.12})
    e.dur = max(1, min(e.dur, max_dur))
    return e


SFX_FOR_EFFECT = {"flash": "hit", "invert": "glitch", "glow": "whoosh", "shake": "impact",
                  "punch": "hit", "hue": "glitch", "scurve": "glitch", "bw": "glitch"}

PHI_SPLITS = [0.382, 0.236, 0.382, 0.146]  # golden-ratio powers: burst share of a phrase


def burst_effect(kind, rng, dur):
    params = {"invert": {}, "bw": {}, "flash": {"color": "white", "peak": 1.0},
              "hue": {"shift": rng.choice([-120, -60, 60, 120, 180])},
              "scurve": {"contrast": round(rng.uniform(1.4, 2.0), 2)},
              "rgb_split": {"px": rng.randint(8, 30)},
              "dirblur": {"angle": rng.choice([0, 90, 45, 135]), "px": rng.randint(30, 90)}}[kind]
    return Effect(kind, 0, max(1, dur), params)


def jitter_keys(keys, rng):
    """Calculated randomness: nudge ramp key times and speeds so no two ramps match."""
    out = []
    for i, (u, s) in enumerate(keys):
        if 0 < i < len(keys) - 1:
            u = min(max(u + rng.uniform(-0.06, 0.06), out[-1][0] + 0.02), 0.98)
            s = max(0.1, s * rng.uniform(0.8, 1.2))
        out.append([round(u, 3), round(s, 3)])
    return out


def build_golden(p, rng, sources, fps, beat_frames, beat_len, end, bpm, width, height,
                 seed=0, keep_seed=None, locks=()):
    """Rhythmic phrases: a short burst of 1-3 frame colour-flipped cuts, then one sustained clip.
    Phrase lengths are Fibonacci beat counts; the burst takes a golden-ratio share (0.382 / 0.236
    / 0.146 of the phrase) and the sustain the rest. Every phrase has its own RNG so phrases listed
    in `locks` keep their look (cuts, effects, shots) when only `seed` changes (`keep_seed` is the
    seed they were made with; locks="all" freezes every phrase)."""
    clips, markers = [], []
    order = list(range(len(sources)))
    fx_pool = p.get("burst_fx", ["invert", "hue", "scurve", "bw", "flash"])
    lo, hi = p.get("burst_len", [1, 3])
    min_hold = int(p.get("min_hold", 12))
    lens = sorted(set(p.get("phrase_beats", [8, 13, 8, 5, 13])))
    palettes = p.get("palette") or []
    palettes = [palettes] if isinstance(palettes, str) else list(palettes)
    def as_list(v):
        return [v] if isinstance(v, str) else list(v or [])
    pal_burst, pal_hold = as_list(p.get("palette_burst")), as_list(p.get("palette_hold"))
    drums = p.get("drum") or []
    drums = [drums] if isinstance(drums, str) else list(drums)
    nb = len(beat_frames)
    bi, start, phrase, last_len, last_fx, last_src = 0, 0, 0, None, None, None
    used = {}

    def sfx(frame, name, dur=0):
        if p["sfx"]:
            markers.append(Marker(max(0, frame), "sfx", name, dur))

    def pick_src(prng):
        pool = [s for s in order if s != last_src] or order
        return prng.choice(pool)

    def pick_in(prng, si, n, avoid):
        span = max(0, max(1, int(sources[si].duration * fps)) - n)
        a = prng.randint(0, span)
        retry = random.Random(a * 31 + n)  # isolated so avoidance never shifts the phrase's RNG stream
        for _ in range(8):
            if not any(a < y and a + n > x for x, y in used.get(si, [])):
                break
            a = retry.randint(0, span)
        used.setdefault(si, []).append((a, a + n))
        return a

    while start < end:
        locked = locks == "all" or phrase in (locks or ())
        base = keep_seed if (locked and keep_seed is not None) else seed
        prng = random.Random(base * 7919 + phrase * 104729 + 1)
        L = lens[prng.randrange(len(lens))]
        if L == last_len and len(lens) > 1:
            L = lens[(lens.index(L) + 1) % len(lens)]
        last_len = L
        avoid = not locked
        pal = prng.choice(palettes) if palettes else ""
        pal_b = prng.choice(pal_burst) if pal_burst else pal
        pal_h = prng.choice(pal_hold) if pal_hold else pal
        # per-phrase variation: random subset of fx and burst length so each phrase differs
        fx_phrase = prng.sample(fx_pool, k=max(2, min(len(fx_pool), prng.randint(2, 4))))
        lo_p, hi_p = lo, max(lo, hi + prng.choice([0, 0, 1]))
        bi2 = min(bi + L, nb - 1)
        stop = min(beat_frames[bi2], end) if bi2 > bi else end
        if end - stop < 2 * min_hold:
            stop = end
        span = stop - start
        burst_end = start + int(round(span * prng.choice(p.get("burst_shares", PHI_SPLITS))))
        burst_end = min(burst_end, start + int(p.get("max_burst_frames", 10 ** 6)))
        near = min(beat_frames, key=lambda f: abs(f - burst_end))
        if start + hi < near < stop - min_hold:
            burst_end = near
        burst_end = max(start + lo, min(burst_end, stop - min_hold))
        if span <= min_hold + lo:
            burst_end = start
        cur = start
        if burst_end - start >= 2:
            sfx(start, "glitch", burst_end - start)
        segs = []
        if drums and burst_end - start >= 2:
            name = prng.choice(drums)
            pat_name = prng.choice(list(DRUMS)) if name == "random" else name
            step = max(1.0, beat_len / 4.0)
            lo_d = max(lo, int(step / p.get("_cd", 1.0) * 0.9))  # thin out drum hits when density < 1
            segs = drum_segments(DRUMS[pat_name], burst_end - start, step, prng, lo_d)
        else:
            rem = burst_end - start
            while rem >= lo:
                n = min(prng.randint(lo_p, hi_p), rem)
                if rem - n < lo:
                    n = rem
                segs.append((n, None))
                rem -= n
        for n, voice in segs:
            si = pick_src(prng)
            last_src = si
            c = Clip(si, pick_in(prng, si, n, avoid), n, cur, n, tag="stutter", palette=pal_b)
            cands = [k for k in VOICE_FX.get(voice, []) if k in fx_pool] if voice else []
            cands = cands or fx_phrase
            kind = prng.choice([k for k in cands if k != last_fx] or cands)
            last_fx = kind
            c.effects.append(burst_effect(kind, prng, n))
            clips.append(c)
            cur += n
        hold = stop - cur
        if hold > 0:
            si = pick_src(prng)
            last_src = si
            if hold >= p["ramp_min_frames"] and prng.random() < p["ramp_prob"]:
                keys = jitter_keys(prng.choice(p.get("ramp_shapes", [p["ramp_keys"]])), prng)
                sd = source_frames(keys, p["ramp_ease"], hold)
                c = Clip(si, pick_in(prng, si, sd, avoid), sd, cur, hold, speed_keys=keys,
                         ease=p["ramp_ease"], motion_blur=p["motion_blur"])
            elif p.get("hold_speed"):
                s = round(prng.uniform(*p["hold_speed"]), 2)
                keys = [[0, s], [1, s]]
                sd = source_frames(keys, "linear", hold)
                c = Clip(si, pick_in(prng, si, sd, avoid), sd, cur, hold, speed_keys=keys,
                         ease="linear", motion_blur=p["motion_blur"])
            else:
                c = Clip(si, pick_in(prng, si, hold, avoid), hold, cur, hold)
            c.palette = pal_h
            roll = prng.random()
            dur_fx = max(2, min(8, hold // 3))
            if hold >= 12 and roll < p.get("crash_prob", 0.25):
                way = prng.choice(["in", "out"])
                c.effects.append(Effect("crash_zoom", 0 if way == "out" else hold - dur_fx, dur_fx,
                                        {"peak": round(prng.uniform(1.25, 1.6), 2), "dir": way}))
            elif p["punch_on_downbeat"]:
                c.effects.append(make_effect("punch", prng, hold))
            clips.append(c)
            if cur > 0:
                sfx(cur, "impact")
            rl = int(p["riser_beats"]) * beat_len
            if stop < end and hold > rl:
                sfx(stop - rl, "riser", rl)
        start, bi, phrase = stop, bi2, phrase + 1
    return Timeline(
        fps=fps, width=width, height=height, preset=p.get("name", "custom"),
        bpm=bpm, total_frames=end, sources=list(sources), clips=clips,
        markers=sorted(markers, key=lambda m: m.frame), grade=p["grade"],
        letterbox=p["letterbox"], grain=p["grain"], overlays=list(p["overlays"]))


def parse_locks(text):
    """'1,3,5' -> [1,3,5]; 'all' -> 'all'; '' -> []"""
    if isinstance(text, (list, tuple)):
        return list(text)
    text = (text or "").strip().lower()
    if text == "all":
        return "all"
    return [int(x) for x in text.replace(";", ",").split(",") if x.strip().isdigit()]



def _build(beats, sources, preset, fps, seed, width, height, bpm, max_duration, keep_seed, locks,
           cut_density=None):
    """Cut `sources` (list[Source]) to `beats` (seconds) and return a Timeline."""
    p = dict(resolve_preset(preset))
    d = float(cut_density if cut_density is not None else p.get("cut_density", 1.0))
    d = min(2.0, max(0.1, d))
    p["_cd"] = d
    if d != 1.0:  # thin or thicken the cutting without changing the style's character
        lo, hi = p.get("burst_len", [1, 3])
        lo2 = max(1, int(math.ceil(lo / d)))
        p["burst_len"] = [lo2, max(lo2, int(round(hi / d)))]
        p["min_cut_frames"] = max(1, int(round(p.get("min_cut_frames", 4) / d)))
        p["cut_every_beats"] = max(1, int(round(p.get("cut_every_beats", 1) / d)))
        if "max_burst_frames" in p:
            p["max_burst_frames"] = max(2, int(round(p["max_burst_frames"] * d)))
        if "burst_cuts" in p:
            p["burst_cuts"] = [max(1, int(round(v * d))) for v in p["burst_cuts"]]
        if "stutter_repeats" in p:
            p["stutter_repeats"] = [max(2, int(round(v * d))) for v in p["stutter_repeats"]]
    rng = random.Random(seed)
    if not sources:
        raise ValueError("at least one source is required")
    if len(beats) < 2:
        raise ValueError("need at least two beats")

    beat_frames = [int(round(b * fps)) for b in beats]
    beat_len = max(1, int(round((beat_frames[-1] - beat_frames[0]) / (len(beat_frames) - 1))))
    stride = max(1, int(p["cut_every_beats"]))
    if p.get("rhythm") == "golden":
        gend = int(round(max_duration * fps)) if max_duration else beat_frames[-1]
        if keep_seed is None and p.get("keep_seed") is not None:  # a saved style freezes its look
            keep_seed, locks = p["keep_seed"], p.get("locks", "all")
        return build_golden(p, rng, sources, fps, beat_frames, beat_len, gend, bpm, width, height,
                            seed=seed, keep_seed=keep_seed, locks=locks or ())
    cuts = []  # (frame, beat index)
    for i, f in enumerate(beat_frames):
        if i % stride:
            continue
        if cuts and f - cuts[-1][0] < p["min_cut_frames"]:
            continue
        if f <= 0 and cuts:
            continue
        cuts.append((f, i))
    if cuts and 0 < cuts[0][0] < p["min_cut_frames"]:
        cuts[0] = (0, cuts[0][1])  # first beat just after 0 would leave a sliver clip
    if not cuts or cuts[0][0] != 0:
        cuts.insert(0, (0, -1))
    end = int(round(max_duration * fps)) if max_duration else beat_frames[-1]
    cuts = [c for c in cuts if c[0] < end]
    if len(cuts) > 1 and end - cuts[-1][0] < p["min_cut_frames"]:
        cuts.pop()
    if not cuts or end <= 0:
        raise ValueError("timeline would be empty")

    clips, markers = [], []
    order = list(range(len(sources)))
    rng.shuffle(order)
    bar = int(p["bar_beats"])

    def sfx(frame, name, dur=0):
        if p["sfx"]:
            markers.append(Marker(max(0, frame), "sfx", name, dur))

    energies, last_energy, last_kind = {}, [None], [None]

    for n, (start, bidx) in enumerate(cuts):
        stop = cuts[n + 1][0] if n + 1 < len(cuts) else end
        dur = stop - start
        si = order[n % len(order)]
        sfr = max(1, int(sources[si].duration * fps))

        def rand_in(need):
            return rng.randint(0, max(0, sfr - need))

        downbeat = bidx >= 0 and bidx % bar == 0
        phrase = max(0, bidx) // max(1, bar * int(p.get("phrase_bars", 4)))
        if phrase not in energies:
            choices = [e for e in p.get("energy", [0.5, 0.8, 1.0, 1.5]) if e != last_energy[0]] \
                or p.get("energy", [1.0])
            energies[phrase] = rng.choice(choices)
            last_energy[0] = energies[phrase]
        en = energies[phrase]
        made = []
        if dur >= 12 and rng.random() < p["stutter_prob"] * en:
            L = rng.randint(*p["stutter_len"])
            R = rng.randint(*p["stutter_repeats"])
            while R > 2 and R * L > dur - 4:
                R -= 1
            L = max(1, min(L, (dur - 4) // R))
            s0 = rand_in(dur)
            cur = start
            for _ in range(R):
                made.append(Clip(si, s0, L, cur, L, tag="stutter"))
                cur += L
            made.append(Clip(si, s0 + L, stop - cur, cur, stop - cur))
            if rng.random() < p["sfx_prob"]:
                sfx(start, "glitch", R * L)
        elif dur >= 8 and rng.random() < p.get("burst_prob", 0.0) * en:
            cur, lo, hi = start, *p.get("burst_len", [1, 3])
            nb = rng.randint(*p.get("burst_cuts", [4, 10]))
            while nb > 0 and stop - cur > hi + 2:
                L = rng.randint(lo, hi)
                made.append(Clip(rng.choice(order), 0, L, cur, L, tag="stutter"))
                made[-1].src_in = rng.randint(0, max(0, int(sources[made[-1].source].duration * fps) - L))
                cur += L
                nb -= 1
            made.append(Clip(si, rand_in(stop - cur), stop - cur, cur, stop - cur))
            if rng.random() < p["sfx_prob"]:
                sfx(start, "glitch", cur - start)
        elif dur >= p["ramp_min_frames"] and rng.random() < p["ramp_prob"] * en:
            sd = source_frames(p["ramp_keys"], p["ramp_ease"], dur)
            made.append(Clip(si, rand_in(sd), sd, start, dur, speed_keys=p["ramp_keys"],
                             ease=p["ramp_ease"], motion_blur=p["motion_blur"]))
            if rng.random() < p["sfx_prob"]:
                sfx(start, "whoosh", dur // 2)
        else:
            made.append(Clip(si, rand_in(dur), dur, start, dur))

        head = made[0]
        if n > 0 and p["transitions"] and rng.random() < p["transition_prob"] * en:
            kind = _weighted(rng, p["transitions"])
            if kind == last_kind[0] and len(p["transitions"]) > 1:
                kind = _weighted(rng, {k: w for k, w in p["transitions"].items() if k != kind})
            last_kind[0] = kind
            head.effects.append(make_effect(kind, rng, head.rec_dur))
            if rng.random() < p["sfx_prob"]:
                sfx(start, SFX_FOR_EFFECT[kind])
        if downbeat and p["punch_on_downbeat"] and not head.effects:
            head.effects.append(make_effect("punch", rng, head.rec_dur))
        if downbeat and n > 0:
            sfx(start, "impact")
            every = bar * int(p["riser_every_bars"])
            if bidx % every == 0:
                rl = int(p["riser_beats"]) * beat_len
                sfx(start - rl, "riser", min(rl, start))
        clips.extend(made)

    return Timeline(
        fps=fps, width=width, height=height, preset=p.get("name", "custom"),
        bpm=bpm, total_frames=end, sources=list(sources), clips=clips,
        markers=sorted(markers, key=lambda m: m.frame), grade=p["grade"],
        letterbox=p["letterbox"], grain=p["grain"], overlays=list(p["overlays"]))


def build_timeline(beats, sources, preset="hybrid", fps=24.0, seed=0, width=1920,
                   height=1080, bpm=0.0, max_duration=None, keep_seed=None, locks=(),
                   sfx_dir="", overlay_dir="", sfx_density=None, cut_density=None):
    """Build a Timeline. `keep_seed` + `locks` freeze chosen phrases while `seed` re-rolls the rest;
    `sfx_dir` / `overlay_dir` add layered SFX audio clips and overlay clips from your own libraries."""
    tl = _build(beats, sources, preset, fps, seed, width, height, bpm, max_duration, keep_seed, locks,
                cut_density)
    p = resolve_preset(preset)
    rng = random.Random(seed * 31 + 7)
    lib = SfxLibrary(sfx_dir)
    if lib:
        extra = rhythm_markers(tl.clips, tl.markers, fps, rng, sfx_density)
        if p.get("sound", "paddy") != "off":  # Paddy-style sound design for every style
            extra += paddy_markers(tl.clips, tl.markers + extra, fps, rng,
                                   dens=float((sfx_density or {}).get("all", 1.0)))
        tl.markers = sorted(tl.markers + extra, key=lambda m: m.frame)
        tl.sfx_clips = place_sfx(tl.markers, lib, fps, rng, int(p.get("sfx_layers", 3)))
    if overlay_dir:
        tl.overlay_clips = place_overlays(tl.clips, overlay_dir, fps, rng, float(p.get("overlay_density", 0.5)))
    return tl

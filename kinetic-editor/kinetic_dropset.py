"""DJ-drop template: calm apartment-DJ clips until the drop, then stage / festival clips, plus lyric text.

Pure logic (drop detection, cut planning, lyric parsing) so it can be tested without Resolve."""
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "templates", "dj_drop")
SLOTS = ("song", "apartment", "stage", "lyrics", "examples")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mxf")
AUDIO_EXT = (".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff")


def ensure_template_dirs():
    for s in SLOTS:
        os.makedirs(os.path.join(TEMPLATE_DIR, s), exist_ok=True)


def files_in(path, exts):
    """Files from a file, a folder, or ';'-separated mix of both (sorted, hidden files skipped)."""
    out = []
    for part in [p.strip().strip('"') for p in (path or "").split(";") if p.strip()]:
        if os.path.isdir(part):
            for n in sorted(os.listdir(part)):
                if not n.startswith(".") and n.lower().endswith(exts):
                    out.append(os.path.join(part, n))
        elif os.path.isfile(part):
            out.append(part)
    return out


def loudness(path, win=0.25):
    """RMS per `win` seconds, via ffmpeg -> 8 kHz mono wav."""
    import kinetic_audio
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])
    ff = shutil.which("ffmpeg", path=env["PATH"])
    if not ff:
        raise RuntimeError("ffmpeg not found - install it (brew install ffmpeg)")
    tmp = os.path.join(tempfile.mkdtemp(), "l.wav")
    subprocess.check_call([ff, "-y", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le", tmp],
                          env=env)
    samples, sr = kinetic_audio.load_wav_mono(tmp)
    shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
    n = max(1, int(sr * win))
    return [(sum(x * x for x in samples[i:i + n]) / max(1, len(samples[i:i + n]))) ** 0.5
            for i in range(0, len(samples), n)], win


def find_drop(levels, win, before=4.0, after=2.0, min_t=8.0):
    """Time (sec) of the biggest quiet -> loud jump: mean of the next `after` s vs the previous `before` s."""
    b, a = max(1, int(before / win)), max(1, int(after / win))
    best, best_i = 0.0, None
    for i in range(max(b, int(min_t / win)), len(levels) - a):
        prev = sum(levels[i - b:i]) / b
        nxt = sum(levels[i:i + a]) / a
        score = (nxt - prev) / (prev + 0.02)
        if score > best:
            best, best_i = score, i
    return None if best_i is None else best_i * win


def snap(beats, t):
    return min(range(len(beats)), key=lambda i: abs(beats[i] - t))


PHI = (1 + 5 ** 0.5) / 2


def golden_steps(rng, total_beats, burst=1):
    """Beat lengths of stage cuts in golden-ratio phrases: each phrase of P beats (5/8/13) is a run of
    1-beat cuts for ~38% of it, then one hold for the other ~62%."""
    steps, used = [], 0
    while used < total_beats:
        P = rng.choice([5, 8, 13])
        hold = max(2, int(round(P / PHI)))
        steps += [burst] * (P - hold) + [hold]
        used += P
    return steps


def plan_cuts(beats, drop_t, fps, pre_beats=4, post_beats=2, lead_sec=12.0, post_sec=30.0, golden=False, rng=None):
    """-> (t0_seconds, [(kind, rec_in_frame, dur_frames)], drop_frame). The drop lands exactly on a cut,
    every cut is on a beat, and clips are back to back."""
    di = snap(beats, drop_t)
    pre_beats, post_beats = int(pre_beats), max(1, int(post_beats))
    pre = [di]
    if pre_beats <= 0:  # one uncut apartment shot straight into the drop
        k = snap(beats[:di + 1], beats[di] - lead_sec)
        if k < di:
            pre.append(k)
    else:
        k = di - pre_beats
        while k >= 0 and beats[di] - beats[k] <= lead_sec + 1e-6:
            pre.append(k)
            k -= pre_beats
    pre.reverse()
    post = []
    if golden:
        import random
        k = di
        for st in golden_steps(rng or random.Random(0), len(beats), post_beats):
            k += st
            if k >= len(beats) or beats[k] - beats[di] > post_sec + 1e-6:
                break
            post.append(k)
    else:
        k = di + post_beats
        while k < len(beats) and beats[k] - beats[di] <= post_sec + 1e-6:
            post.append(k)
            k += post_beats
    marks = pre + post
    t0 = beats[marks[0]]
    fr = [int(round((beats[i] - t0) * fps)) for i in marks]
    kinds = ["apartment"] * (len(pre) - 1) + ["stage"] * len(post)
    cuts = [(kinds[j], fr[j], fr[j + 1] - fr[j]) for j in range(len(fr) - 1)]
    return t0, cuts, fr[len(pre) - 1]


def _ts(s):
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", s)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + float("0." + m[4])


def parse_lyrics(text, beats=None, drop_t=0.0, per=4):
    """[(start_sec, end_sec, line)] in SONG time. Accepts .lrc, .srt, or plain lines (plain lines are
    laid on the beat grid from the drop, one every `per` beats)."""
    out = []
    lrc = re.findall(r"^\s*\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$", text, re.M)
    if lrc:
        for m, s, line in lrc:
            if line.strip():
                out.append([int(m) * 60 + float(s), None, line.strip()])
    elif "-->" in text:
        for blk in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
            m = re.search(r"(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)\s*\n(.*)", blk, re.S)
            if m:
                out.append([_ts(m[1]), _ts(m[2]), " ".join(m[3].split())])
    else:
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if beats:
            i = snap(beats, drop_t)
            for n, line in enumerate(lines):
                a, b = i + n * per, i + (n + 1) * per
                if a >= len(beats):
                    break
                out.append([beats[a], beats[min(b, len(beats) - 1)], line])
    for j, o in enumerate(out):
        if o[1] is None:
            o[1] = out[j + 1][0] if j + 1 < len(out) else o[0] + 3.0
    return [tuple(o) for o in sorted(out)]


def srt(lines, t0, end, fps):
    """SRT text, timeline-relative (starting at 0), for File > Import > Subtitle."""
    def f(t):
        ms = int(round(t * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    rows, n = [], 1
    for a, b, line in lines:
        a, b = a - t0, min(b - t0, end)
        if b <= 0 or a >= end:
            continue
        rows.append("%d\n%s --> %s\n%s\n" % (n, f(max(0, a)), f(b), line))
        n += 1
    return "\n".join(rows)


# ---------------------------------------------------------------- sync clips to the studio WAV

def _envelope(path, rate=50, max_sec=None):
    """Loudness envelope (log RMS) at `rate` Hz of any ffmpeg-readable file."""
    import math
    import kinetic_audio
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])
    ff = shutil.which("ffmpeg", path=env["PATH"])
    if not ff:
        raise RuntimeError("ffmpeg not found - install it (brew install ffmpeg)")
    d = tempfile.mkdtemp()
    tmp = os.path.join(d, "e.wav")
    cmd = [ff, "-y", "-v", "error", "-i", path] + (["-t", str(max_sec)] if max_sec else []) + [
        "-vn", "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le", tmp]
    try:
        subprocess.check_call(cmd, env=env, stderr=subprocess.DEVNULL)  # clips with no audio just can't sync
        samples, sr = kinetic_audio.load_wav_mono(tmp)
    except Exception:
        return []  # no audio track
    finally:
        shutil.rmtree(d, ignore_errors=True)
    n = max(1, sr // rate)
    return [math.log1p(200 * (sum(x * x for x in samples[i:i + n]) / n) ** 0.5)
            for i in range(0, len(samples) - n + 1, n)]


def _pearson_best(song, clip, lags):
    """Best (lag, r) of `clip` against `song` over the given lags."""
    m = len(clip)
    cm = sum(clip) / m
    c = [x - cm for x in clip]
    cn = sum(x * x for x in c) ** 0.5 or 1.0
    best = (0, -1.0)
    for lag in lags:
        if lag < 0 or lag + m > len(song):
            continue
        w = song[lag:lag + m]
        wm = sum(w) / m
        num = sum(a * (b - wm) for a, b in zip(c, w))
        wn = sum((b - wm) ** 2 for b in w) ** 0.5 or 1.0
        r = num / (cn * wn)
        if r > best[1]:
            best = (lag, r)
    return best


_ENV = {}


def song_envelope(song_path):
    if song_path not in _ENV:
        _ENV[song_path] = _envelope(song_path, 100)
    return _ENV[song_path]


def align_clip(song_env, clip_path, max_sec=25, rate=100):
    """Where the clip's own (recorded) audio sits in the studio song: (offset_sec, score 0..1).
    clip time c  <->  song time c + offset. Coarse 10 Hz search, then 50 Hz refine."""
    clip = _envelope(clip_path, rate, max_sec)
    if len(clip) < rate * 3 or len(song_env) < len(clip):
        return None, 0.0
    k = rate // 10
    down = lambda e: [sum(e[i:i + k]) / k for i in range(0, len(e) - k + 1, k)]
    sc, cc = down(song_env), down(clip)
    lag, r = _pearson_best(sc, cc, range(0, len(sc) - len(cc) + 1))
    center = lag * k
    lag2, r2 = _pearson_best(song_env, clip, range(center - 2 * k, center + 2 * k + 1))
    # transient refine: line up the attack edges (positive flux) to ~10 ms
    flux = lambda e: [max(0.0, b - a) for a, b in zip(e, e[1:])] + [0.0]
    lag3, r3 = _pearson_best(flux(song_env), flux(clip), range(lag2 - k, lag2 + k + 1))
    if r3 > 0.2:
        lag2 = lag3
    return lag2 / float(rate), max(r, r2)


def pick_synced(aligned, kind, t_start, t_end, rng, min_score=0.35):
    """Choose a clip of `kind` whose recording covers song time [t_start, t_end].
    aligned: list of dict(kind, offset, score, secs, ...). Returns the dict or None."""
    ok = [a for a in aligned if a["kind"] == kind and a["score"] >= min_score
          and t_start - a["offset"] >= 0 and t_end - a["offset"] <= a["secs"]]
    return rng.choice(ok) if ok else None


# ---------------------------------------------------------------- learn pacing from your example edits

STYLE_FILE = os.path.join(TEMPLATE_DIR, "style.json")


def learn_examples(folder=None, out=STYLE_FILE):
    """Measure your finished example edits: shot length before vs after the drop (in beats), how long
    the build-up lasts. Saves templates/dj_drop/style.json, used as the defaults by the tool."""
    import json
    import statistics as st
    import kinetic_audio
    import kinetic_learn
    vids = files_in(folder or os.path.join(TEMPLATE_DIR, "examples"), VIDEO_EXT)
    pre_b, post_b, leads, used = [], [], [], []
    for p in vids:
        t, dur, fps = kinetic_learn.cuts(p)
        levels, win = loudness(p)
        drop = find_drop(levels, win)
        if drop is None or len(t) < 6:
            continue
        a = kinetic_audio.analyze(p)
        beat = 60.0 / a["bpm"]
        edges = [0.0] + t + [dur]
        pre = [b - x for x, b in zip(edges, edges[1:]) if b <= drop + 0.05]
        post = [b - x for x, b in zip(edges, edges[1:]) if x >= drop - 0.05]
        if not pre or not post:
            continue
        pre_b.append(max(1, round(st.median(pre) / beat)))
        post_b.append(max(1, round(st.median(post) / beat)))
        leads.append(drop)
        used.append(os.path.basename(p))
    if not used:
        return None
    style = {"pre": int(st.median(pre_b)), "post": int(st.median(post_b)),
             "lead": round(min(30.0, max(4.0, st.median(leads))), 1), "examples": used}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(style, f, indent=1)
    return style


def load_style(auto_learn=True):
    import json
    ex = files_in(os.path.join(TEMPLATE_DIR, "examples"), VIDEO_EXT)
    stale = ex and (not os.path.isfile(STYLE_FILE) or
                    max(os.path.getmtime(x) for x in ex) > os.path.getmtime(STYLE_FILE))
    if stale and auto_learn:
        try:
            return learn_examples()
        except Exception:
            pass
    try:
        with open(STYLE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ---------------------------------------------------------------- styles

# pre = beats per apartment cut (0 = one uncut shot), post = beats per stage cut, lead = seconds before drop
STYLES = {
    "Slow burn > Kinetic": {"pre": 8, "post": 1, "lead": 16, "about": "long calm apartment shots, then a cut on every beat"},
    "Full apartment > Kinetic": {"pre": 0, "post": 1, "lead": 12, "about": "one uncut apartment take into the drop, then cut every beat"},
    "Every beat (all kinetic)": {"pre": 1, "post": 1, "lead": 8, "about": "cut on every beat before and after the drop"},
    "Build up > Kinetic": {"pre": 4, "post": 1, "lead": 12, "about": "a cut every bar, then every beat"},
    "Slow burn > Held stage": {"pre": 8, "post": 4, "lead": 16, "about": "long shots both sides, stage shots hold a bar"},
    "Full apartment > Held stage": {"pre": 0, "post": 4, "lead": 12, "about": "uncut apartment take, then bar-long stage shots"},
    "Half-time": {"pre": 4, "post": 2, "lead": 12, "about": "a cut every bar, then every 2 beats"},
    "Slow burn > Golden kinetic": {"pre": 8, "post": 1, "lead": 16, "golden": True,
                                   "about": "long calm shots, then bursts and holds phrased on the golden ratio"},
    "Full apartment > Golden kinetic": {"pre": 0, "post": 1, "lead": 12, "golden": True,
                                        "about": "uncut apartment take, then golden-ratio bursts and holds"},
    "Learned from my examples": {"learned": True, "about": "pacing measured from templates/dj_drop/examples"},
}


def song_votes(clip_paths, song_paths, min_score=0.35):
    """{song: (clips matched, best score)} - which song is playing in the recorded clips."""
    out = {}
    for sp in song_paths:
        env = song_envelope(sp)
        hits, best = 0, 0.0
        for cp in clip_paths:
            off, sc = align_clip(env, cp)
            if off is not None and sc >= min_score:
                hits += 1
            best = max(best, sc)
        out[sp] = (hits, best)
    return out


def clip_color(path):
    """Mean 'purpleness' of a clip's middle frame: (R+B)/2 - G. Purple lights > 0, white/neutral ~ 0."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])
    ff = shutil.which("ffmpeg", path=env["PATH"])
    try:
        r = subprocess.run([ff, "-v", "error", "-ss", "3", "-i", path, "-frames:v", "1", "-vf", "scale=1:1",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE, env=env, timeout=60)
        if len(r.stdout) >= 3:
            R, G, B = r.stdout[:3]
            return (R + B) / 2.0 - G
    except Exception:
        pass
    return None


def assign_clips(clip_paths, song_paths, min_score=0.35, log=print):
    """{clip: song or None}. Audio match first (the song playing in the clip); clips the audio can't place
    are given to the song whose matched clips look most alike (purple lights vs white lights)."""
    envs = {sp: song_envelope(sp) for sp in song_paths}
    out, feats = {}, {}
    for cp in clip_paths:
        best, bs = None, 0.0
        for sp in song_paths:
            off, sc = align_clip(envs[sp], cp)
            if off is not None and sc > bs:
                best, bs = sp, sc
        out[cp] = best if bs >= min_score else None
        feats[cp] = clip_color(cp)
    # Lighting is the most reliable tell: split clips into two colour clusters, then give each cluster the
    # song most of its clips matched by audio.
    vals = sorted(f for f in feats.values() if f is not None)
    if len(song_paths) == 2 and len(vals) >= 4 and vals[-1] - vals[0] > 25:
        cut = (vals[0] + vals[-1]) / 2.0
        for _ in range(10):
            lo = [x for x in vals if x <= cut]
            hi = [x for x in vals if x > cut]
            if not lo or not hi:
                break
            cut = (sum(lo) / len(lo) + sum(hi) / len(hi)) / 2.0
        votes = {}
        for cp, sp in out.items():
            if sp and feats[cp] is not None:
                votes.setdefault(feats[cp] > cut, {}).setdefault(sp, 0)
                votes[feats[cp] > cut][sp] += 1
        a, b = song_paths
        score_a = votes.get(True, {}).get(a, 0) + votes.get(False, {}).get(b, 0)
        score_b = votes.get(True, {}).get(b, 0) + votes.get(False, {}).get(a, 0)
        bright_song, dim_song = (a, b) if score_a >= score_b else (b, a)
        for cp in clip_paths:
            if feats[cp] is not None:
                out[cp] = bright_song if feats[cp] > cut else dim_song
        log("  lighting split: purple/bright -> %s, white/dim -> %s" % (os.path.basename(bright_song), os.path.basename(dim_song)))
    return out

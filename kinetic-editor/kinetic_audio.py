"""Beat / onset detection using only the Python standard library (WAV input).

For mp3/mp4/etc. convert first:  ffmpeg -i song.mp3 -ac 1 -ar 22050 song.wav
"""
import math
import os
import wave
from array import array


def load_wav_mono(path):
    """Return (samples as list[float] in -1..1, sample_rate)."""
    with wave.open(path, "rb") as w:
        ch, sw, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        a = array("h")
        a.frombytes(raw)
        vals = [v / 32768.0 for v in a]
    elif sw == 1:
        vals = [(b - 128) / 128.0 for b in raw]
    elif sw == 4:
        a = array("i")
        a.frombytes(raw)
        vals = [v / 2147483648.0 for v in a]
    elif sw == 3:
        vals = []
        for i in range(0, len(raw) - 2, 3):
            v = int.from_bytes(raw[i:i + 3], "little", signed=True)
            vals.append(v / 8388608.0)
    else:
        raise ValueError("unsupported sample width: %d" % sw)
    if ch > 1:
        vals = [sum(vals[i:i + ch]) / ch for i in range(0, len(vals) - ch + 1, ch)]
    return vals, sr


def onset_strength(samples, sr, hop=512):
    """Return (flux list, seconds per flux frame)."""
    step = max(1, int(sr // 11025))
    x = samples[::step]
    sr2 = sr / float(step)
    hop2 = max(2, int(round(hop / float(step))))
    env = []
    for i in range(len(x) // hop2):
        seg = x[i * hop2:(i + 1) * hop2]
        e = math.sqrt(sum(v * v for v in seg) / len(seg))
        d = math.sqrt(sum((seg[j] - seg[j - 1]) ** 2 for j in range(1, len(seg))) / (len(seg) - 1))
        env.append(math.log1p(100.0 * (e + 0.5 * d)))
    flux = [0.0] + [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    return flux, hop2 / sr2


def pick_peaks(flux, dt, min_gap=0.08, rel_threshold=0.15):
    """Adaptive peak picking; returns onset times (s)."""
    if not flux:
        return []
    gmax = max(flux) or 1.0
    w = max(1, int(0.5 / dt))
    half = max(1, int(min_gap / dt))
    peaks = []
    for i, v in enumerate(flux):
        if v < rel_threshold * gmax:
            continue
        lo, hi = max(0, i - w), min(len(flux), i + w + 1)
        local_mean = sum(flux[lo:hi]) / (hi - lo)
        if v <= local_mean * 1.3:
            continue
        if v < max(flux[max(0, i - half):i + half + 1]):
            continue
        if peaks and (i - peaks[-1]) * dt < min_gap:
            if v > flux[peaks[-1]]:
                peaks[-1] = i
            continue
        peaks.append(i)
    return [p * dt for p in peaks]


def estimate_tempo(flux, dt, bpm_min=70.0, bpm_max=180.0):
    """Autocorrelation tempo estimate with a mild prior around 120 BPM. Returns BPM."""
    lag_lo = max(1, int(60.0 / bpm_max / dt))
    lag_hi = max(lag_lo + 1, int(60.0 / bpm_min / dt))
    n = len(flux)
    if n <= lag_hi + 1:
        raise ValueError("audio too short for tempo estimation")
    mean = sum(flux) / n
    f = [v - mean for v in flux]
    scores = {}
    for lag in range(lag_lo, lag_hi + 1):
        s = sum(f[i] * f[i + lag] for i in range(n - lag)) / (n - lag)
        bpm = 60.0 / (lag * dt)
        prior = math.exp(-0.5 * (math.log2(bpm / 120.0) / 1.0) ** 2)
        scores[lag] = s * prior
    best = max(scores, key=scores.get)
    # parabolic refinement
    if best - 1 in scores and best + 1 in scores:
        a, b, c = scores[best - 1], scores[best], scores[best + 1]
        den = a - 2 * b + c
        off = 0.5 * (a - c) / den if den else 0.0
    else:
        off = 0.0
    return 60.0 / ((best + off) * dt)


def beat_grid(flux, dt, bpm, duration, refine=0.03):
    """Search bpm (+/- refine) and phase for the grid best aligned to the onset envelope.
    Returns (beats, refined_bpm)."""
    best = (-1.0, bpm, 0.0)
    n = len(flux)
    for k in range(-12, 13):
        cand = bpm * (1 + refine * k / 12.0)
        period = 60.0 / cand / dt  # in flux frames
        phase = 0.0
        while phase < period:
            score, pos = 0.0, phase
            while True:
                idx = int(round(pos))
                if idx >= n:
                    break
                score += max(flux[max(0, idx - 1):idx + 2])
                pos += period
            if score > best[0]:
                best = (score, cand, phase)
            phase += 0.5
    _, bpm, phase = best
    step = 60.0 / bpm
    beats, t = [], phase * dt
    while t <= duration + 1e-9:
        beats.append(round(t, 4))
        t += step
    return beats, bpm


def regular_grid(bpm, duration, offset=0.0):
    step = 60.0 / bpm
    out, t = [], offset
    while t <= duration + 1e-9:
        out.append(round(t, 4))
        t += step
    return out


def analyze(path, bpm=None, offset=0.0):
    """Analyze an audio/video file (non-WAV is converted with ffmpeg). Returns dict(bpm, beats, onsets, duration)."""
    import os
    if not os.path.isfile(path):
        raise SystemExit("File not found: %s (cwd: %s)" % (path, os.getcwd()))
    plain = False
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path, "rb"):
                plain = True
        except (wave.Error, EOFError):  # float / extensible WAVs: let ffmpeg convert
            plain = False
    if not plain:
        import shutil, subprocess, tempfile
        if not shutil.which("ffmpeg"):
            raise SystemExit("ffmpeg not found on PATH; install it or supply a .wav file")
        tmp = os.path.join(tempfile.mkdtemp(), "audio.wav")
        subprocess.check_call(["ffmpeg", "-y", "-v", "error", "-i", path, "-vn", "-ac", "1",
                               "-ar", "22050", tmp],
                              creationflags=0x08000000 if os.name == "nt" else 0)
        path = tmp
    samples, sr = load_wav_mono(path)
    duration = len(samples) / float(sr)
    flux, dt = onset_strength(samples, sr)
    onsets = pick_peaks(flux, dt)
    if bpm:
        beats = regular_grid(bpm, duration, offset)
    else:
        bpm = estimate_tempo(flux, dt)
        beats, bpm = beat_grid(flux, dt, bpm, duration)
    return {"bpm": round(bpm, 2), "beats": beats, "onsets": onsets, "duration": duration}

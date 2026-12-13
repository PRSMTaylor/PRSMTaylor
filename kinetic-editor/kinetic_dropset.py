"""DJ-drop template: calm apartment-DJ clips until the drop, then stage / festival clips, plus lyric text.

Pure logic (drop detection, cut planning, lyric parsing) so it can be tested without Resolve."""
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "templates", "dj_drop")
SLOTS = ("song", "apartment", "stage", "lyrics")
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


def plan_cuts(beats, drop_t, fps, pre_beats=4, post_beats=2, lead_sec=12.0, post_sec=30.0):
    """-> (t0_seconds, [(kind, rec_in_frame, dur_frames)], drop_frame). The drop lands exactly on a cut,
    every cut is on a beat, and clips are back to back."""
    di = snap(beats, drop_t)
    pre_beats, post_beats = max(1, int(pre_beats)), max(1, int(post_beats))
    pre = [di]
    k = di - pre_beats
    while k >= 0 and beats[di] - beats[k] <= lead_sec + 1e-6:
        pre.append(k)
        k -= pre_beats
    pre.reverse()
    post = []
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

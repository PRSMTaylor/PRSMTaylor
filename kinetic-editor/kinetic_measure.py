"""Measure a reference edit: where sounds land vs the cuts, plus flashes, inverts, zooms and colour.
    python kinetic_measure.py video.mp4 [--bpm 145] [--save name]
Prints a timeline report and writes out/measure_<name>/events.json (and presets/<name>_fx.json with --save)."""
import json
import os
import statistics as st
import subprocess
import sys

W, H = 48, 60


def frames(path, fps):
    """Yield (r, g, b) byte triplets flattened per frame at W x H."""
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", path, "-an", "-vf", "fps=%s,scale=%d:%d" % (fps, W, H),
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    n = W * H * 3
    while True:
        b = p.stdout.read(n)
        if len(b) < n:
            break
        yield b


def luma(b):
    return [(b[i] * 299 + b[i + 1] * 587 + b[i + 2] * 114) // 1000 for i in range(0, len(b), 3)]


def mean(a):
    return sum(a) / len(a)


def corr(a, b):
    ma, mb = mean(a), mean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = sum((x - ma) ** 2 for x in a) ** 0.5
    db = sum((y - mb) ** 2 for y in b) ** 0.5
    return num / (da * db) if da and db else 0.0


def zoom_between(a, b):
    """Scale s so that frame b ~ frame a magnified by s about the centre (1.0 = none)."""
    best, bs, flat = None, 1.0, None
    for s in (0.9, 0.94, 0.97, 1.0, 1.03, 1.06, 1.1, 1.15):
        err, n = 0, 0
        for y in range(6, H - 6, 2):
            for x in range(6, W - 6, 2):
                sx = int((x - W / 2) / s + W / 2)
                sy = int((y - H / 2) / s + H / 2)
                if 0 <= sx < W and 0 <= sy < H:
                    err += abs(b[y * W + x] - a[sy * W + sx])
                    n += 1
        err = err / n if n else 1e9
        if s == 1.0:
            flat = err
        if best is None or err < best:
            best, bs = err, s
    # only trust a zoom when it clearly beats "no zoom" (handheld shake and cuts do not)
    if flat is None or flat < 6 or best > 0.55 * flat:
        return 1.0
    return bs


def run(path, bpm=None):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from kinetic_learn import cuts
    from kinetic_audio import analyze
    cut_t, dur, fps = cuts(path)
    cut_f = [round(t * fps) for t in cut_t]
    cutset = set(cut_f)
    info = analyze(path, bpm=bpm)
    bpm = info["bpm"]
    beat = 60.0 / bpm

    lumas, means, sats = [], [], []
    for b in frames(path, fps):
        lumas.append(luma(b))
        means.append((mean(b[0::3]), mean(b[1::3]), mean(b[2::3])))
        sats.append(mean([max(b[i:i + 3]) - min(b[i:i + 3]) for i in range(0, len(b), 3)]))
    n = len(lumas)
    avg = [mean(l) for l in lumas]

    ev = {"fps": fps, "bpm": round(bpm, 1), "duration": round(dur, 2), "flashes": [], "inverts": [], "zooms": [],
          "color": []}
    # flashes: brightness spike that falls back within 4 frames
    for i in range(1, n - 4):
        up = avg[i] - avg[i - 1]
        if up > 35 and min(avg[i + 1:i + 5]) < avg[i] - 25 and i not in cutset:
            ev["flashes"].append({"frame": i, "t": round(i / fps, 2), "jump": round(up)})
        elif up > 60 and min(avg[i + 1:i + 5]) < avg[i] - 40:
            ev["flashes"].append({"frame": i, "t": round(i / fps, 2), "jump": round(up), "on_cut": True})
    # inverts: a few frames strongly anti-correlated with their neighbours, which then return
    for i in range(1, n - 2):
        if i in cutset or i + 1 in cutset:
            continue
        if corr(lumas[i], lumas[i - 1]) < -0.5 and corr(lumas[i], lumas[i + 1]) < -0.5:
            ev["inverts"].append({"frame": i, "t": round(i / fps, 2)})
    # zoom punches between neighbouring frames of one shot
    for i in range(1, n):
        if i in cutset or i + 1 in cutset or i - 1 in cutset:
            continue
        s = zoom_between(lumas[i - 1], lumas[i])
        if abs(s - 1.0) >= 0.06:
            ev["zooms"].append({"frame": i, "t": round(i / fps, 2), "scale": s})
    # colour per shot: average RGB, saturation, brightness
    edges = [0] + cut_f + [n]
    for a, b in zip(edges, edges[1:]):
        if b - a < 1 or a >= n:
            continue
        seg = range(a, min(b, n))
        ev["color"].append({"frame": a, "len": b - a,
                            "rgb": [round(mean([means[j][k] for j in seg])) for k in range(3)],
                            "sat": round(mean([sats[j] for j in seg])), "luma": round(mean([avg[j] for j in seg]))})

    # sounds vs cuts and beats
    hits = []
    for t in info["onsets"]:
        f = t * fps
        near = min(cut_f, key=lambda c: abs(c - f)) if cut_f else None
        off = round(f - near) if near is not None else None
        phase = ((t / beat) % 1.0)
        hits.append({"t": round(t, 3), "cut_offset_fr": off, "beat_phase": round(phase, 2)})
    ev["hits"] = hits
    ev["audio_summary"] = summarise(hits, fps)
    return ev


def summarise(hits, fps):
    offs = [h["cut_offset_fr"] for h in hits if h["cut_offset_fr"] is not None and abs(h["cut_offset_fr"]) <= 12]
    on_cut = sum(1 for o in offs if abs(o) <= 1)
    lead = [o for o in offs if o < -1]
    lag = [o for o in offs if o > 1]
    ph = [h["beat_phase"] for h in hits]
    on_beat = sum(1 for p in ph if p < 0.1 or p > 0.9)
    return {"onsets": len(hits), "within_1fr_of_cut": on_cut, "before_cut(sound leads)": len(lead),
            "after_cut(sound lags)": len(lag),
            "median_offset_fr": st.median(offs) if offs else None,
            "on_beat_pct": round(100 * on_beat / max(1, len(ph)))}


def report(ev):
    print("BPM %.1f, %.1fs @%gfps" % (ev["bpm"], ev["duration"], ev["fps"]))
    print("\nSOUNDS: %s" % json.dumps(ev["audio_summary"]))
    print("\nFLASHES (%d): %s" % (len(ev["flashes"]), ", ".join("%.1fs" % f["t"] for f in ev["flashes"][:40])))
    print("INVERTS (%d): %s" % (len(ev["inverts"]), ", ".join("%.1fs" % f["t"] for f in ev["inverts"][:40])))
    z = ev["zooms"]
    print("ZOOM PUNCHES (%d): %s" % (len(z), ", ".join("%.1fs x%.2f" % (f["t"], f["scale"]) for f in z[:40])))
    c = ev["color"]
    if c:
        print("COLOUR: median sat %d, median luma %d, avg RGB %s" % (
            st.median(x["sat"] for x in c), st.median(x["luma"] for x in c),
            [round(st.median(x["rgb"][k] for x in c)) for k in range(3)]))
        odd = [x for x in c if abs(x["luma"] - st.median(y["luma"] for y in c)) > 50 or x["sat"] < 8]
        print("  shots with odd colour (very bright/dark or B&W): %s" % ", ".join(
            "%.1fs(%s)" % (x["frame"] / ev["fps"], "B&W" if x["sat"] < 8 else "L%d" % x["luma"]) for x in odd[:30]))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--bpm", type=float, default=0)
    ap.add_argument("--save", default="")
    a = ap.parse_args()
    ev = run(a.video, a.bpm or None)
    report(ev)
    here = os.path.dirname(os.path.abspath(__file__))
    name = a.save or os.path.splitext(os.path.basename(a.video))[0].replace(" ", "_")
    out = os.path.join(here, "out", "measure_" + name)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "events.json"), "w") as f:
        json.dump(ev, f, indent=1)
    print("\nwrote", os.path.join(out, "events.json"))

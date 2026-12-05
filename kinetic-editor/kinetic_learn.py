"""Measure a reference video's pacing:  python kinetic_learn.py video.mp4 [...]"""
import glob
import os
import re
import statistics as st
import subprocess
import sys


def cuts(path, thr=0.25):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", path, "-vf",
                        "select='gt(scene,%s)',showinfo" % thr, "-an", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=0x08000000 if os.name == "nt" else 0)
    t = [float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    fps = re.search(r"(\d+(?:\.\d+)?) fps", r.stderr)
    d = int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3])
    return t, d, float(fps[1]) if fps else 24.0


def report(path):
    t, d, fps = cuts(path)
    edges = [0.0] + t + [d]
    L = [round((b - a) * fps) for a, b in zip(edges, edges[1:])]
    L = [x for x in L if x > 0]
    short = [x for x in L if x <= 4]
    hold = [x for x in L if x >= 24]
    runs, cur = [], 0
    for x in L:
        if x <= 4:
            cur += 1
        else:
            if cur:
                runs.append(cur)
            cur = 0
    print("\n%s\n  %.1fs @%.1ffps, %d cuts (%.2f/s)" % (path[-60:], d, fps, len(L), len(L) / d))
    print("  median shot %d fr, short(<=4fr) %d%%, holds(>=1s) %d" % (st.median(L), 100 * len(short) // len(L), len(hold)))
    print("  burst runs (consecutive <=4fr cuts): %s" % runs)
    print("  hold lengths (fr): %s" % sorted(hold))
    print("  sequence: %s" % L[:60])
    return dict(cps=len(L) / d, short=len(short) / len(L), runs=runs, holds=hold, fps=fps, L=L)


def make_preset(results, name, bpm=145.0, base="festival"):
    """Turn measured pacing (list of report() dicts) into a style: burst size, hold length, phrase
    length in beats and burst share of a phrase are all taken from the reference edits."""
    fps = results[0]["fps"]
    run_frames, holds, shorts = [], [], []
    for r in results:
        cur = 0
        for x in r["L"]:
            if x <= 4:
                cur += x
                shorts.append(x)
            else:
                if cur:
                    run_frames.append(cur)
                cur = 0
                if x >= 16:
                    holds.append(x)
    if not run_frames or not holds:
        raise SystemExit("not enough bursts/holds measured to build a style")
    run_frames.sort(), holds.sort(), shorts.sort()
    q = lambda a, f: a[min(len(a) - 1, int(len(a) * f))]
    beat = fps * 60.0 / bpm
    pf = st.median(run_frames) + st.median(holds)
    share = max(0.08, min(0.45, st.median(run_frames) / pf))
    nb = max(2, round(pf / beat))
    return {
        "base": base, "name": name, "rhythm": "golden",
        "burst_len": [1, max(2, min(4, q(shorts, 0.75)))],
        "max_burst_frames": max(4, int(q(run_frames, 0.75))),
        "min_hold": max(12, min(40, int(q(holds, 0.25)))),
        "phrase_beats": sorted({max(2, nb - 1), nb, nb + 1, nb + 2}),
        "burst_shares": [round(share * 0.7, 3), round(share, 3), round(share * 1.3, 3)],
    }


if __name__ == "__main__":
    import argparse
    import json
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--save", default="", help="save the measured pacing as presets/<name>.json")
    ap.add_argument("--bpm", type=float, default=145.0, help="song BPM used to express phrases in beats")
    a = ap.parse_args()
    res = [report(p) for p in sum((glob.glob(v) for v in a.videos), [])]
    if a.save and res:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets", a.save + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(make_preset(res, a.save, a.bpm), f, indent=2)
        print("saved style:", path)

"""Command line: audio + footage list -> beat-synced timeline (JSON / EDL / FCPXML / CSV).

  python kinetic_cli.py analyze song.wav
  python kinetic_cli.py build song.wav -s clipA.mp4:12.5 -s clipB.mp4:30 -p hybrid --fps 24 -o out
"""
import argparse
import json
import os
import sys

from kinetic_audio import analyze, regular_grid
from kinetic_export import export_all
from kinetic_extras import expand_footage, media_duration, preview_strip, render_sfx_bed
from kinetic_timeline import Source, build_timeline, list_presets, parse_locks


def parse_source(text):
    path, _, dur = text.rpartition(":")
    if not path or not dur.replace(".", "", 1).isdigit():
        raise argparse.ArgumentTypeError("use PATH:DURATION_SECONDS, e.g. shot.mp4:12.5")
    return Source(path=path, duration=float(dur))


def sources_from(text, fallback_secs=0.0):
    """'clip.mp4:12.5', 'clip.mp4', 'a.mp4;b.mp4' or a folder -> [Source] (durations via ffprobe)."""
    try:
        return [parse_source(text)]
    except argparse.ArgumentTypeError:
        pass
    out = []
    for p in expand_footage(text):
        d = media_duration(p) or fallback_secs
        if d <= 0:
            print("skipping %s (cannot read duration; set --footage-secs)" % p)
            continue
        out.append(Source(path=p, duration=d))
    if not out:
        raise SystemExit("no footage found in: %s" % text)
    return out


def probe(path):
    """(fps, width, height) via ffprobe, or (0, 0, 0) if unavailable."""
    import shutil, subprocess
    if not shutil.which("ffprobe") or not os.path.isfile(path):
        return 0.0, 0, 0
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height,r_frame_rate", "-of", "csv=p=0", path], text=True,
            creationflags=0x08000000 if os.name == "nt" else 0).strip()
        w, h, rate = out.split(",")[:3]
        a, _, b = rate.partition("/")
        return float(a) / float(b or 1), int(w), int(h)
    except Exception:
        return 0.0, 0, 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("styles", help="list available styles")
    a = sub.add_parser("analyze", help="print BPM / beats / onsets as JSON")
    a.add_argument("audio")
    a.add_argument("--bpm", type=float, default=0)
    a.add_argument("--offset", type=float, default=0.0)
    b = sub.add_parser("build", help="generate a timeline")
    b.add_argument("audio")
    b.add_argument("-s", "--source", action="append", required=True,
                   help="PATH, PATH:SECONDS, 'a.mp4;b.mp4' or a folder of clips (repeatable)")
    b.add_argument("--footage-secs", type=float, default=0.0, help="duration to assume if ffprobe can't read it")
    b.add_argument("--keep-seed", type=int, default=None, help="seed whose phrases --lock keeps")
    b.add_argument("--lock", default="", help="phrase numbers to keep when re-rolling, e.g. 0,2,5 or 'all'")
    b.add_argument("--sfx-dir", default="", help="folder of your SFX (impact/riser/glitch/whoosh/foley...)")
    b.add_argument("--cut-density", type=float, default=None,
                   help="how many fast cuts: 0.5 = half as many, 1 = style default, 1.5 = more (0.1-2)")
    b.add_argument("--overlay-dir", default="", help="folder of grain/scratch/light-leak overlays")
    for k, what in (("sfx", "all rhythm SFX"), ("impact", "impacts on cuts"), ("gear", "gear shifts on fast runs"),
                    ("riser", "risers before builds")):
        b.add_argument("--%s-density" % k, type=float, default=1.0,
                       help="multiplier for %s: 0 = none, 0.5 = half, 1 = default, 2 = double" % what)
    b.add_argument("-p", "--preset", default="hybrid",
                   help="style name, JSON file, or comma list to rotate (see `styles`)")
    b.add_argument("-n", "--variants", type=int, default=1,
                   help="make N different versions (new seed each; rotates through a comma list of styles)")
    b.add_argument("--fps", type=float, default=24.0)
    b.add_argument("--size", default="1080x1350", help="timeline WxH (1080x1350 = 4:5, 1920x1080 = 16:9, 1080x1920 = 9:16)")
    b.add_argument("--bpm", type=float, default=0, help="override detected BPM")
    b.add_argument("--offset", type=float, default=0.0, help="first-beat offset (s) with --bpm")
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--max-seconds", type=float, default=None)
    b.add_argument("-o", "--out", default="out")
    b.add_argument("-f", "--format", nargs="+", default=["json", "edl", "fcpxml", "csv"])
    args = ap.parse_args(argv)
    if args.cmd == "styles":
        print("\n".join(list_presets()))
        return 0

    if args.cmd == "build" and args.audio.strip().lower() in ("", "none", "-"):
        # no song: lay the cuts on a steady grid at --bpm (default 128) for --max-seconds
        bpm = args.bpm or 128.0
        dur = args.max_seconds or 60.0
        grid = regular_grid(bpm, dur, args.offset)
        info = {"bpm": bpm, "beats": grid, "onsets": grid, "duration": dur}
    else:
        info = analyze(args.audio, bpm=args.bpm or None, offset=args.offset)
    if args.cmd == "analyze":
        json.dump(info, sys.stdout, indent=2)
        print()
        return 0
    w, h = (int(v) for v in args.size.lower().split("x"))
    sources = []
    for text in args.source:
        sources += sources_from(text, args.footage_secs)
    args.source = sources
    for s in args.source:
        s.fps, s.width, s.height = probe(s.path)
        print("source %s: %.3f fps, %dx%d" % (s.path, s.fps, s.width, s.height))
    tls = []
    styles = [x.strip() for x in args.preset.split(",") if x.strip()]
    for i in range(max(1, args.variants)):
        style = styles[i % len(styles)]
        tls.append((style, build_timeline(info["beats"], args.source, style, fps=args.fps,
                                          seed=args.seed + i, width=w, height=h,
                                          bpm=info["bpm"], max_duration=args.max_seconds,
                                          keep_seed=args.keep_seed, locks=parse_locks(args.lock),
                                          sfx_dir=args.sfx_dir, overlay_dir=args.overlay_dir,
                                          cut_density=args.cut_density,
                                          sfx_density={"all": args.sfx_density, "impact": args.impact_density,
                                                       "gear": args.gear_density, "riser": args.riser_density})))
    for i, (style, tl) in enumerate(tls, 1):
        outdir = args.out if len(tls) == 1 else os.path.join(args.out, "v%d_%s" % (i, style))
        for p in export_all(tl, outdir, args.format):
            print("wrote", p)
        if tl.sfx_clips:
            bed = render_sfx_bed(tl, os.path.join(outdir, "sfx_bed.wav"))
            print("wrote", bed or "(no sfx bed)")
        print("%s: BPM %.1f, %d clips, %d markers, %d sfx files, %d overlays" % (
            style, info["bpm"], len(tl.clips), len(tl.markers), len(tl.sfx_clips), len(tl.overlay_clips)))
        print(preview_strip(tl))
    return 0


if __name__ == "__main__":
    sys.exit(main())

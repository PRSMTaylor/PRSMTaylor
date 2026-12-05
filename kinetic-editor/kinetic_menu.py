"""Interactive menu: pick a song, footage and style(s), get variations.  python kinetic_menu.py"""
import os

import kinetic_cli
from kinetic_timeline import list_presets


def ask(prompt, default=""):
    v = input("%s%s: " % (prompt, " [%s]" % default if default else "")).strip().strip('"')
    return v or default


def main():
    names = list_presets()
    print("Styles:")
    for i, n in enumerate(names, 1):
        print("  %d) %s" % (i, n))
    audio = ask("Song / video file for the beat")
    clips = []
    while True:
        c = ask("Footage file (blank when done)")
        if not c:
            break
        d = ask("  length in seconds")
        clips.append(["-s", "%s:%s" % (c, d)])
    picks = ask("Style numbers, comma separated (several = rotate)", "1")
    chosen = ",".join(names[int(x) - 1] for x in picks.split(","))
    n = ask("How many variations", "3")
    fps = ask("FPS", "24")
    size = ask("Size WxH", "1080x1350")
    out = ask("Output folder", "out")
    argv = ["build", audio, "-p", chosen, "-n", n, "--fps", fps, "--size", size, "-o", out]
    for c in clips:
        argv += c
    kinetic_cli.main(argv)
    print("Done. Import the .fcpxml from each v*_ folder in %s" % os.path.abspath(out))


if __name__ == "__main__":
    main()

"""Extra DaVinci Resolve tools (Workspace > Scripts > Edit > "Kinetic - ...").

    python kinetic_tools.py install     # writes one launcher per tool into Resolve's Scripts\\Edit folder

Tools: beats (beat markers), silence (silence remover), social (multi-format export), shuffle (clip
shuffler), organize (media-pool organizer), proxy (proxy batch), ramp (speed ramp applier).
Every tool opens a small purple window; pure logic lives in plain functions so it can be unit-tested.
"""
import json
import os
import random
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_compat  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(os.path.expanduser("~"), ".kinetic_tools.json")
NOWIN = 0x08000000 if os.name == "nt" else 0

SOCIAL = {"ig_post": ("Instagram post 4:5", 1080, 1350), "reel": ("Reel / TikTok / Short 9:16", 1080, 1920),
          "square": ("Square 1:1", 1080, 1080), "wide": ("YouTube 16:9", 1920, 1080)}
RAMPS = {"slowmo_dip": [[0, 1.0], [0.3, 0.2], [0.7, 0.2], [1, 1.0]],
         "freeze_hit": [[0, 1.5], [0.5, 0.08], [1, 1.5]],
         "speed_up": [[0, 1.0], [1, 3.0]],
         "slow_in": [[0, 0.25], [1, 1.5]],
         "punch_out": [[0, 1.0], [0.6, 1.0], [1, 4.0]]}

_env = {}


def env(resolve, fusion, bmd):
    _env.update(resolve=resolve, fusion=fusion, bmd=bmd)


# ---------------------------------------------------------------- pure helpers

def silence_ranges(text):
    """Parse ffmpeg silencedetect output into [(start, end)] seconds (open end = None)."""
    out, start = [], None
    for line in text.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    if start is not None:
        out.append((start, None))
    return out


def keep_ranges(lo, hi, silences, pad=0.08, min_keep=0.15):
    """Ranges of [lo, hi] seconds that remain after cutting silences (each keeps `pad` of air)."""
    keeps, cur = [], lo
    for s, e in silences:
        e = hi if e is None else e
        s2, e2 = s + pad, e - pad
        if e2 <= s2 or e2 < lo or s2 > hi:
            continue
        if s2 > cur:
            keeps.append((cur, min(s2, hi)))
        cur = max(cur, e2)
    if cur < hi:
        keeps.append((cur, hi))
    return [(a, b) for a, b in keeps if b - a >= min_keep]


def beat_picks(beats, onsets, every=1, include_onsets=False):
    """[(seconds, kind)] to mark: every Nth beat (downbeats get 'bar'), optionally extra onsets."""
    every = max(1, int(every))
    marks = [(t, "bar" if i % (4 * every) == 0 else "beat") for i, t in enumerate(beats) if i % every == 0]
    if include_onsets:
        marks += [(t, "hit") for t in onsets if all(abs(t - b) > 0.06 for b in beats)]
    return sorted(marks)


def bin_path(props, mode="type+orientation"):
    """Media-pool bin path for a clip's properties, e.g. ['Video', 'Vertical']."""
    typ = props.get("Type", "") or ""
    if "Audio" in typ and "Video" not in typ:
        return ["Audio"]
    if "Still" in typ or "Image" in typ:
        return ["Stills"]
    head = "Video"
    part = mode.split("+")[-1]
    if part == "length":
        try:
            secs = float(props.get("Frames", 0)) / float(props.get("FPS", 24) or 24)
        except ValueError:
            secs = 0
        return [head, "Short (under 2s)" if secs < 2 else "Medium (2-10s)" if secs < 10 else "Long (10s+)"]
    if part == "date":
        d = str(props.get("Date Created", "") or "")[:10].replace(" ", "")
        return [head, d or "Unknown date"]
    m = re.match(r"(\d+)\s*x\s*(\d+)", str(props.get("Resolution", "")))
    if not m:
        return [head, "Unknown size"]
    w, h = int(m.group(1)), int(m.group(2))
    return [head, "Vertical" if h > w else "Horizontal" if w > h else "Square"]


def pick_ramp(name, custom=None):
    if custom:
        return custom
    return RAMPS.get(name, RAMPS["slowmo_dip"])


# ---------------------------------------------------------------- Resolve helpers

def R():
    return _env["resolve"]


def _project():
    return R().GetProjectManager().GetCurrentProject()


def _fps(tl):
    try:
        return float(tl.GetSetting("timelineFrameRate"))
    except (TypeError, ValueError):
        return 24.0


def _place(pool, infos):
    """AppendToTimeline with inclusive endFrames on any Resolve version."""
    return resolve_compat.append(_project(), pool, infos)


def _unique(project, base):
    names = set()
    for i in range(1, (project.GetTimelineCount() or 0) + 1):
        names.add(project.GetTimelineByIndex(i).GetName())
    n, name = 1, base
    while name in names:
        n += 1
        name = "%s %d" % (base, n)
    return name


def _path(item):
    mpi = item.GetMediaPoolItem()
    return (mpi.GetClipProperty("File Path") if mpi else "") or ""


def _src_start(item):
    try:
        v = item.GetSourceStartFrame()
        if v is not None:
            return int(v)
    except Exception:
        pass
    return int(item.GetLeftOffset() or 0)


def _video_items(tl, track=1):
    return sorted(tl.GetItemListInTrack("video", track) or [], key=lambda i: i.GetStart())


def _need_tl():
    project = _project()
    tl = project.GetCurrentTimeline() if project else None
    if not tl:
        raise RuntimeError("Open a timeline first")
    return project, tl


def _ffmpeg_text(cmd):
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "")])  # Resolve's PATH is minimal
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NOWIN,
                           universal_newlines=True, errors="replace", env=env)
    except FileNotFoundError:
        return 127, "ffmpeg not found - install it (brew install ffmpeg)"
    return p.returncode, p.stdout


# ---------------------------------------------------------------- tools

def tool_beats(v):
    sys.path.insert(0, HERE)
    from kinetic_audio import analyze
    project, tl = _need_tl()
    fps = _fps(tl)
    best = None
    for t in range(1, (tl.GetTrackCount("audio") or 0) + 1):
        for it in tl.GetItemListInTrack("audio", t) or []:
            if _path(it) and (best is None or it.GetDuration() > best.GetDuration()):
                best = it
    if best is None:
        raise RuntimeError("No audio clip with a file on the timeline")
    a = analyze(_path(best), bpm=float(v["bpm"]) if v.get("bpm") else None)
    left = (best.GetLeftOffset() or 0) / fps
    start, end = best.GetStart(), best.GetEnd()
    if v.get("clear") == "yes":
        tl.DeleteMarkersByColor("Blue")
        tl.DeleteMarkersByColor("Red")
        tl.DeleteMarkersByColor("Yellow")
    n = 0
    colors = {"bar": "Red", "beat": "Blue", "hit": "Yellow"}
    for sec, kind in beat_picks(a["beats"], a["onsets"], int(v.get("every") or 1), v.get("onsets") == "yes"):
        frame = start + int(round((sec - left) * fps))
        if start <= frame < end and tl.AddMarker(frame, colors[kind], kind, "%.2fs" % sec, 1):
            n += 1
    return "Added %d markers at %.1f BPM (red = bar, blue = beat, yellow = extra hit)" % (n, a["bpm"])


def tool_silence(v):
    project, tl = _need_tl()
    pool = project.GetMediaPool()
    fps = _fps(tl)
    thresh, mind = v.get("db") or "-35", float(v.get("min") or 0.4)
    segs = []
    for it in _video_items(tl):
        mpi, path = it.GetMediaPoolItem(), _path(it)
        if not mpi or not path:
            continue
        cfps = float(mpi.GetClipProperty("FPS") or fps)
        lo = _src_start(it) / cfps
        hi = lo + it.GetDuration() / fps
        _, log = _ffmpeg_text(["ffmpeg", "-nostats", "-i", path, "-vn", "-af",
                               "silencedetect=n=%sdB:d=%s" % (thresh, mind), "-f", "null", "-"])
        for a, b in keep_ranges(lo, hi, silence_ranges(log), float(v.get("pad") or 0.08)):
            segs.append({"mediaPoolItem": mpi, "startFrame": int(round(a * cfps)),
                         "endFrame": max(int(round(a * cfps)) + 1, int(round(b * cfps)) - 1)})
    if not segs:
        raise RuntimeError("Nothing to keep (or ffmpeg is not on PATH)")
    new = pool.CreateEmptyTimeline(_unique(project, tl.GetName() + " no silence"))
    project.SetCurrentTimeline(new)
    if not _place(pool, segs):
        raise RuntimeError("Could not append the trimmed clips")
    return "Built '%s' from %d speech segments (original untouched)" % (new.GetName(), len(segs))


def tool_social(v):
    project, tl = _need_tl()
    outdir = v.get("out") or os.path.join(HERE, "out", "social")
    os.makedirs(outdir, exist_ok=True)
    wanted = [k for k in SOCIAL if v.get(k, "yes") != "no"]
    base = tl.GetName()
    done = []
    for k in wanted:
        label, w, h = SOCIAL[k]
        dup = tl.DuplicateTimeline("%s %dx%d" % (base, w, h))
        if not dup:
            continue
        for key, val in (("useCustomSettings", "1"), ("timelineResolutionWidth", str(w)),
                         ("timelineResolutionHeight", str(h)), ("timelineOutputResolutionWidth", str(w)),
                         ("timelineOutputResolutionHeight", str(h))):
            dup.SetSetting(key, val)
        project.SetCurrentTimeline(dup)
        project.SetRenderSettings({"SelectAllFrames": True, "TargetDir": os.path.abspath(outdir),
                                   "CustomName": "%s_%dx%d" % (base, w, h), "FormatWidth": w, "FormatHeight": h})
        job = project.AddRenderJob()
        if job:
            done.append(job)
    project.SetCurrentTimeline(tl)
    if v.get("start") == "yes" and done:
        project.StartRendering(done)
    return "Queued %d render jobs (%s) -> %s" % (len(done), ", ".join(SOCIAL[k][0] for k in wanted), outdir)


def _frames_of(c):
    try:
        return int(float(c.GetClipProperty("Frames") or 0))
    except (TypeError, ValueError):
        return 0


def tool_shuffle(v):
    project, tl = _need_tl()
    pool = project.GetMediaPool()
    rng = random.Random(int(v["seed"]) if v.get("seed") else None)
    sel = pool.GetSelectedClips() if callable(getattr(pool, "GetSelectedClips", None)) else None
    cands = sel or _pool_clips(pool.GetCurrentFolder(), [])  # selected clips, else this bin and its sub-bins
    pool_clips = [c for c in cands
                  if "Video" in (c.GetClipProperty("Type") or "") and "Timeline" not in (c.GetClipProperty("Type") or "")
                  and _frames_of(c) > 1]
    if not pool_clips:
        raise RuntimeError("No video clips: select clips in the Media Pool (or open a bin that has some)")
    items = _video_items(tl)
    if not items:
        raise RuntimeError("Nothing on video track 1")
    segs = []
    for it in items:
        dur = max(1, int(it.GetDuration()))
        ok = [c for c in pool_clips if _frames_of(c) > dur + 1] or pool_clips
        c = rng.choice(ok)
        total = _frames_of(c)
        d = min(dur, total)
        a = rng.randrange(0, max(1, total - d))
        segs.append({"mediaPoolItem": c, "startFrame": a, "endFrame": a + d - 1, "mediaType": 1,
                     "trackIndex": 1, "recordFrame": it.GetStart()})
    new = pool.CreateEmptyTimeline(_unique(project, tl.GetName() + " shuffle"))
    if not new:
        raise RuntimeError("Could not create the new timeline")
    project.SetCurrentTimeline(new)
    shift = new.GetStartFrame() - tl.GetStartFrame()
    for sg in segs:
        sg["recordFrame"] += shift
    placed = _place(pool, segs)
    got = new.GetItemListInTrack("video", 1) or []
    if len(got) < len(segs):  # retry the clips Resolve skipped, one by one
        have = {g.GetStart() for g in got}
        for sg in segs:
            if sg["recordFrame"] not in have:
                try:
                    _place(pool, [sg])
                except Exception:
                    pass
        got = new.GetItemListInTrack("video", 1) or []
    if not got:
        try:
            pool.DeleteTimelines([new])
        except Exception:
            pass
        raise RuntimeError("Resolve refused every clip (append returned %r)" % (placed,))
    return "Built '%s': %d of %d cuts, same lengths, new footage" % (new.GetName(), len(got), len(segs))


def tool_fillgaps(v):
    """Close gaps on video track 1 by stretching neighbouring clips into them (uses their spare source
    footage, so nothing is slowed down). Builds a new timeline; the original is untouched."""
    project, tl = _need_tl()
    pool = project.GetMediaPool()
    mode = (v.get("mode") or "previous").lower()
    maxgap = int(float(v.get("max") or 0)) or 10 ** 9
    items = _video_items(tl)
    if not items:
        raise RuntimeError("Nothing on video track 1")
    plan = []
    for it in items:
        mpi = it.GetMediaPoolItem() if callable(getattr(it, "GetMediaPoolItem", None)) else None
        total = _frames_of(mpi) if mpi else 0
        a = _src_start(it)
        dur = int(it.GetDuration())
        plan.append({"mpi": mpi, "a": a, "b": a + dur - 1, "total": total, "rec": it.GetStart(), "dur": dur})
    filled = skipped = 0
    for i in range(len(plan) - 1):
        cur, nxt = plan[i], plan[i + 1]
        gap = nxt["rec"] - (cur["rec"] + cur["dur"])
        if gap <= 0 or gap > maxgap:
            continue
        # frames each side can grow: after-handle of the earlier clip, before-handle of the later one
        fwd = max(0, cur["total"] - 1 - cur["b"]) if cur["mpi"] else 0
        back = max(0, nxt["a"]) if nxt["mpi"] else 0
        if mode == "next":
            want_fwd = 0
        elif mode == "split":
            want_fwd = gap // 2
        else:
            want_fwd = gap
        use_fwd = min(want_fwd, fwd)
        use_back = min(gap - use_fwd, back)
        if use_fwd < gap - use_back:  # still short: let the earlier clip take what it can
            use_fwd = min(gap - use_back, fwd)
        if use_fwd + use_back < gap:
            skipped += 1
            continue
        cur["b"] += use_fwd
        cur["dur"] += use_fwd
        nxt["a"] -= use_back
        nxt["rec"] -= use_back
        nxt["dur"] += use_back
        filled += 1
    segs = [{"mediaPoolItem": c["mpi"], "startFrame": c["a"], "endFrame": c["b"], "mediaType": 1, "trackIndex": 1,
             "recordFrame": c["rec"]} for c in plan if c["mpi"]]
    new = pool.CreateEmptyTimeline(_unique(project, tl.GetName() + " filled"))
    if not new:
        raise RuntimeError("Could not create the new timeline")
    project.SetCurrentTimeline(new)
    shift = new.GetStartFrame() - tl.GetStartFrame()
    for sg in segs:
        sg["recordFrame"] += shift
    _place(pool, segs)
    got = new.GetItemListInTrack("video", 1) or []
    if len(got) < len(segs):
        have = {g.GetStart() for g in got}
        for sg in segs:
            if sg["recordFrame"] not in have:
                try:
                    _place(pool, [sg])
                except Exception:
                    pass
        got = new.GetItemListInTrack("video", 1) or []
    if not got:
        raise RuntimeError("Resolve placed no clips in the new timeline")
    return "Filled %d gap(s), %d too big for the spare footage, %d of %d clips placed in '%s'" % (
        filled, skipped, len(got), len(segs), new.GetName())


def _mmss(text):
    text = (text or "").strip()
    if not text:
        return None
    if ":" in text:
        m, sec = text.split(":", 1)
        return int(m) * 60 + float(sec)
    return float(text)


def _clip_pool(pool, paths):
    items = pool.ImportMedia(paths) or []
    return [c for c in items if _frames_of(c) > 1]


def _find_bin(folder, name):
    for sub in folder.GetSubFolderList() or []:
        if (sub.GetName() or "").lower() == name.lower():
            return sub
        hit = _find_bin(sub, name)
        if hit:
            return hit
    return None


def _dj_clips(pool, project, spec, slot, folder_default):
    """Clips from: 'selected' / 'bin:Name' (clips you already added in Resolve), file/folder paths, or
    (blank) the template folder, else a media pool bin named like the slot."""
    import kinetic_dropset as ds
    spec = (spec or "").strip()
    low = spec.lower()
    if low in ("selected", "resolve:selected"):
        return [c for c in (pool.GetSelectedClips() or []) if _frames_of(c) > 1]
    if low.startswith("bin:") or low.startswith("resolve:bin:"):
        b = _find_bin(pool.GetRootFolder(), spec.split("bin:", 1)[1].strip())
        if not b:
            raise RuntimeError("No media pool bin called '%s'" % spec.split("bin:", 1)[1])
        return [c for c in _pool_clips(b, []) if _frames_of(c) > 1]
    paths = ds.files_in(spec or folder_default, ds.VIDEO_EXT)
    if paths:
        return _clip_pool(pool, paths)
    b = _find_bin(pool.GetRootFolder(), slot)
    return [c for c in _pool_clips(b, []) if _frames_of(c) > 1] if b else []


def tool_dropset(v):
    """One timeline per song (all songs in templates/dj_drop/song, or the one you name)."""
    import kinetic_dropset as ds
    ds.ensure_template_dirs()
    spec = (v.get("song") or "").strip()
    songs = ds.files_in(os.path.join(ds.TEMPLATE_DIR, "song"), ds.AUDIO_EXT)
    note = ""
    if spec.lower().startswith("auto"):
        pool = _project().GetMediaPool()
        clips = _dj_clips(pool, None, v.get("apartment"), "Apartment", os.path.join(ds.TEMPLATE_DIR, "apartment"))
        paths = [c.GetClipProperty("File Path") for c in clips if c.GetClipProperty("File Path")]
        print("DJ Drop: detecting which song is in %d apartment clips" % len(paths))
        assign = ds.assign_clips(paths, songs)
        counts = {sg: sum(1 for x in assign.values() if x == sg) for sg in songs}
        for sg, n in counts.items():
            print("  %s: %d apartment clips" % (os.path.basename(sg), n))
        top = max(counts, key=lambda k: counts[k])
        if counts[top] == 0:
            raise RuntimeError("No song matched the apartment clips - pick the song by hand")
        songs = [top]
        v = dict(v, _assign=assign)
        note = "(auto-detected from the apartment clips) "
    elif spec and spec.lower() != "all":
        direct = ds.files_in(spec, ds.AUDIO_EXT)
        songs = direct or [x for x in songs if spec.lower() in os.path.basename(x).lower()]
    if not songs:
        raise RuntimeError("No song found: put WAVs in %s" % os.path.join(ds.TEMPLATE_DIR, "song"))
    if "_assign" not in v:
        every = ds.files_in(os.path.join(ds.TEMPLATE_DIR, "song"), ds.AUDIO_EXT)
        if len(every) > 1:
            pool = _project().GetMediaPool()
            clips = (_dj_clips(pool, None, v.get("apartment"), "Apartment", os.path.join(ds.TEMPLATE_DIR, "apartment"))
                     + _dj_clips(pool, None, v.get("stage"), "Stage", os.path.join(ds.TEMPLATE_DIR, "stage")))
            print("DJ Drop: sorting %d clips by the song playing in them" % len(clips))
            v = dict(v, _assign=ds.assign_clips([c.GetClipProperty("File Path") for c in clips
                                                 if c.GetClipProperty("File Path")], every))
    out = []
    for sg in songs:
        w = dict(v)
        w["_song"] = sg
        out.append("[%s] %s%s" % (os.path.basename(sg), note, _dropset_one(w)))
    return "\n".join(out)


def _src_len(dur, fps, cf, connect):
    """Source frames needed to fill `dur` timeline frames. With `connect` we overshoot by 2 frames (the next
    clip overwrites the overlap), so rounding or a frame-rate mismatch can never leave a hole."""
    import math
    return max(1, int(math.ceil(dur * cf / fps)) + (2 if connect else 0))


def _close_gaps(tl, pool, segs):
    items = sorted(tl.GetItemListInTrack("video", 1) or [], key=lambda i: i.GetStart())
    fixed = 0
    for a, b in zip(items, items[1:]):
        gap = b.GetStart() - (a.GetStart() + a.GetDuration())
        if gap <= 0:
            continue
        sg = next((s for s in segs if s["recordFrame"] == a.GetStart()), None)
        if sg:
            try:
                _place(pool, [dict(sg, endFrame=sg["endFrame"] + gap + 2)])
                fixed += 1
            except Exception:
                pass
    left = 0
    items = sorted(tl.GetItemListInTrack("video", 1) or [], key=lambda i: i.GetStart())
    for a, b in zip(items, items[1:]):
        if b.GetStart() > a.GetStart() + a.GetDuration():
            left += 1
    print("DJ Drop: tried to close %d gap(s), %d left" % (fixed, left))


def _dropset_one(v):
    """DJ drop template: apartment clips until the drop, stage clips after, lyrics as markers/titles + SRT."""
    import kinetic_audio
    import kinetic_dropset as ds
    ds.ensure_template_dirs()
    project = _project()
    if not project:
        raise RuntimeError("Open a project first")
    pool = project.GetMediaPool()
    tdir = lambda slot: os.path.join(ds.TEMPLATE_DIR, slot)
    song = v["_song"]
    for slot, key in (("apartment", "apartment"), ("stage", "stage")):
        spec = (v.get(key) or "").strip().lower()
        if not spec and not ds.files_in(os.path.join(ds.TEMPLATE_DIR, slot), ds.VIDEO_EXT) \
                and not _find_bin(_project().GetMediaPool().GetRootFolder(), slot.title()):
            raise RuntimeError("No %s clips: put videos in templates/dj_drop/%s or make a media pool bin named '%s'"
                               % (slot, slot, slot.title()))
    print("DJ Drop: song %s" % os.path.basename(song))
    preset = ds.STYLES.get(v.get("style") or "", {})
    style = (ds.load_style() or {}) if (preset.get("learned") or not preset) else {}
    style = dict(style, **{k: x for k, x in preset.items() if k in ("pre", "post", "lead", "golden")})
    if style:
        print("Using pacing learned from your examples:", style)
    print("DJ Drop: analysing song")
    a = kinetic_audio.analyze(song, bpm=float(v["bpm"]) if v.get("bpm") else None)
    beats = a["beats"]
    drop = _mmss(v.get("drop"))
    how = "typed"
    if drop is None:
        levels, win = ds.loudness(song)
        drop = ds.find_drop(levels, win)
        how = "auto-detected"
        if drop is None:
            raise RuntimeError("Could not find a drop - type its time (e.g. 1:05) in the Drop field")
    pre, post = int(float(v.get("pre") or style.get("pre", 4))), int(float(v.get("post") or style.get("post", 2)))
    lead, tail = float(v.get("lead") or style.get("lead", 12)), float(v.get("after") or 30)
    # build in a fresh timeline so nothing of yours is touched
    new = pool.CreateEmptyTimeline(_unique(project, "DJ Drop - " + os.path.splitext(os.path.basename(song))[0]))
    if not new:
        raise RuntimeError("Could not create the new timeline")
    project.SetCurrentTimeline(new)
    fps = _fps(new)
    gold = (v.get("golden") or "").strip().lower()
    gold = gold.startswith("y") if gold else bool(style.get("golden"))
    rng = random.Random(int(v["seed"]) if v.get("seed") else None)
    t0, cuts, drop_fr = ds.plan_cuts(beats, drop, fps, pre, post, lead, tail, golden=gold, rng=rng)
    print("DJ Drop: importing clips into the media pool (can take a minute)")
    vids = {"apartment": _dj_clips(pool, project, v.get("apartment"), "Apartment", tdir("apartment")),
            "stage": _dj_clips(pool, project, v.get("stage"), "Stage", tdir("stage"))}
    for k, lst in vids.items():
        if not lst:
            raise RuntimeError("No %s clips: add them to templates/dj_drop/%s, a media pool bin named '%s', "
                               "or type selected / bin:Name" % (k, k, k.title()))
    # a mixed "Stage" bin may hold apartment clips: the drop must only use festival footage
    apt = {c.GetClipProperty("File Path") for c in vids["apartment"]}
    apt |= {x for x in ds.files_in(tdir("apartment"), ds.VIDEO_EXT)}
    clean = [c for c in vids["stage"] if c.GetClipProperty("File Path") not in apt]
    if clean:
        vids["stage"] = clean
    assign = v.get("_assign")
    if assign:  # apartment clips only get the song they were recorded with (purple vs white lights)
        mine = [c for c in vids["apartment"] if assign.get(c.GetClipProperty("File Path")) in (song, None)]
        if mine:
            vids["apartment"] = mine
        print("DJ Drop: %d apartment / %d stage clips belong to this song" % (len(vids["apartment"]), len(vids["stage"])))
    connect = (v.get("connect") or "yes").lower().startswith("y")
    deck = {"apartment": [], "stage": []}
    base = new.GetStartFrame()
    segs = []
    aligned = []
    if (v.get("sync") or "yes").lower().startswith("y"):
        print("DJ Drop: syncing %d clips to the song" % sum(len(x) for x in vids.values()))
        senv = ds.song_envelope(song)  # find where each recording sits in the studio song
        for kind, lst in vids.items():
            for c in lst:
                path = c.GetClipProperty("File Path") or ""
                cf = float(c.GetClipProperty("FPS") or fps)
                off, score = ds.align_clip(senv, path) if path else (None, 0.0)
                print("sync %s: %s -> offset %s score %.2f" % (kind, os.path.basename(path),
                      "none" if off is None else "%.2fs" % off, score))
                if off is not None:
                    aligned.append({"kind": kind, "mpi": c, "offset": off, "score": score, "fps": cf,
                                    "secs": _frames_of(c) / cf})
    synced = 0
    for kind, rin, dur in cuts:
        ts, te = t0 + rin / fps, t0 + (rin + dur) / fps
        a_c = ds.pick_synced(aligned, kind, ts, te, rng)
        if a_c:
            sf = int(round((ts - a_c["offset"]) * a_c["fps"]))
            ef = sf + _src_len(dur, fps, a_c["fps"], connect) - 1
            segs.append({"mediaPoolItem": a_c["mpi"], "startFrame": sf, "endFrame": ef, "mediaType": 1,
                         "trackIndex": 1, "recordFrame": base + rin})
            synced += 1
            continue
        if not deck[kind]:
            deck[kind] = vids[kind][:]
            rng.shuffle(deck[kind])
        c = deck[kind].pop()
        total = _frames_of(c)
        cf = float(c.GetClipProperty("FPS") or fps)
        d = min(_src_len(dur, fps, cf, connect), total)
        st = rng.randrange(0, max(1, total - d))
        segs.append({"mediaPoolItem": c, "startFrame": st, "endFrame": st + d - 1, "mediaType": 1, "trackIndex": 1,
                     "recordFrame": base + rin})
    end = cuts[-1][1] + cuts[-1][2]
    songs = pool.ImportMedia([song]) or []
    if songs:
        s_in = int(round(t0 * fps))
        _place(pool, [{"mediaPoolItem": songs[0], "startFrame": s_in, "endFrame": s_in + end - 1,
                                "mediaType": 2, "trackIndex": 1, "recordFrame": base}])
    print("DJ Drop: placing %d clips" % len(segs))
    _place(pool, segs)
    got = new.GetItemListInTrack("video", 1) or []
    if len(got) < len(segs):
        have = {g.GetStart() for g in got}
        for sg in segs:
            if sg["recordFrame"] not in have:
                try:
                    _place(pool, [sg])
                except Exception:
                    pass
        got = new.GetItemListInTrack("video", 1) or []
    if not got:
        raise RuntimeError("Resolve placed no clips in the new timeline")
    if connect:
        _close_gaps(new, pool, segs)
    new.AddMarker(drop_fr, "Red", "DROP", "stage clips start here", 1, "kinetic")
    # lyrics
    note = ""
    lyr = (ds.files_in(v.get("lyrics") or tdir("lyrics"), (".lrc", ".srt", ".txt")) or [None])[0]
    if lyr:
        with open(lyr, encoding="utf-8", errors="replace") as f:
            lines = ds.parse_lyrics(f.read(), beats, drop, int(float(v.get("perline") or 4)))
        out = os.path.join(os.path.dirname(lyr), "timeline_lyrics.srt")
        with open(out, "w", encoding="utf-8") as f:
            f.write(ds.srt(lines, t0, end / fps, fps))
        marked = titled = 0
        for a_, b_, text in lines:
            fr = int(round((a_ - t0) * fps))
            if fr < 0 or fr >= end:
                continue
            if new.AddMarker(fr, "Cyan", text[:60], text, max(1, int(round((b_ - a_) * fps))), "kinetic"):
                marked += 1
            if (v.get("titles") or "yes").lower().startswith("y"):
                try:
                    new.SetCurrentTimecode(new.GetStartTimecode() if fr == 0 else _tc(new, base + fr, fps))
                    it = new.InsertFusionTitleIntoTimeline("Text+")
                    comp = it.GetFusionCompByIndex(1) if it else None
                    tool = comp.FindTool("Template") if comp else None
                    if tool:
                        tool.StyledText = text
                        titled += 1
                except Exception:
                    pass
        note = "; lyrics: %d markers, %d Text+ titles, SRT -> %s" % (marked, titled, out)
    return "Drop %s at %.1fs (%.0f BPM). %d of %d clips placed in '%s' (%d synced to the song)%s" % (
        how, drop, a["bpm"], len(got), len(segs), new.GetName(), synced, note)


def _tc(tl, frame, fps):
    n = int(round(fps))
    f = int(frame)
    return "%02d:%02d:%02d:%02d" % (f // (n * 3600), f // (n * 60) % 60, f // n % 60, f % n)


def tool_organize(v):
    project = _project()
    if not project:
        raise RuntimeError("Open a project first")
    pool = project.GetMediaPool()
    root = pool.GetCurrentFolder()
    mode = v.get("mode") or "type+orientation"
    folders, groups = {}, {}
    for c in root.GetClipList() or []:
        props = c.GetClipProperty() or {}
        if "Timeline" in (props.get("Type") or ""):
            continue
        groups.setdefault(tuple(bin_path(props, mode)), []).append(c)
    moved = 0
    for path, clips in sorted(groups.items()):
        parent = root
        for i in range(len(path)):
            key = path[:i + 1]
            if key not in folders:
                folders[key] = pool.AddSubFolder(parent, path[i]) or parent
            parent = folders[key]
        if v.get("rename") and path[0] == "Video":
            for n, c in enumerate(sorted(clips, key=lambda x: x.GetName()), 1):
                c.SetClipProperty("Clip Name", "%s_%03d" % (v["rename"], n))
        if pool.MoveClips(clips, parent):
            moved += len(clips)
    pool.SetCurrentFolder(root)
    return "Sorted %d clips into %d bins" % (moved, len(folders))


def _pool_clips(folder, out):
    out += folder.GetClipList() or []
    for sub in folder.GetSubFolderList() or []:
        _pool_clips(sub, out)
    return out


def tool_proxy(v):
    project = _project()
    if not project:
        raise RuntimeError("Open a project first")
    pool = project.GetMediaPool()
    outdir = v.get("out") or os.path.join(HERE, "out", "proxies")
    os.makedirs(outdir, exist_ok=True)
    width = int(v.get("width") or 960)
    h264 = (v.get("codec") or "prores") == "h264"
    clips = pool.GetSelectedClips() if callable(getattr(pool, "GetSelectedClips", None)) else None
    clips = clips or _pool_clips(pool.GetCurrentFolder(), [])  # selected clips, else this bin and its sub-bins
    made = linked = skipped = 0
    first_err = ""
    for c in clips:
        props = c.GetClipProperty() or {}
        src = props.get("File Path") or ""
        if "Video" not in (props.get("Type") or "") or not os.path.isfile(src):
            continue
        dst = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ("_proxy.mp4" if h264 else "_proxy.mov"))
        if not os.path.isfile(dst):
            codec = (["-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
                     if h264 else ["-c:v", "prores_ks", "-profile:v", "0", "-c:a", "pcm_s16le"])
            rc, log = _ffmpeg_text(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", "scale=%d:-2" % width,
                                    "-map", "0:v:0", "-map", "0:a?"] + codec + [dst])
            if rc != 0:
                skipped += 1
                first_err = first_err or log.strip()[-200:]
                print("Proxy failed for %s: %s" % (src, log.strip()[-300:]))
                if os.path.isfile(dst):
                    os.remove(dst)
                continue
            made += 1
        if c.LinkProxyMedia(dst):
            linked += 1
        else:
            print("LinkProxyMedia refused %s (needs the same frame rate and aspect ratio as the original)" % dst)
    msg = "Proxies made: %d, linked: %d, failed: %d  (switch Playback > Proxy Mode to use them)" % (made, linked, skipped)
    return msg + (" | " + first_err if first_err else "")


def _start_tc(mpi, fallback_fps):
    """Source start timecode of a clip in seconds (e.g. DJI clips start at 12:23:00:00, not 0)."""
    try:
        tc = str(mpi.GetClipProperty("Start TC") or "")
        cfps = float(mpi.GetClipProperty("FPS") or fallback_fps)
        h, m, s, f = [int(x) for x in re.split(r"[:;]", tc)]
        n = int(round(cfps))
        frames = ((h * 3600 + m * 60 + s) * n) + f
        num, den = {24: (1001, 24000), 30: (1001, 30000), 60: (1001, 60000)}.get(n, (1, n)) if abs(cfps - n) > 0.01 else (1, n)
        return frames * num / float(den)
    except Exception:
        return 0.0


def tool_ramp(v):
    sys.path.insert(0, HERE)
    from kinetic_timeline import Clip, Source, Timeline, source_frames
    from kinetic_export import to_fcpxml
    project, tl = _need_tl()
    pool = project.GetMediaPool()
    fps = _fps(tl)
    keys = pick_ramp(v.get("curve") or "slowmo_dip")
    ease, mode = v.get("ease") or "ease_in_out", v.get("mode") or "marked"
    every = max(1, int(v.get("every") or 3))
    color = (v.get("color") or "Rose").lower()
    base = tl.GetStartFrame()
    sources, index, clips = [], {}, []
    items = _video_items(tl)
    for n, it in enumerate(items):
        mpi, path = it.GetMediaPoolItem(), _path(it)
        if not mpi or not path:
            continue
        total = int(mpi.GetClipProperty("Frames") or 0)
        if path not in index:
            index[path] = len(sources)
            res = str(mpi.GetClipProperty("Resolution") or "0x0").split("x")
            sources.append(Source(path, total / fps, os.path.basename(path), 0.0, int(res[0]), int(res[1]),
                                  _start_tc(mpi, fps)))
        dur, s_in = it.GetDuration(), _src_start(it)
        marked = any((m.get("color") or "").lower() == color for m in (it.GetMarkers() or {}).values())
        ramp = mode == "all" or (mode == "nth" and n % every == every - 1) or (mode == "marked" and marked)
        clip = Clip(index[path], s_in, dur, it.GetStart() - base, dur)
        if ramp:
            sd = source_frames(keys, ease, dur)
            if sd <= total:
                clip.src_dur, clip.src_in = sd, max(0, min(s_in, total - sd))
                clip.speed_keys, clip.ease = keys, ease
                clip.motion_blur = v.get("blur", "yes") == "yes"
                clip.tag = "ramp"
        clips.append(clip)
    if not clips:
        raise RuntimeError("No usable clips on video track 1")
    ramped = sum(1 for c in clips if c.speed_keys)
    if not ramped:
        raise RuntimeError("No clips matched (mode '%s'; mark clips with a %s marker or pick 'every Nth')" % (mode, color))
    w, h = int(tl.GetSetting("timelineResolutionWidth") or 1920), int(tl.GetSetting("timelineResolutionHeight") or 1080)
    model = Timeline(fps, w, h, "ramp", 0.0, max(c.rec_out for c in clips), sources, clips, [], {}, 0.0, 0.0, [])
    name = _unique(project, tl.GetName() + " ramped")
    outdir = os.path.join(HERE, "out", "ramp")
    os.makedirs(outdir, exist_ok=True)
    new = None
    for level in (2, 1, 0):
        path = os.path.join(outdir, "ramp_L%d.fcpxml" % level)
        with open(path, "w", encoding="utf-8") as f:
            f.write(to_fcpxml(model, name, level))
        new = pool.ImportTimelineFromFile(path, {"timelineName": name})
        if new:
            break
    if not new:
        raise RuntimeError("Resolve rejected the ramped timeline")
    project.SetCurrentTimeline(new)
    return "Built '%s' with %d speed ramps (%s, %s)" % (name, ramped, v.get("curve") or "slowmo_dip", ease)


# name -> (window title, [(key, label, default)], function)
TOOLS = {
    "beats": ("Beat Markers", [("every", "Mark every Nth beat", "1"), ("onsets", "Also mark extra hits (yes/no)", "no"),
                               ("clear", "Clear old beat markers first (yes/no)", "yes"),
                               ("bpm", "BPM (blank = detect)", "")], tool_beats),
    "silence": ("Silence Remover", [("db", "Silence threshold dB", "-35"), ("min", "Shortest silence to cut (sec)", "0.4"),
                                    ("pad", "Air to keep around speech (sec)", "0.08")], tool_silence),
    "social": ("Social Export Pack", [("out", "Output folder", ""), ("ig_post", "Instagram post 1080x1350 (yes/no)", "yes"),
                                      ("reel", "Reel/TikTok 1080x1920 (yes/no)", "yes"), ("square", "Square 1080x1080 (yes/no)", "yes"),
                                      ("wide", "YouTube 1920x1080 (yes/no)", "yes"), ("start", "Start rendering now (yes/no)", "no")],
               tool_social),
    "shuffle": ("Clip Shuffler", [("seed", "Seed (blank = random)", "")], tool_shuffle),
    "fillgaps": ("Gap Filler", [("mode", "Extend: previous / next / split", "previous"),
                                ("max", "Biggest gap to fill, frames (blank = any)", "")], tool_fillgaps),
    "dropset": ("DJ Drop Template", [("song", "Song: file, name part, or blank/all = every song in templates/dj_drop/song", ""),
                                     ("apartment", "Apartment clips: blank = folder or bin 'Apartment'; or selected / bin:Name / path", ""),
                                     ("stage", "Stage clips: blank = folder or bin 'Stage'; or selected / bin:Name / path", ""),
                                     ("lyrics", "Lyrics .lrc/.srt/.txt (blank = templates/dj_drop/lyrics)", ""),
                                     ("drop", "Drop time, e.g. 1:05 (blank = auto-detect)", ""),
                                     ("lead", "Seconds of apartment before the drop (blank = learned)", ""),
                                     ("after", "Seconds after the drop", "30"),
                                     ("pre", "Beats per cut before drop (blank = learned)", ""), ("post", "Beats per cut after drop (blank = learned)", ""),
                                     ("perline", "Plain .txt lyrics: beats per line", "4"),
                                     ("golden", "Golden-ratio stage phrasing yes/no (blank = style)", ""),
                                     ("connect", "Fully connect clips, no gaps (yes/no)", "yes"),
                                     ("sync", "Match each clip's recorded audio to the song (yes/no)", "yes"),
                                     ("titles", "Add Text+ titles too (yes/no)", "yes"), ("seed", "Seed (blank = random)", "")],
                    tool_dropset),
    "organize": ("Media Organizer", [("mode", "Sort: type+orientation / type+length / type+date", "type+orientation"),
                                     ("rename", "Rename video clips with prefix (blank = no)", "")], tool_organize),
    "proxy": ("Proxy Batch", [("out", "Proxy folder", ""), ("width", "Proxy width", "960"),
                              ("codec", "Codec: prores / h264", "prores")], tool_proxy),
    "ramp": ("Speed Ramp Applier", [("mode", "Apply to: marked / nth / all", "marked"),
                                    ("color", "Marker colour for 'marked'", "Rose"), ("every", "Every Nth clip for 'nth'", "3"),
                                    ("curve", "Curve: " + " / ".join(RAMPS), "slowmo_dip"),
                                    ("ease", "Ease: linear / ease_in / ease_out / ease_in_out / expo", "ease_in_out"),
                                    ("blur", "Motion blur flag (yes/no)", "yes")], tool_ramp),
}

CSS = """
QWidget { background-color: #120a1c; color: #c9a7f5; font-family: Segoe UI; font-size: 12px; }
QLabel#title { color: #c084fc; font-size: 20px; font-weight: 900; }
QLineEdit { background-color: #1b1129; border: 1px solid #3b2457; border-radius: 8px; padding: 5px 8px; color: #e9d5ff; }
QComboBox { background-color: #1b1129; border: 1px solid #3b2457; border-radius: 8px; padding: 4px 8px; color: #e9d5ff; }
QComboBox QAbstractItemView { background-color: #1b1129; color: #e9d5ff; selection-background-color: #3b2457; }
QPushButton { background-color: #1b1129; border: 1px solid #a855f7; border-radius: 10px; padding: 9px; color: #e9d5ff; font-weight: bold; }
"""


def _load():
    try:
        with open(CFG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


MARKER_COLORS = ["Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia", "Rose", "Lavender", "Sky",
                 "Mint", "Lemon", "Sand", "Cocoa", "Cream"]
TRACKS = ("1", "2", "3", "4")
BPMS = ("auto", "90", "100", "120", "128", "140", "150", "174")
LENGTHS = ("0.5", "1", "1.5", "2", "3", "1 beat", "2 beats", "4 beats", "1 bar", "2 bars")

# Dropdown choices per tool field. A list is a fixed dropdown; a tuple is a dropdown you can also type into.
# An item's value is its text before " (" (so "freeze (classic)" gives "freeze"); "(detect)" style items give "".
# Fields not listed here get yes/no or "Name: a / b / c" dropdowns automatically, or stay as text boxes.
TOOL_CHOICES = {
    "beats": {"every": ("1", "2", "4", "8"), "bpm": ("(detect)", "90", "100", "120", "128", "140", "150", "174")},
    "silence": {"db": ("-30", "-35", "-40", "-45", "-50"), "min": ("0.25", "0.4", "0.6", "1"),
                "pad": ("0.05", "0.08", "0.15", "0.25")},
    "fillgaps": {"max": ("(any)", "5", "10", "25", "50")},
    "dropset": {"drop": ("(auto-detect)",), "lead": ("(learned)", "2", "4", "8"), "after": ("15", "30", "45", "60"),
                "pre": ("(learned)", "1", "2", "4"), "post": ("(learned)", "0.5", "1", "2"), "perline": ("2", "4", "8"),
                "golden": ["(style default)", "yes", "no"], "seed": ("(random)",)},
    "shuffle": {"seed": ("(random)",)},
    "proxy": {"width": ("960", "1280", "1920")},
    "ramp": {"color": MARKER_COLORS, "every": ("2", "3", "4", "6")},
}


def choice_value(text):
    """The value a dropdown item stands for: "freeze (classic)" -> "freeze", "(detect)" -> ""."""
    t = (text or "").strip()
    if t.startswith("("):
        return ""
    return t.split(" (")[0].strip() if " (" in t else t


def _short_label(label):
    """Label for a fixed dropdown: drop the typed-options hint ("Lines (1 / 2)" -> "Lines")."""
    label = label.split(":")[0].replace("(yes/no)", "").replace("yes/no", "")
    if label.rstrip().endswith(")") and " / " in label[label.rfind("("):]:
        label = label[:label.rfind("(")]
    return " ".join(label.split())


def field_choices(key, label, default, explicit=None):
    """(items, editable, short label) for a form field, or None for a plain text box."""
    if explicit is not None:
        if isinstance(explicit, list):
            label = _short_label(label)
        return list(explicit), isinstance(explicit, tuple), label
    if "yes/no" in label.lower():
        return ["yes", "no"], False, _short_label(label)
    if ":" in label:
        head, tail = label.split(":", 1)
        toks = [t.strip() for t in tail.split(" / ")]
        vals = [choice_value(t) for t in toks]
        if len(toks) > 1 and all(vals) and default in vals and \
                not any(" or " in t or "N" in t.split() for t in toks):
            return toks, False, head.strip()
        if "N beats / N bars" in tail:
            return list(LENGTHS), True, label
    if key == "track":
        return list(TRACKS), True, label
    if key == "bpm":
        return list(BPMS), True, label
    return None


def guard_dispatch(disp):
    """Resolve's UI event queue can hand a window's RunLoop events from other script windows (one left open, or
    already closed), and its Dispatch raises KeyError 'On' for a window it doesn't own. Skip those events."""
    orig = disp.Dispatch

    def dispatch(ev):
        try:
            if ev and "window" in ev and ev["window"] not in disp._data:
                return None
        except Exception:
            pass
        return orig(ev)

    disp.__dict__["Dispatch"] = dispatch
    return disp


def _field_rows(ui, fields, saved, cols=2, prefix="f_", choices=None, combos=None):
    """Compact form: label above field in a cell, `cols` cells per row, so the window stays short. Fields with
    choices become dropdowns; their ids go in `combos` ({id: (items, editable, value)}) for _fill_combos."""
    cells = []
    for k, label, default in fields:
        wid = prefix + k
        ch = field_choices(k, label, default, (choices or {}).get(k))
        value = saved.get(k, default)
        if ch and combos is not None:
            items, editable, label = ch
            combos[wid] = (items, editable, value, default)
            box = ui.ComboBox({"ID": wid, "Editable": editable, "Weight": 0, "MaximumSize": [4000, 26]})
        else:
            box = ui.LineEdit({"ID": wid, "Text": value, "Weight": 0, "MaximumSize": [4000, 26]})
        cells.append(ui.VGroup({"Spacing": 0, "Weight": 1}, [
            ui.Label({"Text": label, "Weight": 0, "MaximumSize": [4000, 18]}), box]))
    return [ui.HGroup({"Spacing": 8, "Weight": 0}, cells[i:i + cols]) for i in range(0, len(cells), cols)]


def _fill_combos(items, combos):
    """Fill the dropdowns and select the saved value (typed in when it isn't one of the items)."""
    for wid, (opts, editable, value, default) in combos.items():
        box = items[wid]
        box.AddItems(opts)
        vals = [choice_value(o) for o in opts]
        if value in vals:
            box.CurrentIndex = vals.index(value)
        elif editable:
            box.CurrentText = value
        else:
            box.CurrentIndex = vals.index(default) if default in vals else 0


def _field_value(items, wid, combos):
    if wid in combos:
        return choice_value(items[wid].CurrentText)
    return items[wid].Text.strip()


def _run_dropset_ui():
    import kinetic_dropset as ds
    ds.ensure_template_dirs()
    saved = _load().get("dropset", {})
    songs = ds.files_in(os.path.join(ds.TEMPLATE_DIR, "song"), ds.AUDIO_EXT)
    song_opts = ["Auto-detect from apartment clips", "All songs (one timeline each)"] + [os.path.basename(x) for x in songs]
    style_opts = list(ds.STYLES)
    ui = _env["fusion"].UIManager
    disp = guard_dispatch(_env["bmd"].UIDispatcher(ui))
    fields = [f for f in TOOLS["dropset"][1] if f[0] not in ("song",)]
    combos = {}
    rows = _field_rows(ui, fields, saved, choices=TOOL_CHOICES.get("dropset"), combos=combos)
    win = disp.AddWindow({"ID": "kt_dropset", "WindowTitle": "KINETIC - DJ Drop Template", "StyleSheet": CSS,
                          "Geometry": [200, 60, 760, 300 + 25 * len(fields)]}, [
        ui.VGroup({"Spacing": 4}, [ui.Label({"ObjectName": "title", "Text": "DJ DROP TEMPLATE", "Weight": 0}),
                                   ui.HGroup({"Spacing": 8, "Weight": 0}, [
                                       ui.VGroup({"Spacing": 0}, [ui.Label({"Text": "Style", "Weight": 0}), ui.ComboBox({"ID": "style", "Weight": 0})]),
                                       ui.VGroup({"Spacing": 0}, [ui.Label({"Text": "Song", "Weight": 0}), ui.ComboBox({"ID": "song", "Weight": 0})])]),
                                   ui.Label({"ID": "about", "Text": "", "Weight": 0})] + rows + [
            ui.Button({"ID": "go", "Text": "BUILD", "Weight": 0}),
            ui.Label({"ID": "status", "Text": "", "WordWrap": True, "Weight": 1})])])
    items = win.GetItems()
    _fill_combos(items, combos)
    items["style"].AddItems(style_opts)
    items["song"].AddItems(song_opts)
    items["style"].CurrentIndex = min(len(style_opts) - 1, int(saved.get("_style", 0)))
    items["song"].CurrentIndex = min(len(song_opts) - 1, int(saved.get("_song", 0)))

    def about(ev=None):
        items["about"].Text = ds.STYLES[style_opts[items["style"].CurrentIndex]]["about"]

    def go(ev):
        vals = {k: _field_value(items, "f_" + k, combos) for k, _, _ in fields}
        si, ci = items["style"].CurrentIndex, items["song"].CurrentIndex
        vals["style"] = style_opts[si]
        vals["song"] = "auto" if ci == 0 else "all" if ci == 1 else songs[ci - 2]
        data = _load()
        data["dropset"] = dict(vals, _style=si, _song=ci)
        with open(CFG, "w", encoding="utf-8") as f:
            json.dump(data, f)
        items["status"].Text = "Working... (watch Workspace > Console)"
        try:
            items["status"].Text = tool_dropset(vals)
        except Exception as e:
            items["status"].Text = "Error: %s" % e
        print(items["status"].Text)

    win.On.go.Clicked = go
    win.On.style.CurrentIndexChanged = about
    win.On["kt_dropset"].Close = lambda ev: disp.ExitLoop()
    about()
    win.Show()
    disp.RunLoop()
    win.Hide()


def run(key):
    if key == "dropset":
        return _run_dropset_ui()
    title, fields, fn = TOOLS[key]
    saved = _load().get(key, {})
    ui = _env["fusion"].UIManager
    disp = guard_dispatch(_env["bmd"].UIDispatcher(ui))
    combos = {}
    rows = _field_rows(ui, fields, saved, choices=TOOL_CHOICES.get(key), combos=combos)
    win = disp.AddWindow({"ID": "kt_" + key, "WindowTitle": "KINETIC - " + title, "StyleSheet": CSS,
                          "Geometry": [200, 100, 700, 160 + 30 * len(fields)]}, [
        ui.VGroup({"Spacing": 4}, [ui.Label({"ObjectName": "title", "Text": title.upper(), "Weight": 0})] + rows + [
            ui.Button({"ID": "go", "Text": "RUN", "Weight": 0}),
            ui.Label({"ID": "status", "Text": "", "WordWrap": True, "Weight": 1})])])
    items = win.GetItems()
    _fill_combos(items, combos)

    def go(ev):
        vals = {k: _field_value(items, "f_" + k, combos) for k, _, _ in fields}
        data = _load()
        data[key] = vals
        with open(CFG, "w", encoding="utf-8") as f:
            json.dump(data, f)
        items["status"].Text = "Working..."
        try:
            items["status"].Text = fn(vals)
        except Exception as e:  # shown to the user instead of a silent failure
            items["status"].Text = "Error: %s" % e
        print(items["status"].Text)

    win.On.go.Clicked = go
    win.On["kt_" + key].Close = lambda ev: disp.ExitLoop()
    win.Show()
    disp.RunLoop()
    win.Hide()


def scripts_dir():
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "Blackmagic Design", "DaVinci Resolve",
                            "Fusion", "Scripts", "Edit")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", home), "Blackmagic Design", "DaVinci Resolve", "Support",
                            "Fusion", "Scripts", "Edit")
    return os.path.join(home, ".local", "share", "DaVinciResolve", "Fusion", "Scripts", "Edit")


def install():
    import shutil
    dest = scripts_dir()
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(os.path.expanduser("~"), ".kinetic_repo"), "w", encoding="utf-8") as f:
        f.write(HERE)
    shutil.copyfile(os.path.join(HERE, "Kinetic Edit.py"), os.path.join(dest, "Kinetic Edit.py"))
    for key, (title, _, _) in TOOLS.items():
        code = ('import sys\nsys.path.insert(0, r"%s")\nimport kinetic_tools as kt\n'
                'kt.env(resolve, fusion, bmd)  # noqa: F821\nkt.run("%s")\n') % (HERE, key)
        with open(os.path.join(dest, "Kinetic - %s.py" % title), "w", encoding="utf-8") as f:
            f.write(code)
    with open(os.path.join(dest, "Kinetic - Social Suite.py"), "w", encoding="utf-8") as f:
        f.write('import sys\nsys.path.insert(0, r"%s")\nimport kinetic_tools as kt\n'
                'kt.env(resolve, fusion, bmd)  # noqa: F821\nimport kinetic_social\nkinetic_social.run_suite()\n' % HERE)
    print("Installed the hub + %d tools + the Social Suite into %s" % (len(TOOLS), dest))


if __name__ == "__main__":
    if sys.argv[1:] == ["install"]:
        install()
    else:
        print(__doc__)

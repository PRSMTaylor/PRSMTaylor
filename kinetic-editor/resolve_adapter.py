"""DaVinci Resolve adapter.

Run from Resolve:  Workspace > Scripts > (copy this file + kinetic_*.py into the Scripts folder),
or externally with Resolve running and scripting enabled (Preferences > General > External scripting).

  python resolve_adapter.py kinetic_edit.json [kinetic_edit.fcpxml]

Strategy: import the FCPXML (carries cuts, stutters, speed ramps with easing) and then use the
Resolve API for what FCPXML cannot carry: SFX/FX markers, per-clip punch zoom, LUT, letterbox crop,
motion estimation settings. Film grain / flash / invert / shake have no scripting API in Resolve:
the markers tell you where to drop Fusion/OFX effects (or use ae_kinetic_overlay.jsx).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kinetic_timeline import Timeline  # noqa: E402
from kinetic_lut import FX_LUT_KINDS, lut_for  # noqa: E402
import resolve_compat as rc  # noqa: E402

MARKER_COLORS = {"impact": "Red", "hit": "Red", "riser": "Yellow", "glitch": "Purple",
                 "whoosh": "Cyan", "gear": "Green"}


def get_resolve():
    try:
        return resolve  # noqa: F821  (injected when run inside Resolve)
    except NameError:
        import DaVinciResolveScript as dvr  # type: ignore
        return dvr.scriptapp("Resolve")


def add_song(project, pool, timeline, audio, start):
    """Put the song on the first free audio track at the timeline start."""
    if not audio or not os.path.isfile(audio):
        return False
    items = pool.ImportMedia([os.path.abspath(audio)])
    if not items:
        return False
    tracks = timeline.GetTrackCount("audio") or 1
    track = _ensure_audio_tracks(timeline, tracks + 1)
    ok = pool.AppendToTimeline([{"mediaPoolItem": items[0], "mediaType": 2, "trackIndex": track,
                                 "recordFrame": start, "startFrame": 0}])
    if not ok:
        ok = pool.AppendToTimeline([{"mediaPoolItem": items[0], "mediaType": 2, "recordFrame": start}])
    return bool(ok)


def _ensure_audio_tracks(timeline, n):
    while (timeline.GetTrackCount("audio") or 0) < n:
        if not timeline.AddTrack("audio", "stereo"):
            break
    return timeline.GetTrackCount("audio") or 0


def add_sfx(timeline, pool, tl, start, bed=None):
    """Drop the pre-mixed SFX bed (sfx_bed.wav) on its own audio track at the timeline start."""
    if not tl.sfx_clips:
        return 0
    if not bed or not os.path.isfile(bed):
        print("No sfx_bed.wav found (ffmpeg missing or mix failed) - SFX not added")
        return 0
    return len(tl.sfx_clips) if add_song(None, pool, timeline, bed, start) else 0


def import_sfx_bin(pool, tl, bed=None, sfx_dir=None, limit=300):
    """Create a 'Kinetic SFX' bin in the media pool holding the sounds used (and the bed),
    plus extra files from the SFX folder so they can be dragged in by hand."""
    files = [s["file"] for s in tl.sfx_clips]
    if sfx_dir:
        from kinetic_extras import scan_media, split_audio_files, split_dirs
        for d in split_dirs(sfx_dir):
            files += scan_media(d, (".wav", ".mp3", ".aif", ".aiff", ".flac"))
        files += split_audio_files(sfx_dir)
    seen, paths = set(), []
    for f in ([bed] if bed and os.path.isfile(bed) else []) + files:
        f = os.path.abspath(f)
        if f not in seen and os.path.isfile(f):
            seen.add(f)
            paths.append(f)
    paths = paths[:limit]
    if not paths:
        return 0
    root = pool.GetRootFolder()
    folder = pool.AddSubFolder(root, "Kinetic SFX")
    if folder:
        pool.SetCurrentFolder(folder)
    items = pool.ImportMedia(paths) or []
    if folder:
        pool.SetCurrentFolder(root)
    return len(items)


def put_marker(timeline, frame, color, name, note, dur):
    """Timeline marker frames are relative to the timeline start. Resolve allows one marker per frame,
    so nudge forward when the frame is taken."""
    for off in range(0, 8):
        if timeline.AddMarker(frame + off, color, name, note, max(1, dur), "kinetic"):
            return True
    return False


def _frames(mpi):
    try:
        return int(float(mpi.GetClipProperty("Frames") or 0))
    except (TypeError, ValueError):
        return 0


def report_gaps(timeline, tl):
    """Print empty stretches on V1 so a bad import is obvious in the console."""
    items = sorted(timeline.GetItemListInTrack("video", 1) or [], key=lambda it: it.GetStart())
    pos, gaps = timeline.GetStartFrame(), []
    for it in items:
        if it.GetStart() > pos:
            gaps.append((pos, it.GetStart()))
        pos = max(pos, it.GetEnd())
    end = timeline.GetStartFrame() + (tl.clips[-1].rec_in + tl.clips[-1].rec_dur if tl.clips else 0)
    if end > pos:
        gaps.append((pos, end))
    base = timeline.GetStartFrame()
    print("Timeline check: %d clips on V1, %d gap(s)%s" % (
        len(items), len(gaps), "".join(" [%.1fs-%.1fs]" % ((a - base) / tl.fps, (b - base) / tl.fps) for a, b in gaps[:8])))
    return gaps


def build_from_pool(project, pool, tl, name, pool_items):
    """Build the timeline straight from media pool clips (they stay linked; speed ramps are not applied).
    Returns the timeline, or None (after removing the empty timeline) so the caller can fall back."""
    paths = [s.path for s in tl.sources]
    missing = [p for p in paths if p not in (pool_items or {})]
    if not pool_items or missing:
        print("Media pool build skipped: %d source(s) not found in pool items" % len(missing))
        return None
    timeline = pool.CreateEmptyTimeline(name)
    if not timeline:
        print("Media pool build: CreateEmptyTimeline failed")
        return None
    project.SetCurrentTimeline(timeline)
    for key, val in (("useCustomSettings", "1"), ("timelineFrameRate", str(tl.fps)),
                     ("timelineResolutionWidth", str(tl.width)), ("timelineResolutionHeight", str(tl.height))):
        try:
            timeline.SetSetting(key, val)
        except Exception:
            pass
    tstart = timeline.GetStartFrame()
    infos, expect = [], 0
    for c in tl.clips:
        mpi = pool_items[tl.sources[c.source].path]
        try:
            sfps = float(mpi.GetClipProperty("FPS") or 0) or tl.fps
        except (TypeError, ValueError):
            sfps = tl.fps
        total = _frames(mpi)
        n = max(1, int(round(c.rec_dur * sfps / tl.fps)))
        sf = int(round(c.src_in * sfps / tl.fps))
        if total:
            sf = max(0, min(sf, total - n))
            n = min(n, total)
        infos.append({"mediaPoolItem": mpi, "startFrame": sf, "endFrame": sf + n - 1,
                      "trackIndex": 1, "mediaType": 1, "recordFrame": tstart + c.rec_in})
    first = infos[0]
    print("Media pool build: first clip %s frames=%s fps=%s range=%s-%s" % (
        first["mediaPoolItem"].GetName(), _frames(first["mediaPoolItem"]),
        first["mediaPoolItem"].GetClipProperty("FPS"), first["startFrame"], first["endFrame"]))
    placed = rc.append(project, pool, infos)
    if not placed:  # retry without the optional keys, then clip by clip
        slim = [{k: v for k, v in i.items() if k not in ("trackIndex", "mediaType")} for i in infos]
        placed = rc.append(project, pool, slim)
    if not placed:
        placed = [x for i in slim if (x := rc.append(project, pool, [i]))]
    got = timeline.GetItemListInTrack("video", 1) or []
    print("Media pool build: appended %s, %d clips on V1 (wanted %d)" % (
        len(placed) if placed else placed, len(got), len(infos)))
    # a clip Resolve refused leaves a hole: retry those one by one at their exact spot
    have = {it.GetStart() for it in got}
    for i in infos:
        if i["recordFrame"] not in have:
            try:
                rc.append(project, pool, [i])
            except Exception:
                pass
    got = timeline.GetItemListInTrack("video", 1) or []
    report_gaps(timeline, tl)
    if not got:
        try:
            pool.DeleteTimelines([timeline])
        except Exception:
            pass
        return None
    return timeline


ITEM_PROPS = ("Pan", "Tilt", "ZoomX", "ZoomY", "Opacity", "RotationAngle", "CompositeMode")


def _mpi_of(item):
    getter = getattr(item, "GetMediaPoolItem", None)  # Resolve proxies answer hasattr() for everything
    try:
        return getter() if callable(getter) else None
    except Exception:
        return None


def harvest_effects(project, track):
    """Copy the adjustment clips on video `track` of the open timeline: Fusion comp, Inspector values,
    length. Effects built from Resolve's own OFX/colour tools cannot be read through scripting."""
    import tempfile
    timeline = project.GetCurrentTimeline()
    if not timeline or not track:
        return []
    items = timeline.GetItemListInTrack("video", int(track)) or []
    folder = tempfile.mkdtemp(prefix="kinetic_fx_")
    out, seen = [], set()
    for i, it in enumerate(items):
        name = it.GetName()
        if name in seen:
            continue
        seen.add(name)
        fx = {"name": name, "dur": max(2, int(it.GetDuration())), "comp": None, "props": {}, "mpi": _mpi_of(it)}
        try:
            if (it.GetFusionCompCount() or 0) > 0:
                path = os.path.join(folder, "fx%d.comp" % i)
                if it.ExportFusionComp(path, 1):
                    fx["comp"] = path
        except Exception:
            pass
        for key in ITEM_PROPS:
            try:
                val = it.GetProperty(key)
                if val is not None:
                    fx["props"][key] = val
            except Exception:
                pass
        out.append(fx)
    print("Harvested %d effect clip(s) from V%s: %s" % (len(out), track, ", ".join(f["name"] for f in out)))
    return out


def harvest_audio(project):
    """Remember the audio clips on the open timeline so they can be re-laid on the new one."""
    timeline = project.GetCurrentTimeline()
    if not timeline:
        return []
    base = timeline.GetStartFrame()
    out = []
    for t in range(1, (timeline.GetTrackCount("audio") or 0) + 1):
        for it in timeline.GetItemListInTrack("audio", t) or []:
            mpi = _mpi_of(it)
            if not mpi:
                continue
            try:
                out.append({"mpi": mpi, "track": t, "rec": it.GetStart() - base,
                            "src_in": int(it.GetLeftOffset()), "dur": int(it.GetDuration()), "name": it.GetName()})
            except Exception:
                pass
    print("Kept %d audio clip(s) from the current timeline" % len(out))
    return out


def restore_audio(pool, timeline, clips, start):
    n = 0
    for c in clips:
        track = _ensure_audio_tracks(timeline, c["track"] + 1)  # +1 leaves the song's track alone
        info = {"mediaPoolItem": c["mpi"], "mediaType": 2, "trackIndex": c["track"] + 1,
                "recordFrame": start + c["rec"], "startFrame": c["src_in"], "endFrame": c["src_in"] + c["dur"] - 1}
        try:
            if rc.append(None, pool, [info]):
                n += 1
        except Exception as e:
            print("Audio restore failed:", e)
    print("Audio restored: %d of %d" % (n, len(clips)))


def _tc(frames, fps):
    fps = int(round(fps))
    return "%02d:%02d:%02d:%02d" % (frames // (fps * 3600), frames // (fps * 60) % 60, frames // fps % 60, frames % fps)


def place_effects(project, pool, timeline, tl, effects, start):
    """Put copies of the harvested effects on a new top video track at each sound hit."""
    hits = sorted({m.frame for m in tl.markers if m.name in ("impact", "hit")})
    if not hits:
        hits = [c.rec_in for c in tl.clips[::4]]
    spaced = []
    for f in hits:
        if not spaced or f - spaced[-1] >= 6:
            spaced.append(f)
    n = timeline.GetTrackCount("video") or 1
    if not timeline.AddTrack("video"):
        print("Effects: could not add a video track")
        return 0
    track = timeline.GetTrackCount("video")
    fps = int(round(float(timeline.GetSetting("timelineFrameRate") or tl.fps)))
    placed = 0
    for k, frame in enumerate(spaced):
        fx = effects[k % len(effects)]
        rec, length = start + frame, fx["dur"]
        item = None
        if fx["mpi"]:
            try:
                res = rc.append(project, pool, [{"mediaPoolItem": fx["mpi"], "startFrame": 0, "endFrame": length - 1,
                                              "trackIndex": track, "recordFrame": rec, "mediaType": 1}])
                item = res[0] if res else None
            except Exception:
                item = None
        if not item:
            if k and not placed:
                break
            timeline.SetCurrentTimecode(_tc(rec, fps))
            locked = {}
            for t in range(1, n + 1):
                locked[t] = timeline.GetIsTrackLocked("video", t)
                timeline.SetTrackLock("video", t, True)
            try:
                item = timeline.InsertGeneratorIntoTimeline("Adjustment Clip")
            finally:
                for t, was in locked.items():
                    timeline.SetTrackLock("video", t, was)
            if item and item.GetDuration() > length + 2 and k + 1 < len(spaced) \
                    and spaced[k + 1] - frame < item.GetDuration():
                print("Effects: Resolve inserts fixed-length adjustment clips here, so only the first was placed. "
                      "Shorten it by hand, or enable the media pool route (needs the clip in the Media Pool).")
                placed += 1
                break
        if not item:
            continue
        if fx["comp"]:
            try:
                item.ImportFusionComp(fx["comp"])
            except Exception as e:
                print("Effects: ImportFusionComp failed:", e)
        for key, val in fx["props"].items():
            try:
                item.SetProperty(key, val)
            except Exception:
                pass
        placed += 1
    print("Effects placed: %d of %d on V%d" % (placed, len(spaced), track))
    return placed


def current_timeline(project=None):
    """Open timeline, trying several routes (the proxy object may be falsy even when valid)."""
    project = project or get_resolve().GetProjectManager().GetCurrentProject()
    tl = project.GetCurrentTimeline()
    if tl is not None and getattr(tl, "GetName", None):
        try:
            tl.GetName()
            return tl
        except Exception:
            pass
    count = project.GetTimelineCount() or 0
    print("GetCurrentTimeline returned nothing; project has %d timeline(s)" % count)
    if count:
        tl = project.GetTimelineByIndex(count)
        if tl is not None:
            project.SetCurrentTimeline(tl)
            return tl
    return None


def markers_only(json_path):
    """Add the planned SFX / effect markers to the open timeline; nothing else is touched."""
    tl = Timeline.load(json_path)
    timeline = current_timeline()
    if timeline is None:
        raise RuntimeError("Open a timeline first")
    n = sum(1 for m in tl.markers
            if put_marker(timeline, m.frame, MARKER_COLORS.get(m.name, "Blue"), "SFX " + m.name,
                          "placed by kinetic-editor", m.dur))
    for c in tl.clips:
        for e in c.effects:
            if put_marker(timeline, c.rec_in + e.offset, "Green", "FX " + e.kind, str(e.params), e.dur):
                n += 1
    print("Markers only: placed %d on '%s'" % (n, timeline.GetName()))
    return "%d markers added to the current timeline" % n


def apply(json_path, xml_path=None, name=None, audio=None, sfx_dir=None, pool_items=None, effects=None, keep_audio=None):
    tl = Timeline.load(json_path)
    xml_path = xml_path or os.path.splitext(json_path)[0] + ".fcpxml"
    r = get_resolve()
    pm = r.GetProjectManager()
    project = pm.GetCurrentProject()
    pool = project.GetMediaPool()
    existing = {project.GetTimelineByIndex(i).GetName() for i in range(1, project.GetTimelineCount() + 1)}
    name = name or "Kinetic Edit"
    base, n = name, 2
    while name in existing:  # Resolve rejects imports whose timeline name already exists
        name = "%s %d" % (base, n)
        n += 1
    stem = os.path.splitext(xml_path)[0]
    timeline = None
    try:
        timeline = build_from_pool(project, pool, tl, name, pool_items)
    except Exception as e:
        print("Direct media pool build failed (%s), falling back to FCPXML" % e)
        timeline = None
    for cand in () if timeline else (xml_path, stem + "_lite1.fcpxml", stem + "_lite0.fcpxml"):
        if os.path.isfile(cand):
            timeline = pool.ImportTimelineFromFile(os.path.abspath(cand), {"timelineName": name})
            if timeline:
                if cand != xml_path:
                    print("Imported fallback %s (full FCPXML was rejected)" % os.path.basename(cand))
                break
    if not timeline:
        edl = stem + ".edl"
        if os.path.isfile(edl):
            timeline = pool.ImportTimelineFromFile(os.path.abspath(edl), {"timelineName": name,
                                                   "importSourceClips": True})
    if not timeline:
        raise RuntimeError("Timeline import failed (tried FCPXML full/lite and EDL): %s" % xml_path)
    project.SetCurrentTimeline(timeline)
    start = timeline.GetStartFrame()
    try:
        report_gaps(timeline, tl)
    except Exception as e:
        print("Timeline check failed:", e)
    for t in range(1, (timeline.GetTrackCount("audio") or 0) + 1):  # footage's own audio stays silent
        try:
            timeline.SetTrackEnable("audio", t, False)
        except Exception:
            pass
    if audio:
        print("Song added to timeline" if add_song(project, pool, timeline, audio, start)
              else "Could not add the song automatically - drag it onto an audio track")

    n_sfx = add_sfx(timeline, pool, tl, start, os.path.join(os.path.dirname(os.path.abspath(xml_path)), "sfx_bed.wav"))
    try:
        n_bin = import_sfx_bin(pool, tl, os.path.join(os.path.dirname(os.path.abspath(xml_path)), "sfx_bed.wav"), sfx_dir)
        print("Kinetic SFX bin: %d files in media pool" % n_bin)
    except Exception as e:
        print("SFX bin failed:", e)
    if tl.sfx_clips:
        print("SFX placed: %d of %d" % (n_sfx, len(tl.sfx_clips)))
    placed_markers = sum(1 for m in tl.markers
                         if put_marker(timeline, m.frame, MARKER_COLORS.get(m.name, "Blue"), "SFX " + m.name,
                                       "auto-placed by kinetic-editor", m.dur))
    print("Sound markers placed: %d of %d" % (placed_markers, len(tl.markers)))

    items = timeline.GetItemListInTrack("video", 1) or []
    lut = tl.grade.get("lut")
    crop = 0
    baked = 0
    lutdir = os.path.join(os.path.dirname(os.path.abspath(xml_path)), "luts")
    if tl.letterbox:
        crop = max(0, int((tl.height - tl.width / tl.letterbox) / 2))
    for item in items:
        rec = item.GetStart() - start
        lut_done = False
        for c in tl.clips:
            if c.rec_in == rec:
                for e in c.effects:
                    put_marker(timeline, c.rec_in + e.offset, "Green", "FX " + e.kind, str(e.params), e.dur)
                    if e.kind == "punch":
                        z = e.params.get("scale", 1.1)
                        item.SetProperty("ZoomX", z)
                        item.SetProperty("ZoomY", z)
                if c.speed_keys and c.motion_blur:
                    item.SetProperty("RetimeProcess", 3)  # optical flow
                    item.SetProperty("MotionEstimation", 4)
                fx = next((e for e in c.effects if e.kind in FX_LUT_KINDS), None)
                lpath = lut_for(lutdir, c.palette, fx.kind if fx else "", fx.params if fx else None)
                if lpath:
                    item.SetLUT(1, lpath)
                    baked += 1
                    lut_done = True
                break
        if crop:
            item.SetProperty("CropTop", crop)
            item.SetProperty("CropBottom", crop)
        if lut and os.path.exists(lut) and not lut_done:
            item.SetLUT(1, os.path.abspath(lut))
    if keep_audio:
        try:
            restore_audio(pool, timeline, keep_audio, start)
        except Exception as e:
            print("Audio restore failed:", e)
    if effects:
        try:
            place_effects(project, pool, timeline, tl, effects, start)
        except Exception as e:
            print("Effects placement failed:", e)
    for o in tl.overlay_clips:
        put_marker(timeline, o["frame"], "Pink", "OVERLAY " + os.path.basename(o["file"]),
                   "opacity %s - Screen/Add blend" % o.get("opacity", 1), o["dur"])
    summary = "Applied: %d clips (%d LUT looks), %d markers, letterbox crop %dpx. Grain: see README." \
              % (len(items), baked, len(tl.markers), crop)
    if tl.sfx_clips:
        summary += " SFX %d/%d." % (n_sfx, len(tl.sfx_clips))
    print(summary)
    return summary


def queue_render(name, outdir, start=False):
    """Add the current timeline to Resolve's render queue (optionally start rendering)."""
    r = get_resolve()
    project = r.GetProjectManager().GetCurrentProject()
    os.makedirs(outdir, exist_ok=True)
    project.SetRenderSettings({"SelectAllFrames": True, "TargetDir": os.path.abspath(outdir),
                               "CustomName": name})
    job = project.AddRenderJob()
    if start and job:
        project.StartRendering([job])
    return job


if __name__ == "__main__":
    # Inside Resolve there are no CLI args: set KINETIC_JSON, or it falls back to out/kinetic_edit.json.
    _here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
    _default = os.path.join(_here, "out", "kinetic_edit.json")
    apply(*(sys.argv[1:3] or [os.environ.get("KINETIC_JSON", _default), os.environ.get("KINETIC_XML")]))

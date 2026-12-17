"""Resolve version differences shared by the kinetic tools.

Every caller passes AppendToTimeline clip infos with an INCLUSIVE endFrame (startFrame..endFrame are all used).
Resolve 21 treats endFrame as exclusive (0..99 gives 99 frames), which drops one frame per clip and leaves
tiny holes between cuts. `append` checks the behaviour once per session and pads endFrame when needed.
"""

_EXCLUSIVE = None


def _is_video(mpi):
    try:
        return "Video" in (mpi.GetClipProperty("Type") or "") and int(float(mpi.GetClipProperty("Frames") or 0)) > 10
    except Exception:
        return False


def ratio(tl, mpi):
    """Timeline fps / clip fps (1.25 for a 23.976 clip on a 29.97 timeline)."""
    try:
        t = float(tl.GetSetting("timelineFrameRate"))
        c = float(mpi.GetClipProperty("FPS") or t)
        return t / c if t > 0 and c > 0 else 1.0
    except Exception:  # test doubles / missing settings
        return 1.0


def timeline_frames(src_frames, r):
    """Timeline length Resolve gives `src_frames` source frames: it rounds down (4 x 1.25 = 5, 3 x 1.25 = 3)."""
    return int(src_frames * r + 1e-6)


def src_frames(tl_frames, r):
    """Source frames that fill `tl_frames` timeline frames: exact when possible, else the nearest that
    isn't longer (so pieces never run into the next one); at least 1."""
    n = max(1, int(tl_frames / r + 1 - 1e-6))
    while n > 1 and timeline_frames(n, r) > tl_frames:
        n -= 1
    return n


def fit_slots(slots, r):
    """Slots [(lo, hi, ...)] made back to back with lengths Resolve can actually place (on a 1.25 ratio no
    piece can be 4 frames long). Each slot keeps its extras and gains the source frame count:
    [(lo, hi, ..., src_frames)]. Edges stay as close to the ideal ones as possible, so the beat doesn't drift."""
    out = []
    if not slots:
        return out
    cur, end = slots[0][0], slots[-1][1]
    for k, s in enumerate(slots):
        target = end if k == len(slots) - 1 else s[1]
        best = None
        for n in range(1, max(2, int((target - cur) / r) + 3)):
            e = cur + timeline_frames(n, r)
            if e <= cur:
                continue
            key = (abs(e - target), e > target)
            if best is None or key < best[0]:
                best = (key, n, e)
        if best is None or (k == len(slots) - 1 and best[2] > end and best[1] > 1):
            n = src_frames(max(1, end - cur), r)
            best = (None, n, cur + timeline_frames(n, r))
        if best[2] <= cur:
            break
        out.append((cur, best[2]) + tuple(s[2:]) + (best[1],))
        cur = best[2]
        if cur >= end:
            break
    return out


def end_exclusive(project, pool, infos):
    """True when this Resolve treats endFrame as exclusive. Probed once on a throwaway timeline."""
    global _EXCLUSIVE
    if _EXCLUSIVE is not None:
        return _EXCLUSIVE
    mpi = next((i["mediaPoolItem"] for i in infos if "endFrame" in i and i.get("mediaType", 1) == 1
                and _is_video(i["mediaPoolItem"])), None)
    if mpi is None or project is None:
        return True  # Resolve 21 behaviour until a probe says otherwise
    cur = project.GetCurrentTimeline()
    names = {project.GetTimelineByIndex(k).GetName() for k in range(1, (project.GetTimelineCount() or 0) + 1)}
    name, n = "zz ks endframe probe", 1
    while name in names:
        n += 1
        name = "zz ks endframe probe %d" % n
    probe = pool.CreateEmptyTimeline(name)
    if not probe:
        return True
    try:
        project.SetCurrentTimeline(probe)
        pool.AppendToTimeline([{"mediaPoolItem": mpi, "startFrame": 0, "endFrame": 4, "mediaType": 1}])
        got = [i.GetDuration() for i in probe.GetItemListInTrack("video", 1) or []]
        r = ratio(probe, mpi)
        ex, inc = timeline_frames(4, r), timeline_frames(5, r)
        if got and ex != inc and got[0] in (ex, inc):
            _EXCLUSIVE = got[0] == ex
            print("Resolve endFrame is %s" % ("exclusive: padding every clip by 1 frame" if _EXCLUSIVE else "inclusive"))
    finally:
        pool.DeleteTimelines([probe])
        if cur:
            project.SetCurrentTimeline(cur)
    return True if _EXCLUSIVE is None else _EXCLUSIVE


def pad(project, pool, infos):
    """Copies of `infos` with endFrame converted to what this Resolve expects."""
    if infos and end_exclusive(project, pool, infos):
        return [dict(i, endFrame=i["endFrame"] + 1) if "endFrame" in i else i for i in infos]
    return list(infos)


def append(project, pool, infos):
    """pool.AppendToTimeline(infos) where each endFrame is inclusive."""
    return pool.AppendToTimeline(pad(project, pool, infos))

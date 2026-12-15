"""Exporters: CMX3600 EDL, FCPXML 1.8 (Resolve / Final Cut), marker CSV, JSON."""
import os
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from kinetic_timeline import speed_at

FPS_RATIONALS = {23.976: (24000, 1001), 29.97: (30000, 1001), 59.94: (60000, 1001)}


def fps_rational(fps):
    for k, v in FPS_RATIONALS.items():
        if abs(fps - k) < 0.01:
            return v
    return int(round(fps)), 1


def timecode(frames, fps, start_hour=0):
    base = int(round(fps))
    frames += start_hour * 3600 * base
    h, rem = divmod(frames, 3600 * base)
    m, rem = divmod(rem, 60 * base)
    s, f = divmod(rem, base)
    return "%02d:%02d:%02d:%02d" % (h, m, s, f)


# ---------------------------------------------------------------- EDL

def to_edl(tl, title="KINETIC EDIT"):
    base = int(round(tl.fps))
    lines = ["TITLE: %s" % title, "FCM: NON-DROP FRAME", ""]
    for i, c in enumerate(tl.clips, 1):
        src = tl.sources[c.source]
        reel = re.sub(r"[^A-Z0-9]", "", os.path.splitext(src.name or os.path.basename(src.path))[0].upper())[:8] or "AX"
        s_in = timecode(c.src_in, tl.fps)
        s_out = timecode(c.src_in + c.src_dur, tl.fps)
        r_in = timecode(c.rec_in, tl.fps, 1)
        r_out = timecode(c.rec_out, tl.fps, 1)
        lines.append("%03d  %-8s V     C        %s %s %s %s" % (i, reel, s_in, s_out, r_in, r_out))
        if c.src_dur != c.rec_dur:
            speed = c.src_dur / float(c.rec_dur)
            lines.append("M2   %-8s %5.1f          %s" % (reel, speed * base, s_in))
            if c.speed_keys:
                lines.append("* SPEED RAMP (%s, avg %.2fx): %s" % (c.ease, speed, c.speed_keys))
        lines.append("* FROM CLIP NAME: %s" % (src.name or os.path.basename(src.path)))
        lines.append("* TAG: %s" % c.tag)
        if c.palette:
            lines.append("* PALETTE %s" % c.palette)
        for e in c.effects:
            lines.append("* FX %s +%df dur %df %s" % (e.kind.upper(), e.offset, e.dur, e.params))
        lines.append("")
    for m in tl.markers:
        lines.append("* LOC: %s RED     %s %s" % (timecode(m.frame, tl.fps, 1), m.kind.upper(), m.name.upper()))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- FCPXML

def _cum_source(c, rec_frames):
    return sum(speed_at(c.speed_keys, c.ease, (i + 0.5) / c.rec_dur) for i in range(rec_frames))


def to_fcpxml(tl, name="Kinetic Edit", level=2):
    """level 2 = everything, 1 = no transforms / connected SFX+overlay clips, 0 = cuts and retimes only."""
    n, d = fps_rational(tl.fps)

    def r(frames):
        return "%d/%ds" % (int(round(frames)) * d, n)

    from fractions import Fraction

    def tcs(i):
        return Fraction(tl.sources[i].tc or 0.0).limit_denominator(100000)

    def rt(frames, i):
        # source time = the file's start timecode + offset (Resolve matches the clip by timecode)
        v = Fraction(int(round(frames)) * d, n) + tcs(i)
        return "%d/%ds" % (v.numerator, v.denominator)

    root = ET.Element("fcpxml", version="1.8")
    res = ET.SubElement(root, "resources")
    ET.SubElement(res, "format", id="r0", name="FFVideoFormatCustom",
                  frameDuration="%d/%ds" % (d, n), width=str(tl.width), height=str(tl.height))
    for i, s in enumerate(tl.sources):
        fid = "r0"
        if s.fps and s.width:
            sn, sd = fps_rational(s.fps)
            fid = "rs%d" % i
            ET.SubElement(res, "format", id=fid, name="FFVideoFormatCustom",
                          frameDuration="%d/%ds" % (sd, sn), width=str(s.width), height=str(s.height))
        ET.SubElement(res, "asset", id="a%d" % i, name=s.name or Path(s.path).stem,
                      src=Path(os.path.abspath(s.path)).as_uri(), start=rt(0, i),
                      duration=r(s.duration * tl.fps), hasVideo="1", format=fid)
    lib = ET.SubElement(root, "library")
    ev = ET.SubElement(lib, "event", name=name)
    proj = ET.SubElement(ev, "project", name=name)
    seq = ET.SubElement(proj, "sequence", format="r0", duration=r(tl.total_frames),
                        tcStart="0s", tcFormat="NDF")
    spine = ET.SubElement(seq, "spine")

    # extra assets: SFX audio + overlay media
    extra = {}

    def asset_for(path, audio, dur_frames):
        if path not in extra:
            aid = "x%d" % len(extra)
            attrs = dict(id=aid, name=Path(path).stem, src=Path(os.path.abspath(path)).as_uri(), start="0s",
                         duration=r(max(1, dur_frames)))
            if audio:
                attrs.update(hasAudio="1", audioSources="1", audioChannels="2")
            else:
                attrs.update(hasVideo="1", format="r0")
            ET.SubElement(res, "asset", **attrs)
            extra[path] = aid
        return extra[path]

    starts = [c.rec_in for c in tl.clips]
    els = []

    def parent_of(frame):
        import bisect
        i = max(0, bisect.bisect_right(starts, frame) - 1)
        return i

    def local(c, frame):
        return c.src_in + int(round((frame - c.rec_in) * c.src_dur / float(c.rec_dur)))

    for c in tl.clips:
        src = tl.sources[c.source]
        el = ET.SubElement(spine, "asset-clip", ref="a%d" % c.source,
                           offset=r(c.rec_in), name=src.name or Path(src.path).stem,
                           start=rt(c.src_in, c.source), duration=r(c.rec_dur), format="r0", tcFormat="NDF")
        els.append(el)
        if c.src_dur != c.rec_dur:
            tm = ET.SubElement(el, "timeMap")
            keys = sorted(c.speed_keys) if c.speed_keys else [[0, 1], [1, 1]]
            pts = [(0, 0.0)]
            for u, _ in keys:
                t = int(round(u * c.rec_dur))
                if c.speed_keys:
                    pts.append((t, _cum_source(c, t)))
            if not c.speed_keys:
                pts = [(0, 0.0), (c.rec_dur, float(c.src_dur))]
            seen = set()
            for t, v in pts:
                if t in seen:
                    continue
                seen.add(t)
                ET.SubElement(tm, "timept", time=r(t), value=rt(c.src_in + v, c.source),
                              interp="smooth2" if c.speed_keys else "linear")
        if level < 1:
            ET.SubElement(el, "adjust-volume", amount="-96dB")
            continue
        for e in c.effects:
            if level >= 2 and e.kind == "crash_zoom":  # scale only: never slide the picture on X/Y
                _transform(el, c, e, lambda f, c=c: rt(f, c.source), local)
        ET.SubElement(el, "adjust-volume", amount="-96dB")  # never use the footage's own audio
        for e in c.effects:
            off = min(e.offset, max(0, c.src_dur - 1))
            ET.SubElement(el, "marker", start=rt(c.src_in + off, c.source), duration=r(1),
                          value="FX %s %s" % (e.kind, e.params))
        if c.palette:
            ET.SubElement(el, "marker", start=rt(c.src_in, c.source), duration=r(1), value="PALETTE %s" % c.palette)
        for m in tl.markers:
            if c.rec_in <= m.frame < c.rec_out:
                off = min(m.frame - c.rec_in, max(0, c.src_dur - 1))
                ET.SubElement(el, "marker", start=rt(c.src_in + off, c.source), duration=r(1),
                              value="SFX %s" % m.name)

    # connected clips: layered SFX on audio lanes (negative), overlays on video lane 1
    for s in sorted(tl.sfx_clips if level >= 3 else [], key=lambda s: s["frame"]):
        i = parent_of(s["frame"])
        pc = tl.clips[i]
        aid = asset_for(s["file"], True, s["dur"])
        ac = ET.SubElement(els[i], "asset-clip", ref=aid, lane=str(-s["lane"]),
                           offset=rt(local(pc, s["frame"]), pc.source), name=Path(s["file"]).stem,
                           start="0s", duration=r(s["dur"]), tcFormat="NDF", audioRole="effects")
        ET.SubElement(ac, "adjust-volume", amount="%gdB" % s.get("gain_db", 0))
    for o in sorted(tl.overlay_clips if level >= 2 else [], key=lambda o: o["frame"]):
        i = parent_of(o["frame"])
        pc = tl.clips[i]
        aid = asset_for(o["file"], False, o["dur"])
        oc = ET.SubElement(els[i], "asset-clip", ref=aid, lane="1", offset=rt(local(pc, o["frame"]), pc.source),
                           name=Path(o["file"]).stem, start="0s", duration=r(o["dur"]), format="r0",
                           tcFormat="NDF")
        ET.SubElement(oc, "adjust-blend", amount="%g" % o.get("opacity", 1.0))
    ET.indent(root) if hasattr(ET, "indent") else None
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="unicode")


def _transform(el, c, e, r, local):
    """Keyframed scale (crash zoom) so it's a real move, not a marker. Never moves position."""
    t0, t1 = local(c, c.rec_in + e.offset), local(c, c.rec_in + e.offset + e.dur)
    at = ET.SubElement(el, "adjust-transform")
    pk = e.params.get("peak", 1.4)
    a, b = (pk, 1.0) if e.params.get("dir") == "out" else (1.0, pk)
    p = ET.SubElement(at, "param", name="scale")
    ka = ET.SubElement(p, "keyframeAnimation")
    ET.SubElement(ka, "keyframe", time=r(t0), value="%g %g" % (a, a), interp="easeOut")
    ET.SubElement(ka, "keyframe", time=r(t1), value="%g %g" % (b, b))


def to_marker_csv(tl):
    rows = ["timecode,frame,kind,name,duration_frames"]
    for m in tl.markers:
        rows.append("%s,%d,%s,%s,%d" % (timecode(m.frame, tl.fps), m.frame, m.kind, m.name, m.dur))
    return "\n".join(rows) + "\n"


def export_all(tl, outdir, formats=("json", "edl", "fcpxml", "csv"), stem="kinetic_edit"):
    os.makedirs(outdir, exist_ok=True)
    written = []
    for fmt in formats:
        path = os.path.join(outdir, "%s.%s" % (stem, fmt))
        if fmt == "json":
            tl.save(path)
        else:
            text = {"edl": to_edl, "fcpxml": to_fcpxml, "csv": to_marker_csv}[fmt](tl)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        written.append(path)
        if fmt == "fcpxml":  # fallbacks for NLEs that reject the richer file
            for lv in (1, 0):
                with open(os.path.join(outdir, "%s_lite%d.fcpxml" % (stem, lv)), "w", encoding="utf-8") as f:
                    f.write(to_fcpxml(tl, level=lv))
    return written

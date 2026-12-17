import math
import os
import struct
import tempfile
import unittest
import wave
from xml.etree import ElementTree as ET

from kinetic_audio import analyze, regular_grid
from kinetic_export import timecode, to_edl, to_fcpxml
from kinetic_tools import beat_picks, bin_path, keep_ranges, pick_ramp, silence_ranges
from kinetic_timeline import (PRESETS, Source, Timeline, build_timeline, resolve_preset,
                              source_frames, speed_at)


def click_track(path, bpm=120, offset=0.25, seconds=10, sr=22050):
    n = int(seconds * sr)
    data = [0.0] * n
    step = 60.0 / bpm
    t = offset
    while t < seconds - 0.05:
        i0 = int(t * sr)
        for k in range(int(0.03 * sr)):
            data[i0 + k] += math.sin(2 * math.pi * 1500 * k / sr) * math.exp(-k / (0.006 * sr))
        t += step
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, v)) * 30000)) for v in data))


class TestAudio(unittest.TestCase):
    def test_click_track(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.wav")
            click_track(p)
            info = analyze(p)
        self.assertAlmostEqual(info["bpm"], 120, delta=3)
        # every beat within 60 ms of a real click
        clicks = [0.25 + 0.5 * i for i in range(19)]
        near = sum(1 for b in info["beats"] if min(abs(b - c) for c in clicks) < 0.06)
        self.assertGreaterEqual(near, len(info["beats"]) - 1)

    def test_grid(self):
        self.assertEqual(regular_grid(120, 2.0), [0.0, 0.5, 1.0, 1.5, 2.0])


class TestTimeline(unittest.TestCase):
    def setUp(self):
        self.beats = regular_grid(120, 16.0)
        self.srcs = [Source("a.mp4", 20.0), Source("b.mp4", 8.0)]

    def check(self, tl):
        pos = 0
        for c in tl.clips:
            self.assertEqual(c.rec_in, pos)  # contiguous, no gaps
            self.assertGreater(c.rec_dur, 0)
            fr = int(tl.sources[c.source].duration * tl.fps)
            self.assertLessEqual(c.src_in + c.src_dur, fr + c.rec_dur)
            self.assertGreaterEqual(c.src_in, 0)
            pos = c.rec_out
        self.assertEqual(pos, tl.total_frames)

    def test_presets_contiguous_and_deterministic(self):
        for name in PRESETS:
            a = build_timeline(self.beats, self.srcs, name, seed=3)
            b = build_timeline(self.beats, self.srcs, name, seed=3)
            self.check(a)
            self.assertEqual(a.to_dict(), b.to_dict())
            self.assertEqual(a.preset, name)

    def test_kinetic_has_short_cuts_and_stutters(self):
        tl = build_timeline(self.beats, self.srcs, "kinetic", seed=1)
        self.assertTrue(any(c.tag == "stutter" and c.rec_dur <= 8 for c in tl.clips))
        self.assertTrue(any(m.name == "impact" for m in tl.markers))

    def test_cinematic_is_slower_and_not_letterboxed(self):
        k = build_timeline(self.beats, self.srcs, "kinetic")
        c = build_timeline(self.beats, self.srcs, "cinematic")
        self.assertLess(len(c.clips), len(k.clips))
        self.assertEqual(c.letterbox, 0.0)

    def test_golden_rhythm_burst_then_hold(self):
        tl = build_timeline(self.beats, self.srcs, "festival", seed=3)
        kinds = {e.kind for c in tl.clips for e in c.effects}
        self.assertTrue({"invert", "scurve", "hue"} & kinds)
        short = [c.rec_dur <= 3 for c in tl.clips]
        self.assertTrue(any(a and not b for a, b in zip(short, short[1:])))  # burst -> hold
        self.assertTrue(any(c.rec_dur >= 12 for c in tl.clips))

    def test_json_roundtrip(self):
        tl = build_timeline(self.beats, self.srcs, "hybrid")
        self.assertEqual(Timeline.from_dict(tl.to_dict()).to_dict(), tl.to_dict())

    def test_custom_preset_override(self):
        p = resolve_preset({"base": "kinetic", "rhythm": "", "stutter_prob": 0.0, "ramp_prob": 0.0})
        tl = build_timeline(self.beats, self.srcs, p)
        self.assertFalse(any(c.tag == "stutter" or c.speed_keys for c in tl.clips))

    def test_file_styles_and_variation(self):
        from kinetic_timeline import list_presets
        for name in ("strobe", "slowburn", "glitch", "drop_build"):
            self.assertIn(name, list_presets())
            self.check(build_timeline(self.beats, self.srcs, name, seed=2))
        a = build_timeline(self.beats, self.srcs, "festival", seed=1)
        b = build_timeline(self.beats, self.srcs, "festival", seed=2)
        self.assertNotEqual([c.rec_dur for c in a.clips], [c.rec_dur for c in b.clips])

    def test_ramp_math(self):
        keys = [[0, 1.0], [1, 3.0]]
        self.assertAlmostEqual(speed_at(keys, "linear", 0.5), 2.0)
        self.assertEqual(source_frames(keys, "linear", 10), 20)


class TestExtras(unittest.TestCase):
    def test_drums_cover_total(self):
        import random
        from kinetic_extras import DRUMS, drum_segments
        for name in DRUMS:
            segs = drum_segments(DRUMS[name], 10, 1, random.Random(1), 1)
            self.assertEqual(sum(f for f, _ in segs), 10, name)

    def test_lut_written_and_cached(self):
        from kinetic_lut import lut_for
        with tempfile.TemporaryDirectory() as d:
            p = lut_for(d, "teal_orange", "invert")
            self.assertTrue(os.path.isfile(p))
            self.assertEqual(p, lut_for(d, "teal_orange", "invert"))
            with open(p) as f:
                self.assertIn("LUT_3D_SIZE 17", f.read())

    def test_locks_keep_phrases_stable(self):
        from kinetic_timeline import parse_locks
        beats = [0.5 * i for i in range(1, 100)]
        srcs = [Source(path="a.mp4", duration=60, fps=24, width=1080, height=1350)]
        kw = dict(fps=24, width=1080, height=1350, bpm=120, max_duration=40)
        a = build_timeline(beats, srcs, "paddy", seed=1, **kw)
        b = build_timeline(beats, srcs, "paddy", seed=2, keep_seed=1, locks=parse_locks("all"), **kw)
        key = lambda t: [(c.rec_in, c.src_in) for c in t.clips]
        self.assertEqual(key(a), key(b))

    def test_save_style_and_preview(self):
        from kinetic_extras import preview_strip
        from kinetic_timeline import save_style
        beats = [0.5 * i for i in range(1, 60)]
        srcs = [Source(path="a.mp4", duration=60, fps=24, width=1080, height=1350)]
        tl = build_timeline(beats, srcs, "paddy", fps=24, width=1080, height=1350, bpm=120, max_duration=20)
        self.assertTrue(preview_strip(tl))
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(os.path.isfile(save_style("my look", "paddy", 5, d)))


class TestExport(unittest.TestCase):
    def setUp(self):
        self.tl = build_timeline(regular_grid(120, 16.0), [Source("a.mp4", 20.0)], "kinetic", seed=2)

    def test_timecode(self):
        self.assertEqual(timecode(25, 24, 1), "01:00:01:01")

    def test_edl(self):
        edl = to_edl(self.tl)
        self.assertIn("FCM: NON-DROP FRAME", edl)
        self.assertEqual(sum(1 for l in edl.splitlines() if l[:3].isdigit()), len(self.tl.clips))

    def test_fcpxml_parses(self):
        xml = to_fcpxml(self.tl)
        root = ET.fromstring(xml.split("\n", 2)[2])
        self.assertEqual(len(root.findall(".//asset-clip")), len(self.tl.clips))


class ToolsTests(unittest.TestCase):
    def test_silence_keep_ranges(self):
        log = "silence_start: 2.0\nsilence_end: 3.0 | silence_duration: 1\nsilence_start: 8.5"
        s = silence_ranges(log)
        self.assertEqual(s, [(2.0, 3.0), (8.5, None)])
        keeps = keep_ranges(0, 10, s, pad=0.1)
        self.assertEqual([(round(a, 2), round(b, 2)) for a, b in keeps], [(0, 2.1), (2.9, 8.6)])

    def test_beat_picks_and_bins(self):
        marks = beat_picks([0, 0.5, 1, 1.5, 2], [0.25], every=2, include_onsets=True)
        self.assertEqual([k for _, k in marks], ["bar", "hit", "beat", "beat"])
        self.assertEqual(bin_path({"Type": "Video", "Resolution": "1080x1920"}), ["Video", "Vertical"])
        self.assertEqual(bin_path({"Type": "Audio"}), ["Audio"])

    def test_ramp_model_exports(self):
        from kinetic_timeline import Clip
        keys = pick_ramp("slowmo_dip")
        sd = source_frames(keys, "ease_in_out", 24)
        tl = Timeline(24.0, 1080, 1350, "ramp", 0.0, 24, [Source("a.mp4", 10.0, "a.mp4")],
                      [Clip(0, 0, sd, 0, 24, speed_keys=keys, ease="ease_in_out")], [], {}, 0.0, 0.0, [])
        root = ET.fromstring(to_fcpxml(tl).split("\n", 2)[2])
        self.assertEqual(len(root.findall(".//timeMap")), 1)

class DropSetTests(unittest.TestCase):
    def test_plan_lands_on_drop_and_beats(self):
        import kinetic_dropset as ds
        beats = [i * 0.5 for i in range(200)]
        t0, cuts, drop_fr = ds.plan_cuts(beats, 30.1, 24.0, 4, 2, 12.0, 20.0)
        self.assertEqual(t0, 18.0)
        self.assertEqual(drop_fr, 288)
        self.assertEqual([k for k, _, _ in cuts].count("apartment"), 6)
        for (_, a, d), (_, b, _) in zip(cuts, cuts[1:]):
            self.assertEqual(a + d, b)
        self.assertEqual(next(a for k, a, _ in cuts if k == "stage"), drop_fr)

    def test_find_drop(self):
        import kinetic_dropset as ds
        lv = [0.05] * 120 + [0.5] * 80
        self.assertAlmostEqual(ds.find_drop(lv, 0.25), 30.0, delta=0.5)

    def test_lyrics(self):
        import kinetic_dropset as ds
        r = ds.parse_lyrics("[00:10.50] hello\n[00:14.00] world")
        self.assertEqual(r[0], (10.5, 14.0, "hello"))
        r = ds.parse_lyrics("1\n00:00:01,000 --> 00:00:02,500\nhi there\n")
        self.assertEqual(r[0], (1.0, 2.5, "hi there"))
        r = ds.parse_lyrics("a\nb", [i * 0.5 for i in range(40)], 5.0, 4)
        self.assertEqual((r[0][0], r[1][0]), (5.0, 7.0))

    def test_pick_synced(self):
        import random
        import kinetic_dropset as ds
        al = [{"kind": "stage", "offset": 20.0, "score": 0.9, "secs": 15.0}]
        self.assertIsNotNone(ds.pick_synced(al, "stage", 22.0, 25.0, random.Random(1)))
        self.assertIsNone(ds.pick_synced(al, "stage", 36.0, 38.0, random.Random(1)))
        self.assertIsNone(ds.pick_synced(al, "apartment", 22.0, 25.0, random.Random(1)))

    def test_golden_connected(self):
        import random
        import kinetic_dropset as ds
        b = [i * 0.4 for i in range(400)]
        _, c, d = ds.plan_cuts(b, 40.0, 24.0, 8, 1, 16.0, 20.0, golden=True, rng=random.Random(2))
        self.assertTrue(all(x[1] + x[2] == y[1] for x, y in zip(c, c[1:])))
        self.assertTrue(len({x[2] for x in c if x[0] == "stage"}) > 1)

    def test_full_apartment_is_one_shot(self):
        import kinetic_dropset as ds
        beats = [i * 0.5 for i in range(200)]
        _, cuts, drop_fr = ds.plan_cuts(beats, 30.0, 24.0, 0, 1, 12.0, 4.0)
        self.assertEqual([k for k, _, _ in cuts].count("apartment"), 1)
        self.assertEqual(cuts[0][2], 288)
        self.assertEqual(drop_fr, 288)


class ResolveCompatTest(unittest.TestCase):
    def test_probe_pads_end_frames_when_resolve_is_exclusive(self):
        import resolve_compat as rc

        class Item:
            def __init__(self, n):
                self.n = n

            def GetDuration(self):
                return self.n

        class Clip:
            def GetClipProperty(self, k):
                return {"Type": "Video + Audio", "Frames": "500"}[k]

        class TL:
            def __init__(self, name):
                self.name, self.items = name, []

            def GetName(self):
                return self.name

            def GetItemListInTrack(self, kind, idx):
                return self.items

        class Pool:
            def __init__(self):
                self.cur, self.sent = None, []

            def CreateEmptyTimeline(self, name):
                return TL(name)

            def AppendToTimeline(self, infos):
                self.sent.append(infos)
                for i in infos:  # Resolve 21: endFrame is exclusive
                    self.cur.items.append(Item(i["endFrame"] - i["startFrame"]))
                return infos

            def DeleteTimelines(self, tls):
                return True

        pool = Pool()

        class Project:
            def GetCurrentTimeline(self):
                return pool.cur

            def SetCurrentTimeline(self, tl):
                pool.cur = tl

            def GetTimelineCount(self):
                return 0

        pool.cur = TL("main")
        rc._EXCLUSIVE = None
        try:
            infos = [{"mediaPoolItem": Clip(), "startFrame": 10, "endFrame": 19, "mediaType": 1}]
            rc.append(Project(), pool, infos)
            self.assertTrue(rc._EXCLUSIVE)
            self.assertEqual(pool.sent[-1][0]["endFrame"], 20)
            self.assertEqual(infos[0]["endFrame"], 19)
            self.assertEqual(pool.cur.GetName(), "main")
        finally:
            rc._EXCLUSIVE = None


class SocialSuiteTest(unittest.TestCase):
    def test_chapters_follow_youtube_rules(self):
        import kinetic_social as ks
        env = [0.1] * 300 + [1.0] * 300 + [0.4] * 300
        pts = ks.section_points(env, 10)
        self.assertEqual(len(pts), 2)
        self.assertTrue(all(abs(p - t) <= 1 for p, t in zip(pts, (30, 60))))
        chs = ks.chapter_list([(3.0, "Too soon"), (30.0, "Drop"), (60.0, ""), (85.0, "Too late")], 90.0)
        self.assertEqual(chs, [(0.0, "Intro"), (30.0, "Drop"), (60.0, "Part 3")])
        self.assertEqual(ks.chapter_text(chs, 90.0).splitlines()[1], "0:30 Drop")
        self.assertEqual(ks.chapter_stamp(3725, True), "1:02:05")
        marks = {0: {"name": "Intro", "color": "Blue"}, 240: {"name": "beat", "color": "Blue"},
                 480: {"name": "DROP", "color": "Red", "customData": "kinetic"},
                 720: {"name": "THUMB 1", "color": "Purple", "customData": "kinetic_social"}}
        self.assertEqual(ks.chapter_points(marks, 24), [(0.0, "Intro"), (20.0, "DROP")])
        marks[960] = {"name": "Outro", "color": ks.CHAPTER_COLOR}
        self.assertEqual(ks.chapter_points(marks, 24), [(40.0, "Outro")])

    def test_publish_shares_files_and_warns_on_limits(self):
        import kinetic_social as ks
        groups, warn = ks.publish_jobs(["youtube", "tiktok", "reels", "shorts", "x"], duration=200)
        self.assertIn(("9:16", "H264", ["tiktok", "reels", "shorts"]), groups)
        self.assertIn(("16:9", "H264", ["youtube", "x"]), groups)
        self.assertEqual(len(warn), 3)

    def test_render_range_prefers_in_out_then_range_marker(self):
        import kinetic_social as ks

        class TL:
            def __init__(self, io, markers):
                self.io, self.m = io, markers

            def GetStartFrame(self):
                return 86400

            def GetMarkInOut(self):
                return {"video": self.io}

            def GetMarkers(self):
                return self.m

        marker = {329: {"customData": "ks_range 329 686"}, 0: {"customData": "kinetic_social"}}
        self.assertEqual(ks._render_range(TL({"in": 10, "out": 20}, marker)), (86410, 86420))
        self.assertEqual(ks._render_range(TL({}, marker)), (86729, 87085))
        self.assertIsNone(ks._render_range(TL({}, {0: {"customData": ""}})))

    def test_split_snaps_to_cuts_and_drops_short_tail(self):
        import kinetic_social as ks
        parts = ks.split_windows(130.0, 60.0, cuts=[58.0, 119.5])
        self.assertEqual(parts[0], (0.0, 58.0))
        self.assertTrue(all(b - a <= 60.0 for a, b in parts))
        self.assertEqual(ks.split_windows(62.0, 60.0), [(0.0, 60.0)])

    def test_hook_windows_do_not_overlap(self):
        import kinetic_social as ks
        env = [0.1] * 400
        for i in range(100, 140):
            env[i] = 1.0
        for i in range(300, 330):
            env[i] = 0.8
        hooks = ks.hook_windows(env, 10, 5.0, n=3)
        self.assertEqual(len(hooks), 3)
        self.assertTrue(all(x[1] <= y[0] for x, y in zip(hooks, hooks[1:])))
        self.assertTrue(any(a <= 10.0 < b for a, b, _ in hooks))

    def test_lyric_cue_styles(self):
        import kinetic_social as ks
        lines = [(1.0, 3.0, "hello big world")]
        words = ks.lyric_cues(lines, "word pop")
        self.assertEqual([w for _, _, w in words], ["hello", "big", "world"])
        self.assertAlmostEqual(words[-1][1], 3.0, places=2)
        kara = ks.lyric_cues(lines, "karaoke")
        self.assertEqual(kara[-1], (kara[-1][0], 3.0, "hello big world"))
        self.assertEqual(ks.lyric_cues(lines, "line"), lines)

    def test_sfx_plan_lands_riser_on_drop(self):
        import kinetic_social as ks
        ev = ks.plan_sfx([1.0, 2.0, 10.0, 11.0], drop=10.0, density=2.0)
        self.assertIn((10.0, "riser", -4, "end"), ev)
        self.assertFalse(any(c == "whoosh" and abs(t + 0.25 - 10.0) < 0.01 for t, c, _, _ in ev))

    def test_cdl_gaps_pan_crop(self):
        import kinetic_social as ks
        self.assertEqual(ks.cdl_slope((0.5, 0.5, 0.5), (0.25, 0.5, 0.01)), (1.6, 1.0, 1.6))
        self.assertEqual(ks.find_gaps([(0, 10), (12, 20)], 0, 25), [(10, 12), (20, 25)])
        self.assertEqual(ks.pan_for(0.0, 1920, 1080, 1080, 1920), ks.pan_for(-5.0, 1920, 1080, 1080, 1920))
        self.assertEqual(ks.pan_for(0.5, 1920, 1080, 1080, 1920), 0.0)
        self.assertAlmostEqual(ks.crop_center([0] * 8 + [5, 5], 0.2), 0.9)

    def test_safe_zone_png(self):
        import zlib
        import kinetic_social as ks
        data = ks.png_bytes(40, 30, ks.safe_zone_rows(40, 30, (0.1, 0.2, 0.05, 0.1)))
        self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertEqual(struct.unpack(">II", data[16:24]), (40, 30))
        raw = zlib.decompress(data[data.index(b"IDAT") + 4:-16])
        self.assertEqual(len(raw), 30 * (1 + 40 * 4))

    def test_flicker_slots(self):
        import kinetic_social as ks
        self.assertEqual(ks.flicker_slots(100, 110, 2), [(102, 104), (106, 108)])
        self.assertEqual(ks.flicker_slots(100, 107, 3), [(103, 106)])
        self.assertEqual(ks.flicker_slots(100, 105, 2), [(102, 104)])
        self.assertEqual(ks.flicker_slots(98, 106, 2), [(100, 102), (104, 106)])  # A slots of the real-camera mode
        self.assertEqual(ks.flicker_slots(100, 118, 2, ghost=True), [(100, 118)])
        self.assertEqual(ks.flicker_slots(100, 100, 2), [])

    def test_flicker_beat_sync(self):
        import kinetic_social as ks
        self.assertEqual(ks.subdivide([0, 12, 24], 2), [0, 6, 12, 18, 24])
        self.assertEqual(ks.subdivide([0, 12, 24, 36, 48], 0.5), [0, 24, 48])
        # stutter on each beat: B 2 fr, A 2 fr, B 2 fr; cut short by the next hit / the range end
        self.assertEqual(ks.beat_slots([100, 112], 120, 2, 2), [(100, 102), (104, 106), (112, 114), (116, 118)])
        self.assertEqual(ks.beat_slots([100, 103], 105, 2, 2), [(100, 102), (103, 105)])
        self.assertEqual(ks.grid_slots([100, 103, 106, 109], 112), [(103, 106), (109, 112)])
        self.assertEqual(ks.complement([(102, 104), (106, 108)], 100, 110), [(100, 102), (104, 106), (108, 110)])
        self.assertEqual(ks.parse_length("2 beats", 24, 120), 24)
        self.assertEqual(ks.parse_length("1 bar", 24, 120), 48)
        self.assertEqual(ks.parse_length("0.5", 24), 12)
        with self.assertRaises(ValueError):
            ks.parse_length("2 beats", 24)

    def test_loop_seam_ends_on_lead_in(self):
        import kinetic_social as ks
        self.assertEqual(ks.seam_slots(100, 110, 2), [(100, 102), (104, 106), (108, 110)])
        self.assertEqual(ks.seam_slots(100, 109, 2), [(100, 101), (103, 105), (107, 109)])
        self.assertEqual(ks.seam_slots(100, 110, 2, flicker=False), [(100, 110)])
        self.assertEqual(ks.seam_slots(110, 110, 2), [])

    def test_mixed_frame_rate_lengths(self):
        import resolve_compat as rc
        r = 29.97 / 23.976  # Resolve rounds 4 source frames to 5 timeline frames here
        self.assertEqual(rc.timeline_frames(4, r), 5)
        self.assertEqual([rc.timeline_frames(rc.src_frames(k, r), r) for k in (1, 2, 3, 5, 30)], [1, 2, 3, 5, 30])
        self.assertEqual(rc.timeline_frames(rc.src_frames(4, r), r), 3)  # can't hit 4: never longer
        self.assertEqual(rc.src_frames(2, 1.0), 2)

    def test_bounce_slots(self):
        import kinetic_social as ks
        self.assertEqual(ks.bounce_slots(0, 24, 6), [(0, 6, 0, False), (6, 12, 0, True),
                                                      (12, 18, 0, False), (18, 24, 0, True)])
        adv = ks.bounce_slots(100, 120, 6, advance=1)
        self.assertEqual(adv[2:], [(112, 118, 106, False), (118, 120, 110, True)])  # short last one ends where it began
        edges = [s[0] for s in ks.bounce_slots(0, 60, 6.2)]
        self.assertEqual(edges[:4], [0, 6, 12, 19])  # beat-locked float step doesn't drift

    def test_wiggle_slots_and_order(self):
        import kinetic_social as ks
        self.assertEqual(ks.wiggle_order(3), [0, 1, 2, 1])
        self.assertEqual(ks.wiggle_slots(0, 10, 3, 2), [(0, 3, 0), (3, 6, 1), (6, 9, 0), (9, 10, 1)])
        self.assertEqual([s[2] for s in ks.wiggle_slots(0, 40, 4, 4)], [0, 1, 2, 3, 2, 1, 0, 1, 2, 3])

    def test_match_shift_finds_pivot(self):
        import random
        import kinetic_social as ks
        rnd = random.Random(7)
        w, h = 120, 80
        a = bytes(rnd.randrange(256) for _ in range(w * h))
        b = bytearray(w * h)
        for y in range(h):
            for x in range(w):
                sx, sy = x - 5, y + 3  # content moves right 5, up 3
                b[y * w + x] = a[sy * w + sx] if 0 <= sx < w and 0 <= sy < h else 0
        dx, dy = ks.match_shift(a, bytes(b), w, h, 60, 40, 12, 8)
        self.assertAlmostEqual(dx, 5, delta=0.3)
        self.assertAlmostEqual(dy, -3, delta=0.3)
        self.assertAlmostEqual(ks.fit_scale(1920, 1080, 3840, 2160), 0.5)
        self.assertAlmostEqual(ks.fit_scale(1080, 1350, 3840, 2160, "scaleToCrop"), 1350 / 2160.0)


class DropdownTests(unittest.TestCase):
    def test_choice_parsing(self):
        import kinetic_tools as kt
        self.assertEqual(kt.choice_value("freeze (classic)"), "freeze")
        self.assertEqual(kt.choice_value("(random)"), "")
        self.assertEqual(kt.choice_value("0.33,0.5 (left third)"), "0.33,0.5")
        self.assertEqual(kt.field_choices("x", "Start: playhead / in-out / drop", "drop", None),
                         (["playhead", "in-out", "drop"], False, "Start"))
        self.assertEqual(kt.field_choices("x", "Work on a duplicate (yes/no)", "yes", None)[:2], (["yes", "no"], False))
        self.assertIsNone(kt.field_choices("x", "Angle B: fake / track N", "fake", None))
        self.assertIsNone(kt.field_choices("out", "Output folder", "", None))
        self.assertEqual(kt.field_choices("x", "Lines (1 / 2)", "1", ["1", "2"])[2], "Lines")
        self.assertTrue(kt.field_choices("seed", "Seed", "", ("(random)",))[1])

    def test_every_default_is_selectable(self):
        import kinetic_tools as kt
        import kinetic_social as ks
        forms = [(a[0], a[3], ks.CHOICES.get(a[0])) for _, acts in ks.TABS for a in acts]
        forms += [(k, t[1], kt.TOOL_CHOICES.get(k)) for k, t in kt.TOOLS.items()]
        for akey, fields, ch in forms:
            keys = {f[0] for f in fields}
            self.assertFalse(set(ch or {}) - keys, akey)
            for k, label, default in fields:
                c = kt.field_choices(k, label, default, (ch or {}).get(k))
                if c and not c[1]:
                    self.assertIn(default, [kt.choice_value(i) for i in c[0]], (akey, k))


if __name__ == "__main__":
    unittest.main()

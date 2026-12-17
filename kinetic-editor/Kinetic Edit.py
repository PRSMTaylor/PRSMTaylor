"""KINETIC HUB - style hub for DaVinci Resolve (Workspace > Scripts > Edit > Kinetic Edit).

Install: copy THIS file into
  %APPDATA%\\Blackmagic Design\\DaVinci Resolve\\Support\\Fusion\\Scripts\\Edit
and set REPO below. Set song + footage once (remembered), then click any style row to build and
import that look as a new timeline. Click again for a fresh variation. Use the search box to
filter, FAVS to show starred styles, and FAVOURITE to star/unstar the last style you built.
Needs scripting enabled (Preferences > System > General > External scripting = Local), ffmpeg on PATH.
"""
import json
import os
import random
import sys

for _p in ("/opt/homebrew/bin", "/usr/local/bin"):  # Resolve launches with a minimal PATH (ffmpeg/ffprobe)
    if os.path.isdir(_p) and _p not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _p + os.pathsep + os.environ.get("PATH", "")

REPO = r"E:\!Github\kinetic-editor"
try:  # written by `python kinetic_tools.py install` so the hub works on any machine
    with open(os.path.join(os.path.expanduser("~"), ".kinetic_repo"), encoding="utf-8") as _f:
        REPO = _f.read().strip() or REPO
except OSError:
    pass
CFG = os.path.join(os.path.expanduser("~"), ".kinetic_editor.json")

sys.path.insert(0, REPO)
os.chdir(REPO)
import kinetic_cli  # noqa: E402
import resolve_adapter  # noqa: E402
from kinetic_timeline import list_presets  # noqa: E402

resolve_adapter.resolve = resolve  # noqa: F821  (hand Resolve's injected object to the adapter)

DEFAULTS = {"audio": "", "footage": "resolve:selected", "secs": "60", "fxtrack": "2", "keepaudio": True, "bpm": "128", "length": "30",
            "fps": "24", "size": "1080x1350", "favs": [], "d_all": "1", "d_impact": "1", "d_gear": "1",
            "d_riser": "1", "cuts": "0.75"}
BLURBS = {"kinetic": "fast beat cuts", "festival": "rave strobe look", "cinematic": "slow, graded",
          "hybrid": "cinematic + kinetic mix", "drop_build": "build, then drop", "glitch": "stutter + shake",
          "slowburn": "long holds, slow ramps", "strobe": "invert / flash bursts",
          "paddy": "crash zooms, RGB/invert hits, slow-mo ramps"}

PURPLE = "#a855f7"
CSS = """
QWidget { background-color: #120a1c; color: #c9a7f5; font-family: Segoe UI; font-size: 12px; }
QLabel#title { color: #c084fc; font-size: 26px; font-weight: 900; letter-spacing: 3px; }
QLabel#sub { color: #6b4a8f; font-size: 10px; }
QLineEdit { background-color: #1b1129; border: 1px solid #3b2457; border-radius: 10px; padding: 6px 10px; color: #e9d5ff; }
QPushButton { background-color: #1b1129; border: 1px solid #3b2457; border-radius: 10px; padding: 8px; color: #d8b4fe; font-weight: bold; }
QPushButton:hover { border: 1px solid #a855f7; background-color: #261638; }
QPushButton#row { text-align: left; padding: 14px 16px; font-size: 13px; color: #c084fc; border: 1px solid #5b2a8c; }
QPushButton#tab_on { border: 1px solid #a855f7; color: #e9d5ff; }
"""


def load_cfg():
    try:
        with open(CFG) as f:
            return dict(DEFAULTS, **json.load(f))
    except Exception:
        return dict(DEFAULTS)


def sfx_dirs(cfg):
    return ";".join(p for p in (cfg.get("sfx", ""), cfg.get("sfx2", "")) if p.strip())


POOL_ITEMS = {}  # file path -> Resolve media pool item, so edits reuse the already-linked media


def _mpi(item):
    # Resolve proxies answer hasattr() for every name, so test callability instead
    getter = getattr(item, "GetMediaPoolItem", None)
    return getter() if callable(getter) else item


def _clip_path(item):
    mpi = _mpi(item)
    return (mpi.GetClipProperty("File Path") or "") if mpi else ""


def _folder_clips(folder, recurse):
    out = list(folder.GetClipList() or [])
    if recurse:
        for sub in folder.GetSubFolderList() or []:
            out += _folder_clips(sub, True)
    return out


def resolve_footage(text):
    """'resolve:selected' | 'resolve:folder' | 'resolve:timeline' | 'resolve:Bin Name' -> 'a;b;c' of file paths."""
    what = text.split(":", 1)[1].strip()
    project = resolve.GetProjectManager().GetCurrentProject()  # noqa: F821
    pool = project.GetMediaPool()
    key = what.lower()
    if key == "timeline":
        tl = project.GetCurrentTimeline()
        items = [i for t in range(1, (tl.GetTrackCount("video") or 0) + 1) for i in tl.GetItemListInTrack("video", t) or []]
    elif key == "selected":
        getter = getattr(pool, "GetSelectedClips", None)
        items = (getter() if callable(getter) else None) or []
        if not items:
            items = pool.GetCurrentFolder().GetClipList() or []
    elif key in ("folder", ""):
        items = _folder_clips(pool.GetCurrentFolder(), False)
    else:
        found = []

        def walk(f):
            if f.GetName() == what:
                found.append(f)
            for sub in f.GetSubFolderList() or []:
                walk(sub)
        walk(pool.GetRootFolder())
        if not found:
            raise ValueError("No media pool bin named '%s'" % what)
        items = _folder_clips(found[0], True)
    paths = []
    POOL_ITEMS.clear()
    for i in items:
        path = _clip_path(i)
        if path and os.path.isfile(path) and path not in paths:
            paths.append(path)
            POOL_ITEMS[path] = _mpi(i)
    if not paths:
        raise ValueError("No usable clips found for '%s' (%d candidates, none with an existing file path)" % (text, len(items)))
    return ";".join(paths)


SOURCES = [("Typed path / folder (use the box below)", None),
           ("Selected in Media Pool", "resolve:selected"),
           ("Current Media Pool bin", "resolve:folder"),
           ("Current timeline clips", "resolve:timeline")]


def bin_names():
    names = []
    try:
        def walk(f):
            for sub in f.GetSubFolderList() or []:
                names.append(sub.GetName())
                walk(sub)
        walk(resolve.GetProjectManager().GetCurrentProject().GetMediaPool().GetRootFolder())  # noqa: F821
    except Exception:
        pass
    return names


def browse(kind, title):
    """Native file/folder picker. kind: 'file' or 'folder'. Returns a path or ''."""
    try:
        if sys.platform == "darwin":
            import subprocess
            what = "file" if kind == "file" else "folder"
            out = subprocess.run(["osascript", "-e", 'POSIX path of (choose %s with prompt "%s")' % (what, title)],
                                 capture_output=True, text=True)
            return out.stdout.strip().rstrip("\n")
        req = fusion.RequestFile if kind == "file" else fusion.RequestDir  # noqa: F821
        return req(title) or ""
    except Exception:
        return ""


def build_and_import(cfg, style, keep_seed=None, lock="", dry=False, markers=False):
    if markers:  # match the open timeline's frame rate and, with no song, its length
        cfg = dict(cfg)
        tlcur = resolve_adapter.current_timeline(resolve.GetProjectManager().GetCurrentProject())  # noqa: F821
        if tlcur is None:
            raise ValueError("Open a timeline first")
        fps = float(tlcur.GetSetting("timelineFrameRate") or cfg["fps"])
        cfg["fps"] = str(fps)
        cfg["length"] = str(round((tlcur.GetEndFrame() - tlcur.GetStartFrame()) / fps, 2))
        if not cfg["footage"] or cfg["footage"].lower() == "resolve:selected":
            cfg["footage"] = "resolve:timeline"
    seed = random.randrange(1, 99999)
    out = os.path.join(REPO, "out", "resolve_%s_%d" % (style, seed))
    footage = cfg["footage"]
    POOL_ITEMS.clear()
    if footage.lower().startswith("resolve:"):
        footage = resolve_footage(footage)
    if os.path.isfile(footage):
        footage = "%s:%s" % (footage, cfg["secs"])
    song = cfg["audio"].strip()
    args = ["build", song or "none", "-s", footage, "-p", style, "--footage-secs", cfg["secs"] or "0",
            "--fps", cfg["fps"], "--size", cfg["size"], "--seed", str(seed), "-o", out]
    try:
        args += ["--cut-density", str(float(cfg.get("cuts", "1")))]
    except ValueError:
        pass
    if not song:  # no song: steady beat grid at the chosen BPM for the chosen length
        args += ["--bpm", str(float(cfg.get("bpm") or 128)), "--max-seconds", str(float(cfg.get("length") or 30))]
    if sfx_dirs(cfg):
        args += ["--sfx-dir", sfx_dirs(cfg)]
        for k in ("all", "impact", "gear", "riser"):
            try:
                args += ["--%s-density" % ("sfx" if k == "all" else k), str(float(cfg.get("d_" + k, "1")))]
            except ValueError:
                pass
    if cfg.get("overlays"):
        args += ["--overlay-dir", cfg["overlays"]]
    if keep_seed:
        args += ["--keep-seed", str(keep_seed), "--lock", lock or "all"]
    kinetic_cli.main(args)
    if dry:
        return seed, "preview only"
    if markers:
        return seed, resolve_adapter.markers_only(out + "/kinetic_edit.json")
    base = os.path.join(out, "kinetic_edit")
    effects = None
    keep_audio = None
    if cfg.get("keepaudio"):
        keep_audio = resolve_adapter.harvest_audio(resolve.GetProjectManager().GetCurrentProject())  # noqa: F821
    if str(cfg.get("fxtrack", "")).strip():
        effects = resolve_adapter.harvest_effects(
            resolve.GetProjectManager().GetCurrentProject(), cfg["fxtrack"].strip())  # noqa: F821
    return seed, resolve_adapter.apply(base + ".json", base + ".fcpxml", "Kinetic %s %d" % (style, seed), song or None, sfx_dirs(cfg) or None,
                                                 pool_items=dict(POOL_ITEMS), effects=effects or None, keep_audio=keep_audio)


def main():
    styles = list_presets()
    cfg = load_cfg()
    state = {"tab": "all", "last": None, "q": ""}
    ui = fusion.UIManager  # noqa: F821  (injected by Resolve)
    import kinetic_tools
    disp = kinetic_tools.guard_dispatch(bmd.UIDispatcher(ui))  # noqa: F821

    def label(s):
        return ("%s %s   -   %s" % ("*" if s in cfg["favs"] else " ", s.upper().replace("_", " "),
                                    BLURBS.get(s, "custom"))).strip()

    sources = SOURCES + [("Bin: " + n, "resolve:" + n) for n in bin_names()]
    win = disp.AddWindow({"ID": "kin", "WindowTitle": "KINETIC HUB",
                          "Geometry": [200, 40, 520, 560],
                          "StyleSheet": CSS}, [
        ui.VGroup({"Spacing": 6}, [
            ui.Label({"ID": "title", "ObjectName": "title", "Text": "KINETIC HUB", "Alignment": {"AlignHCenter": True},
                      "Weight": 0}),
            ui.TabBar({"ID": "tabs", "Weight": 0}),
            ui.Stack({"ID": "pages", "Weight": 1}, [
                ui.VGroup({"Spacing": 6}, [
                    ui.LineEdit({"ID": "search", "PlaceholderText": "Search styles..."}),
                    ui.HGroup({"Weight": 0}, [ui.Button({"ID": "t_all", "ObjectName": "tab_on", "Text": "ALL"}),
                               ui.Button({"ID": "t_fav", "Text": "FAVS"}),
                               ui.Button({"ID": "random", "Text": "SURPRISE"})]),
                    ui.Tree({"ID": "styles", "HeaderHidden": True, "MinimumSize": [200, 200], "Weight": 1,
                             "SelectionMode": "SingleSelection", "AlternatingRowColors": False}),
                    ui.Button({"ID": "apply", "Text": "APPLY SELECTED STYLE", "MinimumSize": [200, 44]}),
                    ui.Button({"ID": "markers", "Text": "JUST SET MARKERS (current timeline)", "MinimumSize": [200, 34]}),
                    ui.HGroup({"Weight": 0}, [ui.Button({"ID": "reroll", "Text": "RE-ROLL (keep locks)"}),
                               ui.Button({"ID": "fav", "Text": "FAVOURITE (last built)"})]),
                ]),
                ui.VGroup({"Spacing": 6}, [
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "audio", "Text": cfg["audio"], "PlaceholderText": "Song (optional - leave empty to use BPM + length below)"}),
                               ui.Button({"ID": "b_audio_f", "Text": "File", "Weight": 0})]),
                    ui.ComboBox({"ID": "source", "Weight": 0}),
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "footage", "Text": cfg["footage"],
                                 "PlaceholderText": "Footage: file, folder, a;b;c, or resolve:selected / resolve:BinName"}),
                               ui.Button({"ID": "b_footage_f", "Text": "File", "Weight": 0}),
                               ui.Button({"ID": "b_footage_d", "Text": "Folder", "Weight": 0})]),
                    ui.HGroup({"Weight": 0}, [ui.Label({"Text": "No song: BPM / edit length (s):", "Weight": 0}),
                               ui.LineEdit({"ID": "bpm", "Text": cfg["bpm"]}),
                               ui.LineEdit({"ID": "length", "Text": cfg["length"]})]),
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "secs", "Text": cfg["secs"], "PlaceholderText": "secs"}),
                               ui.LineEdit({"ID": "fps", "Text": cfg["fps"], "PlaceholderText": "fps"}),
                               ui.LineEdit({"ID": "size", "Text": cfg["size"], "PlaceholderText": "WxH"})]),
                    ui.HGroup({"Weight": 0}, [ui.Label({"Text": "Fast-cut amount (0.5=fewer 1=style 1.5=more):", "Weight": 0}),
                               ui.LineEdit({"ID": "cuts", "Text": cfg["cuts"]})]),
                    ui.Label({"Text": "", "Weight": 1}),
                ]),
                ui.VGroup({"Spacing": 6}, [
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "sfx", "Text": cfg.get("sfx", ""), "PlaceholderText": "SFX folder or file (optional)"}),
                               ui.Button({"ID": "b_sfx_f", "Text": "File", "Weight": 0}),
                               ui.Button({"ID": "b_sfx_d", "Text": "Folder", "Weight": 0})]),
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "sfx2", "Text": cfg.get("sfx2", ""), "PlaceholderText": "2nd SFX folder or file (optional)"}),
                               ui.Button({"ID": "b_sfx2_f", "Text": "File", "Weight": 0}),
                               ui.Button({"ID": "b_sfx2_d", "Text": "Folder", "Weight": 0})]),
                    ui.CheckBox({"ID": "keepaudio", "Text": "Keep the audio in the current timeline", "Checked": bool(cfg["keepaudio"])}),
                    ui.HGroup({"Weight": 0}, [ui.Label({"Text": "Reuse effect clips from video track # (empty = off):", "Weight": 0}),
                               ui.LineEdit({"ID": "fxtrack", "Text": cfg["fxtrack"]})]),
                    ui.HGroup({"Weight": 0}, [ui.Label({"Text": "SFX density (0=off 1=normal 2=double):", "Weight": 0}),
                               ui.LineEdit({"ID": "d_all", "Text": cfg["d_all"], "ToolTip": "overall"}),
                               ui.LineEdit({"ID": "d_impact", "Text": cfg["d_impact"], "ToolTip": "impacts on cuts"}),
                               ui.LineEdit({"ID": "d_gear", "Text": cfg["d_gear"], "ToolTip": "gear shifts"}),
                               ui.LineEdit({"ID": "d_riser", "Text": cfg["d_riser"], "ToolTip": "risers"})]),
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "overlays", "Text": cfg.get("overlays", ""),
                                 "PlaceholderText": "Overlay folder: grain/leaks (optional)"}),
                               ui.Button({"ID": "b_overlays_d", "Text": "Folder", "Weight": 0})]),
                    ui.HGroup({"Weight": 0}, [ui.LineEdit({"ID": "lock", "PlaceholderText": "Lock phrases e.g. 0,2,5"}),
                               ui.LineEdit({"ID": "qn", "Text": "3", "PlaceholderText": "queue N"}),
                               ui.LineEdit({"ID": "sname", "PlaceholderText": "new style name"})]),
                    ui.HGroup({"Weight": 0}, [ui.CheckBox({"ID": "dry", "Text": "Preview only (no import)"}),
                               ui.CheckBox({"ID": "now", "Text": "Start render now"})]),
                    ui.HGroup({"Weight": 0}, [ui.Button({"ID": "save", "Text": "SAVE STYLE"}),
                               ui.Button({"ID": "queue", "Text": "QUEUE N"})]),
                    ui.Label({"Text": "", "Weight": 1}),
                ]),
            ]),
            ui.Label({"ID": "status", "ObjectName": "sub", "Text": "Ready", "Alignment": {"AlignHCenter": True},
                      "Weight": 0}),
        ])])
    items = win.GetItems()
    for text, _ in sources:
        items["source"].AddItem(text)
    for t in ("Styles", "Source", "Advanced"):
        items["tabs"].AddTab(t)
    win.On.tabs.CurrentChanged = lambda ev: setattr(items["pages"], "CurrentIndex", ev["Index"])
    tree = items["styles"]
    tree.ColumnCount = 1
    shown_styles = []

    def refresh():
        tree.Clear()
        del shown_styles[:]
        for s in styles:
            if (state["q"] in s.lower() or state["q"] in BLURBS.get(s, "")) and \
                    (state["tab"] == "all" or s in cfg["favs"]):
                row = tree.NewItem()
                row.Text[0] = label(s)
                tree.AddTopLevelItem(row)
                shown_styles.append(s)
        items["status"].Text = "%d of %d styles" % (len(shown_styles), len(styles))

    def on_source(ev):
        value = sources[items["source"].CurrentIndex][1]
        if value:
            items["footage"].Text = value

    def on_style_click(ev):
        idx = tree.IndexOfTopLevelItem(ev["item"])
        if 0 <= idx < len(shown_styles):
            state["pick"] = shown_styles[idx]
            items["status"].Text = "Selected: %s - press APPLY" % shown_styles[idx]

    def on_markers(ev):
        if state.get("pick") in styles:
            run(state["pick"], markers=True)
        else:
            items["status"].Text = "Pick a style from the list first"

    def on_apply(ev):
        if state.get("pick") in styles:
            run(state["pick"])
        else:
            items["status"].Text = "Pick a style from the list first"

    def read_cfg():
        cfg.update({k: items[k].Text.strip('" ') for k in
                    ("audio", "footage", "fxtrack", "bpm", "length", "secs", "fps", "size", "sfx", "sfx2", "overlays",
                     "d_all", "d_impact", "d_gear", "d_riser", "cuts")})
        cfg["keepaudio"] = bool(items["keepaudio"].Checked)
        with open(CFG, "w") as f:
            json.dump(cfg, f)
        cfg["footage"] = cfg["footage"] or "resolve:selected"
        if cfg["audio"] and not os.path.isfile(cfg["audio"]):
            items["status"].Text = "Song file not found (leave it empty to build without a song)"
            return False
        if not (cfg["footage"].lower().startswith("resolve:") or os.path.exists(cfg["footage"].split(";")[0].strip('" '))):
            items["status"].Text = "Footage not found - pick a Media Pool source on the Source tab"
            return False
        return True

    def run(style, reroll=False, queue=0, markers=False):
        try:
            if not read_cfg():
                return
            if style is None:
                style = random.choice(styles)
            state["last"] = style
            dry = bool(items["dry"].Checked)
            n = max(1, queue)
            for i in range(n):
                keep = state.get("seed") if reroll else None
                print("Kinetic: building", style)
                items["status"].Text = "Building %s%s..." % (style, " %d/%d" % (i + 1, n) if queue else "")
                seed, note = build_and_import(cfg, style, keep_seed=keep, lock=items["lock"].Text.strip(), dry=dry, markers=markers)
                state["seed"] = seed
                if queue and not dry:
                    resolve_adapter.queue_render("Kinetic_%s_%d" % (style, seed),
                                                 os.path.join(REPO, "out", "renders"),
                                                 start=bool(items["now"].Checked) and i == n - 1)
            items["status"].Text = "Done: %s (seed %d). %s" % (style, state["seed"], note)
        except BaseException as e:  # kinetic_cli may call sys.exit on bad input
            import traceback
            traceback.print_exc()
            items["status"].Text = "Error: %s" % e

    def on_save(ev):
        try:
            from kinetic_timeline import save_style
            if not state.get("last") or not state.get("seed"):
                items["status"].Text = "Build something first, then save it"
                return
            p = save_style(items["sname"].Text, state["last"], state["seed"])
            items["status"].Text = "Saved style: %s (reopen hub to see it)" % os.path.basename(p)
        except BaseException as e:
            items["status"].Text = "Error: %s" % e

    def set_tab(t):
        state["tab"] = t
        refresh()

    def toggle_fav(ev):
        s = state["last"]
        if s:
            cfg["favs"] = [f for f in cfg["favs"] if f != s] if s in cfg["favs"] else cfg["favs"] + [s]
            with open(CFG, "w") as f:
                json.dump(cfg, f)
            refresh()

    def on_search(ev):
        state["q"] = items["search"].Text.strip().lower()
        refresh()

    def wire_browse(bid, field, kind, title, append=False):
        def go(ev):
            path = browse(kind, title)
            if path:
                cur = items[field].Text.strip()
                items[field].Text = (cur + ";" + path) if (append and cur and not cur.lower().startswith("resolve:")) else path
        setattr(getattr(win.On, bid), "Clicked", go)

    wire_browse("b_audio_f", "audio", "file", "Choose the song")
    wire_browse("b_footage_f", "footage", "file", "Choose a footage file", True)
    wire_browse("b_footage_d", "footage", "folder", "Choose a footage folder", True)
    wire_browse("b_sfx_f", "sfx", "file", "Choose an SFX file", True)
    wire_browse("b_sfx_d", "sfx", "folder", "Choose an SFX folder", True)
    wire_browse("b_sfx2_f", "sfx2", "file", "Choose an SFX file", True)
    wire_browse("b_sfx2_d", "sfx2", "folder", "Choose an SFX folder", True)
    wire_browse("b_overlays_d", "overlays", "folder", "Choose the overlay folder")
    win.On.styles.ItemClicked = on_style_click
    win.On.styles.ItemDoubleClicked = lambda ev: (on_style_click(ev), on_apply(ev))
    win.On.apply.Clicked = on_apply
    win.On.markers.Clicked = on_markers
    win.On.source.CurrentIndexChanged = on_source
    win.On.t_all.Clicked = lambda ev: set_tab("all")
    win.On.t_fav.Clicked = lambda ev: set_tab("fav")
    win.On.random.Clicked = lambda ev: run(None)
    win.On.fav.Clicked = toggle_fav
    win.On.reroll.Clicked = lambda ev: run(state.get("last") or random.choice(styles), reroll=True)
    win.On.save.Clicked = on_save
    win.On.queue.Clicked = lambda ev: run(state.get("last") or random.choice(styles),
                                          queue=int(items["qn"].Text or 3))
    win.On.search.TextChanged = on_search
    win.On.kin.Close = lambda ev: disp.ExitLoop()
    refresh()
    win.Show()
    disp.RunLoop()
    win.Hide()


main()

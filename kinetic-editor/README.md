# Kinetic Editor

Beat-synced **kinetic + cinematic** edit generator. Audio in â†’ timeline out (JSON / EDL / FCPXML / marker CSV) â†’ import into Resolve or Premiere; adapter scripts add speed ramps, FX markers, SFX markers, letterbox, LUT and grain.

Pure Python 3.8+ standard library (no dependencies). Audio input is WAV
(`ffmpeg -i song.mp3 -ac 1 -ar 22050 song.wav` to convert).

## Quick start

```
python kinetic_cli.py analyze song.wav
python kinetic_cli.py build song.wav -s shotA.mp4:12.5 -s shotB.mp4:30 -p hybrid --fps 24 -o out
python -m unittest test_kinetic -v
```
`-s PATH:SECONDS` gives each source's duration. Output in `out/`: `kinetic_edit.json` (master), `.edl`, `.fcpxml`, `_markers .csv`.
Options: `--bpm/--offset` (override detection), `--seed` (different random cut), `--max-seconds`, `--size 3840x2160`, `-f json edl`.

## What it generates

| Feature | How |
|---|---|
| Cut-to-beat | steady grid fitted to onset envelope (BPM + phase), cut every N beats per preset |
| Stutters | 2â€“8 frame repeats of the same source frames at cut heads |
| Speed ramps | keyframed speed curve with easing (`linear`, `ease_in`, `ease_out`, `ease_in_out`, `expo`), motion-blur flag |
| Transitions | 1â€“2 frame flash / invert, glow, shake, zoom punch (weighted, per preset) |
| Cinematic | LUT name, contrast/saturation, 2.39 letterbox, film grain |
| SFX | markers: `impact` on downbeats, `riser` before each phrase, `glitch` on stutters, `whoosh` on ramps, `hit` |

## Styles and variations

**Golden-ratio rhythm** (`"rhythm": "golden"`, on by default in kinetic/festival/hybrid and their derived styles): the edit is built in phrases of Fibonacci beat counts (`phrase_beats`, default 8/13/8/5/13). Each phrase opens with a short burst of 1-3 frame cuts, each with a colour move (`burst_fx`: invert, hue, scurve, bw, flash) and then lands on one sustained clip. The burst takes a golden-ratio share of the phrase (0.382 / 0.236 / 0.146). Letterboxing is off by default; set `"letterbox": 2.39` in a preset to enable it.

`python kinetic_cli.py styles` lists them: `kinetic`, `cinematic`, `hybrid`, `festival`, plus JSON files in `presets/` (`strobe`, `glitch`, `slowburn`, `drop_build`). Drop your own `presets/mystyle.json` (`{"base": "festival", ...}`) and it appears automatically.

Variety: every 4 bars (`phrase_bars`) a new random *energy* level (`energy` list) scales stutters/bursts/ramps/transitions, and the same transition is never used twice in a row. Make several versions at once:
```
python kinetic_cli.py build song.wav -s clip.mp4:60 -p strobe,glitch,slowburn -n 6 -o out
```
writes `out\v1_strobe`, `out\v2_glitch`, ... each with a different seed. Or run `python kinetic_menu.py` for a prompt-driven menu.

Presets: `kinetic`, `cinematic`, `hybrid`, `festival` (modelled on a reference edit: 145 BPM, 4:5 vertical, long holds broken by bursts of 1â€“3 frame cuts, strobes, crushed blacks; use `--size 720x900`). Custom: a JSON file `{"base":"kinetic","stutter_prob":0.1,"letterbox":2.39}`, passed to `-p my.json` (see `PRESETS` in `kinetic_timeline.py` for all keys).

## Import / apply

- **DaVinci Resolve**: copy `resolve_adapter.py` + `kinetic_*.py` to the Scripts folder, set `KINETIC_JSON` and run via Workspace â€º Scripts (or `python resolve_adapter.py out/kinetic_edit.json` externally). It imports the FCPXML (cuts + eased ramps), adds SFX/FX markers, punch zoom, optical-flow retime, letterbox crop and LUT (if the preset `lut` is a real file path). Grain/flash/invert/shake have no Resolve scripting API â†’ follow the green markers.
- **Premiere Pro**: simplest: File â€º Import `kinetic_edit.edl` (cuts, constant speed, locators). Or run `premiere_kinetic.jsx` (File â€º Scripts) to build the sequence from the JSON; ramps are averaged to constant speed.
- **After Effects**: run `ae_kinetic_overlay.jsx` â†’ comp with grade, flash, invert, glow, shake, punch, grain and letterbox layers timed to the edit; place over your export.
- SFX: markers mark time + type; drop your own impact/riser/glitch files at the markers.

## Power features

- **Footage**: `-s` takes a file, `PATH:SECONDS`, a folder of clips, or `a.mp4;b.mp4`. Shots don't repeat.
- **Palettes & effects in Resolve**: each style has colour palettes; palette + invert/bw/flash/hue/s-curve are baked into `.cube` LUTs (`out/.../luts`) and applied per clip.
- **Drum-pattern bursts** (`drum`: break/trap/four/dnb/stutter/roll/random), **crash zooms** (`crash_prob`; no whip pans - add those by hand). Every style gets the Paddy-style sound design (set `"sound": "off"` in a preset to disable).
- **SFX / overlays**: `--sfx-dir` (files/folders named impact, riser, glitch, whoosh...) and `--overlay-dir` (grain, leaks) are placed as layered tracks.
- **Lock & re-roll**: `--keep-seed N --lock 0,2,5` (or `all`) keeps those phrases while a new `--seed` re-rolls the rest. A text preview strip is printed after each build.
- **Save a style**: hub SAVE STYLE writes `presets/<name>.json`. `python kinetic_learn.py a.mp4 b.mp4 --save mystyle --bpm 145` learns pacing from reference edits.
- **Hub**: two-column styles, SFX/overlay folders, lock field, RE-ROLL, SAVE STYLE, QUEUE N (adds N variants to Resolve's render queue).
- Untested in real Resolve/Premiere: keyframed FCPXML transforms and overlay/SFX import.

## Status / caveats

Core engine verified by the unit tests (11 passing). The Resolve/Premiere/AE scripts could not be run in the authoring environment: treat them as unverified against your app versions (Premiere's `setSpeed` is undocumented QE DOM; Resolve property names vary by version).

## Roadmap
Spoken-cue/onset-triggered cuts, OTIO export, xmeml for Premiere ramps, SFX audio placement from a sample library, UXP panel.

**SFX density:** `--sfx-density` (all), `--impact-density`, `--gear-density`, `--riser-density` take a multiplier (0 = off, 0.5 = half, 1 = default, 2 = double); the hub has the same four fields.

**Fast-cut amount:** `--cut-density` (hub field, default 0.75) scales how many fast cuts are made: 0.5 = about a third fewer, 1 = the style's raw default, 1.5-2 = more.


## Extra Resolve tools

Run `python kinetic_tools.py install`, then use Workspace > Scripts > Edit > **Kinetic - ...**: Beat Markers, Silence Remover, Social Export Pack (Instagram 1080x1350, Reel 1080x1920, 1:1, 16:9), Clip Shuffler, Media Organizer, Proxy Batch, Gap Filler (extend clips into gaps), Speed Ramp Applier (apply to clips with a Rose marker (pick another colour in its window), every Nth clip, or all). Each opens a small window and never modifies your original timeline (they build a new one).


## Mac / Linux

The engine is plain Python (stdlib) and works on macOS. On the Mac: install Python 3 and ffmpeg (`brew install python ffmpeg`), copy or clone this folder, run `python3 kinetic_tools.py install` (installs the hub and tools into ~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Edit), set Resolve > Preferences > System > General > External scripting using = Local, and restart Resolve. Pick the Mac paths for song/footage/SFX folders in the hub (the Windows paths from the PC won't exist).

## Social Suite

**Workspace > Scripts > Edit > Kinetic - Social Suite** opens one window with a tab per area. Pick an action from the drop-down, set its fields and press **RUN**. Your settings are remembered. Actions that change grades or clips work on a copy of the timeline by default. Anything that deletes data asks you to set its Really field to `yes` first.

Options are drop-downs in the Social Suite and in the Edit-page tool windows. Fixed choices such as yes/no, start, motion, views and marker colour are pick-only. Number fields such as BPM, hold, gap, track, length and scope list common values, and you can also type your own, for example a BPM of 126 or a pivot of `0.4,0.6`. Items in brackets, like `(random)` or `(detect)`, mean blank. Only folders, file paths, titles and name patterns are still typed.

| Tab | Actions |
|---|---|
| Thumbnail | **Find best frames**: scores V1 for sharp, colourful, well-exposed frames, then saves PNGs and a contact sheet and adds THUMB markers. **Build thumbnail timeline**: 16:9 and/or 9:16 with a Text+ title you can edit on the Fusion page. **Export thumbnails**: one still per clip. |
| Short form | **Reframe to vertical**: Smart Reframe, a subject pan, or a centre crop. **Find hooks**: HOOK markers plus an optional timeline per hook. **Split into parts**: ends on a cut when one is close. Hook and part timelines are copies of the original trimmed to the range, with effects, titles and adjustment clips kept. Set `keep` to `media` for a bare re-cut instead. **Safe-zone guide**: TikTok, Reels or Shorts overlay on its own track. **Auto captions**: Studio speech-to-text. **Flicker cut**: alternates two angles in 2-frame flashes, synced to the song's beat. It detects the BPM from the song under the range, or you can type it in. Choose a stutter on every 1/4 (or 1/2, 1/8, 1/16) note, or switching on every note. Angle B is either a fake angle (the same clip punched in 1.08x, rotated 1.5°, nudged and slipped 2 frames, with the grade copied) or a synced second camera on track N. The pieces go on a pink track above the footage, on a duplicate of the timeline. Keep it short: fast flicker can bother photosensitive viewers. **Seamless loop**: a new timeline cut to a whole number of bars from DROP (8 by default), snapped to the beat, so the song restarts on the downbeat when Instagram replays it. Over the last beat it flickers in the footage from just before the first frame and ends on it, so the restart doesn't show. In/Out is set for rendering. **Bounce stutter**: a boomerang stutter. Short pieces (0.2 s, or a 1/8 note to lock them to the beat) play forward, then the same piece reversed, over and over, so it reads like two cameras. Forward pieces get a halation or bloom glow and reversed ones go darker like a photo frame. Both are Fusion comps you can tweak on the Fusion page. Use hold to stay on one moment, or advance to creep forward. Its frame drop and smear options add the low-shutter look below. **Frame drop / shutter drag**: a low-shutter-speed look. Each frame is held for N frames, so motion steps choppily, and the frames before it are blended in like a long exposure. It's a Fusion comp on a copy of the range. Smear 1 gives a crisp frame drop. **Wiggle 3D**: wiggle stereoscopy. It flips between 2 to 4 frozen views of the same moment a few frames apart (A B A B, or A B C B), shifted so the subject at the pivot stays locked while the background swings around it. The parallax comes from the camera moving, so it works best on a smooth sideways move or orbit past a sharp, still subject. Auto picks the frame gap from the measured parallax. A note value (1/16) locks the wiggle to the beat. Live keeps the footage playing, and reverse plays the range backwards while it wiggles. Glow-dark adds the halation and dark-photo looks. It warns when there's too little parallax, when the pivot lock is weak, or when the views flash in brightness. |
| Long form | **YouTube chapters**: writes the chapter list for your description (first chapter at 0:00, each at least 10 s). It uses your Cocoa markers, or any named markers. If there are none, it finds the sections in the music, starting at the DROP, and adds Cocoa markers you can rename before running it again. |
| Lyric video | Song on A1, background clips cut on the beat, lyrics as Text+ titles on a "Lyrics" track, markers or subtitles. Styles: line, karaoke, word pop, lower third. Also writes an SRT. |
| Sound bed | Riser into the drop, impact on it, whooshes into cuts and hits on your markers, using your hub SFX folders. Mixed to one WAV on an "SFX BED" track. |
| Color | Apply a kinetic palette or a .cube LUT, match shots to the clip under the playhead (CDL), apply a .drx, copy the grade to all, or reset. Scope: all, before or after the drop, or a single track. |
| Workflow | Standard bins, other-aspect timelines, "KS ..." H.264/H.265 render presets, render queue (hook and part timelines render only their own range), dated .drp backup to `~/Movies/Kinetic Backups`, and timeline cleanup (preview first). |
| Publish | **Export for every platform**: one render per file the platforms need. TikTok, Reels and Shorts share a 9:16 file, and YouTube and X share a 16:9 file. It reuses a `<name> 9x16` style timeline if you already made one, otherwise it makes a reframed copy. It also turns off the safe-zone guide and warns when a platform's length limit is passed. |
| Preflight | Offline media, Text+ fonts that aren't installed, V1 gaps, flash frames, disabled clips and tracks, fps and size mismatches, a safe-zone track left on, and an optional black-frame scan. Adds red markers and writes a report. |

Resolve 21 places one frame fewer than older versions when a script adds a clip. `resolve_compat.py` checks this once per session and corrects every tool, so cuts butt together with no missing frames.

Text is drawn with Fusion Text+ because Homebrew ffmpeg has no drawtext. The default font is Arial because Resolve on the Mac doesn't bundle Open Sans.

## DJ Drop template

Drop your song, apartment-DJ clips, stage/festival clips and lyrics into `templates/dj_drop/{song,apartment,stage,lyrics}` and run `Kinetic - DJ Drop Template` in Resolve. It auto-detects the drop (or type it), plays apartment clips until the drop on beat-locked cuts, then fast stage cuts, and adds DROP/lyric markers, Text+ titles and a `timeline_lyrics.srt`. Unverified inside Resolve (title insertion and song trimming are best-effort).

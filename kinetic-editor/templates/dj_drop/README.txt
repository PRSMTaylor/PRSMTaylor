DJ DROP TEMPLATE - drop your files here, then run  Workspace > Scripts > Edit > "Kinetic - DJ Drop Template".

  song/        the track (wav/mp3/m4a...). First file is used.
  apartment/   you DJing at home - plays until the drop
  stage/       you on stage / festival - plays from the drop
  lyrics/      .lrc or .srt (exact timing) or .txt (one line per row, laid on the beat from the drop)

The drop is auto-detected (or type it, e.g. 1:05). Cuts all land on beats and the drop is a cut.
Output: new timeline "DJ Drop", a red DROP marker, cyan lyric markers, Text+ titles, and
lyrics/timeline_lyrics.srt (File > Import > Subtitle for exactly-timed text).

SYNC: your recorded clips keep their live audio of the song. The tool matches that audio to your clean
WAV in song/, finds where each clip sits in the song, and cuts so picture and the studio audio line up
(the WAV is the only audio on the timeline). Clips that can't be matched fall back to random placement.

EXAMPLES: put your finished edits in examples/. The tool measures them (shot length before vs after the
drop, build-up length) and uses that as the pacing when the Beats/Lead fields are blank. It re-learns
automatically when you add examples. Type values in the fields to override.

CLIPS YOU ADDED IN DAVINCI: make media pool bins named "Apartment" and "Stage" (or select clips and type
"selected" in the field, or "bin:MyBin"). No file copying needed.

TWO SONGS: every WAV in song/ gets its own timeline ("DJ Drop - songname"). Type part of a name to build just one.

STYLES + SONG PICKER: the tool window has a Style list (Slow burn > Kinetic, Full apartment > Kinetic, Every beat,
Build up, Held stage ..., Learned from my examples) and a Song list (auto-detect from the apartment clips, all songs,
or one song). Fields left blank use the style; type a value to override it.

Extras: 'Golden kinetic' styles phrase stage cuts as bursts + holds on the golden ratio. With 2+ songs, apartment clips are sorted per song (audio match + lighting). 'connect' = yes overlaps clips slightly so there are no gaps.

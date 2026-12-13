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

// Premiere Pro (ExtendScript) adapter.
// File > Scripts > Run Script File... (Premiere 2022+, or run from Adobe ExtendScript Toolkit / VS Code).
// Reads kinetic_edit.json, imports the source media, builds a sequence of cuts/stutters,
// applies constant-rate speed (ramps are approximated by their average rate) and adds
// SFX / FX markers. Alternative that needs no script: File > Import kinetic_edit.edl.
(function () {
    var f = File.openDialog("Select kinetic_edit.json", "JSON:*.json");
    if (!f) return;
    f.open("r"); var txt = f.read(); f.close();
    var tl = eval("(" + txt + ")");

    app.enableQE();
    var proj = app.project;
    function secs(frames) { return frames / tl.fps; }

    var items = [];
    for (var i = 0; i < tl.sources.length; i++) {
        proj.importFiles([tl.sources[i].path], true, proj.getInsertionBin(), false);
        var found = null;
        var root = proj.rootItem;
        for (var j = 0; j < root.children.numItems; j++) {
            var ch = root.children[j];
            var base = tl.sources[i].path.split(/[\\\/]/).pop();
            if (ch.name === base) { found = ch; break; }
        }
        if (!found) { alert("Could not find imported item for " + tl.sources[i].path); return; }
        items.push(found);
    }

    var seq = proj.createNewSequence("Kinetic Edit", "kinetic" + new Date().getTime());
    var track = seq.videoTracks[0];

    for (var c = 0; c < tl.clips.length; c++) {
        var clip = tl.clips[c], item = items[clip.source];
        item.setInPoint(secs(clip.src_in), 4);
        item.setOutPoint(secs(clip.src_in + clip.src_dur), 4);
        track.overwriteClip(item, secs(clip.rec_in));
    }

    // Speed: QE DOM (undocumented) - rate = source frames / timeline frames.
    try {
        var qeTrack = qe.project.getActiveSequence().getVideoTrackAt(0);
        for (var k = 0; k < tl.clips.length; k++) {
            var cc = tl.clips[k];
            if (cc.src_dur !== cc.rec_dur) {
                qeTrack.getItemAt(k).setSpeed(cc.src_dur / cc.rec_dur * 100, "", false, true, false);
            }
        }
    } catch (e) { $.writeln("Speed pass skipped: " + e); }

    for (var m = 0; m < tl.markers.length; m++) {
        var mk = seq.markers.createMarker(secs(tl.markers[m].frame));
        mk.name = "SFX " + tl.markers[m].name;
        mk.end = secs(tl.markers[m].frame + Math.max(1, tl.markers[m].dur));
    }
    for (var c2 = 0; c2 < tl.clips.length; c2++) {
        var effs = tl.clips[c2].effects;
        for (var e2 = 0; e2 < effs.length; e2++) {
            var fm = seq.markers.createMarker(secs(tl.clips[c2].rec_in + effs[e2].offset));
            fm.name = "FX " + effs[e2].kind;
        }
    }
    alert("Kinetic Edit sequence built: " + tl.clips.length + " clips.");
})();

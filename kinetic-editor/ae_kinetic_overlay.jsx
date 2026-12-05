// After Effects adapter: builds a comp with kinetic overlays from kinetic_edit.json.
// File > Scripts > Run Script File... Put the rendered/edited footage under the comp
// (or drop the generated overlay comp over your NLE export). Creates adjustment/solid layers for
// flash, invert, glow, shake, punch, plus letterbox bars, film grain and a colour-grade layer.
(function () {
    var f = File.openDialog("Select kinetic_edit.json", "JSON:*.json");
    if (!f) return;
    f.open("r"); var tl = eval("(" + f.read() + ")"); f.close();

    app.beginUndoGroup("Kinetic overlays");
    var dur = tl.total_frames / tl.fps;
    var comp = app.project.items.addComp("Kinetic Overlays", tl.width, tl.height, 1, dur, tl.fps);
    function t(frames) { return frames / tl.fps; }
    function fx(layer, match) {
        try { return layer.property("Effects").addProperty(match); } catch (e) { return null; }
    }
    function adj(name, start, len) {
        var l = comp.layers.addSolid([1, 1, 1], name, tl.width, tl.height, 1, dur);
        l.adjustmentLayer = true; l.startTime = 0; l.inPoint = t(start); l.outPoint = t(start + len);
        return l;
    }

    // colour grade over everything
    var g = comp.layers.addSolid([1, 1, 1], "Grade", tl.width, tl.height, 1, dur);
    g.adjustmentLayer = true;
    var curves = fx(g, "ADBE Brightness & Contrast 2");
    if (curves) { try { curves.property("Contrast").setValue((tl.grade.contrast - 1) * 100); } catch (e) {} }
    var sat = fx(g, "ADBE HUE SATURATION");
    if (sat) { try { sat.property("Master Saturation").setValue((tl.grade.saturation - 1) * 100); } catch (e) {} }

    // clip effects
    for (var i = 0; i < tl.clips.length; i++) {
        var c = tl.clips[i];
        for (var j = 0; j < c.effects.length; j++) {
            var e = c.effects[j], s = c.rec_in + e.offset;
            if (e.kind === "flash") {
                var w = comp.layers.addSolid([1, 1, 1], "Flash", tl.width, tl.height, 1, dur);
                w.inPoint = t(s); w.outPoint = t(s + e.dur);
                w.property("Opacity").setValueAtTime(t(s), 100);
                w.property("Opacity").setValueAtTime(t(s + e.dur), 0);
            } else if (e.kind === "invert") {
                fx(adj("Invert", s, e.dur), "ADBE Invert");
            } else if (e.kind === "glow") {
                fx(adj("Glow", s, e.dur), "ADBE Glo2");
            } else if (e.kind === "shake") {
                var sh = adj("Shake", s, e.dur);
                var tr = fx(sh, "ADBE Geometry2"); // Transform effect: scale pulse only, no X/Y movement
                if (tr) {
                    try { tr.property("Scale").expression =
                        "value + wiggle(20," + Math.min(8, (e.params.amplitude_px || 30) / 6) + ")[0] - value"; } catch (x) {}
                }
            } else if (e.kind === "punch") {
                var pl = adj("Punch", s, e.dur);
                var tp = fx(pl, "ADBE Geometry2");
                if (tp) {
                    try {
                        var sc = tp.property("Scale");
                        sc.setValueAtTime(t(s), 100);
                        sc.setValueAtTime(t(s + e.dur / 2), (e.params.scale || 1.12) * 100);
                        sc.setValueAtTime(t(s + e.dur), 100);
                    } catch (x) {}
                }
            }
        }
    }

    // film grain
    if (tl.grain > 0) {
        var gr = comp.layers.addSolid([0.5, 0.5, 0.5], "Film grain", tl.width, tl.height, 1, dur);
        gr.blendingMode = BlendingMode.OVERLAY; gr.property("Opacity").setValue(tl.grain * 100);
        var n = fx(gr, "ADBE Noise"); // Noise effect
        if (n) { try { n.property("Noise Amount").setValue(60);
                 n.property("Use Color Noise").setValue(0); } catch (x) {} }
    }

    // letterbox
    if (tl.letterbox > 0) {
        var bar = Math.max(0, (tl.height - tl.width / tl.letterbox) / 2);
        for (var b = 0; b < 2; b++) {
            var s2 = comp.layers.addSolid([0, 0, 0], "Letterbox", tl.width, bar, 1, dur);
            s2.property("Position").setValue([tl.width / 2, b === 0 ? bar / 2 : tl.height - bar / 2]);
        }
    }
    g.moveToBeginning();
    app.endUndoGroup();
})();

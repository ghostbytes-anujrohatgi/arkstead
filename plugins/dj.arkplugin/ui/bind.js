// Joins the console design (builder.js, drawn by dc.js) to the real decks (engine.js): window.DJ answers the
// design's questions (what's on deck A, where is the EQ knob, what's up next), live controls drive the engine, a frame
// loop draws waveforms, meters and platters, and the library drawer finds songs. Consoles are saved in dj.db.
"use strict";
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
let C = null, saved = [], liveStart = 0, note = "";
E.note = t => { note = t || ""; const n = $("#djnote"); if (n) { n.textContent = note; n.hidden = !note; } };
E.decks = 2;

// ================================================================ what the design asks
const EQ = { High: "hi", Hi: "hi", Mid: "mid", Low: "lo", Filter: "filter" };
const FXN = { Echo: "echo", Reverb: "rev", Filter: "flt", Flanger: "flang" };
const decksOf = d => d === "M" ? ["A", "B"] : [d];
const knobGet = (d, t, n) => {           // 0…1 for drawing
  const k = D[d === "M" ? "A" : d] || D.A, p = k.p;
  if (t === "eq" || t === "filter") { const q = EQ[n]; if (!q) return .5; return q === "filter" ? (p.filter + 1) / 2 : (p[q] + 26) / 32; }
  if (t === "fx") return FXN[n] ? p.fxMix : n === "Time" ? p.fxTime : p.fxFb ?? .45;
  if (t === "levels") return n === "Master" ? (E.masterDb + 24) / 30 : .5;
  return .5;
};
function knobSet(d, t, n, v) {
  for (const id of decksOf(d)) { const k = D[id], p = k.p;
    if (t === "eq" || t === "filter") { const q = EQ[n]; if (!q) return; if (q === "filter") p.filter = Math.abs(v - .5) < .02 ? 0 : v * 2 - 1; else p[q] = v * 32 - 26; k.mixer(); }
    else if (t === "fx") { if (FXN[n]) p.fxMix = v; else if (n === "Time") p.fxTime = v; else { p.fxFb = v; } k.fx(); if (k.g) k.g.fb.gain.value = .85 * (p.fxFb ?? .45); }
    else if (t === "levels") { if (n === "Master") setMaster(v * 30 - 24); else return "two"; }
  }
}
const camOf = s => { const a = songCache.get(s.path); return a && a.camelot; };
const playingDeck = () => DECKS.map(k => D[k]).filter(d => d.playing).sort((a, b) => (b.p.fader * (b.xfg ?? 1)) - (a.p.fader * (a.xfg ?? 1)))[0];
const fitColour = s => { const a = songCache.get(s.path), o = playingDeck() || D.A; if (!a || !o.info) return "rgba(128,128,128,.5)";
  const bpmOk = !o.effBpm || !a.bpm || [1, 2, .5].some(m => Math.abs(a.bpm * m / o.effBpm - 1) < .06);
  return camFits(o.info.camelot, a.camelot) && bpmOk ? "#5fd39a" : bpmOk ? "#ffc24a" : "rgba(128,128,128,.5)"; };
const hms = s => { s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s % 60).padStart(2, "0"); };
const LOOPS = [.25, .5, 1, 2, 4, 8, 16, 32], JUMPS = [-16, -4, -1, 1, 4, 16, -32, 32];
window.DJ = {
  consoles(examples) {                   // yours, then the design's starting consoles you haven't changed
    const mine = new Map(saved.map(c => [c.id, c]));
    const own = c => Object.assign({ last: "never" }, examples.find(e => e.id === c.id) || {}, Object.fromEntries(Object.entries(c).filter(([, v]) => v != null)));
    return examples.map(e => mine.has(e.id) ? own(mine.get(e.id)) : Object.assign({}, e, { last: "never" })).concat(saved.filter(c => !examples.some(e => e.id === c.id)).map(own));
  },
  deck: d => D[d] || D.A,
  bars(d, n, tint, wb) {                 // the design's deck display: n bars over the whole song, played part in the deck colour
    n = Math.max(8, Math.round(n)); const k = D[d];
    if (!k || !k.over) return Array.from({ length: n }, () => ({ h: 8, c: wb }));
    const pk = k.over.peaks, per = pk.length / n, out = []; let mx = 0;
    const v = Array.from({ length: n }, (_, i) => { let m = 0; for (let j = Math.floor(i * per), e = Math.max(j + 1, Math.floor((i + 1) * per)); j < e && j < pk.length; j++) if (pk[j] > m) m = pk[j]; if (m > mx) mx = m; return m; });
    const split = Math.round(k.pos() / k.buf.duration * n);
    for (let i = 0; i < n; i++) out.push({ h: Math.round(12 + 86 * (mx ? v[i] / mx : 0)), c: i < split ? tint : wb });
    return out;
  },
  drops(d) { const k = D[d]; return k && k.buf ? k.cues.filter(t => t != null).map(t => Math.round(t / k.buf.duration * 1000) / 10) : []; },   // hot cues, as markers
  waveCap(d) { const k = D[d]; if (!k || !k.song) return "empty"; if (k.loading) return "loading…"; return k.bpm ? k.effBpm.toFixed(1) + " · " + (k.info.camelot || "—") : "—"; },
  beat: d => beatCss(d),
  spkOn: () => !!getAir(),
  spkLabel(form) { const n = spkNames(); return !n.length ? (form === "phone" ? "🔈" : "Speakers") : form === "phone" ? "🔊 " + n.length : "🔊 " + (n.length === 1 ? n[0] : n.length + " speakers"); },
  openSpeakers() { openLib("speakers"); },
  lit(t, d, b) { const k = D[d] || D.A;
    if (t === "transport") return b === "▶" ? k.playing : b === "SYNC" ? !!k.synced : false;
    if (t === "loop") return b === "LOOP" ? !!(k.loop && k.loop.on) : b === "ROLL" ? !!k._roll : false;
    if (t === "recorder") return !!getRec();
    if (t === "autofade") return !!DJ._fading;
    return false; },
  rec: () => !!getRec(), recTime: () => hms(recSecs()),
  pads(d, md, pads, named, cue) { const k = D[d] || D.A;
    pads.forEach((p, j) => { p.ctl = "pad:" + d + ":" + j + ":" + md;
      if (md === "cue") { const set = k.cues[j] != null; p.lit = set ? "lit" : ""; if (!named) { p.c = set ? cue[j % 8] : "transparent"; } }
      else if (md === "loop") p.lit = k.loop && k.loop.on && Math.abs(k.loop.beats - LOOPS[j]) < 1e-6 ? "lit" : "";
      else p.lit = ""; }); },
  knob: (d, t, n) => clamp(knobGet(d, t, n), 0, 1),
  fxType(d, type) { for (const id of decksOf(d)) { const k = D[id]; if (k.p.fxType !== type) { k.p.fxType = type; k.fxRoute && k.g && k.fxRoute(); } } },
  faderV: (t, d) => { const k = D[d === "M" ? "A" : d] || D.A; return t === "tempo" ? .5 + k.tempo / k.range / 2 : k.p.fader; },
  xf: () => (E.xf + 1) / 2,
  next(n) { if (!upNext.length) return [{ t: "Empty. Tap here to find songs, then + to add them", bpm: "", k: "", fit: "transparent", ctl: "next:" }];
    return upNext.slice(0, n).map((s, i) => { const a = songCache.get(s.path); return { t: s.title || s.path.split("/").pop(), bpm: a && a.bpm ? a.bpm.toFixed(1) : "—", k: (a && a.camelot) || "—", fit: fitColour(s), ctl: "next:" + i }; }); },
  bigLines(t, x, opt, rh, fsBig, tint, lines) {   // the design's own lines (sizes, colours, wording), with the real text put in
    if (!lines) return lines; lines = lines.map(l => Object.assign({}, l));
    const name = k => k.song ? k.song.title || k.song.path.split("/").pop() : "Nothing loaded";
    if (t === "now") {
      if (opt(x, "show") === "both" && rh >= 2 && lines.length > 1) { lines[0].t = "A · " + name(D.A); lines[1].t = "B · " + name(D.B); return lines; }
      const k = playingDeck() || D.A; lines[0].t = name(k);
      if (lines[1]) lines[1].t = [k.song && k.song.artist, k.buf ? hms(k.buf.duration - k.pos()) + " left" : ""].filter(Boolean).join(" · ") || "Load a song to start";
      return lines;
    }
    const s = opt(x, "show"), now = new Date(), clock = String(now.getHours()).padStart(2, "0") + ":" + String(now.getMinutes()).padStart(2, "0");
    const k = playingDeck(), left = k && k.buf ? hms(k.buf.duration - k.pos()) : "–:––";
    const endH = { "2300": 23, "0000": 24, "0100": 25 }[opt(x, "end")], endT = { "2300": "23:00", "0000": "00:00", "0100": "01:00" }[opt(x, "end")];
    const end = new Date(now); end.setHours(endH, 0, 0, 0); const setLeft = (end - now) / 1000;
    if (s === "clock") { lines[0].t = clock; return lines; }
    if (s === "track") { lines[0].t = left; return lines; }
    lines[0].t = clock;
    if (lines[1]) lines[1].t = (endT ? "set ends " + endT + " · " + (setLeft > 0 ? hms(setLeft) : "0:00") + " left · " : "") + "song " + left;
    return lines;
  },
  tempoTxt: d => { const k = D[d] || D.A; return (k.tempo >= 0 ? "+" : "−") + Math.abs(k.tempo * 100).toFixed(1) + "%"; },
  remTxt: d => { const k = D[d] || D.A; return k.buf ? "−" + fmt(k.buf.duration - k.pos()) : "—"; },
  setTime: () => liveStart ? hms((Date.now() - liveStart) / 1000) : "0:00",
  outputNote: () => "Sound: this device's own output (speakers, headphones or a USB interface). AirPlay can't carry the decks.",
  goLive(record) { liveStart = Date.now(); audio().catch(() => {}); try { arkstead.fullscreen(); } catch (e) {} if (record) recStart().catch(e => arkstead.toast(e.message)); },
  stopAll() { for (const k of DECKS) D[k].pause(); try { arkstead.exitFullscreen(); } catch (e) {} },
};

// ================================================================ live controls
const isLive = el => !!el.closest('section.grid[aria-label="Live console"]');
const redraw = () => C && C.__dc.schedule();
E.listeners.add(redraw);

// ================================================================ feel (from the design's DJAmbient board): clicks, moving light, beat pulse
// Clicks play on their own little audio path straight to the speakers, so they are never in the master or a recording.
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
let clickCtx = null;
function click(hi, quiet) {
  if (!C || C.state.clicks === false) return;
  try { const X = clickCtx || (clickCtx = new (window.AudioContext || window.webkitAudioContext)()), len = Math.floor(X.sampleRate * 0.012);
    const b = X.createBuffer(1, len, X.sampleRate), d = b.getChannelData(0); for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 6);
    const src = X.createBufferSource(), f = X.createBiquadFilter(), g = X.createGain(); f.type = "bandpass"; f.frequency.value = hi ? 3200 : 1800; g.gain.value = quiet ? .12 : .3;
    src.buffer = b; src.connect(f); f.connect(g); g.connect(X.destination); src.start(); } catch (e) {}
  try { navigator.vibrate && navigator.vibrate(quiet ? 4 : 8); } catch (e) {}
}
const detent = new WeakMap();                       // knobs tick softly every 1/20 of a turn
function knobTick(el, v) { const s = Math.round(v * 20); if (detent.get(el) !== s) { if (detent.has(el)) click(true, true); detent.set(el, s); } }
// Light that moves: Pointer follows the mouse or finger; Tilt uses the device's tilt when it has one, else the design's slow sway.
let lightQ = null, tilted = false;
function setLight(x, y) { const busy = !!lightQ; lightQ = [x, y]; if (busy) return;
  requestAnimationFrame(() => { const [lx, ly] = lightQ; lightQ = null; if (C) C.setState({ lx, ly }); }); }
addEventListener("pointermove", e => { if (!C || C.state.light !== "pointer" || calm()) return;
  setLight(clamp(e.clientX / innerWidth * 2 - 1, -1, 1), clamp(e.clientY / innerHeight * 2 - 1, -1, 1)); });
addEventListener("deviceorientation", e => { if (!C || C.state.light !== "tilt" || calm() || e.gamma == null) return;
  if (!tilted) { tilted = true; C.stopSway(); }
  setLight(clamp(e.gamma / 30, -1, 1), clamp((e.beta - 45) / 30, -1, 1)); });
addEventListener("pointerdown", () => {             // iPhone and iPad ask once, after a tap, before sharing tilt
  if (C && C.state.light === "tilt" && !tilted && window.DeviceOrientationEvent && DeviceOrientationEvent.requestPermission) DeviceOrientationEvent.requestPermission().catch(() => {}); }, { passive: true });
function beatCss(d) {                              // the playing deck's play button pulses on its beat; the template puts this in its style
  const k = D[d]; if (!k || !k.playing || !k.bpm || !C || C.state.view !== "live" || calm()) { if (k) k._bk = null; return ""; }
  const per = 60 / k.effBpm, key = per.toFixed(4);
  if (k._bk !== key) { k._bk = key; k._bn = (k._bn || 0) + 1;      // a new tempo starts a fresh animation, in phase with the beat grid
    const ph = (((k.pos() - k.beat0) / (60 / k.bpm)) % 1 + 1) % 1; k._bs = "animation:djbeat" + (k._bn % 2) + " " + per.toFixed(4) + "s ease-out " + (-ph * per).toFixed(3) + "s infinite"; }
  return k._bs;
}
setInterval(() => {                                 // keep the sway in step with the Light setting
  if (!C) return; const L = C.state.light;
  if (L === "tilt" && !tilted && !C._raf && !calm()) C.startSway(); else if ((L !== "tilt" || tilted || calm()) && C._raf) C.stopSway();
}, 400);
function dragValue(el, e, get, set, axis) {        // knobs: drag up/down; faders: follow the finger along the track
  el.setPointerCapture(e.pointerId); const r = el.getBoundingClientRect(), y0 = e.clientY, v0 = get();
  const move = ev => { let v;
    if (axis === "knob") v = v0 + (y0 - ev.clientY) / (ev.shiftKey ? 600 : 160);
    else if (axis === "h") v = (ev.clientX - r.left - 8) / (r.width - 16);
    else v = 1 - (ev.clientY - r.top - 8) / (r.height - 16);
    set(clamp(v, 0, 1)); };
  if (axis !== "knob") move(e);
  const up = () => { el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); el.removeEventListener("pointercancel", up); redraw(); };
  el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up);
}
const showKnob = (el, v) => { knobTick(el, v); el.style.setProperty("--a", Math.round(-135 + v * 270) + "deg"); el.style.setProperty("--p", Math.round(v * 100)); };
let lastTap = { el: null, t: 0 }, holdT = null;
document.addEventListener("pointerdown", async e => {
  const el = e.target.closest("[data-ctl]"); if (!el || !el.dataset.ctl || !isLive(el)) return;
  const [kind, d, a, b] = el.dataset.ctl.split(":"), k = D[d === "M" ? "A" : d];
  e.preventDefault();
  if (kind !== "knob" && kind !== "fader" && kind !== "tempo" && kind !== "xf" && kind !== "jog") click(kind === "pad");
  const dbl = lastTap.el === el && performance.now() - lastTap.t < 320; lastTap = { el, t: performance.now() };
  await audio().catch(() => {});
  if (kind === "knob") {
    if (dbl) { knobSet(d, a, b, a === "levels" && b === "Master" ? .8 : a === "fx" ? 0 : (a === "eq" && b !== "Filter" ? 26 / 32 : .5)); showKnob(el, knobGet(d, a, b)); return redraw(); }
    if (a === "levels" && b !== "Master") return arkstead.toast("Headphone cue and booth need a second sound output, which comes in a later version. Master works now.");
    return dragValue(el, e, () => knobGet(d, a, b), v => { knobSet(d, a, b, v); showKnob(el, v); }, "knob");
  }
  if (kind === "fader") return dragValue(el, e, () => k.p.fader, v => { k.p.fader = v; k.mixer(); el.style.setProperty("--v", Math.round(v * 100)); });
  if (kind === "tempo") { if (dbl) { k.setTempo(0); return; } return dragValue(el, e, () => .5 + k.tempo / k.range / 2, v => { k.tempo = (v - .5) * 2 * k.range; k.synced = false; k.setRate(); el.style.setProperty("--v", Math.round(v * 100)); }); }
  if (kind === "xf") return dragValue(el, e, () => (E.xf + 1) / 2, v => { E.xf = Math.abs(v - .5) < .015 ? 0 : v * 2 - 1; applyXf(); el.style.setProperty("--v", Math.round(v * 100)); }, "h");
  if (kind === "xy") { const r = el.getBoundingClientRect(); el.setPointerCapture(e.pointerId);
    const mv = ev => { const x = clamp((ev.clientX - r.left) / r.width, 0, 1); for (const id of decksOf(d)) { D[id].p.filter = Math.abs(x - .5) < .04 ? 0 : x * 2 - 1; D[id].mixer(); }
      el.querySelector("b").style.left = x * 100 + "%"; el.querySelector("b").style.top = clamp((ev.clientY - r.top) / r.height, 0, 1) * 100 + "%"; };
    mv(e); const up = () => { el.removeEventListener("pointermove", mv); el.removeEventListener("pointerup", up); }; el.addEventListener("pointermove", mv); el.addEventListener("pointerup", up); return; }
  if (kind === "transport") {
    if (a === "▶") return k.play(); if (a === "CUE") return k.cueBtn(); if (a === "SYNC") return k.synced ? (k.synced = false, redraw()) : k.sync();
    return arkstead.toast(a === "KEY" ? "Key lock (tempo without pitch) comes in a later version." : "Slip comes in a later version.");
  }
  if (kind === "loop") { const len = +b || 4;
    if (a === "LOOP") return k.loop && k.loop.on ? k.loopOff() : k.beatLoop(len);
    if (a === "◀") return k.jump(-len); if (a === "▶" || a === "⇥") return k.jump(len);
    if (a === "ROLL") { if (!k.buf || !k.bpm) return; const p0 = k.pos(), t0 = E.ctx.currentTime; k._roll = true; k.beatLoop(1);
      const up = () => { removeEventListener("pointerup", up); k._roll = false; k.loopOff(); k.seek(p0 + (E.ctx.currentTime - t0) * k.rate); }; addEventListener("pointerup", up); return; }
  }
  if (kind === "pad") { const j = +a;
    if (b === "cue") { if (k.cues[j] != null) { clearTimeout(holdT); holdT = setTimeout(() => { k.hot(j, true); arkstead.toast("Hot cue " + (j + 1) + " deleted."); holdT = "done"; }, 650);
        const up = () => { removeEventListener("pointerup", up); if (holdT !== "done") { clearTimeout(holdT); k.hot(j); } holdT = null; }; addEventListener("pointerup", up); return; }
      return k.hot(j); }
    if (b === "loop") return k.beatLoop(LOOPS[j]);
    if (b === "jump") return k.jump(JUMPS[j]);
    return arkstead.toast("Sample pads come in a later version.");
  }
  if (kind === "kill") { const q = a === "K" ? "L" : a;
    if (q === "SWAP" || q === "⇄") { const o = k.other(); k.kill.L = !k.kill.L; o.kill.L = !k.kill.L; k.mixer(); o.mixer(); return redraw(); }
    k.kill[q] = !k.kill[q]; k.mixer(); el.classList.toggle("lit", k.kill[q]); return; }
  if (kind === "recorder") return getRec() ? recStop() : recStart().catch(er => arkstead.toast(er.message));
  if (kind === "autofade") { DJ._fading = true; autoFade(b || 16); setTimeout(() => { DJ._fading = false; redraw(); }, 400); return redraw(); }
  if (kind === "mic") return arkstead.toast("The mic comes in a later version.");
  if (kind === "next") { if (!d) return openLib("search"); const i = +d;
    clearTimeout(holdT); holdT = setTimeout(() => { upNext.splice(i, 1); E.changed("next"); arkstead.toast("Taken off Up next."); holdT = "done"; }, 650);
    const up = () => { removeEventListener("pointerup", up); if (holdT !== "done") { clearTimeout(holdT); loadNext(i)?.catch?.(er => arkstead.toast(er.message)); } holdT = null; }; addEventListener("pointerup", up); return; }
  if (kind === "jog") { if (!k.buf) return; const r = el.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const ang = ev => Math.atan2(ev.clientY - cy, ev.clientX - cx), edge = Math.hypot(e.clientX - cx, e.clientY - cy) > r.width * .36;
    let a0 = ang(e), t0 = performance.now(), acc = 0; el.setPointerCapture(e.pointerId);
    const mv = ev => { let a1 = ang(ev), da = a1 - a0; if (da > Math.PI) da -= 2 * Math.PI; if (da < -Math.PI) da += 2 * Math.PI; a0 = a1;
      const now = performance.now(), dt = Math.max(1, now - t0); t0 = now;
      if (edge) { k.bend = clamp(da / dt * 40, -.25, .25); k.setRate(); }          // the edge bends the tempo: nudge
      else { acc += da; if (Math.abs(acc) > .12) { k.seek(k.pos() + acc / (2 * Math.PI) * 1.8); acc = 0; } } };    // the top scrubs: one turn = 1.8 s, like a record at 33
    const up = () => { el.removeEventListener("pointermove", mv); el.removeEventListener("pointerup", up); if (edge) { k.bend = 0; k.setRate(); } };
    el.addEventListener("pointermove", mv); el.addEventListener("pointerup", up); return; }
});
document.addEventListener("click", e => {          // needle drop: tap the deck display to jump there (the bars are the whole song)
  const wv = e.target.closest(".wv[data-wave]"); if (!wv || !isLive(wv)) return;
  const k = D[wv.dataset.wave], r = wv.getBoundingClientRect(); if (!k) return; if (!k.buf) return openLib("search");
  k.seek((e.clientX - r.left) / r.width * k.buf.duration);
});

// ================================================================ drawing: the deck display's bars, meters, platters
function shadeBars(wv) {                            // move the played colour along the design's bars, between redraws
  const k = D[wv.dataset.wave]; if (!k || !k.buf) return;
  const bars = wv.children, n = bars.length, split = Math.round(k.pos() / k.buf.duration * n);
  if (wv._split === split) return; wv._split = split;
  for (let i = 0; i < n; i++) { const want = i < split ? wv.dataset.dk : wv.dataset.wb; if (bars[i].style.background !== want) bars[i].style.background = want; }
}
const lvlRaw = d => d === "M" || !d ? peak(E.mAnal) : peak(D[d] && D[d].g && D[d].g.an);
const held = {};
const lvl = d => {                                  // meters read in decibels (−48 dB to 0), rise at once and fall about 24 dB a second
  const p = lvlRaw(d), v = p <= 0 ? 0 : clamp((20 * Math.log10(p) + 48) / 48, 0, 1), now = performance.now(), h = held[d] || { v: 0, t: now };
  const fell = Math.max(0, h.v - (now - h.t) / 2000); held[d] = { v: Math.max(v, fell), t: now }; return held[d].v; };
let lastFrame = 0;
function tick() { lastFrame = performance.now(); try { frameOnce(); } catch (e) { console.warn("DJ frame", e); } }
function frame() { tick(); requestAnimationFrame(frame); }
setInterval(() => { if (performance.now() - lastFrame > 200) tick(); }, 250);     // when animation frames are paused or slow, the meters still move
function frameOnce() {
  if (E.ctx) {
    for (const wv of $$(".wv[data-wave]")) shadeBars(wv);
    for (const m of $$("[data-meter]")) { const cols = m.querySelectorAll(".mc"); cols.forEach((c, ci) => { const is = [...c.children], n = is.length, v = Math.min(1, lvl(m.dataset.meter) * (ci ? .97 : 1)), on = Math.round(v * n);
      is.forEach((el, j) => { const lit = j < on, colr = j > n * .8 ? "#ff7a66" : j > n * .65 ? "#ffc24a" : "#5fd39a"; const want = lit ? colr : "rgba(128,128,128,.25)"; if (el.style.background !== want) { el.style.background = want; el.style.color = want; } }); }); }
    for (const v of $$("[data-vu] .nd")) v.style.setProperty("--na", (-45 + lvl(v.parentElement.dataset.vu) * 90) + "deg");
    for (const t of $$("[data-tube] b")) t.style.height = Math.min(100, lvl(t.parentElement.dataset.tube) * 100) + "%";
    for (const pl of $$(".plat[data-ctl]")) { const k = D[pl.dataset.ctl.split(":")[1]]; const mk = pl.querySelector(".mk"); if (k && mk) mk.style.transform = "rotate(" + ((k.pos() * 0.555 * 360) % 360) + "deg)"; }
    for (const k of Object.values(D)) logPlay(k);
  }
}
setInterval(() => { if (C && (C.state.view === "live" || DECKS.some(k => D[k].playing))) redraw(); }, 500);   // clocks, time left, REC time

// ================================================================ library drawer: search, worked out, my mixes, deck tools
const lib = document.createElement("aside"); lib.id = "djlib"; lib.hidden = true;
lib.className = "ambient amb-surface amb-chamfer-2 amb-elevation-3 amb-rounded-lg";
lib.innerHTML = `<header><div class="seg amb-groove amb-rounded-lg ltabs"><button data-tab="search" class="on">Search</button><button data-tab="analysed">Worked out</button><button data-tab="mixes">My mixes</button><button data-tab="decks">Decks</button><button data-tab="speakers">Speakers</button></div>
  <button class="lx" data-close aria-label="Close the library">✕</button></header>
  <div class="lq"><div class="amb-groove amb-rounded-full lqwell"><input type="search" id="libq" placeholder="Title, artist or album" aria-label="Find a song"></div><button id="anBtn" title="Work out BPM and key for the songs in this list">Work out BPM + key</button></div>
  <div class="lwrap" id="liblist"></div><p id="djnote" hidden></p>`;
document.body.appendChild(lib);
let tab = "search", rows = [], searchT = null;
function dress(root) {                              // the design's own parts: chamfered Ambient buttons, surface rows
  for (const b of root.querySelectorAll("button:not(.amb-surface)")) b.className = (b.closest(".seg") ? "ambient amb-surface amb-rounded-md " : "ambient amb-surface amb-chamfer amb-rounded-md btn ") + b.className.replace(/\bambient\b.*?\bbtn\b/, "").trim();
  for (const r of root.querySelectorAll(".lrow:not(.amb-surface), .dtool:not(.amb-surface)")) r.classList.add("ambient", "amb-surface", "amb-rounded-md");
}
new MutationObserver(() => dress(lib)).observe(lib, { childList: true, subtree: true });
function themeLib() {                               // the drawer takes the console's theme: light, colours and background
  const root = document.querySelector("#app > div"); if (!root) return;
  for (let i = 0; i < root.style.length; i++) { const k = root.style[i]; if (k.startsWith("--")) lib.style.setProperty(k, root.style.getPropertyValue(k)); }
}
function openLib(t, q) { themeLib(); lib.hidden = false; if (t) setTab(t); if (q != null) { $("#libq").value = q; } refreshList(); if (tab === "search") $("#libq").focus(); }
function setTab(t) { tab = t; lib.querySelectorAll("[data-tab]").forEach(x => x.classList.toggle("on", x.dataset.tab === t)); lib.querySelector(".lq").hidden = t === "mixes" || t === "decks" || t === "speakers"; }
const loadBtns = () => (E.decks === 4 ? ["A", "B", "C", "D"] : ["A", "B"]).map(d => `<button data-load="${d}" title="Load on deck ${d}">${d}</button>`).join("") + `<button data-addnext title="Add to Up next">＋</button>`;
async function refreshList() {
  const L = $("#liblist");
  if (tab === "decks") return drawDeckTools();
  if (tab === "speakers") return drawSpeakers();
  if (tab === "mixes") {
    const r = await arkstead.get("mixes"); const ms = r.mixes.filter(m => !m.aside);
    L.innerHTML = ms.length ? ms.map(m => `<div class="lrow" data-mix="${esc(m.id)}"><div class="lt"><b>${esc(m.name)}</b><span>${esc((m.started || "").replace("T", " ").slice(0, 16))} · ${fmt(m.secs)}${m.published ? " · in the library" : ""}${m.missing ? " · file missing" : ""}${!m.file ? " · not finished" : ""}</span></div>
      <div class="lb2">${m.file ? `<button data-mplay>Play</button>${m.published ? "" : `<button data-mpub>Add to the library…</button><button data-maside>Set aside…</button>`}` : m.wav ? `<button data-mfinish>Finish</button><button data-maside>Set aside…</button>` : ""}</div></div>`).join("")
      : `<p class="lmuted">No mixes yet. Use a Recorder module, or turn on “Record the set” when you go live.</p>`;
    return;
  }
  if (tab === "analysed") { const r = await arkstead.get("analysed", { q: $("#libq").value }); rows = r.songs.map(s => ({ path: s.path, title: s.title, artist: s.artist, album: s.album, duration: s.secs, size: s.size })); r.songs.forEach(s => songCache.set(s.path, s)); }
  else { const q = $("#libq").value.trim();
    if (!q) { rows = []; L.innerHTML = `<p class="lmuted">Type to find songs in your library. Private songs never show here.</p>`; return; }
    const r = await arkstead.search({ q, group: "song", type: ["music"], sort: "artist" }, 0, 300);
    rows = r.rows.filter(x => x.path).map(x => ({ path: x.path, title: x.title || x.name, artist: x.artist, album: x.album, duration: x.duration, size: x.size }));
    await songInfo(rows.map(x => x.path)); }
  drawList();
}
function drawList() {
  const loaded = new Set(DECKS.map(k => D[k].song && D[k].song.path));
  $("#liblist").innerHTML = rows.length ? rows.map((s, i) => { const a = songCache.get(s.path), fc = fitColour(s);
    return `<div class="lrow ${loaded.has(s.path) ? "loaded" : ""}" data-i="${i}"><span class="fit" style="color:${fc}" title="${fc === "#5fd39a" ? "Fits what's playing (key and tempo)" : ""}">●</span>
      <div class="lt"><b>${esc(s.title || s.path.split("/").pop())}</b><span>${esc(s.artist || "")}${E.played.has(s.path) ? " · played tonight" : ""}</span></div>
      <span class="ln">${a && a.bpm ? a.bpm.toFixed(1) : "—"}</span><span class="ln">${a && a.camelot ? esc(a.camelot) : "—"}</span><div class="lb2">${loadBtns()}</div></div>`; }).join("")
    : `<p class="lmuted">${tab === "analysed" ? "Songs you load or work out show here with their BPM and key." : "Nothing found."}</p>`;
}
function drawDeckTools() {
  $("#liblist").innerHTML = (E.decks === 4 ? DECKS : ["A", "B"]).map(d => { const k = D[d];
    return `<div class="dtool" data-deck="${d}"><b>Deck ${d}</b> <span>${k.song ? esc(k.song.title || "") + (k.bpm ? " · " + k.bpm.toFixed(2) + " BPM · " + esc(k.info.key || "") : "") : "empty"}</span>
      <div class="lb2"><span class="lmuted">BPM</span><button data-fix="half">÷2</button><button data-fix="double">×2</button><button data-fix="tap" title="Tap along to the beat">Tap</button>
      <span class="lmuted">Grid</span><button data-fix="gridL" title="Earlier">◀</button><button data-fix="gridR" title="Later">▶</button><button data-fix="gridHere" title="The first beat is at the playhead">Beat here</button>
      <span class="lmuted">Tempo range</span><button data-fix="range">±${Math.round(k.range * 100)}%</button><span class="lmuted">Snap to beat</span><button data-fix="quant" class="${E.quant ? "on" : ""}">${E.quant ? "On" : "Off"}</button></div></div>`; }).join("");
}
let anRunning = false;
async function analyseList() {
  if (anRunning) { anRunning = false; return; }
  const todo = rows.filter(s => { const a = songCache.get(s.path); return !a || !a.bpm; });
  if (!todo.length) return E.note("Everything in this list is worked out");
  await audio(); anRunning = true; $("#anBtn").textContent = "Stop";
  let n = 0;
  for (const s of todo) { if (!anRunning) break; E.note(`Working out ${++n} of ${todo.length}: ${s.title || ""}`);
    try { const buf = await E.ctx.decodeAudioData(await arkstead.songData(s.path)); const a = await analyse(buf);
      songCache.set(s.path, await arkstead.post("analysis", Object.assign({ path: s.path, size: s.size, title: s.title, artist: s.artist, album: s.album }, a))); drawList(); } catch (e) { console.warn(e); } }
  anRunning = false; $("#anBtn").textContent = "Work out BPM + key"; E.note(n ? `Worked out ${n} song${n === 1 ? "" : "s"}` : "");
}
// ================================================================ Speakers: where the sound goes
// This device's own output is whatever the Mac (or phone) plays through: built-in, a USB audio box, or Bluetooth / AirPlay
// speakers picked in its Sound settings. On top of that the mix can also go to AirPlay speakers, sent by Arkstead's server.
let spkList = null, spkWant = new Set(), spkBusy = false;
function spkNames() { const a = getAir(); return a ? a.status.speakers.map(s => s.name) : []; }
async function drawSpeakers(fresh) {
  const el = $("#liblist"), a = getAir(), st = a ? Object.fromEntries(a.status.speakers.map(s => [s.id, s])) : {};
  const head = `<div class="dtool"><b>This device's sound</b><span class="lmuted">The decks play through this Mac's own output: its speakers, a USB audio box, or Bluetooth or AirPlay speakers picked in the Mac's Sound settings (Control Center › Sound).</span></div>
    <div class="dtool"><b>Also send the mix to</b><span class="lmuted">AirPlay speakers on your network. The room hears it about 2 seconds after you, so listen on headphones or this Mac while you mix. Speakers start at 30% volume; change it on the speaker or in the Home app. To give a speaker its own sound, pick a preset for it in Arkstead's player › Ear adjustment › Use automatically.</span></div>`;
  if (!spkList || fresh) { el.innerHTML = head + `<p class="lmuted">Looking for speakers on your network…</p>`;
    try { spkList = await arkstead.speakers.list(!!fresh); } catch (e) { el.innerHTML = head + `<p class="lmuted">${esc(e.message)}</p>`; return; }
    if (tab !== "speakers") return; }
  if (!spkList.ready) {
    if (spkList.off || !spkList.needs_setup) { el.innerHTML = head + `<p class="lmuted">${esc(spkList.setup)}</p>`; return; }
    // the AirPlay parts aren't on this Mac yet: the owner sets them up with one button (never a command to type)
    let h = {}; try { h = await arkstead.helpers.status(); } catch (e) {}
    el.innerHTML = head + `<p class="lmuted">Sending to AirPlay speakers needs a few free parts on this Mac first.${h.running ? ` Setting up… ${esc(h.step || "")}` : h.can_setup ? "" : " Ask the owner to set them up."}</p>`
      + (h.can_setup && !h.running ? `<div class="lb2"><button id="spkSetup">Set up AirPlay &amp; Cast…</button></div>` : "");
    const b = el.querySelector("#spkSetup");
    if (b) b.onclick = async () => { const r = await arkstead.helpers.setup().catch(e => ({ message: e.message })); if (r && r.message) el.insertAdjacentHTML("beforeend", `<p class="lmuted">${esc(r.message)}</p>`); if (r && r.started) setTimeout(() => drawSpeakers(true), 1500); };
    if (h.running) setTimeout(() => { if (tab === "speakers") drawSpeakers(true); }, 3000);
    return;
  }
  const rows = spkList.speakers.map(s => { const on = !!st[s.id], x = st[s.id];
    const state = (!x ? (s.computer ? "a Mac" : s.model) : x.state === "playing" ? "playing" : x.state === "connecting" ? "connecting…" : x.state === "error" ? "couldn't play: " + x.msg : x.state)
      + (s.profile ? " · sound: " + s.profile.name : "");
    return `<div class="lrow" data-spk="${esc(s.id)}" style="grid-template-columns:minmax(0,1fr) auto"><div class="lt"><b>${esc(s.name)}</b><span>${esc(state)}</span></div>
      <div class="lb2"><button data-spksend class="${on ? "on" : ""}" ${spkBusy ? "disabled" : ""}>${on ? "Stop" : "Send here"}</button></div></div>`; }).join("");
  el.innerHTML = head + (rows || `<p class="lmuted">No AirPlay speakers found.</p>`) +
    `<div class="lb2" style="margin-top:6px"><button data-spkfind>Look again</button>${a ? `<button data-spkstop>Stop sending to all</button>` : ""}</div>`;
}
async function spkSet(ids) {
  spkBusy = true; drawSpeakers();
  // the speakers' sound profile, when they all have the same one (one mix goes to every speaker)
  const profs = ids.map(id => ((spkList && spkList.speakers.find(s => s.id === id)) || {}).profile || null);
  const same = profs.every(p => (p && p.name) === (profs[0] && profs[0].name));
  if (ids.length > 1 && !same) arkstead.toast("These speakers have different sound profiles, so they get the mix without one.");
  try { if (ids.length) await airStart(ids, same ? profs[0] : null); else await airStop(); }
  catch (e) { arkstead.toast("Couldn't send to the speakers: " + e.message); }
  finally { spkBusy = false; if (tab === "speakers") drawSpeakers(); redraw(); }
}
lib.addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b || tab !== "speakers") return;
  if (b.matches("[data-spkfind]")) return drawSpeakers(true);
  if (b.matches("[data-spkstop]")) return spkSet([]);
  const r = b.closest("[data-spk]");
  if (r && b.matches("[data-spksend]")) { const a = getAir(), cur = new Set(a ? a.status.speakers.map(s => s.id) : []);
    cur.has(r.dataset.spk) ? cur.delete(r.dataset.spk) : cur.add(r.dataset.spk); return spkSet([...cur]); }
});
E.listeners.add(w => { if (w === "air") { redraw(); if (!lib.hidden && tab === "speakers" && !spkBusy) drawSpeakers(); } });
let taps = [];
lib.addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.matches("[data-close]")) { lib.hidden = true; return; }
  if (b.matches("[data-tab]")) { setTab(b.dataset.tab); return refreshList(); }
  if (b.id === "anBtn") return analyseList();
  const row = b.closest("[data-i]");
  if (row && b.matches("[data-load]")) { const s = rows[+row.dataset.i], k = D[b.dataset.load];
    if (k.playing && C && C.state.view === "live" && C.state.locked !== false && !(await arkstead.confirm(`Deck ${k.id} is playing. Load “${s.title}” onto it anyway?`, "Load it"))) return;
    return k.load(s).catch(er => arkstead.toast(er.message)); }
  if (row && b.matches("[data-addnext]")) { addNext(rows[+row.dataset.i]); return arkstead.toast("Added to Up next."); }
  const dt = b.closest("[data-deck]");
  if (dt) { const k = D[dt.dataset.deck], f = b.dataset.fix;
    if (f === "range") { k.range = k.range === .08 ? .16 : k.range === .16 ? .5 : .08; k.tempo = clamp(k.tempo, -k.range, k.range); k.setRate(); }
    else if (f === "quant") E.quant = !E.quant;
    else if (k.bpm) { if (f === "half") await k.fixInfo({ bpm: Math.round(k.bpm / 2 * 100) / 100 });
      if (f === "double") await k.fixInfo({ bpm: Math.round(k.bpm * 2 * 100) / 100 });
      if (f === "gridL" || f === "gridR") await k.fixInfo({ beat0: Math.round((k.beat0 + (f === "gridL" ? -.01 : .01)) * 1000) / 1000 });
      if (f === "gridHere") { const p = k.pos(), bt = 60 / k.bpm; await k.fixInfo({ beat0: Math.round((p - Math.floor(p / bt) * bt) * 1000) / 1000 }); }
      if (f === "tap") { const now = performance.now(); taps = taps.filter(t => now - t < 3000); taps.push(now);
        if (taps.length >= 4) await k.fixInfo({ bpm: Math.round(60000 / ((taps[taps.length - 1] - taps[0]) / (taps.length - 1)) * 100) / 100 }); else E.note(`Tap ${4 - taps.length} more…`); } }
    return drawDeckTools(); }
  const mr = b.closest("[data-mix]");
  if (mr) { const ms = (await arkstead.get("mixes")).mixes, m = ms.find(x => x.id === mr.dataset.mix); if (!m) return;
    if (b.matches("[data-mplay]")) { const a = window._mixAudio = window._mixAudio || new Audio(); if (!a.paused) { a.pause(); b.textContent = "Play"; return; }
      try { a.src = await arkstead.audio.url(m.file); await a.play(); b.textContent = "Pause"; a.onended = () => b.textContent = "Play"; } catch (er) { arkstead.toast(er.message); } return; }
    if (b.matches("[data-mpub]")) { const r = await arkstead.publish(m.file, { title: m.name, artist: "Mixed by me", album: "DJ mixes", year: (m.started || "").slice(0, 4) }).catch(er => (arkstead.toast(er.message), false));
      if (r) { await arkstead.post("mix_set", { id: m.id, published: r.link }); refreshList(); } return; }
    if (b.matches("[data-mfinish]")) { b.disabled = true; b.textContent = "Making the FLAC…"; try { await finishMix(m); arkstead.toast(`Mix saved: ${m.name}`); } catch (er) { arkstead.toast("Couldn't finish it: " + er.message); } return refreshList(); }
    if (b.matches("[data-maside]")) { const r = await arkstead.audio.setAside(m.file || m.wav, `the mix “${m.name}”`).catch(er => (arkstead.toast(er.message), false));
      if (r) { if (m.cue) await arkstead.audio.setAside(m.cue, "its cue sheet").catch(() => {}); await arkstead.post("mix_set", { id: m.id, aside: true }); refreshList(); } return; }
  }
});
lib.addEventListener("input", e => { if (e.target.id === "libq") { clearTimeout(searchT); searchT = setTimeout(refreshList, 300); } });
E.listeners.add(w => { if (lib.hidden) return; if (w === "list") drawList(); if (w === "mixes" && tab === "mixes") refreshList(); if (tab === "decks" && D[w]) drawDeckTools(); });
// the console's own search box opens the drawer with what you typed
document.addEventListener("input", e => { if (e.target.classList.contains("djq")) { openLib("search", e.target.value); } });
document.addEventListener("focusin", e => { if (e.target.classList.contains("djq")) { openLib("search", e.target.value); setTimeout(() => $("#libq").focus(), 0); } });
document.addEventListener("keydown", e => {
  if (e.target.matches("input, textarea")) { if (e.key === "Escape") { e.target.blur(); lib.hidden = true; } return; }
  if (!C || C.state.view !== "live") return;
  if (e.key === "Escape") { e.preventDefault(); return; }                 // Esc does nothing while live (the design's rule)
  const k = e.key.toLowerCase();
  const map = { q: () => D.A.play(), w: () => D.A.cueBtn(), e: () => D.A.sync(), p: () => D.B.play(), o: () => D.B.cueBtn(), i: () => D.B.sync(),
    "1": () => D.A.hot(0), "2": () => D.A.hot(1), "3": () => D.A.hot(2), "4": () => D.A.hot(3), "7": () => D.B.hot(0), "8": () => D.B.hot(1), "9": () => D.B.hot(2), "0": () => D.B.hot(3),
    "/": () => openLib("search"), l: () => openLib(),
    arrowleft: () => { E.xf = Math.max(-1, E.xf - .1); applyXf(); redraw(); }, arrowright: () => { E.xf = Math.min(1, E.xf + .1); applyXf(); redraw(); } };
  if (map[k]) { e.preventDefault(); map[k](); }
});

// ================================================================ saving consoles (dj.db, per person; never in the archive)
let saveT = null, lastSaved = "";
function persist(c) {
  const s = c._save; if (!s || !s.id || (s.view !== "build" && s.view !== "live")) return;
  E.decks = s.decks || (JSON.stringify(s.lay).match(/"deck":"[CD]"/) ? 4 : 2);
  const rec = { id: s.id, name: s.name, form: s.form, theme: s.theme, pack: s.pack, lay: s.lay, dcol: s.dcol, decks: s.decks, text: s.text, light: s.light, clicks: s.clicks, last: s.view === "live" ? "today" : undefined };
  const j = JSON.stringify(rec); if (j === lastSaved) return; lastSaved = j;
  const i = saved.findIndex(x => x.id === rec.id); if (i >= 0) saved[i] = Object.assign({}, saved[i], rec, { last: rec.last || saved[i].last }); else saved.push(rec);
  clearTimeout(saveT); saveT = setTimeout(() => arkstead.post("console_save", { console: saved.find(x => x.id === rec.id) }).catch(e => arkstead.toast("Couldn't save the console: " + e.message)), 700);
}
const formOf = (w, h) => w >= 1024 ? "desktop" : w >= 768 ? "ipad" : w >= 600 ? "duo" : "phone";
async function start() {
  const tpl = document.getElementById("dj-tpl").content, host = document.getElementById("app");
  const props = () => ({ form: formOf(innerWidth, innerHeight), mode: "pick", w: innerWidth, h: innerHeight });
  for (let i = 0; i < 30 && innerWidth <= 300 && innerHeight <= 150; i++) await sleep(50);   // a frame starts at 300×150 until it's laid out: wait for its real size
  C = dcMount(host, tpl, Component, props(), c => { persist(c); if (c.state.view !== "live" && arkstead.isFullscreen && arkstead.isFullscreen()) { try { arkstead.exitFullscreen(); } catch (e) {} } });
  let rt = null; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { const p = props(), was = C.props.form; C.props = p; if (p.form !== was) C.setState(C.state.view === "live" ? { lay: null } : { view: "pick", lay: null, sel: null, panel: null, placing: null }); else redraw(); }, 120); });
  requestAnimationFrame(frame);
  try { saved = (await arkstead.get("consoles")).consoles || []; redraw(); } catch (e) { saved = []; }   // draw at once; your own consoles join when they arrive
}
addEventListener("unhandledrejection", e => arkstead.toast("Something went wrong: " + ((e.reason && e.reason.message) || e.reason)));
start();

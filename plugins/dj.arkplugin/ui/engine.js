// The DJ engine: decks, mixer, FX, analysis, recording and Up next. No drawing here: bind.js shows it.
// From PR #145's page (analysis, beat-accurate sync, cues, loops, recording), generalised to four decks.
"use strict";
const ark = window.arkstead;
const fmt = t => { t = Math.max(0, t || 0); const m = Math.floor(t / 60), s = Math.floor(t % 60); return m + ":" + String(s).padStart(2, "0"); };
const dbToGain = db => Math.pow(10, db / 20);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const DECKS = ["A", "B", "C", "D"];

// ================================================================ analysis (BPM, beat grid, key, loudness): in this page
function fft(re, im) {         // in place, length a power of 2
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) { let b = n >> 1; for (; j & b; b >>= 1) j ^= b; j ^= b; if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; } }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang);
    for (let i = 0; i < n; i += len) { let cr = 1, ci = 0;
      for (let k = 0; k < len / 2; k++) { const a = i + k, b = a + len / 2;
        const tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
        re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
        const nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr; } }
  }
}
const KEYS = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"];
const CAM_MAJ = [8, 3, 10, 5, 12, 7, 2, 9, 4, 11, 6, 1], CAM_MIN = [5, 12, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10];
const PMAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], PMIN = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17];
function corr(a, b) { const n = a.length, ma = a.reduce((x, y) => x + y) / n, mb = b.reduce((x, y) => x + y) / n; let s = 0, sa = 0, sb = 0;
  for (let i = 0; i < n; i++) { s += (a[i] - ma) * (b[i] - mb); sa += (a[i] - ma) ** 2; sb += (b[i] - mb) ** 2; } return s / Math.sqrt(sa * sb || 1); }
async function analyse(buf) {
  const sr = buf.sampleRate, dec = Math.max(1, Math.round(sr / 11025)), r = sr / dec;
  const chs = [...Array(buf.numberOfChannels).keys()].map(c => buf.getChannelData(c));
  const n = Math.floor(buf.length / dec), x = new Float32Array(n);
  let ss = 0;
  for (let i = 0; i < n; i++) { let v = 0; const o = i * dec; for (const c of chs) for (let k = 0; k < dec; k++) v += c[o + k] || 0; v /= chs.length * dec; x[i] = v; ss += v * v; }
  const loud = 10 * Math.log10(ss / n + 1e-12);
  // onsets: spectral flux, 512-sample frames, hop 128 (~86 a second)
  const W = 512, H = 128, F = Math.floor((n - W) / H), fps = r / H, env = new Float32Array(F);
  const win = new Float32Array(W).map((_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / W));
  const re = new Float32Array(W), im = new Float32Array(W), prev = new Float32Array(W / 2), top = Math.floor(5000 / (r / W));
  for (let f = 0; f < F; f++) {
    const o = f * H; for (let i = 0; i < W; i++) { re[i] = x[o + i] * win[i]; im[i] = 0; }
    fft(re, im); let flux = 0;
    for (let k = 1; k < top; k++) { const m = Math.log1p(100 * Math.hypot(re[k], im[k])); const d = m - prev[k]; if (d > 0) flux += d; prev[k] = m; }
    env[f] = flux;
    if (f % 4000 === 0) await sleep(0);
  }
  const avgW = Math.round(fps * 0.4), ons = new Float32Array(F); let acc = 0;
  for (let f = 0; f < F; f++) { acc += env[f] - (f >= avgW ? env[f - avgW] : 0); ons[f] = Math.max(0, env[f] - acc / Math.min(f + 1, avgW)); }
  const at = (t) => { const i = Math.floor(t), fr = t - i; return i + 1 < F ? ons[i] * (1 - fr) + ons[i + 1] * fr : 0; };
  const ac = L => { let s = 0; for (let i = 0; i + L < F - 1; i += 2) s += ons[i] * at(i + L); return s; };
  let best = 0, bestBpm = 120;
  for (let bpm = 60; bpm <= 200; bpm += 0.5) { const L = fps * 60 / bpm;
    const w = Math.exp(-0.5 * (Math.log2(bpm / 120) / 0.9) ** 2);
    const sc = (ac(L) + 0.5 * ac(2 * L) + 0.25 * ac(4 * L)) * w; if (sc > best) { best = sc; bestBpm = bpm; } }
  await sleep(0);
  const rough = bestBpm; best = -1;      // finer: long lags (many beats apart) pin the tempo down to a few hundredths
  for (let bpm = rough - 0.6; bpm <= rough + 0.6; bpm += 0.01) { const L = fps * 60 / bpm; let sc = 0;
    for (const k of [1, 2, 4, 8, 16, 32]) sc += ac(k * L); if (sc > best) { best = sc; bestBpm = bpm; } }
  let bpm = bestBpm; while (bpm < 78) bpm *= 2; while (bpm >= 175) bpm /= 2;
  bpm = Math.abs(bpm - Math.round(bpm)) < 0.12 ? Math.round(bpm) : Math.round(bpm * 100) / 100;   // most music is made at a whole BPM
  const P = fps * 60 / bpm; let bp = 0, bs = -1;
  for (let ph = 0; ph < P; ph += 0.25) { let s = 0; for (let t = ph; t < F - 1; t += P) s += at(t); if (s > bs) { bs = s; bp = ph; } }
  const beat0 = (bp * H + 0.75 * W) / r;   // a frame sees a new hit once it is well inside the window (measured on test clicks)
  // key: chroma from 8192-point frames once a second
  const N = 8192, cre = new Float32Array(N), cim = new Float32Array(N), chroma = new Float64Array(12), hw = new Float32Array(N).map((_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / N));
  const pcOf = new Int8Array(N / 2).fill(-1);
  for (let k = 1; k < N / 2; k++) { const f = k * r / N; if (f >= 55 && f <= 2000) pcOf[k] = ((Math.round(12 * Math.log2(f / 440)) + 69) % 12 + 12) % 12; }
  for (let o = 0, c = 0; o + N < n; o += Math.round(r), c++) {
    for (let i = 0; i < N; i++) { cre[i] = x[o + i] * hw[i]; cim[i] = 0; }
    fft(cre, cim);
    for (let k = 1; k < N / 2; k++) if (pcOf[k] >= 0) chroma[pcOf[k]] += Math.sqrt(Math.hypot(cre[k], cim[k]));
    if (c % 20 === 0) await sleep(0);
  }
  let kb = -2, key = "", cam = "";
  for (let t = 0; t < 12; t++) {
    const rot = [...Array(12).keys()].map(i => chroma[(i + t) % 12]);
    const cM = corr(rot, PMAJ), cm = corr(rot, PMIN);
    if (cM > kb) { kb = cM; key = KEYS[t]; cam = CAM_MAJ[t] + "B"; }
    if (cm > kb) { kb = cm; key = KEYS[t] + "m"; cam = CAM_MIN[t] + "A"; }
  }
  return { bpm, beat0: Math.round(beat0 * 1000) / 1000, key, camelot: cam, loud: Math.round(loud * 10) / 10, secs: Math.round(buf.duration * 100) / 100 };
}
function peaksOf(buf, perSec) {     // the loudest of each stretch, for drawing
  const chs = [...Array(buf.numberOfChannels).keys()].map(c => buf.getChannelData(c)), step = Math.max(1, Math.floor(buf.sampleRate / perSec));
  const out = new Float32Array(Math.ceil(buf.length / step)), lowOut = new Float32Array(out.length);
  let lp = 0; const a = 1 - Math.exp(-2 * Math.PI * 200 / buf.sampleRate);
  for (let p = 0; p < out.length; p++) { let m = 0, ml = 0; const o = p * step;
    for (let i = o; i < Math.min(o + step, buf.length); i += 2) { let v = 0; for (const c of chs) v += c[i]; v /= chs.length; lp += a * (v - lp); const av = Math.abs(v); if (av > m) m = av; const al = Math.abs(lp); if (al > ml) ml = al; }
    out[p] = m; lowOut[p] = ml; }
  return { peaks: out, low: lowOut, step: step / buf.sampleRate };
}
const camFits = (a, b) => { if (!a || !b) return false; const na = parseInt(a), nb = parseInt(b), la = a.slice(-1), lb = b.slice(-1);
  if (la === lb) return na === nb || (na % 12) + 1 === nb || (nb % 12) + 1 === na; return na === nb; };

// ================================================================ audio graph
const E = { ctx: null, master: null, mAnal: null, xf: 0, xfCurve: "smooth", xfRev: false, masterDb: 0, quant: true, listeners: new Set(),
  changed(what) { for (const f of this.listeners) try { f(what); } catch (e) { console.warn(e); } } };
async function audio() {
  if (!E.ctx) {
    const ctx = E.ctx = new AudioContext({ latencyHint: "interactive" });
    E.master = ctx.createGain(); E.limit = ctx.createDynamicsCompressor(); E.mAnal = ctx.createAnalyser(); E.mAnal.fftSize = 1024;
    E.limit.threshold.value = -1; E.limit.knee.value = 0; E.limit.ratio.value = 20; E.limit.attack.value = 0.002; E.limit.release.value = 0.1;
    E.master.connect(E.limit).connect(E.mAnal); E.mAnal.connect(ctx.destination);
    for (const d of Object.values(D)) d.build();
    applyXf(); setMaster(E.masterDb);
  }
  if (E.ctx.state !== "running") await E.ctx.resume();
  return E.ctx;
}
function impulse(ctx, secs) { const n = Math.round(ctx.sampleRate * secs), b = ctx.createBuffer(2, n, ctx.sampleRate);
  for (let c = 0; c < 2; c++) { const a = b.getChannelData(c); for (let i = 0; i < n; i++) a[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 2.6); } return b; }

// ================================================================ decks
const songCache = new Map();          // path -> analysis row (dj.db)
async function songInfo(paths) {
  const need = paths.filter(p => !songCache.has(p));
  for (let i = 0; i < need.length; i += 60) {
    const r = await ark.get("info", { path: need.slice(i, i + 60).join("\n") });
    for (const p of need.slice(i, i + 60)) songCache.set(p, r.songs[p] || null);
  }
  return Object.fromEntries(paths.map(p => [p, songCache.get(p)]));
}
const AHEAD = 0.04;            // seconds: every start is scheduled this far ahead, so decks start on the same clock tick
class Deck {
  constructor(id) { this.id = id; this.buf = null; this.song = null; this.info = null; this.playing = false; this.src = null; this.t0 = 0; this.p0 = 0;
    this.tempo = 0; this.range = 0.08; this.bend = 0; this.cue = 0; this.loop = null; this.cues = Array(8).fill(null); this.wave = null; this.logged = false;
    this.p = { trim: 0, hi: 0, mid: 0, lo: 0, filter: 0, fader: 0.85, fxType: "echo", fxTime: 0.5, fxMix: 0 }; this.kill = { H: false, M: false, L: false }; }
  build() {
    const ctx = E.ctx, g = this.g = {};
    g.trim = ctx.createGain(); g.lo = ctx.createBiquadFilter(); g.mid = ctx.createBiquadFilter(); g.hi = ctx.createBiquadFilter();
    g.lp = ctx.createBiquadFilter(); g.hp = ctx.createBiquadFilter(); g.fader = ctx.createGain(); g.xf = ctx.createGain(); g.an = ctx.createAnalyser();
    g.lo.type = "lowshelf"; g.lo.frequency.value = 220; g.mid.type = "peaking"; g.mid.frequency.value = 1000; g.mid.Q.value = 0.7;
    g.hi.type = "highshelf"; g.hi.frequency.value = 4000; g.lp.type = "lowpass"; g.lp.frequency.value = 22000; g.hp.type = "highpass"; g.hp.frequency.value = 10;
    g.an.fftSize = 1024;
    // FX (insert): dry + wet into fxOut. Echo: a delay with feedback; Reverb: a convolver; Filter: a swept band-pass; Flanger: a short, wobbling delay.
    g.fxIn = ctx.createGain(); g.dry = ctx.createGain(); g.wet = ctx.createGain(); g.fxOut = ctx.createGain();
    g.dly = ctx.createDelay(4); g.fb = ctx.createGain(); g.rev = ctx.createConvolver(); g.rev.buffer = impulse(ctx, 2.6);
    g.bp = ctx.createBiquadFilter(); g.bp.type = "bandpass"; g.bp.Q.value = 4;
    g.fl = ctx.createDelay(0.05); g.lfo = ctx.createOscillator(); g.lfoAmt = ctx.createGain(); g.lfo.frequency.value = 0.25; g.lfoAmt.gain.value = 0.003;
    g.lfo.connect(g.lfoAmt).connect(g.fl.delayTime); g.fl.delayTime.value = 0.004; g.lfo.start();
    g.trim.connect(g.lo).connect(g.mid).connect(g.hi).connect(g.hp).connect(g.lp).connect(g.fxIn);
    g.fxIn.connect(g.dry).connect(g.fxOut); g.fxOut.connect(g.fader).connect(g.xf);
    g.xf.connect(g.an); g.xf.connect(E.master);
    this.fxRoute(); this.mixer();
  }
  fxRoute() {                         // connect the chosen effect between fxIn and wet
    const g = this.g; if (!g) return;
    for (const n of [g.dly, g.fb, g.rev, g.bp, g.fl, g.wet]) try { n.disconnect(); } catch (e) {}
    try { g.fxIn.disconnect(); } catch (e) {} g.fxIn.connect(g.dry);
    const t = this.p.fxType;
    if (t === "echo") { g.fxIn.connect(g.dly); g.dly.connect(g.fb).connect(g.dly); g.dly.connect(g.wet); }
    else if (t === "rev") { g.fxIn.connect(g.rev); g.rev.connect(g.wet); }
    else if (t === "flt") { g.fxIn.connect(g.bp); g.bp.connect(g.wet); }
    else { g.fxIn.connect(g.fl); g.fl.connect(g.wet); }
    g.wet.connect(g.fxOut); this.fx();
  }
  fx() {
    const g = this.g; if (!g) return; const t = E.ctx.currentTime, p = this.p;
    const beats = [0.25, 0.5, 0.75, 1, 2][Math.min(4, Math.floor(p.fxTime * 5))], beat = 60 / (this.effBpm || 120);
    g.dly.delayTime.setTargetAtTime(Math.min(3.9, beats * beat), t, 0.02); g.fb.gain.setTargetAtTime(0.45, t, 0.02);
    g.bp.frequency.setTargetAtTime(200 * Math.pow(40, p.fxTime), t, 0.02);
    g.lfo.frequency.setTargetAtTime(0.05 + p.fxTime * 2, t, 0.05);
    g.wet.gain.setTargetAtTime(p.fxMix, t, 0.02); g.dry.gain.setTargetAtTime(p.fxType === "flt" ? 1 - p.fxMix : 1 - p.fxMix * 0.35, t, 0.02);
  }
  mixer() {                           // knobs and fader -> graph
    if (!this.g) return;
    const t = E.ctx.currentTime, p = this.p;
    this.g.trim.gain.setTargetAtTime(dbToGain(p.trim), t, 0.01);
    for (const [b, k] of [["lo", "L"], ["mid", "M"], ["hi", "H"]]) { const db = this.kill[k] ? -60 : p[b]; this.g[b].gain.setTargetAtTime(db <= -25.5 ? -60 : db, t, 0.01); }
    const f = p.filter;                   // left: low-pass sweeps down; right: high-pass sweeps up
    this.g.lp.frequency.setTargetAtTime(f < -0.02 ? 20000 * Math.pow(0.006, -f) : 22000, t, 0.02);
    this.g.hp.frequency.setTargetAtTime(f > 0.02 ? 10 * Math.pow(800, f) : 10, t, 0.02);
    this.g.fader.gain.setTargetAtTime(p.fader * p.fader, t, 0.01);
  }
  get bpm() { return this.info && this.info.bpm || 0; }
  get beat0() { return this.info && this.info.beat0 || 0; }
  get rate() { return (1 + this.tempo) * (1 + this.bend); }
  get effBpm() { return this.bpm * (1 + this.tempo); }
  posAt(T) {
    if (!this.buf) return 0;
    let p = this.playing ? this.p0 + Math.max(0, T - this.t0) * this.rate : this.p0;
    if (this.loop && this.loop.on && p > this.loop.b) p = this.loop.a + ((p - this.loop.a) % (this.loop.b - this.loop.a));
    return Math.min(p, this.buf.duration);
  }
  pos() { return this.posAt(E.ctx ? E.ctx.currentTime : 0); }
  anchor() { if (!E.ctx) return; const T = E.ctx.currentTime; this.p0 = this.posAt(T); this.t0 = this.playing ? Math.max(T, this.t0) : T; }
  async load(song) {
    await audio();
    this.stop(); this.song = song; this.buf = null; this.info = null; this.wave = null; this.loading = true; E.changed(this.id);
    let data; try { data = await ark.songData(song.path); } catch (e) { this.loading = false; this.song = null; E.changed(this.id); throw e; }
    try { this.buf = await E.ctx.decodeAudioData(data); } catch (e) { this.loading = false; this.song = null; E.changed(this.id); throw new Error("This song couldn't be read here: " + e.message); }
    if (this.song !== song) return;
    this.wave = peaksOf(this.buf, 150);
    this.over = peaksOf(this.buf, Math.max(1, 900 / this.buf.duration));
    this.info = (await songInfo([song.path]))[song.path];
    if (!this.info || !this.info.bpm || (this.info.size && song.size && this.info.size !== song.size)) {
      E.note && E.note(`Working out the beat and key of ${song.title || "the song"}…`);
      const a = await analyse(this.buf);
      this.info = await ark.post("analysis", Object.assign({ path: song.path, size: song.size, title: song.title, artist: song.artist, album: song.album }, a));
      songCache.set(song.path, this.info); E.note && E.note("");
    }
    this.cues = Array(8).fill(null); (this.info.cues || []).forEach((t, i) => { if (i < 8) this.cues[i] = t; });
    this.cue = this.cues[0] ?? (this.info.beat0 || 0); this.p0 = this.cue; this.loop = null; this.tempo = 0; this.bend = 0; this.logged = false; this.inRec = false; this.synced = false;
    this.p.trim = Math.max(-12, Math.min(12, -14 - (this.info.loud ?? -14))); this.mixer(); this.fx();   // about the same level for every song
    this.loading = false; E.changed(this.id); E.changed("list");
  }
  start(when) {
    if (!this.buf) return;
    when = when || E.ctx.currentTime + AHEAD;
    const s = this.src = E.ctx.createBufferSource(); s.buffer = this.buf; s.playbackRate.value = this.rate;
    if (this.loop && this.loop.on) { s.loop = true; s.loopStart = this.loop.a; s.loopEnd = this.loop.b; }
    s.connect(this.g.trim); const at = Math.min(this.p0, this.buf.duration - 0.01);
    s.start(when, Math.max(0, at)); this.t0 = when; this.playing = true;
    s.onended = () => { if (this.src === s && this.playing && !(this.loop && this.loop.on)) { this.playing = false; this.p0 = this.buf.duration; E.changed(this.id); } };
  }
  other() { return DECKS.map(k => D[k]).filter(o => o !== this && o.buf && o.bpm).sort((a, b) => (b.playing - a.playing) || ((b.p.fader * (b.xfg ?? 1)) - (a.p.fader * (a.xfg ?? 1))))[0] || D[this.id === "A" ? "B" : "A"]; }
  async play() { await audio(); if (!this.buf) return; if (this.playing) return this.pause();
    if (this.p0 >= this.buf.duration - 0.05) this.p0 = this.cue;
    const o = this.other(), when = E.ctx.currentTime + AHEAD;
    if (this.synced && o.playing) this.p0 = this.inPhase(o, this.p0, when);
    handOff(); this.start(when); E.changed(this.id); }
  pause() { if (!this.playing) return; this.anchor(); this.playing = false; const s = this.src; this.src = null; try { s.stop(); } catch (e) {} E.changed(this.id); }
  stop() { if (this.src) { const s = this.src; this.src = null; try { s.stop(); } catch (e) {} } this.playing = false; }
  seek(t) { if (!this.buf) return; t = Math.max(0, Math.min(this.buf.duration - 0.01, t));
    if (this.loop && this.loop.on && (t < this.loop.a || t > this.loop.b)) this.loop.on = false;
    if (this.playing) this.restart(t); else this.p0 = t; E.changed(this.id); }
  restart(t, when) { when = when || E.ctx.currentTime + AHEAD; const old = this.src; this.p0 = t; this.start(when);
    if (old) { old.onended = null; try { old.stop(when); } catch (e) {} } }
  snap(t) { if (!E.quant || !this.bpm) return t; const b = 60 / this.bpm; return this.beat0 + Math.round((t - this.beat0) / b) * b; }
  cueBtn() { if (!this.buf) return;
    if (this.playing) { this.pause(); this.seek(this.cue); } else { this.cue = this.snap(this.pos()); this.seek(this.cue); } }
  setRate() { if (!this.buf) return; this.anchor(); if (this.src) this.src.playbackRate.setTargetAtTime(this.rate, E.ctx.currentTime, 0.005); this.fx(); }
  hot(i, clear) { if (!this.buf) return;
    if (clear) { this.cues[i] = null; this.saveCues(); return E.changed(this.id); }
    if (this.cues[i] == null) { this.cues[i] = Math.round(this.snap(this.pos()) * 1000) / 1000; this.saveCues(); return E.changed(this.id); }
    this.seek(this.cues[i]); if (!this.playing) { handOff(); this.start(); E.changed(this.id); } }
  saveCues() { if (this.song) ark.post("set", { path: this.song.path, cues: this.cues }).then(r => { this.info.cues = r.cues; songCache.set(this.song.path, Object.assign(this.info, { cues: r.cues })); }).catch(e => E.note && E.note(e.message)); }
  beatLoop(n) { if (!this.buf || !this.bpm) return;
    if (this.loop && this.loop.on && Math.abs(this.loop.beats - n) < 1e-6) return this.loopOff();
    this.anchor(); const b = 60 / this.bpm, p = this.pos();
    const a = E.quant ? this.beat0 + Math.floor((p - this.beat0) / b + 1e-6) * b : p;
    this.setLoop(Math.max(0, a), Math.max(0, a) + n * b, n); }
  setLoop(a, b, beats) { this.anchor(); this.loop = { a, b, on: true, beats };
    if (this.p0 > b || this.p0 < a) this.p0 = a;
    if (this.src) { this.src.loopStart = a; this.src.loopEnd = b; this.src.loop = true; if (this.pos() > b) this.seek(a); } E.changed(this.id); }
  loopOff() { if (!this.loop) return; this.anchor(); this.loop.on = false; if (this.src) this.src.loop = false; E.changed(this.id); }
  loopIn() { this._in = this.snap(this.pos()); E.changed(this.id); }
  loopOut() { if (this._in == null) return; const b = this.snap(this.pos()); if (b > this._in + 0.05) this.setLoop(this._in, b, this.bpm ? (b - this._in) / (60 / this.bpm) : 0); this._in = null; }
  jump(beats) { if (!this.bpm) return; this.seek(this.pos() + beats * 60 / this.bpm); }
  sync() {                      // match the other deck's tempo, then line up the beats
    const o = this.other();
    if (!this.bpm || !o || !o.bpm) return E.note && E.note("Both decks need a BPM to sync");
    let ratio = o.effBpm / this.bpm;
    while (ratio > 1.5) ratio /= 2; while (ratio < 0.75) ratio *= 2;
    const t = ratio - 1; if (Math.abs(t) > 0.5) return E.note && E.note("Too far apart to sync");
    if (Math.abs(t) > this.range) this.range = Math.abs(t) > 0.16 ? 0.5 : 0.16;
    this.tempo = t; this.setRate(); this.synced = true;
    if (o.playing && this.playing) { const when = E.ctx.currentTime + AHEAD; this.restart(this.inPhase(o, this.posAt(when), when), when); }
    E.changed(this.id);
  }
  inPhase(o, p, T) {
    if (!this.bpm || !o.bpm || !o.playing) return p;
    const ob = 60 / o.bpm, ph = (((o.posAt(T) - o.beat0) / ob) % 1 + 1) % 1, mb = 60 / this.bpm;
    let want = this.beat0 + (Math.floor((p - this.beat0) / mb) + ph) * mb;
    if (want - p > mb / 2) want -= mb; else if (p - want > mb / 2) want += mb;
    while (want < 0) want += mb;
    return want;
  }
  setTempo(t) { this.tempo = Math.max(-this.range, Math.min(this.range, t)); this.synced = false; this.setRate(); E.changed(this.id); }
  async fixInfo(patch) { if (!this.song) return; this.info = await ark.post("set", Object.assign({ path: this.song.path }, patch)); songCache.set(this.song.path, this.info); E.changed(this.id); E.changed("list"); }
}
const D = Object.fromEntries(DECKS.map(k => [k, new Deck(k)]));
async function handOff() { try { const c = await ark.player.current(); if (c && c.playing) await ark.player.pause(); } catch (e) {} }

// ================================================================ mixer
function applyXf() {            // the crossfader sits between A (left) and B (right); C and D follow their side (C with A, D with B)
  const v = E.xfRev ? -E.xf : E.xf; let a, b;
  if (E.xfCurve === "sharp" || E.xfCurve === "scratch") { const w = E.xfCurve === "scratch" ? 0.03 : 0.1; a = v < 1 - w ? 1 : (1 - v) / w; b = v > -1 + w ? 1 : (1 + v) / w; }
  else { const th = (v + 1) * Math.PI / 4; a = Math.min(1, Math.cos(th) * Math.SQRT2); b = Math.min(1, Math.sin(th) * Math.SQRT2); }
  const set = (d, g) => { d.xfg = g; if (E.ctx && d.g) d.g.xf.gain.setTargetAtTime(g, E.ctx.currentTime, 0.005); };
  set(D.A, a); set(D.B, b); set(D.C, a); set(D.D, b);
}
function setMaster(db) { E.masterDb = db; if (E.master) E.master.gain.setTargetAtTime(dbToGain(db), E.ctx.currentTime, 0.01); }
let fadeT = null;
function autoFade(beats) {      // fade the crossfader over to the other side (to the song you loaded there), in time with the music
  const from = E.xf, to = from <= 0 ? 1 : -1, d = D[from <= 0 ? "A" : "B"], secs = beats === "10s" ? 10 : (+beats || 16) * 60 / (d.effBpm || 120), t0 = performance.now();
  clearInterval(fadeT); const o = D[from <= 0 ? "B" : "A"]; if (o.buf && !o.playing) o.play();
  fadeT = setInterval(() => { const k = Math.min(1, (performance.now() - t0) / (secs * 1000)); E.xf = from + (to - from) * k; applyXf(); E.changed("xf"); if (k >= 1) clearInterval(fadeT); }, 30);
}

// ================================================================ recording the mix
let rec = null;
function audibleDeck(d) { return d.playing && d.p.fader > 0.05 && (d.xfg ?? 1) > 0.05; }
function logPlay(d) {              // a song counts once it has been heard for 2 seconds: once per load, and once per recording
  if (!d.song || !audibleDeck(d) || (d.logged && (!rec || d.inRec))) return;
  if (!(d.playing && d.pos() > (d.cue || 0) + 2)) return;
  if (!d.logged) { d.logged = true; ark.post("set", { path: d.song.path, played: true }).catch(() => {}); E.played.add(d.song.path); }
  if (rec && !d.inRec) { d.inRec = true; rec.cues.push({ t: Math.round(Math.max(0, rec.samples / rec.rate - 2) * 10) / 10, path: d.song.path, title: d.song.title, artist: d.song.artist, deck: d.id }); }
}
E.played = new Set();
async function recStart() {
  await audio(); if (rec) return;
  const ctx = E.ctx, r = await ark.post("rec_start", { rate: ctx.sampleRate });
  const node = ctx.createScriptProcessor(4096, 2, 2), sink = ctx.createGain(); sink.gain.value = 0;
  E.limit.connect(node); node.connect(sink).connect(ctx.destination);
  rec = { id: r.id, name: r.name, node, sink, rate: ctx.sampleRate, samples: 0, parts: [], size: 0, seq: 0, sending: Promise.resolve(), cues: [] };
  for (const d of Object.values(D)) d.inRec = false;
  node.onaudioprocess = e => {
    if (!rec) return;
    const L = e.inputBuffer.getChannelData(0), R = e.inputBuffer.getChannelData(1), out = new Int16Array(L.length * 2);
    for (let i = 0; i < L.length; i++) { out[2 * i] = Math.max(-32768, Math.min(32767, L[i] * 32767)); out[2 * i + 1] = Math.max(-32768, Math.min(32767, R[i] * 32767)); }
    rec.parts.push(out); rec.size += out.length; rec.samples += L.length;
    if (rec.size >= rec.rate * 2 * 3) flush();
  };
  E.changed("rec");
}
function b64(u8) { let s = ""; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); }
function flush() {
  if (!rec || !rec.parts.length) return rec && rec.sending;
  const all = new Int16Array(rec.size); let o = 0; for (const p of rec.parts) { all.set(p, o); o += p.length; }
  rec.parts = []; rec.size = 0;
  const r = rec, seq = r.seq++;
  r.sending = r.sending.then(() => ark.post("rec_chunk", { id: r.id, seq, data: b64(new Uint8Array(all.buffer)) })).catch(e => { E.note && E.note("Recording problem: " + e.message); });
  return r.sending;
}
async function recStop() {
  const r = rec; if (!r) return;
  r.node.onaudioprocess = null; flush(); rec = null;
  try { E.limit.disconnect(r.node); } catch (e) {} try { r.node.disconnect(); } catch (e) {}
  E.changed("rec"); E.note && E.note("Saving the mix…");
  await r.sending;
  try {
    const m = await ark.post("rec_stop", { id: r.id, cues: r.cues });
    E.note && E.note("Making the FLAC…");
    await finishMix(m);
    E.note && E.note(""); ark.toast(`Mix saved: ${m.name} (${fmt(m.secs)}). Add it to the library from My mixes.`);
  } catch (e) { E.note && E.note(""); ark.toast("Couldn't save the mix: " + e.message + ". It's kept: press Finish in My mixes."); }
  E.changed("mixes");
}
async function finishMix(m) {      // the recorded WAV -> a FLAC with its cue sheet (Arkstead converts; the WAV then goes)
  const f = await ark.audio.mixdown({ name: m.name, folder: "Mixes", rate: m.rate, tracks: [{ file: m.wav, channels: 2, gain_db: 0, pan: 0, start: 0 }] });
  return ark.post("rec_done", { id: m.id, file: f.file });
}
const recSecs = () => rec ? rec.samples / rec.rate : 0;

// ================================================================ Up next: your own list (never picked or reordered by Arkstead)
const upNext = [];
function addNext(song) { if (!upNext.some(s => s.path === song.path)) upNext.push(song); E.changed("next"); }
function loadNext(i) {           // onto a deck that isn't playing: the one that is quieter in the mix
  const s = upNext[i]; if (!s) return;
  const free = ["A", "B", "C", "D"].map(k => D[k]).filter(d => !d.playing && (d.id === "A" || d.id === "B" || E.decks === 4));
  const d = free.sort((a, b) => (a.xfg ?? 1) - (b.xfg ?? 1))[0];
  if (!d) return ark.toast("Both decks are playing. Stop one first, or load from search onto a deck.");
  upNext.splice(i, 1); E.changed("next"); return d.load(s);
}
// ================================================================ also sending the mix to speakers on the network (AirPlay)
// The page can't reach AirPlay itself, so it sends the master (after the limiter, like the recorder) to Arkstead,
// about a third of a second at a time, and Arkstead's server sends it on. The room hears it about 2 s later.
let air = null;
// A sound profile given to the speakers (Arkstead's player presets: general EQ + pre-amp) shapes only what they get.
const AIR_F = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
function airEq(ctx, profile) {
  const m = profile && profile.settings && profile.settings.on !== false && profile.settings.main; if (!m) return null;
  const pre = ctx.createGain(); pre.gain.value = Math.pow(10, (+m.pre || 0) / 20);
  let n = pre;
  AIR_F.forEach((f, i) => { const b = ctx.createBiquadFilter(); b.type = i === 0 ? "lowshelf" : i === AIR_F.length - 1 ? "highshelf" : "peaking";
    b.frequency.value = f; b.Q.value = 1.2; b.gain.value = +(m.bands || [])[i] || 0; n.connect(b); n = b; });
  const lim = ctx.createDynamicsCompressor(); lim.threshold.value = -1; lim.knee.value = 0; lim.ratio.value = 20; lim.attack.value = 0.003; lim.release.value = 0.25;
  n.connect(lim);
  return { first: pre, last: lim };
}
async function airStart(ids, profile) {
  await audio(); if (air) await airStop();
  const ctx = E.ctx, r = await ark.speakers.start(ids, ctx.sampleRate, 30);     // starts at 30% so nothing blasts; the speaker's own volume takes over from there
  const node = ctx.createScriptProcessor(4096, 2, 2), sink = ctx.createGain(); sink.gain.value = 0;
  const eq = airEq(ctx, profile);
  if (eq) { E.limit.connect(eq.first); eq.last.connect(node); } else E.limit.connect(node);
  node.connect(sink).connect(ctx.destination);
  air = { id: r.id, node, sink, eq, profile: eq ? profile.name : "", seq: 0, parts: [], size: 0, status: r, sending: Promise.resolve(), busy: 0 };
  node.onaudioprocess = e => {
    const a = air; if (!a) return;
    const L = e.inputBuffer.getChannelData(0), R = e.inputBuffer.getChannelData(1), out = new Int16Array(L.length * 2);
    for (let i = 0; i < L.length; i++) { out[2 * i] = Math.max(-32768, Math.min(32767, L[i] * 32767)); out[2 * i + 1] = Math.max(-32768, Math.min(32767, R[i] * 32767)); }
    a.parts.push(out); a.size += out.length;
    if (a.size >= ctx.sampleRate * 2 * .33) airFlush();
  };
  E.changed("air"); return r;
}
function airFlush() {
  const a = air; if (!a || !a.parts.length) return;
  const all = new Int16Array(a.size); let o = 0; for (const p of a.parts) { all.set(p, o); o += p.length; }
  a.parts = []; a.size = 0;
  if (a.busy > 6) return;                          // the server is behind: drop this piece rather than pile up delay
  const seq = a.seq++; a.busy++;
  a.sending = a.sending.then(() => ark.speakers.send(a.id, seq, b64(new Uint8Array(all.buffer))))
    .then(st => { a.busy--; if (st && air === a) { const was = JSON.stringify(a.status.speakers); a.status = st; if (JSON.stringify(st.speakers) !== was) E.changed("air"); } })
    .catch(er => { a.busy--; if (air === a) { air = null; airUnhook(a); E.changed("air"); E.note && E.note("Stopped sending to speakers: " + er.message); } });
}
async function airStop() {
  const a = air; if (!a) return; air = null;
  a.node.onaudioprocess = null; airUnhook(a);
  E.changed("air"); await ark.speakers.stop(a.id).catch(() => {});
}
function airUnhook(a) {
  try { E.limit.disconnect(a.eq ? a.eq.first : a.node); } catch (e) {}
  try { a.eq && a.eq.last.disconnect(); } catch (e) {} try { a.node.disconnect(); } catch (e) {}
}
function peak(an) { if (!an) return 0; const a = new Float32Array(an.fftSize); an.getFloatTimeDomainData(a); let m = 0; for (const v of a) { const x = Math.abs(v); if (x > m) m = x; } return m; }
Object.assign(window, { E, D, DECKS, audio, analyse, peaksOf, camFits, songInfo, songCache, applyXf, setMaster, autoFade, recStart, recStop, finishMix, recSecs, logPlay,
  upNext, addNext, loadNext, peak, fmt, dbToGain, sleep, getRec: () => rec, airStart, airStop, getAir: () => air });

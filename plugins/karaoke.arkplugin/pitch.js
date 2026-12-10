// Karaoke's pitch engine: all our own code, nothing downloaded.
//  * live(): the pitch of a short slice of a singer's mic (YIN), ~40 times a second per singer.
//  * tune(): the notes to sing, worked out once per song from the song itself. Arkstead decodes it, keeps what sits in
//    the middle of the stereo picture (where the lead vocal almost always is), and finds the strongest voice-range
//    pitch by harmonic summation, only while the timed lyrics say someone is singing. Then it joins the frames into notes.
//    Scoring ignores octaves, so a pitch found an octave off still scores right.
"use strict";
const Pitch = (() => {
  const hzToMidi = f => 69 + 12 * Math.log2(f / 440);
  const NAMES = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"];
  const noteName = m => NAMES[((Math.round(m) % 12) + 12) % 12];
  const pcDist = (a, b) => { let d = (a - b) % 12; if (d > 6) d -= 12; else if (d < -6) d += 12; return d; };    // -6..6, octave-free
  const fold = (a, b) => b + pcDist(a, b);                     // a, moved by octaves to be as near b as it gets

  // ------------------------------------------------------------ live pitch (YIN)
  let xb = null, db = null;
  function live(buf, rate) {
    const dec = Math.max(1, Math.round(rate / 12000)), n = Math.floor(buf.length / dec);
    if (!xb || xb.length < n) { xb = new Float32Array(n); db = new Float32Array(n); }
    const x = xb; let rms = 0;
    for (let i = 0; i < n; i++) { let s = 0; for (let j = 0; j < dec; j++) s += buf[i * dec + j]; s /= dec; x[i] = s; rms += s * s; }
    rms = Math.sqrt(rms / n);
    if (rms < 0.005) return { hz: 0, midi: null, rms, conf: 0 };
    const r = rate / dec, tmin = Math.max(2, Math.floor(r / 1100)), tmax = Math.min(Math.floor(r / 70), n >> 1), W = n - tmax, d = db;
    for (let t = 1; t <= tmax; t++) { let s = 0; for (let i = 0; i < W; i++) { const v = x[i] - x[i + t]; s += v * v; } d[t] = s; }
    let run = 0; d[0] = 1;
    for (let t = 1; t <= tmax; t++) { run += d[t]; d[t] = run ? d[t] * t / run : 1; }
    let tau = -1;
    for (let t = tmin; t <= tmax; t++) if (d[t] < 0.15) { while (t + 1 <= tmax && d[t + 1] < d[t]) t++; tau = t; break; }
    if (tau < 0) { let b = tmin; for (let t = tmin; t <= tmax; t++) if (d[t] < d[b]) b = t; if (d[b] < 0.28) tau = b; else return { hz: 0, midi: null, rms, conf: 0 }; }
    let tt = tau;
    if (tau > 1 && tau < tmax) { const a = d[tau - 1], b = d[tau], c = d[tau + 1], den = a + c - 2 * b; if (den > 0) tt = tau + (a - c) / (2 * den); }
    const hz = r / tt;
    return { hz, midi: hzToMidi(hz), rms, conf: 1 - d[tau] };
  }

  // ------------------------------------------------------------ FFT (radix 2, in place)
  function fft(re, im) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) { let bit = n >> 1; for (; j & bit; bit >>= 1) j ^= bit; j ^= bit; if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang), h = len >> 1;
      for (let i = 0; i < n; i += len) {
        let cr = 1, ci = 0;
        for (let k = 0; k < h; k++) {
          const a = i + k, b = a + h, xr = re[b] * cr - im[b] * ci, xi = re[b] * ci + im[b] * cr;
          re[b] = re[a] - xr; im[b] = im[a] - xi; re[a] += xr; im[a] += xi;
          const nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
        }
      }
    }
  }

  // ------------------------------------------------------------ the notes to sing
  // spans: [[a, b], ...] seconds when someone sings. onProgress(0..1). Resolves [{a, b, m}] (m: MIDI, fractional).
  async function tune(bytes, spans, onProgress) {
    const R = 11025, N = 2048, H = 256, half = N >> 1, binHz = R / N;
    const ac = new (window.OfflineAudioContext || window.webkitOfflineAudioContext)(2, R, R);
    const ab = await new Promise((ok, no) => { const p = ac.decodeAudioData(bytes, ok, no); if (p && p.then) p.then(ok, no); });
    const L = ab.getChannelData(0), Rt = ab.numberOfChannels > 1 ? ab.getChannelData(1) : null, len = L.length, sr = ab.sampleRate;
    const win = new Float32Array(N); for (let i = 0; i < N; i++) win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1));
    const lr = new Float32Array(N), li = new Float32Array(N), rr = new Float32Array(N), ri = new Float32Array(N), M = new Float32Array(half);
    const MLO = 45, MHI = 81, STEP = 0.2, NC = Math.round((MHI - MLO) / STEP) + 1;
    const harm = [];          // for each candidate, the bins of its harmonics
    for (let c = 0; c < NC; c++) { const f0 = 440 * Math.pow(2, (MLO + c * STEP - 69) / 12), hs = []; for (let h = 1; h <= 8; h++) { const b = f0 * h / binHz; if (b < half - 1) hs.push(b); } harm.push(hs); }
    const HW = [1, .8, .64, .51, .41, .33, .26, .21];
    // which frames to look at: inside the sung spans
    const frames = [];
    spans.forEach(([a, b]) => { for (let t = Math.max(0, a - 0.05); t <= b + 0.05; t += H / sr) frames.push(t); });
    frames.sort((x, y) => x - y);
    const out = [];            // [t, midi, salience]
    for (let fi = 0; fi < frames.length; fi++) {
      if (fi % 150 === 0) { onProgress && onProgress(fi / frames.length); await new Promise(r => setTimeout(r, 0)); }
      const t = frames[fi], s0 = Math.round(t * sr) - half;
      if (s0 + N >= len || s0 < 0) continue;
      for (let i = 0; i < N; i++) { const w = win[i]; lr[i] = L[s0 + i] * w; li[i] = 0; if (Rt) { rr[i] = Rt[s0 + i] * w; ri[i] = 0; } }
      fft(lr, li); if (Rt) fft(rr, ri);
      let peak = 0, en = 0;
      for (let k = 1; k < half; k++) {
        let m;
        if (Rt) {
          const sr_ = lr[k] + rr[k], si = li[k] + ri[k], dr = lr[k] - rr[k], di = li[k] - ri[k];
          const mag = Math.hypot(sr_, si) / 2, diff = Math.hypot(dr, di), tot = Math.hypot(lr[k], li[k]) + Math.hypot(rr[k], ri[k]) + 1e-9;
          const w = Math.max(0, 1 - diff / tot);           // 1 for what's in the middle, 0 for what's off to one side
          m = mag * w * w;
        } else m = Math.hypot(lr[k], li[k]);
        M[k] = Math.sqrt(m); if (M[k] > peak) peak = M[k];
        if (k * binHz > 80 && k * binHz < 4000) en += m * m;
      }
      if (peak < 1e-4) continue;
      let best = -1, bs = 0, sum = 0;
      for (let c = 0; c < NC; c++) {
        const hs = harm[c]; let s = 0;
        for (let h = 0; h < hs.length; h++) { const b = hs[h], k = Math.floor(b), f = b - k; s += HW[h] * (M[k] * (1 - f) + M[k + 1] * f); }
        sum += s; if (s > bs) { bs = s; best = c; }
      }
      if (best < 0) continue;
      out.push([t, MLO + best * STEP, bs / (sum / NC + 1e-9), en]);
    }
    onProgress && onProgress(1);
    return notesFrom(out, H / sr);
  }

  // frames -> notes: drop weak frames, smooth, cut where the pitch moves or stops
  function notesFrom(fr, dt) {
    if (!fr.length) return [];
    const sal = fr.map(f => f[2]).sort((a, b) => a - b), cut = sal[Math.floor(sal.length * 0.25)];
    const ens = fr.map(f => f[3] || 0).sort((a, b) => a - b), loud = ens[Math.floor(ens.length * 0.6)] * 0.12;     // quiet in the middle: nobody's singing
    const keep = fr.filter(f => f[2] >= cut && f[2] > 1.25 && (f[3] == null || f[3] >= loud));
    // median of 5 (octave-free, around the middle one)
    const sm = keep.map((f, i) => {
      const nb = []; for (let j = i - 2; j <= i + 2; j++) if (keep[j] && Math.abs(keep[j][0] - f[0]) < dt * 3.5) nb.push(fold(keep[j][1], f[1]));
      nb.sort((a, b) => a - b); return [f[0], nb[nb.length >> 1]];
    });
    const notes = []; let cur = null;
    const close = () => { if (cur && cur.b - cur.a >= 0.09) { cur.ms.sort((a, b) => a - b); notes.push({ a: +cur.a.toFixed(3), b: +cur.b.toFixed(3), m: cur.ms[cur.ms.length >> 1] }); } cur = null; };
    for (const [t, m] of sm) {
      if (cur && (t - cur.b > dt * 2.6 || Math.abs(pcDist(m, cur.ms[cur.ms.length >> 1])) > 0.7)) close();
      if (!cur) cur = { a: t, b: t, ms: [] };
      cur.ms.push(fold(m, cur.ms.length ? cur.ms[0] : m)); cur.b = t + dt;
    }
    close();
    // one octave band that follows the tune: each note as near the one before as it gets, then centred
    for (let i = 1; i < notes.length; i++) notes[i].m = fold(notes[i].m, notes[i - 1].m);
    const ms = notes.map(n => n.m).sort((a, b) => a - b), mid = ms[ms.length >> 1] || 60, shift = 12 * Math.round((60 - mid) / 12);
    notes.forEach(n => { n.m = +(n.m + shift).toFixed(2); while (n.m > mid + shift + 12) n.m -= 12; while (n.m < mid + shift - 12) n.m += 12; });
    // tiny notes between two of the same pitch are joined
    const out = [];
    for (const n of notes) {
      const p = out[out.length - 1];
      if (p && n.a - p.b < 0.06 && Math.abs(pcDist(n.m, p.m)) < 0.5) p.b = n.b; else out.push(n);
    }
    return out;
  }

  return { live, tune, notesFrom, hzToMidi, noteName, pcDist, fold };
})();

// Karaoke: lyrics in time with the song, singers with their own mics, scores, results, and practice against a ghost.
"use strict";
const $ = s => document.querySelector(s);
const ark = window.arkstead;
const LEAD = 0.08;                 // the same small lead Arkstead's own lyrics use
const STEP = 0.05;                 // a saved run keeps one pitch every 50 ms
const TUNE_V = 3;
const COLORS = ["#5aa9ff", "#ff9f43", "#ff6fae", "#4fd18b", "#b28dff", "#f2e85c"];
const MAX_SINGERS = 6;
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = x => x == null || isNaN(x) ? "–" : Math.round(x * 100) + "%";
const ms = x => x == null || isNaN(x) ? "–" : (x >= 0 ? "+" : "−") + Math.abs(Math.round(x * 1000)) + " ms";

let song = null, lyr = null, L = [], secs = 0;
let t0 = 0, at = performance.now(), playing = false;
let nudge = 0, plainUser = 0, pickRows = [];
const S = { focus: 2, size: 1, score: true, tolerance: 1, singers: [], theme: "neon", bg: "auto", chars: {}, sound: false };       // kept in Karaoke's own folder
let singers = [];
let tune = null, tuneState = "none", tuneProg = 0, tuneErr = "";
let practice = false, ghost = null, runsList = [], loopS = -1, holdNext = false, lastRes = null, pendingPrac = null;

// ---------------------------------------------------------------- time
const now = () => playing ? t0 + (performance.now() - at) / 1000 : t0;
const lyrTime = () => now() + LEAD + (((lyr && lyr.offset) || 0) + nudge) / 1000;
function setTime(t, p) { t0 = +t || 0; at = performance.now(); if (p != null) playing = !!p; }

// ---------------------------------------------------------------- settings
let saveT = 0;
function saveSettings() {
  S.singers = singers.map(g => ({ name: g.name, color: g.color, avatar: g.avatar, device: g.device, deviceName: g.deviceName, kind: g.kind, channel: g.channel, delay: g.delay, nomic: !!g.nomic }));
  clearTimeout(saveT); saveT = setTimeout(() => ark.post("settings", { focus: S.focus, size: S.size, score: S.score, tolerance: S.tolerance, singers: S.singers,
    theme: S.theme, bg: S.bg, chars: S.chars, sound: S.sound }).catch(() => {}), 600);
}
function applySize() { document.documentElement.style.setProperty("--size", S.size); requestAnimationFrame(() => place(curS, true)); }

// ---------------------------------------------------------------- lines
// Arkstead gives [[seconds, text, words?], ...]; words are [[seconds, word], ...] when the file times each word.
function prep(lines) {
  const out = lines.filter(x => x[0] != null).map(x => ({ t: +x[0], text: String(x[1] || "").trim(), words: Array.isArray(x[2]) && x[2].length ? x[2] : null }));
  out.forEach((l, i) => {
    const nx = out[i + 1] ? out[i + 1].t : l.t + 12, gap = Math.max(0.3, nx - l.t), chars = l.text.length;
    l.next = nx;
    l.end = l.words ? Math.min(nx, +l.words[l.words.length - 1][0] + Math.max(0.5, Math.min(1.6, l.words[l.words.length - 1][1].length * 0.12)))
                    : l.t + Math.min(gap * 0.92, Math.max(1.4, chars * 0.105 + 1));
  });
  return out;
}
const idxAt = t => { let i = -1; for (let k = 0; k < L.length; k++) { if (L[k].t <= t) i = k; else break; } return i; };
const sungNear = (i, d) => { for (let k = i + d; k >= 0 && k < L.length; k += d) if (L[k].text) return k; return -1; };
function wordsOf(l) {
  const box = document.createDocumentFragment(), ws = l.words ? l.words.map(w => String(w[1])) : l.text.split(/\s+/).filter(Boolean);
  ws.forEach((w, j) => { const s = document.createElement("span"); s.className = "w"; s.textContent = w; box.append(s); if (j < ws.length - 1) box.append(" "); });
  return box;
}

// The whole song's lines are drawn once; moving to the next line slides the column and changes colours, nothing else.
let sungIdx = [], lineEls = [], curS = -2;
function buildTrack() {
  const tr = $("#track"); tr.textContent = ""; sungIdx = []; lineEls = []; curS = -2;
  L.forEach((l, i) => { if (!l.text) return; const d = document.createElement("div"); d.className = "ln far"; d.append(wordsOf(l)); tr.append(d); sungIdx.push(i); lineEls.push(d); });
}
function sungAt(i) { let s = -1; for (let k = 0; k < sungIdx.length && sungIdx[k] <= i; k++) s = k; return s; }
function place(s, instant) {
  if (s < 0 || !lineEls[s]) return;
  const F = Math.max(1, Math.min(4, S.focus | 0));
  lineEls.forEach((el, k) => {
    const c = k < s ? (k < s - 2 ? "ln past far" : "ln past") : k === s ? "ln cur" : k < s + F ? "ln focus" : k < s + F + 2 ? "ln" : "ln far";
    if (el.className !== c) { el.className = c; if (k !== s) el.querySelectorAll(".w").forEach(w => w.style.removeProperty("--p")); }
  });
  const view = $("#view").clientHeight, a = lineEls[s], b = lineEls[Math.min(lineEls.length - 1, s + F - 1)];
  const top = a.offsetTop, bot = b.offsetTop + b.offsetHeight;
  const y = Math.round(Math.max(view * 0.5 - (top + bot) / 2, view * 0.06 - top));
  const tr = $("#track");
  if (instant) { tr.style.transition = "none"; tr.style.transform = `translateY(${y}px)`; void tr.offsetHeight; tr.style.transition = ""; }
  else tr.style.transform = `translateY(${y}px)`;
}
function paintWords(s, l, t) {
  const spans = lineEls[s] ? lineEls[s].querySelectorAll(".w") : [];
  if (!spans.length) return;
  if (l.words) {
    spans.forEach((sp, j) => {
      const a = +l.words[j][0], b = j + 1 < l.words.length ? +l.words[j + 1][0] : l.end;
      sp.style.setProperty("--p", (Math.max(0, Math.min(1, (t - a) / Math.max(0.05, b - a))) * 100).toFixed(1) + "%");
    });
    return;
  }
  const total = l.text.replace(/\s+/g, "").length || 1, done = Math.max(0, Math.min(1, (t - l.t) / Math.max(0.2, l.end - l.t))) * total;
  let c = 0;
  spans.forEach(sp => { const n = sp.textContent.length; sp.style.setProperty("--p", (Math.max(0, Math.min(1, (done - c) / n)) * 100).toFixed(1) + "%"); c += n; });
}
function dots(el, left) {           // three dots that go out one a second before the singing starts
  const n = Math.max(0, Math.min(3, Math.ceil(left)));
  if (el.childElementCount !== 3) el.innerHTML = "<i></i><i></i><i></i>";
  [...el.children].forEach((d, k) => d.classList.toggle("off", k >= n));
}

// ---------------------------------------------------------------- what's on screen
function view(which) {
  $("#card").hidden = which !== "card"; $("#track").hidden = which !== "lines"; document.body.classList.toggle("card-on", which === "card");
  $("#msg").hidden = which !== "msg"; $("#plain").hidden = which !== "plain";
  if (which !== "lines") $("#gap").hidden = true;
}
function message(big, small, find = false) {
  view("msg"); $("#msg .big").textContent = big; $("#msg .small").textContent = small || ""; $("#msgFind").hidden = !find;
}
let shown = "";
function frame() {
  requestAnimationFrame(frame);
  if (song && lyr) {
    if (lyr.synced && L.length) lyricsFrame();
    else if (!$("#plain").hidden && secs > 0 && playing && performance.now() - plainUser > 8000) {    // words without timing: roll along with the song
      const p = $("#plain"), max = p.scrollHeight - p.clientHeight, want = Math.max(0, Math.min(1, (now() - 8) / Math.max(30, secs - 25))) * max;
      if (Math.abs(p.scrollTop - want) > 1) p.scrollTop += (want - p.scrollTop) * 0.06;
    }
  }
  scoreFrame();
  drawHW();
  drawCards();
}
function lyricsFrame() {
  const t = lyrTime(), i = idxAt(t), s = i < 0 ? -1 : sungAt(i);
  if (s < 0) {                                    // before the first words: the song's name and a count-in
    if (shown !== "card") { view("card"); shown = "card"; curS = -2; }
    const first = L[sungIdx[0] != null ? sungIdx[0] : 0], left = first.t - t;
    $("#cardDots").style.visibility = left <= 3.2 ? "visible" : "hidden"; dots($("#cardDots"), left);
    return;
  }
  if (shown !== "lines") { view("lines"); shown = "lines"; place(s, true); curS = s; }
  else if (s !== curS) { place(s, false); curS = s; }
  const l = L[sungIdx[s]];
  paintWords(s, l, t);
  const ni = sungNear(i, +1), wait = ni >= 0 ? L[ni].t - t : Infinity, rest = wait > 2.5 && (!L[i].text || t > l.end + 0.8);    // a real break, not a breath
  $("#track").classList.toggle("rest", rest);
  $("#gap").hidden = !rest;
  if (rest) { const gd = $("#gapDots"); gd.style.visibility = wait <= 3.2 ? "visible" : "hidden"; dots(gd, wait); }
  else if (!$("#gap").hidden) $("#gap").hidden = true;
  if (practice && loopS >= 0 && lineEls[loopS]) {          // loop: back to the start of the same line
    const ll = L[sungIdx[loopS]];
    if (t > ll.end + 0.35 || t < ll.t - 4) seekTo(Math.max(0, ll.t - 1.5));
  }
}
requestAnimationFrame(frame);

async function setSong(s) {
  const same = s && song && s.path === song.path;
  if (same && lyr) { song = s; return; }
  if (song && !same) { if (scoredAny() && !holdNext) finish(true); sungKeep(song); }
  if (holdNext && s && !same) { holdNext = false; ark.player.pause().catch(() => {}); }
  song = s; $("#np").textContent = s ? [s.title, s.artist].filter(Boolean).join(" · ") : ""; $("#bEnd").hidden = !s;
  lyr = null; L = []; shown = ""; curS = -2; secs = (s && s.secs) || 0; tune = null; tuneState = "none"; ghost = null; runsList = []; loopS = -1; $("#bLoop").classList.remove("on");
  singers.forEach(newRun); hwShow(); renderSingers();
  if (typeof lookSong === "function") lookSong(s);
  if (!s) { view("none"); return; }                     // the "Who's singing?" stage (look.js) shows instead
  $("#card .t").textContent = s.title || "Untitled"; $("#card .a").textContent = [s.artist, s.album].filter(Boolean).join(" · ");
  view("card"); shown = "card"; $("#cardDots").style.visibility = "hidden";
  try { lyr = await ark.lyrics(s.path); } catch (e) { if (song === s) message("Can't sing along with this one", e.message); return; }
  if (song !== s) return;
  if (!secs) { try { const tr = await ark.track(s.path); secs = (tr && tr.duration) || 0; } catch (e) {} }
  if (!lyr.has || !lyr.lines.length) {
    message(`No lyrics for “${s.title || "this song"}” yet`, "Find lyrics opens Arkstead's Lyrics panel. As soon as lyrics are saved there, they show up here.", true);
    const again = setInterval(async () => {           // pick them up when they're found or written
      if (song !== s) return clearInterval(again);
      try { const x = await ark.lyrics(s.path); if (x.has && x.lines.length && song === s) { clearInterval(again); lyr = null; song = null; setSong(s); } } catch (e) {}
    }, 4000);
    return;
  }
  if (lyr.synced) { L = prep(lyr.lines); if (!L.some(l => l.text)) lyr.synced = false; }
  if (lyr.synced) { buildTrack(); shown = ""; }
  else {
    const p = $("#plain"); p.textContent = "";
    const note = document.createElement("span"); note.className = "note"; note.textContent = "These lyrics have no timing, so they roll along with the song. Scoring needs timed lyrics.";
    p.append(note, lyr.lines.map(x => x[1]).join("\n")); p.scrollTop = 0; view("plain"); shown = "plain";
  }
  hwShow();
  loadRuns(s);
  loadTune(s);
  if (pendingPrac && pendingPrac.path === s.path) { const id = pendingPrac.id; pendingPrac = null; startPractice(id); }
}

// ---------------------------------------------------------------- the notes to sing
const needTune = () => lyr && lyr.synced && S.score && (singers.some(g => !g.nomic) || practice);
function spansOf() {          // when someone sings, in the song's own time (the lyrics file may be shifted)
  const sh = -(LEAD + (((lyr && lyr.offset) || 0) / 1000)), sp = [];
  L.forEach(l => {
    if (!l.text) return;
    if (l.words) l.words.forEach((w, j) => sp.push([+w[0] + sh - 0.05, (j + 1 < l.words.length ? +l.words[j + 1][0] : l.end) + sh + 0.1]));
    else sp.push([l.t + sh - 0.05, l.end + sh + 0.3]);
  });
  sp.sort((a, b) => a[0] - b[0]);
  const out = [];
  sp.forEach(s => { const p = out[out.length - 1]; if (p && s[0] <= p[1] + 0.05) p[1] = Math.max(p[1], s[1]); else out.push(s.slice()); });
  return out;
}
async function loadTune(s) {
  if (!lyr || !lyr.synced) return;
  if (tuneState === "none") {
    tuneState = "looking";
    try { const r = await ark.get("tune", { path: s.path }); if (song !== s) return;
      if (r.tune && r.tune.v === TUNE_V && r.tune.notes && r.tune.notes.length) return setTune(r.tune.notes); } catch (e) {}
    if (song === s) tuneState = "none";
  }
  if (tuneState === "none" && needTune()) makeTune(s);
}
async function makeTune(s) {
  tuneState = "working"; tuneProg = 0; tuneErr = "";
  try {
    const bytes = await ark.songData(s.path);
    if (song !== s) return;
    const notes = await Pitch.tune(bytes, spansOf(), p => { if (song === s) tuneProg = p; });
    if (song !== s) return;
    if (!notes.length) throw new Error("no clear singing found in the song");
    setTune(notes);
    ark.post("tune", { path: s.path, title: s.title, artist: s.artist, v: TUNE_V, method: "middle of the stereo, harmonic sum, inside the timed lyrics", notes }).catch(() => {});
  } catch (e) { if (song === s) { tuneState = "failed"; tuneErr = e.message || String(e); } }
}
function setTune(notes) {
  const ms_ = notes.map(n => n.m);
  tune = { notes, lo: Math.floor(Math.min(...ms_)) - 2, hi: Math.ceil(Math.max(...ms_)) + 2 };
  tuneState = "ready";
  singers.forEach(newRun);
}
function noteAt(t) {           // the last note that starts at or before t
  const n = tune ? tune.notes : []; let lo = 0, hi = n.length - 1, r = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (n[m].a <= t) { r = m; lo = m + 1; } else hi = m - 1; }
  return r;
}
const refAt = t => { const i = noteAt(t); return i >= 0 ? tune.notes[i].m : tune && tune.notes.length ? tune.notes[0].m : 60; };

// ---------------------------------------------------------------- singers
// singers without a mic sang this song if it played a while with them on stage: kept for tonight's leaderboard
let sungSecs = 0, sungTick = 0, sungDone = "";
setInterval(() => { const t = performance.now(); if (playing && song && lyr && lyr.has) sungSecs += Math.min(2, (t - (sungTick || t)) / 1000); sungTick = t; }, 1000);
function sungKeep(s) {
  const who = singers.filter(g => g.nomic), played = sungSecs; sungSecs = 0;
  if (!s || !who.length || practice || played < 30 || sungDone === s.path + "@" + Math.round(performance.now() / 60000)) return;
  sungDone = s.path + "@" + Math.round(performance.now() / 60000);
  ark.post("sung", { path: s.path, title: s.title, artist: s.artist, singers: who.map(g => ({ name: g.name, color: g.color, avatar: g.avatar, cheers: g.claps || 0 })) }).catch(() => {});
  who.forEach(g => { g.claps = 0; }); renderSingers();
}
function newRun(g) {         // where scoring starts is set by the first sound heard (the song may be anywhere by then)
  g.run = { st: [], sm: [], grid: new Map(), marks: [], ni: 0, pts: 0, streak: 0, best: 0, lastT: null, lk: -1, stars: new Map() };
}
const firstNoteAfter = t => { let ni = 0; while (tune && ni < tune.notes.length && tune.notes[ni].b + 0.25 < t) ni++; return ni; };
function makeSinger(o) {
  const g = Object.assign({ name: "", color: COLORS[0], device: "", deviceName: "", channel: -1, delay: null, avatar: null }, o);
  g.avatar = Avatars.clean(g.avatar, nextChar());
  g.mic = null; g.state = g.nomic ? "nomic" : "off"; g.err = ""; g.level = 0; g.spec = null; g.lastM = null; g.lastAt = 0; g.claps = 0;
  newRun(g); return g;
}
async function openMic(g) {
  if (g.nomic) { g.state = "nomic"; renderSingers(); return; }
  if (g.mic) { ark.mic.close(g.mic.id).catch(() => {}); g.mic = null; }
  g.state = "opening"; g.err = ""; renderSingers();
  try {
    g.mic = await ark.mic.open(g.device, g.channel);
    g.deviceName = g.deviceName || g.mic.name; g.kind = g.kind || g.mic.kind; g.state = "on";
    if (g.delay == null) g.delay = Math.round((g.mic.latencyMs || 0) + (g.kind === "bluetooth" ? 160 : 0));
    if (g.mic.channels === 2 && g.channel < 0 && !singers.some(x => x !== g && x.device === g.device) && !g.toldSplit) {
      g.toldSplit = true; ark.toast(`${g.deviceName} has two inputs: tap ${g.name} and choose Split for a second singer`);
    }
  } catch (e) { g.state = "error"; g.err = e.message || String(e); }
  renderSingers(); saveSettings();
}
// a character nobody is using yet (each new singer gets the next one; they can change it from their card)
function nextChar() { const used = new Set(singers.map(g => g.avatar && g.avatar.c)); const c = Avatars.CHARS.find(x => !used.has(x.id)); return (c || Avatars.CHARS[singers.length % Avatars.CHARS.length]).id; }
const avOf = (g, px) => Avatars.el("av/", g.avatar, px, `${g.name}'s character`);
function addSinger(mic) {
  const used = singers.map(g => g.color), color = COLORS.find(c => !used.includes(c)) || COLORS[singers.length % COLORS.length];
  const g = makeSinger({ name: "Singer " + (singers.length + 1), color, device: mic.id, deviceName: mic.name, kind: mic.kind });
  singers.push(g); openMic(g); hwShow();
  if (lyr && song && tuneState === "none") loadTune(song);
}
// a singer without a mic: a name and a character. They're on stage, in the queue, in the duet and on the leaderboard
// (for songs they sang); only scoring needs a mic.
function addNoMic(name, avatar) {
  const used = singers.map(g => g.color), color = COLORS.find(c => !used.includes(c)) || COLORS[singers.length % COLORS.length];
  const g = makeSinger({ name: name || "Singer " + (singers.length + 1), color, nomic: true, avatar });
  singers.push(g); renderSingers(); saveSettings();
  if (typeof critters !== "undefined") critters.react("Hi " + g.name + "!", g.avatar, g.color);
  return g;
}
function noMicForm(anchor, note) {
  let av = Avatars.clean(null, nextChar());
  const go = () => { const nm = $("#nmName"), name = nm ? nm.value.trim().slice(0, 40) : ""; closePop(); addNoMic(name, av); };
  // a sheet: name, character, one big Add singer button. A mic is optional; the note about mics comes last, in one line.
  openPop(anchor, `<div class="lab">Name</div><input id="nmName" maxlength="40" placeholder="Their name" aria-label="Singer's name" value="Singer ${singers.length + 1}" enterkeyhint="done">
    <div class="lab">Character</div><div class="avpick" id="nmAv"></div>
    <div class="note">No mic needed to sing along. Scores need a mic; add one later from their card.</div>${note || ""}`, p => {
      avPicker(p.querySelector("#nmAv"), av, a => { av = a; });
      const nm = p.querySelector("#nmName");
      if (!COARSE) setTimeout(() => { nm.focus(); nm.select(); }, 30);     // on a phone the keyboard would cover the sheet: tap the name to change it
      nm.onkeydown = e => { if (e.key === "Enter") go(); };
      p.onclick = e => { micLineClick(e); };
    }, { title: "Add a singer", done: "Add singer", onDone: go });
}
// Mics on a plain-http page: one line and a "Why?" that opens the detail (and the secure address, when there is one)
function micLine(w) {
  if (!w || w.secure) return "";
  return `<div class="note mic1">🎤 Mics need the secure (https) address. <button type="button" class="lnk" data-why="1" aria-expanded="false">Why?</button></div>
    <div class="why" hidden>${insecureNote(w)}</div>`;
}
function micLineClick(e) {
  const b = e.target.closest("button"); if (!b) return false;
  if (b.dataset.why) { const w = b.closest(".mic1").nextElementSibling, open = w.hidden; w.hidden = !open; b.setAttribute("aria-expanded", open); b.textContent = open ? "Hide" : "Why?"; return true; }
  if (b.dataset.secure) { ark.mic.goSecure().catch(er => ark.toast(er.message)); return true; }
  return false;
}
// one 2-channel device, two singers: left = this singer, right = a new one
function splitSinger(g) {
  g.channel = 0; openMic(g);
  const used = singers.map(x => x.color), color = COLORS.find(c => !used.includes(c)) || COLORS[singers.length % COLORS.length];
  const h = makeSinger({ name: "Singer " + (singers.length + 1), color, device: g.device, deviceName: g.deviceName, kind: g.kind, channel: 1 });
  singers.push(h); openMic(h); hwShow();
  ark.toast(`${g.name} sings into the left input, ${h.name} into the right`);
}
function removeSinger(g) {
  if (g.mic) ark.mic.close(g.mic.id).catch(() => {});
  singers = singers.filter(x => x !== g); renderSingers(); hwShow(); saveSettings();
}
let cardRefs = new Map();
function renderSingers() {
  const box = $("#singers"); cardRefs = new Map();
  box.hidden = (!singers.length && !practice) || (!song && !practice);
  if (typeof whoStage === "function") whoStage();
  if (practice) {
    const g = singers[0];
    box.innerHTML = `<div class="pc" style="--c:${g ? g.color : "#fff"};border-color:${g ? g.color + "80" : "var(--line)"}"><span class="k">${g ? esc(g.name) + ", this run" : "Add a singer to practise"}</span><span class="v" id="pcYou">–</span><span id="pcYouSt"></span></div>
      <div class="pc ghost"><span class="k" id="pcGhK">No ghost yet</span><span class="v" id="pcGh">–</span><span id="pcGhSt"></span></div>
      <div class="pc"><span class="k">Runs on this song</span><canvas id="pcRuns"></canvas><span id="pcRunsSt"></span></div>`;
    drawRuns();
    return;
  }
  box.innerHTML = "";
  singers.forEach((g, k) => {
    const b = document.createElement("button"); b.className = "sg" + (g.state === "on" ? "" : g.nomic ? " nomic" : " off"); b.style.setProperty("--c", g.color); b.dataset.k = k;
    b.setAttribute("aria-label", `${g.name}: microphone, delay and colour`);
    const micTx = g.nomic ? "No mic: singing along" : g.state === "on" && g.held ? "Tap here to start listening" : g.state === "on" ? `${g.deviceName}${g.channel === 0 && g.mic && g.mic.channels === 2 ? " · left" : g.channel === 1 && g.mic && g.mic.channels === 2 ? " · right" : ""}${g.delay ? ` · ${g.delay} ms` : ""}` : g.state === "opening" ? "Opening the mic…" : g.err ? g.err : "Tap to pick a mic";
    b.innerHTML = `<div class="hd"><span class="avs"></span><i class="dot"></i><span class="nm">${esc(g.name)}</span><span class="mic">${esc(micTx)}</span><span class="pts">0</span></div>
      <canvas></canvas><div class="st"><span>Pitch <b>–</b></span><span>Timing <b>–</b></span><span class="sk"></span></div>`;
    const av = avOf(g, 34); b.querySelector(".avs").replaceWith(av);
    b.querySelector(".st").insertAdjacentHTML("beforeend", `<span class="stars" title="Line stars">★ <b>0</b></span>`);
    if (g.nomic) { b.querySelector(".st").innerHTML = `<span class="hint">Add a mic to score</span><span class="clap" role="button" data-clap="${k}" title="Cheer for ${esc(g.name)}">👏 <b>${g.claps || 0}</b></span>`; b.querySelector("canvas").remove(); b.querySelector(".pts").textContent = ""; }
    box.append(b);
    cardRefs.set(g, { pts: b.querySelector(".pts"), cv: b.querySelector("canvas"), st: b.querySelectorAll(".st b"), sk: b.querySelector(".sk"), av, stars: b.querySelector(".stars b") });
  });
}
$("#singers").addEventListener("click", e => {
  const c = e.target.closest("[data-clap]");
  if (c) { const g = singers[+c.dataset.clap]; if (g) clapFor(g); return; }
  const b = e.target.closest(".sg"); if (!b) return;
  const g = singers[+b.dataset.k];
  if (g && g.held) { ark.mic.resume().catch(() => {}); return; }
  singerMenu(g, b);
});

// a cheer for a singer without a mic (from the 👏 on their card): it fills the duet bar when nobody is scoring
function clapFor(g) {
  g.claps = (g.claps || 0) + 1;
  const r = cardRefs.get(g); if (r && r.av) Avatars.act(r.av, "cheer");
  const el = document.querySelector(`[data-clap="${singers.indexOf(g)}"] b`); if (el) el.textContent = g.claps;
  if (typeof meterAdd === "function") meterAdd(0.03);
  if (typeof lookSound === "function") lookSound("cheer");
}

// live frames from Arkstead: one slice of sound per mic, ~40 a second
ark.mic.onFrame(f => {
  const g = singers.find(x => x.mic && x.mic.id === f.id); if (!g) return;
  if ((f.live === false) !== !!g.held) { g.held = f.live === false; renderSingers(); }      // the phone is holding the mic back until a tap
  const p = Pitch.live(f.wave, f.rate);
  g.level = p.rms; g.spec = f.spec; g.wave = f.wave;
  if (p.midi != null) { g.lastM = p.midi; g.lastAt = performance.now(); }
  if (f.t == null || !f.playing || !tune || !S.score) return;
  const t = f.t - (g.delay || 0) / 1000 - (f.wave.length / f.rate) / 2, r = g.run;
  if (r.lastT == null) r.ni = Math.max(r.ni, firstNoteAfter(t));
  else if (t < r.lastT - 0.6) rewind(g, t);
  else if (t > r.lastT + 1.5) r.ni = Math.max(r.ni, firstNoteAfter(t));     // jumped ahead: skipped notes don't count
  r.lastT = t;
  const m = p.midi == null ? null : p.midi;
  r.st.push(t); r.sm.push(m);
  r.grid.set(Math.round(t / STEP), m == null ? null : Math.round(Pitch.fold(m, refAt(t)) * 10) / 10);
});
ark.mic.onGone(x => { const g = singers.find(s => s.mic && s.mic.id === x.id); if (g) { g.mic = null; g.state = "error"; g.err = "Unplugged or switched off. Tap to pick again."; renderSingers(); } });

function rewind(g, t) {          // the song went back (a jump, or looping a line): forget what's after
  const r = g.run;
  let k = r.st.length; while (k > 0 && r.st[k - 1] >= t) k--;
  r.st.length = k; r.sm.length = k;
  const gi = Math.round(t / STEP); [...r.grid.keys()].forEach(x => { if (x >= gi) r.grid.delete(x); });
  const ni = firstNoteAfter(t);
  r.ni = ni; r.marks.length = Math.min(r.marks.length, ni);
  r.lk = lineAtSong(t) - 1; [...r.stars.keys()].forEach(k => { if (k > r.lk) r.stars.delete(k); });
  r.pts = 0; r.streak = 0; r.best = 0;
  r.marks.forEach(mk => { if (!mk) return; r.streak = mk.hit ? r.streak + 1 : 0; r.best = Math.max(r.best, r.streak); r.pts += mk.pts; });
}
function scoreNote(g, i) {
  const r = g.run, n = tune.notes[i], tol = S.tolerance || 1;
  let lo = 0, hi = r.st.length; while (lo < hi) { const m = (lo + hi) >> 1; if (r.st[m] < n.a - 0.35) lo = m + 1; else hi = m; }
  let cnt = 0, v = 0, h = 0, on = null;
  const phrase = i === 0 || n.a - tune.notes[i - 1].b >= 0.25;
  for (let k = lo; k < r.st.length && r.st[k] <= n.b; k++) {
    const t = r.st[k], m = r.sm[k];
    if (phrase && on == null && m != null && t <= n.a + 0.5) {        // when the singer came in
      if (Math.abs(Pitch.pcDist(m, n.m)) <= 1.5) on = t - n.a;
    }
    if (t < n.a) continue;
    cnt++;
    if (m != null) { v++; if (Math.abs(Pitch.pcDist(m, n.m)) <= tol) h++; }
  }
  const hit = cnt > 0 && h >= Math.max(1, 0.4 * cnt);
  r.streak = hit ? r.streak + 1 : 0; r.best = Math.max(r.best, r.streak);
  const pts = hit ? Math.round(100 * (1 + Math.min(r.streak, 20) / 20) * (h / cnt)) : 0;
  r.pts += pts;
  r.marks[i] = { hit, h, n: cnt, v, on, pts };
  if (typeof fxNote === "function" && !r.replaying) fxNote(g, hit, pts, r.streak, h, cnt);
}
function scoreFrame() {
  if (!tune || !S.score) return;
  singers.forEach(g => { const r = g.run; if (r.lastT == null) return; while (r.ni < tune.notes.length && tune.notes[r.ni].b + 0.25 < r.lastT) scoreNote(g, r.ni++); judgeLines(g); });
}
// ---------------------------------------------------------------- line stars: each sung line earns 0–3 stars as it ends
const lyrOff = () => LEAD + (((lyr && lyr.offset) || 0) + nudge) / 1000;          // lyric time = song time + this
function lineSpan(k) {                       // a lyric line, in the song's own time
  const a = L[k].t - lyrOff(), nx = L[k + 1] ? L[k + 1].t - lyrOff() : a + 8;
  return [a, Math.min(nx, a + 12)];
}
function lineAtSong(t) { let i = -1; for (let k = 0; k < L.length; k++) { if (L[k].t - lyrOff() <= t) i = k; else break; } return i; }
const starsFor = f => f >= 0.85 ? 3 : f >= 0.6 ? 2 : f >= 0.3 ? 1 : 0;
function judgeLines(g) {
  const r = g.run; if (!L.length || !tune) return;
  if (r.lk < 0 && r.stars.size === 0) r.lk = lineAtSong(r.st.length ? r.st[0] : r.lastT) - 1;   // started mid-song: earlier lines don't count
  while (r.lk + 1 < L.length) {
    const k = r.lk + 1, [a, b] = lineSpan(k);
    if (b + 0.3 > r.lastT) break;
    r.lk = k;
    if (!L[k].text) continue;
    let n = 0, hit = 0;
    tune.notes.forEach((nt, i) => { if (nt.a >= a - 0.05 && nt.a < b) { const mk = r.marks[i]; if (mk) { n++; if (mk.hit) hit++; } } });
    if (n < 2) continue;                     // a line with hardly any notes to sing isn't judged
    const st = starsFor(hit / n);
    r.stars.set(k, st);
    if (typeof fxStars === "function" && !r.replaying) fxStars(g, st, k);
  }
}
const starTotal = r => { let t = 0; r.stars.forEach(v => t += v); return t; };
function stats(marks) {
  let scored = 0, hits = 0, h = 0, v = 0, ons = [], last = null;
  marks.forEach(mk => { if (!mk) return; scored++; if (mk.hit) hits++; h += mk.h; v += mk.v; if (mk.on != null) ons.push(mk.on); last = mk; });
  const tm = ons.length ? ons.reduce((a, b) => a + b, 0) / ons.length : null;
  return { scored, hits, accuracy: scored ? hits / scored : null, pitch: v ? h / v : null, timing: tm, last };
}
const scoredAny = () => singers.some(g => stats(g.run.marks).scored >= 5);

// ---------------------------------------------------------------- drawing
function fit(cv) {
  const d = devicePixelRatio || 1, w = Math.max(1, Math.round(cv.clientWidth * d)), h = Math.max(1, Math.round(cv.clientHeight * d));
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  const c = cv.getContext("2d"); c.setTransform(d, 0, 0, d, 0, 0); c.clearRect(0, 0, cv.clientWidth, cv.clientHeight);
  return c;
}
function hwShow() {
  const on = !!(lyr && lyr.synced && S.score && (singers.some(g => !g.nomic) || practice));     // the notes strip is for mics: none, no strip
  if ($("#hwBox").hidden === on) { $("#hwBox").hidden = !on; requestAnimationFrame(() => place(curS, true)); }
}
function rr(c, x, y, w, h, r) { r = Math.min(r, h / 2, w / 2); c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
function drawHW() {
  if ($("#hwBox").hidden) return;
  const cv = $("#hw"), c = fit(cv), w = cv.clientWidth, h = cv.clientHeight, note = $("#hwNote");
  if (!tune) {
    note.textContent = tuneState === "working" ? `Working out the notes to sing from the song… ${Math.round(tuneProg * 100)}%`
      : tuneState === "failed" ? `Couldn't work out the notes to sing: ${tuneErr}` : !S.score ? "Scoring is off" : "Looking for the notes to sing…";
    return;
  }
  note.textContent = practice ? "" : "Notes to sing · octave doesn't matter";
  const t = now(), W = practice ? 10 : 8, nowX = w * (practice ? 0.4 : 0.35), pxs = w / W, ts = t - nowX / pxs, te = ts + W;
  const pad = practice ? 10 : 8, lo = tune.lo, hi = Math.max(tune.hi, lo + 8), y = m => h - pad - (m - lo) / (hi - lo) * (h - 2 * pad), lane = (h - 2 * pad) / (hi - lo);
  for (let m = Math.ceil(lo); m <= hi; m++) {
    c.fillStyle = (((m % 12) + 12) % 12 === 0) ? "rgba(255,255,255,.09)" : "rgba(255,255,255,.035)"; c.fillRect(0, y(m), w, 1);
    if (practice && lane >= 11 && [0, 2, 4, 5, 7, 9, 11].includes(((m % 12) + 12) % 12)) { c.fillStyle = "rgba(255,255,255,.45)"; c.font = "10px system-ui, sans-serif"; c.fillText(Pitch.noteName(m), 6, y(m) + 3.5); }
  }
  const bh = Math.max(6, Math.min(18, lane * 0.8)), ns = tune.notes, ci = noteAt(t);
  for (let i = Math.max(0, noteAt(ts)); i < ns.length && ns[i].a < te; i++) {
    const n = ns[i]; if (n.b < ts) continue;
    const xa = nowX + (n.a - t) * pxs, xb = nowX + (n.b - t) * pxs, live = n.a <= t + 0.05 && n.b >= t - 0.05;
    rr(c, xa, y(n.m) - bh / 2, Math.max(4, xb - xa), bh, bh / 2);
    if (n.b < t) { c.fillStyle = "rgba(255,255,255,.14)"; c.fill(); }
    else { c.fillStyle = live ? "rgba(255,209,102,.5)" : "rgba(255,209,102,.24)"; c.fill(); c.strokeStyle = "#ffd166"; c.lineWidth = live ? 2 : 1; c.stroke(); }
  }
  // the ghost: its whole line, ahead of you too
  if (practice && ghost && ghost.trace) {
    c.save(); c.setLineDash([2, 6]); c.lineCap = "round"; c.strokeStyle = "rgba(255,255,255,.6)"; c.lineWidth = 3; c.beginPath();
    let pen = false; const g0 = ghost.t0 || 0;
    for (let tt = Math.max(g0, ts); tt <= te; tt += STEP) {
      const v = ghost.trace[Math.round((tt - g0) / STEP)];
      if (v == null) { pen = false; continue; }
      const x = nowX + (tt - t) * pxs, yy = y(Pitch.fold(v, refAt(tt)));
      pen ? c.lineTo(x, yy) : c.moveTo(x, yy); pen = true;
    }
    c.stroke(); c.restore();
    const gv = ghost.trace[Math.round((t - g0) / STEP)];
    if (gv != null) { c.beginPath(); c.arc(nowX, y(Pitch.fold(gv, refAt(t))), 6, 0, 7); c.strokeStyle = "rgba(255,255,255,.75)"; c.lineWidth = 2; c.stroke(); }
  }
  // each singer's line so far
  singers.forEach(g => {
    const r = g.run; if (!r.st.length) return;
    c.strokeStyle = g.color; c.lineWidth = practice ? 3.5 : 3; c.lineCap = "round"; c.lineJoin = "round"; c.beginPath();
    let pen = false, prevT = -1;
    for (let k = r.st.length - 1; k >= 0 && r.st[k] >= ts; k--) {
      const tt = r.st[k], m = r.sm[k];
      if (m == null || prevT - tt > 0.15) { pen = false; }
      if (m == null) { prevT = tt; continue; }
      const x = nowX + (tt - t) * pxs, yy = y(Pitch.fold(m, refAt(tt)));
      pen ? c.lineTo(x, yy) : c.moveTo(x, yy); pen = true; prevT = tt;
    }
    c.stroke();
    if (g.lastM != null && performance.now() - g.lastAt < 200) { c.beginPath(); c.arc(nowX, y(Pitch.fold(g.lastM, refAt(t))), practice ? 7 : 5, 0, 7); c.fillStyle = g.color; c.fill(); }
  });
  c.fillStyle = "#ffd166"; c.fillRect(nowX - 1, 0, 2, h);
  // where to aim next
  if (practice) {
    let nx = ci; while (nx < ns.length && nx >= 0 && ns[nx].a <= t) nx++; if (nx < 0) nx = 0;
    const cur = ci >= 0 ? ns[ci] : null, nn = ns[nx];
    if (nn && nn.a - t < 3) {
      const d = cur ? Math.round(nn.m - cur.m) : 0, tx = !cur ? `next: ${Pitch.noteName(nn.m)}` : d === 0 ? "next: same note" : `next: ${d > 0 ? "up" : "down"} ${Math.abs(d)}`;
      c.font = "600 12px system-ui, sans-serif"; c.fillStyle = "#ffd166"; c.fillText(tx, Math.min(w - 90, nowX + 12), Math.max(14, y(nn.m) - bh));
    }
  }
}
let cardsAt = 0;
function drawCards() {
  const tnow = performance.now(); if (tnow - cardsAt < 33) return; cardsAt = tnow;
  if (practice) return drawPracticeCards();
  singers.forEach(g => {
    const ref = cardRefs.get(g); if (!ref) return;
    const c = fit(ref.cv), w = ref.cv.clientWidth, h = ref.cv.clientHeight;
    if (g.spec) {                                   // a spectrum: low notes left, high right
      const bars = 24; let k = 1;
      for (let b = 0; b < bars; b++) {
        const k2 = Math.max(k + 1, Math.round(Math.pow(110, (b + 1) / bars)));
        let mx = 0; for (let j = k; j < k2 && j < g.spec.length; j++) mx = Math.max(mx, g.spec[j]); k = k2;
        const bw = w / bars, bh2 = Math.max(1, mx / 255 * h);
        c.fillStyle = g.color; c.globalAlpha = .85; c.fillRect(b * bw + 1, h - bh2, bw - 2, bh2);
      }
      c.globalAlpha = 1;
    }
    if (g.wave) {                                   // and the sound itself, faintly over it
      c.strokeStyle = "rgba(255,255,255,.5)"; c.lineWidth = 1; c.beginPath();
      const n = g.wave.length, st = Math.max(1, Math.floor(n / w));
      for (let x = 0; x < w; x++) { const v = g.wave[Math.min(n - 1, x * st)] || 0, yy = h / 2 - v * h * 1.6; x ? c.lineTo(x, yy) : c.moveTo(x, yy); }
      c.stroke();
    }
    const s = stats(g.run.marks);
    ref.pts.textContent = typeof fxCount === "function" ? fxCount(g, g.run.pts) : g.run.pts.toLocaleString();
    ref.st[0].textContent = pct(s.pitch); ref.st[1].textContent = ms(s.timing);
    ref.sk.className = "sk" + (s.last && !s.last.hit ? " miss" : g.run.streak >= 5 ? " hot" : "");
    ref.sk.textContent = !s.last ? "" : s.last.hit ? `Streak ×${g.run.streak}` : "Missed";
    if (ref.stars) ref.stars.textContent = starTotal(g.run);
  });
}

// ---------------------------------------------------------------- results
function placeName(i) { return ["1st", "2nd", "3rd"][i] || (i + 1) + "th"; }
function finish(auto) {
  const s = song; if (!s || !tune) return false;
  const rows = singers.map(g => ({ g, st: stats(g.run.marks) })).filter(x => x.st.scored >= 5);
  if (!rows.length) { if (!auto) ark.toast("Nothing scored yet: sing along for a few lines first."); return false; }
  const res = { song: { path: s.path, title: s.title, artist: s.artist }, notes: tune.notes, lo: tune.lo, hi: tune.hi, practice, ghost, rows: [] };
  rows.forEach(({ g, st }) => {
    const r = g.run, keys = [...r.grid.keys()], g0 = Math.min(...keys), g1 = Math.max(...keys), trace = [];
    for (let k = g0; k <= g1; k++) trace.push(r.grid.has(k) ? r.grid.get(k) : null);
    const marks = []; r.marks.forEach((mk, i) => { if (mk) marks.push([i, mk.hit ? 1 : 0, mk.h, mk.n, mk.on == null ? null : Math.round(mk.on * 1000) / 1000]); });
    const prev = runsList.filter(x => x.singer === g.name && x.accuracy != null);
    const stars = starTotal(r), lines = r.stars.size;
    const row = { name: g.name, color: g.color, avatar: g.avatar, stars, lines, st, pts: r.pts, best: r.best, t0: g0 * STEP, trace, marks, id: null,
                  bestYet: !prev.length || st.accuracy > Math.max(...prev.map(x => x.accuracy)) };
    res.rows.push(row);
    ark.post("run", { path: s.path, title: s.title, artist: s.artist, singer: g.name, color: g.color, mic: g.deviceName, accuracy: st.accuracy, pitch: st.pitch,
                      timing: st.timing, hit: st.hits, notes: st.scored, streak: r.best, score: r.pts, stars, lines, avatar: g.avatar, delay: g.delay, step: STEP, t0: row.t0, trace, marks,
                      practice, ghost: ghost ? ghost.id : "" })
      .then(sm => { row.id = sm.id; runsList.unshift(sm); const b = document.querySelector(`#res [data-prac="${res.rows.indexOf(row)}"]`); if (b) b.disabled = false; if (practice) renderSingers(); })
      .catch(e => ark.toast("Couldn't keep this run: " + e.message));
  });
  res.rows.sort((a, b) => (b.st.accuracy || 0) - (a.st.accuracy || 0));
  singers.forEach(newRun);
  lastRes = res; showResults(res);
  if (typeof boardAfterSong === "function") boardAfterSong(res);
  return true;
}
function showResults(res) {
  closePop();
  const box = $("#res"), n = res.notes.length;
  box.innerHTML = `<div class="top"><div class="tt"><h1>How you did: ${esc(res.song.title || "this song")}</h1>
      <span class="sub">${esc([res.song.artist, `${res.rows.length} singer${res.rows.length === 1 ? "" : "s"}`, `${n} notes to sing`].filter(Boolean).join(" · "))}${res.practice ? " · practice" : ""}</span></div>
      <button data-act="again">Sing it again</button><button data-act="next">Next song</button><button data-act="close">Close</button></div>` +
    res.rows.map((r, i) => `<div class="rc" style="--c:${r.color}">
      <div class="hd"><span class="avs" data-av="${i}"></span><i class="dot"></i><b>${esc(r.name)}</b><span class="pl">${res.rows.length > 1 ? placeName(i) : ""}${r.bestYet ? (res.rows.length > 1 ? " · " : "") + "best yet on this song" : ""}</span>
        <canvas class="mini" data-mini="${i}" role="img" aria-label="${esc(r.name)}'s pitch, small"></canvas><span class="acc">${pct(r.st.accuracy)}</span></div>
      <canvas class="full" data-full="${i}" role="img" aria-label="${esc(r.name)}'s pitch over the song against the notes to sing"${i ? " hidden" : ""}></canvas>
      <div class="st"><span>Pitch <b>${pct(r.st.pitch)}</b> in tune</span><span>Timing <b>${r.st.timing == null ? "–" : Math.abs(Math.round(r.st.timing * 1000)) + " ms " + (r.st.timing >= 0 ? "late" : "early")}</b>${r.st.timing == null ? "" : " on average"}</span>
        <span>Notes hit <b>${r.st.hits} / ${r.st.scored}</b></span><span>Longest streak <b>×${r.best}</b></span>${r.lines ? `<span>Line stars <b>★ ${r.stars} / ${r.lines * 3}</b></span>` : ""}<span>Score <b>${r.pts.toLocaleString()}</b></span></div>
      ${res.ghost && res.ghost.accuracy != null && r.st.accuracy != null ? (d => `<div class="st"><span>Against the ghost (${esc(res.ghost.singer || "a run")}, ${esc(String(res.ghost.when || "").slice(0, 10))}): <b>${pct(res.ghost.accuracy)}</b> then, <b>${pct(r.st.accuracy)}</b> now, <b style="color:${d >= 0 ? "var(--good)" : "var(--bad)"}">${d >= 0 ? d + " better" : -d + " behind"}</b></span></div>`)(Math.round((r.st.accuracy - res.ghost.accuracy) * 100)) : ""}
      <div class="acts">${i ? `<button data-graph="${i}">Full graph</button>` : ""}<button data-prac="${i}"${r.id ? "" : " disabled"}>Practise against this run</button></div></div>`).join("") +
    `<div class="legend"><span><i style="background:rgba(255,255,255,.3)"></i>notes to sing</span><span><i style="background:var(--good);height:4px"></i>hit</span><span><i style="background:var(--bad)"></i>missed</span>${res.ghost ? '<span><i style="background:none;border-top:2px dashed rgba(255,255,255,.7);height:0"></i>ghost</span>' : ""}
      <span style="flex:1"></span><span>Every run is kept in Karaoke's own folder (Runs), to practise against later.</span></div>`;
  box.querySelectorAll("[data-av]").forEach(sp => { const r = res.rows[+sp.dataset.av]; if (r && r.avatar) sp.replaceWith(Avatars.el("av/", r.avatar, 44, r.name)); else sp.remove(); });
  box.hidden = false;
  requestAnimationFrame(() => res.rows.forEach((r, i) => { drawFull(box.querySelector(`[data-full="${i}"]`), res, r); drawMini(box.querySelector(`[data-mini="${i}"]`), res, r); }));
  if (typeof fxResults === "function") fxResults(res);
}
function spanOf(res) { const a = res.notes[0] ? res.notes[0].a - 1 : 0, b = res.notes.length ? res.notes[res.notes.length - 1].b + 1 : 1; return [a, b]; }
function drawFull(cv, res, r) {
  if (!cv || cv.hidden) return;
  const c = fit(cv), w = cv.clientWidth, h = cv.clientHeight, [a, b] = spanOf(res), x = t => (t - a) / (b - a) * w;
  const top = 4, bot = h - 16, lo = res.lo, hi = Math.max(res.hi, lo + 8), y = m => bot - (m - lo) / (hi - lo) * (bot - top);
  const nh = Math.max(3, Math.min(8, (bot - top) / (hi - lo) * .8));
  c.fillStyle = "rgba(255,255,255,.2)";
  res.notes.forEach(n => { rr(c, x(n.a), y(n.m) - nh / 2, Math.max(2, x(n.b) - x(n.a)), nh, nh / 2); c.fill(); });
  const line = (tr, t0, col, dash, lw) => {
    c.save(); if (dash) c.setLineDash(dash); c.strokeStyle = col; c.lineWidth = lw; c.lineJoin = "round"; c.beginPath(); let pen = false;
    tr.forEach((v, k) => { if (v == null) { pen = false; return; } const tt = t0 + k * STEP, xx = x(tt), yy = y(Pitch.fold(v, refOf(res, tt))); pen ? c.lineTo(xx, yy) : c.moveTo(xx, yy); pen = true; });
    c.stroke(); c.restore();
  };
  if (res.ghost && res.ghost.trace) line(res.ghost.trace, res.ghost.t0 || 0, "rgba(255,255,255,.55)", [2, 5], 1.5);
  line(r.trace, r.t0, r.color, null, 1.8);
  r.marks.forEach(([i, hit]) => { const n = res.notes[i]; if (!n) return; c.fillStyle = hit ? "rgba(79,209,139,.85)" : "#ff8a8a"; c.fillRect(x(n.a), h - (hit ? 6 : 9), Math.max(2, x(n.b) - x(n.a)), hit ? 4 : 6); });
}
function refOf(res, t) { const n = res.notes; let lo = 0, hi = n.length - 1, k = 0; while (lo <= hi) { const m = (lo + hi) >> 1; if (n[m].a <= t) { k = m; lo = m + 1; } else hi = m - 1; } return n[k] ? n[k].m : 60; }
function drawMini(cv, res, r) {
  if (!cv) return;
  const c = fit(cv), w = cv.clientWidth, h = cv.clientHeight, [a, b] = spanOf(res), x = t => (t - a) / (b - a) * w;
  const lo = res.lo, hi = Math.max(res.hi, lo + 8), y = m => h - 2 - (m - lo) / (hi - lo) * (h - 4);
  c.strokeStyle = "rgba(255,255,255,.22)"; c.lineWidth = 4; c.lineCap = "round"; c.beginPath();
  res.notes.forEach(n => { c.moveTo(x(n.a), y(n.m)); c.lineTo(x(n.b), y(n.m)); }); c.stroke();
  c.strokeStyle = r.color; c.lineWidth = 1.4; c.beginPath(); let pen = false;
  r.trace.forEach((v, k) => { if (v == null || k % 2) { if (v == null) pen = false; return; } const tt = r.t0 + k * STEP; pen ? c.lineTo(x(tt), y(Pitch.fold(v, refOf(res, tt)))) : c.moveTo(x(tt), y(Pitch.fold(v, refOf(res, tt)))); pen = true; });
  c.stroke();
}
$("#res").addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b || !lastRes) return;
  if (b.dataset.graph) { const cv = $("#res").querySelector(`[data-full="${b.dataset.graph}"]`); cv.hidden = !cv.hidden; b.textContent = cv.hidden ? "Full graph" : "Hide graph"; drawFull(cv, lastRes, lastRes.rows[+b.dataset.graph]); return; }
  const same = song && song.path === lastRes.song.path;
  const back = () => { holdNext = false; return ark.player.playSongs([lastRes.song.path], 0).catch(er => ark.toast(er.message)); };     // the next song had started
  if (b.dataset.prac) {
    const r = lastRes.rows[+b.dataset.prac]; closeResults();
    if (same) { await startPractice(r.id); seekTo(0); ark.player.play().catch(() => {}); } else { pendingPrac = { path: lastRes.song.path, id: r.id }; back(); }
    return;
  }
  const act = b.dataset.act;
  if (act === "close") closeResults();
  else if (act === "again") { closeResults(); if (same) { seekTo(0); ark.player.play().catch(() => {}); } else back(); }
  else if (act === "next") { closeResults(); holdNext = false; ark.player.play().catch(() => {}); }
});
function closeResults() { $("#res").hidden = true; }

// ---------------------------------------------------------------- practice with a ghost
async function loadRuns(s) { try { const r = await ark.get("runs", { path: s.path }); if (song === s) { runsList = r.runs || []; if (practice) { renderSingers(); pickDefaultGhost(); } } } catch (e) {} }
function bestOf(list) { return list.filter(x => x.accuracy != null).sort((a, b) => b.accuracy - a.accuracy)[0]; }
async function useGhost(id) {
  if (!id) { ghost = null; ghostLabel(); return; }
  try {
    const r = await ark.get("run", { path: song.path, id });
    ghost = { id: r.id, singer: r.singer, when: r.when, accuracy: r.accuracy, pitch: r.pitch, timing: r.timing, trace: r.trace, t0: r.t0 || 0, marks: r.marks || [] };
  } catch (e) { ark.toast(e.message); ghost = null; }
  ghostLabel();
}
function ghostLabel() {
  const best = bestOf(runsList), latest = runsList[0];
  const tag = !ghost ? "none" : best && ghost.id === best.id ? "best" : latest && ghost.id === latest.id ? "latest" : "earlier run";
  $("#bGhost").textContent = "Ghost: " + (ghost ? tag : "none") + " ▾";
  $("#bGhost").classList.toggle("on", !!ghost);
}
function pickDefaultGhost() {
  if (ghost) return ghostLabel();
  const name = singers[0] && singers[0].name, mine = runsList.filter(x => x.singer === name), pick = bestOf(mine) || bestOf(runsList);
  if (pick) useGhost(pick.id); else ghostLabel();
}
async function startPractice(ghostId) {
  practice = true; document.body.classList.add("practice");
  $("#pTag").hidden = false; $("#bGhost").hidden = false; $("#bLoop").hidden = false;
  if (ghostId) { ghost = null; await useGhost(ghostId); } else pickDefaultGhost();
  renderSingers(); hwShow(); if (song && lyr && tuneState === "none") loadTune(song);
  requestAnimationFrame(() => place(curS, true));
}
function stopPractice() {
  practice = false; ghost = null; loopS = -1; document.body.classList.remove("practice");
  $("#pTag").hidden = true; $("#bGhost").hidden = true; $("#bLoop").hidden = true; $("#bLoop").classList.remove("on");
  renderSingers(); hwShow(); requestAnimationFrame(() => place(curS, true));
}
function ghostAt(t) {        // how the ghost was doing at this point in the song
  if (!ghost || !tune) return null;
  let sc = 0, hit = 0; const upto = noteAt(t - 0.25);
  ghost.marks.forEach(m => { if (m[0] <= upto) { sc++; hit += m[1]; } });
  return sc ? hit / sc : null;
}
function drawPracticeCards() {
  const g = singers[0], you = g ? stats(g.run.marks) : null, ga = ghostAt(now());
  const yv = $("#pcYou"); if (!yv) return;
  const diff = you && you.accuracy != null && ga != null ? Math.round((you.accuracy - ga) * 100) : null;
  yv.innerHTML = `${pct(you && you.accuracy)}${diff == null ? "" : `<small style="color:${diff >= 0 ? "var(--good)" : "var(--bad)"}">${diff >= 0 ? "+" + diff + " ahead of" : -diff + " behind"} the ghost</small>`}`;
  $("#pcYouSt").textContent = you ? `Pitch ${pct(you.pitch)} · Timing ${ms(you.timing)} · Streak ×${g.run.streak}` : "";
  $("#pcGhK").textContent = ghost ? `Ghost: ${ghost.singer || "a run"}, ${String(ghost.when || "").slice(0, 10)}` : "No ghost: sing once with scoring on";
  $("#pcGh").innerHTML = ghost ? `${pct(ghost.accuracy)}<small style="color:var(--dim)">here: ${pct(ga)}</small>` : "–";
  $("#pcGhSt").textContent = ghost ? `Pitch ${pct(ghost.pitch)} · Timing ${ms(ghost.timing)}` : "";
}
function drawRuns() {
  const cv = $("#pcRuns"); if (!cv) return;
  const name = singers[0] && singers[0].name, mine = runsList.filter(x => x.singer === name), list = (mine.length ? mine : runsList).slice(0, 12).reverse();
  const c = fit(cv), w = cv.clientWidth, h = cv.clientHeight, best = bestOf(list), latest = list[list.length - 1];
  const bw = list.length ? Math.min(28, w / list.length - 6) : 0;
  list.forEach((r, i) => { const v = r.accuracy || 0, bh = Math.max(2, v * h); c.fillStyle = best && r.id === best.id ? "#ffd166" : r === latest ? (singers[0] ? singers[0].color : "#5aa9ff") : "rgba(90,169,255,.4)"; rr(c, i * (bw + 6), h - bh, bw, bh, 3); c.fill(); });
  $("#pcRunsSt").innerHTML = list.length ? `<b style="color:#ffd166">Best</b> ${pct(best && best.accuracy)} · <b>Latest</b> ${pct(latest && latest.accuracy)} · ${list.length} run${list.length === 1 ? "" : "s"}` : "No runs yet";
}

// ---------------------------------------------------------------- pop-overs (tap to open, tap outside to close)
let popFor = null;
// sheet = {title, done, onDone}: a form with a title, a body that scrolls on its own and a big button that's always in
// view. On a phone it rises from the bottom over a dimmed stage; elsewhere it's a pop-over by what was tapped.
const COARSE = matchMedia("(pointer: coarse)").matches || matchMedia("(hover: none)").matches || navigator.maxTouchPoints > 0;     // a touch screen: no hover, so the bar never fades
const phoneSheet = () => innerWidth <= 600;
function openPop(anchor, html, wire, sheet) {
  const p = $("#pop");
  if (popFor === anchor && !p.hidden) return closePop();
  const keep = sheet && !p.hidden && p.classList.contains("sheet") && p.dataset.title === sheet.title ? (p.querySelector(".sbody") || {}).scrollTop || 0 : 0;
  p.classList.toggle("sheet", !!sheet); p.dataset.title = sheet ? sheet.title : "";
  p.innerHTML = sheet ? `<header class="shd"><b>${esc(sheet.title)}</b><button type="button" class="sx" data-sx="1" aria-label="Close">✕</button></header>
    <div class="sbody">${html}</div><footer class="sft"><button type="button" class="primary big" data-sdone="1">${esc(sheet.done || "Done")}</button></footer>` : html;
  p.hidden = false; popFor = anchor;
  if (sheet && phoneSheet()) p.style.left = p.style.top = "";
  else {
    const r = anchor.getBoundingClientRect(), pw = p.offsetWidth, ph = p.offsetHeight;
    let x = Math.min(innerWidth - pw - 8, Math.max(8, r.right - pw)), y = r.top - ph - 6;
    if (y < 8) y = Math.min(innerHeight - ph - 8, r.bottom + 6);
    p.style.left = x + "px"; p.style.top = Math.max(8, y) + "px";
  }
  p.setAttribute("aria-label", sheet ? sheet.title : "");
  wire && wire(p);
  if (sheet) {
    const body = p.querySelector(".sbody"); if (keep) body.scrollTop = keep;
    p.querySelector("[data-sx]").onclick = e => { e.stopPropagation(); closePop(); };
    p.querySelector("[data-sdone]").onclick = e => { e.stopPropagation(); (sheet.onDone || closePop)(); };
  }
  wake();
}
function closePop() { const p = $("#pop"); p.hidden = true; p.classList.remove("sheet"); popFor = null; }
document.addEventListener("pointerdown", e => { if (!$("#pop").hidden && !e.target.closest("#pop") && !(popFor && popFor.contains(e.target))) closePop(); }, true);

function moreMenu() {
  const off = Math.round(nudge / 100) / 10, offTx = off === 0 ? "On time" : off > 0 ? `${off.toFixed(1)} s sooner` : `${(-off).toFixed(1)} s later`;
  const tuneTx = !lyr || !lyr.synced ? "Scoring needs timed lyrics; this song's lyrics have no timing."
    : tuneState === "ready" ? `Notes to sing: worked out from the song itself (${tune.notes.length} notes). Octaves don't count, so sing where it's comfortable.`
    : tuneState === "working" ? `Working out the notes to sing… ${Math.round(tuneProg * 100)}%` : tuneState === "failed" ? `Couldn't work out the notes: ${tuneErr}` : "Add a singer to score.";
  openPop($("#bMore"), `${song ? '<button class="it" data-do="end">End song<span class="r">■</span></button>' : ""}${singers.length || song ? '<button class="it" data-do="over">Start over<span class="r">↺</span><small class="sub">Everyone leaves the stage; tonight\'s leaderboard stays</small></button><div class="sep"></div>' : ""}<div class="lab">Lines in focus</div><div class="seg">${[1, 2, 3, 4].map(n => `<button data-focus="${n}" class="${S.focus === n ? "on" : ""}" aria-pressed="${S.focus === n}">${n}</button>`).join("")}</div>
    <div class="lab">Word size</div><div class="row3"><button data-size="-1" aria-label="Smaller words">A−</button><span>${Math.round(S.size * 100)}%</span><button data-size="1" aria-label="Bigger words">A+</button></div>
    <div class="lab">Words timing (only while this is open)</div><div class="row3"><button data-nudge="-1">Later</button><span>${offTx}</span><button data-nudge="1">Sooner</button></div>
    <button class="it" data-do="look">Look: ${esc(Stage.theme(S.theme).name)}<span class="r">›</span><small class="sub">Theme, what's behind the words, stage characters, sounds</small></button>
    <button class="it" data-do="score">Score singers<span class="r">${S.score ? "On" : "Off"}</span></button>
    <button class="it" data-do="practice">${practice ? "Stop practising" : "Practise with a ghost"}<span class="r">${practice ? "" : "›"}</span></button>
    ${scoredAny() ? '<button class="it" data-do="finish">See how we did so far<span class="r">›</span></button>' : lastRes ? '<button class="it" data-do="last">Last results<span class="r">›</span></button>' : ""}
    <button class="it" data-do="board">Tonight's leaderboard<span class="r">›</span></button>
    <button class="it" data-do="songs">Songs with lyrics<span class="r">›</span></button>
    <button class="it" data-do="take">Take tonight's songs with me<span class="r">›</span></button>
    <button class="it" data-do="full">Full screen<span class="r">F</span></button>
    <div class="note">${esc(tuneTx)}</div>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.focus) { S.focus = +b.dataset.focus; saveSettings(); place(curS, false); return moreMenu(reopen()); }
      if (b.dataset.size) { S.size = Math.max(0.6, Math.min(1.8, Math.round((S.size + b.dataset.size * 0.1) * 10) / 10)); applySize(); saveSettings(); return moreMenu(reopen()); }
      if (b.dataset.nudge) { nudge = Math.max(-5000, Math.min(5000, nudge + b.dataset.nudge * 100)); return moreMenu(reopen()); }
      const d = b.dataset.do; closePop();
      if (d === "score") { S.score = !S.score; saveSettings(); hwShow(); if (S.score && song && tuneState === "none") loadTune(song); }
      else if (d === "practice") practice ? stopPractice() : startPractice();
      else if (d === "finish") finish(false);
      else if (d === "last") showResults(lastRes);
      else if (d === "songs") openPick();
      else if (d === "board") openBoard("menu");
      else if (d === "look") setTimeout(() => lookMenu($("#bMore")), 0);
      else if (d === "full") fullToggle();
      else if (d === "end") setTimeout(() => endMenu($("#bMore")), 0);
      else if (d === "over") setTimeout(() => startOverMenu($("#bMore")), 0);
      else if (d === "take") setTimeout(takeMenu, 0);
    });
}
const reopen = () => { popFor = null; };    // redraw the same pop-over in place
// Which hardware gives two singers. iPhones (and iPads) listen to one input at a time, so two singers need one
// device with two channels: a 2-input USB-C interface, or a dual wireless receiver set to split left/right.
const TWO_HINT = `<div class="note">Two singers on a phone: an iPhone listens to one input at a time, so two separate USB mics won't both work. Use a 2-input USB-C audio interface (one mic in each input), or a dual wireless mic receiver set to split left/right. Pick it once, then tap the singer and choose <b>Split</b>: left = singer 1, right = singer 2.</div>`;
let where = null;
setTimeout(() => micWhere(), 0);
async function micWhere() { try { where = await ark.mic.where(); } catch (e) { where = null; } return where; }
function insecureNote(w) {
  return `<div class="lab">Microphones need the secure address</div><div class="note">Phones only allow the microphone on https pages, and this page is plain http, so the mics stay off here.${w.url ? "" : " The owner can turn on an https address in Settings › Local network access › Use Arkstead away from home (it uses your Tailscale)."}</div>`
    + (w.url ? `<button class="it" data-secure="1">Open the secure address<span class="r">›</span></button><div class="note">${esc(w.url)}</div>` : "");
}
const NOMIC_BTN = `<button class="it" data-nomic="1">Add a singer without a mic<span class="r">›</span></button>`;
async function addMenu(anchor) {
  const A = anchor && anchor.nodeType ? anchor : $("#bAdd");
  if (singers.length >= MAX_SINGERS) { openPop(A, `<div class="note">That's ${MAX_SINGERS} singers, as many as fit.</div>`); return; }
  if (popFor === A && !$("#pop").hidden) return closePop();
  const w0 = where || await micWhere();
  if (w0 && !w0.secure) return noMicForm(A, micLine(w0));       // plain http: mics can't work here, so straight to name and character
  openPop(A, `${NOMIC_BTN}<div class="lab">Or pick a microphone</div><div class="note">Looking for microphones…</div>`, p => p.onclick = e => { if (e.target.closest("[data-nomic]")) { reopen(); noMicForm(A); } });
  let list;
  try { list = await ark.mic.list(); }
  catch (e) {
    if (popFor !== A) return;
    const ok = ark.needsApproval(e);         // not approved yet: offer it right here (only the owner can)
    openPop((reopen(), A), `${NOMIC_BTN}<div class="lab">Microphones</div><div class="note">${esc(ok ? "Karaoke needs your OK to listen to microphones." : e.message)}</div>${ok ? `<button class="it" data-ok="1">Approve…<span class="r">›</span></button>` : ""}`,
      p => p.onclick = ev => { if (ev.target.closest("[data-nomic]")) { reopen(); return noMicForm(A); } if (!ev.target.closest("[data-ok]")) return; closePop(); ark.askApproval("mic").then(r => r && r.approved ? addMenu(A) : r && r.message && r.message !== "Not approved." && ark.toast(r.message)).catch(er => ark.toast(er.message)); });
    return;
  }
  if (popFor !== A) return;
  const kind = k => ({ usb: "USB", bluetooth: "Bluetooth", builtin: "Built-in" }[k] || "");
  const html = NOMIC_BTN + (!list.length ? `<div class="note">No microphones found. Plug one in (USB, or pair a Bluetooth one), then tap Singer again.</div>`
    : `<div class="lab">Pick a microphone for the new singer</div>` + list.map((m, i) => {
        const by = singers.filter(g => g.device === m.id).map(g => g.name);
        return `<button class="it" data-i="${i}">${esc(m.name)}<span class="r">${esc(kind(m.kind))}${by.length ? " · " + esc(by.join(", ")) : ""}</span></button>`; }).join("") +
      `<div class="note">Bluetooth mics hear you a little late; Karaoke allows for it, and you can fine-tune it per singer.</div>` + (where && where.ios ? TWO_HINT : ""));
  reopen(); openPop(A, html, p => p.onclick = e => { if (e.target.closest("[data-nomic]")) { reopen(); return noMicForm(A); } const b = e.target.closest("[data-i]"); if (!b) return; closePop(); addSinger(list[+b.dataset.i]); });
}
async function singerMenu(g, anchor) {
  if (!g) return;
  let list = []; try { list = await ark.mic.list(); } catch (e) {}
  const chs = g.mic && g.mic.channels > 1 ? g.mic.channels : 0;
  if (!where) await micWhere();
  // a sheet: name, character, colour, then the mic (a one-line note on plain http), then Take off; Done is always in view
  const insecure = where && !where.secure;
  const draw = () => openPop(anchor, `<div class="lab">Name</div><input id="sgName" value="${esc(g.name)}" maxlength="40" aria-label="Singer's name" enterkeyhint="done">
    <div class="lab">Character</div><div class="avpick" id="avPick"></div>
    <div class="lab">Colour</div><div class="sw">${COLORS.map(c => `<button data-col="${c}" style="--c:${c}" class="${g.color === c ? "on" : ""}" aria-label="Colour ${c}"></button>`).join("")}</div>
    <div class="lab">Microphone</div>${insecure ? (g.nomic ? `<div class="note">No mic: singing along, no score.</div>` : "") + micLine(where)
      : (g.nomic ? `<div class="note">No mic: singing along. Pick one to score.</div>` : "") + (list.map((m, i) => `<button class="it${m.id === g.device ? " sel" : ""}" data-mic="${i}">${esc(m.name)}<span class="r">${m.id === g.device ? "✓" : ""}</span></button>`).join("") || `<div class="note">${esc(g.err || "No microphones found.")}</div>`)}
    ${chs ? `<div class="lab">Input</div><div class="seg"><button data-ch="-1" class="${g.channel < 0 ? "on" : ""}">Both</button>${Array.from({ length: Math.min(chs, 4) }, (_, i) => `<button data-ch="${i}" class="${g.channel === i ? "on" : ""}">${chs === 2 ? (i ? "Right" : "Left") : i + 1}</button>`).join("")}</div>` : ""}
    ${chs === 2 && g.channel < 0 && !singers.some(x => x !== g && x.device === g.device) && singers.length < MAX_SINGERS ? `<button class="it" data-do="split">Split: left = ${esc(g.name)}, right = a new singer<span class="r">›</span></button>` : ""}
    ${!chs && g.state === "on" && where && where.ios && g.kind === "usb" ? `<div class="note">This phone gives Karaoke one channel from ${esc(g.deviceName)}, so it's one singer.</div>` : ""}
    ${g.nomic || insecure ? "" : `<div class="lab">Delay: how late the mic hears you</div><div class="row3"><button data-dl="-20">−20</button><span>${g.delay || 0} ms</span><button data-dl="20">+20</button></div>`}
    <button class="it warn" data-do="off">Take ${esc(g.name)} off the stage</button>`, p => {
      avPicker(p.querySelector("#avPick"), g.avatar, av => { g.avatar = av; renderSingers(); saveSettings(); });
      const nm = p.querySelector("#sgName");
      const keepName = () => { const v = nm.value.trim().slice(0, 40); if (v && v !== g.name) { g.name = v; renderSingers(); saveSettings(); } };
      nm.onchange = keepName; nm.onkeydown = e => { if (e.key === "Enter") { keepName(); nm.blur(); } };
      p.onclick = e => {
        if (micLineClick(e)) return;
        const b = e.target.closest("button"); if (!b) return;
        if (b.dataset.mic != null) { const m = list[+b.dataset.mic]; g.nomic = false; g.device = m.id; g.deviceName = m.name; g.channel = -1; g.delay = null; closePop(); openMic(g); hwShow(); if (lyr && song && tuneState === "none") loadTune(song); return; }
        if (b.dataset.ch != null) { g.channel = +b.dataset.ch; closePop(); openMic(g); return; }
        if (b.dataset.dl) { g.delay = Math.max(0, Math.min(800, (g.delay || 0) + +b.dataset.dl)); saveSettings(); renderSingers(); reopen(); return draw(); }
        if (b.dataset.col) { const other = singers.find(x => x !== g && x.color === b.dataset.col); if (other) other.color = g.color; g.color = b.dataset.col; renderSingers(); saveSettings(); reopen(); return draw(); }
        if (b.dataset.do === "split") { closePop(); splitSinger(g); return; }
        if (b.dataset.do === "off") { closePop(); removeSinger(g); }
      };
    }, { title: g.name, done: "Done", onDone: () => { const nm = $("#sgName"); if (nm) { const v = nm.value.trim().slice(0, 40); if (v && v !== g.name) { g.name = v; renderSingers(); saveSettings(); } } closePop(); } });
  draw();
}
async function ghostMenu() {
  const best = bestOf(runsList), latest = runsList[0];
  openPop($("#bGhost"), `<div class="lab">Sing against</div>
    <button class="it${!ghost ? " sel" : ""}" data-g="">No ghost<span class="r">${!ghost ? "✓" : ""}</span></button>` +
    runsList.slice(0, 30).map(r => `<button class="it${ghost && ghost.id === r.id ? " sel" : ""}" data-g="${esc(r.id)}">${esc(r.singer || "Someone")} · ${esc(String(r.when || "").slice(0, 10))}<span class="r">${pct(r.accuracy)}${best && r.id === best.id ? " · best" : ""}${latest && r.id === latest.id ? " · latest" : ""}</span></button>`).join("") +
    (runsList.length ? "" : `<div class="note">No runs on this song yet. Sing it once with scoring on: every run is kept, then you can sing against it.</div>`),
    p => p.onclick = e => { const b = e.target.closest("[data-g]"); if (!b) return; closePop(); useGhost(b.dataset.g); });
}

// ---------------------------------------------------------------- end the song, start over
// End song: the song stops (Arkstead's player closes) and the stage goes back to "Who's singing?". Scores so far are
// kept and shown, as when a song ends by itself. Start over: everyone leaves the stage (tonight's leaderboard stays), with Undo.
function endMenu(anchor) {
  if (!song) return;
  openPop(anchor, `<div class="lab">End “${esc(song.title || "this song")}”?</div><div class="note">The song stops and the stage goes back to Who's singing. Scores so far are kept.</div>
    <button class="it warn" data-do="end">End song<span class="r">■</span></button>`, p => p.onclick = e => { if (e.target.closest("[data-do=end]")) endSong(); });
}
async function endSong() {
  closePop(); holdNext = false;
  if (practice) stopPractice();
  try { await ark.player.stop(); }                                  // Arkstead tells us the song is gone: setSong(null)
  catch (e) { try { await ark.player.pause(); } catch (er) {} if (song) await setSong(null); }
}
let castUndo = null, castUndoT = 0;
function startOverMenu(anchor) {
  openPop(anchor, `<div class="lab">Start over?</div><div class="note">Everyone leaves the stage${song ? " and the song stops" : ""}. Tonight's leaderboard stays. You can undo this.</div>
    <button class="it warn" data-do="over">Start over<span class="r">↺</span></button>`, p => p.onclick = e => { if (e.target.closest("[data-do=over]")) startOver(); });
}
async function startOver() {
  closePop();
  if (song) await endSong();
  castUndo = singers.map(g => ({ name: g.name, color: g.color, avatar: g.avatar, device: g.device, deviceName: g.deviceName, kind: g.kind, channel: g.channel, delay: g.delay, nomic: !!g.nomic }));
  singers.forEach(g => { if (g.mic) ark.mic.close(g.mic.id).catch(() => {}); });
  singers = []; renderSingers(); hwShow(); saveSettings();
  clearTimeout(castUndoT); castUndoT = setTimeout(() => { castUndo = null; renderSingers(); }, 30000);
}
function undoStartOver() {
  if (!castUndo) return;
  singers = castUndo.slice(0, MAX_SINGERS).map(makeSinger); castUndo = null; clearTimeout(castUndoT);
  singers.forEach(g => { if (!g.nomic) openMic(g); });
  renderSingers(); hwShow(); saveSettings();
}

// ---------------------------------------------------------------- the bar
function playIcon() {
  $("#bPlay").innerHTML = playing ? '<svg viewBox="0 0 24 24"><path d="M8 5v14M16 5v14"/></svg>' : '<svg viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>';
  $("#bPlay").setAttribute("aria-label", playing ? "Pause" : "Play");
}
const toggle = () => (playing ? ark.player.pause() : ark.player.play()).catch(e => ark.toast(e.message));
const seekTo = t => ark.player.seek(Math.max(0, t)).then(() => setTime(Math.max(0, t))).catch(e => ark.toast(e.message));
const seekBy = d => seekTo(now() + d);
const isFull = () => ark.isFullscreen() || (innerHeight >= screen.height - 4 && innerWidth >= screen.width - 4);   // also when Arkstead fills the window (iPhone) or the whole browser is full screen
const fullToggle = () => (isFull() ? ark.exitFullscreen() : ark.fullscreen()).catch(e => ark.toast(e.message));
function fullIcon() {
  const on = isFull(), b = $("#bFull");
  b.innerHTML = on ? '<svg viewBox="0 0 24 24"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg>' : '<svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>';
  b.setAttribute("aria-label", on ? "Leave full screen" : "Full screen"); b.title = on ? "Leave full screen (F)" : "Full screen (F)";
  document.body.classList.toggle("full", on);
}
ark.onFullscreen(() => { fullIcon(); setTimeout(() => place(curS, true), 60); });

$("#bPlay").onclick = toggle;
$("#bEnd").onclick = () => endMenu($("#bEnd"));
$("#bBack").onclick = () => seekBy(-10);
$("#bMore").onclick = () => moreMenu();
$("#bAdd").onclick = () => addMenu();
$("#bGhost").onclick = () => ghostMenu();
$("#bLoop").onclick = () => { loopS = loopS >= 0 ? -1 : Math.max(0, curS); $("#bLoop").classList.toggle("on", loopS >= 0); };
$("#pTag").onclick = stopPractice;
$("#bFull").onclick = fullToggle;
$("#bClose").onclick = () => ark.close();
$("#bSongs").onclick = $("#msgPick").onclick = () => openPick();
$("#msgFind").onclick = () => ark.openLyrics().catch(e => ark.toast(e.message));
$("#plain").addEventListener("wheel", () => { plainUser = performance.now(); }, { passive: true });
$("#plain").addEventListener("touchmove", () => { plainUser = performance.now(); }, { passive: true });
// Turning the phone, or the foldable switching screens, changes the frame's size: lay the lines out again at once.
// Nothing restarts: the song plays in Arkstead's own player, and the mics keep listening.
let reflowT = 0;
function reflow() { cancelAnimationFrame(reflowT); reflowT = requestAnimationFrame(() => { place(curS, true); fullIcon(); }); }
addEventListener("resize", reflow);
addEventListener("orientationchange", reflow);
if (window.visualViewport) visualViewport.addEventListener("resize", reflow);
try { matchMedia("(orientation: portrait)").addEventListener("change", reflow); } catch (e) {}

let idleT = 0;
function wake() { document.body.classList.remove("idle"); clearTimeout(idleT); if (COARSE || innerWidth <= 600) return; idleT = setTimeout(() => { if (playing && $("#pick").hidden && $("#pop").hidden) document.body.classList.add("idle"); }, 3000); }
["mousemove", "mousedown", "touchstart", "keydown"].forEach(ev => addEventListener(ev, wake, { passive: true }));
addEventListener("keydown", e => {
  if (e.target.closest && e.target.closest("input")) { if (e.key === "Escape") { closePick(); closePop(); } return; }
  if (e.key === " ") { e.preventDefault(); toggle(); }
  else if (e.key === "ArrowLeft") seekBy(-5);
  else if (e.key === "ArrowRight") seekBy(5);
  else if (e.key === "f" || e.key === "F") fullToggle();
  else if (e.key === "+" || e.key === "=") { S.size = Math.min(1.8, Math.round((S.size + .1) * 10) / 10); applySize(); saveSettings(); }
  else if (e.key === "-") { S.size = Math.max(0.6, Math.round((S.size - .1) * 10) / 10); applySize(); saveSettings(); }
  else if (e.key >= "1" && e.key <= "4") { S.focus = +e.key; place(curS, false); saveSettings(); }
  else if (e.key === "Escape") { if (!$("#pop").hidden) closePop(); else if (!$("#pick").hidden) closePick(); else if (!$("#res").hidden) closeResults(); }
});

// ---------------------------------------------------------------- choosing a song: Songs, Albums, Artists
// Search matches titles, artists, albums and the words of the songs (each result says why). Every song has ⋯ for
// Sing it now, Play next and Add to queue: the queue is the one guests add to (party.js), with or without guests.
let pickT = 0, pickSeq = 0, pickTab = "songs", pickArtist = "", pickAlbum = null, pickAlbumRows = [];
const mmss = s => s ? `${Math.floor(s / 60)}:${String(Math.round(s) % 60).padStart(2, "0")}` : "";
function hlLine(text, q) {          // a lyric line with the searched words marked
  const span = document.createElement("span"); span.className = "ly";
  const words = q.toLowerCase().split(/\s+/).filter(Boolean).map(x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  span.append("“");
  if (!words.length) span.append(text);
  else text.split(new RegExp("(" + words.join("|") + ")", "ig")).forEach((part, i) => {
    if (i % 2) { const m = document.createElement("mark"); m.textContent = part; span.append(m); } else if (part) span.append(part); });
  span.append("”");
  return span;
}
function songRow(s, i, q, where) {  // where: "list" (pickRows) or "album" (pickAlbumRows)
  const wrap = document.createElement("div"); wrap.className = "prow";
  const ready = s.synced, none = s.lyrics === "none";
  const b = document.createElement("button"); b.className = "row" + (song && song.path === s.path ? " now" : "") + (ready ? "" : " off"); b.dataset.i = i; b.dataset.w = where;
  if (none) b.disabled = true;
  const t = document.createElement("b"); t.textContent = (where === "album" && s.track ? s.track + ". " : "") + s.title;
  if (!ready) { const em = document.createElement("em"); em.textContent = none ? "no lyrics" : "words only, no timing"; t.append(em); }
  const sub = document.createElement("span");
  sub.textContent = where === "album" ? mmss(s.secs) : [s.artist, s.album, s.year].filter(Boolean).join(" · ");
  b.append(t, sub);
  if (s.why === "lyrics" && s.line) b.append(hlLine(s.line, q));
  else if (q && s.why === "album") { const w = document.createElement("span"); w.className = "why"; w.textContent = "on the album"; b.append(w); }
  wrap.append(b);
  if (ready && !pickHook && !(typeof pickTake !== "undefined" && pickTake)) { const m = document.createElement("button"); m.className = "more"; m.dataset.i = i; m.dataset.w = where; m.setAttribute("aria-label", `More for ${s.title}`); m.textContent = "⋯"; wrap.append(m); }
  return wrap;
}
function pickHead() {
  const inAlbum = !!pickAlbum, inArtist = pickTab === "albums" && !!pickArtist;
  $("#pickBack").hidden = !(inAlbum || inArtist);
  $("#pickTitle").textContent = inAlbum ? "Album" : inArtist ? pickArtist : pickHook ? "Add a song to the queue" : "Songs with lyrics";
  $("#pickTabs").hidden = inAlbum || inArtist;
  $("#pickQ").hidden = inAlbum;
  $("#pickTabs").querySelectorAll("button").forEach(b => { b.classList.toggle("on", b.dataset.t === pickTab); b.setAttribute("aria-selected", b.dataset.t === pickTab); });
  $("#pickQ").placeholder = pickTab === "songs" ? "Song, artist, album or words from it" : pickTab === "albums" ? "Album or artist" : "Artist";
}
async function loadPick() {
  pickHead();
  if (pickAlbum) return loadAlbum();
  const seq = ++pickSeq, q = $("#pickQ").value.trim(), list = $("#pickList");
  if (pickTab !== "songs") {
    let r; try { r = await ark.lyricSongs(q, 500, { group: pickTab, artist: pickArtist }); } catch (e) { $("#pickSum").textContent = e.message; return; }
    if (seq !== pickSeq) return;
    const gs = r[pickTab] || [];
    $("#pickSum").textContent = gs.length ? `${r.total} ${pickTab === "albums" ? (r.total === 1 ? "album" : "albums") : (r.total === 1 ? "artist" : "artists")} with lyrics${r.total > gs.length ? `, first ${gs.length} shown` : ""}` : q ? "Nothing with lyrics matches that." : "No songs have lyrics yet.";
    list.textContent = "";
    gs.forEach((g, i) => {
      const b = document.createElement("button"); b.className = "row grp"; b.dataset.g = i;
      const t = document.createElement("b"); t.textContent = pickTab === "albums" ? (g.album || g.folder.split("/").pop()) : g.artist;
      const sub = document.createElement("span");
      sub.textContent = [pickTab === "albums" ? [g.artist, g.year].filter(Boolean).join(" · ") : `${g.albums} album${g.albums === 1 ? "" : "s"}`,
        g.ready ? `${g.ready} to sing` : "", g.words ? `${g.words} with words only` : ""].filter(Boolean).join(" · ");
      const go = document.createElement("i"); go.textContent = "›";
      b.append(t, sub, go); list.append(b);
    });
    list.onclick = e => {
      const b = e.target.closest(".grp"); if (!b) return; const g = gs[+b.dataset.g];
      if (pickTab === "artists") { pickTab = "albums"; pickArtist = g.artist; $("#pickQ").value = ""; loadPick(); }
      else { pickAlbum = g.folder; loadPick(); }
    };
    return;
  }
  let r; try { r = await ark.lyricSongs(q, 500); } catch (e) { $("#pickSum").textContent = e.message; return; }
  if (seq !== pickSeq) return;
  pickRows = r.songs;
  $("#pickSum").textContent = r.total ? `${r.total} song${r.total === 1 ? "" : "s"}${q ? " found" : r.total === 1 ? " has lyrics" : " have lyrics"}${r.total > r.songs.length ? `, first ${r.songs.length} shown` : ""}`
    : q ? "No song with lyrics matches that (titles, artists, albums and the words of the songs were searched)." : "No songs have lyrics yet. Look them up from the Lyrics button in the player, or for every song at once on Bring in › Identify.";
  list.textContent = ""; list.onclick = pickClick;
  pickRows.forEach((s, i) => list.append(songRow(s, i, q, "list")));
}
async function loadAlbum() {
  const seq = ++pickSeq, list = $("#pickList");
  let a; try { a = await ark.lyricAlbum(pickAlbum); } catch (e) { $("#pickSum").textContent = e.message; return; }
  if (seq !== pickSeq) return;
  pickAlbumRows = a.songs;
  const ready = a.songs.filter(s => s.synced), queued = partyWants();
  $("#pickSum").textContent = "";
  list.textContent = ""; list.onclick = pickClick;
  const hd = document.createElement("div"); hd.className = "alhd";
  hd.innerHTML = `<b>${esc(a.album)}</b><span>${esc([a.artist, a.year].filter(Boolean).join(" · "))}</span>
    <span>${ready.length} of ${a.songs.length} song${a.songs.length === 1 ? "" : "s"} can be sung${ready.length < a.songs.length ? " (the others have no timed lyrics)" : ""}</span>
    <div class="acts">${pickHook ? "" : `${queued ? "" : `<button data-al="sing"${ready.length ? "" : " disabled"}>Sing the album</button>`}<button data-al="next"${ready.length ? "" : " disabled"}>Play the album next</button>`}
    <button data-al="queue"${ready.length ? "" : " disabled"}>Queue the album (${ready.length})</button></div>`;
  hd.querySelector(".acts").onclick = e => {
    const b = e.target.closest("[data-al]"); if (!b) return;
    const paths = ready.map(s => s.path);
    if (b.dataset.al === "sing") { holdNext = false; return ark.player.playSongs(paths, 0).then(closePick).catch(er => ark.toast(er.message)); }
    queueAdd(paths, b.dataset.al === "next", a.album, ready.length === 1 ? ready[0].title : "");
    if (pickHook) closePick();
  };
  list.append(hd);
  a.songs.forEach((s, i) => list.append(songRow(s, i, "", "album")));
}
function queueAdd(paths, next, album, title) {
  return ark.party.act("add", { paths, next: !!next, album: album || "", name: "Host" }).then(r => {
    if (!r) return;
    const n = r.added || 0, one = n === 1 && title;
    ark.toast(`${one ? `“${title}”` : `${n} song${n === 1 ? "" : "s"}`} ${next ? (n === 1 ? "plays next" : "play next") : one ? "is in the queue" : "added to the queue"}${r.skipped ? ` (${r.skipped} without timed lyrics left out)` : ""}. It’s logged and can be undone.`);
    qNow();
  }).catch(e => ark.needsApproval(e) ? approveFor("guests") : ark.toast(e.message));
}
function singNow(s) {
  holdNext = false;
  return ark.player.playSongs([s.path], 0).then(closePick).catch(er => ark.toast(er.message));
}
let pickHook = null;                     // set while the list picks a song for the queue (party.js)
function pickSongAt(el) {             // the song a row of the list stands for (none for an album or artist row)
  if (!el || !el.dataset || el.classList.contains("grp")) return null;
  return (el.dataset.w === "album" ? pickAlbumRows : pickRows)[+el.dataset.i] || null;
}
function pickClick(e) {
  const m = e.target.closest(".more"), b = e.target.closest(".row");
  if (!m && !b) return;
  const el = m || b, rows = el.dataset.w === "album" ? pickAlbumRows : pickRows, s = rows[+el.dataset.i]; if (!s) return;
  if (pickHook) { if (!s.synced) return ark.toast("Only songs with timed lyrics can go in the queue."); const h = pickHook; pickHook = null; closePick(); h(s); return; }
  if (m) {
    openPop(m, `<div class="lab">${esc(s.title)}${s.artist ? " · " + esc(s.artist) : ""}</div><button class="it" data-m="now">Sing it now<span class="r">›</span></button><button class="it" data-m="next">Play next</button><button class="it" data-m="add">Add to queue</button>`,
      p => p.onclick = ev => { const k = ev.target.closest("[data-m]"); if (!k) return; closePop();
        if (k.dataset.m === "now") singNow(s); else queueAdd([s.path], k.dataset.m === "next", "", s.title); });
    return;
  }
  if (el.dataset.w === "album" || partyWants()) return singNow(s);        // with a queue, only that song (the queue goes on after it)
  const i = +el.dataset.i, paths = pickRows.slice(i, i + 200).map(x => x.path);     // then carries on down the list
  holdNext = false;
  ark.player.playSongs(paths, 0).then(closePick).catch(er => ark.toast(er.message));
}
function openPick() { closePop(); pickAlbum = null; $("#pick").hidden = false; wake(); loadPick(); if (matchMedia("(hover: hover)").matches) setTimeout(() => $("#pickQ").focus(), 30); }
function closePick() { $("#pick").hidden = true; pickHook = null; }
$("#pickClose").onclick = closePick;
$("#pickBack").onclick = () => { if (pickAlbum) pickAlbum = null; else pickArtist = ""; loadPick(); };
$("#pickTabs").onclick = e => { const b = e.target.closest("[data-t]"); if (!b) return; pickTab = b.dataset.t; pickArtist = ""; pickAlbum = null; loadPick(); };
$("#pickQ").oninput = () => { clearTimeout(pickT); pickT = setTimeout(loadPick, 220); };

// ---------------------------------------------------------------- following Arkstead's player
ark.player.onTrack(s => { setSong(s); if (!s) { playing = false; playIcon(); } });
ark.player.onTime(x => { setTime(x.t, x.playing); playIcon(); });
ark.player.onState(x => {
  setTime(now(), x.playing); playIcon(); wake();
  if (x.ended) sungKeep(song);
  if (x.ended && scoredAny() && finish(true)) holdNext = true;          // results, and the next song waits
  if (x.ended) partyEnded();                                             // guests' queue: the next queued song
});
(async () => {
  try {
    const th = await ark.theme(), r = document.documentElement.style;
    if (th.accent) r.setProperty("--hi", th.accent);
    if (th.font) r.setProperty("--font", th.font);
  } catch (e) {}
  try {
    const st = await ark.get("settings");
    if (st && typeof st === "object") {
      if (st.focus) S.focus = Math.max(1, Math.min(4, +st.focus || 2));
      if (st.size) S.size = Math.max(0.6, Math.min(1.8, +st.size || 1));
      if (st.score != null) S.score = !!st.score;
      if (st.tolerance) S.tolerance = +st.tolerance || 1;
      if (st.theme) S.theme = String(st.theme);
      if (st.bg) S.bg = String(st.bg);
      if (st.chars && typeof st.chars === "object") S.chars = st.chars;
      S.sound = !!st.sound;
      singers = (Array.isArray(st.singers) ? st.singers : []).slice(0, MAX_SINGERS).map(makeSinger);
    }
  } catch (e) {}
  applySize(); playIcon(); fullIcon(); wake(); renderSingers();
  if (typeof lookTheme === "function") lookTheme();
  singers.forEach(g => { if (!g.nomic) openMic(g); });
  let cur = null; try { cur = await ark.player.current(); } catch (e) {}
  if (cur) { setTime(cur.t, cur.playing); playIcon(); }
  await setSong(cur);
})();

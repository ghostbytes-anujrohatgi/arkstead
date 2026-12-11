// Karaoke: the look of the stage. Loaded after crowd.js and board.js; uses karaoke.js (S, song, singers, now, secs),
// fx.js (fxNote, fxStars, fxResults), crowd.js (showCheer, meterAdd) and av/stage.js (Stage).
//  * the theme (⋯ › Look): colours, backdrop and words. Neon night unless the host picks another.
//  * what's behind the words: Auto (the song's music video if the archive has one, else its album cover, else the
//    theme's scene), Theme scene, Album cover, Visualizer, Music video, Plain.
//  * stage characters that run, peek and hop, and jump in on streaks, Perfect!s, three stars and a wild crowd.
//  * scoring sounds, off unless switched on.
//  * before a song: the "Who's singing?" stage with everyone's character and a big Choose a song button.
"use strict";
const LOOK_DEF_CHARS = { calm: false, neon: true, stage: true, arcade: true };
let lookFor = null, lookUrl = null, lookPcm = null, lookVid = null, lookCv = null, lookSeq = 0, lookUsed = "plain";
const critters = Stage.Critters($("#critters"), "av/", { size: 58, floor: 4 });
const charsOn = () => (S.chars && S.chars[S.theme] != null ? S.chars[S.theme] : LOOK_DEF_CHARS[S.theme]) && !practice;
const LOOK_MAX_VIDEO = 300 << 20;          // a bigger video isn't copied into the page

function lookTheme() {
  const t = Stage.theme(S.theme);
  document.body.dataset.theme = S.theme in Stage.THEMES ? S.theme : "neon";
  document.documentElement.style.setProperty("--hi", t.hi);
  document.documentElement.style.setProperty("--hi2", t.hi2);
  charsOn() ? critters.start() : critters.stop();
  lookSong(song, true);
}

// what's behind the words, for this song
async function lookSong(s, force) {
  if (!force && s && lookFor === s.path) return;
  lookFor = s ? s.path : null;
  const seq = ++lookSeq, box = $("#backdrop");
  if (!force || !s) lookCover(s);
  if (lookUrl) { URL.revokeObjectURL(lookUrl); lookUrl = null; }
  lookVid = null; lookCv = null; lookPcm = null;
  let want = S.bg in Stage.BGS ? S.bg : "auto";
  if (Stage.CALM.matches && (want === "viz" || want === "video")) want = "cover";       // Reduce motion: nothing that moves
  const theme = () => { Stage.scene(box, S.theme); lookUsed = "theme"; };
  if (!s || want === "theme") return theme();
  if (want === "plain") { box.textContent = ""; lookUsed = "plain"; return; }
  if (want === "auto" || want === "video") {
    if (!Stage.CALM.matches) {
      let v = null; try { v = await ark.musicVideo(s.path, LOOK_MAX_VIDEO); } catch (e) {}
      if (seq !== lookSeq) return;
      if (v) {
        theme();                                  // the scene shows while the video loads
        try {
          const url = await ark.streamUrl(v.path); if (seq !== lookSeq) return URL.revokeObjectURL(url);
          lookUrl = url; box.textContent = "";
          const vid = document.createElement("video"); vid.className = "stg-video"; vid.muted = true; vid.loop = true; vid.playsInline = true;
          vid.setAttribute("muted", ""); vid.setAttribute("playsinline", ""); vid.src = url; box.appendChild(vid);
          const veil = document.createElement("div"); veil.className = "stg-veil"; box.appendChild(veil);
          lookVid = { el: vid, same: Math.abs((v.secs || 0) - (secs || 0)) < 8 };     // the same length: keep it in step with the song
          lookUsed = "video"; lookVideoStep(); return;
        } catch (e) { if (seq !== lookSeq) return; }
      }
    }
    if (want === "video") { theme(); return; }
  }
  if (want === "auto" || want === "cover" || want === "video") {
    let c = null; try { c = await ark.cover(s.path); } catch (e) {}
    if (seq !== lookSeq) return;
    if (!c || !c.data) return theme();
    box.textContent = "";
    const bg = document.createElement("div"); bg.className = "stg-cover-bg"; bg.style.backgroundImage = `url("${c.data}")`;
    box.append(bg); lookUsed = "cover"; return;                // the sharp one is #coverMini, shown with every look
  }
  if (want === "viz") {
    box.textContent = "";
    const cv = document.createElement("canvas"); cv.className = "stg-viz"; box.appendChild(cv); lookCv = cv; lookUsed = "viz";
    try {                                          // the song's own sound, read once, only to measure it (it doesn't play here)
      const data = await ark.songData(s.path); if (seq !== lookSeq) return;
      const ctx = new OfflineAudioContext(1, 44100, 44100);
      const buf = await ctx.decodeAudioData(data); if (seq !== lookSeq) return;
      lookPcm = { x: buf.getChannelData(0), rate: buf.sampleRate };
    } catch (e) { lookPcm = null; }
  }
}
// the song's own album cover from the archive (the frame can't fetch: ark.cover hands it over as data). Big above the
// title card before the words start; small in the top-right corner while singing, below the notes strip if it shows,
// so it never sits on the line being sung. With every look, not only "Album cover".
let coverSeq = 0;
async function lookCover(s) {
  const seq = ++coverSeq, mini = $("#coverMini"), big = $("#card .cv");
  mini.hidden = true; big.hidden = true;
  if (!s) return;
  let c = null; try { c = await ark.cover(s.path); } catch (e) {}
  if (seq !== coverSeq || !c || !c.data) return;
  const u = `url("${c.data}")`;
  mini.style.backgroundImage = u; big.style.backgroundImage = u; mini.hidden = false; big.hidden = false; coverPlace();
}
function coverPlace() {
  const mini = $("#coverMini"), hw = $("#hwBox");
  const r = hw && !hw.hidden ? hw.getBoundingClientRect() : null;       // the notes strip: tuck the cover into its far corner
  if (r && r.height) { const z = Math.max(36, Math.min(64, r.height - 14)); mini.style.top = Math.round(r.top + 7) + "px"; mini.style.right = Math.round(innerWidth - r.right + 7) + "px"; mini.style.width = z + "px"; }
  else { mini.style.top = "12px"; mini.style.right = "12px"; mini.style.width = ""; }
}
setInterval(coverPlace, 700); addEventListener("resize", coverPlace);
function lookVideoStep() {
  const v = lookVid; if (!v) return;
  if (playing && v.el.paused) v.el.play().catch(() => {});
  if (!playing && !v.el.paused) v.el.pause();
  if (v.same && v.el.readyState >= 1 && Math.abs(v.el.currentTime - now()) > 0.6) v.el.currentTime = Math.max(0, now());
}
setInterval(lookVideoStep, 700);
let vizBands = new Array(36).fill(0), vizAt = 0;
(function vizFrame() {
  requestAnimationFrame(vizFrame);
  if (!lookCv) return;
  const t = performance.now(); if (t - vizAt < (Stage.CALM.matches ? 500 : 33)) return; vizAt = t;
  let b = null;
  if (lookPcm && playing) { const i = Math.floor(now() * lookPcm.rate); b = Stage.bandsOf(lookPcm.x.subarray(Math.max(0, i - 512), i + 512), vizBands.length); }
  vizBands = vizBands.map((v, k) => b ? Math.max(b[k], v * 0.82) : v * 0.92);
  Stage.drawViz(lookCv, vizBands, S.theme);
})();

// ---------------------------------------------------------------- reactions and sounds
const lookWords = () => Stage.words(S.theme);
const lookSound = kind => { if (S.sound) Stage.sound(kind, S.theme); };
if (typeof fxNote === "function") {
  const was = fxNote;
  fxNote = function (g, hit, pts, streak, h, cnt) {
    const before = typeof fxLastWord !== "undefined" ? fxLastWord.get(g) : 0;
    was(g, hit, pts, streak, h, cnt);
    if (!hit) return;
    if (FX_MILESTONES.includes(streak)) { critters.react(`×${streak}`, null, g.color); lookSound("streak"); }
    else if (typeof fxLastWord !== "undefined" && fxLastWord.get(g) !== before) { lookSound("perfect"); if (Math.random() < 0.5) critters.react(lookWords().perfect, null, g.color); }
  };
}
if (typeof fxStars === "function") {
  const was = fxStars;
  fxStars = function (g, n, k) { was(g, n, k); if (n === 3) { lookSound("stars"); critters.react("★★★", g.avatar, g.color); } };
}
if (typeof showCheer === "function") {
  const was = showCheer;
  showCheer = function (c) { was(c); lookSound("cheer"); if (c.kind === "dance") critters.party(3); else if (Math.random() < 0.4) critters.react(c.kind === "say" ? (c.say || "Woo!") : "Woo!", c.av); };
}
if (typeof meterAdd === "function") {
  const was = meterAdd;
  meterAdd = function (x) { const at = meterFullAt; was(x); if (meterFullAt !== at) { lookSound("wild"); critters.party(5); } };
}
if (typeof fxResults === "function") {
  const was = fxResults;
  fxResults = function (res) { was(res); lookSound("grade"); };
}

// ---------------------------------------------------------------- ⋯ › Look
function lookMenu(anchor) {
  const t = Stage.theme(S.theme);
  openPop(anchor, `<div class="lab">Theme</div><div class="thm">${Stage.ORDER.map(id => `<button data-th="${id}" class="${S.theme === id ? "on" : ""}" aria-pressed="${S.theme === id}" style="--a:${Stage.THEMES[id].hi};--b:${Stage.THEMES[id].hi2}"><i></i>${esc(Stage.THEMES[id].name)}${id === "neon" ? " <small>default</small>" : ""}</button>`).join("")}</div>
    <div class="note">${esc(t.about)}</div>
    <button class="it" data-do="chars">Stage characters in ${esc(t.name)}<span class="r">${charsOn() ? "On" : "Off"}</span></button>
    <div class="lab">Behind the words</div>${Object.entries(Stage.BGS).map(([k, n]) => `<button class="it${S.bg === k ? " sel" : ""}" data-bg="${k}">${esc(n)}<small class="sub">${esc(Stage.BG_ABOUT[k])}</small><span class="r">${S.bg === k ? "✓" : ""}</span></button>`).join("")}
    <div class="note">${S.bg === "auto" ? `Showing now: ${esc({ video: "the music video", cover: "the album cover", theme: "the theme scene", viz: "the visualizer", plain: "plain black" }[lookUsed] || "")}. ` : ""}Only what's already in your archive: nothing is downloaded. The TV shows the same.</div>
    <button class="it" data-do="sound">Scoring sounds<span class="r">${S.sound ? "On" : "Off"}</span></button>
    <div class="note">Short chimes for Perfect!, streaks, three stars and a wild crowd, from this ${where && where.ios ? "phone" : "Mac"}'s own speaker.</div>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.th) { S.theme = b.dataset.th; lookTheme(); }
      else if (b.dataset.bg) { S.bg = b.dataset.bg; lookSong(song, true); }
      else if (b.dataset.do === "chars") { S.chars = Object.assign({}, S.chars, { [S.theme]: !charsOn() }); charsOn() ? critters.start() : critters.stop(); if (charsOn()) critters.react("Hi!"); }
      else if (b.dataset.do === "sound") { S.sound = !S.sound; if (S.sound) Stage.sound("perfect", S.theme); }
      else return;
      saveSettings(); reopen(); lookMenu(anchor);
    });
}

// ---------------------------------------------------------------- before a song: Who's singing?
function whoStage() {
  const box = $("#who");
  const show = !song && !practice;
  box.hidden = !show; document.body.classList.toggle("who-on", show);
  if (!show) return;
  const q = typeof Q !== "undefined" && Q && Q.queue && Q.queue.length;
  box.innerHTML = `<h1>Who's singing?</h1><div class="cast"></div>
    <div class="go"><button id="whoPick" class="primary big">Choose a song</button>${q ? `<button id="whoQueue" class="big">Sing what's up next (${Q.queue.length})</button>` : ""}</div>
    <p class="small">${singers.length ? "Tap someone to change their name, character or mic." : "Add everyone who's singing: a name and a character. A mic is only needed for scores."}</p>
    ${typeof castUndo !== "undefined" && castUndo && !singers.length ? `<button id="whoUndo" class="big">Undo start over (${castUndo.length} singer${castUndo.length === 1 ? "" : "s"})</button>`
      : singers.length ? `<button id="whoOver" class="lnkbtn">Start over: everyone off the stage</button>` : ""}`;
  const cast = box.querySelector(".cast");
  singers.forEach((g, k) => {
    const b = document.createElement("button"); b.className = "who-g"; b.style.setProperty("--c", g.color); b.dataset.k = k;
    b.appendChild(Avatars.el("av/", g.avatar, 76, g.name));
    b.insertAdjacentHTML("beforeend", `<b>${esc(g.name)}</b><small>${g.nomic ? "no mic" : g.state === "on" ? "🎤 mic on" : "🎤 " + esc(g.state === "opening" ? "opening…" : "tap to fix")}</small>`);
    cast.appendChild(b);
  });
  if (singers.length < MAX_SINGERS) cast.insertAdjacentHTML("beforeend", `<button class="who-g add" id="whoAdd"><span class="plus">＋</span><b>Add a singer</b><small>name and character</small></button>`);
  $("#whoPick").onclick = () => openPick();
  const wq = $("#whoQueue"); if (wq) wq.onclick = () => qNext(false);
  const wa = $("#whoAdd"); if (wa) wa.onclick = () => addMenu(wa);
  const wo = $("#whoOver"); if (wo) wo.onclick = () => startOverMenu(wo);
  const wu = $("#whoUndo"); if (wu) wu.onclick = () => undoStartOver();
  cast.querySelectorAll(".who-g[data-k]").forEach(b => { b.onclick = () => singerMenu(singers[+b.dataset.k], b); setTimeout(() => Avatars.act(b.querySelector(".ark-av"), "cheer"), 300 + 250 * +b.dataset.k); });
}

// first look: the saved theme (karaoke.js has read the settings by now or will call lookTheme itself)
lookTheme();

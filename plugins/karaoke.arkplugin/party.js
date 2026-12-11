// Karaoke: Show on TV and the guests' song queue. Loaded after karaoke.js and uses its pop-over helpers
// (openPop, closePop, reopen, esc, $) and its state (song, singers, playing, holdNext).
"use strict";
const TVI = {
  airplay: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 17H3V4h18v13h-2"/><path d="M12 14l5 6H7z" fill="currentColor"/></svg>',
  cast: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 8V5h18v14h-7"/><path d="M3 12a7 7 0 0 1 7 7M3 15.5A3.5 3.5 0 0 1 6.5 19"/><circle cx="3.6" cy="18.4" r="1" fill="currentColor"/></svg>',
  dlna: '<span class="dlna" aria-hidden="true">DLNA</span>',
  browser: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18"/></svg>',
  phone: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/></svg>',
  mirror: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="13" height="10" rx="1.5"/><rect x="9" y="9" width="12" height="10" rx="1.5"/></svg>',
};
const KIND = { airplay: "AirPlay", cast: "Google Cast", dlna: "DLNA" };
let tvDrawn = 0, tvPressOn = -1;
let tvSt = { on: false }, tvList = null, tvNotes = [], tvLooking = false, tvErr = "", tvNeedOk = false;
let tvSetup = "", tvCanSetup = false, tvHelp = null, tvHelpT = 0, tvPhone = null, tvQR = false;
let tvHere = ark.tv.canAirPlay;      // Safari (iPhone, iPad, Mac): its own AirPlay picker can reach Apple TVs
let Q = null, qRev = null, qPoll = false, qErr = "", qNeedOk = false;
// When something needs a permission that isn't approved yet, Arkstead offers to approve it right here (only the owner can).
const PERM_WORDS = { tv: "show songs on a TV", guests: "let guests queue songs from their phones", mic: "listen to microphones", "files:own": "keep its own files" };
const permMsg = (e, what) => ark.needsApproval(e) ? `Karaoke needs your OK to ${PERM_WORDS[what] || "do this"}.` : (e.message || String(e));
async function approveFor(what, after) {
  const r = await ark.askApproval(what).catch(e => ({ approved: false, message: e.message }));
  if (r && r.approved) { if (after) after(); return true; }
  if (r && r.message && r.message !== "Not approved.") ark.toast(r.message);
  return false;
}
ark.onApproved(() => {                    // approved here or in Settings: whatever was waiting for it starts again
  if (tvNeedOk) { tvNeedOk = false; tvErr = ""; tvLook(true); }
  if (qNeedOk) { qNeedOk = false; qErr = ""; qNow(); }
});

// ---------------------------------------------------------------- Show on TV
async function tvLook(fresh) {
  tvLooking = true; tvErr = ""; tvNeedOk = false; tvScanShow();
  try {
    const r = await ark.tv.screens(fresh);
    tvList = r.screens || []; tvNotes = r.notes || []; tvSetup = r.setup || ""; tvCanSetup = !!r.can_setup; tvPhone = r.phone_link || null;
    if (tvSetup && tvCanSetup) helpWatch();
  } catch (e) { tvErr = permMsg(e, "tv"); tvNeedOk = ark.needsApproval(e); }
  tvLooking = false;
  if (tvErr) { if (popFor === $("#bTV") && !tvQR) { reopen(); tvMenu(); } } else tvScanShow();
}
function tvScanShow() {          // the scan's rows only: the AirPlay row above them stays put under the finger
  const box = document.querySelector("#pop #tvScan");
  if (!box || popFor !== $("#bTV") || tvQR) return;
  box.innerHTML = tvScanHtml(); tvDrawn++;
  const sm = document.querySelector('#pop [data-tk="phone"] small'); if (sm && tvHere) sm.textContent = tvAirSub();
}
// The AirPlay & Cast parts: the owner sets them up from here with one button; it runs in the background
async function helpWatch() {
  clearTimeout(tvHelpT);
  try { tvHelp = await ark.helpers.status(); } catch (e) { tvHelp = null; return; }
  if (popFor === $("#bTV") && !tvQR) { reopen(); tvMenu(); }
  if (tvHelp && tvHelp.running) tvHelpT = setTimeout(helpWatch, 2000);
}
ark.helpers.onDone(d => { tvHelp = null; if (d && d.done) { tvSetup = ""; tvLook(true); } else helpWatch(); });
function tvSetupHtml() {
  if (!tvSetup) return "";
  const what = tvSetup === "no-cast" ? "Google Cast needs one more free part on this Mac." : "Apple TVs and Google Cast screens need a few free parts on this Mac.";
  if (!tvCanSetup) return `<div class="note">${what} Ask the owner to set them up (Settings › Plugins on the Mac).</div>`;
  if (tvHelp && tvHelp.running) return `<div class="note">Setting up AirPlay &amp; Cast… ${esc(tvHelp.step || "")}<br>It runs in the background; the list looks again when it's done.</div>`;
  return `<div class="note">${what}${tvHelp && tvHelp.error ? ` Last time: ${esc(tvHelp.error)}` : ""}</div><button class="it" data-tdo="setup">Set up AirPlay &amp; Cast…<span class="r">›</span></button>`;
}
// Apple TVs only take Arkstead's video from Safari's AirPlay picker. In other browsers: open this page on an iPhone.
function tvPhoneMenu(name) {
  tvQR = true;
  const l = tvPhone;
  reopen();
  openPop($("#bTV"), `<div class="lab tvhd"><span>Send to ${esc(name || "your Apple TV")} from your iPhone</span><span></span></div>
    ${l ? `<div class="tvqr">${l.network ? `<div class="qr">${l.qr_svg}</div>` : ""}<div class="note">Scan this with the iPhone or iPad camera (or open it in Safari)${l.network ? "" : " once network access is on"}:<br><b class="url">${esc(l.short)}</b><br>Sign in, open Show on TV there, tap AirPlay to a TV and pick ${esc(name || "your Apple TV")}. That phone becomes the remote.</div></div>
      ${l.network ? "" : `<div class="note hi">Phones reach this Mac over your home network: turn on network access in Arkstead's Settings › Network first.</div>`}`
      : `<div class="note">Getting the link…</div>`}
    <div class="note">Why: Apple TVs only take Karaoke's video from Safari's AirPlay picker, on an iPhone, iPad or Mac. This browser doesn't have it.</div>
    <button class="it" data-tdo="back">‹ Back to the TV list</button>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.tdo === "back") { tvQR = false; reopen(); tvMenu(); }
    });
}
// Safari (iPhone, iPad, Mac) can AirPlay the video itself: one row, "AirPlay to a TV", opens Apple's AirPlay list on the
// first tap. The video is prepared as soon as this list opens (and again when the song changes), so it's usually ready
// before the TV is picked. Apple TVs aren't listed on their own there: they'd be picked twice.
let tvPrep = null, tvPrepT = 0, tvArmed = false, tvLast = null, tvStageKey = "", tvStageAt = 0, tvSlowT = 0;
const tvAppleNames = () => [...new Set((tvList || []).filter(g => g.kind === "airplay" && /apple ?tv/i.test(g.model || "")).map(g => g.name))];
const tvMaking = s => !s ? "" : s.step === "pictures" ? `drawing the lyrics (${s.done} of ${s.total})` : s.step === "video" ? `making the first part of the video (${s.secs} of ${s.need} s)` : "";
function tvAirSub() {
  if (!song) return "Pick a song first, then AirPlay it";
  const n = tvAppleNames(), who = n.length ? n.join(" or ") : "your Apple TV";
  const p = tvPrep, s = p && p.stage;
  const vid = !p ? "" : p.error ? " · the video had a problem: tap to try again" : s && /ready|done/.test(s.step) ? " · video ready" : tvMaking(s) ? ` · ${tvMaking(s)}` : "";
  return `Opens Apple's AirPlay list: pick ${who} there${vid}`;
}
async function tvPrepare(poll) {           // make the video now, before the tap (nothing changes if a TV is on)
  clearTimeout(tvPrepT);
  if (!ark.tv.canAirPlay || tvSt.on || !song) return;
  tvArmed = true;
  try { const r = poll ? await ark.tv.state() : await ark.tv.prepare(); tvPrep = r && r.prepared || (r && r.on ? null : tvPrep); } catch (e) { tvPrep = null; }
  const sm = document.querySelector('#pop [data-tk="phone"] small');
  if (sm) sm.textContent = tvAirSub();
  if (tvPrep && !(tvPrep.stage && /ready|done|error/.test(tvPrep.stage.step)) && popFor === $("#bTV")) tvPrepT = setTimeout(() => tvPrepare(true), 800);
}
ark.player.onTrack(() => { tvPrep = null; if (tvArmed && !tvSt.on) setTimeout(tvPrepare, 300); });
function tvAir() {                         // straight from a tap: Apple's AirPlay list opens now, no waiting before it
  const n = tvAppleNames(), name = n.length === 1 ? n[0] : "";
  const p = ark.tv.airplay(name);
  tvSt = Object.assign({}, tvSt.on ? tvSt : tvPrep || {}, { on: true, target: { kind: "phone", name: name || "AirPlay" }, airplay: ark.tv.airplayState() });
  tvRender();
  p.then(st => { if (st && st.on) { tvSt = st; tvRender(); } })
   .catch(e => { tvSt = { on: false }; tvRender(); if (ark.needsApproval(e)) return approveFor("tv"); ark.toast(permMsg(e, "tv")); });
}
function tvScanHtml() {
  const list = (tvList || []).filter(g => !(tvHere && g.kind === "airplay"));      // in Safari, Apple TVs are in Apple's own list
  const cur = tvSt.on && tvSt.target || {};
  return `${list.map(g => tvRow(cur, g.kind, g.id, g.name, g.kind === "airplay" ? `${/apple ?tv/i.test(g.model || "") ? "Apple TV" : "AirPlay screen"} · open on your iPhone to send here` : `${KIND[g.kind]} · video with lyrics`)).join("")}
    ${tvLooking ? `<div class="note">Looking for ${tvHere ? "Google Cast and DLNA TVs" : "TVs"} on your network…</div>` : ""}
    ${tvList && !list.length && !tvLooking && !tvNotes.length && tvSetup !== "missing" ? `<div class="note">${tvHere ? "No Google Cast or DLNA TVs found. For an Apple TV, use AirPlay to a TV above." : "No TVs found on your network. Check that the TV is on and on the same Wi-Fi."}</div>` : ""}
    ${tvNotes.length && !tvLooking ? `<div class="note">${tvNotes.map(esc).join("<br>")}</div>` : ""}
    ${tvLooking ? "" : tvSetupHtml()}`;
}
const tvRow = (cur, kind, id, name, sub, extra) => `<button class="it tvit${cur.kind === kind && (cur.id || kind) === (id || kind) ? " sel" : ""}" data-tk="${kind}" data-tid="${esc(id || "")}"${extra || ""}>
      <span class="ic">${TVI[kind === "phone" && tvHere ? "airplay" : kind]}</span><span class="tvw"><b>${esc(name)}</b><small>${esc(sub)}</small></span><span class="r">${cur.kind === kind && (cur.id || kind) === (id || kind) ? "✓" : ""}</span></button>`;
function tvMenu() {
  tvQR = false;
  const cur = tvSt.on && tvSt.target || {};
  openPop($("#bTV"), `<div class="lab tvhd"><span>Show on TV</span><span></span></div>
    ${tvErr ? `<div class="note">${esc(tvErr)}</div>${tvNeedOk ? `<button class="it" data-tdo="approve">Approve…<span class="r">›</span></button>` : ""}` : ""}
    ${tvHere ? tvRow(cur, "phone", "", "AirPlay to a TV", tvAirSub(), song ? "" : " disabled")
      : tvRow(cur, "phone", "", "Apple TV: send from your iPhone", "This browser can't AirPlay video: open Karaoke on an iPhone or iPad. Tap for a code to scan")}
    ${tvRow(cur, "browser", "", "Any TV with a browser", "Open a link on the TV · shows scores too")}
    <div class="sep"></div>
    <div id="tvScan">${tvScanHtml()}</div>
    <div class="sep"></div>
    <div class="it tvit" style="cursor:default"><span class="ic">${TVI.mirror}</span><span class="tvw"><small>No setup at all: iPhone Control Centre › Screen Mirroring, then make this page full screen.</small></span></div>
    <div class="note hi">Live scores and mic waves show on the TV only with “Any TV with a browser”. With AirPlay, Cast or DLNA the TV gets the song with its lyrics; scores stay on this screen.</div>
    <button class="it" data-tdo="look">Look again<span class="r">↻</span></button>
    ${tvSt.on ? `<button class="it warn" data-tdo="stop">Stop showing on TV</button>` : ""}`, p => {
      ++tvDrawn;
      p.onpointerdown = () => { tvPressOn = tvDrawn; };
      p.onclick = e => {
      const b = e.target.closest("button"); if (!b || b.disabled) return;
      // AirPlay to a TV: first thing in the tap, or Safari won't open its list. It never moves, so no redraw check.
      if (b.dataset.tk === "phone" && tvHere) { tvAir(); closePop(); return; }
      if (tvPressOn !== tvDrawn) return;        // the list changed under the finger: nothing is picked
      if (tvLooking && b.dataset.tk && b.dataset.tid) return;
      if (b.dataset.tdo === "look") return tvLook(true);
      if (b.dataset.tdo === "approve") { closePop(); return approveFor("tv"); }
      if (b.dataset.tdo === "setup") { closePop(); return ark.helpers.setup().then(r => { if (r && r.started) helpWatch(); else if (r && r.message) ark.toast(r.message); }).catch(er => ark.toast(er.message)); }
      if (b.dataset.tdo === "stop") { closePop(); ark.tv.stop().then(st => { tvSt = st || { on: false }; tvRender(); }).catch(er => ark.toast(er.message)); return; }
      if (!b.dataset.tk) return;
      const g = (tvList || []).find(x => x.kind === b.dataset.tk && x.id === b.dataset.tid);
      // Apple TVs don't take a video sent straight from Arkstead (tested: tvOS accepts the request, then never loads
      // it): only Safari's own AirPlay list reaches them. A browser without it hands over to an iPhone (a QR code).
      if (b.dataset.tk === "airplay" || b.dataset.tk === "phone") { tvPressOn = -1; return tvPhoneMenu(g ? g.name : ""); }
      closePop();
      tvGo({ kind: b.dataset.tk, id: b.dataset.tid || undefined });
    }; });
  if (!tvList && !tvLooking && !tvErr) tvLook(false);      // not again after a failure: Look again (or Approve…) does that
  if (tvHere) tvPrepare();
}
async function tvGo(target) {
  tvLast = target;
  tvSt = { on: true, target: { kind: target.kind, name: "…" }, ready: false }; tvRender();
  try { tvSt = await ark.tv.start(target); }
  catch (e) { tvSt = { on: false }; tvRender(); if (ark.needsApproval(e)) return approveFor("tv", () => tvGo(target)); ark.toast(permMsg(e, "tv")); }
  tvRender();
}
function tvRender() {
  const on = !!tvSt.on, b = $("#tvBan");
  $("#bTV").classList.toggle("on", on);
  b.hidden = !on;
  clearTimeout(tvSlowT);
  if (!on) return;
  const t = tvSt.target || {}, k = t.kind, ap = tvSt.airplay || {}, s = tvSt.stage || null;
  const key = JSON.stringify([k, tvSt.n, s, tvSt.ready, ap.wireless, ap.playing, tvSt.playing_on_tv]);
  if (key !== tvStageKey) { tvStageKey = key; tvStageAt = Date.now(); }
  const stuck = Date.now() - tvStageAt > 30000;             // no step forward for 30 s: say so, and offer a way on
  const tvName = t.name && !/^AirPlay|^…$/.test(t.name) ? t.name : "";
  let head = `Showing on <b>${esc(tvName || KIND[k] || "the TV")}</b>`, msg = "", acts = "";
  const again = ark.tv.canAirPlay ? `<button id="tvAgain">AirPlay again</button>` : "";
  if (k === "phone") {
    if (!ap.wireless) head = `<b>AirPlay</b>`;
    if (ap.error || tvSt.error) { msg = esc(ap.error || tvSt.error); acts = again; }
    else if (!ap.wireless) {
      msg = ap.picking ? `Pick ${esc(tvName || "your TV")} in Apple's AirPlay list.` : "Not on a TV yet: tap AirPlay again and pick your TV.";
      if (tvMaking(s)) msg += ` Meanwhile, ${tvMaking(s)}…`;
      acts = again;
    }
    else if (ap.playing) msg = "Playing on the TV. This screen is the remote.";
    else if (!tvSt.ready) msg = stuck ? "The video is taking longer than it should. Stop and try again." : `Starting on the TV: ${tvMaking(s) || "getting the video"}…`;
    else { msg = stuck ? "The TV hasn't started. Check that it's on, then AirPlay again." : "Starting on the TV…"; if (stuck) acts = again; }
  }
  else if (tvSt.error) { msg = /^PAIR:/.test(tvSt.error) ? "This TV wants pairing: open the TV list and pick it again." : esc(tvSt.error); if (tvLast && tvLast.kind === k) acts = `<button id="tvRetry">Try again</button>`; }
  else if (k === "browser") msg = tvSt.page ? `On the TV's web browser, open <b class="url">${esc(tvSt.page.replace(/^https?:\/\//, ""))}</b>, then press Start the sound.` : "";
  else if (!song) msg = "Pick a song: it plays on the TV.";
  else if (!tvSt.ready || (k === "dlna" && !tvSt.rendered)) {
    msg = stuck ? "The video is taking longer than it should." : tvMaking(s) ? tvMaking(s)[0].toUpperCase() + tvMaking(s).slice(1) + "…"
      : k === "dlna" ? `Making the whole video: DLNA TVs need all of it${s && s.secs ? ` (${s.secs} of ${s.total_secs} s)` : ""}…` : "Getting the video ready…";
    if (stuck && tvLast) acts = `<button id="tvRetry">Try again</button>`;
  }
  else if (!tvSt.playing_on_tv) { msg = stuck ? `${esc(tvName || "The TV")} hasn't answered. Check that it's on.` : `Starting on ${esc(tvName || "the TV")}…`; if (stuck && tvLast) acts = `<button id="tvRetry">Try again</button>`; }
  else msg = "Playing on the TV. This screen is the remote.";
  b.innerHTML = `<span class="ic">${TVI[k === "phone" ? "airplay" : k] || TVI.browser}</span><span class="tvw">${head}${msg ? ` · <span class="m">${msg}</span>` : ""}</span>${acts}<button id="tvStop">Stop</button>`;
  $("#tvStop").onclick = () => ark.tv.stop().then(st => { tvSt = st || { on: false }; tvRender(); }).catch(e => ark.toast(e.message));
  const ag = $("#tvAgain"); if (ag) ag.onclick = () => tvAir();
  const rt = $("#tvRetry"); if (rt) rt.onclick = () => tvGo(tvLast);
  if (!stuck) tvSlowT = setTimeout(tvRender, 30500 - (Date.now() - tvStageAt));
}
ark.tv.onState(st => { tvSt = st && st.on ? Object.assign({}, tvSt, st) : { on: false }; if (st && st.prepared) tvPrep = st.prepared; tvRender(); });
setInterval(() => {                       // scores for the TV page (only the TV-browser way can show them)
  if (!tvSt.on || !tvSt.target || tvSt.target.kind !== "browser") return;
  ark.tv.live(Object.assign({ look: { theme: S.theme, bg: S.bg, chars: typeof charsOn === "function" ? charsOn() : false },
    singers: singers.filter(g => g.state === "on" || g.nomic).map(g => ({ name: g.name, color: g.color, avatar: g.avatar, nomic: !!g.nomic, claps: g.claps || 0, score: Math.round(g.run ? g.run.pts : 0),
    streak: g.run ? g.run.streak : 0, stars: g.run && g.run.stars ? starTotal(g.run) : 0, lastStars: g.lastStars || null, level: Math.min(1, (g.level || 0) * 6) })) },
    typeof crowdLive === "function" ? crowdLive() : {})).catch(() => {});
}, 600);

// ---------------------------------------------------------------- the guests' queue
const ordn = n => n + (["th", "st", "nd", "rd"][(n % 100 - 20) % 10] || ["th", "st", "nd", "rd"][n % 100] || "th");
async function qLoop() {
  if (qPoll) return; qPoll = true;
  while (true) {
    try {
      const d = await ark.party.view(qRev == null ? undefined : qRev, qRev == null ? 0 : 15);
      qErr = "";
      if (d.rev !== qRev || !Q) { Q = d; qRev = d.rev; qRender(); if (typeof crowdTake === "function") crowdTake(d); if (typeof boardTake === "function") boardTake(d); }
    } catch (e) { qErr = permMsg(e, "guests"); qNeedOk = ark.needsApproval(e); Q = Q || null; qRender(); await new Promise(r => setTimeout(r, qNeedOk ? 3000 : 8000)); }
  }
}
const qNow = () => ark.party.view().then(d => { Q = d; qRev = d.rev; qRender(); if (typeof crowdTake === "function") crowdTake(d); if (typeof boardTake === "function") boardTake(d); }).catch(() => {});
function qRender() {
  const on = !!(Q && Q.on), n = Q && Q.queue ? Q.queue.length : 0;
  $("#bQueue").querySelector(".tx").textContent = n ? `Up next ${n}` : "Up next";
  $("#bQueue").classList.toggle("on", on || n > 0);
  $("#bNext").hidden = !n;
  $("#msgQueue").hidden = !n;                                   // nothing playing yet: start the queue
  // the small Up next box on this screen (and on a TV that mirrors it)
  const ov = $("#ov"), j = Q && Q.join;
  if ((on || n) && Q.settings.overlay && $("#queue").hidden) {
    ov.hidden = false;
    ov.innerHTML = `<div class="t"><span class="k">${n ? "UP NEXT" : "SING NEXT"}</span>${n ? Q.queue.slice(0, 3).map((e, i) => (e.av ? `<span class="ovr">${Avatars.el("av/", e.av, i ? 20 : 28).outerHTML}` : "<span class=\"ovr\">") + (i ? `<span>${esc(e.who)} — ${esc(e.title)}</span>` : `<b>${esc(e.who)} — ${esc(e.title)}</b>`) + "</span>").join("") : "<b>Scan to add your song</b>"}${j ? `<span class="j">${esc(j.short)}</span>` : ""}</div>${on && j && j.network ? `<div class="qr">${j.qr_svg}</div>` : ""}`;
  } else ov.hidden = true;
  if (!$("#queue").hidden) qPanel();
}
function qPanel() {
  const box = $("#qBody"), on = !!(Q && Q.on);
  $("#qSet").hidden = !on; $("#qSkip").hidden = !(Q && Q.now);       // nothing on: "Sing what's up next" starts the queue
  if (qErr && !Q) { box.innerHTML = `<div class="note">${esc(qErr)}</div>${qNeedOk ? `<button id="qOk" class="it">Approve…<span class="r">›</span></button>` : ""}`;
    const ok = $("#qOk"); if (ok) ok.onclick = () => approveFor("guests"); return; }
  if (!Q) { box.innerHTML = `<div class="note">Loading…</div>`; return; }
  const row = (e, label, cls, i) => `<div class="qe ${cls}"><span class="p">${label}</span>${e.av ? Avatars.el("av/", e.av, 30, e.who).outerHTML : `<span class="noav"></span>`}<span class="w"><b>${esc(e.title)}</b><small>${esc(e.who)}${e.artist ? " · " + esc(e.artist) : ""}</small></span>
    ${cls === "now" ? "" : `<span class="x"><button data-q="up" data-id="${esc(e.id)}" aria-label="Move ${esc(e.title)} up"${i === 0 ? " disabled" : ""}>↑</button><button data-q="down" data-id="${esc(e.id)}" aria-label="Move ${esc(e.title)} down"${i === Q.queue.length - 1 ? " disabled" : ""}>↓</button><button data-q="more" data-id="${esc(e.id)}" aria-label="More for ${esc(e.title)}">⋯</button></span>`}</div>`;
  const list = () => `${Q.now ? row(Q.now, "Now singing", "now", -1) : ""}
    ${Q.queue.map((e, i) => row(e, i === 0 ? "Up next" : ordn(i + 1), i === 0 ? "next" : "", i)).join("") || `<div class="note">Nothing queued yet. ${on ? "Guests scan the code; you" : "You"} can add songs here, or from ⋯ on any song in the list.</div>`}
    <div class="qadd"><button id="qAdd" class="it">＋ Add a song<span class="r">›</span></button>${Q.queue.length ? `<button id="qClear" class="it">Clear the queue</button>` : ""}</div>`;
  const wireList = () => {
    $("#qAdd").onclick = () => { pickHook = r => { queueAdd([r.path], false, "", r.title); return true; }; openPick(); };
    const c = $("#qClear"); if (c) c.onclick = () => ark.party.act("clear").then(qNow).catch(er => ark.toast(er.message));
  };
  if (!on) {
    box.innerHTML = list() + `<details class="qintro"><summary>Let guests add songs from their phones</summary><p>They scan a QR code (no app), type their name once, search songs that have timed lyrics and tap Queue it. They see where they are in the queue. Private songs never show.</p>
      <p>You can reorder, skip, take off and lock everything; guests move or take off only their own songs. Ending karaoke signs every guest out.</p>
      ${Q.network ? "" : `<p class="warn">Guests' phones reach this Mac over your home network: turn on network access in Arkstead's Settings › Network first.</p>`}
      <button id="qStart" class="primary"${Q.network ? "" : " disabled"}>Let guests join</button></details>`;
    wireList();
    const b = $("#qStart"); if (b) b.onclick = () => ark.party.act("guests-start").then(qNow).catch(e => ark.needsApproval(e) ? approveFor("guests", () => b.click()) : ark.toast(permMsg(e, "guests")));
    return;
  }
  const j = Q.join || {}, s = Q.settings;
  box.innerHTML = `<div class="join">${j.network ? `<div class="qr">${j.qr_svg}</div>` : ""}<span>Guests join here, no app:<br><b>${esc(j.short || "")}</b><br><small>${Q.guests.length} guest${Q.guests.length === 1 ? "" : "s"} · ${s.limit} song${s.limit === 1 ? "" : "s"} each at most${s.locked ? " · locked" : ""}</small>${j.network ? "" : `<br><small class="warn">Network access is off: guests can't reach this Mac.</small>`}</span></div>
    ${list()}`;
  wireList();
}
$("#qBody").addEventListener("click", e => {
  const b = e.target.closest("[data-q]"); if (!b) return;
  const id = b.dataset.id, ent = Q.queue.find(x => x.id === id);
  if (b.dataset.q === "more") {
    if (!ent) return;
    openPop(b, `<div class="lab">${esc(ent.title)} · ${esc(ent.who)}</div><button class="it" data-m="top">Move to Up next</button><button class="it" data-m="play">Sing it now<span class="r">›</span></button><button class="it warn" data-m="remove">Take off the queue</button>`,
      p => p.onclick = ev => { const m = ev.target.closest("[data-m]"); if (!m) return; closePop();
        if (m.dataset.m === "top") ark.party.act("move", { id, to: 0 }).then(qNow).catch(er => ark.toast(er.message));
        else if (m.dataset.m === "remove") ark.party.act("remove", { id, title: ent.title }).then(qNow).catch(er => ark.toast(er.message));
        else if (m.dataset.m === "play") ark.party.act("move", { id, to: 0 }).then(() => qNext(false)).catch(er => ark.toast(er.message)); });
    return;
  }
  ark.party.act(b.dataset.q, { id }).then(qNow).catch(er => ark.toast(er.message));
});
const CHEER_KINDS = [["dance", "Dance"], ["say", "Sayings"], ["confetti", "Confetti"], ["hearts", "Hearts"], ["spotlight", "Spotlight"], ["clap", "Clap"]];
function qSettings() {
  const s = Q.settings;
  openPop($("#qSet"), `<button class="it" data-s="locked">Lock the queue<span class="r">${s.locked ? "On" : "Off"}</span></button>
    <div class="lab">Songs per guest</div><div class="seg">${[1, 2, 3, 5].map(n => `<button data-lim="${n}" class="${s.limit === n ? "on" : ""}" aria-pressed="${s.limit === n}">${n}</button>`).join("")}</div>
    <button class="it" data-s="guest_reorder">Guests can reorder everything<span class="r">${s.guest_reorder ? "On" : "Off"}</span></button>
    <button class="it" data-s="overlay">Show Up next on the screen and TV<span class="r">${s.overlay ? "On" : "Off"}</span></button>
    <div class="lab">Cheers from phones</div>
    <button class="it" data-s="cheers">Guests can cheer (dance, sayings, confetti…)<span class="r">${s.cheers !== false ? "On" : "Off"}</span></button>
    ${s.cheers !== false ? `<div class="wear">${CHEER_KINDS.map(([k, w]) => { const on = !(s.cheer_off || []).includes(k); return `<button data-co="${k}" class="${on ? "on" : ""}" aria-pressed="${on}">${CHEER_ICON[k]} ${w}</button>`; }).join("")}</div>
    <div class="note">Sayings come from a set list, so nothing typed reaches the screen. One cheer every 3 seconds each.</div>` : ""}
    <div class="lab">Who's here</div>${(Q.guests || []).map(g => `<div class="note" style="padding:2px 10px">${esc(g.name)} · ${g.cheer_only ? "just cheering" : g.waiting + " waiting"}</div>`).join("") || `<div class="note">Nobody has joined yet.</div>`}
    <button class="it warn" data-s="end">End karaoke for guests…</button>
    <div class="note">Skips, take-offs, moves and these settings are logged; Decisions can undo them.</div>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.lim) return ark.party.act("settings", { limit: +b.dataset.lim }).then(d => { Q.settings = d.settings; reopen(); qSettings(); }).catch(er => ark.toast(er.message));
      if (b.dataset.co) {
        const off = new Set(s.cheer_off || []); off.has(b.dataset.co) ? off.delete(b.dataset.co) : off.add(b.dataset.co);
        return ark.party.act("settings", { cheer_off: [...off] }).then(d => { Q.settings = d.settings; reopen(); qSettings(); }).catch(er => ark.toast(er.message));
      }
      const k = b.dataset.s;
      if (k === "end") { closePop(); return ark.party.act("guests-end").then(ok => { qNow(); if (ok !== false && typeof openBoard === "function") openBoard("end"); }).catch(er => ark.toast(er.message)); }
      if (k) ark.party.act("settings", { [k]: k === "cheers" ? s.cheers === false : !s[k] }).then(d => { Q.settings = d.settings; reopen(); qSettings(); qRender(); }).catch(er => ark.toast(er.message));
    });
}
async function qNext(skip) {          // the next queued song starts (skip: the host skips the one that's on)
  try {
    const r = await ark.party.act(skip ? "skip" : "next", skip && Q && Q.now ? { title: Q.now.title } : {});
    if (r === false) return;
    if (r && r.now) { holdNext = false; await ark.player.playSongs([r.now.path], 0); ark.player.play().catch(() => {}); }
    qNow();
  } catch (e) { ark.toast(e.message); }
}
function partyEnded() { if (Q && Q.queue && Q.queue.length) qNext(false); }     // a song finished: the queue goes on (with or without guests)
function partyWants() { return !!(Q && (Q.on || (Q.queue && Q.queue.length))); }
function openQueue() { closePick(); closePop(); $("#queue").hidden = false; $("#ov").hidden = true; wake(); if (!Q) qNow(); qPanel(); }
function closeQueue() { $("#queue").hidden = true; qRender(); }
$("#bTV").onclick = () => tvMenu();
$("#bQueue").onclick = () => $("#queue").hidden ? openQueue() : closeQueue();
$("#qClose").onclick = closeQueue;
$("#qSet").onclick = () => qSettings();
$("#qSkip").onclick = () => qNext(true);
$("#bNext").onclick = () => qNext(!!(Q && Q.now && playing));
$("#msgQueue").onclick = () => qNext(false);
(async () => {
  try { const st = await ark.tv.state(); if (st && st.on) { tvSt = st; tvRender(); } tvLook(false); } catch (e) {}     // look for TVs now: it takes a while
  qLoop();
})();

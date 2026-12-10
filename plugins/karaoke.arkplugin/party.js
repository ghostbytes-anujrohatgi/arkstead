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
let tvHere = !!window.WebKitPlaybackTargetAvailabilityEvent;      // Safari (iPhone, iPad, Mac): its own AirPlay picker can reach Apple TVs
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
  tvLooking = true; tvErr = ""; tvNeedOk = false; if (popFor === $("#bTV")) { reopen(); tvMenu(); }
  try {
    const r = await ark.tv.screens(fresh);
    tvList = r.screens || []; tvNotes = r.notes || []; tvSetup = r.setup || ""; tvCanSetup = !!r.can_setup; tvPhone = r.phone_link || null;
    if (r.here_airplay != null) tvHere = !!r.here_airplay;
    if (tvSetup && tvCanSetup) helpWatch();
  } catch (e) { tvErr = permMsg(e, "tv"); tvNeedOk = ark.needsApproval(e); }
  tvLooking = false;
  if (popFor === $("#bTV")) { reopen(); tvMenu(); }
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
    ${l ? `<div class="tvqr">${l.network ? `<div class="qr">${l.qr_svg}</div>` : ""}<div class="note">Scan this with the iPhone or iPad camera (or open it in Safari)${l.network ? "" : " once network access is on"}:<br><b class="url">${esc(l.short)}</b><br>Sign in, open Show on TV there and pick ${esc(name || "your Apple TV")}. That phone becomes the remote.</div></div>
      ${l.network ? "" : `<div class="note hi">Phones reach this Mac over your home network: turn on network access in Arkstead's Settings › Network first.</div>`}`
      : `<div class="note">Getting the link…</div>`}
    <div class="note">Why: Apple TVs only take Karaoke's video from Safari's AirPlay picker, on an iPhone, iPad or Mac. This browser doesn't have it.</div>
    <button class="it" data-tdo="back">‹ Back to the TV list</button>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.tdo === "back") { tvQR = false; reopen(); tvMenu(); }
    });
}
function tvMenu() {
  tvQR = false;
  const cur = tvSt.on && tvSt.target || {};
  const row = (kind, id, name, sub, extra) => `<button class="it tvit${cur.kind === kind && (cur.id || kind) === (id || kind) ? " sel" : ""}" data-tk="${kind}" data-tid="${esc(id || "")}"${extra || ""}>
      <span class="ic">${TVI[kind]}</span><span class="tvw"><b>${esc(name)}</b><small>${esc(sub)}</small></span><span class="r">${cur.kind === kind && (cur.id || kind) === (id || kind) ? "✓" : ""}</span></button>`;
  const list = tvList || [];
  openPop($("#bTV"), `<div class="lab tvhd"><span>Show on TV</span><span>${tvLooking ? "Looking on your network…" : ""}</span></div>
    ${tvErr ? `<div class="note">${esc(tvErr)}</div>${tvNeedOk ? `<button class="it" data-tdo="approve">Approve…<span class="r">›</span></button>` : ""}` : ""}
    ${tvHere ? row("phone", "", "AirPlay from this device", "Pick your Apple TV in this device's AirPlay list")
      : row("phone", "", "Apple TV: send from your iPhone", "This browser can't AirPlay video. Open Karaoke on an iPhone or iPad")}
    ${row("browser", "", "Any TV with a browser", "Open a link on the TV · shows scores too")}
    <div class="sep"></div>
    ${list.map(g => g.kind === "airplay"
        ? row("airplay", g.id, g.name, `${/apple ?tv/i.test(g.model || "") ? "Apple TV" : "AirPlay screen"} · ${tvHere ? "through this device's AirPlay" : "open on your iPhone to send here"}`)
        : row(g.kind, g.id, g.name, `${KIND[g.kind]} · video with lyrics`)).join("")}
    ${tvList && !list.length && !tvLooking && !tvNotes.length && tvSetup !== "missing" ? `<div class="note">No TVs found on your network. Check that the TV is on and on the same Wi-Fi.</div>` : ""}
    ${tvNotes.length && !tvLooking ? `<div class="note">${tvNotes.map(esc).join("<br>")}</div>` : ""}
    ${tvLooking ? "" : tvSetupHtml()}
    <div class="sep"></div>
    <div class="it tvit" style="cursor:default"><span class="ic">${TVI.mirror}</span><span class="tvw"><small>No setup at all: iPhone Control Centre › Screen Mirroring, then make this page full screen.</small></span></div>
    <div class="note hi">Live scores and mic waves show on the TV only with “Any TV with a browser”. With AirPlay, Cast or DLNA the TV gets the song with its lyrics; scores stay on this screen.</div>
    <button class="it" data-tdo="look">Look again<span class="r">↻</span></button>
    ${tvSt.on ? `<button class="it warn" data-tdo="stop">Stop showing on TV</button>` : ""}`, p => {
      const drawn = ++tvDrawn;
      p.onpointerdown = () => { tvPressOn = drawn; };
      p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (tvPressOn !== drawn) return;          // the list changed under the finger: nothing is picked
      if (tvLooking && b.dataset.tk && b.dataset.tid) return;
      if (b.dataset.tdo === "look") return tvLook(true);
      if (b.dataset.tdo === "approve") { closePop(); return approveFor("tv"); }
      if (b.dataset.tdo === "setup") { closePop(); return ark.helpers.setup().then(r => { if (r && r.started) helpWatch(); else if (r && r.message) ark.toast(r.message); }).catch(er => ark.toast(er.message)); }
      if (b.dataset.tdo === "stop") { closePop(); ark.tv.stop().then(st => { tvSt = st || { on: false }; tvRender(); }).catch(er => ark.toast(er.message)); return; }
      if (!b.dataset.tk) return;
      const g = list.find(x => x.kind === b.dataset.tk && x.id === b.dataset.tid);
      // Apple TVs don't take a video sent straight from Arkstead (tested: tvOS accepts the request, then never loads
      // it), so they go through this device's own AirPlay picker, with the TV's name as a hint. A browser without
      // that picker hands over to an iPhone instead (a QR code to this page).
      if ((b.dataset.tk === "airplay" || b.dataset.tk === "phone") && !tvHere) { tvPressOn = -1; return tvPhoneMenu(g ? g.name : ""); }
      closePop();
      if (b.dataset.tk === "airplay") return tvGo({ kind: "phone", name: g ? g.name : "" });
      tvGo({ kind: b.dataset.tk, id: b.dataset.tid || undefined });
    }; });
  if (!tvList && !tvLooking && !tvErr) tvLook(false);      // not again after a failure: Look again (or Approve…) does that
}
async function tvGo(target) {
  tvSt = { on: true, target: { kind: target.kind, name: "…" }, ready: false }; tvRender();
  try { tvSt = await ark.tv.start(target); }
  catch (e) { tvSt = { on: false }; tvRender(); if (ark.needsApproval(e)) return approveFor("tv", () => tvGo(target)); ark.toast(permMsg(e, "tv")); }
  tvRender();
}
function tvRender() {
  const on = !!tvSt.on, b = $("#tvBan");
  $("#bTV").classList.toggle("on", on);
  b.hidden = !on;
  if (!on) return;
  const t = tvSt.target || {}, k = t.kind;
  let msg = "";
  if (tvSt.error) msg = /^PAIR:/.test(tvSt.error) ? "This Apple TV wants pairing: open the TV list and pick it again." : tvSt.error;
  else if (k === "browser") msg = tvSt.page ? `On the TV's web browser, open <b class="url">${esc(tvSt.page.replace(/^https?:\/\//, ""))}</b>, then press Start the sound.` : "";
  else if (k === "phone") msg = tvSt.ready ? `Tap Choose the TV in the box below, then pick ${t.name && t.name !== "AirPlay from this device" ? esc(t.name) : "your Apple TV"}.` : "Getting the video ready…";
  else if (!song) msg = "Pick a song: it plays on the TV.";
  else msg = !tvSt.ready ? "Getting the video ready…" : !tvSt.playing_on_tv ? "Sending it to the TV…" : "This screen is the remote.";
  b.innerHTML = `<span class="ic">${TVI[k] || TVI.browser}</span><span class="tvw">Showing on <b>${esc(t.name || KIND[k] || "the TV")}</b>${msg ? ` · <span class="m">${msg}</span>` : ""}</span><button id="tvStop">Stop</button>`;
  $("#tvStop").onclick = () => ark.tv.stop().then(st => { tvSt = st || { on: false }; tvRender(); }).catch(e => ark.toast(e.message));
}
ark.tv.onState(st => { tvSt = st && st.on ? Object.assign({}, tvSt, st) : { on: false }; tvRender(); });
setInterval(() => {                       // scores for the TV page (only the TV-browser way can show them)
  if (!tvSt.on || !tvSt.target || tvSt.target.kind !== "browser") return;
  ark.tv.live({ singers: singers.filter(g => g.state === "on").map(g => ({ name: g.name, color: g.color, score: Math.round(g.run ? g.run.pts : 0), streak: g.run ? g.run.streak : 0, level: Math.min(1, (g.level || 0) * 6) })) }).catch(() => {});
}, 600);

// ---------------------------------------------------------------- the guests' queue
const ordn = n => n + (["th", "st", "nd", "rd"][(n % 100 - 20) % 10] || ["th", "st", "nd", "rd"][n % 100] || "th");
async function qLoop() {
  if (qPoll) return; qPoll = true;
  while (true) {
    try {
      const d = await ark.party.view(qRev == null ? undefined : qRev, qRev == null ? 0 : 15);
      qErr = "";
      if (d.rev !== qRev || !Q) { Q = d; qRev = d.rev; qRender(); }
    } catch (e) { qErr = permMsg(e, "guests"); qNeedOk = ark.needsApproval(e); Q = Q || null; qRender(); await new Promise(r => setTimeout(r, qNeedOk ? 3000 : 8000)); }
  }
}
const qNow = () => ark.party.view().then(d => { Q = d; qRev = d.rev; qRender(); }).catch(() => {});
function qRender() {
  const on = !!(Q && Q.on), n = on ? Q.queue.length : 0;
  $("#bQueue").querySelector(".tx").textContent = on ? `Queue ${n}` : "Guests";
  $("#bQueue").classList.toggle("on", on);
  $("#bNext").hidden = !(on && n);
  // the small Up next box on this screen (and on a TV that mirrors it)
  const ov = $("#ov"), j = Q && Q.join;
  if (on && Q.settings.overlay && $("#queue").hidden) {
    ov.hidden = false;
    ov.innerHTML = `<div class="t"><span class="k">${n ? "UP NEXT" : "SING NEXT"}</span>${n ? Q.queue.slice(0, 3).map((e, i) => i ? `<span>${esc(e.who)} — ${esc(e.title)}</span>` : `<b>${esc(e.who)} — ${esc(e.title)}</b>`).join("") : "<b>Scan to add your song</b>"}${j ? `<span class="j">${esc(j.short)}</span>` : ""}</div>${j && j.network ? `<div class="qr">${j.qr_svg}</div>` : ""}`;
  } else ov.hidden = true;
  if (!$("#queue").hidden) qPanel();
}
function qPanel() {
  const box = $("#qBody"), on = !!(Q && Q.on);
  $("#qSet").hidden = !on; $("#qSkip").hidden = !(on && (Q.now || Q.queue.length));
  if (qErr && !Q) { box.innerHTML = `<div class="note">${esc(qErr)}</div>${qNeedOk ? `<button id="qOk" class="it">Approve…<span class="r">›</span></button>` : ""}`;
    const ok = $("#qOk"); if (ok) ok.onclick = () => approveFor("guests"); return; }
  if (!Q) { box.innerHTML = `<div class="note">Loading…</div>`; return; }
  if (!on) {
    box.innerHTML = `<div class="qintro"><b>Let guests add songs from their phones</b><p>They scan a QR code (no app), type their name once, search songs that have timed lyrics and tap Queue it. They see where they are in the queue. Private songs never show.</p>
      <p>You can reorder, skip, take off and lock everything; guests move or take off only their own songs. Ending karaoke signs every guest out.</p>
      ${Q.network ? "" : `<p class="warn">Guests' phones reach this Mac over your home network: turn on network access in Arkstead's Settings › Network first.</p>`}
      <button id="qStart" class="primary"${Q.network ? "" : " disabled"}>Let guests join</button></div>`;
    const b = $("#qStart"); if (b) b.onclick = () => ark.party.act("guests-start").then(qNow).catch(e => ark.needsApproval(e) ? approveFor("guests", () => b.click()) : ark.toast(permMsg(e, "guests")));
    return;
  }
  const j = Q.join || {}, s = Q.settings;
  const row = (e, label, cls, i) => `<div class="qe ${cls}"><span class="p">${label}</span><span class="w"><b>${esc(e.title)}</b><small>${esc(e.who)}${e.artist ? " · " + esc(e.artist) : ""}</small></span>
    ${cls === "now" ? "" : `<span class="x"><button data-q="up" data-id="${esc(e.id)}" aria-label="Move ${esc(e.title)} up"${i === 0 ? " disabled" : ""}>↑</button><button data-q="down" data-id="${esc(e.id)}" aria-label="Move ${esc(e.title)} down"${i === Q.queue.length - 1 ? " disabled" : ""}>↓</button><button data-q="more" data-id="${esc(e.id)}" aria-label="More for ${esc(e.title)}">⋯</button></span>`}</div>`;
  box.innerHTML = `<div class="join">${j.network ? `<div class="qr">${j.qr_svg}</div>` : ""}<span>Guests join here, no app:<br><b>${esc(j.short || "")}</b><br><small>${Q.guests.length} guest${Q.guests.length === 1 ? "" : "s"} · ${s.limit} song${s.limit === 1 ? "" : "s"} each at most${s.locked ? " · locked" : ""}</small>${j.network ? "" : `<br><small class="warn">Network access is off: guests can't reach this Mac.</small>`}</span></div>
    ${Q.now ? row(Q.now, "Now singing", "now", -1) : ""}
    ${Q.queue.map((e, i) => row(e, i === 0 ? "Up next" : ordn(i + 1), i === 0 ? "next" : "", i)).join("") || `<div class="note">Nothing queued yet. Guests scan the code; you can add songs too.</div>`}
    <button id="qAdd" class="it">＋ Add a song<span class="r">›</span></button>`;
  $("#qAdd").onclick = () => { pickHook = r => { ark.party.act("add", { path: r.path, name: "Host" }).then(() => { ark.toast(`“${r.title}” is in the queue.`); qNow(); }).catch(e => ark.toast(e.message)); return true; }; openPick(); };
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
function qSettings() {
  const s = Q.settings;
  openPop($("#qSet"), `<button class="it" data-s="locked">Lock the queue<span class="r">${s.locked ? "On" : "Off"}</span></button>
    <div class="lab">Songs per guest</div><div class="seg">${[1, 2, 3, 5].map(n => `<button data-lim="${n}" class="${s.limit === n ? "on" : ""}" aria-pressed="${s.limit === n}">${n}</button>`).join("")}</div>
    <button class="it" data-s="guest_reorder">Guests can reorder everything<span class="r">${s.guest_reorder ? "On" : "Off"}</span></button>
    <button class="it" data-s="overlay">Show Up next on the screen and TV<span class="r">${s.overlay ? "On" : "Off"}</span></button>
    <div class="lab">Who's here</div>${(Q.guests || []).map(g => `<div class="note" style="padding:2px 10px">${esc(g.name)} · ${g.waiting} waiting</div>`).join("") || `<div class="note">Nobody has joined yet.</div>`}
    <button class="it warn" data-s="end">End karaoke for guests…</button>
    <div class="note">Skips, take-offs, moves and these settings are logged; Decisions can undo them.</div>`, p => p.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.lim) return ark.party.act("settings", { limit: +b.dataset.lim }).then(d => { Q.settings = d.settings; reopen(); qSettings(); }).catch(er => ark.toast(er.message));
      const k = b.dataset.s;
      if (k === "end") { closePop(); return ark.party.act("guests-end").then(qNow).catch(er => ark.toast(er.message)); }
      if (k) ark.party.act("settings", { [k]: !s[k] }).then(d => { Q.settings = d.settings; reopen(); qSettings(); qRender(); }).catch(er => ark.toast(er.message));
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
function partyEnded() { if (Q && Q.on && Q.queue.length) qNext(false); }     // a song finished: the queue goes on
function partyWants() { return !!(Q && Q.on); }
function openQueue() { closePick(); closePop(); $("#queue").hidden = false; $("#ov").hidden = true; wake(); if (!Q) qNow(); qPanel(); }
function closeQueue() { $("#queue").hidden = true; qRender(); }
$("#bTV").onclick = () => tvMenu();
$("#bQueue").onclick = () => $("#queue").hidden ? openQueue() : closeQueue();
$("#qClose").onclick = closeQueue;
$("#qSet").onclick = () => qSettings();
$("#qSkip").onclick = () => qNext(true);
$("#bNext").onclick = () => qNext(!!(Q && Q.now && playing));
(async () => {
  try { const st = await ark.tv.state(); if (st && st.on) { tvSt = st; tvRender(); } tvLook(false); } catch (e) {}     // look for TVs now: it takes a while
  qLoop();
})();

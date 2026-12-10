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
let tvSt = { on: false }, tvList = null, tvNotes = [], tvLooking = false, tvErr = "";
let Q = null, qRev = null, qPoll = false, qErr = "";
const permMsg = (e, what) => /didn't ask for/.test(e.message || "") ? `Approve “${what}” for Karaoke in Settings › Plugins first.` : (e.message || String(e));

// ---------------------------------------------------------------- Show on TV
async function tvLook(fresh) {
  tvLooking = true; tvErr = ""; if (popFor === $("#bTV")) { reopen(); tvMenu(); }
  try { const r = await ark.tv.screens(fresh); tvList = r.screens || []; tvNotes = r.notes || []; }
  catch (e) { tvErr = permMsg(e, "tv"); }
  tvLooking = false;
  if (popFor === $("#bTV")) { reopen(); tvMenu(); }
}
function tvMenu() {
  const cur = tvSt.on && tvSt.target || {};
  const row = (kind, id, name, sub, extra) => `<button class="it tvit${cur.kind === kind && (cur.id || kind) === (id || kind) ? " sel" : ""}" data-tk="${kind}" data-tid="${esc(id || "")}"${extra || ""}>
      <span class="ic">${TVI[kind]}</span><span class="tvw"><b>${esc(name)}</b><small>${esc(sub)}</small></span><span class="r">${cur.kind === kind && (cur.id || kind) === (id || kind) ? "✓" : ""}</span></button>`;
  const list = tvList || [];
  openPop($("#bTV"), `<div class="lab tvhd"><span>Show on TV</span><span>${tvLooking ? "Looking on your network…" : ""}</span></div>
    ${tvErr ? `<div class="note">${esc(tvErr)}</div>` : ""}
    ${row("phone", "", "AirPlay from this device", "iPhone, iPad or Mac Safari: pick your Apple TV")}
    ${row("browser", "", "Any TV with a browser", "Open a link on the TV · shows scores too")}
    <div class="sep"></div>
    ${list.map(g => row(g.kind, g.id, g.name, `${KIND[g.kind]} · video with lyrics${g.needs_pair ? " · pairs once (the TV shows a code)" : ""}`)).join("")}
    ${tvList && !list.length && !tvLooking ? `<div class="note">No TVs found on your network. Check that the TV is on and on the same Wi-Fi.</div>` : ""}
    ${tvNotes.length && !tvLooking ? `<div class="note">${tvNotes.map(esc).join("<br>")}</div>` : ""}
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
      if (b.dataset.tdo === "stop") { closePop(); ark.tv.stop().then(st => { tvSt = st || { on: false }; tvRender(); }).catch(er => ark.toast(er.message)); return; }
      if (!b.dataset.tk) return;
      const g = list.find(x => x.kind === b.dataset.tk && x.id === b.dataset.tid);
      closePop();
      if (g && g.needs_pair) return tvPair(g);
      tvGo({ kind: b.dataset.tk, id: b.dataset.tid || undefined });
    }; });
  if (!tvList && !tvLooking) tvLook(false);
}
async function tvGo(target) {
  tvSt = { on: true, target: { kind: target.kind, name: "…" }, ready: false }; tvRender();
  try { tvSt = await ark.tv.start(target); }
  catch (e) { tvSt = { on: false }; ark.toast(permMsg(e, "tv")); }
  tvRender();
}
async function tvPair(g) {
  if (!(await ark.confirm(`Pair Arkstead with ${g.name}? The TV shows a 4-digit code; type it here. It's asked only once.`, "Show the code"))) return;
  try { await ark.tv.pair(g.id); } catch (e) { return ark.toast(e.message); }
  openPop($("#bTV"), `<div class="lab">The code on ${esc(g.name)}</div><input id="tvPin" inputmode="numeric" maxlength="4" autocomplete="one-time-code" aria-label="The code on the TV">
    <button class="it" data-pin="1">Pair<span class="r">›</span></button>`, p => {
      const go = async () => {
        const pin = p.querySelector("#tvPin").value.trim(); if (!/^\d{4}$/.test(pin)) return;
        closePop();
        try { await ark.tv.pair(g.id, pin); g.needs_pair = false; g.paired = true; tvGo({ kind: g.kind, id: g.id }); }
        catch (e) { ark.toast(e.message); }
      };
      p.querySelector("[data-pin]").onclick = go;
      p.querySelector("#tvPin").onkeydown = e => { if (e.key === "Enter") go(); };
      setTimeout(() => p.querySelector("#tvPin").focus(), 30);
    });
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
  else if (k === "phone") msg = tvSt.ready ? "Tap Choose the TV in the box below, then pick your Apple TV." : "Getting the video ready…";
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
    } catch (e) { qErr = permMsg(e, "guests"); Q = Q || null; qRender(); await new Promise(r => setTimeout(r, 8000)); }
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
  if (qErr && !Q) { box.innerHTML = `<div class="note">${esc(qErr)}</div>`; return; }
  if (!Q) { box.innerHTML = `<div class="note">Loading…</div>`; return; }
  if (!on) {
    box.innerHTML = `<div class="qintro"><b>Let guests add songs from their phones</b><p>They scan a QR code (no app), type their name once, search songs that have timed lyrics and tap Queue it. They see where they are in the queue. Private songs never show.</p>
      <p>You can reorder, skip, take off and lock everything; guests move or take off only their own songs. Ending karaoke signs every guest out.</p>
      ${Q.network ? "" : `<p class="warn">Guests' phones reach this Mac over your home network: turn on network access in Arkstead's Settings › Network first.</p>`}
      <button id="qStart" class="primary"${Q.network ? "" : " disabled"}>Let guests join</button></div>`;
    const b = $("#qStart"); if (b) b.onclick = () => ark.party.act("guests-start").then(qNow).catch(e => ark.toast(permMsg(e, "guests")));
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

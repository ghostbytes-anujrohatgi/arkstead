// Karaoke: the end-of-night leaderboard, and "After your song" for the guest whose song it was.
// Loaded after crowd.js; uses karaoke.js (song, singers), party.js (Q) and fx.js (fxGrade, fxConfetti, FX_CALM).
//
//  * Tonight = every scored run (not practice) since the last 3-hour break (plugin.py "tonight").
//  * Points add up per singer. Badges are for fun moments, not just top scores: everyone who sang gets one.
//  * Opens from ⋯ › Tonight's leaderboard, and by itself when the host ends karaoke for guests.
//    While it's open the TV shows it too (crowdLive adds it to what the TV gets).
"use strict";
let boardNow = null, onEntry = null;

async function tonightRuns() { try { return (await ark.get("tonight", {})).runs || []; } catch (e) { return []; } }
const keyOf = n => String(n || "").trim().toLowerCase();
const songName = r => r.title || "a song";

function boardOf(runs) {
  const by = new Map();
  runs.forEach((r, i) => {
    const k = keyOf(r.singer); if (!k) return;
    let p = by.get(k);
    if (!p) by.set(k, p = { name: r.singer, color: r.color, avatar: null, pts: 0, songs: 0, streak: 0, pitch: [], stars: 0, best: null, first: i, cheers: 0, last: null });
    p.cheers += r.cheers || 0; p.last = r;
    p.color = r.color || p.color;
    if (r.avatar && r.avatar.c) p.avatar = r.avatar;          // the character they sang their latest song with
    p.pts += Math.round(r.score || 0); p.songs++;
    p.streak = Math.max(p.streak, r.streak || 0); p.stars += r.stars || 0;
    if (r.pitch != null) p.pitch.push(r.pitch);
    if (r.accuracy != null && (!p.best || r.accuracy > p.best.accuracy)) p.best = r;
  });
  const people = [...by.values()].sort((a, b) => b.pts - a.pts || b.songs - a.songs || b.cheers - a.cheers);
  people.forEach(p => { p.badges = []; p.inTune = p.pitch.length ? p.pitch.reduce((a, b) => a + b, 0) / p.pitch.length : null; });
  const top = (val, ok) => { const c = people.filter(p => ok(val(p))); return c.length ? c.reduce((a, b) => (val(b) > val(a) ? b : a)) : null; };
  const give = (p, t) => { if (p) p.badges.push(t); };
  const st = top(p => p.streak, v => v >= 3); if (st) give(st, `Longest streak ×${st.streak}`);
  const tn = top(p => p.inTune == null ? -1 : p.inTune, v => v >= 0); if (tn && people.length > 1) give(tn, `Most in tune ${Math.round(tn.inTune * 100)}%`);
  const sr = top(p => p.stars, v => v > 0); if (sr) give(sr, `Most line stars ★${sr.stars}`);
  const ms = top(p => p.songs, v => v > 1); if (ms && people.filter(p => p.songs === ms.songs).length === 1) give(ms, `Most songs (${ms.songs})`);
  const ch = top(p => p.cheers, v => v > 0); if (ch) give(ch, `Most cheered 👏${ch.cheers}`);
  const fs = people.reduce((a, b) => (b.first < a.first ? b : a), people[0]); if (fs && people.length > 1) give(fs, "First song of the night");
  people.forEach(p => {                                    // everyone who sang gets at least one
    if (p.badges.length && p !== people[0]) return;
    const g = p.best && fxGrade(p.best.accuracy);
    if (g && (!p.badges.length || g[0] === "S")) give(p, `${g[0]} on ${songName(p.best)}`);
    else if (!p.badges.length) give(p, `Sang “${songName(p.best || p.last)}”`);
  });
  people.forEach(p => { p.badges = p.badges.slice(0, 3); });
  return { songs: runs.length, people };
}

function crownOn(av) {             // the winner wears the crown on the board, if it suits them and their head is free
  av = Avatars.clean(av);
  if (!Avatars.fits(av.c, "crown") || av.acc.some(a => Avatars.ACC[a].slot === "head")) return av;
  return Avatars.toggle(av, "crown");
}

async function openBoard(why) {
  const runs = await tonightRuns();
  const b = boardOf(runs);
  if (!b.people.length) { if (why !== "end") ark.toast("Nobody has sung a scored song tonight yet."); return; }
  closePop();
  const win = b.people[0];
  boardNow = { songs: new Set(runs.map(r => r.title + "|" + r.when.slice(0, 16))).size, head: `${win.name} takes the crown 👑`,
               rows: b.people.slice(0, 8).map((p, i) => ({ rank: i + 1, name: p.name, color: p.color, pts: p.pts, sang: p.songs, badges: p.badges, avatar: i ? p.avatar : crownOn(p.avatar) })) };
  const box = $("#board");
  box.innerHTML = `<div class="top"><div class="tt"><span class="kick">TONIGHT'S LEADERBOARD · ${boardNow.songs} SONG${boardNow.songs === 1 ? "" : "S"} SUNG</span>
      <h1>${esc(boardNow.head)}</h1></div><button data-b="close">Close</button></div>
    ${boardNow.rows.map((r, i) => `<div class="lr${i ? "" : " win"}" style="--c:${r.color};--d:${i * 90}ms">
      <b class="rk">${r.rank}</b><span class="avs" data-i="${i}"></span>
      <div class="who"><b>${esc(r.name)}</b><div class="bd">${r.badges.map(x => `<span>🏅 ${esc(x)}</span>`).join("")}</div></div>
      <b class="pt">${r.pts ? r.pts.toLocaleString() : `<small>${r.sang} song${r.sang === 1 ? "" : "s"}</small>`}</b></div>`).join("")}
    ${b.people.length > 8 ? `<div class="note">…and ${b.people.length - 8} more who sang.</div>` : ""}
    <div class="note">Badges are for fun moments, not just top scores: everyone who sang gets at least one. ${why === "end" ? "Karaoke for guests has ended; " : ""}Showing on the TV while this is open.</div>`;
  box.querySelectorAll(".avs").forEach(sp => { const r = boardNow.rows[+sp.dataset.i]; sp.replaceWith(Avatars.el("av/", r.avatar, sp.dataset.i === "0" ? 64 : 48, r.name)); });
  box.hidden = false;
  const first = box.querySelector(".lr.win .ark-av"); if (first) setTimeout(() => Avatars.act(first, "cheer"), 500);
  if (!FX_CALM.matches) fxConfetti(boardNow.rows.map(r => r.color).concat(["#ffd166"]));
}
function closeBoard() { $("#board").hidden = true; boardNow = null; }
$("#board").addEventListener("click", e => { const b = e.target.closest("button"); if (b && b.dataset.b === "close") closeBoard(); });

// ---------------------------------------------------------------- "After your song" on the guest's phone
function boardTake(v) {            // every queue update: remember which queue entry is the song that's on
  if (v && v.now && v.now.path && song && v.now.path === song.path) onEntry = { id: v.now.id, path: v.now.path, title: v.now.title };
}
async function boardAfterSong(res) {
  const e = onEntry; if (!e || !res || e.path !== res.song.path || practice) return;
  const r = res.rows.slice().sort((a, b) => (b.pts || 0) - (a.pts || 0))[0]; if (!r) return;
  const g = fxGrade(r.st.accuracy);
  const before = (await tonightRuns()).filter(x => Date.now() - Date.parse(x.when) > 15000);      // not this song's own runs
  const most = (f) => before.every(x => (x[f] || 0) < (f === "score" ? r.pts : f === "streak" ? r.best : r.stars));
  const badge = !before.length ? "First song of the night" : most("score") ? "Best score so far tonight" : most("streak") && r.best >= 3 ? "Longest streak so far tonight"
    : r.lines && most("stars") ? "Most line stars so far tonight" : g ? g[1] : "You sang it!";
  ark.party.act("result", { id: e.id, title: e.title, points: Math.round(r.pts || 0), grade: g ? g[0] : "", badge }).catch(() => {});
}

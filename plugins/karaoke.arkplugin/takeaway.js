// Karaoke: "Take tonight's songs with me". The phone keeps a copy of the songs (a lighter AAC copy), their lyrics and
// their scoring tunes, so a weak signal doesn't stop the night. Arkstead's player uses the copy first, then streams.
// Pop-overs only (tap to open, tap outside to close). Uses karaoke.js's openPop / closePop / reopen / pick list.
const MB = b => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(b / 1e6)) + " MB";
const estOf = list => list.reduce((a, x) => a + ark.offline.estimate(x.secs), 0);
let takeSt = null, pickTake = null;

async function takeMenu() {
  openPop($("#bMore"), `<div class="lab">Take tonight's songs with me</div><div class="note">Looking…</div>`);
  try { takeSt = await ark.offline.status(); } catch (e) { reopen(); openPop($("#bMore"), `<div class="note">${esc(e.message)}</div>`); return; }
  if (popFor !== $("#bMore")) return;
  const st = takeSt, w = where || await micWhere();
  if (!st.ok) {
    reopen(); openPop($("#bMore"), `<div class="lab">Take tonight's songs with me</div><div class="note">${esc(st.why)}</div>` +
      (w && w.url && !w.secure ? `<button class="it" data-secure="1">Open the secure address<span class="r">›</span></button>` : ""),
      p => p.onclick = e => { if (e.target.closest("[data-secure]")) ark.mic.goSecure().catch(er => ark.toast(er.message)); });
    return;
  }
  let src = { queue: [], playlists: [] }, guests = [];
  try { src = await ark.offline.sources(); } catch (e) {}
  try { const v = await ark.party.view(); guests = ((v && v.queue) || []).filter(x => x.path).map(x => ({ path: x.path, title: x.title, artist: x.artist, secs: x.secs })); } catch (e) {}
  if (popFor !== $("#bMore")) return;
  const job = st.job && st.job.done < st.job.total ? st.job : null;
  const lightTx = { auto: "Auto", on: "Lighter", off: "As it is" };
  const row = (k, label, list) => list.length ? `<button class="it" data-take="${k}">${label}<span class="r">${list.length} · about ${MB(estOf(list))}</span></button>` : "";
  reopen();
  openPop($("#bMore"), `<div class="lab">On this phone</div>
    <div class="note">${st.songs.length ? `${st.songs.length} song${st.songs.length === 1 ? "" : "s"} · ${MB(st.bytes)}` : "No songs kept yet."}${st.quota ? ` · room for about ${MB(Math.max(0, st.quota - (st.usage || 0)))} more` : ""}</div>
    ${job ? `<div class="note hi">Copying ${job.done + 1} of ${job.total}${job.now ? ": " + esc(job.now) : ""}…</div>` : ""}
    <div class="lab">Add</div>
    ${row("guests", "The guests' queue", guests)}
    ${row("queue", "What's queued in the player", src.queue)}
    ${src.playlists.length ? `<button class="it" data-take="cass">A cassette<span class="r">›</span></button>` : ""}
    <button class="it" data-take="pick">Pick songs<span class="r">›</span></button>
    ${st.songs.length ? `<div class="sep"></div><button class="it" data-take="list">Songs on this phone<span class="r">›</span></button><button class="it warn" data-take="clear">Remove them all from this phone</button>` : ""}
    <div class="lab">Streaming the rest</div>
    <div class="seg">${["auto", "on", "off"].map(m => `<button data-light="${m}" class="${st.light === m ? "on" : ""}">${lightTx[m]}</button>`).join("")}</div>
    <div class="note">Lighter sends AAC made on the Mac instead of the full-quality file, for mobile data. Auto uses it on the away-from-home address or when the phone says it's on mobile data${st.lightNow ? " (it's lighter now)" : ""}.</div>
    ${st.job && st.job.errors && st.job.errors.length ? `<div class="note">Not copied: ${esc(st.job.errors.slice(0, 3).join("; "))}</div>` : ""}`,
    p => p.onclick = async e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.light) { try { await ark.offline.light(b.dataset.light); } catch (er) { ark.toast(er.message); } return takeMenu(reopen()); }
      const k = b.dataset.take; if (!k) return;
      if (k === "guests") return takeAdd(guests);
      if (k === "queue") return takeAdd(src.queue);
      if (k === "cass") return cassMenu(src.playlists);
      if (k === "pick") { closePop(); return pickForTake(); }
      if (k === "list") return listMenu();
      if (k === "clear") {
        closePop();
        if (!await ark.confirm(`Remove all ${st.songs.length} songs from this phone? (${MB(st.bytes)}) They stay at home; you can copy them again any time.`, "Remove them")) return;
        await ark.offline.clear(); ark.toast("Removed the songs from this phone");
      }
    });
}
async function takeAdd(list) {
  closePop();
  const have = new Set(((takeSt && takeSt.songs) || []).map(x => x.path)), todo = list.filter(x => !have.has(x.path));
  if (!todo.length) return ark.toast("Those songs are already on this phone");
  if (!await ark.confirm(`Copy ${todo.length} song${todo.length === 1 ? "" : "s"} to this phone, with their lyrics and notes to sing? About ${MB(estOf(todo))}. Keep this page open while it copies.`, "Copy them")) return;
  try { await ark.offline.add(todo); ark.toast(`Copying ${todo.length} song${todo.length === 1 ? "" : "s"} to this phone…`); }
  catch (e) { ark.toast(e.message); }
}
async function cassMenu(pls) {
  reopen();
  openPop($("#bMore"), `<div class="lab">Copy a cassette</div>` + pls.map((c, i) => `<button class="it" data-c="${i}">${esc(c.name)}<span class="r">${c.count ? c.count + " songs" : ""}</span></button>`).join(""),
    p => p.onclick = async e => {
      const b = e.target.closest("[data-c]"); if (!b) return;
      try { const r = await ark.offline.playlist(pls[+b.dataset.c].id); takeAdd(r.songs); } catch (er) { ark.toast(er.message); }
    });
}
async function listMenu() {
  const st = takeSt; reopen();
  openPop($("#bMore"), `<div class="lab">On this phone</div>` + st.songs.map((s, i) => `<button class="it" data-rm="${i}">${esc(s.title || s.path.split("/").pop())}<span class="r">${MB(s.bytes || 0)} ✕</span></button>`).join("") +
    `<div class="note">Tap a song to remove its copy.</div>`,
    p => p.onclick = async e => {
      const b = e.target.closest("[data-rm]"); if (!b) return;
      const s = st.songs[+b.dataset.rm];
      try { takeSt = await ark.offline.remove([s.path]); ark.toast(`${s.title || "That song"} removed from this phone`); listMenu(); } catch (er) { ark.toast(er.message); }
    });
}
// picking songs from the list: tap to tick, then copy the ticked ones
function pickForTake() {
  pickTake = new Map(); openPick(); takeFoot();
}
function takeFoot() {
  let f = $("#pickTake");
  if (!pickTake) { if (f) f.remove(); return; }
  if (!f) { f = document.createElement("div"); f.id = "pickTake"; $("#pick").append(f); }
  const list = [...pickTake.values()];
  f.innerHTML = `<span>${list.length ? `${list.length} picked · about ${MB(estOf(list))}` : "Tap songs to take them with you"}</span><button id="ptCancel">Cancel</button><button class="primary" id="ptGo" ${list.length ? "" : "disabled"}>Copy to this phone</button>`;
  $("#ptCancel").onclick = () => { pickTake = null; takeFoot(); markPicked(); };
  $("#ptGo").onclick = () => { const l = [...pickTake.values()]; pickTake = null; takeFoot(); closePick(); takeAdd(l); };
}
function markPicked() { $("#pickList").querySelectorAll(".row").forEach(b => { const s = pickSongAt(b); b.classList.toggle("ticked", !!(pickTake && s && pickTake.has(s.path))); }); }
$("#pickList").addEventListener("click", e => {
  if (!pickTake) return;
  const b = e.target.closest(".row"), s = pickSongAt(b); if (!s) return;     // an album or artist row still opens
  e.stopImmediatePropagation();
  pickTake.has(s.path) ? pickTake.delete(s.path) : pickTake.set(s.path, { path: s.path, title: s.title, artist: s.artist, secs: s.secs });
  markPicked(); takeFoot();
}, true);
new MutationObserver(() => { if (pickTake) markPicked(); }).observe($("#pickList"), { childList: true });
$("#pickClose").addEventListener("click", () => { pickTake = null; takeFoot(); });
ark.offline.onProgress(j => {
  if (!j) return;
  if (j.finished) ark.toast(j.errors && j.errors.length ? `Copied ${j.total - j.errors.length} of ${j.total} songs to this phone` : `${j.total} song${j.total === 1 ? "" : "s"} on this phone now`);
});

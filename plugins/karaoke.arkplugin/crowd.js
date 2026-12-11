// Karaoke: the crowd and the friendly contests. Loaded after party.js and uses karaoke.js's state (singers, cardRefs,
// practice, S) and fx.js's helpers (fxBit, fxConfetti, FX_CALM).
//
//  * Characters: every singer has one (picked on their card). avPicker() is the picker in the singer's pop-over.
//  * The crowd: people who join from the QR code can just cheer. Their taps arrive with the queue's updates
//    (party view .cheers); each one makes the characters dance, pops a saying up, or sends confetti, hearts, a
//    spotlight or a clap. Pop-ups stay low on the screen, never over the line being sung.
//  * The crowd meter fills with cheers, hits, streaks and stars, and slowly empties; full = everyone cheers.
//  * Duet battle bar: with exactly two singers scoring, a tug-of-war bar by points.
//  * Line stars: each sung line earns 0–3 stars as it ends (karaoke.js judges; fxStars shows them).
"use strict";
const CROWD_AV = "av/";
let meter = 0, meterAt = performance.now(), meterFullAt = 0, cheerSeen = null, crowdRecent = [], crowdCount = 0;
const CHEER_ICON = { dance: "💃", say: "💬", confetti: "🎉", hearts: "❤️", spotlight: "🔦", clap: "👏" };
const CHEER_WORD = { dance: "made everyone dance", confetti: "sent confetti", hearts: "sent hearts", spotlight: "put the spotlight on", clap: "is clapping" };

// ---------------------------------------------------------------- the character picker (in a singer's pop-over)
function avPicker(box, av, onChange) {
  if (!box) return;
  av = Avatars.clean(av);
  let more = false;      // colour shift and things to wear fold away, so the characters fit on a phone without scrolling
  const draw = () => {
    box.innerHTML = `<div class="avrow" role="radiogroup" aria-label="Character"></div>
      <details class="avmore"${more ? " open" : ""}><summary>Colour shift and things to wear${av.acc.length ? ` (${av.acc.length})` : ""}</summary>
      <div class="lab sm">Colour shift</div><div class="sw hues">${Avatars.HUES.map(h => `<button data-hue="${h}" class="${av.hue === h ? "on" : ""}" aria-label="${h ? "Shift colours " + h + "°" : "Its own colours"}" style="--c:hsl(${(h + 120) % 360} 70% 60%)">${h ? "" : "•"}</button>`).join("")}</div>
      <div class="lab sm">Wear (one per spot, up to ${Avatars.MAX_WEAR})</div><div class="wear">${Object.entries(Avatars.ACC).map(([k, a]) => {
        const fit = Avatars.fits(av.c, k), on = av.acc.includes(k);
        return `<button data-acc="${k}" class="${on ? "on" : ""}" ${fit ? "" : `disabled title="${esc(Avatars.whyNot(av.c, k))}"`} aria-pressed="${on}"><img src="${Avatars.url(CROWD_AV, "acc-" + k)}" alt="">${esc(a.name)}</button>`;
      }).join("")}</div></details>`;
    box.querySelector(".avmore").ontoggle = e => { more = e.target.open; };
    const row = box.querySelector(".avrow");
    Avatars.CHARS.forEach(c => {
      const b = document.createElement("button"); b.dataset.c = c.id; b.className = "avc" + (av.c === c.id ? " on" : "");
      b.setAttribute("role", "radio"); b.setAttribute("aria-checked", av.c === c.id); b.title = c.name;
      b.appendChild(Avatars.el(CROWD_AV, Object.assign({}, av, { c: c.id, acc: av.acc.filter(a => Avatars.fits(c.id, a)) }), 40, c.name));
      row.appendChild(b);
    });
  };
  box.onclick = e => {
    e.stopPropagation();
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.c) av = Avatars.clean(Object.assign({}, av, { c: b.dataset.c }));
    else if (b.dataset.hue != null) av = Object.assign({}, av, { hue: +b.dataset.hue });
    else if (b.dataset.acc) av = Avatars.toggle(av, b.dataset.acc);
    else return;
    onChange(av); draw();
  };
  draw();
}

// ---------------------------------------------------------------- the crowd meter
function meterAdd(x) {
  decay(); meter = Math.min(1, meter + x);
  if (meter >= 1 && performance.now() - meterFullAt > 20000) {
    meterFullAt = performance.now(); meter = 0.35;
    everyone("cheer");
    if (!FX_CALM.matches) fxConfetti(singers.map(g => g.color).concat(["#ffd166", "#ff6fae"]));
    const st = fxView(); fxBit("mile", `<b style="font-size:clamp(28px,6vw,60px)">🎉</b><span>${esc(typeof lookWords === "function" ? lookWords().wild : "The crowd goes wild!")}</span>`, st.width / 2, st.height * 0.72, "#ffd166", 1800);
    crowdRecent.push({ id: "wild" + Date.now(), at: Date.now(), kind: "wild" });
  }
  meterShow();
}
function decay() { const t = performance.now(); meter = Math.max(0, meter - (t - meterAt) / 1000 * 0.012); meterAt = t; }
function meterShow() {
  const el = $("#crowd"); if (!el) return;
  const show = crowdCount > 0 || meter > 0.02;
  el.hidden = !show; if (!show) return;
  el.querySelector("u").style.width = Math.round(meter * 100) + "%";
  el.querySelector("small").textContent = crowdCount ? `${crowdCount} cheering` : "Crowd";
  el.title = `Crowd meter: ${Math.round(meter * 100)}%. Cheers from phones, hits, streaks and stars fill it; full = everyone cheers.`;
}
setInterval(() => { decay(); meterShow(); }, 1000);
function everyone(what) { singers.forEach(g => { const r = cardRefs.get(g); if (r && r.av) Avatars.act(r.av, what); }); }

// called for every judged note (wraps fx.js's fxNote)
if (typeof fxNote === "function") {
  const fxNoteWas = fxNote;
  fxNote = function (g, hit, pts, streak, h, cnt) {
    fxNoteWas(g, hit, pts, streak, h, cnt);
    if (hit) meterAdd(0.004 + (FX_MILESTONES.includes(streak) ? 0.05 : 0));
    if (hit && FX_MILESTONES.includes(streak)) { const r = cardRefs.get(g); if (r && r.av) Avatars.act(r.av, "cheer"); }
  };
}

// ---------------------------------------------------------------- line stars
function fxStars(g, n, k) {
  const ref = cardRefs.get(g); if (!ref || !ref.pts) return;
  const card = ref.pts.closest(".sg"), p = fxAt(card);
  fxBit("stars", "★★★".slice(0, n) + `<i>${"★★★".slice(n)}</i>`, p.x, p.y - card.offsetHeight / 2 - 6, g.color, 1300);
  if (n === 3) { Avatars.act(ref.av, "cheer"); meterAdd(0.04); }
  g.lastStars = { n, k, at: Date.now() };
}

// ---------------------------------------------------------------- the duet battle bar
function duetDraw() {
  const el = $("#duet"); if (!el) return;
  // two singers on one song: by points, or by cheers (👏 on their cards) when neither is scoring (no mics)
  const two = !practice && singers.length === 2 && song ? singers : null;
  let a = two && S.score ? two[0].run.pts : 0, b = two && S.score ? two[1].run.pts : 0;
  if (two && !(a + b)) { a = two[0].claps || 0; b = two[1].claps || 0; }
  if (!two || !(a + b)) { el.hidden = true; return; }
  el.hidden = false;
  const share = a / (a + b);
  el.style.setProperty("--a", two[0].color); el.style.setProperty("--b", two[1].color);
  const key = two.map(g => g.name + JSON.stringify(g.avatar)).join("|");
  if (el.dataset.k !== key) {               // the characters are made once, so they keep moving
    el.dataset.k = key; el.textContent = "";
    el.append(Avatars.el(CROWD_AV, two[0].avatar, 30), document.createElement("span"), Avatars.el(CROWD_AV, two[1].avatar, 30));
  }
  el.children[1].className = "duo"; el.children[1].innerHTML = `<span class="n" style="color:${two[0].color}">${esc(two[0].name)}</span><span class="bar" role="meter" aria-label="Duet: ${esc(two[0].name)} ${Math.round(share * 100)}%, ${esc(two[1].name)} ${100 - Math.round(share * 100)}%"><u style="width:${(share * 100).toFixed(1)}%"></u><i style="left:${(share * 100).toFixed(1)}%"></i></span><span class="n" style="color:${two[1].color}">${esc(two[1].name)}</span>`;
  el.classList.toggle("lead", Math.abs(share - .5) > .02);
  const lead = share >= .5 ? 0 : 2; [0, 2].forEach(i => el.children[i].classList.toggle("ahead", i === lead && Math.abs(share - .5) > .02));
}
setInterval(duetDraw, 250);

// ---------------------------------------------------------------- cheers from phones
function crowdTake(v) {
  if (!v) return;
  crowdCount = (v.guests || []).length;
  const list = v.cheers || [];
  if (cheerSeen == null) { cheerSeen = new Set(list.map(c => c.id)); meterShow(); return; }   // what was there before we looked isn't news
  const off = new Set((v.settings && v.settings.cheer_off) || []);
  list.forEach(c => {
    if (cheerSeen.has(c.id)) return;
    cheerSeen.add(c.id);
    if (v.settings && v.settings.cheers === false || off.has(c.kind)) return;
    showCheer(c);
  });
  meterShow();
}
let spotsAt = [];
function lowSpot() {                       // somewhere low on the screen: above the singers, never over the lyric line; stacked
  const s = $("#singers"), r = s && !s.hidden ? s.getBoundingClientRect() : { top: innerHeight - 70 };
  const now = Date.now(); spotsAt = spotsAt.filter(t => now - t < 3200); const slot = spotsAt.length % 3; spotsAt.push(now);
  return { x: innerWidth * (0.12 + Math.random() * 0.4), y: Math.max(innerHeight * 0.5, r.top - 46 - slot * 44) };
}
function chip(c, text) {
  const p = lowSpot();
  const d = fxBit("cheer", "", p.x, p.y, "#ffd166", 3200);
  d.appendChild(Avatars.el(CROWD_AV, c.av, 30));
  d.insertAdjacentHTML("beforeend", text);
  return d;
}
function showCheer(c) {
  crowdRecent.push({ id: c.id, at: Date.now(), kind: c.kind, say: c.say, name: c.name, av: c.av });
  crowdRecent = crowdRecent.slice(-12);
  meterAdd(0.07);
  const who = esc(c.name || "Someone"), calm = FX_CALM.matches;
  if (c.kind === "say") {
    const d = chip(c, `<b>${esc(c.say || "")}</b><small>${who}</small>`); d.classList.add("say"); d.setAttribute("role", "status");
    return;
  }
  if (c.kind === "dance") {
    everyone("dance");
    if (!calm) {
      const st = fxView(), d = fxBit("parade", "", -110, st.height - 110, "#fff", 3600);
      d.appendChild(Avatars.el(CROWD_AV, c.av, 96));
      d.querySelector(".ark-av").classList.add("dance");
    }
  }
  if (c.kind === "confetti" && !calm) fxConfetti(["#5aa9ff", "#ff6fae", "#ffd166", "#4fd18b"]);
  if (c.kind === "hearts" && !calm) for (let i = 0; i < 9; i++) { const st = fxView(); const h = fxBit("heart", "❤️", st.width * (0.7 + Math.random() * 0.25), st.height - 30, "", 2600); h.style.animationDelay = i * 120 + "ms"; }
  if (c.kind === "spotlight") { const sg = $("#singers"); if (sg) fxRestart(sg, "spot"); everyone("cheer"); }
  if (c.kind === "clap" && !calm) for (let i = 0; i < 6; i++) { const h = fxBit("clap", "👏", innerWidth * (0.1 + Math.random() * 0.5), innerHeight * (0.55 + Math.random() * 0.15), "", 1400); h.style.animationDelay = i * 90 + "ms"; }
  chip(c, `<span>${CHEER_ICON[c.kind] || ""} <b>${who}</b> ${CHEER_WORD[c.kind] || ""}${c.kind === "spotlight" ? " the singers" : ""}</span>`);
}

// what the TV page needs to show the same: the characters, stars, the meter and recent cheers
function crowdLive() {
  decay();
  return { meter: Math.round(meter * 100) / 100, cheers: crowdRecent.filter(c => Date.now() - c.at < 20000), duet: !practice && singers.length === 2,
           board: typeof boardNow !== "undefined" ? boardNow : null };
}

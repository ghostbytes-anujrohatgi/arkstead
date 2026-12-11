// Karaoke: the fun bits. Points that fly up, streak call-outs, a score that counts up, a grade stamp and
// confetti on the results. Loaded after karaoke.js and uses its state (singers, cardRefs, $).
// Plain DOM and CSS, nothing to download. With "Reduce motion" on, only quiet fades are kept.
"use strict";
const FX_CALM = matchMedia("(prefers-reduced-motion: reduce)");
const FX_MILESTONES = [5, 10, 20, 30, 50, 75, 100];
const fxShown = new Map();                       // singer -> the score on their card right now (counts up)
let fxLastWord = new Map();                      // singer -> when we last said "Perfect!"

function fxLayer() {
  let l = $("#fx");
  if (!l) { l = document.createElement("div"); l.id = "fx"; l.setAttribute("aria-hidden", "true"); document.body.appendChild(l); }
  return l;
}
function fxAt(el) {                              // the middle of an element, in the page
  const r = el.getBoundingClientRect();
  return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
}
const fxView = () => ({ width: innerWidth, height: innerHeight - 56 });
function fxBit(cls, html, x, y, color, ms) {
  const d = document.createElement("div");
  d.className = "fx " + cls; d.innerHTML = html;
  d.style.left = x + "px"; d.style.top = y + "px"; if (color) d.style.setProperty("--c", color);
  fxLayer().appendChild(d);
  setTimeout(() => d.remove(), ms || 1400);
  return d;
}
function fxBurst(x, y, color, n) {               // a small spray of sparks
  if (FX_CALM.matches) return;
  for (let i = 0; i < n; i++) {
    const a = Math.random() * Math.PI * 2, r = 40 + Math.random() * 70;
    const d = fxBit("spark", "", x, y, color, 900);
    d.style.setProperty("--dx", Math.cos(a) * r + "px"); d.style.setProperty("--dy", Math.sin(a) * r + "px");
    d.style.animationDelay = Math.random() * 80 + "ms";
  }
}
function fxRestart(el, cls) { if (!el) return; el.classList.remove(cls); void el.offsetWidth; el.classList.add(cls); }

// called by karaoke.js each time a note is judged for a singer
function fxNote(g, hit, pts, streak, h, cnt) {
  const ref = typeof cardRefs !== "undefined" && cardRefs.get(g);
  const card = ref && ref.pts && ref.pts.closest(".sg");
  if (!hit) {
    if (streak === 0 && g.fxRun >= 5 && card) fxRestart(card, "fx-shake");
    g.fxRun = 0; return;
  }
  g.fxRun = streak;
  if (ref && ref.pts) {
    const p = fxAt(ref.pts);
    fxBit("plus", "+" + pts, p.x, p.y - 6, g.color, 1000);
    fxRestart(card && card.querySelector(".dot"), "fx-pulse");
  }
  const now = performance.now();
  if (cnt > 0 && h === cnt && streak >= 3 && now - (fxLastWord.get(g) || 0) > 2500) {
    fxLastWord.set(g, now);
    const p = ref && ref.pts ? fxAt(ref.pts) : { x: 120, y: 60 };
    fxBit("word", typeof lookWords === "function" ? lookWords().perfect : "Perfect!", p.x, p.y - 34, g.color, 1100);
  }
  if (FX_MILESTONES.includes(streak)) {
    const st = fxView();
    const w = typeof lookWords === "function" ? lookWords() : { m5: "Nice streak!", m10: "Unstoppable!", m20: "On fire!" };
    const big = streak >= 20 ? w.m20 : streak >= 10 ? w.m10 : w.m5;
    fxBit("mile", `<b>×${streak}</b><span>${big}</span>`, st.width / 2, st.height * 0.32, g.color, 1700);
    fxBurst(st.width / 2, st.height * 0.32, g.color, streak >= 20 ? 28 : 16);
    if (card) fxRestart(card, "fx-glow");
  }
}

// the number on a singer's card eases up to the real score instead of jumping
function fxCount(g, real) {
  if (FX_CALM.matches) return real.toLocaleString();
  const cur = fxShown.get(g) || 0;
  const next = real < cur ? real : cur + Math.max(1, Math.ceil((real - cur) * 0.18));
  fxShown.set(g, Math.min(next, real));
  return Math.min(next, real).toLocaleString();
}

// results: a grade stamp, rows that slide in, a score that counts up, confetti for the winner or a best yet
function fxGrade(acc) {
  if (acc == null || isNaN(acc)) return null;
  const a = acc * 100;
  return a >= 90 ? ["S", "Superstar"] : a >= 78 ? ["A", "Great singing"] : a >= 62 ? ["B", "Nicely done"] : a >= 45 ? ["C", "Getting there"] : ["D", "Warm-up round"];
}
function fxResults(res) {
  const box = $("#res"); if (!box) return;
  box.querySelectorAll(".rc").forEach((rc, i) => {
    rc.style.animationDelay = (120 + i * 140) + "ms"; rc.classList.add("fx-in");
    const r = res.rows[i], gr = r && fxGrade(r.st.accuracy);
    if (gr) {
      const s = document.createElement("span");
      s.className = "fx-grade g" + gr[0]; s.title = gr[1]; s.textContent = gr[0];
      s.style.animationDelay = (380 + i * 140) + "ms";
      s.setAttribute("aria-label", `Grade ${gr[0]}: ${gr[1]}`);
      const hd = rc.querySelector(".hd"); hd && hd.insertBefore(s, hd.firstChild);
    }
    const sp = [...rc.querySelectorAll(".st span")].find(x => /^Score\b/.test(x.textContent.trim())), sc = sp && sp.querySelector("b");
    if (sc && r && !FX_CALM.matches) {
      const end = r.pts, t0 = performance.now() + 300 + i * 140, dur = 900;
      const step = now => { const k = Math.max(0, Math.min(1, (now - t0) / dur)); sc.textContent = Math.round(end * (1 - Math.pow(1 - k, 3))).toLocaleString(); if (k < 1) requestAnimationFrame(step); };
      requestAnimationFrame(step);
    }
  });
  const win = res.rows[0];
  if (win && (res.rows.length > 1 || win.bestYet) && !FX_CALM.matches) fxConfetti(res.rows.map(r => r.color));
}
function fxConfetti(colors) {
  const st = fxView();
  for (let i = 0; i < 70; i++) {
    const d = fxBit("conf", "", Math.random() * st.width, -12, colors[i % colors.length], 2600);
    d.style.setProperty("--dx", (Math.random() - .5) * 160 + "px");
    d.style.setProperty("--rot", (Math.random() * 720 - 360) + "deg");
    d.style.animationDelay = Math.random() * 500 + "ms";
    d.style.animationDuration = 1500 + Math.random() * 900 + "ms";
  }
}

// Karaoke's look, shared by the Karaoke page (in Arkstead) and the TV page (/k/av/stage.js):
//  * four themes: Calm, Neon night (the default), Stage lights, Arcade. Each sets colours, its backdrop and its words
//    ("Perfect!" / "Bravo!" / "PERFECT"; "Unstoppable!" / "Electric!" / "Standing ovation!" / "COMBO!").
//  * stage characters: the karaoke characters run across, peek in from the sides and hop, and jump in when someone
//    hits a streak, a Perfect!, three stars, or the crowd goes wild. On or off for each theme.
//  * the visualizer's drawing (bars in the theme's colours) from any list of band levels 0..1.
//  * small scoring sounds made on the spot with Web Audio (nothing downloaded), only when switched on.
// With "Reduce motion" on: no moving backdrop, no characters running about, the visualizer stands still.
// Plain DOM and CSS. Uses Avatars (avatars.js) for the characters.
(function () {
  "use strict";
  const CALM = matchMedia("(prefers-reduced-motion: reduce)");
  const THEMES = {
    calm:   { name: "Calm", hi: "#ffd166", hi2: "#5aa9ff", chars: false,
              words: { perfect: "Perfect!", m5: "Nice streak!", m10: "Unstoppable!", m20: "On fire!", stars: "Three stars!", wild: "The crowd goes wild!" },
              about: "Arkstead's quiet look. Small effects; the call-out only at ×5, ×10, ×20." },
    neon:   { name: "Neon night", hi: "#ff4fd8", hi2: "#36f1ff", chars: true,
              words: { perfect: "Perfect!", m5: "Glowing!", m10: "Electric!", m20: "Supercharged!", stars: "Lit!", wild: "The crowd goes wild!" },
              about: "The default. Glowing tubes on black and a moving grid floor." },
    stage:  { name: "Stage lights", hi: "#ffcf4d", hi2: "#ff7a59", chars: true,
              words: { perfect: "Bravo!", m5: "Encore!", m10: "Standing ovation!", m20: "Showstopper!", stars: "Bravo!", wild: "Standing ovation!" },
              about: "A warm stage: spotlights sweep, the sung words turn gold, characters jump in on your streaks." },
    arcade: { name: "Arcade", hi: "#7dff6b", hi2: "#ffd23d", chars: true,
              words: { perfect: "PERFECT", m5: "COMBO!", m10: "COMBO!", m20: "MEGA COMBO!", stars: "BONUS!", wild: "NEW HIGH SCORE" },
              about: "Chunky blocks and scanlines. Loud on purpose: party mode." },
  };
  const ORDER = ["neon", "stage", "arcade", "calm"];
  const BGS = { auto: "Auto", theme: "Theme scene", cover: "Album cover", viz: "Visualizer", video: "Music video", plain: "Plain" };
  const BG_ABOUT = { auto: "Music video if you have one, else album cover", theme: "The theme's own backdrop", cover: "Blurred cover plus a small sharp one",
                     viz: "Moves with the music", video: "Your own video file of the song", plain: "Black, easiest to read" };
  const th = id => THEMES[id] || THEMES.neon;

  const css = `
  .stg-neon-sky,.stg-neon-grid,.stg-stage-sky,.stg-stage-curtain,.stg-beam,.stg-arcade-sky,.stg-scan,.stg-calm-sky,.stg-cover-bg,.stg-cover,
  .stg-video,.stg-viz,.stg-veil,.stg-crit{position:absolute}
  .stg-neon-sky{inset:0;background:radial-gradient(ellipse at 50% 30%,#2a0845 0%,#0a0014 62%)}
  .stg-neon-grid{left:-20%;right:-20%;bottom:-40px;height:42%;transform:perspective(320px) rotateX(58deg);opacity:.5;
    background-image:linear-gradient(rgba(255,79,216,.55) 2px,transparent 2px),linear-gradient(90deg,rgba(54,241,255,.45) 2px,transparent 2px);
    background-size:60px 40px;animation:stgGrid 1.2s linear infinite}
  .stg-stage-sky{inset:0;background:linear-gradient(180deg,#3a0a10 0%,#16040a 72%)}
  .stg-stage-curtain{inset:0;background:repeating-linear-gradient(90deg,rgba(0,0,0,.25) 0 18px,rgba(255,255,255,.02) 18px 36px);opacity:.6}
  .stg-beam{top:-40px;width:34%;height:130%;transform-origin:50% 0;background:linear-gradient(180deg,rgba(255,240,200,.3),transparent 80%);
    clip-path:polygon(45% 0,55% 0,100% 100%,0 100%);animation:stgSweep 6s ease-in-out infinite}
  .stg-beam.r{animation-duration:7s;animation-delay:-2s;background:linear-gradient(180deg,rgba(255,220,170,.24),transparent 80%)}
  .stg-arcade-sky{inset:0;background:#050a05}
  .stg-scan{inset:0;background:repeating-linear-gradient(0deg,rgba(0,0,0,.35) 0 2px,transparent 2px 4px);z-index:5}
  .stg-calm-sky{inset:0;background:radial-gradient(120% 90% at 50% 110%,rgba(255,209,102,.12),transparent 60%),#07080c}
  .stg-cover-bg{inset:-40px;background-size:cover;background-position:center;filter:blur(28px) brightness(.45) saturate(.95)}
  .stg-cover{right:16px;top:16px;width:min(18vmin,150px);aspect-ratio:1;border-radius:10px;background-size:cover;background-position:center;
    box-shadow:0 8px 30px rgba(0,0,0,.6)}
  .stg-video{inset:0;width:100%;height:100%;object-fit:cover;filter:brightness(.4) saturate(.85)}
  .stg-viz{inset:0;width:100%;height:100%}
  .stg-veil{inset:0;background:radial-gradient(ellipse at 50% 45%,rgba(0,0,0,.45),rgba(0,0,0,.15) 70%)}
  .stg-crit{left:0;top:0;pointer-events:none;z-index:6;will-change:transform}
  .stg-crit .bub{position:absolute;left:50%;bottom:100%;transform:translateX(-50%);white-space:nowrap;padding:4px 10px;border-radius:12px;
    background:var(--hi,#ffd166);color:#140b00;font:900 13px/1.2 system-ui;margin-bottom:2px}
  .stg-run{animation:stgRun var(--d,9s) linear forwards}
  .stg-run.back{animation-name:stgRunBack}
  .stg-peekL{animation:stgPeekL 3.6s ease-in-out forwards}
  .stg-peekR{animation:stgPeekR 3.6s ease-in-out forwards}
  .stg-hop>span{animation:stgHop .9s cubic-bezier(.3,0,.4,1) 3}
  .stg-jump{animation:stgJump 2.2s cubic-bezier(.2,1.2,.4,1) forwards}
  @keyframes stgGrid{from{background-position:0 0}to{background-position:0 40px}}
  @keyframes stgSweep{0%,100%{transform:rotate(-16deg)}50%{transform:rotate(16deg)}}
  @keyframes stgRun{from{transform:translateX(-120px)}to{transform:translateX(calc(var(--w) + 40px))}}
  @keyframes stgRunBack{from{transform:translateX(calc(var(--w) + 40px)) scaleX(-1)}to{transform:translateX(-120px) scaleX(-1)}}
  @keyframes stgPeekL{0%{transform:translateX(-110%)}25%,70%{transform:translateX(-25%) rotate(8deg)}100%{transform:translateX(-110%)}}
  @keyframes stgPeekR{0%{transform:translateX(calc(var(--w) + 10%))}25%,70%{transform:translateX(calc(var(--w) - 75%)) rotate(-8deg)}100%{transform:translateX(calc(var(--w) + 10%))}}
  @keyframes stgHop{0%,100%{transform:translateY(0) scaleY(1)}12%{transform:scaleY(.85)}45%{transform:translateY(-55%) scaleY(1.05)}}
  @keyframes stgJump{0%{transform:translateY(120%) scale(.6)}25%{transform:translateY(-12%) scale(1.08)}35%,75%{transform:translateY(0) scale(1)}100%{transform:translateY(130%) scale(.8)}}
  @media (prefers-reduced-motion: reduce){.stg-neon-grid,.stg-beam{animation:none}.stg-crit{display:none}}`;
  function addCss() { if (document.getElementById("stgCss")) return; const s = document.createElement("style"); s.id = "stgCss"; s.textContent = css; document.head.appendChild(s); }

  // the theme's backdrop into box (emptied first)
  function scene(box, theme) {
    addCss(); box.textContent = "";
    const add = cls => { const d = document.createElement("div"); d.className = cls; box.appendChild(d); return d; };
    if (theme === "neon") { add("stg-neon-sky"); add("stg-neon-grid"); }
    else if (theme === "stage") { add("stg-stage-sky"); add("stg-stage-curtain"); add("stg-beam").style.left = "14%"; const r = add("stg-beam r"); r.style.right = "14%"; }
    else if (theme === "arcade") { add("stg-arcade-sky"); add("stg-scan"); }
    else add("stg-calm-sky");
  }

  // ---------------------------------------------------------------- stage characters
  // layer: an element over the stage (position absolute, inset 0). base: where the pictures are ("av/" or "/k/av/").
  function Critters(layer, base, opts) {
    addCss();
    opts = opts || {};
    let on = false, t = null, size = opts.size || 64, last = 0;
    const W = () => layer.clientWidth, H = () => layer.clientHeight;
    const pick = () => { const c = Avatars.CHARS[Math.floor(Math.random() * Avatars.CHARS.length)].id; return { c, hue: 0, acc: [] }; };
    function make(av, px, cls, x, y, ms, bubble) {
      const d = document.createElement("div"); d.className = "stg-crit " + cls;
      d.style.setProperty("--w", W() + "px");
      if (x != null) d.style.left = x + "px";
      d.style.top = y + "px";
      const a = Avatars.el(base, av, px); d.appendChild(a);
      if (bubble) { const b = document.createElement("span"); b.className = "bub"; b.textContent = bubble; d.appendChild(b); }
      layer.appendChild(d); setTimeout(() => d.remove(), ms);
      return { d, a };
    }
    const floor = px => H() - px - (opts.floor || 6);
    function idle() {
      if (!on) return;
      if (!CALM.matches && document.visibilityState !== "hidden" && performance.now() - last > 4000) {
        const k = Math.random(), av = pick();
        if (k < 0.4) { const back = Math.random() < 0.5, m = make(av, size * 0.85, "stg-run" + (back ? " back" : ""), 0, floor(size * 0.85), 9500); m.d.style.setProperty("--d", (7 + Math.random() * 4) + "s"); Avatars.act(m.a, "dance"); }
        else if (k < 0.7) { const right = Math.random() < 0.5; make(av, size, right ? "stg-peekR" : "stg-peekL", 0, H() * (0.35 + Math.random() * 0.3), 3800); }
        else { const m = make(av, size * 0.8, "stg-hop", W() * (0.08 + Math.random() * 0.84), floor(size * 0.8), 3000); Avatars.act(m.a, "cheer"); }
      }
      t = setTimeout(idle, 7000 + Math.random() * 7000);
    }
    return {
      start() { if (on) return; on = true; clearTimeout(t); t = setTimeout(idle, 1500); },
      stop() { on = false; clearTimeout(t); layer.querySelectorAll(".stg-crit").forEach(x => x.remove()); },
      get on() { return on; },
      // something happened: a character jumps in from the bottom with a word (and the singer's own character if given)
      react(word, av, color) {
        if (!on || CALM.matches) return;
        last = performance.now();
        const px = size * 1.25, x = W() * (0.1 + Math.random() * 0.75);
        const m = make(av || pick(), px, "stg-jump", x, floor(px), 2300, word);
        if (color) m.d.querySelector(".bub").style.background = color;
        Avatars.act(m.a, "cheer");
      },
      party(n) {                   // the crowd went wild: a few run across together
        if (!on || CALM.matches) return;
        last = performance.now();
        for (let i = 0; i < (n || 4); i++) setTimeout(() => { const m = make(pick(), size * 0.8, "stg-run", 0, floor(size * 0.8), 7000); m.d.style.setProperty("--d", "5.5s"); Avatars.act(m.a, "dance"); }, i * 380);
      },
    };
  }

  // ---------------------------------------------------------------- the visualizer's drawing
  // bands: levels 0..1 (low to high). Bars rise from the bottom, mirrored faintly, in the theme's two colours.
  function drawViz(cv, bands, theme) {
    const dpr = Math.min(2, devicePixelRatio || 1), w = cv.clientWidth, h = cv.clientHeight;
    if (!w || !h) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const c = cv.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, w, h);
    const t = th(theme), n = bands.length, gap = Math.max(2, w / n * 0.25), bw = w / n - gap;
    const g = c.createLinearGradient(0, h, 0, h * 0.35); g.addColorStop(0, t.hi); g.addColorStop(1, t.hi2);
    c.fillStyle = g; c.globalAlpha = 0.55;
    for (let i = 0; i < n; i++) { const v = Math.max(0.02, Math.min(1, bands[i])), bh = v * h * 0.55; c.fillRect(i * (bw + gap) + gap / 2, h - bh, bw, bh); }
    c.globalAlpha = 0.12;
    for (let i = 0; i < n; i++) { const v = Math.max(0.02, Math.min(1, bands[i])), bh = v * h * 0.25; c.fillRect(i * (bw + gap) + gap / 2, 0, bw, bh); }
    c.globalAlpha = 1;
  }
  // band levels from a slice of samples (a quick FFT of 1024 samples, grouped into n bands on a log scale)
  function bandsOf(x, n) {
    const N = 1024, re = new Float32Array(N), im = new Float32Array(N);
    for (let i = 0; i < N; i++) re[i] = (x[i] || 0) * (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (N - 1)));
    for (let i = 1, j = 0; i < N; i++) { let b = N >> 1; for (; j & b; b >>= 1) j ^= b; j ^= b; if (i < j) { [re[i], re[j]] = [re[j], re[i]]; } }
    for (let len = 2; len <= N; len <<= 1) {
      const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang);
      for (let i = 0; i < N; i += len) { let cr = 1, ci = 0;
        for (let k = 0; k < len / 2; k++) { const a = i + k, b = a + len / 2, tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
          re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti; const nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr; } }
    }
    const out = new Array(n).fill(0), lo = 2, hi = N / 2;
    for (let b = 0; b < n; b++) {
      const a = Math.floor(lo * Math.pow(hi / lo, b / n)), z = Math.max(a + 1, Math.floor(lo * Math.pow(hi / lo, (b + 1) / n)));
      let s = 0; for (let k = a; k < z; k++) s = Math.max(s, Math.hypot(re[k], im[k]));
      out[b] = Math.min(1, Math.log10(1 + s * 2) / 1.6);
    }
    return out;
  }

  // ---------------------------------------------------------------- scoring sounds (off unless switched on)
  let ac = null;
  function beep(notes, opts) {
    opts = opts || {};
    try {
      ac = ac || new (window.AudioContext || window.webkitAudioContext)();
      if (ac.state === "suspended") ac.resume();
      const t0 = ac.currentTime + 0.01, vol = opts.vol || 0.08;
      notes.forEach((f, i) => {
        const o = ac.createOscillator(), g = ac.createGain(), t = t0 + i * (opts.step || 0.09);
        o.type = opts.wave || "triangle"; o.frequency.value = f;
        g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(vol, t + 0.01); g.gain.exponentialRampToValueAtTime(0.0008, t + (opts.len || 0.25));
        o.connect(g).connect(ac.destination); o.start(t); o.stop(t + (opts.len || 0.25) + 0.05);
      });
    } catch (e) {}
  }
  const SOUNDS = {                               // a different voice for each theme, all short and quiet
    perfect: tid => beep(tid === "arcade" ? [988, 1319] : [784, 1175], { wave: tid === "arcade" ? "square" : "triangle", vol: tid === "arcade" ? 0.04 : 0.07, step: 0.07 }),
    streak: tid => beep(tid === "arcade" ? [523, 659, 784, 1047] : [523, 659, 784, 1047], { wave: tid === "arcade" ? "square" : "sine", vol: tid === "arcade" ? 0.04 : 0.08, step: 0.08 }),
    stars: tid => beep([1319, 1568, 2093], { wave: "sine", vol: 0.05, step: 0.06, len: 0.35 }),
    wild: tid => beep([392, 523, 659, 784, 1047, 1319], { wave: tid === "arcade" ? "square" : "triangle", vol: tid === "arcade" ? 0.035 : 0.07, step: 0.07, len: 0.4 }),
    grade: tid => beep([196, 392], { wave: "sine", vol: 0.12, step: 0.03, len: 0.5 }),
    cheer: tid => beep([880], { wave: "sine", vol: 0.04, len: 0.15 }),
  };

  window.Stage = { THEMES, ORDER, BGS, BG_ABOUT, theme: th, words: id => th(id).words, scene, Critters, drawViz, bandsOf, sound: (kind, theme) => SOUNDS[kind] && SOUNDS[kind](theme), CALM };
})();

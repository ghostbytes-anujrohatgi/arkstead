// Karaoke avatars: seven characters a singer (or someone cheering) picks, with a colour shift and things to wear.
// Used by the karaoke page, the guests' phone page and the TV page, so it's plain script with no dependencies.
//
//   Avatars.el(base, {c, hue, acc}, px)  -> an element: the character, with what it wears on its snap points
//   Avatars.CHARS, Avatars.ACC, Avatars.fits(c, a), Avatars.clean(av)
//
// Every character is drawn on a 1024 x 1024 square. Each has snap points (head top, ear, eye line, neck), each
// with a spot, a size and a tilt; each thing to wear knows its slot, which edge it hangs by, and whether it sits in
// front of the character or behind it (the cape). Things that clash with a character (a bow tie on the frog, who
// already has one) aren't offered. The character's own parts (arms, tail, ears) move inside its picture; the whole
// body's bob or hop is done here, on the box that holds the character and what it wears, so they move together.
"use strict";
(function () {
  const CHARS = [
    { id: "ghost", name: "Boo", move: "bob" }, { id: "frog", name: "Hop", move: "hop" }, { id: "cat", name: "Biscuit", move: "bob" },
    { id: "bunny", name: "Pip", move: "bob" }, { id: "octopus", name: "Ink", move: "bob" }, { id: "panda", name: "Mochi", move: "sway" },
    { id: "husky", name: "Husky", move: "bob" },
  ];
  // slot, the drawing's own box [x, y, w, h], anchor edge, size (times the slot's width), nudge down, layer
  const ACC = {
    crown: { name: "Crown", slot: "head", box: [41, 107, 942, 818], anchor: "bottom", size: 1.7, dy: 45 },
    partyhat: { name: "Party hat", slot: "head", box: [120, 27, 773, 979], anchor: "bottom", size: 1.6, dy: 45 },
    tophat: { name: "Top hat", slot: "head", box: [86, 131, 850, 775], anchor: "bottom", size: 1.7, dy: 50 },
    beanie: { name: "Beanie", slot: "head", box: [14, 17, 994, 989], anchor: "bottom", size: 1.45, dy: 75 },
    "flower-crown": { name: "Flowers", slot: "head", box: [7, 211, 1009, 606], anchor: "bottom", size: 1.5, dy: 40 },
    glasses: { name: "Star glasses", slot: "eyes", box: [15, 298, 994, 444], anchor: "center", size: 1, dy: 0 },
    "heart-glasses": { name: "Heart glasses", slot: "eyes", box: [9, 339, 1005, 396], anchor: "center", size: 1, dy: 0 },
    bow: { name: "Bow", slot: "ear", box: [-25, 86, 1074, 871], anchor: "center", size: 1.7, dy: 0 },
    "star-clip": { name: "Star clip", slot: "ear", box: [26, 158, 972, 731], anchor: "center", size: 0.85, dy: 0 },
    "bow-tie": { name: "Bow tie", slot: "neck", box: [18, 237, 987, 622], anchor: "center", size: 0.45, dy: 25,
      not: { frog: "already wears a bow tie", bunny: "already wears a bow", husky: "already wears a bandana" } },
    cape: { name: "Cape", slot: "neck", box: [18, 50, 985, 942], anchor: "top", size: 1.45, dy: -40, behind: true,
      not: { octopus: "tentacles all round, nowhere for a cape" } },
  };
  // x, y, width, tilt (degrees) of each snap point, per character
  const SNAP = {
    ghost: { head: [520, 70, 330, -6], ear: [720, 210, 230, 18], eyes: [520, 300, 470, 0], neck: [520, 560, 560, 0] },
    frog: { head: [500, 45, 240, 0], ear: [735, 140, 200, 15], eyes: [497, 150, 560, 0], neck: [500, 470, 520, 0] },
    cat: { head: [510, 60, 250, -4], ear: [700, 90, 200, 18], eyes: [510, 330, 400, 0], neck: [512, 560, 460, 0] },
    bunny: { head: [470, 250, 230, -8], ear: [640, 90, 190, 20], eyes: [470, 420, 380, -4], neck: [450, 640, 430, 0] },
    octopus: { head: [507, 130, 280, 0], ear: [690, 240, 200, 15], eyes: [508, 390, 440, 0], neck: [507, 600, 560, 0] },
    panda: { head: [600, 85, 260, 4], ear: [790, 90, 200, 20], eyes: [575, 355, 430, 0], neck: [560, 620, 480, 0] },
    husky: { head: [486, 110, 250, 0], ear: [700, 150, 190, 18], eyes: [494, 330, 400, 0], neck: [510, 560, 470, 0] },
  };
  // Parts that move inside a character's own picture (measured from its SVG, in the 1024 box). What's worn on
  // those spots goes in a layer that moves the same way, so a hat stays on a tilting head.
  const MOTION = {
    cat: [{ slots: ["head", "eyes", "ear"], anim: "arkAvTilt5 1.6s ease-in-out infinite", o: [513, 569] }],
    husky: [{ slots: ["ear"], anim: "arkAvTilt5 2.5s ease-in-out infinite", o: [494, 277] }],
    bunny: [{ slots: ["ear"], anim: "arkAvFlop 1.8s ease-in-out .3s infinite reverse", o: [676, 319] }],
    octopus: [{ slots: ["head", "ear"], anim: "arkAvRiseHd 2s ease-in-out infinite" }, { slots: ["eyes"], anim: "arkAvRiseFc 2s ease-in-out infinite" }],
  };
  const HUES = [0, 40, 90, 150, 210, 300];
  const MAX_WEAR = 3;
  const byId = Object.fromEntries(CHARS.map(c => [c.id, c]));
  const fits = (c, a) => !!(ACC[a] && SNAP[c] && !(ACC[a].not && ACC[a].not[c]));
  const whyNot = (c, a) => (ACC[a] && ACC[a].not && ACC[a].not[c]) || "";

  // keep only what makes sense: a known character, a hue, and at most one thing per slot that suits it
  function clean(av, fallback) {
    av = av && typeof av === "object" ? av : {};
    const c = byId[av.c] ? av.c : (fallback || "ghost");
    const hue = ((Math.round(+av.hue || 0) % 360) + 360) % 360;
    const seen = new Set(), acc = [];
    (Array.isArray(av.acc) ? av.acc : []).forEach(a => {
      if (!fits(c, a) || seen.has(ACC[a].slot) || acc.length >= MAX_WEAR) return;
      seen.add(ACC[a].slot); acc.push(a);
    });
    return { c, hue, acc };
  }
  // put on a thing to wear (replacing what's in the same slot), or take it off
  function toggle(av, a) {
    av = clean(av);
    if (av.acc.includes(a)) return Object.assign(av, { acc: av.acc.filter(x => x !== a) });
    if (!fits(av.c, a)) return av;
    return clean(Object.assign(av, { acc: av.acc.filter(x => ACC[x].slot !== ACC[a].slot).concat(a) }));
  }

  let styled = false;
  function style() {
    if (styled) return; styled = true;
    const s = document.createElement("style");
    s.textContent = `.ark-av{position:relative;width:var(--avs,48px);height:var(--avs,48px);flex:0 0 auto;display:inline-block}
.ark-av-b{position:absolute;inset:0;transform-origin:50% 100%}
.ark-av img{position:absolute;display:block;max-width:none;pointer-events:none;user-select:none;-webkit-user-drag:none}
.ark-av .ch{left:0;top:0;width:100%;height:100%}
.ark-av-m{position:absolute;inset:0}
.ark-av-b.bob{animation:arkAvBob 2.2s ease-in-out infinite}.ark-av-b.hop{animation:arkAvHop 1.1s cubic-bezier(.3,0,.4,1) infinite}.ark-av-b.sway{animation:arkAvSway 2s ease-in-out infinite}
.ark-av.dance .ark-av-b{animation:arkAvDance .5s ease-in-out 6}.ark-av.cheer .ark-av-b{animation:arkAvCheer .45s cubic-bezier(.3,0,.4,1) 4}
.ark-av.still .ark-av-b{animation:none}
@keyframes arkAvBob{0%,100%{transform:translateY(0)}50%{transform:translateY(-3%)}}
@keyframes arkAvHop{0%,100%{transform:translateY(0) scaleY(1)}10%{transform:translateY(0) scale(1.06,.9)}45%{transform:translateY(-9%) scale(.97,1.04)}80%{transform:translateY(0)}}
@keyframes arkAvSway{0%,100%{transform:rotate(-4deg)}50%{transform:rotate(4deg)}}
@keyframes arkAvDance{0%,100%{transform:rotate(-12deg) translateY(0)}25%{transform:rotate(10deg) translateY(-14%) scaleX(-1)}50%{transform:rotate(12deg) translateY(0) scaleX(-1)}75%{transform:rotate(-10deg) translateY(-14%)}}
@keyframes arkAvCheer{0%,100%{transform:translateY(0) scale(1)}15%{transform:translateY(0) scale(1.08,.9)}50%{transform:translateY(-22%) scale(.96,1.06)}}
@keyframes arkAvTilt5{0%,100%{transform:rotate(-5deg)}50%{transform:rotate(5deg)}}
@keyframes arkAvFlop{0%,100%{transform:rotate(0)}50%{transform:rotate(-12deg)}}
@keyframes arkAvRiseHd{0%,100%{transform:translateY(0)}50%{transform:translateY(-1.5%)}}
@keyframes arkAvRiseFc{0%,100%{transform:translateY(0)}50%{transform:translateY(-.43%)}}
@media (prefers-reduced-motion:reduce){.ark-av-m,.ark-av-b,.ark-av.dance .ark-av-b,.ark-av.cheer .ark-av-b{animation:none!important}}`;
    document.head.appendChild(s);
  }
  const pc = v => (v / 10.24).toFixed(2) + "%";
  // Inside Karaoke's own walled-off frame nothing can be fetched: the page lists the pictures in <template id="avArt">
  // and Arkstead builds them into the page as data. Elsewhere (the guest phone and TV pages) they come from base.
  let art = null;
  const url = (base, name) => {
    if (art == null) { art = {}; const t = document.getElementById("avArt"); if (t) t.content.querySelectorAll("img[data-k]").forEach(i => art[i.dataset.k] = i.getAttribute("src")); }
    return art[name] || base + name + ".svg";
  };
  // one thing to wear, placed on its snap point: its picture is the whole 1024 square, scaled so its own box lands
  // where the slot says, turned by the slot's tilt around the snap point
  function wear(base, c, a) {
    const A = ACC[a], [x, y0, w0, r] = SNAP[c][A.slot];
    const w = w0 * A.size, y = y0 + A.dy, [bx, by, bw, bh] = A.box, k = w / bw;
    const ax = bx + bw / 2, ay = A.anchor === "bottom" ? by + bh : A.anchor === "top" ? by : by + bh / 2;
    const left = x - ax * k, top = y - ay * k, size = 1024 * k;
    const im = document.createElement("img");
    im.src = url(base, "acc-" + a); im.alt = ""; im.draggable = false; retry(im);
    Object.assign(im.style, { left: pc(left), top: pc(top), width: pc(size), height: pc(size) });
    if (r) { im.style.transformOrigin = `${((x - left) / size * 100).toFixed(2)}% ${((y - top) / size * 100).toFixed(2)}%`; im.style.transform = `rotate(${r}deg)`; }
    return im;
  }
  // a picture that didn't arrive (a phone on busy Wi-Fi) is asked for once more
  function retry(im) { im.addEventListener("error", function again() { im.removeEventListener("error", again); if (/^data:/.test(im.src)) return; const u = im.src; setTimeout(() => { im.src = u + (u.includes("?") ? "&" : "?") + "r=1"; }, 400); }); }
  function el(base, av, px, label) {
    style();
    av = clean(av);
    const box = document.createElement("span"); box.className = "ark-av";
    if (px) box.style.setProperty("--avs", typeof px === "number" ? px + "px" : px);
    if (label) { box.setAttribute("role", "img"); box.setAttribute("aria-label", label); } else box.setAttribute("aria-hidden", "true");
    const b = document.createElement("span"); b.className = "ark-av-b " + byId[av.c].move;
    av.acc.filter(a => ACC[a].behind).forEach(a => b.appendChild(wear(base, av.c, a)));
    const ch = document.createElement("img"); ch.className = "ch"; ch.alt = ""; ch.draggable = false; ch.src = url(base, av.c); retry(ch);
    if (av.hue) ch.style.filter = `hue-rotate(${av.hue}deg)`;
    b.appendChild(ch);
    const layers = (MOTION[av.c] || []).map(m => {
      const l = document.createElement("span"); l.className = "ark-av-m"; l.style.animation = m.anim;
      if (m.o) l.style.transformOrigin = `${pc(m.o[0])} ${pc(m.o[1])}`;
      return { m, l };
    });
    av.acc.filter(a => !ACC[a].behind).forEach(a => {
      const hit = layers.find(x => x.m.slots.includes(ACC[a].slot));
      (hit ? hit.l : b).appendChild(wear(base, av.c, a));
    });
    layers.forEach(x => { if (x.l.childNodes.length) b.appendChild(x.l); });
    // the picture's own motion starts when it has loaded: start the layers again then, so they move in step
    if (layers.length) ch.addEventListener("load", () => layers.forEach(x => { x.l.style.animation = "none"; void x.l.offsetWidth; x.l.style.animation = x.m.anim; }), { once: true });
    box.appendChild(b);
    return box;
  }
  // make an avatar do something for a moment: "dance" or "cheer"
  function act(box, what) {
    if (!box) return;
    box.classList.remove("dance", "cheer"); void box.offsetWidth; box.classList.add(what);
    clearTimeout(box._actT); box._actT = setTimeout(() => box.classList.remove(what), what === "dance" ? 3100 : 1900);
  }
  window.Avatars = { url, CHARS, ACC, SNAP, HUES, MAX_WEAR, fits, whyNot, clean, toggle, el, act };
})();

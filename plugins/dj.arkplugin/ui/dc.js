// A small renderer for the DJ console's design components (the design canvas format): a template with
// {{ path }} bindings, <sc-if value>, <sc-for list as>, and onClick/onInput/onPointer… handlers, plus a logic class
// (DCLogic) whose renderVals() returns the values. setState() re-renders, and the new tree is merged into the old
// one so canvases, focus and scroll positions survive. No eval: bindings are plain paths.
(function () {
  "use strict";
  const BIND = /\{\{\s*([A-Za-z_$][\w$.]*)\s*\}\}/g, ONE = /^\{\{\s*([A-Za-z_$][\w$.]*)\s*\}\}$/;
  function look(scope, path) {
    const parts = path.split(".");
    let v;
    for (let s = scope; s; s = s.__up) if (Object.prototype.hasOwnProperty.call(s, parts[0])) { v = s[parts[0]]; break; }
    for (let i = 1; i < parts.length && v != null; i++) v = v[parts[i]];
    return v;
  }
  const text = (str, scope) => str.replace(BIND, (_, p) => { const v = look(scope, p); return v == null || v === false ? "" : String(v); });
  const kid = (scope, o) => Object.assign(Object.create(null), o, { __up: scope });

  function build(node, scope, out) {
    if (node.nodeType === 3) { const t = node.data; out.push(document.createTextNode(t.includes("{{") ? text(t, scope) : t)); return; }
    if (node.nodeType !== 1) return;
    const tag = node.localName;
    if (tag === "sc-if") { const m = ONE.exec(node.getAttribute("value") || ""); if (m && look(scope, m[1])) for (const c of node.childNodes) build(c, scope, out); return; }
    if (tag === "sc-for") {
      const m = ONE.exec(node.getAttribute("list") || ""), as = node.getAttribute("as") || "item", list = m ? look(scope, m[1]) : null;
      if (Array.isArray(list)) list.forEach((item, i) => { const s = kid(scope, { [as]: item, $index: i }); for (const c of node.childNodes) build(c, s, out); });
      return;
    }
    const el = document.createElement(tag), ev = {};
    for (const a of node.attributes) {
      const n = a.name;
      if (n.startsWith("hint-")) continue;
      if (/^on[a-z]/.test(n)) { const m = ONE.exec(a.value); const f = m && look(scope, m[1]); if (typeof f === "function") ev[n.slice(2)] = f; continue; }
      el.setAttribute(n, a.value.includes("{{") ? text(a.value, scope) : a.value);
    }
    el.__ev = ev;
    const kids = [];
    for (const c of node.childNodes) build(c, scope, kids);
    for (const k of kids) el.appendChild(k);
    out.push(el);
  }

  const EVN = { click: "onclick", input: "oninput", pointerdown: "onpointerdown", pointerup: "onpointerup", pointermove: "onpointermove", pointerleave: "onpointerleave", pointercancel: "onpointercancel", change: "onchange" };
  function wire(el, ev) {
    const was = el.__evNames || [];
    for (const n of was) if (!ev[n]) el[EVN[n] || "on" + n] = null;
    for (const n in ev) el[EVN[n] || "on" + n] = ev[n];
    el.__evNames = Object.keys(ev);
  }
  function morphNode(old, nw) {
    if (old.nodeType === 3) { if (old.data !== nw.data) old.data = nw.data; return; }
    for (const a of [...old.attributes]) if (!nw.hasAttribute(a.name) && !a.name.startsWith("data-live")) old.removeAttribute(a.name);
    for (const a of nw.attributes) if (old.getAttribute(a.name) !== a.value) old.setAttribute(a.name, a.value);
    if ((old.localName === "input" || old.localName === "textarea") && document.activeElement !== old && nw.hasAttribute("value")) old.value = nw.getAttribute("value");
    wire(old, nw.__ev || {});
    if (old.hasAttribute("data-keep")) return;            // its insides belong to the engine (a canvas, a search box)
    morphKids(old, [...nw.childNodes]);
  }
  function same(a, b) { return a.nodeType === b.nodeType && (a.nodeType !== 1 || a.localName === b.localName); }
  function morphKids(parent, nws) {
    let i = 0;
    for (; i < nws.length; i++) {
      const old = parent.childNodes[i], nw = nws[i];
      if (old && same(old, nw)) morphNode(old, nw);
      else { if (nw.nodeType === 1) wireDeep(nw); old ? parent.replaceChild(nw, old) : parent.appendChild(nw); }
    }
    while (parent.childNodes.length > nws.length) parent.removeChild(parent.lastChild);
  }
  function wireDeep(el) { wire(el, el.__ev || {}); for (const c of el.children) wireDeep(c); }

  class DCLogic {
    constructor(props) { this.props = props || {}; this.state = {}; }
    setState(o) { this.state = Object.assign({}, this.state, typeof o === "function" ? o(this.state) : o); this.__dc && this.__dc.schedule(); }
  }
  function mount(host, tplRoot, Component, props, after) {
    const c = new Component(props);
    let queued = false;
    const draw = () => {
      queued = false;
      const vals = c.renderVals(), out = [];
      for (const n of tplRoot.childNodes) build(n, vals, out);
      morphKids(host, out);
      if (after) after(c, vals);
    };
    c.__dc = { schedule: () => { if (!queued) { queued = true; requestAnimationFrame(draw); setTimeout(() => queued && draw(), 120); } }, now: draw };
    draw();
    return c;
  }
  window.DCLogic = DCLogic;
  window.dcMount = mount;
})();

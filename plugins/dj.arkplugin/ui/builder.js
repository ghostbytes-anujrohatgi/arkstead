// The DJ console: builder, your consoles, checks, Tidy, Look and live mode. From the DJ design session's DJBuilder
// board (canvas 65STY4D8F2fVx1yEVqYRcy, v1796513614-ec81), wired to the real decks through window.DJ (bind.js).
class Component extends DCLogic {
componentWillUnmount() { this.stopSway(); this.stopHold(); }
stopSway() { if (this._raf) cancelAnimationFrame(this._raf); this._raf = null; }
startSway() { this.stopSway(); const t0 = performance.now();
  const step = (t) => { const k = (t - t0) / 1000; this.setState({ lx: Math.sin(k * 0.9) * 0.9, ly: -0.75 + Math.cos(k * 0.6) * 0.25 }); this._raf = requestAnimationFrame(step); };
  this._raf = requestAnimationFrame(step); }
stopHold() { if (this._hold) clearInterval(this._hold); this._hold = null; }
renderVals() {
  const st = this.state || {}, self = this, P = this.props || {};
  const form = P.form || 'desktop', mode0 = P.mode || 'build', view = st.view || mode0;
  const TH = {
    night: { n: 'Night', lx: .7, ly: -.7, bg: '#0b1220', D: { A: '#5cc8ff', B: '#ffb36b', C: '#5fd39a', D: '#c3a2ff' }, lcd: '#9aa3b5', wb: 'hsl(226 30% 48%)', dark: 1, vars: '--amb-key-light-intensity:.125;--amb-fill-light-intensity:0;--amb-light-hue:226;--amb-light-saturation:34%;--dj-lume:hsl(16 100% 72%);--dj-label:hsl(226 34% 74%);--dj-ink:hsl(226 40% 92%)' },
    day: { n: 'Day', lx: -1, ly: -1, bg: '#e4e8ee', D: { A: '#1f8fd6', B: '#e0701f', C: '#1f9a5c', D: '#7b4fd0' }, lcd: '#1b1f27', wb: '#6d7686', dark: 0, vars: '--amb-key-light-intensity:.9;--amb-fill-light-intensity:.7;--amb-light-hue:234;--amb-light-saturation:15%;--dj-lume:hsl(16 92% 52%);--dj-label:hsl(234 12% 36%);--dj-ink:hsl(234 20% 14%)' },
    cyan: { n: 'Arkstead', lx: -.6, ly: -1, bg: '#0b1220', D: { A: '#5cc8ff', B: '#ffb36b', C: '#7ad6c8', D: '#ff8ad0' }, lcd: '#9aa3b5', wb: 'hsl(216 30% 46%)', dark: 1, vars: '--amb-key-light-intensity:.16;--amb-fill-light-intensity:.02;--amb-light-hue:216;--amb-light-saturation:42%;--dj-lume:#5cc8ff;--dj-label:hsl(216 34% 74%);--dj-ink:#eef3fa' },
    scifi: { n: 'Sci-Fi', lx: .08, ly: -.87, bg: '#081419', D: { A: '#5cc8ff', B: '#ffb36b', C: '#9be36b', D: '#ff7ac8' }, lcd: '#7fa39a', wb: 'hsl(198 30% 42%)', dark: 1, vars: '--amb-key-light-intensity:.2;--amb-fill-light-intensity:.055;--amb-light-hue:198;--amb-light-saturation:47%;--dj-lume:hsl(156 100% 58%);--dj-label:hsl(198 40% 72%);--dj-ink:hsl(198 50% 92%)' },
    teal: { n: 'Teal', lx: -.6, ly: -1, bg: '#3d6f7c', D: { A: '#8ff3ff', B: '#ffd27a', C: '#b6f59a', D: '#ffb0e0' }, lcd: '#24505b', wb: '#6fa3b0', dark: 1, vars: '--amb-key-light-intensity:.55;--amb-fill-light-intensity:.3;--amb-light-hue:190;--amb-light-saturation:25%;--dj-lume:#8ff3ff;--dj-label:#bfeef6;--dj-ink:#effdff' },
    walnut: { n: 'Walnut', lx: -.7, ly: -.9, bg: '#22160e', D: { A: '#ffb347', B: '#7fd1c7', C: '#e8d27a', D: '#ff8a7a' }, lcd: '#1a110b', wb: '#8a6a4a', dark: 1, vars: '--amb-key-light-intensity:.22;--amb-fill-light-intensity:.06;--amb-light-hue:30;--amb-light-saturation:40%;--dj-lume:#ffb347;--dj-label:hsl(35 30% 72%);--dj-ink:hsl(40 45% 93%)' },
    fun: { n: 'Fun', lx: .01, ly: -.98, bg: 'hsl(37 62% 50%)', D: { A: '#0b5fa5', B: '#b3340c', C: '#1f7a35', D: '#6a3fb5' }, lcd: '#fff3df', wb: '#d2ae86', dark: 0, vars: '--amb-key-light-intensity:.485;--amb-fill-light-intensity:.01;--amb-light-hue:37;--amb-light-saturation:90%;--dj-lume:hsl(29 100% 96%);--dj-label:hsl(0 15% 12%);--dj-ink:hsl(0 15% 7%)' }
  };
  const CAT = {
    wave: { n: 'Deck display', sn: 'Display', sub: 'waveform, BPM, key', g: 'Deck', s: [4, 1], m: [6, 2], l: [6, 3] },
    platter: { n: 'Jog wheel', sn: 'Jog', sub: 'scratch, nudge', g: 'Deck', s: [2, 2], m: [3, 3], l: [4, 4] },
    transport: { n: 'Transport', sn: 'Play', sub: 'cue, play, sync', g: 'Deck', s: [2, 1], m: [3, 1], l: [3, 2] },
    pads: { n: 'Pads', sn: 'Pads', sub: 'cues, loops, samples', g: 'Deck', s: [3, 1], m: [3, 2], l: [4, 2] },
    loop: { n: 'Loop and jump', sn: 'Loop', sub: 'auto-loop, beat jump', g: 'Deck', s: [2, 1], m: [3, 1], l: [3, 2] },
    tempo: { n: 'Tempo', sn: 'Tempo', sub: 'pitch fader', g: 'Deck', s: [1, 2], m: [1, 3], l: [1, 4] },
    eq: { n: 'EQ', sn: 'EQ', sub: 'knobs, kills', g: 'Mixer', s: [1, 2], m: [2, 3], l: [2, 4] },
    filter: { n: 'Filter', sn: 'Filter', sub: 'knob or XY pad', g: 'Mixer', s: [1, 2], m: [2, 2], l: [3, 3] },
    fader: { n: 'Channel fader', sn: 'Vol', sub: 'volume', g: 'Mixer', s: [1, 2], m: [1, 3], l: [1, 4] },
    meter: { n: 'Level meter', sn: 'Level', sub: 'deck or master', g: 'Mixer', s: [1, 2], m: [1, 3], l: [1, 4] },
    xfader: { n: 'Crossfader', sn: 'X-fade', sub: 'curve, reverse', g: 'Mixer', s: [3, 1], m: [4, 2], l: [6, 2] },
    levels: { n: 'Cue and levels', sn: 'Levels', sub: 'headphones, booth, master', g: 'Mixer', s: [2, 2], m: [3, 2], l: [4, 2] },
    fx: { n: 'FX unit', sn: 'FX', sub: 'insert or send', g: 'Mixer', s: [2, 1], m: [3, 2], l: [4, 2] },
    sampler: { n: 'Sampler', sn: 'Sampler', sub: 'named one-shots', g: 'Show', s: [3, 1], m: [3, 2], l: [4, 2] },
    mic: { n: 'Mic', sn: 'Mic', sub: 'talk over, ducking', g: 'Show', s: [1, 2], m: [2, 2], l: [3, 2] },
    autofade: { n: 'Auto-fade', sn: 'Fade', sub: 'to the next song you chose', g: 'Show', s: [2, 1], m: [3, 1], l: [3, 2] },
    recorder: { n: 'Recorder', sn: 'Rec', sub: 'record the set', g: 'Show', s: [2, 1], m: [3, 1], l: [3, 2] },
    clock: { n: 'Clock', sn: 'Clock', sub: 'set and track time left', g: 'Show', s: [2, 1], m: [3, 1], l: [4, 2] },
    now: { n: 'Now playing', sn: 'Now', sub: 'big title, time left', g: 'Show', s: [4, 1], m: [6, 2], l: [12, 2] },
    search: { n: 'Quick search', sn: 'Search', sub: 'whole archive', g: 'Library', s: [3, 1], m: [4, 1], l: [6, 1] },
    next: { n: 'Up next', sn: 'Next', sub: 'your list, fit marks', g: 'Library', s: [4, 2], m: [6, 3], l: [12, 3] }
  };
  const SHARED = ['xfader', 'levels', 'mic', 'autofade', 'recorder', 'clock', 'now', 'search', 'next', 'sampler'];
  const OPTS = {
    xfader: [['curve', 'Curve', [['smooth', 'Smooth'], ['sharp', 'Sharp cut'], ['scratch', 'Scratch']]], ['rev', 'Direction', [['n', 'Normal'], ['r', 'Reversed (hamster)']]]],
    eq: [['mode', 'Mode', [['eq', 'EQ'], ['iso', 'Isolator']]], ['kills', 'Kill buttons', [['off', 'Off'], ['on', 'On']]], ['swap', 'Bass swap button', [['off', 'Off'], ['on', 'On']]]],
    pads: [['mode', 'Mode', [['cue', 'Hot cues'], ['loop', 'Loops'], ['samp', 'Samples'], ['jump', 'Beat jump']]], ['count', 'Pads', [['8', '8'], ['4', '4'], ['16', '16']]], ['names', 'Labels', [['num', 'Numbers'], ['names', 'Names + colours']]]],
    sampler: [['count', 'Slots', [['4', '4'], ['8', '8']]]],
    fx: [['type', 'Effect', [['echo', 'Echo'], ['rev', 'Reverb'], ['flt', 'Filter'], ['flang', 'Flanger']]], ['route', 'Routing', [['ins', 'Insert on its deck'], ['send', 'Send from any deck']]]],
    platter: [['src', 'Source', [['int', 'Internal'], ['tc', 'Timecode vinyl']]], ['speed', 'Speed', [['33', '33'], ['45', '45']]]],
    wave: [['drops', 'Drop markers', [['on', 'On'], ['off', 'Off']]], ['needle', 'Needle-drop (tap to jump)', [['on', 'On'], ['off', 'Off']]]],
    now: [['text', 'Text', [['l', 'Large'], ['xl', 'Extra large']]], ['show', 'Shows', [['air', 'Loudest deck'], ['both', 'Both decks']]]],
    mic: [['duck', 'Ducks the music', [['12', '−12 dB'], ['6', '−6 dB'], ['off', 'Off']]], ['mode', 'Button', [['hold', 'Hold to talk'], ['latch', 'Tap on, tap off']]]],
    clock: [['show', 'Shows', [['all', 'Clock + set + track'], ['track', 'Track left'], ['clock', 'Clock']]], ['end', 'Set ends', [['2300', '23:00'], ['0000', '00:00'], ['0100', '01:00']]]],
    levels: [['lim', 'Limiter', [['on', 'On'], ['off', 'Off']]]],
    loop: [['len', 'Auto-loop', [['4', '4 beats'], ['8', '8 beats'], ['16', '16 beats']]], ['roll', 'Loop roll', [['off', 'Off'], ['on', 'On']]]],
    filter: [['style', 'Style', [['knob', 'Knob'], ['xy', 'XY pad']]]],
    autofade: [['len', 'Length', [['16', '16 beats'], ['8', '8 beats'], ['32', '32 beats'], ['10s', '10 seconds']]]],
    recorder: [['fmt', 'Format', [['wav', 'WAV'], ['flac', 'FLAC']]]],
    transport: [['keys', 'Keys', [['3', 'Cue · Play · Sync'], ['5', '+ Key lock · Slip']]]],
    fader: [['curve', 'Curve', [['lin', 'Linear'], ['fast', 'Fast']]]],
    tempo: [['range', 'Range', [['8', '±8%'], ['16', '±16%'], ['50', '±50%']]]],
    meter: [['src', 'Shows', [['deck', 'Its deck'], ['master', 'Master']]]]
  };
  const opt = (x, k) => (x.opt && x.opt[k] !== undefined) ? x.opt[k] : (OPTS[x.t] || []).filter(o => o[0] === k).map(o => o[2][0][0])[0];

  // Forms: live rows (LR) are what fits on the live screen. The builder shows the same rows, with a dashed line at the bottom.
  const H0 = { desktop: mode0 === 'build' ? 1100 : 900, ipad: 820, duo: 980, phone: 844 }[form];
  const F = { desktop: { w: 1440, cols: 12, LR: 11, rowH: 68, ggap: 10, barH: 50, liveFs: 15, h1: 24, tgap: 12, desk: 'flex', small: 'none', notPhone: 'flex', phoneOnly: 'none', paged: false, palCols: 2, cardCols: 4, flowD: 'grid', flowCols: 4, title: 'Build your console', backN: 'Consoles', liveN: 'Go live', screenN: 'this Mac', padB: '20px 26px 24px 334px', padO: '20px 26px 24px', padL: '12px', panelStyle: 'position:absolute;left:26px;top:20px;bottom:24px;width:290px;border-radius:16px', dlgStyle: 'left:50%;top:50%;transform:translate(-50%,-50%);width:460px' },
    ipad: { w: 1180, cols: 10, LR: 8, rowH: 70, ggap: 8, barH: 46, liveFs: 14, h1: 22, tgap: 10, desk: 'none', small: 'flex', notPhone: 'flex', phoneOnly: 'none', paged: false, palCols: 4, cardCols: 3, flowD: 'grid', flowCols: 4, title: 'Build', backN: 'Consoles', liveN: 'Go live', screenN: 'this iPad', padB: '14px 18px 16px', padO: '16px 20px 18px', padL: '10px', panelStyle: 'position:absolute;right:12px;top:12px;bottom:12px;width:340px;border-radius:18px', dlgStyle: 'left:50%;top:50%;transform:translate(-50%,-50%);width:460px' },
    duo: { w: 840, cols: 8, LR: 12, rowH: 56, ggap: 8, barH: 48, liveFs: 14, h1: 20, tgap: 9, desk: 'none', small: 'flex', notPhone: 'flex', phoneOnly: 'none', paged: false, palCols: 3, cardCols: 2, flowD: 'grid', flowCols: 2, title: 'Build', backN: 'Consoles', liveN: 'Go live', screenN: 'iPhone Duo (open)', padB: '14px 16px 16px', padO: '14px 16px 16px', padL: '10px', panelStyle: 'position:absolute;left:0;right:0;bottom:0;max-height:74%;border-radius:20px 20px 0 0', dlgStyle: 'left:50%;top:50%;transform:translate(-50%,-50%);width:440px' },
    phone: { w: 390, cols: 4, LR: 10, rowH: 54, ggap: 8, barH: 44, liveFs: 13, h1: 19, tgap: 7, desk: 'none', small: 'flex', notPhone: 'none', phoneOnly: 'flex', paged: true, palCols: 2, cardCols: 1, flowD: 'none', flowCols: 1, title: 'Build', backN: '', liveN: 'Live', screenN: 'this phone', padB: '10px 10px 12px', padO: '10px 10px 12px', padL: '8px', panelStyle: 'position:absolute;left:0;right:0;bottom:0;max-height:80%;border-radius:20px 20px 0 0', dlgStyle: 'left:12px;right:12px;top:50%;transform:translateY(-50%)' } }[form];
  const COLS = F.cols, LR = F.LR, W = P.w || F.w, H = P.h || H0;
  const CTL = { knob: [['soft', 'Soft, dot ring'], ['knurl', 'Knurled metal'], ['line', 'Line pointer'], ['pointer', 'Chicken-head'], ['skirt', 'Skirted hi-fi'], ['led', 'LED ring'], ['arc', 'Value arc'], ['neu', 'Neumorphic'], ['rubber', 'Rubber grip'], ['chrome', 'Chrome cone'], ['glass', 'Glass dome'], ['neon', 'Neon'], ['cap', 'Colour cap'], ['encoder', 'Endless encoder'], ['wood', 'Walnut + brass']],
    fader: [['capline', 'Soft cap'], ['rubber', 'Rubber grip'], ['chrome', 'Chrome T-cap'], ['led', 'LED bar'], ['neu', 'Neumorphic'], ['glass', 'Glass'], ['vintage', 'Vintage slot']],
    btn: [['soft', 'Soft square'], ['rubber', 'Backlit rubber'], ['arcade', 'Arcade'], ['keycap', 'Keycap'], ['chrome', 'Chrome'], ['neu', 'Neumorphic'], ['neon', 'Neon outline'], ['glass', 'Glass'], ['retro', 'Retro bevel']],
    meter: [['dots', 'LED dots'], ['bars', 'LED bars'], ['vu', 'VU needle'], ['tube', 'Glass tube']],
    jog: [['vinyl', 'Vinyl'], ['cdj', 'LED ring + display'], ['metal', 'Strobe platter'], ['glass', 'Glass ring']] };
  const PACKS = { standard: { n: 'Arkstead Standard', d: 'rubber, knurled, LED bars', panel: 'theme', knob: 'rubber', knob2: 'knurl', fader: 'rubber', xfader: 'rubber', btn: 'rubber', pad: 'rubber', meter: 'bars', jog: 'metal' },
    alu: { n: 'Ambient Aluminium', d: 'light brushed, line knobs', panel: 'alu', well: 1, knob: 'line', knob2: 'knurl', fader: 'capline', xfader: 'capline', btn: 'soft', pad: 'soft', meter: 'bars', jog: 'metal', theme: 'day' },
    teal: { n: 'Ambient Teal', d: 'soft teal, dot rings', panel: 'teal', knob: 'soft', knob2: 'knurl', fader: 'capline', xfader: 'capline', btn: 'soft', pad: 'soft', meter: 'dots', jog: 'glass', theme: 'teal' },
    neu: { n: 'Neumorphic Soft', d: 'raised and pressed', panel: 'soft', knob: 'neu', knob2: 'arc', fader: 'neu', xfader: 'neu', btn: 'neu', pad: 'neu', meter: 'tube', jog: 'metal', theme: 'day' },
    metal: { n: 'Brushed Metal', d: 'chrome cones, skirts', panel: 'metal', knob: 'chrome', knob2: 'skirt', fader: 'chrome', xfader: 'chrome', btn: 'chrome', pad: 'rubber', meter: 'bars', jog: 'vinyl', theme: 'night' },
    hifi: { n: 'Vintage Hi-Fi', d: 'champagne, VU needles', panel: 'hifi', knob: 'skirt', knob2: 'pointer', fader: 'vintage', xfader: 'vintage', btn: 'retro', pad: 'retro', meter: 'vu', jog: 'vinyl', theme: 'walnut' },
    studio: { n: 'Rubber Studio', d: 'colour caps, encoders', panel: 'black', knob: 'cap', knob2: 'encoder', fader: 'rubber', xfader: 'rubber', btn: 'keycap', pad: 'rubber', meter: 'bars', jog: 'cdj', theme: 'night' },
    neon: { n: 'Neon / Backlit', d: 'LED rings, glow', panel: 'neon', knob: 'led', knob2: 'neon', fader: 'led', xfader: 'led', btn: 'neon', pad: 'rubber', meter: 'bars', jog: 'glass', theme: 'night' },
    glass: { n: 'Glass', d: 'frosted, tinted light', panel: 'glass', knob: 'glass', knob2: 'arc', fader: 'glass', xfader: 'glass', btn: 'glass', pad: 'glass', meter: 'tube', jog: 'glass', theme: 'cyan' } };
  const packId = PACKS[st.pack] ? st.pack : PACKS[P.pack] ? P.pack : 'standard', PK = PACKS[packId];
  const v = st.theme || PK.theme || 'night', T = TH[v], light = st.light || 'fixed';
  const lx = light === 'fixed' ? T.lx : (st.lx ?? T.lx), ly = light === 'fixed' ? T.ly : (st.ly ?? T.ly);
  const dcol = Object.assign({}, T.D, st.dcol || {});
  const tint = (d) => dcol[d] || 'var(--dj-lume)';

  // Layout items: { uid, t, deck, size, at:[c,r]?, W?, H?, nl?, lock?, opt?, color?, panel? } and strips { uid, t:'strip', deck, kids:[...] }.
  const I = (t, deck, size, at, o) => Object.assign({ t, deck, size }, at ? { at } : {}, o || {});
  const S = (deck, kids, at, o) => Object.assign({ t: 'strip', deck, kids }, at ? { at } : {}, o || {});
  const uidify = (arr, p) => arr.map((x, i) => Object.assign({}, x, { uid: p + i }, x.kids ? { kids: x.kids.map((k, j) => Object.assign({}, k, { uid: p + i + 'k' + j, deck: x.deck })) } : {}));
  const PRE = {
    classic: [I('wave', 'A', 'm', [0, 0]), I('wave', 'B', 'm', [6, 0]),
      S('A', [I('pads', 'A', 'm'), I('transport', 'A', 'm')], [0, 2]), I('eq', 'A', 'm', [3, 2]), I('fader', 'A', 'm', [5, 2]), I('fader', 'B', 'm', [6, 2]), I('eq', 'B', 'm', [7, 2]), S('B', [I('pads', 'B', 'm'), I('transport', 'B', 'm')], [9, 2]),
      I('loop', 'A', 'm', [0, 5]), I('xfader', 'M', 'm', [4, 5]), I('loop', 'B', 'm', [9, 5]), I('meter', 'M', 's', [3, 5]), I('meter', 'M', 's', [8, 5]),
      I('search', 'M', 'l', [0, 7]), I('now', 'M', 'm', [6, 7]), I('next', 'M', 'm', [0, 8]), I('clock', 'M', 'm', [6, 9]), I('recorder', 'M', 'm', [9, 9])],
    battle: [I('wave', 'A', 'm', [0, 0]), I('wave', 'B', 'm', [6, 0]),
      I('platter', 'A', 'l', [0, 2], { opt: { src: 'tc' } }), I('sampler', 'M', 'l', [4, 2]), I('platter', 'B', 'l', [8, 2], { opt: { src: 'tc' } }),
      I('fader', 'A', 's', [4, 4]), I('filter', 'A', 's', [5, 4]), I('filter', 'B', 's', [6, 4]), I('fader', 'B', 's', [7, 4]),
      S('A', [I('transport', 'A', 's'), I('pads', 'A', 'm')], [0, 6]), I('xfader', 'M', 'l', [3, 6], { opt: { curve: 'scratch' }, lock: 1 }), S('B', [I('transport', 'B', 's'), I('pads', 'B', 'm')], [9, 6]),
      I('loop', 'A', 'm', [3, 8]), I('loop', 'B', 'm', [6, 8]), I('now', 'M', 's', [4, 9]), I('clock', 'M', 's', [8, 9], { opt: { show: 'track' } }), I('recorder', 'M', 's', [10, 9]), I('search', 'M', 'l', [4, 10]), I('next', 'M', 's', [0, 9])],
    four: [I('wave', 'C', 's', [0, 0]), I('wave', 'A', 's', [4, 0]), I('wave', 'B', 's', [8, 0]), I('wave', 'D', 's', [0, 1]), I('now', 'M', 's', [4, 1]), I('clock', 'M', 's', [8, 1]), I('recorder', 'M', 's', [10, 1]),
      S('C', [I('transport', 'C', 's'), I('pads', 'C', 's'), I('loop', 'C', 's')], [0, 2]), I('eq', 'C', 's', [3, 2], { opt: { mode: 'iso', kills: 'on' } }), I('fader', 'C', 's', [3, 4]),
      S('A', [I('transport', 'A', 's'), I('loop', 'A', 's')], [4, 2]), S('B', [I('transport', 'B', 's'), I('loop', 'B', 's')], [6, 2]),
      I('eq', 'A', 's', [4, 4], { opt: { mode: 'iso', kills: 'on' } }), I('fader', 'A', 's', [5, 4]), I('fader', 'B', 's', [6, 4]), I('eq', 'B', 's', [7, 4], { opt: { mode: 'iso', kills: 'on' } }),
      I('eq', 'D', 's', [8, 2], { opt: { mode: 'iso', kills: 'on' } }), I('fader', 'D', 's', [8, 4]), S('D', [I('transport', 'D', 's'), I('pads', 'D', 's'), I('loop', 'D', 's')], [9, 2]),
      I('fx', 'M', 'm', [0, 6], { opt: { route: 'send' } }), I('levels', 'M', 's', [3, 6]), I('xfader', 'M', 'm', [5, 6]), I('fx', 'M', 'm', [9, 6], { opt: { type: 'rev', route: 'send' } }),
      I('search', 'M', 'm', [0, 8]), I('sampler', 'M', 'm', [0, 9]), I('next', 'M', 'm', [4, 8]), I('meter', 'M', 's', [10, 8])],
    radio: [I('now', 'M', 'l', [0, 0], { opt: { text: 'xl' } }), I('clock', 'M', 'l', [0, 2]), I('mic', 'M', 'l', [4, 2], { lock: 1 }), I('recorder', 'M', 'm', [7, 2]), I('autofade', 'M', 'm', [7, 3]), I('levels', 'M', 's', [10, 2]),
      I('wave', 'A', 'm', [0, 4]), I('wave', 'B', 'm', [6, 4]), S('A', [I('transport', 'A', 'l')], [0, 6]), I('fader', 'A', 'm', [3, 6]), I('fader', 'B', 'm', [4, 6]), S('B', [I('transport', 'B', 'l')], [5, 6]), I('next', 'M', 's', [8, 6]), I('search', 'M', 'l', [0, 10])],
    big: [I('wave', 'A', 'l', [0, 0]), I('wave', 'B', 'l', [6, 0]), I('platter', 'A', 'l', [0, 3]), I('eq', 'A', 'l', [4, 3]), I('fader', 'A', 'l', [6, 3]), I('fader', 'B', 'l', [7, 3]), I('meter', 'M', 's', [5, 3]), I('eq', 'B', 'l', [8, 3]), I('platter', 'B', 'l', [8, 7]), I('xfader', 'M', 'l', [2, 7])],
    wedding: [I('now', 'M', 'm', [0, 0]), I('clock', 'M', 'l', [4, 0]), I('mic', 'M', 's', [7, 0], { lock: 1 }), I('wave', 'A', 's', [0, 2]), I('wave', 'B', 's', [4, 2]),
      S('A', [I('transport', 'A', 'm'), I('pads', 'A', 'm', null, { opt: { names: 'names', count: '4', labels: ['First dance', 'Cake', 'Toast', 'Last song'] } })], [0, 3]), I('fader', 'A', 'm', [2, 3]), I('eq', 'A', 's', [3, 3]), I('eq', 'B', 's', [4, 3]), I('fader', 'B', 'm', [5, 3]),
      S('B', [I('transport', 'B', 'm'), I('pads', 'B', 'm', null, { opt: { mode: 'samp', names: 'names', count: '4', labels: ['Horn', 'Cheer', 'Drum roll', 'Bell'] } })], [6, 3]),
      I('xfader', 'M', 'm', [0, 6]), I('meter', 'M', 's', [3, 6]), I('autofade', 'M', 'l', [4, 6]), I('levels', 'M', 'm', [6, 6]), I('search', 'M', 'l', [0, 8]), I('recorder', 'M', 'm', [4, 8]), I('next', 'M', 'l', [0, 9])],
    dnb: [I('wave', 'A', 's', [0, 0]), I('wave', 'B', 's', [4, 0]), S('A', [I('pads', 'A', 'm', null, { opt: { names: 'names', labels: ['Drop', 'Break', 'Roll', 'Vox', 'Intro', 'Out', 'Hook', 'Sub'] } }), I('transport', 'A', 'm')], [0, 1]), I('eq', 'A', 's', [2, 1], { opt: { kills: 'on', swap: 'on' } }), I('fader', 'A', 'm', [3, 1]),
      I('fader', 'B', 'm', [4, 1]), I('eq', 'B', 's', [5, 1], { opt: { kills: 'on', swap: 'on' } }), S('B', [I('pads', 'B', 'm', null, { opt: { names: 'names', labels: ['Drop', 'Break', 'Roll', 'Vox', 'Intro', 'Out', 'Hook', 'Sub'] } }), I('transport', 'B', 'm')], [6, 1]),
      I('loop', 'A', 'm', [0, 4], { opt: { roll: 'on' } }), I('fx', 'A', 's', [2, 4]), I('fx', 'B', 's', [4, 4]), I('loop', 'B', 'm', [6, 4], { opt: { roll: 'on' } }),
      I('xfader', 'M', 'm', [0, 5], { opt: { curve: 'sharp' } }), I('mic', 'M', 's', [3, 5]), I('levels', 'M', 'm', [4, 5]), I('meter', 'M', 's', [6, 5]), I('search', 'M', 'l', [0, 7]), I('next', 'M', 'm', [0, 8]), I('now', 'M', 'm', [4, 7]), I('clock', 'M', 'm', [4, 9])],
    pocket: [I('wave', 'A', 's'), I('wave', 'B', 's'), S('A', [I('transport', 'A', 'm'), I('pads', 'A', 'm')], null, { nl: 1 }), S('B', [I('transport', 'B', 'm'), I('pads', 'B', 'm')]), I('eq', 'A', 's'), I('fader', 'A', 's'), I('eq', 'B', 's'), I('fader', 'B', 's'), I('xfader', 'M', 's', null, { nl: 1 }), I('next', 'M', 's')],
    starter: [I('wave', 'A', 's'), I('wave', 'B', 's'), I('transport', 'A', 'l', null, { nl: 1 }), I('transport', 'B', 'l'), I('filter', 'A', 's', null, { opt: { style: 'xy' } }), I('filter', 'B', 's', null, { opt: { style: 'xy' } }), I('fader', 'A', 's'), I('fader', 'B', 's'), I('xfader', 'M', 'm', null, { nl: 1 }), I('levels', 'M', 's'), I('search', 'M', 's'), I('next', 'M', 's')]
  };
  const PX = (t, deck, at, w, h, o) => Object.assign({ t, deck, size: 'm', at, W: w, H: h }, o || {});
  PRE.scratch = [PX('platter', 'A', [0, 0], 10, 8, { opt: { src: 'tc' }, style: 'metal' })];
  PRE.half = [PX('platter', 'A', [0, 0], 5, 8, { opt: { src: 'tc' }, style: 'metal' }), PX('pads', 'A', [5, 0], 5, 2, { opt: { mode: 'samp', names: 'names', count: '4', labels: ['Ahh', 'Fresh', 'Horn', 'Kick'] } }), PX('transport', 'A', [5, 2], 3, 1), PX('loop', 'A', [8, 2], 2, 1),
    PX('filter', 'A', [5, 3], 3, 3, { opt: { style: 'xy' } }), PX('fader', 'A', [8, 3], 1, 3, { style: 'rubber' }), PX('meter', 'M', [9, 3], 1, 3), PX('xfader', 'M', [5, 6], 5, 2, { opt: { curve: 'scratch' }, style: 'chrome', lock: 1 })];
  PRE.knob = [PX('filter', 'A', [0, 0], 10, 8, { style: 'metal' })];
  const MIXSTY = { wave: ['glass'], platter: ['metal'], eq: ['rubber'], fader: ['rubber'], meter: ['rubber'], xfader: ['chrome'], loop: ['wood'], now: ['paper'], clock: ['neon'], recorder: ['neon', '#ff5e7a', true], search: ['theme'], next: ['theme'] };
  const mixSty = (x) => { const m = MIXSTY[x.t] || []; return Object.assign({}, x, m[0] ? { style: m[0] } : {}, m[1] ? { color: m[1], panel: m[2] || true } : {}); };
  PRE.mixed = PRE.classic.map(x => x.t === 'strip' ? Object.assign({}, x, { kids: x.kids.map(k => k.t === 'pads' ? Object.assign({}, k, { color: x.deck === 'A' ? '#7ad6c8' : '#ff8a7a', panel: 'solid' }) : Object.assign({}, k, { style: 'metal' })) }) : mixSty(x));
  PRE.multiMac = [I('wave', 'A', 'm', [0, 0]), I('wave', 'B', 'm', [6, 0]), I('now', 'M', 'm', [0, 2]), I('clock', 'M', 'm', [6, 2]), I('recorder', 'M', 'm', [9, 2]), I('autofade', 'M', 'm', [6, 3]), I('levels', 'M', 's', [9, 3]),
    S('A', [I('transport', 'A', 'l'), I('loop', 'A', 'm')], [0, 4]), I('next', 'M', 'm', [3, 4]), S('B', [I('transport', 'B', 'l'), I('loop', 'B', 'm')], [9, 4]), I('search', 'M', 'l', [3, 7]), I('sampler', 'M', 'm', [0, 8])];
  PRE.multiScratch = [PX('platter', 'A', [0, 0], 10, 8, { opt: { src: 'tc' }, style: 'metal' })];
  PRE.multiMixer = [PX('eq', 'A', [0, 0], 2, 5, { size: 'l', opt: { kills: 'on' } }), PX('fader', 'A', [2, 0], 1, 5, { style: 'rubber' }), PX('filter', 'A', [3, 0], 2, 3), PX('filter', 'B', [5, 0], 2, 3), PX('meter', 'M', [3, 3], 4, 2), PX('fader', 'B', [7, 0], 1, 5, { style: 'rubber' }), PX('eq', 'B', [8, 0], 2, 5, { size: 'l', opt: { kills: 'on' } }),
    PX('levels', 'M', [0, 5], 3, 3, { size: 'l' }), PX('xfader', 'M', [3, 5], 4, 3, { style: 'chrome' }), PX('fx', 'M', [7, 5], 3, 3, { opt: { route: 'send' } })];
  PRE.multiCues = [PX('pads', 'A', [0, 0], 4, 5, { opt: { count: '8', names: 'names' } }), PX('fx', 'A', [0, 5], 4, 3), PX('sampler', 'M', [0, 8], 4, 2), PX('pads', 'B', [0, 0], 4, 5, { opt: { count: '8', names: 'names' } }), PX('fx', 'B', [0, 5], 4, 3)];
  const PART = { half: 'Scratch console: songs load from your main console or the deck picker.', scratch: 'Scratch only: Play, volume and songs live on your main console.', knob: 'Controller only: it drives a deck that plays on your main console.', multiScratch: 'Screen 2 of 4: decks play on the Mac.', multiMixer: 'Screen 3 of 4: decks play on the Mac.', multiCues: 'Screen 4 of 4: decks play on the Mac.', multiMac: 'Screen 1 of 4: the mixer and the jog wheel are on the iPads.' };
  const PRESETS = { desktop: [['classic', 'Classic'], ['battle', 'Battle'], ['four', 'Four decks'], ['radio', 'Radio'], ['big', 'Big touch']], ipad: [['half', 'Half platter'], ['scratch', 'Whole screen platter'], ['knob', 'One big filter']], duo: [['wedding', 'Wedding'], ['dnb', 'Mirrored'], ['classic', 'Classic']], phone: [['pocket', 'Pocket'], ['starter', 'Starter']] }[form];
  const CONS = DJ.consoles([
    { id: 'c1', name: 'Friday classic', form: 'desktop', theme: 'night', pre: 'classic', last: 'Friday' },
    { id: 'c2', name: 'Battle routine', form: 'desktop', theme: 'scifi', pre: 'battle', last: 'last week' },
    { id: 'c3', name: 'Four-deck techno', form: 'desktop', theme: 'night', pre: 'four', last: 'never' },
    { id: 'c4', name: 'Sunday radio', form: 'desktop', theme: 'day', pre: 'radio', last: 'Sunday', text: 'l' },
    { id: 'c9', name: 'Scratch, half platter', form: 'ipad', theme: 'scifi', pre: 'half', last: 'Friday' },
    { id: 'c10', name: 'Scratch, whole screen', form: 'ipad', theme: 'scifi', pre: 'scratch', last: 'never' },
    { id: 'c11', name: 'One big filter', form: 'ipad', theme: 'night', pre: 'knob', last: 'never' },
    { id: 'c5', name: 'Wedding', form: 'duo', theme: 'day', pre: 'wedding', last: 'Saturday' },
    { id: 'c6', name: 'Drum & bass, mirrored', form: 'duo', theme: 'night', pre: 'dnb', last: 'Tuesday' },
    { id: 'c7', name: 'Pocket', form: 'phone', theme: 'fun', pre: 'pocket', last: 'yesterday' },
    { id: 'c8', name: 'Starter', form: 'phone', theme: 'fun', pre: 'starter', last: 'never' }
  ]);
  const CF = { desktop: 12, ipad: 10, duo: 8, phone: 4 }, CLR = { desktop: 11, ipad: 8, duo: 12, phone: 10 };

  // ---------- packer ----------
  const MINW = { wave: 4, next: 4, search: 4, now: 4, xfader: 2, platter: 2, pads: 2, transport: 2, fx: 2, sampler: 2, levels: 2, loop: 2, autofade: 2, recorder: 2, clock: 2 };
  const scaled = (x, cols) => { const [w, h] = CAT[x.t][x.size]; return cols === 12 ? [w, h] : [Math.min(cols, Math.max(cols === 4 && x.t === 'xfader' ? 4 : MINW[x.t] || 1, Math.round(w * cols / 12 + (cols === 4 ? .4 : 0)))), h]; };
  const baseDims = (x, cols) => { if (x.t === 'strip') { const d = x.kids.map(k => scaled(k, cols)); return [Math.max(1, ...d.map(q => q[0])), d.reduce((a, q) => a + q[1], 0)]; } return scaled(x, cols); };
  const dimsOf = (x, cols) => x.W ? [Math.min(cols, x.W), x.H] : baseDims(x, cols);
  const pack = (items, cols, lr, growFn) => {
    const occ = [], place = {};
    const free = (c, r, w, h, me) => { if (c < 0 || r < 0 || c + w > cols) return false; if (cols === 8 && w <= 4 && c < 4 && c + w > 4) return false; for (let y = r; y < r + h; y++) for (let xx = c; xx < c + w; xx++) if (occ[y] && occ[y][xx] && occ[y][xx] !== me) return false; return true; };
    const take = (c, r, w, h, id) => { for (let y = r; y < r + h; y++) { occ[y] = occ[y] || []; for (let xx = c; xx < c + w; xx++) occ[y][xx] = id; } };
    items.forEach(x => { if (!x.at) return; const [w, h] = dimsOf(x, cols); const c = Math.max(0, Math.min(x.at[0], cols - w)), r = x.at[1]; if (free(c, r, w, h)) { place[x.uid] = { c, r, w, h, pin: 1 }; take(c, r, w, h, x.uid); } });
    let floor = 0;
    items.forEach(x => { if (place[x.uid]) return; const [w, h] = dimsOf(x, cols);
      if (x.nl) floor = Math.max(floor, ...Object.values(place).filter(p => !p.pin).map(p => p.r + p.h));
      let r = floor; for (;;) { let ok = -1; for (let c = 0; c <= cols - w; c++) if (free(c, r, w, h)) { ok = c; break; } if (ok >= 0) { place[x.uid] = { c: ok, r, w, h }; take(ok, r, w, h, x.uid); break; } r++; if (r > 80) break; } });
    const grown = {};
    if (growFn) items.forEach(x => { if (!growFn(x) || x.lock || !place[x.uid]) return; const p = place[x.uid], w0 = p.w, h0 = p.h;
      while (p.w < w0 + 3 && free(p.c + p.w, p.r, 1, p.h)) { take(p.c + p.w, p.r, 1, p.h, x.uid); p.w++; }
      while (p.w < w0 + 3 && free(p.c - 1, p.r, 1, p.h)) { take(p.c - 1, p.r, 1, p.h, x.uid); p.c--; p.w++; }
      while (x.t !== 'search' && p.r + p.h < lr && p.h < h0 + 3 && free(p.c, p.r + p.h, p.w, 1)) { take(p.c, p.r + p.h, p.w, 1, x.uid); p.h++; }
      if (p.w !== w0 || p.h !== h0) grown[x.uid] = 1; });
    const kids = {};
    items.forEach(x => { if (x.t !== 'strip' || !place[x.uid]) return; const p = place[x.uid], d = x.kids.map(k => scaled(k, cols)); const extra = p.h - d.reduce((a, q) => a + q[1], 0); let big = 0; d.forEach((q, i) => { if (q[1] > d[big][1]) big = i; }); let r = p.r; x.kids.forEach((k, i) => { const h = d[i][1] + (i === big ? Math.max(0, extra) : 0); kids[k.uid] = { c: p.c, r, w: p.w, h }; r += h; }); });
    const maxR = Math.max(0, ...Object.values(place).map(p => p.r + p.h));
    return { place, kids, occ, grown, maxR };
  };
  const deckOf = (x) => x.deck;
  const pagesFor = (items, cols) => cols === 4 ? ['A', 'B', 'C', 'D'].filter(d => items.some(x => x.deck === d)) : [null];
  const onPage = (items, pg) => pg ? items.filter(x => x.deck === pg || x.deck === 'M') : items;
  const bake = (items, cols, lr) => { let cur = items.map(x => Object.assign({}, x));
    pagesFor(cur, cols).forEach(pg => { const sub = onPage(cur, pg), r = pack(sub, cols, lr, x => !x.at || !x.W);
      cur = cur.map(x => r.place[x.uid] && !(x.at && x.W) ? Object.assign({}, x, { at: [r.place[x.uid].c, r.place[x.uid].r], W: r.place[x.uid].w, H: r.place[x.uid].h }) : x); });
    return cur; };
  const fromPreset = (id, cols, lr, p) => bake(uidify(PRE[id], p || id), cols, lr);

  // ---------- state ----------
  const conId = st.con || (mode0 === 'live' || mode0 === 'pick' ? CONS.find(c => c.form === form).id : null);
  const conObj = CONS.find(c => c.id === conId);
  const preId = st.preset || (st.con ? conObj && conObj.pre : P.preset || (conObj && conObj.pre) || PRESETS[0][0]);
  const layBase = st.lay || (P.preset && !st.con ? fromPreset(P.preset, COLS, LR, P.preset) : conObj ? (conObj.lay || fromPreset(conObj.pre, COLS, LR, conObj.id)) : fromPreset(PRESETS[0][0], COLS, LR));
  const applyResize = (L, uid, w, h, at) => { const top = L.find(y => y.uid === uid); if (!top) return L; const p0 = pack(onPage(L, null), COLS, LR, null).place[uid] || { c: 0, r: 0 };
    const c = at ? at[0] : p0.c, r = at ? at[1] : p0.r; w = Math.max(1, Math.min(COLS - c, w)); h = Math.max(1, Math.min(30, h));
    const others = L.filter(y => y !== top), rp = pack(others, COLS, LR, null);
    const hit = others.filter(y => { const q = rp.place[y.uid]; return q && q.c < c + w && c < q.c + q.w && q.r < r + h && r < q.r + q.h && !y.lock; });
    return [Object.assign({}, top, { at: [c, r], W: w, H: h })].concat(others.map(y => hit.includes(y) ? Object.assign({}, y, { at: undefined, W: undefined, H: undefined }) : y)); };
  const lay0 = layBase;
  const lay = st.drag ? applyResize(lay0, st.drag.uid, st.drag.w, st.drag.h) : lay0;
  const consoleName = st.conName || (P.name && !st.con ? P.name : conObj ? conObj.name : 'New console');
  const all = []; lay.forEach(x => { if (x.t === 'strip') x.kids.forEach(k => all.push({ k, parent: x })); else all.push({ k: x, parent: null }); });
  const findU = (u) => all.find(e => e.k.uid === u);
  const selDef = !('sel' in st) && P.sel ? (all.find(e => e.k.t === P.sel) || { k: {} }).k.uid : null;
  const sel = view === 'build' ? (st.sel !== undefined ? st.sel : selDef) : null, selE = sel ? findU(sel) : null, cur = selE ? selE.k : null, parent = selE ? selE.parent : null;
  const deckCount = st.decks || (all.some(e => e.k.deck === 'C' || e.k.deck === 'D') ? 4 : 2);
  const decksUsed = ['A', 'B', 'C', 'D'].slice(0, deckCount);
  const page = st.page || 'A', pgList = F.paged ? pagesFor(lay, COLS) : [null], pg = F.paged ? (pgList.includes(page) ? page : pgList[0]) : null;
  const tidyOn = view === 'build' && !!st.tidy;
  const shown = onPage(lay, pg);
  const pk_ = pack(tidyOn ? shown.map(x => x.lock ? x : Object.assign({}, x, { W: undefined, H: undefined })) : shown, COLS, LR, tidyOn ? (x => !x.lock) : null);
  const setLay = (nl, extra) => self.setState(Object.assign({ prev: self.state.lay || lay, lay: nl }, extra || {}));
  const mapAll = (fn) => lay.map(x => x.t === 'strip' ? Object.assign({}, fn(x) || x, { kids: (fn(x) || x).kids.map(k => fn(k) || k) }) : (fn(x) || x));
  const patchU = (u, o) => mapAll(y => y.uid === u ? Object.assign({}, y, o) : null);
  const SZ = { s: 'Compact', m: 'Normal', l: 'Large' };

  // ---------- render modules ----------
  const isLive = view === 'live';
  const liveTop = F.barH + (F.paged ? 40 + 8 : 0) + 10;
  const rowH = isLive ? Math.floor((H - 24 - liveTop - (LR - 1) * F.ggap) / LR) : F.rowH;
  const wave = (n, seed, played, a) => { const out = []; let s = seed; for (let i = 0; i < n; i++) { s = (s * 9301 + 49297) % 233280; const r = s / 233280; const env = .55 + .45 * Math.sin(i / n * Math.PI * 3 + seed); out.push({ h: Math.round(16 + 82 * env * (.45 + .55 * r)), c: i < played ? a : T.wb }); } return out; };
  const KC = (w, h, n) => { let best = 1, bs = 0; for (let k = 1; k <= n; k++) { const rows = Math.ceil(n / k), sz = Math.min(w * 82 / k, h * 72 / rows); if (sz > bs) { bs = sz; best = k; } } return best; };
  const cue = ['#ffc24a', '#ff7a66', '#5fd39a', '#b48cff', '#5cc8ff', '#ff7ac8', '#9be36b', '#f2f2f2'];
  const col = (n, len) => Array.from({ length: len }, (_, i) => i < n ? (i > len * .8 ? '#ff7a66' : i > len * .65 ? '#ffc24a' : '#5fd39a') : 'rgba(128,128,128,.25)');
  const TR = [['Low Tide', '126', '9A', '#5fd39a'], ['Paper Planes at Dusk', '123.5', '8A', '#5fd39a'], ['Second Signal', '125', '7A', '#ffc24a'], ['Northbound', '122', '3B', 'rgba(128,128,128,.5)'], ['Undertow (Dub)', '124', '8B', '#5fd39a'], ['Glass Harbour', '127', '10A', '#5fd39a'], ['Slow Orbit', '121', '9B', '#ffc24a'], ['Kite Season', '124', '4A', 'rgba(128,128,128,.5)'], ['Copper Lines', '126', '8A', '#5fd39a'], ['Night Ferry', '125', '9A', '#5fd39a'], ['Field Notes', '123', '8B', '#ffc24a'], ['Lantern Walk', '124', '7A', '#5fd39a'], ['Quiet Engine', '126', '9A', '#5fd39a'], ['Blue Hour', '122', '10B', 'rgba(128,128,128,.5)']];
  const PADN = { cue: ['Intro', 'Verse', 'Drop', 'Break', 'Vox', 'Outro', 'Hook', 'End'], samp: ['Horn', 'Siren', 'Rewind', 'Vox', 'Kick', 'Snare', 'Clap', 'Sweep'], loop: ['¼', '½', '1', '2', '4', '8', '16', '32'], jump: ['−16', '−4', '−1', '+1', '+4', '+16', '−32', '+32'] };
  const fsBig = (k) => 'min(' + (k * 100) + 'cqh, ' + (k * 22) + 'cqw)';
  const lum = (hx) => { const n = parseInt((hx || '#888888').slice(1), 16); return (.299 * (n >> 16 & 255) + .587 * (n >> 8 & 255) + .114 * (n & 255)) / 255; };
  const STY = { theme: { n: 'Theme panel', mat: 'amb-mat-blasted', sw: 'var(--dj-lume)', cv: T.dark ? '' : '--ctl-kc:#e8ebf0;--ctl-bc:#e6e9ee;--ctl-bi:#2a2e36;--neu-l:rgba(255,255,255,.85);--neu-d:rgba(120,130,150,.35)' },
    alu: { n: 'Aluminium', mat: 'amb-mat-brushed', alb: '#d9dbdf', ink: '#2a2d33', label: '#5d626c', lit: [.95, .7], sw: '#d9dbdf', cv: '--ctl-kc:#eceef1;--ctl-bc:#e4e6ea;--ctl-bi:#3a3d44;--ctl-kt:#4a4e56' },
    teal: { n: 'Teal', mat: 'amb-mat-matte', alb: '#4b8593', ink: '#effdff', label: '#bfeef6', lume: '#8ff3ff', lit: [.8, .5], sw: '#4b8593', cv: '--ctl-kc:#4f8a98;--ctl-bc:#5d98a6;--ctl-bi:#effdff;--ctl-kt:#8ff3ff;--neu-l:rgba(255,255,255,.18);--neu-d:rgba(0,0,0,.3)' },
    soft: { n: 'Soft', mat: 'amb-mat-matte', alb: '#e3e7ee', ink: '#394150', label: '#7a8291', lit: [.95, .7], sw: '#e3e7ee', cv: '--ctl-kc:#e3e7ee;--ctl-bc:#e3e7ee;--ctl-bi:#4a5262;--ctl-kt:#9aa3b2;--neu-l:rgba(255,255,255,.9);--neu-d:rgba(120,130,150,.38)' },
    black: { n: 'Anodised black', mat: 'amb-mat-brushed', alb: '#1b1d22', ink: '#eef1f5', label: '#8b919b', sw: '#1b1d22', cv: '--ctl-kc:#2a2d33;--ctl-bc:#d9dce1;--ctl-bi:#1b1d22' },
    hifi: { n: 'Champagne', mat: 'amb-mat-brushed', alb: '#cdbf9c', ink: '#2b2418', label: '#5b4d33', lume: '#ffb347', lit: [.85, .55], sw: '#cdbf9c', cv: '--ctl-kt:#2b2418;--ctl-bc:#e7e5df;--ctl-bi:#2b2418' },
    metal: { n: 'Brushed metal', mat: 'amb-mat-brushed', alb: T.dark ? '#8c96a5' : '#b9c0ca', lit: [.75, .45], sw: '#9aa3b0', cv: '--ctl-kt:#1d2026;--ctl-kc:#c9ced5' },
    chrome: { n: 'Chrome', mat: 'amb-mat-shiny', alb: T.dark ? '#b4bdca' : '#dfe4ea', lit: [.9, .55], sw: '#d6dde6' },
    glass: { n: 'Glass', mat: 'amb-mat-glass', alb: T.dark ? '#1c3550' : '#cfe3f3', sw: '#7fb8e6' },
    rubber: { n: 'Rubber', mat: 'amb-mat-matte', alb: '#22252b', ink: '#e9edf3', label: '#9aa3b0', sw: '#2b2f36', cv: '--ctl-kc:#2a2d33' },
    wood: { n: 'Wood', mat: 'amb-mat-matte', alb: '#8a5530', ink: '#fff2e2', label: '#f6dcc0', lit: [.7, .4], sw: '#8a5a32' },
    neon: { n: 'Neon', mat: 'amb-mat-glass', alb: '#120a22', ink: '#ffe8ff', label: '#ff9cf2', lume: '#ff5ee0', sw: '#ff5ee0' },
    paper: { n: 'Paper', mat: 'amb-mat-matte', alb: '#efe7d6', ink: '#1d1a14', label: '#5d5546', lit: [.9, .6], sw: '#efe7d6', cv: '--ctl-kc:#f6f1e6;--ctl-bc:#efe7d6;--ctl-bi:#1d1a14;--ctl-kt:#5d5546' } };
  const fracN = (w, h) => { const f = (w * Math.min(h, LR)) / (COLS * LR); return w >= COLS && h >= LR ? 'whole screen' : Math.abs(f - .5) < .04 ? 'half the screen' : Math.abs(f - .25) < .03 ? 'a quarter' : Math.round(f * 100) + '% of the screen'; };
  const styOf = (x, inStrip) => STY[x.style] || (inStrip && STY[inStrip.style]) || STY[PK.panel] || STY.theme;
  const modVars = (x, inStrip) => { const sy = styOf(x, inStrip), out = sy.cv ? [sy.cv] : [];
    let alb = sy.alb, ink = sy.ink, labl = sy.label;
    if (x.color && x.panel === 'solid') { alb = x.color; const dark = lum(x.color) < .55; ink = dark ? '#f4f7fb' : '#12141a'; labl = dark ? 'rgba(244,247,251,.8)' : 'rgba(18,20,26,.75)'; }
    else if (x.color && x.panel) alb = 'color-mix(in srgb, ' + x.color + ' 45%, ' + (sy.alb || (T.dark ? '#2a3a55' : '#d8dde5')) + ')';
    else if (!ink && sy.alb) { const dark = lum(sy.alb) < .5; ink = dark ? '#eef2f7' : '#14171d'; labl = dark ? 'rgba(238,242,247,.75)' : 'rgba(20,23,29,.7)'; }
    const lit = x.color && x.panel === 'solid' ? [.9, .6] : sy.lit; if (lit && T.dark) out.push('--amb-key-light-intensity:' + lit[0] + ';--amb-fill-light-intensity:' + lit[1] + ';--amb-light-saturation:0%');
    if (alb) out.push('--amb-albedo:' + alb); if (ink) out.push('--dj-ink:' + ink); if (labl) out.push('--dj-label:' + labl); if (ink || labl) out.push('color:' + (labl || ink)); if (sy.lume && !x.color) out.push('--dk:' + sy.lume);
    return out.join(';'); };
  const mkMod = (x, pl, inStrip) => { const c = CAT[x.t], cw = pl.w, rh = pl.h, tn = x.color || (STY[x.style] && STY[x.style].lume) || tint(x.deck), t = x.t, nm = cw <= 2 ? c.sn : c.n;
    const is = { wave: t === 'wave', platter: t === 'platter', keys: ['transport', 'loop', 'autofade', 'recorder', 'mic'].includes(t), pads: t === 'pads' || t === 'sampler', knobs: t === 'eq' || t === 'fx' || t === 'levels' || (t === 'filter' && opt(x, 'style') === 'knob'), fader: t === 'fader' || t === 'tempo', meter: t === 'meter', xfader: t === 'xfader', next: t === 'next', search: t === 'search', big: t === 'now' || t === 'clock', xy: t === 'filter' && opt(x, 'style') === 'xy' };
    const m = { n: nm, deck: x.deck === 'M' ? '' : x.deck, chip: x.deck === 'M' ? 'none' : 'inline', tint: tn, is, lk: (x.lock || (inStrip && inStrip.lock)) && !isLive && !inStrip ? 'inline' : 'none', lkN: cw <= 1 ? '🔒' : 'LOCKED', cap: '',
      gc: (pl.c + 1) + ' / span ' + cw, gr: (pl.r + 1) + ' / span ' + rh, rowCls: rh === 1 ? 'row1' : '',
      alb: modVars(x, inStrip), mat: styOf(x, inStrip).mat, well: PK.well && !x.style && !(inStrip && inStrip.style) ? 'well' : '' };
    const ok = (k, id) => CTL[k].some(c => c[0] === id) ? id : null;
    m.kv = ok('knob', x.ctl) || (t === 'filter' ? PK.knob2 : PK.knob); m.fv = ok('fader', x.ctl) || (t === 'xfader' ? PK.xfader : PK.fader); m.bv = (is.keys || is.pads) && ok('btn', x.ctl) || (is.pads ? PK.pad : PK.btn);
    m.mv = ok('meter', x.ctl) || PK.meter; m.mLed = m.mv === 'dots' || m.mv === 'bars'; m.mVu = m.mv === 'vu'; m.mTube = m.mv === 'tube';
    m.jv = ok('jog', x.ctl) || PK.jog; m.jamb = m.jv === 'vinyl' ? 'ambient amb-surface-convex amb-chamfer amb-elevation-2 amb-mat-brushed-round' : ''; m.jt1 = '+0.0%'; m.jt2 = x.deck === 'B' ? '−3:12' : '−2:41';
    const edit = view === 'build';
    const topX = inStrip || x, isSel = x.uid === sel || (inStrip && inStrip.kids.some(k => k.uid === sel) && x === inStrip.kids[inStrip.kids.length - 1]);
    m.hOn = edit && !!sel && isSel && !topX.lock; const tp = pk_.place[topX.uid] || pl; m.szBadge = tp.w + '×' + tp.h + ' · ' + fracN(tp.w, tp.h);
    const rsz = (mode) => (e) => { if (e && e.stopPropagation) e.stopPropagation(); if (e && e.preventDefault) e.preventDefault(); const gEl = e.currentTarget.closest('.grid'); if (!gEl) return; const R = gEl.getBoundingClientRect(), sc = R.width / gEl.offsetWidth || 1;
      const cW = ((gEl.clientWidth - 12 + F.ggap) / COLS) * sc, cH = (F.rowH + F.ggap) * sc, sx = e.clientX, sy = e.clientY, w0 = tp.w, h0 = tp.h;
      const mv = (ev) => { const w = mode === 's' ? w0 : Math.max(1, Math.min(COLS - tp.c, w0 + Math.round((ev.clientX - sx) / cW))), h = mode === 'e' ? h0 : Math.max(1, h0 + Math.round((ev.clientY - sy) / cH)); const d = self.state.drag; if (!d || d.w !== w || d.h !== h) self.setState({ drag: { uid: topX.uid, w, h } }); };
      const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); const d = self.state.drag; if (!d) return; self.setState({ drag: null }); setLay(applyResize(lay0, d.uid, d.w, d.h), { msg: 'Resized to ' + d.w + '×' + d.h + ' (' + fracN(d.w, d.h) + '). Anything in the way moved aside.', msgUndo: true }); };
      window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up); };
    m.rszE = rsz('e'); m.rszS = rsz('s'); m.rszSE = rsz('se');
    m.cls = [edit ? 'ed' : '', x.uid === sel ? 'sel' : '', st.drag && st.drag.uid === topX.uid ? 'drag' : '', m.rowCls, tidyOn && pk_.grown[(inStrip || x).uid] ? 'grew' : ''].join(' ');
    m.role = edit ? 'button' : 'group'; m.pressed = x.uid === sel ? 'true' : 'false';
    m.select = edit ? () => self.setState({ sel: x.uid === self.state.sel ? null : x.uid, panel: null, placing: null }) : () => {};
    const canSz = edit && x.uid === sel && !x.lock && !(inStrip && inStrip.lock);
    m.szShow = canSz ? 'flex' : 'none'; m.szDir = cw <= 2 ? 'column' : 'row';
    m.sizes = [['s', 'S'], ['m', 'M'], ['l', 'L']].map(([id, n]) => ({ n: cw <= 2 ? n : SZ[id], full: SZ[id], cls: id === x.size ? 'ambient amb-surface amb-elevation-1 amb-rounded on' : '', pick: (e) => { if (e && e.stopPropagation) e.stopPropagation(); setLay(mapAll(y => y.uid === x.uid ? Object.assign({}, y, { size: id }) : (inStrip && y.uid === inStrip.uid) || (!inStrip && y.uid === x.uid) ? Object.assign({}, y, { W: undefined, H: undefined }) : null)); } }));
    if (is.wave) { m.bars = DJ.bars(x.deck, cw * 12, tn, T.wb) || wave(cw * 12, x.deck === 'B' ? 11 : x.deck === 'C' ? 5 : x.deck === 'D' ? 7 : 3, Math.round(cw * (x.deck === 'A' ? 6 : 4)), tn); m.drops = opt(x, 'drops') === 'on' ? DJ.drops(x.deck) : []; m.wdeck = x.deck; m.wb = T.wb; m.wtint = tn; m.needle = opt(x, 'needle') !== 'off'; m.cap = cw > 3 ? DJ.waveCap(x.deck) : ''; }
    if (cw <= 1) m.cap = '';
    if (is.keys) { const k = opt(x, 'keys');
      m.btns = (t === 'transport' ? (x.size === 's' && cw <= 2 ? ['CUE', '▶'] : k === '5' ? ['CUE', '▶', 'SYNC', 'KEY', 'SLIP'] : ['CUE', '▶', 'SYNC']) : t === 'loop' ? (cw <= 2 ? ['LOOP', '⇥'] : opt(x, 'roll') === 'on' ? ['◀', 'LOOP', 'ROLL', '▶'] : ['◀', 'LOOP', '▶']) : t === 'autofade' ? ['AUTO-FADE'] : t === 'recorder' ? ['● REC'] : ['TALK']).map(b => ({ t: t === 'transport' && b === '▶' && DJ.deck(x.deck).playing ? '❚❚' : b, ctl: t + ':' + x.deck + ':' + b + ':' + (opt(x, 'len') || ''), c: DJ.lit(t, x.deck, b) ? 'lit' : '', bs: t === 'transport' && b === '▶' ? DJ.beat(x.deck) : '' }));
      m.cap = t === 'loop' ? opt(x, 'len') + ' beats' : t === 'autofade' ? (opt(x, 'len') === '10s' ? '10 s' : opt(x, 'len') + ' beats') : t === 'recorder' ? (DJ.rec() ? DJ.recTime() + ' · ' : '') + opt(x, 'fmt').toUpperCase() : t === 'mic' ? (opt(x, 'duck') === 'off' ? 'no duck' : '−' + opt(x, 'duck') + ' dB') : '';
      m.nb = m.btns.length; m.bcls = (cw * 82) / (rh * 72 - (rh === 1 ? 0 : 26)) > 1.6 * m.nb / 1.6 + .2 && m.nb <= 3 || m.nb === 1 ? 'pill bt bv-' + m.bv : 'fitb bt bv-' + m.bv; }
    if (is.pads) { const samp = t === 'sampler', md = samp ? 'samp' : opt(x, 'mode'), cnt = +(samp ? opt(x, 'count') : opt(x, 'count')), named = samp || opt(x, 'names') === 'names';
      const n = Math.min(cnt, x.size === 's' && !samp ? 4 : cnt), labels = (x.opt && x.opt.labels) || PADN[md];
      m.pc = n <= 4 ? Math.min(4, Math.max(2, cw >= 3 ? 4 : 2)) : cw * 82 / (rh * 72) > 3 ? 8 : 4; if (n <= 4 && rh >= 2 && cw <= 3) m.pc = 2;
      m.pads = Array.from({ length: n }, (_, j) => ({ n: named ? (labels[j] || j + 1) : j + 1, c: named ? 'transparent' : (j < 3 ? cue[j] : 'transparent'), u: named ? cue[j % 8] : 'transparent', g: cue[j % 8], lit: '' })); DJ.pads(x.deck, md, m.pads, named, cue);
      m.cap = samp ? '' : { cue: 'Hot cues', loop: 'Loops', samp: 'Samples', jump: 'Beat jump' }[md]; }
    if (is.knobs) { if (t === 'fx') DJ.fxType(x.deck, opt(x, 'type'));
      const kn = t === 'fx' ? [{ echo: 'Echo', rev: 'Reverb', flt: 'Filter', flang: 'Flanger' }[opt(x, 'type')], 'Time', 'Depth'] : t === 'levels' ? ['Cue mix', 'Phones', 'Booth', 'Master'] : t === 'filter' ? ['Filter'] : opt(x, 'mode') === 'iso' ? ['Hi', 'Mid', 'Low', 'Filter'] : ['High', 'Mid', 'Low', 'Filter'];
      const kcount = t === 'filter' ? 1 : t === 'fx' ? (x.size === 's' ? 2 : 3) : (x.size === 's' ? 2 : x.size === 'm' ? 3 : 4);
      const kills = t === 'eq' && opt(x, 'kills') === 'on' ? (cw >= 2 ? ['H', 'M', 'L'] : ['K']) : [];
      if (t === 'eq' && opt(x, 'swap') === 'on') kills.push(cw >= 2 ? 'SWAP' : '⇄');
      m.knobs = kn.slice(0, Math.max(kcount, t === 'eq' && kills.length && cw < 2 ? 2 : kcount)).map((n, j) => { const a = [-40, 10, -80, 40][j]; const v = DJ.knob(x.deck, t, n); return { n, a: Math.round(-135 + v * 270) + 'deg', p: Math.round(v * 100), ctl: 'knob:' + x.deck + ':' + t + ':' + n }; }); m.kills = kills; m.hasKills = kills.length > 0;
      const kh = kills.length ? rh - .35 : rh; m.kc = KC(cw, kh, m.knobs.length); m.kr = Math.ceil(m.knobs.length / m.kc);
      m.cap = t === 'fx' ? (opt(x, 'route') === 'send' ? 'send' : 'insert') : t === 'eq' && opt(x, 'mode') === 'iso' && cw > 1 ? 'isolator' : t === 'levels' && opt(x, 'lim') === 'on' ? 'limiter on' : ''; }
    if (is.fader) { m.v = Math.round(DJ.faderV(t, x.deck) * 100); m.ctl = t + ':' + x.deck; m.cap = t === 'tempo' && cw > 1 ? opt(x, 'range') : ''; }
    if (is.meter) { m.meter = x.deck === 'M' ? [col(9, rh * 4), col(8, rh * 4)] : [col(x.deck === 'B' ? 5 : 8, rh * 4)]; m.vus = x.deck === 'M' ? (cw >= 2 ? [{ n: 'L', a: '14deg' }, { n: 'R', a: '6deg' }] : [{ n: 'VU', a: '10deg' }]) : [{ n: 'VU', a: x.deck === 'B' ? '-18deg' : '8deg' }]; m.tubes = x.deck === 'M' ? [76, 68] : [x.deck === 'B' ? 42 : 70]; }
    if (is.xfader) { const rev = opt(x, 'rev') === 'r'; m.xl = rev ? 'B' : 'A'; m.xr = rev ? 'A' : 'B'; m.xa = tint(rev ? 'B' : 'A'); m.xb = tint(rev ? 'A' : 'B');
      const tall = rh >= 2; m.xt = tall ? 12 : 6; m.xw = tall ? 34 : 20; m.xw2 = m.xw / 2; m.xh = tall ? Math.min(64, rh * rowH - 40) : 28; m.xbox = m.xh + 10;
      m.cap = { smooth: '', sharp: 'sharp cut', scratch: 'scratch curve' }[opt(x, 'curve')] + (rev ? ' · reversed' : ''); }
    if (is.next) { const n = Math.max(2, Math.floor((rh * rowH + (rh - 1) * F.ggap - 34) / 23)); m.rows = DJ.next(n); }
    if (is.big) { const xl = opt(x, 'text') === 'xl' ? 1.25 : 1;
      if (t === 'now') m.lines = opt(x, 'show') === 'both' && rh >= 2 ? [{ t: 'A · Low Tide', cls: 'big', fs: fsBig(.3 * xl), c: tint('A') }, { t: 'B · Second Signal', cls: 'big', fs: fsBig(.3 * xl), c: tint('B') }] : [{ t: 'Low Tide', cls: 'big', fs: fsBig((rh >= 2 ? .46 : .5) * xl), c: 'var(--dj-ink)' }, { t: 'Harbour Lights · 2:41 left', cls: 'bigs', fs: fsBig((rh >= 2 ? .2 : .3) * xl), c: 'var(--dj-label)' }];
      else { const s = opt(x, 'show'), end = { '2300': '23:00', '0000': '00:00', '0100': '01:00' }[opt(x, 'end')];
        m.lines = s === 'clock' ? [{ t: '22:41', cls: 'big mono', fs: fsBig(.62), c: 'var(--dj-ink)' }] : s === 'track' ? [{ t: '2:41', cls: 'big mono', fs: fsBig(.55), c: 'var(--dj-ink)' }, { t: 'left in this song', cls: 'bigs', fs: fsBig(.22), c: 'var(--dj-label)' }] : [{ t: '22:41', cls: 'big mono', fs: fsBig(rh >= 2 ? .5 : .56), c: 'var(--dj-ink)' }, { t: 'set ends ' + end + ' · 1:18 left · song 2:41', cls: 'bigs', fs: fsBig(rh >= 2 ? .18 : .26), c: 'var(--dj-label)' }]; } }
    if (cw <= 1) m.cap = '';
    if (is.big) m.lines = DJ.bigLines(t, x, opt, rh, fsBig, tint, m.lines) || m.lines;
    if (is.xfader) { m.xv = Math.round(DJ.xf() * 100); m.ctl = 'xf:M'; }
    if (t === 'platter') { m.jt1 = DJ.tempoTxt(x.deck); m.jt2 = DJ.remTxt(x.deck); m.ctl = 'jog:' + x.deck; }
    if (is.meter) m.mdeck = x.deck;
    if (is.wave) m.wdeck = x.deck;
    if (t === 'platter') m.cap = cw > 2 ? (opt(x, 'src') === 'tc' ? 'timecode · ' : '') + opt(x, 'speed') : '';
    return m; };
  const mods = [], frames = [];
  shown.forEach(x => { if (x.t === 'strip') { const p = pk_.place[x.uid]; if (!p) return; frames.push({ gc: (p.c + 1) + ' / span ' + p.w, gr: (p.r + 1) + ' / span ' + p.h, tint: tint(x.deck), label: (p.w <= 1 ? '' : 'DECK ') + x.deck + (x.lock ? ' · LOCKED' : '') }); x.kids.forEach(k => { const kp = pk_.kids[k.uid]; if (kp) mods.push(mkMod(k, kp, x)); }); } else if (pk_.place[x.uid]) mods.push(mkMod(x, pk_.place[x.uid], null)); });

  // ---------- ghosts (empty cells of the live screen) ----------
  const placing = view === 'build' ? st.placing : null, placingE = placing ? (findU(placing) || (lay.find(y => y.uid === placing) ? { k: lay.find(y => y.uid === placing), parent: null } : null)) : null;
  const ghostRows = Math.max(LR, pk_.maxR);
  const ghosts = [];
  if (view === 'build') for (let r = 0; r < ghostRows; r++) for (let c = 0; c < COLS; c++) { const o = pk_.occ[r] && pk_.occ[r][c]; if (!o || placing) ghosts.push({ gc: (c + 1) + ' / span 1', gr: (r + 1) + ' / span 1', cls: placing ? 'tap' + (o ? ' occ' : '') : '', pick: placing ? () => placeAt(c, r) : () => {} }); }
  const emptyCells = (() => { let n = 0; for (let r = 0; r < LR; r++) for (let c = 0; c < COLS; c++) if (!(pk_.occ[r] && pk_.occ[r][c])) n++; return n; })();
  const placeAt = (c, r) => { const top = placingE.parent || placingE.k; const others = lay.filter(y => y.uid !== top.uid); const sub = onPage(others, pg); const rp = pack(sub, COLS, LR, null); const [w, h] = dimsOf(top, COLS);
    const fits = (cc) => { if (cc < 0 || cc + w > COLS) return false; if (COLS === 8 && w <= 4 && cc < 4 && cc + w > 4) return false; for (let y = r; y < r + h; y++) for (let xx = cc; xx < cc + w; xx++) if (rp.occ[y] && rp.occ[y][xx]) return false; return true; };
    let cc = -1; for (let d = 0; d < w && cc < 0; d++) if (fits(c - d)) cc = c - d;
    const nm = (y) => y.t === 'strip' ? 'the deck ' + y.deck + ' strip' : CAT[y.t].n;
    if (cc >= 0) { setLay(lay.map(y => y.uid === top.uid ? Object.assign({}, y, { at: [cc, r] }) : y), { placing: null, msg: nm(top).replace(/^t/, 'T') + ' placed. It stays there until you move it.', msgUndo: true }); return; }
    cc = Math.max(0, Math.min(c, COLS - w));
    const hit = sub.filter(y => { const p = rp.place[y.uid]; return p && p.c < cc + w && cc < p.c + p.w && p.r < r + h && r < p.r + p.h; });
    const locked = hit.filter(y => y.lock);
    if (locked.length) { self.setState({ msg: 'Can\u2019t go there: ' + nm(locked[0]) + ' is locked.', msgUndo: false }); return; }
    setLay(lay.map(y => y.uid === top.uid ? Object.assign({}, y, { at: [cc, r] }) : hit.includes(y) ? Object.assign({}, y, { at: undefined, W: undefined, H: undefined }) : y), { placing: null, msg: nm(top).replace(/^t/, 'T') + ' placed. Moved out of the way: ' + hit.map(nm).join(', ') + '.', msgUndo: true }); };

  // ---------- checks ----------
  const has = (t, d) => all.some(e => e.k.t === t && (d === undefined || e.k.deck === d));
  const usedDecks = decksUsed.filter(d => all.some(e => e.k.deck === d));
  const addTo = (t, d) => { const strip = lay.find(y => y.t === 'strip' && y.deck === d); const uid = t + d + Date.now(); const it = { uid, t, deck: d, size: 'm' };
    if (strip) return lay.map(y => y === strip ? Object.assign({}, y, { kids: y.kids.concat(it), W: undefined, H: undefined }) : y); return lay.concat(it); };
  const checks = [];
  const partNote = PART[preId] || null;
  if (!partNote) usedDecks.forEach(d => { if (!has('transport', d)) checks.push({ ic: '⚠', col: '#ffc24a', t: 'Deck ' + d + ' has no Play button.', fixN: 'Add Transport', fix: () => setLay(addTo('transport', d), { msg: 'Transport added to deck ' + d + '.', msgUndo: true }) }); });
  if (!partNote) usedDecks.forEach(d => { if (!has('fader', d) && !has('xfader')) checks.push({ ic: '⚠', col: '#ffc24a', t: 'Deck ' + d + ' has no volume control.', fixN: 'Add fader', fix: () => setLay(addTo('fader', d), { msg: 'Channel fader added to deck ' + d + '.', msgUndo: true }) }); });
  if (!partNote && !has('search') && !has('next')) checks.push({ ic: '⚠', col: '#ffc24a', t: 'Nothing to load songs with.', fixN: 'Add search', fix: () => setLay(lay.concat({ uid: 'search' + Date.now(), t: 'search', deck: 'M', size: 'm' }), { msg: 'Quick search added.', msgUndo: true }) });
  const below = pgList.map(p => pack(onPage(lay, p), COLS, LR, null).maxR).some(r => r > LR);
  if (below) checks.push({ ic: '↓', col: '#ffc24a', t: 'Some modules sit below the live screen and would need scrolling mid-set.', fixN: 'Show me', fix: () => self.setState({ panel: null }) });
  const okChecks = checks.length === 0;
  const checkView = (okChecks ? [{ ic: '✓', col: '#5fd39a', t: partNote ? partNote + ' Everything fits on the live screen.' : 'Every deck has Play and volume, songs can be loaded, and everything fits on the live screen.' }] : checks).map(c => Object.assign({ hasFix: !!c.fix, fix: c.fix || (() => {}), fixN: c.fixN || '' }, c));

  // ---------- selected module ----------
  const seg = (list, curv, fn) => list.map(([id, n, t]) => ({ n, tint: t || '', on: id === curv ? 'on' : '', pick: () => fn(id) }));
  const ctlKind = (y) => !y ? null : ['eq', 'fx', 'levels'].includes(y.t) || (y.t === 'filter' && opt(y, 'style') === 'knob') ? 'knob' : ['fader', 'tempo', 'xfader'].includes(y.t) ? 'fader' : ['transport', 'loop', 'autofade', 'recorder', 'mic', 'pads', 'sampler'].includes(y.t) ? 'btn' : y.t === 'meter' ? 'meter' : y.t === 'platter' ? 'jog' : null;
  const patchSel = (o, msg) => setLay(patchU(sel, o), msg ? { msg, msgUndo: true } : {});
  const DK = decksUsed.map(d => [d, 'Deck ' + d, tint(d)]).concat([['M', 'Shared']]);
  const C8 = ['#5cc8ff', '#7ad6c8', '#ffc24a', '#ff8a7a', '#a99bff', '#9be36b', '#f2f2f2', '#ff7ac8'];
  let selVals = {};
  if (cur) { const top = parent || cur, idx = lay.indexOf(top), sd = scaled(cur, COLS), dd = CAT[cur.t][cur.size], locked = !!(cur.lock || (parent && parent.lock));
    const kidIdx = parent ? parent.kids.indexOf(cur) : -1;
    const sameStrip = lay.find(y => y.t === 'strip' && y.deck === cur.deck && y !== parent);
    const stripActs = parent ? [
      { n: 'Take out of the strip', go: () => setLay(lay.flatMap(y => y === parent ? [Object.assign({}, y, { kids: y.kids.filter(k => k !== cur), W: undefined, H: undefined }), Object.assign({}, cur, { nl: 1 })] : [y]).filter(y => y.t !== 'strip' || y.kids.length), { sel: cur.uid, msg: CAT[cur.t].n + ' taken out of the deck ' + parent.deck + ' strip.', msgUndo: true }) },
      { n: 'Mirror strip to deck ' + ({ A: 'B', B: 'A', C: 'D', D: 'C' }[parent.deck] || 'B'), go: () => mirror(parent) },
      { n: 'Open the strip up', go: () => setLay(lay.flatMap(y => y === parent ? y.kids.map((k, i) => Object.assign({}, k, i === 0 ? { nl: 1 } : {})) : [y]), { sel: null, msg: 'Strip opened up: its modules flow on their own now.', msgUndo: true }) }
    ] : cur.deck === 'M' ? [{ n: 'Shared modules don’t go in deck strips', go: () => {} }] : sameStrip ? [{ n: 'Add to the deck ' + cur.deck + ' strip', go: () => setLay(lay.filter(y => y !== cur).map(y => y === sameStrip ? Object.assign({}, y, { kids: y.kids.concat(Object.assign({}, cur, { at: undefined, W: undefined, H: undefined, nl: undefined })), W: undefined, H: undefined }) : y), { msg: 'Added to the deck ' + cur.deck + ' strip. The strip keeps them together.', msgUndo: true }) }] : [{ n: 'Start a deck ' + cur.deck + ' strip', go: () => setLay(lay.map(y => y === cur ? { uid: 'strip' + cur.deck + Date.now(), t: 'strip', deck: cur.deck, at: cur.at, nl: cur.nl, kids: [Object.assign({}, cur, { at: undefined, W: undefined, H: undefined, nl: undefined })] } : y), { msg: 'Deck ' + cur.deck + ' strip started. Add more deck ' + cur.deck + ' modules to it.', msgUndo: true }) }];
    const stepSz = (dw, dh) => { const q = pk_.place[top.uid]; if (!q) return; setLay(applyResize(lay0, top.uid, q.w + dw, q.h + dh), { msg: 'Now ' + Math.max(1, q.w + dw) + '×' + Math.max(1, q.h + dh) + '.', msgUndo: true }); };
    const moveTop = (dir) => { const n = lay.slice(), i = idx, j = i + dir; if (j < 0 || j >= n.length) return; [n[i], n[j]] = [n[j], n[i]]; setLay(n.map(y => y === top ? Object.assign({}, y, { at: undefined, W: undefined, H: undefined }) : y)); };
    const moveKid = (dir) => { const ks = parent.kids.slice(), i = kidIdx, j = i + dir; if (j < 0 || j >= ks.length) return; [ks[i], ks[j]] = [ks[j], ks[i]]; setLay(lay.map(y => y === parent ? Object.assign({}, y, { kids: ks }) : y)); };
    selVals = {
      selWhere: (parent ? 'In the deck ' + parent.deck + ' strip. ' : cur.deck === 'M' ? 'Shared by the whole console. ' : 'On deck ' + cur.deck + '. ') + (top.at ? 'Placed by you.' : 'Flows in order.'),
      selLocked: locked, selEditable: !locked,
      selSizes: ['s', 'm', 'l'].map(id => { const q = scaled(Object.assign({}, cur, { size: id }), COLS); return { n: SZ[id], d: q[0] + '×' + q[1], on: id === cur.size && !cur.W && !(parent && parent.W) ? 'on' : '', pick: () => setLay(mapAll(y => y.uid === cur.uid ? Object.assign({}, y, { size: id, W: undefined, H: undefined }) : y.uid === top.uid ? Object.assign({}, y, { W: undefined, H: undefined }) : null)) }; }),
      selShrunk: COLS < 12 && sd[0] < dd[0], selShrunkText: 'Smaller on this screen: ' + sd[0] + '×' + sd[1] + ' here, ' + dd[0] + '×' + dd[1] + ' on a Mac.',
      selDecks: seg(parent ? DK.filter(d => d[0] !== 'M') : DK, cur.deck, (id) => setLay(parent ? lay.map(y => y === parent ? Object.assign({}, y, { deck: id, kids: y.kids.map(k => Object.assign({}, k, { deck: id })) }) : y) : patchU(sel, { deck: id }))),
      selPinned: !!top.at, startPlace: () => self.setState({ placing: top.uid, panel: F.paged || COLS === 8 ? 'none' : null }), unpin: () => setLay(lay.map(y => y === top ? Object.assign({}, y, { at: undefined, W: undefined, H: undefined }) : y), { msg: 'It flows in order again.', msgUndo: true }),
      upN: parent ? '↑ Up in strip' : '← Earlier', dnN: parent ? '↓ Down in strip' : 'Later →', moveUp: () => parent ? moveKid(-1) : moveTop(-1), moveDn: () => parent ? moveKid(1) : moveTop(1),
      selTop: !parent, nlOn: top.nl ? 'on' : '', toggleNl: () => setLay(lay.map(y => y === top ? Object.assign({}, y, { nl: y.nl ? undefined : 1, at: undefined, W: undefined, H: undefined }) : y)),
      stripActs,
      selHasOpts: !!OPTS[cur.t], selOpts: (OPTS[cur.t] || []).map(([k, n, ch]) => ({ n, segs: seg(ch, opt(cur, k), (id) => patchSel({ opt: Object.assign({}, cur.opt || {}, { [k]: id }) })) })),
      selHasLabels: (cur.t === 'pads' && opt(cur, 'names') === 'names') || cur.t === 'sampler',
      selLabels: !(cur.t === 'pads' || cur.t === 'sampler') ? [] : Array.from({ length: Math.min(8, +opt(cur, 'count') || 8) }, (_, j) => { const md = cur.t === 'sampler' ? 'samp' : opt(cur, 'mode'), lab = (cur.opt && cur.opt.labels) || PADN[md] || PADN.cue; return { v: lab[j] || '', aria: 'Name of pad ' + (j + 1), set: (e) => { const nl = lab.slice(); nl[j] = e.target.value; setLay(patchU(sel, { opt: Object.assign({}, cur.opt || {}, { labels: nl }) })); } }; }),
      swatches: C8.map(c => ({ c, on: cur.color === c ? 'on' : '', pick: () => patchSel({ color: c }) })),
      customOn: cur.color && !C8.includes(cur.color) ? 'on' : '', customVal: cur.color || '#5cc8ff', pickCustom: (e) => patchSel({ color: e.target.value }),
      deckCol: () => patchSel({ color: null, panel: false }), deckColOn: !cur.color ? 'on' : '',
      tintWhere: seg([[false, 'Lights'], [true, 'Panel tint'], ['solid', 'Solid']], cur.panel === 'solid' ? 'solid' : !!cur.panel, (id) => patchSel({ panel: id, color: cur.color || tint(cur.deck === 'M' ? 'A' : cur.deck) })),
      selHasCtl: !!ctlKind(cur), selCtlN: { knob: 'Knob type', fader: 'Fader type', btn: 'Button type', meter: 'Meter type', jog: 'Jog wheel type' }[ctlKind(cur)] || '',
      selCtls: ctlKind(cur) ? [['', 'Pack default']].concat(CTL[ctlKind(cur)]).map(([id, n]) => ({ n, on: (cur.ctl || '') === id ? 'on' : '', pick: () => patchSel({ ctl: id || undefined }) })) : [],
      selStyles: Object.keys(STY).map(k => ({ n: k === 'theme' ? 'Pack default' : STY[k].n, tint: STY[k].sw, on: (cur.style || 'theme') === k ? 'on' : '', pick: () => patchSel({ style: k === 'theme' ? undefined : k }) })),
      selW: (pk_.place[top.uid] || {}).w || '–', selH: (pk_.place[top.uid] || {}).h || '–',
      wUp: () => stepSz(1, 0), wDn: () => stepSz(-1, 0), hUp: () => stepSz(0, 1), hDn: () => stepSz(0, -1),
      halfScreen: () => { const half = COLS * LR / 2; setLay(applyResize(lay0, top.uid, Math.ceil(COLS / 2), LR, [0, 0]), { msg: 'Half the screen: ' + Math.ceil(COLS / 2) + '×' + LR + '. Anything in the way moved aside.', msgUndo: true }); },
      wholeScreen: () => setLay(applyResize(lay0, top.uid, COLS, LR, [0, 0]), { msg: 'Whole screen. Everything else moved below the live screen; take it off or keep it for scrolling.', msgUndo: true }),
      lockOn: top.lock ? 'on' : '', lockModN: parent ? (parent.lock ? 'Unlock the strip' : 'Lock the strip') : cur.lock ? 'Unlock' : 'Lock it',
      toggleModLock: () => setLay(lay.map(y => y === top ? Object.assign({}, y, { lock: y.lock ? undefined : 1 }) : y), { msg: (top.lock ? 'Unlocked.' : 'Locked. Tidy and placing will leave it alone.'), msgUndo: true }),
      remove: () => setLay(parent ? lay.map(y => y === parent ? Object.assign({}, y, { kids: y.kids.filter(k => k !== cur), W: undefined, H: undefined }) : y).filter(y => y.t !== 'strip' || y.kids.length) : lay.filter(y => y !== cur), { sel: null, msg: CAT[cur.t].n + ' taken off. Nothing else changed.', msgUndo: true })
    };
  }
  const mirror = (s) => { const to = { A: 'B', B: 'A', C: 'D', D: 'C' }[s.deck] || 'B'; const id = 'strip' + to + Date.now(); const [w] = dimsOf(s, COLS);
    const copy = Object.assign({}, s, { uid: id, deck: to, lock: undefined, kids: s.kids.map((k, i) => Object.assign({}, k, { uid: id + 'k' + i, deck: to })) });
    if (s.at) copy.at = [COLS - s.at[0] - (s.W || w), s.at[1]];
    setLay(lay.filter(y => !(y.t === 'strip' && y.deck === to)).concat(copy), { msg: 'Deck ' + s.deck + ' strip mirrored to deck ' + to + (lay.some(y => y.t === 'strip' && y.deck === to) ? ', replacing the old one.' : '.'), msgUndo: true }); };

  // ---------- panel ----------
  const isBuild = view === 'build', isPick = view === 'pick';
  let pkind = isBuild ? (st.panel === 'none' ? null : st.panel || (!('panel' in st) && P.panel) || (cur ? 'mod' : (form === 'desktop' ? 'add' : null))) : null;
  if (placing) pkind = form === 'desktop' ? (cur ? 'mod' : 'add') : null;
  const panelTitle = { add: 'Modules', mod: cur ? CAT[cur.t].n + (cur.deck !== 'M' ? ' · deck ' + cur.deck : '') : '', look: 'Look', checks: okChecks ? 'Checks: all clear' : 'Checks: ' + checks.length + ' to look at' }[pkind] || '';
  const closePanel = () => self.setState({ panel: null, sel: null, dpick: null });
  const addDeck = F.paged && pg ? pg : (st.addDeck || 'A');
  const groups = ['Deck', 'Mixer', 'Show', 'Library'];

  // ---------- picker ----------
  const cards = CONS.filter(c => c.form === form).map(c => { const items = c.lay || fromPreset(c.pre, CF[c.form], CLR[c.form], c.id), cols = CF[c.form], lr = CLR[c.form]; const p0 = pagesFor(items, cols)[0] || null, r = pack(onPage(items, p0), cols, lr, null);
    const rects = []; const td = TH[c.theme].D;
    onPage(items, p0).forEach(x => { const pp = r.place[x.uid]; if (!pp) return; (x.t === 'strip' ? x.kids.map(k => [k, r.kids[k.uid]]) : [[x, pp]]).forEach(([k, q]) => rects.push({ l: (q.c / cols * 100 + .4).toFixed(2), t: (q.r / lr * 100 + .6).toFixed(2), w: (q.w / cols * 100 - .8).toFixed(2), h: (q.h / lr * 100 - 1.2).toFixed(2), c: td[k.deck] || 'rgba(200,210,230,.55)' })); });
    const n = items.reduce((a, x) => a + (x.t === 'strip' ? x.kids.length : 1), 0);
    const nAll = []; items.forEach(x => x.t === 'strip' ? x.kids.forEach(k => nAll.push(k)) : nAll.push(x));
    const dks = ['A', 'B', 'C', 'D'].filter(d => nAll.some(k => k.deck === d));
    const play = dks.every(d => nAll.some(k => k.t === 'transport' && k.deck === d));
    return { name: c.name, ar: (cols * (cols === 4 ? 1.5 : 1.25)) + ' / ' + lr, rects, meta: TH[c.theme].n + ' · ' + dks.length + ' decks · ' + n + ' modules · ' + (c.last === 'never' ? 'not used live yet' : 'live ' + c.last), chk: play ? '✓ ready' : '⚠ check', chkC: play ? '#5fd39a' : '#ffc24a',
      edit: () => self.setState({ view: 'build', con: c.id, conName: c.name, lay: items, theme: c.theme, text: c.text, light: c.light, clicks: c.clicks, pack: c.pack, dcol: c.dcol, decks: c.decks, sel: null, prev: null, msg: null, tidy: false, placing: null }),
      live: () => self.setState({ con: c.id, conName: c.name, lay: items, theme: c.theme, text: c.text, light: c.light, clicks: c.clicks, pack: c.pack, dcol: c.dcol, decks: c.decks, pre: true, from: 'pick' }) }; });
  const otherN = CONS.filter(c => c.form !== form).length;

  // ---------- live ----------
  const locked = st.locked ?? (mode0 === 'live');
  const holdPct = Math.round((st.hold || 0) * 100);
  const endHold = () => { self.stopHold(); if ((self.state.hold || 0) < 1) self.setState({ hold: 0 }); };

  self._save = { id: conId || st.con, name: consoleName, form, theme: v, pack: packId, lay: lay0, dcol: st.dcol, decks: st.decks, text: st.text, light: st.light, clicks: st.clicks, view };
  return {
    W, H, bg: T.bg, lcd: T.lcd, ts: st.text === 'l' ? 1.25 : 1, COLS, LR, rowH, ggap: F.ggap, F,
    amb: T.vars + (st.hc ? ';--dj-label:var(--dj-ink)' : '') + ';--amb-light-x:' + lx.toFixed(2) + ';--amb-light-y:' + ly.toFixed(2),
    padMain: isBuild ? F.padB : isLive ? F.padL : F.padO, gapMain: isLive ? 10 : form === 'phone' ? 8 : 12,
    isBuild, isLive, isPick, showGrid: isBuild || isLive, gridAria: isLive ? 'Live console' : 'Your console', gridScroll: isLive ? 'hidden' : 'auto', gridPad: isBuild ? '6px 6px 14px' : '0',
    consoleName,
    mods, frames, ghosts, showFold: isBuild, foldY: 6 + LR * F.rowH + (LR - 1) * F.ggap + F.ggap / 2 - 1,
    foldText: 'Live screen ends here · ' + emptyCells + ' empty cells' + (emptyCells ? ' · Tidy fills them' : ''), showHinge: COLS === 8,
    themes: seg(Object.keys(TH).map(k => [k, TH[k].n]), v, (id) => self.setState({ theme: id })),
    packs: Object.keys(PACKS).map(k => ({ n: PACKS[k].n, d: PACKS[k].d, on: k === packId ? 'on' : '', pick: () => self.setState({ pack: k, theme: PACKS[k].theme || self.state.theme, msg: PACKS[k].n + ' pack on. Modules you styled yourself keep their own look.', msgUndo: false }) })),
    lights: seg([['fixed', 'Fixed'], ['tilt', 'Tilt'], ['pointer', 'Pointer']], light, (id) => { self.setState({ light: id }); if (id === 'tilt') self.startSway(); else self.stopSway(); }),
    clicksSeg: seg([[true, 'On'], [false, 'Off']], st.clicks ?? true, (id) => self.setState({ clicks: id })),
    textSeg: seg([['n', 'Normal'], ['l', 'Large']], st.text || 'n', (id) => self.setState({ text: id })),
    hcSeg: seg([[false, 'Theme'], [true, 'High contrast']], !!st.hc, (id) => self.setState({ hc: id })),
    deckCountSeg: seg([[2, '2'], [4, '4']], deckCount, (id) => self.setState({ decks: id })),
    deckSw: decksUsed.map(d => ({ n: d, c: tint(d), on: st.dpick === d ? 'on' : '', pick: () => self.setState({ panel: 'look', dpick: d, sel: null }) })),
    dpickOn: !!st.dpick, dpickN: st.dpick || '', dpickVal: tint(st.dpick || 'A'),
    dpickSw: C8.map(c => ({ c, on: dcol[st.dpick] === c ? 'on' : '', pick: () => self.setState({ dcol: Object.assign({}, st.dcol || {}, { [st.dpick]: c }) }) })),
    dpickAny: (e) => self.setState({ dcol: Object.assign({}, st.dcol || {}, { [st.dpick]: e.target.value }) }),
    dpickReset: () => { const o = Object.assign({}, st.dcol || {}); delete o[st.dpick]; self.setState({ dcol: o }); },
    pagesShort: pgList.filter(Boolean).map(p => ({ n: p, tint: tint(p), on: p === pg ? 'on' : '', pick: () => self.setState({ page: p, addDeck: p }) })),
    pages: pgList.filter(Boolean).map(p => ({ n: 'Deck ' + p, tint: tint(p), on: p === pg ? 'on' : '', pick: () => self.setState({ page: p }) })),
    presets: seg(PRESETS, st.preset, (id) => self.setState({ prev: self.state.lay || lay, lay: fromPreset(id, COLS, LR, id + Date.now()), preset: id, sel: null, placing: null, tidy: false, msg: 'Started from ' + PRESETS.find(p => p[0] === id)[1] + '. Your old layout is one Undo away.', msgUndo: true })),
    chkLabel: okChecks ? (form === 'phone' ? '✓' : '✓ Checks') : '⚠ ' + checks.length + (form === 'phone' ? '' : checks.length === 1 ? ' check' : ' checks'), chkColor: okChecks ? '#5fd39a' : '#ffc24a',
    openChecks: () => self.setState({ panel: 'checks', sel: null }), openLook: () => self.setState({ panel: 'look', sel: null }), openAdd: () => self.setState({ panel: 'add', sel: null }),
    startTidy: () => self.setState({ tidy: true, sel: null, placing: null, panel: form === 'desktop' ? null : 'none' }), tidyOn,
    tidyText: Object.keys(pk_.grown).length + ' modules grow into the empty cells. Locked modules stay as they are.',
    tidyCancel: () => self.setState({ tidy: false, panel: null }),
    tidyKeep: () => { const kept = lay.map(x => { const p = pk_.place[x.uid]; return p && !x.lock && shown.includes(x) ? Object.assign({}, x, { at: [p.c, p.r], W: p.w, H: p.h }) : x; }); setLay(kept, { tidy: false, panel: null, msg: 'Tidied. Everything is placed where you see it now.', msgUndo: true }); },
    placingOn: !!placingE, placingName: placingE ? (placingE.parent || placingE.k.t === 'strip' ? 'the deck ' + (placingE.parent || placingE.k).deck + ' strip' : CAT[placingE.k.t].n) : '', placeCancel: () => self.setState({ placing: null, panel: null }),
    panelOn: !!pkind, scrimOn: !!pkind && form !== 'desktop' && form !== 'ipad', panelTitle, panelClose: !(form === 'desktop' && pkind === 'add'), panelCloseN: form === 'desktop' ? '‹ Modules' : 'Done', closePanel,
    pk: { add: pkind === 'add', mod: pkind === 'mod' && !!cur, look: pkind === 'look', checks: pkind === 'checks' },
    addDecks: seg(DK.map(d => [d[0], d[0] === 'M' ? 'Shared' : d[0], d[2]]), addDeck, (id) => self.setState({ addDeck: id })),
    palette: groups.map(g => ({ n: g, items: Object.keys(CAT).filter(t => CAT[t].g === g).map(t => ({ n: CAT[t].n, sub: CAT[t].sub, add: () => { const uid = t + Date.now(), d = SHARED.includes(t) ? 'M' : addDeck === 'M' ? 'A' : addDeck; setLay(lay.concat({ uid, t, deck: d, size: 'm' }), { sel: uid, panel: null, msg: CAT[t].n + ' added' + (d === 'M' ? ' (shared)' : ' to deck ' + d) + '. Tap Place to put it exactly where you want.', msgUndo: true }); } })) })),
    selWhere: '', selLocked: false, selEditable: true, selSizes: [], selShrunk: false, selShrunkText: '', selDecks: [], selPinned: false, upN: '', dnN: '', selTop: true, nlOn: '', stripActs: [], selHasOpts: false, selOpts: [], selHasLabels: false, selLabels: [], swatches: [], customOn: '', customVal: '#5cc8ff', deckColOn: '', tintWhere: [], lockOn: '', lockModN: '',
    selStyles: [], selHasCtl: false, selCtlN: '', selCtls: [], selW: '', selH: '', wUp: () => {}, wDn: () => {}, hUp: () => {}, hDn: () => {}, halfScreen: () => {}, wholeScreen: () => {},
    startPlace: () => {}, unpin: () => {}, moveUp: () => {}, moveDn: () => {}, toggleNl: () => {}, pickCustom: () => {}, deckCol: () => {}, toggleModLock: () => {}, remove: () => {},
    ...selVals,
    checks: checkView,
    toPick: () => self.setState({ view: 'pick', sel: null, panel: null, placing: null, tidy: false }),
    newConsole: () => self.setState({ view: 'build', con: 'c' + Date.now(), conName: 'New console', lay: fromPreset(PRESETS[0][0], COLS, LR, 'n' + Date.now()), preset: PRESETS[0][0], sel: null, prev: null, msg: 'New console from ' + PRESETS[0][1] + '. Change anything; it saves as you go.', msgUndo: false }),
    otherScreens: otherN + ' more consoles are saved for other screens (Duo, phone, Mac). Each screen keeps its own layouts.',
    cards,
    flow: [{ k: '1 · BUILD', n: 'Build or edit', t: 'Lay out modules on the grid. The dashed line shows the bottom of the live screen, so empty space is easy to see and Tidy can fill it.' },
      { k: '2 · PICK', n: 'Pick a console', t: 'Each screen keeps its own consoles: this Mac, the Duo open or closed, a phone.' },
      { k: '3 · GO LIVE', n: 'Check, then go live', t: 'Checks run first (Play on every deck, a way to load songs, nothing below the screen). Then full screen: no sidebar, only the console.' },
      { k: '4 · LEAVE', n: 'Leave on purpose', t: 'Locked by default: press and hold to unlock, then confirm. Stay live is the big button. The music keeps playing either way.' }],
    askLive: () => self.setState({ pre: true, from: 'build', sel: null, panel: null }),
    preOn: !!st.pre, preName: consoleName, preChecks: checkView.concat([{ ic: '🎧', col: 'var(--dj-label)', t: DJ.outputNote() }]),
    preLockSeg: seg([[true, 'On'], [false, 'Off']], st.plock ?? true, (id) => self.setState({ plock: id })),
    preRecSeg: seg([[false, 'Off'], [true, 'On']], !!st.prec, (id) => self.setState({ prec: id })),
    preCancel: () => self.setState({ pre: false }),
    goLive: () => { DJ.goLive(!!st.prec); self.setState({ pre: false, view: 'live', locked: st.plock ?? true, rec: !!st.prec, exit: null, sel: null, panel: null, msg: null }); },
    hasTag: !!P.tag, screenTag: P.tag || '',
    setTime: DJ.setTime(), recOn: isLive && DJ.rec(),
    dimSeg: seg([[1, '100%'], [.7, '70%'], [.45, '45%']], st.dim || 1, (id) => self.setState({ dim: id })), dim: isLive ? (st.dim || 1) : 1,
    lockLabel: locked ? '🔒 Locked' : '🔓 Unlocked', lockColor: locked ? 'var(--dj-ink)' : '#ffc24a', lockAria: locked ? 'Console locked. Tap to unlock.' : 'Console unlocked. Tap to lock.',
    toggleLock: () => locked ? self.setState({ exit: 'hold', hold: 0, unlockOnly: true }) : self.setState({ locked: true }),
    spkLabel: DJ.spkLabel(form), spkColor: DJ.spkOn() ? 'var(--dj-lume)' : 'var(--dj-ink)', openSpk: () => DJ.openSpeakers(),
    leaveLabel: form === 'phone' ? 'Leave' : 'Leave live', askLeave: () => self.setState({ exit: locked ? 'hold' : 'confirm', hold: 0, unlockOnly: false }),
    holdOn: isLive && st.exit === 'hold', confirmOn: isLive && st.exit === 'confirm', holdPct, holdText: holdPct >= 100 ? 'unlocked' : holdPct > 0 ? holdPct + '%' : '1.5 seconds',
    holdStart: () => { self.stopHold(); self.setState({ hold: 0 }); const t0 = Date.now(); self._hold = setInterval(() => { const p = Math.min(1, (Date.now() - t0) / 1500); if (p >= 1) { self.stopHold(); self.setState({ hold: 0, locked: false, exit: self.state.unlockOnly ? null : 'confirm', msg: self.state.unlockOnly ? 'Unlocked. Lock again from the bar.' : null, msgUndo: false }); } else self.setState({ hold: p }); }, 40); },
    holdEnd: endHold,
    exitCancel: () => { self.stopHold(); self.setState({ exit: null, hold: 0 }); },
    leaveKeep: () => self.setState({ exit: null, view: st.from || (mode0 === 'live' ? 'pick' : mode0), msg: 'Left live at ' + DJ.setTime() + '. The decks are still playing. Logged.', msgUndo: false, backLive: true }),
    leaveStop: () => DJ.stopAll() || self.setState({ exit: null, view: st.from || (mode0 === 'live' ? 'pick' : mode0), msg: 'Left live at ' + DJ.setTime() + '. Decks stopped. Logged.', msgUndo: false, backLive: true }),
    resumeLive: () => self.setState({ view: 'live', msg: null, backLive: false, locked: true }),
    msgOn: !!st.msg && view !== 'live', msg: st.msg || '', canUndo: !!st.msgUndo && !!st.prev, backLive: !!st.backLive && view !== 'live',
    undo: () => self.setState({ lay: st.prev, prev: null, msg: 'Undone.', msgUndo: false }), hideMsg: () => self.setState({ msg: null, backLive: false }),
    move: (e) => { if ((self.state.light || 'fixed') !== 'pointer' || self._mv) return; const el = e.currentTarget, cx = e.clientX, cy = e.clientY; self._mv = true;
      requestAnimationFrame(() => { self._mv = false; const r = el.getBoundingClientRect(); self.setState({ lx: Math.max(-1, Math.min(1, ((cx - r.left) / r.width - .5) * 2.2)), ly: Math.max(-1, Math.min(1, ((cy - r.top) / r.height - .5) * 2.2)) }); }); }
  };
}
}

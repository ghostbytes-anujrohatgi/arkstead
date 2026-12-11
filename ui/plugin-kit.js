// Arkstead plugin kit. A plugin's page includes it with <script src="/plugin-kit.js"></script> and then uses
// window.arkstead. The page runs in a sandboxed frame: it can't read Arkstead's page, so everything goes
// through these messages, and Arkstead checks the plugin's permissions on every one.
(() => {
  const pending = new Map(), subs = {};
  let filled = false;        // Arkstead made this page fill the whole window (phones have no page full screen)
  subs.fill = [d => { filled = !!(d && d.on); dispatchEvent(new Event("resize")); fsTell(); }];
  let n = 0;
  const call = (op, args) => new Promise((res, rej) => {
    const id = ++n; pending.set(id, { res, rej });
    parent.postMessage({ ark: 1, id, op, args: args || {} }, "*");
  });
  addEventListener("message", e => {
    if (e.source !== parent) return;
    const m = e.data || {};
    if (!m.ark) return;
    if (m.reply) { const p = pending.get(m.reply); if (!p) return; pending.delete(m.reply); m.error ? p.rej(new Error(m.error)) : p.res(m.result); }
    else if (m.event === "tvcmd") apCmd(m.data || {});
    else if (m.event) {
      const data = m.event === "tv" ? apState(m.data) : m.data;
      (subs[m.event] || []).forEach(f => { try { f(data); } catch (er) { console.error(er); } });
    }
  });
  const isFs = () => !!(document.fullscreenElement || document.webkitFullscreenElement || filled);
  const fsTell = () => (subs.fullscreen || []).forEach(f => { try { f(isFs()); } catch (er) { console.error(er); } });
  ["fullscreenchange", "webkitfullscreenchange"].forEach(ev => document.addEventListener(ev, fsTell));
  const emit = (event, data) => (subs[event] || []).forEach(f => { try { f(data); } catch (er) { console.error(er); } });

  // ---- AirPlay from this device (Safari on iPhone, iPad, Mac). Safari opens its AirPlay list only from a tap on the
  // page that has the video, so the video is here, in the plugin's frame: ark.tv.airplay() is called straight from the
  // plugin's tap and opens Apple's list at once. The video was prepared before (ark.tv.prepare), so the TV usually
  // starts as soon as it's picked. Arkstead's page follows this video's time (it reports about once a second).
  const canAirPlay = !!window.WebKitPlaybackTargetAvailabilityEvent;
  const AP = { v: null, src: "", on: false, wireless: false, picking: 0, err: "", st: null, timer: 0, playingSent: "", chosenSent: "" };
  const apInfo = () => ({ here: canAirPlay, on: AP.on, wireless: AP.wireless, playing: !!(AP.v && !AP.v.paused && !AP.v.ended && AP.v.readyState > 2 && AP.wireless),
    picking: AP.picking && !AP.wireless && Date.now() - AP.picking < 90000 ? AP.picking : 0, error: AP.err });
  const apMine = st => st && st.on && st.target && st.target.kind === "phone";
  function apState(st) {               // the host's TV state, with this frame's AirPlay video in it
    if (st && st.prepared && st.prepared.hls && !AP.on) apSrc(st.prepared.hls);
    if (apMine(st)) { if (st.hls) apSrc(st.hls); }
    else if (AP.on && st) apOff();         // stopped, or another way to the TV took over
    AP.st = st;
    return st && (st.on || st.prepared) ? Object.assign({}, st, { airplay: apInfo() }) : st;
  }
  const apNotify = () => emit("tv", AP.st && AP.st.on ? Object.assign({}, AP.st, { airplay: apInfo() }) : Object.assign({}, AP.st || { on: false }, { airplay: apInfo() }));
  function apVideo() {
    if (AP.v) return AP.v;
    const v = AP.v = document.createElement("video");
    v.setAttribute("x-webkit-airplay", "allow"); v.setAttribute("playsinline", ""); v.preload = "auto";
    v.style.cssText = "position:fixed;width:1px;height:1px;opacity:0;pointer-events:none;left:0;bottom:0";
    document.body.append(v);
    v.addEventListener("webkitcurrentplaybacktargetiswirelesschanged", () => {
      AP.wireless = !!v.webkitCurrentPlaybackTargetIsWireless;
      if (AP.wireless) {                 // picked in Apple's list: the TV plays (sound only there, never on this device)
        AP.picking = 0; AP.err = ""; v.muted = false; v.play().catch(() => {});
        if (AP.chosenSent !== AP.src) { AP.chosenSent = AP.src; call("tv", { do: "mark", what: "tv_chosen" }).catch(() => {}); }
      } else if (AP.on) { v.pause(); }
      apNotify(); apReport();
    });
    ["playing", "pause", "ended", "seeked", "waiting", "canplay"].forEach(ev => v.addEventListener(ev, () => {
      if (ev === "playing" && AP.wireless && AP.playingSent !== AP.src) { AP.playingSent = AP.src; call("tv", { do: "mark", what: "tv_playing" }).catch(() => {}); }
      apNotify(); apReport();
    }));
    v.addEventListener("error", () => { if (AP.on && v.getAttribute("src")) { AP.err = "The TV video didn't load. Tap AirPlay again, or Stop."; apNotify(); } });
    return v;
  }
  function apSrc(hls) {
    if (!hls || !canAirPlay) return;
    const v = apVideo();
    if (AP.src === hls) return;
    AP.src = hls; AP.err = "";
    v.src = hls; v.load();
    if (AP.wireless) v.play().catch(() => {});        // the next song: the TV goes on to it
  }
  function apOff() {
    AP.on = false; AP.picking = 0; clearInterval(AP.timer);
    const v = AP.v; if (!v) return;
    try { v.pause(); v.removeAttribute("src"); v.load(); } catch (e) {}
    AP.src = "";
  }
  function apReport() {
    const v = AP.v; if (!AP.on || !v) return;
    call("tv", { do: "tick", t: v.currentTime || 0, playing: !v.paused && !v.ended, wireless: AP.wireless }).catch(() => {});
  }
  function apCmd(c) {                  // play / pause / seek pressed on Arkstead's player: this video does it
    const v = AP.v; if (!v || !AP.on) return;
    if (c.do === "seek" && isFinite(c.t)) v.currentTime = c.t;
    else if (c.do === "play" && AP.wireless) v.play().catch(() => {});
    else if (c.do === "pause") v.pause();
  }
  function airplay(name) {             // call it straight from a tap (no await before it)
    if (!canAirPlay) return Promise.reject(new Error("This browser can't AirPlay video. Open Karaoke in Safari on an iPhone, iPad or Mac."));
    const v = apVideo();
    AP.on = true; AP.picking = Date.now(); AP.err = "";
    try { v.webkitShowPlaybackTargetPicker(); } catch (e) {}
    if (!AP.wireless) {                // this tap also lets the video play later, when the TV is picked (muted until then)
      v.muted = true;
      v.play().then(() => { if (!AP.wireless) v.pause(); }).catch(() => {});
    }
    clearInterval(AP.timer); AP.timer = setInterval(apReport, 1000);
    apNotify();
    return call("tv", { do: "start", target: { kind: "phone", name } })
      .then(st => apState(st))
      .catch(e => { AP.on = false; AP.picking = 0; clearInterval(AP.timer); apNotify(); throw e; });
  }
  const on = (event, fn) => { (subs[event] = subs[event] || []).push(fn); call("subscribe", { event }).catch(() => {}); };
  const ask = (fn, args) => call("ask", { fn, args });
  window.arkstead = {
    // your plugin's own server part: GET / POST /api/plugins/<id>/<name>
    get: (name, params) => call("get", { name, params }),
    post: (name, body) => call("post", { name, body }),
    // reading the library ("index:read"); private songs are never included
    search: (query, offset = 0, limit = 100) => ask("search", { query, offset, limit }),
    track: path => ask("track", { path }),
    lyrics: path => ask("lyrics", { path }),
    // songs that have lyrics: {songs: [{path, title, artist, album, folder, secs, synced, why, line}], total}. q also matches the
    // words of the songs (why: "title" | "artist" | "album" | "lyrics", line: the lyric line); title and artist come first.
    // opts.group "albums" / "artists": those instead ({albums: [{folder, album, artist, year, ready, words}]} / {artists: [...]}), opts.artist: one artist's
    lyricSongs: (q = "", limit = 300, opts = {}) => ask("lyric_songs", Object.assign({ q, limit }, opts)),
    lyricAlbum: folder => ask("lyric_album", { folder }),
    cover: path => ask("cover", { path }),                   // the song's album cover: {data: "data:image/jpeg;base64,…"} or null
    // a video of the same song that's already in the library (matched by title and artist): {path, title, bytes, secs} or null.
    // Play it with streamUrl(path). max_bytes: skip bigger files.
    musicVideo: (path, maxBytes) => ask("music_video", { path, max_bytes: maxBytes || 0 }),    // one album's songs in order, each {lyrics: "synced" | "words" | "none"}
    // playing ("play")
    // a URL the page can play: Arkstead reads the song and hands it over (the page itself can't reach the network)
    songData: async path => (await call("audio", { path })).data,    // the song's bytes as an ArrayBuffer (for Web Audio decks)
    streamUrl: async path => { const a = await call("audio", { path }); return URL.createObjectURL(new Blob([a.data], { type: a.type || "audio/mpeg" })); },
    player: {
      current: () => call("player", { do: "current" }),
      play: () => call("player", { do: "play" }),
      pause: () => call("player", { do: "pause" }),
      stop: () => call("player", { do: "stop" }),          // end the song: Arkstead's player closes, onTrack(null) follows
      seek: t => call("player", { do: "seek", t }),
      playSongs: (paths, start = 0) => call("player", { do: "playSongs", paths, start }),   // replace the queue with these songs
      onTrack: fn => on("track", fn),          // the song changed: {path, title, artist, album, secs} or null
      onTime: fn => on("time", fn),            // about four times a second while it plays: {t, playing}
      onState: fn => on("state", fn),          // {playing}
    },
    // recording ("audio:record"): Arkstead records this Mac's audio inputs for the plugin, into the plugin's own folder.
    // Files are named by paths inside that folder ("Sessions/x/Takes/Sax 20261209-101500.flac"), never full paths.
    audio: {
      inputs: (again = false) => ask("audio_inputs", { again }),      // {devices: [{index, name, rate, channels, builtin, usb}], status}
      status: () => ask("audio_status"),                              // {state, levels: [{db, hold, clips}], secs, t0, mine, by, …}
      monitor: (device, on = true) => ask("audio_monitor", { device, on }),
      record: (device, tracks, folder) => ask("audio_record", { device, tracks, folder }),   // tracks: [{id, inputs: [0] or [0, 1]}]
      stop: (monitorAfter = true) => ask("audio_stop", { monitor_after: monitorAfter }),     // {files: [{tag, file, secs, clips, wave, …}], t0}
      wave: file => ask("audio_wave", { file }),
      mixdown: opts => ask("audio_mixdown", opts),     // {tracks: [{file, gain_db, pan, start, channels}], name, folder, rate}
      data: async file => (await call("ownAudio", { file })).data,                           // an ArrayBuffer (for Web Audio)
      url: async file => { const a = await call("ownAudio", { file }); return URL.createObjectURL(new Blob([a.data], { type: a.type || "audio/flac" })); },
      setAside: (file, what) => call("setAside", { file, what }),    // Arkstead asks you, then it goes to its Trash (undo in Decisions)
    },
    // "publish": Arkstead asks you, then links the file into the library. Resolves false if you said no.
    publish: (file, info) => call("publish", { file, info }),        // info: {title, artist, album, year, track}
    // Arkstead's own pop-overs and page
    // speakers on the home network ("speakers"): Arkstead's server sends the page's sound on (AirPlay, about 2 s behind)
    speakers: {
      list: (fresh = false) => ask("speakers_list", { fresh }),                     // {ready, setup, speakers: [{id, name, model, kind, computer}]}
      start: (ids, rate, volume) => ask("speakers_start", { ids, rate, volume }),   // -> {id, speakers: [{id, name, state, msg}]}
      send: (id, seq, data) => ask("speakers_send", { id, seq, data }),             // data: base64 of 16-bit stereo PCM at the start rate
      status: id => ask("speakers_status", { id }),
      stop: id => ask("speakers_stop", { id }),
    },
    // microphones ("mic"): Arkstead's page listens to the inputs you pick (USB, Bluetooth, built-in, one input of an
    // interface) and hands the page short slices of sound while its page shows. Nothing is recorded or kept.
    mic: {
      list: () => call("mic", { do: "list" }),                    // [{id, name, kind: "usb"|"bluetooth"|"builtin"|"other"}]
      open: (device, channel = -1) => call("mic", { do: "open", device, channel }),   // -> {id, name, channels, latencyMs, rate}
      close: id => call("mic", { do: "close", id }),
      where: () => call("mic", { do: "where" }),           // {secure, url (the https address or null), ios, live}
      resume: () => call("mic", { do: "resume" }),         // after a tap: start listening if the phone held it back
      goSecure: () => call("mic", { do: "secure" }),       // open this page on Arkstead's https address (phones need it for mics)
      onFrame: fn => on("mic", fn),            // ~40 a second per open mic: {id, t (song seconds or null), playing, rate, wave: Float32Array, spec: Uint8Array}
      onGone: fn => on("micgone", fn),         // {id}: unplugged or switched off
    },
    // Songs kept on this phone for a weak signal ("play"): the audio (a lighter AAC copy), lyrics and scoring tunes.
    // Arkstead's player uses the copy first, then streams. Only on https or on the Mac itself; private songs never.
    offline: {
      status: () => call("offline", { do: "status" }),     // {ok, why, songs: [{path, title, artist, secs, bytes}], bytes, quota, usage, light, lightNow, job}
      sources: () => call("offline", { do: "sources" }),   // {queue: [{path, title, artist, secs}], playlists: [{id, name, count}]}
      playlist: id => call("offline", { do: "playlist", id }),   // {songs: [...]} (the owner's cassettes)
      add: items => call("offline", { do: "add", items }), // [{path, title, artist, secs}]: copies them in the background
      remove: paths => call("offline", { do: "remove", paths }),
      clear: () => call("offline", { do: "clear" }),
      light: mode => call("offline", { do: "light", mode }),     // streaming: "auto" | "on" (lighter AAC) | "off" (as it is)
      estimate: secs => Math.round((+secs || 240) * 160 * 1000 / 8) + 40000,      // bytes for one song's copy
      onProgress: fn => on("offline", fn),                 // {done, total, now, errors, finished}
    },
    // Show on TV ("tv"): the song that's playing, with its lyrics, on a TV on the home network. Arkstead's own player
    // keeps going here, muted, following the TV, so ark.player, onTime and the mics stay in step with what the TV plays.
    tv: {
      screens: (fresh = false) => call("tv", { do: "screens", fresh }),   // {screens: [{kind: "airplay"|"cast"|"dlna", id, name, model, needs_pair}], notes,
                                                                          //  setup: "" | "missing" | "no-cast", can_setup, here_airplay (this browser has
                                                                          //  Safari's AirPlay picker), phone_link: {url, short, network, qr_svg}}
      start: target => call("tv", { do: "start", target }),            // target {kind, id} or {kind: "browser"} (Cast and DLNA screens: kind and id from screens)
      stop: () => call("tv", { do: "stop" }).then(st => { apOff(); return apState(st); }),
      state: () => call("tv", { do: "state" }).then(apState),          // {on, target, song, ready, error, stage: {step, done, total, secs}, airplay, ...}
      // AirPlay from this device (Safari): prepare() when the TV list opens or the song changes (the video is made
      // ahead: {on: false, prepared: {...}}), then airplay(name) straight from a tap: it opens Apple's AirPlay list.
      canAirPlay,
      prepare: () => call("tv", { do: "prepare" }).then(apState),
      airplay,
      airplayState: apInfo,
      pair: (id, pin) => call("tv", { do: "pair", id, pin }),         // Apple TVs that ask: first without pin (the TV shows one), then with it
      live: data => call("tv", { do: "live", data }),                 // scores for the TV page: {singers: [{name, color, score, streak, level}]}
      onState: fn => on("tv", fn),                                      // the TV session changed (started, ready, error, stopped)
    },
    // Guests' song queue ("guests"): guests join from their phones with a QR code; the host runs the queue here.
    party: {
      view: (since, wait) => call("party", { do: "view", since, wait }),   // {on, rev, queue, now, settings, join: {url, short, qr_svg}, guests}
      act: (action, args) => call("party", { do: "act", action, args }),   // guests-start, guests-end, next, skip, up, down, move, remove, clear, settings,
                                                                            // add {path | paths: [...], next: Play next, album: its name}
    },
    // Something failed because a permission isn't approved yet ("… didn't ask for “tv”"): Arkstead shows the owner the
    // same Approve dialog as Settings › Plugins, right here, and applies it in place (no reload). Anyone else is told to
    // ask the owner. -> {approved, message}
    askApproval: perm => call("approve", { perm }),
    needsApproval: e => /didn't ask for|and approve “/.test((e && e.message) || String(e || "")),
    onApproved: fn => on("approved", fn),        // the owner approved more for this plugin: {permissions}
    // The AirPlay & Cast parts on the Mac (for "tv" and "speakers"): the owner sets them up with one button.
    helpers: {
      status: () => call("helpers", { do: "status" }),    // {can_setup, needed: "" | "missing" | "no-cast", tv, speakers, running, step, error}
      setup: () => call("helpers", { do: "setup" }),      // asks the owner, then runs in the background -> {started, message}
      onDone: fn => on("helpers", fn),                    // {done, error}
    },
    toast: text => call("toast", { text }),
    confirm: (msg, ok) => call("confirm", { msg, ok }),
    openSearch: q => call("openSearch", { q }),
    openLyrics: () => call("openLyrics"),     // Arkstead's own Lyrics panel for the song playing ("play")
    // Full screen: the browser's own where it has one for pages; where it hasn't (iPhone Safari) or doesn't answer,
    // Arkstead makes this page fill the whole window (its bars hidden) and isFullscreen() says so.
    fullscreen: async () => {
      const el = document.documentElement, go = el.requestFullscreen || el.webkitRequestFullscreen;     // older Safari: webkit…
      if (go) {
        try { await Promise.race([Promise.resolve(go.call(el)), new Promise((_, no) => setTimeout(() => no(new Error("no answer")), 1500))]); if (isFs()) return; }
        catch (e) {}
      }
      return call("fullscreen");
    },
    exitFullscreen: () => filled ? call("exitFullscreen") : document.fullscreenElement ? document.exitFullscreen()
      : document.webkitFullscreenElement ? document.webkitExitFullscreen() : call("exitFullscreen"),
    isFullscreen: () => isFs(),                 // also true while Arkstead fills the window with this page (iPhone)
    onFullscreen: fn => { (subs.fullscreen = subs.fullscreen || []).push(fn); },     // fn(true/false) when that changes
    close: () => call("close"),
    theme: () => call("theme"),                // Arkstead's colours and font, to look like the rest of the app
    on,
  };
})();

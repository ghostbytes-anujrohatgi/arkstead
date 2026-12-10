// Arkstead plugin kit. A plugin's page includes it with <script src="/plugin-kit.js"></script> and then uses
// window.arkstead. The page runs in a sandboxed frame: it can't read Arkstead's page, so everything goes
// through these messages, and Arkstead checks the plugin's permissions on every one.
(() => {
  const pending = new Map(), subs = {};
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
    else if (m.event) (subs[m.event] || []).forEach(f => { try { f(m.data); } catch (er) { console.error(er); } });
  });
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
    lyricSongs: (q = "", limit = 300) => ask("lyric_songs", { q, limit }),   // songs that have lyrics: {songs: [{path, title, artist, album, secs, synced}], total}
    // playing ("play")
    // a URL the page can play: Arkstead reads the song and hands it over (the page itself can't reach the network)
    songData: async path => (await call("audio", { path })).data,    // the song's bytes as an ArrayBuffer (for Web Audio decks)
    streamUrl: async path => { const a = await call("audio", { path }); return URL.createObjectURL(new Blob([a.data], { type: a.type || "audio/mpeg" })); },
    player: {
      current: () => call("player", { do: "current" }),
      play: () => call("player", { do: "play" }),
      pause: () => call("player", { do: "pause" }),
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
      onFrame: fn => on("mic", fn),            // ~40 a second per open mic: {id, t (song seconds or null), playing, rate, wave: Float32Array, spec: Uint8Array}
      onGone: fn => on("micgone", fn),         // {id}: unplugged or switched off
    },
    // Show on TV ("tv"): the song that's playing, with its lyrics, on a TV on the home network. Arkstead's own player
    // keeps going here, muted, following the TV, so ark.player, onTime and the mics stay in step with what the TV plays.
    tv: {
      screens: (fresh = false) => call("tv", { do: "screens", fresh }),   // {screens: [{kind: "airplay"|"cast"|"dlna", id, name, model, needs_pair}], notes,
                                                                          //  setup: "" | "missing" | "no-cast", can_setup, here_airplay (this browser has
                                                                          //  Safari's AirPlay picker), phone_link: {url, short, network, qr_svg}}
      start: target => call("tv", { do: "start", target }),            // target {kind, id} or {kind: "browser"} or {kind: "phone"} (this device's AirPlay)
      stop: () => call("tv", { do: "stop" }),
      state: () => call("tv", { do: "state" }),                       // {on, target, song, ready, error, ...}
      pair: (id, pin) => call("tv", { do: "pair", id, pin }),         // Apple TVs that ask: first without pin (the TV shows one), then with it
      live: data => call("tv", { do: "live", data }),                 // scores for the TV page: {singers: [{name, color, score, streak, level}]}
      onState: fn => on("tv", fn),                                      // the TV session changed (started, ready, error, stopped)
    },
    // Guests' song queue ("guests"): guests join from their phones with a QR code; the host runs the queue here.
    party: {
      view: (since, wait) => call("party", { do: "view", since, wait }),   // {on, rev, queue, now, settings, join: {url, short, qr_svg}, guests}
      act: (action, args) => call("party", { do: "act", action, args }),   // guests-start, guests-end, next, skip, up, down, move, remove, add, settings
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
    fullscreen: async () => {
      const el = document.documentElement, go = el.requestFullscreen || el.webkitRequestFullscreen;     // older Safari: webkit…
      try { await go.call(el); } catch (e) { return call("fullscreen"); }
    },
    exitFullscreen: () => document.fullscreenElement ? document.exitFullscreen()
      : document.webkitFullscreenElement ? document.webkitExitFullscreen() : call("exitFullscreen"),
    isFullscreen: () => !!(document.fullscreenElement || document.webkitFullscreenElement),
    close: () => call("close"),
    theme: () => call("theme"),                // Arkstead's colours and font, to look like the rest of the app
    on,
  };
})();

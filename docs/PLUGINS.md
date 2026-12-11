# Writing an Arkstead plugin

Only plugins that come with Arkstead (in `plugins/<id>.arkplugin/`) can be turned on for now.

## The folder

```
plugins/karaoke.arkplugin/
  manifest.json
  page.html        the page part (optional)
  plugin.py        the part that runs on the Mac (optional)
  icon.svg
```

`manifest.json`:

```json
{
  "id": "karaoke", "name": "Karaoke", "version": "1.0", "author": "Arkstead",
  "description": "Sing along: full-screen lyrics in time with the song.",
  "permissions": ["index:read", "play"],
  "server": "plugin.py",
  "adds": {
    "page": {"title": "Karaoke", "html": "page.html", "hub": "library", "icon": "icon.svg"},
    "playerButton": {"title": "Karaoke", "icon": "icon.svg", "fullscreen": true}
  },
  "network": []
}
```

Permissions:

| id | What it allows |
|---|---|
| `index:read` | search, songs, albums and lyrics. Private (NSFW) songs are never included. |
| `play` | follow the player (song, time, play/pause), control it, get a URL to stream a song |
| `files:own` | keep files in `<archive>/_Plugin Files/<id>/` |
| `network` | reach the internet (list the sites in `"network"`) |
| `mic` | listen to the microphones the user picks, only while the plugin's page is showing (nothing is recorded or kept) |
| `tv` | show what's playing on a TV on the home network (AirPlay, Google Cast, DLNA, or the TV's own browser); videos it makes are kept in the plugin's own folder and deleted when the TV stops |
| `guests` | let guests join from their phones with a QR code and add songs to a shared queue; guests only ever see karaoke songs (never private ones) and the queue |

There's no permission to change, move or delete media. A new version that asks for more keeps the
permissions it had until the owner approves the rest.

## The page part

The page runs in a sandboxed frame with no origin of its own. Arkstead hands it the whole page as one document:
`/plugin-kit.js`, your own `<script src>` and `<link rel="stylesheet">` files and your pictures are put inside it.
A rule at the top then blocks all network use, so the page can't read Arkstead's page, cookies or APIs, or reach
any site (only the sites in `"network"`, when it has that permission). Everything goes through the kit:

```html
<script src="/plugin-kit.js"></script>
<script>
  arkstead.player.onTrack(song => …);          // {path, title, artist, album, secs} or null
  arkstead.player.onTime(({t, playing}) => …);  // about 4 times a second while playing
  const lyr = await arkstead.lyrics(song.path); // {has, synced, lines: [{t, text}], …}
  await arkstead.fullscreen();
  const r = await arkstead.get("hello");        // your plugin.py's GET route
</script>
```

Also: `search(query, offset, limit)`, `track(path)`, `lyricSongs(q, limit, {group, artist})` (songs that have lyrics; `q`
also matches the words of the songs, and each song says why it matched: `why` is `title`, `artist`, `album` or `lyrics`,
with the lyric `line`; title and artist matches come first; `group: "albums"` or `"artists"` gives those instead),
`lyricAlbum(folder)` (one album's songs in order, each with `lyrics`: `synced`, `words` or `none`), `streamUrl(path)` (a blob URL
of the song for an `<audio>`; needs `play` and `index:read`),
`player.current/play/pause/seek`, `player.playSongs(paths, start)` (replaces the queue; private songs are refused),
`toast(text)`, `confirm(msg, okLabel)`, `openSearch(q)`, `openLyrics()`, `exitFullscreen()`, `isFullscreen()`,
`onFullscreen(fn)`, `close()`, `theme()`.

Full screen: `fullscreen()` uses the browser's own full screen where it has one for pages. iPhone Safari has none (and
some browsers never answer), so there Arkstead makes your page fill the whole window instead: its top bar, bottom bar
and docked player hidden, the notch and home bar kept clear. `isFullscreen()` is true then too, `onFullscreen(fn)`
tells you when it changes, and Back, Escape, leaving the page or `exitFullscreen()` end it. On a phone, "Add to Home
Screen" opens Arkstead without the browser's bars as well.

Microphones (`mic`): the frame can't ask the browser for a mic itself, so Arkstead's page opens it and hands the
plugin short slices of sound, about 40 a second per mic, only while the plugin's page is the one showing:

```js
const mics = await arkstead.mic.list();               // [{id, name, kind: "usb"|"bluetooth"|"builtin"|"other"}]
const m = await arkstead.mic.open(mics[0].id, -1);    // channel -1 = all inputs mixed, 0/1… = one input of an interface
// m: {id, name, channels, latencyMs, rate}
arkstead.mic.onFrame(f => …);   // {id, t: the song's time or null, playing, rate, wave: Float32Array(2048), spec: Uint8Array(256)}
arkstead.mic.onGone(({id}) => …);
arkstead.mic.close(m.id);
```

Browsers offer mics only on https or on the Mac itself (`localhost`); on plain http from another device `list()`
explains that instead.

Show on TV (`tv`) and the guests' queue (`guests`):

```js
const { screens } = await arkstead.tv.screens();    // [{kind: "airplay"|"cast"|"dlna", id, name, needs_pair}]
await arkstead.tv.start({ kind: "cast", id });      // or {kind: "browser"} (a link to open on the TV)
arkstead.tv.onState(st => …);                        // {on, target, ready, playing_on_tv, error, page, stage: {step, done, total, secs}, airplay}
// AirPlay from this device (Safari): the video lives in your page's frame, because Safari opens its AirPlay list only
// from a tap on the page that has the video. Prepare when your TV list opens, then call airplay() first thing in a tap.
if (arkstead.tv.canAirPlay) await arkstead.tv.prepare();          // {on: false, prepared: {stage, ready, hls}}
button.onclick = () => arkstead.tv.airplay("MovieRoom");          // opens Apple's AirPlay list now; the name is for the banner
arkstead.tv.airplayState();                                      // {here, on, wireless, playing, picking, error}
arkstead.tv.live({ singers: [{ name, color, score, streak, level }] });   // scores for the TV-browser page only
await arkstead.tv.stop();

const v = await arkstead.party.view(rev, 15);        // waits up to 15 s for a change: {rev, now, queue, settings, join}
await arkstead.party.act("next");                    // also: guests-start, guests-end, skip, up, down, move, remove, clear, settings
await arkstead.party.act("add", { paths, next: true, album: "Night Drive" });   // one song (path) or several; next: Play next
```

While a TV is showing, Arkstead's own player keeps playing here, muted, following the TV, so `onTime` and the
mics stay in step. The queue is one list: the host's Play next, Add to queue and Queue the album go into the same Up
next that guests add to, with or without guests. Adds, skips, removals, moves, clearing and setting changes by the host
are logged in Decisions and can be undone.
See [TV.md](TV.md) for how each kind of TV is reached.

## The part that runs on the Mac

`plugin.py` runs in its own process inside a macOS sandbox: it can write only to its own folder in
`_Plugin Files`, can't read the archive or Arkstead's data, and has no network unless it asked for it.

```python
def register(api):
    api.get("hello", lambda query: {"hi": True})             # GET  /api/plugins/<id>/hello
    api.post("save", lambda body: save(api.own_dir, body))    # POST /api/plugins/<id>/save
    api.on("song.played", lambda path, secs: ...)            # also "library.updated"; both need "index:read"
    api.search({"type": ["music"]}); api.lyrics(path); api.lyric_songs(q); api.stream_url(path)
```

`print()` goes to `_system/logs/plugins.log`.

Karaoke (`plugins/karaoke.arkplugin/`) is a small, complete example: a page only, no part on the Mac.

Pictures a page's script puts in at run time (`img.src = "art/x.svg"`) can't be fetched: the frame reaches nothing.
Only pictures named in the page's own HTML are built in. List them in a `<template>` so they're built in without
showing, then read the built-in `src` from there (Karaoke does this for its characters: `<template id="avArt">` in
`page.html`, read by `av/avatars.js`).

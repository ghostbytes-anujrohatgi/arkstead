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

Also: `search(query, offset, limit)`, `track(path)`, `lyricSongs(q)` (songs that have lyrics), `streamUrl(path)` (a blob URL
of the song for an `<audio>`; needs `play` and `index:read`),
`player.current/play/pause/seek`, `player.playSongs(paths, start)` (replaces the queue; private songs are refused),
`toast(text)`, `confirm(msg, okLabel)`, `openSearch(q)`, `openLyrics()`, `exitFullscreen()`, `close()`, `theme()`.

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

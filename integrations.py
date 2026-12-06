"""Every outside service Arkstead talks to (or could), in one list: what it's for, whether it's set up, what is sent
to it and what never is, where to configure it, and when it was last used. Read-only: setting things up still happens
on each feature's own page, this only gathers the state."""
import json, os, urllib.error

from paths import SYSTEM

AUDIT = os.path.join(SYSTEM, "logs", "audit.jsonl")


def _json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default


def _exists_nonempty(path):
    try: return bool(open(path).read().strip())
    except Exception: return False


def _last_events(prefixes, limit_bytes=3_000_000):
    """Most recent audit time per event prefix (reads the tail of the log only)."""
    out = {}
    try:
        with open(AUDIT, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - limit_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return out
    for line in reversed(lines):
        try: e = json.loads(line)
        except Exception: continue
        ev = e.get("event") or ""
        for p in prefixes:
            if p not in out and ev.startswith(p): out[p] = e.get("ts")
        if len(out) == len(prefixes): break
    return out


def status():
    sets = _json(os.path.join(SYSTEM, "status", "_disc_settings.json"), {})
    mcp = _json(os.path.join(SYSTEM, "mcp.json"), {})
    try:
        import mediaservers
        ms = mediaservers.status().get("servers", [])
    except Exception:
        ms = []
    last = _last_events(["mcp-call", "rebuy-check", "lost-disc", "media-server-refresh", "disc-named", "named"])
    gnu, aid = bool(sets.get("gnudb_email")), _exists_nonempty(os.path.join(SYSTEM, "config", "acoustid.key"))
    plex = [s for s in ms if (s.get("kind") or s.get("type") or "").lower() == "plex"]
    jelly = [s for s in ms if (s.get("kind") or s.get("type") or "").lower() == "jellyfin"]
    S = []
    def add(group, sid, name, state, purpose, sent, never, where, last_used=None, need=None, free=True):
        S.append({"group": group, "id": sid, "name": name, "state": state, "purpose": purpose, "sent": sent, "never": never,
                  "where": where, "last_used": last_used, "need": need, "free": free})
    NEVER = "your files, your e-mail, your library list"
    add("Look-up services", "musicbrainz", "MusicBrainz", "on", "Identifies CDs by their disc ID and fills in tags.", "the disc's track layout (TOC)", NEVER, "#/music", last.get("named"))
    add("Look-up services", "caa", "Cover Art Archive", "on", "Covers for discs MusicBrainz found.", "the MusicBrainz release ID", NEVER, "#/music")
    add("Look-up services", "deezer", "Deezer", "on", "Second opinion on albums, track lengths and covers.", "artist and album names, track lengths", NEVER, "#/music")
    add("Look-up services", "itunes", "iTunes Search", "on", "Albums, lengths, covers and store prices (Re-buy, Lost discs).", "artist and album names", NEVER, "#/music", last.get("rebuy-check"))
    add("Look-up services", "gnudb", "GnuDB", "on" if gnu else "setup", "Disc layout look-up for discs the others miss.", "the disc's track layout and the e-mail you registered", "anything else", "#/disc/lookup",
        need=None if gnu else "your e-mail, registered with GnuDB")
    add("Look-up services", "acoustid", "AcoustID", "on" if aid else "setup", "Identifies a song by its sound when tags and disc IDs fail.", "an audio fingerprint (not the audio) and song length", NEVER, "#/disc/lookup",
        need=None if aid else "a free API key from acoustid.org")
    add("Media servers", "jellyfin", "Jellyfin", "on" if jelly else "off", "Shows the archive on TVs and phones; rescans after each rip.", "rescan requests to your own server", "NSFW folders", "#/servers",
        last.get("media-server-refresh"), need=None if jelly else "your server's address and an API key")
    add("Media servers", "plex", "Plex", "on" if plex else "off", "Same as Jellyfin, for Plex.", "rescan requests to your own server", "NSFW folders", "#/servers",
        last.get("media-server-refresh"), need=None if plex else "your server's address and a token")
    nd = [s for s in ms if (s.get("kind") or "").lower() == "navidrome"]
    add("Media servers", "navidrome", "Navidrome", "on" if nd else "off", "Music streaming server (Subsonic apps); rescans after each rip and reads the cassettes' playlists.",
        "scan requests and a salted password hash to your own server", "NSFW folders", "#/servers", last.get("media-server-refresh"),
        need=None if nd else "your server's address, a user name and password")
    add("Assistants", "mcp", "Claude (MCP)", "on", "Lets Claude search the archive, read rip logs, build views and name discs, under your switches.",
        "what a tool returns (names, counts, logs)" + ("" if mcp.get("allow_nsfw") else ", never NSFW"), "audio, photos and video files", "#/mcp", last.get("mcp-call"))
    add("Assistants", "anthropic", "Anthropic API (photo naming)", "off", "Read a sleeve photo inside the app to name a disc. The MCP route does the same with no key.",
        "the sleeve photo", NEVER, "#/mcp", need="an Anthropic API key (paid)", free=False)
    for sid, name in (("qobuz", "Qobuz"), ("hdtracks", "HDtracks"), ("presto", "Presto Music"), ("7digital", "7digital"), ("bandcamp", "Bandcamp")):
        add("Stores", sid, name, "link", "Re-buy: opens the store's search for an album. No account needed.", "nothing until you click (then the album name goes in the link)", NEVER, "#/rebuy")
    add("Subscriptions", "applemusic", "Apple Music", "on", "Lost discs and Ownership: is it on Apple Music? Builds playlists in your Music app.", "artist and track names (store search)", NEVER, "#/lost")
    try:
        import coverage; keys = coverage.connected()
    except Exception: keys = {}
    for sid, name, site in (("spotify", "Spotify", "developer.spotify.com"), ("tidal", "Tidal", "developer.tidal.com")):
        add("Subscriptions", sid, name, "on" if keys.get(sid) else "off", "Ownership: which of your albums %s has. Until connected, MusicBrainz's streaming links are used (they can say yes, not no)." % name,
            "artist and album names (catalogue search, no sign-in)", NEVER, "#/ownership", need=None if keys.get(sid) else "a free developer app's client ID and secret from %s (optional)" % site)
    add("Subscriptions", "deezer-cov", "Deezer, YouTube Music, Amazon Music", "on", "Ownership: Deezer's free search; YouTube Music and Amazon Music from MusicBrainz's streaming links.",
        "artist and album names", NEVER, "#/ownership")
    add("Off-site backup", "glacier", "Amazon S3 Glacier Deep Archive", "off", "An encrypted off-site copy of the archive.", "encrypted blobs only", "anything unencrypted, file names", "#/backups",
        need="an AWS account (paid storage)", free=False)
    add("Look-up services", "lrclib", "LRCLIB", "on", "Song lyrics (synced where it has them) for the player's lyrics panel.", "artist, song title, album and length", NEVER, "#/settings")
    _attach_calls(S, ms)
    for s in S: s["setup"] = _setup(s["id"], sets, mcp, keys, ms)
    need = [s for s in S if s["state"] == "setup"]
    return {"services": S, "need_setup": len(need), "groups": list(dict.fromkeys(s["group"] for s in S))}


# ---------------------------------------------------------------- recent calls (from outcalls.py's log)
HOSTS = {"musicbrainz.org": ["musicbrainz"], "coverartarchive.org": ["caa"], "archive.org": ["caa"],
         "api.deezer.com": ["deezer", "deezer-cov"], "itunes.apple.com": ["itunes", "applemusic"],
         "gnudb.gnudb.org": ["gnudb"], "gnudb.org": ["gnudb"], "api.acoustid.org": ["acoustid"],
         "api.spotify.com": ["spotify"], "accounts.spotify.com": ["spotify"], "openapi.tidal.com": ["tidal"],
         "auth.tidal.com": ["tidal"], "lrclib.net": ["lrclib"], "api.anthropic.com": ["anthropic"]}


def _service_of(host, servers):
    for s in servers:                                   # your own media servers, by the address you saved
        try:
            import urllib.parse
            if urllib.parse.urlsplit(s.get("url") or "").hostname == host: return [(s.get("kind") or "").lower()]
        except Exception: pass
    for h, ids in HOSTS.items():
        if host == h or host.endswith("." + h): return ids
    return []


def _attach_calls(S, servers, per=8):
    import outcalls
    by = {s["id"]: s for s in S}
    for s in S: s["calls"], s["calls_n"], s["calls_bad"] = [], 0, 0
    for c in outcalls.recent():
        for sid in _service_of(c.get("host") or "", servers):
            s = by.get(sid)
            if not s: continue
            s["calls_n"] += 1
            ok = c.get("status") is not None and c["status"] < 400
            if not ok: s["calls_bad"] += 1
            if len(s["calls"]) < per: s["calls"].append({k: c.get(k) for k in ("ts", "method", "host", "path", "status", "ms", "error")})
            if not s["last_used"] or (c.get("ts") or "") > s["last_used"]: s["last_used"] = c.get("ts")


# ---------------------------------------------------------------- what the detail pane can change and test
def _setup(sid, sets, mcp, keys, servers):
    """Fields, switches and a Test for one service. Every save/test goes to the endpoint the feature already uses."""
    if sid == "gnudb":
        return {"fields": [{"key": "gnudb_email", "label": "E-mail you registered with GnuDB", "type": "email", "value": sets.get("gnudb_email") or ""}],
                "save": {"url": "/api/disc", "body": {"action": "settings"}}, "clear": "Remove the e-mail",
                "test": {"url": "/api/disc", "body": {"action": "gnudb-test"}, "what": "looks up your most recent audio CD on GnuDB"}}
    if sid == "acoustid":
        return {"fields": [{"key": "acoustid_key", "label": "AcoustID application key", "type": "password", "set": bool(sets.get("acoustid_key_set") or _exists_nonempty(os.path.join(SYSTEM, "config", "acoustid.key")))}],
                "save": {"url": "/api/disc", "body": {"action": "settings"}}, "clear": "Remove the key (kept aside)",
                "toggles": [{"key": "acoustid_auto", "label": "Try it by itself when a CD isn't found by its disc ID", "on": sets.get("acoustid_auto") is not False,
                             "url": "/api/disc", "body": {"action": "settings"}}],
                "test": {"url": "/api/disc", "body": {"action": "acoustid-test"}, "what": "fingerprints one song of your most recent CD and asks AcoustID"}}
    if sid in ("spotify", "tidal"):
        return {"fields": [{"key": "id", "label": "Client ID", "type": "text", "value": ""}, {"key": "secret", "label": "Client secret", "type": "password", "set": bool(keys.get(sid))}],
                "save": {"url": "/api/ownership", "body": {"action": "keys", "service": sid}, "both": True,
                         "note": "Saving checks the ID and secret with %s right away." % ("Spotify" if sid == "spotify" else "Tidal")},
                "clear": "Disconnect" if keys.get(sid) else None}
    if sid == "mcp":
        return {"toggles": [{"key": "allow_writes", "label": "Allow tools that create things (exports, syncs, views, favorites)", "on": bool(mcp.get("allow_writes")), "url": "/api/mcp", "body": {"action": "save"}},
                            {"key": "allow_nsfw", "label": "Let the assistant see NSFW", "on": bool(mcp.get("allow_nsfw")), "url": "/api/mcp", "body": {"action": "save"}, "warn": True}],
                "test": {"url": "/api/mcp", "body": {"action": "selftest"}, "what": "runs the MCP self-test on this Mac"}}
    if sid in ("jellyfin", "plex", "navidrome"):
        mine = [s for s in servers if (s.get("kind") or s.get("type") or "").lower() == sid]
        return {"test": {"url": "/api/integrations", "body": {"action": "test", "id": sid}, "what": "asks your server for its name and version"}} if mine else {}
    if sid in SAMPLE:
        return {"test": {"url": "/api/integrations", "body": {"action": "test", "id": sid}, "what": "sends a fixed sample search (%s), nothing of yours" % SAMPLE_WORDS}}
    return {}


SAMPLE_WORDS = "The Beatles, Abbey Road"
SAMPLE = {
    "musicbrainz": "https://musicbrainz.org/ws/2/release/?query=release:%22Abbey%20Road%22%20AND%20artist:%22The%20Beatles%22&limit=1&fmt=json",
    "caa": "https://coverartarchive.org/release-group/9162580e-5df4-32de-80cc-f45a8d8a9b1d",
    "deezer": "https://api.deezer.com/search/album?q=artist:%22The%20Beatles%22%20album:%22Abbey%20Road%22&limit=1",
    "itunes": "https://itunes.apple.com/search?term=The+Beatles+Abbey+Road&entity=album&limit=1&country=US",
    "lrclib": "https://lrclib.net/api/search?track_name=Come%20Together&artist_name=The%20Beatles",
}


def test(sid):
    """Read-only check that a service answers. Sample searches carry nothing of yours; media servers get one info call."""
    import time, urllib.request
    t = time.monotonic()
    if sid in ("jellyfin", "plex", "navidrome"):
        import mediaservers
        out = []
        for s in mediaservers.load().get("servers", []):
            if (s.get("kind") or "").lower() != sid: continue
            try:
                i = mediaservers.info(s); out.append({"name": s.get("name") or i.get("name"), "ok": True, "detail": "%s %s" % (i.get("name") or "", i.get("version") or "")})
            except Exception as e:
                out.append({"name": s.get("name") or sid, "ok": False, "detail": str(e)[:200]})
        if not out: raise ValueError("no %s server saved yet" % sid)
        return {"ok": all(x["ok"] for x in out), "servers": out, "ms": int((time.monotonic() - t) * 1000)}
    url = SAMPLE.get(sid)
    if not url: raise ValueError("nothing to test for this service")
    from onlinelookup import UA
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in (0, 1):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                n = len(r.read()); code = r.status
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt == 0: time.sleep(1.5); continue        # MusicBrainz allows one call a second
            busy = e.code in (429, 503)
            return {"ok": False, "status": e.code, "ms": int((time.monotonic() - t) * 1000),
                    "detail": "busy right now (%s): it's reachable but asked us to slow down. Try again in a minute." % e.code if busy else "answered %s %s" % (e.code, e.reason)}
        except Exception as e:
            return {"ok": False, "detail": str(e)[:200], "ms": int((time.monotonic() - t) * 1000)}
    return {"ok": True, "status": code, "detail": "answered in %d ms (%s KB)" % (int((time.monotonic() - t) * 1000), max(1, n // 1024)), "ms": int((time.monotonic() - t) * 1000)}

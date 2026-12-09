"""Share: a short message about an album, song or film so someone else can find it in their own app
(Apple Music, Spotify, YouTube Music, Apple TV…). Only information is shared, never the file and never where it lives.

Searches are plain links built here. To find the *exact* album or song, the artist and title (public names, nothing else)
are looked up on Apple's free search; with an exact match we also give a song.link page, which opens the same music in
whichever streaming app the other person uses. Private (NSFW) items, home videos and photos can't be shared.
"""
import datetime as dt, json, os, re, sqlite3, threading, urllib.parse

import lost

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import SYSTEM  # noqa: E402
IDX = os.path.join(SYSTEM, "index.db")
CACHE = os.path.join(SYSTEM, "share-cache.json")
REBUY = os.path.join(SYSTEM, "rebuy.json")
_lock = threading.Lock()


def _q(*parts):
    return " ".join(p for p in parts if p).strip()


def _load(p):
    try:
        with open(p) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def _save_cache(d):
    tmp = CACHE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, CACHE)


def _rows(sql, args):
    c = sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=5); c.row_factory = sqlite3.Row
    r = [dict(x) for x in c.execute(sql, args)]
    c.close()
    return r


def _clean_title(s):
    s = re.sub(r"\[(mp3|flac|320|256|192|128|v0|web|cd)[^\]]*\]", "", s or "", flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip(" -_")


def item(kind, path):
    """What we know about the thing being shared (from the search index). Refuses private things."""
    path = (path or "").strip("/")
    if kind == "album":
        rs = _rows("SELECT artist, album, year, nsfw, top, type, duration FROM items WHERE type='music' AND (folder=? OR folder LIKE ?)", (path, path + "/%"))
        if not rs: raise ValueError("that album isn't in the index yet")
        if any(r["nsfw"] or (r["top"] or "").startswith(__import__("ruleset").folder("nsfw")) for r in rs): raise ValueError("private items can't be shared")
        arts = {r["artist"] for r in rs if r["artist"]}
        pick = lambda k: max((r[k] for r in rs if r[k]), key=lambda v: sum(1 for r in rs if r[k] == v), default="")
        return {"kind": "album", "title": _clean_title(pick("album") or os.path.basename(path)),
                "artist": pick("artist") if len(arts) <= 2 else "Various Artists", "year": pick("year"), "tracks": len(rs), "duration": sum(r["duration"] or 0 for r in rs)}
    rs = _rows("SELECT artist, album, title, name, year, nsfw, top, type, shelf, duration FROM items WHERE path=?", (path,))
    if not rs: raise ValueError("that file isn't in the index yet")
    r = rs[0]
    if r["nsfw"] or (r["top"] or "").startswith(__import__("ruleset").folder("nsfw")): raise ValueError("private items can't be shared")
    if r["type"] == "music":
        return {"kind": "track", "title": _clean_title(r["title"] or os.path.splitext(r["name"])[0]), "artist": r["artist"] or "",
                "album": _clean_title(r["album"] or ""), "year": r["year"] or "", "duration": r["duration"]}
    if r["type"] == "video" and r["shelf"] != "Home":
        return {"kind": "movie", "title": _clean_title(r["title"] or os.path.splitext(r["name"])[0]), "year": r["year"] or ""}
    raise ValueError("home videos and photos are personal — only music and films can be shared")


def _apple_id(url):
    m = re.search(r"/(\d+)(?:\?i=(\d+))?", url or "")
    return (m.group(2) or m.group(1)) if m else None


def _song(it, country):
    t, a, al = lost.norm(it["title"]), lost.norm(it["artist"]), lost._alb(lost.norm(it.get("album")))
    best = None
    for term in (_q(it["artist"], it["title"]), _q(it["title"], it.get("album"))):
        for r in lost._itunes({"term": term, "entity": "song", "limit": 20, "country": country}):
            rt, ra, ral = lost.norm(r.get("trackName")), lost.norm(r.get("artistName")), lost._alb(lost.norm(r.get("collectionName")))
            if not (rt == t or rt.startswith(t + " ") or t.startswith(rt + " ")): continue
            s = (0 if rt == t else 1) + (0 if not a or a in ra or ra in a else 4) + (0 if not al or al == ral else 0.5)
            if best is None or s < best[0]: best = (s, r)
        if best and best[0] <= 0.5: break
    if not best or best[0] >= 4: return None
    r = best[1]
    return {"title": r.get("trackName"), "artist": r.get("artistName"), "album": r.get("collectionName"),
            "url": (r.get("trackViewUrl") or "").split("&uo=")[0], "id": str(r.get("trackId") or ""),
            "match": "exact" if best[0] <= 0.5 else "close"}


def _movie(it, country):
    best = None
    for r in lost._itunes({"term": it["title"], "media": "movie", "entity": "movie", "limit": 10, "country": country}):
        n, t = lost.norm(r.get("trackName")), lost.norm(it["title"])
        if not (n == t or n.startswith(t + " ")): continue
        s = (0 if n == t else 1) + (0 if not it.get("year") or (r.get("releaseDate") or "").startswith(str(it["year"])) else 1)
        if best is None or s < best[0]: best = (s, r)
    if not best: return None
    r = best[1]
    return {"title": r.get("trackName"), "year": (r.get("releaseDate") or "")[:4], "url": (r.get("trackViewUrl") or "").split("&uo=")[0],
            "id": str(r.get("trackId") or ""), "match": "exact" if best[0] == 0 else "close"}


def lookup(kind, path, it):
    """Exact Apple match (cached). Albums reuse a match the Re-buy store check already found."""
    key = "%s:%s" % (kind, path)
    c = _load(CACHE)
    if key in c: return c[key].get("apple")
    if kind == "album":
        st = _load(REBUY).get("albums", {}).get(path, {})
        if st.get("apple") and not st.get("rejected"):
            ap = dict(st["apple"]); ap["id"] = _apple_id(ap.get("url")); return ap
    country = lost._load().get("settings", {}).get("country", "US")
    if kind == "album":
        import rebuy
        ap = rebuy.apple_album(it["artist"], it["title"], it.get("tracks"), country)
        if ap: ap["id"] = _apple_id(ap.get("url"))
    elif kind == "track":
        ap = _song(it, country)
    else:
        ap = _movie(it, country)
    with _lock:
        c = _load(CACHE); c[key] = {"apple": ap, "checked": dt.datetime.now().isoformat(timespec="seconds")}; _save_cache(c)
    return ap


def links(it, ap):
    """Where the other person can open it. 'exact' = this very album/song/film; 'search' = a search for it."""
    if it["kind"] == "movie":
        q = urllib.parse.quote(_q(it["title"], str(it.get("year") or "")))
        return [
            {"app": "Apple TV", "url": ap["url"] if ap and ap.get("url") else "https://tv.apple.com/search?term=" + q, "how": "exact" if ap and ap.get("match") == "exact" else "search"},
            {"app": "JustWatch", "url": "https://www.justwatch.com/us/search?q=" + q, "how": "search", "note": "which streaming service has it"},
            {"app": "IMDb", "url": "https://www.imdb.com/find/?q=" + q, "how": "search"},
            {"app": "Letterboxd", "url": "https://letterboxd.com/search/films/" + q + "/", "how": "search"},
            {"app": "YouTube (trailer)", "url": "https://www.youtube.com/results?search_query=" + urllib.parse.quote(_q(it["title"], str(it.get("year") or ""), "trailer")), "how": "search"},
        ]
    term = _q(it["artist"] if it["artist"] != "Various Artists" else "", it["title"])
    q = urllib.parse.quote(term)
    out = []
    if ap and ap.get("id") and ap.get("match") == "exact":
        out.append({"app": "Any music app", "url": ("https://album.link/i/" if it["kind"] == "album" else "https://song.link/i/") + ap["id"], "how": "exact",
                    "note": "song.link opens it in Spotify, YouTube Music, Tidal, Amazon, Deezer…"})
    out += [
        {"app": "Apple Music", "url": ap["url"] if ap and ap.get("url") and ap.get("match") == "exact" else "https://music.apple.com/us/search?term=" + q,
         "how": "exact" if ap and ap.get("match") == "exact" else "search"},
        {"app": "Spotify", "url": "https://open.spotify.com/search/" + q, "how": "search"},
        {"app": "YouTube Music", "url": "https://music.youtube.com/search?q=" + urllib.parse.quote_plus(term), "how": "search"},
        {"app": "Tidal", "url": "https://tidal.com/search?q=" + q, "how": "search"},
        {"app": "Amazon Music", "url": "https://music.amazon.com/search/" + q, "how": "search"},
        {"app": "Deezer", "url": "https://www.deezer.com/search/" + q, "how": "search"},
    ]
    return out


def _len(secs):
    secs = int(secs or 0)
    if not secs: return ""
    h, m = divmod(secs // 60, 60)
    return "%d h %d min" % (h, m) if h else "%d:%02d" % (secs // 60, secs % 60)


def message(it, ls):
    """Everything about it, then a link per service: what you'd send a friend."""
    yr = " (%s)" % it["year"] if it.get("year") else ""
    if it["kind"] == "movie":
        lines = ["🎬 %s%s" % (it["title"], yr)]
    elif it["kind"] == "album":
        lines = ["💿 %s" % it["title"], " · ".join(x for x in (it["artist"] + yr, "%d songs" % it["tracks"] if it.get("tracks") else "", _len(it.get("duration"))) if x)]
    else:
        lines = ["🎵 %s" % it["title"], " · ".join(x for x in (it["artist"], (it["album"] + yr) if it.get("album") else it.get("year") or "", _len(it.get("duration"))) if x)]
    lines.append("")
    want = ("Any music app", "Apple Music", "Spotify", "YouTube Music") if it["kind"] != "movie" else ("Apple TV", "JustWatch", "YouTube (trailer)")
    for l in ls:
        if l["app"] in want: lines.append("%s: %s" % ("Open in any app" if l["app"] == "Any music app" else l["app"], l["url"]))
    return "\n".join(lines)


def share(kind, path, look=False):
    it = item(kind, path)
    key = "%s:%s" % (kind, path)
    cached = _load(CACHE).get(key)
    if look: ap = lookup(kind, path, it)
    elif cached: ap = cached.get("apple")
    elif kind == "album" and _load(REBUY).get("albums", {}).get(path, {}).get("apple"): ap = lookup(kind, path, it)
    else: ap = None
    ls = links(it, ap)
    looked = look or bool(cached) or ap is not None
    return {"item": it, "apple": ap, "links": ls, "message": message(it, ls), "head": message(it, ls).split("\n\n")[0], "looked_up": looked}

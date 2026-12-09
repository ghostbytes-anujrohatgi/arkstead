"""Genres, rebuilt song by song.

The first genre pass (tags.py) looked up each album and copied every genre any one service named onto every
song in the folder. That put #pop on whole compilations, soundtracks and country albums. This pass asks about
each song, lets the services vote, and only keeps a genre that two signals agree on:

  iTunes, this song        1.5 votes (Apple files genres per track, so compilations come out right)
  Deezer, this song's album 1 vote   (its first genre only; Deezer says "pop" for a lot)
  iTunes, this artist      1 vote
  MusicBrainz, the album   1 vote for its main genre (only for real one-artist albums, from the earlier look-up)

Names are folded into one plain list (e.g. "Films/Games", "Film Scores" and "Soundtrack" are all #soundtrack).
Look-ups are cached in genre_lookups so the job can stop and carry on. Nothing changes until you press Apply on
the preview, which replaces only the earlier look-up genres: tags you set or switched off, and #instrumental, stay.
Apply is logged in Decisions and can be undone. NSFW is never looked up.
"""
import datetime as dt, json, os, re, threading, time, urllib.parse

import media, tags

_job = {"running": False}
ITUNES_GAP = 3.2            # Apple allows about 20 searches a minute
_last_itunes = [0.0]

# service names → one plain genre (None: not a genre we keep)
FOLD = [
    (r"film|movie|soundtrack|score|games?$|video game", "soundtrack"),
    (r"anime", "anime"),
    (r"j-?pop|japan", "j-pop"),
    (r"k-?pop|korea", "k-pop"),
    (r"musical|broadway|show ?tunes|cast recording", "musicals"),
    (r"child|kids|disney", "kids"),
    (r"christmas|holiday", "holiday"),
    (r"hip.?hop|rap|trap", "hip-hop"),
    (r"r&b|rnb|soul|funk|motown|new jack", "r&b & soul"),
    (r"disco", "disco"),
    (r"country|americana|bluegrass", "country"),
    (r"metal", "metal"),
    (r"punk", "punk"),
    (r"alternative|indie|grunge|emo", "alternative"),
    (r"rock", "rock"),
    (r"dance|house|techno|trance|edm|electro|dubstep|drum|club", "dance & electronic"),
    (r"electronic|electronica|synth|idm|downtempo|trip.?hop|chill", "dance & electronic"),
    (r"ambient|new age|meditation|relax", "ambient"),
    (r"jazz|swing|bebop|big band", "jazz"),
    (r"blues", "blues"),
    (r"classical|baroque|opera|orchestra|symphon|chamber|choral|piano", "classical"),
    (r"folk|singer.?songwriter|acoustic", "folk & singer-songwriter"),
    (r"reggae|dancehall|ska", "reggae"),
    (r"latin|salsa|reggaeton|bossa|samba|tango", "latin"),
    (r"gospel|christian|worship|inspirational", "christian & gospel"),
    (r"world|international|african|celtic|indian", "world"),
    (r"comedy|spoken", "comedy & spoken word"),
    (r"easy listening|lounge|vocal$|standards|crooner|adult contemporary", "easy listening"),
    (r"pop", "pop"),
]
_FOLD = [(re.compile(p, re.I), g) for p, g in FOLD]
KNOWN = sorted({g for _, g in FOLD})


def fold(name):
    n = (name or "").strip()
    if not n or n.lower() in ("music", "other", "alternative & punk?"): return None
    for rx, g in _FOLD:
        if rx.search(n): return g
    return None


def init():
    tags.init()
    c = media.db()
    c.execute("CREATE TABLE IF NOT EXISTS genre_lookups(path TEXT PRIMARY KEY, ts TEXT, data TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS genre_cache(k TEXT PRIMARY KEY, ts TEXT, data TEXT)")      # per artist / Deezer album
    c.commit(); c.close()


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _cache(k, make):
    c = media.db(ro=True)
    try: r = c.execute("SELECT data FROM genre_cache WHERE k=?", (k,)).fetchone()
    finally: c.close()
    if r: return json.loads(r[0])
    v = make()
    w = media.db(); w.execute("INSERT OR REPLACE INTO genre_cache VALUES(?,?,?)", (k, _now(), json.dumps(v))); w.commit(); w.close()
    return v


def _itunes(params):
    wait = ITUNES_GAP - (time.time() - _last_itunes[0])
    if wait > 0: time.sleep(wait)
    _last_itunes[0] = time.time()
    return tags._get("https://itunes.apple.com/search?" + urllib.parse.urlencode(params))


def _clean_title(t):
    t = re.sub(r"\((feat|ft|with)\.?[^)]*\)|\[[^\]]*\]|\s-\s.*(remaster|version|edit|mix).*$", " ", t or "", flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def _lead(artist):
    return re.split(r"\s+(feat\.?|ft\.?|featuring|&|and|x|with|,)\s+", artist or "", flags=re.I)[0].strip()


def lookup_song(artist, title):
    """What the services say about one song: {source: [genre names as they gave them]}."""
    out = {}
    a, t = _lead(artist), _clean_title(title)
    try:
        r = _itunes({"term": "%s %s" % (a, t), "entity": "song", "limit": 8, "media": "music"})
        hit = next((x for x in r.get("results") or [] if tags._same(x.get("trackName"), t) and tags._same(x.get("artistName"), a)), None)
        if hit and hit.get("primaryGenreName"): out["itunes"] = [hit["primaryGenreName"]]
    except Exception as e:
        out["itunes_error"] = str(e)[:100]
    try:
        r = tags._get("https://api.deezer.com/search/track?" + urllib.parse.urlencode({"q": 'artist:"%s" track:"%s"' % (a, t), "limit": 8}))
        hit = next((x for x in r.get("data") or [] if tags._same(x.get("title"), t) and tags._same((x.get("artist") or {}).get("name"), a)), None)
        if hit and (hit.get("album") or {}).get("id"):
            aid = hit["album"]["id"]
            g = _cache("deezer-album:%s" % aid, lambda: [x["name"] for x in ((tags._get("https://api.deezer.com/album/%s" % aid).get("genres") or {}).get("data") or [])])
            if g: out["deezer"] = g[:1]
    except Exception as e:
        out["deezer_error"] = str(e)[:100]
    if a:
        try:
            g = _cache("itunes-artist:%s" % a.lower(), lambda: next((x.get("primaryGenreName") for x in (_itunes({"term": a, "entity": "musicArtist", "limit": 5}).get("results") or [])
                                                                     if tags._same(x.get("artistName"), a)), None))
            if g: out["itunes_artist"] = [g]
        except Exception as e:
            out["itunes_artist_error"] = str(e)[:100]
    return out


WEIGHT = {"itunes": 1.5, "deezer": 1, "itunes_artist": 1, "musicbrainz": 1}
SURE = 2


def vote(data, mb=None):
    """(genres to keep, score per genre, who said what)."""
    score, said = {}, {}
    srcs = {k: v for k, v in (data or {}).items() if k in WEIGHT}
    if mb: srcs["musicbrainz"] = mb[:1]
    for src, names in srcs.items():
        seen = set()
        for n in names:
            g = fold(n)
            if not g or g in seen: continue
            seen.add(g); score[g] = score.get(g, 0) + WEIGHT[src]; said.setdefault(g, []).append("%s: %s" % (src.replace("_", " "), n))
    if not score: return [], score, said
    top = max(score.values())
    keep = sorted([g for g, s in score.items() if s >= SURE and s >= top * 0.6], key=lambda g: -score[g])[:2]
    return keep, score, said


def _songs(c):
    return c.execute("SELECT path, folder, artist, COALESCE(title, name) AS title FROM items WHERE type='music' AND nsfw=0").fetchall()


def _nameless(artist, title, path):
    return (not (artist or "").strip() or re.match(r"^(unknown( artist)?|various artists?|va)$", (artist or "").strip(), re.I)
            or "/_Unidentified/" in path or re.match(r"^(track|piste)\s*\d+$", (title or "").strip(), re.I))


def _mb_for(c, folder, artist):
    """MusicBrainz genres from the earlier album look-up, only for a real one-artist album folder."""
    if not folder or re.search(r"(^|/)(_[^/]*|Unknown album|Floating songs)(/|$)", folder) or re.match(r"^various", artist or "", re.I): return None
    r = c.execute("SELECT data FROM album_lookups WHERE folder=?", (folder,)).fetchone()
    if not r: return None
    mb = (json.loads(r[0]).get("sources") or {}).get("musicbrainz") or {}
    return mb.get("genres") or None


def status():
    init()
    c = media.db(ro=True)
    try:
        total = sum(1 for r in _songs(c) if not _nameless(r["artist"], r["title"], r["path"]))
        done = c.execute("SELECT COUNT(*) FROM genre_lookups g JOIN items i ON i.path=g.path WHERE i.nsfw=0").fetchone()[0]
    finally:
        c.close()
    return {"job": dict(_job), "total": total, "looked_up": done}


def run(redo=False):
    if _job.get("running"): return {"ok": False, "error": "already running"}
    init()

    def work():
        _job.update(running=True, done=0, total=0, started=_now(), error=None, stop=False)
        try:
            c = media.db(ro=True)
            have = set() if redo else {r[0] for r in c.execute("SELECT path FROM genre_lookups")}
            todo = [r for r in _songs(c) if r["path"] not in have and not _nameless(r["artist"], r["title"], r["path"])]
            c.close()
            todo.sort(key=lambda r: ((r["artist"] or "").lower(), r["folder"] or ""))     # one artist at a time: their artist look-up is cached
            _job["total"] = len(todo)
            for r in todo:
                if _job.get("stop"): break
                _job["current"] = "%s — %s" % (r["artist"], r["title"])
                data = lookup_song(r["artist"], r["title"])
                w = media.db(); w.execute("INSERT OR REPLACE INTO genre_lookups VALUES(?,?,?)", (r["path"], _now(), json.dumps(data))); w.commit(); w.close()
                _job["done"] += 1
            media.audit("genres-lookup", reason="looked up %d song(s)" % _job["done"])
        except Exception as e:
            _job["error"] = str(e)[:200]
        finally:
            _job.update(running=False, finished=_now(), current=None)

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True}


def stop():
    _job["stop"] = True
    return {"ok": True}


def _current(c, paths):
    """Genre tags on these songs now: {path: {tag: (source, state)}} (instrumental is not a genre here)."""
    out = {}
    for i in range(0, len(paths), 800):
        ch = paths[i:i + 800]
        for p, t, s, st in c.execute("SELECT path, tag, source, state FROM song_tags WHERE tag<>'instrumental' AND path IN (%s)" % ",".join("?" * len(ch)), ch):
            out.setdefault(p, {})[t] = (s, st)
    return out


def preview():
    """For every looked-up song: the genres it has now, the genres the vote gives, and why."""
    init()
    c = media.db(ro=True)
    try:
        rows = {r["path"]: r for r in _songs(c)}
        looks = {p: json.loads(d) for p, d in c.execute("SELECT path, data FROM genre_lookups") if p in rows}
        cur = _current(c, list(looks))
        out = []
        for p, data in looks.items():
            r = rows[p]
            keep, score, said = vote(data, _mb_for(c, r["folder"], r["artist"]))
            now = cur.get(p, {})
            mine = sorted(t for t, (s, st) in now.items() if s == "you" and st == "on")
            off = {t for t, (s, st) in now.items() if st == "off"}
            old = sorted(t for t, (s, st) in now.items() if s in ("lookup", "genre") and st == "on")
            new = sorted(set(g for g in keep if g not in off) | set(mine)) if keep else None     # None: not sure, leave as it is
            add = sorted(set(new) - set(old) - set(mine)) if new is not None else []
            drop = sorted(set(old) - set(new)) if new is not None else []
            out.append({"path": p, "artist": r["artist"] or "", "title": r["title"] or "", "folder": r["folder"] or "",
                        "old": old, "mine": mine, "new": new, "add": add, "drop": drop, "sure": new is not None,
                        "score": score, "said": said})
        out.sort(key=lambda x: (x["folder"].lower(), x["title"].lower()))
        changed = [x for x in out if x["add"] or x["drop"]]
        by = {}
        for x in out:
            for g in (x["new"] or []): by[g] = by.get(g, 0) + 1
        return {"songs": len(out), "changed": len(changed), "unsure": sum(1 for x in out if not x["sure"]),
                "genres_after": dict(sorted(by.items(), key=lambda kv: -kv[1])), "rows": changed,
                "unsure_rows": [x for x in out if not x["sure"]][:400], "status": status()}
    finally:
        c.close()


def apply(paths=None):
    """Put the vote's genres on the songs (all changed songs, or just `paths`). Returns what's needed to undo it."""
    pv = preview()
    pick = set(paths) if paths else None
    rows = [x for x in pv["rows"] if pick is None or x["path"] in pick]
    if not rows: raise ValueError("nothing to change")
    c = media.db()
    before = []
    try:
        for x in rows:
            for t, s, st, note, ts in c.execute("SELECT tag, source, state, note, ts FROM song_tags WHERE path=? AND source IN ('lookup','genre')", (x["path"],)):
                before.append([x["path"], t, s, st, note, ts])
            c.execute("DELETE FROM song_tags WHERE path=? AND source IN ('lookup','genre')", (x["path"],))
            for g in x["new"]:
                if g in x["mine"]: continue
                why = "; ".join(x["said"].get(g, []))[:200]
                c.execute("INSERT OR IGNORE INTO song_tags VALUES(?,?,?,?,?,?)", (x["path"], g, "genre", "on", why, _now()))
        c.commit()
    finally:
        c.close()
    from paths import SYSTEM
    uid = "genres-%s" % dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(SYSTEM, uid + ".json"), "w") as f:
        json.dump({"paths": [x["path"] for x in rows], "before": before}, f)
    media.audit("genres-applied", reason="%d song(s): %s" % (len(rows), ", ".join("%s %d" % kv for kv in list(pv["genres_after"].items())[:6])))
    return {"n": len(rows), "undo_file": uid}


def undo(uid):
    from paths import SYSTEM
    if not re.match(r"^genres-\d{8}-\d{6}$", uid or ""): raise ValueError("bad undo")
    with open(os.path.join(SYSTEM, uid + ".json")) as f: d = json.load(f)
    c = media.db()
    try:
        for p in d["paths"]: c.execute("DELETE FROM song_tags WHERE path=? AND source='genre'", (p,))
        for p, t, s, st, note, ts in d["before"]:
            c.execute("INSERT OR REPLACE INTO song_tags VALUES(?,?,?,?,?,?)", (p, t, s, st, note, ts))
        c.commit()
    finally:
        c.close()
    media.audit("genres-undone", reason="%d song(s) back to their earlier genres" % len(d["paths"]))
    return len(d["paths"])

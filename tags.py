"""Song tags: "instrumental", genres and your own words, per song.

Stored in index.db next to favorites (table song_tags), one row per (song, tag):
  source   musicbrainz | deezer | itunes | title | claude | you
  state    on | off      (off = you said no; look-ups never turn it back on)
  note     why it was tagged (e.g. "MusicBrainz genre: soundtrack")

Album look-ups (free, no keys) go in album_lookups so they run once per album folder.
Nothing here touches media files.  NSFW is never looked up or tagged.
"""
import datetime as dt, json, re, threading, time, urllib.parse, urllib.request

import media

UA = "Arkstead/1.0 ( personal media archive )"
_job = {"running": False}

# genres that point toward "mostly instrumental" (a hint for review, never final on their own)
INSTR_HINT = {"classical", "soundtrack", "score", "film score", "video game music", "orchestral", "instrumental",
              "ambient", "new age", "piano", "post-rock", "baroque", "chamber music", "anime"}
TITLE_INSTR = re.compile(r"\b(instrumental|karaoke|off[ -]?vocal|backing track|inst\.?)\b", re.I)


def init():
    c = media.db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS song_tags(path TEXT, tag TEXT, source TEXT, state TEXT DEFAULT 'on', note TEXT, ts TEXT,
        PRIMARY KEY(path, tag));
    CREATE INDEX IF NOT EXISTS song_tags_tag ON song_tags(tag, state);
    CREATE TABLE IF NOT EXISTS album_lookups(folder TEXT PRIMARY KEY, ts TEXT, data TEXT);
    """)
    c.commit(); c.close()


def norm(t):
    return re.sub(r"\s+", " ", str(t or "").strip().lower())[:40]


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def put(paths, tag, source, note="", force=False):
    """Add a tag to songs. A tag you switched off stays off unless you (source 'you') or force turn it on."""
    tag = norm(tag)
    if not tag: return 0
    c = media.db(); n = 0
    try:
        for p in paths:
            row = c.execute("SELECT state, source FROM song_tags WHERE path=? AND tag=?", (p, tag)).fetchone()
            if row and row[0] == "off" and source != "you" and not force: continue
            if row and row[1] == "you" and source != "you": continue          # your own word wins
            c.execute("INSERT OR REPLACE INTO song_tags VALUES(?,?,?,?,?,?)", (p, tag, source, "on", note, _now())); n += 1
        c.commit()
    finally:
        c.close()
    return n


def set_state(paths, tag, on):
    tag = norm(tag)
    c = media.db()
    try:
        for p in paths:
            c.execute("INSERT INTO song_tags VALUES(?,?,?,?,?,?) ON CONFLICT(path, tag) DO UPDATE SET state=excluded.state, source='you', ts=excluded.ts",
                      (p, tag, "you", "on" if on else "off", "set by you", _now()))
        c.commit()
    finally:
        c.close()
    media.audit("tags", reason="%s '%s' on %d song(s)" % ("added" if on else "removed", tag, len(paths)))
    return {"ok": True, "n": len(paths)}


def counts():
    init()
    c = media.db(ro=True)
    try:
        return {r[0]: r[1] for r in c.execute(
            "SELECT t.tag, COUNT(*) FROM song_tags t JOIN items i ON i.path=t.path WHERE t.state='on' AND i.nsfw=0 GROUP BY t.tag ORDER BY 2 DESC")}
    finally:
        c.close()


def review(tag="instrumental"):
    """Albums with how many songs carry `tag`, the sources, and what the look-ups said."""
    init()
    tag = norm(tag)
    c = media.db(ro=True)
    try:
        albums = []
        for f, artist, album, n in c.execute("SELECT folder, MAX(artist), MAX(album), COUNT(*) FROM items WHERE type='music' AND nsfw=0 GROUP BY folder ORDER BY 2, 3"):
            rows = c.execute("SELECT i.path, COALESCE(i.title, i.name), i.track, t.state, t.source, t.note FROM items i LEFT JOIN song_tags t ON t.path=i.path AND t.tag=? "
                             "WHERE i.folder=? ORDER BY i.track, i.name", (tag, f)).fetchall()
            lk = c.execute("SELECT data FROM album_lookups WHERE folder=?", (f,)).fetchone()
            lk = json.loads(lk[0]) if lk else {}
            on = sum(1 for r in rows if r[3] == "on")
            albums.append({"folder": f, "artist": artist, "album": album, "songs": n, "tagged": on,
                           "genres": lk.get("genres", []), "hint": bool(set(lk.get("genres", [])) & INSTR_HINT),
                           "tracks": [{"path": r[0], "title": r[1], "track": r[2], "on": r[3] == "on", "off": r[3] == "off",
                                       "source": r[4], "note": r[5]} for r in rows]})
        return {"tag": tag, "albums": albums, "job": dict(_job)}
    finally:
        c.close()


# ---------------------------------------------------------------- free look-ups
def _get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            busy = getattr(e, "code", None) in (429, 503) or "timed out" in str(e)
            if not busy or i == tries - 1: raise
            time.sleep(3 * (i + 1))                     # MusicBrainz asks for slow, polite clients


def _key(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower().replace("&", "and"))


def _same(a, b):
    """Loose match: one normalised name contains the other (handles 'The', subtitles, editions)."""
    a, b = _key(_clean(a)), _key(_clean(b))
    return bool(a and b) and (a in b or b in a)


def _clean(s):
    s = re.sub(r"\[[^\]]*\]|\((disc|cd)[^)]*\)|\b(deluxe|special|limited|edition|remaster(ed)?)\b", " ", s or "", flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" -:")


def lookup_album(artist, album):
    out = {"genres": [], "sources": {}}
    a, b = _clean(artist), _clean(album)
    various = norm(a) in ("various artists", "va", "various")
    # MusicBrainz release group: community genres + tags
    try:
        q = 'releasegroup:"%s"' % b.replace('"', "") + ("" if various else ' AND artist:"%s"' % a.replace('"', ""))
        r = _get("https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=3&query=" + urllib.parse.quote(q))
        time.sleep(1.1)
        rg = next((x for x in r.get("release-groups", []) if x.get("score", 0) >= 85 and _same(x.get("title"), b)), None)
        if rg:
            d = _get("https://musicbrainz.org/ws/2/release-group/%s?fmt=json&inc=genres+tags" % rg["id"])
            time.sleep(1.1)
            gs = sorted(d.get("genres", []), key=lambda x: -x.get("count", 0))
            top = gs[0].get("count", 0) if gs else 0
            g = [norm(x["name"]) for x in gs if x.get("count", 0) > 0 and x.get("count", 0) >= top * 0.34][:5]   # the main genres, not every stray vote
            t = [norm(x["name"]) for x in d.get("tags", []) if x.get("count", 0) > 0]
            out["sources"]["musicbrainz"] = {"id": rg["id"], "title": rg.get("title"), "genres": g, "tags": t[:15],
                                             "type": rg.get("primary-type"), "secondary": rg.get("secondary-types", [])}
            out["genres"] += g + [x for x in t if x in INSTR_HINT or x in ("vocal", "a cappella")]
            if "Soundtrack" in (rg.get("secondary-types") or []): out["genres"].append("soundtrack")
    except Exception as e:
        out["sources"]["musicbrainz_error"] = str(e)[:120]
    # Deezer album genre
    try:
        r = _get("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": "%s %s" % ("" if various else a, b)}))
        hit = next((x for x in (r.get("data") or []) if _same(x.get("title"), b) and (various or _same((x.get("artist") or {}).get("name"), a))), None)
        if hit:
            d = _get("https://api.deezer.com/album/%s" % hit["id"])
            g = [norm(x["name"]) for x in (d.get("genres") or {}).get("data", [])]
            out["sources"]["deezer"] = {"id": hit["id"], "title": hit.get("title"), "genres": g}
            out["genres"] += g
    except Exception as e:
        out["sources"]["deezer_error"] = str(e)[:120]
    # iTunes primary genre
    try:
        r = _get("https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": "%s %s" % ("" if various else a, b), "entity": "album", "limit": 5}))
        hit = next((x for x in (r.get("results") or []) if _same(x.get("collectionName"), b) and (various or _same(x.get("artistName"), a))), None)
        if hit:
            out["sources"]["itunes"] = {"title": hit.get("collectionName"), "genre": hit.get("primaryGenreName")}
            if hit.get("primaryGenreName"): out["genres"].append(norm(hit["primaryGenreName"]))
    except Exception as e:
        out["sources"]["itunes_error"] = str(e)[:120]
    seen = []
    for g in out["genres"]:
        if g and g not in seen: seen.append(g)
    out["genres"] = seen[:12]
    return out


def run_lookups(redo=False):
    if _job.get("running"): return {"ok": False, "error": "already running"}
    init()

    def work():
        _job.update(running=True, done=0, total=0, started=_now(), error=None)
        try:
            c = media.db(ro=True)
            albums = c.execute("SELECT folder, MAX(artist), MAX(album) FROM items WHERE type='music' AND nsfw=0 GROUP BY folder").fetchall()
            have = {r[0] for r in c.execute("SELECT folder FROM album_lookups")}
            c.close()
            todo = [a for a in albums if redo or a[0] not in have]
            _job["total"] = len(todo)
            for f, artist, album in todo:
                _job["current"] = album
                if (artist or "").startswith("_Unidentified"):
                    data = {"genres": [], "sources": {}, "skipped": "unidentified disc"}
                else:
                    data = lookup_album(artist or "", album or f.split("/")[-1])
                w = media.db()
                w.execute("INSERT OR REPLACE INTO album_lookups VALUES(?,?,?)", (f, _now(), json.dumps(data)))
                paths = [r[0] for r in w.execute("SELECT path FROM items WHERE folder=? AND nsfw=0 AND type='music'", (f,))]
                w.executemany("DELETE FROM song_tags WHERE path=? AND source='lookup'", [(x,) for x in paths])   # old guesses out, yours stay
                w.commit(); w.close()
                for g in data["genres"]:
                    put(paths, g, "lookup", "album genre from %s" % ", ".join(k for k in data["sources"] if not k.endswith("_error")))
                _job["done"] += 1
            # song titles that say so
            c = media.db(ro=True)
            for p, t in c.execute("SELECT path, COALESCE(title, name) FROM items WHERE type='music' AND nsfw=0").fetchall():
                if TITLE_INSTR.search(t or ""): put([p], "instrumental", "title", "the title says instrumental")
            c.close()
            media.audit("tags-lookup", reason="genres for %d album(s)" % len(todo))
        except Exception as e:
            _job["error"] = str(e)
        finally:
            _job.update(running=False, finished=_now(), current=None)

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True}

"""Listening history: which songs were played in Arkstead's own player, and when.

A song counts as played once 30 seconds of it have played (or half of it, for a short one). Only music in the
archive is counted, private (NSFW) songs never are, and nothing leaves this Mac. It feeds Library > Listening
(recently played, most played, never played) and can be switched off; switching it off keeps what's there.
"""
import datetime as dt, json, os, sqlite3, threading

from paths import SYSTEM

DB = os.path.join(SYSTEM, "plays.db")
CFG = os.path.join(SYSTEM, "status", "_plays.json")
_lock = threading.Lock()


def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS plays(path TEXT, at TEXT, secs REAL, device TEXT)")
    c.execute("CREATE INDEX IF NOT EXISTS plays_path ON plays(path)")
    c.execute("CREATE INDEX IF NOT EXISTS plays_at ON plays(at)")
    return c


def settings():
    try:
        with open(CFG) as f: s = json.load(f)
    except (FileNotFoundError, ValueError):
        s = {}
    return dict({"on": True}, **s)


def set_on(on):
    s = settings(); s["on"] = bool(on)
    os.makedirs(os.path.dirname(CFG), exist_ok=True)
    with open(CFG, "w") as f: json.dump(s, f)
    return s


def record(rel, secs, device=""):
    """Count one play of `rel` (a path inside the archive). Returns True when it was counted."""
    if not settings()["on"]: return False
    rel = str(rel or "").strip("/")
    if not rel.startswith(__import__("ruleset").folder("music") + "/") or ".." in rel.split("/"): return False
    import media
    c = media.db(ro=True); c.row_factory = sqlite3.Row
    row = c.execute("SELECT nsfw, type FROM items WHERE path=?", (rel,)).fetchone(); c.close()
    if not row or row["type"] != "music" or row["nsfw"]: return False
    with _lock:
        p = db()
        last = p.execute("SELECT at FROM plays WHERE path=? ORDER BY at DESC LIMIT 1", (rel,)).fetchone()
        now = dt.datetime.now()
        if last and (now - dt.datetime.fromisoformat(last["at"])).total_seconds() < 60:   # the same play reported twice
            p.close(); return False
        p.execute("INSERT INTO plays VALUES(?,?,?,?)", (rel, now.isoformat(timespec="seconds"), float(secs or 0), str(device or "")[:40]))
        p.commit(); p.close()
    try:
        import plugins; plugins.emit("song.played", path=rel, secs=float(secs or 0))
    except Exception: pass
    return True


def _names(paths):
    import media
    c = media.db(ro=True); c.row_factory = sqlite3.Row; out = {}
    for i in range(0, len(paths), 400):
        chunk = paths[i:i + 400]
        for r in c.execute("SELECT path, title, artist, album, duration, nsfw FROM items WHERE path IN (%s)" % ",".join("?" * len(chunk)), chunk):
            out[r["path"]] = dict(r)
    c.close()
    return out


def overview(limit=200):
    """Recently played and most played songs (still in the archive, not private), plus the album folders
    that have had any play, so the page can list the albums that never have."""
    p = db()
    recent = [dict(r) for r in p.execute("SELECT path, MAX(at) at, COUNT(*) n FROM plays GROUP BY path ORDER BY at DESC LIMIT ?", (limit * 2,))]
    most = [dict(r) for r in p.execute("SELECT path, MAX(at) at, COUNT(*) n FROM plays GROUP BY path ORDER BY n DESC, at DESC LIMIT ?", (limit * 2,))]
    folders = [r[0] for r in p.execute("SELECT DISTINCT path FROM plays")]
    tot = p.execute("SELECT COUNT(*), MIN(at) FROM plays").fetchone()
    p.close()
    names = _names(list({x["path"] for x in recent + most}))
    def keep(xs):
        out = []
        for x in xs:
            n = names.get(x["path"])
            if not n or n.get("nsfw"): continue                 # gone from the archive, or private
            out.append(dict(x, title=n.get("title") or os.path.splitext(os.path.basename(x["path"]))[0], artist=n.get("artist") or "",
                            album=n.get("album") or "", duration=n.get("duration")))
            if len(out) >= limit: break
        return out
    return {"recent": keep(recent), "most": keep(most), "played_folders": sorted({os.path.dirname(f) for f in folders}),
            "plays": tot[0], "since": tot[1], "settings": settings()}


def counts(days=None):
    """{path: times played}, all time or within the last `days` days. Used by the "Played" rules."""
    try:
        p = db()
        if days:
            since = (dt.datetime.now() - dt.timedelta(days=float(days))).isoformat(timespec="seconds")
            rows = p.execute("SELECT path, COUNT(*) FROM plays WHERE at>=? GROUP BY path", (since,)).fetchall()
        else:
            rows = p.execute("SELECT path, COUNT(*) FROM plays GROUP BY path").fetchall()
        p.close()
    except sqlite3.Error:
        return {}
    return {r[0]: r[1] for r in rows}


# ---------------------------------------------------------------- Library › Listening (songs first)
def _info(paths):
    """Index details for songs: names, album folder, length and their song tags (genre-like: pop, rock, instrumental…)."""
    import media
    c = media.db(ro=True); c.row_factory = sqlite3.Row; out = {}
    for i in range(0, len(paths), 400):
        chunk = paths[i:i + 400]; qm = ",".join("?" * len(chunk))
        for r in c.execute("SELECT path, title, name, artist, album, folder, duration, year, nsfw, added FROM items WHERE path IN (%s)" % qm, chunk):
            out[r["path"]] = dict(r, tags=[])
        try:
            for r in c.execute("SELECT path, tag FROM song_tags WHERE state='on' AND path IN (%s) ORDER BY tag" % qm, chunk):
                if r["path"] in out: out[r["path"]]["tags"].append(r["tag"])
        except sqlite3.Error: pass
    c.close()
    return out


def _song(x, n):
    """One song row for the page: what it is, where it lives, how often and when it was played."""
    folder = n.get("folder") or ""
    filed = "/Floating songs" not in folder and "/Unknown album" not in folder and "/_Unidentified" not in folder
    return dict(x, title=n.get("title") or n.get("name") or os.path.splitext(os.path.basename(x["path"]))[0],
                artist=n.get("artist") or "", album=n.get("album") or "", folder=folder if filed else "",
                duration=n.get("duration"), year=n.get("year"), tags=n.get("tags", [])[:6])


def _source(person):
    """The owner's plays (this file's own database) or one listener's (people.db, seen through a temporary view)."""
    if person is None: return db()
    import people
    c = people.db()
    c.execute("CREATE TEMP VIEW IF NOT EXISTS pplays AS SELECT path, at, secs FROM plays WHERE person=%d" % int(person))
    return c


def listening(limit=300, q="", never_sort="added", person=None):
    """Everything Library › Listening shows: totals, a 30-day chart, songs by recent / most plays, songs never played,
    and top artists and albums. Private songs and songs no longer in the archive are left out."""
    import media
    p = _source(person); T = "plays" if person is None else "pplays"
    per = [dict(r) for r in p.execute("SELECT path, COUNT(*) n, MAX(at) last, MIN(at) first, SUM(secs) secs FROM %s" % T + " GROUP BY path")]
    tot = p.execute("SELECT COUNT(*), MIN(at), SUM(secs) FROM %s" % T + "").fetchone()
    since30 = (dt.datetime.now() - dt.timedelta(days=29)).date().isoformat()
    days = {r[0]: r[1] for r in p.execute("SELECT substr(at,1,10) d, COUNT(*) FROM %s" % T + " WHERE at>=? GROUP BY d", (since30,))}
    week = p.execute("SELECT COUNT(*) FROM %s" % T + " WHERE at>=?", ((dt.datetime.now() - dt.timedelta(days=7)).isoformat(timespec="seconds"),)).fetchone()[0]
    p.close()
    info = _info([x["path"] for x in per])
    per = [x for x in per if x["path"] in info and not info[x["path"]].get("nsfw") and not __import__("ruleset").in_nsfw(x["path"])]
    ql = (q or "").strip().lower()
    hit = lambda n: not ql or ql in " ".join(str(n.get(k) or "") for k in ("title", "name", "artist", "album")).lower() + " " + " ".join(n.get("tags") or [])
    rows = [_song(x, info[x["path"]]) for x in per if hit(info[x["path"]])]
    recent = sorted(rows, key=lambda x: x["last"], reverse=True)[:limit]
    most = sorted(rows, key=lambda x: (x["n"], x["last"]), reverse=True)[:limit]
    arts, albs = {}, {}
    for x in per:
        n = info[x["path"]]
        a = (n.get("artist") or "").strip()
        if a and a.lower() not in ("various artists", "various", "unknown", "unknown artist"):
            e = arts.setdefault(a.lower(), {"artist": a, "n": 0, "songs": 0, "last": ""}); e["n"] += x["n"]; e["songs"] += 1; e["last"] = max(e["last"], x["last"])
        f = n.get("folder") or ""
        if n.get("album") and "/Floating songs" not in f and "/Unknown album" not in f and "/_Unidentified" not in f:
            e = albs.setdefault(f, {"album": n["album"], "artist": a, "folder": f, "n": 0, "songs": 0, "last": ""}); e["n"] += x["n"]; e["songs"] += 1; e["last"] = max(e["last"], x["last"])
    played = {x["path"] for x in per}
    c = media.db(ro=True); c.row_factory = sqlite3.Row
    import ruleset
    nev_all = [dict(r) for r in c.execute("SELECT path, title, name, artist, album, folder, duration, year, added FROM items WHERE type='music' AND nsfw=0")
               if not ruleset.in_nsfw(r["path"])]       # an NSFW folder deeper down (Music/…/NSFW/…) is private too
    c.close()
    nev = [r for r in nev_all if r["path"] not in played]
    nev_total = len(nev)
    if ql: nev = [r for r in nev if hit(r)]
    key = {"artist": lambda r: ((r["artist"] or "~").lower(), (r["album"] or "").lower(), r["path"]),
           "title": lambda r: ((r["title"] or r["name"] or "").lower(),)}.get(never_sort)
    nev.sort(key=key) if key else nev.sort(key=lambda r: -(r["added"] or 0))
    nev_paths = [r["path"] for r in nev[:limit]]
    ninfo = _info(nev_paths)
    never = [_song({"path": pth, "n": 0, "added": ninfo[pth].get("added")}, ninfo[pth]) for pth in nev_paths if pth in ninfo]
    music = sum(x["n"] * (info[x["path"]].get("duration") or 0) for x in per)
    return {"stats": {"plays": tot[0] or 0, "since": tot[1], "secs": round(music), "songs": len(per), "artists": len(arts), "albums": len(albs),
                      "week": week, "never": nev_total, "library": len(nev_all),
                      "top_artist": max(arts.values(), key=lambda e: e["n"])["artist"] if arts else None},
            "days": [{"d": (dt.date.fromisoformat(since30) + dt.timedelta(days=i)).isoformat(), "n": days.get((dt.date.fromisoformat(since30) + dt.timedelta(days=i)).isoformat(), 0)} for i in range(30)],
            "recent": recent, "most": most, "never": never, "never_matched": len(nev),
            "artists": sorted(arts.values(), key=lambda e: (-e["n"], e["artist"].lower()))[:limit],
            "albums": sorted(albs.values(), key=lambda e: (-e["n"], e["album"].lower()))[:limit],
            "settings": settings() if person is None else {"on": True}}


def history(rel):
    """Every counted play of one song, newest first, with its details."""
    p = db()
    plays = [dict(r) for r in p.execute("SELECT at, secs, device FROM plays WHERE path=? ORDER BY at DESC LIMIT 500", (rel,))]
    p.close()
    n = _info([rel]).get(rel) or {}
    if n.get("nsfw"): return {"path": rel, "plays": [], "private": True}
    return dict(_song({"path": rel, "n": len(plays)}, n) if n else {"path": rel}, plays=plays,
                first=plays[-1]["at"] if plays else None, last=plays[0]["at"] if plays else None, secs=round(sum(x["secs"] or 0 for x in plays)))

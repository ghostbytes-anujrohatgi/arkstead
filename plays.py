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
    if not rel.startswith("Music/") or ".." in rel.split("/"): return False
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

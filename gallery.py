"""Photos and home videos for the Library: list them (by date, searchable, filterable) and make small previews.

Previews come from macOS Quick Look (qlmanage), which reads JPEG, HEIC, RAW (ORF, CR2, NEF…) and video poster
frames. They are cached in _system/thumbs; the originals are only ever read. NSFW is never listed here.
"""
import hashlib, os, re, sqlite3, subprocess, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import SYSTEM, ARCHIVE
IDX = os.path.join(SYSTEM, "index.db")
THUMBS = os.path.join(SYSTEM, "thumbs")
SIZES = (360, 1600)
_sem = threading.BoundedSemaphore(3)
SORTS = {"new": "COALESCE(date, year, '') DESC, path DESC", "old": "COALESCE(date, year, '') ASC, path ASC",
         "name": "name COLLATE NOCASE", "size": "size DESC", "length": "duration DESC"}


def _db():
    return sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=5)


def listing(kind, q="", year="", month="", ext="", sort="new", offset=0, limit=200, nsfw=False, fav=False, mark=""):
    """nsfw=True lists only the NSFW folder (the owner opened that tab; it's never mixed into the normal lists)."""
    if kind not in ("photo", "video"): raise ValueError("photos or videos")
    priv = "(nsfw=1 OR top LIKE 'NSFW%')" if nsfw else "nsfw=0 AND top NOT LIKE 'NSFW%' AND " + NOT_MOVIE   # movies have their own page
    w, a = ["type=?", priv], [kind]
    if year: w.append("COALESCE(substr(date,1,4), year)=?"); a.append(str(year))
    if month: w.append("substr(date,6,2)=?"); a.append("%02d" % int(month))
    if ext: w.append("ext=?"); a.append(ext.lower())
    if fav: w.append("path IN (SELECT path FROM favorites)")
    import media; mw = media.mark_sql(mark)
    if mw: w.append("path IN (SELECT path FROM song_marks WHERE %s)" % mw)
    for t in (q or "").split():
        w.append("(path LIKE ? OR name LIKE ? OR date LIKE ?)"); a += ["%" + t + "%"] * 3
    where = " WHERE " + " AND ".join(w)
    c = _db(); c.row_factory = sqlite3.Row
    try:
        tot = c.execute("SELECT COUNT(*), SUM(size), SUM(duration) FROM items" + where, a).fetchone()
        rows = [dict(r) for r in c.execute("SELECT path, name, ext, size, duration, width, height, date, year, shelf, folder FROM items%s ORDER BY %s LIMIT ? OFFSET ?"
                                           % (where, SORTS.get(sort, SORTS["new"])), a + [int(limit), int(offset)])]
        base = ["type=?", priv]
        years = c.execute("SELECT COALESCE(substr(date,1,4), year) y, COUNT(*) FROM items WHERE %s GROUP BY y ORDER BY y DESC" % " AND ".join(base), [kind]).fetchall()
        exts = c.execute("SELECT ext, COUNT(*) FROM items WHERE %s GROUP BY ext ORDER BY 2 DESC" % " AND ".join(base), [kind]).fetchall()
        months = c.execute("SELECT substr(date,6,2) m, COUNT(*) FROM items WHERE %s AND COALESCE(substr(date,1,4), year)=? GROUP BY m ORDER BY m" % " AND ".join(base), [kind, str(year)]).fetchall() if year else []
    finally:
        c.close()
    return {"rows": rows, "matched": tot[0] or 0, "size": tot[1] or 0, "duration": tot[2] or 0,
            "years": [[y, n] for y, n in years if y], "exts": [[e, n] for e, n in exts if e], "months": [[m, n] for m, n in months if m]}


NOT_MOVIE = "top NOT IN ('Movies','TV') AND path NOT LIKE 'Videos/Movies/%'"
POSTER = ("poster", "folder", "cover", "movie")
_YEAR = re.compile(r"\((\d{4})\)")


def movies():
    """One card per movie folder, from Movies/<Title> (the disc station) and Videos/Movies/<Title> ("This is a movie…").
    Main film = the longest video; Extras/ and other videos count as extras; a poster/folder/cover picture is used
    when there is one, else a frame of the film. Nothing is read beyond the index."""
    c = _db(); c.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT path, name, ext, type, size, duration, width, height, mtime FROM items WHERE nsfw=0 AND "
            "(top='Movies' OR path LIKE 'Videos/Movies/%') AND type IN ('video','artwork','photo')")]
    finally:
        c.close()
    by = {}
    for r in rows:
        parts = r["path"].split("/")
        root = parts[:3] if parts[0] == "Videos" else parts[:2]
        if len(parts) <= len(root): continue                     # a file sitting loose in Movies/
        m = by.setdefault("/".join(root), {"folder": "/".join(root), "files": [], "pics": []})
        (m["files"] if r["type"] == "video" else m["pics"]).append(r)
    out = []
    for f, m in by.items():
        if not m["files"]: continue
        main = max(m["files"], key=lambda r: (r["duration"] or 0, r["size"] or 0))
        name = f.split("/")[-1]
        y = _YEAR.search(name)
        title = re.sub(r"\s*\[[A-Z]+-\d+\]\s*$", "", _YEAR.sub("", name)).strip(" -") or name
        pic = next((p for k in POSTER for p in m["pics"] if os.path.splitext(p["name"])[0].lower() == k), None)
        h = main["height"] or 0
        disc = any("/Disc/" in r["path"] or r["ext"] in ("iso",) for r in m["files"]) or os.path.isdir(os.path.join(ARCHIVE, f, "Disc"))
        out.append({"folder": f, "title": title, "year": y.group(1) if y else "", "main": main["path"], "ext": main["ext"],
                    "duration": main["duration"] or 0, "height": h, "res": "4K" if h >= 2000 else "HD" if h >= 700 else "SD" if h else "",
                    "extras": len(m["files"]) - 1, "size": sum(r["size"] or 0 for r in m["files"]), "disc": disc,
                    "poster": pic["path"] if pic else "", "added": max(r["mtime"] or 0 for r in m["files"])})
    out.sort(key=lambda m: m["title"].lower())
    return {"movies": out}


def thumb(rel, size=360, nsfw=False):
    """Path of a cached PNG preview for an archive photo or video (made on first ask)."""
    size = 1600 if int(size or 360) > 400 else 360
    rel = (rel or "").strip("/")
    full = os.path.realpath(os.path.join(ARCHIVE, rel))
    in_nsfw = full.startswith(os.path.join(ARCHIVE, "NSFW") + "/")
    if not full.startswith(ARCHIVE + "/") or (in_nsfw and not nsfw): raise ValueError("not available")
    if not os.path.isfile(full): raise ValueError("missing")
    st = os.stat(full)
    key = hashlib.sha1(("%s|%d|%d" % (rel, st.st_mtime, size)).encode()).hexdigest()
    out = os.path.join(THUMBS, "nsfw" if in_nsfw else "", key[:2], key + ".jpg")     # NSFW previews kept apart
    if os.path.exists(out): return out
    old = out[:-4] + ".png"            # previews made before JPEG: about 5x bigger to send, so convert once
    if os.path.exists(old) and _to_jpeg(old, out): return out
    none = out[:-4] + ".none"          # remembered "macOS can't preview this" (until the file changes)
    ext = os.path.splitext(full)[1].lower().lstrip(".")
    if ext in QL_CANT or os.path.exists(none): raise ValueError("no preview for this file")
    with _sem:
        if os.path.exists(out): return out
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with tempfile.TemporaryDirectory(dir=THUMBS) as td:
            try:
                subprocess.run(["qlmanage", "-t", "-s", str(size), "-o", td, full], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            except subprocess.TimeoutExpired:
                pass
            made = [f for f in os.listdir(td) if f.endswith(".png")]
            if not made:
                open(none, "w").close()
                raise ValueError("no preview for this file")
            if not _to_jpeg(os.path.join(td, made[0]), out): os.replace(os.path.join(td, made[0]), old); return old
    return out


def _to_jpeg(png, out):
    """Quick Look makes PNGs; photos and video frames are far smaller as JPEG. The PNG was our own cache file."""
    tmp = out + ".part"
    try:
        subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "82", png, "--out", tmp],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True)
        os.replace(tmp, out); os.remove(png); return True
    except (subprocess.SubprocessError, OSError):
        try: os.remove(tmp)
        except OSError: pass
        return os.path.exists(out)             # another request may have just made it


# Quick Look has no reader for these, so don't make every request wait for it to fail
QL_CANT = {"webm", "mkv", "avi", "flv", "wmv", "ogv", "rm", "rmvb", "divx", "vob"}


def warm():
    """Make the small previews for every photo and home video in the background (once; later only new files)."""
    def loop():
        time.sleep(120)                      # after the server has filled its page caches (it shares the drive)
        try: os.nice(10)
        except OSError: pass
        while True:
            try:
                c = _db()
                paths = [r[0] for r in c.execute("SELECT path FROM items WHERE type IN ('photo','video') AND nsfw=0 AND top NOT LIKE 'NSFW%' "
                                                 "ORDER BY COALESCE(date, year, '') DESC")]
                npaths = [r[0] for r in c.execute("SELECT path FROM items WHERE type IN ('photo','video') AND (nsfw=1 OR top LIKE 'NSFW%') "
                                                  "ORDER BY COALESCE(date, year, '') DESC")]
                c.close()
                for p in paths:
                    try: thumb(p, 360)
                    except Exception: pass
                    time.sleep(0.05)
                for p in npaths:            # NSFW previews too, kept in their own folder; only shown when asked for
                    try: thumb(p, 360, nsfw=True)
                    except Exception: pass
                    time.sleep(0.05)
            except Exception:
                pass
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True).start()

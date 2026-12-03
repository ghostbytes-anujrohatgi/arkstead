#!/usr/bin/env python3
"""Media index, search, export and Views (symlink projections) for Arkstead.

  index.db   one row per file in the archive (Music/, Photos/, Videos/, NSFW/), probed with ffprobe.
  views.json saved searches that are laid out as folders of symlinks pointing back into the archive.

Safety:
  * Nothing here changes an archive file.  Export only copies OUT of the archive (verified with sha256).
  * A view folder only ever contains symlinks and folders we made.  Rebuilding swaps in a fresh tree and
    removes the old one link by link; if a real file turns up in it, that file is left alone.
  * NSFW is left out of search unless asked for, and a view that includes it can only live in NSFW/_Views.

CLI:  media.py build            update the index (and rebuild auto views if anything changed)
      media.py views            rebuild every view
"""
import concurrent.futures as cf, datetime as dt, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from paths import SYSTEM, ARCHIVE  # noqa: E402
IDX = os.path.join(SYSTEM, "index.db")
VIEWS_JSON = os.path.join(SYSTEM, "views.json")
VIEWS_ROOT = os.path.join(os.path.dirname(ARCHIVE), "Views")          # e.g. <drive>/Views, beside the archive folder
NSFW_VIEWS = os.path.join(ARCHIVE, "NSFW", "_Views")
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
TOPS = ("Music", "Photos", "Videos", "NSFW")
AUDIO = {"mp3", "flac", "aiff", "aif", "wav", "m4a", "m4b", "aac", "alac", "ogg", "oga", "opus", "wma", "ape", "wv", "dsf", "dff", "mka", "mpc", "ac3", "dts", "caf", "amr"}
LOSSLESS = {"flac", "alac", "ape", "wavpack", "tta", "mlp", "truehd", "wmalossless"}
IMAGE = {"jpg", "jpeg", "png", "heic", "heif", "hif", "avif", "webp", "jxl", "bmp", "tif", "tiff", "gif", "psd", "orf", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "dng", "raf", "rw2", "pef", "srw", "x3f", "3fr", "iiq", "erf", "kdc", "mos", "mrw"}
VIDEO = {"mov", "mp4", "m4v", "mkv", "avi", "webm", "mts", "m2ts", "3gp", "3g2", "wmv", "asf", "mpg", "mpeg", "m2v", "vob", "flv", "f4v", "ogv", "divx", "xvid", "mxf", "dv", "hevc", "insv", "lrv"}
SKIP_DIRS = {"_Views", ".Trashes", ".Spotlight-V100", ".fseventsd"}
QUALITY_ORDER = ["hires", "lossless", "good", "ok", "low"]
_lock = threading.Lock()
state = {"building": False, "last": None, "changed": 0, "error": None}


def audit(event, **f):
    try:
        import archiver
        archiver.audit_file(event, **f)
    except Exception:
        pass


# ---------------------------------------------------------------- index
def db(ro=False):
    if ro:
        if not os.path.exists(IDX): init()
        c = sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=15)
    else:
        c = sqlite3.connect(IDX, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init():
    c = sqlite3.connect(IDX, timeout=30)
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS song_tags(path TEXT, tag TEXT, source TEXT, state TEXT DEFAULT 'on', note TEXT, ts TEXT,
        PRIMARY KEY(path, tag));
    CREATE TABLE IF NOT EXISTS items(path TEXT PRIMARY KEY, top TEXT, type TEXT, shelf TEXT, folder TEXT, name TEXT,
        ext TEXT, size INT, mtime REAL, duration REAL, codec TEXT, bits INT, rate INT, kbps INT, width INT, height INT,
        quality TEXT, artist TEXT, album TEXT, title TEXT, track INT, year TEXT, date TEXT, nsfw INT);
    CREATE INDEX IF NOT EXISTS items_folder ON items(folder);
    CREATE INDEX IF NOT EXISTS items_type ON items(type, quality);
    CREATE TABLE IF NOT EXISTS favorites(path TEXT PRIMARY KEY, ts TEXT);
    """)
    c.commit(); c.close()


def kind_of(top, ext):
    if ext in AUDIO: return "music"
    if ext in VIDEO: return "video" if top != "Music" else "other"
    if ext in IMAGE: return "photo" if top in ("Photos", "NSFW") else "artwork"
    return "other"


def tier(codec, bits, rate, kbps, ext):
    lossless = (codec or "") in LOSSLESS or (codec or "").startswith(("pcm_", "dsd_")) or ext in ("flac", "aiff", "aif", "wav", "alac", "ape", "wv", "dsf", "dff")
    if lossless:
        return "hires" if (bits or 16) >= 24 or (rate or 44100) > 48000 else "lossless"
    k = kbps or 0
    return "good" if k >= 256 else "ok" if k >= 192 else "low" if k else None


def _tags(d):
    t = {}
    for src in [d.get("format", {}).get("tags", {})] + [s.get("tags", {}) for s in d.get("streams", [])]:
        for k, v in (src or {}).items():
            t.setdefault(k.lower(), v)
    return t


def probe(full):
    try:
        out = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", full],
                             capture_output=True, text=True, timeout=60).stdout
        return json.loads(out or "{}")
    except Exception:
        return {}


def date_from(rel, mtime):
    m = re.search(r"/((?:19|20)\d\d)-(\d\d)-(\d\d)(?:/|$)", "/" + rel)
    if m: return "%s-%s-%s" % m.groups()
    return dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")


DISC_ID = re.compile(r"^(CD|DVD|BD)-\d{3,5}$", re.I)


def row_for(rel, st):
    parts = rel.split("/")
    top, ext = parts[0], os.path.splitext(rel)[1].lower().lstrip(".")
    typ = kind_of(top, ext)
    r = dict(path=rel, top=top, type=typ, shelf=parts[1] if len(parts) > 2 else "", folder=os.path.dirname(rel),
             name=os.path.splitext(parts[-1])[0], ext=ext, size=st.st_size, mtime=st.st_mtime, duration=None, codec=None,
             bits=None, rate=None, kbps=None, width=None, height=None, quality=None, artist=None, album=None, title=None,
             track=None, year=None, date=date_from(rel, st.st_mtime), nsfw=1 if top == "NSFW" else 0)
    if typ in ("music", "video"):
        d = probe(os.path.join(ARCHIVE, rel))
        f = d.get("format", {})
        st_a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), {})
        st_v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video" and s.get("codec_name") not in ("mjpeg", "png")), {})
        t = _tags(d)
        try: r["duration"] = float(f.get("duration") or 0) or None
        except ValueError: pass
        main = st_a if typ == "music" else st_v
        r["codec"] = main.get("codec_name")
        r["bits"] = int(st_a.get("bits_per_raw_sample") or st_a.get("bits_per_sample") or 0) or None
        r["rate"] = int(st_a.get("sample_rate") or 0) or None
        br = st_a.get("bit_rate") or f.get("bit_rate")
        r["kbps"] = int(int(br) / 1000) if br and str(br).isdigit() else None
        r["width"], r["height"] = st_v.get("width"), st_v.get("height")
        if typ == "music":
            r["quality"] = tier(r["codec"], r["bits"], r["rate"], r["kbps"], ext)
            r["artist"] = t.get("album_artist") or t.get("albumartist") or t.get("artist")
            r["album"], r["title"] = t.get("album"), t.get("title") or r["name"]
            if r["album"] and DISC_ID.match(r["album"].strip()):     # "CD-0029" is the disc it came from, not its album
                m = re.search(r"originally on (.+)$", str(t.get("comment") or t.get("description") or ""))
                r["album"] = m.group(1).strip() if m else None
            tr = re.match(r"\d+", str(t.get("track") or ""))
            r["track"] = int(tr.group()) if tr else None
            y = re.match(r"\d{4}", str(t.get("date") or t.get("year") or ""))
            r["year"] = y.group() if y else None
        else:
            r["title"] = t.get("title") or r["name"]
            y = re.match(r"\d{4}", str(t.get("date") or t.get("creation_time") or ""))
            r["year"] = y.group() if y else r["date"][:4]
    else:
        r["title"], r["year"] = r["name"], r["date"][:4]
    if typ == "music":     # fall back to the archive's own Artist/Year - Album folders
        if not r["album"] or not r["artist"]:
            fp = r["folder"].split("/")
            if len(fp) >= 4 and not fp[2].startswith("_") and fp[3] != "Floating songs" and not DISC_ID.match(fp[3]):
                r["artist"] = r["artist"] or fp[2]
                m = re.match(r"(\d{4}) - (.*)", fp[3])
                r["album"] = r["album"] or (m.group(2) if m else fp[3])
                r["year"] = r["year"] or (m.group(1) if m else None)
    return r


COLS = ["path", "top", "type", "shelf", "folder", "name", "ext", "size", "mtime", "duration", "codec", "bits", "rate", "kbps",
        "width", "height", "quality", "artist", "album", "title", "track", "year", "date", "nsfw"]


def build(log=print):
    """Incremental: only new or changed files are probed. Returns the number of rows added, changed or removed."""
    if not _lock.acquire(blocking=False):
        return 0
    state.update(building=True, error=None)
    try:
        init()
        c = db()
        have = {r["path"]: (r["size"], r["mtime"]) for r in c.execute("SELECT path,size,mtime FROM items")}
        seen, todo = set(), []
        for top in TOPS:
            base = os.path.join(ARCHIVE, top)
            for dp, dns, fns in os.walk(base):
                dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".") and not os.path.islink(os.path.join(dp, d))]
                for fn in fns:
                    if fn.startswith(".") or fn.endswith((".part", ".tmp")): continue
                    full = os.path.join(dp, fn)
                    if os.path.islink(full): continue
                    rel = os.path.relpath(full, ARCHIVE)
                    st = os.stat(full)
                    seen.add(rel)
                    if have.get(rel) != (st.st_size, st.st_mtime):
                        todo.append((rel, st))
        gone = set(have) - seen
        log("index: %d files, %d new or changed, %d gone" % (len(seen), len(todo), len(gone)))
        done = 0
        with cf.ThreadPoolExecutor(8) as ex:
            for r in ex.map(lambda a: row_for(*a), todo):
                c.execute("INSERT OR REPLACE INTO items(%s) VALUES(%s)" % (",".join(COLS), ",".join("?" * len(COLS))), [r[k] for k in COLS])
                done += 1
                if done % 200 == 0:
                    c.commit(); log("index: probed %d of %d" % (done, len(todo)))
        for p in gone:
            c.execute("DELETE FROM items WHERE path=?", (p,))
        c.commit(); c.close()
        n = len(todo) + len(gone)
        state.update(last=dt.datetime.now().isoformat(timespec="seconds"), changed=n)
        if n:
            for v in load_views():
                if v.get("auto", True):
                    try: build_view(v["id"], log=log)
                    except Exception as e: log("view %s: %s" % (v.get("name"), e))
            try:
                import cassettes; cassettes.refresh(None, "new or changed music")   # cassettes filled from a search
            except Exception as e: log("cassettes: %s" % e)
        return n
    except Exception as e:
        state["error"] = str(e); raise
    finally:
        state["building"] = False
        _lock.release()


# ---------------------------------------------------------------- search
def _list(v):
    if v is None: return []
    if isinstance(v, list): return [x for x in v if x not in ("", None)]
    return [x for x in str(v).split(",") if x]


def _num(v):
    try: return float(v) if v not in (None, "") else None
    except ValueError: return None


def where(p, skip=None):
    """SQL filter for a query dict. `skip` leaves one facet out (for facet counts)."""
    w, a = [], []
    if not p.get("nsfw"): w.append("i.nsfw=0")
    elif p.get("nsfw_only"): w.append("i.nsfw=1")
    for key, col in (("type", "i.type"), ("quality", "i.quality"), ("shelf", "i.top || '/' || i.shelf"), ("format", "i.ext")):
        vals = _list(p.get(key))
        if vals and key != skip:
            w.append("%s IN (%s)" % (col, ",".join("?" * len(vals)))); a += vals
    if p.get("fav"): w.append("i.path IN (SELECT path FROM favorites)")
    tg = [str(x).strip().lower() for x in _list(p.get("tags")) if str(x).strip()]
    words, not_tg = [], []
    for t in str(p.get("q") or "").split():       # "#instrumental" / "tag:instrumental" / "-#live" in the search box
        m = re.match(r"^(-?)(?:#|tag:)(.+)$", t, re.I)
        if m: (not_tg if m.group(1) else tg).append(m.group(2).lower().replace("_", " "))
        else: words.append(t)
    if tg and skip != "tags":
        for t in tg:                                              # every picked tag must be on the song
            w.append("i.path IN (SELECT path FROM song_tags WHERE tag=? AND state='on')"); a.append(t)
    for t in [str(x).strip().lower() for x in _list(p.get("not_tags")) if str(x).strip()] + not_tg:
        w.append("i.path NOT IN (SELECT path FROM song_tags WHERE tag=? AND state='on')"); a.append(t)
    if isinstance(p.get("folders"), list) and p["folders"]:      # albums picked by hand
        fs = [str(x) for x in p["folders"]][:5000]
        w.append("i.folder IN (%s)" % ",".join("?" * len(fs))); a += fs
    if isinstance(p.get("paths"), list) and p["paths"]:          # a fixed list (e.g. a restored cassette version)
        ps = [str(x) for x in p["paths"]][:30000]
        w.append("i.path IN (%s)" % ",".join("?" * len(ps))); a += ps
    for key, op in (("year_min", ">="), ("year_max", "<=")):
        if _num(p.get(key)) is not None: w.append("CAST(i.year AS INT) %s ?" % op); a.append(int(_num(p.get(key))))
    if p.get("artist_is"):        # one artist exactly, also as the lead on "X feat. Y" / "X & Y" songs
        v = str(p["artist_is"]).strip().lower()
        w.append("(LOWER(TRIM(i.artist))=? OR " + " OR ".join(["LOWER(i.artist) LIKE ?"] * 5) + ")")
        a += [v] + [v + s + "%" for s in (" feat", " ft.", " & ", ", ", " featuring")]
    for key, col in (("album_q", "i.album"), ("artist_q", "i.artist"), ("folder_q", "i.folder"), ("title_q", "COALESCE(i.title, i.name)")):
        if p.get(key): w.append("%s LIKE ?" % col); a.append("%" + str(p[key]).strip() + "%")
    for key, op in (("added_min", ">="), ("added_max", "<")):
        if p.get(key):
            try:
                t = dt.datetime.strptime(str(p[key])[:10], "%Y-%m-%d")
                if op == "<": t += dt.timedelta(days=1)            # "to" date includes that whole day
                w.append("i.mtime %s ?" % op); a.append(t.timestamp())
            except ValueError: pass
    for t in words:     # a plain word also finds songs carrying a tag of that name
        w.append("(i.path LIKE ? OR i.artist LIKE ? OR i.album LIKE ? OR i.title LIKE ? OR "
                 "i.path IN (SELECT path FROM song_tags WHERE tag=? AND state='on'))"); a += ["%" + t + "%"] * 4 + [t.lower()]
    if p.get("group", "album") == "track":
        if _num(p.get("len_min")) is not None: w.append("i.duration >= ?"); a.append(_num(p["len_min"]) * 60)
        if _num(p.get("len_max")) is not None: w.append("i.duration <= ?"); a.append(_num(p["len_max"]) * 60)
        if _num(p.get("size_min")) is not None: w.append("i.size >= ?"); a.append(_num(p["size_min"]) * 1e6)
        if _num(p.get("size_max")) is not None: w.append("i.size <= ?"); a.append(_num(p["size_max"]) * 1e6)
    if not _list(p.get("type")) or skip == "type":
        w.append("i.type IN ('music','photo','video')")
    return (" WHERE " + " AND ".join(w)) if w else "", a


def having(p):
    h, a = [], []
    if p.get("group", "album") == "album":
        for key, expr, mul, op in (("len_min", "SUM(i.duration)", 60, ">="), ("len_max", "SUM(i.duration)", 60, "<="),
                                   ("size_min", "SUM(i.size)", 1e6, ">="), ("size_max", "SUM(i.size)", 1e6, "<=")):
            if _num(p.get(key)) is not None: h.append("%s %s ?" % (expr, op)); a.append(_num(p[key]) * mul)
    return (" HAVING " + " AND ".join(h)) if h else "", a


SORTS = {"quality": "qrank, year DESC", "year": "year DESC", "added": "mtime DESC", "size": "size DESC",
         "length": "duration DESC", "name": "label COLLATE NOCASE"}
QRANK = "CASE i.quality WHEN 'hires' THEN 0 WHEN 'lossless' THEN 1 WHEN 'good' THEN 2 WHEN 'ok' THEN 3 WHEN 'low' THEN 4 ELSE 5 END"


def search(p, offset=0, limit=100):
    c = db(ro=True)
    try:
        w, a = where(p)
        sort = SORTS.get(p.get("sort") or "quality", SORTS["quality"])
        if p.get("group", "album") == "album":
            h, ha = having(p)
            sql = ("SELECT i.folder AS key, i.folder AS folder, MAX(i.artist) AS artist, MAX(i.album) AS album, MAX(i.year) AS year, "
                   "MIN(i.type) AS type, MAX(i.top) AS top, MAX(i.shelf) AS shelf, COUNT(*) AS files, SUM(i.duration) AS duration, "
                   "SUM(i.size) AS size, MAX(%s) AS qrank, GROUP_CONCAT(DISTINCT i.ext) AS formats, MAX(i.mtime) AS mtime, "
                   "MAX(i.bits) AS bits, MAX(i.rate) AS rate, MIN(i.kbps) AS kbps_min, "
                   "COALESCE(MAX(i.album), i.folder) AS label, "
                   "SUM(CASE WHEN f.path IS NULL THEN 0 ELSE 1 END) AS favs "
                   "FROM items i LEFT JOIN favorites f ON f.path=i.path %s GROUP BY i.folder %s") % (QRANK, w, h)
            args = a + ha
        else:
            sql = ("SELECT i.path AS key, 1 AS files, i.*, %s AS qrank, i.title AS label, CASE WHEN f.path IS NULL THEN 0 ELSE 1 END AS favs "
                   "FROM items i LEFT JOIN favorites f ON f.path=i.path %s") % (QRANK, w)
            args = a
        total = c.execute("SELECT COUNT(*), SUM(files), SUM(size), SUM(duration) FROM (%s)" % sql, args).fetchone()
        rows = [dict(r) for r in c.execute("SELECT * FROM (%s) ORDER BY %s LIMIT ? OFFSET ?" % (sql, sort), args + [limit, offset])]
        for r in rows:
            r["quality"] = QUALITY_ORDER[r["qrank"]] if r.get("qrank") is not None and r["qrank"] < 5 else None
        facets = {}
        for key, col in (("type", "i.type"), ("quality", "i.quality"), ("shelf", "i.top || '/' || i.shelf"), ("format", "i.ext")):
            fw, fa = where(p, skip=key)
            facets[key] = {r[0]: r[1] for r in c.execute("SELECT %s, COUNT(*) FROM items i %s GROUP BY 1 ORDER BY 2 DESC" % (col, fw), fa) if r[0]}
        try:
            fw, fa = where(p, skip="tags")
            facets["tags"] = {r[0]: r[1] for r in c.execute("SELECT t.tag, COUNT(*) FROM items i JOIN song_tags t ON t.path=i.path AND t.state='on' %s GROUP BY 1 ORDER BY 2 DESC LIMIT 40" % fw, fa)}
        except sqlite3.OperationalError:
            facets["tags"] = {}
        fw, fa = where(dict(p, nsfw=True), skip="type")
        nsfw_n = c.execute("SELECT COUNT(*) FROM items i %s AND i.nsfw=1" % (fw or " WHERE 1"), fa).fetchone()[0]
        return {"rows": rows, "matched": total[0] or 0, "files": total[1] or 0, "size": total[2] or 0, "duration": total[3] or 0,
                "facets": facets, "nsfw_hidden": 0 if p.get("nsfw") else nsfw_n, "index": dict(state, items=c.execute("SELECT COUNT(*) FROM items").fetchone()[0])}
    finally:
        c.close()


MIX_KEYS = ("also", "except", "best_only", "no_burned")


def files_for(p, keys=None):
    """All files a query stands for. A view can mix several searches: "also" (more parts, added), "except" (parts left
    out), "best_only" (a song you have more than once is its best copy, once) and "no_burned" (skip CDs burned from MP3s)."""
    base = {k: v for k, v in p.items() if k not in MIX_KEYS}
    rows = _files_one(base, keys)
    if keys is not None or not any(p.get(k) for k in MIX_KEYS): return rows
    inherit = {k: p[k] for k in ("nsfw", "nsfw_only") if p.get(k)}
    seen = {r["path"] for r in rows}
    for sub in p.get("also") or []:
        if not isinstance(sub, dict): continue
        for r in _files_one(dict(inherit, **{k: v for k, v in sub.items() if k not in MIX_KEYS})):
            if r["path"] not in seen: seen.add(r["path"]); rows.append(r)
    out_paths = set()
    for sub in p.get("except") or []:
        if isinstance(sub, dict): out_paths |= {r["path"] for r in _files_one(dict(inherit, **{k: v for k, v in sub.items() if k not in MIX_KEYS}))}
    if out_paths: rows = [r for r in rows if r["path"] not in out_paths]
    if p.get("no_burned") or p.get("best_only"):
        import albums
        if p.get("no_burned"):
            burnt = {f for f, v in albums.burned_albums().items() if v}
            rows = [r for r in rows if r["folder"] not in burnt]
        if p.get("best_only"):
            stk = albums.stacks(); have = {r["path"] for r in rows}; swap = {}
            for r in rows:
                st = stk.get(r["path"])
                if st and st["best"] != r["path"] and os.path.isfile(os.path.join(ARCHIVE, st["best"])): swap[r["path"]] = st["best"]
            if swap:
                c = db(ro=True)
                best = {x["path"]: dict(x) for x in c.execute("SELECT * FROM items WHERE path IN (%s)" % ",".join("?" * len(set(swap.values()))), list(set(swap.values())))}
                c.close()
                out, used = [], set()
                for r in rows:
                    r2 = best.get(swap.get(r["path"]), r) if r["path"] in swap else r
                    if r2["path"] in used: continue
                    used.add(r2["path"]); out.append(r2)
                rows = out
    return rows


def _files_one(p, keys=None):
    """All files one query (or a selection of its rows) stands for. Albums expand to their matching files."""
    c = db(ro=True)
    try:
        w, a = where(p)
        if p.get("group", "album") == "album":
            h, ha = having(p)
            folders = [r[0] for r in c.execute("SELECT i.folder FROM items i %s GROUP BY i.folder %s" % (w, h), a + ha)]
            if keys is not None:
                ks = set(keys); folders = [f for f in folders if f in ks]
            out = []
            for i in range(0, len(folders), 400):
                chunk = folders[i:i + 400]
                out += [dict(r) for r in c.execute("SELECT i.* FROM items i %s %s i.folder IN (%s) ORDER BY i.folder, i.track, i.name" % (
                    w, "AND" if w else "WHERE", ",".join("?" * len(chunk))), a + chunk)]
            return out
        rows = [dict(r) for r in c.execute("SELECT i.* FROM items i %s ORDER BY i.folder, i.track, i.name" % w, a)]
        if keys is not None:
            ks = set(keys); rows = [r for r in rows if r["path"] in ks]
        return rows
    finally:
        c.close()


def covers_in(folder):
    for n in ("cover.jpg", "folder.jpg", "cover.png", "front.jpg"):
        if os.path.isfile(os.path.join(ARCHIVE, folder, n)): return os.path.join(folder, n)
    return None


def set_favorite(paths, on):
    init()
    c = db()
    ts = dt.datetime.now().isoformat(timespec="seconds")
    for p in paths:
        if on: c.execute("INSERT OR IGNORE INTO favorites VALUES(?,?)", (p, ts))
        else: c.execute("DELETE FROM favorites WHERE path=?", (p,))
    c.commit(); c.close()
    audit("favorite" if on else "unfavorite", paths=list(paths)[:500], n=len(paths), by="owner (web UI)")     # a record, so lost stars can be put back
    return len(paths)


def repath(pairs):
    """Files we moved inside the archive: their favorites and song tags follow them (call before forget())."""
    c = db()
    for o, n in pairs:
        for t in ("favorites", "song_tags"):
            try: c.execute("UPDATE OR IGNORE %s SET path=? WHERE path=?" % t, (n, o))
            except sqlite3.OperationalError: pass
    c.commit(); c.close()



def forget(paths):
    """Drop index rows (and favorites) for files or folders that are no longer there."""
    c = db()
    for p in paths:
        p = p.strip("/")
        for t in ("items", "favorites", "song_tags"):
            c.execute("DELETE FROM %s WHERE path=? OR path LIKE ? ESCAPE '\\'" % t, (p, p.replace("%", "\\%").replace("_", "\\_") + "/%"))
    c.commit(); c.close()


def favorites(prefix=""):
    c = db(ro=True)
    try: return [r[0] for r in c.execute("SELECT path FROM favorites WHERE path LIKE ? ORDER BY ts DESC", (prefix + "%",))]
    except sqlite3.OperationalError: return []
    finally: c.close()


# ---------------------------------------------------------------- layout templates
TOKENS = ["artist", "album", "year", "title", "track", "letter", "format", "quality", "date", "yyyy", "mm", "dd", "shelf", "filename", "folder"]
QUAL_LABEL = {"hires": "Hi-Res", "lossless": "Lossless", "good": "Lossy 256+", "ok": "Lossy 192", "low": "Lossy low"}


def clean(s, n=120):
    s = re.sub(r'[/:\\\x00-\x1f]', "-", str(s)).strip().strip(".") or "_"
    return s[:n]


def render(tpl, r):
    name = r.get("artist") or ""
    v = {"artist": r.get("artist") or "Unknown Artist", "album": r.get("album") or os.path.basename(r["folder"]) or "Unknown Album",
         "year": r.get("year") or "Unknown Year", "title": r.get("title") or r["name"],
         "track": (re.match(r"^(\d{1,2}-\d{2,3})\b", r["name"]) or [None, "%02d" % r["track"] if r.get("track") else ""])[1],
         "letter": (re.sub(r"^(the|a|an)\s+", "", (name or r.get("title") or r["name"]), flags=re.I)[:1] or "#").upper(),
         "format": (r.get("ext") or "").upper(), "quality": QUAL_LABEL.get(r.get("quality"), "Other"), "date": r.get("date") or "",
         "yyyy": (r.get("date") or "")[:4], "mm": (r.get("date") or "")[5:7], "dd": (r.get("date") or "")[8:10],
         "shelf": r.get("shelf") or r.get("top"), "filename": r["name"], "folder": os.path.basename(r["folder"]),
         "albumartist": r.get("albumartist") or r.get("artist") or "Unknown Artist"}
    if not v["letter"].isalpha(): v["letter"] = "#"
    parts = []
    for seg in tpl.strip("/").split("/"):
        s = re.sub(r"\{(\w+)\}", lambda m: str(v.get(m.group(1), m.group(0))), seg)
        s = re.sub(r"^\s*[-.]\s*|\s+[-.]?\s*$", "", s.strip())
        parts.append(clean(s))
    return "/".join(p for p in parts if p) + ("." + r["ext"] if r.get("ext") else "")


# ---------------------------------------------------------------- views
def load_views():
    try:
        with open(VIEWS_JSON) as f: return json.load(f)
    except FileNotFoundError:
        return []


def save_views(vs):
    tmp = VIEWS_JSON + ".tmp"
    with open(tmp, "w") as f: json.dump(vs, f, indent=1)
    os.replace(tmp, VIEWS_JSON)


def view_root(v):
    return os.path.join(NSFW_VIEWS if v["query"].get("nsfw") else VIEWS_ROOT, clean(v["name"], 80))


def plan_view(v):
    """[(relative link path, absolute target)] for a view, with name clashes numbered."""
    rows = files_for(v["query"])
    out, used, cover_done = [], set(), set()
    album_dirs = bool(re.search(r"\{(album|folder)\}", os.path.dirname(v["layout"])))
    for r in rows:
        rel = render(v["layout"], r)
        base, ext = os.path.splitext(rel); k = 2
        while rel.lower() in used:
            rel = "%s (%d)%s" % (base, k, ext); k += 1
        used.add(rel.lower())
        out.append((rel, os.path.join(ARCHIVE, r["path"])))
        d = os.path.dirname(rel)
        if album_dirs and r["type"] == "music" and d and d not in cover_done:     # players like a cover next to the tracks
            cover_done.add(d)
            cv = covers_in(r["folder"])
            if cv and (d + "/cover.jpg").lower() not in used:
                used.add((d + "/cover.jpg").lower()); out.append((d + "/cover" + os.path.splitext(cv)[1], os.path.join(ARCHIVE, cv)))
    return out


def _remove_link_tree(path):
    """Delete a tree that should hold only symlinks and folders. Real files are never deleted: returns how many were kept."""
    kept = 0
    for dp, dns, fns in os.walk(path, topdown=False):
        for fn in fns:
            full = os.path.join(dp, fn)
            if os.path.islink(full): os.unlink(full)
            else: kept += 1
        for dn in dns:
            full = os.path.join(dp, dn)
            if os.path.islink(full): os.unlink(full)
            else:
                try: os.rmdir(full)
                except OSError: kept += 1
    if not kept:
        os.rmdir(path)
    return kept


def build_view(vid, log=print):
    vs = load_views()
    v = next(x for x in vs if x["id"] == vid)
    root = view_root(v)
    parent = os.path.dirname(root)
    os.makedirs(parent, exist_ok=True)
    links = plan_view(v)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stage = os.path.join(parent, ".%s.building-%s" % (os.path.basename(root), stamp))
    os.makedirs(stage)
    for rel, target in links:
        dst = os.path.join(stage, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(target, dst)
    old = None
    if os.path.lexists(root):
        if os.path.islink(root) or not os.path.isdir(root):
            raise ValueError("%s exists and is not a view folder — leaving it alone" % root)
        old = os.path.join(parent, ".%s.old-%s" % (os.path.basename(root), stamp))
        os.rename(root, old)
    os.rename(stage, root)
    kept = _remove_link_tree(old) if old else 0
    size = 0
    v.update(built=dt.datetime.now().isoformat(timespec="seconds"), count=len(links), root=root, kept_old=old if kept else None)
    save_views(vs)
    audit("view-built", source="views", dest_abs=root, reason="%s · %d links" % (v["name"], len(links)))
    try:
        import cassettes; cassettes.refresh(vid, "its view %s changed" % v["name"])
    except Exception as e:
        log("cassettes for view %s: %s" % (v.get("name"), e))
    log("view %s: %d links in %s%s" % (v["name"], len(links), root, " (old folder kept: it had %d real files)" % kept if kept else ""))
    return v


def upsert_view(body):
    name = (body.get("name") or "").strip()
    if not name: raise ValueError("give the view a name")
    layout = (body.get("layout") or "").strip() or "{artist}/{year} - {album}/{track} {title}"
    if not re.search(r"\{(title|filename|track)\}", layout):
        raise ValueError("the layout needs {title}, {filename} or {track} so files don't collide")
    query = {k: v for k, v in (body.get("query") or {}).items() if v not in (None, "", [])}
    vs = load_views()
    vid = body.get("id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "view"
    old = next((x for x in vs if x["id"] == vid), None)
    if any(x["name"].lower() == name.lower() and x["id"] != vid for x in vs):
        raise ValueError("there is already a view called %s" % name)
    if old and view_root(old) != view_root(dict(old, name=name, query=query)) and os.path.isdir(view_root(old)):
        _remove_link_tree(view_root(old))         # renamed or moved in/out of NSFW: old links go
    v = dict(old or {}, id=vid, name=name, layout=layout, query=query, auto=bool(body.get("auto", True)),
             kind="symlink", created=(old or {}).get("created") or dt.datetime.now().isoformat(timespec="seconds"))
    vs = [x for x in vs if x["id"] != vid] + [v]
    save_views(vs)
    return build_view(vid, log=lambda *_: None)


def delete_view(vid):
    vs = load_views()
    v = next(x for x in vs if x["id"] == vid)
    root = view_root(v)
    kept = _remove_link_tree(root) if os.path.isdir(root) else 0
    save_views([x for x in vs if x["id"] != vid])
    audit("view-deleted", source="views", dest_abs=root, reason="%s · links removed%s" % (v["name"], ", %d real files left in place" % kept if kept else ""))
    return {"deleted": vid, "kept": kept}


def preview_view(body):
    v = {"name": body.get("name") or "Preview", "layout": body.get("layout") or "{artist}/{year} - {album}/{track} {title}",
         "query": body.get("query") or {}}
    links = plan_view(v)
    return {"root": view_root(v), "count": len(links), "sample": [l[0] for l in links[:40]],
            "folders": len({os.path.dirname(l[0]) for l in links})}


def export_view_structure(body):
    """Describe a view as JSON / CSV / Markdown tree.  Copies no media; reads only the index."""
    v = next((x for x in load_views() if x["id"] == body.get("id")), None) if body.get("id") else None
    if v is None:
        v = {"name": body.get("name") or "Preview", "layout": body.get("layout") or "{artist}/{year} - {album}/{track} {title}", "query": body.get("query") or {}}
    links = plan_view(v)
    fmt = (body.get("format") or "json").lower()
    base = clean(v["name"], 60)
    rel = lambda t: os.path.relpath(t, ARCHIVE)
    if fmt == "csv":
        import csv, io
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(["view_path", "archive_path", "bytes"])
        for p, t in links:
            try: n = os.path.getsize(t)
            except OSError: n = ""
            w.writerow([p, rel(t), n])
        return {"filename": base + ".csv", "mime": "text/csv", "count": len(links), "text": buf.getvalue()}
    if fmt in ("md", "markdown"):
        tree = {}
        for p, _ in links:
            node = tree
            for part in p.split("/"): node = node.setdefault(part, {})
        lines = ["# %s" % v["name"], "", "Layout: `%s` · %d items · generated %s" % (v["layout"], len(links), dt.datetime.now().strftime("%Y-%m-%d %H:%M")), "", "```"]
        def walk(node, pre):
            ks = sorted(node, key=lambda k: (not node[k], k.lower()))
            for i, k in enumerate(ks):
                last = i == len(ks) - 1
                lines.append(pre + ("└── " if last else "├── ") + k + ("/" if node[k] else ""))
                if node[k]: walk(node[k], pre + ("    " if last else "│   "))
        walk(tree, "")
        lines.append("```")
        return {"filename": base + ".md", "mime": "text/markdown", "count": len(links), "text": "\n".join(lines) + "\n"}
    doc = {"view": v["name"], "id": v.get("id"), "layout": v["layout"], "query": v["query"], "root": view_root(v), "count": len(links),
           "generated": dt.datetime.now().isoformat(timespec="seconds"), "items": [{"path": p, "archive_path": rel(t)} for p, t in links]}
    return {"filename": base + ".json", "mime": "application/json", "count": len(links), "text": json.dumps(doc, indent=2, ensure_ascii=False)}


# ---------------------------------------------------------------- export (copy out, verified)
exports = {}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def start_export(body):
    dest = os.path.abspath(os.path.expanduser((body.get("dest") or "").strip()))
    if not os.path.isdir(dest): raise ValueError("destination folder doesn't exist: %s" % dest)
    real = os.path.realpath(dest)
    if real.startswith(os.path.realpath(ARCHIVE) + os.sep) or real == os.path.realpath(ARCHIVE):
        raise ValueError("pick a destination outside the archive")
    layout = body.get("layout") or "keep"
    tpl = {"keep": None, "artist": "{artist}/{album}/{track} {title}", "flat": "{artist} - {title}"}.get(layout, layout)
    rows = files_for(body.get("query") or {}, body.get("keys"))
    if body.get("with_covers", True) and layout != "flat" and (body.get("query") or {}).get("group", "album") == "album":
        extra, seen = [], set()
        for r in rows:
            if r["folder"] not in seen:
                seen.add(r["folder"]); cv = covers_in(r["folder"])
                if cv: extra.append(dict(r, path=cv, ext=os.path.splitext(cv)[1][1:], name="cover", type="artwork", _cover=True))
        rows += extra
    if not rows: raise ValueError("nothing selected")
    jid = time.strftime("%Y%m%d-%H%M%S")
    job = {"id": jid, "dest": dest, "total": len(rows), "done": 0, "bytes": sum(r["size"] or 0 for r in rows), "copied": 0,
           "skipped": 0, "failed": [], "running": True, "started": dt.datetime.now().isoformat(timespec="seconds"), "playlist": None}
    exports[jid] = job

    def run():
        written, dirmap = [], {}
        for r in rows:
            src = os.path.join(ARCHIVE, r["path"])
            if tpl is None: rel = r["path"]
            elif r.get("_cover"): rel = os.path.join(dirmap.get(r["folder"], ""), "cover." + r["ext"])
            else: rel = render(tpl, r); dirmap.setdefault(r["folder"], os.path.dirname(rel))
            dst = os.path.join(dest, rel)
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                h = _sha(src)
                if os.path.exists(dst):
                    if os.path.getsize(dst) == os.path.getsize(src) and _sha(dst) == h:
                        job["skipped"] += 1; job["done"] += 1; written.append(rel); continue
                    b, e = os.path.splitext(dst); k = 2
                    while os.path.exists("%s (%d)%s" % (b, k, e)): k += 1
                    dst = "%s (%d)%s" % (b, k, e)
                tmp = dst + ".part"
                shutil.copyfile(src, tmp)
                if _sha(tmp) != h:
                    os.unlink(tmp); raise IOError("checksum mismatch after copy")
                os.replace(tmp, dst)
                shutil.copystat(src, dst)
                job["copied"] += 1; written.append(os.path.relpath(dst, dest))
                audit("exported", source="export", src_abs=src, dest_abs=dst, sha256=h, size=r["size"])
            except Exception as e:
                job["failed"].append({"path": r["path"], "error": str(e)})
                audit("export-failed", source="export", src_abs=src, dest_abs=dst, error=str(e))
            job["done"] += 1
        if body.get("playlist"):
            pl = os.path.join(dest, "%s.m3u8" % clean(body.get("playlist_name") or "Exported %s" % jid))
            with open(pl, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n" + "\n".join(w for w in written if os.path.splitext(w)[1][1:].lower() in AUDIO) + "\n")
            job["playlist"] = pl
        job["running"] = False
        job["finished"] = dt.datetime.now().isoformat(timespec="seconds")
    threading.Thread(target=run, daemon=True).start()
    return job


# ---------------------------------------------------------------- background refresh
def watcher(every=300):
    def loop():
        time.sleep(5)
        while True:
            try: build(log=lambda *_: None)
            except Exception as e: state["error"] = str(e)
            time.sleep(every)
    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build": print("changed:", build())
    elif cmd == "views":
        for v in load_views(): build_view(v["id"])
    else: sys.exit(__doc__)

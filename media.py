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
import tools  # noqa: E402  (where every outside program is found)
from paths import SYSTEM, ARCHIVE  # noqa: E402
IDX = os.path.join(SYSTEM, "index.db")
VIEWS_JSON = os.path.join(SYSTEM, "views.json")
VIEWS_ROOT = os.path.join(os.path.dirname(ARCHIVE), "Views")          # e.g. <drive>/Views, beside the archive folder
NSFW_VIEWS = os.path.join(ARCHIVE, __import__("ruleset").folder("nsfw"), "_Views")
FFPROBE = tools.path("ffprobe")
import ruleset as _rs
TOPS = tuple(_rs.folder(k) for k in ("music", "photos", "videos", "movies", "nsfw"))   # Movies/: video DVDs from the disc station
_MUSIC, _PHOTOS, _NSFW = _rs.folder("music"), _rs.folder("photos"), _rs.folder("nsfw")
AUDIO = {"mp3", "flac", "aiff", "aif", "wav", "m4a", "m4b", "aac", "alac", "ogg", "oga", "opus", "wma", "ape", "wv", "dsf", "dff", "mka", "mpc", "ac3", "dts", "caf", "amr", "mp2", "mp1", "mpa", "au", "ra"}
LOSSLESS = {"flac", "alac", "ape", "wavpack", "tta", "mlp", "truehd", "wmalossless"}
IMAGE = {"jpg", "jpeg", "png", "heic", "heif", "hif", "avif", "webp", "jxl", "bmp", "tif", "tiff", "gif", "psd", "orf", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "dng", "raf", "rw2", "pef", "srw", "x3f", "3fr", "iiq", "erf", "kdc", "mos", "mrw"}
VIDEO = {"mov", "mp4", "m4v", "mkv", "avi", "webm", "mts", "m2ts", "3gp", "3g2", "wmv", "asf", "mpg", "mpeg", "m2v", "m1v", "mpe", "qt", "rm", "rmvb", "vob", "flv", "f4v", "ogv", "divx", "xvid", "mxf", "dv", "hevc", "insv", "lrv"}
SKIP_DIRS = {"_Views", ".Trashes", ".Spotlight-V100", ".fseventsd", "VIDEO_TS", "AUDIO_TS", "BDMV"}   # whole-disc copies: their VOBs aren't separate videos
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
    CREATE TABLE IF NOT EXISTS song_marks(path TEXT PRIMARY KEY, mark TEXT, until TEXT, ts TEXT);
    """)
    # "added": when the file arrived in the archive. Copies keep the source's own dates (a 2000 MP3 copied today
    # still says 2000), so the inode change time at first sight is used and then kept when tags are rewritten.
    if "added" not in [r[1] for r in c.execute("PRAGMA table_info(items)")]:
        c.execute("ALTER TABLE items ADD COLUMN added REAL")
    miss = [r[0] for r in c.execute("SELECT path FROM items WHERE added IS NULL")]
    for i in range(0, len(miss), 500):
        rows = []
        for rel in miss[i:i + 500]:
            try: rows.append((_arrived(os.stat(os.path.join(ARCHIVE, rel))), rel))
            except OSError: pass
        c.executemany("UPDATE items SET added=? WHERE path=?", rows)
    c.execute("CREATE INDEX IF NOT EXISTS items_added ON items(added)")
    c.commit(); c.close()


def _arrived(st):
    """Best guess at when a file came into the archive: its inode change time (set by the copy), never in the future."""
    return min(max(st.st_ctime, st.st_mtime), time.time())


def kind_of(top, ext):
    if ext in AUDIO: return "music"
    if ext in VIDEO: return "video" if top != _MUSIC else "other"
    if ext in IMAGE: return "photo" if top in (_PHOTOS, _NSFW) else "artwork"
    return "other"


def tier(codec, bits, rate, kbps, ext):
    lossless = (codec or "") in LOSSLESS or (codec or "").startswith(("pcm_", "dsd_")) or ext in ("flac", "aiff", "aif", "wav", "alac", "ape", "wv", "dsf", "dff")
    if lossless:
        return "hires" if (bits or 16) >= 24 or (rate or 44100) > 48000 else "lossless"
    k = kbps or 0
    try:
        import ruleset; low = ruleset.active()["low_kbps"]
    except Exception: low = 192
    return "good" if k >= 256 else "ok" if k >= low else "low" if k else None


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
             track=None, year=None, date=date_from(rel, st.st_mtime), nsfw=1 if top == _NSFW else 0, added=_arrived(st))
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
            if len(fp) >= 4 and not fp[2].startswith("_") and fp[3] not in ("Unknown album", "Floating songs") and not DISC_ID.match(fp[3]):
                r["artist"] = r["artist"] or fp[2]
                import ruleset
                y, al, _t = ruleset.parse_album_folder(fp[3])
                r["album"] = r["album"] or al
                r["year"] = r["year"] or y or None
    return r


COLS = ["path", "top", "type", "shelf", "folder", "name", "ext", "size", "mtime", "duration", "codec", "bits", "rate", "kbps",
        "width", "height", "quality", "artist", "album", "title", "track", "year", "date", "nsfw", "added"]


def _plugin_link(full):
    """A published recording or mix: a link Arkstead made from Music/Recordings or Music/Mixes to a file in _Plugin Files."""
    import ruleset
    rel = os.path.relpath(full, ARCHIVE).split(os.sep)
    if "/".join(rel[:2]) not in (ruleset.folder("recordings"), ruleset.folder("mixes")): return False
    real = os.path.realpath(full)
    return real.startswith(os.path.join(os.path.realpath(ARCHIVE), "_Plugin Files") + os.sep) and os.path.isfile(real)


def build(log=print):
    """Incremental: only new or changed files are probed. Returns the number of rows added, changed or removed."""
    if not _lock.acquire(blocking=False):
        return 0
    state.update(building=True, error=None)
    try:
        init()
        c = db()
        have, came = {}, {}
        for r in c.execute("SELECT path,size,mtime,added FROM items"):
            have[r["path"]] = (r["size"], r["mtime"]); came[r["path"]] = r["added"]
        seen, todo = set(), []
        for top in TOPS:
            base = os.path.join(ARCHIVE, top)
            for dp, dns, fns in os.walk(base):
                dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".") and not os.path.islink(os.path.join(dp, d))]
                for fn in fns:
                    if fn.startswith(".") or fn.endswith((".part", ".tmp")): continue
                    full = os.path.join(dp, fn)
                    if os.path.islink(full) and not _plugin_link(full): continue      # only Arkstead's own links to plugin files
                    rel = os.path.relpath(full, ARCHIVE)
                    st = os.stat(full)
                    seen.add(rel)
                    if have.get(rel) != (st.st_size, st.st_mtime):
                        todo.append((rel, st))
        gone = set(have) - seen
        log("index: %d files, %d new or changed, %d gone" % (len(seen), len(todo), len(gone)))
        done = 0
        with cf.ThreadPoolExecutor(8) as ex:
            for (rel, st), r in zip(todo, ex.map(lambda a: row_for(*a), todo)):
                r["added"] = came.get(rel) or _arrived(st)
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
            try:
                import vcd; vcd.rebuild_all(log)                                    # virtual CDs follow songs that moved
            except Exception as e: log("virtual CDs: %s" % e)
            try:
                import plugins; plugins.emit("library.updated", changed=n)
            except Exception: pass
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


def _has(v):
    """A rule value that says something: 0 counts (played 0 times), empty text/lists and False don't."""
    return (isinstance(v, (int, float)) and not isinstance(v, bool)) or v not in (None, "", [], False)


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
    mw = mark_sql(p.get("mark"))
    if mw and skip != "mark": w.append("i.path IN (SELECT path FROM song_marks WHERE %s)" % mw)
    lo, hi, days = _num(p.get("plays_min")), _num(p.get("plays_max")), _num(p.get("played_days"))
    if lo is not None or hi is not None or days:                 # listening history ("Played … times", "in the last N days")
        import plays
        n = plays.counts(days)
        lo = lo or 0
        if lo <= 0 and not days:                                 # the range takes in songs never played
            out = [k for k, v in n.items() if hi is not None and v > hi][:30000]
            if out: w.append("i.path NOT IN (%s)" % ",".join("?" * len(out))); a += out
        else:
            keep = [k for k, v in n.items() if v >= max(lo, 1) and (hi is None or v <= hi)][:30000]
            w.append("i.path IN (%s)" % ",".join("?" * len(keep)) if keep else "0"); a += keep
    tg = [str(x).strip().lower() for x in _list(p.get("tags")) if str(x).strip()]
    words, not_tg = [], []
    for t in str(p.get("q") or "").split():       # "#instrumental" / "tag:instrumental" / "-#live" in the search box
        m = re.match(r"^(-?)(?:#|tag:)(.+)$", t, re.I)
        if m: (not_tg if m.group(1) else tg).append(m.group(2).lower().replace("_", " "))
        else: words.append(t)
    if tg and skip != "tags":
        for t in tg:                                              # every picked tag must be on the song
            w.append("i.path IN (SELECT path FROM song_tags WHERE tag=? AND state='on')"); a.append(t)
    anyt = [str(x).strip().lower() for x in _list(p.get("tags_any")) if str(x).strip()][:50]
    if anyt and skip != "tags":                                  # at least one of these tags (a quick cassette of several genres)
        w.append("i.path IN (SELECT path FROM song_tags WHERE tag IN (%s) AND state='on')" % ",".join("?" * len(anyt))); a += anyt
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
                w.append("COALESCE(i.added, i.mtime) %s ?" % op); a.append(t.timestamp())
            except ValueError: pass
    for t in words:     # a plain word also finds songs carrying a tag of that name
        w.append("(i.path LIKE ? OR i.artist LIKE ? OR i.album LIKE ? OR i.title LIKE ? OR "
                 "i.path IN (SELECT path FROM song_tags WHERE tag=? AND state='on'))"); a += ["%" + t + "%"] * 4 + [t.lower()]
    if p.get("group", "album") == "track":
        if _num(p.get("len_min")) is not None: w.append("i.duration >= ?"); a.append(_num(p["len_min"]) * 60)
        if _num(p.get("len_max")) is not None: w.append("i.duration <= ?"); a.append(_num(p["len_max"]) * 60)
        if _num(p.get("size_min")) is not None: w.append("i.size >= ?"); a.append(_num(p["size_min"]) * 1e6)
        if _num(p.get("size_max")) is not None: w.append("i.size <= ?"); a.append(_num(p["size_max"]) * 1e6)
    for block in p.get("any") or []:          # "any of these": one of the alternatives has to match
        ors = []
        for alt in (block if isinstance(block, list) else []):
            if not isinstance(alt, dict): continue
            alt = {k: v for k, v in alt.items() if k not in ("any", "nsfw", "nsfw_only", "type") or (k == "type" and v)}
            if not [k for k in alt if k not in ("group", "sort") and _has(alt[k])]: continue
            sw, sa = where(dict(alt, nsfw=True, group=p.get("group", "album")))
            if sw: ors.append("(%s)" % sw[len(" WHERE "):]); a += sa
        if ors: w.append("(%s)" % " OR ".join(ors))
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


SORTS = {"quality": "qrank, year DESC", "year": "year DESC", "added": "added DESC", "size": "size DESC",
         "length": "duration DESC", "name": "label COLLATE NOCASE"}
QRANK = "CASE i.quality WHEN 'hires' THEN 0 WHEN 'lossless' THEN 1 WHEN 'good' THEN 2 WHEN 'ok' THEN 3 WHEN 'low' THEN 4 ELSE 5 END"


def search(p, offset=0, limit=100):
    c = db(ro=True)
    try:
        mixed = any(p.get(k) for k in MIX_KEYS)
        if mixed:   # rule groups (also / leave out / best copy): resolve the files first, then list and count those
            paths = [r["path"] for r in files_for(p)]
            c.execute("CREATE TEMP TABLE IF NOT EXISTS mix(path TEXT PRIMARY KEY)"); c.execute("DELETE FROM mix")
            c.executemany("INSERT OR IGNORE INTO mix VALUES (?)", [(x,) for x in paths])
            w, a = "WHERE i.path IN (SELECT path FROM mix)", []
        else:
            w, a = where(p)
        sort = SORTS.get(p.get("sort") or "quality", SORTS["quality"])
        if p.get("group", "album") == "album":
            h, ha = ("", []) if mixed else having(p)
            sql = ("SELECT i.folder AS key, i.folder AS folder, MAX(i.artist) AS artist, MAX(i.album) AS album, MAX(i.year) AS year, "
                   "MIN(i.type) AS type, MAX(i.top) AS top, MAX(i.shelf) AS shelf, COUNT(*) AS files, SUM(i.duration) AS duration, "
                   "SUM(i.size) AS size, MAX(%s) AS qrank, GROUP_CONCAT(DISTINCT i.ext) AS formats, MAX(i.mtime) AS mtime, MAX(COALESCE(i.added, i.mtime)) AS added, "
                   "MAX(i.bits) AS bits, MAX(i.rate) AS rate, MIN(i.kbps) AS kbps_min, "
                   "COALESCE(MAX(i.album), i.folder) AS label, "
                   "SUM(CASE WHEN f.path IS NULL THEN 0 ELSE 1 END) AS favs, "
                   "SUM(CASE WHEN m.mark='dislike' THEN 1 ELSE 0 END) AS dis, "
                   "SUM(CASE WHEN m.mark='tired' AND m.until>%s THEN 1 ELSE 0 END) AS tired "
                   "FROM items i LEFT JOIN favorites f ON f.path=i.path LEFT JOIN song_marks m ON m.path=i.path %s GROUP BY i.folder %s") % (QRANK, NOW_SQL, w, h)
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
            fw, fa = (w, a) if mixed else where(p, skip=key)
            facets[key] = {r[0]: r[1] for r in c.execute("SELECT %s, COUNT(*) FROM items i %s GROUP BY 1 ORDER BY 2 DESC" % (col, fw), fa) if r[0]}
        try:
            fw, fa = (w, a) if mixed else where(p, skip="tags")
            facets["tags"] = {r[0]: r[1] for r in c.execute("SELECT t.tag, COUNT(*) FROM items i JOIN song_tags t ON t.path=i.path AND t.state='on' %s GROUP BY 1 ORDER BY 2 DESC LIMIT 40" % fw, fa)}
        except sqlite3.OperationalError:
            facets["tags"] = {}
        fw, fa = where(dict(p, nsfw=True), skip="type")
        nsfw_n = c.execute("SELECT COUNT(*) FROM items i %s AND i.nsfw=1" % (fw or " WHERE 1"), fa).fetchone()[0]
        return {"rows": rows, "matched": total[0] or 0, "files": total[1] or 0, "size": total[2] or 0, "duration": total[3] or 0,
                "facets": facets, "nsfw_hidden": 0 if p.get("nsfw") else nsfw_n, "index": dict(state, items=c.execute("SELECT COUNT(*) FROM items").fetchone()[0])}
    finally:
        c.close()


MIX_KEYS = ("also", "except", "best_only", "no_burned", "parts")


def _parts(p):
    """A cassette made in the builder: several whole queries (rules, songs picked by hand) put together in order.
    Each part keeps its own also / leave-out groups; a song in two parts is listed once; picked songs keep their order."""
    rows, seen = [], set()
    for part in p.get("parts") or []:
        if not isinstance(part, dict) or part.get("parts"): continue
        sub = dict(part)
        for k in ("nsfw", "nsfw_only"):
            if p.get(k): sub.setdefault(k, p[k])
        got = files_for(sub)
        if isinstance(sub.get("paths"), list) and sub["paths"]:
            order = {x: i for i, x in enumerate(sub["paths"])}
            got.sort(key=lambda r: order.get(r["path"], 1 << 30))
        for r in got:
            if r["path"] not in seen: seen.add(r["path"]); rows.append(r)
    return rows


def files_for(p, keys=None):
    """All files a query stands for. A view can mix several searches: "also" (more parts, added), "except" (parts left
    out), "best_only" (a song you have more than once is its best copy, once) and "no_burned" (skip CDs burned from MP3s)."""
    if isinstance(p.get("parts"), list):
        rows = _parts(p)
        if keys is not None: ks = set(keys); rows = [r for r in rows if r["path"] in ks or r["folder"] in ks]
        return rows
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


_RULE_SKIP = ("group", "sort", "nsfw", "nsfw_only")


def rule_check(q, conds=None):
    """Live numbers for the rule editor: files each group matches, each condition on its own, the final result by type,
    and a few examples of why something is in (which groups let it in) or left out. Reads the index only."""
    inherit = {k: q[k] for k in ("nsfw", "nsfw_only") if q.get(k)}
    base = {k: v for k, v in q.items() if k not in MIX_KEYS}
    sub = lambda g: dict(inherit, **{k: v for k, v in g.items() if k not in MIX_KEYS})
    def paths(g):
        g = sub(g)
        if not [k for k in g if k not in _RULE_SKIP and _has(g[k])]: return set()   # an empty group adds nothing
        return {r["path"] for r in _files_one(g)}
    include = [("base", 0, base)] + [("also", i, g) for i, g in enumerate(q.get("also") or []) if isinstance(g, dict)]
    leave = [("except", i, g) for i, g in enumerate(q.get("except") or []) if isinstance(g, dict)]
    sets = {(k, i): paths(g) for k, i, g in include + leave}
    rows = files_for(q)
    final = {r["path"] for r in rows}
    counts, size, dur = {}, 0, 0
    for r in rows:
        kind, split = view_kind(r)
        if kind: counts.setdefault(kind, {}); counts[kind][split] = counts[kind].get(split, 0) + 1
        size += r.get("size") or 0; dur += r.get("duration") or 0
    names = {r["path"]: r for r in rows}
    why = []
    for r in rows[:400]:
        g = [("base" if k == "base" else "also%d" % i) for k, i, _ in include if r["path"] in sets[(k, i)]]
        why.append({"path": r["path"], "title": r.get("title") or r.get("name"), "artist": r.get("artist") or "", "album": r.get("album") or "", "groups": g or ["then"]})
    pick, seen_g = [], set()
    for w in why:                                   # examples that show each group at least once
        key = tuple(w["groups"])
        if key not in seen_g or len(pick) < 4: pick.append(w); seen_g.add(key)
        if len(pick) >= 10: break
    gone = []
    if leave:
        c = db(ro=True); c.row_factory = sqlite3.Row
        for k, i, _ in leave:
            for pth in list(sets[(k, i)] & (set().union(*[sets[(kk, ii)] for kk, ii, _ in include])))[:3]:
                r = c.execute("SELECT title, name, artist, album FROM items WHERE path=?", (pth,)).fetchone()
                if r: gone.append({"path": pth, "title": r["title"] or r["name"], "artist": r["artist"] or "", "album": r["album"] or "", "by": "except%d" % i})
        c.close()
    out_conds = []
    for gi, part in conds or []:
        try:
            gq = q if gi == "base" else (q.get("also") or [])[int(gi[4:])] if gi.startswith("also") else (q.get("except") or [])[int(gi[6:])]
            p2 = dict(inherit); p2["group"] = gq.get("group", q.get("group", "album"))
            p2.update({k: v for k, v in (part or {}).items() if k not in MIX_KEYS})
            if "type" not in part and gq.get("type"): p2["type"] = gq["type"]
            out_conds.append(len(_files_one(p2)))
        except Exception:
            out_conds.append(None)
    try: facets = search({"group": "track", "nsfw": bool(q.get("nsfw"))}, 0, 0)["facets"]
    except Exception: facets = {}
    return {"total": len(final), "size": size, "duration": dur, "types": counts,
            "groups": {("base" if k == "base" else k + str(i)): len(sets[(k, i)]) for k, i, _ in include + leave},
            "conds": out_conds, "why": pick, "gone": gone,
            "options": {k: list(facets.get(k, {}).keys())[:80] for k in ("format", "shelf", "tags", "quality", "type")}}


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
        for t in ("favorites", "song_tags", "song_marks"):
            try: c.execute("UPDATE OR IGNORE %s SET path=? WHERE path=?" % t, (n, o))
            except sqlite3.OperationalError: pass
    c.commit(); c.close()



def forget(paths):
    """Drop index rows (and favorites) for files or folders that are no longer there."""
    c = db()
    for p in paths:
        p = p.strip("/")
        for t in ("items", "favorites", "song_tags", "song_marks"):
            c.execute("DELETE FROM %s WHERE path=? OR path LIKE ? ESCAPE '\\'" % t, (p, p.replace("%", "\\%").replace("_", "\\_") + "/%"))
    c.commit(); c.close()


TIRED_DAYS = 30


def set_mark(paths, mark):
    """Dislike (for good) or Tired (a 30-day break). Player and cassette syncs leave these songs off; full copies and
    views keep them unless you choose to leave disliked songs out. The files themselves are never changed."""
    if mark not in ("dislike", "tired", "clear"): raise ValueError("dislike, tired or clear")
    paths = [str(p).strip("/") for p in paths if str(p).strip("/")][:20000]
    if not paths: raise ValueError("nothing picked")
    init(); c = db(); now = dt.datetime.now()
    until = (now + dt.timedelta(days=TIRED_DAYS)).isoformat(timespec="seconds") if mark == "tired" else None
    for p in paths:
        if mark == "clear": c.execute("DELETE FROM song_marks WHERE path=?", (p,))
        else: c.execute("INSERT OR REPLACE INTO song_marks VALUES(?,?,?,?)", (p, mark, until, now.isoformat(timespec="seconds")))
    c.commit(); c.close()
    audit("song-" + ("unmarked" if mark == "clear" else mark + "d" if mark == "dislike" else "tired"), paths=paths[:500], n=len(paths),
          reason=("on a break until %s" % until[:10]) if until else "", by="owner (web UI)")
    return {"n": len(paths), "until": until}


NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%S','now','localtime')"


def mark_sql(v):
    """SQL test on song_marks for a "mark" filter ("dislike", "tired" or both); a tired mark that ran out doesn't count."""
    mk = [x for x in _list(v) if x in ("dislike", "tired")]
    return " OR ".join(("mark='dislike'" if x == "dislike" else "(mark='tired' AND until>%s)" % NOW_SQL) for x in mk)


def marks():
    """{"dislike": {path}, "tired": {path: until}} — a tired mark that ran out counts as nothing."""
    out = {"dislike": set(), "tired": {}}
    now = dt.datetime.now().isoformat(timespec="seconds")
    try:
        c = db(ro=True)
        for p, m, u in c.execute("SELECT path, mark, until FROM song_marks"):
            if m == "dislike": out["dislike"].add(p)
            elif m == "tired" and (u or "") > now: out["tired"][p] = u
        c.close()
    except sqlite3.OperationalError: pass
    return out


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


MANIFEST = ".arkstead-view.json"
VIEW_TYPES = ("movies", "tv", "songs", "audiobooks", "photos", "home")
_EXFAT_BAD = re.compile(r'[?*"<>|]')
view_jobs = {}          # view id -> the managed copy running (or last run) for it


def view_kind(r):
    """(media type, split label) for one indexed file: the type columns and the per-type folder layouts use it."""
    t, sh, ext = r.get("type"), ("%s %s" % (r.get("shelf") or "", r.get("top") or "")).lower(), (r.get("ext") or "").lower()
    if t == "music":
        if ext in ("m4b", "aax") or "audiobook" in sh: return "audiobooks", ext.upper() or "Audio"
        return "songs", QUAL_LABEL.get(r.get("quality"), "Other")
    if t == "video":
        h = r.get("height") or 0
        split = "4K" if h >= 2000 else "HD" if h >= 700 else "SD" if h else (ext.upper() or "Video")
        if "movie" in sh: return "movies", split
        if "tv" in sh or "show" in sh or "series" in sh: return "tv", split
        return "home", split
    if t == "photo": return "photos", ext.upper() or "Photo"
    return None, None


def _nsfw_view(v): return bool((v.get("query") or {}).get("nsfw"))


def view_root(v):
    """The view's own folder: the folder you chose, or <drive>/Views/<name>. NSFW views always stay inside NSFW/_Views."""
    if _nsfw_view(v): return os.path.join(NSFW_VIEWS, clean(v["name"], 80))
    if v.get("dest"): return v["dest"]
    return os.path.join(VIEWS_ROOT, clean(v["name"], 80))


def _existing(p):
    while p and not os.path.exists(p): p = os.path.dirname(p)
    return p or "/"


def same_drive(path):
    """True when `path` (or the nearest folder above it that exists) is on the archive's own drive, so links work."""
    try: return os.stat(_existing(path)).st_dev == os.stat(ARCHIVE).st_dev
    except OSError: return False


def view_mode(v):
    """'links' (a folder of links, uses no space) or 'copy' (a managed copy, for another drive or a server that can't follow links)."""
    if _nsfw_view(v): return "links"
    return "copy" if v.get("force_copy") or not same_drive(view_root(v)) else "links"


def _volume_of(path):
    m = re.match(r"^(/Volumes/[^/]+)", path or "")
    return m.group(1) if m else "/"


def _volume_name(path):
    v = _volume_of(path)
    return os.path.basename(v) if v != "/" else "this Mac's own disk"


def _read_manifest(root):
    try:
        with open(os.path.join(root, MANIFEST)) as f: return json.load(f)
    except (OSError, ValueError):
        return None


def _write_manifest(root, doc):
    tmp = os.path.join(root, MANIFEST + ".tmp")
    with open(tmp, "w") as f: json.dump(doc, f, indent=1, ensure_ascii=False)
    os.replace(tmp, os.path.join(root, MANIFEST))


def check_dest(v, vid=None):
    """Refuse destinations that would mix a view with your own files or with the archive. Returns the cleaned path."""
    d = (v.get("dest") or "").strip()
    if not d: return ""
    if _nsfw_view(v): raise ValueError("views that include NSFW stay inside NSFW/_Views and can't be sent to another folder")
    d = os.path.abspath(os.path.expanduser(d)).rstrip("/")
    if d in ("", "/") or re.match(r"^/Volumes/[^/]+$", d): raise ValueError("pick a folder, not a whole drive: Arkstead will make the view inside it")
    real, arch = os.path.realpath(d), os.path.realpath(ARCHIVE)
    if real == arch or real.startswith(arch + os.sep) or arch.startswith(real + os.sep):
        raise ValueError("pick a folder outside the archive")
    if not os.path.isdir(os.path.dirname(d)): raise ValueError("the folder above it doesn't exist: %s" % os.path.dirname(d))
    for x in load_views():
        if x.get("id") != vid and os.path.realpath(view_root(x)) == real: raise ValueError("the view %s already uses that folder" % x["name"])
    if os.path.isdir(d):
        m = _read_manifest(d)
        mine = m and m.get("id") == vid
        stray = [n for n in os.listdir(d) if not n.startswith(".")]
        if stray and not mine:
            raise ValueError("%s already has things in it. Pick an empty or new folder: Arkstead only fills folders it made, "
                             "so it never mixes a view with your own files" % d)
    return d


def plan_view(v, counts=None):
    """[(relative path, absolute target)] for a view, with name clashes numbered. Each media type can have its own layout.
    `counts`, when given, is filled with {type: {split: n}}."""
    rows = files_for(v["query"])
    if v.get("skip_disliked"):                          # your choice for this view; tired songs always stay in views
        dis = marks()["dislike"]; rows = [r for r in rows if r["path"] not in dis]
    out, used, cover_done = [], set(), set()
    layouts = v.get("layouts") or {}
    copy = view_mode(v) == "copy"
    for r in rows:
        kind, split = view_kind(r)
        if counts is not None and kind:
            counts.setdefault(kind, {}); counts[kind][split] = counts[kind].get(split, 0) + 1
        tpl = layouts.get(kind) or v["layout"]
        rel = render(tpl, r)
        if copy: rel = _EXFAT_BAD.sub("-", rel)         # names exFAT and FAT drives accept
        base, ext = os.path.splitext(rel); k = 2
        while rel.lower() in used:
            rel = "%s (%d)%s" % (base, k, ext); k += 1
        used.add(rel.lower())
        out.append((rel, os.path.join(ARCHIVE, r["path"])))
        d = os.path.dirname(rel)
        if r["type"] == "music" and d and d not in cover_done and re.search(r"\{(album|folder)\}", os.path.dirname(tpl)):
            cover_done.add(d)                                                   # players like a cover next to the tracks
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
            elif fn in (MANIFEST, ".DS_Store"): os.unlink(full)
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


def _change(old, new, prev_layout=None, layout=None):
    """What a rebuild changed: songs/files that came in and went out, with a short sample of each (paths inside the view)."""
    old, new = set(old), set(new)
    add, gone = sorted(new - old), sorted(old - new)
    return {"at": dt.datetime.now().isoformat(timespec="seconds"), "added": len(add), "removed": len(gone),
            "added_sample": add[:25], "removed_sample": gone[:25], "first": not old,
            "layout_changed": bool(prev_layout and layout and prev_layout != layout)}


def _set_change(v, c):
    """Keep the last real change: a rebuild that changed nothing only updates when it was checked."""
    if c["added"] or c["removed"] or not v.get("change"): v["change"] = c
    else: v["change"]["checked"] = c["at"]


def _link_rels(root):
    out = []
    for dp, dns, fns in os.walk(root):
        for n in fns + dns:
            full = os.path.join(dp, n)
            if os.path.islink(full): out.append(os.path.relpath(full, root))
    return out


def build_view(vid, log=print, wait=False):
    vs = load_views()
    v = next(x for x in vs if x["id"] == vid)
    if view_mode(v) == "copy":
        return start_view_copy(vid, log=log, wait=wait)
    root = view_root(v)
    parent = os.path.dirname(root)
    os.makedirs(parent, exist_ok=True)
    counts = {}
    links = plan_view(v, counts)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stage = os.path.join(parent, ".%s.building-%s" % (os.path.basename(root), stamp))
    os.makedirs(stage)
    for rel, target in links:
        dst = os.path.join(stage, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(target, dst)
    _write_manifest(stage, {"id": vid, "name": v["name"], "mode": "links", "by": "Arkstead", "built": dt.datetime.now().isoformat(timespec="seconds"),
                            "note": "A folder of links into the archive, made by Arkstead. Removing it never touches the media."})
    old, prev_rels = None, []
    if os.path.lexists(root):
        if os.path.islink(root) or not os.path.isdir(root):
            raise ValueError("%s exists and is not a view folder — leaving it alone" % root)
        m = _read_manifest(root)
        if v.get("dest") and not (m and m.get("id") == vid) and any(not n.startswith(".") for n in os.listdir(root)):
            _remove_link_tree(stage)
            raise ValueError("%s has things in it that Arkstead didn't make — leaving it alone" % root)
        prev_rels = _link_rels(root)
        old = os.path.join(parent, ".%s.old-%s" % (os.path.basename(root), stamp))
        os.rename(root, old)
    os.rename(stage, root)
    kept = _remove_link_tree(old) if old else 0
    v.update(built=dt.datetime.now().isoformat(timespec="seconds"), count=len(links), root=root, kept_old=old if kept else None,
             mode="links", types=counts)
    lay = json.dumps([v.get("layout"), v.get("layouts")], sort_keys=True)
    _set_change(v, _change(prev_rels, [rel for rel, _ in links], v.get("built_layout"), lay)); v["built_layout"] = lay
    save_views(vs)
    audit("view-built", source="views", dest_abs=root, reason="%s · %d links" % (v["name"], len(links)))
    try:
        import cassettes; cassettes.refresh(vid, "its view %s changed" % v["name"])
    except Exception as e:
        log("cassettes for view %s: %s" % (v.get("name"), e))
    log("view %s: %d links in %s%s" % (v["name"], len(links), root, " (old folder kept: it had %d real files)" % kept if kept else ""))
    return v


def copy_plan(v):
    """What a managed copy would do now: new / changed / left the view, and the space it needs. Reads only."""
    root = view_root(v)
    counts = {}
    items = plan_view(v, counts)
    man = (_read_manifest(root) or {}).get("files") or {}
    new, changed, same, need = [], [], 0, 0
    for rel, src in items:
        try: st = os.stat(src)
        except OSError: continue
        m = man.get(rel)
        if m and m.get("size") == st.st_size and int(m.get("mtime") or 0) == int(st.st_mtime) and os.path.exists(os.path.join(root, rel)):
            same += 1; continue
        (changed if m else new).append(rel); need += st.st_size
    keep = {rel for rel, _ in items}
    gone = [rel for rel in man if rel not in keep]
    try: free = shutil.disk_usage(_existing(root)).free
    except OSError: free = None
    total = 0
    for _, src in items:
        try: total += os.path.getsize(src)
        except OSError: pass
    return {"root": root, "mode": "copy", "count": len(items), "new": len(new), "changed": len(changed), "same": same, "gone": len(gone),
            "need": need, "free": free, "total": total, "fits": free is None or need < free - (256 << 20),
            "mounted": os.path.isdir(_volume_of(root)), "volume": _volume_name(root), "types": counts,
            "sample": {"new": new[:12], "changed": changed[:12], "gone": gone[:12]}}


def start_view_copy(vid, log=print, wait=False):
    """Bring a managed copy up to date: copy new and changed files (checked by checksum), and move files that left the view
    into <view>/.arkstead-trash/<date>/ on that drive. Only files listed in the view's manifest are ever touched there."""
    vs = load_views()
    v = next(x for x in vs if x["id"] == vid)
    j = view_jobs.get(vid)
    if j and j.get("state") == "running": return dict(v, job=j)
    root = view_root(v)
    if not os.path.isdir(_volume_of(root)):
        v["pending"] = "waiting for %s to be plugged in" % _volume_name(root); save_views(vs)
        log("view %s: %s" % (v["name"], v["pending"])); return v
    plan = copy_plan(v)
    if not plan["fits"]:
        raise ValueError("not enough space on %s: the copy needs %s more and %s is free" % (plan["volume"], _hsize(plan["need"]), _hsize(plan["free"] or 0)))
    job = {"state": "running", "view": v["name"], "root": root, "total": plan["new"] + plan["changed"], "done": 0, "bytes": plan["need"],
           "copied_bytes": 0, "copied": 0, "trashed": 0, "skipped": [], "failed": [], "started": time.time(), "current": ""}
    view_jobs[vid] = job

    def run():
        try:
            os.makedirs(root, exist_ok=True)
            m = _read_manifest(root) or {}
            if m and m.get("id") not in (None, vid): raise ValueError("%s belongs to another view" % root)
            man = m.get("files") or {}
            before = set(man)
            doc = {"id": vid, "name": v["name"], "mode": "copy", "by": "Arkstead", "files": man,
                   "note": "A managed copy made by Arkstead. Arkstead only changes files listed here; anything else in this folder is yours and left alone."}
            items = plan_view(v, {})
            keep = {rel for rel, _ in items}
            n = 0
            for rel, src in items:
                try: st = os.stat(src)
                except OSError: continue
                me = man.get(rel); dst = os.path.join(root, rel)
                if me and me.get("size") == st.st_size and int(me.get("mtime") or 0) == int(st.st_mtime) and os.path.exists(dst): continue
                job["current"] = rel
                try:
                    if os.path.exists(dst) and not me:          # a file of yours already sits there: never overwrite it
                        job["skipped"].append(rel); job["done"] += 1; continue
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    h = _sha(src); tmp = os.path.join(os.path.dirname(dst), ".%s.arkpart" % os.path.basename(dst))
                    shutil.copyfile(src, tmp)
                    if _sha(tmp) != h: os.unlink(tmp); raise IOError("checksum didn't match after copying")
                    with open(tmp, "rb") as f: os.fsync(f.fileno())
                    os.replace(tmp, dst)
                    try: shutil.copystat(src, dst)
                    except OSError: pass
                    man[rel] = {"src": os.path.relpath(src, ARCHIVE), "size": st.st_size, "mtime": int(st.st_mtime), "sha256": h}
                    job["copied"] += 1; job["copied_bytes"] += st.st_size
                    audit("view-copied", source="views", src_abs=src, dest_abs=dst, sha256=h, size=st.st_size)
                except Exception as e:
                    job["failed"].append({"path": rel, "error": str(e)[:200]})
                    audit("view-copy-failed", source="views", src_abs=src, dest_abs=dst, error=str(e)[:300])
                job["done"] += 1; n += 1
                if n % 50 == 0: _write_manifest(root, doc)
            stamp = time.strftime("%Y-%m-%d %H%M%S")
            for rel in [r for r in man if r not in keep]:       # left the view: set aside on that drive, never deleted
                p = os.path.join(root, rel)
                if os.path.exists(p):
                    dst = os.path.join(root, ".arkstead-trash", stamp, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True); os.replace(p, dst); job["trashed"] += 1
                    audit("view-copy-set-aside", source="views", src_abs=p, dest_abs=dst, reason="left the view %s" % v["name"])
                man.pop(rel, None)
            if job["trashed"]:                                  # folders left empty by files that left the view
                for dp, dns, fns in os.walk(root, topdown=False):
                    if dp == root or "/.arkstead-trash" in dp[len(root):]: continue
                    names = [n for n in os.listdir(dp) if n != ".DS_Store"]
                    if not names:
                        try:
                            if os.path.exists(os.path.join(dp, ".DS_Store")): os.unlink(os.path.join(dp, ".DS_Store"))
                            os.rmdir(dp)
                        except OSError: pass
            doc["built"] = dt.datetime.now().isoformat(timespec="seconds")
            _write_manifest(root, doc)
            vs2 = load_views(); v2 = next((x for x in vs2 if x["id"] == vid), None)
            if v2:
                cnt = {}; plan_view(v2, cnt)
                lay = json.dumps([v2.get("layout"), v2.get("layouts")], sort_keys=True)
                _set_change(v2, _change(before, set(man), v2.get("built_layout"), lay)); v2["built_layout"] = lay
                v2.update(built=doc["built"], count=len(man), root=root, mode="copy", types=cnt, pending=None,
                          copy={"files": len(man), "bytes": sum(x.get("size") or 0 for x in man.values()), "trashed": job["trashed"]})
                save_views(vs2)
            audit("view-built", source="views", dest_abs=root, reason="%s · managed copy · %d copied, %d set aside, %d failed"
                  % (v["name"], job["copied"], job["trashed"], len(job["failed"])))
            job["state"] = "failed" if job["failed"] and not job["copied"] else "done"
        except Exception as e:
            job["state"] = "failed"; job["error"] = str(e)[:300]
            audit("view-copy-failed", source="views", dest_abs=root, error=str(e)[:300])
        job["ended"] = time.time(); job["current"] = ""

    if wait: run()
    else: threading.Thread(target=run, daemon=True).start()
    return dict(v, job=job)


def _hsize(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB": return ("%.0f %s" if u in ("B", "KB") else "%.1f %s") % (n, u)
        n /= 1024.0


def upsert_view(body):
    name = (body.get("name") or "").strip()
    if not name: raise ValueError("give the view a name")
    layout = (body.get("layout") or "").strip() or "{artist}/{year} - {album}/{track} {title}"
    layouts = {k: (t or "").strip() for k, t in (body.get("layouts") or {}).items() if k in VIEW_TYPES and (t or "").strip()}
    for t in [layout] + list(layouts.values()):
        if not re.search(r"\{(title|filename|track)\}", t):
            raise ValueError("each layout needs {title}, {filename} or {track} so files don't collide")
    query = {k: v for k, v in (body.get("query") or {}).items() if v not in (None, "", [])}
    vs = load_views()
    vid = body.get("id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "view"
    old = next((x for x in vs if x["id"] == vid), None)
    if any(x["name"].lower() == name.lower() and x["id"] != vid for x in vs):
        raise ValueError("there is already a view called %s" % name)
    v = dict(old or {}, id=vid, name=name, layout=layout, layouts=layouts, query=query, auto=bool(body.get("auto", True)),
             force_copy=bool(body.get("force_copy")), skip_disliked=bool(body.get("skip_disliked")), created=(old or {}).get("created") or dt.datetime.now().isoformat(timespec="seconds"))
    v["dest"] = check_dest(dict(v, dest=body.get("dest") or ""), vid)
    mode = view_mode(v)
    if mode == "copy" and not body.get("confirm_copy"):
        return {"needs_confirm": True, "view": v, "plan": copy_plan(v)}
    if old and view_root(old) != view_root(v) and os.path.isdir(view_root(old)) and (old.get("mode") or "links") == "links":
        _remove_link_tree(view_root(old))         # renamed, moved, or in/out of NSFW: the old links go
    v["kind"] = "symlink" if mode == "links" else "copy"
    vs = [x for x in vs if x["id"] != vid] + [v]
    save_views(vs)
    audit("view-saved", source="views", dest_abs=view_root(v), reason="%s · %s" % (name, "links" if mode == "links" else "managed copy"))
    return build_view(vid, log=lambda *_: None)


def delete_view(vid):
    vs = load_views()
    v = next(x for x in vs if x["id"] == vid)
    root = view_root(v)
    if view_mode(v) == "copy" or v.get("mode") == "copy":
        # A managed copy is a real copy on another drive: stop managing it and leave the files where they are.
        if os.path.isfile(os.path.join(root, MANIFEST)):
            os.replace(os.path.join(root, MANIFEST), os.path.join(root, MANIFEST + ".ended"))
        save_views([x for x in vs if x["id"] != vid])
        audit("view-deleted", source="views", dest_abs=root, reason="%s · managed copy left in place, no longer kept up to date" % v["name"])
        return {"deleted": vid, "kept": 0, "copy_left": root}
    kept = _remove_link_tree(root) if os.path.isdir(root) else 0
    save_views([x for x in vs if x["id"] != vid])
    audit("view-deleted", source="views", dest_abs=root, reason="%s · links removed%s" % (v["name"], ", %d real files left in place" % kept if kept else ""))
    return {"deleted": vid, "kept": kept}


def preview_view(body):
    v = {"id": body.get("id"), "name": body.get("name") or "Preview", "layout": body.get("layout") or "{artist}/{year} - {album}/{track} {title}",
         "layouts": {k: t for k, t in (body.get("layouts") or {}).items() if k in VIEW_TYPES and (t or "").strip()},
         "query": body.get("query") or {}, "force_copy": bool(body.get("force_copy"))}
    err = None
    try: v["dest"] = check_dest(dict(v, dest=body.get("dest") or ""), body.get("id"))
    except ValueError as e: err = str(e); v["dest"] = ""
    counts = {}
    links = plan_view(v, counts)
    out = {"root": view_root(v), "count": len(links), "sample": [l[0] for l in links[:40]], "dest_error": err,
           "folders": len({os.path.dirname(l[0]) for l in links}), "mode": view_mode(v), "same_drive": same_drive(view_root(v)),
           "types": counts, "nsfw": _nsfw_view(v)}
    if out["mode"] == "copy":
        p = copy_plan(v); out.update(need=p["need"], free=p["free"], fits=p["fits"], total=p["total"], volume=p["volume"])
    return out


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
def watcher(every=300, first=5):
    def loop():
        time.sleep(first)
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

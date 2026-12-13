#!/usr/bin/env python3
"""
Arkstead archive tool.  Source material is READ-ONLY: this program never writes,
moves, renames or deletes anything under a source root.  It only reads sources
and copies into the archive root, verifying every copy by SHA-256.

  archiver.py scan   <source-name> <path> [--include DIR ...] [--nsfw DIR ...]
  archiver.py plan   <source-name>          build/refresh the extraction plan
  archiver.py report <source-name>          write plans/<source>.md summary
  archiver.py approve <source-name>         mark the pending plan approved
  archiver.py apply  <source-name> [--dry-run]   copy + verify approved rows
"""
import argparse, collections, datetime as dt, hashlib, json, os, re, shutil
import sqlite3, subprocess, sys, unicodedata
from concurrent.futures import ThreadPoolExecutor

import sys as _sys; _h = os.path.dirname(os.path.abspath(__file__)); _sys.path.insert(0, _h) if _h not in _sys.path else None
import tools  # noqa: E402  (where every outside program is found)
from paths import ARCHIVE, SYSTEM  # noqa: E402  (one setting for every module)
import ruleset  # where each kind of content goes (folders, names)
DB_PATH = os.path.join(SYSTEM, "catalog.db")
EXIFTOOL = tools.path("exiftool")

AUDIO = {"flac", "mp3", "m4a", "m4b", "aac", "ogg", "oga", "opus", "wav", "aiff", "aif", "wma", "ape", "alac", "dsf", "dff", "wv", "mka", "mpc", "caf",
         "mp2", "mp1", "mpa", "ac3", "dts", "amr", "au", "ra"}
# Music written as notes, not sound (MIDI, karaoke MIDI, tracker modules): kept, never converted
SYNTH = {"mid", "midi", "kar", "rmi", "mod", "xm", "s3m", "it"}
LOSSLESS = {"flac", "wav", "aiff", "aif", "ape", "alac", "dsf", "dff", "wv"}
RAW = {"orf", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "dng", "raf", "rw2", "pef", "srw", "x3f", "3fr", "iiq", "erf", "kdc", "mos", "mrw"}
IMAGE = {"jpg", "jpeg", "png", "gif", "heic", "heif", "hif", "avif", "jxl", "tif", "tiff", "webp", "bmp", "psd"} | RAW
VIDEO = {"mp4", "m4v", "mov", "avi", "mkv", "webm", "wmv", "asf", "mpg", "mpeg", "m2v", "m1v", "mpe", "qt", "rm", "rmvb", "3gp", "3g2", "mts", "m2ts",
         "vob", "flv", "f4v", "ogv", "divx", "xvid", "hevc", "mxf", "dv", "insv", "lrv"}
DOCS = {"pdf", "txt", "epub", "cbz", "cbr", "doc", "docx"}
SIDECAR = {"cue", "log", "nfo", "m3u", "m3u8", "accurip", "sfv", "md5", "ffp"} | {"jpg", "jpeg", "png", "gif", "pdf", "txt"}
# A picture is an album's artwork only beside the songs or in a scans/artwork folder of the album. A whole
# "My Pictures" folder under a folder that happens to hold a few MP3s is photos, not cover art.
ART_DIR = re.compile(r"^(scans?|artwork|art|covers?|booklet|inlay|cd ?art|images?|pics?)$", re.I)
JUNK = {".ds_store", "thumbs.db", "desktop.ini", ".localized"}


# ---------------------------------------------------------------- database
def db():
    os.makedirs(SYSTEM, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=600)  # scans hold the write lock between batch commits
    c.row_factory = sqlite3.Row
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, name TEXT UNIQUE, root TEXT,
        config TEXT, created TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, source_id INT, relpath TEXT,
        size INT, mtime REAL, ext TEXT, kind TEXT, sha256 TEXT, meta TEXT,
        UNIQUE(source_id, relpath));
    CREATE TABLE IF NOT EXISTS plan(id INTEGER PRIMARY KEY, source_id INT, file_id INT UNIQUE,
        action TEXT, category TEXT, dest TEXT, reason TEXT, confidence TEXT,
        status TEXT DEFAULT 'pending', error TEXT, done_at TEXT);
    CREATE TABLE IF NOT EXISTS archive(sha256 TEXT PRIMARY KEY, dest TEXT, file_id INT, added TEXT);
    CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT, event TEXT, source TEXT,
        src_abs TEXT, src_volume TEXT, src_volume_uuid TEXT, src_drive TEXT,
        dest_abs TEXT, dest_volume TEXT, dest_volume_uuid TEXT, dest_drive TEXT,
        sha256 TEXT, size INT, attempt INT, error TEXT);
    CREATE INDEX IF NOT EXISTS audit_event ON audit(event, source);
    CREATE INDEX IF NOT EXISTS plan_source ON plan(source_id, status, action);
    CREATE INDEX IF NOT EXISTS files_source ON files(source_id, kind);
    CREATE INDEX IF NOT EXISTS plan_dest ON plan(dest);
    CREATE INDEX IF NOT EXISTS archive_dest ON archive(dest);
    CREATE TABLE IF NOT EXISTS plan_overrides(source_id INT, prefix TEXT, action TEXT, kind TEXT, dest TEXT,
        updated TEXT, PRIMARY KEY(source_id, prefix));
    CREATE TABLE IF NOT EXISTS albums(id INTEGER PRIMARY KEY, source_id INT, dest TEXT, artist TEXT, album TEXT,
        year TEXT, codec TEXT, tier TEXT, kbps_avg INT, kbps_min INT, kbps_max INT, vbr INT, tracks INT,
        sample_rate INT, bits INT, src_dirs TEXT);
    """)
    for table, col, typ in (("sources", "volume", "TEXT"), ("files", "abs_path", "TEXT"),
                            ("plan", "src_abs", "TEXT"), ("plan", "dest_abs", "TEXT"),
                            ("plan", "dest_volume_uuid", "TEXT"), ("plan", "attempts", "INT DEFAULT 0"), ("plan", "new_dest", "TEXT")):
        try:
            c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, typ))
        except sqlite3.OperationalError:
            pass   # already there
    c.commit()
    return c


def volume_info(path):
    """Identity of the drive/volume holding `path`: name, UUID, mount point, physical model, bus."""
    import plistlib
    def info(x):
        try:
            return plistlib.loads(subprocess.run(["diskutil", "info", "-plist", x], capture_output=True).stdout)
        except Exception:
            return {}
    mp = os.path.realpath(path)
    while not os.path.ismount(mp) and mp != "/":   # diskutil wants the mount point, not a sub-folder
        mp = os.path.dirname(mp)
    v = info(mp)
    out = {"volume_name": v.get("VolumeName"), "volume_uuid": v.get("VolumeUUID") or v.get("DiskUUID"),
           "mount_point": v.get("MountPoint"), "filesystem": v.get("FilesystemType"),
           "device": v.get("DeviceIdentifier"), "bus": v.get("BusProtocol"), "drive_model": v.get("MediaName") or None}
    stores = v.get("APFSPhysicalStores") or []
    phys = stores[0].get("APFSPhysicalStore") if stores else v.get("ParentWholeDisk")
    if phys:
        w = info(phys)
        whole = info(w.get("ParentWholeDisk", phys))
        out["drive_model"] = whole.get("MediaName") or w.get("MediaName") or out["drive_model"]
        out["drive_size"] = whole.get("TotalSize") or whole.get("Size")
        out["physical_disk"] = whole.get("DeviceIdentifier")
    return out


def drive_label(vi):
    vi = vi or {}
    return "%s (%s%s)" % (vi.get("volume_name") or "?", vi.get("drive_model") or "unknown drive",
                          ", " + vi["bus"] if vi.get("bus") else "")


AUDIT_JSONL = os.path.join(SYSTEM, "logs", "audit.jsonl")


def audit_file(event, **f):
    """Append one event to logs/audit.jsonl only (no database) — the independent on-drive record."""
    f["event"] = event; f["ts"] = dt.datetime.now().isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(AUDIT_JSONL), exist_ok=True)
    with open(AUDIT_JSONL, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(f, ensure_ascii=False) + "\n")
        fh.flush(); os.fsync(fh.fileno())
    return f


def audit(c, event, **f):
    """Append-only audit trail: catalog table + logs/audit.jsonl (greppable, survives DB loss)."""
    f = audit_file(event, **f)
    cols = ("ts", "event", "source", "src_abs", "src_volume", "src_volume_uuid", "src_drive", "dest_abs",
            "dest_volume", "dest_volume_uuid", "dest_drive", "sha256", "size", "attempt", "error")
    c.execute("INSERT INTO audit(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
              tuple(f.get(k) for k in cols))


def status(source, phase, done=0, total=0, note=""):
    """Progress file the web UI polls: _system/status/<source>.json"""
    d = os.path.join(SYSTEM, "status"); os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, source + ".json.tmp")
    with open(tmp, "w") as f:
        json.dump({"phase": phase, "done": done, "total": total, "note": note,
                   "updated": dt.datetime.now().isoformat(timespec="seconds")}, f)
    os.replace(tmp, os.path.join(d, source + ".json"))


def source_row(c, name):
    r = c.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
    if not r:
        sys.exit("unknown source %r" % name)
    return r


# ---------------------------------------------------------------- helpers
def ext_of(p):
    b = os.path.basename(p)
    return b.rsplit(".", 1)[1].lower() if "." in b[1:] else ""


def kind_of(p):
    e = ext_of(p)
    b = os.path.basename(p)
    if b.lower() in JUNK or b.startswith("._") or b.startswith("_____padding_file") or e in ("ini",):
        return "junk"
    if e in ("part", "crdownload", "!ut", "partial", "download"):
        return "incomplete"
    if e in AUDIO: return "audio"
    if e in SYNTH: return "synth"
    if e in IMAGE: return "image"
    if e in VIDEO: return "video"
    if e in DOCS: return "doc"
    return "other"


def sha256(path, bufsize=4 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(bufsize), b""):
            h.update(chunk)
    return h.hexdigest()


def clean(s, maxlen=100):
    s = unicodedata.normalize("NFC", str(s)).strip()
    s = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:maxlen].rstrip(" .") or "Unknown"


def first(meta, *keys):
    for k in keys:
        for mk, v in meta.items():
            if mk.lower() == k.lower() and v not in (None, "", 0, "0000:00:00 00:00:00"):
                return v
    return None


DATE_RE = re.compile(r"(19[7-9]\d|20[0-4]\d)[:\-_.]?(0[1-9]|1[0-2])[:\-_.]?(0[1-9]|[12]\d|3[01])")


def parse_date(v):
    if not v: return None
    m = DATE_RE.search(str(v))
    if not m: return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def best_date(meta, relpath, mtime):
    """Return (date, confidence)."""
    for k in ("DateTimeOriginal", "CreateDate", "MediaCreateDate", "TrackCreateDate", "ContentCreateDate"):
        d = parse_date(first(meta, k))
        if d and d.year >= 1980: return d, "exif"
    d = parse_date(os.path.basename(relpath))
    if d: return d, "filename"
    return dt.date.fromtimestamp(mtime), "mtime"


def num(v):
    if v is None: return None
    m = re.match(r"\s*(\d+)", str(v))
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- scan
def cmd_scan(a):
    root = os.path.abspath(a.path)
    if root.startswith(ARCHIVE + os.sep) or root == ARCHIVE:
        sys.exit("refusing: source is inside the archive")
    c = db()
    cfg = {"include": a.include or [], "nsfw": a.nsfw or []}
    old = c.execute("SELECT config FROM sources WHERE name=?", (a.name,)).fetchone()
    if old:          # a rescan (e.g. a disc read further) keeps what the owner marked NSFW / not NSFW
        oc = json.loads(old["config"] or "{}")
        cfg["nsfw"] = list(dict.fromkeys((oc.get("nsfw") or []) + cfg["nsfw"]))
        if oc.get("nsfw_except"): cfg["nsfw_except"] = oc["nsfw_except"]
    vi = volume_info(root)
    print("source drive: %s, volume UUID %s" % (drive_label(vi), vi.get("volume_uuid")))
    c.execute("INSERT INTO sources(name, root, config, created, volume) VALUES(?,?,?,?,?) "
              "ON CONFLICT(name) DO UPDATE SET root=excluded.root, config=excluded.config, volume=excluded.volume",
              (a.name, root, json.dumps(cfg), dt.datetime.now().isoformat(), json.dumps(vi)))
    sid = source_row(c, a.name)["id"]
    tops = [os.path.join(root, d) for d in cfg["include"]] or [root]
    entries = []
    for t in tops:
        for dp, dns, fns in os.walk(t):
            dns.sort()
            for fn in sorted(fns):
                full = os.path.join(dp, fn)
                if os.path.islink(full): continue
                st = os.stat(full)
                entries.append((os.path.relpath(full, root), st.st_size, st.st_mtime))
    if getattr(a, "skip_list", None):
        with open(a.skip_list) as f: skipset = set(json.load(f).get("files") or [])
        n0 = len(entries); entries = [e for e in entries if e[0] not in skipset]
        if n0 != len(entries): print("leaving out %d file(s) that aren't complete yet" % (n0 - len(entries)))
    print("found %d files" % len(entries))
    known = {r["relpath"]: r for r in c.execute("SELECT relpath,size,mtime,sha256 FROM files WHERE source_id=?", (sid,))}

    todo = [e for e in entries if not (e[0] in known and known[e[0]]["size"] == e[1]
            and known[e[0]]["mtime"] == e[2] and known[e[0]]["sha256"])]
    print("hashing %d new/changed files ..." % len(todo))
    total = sum(e[1] for e in todo); done = [0]

    def work(e):
        h = sha256(os.path.join(root, e[0]))
        done[0] += e[1]
        return e, h

    # hash outside any transaction; write each batch in one short transaction so other
    # writers (web UI, disc station) are never starved of the lock
    c.commit()
    batch = []
    def flush():
        if batch:
            c.executemany("INSERT INTO files(source_id, relpath, size, mtime, ext, kind, sha256, abs_path) VALUES(?,?,?,?,?,?,?,?) "
                          "ON CONFLICT(source_id, relpath) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
                          "sha256=excluded.sha256, abs_path=excluded.abs_path, meta=NULL", batch)
            c.commit(); del batch[:]
    with ThreadPoolExecutor(4) as ex:
        for i, (e, h) in enumerate(ex.map(work, todo)):
            batch.append((sid, e[0], e[1], e[2], ext_of(e[0]), kind_of(e[0]), h, os.path.join(root, e[0])))
            if len(batch) >= 50:
                flush()
                status(a.name, "hashing", done[0], total, e[0])
                print("  %5.1f%%  %s" % (100.0 * done[0] / max(total, 1), e[0][:90]), flush=True)
    flush()

    # metadata via exiftool (media only)
    rows = c.execute("SELECT id, relpath FROM files WHERE source_id=? AND meta IS NULL AND kind IN ('audio','image','video')", (sid,)).fetchall()
    print("reading metadata for %d media files ..." % len(rows))
    byrel = {r["relpath"]: r["id"] for r in rows}
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        argf = os.path.join(SYSTEM, ".exif_args")
        with open(argf, "w", encoding="utf-8") as f:
            f.write("\n".join(os.path.join(root, r["relpath"]) for r in chunk))
        out = subprocess.run([EXIFTOOL, "-j", "-n", "-q", "-q", "-fast2", "-charset", "filename=utf8",
                              "-x", "Picture", "-x", "ThumbnailImage", "-x", "PreviewImage", "-@", argf],
                             capture_output=True, text=True)
        try:
            data = json.loads(out.stdout or "[]")
        except ValueError:
            data = []
        for m in data:
            rel = os.path.relpath(m.get("SourceFile", ""), root)
            if rel in byrel:
                keep = {k: v for k, v in m.items() if isinstance(v, (str, int, float)) and len(str(v)) < 300}
                c.execute("UPDATE files SET meta=? WHERE id=?", (json.dumps(keep), byrel[rel]))
        c.commit()
        status(a.name, "metadata", min(i + 500, len(rows)), len(rows))
        print("  meta %d/%d" % (min(i + 500, len(rows)), len(rows)), flush=True)
    os.path.exists(os.path.join(SYSTEM, ".exif_args")) and os.remove(os.path.join(SYSTEM, ".exif_args"))
    status(a.name, "scanned", len(entries), len(entries))
    audit_file("scanned", source=a.name, src_abs=root, src_volume=vi.get("volume_name"), src_volume_uuid=vi.get("volume_uuid"),
               src_drive=drive_label(vi), files=len(entries), size=sum(e[1] for e in entries), config=cfg)
    print("scan complete")


# ---------------------------------------------------------------- plan
def album_info(files):
    """files: list of (row, meta). Returns dict or None if unidentified."""
    def vote(*keys):
        vals = [first(m, *keys) for _, m in files]
        vals = [str(v).strip() for v in vals if v]
        return collections.Counter(vals).most_common(1)[0][0] if vals else None
    album = vote("Album")
    artist = vote("AlbumArtist", "Albumartist", "Band", "Artist")
    if not album or not artist:
        return None
    if re.fullmatch(r"(va|v\.a\.|various|various artists?)", artist.strip(), re.I):
        artist = "Various Artists"
    disc = None
    m = DISC_RE.search(album)
    if m:
        disc = int(m.group(1)); album = album[:m.start()].rstrip(" -_")
    year = None
    yv = vote("Year", "Date", "OriginalDate", "RecordingTime", "OriginalReleaseYear")
    if yv:
        m = re.search(r"(19|20)\d\d", yv); year = m.group(0) if m else None
    sr = max([num(first(m, "SampleRate")) or 0 for _, m in files] or [0])
    bits = max([num(first(m, "BitsPerSample")) or 0 for _, m in files] or [0])
    hires = sr > 48000 or bits > 16
    return {"album": album, "artist": artist, "year": year, "hires": hires, "disc": disc,
            "fmt": "[%d-%d]" % (bits, round(sr / 1000.0)) if hires else ""}


LOSSY_CODEC = {"mp3": "MP3", "m4a": "AAC", "aac": "AAC", "ogg": "OGG", "opus": "OPUS", "wma": "WMA"}
CBR_RATES = {32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320}


def _rules():
    """Your ruleset (Rules page): album folder pattern, date folders, bitrate cut-off, what's on."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path: sys.path.insert(0, here)
    import ruleset
    return ruleset.active()


def audio_quality(files):
    """files: list of (row, meta) for one album.  Returns quality dict with tier + folder tag."""
    lossless = [x for x in files if x[0]["ext"] in LOSSLESS]
    if len(lossless) >= len(files) / 2.0:
        sr = max([num(first(m, "SampleRate")) or 0 for _, m in files] or [0])
        bits = max([num(first(m, "BitsPerSample")) or 0 for _, m in files] or [0])
        # all non-CD-rip lossless lives in Music/Hi-Res; the folder tag shows the real resolution
        # ([16-44] = CD quality, [24-96] etc. = true hi-res).  Own disc rips go to Music/CD (disc station).
        tag = "[%d-%s]" % (bits or 16, ("%g" % (sr / 1000.0)) if sr else "44.1")
        tag = tag.replace("-44.1]", "-44]")
        tier = "hi-res" if (sr > 48000 or bits > 16) else "lossless"
        return {"tier": tier, "top": ruleset.folder("hires"), "tag": tag, "codec": "FLAC", "sample_rate": sr, "bits": bits}
    rates, vbr = [], False
    for r, m in files:
        br = first(m, "AudioBitrate")
        if not br: continue
        k = float(br) / 1000.0
        rates.append(k)
        if (num(first(m, "LameMethod")) or 0) >= 3 or abs(k - round(k)) > 0.01 or int(round(k)) not in CBR_RATES:
            vbr = True
    codec = collections.Counter(LOSSY_CODEC.get(r["ext"], r["ext"].upper()) for r, _ in files).most_common(1)[0][0]
    if not rates:
        return {"tier": "unknown", "top": ruleset.folder("lossy"), "tag": "[%s]" % codec, "codec": codec}
    avg, lo, hi = sum(rates) / len(rates), min(rates), max(rates)
    if vbr:
        tag = "[%s VBR ~%d]" % (codec, int(round(avg / 5.0) * 5))
        low = _rules()["low_kbps"]
        tier = "good" if avg >= 220 else "ok" if avg >= low - 22 else "low"
    else:
        tag = "[%s %d]" % (codec, lo) if lo == hi else "[%s %d-%d]" % (codec, lo, hi)
        tier = "good" if lo >= 256 else "ok" if lo >= _rules()["low_kbps"] else "low"
    return {"tier": tier, "top": ruleset.folder("lossy"), "tag": tag, "codec": codec, "vbr": vbr,
            "kbps_avg": int(round(avg)), "kbps_min": int(round(lo)), "kbps_max": int(round(hi))}


DISC_RE = re.compile(r"[\s\-_]*[\[(]?\b(?:CD|Disc|Disk)\s*(\d{1,2})[\])]?\s*$", re.I)


def _under(rel, p):
    return p == "*" or rel == p or rel.startswith(p.rstrip("/") + "/")


def is_nsfw(rel, cfg):
    """Whole source ("*", e.g. a disc flagged NSFW) or listed folders/files; 'nsfw_except' lists what the
    owner marked as not NSFW inside those. The most specific entry wins."""
    on = [p for p in cfg.get("nsfw", []) if _under(rel, p)]
    if not on: return False
    off = [p for p in cfg.get("nsfw_except", []) if _under(rel, p)]
    if not off: return True
    spec = lambda p: -1 if p == "*" else len(p)
    return max(map(spec, on)) > max(map(spec, off))


# ---------------------------------------------------------------- owner's edits to a plan
# Kept as rules per file or folder (prefix), so they survive every re-plan (e.g. after a disc is read further).
RESERVED_TOP = ("_system", "_disc images")


def clean_dest_root(d):
    parts = [clean(x, 120) for x in str(d or "").replace("\\", "/").split("/") if x.strip() not in ("", ".", "..")]
    parts = [x for x in parts if x]
    if not parts: raise ValueError("pick a destination folder")
    if parts[0].lower() in RESERVED_TOP or parts[0].startswith("_"):
        raise ValueError("that folder is reserved for Arkstead itself")
    return "/".join(parts)


def set_overrides(c, sid, prefixes, action=None, kind=None, dest=None, reset=False):
    now = dt.datetime.now().isoformat(timespec="seconds")
    for p in prefixes:
        p = p.strip("/")
        if reset:
            c.execute("DELETE FROM plan_overrides WHERE source_id=? AND (prefix=? OR prefix LIKE ?)", (sid, p, p + "/%"))
            continue
        cur = c.execute("SELECT * FROM plan_overrides WHERE source_id=? AND prefix=?", (sid, p)).fetchone()
        a, k, d = (cur["action"], cur["kind"], cur["dest"]) if cur else (None, None, None)
        if action is not None: a = action or None
        if kind is not None: k = kind or None
        if dest is not None: d = clean_dest_root(dest) if dest else None
        if action == "skip": d = None
        if dest: a = "copy"
        c.execute("INSERT OR REPLACE INTO plan_overrides(source_id, prefix, action, kind, dest, updated) VALUES(?,?,?,?,?,?)",
                  (sid, p, a, k, d, now))
    c.commit()


def set_nsfw(c, src, prefixes, on):
    cfg = json.loads(src["config"] or "{}")
    nsfw, exc = list(cfg.get("nsfw") or []), list(cfg.get("nsfw_except") or [])
    for p in prefixes:
        p = p.strip("/")
        if on:
            if p in exc: exc.remove(p)
            if not is_nsfw(p, dict(cfg, nsfw=nsfw, nsfw_except=exc)) and p not in nsfw: nsfw.append(p)
        else:
            if p in nsfw: nsfw.remove(p)
            if is_nsfw(p, dict(cfg, nsfw=nsfw, nsfw_except=exc)) and p not in exc: exc.append(p)
    cfg["nsfw"], cfg["nsfw_except"] = nsfw, exc
    c.execute("UPDATE sources SET config=? WHERE id=?", (json.dumps(cfg), src["id"])); c.commit()
    return cfg


def override_for(ovs, rel):
    best = None
    for p, o in ovs.items():
        if _under(rel, p) and (best is None or len(p) > len(best[0])): best = (p, o)
    return best


def cmd_plan(a):
    c = db()
    src = source_row(c, a.name); sid = src["id"]; cfg = json.loads(src["config"])
    # re-apply current classification rules (they may have improved since the scan)
    for r in c.execute("SELECT id, relpath, kind FROM files WHERE source_id=?", (sid,)).fetchall():
        k = kind_of(r["relpath"])
        if k != r["kind"]:
            c.execute("UPDATE files SET kind=? WHERE id=?", (k, r["id"]))
    c.commit()
    rows = c.execute("SELECT * FROM files WHERE source_id=?", (sid,)).fetchall()
    inc = [x.strip("/") for x in cfg.get("include") or [] if x and x.strip("/")]
    if inc:          # "only these subfolders" (it can be narrowed after a scan): files outside them aren't planned
        rows = [r for r in rows if any(r["relpath"] == i or r["relpath"].startswith(i + "/") for i in inc)]
    meta = {r["id"]: json.loads(r["meta"] or "{}") for r in rows}
    # accepted fingerprint matches fill in missing tags (real tags always win)
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path: sys.path.insert(0, here)
        import fingerprint
        for fid, fm in fingerprint.fp_meta(c, sid).items():
            if fid in meta:
                for k, v in fm.items():
                    if v and not first(meta[fid], k): meta[fid][k] = v
    except Exception as e:
        print("fingerprint data not used: %s" % e)
    archived = {r["sha256"]: r["dest"] for r in c.execute("SELECT sha256, dest FROM archive")}
    discs_db = os.path.join(SYSTEM, "discs.db")
    if os.path.exists(discs_db):   # files already ripped from discs count as archived too
        dc = sqlite3.connect("file:%s?mode=ro" % discs_db, uri=True, timeout=30)
        try:
            for h, d in dc.execute("SELECT sha256, dest FROM ripped"):
                archived.setdefault(h, d)
        except sqlite3.OperationalError:
            pass
        dc.close()
    # a partly read disc: files that run through an unread part are still planned, named "(partly read)"
    partly = {}
    try:
        with open(os.path.join(SYSTEM, "discs", a.name, "incomplete.json")) as f: inc_j = json.load(f)
        partly = {x: (inc_j.get("read") or {}).get(x) for x in inc_j.get("files") or []}
    except (OSError, ValueError):
        pass
    c.execute("DELETE FROM plan WHERE source_id=? AND status!='done'", (sid,))
    # a partly read copy whose file has since been read whole: plan the whole file (the partly read copy stays where it is)
    for r in c.execute("SELECT p.id, f.relpath FROM plan p JOIN files f ON f.id=p.file_id WHERE p.source_id=? AND p.status='done' "
                       "AND p.dest LIKE '%(partly read)%'", (sid,)).fetchall():
        if r["relpath"] not in partly: c.execute("DELETE FROM plan WHERE id=?", (r["id"],))
    done_dest = {r["file_id"]: r["dest"] for r in c.execute("SELECT file_id, dest FROM plan WHERE source_id=?", (sid,))}
    done_ids = set(done_dest)

    dirs = collections.defaultdict(list)
    for r in rows: dirs[os.path.dirname(r["relpath"])].append(r)

    # --- NSFW bundles: saved web pages and document collections stay intact
    bundles = {}  # dir -> dest prefix
    for d, fs in dirs.items():
        if not is_nsfw(d + "/x", cfg): continue
        if d.endswith("_files"):
            bundles[d] = ruleset.folder("nsfw") + "/Collections/Web Saves/" + clean(os.path.basename(d)[:-6])
            # sibling html page
            base = os.path.basename(d)[:-6]
            for r in dirs.get(os.path.dirname(d), []):
                if os.path.splitext(os.path.basename(r["relpath"]))[0] == base:
                    bundles[r["relpath"]] = bundles[d]
        kinds = collections.Counter(r["kind"] for r in fs if r["kind"] != "junk")
        if kinds and kinds.get("doc", 0) >= 0.6 * sum(kinds.values()):
            bundles[d] = ruleset.folder("nsfw") + "/Collections/" + clean(os.path.basename(d))

    def bundle_for(rel):
        if rel in bundles: return bundles[rel], ""
        p = os.path.dirname(rel)
        while p:
            if p in bundles:
                return bundles[p], os.path.relpath(os.path.dirname(rel), p)
            p = os.path.dirname(p)
        return None, None

    # --- music albums (one per directory that holds audio)
    albums = {}
    artist_case = {}   # lower-case artist -> first spelling seen, so "Various artists" == "Various Artists"
    groups = collections.OrderedDict()   # one album may span several folders (CD1/CD2...)
    for d, fs in sorted(dirs.items()):
        aud = [(r, meta[r["id"]]) for r in fs if r["kind"] == "audio"]
        if not aud or is_nsfw(d + "/x", cfg): continue
        info = album_info(aud)
        lossless = sum(1 for r, _ in aud if r["ext"] in LOSSLESS) >= len(aud) / 2.0
        if info:
            art = artist_case.setdefault(clean(info["artist"]).lower(), clean(info["artist"]))
            key = (art.lower(), clean(info["album"]).lower(), info["year"], lossless)
        else:
            art, key = None, ("?", d, None, lossless)
        g = groups.setdefault(key, {"dirs": [], "files": [], "info": info, "artist": art, "disc": {}})
        g["dirs"].append(d); g["files"] += aud
        g["disc"][d] = info.get("disc") if info else None   # disc number belongs to each folder (CD1, CD2...)
    c.execute("DELETE FROM albums WHERE source_id=?", (sid,))
    for key, g in groups.items():
        q = audio_quality(g["files"]); info = g["info"]
        if info:
            folder = ruleset.album_folder(info["album"], info["year"], (q["tag"] or "").strip("[]"), g["artist"])
            dest = "%s/%s/%s" % (q["top"], g["artist"], folder)
        else:
            d = g["dirs"][0]
            dest = "%s/_Unidentified/%s/%s" % (q["top"], clean(a.name), "/".join(clean(p) for p in d.split("/")[-2:]))
        multi_folder = len(g["dirs"]) > 1
        for d in g["dirs"]:
            albums[d] = {"dest": dest, "info": info, "ok": bool(info), "q": q, "disc": g["disc"].get(d),
                         "multi_folder": multi_folder}
        c.execute("INSERT INTO albums(source_id, dest, artist, album, year, codec, tier, kbps_avg, kbps_min, kbps_max, vbr, "
                  "tracks, sample_rate, bits, src_dirs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (sid, dest, g["artist"] if info else None, info["album"] if info else None, info["year"] if info else None,
                   q["codec"], q["tier"], q.get("kbps_avg"), q.get("kbps_min"), q.get("kbps_max"), int(bool(q.get("vbr"))),
                   len(g["files"]), q.get("sample_rate"), q.get("bits"), json.dumps(g["dirs"])))

    def album_for(rel):
        p = os.path.dirname(rel)
        for _ in range(3):
            if p in albums: return albums[p], os.path.relpath(os.path.dirname(rel) or ".", p or ".")   # songs at the disc's top level: p == ""
            if not p: break
            p = os.path.dirname(p)
        return None, None

    def sidecar_of(rel, ext):
        """The album this file is an extra of (cover, log, cue), or None. Pictures count only beside the songs or in
        an artwork folder of the album, so a folder of photos near a few songs stays photos."""
        if ext not in SIDECAR: return None
        alb, sub = album_for(rel)
        if not alb: return None
        if ext in IMAGE and sub != "." and not all(ART_DIR.match(x) for x in sub.split("/")): return None
        return alb

    plan, used = [], {}
    seen_hash = {}
    RS = ruleset.active()   # module imported at the top; a local import here made "ruleset" unbound earlier in this function
    import tidy; _known = tidy.known_artists(); hh = None
    ovs = {r["prefix"]: dict(r) for r in c.execute("SELECT * FROM plan_overrides WHERE source_id=?", (sid,))}
    try: pinned = json.load(open(os.path.join(SYSTEM, "moved-by-you.json")))      # files you moved in Find & select
    except (OSError, ValueError): pinned = {}
    for r in sorted(rows, key=lambda r: r["relpath"]):
        is_done = r["id"] in done_ids      # already copied: work out where it *should* live now
        rel, k, m = r["relpath"], r["kind"], meta[r["id"]]
        ov = override_for(ovs, rel) if ovs and not is_done else None
        if ov and ov[1].get("kind") in ("audio", "image", "video", "doc", "other"): k = ov[1]["kind"]
        base = os.path.basename(rel)
        action, cat, dest, reason, conf = "copy", None, None, "", "high"

        if rel in partly and partly[rel] is not None and partly[rel] < 1 and not is_done:
            action, reason = "skip", "not read yet — none of it came off the disc; put the disc back in to read it"
        elif k == "junk" and not is_done:
            action, reason = "skip", "system / torrent junk file"
        elif k == "incomplete" and not is_done:
            action, reason = "skip", "incomplete download (.part) — unreadable, left in source"
        elif not is_done and r["sha256"] in archived:
            action, dest, reason = "dup", archived[r["sha256"]], "already in archive"
        elif not is_done and r["sha256"] in seen_hash:
            action, dest, reason = "dup", seen_hash[r["sha256"]], "duplicate within source"
        elif is_nsfw(rel, cfg):
            bdest, sub = bundle_for(rel)
            if bdest:
                cat = "nsfw-collection"
                dest = "/".join(x for x in (bdest, sub if sub != "." else "", clean(base, 150)) if x)
            elif k in ("image", "video"):
                d, conf = best_date(m, rel, r["mtime"])
                cat = "nsfw-" + k
                dest = "%s/%s/%04d/%04d-%02d/%s" % (ruleset.folder("nsfw"), ruleset.folder("photos") if k == "image" else ruleset.folder("videos"), d.year, d.year, d.month, clean(base, 150))
                reason = "date from " + conf
                conf = "high" if conf == "exif" else ("medium" if conf == "filename" else "low")
            else:
                action, reason = "skip", "non-media inside NSFW (not part of a bundle)"
        elif k == "audio" and not is_done and not RS["on"]["lossless" if album_for(rel)[0]["q"]["tier"] in ("hi-res", "lossless") else "lossy"]:
            action, reason = "skip", "your ruleset leaves new %s music in the source" % ("lossless" if album_for(rel)[0]["q"]["tier"] in ("hi-res", "lossless") else "lossy")
        elif k == "audio":
            alb, _ = album_for(rel)
            cat = {"hi-res": "music-hires", "lossless": "music-flac"}.get(alb["q"]["tier"], "music-mp3")
            if alb["ok"]:
                t = first(m, "Title"); tr = num(first(m, "Track", "TrackNumber")); dn = num(first(m, "PartOfSet", "DiscNumber"))
                if t and tr:
                    dn = alb.get("disc") or dn
                    disc_total = len({num(first(meta[x["id"]], "PartOfSet", "DiscNumber")) for x in dirs[os.path.dirname(rel)]})
                    multi = alb.get("disc") or alb.get("multi_folder") or (dn and (dn > 1 or disc_total > 1))
                    name = "%s%02d - %s.%s" % (("%d-" % dn) if dn and multi else "", tr, clean(t, 120), r["ext"])
                else:
                    name = clean(base, 150)
                reason = "%s: %s / %s" % ("fingerprint match" if m.get("_fp") else "tags", alb["info"]["artist"], alb["info"]["album"])
            else:
                hh = tidy.song_home(first(m, "Artist"), first(m, "Title"), os.path.basename(rel), _known)
                if hh:      # a song on its own (dump folder, mixed albums): under its artist, Floating songs
                    name, conf = "%s.%s" % (clean(hh[1], 120), r["ext"]), "medium"
                    reason = "floating song: artist from %s" % hh[2]
                else:
                    name, conf = clean(base, 150), "low"
                    reason = "no artist/album tags -> needs fingerprint ID"
            dest = ("%s/%s/%s/%s" % (alb["q"]["top"], clean(hh[0]), tidy.LOOSE, name)) if not alb["ok"] and hh else alb["dest"] + "/" + name
        elif sidecar_of(rel, r["ext"]) and not RS["sidecars"] and not is_done:
            action, reason = "skip", "album extra (cover, log, cue): your ruleset leaves these in the source"
        elif sidecar_of(rel, r["ext"]):
            alb, sub = album_for(rel)
            cat = "music-sidecar"
            dest = "/".join(x for x in (alb["dest"], sub if sub != "." else "", clean(base, 150)) if x)
            reason = "album artwork/log/cue"
        elif k == "synth":      # MIDI and tracker music: beside its album if it's in one, else under Music/MIDI/<source>
            alb, sub = album_for(rel)
            cat, conf = "music-midi", "high"
            dest = "/".join(x for x in (alb["dest"], sub if sub != "." else "", clean(base, 150)) if x) if alb and alb.get("ok") \
                else "%s/MIDI/%s/%s" % (ruleset.folder("music"), clean(a.name), "/".join(clean(x, 150) for x in rel.split("/")))
            reason = "MIDI / tracker music, kept as it is"
        elif k in ("image", "video") and not is_done and not RS["on"]["photos" if k == "image" else "videos"]:
            action, reason = "skip", "your ruleset leaves new %s in the source" % ("photos" if k == "image" else "home videos")
        elif k == "image":
            d, c0 = best_date(m, rel, r["mtime"])
            cat, conf = "photo", ("high" if c0 == "exif" else "medium" if c0 == "filename" else "low")
            dest = "%s/%s/%s" % (ruleset.folder("photos"), ruleset.date_folder("image", d), clean(base, 150))
            reason = "date from " + c0
        elif k == "video":
            d, c0 = best_date(m, rel, r["mtime"])
            cat, conf = "home-video", ("high" if c0 == "exif" else "medium" if c0 == "filename" else "low")
            dest = "%s/%s/%s" % (ruleset.folder("home_videos"), ruleset.date_folder("video", d), clean(base, 150))
            reason = "date from " + c0
        elif RS["not_media"] == "copy" and k in ("doc", "other"):
            cat, conf = "document", "high"
            dest = "%s/%s/%s" % (ruleset.folder("documents"), clean(a.name), "/".join(clean(x, 150) for x in rel.split("/")))
            reason = "your ruleset copies other files to Documents"
        else:
            action, reason = "skip", "non-media (out of scope for this run)"

        if ov and action != "dup":
            pfx, o = ov
            if o.get("action") == "skip":
                action, cat, dest, reason, conf = "skip", None, None, "skipped by you", "high"
            elif o.get("dest") or (o.get("action") == "copy" and action == "skip"):
                root = o.get("dest") or "Other/%s" % clean(a.name)
                keep = os.path.relpath(rel, os.path.dirname(pfx)) if os.path.dirname(pfx) else rel
                dest = root + "/" + "/".join(clean(x, 150) for x in keep.split("/"))
                if is_nsfw(rel, cfg) and not dest.lower().startswith(ruleset.folder("nsfw").lower() + "/"): dest = ruleset.folder("nsfw") + "/" + dest   # NSFW never leaves NSFW/
                action, cat, conf = "copy", "custom", "high"
                reason = "your destination" if o.get("dest") else "kept by you (no place for this type yet)"
            elif o.get("kind"):
                reason = (reason + " · " if reason else "") + "treated as %s by you" % o["kind"]

        if is_done:
            cur = done_dest[r["id"]]
            final = cur if (not dest or dest.lower() == cur.lower() or str(r["id"]) in pinned) else dest   # moved by you: it stays
            if final != cur and (final.lower() in used or os.path.exists(os.path.join(ARCHIVE, final))):
                final = cur                         # never clobber; keep where it is
            used[final.lower()] = 1; seen_hash[r["sha256"]] = final
            c.execute("UPDATE plan SET new_dest=? WHERE source_id=? AND file_id=?",
                      (final if final != cur else None, sid, r["id"]))
            continue
        if action == "copy" and rel in partly:
            stem, ext = os.path.splitext(dest)
            dest = "%s (partly read)%s" % (stem, ext)
            reason = "partly read%s — the whole file comes when the disc reads fully · %s" % (
                " (%s%% of it)" % ("%g" % partly[rel]) if partly[rel] is not None else "", reason)
            conf = "low"
        if action == "copy":
            # resolve name collisions with different content
            key = dest.lower()
            if key in used:
                stem, ext = os.path.splitext(dest); n = 1
                while ("%s_%d%s" % (stem, n, ext)).lower() in used: n += 1
                dest = "%s_%d%s" % (stem, n, ext); key = dest.lower()
            if os.path.exists(os.path.join(ARCHIVE, dest)):
                stem, ext = os.path.splitext(dest); n = 1
                while os.path.exists(os.path.join(ARCHIVE, "%s_%d%s" % (stem, n, ext))): n += 1
                dest = "%s_%d%s" % (stem, n, ext); key = dest.lower()
            used[key] = 1
            seen_hash[r["sha256"]] = dest
        plan.append((sid, r["id"], action, cat, dest, reason, conf))

    c.executemany("INSERT INTO plan(source_id, file_id, action, category, dest, reason, confidence) VALUES(?,?,?,?,?,?,?)", plan)
    c.commit()
    print("plan rows: %d" % len(plan))
    status(a.name, "planned", len(plan), len(plan))
    cnt = collections.Counter(p_[2] for p_ in plan)
    audit_file("planned", source=a.name, rows=len(plan), copy=cnt.get("copy", 0), dup=cnt.get("dup", 0), skip=cnt.get("skip", 0),
               ruleset="v%s" % ruleset.state()["active"])
    cmd_report(a)


# ---------------------------------------------------------------- report
def hsize(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024: return "%.1f %s" % (n, u)
        n /= 1024.0
    return "%.1f PB" % n


def cmd_report(a):
    c = db(); src = source_row(c, a.name); sid = src["id"]
    q = lambda sql, *p: c.execute(sql, (sid,) + p).fetchall()
    J = "FROM plan p JOIN files f ON f.id=p.file_id WHERE p.source_id=?"
    out = ["# Extraction plan: `%s`" % a.name, "",
           "Source: `%s` (read-only)  " % src["root"],
           "Generated: %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "", "## Summary", "",
           "| Action | Category | Files | Size |", "|---|---|---:|---:|"]
    for r in q("SELECT p.action, COALESCE(p.category,'-') cat, COUNT(*) n, SUM(f.size) s %s GROUP BY 1,2 ORDER BY 1,4 DESC" % J):
        out.append("| %s | %s | %d | %s |" % (r["action"], r["cat"], r["n"], hsize(r["s"] or 0)))
    tot = q("SELECT COUNT(*) n, SUM(f.size) s %s AND p.action='copy'" % J)[0]
    out += ["", "**Will copy %d files, %s.**" % (tot["n"], hsize(tot["s"] or 0)), ""]

    out += ["## Music albums", "", "| Destination | Tracks | Size |", "|---|---:|---:|"]
    albums = collections.OrderedDict()
    for r in q("SELECT p.dest, f.size %s AND p.category IN ('music-flac','music-mp3') AND p.action='copy' ORDER BY p.dest" % J):
        d = os.path.dirname(r["dest"]); a_ = albums.setdefault(d, [0, 0]); a_[0] += 1; a_[1] += r["size"]
    for d, (n, s) in albums.items():
        out.append("| `%s` | %d | %s |" % (d, n, hsize(s)))

    tiers = c.execute("SELECT tier, COUNT(*) n, SUM(tracks) t FROM albums WHERE source_id=? GROUP BY 1", (sid,)).fetchall()
    if tiers:
        names = {"hi-res": "Hi-Res lossless (24-bit / >48 kHz)", "lossless": "CD-quality lossless", "good": "Lossy, good (≥256 kbps / VBR ≥220)",
                 "ok": "Lossy, OK (192–255 kbps)", "low": "Lossy, LOW (<192 kbps) — re-buy candidates", "unknown": "Lossy, bitrate unknown"}
        out += ["", "## Music quality", "", "| Tier | Albums | Tracks |", "|---|---:|---:|"]
        for t in ("hi-res", "lossless", "good", "ok", "low", "unknown"):
            r = next((x for x in tiers if x["tier"] == t), None)
            if r: out.append("| %s | %d | %d |" % (names[t], r["n"], r["t"]))
        low = c.execute("SELECT artist, album, year, codec, kbps_avg, kbps_min, kbps_max, vbr, tier FROM albums "
                        "WHERE source_id=? AND tier IN ('low','ok','unknown') ORDER BY kbps_avg, artist", (sid,)).fetchall()
        if low:
            out += ["", "### Upgrade candidates (lowest quality first)", "", "| Tier | Artist | Album | Format |", "|---|---|---|---|"]
            for r in low:
                fmtq = "%s VBR ~%s kbps" % (r["codec"], r["kbps_avg"]) if r["vbr"] else "%s %s kbps" % (
                    r["codec"], r["kbps_min"] if r["kbps_min"] == r["kbps_max"] else "%s–%s" % (r["kbps_min"], r["kbps_max"]))
                out.append("| %s | %s | %s%s | %s |" % (r["tier"], r["artist"] or "?", r["album"] or "?",
                                                      " (%s)" % r["year"] if r["year"] else "", fmtq))
        out.append("")
        out.append("Full list across all sources: `_system/reports/%s`" % os.path.basename(write_quality_csv(c)))
    moves = c.execute("SELECT COUNT(*) n FROM plan WHERE source_id=? AND new_dest IS NOT NULL", (sid,)).fetchone()["n"]
    if moves:
        out += ["", "## Re-organise already-copied files", "", "**%d archived files** will move to the new layout "
                "(inside the archive only; content untouched). Run `relayout %s`." % (moves, a.name)]

    out += ["", "## Photos and videos by year", "", "| Category | Year | Files | Low-confidence dates |", "|---|---|---:|---:|"]
    yr = collections.Counter(); low = collections.Counter()
    for r in q("SELECT p.category cat, p.dest, p.confidence %s AND p.action='copy' AND p.category IN ('photo','home-video','nsfw-image','nsfw-video')" % J):
        m = re.search(r"/((?:19|20)\d\d)/", r["dest"]); y = m.group(1) if m else "?"
        yr[(r["cat"], y)] += 1
        if r["confidence"] == "low": low[(r["cat"], y)] += 1
    for (cat, y), n in sorted(yr.items()):
        out.append("| %s | %s | %d | %d |" % (cat, y, n, low[(cat, y)]))

    nc = collections.Counter()
    for r in q("SELECT p.dest %s AND p.category='nsfw-collection' AND p.action='copy'" % J):
        parts = r["dest"].split("/")
        nc["/".join(parts[:4] if parts[2] == "Web Saves" else parts[:3])] += 1
    if nc:
        out += ["", "## NSFW collections (kept intact)", ""] + ["- `%s` (%d files)" % kv for kv in sorted(nc.items())]

    dups = q("SELECT f.relpath, p.dest, p.reason %s AND p.action='dup' ORDER BY f.relpath" % J)
    out += ["", "## Duplicates skipped (%d)" % len(dups), ""]
    out += ["- `%s` → same as `%s` (%s)" % (r["relpath"], r["dest"], r["reason"]) for r in dups[:40]]
    if len(dups) > 40: out.append("- ... and %d more" % (len(dups) - 40))

    sk = q("SELECT p.reason, COUNT(*) n, SUM(f.size) s %s AND p.action='skip' GROUP BY 1 ORDER BY 2 DESC" % J)
    out += ["", "## Skipped", ""] + ["- %s: %d files, %s" % (r["reason"], r["n"], hsize(r["s"] or 0)) for r in sk]

    unid_dirs = sorted({os.path.dirname(r["dest"]) for r in q("SELECT p.dest %s AND p.dest LIKE '%%/_Unidentified/%%'" % J)})
    if unid_dirs:
        out += ["", "## Unidentified music (needs fingerprint ID)", ""] + ["- `%s`" % d for d in unid_dirs]

    os.makedirs(os.path.join(SYSTEM, "plans"), exist_ok=True)
    path = os.path.join(SYSTEM, "plans", "%s.md" % a.name)
    with open(path, "w", encoding="utf-8") as f: f.write("\n".join(out) + "\n")
    print("report written: %s" % path)


# ---------------------------------------------------------------- approve / apply
def cmd_approve(a):
    c = db(); sid = source_row(c, a.name)["id"]
    n = c.execute("UPDATE plan SET status='approved' WHERE source_id=? AND status='pending'", (sid,)).rowcount
    c.commit(); print("approved %d rows" % n)
    audit_file("approved", source=a.name, rows=n, by="user (web UI / CLI)")


def cmd_apply(a):
    c = db(); src = source_row(c, a.name); sid = src["id"]; root = src["root"]
    if a.retry_errors:
        n = c.execute("UPDATE plan SET status='approved' WHERE source_id=? AND status='error'", (sid,)).rowcount
        c.commit(); print("re-queued %d failed files" % n)
    rows = c.execute("SELECT p.id pid, p.dest, p.attempts, f.* FROM plan p JOIN files f ON f.id=p.file_id "
                     "WHERE p.source_id=? AND p.status='approved' AND p.action='copy' ORDER BY p.dest", (sid,)).fetchall()
    only = {int(x) for x in (getattr(a, "ids", "") or "").split(",") if x.strip().isdigit()}
    if only: rows = [r for r in rows if r["pid"] in only]       # the rest of the approved files wait for their own copy
    total = sum(r["size"] for r in rows); done = 0; errs = 0; clashes = 0
    import clash
    try: same = None if a.dry_run or getattr(a, "no_same_check", False) else clash.SameSong()
    except Exception: same = None
    svi = json.loads(src["volume"]) if src["volume"] else volume_info(root)
    dvi = volume_info(ARCHIVE)
    print("%s %d files, %s" % ("DRY RUN:" if a.dry_run else "copying", len(rows), hsize(total)))
    print("  from %s  [%s]\n  to   %s  [%s]" % (drive_label(svi), root, drive_label(dvi), ARCHIVE))
    for i, r in enumerate(rows):
        srcp = os.path.join(root, r["relpath"])
        dst = os.path.abspath(os.path.join(ARCHIVE, r["dest"]))
        assert dst.startswith(ARCHIVE + os.sep) and not dst.startswith(root + os.sep), dst
        if a.dry_run:
            print("  %s\n    -> %s" % (r["relpath"], r["dest"])) if i < 30 else None
            continue
        attempt = (r["attempts"] or 0) + 1
        ev = dict(source=a.name, src_abs=srcp, src_volume=svi.get("volume_name"), src_volume_uuid=svi.get("volume_uuid"),
                  src_drive=drive_label(svi), dest_abs=dst, dest_volume=dvi.get("volume_name"),
                  dest_volume_uuid=dvi.get("volume_uuid"), dest_drive=drive_label(dvi),
                  sha256=r["sha256"], size=r["size"], attempt=attempt)
        tmp = dst + ".partial"
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst) and sha256(dst) != r["sha256"]:
                # a different file already has this name (often another copy of the same song): never overwrite it and
                # don't guess. It waits in Needs you, where both are compared and the owner keeps one, the other or both
                c.execute("UPDATE plan SET status='clash', error=?, attempts=?, src_abs=?, dest_abs=? WHERE id=?",
                          ("RuntimeError: destination exists with different content", attempt, srcp, dst, r["pid"]))
                audit(c, "clash", reason="a different file already has this name: waiting for you to choose", **ev)
                c.commit(); clashes += 1
                print("    %s: a different file already has this name — compare them in Needs you" % r["dest"])
                continue
            if not os.path.exists(dst) and r["kind"] == "audio" and same is not None:
                rep = same.find(r["meta"], r["relpath"], srcp, r["dest"])
                if rep:      # the same song is already in the archive under another name: the owner chooses, nothing is guessed
                    clash.hold_same(c, r["pid"], rep); audit(c, "clash", reason="same song already in the archive as " + rep, **ev)
                    c.commit(); clashes += 1
                    print("    %s: the same song is already in the archive as %s — compare them in Needs you" % (r["dest"], rep))
                    continue
            if os.path.exists(dst):
                event = "verified-existing"           # identical copy already there (e.g. interrupted run)
            else:
                h = hashlib.sha256()
                with open(srcp, "rb") as fi, open(tmp, "wb") as fo:   # source opened read-only
                    for chunk in iter(lambda: fi.read(4 << 20), b""):
                        h.update(chunk); fo.write(chunk)
                    fo.flush(); os.fsync(fo.fileno())
                if h.hexdigest() != r["sha256"]:
                    raise RuntimeError("source changed since scan (hash mismatch)")
                if sha256(tmp) != r["sha256"]:
                    raise RuntimeError("verify failed after write (read-back hash mismatch)")
                shutil.copystat(srcp, tmp)
                os.rename(tmp, dst)
                event = "copied"
            now = dt.datetime.now().isoformat()
            c.execute("UPDATE plan SET status='done', done_at=?, error=NULL, attempts=?, src_abs=?, dest_abs=?, "
                      "dest_volume_uuid=? WHERE id=?", (now, attempt, srcp, dst, dvi.get("volume_uuid"), r["pid"]))
            c.execute("INSERT OR IGNORE INTO archive(sha256, dest, file_id, added) VALUES(?,?,?,?)", (r["sha256"], os.path.relpath(dst, ARCHIVE), r["id"], now))
            audit(c, event, **ev)
        except Exception as e:
            errs += 1
            msg = "%s: %s" % (type(e).__name__, e)
            try:
                if os.path.exists(tmp): os.remove(tmp)   # our own partial file, never the source
            except OSError:
                pass
            c.execute("UPDATE plan SET status='error', error=?, attempts=?, src_abs=?, dest_abs=? WHERE id=?",
                      (msg, attempt, srcp, dst, r["pid"]))
            audit(c, "failed", error=msg, **ev)
            print("  FAILED %s: %s" % (srcp, msg), flush=True)
        done += r["size"]
        if i % 20 == 0:
            c.commit(); status(a.name, "copying", done, total, r["dest"])
            print("  %5.1f%%  %s" % (100.0 * done / max(total, 1), r["dest"][:90]), flush=True)
    c.commit()
    if not a.dry_run:
        status(a.name, "applied", done, total, "%d errors" % errs)
        audit_file("apply-finished", source=a.name, files=len(rows), size=total, errors=errs)
        if errs:
            print("%d files failed. They are marked status=error and logged in logs/audit.jsonl; "
                  "run `apply %s --retry-errors` to retry only those." % (errs, a.name))
    if clashes: print("%d file%s not copied yet: a different file already has the name, or the same song is already in the archive. Compare and choose in Needs you." % (clashes, "" if clashes == 1 else "s"))
    print("finished. errors: %d" % errs)


def cmd_relayout(a):
    """Move already-archived files to their new planned location (archive -> archive only)."""
    c = db(); src = source_row(c, a.name); sid = src["id"]
    dvi = volume_info(ARCHIVE)
    rows = c.execute("SELECT id, file_id, dest, new_dest FROM plan WHERE source_id=? AND status='done' AND new_dest IS NOT NULL",
                     (sid,)).fetchall()
    print("%s %d archived files to new locations" % ("DRY RUN: would move" if a.dry_run else "moving", len(rows)))
    moved = errs = 0; parents = set()
    for r in rows:
        old = os.path.abspath(os.path.join(ARCHIVE, r["dest"])); new = os.path.abspath(os.path.join(ARCHIVE, r["new_dest"]))
        assert old.startswith(ARCHIVE + os.sep) and new.startswith(ARCHIVE + os.sep)
        if a.dry_run:
            if moved < 40: print("  %s\n    -> %s" % (r["dest"], r["new_dest"]))
            moved += 1; continue
        try:
            if not os.path.exists(old): raise RuntimeError("archived file missing at %s" % old)
            if os.path.exists(new): raise RuntimeError("target already exists")
            os.makedirs(os.path.dirname(new), exist_ok=True)
            os.rename(old, new)                     # same volume: atomic, content untouched
            c.execute("UPDATE plan SET dest=new_dest, new_dest=NULL, dest_abs=? WHERE id=?", (new, r["id"]))
            c.execute("UPDATE archive SET dest=? WHERE dest=?", (r["new_dest"], r["dest"]))
            audit(c, "moved", source=a.name, src_abs=old, dest_abs=new, dest_volume=dvi.get("volume_name"),
                  dest_volume_uuid=dvi.get("volume_uuid"), dest_drive=drive_label(dvi))
            parents.add(os.path.dirname(old)); moved += 1
        except Exception as e:
            errs += 1
            audit(c, "move-failed", source=a.name, src_abs=old, dest_abs=new, error=str(e))
            print("  FAILED %s: %s" % (old, e))
    c.commit()
    # tidy folders we emptied (archive only; only if truly empty)
    for d in sorted(parents, key=len, reverse=True):
        while d.startswith(ARCHIVE + os.sep) and d != ARCHIVE:
            try:
                left = [x for x in os.listdir(d) if x != ".DS_Store"]
                if left: break
                if os.path.exists(os.path.join(d, ".DS_Store")): os.remove(os.path.join(d, ".DS_Store"))
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)
    print("moved %d, errors %d" % (moved, errs))


def write_quality_csv(c):
    """Global music quality list across every source + ripped discs: reports/music-quality.csv"""
    import csv
    rows = c.execute("SELECT s.name source, a.* FROM albums a JOIN sources s ON s.id=a.source_id").fetchall()
    lossless = {((r["artist"] or "").lower(), (r["album"] or "").lower()) for r in rows if r["tier"] in ("hi-res", "lossless")}
    order = {"low": 0, "unknown": 1, "ok": 2, "good": 3, "lossless": 4, "hi-res": 5}
    os.makedirs(os.path.join(SYSTEM, "reports"), exist_ok=True)
    path = os.path.join(SYSTEM, "reports", "music-quality.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["tier", "rebuy_candidate", "artist", "album", "year", "codec", "kbps_avg", "kbps_min", "kbps_max",
                    "vbr", "tracks", "lossless_copy_in_archive", "source", "archive_folder"])
        for r in sorted(rows, key=lambda r: (order.get(r["tier"], 9), (r["artist"] or "~").lower(), r["album"] or "")):
            has = ((r["artist"] or "").lower(), (r["album"] or "").lower()) in lossless
            w.writerow([r["tier"], "yes" if r["tier"] in ("low", "unknown") and not has else "", r["artist"], r["album"],
                        r["year"], r["codec"], r["kbps_avg"], r["kbps_min"], r["kbps_max"], "yes" if r["vbr"] else "",
                        r["tracks"], "yes" if has and r["tier"] not in ("hi-res", "lossless") else "", r["source"], r["dest"]])
    return path


def cmd_failures(a):
    """List failed files with full paths and drive info."""
    c = db(); sid = source_row(c, a.name)["id"]
    rows = c.execute("SELECT f.abs_path, p.src_abs, p.dest_abs, p.attempts, p.error FROM plan p JOIN files f ON f.id=p.file_id "
                     "WHERE p.source_id=? AND p.status='error' ORDER BY f.relpath", (sid,)).fetchall()
    for r in rows:
        print("%s\n   -> %s\n   attempts=%s  %s" % (r["src_abs"] or r["abs_path"], r["dest_abs"], r["attempts"], r["error"]))
    print("%d failed" % len(rows))


def main():
    p = argparse.ArgumentParser(); s = p.add_subparsers(dest="cmd", required=True)
    x = s.add_parser("scan"); x.add_argument("name"); x.add_argument("path")
    x.add_argument("--include", nargs="*"); x.add_argument("--nsfw", nargs="*")
    x.add_argument("--skip-list", help="JSON file with {'files': [relative paths]} to leave out (e.g. not fully read yet)")
    for n in ("plan", "report", "approve"):
        s.add_parser(n).add_argument("name")
    x = s.add_parser("apply"); x.add_argument("name"); x.add_argument("--dry-run", action="store_true")
    x.add_argument("--retry-errors", action="store_true", help="re-queue previously failed files first")
    x.add_argument("--ids", default="", help="only these plan rows (comma-separated), e.g. the ones ticked in Find & select")
    s.add_parser("failures").add_argument("name")
    x = s.add_parser("relayout"); x.add_argument("name"); x.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    {"scan": cmd_scan, "plan": cmd_plan, "report": cmd_report, "approve": cmd_approve, "apply": cmd_apply, "failures": cmd_failures, "relayout": cmd_relayout}[a.cmd](a)


if __name__ == "__main__":
    import paths as _p
    if not _p.CONFIGURED: sys.exit("Arkstead isn't set up yet: start server.py and open http://127.0.0.1:8787 to choose your archive folder.")
    if not _p.available(): sys.exit("Arkstead's data folder isn't available: %s (plug in that drive)" % _p.SYSTEM)
    main()

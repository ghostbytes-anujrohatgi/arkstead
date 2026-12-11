"""Read-only API endpoints for the newer UI pages: audit log, library, re-buy report, disc logs, rules.

Nothing here writes anywhere. server.py registers these in its GET table.
"""
import csv, json, os, re, sqlite3, threading

HERE = os.path.dirname(os.path.abspath(__file__))
import ruleset  # noqa: E402  (album folder names, bitrate cut-off)
from paths import SYSTEM, ARCHIVE  # noqa: E402
AUDIT = os.path.join(SYSTEM, "logs", "audit.jsonl")
DISCS_DB = os.path.join(SYSTEM, "discs.db")
SETTINGS = os.path.join(SYSTEM, "status", "_disc_settings.json")
_lock = threading.Lock()
_memo = {}


def _by_mtime(key, path, fn):
    """Recompute only when the file (or folder) changes."""
    try: m = os.path.getmtime(path)
    except OSError: m = 0
    with _lock:
        hit = _memo.get(key)
        if hit and hit[0] == m: return hit[1]
    val = fn()
    with _lock: _memo[key] = (m, val)
    return val


def _one(qs, k, d=""):
    v = qs.get(k, [d]); return (v[0] if v else d) or d


# ------------------------------------------------------------------ audit
def _event_group(e):
    e = (e or "?").lower()
    if e.startswith("mcp"): return "mcp"
    if e == "mirror-failed": return "failed"
    if e.startswith("mirror"): return "backup"          # second copy on a mirror drive (copies out, never touches the archive)              # an AI assistant used the archive (MCP)
    if e.startswith("view-"): return "views"          # links only, never media
    if e == "device-failed": return "failed"
    if e.startswith("device-"): return "devices"      # copies to / removals from a player, never the archive
    if e == "export-failed": return "failed"
    if e.startswith("export"): return "exported"
    if e.startswith("copied"): return "copied"
    if e in ("ripped",): return "ripped"
    if e in ("moved",): return "moved"
    if e in ("named", "track-tagged", "retagged"): return "named"
    if "fail" in e or e == "error": return "failed"
    if "delete" in e: return "deleted"
    if e.startswith("disc-") or e.startswith("lost-") or e.startswith("virtual-cd"): return "disc"
    return "other"


def _load_audit():
    rows = []
    try:
        with open(AUDIT, encoding="utf-8") as f:
            for i, l in enumerate(f):
                try: d = json.loads(l)
                except Exception: continue
                d["_i"] = i; d["_g"] = _event_group(d.get("event"))
                rows.append(d)
    except FileNotFoundError:
        pass
    rows.reverse()                      # newest first
    return rows


def api_audit(qs):
    rows = _by_mtime("audit", AUDIT, _load_audit)
    counts = {}
    for r in rows: counts[r["_g"]] = counts.get(r["_g"], 0) + 1
    g, src, q = _one(qs, "group"), _one(qs, "source"), _one(qs, "q").lower()
    out = rows
    if g: out = [r for r in out if r["_g"] == g]
    if src: out = [r for r in out if r.get("source") == src]
    if q:
        out = [r for r in out if q in (str(r.get("src_abs", "")) + " " + str(r.get("dest_abs", "")) + " " + str(r.get("source", ""))
                                       + " " + str(r.get("sha256", "")) + " " + str(r.get("error", "")) + " " + str(r.get("event", ""))).lower()]
    off, lim = int(_one(qs, "offset", "0")), min(500, int(_one(qs, "limit", "100")))
    return {"total": len(rows), "matched": len(out), "counts": counts,
            "sources": sorted({r.get("source") for r in rows if r.get("source")}),
            "rows": out[off:off + lim]}


def api_retry(_):
    """Discs that failed or are partial: the retry list."""
    if not os.path.exists(DISCS_DB): return []
    c = sqlite3.connect("file:%s?mode=ro" % DISCS_DB, uri=True, timeout=5); c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute("SELECT id, kind, state, volume, notes, log, tracks, dest, inserted FROM discs "
                                           "WHERE state IN ('error','partial','needs-makemkv') ORDER BY inserted DESC")]
    finally: c.close()


# ------------------------------------------------------------------ disc logs
HARMLESS = [  # messages that never indicate a problem; shown only on request (editable later in Rules)
    (r"^405: Option not supported by drive", "drive can't report error flags; the double read does the checking"),
]
TOOL_NOISE = re.compile(r"^(cdparanoia III|\(C\)|Report bugs|Ripping from sector|\s+to sector|outputting to|Done\.$|\s*$)")
TS = re.compile(r"^(\d\d:\d\d:\d\d)\s+(.*)$")


def classify(text):
    t = text.lower()
    if "verified" in t and "verification:" not in t: return "verified"
    if re.search(r"\bno (read )?errors?\b", t): return "verified"          # "image complete, no read errors"
    if "jumping" in t and "stuck at" in t: return "warning"                     # a scratched spot skipped for now
    if re.search(r"unreadable|failed|error|could not|stuck|timed out|verify failed", t) and "careful re-read on mismatch" not in t: return "error"
    if re.search(r"read problems|mismatch|careful read|retry|re-read|slow|busy|held by", t) and "rip mode" not in t: return "warning"
    if re.search(r"^toc:|musicbrainz|gnudb|online:|cover from|disc id|named by|track list applied", t): return "identity"
    return "step"


TRACK_RX = [  # (pattern, state)  later lines for the same track win
    (re.compile(r"^track (\d+)(?:/\d+)?:? (?:UNREADABLE|skipped)", re.I), "bad"),
    (re.compile(r"^track (\d+)(?:/\d+)?:? .*not read \(stopped\)"), "stopped"),
    (re.compile(r"^track (\d+)(?:/\d+)?:? using the copy read and verified"), "ok"),
    (re.compile(r"^track (\d+)(?:/\d+)?:? verified"), "ok"),
    (re.compile(r"^track (\d+)(?:/\d+)?:? (?:reads DIFFER|fast read failed)"), "rereading"),
    (re.compile(r"^track (\d+)/\d+: fast read"), "reading"),
]


def track_states(lines, n_tracks, finished=False):
    """Per-track state from the rip log: ok · careful-ok (verified by a careful re-read) · bad · reading · rereading · stopped · todo.
    A careful re-read that succeeds isn't logged on its own line: the next track simply starts."""
    st, careful = {}, set()
    def settle():
        for k, v in st.items():
            if v == "rereading": st[k] = "careful-ok"
    for x in lines:
        if not x.get("t"): continue
        t = x["text"].strip()
        for rx, state in TRACK_RX:
            m = rx.match(t)
            if not m: continue
            n = int(m.group(1))
            if state == "reading" or (state == "ok" and "using the copy" in t): settle()
            if state == "rereading": careful.add(n)
            st[n] = "careful-ok" if state == "ok" and n in careful else state
            if state in ("bad", "ok", "stopped"): careful.discard(n)
            break
    if finished: settle()
    n_tracks = max([n_tracks or 0] + list(st))
    return [{"n": i, "state": st.get(i, "todo")} for i in range(1, n_tracks + 1)]

def api_disclog(qs):
    did = _one(qs, "id")
    if not re.match(r"^(CD|DVD)-\d{4}$", did): raise ValueError("bad disc id")
    path = os.path.join(SYSTEM, "discs", did, "rip.log")
    try: raw = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except FileNotFoundError: raw = []
    lines, harmless_n, tool_n = [], {}, 0
    for l in raw:
        m = TS.match(l)
        if m:
            lines.append({"t": m.group(1), "text": m.group(2), "kind": classify(m.group(2))}); continue
        hm = next((h for h in HARMLESS if re.search(h[0], l.strip())), None)
        if hm:
            harmless_n[hm[1]] = harmless_n.get(hm[1], 0) + 1
            lines.append({"t": "", "text": l.strip(), "kind": "harmless"}); continue
        if TOOL_NOISE.match(l):
            if l.strip(): tool_n += 1
            continue
        tool_n += 1
        lines.append({"t": "", "text": l.rstrip(), "kind": "tool"})
    disc = {}
    if os.path.exists(DISCS_DB):
        c = sqlite3.connect("file:%s?mode=ro" % DISCS_DB, uri=True, timeout=5); c.row_factory = sqlite3.Row
        r = c.execute("SELECT * FROM discs WHERE id=?", (did,)).fetchone(); c.close()
        disc = dict(r) if r else {}
    kinds = {}
    for x in lines: kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
    times = [x["t"] for x in lines if x["t"]]
    verified = [x for x in lines if x["kind"] == "verified"]
    errors = [x for x in lines if x["kind"] == "error"]
    warns = [x for x in lines if x["kind"] == "warning"]
    ident = [x["text"] for x in lines if x["kind"] == "identity"]
    hl = []
    if disc.get("tracks"):
        hl.append({"tone": "ok" if len(verified) >= disc["tracks"] else "warn",
                   "text": "%d of %d tracks verified (two identical reads or careful read)" % (len(verified), disc["tracks"])})
    for e in errors[:4]: hl.append({"tone": "bad", "text": e["text"]})
    for w in warns[:3]: hl.append({"tone": "warn", "text": w["text"]})
    if ident: hl.append({"tone": "act", "text": ident[1] if len(ident) > 1 else ident[0]})
    if not errors and not warns: hl.append({"tone": "ok", "text": "No warnings that need attention."})
    verdict = "bad" if errors else "warn" if warns or disc.get("state") in ("partial", "review") else "ok"
    img = imaging_progress(did) if (disc.get("kind") or "audio-cd") != "audio-cd" else None
    return {"disc": disc, "tracks": track_states(lines, disc.get("tracks"), disc.get("state") not in (None, "working")) if (disc.get("kind") or "audio-cd") == "audio-cd" else [], "lines": lines, "counts": kinds, "harmless": harmless_n, "tool_lines": tool_n,
            "start": times[0] if times else "", "end": times[-1] if times else "", "verdict": verdict, "highlights": hl, "imaging": img}


IMAGES = os.path.join(ARCHIVE, "_Disc Images")
_img_rate = {}     # map path -> [(time, rescued bytes)] for the reading speed
_img_seen = {}     # map path -> (rescued bytes, time it last grew)
MAP_PHASE = {"?": "Copying", "*": "Trimming bad areas", "/": "Scraping bad areas", "-": "Retrying bad sectors", "F": "Filling", "G": "Generating", "+": "Finished"}


def imaging_progress(did):
    """Read ddrescue's map file: how much of a data disc is copied, how much is unreadable, and whether it's moving."""
    import time
    try:
        maps = [f for f in os.listdir(IMAGES) if f.startswith(did) and f.endswith(".map")]
    except OSError:
        return None
    if not maps: return None
    mp = os.path.join(IMAGES, sorted(maps)[-1])
    try:
        txt = open(mp, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    size = 0
    m = re.search(r"-s (\d+)", txt)
    if m: size = int(m.group(1))
    st = {"+": 0, "?": 0, "*": 0, "/": 0, "-": 0}
    areas, pos, phase, bad_areas = [], 0, "?", 0
    lines = [l for l in txt.splitlines() if l and not l.startswith("#")]
    if lines:
        h = lines[0].split()
        if len(h) >= 2: pos = int(h[0], 16); phase = h[1]
    for l in lines[1:]:
        p = l.split()
        if len(p) < 3: continue
        a, n, s = int(p[0], 16), int(p[1], 16), p[2]
        if size: n = max(0, min(n, size - a))          # the last line runs to "end of device"
        st[s] = st.get(s, 0) + n
        if s in "-/*" and n: bad_areas += 1
    total = size or sum(st.values()) or 1
    now = time.time()
    mtime = os.path.getmtime(mp)
    # ddrescue saves its map only every so often; the image file itself changes with every read, so it shows "moving" best
    img = [os.path.join(IMAGES, mp[len(IMAGES) + 1:-4] + e) for e in (".iso", ".bin")]
    img = [f for f in img if os.path.exists(f)]
    last = max([mtime] + [os.path.getmtime(f) for f in img])
    if img and phase == "?" and pos and st["?"]:          # first forward pass: everything before the read position is done
        live = os.path.getsize(img[0])
        if live > st["+"] and live <= total if size else False: st["+"] = min(live, total) - st.get("-", 0) - st.get("/", 0) - st.get("*", 0); st["?"] = max(0, total - st["+"] - st.get("-", 0) - st.get("/", 0) - st.get("*", 0))
    seen = (0, last)
    # speed: compare with what we saw a while ago (kept per map; reset when it shrinks, e.g. a new pass)
    rate = eta = None
    hist = _img_rate.setdefault(mp, [])
    if not hist or st["+"] < hist[-1][1]: hist.clear()
    if not hist or now - hist[-1][0] >= 4: hist.append((now, st["+"]))
    del hist[:-20]
    old = next((h for h in hist if now - h[0] <= 90), None)
    if old and now - old[0] >= 6 and st["+"] > old[1]:
        rate = (st["+"] - old[1]) / (now - old[0])
        left = st["?"]
        if rate > 0 and left: eta = int(left / rate)
    m2 = re.search(r"# Start time:\s+(\S+ \S+)", txt)
    started = m2.group(1) if m2 else ""
    return {"map": os.path.basename(mp), "size": total, "rescued": st["+"], "untried": st["?"], "bad": st.get("-", 0) + st.get("/", 0) + st.get("*", 0),
            "bad_areas": bad_areas, "pos": pos, "phase": MAP_PHASE.get(phase, phase), "pct": round(100.0 * st["+"] / total, 1),
            "stalled_s": int(now - seen[1]), "map_age_s": int(now - mtime), "started": started,
            "rate": int(rate) if rate else None, "eta_s": eta}


# ------------------------------------------------------------------ library
MUSIC = os.path.join(ARCHIVE, ruleset.folder("music"))      # top folders are fixed while the app runs (ruleset.TOP_LOCKED)
COVER_NAMES = ("cover.jpg", "cover.png", "folder.jpg", "Folder.jpg", "front.jpg", "Front.jpg", "Artwork/Front.jpg")


AUDIO_EXTS = (".flac", ".mp3", ".m4a", ".ogg", ".wav", ".aiff", ".alac", ".opus", ".aac")


def _album_list():
    out = []
    for shelf in ruleset.shelf_names():
        base = os.path.join(MUSIC, shelf)
        if not os.path.isdir(base): continue
        for artist in sorted(os.listdir(base)):
            ap = os.path.join(base, artist)
            if artist.startswith(".") or not os.path.isdir(ap): continue
            todo = []
            for alb in sorted(os.listdir(ap)):
                p = os.path.join(ap, alb)
                if alb.startswith(".") or not os.path.isdir(p): continue
                todo.append((alb, p))
                # folders inside an album folder (a data disc's mp3 folders: CD-0029/anime) are albums of their own
                for dp, dns, fns in os.walk(p):
                    dns[:] = sorted(d for d in dns if not d.startswith("."))
                    if dp != p and dp.count(os.sep) - p.count(os.sep) <= 3 and any(f.lower().endswith(AUDIO_EXTS) for f in fns):
                        todo.append((alb + " / " + " / ".join(os.path.relpath(dp, p).split(os.sep)), dp))
            for alb, p in todo:
                files = os.listdir(p)
                tracks = sum(1 for f in files if f.lower().endswith(AUDIO_EXTS))
                if not tracks and any(t[1].startswith(p + os.sep) for t in todo): continue    # only holds sub-albums
                head, _, rest = alb.partition(" / ")            # a sub-album inside an album folder keeps its parent's year
                year, title, tag = ruleset.parse_album_folder(head)
                if rest: title, tag = title + " / " + rest, ""
                cover = next((c for c in COVER_NAMES if os.path.exists(os.path.join(p, c))), "")
                out.append({"shelf": shelf, "shelf_key": ruleset.shelf_key(shelf), "artist": artist, "album": title, "year": year, "tag": tag, "tracks": tracks,
                            "path": os.path.relpath(p, ARCHIVE), "cover": os.path.join(os.path.relpath(p, ARCHIVE), cover) if cover else "",
                            "added": os.path.getmtime(p)})
    return out


def _count(folder):
    n = b = 0
    for root, dirs, files in os.walk(os.path.join(ARCHIVE, folder)):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            if f.startswith("."): continue
            n += 1
            try: b += os.path.getsize(os.path.join(root, f))
            except OSError: pass
    return {"files": n, "bytes": b}


def _music_sig():
    """Fingerprint of Music/ down to album folders. A new album or renamed track changes its folder's time,
    which the top-level folder alone never shows (that's why new rips could be missing until something else changed)."""
    sig = [tuple(ruleset.shelf_names())]
    for shelf in ruleset.shelf_names():
        base = os.path.join(MUSIC, shelf)
        try: sig.append(os.path.getmtime(base))
        except OSError: continue
        for a in os.listdir(base):
            ap = os.path.join(base, a)
            if not os.path.isdir(ap): continue
            sig.append(os.path.getmtime(ap))
            try:
                for b in os.listdir(ap):
                    bp = os.path.join(ap, b)
                    if os.path.isdir(bp):
                        sig.append(os.path.getmtime(bp))
                        for c in os.listdir(bp):              # one level more: sub-albums (CD-0029/anime)
                            cp = os.path.join(bp, c)
                            if os.path.isdir(cp): sig.append(os.path.getmtime(cp))
            except OSError: pass
    return hash(tuple(sig))


def library_forget():
    with _lock:
        for k in ("albums", "others"): _memo.pop(k, None)


def api_library(_):
    sig = _music_sig()
    with _lock:
        hit = _memo.get("albums")
    if hit and hit[0] == sig:
        albums = hit[1]
    else:
        albums = _album_list()
        with _lock: _memo["albums"] = (sig, albums)
    rebuy = {(r["artist"], r["album"]) for r in _rebuy_rows() if r.get("rebuy_candidate") == "yes"}
    favs = {}
    try:
        import rodb
        for folder, n in rodb.tuples(INDEX_DB, "SELECT i.folder, COUNT(*) FROM favorites f JOIN items i ON i.path=f.path GROUP BY i.folder", (), 5): favs[folder] = n
    except Exception: pass
    try:
        import albums as _albums; comp = _albums.counts(); burnt = _albums.burned_albums()
    except Exception: comp, burnt = {}, {}
    for a in albums:
        a["rebuy"] = (a["artist"], a["album"]) in rebuy; a["favs"] = favs.get(a["path"], 0)
        if burnt.get(a["path"]): a["burned"] = True
        h = comp.get(a["path"])
        if h: a["have"], a["of"] = h
    P, V, N = ruleset.folder("photos"), ruleset.folder("videos"), ruleset.folder("nsfw")
    others = _by_mtime("others", ARCHIVE, lambda: {k: _count(k) for k in (P, V, N)})
    return {"albums": albums, "photos": others[P], "videos": others[V], "nsfw": dict(others[N], path=os.path.join(ARCHIVE, N))}


def cover_file(qs):
    """Path of an album cover inside Music/ (never NSFW, never outside the archive)."""
    rel = _one(qs, "path")
    full = os.path.realpath(os.path.join(ARCHIVE, rel))
    if not full.startswith(os.path.realpath(MUSIC) + os.sep) or not full.lower().endswith((".jpg", ".jpeg", ".png")):
        raise ValueError("not an album cover")
    return full


# ------------------------------------------------------------------ re-buy report
REBUY_CSV = os.path.join(SYSTEM, "reports", "music-quality.csv")


INDEX_DB = os.path.join(SYSTEM, "index.db")
LOW_KBPS, GOOD_KBPS = 192, 256       # under 192 kbps average: re-buy · 192-255: worth upgrading · 256+: good


def _low():
    """The low-bitrate cut-off from your ruleset (Rules page); 192 kbps unless you changed it."""
    try: return ruleset.active()["low_kbps"]
    except Exception: return LOW_KBPS


def _rebuy_rows():
    """Every music album in the archive with its quality, straight from the live search index
    (the old CSV report was written once at import time and missed albums and later imports)."""
    def load():
        try:
            import rodb
            q = rodb.tuples(INDEX_DB, """SELECT folder, MAX(artist), MAX(album), MAX(year), GROUP_CONCAT(DISTINCT ext), COUNT(*),
                                    AVG(kbps), MIN(kbps), MAX(kbps), MAX(bits), MAX(quality='hires'), MIN(quality IN ('hires','lossless')), MAX(nsfw)
                             FROM items WHERE type='music' GROUP BY folder""", (), 10)
        except Exception:
            q = None
        if q is None:
            try:
                with open(REBUY_CSV, newline="", encoding="utf-8") as f: return list(csv.DictReader(f))
            except FileNotFoundError: return []
        src = {}
        try:
            with open(REBUY_CSV, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f): src[r["archive_folder"]] = r.get("source", "")
        except FileNotFoundError: pass
        rows = []
        for folder, artist, album, year, exts, n, avg, mn, mx, bits, hires, lossless, nsfw in q:
            if nsfw: continue                              # private music stays out of shopping lists
            exts = (exts or "").lower()
            if lossless:
                tier, cand = ("hi-res" if hires else "lossless"), "no"
            else:
                a = round(avg or 0)
                tier = "low" if a < _low() or (mn or 999) < 128 else "ok" if a < GOOD_KBPS else "good"
                cand = {"low": "yes", "ok": "upgrade"}.get(tier, "no")
            rows.append({"tier": tier, "rebuy_candidate": cand, "artist": artist or "", "album": album or os.path.basename(folder),
                         "year": year or "", "codec": exts.upper().replace(",", "/"), "kbps_avg": str(round(avg)) if avg and not lossless else "",
                         "kbps_min": str(mn) if mn and not lossless else "", "kbps_max": str(mx) if mx and not lossless else "",
                         "vbr": "yes" if mn and mx and mn != mx and not lossless else "", "tracks": str(n), "lossless_copy_in_archive": "",
                         "source": src.get(folder, ""), "archive_folder": folder})
        order = {"low": 0, "ok": 1, "good": 2, "lossless": 3, "hi-res": 4}
        rows.sort(key=lambda r: (order.get(r["tier"], 9), int(r["kbps_avg"] or 9999), r["artist"].lower(), r["album"].lower()))
        return rows
    return _by_mtime("rebuy", INDEX_DB, load)


def api_rebuy(_):
    rows = _rebuy_rows()
    tiers = {}
    for r in rows: tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    return {"tiers": tiers, "rows": rows, "file": "live from the archive index", "low_kbps": _low(), "good_kbps": GOOD_KBPS}


# ------------------------------------------------------------------ rules (current behaviour, read-only)
GUARDRAILS = ["Never delete or move source files", "Always copy, then verify sha256", "Every action is audit-logged",
              "Nothing is deleted without a policy you set + a verified copy"]
RULES = [
    ("Already in archive", "same sha256 as a file already archived", "mark duplicate, don't copy", ""),
    ("System & torrent junk", ".DS_Store, Thumbs.db, desktop.ini, ._ files, padding files", "skip", ""),
    ("Not media", "documents and other files (out of scope for now)", "skip", ""),
    ("NSFW", "source's NSFW folders, or a disc flagged NSFW", "→ NSFW/ · special handling", "special"),
    ("Own CD rip", "ripped by the disc station", "→ Music/CD/Artist/Year - Album", ""),
    ("Own vinyl or tape recording", "recorded with Bring in › Recorder", "→ Music/Analog/Artist/Year - Album [Vinyl 24-48]", ""),
    ("Lossless audio", "FLAC / ALAC / WAV / AIFF, not an own rip", "→ Music/Hi-Res/Artist/Year - Album [bits-kHz]", ""),
    ("Lossy audio", "MP3 / AAC / OGG", "→ Music/MP3/Artist/Year - Album [MP3 bitrate] · under 192 kbps → re-buy report", ""),
    ("Photos", "JPEG / HEIC / RAW / PNG photos", "→ Photos/Year/Year-Month-Day (capture date)", ""),
    ("Home videos", "MOV / MP4 / AVI from phones and cameras", "→ Videos/Home/Year/Year-Month-Day", ""),
    ("Data disc", "CD-ROM / DVD-ROM", "→ disc image (ISO) + a plan to review", ""),
    ("Video DVD", "DVD-Video", "→ main feature MKV + extras · keep disc image", ""),
]


def api_rules(_):
    try: s = json.load(open(SETTINGS))
    except Exception: s = {}
    rs = ruleset.state(); r = rs["rules"]
    alb = r["music_album"].replace("{", "").replace("}", "").replace("album", "Album").replace("year", "Year").replace("quality", "[quality]").replace("artist", "Artist")
    ph, vi = (x.replace("{yyyy}", "YYYY").replace("{mm}", "MM").replace("{dd}", "DD") for x in (r["photos"], r["videos"]))
    off = lambda k, t: t if r["on"][k] else "skip (turned off in your ruleset)"
    F = lambda k: ruleset.folder(k, r)
    rows = [
        ("Already in archive", "same sha256 as a file already archived", "mark duplicate, don't copy", "", None),
        ("System & torrent junk", ".DS_Store, Thumbs.db, desktop.ini, ._ files, padding files", "skip", "", None),
        ("NSFW", "source's NSFW folders, or a disc flagged NSFW", "→ %s/ · special handling" % F("nsfw"), "special", None),
        ("Own CD rip", "ripped by the disc station", "→ %s/Artist/" % F("cd") + alb, "", ["music_album"]),
        ("Own vinyl or tape recording", "recorded with Bring in › Recorder", "→ %s/Artist/" % F("analog") + alb.replace("[quality]", "[Vinyl 24-48]"), "", ["music_album"]),
        ("Lossless audio", "FLAC / ALAC / WAV / AIFF, not an own rip", off("lossless", "→ %s/Artist/" % F("hires") + alb), "", ["on.lossless", "music_album"]),
        ("Lossy audio", "MP3 / AAC / OGG", off("lossy", "→ %s/Artist/" % F("lossy") + alb + " · under %d kbps → re-buy report" % r["low_kbps"]), "", ["on.lossy", "music_album", "low_kbps"]),
        ("Studio recordings", "added to the library from the Studio plugin", "→ %s/Artist/" % F("recordings") + alb.replace(" [quality]", ""), "", None),
        ("DJ mixes", "added to the library from the DJ plugin", "→ %s/Artist/" % F("mixes") + alb.replace(" [quality]", ""), "", None),
        ("Shelves and folders", "what each music shelf's folder is called, and its name in the app", " · ".join("%s → %s" % (x["label"], x["folder"]) for x in ruleset.layout(r)["shelves"]), "", ["folders"]),
        ("Album extras", "cover art, rip logs, cue sheets next to an album", "→ with the album" if r["sidecars"] else "skip", "", ["sidecars"]),
        ("Photos", "JPEG / HEIC / RAW / PNG photos", off("photos", "→ %s/" % F("photos") + ph + " (capture date)"), "", ["on.photos", "photos"]),
        ("Home videos", "MOV / MP4 / AVI from phones and cameras", off("videos", "→ %s/" % F("home_videos") + vi), "", ["on.videos", "videos"]),
        ("Other files", "documents and anything else", "→ %s/<source>/…" % F("documents") if r["not_media"] == "copy" else "skip (left in the source)", "", ["not_media"]),
        ("Data disc", "CD-ROM / DVD-ROM", "→ disc image (ISO) + a plan to review", "", None),
        ("Video DVD", "DVD-Video", "→ main feature MKV + extras · keep disc image", "", None),
    ]
    return {"guardrails": GUARDRAILS, "ruleset": rs, "layout": ruleset.layout(r), "album_examples": ruleset.ALBUM_EXAMPLES, "date_examples": ruleset.DATE_EXAMPLES,
            "rules": [{"n": i + 1, "name": a, "when": b, "then": c, "tag": d, "edit": e} for i, (a, b, c, d, e) in enumerate(rows)],
            "special": {"keep_out_of_media_servers": True, "own_folder": True,
                        "drop_dvd_image_after_verify": s.get("delete_image_nsfw", True) is not False,
                        "hide_names_in_app": None, "leave_out_of_cloud": False},
            "harmless": [{"pattern": p, "why": w} for p, w in HARMLESS],
            "editable": True}

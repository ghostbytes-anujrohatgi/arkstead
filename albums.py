"""Complete your albums, and stacks of the same song.

Ghost songs: when an album folder is known to be a real album (a named disc, or songs Identify placed on an album),
its full track list is looked up on MusicBrainz and kept in _system/albums-complete.json. Tracks the folder doesn't
have are "ghost songs": shown greyed in the album, and listed in Library > Complete your albums. When a disc's own
track list says a track exists but it couldn't be read, that track is a ghost too, even without MusicBrainz.

Stacks: copies of one song (same artist and title, lengths within a few seconds) found anywhere in the archive.
Only the best copy plays (true lossless first, then the highest bitrate); the others can still be picked. A lossless
file whose sound stops dead above ~16 kHz was most likely made from an MP3 (a CD burned from MP3s, then ripped), so it
ranks like a good MP3, not like real lossless.

Only names and track lists are sent to MusicBrainz. Nothing here moves, changes or deletes music.
"""
import cmath, datetime as dt, json, math, os, re, sqlite3, struct, subprocess, threading, time

from paths import SYSTEM, ARCHIVE
import lost, onlinelookup

STORE = os.path.join(SYSTEM, "albums-complete.json")
BURNED = os.path.join(SYSTEM, "status", "burned-check.json")
IDX = os.path.join(SYSTEM, "index.db")
FFMPEG = "/opt/homebrew/bin/ffmpeg"
LOSSLESS = {"flac", "alac", "wav", "aiff", "aif", "ape", "wv"}
_lock = threading.Lock()
job = {"state": "idle"}


# ---------- store ----------
def _load():
    try:
        with open(STORE) as f: return json.load(f)
    except Exception:
        return {"albums": {}, "removed": []}


def _save(d):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STORE)


def _db():
    c = sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=10); c.row_factory = sqlite3.Row
    return c


def have_in(folder):
    c = _db()
    rows = [dict(r) for r in c.execute("SELECT path, name, title, track, duration FROM items WHERE type='music' AND folder=? ORDER BY track, path", (folder,))]
    c.close()
    for r in rows:
        if not r["track"]:
            m = re.match(r"^(\d{1,3})\s*-", r["name"] or "")
            r["track"] = int(m.group(1)) if m else None
    return rows


def _match(rel_tracks, have):
    """{release track n: archive path} by title, then by track number when the lengths agree."""
    got, used = {}, set()
    byt = {}
    for h in have: byt.setdefault(lost.norm(h["title"] or h["name"]), []).append(h)
    for t in rel_tracks:
        for h in byt.get(lost.norm(t["title"]), []):
            if h["path"] not in used: got[t["n"]] = h["path"]; used.add(h["path"]); break
    for t in rel_tracks:
        if t["n"] in got: continue
        for h in have:
            if h["path"] in used or h["track"] != t["n"]: continue
            if t.get("secs") and h["duration"] and abs(t["secs"] - h["duration"]) > 6: continue
            got[t["n"]] = h["path"]; used.add(h["path"]); break
    return got


def link(folder, artist, album, release=None, n_hint=0, source="owner", fallback=None):
    """Look up the album's full track list and remember it for this folder. Returns the folder's status.
    `fallback` (a track list the disc itself gave) is used when MusicBrainz has nothing that fits."""
    folder = folder.strip("/")
    have = have_in(folder)
    try:
        # n_hint only when the disc says how many tracks it has: a folder with 1 song of an album must not pick a single
        meds = onlinelookup._mb_release(release) if release else onlinelookup.mb_search(artist, album, n_hint)
        if not meds and not release:                     # MusicBrainz often answers "busy": one more try after a pause
            time.sleep(4); meds = onlinelookup.mb_search(artist, album, n_hint)
    except Exception:
        meds = []
    best, fit = None, -1
    for m in meds or []:
        if not n_hint and len(m["tracks"]) < max(4, len(have)) and len(meds) > 1: continue     # singles and EPs: not "the album"
        f = len(_match(m["tracks"], have))
        if f > fit or (f == fit and n_hint and best and abs(len(m["tracks"]) - n_hint) < abs(len(best["tracks"]) - n_hint)): best, fit = m, f
    if best and (fit >= max(1, min(len(have), 2) // 2) or not have):
        rec = {"artist": best["artist"] or artist, "album": best["title"] or album, "year": (best.get("date") or "")[:4],
               "release": best.get("mbid"), "disc": best.get("disc"), "via": "musicbrainz",
               "tracks": [{"n": t["n"], "title": t["title"], "artist": t["artist"], "secs": t["secs"]} for t in best["tracks"]]}
    elif fallback:
        rec = {"artist": artist, "album": album, "year": "", "release": None, "via": "disc", "tracks": fallback}
    else:
        raise ValueError("MusicBrainz has no track list that fits %s — %s" % (artist, album))
    rec.update(source=source, linked=dt.datetime.now().isoformat(timespec="seconds"))
    with _lock:
        d = _load(); d["albums"][folder] = rec; _save(d)
    return status(folder)


def unlink(folder):
    with _lock:
        d = _load(); r = d["albums"].pop(folder.strip("/"), None)
        if r: d.setdefault("removed", []).append(dict(r, folder=folder, removed=dt.datetime.now().isoformat(timespec="seconds"))); _save(d)
    return {"ok": True}


def moved(old, new):
    """An album folder was renamed or moved: keep its track list."""
    with _lock:
        d = _load(); r = d["albums"].pop(old.strip("/"), None)
        if r: d["albums"][new.strip("/")] = r; _save(d)


def status(folder, rec=None, deep=True):
    folder = folder.strip("/")
    rec = rec or _load()["albums"].get(folder)
    if not rec: return None
    have = have_in(folder)
    got = _match(rec["tracks"], have)
    ghosts = []
    for t in rec["tracks"]:
        if t["n"] in got: continue
        g = dict(t)
        st = (rec.get("store") or {}).get(str(t["n"]))
        if st: g["store"] = st
        if deep:
            el = [h for h in lost.in_archive({"title": t["title"], "artist": t.get("artist") or rec["artist"]}) if not h["path"].startswith(folder + "/")]
            g["elsewhere"] = el[:2]
        ghosts.append(g)
    return {"folder": folder, "artist": rec["artist"], "album": rec["album"], "year": rec.get("year"), "via": rec.get("via"),
            "release": rec.get("release"), "store_checked": rec.get("store_checked"), "total": len(rec["tracks"]), "have": len(got), "ghosts": ghosts,
            "tracks": [dict(t, path=got.get(t["n"])) for t in rec["tracks"]]}


def store_check(folder):
    """Ghost songs on Apple Music / iTunes (Apple's free search; only song, artist and album names are sent)."""
    folder = folder.strip("/")
    s = status(folder, deep=False)
    if not s: raise ValueError("this album has no track list yet")
    country = lost._load().get("settings", {}).get("country", "US")
    found = {}
    for g in s["ghosts"]:
        try: found[str(g["n"])] = lost.apple({"title": g["title"], "artist": g.get("artist") or s["artist"], "from_album": s["album"], "secs": g.get("secs")}, country)
        except Exception: found[str(g["n"])] = None
    with _lock:
        d = _load(); r = d["albums"].get(folder)
        if r: r["store"] = dict(r.get("store") or {}, **found); r["store_checked"] = dt.datetime.now().isoformat(timespec="seconds"); _save(d)
    return status(folder)


def counts():
    """{folder: (have, total)} for every album with a track list (quick: no look-ups)."""
    out = {}
    for f, rec in _load()["albums"].items():
        try:
            s = status(f, rec, deep=False)
            if s: out[f] = (s["have"], s["total"])
        except Exception: pass
    return out


def incomplete():
    out = []
    for f, rec in _load()["albums"].items():
        if not os.path.isdir(os.path.join(ARCHIVE, f)): continue
        s = status(f, rec)
        if s and s["ghosts"]: out.append(s)
    out.sort(key=lambda s: (s["total"] - s["have"], s["artist"].lower()))
    return out


def link_many(items, source="auto"):
    """Background: look up several album folders one after another (MusicBrainz allows about one request a second)."""
    if job.get("state") == "running": return dict(job)
    known = _load()["albums"]
    items = [x for x in items if x["folder"].strip("/") not in known]
    if not items: return dict(job)
    job.clear(); job.update(state="running", done=0, total=len(items), found=0, missed=[], started=time.time())

    def run():
        for x in items:
            try:
                link(x["folder"], x["artist"], x["album"], x.get("release"), x.get("n", 0), source=source, fallback=x.get("fallback"))
                job["found"] += 1
            except Exception as e:
                job["missed"].append({"folder": x["folder"], "error": str(e)[:160]})
            job["done"] += 1
        job.update(state="done", finished=time.time())
    threading.Thread(target=run, daemon=True).start()
    return dict(job)


# ---------- stacks ----------
_sq = lambda s: re.sub(r"[^a-z0-9]", "", lost.norm(s)) if re.search(r"[A-Za-z0-9]", s or "") else re.sub(r"\s+", "", (s or "").lower())
_stk = {"m": None, "v": None}


def _burned_cache():
    try:
        with open(BURNED) as f: return json.load(f)
    except Exception: return {}


def _fft(a):
    n = len(a)
    if n == 1: return a
    ev, od = _fft(a[0::2]), _fft(a[1::2])
    t = [cmath.exp(-2j * math.pi * k / n) * od[k] for k in range(n // 2)]
    return [ev[k] + t[k] for k in range(n // 2)] + [ev[k] - t[k] for k in range(n // 2)]


def cliff(path, frames=24, N=4096):
    """(drop in dB, at Hz): the steepest fall in the averaged spectrum between 11 and 20.6 kHz. An MP3 is cut off by a
    brick-wall filter (25+ dB within a few hundred Hz); real recordings roll off gently (under ~10 dB)."""
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", "40", "-t", "60", "-i", os.path.join(ARCHIVE, path), "-ac", "1", "-ar", "44100",
                          "-f", "s16le", "-"], capture_output=True, timeout=120).stdout
    x = struct.unpack("<%dh" % (len(raw) // 2), raw[: len(raw) // 2 * 2])
    if len(x) < N * 4: return None
    step = max(N, (len(x) - N) // frames)
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / (N - 1)) for i in range(N)]
    P, k = [0.0] * (N // 2), 0
    for st in range(0, len(x) - N, step):
        f = _fft([x[st + i] * win[i] for i in range(N)])
        for i in range(N // 2): P[i] += abs(f[i]) ** 2
        k += 1
    db = [10 * math.log10(p / k + 1e-9) for p in P]
    hz = 44100 / N
    band = lambda lo, hi: sum(db[int(lo / hz):int(hi / hz)]) / max(1, int(hi / hz) - int(lo / hz))
    return max(((band(f - 600, f - 100) - band(f + 100, f + 600), f) for f in range(11000, 20600, 100)), key=lambda t: t[0])


def burned(path, size, cache):
    """True when a lossless file shows an MP3's brick-wall cut-off: it was most likely made from an MP3."""
    k = "v2|%s|%s" % (path, size)
    if k not in cache:
        c = cliff(path)
        cache[k] = None if c is None else c[0] >= 18
    return cache[k]


def check_album(folder, cache):
    """A CD rip burned from MP3s: two of three sampled tracks show the cut-off. None when it can't tell."""
    c = _db()
    rows = [dict(r) for r in c.execute("SELECT path, size FROM items WHERE type='music' AND folder=? AND duration > 60 ORDER BY path", (folder,))]
    c.close()
    if not rows: return None
    pick = {rows[min(1, len(rows) - 1)]["path"]: rows[min(1, len(rows) - 1)], rows[len(rows) // 2]["path"]: rows[len(rows) // 2], rows[-2 if len(rows) > 2 else -1]["path"]: rows[-2 if len(rows) > 2 else -1]}
    got = [burned(r["path"], r["size"], cache) for r in pick.values()]
    got = [g for g in got if g is not None]
    if not got: return None
    return sum(got) * 2 > len(got) if len(got) > 1 else got[0]


def _save_burned(cache):
    try:
        tmp = BURNED + ".tmp"
        with open(tmp, "w") as f: json.dump(cache, f)
        os.replace(tmp, BURNED)
    except OSError: pass


def burned_albums():
    """{folder: True/False} for CD rips already checked (quick: from the cache)."""
    return {k[7:]: v for k, v in _burned_cache().items() if k.startswith("album2|") and v is not None}


def scan_cd_rips():
    """Background: check every CD rip once for an MP3 cut-off (about two seconds per album)."""
    cache = _burned_cache(); c = _db()
    folders = [r[0] for r in c.execute("SELECT DISTINCT folder FROM items WHERE type='music' AND shelf='CD' AND (ext='flac' OR codec IN ('flac','alac'))")]
    c.close()
    n = 0
    for f in folders:
        if "album2|" + f in cache: continue
        try: cache["album2|" + f] = check_album(f, cache)
        except Exception: cache["album2|" + f] = None
        n += 1
        if n % 5 == 0: _save_burned(cache)
    _save_burned(cache)
    return n


def quality(r, is_burned=False):
    ext = (r.get("ext") or "").lower(); codec = (r.get("codec") or "").lower()
    if (ext in LOSSLESS or codec in LOSSLESS or codec.startswith("pcm")) and not is_burned:
        return 10000 + (r.get("bits") or 16) * 10 + (r.get("rate") or 44100) / 1000
    if is_burned: return 300
    return r.get("kbps") or 128


def label(r, is_burned=False):
    ext = (r.get("ext") or r.get("codec") or "").upper()
    if quality(r) >= 10000:
        s = "%s %s/%s" % (ext, r.get("bits") or 16, ("%.1f" % ((r.get("rate") or 44100) / 1000)).rstrip("0").rstrip("."))
        return s + (" · sounds like it came from an MP3" if is_burned else "")
    return "%s %s kbps" % (ext, r.get("kbps") or "?")


def stacks():
    """{path: stack} for every song with more than one copy. A stack: {"n", "best", "copies": [...] best first}."""
    try: m = os.path.getmtime(IDX)
    except OSError: return {}
    if _stk["m"] == m: return _stk["v"]
    c = _db()
    rows = [dict(r) for r in c.execute("SELECT path, folder, ext, codec, bits, rate, kbps, size, duration, artist, title, album "
                                       "FROM items WHERE type='music' AND nsfw=0 AND title IS NOT NULL AND duration > 20")]
    c.close()
    groups = {}
    for r in rows:
        a, t = _sq(r["artist"]), _sq(r["title"])
        if len(t) < 2 or not a or a in ("unknown", "unknownartist"): continue
        groups.setdefault((a, t), []).append(r)
    cache = _burned_cache(); dirty = False; out = {}
    for g in groups.values():
        if len(g) < 2: continue
        g.sort(key=lambda r: r["duration"])
        clusters = [[g[0]]]
        for r in g[1:]:
            if r["duration"] - clusters[-1][-1]["duration"] <= 4: clusters[-1].append(r)
            else: clusters.append([r])
        for cl in clusters:
            if len(cl) < 2: continue
            ll = [r for r in cl if quality(r) >= 10000]
            for r in cl:
                b = False
                if r in ll and len(cl) > 1:
                    k = "v2|%s|%s" % (r["path"], r["size"])
                    if k not in cache: dirty = True
                    try: b = bool(burned(r["path"], r["size"], cache))
                    except Exception: b = False
                r["_b"] = b
            cl.sort(key=lambda r: (-quality(r, r["_b"]), r["path"]))
            st = {"n": len(cl), "best": cl[0]["path"],
                  "copies": [{"path": r["path"], "folder": r["folder"], "album": r["album"], "label": label(r, r["_b"]),
                              "burned": r["_b"], "duration": r["duration"]} for r in cl]}
            for r in cl: out[r["path"]] = st
    if dirty:
        try:
            tmp = BURNED + ".tmp"
            with open(tmp, "w") as f: json.dump(cache, f)
            os.replace(tmp, BURNED)
        except OSError: pass
    _stk.update(m=m, v=out)
    return out

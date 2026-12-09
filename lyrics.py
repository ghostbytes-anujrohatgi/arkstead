"""Synced lyrics: fetched from LRCLIB (free, no key) and kept as an .lrc file next to each song.

- Only the song's artist, title, album and length are sent to LRCLIB. Nothing about you.
- Lyrics live in the archive as <song>.lrc, the format players like the Echo Nano read. Devices get them with the song.
- An existing .lrc is never overwritten by a lookup. Saving an edit or removing lyrics puts the old file in
  Arkstead's Trash for 30 days first, so nothing is lost.
- Private (NSFW) songs are never looked up.
"""
import datetime as dt, json, os, re, threading, time, urllib.parse, urllib.request, urllib.error

from paths import SYSTEM, ARCHIVE

API = "https://lrclib.net/api"
UA = "Arkstead/1.0 ( personal media archive )"
STATE = os.path.join(SYSTEM, "lyrics.json")
AUDIO = {"mp3", "flac", "m4a", "aac", "alac", "wav", "aiff", "aif", "ogg", "opus", "wma", "ape", "wv", "dsf", "dff"}
_lock = threading.RLock()
JOB = {"running": False, "stop": False, "done": 0, "total": 0, "found": 0, "synced": 0, "plain": 0,
       "instrumental": 0, "none": 0, "errors": 0, "started": None, "finished": None, "result": None, "current": None}
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_WORD = re.compile(r"<(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)>")      # enhanced LRC: a time before each word
_OFFSET = re.compile(r"^\[offset\s*:\s*([+-]?\d+)\s*\]\s*$", re.I | re.M)
_META = re.compile(r"^\[(ar|ti|al|by|au|length|offset|re|ve|#)\s*:.*\]\s*$", re.I)


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _audit(event, **f):
    try:
        import archiver
        archiver.audit_file(event, **f)
    except Exception:
        pass


def _load():
    try:
        with open(STATE) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def _save(d):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, STATE)


def _mark(rel, state, **extra):
    with _lock:
        d = _load(); d[rel] = dict({"s": state, "at": _now()}, **extra); _save(d)


def _song_path(rel):
    """Full path of a song inside the archive's Music folder, or ValueError."""
    root = os.path.realpath(ARCHIVE)
    full = os.path.realpath(os.path.join(ARCHIVE, str(rel or "").lstrip("/")))
    if not full.startswith(root + os.sep) or not os.path.isfile(full): raise ValueError("that song isn't in the archive")
    r = os.path.relpath(full, root)
    mu = __import__("ruleset").folder("music")
    if r.split(os.sep)[0] != mu: raise ValueError("lyrics are only for songs in %s" % mu)
    if r.rsplit(".", 1)[-1].lower() not in AUDIO: raise ValueError("that isn't a song")
    return full, r


def lrc_of(full): return os.path.splitext(full)[0] + ".lrc"


def _row(rel):
    try:
        import media
        c = media.db(ro=True)
        r = c.execute("SELECT title, artist, album, duration, nsfw FROM items WHERE path=?", (rel,)).fetchone()
        c.close()
        return dict(r) if r else {}
    except Exception:
        return {}


# ---------------------------------------------------------------- reading an .lrc
def _secs(m):
    s = m.group(2).replace(":", ".")
    return int(m.group(1)) * 60 + float(s)


def _words(line):
    """Enhanced LRC ("<00:12.34>word <00:12.80>word"): [[seconds, word], ...], or None when the line has no word times."""
    ms = list(_WORD.finditer(line))
    if not ms: return None
    out = []
    for i, m in enumerate(ms):
        w = line[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(line)].strip()
        if w: out.append([round(_secs(m), 2), w])
    return out or None


def offset_of(text):
    """The file's [offset:ms] tag. Positive means the words should show sooner (LRC convention)."""
    m = _OFFSET.search(text or "")
    return max(-10000, min(10000, int(m.group(1)))) if m else 0


def parse(text):
    """[[seconds or None, line(, word times)], ...] in time order; synced is True when lines carry time stamps."""
    timed, plain = [], []
    for raw in (text or "").splitlines():
        line = raw.strip("﻿").rstrip()
        if _META.match(line): continue
        stamps = list(_STAMP.finditer(line))
        if stamps and stamps[0].start() == 0:
            rest = _STAMP.sub("", line)
            wt = _words(rest)
            words = re.sub(r"\s+", " ", _WORD.sub("", rest)).strip()
            for m in stamps: timed.append([round(_secs(m), 2), words] + ([wt] if wt and len(stamps) == 1 else []))
        else:
            plain.append([None, line.strip()])
    if timed:
        timed.sort(key=lambda x: x[0])
        return timed, True
    while plain and not plain[0][1]: plain.pop(0)
    return plain, False


def read(rel):
    full, rel = _song_path(rel)
    p = lrc_of(full); st = _load().get(rel) or {}
    out = {"path": rel, "has": False, "synced": False, "lines": [], "text": "", "state": st.get("s"), "checked": st.get("at")}
    if os.path.isfile(p):
        with open(p, encoding="utf-8", errors="replace") as f: text = f.read()
        lines, synced = parse(text)
        out.update(has=True, synced=synced, lines=lines, text=text, source=st.get("src") or "your file", offset=offset_of(text))
    row = _row(rel)
    out.update(title=row.get("title") or os.path.splitext(os.path.basename(rel))[0], artist=row.get("artist") or "",
               private=bool(row.get("nsfw")))
    return out


# ---------------------------------------------------------------- LRCLIB
def _get(path, params):
    url = "%s/%s?%s" % (API, path, urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r: return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            if e.code in (429, 500, 502, 503, 504) and attempt < 2: time.sleep(2 + 3 * attempt); continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < 2: time.sleep(2 + 3 * attempt); continue
            raise


def _norm(s): return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def lookup(artist, title, album="", secs=None):
    """The best LRCLIB record for a song, or None."""
    secs = int(round(secs)) if secs else None
    hit = _get("get", {"artist_name": artist, "track_name": title, "album_name": album, "duration": secs})
    if hit: return hit
    found = _get("search", {"artist_name": artist, "track_name": title}) or []
    t, a = _norm(title), _norm(artist)
    best = None
    for x in found:
        if _norm(x.get("trackName")) != t or a not in _norm(x.get("artistName")) and _norm(x.get("artistName")) not in a: continue
        if secs and x.get("duration") and abs(x["duration"] - secs) > 4: continue
        score = (2 if x.get("syncedLyrics") else 1 if x.get("plainLyrics") or x.get("instrumental") else 0)
        if not best or score > best[0]: best = (score, x)
    return best[1] if best else None


def _write_lrc(p, text):
    tmp = p + ".part"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text if text.endswith("\n") else text + "\n")
    os.replace(tmp, p)


def fetch(rel, force=False):
    """Look the song up and write its .lrc. Never overwrites an .lrc that's already there."""
    full, rel = _song_path(rel)
    p = lrc_of(full)
    if os.path.exists(p) and not force: return {"state": "kept", "path": rel}
    row = _row(rel)
    if row.get("nsfw"): raise ValueError("private songs are never looked up")
    artist, title = (row.get("artist") or "").strip(), (row.get("title") or "").strip()
    if not artist or not title:
        _mark(rel, "unnamed"); return {"state": "unnamed", "path": rel}
    x = lookup(artist, title, row.get("album") or "", row.get("duration"))
    if not x:
        _mark(rel, "none"); return {"state": "none", "path": rel}
    if x.get("instrumental") and not (x.get("syncedLyrics") or x.get("plainLyrics")):
        _mark(rel, "instrumental", id=x.get("id"))
        try:                                     # feeds the song's "instrumental" tag (a tag you switched off stays off)
            import tags; tags.init(); tags.put([rel], "instrumental", "lrclib", "LRCLIB lists it as instrumental")
        except Exception: pass
        return {"state": "instrumental", "path": rel}
    body = x.get("syncedLyrics") or x.get("plainLyrics") or ""
    if not body.strip():
        _mark(rel, "none"); return {"state": "none", "path": rel}
    state = "synced" if x.get("syncedLyrics") else "plain"
    head = "[ar:%s]\n[ti:%s]\n%s[re:LRCLIB]\n" % (artist, title, "[al:%s]\n" % row["album"] if row.get("album") else "")
    if os.path.exists(p):           # only with force: the old file goes to the Trash first
        _to_trash(rel, p, "replaced by a new lookup")
    _write_lrc(p, head + body)
    _mark(rel, state, src="LRCLIB", id=x.get("id"))
    _audit("lyrics-added", dest_abs=p, reason="%s lyrics from LRCLIB" % state)
    return {"state": state, "path": rel}


def _to_trash(rel, p, why):
    import decisions as D
    return D.trash_put(os.path.relpath(p, os.path.realpath(ARCHIVE)), "Lyrics", why)


# ---------------------------------------------------------------- editing
def save(rel, text):
    full, rel = _song_path(rel)
    text = (text or "").replace("\r\n", "\n").strip()
    if not text: raise ValueError("the lyrics are empty — use Remove instead")
    if len(text) > 200_000: raise ValueError("that's too long for lyrics")
    p = lrc_of(full); old = None
    if os.path.exists(p):
        with open(p, encoding="utf-8", errors="replace") as f:
            if f.read().strip() == text: return read(rel)
        old = _to_trash(rel, p, "earlier version, before your edit")
    _write_lrc(p, text)
    _, synced = parse(text)
    _mark(rel, "synced" if synced else "plain", src="edited by you")
    _audit("lyrics-edited", dest_abs=p, reason="saved by you%s" % (" · earlier version in Arkstead's Trash" if old else ""))
    return dict(read(rel), trashed=bool(old))


def set_offset(rel, ms):
    """Nudge when the words show: rewrites only the file's [offset:] tag (a timing note, so no Trash copy)."""
    full, rel = _song_path(rel)
    ms = max(-10000, min(10000, int(ms)))
    p = lrc_of(full)
    if not os.path.isfile(p): raise ValueError("this song has no lyrics file")
    with open(p, encoding="utf-8", errors="replace") as f: text = f.read()
    body = _OFFSET.sub("", text).lstrip("\n")
    _write_lrc(p, ("[offset:%+d]\n" % ms if ms else "") + body)
    _audit("lyrics-timing", dest_abs=p, reason="words shown %s by %.1f s (your nudge)" % ("sooner" if ms > 0 else "later", abs(ms) / 1000) if ms else "timing nudge cleared")
    return read(rel)


def remove(rel):
    """Lyrics go to Arkstead's Trash. Returns the Trash entry (for undo)."""
    full, rel = _song_path(rel)
    p = lrc_of(full)
    if not os.path.exists(p): raise ValueError("this song has no lyrics file")
    e = _to_trash(rel, p, "lyrics removed by you")
    _mark(rel, "removed")
    return e


def restored(rel):
    try:
        full, rel = _song_path(rel)
        _mark(rel, "synced" if parse(open(lrc_of(full), encoding="utf-8", errors="replace").read())[1] else "plain", src="restored")
    except Exception:
        pass


# ---------------------------------------------------------------- finding lyrics for every song
def songs():
    """Songs that can have lyrics: in Music, named, not private."""
    import media
    c = media.db(ro=True)
    rows = c.execute("SELECT path, artist, title FROM items WHERE type='music' AND COALESCE(nsfw,0)=0 AND path LIKE 'Music/%'").fetchall()
    c.close()
    return [r["path"] for r in rows if r["path"].rsplit(".", 1)[-1].lower() in AUDIO]


def summary():
    st = _load(); have = synced = 0; todo = 0
    all_songs = songs()
    for rel in all_songs:
        p = lrc_of(os.path.join(ARCHIVE, rel))
        if os.path.exists(p):
            have += 1
            if (st.get(rel) or {}).get("s") == "synced": synced += 1
        elif rel not in st or st[rel].get("s") == "error": todo += 1
    counts = {}
    for rel in all_songs:
        s = (st.get(rel) or {}).get("s")
        if s: counts[s] = counts.get(s, 0) + 1
    return {"songs": len(all_songs), "with_lyrics": have, "synced": synced, "to_check": todo,
            "instrumental": counts.get("instrumental", 0), "not_found": counts.get("none", 0),
            "unnamed": counts.get("unnamed", 0), "job": {k: v for k, v in JOB.items() if k != "stop"}}


def start_all(redo_missing=False):
    """Look up every song without lyrics that hasn't been checked yet (or every one not found, with redo_missing)."""
    with _lock:
        if JOB["running"]: raise ValueError("already looking up lyrics")
        st = _load()
        todo = [r for r in songs() if not os.path.exists(lrc_of(os.path.join(ARCHIVE, r)))
                and (r not in st or st[r].get("s") == "error" or redo_missing and st[r].get("s") in ("none", "unnamed"))]
        JOB.update(running=True, stop=False, done=0, total=len(todo), found=0, synced=0, plain=0, instrumental=0, none=0,
                   errors=0, started=_now(), finished=None, result=None, current=None)

    def run():
        fails = 0
        for rel in todo:
            if JOB["stop"]: break
            row = _row(rel)
            JOB["current"] = "a private song" if row.get("nsfw") else (row.get("title") or os.path.basename(rel))[:80]
            try:
                r = fetch(rel); s = r["state"]; fails = 0
                if s in ("synced", "plain"): JOB["found"] += 1; JOB[s] += 1
                elif s == "instrumental": JOB["instrumental"] += 1
                elif s in ("none", "unnamed"): JOB["none"] += 1
            except Exception as e:
                JOB["errors"] += 1; fails += 1
                _mark(rel, "error", why=str(e)[:200])
                if fails >= 8:                      # LRCLIB is down or we're offline: stop and say so
                    JOB["result"] = "stopped: LRCLIB isn't answering (%s)" % str(e)[:120]; break
                time.sleep(3)
            JOB["done"] += 1
            time.sleep(0.25)                        # be gentle with a free service
        JOB.update(running=False, current=None, finished=_now())
        if not JOB["result"]:
            JOB["result"] = "%s%d of %d songs got lyrics (%d synced) · %d instrumental · %d not found%s" % (
                "stopped by you · " if JOB["stop"] else "", JOB["found"], JOB["done"], JOB["synced"], JOB["instrumental"],
                JOB["none"], " · %d errors" % JOB["errors"] if JOB["errors"] else "")
        _audit("lyrics-lookup", reason=JOB["result"])

    threading.Thread(target=run, daemon=True, name="lyrics").start()
    return dict(JOB)


def stop():
    JOB["stop"] = True
    return dict(JOB)

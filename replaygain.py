"""Even volume across albums: ReplayGain tags written into the archive's songs.

Players (phones, iPods, Rockbox, foobar, Plexamp, Navidrome...) read these tags and turn loud albums down
(and quiet ones up a little), so a shuffle doesn't jump in volume. Only tags are written: the sound itself is
never changed, and every file is checked afterwards (the audio packets' checksum must be identical).

  loudness   ffmpeg's EBU R128 meter (ReplayGain 2.0: gain = -18 LUFS - measured loudness)
  album      one folder = one album; its loudness is the length-weighted energy mean of its songs
  tags       REPLAYGAIN_TRACK_GAIN / _PEAK and REPLAYGAIN_ALBUM_GAIN / _PEAK (FLAC: Vorbis comments,
             MP3: ID3 TXXX frames, the names every player looks for)

A song that already has ReplayGain tags (from its source or another tool) is left alone. Private (NSFW)
songs are skipped. Only FLAC and MP3 are written for now; other formats are counted as "not supported yet".
State: SYSTEM/replaygain.json  {rel: {"tg": track gain, "ag": album gain, "at": time, "by": "arkstead"}}.
"""
import datetime as dt, json, math, os, re, shutil, subprocess, threading, time
import tools

from paths import SYSTEM, ARCHIVE

FFMPEG = tools.path("ffmpeg")
METAFLAC = tools.path("metaflac")
STATE = os.path.join(SYSTEM, "replaygain.json")
CFG = os.path.join(SYSTEM, "status", "_replaygain.json")
REF = -18.0
WRITABLE = {"flac", "mp3"}
AUDIO = {"flac", "mp3", "m4a", "aac", "alac", "ogg", "opus", "wav", "aiff", "aif", "wma"}
KEYS = ("REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_GAIN", "REPLAYGAIN_ALBUM_PEAK")
_lock = threading.RLock()
JOB = {"state": "idle", "stop": False, "done": 0, "total": 0, "albums": 0, "written": 0, "skipped": 0, "failed": 0,
       "current": "", "started": None, "ended": None, "errors": [], "kind": None}


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _load(p, d):
    try:
        with open(p) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return d


def _save(p, v):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(v, f, indent=1)
    os.replace(tmp, p)


def settings():
    return dict({"auto_new": True}, **_load(CFG, {}))


def set_settings(**kw):
    s = settings(); s.update({k: v for k, v in kw.items() if k in ("auto_new",)}); _save(CFG, s); return s


def _ext(p): return p.rsplit(".", 1)[-1].lower() if "." in p else ""


def _full(rel):
    full = os.path.realpath(os.path.join(ARCHIVE, rel))
    if not full.startswith(os.path.realpath(ARCHIVE) + os.sep): raise ValueError("outside the archive")
    return full


# ---------------------------------------------------------------- measuring
def measure(path):
    """(integrated loudness LUFS, true peak as a linear factor, seconds) of one song."""
    p = subprocess.run([FFMPEG, "-nostats", "-hide_banner", "-i", path, "-map", "0:a:0", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    out = p.stderr
    i = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", out)
    pk = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", out)
    tm = re.findall(r"time=(\d+):(\d+):([\d.]+)", out)
    if p.returncode != 0 or not i:
        raise RuntimeError("couldn't measure: %s" % (out.strip().splitlines() or ["no output"])[-1][:160])
    lufs = float(i[-1]) if i[-1] != "-inf" else -70.0
    peak = 10 ** (float(pk[-1]) / 20) if pk and pk[-1] != "-inf" else 0.0
    secs = (int(tm[-1][0]) * 3600 + int(tm[-1][1]) * 60 + float(tm[-1][2])) if tm else 1.0
    return lufs, peak, max(secs, 1.0)


def album_loudness(parts):
    """Length-weighted energy mean of the songs' loudness (close to measuring the album as one piece)."""
    tot = sum(s for _, s in parts) or 1.0
    e = sum(s * 10 ** (l / 10) for l, s in parts) / tot
    return 10 * math.log10(e) if e > 0 else -70.0


# ---------------------------------------------------------------- reading / writing tags
def _audio_md5(path):
    p = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-c", "copy", "-f", "md5", "-"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode != 0 or not p.stdout.startswith("MD5="): raise RuntimeError("couldn't read the audio: %s" % p.stderr.strip()[:160])
    return p.stdout.strip()


def has_tags(path):
    """True when the song already carries a ReplayGain track gain (from anywhere)."""
    p = subprocess.run([FFMPEG.replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", path],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True)
    try: d = json.loads(p.stdout or "{}")
    except ValueError: return False
    tags = dict((d.get("format") or {}).get("tags") or {})
    for s in d.get("streams") or []: tags.update(s.get("tags") or {})
    return any(k.upper() == "REPLAYGAIN_TRACK_GAIN" for k in tags)


def _write(path, vals):
    """Write (vals = {KEY: text}) or remove (vals = {}) the ReplayGain tags, atomically, audio checked unchanged."""
    ext = _ext(path)
    if ext not in WRITABLE: raise RuntimeError("%s files aren't supported yet" % ext.upper())
    before = _audio_md5(path)
    tmp = os.path.join(os.path.dirname(path), ".rg-" + os.path.basename(path))
    try:
        if ext == "flac":
            shutil.copy2(path, tmp)
            args = [METAFLAC] + ["--remove-tag=%s" % k for k in KEYS] + ["--set-tag=%s=%s" % (k, v) for k, v in vals.items()] + [tmp]
            p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if p.returncode != 0: raise RuntimeError("tag write failed: %s" % p.stderr.strip()[:160])
        else:   # MP3: copy the stream, keep every other tag, set/clear the four TXXX frames
            ok = False
            for extra in (["-write_id3v1", "1"], ["-write_id3v1", "1", "-write_xing", "0"], ["-write_xing", "0"]):
                args = [FFMPEG, "-v", "error", "-y", "-i", path, "-map", "0", "-c", "copy", "-map_metadata", "0", "-id3v2_version", "3"] + extra
                for k in KEYS: args += ["-metadata", "%s=%s" % (k, vals.get(k, ""))]
                args += ["-f", "mp3", tmp]
                p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True)
                if p.returncode != 0: raise RuntimeError("tag write failed: %s" % p.stderr.strip()[:160])
                if _audio_md5(tmp) == before: ok = True; break
            if not ok: raise RuntimeError("the audio would have changed, so nothing was written")
        if _audio_md5(tmp) != before: raise RuntimeError("the audio would have changed, so nothing was written")
        st = os.stat(path)
        shutil.copystat(path, tmp)
        os.utime(tmp, ns=(st.st_atime_ns, time.time_ns()))     # a new modified time: players and the archive check see it changed
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.remove(tmp)


def _fmt(gain, peak): return "%+.2f dB" % gain, "%.6f" % min(peak, 9.999999)


# ---------------------------------------------------------------- albums
def _songs():
    """{album folder: [rel, ...]} for every non-private song in Music."""
    import media
    c = media.db(ro=True)
    rows = c.execute("SELECT path FROM items WHERE type='music' AND COALESCE(nsfw,0)=0 AND path LIKE 'Music/%'").fetchall()
    c.close()
    out = {}
    for r in rows:
        rel = r["path"]
        if _ext(rel) in AUDIO: out.setdefault(os.path.dirname(rel), []).append(rel)
    return {k: sorted(v) for k, v in out.items()}


def summary():
    st = _load(STATE, {})
    al = _songs(); n = sum(len(v) for v in al.values())
    supported = sum(1 for v in al.values() for r in v if _ext(r) in WRITABLE)
    mine = sum(1 for v in st.values() if v.get("by") == "arkstead")
    had = sum(1 for v in st.values() if v.get("by") == "already")
    return {"songs": n, "supported": supported, "unsupported": n - supported, "tagged": mine, "already": had,
            "todo": max(0, supported - mine - had - sum(1 for v in st.values() if v.get("by") == "failed")),
            "albums": len(al), "settings": settings(), "job": dict(JOB, errors=JOB["errors"][-5:])}


def do_album(folder, rels, st, force=False):
    """Measure one album and tag its songs. Returns (written, skipped, errors)."""
    todo = [r for r in rels if _ext(r) in WRITABLE and (force or r not in st)]
    if not todo: return 0, 0, []
    meas, errs, skip = {}, [], 0
    for r in rels:                                            # the album gain uses every song, tagged before or not
        if JOB["stop"]: break
        if _ext(r) not in WRITABLE and _ext(r) not in AUDIO: continue
        try: meas[r] = measure(_full(r))
        except Exception as e:
            if r in todo: errs.append((r, str(e)))
    if not meas: return 0, 0, errs
    al = album_loudness([(l, s) for l, _, s in meas.values()]); ag = REF - al
    apk = max(p for _, p, _ in meas.values())
    w = 0
    for r in todo:
        if JOB["stop"] or r not in meas: continue
        full = _full(r)
        try:
            if not force and has_tags(full):
                st[r] = {"by": "already", "at": _now()}; skip += 1; continue
            l, pk, _ = meas[r]; tg = REF - l
            vals = dict(zip(KEYS, _fmt(tg, pk) + _fmt(ag, apk)))
            _write(full, vals)
            st[r] = {"by": "arkstead", "tg": round(tg, 2), "ag": round(ag, 2), "at": _now()}; w += 1
        except Exception as e:
            errs.append((r, str(e))); st[r] = {"by": "failed", "at": _now(), "error": str(e)[:200]}
    return w, skip, errs


def _station_busy():
    try:
        import integrity
        return integrity.station_busy()
    except Exception:
        return False


def run(folders=None, kind="all"):
    """Tag every album still to do (or just `folders`). Runs in the caller's thread; JOB shows progress."""
    with _lock:
        if JOB["state"] == "running": raise ValueError("already levelling the volume")
        JOB.update(state="running", stop=False, done=0, total=0, albums=0, written=0, skipped=0, failed=0, current="",
                   started=time.time(), ended=None, errors=[], kind=kind)
    try:
        st = _load(STATE, {})
        al = _songs()
        if folders is not None: al = {k: v for k, v in al.items() if k in folders}
        work = [(k, v) for k, v in sorted(al.items()) if any(_ext(r) in WRITABLE and r not in st for r in v)]
        JOB["total"] = sum(len([r for r in v if _ext(r) in WRITABLE and r not in st]) for _, v in work)
        for folder, rels in work:
            if JOB["stop"]: break
            while _station_busy() and not JOB["stop"]:        # give the drive back to the disc station
                JOB["current"] = "waiting while the disc station reads"; time.sleep(20)
            JOB["current"] = folder.split("/")[-1][:80]
            n = len([r for r in rels if _ext(r) in WRITABLE and r not in st])
            w, s, errs = do_album(folder, rels, st)
            JOB["done"] += n; JOB["albums"] += 1; JOB["written"] += w; JOB["skipped"] += s; JOB["failed"] += len(errs)
            JOB["errors"] += [{"path": r, "error": e} for r, e in errs]
            _save(STATE, st)
            if w:
                try:
                    import media
                    media.audit("replaygain", folder=folder, written=w, album_gain=next((st[r]["ag"] for r in rels if st.get(r, {}).get("by") == "arkstead"), None))
                except Exception: pass
        JOB["state"] = "stopped" if JOB["stop"] else "done"
        if JOB["written"]:
            done_folders = sorted({os.path.dirname(r) for r, v in st.items() if v.get("by") == "arkstead" and (folders is None or os.path.dirname(r) in folders)})
            try:
                import decisions as D
                D.log("replaygain", "Music", "Even volume" + (" for new albums" if kind == "new" else ""),
                      "ReplayGain tags written into %d song%s in %d album%s · the sound itself is unchanged" % (
                          JOB["written"], "" if JOB["written"] == 1 else "s", JOB["albums"], "" if JOB["albums"] == 1 else "s"),
                      {"folders": done_folders, "started": JOB["started"]})
            except Exception: pass
    except Exception as e:
        JOB["state"] = "failed"; JOB["errors"].append({"path": "", "error": str(e)})
    finally:
        JOB["ended"] = time.time(); JOB["current"] = ""
    return dict(JOB)


def start(folders=None, kind="all"):
    if JOB["state"] == "running": raise ValueError("already levelling the volume")
    threading.Thread(target=run, args=(folders, kind), daemon=True, name="replaygain").start()
    return {"ok": True}


def stop():
    JOB["stop"] = True
    return {"ok": True}


def remove_mine(folders=None):
    """Take the tags Arkstead wrote back out again (songs that had their own tags are never touched)."""
    st = _load(STATE, {}); done, errs = [], []
    for r, v in list(st.items()):
        if v.get("by") != "arkstead" or (folders is not None and os.path.dirname(r) not in folders): continue
        try: _write(_full(r), {}); done.append(r); del st[r]
        except Exception as e: errs.append({"path": r, "error": str(e)})
    _save(STATE, st)
    return done, errs


# ---------------------------------------------------------------- new albums, automatically
def new_albums(min_age=600):
    """Album folders with songs not tagged yet whose newest song is at least `min_age` seconds old
    (so a rip or copy that's still being filed is left alone)."""
    st = _load(STATE, {}); out = []
    for folder, rels in _songs().items():
        todo = [r for r in rels if _ext(r) in WRITABLE and r not in st]
        if not todo: continue
        try: newest = max(os.path.getmtime(_full(r)) for r in rels)
        except OSError: continue
        if time.time() - newest >= min_age: out.append(folder)
    return out


SEEN = os.path.join(SYSTEM, "status", "_replaygain_seen.json")


def auto_tick():
    """Called every few minutes by the server. The first time, the albums already in the archive are remembered
    as 'seen', so only albums that arrive later are levelled by themselves (the whole archive is the owner's call)."""
    if not settings().get("auto_new") or JOB["state"] == "running" or _station_busy(): return None
    seen = _load(SEEN, None)
    if seen is None:
        _save(SEEN, sorted(_songs().keys())); return []
    seen = set(seen)
    fresh = [f for f in new_albums() if f not in seen]
    if fresh: start(fresh, kind="new")
    return fresh


UNDO = {"state": "idle", "done": 0, "total": 0}


def undo_async(folders, started=None):
    """Take back the tags one 'Even volume' run wrote (only songs tagged at or after `started`), in the background."""
    st = _load(STATE, {})
    since = dt.datetime.fromtimestamp(started).isoformat(timespec="seconds") if started else ""
    pick = [r for r, v in st.items() if v.get("by") == "arkstead" and os.path.dirname(r) in set(folders) and v.get("at", "") >= since]
    if UNDO["state"] == "running": raise ValueError("already taking tags out")
    UNDO.update(state="running", done=0, total=len(pick))

    def go():
        s2 = _load(STATE, {})
        for r in pick:
            try: _write(_full(r), {}); s2.pop(r, None)
            except Exception: pass
            UNDO["done"] += 1
            if UNDO["done"] % 25 == 0: _save(STATE, s2)
        _save(STATE, s2); UNDO["state"] = "done"
    threading.Thread(target=go, daemon=True, name="replaygain-undo").start()
    return len(pick)

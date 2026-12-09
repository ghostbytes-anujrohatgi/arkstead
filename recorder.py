"""Analog recorder: vinyl and cassettes into the archive, like a disc rip.

- Records on this Mac with ffmpeg from an audio input (a USB audio interface, a USB turntable, or line-in), at the
  input's own sample rate, 24-bit FLAC. It keeps recording if the browser tab closes.
- Each side is kept whole as the recording's "disc image": _Disc Images/Analog/<id>/Side A.flac, with the
  recording's notes (session.json) and the sleeve or J-card photos. Those are never thrown away by Arkstead.
- The songs are cut from the sides (copies, re-encoded losslessly with a 10 ms fade at each cut so no click) and
  filed into Music/Analog/<Artist>/<Year - Album [Vinyl 24-48]>/NN - Title.flac, tagged, with the front photo as
  the cover. Filing is logged as a decision and can be undone (the album folder goes to Arkstead's Trash).
- Where the songs start and end is found from the quiet gaps between them, and when you pick the album from an
  online look-up (Deezer, iTunes, MusicBrainz), from the album's own track lengths.
"""
import array, datetime as dt, json, math, os, re, shutil, signal, subprocess, threading, time, uuid

from paths import ARCHIVE, SYSTEM

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
ROOT_REL = "_Disc Images/Analog"
ROOT = os.path.join(ARCHIVE, ROOT_REL)
ENV_STEP = 0.05                      # the level is kept every 50 ms: the waveform and the gap finder use it
MEDIA = {"vinyl": "Vinyl", "cassette": "Cassette"}
_lock = threading.RLock()
LIVE = {"state": "idle", "device": None, "session": None, "side": None, "started": None, "secs": 0.0,
        "l": -90.0, "r": -90.0, "pl": -90.0, "pr": -90.0, "clips": 0, "error": None, "rate": None, "channels": None}
_cap = None                          # the running capture
_jobs = {}                           # session id -> filing progress


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _audit(event, **f):
    try:
        import archiver
        archiver.audit_file(event, **f)
    except Exception:
        pass


# ---------------------------------------------------------------- inputs
def devices():
    """Audio inputs ffmpeg can record from: [{index, name, rate, channels}]."""
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                             capture_output=True, text=True, timeout=15).stderr
    except Exception:
        return []
    devs, audio = [], False
    for line in out.splitlines():
        if "audio devices" in line: audio = True; continue
        if "video devices" in line: audio = False; continue
        m = re.search(r"\]\s*\[(\d+)\]\s*(.+?)\s*(?:\[uid:.*\])?$", line)
        if audio and m: devs.append({"index": int(m.group(1)), "name": m.group(2).strip()})
    info = {}
    try:
        sp = json.loads(subprocess.run(["system_profiler", "SPAudioDataType", "-json"], capture_output=True, text=True, timeout=20).stdout)
        for grp in sp.get("SPAudioDataType", []):
            for d in grp.get("_items", []):
                info[d.get("_name", "")] = {"rate": int(d.get("coreaudio_device_srate") or 0) or None,
                                            "channels": int(d.get("coreaudio_device_input") or 0) or None}
    except Exception:
        pass
    for d in devs:
        d.update(info.get(d["name"], {}))
        d["builtin"] = bool(re.search(r"microphone|built-in", d["name"], re.I))
    return devs


# ---------------------------------------------------------------- sessions (one per record or tape)
def _dir(sid):
    if not re.match(r"^[0-9]{8}-[0-9a-f]{6}$", str(sid or "")): raise ValueError("unknown recording")
    return os.path.join(ROOT, sid)


def load(sid):
    try:
        with open(os.path.join(_dir(sid), "session.json")) as f: return json.load(f)
    except FileNotFoundError:
        raise LookupError("that recording isn't there any more")


def _save(s):
    d = _dir(s["id"]); os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, "session.json.tmp")
    with open(tmp, "w") as f: json.dump(s, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(d, "session.json"))


def sessions():
    out = []
    try: names = sorted(os.listdir(ROOT), reverse=True)
    except FileNotFoundError: return out
    for n in names:
        try: s = load(n)
        except (LookupError, ValueError, OSError): continue
        al = s.get("album") or {}
        out.append({"id": s["id"], "medium": s["medium"], "created": s["created"], "state": s.get("state"),
                    "artist": al.get("artist", ""), "title": al.get("title", ""), "sides": [x["key"] for x in s["sides"]],
                    "secs": round(sum(x.get("secs") or 0 for x in s["sides"])), "filed": s.get("filed")})
    return out


def new(medium):
    if medium not in MEDIA: raise ValueError("vinyl or cassette")
    sid = dt.datetime.now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
    s = {"id": sid, "medium": medium, "created": _now(), "state": "recording", "sides": [], "album": {}, "tracks": [], "photos": []}
    _save(s)
    _audit("recording-started", source=sid, kind=medium)
    return s


def _free_gb():
    try:
        st = os.statvfs(ARCHIVE); return round(st.f_bavail * st.f_frsize / 1e9, 1)
    except OSError:
        return None


# ---------------------------------------------------------------- levels
def _db(v): return round(20 * math.log10(v / 32768), 1) if v > 0 else -90.0


class Meter:
    """Levels from 16-bit stereo PCM: peaks per channel, clipping, and the loudness every 50 ms."""
    def __init__(self, prate):
        self.win = int(prate * ENV_STEP) * 2            # stereo samples per 50 ms
        self.env, self.clips, self.buf = array.array("f"), 0, b""
        self.hold = [-90.0, -90.0]; self.hold_t = 0; self.last = (-90.0, -90.0)

    def feed(self, b):
        self.buf += b; size = self.win * 2
        while len(self.buf) >= size:
            chunk, self.buf = self.buf[:size], self.buf[size:]
            a = array.array("h"); a.frombytes(chunk)
            L, R = a[0::2], a[1::2]
            pk_l, pk_r = max(max(L), -min(L)), max(max(R), -min(R))
            if pk_l >= 32700 or pk_r >= 32700: self.clips += 1
            ss = 0
            for x in a: ss += x * x
            self.env.append(_db((ss / len(a)) ** 0.5))
            l, r = _db(pk_l), _db(pk_r); self.last = (l, r)
            self.hold_t += 1
            if self.hold_t > 30: self.hold = [l, r]; self.hold_t = 0
            self.hold = [max(self.hold[0], l), max(self.hold[1], r)]


def envelope_of(path):
    """The 50 ms loudness of a whole file (for a side recorded somewhere else)."""
    p = subprocess.Popen([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path, "-ac", "2", "-ar", "48000",
                          "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"], stdout=subprocess.PIPE)
    m = Meter(48000)
    while True:
        b = p.stdout.read(1 << 20)
        if not b: break
        m.feed(b)
    p.wait()
    return m


# ---------------------------------------------------------------- capture
class Capture:
    """ffmpeg reading an input: optionally writing a side to FLAC, always handing levels back to us."""
    def __init__(self, dev, out=None):
        self.dev, self.out, self.env, self.clips, self.stop_at = dev, out, array.array("f"), 0, None
        rate = dev.get("rate") or 48000
        chans = 2 if (dev.get("channels") or 2) >= 2 else 1
        self.chans, self.rate = chans, rate
        cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "avfoundation", "-i", ":%d" % dev["index"]]
        if out:
            cmd += ["-map", "0:a", "-ac", str(chans), "-c:a", "flac", "-sample_fmt", "s32", "-compression_level", "5", "-y", out]
        cmd += ["-map", "0:a", "-ac", "2", "-ar", str(min(rate, 48000)), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
        self.prate = min(rate, 48000)
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.t = threading.Thread(target=self._read, daemon=True); self.t.start()
        threading.Thread(target=self._errs, daemon=True).start()

    def _errs(self):
        err = self.p.stderr.read().decode("utf-8", "replace").strip()
        if err and self.p.returncode not in (0, 255, None): LIVE["error"] = err.splitlines()[-1][:300]

    def _read(self):
        m = self.meter = Meter(self.prate)
        while True:
            b = self.p.stdout.read(m.win * 2)
            if not b: break
            m.feed(b)
            self.env, self.clips = m.env, m.clips
            LIVE.update(l=m.last[0], r=m.last[1], pl=m.hold[0], pr=m.hold[1], clips=m.clips)
            if self.out: LIVE["secs"] = round(len(m.env) * ENV_STEP, 1)

    def stop(self):
        try: self.p.send_signal(signal.SIGINT)          # ffmpeg finishes the FLAC (its header gets the length)
        except Exception: pass
        try: self.p.wait(15)
        except subprocess.TimeoutExpired: self.p.kill(); self.p.wait(5)
        self.t.join(5)


def _device(index):
    d = next((x for x in devices() if x["index"] == int(index)), None)
    if not d: raise ValueError("that input isn't connected now")
    return d


def monitor(on, index=None):
    """Show the input's level without recording (the Recorder page asks while it's open)."""
    global _cap
    with _lock:
        if LIVE["state"] == "recording": return status()
        if _cap: _cap.stop(); _cap = None
        LIVE.update(state="idle", l=-90.0, r=-90.0, pl=-90.0, pr=-90.0, clips=0, error=None)
        if on and index is not None:
            d = _device(index)
            _cap = Capture(d)
            LIVE.update(state="monitor", device=d, rate=d.get("rate"), channels=_cap.chans)
    return status()


def record(sid, index):
    """Start recording the next side of this record or tape."""
    global _cap
    with _lock:
        if LIVE["state"] == "recording": raise ValueError("already recording")
        s = load(sid)
        if s.get("state") == "filed": raise ValueError("this one is already in the archive")
        free = _free_gb()
        if free is not None and free < 3: raise ValueError("only %.1f GB free on the archive drive" % free)
        d = _device(index)
        if _cap: _cap.stop(); _cap = None
        key = chr(ord("A") + len(s["sides"]))
        if len(s["sides"]) >= 8: raise ValueError("eight sides is the most for one recording")
        out = os.path.join(_dir(sid), "Side %s.flac" % key)
        _cap = Capture(d, out)
        LIVE.update(state="recording", device=d, session=sid, side=key, started=_now(), secs=0.0, clips=0, error=None,
                    rate=d.get("rate"), channels=_cap.chans)
    return status()


def stop():
    """Stop recording: the side is saved, and where its songs start is worked out."""
    global _cap
    with _lock:
        if LIVE["state"] != "recording" or not _cap: raise ValueError("not recording")
        cap, sid, key, dev = _cap, LIVE["session"], LIVE["side"], LIVE["device"]
        cap.stop(); _cap = None
        LIVE.update(state="idle", session=None, side=None, secs=0.0)
        s = load(sid)
        path = os.path.join(_dir(sid), "Side %s.flac" % key)
        secs = _probe_secs(path) or len(cap.env) * ENV_STEP
        with open(os.path.join(_dir(sid), "Side %s.env" % key), "wb") as f: cap.env.tofile(f)
        side = {"key": key, "file": "Side %s.flac" % key, "secs": round(secs, 2), "clips": cap.clips, "rate": cap.rate,
                "bits": 24, "channels": cap.chans, "device": dev.get("name"), "recorded": _now()}
        side.update(find_cuts(cap.env))
        s["sides"].append(side); s["state"] = "editing"
        _assign(s); _save(s)
        _audit("recorded", source=sid, kind=s["medium"], dest_abs=path, size=os.path.getsize(path),
               reason="side %s, %d:%02d" % (key, int(secs) // 60, int(secs) % 60))
        if monitor_after: monitor(True, dev["index"])
    return {"session": s, "live": status()}


monitor_after = True


def _probe_secs(path):
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=30).stderr
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    except Exception:
        return None


def add_file(sid, src):
    """A side recorded somewhere else (WAV, AIFF or FLAC): copied in as the next side. The file you chose stays as it is."""
    s = load(sid)
    if s.get("state") == "filed": raise ValueError("this one is already in the archive")
    src = os.path.realpath(os.path.expanduser(str(src or "")))
    if not os.path.isfile(src): raise ValueError("that file isn't there")
    if src.rsplit(".", 1)[-1].lower() not in ("wav", "aif", "aiff", "flac"): raise ValueError("a WAV, AIFF or FLAC file, please")
    if len(s["sides"]) >= 8: raise ValueError("eight sides is the most for one recording")
    key = chr(ord("A") + len(s["sides"]))
    out = os.path.join(_dir(sid), "Side %s.flac" % key)
    _run([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", src, "-map", "0:a:0", "-map_metadata", "-1",
          "-c:a", "flac", "-sample_fmt", "s32", "-compression_level", "5", "-y", out])
    m = envelope_of(out)
    with open(os.path.join(_dir(sid), "Side %s.env" % key), "wb") as f: m.env.tofile(f)
    info = subprocess.run([FFMPEG, "-hide_banner", "-i", out], capture_output=True, text=True).stderr
    rate = int((re.search(r"(\d+) Hz", info) or [0, 48000])[1]); chans = 1 if re.search(r"Hz, mono", info) else 2
    side = {"key": key, "file": "Side %s.flac" % key, "secs": round(_probe_secs(out) or len(m.env) * ENV_STEP, 2), "clips": m.clips,
            "rate": rate, "bits": 24, "channels": chans, "device": "file: " + os.path.basename(src), "recorded": _now()}
    side.update(find_cuts(m.env))
    s["sides"].append(side); s["state"] = "editing"
    _assign(s); _save(s)
    _audit("recorded", source=sid, kind=s["medium"], src_abs=src, dest_abs=out, size=os.path.getsize(out), reason="side %s from a file" % key)
    return s


def _watch():
    """The level meter runs only while a Recorder page is looking (recording itself never stops on its own)."""
    while True:
        time.sleep(5)
        if LIVE["state"] == "monitor" and time.time() - LIVE.get("seen", 0) > 20:
            try: monitor(False)
            except Exception: pass


threading.Thread(target=_watch, daemon=True).start()


def status():
    LIVE["seen"] = time.time()
    out = {k: LIVE[k] for k in ("state", "session", "side", "secs", "l", "r", "pl", "pr", "clips", "error", "rate", "channels")}
    out["device"] = (LIVE["device"] or {}).get("name") if LIVE["device"] else None
    out["device_index"] = (LIVE["device"] or {}).get("index") if LIVE["device"] else None
    return out


# ---------------------------------------------------------------- finding the songs
def _env(sid, key):
    a = array.array("f")
    try:
        with open(os.path.join(_dir(sid), "Side %s.env" % key), "rb") as f: a.frombytes(f.read())
    except FileNotFoundError: pass
    return a


def find_cuts(env, min_gap=1.2):
    """Where the music starts and ends on a side, and the quiet gaps between songs.
    The quiet level is measured from the side itself (surface noise or tape hiss), not fixed."""
    n = len(env)
    if n < 40: return {"start": 0.0, "end": round(n * ENV_STEP, 2), "gaps": [], "floor": None}
    srt = sorted(env)
    # the quiet level: the quietest whole second (the gaps, the lead-in), leaving out digital silence before the needle drops
    meds = [sorted(env[i:i + 20])[10] for i in range(0, n - 20, 5)]
    real = [m for m in meds if m > -85]
    floor, loud = (min(real) if real else srt[0]), srt[int(n * 0.6)]
    th = floor + max(6.0, (loud - floor) * 0.3)
    above = [v > th for v in env]
    def sustained(i, d):                       # 0.5 s of sound from i going in direction d
        k = 10; j = i
        while 0 <= j < n and k:
            if not above[j]: return False
            j += d; k -= 1
        return True
    first = next((i for i in range(n) if above[i] and sustained(i, 1)), 0)
    last = next((i for i in range(n - 1, -1, -1) if above[i] and sustained(i, -1)), n - 1)
    start = max(0.0, first * ENV_STEP - 0.4); end = min(n * ENV_STEP, last * ENV_STEP + 1.5)
    gaps, i = [], first
    while i < last:
        if not above[i]:
            j = i
            while j < last and not above[j]: j += 1
            if (j - i) * ENV_STEP >= min_gap:
                gaps.append([round(i * ENV_STEP, 2), round(j * ENV_STEP, 2)])
            i = j
        else: i += 1
    return {"start": round(start, 2), "end": round(end, 2), "gaps": gaps, "floor": round(floor, 1), "threshold": round(th, 1)}


def _cut_at(gap): return round(max(gap[0], gap[1] - 0.5), 2)       # half a second before the next song starts


def _assign(s):
    """Spread the album's tracks over the sides (by length), then place the cuts: at the quiet gap nearest where
    the album says a song should start, or right there when there's no gap. Without an album: at every gap."""
    tracks = (s.get("album") or {}).get("tracks") or []
    sides = s["sides"]
    if not sides: return
    if tracks and all(t.get("secs") for t in tracks):
        # tracks in order, side by side: a side takes songs while their running length stays nearest its own length
        # all sides recorded (their length is about the album's)? then the last side takes whatever is left
        all_in = sum(sd["end"] - sd["start"] for sd in sides) >= sum(t["secs"] for t in tracks) * 0.87
        k, plan = 0, []
        for si, sd in enumerate(sides):
            length, run, mine = sd["end"] - sd["start"], 0.0, []
            last = si == len(sides) - 1
            while k < len(tracks):
                t = tracks[k]["secs"]
                if mine and not (last and all_in) and abs(run + t - length) > abs(run - length): break
                mine.append(k); run += t; k += 1
            plan.append(mine)
        for sd, mine in zip(sides, plan):
            cuts, at = [sd["start"]], sd["start"]
            for idx in mine[:-1]:
                at += tracks[idx]["secs"]
                near = min(sd.get("gaps") or [], key=lambda g: abs(_cut_at(g) - at), default=None)
                cut = _cut_at(near) if near and abs(_cut_at(near) - at) <= 12 else round(at, 2)
                if cut <= cuts[-1] + 5 or cut >= sd["end"] - 5: continue      # never a piece under 5 seconds
                cuts.append(cut)
            cuts.append(sd["end"])
            sd["cuts"] = cuts; sd["tracks"] = mine[:len(cuts) - 1]
    else:
        n = 0
        for sd in sides:
            cuts = [sd["start"]] + [_cut_at(g) for g in sd.get("gaps") or [] if sd["start"] + 20 < _cut_at(g) < sd["end"] - 20] + [sd["end"]]
            sd["cuts"] = cuts; sd["tracks"] = list(range(n, n + len(cuts) - 1)); n += len(cuts) - 1
    _titles(s)


def _titles(s):
    """One title per cut piece, in order across the sides; the album's names where it has them."""
    tracks = (s.get("album") or {}).get("tracks") or []
    old = s.get("tracks") or []
    out, n = [], 0
    for sd in s["sides"]:
        mine = sd.get("tracks") or []
        for k in range(len(sd.get("cuts") or []) - 1):
            ti = mine[k] if k < len(mine) else None
            src = tracks[ti] if ti is not None and ti < len(tracks) else {}
            keep = old[n] if n < len(old) and old[n].get("edited") else None
            out.append({"side": sd["key"], "pos": "%s%d" % (sd["key"], k + 1),
                        "title": (keep or {}).get("title") or src.get("title") or "Track %d" % (n + 1),
                        "artist": (keep or {}).get("artist") or src.get("artist") or "", "edited": bool(keep)})
            n += 1
    s["tracks"] = out


def lookup(artist, album):
    import onlinelookup
    cands = onlinelookup._by_name(artist or "", album or "", 0, True)
    return [{"source": c["source"], "id": c.get("id"), "artist": c.get("artist", ""), "title": c.get("title", ""),
             "date": c.get("date", ""), "cover": (c.get("cover") or [None])[0],
             "tracks": [{"title": t.get("title", ""), "artist": t.get("artist", ""), "secs": t.get("secs")} for t in c.get("tracks") or []]}
            for c in cands if c.get("tracks")]


def set_album(sid, album):
    s = load(sid)
    if s.get("state") == "filed": raise ValueError("this one is already in the archive")
    tr = [{"title": str(t.get("title") or "")[:200], "artist": str(t.get("artist") or "")[:200],
           "secs": float(t["secs"]) if t.get("secs") else None} for t in (album.get("tracks") or [])][:80]
    s["album"] = {"artist": str(album.get("artist") or "").strip()[:200], "title": str(album.get("title") or "").strip()[:200],
                  "year": str(album.get("year") or album.get("date") or "")[:4], "source": album.get("source") or "you",
                  "source_id": album.get("id"), "tracks": tr, "cover_url": album.get("cover")}
    for t in s.get("tracks") or []: t["edited"] = False
    _assign(s); _save(s)
    return s


def set_cuts(sid, key, cuts):
    s = load(sid)
    if s.get("state") == "filed": raise ValueError("this one is already in the archive")
    sd = next((x for x in s["sides"] if x["key"] == key), None)
    if not sd: raise LookupError("no side %s" % key)
    cuts = sorted(max(0.0, min(float(c), sd["secs"])) for c in cuts)
    if len(cuts) < 2: raise ValueError("a side needs a start and an end")
    if any(b - a < 3 for a, b in zip(cuts, cuts[1:])): raise ValueError("songs shorter than 3 seconds? Move a cut")
    sd["cuts"] = [round(c, 2) for c in cuts]; sd["start"], sd["end"] = sd["cuts"][0], sd["cuts"][-1]
    _titles(s); _save(s)
    return s


def set_titles(sid, titles):
    s = load(sid)
    for t, new in zip(s.get("tracks") or [], titles):
        title = str((new or {}).get("title") or "").strip()[:200]
        if title and title != t["title"]: t["title"], t["edited"] = title, True
        art = str((new or {}).get("artist") or "").strip()[:200]
        if art != t.get("artist"): t["artist"], t["edited"] = art, True
    _save(s)
    return s


def set_info(sid, info):
    s = load(sid)
    al = s.setdefault("album", {})
    for k in ("artist", "title", "year"):
        if k in info: al[k] = str(info[k] or "").strip()[:200 if k != "year" else 4]
    _save(s)
    return s


def remove_side(sid, key):
    """Record a side again: the old take goes to Arkstead's Trash (30 days)."""
    import decisions as D
    s = load(sid)
    if s.get("state") == "filed": raise ValueError("this one is already in the archive")
    sd = next((x for x in s["sides"] if x["key"] == key), None)
    if not sd: raise LookupError("no side %s" % key)
    if key != s["sides"][-1]["key"]: raise ValueError("only the last side can be recorded again")
    e = D.trash_put("%s/%s/%s" % (ROOT_REL, sid, sd["file"]), "Recorder", why="recording side %s again" % key)
    try: os.remove(os.path.join(_dir(sid), "Side %s.env" % key))
    except OSError: pass
    s["sides"].pop(); s["state"] = "editing" if s["sides"] else "recording"
    _assign(s); _save(s)
    return {"session": s, "trash_id": e["id"]}


PHOTO_ROLES = ("front", "back", "inside", "label-a", "label-b", "jcard", "other")


def add_photo(sid, role, rfile, n, ext):
    s = load(sid)
    if role not in PHOTO_ROLES: raise ValueError("unknown photo")
    ext = ext.lower().lstrip(".")
    if ext not in ("jpg", "jpeg", "png", "heic"): raise ValueError("a JPEG, PNG or HEIC photo, please")
    if n > 60 << 20: raise ValueError("that photo is over 60 MB")
    d = os.path.join(_dir(sid), "Photos"); os.makedirs(d, exist_ok=True)
    k = sum(1 for p in s["photos"] if p["role"] == role)
    name = "%s%s.%s" % (role, "-%d" % (k + 1) if k else "", "jpg" if ext == "jpeg" else ext)
    tmp = os.path.join(d, name + ".part"); left = n
    with open(tmp, "wb") as f:
        while left > 0:
            b = rfile.read(min(1 << 20, left))
            if not b: break
            f.write(b); left -= len(b)
    head = open(tmp, "rb").read(12)
    if not (head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n" or head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1")):
        os.remove(tmp); raise ValueError("that isn't a photo")
    os.replace(tmp, os.path.join(d, name))
    if ext == "heic":                                   # covers and players want JPEG
        jpg = os.path.join(d, os.path.splitext(name)[0] + ".jpg")
        subprocess.run(["sips", "-s", "format", "jpeg", os.path.join(d, name), "--out", jpg], capture_output=True)
        if os.path.isfile(jpg): name = os.path.basename(jpg)
    s["photos"].append({"role": role, "file": "Photos/" + name, "added": _now()})
    _save(s)
    return s


def photo_path(sid, name):
    full = os.path.realpath(os.path.join(_dir(sid), "Photos", os.path.basename(str(name))))
    if not os.path.isfile(full): raise LookupError("no such photo")
    return full


def side_path(sid, key):
    s = load(sid)
    sd = next((x for x in s["sides"] if x["key"] == key), None)
    if not sd: raise LookupError("no side %s" % key)
    return os.path.join(_dir(sid), sd["file"])


def view(sid):
    """The recording for the page: the level of each side squeezed to a drawable size."""
    s = load(sid)
    for sd in s["sides"]:
        env = _env(sid, sd["key"]); n = len(env); w = 1200
        step = max(1, n // w)
        sd["wave"] = [round(max(env[i:i + step]), 1) for i in range(0, n, step)] if n else []
        sd["wave_step"] = step * ENV_STEP
    s["job"] = _jobs.get(sid)
    s["folder_rel"] = "%s/%s" % (ROOT_REL, sid)
    s["dest"] = _dest(s)[0] if (s.get("album") or {}).get("artist") and (s.get("album") or {}).get("title") else None
    return s


# ---------------------------------------------------------------- into the archive
def _dest(s):
    import archiver, ruleset
    al = s["album"]; sd0 = s["sides"][0]
    rate = max(x.get("rate") or 48000 for x in s["sides"])
    tag = "%s 24-%s" % (MEDIA[s["medium"]], ("%g" % (rate / 1000)).rstrip("0").rstrip("."))
    rel = "Music/Analog/%s/%s" % (archiver.clean(al["artist"]), ruleset.album_folder(al["title"], al.get("year", ""), tag, al["artist"]))
    return rel, tag


def file_into_archive(sid):
    """Copy the songs into Music/Analog in the background. Progress shows on the page."""
    s = load(sid)
    al = s.get("album") or {}
    if s.get("state") == "filed": raise ValueError("this one is already in the archive")
    if not s["sides"]: raise ValueError("record a side first")
    if not al.get("artist") or not al.get("title"): raise ValueError("name the artist and the album first")
    if LIVE["state"] == "recording" and LIVE["session"] == sid: raise ValueError("stop recording first")
    if sid in _jobs and _jobs[sid].get("running"): raise ValueError("already being copied")
    rel, tag = _dest(s)
    if os.path.exists(os.path.join(ARCHIVE, rel)): raise ValueError("%s is already in the archive" % rel)
    _jobs[sid] = {"running": True, "done": 0, "total": len(s["tracks"]), "error": None, "dest": rel}
    threading.Thread(target=_file_job, args=(sid, rel, tag), daemon=True).start()
    return _jobs[sid]


def _run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0: raise RuntimeError((p.stderr or p.stdout).strip().splitlines()[-1][:300] if (p.stderr or p.stdout).strip() else "failed")
    return p


def _file_job(sid, rel, tag):
    import archiver, decisions as D
    job = _jobs[sid]
    dest = os.path.join(ARCHIVE, rel); part = dest + ".part"
    try:
        s = load(sid); al = s["album"]
        if os.path.exists(part): shutil.rmtree(part)
        os.makedirs(part)
        cover = None
        photos = s.get("photos") or []
        front = next((p for p in photos if p["role"] == "front" and p["file"].endswith((".jpg", ".png"))), None)
        if front:
            cover = os.path.join(part, "cover" + os.path.splitext(front["file"])[1])
            shutil.copy2(os.path.join(_dir(sid), front["file"]), cover)
        elif al.get("cover_url"):                            # no photo: the look-up's cover, when it has one
            try:
                import onlinelookup
                if onlinelookup.fetch_cover([{"cover": [al["cover_url"]], "score": 0, "source": al.get("source")}], os.path.join(part, "cover.jpg")):
                    cover = os.path.join(part, "cover.jpg")
            except Exception: pass
        extra = [p for p in photos if p is not front]
        if extra:
            os.makedirs(os.path.join(part, "Artwork"))
            for p in extra: shutil.copy2(os.path.join(_dir(sid), p["file"]), os.path.join(part, "Artwork", os.path.basename(p["file"])))
        total, n, made = len(s["tracks"]), 0, []
        for sd in s["sides"]:
            src = os.path.join(_dir(sid), sd["file"]); cuts = sd["cuts"]
            for k in range(len(cuts) - 1):
                t = s["tracks"][n]; n += 1
                a, b = cuts[k], cuts[k + 1]; d = b - a
                name = "%02d - %s.flac" % (n, archiver.clean(t["title"], 120))
                out = os.path.join(part, name)
                _run([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", "%.3f" % a, "-t", "%.3f" % d, "-i", src,
                      "-af", "afade=t=in:d=0.01,afade=t=out:st=%.3f:d=0.01" % max(0, d - 0.01), "-map_metadata", "-1",
                      "-c:a", "flac", "-sample_fmt", "s32", "-compression_level", "8", "-y", out])
                tags = ["TITLE=" + t["title"], "ARTIST=" + (t.get("artist") or al["artist"]), "ALBUMARTIST=" + al["artist"],
                        "ALBUM=" + al["title"], "TRACKNUMBER=%d" % n, "TRACKTOTAL=%d" % total, "MEDIA=%s" % MEDIA[s["medium"]],
                        "VINYL_POSITION=" + t["pos"] if s["medium"] == "vinyl" else "TAPE_POSITION=" + t["pos"],
                        "COMMENT=Recorded from %s with Arkstead" % MEDIA[s["medium"]].lower(), "MEDIA_ARCHIVE_RECORDING=" + sid]
                if al.get("year"): tags.append("DATE=" + al["year"])
                _run(["metaflac", "--remove-all-tags"] + ["--set-tag=" + x for x in tags] + [out])
                if cover: _run(["metaflac", "--import-picture-from=" + cover, out])
                _run(["flac", "-t", "--silent", out])
                made.append(name); job["done"] = n
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.rename(part, dest)
        for name in made:
            full = os.path.join(dest, name)
            _audit("recorded-song", source=sid, src_abs=os.path.join(_dir(sid)), dest_abs=full, sha256=archiver.sha256(full),
                   size=os.path.getsize(full), tags={"artist": al["artist"], "album": al["title"], "title": name})
        dec = D.log("recorder-file", sid, "%s — %s" % (al["artist"], al["title"]),
                    "%d song%s from the %s copied into %s" % (len(made), "" if len(made) == 1 else "s", s["medium"], rel),
                    undo={"folder": rel})
        s = load(sid); s["state"] = "filed"; s["filed"] = {"folder": rel, "at": _now(), "decision": dec["id"], "tag": tag}; _save(s)
        job.update(running=False, finished=_now())
        try:
            import media; threading.Thread(target=media.build, daemon=True).start()
        except Exception: pass
    except Exception as e:
        job.update(running=False, error=str(e))
        if os.path.isdir(part): shutil.rmtree(part, ignore_errors=True)        # only our own half-made copy


def undo_file(e):
    """Undo filing: the album folder goes to Arkstead's Trash; the recording is kept, ready to be filed again."""
    import decisions as D
    rel = e["undo"]["folder"]
    if not os.path.isdir(os.path.join(ARCHIVE, rel)): raise ValueError("%s isn't in the archive any more" % rel)
    t = D.trash_put(rel, "Recorder", why="undo: recording filed", decision=e["id"])
    try:
        s = load(e["item"]); s["state"] = "editing"; s.pop("filed", None); _save(s)
    except (LookupError, ValueError): pass
    try:
        import media; threading.Thread(target=media.build, daemon=True).start()
    except Exception: pass
    return "The album went to Arkstead's Trash (%s). The recording is kept, so it can be copied in again." % t["until"]


def discard(sid):
    """Set a recording aside: its folder goes to Arkstead's Trash for 30 days."""
    import decisions as D
    s = load(sid)
    if LIVE["state"] == "recording" and LIVE["session"] == sid: raise ValueError("stop recording first")
    t = D.trash_put("%s/%s" % (ROOT_REL, sid), "Recorder", why="recording set aside")
    al = s.get("album") or {}
    dec = D.log("recorder-discard", sid, "%s — %s" % (al.get("artist") or MEDIA[s["medium"]], al.get("title") or s["created"][:10]),
                "Recording set aside (in Arkstead's Trash until %s)" % t["until"], undo={"trash_id": t["id"]})
    return {"trash_id": t["id"], "decision": dec["id"]}

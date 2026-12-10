"""Speakers on the home network, for Arkstead's own pages and for plugins that asked for "speakers".

Browsers can't reach AirPlay (or DLNA, Sonos, Cast) speakers from a page, so the page sends its sound here, a piece at a
time, and Arkstead's server sends it on. AirPlay goes through speakers_airplay.py, which runs with the Python in
<data>/speakers-env where pyatv (MIT) is installed; Arkstead itself needs nothing extra.

One "send" can go to several speakers: each gets its own helper and its own little queue, so one slow speaker doesn't
hold up the others. AirPlay keeps about 2 s of sound in hand, so the room hears it that much after the page.
If the page stops sending for a few seconds (closed, asleep), the send stops by itself. Every start and stop is logged."""
import base64, json, os, queue, struct, subprocess, sys, threading, time, uuid

from paths import HERE, SYSTEM

ENV_PY = os.path.join(SYSTEM, "speakers-env", "bin", "python")
HELPER = os.path.join(HERE, "speakers_airplay.py")
# Never a command for people to type: the owner sets the parts up with one button (helperenv.py); docs/TV.md has the by-hand way.
SETUP = "Sending to AirPlay speakers needs a few free parts set up on this Mac first: the owner can do it with Set up AirPlay & Cast."
IDLE_STOP = 8.0             # seconds without sound from the page before a send stops itself
MAX_BEHIND = 2.5            # seconds of sound a speaker may fall behind before the oldest pieces are dropped

_lock = threading.Lock()
_found = {"t": 0.0, "list": []}
_sends = {}                 # send id -> Send
_spares = []                # helpers that have pyatv loaded and wait for a speaker (loading it takes seconds)
_warm_until = [0.0]         # keep one waiting until then (the Speakers list was looked at in the last 10 minutes)


def ready():
    import helperenv
    return os.path.exists(HELPER) and helperenv.status()["pyatv"]


def _env():
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def _spawn_spare():
    return subprocess.Popen([ENV_PY, "-I", HELPER, "wait"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=_env(), start_new_session=True)


def drop_spares():
    """Helpers loaded before the parts changed: let them go (new ones start with the new parts)."""
    with _lock:
        for p in _spares:
            try: p.terminate()
            except Exception: pass
        _spares[:] = []
        _found["t"] = 0


def warm():
    """Have one helper loaded and waiting, so Send starts in about a second."""
    if not ready(): return
    _warm_until[0] = time.time() + 600
    with _lock:
        _spares[:] = [p for p in _spares if p.poll() is None]
        if not _spares: _spares.append(_spawn_spare())


def _take_spare():
    with _lock:
        while _spares:
            p = _spares.pop(0)
            if p.poll() is None: return p
    return None


def find(fresh=False):
    """The AirPlay speakers on the network (cached for 20 s)."""
    if not ready(): return []
    warm()
    with _lock:
        if not fresh and time.time() - _found["t"] < 20: return list(_found["list"])
    out = []
    try:
        r = subprocess.run([ENV_PY, "-I", HELPER, "scan", "4"], capture_output=True, text=True, timeout=20, env=_env())
        for line in r.stdout.splitlines():
            try: m = json.loads(line)
            except ValueError: continue
            if m.get("t") == "speaker":
                out.append({"id": m["id"], "name": m.get("name") or m["id"], "model": m.get("model") or "", "kind": "airplay", "address": m.get("address") or "",
                            "computer": str(m.get("am") or "").startswith(("Mac", "iMac")),
                            "password": bool(m.get("password"))})
    except (OSError, subprocess.TimeoutExpired):
        pass
    out.sort(key=lambda s: (s["computer"], s["name"].lower()))
    with _lock: _found.update(t=time.time(), list=out)
    return list(out)


def _wav_header(rate):
    n = 0x7FFFFF00                                  # "very long": the sound keeps coming until the send stops
    return b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16) + b"data" + struct.pack("<I", n)


class Out:
    """One speaker of a send: its helper process, its queue and what it last said."""
    def __init__(self, send, spk, volume):
        self.send, self.spk = send, spk
        self.state, self.msg = "connecting", ""
        self.q = queue.Queue(); self.queued = 0
        self.p = _take_spare()
        if self.p:
            self.p.stdin.write((json.dumps({"id": spk["id"], "volume": volume, "address": spk.get("address") or ""}) + "\n").encode())
        else:
            args = [ENV_PY, "-I", HELPER, "stream", spk["id"], str(volume) if volume is not None else "-"] + ([spk["address"]] if spk.get("address") else [])
            self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env(),
                                      start_new_session=True)
        self.p.stdin.write(_wav_header(send.rate))
        threading.Thread(target=self._write, daemon=True, name="speaker-out").start()
        threading.Thread(target=self._read, daemon=True, name="speaker-in").start()

    def put(self, data):
        self.q.put(data); self.queued += len(data)
        limit = int(self.send.rate * 4 * MAX_BEHIND)
        while self.queued > limit:                  # fallen behind (speaker slow to start, or clocks drifting): drop the oldest
            try: old = self.q.get_nowait()
            except queue.Empty: break
            if old is None: self.q.put(None); break
            self.queued -= len(old)

    def _write(self):
        try:
            while True:
                d = self.q.get()
                if d is None: break
                self.queued -= len(d)
                self.p.stdin.write(d)
        except (OSError, ValueError):
            pass
        finally:
            try: self.p.stdin.close()
            except OSError: pass

    def _read(self):
        for line in self.p.stdout:
            try: m = json.loads(line)
            except ValueError: continue
            t = m.get("t")
            if t in ("connected", "playing"): self.state = "playing" if t == "playing" else "connecting"
            elif t == "error": self.state, self.msg = "error", str(m.get("msg") or "")[:200]
            elif t == "done" and self.state != "error": self.state = "stopped"
        if self.state not in ("error",): self.state = "stopped"

    def close(self):
        self.q.put(None)
        def end():
            try: self.p.wait(timeout=4)
            except subprocess.TimeoutExpired: self.p.kill()
        threading.Thread(target=end, daemon=True).start()


class Send:
    def __init__(self, owner, speakers, rate, volume):
        self.id, self.owner, self.rate = uuid.uuid4().hex[:10], owner, rate
        self.seq, self.last, self.started = 0, time.time(), time.time()
        self.outs = [Out(self, s, volume) for s in speakers]

    def status(self):
        return {"id": self.id, "secs": round(time.time() - self.started),
                "speakers": [{"id": o.spk["id"], "name": o.spk["name"], "state": o.state, "msg": o.msg} for o in self.outs]}


def _audit(what, **kw):
    try:
        import media; media.audit(what, **kw)
    except Exception:
        pass


def start(owner, ids, rate=48000, volume=None):
    if not ready(): raise RuntimeError(SETUP)
    ids = [str(i) for i in (ids or [])][:8]
    if not ids: raise ValueError("pick at least one speaker")
    known = {s["id"]: s for s in find()}
    if any(i not in known for i in ids): known = {s["id"]: s for s in find(fresh=True)}
    missing = [i for i in ids if i not in known]
    if missing: raise ValueError("that speaker isn't on the network right now")
    rate = int(rate or 48000)
    if not 8000 <= rate <= 192000: raise ValueError("odd sample rate")
    if volume is not None: volume = max(0.0, min(100.0, float(volume)))
    s = Send(owner, [known[i] for i in ids], rate, volume)
    warm()                                          # a fresh one waiting for the next speaker
    with _lock: _sends[s.id] = s
    _audit("speakers-start", owner=owner, speakers=", ".join(known[i]["name"] for i in ids))
    return s.status()


def send(owner, sid, seq, data):
    s = _sends.get(str(sid or ""))
    if not s or s.owner != owner: raise ValueError("that send isn't running")
    seq = int(seq or 0)
    if seq < s.seq: return s.status()                # a repeat: ignore
    s.seq = seq + 1; s.last = time.time()
    pcm = base64.b64decode(data or "")
    if len(pcm) % 4: pcm = pcm[:len(pcm) - len(pcm) % 4]
    for o in s.outs:
        if o.state not in ("error", "stopped"): o.put(pcm)
    return s.status()


def stop(owner, sid, why="stopped"):
    with _lock:
        s = _sends.get(str(sid or ""))
        if not s or (owner is not None and s.owner != owner): return {"ok": True}
        _sends.pop(s.id, None)
    for o in s.outs: o.close()
    _audit("speakers-stop", owner=s.owner, speakers=", ".join(o.spk["name"] for o in s.outs), why=why,
           secs=round(time.time() - s.started))
    return {"ok": True}


def stop_all(why):
    for sid, s in list(_sends.items()): stop(None, sid, why)


def status(owner, sid):
    s = _sends.get(str(sid or ""))
    if not s or s.owner != owner: return None
    return s.status()


def _watch():
    while True:
        time.sleep(2)
        if time.time() > _warm_until[0]:
            with _lock: idle, _spares[:] = list(_spares), []
            for p in idle:
                try: p.stdin.close()
                except OSError: pass
        for s in list(_sends.values()):
            if time.time() - s.last > IDLE_STOP: stop(None, s.id, why="the page stopped sending")
            elif all(o.state in ("error", "stopped") for o in s.outs) and time.time() - s.started > 10: stop(None, s.id, why="no speaker left")


threading.Thread(target=_watch, daemon=True, name="speakers-watch").start()


def ask(owner, fn, a):
    """What a plugin page (with "speakers") or Arkstead's own page asks for."""
    a = a or {}
    import features
    if not features.is_on("speakers"):
        off = "Speakers is turned off in Settings › Plugins & features."
        if fn == "speakers_list": return {"ready": False, "off": True, "setup": off, "speakers": []}
        if fn in ("speakers_stop", "speakers_status"): return {"ok": True} if fn == "speakers_stop" else None
        raise PermissionError(off)
    if fn == "speakers_list":
        found = [dict(s) for s in find(bool(a.get("fresh")))]
        import soundout
        for s in found: s["profile"] = soundout.profile_for("airplay:" + s["id"])     # its sound profile, if you gave it one
        return {"ready": ready(), "setup": "" if ready() else SETUP, "needs_setup": not ready(), "speakers": found}
    if fn == "speakers_start": return start(owner, a.get("ids"), a.get("rate"), a.get("volume"))
    if fn == "speakers_send": return send(owner, a.get("id"), a.get("seq"), a.get("data"))
    if fn == "speakers_stop": return stop(owner, a.get("id"))
    if fn == "speakers_status": return status(owner, a.get("id"))
    raise ValueError("Arkstead doesn't offer “%s”" % fn)

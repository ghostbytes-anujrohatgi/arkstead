"""Audio inputs on this Mac, shared by everything in Arkstead that records: Bring in › Recorder, and plugins
that asked for "audio:record" (Studio, later the DJ workstation).

- devices(): the inputs macOS has (USB audio interfaces, USB turntables, mixers with USB, the built-in mic) with
  how many inputs each has and its sample rate. Class-compliant interfaces (Focusrite, MOTU, Universal Audio,
  PreSonus, Zoom, Tascam, RØDE, Behringer…) show all their inputs. Knobs on the hardware (gain, phantom power,
  direct monitoring) stay on the hardware: macOS doesn't let apps read or change them.
- One ffmpeg reads one device. While it runs it hands back the level of every input, and it can write any of them
  to 24-bit FLAC files at the device's own rate: one input makes a mono file, two inputs a stereo file. Several
  files can be written at once (one per track in Studio).
- One owner at a time. A level meter can be taken over by someone else; a recording can't be interrupted by
  anyone but its owner.
- The meter stops by itself 20 s after nobody asked for levels (a page closed). A recording never stops by itself.
"""
import array, json, math, os, re, shutil, signal, subprocess, threading, time

try: import audioop                  # fast levels (Python 3.12); without it the same sums run in plain Python
except ImportError: audioop = None

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
STEP = 0.05                          # levels every 50 ms
MAX_INPUTS = 32
_lock = threading.RLock()
_eng = None                          # the running Engine
_seen = {"t": 0.0}
_devs = {"at": 0.0, "list": []}


def _db(v): return round(20 * math.log10(v / 32768), 1) if v > 0 else -90.0


# ---------------------------------------------------------------- devices
def devices(again=False):
    """[{index, name, rate, channels, builtin}]: channels is how many inputs the device has."""
    if not again and time.time() - _devs["at"] < 20: return _devs["list"]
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
                                            "channels": int(d.get("coreaudio_device_input") or 0) or None,
                                            "maker": d.get("coreaudio_device_manufacturer") or "",
                                            "usb": d.get("coreaudio_device_transport") == "coreaudio_device_type_usb"}
    except Exception:
        pass
    for d in devs:
        d.update(info.get(d["name"], {}))
        d["builtin"] = bool(re.search(r"microphone|built-in", d["name"], re.I)) and not d.get("usb")
        d["virtual"] = bool(re.search(r"blackhole|soundflower|loopback|zoomaudio|teams|aggregate", d["name"], re.I))
    _devs.update(at=time.time(), list=devs)
    return devs


def device(index):
    """The input with this number: from the list we have (asking macOS again takes seconds and can upset a running
    capture), and only if it isn't on that list, from a fresh look."""
    try: index = int(index)
    except (TypeError, ValueError): raise ValueError("pick an input")
    for lst in (_devs["list"] or devices(), lambda: devices(True)):
        d = next((x for x in (lst() if callable(lst) else lst) if x["index"] == index), None)
        if d: return d
    raise ValueError("that input isn't connected now")


def inputs_of(dev): return max(1, min(MAX_INPUTS, int(dev.get("channels") or 2)))


def check_inputs(dev, ins):
    """A track's inputs: one (mono) or two (stereo), counted from 0, on this device."""
    n = inputs_of(dev)
    try: ins = [int(x) for x in ins]
    except (TypeError, ValueError): raise ValueError("pick which inputs to record")
    if not 1 <= len(ins) <= 2 or any(not 0 <= x < n for x in ins) or len(set(ins)) != len(ins):
        raise ValueError("%s has inputs 1 to %d" % (dev["name"], n))
    return ins


# ---------------------------------------------------------------- levels
class Meter:
    """Levels from 16-bit PCM with n inputs: the peak of each input, held 1.5 s, clipping per input, and for each
    group of inputs (one per file written) its loudness every 50 ms."""
    def __init__(self, prate, n, groups=()):
        self.n, self.groups = n, [list(g) for g in groups]
        self.win = max(1, int(prate * STEP))
        self.size = self.win * n * 2
        self.peak, self.hold, self.clips = [-90.0] * n, [-90.0] * n, [0] * n
        self.envs = [array.array("f") for _ in self.groups]
        self.ticks, self.buf = 0, b""

    def feed(self, b):
        self.buf += b
        while len(self.buf) >= self.size:
            chunk, self.buf = self.buf[:self.size], self.buf[self.size:]
            a = array.array("h"); a.frombytes(chunk)
            ms = [0.0] * self.n
            for c in range(self.n):
                ch = a[c::self.n] if self.n > 1 else a
                if audioop:
                    bb = ch.tobytes(); pk = audioop.max(bb, 2); r = audioop.rms(bb, 2)
                else:
                    pk = max(max(ch), -min(ch)); r = (sum(x * x for x in ch) / len(ch)) ** 0.5
                if pk >= 32700: self.clips[c] += 1
                self.peak[c] = _db(pk); ms[c] = r * r
            self.ticks += 1
            self.hold = list(self.peak) if self.ticks % 30 == 0 else [max(h, p) for h, p in zip(self.hold, self.peak)]
            for g, e in zip(self.groups, self.envs): e.append(_db((sum(ms[c] for c in g) / len(g)) ** 0.5))

    @property
    def secs(self): return round(self.ticks * STEP, 2)


def envelope_of(path):
    """The loudness every 50 ms of a whole file, and how often it clipped (a side recorded somewhere else)."""
    p = subprocess.Popen([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path, "-ac", "2", "-ar", "48000",
                          "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"], stdout=subprocess.PIPE)
    m = Meter(48000, 2, [[0, 1]])
    while True:
        b = p.stdout.read(1 << 20)
        if not b: break
        m.feed(b)
    p.wait()
    return m


def wave(env, points=1200):
    """A short loudness outline for drawing (the louder of each stretch)."""
    n = len(env)
    if not n: return [], STEP
    k = max(1, math.ceil(n / points))
    return [round(max(env[i:i + k]), 1) for i in range(0, n, k)], round(k * STEP, 3)


# ---------------------------------------------------------------- the engine
class Engine:
    """ffmpeg reading one device: levels of all its inputs, and optionally files [{path, inputs}]."""
    def __init__(self, owner, label, dev, outputs=()):
        self.owner, self.label, self.dev = owner, label, dev
        self.n, self.rate = inputs_of(dev), int(dev.get("rate") or 48000)
        self.prate = min(self.rate, 48000)
        self.outputs = [dict(o, inputs=check_inputs(dev, o["inputs"])) for o in outputs]
        self.error, self.t0, self.started = None, None, time.time()
        cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "avfoundation", "-i", ":%d" % dev["index"]]
        k = len(self.outputs)
        if k:
            fc = "[0:a]asplit=%d%s" % (k + 1, "".join("[s%d]" % i for i in range(k + 1)))
            for i, o in enumerate(self.outputs):
                ins = o["inputs"]
                fc += (";[s%d]pan=mono|c0=c%d[o%d]" % (i, ins[0], i)) if len(ins) == 1 else \
                      (";[s%d]pan=stereo|c0=c%d|c1=c%d[o%d]" % (i, ins[0], ins[1], i))
            fc += ";[s%d]aresample=%d,aformat=sample_fmts=s16[m]" % (k, self.prate)
            cmd += ["-filter_complex", fc]
            for i, o in enumerate(self.outputs):
                os.makedirs(os.path.dirname(o["path"]), exist_ok=True)
                cmd += ["-map", "[o%d]" % i, "-c:a", "flac", "-sample_fmt", "s32", "-ar", str(self.rate),
                        "-compression_level", "5", "-y", o["path"]]
            cmd += ["-map", "[m]", "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
        else:
            cmd += ["-map", "0:a", "-ac", str(self.n), "-ar", str(self.prate), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
        self.meter = Meter(self.prate, self.n, [o["inputs"] for o in self.outputs])
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.t = threading.Thread(target=self._read, daemon=True); self.t.start()
        threading.Thread(target=self._errs, daemon=True).start()

    @property
    def recording(self): return bool(self.outputs)

    def alive(self): return self.p.poll() is None

    def _errs(self):
        err = self.p.stderr.read().decode("utf-8", "replace").strip()
        self.p.wait()
        if err and self.p.returncode not in (0, 255): self.error = err.splitlines()[-1][:300]

    def _read(self):
        while True:
            b = self.p.stdout.read(self.meter.size)
            if not b: break
            if self.t0 is None: self.t0 = time.time() - STEP        # when the first sound was heard (same clock as the page)
            self.meter.feed(b)

    def stop(self):
        try: self.p.send_signal(signal.SIGINT)        # ffmpeg finishes each FLAC (its header gets the length)
        except Exception: pass
        try: self.p.wait(15)
        except subprocess.TimeoutExpired: self.p.kill(); self.p.wait(5)
        self.t.join(5)

    def results(self):
        """Per file written: its inputs, length, how often it clipped, its loudest peak, and its loudness outline."""
        out = []
        for o, env in zip(self.outputs, self.meter.envs):
            clips = max(self.meter.clips[c] for c in o["inputs"])
            w, ws = wave(env)
            out.append(dict(o, secs=probe_secs(o["path"]) or round(len(env) * STEP, 2), clips=clips, rate=self.rate,
                            channels=len(o["inputs"]), loudest=round(max(env), 1) if len(env) else -90.0, wave=w, wave_step=ws, env=env))
        return out


def probe_secs(path):
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=30).stderr
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
        return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2) if m else None
    except Exception:
        return None


def _free_gb(path):
    try: st = os.statvfs(path); return round(st.f_bavail * st.f_frsize / 1e9, 1)
    except OSError: return None


def status(owner=None, touch=True):
    """What the input is doing. Levels are only given to the owner of the meter (or to anyone when owner is None)."""
    if touch: _seen["t"] = time.time()
    e = _eng
    if not e: return {"state": "idle", "owner": None, "levels": [], "secs": 0.0}
    mine = owner is None or e.owner == owner
    st = {"state": ("recording" if e.recording else "monitor") if e.alive() or e.t.is_alive() else "stopped",
          "owner": e.owner, "by": e.label, "mine": mine, "device": e.dev["name"], "device_index": e.dev["index"],
          "inputs": e.n, "rate": e.rate, "secs": e.meter.secs if e.recording else 0.0, "error": e.error}
    if mine:
        m = e.meter
        st["levels"] = [{"db": m.peak[c], "hold": m.hold[c], "clips": m.clips[c]} for c in range(e.n)]
        st["t0"] = round(e.t0 * 1000) if e.t0 else None
        st["files"] = [{"inputs": o["inputs"], "tag": o.get("tag")} for o in e.outputs]
    else:
        st["levels"] = []
    return st


def monitor(owner, label, on, index=None):
    """Levels of every input of a device, without recording. Someone else's recording is never interrupted."""
    global _eng
    with _lock:
        if _eng and _eng.recording and _eng.alive(): return status(owner)
        if _eng and (on or _eng.owner == owner):
            _eng.stop(); _eng = None
        if on and index is not None and index != "":
            _eng = Engine(owner, label, device(index))
    return status(owner)


def record(owner, label, index, outputs, need_gb=1.0):
    """Start writing files [{path, inputs, tag?}] from one device."""
    global _eng
    with _lock:
        if _eng and _eng.recording and _eng.alive():
            raise ValueError("%s is recording right now" % ("Already recording" if _eng.owner == owner else _eng.label))
        if not outputs: raise ValueError("nothing to record: pick at least one track")
        free = _free_gb(os.path.dirname(outputs[0]["path"]) if os.path.isdir(os.path.dirname(outputs[0]["path"])) else "/")
        if free is not None and free < need_gb: raise ValueError("only %.1f GB free on that drive" % free)
        dev = device(index)
        if _eng: _eng.stop(); _eng = None
        _eng = Engine(owner, label, dev, outputs)
        time.sleep(0.3)
        if not _eng.alive():
            _eng.t.join(1); time.sleep(0.2)
            err = _eng.error or "the input didn't start"; _eng = None
            raise ValueError(err)
    return status(owner)


def stop(owner, monitor_after=True):
    """Stop a recording. Returns the engine (its results()) and starts the meter again on the same device."""
    global _eng
    with _lock:
        e = _eng
        if not e or not e.recording or e.owner != owner: raise ValueError("not recording")
        e.stop(); _eng = None
        if monitor_after:
            try: _eng = Engine(owner, e.label, e.dev)
            except Exception: _eng = None
    return e


def _watch():
    while True:
        time.sleep(5)
        with _lock:
            e = _eng
            if e and not e.recording and time.time() - _seen["t"] > 20:
                globals()["_eng"] = None
                try: e.stop()
                except Exception: pass


threading.Thread(target=_watch, daemon=True, name="audioin-watch").start()


# ---------------------------------------------------------------- mixing files down (Studio)
def mixdown(tracks, out, rate=48000, log=None):
    """Mix files into one stereo 24-bit FLAC. tracks: [{path, gain_db, pan (-1..1), start (seconds into the file
    that line up with the start of the mix; below 0 = the file starts later)}]."""
    if not tracks: raise ValueError("nothing to mix: every track is muted or empty")
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error"]
    fc = []
    for i, t in enumerate(tracks):
        cmd += ["-i", t["path"]]
        g = max(-60.0, min(12.0, float(t.get("gain_db") or 0)))
        p = max(-1.0, min(1.0, float(t.get("pan") or 0)))
        st = float(t.get("start") or 0)
        chain = "[%d:a]aformat=sample_fmts=fltp,aresample=%d" % (i, rate)
        chain += (",atrim=start=%.4f,asetpts=PTS-STARTPTS" % st) if st > 0 else (",adelay=%d:all=1" % round(-st * 1000)) if st < 0 else ""
        if t.get("channels") == 2:          # a stereo track: balance
            chain += ",pan=stereo|c0=%.4f*c0|c1=%.4f*c1" % (min(1, 1 - p), min(1, 1 + p))
        else:                               # a mono track: placed left to right, same loudness all the way
            th = (p + 1) * math.pi / 4
            chain += ",pan=stereo|c0=%.4f*c0|c1=%.4f*c0" % (math.cos(th) * math.sqrt(2), math.sin(th) * math.sqrt(2))
        chain += ",volume=%.2fdB[t%d]" % (g, i)
        fc.append(chain)
    fc.append("%samix=inputs=%d:duration=longest:normalize=0[mix]" % ("".join("[t%d]" % i for i in range(len(tracks))), len(tracks)))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    part = out + ".part.flac"
    cmd += ["-filter_complex", ";".join(fc), "-map", "[mix]", "-c:a", "flac", "-sample_fmt", "s32", "-ar", str(rate), "-y", part]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        try: os.remove(part)
        except OSError: pass
        raise RuntimeError("the mix didn't work: " + (r.stderr.strip().splitlines() or ["ffmpeg failed"])[-1][:300])
    os.replace(part, out)
    m = envelope_of(out)
    w, ws = wave(m.envs[0])
    return {"secs": probe_secs(out), "clips": max(m.clips), "loudest": round(max(m.envs[0]), 1) if len(m.envs[0]) else -90.0, "wave": w, "wave_step": ws}

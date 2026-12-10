"""Show on TV: a karaoke song with its lyrics on a TV, while the phone (or Mac) that started it stays the remote.

Four ways, all on the home network only (nothing is hosted anywhere, nothing goes outside the house):
  airplay   Apple TVs and Macs that take AirPlay video. The picker sends these through the phone's own AirPlay
            picker (iPhone or Mac Safari plays Arkstead's video; no pairing). Telling the Apple TV straight from the
            server (pyatv play_url, after pairing) is kept here, but tested on tvOS it accepts the request and never
            loads the video, so the picker doesn't offer it.
  cast      Google Cast screens (Chromecast, Google TV, TVs with Cast built in), told by the server with pychromecast to
            play the video in Google's Default Media Receiver. No Cast web SDK, no Google account.
  dlna      Smart TVs that are DLNA/UPnP media renderers (Samsung, LG, Sony, Philips...): found with SSDP, told with
            AVTransport SetAVTransportURI + Play. They get one MPEG-TS file, which they like better than HLS.
  browser   any TV with a web browser opens the TV page (/tv/<token>): it plays the song itself, draws the lyrics, and is
            the only way the TV shows live scores and mic waves (a video can't carry what is sung right now).

The video: the lyric pictures are drawn with macOS's own text drawing (tvframes.js, JavaScript for Automation and
AppKit), then ffmpeg makes an HLS stream from them and the song's sound. Each song's video goes in
<archive>/_Plugin Files/<plugin>/TV/<session>/<n>/ and is deleted when the next song starts, when the TV is stopped,
and when Arkstead starts. Apple TV pairings are kept in Arkstead's data folder (tv-pairings.json), never in the archive.
"""
import json, os, re, secrets, shutil, socket, subprocess, threading, time, urllib.parse, urllib.request
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from paths import ARCHIVE, HERE, SYSTEM

ENV_PY = os.path.join(SYSTEM, "speakers-env", "bin", "python")
HELPER = os.path.join(HERE, "tv_helper.py")
FRAMES_JS = os.path.join(HERE, "tvframes.js")
PAIRS = os.path.join(SYSTEM, "tv-pairings.json")
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
W, H, STEP, SEG = 1280, 720, 0.2, 4         # picture size, wipe step (s), HLS segment length (s)
# Never a command for people to type: the owner sets the parts up with one button (helperenv.py); docs/TV.md has the by-hand way.
SETUP = "Apple TV and Google Cast need a few free parts set up on this Mac first: the owner can do it with Set up AirPlay & Cast."
LOOK_AGAIN = "Couldn't finish looking for TVs. Look again."

_lock = threading.RLock()
S = {"s": None}                             # the one TV session: see start()
_found = {"t": 0.0, "list": [], "notes": []}


def _now(): return time.time()


# ---------------------------------------------------------------- the helper (pyatv + pychromecast, in speakers-env)
class _Helper:
    def __init__(self):
        self.p, self.n, self.wait, self.lk = None, 0, {}, threading.Lock()

    def _up(self):
        if self.p and self.p.poll() is None: return
        import helperenv
        if not helperenv.status()["pyatv"]: raise RuntimeError(SETUP)
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        self.p = subprocess.Popen([ENV_PY, "-I", HELPER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=env, start_new_session=True, text=True, bufsize=1)
        first = self.p.stdout.readline()
        if "ready" not in first: raise RuntimeError("the TV helper didn't start: " + (first or "no answer").strip()[:200])
        threading.Thread(target=self._read, args=(self.p,), daemon=True, name="tv-helper").start()

    def _read(self, p):
        for line in p.stdout:
            try: m = json.loads(line)
            except ValueError: continue
            w = self.wait.get(m.get("n"))
            if w: w[1].update(m); w[0].set()
        for w in list(self.wait.values()): w[1].setdefault("error", "the TV helper stopped"); w[0].set()

    def ask(self, timeout=30, **req):
        with self.lk:
            self._up()
            self.n += 1; n = self.n
            ev, box = threading.Event(), {}
            self.wait[n] = (ev, box)
            self.p.stdin.write(json.dumps(dict(req, n=n)) + "\n"); self.p.stdin.flush()
        try:
            if not ev.wait(timeout): raise TimeoutError("the TV didn't answer")
        finally: self.wait.pop(n, None)
        if box.get("error"): raise RuntimeError(_plain_err(box["error"]))
        return box

    def stop(self):
        if self.p and self.p.poll() is None:
            try: self.p.terminate()
            except Exception: pass


HELP = _Helper()


def _plain_err(msg):
    """The helper's error without a Python class name in front ("TimeoutError: " alone says nothing to people)."""
    m = re.match(r"^\s*[A-Za-z_.]*(?:Error|Exception|Timeout|Exit)\w*:\s*(.*)$", str(msg or ""), re.S)
    if not m: return str(msg or "") or "The TV didn't answer. Try again."
    rest = m.group(1).strip()
    return rest if rest and len(rest) > 3 else "The TV didn't answer in time. Try again."


def _pairs():
    try: return json.load(open(PAIRS))
    except Exception: return {}


def _save_pairs(d):
    tmp = PAIRS + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f)
    os.chmod(tmp, 0o600); os.replace(tmp, PAIRS)


# ---------------------------------------------------------------- DLNA / UPnP (plain Python, no extra parts)
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
CMS = "urn:schemas-upnp-org:service:ConnectionManager:1"


def _private(ip):
    return bool(re.match(r"(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)", ip or ""))


def _soap(url, service, action, args=(), timeout=6):
    body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:%s xmlns:u="%s">%s</u:%s></s:Body></s:Envelope>'
            % (action, service, "".join("<%s>%s</%s>" % (k, escape(str(v)), k) for k, v in args), action))
    req = urllib.request.Request(url, body.encode(), {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": '"%s#%s"' % (service, action)})
    try:
        return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        m = re.search(r"<errorDescription>(.*?)</errorDescription>", txt)
        raise RuntimeError("the TV said no: %s" % (m.group(1) if m else e.reason))


def _tag(xml, name):
    m = re.search(r"<(?:\w+:)?%s>(.*?)</(?:\w+:)?%s>" % (name, name), xml, re.S)
    return m.group(1) if m else ""


def dlna_scan(secs=2.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)       # stays on the home network
    s.settimeout(0.4)
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           "ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n").encode()
    locs = {}
    try:
        s.sendto(msg, ("239.255.255.250", 1900))
        end = _now() + secs
        while _now() < end:
            try: data, addr = s.recvfrom(4096)
            except socket.timeout: continue
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if not m: continue
            loc = m.group(1).decode("ascii", "replace")
            host = urllib.parse.urlparse(loc).hostname or ""
            if host == addr[0] and _private(host): locs[loc] = addr[0]      # only the device's own address, only at home
    finally: s.close()
    out = []
    for loc, ip in locs.items():
        try:
            xml = urllib.request.urlopen(loc, timeout=3).read().decode("utf-8", "replace")
            root = ET.fromstring(xml)
            ns = {"d": "urn:schemas-upnp-org:device-1-0"}
            dev = root.find("d:device", ns)
            base = (root.findtext("d:URLBase", "", ns) or loc).strip()
            avt = cms = None
            for svc in root.iter("{urn:schemas-upnp-org:device-1-0}service"):
                st = svc.findtext("d:serviceType", "", ns)
                if st.startswith("urn:schemas-upnp-org:service:AVTransport:"): avt = urllib.parse.urljoin(base, svc.findtext("d:controlURL", "", ns))
                if st.startswith("urn:schemas-upnp-org:service:ConnectionManager:"): cms = urllib.parse.urljoin(base, svc.findtext("d:controlURL", "", ns))
            if not avt: continue
            video = None
            if cms:
                try: video = "video/" in _soap(cms, CMS, "GetProtocolInfo", timeout=3)
                except Exception: video = None
            if video is False: continue                # a speaker: it can't show pictures
            out.append({"kind": "dlna", "id": dev.findtext("d:UDN", loc, ns), "name": dev.findtext("d:friendlyName", "TV", ns),
                        "model": dev.findtext("d:modelName", "", ns), "address": ip, "control": avt})
        except Exception:
            continue
    return out


def _hms(t):
    t = max(0, int(t)); return "%d:%02d:%02d" % (t // 3600, t // 60 % 60, t % 60)


def _secs(h):
    try:
        p = [float(x) for x in (h or "0").split(":")]
        return p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else 0.0
    except ValueError: return 0.0


def dlna_play(tg, url, title):
    meta = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"><item id="0" parentID="-1" restricted="1"><dc:title>%s</dc:title>'
            '<upnp:class>object.item.videoItem</upnp:class><res protocolInfo="http-get:*:video/mp2t:*">%s</res></item></DIDL-Lite>'
            % (escape(title or "Karaoke"), escape(url)))
    try: _soap(tg["control"], AVT, "Stop", [("InstanceID", 0)], timeout=3)
    except Exception: pass
    _soap(tg["control"], AVT, "SetAVTransportURI", [("InstanceID", 0), ("CurrentURI", url), ("CurrentURIMetaData", meta)])
    _soap(tg["control"], AVT, "Play", [("InstanceID", 0), ("Speed", 1)])


def dlna_control(tg, do, t=0):
    if do == "play": _soap(tg["control"], AVT, "Play", [("InstanceID", 0), ("Speed", 1)])
    elif do == "pause": _soap(tg["control"], AVT, "Pause", [("InstanceID", 0)])
    elif do == "stop": _soap(tg["control"], AVT, "Stop", [("InstanceID", 0)])
    elif do == "seek": _soap(tg["control"], AVT, "Seek", [("InstanceID", 0), ("Unit", "REL_TIME"), ("Target", _hms(t))])


def dlna_status(tg):
    pos = _soap(tg["control"], AVT, "GetPositionInfo", [("InstanceID", 0)], timeout=3)
    st = _soap(tg["control"], AVT, "GetTransportInfo", [("InstanceID", 0)], timeout=3)
    state = _tag(st, "CurrentTransportState").lower()
    return {"t": _secs(_tag(pos, "RelTime")), "playing": state == "playing", "state": state, "buffering": state == "transitioning"}


# ---------------------------------------------------------------- finding screens
def _note(n):
    """A helper's note in everyday words, or None when it needs no words of its own (never an exception's class name)."""
    if isinstance(n, dict):
        part, typ, msg = n.get("part"), str(n.get("type") or ""), str(n.get("msg") or "")
    else:
        part, typ, msg = "", "", str(n or "")
    if "pychromecast" in msg or (part == "cast" and typ in ("ModuleNotFoundError", "ImportError")): return None     # shown as "set up" instead
    if part == "cast": return "Couldn't finish looking for Google Cast screens. Look again."
    if part == "airplay": return "Couldn't finish looking for Apple TVs. Look again."
    if msg == SETUP: return None
    return LOOK_AGAIN


def screens(fresh=False, own_ips=()):
    """Every screen on the home network that can show the karaoke video, from every protocol at once (cached 30 s).
    setup: "" | "missing" (no AirPlay & Cast parts on this Mac) | "no-cast" (Google Cast's part is missing).
    A scan that found nothing and had trouble is tried once more: the helper's first scan, while it is still
    loading pyatv and starting Cast discovery, often runs out of time."""
    import helperenv
    with _lock:
        if not fresh and _now() - _found["t"] < 30: return {"screens": _found["list"], "notes": _found["notes"], "setup": _found.get("setup", "")}
    hs = helperenv.status()
    setup = hs["needed"]
    got, raw = [], []
    for attempt in (1, 2):
        got, raw = [], []
        box = {}
        th = threading.Thread(target=lambda: box.update(d=dlna_scan()), daemon=True); th.start()
        if hs["pyatv"]:
            try:
                r = HELP.ask(timeout=45, op="scan", secs=4)        # the first one also loads pyatv and starts Cast discovery
                got += r.get("screens") or []; raw += r.get("notes") or []
            except Exception as e: raw.append({"part": "", "type": type(e).__name__, "msg": str(e)})
        th.join(8)
        got += box.get("d") or []
        if got or not raw or attempt == 2: break
        if all(_note(n) is None for n in raw): break                 # only "set it up": looking again won't help
    notes = []
    for n in raw:
        t = _note(n)
        if t and t not in notes: notes.append(t)
    pairs = _pairs()
    seen, out = set(), []
    for g in got:
        if g.get("address") in own_ips: continue           # this Mac itself
        if (g["kind"], g["id"]) in seen: continue
        if g["kind"] == "cast" and g.get("audio_only") is not False: continue   # speakers and streamers with Cast, or not sure yet
        seen.add((g["kind"], g["id"]))
        if g["kind"] == "airplay": g["paired"] = g["id"] in pairs; g["needs_pair"] = g.get("pairing") == "Mandatory" and not g["paired"]
        out.append(g)
    out.sort(key=lambda g: ({"airplay": 0, "cast": 1, "dlna": 2}.get(g["kind"], 3), g["name"].lower()))
    with _lock: _found.update(t=_now(), list=out, notes=notes, setup=setup)
    return {"screens": out, "notes": notes, "setup": setup}


def _screen(kind, ident):
    for g in _found["list"]:
        if g["kind"] == kind and g["id"] == ident: return dict(g)
    return None


def pair(ident, pin=None):
    g = _screen("airplay", ident)
    if not g: raise LookupError("look for screens again first")
    r = HELP.ask(timeout=40, op="pair", kind="airplay", id=ident, address=g.get("address"), pin=pin)
    if pin is not None and r.get("creds"):
        d = _pairs(); d[ident] = r["creds"]; _save_pairs(d)
        for x in _found["list"]:
            if x["id"] == ident: x["paired"], x["needs_pair"] = True, False
    return {"ok": True, "paired": pin is not None, "needs_pin": r.get("needs_pin", True)}


# ---------------------------------------------------------------- the video
def _rgba(h, a=1.0): return [int(h[1:3], 16) / 255, int(h[3:5], 16) / 255, int(h[5:7], 16) / 255, a]


def timeline(lines, offset_ms, dur):
    """[(seconds, state)] where state is (current line, sung fraction), for a timed lyric. Words with their own times
    wipe word by word; otherwise the wipe takes a guess from the line's length and the gap to the next line."""
    L = [(float(x[0]) - offset_ms / 1000.0, x[1] or "", x[2] if len(x) > 2 else None) for x in lines if x and x[0] is not None]
    L.sort(key=lambda x: x[0])
    pts = [(0.0, (-1, 0.0))]
    for i, (s, text, words) in enumerate(L):
        nxt = L[i + 1][0] if i + 1 < len(L) else min(dur, s + 8)
        if not text.strip(): pts.append((s, (i, 1.0))); continue
        if words:
            total = len(text) or 1
            pos = 0
            for wt, w in words:
                k = text.find(w, pos); pos = (k if k >= 0 else pos) + len(w)
                pts.append((float(wt) - offset_ms / 1000.0, (i, 0.0)))
                pts.append((float(wt) - offset_ms / 1000.0 + 0.001, (i, min(1.0, pos / total))))
            continue
        wd = max(0.8, min(nxt - s - 0.15, max(1.5, len(text) * 0.085)))
        k, t = 0, s
        while t < s + wd:
            pts.append((t, (i, round(min(1.0, (t - s) / wd), 3))))
            k += 1; t = s + k * STEP
        pts.append((s + wd, (i, 1.0)))
    pts = sorted([p for p in pts if p[0] >= 0], key=lambda p: p[0])
    out = []
    for t, st in pts:
        if out and abs(out[-1][0] - t) < 0.05: out[-1] = (out[-1][0], st); continue
        if out and out[-1][1] == st: continue
        out.append((t, st))
    return L, out


def frame_items(L, st, title, artist, overlay):
    i, frac = st
    dim, mid, white, gold = [1, 1, 1, .38], [1, 1, 1, .68], [1, 1, 1, .94], _rgba("#ffd166")
    it = [{"t": "text", "s": "%s%s" % (title, " · " + artist if artist else ""), "x": 40, "y": 40, "size": 20, "color": [1, 1, 1, .55], "align": "left", "maxw": 760}]
    if i < 0:
        it += [{"t": "text", "s": title, "x": W / 2, "y": 300, "size": 58, "bold": True, "color": white},
               {"t": "text", "s": artist, "x": W / 2, "y": 370, "size": 32, "color": mid}]
        if L: it.append({"t": "text", "s": L[0][1], "x": W / 2, "y": 470, "size": 34, "color": dim})
    else:
        if i > 0: it.append({"t": "text", "s": L[i - 1][1], "x": W / 2, "y": 250, "size": 34, "color": dim})
        it.append({"t": "text", "s": L[i][1] or "♪", "x": W / 2, "y": 340, "size": 58, "bold": True, "color": white, "wipe": frac, "hi": gold})
        for k, y in ((1, 430), (2, 495)):
            if i + k < len(L): it.append({"t": "text", "s": L[i + k][1], "x": W / 2, "y": y, "size": 36 if k == 1 else 30, "color": mid if k == 1 else dim})
    if overlay and (overlay.get("next") or overlay.get("qr")):
        nx = overlay.get("next") or []
        h = 150 if overlay.get("qr") else 40 + 30 * max(1, len(nx))
        x0, y0, bw = W - 24 - 360, H - 24 - h, 360
        it.append({"t": "box", "x": x0, "y": y0, "w": bw, "h": h, "color": [.06, .067, .094, .9], "r": 14})
        tw = bw - (130 if overlay.get("qr") else 30)
        it.append({"t": "text", "s": "UP NEXT" if nx else "SING NEXT", "x": x0 + 16, "y": y0 + 22, "size": 14, "bold": True, "color": gold, "align": "left"})
        for k, e in enumerate(nx[:3]):
            it.append({"t": "text", "s": e, "x": x0 + 16, "y": y0 + 50 + 26 * k, "size": 19 if k == 0 else 16, "bold": k == 0,
                       "color": white if k == 0 else mid, "align": "left", "maxw": tw})
        if not nx: it.append({"t": "text", "s": "Scan to add your song", "x": x0 + 16, "y": y0 + 50, "size": 17, "color": white, "align": "left", "maxw": tw})
        if overlay.get("join"): it.append({"t": "text", "s": overlay["join"], "x": x0 + 16, "y": y0 + h - 18, "size": 13, "color": mid, "align": "left", "maxw": tw})
        if overlay.get("qr"): it.append({"t": "qr", "x": x0 + bw - 122, "y": y0 + 14, "size": 108, "rows": overlay["qr"]})
    return it


def _render(job):
    """Draw the pictures, then make the HLS video (and the one-file .ts for DLNA TVs). Runs in its own thread."""
    d, fr = job["dir"], os.path.join(job["dir"], "frames")
    try:
        os.makedirs(fr, exist_ok=True)
        L, tl = timeline(job["lines"], job.get("offset", 0), job["dur"])
        pics, cache = [], {}
        for t, st in tl:
            if st not in cache: cache[st] = "f%05d.png" % len(cache)
            pics.append((t, cache[st]))
        jobs = [{"file": f, "items": frame_items(L, st, job["title"], job["artist"], job.get("overlay"))} for st, f in cache.items()]
        n = max(1, min(4, len(jobs) // 60 + 1))                 # a few drawers side by side
        procs = []
        for k in range(n):
            part = jobs[k::n]
            sp = os.path.join(fr, "spec%d.json" % k)
            with open(sp, "w") as f: json.dump({"w": W, "h": H, "out": fr, "frames": part}, f)
            procs.append(subprocess.Popen(["/usr/bin/osascript", "-l", "JavaScript", FRAMES_JS, sp], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
        for p in procs:
            _, err = p.communicate(timeout=600)
            if p.returncode: raise RuntimeError("couldn't draw the lyrics: " + err.decode("utf-8", "replace")[-300:])
            if job.get("cancel"): return
        with open(os.path.join(fr, "list.txt"), "w") as f:
            for k, (t, name) in enumerate(pics):
                nt = pics[k + 1][0] if k + 1 < len(pics) else job["dur"] + 1
                f.write("file '%s'\nduration %.3f\n" % (name, max(0.05, nt - t)))
            f.write("file '%s'\n" % pics[-1][1])
        cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", os.path.join(fr, "list.txt"),
               "-i", job["song"], "-map", "0:v", "-map", "1:a", "-r", "10", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
               "-crf", "23", "-pix_fmt", "yuv420p", "-g", str(SEG * 10), "-keyint_min", str(SEG * 10), "-sc_threshold", "0",
               "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000", "-shortest",
               "-f", "hls", "-hls_time", str(SEG), "-hls_list_size", "0", "-hls_playlist_type", "event",
               "-hls_segment_filename", os.path.join(d, "s%04d.ts"), os.path.join(d, "index.m3u8")]
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        job["proc"] = p
        _, err = p.communicate()
        if job.get("cancel"): return
        if p.returncode: raise RuntimeError("couldn't make the video: " + err.decode("utf-8", "replace")[-300:])
        with open(os.path.join(d, "video.ts.part"), "wb") as out:         # DLNA TVs get one plain MPEG-TS file
            for s in sorted(x for x in os.listdir(d) if re.fullmatch(r"s\d{4}\.ts", x)):
                with open(os.path.join(d, s), "rb") as f: shutil.copyfileobj(f, out)
        os.replace(os.path.join(d, "video.ts.part"), os.path.join(d, "video.ts"))
        job["done"] = True
    except Exception as e:
        job["error"] = str(e)
    finally:
        shutil.rmtree(fr, ignore_errors=True)


def segments(job):
    try: txt = open(os.path.join(job["dir"], "index.m3u8")).read()
    except OSError: return 0, False
    return txt.count("#EXTINF"), "#EXT-X-ENDLIST" in txt


# ---------------------------------------------------------------- the session
def _tv_root(pid): return os.path.join(ARCHIVE, "_Plugin Files", pid, "TV")


def clean_all(pid="karaoke"):
    """At start: no video is left over from before (they're only for the song that was on)."""
    shutil.rmtree(_tv_root(pid), ignore_errors=True)


def state(full=False):
    s = S["s"]
    if not s: return {"on": False}
    job = s.get("job") or {}
    segs, ended = segments(job) if job else (0, False)
    out = {"on": True, "token": s["token"], "target": {k: s["target"].get(k) for k in ("kind", "id", "name", "model")},
           "song": s.get("song"), "n": s.get("n", 0), "error": job.get("error") or s.get("error"),
           "ready": bool(job.get("done") or segs >= 3 or ended) if s["target"]["kind"] != "browser" else True,
           "rendered": bool(job.get("done")), "playing_on_tv": bool(s.get("sent")), "remote": s.get("remote"),
           "hls": "/tv/%s/%d/index.m3u8" % (s["token"], s.get("n", 0)) if job else None,
           "page": "%s/tv/%s" % (s["base"], s["token"]) if s["target"]["kind"] == "browser" and s.get("base") else None}
    if full: out["live"] = s.get("live")
    return out


def start(pid, target, base):
    """Begin a TV session for one screen. target: {kind, id} (kind browser or phone needs no id)."""
    kind = target.get("kind")
    if kind not in ("airplay", "cast", "dlna", "browser", "phone"): raise ValueError("unknown kind of screen")
    tg = {"kind": kind, "id": target.get("id") or kind, "name": {"browser": "TV browser", "phone": "AirPlay from this device"}.get(kind, "")}
    if kind in ("airplay", "cast", "dlna"):
        g = _screen(kind, target.get("id"))
        if not g: raise LookupError("That screen isn't on the list any more: look again.")
        tg.update(g)
    if kind == "phone" and target.get("name"):          # an Apple TV picked from the list: its name, for the banner
        tg["name"] = str(target["name"])[:60]
    stop()
    with _lock:
        # the TV-browser way: a short code, because it's typed with a TV remote (wrong tries lock out, see server.py)
        tok = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6)) if kind == "browser" else secrets.token_urlsafe(16)
        S["s"] = {"token": tok, "pid": pid, "target": tg, "base": base, "n": 0, "song": None, "job": None,
                  "remote": {"seq": 0, "playing": False, "t": 0.0, "at": _now()}, "tick": None, "live": None, "started": _now()}
    return state()


def song(path_full, rel, title, artist, lines, offset, dur, overlay):
    """The next song for the TV: draw its video (not for the browser TV page, which draws by itself) and send it."""
    s = S["s"]
    if not s: raise LookupError("nothing is showing on a TV")
    with _lock:
        old = s.get("job")
        if old:
            old["cancel"] = True
            p = old.get("proc")
            if p and p.poll() is None:
                try: p.kill()
                except Exception: pass
        s["n"] += 1; s["sent"] = False; s["error"] = None
        s["song"] = {"path": rel, "title": title, "artist": artist, "secs": dur}
        s["remote"] = {"seq": s["remote"]["seq"] + 1, "playing": False, "t": 0.0, "at": _now()}
        s["tick"] = None
        if old: threading.Thread(target=shutil.rmtree, args=(old["dir"], True), daemon=True).start()
        if s["target"]["kind"] == "browser":
            s["job"] = None; s["lyrics"] = {"lines": lines, "offset": offset}; s["file"] = path_full
            return state()
        job = {"dir": os.path.join(_tv_root(s["pid"]), s["token"], str(s["n"])), "song": path_full, "lines": lines, "offset": offset,
               "dur": dur, "title": title, "artist": artist, "overlay": overlay}
        s["job"] = job; s["file"] = path_full
    threading.Thread(target=_render, args=(job,), daemon=True, name="tv-render").start()
    if s["target"]["kind"] in ("airplay", "cast", "dlna"):
        threading.Thread(target=_send_when_ready, args=(s, job), daemon=True, name="tv-send").start()
    return state()


def _send_when_ready(s, job):
    """Tell the TV to play once there's enough video (DLNA: once the whole file is made)."""
    tg, kind = s["target"], s["target"]["kind"]
    end = _now() + 300
    while _now() < end and not job.get("cancel") and S["s"] is s:
        segs, ended = segments(job)
        if job.get("error"): return
        if (kind == "dlna" and job.get("done")) or (kind != "dlna" and (segs >= 3 or ended)): break
        time.sleep(0.4)
    else: return
    if job.get("cancel") or S["s"] is not s: return
    base = "%s/tv/%s/%d/" % (s["base"], s["token"], s["n"])
    title = (s.get("song") or {}).get("title") or "Karaoke"
    s["sending"] = True                  # from here a Stop must also stop the TV, even if the answer isn't back yet
    try:
        if kind == "dlna": dlna_play(tg, base + "video.ts", title)
        elif kind == "cast": HELP.ask(timeout=30, op="play", kind="cast", id=tg["id"], url=base + "index.m3u8", title=title, mime="application/x-mpegURL")
        elif kind == "airplay": HELP.ask(timeout=30, op="play", kind="airplay", id=tg["id"], address=tg.get("address"), url=base + "index.m3u8",
                                         creds=_pairs().get(tg["id"]) or {})
        s["sent"] = True
    except Exception as e:
        s["error"] = str(e)
    if S["s"] is not s: _stop_tv(s)      # Stop was pressed while the TV was being told to play


def control(do, t=None):
    s = S["s"]
    if not s: raise LookupError("nothing is showing on a TV")
    if do not in ("play", "pause", "seek"): raise ValueError("play, pause or seek")
    r = s["remote"]
    cur = status().get("t", r["t"])
    s["remote"] = {"seq": r["seq"] + 1, "playing": do == "play" or (do == "seek" and r["playing"]),
                   "t": float(t) if do == "seek" and t is not None else cur, "at": _now()}
    kind, tg = s["target"]["kind"], s["target"]
    if kind in ("browser", "phone") or not s.get("sent"): return state()
    if kind == "dlna": dlna_control(tg, do, t or 0)
    else: HELP.ask(timeout=15, op="control", kind=kind, id=tg["id"], do=do, t=t, creds=_pairs().get(tg["id"]) or {})
    return state()


def tick(token, t, playing):
    """The TV page says where it is."""
    s = S["s"]
    if not s or s["token"] != token: raise PermissionError("that TV link has ended")
    s["tick"] = {"t": float(t or 0), "playing": bool(playing), "at": _now()}


def status():
    """Where the TV is in the song now: {t, playing, at} (the host's player follows it, muted)."""
    s = S["s"]
    if not s: return {"on": False}
    kind = s["target"]["kind"]
    if kind == "browser":
        k = s.get("tick")
        if k and _now() - k["at"] < 5: return {"on": True, "t": k["t"] + (_now() - k["at"] if k["playing"] else 0), "playing": k["playing"], "from": "tv"}
        return {"on": True, "t": 0.0, "playing": False, "from": "none", "waiting": True}
    if kind == "phone" or not s.get("sent"): return {"on": True, "t": 0.0, "playing": False, "from": "none", "waiting": not s.get("sent")}
    try:
        tg = s["target"]
        r = dlna_status(tg) if kind == "dlna" else HELP.ask(timeout=8, op="status", kind=kind, id=tg["id"], creds=_pairs().get(tg["id"]) or {})
        return {"on": True, "t": float(r.get("t") or 0), "playing": bool(r.get("playing")), "buffering": bool(r.get("buffering")), "from": "tv"}
    except Exception as e:
        return {"on": True, "error": str(e), "from": "none"}


def set_live(d):
    """Scores, singers and the queue overlay from the host's karaoke page, for the TV page (browser kind)."""
    s = S["s"]
    if s: s["live"] = dict(d or {}, at=_now())


def tv_view(token):
    """What the TV page needs, by its link's secret."""
    s = S["s"]
    if not s or s["token"] != token or s["target"]["kind"] != "browser": raise PermissionError("This TV link has ended. Start Show on TV again on the phone.")
    return {"n": s.get("n", 0), "song": s.get("song"), "lyrics": s.get("lyrics"), "remote": s.get("remote"), "live": s.get("live"), "now": _now()}


def tv_file(token, n, name):
    """A piece of the current video, by the session's secret. Only the current song's files exist."""
    s = S["s"]
    if not s or s["token"] != token: raise PermissionError("This TV link has ended.")
    if name == "audio" and s["target"]["kind"] == "browser": return s["file"]
    if str(n) != str(s.get("n")) or not s.get("job") or not re.fullmatch(r"(index\.m3u8|s\d{4}\.ts|video\.ts)", name or ""):
        raise LookupError("not there")
    return os.path.join(s["job"]["dir"], name)


def _stop_tv(s):
    kind, tg = s["target"]["kind"], s["target"]
    if s.get("stopped"): return
    s["stopped"] = True
    try:
        if kind == "dlna": dlna_control(tg, "stop")
        elif kind in ("cast", "airplay"): HELP.ask(timeout=10, op="control", kind=kind, id=tg["id"], do="stop", creds=_pairs().get(tg["id"]) or {})
    except Exception: pass


def stop():
    with _lock:
        s, S["s"] = S["s"], None
    if not s: return {"on": False}
    job = s.get("job")
    if job:
        job["cancel"] = True
        p = job.get("proc")
        if p and p.poll() is None:
            try: p.kill()
            except Exception: pass
    if s.get("sent"): _stop_tv(s)      # still being sent: _send_when_ready stops it once the TV answers
    threading.Thread(target=shutil.rmtree, args=(os.path.join(_tv_root(s["pid"]), s["token"]), True), daemon=True).start()
    return {"on": False}

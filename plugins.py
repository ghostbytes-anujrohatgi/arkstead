"""Plugins: add-ons that extend Arkstead without changing its core (Karaoke, the DJ workstation, …).
Design: _system/PLUGINS-DJ-PLAN.md, section 1.

A plugin is a folder <id>.arkplugin holding manifest.json:

    {
      "id": "karaoke", "name": "Karaoke", "version": "1.0", "author": "Arkstead",
      "description": "Sing along: full-screen lyrics in time with the song.",
      "permissions": ["index:read", "play"],          from PERMISSIONS below
      "server": "plugin.py",                          optional: register(api) runs in its own process
      "adds": {
        "page": {"title": "Karaoke", "html": "page.html", "hub": "library", "icon": "icon.svg"},
        "playerButton": {"title": "Karaoke", "icon": "icon.svg", "opens": "page", "fullscreen": true}
      },
      "network": ["lrclib.net"]                        sites it reaches, when it asks for "network"
    }

Rules (none of them can be changed by a plugin):
  * Only Arkstead's own plugins (the ones that come in <code>/plugins) can be turned on for now.
    Folders found in <data>/plugins are listed but stay off until signed plugins are supported.
  * Nothing runs until the owner turns it on. On, off and approvals go into the audit log.
  * The server part runs in its own process inside a macOS sandbox: it can write only to
    <archive>/_Plugin Files/<id>/, can't read the archive or Arkstead's data, and has no network
    unless it asked for it. It reads through Arkstead (search, lyrics, stream URLs), which leaves out
    everything private (NSFW) and never hands out paths it could open.
  * The page part runs in a sandboxed frame and talks to Arkstead only through a small message bridge
    (ui/plugin-kit.js); it can't read Arkstead's page.
  * A new version that asks for more keeps running with what was approved, and asks.
"""
import atexit, itertools, json, os, re, subprocess, sys, threading, time, traceback

from paths import ARCHIVE, HERE, SYSTEM

PERMISSIONS = {
    "index:read": "Read the library: search, songs, albums and lyrics (never private songs)",
    "play": "Play songs and follow the player: what's playing, play, pause and jump",
    "tv": "Show its page's song with the lyrics on a TV on your home network (AirPlay, Google Cast, DLNA or the TV's own browser); the video is made in _Plugin Files/<id>/TV and deleted after",
    "guests": "Let guests on your home network join a song queue from their phones with a QR code: they can search songs that have lyrics (never private ones) and queue them, nothing else; it ends when you end it",
    "files:own": "Keep its own files in _Plugin Files/<id> in the archive, and mix or convert them (it can't change anything else)",
    "network": "Reach the internet",
    "audio:record": "Record from this Mac's audio inputs into its own folder (only while its page is open and you press record), and mix its recordings",
    "publish": "Ask to add what it made to the library: Arkstead asks you each time and links the file into Music; undo removes the link",
    "mic": "Listen to the microphones you pick, only while its page is open, to show and score singing (the sound isn't recorded or kept)",
    "speakers": "Send its sound to speakers on your home network (AirPlay), only while its page is open; Arkstead's server does the sending",
}
# The same, in a few words, for Needs you and the setup list ("Karaoke now asks to: show songs on a TV, …")
PERM_SHORT = {
    "index:read": "read the library", "play": "play songs", "tv": "show songs on a TV", "guests": "let guests queue songs from their phones",
    "files:own": "keep its own files", "network": "reach the internet", "audio:record": "record from this Mac's inputs",
    "publish": "ask to add what it made to the library", "mic": "listen to the microphones you pick", "speakers": "send sound to AirPlay speakers",
}
HELPER_PERMS = ("tv", "speakers")             # these need the AirPlay & Cast parts (helperenv.py)
AUDIO_EXTS = (".flac", ".wav", ".aiff", ".aif", ".mp3", ".m4a")
PUBLISH_TO = ("recordings", "mixes")          # the shelves plugins may link into (their folders come from the ruleset)


def publish_shelf(m):
    """The shelf a plugin publishes into, by kind ("recordings" or "mixes"). Older manifests named the folder
    ("Music/Mixes"); that still works."""
    import ruleset
    want = str((m.get("adds") or {}).get("publishTo") or "recordings")
    if want not in PUBLISH_TO:
        want = next((k for k in PUBLISH_TO if want in (ruleset.folder(k), ruleset.DEFAULT["folders"]["music"] + "/" + ruleset.DEFAULT["folders"][k])), want)
    if want not in PUBLISH_TO: raise ValueError("plugins publish only into your recordings or mixes shelf")
    return want
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
HUBS = ("home", "library", "bringin", "carry", "collection", "system")
UI_TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
            "json": "application/json", "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "webp": "image/webp",
            "woff2": "font/woff2", "mp3": "audio/mpeg", "wav": "audio/wav"}
HOST = os.path.join(HERE, "plugin_host.py")

_lock = threading.RLock()
_procs = {}           # id -> Proc
_errors = {}          # id -> what went wrong last (shown on the Plugins page)
_last_change = {}     # id -> what was approved before the last on / off / approve (for undo)


# ---------------------------------------------------------------- finding plugins
def _state_file(): return os.path.join(SYSTEM, "plugins.json")


def _state():
    try:
        with open(_state_file()) as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save_state(d):
    tmp = _state_file() + ".part"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, _state_file())


def _inside(base, rel):
    p = os.path.realpath(os.path.join(base, str(rel)))
    return p.startswith(os.path.realpath(base) + os.sep) and os.path.isfile(p)


def discover():
    """{id: manifest + _dir, _from ("arkstead" | "yours"), _problem}. Arkstead's own come first, so an added
    folder can't take over a built-in id."""
    out = {}
    for root, where in ((os.path.join(HERE, "plugins"), "arkstead"), (os.path.join(SYSTEM, "plugins"), "yours")):
        if not os.path.isdir(root): continue
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            mf = os.path.join(d, "manifest.json")
            if not os.path.isfile(mf): continue
            folder_id = name[:-len(".arkplugin")] if name.endswith(".arkplugin") else name
            if folder_id in out: continue
            try:
                with open(mf, encoding="utf-8") as f: m = json.load(f)
                if not isinstance(m, dict): raise ValueError("it isn't an object")
            except Exception as e:
                out[folder_id] = {"id": folder_id, "name": folder_id, "_dir": d, "_from": where, "_problem": "manifest.json can't be read: %s" % e}
                continue
            m["_dir"], m["_from"] = d, where
            probs = []
            if m.get("id") != folder_id or not ID_RE.match(str(m.get("id") or "")):
                probs.append("its id must match the folder name (lower-case letters, digits and dashes)")
            unknown = [p for p in m.get("permissions") or [] if p not in PERMISSIONS]
            if unknown: probs.append("it asks for something Arkstead doesn't know: %s" % ", ".join(unknown))
            if m.get("server") and not (str(m["server"]).endswith(".py") and _inside(d, m["server"])): probs.append("its server part isn't a .py file in its folder")
            pg = (m.get("adds") or {}).get("page")
            if pg and not _inside(d, pg.get("html") or ""): probs.append("its page isn't in its folder")
            if probs: m["_problem"] = "; ".join(probs)
            out[folder_id] = m
    return out


def _approved(pid, st=None):
    e = ((st or _state()).get("enabled") or {}).get(pid)
    return e


def _status(m, st):
    if m.get("_problem"): return "broken"
    if m["_from"] != "arkstead": return "unsigned"
    return "on" if _approved(m["id"], st) else "off"


def perms(m, st=None):
    """What a plugin that's on may use: what it asks for AND what the owner approved."""
    e = _approved(m["id"], st) or {}
    return set(m.get("permissions") or []) & set(e.get("permissions") or [])


def own_dir(pid): return os.path.join(ARCHIVE, "_Plugin Files", pid)


def _saved(pid):
    """(files, bytes) the plugin keeps in its own folder."""
    n = b = 0
    for root, _, files in os.walk(own_dir(pid)):
        for f in files:
            try: b += os.path.getsize(os.path.join(root, f)); n += 1
            except OSError: pass
    return {"files": n, "bytes": b}


def listing():
    st, out = _state(), []
    for pid, m in discover().items():
        s = _status(m, st); e = _approved(pid, st) or {}
        asked = list(m.get("permissions") or [])
        more = s == "on" and not set(asked) <= set(e.get("permissions") or [])
        p = _procs.get(pid)
        newp = [x for x in asked if more and x not in (e.get("permissions") or [])]
        setup = {"approved": not more, "new": [PERM_SHORT.get(x, x) for x in newp], "helpers": None, "mic": "mic" in asked}
        need_h = [x for x in asked if x in HELPER_PERMS]
        if need_h:
            hs = helper_status()
            setup["helpers"] = {"for": need_h, "ready": hs["tv"] if "tv" in need_h else hs["speakers"], "needed": hs["needed"],
                                "running": hs["job"]["state"] == "running", "step": hs["job"]["step"]}
        out.append({"id": pid, "name": m.get("name") or pid, "setup": setup, "version": str(m.get("version") or ""), "description": m.get("description") or "",
                    "author": m.get("author") or "", "from": m["_from"], "status": s, "asks_more": more, "problem": m.get("_problem"),
                    "permissions": [{"id": x, "text": PERMISSIONS.get(x, x).replace("<id>", pid), "new": more and x not in (e.get("permissions") or [])} for x in asked],
                    "network": [str(h) for h in m.get("network") or []][:20],
                    "server": bool(m.get("server")), "running": bool(p and p.alive()), "sandboxed": bool(p and p.sandboxed),
                    "error": _errors.get(pid), "adds": _adds(m) if s == "on" else {}, "since": e.get("at"), "saved": _saved(pid)})
    return {"plugins": out, "folder": os.path.join(SYSTEM, "plugins"), "permissions": PERMISSIONS}


def helper_status():
    import helperenv
    return helperenv.status()


def _adds(m):
    a = m.get("adds") or {}
    out = {}
    if a.get("page"):
        pg = a["page"]
        out["page"] = {"title": str(pg.get("title") or m.get("name") or m["id"])[:40], "html": pg.get("html"),
                       "hub": pg.get("hub") if pg.get("hub") in HUBS else "library", "icon": pg.get("icon") if pg.get("icon") and _inside(m["_dir"], pg["icon"]) else None,
                       "description": str(pg.get("description") or m.get("description") or "")[:300]}
    if a.get("playerButton") and out.get("page") and "play" in perms(m):
        b = a["playerButton"]
        out["playerButton"] = {"title": str(b.get("title") or m.get("name"))[:40], "icon": b.get("icon") if b.get("icon") and _inside(m["_dir"], b["icon"]) else None,
                               "fullscreen": bool(b.get("fullscreen")), "music_only": b.get("for") != "any"}
    if a.get("publishTo") and "publish" in (m.get("permissions") or []):
        try:
            import ruleset; k = publish_shelf(m)
            out["publishTo"] = {"key": k, "folder": ruleset.folder(k), "label": ruleset.active()["labels"][k]}
        except ValueError: pass
    return out


def set_on(pid, on):
    """Turn a plugin on (with exactly the permissions it asks for now) or off. Off stops its process; its files stay."""
    import media
    m = discover().get(pid)
    if not m: raise ValueError("there's no plugin called %s" % pid)
    if on and m.get("_problem"): raise ValueError("%s can't be turned on: %s" % (m.get("name") or pid, m["_problem"]))
    if on and m["_from"] != "arkstead": raise ValueError("only plugins that come with Arkstead can be turned on for now")
    with _lock:
        st = _state(); en = st.setdefault("enabled", {})
        was = en.get(pid)
        if on: en[pid] = {"at": (was or {}).get("at") or time.strftime("%Y-%m-%dT%H:%M:%S"), "version": str(m.get("version") or ""),
                          "permissions": list(m.get("permissions") or [])}
        else: en.pop(pid, None)
        _save_state(st)
    _last_change[pid] = was
    media.audit("plugin-" + ("approved" if on and was else "on" if on else "off"), plugin=pid, version=str(m.get("version") or ""),
                permissions=list(m.get("permissions") or []) if on else [], by="owner (web UI)")
    stop(pid)
    if on:
        if "files:own" in (m.get("permissions") or []) or m.get("server"): os.makedirs(own_dir(pid), exist_ok=True)
        _start(m)
    return listing()


def put_back(pid, was):
    """Undo of an on / off / approve: what was approved before comes back exactly (None: off)."""
    import media
    m = discover().get(pid)
    if not m: raise ValueError("there's no plugin called %s any more" % pid)
    with _lock:
        st = _state(); en = st.setdefault("enabled", {})
        if was: en[pid] = was
        else: en.pop(pid, None)
        _save_state(st)
    media.audit("plugin-" + ("approved" if was else "off"), plugin=pid, version=str(m.get("version") or ""),
                permissions=list((was or {}).get("permissions") or []), by="owner (undo)")
    stop(pid)
    if was and not m.get("_problem") and m["_from"] == "arkstead": _start(m)
    return listing()


# ---------------------------------------------------------------- the server part, in its own sandboxed process
def _sb(p): return '"%s"' % os.path.realpath(p).replace("\\", "\\\\").replace('"', '\\"')


def _profile(m, own):
    net = "network" in perms(m)
    deny_read = {os.path.realpath(ARCHIVE), os.path.realpath(SYSTEM)}
    return "\n".join([
        "(version 1)", "(allow default)",
        "(deny file-write*)",
        "(allow file-write* (subpath %s) (subpath \"/private/var/folders\") (subpath \"/private/tmp\") (literal \"/dev/null\"))" % _sb(own),
        "(deny file-read* %s)" % " ".join("(subpath %s)" % _sb(p) for p in sorted(deny_read)),
        "(allow file-read* (subpath %s) (subpath %s) (literal %s))" % (_sb(m["_dir"]), _sb(own), _sb(HOST)),
        "(allow file-read-metadata (literal %s) (literal %s))" % (_sb(ARCHIVE), _sb(os.path.dirname(own))),   # SQLite checks each folder above its file
        "" if net else "(deny network*)",
    ])


class Proc:
    def __init__(self, m):
        self.m, self.id = m, m["id"]
        self.calls, self.ids, self.lock = {}, itertools.count(1), threading.Lock()
        self.ready = threading.Event(); self.failed = None
        own = own_dir(self.id); os.makedirs(own, exist_ok=True)
        cmd = [sys.executable, "-I", "-B", HOST, m["_dir"], self.id, m["server"], own]
        self.sandboxed = os.path.exists("/usr/bin/sandbox-exec")
        if self.sandboxed: cmd = ["/usr/bin/sandbox-exec", "-p", _profile(m, own)] + cmd
        env = {"PATH": "/usr/bin:/bin", "HOME": own, "TMPDIR": "/private/tmp", "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=own, env=env,
                                  text=True, bufsize=1, start_new_session=True)
        threading.Thread(target=self._read, daemon=True, name="plugin-" + self.id).start()
        threading.Thread(target=self._errs, daemon=True, name="plugin-log-" + self.id).start()

    def alive(self): return self.p.poll() is None

    def _send(self, msg):
        with self.lock:
            self.p.stdin.write(json.dumps(msg, default=str) + "\n"); self.p.stdin.flush()

    def _read(self):
        for line in self.p.stdout:
            try: m = json.loads(line)
            except ValueError: continue
            t = m.get("t")
            if t == "ready": self.ready.set()
            elif t == "failed": self.failed = m.get("error"); _errors[self.id] = "couldn't start: %s" % self.failed; self.ready.set()
            elif t == "reply":
                c = self.calls.get(m.get("id"))
                if c: c[1] = m; c[0].set()
            elif t == "ask": threading.Thread(target=self._answer, args=(m,), daemon=True).start()
        self.ready.set()
        for c in list(self.calls.values()): c[0].set()          # anyone waiting hears it stopped

    def _errs(self):
        for line in self.p.stderr: _log(self.id, line.rstrip())

    def _answer(self, m):
        try: r = {"result": _ask(self.m, m.get("fn"), m.get("args") or {})}
        except Exception as e: r = {"error": str(e) or type(e).__name__}
        try: self._send(dict(r, t="answer", id=m.get("id")))
        except (BrokenPipeError, ValueError): pass

    def call(self, method, name, arg, timeout=30):
        if not self.ready.wait(10) or self.failed: raise RuntimeError(self.failed or "the plugin didn't start")
        if not self.alive(): raise RuntimeError("the plugin stopped")
        i = next(self.ids); ev = threading.Event(); self.calls[i] = [ev, None]
        try:
            self._send({"t": "call", "id": i, "method": method, "name": name, "arg": arg})
            if not ev.wait(timeout): raise TimeoutError("the plugin took too long")
            r = self.calls[i][1]
            if r is None: raise RuntimeError("the plugin stopped")
            if "error" in r:
                if r.get("code") == 404: raise LookupError(r["error"])
                raise RuntimeError(r["error"])
            return r.get("result")
        finally: self.calls.pop(i, None)

    def event(self, name, data):
        if self.alive() and self.ready.is_set():
            try: self._send({"t": "event", "event": name, "data": data})
            except (BrokenPipeError, ValueError): pass

    def stop(self):
        try: self.p.stdin.close()
        except Exception: pass
        try: self.p.wait(2)
        except subprocess.TimeoutExpired: self.p.kill()


def _log(pid, msg):
    try:
        os.makedirs(os.path.join(SYSTEM, "logs"), exist_ok=True)
        with open(os.path.join(SYSTEM, "logs", "plugins.log"), "a") as f:
            f.write("%s [%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), pid, msg))
    except OSError: pass


def _private(rel):
    rel = str(rel or "").strip("/")
    return not rel or ".." in rel.split("/") or bool(re.match(r"^NSFW(/|$)", rel))


def own_path(pid, rel, must_exist=True):
    """A file or folder in the plugin's own folder, from a path relative to it; never anything outside."""
    rel = str(rel or "").strip().strip("/")
    if not rel or ".." in rel.split("/") or "\x00" in rel: raise ValueError("not a file of this plugin")
    base = os.path.realpath(own_dir(pid)); full = os.path.realpath(os.path.join(base, rel))
    if not full.startswith(base + os.sep): raise ValueError("not a file of this plugin")
    if must_exist and not os.path.exists(full): raise LookupError("that file isn't there any more")
    return full


def _safe_name(x, n=80): return re.sub(r"[^\w .,()&'+-]+", "", str(x or ""), flags=re.U).strip(" .")[:n]


def _audio(m, fn, a):
    """Recording for a plugin page (audio:record). Files go only into the plugin's own folder."""
    import audioin
    pid, label = m["id"], m.get("name") or m["id"]
    owner = "plugin:" + pid
    if fn == "audio_inputs":
        return {"devices": audioin.devices(bool(a.get("again"))), "status": audioin.status(owner)}
    if fn == "audio_status": return audioin.status(owner)
    if fn == "audio_monitor": return audioin.monitor(owner, label, bool(a.get("on", True)), a.get("device"))
    if fn == "audio_record":
        folder = own_path(pid, a.get("folder") or "Recordings", must_exist=False)
        os.makedirs(folder, exist_ok=True)
        stamp, outs = time.strftime("%Y%m%d-%H%M%S"), []
        for t in (a.get("tracks") or [])[:32]:
            tag = _safe_name(t.get("id"), 40) or "track%d" % (len(outs) + 1)
            outs.append({"path": os.path.join(folder, "%s %s.flac" % (tag, stamp)), "inputs": t.get("inputs") or [], "tag": t.get("id")})
        st = audioin.record(owner, label, a.get("device"), outs)
        _log(pid, "recording %d track(s) from %s" % (len(outs), st.get("device")))
        return st
    if fn == "audio_stop":
        e = audioin.stop(owner, monitor_after=bool(a.get("monitor_after", True)))
        base = os.path.realpath(own_dir(pid))
        files = [{"tag": r.get("tag"), "file": os.path.relpath(os.path.realpath(r["path"]), base), "secs": r["secs"], "clips": r["clips"],
                  "rate": r["rate"], "channels": r["channels"], "inputs": r["inputs"], "loudest": r["loudest"], "wave": r["wave"],
                  "wave_step": r["wave_step"]} for r in e.results() if os.path.exists(r["path"])]
        _log(pid, "recorded %d file(s), %.1f s" % (len(files), max([f["secs"] or 0 for f in files] or [0])))
        return {"files": files, "t0": round(e.t0 * 1000) if e.t0 else None}
    if fn == "audio_wave":
        w = audioin.envelope_of(own_path(pid, a.get("file")))
        wv, ws = audioin.wave(w.envs[0])
        return {"wave": wv, "wave_step": ws, "secs": audioin.probe_secs(own_path(pid, a.get("file")))}
    if fn == "audio_mixdown":
        tracks = []
        for t in (a.get("tracks") or [])[:64]:
            full = own_path(pid, t.get("file"))
            if not full.lower().endswith(AUDIO_EXTS): raise ValueError("only sound files can be mixed")
            tracks.append({"path": full, "gain_db": t.get("gain_db"), "pan": t.get("pan"), "start": t.get("start"), "channels": t.get("channels")})
        name = _safe_name(a.get("name")) or "Mix " + time.strftime("%Y-%m-%d %H.%M")
        out = os.path.join(own_path(pid, a.get("folder") or "Mixes", must_exist=False), name + ".flac")
        if os.path.exists(out): raise ValueError("there's already a mix called “%s”" % name)
        r = audioin.mixdown(tracks, out, int(a.get("rate") or 48000))
        _log(pid, "mixed %d track(s) into %s" % (len(tracks), name))
        return dict(r, file=os.path.relpath(os.path.realpath(out), os.path.realpath(own_dir(pid))))
    raise ValueError("Arkstead doesn't offer “%s”" % fn)


_WORD = re.compile(r"[^0-9a-z]+")


def _tnorm(t):
    """A title for matching: lower case, no brackets ((Live), [Remastered]), no punctuation."""
    t = re.sub(r"[\(\[].*?[\)\]]", " ", str(t or "").lower())
    return " ".join(_WORD.sub(" ", t).split())


def cover_for(rel):
    """The album cover next to a song (cover.jpg, folder.jpg...), as an archive path, or None."""
    import media
    folder = os.path.dirname(str(rel or "").strip("/"))
    return media.covers_in(folder) if folder else None


def music_video_for(rel, max_bytes=None):
    """A video in the library of the same song (its title, and its artist when the song has one), or None.
    Never a private or NSFW video. Only what's already in the archive: nothing is looked up anywhere else."""
    import media
    rel = str(rel or "").strip("/")
    c = media.db(ro=True)
    try:
        row = c.execute("SELECT title, artist, name FROM items WHERE path=?", (rel,)).fetchone()
        if not row: return None
        title = _tnorm(row["title"] or os.path.splitext(row["name"] or "")[0])
        artist = _tnorm(row["artist"])
        if len(title) < 2: return None
        like = "%" + title.split(" ")[0] + "%"
        cands = c.execute("SELECT path, title, artist, name, size, duration FROM items WHERE type='video' AND nsfw=0 AND "
                          "(lower(title) LIKE ? OR lower(name) LIKE ?) LIMIT 400", (like, like)).fetchall()
    finally: c.close()
    best = None
    for v in cands:
        if _private(v["path"]): continue
        if max_bytes and (v["size"] or 0) > max_bytes: continue
        words = " %s %s " % (_tnorm(v["title"]), _tnorm(os.path.splitext(v["name"] or "")[0]))
        if " %s " % title not in words: continue
        if artist and artist not in words and artist not in _tnorm(v["artist"]) and artist not in _tnorm(v["path"]): continue
        k = (len(words), v["path"])
        if not best or k < best[0]: best = (k, v)
    if not best: return None
    v = best[1]
    return {"path": v["path"], "title": v["title"] or os.path.splitext(v["name"] or "")[0], "bytes": v["size"] or 0, "secs": v["duration"] or 0}


def _ask(m, fn, a, via="process"):
    """A plugin asking Arkstead for something. Permissions are checked here, in Arkstead's own process.
    via: "page" when its page asked (through the bridge in Arkstead's page), "process" when its server part did."""
    import media
    have = perms(m)
    def need(p):
        if p not in have: raise PermissionError("%s didn't ask for “%s”" % (m.get("name") or m["id"], p))
    if str(fn).startswith("audio_"):
        if fn in ("audio_mixdown", "audio_wave") and "files:own" in have: pass     # mixing or converting its own files
        else: need("audio:record")
        if via != "page": raise PermissionError("recording is started from the plugin's page, while you're looking at it")
        return _audio(m, fn, a)
    if str(fn).startswith("speakers_"):
        need("speakers")
        if via != "page": raise PermissionError("sending to speakers is started from the plugin's page, while it's open")
        import speakers
        return speakers.ask(m["id"], fn, a)
    if fn == "search":
        need("index:read")
        q = dict(a.get("query") or {}); q.pop("nsfw", None); q.pop("nsfw_only", None)
        r = media.search(q, int(a.get("offset") or 0), min(int(a.get("limit") or 100), 500))
        r["rows"] = [x for x in r.get("rows") or [] if not x.get("nsfw") and not _private(x.get("path") or x.get("folder"))]
        return r
    if fn == "track":
        need("index:read")
        if _private(a.get("path")): raise PermissionError("that song is private")
        c = media.db(ro=True)
        try: row = c.execute("SELECT * FROM items WHERE path=? AND nsfw=0", (str(a["path"]).strip("/"),)).fetchone()
        finally: c.close()
        return dict(row) if row else None
    if fn == "lyrics":
        need("index:read")
        if _private(a.get("path")): raise PermissionError("that song is private")
        import lyrics
        r = lyrics.read(str(a["path"]).strip("/"))
        if r.get("private"): raise PermissionError("that song is private")
        return r
    if fn == "lyric_songs":
        need("index:read")
        g = str(a.get("group") or "")
        return _lyric_songs(str(a.get("q") or "")[:200], min(int(a.get("limit") or 300), 1000), g if g in ("albums", "artists") else "", str(a.get("artist") or "")[:200])
    if fn == "lyric_album":
        need("index:read")
        return _lyric_album(a.get("folder"))
    if fn == "cover":
        # the song's album cover as a picture the page can show (pages can't fetch anything themselves)
        need("index:read")
        rel = str(a.get("path") or "").strip("/")
        if _private(rel): raise PermissionError("that song is private")
        cv = cover_for(rel)
        if not cv: return None
        import base64, tempfile
        full = os.path.join(ARCHIVE, cv)
        ext = os.path.splitext(cv)[1].lower()
        data = None
        if os.path.getsize(full) > 600 << 10:              # big covers are shrunk first (macOS sips, into a temporary file)
            with tempfile.TemporaryDirectory() as td:
                out = os.path.join(td, "c.jpg")
                try:
                    subprocess.run(["/usr/bin/sips", "-Z", "800", "-s", "format", "jpeg", full, "--out", out], capture_output=True, timeout=20)
                    with open(out, "rb") as f: data = f.read(); ext = ".jpg"
                except (OSError, subprocess.SubprocessError): data = None
        if data is None:
            if os.path.getsize(full) > 4 << 20: return None
            with open(full, "rb") as f: data = f.read()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        return {"data": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode())}
    if fn == "music_video":
        need("index:read")
        rel = str(a.get("path") or "").strip("/")
        if _private(rel): raise PermissionError("that song is private")
        return music_video_for(rel, int(a.get("max_bytes") or 0) or None)
    if fn == "stream_url":
        need("play")
        if _private(a.get("path")): raise PermissionError("that song is private")
        from urllib.parse import quote
        return "/api/play?path=" + quote(str(a["path"]).strip("/"))
    raise ValueError("Arkstead doesn't offer “%s”" % fn)


_SEE = threading.local()          # who's asking, when a listener's page asks: see(path) -> may they see it


def _sees(path):
    f = getattr(_SEE, "f", None)
    return f is None or bool(f(path))


# Lyric text for searching, kept in <data>/lyric-text.json so a search reads no .lrc file unless it changed (the
# files' times are looked at again at most once a minute). Private songs never get in: they're left out before this.
_LT = {"mem": None, "checked": 0.0, "dirty": False, "lock": threading.Lock()}
_TS = re.compile(r"\[[^\]]*\]|<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_SYNC = re.compile(r"^\s*\[\d{1,3}:\d{1,2}", re.M)


def _lt_file(): return os.path.join(SYSTEM, "lyric-text.json")


def _lyric_texts(paths):
    """{path: (synced, [lines])} for these songs (paths relative to the archive)."""
    import lyrics
    with _LT["lock"]:
        if _LT["mem"] is None:
            try:
                with open(_lt_file(), encoding="utf-8") as f: _LT["mem"] = json.load(f)
            except (OSError, ValueError): _LT["mem"] = {}
        mem, now = _LT["mem"], time.time()
        recheck = now - _LT["checked"] > 60
        if recheck: _LT["checked"] = now
        out = {}
        for p in paths:
            e = mem.get(p)
            if e is None or recheck:
                lrc = lyrics.lrc_of(os.path.join(ARCHIVE, p))
                try: st = os.stat(lrc)
                except OSError: mem.pop(p, None); _LT["dirty"] = True; continue
                if e is None or e[0] != st.st_mtime or e[1] != st.st_size:
                    try:
                        with open(lrc, encoding="utf-8", errors="replace") as f: text = f.read(200000)
                    except OSError: continue
                    lines = [" ".join(_TS.sub(" ", ln).split()) for ln in text.splitlines()]
                    e = [st.st_mtime, st.st_size, bool(_SYNC.search(text)), [ln for ln in lines if ln]]
                    mem[p] = e; _LT["dirty"] = True
            out[p] = (e[2], e[3])
        if _LT["dirty"]:
            try:
                tmp = _lt_file() + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f: json.dump(mem, f, ensure_ascii=False)
                os.replace(tmp, _lt_file()); _LT["dirty"] = False
            except OSError: pass
        return out


_NW = re.compile(r"[^\w]+")
def _norm(s): return " ".join(_NW.sub(" ", str(s or "").lower()).split())


_LN = {}                              # path -> (lines, their normalised words, all of them in one) for searching, kept in memory
def _normed(path, lines):
    e = _LN.get(path)
    if e is None or e[0] is not lines:
        nl = [_norm(x) for x in lines]
        e = _LN[path] = (lines, nl, "\n".join(nl))
    return e


def _match(r, lines, words, phrase):
    """Why a song matches the search: (rank, why, line). Title and artist come before album, album before lyrics."""
    t, a, al = _norm(r["title"]), _norm(r["artist"]), _norm(r["album"])
    has = lambda text: all(w in text for w in words)
    if has(t): return 0, "title", ""
    if has(a): return 1, "artist", ""
    if has(t + " " + a): return 1, "title and artist", ""
    if has(" ".join((t, a, al, _norm(r["path"])))): return 2, "album", ""
    _, nl, nall = _normed(r["path"], lines)
    if not has(nall): return None                     # most songs stop here: one look through the whole text
    if phrase in nall:
        for ln, n in zip(lines, nl):
            if phrase in n: return 3, "lyrics", ln
    best, score = lines[0] if lines else "", 0
    for ln, n in zip(lines, nl):
        k = sum(1 for w in words if w in n)
        if k > score: best, score = ln, k
    return 4, "lyrics", best


def _lyric_rows():
    """Every song (not private) that has lyrics next to it, with its lyric text."""
    import media, lyrics
    c = media.db(ro=True)
    try:
        stems = {r[0].rsplit(".", 1)[0] for r in c.execute("SELECT path FROM items WHERE ext='lrc' AND nsfw=0")}
        stems |= {k.rsplit(".", 1)[0] for k, v in lyrics._load().items() if v.get("s") in ("synced", "plain")}
        stems = {x for x in stems if not _private(x)}
        folders = sorted({x.rsplit("/", 1)[0] for x in stems if "/" in x})
        rows = []
        for i in range(0, len(folders), 400):
            part = folders[i:i + 400]
            rows += c.execute("SELECT path, folder, title, artist, album, year, track, duration, ext FROM items WHERE nsfw=0 AND folder IN (%s)"
                              % ",".join("?" * len(part)), part).fetchall()
    finally: c.close()
    rows = [dict(r) for r in rows if r["ext"] in lyrics.AUDIO and r["path"].rsplit(".", 1)[0] in stems and not _private(r["path"]) and _sees(r["path"])]
    texts = _lyric_texts([r["path"] for r in rows])
    out = []
    for r in rows:
        tx = texts.get(r["path"])
        if not tx: continue
        out.append(({"path": r["path"], "folder": r["folder"] or r["path"].rsplit("/", 1)[0],
                     "title": r["title"] or os.path.splitext(os.path.basename(r["path"]))[0], "artist": r["artist"] or "",
                     "album": r["album"] or "", "year": r["year"] or "", "track": r["track"] or 0, "secs": round(r["duration"] or 0),
                     "synced": tx[0]}, tx[1]))
    return out


def _lyric_songs(q, limit, group="", artist="", synced_only=False):
    """Songs (not private) that have lyrics. q matches title, artist, album and the words of the lyrics; each song says
    why it matched ("why", and for lyrics the line, "line"). Title and artist matches come first.
    group="albums" / "artists": the albums or artists those songs are on instead (artist= only that artist's albums)."""
    t0 = time.time()
    rows = _lyric_rows()
    if synced_only: rows = [x for x in rows if x[0]["synced"]]
    words, phrase = _norm(q).split(), _norm(q)
    if group in ("albums", "artists"):
        by = {}
        for r, _ in rows:
            if artist and _norm(r["artist"]) != _norm(artist): continue
            k = r["folder"] if group == "albums" else (_norm(r["artist"]) or "?")
            g = by.setdefault(k, {"folder": r["folder"], "album": r["album"], "artist": r["artist"], "year": r["year"], "ready": 0, "words": 0, "albums": set()})
            g["ready" if r["synced"] else "words"] += 1
            g["albums"].add(r["folder"])
            if not g["album"]: g["album"] = r["album"]
        gs = list(by.values())
        if words:
            gs = [g for g in gs if all(w in _norm(g["artist"] + " " + (g["album"] if group == "albums" else "")) for w in words)]
        for g in gs: g["albums"] = len(g["albums"])
        if group == "artists":
            gs = [{"artist": g["artist"] or "Unknown artist", "albums": g["albums"], "ready": g["ready"], "words": g["words"]} for g in gs]
            gs.sort(key=lambda g: g["artist"].lower())
        else:
            for g in gs: g.pop("albums")
            gs.sort(key=lambda g: (g["artist"].lower(), str(g["year"]), g["album"].lower()))
        return {group: gs[:limit], "total": len(gs), "ms": round((time.time() - t0) * 1000)}
    out = []
    for r, lines in rows:
        if words:
            m = _match(r, lines, words, phrase)
            if not m: continue
            r = dict(r, rank=m[0], why=m[1], line=m[2][:160])
        out.append(r)
    if words: out.sort(key=lambda x: (x["rank"], x["artist"].lower(), x["album"].lower(), x["path"]))
    else: out.sort(key=lambda x: (x["artist"].lower(), x["album"].lower(), x["path"]))
    return {"songs": out[:limit], "total": len(out), "ms": round((time.time() - t0) * 1000)}


def _lyric_album(folder):
    """One album's songs, in order: which can be sung (timed lyrics), which have words only, which have none."""
    import media, lyrics
    folder = str(folder or "").strip("/")
    if _private(folder) or not _sees(folder + "/x"): raise PermissionError("that album is private")
    c = media.db(ro=True)
    try: rows = [dict(r) for r in c.execute("SELECT path, title, artist, album, year, track, duration, ext FROM items WHERE nsfw=0 AND folder=?", (folder,))]
    finally: c.close()
    rows = [r for r in rows if r["ext"] in lyrics.AUDIO and not _private(r["path"]) and _sees(r["path"])]
    texts = _lyric_texts([r["path"] for r in rows])
    songs = [{"path": r["path"], "title": r["title"] or os.path.splitext(os.path.basename(r["path"]))[0], "artist": r["artist"] or "",
              "album": r["album"] or "", "year": r["year"] or "", "track": r["track"] or 0, "secs": round(r["duration"] or 0),
              "lyrics": ("synced" if texts[r["path"]][0] else "words") if r["path"] in texts else "none",
              "synced": bool(r["path"] in texts and texts[r["path"]][0])} for r in rows]
    songs.sort(key=lambda x: (x["track"] or 999, x["path"]))
    first = songs[0] if songs else {}
    return {"folder": folder, "album": first.get("album") or folder.rsplit("/", 1)[-1], "artist": first.get("artist") or "", "year": first.get("year") or "",
            "songs": songs, "ready": sum(1 for x in songs if x["synced"])}


def _start(m):
    if not m.get("server") or m["id"] in _procs and _procs[m["id"]].alive(): return
    try:
        _errors.pop(m["id"], None)
        _procs[m["id"]] = Proc(m)
    except Exception as e:
        _errors[m["id"]] = "couldn't start: %s" % e; _log(m["id"], traceback.format_exc())


def stop(pid):
    p = _procs.pop(pid, None)
    if p: p.stop()


def start():
    """At server start: start every plugin that's on."""
    st = _state()
    for m in discover().values():
        if _status(m, st) == "on": _start(m)


atexit.register(lambda: [stop(pid) for pid in list(_procs)])


def is_on(pid):
    m = discover().get(pid)
    return bool(m) and _status(m, _state()) == "on"


def dispatch(method, path, arg):
    """/api/plugins/<id>/<name> -> that plugin's own process, only while it's on."""
    mt = re.match(r"^/api/plugins/([a-z0-9-]+)/([A-Za-z0-9_-]+)$", path)
    if not mt: raise LookupError("not found")
    pid, name = mt.groups()
    m = discover().get(pid)
    if not m or _status(m, _state()) != "on": raise LookupError("that plugin is off")
    p = _procs.get(pid)
    if not p or not p.alive():
        _start(m); p = _procs.get(pid)            # it stopped: start it again once
        if not p: raise LookupError("that plugin has no server part")
    return p.call(method, name, arg)


def ask_from_page(pid, fn, args, see=None):
    """The page part asking for something (through the bridge in the Arkstead page). see(path): what the person whose
    page it is may see (listeners: the music shelves), for the song lists."""
    m = discover().get(pid)
    if not m or _status(m, _state()) != "on": raise LookupError("that plugin is off")
    _SEE.f = see
    try: return _ask(m, fn, args or {}, via="page")
    finally: _SEE.f = None


def _plugin_on(pid):
    m = discover().get(pid)
    if not m or _status(m, _state()) != "on": raise LookupError("that plugin is off")
    return m


def own_file(pid, rel):
    """A sound file of the plugin's own, for its page to play (audio:record or files:own)."""
    m = _plugin_on(pid)
    if not perms(m) & {"audio:record", "files:own"}: raise PermissionError("that plugin has no files of its own")
    full = own_path(pid, rel)
    if not os.path.isfile(full) or not full.lower().endswith(AUDIO_EXTS): raise LookupError("not a sound file")
    return full


def set_aside(pid, rel):
    """One of the plugin's own files or folders into Arkstead's Trash (you confirmed it in Arkstead's page). Undoable."""
    import decisions as D
    m = _plugin_on(pid)
    if not perms(m) & {"audio:record", "files:own"}: raise PermissionError("that plugin has no files of its own")
    full = own_path(pid, rel)
    if full == os.path.realpath(own_dir(pid)): raise ValueError("that's the plugin's whole folder")
    locked = [p for p in ([full] if os.path.isfile(full) else [os.path.join(dp, f) for dp, _, fs in os.walk(full) for f in fs])
              if os.stat(p).st_flags & 0x2]
    if locked: raise ValueError("it's in the library: take it out of the library first (undo in Decisions)")
    arel = os.path.relpath(full, os.path.realpath(ARCHIVE))
    e = D.trash_put(arel, m.get("name") or pid, "set aside in %s" % (m.get("name") or pid))
    D.log("plugin-trash", pid, os.path.basename(full), "%s set aside: %s (in Arkstead's Trash for 30 days)" % (m.get("name") or pid, os.path.basename(full)),
          undo={"trash_id": e["id"]})
    return {"ok": True, "until": e.get("until")}


def publish(pid, rel, info):
    """Link one of the plugin's files into the recordings (or mixes) shelf: you confirmed it in Arkstead's page.
    The file stays in the plugin's folder, gets its tags, and is locked so nobody can change it while it's in the
    library. Logged as a decision; undo removes the link and unlocks the file."""
    import decisions as D, hashlib
    m = _plugin_on(pid)
    if "publish" not in perms(m): raise PermissionError("%s didn't ask to add things to the library" % (m.get("name") or pid))
    full = own_path(pid, rel)
    if not os.path.isfile(full) or not full.lower().endswith(AUDIO_EXTS): raise ValueError("only sound files can go into the library")
    import ruleset
    shelf = ruleset.folder(publish_shelf(m))
    title = _safe_name(info.get("title"), 120) or os.path.splitext(os.path.basename(full))[0]
    artist = _safe_name(info.get("artist"), 80) or "Unknown artist"
    album = _safe_name(info.get("album"), 120) or title
    year = re.sub(r"\D", "", str(info.get("year") or time.strftime("%Y")))[:4]
    folder = os.path.join(ARCHIVE, shelf, artist, ruleset.album_folder(album, year, "", artist))
    link = os.path.join(folder, title + os.path.splitext(full)[1].lower())
    if os.path.lexists(link): raise ValueError("there's already “%s” in %s" % (title, os.path.relpath(folder, ARCHIVE)))
    if full.lower().endswith(".flac"):
        tags = {"TITLE": title, "ARTIST": artist, "ALBUMARTIST": artist, "ALBUM": album, "DATE": year,
                "COMMENT": "Recorded with Arkstead %s" % (m.get("name") or pid), "MEDIA_ARCHIVE_RECORDING": pid}
        if info.get("track"): tags["TRACKNUMBER"] = str(int(info["track"]))
        cmd = ["metaflac"] + ["--remove-tag=%s" % k for k in tags] + ["--set-tag=%s=%s" % (k, v) for k, v in tags.items() if v]
        subprocess.run(cmd + [full], check=True, capture_output=True, timeout=60)
    h = hashlib.sha256()
    with open(full, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    os.makedirs(folder, exist_ok=True)
    os.symlink(os.path.relpath(full, folder), link)          # relative: still right if the drive mounts somewhere else
    subprocess.run(["chflags", "uchg", full], capture_output=True)
    lrel, frel = os.path.relpath(link, ARCHIVE), os.path.relpath(full, os.path.realpath(ARCHIVE))
    D.log("plugin-publish", pid, title, "%s added to the library: %s (a link to %s)" % (m.get("name") or pid, lrel, frel),
          undo={"link": lrel, "file": frel, "sha256": h.hexdigest()})
    try:
        import archiver; archiver.audit_file("plugin-publish", src_abs=full, dest_abs=link, reason="linked by Arkstead for %s" % pid)
    except Exception: pass
    import media; threading.Thread(target=media.build, daemon=True).start()
    return {"ok": True, "link": lrel}


def undo_publish(e):
    """Take a published file out of the library again: only the link goes; the file stays in the plugin's folder."""
    import ruleset
    link = os.path.join(ARCHIVE, ruleset.current_path(e["undo"]["link"])); full = os.path.join(ARCHIVE, e["undo"]["file"])   # the shelf may have been renamed since
    if os.path.islink(link): os.unlink(link)
    subprocess.run(["chflags", "nouchg", full], capture_output=True)
    d = os.path.dirname(link)
    for _ in range(2):                                        # the album and artist folders, once they're empty
        try: os.rmdir(d); d = os.path.dirname(d)
        except OSError: break
    import media; threading.Thread(target=media.build, daemon=True).start()
    return "Taken out of the library (the file is still in the plugin's folder)"


EVENT_NEEDS = {"song.played": "index:read", "library.updated": "index:read"}     # what you play is part of reading the library


def emit(event, **data):
    """Tell running plugins something happened ("song.played", "library.updated"), only those allowed to know.
    Never blocks Arkstead."""
    need = EVENT_NEEDS.get(event)
    for p in list(_procs.values()):
        try:
            if need and need not in perms(p.m): continue
            p.event(event, data)
        except Exception: pass


_KIT = os.path.join(HERE, "ui", "plugin-kit.js")


def page_html(pid):
    """The plugin's page, ready to go into its walled-off frame as one document.

    Everything it needs is put inside: the plugin kit, its own scripts and styles, and its pictures as data. A rule at
    the top (Content-Security-Policy) then stops the page reaching anything at all, Arkstead included, except through
    the kit's messages, and the sites listed in its manifest when it has the "network" permission. The frame has no
    origin of its own (sandbox without allow-same-origin), so it can't read Arkstead's page, cookies or storage."""
    import base64, html as _h
    m = discover().get(pid)
    if not m or _status(m, _state()) != "on": raise LookupError("that plugin is off")
    pg = (m.get("adds") or {}).get("page") or {}
    if not pg.get("html"): raise LookupError("that plugin has no page")
    path, typ = ui_file(pid, pg["html"])
    if not typ.startswith("text/html"): raise LookupError("not found")
    with open(path, encoding="utf-8") as f: doc = f.read()
    base = os.path.dirname(pg["html"])

    def own(ref):                       # a file of the plugin's page part, from a relative reference
        ref = (ref or "").split("?")[0].split("#")[0]
        if not ref or re.match(r"^[a-z]+:|^/|^//", ref, re.I): return None
        try: return ui_file(pid, os.path.normpath(os.path.join(base, ref)))
        except LookupError: return None

    def script(body): return "<script>" + re.sub(r"</(script)", r"<\\/\1", body, flags=re.I) + "</script>"

    def js(mo):
        src = mo.group(2)
        if src.split("?")[0] == "/plugin-kit.js":
            with open(_KIT, encoding="utf-8") as f: return script(f.read())
        hit = own(src)
        if hit and hit[1].startswith("text/javascript"):
            with open(hit[0], encoding="utf-8") as f: return script(f.read())
        return "<!-- left out: %s -->" % _h.escape(src)
    doc = re.sub(r"<script\b[^>]*\bsrc\s*=\s*([\"'])(.*?)\1[^>]*>\s*</script>", js, doc, flags=re.I | re.S)

    def css(mo):
        hit = own(mo.group(2))
        if hit and hit[1].startswith("text/css"):
            with open(hit[0], encoding="utf-8") as f: return "<style>" + re.sub(r"</(style)", r"<\\/\1", f.read(), flags=re.I) + "</style>"
        return ""
    doc = re.sub(r"<link\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1[^>]*>", lambda mo: css(mo) if re.search(r"rel\s*=\s*[\"']?stylesheet", mo.group(0), re.I) else "", doc, flags=re.I)

    def pic(mo):
        hit = own(mo.group(3))
        if hit and hit[1].startswith("image/"):
            with open(hit[0], "rb") as f: data = f.read()
            if len(data) <= 4 << 20: return "%s=%sdata:%s;base64,%s%s" % (mo.group(1), mo.group(2), hit[1].split(";")[0], base64.b64encode(data).decode(), mo.group(2))
        return mo.group(0)
    doc = re.sub(r"\b(src|href)\s*=\s*([\"'])(.*?)\2", pic, doc, flags=re.I)

    sites = " ".join("https://" + re.sub(r"[^a-z0-9.\-:]", "", str(x).lower()) for x in (m.get("network") or []) if str(x).strip()) \
        if "network" in perms(m) else ""
    # "tv": the page's AirPlay video (Safari opens its AirPlay list only from a tap on the page that has the video) may
    # play Arkstead's own TV links, /tv/<secret>/... and nothing else. Arkstead's page puts in its own address
    # (ARK_TV_MEDIA) when it makes the frame, since the page doesn't know which address the browser used.
    tv = " ARK_TV_MEDIA" if "tv" in perms(m) else ""
    rule = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
            "media-src blob: data:%s; connect-src %s; form-action 'none'; base-uri 'none'" % (tv, sites or "'none'"))
    meta = '<meta http-equiv="Content-Security-Policy" content="%s">' % rule
    hm = re.search(r"<head\b[^>]*>", doc, re.I)
    doc = doc[:hm.end()] + meta + doc[hm.end():] if hm else meta + doc
    return {"html": doc, "version": m.get("version") or ""}


def ui_file(pid, rel):
    """A file of the page part (its HTML, script, style, pictures), only while the plugin is on. Never its .py."""
    m = discover().get(pid)
    if not m or _status(m, _state()) != "on": raise LookupError("that plugin is off")
    rel = str(rel or "")
    ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
    if ext not in UI_TYPES or ".." in rel.split("/") or rel.startswith("/") or not _inside(m["_dir"], rel): raise LookupError("not found")
    return os.path.realpath(os.path.join(m["_dir"], rel)), UI_TYPES[ext]

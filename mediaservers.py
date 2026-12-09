"""Jellyfin, Plex and Navidrome: connect the media servers that show the archive on a TV, see which folders each library
covers, warn if a library can see NSFW, add a library for a view (Jellyfin), and ask them to rescan after new rips.

Arkstead never changes media files through a server and never sends a server anything but scan requests and
library setup you press. Server keys stay in _system/media-servers.json (owner-only file) and are never shown
back in the app, given to an assistant, or written to logs.
"""
import datetime as dt, hashlib, json, os, secrets, threading, time, urllib.error, urllib.parse, urllib.request

import media

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import SYSTEM, ARCHIVE
ROOT = os.path.dirname(ARCHIVE)                    # covers both the archive and the Views folder
NSFW = os.path.join(ARCHIVE, __import__("ruleset").folder("nsfw"))
CONF = os.path.join(SYSTEM, "media-servers.json")
KINDS = {"jellyfin": "Jellyfin", "plex": "Plex", "navidrome": "Navidrome"}
DEFAULT_PORT = {"jellyfin": 8096, "plex": 32400, "navidrome": 4533}
import ruleset as _rs
AREAS = [(_rs.folder("music"), "music", _rs.folder("music")), (_rs.folder("videos"), "homevideos", "%s (home videos)" % _rs.folder("videos")), (_rs.folder("photos"), "homevideos", _rs.folder("photos"))]
REFRESH_GAP = 600                                  # after new rips, ask servers to rescan at most every 10 minutes
_lock = threading.Lock()
_cache = {"t": 0, "v": None}
state = {"last_auto": 0, "sig": None}


def audit(event, **f): media.audit(event, **f)


def load():
    try:
        with open(CONF) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"servers": []}


def save(d):
    tmp = CONF + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, CONF)
    _cache["t"] = 0


def public(s):
    """A server as the app may see it: never the key."""
    t = s.get("token") or ""
    return {k: v for k, v in s.items() if k != "token"} | {"has_token": bool(t), "token_hint": ("••••" + t[-4:]) if len(t) > 8 else ("set" if t else "")}


# ---------------------------------------------------------------- talking to a server
def _req(s, method, path, params=None, timeout=8, token=None):
    url = s["url"].rstrip("/") + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    tok = token if token is not None else s.get("token", "")
    h = {"Accept": "application/json", "User-Agent": "Arkstead"}
    if s["kind"] == "jellyfin":
        h["Authorization"] = 'MediaBrowser Client="Arkstead", Device="Mac", DeviceId="arkstead", Version="1"' + (', Token="%s"' % tok if tok else "")
    else:
        h.update({"X-Plex-Product": "Arkstead", "X-Plex-Client-Identifier": "arkstead"})
        if tok: h["X-Plex-Token"] = tok
    req = urllib.request.Request(url, method=method, headers=h, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return json.loads(body) if body.strip()[:1] in (b"{", b"[") else {}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403): raise ValueError("the server refused the key (%s) — check it" % e.code)
        raise ValueError("the server answered %s" % e.code)
    except (urllib.error.URLError, OSError) as e:
        raise ValueError("can't reach %s (%s)" % (s["url"], getattr(e, "reason", e)))


# ---- Navidrome: the Subsonic API (user + salted password token) for ping and scans, and Navidrome's own API for
# library folder paths (Subsonic doesn't say which folders it scans; we need them to keep NSFW out).
def _nd(s, method, params=None, timeout=8, token=None):
    pw = token if token is not None else s.get("token", "")
    salt = secrets.token_hex(6)
    q = {"u": s.get("user", ""), "t": hashlib.md5((pw + salt).encode()).hexdigest(), "s": salt, "v": "1.16.1", "c": "Arkstead", "f": "json"}
    q.update(params or {})
    r = _req(s, "GET", "/rest/%s" % method, q, timeout=timeout, token="").get("subsonic-response") or {}
    if r.get("status") != "ok":
        err = r.get("error") or {}
        if err.get("code") in (40, 41): raise ValueError("Navidrome refused the user name or password")
        if err.get("code") == 50: raise ValueError("that Navidrome user isn't allowed to do this (scans need an admin user)")
        raise ValueError("Navidrome: %s" % (err.get("message") or "no answer"))
    return r


def _nd_native(s, path):
    """Navidrome's own API (log in, then read). Older versions without it just return None."""
    base = s["url"].rstrip("/")
    try:
        req = urllib.request.Request(base + "/auth/login", method="POST", data=json.dumps({"username": s.get("user", ""), "password": s.get("token", "")}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "Arkstead"})
        with urllib.request.urlopen(req, timeout=8) as r: tok = json.loads(r.read()).get("token")
        if not tok: return None
        req = urllib.request.Request(base + path, headers={"x-nd-authorization": "Bearer " + tok, "Accept": "application/json", "User-Agent": "Arkstead"})
        with urllib.request.urlopen(req, timeout=8) as r: return json.loads(r.read())
    except Exception:
        return None


def _clean_url(u, kind):
    u = (u or "").strip().rstrip("/")
    if not u: u = "http://127.0.0.1:%d" % DEFAULT_PORT[kind]
    if "://" not in u: u = "http://" + u
    p = urllib.parse.urlparse(u)
    if p.scheme not in ("http", "https") or not p.hostname: raise ValueError("that doesn't look like a server address")
    if not p.port and p.scheme == "http": u = "%s://%s:%d%s" % (p.scheme, p.hostname, DEFAULT_PORT[kind], p.path)
    return u


def info(s, token=None):
    if s["kind"] == "navidrome":
        r = _nd(s, "ping", token=token)
        return {"name": "Navidrome" if r.get("type", "navidrome") == "navidrome" else r.get("type"), "version": r.get("serverVersion") or r.get("version"), "os": None}
    if s["kind"] == "jellyfin":
        i = _req(s, "GET", "/System/Info", token=token)
        return {"name": i.get("ServerName"), "version": i.get("Version"), "os": i.get("OperatingSystem")}
    i = _req(s, "GET", "/", token=token).get("MediaContainer", {})
    if not i: raise ValueError("no answer from Plex — check the address and token")
    return {"name": i.get("friendlyName"), "version": i.get("version"), "os": i.get("platform")}


def detect():
    """Is a server running on this Mac? (public endpoints, no key)"""
    out = []
    for kind, path in (("jellyfin", "/System/Info/Public"), ("plex", "/identity"), ("navidrome", "/rest/ping.view?f=json")):
        s = {"kind": kind, "url": "http://127.0.0.1:%d" % DEFAULT_PORT[kind]}
        try:
            _req(s, "GET", path, timeout=1.5, token="")
            out.append({"kind": kind, "url": s["url"]})
        except ValueError:
            pass
    return out


# ---------------------------------------------------------------- paths
def to_local(s, p):
    """A path as the server sees it -> the same place on this Mac (servers on a NAS or in Docker see other paths)."""
    srv, loc = (s.get("server_root") or ROOT).rstrip("/"), ROOT
    p = (p or "").rstrip("/")
    if p == srv or p.startswith(srv + "/"): return loc + p[len(srv):]
    return p


def to_server(s, p):
    srv = (s.get("server_root") or ROOT).rstrip("/")
    return srv + p[len(ROOT):] if p == ROOT or p.startswith(ROOT + "/") else p


def _inside(a, b):
    return a == b or a.startswith(b.rstrip("/") + "/")


def judge(local):
    """What part of the archive a library folder shows, and whether it can see NSFW."""
    nsfw = _inside(local, NSFW) or _inside(NSFW, local)
    views = {media.view_root(v): v for v in media.load_views()}
    view = next((v for root, v in views.items() if _inside(local, root)), None)
    if view: what = "view · " + view["name"]
    elif _inside(local, ARCHIVE): what = (os.path.relpath(local, ARCHIVE) if local != ARCHIVE else "the whole archive")
    elif _inside(local, media.VIEWS_ROOT): what = "Views folder"
    else: what = None
    return {"local": local, "what": what, "nsfw": nsfw, "view": view["id"] if view else None, "exists": os.path.isdir(local)}


def libraries(s):
    out = []
    if s["kind"] == "navidrome":
        native = _nd_native(s, "/api/library")
        if isinstance(native, list) and native:
            for l in native:
                out.append({"id": str(l.get("id")), "name": l.get("name"), "type": "music", "paths": [l["path"]] if l.get("path") else []})
        else:
            mf = (_nd(s, "getMusicFolders").get("musicFolders") or {}).get("musicFolder") or []
            known = [to_server(s, s["music_folder"])] if s.get("music_folder") else []
            for l in mf:
                out.append({"id": str(l.get("id")), "name": l.get("name"), "type": "music", "paths": known, "paths_unknown": not known})
    elif s["kind"] == "jellyfin":
        for l in _req(s, "GET", "/Library/VirtualFolders") or []:
            out.append({"id": l.get("ItemId"), "name": l.get("Name"), "type": l.get("CollectionType") or "mixed", "paths": l.get("Locations") or []})
    else:
        for l in _req(s, "GET", "/library/sections").get("MediaContainer", {}).get("Directory", []) or []:
            out.append({"id": l.get("key"), "name": l.get("title"), "type": l.get("type"), "paths": [x.get("path") for x in l.get("Location", [])],
                        "scanning": bool(l.get("refreshing"))})
    for l in out:
        l["folders"] = [judge(to_local(s, p)) | {"server_path": p} for p in l["paths"]]
        l["nsfw"] = any(f["nsfw"] for f in l["folders"])
        l["archive"] = any(f["what"] for f in l["folders"])
    return out


# ---------------------------------------------------------------- status for the page
def status(force=False):
    with _lock:
        if not force and _cache["v"] and time.time() - _cache["t"] < 20: return _cache["v"]
    d = load()
    srvs = []
    for s in d["servers"]:
        p = public(s)
        try:
            p["info"] = info(s); p["libraries"] = libraries(s); p["online"] = True
        except ValueError as e:
            p["online"] = False; p["error"] = str(e); p["libraries"] = []
        srvs.append(p)
    covered = {f["local"] for p in srvs for l in p["libraries"] for f in l["folders"]}
    sugg = []
    for rel, typ, label in AREAS:
        loc = os.path.join(ARCHIVE, rel)
        if os.path.isdir(loc): sugg.append({"local": loc, "name": label.split(" (")[0], "label": label, "type": typ, "covered": any(_inside(c, loc) or _inside(loc, c) for c in covered)})
    for v in media.load_views():
        if v["query"].get("nsfw"): continue
        loc = media.view_root(v)
        t = v["query"].get("type")
        sugg.append({"local": loc, "name": v["name"], "label": "View · " + v["name"], "view": v["id"], "exists": os.path.isdir(loc),
                     "type": "music" if t == "music" else "homevideos" if t in ("video", "photo") else "mixed", "covered": any(_inside(loc, c) for c in covered)})
    v = {"servers": srvs, "suggest": sugg, "detected": [x for x in detect() if not any(s["kind"] == x["kind"] for s in d["servers"])],
         "root": ROOT, "nsfw_root": NSFW, "last_auto": d.get("last_auto"), "kinds": KINDS}
    with _lock: _cache.update(t=time.time(), v=v)
    return v


# ---------------------------------------------------------------- changes (all from buttons the owner presses)
def save_server(body):
    d = load()
    kind = body.get("kind")
    if kind not in KINDS: raise ValueError("pick Jellyfin, Plex or Navidrome")
    old = next((x for x in d["servers"] if x["id"] == body.get("id")), None)
    s = dict(old or {}, kind=kind, url=_clean_url(body.get("url"), kind), name=(body.get("name") or "").strip()[:60] or KINDS[kind],
             auto_refresh=bool(body.get("auto_refresh", True)))
    root = (body.get("server_root") or "").strip().rstrip("/")
    s["server_root"] = root if root and root != ROOT else ""
    tok = (body.get("token") or "").strip()
    if tok: s["token"] = tok
    if kind == "navidrome":
        s["user"] = (body.get("user") or s.get("user") or "").strip()[:80]
        if not s["user"]: raise ValueError("type the Navidrome user name")
        mf = (body.get("music_folder") or "").strip().rstrip("/")
        if mf:
            if not os.path.isdir(mf): raise ValueError("that music folder isn't on this Mac")
            if judge(mf)["nsfw"]: raise ValueError("NSFW stays out of media servers: pick Music or a view, not a folder that holds NSFW")
        s["music_folder"] = mf
    if not s.get("token"): raise ValueError("paste the %s" % {"jellyfin": "API key", "plex": "Plex token", "navidrome": "password"}[kind])
    i = info(s)                                    # test before saving
    s["server_name"] = i.get("name")
    if not old: s["id"] = "%s-%d" % (kind, int(time.time())); s["added"] = dt.datetime.now().isoformat(timespec="seconds")
    d["servers"] = [x for x in d["servers"] if x.get("id") != s["id"]] + [s]
    save(d)
    audit("media-server-saved", source=s["id"], reason="%s · %s" % (KINDS[kind], i.get("name") or s["url"]))
    return public(s) | {"info": i}


def forget(sid):
    d = load()
    n = len(d["servers"]); d["servers"] = [x for x in d["servers"] if x["id"] != sid]
    if len(d["servers"]) == n: raise ValueError("unknown server")
    save(d); audit("media-server-forgotten", source=sid)
    return {"ok": True}


def _srv(sid):
    s = next((x for x in load()["servers"] if x["id"] == sid), None)
    if not s: raise ValueError("unknown server")
    return s


def refresh(sid, lib_id=None, reason="asked"):
    """Ask the server to look for new files. Libraries that can see NSFW are never scanned from here."""
    s = _srv(sid)
    libs = [l for l in libraries(s) if lib_id in (None, l["id"])]
    if lib_id and not libs: raise ValueError("unknown library")
    done, skipped = [], []
    if s["kind"] == "navidrome":         # Navidrome scans everything at once, so it's all or nothing
        allv = libraries(s)
        skipped = [l["name"] for l in allv if l["nsfw"]]
        unknown = [l["name"] for l in allv if l.get("paths_unknown")]
        if skipped: pass
        elif unknown and not any(l["archive"] for l in allv): raise ValueError("tell Arkstead which folder Navidrome scans first (Edit → Music folder), so it can check NSFW stays out")
        else:
            _nd(s, "startScan"); done = [l["name"] for l in allv]
        _cache["t"] = 0
        audit("media-server-refresh", source=sid, reason="%s · %s%s" % (reason, ", ".join(done) or "nothing", " · skipped (can see NSFW): " + ", ".join(skipped) if skipped else ""))
        return {"refreshed": done, "skipped_nsfw": skipped}
    for l in libs:
        if l["nsfw"]: skipped.append(l["name"]); continue
        if lib_id is None and not l["archive"]: continue
        if s["kind"] == "jellyfin":
            _req(s, "POST", "/Items/%s/Refresh" % l["id"], {"Recursive": "true", "MetadataRefreshMode": "Default", "ImageRefreshMode": "Default"})
        else:
            _req(s, "GET", "/library/sections/%s/refresh" % l["id"])
        done.append(l["name"])
    _cache["t"] = 0
    audit("media-server-refresh", source=sid, reason="%s · %s%s" % (reason, ", ".join(done) or "nothing", " · skipped (can see NSFW): " + ", ".join(skipped) if skipped else ""))
    return {"refreshed": done, "skipped_nsfw": skipped}


def add_library(sid, local, name, typ):
    """Jellyfin: make a library for an archive folder or view. Plex has no simple API for this, so the page gives steps."""
    s = _srv(sid)
    local = os.path.realpath(local) if not os.path.islink(local) else local
    j = judge(local)
    if j["nsfw"]: raise ValueError("NSFW stays out of media servers")
    if not j["what"]: raise ValueError("that folder isn't part of the archive")
    if s["kind"] != "jellyfin": raise ValueError("%s libraries are added in %s itself" % (KINDS[s["kind"]], KINDS[s["kind"]]))
    if typ not in ("music", "movies", "tvshows", "homevideos", "mixed", "musicvideos", "books"): typ = "mixed"
    name = (name or os.path.basename(local)).strip()[:60]
    params = {"name": name, "paths": to_server(s, local), "refreshLibrary": "true"}
    if typ != "mixed": params["collectionType"] = typ
    _req(s, "POST", "/Library/VirtualFolders", params, timeout=20)
    _cache["t"] = 0
    audit("media-server-library-added", source=sid, dest_abs=local, reason=name)
    return {"ok": True, "name": name, "server_path": params["paths"]}


# ---------------------------------------------------------------- after new rips: rescan
def _sig():
    out = []
    for p in (os.path.join(SYSTEM, "index.db"), os.path.join(SYSTEM, "views.json")):
        try: out.append(os.stat(p).st_mtime)
        except OSError: out.append(0)
    return tuple(out)


def watcher():
    def loop():
        state["sig"] = _sig()
        while True:
            time.sleep(60)
            try:
                sig = _sig()
                if sig == state["sig"] or time.time() - state["last_auto"] < REFRESH_GAP: continue
                state["sig"] = sig
                d = load()
                todo = [s for s in d["servers"] if s.get("auto_refresh", True)]
                if not todo: continue
                state["last_auto"] = time.time()
                for s in todo:
                    try: refresh(s["id"], reason="archive changed")
                    except ValueError as e: audit("media-server-failed", source=s["id"], error=str(e))
                d = load(); d["last_auto"] = dt.datetime.now().isoformat(timespec="seconds"); save(d)
            except Exception as e:
                audit("media-server-failed", error="watcher: %s" % e)
    threading.Thread(target=loop, daemon=True).start()

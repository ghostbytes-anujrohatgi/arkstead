"""Arkstead's own data (catalog, disc records, settings, logs — the _system folder): see it, copy it somewhere
else as a backup, restore from a copy, or move it to another drive.

Nothing here deletes anything. A backup is a new dated folder; a restore or move copies into a NEW folder and
then points Arkstead at it, so the folder it used before stays exactly as it was (a note is left in it).
Databases are copied with SQLite's backup API (a consistent copy even while in use), every file gets a
SHA-256 in arkstead-data.json, and the copy is re-read and checked before it can be used.
"""
import datetime as dt, hashlib, json, os, shutil, sqlite3, subprocess, sys, threading, time

import paths
import media

SYSTEM, ARCHIVE = paths.SYSTEM, paths.ARCHIVE
MANIFEST = "arkstead-data.json"
STATE = os.path.join(SYSTEM, "appdata.json")
SKIP_TOP = {"archiver", "thumbs", "staging", "status", "__pycache__"}     # code, rebuildable cache, temp and live state
SKIP_SUFFIX = ("-wal", "-shm", ".tmp", ".pid", ".mirror-tmp", ".partial")
KIND = {"catalog.db": "database", "discs.db": "database", "index.db": "database (search index, rebuildable)", "archive.db": "database",
        "discs": "disc logs & look-ups", "logs": "logs (audit log, rips)", "reports": "reports", "plans": "copy plans", "set-aside": "set-aside copies",
        "config": "keys & settings", "thumbs": "preview cache (rebuildable)", "staging": "temporary (rips in progress)", "status": "live status",
        "archiver": "the app itself"}
job = {"state": "idle"}
_lock = threading.Lock()


def audit(event, **f): media.audit(event, **f)


def _load():
    try:
        with open(STATE) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"backups": []}


def _save(d):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, STATE)


_du_cache = {}


def _du(p):
    """Size of a file or folder. Folders are remembered for 5 minutes: walking the data folder on the archive
    drive (disc records, backups, cover work) took seconds every time Settings opened."""
    if os.path.isfile(p): return os.path.getsize(p)
    hit = _du_cache.get(p)
    if hit and time.time() - hit[0] < 300: return hit[1]
    n = _du_walk(p)
    _du_cache[p] = (time.time(), n)
    return n


def _du_walk(p):
    n = 0
    for d, _, fs in os.walk(p):
        for f in fs:
            try: n += os.path.getsize(os.path.join(d, f))
            except OSError: pass
    return n


def _included(rel):
    parts = rel.split(os.sep)
    return parts[0] not in SKIP_TOP and not rel.endswith(SKIP_SUFFIX) and not any(x.startswith("._") or x in (".DS_Store", "__pycache__") for x in parts)


def files(src):
    out = []
    for d, dirs, fs in os.walk(src):
        r0 = os.path.relpath(d, src)
        if r0 != "." and not _included(r0): dirs[:] = []; continue
        for f in fs:
            rel = os.path.normpath(os.path.join(r0, f))
            if _included(rel) and rel != MANIFEST: out.append(rel)
    return sorted(out)


def info():
    items = []
    for name in sorted(os.listdir(SYSTEM)):
        if name.startswith(".") or name.endswith(SKIP_SUFFIX): continue
        p = os.path.join(SYSTEM, name)
        items.append({"name": name, "size": _du(p), "dir": os.path.isdir(p), "included": _included(name),
                      "kind": KIND.get(name) or ("settings" if name.endswith(".json") else "database" if name.endswith(".db") else "notes" if name.endswith(".md") else "")})
    st = _load()
    try: free = shutil.disk_usage(SYSTEM).free
    except OSError: free = None
    vols = []
    for v in sorted(os.listdir("/Volumes")):
        mp = os.path.join("/Volumes", v)
        if os.path.ismount(mp) and os.access(mp, os.W_OK) and not os.path.islink(mp):
            try: vols.append({"name": v, "path": mp, "free": shutil.disk_usage(mp).free})
            except OSError: pass
    home = os.path.expanduser("~")
    return {"data": SYSTEM, "archive": ARCHIVE, "default": paths.DEFAULT_SYSTEM, "moved": paths.MOVED, "location_file": paths.LOCATION_FILE,
            "items": items, "copy_size": sum(i["size"] for i in items if i["included"]), "free": free,
            "backups": st.get("backups", [])[-20:], "job": dict(job), "volumes": vols,
            "places": [{"name": "Documents", "path": os.path.join(home, "Documents")}, {"name": "Home folder", "path": home}],
            "previous": paths.read_location().get("previous")}


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def _copy_one(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    if src.endswith(".db"):
        s = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=30)
        d = sqlite3.connect(tmp)
        try: s.backup(d)
        finally: d.close(); s.close()
        shutil.copystat(src, tmp)
    else:
        shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _check_dest(dest_parent):
    dest_parent = os.path.abspath(os.path.expanduser((dest_parent or "").strip()))
    if not os.path.isdir(dest_parent): raise ValueError("that folder doesn't exist")
    if not os.access(dest_parent, os.W_OK): raise ValueError("can't write there")
    rp = os.path.realpath(dest_parent)
    if rp == os.path.realpath(SYSTEM) or rp.startswith(os.path.realpath(SYSTEM) + os.sep): raise ValueError("pick a folder outside Arkstead's data folder")
    for top in tuple(__import__("ruleset").folder(k) for k in ("music", "photos", "videos", "nsfw")) + ("_Disc Images",):
        if rp.startswith(os.path.realpath(os.path.join(ARCHIVE, top)) + os.sep) or rp == os.path.realpath(os.path.join(ARCHIVE, top)):
            raise ValueError("pick a folder outside the media folders")
    return dest_parent


def _new_dir(parent, name):
    p = os.path.join(parent, name); i = 2
    while os.path.exists(p): p = os.path.join(parent, "%s (%d)" % (name, i)); i += 1
    return p


def read_manifest(folder):
    try:
        with open(os.path.join(folder, MANIFEST)) as f: m = json.load(f)
    except (FileNotFoundError, ValueError):
        raise ValueError("that folder isn't an Arkstead data copy (no %s)" % MANIFEST)
    if m.get("app") != "Arkstead" or not isinstance(m.get("files"), dict): raise ValueError("that folder isn't an Arkstead data copy")
    return m


def verify(folder, m=None, progress=None):
    m = m or read_manifest(folder)
    bad = []
    for i, (rel, f) in enumerate(sorted(m["files"].items())):
        p = os.path.join(folder, rel)
        if not os.path.isfile(p) or os.path.getsize(p) != f["size"] or _sha(p) != f["sha256"]: bad.append(rel)
        if progress: progress(i + 1)
    return bad


def _copy_tree(src, dest, purpose):
    fl = files(src)
    job.update(total=len(fl), done=0, phase="Copying %d files" % len(fl))
    man = {"app": "Arkstead", "kind": purpose, "made": dt.datetime.now().isoformat(timespec="seconds"), "from": src,
           "archive": ARCHIVE, "host": os.uname().nodename, "files": {}}
    for rel in fl:
        s, d = os.path.join(src, rel), os.path.join(dest, rel)
        try: _copy_one(s, d)
        except FileNotFoundError: job["done"] += 1; continue          # a temp file that went away meanwhile
        st = os.stat(d)
        man["files"][rel] = {"size": st.st_size, "sha256": _sha(d), "src_mtime": os.stat(s).st_mtime if os.path.exists(s) else None}
        job["done"] += 1
    with open(os.path.join(dest, MANIFEST), "w") as f: json.dump(man, f, indent=1)
    job.update(phase="Checking the copy", done=0, total=len(man["files"]))
    bad = verify(dest, man, lambda n: job.update(done=n))
    if bad: raise RuntimeError("%d file(s) didn't verify: %s" % (len(bad), ", ".join(bad[:5])))
    return man


def _run(kind, fn):
    with _lock:
        if job.get("state") == "running": raise ValueError("another copy is already running")
        job.clear(); job.update(state="running", kind=kind, started=dt.datetime.now().isoformat(timespec="seconds"), done=0, total=0, phase="Starting")

    def go():
        try:
            job.update(fn() or {}); job["state"] = "done"
        except Exception as e:
            job.update(state="error", error=str(e)[:400]); audit("appdata-failed", error="%s: %s" % (kind, e))
    threading.Thread(target=go, daemon=True).start()
    return dict(job)


def backup(dest_parent):
    parent = _check_dest(dest_parent)
    dest = _new_dir(parent, "Arkstead data %s" % dt.datetime.now().strftime("%Y-%m-%d %H%M"))

    def fn():
        man = _copy_tree(SYSTEM, dest, "backup")
        size = sum(f["size"] for f in man["files"].values())
        d = _load(); d.setdefault("backups", []).append({"path": dest, "made": man["made"], "files": len(man["files"]), "size": size}); _save(d)
        audit("appdata-backup", dest_abs=dest, reason="%d files · %d bytes, verified" % (len(man["files"]), size))
        return {"result": dest, "files": len(man["files"]), "size": size}
    return _run("backup", fn)


def prepare_move(dest_parent):
    parent = _check_dest(dest_parent)
    dest = _new_dir(parent, "Arkstead data")

    def fn():
        man = _copy_tree(SYSTEM, dest, "move")
        audit("appdata-copied-for-move", dest_abs=dest, reason="%d files, verified — waiting for Switch" % len(man["files"]))
        return {"result": dest, "files": len(man["files"]), "ready": dest, "catch_up": True}
    return _run("move", fn)


def prepare_restore(backup_folder, dest_parent):
    src = os.path.abspath(os.path.expanduser((backup_folder or "").strip()))
    m = read_manifest(src)
    parent = _check_dest(dest_parent)
    dest = _new_dir(parent, "Arkstead data (restored %s)" % dt.datetime.now().strftime("%Y-%m-%d %H%M"))

    def fn():
        job.update(phase="Checking the backup", total=len(m["files"]))
        bad = verify(src, m, lambda n: job.update(done=n))
        if bad: raise RuntimeError("the backup is damaged: %d file(s) don't match (%s). Nothing was changed." % (len(bad), ", ".join(bad[:5])))
        man = _copy_tree(src, dest, "restore")
        audit("appdata-copied-for-restore", src_abs=src, dest_abs=dest, reason="backup from %s, %d files verified — waiting for Switch" % (m.get("made"), len(man["files"])))
        return {"result": dest, "files": len(man["files"]), "ready": dest, "catch_up": False, "backup_made": m.get("made")}
    return _run("restore", fn)


def check_backup(folder):
    m = read_manifest(os.path.abspath(os.path.expanduser(folder)))
    return {"made": m.get("made"), "from": m.get("from"), "host": m.get("host"), "files": len(m["files"]),
            "size": sum(f["size"] for f in m["files"].values()), "kind": m.get("kind")}


def busy_reasons():
    """Things that must not be cut off by a restart."""
    import server, devices, mirror
    why = []
    ds = server.disc_status()
    try:
        with open(os.path.join(SYSTEM, "status", "_disc.json")) as f: st = json.load(f)
    except Exception: st = {}
    if ds.get("busy") or (st.get("running") and st.get("state") not in (None, "idle", "waiting", "stopped")):
        why.append("the disc station is reading %s — wait for it to finish" % (st.get("disc") or "a disc"))
    elif ds.get("present"):
        why.append("a disc is in the drive — eject it first (the station restarts too)")
    if any(j.get("running") for j in devices.jobs.values()): why.append("a device is syncing")
    if any(j.get("running") for j in mirror.jobs.values()): why.append("a mirror is copying")
    if media.state.get("building"): why.append("the search index is updating")
    if job.get("state") == "running": why.append("a data copy is still running")
    return why


def switch(target, restart):
    """Point Arkstead at `target` (a verified copy made just now, or the default folder) and restart."""
    target = os.path.abspath(target or "")
    to_default = os.path.normpath(target) == os.path.normpath(paths.DEFAULT_SYSTEM)
    if not to_default:
        if job.get("ready") != target or job.get("state") != "done": raise ValueError("make and check the copy first")
        read_manifest(target)
    elif not os.path.isdir(target): raise ValueError("the default folder isn't there")
    why = busy_reasons()
    if why: raise ValueError("not now: " + "; ".join(why))
    old = SYSTEM
    # logged first, so the record of the switch is in the audit log that moves with the data
    audit("appdata-switched", src_abs=old, dest_abs=target, reason="data folder changed; restarting" if restart else "data folder changed; takes effect at next start")
    if not to_default and job.get("catch_up"):
        # last pass: anything that changed since the copy (databases always), so nothing written meanwhile is lost
        m = read_manifest(target); n = 0
        for rel in files(SYSTEM):
            s = os.path.join(SYSTEM, rel); f = m["files"].get(rel)
            if f and not rel.endswith(".db") and f.get("src_mtime") == os.stat(s).st_mtime: continue
            d = os.path.join(target, rel); _copy_one(s, d)
            m["files"][rel] = {"size": os.path.getsize(d), "sha256": _sha(d), "src_mtime": os.stat(s).st_mtime}; n += 1
        with open(os.path.join(target, MANIFEST), "w") as fh: json.dump(m, fh, indent=1)
        job["caught_up"] = n
    loc = {"data": target, "archive": ARCHIVE, "switched": dt.datetime.now().isoformat(timespec="seconds"), "previous": old}
    if to_default:
        if os.path.exists(paths.LOCATION_FILE):
            os.replace(paths.LOCATION_FILE, paths.LOCATION_FILE + ".unused-%s" % dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    else:
        tmp = paths.LOCATION_FILE + ".tmp"
        with open(tmp, "w") as f: json.dump(loc, f, indent=1)
        os.replace(tmp, paths.LOCATION_FILE)
    try:
        with open(os.path.join(old, "ARKSTEAD-DATA-MOVED.txt"), "a") as f:
            f.write("%s  Arkstead now keeps its data in: %s\n   This folder is the copy it used before. Nothing was deleted; keep it until you're happy.\n" % (loc["switched"], target))
    except OSError: pass
    if restart: threading.Thread(target=_restart, daemon=True).start()
    return {"ok": True, "data": target, "restarting": bool(restart)}


def _restart():
    """Restart the disc station (if it was running) and this web server, so both use the new folder."""
    import server
    time.sleep(1.0)
    had = bool(server.station_pid())
    if had:
        try: os.kill(server.station_pid(), 15)
        except Exception: pass
        for _ in range(50):
            if not server.station_pid(): break
            time.sleep(0.2)
    env = dict(os.environ)
    if had: env["ARCHIVE_AUTOSTART_STATION"] = "1"
    os.execve(sys.executable, [sys.executable, "-I", os.path.join(paths.HERE, "server.py")], env)


def choose_folder(prompt):
    """A native macOS folder picker on this Mac (the server runs here)."""
    try:
        r = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "%s")' % prompt.replace('"', "'")],
                           capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return {"path": None}
    p = r.stdout.strip()
    return {"path": p.rstrip("/") if p else None}

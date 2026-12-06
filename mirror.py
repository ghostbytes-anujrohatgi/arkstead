#!/usr/bin/env python3
"""Mirror drives: a second, verified copy of the whole archive on another drive.

Safety:
  * The archive is only read.  Nothing is ever written to the archive drive or to a drive that holds a source.
  * Every copy is written to a temp file, read back and checked with sha256, then put in place.
  * Nothing on the mirror is ever deleted.  A file that left the archive (moved or renamed) is moved
    on the mirror when it can be recognised (same size + modification time); otherwise the old copy is
    set aside in "<mirror>/_Removed from archive/<date>/…".  You decide when to clear that folder.
  * The mirror keeps its own record in <mirror>/.arkstead-mirror.db (path, size, mtime, sha256),
    so a run can stop at any time and pick up where it left off.
  * Databases are copied with SQLite's backup API (consistent even while the app is running).

Per-file records live in the mirror's own database and in _system/logs/mirror-<id>.jsonl;
the audit log gets one entry per run (and every failure), so it doesn't grow by a million lines.
"""
import datetime as dt, hashlib, json, os, random, re, shutil, sqlite3, subprocess, threading, time

import media

SYSTEM, ARCHIVE = media.SYSTEM, media.ARCHIVE
LOGS = os.path.join(SYSTEM, "logs")
MIRRORS_JSON = os.path.join(SYSTEM, "mirrors.json")
DBNAME = ".arkstead-mirror.db"
REMOVED = "_Removed from archive"
SKIP_NAMES = {".DS_Store", ".Spotlight-V100", ".Trashes", ".fseventsd", ".TemporaryItems", "__pycache__"}
SYS_SKIP = {"staging", "status", "__pycache__"}          # temp / live-state folders in _system
SYS_DBS = ("catalog.db", "discs.db", "index.db")
jobs = {}
_seen = set()


def audit(event, **f): media.audit(event, **f)


def now(): return dt.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- config
def load():
    try:
        with open(MIRRORS_JSON) as f: return json.load(f)
    except FileNotFoundError: return []


def save(ms):
    tmp = MIRRORS_JSON + ".tmp"
    with open(tmp, "w") as f: json.dump(ms, f, indent=1)
    os.replace(tmp, MIRRORS_JSON)


def uuids():
    return {m["uuid"] for m in load() if m.get("uuid")}


def _vols():
    import devices
    return devices.volumes()


def mount_of(m):
    for v in _vols():
        if m.get("uuid") and v["uuid"] == m["uuid"]: return v
    return None


def upsert(body):
    import devices
    name = (body.get("name") or "").strip() or "Mirror"
    ms = load()
    old = next((x for x in ms if x["id"] == body.get("id")), None)
    v = next((x for x in _vols() if x["uuid"] == body.get("uuid")), None) if body.get("uuid") else None
    if not old and not v: raise ValueError("plug the mirror drive in and pick it")
    if v:
        if v["uuid"] in devices.protected_uuids(): raise ValueError("%s holds the archive or a source — it can't be the mirror" % v["name"])
        if v["fs"] == "msdos": raise ValueError("%s is FAT32, which can't hold files over 4 GB (disc images). Use APFS or exFAT." % v["name"])
        if not v["writable"]: raise ValueError("%s is read-only" % v["name"])
        if any(x["uuid"] == v["uuid"] and x["id"] != (old or {}).get("id") for x in ms): raise ValueError("that drive is already a mirror")
    folder = (body.get("folder") or "Arkstead Mirror").strip().strip("/") or "Arkstead Mirror"
    if ".." in folder.split("/"): raise ValueError("bad folder")
    mid = (old or {}).get("id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "mirror"
    if not old and any(x["id"] == mid for x in ms): mid += "-%d" % len(ms)
    m = dict(old or {}, id=mid, name=name, folder=folder, auto=bool(body.get("auto", True)),
             nsfw=bool(body.get("nsfw", True)), system=bool(body.get("system", True)), skip_disliked=bool(body.get("skip_disliked")))
    if v: m.update(uuid=v["uuid"], volume=v["name"], fs=v["fs"], total=v["total"])
    save([x for x in ms if x["id"] != mid] + [m])
    return m


def forget(mid):
    save([x for x in load() if x["id"] != mid])
    return {"forgot": mid, "note": "The copies on the drive were left there."}


# ---------------------------------------------------------------- mirror db
def mdb(root):
    os.makedirs(root, exist_ok=True)
    c = sqlite3.connect(os.path.join(root, DBNAME), timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS files(rel TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, sha TEXT, copied TEXT, verified TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, started TEXT, finished TEXT, result TEXT)")
    c.execute("CREATE INDEX IF NOT EXISTS files_sz ON files(size, mtime_ns)")
    return c


def _readme(root):
    p = os.path.join(root, "READ ME - Arkstead mirror.txt")
    if os.path.exists(p): return
    with open(p, "w") as f:
        f.write("This folder is a verified mirror of your archive, made by Arkstead (Backups page).\n"
                "Same folder layout as the archive. Every file was checked with sha256 after copying.\n"
                "_system holds the catalog, disc database, audit log and rip logs, plus the app itself.\n"
                "'%s' holds old copies of files that later left the archive; nothing here is ever deleted by the app.\n"
                "To restore: copy files back (never move them off this drive until the new copy is verified).\n" % REMOVED)


# ---------------------------------------------------------------- planning
def wanted(m, archive=ARCHIVE):
    """{rel: (abs, size, mtime_ns)} for everything the mirror should hold. Symlinks (views) are skipped."""
    out = {}
    for top in sorted(os.listdir(archive)):
        if top.startswith(".") or top in SKIP_NAMES: continue
        if top == "NSFW" and not m.get("nsfw", True): continue
        if top == "_system" and not m.get("system", True): continue
        base = os.path.join(archive, top)
        if os.path.islink(base): continue
        if os.path.isfile(base):
            st = os.stat(base); out[top] = (base, st.st_size, st.st_mtime_ns); continue
        stack = [base]
        while stack:
            d = stack.pop()
            try: it = list(os.scandir(d))
            except OSError: continue
            for e in it:
                if e.name in SKIP_NAMES or e.name.startswith("._"): continue
                rel = os.path.relpath(e.path, archive)
                parts = rel.split(os.sep)
                if parts[0] == "_system":
                    if len(parts) > 1 and parts[1] in SYS_SKIP: continue
                    if e.name.endswith(("-wal", "-shm", ".tmp", ".pid")) or (len(parts) == 2 and e.name in SYS_DBS): continue
                if e.name == "_Views" or e.is_symlink(): continue
                if e.is_dir(follow_symlinks=False): stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    out[rel] = (e.path, st.st_size, st.st_mtime_ns)
    if m.get("skip_disliked"):                       # only when you ask; tired songs are always mirrored
        for p in media.marks()["dislike"]: out.pop(p.replace("/", os.sep), None)
    import paths
    if paths.MOVED and m.get("system", True) and os.path.normpath(archive) == os.path.normpath(ARCHIVE) and os.path.isdir(SYSTEM):
        # Arkstead's data lives outside the archive now: mirror it as _system/ (the code stays from the archive)
        for rel in [r for r in out if r.startswith("_system" + os.sep) and not r.startswith(os.path.join("_system", "archiver") + os.sep)]:
            del out[rel]
        for d, dirs, files in os.walk(SYSTEM):
            r0 = os.path.relpath(d, SYSTEM)
            top = r0.split(os.sep)[0]
            if top in SYS_SKIP or top in ("archiver", "thumbs"): dirs[:] = []; continue
            dirs[:] = [x for x in dirs if x not in SKIP_NAMES and not x.startswith(".")]
            for f in files:
                if f in SKIP_NAMES or f.startswith("._") or f.endswith(("-wal", "-shm", ".tmp", ".pid")) or (r0 == "." and f in SYS_DBS): continue
                full = os.path.join(d, f)
                try: st = os.stat(full)
                except OSError: continue
                out[os.path.normpath(os.path.join("_system", r0, f))] = (full, st.st_size, st.st_mtime_ns)
    return out


def plan(mid, archive=ARCHIVE, root=None):
    m = next(x for x in load() if x["id"] == mid) if root is None else {"id": mid, "nsfw": True, "system": True}
    vol = None
    if root is None:
        vol = mount_of(m)
        root = os.path.join(vol["mount"], m["folder"]) if vol else None
    want = wanted(m, archive)
    have = {}
    if root and os.path.exists(os.path.join(root, DBNAME)):
        c = mdb(root)
        have = {r[0]: (r[1], r[2]) for r in c.execute("SELECT rel, size, mtime_ns FROM files")}
        c.close()
    add, change, same = [], [], 0
    for rel, (src, size, mt) in want.items():
        h = have.get(rel)
        if h is None: add.append(rel)
        elif h != (size, mt): change.append(rel)
        else: same += 1
    gone = [r for r in have if r not in want and not r.startswith(REMOVED + "/")]
    # moves: a new path whose size+mtime equals exactly one gone path
    by_key = {}
    for r in gone: by_key.setdefault(have[r], []).append(r)
    moves, add2 = [], []
    for rel in add:
        k = (want[rel][1], want[rel][2])
        if len(by_key.get(k) or []) == 1:
            moves.append((by_key.pop(k)[0], rel))
        else: add2.append(rel)
    moved_from = {a for a, _ in moves}
    retire = [r for r in gone if r not in moved_from]
    bytes_add = sum(want[r][1] for r in add2 + change)
    return {"mirror": m, "root": root, "connected": root is not None,
            "free": vol["free"] if vol else (shutil.disk_usage(root).free if root and os.path.exists(root) else None),
            "total": vol["total"] if vol else None, "want": want, "add": add2, "change": change, "moves": moves, "retire": retire,
            "same": same, "bytes_add": bytes_add, "bytes_all": sum(x[1] for x in want.values())}


def summary(p):
    n = lambda xs: xs[:40]
    top = {}
    for r in p["add"] + p["change"]:
        k = r.split("/")[0]; top[k] = top.get(k, 0) + p["want"][r][1]
    return {k: v for k, v in p.items() if k not in ("want", "add", "change", "moves", "retire")} | {
        "n_add": len(p["add"]), "n_change": len(p["change"]), "n_move": len(p["moves"]), "n_retire": len(p["retire"]),
        "add": n(p["add"]), "change": n(p["change"]), "moves": [list(x) for x in p["moves"][:40]], "retire": n(p["retire"]),
        "by_top": sorted(top.items(), key=lambda x: -x[1]), "fits": p["free"] is None or p["bytes_add"] < p["free"] * 0.98}


# ---------------------------------------------------------------- copying
def _copy_verified(src, dst, job=None):
    """Copy src -> dst via a temp file; sha256 while reading, read the temp back and compare. Returns sha."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = os.path.join(os.path.dirname(dst), ".%s.mirror-tmp" % os.path.basename(dst)[:200])
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                b = fi.read(4 << 20)
                if not b: break
                h.update(b); fo.write(b)
                if job is not None:
                    job["bytes_done"] += len(b)
                    if job.get("stop"): raise InterruptedError("stopped")
            fo.flush(); os.fsync(fo.fileno())
        sha = h.hexdigest()
        h2 = hashlib.sha256()
        with open(tmp, "rb") as f:
            for b in iter(lambda: f.read(4 << 20), b""): h2.update(b)
        if h2.hexdigest() != sha: raise IOError("copy didn't verify (sha256 differs after writing)")
        shutil.copystat(src, tmp)
        os.replace(tmp, dst)
        return sha
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(4 << 20), b""): h.update(b)
    return h.hexdigest()


def _set_aside(root, rel, stamp):
    """Move the mirror's own copy out of the way (inside the mirror). Never deletes."""
    src = os.path.join(root, rel)
    if not os.path.exists(src): return None
    dst = os.path.join(root, REMOVED, stamp, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    base, ext = os.path.splitext(dst); k = 2
    while os.path.exists(dst): dst = "%s (%d)%s" % (base, k, ext); k += 1
    os.rename(src, dst)
    return os.path.relpath(dst, root)


def run(mid, reason="manual", archive=ARCHIVE, root=None):
    """Start a mirror run in the background. Returns the job."""
    if any(j["mirror"] == mid and j["running"] for j in jobs.values()): raise ValueError("already running")
    jid = time.strftime("%Y%m%d-%H%M%S")
    job = {"id": jid, "mirror": mid, "reason": reason, "running": True, "phase": "Looking at what changed", "total": 0, "done": 0,
           "bytes_total": 0, "bytes_done": 0, "copied": 0, "updated": 0, "moved": 0, "set_aside": 0, "failed": [],
           "current": "", "started": now(), "stop": False}
    jobs[jid] = job

    def go():
        logf = os.path.join(LOGS, "mirror-%s.jsonl" % jid)
        flog = open(logf, "a", encoding="utf-8")
        def rec(**r): flog.write(json.dumps(dict(r, ts=now()), ensure_ascii=False) + "\n")
        try:
            p = plan(mid, archive, root)
            if p["root"] is None: raise ValueError("%s isn't plugged in" % p["mirror"].get("name", mid))
            import devices
            vol = mount_of(p["mirror"]) if root is None else None
            if vol and vol["uuid"] in devices.protected_uuids(): raise ValueError("refusing to write to the archive or a source drive")
            if not summary(p)["fits"]:
                raise ValueError("not enough space: needs %s, %s free" % (media_fmt(p["bytes_add"]), media_fmt(p["free"])))
            r0 = p["root"]; _readme(r0)
            c = mdb(r0)
            c.execute("INSERT OR REPLACE INTO runs(id, started) VALUES(?,?)", (jid, job["started"])); c.commit()
            stamp = dt.date.today().isoformat()
            job.update(total=len(p["moves"]) + len(p["retire"]) + len(p["add"]) + len(p["change"]), bytes_total=p["bytes_add"])
            # 1. moves and set-asides (inside the mirror only)
            job["phase"] = "Following renames"
            for a, b in p["moves"]:
                if job["stop"]: break
                try:
                    dst = os.path.join(r0, b); os.makedirs(os.path.dirname(dst), exist_ok=True)
                    if os.path.exists(dst): raise IOError("something is already at %s" % b)
                    os.rename(os.path.join(r0, a), dst)
                    c.execute("UPDATE files SET rel=? WHERE rel=?", (b, a)); job["moved"] += 1; rec(op="moved", src=a, dst=b)
                except Exception as e:
                    job["failed"].append({"path": b, "error": str(e)}); rec(op="failed", path=b, error=str(e))
                job["done"] += 1
            for r in p["retire"]:
                if job["stop"]: break
                try:
                    to = _set_aside(r0, r, stamp)
                    if to: c.execute("INSERT OR REPLACE INTO files(rel, size, mtime_ns, sha, copied) SELECT ?, size, mtime_ns, sha, copied FROM files WHERE rel=?", (to, r))
                    c.execute("DELETE FROM files WHERE rel=?", (r,))        # the file itself was moved aside, not deleted
                    job["set_aside"] += 1; rec(op="set-aside", path=r, to=to)
                except Exception as e:
                    job["failed"].append({"path": r, "error": str(e)}); rec(op="failed", path=r, error=str(e))
                job["done"] += 1
            c.commit()
            # 2. new and changed files (biggest folders last so the small stuff is safe early)
            job["phase"] = "Copying and verifying"
            todo = [(r, False) for r in p["add"]] + [(r, True) for r in p["change"]]
            todo.sort(key=lambda x: (x[0].split("/")[0] in ("_Disc Images", "Videos"), x[0]))
            for i, (rel, changed) in enumerate(todo):
                if job["stop"]: break
                src, size, mt = p["want"][rel]
                job["current"] = rel
                dst = os.path.join(r0, rel)
                try:
                    if changed and os.path.exists(dst):
                        # archive copy was updated (e.g. tags written): replace ours after the new copy verifies
                        pass
                    elif os.path.exists(dst):
                        # a file we have no record of: only adopt it if it's identical, never overwrite it
                        if os.path.getsize(dst) == size and _sha(dst) == _sha(src):
                            c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,NULL)", (rel, size, mt, _sha(dst), now()))
                            job["done"] += 1; job["bytes_done"] += size; continue
                        raise IOError("a different file is already there on the mirror; left it alone")
                    st0 = os.stat(src)
                    sha = _copy_verified(src, dst, job)
                    st1 = os.stat(src)
                    if (st0.st_size, st0.st_mtime_ns) != (st1.st_size, st1.st_mtime_ns): raise IOError("file changed while it was being copied; next run picks it up")
                    c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,NULL)", (rel, size, mt, sha, now()))
                    job["updated" if changed else "copied"] += 1
                    rec(op="updated" if changed else "copied", path=rel, sha256=sha, size=size)
                except InterruptedError:
                    break
                except Exception as e:
                    job["failed"].append({"path": rel, "error": str(e)}); rec(op="failed", path=rel, error=str(e))
                    audit("mirror-failed", source=mid, src_abs=src, dest_abs=dst, error=str(e)[:300])
                job["done"] += 1
                if i % 50 == 0: c.commit()
            c.commit()
            # 3. databases, consistent snapshot via SQLite backup
            if p["mirror"].get("system", True) and not job["stop"]:
                job["phase"] = "Copying the catalog databases"
                for name in SYS_DBS:
                    s = os.path.join(SYSTEM, name)
                    if not os.path.exists(s): continue
                    d = os.path.join(r0, "_system", name); os.makedirs(os.path.dirname(d), exist_ok=True)
                    try:
                        src_c = sqlite3.connect("file:%s?mode=ro" % s, uri=True, timeout=30)
                        tmp = d + ".mirror-tmp"
                        dst_c = sqlite3.connect(tmp); src_c.backup(dst_c); dst_c.close(); src_c.close()
                        os.replace(tmp, d); rec(op="db-snapshot", path="_system/" + name)
                    except Exception as e:
                        job["failed"].append({"path": "_system/" + name, "error": str(e)})
            stopped = job["stop"]
            res = "%s%d copied · %d updated · %d followed renames · %d set aside%s" % (
                "stopped part-way · " if stopped else "", job["copied"], job["updated"], job["moved"], job["set_aside"],
                " · %d failed" % len(job["failed"]) if job["failed"] else "")
            c.execute("UPDATE runs SET finished=?, result=? WHERE id=?", (now(), res, jid)); c.commit(); c.close()
            job.update(running=False, finished=now(), result=res, phase="Stopped" if stopped else "Done", current="")
            if root is None:
                ms = load()
                for x in ms:
                    if x["id"] == mid: x.update(last_run=job["finished"], last_result=res, last_ok=not job["failed"] and not stopped)
                save(ms)
            audit("mirror-run", source=mid, dest_abs=r0, reason="%s · %s (%s) · per-file list in logs/mirror-%s.jsonl" % (p["mirror"].get("name", mid), res, reason, jid))
        except Exception as e:
            job.update(running=False, finished=now(), error=str(e), phase="Failed", current="")
            audit("mirror-failed", source=mid, error=str(e)[:300])
        finally:
            flog.close()
    threading.Thread(target=go, daemon=True).start()
    return job


def stop(mid):
    for j in jobs.values():
        if j["mirror"] == mid and j["running"]: j["stop"] = True; return {"stopping": True}
    raise ValueError("not running")


def verify(mid, n=200, root=None, archive=ARCHIVE):
    """Re-hash a sample of mirrored files (least recently verified first) and compare with the recorded sha256.
    Also re-hashes the archive's copy when it hasn't changed since, so rot on either side shows up. Read-only."""
    if root is None:
        m = next(x for x in load() if x["id"] == mid); v = mount_of(m)
        if not v: raise ValueError("not plugged in")
        root = os.path.join(v["mount"], m["folder"])
    c = mdb(root)
    rows = c.execute("SELECT rel, size, mtime_ns, sha FROM files WHERE rel NOT LIKE ? AND rel NOT LIKE '_system/%' ORDER BY verified IS NOT NULL, verified LIMIT ?",
                     (REMOVED + "/%", int(n))).fetchall()
    out = {"checked": 0, "ok": 0, "mirror_bad": [], "archive_bad": [], "missing": [], "bytes": 0}
    for rel, size, mt, sha in rows:
        mp, ap = os.path.join(root, rel), os.path.join(archive, rel)
        if not os.path.exists(mp): out["missing"].append(rel); continue
        good = _sha(mp) == sha
        out["checked"] += 1; out["bytes"] += size or 0
        if not good:
            out["mirror_bad"].append(rel)
            c.execute("UPDATE files SET mtime_ns=-1 WHERE rel=?", (rel,))     # next run sees it as changed and re-copies our damaged copy
        try:
            st = os.stat(ap)
            if (st.st_size, st.st_mtime_ns) == (size, mt) and _sha(ap) != sha: out["archive_bad"].append(rel)
        except OSError: pass
        if good: out["ok"] += 1; c.execute("UPDATE files SET verified=? WHERE rel=?", (now(), rel))
    c.commit()
    total = c.execute("SELECT COUNT(*), SUM(verified IS NOT NULL) FROM files").fetchone(); c.close()
    out.update(total=total[0], ever_verified=total[1] or 0)
    bad = out["mirror_bad"] + out["archive_bad"] + out["missing"]
    if mid:
        audit("mirror-verified" if not bad else "mirror-failed", source=mid, dest_abs=root,
              reason="checked %d files: %d ok, %d bad on mirror, %d bad in archive, %d missing" % (out["checked"], out["ok"], len(out["mirror_bad"]), len(out["archive_bad"]), len(out["missing"])))
        ms = load()
        for x in ms:
            if x["id"] == mid: x.update(last_verify=now(), last_verify_result="%d ok · %d problems" % (out["ok"], len(bad)))
        save(ms)
    return out


def eject(mid):
    m = next(x for x in load() if x["id"] == mid); v = mount_of(m)
    if not v: raise ValueError("not plugged in")
    if any(j["mirror"] == mid and j["running"] for j in jobs.values()): raise ValueError("wait for the mirror run to finish, or stop it")
    r = subprocess.run(["diskutil", "eject", v["mount"]], capture_output=True, text=True, timeout=60)
    if r.returncode: raise ValueError(r.stderr.strip() or r.stdout.strip() or "eject failed")
    _seen.discard(v["uuid"])
    return {"ejected": v["name"]}


def media_fmt(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB": return ("%.0f %s" if u in ("B", "KB") else "%.1f %s") % (n, u)
        n /= 1024


def status():
    import devices
    vs = devices.volumes()
    out = []
    for m in load():
        v = next((x for x in vs if m.get("uuid") and x["uuid"] == m["uuid"]), None)
        root = os.path.join(v["mount"], m["folder"]) if v else None
        held = None
        if root and os.path.exists(os.path.join(root, DBNAME)):
            try:
                c = sqlite3.connect("file:%s?mode=ro" % os.path.join(root, DBNAME), uri=True, timeout=5)
                held = c.execute("SELECT COUNT(*), COALESCE(SUM(size),0), SUM(verified IS NOT NULL) FROM files WHERE rel NOT LIKE ?", (REMOVED + "/%",)).fetchone(); c.close()
            except Exception: pass
        out.append(dict(m, connected=bool(v), mount=v["mount"] if v else None, free=v["free"] if v else None, total=v["total"] if v else m.get("total"),
                        held_files=held[0] if held else None, held_bytes=held[1] if held else None, verified_files=held[2] if held else None,
                        job=next((dict(j) for j in sorted(jobs.values(), key=lambda j: j["id"], reverse=True) if j["mirror"] == m["id"]), None)))
    mine = uuids()
    try: arch = shutil.disk_usage(ARCHIVE)
    except OSError: arch = None
    return {"mirrors": out, "drives": [v for v in vs if v["uuid"] not in mine],
            "archive": {"used": arch.used if arch else None, "drive_total": arch.total if arch else None}}


def watcher(every=6):
    """Run a mirror when its drive is plugged in (if set to)."""
    def loop():
        _seen.update(v["uuid"] for v in _vols())
        while True:
            time.sleep(every)
            try:
                cur = {v["uuid"] for v in _vols()}
                for m in load():
                    if m.get("auto", True) and m.get("uuid") in cur - _seen:
                        try: run(m["id"], reason="plugged in")
                        except Exception as e: audit("mirror-failed", source=m["id"], error="auto-run: %s" % e)
                _seen.clear(); _seen.update(cur)
            except Exception:
                pass
    threading.Thread(target=loop, daemon=True).start()

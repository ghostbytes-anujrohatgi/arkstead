#!/usr/bin/env python3
"""Arkstead: local web UI for the media archive.  http://127.0.0.1:8787  (localhost only)

Reads catalog.db live and launches archiver.py jobs (scan / plan / approve /
apply) as subprocesses.  Source material is never touched by this server.
"""
import datetime as dt, hashlib, json, secrets, os, re, shutil, sqlite3, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
ThreadingHTTPServer.request_queue_size = 512     # the default of 5 turns away callers once a few dozen tabs poll at once
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys; _h = os.path.dirname(os.path.abspath(__file__)); _sys.path.insert(0, _h) if _h not in _sys.path else None
import tools  # noqa: E402  (where every outside program is found)
tools.use_everywhere()       # every program (ffmpeg, flac, ...) is found the same way, bundled or installed
from paths import SYSTEM, ARCHIVE  # noqa: E402  (one setting for every module)
import rodb  # noqa: E402  (shared read connections to our own databases, pages kept in memory)
import perfstats  # noqa: E402  (speed check: per-request timing, saved speed-test runs)
import outcalls; outcalls.install()  # noqa: E402  (recent outside calls, for Integrations)
import ruleset  # noqa: E402  (your ruleset: album folder names, date folders, cut-offs)
DB = os.path.join(SYSTEM, "catalog.db")
LOGS = os.path.join(SYSTEM, "logs")
PORT = int(os.environ.get("PORT", 8787))
PY = tools.python()
ENV = tools.env()
TOOLS = ["ffmpeg", "ffprobe", "exiftool", "flac", "metaflac", "fpcalc", "cd-paranoia", "ddrescue", "HandBrakeCLI"]

jobs = {}           # id -> {cmd, source, proc, log, started}
_cache = {}         # key -> (timestamp, value)
_cache_locks = {}
_cache_guard = threading.Lock()


def cached(key, ttl, fn):
    """Return a recent result. When it's older than ttl, answer with it at once and rebuild it in the background
    (one rebuild per key at a time), so a slow rebuild never makes a page or a poll wait. Only the very first ask
    (or the first after a change cleared it with _cache.pop) waits for the work."""
    import time as _t
    hit = _cache.get(key)
    if hit and _t.time() - hit[0] < ttl:
        return hit[1]
    with _cache_guard:
        lock = _cache_locks.setdefault(key, threading.Lock())
    if hit is not None:
        if lock.acquire(blocking=False):
            def rebuild():
                try: _cache[key] = (_t.time(), fn())
                except Exception: pass
                finally: lock.release()
            threading.Thread(target=rebuild, daemon=True, name="rebuild " + key).start()
        return hit[1]
    with lock:
        hit = _cache.get(key)                    # someone else just built it while we waited
        if hit and _t.time() - hit[0] < ttl: return hit[1]
        val = fn()
        _cache[key] = (_t.time(), val)
        return val


jobs_lock = threading.Lock()


def q(sql, *p):
    return rodb.rows(DB, sql, p, 15)        # one shared read connection that keeps the catalog's pages in memory


def read_status(name):
    try:
        with open(os.path.join(SYSTEM, "status", name + ".json")) as f:
            return json.load(f)
    except Exception:
        return None


def tail(path, n=40):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 16000))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except Exception:
        return []


def drives():
    out = []
    for v, p in tools.drive_folders():
        if v in ("Recovery", "Preboot", "VM", "Update"): continue
        try:
            du = shutil.disk_usage(p)
        except Exception:
            continue
        if du.total < 1e9: continue
        out.append({"name": v, "total": du.total, "used": du.used, "free": du.free,
                    "archive": os.path.realpath(ARCHIVE).startswith(os.path.realpath(p) + "/")})
    return out


_drive_cache = {"t": 0, "v": None}


def disc_status():
    """Is there a disc in the drive? While the disc station is reading, asking the drive (drutil) blocks for
    seconds and leaves stuck processes behind, so then we answer from the station's own status instead."""
    try:
        with open(os.path.join(SYSTEM, "status", "_disc.json")) as f: st = json.load(f)
    except Exception:
        st = {}
    if st.get("running") and st.get("state") in ("ripping", "imaging", "working", "scanning", "identifying"):
        return {"present": True, "drive": "busy reading %s" % (st.get("disc") or "a disc"), "media": st.get("kind") or "", "busy": True}
    if _drive_cache["v"] is not None and time.time() - _drive_cache["t"] < 20:
        return _drive_cache["v"]
    try:
        out = subprocess.run(["drutil", "status"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return {"present": False, "text": ""}
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    typ = next((re.split(r"\s{2,}", l.split(":", 1)[1].strip())[0] for l in lines if l.startswith("Type:")), "")
    v = {"present": bool(lines), "drive": lines[1] if len(lines) > 1 else "", "media": typ}
    _drive_cache.update(t=time.time(), v=v)
    return v


# ---------------------------------------------------------------- API
def api_overview(_):
    return cached("overview", 4, _overview)


_ov_sql = {"sig": None, "v": None}


def _catalog_sig():
    """Changes whenever the catalog is written (the main file or its write-ahead log)."""
    out = []
    for suffix in ("", "-wal"):
        try: st = os.stat(DB + suffix); out.append((st.st_mtime_ns, st.st_size))
        except OSError: out.append(None)
    return tuple(out)


def _overview_counts():
    """Per-source file and plan counts. Only re-read when the catalog changed: on the archive drive these
    queries take a second or more, and every open tab asks for the overview every 3 s."""
    sig = _catalog_sig()
    if _ov_sql["sig"] == sig and _ov_sql["v"] is not None: return _ov_sql["v"]
    rows, archived = [], 0
    if os.path.exists(DB):
        for s in q("SELECT * FROM sources ORDER BY id"):
            if json.loads(s["config"] or "{}").get("removed"): continue     # taken off the list; its records stay
            sid = s["id"]
            f = q("SELECT COUNT(*) n, COALESCE(SUM(size),0) bytes, SUM(sha256 IS NOT NULL) hashed, "
                  "SUM(meta IS NOT NULL) meta, SUM(kind IN ('audio','image','video')) media FROM files WHERE source_id=?", sid)[0]
            p = q("SELECT status, action, COUNT(*) n, COALESCE(SUM(f.size),0) bytes FROM plan JOIN files f ON f.id=plan.file_id "
                  "WHERE plan.source_id=? GROUP BY 1,2", sid)
            rows.append((s, f, p))
        archived = q("SELECT COUNT(*) n FROM archive")[0]["n"]
    _ov_sql.update(sig=sig, v=(rows, archived))
    return rows, archived


def _overview():
    rows, archived = _overview_counts()
    sources = [{"name": s["name"], "root": s["root"], "config": json.loads(s["config"] or "{}"),
                "files": f, "plan": p, "status": read_status(s["name"]),
                "report": os.path.exists(os.path.join(SYSTEM, "plans", s["name"] + ".md"))} for s, f, p in rows]
    return {"sources": sources, "archived": archived, "drives": drives(), "disc": disc_status(),
            "tools": {t: bool(shutil.which(t, path=ENV["PATH"])) for t in TOOLS}}


def api_summary(qs):
    name = qs.get("source", [""])[0]
    return cached("summary:" + name, 8, lambda: _summary(name))


def _summary(name):
    return q("SELECT p.action, COALESCE(p.category,'') category, p.status, COUNT(*) n, COALESCE(SUM(f.size),0) bytes, "
             "SUM(p.confidence='low') low FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id "
             "WHERE s.name=? GROUP BY 1,2,3 ORDER BY 1, 5 DESC", name)


def api_plan(qs):
    g = lambda k, d="": qs.get(k, [d])[0]
    where, params = ["s.name=?"], [g("source")]
    for k in ("action", "category", "confidence", "status"):
        if g(k): where.append("p.%s=?" % k); params.append(g(k))
    if g("q"):
        where.append("(f.relpath LIKE ? OR p.dest LIKE ?)"); params += ["%" + g("q") + "%"] * 2
    lim, off = min(int(g("limit", "200")), 1000), int(g("offset", "0"))
    base = "FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE " + " AND ".join(where)
    total = q("SELECT COUNT(*) n " + base, *params)[0]["n"]
    rows = q("SELECT p.id, f.relpath, f.size, f.kind, p.action, p.category, p.dest, p.reason, p.confidence, p.status, p.error "
             + base + " ORDER BY COALESCE(p.dest, f.relpath) LIMIT ? OFFSET ?", *(params + [lim, off]))
    try:
        import archiver as ar
        src = q("SELECT id, config FROM sources WHERE name=?", g("source"))[0]
        cfg = json.loads(src["config"] or "{}")
        ovs = {r["prefix"]: r for r in q("SELECT * FROM plan_overrides WHERE source_id=?", src["id"])}
        for r in rows:
            r["nsfw"] = ar.is_nsfw(r["relpath"], cfg)
            o = ar.override_for(ovs, r["relpath"]) if ovs else None
            if o: r["rule"] = {"prefix": o[0], "action": o[1]["action"], "kind": o[1]["kind"], "dest": o[1]["dest"]}
    except Exception:
        pass
    return {"total": total, "rows": rows}


def api_plan_groups(qs):
    """A plan grouped by where its files go, for the grouped Plan page: copies by destination folder,
    the low-confidence guesses on their own, and what isn't copied (duplicates, skipped) in one group."""
    name = qs.get("source", [""])[0]
    rows = q("SELECT p.action, p.status, p.confidence, p.dest, COALESCE(p.category,'') category, f.size "
             "FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE s.name=?", name)
    groups, low, notc = {}, {"key": "", "kind": "low", "n": 0, "bytes": 0, "st": {}}, {"key": "", "kind": "not", "n": 0, "bytes": 0, "dup": 0, "skip": 0}
    for r in rows:
        if r["action"] != "copy":
            notc["n"] += 1; notc["bytes"] += r["size"] or 0
            notc["dup" if r["action"] == "dup" else "skip"] += 1
            continue
        if r["confidence"] == "low" and r["status"] in ("pending", "approved"):
            g = low
        else:
            parts = (r["dest"] or "").split("/")[:-1]
            depth = 3 if parts and parts[0] in (ruleset.folder("music"), ruleset.folder("videos"), ruleset.folder("nsfw")) else 2
            key = "/".join(parts[:depth]) or "(top level)"
            g = groups.setdefault(key, {"key": key, "kind": "dest", "n": 0, "bytes": 0, "st": {}, "nsfw": key.startswith(ruleset.folder("nsfw")) or r["category"].startswith("nsfw")})
        g["n"] += 1; g["bytes"] += r["size"] or 0
        g["st"][r["status"]] = g["st"].get(r["status"], 0) + 1
    out = sorted(groups.values(), key=lambda g: (-sum(v for k, v in g["st"].items() if k != "done"), -g["n"]))
    if low["n"]: out.append(low)
    if notc["n"]: out.append(notc)
    return {"groups": out}


def api_plan_edit(body):
    """The owner's changes to a plan: NSFW / not NSFW, skip, keep with a destination, treat as another type,
    back to automatic. Stored as rules per file or folder, then the plan is rebuilt (pending rows only;
    files already copied are never moved by this)."""
    import archiver as ar
    name, op = str(body.get("source") or ""), body.get("op")
    paths = [str(p) for p in (body.get("paths") or []) if str(p).strip("/")]
    if not paths: raise ValueError("nothing selected")
    c = ar.db()
    src = c.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
    if not src: raise ValueError("unknown source")
    if op == "nsfw": ar.set_nsfw(c, src, paths, True)
    elif op == "not-nsfw": ar.set_nsfw(c, src, paths, False)
    elif op == "skip": ar.set_overrides(c, src["id"], paths, action="skip")
    elif op == "keep": ar.set_overrides(c, src["id"], paths, action="copy", dest=body.get("dest") or "")
    elif op == "kind":
        if body.get("kind") not in ("audio", "image", "video", "doc", "other"): raise ValueError("unknown type")
        ar.set_overrides(c, src["id"], paths, kind=body["kind"])
    elif op == "reset": ar.set_overrides(c, src["id"], paths, reset=True)
    else: raise ValueError("unknown change")
    ar.audit_file("plan-edited", source=name, op=op, paths=paths[:50], n=len(paths), dest=body.get("dest"), kind=body.get("kind"),
                  by="owner (web UI)")
    c.close()
    r = subprocess.run([PY, "-I", os.path.join(HERE, "archiver.py"), "plan", name], capture_output=True, text=True, timeout=900)
    if r.returncode != 0: raise ValueError("re-planning failed: %s" % (r.stderr or r.stdout)[-300:])
    return {"ok": True}


LOOSE_DIRS = ("Unknown album", "Floating songs", "Loose songs")   # Music/CD/<this>/<disc id>: a disc's songs that have no album


def api_recent(qs):
    """What came into the archive lately (see _recent). Kept for 15 s and rebuilt in the background after that:
    it reads every recent disc's folder on the archive drive."""
    days = max(1, min(int((qs.get("days") or ["30"])[0] or 30), 3650))
    return cached("recent:%d" % days, 15, lambda: _recent(days))


def _recent(days):
    """What came into the archive lately, newest first: each finished disc rip and each copy run
    (one group per source per day). NSFW items are only counted, never named or previewed."""
    import uiapi as _u, vcd
    since = (dt.datetime.now() - dt.timedelta(days=days)).isoformat()
    groups, nsfw = [], {"files": 0, "bytes": 0}
    discs = {d["id"]: d for d in dq("SELECT id, kind, state, finished, artist, album, year, dest, label, volume FROM discs")}

    def cover_of(rel):
        p = os.path.join(ARCHIVE, rel)
        c = next((c for c in _u.COVER_NAMES if os.path.exists(os.path.join(p, c))), "")
        return os.path.join(rel, c) if c else ""

    for d in discs.values():
        # partly read CDs count too: their filed tracks are in the archive (the rest comes on a re-insert)
        if d["state"] not in ("done", "partial", "review", "error") or d["kind"] != "audio-cd" or not d["dest"] or (d["finished"] or "") < since: continue
        if d["dest"].lower().startswith("nsfw/"): nsfw["files"] += 1; continue
        n = b = 0
        try:
            for e in os.scandir(os.path.join(ARCHIVE, d["dest"])):
                if e.is_file() and e.name.lower().endswith((".flac", ".mp3", ".m4a", ".wav", ".aiff", ".ogg", ".opus")):
                    n += 1; b += e.stat().st_size
        except OSError:
            pass
        # a disc of songs with no album (Music/CD/Unknown album/<disc>) is not an album: its songs show as Unknown album
        loose = os.path.basename(os.path.dirname(d["dest"])) in LOOSE_DIRS
        albums = [{"path": d["dest"], "cover": "" if loose else cover_of(d["dest"]), "artist": "" if loose else d["artist"] or "",
                   "album": "Unknown album" if loose else d["album"] or "", "year": "" if loose else d["year"] or "", "songs": n,
                   "unknown": loose}] if n else []
        # a mix filed song by song: its songs now live in their own albums (the virtual CD knows where)
        rec = vcd.load(d["id"]) if os.path.isfile(os.path.join(SYSTEM, "discs", d["id"], "virtual-cd.json")) else None
        if rec:
            per = {}
            for t in vcd.resolve(rec):
                if not t.get("path") or os.path.dirname(t["path"]) == d["dest"]: continue
                try: b += os.path.getsize(os.path.join(ARCHIVE, t["path"]))
                except OSError: continue
                n += 1; f = os.path.dirname(t["path"]); per[f] = per.get(f, 0) + 1
            for f, k in sorted(per.items(), key=lambda x: -x[1]):
                parts = f.split("/")
                try: yr, an = ruleset.parse_album_folder(parts[-1])[:2]
                except Exception: yr, an = "", ""
                albums.insert(len(albums) - (1 if albums and albums[-1]["path"] == d["dest"] else 0), {"path": f, "cover": cover_of(f), "artist": parts[-2] if len(parts) > 1 else "",
                               "album": an or parts[-1], "year": yr or "", "songs": k})
        if not n: continue  # folder gone or drive away: nothing to show
        title = ("Mix CD · " + rec["name"]) if rec else ("%s · songs with no album yet" % d["id"]) if loose else \
            " — ".join(x for x in (d["artist"], d["album"]) if x) or d["id"]
        groups.append({"when": d["finished"], "source": d["id"], "how": "ripped", "partial": d["state"] != "done",
                       "title": title, "vcd": d["id"] if rec else "", "mix": bool(rec or loose),
                       "counts": {"songs": n}, "bytes": b, "albums": albums, "items": []})

    rows = q("SELECT s.name AS source, p.done_at, p.dest, p.category, f.kind, f.size, f.relpath FROM plan p "
             "JOIN files f ON f.id = p.file_id JOIN sources s ON s.id = p.source_id "
             "WHERE p.status = 'done' AND p.action = 'copy' AND p.done_at >= ? ORDER BY p.done_at DESC", since)
    by = {}
    for r in rows:
        dest = r["dest"] or ""
        if dest.lower().startswith("nsfw/") or (r["category"] or "").startswith("nsfw"):
            nsfw["files"] += 1; nsfw["bytes"] += r["size"] or 0; continue
        if (r["category"] or "").endswith("sidecar"): continue
        key = (r["source"], r["done_at"][:10])
        g = by.get(key)
        if not g:
            dsc = discs.get(r["source"])
            title = r["source"]
            if dsc: title = "%s · %s" % (r["source"], dsc["label"] or dsc["volume"] or dsc["kind"])
            g = by[key] = {"when": r["done_at"], "source": r["source"], "how": "copied", "title": title,
                           "counts": {}, "bytes": 0, "albums": [], "items": [], "_alb": {}, "_n": 0}
        g["bytes"] += r["size"] or 0
        k = {"image": "photos", "video": "videos", "audio": "songs", "doc": "documents"}.get(r["kind"], "other files")
        g["counts"][k] = g["counts"].get(k, 0) + 1
        if r["kind"] == "audio":
            folder = os.path.dirname(dest)
            a = g["_alb"].get(folder)
            if not a:       # every album the run brought in, not just the first few
                parts = folder.split("/")
                a = g["_alb"][folder] = {"path": folder, "cover": cover_of(folder), "artist": parts[-2] if len(parts) > 1 else "",
                                         "album": parts[-1], "year": "", "songs": 0}
                g["albums"].append(a)
            a["songs"] += 1
        elif r["kind"] in ("image", "video") and g["_n"] < 96 and g.setdefault("_k", {}).get(r["kind"], 0) < 48:
            # up to 48 photos and 48 videos each, so a run's late videos don't push all its photos out of the preview
            g["_n"] += 1
            if not os.path.isfile(os.path.join(ARCHIVE, dest)): continue      # removed since (by you, or moved away)
            g["_k"][r["kind"]] = g["_k"].get(r["kind"], 0) + 1
            name = os.path.basename(dest); ext = os.path.splitext(name)[1].lstrip(".").lower()
            m = re.search(r"/(\d{4}-\d{2}-\d{2})/", dest)
            g["items"].append({"path": dest, "name": name, "ext": ext, "kind": "video" if r["kind"] == "video" else "photo",
                               "size": r["size"], "date": m.group(1) if m else "", "folder": os.path.dirname(dest)})
    for g in by.values():
        g.pop("_alb"); g.pop("_n"); g.pop("_k", None)
        g["albums"].sort(key=lambda a: (a["path"].split("/")[-1] in ("Unknown album", "Floating songs") or "/_Unidentified/" in a["path"], -a["songs"]))
        groups.append(g)
    groups.sort(key=lambda g: g["when"] or "", reverse=True)
    return {"days": days, "groups": groups, "nsfw": nsfw}


def api_plan_areas(_):
    """Folders in the archive (two levels) to offer as destinations, plus a few common new ones."""
    out = set(["Documents", "Comics", "Software", "Other"])
    try:
        for a in os.listdir(ARCHIVE):
            if a.startswith((".", "_")) or not os.path.isdir(os.path.join(ARCHIVE, a)): continue
            out.add(a)
            for b in os.listdir(os.path.join(ARCHIVE, a)):
                if not b.startswith((".", "_")) and os.path.isdir(os.path.join(ARCHIVE, a, b)) and not b[:4].isdigit():
                    out.add(a + "/" + b)
    except OSError:
        pass
    return {"areas": sorted(out)}


def api_report(qs):
    name = os.path.basename(qs.get("source", [""])[0])
    try:
        with open(os.path.join(SYSTEM, "plans", name + ".md"), encoding="utf-8") as f:
            return {"markdown": f.read()}
    except FileNotFoundError:
        return {"markdown": ""}


_store_job = {"state": "idle"}


def _bg_jobs():
    """Work done inside the app (not a separate program), shown in the top bar and on Jobs like any other job."""
    out, t = [], lambda j: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(j.get("started") or time.time()))
    try:
        import albums; j = albums.job
        if j.get("state") == "running": out.append(("tracklists", "%d of %d albums" % (j.get("done", 0), j.get("total", 0)), j))
    except Exception: pass
    if _store_job.get("state") == "running": out.append(("apple-check", _store_job.get("album", ""), _store_job))
    try:
        import coverage; j = coverage.job
        if j.get("state") == "running": out.append(("coverage", "%d of %d albums" % (j.get("done", 0), j.get("total", 0)), j))
    except Exception: pass
    if _tidy_job.get("state") == "running": out.append(("filing", "%s · %d of %d" % (_tidy_job.get("source"), _tidy_job.get("done", 0), _tidy_job.get("total", 0)), _tidy_job))
    try:
        import replaygain as _RG
        if _RG.JOB.get("state") == "running": out.append(("even-volume", "%d of %d songs" % (_RG.JOB.get("done", 0), _RG.JOB.get("total", 0)), _RG.JOB))
    except Exception: pass
    try:
        for _vid, vj in list(media.view_jobs.items()):
            if vj.get("state") == "running": out.append(("view-copy", "%s · %d of %d files" % (vj.get("view"), vj.get("done", 0), vj.get("total", 0)), vj))
    except Exception: pass
    if _nsfw_job.get("state") == "running": out.append(("nsfw-move", "%d of %d" % (_nsfw_job.get("done", 0), _nsfw_job.get("total", 0)), _nsfw_job))
    try:
        for tk in list(_TASKS):
            if tk["state"] in ("queued", "running"):
                out.append((TASK_KINDS[tk["kind"]][1].lower().replace(" ", "-"), tk["label"] + ("" if tk["state"] == "running" else " · waiting its turn"), {"started": tk["t0"]}))
    except NameError: pass
    return [{"id": "bg-" + c, "cmd": c, "source": src, "started": t(j).replace("-", "").replace(":", "").replace("T", "-"), "started_at": t(j), "ended": None,
             "result": "", "running": True, "code": None, "log": [], "bg": True} for c, src, j in out]


def api_jobs(_):
    return cached("jobs", 1, _jobs)          # every open tab asks every 3 s; reading log tails each time adds up


def _jobs():
    out = _bg_jobs()
    with jobs_lock:
        for jid, j in sorted(jobs.items(), reverse=True):
            running = j["proc"].poll() is None
            lg = tail(j["log"], 25)
            ended = None
            if not running:
                try: ended = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(j["log"])))
                except OSError: pass
            result = next((l.strip() for l in reversed(lg) if l.strip()), "")
            out.append({"id": jid, "cmd": j["cmd"], "source": j["source"], "started": j["started"], "started_at": j.get("t0"),
                        "ended": ended, "result": _job_mask(result)[:200], "running": running, "code": j["proc"].poll(),
                        "tone": None if running else _job_tone(lg, j["proc"].poll()), "log": [_job_mask(x) for x in lg]})
        live = {j["log"] for j in jobs.values()}
    out += [h for h in _job_history() if h["_log"] not in live][:30]
    for h in out: h.pop("_log", None)
    return out


# ---- finished jobs from earlier server runs (their log files stay in logs/), and one job's whole log for the log sheet
_JOB_FILE = re.compile(r"^(\d{8})-(\d{6})-(.+?)-(approve-apply|quick-import|retag-preview|dry-run|apply|approve|scan|plan|retry|fingerprint|retag|report)\.log$")


def _job_mask(line):
    """Never show a private file's name: a line that mentions the NSFW folder becomes a placeholder."""
    return "(a private file)" if re.search(r"(^|[\s/])NSFW/", line) else line


def _job_tone(lines, code=None):
    txt = "\n".join(lines[-12:])
    if code not in (None, 0) or re.search(r"Traceback|^\w*Error:", txt, re.M): return "bad"
    if re.search(r"errors?: [1-9]|\d+ files? failed|skipped", txt): return "warn"
    return "ok"


def _job_history():
    try: names = sorted((f for f in os.listdir(LOGS) if _JOB_FILE.match(f)), reverse=True)[:40]
    except OSError: return []
    out = []
    for f in names:
        m = _JOB_FILE.match(f); path = os.path.join(LOGS, f)
        lg = tail(path, 25)
        try: ended = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(path)))
        except OSError: continue
        d, t = m.group(1), m.group(2)
        started = "%s-%s-%sT%s:%s:%s" % (d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
        result = next((l.strip() for l in reversed(lg) if l.strip()), "")
        out.append({"id": "%s-%s" % (d, t), "cmd": m.group(4), "source": m.group(3), "started": "%s-%s" % (d, t), "started_at": started,
                    "ended": ended, "result": _job_mask(result)[:200], "running": False, "code": None, "tone": _job_tone(lg),
                    "log": [_job_mask(x) for x in lg], "past": True, "_log": path})
    return out


def _job_kind(t):
    s = t.strip()
    if not s: return None
    if re.search(r"Traceback|^\w*Error\b|\berror\b|failed|FAILED", s): return "error"
    if re.search(r"warn|skipp|retry|mismatch|low.conf", s, re.I): return "warning"
    if re.match(r"^\d+(\.\d+)?%\s", s): return "tool"          # one progress line per file
    if s.startswith(("File ", "  File ", "^")): return "tool"
    return "step"


def api_joblog(qs):
    """One archive job's whole log, sorted into kinds the log sheet can filter (steps, warnings, errors, per-file progress)."""
    jid = (qs.get("id") or [""])[0]
    if not re.match(r"^\d{8}-\d{6}$", jid): raise ValueError("bad job id")
    path, running, code, cmd, source = None, False, None, "", ""
    with jobs_lock:
        j = jobs.get(jid)
        if j: path, running, code, cmd, source = j["log"], j["proc"].poll() is None, j["proc"].poll(), j["cmd"], j["source"]
    if not path:
        f = next((f for f in os.listdir(LOGS) if f.startswith(jid + "-") and _JOB_FILE.match(f)), None)
        if not f: raise ValueError("that job's log is gone")
        path = os.path.join(LOGS, f); m = _JOB_FILE.match(f); cmd, source = m.group(4), m.group(3)
    try: raw = open(path, encoding="utf-8", errors="replace").read().splitlines()[-5000:]
    except OSError: raw = []
    lines, counts = [], {}
    for l in raw:
        k = _job_kind(l)
        if not k: continue
        lines.append({"t": "", "text": _job_mask(l.rstrip()), "kind": k}); counts[k] = counts.get(k, 0) + 1
    st = os.stat(path)
    d, t = jid.split("-")
    started = "%s-%s-%sT%s:%s:%s" % (d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
    ended = None if running else time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime))
    errs = [x["text"] for x in lines if x["kind"] == "error"]; warns = [x["text"] for x in lines if x["kind"] == "warning"]
    tone = None if running else _job_tone(raw, code)
    result = next((l.strip() for l in reversed(raw) if l.strip()), "")
    hl = []
    if running: hl.append({"tone": "act", "text": "Still running; this log follows it."})
    elif result: hl.append({"tone": "ok" if tone == "ok" else tone, "text": "Result: " + _job_mask(result)})
    for e in errs[:4]: hl.append({"tone": "bad", "text": e})
    for w in warns[:3]: hl.append({"tone": "warn", "text": w})
    if not errs and not warns and not running: hl.append({"tone": "ok", "text": "No warnings that need attention."})
    return {"job": {"id": jid, "cmd": cmd, "source": source, "running": running, "code": code, "started_at": started, "ended": ended, "tone": tone},
            "lines": lines, "counts": counts, "verdict": "bad" if tone == "bad" else "warn" if errs or warns or tone == "warn" else "ok",
            "highlights": hl, "size": st.st_size}



def start_job(cmd, source, extra=()):
    if not source or "/" in source:
        raise ValueError("bad source name")
    with jobs_lock:
        for j in jobs.values():
            if j["source"] == source and j["proc"].poll() is None:
                raise ValueError("a job is already running for %s" % source)
        os.makedirs(LOGS, exist_ok=True)
        jid = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        log = os.path.join(LOGS, "%s-%s-%s.log" % (jid, source, cmd))
        args = [PY, "-I", "-u", os.path.join(HERE, "archiver.py")]
        if cmd == "fingerprint": args = [PY, "-I", "-u", os.path.join(HERE, "fingerprint.py"), "run", source]
        elif cmd in ("retag", "retag-preview"):
            args = [PY, "-I", "-u", os.path.join(HERE, "retag.py"), "run" if cmd == "retag" else "preview", source]
        elif cmd == "approve-apply":     # approve, then copy & verify, in one go
            import shlex
            a0 = " ".join(shlex.quote(x) for x in args)
            args = ["/bin/sh", "-c", "%s approve %s && %s apply %s" % (a0, shlex.quote(source), a0, shlex.quote(source))]
        elif cmd == "quick-import":      # Import page: scan the folder, plan, approve and copy in one go (low-confidence files wait in Plan)
            import shlex
            a0 = " ".join(shlex.quote(x) for x in args); sq = shlex.quote(source)
            args = ["/bin/sh", "-c", "%s scan %s %s && %s plan %s && %s approve %s && %s apply %s" % (a0, sq, shlex.quote(extra[0]), a0, sq, a0, sq, a0, sq)]
            extra = ()
        elif cmd == "dry-run": args += ["apply", source, "--dry-run"]
        elif cmd == "retry": args += ["apply", source, "--retry-errors"]
        else: args += [cmd, source]
        args += list(extra)
        fh = open(log, "w")
        proc = subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, env=ENV, cwd=HERE)
        jobs[jid] = {"cmd": cmd, "source": source, "proc": proc, "log": log, "started": jid, "t0": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if cmd in ("apply", "approve-apply", "retry", "quick-import"):
            threading.Thread(target=_index_after_copy, args=(proc, source), daemon=True).start()
        return jid


def _index_after_copy(proc, source):
    """When a copy finishes, add the new archive copies to the search index and the album list right away
    (otherwise they only showed up after a Rebuild)."""
    proc.wait()
    try:
        c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=30)
        dests = [r[0] for r in c.execute("SELECT p.dest FROM plan p JOIN sources s ON s.id=p.source_id WHERE s.name=? AND p.status='done' "
                                         "AND p.action='copy' AND p.dest IS NOT NULL", (source,))]
        c.close()
        m = media.db()
        have = set()
        for i in range(0, len(dests), 500):
            ch = dests[i:i + 500]
            have.update(r[0] for r in m.execute("SELECT path FROM items WHERE path IN (%s)" % ",".join("?" * len(ch)), ch))
        m.close()
        _reindex([d for d in dests if d not in have and os.path.isfile(os.path.join(ARCHIVE, d))])
        uiapi.library_forget()
    except Exception as e:
        print("indexing after copying %s failed: %s" % (source, e), flush=True)


def api_run(body):
    cmd, source = body.get("cmd"), body.get("source")
    if cmd not in ("plan", "report", "approve", "approve-apply", "apply", "dry-run", "retry", "fingerprint", "retag", "retag-preview"):
        raise ValueError("unknown command")
    return {"job": start_job(cmd, source)}


def api_scan(body):
    name, path = body.get("name", "").strip(), os.path.abspath(body.get("path", ""))
    if not os.path.isdir(path):
        raise ValueError("path is not a folder: %s" % path)
    if os.path.realpath(path).startswith(os.path.realpath(ARCHIVE)):
        raise ValueError("source cannot be inside the archive")
    try:
        vm = "/Volumes/" + os.path.realpath(path).split("/")[2] if os.path.realpath(path).startswith("/Volumes/") else None
        if vm and (devices.vol_info(vm) or {}).get("uuid") in mirror.uuids():
            raise ValueError("that drive is a mirror of the archive, not a source")
    except ValueError: raise
    except Exception: pass
    extra = [path]
    inc = [x for x in body.get("include", []) if x]
    nsfw = [x for x in body.get("nsfw", []) if x]
    if inc: extra += ["--include"] + inc
    if nsfw: extra += ["--nsfw"] + nsfw
    return {"job": start_job("scan", name, extra)}


def api_source(body):
    """Edit a source's subfolders or take it off the list. Nothing on the source or in the archive is changed or
    deleted: edit rewrites its settings (then rescans if the drive is there), remove only hides it. Adding a source
    with the same name brings it back with its history."""
    import archiver as ar
    name, action = str(body.get("name") or ""), body.get("action")
    if not name or "/" in name: raise ValueError("bad source name")
    with jobs_lock:
        if any(j["source"] == name and j["proc"].poll() is None for j in jobs.values()):
            raise ValueError("a job is running for %s; wait for it to finish" % name)
    c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row
    try:
        row = c.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
        if not row: raise ValueError("no source called %s" % name)
        cfg = json.loads(row["config"] or "{}")
        clean = lambda xs: list(dict.fromkeys(str(x).strip().strip("/") for x in (xs or []) if str(x).strip().strip("/") and ".." not in str(x)))
        if action == "edit":
            before = {"include": cfg.get("include") or [], "nsfw": cfg.get("nsfw") or []}
            cfg["include"], cfg["nsfw"] = clean(body.get("include")), clean(body.get("nsfw"))
            c.execute("UPDATE sources SET config=? WHERE id=?", (json.dumps(cfg), row["id"]))
            ar.audit(c, "source-edited", source=name, src_abs=row["root"], before=before, after={"include": cfg["include"], "nsfw": cfg["nsfw"]})
            c.commit()
            if os.path.isdir(row["root"]):
                extra = [row["root"]] + (["--include"] + cfg["include"] if cfg["include"] else []) + (["--nsfw"] + cfg["nsfw"] if cfg["nsfw"] else [])
                return {"ok": True, "job": start_job("scan", name, extra)}
            return {"ok": True, "job": None, "note": "The drive isn't plugged in: Rebuild plan uses the new subfolders now; plug it in and save again to read folders that weren't scanned."}
        if action == "remove":
            cfg["removed"] = dt.datetime.now().isoformat(timespec="seconds")
            c.execute("UPDATE sources SET config=? WHERE id=?", (json.dumps(cfg), row["id"]))
            ar.audit(c, "source-removed", source=name, src_abs=row["root"], reason="taken off the list; records and copies kept")
            c.commit()
            return {"ok": True}
        raise ValueError("unknown action")
    finally:
        c.close()


# ---------------------------------------------------------------- disc station
DISC_PID = os.path.join(SYSTEM, "status", "_disc.pid")
DISCS_DB = os.path.join(SYSTEM, "discs.db")


def dq(sql, *p):
    return rodb.rows(DISCS_DB, sql, p, 5)
disc_proc = {"p": None}
_eject_busy = threading.Lock()


def station_pid():
    try:
        pid = int(open(DISC_PID).read().strip())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def api_disc_history(qs):
    """One disc's outcome: tracks filed / unreadable (audio) or what its plan did (data), what you decided, how to finish."""
    did = (qs.get("id") or [""])[0]
    if not DISC_RX.match(did): raise ValueError("bad disc id")
    rows = dq("SELECT * FROM discs WHERE id=?", did)
    if not rows: raise ValueError("unknown disc")
    d = dict(rows[0]); d.pop("toc", None)
    out = {"disc": {k: d.get(k) for k in ("id", "kind", "inserted", "finished", "state", "label", "volume", "artist", "album",
                                            "year", "tracks", "dest", "image", "notes", "nsfw")}}
    notes = d.get("notes") or ""
    m = re.search(r"UNREADABLE track\(s\) ([\d, ]+)", notes) or re.search(r"unreadable: ([\d, ]+)", notes)
    bad = {int(x) for x in re.findall(r"\d+", m.group(1))} if m else set()
    # what you decided in Needs you
    try:
        with open(REVIEW_DISMISSED) as f: cl = json.load(f)
        dec = [dict(v, key=k) for k, v in cl.items() if k.split(":")[1:2] == [did]]
        out["decisions"] = sorted(dec, key=lambda v: v.get("at") or "")
    except Exception:
        out["decisions"] = []
    out["log"] = os.path.exists(os.path.join(SYSTEM, "discs", did, "rip.log"))
    if d.get("nsfw"):                       # special handling: counts only, no names or tracks
        out["disc"].update(artist=None, album=None, volume=None, dest=None)
        return out
    if (d.get("kind") or "") == "audio-cd":
        meta, files = [], {}
        folder = os.path.join(ARCHIVE, d["dest"]) if d.get("dest") else None
        for src in ([os.path.join(folder, "musicbrainz.json")] if folder else []) + [os.path.join(SYSTEM, "discs", did, "musicbrainz.json")]:
            try:
                with open(src) as f: mj = json.load(f)
                if isinstance(mj, list) and mj: meta = mj[0].get("tracks") or []; break
            except Exception: pass
        if folder and os.path.isdir(folder):
            for n in os.listdir(folder):
                mm = re.match(r"^(\d{1,3}) - .+\.(flac|wav|aiff?|m4a|mp3)$", n, re.I)
                if mm: files[int(mm.group(1))] = d["dest"] + "/" + n
        total = int(d.get("tracks") or len(meta) or (max(files) if files else 0))
        tl = []
        for i in range(1, total + 1):
            t = next((x for x in meta if x.get("n") == i), {})
            st = "filed" if i in files else "unreadable" if i in bad else ("waiting" if d.get("state") == "working" else "missing")
            tl.append({"n": i, "title": t.get("title"), "secs": t.get("secs"), "status": st, "path": files.get(i)})
        out["tracks"] = tl
        out["filed"] = sum(1 for t in tl if t["status"] == "filed")
        out["cover"] = bool(folder and os.path.exists(os.path.join(folder, "cover.jpg")))
    else:
        out["plan"] = q("SELECT p.action, p.status, COALESCE(p.category,'') category, COUNT(*) n, SUM(f.size) bytes FROM plan p "
                        "JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE s.name=? GROUP BY 1,2,3", did)
        m2 = re.search(r"([\d,]+) files not complete", notes)
        out["waiting"] = int(m2.group(1).replace(",", "")) if m2 else 0
    return out


def api_discs(_):
    return cached("discs", 2, _discs)


def _read_pct(did):
    """How much of a data disc's saved copy was read (from ddrescue's map), or None when nothing was."""
    try:
        import partialdisc
        m = sorted(n for n in os.listdir(os.path.join(ARCHIVE, "_Disc Images")) if n.endswith(".map") and (n.startswith(did + " - ") or n == did + ".map"))
        if m:
            sm = partialdisc.summary(os.path.join(ARCHIVE, "_Disc Images", m[-1]))
            if sm["rescued"]: return sm["pct"]
    except Exception:
        pass
    return None


def _discs():
    try:
        with open(os.path.join(SYSTEM, "status", "_disc.json")) as f:
            st = json.load(f)
    except Exception:
        st = {}
    st["running"] = bool(station_pid())
    discs = []
    if os.path.exists(DISCS_DB):
        try:
            discs = dq("SELECT id, kind, inserted, finished, state, label, volume, artist, album, year, tracks, "
                       "dest, image, notes, mb_discid, nsfw FROM discs ORDER BY inserted DESC LIMIT 2000")
        except sqlite3.OperationalError:
            discs = []
    try:
        import vcd as _V
        for x in discs:
            if x.get("kind") == "audio-cd" and os.path.isfile(os.path.join(SYSTEM, "discs", x["id"], "virtual-cd.json")):
                rec = _V.load(x["id"])
                if rec: x["vcd"] = {"name": rec.get("name") or x["id"], "artist": rec.get("artist") or "", "tracks": len(rec.get("tracks") or [])}
    except Exception:
        pass
    try:
        import partialdisc
        imgs = os.listdir(os.path.join(ARCHIVE, "_Disc Images"))
        for x in discs:
            if (x.get("kind") or "").startswith("data") and x.get("state") in ("error", "partial"):
                m = sorted(n for n in imgs if n.endswith(".map") and (n.startswith(x["id"] + " - ") or n == x["id"] + ".map"))
                if m:
                    sm = partialdisc.summary(os.path.join(ARCHIVE, "_Disc Images", m[-1]))
                    if sm["rescued"]: x["read_pct"] = sm["pct"]
                    try:        # listed before partly read files were planned: they're missing from its list
                        with open(os.path.join(SYSTEM, "discs", x["id"], "incomplete.json")) as f: ij = json.load(f)
                        if ij.get("files") and "read" not in ij: x["partly_missing"] = len(ij["files"])
                    except (OSError, ValueError):
                        pass
    except Exception:
        pass
    staging = []
    try:
        sroot = os.path.join(SYSTEM, "staging"); states = {x["id"]: x["state"] for x in discs}
        for did in sorted(os.listdir(sroot)):
            pth = os.path.join(sroot, did)
            if not os.path.isdir(pth) or did == st.get("disc"): continue
            size = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(pth) for f in fs)
            staging.append({"id": did, "bytes": size, "state": states.get(did, "?"),
                            "clearable": states.get(did) in ("done", "review", "void")})
    except OSError:
        pass
    cur = st.get("disc")
    log = tail(os.path.join(SYSTEM, "discs", cur, "rip.log"), 30) if cur and "/" not in cur else []
    try: sets = json.load(open(os.path.join(SYSTEM, "status", "_disc_settings.json")))
    except Exception: sets = {}
    sets["acoustid_key_set"] = _acoustid_key_set()
    return {"status": st, "discs": discs, "log": log, "drive": disc_status(), "settings": sets, "staging": staging}


def _acoustid_key_set():
    try: return bool(open(os.path.join(SYSTEM, "config", "acoustid.key")).read().strip())
    except Exception: return False


def api_disc(body):
    act = body.get("action")
    if act == "start":
        if station_pid(): return {"ok": True, "already": True}
        os.makedirs(LOGS, exist_ok=True)
        fh = open(os.path.join(LOGS, "discstation.log"), "a")
        disc_proc["p"] = subprocess.Popen([PY, "-I", "-u", os.path.join(HERE, "discstation.py"), "run"],
                                          stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=ENV,
                                          cwd=HERE, start_new_session=True)   # survives a web-server restart
        return {"ok": True}
    if act == "clear-staging":   # our own temp files of a disc that is finished (never a source)
        did = str(body.get("id") or "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        row = (dq("SELECT state FROM discs WHERE id=?", did) or [{}])[0]
        if row.get("state") not in ("done", "review", "void"):
            raise ValueError("%s isn't finished: its temp files hold tracks read so far and are used when it's re-inserted" % did)
        path = os.path.join(SYSTEM, "staging", did)
        if not os.path.isdir(path): return {"ok": True}
        size = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(path) for f in fs)
        shutil.rmtree(path)
        import archiver as _arch
        _arch.audit_file("staging-cleared", source=did, path=path, bytes=size, by="owner (web UI)")
        return {"ok": True, "bytes": size}
    if act == "bring-back":  # a disc you set aside: not set aside any more, so what was read can be used and a re-insert reads it
        did = str(body.get("id") or "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        row = _disc_row(did) or {}
        if row.get("state") != "rejected": raise ValueError("%s isn't set aside" % did)
        import decisions as D
        dec = next((x for x in reversed(D._load(D.DEC_FILE, [])) if x["kind"] == "set-aside" and x["item"] == did and not x["undone_at"]), None)
        if dec: return {"ok": True, "msg": api_decisions_post({"action": "undo", "id": dec["id"]}).get("msg") or "%s is no longer set aside" % did}
        note = "brought back by you: list what was read, or put it back in to read the rest"
        with sqlite3.connect(DISCS_DB) as dc:
            dc.execute("UPDATE discs SET state='error', notes=? WHERE id=? AND state='rejected'", (note, did))
        D.log("disc-back", did, "Brought back a set-aside disc", "%s is no longer set aside · nothing copied yet" % did,
              {"prev_notes": row.get("notes")})
        media.audit("disc-brought-back", id=did, reason=note)
        _cache.pop("discs", None)
        return {"ok": True, "msg": "%s is back in Needs you" % did}
    if act == "finish":      # use what was read from a stopped/damaged data disc (works from the saved copy)
        did = str(body.get("id") or "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        os.makedirs(LOGS, exist_ok=True)
        fh = open(os.path.join(LOGS, "disc-finish.log"), "a")
        if body.get("wait"):                               # run from the task queue: wait and report what happened
            r = subprocess.run([PY, "-I", "-u", os.path.join(HERE, "discstation.py"), "finish", did], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, env=ENV, cwd=HERE, timeout=3 * 3600)
            fh.write(r.stdout + r.stderr); fh.close()
            row = _disc_row(did) or {}
            _cache.pop("discs", None)
            if r.returncode: raise ValueError(((r.stdout + r.stderr).strip().splitlines() or ["it stopped with an error"])[-1][-300:])
            return {"ok": True, "disc": did, "state": row.get("state"), "notes": row.get("notes"), "copied": _copied_n(did),
                    "waiting": _decision_preview(did)["waiting"]}
        subprocess.Popen([PY, "-I", "-u", os.path.join(HERE, "discstation.py"), "finish", did], stdout=fh, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, env=ENV, cwd=HERE, start_new_session=True)
        return {"ok": True}
    if act == "stop":
        pid = station_pid()
        if pid: os.kill(pid, 15)
        return {"ok": True}
    if act == "settings":
        path = os.path.join(SYSTEM, "status", "_disc_settings.json")
        cur = {}
        try: cur = json.load(open(path))
        except Exception: pass
        if "nsfw_next" in body: cur["nsfw_next"] = bool(body["nsfw_next"])
        if "delete_image_nsfw" in body: cur["delete_image_nsfw"] = bool(body["delete_image_nsfw"])
        if body.get("rip_mode") in ("verified-fast", "secure"): cur["rip_mode"] = body["rip_mode"]
        if "stuck_giveup_min" in body:
            v = int(body["stuck_giveup_min"])
            if v not in (0, 5, 15, 30, 60): raise ValueError("pick 0, 5, 15, 30 or 60 minutes")
            cur["stuck_giveup_min"] = v
        if "notify" in body: cur["notify"] = bool(body["notify"])
        if "gnudb_email" in body:
            em = str(body["gnudb_email"] or "").strip()
            if em and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", em): raise ValueError("that doesn't look like an e-mail address")
            if em: cur["gnudb_email"] = em
            else: cur.pop("gnudb_email", None)
        if "acoustid_auto" in body: cur["acoustid_auto"] = bool(body["acoustid_auto"])
        if "lookup_order" in body:            # Identify music: which service is asked first
            import onlinelookup
            lo = body["lookup_order"] or {}
            for grp, allowed in (("disc", onlinelookup.DISC_ORDER), ("name", onlinelookup.NAME_ORDER)):
                v = lo.get(grp)
                if v is not None and sorted(v) != sorted(allowed): raise ValueError("the look-up order must list each service once")
            cur["lookup_order"] = {g: lo.get(g) or (cur.get("lookup_order") or {}).get(g) for g in ("disc", "name") if lo.get(g) or (cur.get("lookup_order") or {}).get(g)}
        if "lookup_off" in body:
            off = sorted(set(str(x) for x in body["lookup_off"] or []))
            if not set(off) <= {"musicbrainz", "gnudb", "deezer", "itunes"}: raise ValueError("unknown look-up service")
            cur["lookup_off"] = off
        if "acoustid_key" in body:            # shared with Identify music (config/acoustid.key, owner-only)
            k = str(body["acoustid_key"] or "").strip()
            kf = os.path.join(SYSTEM, "config", "acoustid.key")
            if k:
                if not re.match(r"^[A-Za-z0-9_-]{6,64}$", k): raise ValueError("that doesn't look like an AcoustID application key")
                os.makedirs(os.path.dirname(kf), exist_ok=True)
                with open(kf, "w") as f: f.write(k + "\n")
                os.chmod(kf, 0o600)
            elif os.path.exists(kf):
                os.replace(kf, kf + ".removed")   # keep the old key aside rather than delete it
        tmp = path + ".tmp"
        with open(tmp, "w") as f: json.dump(cur, f)
        os.replace(tmp, path)
        cur = dict(cur, acoustid_key_set=_acoustid_key_set())
        changed = [k for k in ("gnudb_email", "acoustid_key", "acoustid_auto", "lookup_order", "lookup_off") if k in body]
        if changed:   # which setting changed, never the e-mail or key itself
            media.audit("lookup-settings", changed=changed, gnudb_email_set=bool(cur.get("gnudb_email")), acoustid_key_set=cur["acoustid_key_set"],
                        acoustid_auto=cur.get("acoustid_auto") is not False, lookup_order=cur.get("lookup_order"), lookup_off=cur.get("lookup_off"), by="owner (web UI)")
        _cache.pop("discs", None)
        return {"ok": True, "settings": cur}
    if act == "acoustid-test":   # fingerprint one track of the most recent ripped CD and ask AcoustID about it
        import fingerprint
        key = fingerprint.api_key()
        if not key: raise ValueError("save an AcoustID key first")
        rows = dq("SELECT id, artist, album, dest FROM discs WHERE kind='audio-cd' AND dest IS NOT NULL ORDER BY inserted DESC LIMIT 10")
        for r in rows:
            folder = os.path.join(ARCHIVE, r["dest"])
            fl = sorted(f for f in os.listdir(folder) if f.endswith(".flac")) if os.path.isdir(folder) else []
            if fl: break
        else: raise ValueError("no ripped CD to test with yet")
        path = os.path.join(folder, fl[len(fl) // 2])
        try:
            dur, fp = fingerprint.fpcalc(path)
            res = fingerprint.acoustid_lookup(key, dur, fp)
        except Exception as e:
            msg = str(e)
            return {"state": "bad-key" if "client" in msg.lower() or "api key" in msg.lower() else "error", "error": msg[:300], "disc": r["id"]}
        c = sorted(fingerprint.candidates(res), key=lambda x: -x["score"])
        top = c[0] if c else None
        return {"state": "ok" if top else "no-match", "disc": r["id"], "track": fl[len(fl) // 2],
                "known_as": " - ".join(x for x in (r["artist"], r["album"]) if x),
                "heard": top and {"artist": top["artist"], "title": top["title"], "album": top["album"], "score": round(top["score"], 2)}}
    if act == "fingerprint":     # read-only: fingerprint a ripped disc, candidates go to the Name dialog
        did = body.get("id", "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        p = subprocess.run([PY, "-I", os.path.join(HERE, "discstation.py"), "fingerprint", did], capture_output=True,
                           text=True, timeout=300, env=ENV, cwd=HERE)
        if p.returncode != 0: raise ValueError((p.stderr or p.stdout).strip()[-300:] or "fingerprinting failed")
        return json.loads(p.stdout.strip().splitlines()[-1])
    if act == "identify-tracks":   # read-only: fingerprint every track on its own (mixes, burned discs, singles)
        import fingerprint
        did = body.get("id", "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        key = fingerprint.api_key()
        if not key: return {"state": "no-key"}
        d = _disc_row(did)
        if not d or not d.get("dest"): raise ValueError("no ripped folder for %s" % did)
        folder = os.path.join(ARCHIVE, d["dest"])
        flacs = sorted(f for f in os.listdir(folder) if re.match(r"\d\d - .*\.flac$", f))
        only = {int(n) for n in body.get("tracks") or []}
        out = []
        for f in flacs:
            n = int(f[:2])
            if only and n not in only: continue
            try:
                dur, fp = fingerprint.fpcalc(os.path.join(folder, f))
                cs = fingerprint.candidates(fingerprint.acoustid_lookup(key, dur, fp))
            except Exception as e:
                msg = str(e)
                if "client" in msg.lower() or "api key" in msg.lower(): return {"state": "bad-key", "error": msg[:200]}
                out.append({"n": n, "error": msg[:200]}); continue
            cs = [c for c in cs if c.get("title") and c["score"] >= 0.5]
            if not cs: out.append({"n": n, "heard": None}); continue
            best = max(c["score"] for c in cs)
            top = [c for c in cs if c["score"] >= best - 0.02 and c["title"] == max(cs, key=lambda x: x["score"])["title"]]
            # the song's own album: a plain studio album first, then the earliest year
            orig = lambda c: (0 if (c.get("type") == "Album" and not c.get("secondary")) else 1, c.get("year") or "9999")
            top.sort(key=orig)
            c = top[0]
            albums = []
            for x in top:
                a = (x.get("album"), x.get("year"))
                if a not in albums: albums.append(a)
            out.append({"n": n, "heard": {"title": c["title"], "artist": c["artist"], "album": c.get("album"), "year": c.get("year"),
                                          "score": round(best, 2), "also_on": [{"album": a, "year": y} for a, y in albums[1:4]]}})
        heard = [t for t in out if t.get("heard")]
        _one_album(heard)
        try:
            p = os.path.join(SYSTEM, "discs", did, "tracks-heard.json")
            old = {}
            try: old = {str(t["n"]): t for t in json.load(open(p))}
            except Exception: pass
            old.update({str(t["n"]): t for t in out})
            with open(p, "w") as f: json.dump(sorted(old.values(), key=lambda t: t["n"]), f, indent=1)
        except Exception: pass
        media.audit("disc-identify-tracks", id=did, reason="%d of %d tracks recognised by sound" % (len(heard), len(out)))
        _review_cache["v"] = None
        return {"state": "ok", "tracks": out, "heard": len(heard), "total": len(out)}
    if act == "reject":            # a data disc that holds nothing of the owner's (installer, driver disc): import nothing
        did = body.get("id", "")
        if not DISC_RX.match(did): raise ValueError("bad disc id")
        d = _disc_row(did)
        if not d: raise ValueError("unknown disc")
        if d.get("kind") == "audio-cd": raise ValueError("audio CDs can't be rejected here")
        if d.get("state") == "working": raise ValueError("%s is still being read" % did)
        import archiver as ar
        c = ar.db()
        src = c.execute("SELECT * FROM sources WHERE name=?", (did,)).fetchone()
        skipped = 0; undo = {"plan": [], "overrides": [], "tops": [], "prev_state": d.get("state"), "prev_notes": d.get("notes")}
        if src:
            done = c.execute("SELECT COUNT(*) FROM plan WHERE source_id=? AND status='done' AND action!='skip'", (src["id"],)).fetchone()[0]
            if done: c.close(); raise ValueError("%d file(s) from %s are already in the archive; reject only works before copying" % (done, did))
            tops = sorted({r[0].split("/")[0] for r in c.execute("SELECT f.relpath FROM plan p JOIN files f ON f.id=p.file_id "
                                                                "WHERE p.source_id=? AND p.action!='skip'", (src["id"],))})
            undo["tops"] = tops; undo["sid"] = src["id"]
            undo["overrides"] = [dict(r) for r in c.execute("SELECT * FROM plan_overrides WHERE source_id=? AND prefix IN (%s)" % ",".join("?" * len(tops)), (src["id"], *tops))] if tops else []
            undo["plan"] = [[r[0], r[1], r[2]] for r in c.execute("SELECT id, action, reason FROM plan WHERE source_id=? AND status='pending' AND action!='skip'", (src["id"],))]
            if tops: ar.set_overrides(c, src["id"], tops, action="skip")    # a re-plan keeps them skipped
            skipped = c.execute("UPDATE plan SET action='skip', reason='disc rejected by owner' WHERE source_id=? AND status='pending' AND action!='skip'",
                                (src["id"],)).rowcount
            c.commit()
        c.close()
        import decisions as D
        trashed = None; tentry = None
        img = d.get("image")
        keep_img = body.get("keep_image") if "keep_image" in body else not body.get("trash_image")
        if img and not keep_img:
            ip = os.path.realpath(os.path.join(ARCHIVE, img))
            if not ip.startswith(os.path.realpath(os.path.join(ARCHIVE, "_Disc Images")) + os.sep): raise ValueError("unexpected image path")
            mp = os.path.join(os.path.expanduser("~/MediaArchiveMounts"), did)
            if os.path.ismount(mp): subprocess.run(["hdiutil", "detach", mp], capture_output=True, timeout=60)
            if os.path.exists(ip):
                tentry = D.trash_put(os.path.relpath(ip, os.path.realpath(ARCHIVE)), "disc image · set aside %s" % did, "set aside, import nothing")
                trashed = os.path.basename(ip); undo["trash_id"] = tentry["id"]
        with sqlite3.connect(DISCS_DB) as dc:
            dc.execute("UPDATE discs SET state='rejected', notes=? WHERE id=?",
                       ("Set aside by you: nothing imported%s" % ("; image in Arkstead's Trash until %s" % tentry["until"] if tentry else ""), did))
        did_txt = ("%d file%s not imported" % (skipped, "" if skipped == 1 else "s") if skipped else "nothing imported") + ("%s" % (" · image in Arkstead's Trash" if tentry else " · image kept" if img else ""))
        dec = D.log("set-aside", did, "Set aside, import nothing", did_txt, undo)
        if tentry:
            idx = D._load(D.TRASH_IDX, {"items": [], "gone": []})
            for x in idx["items"]:
                if x["id"] == tentry["id"]: x["decision"] = dec["id"]
            D._save(D.TRASH_IDX, idx)
        media.audit("disc-rejected", id=did, reason="set aside: nothing imported · %d planned copies skipped%s" % (skipped, " · image %s in Arkstead's Trash until %s" % (trashed, tentry["until"]) if tentry else ""))
        _review_cache["v"] = None; _cache.pop("discs", None)
        return {"ok": True, "skipped": skipped, "trashed": trashed, "until": tentry["until"] if tentry else None, "decision": dec["id"]}
    if act == "gnudb-test":      # look up the most recent audio CD on GnuDB with the saved e-mail
        import onlinelookup
        try: em = json.load(open(os.path.join(SYSTEM, "status", "_disc_settings.json"))).get("gnudb_email")
        except Exception: em = None
        if not em: raise ValueError("save an e-mail address first")
        r = dq("SELECT id, toc, artist, album FROM discs WHERE kind='audio-cd' AND toc IS NOT NULL ORDER BY inserted DESC LIMIT 1")
        if not r: raise ValueError("no audio CD to test with yet")
        did, toc = r[0]["id"], r[0]["toc"]
        g = onlinelookup.gnudb(toc, em)
        return {"disc": did, "known_as": " — ".join(x for x in (r[0]["artist"], r[0]["album"]) if x), "state": onlinelookup.gnudb_last["state"],
                "matches": onlinelookup.gnudb_last.get("matches", 0), "error": onlinelookup.gnudb_last.get("error"),
                "found": [{"artist": x["artist"], "title": x["title"], "year": x["date"]} for x in g[:3]], "app": onlinelookup.GNUDB_APP}
    if act in ("skip", "abort"):       # "skip": give up on the current track; "abort": stop this disc, keep what's read, eject
        if not station_pid(): raise ValueError("the disc station isn't running")
        with open(os.path.join(SYSTEM, "status", "_disc_cmd.json"), "w") as f:
            json.dump({"cmd": "skip" if act == "skip" else "stop", "ts": time.time()}, f)
        return {"ok": True}
    if act == "eject":       # in the background: a busy drive can take a while, and the page shouldn't hang on it
        if not _eject_busy.acquire(blocking=False): return {"ok": True, "already": True}
        def _ej():
            try: subprocess.run(["drutil", "eject"], capture_output=True, timeout=60)
            except Exception: pass
            finally: _eject_busy.release()
        threading.Thread(target=_ej, daemon=True).start()
        return {"ok": True}
    if act in ("label", "nsfw"):
        did = str(body.get("id", ""))
        if not re.match(r"^(CD|DVD)-\d{4}$", did): raise ValueError("bad disc id")
        c = sqlite3.connect(DISCS_DB, timeout=10)
        if act == "label":
            c.execute("UPDATE discs SET label=? WHERE id=?", (str(body.get("label", ""))[:200], did))
        else:
            c.execute("UPDATE discs SET nsfw=? WHERE id=?", (1 if body.get("nsfw") else 0, did))
        c.commit(); c.close()
        return {"ok": True}
    raise ValueError("unknown action")


KEY_FILE = os.path.join(SYSTEM, "config", "acoustid.key")


def api_lost_post(body):
    """Lost & damaged discs: save / remove (kept aside) / check (background look-up) / mark a track had or bought."""
    act = body.get("action")
    if act == "save":
        r = lost.upsert(body); media.audit("lost-disc-saved", id=r["id"], title=r["title"], tracks=len(r["tracks"]))
        if body.get("check", True): lost.check(r["id"])
        return {"ok": True, "disc": r}
    if act == "check": return {"ok": True, "job": lost.check(body.get("id", ""), bool(body.get("missing")))}
    if act == "remove": lost.remove(body.get("id", "")); media.audit("lost-disc-removed", id=body.get("id")); return {"ok": True}
    if act == "mark":
        lost.mark(body.get("id", ""), int(body.get("n") or 0), body.get("value"))
        media.audit("lost-track-marked", id=body.get("id"), track=body.get("n"), value=body.get("value") or "undo"); return {"ok": True}
    if act == "mark-all":
        n = lost.mark_all(body.get("id", ""), body.get("status", ""), body.get("value", ""))
        media.audit("lost-tracks-marked", id=body.get("id"), status=body.get("status"), value=body.get("value"), tracks=n); return {"ok": True, "n": n}
    if act == "rescan":
        found = lost.rescan(body.get("id") or None)
        for d in lost.status()["discs"]:           # keep built virtual CDs current
            if (d.get("virtual") or {}).get("built") and (not body.get("id") or d["id"] == body.get("id")):
                try: lost.build_virtual(d["id"])
                except Exception: pass
        return {"ok": True, "found": found}
    if act == "virtual-build":
        r = lost.build_virtual(body.get("id", ""))
        media.audit("virtual-cd-built", id=body.get("id"), dest_abs=r["folder"], reason="%d%% rebuilt · %d links" % (r["pct"], r["links"]))
        return {"ok": True, **r}
    if act == "open-in-music": return lost.open_in_music(body.get("url", ""))
    if act == "apple-playlist":
        r = lost.apple_playlist(body.get("id", ""))
        media.audit("virtual-cd-playlist", id=body.get("id"), reason="%s · %d of %d tracks" % (r["name"], r["added"], r["wanted"]))
        return {"ok": True, **r}
    raise ValueError("unknown action")


def api_fp_get(qs):
    name = qs.get("source", [""])[0]
    out = {"has_key": os.path.exists(KEY_FILE) and bool(open(KEY_FILE).read().strip()), "albums": [], "counts": {}}
    try:
        out["albums"] = q("SELECT a.id, a.dir, a.artist, a.album, a.year, a.coverage, a.avg_score, a.files, a.matched, a.status, "
                          "a.release_id FROM fp_albums a JOIN sources s ON s.id=a.source_id WHERE s.name=? "
                          "ORDER BY a.status='pending' DESC, a.coverage DESC", name)
        out["counts"] = {r["status"]: r["n"] for r in q("SELECT fp.status, COUNT(*) n FROM fingerprints fp JOIN sources s "
                                                        "ON s.id=fp.source_id WHERE s.name=? GROUP BY 1", name)}
    except sqlite3.OperationalError:
        pass
    return out


def api_fp_post(body):
    act = body.get("action")
    if act == "key":
        k = str(body.get("key", "")).strip()
        if not re.match(r"^[A-Za-z0-9_-]{6,64}$", k): raise ValueError("that doesn't look like an AcoustID application key")
        os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
        with open(KEY_FILE, "w") as f: f.write(k + "\n")
        os.chmod(KEY_FILE, 0o600)
        return {"ok": True}
    if act in ("accept", "reject", "pending"):
        st = {"accept": "accepted", "reject": "rejected", "pending": "pending"}[act]
        c = sqlite3.connect(DB, timeout=60)
        c.execute("UPDATE fp_albums SET status=? WHERE id=?", (st, int(body.get("id")))); c.commit(); c.close()
        return {"ok": True}
    raise ValueError("unknown action")


sys.path.insert(0, HERE)
import uiapi, media, devices  # noqa: E402  audit / library / re-buy / disc logs / rules (read-only)
GET = {"/api/audit": uiapi.api_audit, "/api/retry": uiapi.api_retry, "/api/disclog": uiapi.api_disclog,
       "/api/library": lambda qs: cached("library", 3, lambda: uiapi.api_library(qs)), "/api/rebuy": uiapi.api_rebuy, "/api/rules": uiapi.api_rules,
       "/api/plan-areas": api_plan_areas, "/api/recent": api_recent,
       "/api/lost": lambda qs: lost.status(), "/api/fp": api_fp_get, "/api/overview": api_overview, "/api/summary": api_summary, "/api/plan": api_plan, "/api/plan-groups": api_plan_groups,
       "/api/report": api_report, "/api/jobs": api_jobs, "/api/discs": api_discs, "/api/disc-history": api_disc_history}
POST = {"/api/plan-edit": api_plan_edit, "/api/lost": lambda b: api_lost_post(b), "/api/fp": api_fp_post, "/api/run": api_run, "/api/scan": api_scan, "/api/source": api_source, "/api/disc": api_disc}



# ---------------- Search & Views (media.py) ----------------
def _p(qs):
    try: return json.loads(qs.get("p", ["{}"])[0] or "{}")
    except ValueError: raise ValueError("bad query")


def api_search_fit(qs):
    import devices
    return devices.fit_query(_p(qs))


def api_search(qs):
    p = _p(qs)
    off = int(qs.get("offset", ["0"])[0])
    r = media.search(p, off, min(int(qs.get("limit", ["100"])[0]), 500))
    # where the next page starts and whether there is one, counted before rows are dropped below
    # (stacked copies, files deleted in Finder), so paging never repeats or skips a row
    r["next"] = off + len(r["rows"]); r["more"] = r["next"] < r["matched"]
    if p.get("group") == "track" and p.get("stacks"):       # Songs view: one row per song, its best copy (stacks)
        try:
            import albums; stk = albums.stacks()
        except Exception: stk = {}
        keep, dropped = [], 0
        for x in r["rows"]:
            st = stk.get(x.get("path"))
            if st and st["best"] != x["path"] and os.path.isfile(os.path.join(ARCHIVE, st["best"])): dropped += 1; continue
            if st: x["copies"] = st["n"]
            keep.append(x)
        r["rows"] = keep; r["matched"] = max(0, r["matched"] - dropped); r["stacked"] = dropped
    gone = [x for x in r["rows"] if not os.path.exists(os.path.join(ARCHIVE, x.get("folder") if x.get("key") == x.get("folder") else x.get("path") or ""))]
    if gone:                                            # deleted in Finder since the last index pass
        r["rows"] = [x for x in r["rows"] if x not in gone]; r["matched"] = max(0, r["matched"] - len(gone))
        media.forget([x["key"] for x in gone]); uiapi.library_forget()
    return r


def _album_key(a):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"[\(\[:].*$", lambda m: " " + m.group(0), (a or "").lower())).strip()


def _one_album(heard):
    """When every song heard on a disc is also on one album (say a deluxe or 'Encore' edition that holds the original
    songs plus new ones), the disc is that album, not a mix of two. Relabel the songs so they file together."""
    if len(heard) < 3: return None
    sets = []
    for t in heard:
        h = t["heard"]
        sets.append({_album_key(h.get("album")): h.get("album")} | {_album_key(x.get("album")): x.get("album") for x in h.get("also_on") or []})
    common = set(sets[0]).intersection(*sets[1:]) - {""}
    if not common: return None
    if len({_album_key(t["heard"].get("album")) for t in heard}) == 1: return None      # already one album
    # the album most songs already name, else the longest name (the fuller edition)
    best = max(common, key=lambda k: (sum(_album_key(t["heard"].get("album")) == k for t in heard), len(k)))
    name = next(s[best] for s in sets if best in s)
    year = next((t["heard"].get("year") for t in heard if _album_key(t["heard"].get("album")) == best), None)
    for t in heard:
        h = t["heard"]
        if _album_key(h.get("album")) != best:
            h["also_on"] = [{"album": h.get("album"), "year": h.get("year")}] + [x for x in h.get("also_on") or [] if _album_key(x.get("album")) != best]
            h["album"] = name; h["year"] = year or h.get("year"); h["one_album"] = True
    return name


def api_views(_):
    vs = media.load_views()
    try:
        import lost
        for v in vs: v["streaming_only"] = lost.for_view(v["query"])["count"]
    except Exception:
        pass
    for v in vs:
        try:
            if any(v["query"].get(k) for k in media.MIX_KEYS):        # a mixed view: add up what it really holds
                fr = media.files_for(dict(v["query"])); v["bytes"] = sum(x["size"] or 0 for x in fr); v["duration"] = sum(x["duration"] or 0 for x in fr)
            else:
                r = media.search(dict(v["query"]), 0, 1); v["bytes"] = r["size"]; v["duration"] = r["duration"]
        except Exception:
            pass
    for v in vs:
        v["where"] = media.view_root(v); v["mode_now"] = media.view_mode(v)
        j = media.view_jobs.get(v["id"])
        if j: v["job"] = {k: j.get(k) for k in ("state", "total", "done", "bytes", "copied_bytes", "copied", "trashed", "current", "error", "started", "ended")} | {"failed": len(j.get("failed") or []), "skipped": len(j.get("skipped") or [])}
    return {"views": vs, "root": media.VIEWS_ROOT, "nsfw_root": media.NSFW_VIEWS, "tokens": media.TOKENS, "index": media.state, "types": media.VIEW_TYPES}


def api_view_streaming(qs):
    """Songs a view would include that you only have on a streaming service (from lost / damaged discs): never copied to devices."""
    import lost
    vid = qs.get("view", [""])[0]
    v = next((x for x in media.load_views() if x["id"] == vid), None)
    if not v: raise ValueError("no such view")
    return dict(lost.for_view(v["query"]), view={"id": v["id"], "name": v["name"]})


def api_views_post(body):
    a = body.get("action")
    if a == "save": return media.upsert_view(body)
    if a == "preview": return media.preview_view(body)
    if a == "build": return media.build_view(body["id"], log=lambda *_: None)
    if a == "delete": return media.delete_view(body["id"])
    if a == "export": return media.export_view_structure(body)
    if a == "rule-check": return media.rule_check(body.get("query") or {}, body.get("conds"))
    if a == "copy-plan":                       # read-only: what bringing a managed copy up to date would do
        v = next((x for x in media.load_views() if x["id"] == body.get("id")), None)
        if not v: raise ValueError("no such view")
        return media.copy_plan(v)
    if a == "choose-folder":                   # a native folder picker on this Mac, for a view's destination
        import appdata
        return appdata.choose_folder(body.get("prompt") or "Choose where this view goes")
    raise ValueError("unknown action")


def api_favorite(body):
    q = body.get("query") or {}
    paths = body["paths"] if body.get("paths") else [r["path"] for r in media.files_for(q, body.get("keys"))] if q else []    # keys None = every match
    return {"changed": media.set_favorite(paths, bool(body.get("on", True)))}


def api_pick_resolve(body):
    """Turn ticked rows (albums or songs, from any search) into the songs they stand for, for the 'Picked' basket.
    Read-only. NSFW is left out, as on cassettes."""
    q = dict(body.get("query") or {})
    rows = [r for r in media.files_for(q, body.get("keys")) if not r.get("nsfw") and r.get("type") == "music"]
    return {"songs": [{"path": r["path"], "title": r.get("title") or os.path.splitext(r.get("name") or "")[0], "artist": r.get("artist") or "",
                       "album": r.get("album") or "", "size": r.get("size") or 0, "duration": r.get("duration") or 0} for r in rows[:5000]],
            "more": max(0, len(rows) - 5000)}


def api_export_post(body):
    return media.start_export(body)


def api_export_get(qs):
    jid = qs.get("id", [""])[0]
    if jid: return media.exports.get(jid) or {}
    return sorted(media.exports.values(), key=lambda j: j["id"], reverse=True)


def api_index(body):
    threading.Thread(target=lambda: media.build(log=lambda *_: None), daemon=True).start()
    return {"started": True}


def api_library_rebuild(body):
    """Library 'Rebuild': forget the cached album list and re-index the archive (search, views). Reads only; files never change."""
    uiapi.library_forget()
    if not media.state.get("building"):
        threading.Thread(target=lambda: media.build(log=lambda *_: None), daemon=True).start()
    media.audit("library-rebuild", reason="owner pressed Rebuild")
    return {"started": True, "state": media.state}


def api_library_state(_):
    return {"index": media.state}


POST.update({"/api/library-rebuild": api_library_rebuild})


def api_rebuy_get(qs):
    import rebuy
    r = uiapi.api_rebuy(qs)
    r["rows"] = [dict(x) for x in r["rows"]]
    r["scan"] = rebuy.merged(r["rows"])
    return r


def api_rebuy_post(body):
    import rebuy
    a = body.get("action")
    if a == "check":
        ids = body.get("ids") or None
        out = rebuy.check(ids, only_unchecked=bool(body.get("only_unchecked")), all_albums=bool(body.get("all_albums")))
        media.audit("rebuy-check", reason="store look-up for %s album(s)" % out.get("total"))
        return out
    if a == "mark":
        out = rebuy.mark(body.get("id", ""), body.get("value", ""))
        media.audit("rebuy-marked", dest_abs=body.get("id"), reason=body.get("value") or "undo")
        return out
    if a == "mark-all":
        out = rebuy.mark_all(body.get("status", ""), body.get("value", ""))
        media.audit("rebuy-marked", reason="%s -> %s for %d albums" % (body.get("status"), body.get("value"), out["n"]))
        return out
    if a == "rules":
        out = rebuy.set_rules(body.get("rules") or {})
        media.audit("rebuy-rules", reason="min %s · %s · %s" % (out["min_quality"], out["pick"], ",".join(out["vendors"])))
        return out
    if a == "rescan":
        uiapi.library_forget()
        if not media.state.get("building"):
            threading.Thread(target=lambda: media.build(log=lambda *_: None), daemon=True).start()
        return {"started": True}
    raise ValueError("unknown action")


def api_rebuy_carts(_):
    import rebuy
    return rebuy.carts()


def api_ownership(_):
    import ownership
    return ownership.status()


def api_ownership_post(body):
    """Ownership: which subscriptions you pay for, check coverage, connect Spotify/Tidal, or answer for one album."""
    import ownership, coverage
    a = body.get("action")
    if a == "subs":
        subs = ownership.set_subscriptions(body.get("subs") or [])
        media.audit("subscriptions-set", subs=subs, by="owner (web UI)"); return {"subs": subs}
    if a == "check": return {"job": ownership.check(only_unchecked=not body.get("all"), ids=body.get("ids"))}
    if a == "keys":
        r = coverage.set_keys(body.get("service"), body.get("id") or "", body.get("secret") or "")
        media.audit("streaming-keys-set", service=body.get("service"), connected=r["connected"], by="owner (web UI)")       # never the keys themselves
        return r
    if a == "answer":
        coverage.set_answer(str(body.get("folder") or ""), body.get("service"), body.get("state") or ""); return {"ok": True}
    raise ValueError("unknown action")


GET.update({"/api/rebuy": api_rebuy_get, "/api/rebuy-carts": api_rebuy_carts, "/api/ownership": api_ownership})
POST.update({"/api/ownership": api_ownership_post})
POST.update({"/api/rebuy": api_rebuy_post})
GET.update({"/api/library-state": api_library_state})


def api_open_file(body):
    """Open an archive file in its default Mac app (for videos the browser can't play, e.g. MKV). Read-only."""
    p = archive_file(str(body.get("path") or ""))
    subprocess.Popen(["open", p])
    return {"ok": True}


def api_reveal(body):
    p = str(body.get("path", ""))
    p = os.path.realpath(p if os.path.isabs(p) else os.path.join(ARCHIVE, p))     # a path inside the archive may be given relative to it
    ok = [os.path.realpath(x) for x in (ARCHIVE, media.VIEWS_ROOT)]
    try:                                    # also a view's own destination folder, and a plugged-in player or card
        ok += [os.path.realpath(media.view_root(v)) for v in media.load_views()]
    except Exception:
        pass
    try:
        import devices
        ok += [os.path.realpath(d["mount"]) for d in devices.status().get("devices", []) if d.get("mount")]
    except Exception:
        pass
    if not any(p == r or p.startswith(r + os.sep) for r in ok) or not os.path.exists(p):
        raise ValueError("can only show folders in the archive, a view's folder or a plugged-in player")
    subprocess.Popen(["open", p] if os.path.isdir(p) else ["open", "-R", p])
    return {"ok": True}


# ---------------------------------------------------------------- quick play (read-only, archive files only)
PLAY_TYPES = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "m4b": "audio/mp4", "aac": "audio/aac", "flac": "audio/flac", "wav": "audio/wav",
              "aif": "audio/aiff", "aiff": "audio/aiff", "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "caf": "audio/x-caf",
              "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/mp4", "webm": "video/webm", "mkv": "video/x-matroska",
              "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "heic": "image/heic", "gif": "image/gif", "webp": "image/webp"}
MEDIA_EXT = media.AUDIO | media.VIDEO


def _play_file(rel, light=False):
    """The file to stream for /api/play: the song itself, or with light=1 its lighter AAC copy (light.py) for phones
    on mobile data. Private songs never get a lighter copy: those are for phones, and private songs don't go there."""
    full = archive_file(rel)
    if not light: return full
    if ruleset.in_nsfw(os.path.relpath(full, os.path.realpath(ARCHIVE))): raise PermissionError("Private songs don't go to phones.")
    import light as _light
    return _light.path_for(full) or full


def archive_file(rel, want_dir=False):
    """Resolve a path inside the archive (relative or absolute); refuse anything outside it."""
    p = os.path.realpath(rel if os.path.isabs(rel) else os.path.join(ARCHIVE, rel))
    root = os.path.realpath(ARCHIVE)
    if not (p == root or p.startswith(root + os.sep)) or not os.path.exists(p) or os.path.isdir(p) != want_dir:
        raise ValueError("not a %s in the archive" % ("folder" if want_dir else "file"))
    return p


def api_playlist(qs):
    """Playable files for a folder (an album) or a single file, in track order."""
    rel = (qs.get("path") or [""])[0]
    full = os.path.realpath(os.path.join(ARCHIVE, rel))
    if qs.get("p"):                     # a list of songs (Listening: recently / most played), in the order given
        files = [os.path.relpath(archive_file(x), ARCHIVE) for x in qs["p"][:200]]
    elif os.path.isdir(full):
        d = archive_file(rel, True)
        files = []                      # the folder and its sub-folders (artist → albums → discs), in name order
        for root, dirs, names in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not x.startswith((".", "_Views")))
            files += [os.path.relpath(os.path.join(root, f), ARCHIVE) for f in sorted(names)
                      if not f.startswith(".") and f.rsplit(".", 1)[-1].lower() in MEDIA_EXT]
            if len(files) >= 1000: break
        files = files[:1000]
    else:
        files = [os.path.relpath(archive_file(rel), ARCHIVE)]
    stk = {}
    if not (qs.get("exact") or [""])[0]:            # a song with better copies elsewhere plays the best one
        try:
            import albums; stk = albums.stacks()
        except Exception: stk = {}
    out = []
    for f in files:
        s = stk.get(f); play = s["best"] if s and s["best"] != f and os.path.isfile(os.path.join(ARCHIVE, s["best"])) else f
        ext = play.rsplit(".", 1)[-1].lower()
        it = {"path": play, "name": os.path.splitext(os.path.basename(f))[0], "kind": "video" if ext in media.VIDEO else "audio",
              "type": PLAY_TYPES.get(ext), "ext": ext}
        if play != f: it.update(asked=f, better=next((c["label"] for c in s["copies"] if c["path"] == play), ""))
        out.append(it)
    import uiapi as _u                                  # the album cover next to each song (Music/ only, as /api/cover allows)
    covers, music = {}, os.path.realpath(_u.MUSIC) + os.sep
    for it in out:
        d = os.path.dirname(it["path"])
        if d not in covers:
            full = os.path.realpath(os.path.join(ARCHIVE, d))
            c = next((n for n in _u.COVER_NAMES if n.lower().endswith((".jpg", ".jpeg", ".png")) and os.path.isfile(os.path.join(full, n))), "") \
                if (full + os.sep).startswith(music) else ""
            covers[d] = os.path.join(d, c) if c else ""
        if covers[d]: it["cover"] = covers[d]
    try:                                              # the song's own names, so the player shows title · artist — album
        c = media.db(ro=True); c.row_factory = sqlite3.Row
        for it in out:
            r = c.execute("SELECT title, artist, album, year, codec, bits, rate, kbps FROM items WHERE path=?", (it["path"],)).fetchone()
            if r:
                if r["title"]: it["name"] = r["title"]
                it.update(artist=r["artist"] or "", album=r["album"] or "", year=r["year"] or "",
                          codec=r["codec"] or "", bits=r["bits"] or 0, rate=r["rate"] or 0, kbps=r["kbps"] or 0)
        c.close()
    except sqlite3.Error: pass
    return {"items": out}


def api_open(body):
    """Open an archive file in its default app (Music, QuickTime, VLC, IINA…). Opening only reads it."""
    p = archive_file(body.get("path", ""))
    subprocess.Popen(["open", p])
    return {"ok": True}


def api_devices(_):
    return cached("devices", 1.5, devices.status)          # every open tab asks every few seconds


def api_devices_post(body):
    a = body.get("action")
    if a == "save": return devices.upsert(body)
    if a == "forget": return devices.forget(body["id"])
    if a == "plan": return devices.summary(devices.plan(body["id"], body.get("view"), bool(body.get("allow_risky"))))
    if a == "layout-preview": return devices.layout_preview(body)
    if a == "rescue": return devices.rescue(body["id"], body.get("which", "at_risk"), body.get("rels"))
    if a == "swap": return devices.swap_view(body["id"], body["view"], bool(body.get("sync")))
    if a == "sync":
        ids = [x for x in str(body["id"]).split(",") if x]
        return devices.start_sync_all(ids, allow_risky=bool(body.get("allow_risky"))) if len(ids) > 1 else devices.start_sync(ids[0], allow_risky=bool(body.get("allow_risky")))
    if a == "sync-stop": return devices.stop_sync([x for x in str(body.get("id") or "").split(",") if x])
    if a == "eject": return devices.eject_many([x for x in str(body["id"]).split(",") if x])
    if a == "cassette-read":            # someone's shared cassette: an ARK1: code, pasted or in a picture
        import cassettes
        text = str(body.get("text") or "")
        if not text and body.get("image"):
            import base64, tempfile
            raw = base64.b64decode(str(body["image"]).split(",", 1)[-1])
            if len(raw) > 30_000_000: raise ValueError("that picture is too big")
            tool = os.path.join(HERE, "bin", "qrread")
            if not os.path.exists(tool):
                raise ValueError("reading codes from pictures needs the small qrread helper: run  swiftc -O tools/qrread.swift -o bin/qrread  (or paste the code's text instead)")
            with tempfile.NamedTemporaryFile(suffix=".img", dir=os.path.join(SYSTEM, "status")) as f:
                f.write(raw); f.flush()
                r = subprocess.run([tool, f.name], capture_output=True, text=True, timeout=30)
            codes = [ln for ln in r.stdout.splitlines() if "ARK1:" in ln.upper()]
            if not codes: raise ValueError("no Arkstead cassette code in that picture" + (" (it has a different QR code)" if r.stdout.strip() else ""))
            text = codes[0]
        return cassettes.read_code(text)
    if a == "cassette-save":
        import cassettes; return cassettes.save_cassette(body)
    if a == "cassette-quick-options":
        import cassettes; return cassettes.quick_options()
    if a == "cassette-quick-preview":
        import cassettes; return cassettes.quick_preview(body.get("kind"), body.get("value"), body.get("mode") or "any")
    if a == "cassette-quick":
        import cassettes; return cassettes.quick_make(body.get("kind"), body.get("value"), body.get("name"), body.get("color"), body.get("mode") or "any")
    if a == "cassette-delete":
        import cassettes; return cassettes.delete(body.get("id", ""))
    if a == "cassette-reveal-share":
        import cassettes; return cassettes.reveal_share(body.get("id", ""))
    if a == "cassette-follow":
        import cassettes; return cassettes.follow_again(body.get("id", ""))
    if a == "device-cassettes": return devices.set_cassettes(body.get("id", ""), body.get("cassettes") or [])
    if a == "fit-report": return devices.fit_report(body.get("id", ""))
    if a == "cassette-adopt": return devices.adopt_cassette(body.get("uuid", ""))
    if a == "card-setup": return devices.setup_card(body.get("parent", ""), body.get("uuid", ""), body.get("label", ""))
    if a == "card-rename": return devices.rename_card(body.get("id", ""), body.get("label", ""))
    if a == "cassette-tags":
        import cassettes; return cassettes.set_tags(body.get("id", ""), body.get("tags") or [])
    if a == "cassette-playlists":
        import cassettes; return cassettes.set_playlists(body.get("id", ""), body.get("playlists") or [])
    if a in ("cassette-history", "cassette-version", "cassette-restore", "cassette-share", "cassette-image"):
        import cassettes
        cid = body.get("id", "")
        if a == "cassette-history": return cassettes.history(cid)
        if a == "cassette-version": return cassettes.version(cid, body.get("v"))
        if a == "cassette-restore": return cassettes.restore(cid, body.get("v"))
        if a == "cassette-share": return cassettes.share(cid, body.get("fmt") or "jpg", body.get("kind") or "card")
        cassettes.image(cid, body.get("fmt") or "jpg"); return {"ok": True}
    raise ValueError("unknown action")


def api_devjob(qs):
    return devices.jobs.get(qs.get("id", [""])[0]) or {}


GET.update({"/api/devices": api_devices, "/api/devjob": api_devjob})
POST.update({"/api/devices": api_devices_post})
GET.update({"/api/view-streaming": api_view_streaming})


# ---------------------------------------------------------------- player: ear adjustment (per-ear gain + EQ, general EQ, presets)
EQ_FILE = os.path.join(SYSTEM, "player-eq.json")
EQ_EAR_BANDS, EQ_MAIN_BANDS = 6, 10


def _eq_clean(x):
    """Keep only known keys, numbers clamped to ±12 dB, so a bad request can't write junk."""
    x = x if isinstance(x, dict) else {}
    num = lambda v, lo=-12.0, hi=12.0: max(lo, min(hi, round(float(v or 0), 1)))
    bands = lambda b, n: [num(v) for v in (list(b or []) + [0] * n)[:n]]
    ear = lambda e: {"gain": num((e or {}).get("gain")), "bands": bands((e or {}).get("bands"), EQ_EAR_BANDS)}
    return {"on": bool(x.get("on", True)), "mono": bool(x.get("mono")), "balance": num(x.get("balance"), -1, 1),
            "L": ear(x.get("L")), "R": ear(x.get("R")),
            "main": {"pre": num((x.get("main") or {}).get("pre")), "bands": bands((x.get("main") or {}).get("bands"), EQ_MAIN_BANDS)}}


def _eq_load():
    try:
        with open(EQ_FILE) as f: return json.load(f)
    except Exception:
        return {"current": _eq_clean({}), "preset": "Flat", "presets": {}}


def _eq_save(d):
    tmp = EQ_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, EQ_FILE)


def api_eq(_):
    return _eq_load()


_eq_lock = threading.Lock()                 # one change at a time, so two requests can't overwrite each other


def api_eq_post(body):
    with _eq_lock: return _eq_post(body)


def _eq_post(body):
    d = _eq_load()
    a = body.get("action")
    name = _clean_name(body.get("name") or "")[:40]
    if a == "current":
        d["current"] = _eq_clean(body.get("settings")); d["preset"] = name or None
    elif a == "save-preset":
        if not name: raise ValueError("give the preset a name")
        d.setdefault("presets", {})[name] = _eq_clean(body.get("settings")); d["preset"] = name
        d["current"] = d["presets"][name]
        tags = [t for t in (_clean_name(str(x))[:24] for x in (body.get("tags") or [])[:8]) if t]
        d.setdefault("tags", {})[name] = tags
        old = (body.get("rename") or "").strip()
        if old and old != name and old in d["presets"]:
            d.setdefault("removed_presets", []).append({"name": old, "settings": d["presets"].pop(old), "at": dt.datetime.now().isoformat(timespec="seconds"), "why": "renamed to " + name})
            d["tags"].pop(old, None)
    elif a == "delete-preset":
        if name not in d.get("presets", {}): raise ValueError("no such preset")
        d.setdefault("removed_presets", []).append({"name": name, "settings": d["presets"].pop(name), "at": dt.datetime.now().isoformat(timespec="seconds")})
        d["removed_presets"] = d["removed_presets"][-20:]       # set aside, not lost
        if d.get("preset") == name: d["preset"] = None
        d.get("tags", {}).pop(name, None)
    elif a == "assign":                     # a sound profile for an output: used automatically when that output plays
        key = str(body.get("key") or "")[:200]
        if not re.match(r"^(mac|airplay):.", key): raise ValueError("that isn't an output Arkstead knows")
        preset = body.get("preset") or None
        if preset and preset not in d.get("presets", {}): raise ValueError("no such preset")
        o = d.setdefault("outputs", {}).setdefault(key, {})
        before = o.get("preset")
        o.update({"name": _clean_name(body.get("label") or o.get("name") or key)[:80], "kind": str(body.get("kind") or o.get("kind") or "")[:20], "preset": preset})
        media.audit("sound-profile", output=o["name"], preset=preset or "(none)", was=before or "(none)")
    else:
        raise ValueError("unknown action")
    _eq_save(d)
    return d


def api_sound_output(qs):
    """What this Mac plays through now, and every output that has been seen or given a profile."""
    import soundout, features
    cur = soundout.current()
    with _eq_lock:
        d = _eq_load(); outs = d.setdefault("outputs", {})
        if cur and cur["key"] not in outs:  # remember it, so it can be given a profile later
            outs[cur["key"]] = {"name": cur["name"], "kind": cur["kind"], "preset": None}; _eq_save(d)
    spk = []
    if features.is_on("speakers"):
        import speakers
        if speakers.ready(): spk = speakers.find(bool(qs.get("fresh"))) if qs.get("speakers") else list(speakers._found["list"])
    for s in spk:
        outs.setdefault("airplay:" + s["id"], {"name": s["name"], "kind": "AirPlay", "preset": None})
    return {"current": cur, "outputs": outs, "speakers": [s["id"] for s in spk]}


GET.update({"/api/player-eq": api_eq, "/api/sound-output": api_sound_output})
POST.update({"/api/player-eq": api_eq_post})
GET.update({"/api/search-fit": api_search_fit, "/api/search": api_search, "/api/views": api_views, "/api/export": api_export_get})
POST.update({"/api/views": api_views_post, "/api/favorite": api_favorite, "/api/pick-resolve": api_pick_resolve, "/api/export": api_export_post,
             "/api/index": api_index, "/api/reveal": api_reveal, "/api/open-file": api_open_file})
def api_album(qs):
    """Track list for one album folder from the index: titles, lengths, format. Read-only."""
    rel = (qs.get("path") or [""])[0].strip("/")
    archive_file(rel, True)                                       # refuses paths outside the archive
    c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "index.db"), uri=True, timeout=5); c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute(
        "SELECT path, name, ext, size, duration, codec, bits, rate, kbps, quality, artist, album, title, track, year, nsfw "
        "FROM items WHERE type='music' AND (folder=? OR folder LIKE ?) ORDER BY folder, track, path", (rel, rel + "/%"))]
    favs = {r[0] for r in c.execute("SELECT path FROM favorites WHERE path LIKE ?", (rel + "/%",))} if rows else set()
    for r in rows: r["fav"] = r["path"] in favs
    c.close()
    import albums
    try: stk = albums.stacks()
    except Exception: stk = {}
    for r in rows:
        s = stk.get(r["path"])
        if s: r["stack"] = {"n": s["n"], "best": s["best"] == r["path"], "plays": s["best"], "copies": s["copies"]}
    try: comp = albums.status(rel)
    except Exception: comp = None
    disc = None
    try:
        hit = dq("SELECT id FROM discs WHERE dest IN (?, ?) OR dest LIKE ? ORDER BY finished DESC LIMIT 1", rel, os.path.join(ARCHIVE, rel), "%/" + rel)
        disc = hit[0]["id"] if hit else None
    except Exception: pass
    return {"path": rel, "disc": disc, "tracks": rows[:500], "total": sum(r["duration"] or 0 for r in rows), "bytes": sum(r["size"] or 0 for r in rows),
            "complete": comp}


def api_complete(qs):
    """Complete your albums: albums with ghost songs (tracks the album has that the archive doesn't), or one album's status."""
    import albums
    f = (qs.get("folder") or [""])[0].strip("/")
    if f: archive_file(f, True); return {"status": albums.status(f), "job": dict(albums.job)}
    return {"albums": albums.incomplete(), "job": dict(albums.job)}


def api_complete_post(body):
    import albums
    f = str(body.get("folder") or "").strip("/")
    archive_file(f, True)
    a = body.get("action")
    if a == "link":
        artist, album = _clean_name(body.get("artist")), _clean_name(body.get("album"))
        if not album: raise ValueError("which album is this?")
        s = albums.link(f, artist, album, n_hint=int(body.get("n") or 0))
        media.audit("album-tracklist", source=f, reason="%s — %s: %d of %d tracks here" % (s["artist"], s["album"], s["have"], s["total"]))
        uiapi.library_forget(); return {"status": s}
    if a == "store":                                  # about 3 s a song (Apple's limit): runs in the background, shown in the top bar
        if _store_job.get("state") == "running": raise ValueError("already checking %s" % _store_job.get("album"))
        _store_job.clear(); _store_job.update(state="running", folder=f, album=os.path.basename(f), started=time.time())
        def run():
            try:
                s = albums.store_check(f); media.audit("album-store-check", source=f, reason="%d ghost songs looked up on Apple Music / iTunes" % len(s["ghosts"]))
                _store_job.update(state="done", on=sum(1 for g in s["ghosts"] if (g.get("store") or {}).get("streamable")), of=len(s["ghosts"]), finished=time.time())
            except Exception as e: _store_job.update(state="error", error=str(e)[:200], finished=time.time())
        threading.Thread(target=run, daemon=True).start()
        return {"job": dict(_store_job)}
    if a == "store-job": return {"job": dict(_store_job)}
    if a == "unlink":
        albums.unlink(f); media.audit("album-tracklist-removed", source=f); uiapi.library_forget(); return {"ok": True}
    raise ValueError("unknown action")


GET.update({"/api/complete": api_complete})
POST.update({"/api/complete": api_complete_post})
def _albums_bg():
    """Warm the stacks, then check new CD rips for an MP3 cut-off, again every half hour."""
    import albums
    while True:
        try:
            albums.stacks()
            if albums.scan_cd_rips(): uiapi.library_forget()
        except Exception: pass
        time.sleep(1800)


threading.Thread(target=_albums_bg, daemon=True).start()


GET.update({"/api/playlist": api_playlist, "/api/album": api_album})


def api_share(qs):
    """Info + open-in links for an album, song or film (never the file or its location)."""
    import share
    g = lambda k: (qs.get(k) or [""])[0]
    if g("kind") not in ("album", "track", "movie"): raise ValueError("unknown kind")
    return share.share(g("kind"), g("path"), g("lookup") == "1")


GET.update({"/api/share": api_share})


def api_servers(qs):
    import mediaservers
    return mediaservers.status(force=(qs.get("force") or [""])[0] == "1")


def api_servers_post(body):
    import mediaservers
    a = body.get("action")
    if a == "save": return mediaservers.save_server(body)
    if a == "forget": return mediaservers.forget(body.get("id", ""))
    if a == "refresh": return mediaservers.refresh(body.get("id", ""), body.get("library") or None)
    if a == "add-library": return mediaservers.add_library(body.get("id", ""), body.get("local", ""), body.get("name", ""), body.get("type", "mixed"))
    raise ValueError("unknown action")


GET.update({"/api/servers": api_servers})


def api_gallery(qs):
    import gallery
    g = lambda k, d="": (qs.get(k) or [d])[0]
    return gallery.listing(g("type"), g("q"), g("year"), g("month"), g("ext"), g("sort", "new"), int(g("offset", "0") or 0), min(500, int(g("limit", "200") or 200)), g("nsfw") == "1", g("fav") == "1", g("mark"))


GET.update({"/api/gallery": api_gallery})


# ---- Private · Folders: browse the NSFW folder as it is on the drive (read-only; the owner opened the Private tab)
def _priv_kind(ext):
    return "video" if ext in media.VIDEO else "photo" if ext in media.IMAGE else "audio" if ext in media.AUDIO else "pdf" if ext == "pdf" else "page" if ext in ("html", "htm", "webarchive") else "other"


def api_private_folder(qs):
    N = ruleset.folder("nsfw")
    rel = ((qs.get("path") or [N])[0] or N).strip("/")
    if rel != N and not rel.startswith(N + "/"): raise ValueError("only the NSFW folder can be browsed here")
    full, top = archive_file(rel, want_dir=True), os.path.realpath(os.path.join(ARCHIVE, N))
    if not (full == top or full.startswith(top + os.sep)): raise ValueError("only the NSFW folder can be browsed here")
    rel = N + full[len(top):].replace(os.sep, "/")
    folders, files = [], []
    for e in sorted(os.scandir(full), key=lambda e: e.name.lower()):
        if e.name.startswith(".") or e.name == "_Views": continue
        if e.is_dir(follow_symlinks=False):
            n = {"video": 0, "photo": 0, "audio": 0, "pdf": 0, "page": 0, "other": 0}; size = 0; latest = 0; disc = e.name in ("VIDEO_TS", "BDMV"); index = False; seen = 0
            for root, dirs, fs in os.walk(e.path):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                if any(d in ("VIDEO_TS", "BDMV") for d in dirs): disc = True
                for f in fs:
                    if f.startswith("."): continue
                    seen += 1
                    if seen > 20000: break
                    try: st = os.stat(os.path.join(root, f))
                    except OSError: continue
                    size += st.st_size; latest = max(latest, st.st_mtime)
                    n[_priv_kind(f.rsplit(".", 1)[-1].lower() if "." in f else "")] += 1
                    if root == e.path and f.lower() in ("index.html", "index.htm"): index = True
                if seen > 20000: break
            kind = "disc" if disc else "page" if index else ""
            folders.append({"name": e.name, "path": rel + "/" + e.name, "counts": {k: v for k, v in n.items() if v}, "files": sum(n.values()),
                            "bytes": size, "mtime": int(latest), "kind": kind, "more": seen > 20000})
        elif e.is_file():
            ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
            st = e.stat()
            files.append({"name": e.name, "path": rel + "/" + e.name, "ext": ext, "kind": _priv_kind(ext), "size": st.st_size, "mtime": int(st.st_mtime),
                          "play": ext in PLAY_TYPES})
    return {"path": rel, "folders": folders, "files": files}


GET.update({"/api/private-folder": api_private_folder})
GET.update({"/api/movies": lambda qs: __import__("gallery").movies()})


def api_appdata(qs):
    import appdata
    return appdata.info()


def api_appdata_post(body):
    import appdata
    a = body.get("action")
    if a == "backup": return appdata.backup(body.get("dest", ""))
    if a == "move": return appdata.prepare_move(body.get("dest", ""))
    if a == "restore": return appdata.prepare_restore(body.get("backup", ""), body.get("dest", ""))
    if a == "check": return appdata.check_backup(body.get("backup", ""))
    if a == "busy": return {"busy": appdata.busy_reasons()}
    if a == "switch": return appdata.switch(body.get("target", ""), bool(body.get("restart", True)))
    if a == "choose": return appdata.choose_folder(body.get("prompt") or "Choose a folder")
    raise ValueError("unknown action")


GET.update({"/api/appdata": api_appdata, "/api/where": lambda qs: {"archive": ARCHIVE}})


def api_health(_):
    """One line of 'is everything OK': station process, archive space, tools, last mirror check."""
    try:
        with open(os.path.join(SYSTEM, "status", "_disc.json")) as f: st = json.load(f)
    except Exception: st = {}
    try: age = time.time() - os.path.getmtime(os.path.join(SYSTEM, "status", "_disc.json"))
    except OSError: age = None
    station = bool(station_pid()) or tools.running("discstation.py")
    a = next((d for d in drives() if d["archive"]), None)
    try:
        import mirror
        ms = mirror.load()
        lv = max((m.get("last_verify") or "" for m in ms), default="") or None
        lvr = next((m.get("last_verify_result") for m in ms if m.get("last_verify") == lv), None) if lv else None
    except Exception: ms, lv, lvr = [], None, None
    missing = [t for t in TOOLS if not shutil.which(t, path=ENV["PATH"])]
    return {"station": station, "station_state": st.get("state") if station else None, "status_age": age,
            "free": a and a["free"], "total": a and a["total"], "free_pct": a and round(100 * a["free"] / a["total"], 1),
            "tools_missing": missing, "mirrors": len(ms), "last_verify": lv, "last_verify_result": lvr, "check": _ic_health()}


GET.update({"/api/health": api_health})


def api_cover_edit(body):
    import covers
    return covers.api(body)


POST.update({"/api/cover-edit": api_cover_edit})
GET.update({"/api/integrations": lambda qs: __import__("integrations").status()})


def api_rules_post(body):
    """Rules page: preview a change, save it as a new ruleset version, go back to an earlier version, or rename what's
    already in the archive to match. Only the rename touches files, and it's one decision you can undo."""
    a = body.get("action")
    if a == "preview": return ruleset.preview(body.get("rules") or {})
    if a == "save":
        old = ruleset.active()
        v = ruleset.save(body.get("rules") or {}, body.get("note") or "")
        _ruleset_changed(old)
        media.audit("ruleset-saved", version=v, note=body.get("note") or "", by="owner (web UI)")
        return {"version": v, "state": ruleset.state()}
    if a == "use":
        old = ruleset.active()
        prev = ruleset.use(int(body.get("version") or 0))
        _ruleset_changed(old)
        media.audit("ruleset-version", version=int(body["version"]), was=prev, by="owner (web UI)")
        return {"state": ruleset.state()}
    if a == "rename":
        import archmove, decisions as D
        kind = body.get("kind")
        if kind not in ("shelves", "music", "photos", "videos"): raise ValueError("pick shelves, music, photos or home videos")
        moves = ruleset.renames(kind)
        if body.get("dry"): return {"n": len(moves), "samples": moves[:12]}
        if not moves: raise ValueError("everything is already named the way your rules say")
        files, done, failed = archmove.run(moves, media.audit, why="renamed to match your ruleset (v%s)" % ruleset.state()["active"], pin=False)
        _after_archive_moves(files, done)
        e = None
        if done:
            what = {"shelves": "%d shelf folder%s", "music": "%d album folder%s", "photos": "%d photo%s", "videos": "%d home video%s"}[kind] % (len(done), "" if len(done) == 1 else "s")
            e = D.log("archive-move", "ruleset v%s" % ruleset.state()["active"], "Renamed %s to match your rules" % what,
                      "ruleset v%s" % ruleset.state()["active"], {"moves": [{"old": n, "new": o, "folder": f} for o, n, f in done]})
        return {"moved": len(done), "files": len(files), "failed": failed[:20], "n_failed": len(failed), "decision": e and e["id"]}
    raise ValueError("unknown action")


def _ruleset_changed(old):
    """A new cut-off re-grades lossy songs in the search index right away (the rest applies to the next plan)."""
    new = ruleset.active()
    if new["low_kbps"] != old["low_kbps"]:
        try:
            c = media.db()
            c.execute("UPDATE items SET quality = CASE WHEN kbps >= 256 THEN 'good' WHEN kbps >= ? THEN 'ok' ELSE 'low' END "
                      "WHERE type='music' AND quality IN ('good','ok','low') AND kbps > 0", (new["low_kbps"],))
            c.commit(); c.close()
        except Exception: pass
    uiapi.library_forget(); _cache.pop("library", None)


POST.update({"/api/rules": api_rules_post})
GET.update({"/api/layout": lambda qs: ruleset.layout()})     # each music shelf's folder and name, for the app and plugins


def api_integrations_post(body):
    """Read-only: check that one outside service answers (sample search, or your media server's info)."""
    if body.get("action") == "test": return __import__("integrations").test(str(body.get("id") or ""))
    raise ValueError("unknown action")


POST.update({"/api/integrations": api_integrations_post})
def api_tags(qs):
    import tags
    return tags.review(qs.get("tag", ["instrumental"])[0])


def api_tags_post(body):
    import tags
    a = body.get("action")
    if a == "lookup": return tags.run_lookups(bool(body.get("redo")))
    if a == "set":
        paths = [str(x) for x in body.get("paths") or []][:20000]
        if body.get("folder"):
            c = media.db(ro=True)
            paths += [r[0] for r in c.execute("SELECT path FROM items WHERE folder=? AND nsfw=0", (body["folder"],))]
            c.close()
        return tags.set_state(paths, body.get("tag") or "", bool(body.get("on")))
    if a == "counts": return {"tags": tags.counts()}
    if a and a.startswith("genres-"):              # rebuild genres song by song: look up, preview, apply (undo in Decisions)
        import genres
        if a == "genres-run": return genres.run(bool(body.get("redo")))
        if a == "genres-stop": return genres.stop()
        if a == "genres-status": return genres.status()
        if a == "genres-preview": return genres.preview()
        if a == "genres-apply":
            import decisions as D
            paths = [str(x) for x in body.get("paths") or []][:20000] or None
            r = genres.apply(paths)
            e = D.log("genres", "genres", "Rebuilt genres", "%d song%s got their genres from a song-by-song look-up" % (r["n"], "" if r["n"] == 1 else "s"), {"file": r["undo_file"]})
            return {"n": r["n"], "decisions": [e["id"]]}
    raise ValueError("unknown action")


GET.update({"/api/tags": api_tags})
POST.update({"/api/tags": api_tags_post})
POST.update({"/api/appdata": api_appdata_post})
POST.update({"/api/servers": api_servers_post})
POST.update({"/api/open": api_open})


# ---------------------------------------------------------------- AI & MCP page
MCP_PY = os.path.join(HERE, "mcp_server.py")
MCP_CONF = os.path.join(SYSTEM, "mcp.json")


def _mcp_registered():
    """Read-only look at the Claude configs: is an 'arkstead' server listed (or the old 'media-archive')?  Never writes them."""
    out = {}
    home = os.path.expanduser("~")
    try:
        with open(os.path.join(home, ".claude.json"), encoding="utf-8") as f: cc = json.load(f)
        found = any(k in (cc.get("mcpServers") or {}) for k in ("arkstead", "media-archive"))
        found = found or any(k in ((p or {}).get("mcpServers") or {}) for p in (cc.get("projects") or {}).values() for k in ("arkstead", "media-archive"))
        out["claude_code"] = found
    except Exception:
        out["claude_code"] = None
    try:
        with open(os.path.join(home, "Library/Application Support/Claude/claude_desktop_config.json"), encoding="utf-8") as f: cd = json.load(f)
        out["claude_desktop"] = any(k in (cd.get("mcpServers") or {}) for k in ("arkstead", "media-archive"))
    except Exception:
        out["claude_desktop"] = None
    return out


def api_mcp(qs):
    import importlib, mcp_server
    importlib.reload(mcp_server)
    c = mcp_server.conf()
    py = PY
    tools = [{"name": n, "write": w, "description": d, "destructive": n in mcp_server.DESTRUCTIVE,
              "params": sorted((s.get("properties") or {}).keys())} for n, w, _, d, s in mcp_server.TOOLS]
    calls = [r for r in uiapi._load_audit() if r.get("_g") == "mcp"][:40]
    desktop = {"mcpServers": {"arkstead": {"command": py, "args": ["-I", MCP_PY]}}}
    return {"conf": c, "tools": tools, "name": mcp_server.NAME, "version": mcp_server.VERSION, "path": MCP_PY, "python": py,
            "claude_code": 'claude mcp add --scope user arkstead -- %s -I "%s"' % (py, MCP_PY),
            "claude_desktop": json.dumps(desktop, indent=2),
            "desktop_config": "~/Library/Application Support/Claude/claude_desktop_config.json",
            "registered": _mcp_registered(), "calls": calls, "protocols": mcp_server.PROTOCOLS}


def _mcp_selftest():
    py = sys.executable
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "selftest", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "archive_overview", "arguments": {}}}]
    t0 = time.time()
    p = subprocess.run([py, "-I", MCP_PY], input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True, text=True, timeout=60)
    got = {}
    for l in p.stdout.splitlines():
        try: m = json.loads(l)
        except ValueError: continue
        got[m.get("id")] = m
    steps = []
    init = got.get(1, {}).get("result")
    steps.append({"step": "Handshake", "ok": bool(init), "note": ("protocol " + init["protocolVersion"]) if init else (p.stderr[-300:] or "no reply")})
    tl = got.get(2, {}).get("result")
    steps.append({"step": "List tools", "ok": bool(tl), "note": ("%d tools offered" % len(tl["tools"])) if tl else "no reply"})
    tc = got.get(3, {}).get("result")
    ok = bool(tc) and not tc.get("isError")
    steps.append({"step": "Call archive_overview", "ok": ok, "note": "answered from the live archive" if ok else str((tc or got.get(3, {}).get("error") or {}))[:300]})
    return {"ok": all(s["ok"] for s in steps), "steps": steps, "ms": int((time.time() - t0) * 1000)}


def api_mcp_post(body):
    a = body.get("action")
    if a == "save":
        import mcp_server
        c = mcp_server.conf()
        for k in ("allow_writes", "allow_nsfw"):
            if k in body: c[k] = bool(body[k])
        tmp = MCP_CONF + ".tmp"
        with open(tmp, "w") as f: json.dump(c, f, indent=2)
        os.replace(tmp, MCP_CONF)
        media.audit("mcp-settings", allow_writes=bool(c.get("allow_writes")), allow_nsfw=bool(c.get("allow_nsfw")), by="owner (web UI)")
        return {"conf": c}
    if a == "selftest": return _mcp_selftest()
    raise ValueError("unknown action")


# ---------------------------------------------------------------- name an unidentified disc
DISC_RX = re.compile(r"^(CD|DVD)-\d{4}$")


def _disc_row(did):
    c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "discs.db"), uri=True, timeout=5); c.row_factory = sqlite3.Row
    r = c.execute("SELECT * FROM discs WHERE id=?", (did,)).fetchone(); c.close()
    return dict(r) if r else None


def api_discinfo(qs):
    """Everything the Name-this-disc dialog needs: track lengths from the TOC, current file names, online candidates."""
    did = qs.get("id", [""])[0]
    if not DISC_RX.match(did): raise ValueError("bad disc id")
    d = _disc_row(did)
    if not d: raise ValueError("unknown disc")
    lens = []
    try:
        v = [int(x) for x in (d.get("toc") or "").split()]
        first, last, lead, offs = v[0], v[1], v[2], v[3:]
        lens = [round(((offs[i + 1] if i + 1 < len(offs) else lead) - offs[i]) / 75) for i in range(len(offs))]
    except Exception: pass
    files = {}
    folder = os.path.join(ARCHIVE, d["dest"]) if d.get("dest") else None
    if folder and os.path.isdir(folder):
        for f in sorted(os.listdir(folder)):
            m = re.match(r"^(\d\d) - (.*)\.flac$", f)
            if m: files[int(m.group(1))] = m.group(2)
    n = max(d.get("tracks") or 0, len(lens), max(files) if files else 0)
    tracks = [{"n": i, "seconds": lens[i - 1] if i <= len(lens) else None,
               "title": "" if re.match(r"^Track \d+$", files.get(i, "")) else files.get(i, "")} for i in range(1, n + 1)]
    cands = []
    try:
        with open(os.path.join(SYSTEM, "discs", did, "online.json")) as f: cands = json.load(f)[:15]
    except Exception: pass
    try: heard = json.load(open(os.path.join(SYSTEM, "discs", d["id"], "tracks-heard.json"))); _one_album([t for t in heard if t.get("heard")])
    except Exception: heard = None
    return {"disc": d, "tracks": tracks, "candidates": cands, "folder": d.get("dest"), "heard": heard, "key_set": _acoustid_key_set(),
            "busy": d.get("state") == "working"}


def _clean_name(x):
    return re.sub(r"\s{2,}", " ", re.sub(r'[\x00-\x1f/:\\]', " ", str(x or ""))).strip()[:120]


LOOSE_FOLDER = "Unknown album"   # Music/CD/Unknown album/<disc id>: a disc's songs kept together on disk, tagged song by song
UNKNOWN_ARTIST = "Unknown"      # the marker for a song nobody could name yet: Library › Unknown songs lists them


def _unknown_norm(a):
    a = (a or "").strip()
    return UNKNOWN_ARTIST if not a or re.match(r"^\[?(unknown|unknown artist|\?+)\]?$", a, re.I) else a


def api_disc_name(body):
    """Name a disc: tag + move its folder to Music/CD/<Artist>/<Year - Album> (inside the archive), then apply titles.
    Audio is checked bit-identical by the station's own commands; every file is in the audit log."""
    did = body.get("id", "")
    if not DISC_RX.match(did): raise ValueError("bad disc id")
    vcd_spec = None
    if body.get("mix") and not body.get("loose"):   # a mix: songs go to their own albums, the disc becomes a virtual CD (no copies)
        vcd_spec = {"name": _clean_name(body.get("album")) or "Mix", "artist": _clean_name(body.get("artist")) or "Various Artists",
                    "year": re.sub(r"\D", "", str(body.get("year") or ""))[:4]}
        body = dict(body, loose=True)
    loose = bool(body.get("loose"))     # songs identified one by one, not an album: Music/CD/Floating songs/<disc>, no album tags
    if loose: body = dict(body, artist=LOOSE_FOLDER, album=did, year="", conductor="", mix=True)
    artist, album = _clean_name(body.get("artist")), _clean_name(body.get("album"))
    year = re.sub(r"\D", "", str(body.get("year") or ""))[:4]
    conductor = _clean_name(body.get("conductor"))
    if not artist or not album: raise ValueError("artist and album are needed")
    d = _disc_row(did)
    if not d: raise ValueError("unknown disc")
    if d.get("state") == "working": raise ValueError("%s is still being ripped — name it when it finishes" % did)
    st = os.path.join(HERE, "discstation.py")
    py = PY
    out = []
    before = _disc_file_snapshot(d) if vcd_spec else None   # what Undo puts back: where each song was and its tags
    r = subprocess.run([py, "-I", st, "name", did, artist, album, year, conductor], capture_output=True, text=True, timeout=300)
    out.append((r.stdout + r.stderr).strip())
    if r.returncode: raise ValueError(out[-1][-400:] or "naming failed")
    mix = bool(body.get("mix"))
    titled = list(body.get("tracks") or []) if mix else [t for t in (body.get("tracks") or []) if str(t.get("title") or "").strip()]
    if titled or mix:      # owner's titles win over the online look-up the name step tried
        spec = {"album_tags": {"ALBUM": "", "ALBUMARTIST": "", "COMPILATION": "", "DATE": ""} if loose else {"COMPILATION": "1"} if mix else {}, "tracks": {}}
        for t in titled:
            e = {"title": _clean_name(t.get("title")) or "Track %02d" % int(t["n"])}
            if str(t.get("composer") or "").strip(): e["composer"] = _clean_name(t["composer"])
            if mix: e["artist"] = _unknown_norm(_clean_name(t.get("artist")))
            if loose: e["comment"] = "From %s%s" % (did, (" - originally on " + _clean_name(t["from"])) if str(t.get("from") or "").strip() else "")
            elif mix and str(t.get("from") or "").strip(): e["comment"] = "From " + _clean_name(t["from"])
            spec["tracks"][str(int(t["n"]))] = e
        sp = os.path.join(SYSTEM, "discs", did, "tracks-sleeve.json")
        with open(sp, "w") as f: json.dump(spec, f, indent=1)
        r = subprocess.run([py, "-I", st, "tracks", did, sp], capture_output=True, text=True, timeout=300)
        out.append((r.stdout + r.stderr).strip())
        if r.returncode: raise ValueError("named, but titles failed: " + out[-1][-300:])
    nd = _disc_row(did)
    if not loose and not mix and nd and nd.get("dest"):     # an album: look up its full track list, so missing tracks show as ghost songs
        try:
            import albums
            rel = os.path.relpath(os.path.join(ARCHIVE, nd["dest"]), ARCHIVE)          # index the moved files first
            _reindex([os.path.join(rel, f) for f in sorted(os.listdir(os.path.join(ARCHIVE, rel))) if f.lower().endswith(AUDIO_EXT)])
            info = api_discinfo({"id": [did]})
            names = {int(t["n"]): _clean_name(t.get("title")) for t in body.get("tracks") or [] if str(t.get("title") or "").strip()}
            fb = [{"n": t["n"], "title": names.get(t["n"]) or t.get("title") or "Track %02d" % t["n"], "artist": artist, "secs": t.get("seconds")} for t in info["tracks"]]
            albums.link_many([{"folder": rel, "artist": artist, "album": str(body.get("album") or album).strip()[:120],
                               "n": len(fb), "fallback": fb}], source="disc %s" % did)
        except Exception: pass
    if vcd_spec and nd and nd.get("dest"):
        import vcd
        src = nd["dest"]
        try: _reindex([os.path.join(src, f) for f in sorted(os.listdir(os.path.join(ARCHIVE, src))) if f.lower().endswith(AUDIO_EXT)])
        except Exception: pass
        r = vcd.file_mix(did, vcd_spec["name"], vcd_spec["artist"], vcd_spec["year"], body.get("tracks") or [], src, log=lambda *_: None)
        if r["moved"]:
            media.repath(r["moved"]); media.forget([o for o, _ in r["moved"]]); _reindex([n for _, n in r["moved"]])
            try:
                with sqlite3.connect(DISCS_DB) as dc:
                    for o, n in r["moved"]: dc.execute("UPDATE ripped SET dest=? WHERE dest=?", (n, o))
            except sqlite3.Error: pass
            try:                                            # the albums the songs went into: full track lists, so missing songs show as ghosts
                import albums
                seen = {}
                for t in r["record"]["tracks"]:
                    if t.get("album") and t.get("path") and not t["path"].startswith(src + "/"):
                        seen.setdefault(os.path.dirname(t["path"]), {"folder": os.path.dirname(t["path"]), "artist": t["artist"], "album": t["album"]})
                if seen: albums.link_many(list(seen.values()), source="mix %s" % did)
            except Exception: pass
        try:
            with sqlite3.connect(DISCS_DB) as dc:
                dc.execute("UPDATE discs SET label=?, notes=? WHERE id=?", ("%s - %s" % (vcd_spec["artist"], vcd_spec["name"]),
                           "Virtual CD “%s”: %d songs filed under their albums, %d in Unknown album" % (vcd_spec["name"], len(r["moved"]), len(r["floating"])), did))
        except sqlite3.Error: pass
        uiapi.library_forget(); _review_cache["v"] = None
        decs = []
        if before:
            import decisions as D
            moves = [{"n": t["n"], "old": before["files"][str(t["n"])]["rel"], "new": t["path"], "tags": before["files"][str(t["n"])]["tags"]}
                     for t in r["record"]["tracks"] if t.get("path") and str(t["n"]) in before["files"]]
            decs.append(D.log("disc-file", did, "%s · virtual CD “%s”" % (did, vcd_spec["name"]),
                              "%d song%s filed into their albums, %d kept in Unknown album/%s; the disc kept as a virtual CD" % (
                                  len(r["moved"]), "" if len(r["moved"]) == 1 else "s", len(r["floating"]), did),
                              undo={"row": before["row"], "src": src, "moves": moves})["id"])
        out.append("virtual CD %s: %d songs filed under their albums, %d in Unknown album, %d failed" % (vcd_spec["name"], len(r["moved"]), len(r["floating"]), len(r["failed"])))
        return {"ok": True, "disc": _disc_row(did), "virtual": r["record"], "moved": len(r["moved"]), "floating": len(r["floating"]),
                "failed": r["failed"], "decisions": decs, "log": "\n".join(x for x in out if x)}
    return {"ok": True, "disc": nd, "log": "\n".join(x for x in out if x)}


DISC_ROW_KEEP = ("artist", "album", "year", "dest", "label", "notes", "state", "mb_release")


def _disc_file_snapshot(d):
    """Before a disc's songs are filed: the disc's row, and each song's place and tags, so Undo can put them back."""
    files, rel = {}, d.get("dest") or ""
    full = os.path.join(ARCHIVE, rel)
    if rel and os.path.isdir(full):
        for f in sorted(os.listdir(full)):
            if not re.match(r"^\d\d - .*\.flac$", f): continue
            tags = subprocess.run([tools.path("metaflac"), "--export-tags-to=-", os.path.join(full, f)],
                                  capture_output=True, text=True, timeout=60).stdout
            files[str(int(f[:2]))] = {"rel": os.path.join(rel, f), "tags": tags}
    return {"row": {k: d.get(k) for k in DISC_ROW_KEEP}, "files": files}


def _rmdir_empty(rel, stop):
    """Remove folders we emptied, upwards, never past the shelf folder `stop` (only .DS_Store may be in them)."""
    while rel and rel.startswith(stop + "/"):
        full = os.path.join(ARCHIVE, rel)
        try:
            left = [x for x in os.listdir(full) if x != ".DS_Store"]
            if left: return
            if os.path.exists(os.path.join(full, ".DS_Store")): os.unlink(os.path.join(full, ".DS_Store"))
            os.rmdir(full)
        except OSError: return
        rel = os.path.dirname(rel)


def _undo_disc_file(e):
    """Put a filed mix disc back as it was before: each song back in the disc's own folder with its earlier tags
    (the audio is checked unchanged), the virtual CD retired, the disc back in Needs you. Nothing is deleted."""
    import vcd
    u, did = e["undo"], e["item"]
    metaflac = tools.path("metaflac")
    back, missing, failed, pairs = 0, 0, [], []
    for m in u.get("moves") or []:
        new, old = os.path.join(ARCHIVE, m["new"]), os.path.join(ARCHIVE, m["old"])
        if not os.path.isfile(new) or os.path.exists(old): missing += 1; continue
        try:
            md5 = subprocess.run([metaflac, "--show-md5sum", new], capture_output=True, text=True).stdout.strip()
            os.makedirs(os.path.dirname(old), exist_ok=True)
            os.rename(new, old)                                       # our own archive copy, same drive
            tf = os.path.join(SYSTEM, "discs", did, "undo-tags.txt")
            with open(tf, "w") as f: f.write(m.get("tags") or "")
            subprocess.run([metaflac, "--remove-all-tags", "--import-tags-from=" + tf, old], capture_output=True, timeout=60)
            os.unlink(tf)
            if subprocess.run([metaflac, "--show-md5sum", old], capture_output=True, text=True).stdout.strip() != md5:
                raise ValueError("audio check failed")
            media.audit("moved", source=did, src_abs=new, dest_abs=old, reason="undo: mix disc song put back in the disc's folder")
            pairs.append((m["new"], m["old"])); back += 1
            if m["new"] != m["old"]: _rmdir_empty(os.path.dirname(m["new"]), ruleset.folder("cd"))
        except Exception as ex:
            failed.append("track %s: %s" % (m.get("n"), str(ex)[:120]))
    src, orig = u.get("src") or "", (u.get("row") or {}).get("dest") or ""
    if src and orig and src != orig and os.path.isdir(os.path.join(ARCHIVE, src)):   # a cover or note left behind goes back too
        for f in os.listdir(os.path.join(ARCHIVE, src)):
            a, b = os.path.join(ARCHIVE, src, f), os.path.join(ARCHIVE, orig, f)
            if f != ".DS_Store" and os.path.isfile(a) and not os.path.exists(b): os.rename(a, b)
        _rmdir_empty(src, ruleset.folder("cd"))
    rec = vcd.load(did)
    if rec:
        lk = vcd.folder(rec)
        if os.path.isdir(lk):                                         # only the links and files the virtual CD made
            for f in os.listdir(lk):
                p = os.path.join(lk, f)
                if os.path.islink(p) or f in ("Virtual CD.m3u8", "READ ME - virtual CD.txt", "virtual-cd.json", ".DS_Store"): os.unlink(p)
            try: os.rmdir(lk)
            except OSError: pass
        os.replace(vcd._path(did), vcd._path(did)[:-5] + ".undone-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    if pairs:
        media.repath(pairs); _reindex([o for _, o in pairs])
    try:
        with sqlite3.connect(DISCS_DB) as dc:
            row = u.get("row") or {}
            dc.execute("UPDATE discs SET %s WHERE id=?" % ", ".join("%s=?" % k for k in DISC_ROW_KEEP), [row.get(k) for k in DISC_ROW_KEEP] + [did])
            for n, o in pairs: dc.execute("UPDATE ripped SET dest=? WHERE dest=?", (o, n))
        _cache.pop("discs", None)
    except sqlite3.Error: pass
    uiapi.library_forget()
    media.audit("virtual-cd-undone", id=did, reason="%d songs put back%s" % (back, ", %d failed" % len(failed) if failed else ""))
    if failed: raise ValueError("%d put back, but %s" % (back, "; ".join(failed[:3])))
    return "%d song%s back in %s's own folder%s; it's back in Needs you" % (back, "" if back == 1 else "s", did,
                                                                           " (%d had moved again, left where they are)" % missing if missing else "")


def api_disc_search(qs):
    """Owner typed an artist and/or album: search Deezer, iTunes and MusicBrainz by name, score every hit
    against this disc's track lengths, and keep them with the disc's other candidates (nothing is filed)."""
    import onlinelookup
    did = qs.get("id", [""])[0]
    if not DISC_RX.match(did): raise ValueError("bad disc id")
    artist, album = _clean_name(qs.get("artist", [""])[0]), _clean_name(qs.get("album", [""])[0])
    code = "".join(ch for ch in qs.get("barcode", [""])[0] if ch.isdigit())
    if not (artist or album or code): raise ValueError("type an artist, an album or the barcode to search for")
    if code and len(code) not in (12, 13):
        raise ValueError("A CD barcode has 12 digits (UPC, US) or 13 (EAN, elsewhere); that one has %d." % len(code))
    d = _disc_row(did)
    if not d: raise ValueError("unknown disc")
    found = onlinelookup.by_barcode(code, d.get("toc") or "") if code else onlinelookup.search_text(artist, album, d.get("toc") or "")
    p = os.path.join(SYSTEM, "discs", did, "online.json")
    try:
        with open(p) as f: old = json.load(f)
    except Exception: old = []
    key = lambda c: (c.get("source"), str(c.get("id")), c.get("disc", 1))
    seen = {key(c) for c in found}
    merged = found + [c for c in old if key(c) not in seen]
    merged.sort(key=lambda c: (c.get("score") is None, c.get("score") if c.get("score") is not None else 0))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f: json.dump(merged, f, indent=1)
    media.audit("disc-search", id=did, artist=artist, album=album, barcode=code, found=len(found))
    return {"ok": True, "found": len(found), "candidates": merged[:15],
            "barcode_ok": onlinelookup.barcode_ok(code) if code else None}


_review_cache = {"t": 0, "v": None}


def _heard_counts(did=None, folder=None):
    """How many songs were already recognised by sound, so Needs you can say so instead of "unidentified"."""
    try:
        if did:
            h = json.load(open(os.path.join(SYSTEM, "discs", did, "tracks-heard.json")))
        else:
            h = json.load(open(_ident_cache(folder))).get("tracks") or []
        return {"heard": sum(1 for t in h if t.get("heard")), "tried": len(h)}
    except Exception:
        return {}


def api_review(qs):
    """Everything waiting on the owner, one list: discs to name or fix, untitled tracks, look-alikes to pick,
    lost-disc tracks to check, copies waiting for approval. Cached for 10 s (the sidebar badge polls it)."""
    v = _review_cache["v"]
    if v is not None and time.time() - _review_cache["t"] < 10 and not qs.get("fresh"):
        return v
    if v is not None and not qs.get("fresh"):        # older than 10 s: answer with it now, rebuild it in the background
        if _review_lock.acquire(blocking=False):
            def rebuild():
                try: _review(qs)
                except Exception: pass
                finally: _review_lock.release()
            threading.Thread(target=rebuild, daemon=True, name="rebuild review").start()
        return v
    if not _review_lock.acquire(blocking=v is None):     # someone is already working it out: the last list
        return v
    try: return _review(qs)
    finally: _review_lock.release()


_review_lock = threading.Lock()


def _copied_n(did):
    """How many of a disc's files are copied into the archive (0 if it was never planned)."""
    try:
        import archiver as ar
        c = ar.db()
        try:
            r = c.execute("SELECT COUNT(*) FROM plan p JOIN sources s ON s.id = p.source_id WHERE s.name=? AND p.status='done' AND p.action='copy'", (did,)).fetchone()
            return r[0] if r else 0
        finally: c.close()
    except Exception: return 0


def _review(qs):
    items = []
    rows = []
    if os.path.exists(DISCS_DB):
        try: rows = dq("SELECT id, kind, state, artist, album, year, tracks, dest, notes, inserted FROM discs ORDER BY inserted DESC")
        except sqlite3.OperationalError: rows = []
    for x in rows:
        if x["state"] in ("void", "working", "rejected"): continue
        did = x["id"]
        cands = []
        try:
            with open(os.path.join(SYSTEM, "discs", did, "online.json")) as f: cands = json.load(f)
        except Exception: pass
        close = [c for c in cands if c.get("score") is not None and c["score"] < 5]
        base = {"id": did, "group": "discs", "when": x["inserted"]}
        if x["state"] in ("error", "partial", "needs-makemkv") and x["kind"] == "audio-cd" and x["dest"] and not x["artist"]:
            heard = os.path.exists(os.path.join(SYSTEM, "discs", did, "tracks-heard.json"))
            if not heard:
                items.append(dict(base, kind="disc-songs", tone="info", title="%s · songs not identified" % did,
                                  why="No release matched as a whole. Identify each song by its sound", action="songs", key_set=_acoustid_key_set()))
            items.append(dict(base, kind="disc-name", tone="warn", title="%s · %s tracks, unidentified" % (did, x["tracks"] or "?"),
                              why="Name it from what you hear, the sleeve, or the songs identified", action="name", matches=len(cands), close=len(close), **_heard_counts(did)))
        if x["state"] == "partial" and x["kind"] != "audio-cd":
            pv = _decision_preview(did)
            # every file it lists was read whole: the unreadable spots held nothing, so nothing is missing and it's finished
            if not pv["lost_n"] and not pv["waiting"] and "no files could be listed" not in (x["notes"] or "") and _copied_n(did): continue
        if x["state"] == "needs-makemkv": continue      # catalogued only: nothing you can do here (it's in History)
        if x["state"] in ("error", "partial"):
            pm = 0
            if x["state"] == "partial" and (x["kind"] or "").startswith("data"):
                try:
                    with open(os.path.join(SYSTEM, "discs", did, "incomplete.json")) as f: ij = json.load(f)
                    if ij.get("files") and "read" not in ij: pm = len(ij["files"])
                except (OSError, ValueError):
                    pass
            if pm:      # listed before partly read files were planned: adding them is a job you can do here
                items.append(dict(base, kind="disc-fix", stable="partly-%d" % pm, tone="warn", usable=True,
                                  title="%s · %d partly read file%s to add" % (did, pm, "" if pm == 1 else "s"),
                                  why=(x["notes"] or x["state"])[:200], detail=x["notes"] or "", action="disc")); continue
            rp = _read_pct(did) if x["state"] == "error" and (x["kind"] or "").startswith("data") else None
            if rp:      # stopped part-way, but most of it was read: listing what was read is a job you can do here
                items.append(dict(base, kind="disc-fix", stable=x["state"], tone="warn", usable=True,
                                  title="%s · %s%% read — list the files that were read" % (did, ("%.1f" % rp).rstrip("0").rstrip(".")),
                                  why=(x["notes"] or x["state"])[:200], detail=x["notes"] or "", action="disc")); continue
            items.append(dict(base, kind="disc-fix", stable=x["state"], tone="bad", title={"partial": "%s partly read — put it back in to read the rest", "needs-makemkv": "%s catalogued only (Blu-ray needs MakeMKV)"}.get(x["state"], "%s couldn't be read") % did,
                              why=(x["notes"] or x["state"])[:200], detail=x["notes"] or "", action="disc")); continue
        if x["kind"] == "audio-cd" and x["dest"] and not x["artist"]:
            heard = None
            try: heard = json.load(open(os.path.join(SYSTEM, "discs", did, "tracks-heard.json")))
            except Exception: pass
            if heard is None:
                items.append(dict(base, kind="disc-songs", tone="info", title="%s · songs not identified" % did,
                                  why="No release matched as a whole. It may be a mix or a burned disc: identify each song by its sound",
                                  action="songs", key_set=_acoustid_key_set()))
            why = ("%d possible match%s found online — pick one" % (len(cands), "es" if len(cands) != 1 else "")) if cands \
                else "No ID service knew it — search by name, or type it from the sleeve"
            items.append(dict(base, kind="disc-name", tone="warn", title="%s · %s tracks, unidentified" % (did, x["tracks"] or "?"),
                              why=why, action="name", matches=len(cands), close=len(close), **_heard_counts(did))); continue
        if x["state"] == "review":
            if x["kind"] == "audio-cd":
                rp = re.search(r"read problems on track\(s\) ([\d, ]+)", x["notes"] or "")
                why = ("Some tracks had read problems: listen to track%s %s. The name came from a close match — check it too"
                       % ("s" if "," in rp.group(1) else "", rp.group(1).strip())) if rp else \
                      "Identified by a close match or by the sound of its songs, not an exact disc ID — check the name"
                items.append(dict(base, kind="disc-check", tone="warn", title="%s · %s — %s" % (did, x["artist"] or "?", x["album"] or "?"),
                                  why=why, action="name", weak=bool(rp)))
            elif not x["notes"] and (_decision_preview(did)["waiting"] or _copied_n(did)):
                pass    # a data disc read cleanly: its copy plan is the to-do (its own card), and once copied it's finished
            else:
                items.append(dict(base, kind="disc-check", tone="warn", title="%s · %s" % (did, (x["kind"] or "disc").replace("-", " ")),
                                  why=(x["notes"] or ("Backed up, but not every step checked out — play it to check, or look at the log" if x["kind"] == "video-dvd"
                                                      else "Read cleanly, but nothing on it could be copied — set it aside, or look at the log"))[:200],
                                  detail=x["notes"] or "", action="disc"))
            continue
        if x["kind"] == "audio-cd" and x["dest"]:
            folder = os.path.join(ARCHIVE, x["dest"])
            try: fl = [f for f in os.listdir(folder) if f.endswith(".flac")]
            except Exception: fl = []
            untitled = [f for f in fl if re.match(r"^\d\d - Track \d+\.flac$", f)]
            # a disc filed as a mix or as floating songs is finished: songs nobody could name are floating songs
            # (Library › Floating songs / Unknown songs), not a to-do that never goes away
            if untitled and (x["dest"].startswith("%s/%s/" % (ruleset.folder("cd"), LOOSE_FOLDER)) or os.path.isfile(os.path.join(SYSTEM, "discs", did, "virtual-cd.json"))):
                untitled = []
            if untitled:
                items.append(dict(base, kind="disc-titles", tone="info", title="%s · %s — %s" % (did, x["artist"], x["album"]),
                                  why="%d of %d tracks have no title yet" % (len(untitled), len(fl)), action="name"))
    try:
        disc_dests = {x["dest"] for x in rows if x.get("dest")}
        unid = re.compile(r"^(unknown|various unknown|untitled|audio cd|track \d|_unidentified)", re.I)
        try: ic = media.db(ro=True)
        except sqlite3.Error: ic = None
        tidy_n = {}
        for a in uiapi.api_library(None)["albums"]:
            if a.get("path") in disc_dests or not a.get("tracks"): continue
            if a["path"].split("/")[-1] in ("Unknown album", "Floating songs"): continue      # songs with no album: named, listed in Unknown songs
            if not (not a.get("artist") or unid.match(a.get("artist") or "") or re.match(r"^(unknown|untitled|audio cd)", a.get("album") or "", re.I)): continue
            # The folder's name says "unidentified", but the songs' own tags decide: names applied from Identify count.
            songs = ic.execute("SELECT path, artist, title FROM items WHERE folder=? AND type='music'", (a["path"],)).fetchall() if ic else []
            unnamed = [r for r in songs if not (r["artist"] or "").strip() or unid.match(r["artist"] or "") or not (r["title"] or "").strip()
                       or re.match(r"^(track ?\d+|audio track ?\d*)$", r["title"] or "", re.I)]
            total = len(songs) or a["tracks"]; left = len(unnamed) if songs else a["tracks"]
            m = re.search(r"/_Unidentified/((?:CD|DVD|BD)-\d+)(/|$)", a["path"]); disc = m.group(1) if m else ""
            base = {"id": a["path"], "group": "library", "tone": "info", "when": a.get("added"), "disc": disc}
            name = a["path"].split("/")[-1]
            if left:
                items.append(dict(base, kind="lib-songs", action="lib", key_set=_acoustid_key_set(), **_heard_counts(folder=a["path"]),
                                  title="%s · %s with no name" % (name, ("%d of %d songs" % (left, total)) if left < total else "%d song%s" % (total, "" if total == 1 else "s")),
                                  why="In the library under %s. Identify each song by its sound, then apply the names" % "/".join(a["path"].split("/")[:-1])))
            named = [r for r in songs if r not in unnamed]
            if named and disc:
                if disc not in tidy_n:
                    try: tidy_n[disc] = {r["dest"] for r in _tidy_rows(disc)[0]}
                    except Exception: tidy_n[disc] = set()
                ready = [r for r in named if r["path"] in tidy_n[disc]]
                if not ready: continue
                odd = []                     # the sound named a different song than the file name: the owner should look before filing
                for r in ready:
                    fn = set(re.findall(r"[a-z0-9]{3,}", re.sub(r"^\d+\s*[-.]?\s*", "", os.path.splitext(r["path"].split("/")[-1])[0]).lower()))
                    tt = set(re.findall(r"[a-z0-9]{3,}", (r["title"] or "").lower()))
                    if fn and tt and not (fn & tt): odd.append("“%s” was heard as %s — %s" % (r["path"].split("/")[-1], r["artist"], r["title"]))
                items.append(dict(base, kind="lib-file", action="tidy", tone="warn" if odd else "info",
                                  title="%s · %d song%s named, not filed yet" % (name, len(ready), "" if len(ready) == 1 else "s"),
                                  why="They have their names, but they still sit in the _Unidentified folder of %s. Filing moves them, inside the archive, "
                                      "into their artists' album folders. You see where each one goes first." % disc,
                                  odd=odd[:5]))
        if ic: ic.close()
    except Exception:
        pass
    try:
        for d in lost.status()["discs"]:
            s = d.get("summary", {})
            if s.get("check"):
                items.append({"id": d["id"], "group": "lost", "kind": "lost-check", "tone": "warn", "action": "lost",
                              "title": "%s · %s" % (d["id"], d.get("title", "")),
                              "why": "%d possible match%s to check" % (s["check"], "es" if s["check"] > 1 else "")})
            if s.get("subscription"):
                items.append({"id": d["id"], "group": "lost", "kind": "lost-accept", "tone": "info", "action": "lost",
                              "title": "%s · %s — %d%% recovered" % (d["id"], d.get("title", ""), d.get("pct", 0)),
                              "why": "%d track%s on Apple Music — accept them to count as recovered" % (s["subscription"], "s" if s["subscription"] > 1 else "")})
            if s.get("unchecked"):
                items.append({"id": d["id"], "group": "lost", "kind": "lost-unchecked", "tone": "info", "action": "lost",
                              "title": "%s · %s" % (d["id"], d.get("title", "")),
                              "why": "%d track%s not looked up yet" % (s["unchecked"], "s" if s["unchecked"] > 1 else "")})
    except Exception:
        pass
    try:                                     # Archive check: a file changed on its own, or went missing
        import integrity as _I, hashlib
        for pr in _I.problems():
            nsfw = ruleset.in_nsfw(pr["rel"])
            name = "A private file" if nsfw else pr["rel"].split("/")[-1]
            iid = "check:" + hashlib.sha1(pr["rel"].encode()).hexdigest()[:10]     # no file names (private ones) in ids
            items.append({"id": iid, "group": "archive", "kind": "archive-" + pr["state"], "tone": "bad", "action": "archive",
                          "when": pr.get("since"), "title": "%s %s" % (name, "may be damaged" if pr["state"] == "damaged" else "is missing from the archive"),
                          "why": ("Its content changed but nothing wrote to it. " if pr["state"] == "damaged" else "Not found where it was, and it didn't go to the Trash. ")
                                 + ("" if nsfw else "In " + "/".join(pr["rel"].split("/")[:-1]) + ". ") + "See System › Archive check."})
    except Exception:
        pass
    try:                                     # network access on, but no owner passphrase: phones can't sign in as the owner
        if _net_settings()["enabled"] and not people.owner_set():
            items.append({"id": "Owner passphrase", "group": "people", "kind": "owner-pass", "tone": "warn", "action": "owner-pass", "when": None,
                          "title": "Set your owner passphrase to use the whole app from your phone",
                          "why": "Network access is on, but there's no owner passphrase yet, so your phone's sign-in page only offers listeners. "
                                 "Set one here, then pick Owner on the phone."})
    except Exception: pass
    try: items += _plugins_asking()            # a plugin that's on asks for more since an update
    except Exception: pass
    try: items += _home_https_cards()          # the secure address at home: renewal failed, or the home address moved
    except Exception: pass
    try: items += _songs_marked_wrong()         # songs the owner said "Not sure" about, one card
    except Exception: pass
    try:                                     # Arkstead's Trash: say so 3 days before anything is deleted for good
        import decisions as _D
        soon = _D.due_soon()
        if soon:
            first = min(x["days_left"] for x in soon)
            items.append({"id": "Trash", "group": "trash", "kind": "trash-soon", "tone": "warn", "action": "trash",
                          "when": None, "title": "%d item%s in Arkstead's Trash deleted for good %s" % (len(soon), "" if len(soon) == 1 else "s",
                                   "today" if first <= 0 else "tomorrow" if first == 1 else "in %d days" % first),
                          "why": "Restore or keep longer in System › Trash · " + ", ".join("a private item" if "NSFW" in (x["orig"] + (x.get("came_from") or "")) else x["name"] for x in soon[:3]) + (" and %d more" % (len(soon) - 3) if len(soon) > 3 else "")})
    except Exception:
        pass
    try:                                     # duplicate songs found by the archive check (Needs you › Duplicate songs)
        import dupscan
        dr = dupscan.results()
        if dr["groups"]:
            n = len(dr["groups"])
            items.append({"id": "Duplicate songs", "group": "archive", "kind": "lib-dups", "tone": "warn", "action": "dups", "when": dr.get("scanned"),
                          "title": "Duplicate songs · %d song%s kept more than once" % (n, "" if n == 1 else "s"),
                          "why": "The same recording is in the archive under different names. Compare them and keep one, or keep all"})
    except Exception:
        pass
    import hashlib
    dis = _review_dismissed()
    shown, cleared = [], []
    for it in items:
        # a changed problem shows again; a kept disc stays kept while its state is the same (a re-read changing the % doesn't bring it back)
        old = "%s:%s:%s" % (it["kind"], it["id"], hashlib.sha1((it.get("why") or "").encode()).hexdigest()[:8])
        st = it.pop("stable", None)
        it["key"] = "%s:%s:%s" % (it["kind"], it["id"], hashlib.sha1(("state:" + st).encode()).hexdigest()[:8]) if st else old
        d = dis.get(it["key"]) if it.get("usable") else (dis.get(it["key"]) or dis.get(old))   # a new job on a kept disc shows again
        if d: cleared.append(dict(it, cleared=d)); continue
        shown.append(it)
    items = shown
    counts = {}
    for it in items: counts[it["group"]] = counts.get(it["group"], 0) + 1
    v = {"items": items, "count": len({(it.get("group"), it["id"]) for it in items}), "counts": counts, "cleared": cleared,   # things (a disc, a source), not notices
         "urgent": sum(1 for it in items if it["tone"] in ("bad", "warn"))}
    _review_cache.update(t=time.time(), v=v)
    return v


def _plugins_asking():
    """One card per plugin that's on and asks for more than was approved (a new version). Approve… or Turn off finishes
    it, and neither makes another card: approving gives exactly what it asks for now, off asks for nothing."""
    import plugins
    out = []
    for p in plugins.listing()["plugins"]:
        if p["status"] != "on" or not p.get("asks_more"): continue
        new = p["setup"]["new"]
        out.append({"id": p["name"], "group": "plugins", "kind": "plugin-perms", "tone": "warn", "action": "plugin", "plugin": p["id"],
                    "when": None, "title": "%s wants to use more" % p["name"],
                    "why": "Since its update it also asks to %s. Until you approve, those parts of %s don't work." % (
                        ", ".join(new[:-1]) + " and " + new[-1] if len(new) > 1 else (new[0] if new else "do more"), p["name"]),
                    "perms": new})
    return out


REVIEW_DISMISSED = os.path.join(SYSTEM, "review-cleared.json")


def _review_dismissed():
    try:
        with open(REVIEW_DISMISSED) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def api_review_post(body):
    """Accept a failed/partial disc as it is, clear a notice, or bring one back. Only hides the notice:
    disc records, files and the audit log are untouched (a re-inserted disc still retries what's missing)."""
    a, keys = body.get("action"), body.get("keys") or ([body["key"]] if body.get("key") else [])
    if a not in ("accept", "clear", "restore", "unnamed", "fine") or not keys: raise ValueError("unknown action")
    cur = {it["key"]: it for it in api_review({"fresh": ["1"]})["items"]}
    d = _review_dismissed()
    n = 0; logged = []
    import decisions as D
    for k in keys:
        if a == "restore":
            if d.pop(k, None) is not None: n += 1; media.audit("review-restored", source=k.split(":")[1])
            continue
        it = cur.get(k)
        if not it: continue
        if a == "accept" and it["kind"] != "disc-fix": raise ValueError("only a disc that didn't finish can be accepted as it is")
        if a == "unnamed" and it["kind"] not in ("lib-songs", "disc-titles"): raise ValueError("only songs with no name can be kept unnamed")
        if a == "fine":
            if it["kind"] != "disc-check": raise ValueError("only a disc that's waiting for a check can be marked fine")
            row = _disc_row(it["id"]) or {}
            dc = sqlite3.connect(DISCS_DB)
            try:
                if dc.execute("UPDATE discs SET state='done' WHERE id=? AND state='review'", (it["id"],)).rowcount != 1: raise ValueError("%s isn't waiting for a check" % it["id"])
                dc.commit()
            finally: dc.close()
            _cache.pop("discs", None)
            what = "The name is right" if it.get("action") == "name" else "It's fine"
            media.audit("disc-checked", source=it["id"], reason="%s — %s" % (what, it["title"]))
            logged.append(D.log("disc-fine", it["id"], what, "“%s” marked done · nothing moved" % it["title"], {"prev_state": row.get("state") or "review"})["id"])
            n += 1; continue
        d[k] = {"action": a, "at": dt.datetime.now().isoformat(timespec="seconds"), "title": it["title"], "why": it.get("why")}
        media.audit({"accept": "review-accepted", "unnamed": "review-kept-unnamed"}.get(a, "review-cleared"), source=it["id"],
                    reason="%s — %s" % (it["title"], (it.get("why") or "")[:160]))
        if a == "accept":
            pv = _decision_preview(it["id"])
            txt = ("%d file%s may be missing" % (pv["lost_n"], "" if pv["lost_n"] == 1 else "s") if pv["lost_n"] else "some parts may be missing") + " · still retried on re-insert"
            logged.append(D.log("keep-read", it["id"], "Kept what was read", txt, {"keys": [k]})["id"])
        elif a == "unnamed":
            if it["kind"] == "disc-titles":
                logged.append(D.log("keep-unnamed", it["id"], "Kept tracks untitled", "“%s” · they keep their Track NN names · nothing moved" % it["title"], {"keys": [k]})["id"])
            else:
                logged.append(D.log("keep-unnamed", it["id"], "Kept songs unnamed", "“%s” · they stay in Library › Unknown songs · nothing moved" % it["title"], {"keys": [k]})["id"])
        else:
            logged.append(D.log("hide", it["id"], "Hid a notice", "“%s” hidden · nothing moved" % it["title"], {"keys": [k]})["id"])
        n += 1
    tmp = REVIEW_DISMISSED + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, REVIEW_DISMISSED)
    if a == "restore":
        for e in D.entries():
            if not e["undone_at"] and set(e["undo"].get("keys") or []) & set(keys): D.mark_undone(e["id"], "brought back")
    _review_cache["v"] = None
    return {"n": n, "decisions": logged}


AUDIO_EXT = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wma", ".mp2", ".mpa")
IDENT_DIR = os.path.join(SYSTEM, "status", "identify")


def _arch_path(rel):
    full = os.path.realpath(os.path.join(ARCHIVE, str(rel or "").strip("/")))
    if not full.startswith(os.path.realpath(os.path.join(ARCHIVE, ruleset.folder("music"))) + os.sep): raise ValueError("only music in the archive can be identified")
    return full


def _ident_cache(folder_rel):
    import hashlib
    return os.path.join(IDENT_DIR, hashlib.sha1(folder_rel.encode()).hexdigest()[:16] + ".json")


def api_identify(body):
    """Read-only: fingerprint the songs in one archive music folder (or the given files) with AcoustID.
    Results are kept per folder so Review can show them again; nothing is written to the music."""
    import fingerprint
    key = fingerprint.api_key()
    act = body.get("action") or "listen"
    folder_rel = str(body.get("path") or "").strip("/")
    full = _arch_path(folder_rel)
    cache = _ident_cache(folder_rel)
    if act == "results":
        try: return json.load(open(cache))
        except Exception: return {"path": folder_rel, "tracks": None}
    if act == "apply":
        r = _identify_apply(folder_rel, full, body.get("items") or [], bool(body.get("song_only")))
        if r.get("applied") and not body.get("song_only"):      # songs first: a named song is filed like any other song
            r["filed"] = _file_floating(folder_rel, [str(it.get("file") or "") for it in body.get("items") or []]) \
                if folder_rel.endswith(("/" + LOOSE_FOLDER, "/Floating songs")) else _file_named(folder_rel)
        if body.get("rest_unknown"):                             # the owner chose Unknown for every song left: finish the card now
            try:
                for it in api_review({"fresh": ["1"]})["items"]:
                    if it["kind"] == "lib-songs" and it["id"] == folder_rel:
                        r["decisions"] = api_review_post({"action": "unnamed", "key": it["key"]}).get("decisions") or []
            except Exception as e:
                r["unknown_error"] = str(e)[:200]
        return r
    if act == "file":                                            # songs named earlier, still in _Unidentified
        return {"ok": True, "filed": _file_named(folder_rel)}
    if not key: return {"state": "no-key"}
    files = sorted(f for f in os.listdir(full) if f.lower().endswith(AUDIO_EXT) and not f.startswith(".")) if os.path.isdir(full) else []
    only = set(body.get("files") or [])
    out = []
    for f in files[:120]:
        if only and f not in only: continue
        try:
            dur, fp = fingerprint.fpcalc(os.path.join(full, f))
            cs = fingerprint.candidates(fingerprint.acoustid_lookup(key, dur, fp))
        except Exception as e:
            msg = str(e)
            if "client" in msg.lower() or "api key" in msg.lower(): return {"state": "bad-key", "error": msg[:200]}
            out.append({"file": f, "error": msg[:200]}); continue
        cs = [c for c in cs if c.get("title") and c["score"] >= 0.5]
        if not cs: out.append({"file": f, "heard": None}); continue
        best = max(c["score"] for c in cs); ttl = max(cs, key=lambda x: x["score"])["title"]
        top = sorted([c for c in cs if c["score"] >= best - 0.02 and c["title"] == ttl],
                     key=lambda c: (0 if (c.get("type") == "Album" and not c.get("secondary")) else 1, c.get("year") or "9999"))
        c = top[0]
        out.append({"file": f, "heard": {"title": c["title"], "artist": c["artist"], "album": c.get("album"), "album_artist": c.get("album_artist"),
                                         "year": c.get("year"), "track": c.get("track"), "score": round(best, 2)}})
    old = {}
    try: old = {t["file"]: t for t in json.load(open(cache)).get("tracks") or []}
    except Exception: pass
    old.update({t["file"]: t for t in out})
    res = {"path": folder_rel, "at": dt.datetime.now().isoformat(timespec="seconds"), "tracks": sorted(old.values(), key=lambda t: t["file"])}
    os.makedirs(IDENT_DIR, exist_ok=True)
    with open(cache, "w") as f: json.dump(res, f, indent=1)
    heard = sum(1 for t in out if t.get("heard"))
    media.audit("identify-songs", source=folder_rel, reason="%d of %d songs recognised by sound" % (heard, len(out)))
    _review_cache["v"] = None
    return dict(res, state="ok", heard=heard, total=len(out))


def _file_floating(folder_rel, files):
    """A floating song (Music/<shelf>/<Artist>/Floating songs) that was just given an album goes into that album now,
    through the same filing as the Floating songs check. Songs left without an album stay floating with their new names."""
    want = {"%s/%s" % (folder_rel.rstrip("/"), os.path.basename(f)) for f in files if f}
    if not want: return 0
    srcs = {r["name"] for r in q("SELECT DISTINCT s.name FROM plan p JOIN sources s ON s.id=p.source_id WHERE p.status='done' AND p.dest IN (%s)"
                                  % ",".join("?" * len(want)), *sorted(want))}
    moved = 0
    for src in sorted(srcs):
        for _ in range(600):
            if _tidy_job.get("state") != "running": break
            time.sleep(1)
        else:
            break
        rows = {r["id"]: r for r in _tidy_rows(src)[0]}
        keep = {i for i, r in rows.items() if r["dest"] in want and r.get("album")}
        if not keep: continue
        _tidy_job.clear(); _tidy_job.update(state="running", source=src, phase="moving", done=0, total=len(keep), moved=0, tagged=0, failed=[], started=time.time())
        _tidy_run(src, rows, keep, {})
        moved += _tidy_job.get("moved", 0)
    return moved


def _file_named(folder_rel):
    """Songs first: the named songs of a data disc's _Unidentified folder go to their own artist/album folders (each
    song by its own name and album; one folder may hold several albums). Uses the same filing as Library › Sort
    (moves inside the archive, audit-logged, audio checked by the tag writer). Returns how many were filed."""
    m = re.search(r"(?:^|/)_Unidentified/((?:CD|DVD|BD)-\d+)(/|$)", folder_rel)
    if not m: return 0
    disc, pre = m.group(1), folder_rel.rstrip("/") + "/"
    for _ in range(600):                                         # another filing is running: wait its turn (up to 10 min)
        if _tidy_job.get("state") != "running": break
        time.sleep(1)
    else:
        return 0
    rows = {r["id"]: r for r in _tidy_rows(disc)[0]}
    keep = {i for i, r in rows.items() if r["dest"].startswith(pre) and "/" not in r["dest"][len(pre):]}
    if not keep: return 0
    _tidy_job.clear(); _tidy_job.update(state="running", source=disc, phase="moving", done=0, total=len(keep), moved=0, tagged=0, failed=[], started=time.time())
    _tidy_run(disc, rows, keep, {})
    return _tidy_job.get("moved", 0)


def _identify_apply(folder_rel, full, items, song_only=False):
    """Write the owner-approved names into the archive copies as tags. Audio is checked unchanged by retag.write_tags;
    file names and folders are left as they are; every file is in the audit log."""
    import retag
    done, failed = [], []
    for it in items[:200]:
        f = os.path.basename(str(it.get("file") or ""))
        p = os.path.join(full, f)
        if not f or not os.path.isfile(p): failed.append({"file": f, "error": "not found"}); continue
        keys = (("Title", "title"), ("Artist", "artist")) if song_only else (("Title", "title"), ("Artist", "artist"), ("Album", "album"), ("AlbumArtist", "album_artist"), ("Year", "year"), ("Track", "track"))
        tags = {k: _clean_name(it.get(v)) for k, v in keys if str(it.get(v) or "").strip()}
        if re.match(r"^(various( artists)?|va|v\.a\.)$", tags.get("AlbumArtist", ""), re.I):
            tags["AlbumArtist"] = tags.get("Artist", "")       # a compilation's "Various Artists" would hide who sings it
        if not tags.get("AlbumArtist"): tags.pop("AlbumArtist", None)
        if not tags.get("Title"): failed.append({"file": f, "error": "no title"}); continue
        try:
            h = retag.write_tags(p, tags)
            done.append(f)
            media.audit("identify-applied", source=folder_rel, dest_abs=p, sha256=h, tags=tags, by="owner (web UI)")
        except Exception as e:
            failed.append({"file": f, "error": str(e)[:200]})
    _review_cache["v"] = None
    _reindex([os.path.join(folder_rel, f) for f in done])
    return {"ok": True, "applied": len(done), "failed": failed}


def _reindex(rels):
    """Tag writes keep the file's date, so the search index wouldn't notice them: re-read these rows now."""
    if not rels: return
    try:
        c = media.db()
        for rel in rels:
            r = media.row_for(rel, os.stat(os.path.join(ARCHIVE, rel)))
            old = c.execute("SELECT added FROM items WHERE path=?", (rel,)).fetchone()
            if old and old[0]: r["added"] = old[0]            # a tag write isn't an arrival
            c.execute("INSERT OR REPLACE INTO items(%s) VALUES(%s)" % (",".join(media.COLS), ",".join("?" * len(media.COLS))), [r[k] for k in media.COLS])
        c.commit(); c.close()
    except Exception:
        pass


def api_unknown_songs(qs):
    """Every song in the music library nobody has named yet: artist Unknown or empty, or a 'Track 7' title.
    Grouped by folder, with any earlier listening results, so they can be identified later (AcoustID now, more services later).
    Discs still waiting to be named are left to Needs you. NSFW is never listed."""
    rows = []
    want = str((qs.get("folder") or [""])[0] or "").strip("/")      # "Identify songs…" on any album: list all of its songs
    if want: _arch_path(want)
    try:
        c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "index.db"), uri=True, timeout=10); c.row_factory = sqlite3.Row
        rows = [dict(r) for r in c.execute("""SELECT path, folder, name, title, artist, album, track, duration FROM items
            WHERE type='music' AND COALESCE(nsfw,0)=0 AND (artist IS NULL OR TRIM(artist)='' OR LOWER(TRIM(artist)) IN ('unknown','unknown artist','[unknown]','?')
              OR title IS NULL OR TRIM(title)='' OR title GLOB 'Track [0-9]*' OR artist GLOB '_*' OR folder = ?) ORDER BY folder, track, name""", (want,))]
        c.close()
    except sqlite3.Error:
        pass
    waiting = set()
    if os.path.exists(DISCS_DB):
        try: waiting = {x["dest"] for x in dq("SELECT dest, artist FROM discs WHERE dest IS NOT NULL AND state NOT IN ('void','rejected')") if not x["artist"]}
        except sqlite3.OperationalError: pass
    groups = {}
    for r in rows:
        if (r["folder"] in waiting and r["folder"] != want) or not r["folder"].startswith(ruleset.folder("music") + "/"): continue
        groups.setdefault(r["folder"], []).append(r)
    out = []
    for folder, songs in groups.items():
        heard = {}
        try: heard = {t["file"]: t for t in json.load(open(_ident_cache(folder))).get("tracks") or []}
        except Exception: pass
        un = "/_Unidentified/" in folder + "/"
        out.append({"folder": folder, "album": (" / ".join(folder.split("/_Unidentified/", 1)[1].split("/")) if un else songs[0].get("album") or folder.split("/")[-1]),
                    "why": "came in unidentified" if un else "picked to identify" if folder == want else "no name yet",
                    "songs": [dict(file=os.path.basename(x["path"]), path=x["path"], title=x["title"] or "", artist=x["artist"] or "", track=x["track"],
                                   seconds=round(x["duration"] or 0), heard=(heard.get(os.path.basename(x["path"])) or {}).get("heard"), tried=os.path.basename(x["path"]) in heard) for x in songs]})
    return {"groups": out, "count": sum(len(g["songs"]) for g in out), "key_set": _acoustid_key_set()}


GET.update({"/api/perf-stats": perfstats.stats, "/api/perf-runs": perfstats.runs, "/api/perf-run": perfstats.run, "/api/perf-profile": perfstats.profile, "/api/perf-tv": perfstats.tv_stats})
POST.update({"/api/perf": perfstats.save})
GET.update({"/api/discinfo": api_discinfo, "/api/disc-search": api_disc_search, "/api/review": api_review, "/api/unknown-songs": api_unknown_songs})
POST.update({"/api/review": api_review_post, "/api/identify": api_identify})
_disc_name_core = api_disc_name
def api_disc_name(body):
    """Name a disc (above); with rest_unknown the owner chose Unknown for every track left, so its titles card is finished too."""
    r = _disc_name_core(body)
    if body.get("rest_unknown"):
        try:
            for it in api_review({"fresh": ["1"]})["items"]:
                if it["kind"] == "disc-titles" and it["id"] == body.get("id"):
                    dd = api_review_post({"action": "unnamed", "key": it["key"]}).get("decisions") or []
                    if isinstance(r, dict): r["decisions"] = (r.get("decisions") or []) + dd
        except Exception as e:
            if isinstance(r, dict): r["unknown_error"] = str(e)[:200]
    return r


POST.update({"/api/disc-name": api_disc_name})


# ---------------------------------------------------------------- mirror drives (second copy)
import mirror
import lost  # noqa: E402


def api_mirror(qs):
    return mirror.status()


def api_mirror_post(body):
    a = body.get("action")
    if a == "save": return mirror.upsert(body)
    if a == "forget": return mirror.forget(body["id"])
    if a == "plan":
        jid = "plan-" + body["id"]
        def go():
            try: mirror.jobs[jid] = {"id": jid, "mirror": body["id"], "plan": True, "running": False, "result": mirror.summary(mirror.plan(body["id"]))}
            except Exception as e: mirror.jobs[jid] = {"id": jid, "mirror": body["id"], "plan": True, "running": False, "error": str(e)}
        mirror.jobs[jid] = {"id": jid, "mirror": body["id"], "plan": True, "running": True}
        threading.Thread(target=go, daemon=True).start()
        return {"job": jid}
    if a == "run": return mirror.run(body["id"])
    if a == "stop": return mirror.stop(body["id"])
    if a == "verify": return mirror.verify(body["id"], int(body.get("n") or 200))
    if a == "eject": return mirror.eject(body["id"])
    raise ValueError("unknown action")


def api_mirror_job(qs):
    j = mirror.jobs.get(qs.get("id", [""])[0])
    return {k: v for k, v in (j or {}).items() if k != "stop"}


GET.update({"/api/mirror": api_mirror, "/api/mirrorjob": api_mirror_job})
POST.update({"/api/mirror": api_mirror_post})


GET.update({"/api/mcp": api_mcp})
POST.update({"/api/mcp": api_mcp_post})


_GZ = {}     # page ETag -> gzipped bytes


def _gzip(data):
    import gzip
    return gzip.compress(data, 5)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"          # keep the connection open between calls (every response says its length)
    def log_message(self, *a): pass

    def _gz_ok(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "")

    def _send(self, code, body, ctype="application/json", tag=False):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        etag = None
        if tag and code == 200:            # "nothing changed" costs a few bytes instead of the whole answer
            import hashlib
            etag = '"j%s"' % hashlib.blake2b(data, digest_size=10).hexdigest()
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304); self.send_header("ETag", etag); self.send_header("Cache-Control", "no-cache")
                if getattr(self, "_timing", None): self.send_header("Server-Timing", self._timing); self._timing = None
                self.send_header("Content-Length", "0"); self.end_headers(); return
        gz = len(data) > 1400 and self._gz_ok()
        if gz:
            z = _GZ.get(etag) if etag else None       # many tabs asking for the same answer: compress it once
            if z is None:
                z = _gzip(data)
                if etag:
                    if len(_GZ) > 400: _GZ.clear()
                    _GZ[etag] = z
            data = z
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if getattr(self, "_cookie", None): self.send_header("Set-Cookie", self._cookie); self._cookie = None
        if getattr(self, "_timing", None): self.send_header("Server-Timing", self._timing); self._timing = None
        self.send_header("Cache-Control", "no-cache" if etag else "no-store")
        if etag: self.send_header("ETag", etag)
        if gz: self.send_header("Content-Encoding", "gzip"); self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
        return len(data)

    def _send_file_cached(self, path, ctype, max_age=86400, revalidate=False, headers=None):
        """Static-ish files (page, covers, previews): the browser keeps them and only asks "changed?" (304)."""
        st = os.stat(path)
        tag = '"%x-%x"' % (int(st.st_mtime), st.st_size)
        cc = "private, no-cache" if revalidate else "private, max-age=%d" % max_age
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304); self.send_header("ETag", tag); self.send_header("Cache-Control", cc); self.send_header("Content-Length", "0"); self.end_headers(); return
        gz = ctype.startswith("text/") and self._gz_ok()
        if gz and (path, tag) in _GZ: data = _GZ[(path, tag)]
        else:
            with open(path, "rb") as f: data = f.read()
            if gz:
                data = _gzip(data)
                for k in [k for k in _GZ if k[0] == path]: _GZ.pop(k, None)
                _GZ[(path, tag)] = data
        self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data)))
        if gz: self.send_header("Content-Encoding", "gzip"); self.send_header("Vary", "Accept-Encoding")
        self.send_header("ETag", tag); self.send_header("Cache-Control", cc)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)

    def _send_missing(self, msg):
        """'No preview / no cover' is remembered by the browser for an hour instead of being asked again and again."""
        data = json.dumps({"error": msg}).encode()
        self.send_response(404); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600"); self.end_headers(); self.wfile.write(data)

    def _stream(self, path):
        """Send a file with HTTP Range support so audio/video can seek. Read-only."""
        st = os.stat(path); size = st.st_size
        ctype = PLAY_TYPES.get(path.rsplit(".", 1)[-1].lower(), "application/octet-stream")
        etag = '"m%x-%x"' % (int(st.st_mtime), size)
        start, end = 0, size - 1
        rng = self.headers.get("Range") or ""
        if rng and self.headers.get("If-Range") not in (None, etag): rng = ""      # the file changed: send it whole
        if not rng and self.headers.get("If-None-Match") == etag:
            self.send_response(304); self.send_header("ETag", etag); self.send_header("Content-Length", "0"); self.end_headers(); return
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end: 
                self.send_response(416); self.send_header("Content-Range", "bytes */%d" % size); self.send_header("Content-Length", "0"); self.end_headers(); return
            self.send_response(206); self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype); self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1)); self.send_header("ETag", etag)
        self.send_header("Cache-Control", "private, max-age=86400")     # seeking back or replaying doesn't fetch it again
        self.end_headers()
        with open(path, "rb") as f:
            try: self.connection.sendfile(f, start, end - start + 1)  # the kernel copies file to socket, no Python loop
            except (BrokenPipeError, ConnectionResetError, TimeoutError): self.close_connection = True

    def _peer(self): return (self.client_address[0] or "").replace("::ffff:", "")

    def _proxied(self):
        """True when the request came through a proxy on this Mac (Tailscale Serve): it's from another device."""
        return request_is_proxied(self._peer(), self.headers)

    def _ip(self):
        """The asking device's address: for a request through Tailscale Serve, the phone's, not the proxy's."""
        return client_ip(self._peer(), self.headers)

    def _https(self):
        """True when this request came over https: the secure address at home (its own TLS listener), or Tailscale
        Serve's https address passed on by the proxy on this Mac."""
        if getattr(self.server, "secure", False): return True
        return self._proxied() and ((self.headers.get("X-Forwarded-Proto") or "").lower() == "https"
                                    or (self.headers.get("Host") or "").split(":")[0].lower().rstrip(".").endswith(".ts.net"))

    def _on_this_mac(self):
        """True when the request comes from this Mac itself (Finder and "open in…" only make sense here).
        A request that a proxy on this Mac passed on (Tailscale Serve) also comes from 127.0.0.1, but it's from
        another device, so it never counts."""
        return request_is_local(self._peer(), self.headers, _own_ips())

    def _host_ok(self):
        h = (self.headers.get("Host") or "").split(":")[0].lower().rstrip(".")
        if h in ("127.0.0.1", "localhost"): return True
        # Through Tailscale Serve (Use Arkstead away from home): the Mac's own https name on the tailnet.
        if h.endswith(".ts.net") and self._proxied() and (h == _ts_host() or not _ts_host()): return True
        if getattr(self.server, "secure", False) and h == HOME_HTTPS["name"]: return True     # the secure address at home, on its own listener
        # On the local network listener, also this Mac's own names and plain IP addresses. A web page
        # elsewhere can't make a browser send those, so the DNS-rebinding guard still holds.
        if not LAN["srv"]: return False
        return h in _lan_names() or (bool(getattr(self.server, "lan", False)) and bool(re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", h)))

    def _sid(self):
        from http.cookies import SimpleCookie
        try: c = SimpleCookie(self.headers.get("Cookie") or "")
        except Exception: return None
        return c[people.COOKIE].value if people.COOKIE in c else None

    def _set_session(self, sid, expires):
        if sid is None:
            self._cookie = "%s=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0%s" % (people.COOKIE, "; Secure" if self._https() else ""); return
        age = max(60, int((expires - dt.datetime.now()).total_seconds()))
        self._cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d%s" % (people.COOKIE, sid, age, "; Secure" if self._https() else "")

    def _who(self):
        """Who is asking: on this Mac the owner, as always; elsewhere whoever their session cookie says, or None."""
        if self._on_this_mac() and not TEST_REMOTE: return OWNER_HERE
        sid = self._sid()
        w = people.who(sid) if sid else None
        if w: w = dict(w, _key=hashlib.sha256(("k:" + sid).encode()).hexdigest()[:16])     # a guest's own songs in the queue
        return w

    def _rp_host(self):
        """The host name the browser used (no port): a passkey's RP ID. Behind a proxy on this Mac (e.g. an https front),
        the name the browser used is in X-Forwarded-Host."""
        h = self.headers.get("Host") or ""
        peer = (self.client_address[0] or "").replace("::ffff:", "")
        if peer in ("127.0.0.1", "::1") and self.headers.get("X-Forwarded-Host"): h = self.headers["X-Forwarded-Host"].split(",")[0]
        h = h.strip().lower()
        h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        return h.rstrip(".")

    def _passkeys(self, w, body=None):
        """GET (body None) or POST /api/passkeys for anyone signed in: their own passkeys (the owner: everyone's)."""
        if w is None: self._send(401, {"error": "Sign in first."}); return True
        if w.get("scope"): self.close_connection = True; self._send(403, {"error": "Passkeys aren't available here."}); return True
        rp = self._rp_host()
        try: self._send(200, api_passkeys(w, rp) if body is None else api_passkeys_post(w, rp, body))
        except PermissionError as e: self._send(403, {"error": str(e)})
        except (ValueError, TypeError, LookupError) as e: self._send(400, {"error": str(e)})
        except Exception as e: self._send(500, {"error": str(e)})
        return True

    def _redirect(self, where):
        self.send_response(302); self.send_header("Location", where)
        if getattr(self, "_cookie", None): self.send_header("Set-Cookie", self._cookie); self._cookie = None
        self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", "0"); self.end_headers()

    def _people_get(self, u, w):
        """GET for someone who isn't the owner (or nobody yet). Returns True when it answered."""
        ip, agent = self._ip(), self.headers.get("User-Agent") or ""
        if u.path.startswith("/pass/"):                # a guest pass link (QR code): sign in and open the app
            try:
                sid, exp = people.sign_in_pass(u.path[len("/pass/"):], ip, agent)
                self._set_session(sid, exp); self._redirect("/")
            except PermissionError as e:
                from urllib.parse import quote
                self._redirect("/?why=" + quote(str(e)))
            return True
        if u.path == "/api/signin":
            self._send(200, {"people": [{"id": p["id"], "name": p["name"]} for p in people.listeners()], "owner": people.owner_set(), "me": _me(w) if w else None,
                             "passkeys": people.passkeys_here(self._rp_host()), "passkeys_any": bool(people.passkeys()), "secure": _secure_url()})
            return True
        if w is None:
            if u.path in ("/", "/index.html", "/signin"):
                self._send(200, _signin_page(), "text/html; charset=utf-8")
            else:
                self._send(401, {"error": "Sign in first."})
            return True
        if w["role"] == "owner":
            if u.path in ("/", "/index.html"): self._send(200, _people_index(w), "text/html; charset=utf-8"); return True
            return False                               # the owner on another device: everything, as on the Mac
        if w.get("scope") == people.KARAOKE:            # a karaoke guest: the guest page, its search and the queue only
            q = parse_qs(u.query)
            if u.path in ("/", "/index.html", "/k", "/signin"):
                self._send_file_cached(os.path.join(HERE, "ui", "karaoke-guest.html"), "text/html; charset=utf-8", revalidate=True); return True
            if u.path not in KARAOKE_GUEST_PATHS: self._send(403, {"error": "Guests at karaoke can only use the song queue."}); return True
            try: self._send(200, PEOPLE_GET[u.path](q, w))
            except PermissionError as e: self._send(403, {"error": str(e)})
            except (ValueError, LookupError) as e: self._send(400, {"error": str(e)})
            except Exception as e: self._send(500, {"error": str(e)})
            return True
        if u.path == "/signin": self._send(200, _signin_page(), "text/html; charset=utf-8"); return True
        if u.path in ("/", "/index.html"): self._send(200, _people_index(w), "text/html; charset=utf-8"); return True
        q = parse_qs(u.query)
        try:
            if u.path == "/api/play":
                rel = (q.get("path") or [""])[0]; _need(w, rel)
                self._stream(_play_file(rel, (q.get("light") or [""])[0] == "1")); return True
            if u.path == "/api/cover":
                _need(w, (q.get("path") or [""])[0])
                return False                           # the usual cover code (Music/ only) answers
            allowed = set(_plugins_for(w))
            if u.path == "/plugin-kit.js" and allowed: return False
            if u.path.startswith(("/plugins/", "/api/plugins/")):
                pid = u.path.split("/")[2] if u.path.startswith("/plugins/") else u.path.split("/")[3]
                if pid in allowed: return False
                raise PermissionError("not available")
            fn = PEOPLE_GET.get(u.path)
            if not fn: raise PermissionError("That part of Arkstead is for the owner.")
            self._send(200, fn(q, w), tag=True)
        except PermissionError as e: self._send(403, {"error": str(e)})
        except (ValueError, LookupError, OSError) as e: self._send(404, {"error": str(e)})
        except Exception as e: self._send(500, {"error": str(e)})
        return True

    def _people_post(self, path, w):
        """POST for someone who isn't the owner (or nobody yet). Returns True when it answered."""
        ip, agent = self._ip(), self.headers.get("User-Agent") or ""
        if path == "/api/signin":
            n = int(self.headers.get("Content-Length") or 0)
            try: b = json.loads(self.rfile.read(min(n, 16384)) or b"{}")
            except ValueError: b = {}
            try:
                if b.get("action") == "signout":
                    people.sign_out(self._sid()); self._set_session(None, None); self._send(200, {"ok": True}); return True
                if b.get("kind") == "passkey-options": self._send(200, people.signin_options(self._rp_host())); return True
                if b.get("kind") == "passkey":
                    sid, exp = people.sign_in_passkey(b.get("credential") or {}, self._rp_host(), ip, agent)
                    self._set_session(sid, exp); self._send(200, {"ok": True}); return True
                if b.get("kind") == "owner": sid, exp = people.sign_in_owner(b.get("pass"), ip, agent)
                else: sid, exp = people.sign_in_listener(int(b.get("id") or 0), b.get("pin"), ip, agent)
                self._set_session(sid, exp); self._send(200, {"ok": True})
            except PermissionError as e: self._send(403, {"error": str(e)})
            except (ValueError, TypeError) as e: self._send(400, {"error": str(e)})
            return True
        if w is None:
            self.close_connection = True; self._send(401, {"error": "Sign in first."}); return True
        if w["role"] == "owner": return False
        if w.get("scope") == people.KARAOKE and path not in KARAOKE_GUEST_PATHS:
            self.close_connection = True; self._send(403, {"error": "Guests at karaoke can only use the song queue."}); return True
        roles, fn = PEOPLE_POST.get(path, (set(), None))
        if w["role"] not in roles:
            self.close_connection = True
            self._send(403, {"error": "Guests can listen, but can't change anything." if w["role"] == "guest" else "That part of Arkstead is for the owner."})
            return True
        try:
            n = int(self.headers.get("Content-Length") or 0)
            self._send(200, fn(json.loads(self.rfile.read(n) or b"{}"), w))
        except PermissionError as e: self._send(403, {"error": str(e)})
        except ValueError as e: self._send(400, {"error": str(e)})
        except Exception as e: self._send(500, {"error": str(e)})
        return True

    def _karaoke_get(self, u):
        """/k/<code>: a guest joins karaoke (signs in with the karaoke pass). /tv/<secret>/...: the TV's page and video.
        Neither needs a sign-in; both only work while the host has them on, and only with the code or secret."""
        import party, tvcast
        ip, agent = self._ip(), self.headers.get("User-Agent") or ""
        parts = u.path.strip("/").split("/")
        if parts[0] == "k" and len(parts) == 3 and parts[1] == "av":
            # the karaoke characters and what they wear, for the guests' phones and the TV page: plain pictures and
            # the script that puts them together, from the plugin's own av/ folder, only while the plugin is on
            import plugins
            if not re.fullmatch(r"[a-z][a-z-]{0,30}\.(svg|js)", parts[2]): self._send(404, {"error": "not found"}); return True
            try: full, ctype = plugins.ui_file(PARTY_PLUGIN, "av/" + parts[2])
            except LookupError: self._send(404, {"error": "not found"}); return True
            self._send_file_cached(full, ctype, revalidate=True, headers={"X-Content-Type-Options": "nosniff"}); return True
        if parts[0] == "k":
            code = parts[1] if len(parts) > 1 else ""
            if not party.code_ok(code):
                if people._locked(ip): self._send(429, {"error": people._wait_msg()}); return True
                people._fail(ip)
                self._send(404, _guest_gone_page(), "text/html; charset=utf-8"); return True
            try:
                sid, exp = people.sign_in_pass(party.pass_token(), ip, agent)
                self._set_session(sid, exp); self._redirect("/k")
            except PermissionError as e: self._send(403, {"error": str(e)})
            return True
        tok = parts[1] if len(parts) > 1 else ""
        # Wrong tries count only for the short code typed on a TV remote. The long secret links of a video (AirPlay,
        # Cast, DLNA) can't be guessed, and a TV or phone still asking for the last song's video after Stop must not
        # lock that address out: the next Show on TV to the same TV would fail without a word.
        short = len(tok) <= 8
        if short and people._locked(ip): self._send(429, {"error": people._wait_msg()}); return True
        s_now = tvcast.S["s"]
        if not s_now or not secrets.compare_digest(str(s_now["token"]), tok):
            if short: people._fail(ip)
            if len(parts) <= 2: self._send(410, _guest_gone_page("No karaoke on this TV right now", "The code may be mistyped, or Show on TV was stopped. Pick “Any TV with a browser” on the phone again and type the new address."), "text/html; charset=utf-8")
            else: self._send(410, {"error": "This TV link has ended. Start Show on TV again on the phone."})
            return True
        try:
            if len(parts) == 2:
                tvcast.tv_view(tok)
                self._send_file_cached(os.path.join(HERE, "ui", "karaoke-tv.html"), "text/html; charset=utf-8", revalidate=True); return True
            if len(parts) == 3 and parts[2] == "state": self._send(200, tvcast.tv_view(tok)); return True
            if len(parts) == 3 and parts[2] in ("audio", "cover", "video"): self._stream(tvcast.tv_file(tok, 0, parts[2])); return True
            if len(parts) == 4:
                if re.fullmatch(r"s\d{4}\.ts", parts[3]): tvcast.wait_piece(tok, parts[2], parts[3])     # made in a moment
                if parts[3] == "index.m3u8":
                    body = tvcast.playlist(tok, parts[2])     # the whole list at once, even while the video is being made
                    self.send_response(200); self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); self.wfile.write(body); return True
                return self._send_tv_file(tvcast.tv_file(tok, parts[2], parts[3])) or True
        except PermissionError as e: self._send(410, {"error": str(e)}); return True
        except (LookupError, ValueError, OSError) as e: self._send(404, {"error": str(e)}); return True
        self._send(404, {"error": "not found"}); return True

    def _send_tv_file(self, full):
        st = os.stat(full)
        self.send_response(200); self.send_header("Content-Type", "video/mp2t"); self.send_header("Content-Length", str(st.st_size))
        self.send_header("Accept-Ranges", "none"); self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("transferMode.dlna.org", "Streaming"); self.send_header("contentFeatures.dlna.org", "DLNA.ORG_OP=00;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
        self.end_headers()
        if self.command == "HEAD": return
        with open(full, "rb") as f: shutil.copyfileobj(f, self.wfile, 256 * 1024)

    def do_HEAD(self):                                # DLNA TVs ask before they fetch
        u = urlparse(self.path)
        if u.path.startswith("/tv/") and self._host_ok():
            self.command = "HEAD"
            try: return self._karaoke_get(u)
            except Exception: pass
        self.send_response(405); self.send_header("Content-Length", "0"); self.end_headers()

    def _tv_post(self, path):
        import tvcast
        parts = path.strip("/").split("/")
        n = int(self.headers.get("Content-Length") or 0)
        try: b = json.loads(self.rfile.read(min(n, 8192)) or b"{}")
        except ValueError: b = {}
        try:
            if len(parts) == 3 and parts[2] == "tick": tvcast.tick(parts[1], b.get("t"), b.get("playing")); return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})
        except PermissionError as e: return self._send(410, {"error": str(e)})

    def do_GET(self):
        if not self._https() and HOME_HTTPS["url"] and self._rp_host() == HOME_HTTPS["name"]:
            return self._redirect(HOME_HTTPS["url"] + self.path)          # http://<name>:port/... → the secure address
        if not self._host_ok(): return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        if u.path.startswith(("/k/", "/tv/")) and self._karaoke_get(u): return
        if u.path == "/sw.js":                       # the phone's offline copies (Take tonight's songs with me); no secrets in it
            return self._send_file_cached(os.path.join(HERE, "ui", "sw.js"), "text/javascript; charset=utf-8", revalidate=True,
                                          headers={"Service-Worker-Allowed": "/"})
        w = self._who()
        if u.path == "/api/passkeys": return self._passkeys(w)
        if w is not OWNER_HERE and self._people_get(u, w): return
        if u.path in ("/", "/index.html"):          # re-checked on every load (304 when unchanged), so updates show at once
            return self._send_file_cached(os.path.join(HERE, "ui", "index.html"), "text/html; charset=utf-8", revalidate=True)
        if u.path == "/k":                          # the guest page, as a guest sees it (the host can look too)
            return self._send_file_cached(os.path.join(HERE, "ui", "karaoke-guest.html"), "text/html; charset=utf-8", revalidate=True)
        if u.path in ("/perf", "/perf.html"):        # the speed test: walks every page in a frame and saves the run
            return self._send_file_cached(os.path.join(HERE, "ui", "perf.html"), "text/html; charset=utf-8", revalidate=True)
        if u.path == "/api/cover":                 # album art for the Library page (Music/ only)
            try:
                full = uiapi.cover_file(parse_qs(u.query))
                return self._send_file_cached(full, "image/png" if full.lower().endswith(".png") else "image/jpeg", revalidate=True)
            except Exception as e:
                return self._send_missing(str(e))
        if u.path == "/api/cover-preview":         # cover editor previews (our own work folder)
            try:
                import covers
                return self._send_file_cached(covers.preview_file((parse_qs(u.query).get("id") or [""])[0]), "image/jpeg", max_age=600)
            except Exception as e:
                return self._send_missing(str(e))
        if u.path == "/api/thumb":                 # photo / home-video previews (Quick Look, cached; never NSFW)
            try:
                import gallery
                qs = parse_qs(u.query)
                full = gallery.thumb((qs.get("path") or [""])[0], (qs.get("s") or ["360"])[0], (qs.get("nsfw") or [""])[0] == "1")
                return self._send_file_cached(full, "image/png" if full.endswith(".png") else "image/jpeg", max_age=7 * 86400)
            except Exception as e:
                return self._send_missing(str(e))
        if u.path == "/api/cassette-image":         # a cassette's cover (made on first ask)
            try:
                import cassettes
                qs = parse_qs(u.query); fmt = (qs.get("fmt") or ["jpg"])[0]
                full = cassettes.image((qs.get("id") or [""])[0], fmt, (qs.get("kind") or ["cover"])[0])
                return self._send_file_cached(full, "image/heic" if fmt == "heic" else "image/jpeg", revalidate=True)
            except Exception as e:
                return self._send_missing(str(e))
        if u.path == "/plugin-kit.js":              # the bridge a plugin's page uses to talk to Arkstead
            return self._send_file_cached(os.path.join(HERE, "ui", "plugin-kit.js"), "text/javascript; charset=utf-8", revalidate=True)
        if u.path.startswith("/plugins/"):         # a plugin's page part (only while it's on). The sandbox header keeps it
            import plugins                         # walled off even when opened on its own, outside Arkstead's frame
            try:
                pid, _, rel = u.path[len("/plugins/"):].partition("/")
                full, ctype = plugins.ui_file(pid, rel)
                return self._send_file_cached(full, ctype, revalidate=True, headers={"Content-Security-Policy": "sandbox allow-scripts", "X-Content-Type-Options": "nosniff"})
            except LookupError as e: return self._send(404, {"error": str(e)})
        if u.path.startswith("/api/plugins/"):
            import plugins
            try: return self._send(200, plugins.dispatch("GET", u.path, parse_qs(u.query)))
            except LookupError as e: return self._send(404, {"error": str(e)})
            except (ValueError, PermissionError, RuntimeError, TimeoutError) as e: return self._send(400, {"error": str(e)})
            except Exception as e: return self._send(500, {"error": str(e)})
        if u.path == "/api/plugin-file":       # a plugin's own recording, read by Arkstead's page and handed to the plugin's frame
            import plugins
            q = parse_qs(u.query)
            try: return self._stream(plugins.own_file((q.get("id") or [""])[0], (q.get("file") or [""])[0]))
            except (LookupError, ValueError, PermissionError, OSError) as e: return self._send(404, {"error": str(e)})
        if u.path in ("/api/recorder/side", "/api/recorder/photo"):     # a recorded side (to check the cuts) or a sleeve photo
            import recorder
            q = parse_qs(u.query); sid = (q.get("session") or [""])[0]
            try:
                if u.path.endswith("/side"): return self._stream(recorder.side_path(sid, (q.get("side") or [""])[0]))
                full = recorder.photo_path(sid, (q.get("name") or [""])[0])
                return self._send_file_cached(full, "image/png" if full.endswith(".png") else "image/jpeg")
            except (LookupError, ValueError, OSError) as e: return self._send(404, {"error": str(e)})
        if u.path == "/api/play":
            try:
                q = parse_qs(u.query); rel = (q.get("path") or [""])[0]
                return self._stream(_play_file(rel, (q.get("light") or [""])[0] == "1"))
            except PermissionError as e: return self._send(403, {"error": str(e)})
            except (ValueError, OSError) as e: return self._send(404, {"error": str(e)})
        fn = GET.get(u.path)
        if not fn: return self._send(404, {"error": "not found"})
        t0, c0 = time.perf_counter(), time.thread_time()      # speed check: wall time vs this thread's own CPU time
        code, body = 200, None
        try:
            body = fn(parse_qs(u.query))
        except LookupError as e:
            code, body = (404 if u.path == "/api/plugins" else 500), {"error": str(e)}     # a plugin page that isn't there (or is off)
        except Exception as e:
            code, body = 500, {"error": str(e)}
        wall, cpu = (time.perf_counter() - t0) * 1000, (time.thread_time() - c0) * 1000
        self._timing = "app;dur=%.1f, cpu;dur=%.1f" % (wall, cpu)
        n = self._send(code, body, tag=code == 200)
        perfstats.record(u.path, wall, cpu, n or 0, code)

    def do_POST(self):
        # custom header forces a CORS preflight, so other websites can't trigger jobs
        if not self._host_ok() or self.headers.get("X-Archive") != "1":
            self.close_connection = True           # the body wasn't read, so don't reuse this connection
            return self._send(403, {"error": "forbidden"})
        if urlparse(self.path).path.startswith("/tv/"): return self._tv_post(urlparse(self.path).path)
        w = self._who()
        if urlparse(self.path).path == "/api/passkeys":
            if w is None: self.close_connection = True
            n = int(self.headers.get("Content-Length") or 0) if w else 0
            try: b = json.loads(self.rfile.read(min(n, 65536)) or b"{}") if w else {}
            except ValueError: b = {}
            return self._passkeys(w, b if isinstance(b, dict) else {})
        if w is not OWNER_HERE and self._people_post(urlparse(self.path).path, w): return
        if urlparse(self.path).path == "/api/recorder/photo":       # a sleeve or J-card photo: the body is the photo
            import recorder
            q = parse_qs(urlparse(self.path).query)
            try: return self._send(200, recorder.add_photo((q.get("session") or [""])[0], (q.get("role") or [""])[0], self.rfile,
                                                           int(self.headers.get("Content-Length") or 0), (q.get("ext") or [""])[0]))
            except (ValueError, LookupError) as e: return self._send(400, {"error": str(e)})
            except Exception as e: return self._send(500, {"error": str(e)})
        if urlparse(self.path).path == "/api/import/upload":        # a dropped file: the body is the file itself
            try: return self._send(200, api_import_upload(parse_qs(urlparse(self.path).query), self.rfile, int(self.headers.get("Content-Length") or 0)))
            except ValueError as e: return self._send(400, {"error": str(e)})
            except Exception as e: return self._send(500, {"error": str(e)})
        if urlparse(self.path).path.startswith("/api/plugins/"):
            import plugins
            try:
                n = int(self.headers.get("Content-Length") or 0)
                return self._send(200, plugins.dispatch("POST", urlparse(self.path).path, json.loads(self.rfile.read(n) or b"{}")))
            except LookupError as e: return self._send(404, {"error": str(e)})
            except (ValueError, PermissionError, RuntimeError, TimeoutError) as e: return self._send(400, {"error": str(e)})
            except Exception as e: return self._send(500, {"error": str(e)})
        fn = POST.get(urlparse(self.path).path)
        if not fn: return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not self._on_this_mac() and (urlparse(self.path).path in MAC_ONLY_PATHS or (isinstance(body, dict) and body.get("action") in MAC_ONLY_ACTIONS)):
                return self._send(400, {"error": "That opens on the Mac that runs Arkstead, so it only works there."})
            try: r = fn(body)
            finally:
                for k in [k for k in list(_cache) if k in ("library", "devices", "jobs") or k.startswith("recent:")]: _cache.pop(k, None)      # a change shows on the very next read
            self._send(200, r)
        except ValueError as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            self._send(500, {"error": str(e)})


def _data_missing_server():
    """The data folder is on a drive that isn't plugged in: say so, and offer to go back to the default folder.
    Never quietly start fresh records somewhere else."""
    import paths
    from http.server import BaseHTTPRequestHandler
    page = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=20><title>Arkstead · data folder missing</title><body style='font:16px -apple-system,sans-serif;"
            "background:#0b1220;color:#eef3fa;max-width:640px;margin:60px auto;padding:0 16px'><h1>Arkstead's data folder isn't available</h1>"
            "<p>It's set to <code>%s</code>. Plug in that drive — this page checks every 20 seconds and turns into Arkstead.</p>"
            "<p>Or go back to the default folder <code>%s</code> (it holds the data as it was when you moved it):</p>"
            "<form method=post action='/use-default'><button style='font-size:16px;padding:10px 16px'>Use the default folder</button></form>") % (paths.SYSTEM, paths.DEFAULT_SYSTEM)

    class M(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if paths.available(): os.execv(sys.executable, [sys.executable, "-I", os.path.join(HERE, "server.py")])
            b = page.encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers(); self.wfile.write(b)
        def do_POST(self):
            if self.path == "/use-default" and (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost") \
                    and (self.headers.get("Origin") or "http://127.0.0.1:%d" % PORT).endswith(":%d" % PORT):
                os.replace(paths.LOCATION_FILE, paths.LOCATION_FILE + ".unused-%s" % time.strftime("%Y%m%d-%H%M%S"))
                self.send_response(303); self.send_header("Location", "/"); self.end_headers(); self.wfile.flush()
                os.execv(sys.executable, [sys.executable, "-I", os.path.join(HERE, "server.py")])
            self.send_response(403); self.end_headers()
    print("data folder missing: %s" % paths.SYSTEM, flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), M).serve_forever()


SETUP_REFUSE = ("/", "/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/etc", "/private", "/var", "/tmp", "/opt", "/Volumes")


def setup_check(path, create=False):
    """First run: is this a sensible archive folder? Never guesses, never writes anything but the folder itself
    (when asked to create it) and Arkstead's own _system folder inside it."""
    path = os.path.expanduser(str(path or "").strip())
    if not path: return {"ok": False, "why": "Type or pick a folder."}
    if not os.path.isabs(path): return {"ok": False, "why": "Use a full path, starting with / (for example /Volumes/MyDrive/Media Archive)."}
    path = os.path.normpath(path); real = os.path.realpath(path)
    if real in SETUP_REFUSE or path in SETUP_REFUSE or real == os.path.realpath(os.path.expanduser("~")):
        return {"ok": False, "why": "Pick a folder of its own, not the top of a drive's system area or your whole home folder."}
    if os.path.realpath(HERE).startswith(real + os.sep) and os.path.basename(os.path.dirname(HERE)) != "_system":
        return {"ok": False, "why": "That folder holds Arkstead's own code. Pick the folder for your media instead."}
    if not os.path.isdir(path):
        parent = os.path.dirname(path)
        if not os.path.isdir(parent): return {"ok": False, "why": "Neither the folder nor the folder it would go in exists. Is the drive plugged in?"}
        if not create: return {"ok": False, "missing": True, "why": "That folder doesn't exist yet. Tick “Create it” to make it."}
        if not os.access(parent, os.W_OK): return {"ok": False, "why": "Arkstead can't create a folder there (no permission)."}
        return {"ok": True, "path": path, "new": True, "summary": "A new, empty archive will be made here."}
    if not os.access(path, os.W_OK): return {"ok": False, "why": "Arkstead can't write to that folder (no permission, or the drive is read-only)."}
    try: tops = sorted(x for x in os.listdir(path) if not x.startswith("."))
    except OSError as e: return {"ok": False, "why": "Can't read that folder: %s" % e.strerror}
    known = [x for x in tops if x in tuple(ruleset.folder(k) for k in ("music", "photos", "videos", "movies", "nsfw")) + ("TV", "_Disc Images")]
    if os.path.isdir(os.path.join(path, "_system")):
        summary = "An existing Arkstead archive: its records in _system will be used as they are."
    elif known:
        summary = "Has %s. Arkstead adds its own _system folder here and leaves everything else as it is." % ", ".join(known)
    elif tops:
        summary = "Not empty (%d item%s). Arkstead only adds its _system folder and new archive folders; nothing here is moved or deleted." % (len(tops), "" if len(tops) == 1 else "s")
    else:
        summary = "An empty folder: a new archive starts here."
    return {"ok": True, "path": path, "summary": summary}


def setup_suggestions():
    """Folders worth offering on the first-run page: drives that are plugged in, plus a folder in your home."""
    out = []
    try:
        for v, full in tools.drive_folders():
            if v.startswith(".") or v in ("Recovery", "Preboot", "VM", "Update", "xarts", "iSCPreboot", "Hardware") or os.path.realpath(full) == "/" \
                    or not os.path.isdir(full) or not os.access(full, os.W_OK): continue
            sub = os.path.join(full, "Media Archive")
            out.append({"path": sub if os.path.isdir(sub) else full + "/Media Archive", "label": v, "exists": os.path.isdir(sub)})
    except OSError: pass
    out.append({"path": os.path.join(os.path.expanduser("~"), "Media Archive"), "label": "Your home folder", "exists": os.path.isdir(os.path.expanduser("~/Media Archive"))})
    return out


def _setup_server():
    """No archive configured yet: a small page that asks where it is, writes data-location.json beside the code
    (never committed), then restarts as the full app."""
    import paths
    from http.server import BaseHTTPRequestHandler
    page = r"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Set up Arkstead</title>
<style>:root{color-scheme:dark}body{font:16px/1.5 -apple-system,system-ui,sans-serif;background:#0b1220;color:#eef3fa;max-width:640px;margin:48px auto;padding:0 16px}
h1{font-size:26px;margin:0 0 6px}p{color:#b7c3d6}code{background:#16223a;padding:1px 6px;border-radius:6px}
.sug{display:flex;flex-direction:column;gap:6px;margin:14px 0}.sug button{all:unset;cursor:pointer;padding:10px 12px;border:1px solid #2a3a55;border-radius:10px;background:#111a2e}
.sug button:hover,.sug button:focus-visible{border-color:#63b8f2}.sug small{color:#94a3bd;display:block}
input[type=text]{width:100%;box-sizing:border-box;font:inherit;padding:10px 12px;border-radius:10px;border:1px solid #2a3a55;background:#0c1424;color:inherit}
.go{margin-top:16px;font:inherit;font-weight:600;padding:10px 18px;border:0;border-radius:10px;background:#63b8f2;color:#0b1220;cursor:pointer}.go:disabled{opacity:.45;cursor:default}
#msg{min-height:24px;margin-top:10px}.bad{color:#f59f9f}.good{color:#7fd8bd}label.c{display:flex;gap:8px;align-items:center;margin-top:10px;color:#b7c3d6}</style>
<h1>Where is your archive?</h1>
<p>Arkstead keeps your media in one folder, usually on an external drive. Pick an existing archive, or a new empty folder to start one. Arkstead keeps its own records in <code>_system</code> inside it. You can move those later in Settings.</p>
<div class=sug id=sug></div>
<label for=p>Archive folder</label><input type=text id=p autocomplete=off spellcheck=false placeholder="/Volumes/MyDrive/Media Archive">
<label class=c><input type=checkbox id=mk> Create it if it doesn't exist</label>
<div id=msg></div><button class=go id=go disabled>Use this folder</button>
<script>
const $=s=>document.querySelector(s),esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));let t;
async function chk(){const r=await (await fetch("/check?create="+($("#mk").checked?1:0)+"&path="+encodeURIComponent($("#p").value))).json();
 $("#msg").className=r.ok?"good":"bad";$("#msg").textContent=r.ok?r.summary:r.why;$("#go").disabled=!r.ok;}
$("#p").oninput=()=>{clearTimeout(t);t=setTimeout(chk,250)};$("#mk").onchange=chk;
fetch("/suggest").then(r=>r.json()).then(l=>{$("#sug").innerHTML=l.map(x=>`<button data-p="${esc(x.path)}"><b>${esc(x.label)}</b><small>${esc(x.path)}${x.exists?" · already there":""}</small></button>`).join("");
 $("#sug").onclick=e=>{const b=e.target.closest("button");if(!b)return;$("#p").value=b.dataset.p;$("#mk").checked=true;chk()}});
$("#go").onclick=async()=>{$("#go").disabled=true;$("#msg").className="";$("#msg").textContent="Starting Arkstead…";
 const r=await fetch("/setup",{method:"POST",headers:{"Content-Type":"application/json","X-Archive":"1"},body:JSON.stringify({path:$("#p").value,create:$("#mk").checked})});
 const j=await r.json().catch(()=>({}));if(!r.ok){$("#msg").className="bad";$("#msg").textContent=j.why||"That didn't work.";$("#go").disabled=false;return}
 const wait=async()=>{try{const h=await fetch("/api/health");if(h.ok)return location.replace("/")}catch(e){}setTimeout(wait,700)};setTimeout(wait,900)};
</script>"""

    class M(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _local(self):
            return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")
        def _json(self, code, d):
            b = json.dumps(d).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            if not self._local(): return self._json(403, {"why": "forbidden"})
            u = urlparse(self.path); qs = parse_qs(u.query)
            if u.path == "/check": return self._json(200, setup_check((qs.get("path") or [""])[0], (qs.get("create") or ["0"])[0] == "1"))
            if u.path == "/suggest": return self._json(200, setup_suggestions())
            if u.path.startswith("/api/"): return self._json(503, {"setup": True})
            b = page.encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
        def do_POST(self):
            if self.path != "/setup" or not self._local() or self.headers.get("X-Archive") != "1":
                self.close_connection = True; return self._json(403, {"why": "forbidden"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            r = setup_check(body.get("path"), bool(body.get("create")))
            if not r["ok"]: return self._json(400, r)
            if r.get("new"): os.makedirs(r["path"])
            tmp = paths.LOCATION_FILE + ".tmp"
            with open(tmp, "w") as f: json.dump({"archive": r["path"]}, f, indent=1)
            os.replace(tmp, paths.LOCATION_FILE)
            print("archive set to %s; restarting" % r["path"], flush=True)
            self._json(200, {"ok": True}); self.wfile.flush()
            self.server.server_close()
            os.execv(sys.executable, [sys.executable, "-I", os.path.join(HERE, "server.py")])
    try: srv = ThreadingHTTPServer(("127.0.0.1", PORT), M)
    except OSError as e:
        if e.errno == 48: sys.exit("Something is already using port %d (use PORT=8788 to pick another)" % PORT)
        raise
    print("Arkstead isn't set up yet. Open http://127.0.0.1:%d to choose your archive folder." % PORT, flush=True)
    srv.serve_forever()


# ---------------------------------------------------------------- trash, favorites, data-disc tidy
def _tops_locked():
    """Top-level library folders and shelves: never trashed as a whole."""
    return {ruleset.folder(k) for k in ruleset.TOP_LOCKED} | {ruleset.folder(k) for k in ruleset.SHELVES} | {"TV", "Books", "Software"}


def api_trash(body):
    """Move our own archive copies (files or album folders) to the Mac's Trash, where they can be put back.
    Source discs and drives are never touched; top-level library folders can't be trashed."""
    root = os.path.realpath(ARCHIVE); done = []
    for rel in (body.get("paths") or [])[:500]:
        rel = str(rel or "").strip("/")
        full = os.path.realpath(os.path.join(ARCHIVE, rel))
        if not full.startswith(root + os.sep) or rel in _tops_locked() or rel.startswith(("_", ".")) or "/_system" in "/" + rel:
            raise ValueError("can only move archive files or album folders to the Trash")
        if os.path.exists(full):
            import decisions as D
            D.trash_put(os.path.relpath(full, os.path.realpath(ARCHIVE)), "removed from the library", "Move to Trash")
        done.append(rel)
        media.audit("trashed", dest_abs=full, reason="owner moved it to the Trash (web UI)")
    media.forget(done); uiapi.library_forget()
    return {"trashed": len(done)}


def api_favorites(qs):
    return {"paths": media.favorites((qs.get("prefix") or [""])[0])}


def _tidy_rows(source):
    """Floating songs of a data disc still in its _Unidentified folder, with where each would go, worked out from the
    songs' tags as they are now (names found with Listen or Needs you count) or else their file names."""
    import tidy, archiver as _ar
    plan = [dict(r) for r in q("""SELECT p.id, p.dest FROM plan p JOIN sources s ON s.id=p.source_id
                                  WHERE s.name=? AND p.status='done' AND (p.dest LIKE 'Music/%/_Unidentified/%'
                                        OR p.dest LIKE 'Music/%/%/Unknown album/%' OR p.dest LIKE 'Music/%/%/Floating songs/%') ORDER BY p.dest""", source)]
    plan = [r for r in plan if r["dest"].split("/")[2] not in (tidy.LOOSE, tidy.OLD_LOOSE)]      # Music/CD/Floating songs/<disc>: an audio CD's own songs
    tags = {}
    try:
        c = media.db(ro=True)
        for r in plan:
            t = c.execute("SELECT artist, title, type, album, track, folder FROM items WHERE path=?", (r["dest"],)).fetchone()
            if t: tags[r["dest"]] = t
        c.close()
    except sqlite3.Error: pass
    known = tidy.known_artists(); out, stays, clashes = [], [], []; ident = _identified_albums(); spell = {}; taken = set()
    shared = _shared_album_tags()
    leaving = {r["dest"].lower() for r in plan}
    for r in plan:
        t = tags.get(r["dest"])
        if not t or t["type"] != "music": continue
        if not os.path.isfile(os.path.join(ARCHIVE, r["dest"])): continue
        f = os.path.basename(r["dest"]); filed = "/_Unidentified/" not in r["dest"]
        # the album the song is from, when Identify found it (its "From" column, approved by the owner); an MP3's old
        # tags are often a ripper's guess ("Class Of 1983 Dis"), so those don't count: the owner can still type one
        album, track = ident.get(r["dest"], ("", None))
        if filed: hh = (r["dest"].split("/")[2], _clean_title(t["title"] or os.path.splitext(f)[0], r["dest"].split("/")[2]), "filed")    # keep the names it has
        else: hh = tidy.song_home(t["artist"], t["title"], f, known)
        # songs first: an album named in the song's own tags counts when it's believable (see _tag_album_ok)
        if not album and hh and _tag_album_ok(hh[0], t["album"], r["dest"].split("/")[1], shared):
            album, track = t["album"].strip(), t["track"]
            hh = (hh[0], hh[1], "album from its tags")
        if filed and not album: continue                  # already under its artist, nothing better to do
        if not hh: stays.append(f); continue
        artist, title = _ar.clean(hh[0], 120), _ar.clean(hh[1], 120)
        album = _album_spelling(artist, _ar.clean(album, 120), r["dest"].split("/")[1], spell) if album else ""
        nd = _tidy_dest(r["dest"].split("/")[1], artist, album, track, title, os.path.splitext(f)[1].lower())
        if nd == r["dest"]: continue
        if nd.lower() in taken or (os.path.exists(os.path.join(ARCHIVE, nd)) and nd.lower() not in leaving):
            clashes.append({"file": f, "dest": r["dest"], "to": nd}); continue      # another copy of this song is already there
        taken.add(nd.lower())
        out.append(dict(id=r["id"], dest=r["dest"], new_dest=nd, file=f, from_folder="/".join(r["dest"].split("/")[3:-1]),
                        artist=artist, title=title, album=album, track=track, how=hh[2]))
    _tidy_clashes[source] = clashes
    return out, stays


_ident_cache_v = {}
_tidy_clashes = {}


def _clean_title(t, artist):
    """A tag title without the leftovers rippers put in it: "Usher-My Way.mp3", "Nine Days - So Far Away"."""
    t = re.sub(r"(\.(mp3|flac|m4a|wav|ogg|wma|aac))+$", "", (t or "").strip(), flags=re.I)
    a = re.escape((artist or "").strip())
    if a: t = re.sub(r"^\s*(\d{1,2}\s*[-.]\s*)?%s\s*[-–:]\s*" % a, "", t, flags=re.I)
    return t.strip(" ._-") or t

# ---- Album tags on floating songs. An old MP3's album tag is often a ripper's guess, so it's only believed when the
# album folder already exists for that artist, two or more floating songs share it, or Deezer/iTunes list that album.
_ALB_JUNK = re.compile(r"^\s*(n/?a|none|null|unknown( album)?|untitled.*|album( \d+)?|title|track.*|new (cd|album).*|.*\b(direct rip|cd ?rip|ripped)\b.*"
                       r"|various.*|singles?|misc.*|mp3s?.*|(cd|disc|disk|dvd) ?-?\d*|_.*|[\W_]*|my (music|album).*|downloads?|music|songs?|audio.*)\s*$", re.I)
ALBUM_CHECKS = os.path.join(SYSTEM, "album-tag-checks.json")
_alb_checks, _alb_queue, _alb_lock = None, set(), threading.Lock()


def _alb_key(artist, album): return "%s|%s" % (re.sub(r"[^a-z0-9]", "", (artist or "").lower()), re.sub(r"[^a-z0-9]", "", (album or "").lower()))


def _shared_album_tags():
    """{key: number of floating songs whose tags name this artist + album}."""
    n = {}
    try:
        c = media.db(ro=True)
        for r in c.execute("SELECT artist, album, folder FROM items WHERE type='music' AND (folder LIKE '%/Unknown album' OR folder LIKE '%/Floating songs' OR folder LIKE '%/_Unidentified/%') AND COALESCE(TRIM(album),'')<>''"):
            a = r["folder"].split("/")[2] if r["folder"].endswith(("/Unknown album", "/Floating songs")) else (r["artist"] or "")
            k = _alb_key(a, r["album"]); n[k] = n.get(k, 0) + 1
        c.close()
    except sqlite3.Error: pass
    return n


def _tag_album_ok(artist, album, shelf, shared):
    global _alb_checks
    album = (album or "").strip()
    if not album or not artist or _ALB_JUNK.match(album) or re.search(r"www\.|\.(com|net|org)\b|kbps|@|\\|/", album, re.I): return False
    if album.lower() == "untitled" or len(album) > 150: return False
    k = _alb_key(artist, album)
    if shared.get(k, 0) >= 2: return True
    try:
        for n in os.listdir(os.path.join(ARCHIVE, ruleset.folder("music"), shelf, artist)):
            if n not in ("Unknown album", "Floating songs") and _alb_key(artist, ruleset.parse_album_folder(n)[1]) == k: return True
    except OSError: pass
    if _alb_checks is None:
        try:
            with open(ALBUM_CHECKS) as f: _alb_checks = json.load(f)
        except (OSError, ValueError): _alb_checks = {}
    v = _alb_checks.get(k)
    if v is None:
        with _alb_lock:
            if (artist, album) not in _alb_queue:
                _alb_queue.add((artist, album))
                if len(_alb_queue) == 1: threading.Thread(target=_alb_check_run, daemon=True).start()
    return v == "yes"


def _alb_check_run():
    """Ask Deezer, then iTunes, whether each artist + album exists (free, no key). Only the artist and album are sent."""
    import coverage, onlinelookup
    while True:
        with _alb_lock:
            if not _alb_queue: return
            artist, album = next(iter(_alb_queue))
        v = "no"
        try:
            if coverage._deezer(artist, album)[0] == "yes": v = "yes"
            else:
                for c in onlinelookup.itunes(artist, album, limit=5):
                    if coverage._same(c.get("title"), album) and coverage._artist_ok(artist, c.get("artist")): v = "yes"; break
        except Exception:
            v = None                                    # offline: ask again next time
        with _alb_lock:
            _alb_queue.discard((artist, album))
            if v:
                _alb_checks[_alb_key(artist, album)] = v
                try:
                    tmp = ALBUM_CHECKS + ".tmp"
                    with open(tmp, "w") as f: json.dump(_alb_checks, f)
                    os.replace(tmp, ALBUM_CHECKS)
                except OSError: pass
            if v: _review_cache["v"] = None
        time.sleep(0.4)


def _identified_albums():
    """{archive path: (album, track)} for songs whose names were applied from Identify with an album, following the
    songs through later moves (both are in the audit log)."""
    lp = os.path.join(SYSTEM, "logs", "audit.jsonl")
    try: m = os.path.getmtime(lp)
    except OSError: return {}
    if _ident_cache_v.get("m") == m: return _ident_cache_v["v"]
    pre = ARCHIVE + "/"; cur = {}
    with open(lp, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"identify-applied"' not in line and '"moved"' not in line: continue
            try: d = json.loads(line)
            except ValueError: continue
            if d.get("event") == "identify-applied":
                t = d.get("tags") or {}; p = d.get("dest_abs") or ""
                if p.startswith(pre) and t.get("Album"): cur[p[len(pre):]] = (t["Album"], t.get("Track"))
                elif p.startswith(pre): cur.pop(p[len(pre):], None)
            elif d.get("event") == "moved":
                a, b = d.get("src_abs") or "", d.get("dest_abs") or ""
                if a.startswith(pre) and b.startswith(pre) and a[len(pre):] in cur: cur[b[len(pre):]] = cur.pop(a[len(pre):])
    _ident_cache_v.update(m=m, v=cur)
    return cur


def _album_spelling(artist, album, shelf, spell):
    """One folder per album: reuse an existing folder spelled differently ("Left To Lose" / "Left to Lose")."""
    k = (artist.lower(), re.sub(r"[^a-z0-9]", "", album.lower()))
    if k in spell: return spell[k]
    try:
        for n in os.listdir(os.path.join(ARCHIVE, ruleset.folder("music"), shelf, artist)):        # "1999 - Affirmation" is the same album
            if (artist.lower(), re.sub(r"[^a-z0-9]", "", ruleset.parse_album_folder(n)[1].lower())) == k: album = n; break
    except OSError: pass
    spell[k] = album
    return album


def _tidy_dest(shelf, artist, album, track, title, ext):
    """Music/<shelf>/<Artist>/<Album>/<NN - Title> for a song whose album is known, else .../<Artist>/Floating songs/<Title>."""
    import tidy
    if not album: return "%s/%s/%s/%s/%s%s" % (ruleset.folder("music"), shelf, artist, tidy.LOOSE, title, ext)
    try: n = int(str(track or "").split("/")[0])
    except ValueError: n = 0
    return "%s/%s/%s/%s/%s%s%s" % (ruleset.folder("music"), shelf, artist, album, "%02d - " % n if n else "", title, ext)


def _tidy_sources():
    return [dict(r) for r in q("""SELECT s.name source, COUNT(*) n FROM plan p JOIN sources s ON s.id=p.source_id
                                 WHERE p.status='done' AND (p.dest LIKE 'Music/%/_Unidentified/%' OR p.dest LIKE 'Music/%/%/Unknown album/%' OR p.dest LIKE 'Music/%/%/Floating songs/%')
                                 GROUP BY s.name""")]


def api_tidy(qs):
    """Floating songs on data discs, waiting to be filed under their artists: what would move where (nothing moves yet)."""
    if (qs.get("job") or [""])[0]: return dict(_tidy_job)
    source = (qs.get("source") or [""])[0]
    if not source:
        srcs = []
        for x in _tidy_sources():
            rows = _tidy_rows(x["source"])[0]
            if rows: srcs.append({"source": x["source"], "n": len(rows), "albums": sum(1 for r in rows if r.get("album"))})
        return {"sources": srcs, "job": dict(_tidy_job)}
    rows, stays = _tidy_rows(source)
    return {"source": source, "rows": rows, "stays": stays, "clashes": _tidy_clashes.get(source, [])}


_tidy_job = {"state": "idle"}


def api_tidy_post(body):
    """File the ticked floating songs under their artists (archive copies only), then write Artist/Title tags to match.
    Runs in the background; GET /api/tidy?job=1 tells how far it got."""
    if _tidy_job.get("state") == "running": raise ValueError("already filing songs (%s)" % _tidy_job.get("source"))
    source = str(body.get("source") or "")
    rows = {r["id"]: r for r in _tidy_rows(source)[0]}
    if not rows: raise ValueError("nothing to sort for %s" % source)
    keep = {int(i) for i in body.get("ids") or []} & set(rows)
    if not keep: raise ValueError("tick at least one song")
    edits = {int(k): v for k, v in (body.get("edits") or {}).items()}
    _tidy_job.clear(); _tidy_job.update(state="running", source=source, phase="moving", done=0, total=len(keep), moved=0, tagged=0, failed=[], started=time.time())
    threading.Thread(target=_tidy_run, args=(source, rows, keep, edits), daemon=True).start()
    return dict(_tidy_job)


def _tidy_run(source, rows, keep, edits):
    import archiver as _ar, retag
    J = _tidy_job
    try:
        c = sqlite3.connect(DB, timeout=30)
        want = {}
        c.execute("UPDATE plan SET new_dest=NULL WHERE source_id=(SELECT id FROM sources WHERE name=?) AND status='done'", (source,))
        for i in keep:
            r = rows[i]; e = edits.get(i) or {}
            artist = _ar.clean(e.get("artist") or r["artist"], 120); title = _ar.clean(e.get("title") or r["title"], 120)
            album = _ar.clean(e["album"], 120) if "album" in e and e["album"].strip() else ("" if "album" in e else r.get("album") or "")
            nd = _tidy_dest(r["new_dest"].split("/")[1], artist, album, r.get("track"), title, os.path.splitext(r["new_dest"])[1])
            if nd == r["dest"]: continue
            c.execute("UPDATE plan SET new_dest=? WHERE id=?", (nd, i))
            want[i] = (r["dest"], nd, artist, title, album)
        c.commit(); c.close()
        p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "archiver.py"), "relayout", source], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while p.poll() is None:                          # moving: count the songs that have left their old place
            J["done"] = sum(1 for o, *_ in want.values() if not os.path.exists(os.path.join(ARCHIVE, o)))
            time.sleep(0.5)
        out, err = p.communicate()
        J.update(phase="tagging", done=0)
        moved = []
        for i, (old, new, artist, title, album) in want.items():
            full = os.path.join(ARCHIVE, new)
            if not os.path.isfile(full) or os.path.exists(os.path.join(ARCHIVE, old)):
                J["failed"].append({"file": os.path.basename(old), "error": "not moved"}); J["done"] += 1; continue
            moved.append((old, new))
            try:
                tg = dict({"Title": title, "Artist": artist}, **({"Album": album} if album else {}))
                h = retag.write_tags(full, tg); J["tagged"] += 1
                media.audit("tidy-tagged", source=source, dest_abs=full, sha256=h, tags=tg, by="owner (web UI)")
            except Exception as e:
                J["failed"].append({"file": os.path.basename(new), "error": "moved, tags not written: %s" % str(e)[:160]})
            J["done"] += 1; J["moved"] = len(moved)
        if moved:
            media.repath(moved)                          # favorites first: forget() would drop them with the old paths
            media.forget([o for o, _ in moved]); _reindex([n for _, n in moved])
        uiapi.library_forget(); _review_cache["v"] = None
        media.audit("tidy", source=source, reason="filed %d songs under their artists and albums" % len(moved))
        try:                                            # albums the songs went into: look up their full track lists (ghost songs)
            import albums
            seen = {}
            for i, (old, new, artist, title, album) in want.items():
                if album and (old, new) in moved: seen.setdefault(os.path.dirname(new), {"folder": os.path.dirname(new), "artist": artist, "album": album})
            if seen: albums.link_many(list(seen.values()), source="sort %s" % source)
        except Exception: pass
        J.update(state="done", moved=len(moved), error=err[-600:] if p.returncode else "", finished=time.time())
    except Exception as e:
        J.update(state="error", error=str(e)[:400], finished=time.time())


# ---- Mark photos/videos NSFW or not NSFW while browsing. The choice is stored as a rule on the source it was copied from
# (so planning that source again keeps it), then our own archive copy moves between NSFW/... and Photos/... or Videos/...
_nsfw_job = {"state": "idle"}


def api_nsfw_mark(body):
    if _nsfw_job.get("state") == "running": raise ValueError("still moving the last ones, try again in a moment")
    on = bool(body.get("on"))
    if not body.get("paths") and body.get("query"):         # ticked rows in Find & select (albums or files)
        body["paths"] = [r["path"] for r in media.files_for(body["query"], body.get("keys"))]
    paths = [str(p).strip("/") for p in (body.get("paths") or []) if str(p).strip("/")][:2000]
    if not paths: raise ValueError("nothing selected")
    c = sqlite3.connect(DB, timeout=30); c.row_factory = sqlite3.Row
    by_src, skipped = {}, []
    for p in paths:
        if p.startswith(ruleset.folder("nsfw") + "/") == on: continue                     # already where it belongs
        r = c.execute("SELECT p.id, p.dest, f.relpath, s.name FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id "
                      "WHERE p.dest=? AND p.status='done' AND p.action='copy'", (p,)).fetchone()
        if not r: skipped.append(p); continue
        by_src.setdefault(r["name"], []).append({"id": r["id"], "dest": r["dest"], "rel": r["relpath"]})
    c.close()
    n = sum(len(v) for v in by_src.values())
    if not n: raise ValueError("these weren't copied in from a source, so Arkstead can't move them" if skipped else "already marked that way")
    _nsfw_job.clear(); _nsfw_job.update(state="running", on=on, total=n, done=0, moved=0, failed=[], skipped=len(skipped), started=time.time())
    threading.Thread(target=_nsfw_run, args=(by_src, on), daemon=True).start()
    return dict(_nsfw_job)


def _nsfw_run(by_src, on):
    import archiver as ar
    J = _nsfw_job; moved = []
    try:
        for name, rows in by_src.items():
            c = ar.db()
            src = c.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
            ar.set_nsfw(c, src, [r["rel"] for r in rows], on)
            ar.audit_file("plan-edited", source=name, op="nsfw" if on else "not-nsfw", paths=[r["rel"] for r in rows][:50], n=len(rows), by="owner (web UI, while browsing)")
            c.close()
            r = subprocess.run([PY, "-I", os.path.join(HERE, "archiver.py"), "plan", name], capture_output=True, text=True, timeout=900)
            if r.returncode != 0: raise RuntimeError("re-planning %s failed: %s" % (name, (r.stderr or r.stdout)[-200:]))
            ids = [x["id"] for x in rows]
            c = sqlite3.connect(DB, timeout=30)                        # move only what was picked; any other planned moves wait
            c.execute("UPDATE plan SET new_dest=NULL WHERE source_id=(SELECT id FROM sources WHERE name=?) AND status='done' AND id NOT IN (%s)"
                      % ",".join("?" * len(ids)), [name] + ids)
            want = {i: d for i, d in c.execute("SELECT id, new_dest FROM plan WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
            c.commit(); c.close()
            r = subprocess.run([PY, "-I", os.path.join(HERE, "archiver.py"), "relayout", name], capture_output=True, text=True, timeout=1800)
            for x in rows:
                nd = want.get(x["id"])
                if nd and os.path.isfile(os.path.join(ARCHIVE, nd)) and not os.path.exists(os.path.join(ARCHIVE, x["dest"])): moved.append((x["dest"], nd))
                else: J["failed"].append(os.path.basename(x["dest"]) if not on else "1 item")
                J["done"] += 1
            J["moved"] = len(moved)
        if moved:
            media.repath(moved); media.forget([o for o, _ in moved]); _reindex([n for _, n in moved])
            media.audit("nsfw-marked" if on else "nsfw-unmarked", n=len(moved), by="owner (web UI)")
        J.update(state="done", finished=time.time())
    except Exception as e:
        if moved:
            media.repath(moved); media.forget([o for o, _ in moved]); _reindex([n for _, n in moved])
        J.update(state="error", error=str(e)[:300], finished=time.time())


# ---- Import: quick imports without setting up a source by hand. Dropped files are copied into a holding folder next to
# the archive (never inside it), then scanned, planned and copied like any source. A picked folder is only ever read.
IMPORTS = os.path.join(os.path.dirname(ARCHIVE), "Arkstead imports")
_IMP_NAME = re.compile(r"^Import-\d{8}-\d{6}$")


def api_import_upload(qs, rfile, n):
    batch = (qs.get("batch") or [""])[0]
    if not _IMP_NAME.match(batch): raise ValueError("bad import name")
    rel = os.path.normpath((qs.get("name") or [""])[0]).lstrip("/")
    if not rel or rel.startswith("..") or "/." in "/" + rel: raise ValueError("bad file name")
    dest = os.path.join(IMPORTS, batch, rel)
    if not os.path.abspath(dest).startswith(os.path.join(IMPORTS, batch) + os.sep): raise ValueError("bad file name")
    if os.path.exists(dest): raise ValueError("already uploaded: %s" % rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"; left = n
    with open(tmp, "wb") as f:
        while left > 0:
            b = rfile.read(min(left, 1 << 20))
            if not b: break
            f.write(b); left -= len(b)
    if left: os.remove(tmp); raise ValueError("upload cut short")
    os.replace(tmp, dest)
    return {"ok": True, "bytes": n}


def api_import_pick(_):
    """The Mac's own folder picker (this app only runs on your Mac)."""
    r = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Pick a folder to import into Arkstead (it is only read)")'],
                       capture_output=True, text=True, timeout=600)
    return {"path": r.stdout.strip().rstrip("/")} if r.returncode == 0 else {"path": ""}


def api_import_start(body):
    name = "Import-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if body.get("batch"):                                  # files dropped on the page
        name = body["batch"]
        if not _IMP_NAME.match(name): raise ValueError("bad import name")
        path = os.path.join(IMPORTS, name)
    else:
        path = os.path.abspath(os.path.expanduser(str(body.get("path") or "")))
    if not os.path.isdir(path): raise ValueError("that folder isn't there: %s" % path)
    if os.path.realpath(path).startswith(os.path.realpath(ARCHIVE) + os.sep): raise ValueError("that folder is already inside the archive")
    media.audit("import-started", source=name, path=path, by="owner (web UI)")
    return {"job": start_job("quick-import", name, [path]), "source": name}


def api_imports(_):
    """Imports so far: the sources this page made, newest first, with what happened."""
    out = []
    for r in q("SELECT s.name, s.root, COUNT(p.id) n, SUM(CASE WHEN p.status='done' AND p.action='copy' THEN 1 ELSE 0 END) copied, "
               "SUM(CASE WHEN p.action='dup' THEN 1 ELSE 0 END) dup, SUM(CASE WHEN p.action='copy' AND p.status IN ('pending','approved') THEN 1 ELSE 0 END) waiting "
               "FROM sources s LEFT JOIN plan p ON p.source_id=s.id WHERE s.name LIKE 'Import-%' GROUP BY s.id ORDER BY s.name DESC LIMIT 30"):
        out.append(dict(r))
    with jobs_lock:
        running = {j["source"] for j in jobs.values() if j["proc"].poll() is None}
    for r in out: r["running"] = r["name"] in running
    return {"imports": out, "holding": IMPORTS}


GET.update({"/api/imports": api_imports})
POST.update({"/api/import/pick": api_import_pick, "/api/import/start": api_import_start})


GET.update({"/api/tidy": api_tidy, "/api/favorites": api_favorites, "/api/nsfw-mark": lambda qs: dict(_nsfw_job)})
POST.update({"/api/nsfw-mark": api_nsfw_mark})


# ---- Find & select: Move (inside the archive only) and Copy into the archive (files still only on a source)
def _move_items(body):
    if body.get("items"): return [{"path": str(x.get("path") or ""), "folder": bool(x.get("folder"))} for x in body["items"]][:5000]
    q = body.get("query") or {}
    rows = media.files_for(q, body.get("keys"))
    if q.get("group", "album") == "album":           # albums move as whole folders: covers, lyrics and all
        return [{"path": f, "folder": True} for f in dict.fromkeys(r["folder"] for r in rows)][:5000]
    return [{"path": r["path"], "folder": False} for r in rows][:5000]


def api_archive_move(body):
    import archmove, decisions as D
    items = _move_items(body)
    if any(i["path"].startswith(ruleset.folder("nsfw") + "/") for i in items) and not body.get("nsfw_ok"):
        raise ValueError("NSFW items move with Mark private / Not private, or inside the NSFW tab")
    pl = archmove.plan(items, body.get("dest") or "")
    if body.get("action") != "move": return pl
    if not pl["moves"]: raise ValueError(pl["problems"][0]["why"] if pl["problems"] else "nothing to move")
    files, done, failed = archmove.run(pl["moves"], media.audit)
    _after_archive_moves(files, done)
    e = None
    if done:
        what = "%d album%s" % (len(done), "" if len(done) == 1 else "s") if done[0][2] else "%d song%s" % (len(done), "" if len(done) == 1 else "s")
        e = D.log("archive-move", pl["dest"], "Moved %s inside the archive" % what, "to %s" % pl["dest"],
                  {"moves": [{"old": n, "new": o, "folder": f} for o, n, f in done]})
    return {"moved": len(done), "files": len(files), "failed": failed + pl["problems"], "decision": e and e["id"], "dest": pl["dest"]}


def _after_archive_moves(files, done):
    """Everything outside archmove that knows these paths: the search index, album track lists, virtual CDs and the
    disc station's own records (a renamed CD folder is still that disc's folder)."""
    if not files: return
    media.repath(files); media.forget([o for o, _ in files]); _reindex([n for _, n in files])
    try:
        import albums
        for o, n, fol in done:
            if fol: albums.moved(o, n)
    except Exception: pass
    try:
        import vcd; vcd.rebuild_all(lambda *a: None)
    except Exception: pass
    try:
        dc = sqlite3.connect(os.path.join(SYSTEM, "discs.db"), timeout=30)
        for o, n, fol in done:
            if not fol: continue
            dc.execute("UPDATE discs SET dest=? WHERE dest=?", (n, o))
            dc.execute("UPDATE ripped SET dest=?||substr(dest,?) WHERE substr(dest,1,?)=?", (n, len(o) + 1, len(o) + 1, o + "/"))
        dc.commit(); dc.close(); _cache.pop("discs", None)
    except sqlite3.Error: pass
    uiapi.library_forget()


def _undo_archive_move(e):
    import archmove
    back = [m for m in e["undo"].get("moves") or [] if os.path.exists(os.path.join(ARCHIVE, m["old"])) and not os.path.exists(os.path.join(ARCHIVE, m["new"]))]
    if not back: raise ValueError("those have moved again or are gone, so there's nothing to put back")
    files, done, failed = archmove.run(back, media.audit, why="undo: put back where it was", pin=False)
    _after_archive_moves(files, done)
    return "%d put back%s" % (len(done), " · %d couldn't" % len(failed) if failed else "")


def api_archive_folders(qs):
    """Folders inside one shelf, for the Move destination picker."""
    import archmove
    under = archmove.clean_rel((qs.get("under") or [""])[0]); q = (qs.get("q") or [""])[0].strip().lower()
    c = media.db(ro=True)
    try: fs = [r[0] for r in c.execute("SELECT DISTINCT folder FROM items WHERE folder=? OR folder LIKE ?", (under, under + "/%"))]
    finally: c.close()
    al = set()
    for f in fs:
        while f and f != under and f.startswith(under + "/"): al.add(f); f = os.path.dirname(f)
    out = sorted((f for f in al if not q or q in f.lower()), key=lambda f: (f.count("/"), f.lower()))
    return {"under": under, "folders": out[:80], "more": max(0, len(out) - 80)}


def api_not_yet(qs):
    import archmove
    g = lambda k: (qs.get(k) or [""])[0]
    return archmove.waiting(g("q"), g("kind"), int(g("limit") or 500))


def api_copy_in(body):
    import archmove
    by = archmove.approve(body.get("ids") or [])
    if not by: raise ValueError("those are already copied, or no longer waiting")
    jobs_ = {}
    for name, ids in by.items():
        media.audit("approved", source=name, rows=len(ids), reason="ticked in Find & select", by="owner (web UI)")
        jobs_[name] = start_job("apply", name, ("--ids", ",".join(str(i) for i in ids)))
    return {"jobs": jobs_, "n": sum(len(v) for v in by.values())}


# ---------------------------------------------------------------- Wrong song: fix a song that's already filed
def api_song_fix_get(qs):
    """One filed song: its names now, the virtual CDs that list it, whether it's flagged and what was rejected for it."""
    import songfix as SF
    rel, full = SF.check_path((qs.get("path") or [""])[0])
    return {"path": rel, "now": SF.current(rel), "flag": SF.flag_of(rel), "vcds": SF.vcd_of(rel)}


def api_song_fix(body):
    import songfix as SF, decisions as D
    act = body.get("action") or ""
    rel, full = SF.check_path(body.get("path"))
    if act == "listen":
        r = SF.listen(rel, full)
        media.audit("song-listen-again", source=rel, reason="%d other match%s heard, %d left out (rejected)" % (
            len(r.get("candidates") or []), "" if len(r.get("candidates") or []) == 1 else "es", r.get("skipped") or 0))
        return r
    if act == "search":
        r = SF.search(body.get("title"), body.get("artist"), body.get("album"))
        media.audit("song-search", source=rel, reason="%d found by name" % len(r["results"]))
        return r
    if act == "where":                                         # where it would go with these names (nothing changes)
        aa = _clean_name(body.get("album_artist"))
        return {"dest": SF.dest_for(rel, _clean_name(body.get("title")) or "Unknown", _clean_name(body.get("artist")) or "Unknown", _clean_name(body.get("album")),
                                    re.sub(r"\D", "", str(body.get("year") or ""))[:4], re.sub(r"[^\d/]", "", str(body.get("track") or ""))[:7],
                                    "" if re.match(r"^(various( artists)?|va|v\.a\.)$", aa, re.I) else aa)}
    if act == "fix":
        return _song_fix(rel, full, body)
    if act in ("flag", "unflag"):
        now = SF.current(rel)
        nm = "“%s”" % (now.get("title") or os.path.basename(rel))
        if act == "flag":
            was = SF.set_flag(rel, {"at": dt.datetime.now().isoformat(timespec="seconds"), "title": now.get("title") or "", "artist": now.get("artist") or "",
                                    "album": now.get("album") or "", "note": _clean_name(body.get("note"))})
            e = D.log("song-flag", rel, "Marked %s as maybe wrong" % nm, "left where it is; it's in Needs you › Songs marked wrong", {"path": rel, "was": was})
        else:
            was = SF.set_flag(rel, None)
            if not was: raise ValueError("that song isn't marked")
            e = D.log("song-flag", rel, "Took the wrong-song mark off %s" % nm, "it's right after all; nothing moved", {"path": rel, "was": was})
        media.audit("song-" + act + "ged", source=rel, reason=e["title"])
        _review_cache["v"] = None
        return {"ok": True, "decision": e["id"]}
    raise ValueError("unknown action")


def _song_fix(rel, full, body):
    """Re-tag one filed song with the names the owner picked and move it into that album's folder (undoable)."""
    import songfix as SF, archmove, decisions as D
    title, artist = _clean_name(body.get("title")), _clean_name(body.get("artist"))
    album, aa = _clean_name(body.get("album")), _clean_name(body.get("album_artist"))
    year, track = re.sub(r"\D", "", str(body.get("year") or ""))[:4], re.sub(r"[^\d/]", "", str(body.get("track") or ""))[:7]
    if not title or not artist: raise ValueError("a title and an artist are needed")
    if re.match(r"^(various( artists)?|va|v\.a\.)$", aa, re.I): aa = ""          # a compilation's "Various Artists" would hide who sings it
    before = SF.current(rel)
    akey = SF.audio_key(full)
    saved = SF.read_tags(full)
    SF.write_tags(full, {"Title": title, "Artist": artist, "AlbumArtist": aa or artist, "Album": album, "Year": year, "Track": track})
    h = __import__("archiver").sha256(full)
    media.audit("song-retagged", source=rel, dest_abs=full, sha256=h, tags={"title": title, "artist": artist, "album": album, "year": year, "track": track},
                reason="wrong song fixed by the owner (web UI)")
    new = SF.dest_for(rel, title, artist, album, year, track, aa)
    moves = []
    try:
        if new != rel:
            files, done, failed = archmove.run([{"old": rel, "new": new, "folder": False}], media.audit, why="wrong song fixed: filed under its right album")
            if failed:
                SF.restore_tags(full, saved)
                raise ValueError("couldn't move it: %s (its tags were put back)" % failed[0]["why"])
            moves = [{"old": n, "new": o, "folder": False} for o, n, _f in done]      # as archive-move: undo moves new → old
            _after_archive_moves(files, done)
        else:
            _reindex([rel])
    except Exception:
        raise
    vwas = SF.vcd_point(rel, new, {"title": title, "artist": artist, "album": album, "year": year})
    if vwas:
        try:
            import vcd; vcd.rebuild_all(lambda *a: None)
        except Exception: pass
    rej = [r for r in body.get("reject") or [] if isinstance(r, dict)][:20]
    rej = [{"acoustid": str(r.get("acoustid") or "")[:40], "recording": str(r.get("recording") or "")[:40], "title": _clean_name(r.get("title")),
            "artist": _clean_name(r.get("artist")), "album": _clean_name(r.get("album")), "at": dt.datetime.now().isoformat(timespec="seconds")} for r in rej]
    if before.get("title"):                                   # the names it was filed under were wrong: never offer them again
        rej.append({"acoustid": "", "recording": "", "title": before["title"], "artist": before.get("artist") or "", "album": before.get("album") or "",
                    "at": dt.datetime.now().isoformat(timespec="seconds")})
    rej = [r for r in rej if not (_norm_nm(r["title"]) == _norm_nm(title) and _norm_nm(r["artist"]) == _norm_nm(artist) and _norm_nm(r["album"]) == _norm_nm(album))]
    added = SF.add_rejected(akey, rej)
    flag = SF.set_flag(new, None) if new != rel else None
    flag = SF.set_flag(rel, None) or flag
    was_nm = "“%s”%s" % (before.get("title") or os.path.basename(rel), " by " + before["artist"] if before.get("artist") else "")
    same = _norm_nm(before.get("title")) == _norm_nm(title) and _norm_nm(before.get("artist")) == _norm_nm(artist)
    what = ("Fixed a wrong album: %s was on %s, now on %s" % (was_nm, before.get("album") or "Unknown album", album or "Unknown album")) if same \
        else "Fixed a wrong song: %s is now “%s” by %s" % (was_nm, title, artist)
    e = D.log("song-fix", new, what,
              ("moved to %s" % os.path.dirname(new) if new != rel else "names fixed, it stays where it is") + (" · %d virtual CD%s updated" % (len(vwas), "" if len(vwas) == 1 else "s") if vwas else ""),
              {"path": new, "old": rel, "moves": moves, "tags": saved, "vcd": vwas, "flag": flag, "audio": akey, "rejected": added})
    media.audit("song-fixed", source=rel, dest_abs=os.path.join(ARCHIVE, new), reason="%s → “%s” by %s%s · rejected: %s" % (
        was_nm, title, artist, " on " + album if album else "", ", ".join("%s — %s%s" % (r["artist"], r["title"], " (%s)" % r["album"] if r["album"] else "") for r in added) or "none new"), by="owner (web UI)")
    _review_cache["v"] = None; uiapi.library_forget()
    return {"ok": True, "path": new, "moved": new != rel, "decision": e["id"], "vcds": len(vwas), "rejected": len(added)}


def _norm_nm(s): return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _undo_song_fix(e):
    """Put a fixed song back: the file to where it was, its earlier tags, the virtual CDs and the flag as they were."""
    import songfix as SF, archmove
    u = e["undo"]; cur, old = u["path"], u["old"]
    full = os.path.join(ARCHIVE, cur)
    if not os.path.isfile(full): raise ValueError("the song isn't at %s any more (moved again?), so there's nothing to put back" % cur)
    if cur != old and os.path.exists(os.path.join(ARCHIVE, old)): raise ValueError("something else is at %s now" % old)
    SF.restore_tags(full, u.get("tags") or {})
    if u.get("moves"):
        files, done, failed = archmove.run(u["moves"], media.audit, why="undo: wrong-song fix taken back", pin=False)
        if failed: raise ValueError("tags put back, but it couldn't move back: %s" % failed[0]["why"])
        _after_archive_moves(files, done)
    else:
        _reindex([cur])
    SF.vcd_restore(u.get("vcd") or [], cur)
    if u.get("vcd"):
        try:
            import vcd; vcd.rebuild_all(lambda *a: None)
        except Exception: pass
    if u.get("flag"): SF.set_flag(old, {k: v for k, v in u["flag"].items() if k != "path"})
    if u.get("rejected"): SF.remove_rejected(u.get("audio") or "", u["rejected"])
    media.audit("song-fix-undone", source=cur, dest_abs=os.path.join(ARCHIVE, old), reason="undo: back to its earlier names and place", by="owner (web UI)")
    uiapi.library_forget()
    return "Back as it was, in %s" % os.path.dirname(old)


def _undo_song_flag(e):
    import songfix as SF
    u = e["undo"]; was = u.get("was")
    SF.set_flag(u["path"], {k: v for k, v in was.items() if k != "path"} if was else None)
    media.audit("song-flag-undone", source=u["path"], reason="undo: " + e["title"])
    return "Marked again" if was else "Mark taken off"


def _songs_marked_wrong():
    """Needs you: one card for every song marked "Not sure". Each row can be fixed or cleared on the card itself."""
    import songfix as SF
    fl = SF.flagged()
    if not fl: return []
    songs = []
    for x in fl:
        if ruleset.in_nsfw(x.get("path") or ""): continue
        songs.append({"path": x["path"], "title": x.get("title") or os.path.basename(x["path"]), "artist": x.get("artist") or "",
                      "album": x.get("album") or "", "at": x.get("at"), "gone": not os.path.isfile(os.path.join(ARCHIVE, x["path"]))})
    if not songs: return []
    n = len(songs)
    return [{"id": "Songs marked wrong", "group": "songs", "kind": "songs-wrong", "tone": "warn", "action": "songs-wrong",
             "title": "%d song%s you marked as maybe wrong" % (n, "" if n == 1 else "s"),
             "why": ("You said “Not sure” about this song. It's still where it was filed. " if n == 1 else "You said “Not sure” about these songs. Each one is still where it was filed. ")
                    + "Listen again, search by name or type the names, or say it's right after all.",
             "stable": "|".join(sorted(s["path"] for s in songs)), "songs": songs[:200]}]


GET.update({"/api/archive-folders": api_archive_folders, "/api/not-yet": api_not_yet})
GET.update({"/api/song-fix": api_song_fix_get})
POST.update({"/api/song-fix": api_song_fix})


# ---- Plugins (Settings › Plugins): list them, turn one on or off. Their own routes are /api/plugins/<id>/<name>.
# ---- Recorder (Bring in › Recorder): vinyl and cassettes into Music/Analog. See recorder.py


def api_recorder(qs):
    import recorder
    if qs.get("session"): return recorder.view((qs.get("session") or [""])[0])
    if qs.get("live"): return {"live": recorder.status()}
    return {"devices": recorder.devices(bool(qs.get("again"))), "live": recorder.status(), "sessions": recorder.sessions(), "free_gb": recorder._free_gb(),
            "folder": recorder.ROOT_REL}


def api_recorder_post(b):
    import recorder
    a, sid = b.get("action"), str(b.get("session") or "")
    if a == "monitor": return recorder.monitor(bool(b.get("on")), b.get("device"), b.get("inputs"))
    if a == "new": return recorder.new(str(b.get("medium") or ""))
    if a == "record": return recorder.record(sid, b.get("device"), b.get("inputs"))
    if a == "stop": return recorder.stop()
    if a == "pick-file":                    # the Mac's own file picker; the chosen file is only read
        r = subprocess.run(["osascript", "-e", 'POSIX path of (choose file with prompt "Pick a recording of one side (WAV, AIFF or FLAC). It is only read." of type {"public.audio"})'],
                           capture_output=True, text=True)
        if r.returncode != 0: return {"cancelled": True}
        return {"session": recorder.add_file(sid, r.stdout.strip())}
    if a == "lookup": return {"candidates": recorder.lookup(str(b.get("artist") or ""), str(b.get("album") or ""))}
    if a == "album": return recorder.set_album(sid, b.get("album") or {})
    if a == "info": return recorder.set_info(sid, b.get("info") or {})
    if a == "cuts": return recorder.set_cuts(sid, str(b.get("side") or ""), b.get("cuts") or [])
    if a == "titles": return recorder.set_titles(sid, b.get("titles") or [])
    if a == "remove-side": return recorder.remove_side(sid, str(b.get("side") or ""))
    if a == "file": return recorder.file_into_archive(sid)
    if a == "discard": return recorder.discard(sid)
    if a == "reveal":
        if b.get("filed"): p = os.path.join(ARCHIVE, recorder.load(sid)["filed"]["folder"])           # the album in Music/Analog
        else: p = os.path.join(ARCHIVE, recorder.ROOT_REL, sid) if sid else os.path.join(ARCHIVE, recorder.ROOT_REL)
        if not os.path.exists(p): raise ValueError("that folder isn't there any more")
        subprocess.Popen(["open", p]); return {"ok": True}
    raise ValueError("unknown action")


GET.update({"/api/recorder": api_recorder})
POST.update({"/api/recorder": api_recorder_post})


# ---- Arkstead's own optional parts (Settings › Plugins & features). See features.py
def api_features(qs):
    import features
    return features.listing()


def api_features_post(b):
    import features
    if b.get("action") in ("on", "off"): return features.set_on(str(b.get("id") or ""), b.get("action") == "on")
    raise ValueError("unknown action")


GET.update({"/api/features": api_features})
POST.update({"/api/features": api_features_post})


def api_plugins(qs):
    import plugins
    if qs.get("page"): return plugins.page_html((qs.get("page") or [""])[0])     # as JSON: never opened as a page of this site
    return plugins.listing()


def api_plugins_post(body, see=None):
    import plugins
    a = body.get("action")
    if a in ("on", "off"):
        pid = str(body.get("id") or "")
        before = next((p for p in plugins.listing()["plugins"] if p["id"] == pid), None)
        r = plugins.set_on(pid, a == "on")
        was = plugins._last_change.get(pid)
        name = (before or {}).get("name") or pid
        import decisions as D
        if a == "on" and was:
            new = [x["text"] for x in (before or {}).get("permissions") or [] if x.get("new")]
            title, did = "Let %s use more" % name, ("approved: " + "; ".join(plugins.PERM_SHORT.get(x["id"], x["id"]) for x in (before or {}).get("permissions") or [] if x.get("new"))) if new else "approved what it asks for"
        elif a == "on": title, did = "Turned on %s" % name, "it can use what it asks for"
        else: title, did = "Turned off %s" % name, "its page and buttons went away; what it saved stays"
        r["decision"] = D.log("plugin-perms", pid, title, did, {"was": was})["id"]
        _review_cache["v"] = None
        return r
    if a == "ask":                          # a plugin's page asking through the bridge (the page knows which frame asked)
        return {"result": plugins.ask_from_page(str(body.get("id") or ""), str(body.get("fn") or ""), body.get("args") or {}, see)}
    if a == "publish":                      # Arkstead's own page asked you first; a plugin's frame can't send requests
        return plugins.publish(str(body.get("id") or ""), str(body.get("file") or ""), body.get("info") or {})
    if a == "set-aside":
        return plugins.set_aside(str(body.get("id") or ""), str(body.get("file") or ""))
    if a == "reveal":                       # the folder for plugins you add yourself
        d = plugins.listing()["folder"]; os.makedirs(d, exist_ok=True)
        subprocess.Popen(["open", d]); return {"ok": True, "folder": d}
    raise ValueError("on, off or reveal")


# ---- the AirPlay & Cast parts (helperenv.py): owner only, set up as a background task from the page
def api_helper_env(qs):
    import helperenv
    st = helperenv.status()
    with _task_lock:
        t = next((x for x in reversed(_TASKS) if x["kind"] == "helper-env"), None)
    st["task"] = _task_view(t) if t else None
    return st


def api_helper_env_post(b):
    """Runs from the task queue (TASK_KINDS "helper-env"): the page starts it with POST /api/task."""
    import helperenv, decisions as D
    if b.get("action") != "install": raise ValueError("unknown action")
    r = helperenv.install(b)
    media.audit("helper-env", reason="set up the AirPlay & Cast parts (pyatv, srptools<2, pychromecast)%s" % (" in a new environment" if r["fresh"] else ""))
    r["decisions"] = [D.log("helper-env", "AirPlay & Cast", "Set up AirPlay & Cast",
                            ("downloaded pyatv and pychromecast into a new helper environment" if r["fresh"] else "added %s to the helper environment" % (" and ".join(r["added"]) or "nothing new")),
                            {"fresh": r["fresh"], "added": r["added"]})["id"]]
    return r


GET.update({"/api/helper-env": api_helper_env})
POST.update({"/api/helper-env": api_helper_env_post})
GET.update({"/api/plugins": api_plugins})
POST.update({"/api/plugins": api_plugins_post})


# ---- Dislike / Tired: songs you never want to hear, or want a 30-day break from
def api_marks(qs):
    m = media.marks()
    return {"dislike": sorted(m["dislike"]), "tired": m["tired"], "days": media.TIRED_DAYS}


def api_marks_post(body):
    paths = body.get("paths") or []
    if not paths and body.get("query"):              # ticked rows in Find & select (albums mark every file in them; any kind)
        paths = [r["path"] for r in media.files_for(body["query"], body.get("keys")) ]
    return media.set_mark(paths, body.get("mark"))


GET.update({"/api/marks": api_marks})
POST.update({"/api/marks": api_marks_post})
POST.update({"/api/archive-move": api_archive_move, "/api/copy-in": api_copy_in})
POST.update({"/api/tidy": api_tidy_post, "/api/trash": api_trash})

MOVIE_EXT = {"mp4", "m4v", "mkv", "mov", "avi", "mpg", "mpeg", "wmv", "webm", "ts", "m2ts", "vob"}


def api_movie(body):
    """"This is a movie…": copy a video from Videos into Videos/Movies/Title (Year)/Title (Year).ext and check the copy
    by sha256. The original is never touched here; the owner can move it to the Trash afterwards (recoverable)."""
    rel = str(body.get("path") or "").strip("/")
    src = archive_file(rel)
    ext = os.path.splitext(rel)[1].lower().lstrip(".")
    V = ruleset.folder("videos")
    if not rel.startswith(V + "/") or rel.startswith(V + "/Movies/") or ext not in MOVIE_EXT:
        raise ValueError("pick a video in Videos that isn't already a movie")
    title = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", str(body.get("title") or "")).strip(" .")
    title = re.sub(r"\s+", " ", title)[:120]
    if not title: raise ValueError("give the movie a title")
    year = str(body.get("year") or "").strip()
    if year and not (re.fullmatch(r"\d{4}", year) and 1880 <= int(year) <= 2100): raise ValueError("the year should look like 1999")
    name = "%s (%s)" % (title, year) if year else title
    drel = "%s/Movies/%s/%s.%s" % (V, name, name, ext)
    dest = os.path.join(ARCHIVE, drel)
    if os.path.exists(dest): raise ValueError("there's already a movie at " + drel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    try:
        shutil.copy2(src, tmp)
        h1, h2 = media._sha(src), media._sha(tmp)
        if h1 != h2: raise RuntimeError("the copy didn't match the original; nothing was kept")
        os.rename(tmp, dest)
    finally:
        if os.path.exists(tmp): os.remove(tmp)
    media.audit("copied", source_abs=src, dest_abs=dest, sha256=h1, reason="owner marked it as a movie (web UI)")
    try:
        c = media.db(); r = media.row_for(drel, os.stat(dest))
        c.execute("INSERT OR REPLACE INTO items (%s) VALUES (%s)" % (",".join(media.COLS), ",".join("?" * len(media.COLS))), [r.get(k) for k in media.COLS])
        c.commit(); c.close()
    except Exception: pass          # the next library rebuild picks it up anyway
    uiapi.library_forget()
    return {"path": drel, "sha256": h1}


POST.update({"/api/movie": api_movie})



# ---------------- decisions you can take back, and Arkstead's 30-day Trash (decisions.py)
def _decision_preview(did):
    """What keeping what was read / setting aside would mean for a disc: files that may be lost, files waiting, the image."""
    d = _disc_row(did) or {}
    notes = d.get("notes") or ""
    m = re.search(r"([\d.]+)% read", notes)
    out = {"id": did, "kind": d.get("kind"), "state": d.get("state"), "read_pct": float(m.group(1)) if m else None,
           "lost": [], "lost_n": 0, "waiting": 0, "image": None, "image_size": None,
           "until": (dt.date.today() + dt.timedelta(days=30)).isoformat(), "nsfw": bool(d.get("nsfw"))}
    if d.get("kind") == "audio-cd":
        m2 = re.search(r"UNREADABLE track\(s\) ([\d, ]+)", notes)
        if m2: out["lost"] = ["Track %s" % t.strip() for t in m2.group(1).split(",") if t.strip()]
    else:
        try:
            inc = json.load(open(os.path.join(SYSTEM, "discs", did, "incomplete.json")))
            if isinstance(inc, dict): inc = inc.get("files") or []          # {"checked", "read_pct", "files": [...]}
            out["lost"] = [os.path.basename(x if isinstance(x, str) else x.get("path") or x.get("name") or "") for x in inc]
        except Exception: pass
    out["lost_n"] = len(out["lost"])
    if out["nsfw"]: out["lost"] = []                 # counts only, no names
    out["lost"] = out["lost"][:40]
    try:
        import archiver as ar
        c = ar.db()
        src = c.execute("SELECT id FROM sources WHERE name=?", (did,)).fetchone()
        if src: out["waiting"] = c.execute("SELECT COUNT(*) FROM plan WHERE source_id=? AND action='copy' AND status IN ('pending','approved')", (src[0],)).fetchone()[0]
        c.close()
    except Exception: pass
    if d.get("image"):
        ip = os.path.join(ARCHIVE, d["image"])
        if os.path.exists(ip):
            import decisions as D
            out["image"] = os.path.basename(ip); out["image_size"] = D._size(ip)
    return out


def api_decision_preview(qs):
    did = (qs.get("id") or [""])[0]
    if not DISC_RX.match(did): raise ValueError("bad disc id")
    return _decision_preview(did)


def api_decisions(qs):
    import decisions as D
    dismissed = _review_dismissed(); rows = []; seen_keys = set(); seen_aside = set()
    for e in D.entries():
        keys = e["undo"].get("keys") or []; seen_keys |= set(keys)
        r = {"id": e["id"], "at": e["at"], "item": e["item"], "kind": e["kind"], "title": e["title"], "did": e["did"], "way": None, "note": ""}
        if e["undone_at"]: r["way"] = "undone"; r["note"] = "undone %s" % e["undone_at"][:16].replace("T", " ")
        elif e["kind"] in ("keep-read", "hide", "keep-unnamed"):
            r["way"] = "undo" if any(k in dismissed for k in keys) else "moot"
            if r["way"] == "moot": r["note"] = "the notice changed since, so it shows again by itself"
        elif e["kind"] == "archive-accept": r["way"] = "undo"
        elif e["kind"] == "disc-fine":
            if (_disc_row(e["item"]) or {}).get("state") == "done": r["way"] = "undo"
            else: r["note"] = "the disc has changed since"
        elif e["kind"] == "people": r["way"] = "undo"
        elif e["kind"] == "dup-choice": r["way"] = "undo"
        elif e["kind"] == "archive-dups": r["way"] = "undo"
        elif e["kind"] == "away-access": r["way"] = "undo"
        elif e["kind"] == "home-https":
            if e["undo"].get("op") == "setup": r["way"] = "undo"
            else: r["note"] = "set it up again to bring it back"
        elif e["kind"] == "karaoke-queue": r["way"] = "undo" if (e.get("undo") or {}).get("op") else None
        elif e["kind"] == "replaygain": r["way"] = "undo"
        elif e["kind"] == "archive-move": r["way"] = "undo"
        elif e["kind"] == "song-fix":
            if os.path.isfile(os.path.join(ARCHIVE, e["undo"].get("path") or "-")): r["way"] = "undo"
            else: r["note"] = "the song has moved again since"
        elif e["kind"] == "song-flag": r["way"] = "undo"
        elif e["kind"] == "genres": r["way"] = "undo"
        elif e["kind"] == "recorder-file": r["way"] = "undo"
        elif e["kind"] == "disc-file":
            import vcd as _V
            if _V.load(e["item"]): r["way"] = "undo"
        elif e["kind"] == "vcd-edit":
            import vcd as _V
            cur = _V.load(e["item"]) or {}
            if cur and {k: cur.get(k) or "" for k in ("name", "artist", "year")} == e["undo"].get("after"): r["way"] = "undo"
            else: r["note"] = "changed again since" if cur else "the virtual CD isn't there any more"
        elif e["kind"] == "plugin-publish":
            if os.path.islink(os.path.join(ARCHIVE, ruleset.current_path(e["undo"].get("link") or "-"))): r["way"] = "undo"
            else: r["note"] = "the link isn't there any more"
        elif e["kind"] in ("plugin-perms", "helper-env"): r["way"] = "undo"
        elif e["kind"] == "plugin-trash":
            if D.trash_has(e["undo"].get("trash_id")): r["way"] = "undo"
            else: g = D.trash_gone(e["undo"].get("trash_id")); r["note"] = "deleted for good (%s)" % (g["why"] if g else "restored from the Trash")
        elif e["kind"] == "recorder-discard":
            if D.trash_has(e["undo"].get("trash_id")): r["way"] = "undo"
            else: g = D.trash_gone(e["undo"].get("trash_id")); r["note"] = "deleted for good (%s)" % (g["why"] if g else "restored from the Trash")
        elif e["kind"] == "lyrics-remove":
            tid = e["undo"].get("trash_id")
            if D.trash_has(tid): r["way"] = "undo"
            else: g = D.trash_gone(tid); r["note"] = "deleted for good (%s)" % (g["why"] if g else "restored from the Trash")
        elif e["kind"] == "set-aside":
            seen_aside.add(e["item"]); r["way"] = "undo"; tid = e["undo"].get("trash_id")
            if tid and not D.trash_has(tid):
                g = D.trash_gone(tid)
                r["note"] = "image deleted for good (%s)" % (g["why"] if g else "no longer in the Trash")
            elif tid:
                t = next((x for x in D.trash_list()["items"] if x["id"] == tid), None)
                if t and t["days_left"] is not None: r["note"] = "image in Trash, %d day%s left" % (t["days_left"], "" if t["days_left"] == 1 else "s")
        rows.append(r)
    for k, v in dismissed.items():                      # decisions made before this log existed
        if k in seen_keys: continue
        parts = k.split(":")
        rows.append({"id": None, "key": k, "at": v.get("at") or "", "item": parts[1] if len(parts) > 1 else k,
                     "kind": "keep-read" if v.get("action") == "accept" else "hide",
                     "title": "Kept what was read" if v.get("action") == "accept" else "Hid a notice",
                     "did": ("still retried on re-insert" if v.get("action") == "accept" else "“%s” hidden · nothing moved" % (v.get("title") or "")),
                     "way": "bring-back", "note": ""})
    for x in dq("SELECT id, notes, finished, image FROM discs WHERE state='rejected'"):
        if x["id"] in seen_aside: continue
        gone = x["image"] and not os.path.exists(os.path.join(ARCHIVE, x["image"]))
        rows.append({"id": None, "at": x["finished"] or "", "item": x["id"], "kind": "set-aside", "title": "Set aside, import nothing",
                     "did": "nothing imported", "way": "none",
                     "note": "image deleted for good when the Mac's Trash was emptied" if gone else "from before Decisions: can't be undone here"})
    rows.sort(key=lambda r: r["at"] or "", reverse=True)
    return {"rows": rows, "can_undo": sum(1 for r in rows if r["way"] in ("undo", "bring-back"))}


def _undo_set_aside(e):
    import decisions as D, archiver as ar
    u = e["undo"]; msg = []
    if u.get("trash_id"):
        if D.trash_has(u["trash_id"]): D.trash_restore(u["trash_id"]); msg.append("image back from the Trash")
        else: msg.append("the image was already deleted for good")
    back = 0
    if u.get("sid"):
        c = ar.db()
        if u.get("tops"):
            c.execute("DELETE FROM plan_overrides WHERE source_id=? AND prefix IN (%s)" % ",".join("?" * len(u["tops"])), (u["sid"], *u["tops"]))
            for o in u.get("overrides") or []:
                c.execute("INSERT OR REPLACE INTO plan_overrides(%s) VALUES(%s)" % (",".join(o), ",".join("?" * len(o))), tuple(o.values()))
        for pid, act, reason in u.get("plan") or []:
            back += c.execute("UPDATE plan SET action=?, reason=? WHERE id=? AND status='pending' AND reason='disc rejected by owner'", (act, reason, pid)).rowcount
        c.commit(); c.close()
    with sqlite3.connect(DISCS_DB) as dc:
        dc.execute("UPDATE discs SET state=?, notes=? WHERE id=? AND state='rejected'", (u.get("prev_state") or "review", u.get("prev_notes"), e["item"]))
    if back: msg.insert(0, "%d file%s waiting for you again" % (back, "" if back == 1 else "s"))
    msg.insert(0, "%s is no longer set aside" % e["item"])
    media.audit("decision-undone", id=e["item"], reason="set aside undone: " + " · ".join(msg))
    _cache.pop("discs", None)
    return " · ".join(msg)


def api_decisions_post(b):
    import decisions as D
    a = b.get("action")
    if a == "bring-back":
        k = b.get("key") or ""
        api_review_post({"action": "restore", "keys": [k]})
        return {"ok": True, "msg": "Brought back to Needs you"}
    if a != "undo": raise ValueError("unknown action")
    e = D.get(b.get("id") or "")
    if not e: raise ValueError("unknown decision")
    if e["undone_at"]: raise ValueError("already undone")
    if e["kind"] in ("keep-read", "hide", "keep-unnamed"):
        api_review_post({"action": "restore", "keys": e["undo"].get("keys") or []})
        msg = "Back in Needs you"
    elif e["kind"] == "archive-accept":
        import integrity as _I
        _I.unaccept(e["undo"]["row"])
        msg = "Flagged again in Archive check"
    elif e["kind"] == "replaygain":
        import replaygain as _RG
        n = _RG.undo_async(e["undo"].get("folders") or [], e["undo"].get("started"))
        msg = "Taking the ReplayGain tags back out of %d song%s in the background" % (n, "" if n == 1 else "s")
    elif e["kind"] == "genres":
        import genres
        n = genres.undo(e["undo"].get("file") or "")
        msg = "%d song%s back to their earlier genres" % (n, "" if n == 1 else "s")
    elif e["kind"] == "archive-dups":
        import dupscan
        msg = dupscan.undo(e)
        back = [t["path"] for t in e["undo"].get("trash") or []]
        if back: _reindex(back)
        _review_cache.update(t=0)
    elif e["kind"] == "dup-choice":
        import clash
        msg = clash.undo(e); _cache.pop("overview", None)
    elif e["kind"] == "lyrics-remove":
        import lyrics as _L
        D.trash_restore(e["undo"]["trash_id"]); _L.restored(e["undo"]["path"])
        msg = "Lyrics put back"
    elif e["kind"] == "archive-move":
        msg = _undo_archive_move(e)
    elif e["kind"] == "song-fix":
        msg = _undo_song_fix(e)
    elif e["kind"] == "song-flag":
        msg = _undo_song_flag(e)
    elif e["kind"] == "recorder-file":
        import recorder
        msg = recorder.undo_file(e)
    elif e["kind"] == "disc-file":
        msg = _undo_disc_file(e)
    elif e["kind"] == "disc-back":
        with sqlite3.connect(DISCS_DB) as dc:
            n = dc.execute("UPDATE discs SET state='rejected', notes=? WHERE id=? AND state='error'", (e["undo"].get("prev_notes"), e["item"])).rowcount
        _cache.pop("discs", None)
        if not n: raise ValueError("%s has been used since, so it can't simply be set aside again" % e["item"])
        msg = "%s is set aside again" % e["item"]
    elif e["kind"] == "vcd-edit":
        msg = _undo_vcd_edit(e)
    elif e["kind"] == "people":
        msg = _undo_people(e); media.audit("people", reason="undo: " + msg)
    elif e["kind"] == "karaoke-queue":
        import party
        msg = party.undo(e["undo"]); media.audit("karaoke-queue", reason="undo: " + msg)
    elif e["kind"] == "plugin-publish":
        import plugins
        msg = plugins.undo_publish(e)
    elif e["kind"] == "plugin-perms":
        import plugins
        plugins.put_back(e["item"], e["undo"].get("was"))
        msg = "Back to what was approved before" if e["undo"].get("was") else "Turned off again"
    elif e["kind"] == "home-https":
        msg = _undo_home_https(e)
    elif e["kind"] == "helper-env":
        import helperenv
        msg = helperenv.undo(e["undo"]); media.audit("helper-env", reason="undo: " + msg)
    elif e["kind"] == "plugin-trash":
        D.trash_restore(e["undo"]["trash_id"])
        msg = "Put back in the plugin's folder"
    elif e["kind"] == "recorder-discard":
        D.trash_restore(e["undo"]["trash_id"])
        msg = "The recording is back on the Recorder page"
    elif e["kind"] == "disc-fine":
        dc = sqlite3.connect(DISCS_DB)
        try:
            if dc.execute("UPDATE discs SET state=? WHERE id=? AND state='done'", (e["undo"].get("prev_state") or "review", e["item"])).rowcount != 1:
                raise ValueError("%s has changed since" % e["item"])
            dc.commit()
        finally: dc.close()
        _cache.pop("discs", None); _review_cache["v"] = None
        msg = "%s is waiting for a check again" % e["item"]
    elif e["kind"] == "away-access":
        msg = _undo_away(e)
    elif e["kind"] == "away-access":
        msg = _undo_away(e)
    elif e["kind"] == "set-aside":
        if (_disc_row(e["item"]) or {}).get("state") != "rejected": raise ValueError("%s isn't set aside any more" % e["item"])
        msg = _undo_set_aside(e)
    else: raise ValueError("this decision can't be undone")
    D.mark_undone(e["id"], msg)
    _review_cache["v"] = None
    return {"ok": True, "msg": msg}


def api_arktrash(qs):
    import decisions as D
    r = D.trash_list()
    for x in r["items"]:                  # NSFW items: no names in the list
        if ruleset.in_nsfw(x["orig"]) or ruleset.folder("nsfw") in (x.get("came_from") or ""): x["nsfw"] = True
    return r


def api_arktrash_post(b):
    import decisions as D
    a, tid = b.get("action"), b.get("id") or ""
    if a == "restore":
        e = D.trash_restore(tid)
        uiapi.library_forget()
        return {"ok": True, "msg": "Put back at %s" % e["orig"]}
    if a == "keep":
        d = b.get("days")
        if d not in (None, 30, 60, 365): raise ValueError("pick 30 days, 60 days, 1 year or until you delete it")
        e = D.trash_keep(tid, d); return {"ok": True, "until": e["until"]}
    if a == "delete":
        if b.get("confirm") is not True: raise ValueError("confirm first")
        D.trash_delete(tid); return {"ok": True}
    if a == "empty":
        if b.get("confirm") is not True: raise ValueError("confirm first")
        return {"ok": True, "n": D.trash_empty()}
    if a == "reveal":
        p = os.path.join(D.TRASH_DIR, tid) if tid else D.TRASH_DIR
        if not os.path.isdir(p): raise ValueError("not there")
        subprocess.run(["open", p], timeout=10); return {"ok": True}
    raise ValueError("unknown action")


def api_dups(qs):
    import dupscan
    return dupscan.results()


def api_dups_post(b):
    import dupscan
    a = b.get("action")
    if a == "scan":
        if b.get("wait"):
            r = dupscan.scan(); _review_cache.update(t=0)
            n = len(r["groups"])
            return {"ok": True, "groups": n, "checked": r["checked"], "msg": "%d duplicate song%s found" % (n, "" if n == 1 else "s")}
        threading.Thread(target=dupscan.scan, daemon=True).start(); return {"ok": True}
    if a == "resolve":
        msg, e = dupscan.resolve(b.get("id") or "", b.get("keep") or "")
        _review_cache.update(t=0)
        for k in [k for k in list(_cache) if k in ("library", "overview") or k.startswith("recent:")]: _cache.pop(k, None)
        return {"ok": True, "msg": msg, "decision": e["id"]}
    raise ValueError("unknown action")


def api_clash(qs):
    """Files that couldn't be copied because a different file already has their name, each compared with it."""
    import clash
    src = (qs.get("source") or [""])[0] or None
    return {"items": [clash.compare(r) for r in clash.rows(src)[:60]]}


def api_clash_post(b):
    import clash
    msg, e = clash.resolve(int(b.get("pid") or 0), b.get("choice") or "")
    for k in ("overview", "discs"): _cache.pop(k, None)
    return {"ok": True, "msg": msg, "decision": e["id"]}


GET.update({"/api/decisions": api_decisions, "/api/decision-preview": api_decision_preview, "/api/arktrash": api_arktrash, "/api/clash": api_clash, "/api/dups": api_dups})
POST.update({"/api/decisions": api_decisions_post, "/api/arktrash": api_arktrash_post, "/api/clash": api_clash_post, "/api/dups": api_dups_post})


# ---------------- local network access (phones and other computers on the same Wi-Fi) ----------------
NET_FILE = os.path.join(SYSTEM, "status", "_network.json")
import homehttps  # noqa: E402  (secure address at home)
HOME_HTTPS_TEST_PORT = int(os.environ.get("ARKSTEAD_HH_PORT") or 0) if homehttps.TEST else 0
LAN = {"srv": None, "error": None, "lock": threading.Lock()}

def _net_settings():
    try: d = json.load(open(NET_FILE))
    except Exception: d = {}
    return {"enabled": bool(d.get("enabled")), "port": int(d.get("port") or PORT)}

def _local_host_name():
    try: return subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception: return ""

_NAMES = {"t": 0, "v": set()}
def _lan_names():
    if time.time() - _NAMES["t"] < 60: return _NAMES["v"]
    import socket
    n = {socket.gethostname().lower().rstrip(".")}
    lh = _local_host_name().lower()
    if lh: n |= {lh, lh + ".local"}
    _NAMES["v"] = {x for x in n if x}; _NAMES["t"] = time.time()
    return _NAMES["v"]

class _DualStack(ThreadingHTTPServer):
    """Listens on every network address, IPv4 and IPv6 (phones often reach a Mac's .local name over IPv6)."""
    import socket as _s
    address_family = _s.AF_INET6
    def server_bind(self):
        import socket
        try: self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except Exception: pass
        super().server_bind()

def _lan_ips():
    """This Mac's IPv4 addresses on its networks (Wi-Fi/Ethernet first, VPN-style ones after)."""
    out = []
    try:
        txt = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
        for ip in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", txt):
            if not ip.startswith(("127.", "169.254.")): out.append(ip)
    except Exception: pass
    home = [i for i in out if i.startswith(("192.168.", "10.")) or re.match(r"172\.(1[6-9]|2\d|3[01])\.", i)]
    return home + [i for i in out if i not in home]

def lan_apply():
    """Start, restart or stop the network listener to match the saved settings. Returns an error or None."""
    with LAN["lock"]:
        old = LAN["srv"]; LAN["srv"] = None
        if old:
            try: old.shutdown(); old.server_close()
            except Exception: pass
        cfg = _net_settings(); LAN["error"] = None
        if not cfg["enabled"]: return None
        try:
            try: srv = _DualStack(("::", cfg["port"]), H)
            except OSError as e6:
                if e6.errno == 48: raise
                srv = ThreadingHTTPServer(("0.0.0.0", cfg["port"]), H)
        except OSError as e:
            LAN["error"] = ("Port %d is already used by another app — pick another." % cfg["port"]) if e.errno == 48 else str(e)
            return LAN["error"]
        srv.lan = True; srv.daemon_threads = True; LAN["srv"] = srv
        threading.Thread(target=srv.serve_forever, daemon=True, name="lan").start()
        print("Arkstead also on the local network, port %d" % cfg["port"], flush=True)
        return None


def lan_apply_all():
    err = lan_apply()
    home_https_apply()
    return err

def _firewall():
    try:
        t = subprocess.run(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"], capture_output=True, text=True, timeout=3).stdout
        return "on" if "enabled" in t.lower() else "off"
    except Exception: return "unknown"

def api_network(qs):
    import qr
    cfg = _net_settings(); lh = _local_host_name()
    urls = []
    if cfg["enabled"] and LAN["srv"]:
        if lh: urls.append({"url": "http://%s.local:%d" % (lh, cfg["port"]), "kind": "name"})
        for ip in _lan_ips():
            vpn = bool(re.match(r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.", ip))   # Tailscale-style addresses
            urls.append({"url": "http://%s:%d" % (ip, cfg["port"]), "kind": "vpn" if vpn else "ip"})
    first = next((u["url"] for u in urls if u["kind"] == "ip"), urls[0]["url"] if urls else None)
    import tailnet
    sec = tailnet.secure_url()
    if sec:                                            # the phone's mic works only on https: prefer it
        urls.insert(0, {"url": sec, "kind": "secure"}); first = sec
    if HOME_HTTPS["url"] and LAN["srv"]:                # the secure address at home: phones' mics work there, guests' too
        urls.insert(0, {"url": HOME_HTTPS["url"], "kind": "secure", "home": True}); first = HOME_HTTPS["url"]
    svg = None
    if first:
        m = qr.encode(first); svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + qr.svg_rects(m, 0, 0, 200) + "</svg>"
    return {"enabled": cfg["enabled"], "port": cfg["port"], "running": bool(LAN["srv"]), "error": LAN["error"],
            "urls": urls, "qr_url": first, "qr_svg": svg, "firewall": _firewall(), "app_port": PORT, "name": lh}

def api_network_post(b):
    cfg = _net_settings()
    if b.get("enabled") and not cfg["enabled"] and not people.owner_set():
        return dict(api_network({}), error="Set an owner passphrase in Settings › People first: it's how you sign in from your other devices, and nobody gets in without signing in.")
    if "enabled" in b: cfg["enabled"] = bool(b["enabled"])
    if "port" in b:
        try: port = int(b["port"])
        except Exception: return {"error": "The port must be a number."}
        if not 1024 <= port <= 65535: return {"error": "Pick a port between 1024 and 65535."}
        cfg["port"] = port
    os.makedirs(os.path.dirname(NET_FILE), exist_ok=True)
    tmp = NET_FILE + ".tmp"; json.dump(cfg, open(tmp, "w")); os.replace(tmp, NET_FILE)
    try: import archiver as ar; ar.audit_file("network-access", enabled=cfg["enabled"], port=cfg["port"])
    except Exception: pass
    err = lan_apply_all()
    r = api_network({})
    if err: r["error"] = err
    return r

GET.update({"/api/network": api_network})
POST.update({"/api/network": api_network_post})


# ---- Use Arkstead away from home: Tailscale Serve gives an https address on the owner's tailnet (tailnet.py)
def api_away(qs):
    import tailnet, qr
    st = tailnet.status(PORT)
    st["owner_set"] = people.owner_set()
    st["qr_svg"] = None
    if st["url"]:
        m = qr.encode(st["url"]); st["qr_svg"] = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + qr.svg_rects(m, 0, 0, 200) + "</svg>"
    return st


def _away_set(on):
    import tailnet
    if on:
        if not people.owner_set():
            raise ValueError("Set an owner passphrase in Settings › People first: it's how you sign in from your phone, and nobody gets in without signing in.")
        tailnet.turn_on(PORT)
    else:
        tailnet.turn_off(PORT)
    _JOIN["t"] = 0


def api_away_post(b):
    import tailnet, decisions as D
    a = b.get("action")
    if a not in ("on", "off"): raise ValueError("unknown action")
    was = tailnet.status(PORT)["serving"]
    _away_set(a == "on")
    now = tailnet.status(PORT)["serving"]
    media.audit("away-access", reason="turned %s" % ("on" if now else "off"))
    dec = None
    if was != now:
        dec = D.log("away-access", "Away from home",
                    "Use Arkstead away from home: %s" % ("on" if now else "off"),
                    "Tailscale now passes this Mac's https address on to Arkstead" if now else "Tailscale stopped passing this Mac's https address on to Arkstead",
                    {"was": was})["id"]
    return dict(api_away({}), decision=dec)


def _undo_away(e):
    was = bool(e["undo"].get("was"))
    _away_set(was)
    media.audit("away-access", reason="undo: turned %s" % ("on" if was else "off"))
    return "Use Arkstead away from home is %s again" % ("on" if was else "off")


GET.update({"/api/away": api_away})
POST.update({"/api/away": api_away_post})
# ---- Secure address at home: https on the home Wi-Fi with a real certificate (homehttps.py, docs/HOME-HTTPS.md)
HOME_HTTPS = {"srv": None, "error": None, "url": None, "name": None, "lock": threading.Lock()}


class _SecureServer(_DualStack):
    """The same app as the network listener, over TLS. The handshake happens in the request's own thread, so one
    slow phone can't hold up the others."""
    secure = True
    lan = True
    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(20)
            request = self.ctx.wrap_socket(request, server_side=True)
            request.settimeout(None)
        except Exception:
            try: request.close()
            except Exception: pass
            return
        super().process_request_thread(request, client_address)


def home_https_apply():
    """Open, reopen or close the https listener to match the settings. Returns (url, error)."""
    with HOME_HTTPS["lock"]:
        old = HOME_HTTPS["srv"]; HOME_HTTPS.update(srv=None, url=None, name=None, error=None)
        if old:
            try: old.shutdown(); old.server_close()
            except Exception: pass
        d = homehttps.load()
        if not d.get("on") or "cert" not in (d.get("steps") or {}): return None, None
        if not (_net_settings()["enabled"] and LAN["srv"]):
            HOME_HTTPS["error"] = "Turn on network access above first: the secure address is for devices on your Wi-Fi."
            return None, HOME_HTTPS["error"]
        try: ctx = homehttps.ssl_context()
        except Exception as e: ctx = None; HOME_HTTPS["error"] = "The certificate couldn't be read: %s" % e
        if not ctx:
            HOME_HTTPS["error"] = HOME_HTTPS["error"] or "There's no certificate yet."
            return None, HOME_HTTPS["error"]
        want = int(d.get("port_pref") or 443)
        ports = [want] + [p for p in (443, 8443, 9443) if p != want]
        if HOME_HTTPS_TEST_PORT: ports = [HOME_HTTPS_TEST_PORT]
        srv, last = None, None
        for port in ports:
            try:
                try: srv = _SecureServer(("::", port), H)
                except OSError as e6:
                    if e6.errno in (48, 13): raise
                    srv = type("_S4", (_SecureServer,), {"address_family": __import__("socket").AF_INET})(("0.0.0.0", port), H)
                break
            except OSError as e:
                last = e; srv = None
        if not srv:
            HOME_HTTPS["error"] = "Couldn't open a secure port (%s)." % (last.strerror if last else "unknown")
            return None, HOME_HTTPS["error"]
        srv.ctx = ctx; srv.daemon_threads = True
        port = srv.server_address[1]
        HOME_HTTPS.update(srv=srv, name=d["name"], url="https://%s%s" % (d["name"], "" if port == 443 else ":%d" % port))
        threading.Thread(target=srv.serve_forever, daemon=True, name="https").start()
        print("Arkstead also on %s" % HOME_HTTPS["url"], flush=True)
        return HOME_HTTPS["url"], None


def home_https_reload():
    """A renewed certificate: new connections get it, nobody is dropped."""
    srv = HOME_HTTPS["srv"]
    if srv:
        ctx = homehttps.ssl_context()
        if ctx: srv.ctx = ctx
    else:
        home_https_apply()


def api_home_https(qs):
    st = homehttps.status()
    st.update(listening=bool(HOME_HTTPS["srv"]), url=HOME_HTTPS["url"], listen_error=HOME_HTTPS["error"],
              network=_net_settings()["enabled"] and bool(LAN["srv"]), owner_set=people.owner_set(),
              task=next((_task_view(t) for t in reversed(_TASKS) if t["kind"] in ("home-https", "home-https-renew") and t["state"] in ("queued", "running")), None))
    if (qs.get("check") or [""])[0] and st["on"]:        # Check again (the router, the A record)
        r = homehttps.dns_check(); homehttps.update(dns=r); st["dns"] = r
        if r["state"] == "ok" and HOME_HTTPS["srv"] and not any(s["key"] == "home" and s["done"] for s in st["steps"]):
            homehttps._step_done("home", "the router answers with this Mac's address"); homehttps.update(error=None)
            st = api_home_https({})
        if homehttps.load().get("moved") and homehttps.follow_address() in ("moved", "matched"): st = api_home_https({})
    return st


def _hh_queue(kind, label, force=False):
    with _task_cv:
        if any(t["kind"] in ("home-https", "home-https-renew") and t["state"] in ("queued", "running") for t in _TASKS):
            raise ValueError("The secure address is already being worked on.")
        t = {"id": "t%d" % int(time.time() * 1000), "kind": kind, "subject": "Secure address at home", "label": label,
             "body": {"action": "renew", "force": force} if kind == "home-https-renew" else {"action": "run"}, "state": "queued", "t0": time.time()}
        _TASKS.append(t); _task_cv.notify()
    return _task_view(t)


def api_home_https_post(b):
    import decisions as D
    a = b.get("action")
    if a == "setup":                                       # the owner typed name, provider and token, and confirmed
        if not people.owner_set(): raise ValueError("Set an owner passphrase in Settings › People first.")
        if not (_net_settings()["enabled"] and LAN["srv"]): raise ValueError("Turn on network access above first: the secure address is for devices on your Wi-Fi.")
        before = homehttps.configure(b.get("name"), b.get("provider"), b.get("fields") or {}, b.get("lego_code"), b.get("other_env"))
        try: homehttps.verify_token()
        except RuntimeError as e:
            homehttps._step_clear("token"); homehttps.update(error={"step": "token", "msg": str(e), "at": homehttps._now()})
            raise ValueError(str(e))
        n = homehttps.load()["name"]
        media.audit("home-https", reason="set up", provider=b.get("provider"))
        dec = D.log("home-https", "Secure address at home", "Secure address at home set up for %s" % n,
                    "the token is kept on this Mac only; the name points at this Mac; Let's Encrypt certificates; https for devices on the Wi-Fi",
                    {"op": "setup", "before": before})
        return {**api_home_https({}), "ok": True, "decision": dec["id"], "task": _hh_queue("home-https", "Setting up %s" % n)}
    if a == "retry":
        if not homehttps.load().get("on"): raise ValueError("Set it up first.")
        return {**api_home_https({}), "ok": True, "task": _hh_queue("home-https", "Setting up %s" % homehttps.load()["name"])}
    if a == "renew-now":
        if not homehttps.load().get("on"): raise ValueError("Set it up first.")
        return {**api_home_https({}), "ok": True, "task": _hh_queue("home-https-renew", "Renewing the certificate", force=True)}
    if a == "port":
        port = int(b.get("port") or 443)
        if port not in (443, 8443, 9443): raise ValueError("Pick 443 (no port in the address) or 8443.")
        homehttps.update(port_pref=port); url, err = home_https_apply()
        return dict(api_home_https({}), error=err)
    if a == "off":
        was = homehttps.load().get("name")
        gone = homehttps.turn_off(); home_https_apply()
        media.audit("home-https", reason="turned off")
        D.log("home-https", "Secure address at home", "Secure address at home turned off%s" % (" (%s)" % was if was else ""),
              "; ".join(gone) + ". To bring it back, set it up again with a token", {"op": "off"})
        return {**api_home_https({}), "ok": True, "gone": gone}
    if a in ("run", "renew") and homehttps.JOB["running"]: raise ValueError("The secure address is already being worked on.")
    if a == "run":                                         # from the task queue (Running now)
        return homehttps.run_setup(home_https_apply)
    if a == "renew":
        return homehttps.renew(home_https_reload, force=bool(b.get("force")))
    raise ValueError("unknown action")


def _undo_home_https(e):
    if e["undo"].get("op") != "setup": raise ValueError("Set it up again to bring it back.")
    if not homehttps.load().get("on"): return "It was already off"
    gone = homehttps.turn_off(); home_https_apply()
    media.audit("home-https", reason="undo: turned off")
    return "Secure address turned off: " + "; ".join(gone)


def _home_https_cards():
    """Needs you: a renewal that keeps failing, or a home address that moved while the A record is set by hand."""
    d = homehttps.load(); out = []
    if not d.get("on"): return out
    if d.get("renew_error"):
        info = homehttps.cert_info("live") or {}
        out.append({"id": "Secure address at home", "group": "network", "kind": "home-https-renew", "tone": "bad", "action": "home-https", "when": d["renew_error"].get("at"),
                    "title": "The secure address's certificate couldn't be renewed",
                    "why": "%s It still works until %s. Try again, or look at Settings › Local network access." % (d["renew_error"]["msg"], (info.get("expires") or "?")[:10])})
    mv = d.get("moved")
    if mv:
        out.append({"id": "Secure address at home ", "group": "network", "kind": "home-https-moved", "tone": "warn", "action": "home-https", "when": mv.get("at"),
                    "title": "This Mac's home address changed to %s" % mv["ip"],
                    "why": (mv.get("msg") + " " if mv.get("msg") else "") + "Set the A record for %s to %s at %s, then press Check again. To stop this happening, give the Mac a fixed address in your router (often called a DHCP reservation)." % (d.get("name"), mv["ip"], (homehttps._BY_ID.get(d.get("provider")) or {}).get("name", "your DNS provider"))})
    return out


def _home_https_watch():
    """Every 5 minutes: follow the Mac's home address; once a day-ish, renew the certificate when it's due."""
    time.sleep(120)
    while True:
        try:
            homehttps.follow_address()
            if homehttps.due() == "renew": _hh_queue("home-https-renew", "Renewing the certificate")
        except Exception as e:
            print("home https watch:", e, flush=True)
        time.sleep(300)


GET.update({"/api/home-https": api_home_https, "/api/home-https-log": lambda qs: {"lines": homehttps.log_tail(80)}})
POST.update({"/api/home-https": api_home_https_post})



# ---------------- Archive check (integrity.py): re-read the archive now and then, catch files that changed on their own
def _ic_nsfw(rel): return ruleset.in_nsfw(rel)


def _ic_health():
    try:
        import integrity as I
        return {"last_run": I.settings()["last_run"], "problems": len(I.problems())}
    except Exception:
        return None


def api_integrity(qs):
    import integrity as I
    r = I.summary()
    shas = {x["rel"]: x["sha"] for x in I.problems()}
    for p in r["problems"]:
        p["nsfw"] = _ic_nsfw(p["rel"])
        m = I.mirror_copy_for(p["rel"], shas.get(p["rel"])) if shas.get(p["rel"]) else None
        p["mirror"] = m["mirror"] if m else None
    if r["job"].get("file") and _ic_nsfw(r["job"]["file"]): r["job"]["file"] = "a private file"
    return r


def api_integrity_post(b):
    import integrity as I, decisions as D
    a = b.get("action")
    if a == "settings":
        kw = {}
        if "on" in b: kw["on"] = bool(b["on"])
        if "mirror_weekly" in b: kw["mirror_weekly"] = bool(b["mirror_weekly"])
        if "cycle_days" in b:
            if b["cycle_days"] not in (7, 14, 30, 60, 90): raise ValueError("pick 7, 14, 30, 60 or 90 days")
            kw["cycle_days"] = int(b["cycle_days"])
        s = I.save_settings(**kw)
        import archiver as ar; ar.audit_file("archive-check-settings", reason=json.dumps(kw))
        return {"ok": True, "settings": s}
    if a == "full": return I.start_full()
    if a == "stop": return I.stop()
    rel = str(b.get("rel") or "")
    if a == "accept":
        row, did = I.accept(rel)
        name = "a private file" if _ic_nsfw(rel) else rel.split("/")[-1]
        e = D.log("archive-accept", "Archive check", ("%s: it's fine as it is" if row["state"] == "damaged" else "%s: stop looking for it") % name, did[:1].upper() + did[1:], {"row": row})
        _review_cache["v"] = None
        return {"ok": True, "decision": e["id"], "msg": did}
    if a == "restore":
        r = I.restore_from_mirror(rel)
        _review_cache["v"] = None; uiapi.library_forget()
        return {"ok": True, "msg": "Brought back from %s%s" % (r["mirror"], "; the damaged copy is in Arkstead's Trash" if r["trash_id"] else "")}
    if a == "reveal":
        p = os.path.join(ARCHIVE, rel)
        if not os.path.realpath(p).startswith(os.path.realpath(ARCHIVE) + os.sep): raise ValueError("not in the archive")
        subprocess.run(["open", "-R", p] if os.path.exists(p) else ["open", os.path.dirname(p)])
        return {"ok": True}
    raise ValueError("unknown action")


GET.update({"/api/integrity": api_integrity})
POST.update({"/api/integrity": api_integrity_post})



# ---- the page's version: an open tab compares it to spot an update and reload itself
def api_ui_version(qs):
    st = os.stat(os.path.join(HERE, "ui", "index.html"))
    return {"v": "%d-%d" % (st.st_mtime_ns, st.st_size)}


GET.update({"/api/ui-version": api_ui_version})


# ---- Synced lyrics (LRCLIB → <song>.lrc next to the song)
def api_lyrics(qs):
    import lyrics as L
    if (qs.get("status") or [""])[0]: return L.summary()
    return L.read((qs.get("path") or [""])[0])


def api_lyrics_post(b):
    import lyrics as L, decisions as D
    a, path = b.get("action"), b.get("path") or ""
    if a == "fetch":
        r = L.fetch(path, force=bool(b.get("force")))
        return dict(L.read(path), result=r["state"])
    if a == "save": return L.save(path, b.get("text") or "")
    if a == "offset": return L.set_offset(path, b.get("ms") or 0)
    if a == "remove":
        e = L.remove(path); info = L.read(path)
        name = "a private song" if info.get("private") else info["title"]
        dec = D.log("lyrics-remove", "Lyrics", "%s: lyrics removed" % name,
                    "the .lrc file went to Arkstead's Trash, kept until %s" % (e["until"] or "you delete it"),
                    {"trash_id": e["id"], "path": info["path"]})
        return dict(info, decision=dec["id"])
    if a == "all": return L.start_all(redo_missing=bool(b.get("redo")))
    if a == "stop": return L.stop()
    raise ValueError("unknown action")


GET.update({"/api/lyrics": api_lyrics})
POST.update({"/api/lyrics": api_lyrics_post})


# ---- things that open a window on the Mac running Arkstead: refused from phones and other computers
MAC_ONLY_PATHS = {"/api/open", "/api/open-file", "/api/reveal"}
MAC_ONLY_ACTIONS = {"reveal", "cassette-reveal-share", "open-in-music"}
_OWN = {"t": 0, "ips": set()}

# Headers a proxy adds. Tailscale Serve passes requests on from 127.0.0.1 and adds these (Tailscale-User-* for
# people signed in to the tailnet, X-Forwarded-* always). Any one of them means "from another device".
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "X-Real-IP",
                 "Tailscale-User-Login", "Tailscale-User-Name", "Tailscale-User-Profile-Pic", "Tailscale-Headers-Info",
                 "Tailscale-App-Capabilities", "Tailscale-Funnel-Request")
LOOPBACK = ("127.0.0.1", "::1")


def request_is_proxied(peer, headers):
    peer = (peer or "").replace("::ffff:", "")
    if peer not in LOOPBACK and not peer.startswith("127."): return False
    if any(headers.get(k) is not None for k in PROXY_HEADERS): return True
    h = (headers.get("Host") or "").split(":")[0].lower().rstrip(".")
    return h.endswith(".ts.net")                        # Tailscale's https name always means it came through Serve


def request_is_local(peer, headers, own_ips=()):
    """The owner at this Mac: from this Mac's own address, and not passed on by a proxy."""
    peer = (peer or "").replace("::ffff:", "")
    if not (peer in LOOPBACK or peer.startswith("127.") or peer in own_ips): return False
    if any(headers.get(k) is not None for k in PROXY_HEADERS): return False
    h = (headers.get("Host") or "").split(":")[0].lower().rstrip(".")
    return not h.endswith(".ts.net")


def client_ip(peer, headers):
    peer = (peer or "").replace("::ffff:", "")
    if request_is_proxied(peer, headers):
        xff = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if re.fullmatch(r"[0-9a-fA-F.:]{2,45}", xff): return xff
        return "proxy"                                  # never the Mac's own address, so lockouts don't mix
    return peer


def _ts_host():
    try:
        import tailnet
        return tailnet.host()
    except Exception: return ""


def _own_ips():
    if time.time() - _OWN["t"] > 300:
        ips = set()
        try:
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
            ips = set(re.findall(r"inet6? ([0-9a-f.:]+)", out))
        except Exception: pass
        _OWN.update(t=time.time(), ips=ips)
    return _OWN["ips"]


# ---------------------------------------------------------------- queued tasks (Needs you)
# Long actions started from Needs you or the Name dialog (file a disc, identify by sound, save names) run here
# one at a time, in the order they were asked for, so the owner can start one and move straight on to the next.
# They show in the top bar and on Running now like any other job, and the page picks up their result later.
_TASKS, _task_lock, _task_cv = [], threading.Lock(), threading.Condition()
TASK_KINDS = {   # kind -> (POST path, what it's called on Running now)
    "file-disc": ("/api/disc-name", "Filing"),
    "hear-disc": ("/api/disc", "Identifying by sound"),
    "hear-folder": ("/api/identify", "Identifying by sound"),
    "save-names": ("/api/identify", "Saving names and filing"),
    "finish-disc": ("/api/disc", "Listing what was read"),
    "file-named": ("/api/identify", "Filing songs"),
    "helper-env": ("/api/helper-env", "Setting up AirPlay & Cast"),
    "home-https": ("/api/home-https", "Setting up the secure address"),
    "home-https-renew": ("/api/home-https", "Renewing the secure address"),
    "dup-scan": ("/api/dups", "Checking the archive for duplicate songs"),
}


def _task_worker():
    while True:
        with _task_cv:
            while not any(t["state"] == "queued" for t in _TASKS): _task_cv.wait()
            t = next(t for t in _TASKS if t["state"] == "queued"); t["state"] = "running"; t["t1"] = time.time()
        try:
            t["result"] = POST[TASK_KINDS[t["kind"]][0]](t["body"]); t["state"] = "done"
        except Exception as e:
            t["error"] = str(e) or e.__class__.__name__; t["state"] = "failed"
        t["t2"] = time.time()
        _review_cache["v"] = None
        with _task_lock:                                   # keep the last 40 finished, for an hour
            keep = [x for x in _TASKS if x["state"] in ("queued", "running") or time.time() - x.get("t2", 0) < 3600]
            done = [x for x in keep if x["state"] in ("done", "failed")]
            drop = {id(x) for x in done[:-40]}
            _TASKS[:] = [x for x in keep if id(x) not in drop]


def _task_view(t):
    pos = [x for x in _TASKS if x["state"] == "queued"]
    return {k: t.get(k) for k in ("id", "kind", "subject", "label", "state", "error", "t0", "t1", "t2")} | {
        "what": TASK_KINDS[t["kind"]][1], "result": t.get("result") if t["state"] == "done" else None,
        "step": _task_step(t),
        "ahead": pos.index(t) + (1 if any(x["state"] == "running" for x in _TASKS) else 0) if t in pos else None}


def _task_step(t):
    """What a running task is doing right now, for the ones that can say (setting up the AirPlay & Cast parts)."""
    if t["kind"] == "helper-env" and t["state"] == "running":
        import helperenv
        return helperenv._job.get("step") or None
    if t["kind"] in ("home-https", "home-https-renew") and t["state"] == "running":
        return homehttps.JOB.get("step") or None
    return None


def api_tasks(qs):
    with _task_lock:
        return {"tasks": [_task_view(t) for t in _TASKS]}


def api_task_post(body):
    if body.get("action") == "cancel":                     # only a task that hasn't started can be taken back
        with _task_lock:
            t = next((t for t in _TASKS if t["id"] == body.get("id")), None)
            if not t: raise ValueError("no such task")
            if t["state"] != "queued": raise ValueError("it has already started, so it finishes")
            _TASKS.remove(t)
        return {"ok": True}
    kind, sub = body.get("kind"), str(body.get("subject") or "")[:300]
    if kind not in TASK_KINDS: raise ValueError("unknown task")
    if not sub: raise ValueError("what is it for?")
    with _task_cv:
        if any(t["subject"] == sub and t["state"] in ("queued", "running") for t in _TASKS):
            raise ValueError("%s already has something waiting or running" % sub)
        t = {"id": "t%d" % int(time.time() * 1000), "kind": kind, "subject": sub, "label": str(body.get("label") or sub)[:200],
             "body": body.get("body") or {}, "state": "queued", "t0": time.time()}
        _TASKS.append(t); _task_cv.notify()
    media.audit("task", kind=kind, subject=sub)
    return {"ok": True, "task": _task_view(t)}


threading.Thread(target=_task_worker, daemon=True, name="tasks").start()
GET.update({"/api/tasks": api_tasks})
POST.update({"/api/task": api_task_post})



# ---------------------------------------------------------------- even volume (ReplayGain)
def api_replaygain(qs):
    import replaygain as RG
    return RG.summary()


def api_replaygain_post(b):
    import replaygain as RG
    a = b.get("action")
    if a == "all": return RG.start(None, kind="all")
    if a == "stop": return RG.stop()
    if a == "settings": return {"ok": True, "settings": RG.set_settings(auto_new=bool(b.get("auto_new")))}
    raise ValueError("unknown action")


def _rg_auto_loop():
    import replaygain as RG
    time.sleep(90)
    while True:
        try: RG.auto_tick()
        except Exception: pass
        time.sleep(300)


threading.Thread(target=_rg_auto_loop, daemon=True, name="replaygain-auto").start()
GET.update({"/api/replaygain": api_replaygain})
POST.update({"/api/replaygain": api_replaygain_post})



# ---------------------------------------------------------------- listening history
def api_plays(qs):
    import plays
    g = lambda k, d="": (qs.get(k) or [d])[0]
    if g("song"): return plays.history(g("song").strip("/"))
    if g("v") == "2": return plays.listening(q=g("q"), never_sort=g("never_sort", "added"))
    return plays.overview()


def api_plays_post(b):
    import plays
    if b.get("action") == "settings": return {"ok": True, "settings": plays.set_on(b.get("on"))}
    return {"ok": True, "counted": plays.record(b.get("path"), b.get("secs"), b.get("device"))}


GET.update({"/api/plays": api_plays})
POST.update({"/api/plays": api_plays_post})


GET.update({"/api/joblog": api_joblog})


def api_virtualcds(qs):
    """Mix discs kept as virtual CDs: each with its songs in burned order and where they live now. Read-only."""
    import vcd
    did = (qs.get("id") or [""])[0]
    if did:
        rec = vcd.load(did)
        if not rec: raise ValueError("no virtual CD for %s" % did)
        return vcd.summary(rec)
    return {"virtual": vcd.all_summaries(), "root": vcd.VIRTUAL_ROOT}


def api_virtualcds_post(body):
    """Refresh a virtual CD's folder of links, or edit its name / artist line / year (logged in Decisions, undoable)."""
    import vcd, decisions as D
    did = body.get("id", ""); rec = vcd.load(did)
    if not rec: raise ValueError("no virtual CD for %s" % did)
    dec = None
    if body.get("action") in ("rename", "edit"):
        rec, before = vcd.edit(did, body.get("name"), body.get("artist"), body.get("year"))
        after = {k: rec.get(k) or "" for k in ("name", "artist", "year")}
        if after != before:
            _vcd_label(did, rec)
            what = " · ".join("%s “%s” → “%s”" % (k, before[k], after[k]) for k in after if after[k] != before[k])
            media.audit("virtual-cd-renamed", id=did, reason=what)
            dec = D.log("vcd-edit", did, "%s · virtual CD %s" % (did, what), "the disc's own name changed; no song moved",
                        undo={"before": before, "after": after})["id"]
            uiapi.library_forget()
    return {"ok": True, "folder": vcd.build_links(rec), "virtual": vcd.summary(rec), "decision": dec}


def _vcd_label(did, rec):
    """The disc's row carries the mix's name, so Recent discs and Disc history show it."""
    try:
        with sqlite3.connect(DISCS_DB) as dc:
            dc.execute("UPDATE discs SET label=? WHERE id=?", ("%s - %s" % (rec.get("artist") or "Various Artists", rec["name"]), did))
        _cache.pop("discs", None)
    except sqlite3.Error: pass


def _undo_vcd_edit(e):
    import vcd
    b = e["undo"].get("before") or {}
    rec, _ = vcd.edit(e["item"], b.get("name"), b.get("artist"), b.get("year"))
    _vcd_label(e["item"], rec); vcd.build_links(rec); uiapi.library_forget()
    media.audit("virtual-cd-renamed", id=e["item"], reason="undo: back to “%s”" % rec["name"])
    return "Virtual CD %s is “%s” again" % (e["item"], rec["name"])


GET.update({"/api/virtualcds": api_virtualcds})
POST.update({"/api/virtualcds": api_virtualcds_post})     # Jobs page: one job's whole log


# ---------------- People: owner / listener / guest (people.py) ----------------
# Who's asking is decided once per request in H._gate(). On this Mac it's always the owner, as before. From another
# device: an owner, listener or guest session cookie, or nobody (then only the sign-in page answers). Listeners and
# guests reach only the routes below; every other route is refused with 403, whatever the page shows.
import people  # noqa: E402
OWNER_HERE = {"role": "owner", "name": "Owner", "local": True, "allow_private": True, "plugins": []}
TEST_REMOTE = os.environ.get("ARKSTEAD_PEOPLE_TEST") == "1"     # test runs only: this Mac counts as another device


def _hide_private(w): return w["role"] != "owner" and not w.get("allow_private")


def _arel(rel):
    """An archive path as it really is (no ../, links followed), relative to the archive."""
    full = os.path.realpath(os.path.join(ARCHIVE, str(rel or "").strip("/")))
    root = os.path.realpath(ARCHIVE)
    if not full.startswith(root + os.sep): return None
    return os.path.relpath(full, root)


def _may_see(w, rel):
    """Listeners and guests: the music shelves, and private items only when the owner allowed it for that listener."""
    if w["role"] == "owner": return True
    r = _arel(rel)
    if r is None: return False
    if ruleset.in_nsfw(r) or ruleset.in_nsfw(str(rel or "").strip("/")): return not _hide_private(w)
    return r.split("/")[0] == ruleset.folder("music")


def _need(w, rel):
    if not _may_see(w, rel): raise PermissionError("not available")


def _plugins_for(w):
    if w["role"] != "listener" or not w.get("plugins"): return []
    try:
        import plugins
        on = {p["id"] for p in plugins.listing().get("plugins", []) if p.get("status") == "on" or p.get("on")}
    except Exception: on = set()
    return [p for p in w["plugins"] if p in on]


def _me(w):
    return {"role": w["role"], "name": w["name"], "local": bool(w.get("local")), "allow_private": bool(w.get("allow_private")),
            "read_only": w["role"] == "guest", "expires": w.get("expires"), "plugins": _plugins_for(w), "secure_url": _secure_url()}


def _secure_url():
    """The https address to send someone on plain http to: the secure address at home first (phones at home reach
    it, guests too), else the Tailscale one."""
    if HOME_HTTPS["url"]: return HOME_HTTPS["url"]
    try:
        import tailnet
        return tailnet.secure_url()
    except Exception: return None


def _zero(d): return {k: (0 if isinstance(v, (int, float)) and not isinstance(v, bool) else v) for k, v in (d or {}).items() if k != "path"}


def _pg_search(qs, w):
    p = _p(qs)
    want_fav, want_mark = p.pop("fav", None), p.pop("mark", None)       # the listener's own, not the owner's
    for k in ("plays_min", "plays_max", "played_days", "nsfw_only", "view"): p.pop(k, None)
    p["nsfw"] = bool(p.get("nsfw")) and not _hide_private(w)
    p["type"] = "music"
    if want_fav or want_mark:
        keep = set()
        if w["role"] == "listener":
            if want_fav: keep |= set(people.favorites(w["person"]))
            if want_mark:
                m, mk = people.marks(w["person"]), media._list(want_mark)
                if "dislike" in mk: keep |= m["dislike"]
                if "tired" in mk: keep |= set(m["tired"])
        off, lim = int((qs.get("offset") or ["0"])[0]), min(int((qs.get("limit") or ["100"])[0]), 500)
        r = api_search(dict(qs, p=[json.dumps(p)], offset=["0"], limit=["5000"]))
        hit = lambda x: x.get("path") in keep if x.get("key") != x.get("folder") else any(k.startswith((x.get("folder") or "") + "/") for k in keep)
        rows = [x for x in r["rows"] if hit(x)]
        r["matched"] = len(rows); r["rows"] = rows[off:off + lim]; r["next"] = off + len(r["rows"]); r["more"] = r["next"] < r["matched"]
    else:
        r = api_search(dict(qs, p=[json.dumps(p)]))
    if _hide_private(w):
        keep = [x for x in r["rows"] if _may_see(w, x.get("path") or x.get("folder") or x.get("key") or "")]
        r["matched"] = max(0, r["matched"] - (len(r["rows"]) - len(keep))); r["rows"] = keep
    r["nsfw_hidden"] = 0
    favs = set(people.favorites(w["person"])) if w["role"] == "listener" else set()
    for x in r["rows"]:
        if "fav" in x: x["fav"] = x.get("path") in favs
    return r


def _pg_library(qs, w):
    r = cached("library", 3, lambda: uiapi.api_library(qs))
    out = dict(r)
    favs = {}
    if w["role"] == "listener":
        for pth in people.favorites(w["person"]): favs[os.path.dirname(pth)] = favs.get(os.path.dirname(pth), 0) + 1
    out["albums"] = [dict(a, rebuy=False, favs=favs.get(a.get("path"), 0)) for a in r["albums"] if _may_see(w, a.get("path"))]
    out["photos"], out["videos"], out["nsfw"] = _zero(r.get("photos")), _zero(r.get("videos")), _zero(r.get("nsfw"))
    return out


def _pg_album(qs, w):
    _need(w, (qs.get("path") or [""])[0])
    r = api_album(qs)
    favs = set(people.favorites(w["person"], r["path"] + "/")) if w["role"] == "listener" else set()
    r["tracks"] = [dict(t, fav=t["path"] in favs) for t in r["tracks"] if _may_see(w, t["path"])]
    r["disc"] = None; r["complete"] = None
    return r


def _pg_playlist(qs, w):
    for x in [(qs.get("path") or [""])[0]] + list(qs.get("p") or []):
        if x: _need(w, x)
    r = api_playlist(qs)
    r["items"] = [x for x in r["items"] if _may_see(w, x.get("path")) and x.get("kind") == "audio"]
    return r


def _pg_lyrics(qs, w):
    if (qs.get("status") or [""])[0]: raise PermissionError("not available")
    _need(w, (qs.get("path") or [""])[0])
    return api_lyrics(qs)


def _pg_marks(qs, w):
    if w["role"] != "listener": return {"dislike": [], "tired": {}, "days": people.TIRED_DAYS}
    m = people.marks(w["person"])
    return {"dislike": sorted(m["dislike"]), "tired": m["tired"], "days": people.TIRED_DAYS}


def _pg_favorites(qs, w):
    if w["role"] != "listener": return {"paths": []}
    return {"paths": [x for x in people.favorites(w["person"], (qs.get("prefix") or [""])[0]) if _may_see(w, x)]}


def _pg_plays(qs, w):
    import plays
    g = lambda k, d="": (qs.get(k) or [d])[0]
    if g("song"): return {"path": g("song"), "plays": []}
    return plays.listening(q=g("q"), never_sort=g("never_sort", "added"), person=w["person"] if w["role"] == "listener" else -1)


def _pg_plugins(qs, w):
    allowed = set(_plugins_for(w))
    if not allowed: raise PermissionError("not available")
    import plugins
    if qs.get("page"):
        if (qs.get("page") or [""])[0] not in allowed: raise PermissionError("not available")
        return plugins.page_html((qs.get("page") or [""])[0])
    r = plugins.listing()
    return dict(r, plugins=[p for p in r.get("plugins", []) if p.get("id") in allowed], folder="")


def _pg_people(qs, w): return _me(w)


# GET routes a listener or guest may use: path -> handler(qs, who). Nothing else answers them.
PEOPLE_GET = {
    "/api/me": _pg_people, "/api/layout": lambda qs, w: ruleset.layout(), "/api/ui-version": lambda qs, w: api_ui_version(qs),
    "/api/search": _pg_search, "/api/library": _pg_library, "/api/album": _pg_album, "/api/playlist": _pg_playlist,
    "/api/lyrics": _pg_lyrics, "/api/marks": _pg_marks, "/api/favorites": _pg_favorites, "/api/plays": _pg_plays,
    "/api/player-eq": lambda qs, w: api_eq(qs), "/api/plugins": _pg_plugins,
}


def _pp_marks(b, w):
    paths = [p for p in (b.get("paths") or []) if _may_see(w, p)]
    return people.set_mark(w["person"], paths, b.get("mark"))


def _pp_favorite(b, w):
    paths = b.get("paths") or []
    if not paths and b.get("query"):
        q = dict(b["query"], nsfw=False, type="music")
        paths = [r["path"] for r in media.files_for(q, b.get("keys"))]
    paths = [p for p in paths if _may_see(w, p)]
    return {"changed": people.set_favorite(w["person"], paths, bool(b.get("on", True)))}


def _pp_plays(b, w):
    if w["role"] != "listener" or not _may_see(w, b.get("path")): return {"ok": True, "counted": False}
    return {"ok": True, "counted": people.record_play(w["person"], _arel(b.get("path")), b.get("secs"))}


def _pp_plugins(b, w):
    if b.get("action") != "ask" or str(b.get("id") or "") not in _plugins_for(w): raise PermissionError("not available")
    return api_plugins_post(b, see=lambda p: _may_see(w, p))


# POST routes: path -> (roles, handler(body, who)). Guests change nothing: a play from a guest is simply not counted.
def _pp_lyrics(b, w):
    """A listener may look a song's lyrics up on LRCLIB (and nothing else: writing, timing and removing stay the owner's)."""
    if (b or {}).get("action") != "fetch": raise PermissionError("Only the owner can change lyrics.")
    path = str(b.get("path") or "")
    _need(w, path)
    return api_lyrics_post({"action": "fetch", "path": path, "force": False})


PEOPLE_POST = {
    "/api/marks": ({"listener"}, _pp_marks), "/api/favorite": ({"listener"}, _pp_favorite),
    "/api/plays": ({"listener", "guest"}, _pp_plays), "/api/plugins": ({"listener"}, _pp_plugins),
    "/api/lyrics": ({"listener"}, _pp_lyrics),
}


# ---- karaoke: guests' song queue (party.py) and Show on TV (tvcast.py). Both belong to a plugin that asked for
# "guests" / "tv" and was approved; the owner or a listener the owner gave that plugin is the host.
PARTY_PLUGIN = "karaoke"


def _plug_perm(pid, perm):
    try:
        import plugins
        for p in plugins.listing().get("plugins", []):
            if p["id"] == pid:
                return p.get("status") == "on" and any(x["id"] == perm and not x.get("new") for x in p.get("permissions", []))
    except Exception: pass
    return False


def _party_need(perm):
    if not _plug_perm(PARTY_PLUGIN, perm):
        raise PermissionError("Turn on Karaoke and approve “%s” in Settings › Plugins first." % perm)


def _is_host(w):
    return w is not None and (w["role"] == "owner" or (w["role"] == "listener" and PARTY_PLUGIN in _plugins_for(w)))


def _party_log(w):
    def log(title, did, undo):
        import decisions as D
        media.audit("karaoke-queue", reason=title, by=(w or {}).get("name") or "owner")
        return D.log("karaoke-queue", "Karaoke queue", title, did, undo)["id"]
    return log


_LYR = {"t": 0, "rows": {}}
def _karaoke_songs():
    """Songs guests may queue: timed lyrics, not private (60 s cache)."""
    if time.time() - _LYR["t"] > 60:
        import plugins
        _LYR["rows"] = {x["path"]: x for x in plugins._lyric_songs("", 100000)["songs"] if x.get("synced")}
        _LYR["t"] = time.time()
    return _LYR["rows"]


def _song_ok(w):
    def ok(path):
        x = _karaoke_songs().get(str(path or ""))
        if not x or (w is not None and not _may_see(w, x["path"])): raise ValueError("That song can't be sung here (it needs timed lyrics).")
        return {"path": x["path"], "title": x["title"], "artist": x["artist"], "secs": x.get("secs") or 0}
    return ok


def _guest_search(q, w):
    """Guests' search: the same as the host's (title, artist, album, and the words of the lyrics, with why each
    matched), only songs with timed lyrics, only what this guest may see (never anything private)."""
    import plugins
    plugins._SEE.f = lambda p: _may_see(w, p)
    try: r = plugins._lyric_songs(str(q or "")[:200], 60, synced_only=True)
    finally: plugins._SEE.f = None
    rows = [{"path": x["path"], "title": x["title"], "artist": x["artist"], "secs": x.get("secs") or 0, "why": x.get("why") or "", "line": x.get("line") or ""} for x in r["songs"]]
    if not str(q or "").strip(): rows.sort(key=lambda r: (r["title"].lower(), r["artist"].lower()))
    return {"songs": rows, "total": r["total"]}


_JOIN = {"t": 0, "n": None}
def _join_link():
    """The guests' address: IP for the QR code (every phone reaches it), the Mac's .local name to type."""
    import party, qr
    d = party._load()
    if not d.get("on"): return None
    if time.time() - _JOIN["t"] > 30:
        try: _JOIN["n"] = api_network({})
        except Exception: _JOIN["n"] = {"urls": [], "running": False}
        _JOIN["t"] = time.time()
    n = _JOIN["n"]
    ip = next((u["url"] for u in n["urls"] if u["kind"] == "secure" and u.get("home")), None) \
        or next((u["url"] for u in n["urls"] if u["kind"] == "ip"), None)
    name = next((u["url"] for u in n["urls"] if u["kind"] == "name"), None)
    sec = next((u["url"] for u in n["urls"] if u["kind"] == "secure"), None)
    if sec and not (n.get("running") and ip):          # away from home: guests on the owner's Tailscale use https
        ip = name = sec
    url = (ip or "http://localhost:%d" % PORT) + "/k/" + d["code"]
    m = qr.encode(url)
    if ip and ip.startswith("https://"): name = ip                 # the secure name is short enough to type
    return {"url": url, "short": ((name or ip or "").replace("http://", "").replace("https://", "")) + "/k/" + d["code"], "code": d["code"], "network": bool((n.get("running") or sec) and ip),
            "qr_svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + qr.svg_rects(m, 0, 0, 200) + "</svg>",
            "qr_rows": ["".join("1" if c else "0" for c in r) for r in m]}


def _phone_link():
    """This karaoke page on the home network, for a phone: Apple TVs take the video only from Safari's own AirPlay
    picker, so a browser without it hands over to an iPhone with this link (and its QR code)."""
    import qr
    base, on = _lan_base()
    url = (base or "http://localhost:%d" % PORT) + "/#/x_" + PARTY_PLUGIN.replace("-", "_")
    m = qr.encode(url)
    return {"url": url, "short": url.replace("http://", "").replace("https://", ""), "network": bool(on and base),
            "qr_svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + qr.svg_rects(m, 0, 0, 200) + "</svg>"}


def _tv_overlay():
    import party
    o = party.overlay()
    if not o: return None
    j = _join_link() or {}
    return {"next": o["next"], "avs": o.get("avs") or [], "join": j.get("short"), "qr": j.get("qr_rows") if j.get("network") else None}


def api_party(qs, w=OWNER_HERE):
    """The host's view: the queue, the join link, and the TV."""
    import party, tvcast
    if not _is_host(w): raise PermissionError("Only the host can run the karaoke queue.")
    g = lambda k, d="": (qs.get(k) or [d])[0]
    if g("tv"): return dict(tvcast.status(), state=tvcast.state())
    since = g("since")
    out = party.view(key="host", host=True, since=int(since) if since.isdigit() else None, wait=float(g("wait") or 0))
    out["join"] = _join_link() if out["on"] else None
    out["allowed"] = {"guests": _plug_perm(PARTY_PLUGIN, "guests"), "tv": _plug_perm(PARTY_PLUGIN, "tv")}
    out["network"] = _net_settings()["enabled"] and bool(LAN["srv"])
    out["tv"] = tvcast.state()
    return out


def api_party_post(b, w=OWNER_HERE):
    import party, tvcast
    if not _is_host(w): raise PermissionError("Only the host can run the karaoke queue.")
    a = str(b.get("action") or "")
    if a == "guests-start":
        _party_need("guests")
        d = party.start(PARTY_PLUGIN, lambda: people.make_pass(people.KARAOKE, "Karaoke guests"))
        _party_log(w)("Karaoke guests turned on", "guests can join the queue with the QR code until karaoke ends", {})
        return {"ok": True, "code": d["code"], "join": _join_link()}
    if a == "guests-end":
        party.end(lambda pid: people.set_pass_revoked(pid, True))
        _party_log(w)("Karaoke guests ended", "every guest phone was signed out; the queue stays", {})
        return {"ok": True}
    if a.startswith("tv-"):
        _party_need("tv")
        if a == "tv-screens":
            r = dict(tvcast.screens(fresh=bool(b.get("fresh")), own_ips=set(_lan_ips())))
            r["phone_link"] = _phone_link()
            r["can_setup"] = (w or {}).get("role") == "owner"
            return r
        if a == "tv-pair": return tvcast.pair(str(b.get("id") or ""), b.get("pin"))
        if a == "tv-prepare":         # Safari's AirPlay: make the video before the tap (nothing changes if a TV is on)
            if b.get("path") and tvcast.prepare(PARTY_PLUGIN): return _tv_song(b["path"], w)
            return tvcast.state()
        if a == "tv-mark": tvcast.mark(str(b.get("what") or "")); return {"ok": True}
        if a == "tv-start":
            kind = (b.get("target") or {}).get("kind")
            base = None
            if kind != "phone":
                n = api_network({})
                base = next((u["url"] for u in n["urls"] if u["kind"] == "ip"), None)
                if not (n["running"] and base):
                    raise ValueError("The TV has to reach this Mac, and network access is off. " + (
                        "Turn it on in Settings › Network (it needs the owner passphrase)." if (w or {}).get("role", "owner") == "owner"
                        else "Ask the owner to turn it on in Settings › Network. AirPlay from an iPhone works without it."))
            r = tvcast.start(PARTY_PLUGIN, b.get("target") or {}, base)
            tvcast.mark("tap")
            media.audit("karaoke-tv", reason="show on TV: %s (%s)" % (r["target"].get("name"), r["target"].get("kind")), by=(w or {}).get("name"))
            if b.get("path"): return _tv_song(b["path"], w)
            return r
        if a == "tv-song": return _tv_song(b.get("path"), w)
        if a == "tv-control": return tvcast.control(str(b.get("do") or ""), b.get("t"))
        if a == "tv-live": tvcast.set_live(dict(b.get("live") or {}, overlay=_tv_overlay())); return {"ok": True}
        if a == "tv-stop":
            r = tvcast.stop(); media.audit("karaoke-tv", reason="stopped showing on TV", by=(w or {}).get("name")); return r
        raise ValueError("unknown TV request")
    return party.host(a, b, _song_ok(w), _party_log(w))     # the host's own queue needs no guests (or their permission)


def _tv_song(rel, w):
    import tvcast, lyrics
    rel = str(rel or "").strip("/")
    if not _may_see(w, rel) or ruleset.in_nsfw(rel): raise PermissionError("that song is private")
    full = archive_file(rel)
    ly = lyrics.read(rel)
    if ly.get("private"): raise PermissionError("that song is private")
    lines = ly["lines"] if ly.get("synced") else []
    row = lyrics._row(rel)
    return tvcast.song(full, rel, ly.get("title") or "", ly.get("artist") or "", lines, ly.get("offset") or 0,
                       float(row.get("duration") or tvcast.probe_secs(full) or 240), _tv_overlay(), _tv_look(rel))


def _tv_look(rel):
    """What's behind the words on the TV: the karaoke theme and background the host picked (kept in Karaoke's own
    settings), the song's album cover and a music video of it, if the archive has them (nothing is fetched from outside)."""
    import plugins
    try:
        with open(os.path.join(ARCHIVE, "_Plugin Files", PARTY_PLUGIN, "settings.json"), encoding="utf-8") as f: st = json.load(f)
    except (OSError, ValueError): st = {}
    look = {"theme": str(st.get("theme") or "neon"), "bg": str(st.get("bg") or "auto"), "cover": None, "video": None}
    try:
        cv = plugins.cover_for(rel)
        if cv: look["cover"] = os.path.join(ARCHIVE, cv)
        if look["bg"] in ("auto", "video"):
            mv = plugins.music_video_for(rel)
            if mv: look["video"] = os.path.join(ARCHIVE, mv["path"])
    except Exception: pass
    return look


def _pg_party_guest(qs, w):
    import party
    if not (w.get("scope") == people.KARAOKE or _is_host(w)): raise PermissionError("not available")
    key = _guest_key(w)
    g = lambda k, d="": (qs.get(k) or [d])[0]
    if g("search"): return _guest_search(g("q"), w)
    since = g("since")
    v = party.view(key=key, since=int(since) if since.isdigit() else None, wait=float(g("wait") or 0))
    v["me"] = v.get("me") or {"name": "", "waiting": 0, "limit": v["settings"]["limit"], "can_add": False}
    return v


def _pp_party_guest(b, w):
    import party
    if not (w.get("scope") == people.KARAOKE or _is_host(w)): raise PermissionError("not available")
    return party.guest(_guest_key(w), str(b.get("action") or ""), b, _song_ok(w))


def _guest_key(w):
    return w.get("_key") or "x"


def _pg_party_host(qs, w): return api_party(qs, w)
def _pp_party_host(b, w): return api_party_post(b, w)


PEOPLE_GET.update({"/api/party/guest": _pg_party_guest, "/api/party": _pg_party_host})
PEOPLE_POST.update({"/api/party/guest": ({"guest", "listener"}, _pp_party_guest), "/api/party": ({"listener"}, _pp_party_host)})
KARAOKE_GUEST_PATHS = {"/api/party/guest", "/api/me", "/api/ui-version"}


# ---- the owner's side: Settings › People
def _lan_base(secure_first=True):
    """The address to put in a link or QR code. The https one (away from home, through Tailscale) first, since
    phones only allow the mic there; secure_first=False is for links handed to other people, whose phones
    usually aren't on the owner's Tailscale: the home network first, https only when that's off."""
    try:
        n = api_network({})
        home = next((x["url"] for x in n["urls"] if x["kind"] == "secure" and x.get("home")), None)
        if home and n["running"]: return home, True        # the secure address at home: everyone here reaches it
        sec = next((x["url"] for x in n["urls"] if x["kind"] == "secure"), None)
        u = next((x["url"] for x in n["urls"] if x["kind"] == "ip"), None)
        if sec and (secure_first or not (n["running"] and u)): return sec, True
        u = u or next((x["url"] for x in n["urls"] if x["kind"] != "secure"), None)
        return u, n["running"]
    except Exception: return None, False


def _pass_link(token):
    base, on = _lan_base(secure_first=False)
    url = (base or "http://localhost:%d" % PORT) + "/pass/" + token
    import qr
    m = qr.encode(url)
    return {"url": url, "network": bool(on and base), "qr_svg": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">' + qr.svg_rects(m, 0, 0, 200) + "</svg>"}


def api_people(qs):
    return {"owner_set": people.owner_set(), "listeners": people.listeners(), "passes": people.passes(),
            "now": people.sessions_now(), "kinds": people.PASS_KINDS, "network": _net_settings()["enabled"], "passkeys": people.passkeys()}


def _pdec(title, did, undo):
    import decisions as D
    media.audit("people", reason=title)
    return D.log("people", "People", title, did, undo)["id"]


def api_people_post(b):
    a = b.get("action")
    if a == "owner-pass":
        old = people.set_owner_pass(b.get("pass"))
        return {"ok": True, "decision": _pdec("Owner passphrase %s" % ("changed" if old else "set"), "the owner's other devices sign in with it; any signed in before were signed out",
                                              {"op": "owner-pass", "old": old})}
    if a == "add":
        pid = people.add_listener(b.get("name"), b.get("pin"))
        p = people.get(pid)
        return {"ok": True, "id": pid, "decision": _pdec("Listener %s added" % p["name"], "can sign in with their PIN", {"op": "add", "id": pid})}
    if a in ("rename", "pin", "private", "plugins", "remove"):
        pid = int(b.get("id") or 0)
        if a == "rename": before = people.update(pid, name=b.get("name")); now = people.get(pid)
        elif a == "pin": before = people.update(pid, pin=b.get("pin")); now = before
        elif a == "private": before = people.update(pid, allow_private=bool(b.get("on"))); now = people.get(pid)
        elif a == "plugins": before = people.update(pid, plugins=b.get("plugins") or []); now = people.get(pid)
        else:
            before = people.get(pid)
            if before["removed"]: raise ValueError("%s was already removed" % before["name"])
            people.update(pid, removed=people._iso()); now = before
        title = {"rename": "Listener %s renamed to %s" % (before["name"], now["name"]),
                 "pin": "New PIN for %s" % before["name"],
                 "private": "%s %s private items" % (before["name"], "may see" if b.get("on") else "no longer sees"),
                 "plugins": "Plugins for %s: %s" % (before["name"], ", ".join(b.get("plugins") or []) or "none"),
                 "remove": "Listener %s removed" % before["name"]}[a]
        did = "signed out on every device; they sign in again" if a != "rename" else "only the name changed"
        if a == "remove": did = "signed out everywhere; their likes and plays are kept in case you bring them back"
        return {"ok": True, "decision": _pdec(title, did, {"op": a, "id": pid, "before": {k: before[k] for k in ("name", "pin", "allow_private", "plugins", "removed")}})}
    if a == "pass":
        r = people.make_pass(b.get("kind"), b.get("label"))
        r.update(_pass_link(r.pop("token")))
        r["decision"] = _pdec("Guest pass for %s (%s)" % (r["label"], people.PASS_KINDS[r["kind"]].lower()), "ends %s" % r["expires"].replace("T", " ")[:16], {"op": "pass", "id": r["id"]})
        return r
    if a == "pass-show":
        return _pass_link(people.pass_token(b.get("id")))
    if a == "pass-revoke":
        r = people.set_pass_revoked(b.get("id"), True)
        return {"ok": True, "decision": _pdec("Guest pass for %s taken back" % r["label"], "every device using it was signed out at once", {"op": "pass-revoke", "id": r["id"]})}
    raise ValueError("unknown action")


def _undo_people(e):
    u = e["undo"]; op = u.get("op")
    if op == "owner-pass": people._restore_owner_pass(u.get("old")); return "Owner passphrase back to what it was" if u.get("old") else "No owner passphrase again"
    if op == "add": p = people.get(u["id"]); people.update(u["id"], removed=people._iso()); return "%s removed again" % p["name"]
    if op == "pass": r = people.set_pass_revoked(u["id"], True); return "Pass for %s taken back" % r["label"]
    if op == "pass-revoke": r = people.set_pass_revoked(u["id"], False); return "Pass for %s works again" % r["label"]
    if op == "passkey-add": p = people.set_passkey_removed(u["id"], True); return "Passkey “%s” removed again" % p["label"]
    if op == "passkey-remove": p = people.set_passkey_removed(u["id"], False); return "Passkey “%s” works again" % p["label"]
    b = u.get("before") or {}
    if op == "rename": people.update(u["id"], name=b["name"]); return "Called %s again" % b["name"]
    if op == "pin": people.update(u["id"], pin_hash=b["pin"]); return "%s's old PIN works again" % b["name"]
    if op == "private": people.update(u["id"], allow_private=b["allow_private"]); return "%s: private items as before" % b["name"]
    if op == "plugins": people.update(u["id"], plugins=[x for x in (b.get("plugins") or "").split(",") if x]); return "%s: plugins as before" % b["name"]
    if op == "remove": people.update(u["id"], removed=None); return "%s is back" % b["name"]
    raise ValueError("this decision can't be undone")


def api_passkeys(w, rp):
    return {"passkeys": people.passkeys(w), "rp_id": rp, "rp_ok": people.rp_ok(rp)}


def api_passkeys_post(w, rp, b):
    """options / add {credential, label} / remove {id}. Adding and removing are logged in the Audit log and Decisions."""
    a, by = b.get("action"), (w.get("name") or w["role"]) if not w.get("local") else "owner (web UI)"
    if a == "options": return people.register_options(w, rp)
    if a == "add":
        p = people.add_passkey(w, rp, b.get("credential") or {}, b.get("label"))
        whose = people.passkey_owner_name(p)
        return {"ok": True, "passkey": p, "decision": _pdec("Passkey “%s” added for %s" % (p["label"], whose),
                "signs in on %s without a %s (added by %s)" % (rp, "passphrase" if p["role"] == "owner" else "PIN" if p["role"] == "listener" else "link", by),
                {"op": "passkey-add", "id": p["id"]})}
    if a == "remove":
        p = people.owns_passkey(w, str(b.get("id") or ""))
        people.set_passkey_removed(p["id"], True)
        return {"ok": True, "decision": _pdec("Passkey “%s” removed for %s" % (p["label"], people.passkey_owner_name(p)),
                "it can't sign in any more (removed by %s)" % by, {"op": "passkey-remove", "id": p["id"]})}
    raise ValueError("unknown action")


GET.update({"/api/people": api_people, "/api/party": api_party, "/api/party/guest": lambda qs: _pg_party_guest(qs, dict(OWNER_HERE, _key="host"))})
POST.update({"/api/people": api_people_post, "/api/party": api_party_post})


def _guest_gone_page(head="No karaoke here right now",
                     msg="The code may be mistyped, or the host has ended karaoke for guests. Scan the QR code on the karaoke screen again."):
    import html as _h
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Karaoke</title>"
            "<body style='margin:0;min-height:100vh;display:grid;place-items:center;background:#07080c;color:#eee;font:16px system-ui;text-align:center;padding:24px'>"
            f"<div><h1 style='font-size:22px'>{_h.escape(head)}</h1><p style='color:#aaa;max-width:34em'>{_h.escape(msg)}</p></div>")


def _signin_page(w=None):
    with open(os.path.join(HERE, "ui", "signin.html"), "rb") as f: return f.read()


def _people_index(w):
    """The app's page for someone signed in from another device: the same page, told who they are."""
    with open(os.path.join(HERE, "ui", "index.html"), "rb") as f: data = f.read()
    tag = ("<script>window.ARK_ME=%s</script>" % json.dumps(_me(w))).encode()
    return data.replace(b"<head>", b"<head>" + tag, 1)


if __name__ == "__main__":
    import paths as _paths
    if not _paths.CONFIGURED: _setup_server()      # first run: ask where the archive is (or set ARKSTEAD_ARCHIVE)
    if not _paths.available(): _data_missing_server()
    import archiver as _ar
    if not os.path.exists(_ar.DB_PATH): _ar.db().close()        # a new archive: empty catalog, so pages can read it before the first scan
    if not os.path.exists(os.path.join(SYSTEM, "discs.db")):
        import discstation as _ds; _ds.db().close()               # and an empty disc record (the station makes it too)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError as e:
        if e.errno == 48:
            sys.exit("Arkstead is already running at http://127.0.0.1:%d  (open that in a browser; "
                     "or use PORT=8788 to start a second copy)" % PORT)
        raise
    print("Arkstead on http://127.0.0.1:%d" % PORT, flush=True)
    import integrity as _ic; _ic.watcher()     # re-reads a slice of the archive each day; weekly mirror check
    import decisions as _dec; _dec.watcher()   # deletes Trash items whose 30 days are up
    lan_apply_all()          # the local network listener (and the secure address at home), if they're on in Settings
    threading.Thread(target=_home_https_watch, daemon=True, name="https-watch").start()
    try: media.init()        # new index columns exist before the first search
    except Exception as e: print("index init:", e)
    media.watcher(first=90)  # keeps the search index and auto-updating views current (first pass after the pages are warm)
    devices.watcher()        # syncs a device when it's plugged in (if set to)
    mirror.watcher()         # runs a mirror when its drive is plugged in (if set to)
    import mediaservers; mediaservers.watcher()   # asks Jellyfin/Plex to rescan after new rips (if set to)
    import gallery; gallery.warm()                 # makes photo/video previews in the background
    import plugins; plugins.start()                # the server part of every plugin that's turned on
    import tvcast; tvcast.clean_all()              # karaoke TV videos are only for the song that was on: none left over
    def _warm_pages():                             # fill the slow pages' caches right away, so the first visit is quick:
        # open tabs reload themselves after an update and ask for all of these within a second of the restart.
        # The same cache entries the pages read are filled, one after another (in parallel they fight over the drive).
        for fn in (lambda: api_overview({}), lambda: GET["/api/library"]({}), lambda: api_review({"fresh": ["1"]}),
                   lambda: api_jobs({}), lambda: api_discs({}), lambda: api_devices({}), lambda: api_recent({"days": ["30"]}),
                   lambda: uiapi.api_rebuy({}), lambda: api_appdata({})):
            try: fn()
            except Exception: pass
    threading.Thread(target=_warm_pages, daemon=True).start()
    if os.environ.get("ARCHIVE_AUTOSTART_STATION") == "1" and not station_pid():
        api_disc({"action": "start"})      # background service: be ready for discs right after login
        print("disc station started", flush=True)
    srv.serve_forever()

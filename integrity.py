"""Archive check: re-read every file in the archive now and then and make sure it hasn't changed on its own.

The first time a file is seen, its sha256 is recorded with its size and modified time. Later checks re-read it:
- same size and time, same sha256      → fine
- same size and time, different sha256 → damaged (the drive changed it; nobody wrote to it)
- different size or time               → it was rewritten on purpose (tags, a cover), so the new sha256 is recorded
- gone                                 → missing, unless it went to Arkstead's Trash, you removed it, or it moved

Checks run a little each day so the whole archive is re-read once per cycle (30 days by default), and pause
while the disc station is reading. "Check everything now" re-reads all of it in one go. Everything here only
reads the archive; the one exception is bringing back a damaged file's good copy from a mirror drive, which
moves the damaged file to Arkstead's Trash first.

It also checks plugged-in mirror drives once a week (mirror.verify), if that's switched on.
"""
import datetime as dt, hashlib, json, os, sqlite3, threading, time

from paths import SYSTEM, ARCHIVE

DB = os.path.join(SYSTEM, "integrity.db")
CFG = os.path.join(SYSTEM, "status", "_integrity.json")
SKIP_TOP = {"_system", "_Arkstead Trash", ".Trashes", ".Spotlight-V100", ".fseventsd", ".DocumentRevisions-V100", ".TemporaryItems"}
DEFAULTS = {"on": True, "cycle_days": 30, "mirror_weekly": True, "last_run": None, "last_result": None,
            "last_full": None, "last_mirror_check": None}
_lock = threading.RLock()
JOB = {"running": False, "stop": False, "done": 0, "total": 0, "bytes": 0, "total_bytes": 0, "kind": None,
       "started": None, "file": None, "result": None}


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def settings():
    try:
        with open(CFG) as f: s = json.load(f)
    except (FileNotFoundError, ValueError):
        s = {}
    return dict(DEFAULTS, **s)


def save_settings(**kw):
    with _lock:
        s = settings(); s.update(kw)
        os.makedirs(os.path.dirname(CFG), exist_ok=True)
        tmp = CFG + ".tmp"
        with open(tmp, "w") as f: json.dump(s, f, indent=1)
        os.replace(tmp, CFG)
    return s


def db():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")          # the page can read while a check writes
    c.execute("""CREATE TABLE IF NOT EXISTS files(rel TEXT PRIMARY KEY, size INT, mtime_ns INT, sha TEXT,
                 first_seen TEXT, verified TEXT, state TEXT DEFAULT 'new', note TEXT, since TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS files_verified ON files(verified)")
    c.execute("CREATE INDEX IF NOT EXISTS files_state ON files(state)")
    return c


def _audit(event, **f):
    try:
        import archiver
        archiver.audit_file(event, **f)
    except Exception:
        pass


def _sha(p, job=None):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
            if job is not None:
                job["bytes"] += len(b)
                if job["stop"]: raise InterruptedError
    return h.hexdigest()


def station_busy():
    try:
        with open(os.path.join(SYSTEM, "status", "_disc.json")) as f: st = json.load(f)
    except Exception:
        return False
    return bool(st.get("running") and st.get("state") in ("ripping", "imaging", "working", "scanning", "identifying"))


def _walk():
    """Every regular file in the archive (no symlinks: views are links back into the archive)."""
    root = os.path.realpath(ARCHIVE)
    out = {}
    for dp, dns, fns in os.walk(root):
        if dp == root: dns[:] = [d for d in dns if d not in SKIP_TOP and not d.startswith(".")]
        else: dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.startswith(".") or fn.endswith((".part", ".tmp")): continue
            p = os.path.join(dp, fn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not os.path.isfile(p) or os.path.islink(p): continue
            out[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns)
    return out


def _left_on_purpose():
    """Paths that left the archive through Arkstead (its Trash) or that you removed by hand and told us about."""
    gone = set()
    try:
        with open(os.path.join(SYSTEM, "trash.json")) as f: t = json.load(f)
        for e in t.get("items", []) + t.get("gone", []): gone.add(e["orig"])
    except Exception:
        pass
    try:
        with open(os.path.join(SYSTEM, "owner-removed.json")) as f: gone.update(json.load(f).keys())
    except Exception:
        pass
    return gone


def _in(rel, gone):
    return rel in gone or any(rel.startswith(g.rstrip("/") + "/") for g in gone)


MOVE_EVENTS = ("moved", "named", "track-tagged", "retagged", "set-aside")


def _audit_moves():
    """Where Arkstead itself moved or renamed files (old rel -> new rel), from logs/audit.jsonl. Naming a disc
    renames a track and writes its tags in one step, so the bytes change and a content match can't find it."""
    root = os.path.realpath(ARCHIVE) + os.sep
    out = {}
    try:
        with open(os.path.join(SYSTEM, "logs", "audit.jsonl"), encoding="utf-8") as f:
            for line in f:
                if '"src_abs"' not in line or '"dest_abs"' not in line: continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("event") not in MOVE_EVENTS: continue
                s, d = os.path.realpath(e.get("src_abs") or ""), os.path.realpath(e.get("dest_abs") or "")
                if s != d and s.startswith(root) and d.startswith(root):
                    out[s[len(root):]] = d[len(root):]
    except OSError:
        pass
    return out


def _follow(rel, moves, disk):
    """Follow a chain of recorded moves from rel; the place it ends up, if that file is on disk now."""
    seen = set()
    while rel in moves and rel not in seen:
        seen.add(rel); rel = moves[rel]
    if seen and rel not in disk:                    # then its folder was renamed
        for a, b in FOLDER_RENAMES:
            if rel.replace(a, b) in disk: return rel.replace(a, b)
    return rel if seen and rel in disk else None


def _renamed(c, r, moves, disk, new, by_size, now):
    """If Arkstead's own log says r was renamed to a file that's on disk, point the record there (its content
    changed, so it's read again on the next check) and return True."""
    dest = _follow(r["rel"], moves, disk)
    if not dest: return False
    if dest in new:
        new.remove(dest)
        if dest in by_size.get(disk[dest][0], []): by_size[disk[dest][0]].remove(dest)
        c.execute("UPDATE files SET rel=?, size=?, mtime_ns=?, sha=NULL, state='new', since=NULL, note=? WHERE rel=?",
                  (dest, disk[dest][0], disk[dest][1], "renamed from %s on %s" % (r["rel"], now[:10]), r["rel"]))
    else:                                                          # the new name is already on the list
        c.execute("DELETE FROM files WHERE rel=?", (r["rel"],))
    return True


FOLDER_RENAMES = (("/Floating songs/", "/Unknown album/"),)     # 2026-12-08, PR #134 (moved without a line per file in the audit log)


def _same_file_elsewhere(r, by_name):
    """A file that only changed folder (a folder renamed, like Floating songs -> Unknown album): exactly one file on
    disk with the same name and the same size, and the same content when we have its checksum."""
    for a, b in FOLDER_RENAMES:                 # a folder Arkstead renamed (tags may have been written since: small size change)
        alt = r["rel"].replace(a, b)
        if alt != r["rel"] and alt in by_name.get("__rels", set()):
            sz = by_name["__sizes"][alt]
            if abs(sz - (r["size"] or 0)) <= max(256 << 10, (r["size"] or 0) // 50): return alt
    cands = by_name.get((os.path.basename(r["rel"]), r["size"]), [])
    if len(cands) != 1: return None
    if r["sha"]:
        try:
            if _sha(os.path.join(ARCHIVE, cands[0])) != r["sha"]: return None
        except OSError:
            return None
    return cands[0]


def sync():
    """Bring the list up to date with what's on disk (stat only, no reading). Follows moves; files that left
    through Arkstead's Trash or that you removed are dropped quietly; anything else that vanished is missing."""
    disk = _walk()
    gone = _left_on_purpose()
    now = _now()
    c = db()
    known = {r["rel"]: r for r in c.execute("SELECT * FROM files")}
    new = [r for r in disk if r not in known]
    vanished = [r for r in known.values() if r["rel"] not in disk and r["state"] != "missing"]
    by_name = {}
    for rel, (size, _) in disk.items(): by_name.setdefault((os.path.basename(rel), size), []).append(rel)
    by_name["__rels"], by_name["__sizes"] = set(disk), {rel: v[0] for rel, v in disk.items()}
    taken = set()

    def _moved_folder(c, r, new, by_size, now):
        dest = _same_file_elsewhere(r, by_name)
        if not dest or dest in taken: return False
        taken.add(dest)
        if dest in new:
            new.remove(dest)
            if dest in by_size.get(disk[dest][0], []): by_size[disk[dest][0]].remove(dest)
            c.execute("UPDATE files SET rel=?, mtime_ns=?, state=CASE WHEN sha IS NULL THEN 'new' ELSE 'ok' END, since=NULL, note=? WHERE rel=?",
                      (dest, disk[dest][1], "moved from %s on %s" % (r["rel"], now[:10]), r["rel"]))
        else:                                                      # already listed under its new place
            c.execute("DELETE FROM files WHERE rel=?", (r["rel"],))
        return True
    back = [r for r in known.values() if r["rel"] in disk and r["state"] == "missing"]
    moved = dropped = missing = 0
    moves = None
    by_size = {}
    for rel in new: by_size.setdefault(disk[rel][0], []).append(rel)
    for r in vanished:
        if _in(r["rel"], gone):
            c.execute("DELETE FROM files WHERE rel=?", (r["rel"],)); dropped += 1; continue
        twin = None
        if r["sha"]:
            for cand in by_size.get(r["size"], []):          # a move: same size somewhere new, same content
                try:
                    if _sha(os.path.join(ARCHIVE, cand)) == r["sha"]: twin = cand; break
                except OSError:
                    pass
        if twin:
            by_size[r["size"]].remove(twin); new.remove(twin)
            c.execute("UPDATE files SET rel=?, mtime_ns=?, note=? WHERE rel=?",
                      (twin, disk[twin][1], "moved from %s on %s" % (r["rel"], now[:10]), r["rel"]))
            moved += 1
            continue
        if moves is None: moves = _audit_moves()
        if _renamed(c, r, moves, disk, new, by_size, now):          # renamed and re-tagged by Arkstead
            moved += 1
        elif _moved_folder(c, r, new, by_size, now):                 # its folder was renamed
            moved += 1
        else:
            c.execute("UPDATE files SET state='missing', since=?, note=? WHERE rel=?", (now, "not found in the archive", r["rel"]))
            missing += 1
    for r in [r for r in known.values() if r["state"] == "missing" and r["rel"] not in disk]:
        if moves is None: moves = _audit_moves()                  # earlier false alarms: renames made before this fix
        if _renamed(c, r, moves, disk, new, by_size, now) or _moved_folder(c, r, new, by_size, now): moved += 1
    for r in back:
        size, mt = disk[r["rel"]]
        c.execute("UPDATE files SET state='new', size=?, mtime_ns=?, since=NULL, note='back in its place' WHERE rel=?", (size, mt, r["rel"]))
    c.executemany("INSERT OR IGNORE INTO files(rel,size,mtime_ns,first_seen,state) VALUES (?,?,?,?, 'new')",
                  [(rel, disk[rel][0], disk[rel][1], now) for rel in new])
    c.commit(); c.close()
    return {"files": len(disk), "new": len(new), "moved": moved, "dropped": dropped, "missing": missing}


def _check_one(c, r, job=None):
    p = os.path.join(ARCHIVE, r["rel"])
    now = _now()
    try:
        st = os.stat(p)
    except OSError:
        c.execute("UPDATE files SET state='missing', since=COALESCE(since, ?), note='not found in the archive' WHERE rel=?", (now, r["rel"]))
        return "missing"
    sha = _sha(p, job)
    same_stat = (st.st_size, st.st_mtime_ns) == (r["size"], r["mtime_ns"])
    if not r["sha"]:
        c.execute("UPDATE files SET sha=?, size=?, mtime_ns=?, verified=?, state='ok', note=NULL, since=NULL WHERE rel=?",
                  (sha, st.st_size, st.st_mtime_ns, now, r["rel"]))
        return "recorded"
    if sha == r["sha"]:
        c.execute("UPDATE files SET verified=?, state='ok', mtime_ns=?, since=NULL, note=CASE WHEN state='damaged' THEN 'reads fine again' ELSE note END WHERE rel=?",
                  (now, st.st_mtime_ns, r["rel"]))
        return "ok"
    if same_stat:
        c.execute("UPDATE files SET verified=?, state='damaged', since=COALESCE(since, ?), note=? WHERE rel=?",
                  (now, now, "the content changed but nothing wrote to it (same size and date)", r["rel"]))
        return "damaged"
    c.execute("UPDATE files SET sha=?, size=?, mtime_ns=?, verified=?, state='ok', since=NULL, note=? WHERE rel=?",
              (sha, st.st_size, st.st_mtime_ns, now, "rewritten on %s (tags or cover) · new checksum recorded" % dt.datetime.fromtimestamp(st.st_mtime_ns / 1e9).date(), r["rel"]))
    return "updated"


def check(budget_bytes=None, kind="daily"):
    """Re-read the files that were checked longest ago (new ones first) until the byte budget is used.
    budget_bytes=None reads everything. Returns a summary and records it."""
    with _lock:
        if JOB["running"]: raise ValueError("a check is already running")
        JOB.update(running=True, stop=False, done=0, total=0, bytes=0, total_bytes=0, kind=kind, started=_now(), file=None, result=None)
    counts = {"ok": 0, "recorded": 0, "updated": 0, "damaged": 0, "missing": 0}
    stopped = False
    try:
        s = sync()
        c = db()
        rows = c.execute("SELECT * FROM files WHERE state!='missing' ORDER BY verified IS NOT NULL, verified").fetchall()
        pick, total = [], 0
        for r in rows:
            if budget_bytes is not None and pick and total + (r["size"] or 0) > budget_bytes: break
            pick.append(r); total += r["size"] or 0
        JOB.update(total=len(pick), total_bytes=total)
        last_commit = time.time()
        for r in pick:
            if JOB["stop"]: stopped = True; break
            if kind != "full" and station_busy(): stopped = True; break     # give the drive back to the disc station
            JOB["file"] = "a private file" if (r["rel"].startswith("NSFW/") or "/NSFW/" in r["rel"]) else r["rel"]
            try:
                counts[_check_one(c, r, JOB)] += 1
            except InterruptedError:
                stopped = True; break
            except OSError as e:
                c.execute("UPDATE files SET state='missing', since=COALESCE(since, ?), note=? WHERE rel=?", (_now(), "couldn't be read: %s" % e.strerror, r["rel"]))
                counts["missing"] += 1
            JOB["done"] += 1
            if time.time() - last_commit > 5: c.commit(); last_commit = time.time()
        c.commit()
        bad = c.execute("SELECT state, COUNT(*) n FROM files WHERE state IN ('damaged','missing') GROUP BY state").fetchall()
        c.close()
        probs = {r["state"]: r["n"] for r in bad}
        res = "%s files read%s · %s" % (f"{JOB['done']:,}", " (paused)" if stopped else "",
                                         "no problems" if not probs else " · ".join("%d %s" % (n, k) for k, n in probs.items()))
        if counts["damaged"] or counts["missing"]:
            _audit("archive-check-failed", reason="%s check: %d damaged, %d missing" % (kind, counts["damaged"], counts["missing"]))
        elif kind == "full" or counts["updated"]:
            _audit("archive-checked", reason="%s check: %s" % (kind, res))
        upd = {"last_run": _now(), "last_result": res}
        if kind == "full" and not stopped: upd["last_full"] = _now()
        save_settings(**upd)
        out = dict(counts, sync=s, stopped=stopped, result=res, read_bytes=JOB["bytes"])
        JOB["result"] = out
        return out
    finally:
        JOB.update(running=False, file=None)


def start_full():
    if JOB["running"]: raise ValueError("a check is already running")
    threading.Thread(target=lambda: _safe(check, None, "full"), daemon=True, name="archive-check").start()
    return {"started": True}


def stop():
    JOB["stop"] = True
    return {"stopping": JOB["running"]}


def _safe(fn, *a):
    try: return fn(*a)
    except Exception as e:
        _audit("archive-check-failed", error=str(e))


def summary():
    c = db()
    t = c.execute("""SELECT COUNT(*) n, COALESCE(SUM(size),0) b, SUM(sha IS NOT NULL) rec,
                     SUM(verified >= ?) recent, MIN(verified) oldest FROM files WHERE state!='missing'""",
                  ((dt.datetime.now() - dt.timedelta(days=settings()["cycle_days"])).isoformat(timespec="seconds"),)).fetchone()
    probs = [dict(r) for r in c.execute("SELECT rel, size, state, since, note, verified FROM files WHERE state IN ('damaged','missing') ORDER BY since")]
    c.close()
    s = settings()
    per_day = int((t["b"] or 0) / max(1, s["cycle_days"]))
    return {"settings": s, "files": t["n"], "bytes": t["b"], "recorded": t["rec"] or 0, "in_cycle": t["recent"] or 0,
            "oldest": t["oldest"], "per_day": per_day, "problems": probs, "job": dict(JOB), "busy": station_busy()}


def problems():
    c = db()
    r = [dict(x) for x in c.execute("SELECT rel, size, sha, state, since, note FROM files WHERE state IN ('damaged','missing')")]
    c.close()
    return r


# ------------------------------------------------------------- what you can do about a problem
def accept(rel):
    """"It's fine as it is now": record the file's current checksum (damaged) or stop looking for it (missing)."""
    c = db()
    r = c.execute("SELECT * FROM files WHERE rel=?", (rel,)).fetchone()
    if not r or r["state"] not in ("damaged", "missing"): c.close(); raise ValueError("that file has no problem to accept")
    undo = dict(r)
    if r["state"] == "damaged":
        p = os.path.join(ARCHIVE, rel); st = os.stat(p); sha = _sha(p)
        c.execute("UPDATE files SET sha=?, size=?, mtime_ns=?, verified=?, state='ok', since=NULL, note=? WHERE rel=?",
                  (sha, st.st_size, st.st_mtime_ns, _now(), "accepted as it is now by you on %s" % _now()[:10], rel))
        did = "recorded the file as it is now; it won't be flagged again unless it changes again"
    else:
        c.execute("DELETE FROM files WHERE rel=?", (rel,))
        did = "stopped looking for it"
    c.commit(); c.close()
    _audit("archive-check-accepted", dest_abs=rel, reason=did)
    return undo, did


def unaccept(row):
    c = db()
    cols = ["rel", "size", "mtime_ns", "sha", "first_seen", "verified", "state", "note", "since"]
    c.execute("INSERT OR REPLACE INTO files(%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))), [row.get(k) for k in cols])
    c.commit(); c.close()


def mirror_copy_for(rel, sha):
    """A plugged-in mirror drive holding this file with the checksum we recorded, or None."""
    try:
        import mirror
    except Exception:
        return None
    for m in mirror.status()["mirrors"]:
        if not m.get("connected"): continue
        root = os.path.join(m["mount"], m["folder"])
        try:
            mc = sqlite3.connect("file:%s?mode=ro" % os.path.join(root, mirror.DBNAME), uri=True, timeout=5)
            row = mc.execute("SELECT sha FROM files WHERE rel=?", (rel,)).fetchone(); mc.close()
        except Exception:
            continue
        p = os.path.join(root, rel)
        if row and row[0] == sha and os.path.isfile(p): return {"mirror": m["name"], "path": p}
    return None


def restore_from_mirror(rel):
    """Copy the good copy back from a mirror, check it, move the damaged (or no) file to Arkstead's Trash, put it in place."""
    import decisions as D, shutil
    c = db()
    r = c.execute("SELECT * FROM files WHERE rel=?", (rel,)).fetchone(); c.close()
    if not r or r["state"] not in ("damaged", "missing") or not r["sha"]: raise ValueError("that file has no problem to fix")
    src = mirror_copy_for(rel, r["sha"])
    if not src: raise ValueError("no plugged-in mirror drive has a good copy of it")
    dest = os.path.join(ARCHIVE, rel)
    tmp = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        shutil.copy2(src["path"], tmp)
        if _sha(tmp) != r["sha"]: raise ValueError("the mirror's copy didn't check out either; nothing was changed")
        tid = None
        if os.path.exists(dest):
            tid = D.trash_put(rel, "Archive check", why="damaged copy, replaced from the mirror %s" % src["mirror"])["id"]
        os.rename(tmp, dest)
    finally:
        if os.path.exists(tmp): os.remove(tmp)
    st = os.stat(dest)
    c = db()
    c.execute("UPDATE files SET size=?, mtime_ns=?, verified=?, state='ok', since=NULL, note=? WHERE rel=?",
              (st.st_size, st.st_mtime_ns, _now(), "brought back from the mirror %s on %s" % (src["mirror"], _now()[:10]), rel))
    c.commit(); c.close()
    _audit("copied", source_abs=src["path"], dest_abs=dest, sha256=r["sha"], reason="archive check: good copy brought back from the mirror")
    return {"mirror": src["mirror"], "trash_id": tid}


# ------------------------------------------------------------- the schedule
def _mirror_weekly():
    try:
        import mirror
    except Exception:
        return
    week = (dt.datetime.now() - dt.timedelta(days=7)).isoformat(timespec="seconds")
    for m in mirror.status()["mirrors"]:
        if not m.get("connected") or (m.get("job") or {}).get("running"): continue
        if m.get("last_verify") and m["last_verify"] > week: continue
        try:
            mirror.verify(m["id"], n=500)
            save_settings(last_mirror_check=_now())
        except Exception as e:
            _audit("mirror-failed", source=m["id"], error="weekly check: %s" % e)


def watcher(every=600):
    def loop():
        time.sleep(90)                        # let the server settle first
        while True:
            try:
                s = settings()
                due = not s["last_run"] or dt.datetime.fromisoformat(s["last_run"]) < dt.datetime.now() - dt.timedelta(hours=20)
                if s["on"] and due and not JOB["running"] and not station_busy():
                    c = db(); total = c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0]; c.close()
                    check(max(1 << 30, int(total / max(1, s["cycle_days"]))), "daily")
                if s["mirror_weekly"] and not station_busy(): _mirror_weekly()
            except Exception as e:
                _audit("archive-check-failed", error="scheduled check: %s" % e)
            time.sleep(every)
    threading.Thread(target=loop, daemon=True, name="archive-check-watch").start()

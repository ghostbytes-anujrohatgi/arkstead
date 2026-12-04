"""Decisions you can take back, and Arkstead's own 30-day Trash.

Every decision about a disc or source (keep what was read, hide a notice, set a disc aside) is logged
in <data>/decisions.json with what it did and what's needed to undo it.

Anything Arkstead removes (the image of a set-aside disc, a file removed from the library) goes to
<archive>/_Arkstead Trash/ first, on the same drive, so moving it there and back is instant and the
30-day clock doesn't depend on the Mac's Trash. Items are deleted for good only when their date
passes, when you press Delete now, or when you empty the Trash. Source drives and discs are only
ever read: nothing outside the archive can be put in here.
"""
import datetime as dt, json, os, shutil, threading, time, uuid

from paths import SYSTEM, ARCHIVE

TRASH_DIR = os.path.join(ARCHIVE, "_Arkstead Trash")
TRASH_IDX = os.path.join(SYSTEM, "trash.json")
DEC_FILE = os.path.join(SYSTEM, "decisions.json")
DAYS = 30
WARN_DAYS = 3
_lock = threading.RLock()


def _audit(event, **f):
    try:
        import archiver
        archiver.audit_file(event, **f)
    except Exception:
        pass


def _load(p, default):
    try:
        with open(p) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def _save(p, v):
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(v, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _size(p):
    if os.path.isfile(p): return os.path.getsize(p)
    n = 0
    for dp, _, fns in os.walk(p):
        for fn in fns:
            try: n += os.path.getsize(os.path.join(dp, fn))
            except OSError: pass
    return n


# ---------------------------------------------------------------- the Trash
def _archive_path(rel):
    """Full path of something inside the archive that may go to the Trash, or ValueError."""
    root = os.path.realpath(ARCHIVE)
    full = os.path.realpath(os.path.join(ARCHIVE, str(rel or "").strip("/")))
    if not full.startswith(root + os.sep): raise ValueError("only things inside the archive can go to Arkstead's Trash")
    top = os.path.relpath(full, root).split(os.sep)[0]
    if top in ("_system", "_Arkstead Trash") or full == root: raise ValueError("that can't go to the Trash")
    if os.path.dirname(full) == root: raise ValueError("top-level library folders can't go to the Trash")
    return full


def trash_put(rel, came_from, why="", decision=None, days=DAYS):
    """Move an archive file or folder into Arkstead's Trash. Returns the Trash entry."""
    full = _archive_path(rel)
    if not os.path.exists(full): raise ValueError("%s isn't there any more" % os.path.basename(full))
    with _lock:
        tid = uuid.uuid4().hex[:12]
        dest = os.path.join(TRASH_DIR, tid, os.path.basename(full))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        size = _size(full)
        try: os.rename(full, dest)
        except OSError: shutil.move(full, dest)
        until = (dt.date.today() + dt.timedelta(days=days)).isoformat() if days else None
        e = {"id": tid, "name": os.path.basename(full), "orig": os.path.relpath(full, os.path.realpath(ARCHIVE)),
             "dir": os.path.isdir(dest), "size": size, "at": _now(), "until": until,
             "came_from": came_from, "why": why, "decision": decision}
        idx = _load(TRASH_IDX, {"items": [], "gone": []}); idx["items"].append(e); _save(TRASH_IDX, idx)
    _audit("arktrash-put", dest_abs=full, size=size, reason="%s · kept until %s" % (came_from, until or "you delete it"))
    return e


def _find(idx, tid):
    e = next((x for x in idx["items"] if x["id"] == tid), None)
    if not e: raise ValueError("that item isn't in the Trash any more")
    return e


def trash_list():
    idx = _load(TRASH_IDX, {"items": [], "gone": []})
    today = dt.date.today()
    items = []
    for e in sorted(idx["items"], key=lambda x: x["at"], reverse=True):
        x = dict(e)
        x["days_left"] = (dt.date.fromisoformat(e["until"]) - today).days if e.get("until") else None
        x["missing"] = not os.path.exists(os.path.join(TRASH_DIR, e["id"], e["name"]))
        items.append(x)
    left = [x["days_left"] for x in items if x["days_left"] is not None]
    return {"items": items, "size": sum(x.get("size") or 0 for x in items), "days": DAYS,
            "next_days": min(left) if left else None, "folder": TRASH_DIR}


def trash_restore(tid):
    with _lock:
        idx = _load(TRASH_IDX, {"items": [], "gone": []}); e = _find(idx, tid)
        src = os.path.join(TRASH_DIR, tid, e["name"])
        dest = os.path.join(ARCHIVE, e["orig"])
        if not os.path.exists(src): raise ValueError("%s is missing from the Trash folder" % e["name"])
        if os.path.exists(dest): raise ValueError("something is already at %s — move it first" % e["orig"])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try: os.rename(src, dest)
        except OSError: shutil.move(src, dest)
        try: os.rmdir(os.path.join(TRASH_DIR, tid))
        except OSError: pass
        idx["items"] = [x for x in idx["items"] if x["id"] != tid]; _save(TRASH_IDX, idx)
    _audit("arktrash-restore", dest_abs=dest, reason="put back from Arkstead's Trash")
    return e


def trash_keep(tid, days):
    """days: a number of days from today, or None to keep it until you delete it."""
    with _lock:
        idx = _load(TRASH_IDX, {"items": [], "gone": []}); e = _find(idx, tid)
        e["until"] = (dt.date.today() + dt.timedelta(days=int(days))).isoformat() if days else None
        _save(TRASH_IDX, idx)
    _audit("arktrash-keep", dest_abs=e["orig"], reason="kept until %s" % (e["until"] or "you delete it"))
    return e


def _delete(idx, e, why):
    p = os.path.join(TRASH_DIR, e["id"])
    if os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)
    idx["items"] = [x for x in idx["items"] if x["id"] != e["id"]]
    idx.setdefault("gone", []).append({"id": e["id"], "name": e["name"], "orig": e["orig"], "at": _now(), "why": why, "decision": e.get("decision")})
    idx["gone"] = idx["gone"][-500:]
    _audit("arktrash-delete", dest_abs=e["orig"], size=e.get("size"), reason=why)


def trash_delete(tid):
    with _lock:
        idx = _load(TRASH_IDX, {"items": [], "gone": []}); e = _find(idx, tid)
        _delete(idx, e, "deleted for good by you"); _save(TRASH_IDX, idx)
    return e


def trash_empty():
    with _lock:
        idx = _load(TRASH_IDX, {"items": [], "gone": []}); n = len(idx["items"])
        for e in list(idx["items"]): _delete(idx, e, "Trash emptied by you")
        _save(TRASH_IDX, idx)
    return n


def purge():
    """Delete for good whatever is past its date. Runs from the watcher."""
    today = dt.date.today().isoformat(); n = 0
    with _lock:
        idx = _load(TRASH_IDX, {"items": [], "gone": []})
        for e in list(idx["items"]):
            if e.get("until") and e["until"] < today:
                _delete(idx, e, "%d days in Arkstead's Trash were up" % DAYS); n += 1
        if n: _save(TRASH_IDX, idx)
    return n


def due_soon():
    """Items deleted for good within WARN_DAYS days (for Needs you)."""
    return [x for x in trash_list()["items"] if x["days_left"] is not None and x["days_left"] <= WARN_DAYS]


def trash_gone(tid):
    return next((g for g in _load(TRASH_IDX, {"items": [], "gone": []}).get("gone", []) if g["id"] == tid), None)


def trash_has(tid):
    return any(x["id"] == tid for x in _load(TRASH_IDX, {"items": [], "gone": []})["items"])


def watcher():
    def loop():
        while True:
            try: purge()
            except Exception: pass
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True, name="arktrash").start()


# ---------------------------------------------------------------- the decisions log
def log(kind, item, title, did, undo=None):
    with _lock:
        d = _load(DEC_FILE, [])
        e = {"id": uuid.uuid4().hex[:12], "at": _now(), "kind": kind, "item": item, "title": title, "did": did,
             "undo": undo or {}, "undone_at": None}
        d.append(e); _save(DEC_FILE, d[-5000:])
    return e


def get(did):
    return next((x for x in _load(DEC_FILE, []) if x["id"] == did), None)


def mark_undone(did, how=""):
    with _lock:
        d = _load(DEC_FILE, [])
        for x in d:
            if x["id"] == did: x["undone_at"] = _now(); x["undone_how"] = how
        _save(DEC_FILE, d)


def entries():
    return list(reversed(_load(DEC_FILE, [])))

"""Find & select actions on the archive itself.

Move: put ticked songs or albums in another folder inside the archive. A move never leaves its shelf
(Music/CD, Music/Hi-Res, Music/MP3, Photos, Videos, Movies, NSFW), never overwrites anything and never
touches a source. It's a rename on the same drive, so the content is untouched. Everything that knows a song
by its path follows it: the source plan (so re-planning leaves it where you put it), plays, favorites and tags,
cassette and view lists, album track lists. Each move is one decision you can undo.

Not in the archive yet: files a source scan found that still wait in a plan. "Copy into the archive" approves
just the ticked ones and copies them (sha256-checked) with the source's own apply job.
"""
import datetime as dt, json, os, sqlite3, threading

from paths import ARCHIVE, SYSTEM

CATALOG = os.path.join(SYSTEM, "catalog.db")
PLAYS = os.path.join(SYSTEM, "plays.db")
PINNED = os.path.join(SYSTEM, "moved-by-you.json")
LISTS = [os.path.join(SYSTEM, f) for f in ("cassettes.json", "views.json", "song-fixes.json")]   # song-fixes: "Not sure" marks follow the song
import ruleset

TOPS = tuple(ruleset.folder(k) for k in ("music", "photos", "videos", "movies", "nsfw")) + ("TV",)


def _shelved():
    """Folders whose sub-folders are shelves (a move never leaves its shelf): {"Music": ("CD", "Analog", …)}."""
    return {ruleset.folder("music"): tuple(ruleset.shelf_names())}
SIDECARS = (".lrc",)
_lock = threading.Lock()


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def clean_rel(p):
    parts = [x for x in str(p or "").replace("\\", "/").strip("/").split("/") if x not in ("", ".")]
    if not parts or ".." in parts: raise ValueError("pick a folder inside the archive")
    if parts[0] not in TOPS: raise ValueError("“%s” isn't a place in the archive Arkstead can move things to" % parts[0])
    if any(x.startswith(".") for x in parts): raise ValueError("folder names can't start with a dot")
    return "/".join(parts)


def shelf(rel):
    """Where something lives: Music/CD, Music/Hi-Res, Music/MP3, Photos, Videos, Movies, NSFW…"""
    parts = rel.split("/")
    sh = _shelved()
    if parts[0] in sh and len(parts) > 1 and parts[1] in sh[parts[0]]: return "/".join(parts[:2])
    return parts[0]


def plan(items, dest):
    """items: [{"path": rel, "folder": bool}]; dest: a folder inside the archive. Returns what would move and why not."""
    dest = clean_rel(dest)
    moves, problems, seen = [], [], set()
    for it in items:
        old = clean_rel(it["path"]); name = old.split("/")[-1]
        full = os.path.join(ARCHIVE, old)
        if it.get("folder") and not os.path.isdir(full) or not it.get("folder") and not os.path.isfile(full):
            problems.append({"path": old, "why": "not there any more"}); continue
        new = dest + "/" + name
        if new == old or os.path.dirname(old) == dest: problems.append({"path": old, "why": "already in that folder"}); continue
        if shelf(dest + "/x") != shelf(old):
            problems.append({"path": old, "why": "stays in %s (a move never changes the shelf)" % shelf(old)}); continue
        if it.get("folder") and (dest + "/").startswith(old + "/"): problems.append({"path": old, "why": "can't go inside itself"}); continue
        if os.path.exists(os.path.join(ARCHIVE, new)) or new.lower() in seen:
            problems.append({"path": old, "why": "there's already a “%s” there" % name}); continue
        seen.add(new.lower()); moves.append({"old": old, "new": new, "folder": bool(it.get("folder"))})
    return {"dest": dest, "moves": moves, "problems": problems, "shelf": shelf(dest + "/x")}


def _files_under(rel):
    base = os.path.join(ARCHIVE, rel)
    for dp, dns, fns in os.walk(base):
        for f in fns:
            if not f.startswith("."): yield os.path.relpath(os.path.join(dp, f), ARCHIVE)


def _tidy_parent(rel):
    d = os.path.dirname(os.path.join(ARCHIVE, rel))
    while d.startswith(ARCHIVE + os.sep) and os.path.dirname(d) != ARCHIVE:       # never removes a top folder
        try:
            left = [x for x in os.listdir(d) if x != ".DS_Store"]
            if left: break
            if os.path.exists(os.path.join(d, ".DS_Store")): os.remove(os.path.join(d, ".DS_Store"))
            os.rmdir(d)
        except OSError: break
        d = os.path.dirname(d)


def _rewrite_lists(mapping):
    """Saved song lists (cassettes, views) name songs by path: point them at the new place."""
    def walk(v):
        if isinstance(v, str): return mapping.get(v, v)
        if isinstance(v, list): return [walk(x) for x in v]
        if isinstance(v, dict): return {k: walk(x) for k, x in v.items()}
        return v
    n = 0
    for f in LISTS:
        try: d = json.load(open(f))
        except (OSError, ValueError): continue
        new = walk(d)
        if new != d:
            tmp = f + ".tmp"; json.dump(new, open(tmp, "w"), indent=1); os.replace(tmp, f); n += 1
    return n


def run(moves, audit, why="moved by you in Find & select", pin=True):
    """Do the moves. Returns (file pairs, top-level pairs done, failures)."""
    files, done, failed = [], [], []
    with _lock:
        for m in moves:
            old, new = m["old"], m["new"]
            try:
                src, dst = os.path.join(ARCHIVE, old), os.path.join(ARCHIVE, new)
                if os.path.exists(dst): raise RuntimeError("something is already there")
                inner = list(_files_under(old)) if m["folder"] else [old]
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)                       # same drive: content untouched
                pairs = [(f, new + f[len(old):]) for f in inner] if m["folder"] else [(old, new)]
                if not m["folder"]:                       # synced lyrics etc. go with the song
                    for ext in SIDECARS:
                        so = os.path.splitext(src)[0] + ext
                        if os.path.isfile(so) and not os.path.exists(os.path.splitext(dst)[0] + ext):
                            os.rename(so, os.path.splitext(dst)[0] + ext)
                            pairs.append((os.path.splitext(old)[0] + ext, os.path.splitext(new)[0] + ext))
                files += pairs; done.append((old, new, m["folder"]))
                audit("archive-moved", src_abs=src, dest_abs=dst, n=len(pairs), reason=why, by="owner (web UI)")
                _tidy_parent(old)
            except Exception as e:
                failed.append({"path": old, "why": str(e)[:200]})
                audit("archive-move-failed", src_abs=os.path.join(ARCHIVE, old), dest_abs=os.path.join(ARCHIVE, new), error=str(e)[:300])
        if files: _follow(files, pin)
    return files, done, failed


def _follow(pairs, pin=True):
    """Everything that knows these files by path learns the new one."""
    c = sqlite3.connect(CATALOG, timeout=30)
    try: pinned = json.load(open(PINNED))
    except (OSError, ValueError): pinned = {}
    for o, n in pairs:
        for (fid,) in c.execute("SELECT file_id FROM plan WHERE dest=? AND status='done'", (o,)).fetchall():
            if pin: pinned[str(fid)] = n          # re-planning leaves it where you put it
            else: pinned.pop(str(fid), None)      # an undo: back to where the plan had it
        c.execute("UPDATE plan SET dest=?, dest_abs=?, new_dest=NULL WHERE dest=? AND status='done'", (n, os.path.join(ARCHIVE, n), o))
        c.execute("UPDATE archive SET dest=? WHERE dest=?", (n, o))
    c.commit(); c.close()
    tmp = PINNED + ".tmp"; json.dump(pinned, open(tmp, "w")); os.replace(tmp, PINNED)
    try:
        p = sqlite3.connect(PLAYS, timeout=30)
        p.executemany("UPDATE plays SET path=? WHERE path=?", [(n, o) for o, n in pairs]); p.commit(); p.close()
    except sqlite3.Error: pass
    _rewrite_lists(dict(pairs))


# ---------------------------------------------------------------- not in the archive yet
def waiting(q="", kind="", limit=500):
    """Files a source scan found that aren't copied in yet (planned to be copied, waiting for you or failed)."""
    c = sqlite3.connect("file:%s?mode=ro" % CATALOG, uri=True, timeout=10); c.row_factory = sqlite3.Row
    w, a = ["p.action='copy'", "p.status IN ('pending','approved','error')", "p.dest NOT LIKE 'NSFW/%'"], []
    if kind: w.append("f.kind=?"); a.append(kind)
    for t in (q or "").split():
        w.append("(f.relpath LIKE ? OR p.dest LIKE ? OR f.meta LIKE ?)"); a += ["%" + t + "%"] * 3
    sql = ("SELECT p.id, p.status, p.dest, p.reason, p.confidence, p.error, f.relpath, f.size, f.kind, f.ext, f.meta, s.name source, s.root "
           "FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE " + " AND ".join(w))
    try:
        tot = c.execute("SELECT COUNT(*), SUM(f.size) FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE "
                        + " AND ".join(w), a).fetchone()
        rows = []
        for r in c.execute(sql + " ORDER BY s.name, p.dest LIMIT ?", a + [int(limit)]):
            m = {}
            try: m = json.loads(r["meta"] or "{}") or {}
            except ValueError: pass
            tg = {k.lower(): v for k, v in (m.get("tags") or m).items()} if isinstance(m, dict) else {}
            rows.append({"id": r["id"], "status": r["status"], "dest": r["dest"], "from": r["relpath"], "source": r["source"],
                         "size": r["size"], "kind": r["kind"], "ext": r["ext"], "note": r["error"] or r["reason"] or "",
                         "low": r["confidence"] == "low", "online": os.path.isdir(r["root"] or ""),
                         "artist": str(tg.get("artist") or "").strip(), "title": str(tg.get("title") or "").strip(), "album": str(tg.get("album") or "").strip()})
    finally:
        c.close()
    return {"rows": rows, "matched": tot[0] or 0, "size": tot[1] or 0}


def approve(ids):
    """Approve just these rows. Returns {source name: [plan ids]} so each source can copy them."""
    ids = [int(i) for i in ids if str(i).isdigit()][:5000]
    if not ids: raise ValueError("nothing ticked")
    c = sqlite3.connect(CATALOG, timeout=30); c.row_factory = sqlite3.Row
    by = {}
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        for r in c.execute("SELECT p.id, s.name, s.root FROM plan p JOIN sources s ON s.id=p.source_id WHERE p.id IN (%s) AND p.action='copy' "
                           "AND p.status IN ('pending','approved','error')" % ",".join("?" * len(ch)), ch):
            if not os.path.isdir(r["root"] or ""): raise ValueError("the drive for “%s” isn't plugged in" % r["name"])
            by.setdefault(r["name"], []).append(r["id"])
    for ids_ in by.values():
        c.execute("UPDATE plan SET status='approved' WHERE id IN (%s)" % ",".join("?" * len(ids_)), ids_)
    c.commit(); c.close()
    return by

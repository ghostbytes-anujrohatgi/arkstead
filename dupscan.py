"""Duplicate songs already in the archive: the same recording kept more than once under different names.

The check is cheap first and careful second. Songs are grouped by a cleaned-up title (tags, or the file name),
then only pairs with a length within 4 s and the same (or an unknown) artist are listened to: their
Chromaprint fingerprints must be 85%+ alike. Nothing is removed by the check. Each group waits in Needs you;
the owner keeps one (the others go to Arkstead's Trash for 30 days) or keeps all, and both can be undone.
Private (NSFW) songs are never part of it.
"""
import collections, datetime as dt, hashlib, json, os, sqlite3, threading

from paths import ARCHIVE, SYSTEM
import clash

RESULTS = os.path.join(SYSTEM, "archive-dups.json")
KEPT = os.path.join(SYSTEM, "archive-dups-kept.json")      # groups the owner said to keep as they are
FPCACHE = os.path.join(SYSTEM, "fp-cache.json")
job = {"state": "idle"}
_lock = threading.Lock()


def _load(p, d):
    try: return json.load(open(p))
    except Exception: return d


def _save(p, v):
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(v, f, indent=1)
    os.replace(tmp, p)


def gid(paths):
    return hashlib.sha1("\n".join(sorted(paths)).encode()).hexdigest()[:12]


def _compatible(a, b):
    (_, aa, ad), (_, ba, bd) = a, b
    if ad and bd and abs(ad - bd) > 4: return False
    return not aa or not ba or aa == ba or aa in ba or ba in aa


def scan(progress=None):
    """Find duplicate groups. Returns the saved results."""
    with _lock:
        if job.get("state") == "running": raise ValueError("the duplicate check is already running")
        job.clear(); job.update(state="running", done=0, total=0, started=dt.datetime.now().isoformat(timespec="seconds"))
    try:
        c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "index.db"), uri=True, timeout=20)
        rows = c.execute("SELECT path, title, artist, duration, mtime FROM items WHERE type='music' AND COALESCE(nsfw,0)=0").fetchall()
        c.close()
        by = collections.defaultdict(list); mt = {}
        for p, t, a, d, m in rows:
            k = clash.norm(t or os.path.basename(p))
            if k and len(k) >= 2: by[k].append((p, clash.norm(a), d or 0)); mt[p] = m
        pairs = [(v[i], v[j]) for v in by.values() if len(v) > 1 for i in range(len(v)) for j in range(i + 1, len(v)) if _compatible(v[i], v[j])]
        need = sorted({x[0] for pr in pairs for x in pr})
        job["total"] = len(need)
        cache = _load(FPCACHE, {})
        fps = {}
        for i, p in enumerate(need):
            key = "%s|%s" % (p, mt.get(p))
            if key in cache: fps[p] = cache[key]
            else:
                full = os.path.join(ARCHIVE, p)
                fps[p] = clash._raw_fp(full) if os.path.isfile(full) else []
                cache[key] = fps[p]
            job["done"] = i + 1
            if progress: progress(i + 1, len(need))
        _save(FPCACHE, cache)
        parent = {}
        def find(x):
            while parent.get(x, x) != x: x = parent[x]
            return x
        sims = {}
        for a, b in pairs:
            s = clash.similarity(fps.get(a[0]), fps.get(b[0]))
            if s is not None and s >= 0.85:
                parent[find(a[0])] = find(b[0]); sims[(a[0], b[0])] = s
        groups = collections.defaultdict(list)
        for p in {x for pr in sims for x in pr}: groups[find(p)].append(p)
        kept = set(_load(KEPT, []))
        out = []
        for members in groups.values():
            g = gid(members)
            if g in kept: continue
            files = []
            for p in sorted(members):
                info = clash.probe(os.path.join(ARCHIVE, p)) if os.path.isfile(os.path.join(ARCHIVE, p)) else None
                if info: files.append(dict(info, path=p))
            if len(files) < 2: continue
            best = max(files, key=_rank)
            sim = min(v for k, v in sims.items() if k[0] in members and k[1] in members)
            out.append({"id": g, "files": files, "suggest": best["path"], "similarity": sim})
        out.sort(key=lambda g: g["files"][0]["path"].lower())
        res = {"scanned": dt.datetime.now().isoformat(timespec="seconds"), "songs": len(rows), "checked": len(need), "groups": out}
        _save(RESULTS, res)
        job.update(state="done", groups=len(out))
        return res
    except Exception as e:
        job.update(state="failed", error=str(e)[:300]); raise


def _rank(f):
    """Best copy first: better sound, then fuller tags, then a real album folder (not Unknown album or _Unidentified), then length."""
    tags = sum(1 for k in ("title", "artist", "album") if f.get(k))
    named = not any(x in f["path"] for x in ("/Unknown album/", "/_Unidentified/"))
    return (clash._quality(f), tags, named, f.get("seconds") or 0, -len(f["path"]))


def results():
    r = _load(RESULTS, {"scanned": None, "groups": []})
    kept = set(_load(KEPT, []))
    groups = []
    for g in r.get("groups") or []:
        if g["id"] in kept: continue
        g = dict(g); g["files"] = [f for f in g["files"] if os.path.isfile(os.path.join(ARCHIVE, f["path"]))]
        if len(g["files"]) >= 2:
            g["suggest"] = max(g["files"], key=_rank)["path"]      # re-ranked on read, so older scans get the tag rule too
            groups.append(g)
    return dict(r, groups=groups, job={k: job.get(k) for k in ("state", "done", "total", "error")})


def resolve(group_id, keep):
    """keep = the path to keep (the others go to Arkstead's Trash) or "all" (they're kept and not asked about again)."""
    import decisions as D, media
    g = next((x for x in results()["groups"] if x["id"] == group_id), None)
    if not g: raise ValueError("that group was already decided")
    paths = [f["path"] for f in g["files"]]
    name = os.path.basename(g["suggest"])
    if keep == "all":
        k = _load(KEPT, []); k.append(group_id); _save(KEPT, k)
        msg = "Kept all %d copies of %s" % (len(paths), name)
        return msg, D.log("archive-dups", group_id, "%s: kept all %d copies" % (name, len(paths)), msg, undo={"kept": group_id})
    if keep not in paths: raise ValueError("that file isn't in this group")
    trashed = []
    for p in paths:
        if p == keep: continue
        e = D.trash_put(p, "duplicate of %s" % keep, why="the same song was kept as %s" % os.path.basename(keep))
        trashed.append({"id": e["id"], "path": p})
    try: media.repath([(t["path"], keep) for t in trashed]); media.forget([t["path"] for t in trashed])
    except Exception: pass
    msg = "Kept %s; %d other cop%s in Arkstead's Trash for 30 days" % (os.path.basename(keep), len(trashed), "y is" if len(trashed) == 1 else "ies are")
    return msg, D.log("archive-dups", group_id, "%s: kept one copy" % os.path.basename(keep), msg, undo={"trash": trashed, "keep": keep})


def undo(e):
    import decisions as D
    u = e["undo"]
    if u.get("kept"):
        _save(KEPT, [x for x in _load(KEPT, []) if x != u["kept"]])
        return "The copies are back in Needs you to decide again"
    back = 0
    for t in u.get("trash") or []:
        try: D.trash_restore(t["id"]); back += 1
        except ValueError: pass
    try:
        import media; media.build_paths([t["path"] for t in u.get("trash") or []]) if hasattr(media, "build_paths") else None
    except Exception: pass
    return "%d cop%s put back from Arkstead's Trash" % (back, "y" if back == 1 else "ies")

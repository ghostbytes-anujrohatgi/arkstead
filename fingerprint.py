#!/usr/bin/env python3
"""
Identify untagged music by its sound (Chromaprint + AcoustID + MusicBrainz).

  fingerprint.py run <source> [--all]   fingerprint + look up audio files that have no usable tags
                                        (--all: every audio file in the source, e.g. to check tags)
  fingerprint.py show <source>          print proposed album matches per folder
  fingerprint.py accept <source> <id>   accept a proposed album (planner will use it)
  fingerprint.py reject <source> <id>

Source files are only READ.  Results live in catalog.db (tables fingerprints, fp_albums).
Accepted matches are used by `archiver.py plan` for folder/file naming.

Needs a free AcoustID application key in _system/config/acoustid.key
(register at https://acoustid.org/new-application).  Fingerprinting itself works offline.
"""
import collections, json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tools  # noqa: E402  (where every outside program is found)
import archiver  # noqa: E402

KEY_FILE = os.path.join(archiver.SYSTEM, "config", "acoustid.key")
FPCALC = tools.path("fpcalc")
UA = "Arkstead/1.0 ( personal media archive )"


def db():
    c = archiver.db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS fingerprints(file_id INTEGER PRIMARY KEY, source_id INT, sha256 TEXT,
        duration REAL, fingerprint TEXT, status TEXT, best_score REAL, results TEXT, looked_up TEXT, error TEXT);
    CREATE TABLE IF NOT EXISTS fp_albums(id INTEGER PRIMARY KEY, source_id INT, dir TEXT, release_id TEXT,
        artist TEXT, album TEXT, year TEXT, coverage REAL, avg_score REAL, files INT, matched INT,
        tracks TEXT, status TEXT DEFAULT 'pending', UNIQUE(source_id, dir));
    """)
    return c


def api_key():
    k = os.environ.get("ACOUSTID_KEY")
    if not k and os.path.exists(KEY_FILE):
        k = open(KEY_FILE).read().strip()
    return k or None


def fpcalc(path):
    p = subprocess.run([FPCALC, "-json", "-length", "120", path], capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "fpcalc failed").strip()[:200])
    d = json.loads(p.stdout)
    return float(d["duration"]), d["fingerprint"]


_last = [0.0]


def acoustid_lookup(key, duration, fp):
    # AcoustID allows 3 requests/second
    wait = 0.34 - (time.time() - _last[0])
    if wait > 0: time.sleep(wait)
    body = urllib.parse.urlencode({"client": key, "duration": int(duration), "fingerprint": fp,
                                   "meta": "recordings releasegroups releases tracks"}).encode()
    for i in range(4):
        _last[0] = time.time()
        req = urllib.request.Request("https://api.acoustid.org/v2/lookup", data=body,
                                     headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and i < 3:
                time.sleep(2 * (i + 1)); continue
            msg = e.read().decode(errors="replace")[:300]
            raise RuntimeError("AcoustID HTTP %s: %s" % (e.code, msg))
        if d.get("status") != "ok":
            raise RuntimeError("AcoustID error: %s" % d.get("error", {}).get("message", d))
        return d.get("results", [])
    raise RuntimeError("AcoustID: too many retries")


def candidates(results):
    """Flatten AcoustID results into per-release candidates for one file."""
    out = []
    for res in results:
        score = res.get("score", 0)
        for rec in res.get("recordings", []) or []:
            rec_artist = ", ".join(a.get("name", "") for a in rec.get("artists", []) or [])
            for rg in rec.get("releasegroups", []) or []:
                rg_artist = ", ".join(a.get("name", "") for a in rg.get("artists", []) or []) or rec_artist
                for rel in rg.get("releases", []) or []:
                    year = str((rel.get("date") or {}).get("year") or "")
                    pos = None; disc = None; total = None
                    for med in rel.get("mediums", []) or []:
                        for t in med.get("tracks", []) or []:
                            if t.get("id") or t.get("title"):
                                pos = t.get("position"); disc = med.get("position"); total = med.get("track_count")
                    out.append({"score": score, "release": rel.get("id"), "album": rel.get("title") or rg.get("title"),
                                "album_artist": rg_artist, "artist": rec_artist or rg_artist, "title": rec.get("title"),
                                "year": year, "track": pos, "disc": disc, "track_count": total,
                                "type": rg.get("type"), "secondary": rg.get("secondarytypes") or []})
            if not res.get("recordings"):
                continue
    return out


def cmd_run(src_name, all_files=False):
    c = db()
    src = archiver.source_row(c, src_name); sid = src["id"]; root = src["root"]
    key = api_key()
    rows = c.execute("SELECT * FROM files WHERE source_id=? AND kind='audio'", (sid,)).fetchall()
    todo = []
    for r in rows:
        m = json.loads(r["meta"] or "{}")
        tagged = archiver.first(m, "Album") and archiver.first(m, "AlbumArtist", "Albumartist", "Band", "Artist") \
            and archiver.first(m, "Title")
        if all_files or not tagged:
            todo.append(r)
    done = {r["file_id"]: r for r in c.execute("SELECT * FROM fingerprints WHERE source_id=?", (sid,))}
    print("%d audio files need identification (%d already fingerprinted)" % (len(todo), sum(1 for r in todo if r["id"] in done)))
    if not key:
        print("NOTE: no AcoustID key (%s) — fingerprinting only, lookups skipped" % KEY_FILE)
    for i, r in enumerate(todo):
        prev = done.get(r["id"])
        if prev and prev["status"] in ("matched", "nomatch") and prev["sha256"] == r["sha256"]:
            continue
        path = os.path.join(root, r["relpath"])
        try:
            if prev and prev["fingerprint"] and prev["sha256"] == r["sha256"]:
                dur, fp = prev["duration"], prev["fingerprint"]
            else:
                dur, fp = fpcalc(path)
            status, res, best, err = "fingerprinted", None, None, None
            if key:
                results = acoustid_lookup(key, dur, fp)
                cands = candidates(results)
                best = max([x.get("score", 0) for x in results] or [0])
                status = "matched" if cands else "nomatch"
                res = json.dumps(cands[:80])
        except Exception as e:
            status, err, dur, fp, res, best = "error", str(e)[:300], None, None, None, None
            low = str(e).lower()
            if "invalid" in low and ("api key" in low or "client" in low):
                sys.exit("AcoustID rejected the API key in %s" % KEY_FILE)
        c.execute("INSERT INTO fingerprints(file_id, source_id, sha256, duration, fingerprint, status, best_score, results, looked_up, error) "
                  "VALUES(?,?,?,?,?,?,?,?,datetime('now'),?) ON CONFLICT(file_id) DO UPDATE SET sha256=excluded.sha256, "
                  "duration=excluded.duration, fingerprint=COALESCE(excluded.fingerprint, fingerprint), status=excluded.status, "
                  "best_score=excluded.best_score, results=excluded.results, looked_up=excluded.looked_up, error=excluded.error",
                  (r["id"], sid, r["sha256"], dur, fp, status, best, res, err))
        if i % 10 == 0:
            c.commit()
            archiver.status(src_name, "fingerprinting", i + 1, len(todo), r["relpath"])
            print("  %d/%d  %s  %s" % (i + 1, len(todo), status, r["relpath"][:90]), flush=True)
    c.commit()
    build_albums(c, sid)
    archiver.status(src_name, "fingerprinted", len(todo), len(todo))
    print("done")


def build_albums(c, sid):
    """Album-level vote per folder: the release most tracks agree on wins."""
    rows = c.execute("SELECT fp.file_id, fp.results, fp.status, f.relpath FROM fingerprints fp JOIN files f ON f.id=fp.file_id "
                     "WHERE fp.source_id=?", (sid,)).fetchall()
    dirs = collections.defaultdict(list)
    for r in rows:
        dirs[os.path.dirname(r["relpath"])].append(r)
    for d, rs in dirs.items():
        votes = collections.defaultdict(float); info = {}
        per_file = {}
        for r in rs:
            cands = json.loads(r["results"] or "[]")
            per_file[r["file_id"]] = cands
            seen = set()
            for cd in cands:
                if cd["release"] in seen: continue
                seen.add(cd["release"])
                w = cd["score"]
                if cd.get("type") == "Album" and not cd.get("secondary"): w *= 1.15   # prefer studio albums
                votes[cd["release"]] += w
                info.setdefault(cd["release"], cd)
        if not votes:
            continue
        rel = max(votes, key=lambda k: (votes[k], -(int(info[k]["year"] or 9999))))
        ri = info[rel]
        tracks, matched, scores = {}, 0, []
        for r in rs:
            cands = per_file[r["file_id"]]
            hit = next((x for x in cands if x["release"] == rel), None)
            if hit:
                matched += 1; scores.append(hit["score"])
            else:
                hit = max(cands, key=lambda x: x["score"]) if cands else None
            if hit:
                tracks[r["file_id"]] = {"title": hit["title"], "artist": hit["artist"], "track": hit["track"],
                                        "disc": hit["disc"], "in_release": hit["release"] == rel, "score": hit["score"]}
        cov = matched / float(len(rs))
        c.execute("INSERT INTO fp_albums(source_id, dir, release_id, artist, album, year, coverage, avg_score, files, matched, tracks) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id, dir) DO UPDATE SET release_id=excluded.release_id, "
                  "artist=excluded.artist, album=excluded.album, year=excluded.year, coverage=excluded.coverage, "
                  "avg_score=excluded.avg_score, files=excluded.files, matched=excluded.matched, tracks=excluded.tracks, "
                  "status=CASE WHEN fp_albums.release_id=excluded.release_id THEN fp_albums.status ELSE 'pending' END",
                  (sid, d, rel, ri["album_artist"], ri["album"], ri["year"], round(cov, 3),
                   round(sum(scores) / len(scores), 3) if scores else 0, len(rs), matched, json.dumps(tracks)))
    c.commit()


def fp_meta(c, sid):
    """Synthetic tag dicts for files in ACCEPTED albums, used by the planner when real tags are missing."""
    out = {}
    try:
        albums = c.execute("SELECT * FROM fp_albums WHERE source_id=? AND status='accepted'", (sid,)).fetchall()
    except Exception:
        return out
    for a in albums:
        for fid, t in json.loads(a["tracks"] or "{}").items():
            out[int(fid)] = {"Album": a["album"], "AlbumArtist": a["artist"], "Artist": t.get("artist") or a["artist"],
                             "Title": t.get("title"), "Track": t.get("track"), "PartOfSet": t.get("disc"),
                             "Year": a["year"], "_fp": True}
    return out


def cmd_show(src_name):
    c = db(); sid = archiver.source_row(c, src_name)["id"]
    for a in c.execute("SELECT * FROM fp_albums WHERE source_id=? ORDER BY coverage DESC", (sid,)):
        print("[%d] %-8s %3.0f%% of %d files, score %.2f  %s — %s (%s)\n      %s" % (
            a["id"], a["status"], 100 * a["coverage"], a["files"], a["avg_score"], a["artist"], a["album"], a["year"] or "?", a["dir"]))


def cmd_set(src_name, aid, status):
    c = db(); sid = archiver.source_row(c, src_name)["id"]
    n = c.execute("UPDATE fp_albums SET status=? WHERE id=? AND source_id=?", (status, int(aid), sid)).rowcount
    c.commit(); print("%s %d" % (status, n))


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == "run": cmd_run(a[1], "--all" in a)
    elif len(a) == 2 and a[0] == "show": cmd_show(a[1])
    elif len(a) == 3 and a[0] in ("accept", "reject"): cmd_set(a[1], a[2], a[0] + "ed")
    else: sys.exit(__doc__)

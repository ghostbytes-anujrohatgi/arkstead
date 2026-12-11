"""Name clashes while copying into the archive: a different file already has the name a new file would get.

Nothing is overwritten and nothing is copied until the owner decides. For each clash Arkstead compares the two
files (does the sound match, which copy is better: lossless before lossy, then bitrate, then sample rate) and
suggests one of three choices. Every choice is logged in Decisions and can be undone:
  keep     keep the archive's copy; the new one isn't copied (it stays on the disc / disc image)
  replace  the archive's copy goes to Arkstead's Trash (30 days) and the better new one takes its place
  both     the new one is copied next to it as "name (2).ext"
"""
import base64, datetime as dt, hashlib, json, os, shutil, sqlite3, subprocess

from paths import ARCHIVE

FFPROBE = "/opt/homebrew/bin/ffprobe"
FPCALC = "/opt/homebrew/bin/fpcalc"
LOSSLESS = {"flac", "alac", "wav", "pcm_s16le", "pcm_s24le", "pcm_s16be", "aiff", "ape", "wavpack"}
CLASH_MSG = "destination exists with different content"


def _db():
    import archiver
    return archiver.db()


def migrate(c):
    """Copies that failed on a clash before this existed become clashes to decide."""
    n = c.execute("UPDATE plan SET status='clash' WHERE status='error' AND error LIKE ?", ("%" + CLASH_MSG + "%",)).rowcount
    if n: c.commit()
    return n


def rows(source=None):
    c = _db()
    try:
        migrate(c)
        q = ("SELECT p.id pid, p.dest, p.src_abs, p.reason, s.name source, s.root, f.relpath, f.size, f.sha256 "
             "FROM plan p JOIN files f ON f.id=p.file_id JOIN sources s ON s.id=p.source_id WHERE p.status='clash'")
        return [dict(r) for r in c.execute(q + (" AND s.name=?" if source else "") + " ORDER BY p.dest", (source,) if source else ())]
    finally:
        c.close()


def _incoming(r):
    p = r.get("src_abs") or os.path.join(r["root"], r["relpath"])
    return p if os.path.isfile(p) else None


def probe(path):
    """Codec, bitrate, sample rate, bits, length and the main tags of an audio file."""
    try:
        out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "format=bit_rate,duration:format_tags=title,artist,album:stream=codec_name,sample_rate,bits_per_raw_sample,bits_per_sample,bit_rate",
                              "-of", "json", path], capture_output=True, text=True, timeout=60).stdout
        d = json.loads(out or "{}")
    except Exception:
        d = {}
    f, s = d.get("format") or {}, (d.get("streams") or [{}])[0]
    tags = {k.lower(): v for k, v in (f.get("tags") or {}).items()}
    codec = s.get("codec_name") or os.path.splitext(path)[1][1:].lower()
    br = int(s.get("bit_rate") or f.get("bit_rate") or 0)
    bits = int(s.get("bits_per_raw_sample") or s.get("bits_per_sample") or 0)
    return {"codec": codec, "lossless": codec in LOSSLESS, "kbps": round(br / 1000) if br else None,
            "sample_rate": int(s.get("sample_rate") or 0) or None, "bits": bits or None,
            "seconds": round(float(f.get("duration") or 0), 1) or None, "size": os.path.getsize(path),
            "title": tags.get("title"), "artist": tags.get("artist"), "album": tags.get("album")}


def _quality(p):
    return (1 if p["lossless"] else 0, p["bits"] or 16 if p["lossless"] else 0, p["kbps"] or 0, p["sample_rate"] or 0)


def _raw_fp(path):
    try:
        out = subprocess.run([FPCALC, "-raw", "-json", "-length", "60", path], capture_output=True, text=True, timeout=90).stdout
        return json.loads(out).get("fingerprint") or []
    except Exception:
        return []


def similarity(a, b):
    """0..1: how alike two Chromaprint fingerprints are, at the best small time offset (1 = same recording)."""
    if not a or not b: return None
    best = 0.0
    for off in range(-12, 13):
        pairs = [(a[i], b[i + off]) for i in range(len(a)) if 0 <= i + off < len(b)]
        if len(pairs) < 20: continue
        diff = sum(bin((x ^ y) & 0xFFFFFFFF).count("1") for x, y in pairs)
        best = max(best, 1 - diff / (32.0 * len(pairs)))
    return round(best, 3)


def compare(r):
    """Both files side by side, whether they're the same song, and what Arkstead suggests."""
    old = os.path.join(ARCHIVE, r["dest"])
    new = _incoming(r)
    out = {"pid": r["pid"], "source": r["source"], "name": os.path.basename(r["dest"]), "dest": r["dest"],
           "from": r["relpath"], "archive": probe(old) if os.path.isfile(old) else None, "incoming": probe(new) if new else None}
    if not out["archive"]:
        out.update(same=None, why="The archive's file isn't there any more, so the new one can simply be copied", suggest="both"); return out
    if not out["incoming"]:
        out.update(same=None, why="The disc's copy isn't open right now (put the disc back in, or open its image), so the two can't be compared", suggest="keep"); return out
    sim = similarity(_raw_fp(old), _raw_fp(new))
    a, b = out["archive"], out["incoming"]
    close_len = a["seconds"] and b["seconds"] and abs(a["seconds"] - b["seconds"]) <= 3
    if sim is not None:
        same = sim >= 0.85 or (sim >= 0.7 and close_len)
        how = "the sound matches (%d%%)" % round(sim * 100) if same else "the sound is different (%d%% alike)" % round(sim * 100)
    else:
        same = bool(close_len and (a["title"] or "").lower() == (b["title"] or "").lower())
        how = "same length and title" if same else "different length or title (the sound couldn't be compared)"
    out["same"], out["similarity"] = same, sim
    if same:
        better = "incoming" if _quality(b) > _quality(a) else "archive"
        out["better"] = better
        out["suggest"] = "replace" if better == "incoming" else "keep"
        out["why"] = "Same song: %s. %s" % (how, "The disc's copy is better quality, so it can take the archive's place"
                                            if better == "incoming" else "The archive's copy is as good or better, so the disc's copy isn't needed")
    else:
        out["suggest"] = "both"
        out["why"] = "Different songs with the same file name: %s. Keep both" % how
    return out


def _copy_verified(src, dst, sha):
    tmp = dst + ".partial"
    h = hashlib.sha256()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(src, "rb") as fi, open(tmp, "wb") as fo:                 # the source is only read
        for chunk in iter(lambda: fi.read(4 << 20), b""):
            h.update(chunk); fo.write(chunk)
        fo.flush(); os.fsync(fo.fileno())
    if h.hexdigest() != sha:
        os.remove(tmp); raise RuntimeError("the disc's file changed since it was listed")
    import archiver
    if archiver.sha256(tmp) != sha:
        os.remove(tmp); raise RuntimeError("the copy didn't check out after writing")
    shutil.copystat(src, tmp); os.rename(tmp, dst)


def _free_name(dst, sha):
    import archiver
    stem, ext = os.path.splitext(dst); k = 2
    while os.path.exists("%s (%d)%s" % (stem, k, ext)):
        if archiver.sha256("%s (%d)%s" % (stem, k, ext)) == sha: break
        k += 1
    return "%s (%d)%s" % (stem, k, ext)


def resolve(pid, choice, by="owner (web UI)"):
    """Carry out a choice for one clash. Returns (message, decision-entry)."""
    import archiver, decisions as D
    if choice not in ("keep", "replace", "both"): raise ValueError("choose keep, replace or both")
    r = next((x for x in rows() if x["pid"] == int(pid)), None)
    if not r: raise ValueError("that clash was already decided")
    old_rel, now = r["dest"], dt.datetime.now().isoformat()
    old = os.path.join(ARCHIVE, old_rel); new = _incoming(r)
    c = _db()
    try:
        if choice == "keep":
            c.execute("UPDATE plan SET action='dup', status='done', done_at=?, error=NULL, reason=? WHERE id=?",
                      (now, "you kept the archive's copy of this name", r["pid"]))
            undo = {"pid": r["pid"], "choice": "keep", "dest": old_rel}
            msg = "Kept the archive's copy; the disc's copy wasn't added"
        else:
            if not new: raise ValueError("the disc's copy isn't open: put the disc back in (or open its image) first")
            undo = {"pid": r["pid"], "choice": choice, "dest": old_rel}
            if choice == "replace":
                e = D.trash_put(old_rel, "replaced by a better copy from %s" % r["source"], why="duplicate: the new copy is better")
                try:
                    _copy_verified(new, old, r["sha256"])
                except Exception:
                    D.trash_restore(e["id"]); raise
                dst = old; undo["trash_id"] = e["id"]
                msg = "The disc's better copy replaced the archive's; the old one is in Arkstead's Trash for 30 days"
            else:
                dst = _free_name(old, r["sha256"])
                if not os.path.exists(dst): _copy_verified(new, dst, r["sha256"])
                msg = "Copied as %s, next to the archive's file" % os.path.basename(dst)
            rel = os.path.relpath(dst, ARCHIVE); undo["copied"] = rel
            c.execute("UPDATE plan SET dest=?, status='done', done_at=?, error=NULL, dest_abs=? WHERE id=?", (rel, now, dst, r["pid"]))
            c.execute("INSERT OR IGNORE INTO archive(sha256, dest, file_id, added) "
                      "SELECT f.sha256, ?, f.id, ? FROM plan p JOIN files f ON f.id=p.file_id WHERE p.id=?", (rel, now, r["pid"]))
        archiver.audit(c, "clash-" + choice, source=r["source"], src_abs=new, dest_abs=old, reason=msg, by=by)
        c.commit()
    finally:
        c.close()
    title = "%s: %s" % (os.path.basename(old_rel), {"keep": "kept the archive's copy", "replace": "replaced with the better copy from " + r["source"],
                                                   "both": "kept both"}[choice])
    return msg, D.log("dup-choice", r["source"], title, msg, undo=undo)


def undo(e):
    """Put a clash back as undecided: the copy made goes to the Trash, a replaced file comes back."""
    import decisions as D
    u = e["undo"]
    if u.get("copied") and os.path.exists(os.path.join(ARCHIVE, u["copied"])):
        D.trash_put(u["copied"], "undo of a duplicate choice", why="the choice was undone")
    if u.get("trash_id"): D.trash_restore(u["trash_id"])
    c = _db()
    try:
        c.execute("UPDATE plan SET action='copy', status='clash', done_at=NULL, error=?, dest=COALESCE(?, dest) WHERE id=?",
                  ("RuntimeError: " + CLASH_MSG, u.get("dest"), u["pid"]))
        if u.get("copied"): c.execute("DELETE FROM archive WHERE dest=? AND file_id=(SELECT file_id FROM plan WHERE id=?)", (u["copied"], u["pid"]))
        c.commit()
    finally:
        c.close()
    return "Back in Needs you to decide again"

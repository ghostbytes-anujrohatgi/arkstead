"""Virtual CDs for mixes: a burned CD of songs from different albums, kept as the disc it was, without a second copy.

When a disc is named as a mix, each song identified on an album is filed under that album like any other song
(Music/CD/<Artist>/<Year - Album>/<Title>.flac), songs nobody could identify stay floating songs
(Music/CD/Floating songs/<disc>), and the disc itself is remembered here as a virtual CD: its name and its songs in
burned order. Nothing is duplicated. Arkstead plays it as a list, shows it in the Library, and lays it out for other
players as a folder of links with a playlist in <drive>/Views/Virtual CDs/ (links only, never copies).

A song that later moves (filed again, renamed, undone) is found again by its title, artist and length.
"""
import datetime as dt, json, os, re, shutil, sqlite3, subprocess
import tools

import media
from paths import SYSTEM, ARCHIVE
import ruleset  # where each kind of content goes (folders, names)

DISCS = os.path.join(SYSTEM, "discs")
VIRTUAL_ROOT = os.path.join(os.path.dirname(ARCHIVE), "Views", "Virtual CDs")
OURS = ("Virtual CD.m3u8", "virtual-cd.json", "READ ME - virtual CD.txt", ".DS_Store")
METAFLAC, FLAC = tools.path("metaflac"), tools.path("flac")
DISC_RX = re.compile(r"^[A-Z]{2,5}-\d{4}$")


def _clean(s, n=120):
    return re.sub(r"\s{2,}", " ", re.sub(r'[\x00-\x1f/:\\]', " ", str(s or ""))).strip().strip(".")[:n]


def _path(did):
    if not DISC_RX.match(did or ""): raise ValueError("bad disc id")
    return os.path.join(DISCS, did, "virtual-cd.json")


def load(did):
    try:
        with open(_path(did)) as f: return json.load(f)
    except (OSError, ValueError): return None


def save(rec):
    p = _path(rec["id"]); os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(rec, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def all_ids():
    try: names = sorted(os.listdir(DISCS))
    except OSError: return []
    return [d for d in names if DISC_RX.match(d) and os.path.isfile(os.path.join(DISCS, d, "virtual-cd.json"))]


def split_from(s):
    """'Some Album (Deluxe) (2013)' -> ('Some Album (Deluxe)', '2013')."""
    s = _clean(s)
    m = re.match(r"^(.*?)\s*\((\d{4})\)$", s)
    return (m.group(1).strip(), m.group(2)) if m else (s, "")


# ---------- finding songs again ----------
def _norm(s): return re.sub(r"[^a-z0-9]+", "", (s or "").lower()) if re.search(r"[A-Za-z0-9]", s or "") else re.sub(r"\s+", "", s or "")


def resolve(rec):
    """Each track with where it lives now ('path' or None) and whether it had to be looked for."""
    out, c = [], None
    for t in rec.get("tracks") or []:
        t = dict(t)
        if t.get("path") and os.path.isfile(os.path.join(ARCHIVE, t["path"])):
            out.append(t); continue
        if c is None:
            c = media.db(ro=True); c.row_factory = sqlite3.Row
        best = None
        if t.get("title"):
            for r in c.execute("SELECT path, artist, duration FROM items WHERE type='music' AND nsfw=0 AND title=? COLLATE NOCASE", (t["title"],)):
                if t.get("artist") and _norm(r["artist"]) and _norm(r["artist"]) not in _norm(t["artist"]) and _norm(t["artist"]) not in _norm(r["artist"]): continue
                if t.get("secs") and r["duration"] and abs(r["duration"] - t["secs"]) > 3: continue
                best = r["path"]; break
        t["path"], t["found_again"] = best, bool(best)
        out.append(t)
    if c is not None: c.close()
    return out


def summary(rec):
    tr = resolve(rec)
    have = sum(1 for t in tr if t.get("path"))
    return {"id": rec["id"], "kind": "mix", "title": rec["name"], "artist": rec.get("artist") or "Various Artists", "year": rec.get("year") or "",
            "added": rec.get("created"), "tracks": tr, "have": have, "pct": round(100 * have / max(1, len(tr))),
            "albums": len({(t.get("artist"), t.get("album")) for t in tr if t.get("album")}),
            "floating": sum(1 for t in tr if not t.get("album")), "folder": folder(rec), "condition": "mix"}


def all_summaries():
    out = []
    for did in all_ids():
        rec = load(did)
        if rec: out.append(summary(rec))
    return out


def edit(did, name=None, artist=None, year=None):
    """Change a virtual CD's own name, its artist line (e.g. Various Artists, or who made the mix) and year. Only this
    record and its folder of links change; the songs stay where they are. Returns (record, what it was before)."""
    rec = load(did)
    if not rec: raise ValueError("no virtual CD for %s" % did)
    before = {"name": rec.get("name") or "", "artist": rec.get("artist") or "", "year": rec.get("year") or ""}
    old = folder(rec)
    if name is not None:
        name = _clean(name)
        if not name: raise ValueError("give it a name")
        rec["name"] = name
    if artist is not None: rec["artist"] = _clean(artist) or "Various Artists"
    if year is not None: rec["year"] = re.sub(r"\D", "", str(year))[:4]
    rec["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    save(rec)
    if os.path.isdir(old) and old != folder(rec):        # only our links and files leave the old folder
        for fn in os.listdir(old):
            full = os.path.join(old, fn)
            if os.path.islink(full) or fn in OURS: os.unlink(full)
        try: os.rmdir(old)
        except OSError: pass
    return rec, before


# ---------- links for other players ----------
def folder(rec):
    return os.path.join(VIRTUAL_ROOT, "%s - %s [%s]" % (_clean(rec.get("artist") or "Various Artists", 60), _clean(rec["name"], 90), rec["id"]))


def build_links(rec):
    """<drive>/Views/Virtual CDs/<Artist> - <Name> [<disc>]/: one numbered link per song in burned order, a playlist and
    a note. Only links and these files are ever replaced; anything else found there is left alone."""
    tr = resolve(rec)
    d = folder(rec)
    os.makedirs(d, exist_ok=True)
    for fn in os.listdir(d):
        full = os.path.join(d, fn)
        if os.path.islink(full): os.unlink(full)
    m3u = ["#EXTM3U", "#PLAYLIST:%s (virtual CD %s)" % (rec["name"], rec["id"])]
    note = ["Virtual CD: %s — %s (%s)" % (rec.get("artist") or "Various Artists", rec["name"], rec["id"]), "",
            "A mix disc kept as it was burned. The songs live in the archive under their own albums; these are links,",
            "nothing here is a copy. Made by Arkstead.", ""]
    for t in tr:
        line = "%02d  %s — %s" % (t["n"], t.get("artist") or "?", t.get("title") or "?")
        if t.get("path"):
            name = "%02d - %s%s" % (t["n"], _clean(t.get("title") or "Track %02d" % t["n"], 80), os.path.splitext(t["path"])[1])
            os.symlink(os.path.join(ARCHIVE, t["path"]), os.path.join(d, name))
            m3u += ["#EXTINF:%d,%s - %s" % (int(t.get("secs") or -1), t.get("artist") or "", t.get("title") or ""), name]
            line += "  ·  " + t["path"]
        else:
            m3u.append("# missing: %s - %s" % (t.get("artist") or "", t.get("title") or "")); line += "  ·  not in the archive now"
        note.append(line)
    for fn, body in (("Virtual CD.m3u8", "\n".join(m3u) + "\n"), ("READ ME - virtual CD.txt", "\n".join(note) + "\n"),
                     ("virtual-cd.json", json.dumps(dict(rec, tracks=tr), indent=1, ensure_ascii=False))):
        p = os.path.join(d, fn)
        if os.path.lexists(p) and (os.path.islink(p) or not os.path.isfile(p)): continue
        with open(p, "w") as f: f.write(body)
    return d


def rebuild_all(log=lambda *_: None):
    for did in all_ids():
        try:
            rec = load(did)
            if rec: build_links(rec)
        except Exception as e: log("virtual CD %s: %s" % (did, e))


# ---------- filing a mix ----------
def _flac_tags(path, tags, remove=()):
    """Write tags into our own FLAC copy through a temp file; the audio must check identical (STREAMINFO md5 + flac -t)."""
    md5 = subprocess.run([METAFLAC, "--show-md5sum", path], capture_output=True, text=True).stdout.strip()
    tmp = os.path.join(os.path.dirname(path), ".vcd-" + os.path.basename(path))
    try:
        shutil.copy2(path, tmp)
        args = [METAFLAC] + ["--remove-tag=%s" % k for k in remove]
        for k, v in tags.items():
            args += ["--remove-tag=%s" % k] + (["--set-tag=%s=%s" % (k, v)] if v else [])
        p = subprocess.run(args + [tmp], capture_output=True, text=True)
        if p.returncode: raise RuntimeError(p.stderr.strip()[:200] or "metaflac failed")
        if subprocess.run([METAFLAC, "--show-md5sum", tmp], capture_output=True, text=True).stdout.strip() != md5 or \
                subprocess.run([FLAC, "-t", "--silent", tmp], capture_output=True).returncode != 0:
            raise RuntimeError("audio check failed after tagging — left as it was")
        shutil.copystat(path, tmp); os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.remove(tmp)


def file_mix(did, name, artist, year, tracks, src_rel, log=print):
    """Songs of a named mix are in src_rel (Music/CD/Floating songs/<disc>). File each song that has an album under it,
    leave the others floating, and save the virtual CD. Returns the record plus what moved."""
    moved, kept, failed, recs = [], [], [], []
    src = os.path.join(ARCHIVE, src_rel)
    files = {int(f[:2]): f for f in os.listdir(src) if re.match(r"^\d\d - .*\.flac$", f)} if os.path.isdir(src) else {}
    secs = {}
    try:
        c = media.db(ro=True)
        for f in files.values():
            r = c.execute("SELECT duration FROM items WHERE path=?", (os.path.join(src_rel, f),)).fetchone()
            if r and r[0]: secs[f] = r[0]
        c.close()
    except sqlite3.Error: pass
    import archiver as _ar
    for t in sorted(tracks, key=lambda x: int(x["n"])):
        n = int(t["n"]); f = files.get(n)
        title = _clean(t.get("title")) or "Track %02d" % n
        art = _clean(t.get("artist")) or ""
        album, ayear = split_from(t.get("from") or "")
        row = {"n": n, "title": title, "artist": art, "album": album, "year": ayear, "secs": secs.get(f) if f else None, "path": None}
        if not f: recs.append(row); continue
        old_rel = os.path.join(src_rel, f); row["path"] = old_rel
        if album and art:
            import ruleset
            dest_dir = "%s/%s/%s" % (ruleset.folder("cd"), _ar.clean(art), ruleset.album_folder(album, ayear, "", art))
            dest_rel = os.path.join(dest_dir, "%s.flac" % _ar.clean(title, 120))
            if os.path.exists(os.path.join(ARCHIVE, dest_rel)):
                b = dest_rel[:-5]; k = 2
                while os.path.exists(os.path.join(ARCHIVE, "%s (%d).flac" % (b, k))): k += 1
                dest_rel = "%s (%d).flac" % (b, k)
            try:
                _flac_tags(os.path.join(ARCHIVE, old_rel), {"TITLE": title, "ARTIST": art, "ALBUMARTIST": art, "ALBUM": album, "DATE": ayear,
                                                            "COMMENT": "From %s, a mix disc (virtual CD “%s”, track %d)" % (did, name, n)},
                           remove=("TRACKNUMBER", "TRACKTOTAL", "TOTALTRACKS", "COMPILATION", "DISCNUMBER"))
                os.makedirs(os.path.join(ARCHIVE, dest_dir), exist_ok=True)
                os.rename(os.path.join(ARCHIVE, old_rel), os.path.join(ARCHIVE, dest_rel))   # our own archive copy, same drive
                media.audit("moved", source=did, src_abs=os.path.join(ARCHIVE, old_rel), dest_abs=os.path.join(ARCHIVE, dest_rel),
                            reason="mix disc: song filed under its album %s — %s" % (art, album))
                moved.append((old_rel, dest_rel)); row["path"] = dest_rel
            except Exception as e:
                failed.append({"n": n, "error": str(e)[:200]}); log("track %d: %s" % (n, e))
        else:
            kept.append(old_rel)
        recs.append(row)
    rec = {"id": did, "name": name, "artist": artist or "Various Artists", "year": year or "", "kind": "mix",
           "created": (load(did) or {}).get("created") or dt.datetime.now().isoformat(timespec="seconds"),
           "updated": dt.datetime.now().isoformat(timespec="seconds"), "tracks": recs}
    save(rec)
    try: build_links(rec)
    except Exception as e: log("virtual CD links: %s" % e)
    if os.path.isdir(src) and not [x for x in os.listdir(src) if x != ".DS_Store"]:
        try:
            if os.path.exists(os.path.join(src, ".DS_Store")): os.unlink(os.path.join(src, ".DS_Store"))
            os.rmdir(src)                                   # every song went to an album: the empty floating folder goes
        except OSError: pass
    media.audit("virtual-cd-made", id=did, reason="%s · %d songs filed under %d albums, %d floating%s" % (
        name, len(moved), len({os.path.dirname(n) for _, n in moved}), len(kept), ", %d failed" % len(failed) if failed else ""))
    return {"record": rec, "moved": moved, "floating": kept, "failed": failed}

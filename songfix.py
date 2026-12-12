"""Wrong song: fix a song that is already filed but was named wrong (most often a sound match, AcoustID, that picked
the wrong recording).

From any place a song is shown the owner can say "Wrong song…" and then:
  - listen to it again: just this song is fingerprinted, and every other AcoustID candidate is shown with its score
    (the one that was wrong, and any rejected before, are left out);
  - search by name on the free look-ups (Deezer, iTunes, MusicBrainz);
  - type the title, artist and album by hand;
  - or say "Not sure": the song stays where it is, flagged, and shows in Needs you › Songs marked wrong.

Fixing writes the new tags into our own archive copy (the sound is checked unchanged), moves it into its album folder
through the archive's undoable move, points any virtual CD that lists it at the new place, and remembers the
rejected AcoustID match so it is never offered for this song again. Every fix is confirmed in the page, logged in
Decisions (Undo puts the file, its tags, the virtual CD and the flag back) and in the audit log.

Rejections are kept by the song's sound (the checksum of its audio), so they follow it wherever it is filed.
"""
import datetime as dt, json, os, re, subprocess, threading, urllib.parse
import tools

import media, ruleset
from paths import SYSTEM, ARCHIVE

STORE = os.path.join(SYSTEM, "song-fixes.json")    # {"rejected": {audio key: [..]}, "flagged": [{"path": ..}, ..]}
METAFLAC = tools.path("metaflac")
FFPROBE = tools.path("ffprobe")
AUDIO_EXT = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wma")
_lock = threading.RLock()


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _load():
    try:
        with open(STORE) as f: d = json.load(f)
    except (OSError, ValueError): d = {}
    d.setdefault("rejected", {}); d.setdefault("flagged", [])
    return d


def _save(d):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STORE)


def _norm(s): return re.sub(r"[^a-z0-9]+", "", (s or "").lower()) if re.search(r"[A-Za-z0-9]", s or "") else re.sub(r"\s+", "", s or "")


def _clean(x, n=120): return re.sub(r"\s{2,}", " ", re.sub(r'[\x00-\x1f/:\\]', " ", str(x or ""))).strip()[:n]


def check_path(rel):
    """A music file inside the archive, not private. Returns (rel, full)."""
    rel = str(rel or "").strip("/")
    full = os.path.realpath(os.path.join(ARCHIVE, rel))
    music = os.path.realpath(os.path.join(ARCHIVE, ruleset.folder("music"))) + os.sep
    if not full.startswith(music) or not rel.lower().endswith(AUDIO_EXT): raise ValueError("only songs in the music library can be fixed here")
    if ruleset.in_nsfw(rel): raise ValueError("private songs are fixed inside the NSFW tab")
    if not os.path.isfile(full): raise ValueError("that song isn't there any more")
    return rel, full


def audio_key(full):
    import retag
    return retag.audio_md5(full).replace("MD5=", "")


def current(rel):
    """The song's names as the library knows them."""
    c = media.db(ro=True)
    try:
        r = c.execute("SELECT title, artist, album, year, track, duration FROM items WHERE path=?", (rel,)).fetchone()
    finally: c.close()
    keys = ("title", "artist", "album", "year", "track", "duration")
    return dict(zip(keys, r)) if r else {k: None for k in keys}


# ---------------------------------------------------------------- what we remember
def rejected_for(key):
    return _load()["rejected"].get(key) or []


def _is_rejected(cand, rej):
    """A rejection names a recording (by its MusicBrainz id, on any album unless one is given) or a title + artist
    (+ album when known): the same song on its right album is still offered."""
    for r in rej:
        same_album = not r.get("album") or _norm(r["album"]) == _norm(cand.get("album"))
        if r.get("recording") and r["recording"] == cand.get("recording") and same_album: return True
        if r.get("title") and _norm(r["title"]) == _norm(cand.get("title")) and _norm(r.get("artist")) == _norm(cand.get("artist")) and same_album: return True
    return False


def flagged():
    return _load()["flagged"]


def flag_of(rel):
    return next((x for x in flagged() if x.get("path") == rel), None)


def set_flag(rel, entry):
    """entry None takes the flag off. Returns what it was."""
    with _lock:
        d = _load(); was = next((x for x in d["flagged"] if x.get("path") == rel), None)
        d["flagged"] = [x for x in d["flagged"] if x.get("path") != rel] + ([dict(entry, path=rel)] if entry else [])
        _save(d)
    return was


def add_rejected(key, entries):
    with _lock:
        d = _load(); have = d["rejected"].setdefault(key, []); added = []
        for e in entries:
            if not _is_rejected(e, have): have.append(e); added.append(e)
        _save(d)
    return added


def remove_rejected(key, entries):
    with _lock:
        d = _load(); have = d["rejected"].get(key) or []
        drop = {json.dumps(e, sort_keys=True) for e in entries}
        d["rejected"][key] = [e for e in have if json.dumps(e, sort_keys=True) not in drop]
        if not d["rejected"][key]: d["rejected"].pop(key)
        _save(d)


# ---------------------------------------------------------------- listen again
def _releases(rgs):
    """One entry per album (release group) a recording is on: its earliest release; studio albums first."""
    out = []
    for rg in rgs or []:
        rg_artist = ", ".join(a.get("name", "") for a in rg.get("artists", []) or [])
        best = None
        for rel in rg.get("releases", []) or []:
            year = str((rel.get("date") or {}).get("year") or "")
            pos = None
            for med in rel.get("mediums", []) or []:
                for t in med.get("tracks", []) or []: pos = t.get("position")
            if best is None or (year or "9999") < (best["year"] or "9999"):
                best = {"album": rel.get("title") or rg.get("title"), "album_artist": rg_artist, "year": year, "track": pos}
        if best:
            sec = rg.get("secondarytypes") or []
            best["kind"] = (rg.get("type") or "") + (" · " + ", ".join(sec) if sec else "")
            best["_r"] = (0 if rg.get("type") == "Album" and not sec else 1 if not sec else 2, best["year"] or "9999")
            out.append(best)
    out.sort(key=lambda x: x.pop("_r"))
    return out or [{}]


def listen(rel, full):
    """Fingerprint just this song. Every AcoustID candidate, one per recording, best score first; the song's own
    current names (the ones said to be wrong) and anything rejected before are left out."""
    import fingerprint
    key = fingerprint.api_key()
    if not key: return {"state": "no-key"}
    dur, fp = fingerprint.fpcalc(full)
    try: results = fingerprint.acoustid_lookup(key, dur, fp)
    except Exception as e:
        msg = str(e)
        if "client" in msg.lower() or "api key" in msg.lower(): return {"state": "bad-key", "error": msg[:200]}
        raise
    akey = audio_key(full); rej = rejected_for(akey); now = current(rel)
    wrong = {"title": now.get("title") or "", "artist": now.get("artist") or "", "album": now.get("album") or ""}
    seen, out, skipped, wrong_hits = set(), [], 0, []
    for res in results:
        for rec in res.get("recordings", []) or []:
            if not rec.get("title") or rec.get("id") in seen: continue
            seen.add(rec.get("id"))
            base = {"acoustid": res.get("id"), "recording": rec.get("id"), "score": round(res.get("score", 0), 2), "title": rec["title"],
                    "artist": ", ".join(a.get("name", "") for a in rec.get("artists", []) or []), "secs": rec.get("duration")}
            for i, rl in enumerate(_releases(rec.get("releasegroups"))[:6]):
                c = dict(base, **rl, _o=i)
                if not c["artist"]: c["artist"] = c.get("album_artist") or ""
                if wrong["title"] and _is_rejected(c, [wrong]):
                    wrong_hits.append({k: c.get(k) for k in ("acoustid", "recording", "title", "artist", "album")}); skipped += 1; continue
                if _is_rejected(c, rej): skipped += 1; continue
                out.append(c)
    out.sort(key=lambda c: (-c["score"], c.pop("_o")))
    return {"state": "ok", "candidates": out[:25], "skipped": skipped, "wrong": wrong, "wrong_ids": wrong_hits, "seconds": round(dur)}


# ---------------------------------------------------------------- search by name
def search(title, artist="", album=""):
    """Songs by name on the free look-ups, in the owner's look-up order (Deezer, iTunes, MusicBrainz)."""
    import onlinelookup as OL
    title, artist, album = _clean(title), _clean(artist), _clean(album)
    if not (title or artist): raise ValueError("type at least a title or an artist")
    prefs = OL.lookup_prefs(); out = []
    for sid in prefs["name"]:
        if sid in prefs["off"]: continue
        try: out += {"deezer": _deezer, "itunes": _itunes, "musicbrainz": _mb}[sid](title, artist, album)
        except Exception: pass
    seen, uniq = set(), []
    for c in out:
        k = (_norm(c["title"]), _norm(c["artist"]), _norm(c.get("album")))
        if k in seen: continue
        seen.add(k); uniq.append(c)
    return {"results": uniq[:30]}


def _deezer(title, artist, album):
    import onlinelookup as OL
    q = " ".join(x for x in ('track:"%s"' % title if title else "", 'artist:"%s"' % artist if artist else "", 'album:"%s"' % album if album else "") if x)
    res = OL._get("https://api.deezer.com/search/track?" + urllib.parse.urlencode({"q": q, "limit": 10})).get("data", [])
    if not res: res = OL._get("https://api.deezer.com/search/track?" + urllib.parse.urlencode({"q": " ".join([artist, title, album]).strip(), "limit": 10})).get("data", [])
    return [{"source": "Deezer", "title": t.get("title", ""), "artist": (t.get("artist") or {}).get("name", ""), "album": (t.get("album") or {}).get("title", ""),
             "year": "", "track": None, "secs": t.get("duration")} for t in res[:10]]


def _itunes(title, artist, album):
    import onlinelookup as OL
    res = OL._get("https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": " ".join([artist, title, album]).strip(), "entity": "song", "limit": 10})).get("results", [])
    return [{"source": "iTunes", "title": t.get("trackName", ""), "artist": t.get("artistName", ""), "album": t.get("collectionName", ""),
             "year": (t.get("releaseDate") or "")[:4], "track": t.get("trackNumber"), "secs": round((t.get("trackTimeMillis") or 0) / 1000) or None} for t in res[:10]]


def _mb(title, artist, album):
    import onlinelookup as OL
    q = " AND ".join(x for x in ('recording:"%s"' % title.replace('"', "") if title else "", 'artist:"%s"' % artist.replace('"', "") if artist else "",
                                 'release:"%s"' % album.replace('"', "") if album else "") if x)
    recs = OL._get("https://musicbrainz.org/ws/2/recording/?" + urllib.parse.urlencode({"query": q, "limit": 10, "fmt": "json"})).get("recordings", [])
    out = []
    for r in recs[:10]:
        art = "".join(a.get("name", "") + a.get("joinphrase", "") for a in r.get("artist-credit", []) or [])
        rels = sorted(r.get("releases", []) or [], key=lambda x: ((x.get("release-group") or {}).get("primary-type") != "Album" or bool((x.get("release-group") or {}).get("secondary-types")), x.get("date") or "9999"))
        rl = rels[0] if rels else {}
        pos = None
        for m in rl.get("media", []) or []:
            for t in m.get("track", []) or m.get("tracks", []) or []: pos = t.get("number") or t.get("position")
        out.append({"source": "MusicBrainz", "title": r.get("title", ""), "artist": art, "album": rl.get("title", ""), "year": (rl.get("date") or "")[:4],
                    "track": pos, "secs": round((r.get("length") or 0) / 1000) or None, "recording": r.get("id")})
    return out


# ---------------------------------------------------------------- tags
def read_tags(full):
    """Every tag in the file, so Undo can put them back as they were."""
    if full.lower().endswith(".flac"):
        return {"flac": subprocess.run([METAFLAC, "--export-tags-to=-", full], capture_output=True, text=True, timeout=60).stdout}
    p = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format_tags", "-of", "json", full], capture_output=True, text=True, timeout=60)
    try: t = {k.lower(): v for k, v in (json.loads(p.stdout).get("format", {}).get("tags") or {}).items()}
    except ValueError: t = {}
    g = lambda *ks: next((t[k] for k in ks if t.get(k)), "")
    return {"fields": {"Title": g("title"), "Artist": g("artist"), "AlbumArtist": g("album_artist", "albumartist"), "Album": g("album"),
                       "Year": g("date", "year"), "Track": g("track", "tracknumber")}}


def write_tags(full, new):
    """new: Title, Artist, AlbumArtist, Album, Year, Track. A FLAC gets empty ones taken out (an old album or track
    number would be wrong now); other formats can only have values set."""
    if full.lower().endswith(".flac"):
        import vcd
        m = {"Title": "TITLE", "Artist": "ARTIST", "AlbumArtist": "ALBUMARTIST", "Album": "ALBUM", "Year": "DATE", "Track": "TRACKNUMBER"}
        vcd._flac_tags(full, {m[k]: str(v or "") for k, v in new.items() if k in m}, remove=("TRACKTOTAL", "TOTALTRACKS", "DISCNUMBER", "COMPILATION",
                                                                                           "MUSICBRAINZ_TRACKID", "MUSICBRAINZ_ALBUMID"))
        return
    import retag
    retag.write_tags(full, {k: v for k, v in new.items() if v})


def restore_tags(full, saved):
    if "flac" in saved:
        md5 = subprocess.run([METAFLAC, "--show-md5sum", full], capture_output=True, text=True).stdout.strip()
        tf = os.path.join(SYSTEM, "song-fix-undo-tags.txt")
        with open(tf, "w") as f: f.write(saved["flac"] or "")
        try: subprocess.run([METAFLAC, "--remove-all-tags", "--import-tags-from=" + tf, full], capture_output=True, timeout=60, check=True)
        finally: os.unlink(tf)
        if subprocess.run([METAFLAC, "--show-md5sum", full], capture_output=True, text=True).stdout.strip() != md5: raise ValueError("audio check failed")
        return
    import retag
    retag.write_tags(full, {k: v for k, v in (saved.get("fields") or {}).items() if v})


# ---------------------------------------------------------------- where it goes
def dest_for(rel, title, artist, album, year, track, album_artist=""):
    """Music/<shelf>/<Artist>/<album folder by your rules>/<NN - Title>.ext; no album: <Artist>/Unknown album/<Title>.ext."""
    import archiver, tidy
    parts = rel.split("/")
    shelf = parts[1] if len(parts) > 3 else ruleset.folder("cd").split("/")[-1]
    ext = os.path.splitext(rel)[1].lower()
    who = archiver.clean(album_artist or artist)
    if album:
        try: n = int(str(track or "").split("/")[0])
        except ValueError: n = 0
        d = "%s/%s/%s/%s" % (ruleset.folder("music"), shelf, who, ruleset.album_folder(album, year, "", album_artist or artist))
        name = "%s%s" % ("%02d - " % n if n else "", archiver.clean(title, 120))
    else:
        d = "%s/%s/%s/%s" % (ruleset.folder("music"), shelf, who, tidy.LOOSE)
        name = archiver.clean(title, 120)
    new = "%s/%s%s" % (d, name, ext)
    if new == rel: return new
    k = 2
    while os.path.exists(os.path.join(ARCHIVE, new)):
        new = "%s/%s (%d)%s" % (d, name, k, ext); k += 1
    return new


# ---------------------------------------------------------------- virtual CDs that list the song
def vcd_point(old, new, names):
    """Every virtual CD track at `old` now points at `new` with the new names. Returns what they were (for Undo)."""
    import vcd
    was = []
    for did in vcd.all_ids():
        rec = vcd.load(did)
        if not rec: continue
        ch = False
        for t in rec.get("tracks") or []:
            if t.get("path") == old:
                was.append({"id": did, "n": t.get("n"), "track": dict(t)})
                t.update(path=new, **names); ch = True
        if ch:
            rec["updated"] = _now(); vcd.save(rec)
    return was


def vcd_restore(was, now_path):
    import vcd
    for w in was:
        rec = vcd.load(w["id"])
        if not rec: continue
        for i, t in enumerate(rec.get("tracks") or []):
            if t.get("n") == w["n"] and t.get("path") in (now_path, w["track"].get("path")):
                rec["tracks"][i] = w["track"]
        rec["updated"] = _now(); vcd.save(rec)


def vcd_of(rel):
    import vcd
    out = []
    for did in vcd.all_ids():
        rec = vcd.load(did) or {}
        for t in rec.get("tracks") or []:
            if t.get("path") == rel: out.append({"id": did, "name": rec.get("name"), "n": t.get("n")})
    return out

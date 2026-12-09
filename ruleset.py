"""Your ruleset: where new files go, kept as numbered versions you can go back to.

What can change:
  music_album   the album folder's name, from {album} {year} {quality} {artist}: "{year} - {album} {quality}"
                (artist folders stay: <music>/<shelf>/<Artist>/<album folder>)
  folders       the folder each kind of content goes in. Music shelves (one folder under the music folder): cd, analog,
                hires, lossy, recordings, mixes. Under Photos and Videos: home_videos. The top folders (music, photos,
                videos, movies, nsfw, documents) are read from here too, but stay as they are for now (see TOP_LOCKED).
  labels        what each music shelf is called in the app ("My CDs", "My mixes", …)
  photos        folders under Photos/, from {yyyy} {mm} {dd}: "{yyyy}/{yyyy}-{mm}-{dd}"
  videos        folders under Videos/Home/, same tokens
  low_kbps      lossy albums under this average bitrate count as low quality (re-buy candidates)
  not_media     "skip" (left in the source) or "copy" (to Documents/<source>/<its folders>)
  sidecars      cover art, logs and cue sheets travel with their album
  on            lossless / lossy / photos / videos: off = new files of that kind are skipped (nothing already
                archived is touched)

What never changes (guardrails): already-archived and duplicate files aren't copied again, junk is skipped, NSFW stays
in NSFW/. A ruleset only decides where new copies go; renaming what's already in the archive is a separate step you
confirm, and it can be undone.
"""
import copy, datetime as dt, json, os, re, threading

from paths import SYSTEM

PATH = os.path.join(SYSTEM, "config", "ruleset.json")
_lock = threading.Lock()

DEFAULT = {
    "music_album": "{year} - {album} {quality}",
    "photos": "{yyyy}/{yyyy}-{mm}-{dd}",
    "videos": "{yyyy}/{yyyy}-{mm}-{dd}",
    "low_kbps": 192,
    "not_media": "skip",
    "sidecars": True,
    "on": {"lossless": True, "lossy": True, "photos": True, "videos": True},
    "folders": {"music": "Music", "cd": "CD", "analog": "Analog", "hires": "Hi-Res", "lossy": "MP3", "recordings": "Recordings", "mixes": "Mixes",
                "photos": "Photos", "videos": "Videos", "home_videos": "Home", "movies": "Movies", "nsfw": "NSFW", "documents": "Documents"},
    "labels": {"cd": "My CDs", "analog": "My vinyl & tapes", "hires": "Hi-Res & lossless", "lossy": "MP3", "recordings": "My recordings", "mixes": "My mixes"},
}
SHELVES = ("cd", "analog", "hires", "lossy", "recordings", "mixes")          # music shelves, in the order the app lists them
SHELF_ABOUT = {"cd": "your own CD rips", "analog": "your vinyl and tape recordings (Recorder)", "hires": "lossless music that isn't your own rip",
               "lossy": "MP3, AAC and other lossy music", "recordings": "what you record in Studio", "mixes": "your DJ mixes"}
# Top folders: in settings like everything else, but changing them also moves NSFW privacy checks, media-server
# libraries and device syncs, so the editor keeps them as they are until all of those read from here.
TOP_LOCKED = ("music", "photos", "videos", "movies", "nsfw", "documents")
ALBUM_TOKENS = ("album", "year", "quality", "artist")
DATE_TOKENS = ("yyyy", "mm", "dd")
ALBUM_EXAMPLES = ["{year} - {album} {quality}", "{album} ({year}) {quality}", "{album} {quality}", "{year} {album}"]
DATE_EXAMPLES = ["{yyyy}/{yyyy}-{mm}-{dd}", "{yyyy}/{yyyy}-{mm}", "{yyyy}", "{yyyy}/{mm}/{dd}"]


# ---------------------------------------------------------------- storage and versions
def _load():
    try:
        with open(PATH) as f: d = json.load(f)
        if d.get("versions"): return d
    except (OSError, ValueError):
        pass
    return {"active": 1, "versions": [{"v": 1, "at": None, "note": "Default", "rules": copy.deepcopy(DEFAULT)}]}


def _store(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, PATH)


def _merge(r):
    out = copy.deepcopy(DEFAULT)
    for k, v in (r or {}).items():
        if k in ("on", "folders", "labels") and isinstance(v, dict):
            out[k].update({x: (bool(y) if k == "on" else str(y)) for x, y in v.items() if x in out[k]})
        elif k in out: out[k] = v
    return out


_cache = {"mtime": None, "rules": None}


def active():
    """The rules in force now (read often: cached until the file changes)."""
    try: m = os.path.getmtime(PATH)
    except OSError: m = None
    if _cache["rules"] is None or m != _cache["mtime"]:
        d = _load()
        v = next((x for x in d["versions"] if x["v"] == d["active"]), d["versions"][-1])
        _cache.update(mtime=m, rules=_merge(v["rules"]))
    return _cache["rules"]


def state():
    d = _load()
    return {"active": d["active"], "rules": active(),
            "versions": [{"v": x["v"], "at": x.get("at"), "note": x.get("note") or "", "rules": _merge(x["rules"])} for x in d["versions"]]}


def save(rules, note=""):
    """Validate and keep as a new version (the old ones stay). Returns the new version number."""
    r = validate(rules)
    with _lock:
        d = _load()
        cur = next((x for x in d["versions"] if x["v"] == d["active"]), d["versions"][-1])
        if _merge(cur["rules"]) == r: raise ValueError("nothing changed")
        v = max(x["v"] for x in d["versions"]) + 1
        d["versions"].append({"v": v, "at": dt.datetime.now().isoformat(timespec="seconds"), "note": str(note or "")[:120], "rules": r})
        d["active"] = v
        _store(d)
    _cache["rules"] = None
    return v


def use(v):
    """Make an earlier version the one in force (nothing is deleted)."""
    with _lock:
        d = _load()
        if not any(x["v"] == v for x in d["versions"]): raise ValueError("there's no version %s" % v)
        prev = d["active"]; d["active"] = v; _store(d)
    _cache["rules"] = None
    return prev


# ---------------------------------------------------------------- checks
def _tokens(p): return re.findall(r"\{([^{}]*)\}", p)


def validate(rules):
    r = _merge(rules)
    a = str(r["music_album"] or "").strip()
    if "/" in a or "\\" in a: raise ValueError("the album folder is one folder: no / in its pattern")
    bad = [t for t in _tokens(a) if t not in ALBUM_TOKENS]
    if bad: raise ValueError("unknown part {%s}: use {album}, {year}, {quality} or {artist}" % bad[0])
    if "{album}" not in a: raise ValueError("the album folder needs {album} in it")
    if re.search(r'[:*?"<>|]', re.sub(r"\{[^{}]*\}", "", a)): raise ValueError('folder names can\'t contain : * ? " < > |')
    if a.startswith((".", "_")): raise ValueError("an album folder can't start with . or _")
    r["music_album"] = a
    for k in ("photos", "videos"):
        p = str(r[k] or "").strip().strip("/")
        bad = [t for t in _tokens(p) if t not in DATE_TOKENS]
        if bad: raise ValueError("unknown part {%s} in %s: use {yyyy}, {mm} or {dd}" % (bad[0], k))
        segs = p.split("/")
        if "{yyyy}" not in p: raise ValueError("%s folders need {yyyy}" % k)
        if len(segs) > 3 or any(not s.strip() or s.startswith((".", "_")) or s in ("..",) for s in segs):
            raise ValueError("%s: up to three folders, none empty or starting with . or _" % k)
        if re.search(r'[:*?"<>|\\]', re.sub(r"\{[^{}]*\}", "", p)): raise ValueError('folder names can\'t contain : * ? " < > |')
        r[k] = p
    _check_folders(r)
    try: r["low_kbps"] = int(r["low_kbps"])
    except (TypeError, ValueError): raise ValueError("the low-bitrate cut-off is a number of kbps")
    if not 64 <= r["low_kbps"] <= 320: raise ValueError("the low-bitrate cut-off is between 64 and 320 kbps")
    if r["not_media"] not in ("skip", "copy"): raise ValueError("other files are either skipped or copied")
    r["sidecars"] = bool(r["sidecars"])
    return r


_BAD = re.compile(r'[/\\:*?"<>|]')


def _check_folders(r):
    f, lab = r["folders"], r["labels"]
    for k in f:
        v = re.sub(r"\s+", " ", str(f[k] or "")).strip()
        if k in TOP_LOCKED and v != DEFAULT["folders"][k]: raise ValueError("the %s folder can't be renamed yet" % k)
        if not v: raise ValueError("every folder needs a name")
        if _BAD.search(v): raise ValueError('a folder name is one folder: no / and none of : * ? " < > |')
        if v.startswith((".", "_")) or v in ("..",): raise ValueError("a folder name can't start with . or _")
        if len(v) > 60: raise ValueError("folder names are at most 60 characters")
        f[k] = v
    names = [f[k].lower() for k in SHELVES]
    if len(set(names)) != len(names): raise ValueError("two music shelves can't share a folder")
    for k in SHELVES:
        v = re.sub(r"\s+", " ", str(lab.get(k) or "")).strip()[:40]
        if not v: raise ValueError("every shelf needs a name for the app")
        lab[k] = v


# ---------------------------------------------------------------- the layout: where each kind of content lives
def folder(key, rules=None):
    """The folder (archive-relative) for a kind of content: folder("cd") -> "Music/CD", folder("home_videos") -> "Videos/Home",
    folder("photos") -> "Photos"."""
    f = (rules or active())["folders"]
    if key in SHELVES: return "%s/%s" % (f["music"], f[key])
    if key == "home_videos": return "%s/%s" % (f["videos"], f["home_videos"])
    return f[key]


def shelf_names(rules=None):
    """The music shelves' folder names in app order: ["CD", "Analog", "Hi-Res", "MP3", "Recordings", "Mixes"]."""
    f = (rules or active())["folders"]
    return [f[k] for k in SHELVES]


def shelf_key(name, rules=None):
    """"CD" -> "cd": which kind of shelf a folder under the music folder is (also under any earlier ruleset's name)."""
    f = (rules or active())["folders"]
    for k in SHELVES:
        if f[k] == name: return k
    for v in reversed(_load()["versions"]):
        fv = _merge(v["rules"])["folders"]
        for k in SHELVES:
            if fv[k] == name: return k
    return None


def layout(rules=None):
    """Everything the app needs to show and link the layout, for the browser and plugins."""
    r = rules or active()
    return {"music": r["folders"]["music"], "folders": dict(r["folders"]), "top_locked": list(TOP_LOCKED),
            "shelves": [{"key": k, "name": r["folders"][k], "folder": folder(k, r), "label": r["labels"][k], "about": SHELF_ABOUT[k]} for k in SHELVES]}


def in_nsfw(rel):
    """Is this archive path private? Under the NSFW folder at the top, or an NSFW folder deeper down (Videos/…/NSFW/…)."""
    n, rel = active()["folders"]["nsfw"], str(rel or "").strip("/")
    return rel == n or rel.startswith(n + "/") or ("/%s/" % n) in "/" + rel + "/"


def current_path(rel):
    """An archive path written under an earlier ruleset ("Music/Mixes/…" before the shelf was renamed) as it is now."""
    parts = str(rel or "").split("/")
    if len(parts) > 1 and parts[0] == active()["folders"]["music"]:
        k = shelf_key(parts[1])
        if k: parts[1] = active()["folders"][k]
    return "/".join(parts)


def _shelf_moves():
    """Shelf folders still under an earlier name: [{"old": "Music/Discs", "new": "Music/CD", "folder": True}]."""
    from paths import ARCHIVE
    cur = active()["folders"]; base = os.path.join(ARCHIVE, cur["music"]); out = []
    for k in SHELVES:
        olds = []
        for v in _load()["versions"]:
            n = _merge(v["rules"])["folders"][k]
            if n != cur[k] and n not in olds: olds.append(n)
        if DEFAULT["folders"][k] != cur[k] and DEFAULT["folders"][k] not in olds: olds.append(DEFAULT["folders"][k])
        for n in olds:
            if n in shelf_names() or not os.path.isdir(os.path.join(base, n)): continue
            if os.path.exists(os.path.join(base, cur[k])):
                out.append({"old": "%s/%s" % (cur["music"], n), "new": "%s/%s" % (cur["music"], cur[k]), "folder": True,
                            "blocked": "both %s and %s exist: move what's in %s by hand (Find & select) first" % (n, cur[k], n)})
            else:
                out.append({"old": "%s/%s" % (cur["music"], n), "new": "%s/%s" % (cur["music"], cur[k]), "folder": True})
    return out


# ---------------------------------------------------------------- album folder names: write and read
S = {"album": "\x02A\x02", "year": "\x02Y\x02", "quality": "\x02Q\x02", "artist": "\x02R\x02"}


def _tidy(s):
    """After empty parts are dropped: no empty brackets, no doubled or dangling separators."""
    s = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", "", s)
    s = re.sub(r"\s*([-–_,.])(\s*[-–_,.])+\s*", r" \1 ", s)
    s = re.sub(r"^[\s\-–_,.]+|[\s\-–_,.]+$", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


def _fill(pat, vals):
    return _tidy(re.sub(r"\{(\w+)\}", lambda m: vals.get(m.group(1), ""), pat))


def album_folder(album, year="", tag="", artist="", pat=None):
    """The album folder name for this ruleset, e.g. "1999 - Album [FLAC 24-96]" or "Album (1999)"."""
    import archiver
    pat = pat or active()["music_album"]
    vals = {"album": archiver.clean(album or "Unknown"), "year": str(year or "")[:4], "quality": "[%s]" % tag if tag else "",
            "artist": archiver.clean(artist) if artist else ""}
    return archiver.clean(_fill(pat, vals), 150)


def _pat_regexes(pat):
    out = []
    for y in (True, False):
        for q in (True, False):
            vals = {"album": S["album"], "year": S["year"] if y else "", "quality": S["quality"] if q else "", "artist": S["artist"]}
            rx = re.escape(_fill(pat, vals))
            rx = rx.replace(re.escape(S["album"]), r"(?P<album>.+?)").replace(re.escape(S["year"]), r"(?P<year>\d{4})") \
                   .replace(re.escape(S["quality"]), r"\[(?P<tag>[^\]]+)\]").replace(re.escape(S["artist"]), r"(?P<artist>.+?)")
            out.append(re.compile("^%s$" % rx))
    return out


_rx_cache = {}


def parse_album_folder(name, pat=None):
    """(year, album, tag) from an album folder name. Tries the ruleset's pattern first, then every earlier shape
    ("1999 - Album [tag]", "Album (1999)"), so folders named under an older ruleset still read right."""
    pats = [pat] if pat else []
    try:
        d = _load()
        pats += [active()["music_album"]] + [x["rules"].get("music_album") for x in reversed(d["versions"])]
    except Exception:
        pass
    pats.append(DEFAULT["music_album"])
    pats = list(dict.fromkeys(x for x in pats if x))
    for p in pats:
        if p not in _rx_cache: _rx_cache[p] = _pat_regexes(p)
    # first every shape that has a year in it, then the year heuristics, and only then "the whole name is the album"
    for with_year in (True, False):
        for p in pats:
            for rx in _rx_cache[p][:2] if with_year else _rx_cache[p][2:]:
                m = rx.match(name)
                if m and m.groupdict().get("album"):
                    g = m.groupdict()
                    return g.get("year") or "", g["album"].strip(), g.get("tag") or ""
        if with_year:
            r = _heuristic(name)
            if r[0]: return r
    return _heuristic(name)


def _heuristic(name):
    tag = ""; t = re.search(r"\s\[([^\]]+)\]$", name)
    if t: tag, name = t.group(1), name[:t.start()]
    m = re.match(r"^(\d{4}) - (.+)$", name)
    if m: return m.group(1), m.group(2), tag
    m = re.match(r"^(.+?) \((\d{4})\)$", name)
    if m: return m.group(2), m.group(1), tag
    return "", name, tag


def date_folder(kind, d, pat=None):
    pat = pat or active()["photos" if kind == "image" else "videos"]
    return re.sub(r"\{(\w+)\}", lambda m: {"yyyy": "%04d" % d.year, "mm": "%02d" % d.month, "dd": "%02d" % d.day}.get(m.group(1), ""), pat)


# ---------------------------------------------------------------- what a change would do (nothing is written)
def preview(new_rules, limit=12):
    """Compare a proposed ruleset with the one in force: which archive folders would be named differently, which
    albums change low-bitrate status, and what new copies would do differently."""
    import sqlite3
    from paths import ARCHIVE
    new, cur = validate(new_rules), active()
    out = {"albums": {"n": 0, "samples": []}, "photos": {"n": 0, "samples": []}, "videos": {"n": 0, "samples": []},
           "low": {"to_low": 0, "from_low": 0}, "notes": []}
    out["shelves"] = {"n": 0, "samples": []}
    for k in SHELVES:
        if new["folders"][k] != cur["folders"][k] and os.path.isdir(os.path.join(ARCHIVE, folder(k, cur))):
            out["shelves"]["n"] += 1
            out["shelves"]["samples"].append({"from": folder(k, cur), "to": folder(k, new)})
        if new["labels"][k] != cur["labels"][k]: out["notes"].append("“%s” will be called “%s” in the app." % (cur["labels"][k], new["labels"][k]))
    if new["music_album"] != cur["music_album"]:
        for shelf in shelf_names(cur):
            base = os.path.join(ARCHIVE, cur["folders"]["music"], shelf)
            if not os.path.isdir(base): continue
            for artist in sorted(os.listdir(base)):
                ap = os.path.join(base, artist)
                if artist.startswith((".", "_")) or not os.path.isdir(ap): continue
                for alb in sorted(os.listdir(ap)):
                    if alb.startswith(".") or alb in ("Unknown album", "Floating songs") or not os.path.isdir(os.path.join(ap, alb)) or re.match(r"^(CD|DVD|BD)-\d", alb): continue
                    y, a, t = parse_album_folder(alb, cur["music_album"])
                    to = album_folder(a, y, t, artist, new["music_album"])
                    if to != alb:
                        out["albums"]["n"] += 1
                        if len(out["albums"]["samples"]) < limit:
                            m0 = cur["folders"]["music"]
                            out["albums"]["samples"].append({"from": "%s/%s/%s/%s" % (m0, shelf, artist, alb), "to": "%s/%s/%s/%s" % (m0, shelf, artist, to)})
    for key in ("photos", "videos"):
        if new[key] == cur[key]: continue
        mv = _date_moves(key, new[key])
        out[key]["n"] = len(mv)
        folders = {}
        for m in mv: folders.setdefault((os.path.dirname(m["old"]), os.path.dirname(m["new"])), 0); folders[(os.path.dirname(m["old"]), os.path.dirname(m["new"]))] += 1
        out[key]["samples"] = [{"from": "%s (%d)" % (f, n), "to": t} for (f, t), n in list(folders.items())[:limit]]
    if new["low_kbps"] != cur["low_kbps"]:
        try:
            c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "catalog.db"), uri=True, timeout=10)
            for (k,) in c.execute("SELECT kbps_avg FROM albums WHERE tier IN ('good','ok','low') AND kbps_avg IS NOT NULL"):
                a, b = k < cur["low_kbps"], k < new["low_kbps"]
                if b and not a: out["low"]["to_low"] += 1
                if a and not b: out["low"]["from_low"] += 1
            c.close()
        except sqlite3.Error:
            pass
    for k, label in (("lossless", "lossless music"), ("lossy", "MP3 and other lossy music"), ("photos", "photos"), ("videos", "home videos")):
        if new["on"][k] != cur["on"][k]:
            out["notes"].append("New %s will be %s. Nothing already archived is touched." % (label, "copied again" if new["on"][k] else "left in the source (skipped)"))
    if new["not_media"] != cur["not_media"]:
        out["notes"].append("Documents and other files will be %s." % ("copied to Documents/<source>/…" if new["not_media"] == "copy" else "left in the source"))
    if new["sidecars"] != cur["sidecars"]:
        out["notes"].append("Album covers, logs and cue sheets will %s." % ("go with their album" if new["sidecars"] else "be left in the source"))
    return out


def renames(kind, limit=None):
    """Archive folders not named the way the ruleset in force says: [{"old", "new", "folder": True}] (music: album
    folders; photos/videos: date folders whose files move to the new date folder)."""
    from paths import ARCHIVE
    r = active(); moves = []
    if kind == "shelves":
        moves = [m for m in _shelf_moves() if not m.get("blocked")]
    elif kind == "music":
        m0 = r["folders"]["music"]
        for shelf in shelf_names(r):
            base = os.path.join(ARCHIVE, m0, shelf)
            if not os.path.isdir(base): continue
            for artist in sorted(os.listdir(base)):
                ap = os.path.join(base, artist)
                if artist.startswith((".", "_")) or not os.path.isdir(ap): continue
                for alb in sorted(os.listdir(ap)):
                    if alb.startswith(".") or alb in ("Unknown album", "Floating songs") or not os.path.isdir(os.path.join(ap, alb)) or re.match(r"^(CD|DVD|BD)-\d", alb): continue
                    y, a, t = parse_album_folder(alb)
                    to = album_folder(a, y, t, artist)
                    if to != alb: moves.append({"old": "%s/%s/%s/%s" % (m0, shelf, artist, alb), "new": "%s/%s/%s/%s" % (m0, shelf, artist, to), "folder": True})
    else:
        moves = _date_moves(kind, r[kind])
    return moves[:limit] if limit else moves


def _date_moves(kind, pat):
    """Photos or home videos whose date folder would change under pattern `pat`. Each file's date comes from the
    search index (its capture date), falling back to the folder it's in. Folders you named yourself (not made by any
    ruleset version) are left alone."""
    import media
    from paths import ARCHIVE
    top = folder("photos") if kind == "photos" else folder("home_videos")
    prev = list(dict.fromkeys([x["rules"].get(kind) for x in _load()["versions"]] + [DEFAULT[kind]]))
    try:
        c = media.db(ro=True)
        dates = {p: d for p, d in c.execute("SELECT path, date FROM items WHERE path LIKE ?", (top + "/%",))}
        c.close()
    except Exception:
        dates = {}
    moves, base = [], os.path.join(ARCHIVE, top)
    for dp, dns, fns in os.walk(base):
        dns[:] = [x for x in dns if not x.startswith(".")]
        rel = os.path.relpath(dp, base)
        if rel == ".": continue
        m = re.search(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$", rel)
        if not m: continue
        try: fd = dt.date(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1))
        except ValueError: continue
        made = [p for p in prev if p and rel == date_folder("image", fd, p)]
        if not made: continue
        for f in sorted(fns):
            if f.startswith("."): continue
            old = "%s/%s/%s" % (top, rel, f)
            d, know_m, know_d = fd, bool(m.group(2)), bool(m.group(3))
            try:
                x = dates.get(old) or ""
                if re.match(r"\d{4}-\d{2}-\d{2}", x):
                    xd = dt.date(int(x[:4]), int(x[5:7]), int(x[8:10]))
                    if date_folder("image", xd, made[0]) == rel: d, know_m, know_d = xd, True, True   # the index agrees with the folder
            except ValueError:
                pass
            if ("{dd}" in pat and not know_d) or ("{mm}" in pat and not know_m): continue   # never make up a day or month
            to = date_folder("image", d, pat)
            if to != rel: moves.append({"old": old, "new": "%s/%s/%s" % (top, to, f), "folder": False})
    return moves

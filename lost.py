"""Lost & damaged discs: albums you own but can't rip (cracked, scratched, missing), and how to get them back.

For every track listed from the sleeve or disc label, in this order:
  1. Already in the archive?  (another album or compilation often has the same song)
  2. On your subscription?    Apple Music, via Apple's free iTunes Search API ("isStreamable")
  3. Where to buy it          iTunes price from the same look-up, plus search links for other stores
Only track/artist/album text is sent to Apple. Nothing is bought, downloaded or changed here;
records live in _system/lost.json (removed ones are kept under "removed").
"""
import datetime as dt, json, os, re, sqlite3, threading, time, unicodedata, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import SYSTEM, ARCHIVE  # noqa: E402
STORE = os.path.join(SYSTEM, "lost.json")
IDX = os.path.join(SYSTEM, "index.db")
UA = "Arkstead/1.0 ( personal media archive )"
_lock = threading.Lock()
jobs = {}            # disc id -> {"state","done","total","started"}


def _load():
    try:
        with open(STORE) as f: return json.load(f)
    except Exception:
        return {"discs": [], "removed": [], "settings": {"subscriptions": ["apple-music"], "country": "US"}}


def _save(d):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STORE)


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)                  # drop "(Remastered)", "[TV size]"
    s = re.sub(r"\b(feat|ft)\b.*", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _secs(v):
    if v in (None, ""): return None
    if isinstance(v, (int, float)): return float(v)
    m = re.match(r"^\s*(\d+)[:.](\d\d)\s*$", str(v))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def parse_tracks(text, default_artist=""):
    """Paste-friendly: one track per line, e.g. '01 Siam Shade - 1/3 pure heart emotion', 'Sunset 4:54 (While the Eagle Sleeps)'."""
    out = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line: continue
        m = re.match(r"^(\d{1,2})[.)\s-]+(.*)$", line)
        n = int(m.group(1)) if m else len(out) + 1
        rest = m.group(2) if m else line
        album = None
        am = re.search(r"\((?:from (?:the album )?)?([^)]+)\)\s*$", rest, re.I)
        if am: album, rest = am.group(1).strip(), rest[:am.start()].strip()
        secs = None
        tm = re.search(r"[\s—–-]+(\d{1,2}[:.]\d\d)\s*$", rest)
        if tm: secs, rest = _secs(tm.group(1)), rest[:tm.start()].strip()
        artist, title = default_artist, rest
        sm = re.match(r"^(.+?)\s+[—–-]\s+(.+)$", rest)
        if sm: artist, title = sm.group(1).strip(), sm.group(2).strip()
        out.append({"n": n, "artist": artist, "title": title, "from_album": album, "secs": secs})
    return out


# ---------- archive ----------
def in_archive(track):
    """Archive files with the same song title (and artist, when known). Best quality first."""
    if not os.path.exists(IDX): return []
    t = norm(track.get("title"))
    if len(t) < 2: return []
    a = norm(track.get("artist"))
    c = sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    first = t.split()[0]
    rows = c.execute("SELECT path, artist, album, title, quality, duration, nsfw FROM items WHERE type='music' AND lower(title) LIKE ?",
                     ("%" + first + "%",)).fetchall()
    c.close()
    rank = {"hires": 0, "lossless": 1, "good": 2, "ok": 3, "low": 4}
    hits = []
    for r in rows:
        if r["nsfw"]: continue
        if norm(r["title"]) != t: continue
        ra = norm(r["artist"])
        if a and ra and a not in ra and ra not in a: continue
        hits.append({"path": r["path"], "artist": r["artist"], "album": r["album"], "title": r["title"],
                     "quality": r["quality"], "duration": r["duration"]})
    hits.sort(key=lambda h: rank.get(h["quality"] or "", 9))
    return hits[:5]


def _alb(n):
    """Album name without store suffixes: 'gypsy flame single' -> 'gypsy flame'."""
    return re.sub(r"(\s+(single|ep|deluxe|edition|expanded|remastered|version|anniversary|bonus|track))+$", "", n or "").strip()


# ---------- Apple (iTunes Search API: free, no key, ~20 requests/minute) ----------
_last = [0.0]


def _itunes(params):
    wait = 3.2 - (time.time() - _last[0])
    if wait > 0: time.sleep(wait)
    _last[0] = time.time()
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(params)
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode()).get("results", [])
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 503) and i < 2: time.sleep(20 * (i + 1)); continue
            raise
    return []


def apple(track, country="US"):
    """Best store match for one track: availability on Apple Music + iTunes price."""
    t = norm(track.get("title")); a = norm(track.get("artist"))
    terms = [" ".join(x for x in (track.get("artist"), track.get("title")) if x)]
    if track.get("from_album"): terms.append("%s %s" % (track.get("title"), track["from_album"]))
    if not a: terms.append(track.get("title") or "")
    best = None
    for term in terms:
        if not term.strip(): continue
        for r in _itunes({"term": term, "entity": "song", "limit": 15, "country": country}):
            rt, ra = norm(r.get("trackName")), norm(r.get("artistName"))
            if not rt or (rt != t and not rt.startswith(t + " ") and not t.startswith(rt + " ")): continue
            score = (0 if rt == t else 1)
            if a: score += 0 if (a in ra or ra in a) else 5
            na, nc = norm(track.get("from_album")), norm(r.get("collectionName"))
            na2, nc2 = _alb(na), _alb(nc)
            album_ok = bool(na2 and nc2 and (na2 == nc2 or (len(nc2) >= 6 and na2.startswith(nc2 + " "))))
            ts = _secs(track.get("secs"))
            len_ok = bool(ts and r.get("trackTimeMillis") and abs(r["trackTimeMillis"] / 1000 - ts) <= 10)
            if not a and not (album_ok if na else len_ok):
                continue            # no artist printed: a same-titled song counts only if its album (or, with no album, its length) agrees
            far = bool(ts and r.get("trackTimeMillis") and abs(r["trackTimeMillis"] / 1000 - ts) > 20)
            if not a and far: score += 1.5      # right album, but a much longer/shorter take: offered as "check it", not counted
            if album_ok: score -= 1
            if ts and r.get("trackTimeMillis"): score += min(3, abs(r["trackTimeMillis"] / 1000 - ts) / 10)
            if best is None or score < best[0]:
                best = (score, r)
        if best and best[0] <= 1: break
    if not best or best[0] >= 5: return None
    r = best[1]
    return {"artist": r.get("artistName"), "title": r.get("trackName"), "album": r.get("collectionName"),
            "streamable": bool(r.get("isStreamable")), "price": r.get("trackPrice"), "currency": r.get("currency"),
            "album_price": r.get("collectionPrice"), "url": (r.get("trackViewUrl") or "").split("&uo=")[0],
            "secs": (r.get("trackTimeMillis") or 0) / 1000 or None, "explicit": r.get("trackExplicitness") == "explicit",
            "match": "exact" if best[0] <= 1 else "close"}     # "close" = shown as a possible match for you to check


MARKS = ("have", "bought", "streaming", "skip")       # owner's decisions; they always win
RECOVERED = ("in-archive", "have", "bought", "streaming")   # counts toward "recovered"


def status_of(res, subs):
    if res.get("mark") in MARKS: return res["mark"]
    if res.get("archive"): return "in-archive"
    ap = res.get("apple")
    if ap and ap.get("match") == "close": return "check"
    if ap and ap.get("store"): return "abroad"          # only in another country's store (e.g. Japan); your home subscription can't play it
    if ap and ap.get("streamable") and "apple-music" in subs: return "subscription"
    if ap: return "buy"
    return "not-found" if res.get("checked") else "unchecked"


def summary(disc, subs):
    st = {}
    for t in disc["tracks"]:
        s = status_of(disc.get("results", {}).get(str(t["n"]), {}), subs)
        st[s] = st.get(s, 0) + 1
    return st


# ---------- records ----------
def status():
    d = _load()
    subs = d.get("settings", {}).get("subscriptions", [])
    discs = []
    for x in d["discs"]:
        x = dict(x)
        x["summary"] = summary(x, subs)
        x["job"] = jobs.get(x["id"])
        for t in x["tracks"]:
            r = x.get("results", {}).get(str(t["n"]), {})
            t["status"] = status_of(r, subs)
        n = len(x["tracks"]) or 1
        x["recovered"] = sum(x["summary"].get(k, 0) for k in RECOVERED)
        x["resolved"] = x["recovered"] + x["summary"].get("skip", 0)
        x["pct"] = round(100 * x["recovered"] / n)
        vv = virtual(x, subs)
        x["vcd"] = {"sources": vv["sources"], "local_pct": vv["local_pct"], "folder": vv["folder"],
                    "built": (x.get("virtual") or {}).get("built"), "playlist": (x.get("virtual") or {}).get("playlist")}
        discs.append(x)
    return {"discs": discs, "settings": d.get("settings", {}), "removed": len(d.get("removed", []))}


def upsert(body):
    with _lock:
        d = _load()
        tracks = body.get("tracks")
        if isinstance(tracks, str):
            tracks = parse_tracks(tracks, (body.get("artist") or "") if body.get("artist") not in ("Various Artists", "Various") else "")
        tracks = [{"n": int(t.get("n") or i + 1), "artist": str(t.get("artist") or "")[:200], "title": str(t.get("title") or "")[:200],
                   "from_album": (str(t["from_album"])[:200] if t.get("from_album") else None), "secs": _secs(t.get("secs"))}
                  for i, t in enumerate(tracks or []) if str(t.get("title") or "").strip()]
        if not tracks: raise ValueError("add at least one track")
        title = str(body.get("title") or "").strip()[:200]
        if not title: raise ValueError("give the album a title")
        did = body.get("id")
        cur = next((x for x in d["discs"] if x["id"] == did), None) if did else None
        if not cur:
            nums = [int(x["id"].split("-")[1]) for x in d["discs"] + d.get("removed", []) if re.match(r"^LOST-\d+$", x["id"])]
            cur = {"id": "LOST-%04d" % (max(nums, default=0) + 1), "added": dt.datetime.now().isoformat(timespec="seconds"), "results": {}}
            d["discs"].append(cur)
        old = {str(t["n"]): t for t in cur.get("tracks", [])}
        for t in tracks:                                     # an edited track is looked up again
            o = old.get(str(t["n"]))
            if o and (o["title"], o["artist"]) != (t["title"], t["artist"]):
                cur.get("results", {}).pop(str(t["n"]), None)
        cur.update(title=title, artist=str(body.get("artist") or "Various Artists").strip()[:200],
                   year=re.sub(r"\D", "", str(body.get("year") or ""))[:4] or None,
                   label=str(body.get("label") or "").strip()[:120] or None,
                   catalog=str(body.get("catalog") or "").strip()[:60] or None,
                   condition=body.get("condition") if body.get("condition") in ("cracked", "scratched", "lost", "unreadable") else "cracked",
                   notes=str(body.get("notes") or "").strip()[:1000] or None, tracks=tracks)
        _save(d)
        return cur


def remove(did):
    with _lock:
        d = _load()
        cur = next((x for x in d["discs"] if x["id"] == did), None)
        if not cur: raise ValueError("unknown record")
        d["discs"].remove(cur)
        cur["removed"] = dt.datetime.now().isoformat(timespec="seconds")
        d.setdefault("removed", []).append(cur)                # kept, never deleted
        _save(d)


def mark(did, n, value):
    with _lock:
        d = _load()
        cur = next((x for x in d["discs"] if x["id"] == did), None)
        if not cur: raise ValueError("unknown record")
        r = cur.setdefault("results", {}).setdefault(str(n), {})
        if value in MARKS: r["mark"] = value
        elif value == "confirm" and r.get("apple"):           # owner says the close match is the right song
            r["apple"]["match"] = "exact"; r["confirmed"] = True
        elif value == "reject" and r.get("apple"):            # wrong song: forget it (kept aside to undo)
            r["rejected"] = r.pop("apple")
        else:                                                 # undo
            r.pop("mark", None)
            if r.get("rejected") and not r.get("apple"): r["apple"] = r.pop("rejected")
        _save(d)


def mark_all(did, status, value):
    """Apply one decision to every track currently in `status` (e.g. all 'subscription' -> 'streaming')."""
    if value not in MARKS: raise ValueError("unknown mark")
    with _lock:
        d = _load()
        subs = d.get("settings", {}).get("subscriptions", [])
        cur = next((x for x in d["discs"] if x["id"] == did), None)
        if not cur: raise ValueError("unknown record")
        n = 0
        for t in cur["tracks"]:
            r = cur.setdefault("results", {}).setdefault(str(t["n"]), {})
            if status_of(r, subs) == status:
                r["mark"] = value; n += 1
        _save(d)
    return n


def rescan(did=None):
    """After importing purchases: look for every track in the archive again (local only, no network)."""
    found = 0
    with _lock:
        d = _load()
        for cur in d["discs"]:
            if did and cur["id"] != did: continue
            for t in cur["tracks"]:
                r = cur.setdefault("results", {}).setdefault(str(t["n"]), {})
                was = bool(r.get("archive"))
                r["archive"] = in_archive(t)
                if r["archive"] and not was: found += 1
        _save(d)
    return found


def check(did, only_missing=False):
    """Background look-up for one record. Progress in jobs[did]."""
    if jobs.get(did, {}).get("state") == "running": return jobs[did]
    d = _load()
    cur = next((x for x in d["discs"] if x["id"] == did), None)
    if not cur: raise ValueError("unknown record")
    country = d.get("settings", {}).get("country", "US")
    abroad = (d.get("settings", {}).get("fallback_country", "JP") or "").upper()
    if abroad == country.upper(): abroad = ""
    todo = [t for t in cur["tracks"] if not (only_missing and cur.get("results", {}).get(str(t["n"]), {}).get("checked"))]
    jobs[did] = {"state": "running", "done": 0, "total": len(todo), "started": time.time()}

    def work():
        for t in todo:
            res = {"archive": in_archive(t), "checked": dt.datetime.now().isoformat(timespec="seconds")}
            try:
                res["apple"] = apple(t, country)
                if not res["apple"] and abroad:                 # not in your store: try the fallback store (J-pop is often Japan-only)
                    res["apple"] = apple(t, abroad)
                    if res["apple"]: res["apple"].update(store=abroad, match="close")   # always yours to confirm: other stores often carry only re-recordings or live takes
            except Exception as e: res["error"] = str(e)[:200]
            with _lock:
                dd = _load()
                cc = next((x for x in dd["discs"] if x["id"] == did), None)
                if not cc: break
                old = cc.setdefault("results", {}).get(str(t["n"]), {})
                if old.get("mark"): res["mark"] = old["mark"]
                if old.get("rejected") and res.get("apple") and res["apple"].get("url") == old["rejected"].get("url"):
                    res["rejected"] = res.pop("apple")          # still the song the owner said was wrong
                elif old.get("confirmed") and res.get("apple") and res["apple"].get("url") == (old.get("apple") or {}).get("url"):
                    res["apple"]["match"] = "exact"; res["confirmed"] = True
                cc["results"][str(t["n"])] = res
                cc["checked"] = res["checked"]
                _save(dd)
            jobs[did]["done"] += 1
        jobs[did]["state"] = "done"
    threading.Thread(target=work, daemon=True).start()
    return jobs[did]


# ---------- Virtual CD: a lost disc rebuilt from wherever its tracks now live ----------
VIRTUAL_ROOT = os.path.join(os.path.dirname(ARCHIVE), "Views", "Virtual CDs")   # <drive>/Views/Virtual CDs
OURS = ("Virtual CD.m3u8", "virtual-cd.json", "READ ME - virtual CD.txt")


def _clean(s, n=90):
    return re.sub(r'[\x00-\x1f/:\\]', " ", str(s or "")).strip()[:n] or "untitled"


def virtual_folder(disc):
    return os.path.join(VIRTUAL_ROOT, "%s - %s [%s]" % (_clean(disc.get("artist") or "Various Artists", 60), _clean(disc.get("title")), disc["id"]))


def virtual(disc, subs=None):
    """Per-track source list for one lost disc (from status()): where each track comes from now."""
    rows = []
    for t in disc["tracks"]:
        r = disc.get("results", {}).get(str(t["n"]), {})
        st = t.get("status") or status_of(r, subs or [])
        arc = (r.get("archive") or [None])[0]
        ap = r.get("apple") or {}
        if arc:
            src = {"kind": "archive", "path": arc["path"], "quality": arc.get("quality"), "album": arc.get("album")}
        elif st in ("streaming", "subscription"):
            src = {"kind": "apple-music", "url": ap.get("url"), "accepted": st == "streaming"}
        elif st in ("bought", "have"):
            src = {"kind": st, "note": "not found in the archive yet — import it, then Rescan archive"}
        elif st == "skip":
            src = {"kind": "skipped"}
        else:
            src = {"kind": "missing", "url": ap.get("url")}
        rows.append({"n": t["n"], "title": t["title"], "artist": t.get("artist") or ap.get("artist") or disc.get("artist") or "",
                     "status": st, "source": src})
    n = len(rows) or 1
    kinds = {}
    for x in rows: kinds[x["source"]["kind"]] = kinds.get(x["source"]["kind"], 0) + 1
    local = kinds.get("archive", 0)
    return {"id": disc["id"], "title": disc.get("title"), "artist": disc.get("artist"), "tracks": rows, "sources": kinds,
            "pct": round(100 * sum(1 for x in rows if x["status"] in RECOVERED) / n),
            "local_pct": round(100 * local / n), "folder": virtual_folder(disc),
            "built": disc.get("virtual", {}).get("built"), "playlist": disc.get("virtual", {}).get("playlist")}


def build_virtual(did):
    """Lay the virtual CD out as a folder of links (outside the archive, next to the other Views):
    one numbered link per track that is in the archive, plus a playlist and a manifest naming every track's source.
    Only links and our three files are ever replaced; anything else found there is left alone."""
    st = status()
    disc = next((x for x in st["discs"] if x["id"] == did), None)
    if not disc: raise ValueError("unknown record")
    v = virtual(disc, st["settings"].get("subscriptions", []))
    folder = v["folder"]
    os.makedirs(folder, exist_ok=True)
    for fn in os.listdir(folder):                 # clear old links (never real files other than ours)
        full = os.path.join(folder, fn)
        if os.path.islink(full): os.unlink(full)
    m3u = ["#EXTM3U", "#PLAYLIST:%s (virtual CD %s)" % (disc.get("title"), did)]
    readme = ["Virtual CD for %s — %s (%s)" % (disc.get("artist") or "Various Artists", disc.get("title"), did),
              "Condition of the original disc: %s" % disc.get("condition"),
              "Rebuilt: %d%% · tracks in the archive: %d%%" % (v["pct"], v["local_pct"]), "",
              "These are links into the archive; nothing here is a copy. Made by Arkstead.", ""]
    for x in v["tracks"]:
        s = x["source"]; line = "%02d  %s — %s  ·  " % (x["n"], x["artist"], x["title"])
        if s["kind"] == "archive":
            ext = os.path.splitext(s["path"])[1]
            name = "%02d - %s%s" % (x["n"], _clean(x["title"], 80), ext)
            os.symlink(os.path.join(ARCHIVE, s["path"]), os.path.join(folder, name))
            m3u += ["#EXTINF:-1,%s - %s" % (x["artist"], x["title"]), name]
            line += "archive (%s): %s" % (s.get("quality") or "?", s["path"])
        elif s["kind"] == "apple-music":
            m3u += ["#EXTINF:-1,%s - %s" % (x["artist"], x["title"]), "# on Apple Music: %s" % (s.get("url") or "")]
            line += "Apple Music%s: %s" % ("" if s.get("accepted") else " (not accepted yet)", s.get("url") or "")
        else:
            m3u += ["# missing: %s - %s" % (x["artist"], x["title"])]
            line += {"bought": "bought — import it", "have": "you have it — not found in the archive", "skipped": "skipped"}.get(s["kind"], "still missing")
        readme.append(line)
    for fn, body in (("Virtual CD.m3u8", "\n".join(m3u) + "\n"), ("READ ME - virtual CD.txt", "\n".join(readme) + "\n"),
                     ("virtual-cd.json", json.dumps(v, indent=1))):
        p = os.path.join(folder, fn)
        if os.path.lexists(p) and (os.path.islink(p) or not os.path.isfile(p)): continue
        with open(p, "w") as f: f.write(body)
    with _lock:
        d = _load()
        cur = next(x for x in d["discs"] if x["id"] == did)
        cur.setdefault("virtual", {})["built"] = dt.datetime.now().isoformat(timespec="seconds")
        cur["virtual"]["folder"] = folder
        _save(d)
    return dict(v, built=True, links=sum(1 for x in v["tracks"] if x["source"]["kind"] == "archive"))


APPLE_SCRIPT = r'''
on run argv
  set plName to item 1 of argv
  set plDesc to item 2 of argv
  set out to {}
  tell application "Music"
    if not (exists user playlist plName) then
      make new user playlist with properties {name:plName, description:plDesc}
    end if
    set p to user playlist plName
    try
      set description of p to plDesc
    end try
    -- rebuild in disc order: this removes tracks from THIS playlist only, never from the library
    delete every track of p
    set i to 3
    repeat while i < (count of argv)
      set tName to item i of argv
      set tArtist to item (i + 1) of argv
      set hits to {}
      -- only a song by the same artist: a near name alone ("Believe") finds other people's songs
      try
        if tArtist is "" then
          set hits to (every track of library playlist 1 whose name is tName)
        else
          set hits to (every track of library playlist 1 whose name is tName and artist contains tArtist)
          if hits is {} then set hits to (every track of library playlist 1 whose name starts with tName and artist contains tArtist)
          if hits is {} then set hits to (every track of library playlist 1 whose name is tName and album artist contains tArtist)
        end if
      end try
      if hits is {} then
        set end of out to "0"
      else
        duplicate (item 1 of hits) to p
        set end of out to "1"
      end if
      set i to i + 2
    end repeat
  end tell
  set AppleScript's text item delimiters to ","
  return out as text
end run
'''


def open_in_music(url):
    """Show one Apple Music song in the Music app (its own page there has the + / Add to Library button)."""
    if not re.match(r"^https://(music|itunes)\.apple\.com/[\w\-./%?=&]+$", url or ""): raise ValueError("not an Apple Music link")
    import subprocess
    subprocess.run(["open", "music://" + url.split("://", 1)[1]], check=True, timeout=20)
    return {"ok": True}


def apple_playlist(did):
    """Make (or refresh) a Music.app playlist 'Arkstead · <title> [LOST-…]' with the disc's tracks in order.
    Music can only add songs that are in your library: streaming tracks you haven't added yet are listed back."""
    import subprocess
    st = status()
    disc = next((x for x in st["discs"] if x["id"] == did), None)
    if not disc: raise ValueError("unknown record")
    v = virtual(disc, st["settings"].get("subscriptions", []))
    want = [x for x in v["tracks"] if x["status"] in ("streaming", "subscription", "bought", "have", "in-archive")]
    name = "Arkstead · %s [%s]" % (_clean(disc.get("title"), 70), did)
    desc = "Virtual CD rebuilt by Arkstead for a %s disc: %s — %s. %d of %d tracks." % (
        disc.get("condition"), disc.get("artist") or "Various Artists", disc.get("title"), len(want), len(v["tracks"]))
    args = [name, desc]
    for x in want: args += [x["title"], x["artist"] if x["artist"] and x["artist"].lower() != "various artists" else ""]
    r = subprocess.run(["osascript", "-e", APPLE_SCRIPT] + args, capture_output=True, text=True, timeout=240)
    if r.returncode:
        err = (r.stderr or r.stdout).strip()
        if "-1743" in err or "not allowed" in err.lower():
            raise ValueError("macOS hasn't allowed Arkstead to control the Music app yet. Approve the prompt, or turn it on in "
                             "System Settings > Privacy & Security > Automation, then try again.")
        raise ValueError("Music app: " + err[-300:])
    flags = (r.stdout.strip().split(",") if r.stdout.strip() else [])
    added = [x for x, f in zip(want, flags) if f == "1"]
    missing = [{"n": x["n"], "title": x["title"], "artist": x["artist"], "url": x["source"].get("url")} for x, f in zip(want, flags) if f != "1"]
    with _lock:
        d = _load()
        cur = next(x for x in d["discs"] if x["id"] == did)
        cur.setdefault("virtual", {})["playlist"] = {"name": name, "synced": dt.datetime.now().isoformat(timespec="seconds"),
                                                      "added": len(added), "missing": missing}
        _save(d)
    return {"name": name, "added": len(added), "wanted": len(want), "missing": missing}


# ---------- streaming-only songs a view would want ----------
STREAM_ONLY = ("streaming", "subscription")     # accepted on a subscription, or playable there but not owned: no file exists


def _view_wants(disc, t, q):
    """Would this lost-disc track belong in a view with query q if we owned it as a file?
    Format/quality filters are ignored (a song we don't own has neither); everything else is matched on the disc's text."""
    types = q.get("type") or []
    if isinstance(types, str): types = [types]
    if types and "music" not in types: return False
    if q.get("fav") or q.get("nsfw_only"): return False
    shelves = q.get("shelf") or []
    if isinstance(shelves, str): shelves = [shelves]
    if shelves and not any("/CD" in s or "Virtual" in s for s in shelves): return False
    y = str(disc.get("year") or "")[:4]
    for key, ok in (("year_min", lambda a, b: a >= b), ("year_max", lambda a, b: a <= b)):
        try:
            lim = int(q.get(key))
        except (TypeError, ValueError):
            continue
        if not y.isdigit() or not ok(int(y), lim): return False
    if q.get("q"):
        hay = " ".join(str(x or "") for x in (disc.get("artist"), disc.get("title"), t.get("artist"), t.get("title"), t.get("from_album"))).lower()
        if not all(tok.lower() in hay for tok in str(q["q"]).split()): return False
    return True


def for_view(query):
    """Songs a view would include that exist only on a streaming service (no file), grouped by lost disc."""
    st = status()
    out, n, total = [], 0, 0.0
    for d in st["discs"]:
        res = d.get("results", {})
        ts = []
        for t in d["tracks"]:
            if t["status"] not in STREAM_ONLY or not _view_wants(d, t, query or {}): continue
            ap = (res.get(str(t["n"])) or {}).get("apple") or {}
            ts.append({"n": t["n"], "title": t["title"], "artist": t.get("artist") or ap.get("artist") or "", "status": t["status"],
                       "url": ap.get("url"), "price": ap.get("price")})
            total += float(ap.get("price") or 0)
        if ts:
            out.append({"id": d["id"], "title": d["title"], "artist": d.get("artist"), "tracks": ts})
            n += len(ts)
    return {"count": n, "discs": out, "buy_total": round(total, 2)}

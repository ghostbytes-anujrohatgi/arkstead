"""Free album look-ups beyond MusicBrainz / Cover Art Archive (stdlib only, no API keys).

  GnuDB   — CD look-up by TOC (the old freedb).  GnuDB only answers apps that send a developer
            e-mail in the "hello", so it runs only when settings has "gnudb_email" set.
  Deezer  — text search: album, track list with durations, cover up to 1800px.
  iTunes  — text search: album, track list with durations, cover (size varies, often 600-3000px).

Every candidate is scored against the disc's own track lengths, so a different edition with
other tracks never wins.  Nothing here writes into the archive except fetch_cover() to `dest`.
"""
import json, time, urllib.parse, urllib.request

UA = "Arkstead/1.0 ( personal media archive )"

# ---------- Look-up order (Identify music page; saved with the disc settings) ----------
DISC_ORDER = ["musicbrainz", "gnudb"]          # by the disc's track layout, before any audio is read
NAME_ORDER = ["deezer", "itunes", "musicbrainz"]  # by artist/album name: Name this disc, covers


def lookup_prefs():
    """{'disc': [...], 'name': [...], 'off': set()} from _disc_settings.json; unknown or missing ids fall back to the default."""
    import os
    from paths import SYSTEM
    try:
        with open(os.path.join(SYSTEM, "status", "_disc_settings.json")) as f: s = json.load(f)
    except Exception: s = {}
    o = s.get("lookup_order") or {}
    def fix(saved, default):
        saved = [x for x in (saved or []) if x in default]
        return list(dict.fromkeys(saved + default))
    return {"disc": fix(o.get("disc"), DISC_ORDER), "name": fix(o.get("name"), NAME_ORDER), "off": set(s.get("lookup_off") or [])}


def _by_name(artist, album, n_tracks, with_mb):
    p = lookup_prefs(); out = []
    for sid in p["name"]:
        if sid in p["off"] or (sid == "musicbrainz" and (not with_mb or "musicbrainz" in p["off"])): continue
        try:
            out += {"deezer": lambda: deezer(artist, album), "itunes": lambda: itunes(artist, album),
                    "musicbrainz": lambda: mb_search(artist, album, n_tracks)}[sid]()
        except Exception:
            pass
    return out


def _get(url, raw=False, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8", "replace"))


def toc_lengths(tocstr):
    """'first last leadout off1 off2 ...' (sectors, incl. 150 lead-in) -> track lengths in seconds."""
    v = [int(x) for x in tocstr.split()]
    offs = v[3:] + [v[2]]
    return [(offs[i + 1] - offs[i]) / 75 for i in range(len(offs) - 1)]


def score(cand, lengths):
    """Lower is better. Track-count mismatch is heavily penalised; then mean |length difference| in s."""
    tl = [t.get("secs") for t in cand["tracks"]]
    if len(tl) != len(lengths):
        return 1000 + abs(len(tl) - len(lengths)) * 100
    diffs = [abs(a - b) for a, b in zip(tl, lengths) if a]
    return sum(diffs) / len(diffs) if diffs else 500


# ---------- GnuDB (CDDB protocol over HTTP) ----------
def cddb_id(tocstr):
    v = [int(x) for x in tocstr.split()]
    lead, offs = v[2], v[3:]
    n = sum(sum(int(d) for d in str(o // 75)) for o in offs)
    t = lead // 75 - offs[0] // 75
    return "%08x" % (((n % 0xff) << 24) | (t << 8) | len(offs))


GNUDB_APP = "Arkstead v1.0.0"                            # the name registered with GnuDB (info@gnudb.org)
gnudb_last = {"state": "off", "matches": 0}               # what the last GnuDB look-up ran into (shown in the app)


def gnudb(tocstr, email):
    gnudb_last.update(state="off", matches=0)
    if not email:
        return []
    v = [int(x) for x in tocstr.split()]
    offs, lead = v[3:], v[2]
    base = "https://gnudb.gnudb.org/~cddb/cddb.cgi?"
    user, host = (email.split("@", 1) + ["localhost"])[:2]      # GnuDB wants the e-mail as "user host"
    hello = "%s %s %s" % (user, host, GNUDB_APP)

    def q(cmd):
        return _get(base + urllib.parse.urlencode({"cmd": cmd, "hello": hello, "proto": "6"}), raw=True).decode("utf-8", "replace")
    try:
        res = q("cddb query %s %d %s %d" % (cddb_id(tocstr), len(offs), " ".join(map(str, offs)), lead // 75))
    except Exception as e:
        gnudb_last.update(state="error", error=str(e)[:200]); return []
    lines = [l.rstrip("\r") for l in res.splitlines()]
    if not lines or lines[0][:3] not in ("200", "210", "211"):
        gnudb_last.update(state="no-match"); return []
    hits = [lines[0][4:]] if lines[0].startswith("200") else [l for l in lines[1:] if l.strip() and l != "."]
    if hits and all("Unknown application" in h for h in hits):     # GnuDB knows the disc but wants the app registered first
        gnudb_last.update(state="not-registered", matches=len(hits)); return []
    hits = [h for h in hits if "Unknown application" not in h]
    gnudb_last.update(state="ok", matches=len(hits))
    out = []
    for h in hits[:5]:
        cat, did = h.split()[:2]
        try:
            body = q("cddb read %s %s" % (cat, did))
        except Exception:
            continue
        if not body.startswith("210"):
            continue
        f = {}
        for l in body.splitlines():
            if "=" in l and not l.startswith("#"):
                k, val = l.split("=", 1); f[k] = f.get(k, "") + val
        dt = f.get("DTITLE", "")
        artist, _, title = dt.partition(" / ")
        if not title: artist, title = "", artist
        tracks = [{"n": i + 1, "title": f.get("TTITLE%d" % i, ""), "artist": artist.strip()} for i in range(len(offs))]
        out.append({"source": "gnudb", "artist": artist.strip(), "title": title.strip(), "date": f.get("DYEAR", ""),
                    "genre": f.get("DGENRE", ""), "tracks": tracks, "cover": None})
        time.sleep(1)
    return out


# ---------- Deezer ----------
def deezer(artist, album, limit=5):
    out = []
    try:
        res = _get("https://api.deezer.com/search/album?" + urllib.parse.urlencode(
            {"q": 'artist:"%s" album:"%s"' % (artist, album)})).get("data", [])
        if not res:
            res = _get("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": "%s %s" % (artist, album)})).get("data", [])
    except Exception:
        return []
    for a in res[:limit]:
        try:
            full = _get("https://api.deezer.com/album/%d" % a["id"])
        except Exception:
            continue
        tr = full.get("tracks", {}).get("data", [])
        cov = full.get("cover_xl") or a.get("cover_xl")
        out.append({"source": "deezer", "id": a["id"], "artist": full.get("artist", {}).get("name", ""),
                    "title": full.get("title", ""), "date": full.get("release_date", ""),
                    "genre": ", ".join(g["name"] for g in full.get("genres", {}).get("data", [])),
                    "upc": full.get("upc", ""), "label": full.get("label", ""),
                    "tracks": [{"n": i + 1, "title": t.get("title", ""), "artist": t.get("artist", {}).get("name", ""),
                                "secs": t.get("duration")} for i, t in enumerate(tr)],
                    "cover": [cov.replace("1000x1000", s) for s in ("1800x1800", "1400x1400", "1000x1000")] if cov else []})
    return out


# ---------- iTunes ----------
def itunes(artist, album, limit=5):
    out = []
    try:
        res = _get("https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"term": "%s %s" % (artist, album), "entity": "album", "limit": limit}))["results"]
    except Exception:
        return []
    for a in res:
        try:
            songs = [s for s in _get("https://itunes.apple.com/lookup?id=%d&entity=song" % a["collectionId"])["results"]
                     if s.get("wrapperType") == "track" and s.get("discNumber", 1) == 1]
        except Exception:
            continue
        songs.sort(key=lambda s: s.get("trackNumber", 0))
        art = a.get("artworkUrl100", "")
        out.append({"source": "itunes", "id": a["collectionId"], "artist": a.get("artistName", ""),
                    "title": a.get("collectionName", ""), "date": a.get("releaseDate", "")[:10],
                    "genre": a.get("primaryGenreName", ""),
                    "tracks": [{"n": s["trackNumber"], "title": s.get("trackName", ""), "artist": s.get("artistName", ""),
                                "secs": (s.get("trackTimeMillis") or 0) / 1000} for s in songs],
                    "cover": [art.replace("100x100bb", s) for s in ("3000x3000bb", "1400x1400bb", "600x600bb")] if art else []})
    return out


def mb_search(artist, album, n_tracks, limit=4):
    """MusicBrainz text search by artist/album; returns the medium of each release that best fits n_tracks."""
    q = []
    if artist: q.append('artist:"%s"' % artist.replace('"', ""))
    if album: q.append('release:"%s"' % album.replace('"', ""))
    if not q: return []
    rels = None
    for attempt in range(3):                                  # MusicBrainz answers 503 when asked too fast
        time.sleep(1.1 * (attempt + 1))
        try:
            rels = _get("https://musicbrainz.org/ws/2/release/?" + urllib.parse.urlencode(
                {"query": " AND ".join(q), "limit": 10, "fmt": "json"})).get("releases", [])
            break
        except Exception:
            continue
    if not rels:
        return []
    rels.sort(key=lambda r: (abs((r.get("track-count") or 0) - n_tracks) if n_tracks else 0, -int(r.get("score") or 0)))
    out = []
    for r in rels[:limit]:
        try:
            meds = _mb_release(r["id"])
        except Exception:
            continue
        if meds:
            out.append(min(meds, key=lambda m: abs(len(m["tracks"]) - n_tracks)) if n_tracks else meds[0])
    return out


def search_text(artist, album, tocstr):
    """Owner-typed search: Deezer + iTunes + MusicBrainz by name, every hit scored against the disc's lengths."""
    lengths = toc_lengths(tocstr) if tocstr else []
    cands = _by_name(artist or "", album, len(lengths), True)      # in your look-up order; equal scores keep it
    for c in cands:
        c["score"] = round(score(c, lengths), 1) if lengths else None
        c["via"] = "search"
    cands.sort(key=lambda c: (c["score"] is None, c["score"] or 0))
    return cands


def search(artist, album, tocstr):
    """All text-search candidates, best match first, each with 'score' (mean seconds off; <5 = same release)."""
    lengths = toc_lengths(tocstr)
    cands = _by_name(artist, album, len(lengths), False)
    for c in cands:
        c["score"] = round(score(c, lengths), 1)
    cands.sort(key=lambda c: c["score"])
    return cands


def fetch_cover(cands, dest, min_px=500):
    """Download the largest cover among good candidates (score < 5) to dest. Returns (source, url, px) or None."""
    import subprocess, os
    best = None
    for c in [c for c in cands if c.get("score", 0) < 5]:
        for url in c.get("cover") or []:
            try:
                data = _get(url, raw=True, timeout=30)
            except Exception:
                continue
            if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
                continue
            tmp = dest + ".part"
            with open(tmp, "wb") as f: f.write(data)
            px = subprocess.run(["sips", "-g", "pixelWidth", tmp], capture_output=True, text=True).stdout.split()[-1]
            px = int(px) if px.isdigit() else 0
            if px >= min_px and (not best or px > best[2]):
                os.replace(tmp, dest); best = (c["source"], url, px)
            elif os.path.exists(tmp):
                os.remove(tmp)
            break   # first URL that downloads is that source's largest
    return best


# ---------- Barcode (UPC / EAN printed on the back of the case) ----------
def barcode_ok(code):
    """True when the last digit is the right check digit for a UPC-A (12) or EAN-13 (13)."""
    if not code.isdigit() or len(code) not in (12, 13): return False
    d = [int(x) for x in code.zfill(13)]
    return (10 - sum(x * (3 if i % 2 else 1) for i, x in enumerate(d[:12])) % 10) % 10 == d[12]


def by_barcode(code, tocstr):
    """Releases with this barcode on Deezer, iTunes and MusicBrainz, each scored against the disc's lengths.
    A UPC-A and the same code as EAN-13 (a leading 0) are both tried."""
    code = "".join(ch for ch in code if ch.isdigit())
    forms = [code] + ([code[1:]] if len(code) == 13 and code[0] == "0" else ["0" + code] if len(code) == 12 else [])
    lengths = toc_lengths(tocstr) if tocstr else []
    cands, seen = [], set()
    for f in forms:
        try:
            a = _get("https://api.deezer.com/album/upc:" + f)
            if a.get("id") and ("deezer", a["id"]) not in seen:
                seen.add(("deezer", a["id"]))
                tr = a.get("tracks", {}).get("data", [])
                cov = a.get("cover_xl")
                cands.append({"source": "deezer", "id": a["id"], "artist": a.get("artist", {}).get("name", ""),
                              "title": a.get("title", ""), "date": a.get("release_date", ""), "upc": a.get("upc", f),
                              "genre": ", ".join(g["name"] for g in a.get("genres", {}).get("data", [])), "label": a.get("label", ""),
                              "tracks": [{"n": i + 1, "title": t.get("title", ""), "artist": t.get("artist", {}).get("name", ""),
                                          "secs": t.get("duration")} for i, t in enumerate(tr)],
                              "cover": [cov.replace("1000x1000", s) for s in ("1800x1800", "1400x1400", "1000x1000")] if cov else []})
        except Exception:
            pass
        try:
            res = _get("https://itunes.apple.com/lookup?" + urllib.parse.urlencode({"upc": f, "entity": "song"}))["results"]
            col = next((r for r in res if r.get("wrapperType") == "collection"), None)
            if col and ("itunes", col["collectionId"]) not in seen:
                seen.add(("itunes", col["collectionId"]))
                songs = sorted([r for r in res if r.get("wrapperType") == "track" and r.get("collectionId") == col["collectionId"] and r.get("discNumber", 1) == 1], key=lambda r: r.get("trackNumber", 0))
                art = col.get("artworkUrl100", "")
                cands.append({"source": "itunes", "id": col["collectionId"], "artist": col.get("artistName", ""),
                              "title": col.get("collectionName", ""), "date": col.get("releaseDate", "")[:10], "upc": f,
                              "genre": col.get("primaryGenreName", ""),
                              "tracks": [{"n": r["trackNumber"], "title": r.get("trackName", ""), "artist": r.get("artistName", ""),
                                          "secs": (r.get("trackTimeMillis") or 0) / 1000} for r in songs],
                              "cover": [art.replace("100x100bb", s) for s in ("3000x3000bb", "1400x1400bb", "600x600bb")] if art else []})
        except Exception:
            pass
    rels = []
    for attempt in range(3):                                  # MusicBrainz answers 503 when asked too fast
        time.sleep(1.1 * (attempt + 1))
        try:
            rels = _get("https://musicbrainz.org/ws/2/release/?" + urllib.parse.urlencode(
                {"query": " OR ".join("barcode:%s" % f for f in forms), "limit": 25, "fmt": "json"})).get("releases", [])
            break
        except Exception:
            continue
    rels = [r for r in rels if (r.get("barcode") or "").lstrip("0") == code.lstrip("0")]   # exact barcode only
    rels.sort(key=lambda r: (r.get("status") != "Official",                              # official pressings first,
                             abs((r.get("track-count") or 0) - len(lengths)) if lengths else 0))   # then this disc's track count
    kinds, uniq = set(), []
    for r in rels:                                            # one of each title + track count (pressings repeat)
        k = ((r.get("title") or "").lower(), r.get("track-count"))
        if k not in kinds: kinds.add(k); uniq.append(r)
    rels = uniq
    for r in rels[:3]:
        try:
            meds = _mb_release(r["id"])
        except Exception:
            continue
        if meds:
            m = min(meds, key=lambda m: abs(len(m["tracks"]) - len(lengths))) if lengths else meds[0]
            m["upc"] = r.get("barcode", "")
            cands.append(m)
    for c in cands:
        c["score"] = round(score(c, lengths), 1) if lengths else None
        c["via"] = "barcode"
    cands.sort(key=lambda c: (c["score"] is None, c["score"] or 0))
    return cands


# ---------- AcoustID (identify by sound) ----------
def _mb_release(mbid):
    """A MusicBrainz release as a candidate (first medium with the most tracks is used by the caller)."""
    time.sleep(1.1)                                           # MusicBrainz: ~1 request/second
    r = _get("https://musicbrainz.org/ws/2/release/%s?inc=recordings+artist-credits&fmt=json" % mbid)
    art = "".join(a.get("name", "") + a.get("joinphrase", "") for a in r.get("artist-credit", []))
    meds = r.get("media", []) or []
    out = []
    for m in meds:
        tr = m.get("tracks", []) or []
        out.append({"source": "musicbrainz", "id": mbid, "mbid": mbid, "artist": art, "title": r.get("title", ""),
                    "date": r.get("date", ""), "disc": m.get("position", 1), "discs": len(meds),
                    "tracks": [{"n": i + 1, "title": t.get("title", ""),
                                "artist": "".join(a.get("name", "") + a.get("joinphrase", "") for a in t.get("artist-credit", [])) or art,
                                "secs": (t.get("length") or 0) / 1000 or None} for i, t in enumerate(tr)],
                    "cover": ["https://coverartarchive.org/release/%s/front" % mbid]})
    return out


def pick_samples(flacs, n_total, k=3):
    """Up to k (track number, path) pairs spread over the disc, skipping very short tracks."""
    import subprocess
    usable = []
    for n, p in sorted(flacs.items() if isinstance(flacs, dict) else flacs):   # {track n: path} or [(n, path)]
        try:
            out = subprocess.run(["metaflac", "--show-total-samples", "--show-sample-rate", p],
                                 capture_output=True, text=True, timeout=20).stdout.split()
            secs = int(out[0]) / int(out[1])
        except Exception:
            secs = 60
        if secs >= 30:
            usable.append((n, p))
    if len(usable) <= k:
        return usable
    idx = sorted({round(i * (len(usable) - 1) / (k - 1)) for i in range(k)})
    return [usable[i] for i in idx]


acoustid_last = {"state": "off"}                             # shown on the Disc station page


def acoustid_identify(flacs, tocstr, key, k=3, progress=None):
    """Fingerprint up to k ripped tracks, ask AcoustID what they are, then CONFIRM against the disc's own
    track lengths: MusicBrainz releases AcoustID points at + Deezer/iTunes searched by the names it heard.
    Returns (best or None, candidates sorted by score, info). best has score < 5 (mean seconds off).
    Sends only audio fingerprints + durations + the app key; nothing is written."""
    import fingerprint                                        # Chromaprint + AcoustID helpers (shared key)
    lengths = toc_lengths(tocstr)
    n_total = len(lengths)
    samples = pick_samples(flacs, n_total, k)
    heard, rel_hits, names = [], {}, {}
    acoustid_last.clear(); acoustid_last.update(state="running", sampled=len(samples))
    for i, (n, path) in enumerate(samples):
        if progress: progress(i, len(samples), n)
        try:
            dur, fp = fingerprint.fpcalc(path)
            res = fingerprint.acoustid_lookup(key, dur, fp)
        except Exception as e:
            msg = str(e)
            acoustid_last.update(state="bad-key" if "invalid" in msg.lower() and "client" in msg.lower() else "error", error=msg[:200])
            return None, [], {"heard": heard, "error": msg[:200], "sampled": len(samples)}
        cands = [c for c in fingerprint.candidates(res) if c["score"] >= 0.6]
        top = max(cands, key=lambda c: c["score"]) if cands else None
        heard.append({"n": n, "title": top and top["title"], "artist": top and top["artist"], "score": top and round(top["score"], 2)})
        seen = set()
        for c in cands:
            if c["release"] and c["release"] not in seen and c.get("track_count") == n_total:
                seen.add(c["release"])
                h = rel_hits.setdefault(c["release"], {"pos": 0, "any": 0})
                h["any"] += 1
                if c.get("track") == n: h["pos"] += 1
            if c.get("album") and c.get("album_artist"):
                nk = (c["album_artist"], c["album"])
                names[nk] = names.get(nk, 0) + 1
    out = []
    ranked = sorted(rel_hits.items(), key=lambda kv: (-kv[1]["pos"], -kv[1]["any"]))
    for mbid, h in ranked[:4]:
        try:
            for m in _mb_release(mbid):
                if len(m["tracks"]) == n_total:
                    m["heard"] = "%d of %d sampled tracks" % (h["pos"], len(samples)); out.append(m)
        except Exception:
            continue
    for (artist, album), _ in sorted(names.items(), key=lambda kv: -kv[1])[:2]:
        for c in deezer(artist, album, 3) + itunes(artist, album, 3):
            c["heard"] = "names from AcoustID"; out.append(c)
    for c in out:
        c["score"] = round(score(c, lengths), 1)
        c["via"] = "acoustid"
    out.sort(key=lambda c: (c["score"], c["source"] != "musicbrainz"))
    best = out[0] if out and out[0]["score"] < 5 else None
    # demand agreement: an MB release needs >=2 sampled tracks at the right position (or all, if fewer sampled)
    if best and best["source"] == "musicbrainz":
        need = min(2, len(samples))
        if rel_hits.get(best["mbid"], {}).get("pos", 0) < need:
            best = None
    acoustid_last.update(state="match" if best else ("heard" if any(h["title"] for h in heard) else "no-match"))
    return best, out, {"heard": heard, "sampled": len(samples)}

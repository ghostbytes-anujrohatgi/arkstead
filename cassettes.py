"""Cassettes: use counts, version history (with restore), a cover image and a share bundle.

Everything lives in <data folder>/cassettes/<id>/ :
  versions.json  every distinct song list the cassette has had (newest last), with titles kept so a song that later
                 leaves the archive can still be named
  stats.json     how often it was plugged in, written, shared, and when
  share/         the last share bundle (cover image + song list) — safe to delete, made again on the next share

Arkstead can't see what a player actually plays (players keep no shared play history), so "use" means what
Arkstead itself sees: plug-ins, writes and shares.  Never names or shows NSFW items (the index already leaves
them out of cassettes).
"""
import datetime as dt, hashlib, json, os, re, shutil, subprocess, tempfile, threading
from xml.sax.saxutils import escape

import media
from paths import SYSTEM, ARCHIVE

ROOT = os.path.join(SYSTEM, "cassettes")
MAX_VERSIONS = 60
_lock = threading.Lock()


def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _dir(cid):
    if not re.match(r"^[A-Za-z0-9_-]{1,40}$", cid or ""): raise ValueError("bad cassette id")
    p = os.path.join(ROOT, cid); os.makedirs(p, exist_ok=True); return p


def _read(cid, name, default):
    try:
        with open(os.path.join(_dir(cid), name)) as f: return json.load(f)
    except (OSError, ValueError): return default


def _write(cid, name, data):
    p = os.path.join(_dir(cid), name); tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(data, f, indent=1)
    os.replace(tmp, p)


STORE = os.path.join(SYSTEM, "cassettes.json")
COLORS = ("#5cc8ff", "#7ad6c8", "#ffc24a", "#ff8a7a", "#a99bff", "#9be36b", "#f2f2f2", "#ff7ac8")


def load_all():
    try:
        with open(STORE) as f: return json.load(f)
    except (OSError, ValueError): return []


def save_all(cs):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(cs, f, indent=1)
    os.replace(tmp, STORE)


def _cassette(cid):
    c = next((x for x in load_all() if x["id"] == cid), None)
    if not c: raise ValueError("no such cassette")
    return c


def _query_of(c):
    """The query a cassette stands for: its own search / fixed list, or its view's."""
    if c.get("query"): return c["query"]
    v = next((x for x in media.load_views() if x["id"] == c.get("view")), None)
    return v["query"] if v else None


def source_info(c):
    q = c.get("query") or {}
    if q.get("paths"): return {"kind": "list", "name": c.get("source_name") or "A fixed list"}
    if c.get("query"): return {"kind": "search", "name": c.get("source_name") or "Search", "query": c["query"]}
    v = next((x for x in media.load_views() if x["id"] == c.get("view")), None)
    return {"kind": "view", "view": c.get("view"), "name": v["name"] if v else "missing view"}


def clean_tags(tags):
    """Free-form tags (e.g. car, kids, workout): lower-case, short, no duplicates."""
    if isinstance(tags, str): tags = tags.split(",")
    out = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t)).strip().lower()[:24]
        if t and t not in out: out.append(t)
    return out[:12]


def save_cassette(body):
    """Make or change a cassette: a named, dynamic list of songs from a view or a search."""
    cs = load_all()
    old = next((x for x in cs if x["id"] == body.get("id")), None)
    name = (body.get("name") or body.get("label") or "").strip()[:60]
    if not name: raise ValueError("give the cassette a name")
    q, view = body.get("query"), body.get("view")
    if q:
        if not isinstance(q, dict): raise ValueError("bad search")
    elif view:
        if not any(x["id"] == view for x in media.load_views()): raise ValueError("that view no longer exists")
    elif not old:
        raise ValueError("pick a view or a search to fill the cassette from")
    if not old:
        n = max([int(x["id"][3:]) for x in cs if re.match(r"^CS-\d{4}$", x["id"])] + [0]) + 1
        old = {"id": "CS-%04d" % n, "created": _now()}
    c = dict(old, name=name, color=body.get("color") if body.get("color") in COLORS else old.get("color") or COLORS[len(cs) % len(COLORS)],
             tags=clean_tags(body["tags"]) if "tags" in body else old.get("tags", []), updated=_now(),
             made_by=_clean_name(body["made_by"]) if "made_by" in body else old.get("made_by", ""),
             note=re.sub(r"\s+", " ", str(body["note"] or "")).strip()[:160] if "note" in body else old.get("note", ""))
    if q: c["query"] = q; c["source_name"] = (body.get("source_name") or "Search").strip()[:60]; c.pop("view", None)
    elif view: c["view"] = view; c.pop("query", None); c.pop("source_name", None)
    save_all([x for x in cs if x["id"] != c["id"]] + [c])
    media.audit("cassette-saved", source=c["id"], reason="%s · %s" % (name, source_info(c)["name"]))
    snapshot(c, "changed by you" if body.get("id") else "made")
    return c


# ---------------------------------------------------------------- quick cassettes
_HOLDING = re.compile(r"(^|/)(_[^/]*|Unknown album|Floating songs)(/|$)")


def quick_options():
    """What a quick cassette can be made from: artists, albums and genre / mood tags, with song counts (no NSFW)."""
    c = media.db(ro=True)
    try:
        artists = [{"name": r[0], "songs": r[1]} for r in c.execute(
            "SELECT TRIM(artist), COUNT(*) FROM items WHERE type='music' AND nsfw=0 AND TRIM(COALESCE(artist,''))<>'' "
            "AND artist NOT LIKE '\\_%' ESCAPE '\\' GROUP BY LOWER(TRIM(artist)) ORDER BY COUNT(*) DESC")]
        albums = []
        for f, al, ar, n in c.execute("SELECT folder, MAX(album), MAX(artist), COUNT(*) FROM items WHERE type='music' AND nsfw=0 GROUP BY folder ORDER BY folder"):
            if _HOLDING.search(f or "") or not al or DISC_ID.match(al): continue
            albums.append({"folder": f, "album": al, "artist": ar or "", "songs": n})
        tags = [{"tag": r[0], "songs": r[1]} for r in c.execute(
            "SELECT t.tag, COUNT(DISTINCT t.path) FROM song_tags t JOIN items i ON i.path=t.path WHERE t.state='on' AND i.nsfw=0 "
            "GROUP BY t.tag ORDER BY COUNT(DISTINCT t.path) DESC")]
    finally:
        c.close()
    return {"artists": artists, "albums": albums, "tags": tags}


DISC_ID = re.compile(r"^(CD|DVD|BD)-\d{3,5}$", re.I)


def _tag_list(value):
    vs = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(str(v or "").strip().lower() for v in vs if str(v or "").strip()))[:12]


def _title(t): return t[:1].upper() + t[1:]


def quick_query(kind, value, mode="any"):
    """(search, name) for "everything by an artist", "this album" or "every song tagged instrumental".
    Several tags: songs with any of them (mode "any") or with all of them ("all").
    The cassette follows the search, so new songs that match later join it at its next refresh."""
    q = {"type": ["music"], "group": "track", "best_only": True}         # a song you have twice goes on once, best copy
    if kind == "tags" or isinstance(value, list):
        ts = _tag_list(value)
        if not ts: raise ValueError("pick at least one genre or mood")
        if len(ts) == 1 or mode == "all": q["tags"] = ts
        else: q["tags_any"] = ts
        return q, (" & " if mode == "all" else " + ").join(_title(t) for t in ts)[:60]
    value = str(value or "").strip()
    if not value: raise ValueError("pick an artist, album or genre")
    if kind == "artist": q["artist_is"] = value; name = value
    elif kind == "album":
        q["folders"] = [value]
        m = next((a for a in quick_options()["albums"] if a["folder"] == value), None)
        name = m["album"] if m else value.rsplit("/", 1)[-1]
    elif kind == "tag": q["tags"] = [value.lower()]; name = value[:1].upper() + value[1:]
    else: raise ValueError("pick an artist, album or genre")
    return q, name


def quick_preview(kind, value, mode="any"):
    q, name = quick_query(kind, value, mode)
    rows = [r for r in media.files_for(q) if not r.get("nsfw")]
    return {"name": name, "songs": len(rows), "bytes": sum(r.get("size") or 0 for r in rows),
            "duration": sum(r.get("duration") or 0 for r in rows), "artists": len({(r.get("artist") or "").lower() for r in rows}),
            "query": q}


def quick_make(kind, value, name=None, color=None, mode="any"):
    q, dflt = quick_query(kind, value, mode)
    if kind == "tags" or isinstance(value, list):
        ts = _tag_list(value)
        how = ("Every song tagged %s" % ts[0]) if len(ts) == 1 else ("Songs tagged all of: " if mode == "all" else "Songs tagged any of: ") + ", ".join(ts)
        tags = ts
    else:
        how = {"artist": "Everything by %s", "album": "The album %s", "tag": "Every song tagged %s"}[kind] % dflt
        tags = [str(value).lower()] if kind == "tag" else []
    return save_cassette({"name": (name or "").strip() or dflt, "query": q, "source_name": how[:60], "color": color, "tags": tags})


def _clean_name(v):
    """The "made by" name printed on a cassette's card: a name, never an e-mail address."""
    v = re.sub(r"\s+", " ", str(v or "")).strip()[:40]
    if re.search(r"\S+@\S+", v): raise ValueError("use a name for “made by”, not an e-mail address")
    return v


def set_playlists(cid, lists):
    """Smaller playlists made from a cassette's own songs (e.g. "Party"). They belong to the cassette: every player that
    carries it gets them next to the cassette's main playlist, when that player has playlists turned on."""
    cs = load_all()
    c = next((x for x in cs if x["id"] == cid), None)
    if not c: raise ValueError("no such cassette")
    out, names = [], set()
    for i, p in enumerate((lists or [])[:40]):
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(p.get("name") or "")).strip()[:50]
        if not name: raise ValueError("every playlist needs a name")
        if name.lower() in names: raise ValueError("two playlists are called “%s”" % name)
        names.add(name.lower())
        pid = p.get("id") if re.match(r"^p[0-9a-z]{1,12}$", str(p.get("id") or "")) else "p%x" % (int(dt.datetime.now().timestamp() * 1000) + i)
        paths = list(dict.fromkeys(str(x) for x in (p.get("paths") or []) if isinstance(x, str) and ".." not in x))[:5000]
        out.append({"id": pid, "name": name, "paths": paths})
    c["playlists"] = out; c["updated"] = _now(); save_all(cs)
    media.audit("cassette-playlists", source=cid, reason=", ".join("%s (%d)" % (p["name"], len(p["paths"])) for p in out) or "none")
    return {"id": cid, "playlists": out}


def set_tags(cid, tags):
    cs = load_all()
    c = next((x for x in cs if x["id"] == cid), None)
    if not c: raise ValueError("no such cassette")
    c["tags"] = clean_tags(tags); save_all(cs)
    return {"id": cid, "tags": c["tags"]}


def delete(cid):
    """Take a cassette off the shelf. Its history stays in cassettes/<id>/; devices stop carrying it at their next sync."""
    import devices
    cs = load_all()
    if not any(x["id"] == cid for x in cs): raise ValueError("no such cassette")
    save_all([x for x in cs if x["id"] != cid])
    ds = devices.load()
    for d in ds:
        d["cassettes"] = [x for x in d.get("cassettes", []) if x.get("id") != cid]
    devices.save(ds)
    media.audit("cassette-removed", source=cid, reason="taken off the shelf · songs leave devices at their next sync")
    return {"removed": cid}


def summary_all():
    """Every cassette with its size, tags, use counts and the devices that carry it."""
    import devices
    ds = devices.load()
    out = []
    for c in load_all():
        vs = _read(c["id"], "versions.json", [])
        last = vs[-1] if vs else None
        on = [{"id": d["id"], "name": d["name"], "fit": (d.get("cassette_fit") or {}).get(c["id"])} for d in ds
              if any(x.get("id") == c["id"] for x in d.get("cassettes", []))]
        st = stats(c["id"]); st.pop("recent", None)
        out.append(dict(c, source=source_info(c), count=last["count"] if last else 0, bytes=last["bytes"] if last else 0,
                        duration=last.get("duration", 0) if last else 0, versions=len(vs), stats=st, devices=on,
                        last_v=last["v"] if last else 0,
                        # for "is this song on a cassette?" searches on the Cassettes page (titles, artists, albums only)
                        songs_text="\n".join(" · ".join(x[1:4]) for x in (last["items"] if last else []))))
    return out


# ---------------------------------------------------------------- what's on it
def songs(d):
    """Every item the cassette's source stands for right now (before the "does it fit" rule), in order."""
    rows = rows_of(d)
    return [{"path": r["path"], "title": r.get("title") or os.path.splitext(r.get("name") or "")[0], "artist": r.get("artist") or "",
             "album": r.get("album") or "", "type": r.get("type"), "size": r.get("size") or 0, "duration": r.get("duration") or 0}
            for r in rows]


def rows_of(d):
    """Full index rows for a cassette's songs, in its order (NSFW never included)."""
    q = _query_of(d)
    if not q: return []
    q = dict(q); q.pop("nsfw", None); q.pop("nsfw_only", None)
    rows = [r for r in media.files_for(q) if not r.get("nsfw")]
    if q.get("paths"):          # a restored version keeps its own order
        order = {p: i for i, p in enumerate(q["paths"])}
        rows.sort(key=lambda r: order.get(r["path"], 1 << 30))
    return rows


def _hash(paths): return hashlib.sha256("\n".join(paths).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- versions
def snapshot(d, reason):
    """Record the cassette's song list as a new version, if it changed since the last one."""
    try:
        items = songs(d)
    except Exception:
        return None
    paths = [x["path"] for x in items]
    with _lock:
        vs = _read(d["id"], "versions.json", [])
        h = _hash(paths)
        if vs and vs[-1]["hash"] == h:
            return vs[-1]["v"]
        n = (vs[-1]["v"] + 1) if vs else 1
        vs.append({"v": n, "ts": _now(), "reason": reason, "name": d.get("name"), "source": source_info(d)["name"],
                   "hash": h, "count": len(items), "bytes": sum(x["size"] for x in items),
                   "duration": sum(x["duration"] or 0 for x in items),
                   "items": [[x["path"], x["title"], x["artist"], x["album"], x["size"]] for x in items]})
        vs = vs[-MAX_VERSIONS:]
        _write(d["id"], "versions.json", vs)
        return n


def refresh(view_id=None, reason="source changed"):
    """Take a fresh snapshot of every cassette that follows this view (or all of them), so the deck, devices
    and cassette counts show today's list without waiting for someone to open the Cassettes page."""
    n = 0
    for c in load_all():
        if view_id is not None and c.get("view") != view_id: continue
        try:
            if snapshot(c, reason) is not None: n += 1
        except Exception:
            pass
    return n


def history(cid):
    """All versions, newest first, each compared with the one before it and with the archive as it is now."""
    d = _cassette(cid)
    snapshot(d, "looked at")            # so the newest entry is always the list as it is today
    vs = _read(cid, "versions.json", [])
    cur = set(x[0] for x in vs[-1]["items"]) if vs else set()
    out, prev = [], None
    for v in vs:
        ps = [x[0] for x in v["items"]]; s = set(ps)
        gone = [p for p in ps if not os.path.exists(os.path.join(ARCHIVE, p))]
        out.append({k: v[k] for k in ("v", "ts", "reason", "name", "source", "count", "bytes", "duration")} | {
            "added": len(s - prev) if prev is not None else len(s), "removed": len(prev - s) if prev is not None else 0,
            "missing_now": len(gone), "not_in_current": len(s - cur), "current": v is vs[-1]})
        prev = s
    return {"id": cid, "name": d.get("name"), "versions": out[::-1], "stats": stats(cid)}


def version(cid, n):
    """One version's full list, each item flagged: gone from the archive, or no longer on the cassette's list today."""
    if n in (None, "", "current"):
        snapshot(_cassette(cid), "looked at")      # today's list
        vs = _read(cid, "versions.json", [])
        v = vs[-1] if vs else None
    else:
        vs = _read(cid, "versions.json", [])
        v = next((x for x in vs if x["v"] == int(n)), None)
    if not v: raise ValueError("no such version")
    cur = set(x[0] for x in vs[-1]["items"]) if vs else set()
    items = [{"path": p, "title": t, "artist": a, "album": al, "size": sz,
              "missing": not os.path.exists(os.path.join(ARCHIVE, p)), "not_in_current": p not in cur} for p, t, a, al, sz in v["items"]]
    try:                                 # length and favorite for each song, from the catalog
        c = media.db(ro=True)
        ps = [x["path"] for x in items]
        info, favs, tg = {}, set(), {}
        for i in range(0, len(ps), 500):
            ch = ps[i:i + 500]; q = ",".join("?" * len(ch))
            info.update({r[0]: r[1:] for r in c.execute("SELECT path, duration, quality, ext, year FROM items WHERE path IN (%s)" % q, ch)})
            favs.update(r[0] for r in c.execute("SELECT path FROM favorites WHERE path IN (%s)" % q, ch))
            try:
                for p, t in c.execute("SELECT path, tag FROM song_tags WHERE state='on' AND path IN (%s)" % q, ch): tg.setdefault(p, []).append(t)
            except Exception: pass
        c.close()
        for x in items:             # length, favorite, quality, format, year and genre tags: what the picker filters on
            d, qu, ext, yr = info.get(x["path"]) or (0, None, None, None)
            x["secs"] = int(round(d or 0)); x["fav"] = x["path"] in favs
            x["quality"], x["ext"], x["year"] = qu, (ext or "").lower() or None, (str(yr)[:4] if yr else None)
            x["tags"] = sorted(tg.get(x["path"], []))
    except Exception:
        pass
    return {k: v[k] for k in ("v", "ts", "reason", "name", "source", "count", "bytes")} | {"items": items}


def restore(cid, n):
    """Make the cassette's list exactly what it was in version n (songs that left the archive can't come back).
    The cassette then fills from that fixed list instead of its search or view; the next write puts it on the card."""
    d = _cassette(cid)
    snapshot(d, "before restoring version %s" % n)
    v = version(cid, n)
    keep = [x["path"] for x in v["items"] if not x["missing"]]
    if not keep: raise ValueError("none of that version's songs are in the archive any more")
    cs = load_all()
    for x in cs:
        if x["id"] == cid:
            if not (x.get("query") or {}).get("paths"):
                x["previous_source"] = {k: x[k] for k in ("view", "query", "source_name") if k in x}
            x.pop("view", None)
            x["query"] = {"group": "track", "paths": keep}
            x["source_name"] = "Version %s (%s)" % (n, v["ts"][:10])
            d = x
    save_all(cs)
    nv = snapshot(d, "restored version %s" % n)
    media.audit("cassette-restored", source=cid, reason="version %s · %d songs · %d no longer in the archive" % (n, len(keep), v["count"] - len(keep)))
    return {"restored": n, "songs": len(keep), "missing": v["count"] - len(keep), "version": nv}


def follow_again(cid):
    """After a restore: go back to following the view or search it came from."""
    cs = load_all()
    c = next((x for x in cs if x["id"] == cid), None)
    if not c or not c.get("previous_source"): raise ValueError("nothing to go back to")
    for k in ("view", "query", "source_name"): c.pop(k, None)
    c.update(c.pop("previous_source"))
    save_all(cs)
    nv = snapshot(c, "follows %s again" % source_info(c)["name"])
    return {"ok": True, "version": nv}


# ---------------------------------------------------------------- use counts
def bump(cid, event, **extra):
    """event: plugin | write | share | image"""
    with _lock:
        s = _read(cid, "stats.json", {})
        key = {"plugin": "plugins", "write": "writes", "share": "shares", "image": "images"}.get(event, event)
        s[key] = s.get(key, 0) + 1
        if event == "write":
            s["songs_written"] = s.get("songs_written", 0) + int(extra.get("copied") or 0)
            s["bytes_written"] = s.get("bytes_written", 0) + int(extra.get("bytes") or 0)
        s.setdefault("first", _now())
        s.setdefault("last", {})[event] = _now()
        log = s.setdefault("log", [])
        log.append(dict({"ts": _now(), "event": event}, **{k: v for k, v in extra.items() if isinstance(v, (int, float, str))}))
        s["log"] = log[-200:]
        _write(cid, "stats.json", s)
        return s


def stats(cid):
    s = _read(cid, "stats.json", {})
    return {k: s.get(k, 0) for k in ("plugins", "writes", "shares", "images", "songs_written", "bytes_written")} | {
        "first": s.get("first"), "last": s.get("last", {}), "recent": s.get("log", [])[-20:][::-1]}


# ---------------------------------------------------------------- cover image
def _fmt_dur(sec):
    m = int(sec // 60)
    return "%d h %d min" % (m // 60, m % 60) if m >= 60 else "%d min" % m


def _svg(d, items):
    color = d.get("color") or "#5cc8ff"
    name = escape((d.get("name") or d["id"])[:28])
    dur = sum(x["duration"] or 0 for x in items)
    sub = "%d songs%s" % (len(items), " · " + _fmt_dur(dur) if dur else "")
    lines = []
    for i, x in enumerate(items[:7]):
        t = escape(("%s — %s" % (x["title"], x["artist"]) if x["artist"] else x["title"])[:52])
        lines.append('<text x="140" y="%d" font-size="30" fill="#c9d4e3">%02d&#160;&#160;%s</text>' % (730 + i * 40, i + 1, t))
    if len(items) > 7:
        lines.append('<text x="140" y="%d" font-size="28" fill="#7f90a8">+ %d more</text>' % (730 + 7 * 40, len(items) - 7))
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080" viewBox="0 0 1080 1080" font-family="Helvetica Neue, Helvetica, Arial">'
            '<rect width="1080" height="1080" fill="#0b1220"/>'
            '<g transform="translate(140 110)">'
            '<rect width="800" height="512" rx="48" fill="%s"/>'
            '<rect x="56" y="48" width="688" height="136" rx="20" fill="#f4f1e8"/>'
            '<text x="88" y="124" font-size="60" font-weight="700" fill="#16202f">%s</text>'
            '<text x="88" y="166" font-size="28" font-weight="600" fill="#4a5870">%s</text>'
            '<rect x="160" y="216" width="480" height="200" rx="100" fill="#0b1220"/>'
            '<circle cx="288" cy="316" r="72" fill="#3b2b24"/><circle cx="512" cy="316" r="60" fill="#3b2b24"/>'
            '<circle cx="288" cy="316" r="40" fill="#eef3fa"/><circle cx="512" cy="316" r="40" fill="#eef3fa"/>'
            '<circle cx="288" cy="316" r="12" fill="#0b1220"/><circle cx="512" cy="316" r="12" fill="#0b1220"/>'
            '<path d="M184 512 L224 448 H576 L616 512 Z" fill="#000" opacity=".18"/>'
            '</g>%s'
            '%s<text x="940" y="1040" font-size="22" fill="#5f7391" text-anchor="end">a cassette from Arkstead</text></svg>') % (
        color, name, escape(sub), "".join(lines),
        '<text x="140" y="1040" font-size="22" fill="#7f90a8">made by %s</text>' % escape(d["made_by"]) if d.get("made_by") else "")


def _fit(t, n):
    t = t or ""
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _card_svg(d, items):
    """The cassette's card: the cassette, its name, who made it, its tags and details, and every song on it."""
    color = d.get("color") or "#5cc8ff"
    dur = sum(x["duration"] or 0 for x in items)
    size = sum(x["size"] or 0 for x in items)
    vs = _read(d["id"], "versions.json", [])
    n = len(items)
    cols = 1 if n <= 12 else 2 if n <= 60 else 3      # Quick Look only draws squares, so the card stays square and grows
    row, fs = {1: (48, 28), 2: (40, 24), 3: (36, 22)}[cols]
    per_col = -(-n // cols) if n else 1
    top = 660
    tags = d.get("tags") or []
    if tags: top += 64
    if d.get("note"): top += 50
    W = H = max(1080, top + per_col * row + 110)
    M = W / 2
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" font-family="Helvetica Neue, Helvetica, Arial">' % (W, H, W, H),
           '<rect width="%d" height="%d" fill="#0b1220"/>' % (W, H),
           '<g transform="translate(%d 70) scale(.55)">' % (M - 220) +
           '<rect width="800" height="512" rx="48" fill="%s"/>'
           '<rect x="56" y="48" width="688" height="136" rx="20" fill="#f4f1e8"/>'
           '<rect x="160" y="216" width="480" height="200" rx="100" fill="#0b1220"/>'
           '<circle cx="288" cy="316" r="72" fill="#3b2b24"/><circle cx="512" cy="316" r="60" fill="#3b2b24"/>'
           '<circle cx="288" cy="316" r="40" fill="#eef3fa"/><circle cx="512" cy="316" r="40" fill="#eef3fa"/>'
           '<circle cx="288" cy="316" r="12" fill="#0b1220"/><circle cx="512" cy="316" r="12" fill="#0b1220"/>'
           '<path d="M184 512 L224 448 H576 L616 512 Z" fill="#000" opacity=".18"/></g>' % color]
    out.append('<text x="%d" y="420" font-size="64" font-weight="700" fill="#eef3fa" text-anchor="middle">%s</text>' % (M, escape(_fit(d.get("name") or d["id"], 28))))
    by = d.get("made_by")
    made = (d.get("created") or "")[:10]
    out.append('<text x="%d" y="470" font-size="28" fill="#a3b3c9" text-anchor="middle">%s</text>' % (M, escape(
        " · ".join(b for b in ["made by " + by if by else "", "made " + made if made else ""] if b))))
    det = ["%d song%s" % (len(items), "" if len(items) == 1 else "s")]
    if dur: det.append(_fmt_dur(dur))
    if size: det.append("%.1f GB" % (size / 1e9) if size >= 1e9 else "%d MB" % round(size / 1e6))
    if vs: det.append("version %d" % vs[-1]["v"])
    out.append('<text x="%d" y="520" font-size="26" fill="#7f90a8" text-anchor="middle">%s</text>' % (M, escape(" · ".join(det))))
    out.append('<text x="%d" y="560" font-size="24" fill="#5f7391" text-anchor="middle">from %s</text>' % (M, escape(_fit(source_info(d)["name"], 50))))
    y = 610
    if d.get("note"):
        out.append('<text x="%d" y="%d" font-size="26" font-style="italic" fill="#c9d4e3" text-anchor="middle">%s</text>' % (M, y, escape(_fit(d["note"], 70))))
        y += 50
    if tags:
        widths = [len(t) * 15 + 40 for t in tags[:8]]
        x = M - (sum(widths) + 12 * (len(widths) - 1)) / 2
        for t, w in zip(tags[:8], widths):
            out.append('<rect x="%d" y="%d" width="%d" height="44" rx="22" fill="none" stroke="%s" stroke-width="2"/>'
                       '<text x="%d" y="%d" font-size="24" font-weight="600" fill="%s" text-anchor="middle">%s</text>' % (x, y - 8, w, color, x + w / 2, y + 22, color, escape(t)))
            x += w + 12
        y += 64
    out.append('<line x1="90" x2="%d" y1="%d" y2="%d" stroke="#2a3850" stroke-width="2"/>' % (W - 90, y, y))
    y += 50
    colw = (W - 180) / cols
    chars = int((colw - 130) / (fs * .5))
    for i, x in enumerate(items):
        c, r = i // per_col, i % per_col
        tx, ty = 90 + c * colw, y + r * row
        t = x["title"] + (" — " + x["artist"] if x["artist"] else "")
        dd = "%d:%02d" % divmod(int(x["duration"] or 0), 60) if x["duration"] else ""
        out.append('<text x="%d" y="%d" font-size="%d" fill="#7f90a8">%02d</text>' % (tx, ty, fs - 2, i + 1))
        out.append('<text x="%d" y="%d" font-size="%d" fill="#e2e9f3">%s</text>' % (tx + 50, ty, fs, escape(_fit(t, chars - (8 if dd else 0)))))
        if dd: out.append('<text x="%d" y="%d" font-size="%d" fill="#7f90a8" text-anchor="end">%s</text>' % (tx + colw - 20, ty, fs - 2, dd))
    out.append('<text x="%d" y="%d" font-size="22" fill="#5f7391" text-anchor="end">a cassette from Arkstead</text></svg>' % (W - 90, H - 40))
    return "".join(out), W, H


QR_ECL, QR_MAX_VERSION = "L", 27     # about 100-120 songs of whole albums: still scans off a phone screen at 1080 px
CODE_PREFIX = "ARK1:"


_ZDICT = ("Intro Outro Interlude Prelude Theme Symphony Concerto Movement No. Op. Piano Suite Version Remaster Live "
          "Mix Edit Remix Acoustic Instrumental Original Soundtrack Deluxe Edition Bonus Track Disc Part Love Night Day "
          "Heart Song feat. (Live) (Remastered) The the of and You Me My Your In On - ").encode()
_US, _RS, _GS = "\x1f", "\x1e", "\x1d"


def _clean(t): return re.sub(r"[\x00-\x1f]+", " ", str(t or "")).strip()


def _pack(d, items, rows, total, secs=True):
    """The cassette as compact text: a header, the artists once, then each album once with its songs under it
    (track numbers left out when they simply count up, lengths only when asked)."""
    arts, ai, lines, prev, exp = [], {}, [], None, None
    for x, r in zip(items, rows):
        a = _clean(x["artist"])
        if a not in ai: ai[a] = len(arts); arts.append(a)
        k = (_clean(x["album"]), a)
        if k != prev:
            lines.append(_GS + _US.join([k[0], str(ai[a]), str(r.get("year") or "")[:4]]))
            prev, exp = k, None
        tr = int(r.get("track") or 0)
        trs = "" if tr == (exp if exp is not None else 1) else str(tr)
        exp = tr + 1
        lines.append(_US.join([_clean(x["title"]), trs] + ([str(int(round(x["duration"] or 0)))] if secs else [])))
    head = _US.join([_clean(d.get("name") or d["id"]), _clean(d.get("made_by")), _clean(d.get("note")),
                     _GS.join(_clean(t) for t in d.get("tags") or []), str(total)])
    return (head + _RS + _US.join(arts) + _RS + _RS.join(lines)).encode("utf-8")


def _compress(raw):
    """The smallest of deflate (with a small word list), LZMA and bzip2; the first byte says which."""
    import zlib, lzma, bz2
    z = zlib.compressobj(9, zlib.DEFLATED, -15, 9, zlib.Z_DEFAULT_STRATEGY, _ZDICT)
    outs = [(0, z.compress(raw) + z.flush()),
            (1, lzma.compress(raw, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "preset": 9, "lc": 3, "lp": 0, "pb": 0}])),
            (2, bz2.compress(raw, 9))]
    return min(outs, key=lambda o: len(o[1]))


def _decompress(codec, data):
    import zlib, lzma, bz2
    if codec == 0:
        z = zlib.decompressobj(-15, _ZDICT); return z.decompress(data) + z.flush()
    if codec == 1: return lzma.decompress(data, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "lc": 3, "lp": 0, "pb": 0}])
    if codec == 2: return bz2.decompress(data)
    raise ValueError("this code was made by a newer Arkstead")


def cassette_code(d, items=None):
    """What the cassette's QR code carries: "ARK1:" then digits (QR numeric mode packs them tightest) standing for
    one flag byte + the compressed list. Any Arkstead reads it back and finds the songs in its own library by
    artist, album, title, track number and length. Returns (code, how many songs it holds)."""
    import qr
    rows = rows_of(d)
    items = items if items is not None else songs(d)
    total = len(items)
    def make(n, secs):
        codec, z = _compress(_pack(d, items[:n], rows[:n], total, secs))
        return CODE_PREFIX + qr.bytes_to_digits(bytes([codec | (4 if secs else 0)]) + z)
    def most(secs):
        if qr.fits(make(total, secs), QR_MAX_VERSION, QR_ECL): return total
        lo, hi = 0, total
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if qr.fits(make(mid, secs), QR_MAX_VERSION, QR_ECL): lo = mid
            else: hi = mid - 1
        return lo
    n = most(True)
    if n < total:                   # lengths help matching, but more songs matter more
        n2 = most(False)
        if n2 > n: return make(n2, False), n2
    return make(n, True), n


def read_code(text):
    """An Arkstead cassette code back into its list, each song matched against this archive."""
    import qr
    text = (text or "").strip()
    i = text.upper().find(CODE_PREFIX)
    if i < 0: raise ValueError("that isn't an Arkstead cassette code (it starts with ARK1:)")
    digits = re.match(r"\d+", text[i + len(CODE_PREFIX):].strip())
    if not digits: raise ValueError("the code is damaged or cut short")
    try:
        b = qr.digits_to_bytes(digits.group(0))
        flag = b[0]
        raw = _decompress(flag & 3, b[1:]).decode("utf-8")
        head, arts, *lines = raw.split(_RS)
        name, by, note, tags, total = (head.split(_US) + [""] * 5)[:5]
        arts = arts.split(_US)
    except ValueError: raise
    except Exception:
        raise ValueError("the code is damaged or cut short")
    c = media.db(ro=True); out = []
    try:
        album, artist, year, exp = "", "", "", 1
        for ln in lines:
            if ln.startswith(_GS):
                f = ln[1:].split(_US) + ["", "", ""]
                album, year = f[0], f[2]
                artist = arts[int(f[1])] if f[1].isdigit() and int(f[1]) < len(arts) else ""
                exp = 1; continue
            f = ln.split(_US) + ["", ""]
            tr = int(f[1]) if f[1].isdigit() else exp
            exp = tr + 1
            song = {"title": f[0], "track": tr, "secs": int(f[2]) if f[2].isdigit() else 0, "album": album, "artist": artist, "year": year}
            song["path"], song["how"] = _match(c, song)
            out.append(song)
    finally:
        c.close()
    return {"name": name or "Shared cassette", "made_by": by, "note": note, "tags": [t for t in tags.split(_GS) if t],
            "count": int(total) if total.isdigit() else len(out), "songs": out, "found": sum(1 for x in out if x["path"]),
            "lengths": bool(flag & 4)}


def _key(t):
    t = re.sub(r"^\s*\d{1,3}\s*[-.)]\s*", "", t or "")          # "02 - Summer" → "Summer"
    t = re.sub(r"[\(\[].*?[\)\]]", "", t)                        # "(Remastered)", "[MP3 192]"
    return re.sub(r"[^0-9a-z]+", "", t.lower())


def _match(c, s):
    """The best file here for a shared song: same artist and title, nearest album / track / length."""
    rows = c.execute("SELECT path, artist, album, title, track, duration FROM items WHERE type='music' AND nsfw=0 AND lower(artist)=lower(?)",
                     (s["artist"],)).fetchall() if s["artist"] else []
    k = _key(s["title"])
    cands = [r for r in rows if _key(r[3] or os.path.splitext(os.path.basename(r[0]))[0]) == k] if k else []
    if not cands and k and len(k) >= 4:      # artist spelled differently: title + length
        cands = [r for r in c.execute("SELECT path, artist, album, title, track, duration FROM items WHERE type='music' AND nsfw=0 AND title LIKE ?",
                                      ("%" + s["title"][:40] + "%",)).fetchall()
                 if _key(r[3]) == k and (not s["secs"] or abs((r[5] or 0) - s["secs"]) <= 3)]
        if cands: return cands[0][0], "title and length"
    if not cands: return None, ""
    def score(r):
        return ((_key(r[2]) == _key(s["album"])) * 4 + (bool(s["track"]) and r[4] == s["track"]) * 2 +
                (bool(s["secs"]) and abs((r[5] or 0) - s["secs"]) <= 3) * 2)
    best = max(cands, key=score)
    return best[0], "same album" if _key(best[2]) == _key(s["album"]) else "same song, another album"


def _qr_svg(d, items):
    """The cover with a QR code: the basics to look at, and the song list for a phone camera."""
    import qr
    color = d.get("color") or "#5cc8ff"
    text, n_in = cassette_code(d, items)
    m = qr.encode(text, QR_ECL, QR_MAX_VERSION)
    dur = sum(x["duration"] or 0 for x in items)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080" viewBox="0 0 1080 1080" font-family="Helvetica Neue, Helvetica, Arial">',
           '<rect width="1080" height="1080" fill="#0b1220"/>',
           '<g transform="translate(70 70) scale(.5)">'
           '<rect width="800" height="512" rx="48" fill="%s"/>'
           '<rect x="56" y="48" width="688" height="136" rx="20" fill="#f4f1e8"/>'
           '<rect x="160" y="216" width="480" height="200" rx="100" fill="#0b1220"/>'
           '<circle cx="288" cy="316" r="72" fill="#3b2b24"/><circle cx="512" cy="316" r="60" fill="#3b2b24"/>'
           '<circle cx="288" cy="316" r="40" fill="#eef3fa"/><circle cx="512" cy="316" r="40" fill="#eef3fa"/>'
           '<circle cx="288" cy="316" r="12" fill="#0b1220"/><circle cx="512" cy="316" r="12" fill="#0b1220"/>'
           '<path d="M184 512 L224 448 H576 L616 512 Z" fill="#000" opacity=".18"/></g>' % color]
    name = d.get("name") or d["id"]
    out.append('<text x="510" y="130" font-size="%d" font-weight="700" fill="#eef3fa">%s</text>' % (56 if len(name) <= 16 else 42, escape(_fit(name, 22))))
    y = 180
    if d.get("made_by"):
        out.append('<text x="510" y="%d" font-size="28" fill="#a3b3c9">made by %s</text>' % (y, escape(_fit(d["made_by"], 28)))); y += 44
    out.append('<text x="510" y="%d" font-size="26" fill="#7f90a8">%s</text>' % (y, escape("%d songs%s" % (len(items), " · " + _fmt_dur(dur) if dur else "")))); y += 50
    x = 510
    for t in (d.get("tags") or [])[:4]:
        w = len(t) * 14 + 36
        if x + w > 1010: break
        out.append('<rect x="%d" y="%d" width="%d" height="40" rx="20" fill="none" stroke="%s" stroke-width="2"/>'
                   '<text x="%d" y="%d" font-size="22" font-weight="600" fill="%s" text-anchor="middle">%s</text>' % (x, y - 6, w, color, x + w / 2, y + 21, color, escape(t)))
        x += w + 10
    # first songs, left; QR right
    out.append('<text x="70" y="420" font-size="20" font-weight="700" letter-spacing="2" fill="#7f90a8">ON IT</text>')
    for i, it in enumerate(items[:10]):
        out.append('<text x="70" y="%d" font-size="25" fill="#e2e9f3"><tspan fill="#7f90a8">%02d</tspan>  %s</text>' % (466 + i * 42, i + 1, escape(_fit(it["title"], 26))))
    if len(items) > 10:
        out.append('<text x="70" y="%d" font-size="24" fill="#7f90a8">+ %d more</text>' % (466 + 10 * 42, len(items) - 10))
    out.append(qr.svg_rects(m, 560, 390, 450, dark="#0b1220", light="#ffffff", quiet=3))
    cap = "Scan it into Arkstead" if n_in == len(items) else "Holds the first %d of %d songs" % (n_in, len(items))
    out.append('<text x="785" y="880" font-size="24" font-weight="600" fill="#c9d4e3" text-anchor="middle">%s</text>' % escape(cap))
    out.append('<text x="785" y="914" font-size="20" fill="#5f7391" text-anchor="middle">it finds these songs in your own archive</text>')
    out.append('<text x="1010" y="1040" font-size="22" fill="#5f7391" text-anchor="end">a cassette from Arkstead</text></svg>')
    return "".join(out)


def image(cid, fmt="jpg", kind="cover"):
    """The cassette's square cover (1080 px), or its card ("card": the full song list, tags and who made it),
    as JPEG or HEIC. Made with macOS's own tools (Quick Look + sips)."""
    if fmt not in ("jpg", "heic"): raise ValueError("jpg or heic")
    if kind not in ("cover", "card", "qr"): raise ValueError("cover, card or qr")
    d = _cassette(cid)
    items = songs(d)
    out = os.path.join(_dir(cid), "%s.%s" % (kind, fmt))
    key = _hash([kind, "layout3", d.get("name") or "", d.get("color") or "", d.get("made_by") or "", d.get("note") or "", ",".join(d.get("tags") or []),
                 str(len(_read(cid, "versions.json", [])))] + [x["path"] for x in items])
    stamp = out + ".key"
    if os.path.exists(out) and os.path.exists(stamp) and open(stamp).read() == key:
        return out
    with tempfile.TemporaryDirectory(dir=_dir(cid)) as td:
        svg = os.path.join(td, "cover.svg")
        if kind == "card": body, w, h = _card_svg(d, items)
        elif kind == "qr": body, w, h = _qr_svg(d, items), 1080, 1080
        else: body, w, h = _svg(d, items), 1080, 1080
        with open(svg, "w", encoding="utf-8") as f: f.write(body)
        subprocess.run(["qlmanage", "-t", "-s", str(max(w, h)), "-o", td, svg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        png = svg + ".png"
        if not os.path.exists(png): raise ValueError("macOS couldn't draw the cover")
        args = ["sips", "-s", "format", "jpeg" if fmt == "jpg" else "heic"] + (["-s", "formatOptions", "84"] if fmt == "jpg" else [])
        r = subprocess.run(args + [png, "--out", out], capture_output=True, text=True, timeout=60)
        if r.returncode or not os.path.exists(out): raise ValueError("couldn't save the %s: %s" % (fmt.upper(), r.stderr.strip()[-200:]))
    with open(stamp, "w") as f: f.write(key)
    bump(cid, "image", fmt=fmt, kind=kind)
    return out


# ---------------------------------------------------------------- share
def song_list_text(d, items):
    lines = ["%s — a cassette (%d songs)" % (d.get("name") or d["id"], len(items))]
    if d.get("made_by"): lines.append("Made by %s" % d["made_by"])
    if d.get("note"): lines.append(d["note"])
    if d.get("tags"): lines.append("Tags: " + ", ".join(d["tags"]))
    lines.append("")
    for i, x in enumerate(items, 1):
        bits = [x["title"]] + ([x["artist"]] if x["artist"] else [])
        lines.append("%d. %s%s" % (i, " — ".join(bits), " (%s)" % x["album"] if x["album"] else ""))
    lines += ["", "Made with Arkstead"]
    return "\n".join(lines)


def share(cid, fmt="jpg", kind="card"):
    """Make the share bundle: the song list as text plus the cover image. The page hands both to the system share
    sheet (AirDrop, Messages, Mail…); the files are also kept in share/ for Finder's Share button."""
    d = _cassette(cid)
    items = songs(d)
    text = song_list_text(d, items)
    if kind not in ("card", "qr", "text"): raise ValueError("card, qr or text")
    img = image(cid, fmt, kind) if kind != "text" else None
    sd = os.path.join(_dir(cid), "share")
    os.makedirs(sd, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]+', "-", d.get("name") or cid).strip() or cid
    for f in os.listdir(sd):
        try: os.unlink(os.path.join(sd, f))
        except OSError: pass
    with open(os.path.join(sd, "%s - songs.txt" % safe), "w", encoding="utf-8") as f: f.write(text)
    if img: shutil.copyfile(img, os.path.join(sd, "%s.%s" % (safe, fmt)))
    bump(cid, "share", songs=len(items), kind=kind)
    media.audit("cassette-shared", source=cid, reason="%d songs · list + cover made for sharing" % len(items))
    return {"title": d.get("name"), "text": text, "count": len(items), "folder": sd, "kind": kind,
            "file": "%s.%s" % (safe, fmt) if img else None, "image": "/api/cassette-image?id=%s&kind=%s&fmt=%s" % (cid, kind, fmt) if img else None}


def reveal_share(cid):
    """Open the share folder in Finder (its Share button reaches AirDrop, Messages, Mail…)."""
    sd = os.path.join(_dir(cid), "share")
    if not os.path.isdir(sd) or not os.listdir(sd): share(cid)
    subprocess.Popen(["open", sd])
    return {"ok": True}

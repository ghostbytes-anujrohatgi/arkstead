"""Re-buy: for each low-quality album, find where to get a better copy (Apple Music / iTunes album price, plus
links to lossless stores), let the owner mark what they did, and notice when a lossless copy lands in the archive.

Nothing is bought or downloaded. Only artist and album names are sent to Apple's public search (no account, no key).
State lives in _system/rebuy.json; the album list itself comes from reports/music-quality.csv.
"""
import datetime as dt, json, os, sqlite3, threading, time

import lost      # shares the polite iTunes client (rate-limited), name normalising and subscriptions setting
import uiapi

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import SYSTEM  # noqa: E402
STORE = os.path.join(SYSTEM, "rebuy.json")
IDX = os.path.join(SYSTEM, "index.db")
MARKS = ("bought", "streaming", "keep")          # owner's decisions; they always win
RESOLVED = ("replaced", "bought", "streaming", "keep")
_lock = threading.Lock()
job = {"state": "idle", "done": 0, "total": 0}


def _load():
    try:
        with open(STORE) as f: return json.load(f)
    except FileNotFoundError:
        return {"albums": {}}


def _save(d):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, STORE)


def apple_album(artist, album, tracks=None, country="US"):
    """Best Apple match for an album: streamable on Apple Music? iTunes album price and link."""
    a, b = lost.norm(artist), lost._alb(lost.norm(album))
    if not b: return None
    best = None
    for term in ("%s %s" % (artist or "", album), album):
        for r in lost._itunes({"term": term, "entity": "album", "limit": 15, "country": country}):
            rb, ra = lost._alb(lost.norm(r.get("collectionName"))), lost.norm(r.get("artistName"))
            if not rb: continue
            if rb == b or rb.startswith(b + " ") or b.startswith(rb + " "):
                score = 0 if rb == b else 1
            else:                                   # fuzzy: most words shared (e.g. "Nausicaa OST" vs "Nausicaa ... Original Soundtrack")
                tb, tr = set(b.replace("ost", "original soundtrack").split()), set(rb.split())
                common = len(tb & tr)
                if not common or common / len(tb) < 0.6: continue
                score = 2.5 - common / max(len(tb), len(tr))
            if a and a not in ("various artists", "va"): score += 0 if (a in ra or ra in a) else 4
            if tracks and r.get("trackCount"): score += min(2, abs(int(r["trackCount"]) - int(tracks)) / 3)
            if best is None or score < best[0]: best = (score, r)
        if best and best[0] <= 1: break
    if not best or best[0] >= 4: return None
    r = best[1]
    return {"artist": r.get("artistName"), "album": r.get("collectionName"), "tracks": r.get("trackCount"),
            "price": r.get("collectionPrice"), "currency": r.get("currency"), "year": (r.get("releaseDate") or "")[:4],
            "url": (r.get("collectionViewUrl") or "").split("&uo=")[0], "explicit": r.get("collectionExplicitness") == "explicit",
            "streamable": True if r.get("collectionPrice") is not None else None,     # album search has no isStreamable; nearly all store albums are on Apple Music
            "match": "exact" if best[0] <= 1 else "close"}


def _lossless_now():
    """(artist, album) pairs that now have a lossless or hi-res copy in the archive (from the search index)."""
    try:
        c = sqlite3.connect("file:%s?mode=ro" % IDX, uri=True, timeout=5)
        rows = c.execute("SELECT DISTINCT artist, album FROM items WHERE type='music' AND quality IN ('hires','lossless')").fetchall()
        c.close()
    except Exception:
        return set()
    return {(lost.norm(a), lost._alb(lost.norm(b))) for a, b in rows if b}


def status_of(row, st, subs, lossless):
    if st.get("mark") in MARKS: return st["mark"]
    if row.get("lossless_copy_in_archive") or (lost.norm(row["artist"]), lost._alb(lost.norm(row["album"]))) in lossless: return "replaced"
    ap = st.get("apple")
    if ap and ap.get("match") == "close" and not st.get("confirmed"): return "check"
    if ap and ap.get("streamable") and "apple-music" in subs: return "subscription"
    if ap: return "buy"
    return "not-found" if st.get("checked") else "unchecked"


def merged(rows):
    """Add each album's store result, owner's mark and status to the report rows; plus totals."""
    d = _load()
    subs = lost._load().get("settings", {}).get("subscriptions", [])
    lossless = _lossless_now()
    counts, cost, cand = {}, 0.0, 0
    for r in rows:
        st = d["albums"].get(r["archive_folder"], {})
        s = status_of(r, st, subs, lossless)
        r["scan"] = {"status": s, "apple": st.get("apple"), "mark": st.get("mark"), "checked": st.get("checked"), "rejected": st.get("rejected")}
        if r.get("rebuy_candidate") in ("yes", "upgrade"):
            cand += 1
            counts[s] = counts.get(s, 0) + 1
            if s == "buy" and st.get("apple") and st["apple"].get("price"): cost += float(st["apple"]["price"])
    done = sum(counts.get(k, 0) for k in RESOLVED)
    return {"counts": counts, "candidates": cand, "resolved": done, "pct": round(100 * done / cand) if cand else 100,
            "buy_total": round(cost, 2), "job": dict(job), "subscriptions": subs}


def check(ids=None, only_unchecked=False, all_albums=False):
    """Look albums up on Apple in the background (about one every 3 seconds, Apple's free limit).
    all_albums: every album, not just re-buy candidates (Ownership uses it to see what your subscription covers)."""
    rows = [r for r in uiapi._rebuy_rows() if all_albums or r.get("rebuy_candidate") in ("yes", "upgrade") or (ids and r["archive_folder"] in ids)]
    if ids: rows = [r for r in rows if r["archive_folder"] in ids]
    d = _load()
    if only_unchecked: rows = [r for r in rows if not d["albums"].get(r["archive_folder"], {}).get("checked")]
    if job["state"] == "running": raise ValueError("a store check is already running")
    job.update(state="running", done=0, total=len(rows), started=dt.datetime.now().isoformat(timespec="seconds"))
    country = lost._load().get("settings", {}).get("country", "US")

    def work():
        try:
            for r in rows:
                try:
                    ap = apple_album(r["artist"], r["album"], r.get("tracks"), country)
                    err = None
                except Exception as e:
                    ap, err = None, str(e)[:200]
                with _lock:
                    dd = _load()
                    st = dd["albums"].setdefault(r["archive_folder"], {})
                    if not st.get("rejected"): st["apple"] = ap
                    st["checked"] = dt.datetime.now().isoformat(timespec="seconds")
                    if err: st["error"] = err
                    else: st.pop("error", None)
                    _save(dd)
                job["done"] += 1
            job["state"] = "done"
        except Exception as e:
            job.update(state="error", error=str(e)[:200])
    threading.Thread(target=work, daemon=True).start()
    return dict(job)


def mark(folder, value):
    """value: bought | streaming | keep | confirm | reject | '' (undo)."""
    if value not in MARKS + ("confirm", "reject", ""): raise ValueError("unknown mark")
    if not any(r["archive_folder"] == folder for r in uiapi._rebuy_rows()): raise ValueError("unknown album")
    with _lock:
        d = _load()
        st = d["albums"].setdefault(folder, {})
        if value == "confirm": st["confirmed"] = True
        elif value == "reject": st["rejected"] = True; st["apple"] = None
        elif value == "": st.pop("mark", None); st.pop("rejected", None); st.pop("confirmed", None)
        else: st["mark"] = value; st["marked"] = dt.datetime.now().isoformat(timespec="seconds")
        _save(d)
    return {"ok": True}


def mark_all(status, value):
    """e.g. accept every album that's on your subscription: status='subscription', value='streaming'."""
    rows = uiapi._rebuy_rows()
    info = {r["archive_folder"]: r for r in rows}
    merged(rows)
    n = 0
    with _lock:
        d = _load()
        for r in rows:
            if r.get("rebuy_candidate") in ("yes", "upgrade") and r["scan"]["status"] == status:
                st = d["albums"].setdefault(r["archive_folder"], {})
                st["mark"] = value; st["marked"] = dt.datetime.now().isoformat(timespec="seconds"); n += 1
        _save(d)
    return {"n": n}


# ------------------------------------------------------------------ rules + carts by store
VENDORS = {   # what each store sells; only Apple can be priced (public search, no key). The rest open a search.
    "qobuz":    {"name": "Qobuz", "quality": "hires", "what": "FLAC, CD quality and hi-res", "url": "https://www.qobuz.com/us-en/search?q={q}"},
    "hdtracks": {"name": "HDtracks", "quality": "hires", "what": "FLAC, mostly hi-res", "url": "https://www.hdtracks.com/#/search?q={q}"},
    "presto":   {"name": "Presto Music", "quality": "hires", "what": "FLAC, strong on classical and jazz", "url": "https://www.prestomusic.com/search?search_query={q}"},
    "bandcamp": {"name": "Bandcamp", "quality": "lossless", "what": "FLAC, pays artists directly", "url": "https://bandcamp.com/search?q={q}"},
    "7digital": {"name": "7digital", "quality": "lossless", "what": "FLAC or MP3 320", "url": "https://us.7digital.com/search?q={q}"},
    "itunes":   {"name": "iTunes", "quality": "lossy", "what": "AAC 256 kbps · priced", "url": "https://music.apple.com/us/search?term={q}"},
    "amazon":   {"name": "Amazon Music", "quality": "lossy", "what": "MP3 256–320 kbps", "url": "https://www.amazon.com/s?k={q}&i=digital-music"},
}
QRANK = {"lossy": 0, "lossless": 1, "hires": 2}
DEFAULT_RULES = {"min_quality": "lossless", "pick": "order", "vendors": ["qobuz", "bandcamp", "hdtracks", "presto", "7digital", "itunes", "amazon"],
                 "skip_subscription": True, "include_upgrade": False}


def get_rules():
    r = dict(DEFAULT_RULES); r.update(_load().get("rules") or {})
    r["vendors"] = [v for v in r.get("vendors", []) if v in VENDORS] + [v for v in DEFAULT_RULES["vendors"] if v not in r.get("vendors", [])]
    return r


def set_rules(new):
    r = get_rules()
    if new.get("min_quality") in QRANK: r["min_quality"] = new["min_quality"]
    if new.get("pick") in ("order", "cheapest", "best"): r["pick"] = new["pick"]
    if isinstance(new.get("vendors"), list): r["vendors"] = [v for v in new["vendors"] if v in VENDORS]
    for k in ("skip_subscription", "include_upgrade"):
        if k in new: r[k] = bool(new[k])
    with _lock:
        d = _load(); d["rules"] = r; _save(d)
    return get_rules()


def _pick_vendor(rules, st):
    ok = [v for v in rules["vendors"] if QRANK[VENDORS[v]["quality"]] >= QRANK[rules["min_quality"]]]
    if not ok: return None, "no store in your list sells %s" % rules["min_quality"]
    ap = (st or {}).get("apple")
    if rules["pick"] == "best":
        top = max(QRANK[VENDORS[v]["quality"]] for v in ok)
        return next(v for v in ok if QRANK[VENDORS[v]["quality"]] == top), "highest quality on offer"
    if rules["pick"] == "cheapest" and "itunes" in ok and ap and ap.get("price"):
        return "itunes", "the only store with a known price"
    return ok[0], "first in your store order"


def carts(rows=None):
    """Albums still to buy, grouped by the store your rules pick. Links only: nothing is bought."""
    import urllib.parse
    rules = get_rules()
    rows = rows if rows is not None else uiapi._rebuy_rows()
    if not rows or "scan" not in rows[0]: merged(rows)
    want = ("yes", "upgrade") if rules["include_upgrade"] else ("yes",)
    d = _load()["albums"]
    groups, covered, skipped = {}, [], 0
    for r in rows:
        if r.get("rebuy_candidate") not in want: continue
        s = r["scan"]["status"]
        if s in RESOLVED: continue
        if s == "subscription" and rules["skip_subscription"]: covered.append(r["archive_folder"]); continue
        v, why = _pick_vendor(rules, d.get(r["archive_folder"]))
        if not v: skipped += 1; continue
        ap = r["scan"].get("apple")
        q = urllib.parse.quote(("%s %s" % (r.get("artist") or "", r.get("album") or "")).strip())
        url = ap["url"] if v == "itunes" and ap and ap.get("url") else VENDORS[v]["url"].format(q=q)
        price = ap.get("price") if v == "itunes" and ap else None
        groups.setdefault(v, []).append({"id": r["archive_folder"], "artist": r.get("artist"), "album": r.get("album"), "year": r.get("year"),
                                         "tier": r.get("tier"), "kbps": r.get("kbps_avg"), "status": s, "url": url, "price": price, "why": why})
    out = []
    for v in rules["vendors"]:
        if v in groups:
            items = groups[v]
            prices = [i["price"] for i in items if i["price"]]
            out.append(dict(VENDORS[v], id=v, items=items, n=len(items), total=round(sum(prices), 2) if prices else None,
                            priced=len(prices)))
    return {"rules": rules, "vendors": [dict(VENDORS[k], id=k) for k in rules["vendors"]], "carts": out,
            "covered": len(covered), "skipped": skipped}

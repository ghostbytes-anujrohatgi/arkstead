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


def check(ids=None, only_unchecked=False):
    """Look albums up on Apple in the background (about one every 3 seconds, Apple's free limit)."""
    rows = [r for r in uiapi._rebuy_rows() if r.get("rebuy_candidate") in ("yes", "upgrade") or (ids and r["archive_folder"] in ids)]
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

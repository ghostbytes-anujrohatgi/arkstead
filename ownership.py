"""Ownership: what you own vs. what your streaming subscriptions already cover.

Per album and per service (Apple Music, Spotify, Tidal, YouTube Music, Amazon Music, Deezer) there's an answer: on it,
not on it, or can't tell yet (see coverage.py for how each one is checked). An album is "covered" when one of the
services you pay for has it, and "only you have it" when every service you pay for was checked and none has it.
Holding folders (Floating songs, _Unidentified) aren't albums, so they're left out.

Nothing is changed or deleted here; the "move-off plan" only suggests where a subscription could stand in for buying again.
"""
import json, re, sqlite3

import coverage, lost, rebuy, uiapi

SUBS = dict(coverage.SERVICES)
_NOT_ALBUM = re.compile(r"/(_[^/]*|Unknown album|Floating songs)(/|$)")


def subscriptions():
    return [s for s in lost._load().get("settings", {}).get("subscriptions", []) if s in SUBS]


def set_subscriptions(subs):
    subs = [s for s in subs if s in SUBS]
    d = lost._load(); d.setdefault("settings", {})["subscriptions"] = subs
    lost._save(d)
    return subs


def _albums():
    """Real albums (not holding folders) with their Re-buy Apple result and MusicBrainz release, if known."""
    rows = uiapi._rebuy_rows()
    rebuy.merged(rows)
    st = rebuy._load()["albums"]
    try:
        import albums as _al
        rel = {f: r.get("release") for f, r in _al._load()["albums"].items()}
    except Exception:
        rel = {}
    out = []
    for r in rows:
        f = r["archive_folder"]
        if _NOT_ALBUM.search("/" + f): continue
        s = st.get(f, {})
        ap = s.get("apple") if s.get("checked") and not s.get("rejected") else None
        if ap and ap.get("match") == "close" and not s.get("confirmed"): ap = None
        out.append({"row": r, "rb": s, "id": f, "artist": r.get("artist") or "", "album": r.get("album") or "",
                    "apple": (ap or {}) if s.get("checked") else None, "release": rel.get(f)})
    return out


def status():
    subs = subscriptions()
    cov = coverage.results()
    albums, c = [], {"albums": 0, "covered": 0, "only_you": 0, "unchecked": 0, "unknown": 0}
    per = {k: {"yes": 0, "no": 0, "unknown": 0} for k in SUBS}
    for a in _albums():
        r, s = a["row"], a["rb"]
        rec = cov.get(a["id"])
        svc = dict((rec or {}).get("services") or {})
        if a["apple"] is not None and not svc.get("apple-music"):       # no coverage check yet: the Re-buy check is the Apple answer
            svc["apple-music"] = {"state": "yes" if a["apple"].get("url") else "no", "url": a["apple"].get("url"), "via": "Apple search"}
        for k in SUBS:
            per[k][(svc.get(k) or {}).get("state") or "unknown"] += 1
        mine = [(svc.get(k) or {}).get("state") for k in subs]
        if not rec and a["apple"] is None: cv = "unchecked"
        elif "yes" in mine: cv = "covered"
        elif mine and all(x == "no" for x in mine): cv = "only_you"
        else: cv = "unknown"
        c["albums"] += 1; c[cv] += 1
        plan = None
        if cv == "covered" and r.get("tier") in ("low", "ok"):
            plan = "stream" if s.get("mark") != "keep" else None       # low copy + on a subscription: no need to re-buy
        elif cv == "only_you" and r.get("tier") in ("low", "ok"):
            plan = "buy-or-keep"                                       # nobody streams it: your copy matters
        elif cv == "only_you":
            plan = "protect"                                           # good copy, not streamable: keep it backed up
        albums.append({"id": a["id"], "artist": a["artist"], "album": a["album"], "year": r.get("year"), "tier": r.get("tier"),
                       "coverage": cv, "services": {k: svc.get(k) for k in SUBS if svc.get(k)}, "mark": s.get("mark"), "plan": plan,
                       "status": r["scan"]["status"], "checked": (rec or {}).get("checked")})
    checked = c["albums"] - c["unchecked"]
    films = 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % uiapi.INDEX_DB, uri=True, timeout=5)
        films = con.execute("SELECT COUNT(DISTINCT folder) FROM items WHERE type='video' AND nsfw=0 AND folder LIKE 'Videos/Movies%'").fetchone()[0]
        con.close()
    except Exception: pass
    keys = coverage.connected()
    n = c["albums"] or 1
    return {"counts": c, "checked_pct": round(100 * checked / n),
            "covered_pct": round(100 * c["covered"] / checked) if checked else None,
            "subscriptions": [{"id": k, "name": v, "on": k in subs, "how": {"apple-music": "Apple search", "deezer": "Deezer search"}.get(k)
                               or ("your developer app" if keys.get(k) else "MusicBrainz links (yes only)"),
                               "keys": k in ("spotify", "tidal"), "connected": keys.get(k, k in ("apple-music", "deezer")),
                               "yes": per[k]["yes"], "no": per[k]["no"], "unknown": per[k]["unknown"],
                               "pct": round(100 * per[k]["yes"] / n)} for k, v in SUBS.items()],
            "albums": albums, "films": films, "job": dict(coverage.job), "store_job": dict(rebuy.job),
            "plan": {k: sum(1 for a in albums if a["plan"] == k) for k in ("stream", "buy-or-keep", "protect")}}


def check(only_unchecked=True, ids=None):
    """Look albums up on every service in the background (Apple first through Re-buy's check, then the others)."""
    al = [a for a in _albums() if not ids or a["id"] in ids]
    # a stored Apple "yes" is kept; a "no" or a near miss is asked again (album names and Apple's catalogue change)
    return coverage.run([{"id": a["id"], "artist": a["artist"], "album": a["album"], "tracks": a["row"].get("tracks"),
                          "apple": a["apple"] if (a["apple"] or {}).get("url") else None, "release": a["release"]} for a in al],
                        only_unchecked=only_unchecked)

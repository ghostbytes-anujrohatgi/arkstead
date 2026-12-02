"""Ownership: what you own vs. what your subscriptions already cover.

Built on the Re-buy store checks (Apple's public search: artist and album names only, no account). Nothing is changed or
deleted here; the "move-off plan" only suggests where you could rely on a subscription instead of buying again.
"""
import sqlite3

import lost, rebuy, uiapi
from paths import SYSTEM  # noqa: F401

SUBS = {"apple-music": "Apple Music", "spotify": "Spotify", "tidal": "Tidal"}


def status():
    rows = uiapi._rebuy_rows()
    rebuy.merged(rows)
    subs = lost._load().get("settings", {}).get("subscriptions", [])
    st = rebuy._load()["albums"]
    albums, c = [], {"albums": 0, "covered": 0, "only_you": 0, "unchecked": 0, "close": 0}
    for r in rows:
        s = st.get(r["archive_folder"], {})
        ap = s.get("apple")
        if not s.get("checked"): cov = "unchecked"
        elif ap and ap.get("match") == "close" and not s.get("confirmed"): cov = "close"
        elif ap and "apple-music" in subs: cov = "covered"
        else: cov = "only_you"
        c["albums"] += 1; c[cov] += 1
        plan = None
        if cov == "covered" and r.get("tier") in ("low", "ok"):
            plan = "stream" if s.get("mark") != "keep" else None       # low copy + on the subscription: no need to re-buy
        elif cov == "only_you" and r.get("tier") in ("low", "ok"):
            plan = "buy-or-keep"                                       # nobody streams it: your copy matters
        elif cov == "only_you":
            plan = "protect"                                           # good copy, not streamable: keep it backed up
        albums.append({"id": r["archive_folder"], "artist": r.get("artist"), "album": r.get("album"), "year": r.get("year"),
                       "tier": r.get("tier"), "coverage": cov, "apple": ap, "mark": s.get("mark"), "plan": plan,
                       "status": r["scan"]["status"]})
    checked = c["albums"] - c["unchecked"]
    films = 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % uiapi.INDEX_DB, uri=True, timeout=5)
        films = con.execute("SELECT COUNT(DISTINCT folder) FROM items WHERE type='video' AND nsfw=0 AND folder LIKE 'Videos/Movies%'").fetchone()[0]
        con.close()
    except Exception: pass
    return {"counts": c, "checked_pct": round(100 * checked / c["albums"]) if c["albums"] else 100,
            "covered_pct": round(100 * c["covered"] / checked) if checked else None,
            "subscriptions": [{"id": k, "name": v, "on": k in subs, "connected": k == "apple-music"} for k, v in SUBS.items()],
            "albums": albums, "films": films, "job": dict(rebuy.job),
            "plan": {k: sum(1 for a in albums if a["plan"] == k) for k in ("stream", "buy-or-keep", "protect")}}

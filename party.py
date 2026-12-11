"""Karaoke guests: a live song queue that guests join from their own phones (no app), and the host runs.

- The host (the owner, or a listener the owner gave the karaoke plugin) starts guests for one karaoke session. That
  makes a guest pass of its own kind ("karaoke") and a short code: guests scan the QR code on the karaoke screen or
  type the short address, and land on the guest page. The pass can only reach that page, the karaoke song search and
  the queue: nothing else in Arkstead, and never anything private (NSFW).
- Guests type a name once (their phone keeps it), search songs that have timed lyrics, tap Queue it, and see where
  they are. They can move or take off only their own songs, unless the host lets guests reorder everything. The host
  can reorder, skip, take off and lock everything, and set how many songs one guest may have waiting.
- The host's own Up next is the same queue, with or without guests: Play next, Add to queue and Queue the album
  (its songs with timed lyrics) go into it, and the host reorders, takes off and skips there.
- Ending karaoke for guests takes the pass back at once: every guest phone is signed out. The queue stays.
- People can also join just to cheer (no song): their taps make the characters dance, pop a saying onto the screen,
  or send confetti, hearts, a spotlight or a clap, and fill the crowd meter. Sayings come from a set list (no free
  typing), each person can cheer once every 3 s, and the host can turn any kind of cheer off. Cheers aren't kept: they
  live in memory for a minute so the karaoke screen and the TV can show them.
- Every host change (add, skip, take off, move, clear, lock, settings, end) is in the Audit log and in Decisions,
  where adds, skips, take-offs, moves and clearing can be undone. Guest changes aren't logged.

The queue lives in <archive>/_Plugin Files/<plugin>/Party/party.json (the plugin's own folder). Phones learn about
changes by asking with the last revision they saw; the answer waits up to 15 s for something to change."""
import json, os, secrets, threading, time, uuid

from paths import ARCHIVE

DEFAULTS = {"limit": 2, "locked": False, "guest_reorder": False, "overlay": True, "cheers": True, "cheer_off": []}
CHEER_KINDS = ("dance", "say", "confetti", "hearts", "spotlight", "clap")
SAYINGS = ("You've got this!", "Encore!", "Legend 🔥", "Key change!", "Bring it home!", "Goosebumps!", "Sing it!", "Wow!",
           "Again, again!", "Superstar ⭐")
AV_CHARS = ("ghost", "frog", "cat", "bunny", "octopus", "panda", "husky")
CHEER_EVERY = 3.0          # seconds between one person's cheers
CHEER_KEEP = 60.0          # how long a cheer stays for the screens to pick up
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_lock = threading.RLock()
_cond = threading.Condition(_lock)
_mem = {"pid": "karaoke", "d": None}
_cheers = []                 # [{id, at, kind, say, name, av}] newest last, in memory only
_last_cheer = {}            # guest key -> when they last cheered
_results = {}               # guest key -> {title, points, grade, badge, at}: how their last song went, in memory only
RESULT_KEEP = 30 * 60.0


def _file(pid): return os.path.join(ARCHIVE, "_Plugin Files", pid, "Party", "party.json")


def _blank(): return {"on": False, "rev": 0, "settings": dict(DEFAULTS), "queue": [], "now": None, "guests": {}, "done": []}


def _load(pid="karaoke"):
    if _mem["d"] is not None and _mem["pid"] == pid: return _mem["d"]
    try:
        with open(_file(pid)) as f: d = json.load(f)
    except (OSError, ValueError): d = _blank()
    d.setdefault("settings", dict(DEFAULTS))
    for k, v in DEFAULTS.items(): d["settings"].setdefault(k, v)
    _mem.update(pid=pid, d=d)
    return d


def _save(d, pid=None):
    pid = pid or _mem["pid"]
    d["rev"] = int(d.get("rev") or 0) + 1
    p = _file(pid); os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, p)
    _mem.update(pid=pid, d=d)
    _cond.notify_all()


def _now(): return time.time()


def _bump(d):
    """Wake the phones without writing anything (cheers aren't kept)."""
    d["rev"] = int(d.get("rev") or 0) + 1
    _cond.notify_all()


def _clean_av(av):
    av = av if isinstance(av, dict) else {}
    c = av.get("c") if av.get("c") in AV_CHARS else "ghost"
    try: hue = int(av.get("hue") or 0) % 360
    except (TypeError, ValueError): hue = 0
    acc = [str(a)[:20] for a in (av.get("acc") or [])[:3] if isinstance(a, str)]
    return {"c": c, "hue": hue, "acc": acc}


def _recent_cheers():
    cut = _now() - CHEER_KEEP
    _cheers[:] = [c for c in _cheers if c["at"] >= cut][-30:]
    return list(_cheers)


def _clean_name(x): return " ".join(str(x or "").split())[:30]


# ---------------------------------------------------------------- starting and ending
def start(pid, make_pass):
    """Turn guests on: make_pass() -> {"id", "token"} (a people.py pass of kind "karaoke")."""
    with _lock:
        d = _load(pid)
        if d.get("on"): return d
        p = make_pass()
        d.update(on=True, code="".join(secrets.choice(CODE_CHARS) for _ in range(5)), pass_id=p["id"], pass_token=p["token"],
                 started=_now(), guests={})
        _save(d, pid)
        return d


def end(revoke):
    """Turn guests off: revoke(pass_id) signs every guest phone out. The queue stays: it's the host's too."""
    with _lock:
        d = _load()
        if not d.get("on"): return d
        try: revoke(d.get("pass_id"))
        except Exception: pass
        kept = {"queue": d["queue"], "now": d["now"]}
        _cheers.clear(); _last_cheer.clear(); _results.clear()
        d.update(on=False, code=None, pass_id=None, pass_token=None, guests={})
        _save(d)
        return kept


def code_ok(code):
    d = _load()
    return bool(d.get("on") and code and secrets.compare_digest(str(code).upper(), d.get("code") or "-"))


def pass_token():
    d = _load(); return d.get("pass_token") if d.get("on") else None


# ---------------------------------------------------------------- what a phone sees
def view(key=None, host=False, since=None, wait=0):
    """The queue for one phone. With since (a revision it already has), waits up to `wait` s for a change."""
    with _lock:
        if since is not None and wait:
            end = _now() + min(float(wait), 20)
            while int(_load().get("rev") or 0) == int(since) and _now() < end: _cond.wait(end - _now())
        d = _load()
        s = d["settings"]
        out = {"on": bool(d.get("on")), "rev": d.get("rev", 0), "settings": dict(s), "code": d.get("code") if host else None,
               "cheer": {"on": bool(s.get("cheers")), "kinds": [k for k in CHEER_KINDS if k not in (s.get("cheer_off") or [])],
                         "sayings": list(SAYINGS)}, "server_now": _now()}
        if not out["on"] and not host: return out
        nw = d.get("now")
        left = max(0.0, (nw.get("secs") or 0) - (_now() - (nw.get("started") or _now()))) if nw else 0.0
        q, eta = [], left
        for i, e in enumerate(d["queue"]):
            mine = bool(key) and e["by"].get("key") == key
            q.append({"id": e["id"], "title": e["title"], "artist": e["artist"], "secs": e.get("secs") or 0, "who": e["by"].get("name") or "Guest",
                      "mine": mine, "host_added": bool(e["by"].get("host")), "pos": i + 1, "wait_min": round(eta / 60),
                      "can_move": host or (not s["locked"] and (mine or s["guest_reorder"])), "can_remove": host or mine,
                      "path": e["path"] if host else None})
            eta += (e.get("secs") or 210) + 20
        out["queue"] = q
        av_of = lambda e: (d["guests"].get(e["by"].get("key")) or {}).get("av") if e["by"].get("key") else None
        for i, e in enumerate(d["queue"]): q[i]["av"] = av_of(e)
        out["now"] = {"id": nw["id"], "title": nw["title"], "artist": nw["artist"], "who": nw["by"].get("name") or "Guest",
                      "mine": bool(key) and nw["by"].get("key") == key, "path": nw["path"] if host else None, "left": round(left), "av": av_of(nw)} if nw else None
        if key and not host:
            g = d["guests"].get(key) or {}
            n = sum(1 for e in d["queue"] if e["by"].get("key") == key)
            out["me"] = {"name": g.get("name") or "", "waiting": n, "limit": s["limit"], "can_add": not s["locked"] and n < s["limit"],
                         "cheer_only": bool(g.get("cheer_only")), "cheer_in": max(0.0, round(CHEER_EVERY - (_now() - _last_cheer.get(key, 0)), 1))}
            r = _results.get(key)
            if r and _now() - r["at"] < RESULT_KEEP: out["me"]["last"] = r
        if host:
            out["guests"] = [{"name": g.get("name") or "Guest", "seen": g.get("seen"), "waiting": sum(1 for e in d["queue"] if e["by"].get("key") == k),
                              "cheer_only": bool(g.get("cheer_only"))} for k, g in d["guests"].items()]
            out["cheers"] = _recent_cheers()
            out["done"] = d.get("done", [])[-10:]
        return out


# ---------------------------------------------------------------- changes
def _find(d, eid):
    for i, e in enumerate(d["queue"]):
        if e["id"] == eid: return i, e
    raise LookupError("That song isn't in the queue any more.")


def _move(d, eid, to):
    i, e = _find(d, eid)
    to = max(0, min(int(to), len(d["queue"]) - 1))
    d["queue"].pop(i); d["queue"].insert(to, e)
    return i, to, e


def guest(key, action, b, song_ok):
    """A guest's change. song_ok(path) -> {path, title, artist, secs} for a song guests may sing, or raises."""
    with _lock:
        d = _load()
        if not d.get("on"): raise PermissionError("Karaoke for guests has ended.")
        s = d["settings"]
        g = d["guests"].setdefault(key, {"name": "", "seen": _now()})
        g["seen"] = _now()
        if b.get("name"): g["name"] = _clean_name(b["name"])
        if "cheer_only" in b: g["cheer_only"] = bool(b.get("cheer_only"))
        if "av" in b: g["av"] = _clean_av(b.get("av"))
        if action == "hello": _save(d); return {"ok": True}
        if not g.get("name"): raise ValueError("Type your name first.")
        if action == "cheer":
            kind = str(b.get("kind") or "")
            if kind not in CHEER_KINDS: raise ValueError("unknown cheer")
            if not s.get("cheers"): raise PermissionError("The host has turned cheers off for now.")
            if kind in (s.get("cheer_off") or []): raise PermissionError("The host has turned that cheer off for now.")
            wait = CHEER_EVERY - (_now() - _last_cheer.get(key, 0))
            if wait > 0: raise PermissionError("Cheer again in %d s." % max(1, round(wait)))
            say = None
            if kind == "say":
                try: say = SAYINGS[int(b.get("say"))]
                except (TypeError, ValueError, IndexError): raise ValueError("pick a saying")
            _last_cheer[key] = _now()
            _cheers.append({"id": uuid.uuid4().hex[:10], "at": _now(), "kind": kind, "say": say, "name": g["name"], "av": g.get("av") or _clean_av(None)})
            _recent_cheers(); _bump(d)
            return {"ok": True, "again_in": CHEER_EVERY}
        if action == "add":
            if s["locked"]: raise PermissionError("The host has locked the queue for now.")
            n = sum(1 for e in d["queue"] if e["by"].get("key") == key)
            if n >= s["limit"]: raise PermissionError("You have %d song%s waiting, the most for now. Queue it comes back when one is sung." % (n, "" if n == 1 else "s"))
            sg = song_ok(b.get("path"))
            d["queue"].append(dict(sg, id=uuid.uuid4().hex[:10], by={"key": key, "name": g["name"]}, at=_now()))
        elif action in ("up", "down"):
            if s["locked"]: raise PermissionError("The host has locked the queue for now.")
            i, e = _find(d, b.get("id"))
            if e["by"].get("key") != key and not s["guest_reorder"]: raise PermissionError("You can only move your own songs.")
            _move(d, e["id"], i + (-1 if action == "up" else 1))
        elif action == "remove":
            i, e = _find(d, b.get("id"))
            if e["by"].get("key") != key: raise PermissionError("You can only take off your own songs.")
            d["queue"].pop(i)
        else: raise ValueError("unknown change")
        _save(d)
        return {"ok": True}


def host(action, b, song_ok, log):
    """A host's change. log(title, did, undo) records it (Audit + Decisions) and returns the decision id."""
    with _lock:
        d = _load()
        s = d["settings"]
        if action == "add":
            # one song (path) or several (paths: an album's karaoke songs, in order); next: Play next (at the top)
            paths = [str(x) for x in (b.get("paths") or [b.get("path")])][:200]
            who = {"key": "host", "name": _clean_name(b.get("name")) or "Host", "host": True}
            new, bad = [], 0
            for x in paths:
                try: new.append(dict(song_ok(x), id=uuid.uuid4().hex[:10], by=dict(who), at=_now()))
                except ValueError:
                    bad += 1
                    if len(paths) == 1: raise
            if not new: raise ValueError("None of those songs can be sung here (they need timed lyrics).")
            if b.get("next"): d["queue"][0:0] = new
            else: d["queue"].extend(new)
            _save(d)
            what = "“%s”" % new[0]["title"] if len(new) == 1 else "%d songs from “%s”" % (len(new), _clean_name(b.get("album")) or new[0]["title"])
            did = log("Queue: %s added%s" % (what, " to play next" if b.get("next") else ""), "added to the karaoke queue",
                      {"op": "take-off", "ids": [e["id"] for e in new]})
            return {"ok": True, "added": len(new), "skipped": bad, "decision": did}
        if action == "clear":
            was = list(d["queue"])
            if not was: return {"ok": True}
            d["queue"] = []; _save(d)
            did = log("Queue: cleared (%d song%s)" % (len(was), "" if len(was) == 1 else "s"), "the karaoke queue was cleared", {"op": "put-all", "entries": was})
            return {"ok": True, "decision": did}
        if action in ("up", "down", "move"):
            i, e = _find(d, b.get("id"))
            to = int(b.get("to")) if action == "move" else i + (-1 if action == "up" else 1)
            i, to, e = _move(d, e["id"], to)
            _save(d)
            if i != to: log("Queue: “%s” (%s) moved from %d to %d" % (e["title"], e["by"].get("name"), i + 1, to + 1), "moved in the karaoke queue",
                            {"op": "move", "id": e["id"], "pos": i})
            return {"ok": True}
        if action == "remove":
            i, e = _find(d, b.get("id"))
            d["queue"].pop(i); _save(d)
            did = log("Queue: “%s” (%s) taken off" % (e["title"], e["by"].get("name")), "taken off the karaoke queue", {"op": "put-back", "entry": e, "pos": i})
            return {"ok": True, "decision": did}
        if action in ("next", "skip"):
            # next: the song that was on has ended (not logged). skip: the host skips what's on now (logged, undoable).
            was = d.get("now")
            if action == "skip" and b.get("id") and (not was or was["id"] != b.get("id")):
                i, e = _find(d, b.get("id")); d["queue"].pop(i); _save(d)
                did = log("Queue: “%s” (%s) skipped" % (e["title"], e["by"].get("name")), "skipped in the karaoke queue", {"op": "put-back", "entry": e, "pos": i})
                return {"ok": True, "now": d.get("now"), "decision": did}
            if was: d.setdefault("done", []).append({"id": was["id"], "key": was["by"].get("key"), "title": was["title"], "who": was["by"].get("name"), "at": _now(), "skipped": action == "skip"})
            d["done"] = d["done"][-30:]
            nxt = d["queue"].pop(0) if d["queue"] else None
            if nxt: nxt["started"] = _now()
            d["now"] = nxt
            _save(d)
            did = None
            if action == "skip" and was:
                did = log("Queue: “%s” (%s) skipped while on" % (was["title"], was["by"].get("name")), "skipped in the karaoke queue",
                          {"op": "put-back", "entry": {k: v for k, v in was.items() if k != "started"}, "pos": 0})
            return {"ok": True, "now": nxt, "decision": did}
        if action == "result":
            # how a guest's song went, for their phone ("After your song"): the song that's on, or one just finished
            eid = str(b.get("id") or "")
            nw = d.get("now") or {}
            if nw.get("id") == eid: hit, title = (nw.get("by") or {}).get("key"), nw.get("title")
            else:
                x = next((x for x in reversed(d.get("done") or []) if x.get("id") == eid), {})
                hit, title = x.get("key"), x.get("title")
            if not hit: return {"ok": False}
            pts = b.get("points")
            _results[hit] = {"title": str(title or b.get("title") or "")[:120], "points": int(pts) if isinstance(pts, (int, float)) else None,
                             "grade": str(b.get("grade") or "")[:2], "badge": str(b.get("badge") or "")[:60], "at": _now()}
            _bump(d)
            return {"ok": True}
        if action == "settings":
            before = dict(s)
            if "limit" in b: s["limit"] = max(1, min(10, int(b["limit"])))
            for k in ("locked", "guest_reorder", "overlay", "cheers"):
                if k in b: s[k] = bool(b[k])
            if "cheer_off" in b: s["cheer_off"] = [k for k in CHEER_KINDS if k in (b.get("cheer_off") or [])]
            if s != before:
                _save(d)
                ch = ", ".join("%s %s → %s" % (k, before[k], s[k]) for k in s if s[k] != before.get(k))
                log("Karaoke guests: " + ch, "karaoke guest settings changed", {"op": "settings", "before": before})
            return {"ok": True, "settings": s}
        raise ValueError("unknown change")


def undo(u):
    """Undo a logged host change (from Decisions)."""
    with _lock:
        d = _load()
        if u.get("op") == "put-back":
            e = u["entry"]
            if any(x["id"] == e["id"] for x in d["queue"]): raise ValueError("it's in the queue already")
            d["queue"].insert(max(0, min(int(u.get("pos") or 0), len(d["queue"]))), e); _save(d)
            return "“%s” is back in the karaoke queue" % e["title"]
        if u.get("op") == "take-off":
            ids = set(u.get("ids") or [])
            n = len(d["queue"]); d["queue"] = [e for e in d["queue"] if e["id"] not in ids]
            if len(d["queue"]) == n: raise ValueError("those songs aren't in the queue any more")
            _save(d); return "Taken off the karaoke queue again (%d)" % (n - len(d["queue"]))
        if u.get("op") == "put-all":
            have = {e["id"] for e in d["queue"]}
            back = [e for e in u.get("entries") or [] if e["id"] not in have]
            d["queue"] = back + d["queue"]; _save(d)
            return "%d song%s back in the karaoke queue" % (len(back), "" if len(back) == 1 else "s")
        if u.get("op") == "move":
            _move(d, u["id"], int(u["pos"])); _save(d)
            return "Moved back to where it was"
        if u.get("op") == "settings":
            d["settings"].update(u["before"]); _save(d)
            return "Karaoke guest settings put back"
        raise ValueError("this can't be undone")


def overlay():
    """The Up next lines for the TV video and the TV page."""
    d = _load()
    if not d["settings"].get("overlay") or not (d.get("on") or d["queue"]): return None
    return {"next": ["%s — %s" % (e["by"].get("name") or "Guest", e["title"]) for e in d["queue"][:3]], "code": d.get("code") if d.get("on") else None,
            "avs": [(d["guests"].get(e["by"].get("key")) or {}).get("av") if e["by"].get("key") else None for e in d["queue"][:3]]}

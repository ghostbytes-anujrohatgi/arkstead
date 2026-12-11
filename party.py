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
- Every host change (add, skip, take off, move, clear, lock, settings, end) is in the Audit log and in Decisions,
  where adds, skips, take-offs, moves and clearing can be undone. Guest changes aren't logged.

The queue lives in <archive>/_Plugin Files/<plugin>/Party/party.json (the plugin's own folder). Phones learn about
changes by asking with the last revision they saw; the answer waits up to 15 s for something to change."""
import json, os, secrets, threading, time, uuid

from paths import ARCHIVE

DEFAULTS = {"limit": 2, "locked": False, "guest_reorder": False, "overlay": True}
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_lock = threading.RLock()
_cond = threading.Condition(_lock)
_mem = {"pid": "karaoke", "d": None}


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
        out = {"on": bool(d.get("on")), "rev": d.get("rev", 0), "settings": dict(s), "code": d.get("code") if host else None}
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
        out["now"] = {"id": nw["id"], "title": nw["title"], "artist": nw["artist"], "who": nw["by"].get("name") or "Guest",
                      "mine": bool(key) and nw["by"].get("key") == key, "path": nw["path"] if host else None, "left": round(left)} if nw else None
        if key and not host:
            g = d["guests"].get(key) or {}
            n = sum(1 for e in d["queue"] if e["by"].get("key") == key)
            out["me"] = {"name": g.get("name") or "", "waiting": n, "limit": s["limit"], "can_add": not s["locked"] and n < s["limit"]}
        if host:
            out["guests"] = [{"name": g.get("name") or "Guest", "seen": g.get("seen"), "waiting": sum(1 for e in d["queue"] if e["by"].get("key") == k)}
                             for k, g in d["guests"].items()]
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
        if action == "hello": _save(d); return {"ok": True}
        if not g.get("name"): raise ValueError("Type your name first.")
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
            if was: d.setdefault("done", []).append({"title": was["title"], "who": was["by"].get("name"), "at": _now(), "skipped": action == "skip"})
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
        if action == "settings":
            before = dict(s)
            if "limit" in b: s["limit"] = max(1, min(10, int(b["limit"])))
            for k in ("locked", "guest_reorder", "overlay"):
                if k in b: s[k] = bool(b[k])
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
    return {"next": ["%s — %s" % (e["by"].get("name") or "Guest", e["title"]) for e in d["queue"][:3]], "code": d.get("code") if d.get("on") else None}

"""Studio's server part: keeps each session's notes (tracks, takes, markers, mixes) as session.json in
_Plugin Files/studio/Sessions/<id>/. The sound itself is recorded and mixed by Arkstead (audio:record) into
Sessions/<id>/Takes and Sessions/<id>/Mixes. Runs sandboxed: it can write only to its own folder."""
import datetime as dt, json, os, re, uuid

ID = re.compile(r"^[0-9]{8}-[0-9a-f]{6}$")


def register(api):
    root = os.path.join(api.own_dir, "Sessions")

    def folder(sid):
        sid = sid[0] if isinstance(sid, list) else sid
        if not ID.match(str(sid or "")): raise ValueError("unknown session")
        return os.path.join(root, sid)

    def load(sid):
        try:
            with open(os.path.join(folder(sid), "session.json"), encoding="utf-8") as f: return json.load(f)
        except FileNotFoundError:
            raise ValueError("that session isn't there any more (set aside?)")

    def save(s):
        d = folder(s["id"]); os.makedirs(d, exist_ok=True)
        s["updated"] = dt.datetime.now().isoformat(timespec="seconds")
        tmp = os.path.join(d, "session.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f: json.dump(s, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(d, "session.json"))
        return s

    def present(sid):
        """Which of its sound files are there (one set aside and put back from Decisions shows again)."""
        out, d = [], folder(sid)
        for sub in ("Takes", "Mixes"):
            try: out += ["Sessions/%s/%s/%s" % (os.path.basename(d), sub, n) for n in os.listdir(os.path.join(d, sub)) if n.endswith(".flac")]
            except FileNotFoundError: pass
        return out

    def sessions(a):
        out = []
        try: names = sorted(os.listdir(root), reverse=True)
        except FileNotFoundError: return {"sessions": out}
        for n in names:
            if not ID.match(n): continue
            try: s = load(n)
            except Exception: continue
            out.append({"id": s["id"], "name": s.get("name"), "artist": s.get("artist"), "created": s.get("created"), "updated": s.get("updated"),
                        "tracks": len(s.get("tracks") or []), "takes": len([t for t in s.get("takes") or [] if not t.get("aside")]),
                        "mixes": len([m for m in s.get("mixes") or [] if not m.get("aside")])})
        out.sort(key=lambda x: x.get("updated") or "", reverse=True)
        return {"sessions": out}

    def session(a):
        s = load((a or {}).get("id"))
        s["present"] = present(s["id"])
        return s

    def new(b):
        sid = dt.datetime.now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6]
        now = dt.datetime.now()
        s = {"id": sid, "name": str((b or {}).get("name") or "").strip()[:80] or now.strftime("Session %Y-%m-%d %H.%M"),
             "artist": str((b or {}).get("artist") or "").strip()[:80], "created": now.isoformat(timespec="seconds"),
             "device": (b or {}).get("device"), "bpm": 100, "click": False, "countin": 1, "latency": 0,
             "tracks": [{"id": "t1", "name": "Track 1", "inputs": [0], "armed": True, "gain": 0, "pan": 0, "mute": False, "solo": False, "take": None}],
             "takes": [], "markers": [], "mixes": []}
        return save(s)

    def put(b):
        s = (b or {}).get("session")
        if not isinstance(s, dict): raise ValueError("no session")
        old = load(s.get("id"))
        if len(json.dumps(s)) > 4 << 20: raise ValueError("that session is too big to save")
        s.pop("present", None)
        s["id"], s["created"] = old["id"], old.get("created")
        return {"updated": save(s)["updated"]}

    api.get("sessions", sessions)
    api.get("session", session)
    api.post("new", new)
    api.post("save", put)

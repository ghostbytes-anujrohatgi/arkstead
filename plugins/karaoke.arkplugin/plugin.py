"""Karaoke's server part: keeps its notes in _Plugin Files/karaoke/ and nowhere else (it runs sandboxed).

  settings.json            lines in focus, word size, scoring on/off, the singers (names, colours, avatars, mics, delays)
  Tunes/<key>.json         the notes to sing for a song, worked out once by the page from the song itself
  Runs/<key>/<id>.json     every scored performance: each singer's pitch trace, notes hit, accuracy, pitch, timing.
                           These are the exports: practice mode plays one back as a "ghost".

<key> is a short hash of the song's path in the library, so file names never carry a path."""
import datetime as dt, hashlib, json, os, re, uuid

RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
MAX_BODY = 3 << 20


def register(api):
    own = api.own_dir

    def one(a, k, default=""):
        v = (a or {}).get(k, default)
        return v[0] if isinstance(v, list) else v

    def key_of(path):
        path = str(path or "").strip("/")
        if not path: raise ValueError("which song?")
        return hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]

    def read(p, default=None):
        try:
            with open(p, encoding="utf-8") as f: return json.load(f)
        except (FileNotFoundError, ValueError): return default

    def write(p, data):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(body) > MAX_BODY: raise ValueError("that's too big to keep")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: f.write(body)
        os.replace(tmp, p)

    # ------------------------------------------------------------ settings
    def get_settings(a): return read(os.path.join(own, "settings.json"), {}) or {}

    def set_settings(b):
        cur = get_settings(None)
        for k, v in (b or {}).items():
            if k in ("focus", "size", "score", "singers", "ghost", "tolerance", "chars", "sound"): cur[k] = v
            elif k == "theme" and v in ("calm", "neon", "stage", "arcade"): cur[k] = v
            elif k == "bg" and v in ("auto", "theme", "cover", "viz", "video", "plain"): cur[k] = v
        write(os.path.join(own, "settings.json"), cur)
        return cur

    # ------------------------------------------------------------ tunes
    def get_tune(a):
        t = read(os.path.join(own, "Tunes", key_of(one(a, "path")) + ".json"))
        return {"tune": t}

    def set_tune(b):
        b = b or {}
        notes = b.get("notes")
        if not isinstance(notes, list): raise ValueError("no notes")
        t = {"v": int(b.get("v") or 1), "path": str(b.get("path") or ""), "title": str(b.get("title") or "")[:200],
             "artist": str(b.get("artist") or "")[:200], "made": dt.datetime.now().isoformat(timespec="seconds"),
             "method": str(b.get("method") or "")[:200], "notes": notes[:20000]}
        write(os.path.join(own, "Tunes", key_of(b.get("path")) + ".json"), t)
        return {"ok": True, "notes": len(t["notes"])}

    # ------------------------------------------------------------ runs
    def run_dir(path): return os.path.join(own, "Runs", key_of(path))

    def summary(r):
        return {k: r.get(k) for k in ("id", "singer", "color", "when", "accuracy", "pitch", "timing", "hit", "notes", "streak", "score", "stars", "lines", "practice", "ghost")}

    def runs(a):
        d, out = run_dir(one(a, "path")), []
        try: names = sorted(os.listdir(d), reverse=True)
        except FileNotFoundError: names = []
        for n in names:
            if not n.endswith(".json") or not RUN_ID.match(n[:-5]): continue
            r = read(os.path.join(d, n))
            if r and not r.get("sung"): out.append(summary(r))
        return {"runs": out}

    def run(a):
        rid = str(one(a, "id"))
        if not RUN_ID.match(rid): raise ValueError("unknown run")
        r = read(os.path.join(run_dir(one(a, "path")), rid + ".json"))
        if not r: raise ValueError("that run isn't there any more")
        return r

    def save_run(b):
        b = b or {}
        now = dt.datetime.now()
        rid = now.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        r = {"id": rid, "v": 1, "when": now.isoformat(timespec="seconds"), "path": str(b.get("path") or ""),
             "title": str(b.get("title") or "")[:200], "artist": str(b.get("artist") or "")[:200]}
        for k in ("singer", "color", "mic"): r[k] = str(b.get(k) or "")[:80]
        for k in ("accuracy", "pitch", "timing", "hit", "notes", "streak", "score", "stars", "lines", "delay", "step", "t0"):
            v = b.get(k)
            r[k] = v if isinstance(v, (int, float)) else None
        r["practice"] = bool(b.get("practice")); r["ghost"] = str(b.get("ghost") or "")[:40]
        from_av = b.get("avatar") if isinstance(b.get("avatar"), dict) else {}
        r["avatar"] = {"c": str(from_av.get("c") or "")[:20], "hue": int(from_av.get("hue") or 0) % 360 if isinstance(from_av.get("hue"), (int, float)) else 0,
                       "acc": [str(a)[:20] for a in (from_av.get("acc") or [])[:3] if isinstance(a, str)]}
        trace = b.get("trace")
        if not isinstance(trace, list): raise ValueError("no trace")
        r["trace"] = [x if isinstance(x, (int, float)) or x is None else None for x in trace[:200000]]
        marks = b.get("marks")
        r["marks"] = [m for m in marks[:20000] if isinstance(m, list)] if isinstance(marks, list) else []
        write(os.path.join(run_dir(r["path"]), rid + ".json"), r)
        return summary(r)

    def save_sung(b):
        """Singers without a mic sang a song: one small record each (no score), so tonight's leaderboard has them."""
        b = b or {}
        now = dt.datetime.now()
        n = 0
        for g in (b.get("singers") or [])[:6]:
            if not isinstance(g, dict): continue
            rid = now.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            av = g.get("avatar") if isinstance(g.get("avatar"), dict) else {}
            r = {"id": rid, "v": 1, "sung": True, "when": now.isoformat(timespec="seconds"), "path": str(b.get("path") or ""),
                 "title": str(b.get("title") or "")[:200], "artist": str(b.get("artist") or "")[:200],
                 "singer": str(g.get("name") or "")[:80], "color": str(g.get("color") or "")[:20], "score": None, "practice": False,
                 "cheers": int(g.get("cheers") or 0) if isinstance(g.get("cheers"), (int, float)) else 0,
                 "avatar": {"c": str(av.get("c") or "")[:20], "hue": int(av.get("hue") or 0) % 360 if isinstance(av.get("hue"), (int, float)) else 0,
                            "acc": [str(a)[:20] for a in (av.get("acc") or [])[:3] if isinstance(a, str)]}}
            if not r["singer"] or not r["path"]: continue
            write(os.path.join(run_dir(r["path"]), rid + ".json"), r); n += 1
        return {"ok": True, "kept": n}

    api.post("sung", save_sung)

    # ------------------------------------------------------------ tonight (the end-of-night leaderboard)
    def tonight(a):
        """Every scored run (not practice) of tonight: runs a day back at most, and only the latest stretch without
        a break of 3 hours or more. Run file names start with their date and time, so old runs aren't opened."""
        now = dt.datetime.now()
        cut = (now - dt.timedelta(hours=24)).strftime("%Y%m%d-%H%M%S")
        found = []
        root = os.path.join(own, "Runs")
        try: keys = os.listdir(root)
        except FileNotFoundError: keys = []
        for k in keys:
            try: names = os.listdir(os.path.join(root, k))
            except (NotADirectoryError, FileNotFoundError): continue
            for n in names:
                if n.endswith(".json") and RUN_ID.match(n[:-5]) and n[:15] >= cut: found.append((n[:-5], os.path.join(root, k, n)))
        found.sort(reverse=True)
        out, last = [], None
        for rid, p in found:
            t = dt.datetime.strptime(rid[:15], "%Y%m%d-%H%M%S")
            if last is not None and (last - t).total_seconds() >= 3 * 3600: break
            last = t
            r = read(p)
            if not r or r.get("practice") or not (r.get("sung") or isinstance(r.get("score"), (int, float))): continue
            out.append({k: r.get(k) for k in ("id", "when", "singer", "color", "avatar", "title", "artist", "score", "accuracy", "pitch", "streak", "stars", "lines", "sung", "cheers")})
        out.reverse()
        return {"runs": out}

    api.get("tonight", tonight)
    api.get("settings", get_settings)
    api.post("settings", set_settings)
    api.get("tune", get_tune)
    api.post("tune", set_tune)
    api.get("runs", runs)
    api.get("run", run)
    api.post("run", save_run)

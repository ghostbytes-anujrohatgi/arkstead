"""The DJ plugin's server part. Runs sandboxed: it can write only to _Plugin Files/dj/.

- dj.db: what the page worked out about each song (BPM, where the first beat is, key, loudness) and what you set
  (corrected BPM, beat grid or key, hot cues, loops). Only here: never in the song's tags or anywhere else.
- Mixes/: recorded mixes. The page sends the sound in pieces while you record (16-bit WAV); when you stop, Arkstead
  turns it into FLAC and the WAV goes. Each mix keeps a cue sheet of the songs played.
Songs are known by their path in the library plus their size (a changed file is worked out again)."""
import base64, datetime as dt, json, os, re, sqlite3, struct, threading, uuid

FIELDS = ("bpm", "beat0", "key", "camelot", "loud", "secs")
USER = ("bpm", "beat0", "key", "camelot")


def register(api):
    own = api.own_dir
    dbp = os.path.join(own, "dj.db")
    mixdir = os.path.join(own, "Mixes")
    lock = threading.Lock()
    recs = {}                                                  # recording id -> {f, bytes, rate, name}

    def db():
        os.makedirs(own, exist_ok=True)
        c = sqlite3.connect(dbp, timeout=20); c.row_factory = sqlite3.Row
        c.execute("""CREATE TABLE IF NOT EXISTS songs(path TEXT PRIMARY KEY, size INT, title TEXT, artist TEXT, album TEXT,
                     bpm REAL, beat0 REAL, key TEXT, camelot TEXT, loud REAL, secs REAL, analysed TEXT,
                     user TEXT DEFAULT '{}', cues TEXT DEFAULT '[]', loops TEXT DEFAULT '[]', played INT DEFAULT 0, last_played TEXT)""")
        c.execute("CREATE TABLE IF NOT EXISTS consoles(id TEXT PRIMARY KEY, form TEXT, data TEXT, saved TEXT)")
        return c

    def row(r):
        if not r: return None
        d = dict(r)
        u = json.loads(d.pop("user") or "{}")
        d["auto"] = {k: d.get(k) for k in USER}
        d.update({k: v for k, v in u.items() if k in USER})     # what you set wins over what was worked out
        d["user"] = sorted(u)
        d["cues"] = json.loads(d.get("cues") or "[]"); d["loops"] = json.loads(d.get("loops") or "[]")
        return d

    def info(a):
        paths = (a or {}).get("path") or []
        if isinstance(paths, str): paths = [paths]
        paths = [p for x in paths for p in str(x).split("\n") if p]      # one per line: a list in a GET arrives as one string
        c = db()
        try:
            out = {}
            for i in range(0, len(paths), 400):
                chunk = paths[i:i + 400]
                for r in c.execute("SELECT * FROM songs WHERE path IN (%s)" % ",".join("?" * len(chunk)), chunk): out[r["path"]] = row(r)
            return {"songs": out}
        finally: c.close()

    def analysed(a):
        q = str(((a or {}).get("q") or [""])[0] if isinstance((a or {}).get("q"), list) else (a or {}).get("q") or "").strip().lower()
        c = db()
        try:
            rows = [row(r) for r in c.execute("SELECT * FROM songs WHERE bpm IS NOT NULL ORDER BY COALESCE(last_played, analysed) DESC LIMIT 2000")]
        finally: c.close()
        if q: rows = [r for r in rows if q in " ".join(str(r.get(k) or "") for k in ("title", "artist", "album")).lower()]
        return {"songs": rows[:500]}

    def save_analysis(b):
        p = str(b.get("path") or "")
        if not p: raise ValueError("no song")
        vals = {k: b.get(k) for k in FIELDS}
        c = db()
        try:
            with c:
                c.execute("INSERT INTO songs(path) VALUES(?) ON CONFLICT(path) DO NOTHING", (p,))
                c.execute("UPDATE songs SET size=?, title=?, artist=?, album=?, bpm=?, beat0=?, key=?, camelot=?, loud=?, secs=?, analysed=? WHERE path=?",
                          (b.get("size"), b.get("title"), b.get("artist"), b.get("album"), vals["bpm"], vals["beat0"], vals["key"], vals["camelot"],
                           vals["loud"], vals["secs"], dt.datetime.now().isoformat(timespec="seconds"), p))
            return row(c.execute("SELECT * FROM songs WHERE path=?", (p,)).fetchone())
        finally: c.close()

    def setv(b):
        """Your corrections (bpm, beat0, key: null puts back what was worked out), hot cues, loops, or a play."""
        p = str(b.get("path") or "")
        c = db()
        try:
            r = c.execute("SELECT * FROM songs WHERE path=?", (p,)).fetchone()
            if not r: raise ValueError("work out that song first")
            u = json.loads(r["user"] or "{}")
            for k in USER:
                if k in b:
                    if b[k] is None: u.pop(k, None)
                    else: u[k] = b[k]
            with c:
                c.execute("UPDATE songs SET user=? WHERE path=?", (json.dumps(u), p))
                if "cues" in b: c.execute("UPDATE songs SET cues=? WHERE path=?", (json.dumps(b["cues"][:8]), p))
                if "loops" in b: c.execute("UPDATE songs SET loops=? WHERE path=?", (json.dumps(b["loops"][:8]), p))
                if b.get("played"): c.execute("UPDATE songs SET played=played+1, last_played=? WHERE path=?", (dt.datetime.now().isoformat(timespec="seconds"), p))
            return row(c.execute("SELECT * FROM songs WHERE path=?", (p,)).fetchone())
        finally: c.close()

    # ---------------------------------------------------------------- recording the mix
    def mixes_file(): return os.path.join(mixdir, "mixes.json")

    def load_mixes():
        try:
            with open(mixes_file(), encoding="utf-8") as f: return json.load(f)
        except FileNotFoundError: return []

    def save_mixes(ms):
        os.makedirs(mixdir, exist_ok=True)
        tmp = mixes_file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(ms, f, ensure_ascii=False)
        os.replace(tmp, mixes_file())

    def header(rate, nbytes):
        return b"RIFF" + struct.pack("<I", 36 + nbytes) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16) + b"data" + struct.pack("<I", nbytes)

    def rec_start(b):
        os.makedirs(mixdir, exist_ok=True)
        rid = uuid.uuid4().hex[:10]; rate = int(b.get("rate") or 48000)
        stamp = dt.datetime.now()
        name = re.sub(r"[^\w .,()&'+-]+", "", str(b.get("name") or ""), flags=re.U).strip()[:80] or stamp.strftime("Mix %Y-%m-%d %H.%M")
        taken = {m["name"] for m in load_mixes()} | {r["name"] for r in recs.values()}
        base, n = name, 2
        while name in taken or os.path.exists(os.path.join(mixdir, name + ".flac")): name = "%s (%d)" % (base, n); n += 1
        path = os.path.join(mixdir, "%s.rec.wav" % rid)
        f = open(path, "wb"); f.write(header(rate, 0))
        with lock: recs[rid] = {"f": f, "bytes": 0, "rate": rate, "name": name, "path": path, "seq": 0, "started": stamp.isoformat(timespec="seconds")}
        return {"id": rid, "name": name}

    def rec_chunk(b):
        r = recs.get(str(b.get("id") or ""))
        if not r: raise ValueError("that recording isn't running")
        if int(b.get("seq") or 0) != r["seq"]: raise ValueError("a piece of the recording went missing")
        data = base64.b64decode(b.get("data") or "")
        with lock:
            r["f"].write(data); r["bytes"] += len(data); r["seq"] += 1
        return {"bytes": r["bytes"]}

    def rec_stop(b):
        rid = str(b.get("id") or "")
        with lock: r = recs.pop(rid, None)
        if not r: raise ValueError("that recording isn't running")
        f = r["f"]; f.seek(0); f.write(header(r["rate"], r["bytes"])); f.close()
        secs = r["bytes"] / (r["rate"] * 4)
        cues = [x for x in (b.get("cues") or []) if isinstance(x, dict)][:500]
        m = {"id": rid, "name": r["name"], "wav": os.path.relpath(r["path"], own), "rate": r["rate"], "secs": round(secs, 2),
             "started": r["started"], "cues": cues, "file": None}
        ms = load_mixes(); ms.insert(0, m); save_mixes(ms)
        return m

    def rec_done(b):
        """Arkstead turned the WAV into FLAC: keep the FLAC, write its cue sheet, drop the WAV."""
        ms = load_mixes(); m = next((x for x in ms if x["id"] == b.get("id")), None)
        if not m: raise ValueError("unknown mix")
        flac = str(b.get("file") or "")
        if not flac.startswith("Mixes/") or not os.path.isfile(os.path.join(own, flac)): raise ValueError("the FLAC isn't there")
        m["file"] = flac
        cue = os.path.splitext(os.path.join(own, flac))[0] + ".cue"
        lines = ['TITLE "%s"' % m["name"].replace('"', "'"), 'FILE "%s" WAVE' % os.path.basename(flac)]
        for i, x in enumerate(m["cues"], 1):
            t = max(0.0, float(x.get("t") or 0)); mm, ss = int(t // 60), int(t % 60); ff = int((t - int(t)) * 75)
            lines += ["  TRACK %02d AUDIO" % i, '    TITLE "%s"' % str(x.get("title") or "").replace('"', "'"),
                      '    PERFORMER "%s"' % str(x.get("artist") or "").replace('"', "'"), "    INDEX 01 %02d:%02d:%02d" % (mm, ss, ff)]
        with open(cue, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
        try: os.remove(os.path.join(own, m["wav"]))
        except OSError: pass
        m["wav"] = None; m["cue"] = os.path.relpath(cue, own)
        save_mixes(ms)
        return m

    def mix_set(b):
        ms = load_mixes(); m = next((x for x in ms if x["id"] == b.get("id")), None)
        if not m: raise ValueError("unknown mix")
        for k in ("published", "aside"):
            if k in b: m[k] = b[k]
        save_mixes(ms); return m

    def mixes(a):
        ms = load_mixes(); changed = False
        names = {m["name"] for m in ms if m.get("file")}
        for m in ms:
            m["missing"] = bool(m.get("file")) and not os.path.isfile(os.path.join(own, m["file"]))
            if not m.get("file") and m.get("wav"):          # not finished: make sure Finish can use its name
                if not os.path.isfile(os.path.join(own, m["wav"])): m["wav"] = None; changed = True; continue
                base, n = m["name"], 2
                while m["name"] in names or os.path.exists(os.path.join(mixdir, m["name"] + ".flac")): m["name"] = "%s (%d)" % (base, n); n += 1; changed = True
                names.add(m["name"])
        if changed: save_mixes([{k: v for k, v in m.items() if k != "missing"} for m in ms])
        return {"mixes": ms}

    FORMS = ("desktop", "ipad", "duo", "phone")

    def consoles(a):
        """Your consoles (the layouts built in the console builder), one list for every screen."""
        with lock, db() as c:
            return {"consoles": [json.loads(r["data"]) for r in c.execute("SELECT data FROM consoles ORDER BY saved")]}

    def console_save(b):
        x = b.get("console") or {}
        cid = str(x.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", cid): raise ValueError("a console needs an id")
        if x.get("form") not in FORMS: raise ValueError("unknown screen: pick desktop, ipad, duo or phone")
        if not isinstance(x.get("lay"), list): raise ValueError("a console needs its modules (lay)")
        keep = {k: x[k] for k in ("id", "name", "form", "theme", "pack", "lay", "dcol", "decks", "text", "last") if x.get(k) is not None}
        keep["name"] = str(keep.get("name") or "Console")[:60]
        data = json.dumps(keep, separators=(",", ":"))
        if len(data) > 200000: raise ValueError("that console is too big to save")
        with lock, db() as c:
            c.execute("INSERT OR REPLACE INTO consoles(id, form, data, saved) VALUES(?,?,?,?)", (cid, keep["form"], data, dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")))
        return {"ok": True}

    def console_delete(b):
        with lock, db() as c: c.execute("DELETE FROM consoles WHERE id=?", (str(b.get("id") or ""),))
        return {"ok": True}

    api.get("consoles", consoles)
    api.post("console_save", console_save)
    api.post("console_delete", console_delete)
    api.get("info", info)
    api.get("analysed", analysed)
    api.get("mixes", mixes)
    api.post("analysis", save_analysis)
    api.post("set", setv)
    api.post("rec_start", rec_start)
    api.post("rec_chunk", rec_chunk)
    api.post("rec_stop", rec_stop)
    api.post("rec_done", rec_done)
    api.post("mix_set", mix_set)

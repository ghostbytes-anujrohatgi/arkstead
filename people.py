"""People: who may open Arkstead from another device, and as whom.

Three roles, always checked on the server (never only by hiding buttons):
  owner     everything. On this Mac itself nothing changes: no sign-in. From another device the owner signs in
            with the owner passphrase, which has to exist before network access can be turned on.
  listener  someone in the house: a name and a PIN. Browse, search and play music; their own likes, dislikes,
            tired marks and plays. Private (NSFW) items stay hidden unless the owner allows them for that person.
  guest     a one-off pass (QR code or link) that runs out: tonight, a weekend or a week. Browse, search and
            play only, read-only, never anything private.

Everything lives in people.db next to Arkstead's other data. PINs, passphrases, pass tokens and session cookies are
stored only as salted hashes. Every change the owner makes is logged in the Audit log and in Decisions (undoable).
"""
import datetime as dt
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time

from paths import SYSTEM

DB = os.path.join(SYSTEM, "people.db")
COOKIE = "ark_s"
PASS_KINDS = {"tonight": "Tonight", "weekend": "This weekend", "week": "A week"}
KARAOKE = "karaoke"              # a karaoke guest pass: only the guest song page and queue, ends when the host ends karaoke
_lock = threading.Lock()
_cache = {}                      # session hash -> (who, time looked up): every request asks, the disk is asked at most every 10 s
_fails = {}                      # ip or person -> [times of wrong PINs]: 5 wrong in 10 minutes locks that for 10 minutes
LOCK_N, LOCK_S = 5, 600


def _now(): return dt.datetime.now()
def _iso(t=None): return (t or _now()).isoformat(timespec="seconds")


def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript("""
      CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'listener',
        pin TEXT, allow_private INT DEFAULT 0, plugins TEXT DEFAULT '', created TEXT, removed TEXT);
      CREATE TABLE IF NOT EXISTS passes(id INTEGER PRIMARY KEY, token TEXT UNIQUE, label TEXT, kind TEXT, created TEXT,
        expires TEXT, revoked TEXT, raw TEXT);
      CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, role TEXT, person INT, pass INT, created TEXT, seen TEXT,
        expires TEXT, ip TEXT, agent TEXT);
      CREATE TABLE IF NOT EXISTS owner(k TEXT PRIMARY KEY, v TEXT);
      CREATE TABLE IF NOT EXISTS marks(person INT, path TEXT, mark TEXT, until TEXT, at TEXT, PRIMARY KEY(person, path));
      CREATE TABLE IF NOT EXISTS favorites(person INT, path TEXT, at TEXT, PRIMARY KEY(person, path));
      CREATE TABLE IF NOT EXISTS plays(person INT, path TEXT, at TEXT, secs REAL);
      CREATE INDEX IF NOT EXISTS plays_p ON plays(person, at);
    """)
    return c


def _hash(secret, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(str(secret).encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32).hex()
    return "scrypt$%s$%s" % (salt, h)


def _check(secret, stored):
    try:
        _, salt, h = (stored or "").split("$")
        return hmac.compare_digest(_hash(secret, salt).split("$")[2], h)
    except Exception:
        return False


def _tok(t): return hashlib.sha256(str(t).encode()).hexdigest()


def _forget():
    with _lock: _cache.clear()


# ------------------------------------------------------------------ rate limit for wrong PINs / passphrases
def _locked(key):
    t = [x for x in _fails.get(key, []) if time.time() - x < LOCK_S]
    _fails[key] = t
    return len(t) >= LOCK_N


def _fail(*keys):
    for k in keys: _fails.setdefault(k, []).append(time.time())


def _wait_msg(): return "Too many wrong tries. Wait 10 minutes and try again."


# ------------------------------------------------------------------ owner sign-in (for the owner's other devices)
def owner_set():
    with db() as c: return bool(c.execute("SELECT v FROM owner WHERE k='pass'").fetchone())


def set_owner_pass(pw):
    pw = str(pw or "")
    if len(pw) < 8: raise ValueError("Use at least 8 characters for the owner passphrase.")
    with db() as c:
        old = c.execute("SELECT v FROM owner WHERE k='pass'").fetchone()
        c.execute("INSERT OR REPLACE INTO owner VALUES('pass', ?)", (_hash(pw),))
        c.execute("DELETE FROM sessions WHERE role='owner'")      # a new passphrase signs the owner's other devices out
    _forget()
    return old["v"] if old else None


def _restore_owner_pass(old):
    with db() as c:
        if old: c.execute("INSERT OR REPLACE INTO owner VALUES('pass', ?)", (old,))
        else: c.execute("DELETE FROM owner WHERE k='pass'")
        c.execute("DELETE FROM sessions WHERE role='owner'")
    _forget()


# ------------------------------------------------------------------ listeners
def _clean(s, n=40):
    s = " ".join(str(s or "").split())[:n]
    if not s: raise ValueError("Give them a name.")
    return s


def _pin_ok(pin):
    pin = str(pin or "").strip()
    if not (pin.isdigit() and 4 <= len(pin) <= 8): raise ValueError("A PIN is 4 to 8 digits.")
    return pin


def listeners(with_removed=False):
    with db() as c:
        rows = c.execute("SELECT id, name, role, allow_private, plugins, created, removed FROM people %s ORDER BY name COLLATE NOCASE"
                         % ("" if with_removed else "WHERE removed IS NULL")).fetchall()
        live = {r[0]: r[1] for r in c.execute("SELECT person, MAX(seen) FROM sessions WHERE person IS NOT NULL AND expires > ? GROUP BY person", (_iso(),))}
    return [dict(r, plugins=[p for p in (r["plugins"] or "").split(",") if p], seen=live.get(r["id"])) for r in rows]


def add_listener(name, pin):
    name, pin = _clean(name), _pin_ok(pin)
    with db() as c:
        if c.execute("SELECT 1 FROM people WHERE name=? COLLATE NOCASE AND removed IS NULL", (name,)).fetchone():
            raise ValueError("There's already someone called %s." % name)
        pid = c.execute("INSERT INTO people(name, role, pin, created) VALUES(?, 'listener', ?, ?)", (name, _hash(pin), _iso())).lastrowid
    return pid


def get(pid):
    with db() as c:
        r = c.execute("SELECT * FROM people WHERE id=?", (int(pid),)).fetchone()
    if not r: raise ValueError("No such person.")
    return dict(r)


def update(pid, **kw):
    """name, pin, allow_private, plugins, removed (None to bring back). Returns the row as it was."""
    before = get(pid)
    sets, args = [], []
    if "name" in kw: sets.append("name=?"); args.append(_clean(kw["name"]))
    if "pin" in kw: sets.append("pin=?"); args.append(_hash(_pin_ok(kw["pin"])))
    if "pin_hash" in kw: sets.append("pin=?"); args.append(kw["pin_hash"])
    if "allow_private" in kw: sets.append("allow_private=?"); args.append(1 if kw["allow_private"] else 0)
    if "plugins" in kw: sets.append("plugins=?"); args.append(",".join(sorted({str(p) for p in kw["plugins"] or [] if str(p)})))
    if "removed" in kw: sets.append("removed=?"); args.append(kw["removed"])
    if not sets: return before
    with db() as c:
        if "name" in kw and c.execute("SELECT 1 FROM people WHERE name=? COLLATE NOCASE AND removed IS NULL AND id!=?", (args[0], int(pid))).fetchone():
            raise ValueError("There's already someone called %s." % args[0])
        c.execute("UPDATE people SET %s WHERE id=?" % ", ".join(sets), args + [int(pid)])
        if kw.get("removed") or "pin" in kw or "allow_private" in kw or "plugins" in kw:
            c.execute("DELETE FROM sessions WHERE person=?", (int(pid),))      # takes effect at once: they sign in again
    _forget()
    return before


# ------------------------------------------------------------------ guest passes
def _pass_end(kind, now=None):
    now = now or _now()
    if kind in ("tonight", KARAOKE):            # until 4 in the morning
        end = now.replace(hour=4, minute=0, second=0, microsecond=0)
        return end if end > now + dt.timedelta(hours=1) else end + dt.timedelta(days=1)
    if kind == "weekend":                       # until Monday 4 in the morning
        days = (7 - now.weekday()) % 7 or 7
        return (now + dt.timedelta(days=days)).replace(hour=4, minute=0, second=0, microsecond=0)
    if kind == "week": return now + dt.timedelta(days=7)
    raise ValueError("tonight, weekend or week")


def make_pass(kind, label=""):
    if kind not in PASS_KINDS and kind != KARAOKE: raise ValueError("tonight, weekend or week")
    token = secrets.token_urlsafe(18)
    end = _pass_end(kind)
    label = " ".join(str(label or "").split())[:40] or "Guest"
    with db() as c:
        pid = c.execute("INSERT INTO passes(token, label, kind, created, expires, raw) VALUES(?,?,?,?,?,?)",
                        (_tok(token), label, kind, _iso(), _iso(end), token)).lastrowid
    return {"id": pid, "token": token, "label": label, "kind": kind, "expires": _iso(end)}


def pass_token(pid):
    """The link's secret, so the owner can show a live pass's QR code again (people.db stays on this Mac)."""
    with db() as c:
        r = c.execute("SELECT raw, revoked, expires FROM passes WHERE id=?", (int(pid),)).fetchone()
    if not r or r["revoked"] or r["expires"] <= _iso(): raise ValueError("That pass isn't live any more.")
    return r["raw"]


def passes(include_old=False):
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT id, label, kind, created, expires, revoked FROM passes ORDER BY created DESC LIMIT 100")]
        live = {r[0]: r[1] for r in c.execute("SELECT pass, COUNT(*) FROM sessions WHERE pass IS NOT NULL AND expires > ? GROUP BY pass", (_iso(),))}
    now = _iso()
    for r in rows:
        r["state"] = "revoked" if r["revoked"] else "ended" if r["expires"] <= now else "active"
        r["devices"] = live.get(r["id"], 0)
    return rows if include_old else [r for r in rows if r["state"] == "active" or r["created"] > _iso(_now() - dt.timedelta(days=14))]


def set_pass_revoked(pid, on):
    with db() as c:
        r = c.execute("SELECT * FROM passes WHERE id=?", (int(pid),)).fetchone()
        if not r: raise ValueError("No such pass.")
        if on:
            c.execute("UPDATE passes SET revoked=? WHERE id=?", (_iso(), int(pid)))
            c.execute("DELETE FROM sessions WHERE pass=?", (int(pid),))
        else:
            if r["expires"] <= _iso(): raise ValueError("That pass has run out anyway.")
            c.execute("UPDATE passes SET revoked=NULL WHERE id=?", (int(pid),))
    _forget()
    return dict(r)


# ------------------------------------------------------------------ sessions
def _new_session(c, role, person=None, pass_id=None, expires=None, ip="", agent=""):
    sid = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)", (_tok(sid), role, person, pass_id, _iso(), _iso(),
                                                               _iso(expires), ip[:60], (agent or "")[:160]))
    return sid, expires


def sign_in_owner(pw, ip="", agent=""):
    if _locked(ip) or _locked("owner"): raise PermissionError(_wait_msg())
    with db() as c:
        r = c.execute("SELECT v FROM owner WHERE k='pass'").fetchone()
        if not r: raise PermissionError("The owner passphrase isn't set up yet. Set it in Settings › People on the Mac that runs Arkstead.")
        if not _check(pw, r["v"]): _fail(ip, "owner"); raise PermissionError("That passphrase isn't right.")
        return _new_session(c, "owner", expires=_now() + dt.timedelta(days=30), ip=ip, agent=agent)


def sign_in_listener(pid, pin, ip="", agent=""):
    key = "p%s" % pid
    if _locked(ip) or _locked(key): raise PermissionError(_wait_msg())
    with db() as c:
        r = c.execute("SELECT * FROM people WHERE id=? AND removed IS NULL", (int(pid),)).fetchone()
        if not r or not _check(str(pin or "").strip(), r["pin"]): _fail(ip, key); raise PermissionError("That PIN isn't right.")
        return _new_session(c, "listener", person=r["id"], expires=_now() + dt.timedelta(days=90), ip=ip, agent=agent)


def sign_in_pass(token, ip="", agent=""):
    if _locked(ip): raise PermissionError(_wait_msg())
    with db() as c:
        r = c.execute("SELECT * FROM passes WHERE token=?", (_tok(token),)).fetchone()
        if not r: _fail(ip); raise PermissionError("That guest pass doesn't exist.")
        if r["revoked"]: raise PermissionError("That guest pass was taken back.")
        end = dt.datetime.fromisoformat(r["expires"])
        if end <= _now(): raise PermissionError("That guest pass has run out.")
        return _new_session(c, "guest", pass_id=r["id"], expires=end, ip=ip, agent=agent)


def sign_out(sid):
    if not sid: return
    with db() as c: c.execute("DELETE FROM sessions WHERE sid=?", (_tok(sid),))
    _forget()


def who(sid):
    """The person behind a session cookie, or None: {role, person, name, allow_private, plugins, pass, expires}."""
    if not sid or len(sid) > 100: return None
    h = _tok(sid)
    with _lock:
        hit = _cache.get(h)
        if hit and time.time() - hit[1] < 10: return hit[0]
    out = None
    try:
        with db() as c:
            s = c.execute("SELECT * FROM sessions WHERE sid=?", (h,)).fetchone()
            if s and s["expires"] > _iso():
                out = {"role": s["role"], "person": s["person"], "pass": s["pass"], "expires": s["expires"], "name": "Owner",
                       "allow_private": s["role"] == "owner", "plugins": []}
                if s["role"] == "listener":
                    p = c.execute("SELECT * FROM people WHERE id=? AND removed IS NULL", (s["person"],)).fetchone()
                    if not p: out = None
                    else: out.update(name=p["name"], allow_private=bool(p["allow_private"]), plugins=[x for x in (p["plugins"] or "").split(",") if x])
                elif s["role"] == "guest":
                    p = c.execute("SELECT * FROM passes WHERE id=?", (s["pass"],)).fetchone()
                    if not p or p["revoked"] or p["expires"] <= _iso(): out = None
                    else:
                        out.update(name=p["label"] or "Guest")
                        if p["kind"] == KARAOKE: out["scope"] = KARAOKE          # only the karaoke guest page
                if out and (s["seen"] or "") < _iso(_now() - dt.timedelta(minutes=5)):
                    c.execute("UPDATE sessions SET seen=? WHERE sid=?", (_iso(), h))
            elif s:
                c.execute("DELETE FROM sessions WHERE sid=?", (h,))
    except sqlite3.Error:
        out = None
    with _lock:
        if len(_cache) > 500: _cache.clear()
        _cache[h] = (out, time.time())
    return out


def sessions_now():
    with db() as c:
        return [dict(r) for r in c.execute("""SELECT s.role, s.seen, s.ip, s.agent, COALESCE(p.name, g.label, 'Owner') name
                 FROM sessions s LEFT JOIN people p ON p.id=s.person LEFT JOIN passes g ON g.id=s.pass
                 WHERE s.expires > ? AND s.seen > ? ORDER BY s.seen DESC""", (_iso(), _iso(_now() - dt.timedelta(hours=2))))]


# ------------------------------------------------------------------ each listener's own marks, favourites and plays (step 4)
TIRED_DAYS = 30


def marks(person):
    out = {"dislike": set(), "tired": {}}
    now = _iso()
    with db() as c:
        for p, m, u in c.execute("SELECT path, mark, until FROM marks WHERE person=?", (person,)):
            if m == "dislike": out["dislike"].add(p)
            elif m == "tired" and (u or "") > now: out["tired"][p] = u
    return out


def set_mark(person, paths, mark):
    if mark not in ("dislike", "tired", "clear"): raise ValueError("dislike, tired or clear")
    paths = [str(p).strip("/") for p in paths if str(p).strip("/")][:5000]
    if not paths: raise ValueError("nothing picked")
    until = _iso(_now() + dt.timedelta(days=TIRED_DAYS)) if mark == "tired" else None
    with db() as c:
        for p in paths:
            if mark == "clear": c.execute("DELETE FROM marks WHERE person=? AND path=?", (person, p))
            else: c.execute("INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?)", (person, p, mark, until, _iso()))
    return {"changed": len(paths), "mark": mark}


def favorites(person, prefix=""):
    with db() as c:
        return [r[0] for r in c.execute("SELECT path FROM favorites WHERE person=? AND path LIKE ? ORDER BY at DESC", (person, prefix + "%"))]


def set_favorite(person, paths, on):
    with db() as c:
        for p in paths[:5000]:
            if on: c.execute("INSERT OR IGNORE INTO favorites VALUES(?,?,?)", (person, p, _iso()))
            else: c.execute("DELETE FROM favorites WHERE person=? AND path=?", (person, p))
    return len(paths)


def record_play(person, path, secs):
    try: secs = float(secs or 0)
    except (TypeError, ValueError): secs = 0
    if not path or secs < 30: return False
    with db() as c: c.execute("INSERT INTO plays VALUES(?,?,?,?)", (person, str(path).strip("/"), _iso(), secs))
    return True


def plays(person, limit=60):
    with db() as c:
        recent = [dict(r) for r in c.execute("SELECT path, MAX(at) at, COUNT(*) n FROM plays WHERE person=? GROUP BY path ORDER BY at DESC LIMIT ?", (person, limit))]
        most = [dict(r) for r in c.execute("SELECT path, COUNT(*) n, MAX(at) at FROM plays WHERE person=? GROUP BY path ORDER BY n DESC, at DESC LIMIT ?", (person, limit))]
        total = c.execute("SELECT COUNT(*) FROM plays WHERE person=?", (person,)).fetchone()[0]
    return {"recent": recent, "most": most, "total": total}

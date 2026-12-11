"""People: who may open Arkstead from another device, and as whom.

Three roles, always checked on the server (never only by hiding buttons):
  owner     everything. On this Mac itself nothing changes: no sign-in. From another device the owner signs in
            with the owner passphrase, which has to exist before network access can be turned on.
  listener  someone in the house: a name and a PIN. Browse, search and play music; their own likes, dislikes,
            tired marks and plays. Private (NSFW) items stay hidden unless the owner allows them for that person.
  guest     a one-off pass (QR code or link) that runs out: tonight, a weekend or a week. Browse, search and
            play only, read-only, never anything private.

Anyone signed in may also add a passkey (WebAuthn) on their device and sign in with it next time: the owner instead of
the passphrase, a listener instead of the PIN, a guest instead of the pass link while the pass is live.

Everything lives in people.db next to Arkstead's other data. PINs, passphrases, pass tokens and session cookies are
stored only as salted hashes; passkeys only as their public keys. Every change the owner makes is logged in the Audit log and in Decisions (undoable).
"""
import datetime as dt
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time

import webauthn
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
      CREATE TABLE IF NOT EXISTS passkeys(id TEXT PRIMARY KEY, cose BLOB NOT NULL, sign_count INT DEFAULT 0, rp_id TEXT NOT NULL,
        role TEXT NOT NULL, person INT, pass INT, label TEXT, created TEXT, last_used TEXT, removed TEXT);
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


# ------------------------------------------------------------------ passkeys (WebAuthn; the checks are in webauthn.py)
# A passkey belongs to one account (the owner, a listener, or a guest pass) and to the host name it was made on (the
# RP ID): it's only offered and accepted there. Challenges are kept here, in memory, for two minutes and used once.
PK_TTL = 120
_challenges = {}                 # base64url challenge -> {purpose, rp_id, role, person, pass, t}


def rp_ok(rp_id):
    """A host name passkeys can use: not empty and not a bare IP address (WebAuthn doesn't allow those)."""
    h = str(rp_id or "")
    if not h or len(h) > 253 or ":" in h: return False
    return not all(x.isdigit() for x in h.split("."))


def _need_rp(rp_id):
    if not rp_ok(rp_id): raise ValueError("Passkeys need the secure address (https).")


def _challenge(purpose, rp_id, role=None, person=None, pass_id=None):
    now = time.time()
    with _lock:
        for k in [k for k, v in _challenges.items() if now - v["t"] > PK_TTL]: _challenges.pop(k, None)
        for k in sorted(_challenges, key=lambda k: _challenges[k]["t"])[:max(0, len(_challenges) - 499)]: _challenges.pop(k, None)
        ch = secrets.token_bytes(32)
        _challenges[webauthn.b64u(ch)] = {"purpose": purpose, "rp_id": rp_id, "role": role, "person": person, "pass": pass_id, "t": now}
    return ch


def _take_challenge(cred, purpose, rp_id):
    """Find and use up the challenge the page answered (single use). Returns (challenge bytes, what it was for)."""
    try:
        import json
        cd = json.loads(webauthn.unb64u(((cred or {}).get("response") or {}).get("clientDataJSON")).decode("utf-8"))
        key = str(cd.get("challenge") or "")
    except (ValueError, UnicodeDecodeError, AttributeError):
        raise PermissionError("That passkey answer was garbled.")
    with _lock: c = _challenges.pop(key, None)
    if not c or time.time() - c["t"] > PK_TTL or c["purpose"] != purpose or c["rp_id"] != rp_id:
        raise PermissionError("That took too long, or the page was open from before. Try again.")
    return webauthn.unb64u(key), c


def _user_handle(role, person=None, pass_id=None):
    """The same handle for the same account, so a device keeps one passkey per account; it says nothing about who."""
    with db() as c:
        r = c.execute("SELECT v FROM owner WHERE k='pk_secret'").fetchone()
        if not r:
            c.execute("INSERT OR IGNORE INTO owner VALUES('pk_secret', ?)", (secrets.token_hex(32),))
            r = c.execute("SELECT v FROM owner WHERE k='pk_secret'").fetchone()
    acct = "owner" if role == "owner" else "p%s" % person if role == "listener" else "g%s" % pass_id
    return hmac.new(bytes.fromhex(r["v"]), acct.encode(), hashlib.sha256).digest()[:16]


def _acct_sql(role, person, pass_id):
    if role == "owner": return "role='owner'", ()
    if role == "listener": return "role='listener' AND person=?", (int(person),)
    return "role='guest' AND pass=?", (int(pass_id),)


def register_options(w, rp_id):
    """What the page hands to navigator.credentials.create() for the signed-in person w ({role, person, pass, name})."""
    _need_rp(rp_id)
    role = w["role"]
    if role not in ("owner", "listener", "guest") or w.get("scope"): raise PermissionError("Passkeys aren't available here.")
    ch = _challenge("register", rp_id, role, w.get("person"), w.get("pass"))
    where, args = _acct_sql(role, w.get("person"), w.get("pass"))
    with db() as c:
        have = [r[0] for r in c.execute("SELECT id FROM passkeys WHERE removed IS NULL AND rp_id=? AND " + where, (rp_id,) + args)]
    name = "Owner" if role == "owner" else w.get("name") or ("Guest" if role == "guest" else "Listener")
    return {"challenge": webauthn.b64u(ch), "rp": {"id": rp_id, "name": "Arkstead"},
            "user": {"id": webauthn.b64u(_user_handle(role, w.get("person"), w.get("pass"))), "name": name,
                     "displayName": name + (" (guest)" if role == "guest" else "")},
            "pubKeyCredParams": [{"type": "public-key", "alg": a} for a in webauthn.ALGS],
            "timeout": PK_TTL * 1000, "attestation": "none",
            "authenticatorSelection": {"residentKey": "required", "requireResidentKey": True, "userVerification": "required"},
            "excludeCredentials": [{"type": "public-key", "id": i} for i in have]}


def add_passkey(w, rp_id, cred, label=""):
    """Check the new passkey and keep it. Returns the stored row (without the key)."""
    _need_rp(rp_id)
    ch, c0 = _take_challenge(cred, "register", rp_id)
    if (c0["role"], c0["person"], c0["pass"]) != (w["role"], w.get("person"), w.get("pass")):
        raise PermissionError("That passkey was started by someone else. Try again.")
    try: r = webauthn.verify_registration(cred, ch, rp_id)
    except webauthn.Invalid as e: raise PermissionError(str(e))
    label = " ".join(str(label or "").split())[:40] or "Passkey"
    pid = webauthn.b64u(r["cred_id"])
    with db() as c:
        old = c.execute("SELECT removed FROM passkeys WHERE id=?", (pid,)).fetchone()
        if old and not old["removed"]: raise ValueError("That passkey is already added.")
        c.execute("INSERT OR REPLACE INTO passkeys(id, cose, sign_count, rp_id, role, person, pass, label, created) VALUES(?,?,?,?,?,?,?,?,?)",
                  (pid, r["cose_key"], r["sign_count"], rp_id, w["role"], w.get("person"), w.get("pass"), label, _iso()))
    return passkey(pid)


def signin_options(rp_id):
    _need_rp(rp_id)
    return {"challenge": webauthn.b64u(_challenge("signin", rp_id)), "rpId": rp_id, "timeout": PK_TTL * 1000,
            "userVerification": "required", "allowCredentials": []}


def _usable(c, r):
    """Is the account behind a passkey row still allowed in? Returns (ok, why not)."""
    if r["role"] == "owner": return True, ""
    if r["role"] == "listener":
        p = c.execute("SELECT 1 FROM people WHERE id=? AND removed IS NULL", (r["person"],)).fetchone()
        return (True, "") if p else (False, "That person can't sign in here any more.")
    g = c.execute("SELECT revoked, expires FROM passes WHERE id=?", (r["pass"],)).fetchone()
    if not g: return False, "That guest pass doesn't exist."
    if g["revoked"]: return False, "That guest pass was taken back."
    if g["expires"] <= _iso(): return False, "That guest pass has run out."
    return True, ""


def sign_in_passkey(cred, rp_id, ip="", agent=""):
    if _locked(ip): raise PermissionError(_wait_msg())
    _need_rp(rp_id)
    ch, _c = _take_challenge(cred, "signin", rp_id)
    pid = str((cred or {}).get("rawId") or (cred or {}).get("id") or "")[:1400]
    with db() as c:
        r = c.execute("SELECT * FROM passkeys WHERE id=? AND rp_id=? AND removed IS NULL", (pid, rp_id)).fetchone()
        if not r: _fail(ip); raise PermissionError("Arkstead doesn't know that passkey (it may have been removed). Sign in another way.")
        key = "owner" if r["role"] == "owner" else "p%s" % r["person"] if r["role"] == "listener" else "g%s" % r["pass"]
        if _locked(key): raise PermissionError(_wait_msg())
        ok, why = _usable(c, r)
        if not ok: raise PermissionError(why)
        uh = ((cred.get("response") or {}).get("userHandle"))
        try:
            if uh and webauthn.unb64u(uh) != _user_handle(r["role"], r["person"], r["pass"]): raise webauthn.Invalid("That passkey is for someone else.")
            n = webauthn.verify_assertion(cred, ch, rp_id, r["cose"], r["sign_count"])
        except webauthn.Invalid as e:
            _fail(ip, key); raise PermissionError(str(e))
        c.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?", (n, _iso(), pid))
        if r["role"] == "owner": return _new_session(c, "owner", expires=_now() + dt.timedelta(days=30), ip=ip, agent=agent)
        if r["role"] == "listener": return _new_session(c, "listener", person=r["person"], expires=_now() + dt.timedelta(days=90), ip=ip, agent=agent)
        g = c.execute("SELECT expires FROM passes WHERE id=?", (r["pass"],)).fetchone()
        return _new_session(c, "guest", pass_id=r["pass"], expires=dt.datetime.fromisoformat(g["expires"]), ip=ip, agent=agent)


_PK_COLS = "id, rp_id, role, person, pass, label, created, last_used, removed"


def passkey(pid):
    with db() as c:
        r = c.execute("SELECT %s FROM passkeys WHERE id=?" % _PK_COLS, (str(pid),)).fetchone()
    if not r: raise ValueError("No such passkey.")
    return dict(r)


def passkeys(w=None):
    """Live passkeys: all of them for the owner (w None or the owner), otherwise only w's own."""
    where, args = "removed IS NULL", ()
    if w and w["role"] != "owner":
        s, a = _acct_sql(w["role"], w.get("person"), w.get("pass")); where += " AND " + s; args = a
    with db() as c:
        return [dict(r) for r in c.execute("SELECT %s FROM passkeys WHERE %s ORDER BY created" % (_PK_COLS, where), args)]


def passkeys_here(rp_id):
    """How many passkeys could sign someone in on this host right now (for the sign-in page's button)."""
    if not rp_ok(rp_id): return 0
    with db() as c:
        return sum(1 for r in c.execute("SELECT * FROM passkeys WHERE removed IS NULL AND rp_id=?", (rp_id,)) if _usable(c, r)[0])


def owns_passkey(w, pid):
    p = passkey(pid)
    if w["role"] == "owner": return p
    if p["role"] == w["role"] and (p["person"] if w["role"] == "listener" else p["pass"]) == (w.get("person") if w["role"] == "listener" else w.get("pass")):
        return p
    raise PermissionError("That passkey isn't yours.")


def set_passkey_removed(pid, on):
    p = passkey(pid)
    with db() as c:
        if on:
            if p["removed"]: raise ValueError("That passkey was already removed.")
            c.execute("UPDATE passkeys SET removed=? WHERE id=?", (_iso(), p["id"]))
        else:
            c.execute("UPDATE passkeys SET removed=NULL WHERE id=?", (p["id"],))
    return p


def passkey_owner_name(p):
    """Whose passkey this is, in words."""
    if p["role"] == "owner": return "the owner"
    with db() as c:
        if p["role"] == "listener":
            r = c.execute("SELECT name FROM people WHERE id=?", (p["person"],)).fetchone(); return r["name"] if r else "a listener"
        r = c.execute("SELECT label FROM passes WHERE id=?", (p["pass"],)).fetchone()
        return "guest pass %s" % (r["label"] if r else "?")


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

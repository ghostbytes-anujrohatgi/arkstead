"""A small log of every call Arkstead makes to an outside service, for the Integrations page ("recent calls").

Only the host, the path (never the query string or the body, which can hold an e-mail or a key), the HTTP method,
the answer's status and how long it took are written. The log is Arkstead's own file in logs/ and is trimmed to its
newest half once it passes 1 MB."""
import json, os, threading, time, urllib.error, urllib.parse, urllib.request

from paths import SYSTEM

LOG = os.path.join(SYSTEM, "logs", "outside-calls.jsonl")
MAX = 1_000_000
_lock = threading.Lock()
_orig = None


def _record(url, method, status, ms, err=None):
    try:
        u = urllib.parse.urlsplit(url)
        if u.hostname in (None, "127.0.0.1", "localhost", "::1"): return        # Arkstead talking to itself
        e = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "host": u.hostname, "path": (u.path or "/")[:90], "method": method,
             "status": status, "ms": ms, "pid": os.getpid()}
        if err: e["error"] = str(err)[:160]
        line = json.dumps(e) + "\n"
        with _lock:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "a") as f: f.write(line)
            if os.path.getsize(LOG) > MAX: _trim()
    except Exception:
        pass                                                                   # never let logging break a call


def _trim():
    with open(LOG, "rb") as f: data = f.read()
    keep = data[len(data) // 2:]; keep = keep[keep.find(b"\n") + 1:]
    tmp = LOG + ".tmp"
    with open(tmp, "wb") as f: f.write(keep)
    os.replace(tmp, LOG)


def _urlopen(req, *a, **kw):
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    method = req.get_method() if isinstance(req, urllib.request.Request) else ("POST" if (a and a[0]) or kw.get("data") else "GET")
    t = time.monotonic()
    try:
        r = _orig(req, *a, **kw)
    except urllib.error.HTTPError as e:
        _record(url, method, e.code, int((time.monotonic() - t) * 1000), e.reason); raise
    except Exception as e:
        _record(url, method, None, int((time.monotonic() - t) * 1000), e); raise
    _record(url, method, getattr(r, "status", None), int((time.monotonic() - t) * 1000))
    return r


def install():
    """Route urllib.request.urlopen through the log, once per process."""
    global _orig
    if _orig is None:
        _orig = urllib.request.urlopen
        urllib.request.urlopen = _urlopen


def recent(limit_bytes=400_000):
    """Newest-first calls from the tail of the log."""
    try:
        with open(LOG, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - limit_bytes))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try: out.append(json.loads(line))
        except Exception: pass
    return out

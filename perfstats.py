"""Speed check: how long each GET takes on the server, and saved runs of the page-by-page speed test.

Every GET answer is timed (wall time and the thread's own CPU time). The difference between the two is time
spent waiting: for the drive, for a lock, or for Python to let this thread run while other requests work.
The numbers stay in memory (a rolling window), and the browser also sees them in a Server-Timing header.

Runs of the speed test page (/perf) are saved to <data folder>/perf/<date-time>.json, one file per run, so a
run can be compared with the last one. Nothing in the archive is read or changed by any of this."""
import json, os, re, threading, time, datetime as dt
from collections import deque

from paths import SYSTEM

PERF_DIR = os.path.join(SYSTEM, "perf")
_lock = threading.Lock()
_recent = deque(maxlen=4000)          # (when, path, wall ms, cpu ms, bytes, status)


def record(path, wall_ms, cpu_ms, nbytes, status=200):
    with _lock: _recent.append((time.time(), path, round(wall_ms, 1), round(cpu_ms, 1), nbytes, status))


def _pct(xs, p):
    if not xs: return 0
    xs = sorted(xs); return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]


def stats(qs=None):
    """Per endpoint over the last N seconds (default 10 minutes): calls, median / 95th / slowest, CPU share, size."""
    try: since = time.time() - float(((qs or {}).get("seconds") or ["600"])[0])
    except ValueError: since = time.time() - 600
    with _lock: rows = [r for r in _recent if r[0] >= since]
    by = {}
    for _, path, wall, cpu, nb, st in rows: by.setdefault(path, []).append((wall, cpu, nb, st))
    out = []
    for path, xs in by.items():
        w = [x[0] for x in xs]; c = [x[1] for x in xs]
        out.append({"path": path, "calls": len(xs), "median_ms": _pct(w, .5), "p95_ms": _pct(w, .95), "max_ms": max(w),
                    "cpu_median_ms": _pct(c, .5), "total_ms": round(sum(w)), "bytes": xs[-1][2], "errors": sum(1 for x in xs if x[3] >= 400)})
    out.sort(key=lambda r: -r["total_ms"])
    return {"since": since, "now": time.time(), "endpoints": out}


def _name(s):
    if not re.fullmatch(r"\d{8}-\d{6}\.json", s or ""): raise ValueError("no such run")
    return os.path.join(PERF_DIR, s)


def runs(_=None):
    try: names = sorted(n for n in os.listdir(PERF_DIR) if re.fullmatch(r"\d{8}-\d{6}\.json", n))
    except FileNotFoundError: names = []
    out = []
    for n in names[-60:]:
        try:
            with open(os.path.join(PERF_DIR, n)) as f: d = json.load(f)
            out.append({"file": n, "when": d.get("when"), "label": d.get("label") or "", "summary": d.get("summary") or {}})
        except Exception: continue
    return {"folder": PERF_DIR, "runs": out}


def run(qs):
    with open(_name((qs.get("file") or [""])[0])) as f: return json.load(f)


def _compare(new, old):
    """Page by page: how much slower or faster than the last run. 'Slower' means more than 25% and 300 ms worse."""
    if not old: return None
    prev = {p["page"]: p for p in old.get("pages") or []}
    rows, worse, better = [], 0, 0
    for p in new.get("pages") or []:
        o = prev.get(p["page"])
        if not o: continue
        a, b = o.get("ready_ms") or 0, p.get("ready_ms") or 0
        d = b - a
        verdict = "slower" if d > 300 and b > a * 1.25 else "faster" if -d > 300 and a > b * 1.25 else "same"
        worse += verdict == "slower"; better += verdict == "faster"
        rows.append({"page": p["page"], "before_ms": a, "after_ms": b, "change_ms": d, "verdict": verdict})
    return {"against": old.get("file"), "slower": worse, "faster": better, "pages": rows}


def save(body):
    """Save one run of the speed test (sent by the /perf page) and compare it with the run before it."""
    if not isinstance(body, dict) or not isinstance(body.get("pages"), list): raise ValueError("not a speed test run")
    os.makedirs(PERF_DIR, exist_ok=True)
    prev = runs()["runs"]
    old = None
    if prev:
        try: old = run({"file": [prev[-1]["file"]]}); old["file"] = prev[-1]["file"]
        except Exception: old = None
    now = dt.datetime.now()
    name = now.strftime("%Y%m%d-%H%M%S") + ".json"
    body = dict(body, when=now.isoformat(timespec="seconds"), file=name, server=stats({"seconds": [str(max(60, int(body.get("took_s") or 600) + 30))]}))
    body["compare"] = _compare(body, old)
    tmp = os.path.join(PERF_DIR, "." + name + ".tmp")
    with open(tmp, "w") as f: json.dump(body, f, indent=1)
    os.replace(tmp, os.path.join(PERF_DIR, name))
    return {"ok": True, "file": name, "path": os.path.join(PERF_DIR, name), "compare": body["compare"]}

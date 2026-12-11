"""Speed check: how long each GET takes on the server, and saved runs of the page-by-page speed test.

Every GET answer is timed (wall time and the thread's own CPU time). The difference between the two is time
spent waiting: for the drive, for a lock, or for Python to let this thread run while other requests work.
The numbers stay in memory (a rolling window), and the browser also sees them in a Server-Timing header.

Runs of the speed test page (/perf) are saved to <data folder>/perf/<date-time>.json, one file per run, so a
run can be compared with the last one. Karaoke's Show on TV adds one line per song to <data folder>/perf/tv.jsonl:
how long the lyric pictures, the first playable video and the whole video took, and (when the page saw them) the tap,
the TV being picked and the TV playing. Nothing in the archive is read or changed by any of this."""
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


TV_LOG = os.path.join(PERF_DIR, "tv.jsonl")
TV_KEEP = 1000                        # lines kept in tv.jsonl (oldest dropped)


def tv_record(rec):
    """One Show on TV song's timings (see tvcast._record)."""
    os.makedirs(PERF_DIR, exist_ok=True)
    with _lock:
        with open(TV_LOG, "a") as f: f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        try:
            if os.path.getsize(TV_LOG) > 400_000:
                lines = open(TV_LOG).read().splitlines()[-TV_KEEP:]
                with open(TV_LOG + ".tmp", "w") as f: f.write("\n".join(lines) + "\n")
                os.replace(TV_LOG + ".tmp", TV_LOG)
        except OSError: pass


def tv_stats(qs=None):
    """The last Show on TV songs (newest first) and the median of each step, for the /perf page."""
    try: n = max(1, min(500, int(((qs or {}).get("n") or ["50"])[0])))
    except ValueError: n = 50
    try: lines = open(TV_LOG).read().splitlines()[-n:]
    except OSError: lines = []
    recs = []
    for ln in lines:
        try: recs.append(json.loads(ln))
        except ValueError: pass
    recs.reverse()
    def med(get):
        xs = [v for v in (get(r) for r in recs if not r.get("error")) if isinstance(v, (int, float))]
        return round(_pct(xs, 0.5), 2) if xs else None
    steps = {"first_picture": lambda r: r["t"].get("first_picture"), "ready": lambda r: r["t"].get("ready"),
             "pictures_done": lambda r: r["t"].get("pictures_done"), "video_done": lambda r: r["t"].get("video_done"),
             "tap_to_ready": lambda r: r.get("tap_to_ready"), "tap_to_tv_playing": lambda r: r.get("tap_to_tv_playing")}
    return {"file": TV_LOG, "songs": recs, "median": {k: med(f) for k, f in steps.items()}, "count": len(recs)}


_IDLE = re.compile(r"\b(sleep|wait|select|accept|recv|recv_into|readline|poll|serve_forever|get_request|communicate|_wait_for_tstate_lock|kqueue|control)\b")


def profile(qs):
    """Sample every thread's Python stack for a few seconds (default 5, at most 30) and count where each one is.
    A line that sleeps or waits on a socket counts as idle; the rest is work or waiting on the drive.
    Shows the busiest places first. Read-only: it only looks at the stacks."""
    import sys, linecache
    try: secs = max(1.0, min(30.0, float(((qs or {}).get("seconds") or ["5"])[0])))
    except ValueError: secs = 5.0
    me = threading.get_ident()
    names = lambda: {t.ident: t.name for t in threading.enumerate()}
    hits, leafs, n, end = {}, {}, 0, time.time() + secs
    while time.time() < end:
        tn = names()
        for tid, fr in sys._current_frames().items():
            if tid == me: continue
            st, f = [], fr
            while f is not None and len(st) < 40:
                st.append((f.f_code.co_filename, f.f_code.co_name, f.f_lineno or 0)); f = f.f_back
            if not st: continue
            fn, name, ln = st[0]; line = (linecache.getline(fn, ln) if ln else "").strip()
            if _IDLE.search(name) or _IDLE.search(line): continue
            here = [f"{os.path.basename(a)}:{b}:{c}" for a, b, c in st if "/lib/python" not in a][:6] or [f"{os.path.basename(fn)}:{name}"]
            k = (tn.get(tid, "?").split(" ")[0], " < ".join(here), line[:120])
            hits[k] = hits.get(k, 0) + 1
            lk = f"{os.path.basename(fn)}:{name}:{ln} {line[:100]}"
            leafs[lk] = leafs.get(lk, 0) + 1
        n += 1
        time.sleep(0.005)
    top = sorted(hits.items(), key=lambda x: -x[1])[:40]
    return {"seconds": secs, "samples": n, "busy": [{"thread": k[0], "where": k[1], "line": k[2], "share": round(v / n, 3)} for k, v in top],
            "leaf": [{"at": k, "share": round(v / n, 3)} for k, v in sorted(leafs.items(), key=lambda x: -x[1])[:25]]}

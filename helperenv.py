"""The helper parts for AirPlay and Google Cast: a small Python environment in <data>/speakers-env with pyatv,
srptools<2 and pychromecast (all MIT, from PyPI). Arkstead's own server needs none of them: only the helpers
(speakers_airplay.py, tv_helper.py) run with that environment.

The owner sets it up with one button (Settings › Plugins, the TV list in Karaoke, the DJ's Speakers tab). It runs as a
background task (see TASK_KINDS in server.py): the environment is made with the same Python that runs Arkstead, then
pip downloads the parts. Nothing here is ever shown to people as a command; docs/TV.md has the by-hand way.
Everything pip says goes to <data>/logs/helper-setup.log."""
import glob, os, shutil, subprocess, sys, threading, time

from paths import SYSTEM

ENV_DIR = os.path.join(SYSTEM, "speakers-env")
ENV_PY = os.path.join(ENV_DIR, "bin", "python")
PACKAGES = ["pyatv", "srptools<2", "pychromecast"]
LOG = os.path.join(SYSTEM, "logs", "helper-setup.log")

_lock = threading.Lock()
_job = {"state": "idle", "step": "", "error": "", "t0": None, "t2": None}


def _has(mod):
    return bool(glob.glob(os.path.join(ENV_DIR, "lib", "python*", "site-packages", mod, "__init__.py")))


def status():
    """What's there. present: the environment runs; pyatv: AirPlay speakers and Apple TVs; pychromecast: Google Cast.
    needed: "" when all is set up, "missing" when there's nothing usable, "no-cast" when only Google Cast is missing."""
    present = os.path.exists(ENV_PY)          # follows the link: a Python that was upgraded away counts as missing
    pyatv, cast = present and _has("pyatv"), present and _has("pychromecast")
    needed = "" if (pyatv and cast) else "missing" if not pyatv else "no-cast"
    return {"present": present, "pyatv": pyatv, "pychromecast": cast, "speakers": pyatv, "tv": pyatv and cast,
            "needed": needed, "job": dict(_job)}


def _log(line):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f: f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line.rstrip()))
    except OSError: pass


def _plain(out):
    """What went wrong, in everyday words (pip's own words stay in the log)."""
    o = out.lower()
    if any(x in o for x in ("no space left", "errno 28")): return "There isn't enough free space on the drive that holds Arkstead's data."
    if any(x in o for x in ("newconnectionerror", "failed to establish", "name resolution", "nodename nor servname", "connection refused",
                            "network is unreachable", "timed out", "could not find a version", "no matching distribution")):
        return "Couldn't download the parts. Check that this Mac is online, then try again."
    if "permission denied" in o: return "Arkstead isn't allowed to write in its data folder."
    return "Setting up didn't finish. What happened is in Arkstead's logs (helper-setup.log); try again."


def _run(cmd, step, timeout):
    _job["step"] = step
    _log("$ " + " ".join(cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, start_new_session=True,
                         env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "en_US.UTF-8",
                              "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    out, end = [], time.time() + timeout
    for line in p.stdout:
        out.append(line); _log(line)
        s = line.strip()
        if s.startswith("Collecting "): _job["step"] = "Downloading %s…" % s.split()[1].split("<")[0].split(">")[0].split("=")[0]
        elif s.startswith("Installing collected packages"): _job["step"] = "Putting the parts in place…"
        if time.time() > end: p.kill(); break
    try: p.wait(10)
    except subprocess.TimeoutExpired: p.kill()
    if p.returncode != 0: raise RuntimeError(_plain("".join(out[-60:])))
    return "".join(out)


def install(body=None):
    """Make the environment (if needed) and install the parts. Runs as a background task; returns what was done,
    with what undo needs."""
    if not _lock.acquire(blocking=False): raise ValueError("The AirPlay & Cast parts are already being set up.")
    try:
        _job.update(state="running", step="Starting…", error="", t0=time.time(), t2=None)
        before = status()
        fresh = not before["present"]
        _log("---- setting up the AirPlay & Cast parts (fresh environment: %s)" % fresh)
        if fresh:
            if os.path.isdir(ENV_DIR):                  # there, but its Python is gone (upgraded): start it again
                _run([sys.executable, "-m", "venv", "--clear", ENV_DIR], "Making a place for the parts…", 300)
            else:
                os.makedirs(SYSTEM, exist_ok=True)
                _run([sys.executable, "-m", "venv", ENV_DIR], "Making a place for the parts…", 300)
        _run([ENV_PY, "-m", "pip", "install", "--progress-bar", "off"] + PACKAGES, "Downloading the parts…", 900)
        _job["step"] = "Checking…"
        _stop_helpers()
        after = status()
        if not after["tv"]: raise RuntimeError("The parts were downloaded, but Arkstead can't find them. Try again.")
        added = [m for m in ("pyatv", "pychromecast") if not before.get(m)]
        _job.update(state="done", step="", t2=time.time())
        _log("---- done")
        return {"ok": True, "fresh": fresh, "added": added, "status": after}
    except Exception as e:
        _job.update(state="failed", step="", error=str(e), t2=time.time())
        _log("---- failed: %s" % e)
        raise
    finally:
        _lock.release()


def _stop_helpers():
    """Helpers started before the parts were there keep the old ones loaded: they start again on their next use."""
    try:
        import tvcast
        tvcast.HELP.stop(); tvcast._found["t"] = 0
    except Exception: pass
    try:
        import speakers
        speakers.drop_spares()
    except Exception: pass


def undo(u):
    """Take back a setup: a fresh environment is removed (it holds only what was downloaded); parts added to one that
    was there already are uninstalled."""
    if _lock.locked(): raise ValueError("The parts are being set up right now; undo when it has finished.")
    _stop_helpers()
    if u.get("fresh"):
        if os.path.isdir(ENV_DIR): shutil.rmtree(ENV_DIR)
        return "The AirPlay & Cast parts are removed again"
    pk = [m for m in u.get("added") or [] if m in ("pyatv", "pychromecast")]
    if pk and os.path.exists(ENV_PY):
        subprocess.run([ENV_PY, "-m", "pip", "uninstall", "-y"] + pk, capture_output=True, timeout=300)
    return "Took %s back out" % (" and ".join(pk) or "nothing")

"""Start a built bundle on a spare port with an empty archive and check that the page and /api/health answer.

  python3 packaging/smoke.py dist/arkstead-linux-x64
"""
import json, os, subprocess, sys, tempfile, time, urllib.request

PORT = 8799


def get(path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=5) as r:
        return r.status, r.read()


def main(bundle):
    win = os.name == "nt"
    bundle = os.path.abspath(bundle)
    cmd = [os.path.join(bundle, "arkstead.cmd" if win else "arkstead")]
    archive = tempfile.mkdtemp(prefix="arkstead-smoke-")
    run = lambda *a, **k: subprocess.run(cmd + list(a), capture_output=True, text=True, timeout=60, shell=win, **k)
    v = run("version"); print(v.stdout.strip() or v.stderr.strip())
    if v.returncode: sys.exit("version failed")
    t = run("tools").stdout; print(t)
    # every bundled program is found inside the bundle, and runs
    here = os.path.join(bundle, "app", "bin")
    progs = {"ffmpeg": "-version", "ffprobe": "-version", "flac": "--version", "metaflac": "--version", "fpcalc": "-version", "exiftool": "-ver"}
    if sys.platform == "darwin": progs.update({"cd-paranoia": "--version", "ddrescue": "--version", "dvdbackup": "--version"})
    bad = []
    for name, flag in progs.items():
        line = next((l for l in t.splitlines() if l.strip().startswith(name + " ")), "")
        if here not in line: bad.append("%s not found in the bundle (%s)" % (name, line.strip())); continue
        exe = os.path.join(here, name + (".exe" if win else ""))
        r = subprocess.run([exe, flag], capture_output=True, text=True, timeout=60)
        out = (r.stdout + r.stderr).strip().splitlines()
        print("  %-12s %s" % (name, out[0] if out else "(no output) exit %d" % r.returncode))
        if r.returncode not in (0, 1) or (not out and r.returncode): bad.append("%s didn't run (exit %d)" % (name, r.returncode))
    if bad: sys.exit("\n".join(bad))
    log = open(os.path.join(archive, "serve.log"), "w")
    p = subprocess.Popen(cmd + ["serve", "--port", str(PORT), "--archive", archive], stdout=log, stderr=subprocess.STDOUT, shell=win)
    try:
        for _ in range(90):
            try:
                code, body = get("/api/health"); break
            except Exception:
                if p.poll() is not None: break
                time.sleep(1)
        else:
            code = None
        if code != 200:
            log.flush(); print(open(log.name).read()); sys.exit("server didn't answer")
        print("health:", json.loads(body))
        code, page = get("/")
        if code != 200 or b"<html" not in page.lower(): sys.exit("page didn't load")
        st = run("status", "--port", str(PORT), env=dict(os.environ, ARKSTEAD_ARCHIVE=archive))
        print(st.stdout)
        if st.returncode: sys.exit("status failed")
        print("smoke test passed")
    finally:
        if win: subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else: p.terminate()
        try: p.wait(10)
        except Exception: p.kill()


if __name__ == "__main__":
    main(sys.argv[1])

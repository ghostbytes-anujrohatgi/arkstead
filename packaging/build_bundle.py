"""Build a download-and-run Arkstead bundle for one system.

  python3 packaging/build_bundle.py --target macos-arm64 [--out dist]

The bundle is one folder (and a .tar.gz, or a .zip for Windows):

  arkstead-<target>/
    arkstead  (arkstead.cmd on Windows)   the command: arkstead serve | status | tools | version
    python/                               a private Python (python-build-standalone, open source); nothing to install
    app/                                  Arkstead's code, pages and plugins; app/bin holds bundled helper programs

The outside programs (ffmpeg, flac, exiftool, fpcalc; on macOS also cd-paranoia, ddrescue, dvdbackup) go in app/bin
with their licences in app/licenses: see programs.py. --no-programs leaves them out (quicker, for testing).
Downloads are cached in --cache and checked against pinned SHA-256s.
"""
import argparse, hashlib, os, shutil, subprocess, sys, tarfile, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PBS_RELEASE = "20261211"      # https://github.com/astral-sh/python-build-standalone/releases
PY_VERSION = "3.12.16"
TARGETS = {
    "macos-arm64": "aarch64-apple-darwin",
    "macos-x64": "x86_64-apple-darwin",
    "linux-x64": "x86_64-unknown-linux-gnu",
    "linux-arm64": "aarch64-unknown-linux-gnu",
    "windows-x64": "x86_64-pc-windows-msvc",
}
CODE_FILES = ["arkstead", "tvframes.js", "LICENSE", "README.md"]
CODE_DIRS = ["ui", "plugins", "docs"]
SKIP = {"__pycache__", ".DS_Store"}

LAUNCHER_SH = """#!/bin/sh
# Arkstead: runs with the Python inside this folder.
DIR="$(cd "$(dirname "$0")" && pwd -P)"
exec "$DIR/python/bin/python3" -I "$DIR/app/arkstead" "$@"
"""
LAUNCHER_CMD = """@echo off
rem Arkstead: runs with the Python inside this folder.
"%~dp0python\\python.exe" -I "%~dp0app\\arkstead" %*
"""


def python_url(triple):
    name = "cpython-%s+%s-%s-install_only_stripped.tar.gz" % (PY_VERSION, PBS_RELEASE, triple)
    return name, "https://github.com/astral-sh/python-build-standalone/releases/download/%s/%s" % (PBS_RELEASE, name)


def fetch(url, dest):
    if os.path.exists(dest): return dest
    tmp = dest + ".part"
    print("downloading", url, flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "arkstead-build"})
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, dest)
    return dest


def check_sha(path, fname):
    """python-build-standalone lists a SHA-256 for every file in its release: the download must match it."""
    url = "https://github.com/astral-sh/python-build-standalone/releases/download/%s/SHA256SUMS" % PBS_RELEASE
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "arkstead-build"}), timeout=60) as r:
        sums = dict(reversed(l.split()) for l in r.read().decode().splitlines() if len(l.split()) == 2)
    want = sums.get(fname)
    if not want: sys.exit("no checksum listed for %s" % fname)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    if h.hexdigest() != want:
        os.remove(path); sys.exit("checksum mismatch for %s (deleted the download; try again)" % fname)
    print("checksum ok", flush=True)


def copy_code(dst):
    os.makedirs(dst)
    for f in sorted(os.listdir(ROOT)):
        if f.endswith(".py") or f in CODE_FILES:
            shutil.copy2(os.path.join(ROOT, f), os.path.join(dst, f))
    for d in CODE_DIRS:
        shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d), ignore=lambda _d, names: [n for n in names if n in SKIP])


def build_swift(target, bindir):
    """The cover-cleanup and QR helpers (macOS only). Skipped when there's no Swift compiler."""
    if not target.startswith("macos") or not shutil.which("swiftc"): return
    arch = "arm64" if target.endswith("arm64") else "x86_64"
    os.makedirs(bindir, exist_ok=True)
    for name in ("covertool", "qrread"):
        subprocess.run(["swiftc", "-O", "-target", "%s-apple-macos12" % arch, os.path.join(ROOT, "tools", name + ".swift"),
                        "-o", os.path.join(bindir, name)], check=True)


def version():
    try:
        return subprocess.run(["git", "-C", ROOT, "describe", "--always", "--tags"], capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--cache", default=os.path.join(ROOT, "dist", "cache"))
    ap.add_argument("--no-programs", action="store_true")
    ap.add_argument("--sources", help="also write the programs' sources to this .tar")
    a = ap.parse_args()

    name = "arkstead-" + a.target
    stage = os.path.join(a.out, name)
    if os.path.exists(stage): shutil.rmtree(stage)
    os.makedirs(a.cache, exist_ok=True)

    fname, url = python_url(TARGETS[a.target])
    tgz = fetch(url, os.path.join(a.cache, fname))
    check_sha(tgz, fname)
    os.makedirs(stage)
    with tarfile.open(tgz) as t:
        # makes <stage>/python. terminfo isn't needed (no terminal UI) and its names clash on case-blind disks.
        keep = [m for m in t.getmembers() if "/share/terminfo/" not in m.name + "/"]
        t.extractall(stage, members=keep, filter="data")

    copy_code(os.path.join(stage, "app"))
    build_swift(a.target, os.path.join(stage, "app", "bin"))
    if not a.no_programs:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import programs
        work = os.path.join(a.out, "_work-" + a.target)
        if os.path.exists(work): shutil.rmtree(work)
        programs.install(a.target, os.path.join(stage, "app", "bin"), os.path.join(stage, "app", "licenses"), a.cache, work)
        shutil.rmtree(work)
        if a.sources: programs.sources(a.cache, a.sources)
    with open(os.path.join(stage, "app", "VERSION"), "w") as f: f.write(version() + "\n")

    win = a.target.startswith("windows")
    if win:
        with open(os.path.join(stage, "arkstead.cmd"), "w", newline="\r\n") as f: f.write(LAUNCHER_CMD)
        archive = shutil.make_archive(stage, "zip", a.out, name)
    else:
        p = os.path.join(stage, "arkstead")
        with open(p, "w") as f: f.write(LAUNCHER_SH)
        os.chmod(p, 0o755)
        os.chmod(os.path.join(stage, "app", "arkstead"), 0o755)
        archive = stage + ".tar.gz"
        with tarfile.open(archive, "w:gz") as t: t.add(stage, arcname=name)
    print("built", archive, "%.1f MB" % (os.path.getsize(archive) / 1048576), flush=True)


if __name__ == "__main__":
    main()

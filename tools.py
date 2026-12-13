"""Where Arkstead finds the programs it runs (ffmpeg, flac, cd-paranoia, ...). Every module asks here.

Order: ARKSTEAD_TOOLS (a folder, set by a bundle or by hand) → <code>/bin (a bundle's own copies, and the Swift helpers
built from tools/) → the PATH → the usual install places for Homebrew, MacPorts and Linux packages.
Nothing is ever installed from here; `arkstead tools` lists what's found and what's missing.
"""
import os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = os.path.join(HERE, "bin")
_COMMON = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin", "/home/linuxbrew/.linuxbrew/bin",
           "/usr/bin", "/bin", "/usr/sbin", "/sbin"]

# What each program is for, and whether Arkstead can do without it. need: "core" = most pages need it,
# "discs" = the Bring in station, "extra" = one feature. mac = only on macOS (comes with it).
PROGRAMS = {
    "ffmpeg":       ("core",  "plays, converts and cuts audio and video"),
    "ffprobe":      ("core",  "reads how long a song or video is"),
    "exiftool":     ("core",  "reads dates and places in photos"),
    "flac":         ("core",  "makes and checks FLAC files"),
    "metaflac":     ("core",  "reads and writes FLAC tags"),
    "fpcalc":       ("extra", "song fingerprints (AcoustID)"),
    "cd-paranoia":  ("discs", "reads audio CDs"),
    "ddrescue":     ("discs", "reads damaged data discs"),
    "dvdbackup":    ("discs", "copies video DVDs"),
    "bsdtar":       ("discs", "takes files out of a damaged disc copy"),
    "HandBrakeCLI": ("extra", "makes playable copies of DVDs"),
    "lego":         ("extra", "the secure address at home"),
}
MAC_ONLY = ["drutil", "diskutil", "hdiutil", "osascript", "say", "afplay"]


def search_path():
    """The folders searched, in order, as one PATH string."""
    dirs = [os.environ.get("ARKSTEAD_TOOLS", ""), BUNDLE] + os.environ.get("PATH", "").split(os.pathsep) + _COMMON
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d); out.append(d)
    return os.pathsep.join(out)


def find(name):
    """The full path of a program, or "" when it isn't anywhere."""
    return shutil.which(name, path=search_path()) or ""


def path(name):
    """Like find(), but gives back the bare name when it's missing, so running it fails with a clear 'not found'."""
    return find(name) or name


def _lib_fallback():
    """macOS: where a bundled dvdbackup finds libdvdcss (for encrypted DVDs) when it's installed. Never bundled."""
    if sys.platform != "darwin": return ""
    have = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
    extra = [d for d in ("/opt/homebrew/lib", "/usr/local/lib", "/opt/local/lib") if d not in have.split(":")]
    return ":".join([x for x in [have] + extra if x])


def env(base=None):
    """An environment for child processes whose PATH finds every program the same way."""
    e = dict(os.environ if base is None else base)
    e["PATH"] = search_path()
    if _lib_fallback(): e["DYLD_FALLBACK_LIBRARY_PATH"] = _lib_fallback()
    return e


def use_everywhere():
    """Make this process's own PATH the search path (for modules that run programs by bare name)."""
    os.environ["PATH"] = search_path()
    if _lib_fallback(): os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = _lib_fallback()


def python():
    """The Python that runs Arkstead's own scripts: the one running now."""
    return sys.executable or shutil.which("python3") or "python3"


def report():
    """Every program: found where, or missing, and what it's for."""
    rows = [{"name": n, "need": need, "for": why, "path": find(n)} for n, (need, why) in PROGRAMS.items()]
    if sys.platform == "darwin":
        rows += [{"name": n, "need": "mac", "for": "comes with macOS", "path": find(n)} for n in MAC_ONLY]
    return rows


def drive_folders():
    """(name, folder) for every drive that's plugged in: /Volumes on macOS; /media, /run/media and /mnt on Linux;
    drive letters on Windows. Missing places are simply empty."""
    if sys.platform == "darwin":
        roots = ["/Volumes"]
    elif os.name == "nt":
        return [(d + ":", d + ":\\") for d in "DEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(d + ":\\")]
    else:
        user = os.environ.get("USER") or ""
        roots = [os.path.join("/media", user), os.path.join("/run/media", user), "/media", "/mnt"] if user else ["/media", "/mnt"]
    out, seen = [], set()
    for r in roots:
        try: names = sorted(os.listdir(r))
        except OSError: continue
        for n in names:
            p = os.path.join(r, n)
            if p in seen or (sys.platform != "darwin" and not os.path.ismount(p)): continue
            seen.add(p); out.append((n, p))
    return out


def running(pattern):
    """Is a process whose command line contains pattern running? False when that can't be asked (no pgrep)."""
    import subprocess
    try: return subprocess.run(["pgrep", "-f", pattern], capture_output=True, timeout=5).returncode == 0
    except Exception: return False

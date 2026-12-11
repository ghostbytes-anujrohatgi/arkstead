"""A lighter copy of a song for phones on mobile data or a weak signal: AAC at 160 kbit/s, made with ffmpeg the first
time it's asked for and kept in Arkstead's cache (never in the archive). A lossy song that's already small is sent
as it is. The archive's own files are only read.
"""
import hashlib, os, shutil, subprocess, threading

from paths import SYSTEM

DIR = os.path.join(SYSTEM, "cache", "light")
KBPS = 160
LOSSLESS = {"flac", "wav", "aif", "aiff", "ape", "wv", "alac", "caf"}
SMALL_OK = {"mp3", "aac", "ogg", "oga", "opus"}          # already lossy: send as is
MAX_FILES = 600                                          # about 6 GB at most; the oldest go first
_locks, _glock = {}, threading.Lock()


def _ffmpeg():
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.exists(p): return p
    return shutil.which("ffmpeg") or ""


def _encoder(ff):
    try:
        out = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10).stdout
        return "aac_at" if " aac_at " in out else "aac"      # Apple's own AAC encoder sounds better where it's there
    except Exception:
        return "aac"


_ENC = {}


def wanted(full):
    """True when a lighter copy makes sense for this file."""
    ext = full.rsplit(".", 1)[-1].lower()
    if ext in SMALL_OK: return False
    if ext in LOSSLESS: return True
    if ext in ("m4a", "mp4", "m4b"):                    # ALAC inside m4a is big; AAC m4a is already light
        return _bitrate(full) > 400
    return False


def _bitrate(full):
    """Average kbit/s from size and length (ffprobe), or 0."""
    probe = _ffmpeg().replace("ffmpeg", "ffprobe")
    try:
        d = float(subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", full],
                                 capture_output=True, text=True, timeout=15).stdout.strip() or 0)
        return os.path.getsize(full) * 8 / 1000 / d if d > 0 else 0
    except Exception:
        return 0


def path_for(full):
    """The lighter copy's path, made now if it isn't there yet (a few seconds for a song). None: send the original."""
    if not wanted(full): return None
    ff = _ffmpeg()
    if not ff: return None
    st = os.stat(full)
    key = hashlib.sha256(("%s|%d|%d|%d" % (full, st.st_size, int(st.st_mtime), KBPS)).encode()).hexdigest()[:24]
    out = os.path.join(DIR, key + ".m4a")
    if os.path.exists(out): return out
    with _glock: lk = _locks.setdefault(key, threading.Lock())
    with lk:
        if os.path.exists(out): return out
        os.makedirs(DIR, exist_ok=True)
        tmp = out + ".part.m4a"
        enc = _ENC.get("e") or _ENC.setdefault("e", _encoder(ff))
        r = subprocess.run([ff, "-nostdin", "-v", "error", "-y", "-i", full, "-map", "0:a:0", "-vn", "-c:a", enc, "-b:a", "%dk" % KBPS,
                            "-ac", "2", "-movflags", "+faststart", tmp], capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 1000:
            try: os.remove(tmp)
            except OSError: pass
            return None
        os.replace(tmp, out)
        _trim()
    return out


def _trim():
    try:
        fs = sorted((os.path.join(DIR, f) for f in os.listdir(DIR) if f.endswith(".m4a") and ".part" not in f), key=os.path.getmtime)
        for f in fs[:-MAX_FILES]: os.remove(f)
    except OSError:
        pass

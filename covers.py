"""Cover editor: straighten, crop and colour-correct an album cover with bin/covertool (Vision + Core Image, on this Mac).

Sources are an album's existing cover or a photo you upload. Nothing is ever written over: the photo you started from
is kept, and an album's previous cover is kept next to the new one as cover-original.<ext> the first time it's replaced.
"""
import base64, hashlib, json, os, re, shutil, subprocess, time

from paths import SYSTEM, ARCHIVE
import media

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "bin", "covertool")
WORK = os.path.join(SYSTEM, "covers-work")
MUSIC = os.path.join(ARCHIVE, __import__("ruleset").folder("music"))
COVER_NAMES = ("cover.jpg", "folder.jpg", "cover.png", "front.jpg")
NUM_OPTS = {"exposure": (-3, 3), "brightness": (-1, 1), "contrast": (0, 4), "saturation": (0, 4), "warmth": (-1, 1),
            "highlights": (0, 1), "shadows": (-1, 1), "blackpoint": (0, 0.5), "whitepoint": (0.5, 1), "temp": (2000, 12000),
            "tint": (-100, 100), "inset": (0, 0.2)}


def _album_dir(rel):
    full = os.path.realpath(os.path.join(ARCHIVE, (rel or "").strip("/")))
    if not full.startswith(os.path.realpath(MUSIC) + os.sep) or not os.path.isdir(full): raise ValueError("not an album folder")
    return full


def _existing_cover(folder):
    return next((os.path.join(folder, n) for n in COVER_NAMES if os.path.isfile(os.path.join(folder, n))), None)


def _src(token):
    """'up:<file>' (an uploaded photo in the work folder) or 'album:<rel folder>' (that album's current cover)."""
    token = str(token or "")
    if token.startswith("up:"):
        name = os.path.basename(token[3:])
        p = os.path.join(WORK, name)
        if not re.match(r"^up-[0-9a-f]{16}\.(jpe?g|png|heic|tiff?)$", name, re.I) or not os.path.isfile(p): raise ValueError("that photo is gone; upload it again")
        return p
    if token.startswith("album:"):
        p = _existing_cover(_album_dir(token[6:]))
        if not p: raise ValueError("this album has no cover yet; upload a photo of the sleeve")
        return p
    raise ValueError("pick a cover or upload a photo")


def upload(name, data_b64):
    os.makedirs(WORK, exist_ok=True)
    raw = base64.b64decode(data_b64.split(",", 1)[-1])
    if len(raw) > 40 * 1024 * 1024: raise ValueError("that photo is over 40 MB")
    ext = (os.path.splitext(name or "")[1].lower() or ".jpg").lstrip(".")
    if ext not in ("jpg", "jpeg", "png", "heic", "tif", "tiff"): raise ValueError("use a JPEG, PNG, HEIC or TIFF photo")
    fn = "up-%s.%s" % (hashlib.sha256(raw).hexdigest()[:16], ext)
    with open(os.path.join(WORK, fn), "wb") as f: f.write(raw)
    return {"src": "up:" + fn}


def _run(args, timeout=60):
    if not os.path.exists(TOOL): raise ValueError("the cover tool isn't built (bin/covertool)")
    r = subprocess.run([TOOL] + args, capture_output=True, text=True, timeout=timeout)
    try: out = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception: raise ValueError((r.stderr or r.stdout or "cover tool failed").strip()[-300:])
    if not out.get("ok", True) or out.get("error"): raise ValueError(out.get("error") or "cover tool failed")
    return out


def _opts(o):
    o = o or {}; a = []
    for k, (lo, hi) in NUM_OPTS.items():
        if o.get(k) is None or o.get(k) == "": continue
        a += ["--" + k, "%g" % max(lo, min(hi, float(o[k])))]
    if str(o.get("rotate", "0")) in ("90", "180", "270"): a += ["--rotate", str(o["rotate"])]
    if o.get("square") in ("auto", "yes", "no"): a += ["--square", o["square"]]
    if o.get("enhance") in ("yes", "no"): a += ["--enhance", o["enhance"]]
    a += ["--size", str(int(o.get("size") or 1200))]
    return a


def _corners(c):
    if not c: return None
    v = [max(0.0, min(1.0, float(x))) for x in c]
    if len(v) != 8: raise ValueError("four corners are needed")
    return ",".join("%.4f" % x for x in v)


def detect(token):
    return _run(["detect", _src(token)])


def render(token, corners=None, opts=None, out=None):
    src = _src(token)
    os.makedirs(WORK, exist_ok=True)
    key = hashlib.sha256(json.dumps([src, corners, opts], sort_keys=True).encode()).hexdigest()[:16]
    out = out or os.path.join(WORK, "pv-%s.jpg" % key)
    cs = _corners(corners)
    args = (["manual", src, out, "--corners", cs] if cs else ["auto", src, out]) + _opts(opts)
    res = _run(args, timeout=120)
    _tidy()
    return {"id": os.path.basename(out), "result": res}


def preview_file(pid):
    name = os.path.basename(pid or "")
    p = os.path.join(WORK, name)
    if not re.match(r"^(pv|up)-[0-9a-f]{16}\.(jpe?g|png|heic|tiff?)$", name, re.I) or not os.path.isfile(p): raise ValueError("no such preview")
    return p


def save(token, album, corners=None, opts=None):
    """Write the edited cover into the album folder as cover.jpg. The old cover (first time only) and an uploaded
    photo are kept next to it; nothing is deleted."""
    folder = _album_dir(album)
    src = _src(token)
    tmp = os.path.join(folder, ".cover-editing-%d.jpg" % int(time.time() * 1000))   # same drive, so the swap is atomic
    try: render(token, corners, opts, out=tmp)
    except Exception:
        if os.path.exists(tmp): os.remove(tmp)
        raise
    dest = os.path.join(folder, "cover.jpg")
    kept = []
    old = _existing_cover(folder)
    if old:
        keep = os.path.join(folder, "cover-original" + os.path.splitext(old)[1].lower())
        if not os.path.exists(keep): shutil.copy2(old, keep); kept.append(os.path.basename(keep))
    if token.startswith("up:"):
        ph = os.path.join(folder, "cover-photo" + os.path.splitext(src)[1].lower())
        if not os.path.exists(ph): shutil.copy2(src, ph); kept.append(os.path.basename(ph))
    os.replace(tmp, dest)
    rel = os.path.relpath(dest, ARCHIVE)
    media.audit("cover-edited", dest=rel, reason="straightened / colour-corrected" + (" · kept " + ", ".join(kept) if kept else ""),
                size=os.path.getsize(dest))
    try:
        import uiapi; uiapi.library_forget()
    except Exception: pass
    return {"ok": True, "cover": rel, "kept": kept}


def _tidy(days=2):
    """Previews and uploads in the work folder are ours and short-lived."""
    cut = time.time() - days * 86400
    try:
        for n in os.listdir(WORK):
            p = os.path.join(WORK, n)
            if n.startswith(("pv-", "save-")) and os.path.getmtime(p) < cut: os.remove(p)
    except OSError: pass


# ------------------------------------------------------------------ online covers for albums that have none
ONLINE_HOSTS = ("dzcdn.net", "mzstatic.com")      # Deezer and Apple artwork CDNs; anything else is refused


def online(album, artist=None, title=None):
    """Cover candidates from Deezer and iTunes by artist and album name (nothing else is sent)."""
    import onlinelookup
    _album_dir(album)
    if not title:
        parts = (album or "").strip("/").split("/")
        import ruleset
        title = ruleset.parse_album_folder(parts[-1])[1]; artist = artist or (parts[-2] if len(parts) > 1 else "")
    title = re.sub(r"\s*\[[^\]]*\]$", "", title or "")
    out = []
    for c in onlinelookup.deezer(artist or "", title, limit=3) + onlinelookup.itunes(artist or "", title, limit=3):
        if not c.get("cover"): continue
        thumb = c["cover"][-1].replace("1000x1000", "250x250").replace("600x600bb", "250x250bb")
        out.append({"source": c["source"], "artist": c.get("artist"), "title": c.get("title"), "date": (c.get("date") or "")[:4],
                    "tracks": len(c.get("tracks") or []), "url": c["cover"][-2] if len(c["cover"]) > 1 else c["cover"][0], "thumb": thumb})
    return {"candidates": out, "sent": "%s — %s" % (artist or "", title)}


def save_online(album, url):
    import urllib.parse, onlinelookup
    folder = _album_dir(album)
    host = urllib.parse.urlparse(url or "").hostname or ""
    if not any(host == h or host.endswith("." + h) for h in ONLINE_HOSTS): raise ValueError("that picture isn't from Deezer or Apple")
    data = onlinelookup._get(url, raw=True, timeout=30)
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"): raise ValueError("that download isn't a picture")
    tmp = os.path.join(folder, ".cover-online-%d.jpg" % int(time.time() * 1000))
    with open(tmp, "wb") as f: f.write(data)
    if data[:3] != b"\xff\xd8\xff":
        subprocess.run(["sips", "-s", "format", "jpeg", tmp, "--out", tmp], capture_output=True)
    kept = []
    old = _existing_cover(folder)
    if old:
        keep = os.path.join(folder, "cover-original" + os.path.splitext(old)[1].lower())
        if not os.path.exists(keep): shutil.copy2(old, keep); kept.append(os.path.basename(keep))
    dest = os.path.join(folder, "cover.jpg")
    os.replace(tmp, dest)
    rel = os.path.relpath(dest, ARCHIVE)
    media.audit("cover-added", dest=rel, reason="online cover from " + host + (" · kept " + ", ".join(kept) if kept else ""), size=os.path.getsize(dest))
    try:
        import uiapi; uiapi.library_forget()
    except Exception: pass
    return {"ok": True, "cover": rel, "kept": kept}


def api(body):
    act = body.get("action")
    if act == "online": return online(body.get("album"), body.get("artist"), body.get("title"))
    if act == "save-online": return save_online(body.get("album"), body.get("url"))
    if act == "upload": return upload(body.get("name"), body.get("data") or "")
    if act == "detect": return detect(body.get("src"))
    if act == "preview": return render(body.get("src"), body.get("corners"), body.get("opts"))
    if act == "save": return save(body.get("src"), body.get("album"), body.get("corners"), body.get("opts"))
    raise ValueError("unknown action")

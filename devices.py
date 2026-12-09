#!/usr/bin/env python3
"""Devices: keep a music player, SD card, car USB stick (anything that mounts as a drive) filled from a View.

Devices get COPIES (links can't point from a separate drive back into the archive).

Safety:
  * The archive is only read.  Nothing is ever written to the archive drive or to a drive that holds a source.
  * On the device we only touch files listed in our own manifest (<folder>/.arkstead-sync.json).
    Your own files on the device are never removed or overwritten.
  * Copies to a player are size-checked (they're spare copies; the archive keeps the original); copies back into
    the archive are checked with sha256. Every copy is written to the audit log.
"""
import datetime as dt, json, os, plistlib, re, shutil, sqlite3, subprocess, threading, time

import media

SYSTEM, ARCHIVE = media.SYSTEM, media.ARCHIVE
DEV_JSON = os.path.join(SYSTEM, "devices.json")
MANIFEST = ".arkstead-sync.json"
CARD_TOKEN = ".arkstead-card.json"      # at the root of a "cassette" (swappable SD card): who it is, what's on it
DEFAULT_LAYOUT = "{artist}/{year} - {album}/{track} {title}"
FAT_BAD = re.compile(r'[?*"<>|]')
jobs = {}
_vol_cache = {}
_seen = set()          # drives the plug-in watcher has already seen mounted


def audit(event, **f): media.audit(event, **f)


# Folder layouts players expect. A device or cassette can use one of these or its own; the last one used for
# a player model (e.g. "Snowsky Echo Nano") is remembered and offered the next time.
LAYOUT_PRESETS = [
    {"id": "artist-album", "name": "Artist / Album / 01 Title", "layout": "{artist}/{album}/{track} {title}",
     "note": "What most music players (Snowsky, FiiO, Shanling, Rockbox) browse best by folder."},
    {"id": "artist-year-album", "name": "Artist / Year - Album / 01 Title", "layout": "{artist}/{year} - {album}/{track} {title}",
     "note": "Albums sorted by year under each artist."},
    {"id": "album-only", "name": "Artist - Album / 01 Title (one folder level)", "layout": "{artist} - {album}/{track} {title}",
     "note": "For car stereos and players that only show one level of folders."},
    {"id": "letter", "name": "A–Z / Artist - Album / 01 Title", "layout": "{letter}/{artist} - {album}/{track} {title}",
     "note": "Big libraries on small screens: jump by first letter."},
    {"id": "flat", "name": "Everything in one folder (Artist - Title)", "layout": "{artist} - {title}",
     "note": "Simple players, shuffle-only players, some kids' players."},
    {"id": "archive", "name": "Same as the archive (Shelf / Artist / Year - Album)", "layout": "{shelf}/{artist}/{year} - {album}/{track} {title}",
     "note": "Mirror the archive's own layout."},
]
PLAYER_LAYOUTS = os.path.join(SYSTEM, "player-layouts.json")


def player_layouts():
    try:
        with open(PLAYER_LAYOUTS) as f: return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def remember_player_layout(player, layout):
    player, layout = (player or "").strip(), (layout or "").strip()
    if not player or not layout: return
    pl = player_layouts(); pl[player.lower()] = {"player": player, "layout": layout}
    tmp = PLAYER_LAYOUTS + ".tmp"
    with open(tmp, "w") as f: json.dump(pl, f, indent=1)
    os.replace(tmp, PLAYER_LAYOUTS)


def check_layout(layout):
    """A layout must name the file (title or filename) and only use known placeholders."""
    import re as _re
    layout = (layout or "").strip().strip("/")
    if not layout: return ""
    known = {"artist", "albumartist", "album", "year", "title", "track", "letter", "format", "quality", "date", "yyyy", "mm", "dd",
             "shelf", "filename", "folder"}
    bad = [t for t in _re.findall(r"\{(\w+)\}", layout) if t not in known]
    if bad: raise ValueError("unknown placeholder: {%s}" % bad[0])
    last = layout.split("/")[-1]
    if not _re.search(r"\{(title|filename)\}", last): raise ValueError("the last part has to name the song: use {title} or {filename}")
    if ".." in layout.split("/"): raise ValueError("bad layout")
    return layout


def layout_preview(body):
    """A few real paths from the library with this layout, so you see what lands on the player."""
    layout = check_layout(body.get("layout")) or DEFAULT_LAYOUT
    q = body.get("query")
    if not q:
        v = next((x for x in media.load_views() if x["id"] == body.get("view")), None)
        q = v["query"] if v else {"type": ["music"], "group": "track"}
    p = media.preview_view({"name": "Preview", "layout": layout, "query": q})
    folder = (body.get("folder") or "").strip("/")
    return {"layout": layout, "count": p["count"], "folders": p["folders"],
            "sample": [(folder + "/" if folder else "") + s for s in p["sample"][:12]]}


# ---------------------------------------------------------------- volumes
def vol_info(mount):
    """diskutil facts for a mounted volume (cached per mount + inode)."""
    try: key = (mount, os.stat(mount).st_ino)
    except OSError: return None
    if key in _vol_cache: return _vol_cache[key]
    try:
        p = plistlib.loads(subprocess.run(["diskutil", "info", "-plist", mount], capture_output=True, timeout=15).stdout)
    except Exception:
        p = {}
    du = shutil.disk_usage(mount)
    info = {"mount": mount, "name": os.path.basename(mount), "uuid": p.get("VolumeUUID") or p.get("DiskUUID") or "",
            "fs": (p.get("FilesystemType") or "").lower(), "fs_name": p.get("FilesystemUserVisibleName") or p.get("FilesystemName") or "",
            "internal": bool(p.get("Internal")), "removable": bool(p.get("Removable") or p.get("RemovableMedia") or p.get("Ejectable")),
            "writable": bool(p.get("WritableVolume", True)), "total": du.total, "free": du.free, "model": p.get("MediaName") or p.get("IORegistryEntryName") or "",
            "disk": p.get("ParentWholeDisk") or ""}
    _vol_cache[key] = info
    return info


_usb_cache = {"t": 0, "map": {}}


def usb_map():
    """Which USB device each whole disk belongs to: a player with a card slot shows up as two disks on one USB device."""
    if time.time() - _usb_cache["t"] < 4: return _usb_cache["map"]
    out = {}
    try:
        tree = plistlib.loads(subprocess.run(["ioreg", "-r", "-c", "IOUSBHostDevice", "-l", "-a"], capture_output=True, timeout=10).stdout or b"<plist><array/></plist>")
    except Exception:
        tree = []
    def disks(n, acc):
        for ch in n.get("IORegistryEntryChildren", []) or []:
            if ch.get("IOObjectClass") == "IOUSBHostDevice": continue        # a hub's other devices are not this one
            b = ch.get("BSD Name")
            if isinstance(b, str) and re.match(r"^disk\d+$", b): acc.add(b)
            disks(ch, acc)
        return acc
    def walk(n):
        if n.get("IOObjectClass") == "IOUSBHostDevice":
            key = "%s:%s:%s" % (n.get("idVendor", ""), n.get("idProduct", ""), n.get("USB Serial Number") or n.get("kUSBSerialNumberString") or "")
            for b in disks(n, set()): out[b] = {"usb": key, "usb_name": n.get("USB Product Name") or ""}
        for ch in n.get("IORegistryEntryChildren", []) or []: walk(ch)       # through hub ports to the devices on them
    for n in (tree if isinstance(tree, list) else [tree]): walk(n)
    _usb_cache.update(t=time.time(), map=out)
    return out


def protected_uuids():
    """Archive drive + every drive that holds a source: never written to."""
    out = set()
    try:
        a = vol_info("/Volumes/" + ARCHIVE.split("/")[2])
        if a and a["uuid"]: out.add(a["uuid"])
    except Exception: pass
    try:
        c = sqlite3.connect("file:%s?mode=ro" % os.path.join(SYSTEM, "catalog.db"), uri=True, timeout=10)
        for (v,) in c.execute("SELECT volume FROM sources"):
            try: u = json.loads(v or "{}").get("volume_uuid")
            except ValueError: u = None
            if u: out.add(u)
        c.close()
    except Exception: pass
    try:
        import mirror
        out |= mirror.uuids()          # mirror drives belong to the backup, never to a device
    except Exception: pass
    return out


def volumes():
    prot = protected_uuids()
    out = []
    for n in sorted(os.listdir("/Volumes")):
        m = os.path.join("/Volumes", n)
        if not os.path.ismount(m) or os.path.realpath(m) == "/" or n in ("Recovery", "Preboot", "VM", "Update"): continue
        i = vol_info(m)
        if not i or i["internal"] and not i["removable"]: continue
        i = dict(i, protected=i["uuid"] in prot)
        i["free"] = shutil.disk_usage(m).free
        i.update(usb_map().get(i.get("disk") or "", {}))
        tok = read_token(m)
        i["card"] = tok.get("card_id") if tok else None
        i["card_label"] = tok.get("label") if tok else None
        out.append(i)
    return out


# ---------------------------------------------------------------- config
def load():
    try:
        with open(DEV_JSON) as f: return json.load(f)
    except FileNotFoundError: return []


_dlock = threading.RLock()


def save(ds):
    # a temp file of its own per writer: a sync finishing and a page refresh can save at the same moment
    with _dlock:
        tmp = "%s.%d.%d.tmp" % (DEV_JSON, os.getpid(), threading.get_ident())
        with open(tmp, "w") as f: json.dump(ds, f, indent=1)
        os.replace(tmp, DEV_JSON)


def _merge_save(changes):
    """Save a few fields for some devices onto a fresh copy of the list, so a page refresh never undoes what a
    sync saved a moment earlier.  changes: {device id: {field: value}}"""
    with _dlock:
        ds = load()
        for d in ds:
            d.update(changes.get(d["id"], {}))
        save(ds)


def mount_of(d, vs=None):
    for v in (vs if vs is not None else volumes()):
        if d.get("kind") in ("cassette", "card"):
            if v.get("card") == d["id"]: return v          # a card is known by the label file on it, not the slot, drive or format
        elif d.get("uuid") and v["uuid"] == d["uuid"] and not v.get("card"): return v
    return None


# ---------------------------------------------------------------- cassettes (swappable SD cards)
def read_token(mount):
    try:
        with open(os.path.join(mount, CARD_TOKEN)) as f:
            t = json.load(f)
        return t if t.get("app") == "Arkstead" and t.get("card_id") else None
    except (OSError, ValueError):
        return None


def write_token(mount, d, extra=None):
    t = read_token(mount) or {}
    t.update(app="Arkstead", kind="cassette", card_id=d["id"], label=d["name"], color=d.get("color"), player=d.get("player"),
             folder=d.get("folder"), source=_source_info(d),
             note="Written by Arkstead. This card is a 'cassette': a swappable song set. Delete this file to forget it.")
    if extra: t.update(extra)
    tmp = os.path.join(mount, CARD_TOKEN + ".tmp")
    with open(tmp, "w") as f: json.dump(t, f, indent=1)
    os.replace(tmp, os.path.join(mount, CARD_TOKEN))
    try: os.unlink(os.path.join(mount, "._" + CARD_TOKEN))
    except OSError: pass
    return t


def _source_info(d):
    if d.get("query"): return {"kind": "search", "query": d["query"], "name": d.get("source_name") or "Search"}
    v = next((x for x in media.load_views() if x["id"] == d.get("view")), None)
    return {"kind": "view", "view": d.get("view"), "name": v["name"] if v else d.get("view")}


def _next_card_id(ds):
    n = max([int(x["id"][3:]) for x in ds if re.match(r"^CS-\d{4}$", x.get("id", ""))] + [0]) + 1
    return "CS-%04d" % n


COLORS = ("#5cc8ff", "#7ad6c8", "#ffc24a", "#ff8a7a", "#a99bff", "#9be36b", "#f2f2f2", "#ff7ac8")


def save_cassette(body):
    """Make a cassette from a plugged-in card (writes only the small token file), or change one."""
    ds = load()
    old = next((x for x in ds if x["id"] == body.get("id") and x.get("kind") == "cassette"), None)
    label = (body.get("label") or "").strip()[:60]
    if not label: raise ValueError("give the cassette a label")
    q, view = body.get("query"), body.get("view")
    if q:
        if not isinstance(q, dict): raise ValueError("bad search")
    elif not any(x["id"] == view for x in media.load_views()):
        raise ValueError("pick a view or a search to fill the cassette from")
    folder = (body.get("folder") or "Music").strip().strip("/") or "Music"
    if ".." in folder.split("/"): raise ValueError("bad folder")
    vs = volumes()
    v = None
    if not old:
        v = next((x for x in vs if x["uuid"] == body.get("uuid")), None)
        if not v: raise ValueError("put the SD card in and pick it")
        if v["protected"]: raise ValueError("%s holds the archive or a source — it can't be a cassette" % v["name"])
        if not v["writable"]: raise ValueError("%s is read-only (check the card's lock switch)" % v["name"])
        if v.get("card"): raise ValueError("that card is already cassette %s" % v["card"])
        if any(x.get("uuid") == v["uuid"] and x.get("kind") != "cassette" for x in ds):
            raise ValueError("that drive is set up as a device; forget it there first")
    color = body.get("color") if body.get("color") in COLORS else (old or {}).get("color") or COLORS[len(ds) % len(COLORS)]
    d = dict(old or {}, id=(old or {}).get("id") or _next_card_id(ds), kind="cassette", name=label, color=color,
             player=(body.get("player") or "").strip()[:60], folder=folder, layout=check_layout(body.get("layout")),
             fit=body.get("fit") or "favorites", auto=bool(body.get("auto", False)), remove=True,
             tags=clean_tags(body["tags"]) if "tags" in body else (old or {}).get("tags", []))
    if q: d["query"] = q; d["source_name"] = (body.get("source_name") or "Search").strip()[:60]; d.pop("view", None)
    else: d["view"] = view; d.pop("query", None); d.pop("source_name", None)
    if v: d.update(uuid=v["uuid"], volume=v["name"], fs=v["fs"], total=v["total"], created=dt.datetime.now().isoformat(timespec="seconds"))
    remember_player_layout(d.get("player"), d.get("layout"))
    save([x for x in ds if x["id"] != d["id"]] + [d])
    mv = v or mount_of(d, vs)
    if mv: write_token(mv["mount"], d)
    audit("cassette-saved", source=d["id"], dest_abs=mv["mount"] if mv else None, reason="%s · %s" % (label, _source_info(d)["name"]))
    try:
        import cassettes; cassettes.snapshot(d, "changed by you" if old else "made")
    except Exception: pass
    return d


# ---------------------------------------------------------------- SD cards in a player (removable storage)
def _next_sd_id(ds):
    n = max([int(x["id"][3:]) for x in ds if re.match(r"^SD-\d{4}$", x.get("id", ""))] + [0]) + 1
    return "SD-%04d" % n


def write_card_token(mount, d, event=None, extra=None):
    """The label file on a removable card: who it is, which player it belongs to, and its history.
    Read whenever a card goes in, so a card is recognised in any player, slot or reader."""
    t = read_token(mount) or {}
    hist = (t.get("history") or [])[-49:]
    if event: hist.append(dict({"ts": dt.datetime.now().isoformat(timespec="seconds"), "event": event}, **(extra or {})))
    t.update(app="Arkstead", kind="card", card_id=d["id"], label=d.get("label") or d["name"], player=d.get("parent_name") or "",
             player_id=d.get("parent"), folder=d.get("folder"), created=d.get("created"), history=hist,
             note="Written by Arkstead. This card belongs to a player; it holds songs Arkstead put here. Delete this file to forget it.")
    if extra: t.update({k: v for k, v in extra.items() if k in ("last_sync", "songs", "bytes", "cassettes", "view")})
    tmp = os.path.join(mount, CARD_TOKEN + ".tmp")
    with open(tmp, "w") as f: json.dump(t, f, indent=1)
    os.replace(tmp, os.path.join(mount, CARD_TOKEN))
    try: os.unlink(os.path.join(mount, "._" + CARD_TOKEN))
    except OSError: pass
    return t


def setup_card(parent_id, uuid, label=""):
    """Use a card in a player as that player's removable storage. Only a small label file is written now."""
    ds = load()
    par = next((x for x in ds if x["id"] == parent_id and x.get("kind") not in ("cassette", "card")), None)
    if not par: raise ValueError("no such player")
    v = next((x for x in volumes() if x["uuid"] == uuid), None)
    if not v: raise ValueError("put the card in and try again")
    if v["protected"]: raise ValueError("%s holds the archive or a source — never written to" % v["name"])
    if not v["writable"]: raise ValueError("%s is read-only (check the card's lock switch)" % v["name"])
    if v.get("card") and any(x["id"] == v["card"] for x in ds): raise ValueError("that card is already set up")
    if any(x.get("uuid") == v["uuid"] for x in ds): raise ValueError("that drive is already set up as a device")
    n = sum(1 for x in ds if x.get("kind") == "card" and x.get("parent") == parent_id) + 1
    label = (label or "").strip()[:40] or ("SD card %d" % n if n > 1 else "SD card")
    d = {k: par[k] for k in ("folder", "layout", "formats", "max_rate", "max_bits", "convert", "remove") if k in par}
    d.update(id=_next_sd_id(ds), kind="card", parent=parent_id, parent_name=par["name"], label=label, name="%s · %s" % (par["name"], label),
             fit="favorites", auto=True, cassettes=[], view=None, uuid=v["uuid"], volume=v["name"], fs=v["fs"], total=v["total"],
             created=dt.datetime.now().isoformat(timespec="seconds"))
    for x in ds:
        if x["id"] == parent_id: x["card_slot"] = True; x["usb"] = v.get("usb") or x.get("usb")
    save(ds + [d])
    write_card_token(v["mount"], d, "set up", {"size": v["total"]})
    audit("card-setup", source=d["id"], dest_abs=v["mount"], reason="%s · removable storage in %s" % (label, par["name"]))
    return d


def rename_card(cid, label):
    ds = load()
    d = next((x for x in ds if x["id"] == cid and x.get("kind") == "card"), None)
    if not d: raise ValueError("no such card")
    d["label"] = (label or "").strip()[:40] or d.get("label"); d["name"] = "%s · %s" % (d.get("parent_name", ""), d["label"])
    save(ds)
    mv = mount_of(d)
    if mv: write_card_token(mv["mount"], d, "renamed")
    return d


def clean_tags(tags):
    """Free-form tags for cassettes (e.g. car, kids, workout). Lower-case, short, no duplicates."""
    if isinstance(tags, str): tags = tags.split(",")
    out = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t)).strip().lower()[:24]
        if t and t not in out: out.append(t)
    return out[:12]


def set_tags(cid, tags):
    ds = load()
    d = next((x for x in ds if x["id"] == cid and x.get("kind") == "cassette"), None)
    if not d: raise ValueError("no such cassette")
    d["tags"] = clean_tags(tags); save(ds)
    return {"id": cid, "tags": d["tags"]}


def adopt_cassette(uuid):
    """A card with an Arkstead token we don't know (another computer, or a reset): add it to the shelf as it is."""
    v = next((x for x in volumes() if x["uuid"] == uuid), None)
    t = read_token(v["mount"]) if v else None
    if not t: raise ValueError("no Arkstead cassette on that drive")
    ds = load()
    if any(x["id"] == t["card_id"] for x in ds): raise ValueError("already on the shelf")
    src = t.get("source") or {}
    d = {"id": t["card_id"], "kind": "cassette", "name": t.get("label") or t["card_id"], "color": t.get("color") or COLORS[0],
         "player": t.get("player") or "", "folder": t.get("folder") or "Music", "layout": "", "fit": "favorites", "auto": False, "remove": True,
         "uuid": v["uuid"], "volume": v["name"], "fs": v["fs"], "total": v["total"]}
    if src.get("kind") == "search": d.update(query=src.get("query") or {}, source_name=src.get("name") or "Search")
    else: d["view"] = src.get("view") or (media.load_views() or [{"id": ""}])[0]["id"]
    save(ds + [d])
    audit("cassette-adopted", source=d["id"], dest_abs=v["mount"])
    return d


def _view_for(d, view_id=None):
    if view_id: return next((x for x in media.load_views() if x["id"] == view_id), None)
    if d.get("query"):
        return {"id": "search:" + d["id"], "name": d.get("source_name") or "Search", "layout": DEFAULT_LAYOUT, "query": d["query"]}
    return next((x for x in media.load_views() if x["id"] == d.get("view")), None)


def upsert(body):
    name = (body.get("name") or "").strip()
    if not name: raise ValueError("give the device a name")
    uuid = body.get("uuid") or ""
    v = next((x for x in volumes() if x["uuid"] == uuid), None) if uuid else None
    ds = load()
    old = next((x for x in ds if x["id"] == body.get("id")), None)
    if not old and not v: raise ValueError("plug the device in and pick its drive")
    if v and v["protected"]: raise ValueError("%s holds the archive or a source — devices can't be written there" % v["name"])
    if body.get("view") and not any(x["id"] == body.get("view") for x in media.load_views()): raise ValueError("that view no longer exists")
    if not body.get("view") and not (old or {}).get("cassettes") and not body.get("cassettes"):
        pass          # fine: cassettes can be added next
    folder = (body.get("folder") or "Music").strip().strip("/") or "Music"
    if ".." in folder.split("/"): raise ValueError("bad folder")
    did = (old or {}).get("id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "device"
    d = dict(old or {}, id=did, name=name, view=body.get("view") or None, folder=folder,
             layout=check_layout(body.get("layout")), fit=body.get("fit") or "favorites",
             auto=bool(body.get("auto", True)), remove=bool(body.get("remove", True)), kind=body.get("kind") or "drive",
             formats=[f for f in (body.get("formats") or (old or {}).get("formats") or ALL_FORMATS) if f in ALL_FORMATS],
             max_rate=int(body.get("max_rate") or 0), max_bits=int(body.get("max_bits") or 0),
             convert=body.get("convert") if body.get("convert") in CONVERT_MODES else (old or {}).get("convert") or "lossless",
             playlists=body.get("playlists") if body.get("playlists") in PLAYLIST_MODES else (old or {}).get("playlists") or "m3u8")
    if v: d.update(uuid=v["uuid"], volume=v["name"], fs=v["fs"], total=v["total"])
    remember_player_layout(body.get("name"), body.get("layout"))
    save([x for x in ds if x["id"] != did] + [d])
    return d


def forget(did):
    save([x for x in load() if x["id"] != did])
    return {"forgot": did, "note": "Files already on the device were left there."}


# ---------------------------------------------------------------- planning
def _clean_fat(rel, fat):
    if not fat: return rel
    return "/".join(FAT_BAD.sub("_", p).rstrip(" .") or "_" for p in rel.split("/"))


def read_manifest(root):
    try:
        with open(os.path.join(root, MANIFEST)) as f: return json.load(f)
    except (FileNotFoundError, ValueError): return {"files": {}}


def write_manifest(root, man):
    tmp = os.path.join(root, MANIFEST + ".tmp")
    with open(tmp, "w") as f: json.dump(man, f)
    os.replace(tmp, os.path.join(root, MANIFEST))


MEDIA_EXTS = {"flac", "mp3", "m4a", "aac", "alac", "wav", "aiff", "aif", "ogg", "opus", "wma", "mp4", "m4v", "mov", "mkv", "avi"}


def _foreign(root, have, cap=500):
    """Media files on the device that Arkstead didn't put there (always left alone)."""
    out = []
    if not root or not os.path.isdir(root): return out
    for dp, dns, fns in os.walk(root):
        dns[:] = [x for x in dns if not x.startswith(".")]
        for fn in fns:
            if fn.startswith(".") or fn.rsplit(".", 1)[-1].lower() not in MEDIA_EXTS: continue
            rel = os.path.relpath(os.path.join(dp, fn), root)
            if rel in have: continue
            try: size = os.path.getsize(os.path.join(dp, fn))
            except OSError: size = 0
            out.append({"rel": rel, "size": size})
            if len(out) >= cap: return out
    return out


LOSSLESS = {"flac", "wav", "aif", "aiff"}
AAC_BPS = 256000
ALL_FORMATS = ["flac", "mp3", "m4a", "wav", "aiff", "ogg", "opus"]
CONVERT_MODES = ("none", "lossless", "lossy")     # never · highest quality (lossless -> lossless only) · allow AAC 256


def device_formats(d):
    f = set(d.get("formats") or ALL_FORMATS)
    if "aiff" in f: f.add("aif")
    return f


def conversion(d, r, shrink=False):
    """What a file needs to go on this device: None (copy as is), "unplayable" (left off), or a conversion
    {"to": "flac", "rate", "bits"} / {"to": "aac"}.  Follows the device's own setting:
      none      never convert; files it can't play are left off
      lossless  (default) only lossless -> lossless: hi-res FLAC/WAV/AIFF -> FLAC within the device's limits,
                or down to CD quality (16-bit / 44.1 or 48 kHz) when a cassette is set to shrink to fit
      lossy     like lossless, and may also make AAC 256 kbps copies when shrinking"""
    ext = (r.get("ext") or "").lower()
    if (r.get("type") or "music") != "music": return None
    fm = device_formats(d)
    rate, bits = int(r.get("rate") or 0), int(r.get("bits") or 0)
    mr, mb = int(d.get("max_rate") or 0), int(d.get("max_bits") or 0)
    plays = ext in fm and not (mr and rate > mr) and not (mb and bits > mb)
    mode = d.get("convert") or "lossless"
    if plays and not shrink: return None
    if mode == "none": return None if plays else "unplayable"
    if ext in LOSSLESS and "flac" in fm:
        fam = 44100 if (rate and rate % 44100 == 0) else 48000
        r2, b2 = rate or fam, bits or 16
        if mr and r2 > mr: r2 = max(x for x in (fam * k for k in (1, 2, 4)) if x <= mr) if mr >= fam else mr
        if mb and b2 > mb: b2 = mb
        if shrink: r2, b2 = min(r2, fam), min(b2, 16)
        if ext != "flac" or r2 != rate or b2 != bits:
            return {"to": "flac", "rate": r2, "bits": b2}
    if shrink and mode == "lossy" and "m4a" in fm and ext in LOSSLESS:
        return {"to": "aac"}
    return None if plays else "unplayable"


def conv_size(r, size, cv):
    if not isinstance(cv, dict): return size
    if cv["to"] == "aac": return int((r.get("duration") or 240) * AAC_BPS / 8 * 1.03) + 65536
    rate, bits = int(r.get("rate") or cv["rate"]), int(r.get("bits") or cv["bits"])
    k = (cv["rate"] * cv["bits"]) / float(max(1, rate * bits))
    if (r.get("ext") or "").lower() != "flac": k *= 0.6          # WAV / AIFF compress to FLAC
    return int(size * k) + 65536


def conv_args(cv):
    if cv["to"] == "aac": return ["-f", "m4af", "-d", "aac", "-b", str(AAC_BPS)]
    return ["-f", "flac", "-d", "flac@%d/%d" % (cv["rate"], {16: 1, 20: 2, 24: 3, 32: 4}.get(cv["bits"], 1))]


PLAYLIST_MODES = ("m3u8", "m3u", "off")     # per device: what the player understands (firmware decides; the owner picks)


def _playlist_name(name, ext="m3u8"):
    return (re.sub(r'[\\/:*?"<>|]+', "-", name or "Cassette").strip() or "Cassette")[:80] + "." + ext


def _added(rel):
    """When a file arrived in the archive. Copies keep the source's dates (even its creation time), so the search
    index's "added" date is used; a file not indexed yet falls back to its inode change time."""
    import media
    try:
        c = media.db(ro=True)
        try: r = c.execute("SELECT added FROM items WHERE path=?", (rel,)).fetchone()
        finally: c.close()
        if r and r[0]: return r[0]
    except Exception:
        pass
    try:
        return media._arrived(os.stat(os.path.join(ARCHIVE, rel)))
    except OSError:
        return 0


def _cassette_wants(d, layout, fat, favs, marked=frozenset()):
    """Songs each cassette on this device stands for, after its own rules (favorites only, leave-off list),
    in the order they should be kept when space runs out."""
    import cassettes
    wants, summ = [], []
    for slot in d.get("cassettes", []):
        try: c = cassettes._cassette(slot.get("id"))
        except ValueError: continue
        rows = cassettes.rows_of(c)
        # one of the cassette's own smaller playlists instead of the whole cassette (in that playlist's order)
        use = next((p for p in (c.get("playlists") or []) if p.get("id") == slot.get("use")), None) if slot.get("use") else None
        if use:
            at = {p: i for i, p in enumerate(use.get("paths") or [])}
            rows = sorted((r for r in rows if r["path"] in at), key=lambda r: at[r["path"]])
        leave = set(slot.get("leave_off") or [])
        picked, by_rule, cant, by_mark = [], 0, 0, 0
        for i, r in enumerate(rows):
            if r["path"] in marked: by_mark += 1; continue          # disliked, or tired for now
            if r["path"] in leave or (slot.get("favorites_only") and r["path"] not in favs): by_rule += 1; continue
            picked.append((i, r))
        order = slot.get("order") or "favorites"
        if order == "favorites": picked.sort(key=lambda t: (t[1]["path"] not in favs, t[0]))
        elif order == "newest":       # newest additions to the archive go on first; the oldest are trimmed
            picked.sort(key=lambda t: (-_added(t[1]["path"]), t[0]))
        # "list": keep the cassette's own order, so a short device loses songs from the end
        for rank, (i, r) in enumerate(picked):
            src = os.path.join(ARCHIVE, r["path"])
            try: st = os.stat(src)
            except OSError: continue
            cv = conversion(d, r, shrink=bool(slot.get("smaller")))
            if cv == "unplayable": cant += 1; continue
            rel = media.render(layout, r)
            if isinstance(cv, dict): rel = os.path.splitext(rel)[0] + (".m4a" if cv["to"] == "aac" else ".flac")
            wants.append({"rel": _clean_fat(rel, fat), "src": src, "size": conv_size(r, st.st_size, cv), "src_size": st.st_size, "mtime": st.st_mtime,
                          "group": "cs:%s:%05d" % (c["id"], rank), "fav": r["path"] in favs, "cassette": c["id"], "pos": i, "path": r["path"],
                          "conv": cv if isinstance(cv, dict) else None})
        summ.append({"id": c["id"], "name": c["name"], "color": c.get("color"), "total": len(rows), "subs": [] if use else (c.get("playlists") or []), "by_rule": by_rule,
                     "use": use["id"] if use else None, "use_name": use["name"] if use else None, "cant_play": cant, "marked": by_mark,
                     "leave_off": len(leave & {r["path"] for r in rows}), "order": order,
                     "favorites_only": bool(slot.get("favorites_only")), "smaller": bool(slot.get("smaller"))})
    return wants, summ


def plan(did, view_id=None, allow_risky=False):
    """What a sync would do.  view_id: preview a different view (quick swap) without changing the device.
    A device fills from its cassettes first (each trimmed by its own rules if space is short), then its view."""
    d = next(x for x in load() if x["id"] == did)
    vol = mount_of(d)
    view = _view_for(d, view_id) if (view_id or d.get("view")) else None
    if (view_id or d.get("view")) and not view and not d.get("cassettes"): raise ValueError("the view this device uses no longer exists")
    if not view and not d.get("cassettes"): raise ValueError("nothing to put on it yet: add a cassette or pick a view")
    layout = d.get("layout") or (view or {}).get("layout") or DEFAULT_LAYOUT
    fat = (d.get("fs") or (vol or {}).get("fs") or "") in ("msdos", "exfat", "fat32")
    fat32 = (d.get("fs") or (vol or {}).get("fs") or "") == "msdos"
    favs = set()
    try:
        c = media.db(ro=True); favs = {r[0] for r in c.execute("SELECT path FROM favorites")}; c.close()
    except Exception: pass
    mk = media.marks(); marked = mk["dislike"] | set(mk["tired"])
    cwant, csumm = _cassette_wants(d, layout, fat, favs, marked)
    marked_off = sum(s.get("marked", 0) for s in csumm)
    want, by_src, used_rel = [], {}, set()
    for w in cwant:                       # the same song on two cassettes goes on the device once
        if w["src"] in by_src: continue
        base, ext = os.path.splitext(w["rel"]); k = 2
        while w["rel"].lower() in used_rel:
            w["rel"] = "%s (%d)%s" % (base, k, ext); k += 1
        used_rel.add(w["rel"].lower()); by_src[w["src"]] = w; want.append(w)
    vwant = []
    unplayable = []
    if view:
        vrows = {}
        try:
            for r in media.files_for(view["query"]): vrows[r["path"]] = r
        except Exception: pass
        from_search = str(view.get("id", "")).startswith("search:")      # a device filled by a search skips them; a view keeps them
        for rel, src in media.plan_view(dict(view, layout=layout)):
            if src in by_src: continue
            if from_search and os.path.relpath(src, ARCHIVE) in marked: marked_off += 1; continue
            try: st = os.stat(src)
            except OSError: continue
            relp = os.path.relpath(src, ARCHIVE)
            cv = conversion(d, vrows[relp]) if relp in vrows else None
            if cv == "unplayable": unplayable.append(relp); continue
            if isinstance(cv, dict): rel = os.path.splitext(rel)[0] + (".m4a" if cv["to"] == "aac" else ".flac")
            rel = _clean_fat(rel, fat)
            if rel.lower() in used_rel: continue
            used_rel.add(rel.lower())
            vwant.append({"rel": rel, "src": src, "size": conv_size(vrows.get(relp, {}), st.st_size, cv), "src_size": st.st_size, "mtime": st.st_mtime,
                          "group": os.path.dirname(relp), "fav": relp in favs, "conv": cv if isinstance(cv, dict) else None})
    want += vwant
    root = os.path.join(vol["mount"], d["folder"]) if vol else None
    man = read_manifest(root) if root else {"files": {}}
    have = man.get("files", {})
    too_big = [w for w in want if fat32 and w["size"] >= 4 * 1024 ** 3]
    want = [w for w in want if w not in too_big]
    budget, estimated = None, False
    if vol:
        ours = sum(v.get("size", 0) for v in have.values())
        budget = int((vol["free"] + ours) * 0.98)
    elif d.get("last_budget"):
        budget, estimated = int(d["last_budget"]), True      # not plugged in: what was free last time
    groups = {}
    for w in want: groups.setdefault(w["group"], []).append(w)
    cgroups = [g for k, g in groups.items() if k.startswith("cs:")]
    vgroups = [g for k, g in groups.items() if not k.startswith("cs:")]
    onboard = {v.get("src", "").rsplit("/", 1)[0] for v in have.values()}
    vgroups.sort(key=lambda g: g[0]["group"] not in onboard)      # already on the device: keep it there
    if d.get("fit") == "favorites": vgroups.sort(key=lambda g: (-sum(x["fav"] for x in g), g[0]["group"] not in onboard, -max(x["mtime"] for x in g)))
    elif d.get("fit") == "newest": vgroups.sort(key=lambda g: (g[0]["group"] not in onboard, -max(x["mtime"] for x in g)))
    keep, left_out, used = [], [], 0
    strict = {c["id"] for c in csumm if c.get("order") in ("list", "newest")}   # trim strictly: once one doesn't fit, the rest stay off
    cut = set()
    for g in cgroups + vgroups:
        sz = sum(x["size"] for x in g)
        cid = g[0].get("cassette")
        if cid in cut: left_out.append(g); continue
        if budget is not None and used + sz > budget:
            if cid in strict: cut.add(cid)
            if d.get("fit") == "stop" and not g[0]["group"].startswith("cs:"):
                raise ValueError("the view needs %s but the device only has %s" % (media_fmt(sum(x["size"] for x in want)), media_fmt(budget)))
            left_out.append(g); continue
        keep += g; used += sz
    if d.get("lyrics", True):               # a song's .lrc lyrics travel with it (players show them while it plays)
        side = []
        for w in keep:
            lrc = os.path.splitext(w["src"])[0] + ".lrc"
            if not os.path.isfile(lrc): continue
            rel = os.path.splitext(w["rel"])[0] + ".lrc"
            if rel.lower() in used_rel: continue
            used_rel.add(rel.lower()); st = os.stat(lrc)
            side.append({"rel": rel, "src": lrc, "size": st.st_size, "src_size": st.st_size, "mtime": st.st_mtime,
                         "group": w["group"], "fav": w.get("fav"), "conv": None, "lyrics": True})
        keep += side; used += sum(x["size"] for x in side)
    add, update, same = [], [], []
    for w in keep:
        h = have.get(w["rel"])
        if not h: add.append(w)
        elif h.get("src") != os.path.relpath(w["src"], ARCHIVE) or h.get("src_size", h.get("size")) != w["src_size"] or abs(h.get("mtime", 0) - w["mtime"]) > 1: update.append(w)
        else: same.append(w)
    keep_rels = {w["rel"] for w in keep}
    remove = [{"rel": r, "size": v.get("size", 0), "src": v.get("src")} for r, v in have.items() if r not in keep_rels] if d.get("remove", True) else []
    at_risk = [r for r in remove if not r.get("src") or not os.path.exists(os.path.join(ARCHIVE, r["src"]))]
    if not allow_risky:
        remove = [r for r in remove if r not in at_risk]
    foreign = _foreign(root, have) if vol else []
    # per cassette: how much made it, and the playlist (in the cassette's own order)
    playlists = {}
    kept_ids = {id(w) for w in keep}
    for cs in csumm:
        mine = [w for w in cwant if w.get("cassette") == cs["id"]]
        on = [by_src[w["src"]] for w in mine if id(by_src.get(w["src"])) in kept_ids]
        cs["kept"] = len(on); cs["left_space"] = len(mine) - len(on)
        cs["bytes"] = sum(w["size"] for w in on)
        cs["trimmed"] = cs["kept"] < cs["total"]
        plm = d.get("playlists") if d.get("playlists") in PLAYLIST_MODES else "m3u8"
        if plm != "off":
            playlists[_playlist_name("%s - %s" % (cs["name"], cs["use_name"]) if cs.get("use_name") else cs["name"], plm)] = [w["rel"] for w in sorted(on, key=lambda w: w.get("pos", 0))]
            rel_of = {m["path"]: by_src[m["src"]]["rel"] for m in mine if id(by_src.get(m["src"])) in kept_ids}
            for sp in cs.get("subs", []):        # the cassette's own smaller playlists travel with it
                rels = [rel_of[x] for x in sp.get("paths", []) if x in rel_of]
                if rels: playlists[_playlist_name("%s - %s" % (cs["name"], sp["name"]), plm)] = rels
    so = {"count": 0, "discs": [], "buy_total": 0}
    if view:
        try:
            import lost
            so = lost.for_view(view["query"])
        except Exception: pass
    return {"device": d, "connected": bool(vol), "mount": vol["mount"] if vol else None, "root": root, "view": view["name"] if view else None, "layout": layout,
            "add": add, "update": update, "same": len(same), "remove": remove, "allow_risky": allow_risky,
            "at_risk": [{"rel": r["rel"], "size": r["size"], "src": r.get("src")} for r in at_risk],
            "foreign": foreign, "cassettes": csumm, "marked_off": marked_off, "unplayable": unplayable[:300], "n_unplayable": len(unplayable) + sum(c.get("cant_play", 0) for c in csumm),
            "n_convert": sum(1 for w in add + update if w.get("conv")), "playlists": playlists, "estimated": estimated, "budget": budget,
            "streaming_only": dict(so, view_id=view["id"] if view else None),
            "left_out": [{"group": g[0]["group"] if not g[0]["group"].startswith("cs:") else os.path.relpath(g[0]["src"], ARCHIVE),
                          "files": len(g), "size": sum(x["size"] for x in g), "cassette": g[0].get("cassette")} for g in left_out],
            "too_big": [w["rel"] for w in too_big], "bytes_add": sum(w["size"] for w in add + update),
            "bytes_remove": sum(r["size"] for r in remove), "bytes_total": used, "free": vol["free"] if vol else None,
            "total": vol["total"] if vol else d.get("total")}


def set_cassettes(did, slots):
    """Which cassettes a device carries, each with its own trim rules for when it doesn't fit:
    use (one of the cassette's own playlists instead of all of it), order (favorites / newest / list), favorites_only, smaller (lossless -> AAC 256), leave_off (paths)."""
    import cassettes
    known = {c["id"]: {p.get("id") for p in (c.get("playlists") or [])} for c in cassettes.load_all()}
    out = []
    for s in slots or []:
        if s.get("id") not in known or any(x["id"] == s["id"] for x in out): continue
        out.append({"id": s["id"], "order": s.get("order") if s.get("order") in ("favorites", "newest", "list") else "favorites",
                    "favorites_only": bool(s.get("favorites_only")), "smaller": bool(s.get("smaller")),
                    "leave_off": [str(x) for x in (s.get("leave_off") or [])][:5000],
                    "use": s.get("use") if s.get("use") in known[s["id"]] else None})     # None: the whole cassette
    ds = load()
    d = next((x for x in ds if x["id"] == did), None)
    if not d: raise ValueError("no such device")
    d["cassettes"] = out
    save(ds)
    audit("device-cassettes", device=d["name"], reason=", ".join(x["id"] for x in out) or "none")
    return {"id": did, "cassettes": out}


def fit_report(did):
    """What would go on a device now, per cassette (works unplugged, using the space it had last time)."""
    p = plan(did)
    return {"device": p["device"]["name"], "connected": p["connected"], "estimated": p["estimated"], "budget": p["budget"],
            "cassettes": p["cassettes"], "left_out": [x for x in p["left_out"] if x.get("cassette")][:300]}


def media_fmt(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024: return "%.1f %s" % (n, u)
        n /= 1024
    return "%.1f PB" % n


def summary(p):
    """Small version of a plan for the UI (no full file lists)."""
    lite = lambda xs: [x["rel"] for x in xs[:60]]
    return dict({k: v for k, v in p.items() if k not in ("add", "update", "remove")},
                add=lite(p["add"]), update=lite(p["update"]), remove=[r["rel"] for r in p["remove"][:60]],
                n_add=len(p["add"]), n_update=len(p["update"]), n_remove=len(p["remove"]))


def swap_view(did, view_id, sync_now=False):
    """Point a device at another view.  Nothing on the device changes until the next sync (now, or when it's plugged in)."""
    ds = load()
    d = next(x for x in ds if x["id"] == did)
    if view_id and not any(v["id"] == view_id for v in media.load_views()): raise ValueError("no such view")
    if not view_id and not d.get("cassettes"): raise ValueError("put a cassette on it before taking its view off")
    old = d.get("view"); d["view"] = view_id or None
    save(ds)
    audit("device-view-swapped", device=d["name"], reason="view %s -> %s" % (old, view_id))
    out = {"device": d["name"], "view": view_id, "synced": False}
    if sync_now and mount_of(d):
        out["job"] = start_sync(did, reason="view swap"); out["synced"] = True
    return out


# ---------------------------------------------------------------- sync
def rescue(did, which="at_risk", rels=None):
    """Copy songs from the device back INTO the archive (Music/_From devices/<device>/…), checksum-verified.
    Nothing on the device is changed. which: 'at_risk' (left the view and missing from the archive) or 'foreign'."""
    p = plan(did, allow_risky=True)
    if not p["connected"]: raise ValueError("%s isn't plugged in" % p["device"]["name"])
    items = p["at_risk"] if which == "at_risk" else p["foreign"]
    if rels: items = [x for x in items if x["rel"] in set(rels)]
    dest_root = os.path.join(ARCHIVE, __import__("ruleset").folder("music"), "_From devices", media.clean(p["device"]["name"], 60))
    jid = "rescue-" + time.strftime("%Y%m%d-%H%M%S")
    job = {"id": jid, "device": did, "name": p["device"]["name"], "reason": "copy back to archive", "running": True, "kind": "rescue",
           "total": len(items), "done": 0, "copied": 0, "skipped": 0, "removed": 0, "failed": [], "dest": dest_root,
           "started": dt.datetime.now().isoformat(timespec="seconds")}
    jobs[jid] = job

    def run():
        for it in items:
            src = os.path.join(p["root"], it["rel"]); dst = os.path.join(dest_root, it["rel"])
            try:
                if os.path.exists(dst):
                    if media._sha(dst) == media._sha(src): job["skipped"] += 1; job["done"] += 1; continue
                    b, e = os.path.splitext(dst); k = 2
                    while os.path.exists("%s (%d)%s" % (b, k, e)): k += 1
                    dst = "%s (%d)%s" % (b, k, e)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                h = media._sha(src); tmp = dst + ".part"
                shutil.copyfile(src, tmp)
                if media._sha(tmp) != h: os.unlink(tmp); raise IOError("checksum mismatch after copy")
                os.replace(tmp, dst)
                try: shutil.copystat(src, dst)
                except OSError: pass
                job["copied"] += 1
                audit("device-rescued", source=did, src_abs=src, dest_abs=dst, sha256=h, size=it.get("size"),
                      reason="copied back into the archive (%s)" % ("missing from the archive" if which == "at_risk" else "not from Arkstead"))
            except Exception as e:
                job["failed"].append({"path": it["rel"], "error": str(e)})
            job["done"] += 1
        job.update(running=False, finished=dt.datetime.now().isoformat(timespec="seconds"))
    threading.Thread(target=run, daemon=True).start()
    return job


def start_sync_all(ids, reason="manual", allow_risky=False):
    """Sync a player's built-in memory and its cards one after another (one tap, every storage that's plugged in)."""
    ids = [i for i in dict.fromkeys(ids or []) if i]
    if not ids: raise ValueError("nothing to sync")
    first, err = None, None
    while ids and not first:                          # a storage with nothing on it yet doesn't stop the others
        try: first = start_sync(ids.pop(0), reason, allow_risky)
        except ValueError as e: err = e
    if not first: raise err
    rest = ids
    def chain():
        prev = first
        for did in rest:
            while prev.get("running"): time.sleep(1)
            if prev.get("stopped"): break                 # you pressed Stop: the rest don't start
            try: prev = start_sync(did, reason, allow_risky)
            except Exception as e:
                audit("device-sync-skipped", source=did, reason=str(e)[:200]); prev = {}
    if rest: threading.Thread(target=chain, daemon=True).start()
    return dict(first, queued=rest)


def stop_sync(ids):
    """Stop copying after the song that's being copied now. Songs already copied stay on the device (and are listed in
    its manifest), so the next sync carries on from there. Nothing in the archive is touched."""
    ids = set(x for x in ids or [] if x); n = 0
    for j in jobs.values():
        if j.get("device") in ids and j.get("running"): j["stop"] = True; n += 1
    return {"stopping": n}


def start_sync(did, reason="manual", allow_risky=False):
    if any(j["device"] == did and j["running"] for j in jobs.values()): raise ValueError("already syncing")
    p = plan(did, allow_risky=allow_risky)
    if not p["connected"]: raise ValueError("%s isn't plugged in" % p["device"]["name"])
    vol = mount_of(p["device"])
    if vol["uuid"] in protected_uuids(): raise ValueError("refusing to write to the archive or a source drive")
    jid = time.strftime("%Y%m%d-%H%M%S")
    job = {"id": jid, "device": did, "name": p["device"]["name"], "reason": reason, "running": True,
           "total": len(p["add"]) + len(p["update"]) + len(p["remove"]), "done": 0, "copied": 0, "removed": 0,
           "failed": [], "bytes": p["bytes_add"], "bytes_done": 0, "started": dt.datetime.now().isoformat(timespec="seconds"), "t0": time.time()}
    jobs[jid] = job

    fat_fs = (vol.get("fs") or "") in ("msdos", "exfat", "fat32")

    def run():
        root = p["root"]
        os.makedirs(root, exist_ok=True)
        man = read_manifest(root); files = man.setdefault("files", {})
        job["on_count"] = len(files); job["on_bytes"] = sum(x.get("size", 0) for x in files.values())   # live, for the space bar
        man.update(device=did, view=p["view"], note="Written by Arkstead. Only files listed here are ever changed or removed.")
        n = 0
        for r in p["remove"]:
            if job.get("stop"): break
            full = os.path.join(root, r["rel"])
            try:
                if os.path.isfile(full) and not os.path.islink(full): os.unlink(full)
                gone = files.pop(r["rel"], None); job["removed"] += 1
                if gone: job["on_count"] -= 1; job["on_bytes"] -= gone.get("size", 0)
                audit("device-removed", source=did, dest_abs=full, reason="left the view · removed from the device only")
                d = os.path.dirname(full)
                while d.startswith(root + os.sep) and not os.listdir(d):
                    os.rmdir(d); d = os.path.dirname(d)
            except Exception as e:
                job["failed"].append({"path": r["rel"], "error": str(e)})
            job["done"] += 1
        for w in p["add"] + p["update"]:
            if job.get("stop"): break
            job["current"] = os.path.splitext(os.path.basename(w["rel"]))[0][:80]
            t_file = time.time()
            dst = os.path.join(root, w["rel"])
            try:
                if os.path.exists(dst) and w["rel"] not in files:
                    if not w.get("conv") and os.path.getsize(dst) == w["src_size"]:      # ours, from a sync that was cut off
                        files[w["rel"]] = {"src": os.path.relpath(w["src"], ARCHIVE), "size": w["src_size"], "src_size": w["src_size"], "mtime": w["mtime"], "sha256": None}
                        job["on_count"] += 1; job["on_bytes"] += w["src_size"]
                        job["copied"] += 1; job["done"] += 1; n += 1; job["bytes_done"] += w["size"]; continue
                    raise IOError("a file you put there already has this name — left alone")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                tmp = dst + ".part"
                if w.get("conv"):          # converted copy (macOS afconvert), checked by playing length
                    r = subprocess.run(["afconvert"] + conv_args(w["conv"]) + [w["src"], tmp], capture_output=True, text=True, timeout=900)
                    if r.returncode or not os.path.exists(tmp):
                        if os.path.exists(tmp): os.unlink(tmp)
                        raise IOError("couldn't convert: %s" % (r.stderr.strip()[-160:] or "afconvert failed"))
                    if not _same_length(w["src"], tmp):
                        os.unlink(tmp); raise IOError("converted copy has the wrong length")
                    h = None
                else:
                    # a player only ever gets copies (the archive keeps the original), so no checksum read-back here:
                    # a size check catches a short write. Checksums stay for archive copies and "copy back to archive".
                    h = None
                    shutil.copyfile(w["src"], tmp)
                    if os.path.getsize(tmp) != w["src_size"]:
                        os.unlink(tmp); raise IOError("the copy came out the wrong size")
                os.replace(tmp, dst)
                w["size"] = os.path.getsize(dst)
                try:
                    if fat_fs: os.utime(dst, (w["mtime"], w["mtime"]))      # times only: copying macOS extras makes "._" files players show as broken songs
                    else: shutil.copystat(w["src"], dst)
                except OSError: pass
                old = files.get(w["rel"])
                files[w["rel"]] = {"src": os.path.relpath(w["src"], ARCHIVE), "size": w["size"], "src_size": w["src_size"], "mtime": w["mtime"], "sha256": h}
                job["on_count"] += 0 if old else 1; job["on_bytes"] += w["size"] - (old or {}).get("size", 0)
                el = time.time() - t_file
                if el > 0.05:                                   # bytes a second, smoothed over the last few songs
                    sp = w["size"] / el; job["speed"] = sp if not job.get("speed") else 0.6 * job["speed"] + 0.4 * sp
                if w.get("conv"): files[w["rel"]]["converted"] = "aac-256" if w["conv"]["to"] == "aac" else "flac-%d-%d" % (w["conv"]["bits"], w["conv"]["rate"])
                job["copied"] += 1
                audit("device-copied", source=did, src_abs=w["src"], dest_abs=dst, sha256=h, size=w["size"])
            except Exception as e:
                job["failed"].append({"path": w["rel"], "error": str(e)})
                audit("device-failed", source=did, src_abs=w["src"], dest_abs=dst, error=str(e))
            job["done"] += 1; n += 1; job["bytes_done"] += w["size"]
            if n % 25 == 0: write_manifest(root, man)
        job.pop("current", None)
        if job.get("stop"):
            man["synced"] = dt.datetime.now().isoformat(timespec="seconds")
            write_manifest(root, man)
            if fat_fs: _clean_appledouble(vol["mount"], root, dict(man.get("files", {}), **{n: {} for n in man.get("playlists", [])}))
            job.update(running=False, stopped=True, finished=man["synced"])
            ds = load()
            for d in ds:
                if d["id"] == did: d["last_result"] = "stopped by you · %d copied · %d removed" % (job["copied"], job["removed"])
            save(ds)
            audit("device-sync-stopped", source=did, dest_abs=root, reason="stopped by you after %d of %d" % (job["done"], job["total"]))
            return
        # one playlist per cassette (players that read .m3u8 show it as a playlist); old ones are removed
        old_pl = set(man.get("playlists") or [])
        for name, rels in p.get("playlists", {}).items():
            try:
                with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                    f.write("#EXTM3U\n" + "\n".join(rels) + "\n")
            except OSError as e:
                job["failed"].append({"path": name, "error": str(e)})
        for name in old_pl - set(p.get("playlists", {})):
            try: os.unlink(os.path.join(root, name))
            except OSError: pass
        man["playlists"] = sorted(p.get("playlists", {}))
        man["synced"] = dt.datetime.now().isoformat(timespec="seconds")
        write_manifest(root, man)
        if fat_fs:
            _clean_appledouble(vol["mount"], root, dict(man.get("files", {}), **{n: {} for n in man.get("playlists", [])}))
        if p["device"].get("kind") == "card":
            fl = man.get("files", {})
            try:
                write_card_token(vol["mount"], p["device"], "synced", {"last_sync": man["synced"], "songs": len(fl), "bytes": sum(x.get("size", 0) for x in fl.values()),
                                                                      "cassettes": [c["name"] for c in p.get("cassettes", [])], "view": p.get("view")})
            except Exception as e:
                job["failed"].append({"path": CARD_TOKEN, "error": str(e)})
        if p["device"].get("kind") == "cassette":
            import hashlib
            fl = man.get("files", {})
            try:
                write_token(vol["mount"], p["device"], {"written": man["synced"], "count": len(fl), "bytes": sum(x.get("size", 0) for x in fl.values()),
                                                        "list_hash": hashlib.sha256("\n".join(sorted(fl)).encode()).hexdigest()[:16]})
            except Exception as e:
                job["failed"].append({"path": CARD_TOKEN, "error": str(e)})
        job.update(running=False, finished=man["synced"])
        ds = load()
        for d in ds:
            if d["id"] == did:
                d["cassette_fit"] = {c["id"]: {k: c[k] for k in ("total", "kept", "by_rule", "left_space", "trimmed", "bytes")} | {"ts": man["synced"]}
                                     for c in p.get("cassettes", [])}
                d["last_sync"] = man["synced"]
                d["last_result"] = "%d copied · %d removed%s" % (job["copied"], job["removed"], " · %d failed" % len(job["failed"]) if job["failed"] else "")
        save(ds)
        audit("device-synced", source=did, dest_abs=root, reason="%s · %s (%s)" % (p["device"]["name"], ds and next(x for x in ds if x["id"] == did)["last_result"], reason))
        try:
            import cassettes
            for c in p.get("cassettes", []):
                n = sum(1 for w in p["add"] + p["update"] if w.get("cassette") == c["id"])
                cassettes.bump(c["id"], "write", copied=n, device=p["device"]["name"], kept=c["kept"], total=c["total"])
                cc = next((x for x in cassettes.load_all() if x["id"] == c["id"]), None)
                if cc: cassettes.snapshot(cc, "put on %s" % p["device"]["name"])
        except Exception: pass
    threading.Thread(target=run, daemon=True).start()
    return job


def _same_length(a, b):
    """Playing length of two audio files agrees within a second (afinfo)."""
    def dur(p):
        r = subprocess.run(["afinfo", p], capture_output=True, text=True, timeout=60)
        m = re.search(r"estimated duration:\s*([\d.]+)", r.stdout)
        return float(m.group(1)) if m else None
    x, y = dur(a), dur(b)
    return x is not None and y is not None and abs(x - y) < 1.0


def _clean_appledouble(mount, root, files):
    """macOS leaves "._name" sidecars on FAT/exFAT cards; players list them as broken songs.
    Only sidecars of things Arkstead wrote are removed: our songs, the folders holding them, our manifest and card label."""
    ours = {os.path.join(root, r) for r in files} | {os.path.join(root, MANIFEST), os.path.join(mount, CARD_TOKEN), root}
    for r in files:
        d = os.path.dirname(os.path.join(root, r))
        while d.startswith(root):
            ours.add(d); d = os.path.dirname(d)
    for path in ours:
        side = os.path.join(os.path.dirname(path), "._" + os.path.basename(path))
        try:
            if os.path.isfile(side) and os.path.getsize(side) <= 1 << 20: os.unlink(side)
        except OSError:
            pass


def eject_many(ids):
    """Eject several storages (a player's card first, then the player). Two storages on one USB device go together."""
    ds = {d["id"]: d for d in load()}
    ids = sorted(dict.fromkeys(i for i in ids if i in ds), key=lambda i: ds[i].get("kind") != "card")
    done, errs = [], []
    for i in ids:
        if not mount_of(ds[i]): continue                  # already gone with the one before it
        try: done.append(eject(i)["ejected"])
        except ValueError as e: errs.append("%s: %s" % (ds[i].get("label") or ds[i]["name"], e))
    if errs and not done: raise ValueError("; ".join(errs))
    return {"ejected": " and ".join(done) or "nothing", "errors": errs}


def eject(did):
    d = next(x for x in load() if x["id"] == did)
    v = mount_of(d)
    if not v: raise ValueError("not plugged in")
    if any(j["device"] == did and j["running"] for j in jobs.values()): raise ValueError("wait for the sync to finish")
    r = subprocess.run(["diskutil", "eject", v["mount"]], capture_output=True, text=True, timeout=60)
    if r.returncode: raise ValueError(r.stderr.strip() or r.stdout.strip() or "eject failed")
    _seen.discard(v["uuid"])          # plugging it back in counts as a new plug-in
    return {"ejected": v["name"]}


def status():
    vs = volumes()
    ds = load()
    out = []
    for d in ds:
        v = mount_of(d, vs)
        root = os.path.join(v["mount"], d["folder"]) if v else None
        man = read_manifest(root) if root else {"files": {}}
        out.append(dict(d, connected=bool(v), mount=v["mount"] if v else None, free=v["free"] if v else None,
                        total=v["total"] if v else d.get("total"), on_device=len(man.get("files", {})),
                        on_device_bytes=sum(x.get("size", 0) for x in man.get("files", {}).values()),
                        job=next((j for j in sorted(jobs.values(), key=lambda j: j["id"], reverse=True) if j["device"] == d["id"]), None)))
        j = out[-1]["job"]
        if j and j.get("running") and "on_bytes" in j:        # mid-sync: the manifest is only saved every 25 songs
            out[-1].update(on_device=j["on_count"], on_device_bytes=j["on_bytes"])
    changed, budgets, usbs = False, {}, {}
    for d in out:
        if d.get("connected") and d.get("free") is not None:
            b = int((d["free"] + d.get("on_device_bytes", 0)) * 0.98)
            if abs(b - (d.get("last_budget") or 0)) > (1 << 20):
                budgets[d["id"]] = {"last_budget": b}
    if budgets: _merge_save(budgets)
    known = {d.get("uuid") for d in ds if d.get("kind") not in ("cassette", "card")}
    cards = {d["id"] for d in ds if d.get("kind") in ("cassette", "card")}
    # a player's USB device: remembered so a card in it can be recognised as belonging to it
    for d in out:
        if d.get("connected") and d.get("kind") not in ("cassette", "card"):
            v = mount_of(d, vs)
            if v and v.get("usb") and d.get("usb") != v["usb"]:
                usbs[d["id"]] = {"usb": v["usb"]}
                d["usb"] = v["usb"]
    if usbs: _merge_save(usbs)
    by_usb = {d["usb"]: d for d in out if d.get("usb") and d.get("kind") not in ("cassette", "card")}
    for v in vs:
        par = by_usb.get(v.get("usb") or "")
        if par and v["uuid"] != par.get("uuid") and not v["protected"]:
            v["in_device"] = par["id"]; v["in_device_name"] = par["name"]
    for d in out:
        if d.get("kind") == "card":
            par = next((x for x in out if x["id"] == d.get("parent")), {})
            d["parent_connected"] = bool(par.get("connected"))
            v = mount_of(d, vs)
            d["token"] = read_token(v["mount"]) if v else None
        elif d.get("connected"):
            d["new_cards"] = [{"uuid": v["uuid"], "name": v["name"], "total": v["total"], "free": v["free"], "fs_name": v.get("fs_name"), "writable": v["writable"],
                               "foreign": bool(v.get("card"))} for v in vs if v.get("in_device") == d["id"] and v["uuid"] not in known and not (v.get("card") in cards)]
    for d in out:
        if d.get("kind") == "cassette":
            d["source"] = _source_info(d)
            v = mount_of(d, vs)
            d["token"] = read_token(v["mount"]) if v else None
            try:
                import cassettes
                d["stats"] = cassettes.stats(d["id"]); d["stats"].pop("recent", None)
                d["versions"] = len(cassettes._read(d["id"], "versions.json", []))
            except Exception: pass
            d.setdefault("tags", [])
    try:
        import cassettes as _cs
        shelf = _cs.summary_all()
    except Exception:
        shelf = []
    return {"devices": [d for d in out if d.get("kind") != "cassette"], "cassettes": shelf,
            "drives": [v for v in vs if v["uuid"] not in known and not (v.get("card") in cards)], "views": [{"id": v["id"], "name": v["name"], "layout": v["layout"], "count": v.get("count")} for v in media.load_views()],
            "presets": LAYOUT_PRESETS, "player_layouts": player_layouts(), "all_formats": ALL_FORMATS}


# ---------------------------------------------------------------- plug-in watcher
def watcher(every=5):
    def loop():
        _seen.update(v["uuid"] for v in volumes())     # already plugged in at start: don't auto-sync those
        while True:
            time.sleep(every)
            try:
                now = {v["uuid"] for v in volumes()}
                new = now - _seen
                vs_now = volumes()
                for d in load():
                    if d.get("kind") == "card":
                        mv = mount_of(d, vs_now)
                        if mv and mv["uuid"] in new:
                            try:
                                import cassettes
                                for slot in d.get("cassettes", []): cassettes.bump(slot["id"], "plugin", device=d["name"])
                            except Exception: pass
                            if d.get("auto", True) and (d.get("cassettes") or d.get("view")):
                                try: start_sync(d["id"], reason="card inserted")
                                except Exception as e: audit("device-failed", source=d["id"], error="auto-sync: %s" % e)
                        continue
                    if d.get("kind") == "cassette":
                        mv = mount_of(d, vs_now)
                        if mv and mv["uuid"] in new:
                            try:
                                import cassettes; cassettes.bump(d["id"], "plugin")
                            except Exception: pass
                        if d.get("auto") and mv and mv["uuid"] in new:
                            try: start_sync(d["id"], reason="cassette inserted")
                            except Exception as e: audit("device-failed", source=d["id"], error="auto-write: %s" % e)
                        continue
                    if d.get("uuid") in new and d.get("cassettes"):
                        try:
                            import cassettes
                            for slot in d["cassettes"]: cassettes.bump(slot["id"], "plugin", device=d["name"])
                        except Exception: pass
                    if d.get("auto", True) and d.get("uuid") in new:
                        try: start_sync(d["id"], reason="plugged in")
                        except Exception as e: audit("device-failed", source=d["id"], error="auto-sync: %s" % e)
                _seen.clear(); _seen.update(now)
            except Exception:
                pass
    threading.Thread(target=loop, daemon=True).start()


def fit_query(p):
    """How big a search (or view) would be on each device: as is, after the conversions that device's
    settings allow, and with shrink-to-fit.  Lists the formats each device plays so it's clear why."""
    rows = [r for r in media.files_for(p) if not r.get("nsfw")]
    raw = sum(r.get("size") or 0 for r in rows)
    vs = volumes()
    out = []
    for d in load():
        n_conv = n_unp = n_shr = 0; size = shr = 0; to = {}
        for r in rows:
            s = r.get("size") or 0
            cv = conversion(d, r)
            if cv == "unplayable": n_unp += 1
            else:
                if isinstance(cv, dict): n_conv += 1; to[cv["to"]] = to.get(cv["to"], 0) + 1
                size += conv_size(r, s, cv)
            cs = conversion(d, r, shrink=True)
            if cs != "unplayable":
                if isinstance(cs, dict): n_shr += 1
                shr += conv_size(r, s, cs)
        m = mount_of(d, vs)
        free = m.get("free") if m else None
        out.append({"id": d["id"], "name": d.get("name") or d["id"], "formats": sorted(device_formats(d)), "kind": d.get("kind"),
                    "total": (m.get("total") if m else None) or d.get("total"), "cassettes": [x.get("id") for x in d.get("cassettes") or []],
                    "max_rate": d.get("max_rate"), "max_bits": d.get("max_bits"), "convert": d.get("convert") or "lossless",
                    "size": size, "n_convert": n_conv, "to": to, "n_unplayable": n_unp,
                    "shrink_size": shr, "n_shrink": n_shr,
                    "free": free if free is not None else d.get("last_budget"), "free_estimated": free is None})
    return {"files": len(rows), "size": raw, "devices": out}

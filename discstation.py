#!/usr/bin/env python3
"""
Disc station: watches the optical drive, and for each inserted disc:

  audio CD   -> secure rip with cd-paranoia -> FLAC (verified) -> MusicBrainz tags + cover
                -> Music/CD/<Artist>/<Year> - <Album>/   (+ rip log, TOC)
  data CD/DVD-> ddrescue raw image -> _Disc Images/<ID>.iso, then mounted read-only
                and registered as an archiver source "<ID>" for the normal plan/approve flow
  video DVD  -> recorded and labelled; ripping waits for MakeMKV (not installed yet)

Discs are only ever READ.  Every disc gets a sequential ID (CD-0001 / DVD-0001):
write that ID on the sleeve so the catalog can be matched to the physical disc.

  discstation.py run            watch the drive forever (the web UI starts this)
  discstation.py once           process the disc currently in the drive, then exit
  discstation.py discid "<toc>" print MusicBrainz disc ID for a TOC (testing)
"""
import base64, datetime as dt, glob, hashlib, json, os, plistlib, re, shutil, signal
import sqlite3, subprocess, sys, threading, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys; _h = os.path.dirname(os.path.abspath(__file__)); _sys.path.insert(0, _h) if _h not in _sys.path else None
import tools  # noqa: E402  (where every outside program is found)
from paths import SYSTEM, ARCHIVE  # noqa: E402
import ruleset  # where each kind of content goes (folders, names)
import outcalls; outcalls.install()  # noqa: E402  (recent outside calls, for Integrations)
DB_PATH = os.path.join(SYSTEM, "discs.db")   # separate from catalog.db so rips never wait on scans
STAGING = os.path.join(SYSTEM, "staging")
IMAGES = os.path.join(ARCHIVE, "_Disc Images")
MOUNTS = os.path.expanduser("~/MediaArchiveMounts")      # outside the archive on purpose
STATUS = os.path.join(SYSTEM, "status", "_disc.json")
PID = os.path.join(SYSTEM, "status", "_disc.pid")
SETTINGS = os.path.join(SYSTEM, "status", "_disc_settings.json")


def settings():
    try:
        with open(SETTINGS) as f: return json.load(f)
    except Exception:
        return {}
tools.use_everywhere()       # bare program names (cd-paranoia, ddrescue, ...) are found the same way everywhere
UA = "Arkstead/1.0 ( personal media archive )"
DRIVE_NAME = None   # optical drive model, filled at start
ARCH_VI = {}
sys.path.insert(0, HERE)
import archiver  # noqa: E402  (clean(), db schema, sha256)
import onlinelookup  # noqa: E402  (GnuDB / Deezer / iTunes, free, no keys)
import partialdisc  # noqa: E402  (partly-read data discs: mark holes, leave incomplete files out, resume)

stop = False
STARTED_MTIME = os.path.getmtime(os.path.abspath(__file__))
skip_track = False     # set from the app: give up on the track being read now (it can be re-read later)
abort_disc = False     # set from the app: stop this disc, keep what's read, eject
CMD = os.path.join(SYSTEM, "status", "_disc_cmd.json")
rip_guard = None       # (started_at, disc_log) while an audio CD is being read: Music opening mid-rip gets quit


def music_age():
    """Seconds since Music.app started, or None if it isn't running."""
    pid = run(["pgrep", "-f", "Music.app/Contents/MacOS/Music"]).stdout.split()
    if not pid: return None
    et = run(["ps", "-o", "etime=", "-p", pid[0]]).stdout.strip()
    parts = [int(x) for x in re.split(r"[-:]", et)] if et else []
    return sum(v * m for v, m in zip(reversed(parts), (1, 60, 3600, 86400)))


def guard_music():
    """Apple Music re-reads an inserted CD (track list, artwork, preview) and fights cd-paranoia for the drive,
    which shows up as 'reads differ'.  If Music was opened after this rip began, quit it.  A Music session
    the user already had open before the disc went in is left alone (but noted in the log once)."""
    g = rip_guard
    if not g: return
    age = music_age()
    if age is None: return
    if age < time.time() - g[0]:
        run(["osascript", "-e", 'tell application "Music" to quit'], timeout=15)
        log(g[1], "  Apple Music opened during the rip and started reading the disc — quit it")
    elif not g[2]:
        g[2] = True
        log(g[1], "  note: Apple Music is open and can read the disc while it rips — quit it for cleaner reads")


def stop_reader(p, disc_log=None, dev=None, kill_after=None):
    """Stop a program that is reading the disc, and say honestly what is happening while we wait.
    A drive that is retrying a bad spot doesn't answer anyone (not even macOS's eject) until that one read
    gives up, which can take minutes. The stop is delivered the moment the drive answers, or at once when
    the drive is unplugged. Everything read so far is already saved, so unplugging loses nothing."""
    p.terminate()
    t0 = time.time(); told = False
    while p.poll() is None:
        waited = time.time() - t0
        if waited > 8 and not told:
            told = True
            log(disc_log, "waiting for the drive: it's in the middle of retrying a hard-to-read spot and won't respond until that read ends")
            set_status(step="Stopping — waiting for the drive to finish retrying a bad spot",
                       note="Stopping… the drive is stuck retrying a bad spot and doesn't respond until it gives up "
                            "(can take a few minutes). Not waiting? Unplug the drive's USB cable: everything read so far "
                            "is saved, and the disc carries on from here next time.")
        if kill_after and waited > kill_after:
            try: p.kill()
            except OSError: pass
        time.sleep(1)
    if told: log(disc_log, "the drive let go after %d s" % (time.time() - t0))


def cmd_watch():
    """The app drops {"cmd": "skip"|"stop"} into status/_disc_cmd.json (our own control file)."""
    global skip_track, abort_disc
    while True:
        try:
            with open(CMD) as f: m = json.load(f)
        except FileNotFoundError:
            m = None
        except Exception:
            m = {}
        if m is not None:
            try: os.remove(CMD)
            except OSError: pass
            if m.get("cmd") == "skip": skip_track = True
            elif m.get("cmd") == "stop":
                abort_disc = True
                try: set_status(step="Stopping — finishing the current read, then keeping what was read",
                                note="Stop received — finishing the current read, then keeping what was read and ejecting")
                except Exception: pass
        try:
            if int(time.time()) % 5 == 0: guard_music()
        except Exception: pass
        time.sleep(1)


# ---------------------------------------------------------------- db / status
def db():
    c = sqlite3.connect(DB_PATH, timeout=60)
    c.row_factory = sqlite3.Row
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS ripped(sha256 TEXT PRIMARY KEY, dest TEXT, disc_id TEXT, added TEXT);
    CREATE TABLE IF NOT EXISTS discs(id TEXT PRIMARY KEY, kind TEXT, inserted TEXT, finished TEXT,
        state TEXT, label TEXT, volume TEXT, toc TEXT, mb_discid TEXT, mb_release TEXT,
        artist TEXT, album TEXT, year TEXT, tracks INT, dest TEXT, image TEXT, notes TEXT, log TEXT,
        fingerprint TEXT, nsfw INT DEFAULT 0);
    """)
    return c


QUIET_STATUS = False     # True for one-off commands (e.g. `finish`) so they never overwrite the live station's status


def set_status(**kw):
    if QUIET_STATUS: return
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    cur = {}
    try:
        with open(STATUS) as f: cur = json.load(f)
    except Exception:
        pass
    now = dt.datetime.now().isoformat(timespec="seconds")
    if "state" in kw and (kw["state"] != cur.get("state") or kw.get("disc", cur.get("disc")) != cur.get("disc")):
        cur["since"] = now                      # lets the page show how long a step has been running
    if "step" in kw and kw["step"] != cur.get("step"):
        cur["step_since"] = now
    cur.update(kw); cur["updated"] = now
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f: json.dump(cur, f)
    os.replace(tmp, STATUS)


def log(disc_log, msg):
    line = "%s  %s" % (dt.datetime.now().strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    if disc_log:
        with open(disc_log, "a", encoding="utf-8") as f: f.write(line + "\n")


def next_id(c, kind):
    prefix = "DVD" if kind.startswith("video-dvd") or kind == "data-dvd" else "CD"
    r = c.execute("SELECT id FROM discs WHERE id LIKE ? ORDER BY id DESC LIMIT 1", (prefix + "-%",)).fetchone()
    n = int(r["id"].split("-")[1]) + 1 if r else 1
    return "%s-%04d" % (prefix, n)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ---------------------------------------------------------------- drive detection
def drutil_status():
    """drutil can hang forever when the drive firmware wedges; never let it freeze the station."""
    try:
        return run(["drutil", "status"], timeout=20).stdout, False
    except subprocess.TimeoutExpired:
        return "", True


def drive_state():
    """Returns dict(present, media, dev, hung) using drutil."""
    out, hung = drutil_status()
    st = {"present": bool(out.strip()) or hung, "media": None, "dev": None, "hung": hung}
    m = re.search(r"Type:\s*(.+?)(?:\s{2,}|$)", out, re.M)
    if m and "No Media" not in m.group(1): st["media"] = m.group(1).strip()
    m = re.search(r"Name:\s*(/dev/disk\d+)", out)
    if m: st["dev"] = m.group(1)
    return st


def disk_info(dev):
    try:
        return plistlib.loads(subprocess.run(["diskutil", "info", "-plist", dev], capture_output=True).stdout)
    except Exception:
        return {}


def mount_points(dev):
    """All mounted volumes on the disc device (and its slices)."""
    out = []
    try:
        pl = plistlib.loads(subprocess.run(["diskutil", "list", "-plist", dev], capture_output=True).stdout)
        names = [dev.split("/")[-1]] + [p["DeviceIdentifier"] for d in pl.get("AllDisksAndPartitions", [])
                                        for p in d.get("Partitions", [])]
    except Exception:
        names = [dev.split("/")[-1]]
    for n in names:
        i = disk_info("/dev/" + n)
        if i.get("MountPoint"):
            out.append((i["MountPoint"], i.get("FilesystemType", ""), i.get("VolumeName", "")))
    return out


def classify(dev, media):
    set_status(step="Looking for files on the disc (burned discs can take a minute to answer)…")
    mps = mount_points(dev)
    fs = {m[1] for m in mps}
    vol = next((m[2] for m in mps if m[2]), "")
    if "cddafs" in fs:
        return "audio-cd", mps, vol
    set_status(step="Checking whether the disc has music tracks…")
    toc = cd_toc(dev)
    if toc and toc["audio_tracks"]:
        return "audio-cd", mps, vol
    set_status(step="Checking whether it's a video disc…")
    if any(os.path.isdir(os.path.join(m[0], "VIDEO_TS")) for m in mps):
        return "video-dvd", mps, vol
    if any(os.path.isdir(os.path.join(m[0], "BDMV")) for m in mps):
        return "video-bluray", mps, vol
    return ("data-dvd" if media and "DVD" in media.upper() else "data-cd"), mps, vol


# ---------------------------------------------------------------- audio CD
LAST_TOC_ERR = ""


def cd_toc(dev):
    """Parse `cd-paranoia -Q`.  Returns {tracks:[(n, start, length)], leadout, audio_tracks} or None."""
    tracks, txt = [], ""
    for attempt in range(4):     # scratched/slow discs: the drive may still be spinning up or re-reading
        try:
            p = run(["cd-paranoia", "-d", dev, "-Q"], timeout=90)
            txt = p.stderr + p.stdout
        except subprocess.TimeoutExpired:
            txt = "timed out"
        for m in re.finditer(r"^\s*(\d+)\.\s+(\d+)\s+\[[^\]]*\]\s+(\d+)\s+\[", txt, re.M):
            tracks.append((int(m.group(1)), int(m.group(3)), int(m.group(2))))  # (n, start, length)
        if tracks or stop:
            break
        if "Resource busy" in txt:      # someone else has the drive open: find out who, and free it
            holders = sorted({" ".join(l.split()[:2]) for l in run(["lsof", dev, dev.replace("/dev/disk", "/dev/rdisk")]).stdout.splitlines()[1:]})
            txt += " [held by: %s]" % (", ".join(holders) or "no process (macOS volume mount?)")
            quit_music_if_autolaunched(max_age=600)
            run(["diskutil", "unmountDisk", dev])
        time.sleep(8 * (attempt + 1))
    if not tracks:
        global LAST_TOC_ERR
        LAST_TOC_ERR = " ".join(l.strip() for l in txt.splitlines() if l.strip() and not l.startswith("("))[-200:]
        return None
    last = tracks[-1]
    return {"tracks": tracks, "leadout": last[1] + last[2], "audio_tracks": len(tracks), "raw": txt}


def mb_discid(first, last, leadout, offsets):
    """MusicBrainz disc ID.  offsets/leadout already include the 150-sector lead-in."""
    s = "%02X%02X" % (first, last)
    vals = [leadout] + offsets + [0] * (99 - len(offsets))
    s += "".join("%08X" % v for v in vals)
    d = base64.b64encode(hashlib.sha1(s.encode("ascii")).digest()).decode()
    return d.replace("+", ".").replace("/", "_").replace("=", "-")


def toc_ids(toc):
    first, last = toc["tracks"][0][0], toc["tracks"][-1][0]
    offsets = [t[1] + 150 for t in toc["tracks"]]
    leadout = toc["leadout"] + 150
    did = mb_discid(first, last, leadout, offsets)
    tocstr = " ".join(str(x) for x in [first, last, leadout] + offsets)
    return did, tocstr


def http_json(url, tries=5):
    """GET JSON; MusicBrainz allows ~1 request/second and answers 503 when exceeded."""
    import urllib.error
    for i in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (503, 429) and i < tries - 1:
                time.sleep(2 * (i + 1)); continue
            if e.code == 404:
                return {}
            raise


def mb_lookup(discid, tocstr):
    """Returns list of candidate releases (best first)."""
    url = "https://musicbrainz.org/ws/2/discid/%s?toc=%s&inc=artist-credits+recordings&fmt=json" % (
        discid, urllib.parse.quote(tocstr.replace(" ", "+"), safe="+"))
    try:
        data = http_json(url)
    except Exception as e:
        return [], "MusicBrainz lookup failed: %s" % e
    rels = data.get("releases", [])
    out = []
    for r in rels:
        media = r.get("media", [])
        # pick the medium whose disc list contains our id, else the one with matching track count
        mi = next((i for i, m in enumerate(media) if any(d.get("id") == discid for d in m.get("discs", []))), None)
        if mi is None:
            mi = next((i for i, m in enumerate(media) if m.get("track-count") == len(tocstr.split()) - 3), 0)
        med = media[mi] if media else {}
        artist = "".join(a.get("name", "") + a.get("joinphrase", "") for a in r.get("artist-credit", [])) or "Unknown Artist"
        tracks = []
        for t in med.get("tracks", []):
            ta = "".join(a.get("name", "") + a.get("joinphrase", "") for a in t.get("artist-credit", [])) or artist
            tracks.append({"n": int(t.get("position") or t.get("number") or 0), "title": t.get("title", ""), "artist": ta,
                           "secs": (t.get("length") or 0) / 1000 or None})
        out.append({"mbid": r.get("id"), "title": r.get("title", ""), "artist": artist,
                    "date": r.get("date", ""), "country": r.get("country", ""),
                    "disc": mi + 1, "discs": len(media), "tracks": tracks,
                    "exact": any(d.get("id") == discid for d in med.get("discs", []))})
    # A fuzzy match only shares the track count with this disc. Keep it only if the track LENGTHS agree too
    # (mean < 3 s off); otherwise MusicBrainz just doesn't know this disc (e.g. CD-0015 came back as an unrelated album).
    lengths = onlinelookup.toc_lengths(tocstr)
    for x in out:
        x["score"] = round(onlinelookup.score(x, lengths), 1)
    dropped = [x for x in out if not x["exact"] and x["score"] >= 3]
    out = [x for x in out if x["exact"] or x["score"] < 3]
    out.sort(key=lambda x: (not x["exact"], x["score"], x["date"] or "9999"))
    return out, ("MusicBrainz offered %d look-alike release(s) with the same track count but different track lengths — ignored"
                 % len(dropped)) if dropped and not out else ""


def fetch_cover(mbid, dest):
    try:
        req = urllib.request.Request("https://coverartarchive.org/release/%s/front-500" % mbid, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
        if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
            with open(dest, "wb") as f: f.write(data)
            return True
    except Exception:
        pass
    return False


class TrackTimeout(RuntimeError): pass
class DriveStuck(RuntimeError): pass
class TrackSkipped(RuntimeError): pass


def rip_audio(c, disc_id, dev, disc_log):
    global rip_guard
    rip_guard = [time.time(), disc_log, False]
    try:
        return _rip_audio(c, disc_id, dev, disc_log)
    finally:
        rip_guard = None


def _gnudb_step(tocstr, n_tracks, disc_log):
    """Ask GnuDB about the disc's layout; a usable answer (same track count) becomes the disc's name, marked 'please verify'."""
    g = onlinelookup.gnudb(tocstr, settings()["gnudb_email"])
    gl = onlinelookup.gnudb_last
    if gl["state"] == "not-registered":
        log(disc_log, "GnuDB knows this disc (%d entr%s) but won't answer until the app is registered — see Look-up services on the Disc station page" % (gl["matches"], "y" if gl["matches"] == 1 else "ies"))
    elif gl["state"] == "no-match": log(disc_log, "No GnuDB match")
    elif gl["state"] == "error": log(disc_log, "GnuDB look-up failed: %s" % gl.get("error"))
    with open(os.path.join(os.path.dirname(disc_log), "gnudb.json"), "w") as f: json.dump(g, f, indent=1)
    if g and len(g[0]["tracks"]) == n_tracks:
        g = g[0]
        rel = {"mbid": None, "title": g["title"], "artist": g["artist"] or "Unknown Artist", "date": g["date"],
               "disc": 1, "discs": 1, "tracks": g["tracks"], "exact": False, "source": "gnudb"}
        log(disc_log, "GnuDB: %s — %s (%s)  [please verify]" % (rel["artist"], rel["title"], rel["date"] or "?"))
        return rel
    return None


def _rip_audio(c, disc_id, dev, disc_log):
    if quit_music_if_autolaunched():
        log(disc_log, "Music opened for this disc and was holding the drive — quit it")
        time.sleep(2)
    toc = cd_toc(dev)
    if not toc:
        raise RuntimeError("could not read the CD's table of contents (cd-paranoia -Q failed: %s)" % LAST_TOC_ERR)
    did, tocstr = toc_ids(toc)
    with open(os.path.join(os.path.dirname(disc_log), "toc.txt"), "w") as f:
        f.write("MusicBrainz disc id: %s\nTOC: %s\n\n%s" % (did, tocstr, toc["raw"]))
    log(disc_log, "TOC: %d tracks, disc id %s" % (len(toc["tracks"]), did))
    c.execute("UPDATE discs SET toc=?, mb_discid=?, tracks=? WHERE id=?", (tocstr, did, len(toc["tracks"]), disc_id)); c.commit()

    lp = onlinelookup.lookup_prefs()     # your look-up order (Identify music): which disc-ID service is asked first
    use_mb = "musicbrainz" not in lp["off"]
    use_gnu = "gnudb" not in lp["off"] and bool(settings().get("gnudb_email"))
    rel = None
    if use_gnu and lp["disc"][0] == "gnudb":
        rel = _gnudb_step(tocstr, len(toc["tracks"]), disc_log)
    cands, err = mb_lookup(did, tocstr) if use_mb and not rel else ([], None)
    if err: log(disc_log, err)
    # Order of trust: exact disc ID (MusicBrainz, GnuDB) > fingerprint confirmed by track lengths > look-alikes.
    # Look-alikes (fuzzy TOC matches) are never filed automatically; they're offered in Name this disc.
    lookalikes = [dict(x, source="musicbrainz", id=x["mbid"], via="look-alike",
                       cover=["https://coverartarchive.org/release/%s/front" % x["mbid"]]) for x in cands if not x["exact"]]
    cands = [x for x in cands if x["exact"]] or cands
    rel = rel or (cands[0] if cands and cands[0]["exact"] else None)
    if lookalikes and not rel:
        log(disc_log, "MusicBrainz has no exact entry; %d look-alike release(s) with matching track lengths kept for you to pick from" % len(lookalikes))
    if rel and rel.get("source") == "gnudb": pass
    elif rel:
        log(disc_log, "MusicBrainz: %s — %s (%s)%s%s" % (rel["artist"], rel["title"], rel["date"] or "?",
            "" if rel["exact"] else "  [fuzzy TOC match — please verify]", "  +%d other candidates" % (len(cands) - 1) if len(cands) > 1 else ""))
    elif not use_mb:
        log(disc_log, "MusicBrainz is turned off in the look-up order")
    else:
        log(disc_log, "No MusicBrainz match")
    with open(os.path.join(os.path.dirname(disc_log), "musicbrainz.json"), "w") as f:
        json.dump(cands, f, indent=1)
    if not rel and use_gnu and lp["disc"][0] != "gnudb":            # free CDDB look-up by TOC (needs a registered e-mail)
        rel = _gnudb_step(tocstr, len(toc["tracks"]), disc_log)
    if lookalikes:
        with open(os.path.join(os.path.dirname(disc_log), "online.json"), "w") as f: json.dump(lookalikes[:8], f, indent=1)
    if rel:      # show the name on the page while the tracks are being read (it's written again when filed)
        c.execute("UPDATE discs SET mb_release=?, artist=?, album=?, year=? WHERE id=?",
                  (rel["mbid"], rel["artist"], rel["title"], (rel["date"] or "")[:4] or None, disc_id)); c.commit()
        set_status(note="Found: %s — %s. Reading the tracks…" % (rel["artist"], rel["title"]))
    if not rel:
        log(disc_log, "No exact match yet; tracks are read first, then fingerprinted (AcoustID) if a key is set")

    # release cddafs mount so cd-paranoia gets the device (unmount only, nothing is written)
    run(["diskutil", "unmountDisk", dev])
    work = os.path.join(STAGING, disc_id); os.makedirs(work, exist_ok=True)
    n_tracks = len(toc["tracks"])
    flacs = []
    # a retry of a disc that stopped part-way (or was filed partial) only reads the tracks still missing
    prev_dest = c.execute("SELECT dest FROM discs WHERE id=?", (disc_id,)).fetchone()["dest"]
    have = set()
    if prev_dest and os.path.isdir(os.path.join(ARCHIVE, prev_dest)):
        have = {int(f[:2]) for f in os.listdir(os.path.join(ARCHIVE, prev_dest)) if re.match(r"\d\d - .*\.flac$", f)}
        if have: log(disc_log, "already in the archive from an earlier attempt: track(s) %s" % ", ".join(map(str, sorted(have))))
    limit_min = float(settings().get("careful_limit_min", 20))
    unreadable = []
    notread = []          # tracks not tried because you pressed Stop & eject (not the disc's fault)
    mode = settings().get("rip_mode", "verified-fast")
    log(disc_log, "rip mode: %s" % ("two fast reads compared, careful re-read on mismatch" if mode == "verified-fast"
                                    else "careful (cd-paranoia) for every track"))
    verify_summary = []
    # Disc-ID services answered above from the TOC alone. A fingerprint needs real audio, but only from 3 tracks:
    # start the AcoustID check in the background as soon as those 3 are read, while the rest of the disc is read.
    early = {"thread": None, "rel": None}
    fp_want = set()
    if not rel and not have and settings().get("acoustid_auto") is not False:
        import fingerprint
        if fingerprint.api_key():
            usable = [j + 1 for j, x in enumerate(onlinelookup.toc_lengths(tocstr)) if x >= 30]
            k = min(3, len(usable))
            fp_want = {usable[round(j * (len(usable) - 1) / (k - 1))] if k > 1 else usable[0] for j in range(k)}
    def maybe_start_fp():
        if early["thread"] or not fp_want: return
        got = {tn: tp for tn, tp in flacs if tn in fp_want}
        if len(got) == len(fp_want):
            def work():
                try: early["rel"] = acoustid_for_disc(disc_id, got, tocstr, disc_log)
                except Exception as e: log(disc_log, "AcoustID failed: %s" % e)
            log(disc_log, "tracks %s are read — asking AcoustID now, while the rest of the disc is read" % ", ".join(map(str, sorted(got))))
            early["thread"] = threading.Thread(target=work, daemon=True); early["thread"].start()
    for i, (n, start, length) in enumerate(toc["tracks"]):
        if stop: raise RuntimeError("stopped by user")
        wav = os.path.join(work, "track%02d.wav" % n)
        expected = length * 2352 + 44
        if n in have:
            verify_summary.append((n, "kept from earlier attempt")); continue
        if not abort_disc and not os.path.exists(dev):     # disc ejected / drive unplugged mid-rip: stop, don't blame the tracks
            log(disc_log, "the disc left the drive — stopping; tracks read so far are kept")
            globals()["abort_disc"] = True
        if abort_disc:
            notread.append(n); verify_summary.append((n, "not read (stopped)")); continue
        globals()["skip_track"] = False       # a Skip pressed between tracks doesn't carry over to this one
        staged = wav[:-4] + ".flac"
        if os.path.exists(staged) and run(["flac", "-t", "--silent", staged]).returncode == 0:
            log(disc_log, "track %d/%d: using the copy read and verified on an earlier attempt" % (n, n_tracks))
            verify_summary.append((n, "staged earlier")); flacs.append((n, staged)); maybe_start_fp(); continue

        def read_pass(out, careful, label, w0, w1, limit=None):
            """One cd-paranoia read; progress mapped into [w0, w1] of this track's share."""
            args = ["cd-paranoia", "-d", dev, "-w"] + (["--never-skip=40"] if careful else ["-Z"]) + [str(n), out]
            set_status(state="ripping", disc=disc_id, kind="audio-cd", track=n, tracks=n_tracks,
                       note="Track %d of %d — %s" % (n, n_tracks, label))
            p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            t0 = time.time()
            while p.poll() is None:
                if stop: p.terminate(); raise RuntimeError("stopped by user")
                global skip_track
                if skip_track or abort_disc:
                    why = "stopped by you" if abort_disc else "skipped by you"
                    skip_track = False
                    p.terminate()
                    try: p.wait(15)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        try: p.wait(15)
                        except subprocess.TimeoutExpired:
                            raise DriveStuck("drive stopped responding while reading track %d" % n)
                    raise TrackSkipped(why)
                if limit and time.time() - t0 > limit:
                    p.terminate()
                    try: p.wait(15)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        try: p.wait(15)
                        except subprocess.TimeoutExpired:
                            raise DriveStuck("drive stopped responding while re-reading track %d" % n)
                    raise TrackTimeout("careful re-read of track %d gave up after %d min" % (n, limit // 60))
                time.sleep(1)
                try: frac = min(os.path.getsize(out) / float(expected), 1.0)
                except OSError: frac = 0
                set_status(pct=round(100.0 * (i + w0 + (w1 - w0) * frac) / n_tracks, 1))
            err = p.stderr.read()
            if p.returncode != 0 or not os.path.exists(out):
                raise RuntimeError("cd-paranoia failed on track %d (%s): %s" % (n, label, err[-300:]))
            with open(disc_log, "a") as f: f.write(err[-1500:] + "\n")
            return err

        def pcm_hash(path):
            h = hashlib.sha256()
            with open(path, "rb") as f:
                f.seek(44)
                for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
            return h.hexdigest()

        if mode == "verified-fast":
            log(disc_log, "track %d/%d: fast read 1 (%d sectors)" % (n, n_tracks, length))
            wav2 = wav[:-4] + ".pass2.wav"
            fast_limit = max(600, length / 75.0 * 3)   # a fast read is ~real time or quicker; 3x is plenty
            try:
                read_pass(wav, False, "fast read 1 of 2", 0.0, 0.45, limit=fast_limit)
                read_pass(wav2, False, "fast read 2 of 2 (verify)", 0.45, 0.9, limit=fast_limit)
                h1, h2 = pcm_hash(wav), pcm_hash(wav2)
            except DriveStuck:
                raise
            except TrackSkipped as ex:
                log(disc_log, "  track %d %s — not read this time; re-insert the disc later to read it" % (n, ex))
                (notread if abort_disc else unreadable).append(n); verify_summary.append((n, "not read (stopped)" if abort_disc else "skipped"))
                for f in (wav, wav2):
                    if os.path.exists(f): os.remove(f)   # partial staging files we created
                continue
            except Exception as ex:
                if stop: raise
                log(disc_log, "  track %d: fast read failed (%s)" % (n, str(ex)[:120]))
                h1, h2 = "a", "b"
            if os.path.exists(wav2): os.remove(wav2)   # staging temp file we created
            if h1 == h2 and os.path.getsize(wav) == expected:
                log(disc_log, "  track %d verified: two reads identical (sha256 %s…)" % (n, h1[:16]))
                verify_summary.append((n, "verified-2x"))
            else:
                log(disc_log, "  track %d: reads DIFFER — careful re-read with cd-paranoia (limit %d min)" % (n, limit_min))
                try:
                    err = read_pass(wav, True, "careful re-read (reads differed)", 0.0, 1.0, limit=limit_min * 60)
                except DriveStuck:
                    raise
                except Exception as ex:      # time limit, I/O error, cd-paranoia failure, or skipped from the app
                    if stop: raise
                    if isinstance(ex, TrackSkipped):
                        log(disc_log, "  track %d %s during the careful re-read — re-insert the disc later to read it" % (n, ex))
                        (notread if abort_disc else unreadable).append(n); verify_summary.append((n, "not read (stopped)" if abort_disc else "skipped"))
                        if os.path.exists(wav): os.remove(wav)
                        continue
                    log(disc_log, "  track %d UNREADABLE — skipped (%s). Clean the disc and re-insert to retry it." % (n, str(ex)[:160]))
                    unreadable.append(n); verify_summary.append((n, "unreadable"))
                    if os.path.exists(wav): os.remove(wav)   # partial staging file we created
                    continue
                problems = "skip" in err.lower() or "scratch" in err.lower()
                verify_summary.append((n, "paranoia" + (" (read problems)" if problems else "")))
                if problems: log(disc_log, "  track %d: paranoia reported read problems — listen to this track" % n)
        else:
            log(disc_log, "ripping track %d/%d carefully (%d sectors)" % (n, n_tracks, length))
            try:
                err = read_pass(wav, True, "careful read", 0.0, 1.0)
            except TrackSkipped as ex:
                log(disc_log, "  track %d %s — re-insert the disc later to read it" % (n, ex))
                (notread if abort_disc else unreadable).append(n); verify_summary.append((n, "not read (stopped)" if abort_disc else "skipped"))
                if os.path.exists(wav): os.remove(wav)
                continue
            problems = "skip" in err.lower() or "scratch" in err.lower()
            verify_summary.append((n, "paranoia" + (" (read problems)" if problems else "")))
            if problems: log(disc_log, "  track %d: paranoia reported read problems — see log" % n)
        flac = wav[:-4] + ".flac"
        e = run(["flac", "-8", "--verify", "--silent", "-f", "-o", flac, wav])
        if e.returncode != 0:
            raise RuntimeError("flac encode failed on track %d: %s" % (n, e.stderr[-300:]))
        os.remove(wav)  # staging temp file we created
        flacs.append((n, flac)); maybe_start_fp()

    weak = [t for t, v in verify_summary if "problems" in v]
    log(disc_log, "verification: " + ", ".join("%d:%s" % tv for tv in verify_summary))
    notes = []
    if abort_disc: log(disc_log, "stopped by you — keeping the tracks read so far; re-insert to read the rest")
    if unreadable: notes.append("UNREADABLE track(s) %s — clean disc and re-insert; only those are re-read" % ", ".join(map(str, unreadable)))
    if notread: notes.append("not read yet (you stopped it): track(s) %s — put the disc back in to read them" % ", ".join(map(str, notread)))
    if weak: notes.append("read problems on track(s) %s — listen/check" % ", ".join(map(str, weak)))
    c.execute("UPDATE discs SET notes=? WHERE id=?", ("; ".join(notes) or None, disc_id)); c.commit()
    if not flacs and notread and not unreadable:
        raise RuntimeError("stopped by you before any track was read")
    if not flacs:
        if unreadable: raise RuntimeError("no track could be read this time (unreadable: %s)" % ", ".join(map(str, unreadable)))

    # nothing matched by disc ID: listen to a few tracks (AcoustID), confirm by the disc's own track lengths
    if early["thread"]:                                       # started mid-rip: wait for its answer (files are still in staging)
        set_status(note="Finishing the AcoustID check…"); early["thread"].join(timeout=300)
        if not rel and early["rel"]: rel = early["rel"]
    elif not rel and not have and flacs and not abort_disc:  # a sample track couldn't be read: check what we have now
        got = acoustid_for_disc(disc_id, dict(flacs), tocstr, disc_log, live=True)
        if got:
            rel = got

    # tag + place
    if rel:
        year = (rel["date"] or "")[:4]
        album = rel["title"] + (" (Disc %d)" % rel["disc"] if rel["discs"] > 1 else "")
        folder = ruleset.album_folder(album, year, "", rel["artist"])     # your ruleset's album folder name
        dest_rel = "%s/%s/%s" % (ruleset.folder("cd"), archiver.clean(rel["artist"]), folder)   # bit-perfect rips of your own discs
    else:
        dest_rel = "%s/_Unidentified/%s" % (ruleset.folder("cd"), disc_id)
    if have:
        dest_rel = prev_dest                 # fill in the missing tracks of the earlier partial rip
    dest = os.path.join(ARCHIVE, dest_rel)
    if not have and os.path.exists(dest):
        dest_rel += " [%s]" % disc_id; dest = os.path.join(ARCHIVE, dest_rel)
    os.makedirs(dest, exist_ok=bool(have))
    cover = os.path.join(dest, "cover.jpg") if rel and rel["mbid"] and fetch_cover(rel["mbid"], os.path.join(dest, "cover.jpg")) else None
    if rel and not cover:                                     # no Cover Art Archive image: try Deezer / iTunes
        got = onlinelookup.fetch_cover(onlinelookup.search(rel["artist"], rel["title"], tocstr), os.path.join(dest, "cover.jpg"))
        if got:
            cover = os.path.join(dest, "cover.jpg")
            log(disc_log, "cover from %s (%dpx)" % (got[0], got[2]))
    byn = {t["n"]: t for t in (rel["tracks"] if rel else [])}
    for n, flac in flacs:
        t = byn.get(n, {})
        title = t.get("title") or "Track %02d" % n
        tags = ["TRACKNUMBER=%d" % n, "TRACKTOTAL=%d" % n_tracks, "TITLE=%s" % title,
                "COMMENT=Ripped from %s with cd-paranoia" % disc_id, "MEDIA_ARCHIVE_DISC=%s" % disc_id]
        if rel:
            tags += ["ARTIST=%s" % t.get("artist", rel["artist"]), "ALBUMARTIST=%s" % rel["artist"],
                     "ALBUM=%s" % rel["title"], "DATE=%s" % rel["date"], "DISCNUMBER=%d" % rel["disc"],
                     "DISCTOTAL=%d" % rel["discs"], "MUSICBRAINZ_DISCID=%s" % did]
            if rel["mbid"]: tags.append("MUSICBRAINZ_ALBUMID=%s" % rel["mbid"])
        args = ["metaflac", "--remove-all-tags"] + ["--set-tag=%s" % x for x in tags]
        if cover: args.append("--import-picture-from=%s" % cover)
        run(args + [flac])
        name = "%02d - %s.flac" % (n, archiver.clean(title, 120))
        final = os.path.join(dest, name)
        shutil.move(flac, final)          # staging -> archive (both ours)
        if run(["flac", "-t", "--silent", final]).returncode != 0:
            raise RuntimeError("verify failed: %s" % final)
        h = archiver.sha256(final)
        c.execute("INSERT OR IGNORE INTO ripped(sha256, dest, disc_id, added) VALUES(?,?,?,?)",
                  (h, os.path.join(dest_rel, name), disc_id, dt.datetime.now().isoformat()))
        archiver.audit_file("ripped", source=disc_id, src_abs="%s track %d" % (dev, n), src_drive=DRIVE_NAME,
                            dest_abs=final, dest_volume=ARCH_VI.get("volume_name"), dest_volume_uuid=ARCH_VI.get("volume_uuid"),
                            dest_drive=archiver.drive_label(ARCH_VI), sha256=h, size=os.path.getsize(final))
    for extra in ("toc.txt", "musicbrainz.json", "rip.log"):
        src = os.path.join(os.path.dirname(disc_log), extra)
        if os.path.exists(src): shutil.copy2(src, os.path.join(dest, extra))
    shutil.rmtree(work, ignore_errors=True)
    c.execute("UPDATE discs SET mb_release=?, artist=?, album=?, year=?, dest=? WHERE id=?",
              (rel["mbid"] if rel else None, rel["artist"] if rel else None, rel["title"] if rel else None,
               (rel["date"] or "")[:4] if rel else None, dest_rel, disc_id))
    c.commit()
    if unreadable or notread:
        log(disc_log, "PARTIAL -> %s (missing track(s) %s)" % (dest_rel, ", ".join(map(str, sorted(unreadable + notread)))))
        return "partial"
    log(disc_log, "done -> %s" % dest_rel)
    return "done" if rel and rel["exact"] and not weak else "review"


# ---------------------------------------------------------------- keep Music.app off the drive
DIGIHUB_KEY = "com.apple.digihub.cd.music.appeared"
DIGIHUB_SAVE = os.path.join(SYSTEM, "status", "_digihub_prev.json")


def cd_autoplay_off():
    """While the station runs, macOS ignores inserted audio CDs (normally it opens Music, which grabs the
    drive). The user's previous setting is saved and put back by cd_autoplay_restore()."""
    if not os.path.exists(DIGIHUB_SAVE):      # don't overwrite the saved original after a crash
        prev = run(["defaults", "export", "com.apple.digihub", "-"])
        with open(DIGIHUB_SAVE, "w") as f:
            json.dump({"plist": prev.stdout if prev.returncode == 0 else None}, f)
    run(["defaults", "write", "com.apple.digihub", DIGIHUB_KEY, "-dict", "action", "-int", "1"])   # 1 = ignore


def cd_autoplay_restore():
    try:
        with open(DIGIHUB_SAVE) as f: prev = json.load(f).get("plist")
    except (OSError, ValueError):
        return
    run(["defaults", "delete", "com.apple.digihub", DIGIHUB_KEY])
    if prev and DIGIHUB_KEY in prev:     # the user had their own setting: put it back exactly
        subprocess.run(["defaults", "import", "com.apple.digihub", "-"], input=prev, text=True, capture_output=True)
    os.remove(DIGIHUB_SAVE)


def quit_music_if_autolaunched(max_age=90):
    """Fallback: if Music started in the last `max_age` seconds (i.e. because a disc went in), quit it.
    A Music session the user already had open is left alone."""
    pid = run(["pgrep", "-f", "Music.app/Contents/MacOS/Music"]).stdout.split()
    if not pid: return False
    et = run(["ps", "-o", "etime=", "-p", pid[0]]).stdout.strip()      # [[dd-]hh:]mm:ss
    parts = [int(x) for x in re.split(r"[-:]", et)] if et else []
    secs = sum(v * m for v, m in zip(reversed(parts), (1, 60, 3600, 86400)))
    if not et or secs > max_age: return False
    run(["osascript", "-e", 'tell application "Music" to quit'], timeout=15)
    for _ in range(10):
        if not run(["pgrep", "-f", "Music.app/Contents/MacOS/Music"]).stdout.strip(): break
        time.sleep(1)
    return True


DVD_APPS = (("DVD Player", "DVD Player.app/Contents/MacOS/DVD Player"), ("TV", "TV.app/Contents/MacOS/TV"),
            ("QuickTime Player", "QuickTime Player.app/Contents/MacOS/QuickTime Player"), ("VLC", "VLC.app/Contents/MacOS/VLC"))


def quit_dvd_apps_if_autolaunched(max_age=90):
    """macOS can open a player when a video DVD goes in, and the player then holds (or ejects) the disc.
    Quit a player only if it started in the last `max_age` seconds (because of this disc); one the owner
    already had open is left alone."""
    quit_any = False
    for name, pat in DVD_APPS:
        pid = run(["pgrep", "-f", pat]).stdout.split()
        if not pid: continue
        et = run(["ps", "-o", "etime=", "-p", pid[0]]).stdout.strip()
        parts = [int(x) for x in re.split(r"[-:]", et)] if et else []
        secs = sum(v * m for v, m in zip(reversed(parts), (1, 60, 3600, 86400)))
        if not et or secs > max_age: continue
        run(["osascript", "-e", 'tell application "%s" to quit' % name], timeout=15)
        for _ in range(10):
            if not run(["pgrep", "-f", pat]).stdout.strip(): break
            time.sleep(1)
        quit_any = True
    return quit_any


# ---------------------------------------------------------------- data disc
SYNC = b"\x00" + b"\xff" * 10 + b"\x00"


def raw_to_iso(binf, iso):
    """2352-byte raw CD sectors -> 2048-byte user data (Mode 1 at offset 16, Mode 2 Form 1 at 24).
    Sectors without a sync header (unread areas, audio) become zeros so offsets stay correct."""
    n = 0
    with open(binf, "rb") as fi, open(iso + ".partial", "wb") as fo:
        while True:
            sec = fi.read(2352)
            if len(sec) < 2352: break
            if sec[:12] == SYNC and sec[15] == 1: fo.write(sec[16:2064])
            elif sec[:12] == SYNC and sec[15] == 2: fo.write(sec[24:2072])
            else: fo.write(bytes(2048))
            n += 1
        fo.flush(); os.fsync(fo.fileno())
    os.replace(iso + ".partial", iso)
    return n


def image_data(c, disc_id, dev, vol, disc_log):
    os.makedirs(IMAGES, exist_ok=True)
    iso = os.path.join(IMAGES, "%s%s.iso" % (disc_id, (" - " + archiver.clean(vol, 60)) if vol else ""))
    old = sorted(n for n in os.listdir(IMAGES) if n.endswith(".map") and (n.startswith(disc_id + " - ") or n == disc_id + ".map"))
    if old: iso = os.path.join(IMAGES, old[-1][:-4] + ".iso")     # an earlier (partial) read: keep using its files
    mapf = iso[:-4] + ".map"
    ddir = os.path.join(SYSTEM, "discs", disc_id)
    mnt = os.path.join(MOUNTS, disc_id)
    if os.path.ismount(mnt):          # the copy from an earlier read is open: close it before the image is written again
        if run(["hdiutil", "detach", mnt]).returncode != 0: run(["hdiutil", "detach", "-force", mnt])
    set_status(state="imaging", disc=disc_id, kind="data", pct=None,
               step="Taking the disc out of Finder so it can be copied sector by sector…",
               note="Copying the whole disc sector by sector")
    log(disc_log, "unmounting the disc from Finder: a sector-by-sector copy needs the drive to itself "
                  "(the finished copy is opened read-only afterwards)")
    run(["diskutil", "unmountDisk", dev])
    # Data CDs with a CD partition scheme (old Mac/hybrid discs) expose the whole disk only as raw
    # 2352-byte sectors (slices aren't readable without root). Then: ddrescue the raw disc to a .bin
    # (keeps bad-sector retries), and extract the 2048-byte user data of each sector into the .iso.
    info = disk_info(dev)
    bs = info.get("DeviceBlockSize") or 2048
    rdev = dev.replace("/dev/disk", "/dev/rdisk")
    size = info.get("TotalSize") or info.get("Size") or 0
    size = (size // bs) * bs            # whole sectors only (ddrescue refuses a partial one)
    target = iso if bs == 2048 else iso[:-4] + ".bin"
    log(disc_log, "imaging %s (%s bytes, %d-byte sectors) -> %s" % (rdev, size, bs, os.path.basename(target)))
    resumed = os.path.exists(mapf)
    if resumed:
        before = partialdisc.summary(mapf, size)
        log(disc_log, "resuming from the earlier read: %.1f%% already copied, only the rest is read again" % before["pct"])
    giveup = float(settings().get("stuck_giveup_min", 15) or 0)       # 0 = keep trying for ever
    stopped, stop_why = read_with_skips(rdev, target, mapf, size, bs, disc_log, giveup * 60)
    return finish_image(c, disc_id, iso, target, mapf, size, bs, vol, rdev, disc_log, ddir, mnt,
                        why=(stop_why or "stopped by you") if stopped else None, resumed=resumed)



def map_pos(mapf):
    """ddrescue's own position line in its map: (byte offset, status). None if there's no map yet."""
    try:
        with open(mapf) as f:
            for line in f:
                p = line.split()
                if line.startswith("#") or len(p) < 2: continue
                return int(p[0], 0), p[1]
    except (OSError, ValueError):
        return None


SKIP_MIN_JUMP = 16 * 2**20      # first jump past a stuck spot; doubles while the drive keeps sticking, up to 512 MB
SKIP_MAX_JUMP = 512 * 2**20
SKIP_MAX_RESTARTS = 60


class ReadFailed(RuntimeError):
    """ddrescue itself gave up (not a stop by you)."""


def read_with_skips(rdev, target, mapf, size, bs, disc_log, giveup_s, skip_s=None):
    """Read a data disc with ddrescue without letting one scratched spot end the read.
    1. Forward, copying only what reads easily (-n). If the drive hangs on a spot, stop and carry on
       further along (16 MB past it, then 32, 64… while it keeps sticking).
    2. Backward from the end (-R -n), which reads the stretches that were jumped over up to the bad
       spot from its other side, skipping the same way.
    3. One normal pass over whatever is left (ddrescue trims and retries the bad spots), which gives up
       after the user's "give up after N min" setting, as before.
    Returns (stopped, why): stopped=True when something was left unread on purpose (stuck, or stopped by you).
    ddrescue keeps its map between passes, so nothing read is ever read twice and a re-insert carries on."""
    if skip_s is None: skip_s = min(giveup_s or 900, 180)     # a stuck spot is skipped after 3 min in the quick passes
    base = ["ddrescue", "-b", str(bs)]
    restarts, skipped = 0, 0

    def one(args, limit_s, label):
        """Run one ddrescue; 'done' when it ends by itself, 'stuck' when no new data for limit_s."""
        p = subprocess.Popen(base + args + [rdev, target, mapf], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        last_new, last_mtime = time.time(), None
        while p.poll() is None:
            if stop:
                stop_reader(p, disc_log, None, kill_after=30)   # SIGTERM first: ddrescue saves its map when it stops
                raise RuntimeError("stopped by user (ddrescue map kept; can resume)")
            if abort_disc:          # Stop & eject: keep what was read and use it now; the rest can be read later
                stop_reader(p, disc_log, None)
                return "abort"
            try:
                mt = os.path.getmtime(target)
                if mt != last_mtime: last_mtime, last_new = mt, time.time()
            except OSError:
                pass
            if limit_s and time.time() - last_new > limit_s:
                stop_reader(p, disc_log, None)
                return "stuck"
            time.sleep(2)
            try:
                done = partialdisc.summary(mapf, size)["pct"] if os.path.exists(mapf) else None
                set_status(state="imaging", note="Copying the whole disc sector by sector" + (" · " + label if label else ""),
                           step="Reading the disc — it's out of Finder until the copy is done", pct=done)
            except Exception:
                pass
        err = p.stderr.read()
        if p.returncode != 0: raise ReadFailed("ddrescue failed: %s" % err[-300:])
        return "done"

    def passes(reverse):
        """A quick pass in one direction that hops over stuck spots. Returns 'done' or 'abort'."""
        nonlocal restarts, skipped
        jump, start, end = SKIP_MIN_JUMP, None, None
        while True:
            if reverse: args = ["-R", "-n"] + (["-s", str(end)] if end is not None else (["-s", str(size)] if size else []))
            else: args = ["-n"] + (["-i", str(start)] if start is not None else []) + (["-s", str(size - start) if start is not None else str(size)] if size else [])
            label = "reading backwards from the end" if reverse else ("skipping past bad spots" if skipped else "")
            try:
                r = one(args, skip_s, label)
            except ReadFailed as e:      # a quick pass failing mustn't lose the disc: keep what's read, go on to the next pass
                log(disc_log, "this quick pass ended early (%s) — keeping what was read and going on" % str(e).strip().splitlines()[-1][:160])
                return "done"
            if r != "stuck": return r
            pos = (map_pos(mapf) or (0, ""))[0]
            restarts += 1; skipped += 1
            if restarts > SKIP_MAX_RESTARTS: return "done"
            if reverse:
                end = max(0, (pos - jump) // bs * bs)      # whole sectors: ddrescue refuses a position mid-sector
                log(disc_log, "stuck at %s reading backwards — jumping %d MB further back" % (fmt_bytes(pos), jump >> 20))
                if end <= 0: return "done"
            else:
                start = (pos + jump) // bs * bs
                log(disc_log, "stuck at %s — no new data for %d s; jumping %d MB ahead and coming back to it later"
                    % (fmt_bytes(pos), skip_s, jump >> 20))
                if size and start >= size: return "done"
            set_status(note="A scratched spot at %s: skipping ahead and coming back to it later" % fmt_bytes(pos))
            jump = min(jump * 2, SKIP_MAX_JUMP)

    if passes(False) == "abort" or (skipped and passes(True) == "abort"):
        log(disc_log, "stopped by you — keeping everything read so far and processing it")
        return True, "stopped by you"
    if skipped:
        sm = partialdisc.summary(mapf, size)
        log(disc_log, "quick passes done: %.1f%% read (%d stuck spot%s skipped); now retrying the bad spots"
            % (sm["pct"], skipped, "" if skipped == 1 else "s"))
    try:
        r = one(["-r", "3"] + (["-s", str(size)] if size else []), giveup_s, "retrying the bad spots" if skipped else "")
    except ReadFailed as e:
        if not os.path.exists(mapf): raise
        log(disc_log, "the retry pass ended early (%s) — keeping everything read so far" % str(e).strip().splitlines()[-1][:160])
        return True, "the drive gave up on the bad spots"
    if r == "abort":
        log(disc_log, "stopped by you — keeping everything read so far and processing it")
        return True, "stopped by you"
    if r == "stuck":
        m = giveup_s / 60
        log(disc_log, "no new data for %d min — giving up on the stuck spot (setting: give up after %d min); "
                      "keeping everything read so far" % (m, m))
        set_status(note="No new data for %d min — giving up on the bad spot and keeping what was read" % m)
        return True, "gave up after %d min stuck on a bad spot" % m
    return False, None

def finish_image(c, disc_id, iso, target, mapf, size, bs, vol, rdev, disc_log, ddir, mnt, why=None, resumed=False):
    """Everything after the disc has been read (fully or partly): image, checksum, mount, catalogue."""
    prog = partialdisc.summary(mapf, size)
    if not prog["rescued"]:
        raise RuntimeError("nothing could be read from the disc yet (map kept: clean it and re-insert to try again)")
    complete = prog["unread"] == 0
    why = why or "%d unreadable spot%s after retries" % (prog["bad_areas"], "" if prog["bad_areas"] == 1 else "s")
    if not complete:
        log(disc_log, "partial read: %.1f%% of the disc copied (%s) — using what was read now; "
                      "re-insert the disc later to read only the missing parts" % (prog["pct"], why))
        set_status(state="working", pct=None, note="Partly read (%.1f%%) — using what was read now" % prog["pct"],
                   step="Marking the parts of the disc that weren't read…")
    if bs == 2352:
        set_status(state="working", note="Disc read — turning the raw copy into a normal disc image" if complete else
                   "Partly read (%.1f%%) — turning the raw copy into a disc image" % prog["pct"],
                   step="Extracting the files' sectors from the raw copy…", pct=None)
        n = partialdisc.raw_to_iso(target, iso, size // 2352)
        log(disc_log, "extracted %d data sectors from the raw image -> %s (raw .bin kept)" % (n, os.path.basename(iso)))
    elif not complete:
        partialdisc.mark_unread(iso, mapf, size)
    log(disc_log, "image complete, no read errors" if complete else
        "image %.1f%% read — %s not read yet (holes are marked, see .map)" % (prog["pct"], fmt_bytes(prog["unread"])))
    set_status(state="working", note="Fingerprinting the image so later copies can be checked",
               step="Calculating the image's checksum…", pct=None)
    h = archiver.sha256(iso)
    with open(iso + ".sha256", "w") as f: f.write("%s  %s\n" % (h, os.path.basename(iso)))
    archiver.audit_file("imaged" if complete else "imaged-partial", source=disc_id, src_abs="%s (%s)" % (rdev, vol),
                        src_drive=DRIVE_NAME, dest_abs=iso,
                        dest_volume=ARCH_VI.get("volume_name"), dest_volume_uuid=ARCH_VI.get("volume_uuid"),
                        dest_drive=archiver.drive_label(ARCH_VI), sha256=h, size=os.path.getsize(iso),
                        bad_areas=prog["bad_areas"], read_pct=prog["pct"], unread_bytes=prog["unread"], resumed=resumed)
    c.execute("UPDATE discs SET image=?, notes=? WHERE id=?",
              (os.path.relpath(iso, ARCHIVE), None if complete else "%.1f%% read" % prog["pct"], disc_id)); c.commit()

    # mount the IMAGE read-only (outside the archive) and register it as a source
    os.makedirs(mnt, exist_ok=True)
    set_status(state="working", note="Opening the copy read-only", step="Mounting the disc image…", pct=None)
    m = run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mnt, iso])
    if m.returncode != 0:
        ext = extract_damaged(iso, disc_id, disc_log)
        if ext:
            mnt = ext
            m = None
    if m is not None and m.returncode != 0:
        log(disc_log, "could not mount image (%s); image is kept, files can be extracted later" % m.stderr.strip()[:200])
        if not complete:
            c.execute("UPDATE discs SET notes=? WHERE id=?", ("%.1f%% read — the part holding the file list wasn't read yet, "
                      "so no files could be listed. Clean the disc and re-insert it: only the missing parts are read." % prog["pct"], disc_id))
            c.commit()
            return "partial"
        return "review"
    skip, skipf = [], os.path.join(ddir, "incomplete.json")
    if not complete:
        set_status(state="scanning", note="Partly read (%.1f%%) — checking which files were read completely" % prog["pct"],
                   step="Checking every file for parts that weren't read…")
        skip = partialdisc.find_incomplete(mnt)
        got = {r: partialdisc.file_read_pct(os.path.join(mnt, r)) for r in skip}      # how much of each came off the disc
        some = sum(1 for v in got.values() if v >= 1)
        with open(skipf, "w") as f:
            json.dump({"checked": dt.datetime.now().isoformat(timespec="seconds"), "read_pct": prog["pct"],
                       "unread_bytes": prog["unread"], "files": skip, "read": got}, f, indent=1)
        log(disc_log, "%d file%s not complete yet: %d partly read (planned as “… (partly read)” copies), %d not read at all (wait for a re-read)%s" % (
            len(skip), "" if len(skip) == 1 else "s", some, len(skip) - some, (": " + ", ".join(skip[:8]) + (" …" if len(skip) > 8 else "")) if skip else ""))
    elif os.path.exists(skipf):
        os.replace(skipf, skipf[:-5] + ".resolved-%s.json" % dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    log(disc_log, "image mounted read-only at %s; scanning as source %s" % (mnt, disc_id))
    set_status(state="scanning", note="Listing and checking the files on the copy",
               step="Scanning the copied files (the disc itself is no longer needed)…")
    flag = c.execute("SELECT nsfw FROM discs WHERE id=?", (disc_id,)).fetchone()
    s = run([sys.executable, "-I", os.path.join(HERE, "archiver.py"), "scan", disc_id, mnt]
            + (["--nsfw", "*"] if flag and flag["nsfw"] else []))      # partly read files are listed too (the plan names them so)
    out = s.stdout.strip().splitlines()
    log(disc_log, (out or ["scan finished"])[-1])
    s = run([sys.executable, "-I", os.path.join(HERE, "archiver.py"), "plan", disc_id])
    if s.returncode != 0:                 # say so, instead of "plan ready" with nothing in it
        raise RuntimeError("planning the copy failed: %s" % (s.stderr or s.stdout).strip()[-300:])
    log(disc_log, "plan ready for review in the web UI (source %s)" % disc_id)
    if not complete:
        c.execute("UPDATE discs SET notes=? WHERE id=?", (
            "%.1f%% read (%s). %d file%s not complete yet%s. "
            "Clean the disc and re-insert it any time: only the missing parts are read, then the whole files are added." % (
                prog["pct"], why, len(skip), "" if len(skip) == 1 else "s",
                " (%d can be copied now as “partly read”; %d weren't read at all)" % (some, len(skip) - some) if skip else ""), disc_id))
        c.commit()
        return "partial"
    return "review"


def extract_damaged(iso, disc_id, disc_log):
    """macOS won't open an image whose file list runs through an unread part (often the Rock Ridge long-name
    data). Copy its files out with bsdtar instead, without Rock Ridge if need be (the Joliet/plain names are
    used then). Returns the folder the files are in, or None."""
    out = os.path.join(MOUNTS, "_extracted", disc_id)       # outside the archive, like the opened images
    stamp = os.path.join(MOUNTS, "_extracted", ".%s.read" % disc_id)       # how much was read when it was taken out
    try: rescued = str(partialdisc.summary(iso[:-4] + ".map")["rescued"])
    except Exception: rescued = ""
    try: same = rescued and open(stamp).read().strip() == rescued
    except OSError: same = False
    if same and os.path.isdir(out) and any(fs for _, _, fs in os.walk(out)):
        log(disc_log, "macOS couldn't open the image; using the files already taken out of it (%s)" % out)
        return out
    for opts in ([], ["--options", "iso9660:!rockridge"]):
        n = sum(1 for x in run(["bsdtar"] + opts + ["-tf", iso]).stdout.splitlines() if x and not x.endswith("/"))
        if not n: continue
        tmp = out + ".new"
        if os.path.exists(tmp): shutil.rmtree(tmp)        # a take-out that didn't finish
        os.makedirs(tmp)
        set_status(state="working", note="macOS can't open this copy — taking its files out one by one", step="Copying files out of the disc image…", pct=None)
        r = run(["bsdtar"] + opts + ["-xf", iso, "-C", tmp])
        got = sum(len(fs) for _, _, fs in os.walk(tmp))
        if not got: continue
        if os.path.exists(out): shutil.rmtree(out)        # an earlier take-out of the same image (the image itself is kept)
        os.replace(tmp, out)
        with open(stamp, "w") as f: f.write(rescued)
        log(disc_log, "macOS couldn't open the image; took %d of %d files out with bsdtar%s%s" % (
            got, n, " (without the damaged long-name data, so names come from the disc's other file list)" if opts else "",
            " — some stopped at an unread part" if r.returncode else ""))
        return out
    return None


def fmt_bytes(n):
    return "%.2f GB" % (n / 1e9) if n >= 1e9 else "%d MB" % round(n / 1e6)


def find_data_match(c, dev, kind, vol):
    """Is this data disc one we've read (or partly read) before? Same exact size, and the same bytes in its
    first file-system sectors as our image — or, if those weren't readable, the same volume name.
    Returns (row, finished) or (None, False)."""
    info = disk_info(dev)
    bs = info.get("DeviceBlockSize") or 2048
    size = ((info.get("TotalSize") or info.get("Size") or 0) // bs) * bs
    if not size: return None, False
    head = None
    try:
        r = subprocess.run(["dd", "if=" + dev.replace("/dev/disk", "/dev/rdisk"), "bs=%d" % bs, "skip=16", "count=2"],
                           capture_output=True, timeout=60)
        if r.returncode == 0 and len(r.stdout) == 2 * bs: head = r.stdout
    except Exception:
        pass
    rows = c.execute("SELECT * FROM discs WHERE kind=? AND state IN ('error','partial','needs-makemkv','review','done','rejected') "
                     "ORDER BY inserted", (kind,)).fetchall()
    try: names = os.listdir(IMAGES)
    except OSError: names = []
    for row in rows:
        maps = sorted(n for n in names if n.endswith(".map") and (n.startswith(row["id"] + " - ") or n == row["id"] + ".map"))
        if not maps: continue
        mapf = os.path.join(IMAGES, maps[-1])
        if partialdisc.map_size(mapf) != size: continue
        img = mapf[:-4] + (".bin" if bs == 2352 else ".iso")
        same = None
        if head and os.path.exists(img) and partialdisc.is_read(mapf, 16 * bs, 2 * bs):
            with open(img, "rb") as f:
                f.seek(16 * bs); same = f.read(2 * bs) == head
        if same is None:
            same = (row["volume"] or "") == (vol or "") and row["state"] in ("error", "partial", "needs-makemkv")
        if same:
            done = row["state"] == "rejected" or (partialdisc.summary(mapf, size)["unread"] == 0 and row["state"] in ("review", "done"))
            return row, done
    return None, False


def cmd_finish(disc_id):
    """Use what was read from a data disc that was stopped or failed part-way — no disc needed. Works from the
    saved copy and its map; re-inserting the disc later still carries on reading the missing parts."""
    global DRIVE_NAME, ARCH_VI, QUIET_STATUS
    QUIET_STATUS = True
    DRIVE_NAME = "saved disc copy"; ARCH_VI = archiver.volume_info(ARCHIVE)
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row or not (row["kind"] or "").startswith("data"): sys.exit("%s: not a data disc" % disc_id)
    if row["state"] == "working": sys.exit("%s is being read right now" % disc_id)
    maps = sorted(n for n in os.listdir(IMAGES) if n.endswith(".map") and (n.startswith(disc_id + " - ") or n == disc_id + ".map"))
    if not maps: sys.exit("%s: nothing was read from it yet" % disc_id)
    mapf = os.path.join(IMAGES, maps[-1]); iso = mapf[:-4] + ".iso"
    raw = mapf[:-4] + ".bin"
    bs = 2352 if os.path.exists(raw) else 2048
    target = raw if bs == 2352 else iso
    size = partialdisc.map_size(mapf)
    ddir = os.path.join(SYSTEM, "discs", disc_id); os.makedirs(ddir, exist_ok=True)
    disc_log = os.path.join(ddir, "rip.log")
    mnt = os.path.join(MOUNTS, disc_id)
    if os.path.ismount(mnt):
        if run(["hdiutil", "detach", mnt]).returncode != 0: run(["hdiutil", "detach", "-force", mnt])
    log(disc_log, "using what was read so far (from the saved copy, no disc needed)")
    st_before = row["state"]
    c.execute("UPDATE discs SET state='working' WHERE id=?", (disc_id,)); c.commit()
    try:
        result = finish_image(c, disc_id, iso, target, mapf, size, bs, row["volume"] or "", "saved copy", disc_log, ddir, mnt,
                              why="read stopped before the end")
    except Exception as e:
        log(disc_log, "ERROR: %s" % e)
        c.execute("UPDATE discs SET state=?, notes=? WHERE id=?", (st_before, str(e)[:500], disc_id)); c.commit()
        sys.exit(str(e))
    c.execute("UPDATE discs SET state=?, finished=? WHERE id=?", (result, dt.datetime.now().isoformat(timespec="seconds"), disc_id))
    c.commit()
    archiver.audit_file("disc-finished", source=disc_id, kind=row["kind"], result=result, volume=row["volume"],
                        image=os.path.relpath(iso, ARCHIVE), how="from saved copy")
    print("%s: %s" % (disc_id, result))


def eject_disc(dev=None):
    """drutil first; if the drive is still busy, macOS's own eject. Neither can interrupt a drive that is
    retrying a bad spot, so we give each a bounded time and never hang the station on it.
    A disc that's already out (or was swapped for another) is left alone: an eject is never sent late."""
    st = drive_state()
    if not st["media"] or (dev and st["dev"] and st["dev"] != dev): return False
    try:
        if run(["drutil", "eject"], timeout=60).returncode == 0: return True
    except subprocess.TimeoutExpired:
        pass
    if dev and os.path.exists(dev):
        try: return run(["diskutil", "eject", dev], timeout=60).returncode == 0
        except subprocess.TimeoutExpired: pass
    return False


def recheck_known_data(c, row):
    """A data disc that's already fully imaged went back in: don't read it again."""
    disc_id = row["id"]
    ddir = os.path.join(SYSTEM, "discs", disc_id); os.makedirs(ddir, exist_ok=True)
    disc_log = os.path.join(ddir, "rip.log")
    aside = row["state"] == "rejected"
    log(disc_log, ("re-inserted %s, which you set aside — not reading it again (Read it again on Bring in brings it back)" % disc_id) if aside
                  else "re-inserted %s, already fully copied (%s) — not reading it again" % (disc_id, row["image"]))
    archiver.audit_file("disc-inserted", source=disc_id, kind=row["kind"], volume=row["volume"], media="recheck", src_drive=DRIVE_NAME)
    ej = eject_disc()
    set_status(state="idle", disc=None, last=disc_id, last_result="set aside" if aside else "already archived", ejected=ej, pct=None, step=None,
               note="%s %s — nothing to do. %s" % (disc_id, "was set aside earlier" if aside else "is already fully copied",
                                                  "Ejected; insert the next disc." if ej else "Take it out, then insert the next disc."))
    notify_done(disc_id, "already archived", row)
    return disc_id, "already archived"


# ---------------------------------------------------------------- video DVD
def tree_size(path):
    t = 0
    for dp, _, fns in os.walk(path):
        for fn in fns:
            try: t += os.path.getsize(os.path.join(dp, fn))
            except OSError: pass
    return t


def pretty_title(vol):
    t = re.sub(r"[_]+", " ", vol or "").strip()
    return t.title() if t.isupper() else t or "Untitled DVD"


def rip_video(c, disc_id, dev, vol, mps, disc_log):
    """Lossless full-disc backup (VIDEO_TS) + lossless MKV remux of the main feature."""
    mnt = next((m[0] for m in mps if os.path.isdir(os.path.join(m[0], "VIDEO_TS"))), None)
    total = tree_size(os.path.join(mnt, "VIDEO_TS")) if mnt else 0
    rdev = dev.replace("/dev/disk", "/dev/rdisk")
    info = run(["dvdbackup", "-i", rdev, "-I"])
    txt = info.stdout + info.stderr
    with open(os.path.join(os.path.dirname(disc_log), "dvd-info.txt"), "w") as f: f.write(txt)
    m = re.search(r"Title set containing the main feature is (\d+)", txt)
    main_vts = int(m.group(1)) if m else None
    log(disc_log, "DVD info read; main feature in title set %s; %.1f GB on disc" % (main_vts, total / 1e9))

    os.makedirs(IMAGES, exist_ok=True)
    name = archiver.clean(vol or disc_id, 60)
    out = os.path.join(IMAGES, "%s - %s" % (disc_id, name))
    if os.path.exists(out):
        shutil.rmtree(out)   # an earlier failed attempt of ours for this same disc ID
    os.makedirs(out)
    log(disc_log, "mirroring full disc (decrypting) -> %s" % os.path.relpath(out, ARCHIVE))
    p = subprocess.Popen(["dvdbackup", "-i", rdev, "-o", out, "-M", "-n", name, "-r", "b"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    while p.poll() is None:
        if stop or abort_disc:
            stop_reader(p, disc_log, kill_after=20); raise RuntimeError("stopped by user")
        time.sleep(2)
        done = tree_size(out)
        set_status(state="ripping", disc=disc_id, kind="video-dvd", note="Backing up full DVD %.1f / %.1f GB" % (done / 1e9, total / 1e9),
                   pct=round(min(99.0, 100.0 * done / total), 1) if total else None)
    outtxt = p.stdout.read()
    with open(disc_log, "a") as f: f.write(outtxt[-3000:] + "\n")
    vts_dir = os.path.join(out, name, "VIDEO_TS")
    if p.returncode != 0 or not os.path.isdir(vts_dir):
        if "Device not configured" in outtxt or "Can't stat" in outtxt:
            raise RuntimeError("the disc went away while it was being read — another app (DVD Player?) took or ejected it. "
                               "Put it back in: it keeps its ID and is read again")
        raise RuntimeError("dvdbackup failed (exit %s): %s" % (p.returncode, outtxt.strip()[-300:]))
    got = tree_size(vts_dir)
    log(disc_log, "full backup done: %.2f GB%s" % (got / 1e9, "" if not total or got >= total * 0.98 else "  (smaller than disc — some blocks unreadable)"))
    # checksum manifest for the backup
    with open(os.path.join(out, "SHA256SUMS"), "w") as f:
        for fn in sorted(os.listdir(vts_dir)):
            f.write("%s  VIDEO_TS/%s\n" % (archiver.sha256(os.path.join(vts_dir, fn)), fn))

    return package_dvd(c, disc_id, out, name, vol, main_vts, disc_log, "%s (%s)" % (dev, vol))



# ---------------------------------------------------------------- DVD packaging (from the decrypted backup)
def hms(t):
    h, m, sec = [float(x) for x in t.split(":")]
    return h * 3600 + m * 60 + sec


def dvd_structure(root, info_txt):
    """Titles with duration, chapters and title set, from HandBrake's scan + dvdbackup's info."""
    scan = run(["HandBrakeCLI", "--scan", "-t", "0", "-i", root]).stderr
    titles, cur, in_ch = {}, None, False
    for line in scan.splitlines():
        m = re.match(r"^\+ title (\d+):", line)
        if m:
            cur = titles.setdefault(int(m.group(1)), {"chapters": [], "duration": 0}); in_ch = False; continue
        if cur is None: continue
        m = re.match(r"^  \+ duration: (\d+:\d+:\d+)", line)
        if m: cur["duration"] = hms(m.group(1))
        if line.startswith("  + chapters:"): in_ch = True; continue
        if line.startswith("  + ") and not line.startswith("  + chapters"): in_ch = False
        m = re.match(r"^    \+ (\d+): .*duration (\d+:\d+:\d+)", line)
        if m and in_ch: cur["chapters"].append(hms(m.group(2)))
    vts_of, cur_set = {}, None
    for line in (info_txt or "").splitlines():
        m = re.match(r"^\s*Title set (\d+)\s*$", line)
        if m: cur_set = int(m.group(1)); continue
        m = re.match(r"^\s*Title (\d+):\s*$", line)
        if m and cur_set: vts_of[int(m.group(1))] = cur_set
    for t, d in titles.items():
        d["vts"] = vts_of.get(t)
    return titles


def verify_mkv(path, expect=None):
    """Container readable, duration sane, and video decodes cleanly at 10% and 90%."""
    dur = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).stdout.strip()
    dur = float(dur or 0)
    if dur <= 0: return False, "no duration"
    if expect and abs(dur - expect) > max(10, expect * 0.03):
        return False, "duration %.0fs, expected %.0fs" % (dur, expect)
    for pos in (dur * 0.1, dur * 0.9):
        e = run(["ffmpeg", "-v", "error", "-ss", "%.1f" % pos, "-t", "8", "-i", path, "-map", "0:v:0", "-f", "null", "-"])
        # the null muxer complains about timestamps right after a seek; only decoder errors count
        errs = [l for l in e.stderr.splitlines() if l.strip() and "non monotonically increasing dts" not in l
                and not l.startswith("[null @")]
        if e.returncode != 0 or errs:
            return False, "decode error near %.0fs: %s" % (pos, " | ".join(errs)[:120])
    return True, "%.1f min" % (dur / 60)


def remux_vobs(vobs, out, title, disc_id, label):
    vob_total = sum(os.path.getsize(v) for v in vobs)
    ffp = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts", "-analyzeduration", "200M",
                            "-probesize", "200M", "-i", "concat:" + "|".join(vobs), "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?",
                            "-c", "copy", "-metadata", "title=" + title, "-metadata", "comment=Ripped from %s" % disc_id, out],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    while ffp.poll() is None:
        if stop or abort_disc: ffp.terminate(); raise RuntimeError("stopped by user")
        time.sleep(2)
        try:
            set_status(note="%s %.1f / %.1f GB" % (label, os.path.getsize(out) / 1e9, vob_total / 1e9),
                       pct=round(min(99.9, 100.0 * os.path.getsize(out) / vob_total), 1))
        except OSError:
            pass
    err = ffp.stderr.read()
    if ffp.returncode != 0 or not os.path.exists(out):
        raise RuntimeError("ffmpeg remux failed (%s): %s" % (label, err[-300:]))


def add_chapters(mkv, chapters, disc_log):
    """Write DVD chapter marks into the MKV in place (mkvpropedit edits headers only)."""
    if len(chapters) < 2: return False
    lines, t = [], 0.0
    for i, d in enumerate(chapters, 1):
        lines += ["CHAPTER%02d=%02d:%02d:%06.3f" % (i, t // 3600, (t % 3600) // 60, t % 60), "CHAPTER%02dNAME=Chapter %d" % (i, i)]
        t += d
    cf = mkv + ".chapters.txt"
    with open(cf, "w") as f: f.write("\n".join(lines) + "\n")
    p = run(["mkvpropedit", mkv, "--chapters", cf])
    os.remove(cf)
    if p.returncode != 0:
        log(disc_log, "  could not add chapters: %s" % (p.stdout + p.stderr).strip()[:200]); return False
    return True


def package_dvd(c, disc_id, out, name, vol, main_vts, disc_log, src_label):
    """From the decrypted VIDEO_TS backup: main feature MKV with chapters + one MKV per extra.
    For NSFW discs (and only those), the backup is deleted once every MKV verifies."""
    vts_dir = os.path.join(out, name, "VIDEO_TS")
    sets = {}
    for fn in os.listdir(vts_dir):
        mm = re.match(r"VTS_(\d\d)_([1-9])\.VOB$", fn, re.I)
        if mm: sets.setdefault(int(mm.group(1)), []).append(fn)
    if not sets:
        raise RuntimeError("no video title sets found in backup")
    size_of = lambda k: sum(os.path.getsize(os.path.join(vts_dir, f)) for f in sets[k])
    if main_vts not in sets:
        main_vts = max(sets, key=size_of)
    info_path = os.path.join(SYSTEM, "discs", disc_id, "dvd-info.txt")
    titles = dvd_structure(os.path.join(out, name), open(info_path).read() if os.path.exists(info_path) else "")
    row = c.execute("SELECT label, nsfw FROM discs WHERE id=?", (disc_id,)).fetchone()
    title = archiver.clean(row["label"] or pretty_title(vol), 100)
    top = "%s/%s/DVD" % (ruleset.folder("nsfw"), ruleset.folder("videos")) if row["nsfw"] else ruleset.folder("movies")
    existing = c.execute("SELECT dest FROM discs WHERE id=?", (disc_id,)).fetchone()["dest"]
    dest_rel = existing or "%s/%s" % (top, title)
    if not existing and os.path.exists(os.path.join(ARCHIVE, dest_rel)): dest_rel += " [%s]" % disc_id
    dest_dir = os.path.join(ARCHIVE, dest_rel); os.makedirs(dest_dir, exist_ok=True)
    made = []   # (path, expected_duration)

    # main feature
    mkv = os.path.join(dest_dir, title + ".mkv")
    main_titles = [t for t in titles.values() if t.get("vts") == main_vts] or list(titles.values())
    main_t = max(main_titles, key=lambda t: t["duration"]) if main_titles else {"chapters": [], "duration": None}
    if not os.path.exists(mkv):
        vobs = [os.path.join(vts_dir, f) for f in sorted(sets[main_vts])]
        set_status(state="ripping", note="Packaging main feature as MKV", pct=0)
        log(disc_log, "remuxing main feature (title set %d, %d VOBs) -> %s" % (main_vts, len(vobs), os.path.relpath(mkv, ARCHIVE)))
        remux_vobs(vobs, mkv, title, disc_id, "Main feature MKV")
    else:
        log(disc_log, "main feature MKV already exists: %s" % os.path.relpath(mkv, ARCHIVE))
    mdur = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", mkv]).stdout.strip() or 0)
    if main_t["chapters"] and abs(sum(main_t["chapters"]) - mdur) <= max(15, mdur * 0.03):
        if add_chapters(mkv, main_t["chapters"], disc_log):
            log(disc_log, "  added %d chapters" % len(main_t["chapters"]))
    elif main_t["chapters"]:
        log(disc_log, "  chapters skipped: chapter total %.0fs does not match MKV %.0fs" % (sum(main_t["chapters"]), mdur))
    made.append((mkv, None))

    # extras: every other title set with at least a minute of video
    n = 0
    for vts in sorted(sets):
        if vts == main_vts: continue
        tdur = max([t["duration"] for t in titles.values() if t.get("vts") == vts] or [0])
        if tdur and tdur < 60:
            log(disc_log, "  title set %d skipped (%.0fs — menu/logo)" % (vts, tdur)); continue
        if not tdur and size_of(vts) < 20e6:
            log(disc_log, "  title set %d skipped (tiny)" % vts); continue
        n += 1
        ex_dir = os.path.join(dest_dir, "extras"); os.makedirs(ex_dir, exist_ok=True)
        ex = os.path.join(ex_dir, "%s - Extra %02d.mkv" % (title, n))
        if os.path.exists(ex):
            made.append((ex, tdur or None)); continue
        log(disc_log, "remuxing extra %d (title set %d, %.1f min) -> %s" % (n, vts, tdur / 60, os.path.relpath(ex, ARCHIVE)))
        remux_vobs([os.path.join(vts_dir, f) for f in sorted(sets[vts])], ex, "%s - Extra %02d" % (title, n), disc_id, "Extra %d MKV" % n)
        ex_t = [t for t in titles.values() if t.get("vts") == vts]
        if ex_t and len(ex_t[0]["chapters"]) > 1: add_chapters(ex, max(ex_t, key=lambda t: t["duration"])["chapters"], disc_log)
        made.append((ex, tdur or None))

    # verify everything, record, audit
    all_ok = True
    c.execute("DELETE FROM ripped WHERE disc_id=? AND dest LIKE ?", (disc_id, dest_rel + "/%")); c.commit()
    for path, expect in made:
        ok, why = verify_mkv(path, expect)
        log(disc_log, "  verify %s: %s" % (os.path.relpath(path, ARCHIVE), "OK, " + why if ok else "FAILED — " + why))
        all_ok &= ok
        h = archiver.sha256(path)
        c.execute("INSERT OR REPLACE INTO ripped(sha256, dest, disc_id, added) VALUES(?,?,?,?)",
                  (h, os.path.relpath(path, ARCHIVE), disc_id, dt.datetime.now().isoformat()))
        c.commit()   # never hold the write lock across hashing/verifying the next file
        archiver.audit_file("ripped", source=disc_id, src_abs=src_label, src_drive=DRIVE_NAME, dest_abs=path,
                            dest_volume=ARCH_VI.get("volume_name"), dest_volume_uuid=ARCH_VI.get("volume_uuid"),
                            dest_drive=archiver.drive_label(ARCH_VI), sha256=h, size=os.path.getsize(path), verified=ok)
    image_rel = os.path.relpath(out, ARCHIVE)
    c.execute("UPDATE discs SET dest=?, image=? WHERE id=?", (dest_rel, image_rel, disc_id)); c.commit()

    # NSFW discs only: drop the full backup once every MKV verified (movies keep theirs)
    if row["nsfw"] and settings().get("delete_image_nsfw", True):
        if all_ok:
            size = tree_size(out)
            for attempt in range(5):      # our own backup folder inside _Disc Images
                try: shutil.rmtree(out); break
                except OSError:            # an open Finder window can drop .DS_Store mid-delete
                    if attempt == 4: raise
                    time.sleep(1)
            log(disc_log, "NSFW disc: all MKVs verified, deleted disc backup (%.2f GB): %s" % (size / 1e9, image_rel))
            archiver.audit_file("image-deleted", source=disc_id, dest_abs=os.path.join(ARCHIVE, image_rel), size=size,
                                reason="NSFW disc; main feature + %d extras verified" % n)
            c.execute("UPDATE discs SET image=NULL, notes=? WHERE id=?",
                      ("disc backup deleted after verify (NSFW policy); %d extras kept" % n, disc_id))
            c.commit()
        else:
            log(disc_log, "NSFW disc: an MKV failed verification — disc backup KEPT")
    return "done" if all_ok else "review"


def cmd_repackage(disc_id):
    """Rebuild MKVs (chapters, extras) from an existing disc backup, e.g. for discs ripped before this existed."""
    global DRIVE_NAME, ARCH_VI
    DRIVE_NAME = "disc backup"; ARCH_VI = archiver.volume_info(ARCHIVE)
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row or not row["image"]: sys.exit("%s: no disc backup recorded" % disc_id)
    out = os.path.join(ARCHIVE, row["image"])
    name = next(d for d in os.listdir(out) if os.path.isdir(os.path.join(out, d, "VIDEO_TS")))
    info = open(os.path.join(SYSTEM, "discs", disc_id, "dvd-info.txt")).read()
    m = re.search(r"Title set containing the main feature is (\d+)", info)
    disc_log = os.path.join(SYSTEM, "discs", disc_id, "rip.log")
    log(disc_log, "repackaging from disc backup (chapters + extras)")
    result = package_dvd(c, disc_id, out, name, row["volume"], int(m.group(1)) if m else None, disc_log, "disc backup " + row["image"])
    c.execute("UPDATE discs SET state=? WHERE id=?", (result, disc_id)); c.commit()
    print("result:", result)

def acoustid_for_disc(disc_id, flacs, tocstr, disc_log, live=False):
    """AcoustID fallback. flacs = {track n: path}. Returns a `rel` dict (exact=False, please verify) or None.
    Candidates go to discs/<ID>/online.json so the Name dialog offers them either way. Reads files only."""
    import fingerprint
    key = fingerprint.api_key()
    if not key:
        log(disc_log, "AcoustID: skipped - no key yet (Disc station > Look-up services)"); return None
    if live and settings().get("acoustid_auto") is False:
        log(disc_log, "AcoustID: automatic fingerprinting is off"); return None
    ddir = os.path.join(SYSTEM, "discs", disc_id)
    log(disc_log, "Not found by disc ID - fingerprinting a few tracks with AcoustID...")
    def prog(i, k, n):
        if live: set_status(note="Not found by disc ID - listening to track %d (%d of %d) with AcoustID..." % (n, i + 1, k))
    try:
        best, cands, info = onlinelookup.acoustid_identify(flacs, tocstr, key, progress=prog)
    except Exception as e:
        log(disc_log, "AcoustID failed: %s" % e); return None
    with open(os.path.join(ddir, "acoustid.json"), "w") as f:
        json.dump({"info": info, "candidates": cands}, f, indent=1)
    if cands:                                                 # merge with look-alikes already offered, best first
        prev = []
        try: prev = [x for x in json.load(open(os.path.join(ddir, "online.json"))) if x.get("via") == "look-alike"]
        except Exception: pass
        seen, merged = set(), []
        for x in sorted(cands + prev, key=lambda x: x.get("score", 999)):
            k = (x.get("source"), str(x.get("id")))
            if k not in seen: seen.add(k); merged.append(x)
        with open(os.path.join(ddir, "online.json"), "w") as f: json.dump(merged[:10], f, indent=1)
    if info.get("error"):
        log(disc_log, "AcoustID: %s" % info["error"]); return None
    heard = ["%d: %s - %s" % (h["n"], h["artist"], h["title"]) for h in info["heard"] if h.get("title")]
    log(disc_log, "AcoustID heard %s" % ("; ".join(heard) if heard else "nothing it knows (%d tracks sampled)" % info["sampled"]))
    if not best:
        if cands or os.path.exists(os.path.join(ddir, "online.json")):
            log(disc_log, "Not identified; saved under _Unidentified/%s — pick from the list in Name this disc, or type it from the sleeve" % disc_id)
        if cands:
            log(disc_log, "AcoustID: no release with matching track lengths (closest %s - %s, %.1fs off) - offered in Name this disc" %
                (cands[0]["artist"], cands[0]["title"], cands[0]["score"]))
        return None
    log(disc_log, "AcoustID + %s: %s - %s (%s), tracks %.1fs off on average  [please verify]" %
        (best["source"], best["artist"], best["title"], best.get("date") or "?", best["score"]))
    return {"mbid": best.get("mbid"), "title": best["title"], "artist": best["artist"] or "Unknown Artist",
            "date": best.get("date") or "", "disc": best.get("disc", 1) if best.get("mbid") else 1,
            "discs": best.get("discs", 1) if best.get("mbid") else 1,
            "tracks": best["tracks"], "exact": False, "source": "acoustid+" + best["source"]}


def cmd_fingerprint(disc_id):
    """Fingerprint an already-ripped disc (read-only) and offer the matches in Name this disc. Prints JSON."""
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row or not row["toc"]: sys.exit("%s: no TOC recorded" % disc_id)
    if row["state"] == "working": sys.exit("%s is still being ripped" % disc_id)
    folder = os.path.join(ARCHIVE, row["dest"] or "")
    if not row["dest"] or not os.path.isdir(folder): sys.exit("%s: no ripped folder" % disc_id)
    flacs = {}
    for f in os.listdir(folder):
        m = re.match(r"^(\d\d) - .*\.flac$", f)
        if m: flacs[int(m.group(1))] = os.path.join(folder, f)
    disc_log = os.path.join(SYSTEM, "discs", disc_id, "rip.log")
    rel = acoustid_for_disc(disc_id, flacs, row["toc"], disc_log)
    print(json.dumps({"disc": disc_id, "match": rel and {"artist": rel["artist"], "album": rel["title"], "date": rel["date"],
                                                          "source": rel["source"]},
                      "state": onlinelookup.acoustid_last.get("state"), "error": onlinelookup.acoustid_last.get("error"),
                      "candidates": len(json.load(open(os.path.join(SYSTEM, "discs", disc_id, "acoustid.json")))["candidates"])
                      if os.path.exists(os.path.join(SYSTEM, "discs", disc_id, "acoustid.json")) else 0}))


def cmd_name(disc_id, artist, album, year=None, conductor=None):
    """Name an unidentified (or wrongly identified) CD rip: tag every track, move the folder to
    Music/CD/<Artist>/<Year - >Album, update discs.db and the audit log. Audio is checked unchanged."""
    global ARCH_VI
    ARCH_VI = archiver.volume_info(ARCHIVE)
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row: sys.exit("%s: unknown disc" % disc_id)
    if row["state"] == "working": sys.exit("%s is still being ripped — try again when it finishes" % disc_id)
    if not row["dest"] or not os.path.isdir(os.path.join(ARCHIVE, row["dest"])): sys.exit("%s: no ripped folder" % disc_id)
    old_rel = row["dest"]; old = os.path.join(ARCHIVE, old_rel)
    import ruleset
    new_rel = "%s/%s/%s" % (ruleset.folder("cd"), archiver.clean(artist), ruleset.album_folder(album, year, "", artist))
    new = os.path.join(ARCHIVE, new_rel)
    if os.path.normpath(new) != os.path.normpath(old) and os.path.exists(new):
        sys.exit("target already exists: %s" % new_rel)
    flacs = sorted(f for f in os.listdir(old) if f.endswith(".flac"))
    disc_log = os.path.join(SYSTEM, "discs", disc_id, "rip.log")
    for f in flacs:
        path = os.path.join(old, f)
        md5 = run(["metaflac", "--show-md5sum", path]).stdout.strip()
        args = ["metaflac", "--remove-tag=ARTIST", "--remove-tag=ALBUMARTIST", "--remove-tag=ALBUM",
                "--set-tag=ARTIST=" + artist, "--set-tag=ALBUMARTIST=" + artist, "--set-tag=ALBUM=" + album,
                "--remove-tag=MUSICBRAINZ_ALBUMID"]          # a wrong (fuzzy) MusicBrainz match must not linger
        if year: args += ["--remove-tag=DATE", "--set-tag=DATE=" + year]
        if conductor: args += ["--remove-tag=CONDUCTOR", "--set-tag=CONDUCTOR=" + conductor]
        p = run(args + [path])
        if p.returncode != 0: sys.exit("tagging failed on %s: %s" % (f, p.stderr.strip()))
        if run(["metaflac", "--show-md5sum", path]).stdout.strip() != md5 or \
                run(["flac", "-t", "--silent", path]).returncode != 0:
            sys.exit("audio check failed after tagging %s — stopped" % f)
    if os.path.normpath(new) != os.path.normpath(old):
        os.makedirs(os.path.dirname(new), exist_ok=True)
        os.rename(old, new)                                   # archive-internal move of our own rip
        parent = os.path.dirname(old)
        if os.path.isdir(parent) and not [x for x in os.listdir(parent) if x != ".DS_Store"]:
            shutil.rmtree(parent)                             # empty _Unidentified folder we made
    c.execute("DELETE FROM ripped WHERE disc_id=? AND dest LIKE ?", (disc_id, old_rel + "/%"))
    for f in flacs:
        final = os.path.join(new, f); h = archiver.sha256(final)
        c.execute("INSERT OR REPLACE INTO ripped(sha256, dest, disc_id, added) VALUES(?,?,?,?)",
                  (h, os.path.join(new_rel, f), disc_id, dt.datetime.now().isoformat()))
        archiver.audit_file("named", source=disc_id, src_abs=os.path.join(old, f), dest_abs=final,
                            dest_volume=ARCH_VI.get("volume_name"), dest_volume_uuid=ARCH_VI.get("volume_uuid"),
                            dest_drive=archiver.drive_label(ARCH_VI), sha256=h, size=os.path.getsize(final),
                            tags={"artist": artist, "album": album, "year": year, "conductor": conductor})
    c.execute("UPDATE discs SET mb_release=NULL, artist=?, album=?, year=?, dest=?, label=?, state=CASE WHEN state='review' THEN 'done' ELSE state END "
              "WHERE id=?", (artist, album, year, new_rel, "%s - %s" % (artist, album), disc_id))
    c.commit()
    log(disc_log, "named by owner: %s — %s%s -> %s" % (artist, album, " (cond. %s)" % conductor if conductor else "", new_rel))
    print("named %d tracks -> %s" % (len(flacs), new_rel))
    cmd_lookup(disc_id, artist, album, apply=True)


def cmd_lookup(disc_id, artist, album, apply=False):
    """Search Deezer + iTunes for a named disc. A release whose track lengths match the disc (mean < 5 s off)
    gives the track titles and the largest cover; with apply=True they are written via cmd_tracks.
    Candidates are saved to _system/discs/<ID>/online.json either way."""
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row or not row["toc"]: print("%s: no TOC recorded, can't match online" % disc_id); return None
    ddir = os.path.join(SYSTEM, "discs", disc_id); disc_log = os.path.join(ddir, "rip.log")
    cands = onlinelookup.search(artist, album, row["toc"])
    with open(os.path.join(ddir, "online.json"), "w") as f: json.dump(cands, f, indent=1)
    good = [x for x in cands if x["score"] < 5]
    if not good:
        print("online: no release with matching track lengths (%d candidates checked)" % len(cands))
        log(disc_log, "online look-up: no matching release on Deezer/iTunes")
        return None
    best = good[0]
    spec = {"album_tags": {k: v for k, v in (("GENRE", best.get("genre")), ("BARCODE", best.get("upc")),
                                                 ("LABEL", best.get("label"))) if v},
            "tracks": {str(t["n"]): {"title": t["title"]} for t in best["tracks"]}}
    spath = os.path.join(ddir, "tracks-online.json")
    with open(spath, "w") as f: json.dump(spec, f, indent=1)
    cpath = os.path.join(ddir, "cover-online.jpg")
    got = onlinelookup.fetch_cover(good, cpath)
    msg = "online: %s — %s on %s (tracks %.1fs off on average)%s" % (best["artist"], best["title"], best["source"],
          best["score"], "; cover %dpx from %s" % (got[2], got[0]) if got else "; no cover")
    print(msg); log(disc_log, msg)
    if apply:
        cmd_tracks(disc_id, spath, cpath if got else None)
    return best


def cmd_tracks(disc_id, spec_path, cover=None):
    """Apply a track list from the sleeve to a rip: {"album_tags": {TAG: value}, "tracks": {"1": {"title":
    ..., "composer": ..., other TAG: value}}}. Sets tags, embeds the cover, renames to 'NN - Title.flac'.
    Audio is checked unchanged (STREAMINFO md5 + flac -t) for every file."""
    global ARCH_VI
    ARCH_VI = archiver.volume_info(ARCHIVE)
    spec = json.load(open(spec_path))
    c = db()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    if not row or row["state"] == "working" or not row["dest"]: sys.exit("%s: not ripped yet" % disc_id)
    rel = row["dest"]; folder = os.path.join(ARCHIVE, rel)
    disc_log = os.path.join(SYSTEM, "discs", disc_id, "rip.log")
    if cover:
        shutil.copy2(cover, os.path.join(folder, "cover.jpg"))
    done = []
    for f in sorted(x for x in os.listdir(folder) if re.match(r"\d\d - .*\.flac$", x)):
        n = int(f[:2]); t = spec["tracks"].get(str(n))
        path = os.path.join(folder, f)
        md5 = run(["metaflac", "--show-md5sum", path]).stdout.strip()
        tags = dict(spec.get("album_tags", {}))
        if t:
            tags.update({k.upper(): v for k, v in t.items()})
        if cover:     # metaflac won't mix this "major" operation with tag edits: separate call
            p = run(["metaflac", "--remove", "--block-type=PICTURE", path])
            if p.returncode != 0: sys.exit("removing old picture failed on %s: %s" % (f, p.stderr.strip()[:200]))
        args = ["metaflac"]
        for k, v in tags.items():          # an empty value removes the tag (loose songs: no album)
            args += ["--remove-tag=" + k] + (["--set-tag=%s=%s" % (k, v)] if str(v) != "" else [])
        if cover:
            args.append("--import-picture-from=3||Front cover||%s" % os.path.join(folder, "cover.jpg"))
        p = run(args + [path])
        if p.returncode != 0: sys.exit("tagging failed on %s: %s" % (f, p.stderr.strip()[:200]))
        got = run(["metaflac", "--export-tags-to=-", path]).stdout
        if t and "TITLE=%s" % tags["TITLE"] not in got: sys.exit("tags did not stick on %s" % f)
        if run(["metaflac", "--show-md5sum", path]).stdout.strip() != md5 or \
                run(["flac", "-t", "--silent", path]).returncode != 0:
            sys.exit("audio check failed after tagging %s — stopped" % f)
        name = "%02d - %s.flac" % (n, archiver.clean(tags.get("TITLE") or "Track %02d" % n, 120)) if t else f
        if name != f:
            dst = os.path.join(folder, name)
            if os.path.exists(dst) and not os.path.samefile(dst, path): sys.exit("would overwrite %s" % name)
            if os.path.exists(dst):          # only the capitals change: the drive ignores case, so go through a temp name
                tmp = os.path.join(folder, ".rename-%02d.flac" % n); os.rename(path, tmp); os.rename(tmp, dst)
            else:
                os.rename(path, dst)       # rename within our own album folder
        done.append((f, name))
    c.execute("DELETE FROM ripped WHERE disc_id=? AND dest LIKE ?", (disc_id, rel + "/%"))
    for old, name in done:
        final = os.path.join(folder, name); h = archiver.sha256(final)
        c.execute("INSERT OR REPLACE INTO ripped(sha256, dest, disc_id, added) VALUES(?,?,?,?)",
                  (h, os.path.join(rel, name), disc_id, dt.datetime.now().isoformat()))
        archiver.audit_file("track-tagged", source=disc_id, src_abs=os.path.join(folder, old), dest_abs=final,
                            dest_volume=ARCH_VI.get("volume_name"), dest_volume_uuid=ARCH_VI.get("volume_uuid"),
                            dest_drive=archiver.drive_label(ARCH_VI), sha256=h, size=os.path.getsize(final))
    c.commit()
    log(disc_log, "track list applied from sleeve (%d files%s)" % (len(done), ", cover embedded" if cover else ""))
    for old, name in done: print("  %s" % name)


# ---------------------------------------------------------------- main loop
def process(c, st):
    dev, media = st["dev"], st["media"]
    set_status(state="identifying", disc=None, track=None, tracks=None, pct=None, step=None, note="Reading the disc to see what it is…")
    kind, mps, vol = classify(dev, media)
    set_status(state="identifying", kind=kind, note="%s — checking whether it's a disc we've seen before…" % {"audio-cd": "Audio CD", "video-dvd": "Video DVD"}.get(kind, kind))
    # a re-inserted disc that failed before keeps its ID. Audio CDs are all called "Audio CD",
    # so they are matched by MusicBrainz disc ID (from the TOC); other discs by volume name.
    prev = None
    if kind == "video-dvd" and quit_dvd_apps_if_autolaunched():
        time.sleep(3)                                       # a player opened for this disc: closed it so we can read
    if kind == "audio-cd":
        if quit_music_if_autolaunched(): time.sleep(2)    # Music grabbed the drive on insert
        t = cd_toc(dev)
        if t:
            did0 = toc_ids(t)[0]
            done = c.execute("SELECT id FROM discs WHERE mb_discid=? AND state IN ('done','review') AND dest IS NOT NULL "
                             "ORDER BY inserted LIMIT 1", (did0,)).fetchone()
            if done:              # already archived: never read it again, just re-check its name
                return recheck_known(c, done["id"], did0, toc_ids(t)[1])
            prev = c.execute("SELECT id FROM discs WHERE mb_discid=? AND state IN ('error','needs-makemkv','partial') "
                             "ORDER BY inserted LIMIT 1", (did0,)).fetchone()
            if not prev:   # last audio CD failed before its TOC could be read: assume it's this one again
                prev = c.execute("SELECT id FROM discs WHERE kind='audio-cd' AND state='error' AND mb_discid IS NULL "
                                 "AND id=(SELECT id FROM discs WHERE state!='void' ORDER BY inserted DESC LIMIT 1)").fetchone()
        elif stop:
            return None, "stopped"
        else:              # no track list: don't give it a number or eject it; the drive (or Music) was busy
            why = LAST_TOC_ERR
            print("could not read the track list of the CD in the drive: %s" % why, flush=True)
            set_status(state="idle", disc=None, kind=None, pct=None, step=None, last=None, last_result="no-toc", ejected=False,
                       note="Couldn't read this CD's track list — the drive%s didn't answer. Nothing was copied and no "
                            "number was used. Take it out and put it back in to try again (clean it if it keeps happening)."
                            % (" (or another app holding it)" if "busy" in why.lower() else ""))
            return None, "no-toc"
    if kind.startswith("data") and not prev:
        set_status(step="Checking whether this disc was read before…")
        row, finished = find_data_match(c, dev, kind, vol)
        if row and finished:
            return recheck_known_data(c, row)
        prev = row
    if kind == "video-dvd" and vol and vol.lower() not in ("untitled", "dvd_video", "dvd", "new volume"):
        seen = c.execute("SELECT * FROM discs WHERE volume=? AND kind=? AND state IN ('done','review','rejected') ORDER BY inserted LIMIT 1",
                         (vol, kind)).fetchone()
        if seen: return recheck_known_data(c, seen)       # already backed up (or set aside): don't read it again
    if not prev and kind != "audio-cd" and vol and vol.lower() not in ("untitled", "cdrom", "cd_rom", "dvd_video", "dvd", "new volume", "audio cd"):
        prev = c.execute("SELECT id FROM discs WHERE volume=? AND kind=? AND state IN ('needs-makemkv','error','partial') "
                         "ORDER BY inserted LIMIT 1", (vol, kind)).fetchone()
    disc_id = prev["id"] if prev else next_id(c, kind)
    ddir = os.path.join(SYSTEM, "discs", disc_id); os.makedirs(ddir, exist_ok=True)
    disc_log = os.path.join(ddir, "rip.log")
    if prev:
        c.execute("UPDATE discs SET state='working', notes=NULL WHERE id=?", (disc_id,))
    else:
        c.execute("INSERT INTO discs(id, kind, inserted, state, volume, log, nsfw) VALUES(?,?,?,?,?,?,?)",
                  (disc_id, kind, dt.datetime.now().isoformat(timespec="seconds"), "working", vol, disc_log,
                   1 if settings().get("nsfw_next") else 0))
    c.commit()
    if prev:
        log(disc_log, "re-inserted known disc %s — retrying" % disc_id)
        set_status(state="working", disc=disc_id, kind=kind, pct=0, volume=vol, step=None,
                   note="Recognised %s from an earlier attempt — continuing where it left off" % disc_id)
    log(disc_log, "disc inserted: %s, type %s, volume %r, media %s" % (disc_id, kind, vol, media))
    archiver.audit_file("disc-inserted", source=disc_id, kind=kind, volume=vol, media=media, src_drive=DRIVE_NAME)
    if not prev:
        set_status(state="working", disc=disc_id, kind=kind, pct=0, volume=vol, step=None, note="New disc %s — starting" % disc_id)
    try:
        if kind == "audio-cd":
            result = rip_audio(c, disc_id, dev, disc_log)
        elif kind.startswith("data"):
            result = image_data(c, disc_id, dev, vol, disc_log)
        elif kind == "video-dvd":
            result = rip_video(c, disc_id, dev, vol, mps, disc_log)
        else:
            log(disc_log, "%s: catalogued only. Blu-ray ripping needs MakeMKV (not installed yet)." % kind)
            result = "needs-makemkv"
    except Exception as e:
        if stop or abort_disc:
            return stopped_mid_disc(c, disc_id, kind, vol, bool(prev), disc_log, eject_dev=dev if abort_disc and not stop else None)
        log(disc_log, "ERROR: %s" % e)
        result = "error"
        c.execute("UPDATE discs SET notes=? WHERE id=?", (str(e)[:500], disc_id))
    c.execute("UPDATE discs SET state=?, finished=? WHERE id=?", (result, dt.datetime.now().isoformat(timespec="seconds"), disc_id))
    c.commit()
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    archiver.audit_file("disc-failed" if result == "error" else "disc-finished", source=disc_id, kind=kind, result=result,
                        volume=vol, dest=row["dest"], image=row["image"], artist=row["artist"], album=row["album"],
                        error=row["notes"] if result == "error" else None)
    ej = eject_disc(dev)
    set_status(state="idle", disc=None, last=disc_id, last_result=result, ejected=ej, pct=None, step=None,
               note="%s finished: %s. Write %s on the sleeve, then insert the next disc." % (disc_id, result, disc_id))
    notify_done(disc_id, result, row)
    return disc_id, result


def _read_something(c, disc_id, kind):
    """Did this disc give us anything yet (tracks, a disc-image map, a DVD backup)?"""
    row = c.execute("SELECT dest FROM discs WHERE id=?", (disc_id,)).fetchone()
    if kind == "audio-cd":
        for d in (os.path.join(SYSTEM, "staging", disc_id), os.path.join(ARCHIVE, row["dest"]) if row and row["dest"] else None):
            if d and os.path.isdir(d) and any(f.endswith(".flac") for f in os.listdir(d)): return True
        return False
    names = os.listdir(IMAGES) if os.path.isdir(IMAGES) else []
    if kind == "video-dvd":
        return any(n.startswith(disc_id + " - ") and os.path.isdir(os.path.join(IMAGES, n)) and tree_size(os.path.join(IMAGES, n)) for n in names)
    return any(n.endswith(".map") and (n.startswith(disc_id + " - ") or n == disc_id + ".map") for n in names)


def stopped_mid_disc(c, disc_id, kind, vol, known, disc_log, eject_dev=None):
    """The station was turned off while a disc was being read. That's not a failure and the disc stays in the drive:
    what was read is kept and the read carries on when the station starts again (or the disc is re-inserted).
    A disc it had only just started on, with nothing read yet, gives its new number back (marked void, not deleted)."""
    read = _read_something(c, disc_id, kind)
    now = dt.datetime.now().isoformat(timespec="seconds")
    by_you = eject_dev is not None
    ej = eject_disc(eject_dev) if by_you else False
    if not read and not known:
        c.execute("UPDATE discs SET state='void', notes=?, finished=? WHERE id=?",
                  ("Stopped before this disc was read — number not used", now, disc_id))
        log(disc_log, "%s before the disc was read — %s not used" % ("stopped by you" if by_you else "station stopped", disc_id))
        result, note = "void", ("Stopped before the disc was read — nothing copied." if by_you
                                else "Stopped before the disc was read — nothing copied. It's read when the station starts again.")
    else:
        c.execute("UPDATE discs SET state='partial', notes=?, finished=? WHERE id=?",
                  (("Stopped part-way by you. What was read is kept; put the disc back in to read the rest." if by_you else
                    "Stopped part-way (the station was turned off). What was read is kept; start the station or re-insert "
                    "the disc to read the rest."), now, disc_id))
        log(disc_log, "stopped by you — keeping what was read; put it back in to read the rest" if by_you else
                      "station stopped — keeping what was read; the rest is read next time (disc left in the drive)")
        result, note = "partial", ("%s stopped part-way — what was read is kept. Put it back in later to read the rest." % disc_id if by_you
                                   else "%s stopped part-way — what was read is kept. It carries on when the station starts again." % disc_id)
    c.commit()
    archiver.audit_file("disc-stopped", source=disc_id, kind=kind, result=result, volume=vol, by="you (Stop & eject)" if by_you else "station stopped")
    st = dict(disc=None, last=disc_id if result != "void" else None, last_result=result, ejected=ej, pct=None, step=None, note=note)
    if by_you: st["state"] = "idle"        # Stop & eject: the station carries on with the next disc
    set_status(**st)
    return disc_id, result


def notify_done(disc_id, result, row):
    """A macOS notification, so you hear about a finished disc even with the page closed. Off in settings."""
    if settings().get("notify", True) is False: return
    try:
        nsfw = bool(row["nsfw"])
        what = "" if nsfw else " — ".join(x for x in (row["artist"], row["album"]) if x)
        msg = {"done": "Done", "review": "Done — check it", "partial": "Partly read — re-insert later for the rest",
               "error": "Couldn't be read — see its notes", "needs-makemkv": "Catalogued only (needs MakeMKV)",
               "already archived": "Already copied — nothing to do", "rechecked": "Already copied — name checked",
               "renamed": "Already copied — renamed"}.get(result, result)
        seen = result in ("already archived", "rechecked", "renamed")
        body = "%s%s. %s" % (msg, (": " + what) if what else "",
                             "Insert the next disc." if seen else "Write %s on the sleeve; insert the next disc." % disc_id)
        esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(["osascript", "-e", 'display notification "%s" with title "Arkstead · %s" sound name "%s"'
                        % (esc(body), esc(disc_id), "Glass" if result != "error" else "Basso")], capture_output=True, timeout=10)
    except Exception:
        pass


def recheck_known(c, disc_id, did, tocstr):
    """A disc that's already archived went back in. Don't rip it again: re-identify it with the most accurate
    method available (exact disc ID: MusicBrainz, GnuDB; then AcoustID confirmed by track lengths) and, if that
    gives a different name, rename + move its folder inside the archive (audio checked unchanged). Look-alikes
    are only offered in Name this disc. A name you typed yourself is only replaced by an exact disc-ID match."""
    row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
    ddir = os.path.join(SYSTEM, "discs", disc_id); disc_log = os.path.join(ddir, "rip.log")
    cur = " - ".join(x for x in (row["artist"], row["album"]) if x) or row["dest"]
    set_status(state="identifying", disc=disc_id, kind="audio-cd", pct=None, track=None, tracks=None, step=None,
               note="%s is already archived (%s) — re-checking its name instead of reading it again" % (disc_id, cur))
    log(disc_log, "re-inserted %s, already archived as %s — not reading it again; re-checking the name" % (disc_id, cur))
    archiver.audit_file("disc-inserted", source=disc_id, kind="audio-cd", volume="Audio CD", media="recheck", src_drive=DRIVE_NAME)
    owner_named = False
    try: owner_named = "named by owner" in open(disc_log).read()
    except OSError: pass
    rel, how = None, None
    try:
        lp = onlinelookup.lookup_prefs()     # same look-up order as a first read
        def ask(sid):
            if sid == "musicbrainz" and "musicbrainz" not in lp["off"]:
                cands, err = mb_lookup(did, tocstr)
                if err: log(disc_log, err)
                if cands and cands[0]["exact"]: return cands[0], "MusicBrainz disc ID"
            if sid == "gnudb" and "gnudb" not in lp["off"] and settings().get("gnudb_email"):
                g = onlinelookup.gnudb(tocstr, settings()["gnudb_email"])
                if g and len(g[0]["tracks"]) == len(onlinelookup.toc_lengths(tocstr)):
                    g = g[0]; return {"mbid": None, "title": g["title"], "artist": g["artist"], "date": g["date"],
                                      "tracks": g["tracks"], "exact": True}, "GnuDB disc ID"
                if onlinelookup.gnudb_last["state"] == "not-registered":
                    log(disc_log, "GnuDB knows this disc but the app isn't registered yet")
            return None, None
        for sid in lp["disc"]:
            rel, how = ask(sid)
            if rel: break
        if not rel:
            folder = os.path.join(ARCHIVE, row["dest"]); flacs = {}
            for f in os.listdir(folder) if os.path.isdir(folder) else []:
                m = re.match(r"^(\d\d) - .*\.flac$", f)
                if m: flacs[int(m.group(1))] = os.path.join(folder, f)
            got = acoustid_for_disc(disc_id, flacs, tocstr, disc_log, live=True) if flacs else None
            if got: rel, how = got, "AcoustID + track lengths"
    except Exception as e:
        log(disc_log, "re-check failed: %s" % e)
    same = rel and (rel["artist"] or "").strip().lower() == (row["artist"] or "").strip().lower() and \
        (rel["title"] or "").strip().lower() == (row["album"] or "").strip().lower()
    result = "rechecked"
    if not rel:
        msg = "no better identification found — kept as %s (use Check name to change it)" % cur
    elif same:
        msg = "name confirmed by %s: %s" % (how, cur)
    elif owner_named and not how.endswith("disc ID"):
        msg = "%s suggests %s — %s, but you named this disc yourself, so it's kept (offered in Check name)" % (how, rel["artist"], rel["title"])
    else:
        year = (rel.get("date") or "")[:4] or None
        log(disc_log, "%s says %s — %s%s; renaming (was %s)" % (how, rel["artist"], rel["title"], " (%s)" % year if year else "", cur))
        try:
            cmd_name(disc_id, rel["artist"], rel["title"], year)        # tags + archive-internal move + Deezer/iTunes titles
            titles = {str(t["n"]): {"title": t["title"]} for t in rel.get("tracks") or [] if t.get("title")}
            if titles and how.endswith("disc ID"):                     # exact source: its own track titles win
                cover = None
                if rel.get("mbid") and fetch_cover(rel["mbid"], os.path.join(ddir, "cover-recheck.jpg")):
                    cover = os.path.join(ddir, "cover-recheck.jpg")
                spath = os.path.join(ddir, "tracks-recheck.json")
                with open(spath, "w") as f: json.dump({"album_tags": {}, "tracks": titles}, f, indent=1)
                cmd_tracks(disc_id, spath, cover)
            if not how.endswith("disc ID"):
                c.execute("UPDATE discs SET state='review' WHERE id=?", (disc_id,)); c.commit()
            row = c.execute("SELECT * FROM discs WHERE id=?", (disc_id,)).fetchone()
            msg = "renamed by %s -> %s" % (how, row["dest"]); result = "renamed"
        except SystemExit as e:
            msg = "rename stopped: %s" % e; result = "rechecked"
    log(disc_log, msg)
    archiver.audit_file("disc-rechecked", source=disc_id, kind="audio-cd", result=result, how=how, dest=row["dest"],
                        artist=row["artist"], album=row["album"])
    ej = eject_disc()
    set_status(state="idle", disc=None, last=disc_id, last_result=result, ejected=ej, pct=None, step=None,
               note="%s was already archived — %s. %s" % (disc_id, msg, "Insert the next disc." if ej else "Take it out, then insert the next disc."))
    notify_done(disc_id, result, row)
    return disc_id, result


def recover_interrupted(c):
    """Discs still marked "working" when the station starts were cut off (the station or its drive went away mid-read):
    file them as part-read so they don't sit at "working" forever. Nothing is deleted; re-inserting carries on."""
    for row in c.execute("SELECT id, kind FROM discs WHERE state='working'").fetchall():
        did, note, state = row["id"], None, "error"
        maps = sorted(n for n in os.listdir(IMAGES) if n.endswith(".map") and (n.startswith(did + " - ") or n == did + ".map")) if os.path.isdir(IMAGES) else []
        if (row["kind"] or "").startswith("data") and maps:
            try:
                mapf = os.path.join(IMAGES, maps[-1]); pr = partialdisc.summary(mapf, partialdisc.map_size(mapf))
                state = "partial"
                note = ("%.1f%% read — the read was cut off (the disc station stopped). Re-insert the disc to read the rest, "
                        "or list the files that were read (Needs you)." % pr["pct"])
            except Exception: pass
        if not note: note = "The read was cut off (the disc station stopped). Re-insert the disc to try again."
        c.execute("UPDATE discs SET state=?, notes=?, finished=? WHERE id=?", (state, note, dt.datetime.now().isoformat(timespec="seconds"), did))
        try: log(os.path.join(SYSTEM, "discs", did, "rip.log"), "read was cut off (the disc station stopped) — filed as %s" % state)
        except Exception: pass
    c.commit()


def main_loop(once=False, reload=False):
    global stop
    def _stop(*_):
        global stop
        stop = True
        try: set_status(stopping=True, step="Stopping the station…",
                        note="Stopping — the current read ends first (a drive retrying a bad spot can take a minute or two). "
                             "Everything read so far is kept; the disc can stay in the drive.")
        except Exception: pass
    signal.signal(signal.SIGTERM, _stop); signal.signal(signal.SIGINT, _stop)
    global DRIVE_NAME, ARCH_VI
    _lines = drutil_status()[0].split("\n")
    DRIVE_NAME = (" ".join(_lines[1].split()) if len(_lines) > 1 else "") or "optical drive"
    ARCH_VI = archiver.volume_info(ARCHIVE)
    os.makedirs(os.path.dirname(PID), exist_ok=True)
    with open(PID, "w") as f: f.write(str(os.getpid()))
    busy_dev = None
    try:
        fresh = {} if reload else {"last_result": None}      # an automatic code update keeps the last disc's result on screen
        set_status(state="starting", note="Opening catalog…", disc=None, step=None, pct=None, running=True, stopping=False, **fresh)
        try:
            cd_autoplay_off()
            if quit_music_if_autolaunched(): print("quit Music (it had just opened for a disc)", flush=True)
        except Exception as e:
            print("could not change CD autoplay: %s" % e, flush=True)
        c = db()
        recover_interrupted(c)
        try: os.remove(CMD)          # a stale button press from before this start
        except OSError: pass
        threading.Thread(target=cmd_watch, daemon=True).start()
        set_status(state="idle", note="Waiting for a disc", pct=None, running=True)
        print("disc station watching the drive (Ctrl-C to stop)", flush=True)
        while not stop:
            st = drive_state()
            if st.get("hung"):
                set_status(state="no-drive", note="Optical drive not responding — unplug and reconnect its USB cable")
                time.sleep(10); continue
            if not st["present"]:
                set_status(state="no-drive", note="No optical drive connected")
            elif st["media"] and st["dev"] and st["dev"] != busy_dev:
                globals()["skip_track"] = globals()["abort_disc"] = False
                set_status(state="identifying", disc=None, kind=None, volume=None, track=None, tracks=None, pct=None, step=None, ejected=None,
                           last=None, last_result=None, note="New disc in the drive — reading it to see what it is…")
                time.sleep(4)  # let macOS finish mounting
                st = drive_state()
                if st["media"] and st["dev"]:
                    busy_dev = st["dev"]
                    process(c, st)
                    if once: break
            elif not st["media"]:
                busy_dev = None
                if os.path.getmtime(os.path.abspath(__file__)) > STARTED_MTIME + 1:   # code was updated: restart between discs
                    print("disc station code changed — restarting to load it", flush=True)
                    set_status(state="starting", note="Updating the disc station…")
                    try: cd_autoplay_restore()
                    except Exception: pass
                    try: os.remove(PID)
                    except OSError: pass
                    os.execv(sys.executable, [sys.executable, "-I", "-u", os.path.abspath(__file__), "run", "--reload"])
            time.sleep(3)
    finally:
        try: cd_autoplay_restore()
        except Exception: pass
        set_status(state="stopped", running=False, stopping=False, step=None, note="Disc station stopped")
        try: os.remove(PID)
        except OSError: pass


if __name__ == "__main__":
    import paths as _p
    if not _p.CONFIGURED: sys.exit("Arkstead isn't set up yet: start server.py and open http://127.0.0.1:8787 to choose your archive folder.")
    if not _p.available(): sys.exit("Arkstead's data folder isn't available: %s (plug in that drive)" % _p.SYSTEM)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run": main_loop(reload="--reload" in sys.argv)
    elif cmd == "once": main_loop(once=True)
    elif cmd == "repackage" and len(sys.argv) == 3: cmd_repackage(sys.argv[2])
    elif cmd == "tracks" and len(sys.argv) in (4, 5):
        # discstation.py tracks CD-0007 tracks.json [cover.jpg]
        cmd_tracks(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) == 5 else None)
    elif cmd == "name" and len(sys.argv) >= 5:
        # discstation.py name CD-0007 "Artist" "Album" [year] [conductor]
        a = sys.argv[2:] + [None, None]
        cmd_name(a[0], a[1], a[2], a[3] or None, a[4] or None)
    elif cmd == "lookup" and len(sys.argv) in (5, 6):
        # discstation.py lookup CD-0008 "Artist" "Album" [apply]
        cmd_lookup(sys.argv[2], sys.argv[3], sys.argv[4], apply=len(sys.argv) == 6 and sys.argv[5] == "apply")
    elif cmd == "fingerprint" and len(sys.argv) == 3:
        # discstation.py fingerprint CD-0014   (read-only; candidates go to the Name dialog)
        cmd_fingerprint(sys.argv[2])
    elif cmd == "finish" and len(sys.argv) == 3:
        # discstation.py finish CD-0023   (use what was read from a stopped/damaged data disc; no disc needed)
        cmd_finish(sys.argv[2])
    elif cmd == "discid":
        v = [int(x) for x in sys.argv[2].split()]
        print(mb_discid(v[0], v[1], v[2], v[3:]))
    else: sys.exit(__doc__)

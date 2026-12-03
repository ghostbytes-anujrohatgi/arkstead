"""Subscription coverage: which of your albums each streaming service has, so you can see what you own that nobody
streams (your copy matters most) and which subscription covers the most of your library.

Each album gets one answer per service: "yes" (with a link), "no" (the service was searched and doesn't have it), or
"unknown" (it couldn't be checked). How each service is checked:
  - Apple Music: Apple's free store search (the same check Re-buy uses).
  - Deezer: Deezer's free public search, no account.
  - Spotify, Tidal: their own search, once you paste in a free developer app's client ID and secret (Arkstead never
    signs up for you). Until then, and for YouTube Music and Amazon Music, the streaming links people have added to
    MusicBrainz are used: those can say "yes", never "no".
Only artist and album names (and MusicBrainz release IDs) are sent. Nothing about your files, nothing is changed.
"""
import base64, datetime as dt, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request

from paths import SYSTEM
import lost, onlinelookup

STORE = os.path.join(SYSTEM, "coverage.json")
KEYS = os.path.join(SYSTEM, "config", "streaming-keys.json")
UA = "Arkstead/1.0 ( personal media archive )"
SERVICES = [("apple-music", "Apple Music"), ("spotify", "Spotify"), ("tidal", "Tidal"), ("youtube-music", "YouTube Music"),
            ("amazon-music", "Amazon Music"), ("deezer", "Deezer")]
NAMES = dict(SERVICES)
MB_HOSTS = {"open.spotify.com/album": "spotify", "tidal.com": "tidal", "music.youtube.com": "youtube-music",
            "music.amazon": "amazon-music", "deezer.com": "deezer", "music.apple.com": "apple-music", "itunes.apple.com": "apple-music"}
_lock = threading.Lock()
job = {"state": "idle"}


def _load():
    try:
        with open(STORE) as f: return json.load(f)
    except (FileNotFoundError, ValueError): return {"albums": {}}


def _save(d):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STORE)


def _keys():
    try:
        with open(KEYS) as f: return json.load(f)
    except (FileNotFoundError, ValueError): return {}


def set_keys(service, client_id, client_secret):
    """Your developer app's ID and secret, kept only on this Mac (in Arkstead's data folder, readable by you only)."""
    if service not in ("spotify", "tidal"): raise ValueError("only Spotify and Tidal use a developer app")
    k = _keys()
    if client_id and client_secret: k[service] = {"id": client_id.strip(), "secret": client_secret.strip()}
    else: k.pop(service, None)
    os.makedirs(os.path.dirname(KEYS), exist_ok=True)
    with open(KEYS, "w") as f: json.dump(k, f)
    os.chmod(KEYS, 0o600)
    _tok.pop(service, None)
    if service in k: _token(service)                     # check right away, so a typo shows now and not mid-scan
    return {"connected": service in k}


def connected():
    return {s: s in _keys() for s in ("spotify", "tidal")}


# ---------- tiny HTTP helpers ----------
def _req(url, data=None, headers=None, timeout=20):
    h = {"User-Agent": UA, "Accept": "application/json"}; h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and i < 2: time.sleep(int(e.headers.get("Retry-After") or 5 * (i + 1))); continue
            raise


_tok = {}


def _token(service):
    t = _tok.get(service)
    if t and t[1] > time.time() + 30: return t[0]
    k = _keys().get(service)
    if not k: return None
    auth = base64.b64encode(("%s:%s" % (k["id"], k["secret"])).encode()).decode()
    url = "https://accounts.spotify.com/api/token" if service == "spotify" else "https://auth.tidal.com/v1/oauth2/token"
    try:
        r = _req(url, data=b"grant_type=client_credentials", headers={"Authorization": "Basic " + auth, "Content-Type": "application/x-www-form-urlencoded"})
    except urllib.error.HTTPError as e:
        raise ValueError("%s didn't accept that client ID and secret (%s)" % (NAMES[service], e.code))
    _tok[service] = (r["access_token"], time.time() + int(r.get("expires_in") or 3600))
    return r["access_token"]


def _same(a, b):
    """Album titles match, ignoring case, punctuation, editions and remaster notes."""
    x, y = lost._alb(lost.norm(a)), lost._alb(lost.norm(b))
    return bool(x and y) and (x == y or x.startswith(y + " ") or y.startswith(x + " "))


def _artist_ok(want, got):
    w, g = lost.norm(want), lost.norm(got)
    return not w or w in ("various artists", "va") or w in g or g in w


# ---------- per-service checks: ("yes", url) / ("no", None) / ("unknown", None) ----------
def _deezer(artist, album):
    plain = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", album).strip() or album      # "1989 (Deluxe Edition)" -> "1989"
    for q in ([('artist:"%s" album:"%s"' % (artist, al)) if artist else 'album:"%s"' % al for al in dict.fromkeys((album, plain))]
              + ["%s %s" % (artist, plain)]):
        r = _req("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": q, "limit": 15}))
        for x in r.get("data", []):
            if _same(x.get("title"), album) and _artist_ok(artist, (x.get("artist") or {}).get("name")): return "yes", x.get("link")
    return "no", None


def _mb(url):
    """MusicBrainz: one request a second, and a couple of retries when it says it's busy."""
    for i in range(4):
        time.sleep(1.1 + 3 * i)
        try: return onlinelookup._get(url)
        except urllib.error.HTTPError as e:
            if e.code != 503 or i == 3: raise


def _spotify(artist, album, country):
    tok = _token("spotify")
    if not tok: return "unknown", None
    q = 'album:"%s"%s' % (album, ' artist:"%s"' % artist if artist else "")
    r = _req("https://api.spotify.com/v1/search?" + urllib.parse.urlencode({"q": q, "type": "album", "market": country, "limit": 10}),
             headers={"Authorization": "Bearer " + tok})
    for x in (r.get("albums") or {}).get("items", []):
        if _same(x.get("name"), album) and any(_artist_ok(artist, a.get("name")) for a in x.get("artists", [])):
            return "yes", (x.get("external_urls") or {}).get("spotify")
    return "no", None


def _tidal(artist, album, country):
    tok = _token("tidal")
    if not tok: return "unknown", None
    term = urllib.parse.quote(("%s %s" % (artist, album)).strip(), safe="")
    r = _req("https://openapi.tidal.com/v2/searchResults/%s?%s" % (term, urllib.parse.urlencode({"countryCode": country, "include": "albums"})),
             headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.api+json"})
    for x in r.get("included", []):
        if x.get("type") == "albums" and _same((x.get("attributes") or {}).get("title"), album):
            return "yes", "https://tidal.com/album/%s" % x.get("id")
    return "no", None


def _musicbrainz(artist, album, release=None):
    """Streaming links people added to MusicBrainz for any edition of this album: {service: url}.
    Streaming links sit on the digital editions, so every release of the album's release group is looked at (one request)."""
    rg = None
    if release:
        try: rg = (_mb("https://musicbrainz.org/ws/2/release/%s?inc=release-groups&fmt=json" % release).get("release-group") or {}).get("id")
        except Exception: rg = None
    if not rg:
        q = " AND ".join(x for x in ('artist:"%s"' % artist.replace('"', "") if artist else "", 'releasegroup:"%s"' % album.replace('"', "")) if x)
        rgs = _mb("https://musicbrainz.org/ws/2/release-group/?" + urllib.parse.urlencode({"query": q, "limit": 5, "fmt": "json"})).get("release-groups", [])
        rg = next((r["id"] for r in rgs if int(r.get("score") or 0) >= 90 and _same(r.get("title"), album)), None)
    if not rg: return {}
    rels = _mb("https://musicbrainz.org/ws/2/release?" + urllib.parse.urlencode({"release-group": rg, "inc": "url-rels", "limit": 100, "fmt": "json"})).get("releases", [])
    out = {}
    for rel in rels:
        for rr in rel.get("relations", []):
            if rr.get("type") not in ("streaming", "free streaming", "purchase for download", "streaming music"): continue
            u = (rr.get("url") or {}).get("resource") or ""
            for host, svc in MB_HOSTS.items():
                if host in u: out.setdefault(svc, u)
    return out


def check_album(a, country="US", apple=None, release=None):
    """{service: {"state", "url", "via"}} for one album. `apple` = the Re-buy store check's result (if any)."""
    artist, album = a.get("artist") or "", a.get("album") or ""
    res = {}
    def put(svc, st, url, via):
        res[svc] = {"state": st, "url": url, "via": via}
    if apple is None:                                     # not checked by Re-buy yet: ask Apple's store search now
        try:
            import rebuy
            apple = rebuy.apple_album(artist, album, a.get("tracks"), country) or {}
            if apple.get("match") == "close" and not (_same(apple.get("album"), album) and _artist_ok(artist, apple.get("artist"))):
                apple = None                                      # a real near miss (another album): leave it to MusicBrainz / your answer
        except Exception: apple = None
    if apple is not None:
        put("apple-music", "yes" if apple.get("url") else "no", apple.get("url"), "Apple search")
    for svc, fn in (("deezer", lambda: _deezer(artist, album)), ("spotify", lambda: _spotify(artist, album, country)),
                    ("tidal", lambda: _tidal(artist, album, country))):
        try:
            st, url = fn()
            if st != "unknown": put(svc, st, url, NAMES[svc] + " search")
        except ValueError: raise
        except Exception as e:
            put(svc, "unknown", None, "error: %s" % str(e)[:80])
    need_mb = [s for s, _ in SERVICES if res.get(s, {}).get("state") not in ("yes", "no")]
    if need_mb:
        try:
            for svc, url in _musicbrainz(artist, album, release).items():
                if res.get(svc, {}).get("state") != "yes": put(svc, "yes", url, "MusicBrainz link")
        except Exception: pass
    for svc, _ in SERVICES: res.setdefault(svc, {"state": "unknown", "url": None, "via": ""})
    return res


def run(albums, only_unchecked=True):
    """Background check of [{"id", "artist", "album", "apple", "release"}]. Shown in the top bar."""
    if job.get("state") == "running": raise ValueError("already checking coverage")
    d = _load()["albums"]
    todo = [a for a in albums if not (only_unchecked and a["id"] in d)]
    if not todo: return dict(job, state="done", total=0)
    country = lost._load().get("settings", {}).get("country", "US")
    job.clear(); job.update(state="running", done=0, total=len(todo), started=time.time())

    def work():
        try:
            for a in todo:
                try:
                    r = check_album(a, country, a.get("apple"), a.get("release"))
                except ValueError as e:                      # a bad key: stop and say so
                    job.update(state="error", error=str(e)); return
                with _lock:
                    dd = _load(); dd["albums"][a["id"]] = {"services": r, "checked": dt.datetime.now().isoformat(timespec="seconds")}; _save(dd)
                job["done"] += 1
            job.update(state="done", finished=time.time())
        except Exception as e:
            job.update(state="error", error=str(e)[:200])
    threading.Thread(target=work, daemon=True).start()
    return dict(job)


def results():
    return _load()["albums"]


def set_answer(folder, service, state):
    """Your own answer for one album on one service ("yes"/"no"), e.g. after looking it up yourself."""
    if service not in NAMES or state not in ("yes", "no", ""): raise ValueError("bad answer")
    with _lock:
        d = _load(); rec = d["albums"].setdefault(folder, {"services": {}, "checked": None})
        if state: rec["services"][service] = {"state": state, "url": (rec["services"].get(service) or {}).get("url"), "via": "you"}
        else: rec["services"].pop(service, None)
        _save(d)

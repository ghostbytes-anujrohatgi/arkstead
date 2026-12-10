"""Arkstead's own optional parts, for Settings › Plugins & features.

Each feature says what it is, where it lives in Arkstead, whether it's ready (and what to do if not), and, when it
can be switched off, whether it's on. Switching one is asked first by the page and logged here. The on/off state
is kept in <system>/features.json; a feature that isn't listed there is on."""
import json, os

from paths import SYSTEM

# id -> what the page shows. "switch": it can be turned off. "route": where it lives in Arkstead.
FEATURES = [
    {"id": "speakers", "name": "Speakers on your network", "route": "", "switch": True,
     "what": "Arkstead's server sends sound on to AirPlay speakers (HomePod, Apple TV, AirPlay receivers), for the DJ and, later, "
             "the player. Only while the page that asked for it is open. AirPlay plays about 2 seconds behind."},
    {"id": "recorder", "name": "Recorder", "route": "recorder", "switch": False,
     "what": "Records vinyl and cassettes from an audio input into Music/Analog, cut into songs."},
    {"id": "disc", "name": "Disc station", "route": "disc", "switch": False,
     "what": "Reads CDs, DVDs and Blu-rays into the archive. Start or stop it on its own page."},
    {"id": "servers", "name": "Media servers and devices", "route": "servers", "switch": False,
     "what": "Copies music to phones and players, and shares the library with media servers."},
    {"id": "mcp", "name": "AI & MCP", "route": "mcp", "switch": False,
     "what": "Lets an AI assistant you choose search and read the library, never the private folder."},
    {"id": "integrations", "name": "Integrations", "route": "integrations", "switch": False,
     "what": "Lookups on free music services to name discs and songs, and your other music apps."},
]
_BY_ID = {f["id"]: f for f in FEATURES}


def _file(): return os.path.join(SYSTEM, "features.json")


def _state():
    try:
        with open(_file()) as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def is_on(fid):
    return _state().get(fid, {}).get("on", True) is not False


def _ready(fid):
    """(ready, what to do if not)."""
    if fid == "speakers":
        import speakers
        return (True, "") if speakers.ready() else (False, "It needs a few free parts set up on this Mac first (pyatv, from the internet).")
    return True, ""


def listing():
    st, out = _state(), []
    for f in FEATURES:
        ok, setup = _ready(f["id"])
        on = is_on(f["id"]) if f["switch"] else True
        out.append(dict(f, on=on, ready=ok, setup=setup, since=st.get(f["id"], {}).get("at")))
    return {"features": out}


def set_on(fid, on):
    f = _BY_ID.get(fid)
    if not f: raise ValueError("Arkstead has no feature called “%s”" % fid)
    if not f["switch"]: raise ValueError("%s can't be switched off here" % f["name"])
    import time
    d = _state(); d[fid] = {"on": bool(on), "at": time.strftime("%Y-%m-%d %H:%M")}
    tmp = _file() + ".part"
    with open(tmp, "w") as fh: json.dump(d, fh, indent=1)
    os.replace(tmp, _file())
    if not on and fid == "speakers":
        import speakers
        speakers.stop_all("turned off in Plugins & features")
    import media
    media.audit("feature-" + ("on" if on else "off"), feature=fid)
    return listing()

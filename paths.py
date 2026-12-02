"""Where Arkstead keeps things. Every module gets its folders from here.

  ARCHIVE  the media archive (Music/, Photos/, Videos/, NSFW/, _Disc Images/)
  SYSTEM   Arkstead's own data: catalog and disc databases, settings, disc logs, audit log, reports

Default: the code lives in <archive>/_system/archiver and the data next to it in <archive>/_system.
The data can be moved (Settings page): the new place is written to data-location.json beside the code
(never inside the data itself, and never committed to git). ARKSTEAD_DATA / ARKSTEAD_ARCHIVE override both.
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
LOCATION_FILE = os.path.join(HERE, "data-location.json")
_DEFAULT_SYSTEM = os.path.dirname(HERE)


def read_location():
    try:
        with open(LOCATION_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


_loc = read_location()
# The "code inside <archive>/_system/archiver" default only counts when the code really sits there.
# A fresh checkout anywhere else must be told where the archive is: it never guesses (that could be your home folder).
_IN_ARCHIVE = os.path.basename(_DEFAULT_SYSTEM) == "_system"
ARCHIVE = os.environ.get("ARKSTEAD_ARCHIVE") or _loc.get("archive") or (os.path.dirname(_DEFAULT_SYSTEM) if _IN_ARCHIVE else "")
CONFIGURED = bool(ARCHIVE)
DEFAULT_SYSTEM = os.path.join(ARCHIVE, "_system") if ARCHIVE else ""
SYSTEM = os.environ.get("ARKSTEAD_DATA") or _loc.get("data") or (_DEFAULT_SYSTEM if _IN_ARCHIVE else DEFAULT_SYSTEM)
MOVED = _IN_ARCHIVE and os.path.normpath(SYSTEM) != os.path.normpath(_DEFAULT_SYSTEM)


def available():
    """False when the data folder is on a drive that isn't plugged in (never fall back silently: that would
    split the records in two)."""
    if not CONFIGURED: return False
    if not os.path.isdir(SYSTEM) and SYSTEM == DEFAULT_SYSTEM and os.path.isdir(ARCHIVE):
        os.makedirs(SYSTEM, exist_ok=True)       # first run: Arkstead's own folder inside the archive
    return os.path.isdir(SYSTEM)

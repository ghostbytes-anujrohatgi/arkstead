#!/usr/bin/env python3
"""Arkstead MCP server (stdio).  Lets an AI assistant (Claude Code, Claude Desktop, …) use the archive.

Every tool goes through the archive's own local API (http://127.0.0.1:8787), so the same guardrails apply:
sources are never changed, nothing in the archive is deleted, copies are verified, devices only lose files
the archive put there.  Settings live in _system/mcp.json and are edited on the app's "AI & MCP" page:

  allow_writes  (default on)   tools that create things: exports, device syncs, views, favorites
  allow_nsfw    (default off)  let the assistant see NSFW names and paths

Never available to an assistant: approving or applying copy plans, changing rules or special handling,
deleting media, controlling the disc drive.

Connect (Claude Code):
  claude mcp add arkstead -- /opt/homebrew/bin/python3.12 -I "/path/to/arkstead/mcp_server.py"
"""
import datetime as dt, json, os, re, sys, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys; _h = os.path.dirname(os.path.abspath(__file__)); _sys.path.insert(0, _h) if _h not in _sys.path else None
from paths import SYSTEM  # noqa: E402
CONF = os.path.join(SYSTEM, "mcp.json")
AUDIT = os.path.join(SYSTEM, "logs", "audit.jsonl")
BASE = os.environ.get("ARKSTEAD_URL") or os.environ.get("MEDIA_ARCHIVE_URL", "http://127.0.0.1:8787")
NAME, VERSION = "arkstead", "1.1.0"
PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
DEFAULTS = {"allow_writes": True, "allow_nsfw": False}


def conf():
    try:
        with open(CONF) as f: return dict(DEFAULTS, **json.load(f))
    except (FileNotFoundError, ValueError): return dict(DEFAULTS)


def audit(tool, args, ok, note=""):
    try:
        os.makedirs(os.path.dirname(AUDIT), exist_ok=True)
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "mcp-call", "source": "mcp", "reason": "%s %s" % (tool, json.dumps(args, ensure_ascii=False)[:300]),
                                "error": None if ok else note[:300], "ts": dt.datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- API client
class ApiError(Exception): pass


def api(method, path, body=None, params=None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body or {}).encode() if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method, headers={"X-Archive": "1", "Content-Type": "application/json", "Host": "127.0.0.1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try: msg = json.loads(e.read()).get("error")
        except Exception: msg = str(e)
        raise ApiError(msg or str(e))
    except urllib.error.URLError:
        raise ApiError("The Arkstead app isn't running. Start it (it serves http://127.0.0.1:8787) and try again.")


# ---------------------------------------------------------------- NSFW masking
NSFW_RE = re.compile(r"(^|/)NSFW(/|$)")


def scrub(obj):
    """Hide NSFW names/paths unless the user allowed it."""
    if conf()["allow_nsfw"]: return obj
    if isinstance(obj, dict):
        if obj.get("nsfw") in (1, True) or any(isinstance(v, str) and NSFW_RE.search(v) for k, v in obj.items() if k in ("path", "folder", "dest", "dest_abs", "src_abs", "key", "top", "root", "relpath", "rel", "dir", "best", "plays")):
            return {"hidden": "NSFW item (hidden from assistants by your setting)"}
        return {k: scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        out, hidden = [], 0
        for x in obj:
            y = scrub(x)
            if isinstance(y, dict) and set(y) == {"hidden"}: hidden += 1
            else: out.append(y)
        if hidden: out.append({"hidden": "%d NSFW items not shown (your setting)" % hidden})
        return out
    return obj


# ---------------------------------------------------------------- tools
QUERY = {"type": "object", "description": "A search. All fields optional.", "properties": {
    "q": {"type": "string", "description": "words to find in artist, album, title or path"},
    "type": {"type": "array", "items": {"enum": ["music", "photo", "video"]}},
    "quality": {"type": "array", "items": {"enum": ["hires", "lossless", "good", "ok", "low"]}, "description": "hires=24-bit/>48kHz, lossless=CD quality, good=lossy ≥256 kbps, ok=192–255, low=<192"},
    "shelf": {"type": "array", "items": {"type": "string"}, "description": "a shelf or folder, e.g. %s, Photos/2014" % ", ".join(__import__("ruleset").layout()["shelves"][i]["folder"] for i in (0, 2, 3))},
    "format": {"type": "array", "items": {"type": "string"}, "description": "file extensions, e.g. flac, mp3, m4a, mov"},
    "len_min": {"type": "number", "description": "minutes (per album in album mode, per file in track mode)"}, "len_max": {"type": "number"},
    "size_min": {"type": "number", "description": "MB"}, "size_max": {"type": "number"},
    "year_min": {"type": "integer"}, "year_max": {"type": "integer"},
    "fav": {"type": "boolean", "description": "favorites only"},
    "nsfw": {"type": "boolean", "description": "include NSFW (only works if the user allowed assistants to see NSFW)"},
    "group": {"enum": ["album", "track"], "description": "album = whole albums/folders (default), track = single files"},
    "sort": {"enum": ["quality", "added", "year", "name", "length", "size"]}}}


def _q(a):
    q = dict(a.get("query") or {})
    if not conf()["allow_nsfw"]: q.pop("nsfw", None); q.pop("nsfw_only", None)
    return q


def t_overview(a):
    o = api("GET", "/api/overview"); lib = api("GET", "/api/library")
    shelves = {}
    for x in lib["albums"]: shelves[x["shelf"]] = shelves.get(x["shelf"], 0) + 1
    return {"drives": o.get("drives"), "sources": [{k: s.get(k) for k in ("name", "root", "files", "bytes") if k in s} for s in o.get("sources", [])],
            "archived_files": o.get("archived"), "albums": len(lib["albums"]), "albums_by_shelf": shelves,
            "photos": lib["photos"], "home_videos": lib["videos"], "nsfw": {"files": lib["nsfw"]["files"]} if lib.get("nsfw") else None}


def t_search(a):
    r = api("GET", "/api/search", params={"p": json.dumps(_q(a)), "offset": a.get("offset", 0), "limit": min(int(a.get("limit", 50)), 200)})
    keep = ("key", "folder", "path", "artist", "album", "title", "year", "type", "quality", "files", "duration", "size", "formats", "ext", "bits", "rate", "kbps", "kbps_min", "track", "favs")
    r["rows"] = [{k: x[k] for k in keep if x.get(k) not in (None, "")} for x in r["rows"]]
    r.pop("index", None)
    r["hint"] = "Use a row's 'key' in export_media / set_favorite (album mode: the folder; track mode: the file path)."
    return r


def t_views(a): return {k: v for k, v in api("GET", "/api/views").items() if k != "index"}
def t_preview_view(a): return api("POST", "/api/views", {"action": "preview", "name": a.get("name") or "Preview", "layout": a.get("layout"), "query": _q(a)})
def t_save_view(a): return api("POST", "/api/views", {"action": "save", "id": a.get("id"), "name": a["name"], "layout": a.get("layout"), "query": _q(a), "auto": a.get("auto", True)})
def t_build_view(a): return api("POST", "/api/views", {"action": "build", "id": a["id"]})
def t_delete_view(a): return api("POST", "/api/views", {"action": "delete", "id": a["id"]})
def t_favorite(a): return api("POST", "/api/favorite", {"query": dict(_q(a), group=(a.get("query") or {}).get("group", "album")), "keys": a["keys"], "on": a.get("on", True)})


def t_export(a):
    return api("POST", "/api/export", {"query": _q(a), "keys": a.get("keys"), "dest": a["dest"], "layout": a.get("layout", "keep"),
                                       "playlist": a.get("playlist", False), "playlist_name": a.get("playlist_name")})


def t_export_status(a): return api("GET", "/api/export", params={"id": a["id"]} if a.get("id") else None)
def t_export_view(a):
    r = api("POST", "/api/views", {"action": "export", "id": a.get("id"), "name": a.get("name"), "layout": a.get("layout"), "query": a.get("query"), "format": a.get("format", "markdown")})
    if len(r.get("text", "")) > 60000: r["text"] = r["text"][:60000] + "\n… (cut; %d items in total)" % r.get("count", 0)
    return r
def t_swap(a): return api("POST", "/api/devices", {"action": "swap", "id": a["id"], "view": a["view"], "sync": False})   # never writes to the device
def t_mirror(a): return api("GET", "/api/mirror")
def t_mirror_run(a): return api("POST", "/api/mirror", {"action": "run", "id": a["id"]})
def t_mirror_verify(a): return api("POST", "/api/mirror", {"action": "verify", "id": a["id"], "n": a.get("n", 200)})
def t_devices(a): return api("GET", "/api/devices")
def t_device_plan(a): return api("POST", "/api/devices", {"action": "plan", "id": a["id"]})
def t_device_sync(a):
    # writing to a player is the owner's call: only when they asked for this sync in the conversation
    if a.get("user_asked") is not True:
        raise ValueError("not synced: a device is only written to when the owner asks for it. Ask them first, then call again with user_asked: true")
    return api("POST", "/api/devices", {"action": "sync", "id": a["id"]})
def t_device_job(a): return api("GET", "/api/devjob", params={"id": a["id"]})


def t_audit(a):
    p = {k: a[k] for k in ("q", "group", "source") if a.get(k)}
    p.update(offset=a.get("offset", 0), limit=min(int(a.get("limit", 50)), 200))
    return api("GET", "/api/audit", params=p)


def t_discs(a):
    d = api("GET", "/api/discs")
    return {"station": d.get("status"), "drive": d.get("drive"), "recent_discs": d.get("discs", [])[: int(a.get("limit", 20))], "needs_retry": api("GET", "/api/retry")}


def t_disclog(a):
    r = api("GET", "/api/disclog", params={"id": a["id"]})
    if (r.get("disc") or {}).get("nsfw") and not conf()["allow_nsfw"]: raise ApiError("That disc is NSFW and hidden from assistants by your setting.")
    lines = r.pop("lines", [])
    r["important_lines"] = [l for l in lines if l.get("kind") in ("error", "warning", "identity", "verified")][:120]
    return r


def t_library(a):
    lib = api("GET", "/api/library")
    al = lib["albums"]
    if a.get("shelf"): al = [x for x in al if x["shelf"] == a["shelf"]]
    return {"albums": [{k: x[k] for k in ("artist", "album", "year", "shelf", "tag", "tracks", "path", "rebuy")} for x in al], "photos": lib["photos"], "home_videos": lib["videos"]}


def t_rebuy(a): return api("GET", "/api/rebuy")
def t_rules(a): return api("GET", "/api/rules")
def t_refresh(a): return api("POST", "/api/index", {})
def t_lost(a):
    r = api("GET", "/api/lost")
    return {"discs": [{k: d.get(k) for k in ("id", "title", "artist", "year", "condition", "pct", "virtual") if k in d} | {"tracks": len(d.get("tracks") or [])} for d in r.get("discs", [])]}
def t_lost_add(a):
    return api("POST", "/api/lost", {"action": "save", "title": a["title"], "artist": a.get("artist", ""), "year": a.get("year", ""),
                                     "condition": a.get("condition", "lost"), "tracks": a["tracks"], "check": True})
def t_name_disc(a):
    d = api("GET", "/api/disclog", params={"id": a["id"]}).get("disc") or {}
    if d.get("nsfw") and not conf()["allow_nsfw"]: raise ApiError("That disc is NSFW and hidden from assistants by your setting.")
    return api("POST", "/api/disc-name", {"id": a["id"], "artist": a["artist"], "album": a["album"], "year": a.get("year", ""),
                                          "tracks": [{"n": i + 1, "title": t} if isinstance(t, str) else t for i, t in enumerate(a.get("tracks") or [])]})


S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}
TOOLS = [
 # name, write?, handler, description, schema
 ("archive_overview", False, t_overview, "What's in the archive: drives, sources, album counts by shelf, photos, home videos.", S({})),
 ("search_media", False, t_search, "Search every file in the archive by type, quality, format, length, size, year, favorites or words. Returns albums/folders (default) or single files, with totals.",
  S({"query": QUERY, "limit": {"type": "integer", "default": 50}, "offset": {"type": "integer", "default": 0}})),
 ("library_albums", False, t_library, "List albums in the archive (artist, album, year, shelf %s, quality tag, re-buy flag)." % "/".join(__import__("ruleset").shelf_names()), S({"shelf": {"enum": __import__("ruleset").shelf_names()}})),
 ("rebuy_report", False, t_rebuy, "Albums held only at low quality (re-buy candidates) and the quality breakdown of the music library.", S({})),
 ("list_views", False, t_views, "List Views: saved searches laid out as folders of symlinks (no copies), and where they live.", S({})),
 ("preview_view", False, t_preview_view, "Preview what a View would contain and its folder layout, without creating anything.",
  S({"name": {"type": "string"}, "layout": {"type": "string", "description": "folder pattern, e.g. {artist}/{year} - {album}/{track} {title}. Tokens: artist album year title track letter format quality date yyyy mm dd shelf filename folder"}, "query": QUERY})),
 ("save_view", True, t_save_view, "Create or update a View (a folder of symlinks into the archive that keeps itself up to date) and build it. Uses no space; never touches media.",
  S({"id": {"type": "string", "description": "existing view id to update"}, "name": {"type": "string"}, "layout": {"type": "string"}, "query": QUERY, "auto": {"type": "boolean", "default": True}}, ["name", "query"])),
 ("rebuild_view", True, t_build_view, "Rebuild one View now.", S({"id": {"type": "string"}}, ["id"])),
 ("delete_view", True, t_delete_view, "Delete a View. Only its links are removed — no media is touched.", S({"id": {"type": "string"}}, ["id"])),
 ("set_favorite", True, t_favorite, "Favorite or unfavorite albums (folder keys) or files (path keys) from search_media results. Views and devices can use favorites.",
  S({"keys": {"type": "array", "items": {"type": "string"}}, "on": {"type": "boolean", "default": True}, "query": QUERY}, ["keys"])),
 ("export_media", True, t_export, "Copy files OUT of the archive to a folder (another drive, USB stick…). Verified with sha256, never overwrites, archive is only read. Returns a job id.",
  S({"query": QUERY, "keys": {"type": "array", "items": {"type": "string"}, "description": "row keys from search_media; omit to export everything the query matches"},
     "dest": {"type": "string", "description": "destination folder outside the archive"}, "layout": {"enum": ["keep", "artist", "flat"], "default": "keep"},
     "playlist": {"type": "boolean"}, "playlist_name": {"type": "string"}}, ["query", "dest"])),
 ("export_view_structure", False, t_export_view, "Describe a View's folder structure as JSON, CSV or a Markdown tree (a saved view by id, or any name/layout/query). Copies no media.",
  S({"id": {"type": "string"}, "name": {"type": "string"}, "layout": {"type": "string"}, "query": QUERY, "format": {"enum": ["json", "csv", "markdown"], "default": "markdown"}})),
 ("export_status", False, t_export_status, "Progress of an export job (or all recent exports if no id).", S({"id": {"type": "string"}})),
 ("list_devices", False, t_devices, "Devices (players, SD cards, car sticks) filled from Views, whether they're plugged in, plus drives that could be set up.", S({})),
 ("preview_device_sync", False, t_device_plan, "What a sync would add, update and remove on a device, and what doesn't fit.", S({"id": {"type": "string"}}, ["id"])),
 ("sync_device", True, t_device_sync, "Sync a plugged-in device with the cassettes and view its owner chose. Writes to the device, so only call it when the owner asked for this sync in the conversation, with user_asked: true. Copies are verified; only files the archive put on the device are ever removed.",
  S({"id": {"type": "string"}, "user_asked": {"type": "boolean", "description": "true only if the owner asked for this device to be synced now"}}, ["id", "user_asked"])),
 ("swap_device_view", True, t_swap, "Point a device at a different View (quick swap). Never writes to the device: it changes at the next sync, which the owner starts (or sync_device when they ask).",
  S({"id": {"type": "string"}, "view": {"type": "string", "description": "view id from list_views"}}, ["id", "view"])),
 ("device_sync_status", False, t_device_job, "Progress of a device sync job.", S({"id": {"type": "string"}}, ["id"])),
 ("mirror_status", False, t_mirror, "Mirror drives (the archive's second copy): plugged in or not, how much they hold, last run and last integrity check.", S({})),
 ("run_mirror", True, t_mirror_run, "Bring a plugged-in mirror drive up to date. Copies out only, each file verified with sha256; nothing on the mirror is deleted.", S({"id": {"type": "string"}}, ["id"])),
 ("verify_mirror", False, t_mirror_verify, "Integrity check: re-hash a sample of mirrored files (and the archive's copies) against their recorded sha256. Reads only.",
  S({"id": {"type": "string"}, "n": {"type": "integer", "default": 200}}, ["id"])),
 ("audit_log", False, t_audit, "Search the audit log: every copy, rip, move, rename, export, view, device sync and deletion, with paths, drives and checksums.",
  S({"q": {"type": "string"}, "group": {"enum": ["copied", "ripped", "moved", "named", "exported", "views", "devices", "failed", "deleted", "disc", "mcp", "backup", "other"]}, "source": {"type": "string"},
     "limit": {"type": "integer", "default": 50}, "offset": {"type": "integer"}})),
 ("disc_station_status", False, t_discs, "The disc station: what it's doing now, recent discs and discs that need a retry.", S({"limit": {"type": "integer", "default": 20}})),
 ("disc_log_evaluation", False, t_disclog, "A disc's rip log evaluated: verdict, highlights, warnings and errors (known-harmless drive messages left out).", S({"id": {"type": "string", "description": "e.g. CD-0011"}}, ["id"])),
 ("archive_rules", False, t_rules, "How files are sorted: guardrails, rules and special-handling settings (read-only for assistants).", S({})),
 ("list_lost_discs", False, t_lost, "Lost & damaged discs the user keeps track of: title, condition, how much has been found again, virtual CD state.", S({})),
 ("add_lost_disc", True, t_lost_add, "Record a lost or damaged disc and its track list (e.g. read from a sleeve photo). The app then looks for the tracks in the archive and online. Never copies or buys anything.",
  S({"title": {"type": "string"}, "artist": {"type": "string"}, "year": {"type": "string"}, "condition": {"enum": ["lost", "damaged", "scratched", "cracked"]},
     "tracks": {"type": "string", "description": "one track per line, e.g. '1. Artist - Title 3:45' (artist optional)"}}, ["title", "tracks"])),
 ("name_disc", True, t_name_disc, "Name a ripped disc that couldn't be identified (e.g. from a sleeve photo the user shared): tags it and files it under Music/CD/Artist/Year - Album inside the archive. Audio is not changed; every file move is audited. Use the disc id from disc_station_status.",
  S({"id": {"type": "string", "description": "e.g. CD-0029"}, "artist": {"type": "string"}, "album": {"type": "string"}, "year": {"type": "string"},
     "tracks": {"type": "array", "items": {"type": "string"}, "description": "track titles in order (optional)"}}, ["id", "artist", "album"])),
 ("refresh_index", False, t_refresh, "Re-scan the archive for new or changed files (updates search and auto-updating views). Changes no files.", S({})),
]


# ================================================================ more tools: the rest of the app
# Same rules as above: everything goes through the app's own API, NSFW stays hidden unless the user allowed it,
# every call is audited (see handle()).  Never offered here, on purpose (the user does these in the app):
# approving/applying plans, plan edits (they are stored as rules), rules / special handling / re-buy rules,
# AI & MCP settings, API keys and tokens, starting/stopping/skipping/ejecting the disc station or changing its
# settings, deleting or trashing media, NSFW moves, filing floating songs, applying identify results,
# backup restore / data-folder moves, accepting or hiding Needs-you items.
def _nsfw_ok(): return bool(conf()["allow_nsfw"])


def _guard_path(p):
    """Refuse an NSFW path unless the user allowed assistants to see NSFW."""
    p = str(p or "").strip("/")
    if not _nsfw_ok() and (NSFW_RE.search(p) or p.lower().startswith("nsfw")):
        raise ApiError("That item is NSFW and hidden from assistants by your setting.")
    return p


def _clean_lines(lines):
    """Drop log/report lines that mention NSFW items (names never shown to assistants)."""
    if _nsfw_ok(): return lines
    return [l for l in lines if not (isinstance(l, str) and re.search(r"nsfw", l, re.I))]


def _nsfw_discs():
    try: return {d["id"] for d in (api("GET", "/api/discs").get("discs") or []) if d.get("nsfw")}
    except ApiError: return set()


def _guard_disc(did):
    did = str(did or "")
    if not re.match(r"^(CD|DVD)-\d{4}$", did): raise ApiError("bad disc id (e.g. CD-0011)")
    if not _nsfw_ok() and did in _nsfw_discs(): raise ApiError("That disc is NSFW and hidden from assistants by your setting.")
    return did


def _ids(v): return ",".join(x for x in (v if isinstance(v, list) else [v]) if x)


# ---- library: browse, play, open
def t_album_tracks(a): return api("GET", "/api/album", params={"path": _guard_path(a["path"])})
def t_play_queue(a): return api("GET", "/api/playlist", params={"path": _guard_path(a["path"])})
def t_open_on_mac(a):
    p = _guard_path(a["path"])
    if a.get("how") == "reveal": return api("POST", "/api/reveal", {"path": p if p.startswith("/") else os.path.join(_archive_root(), p)})
    return api("POST", "/api/open", {"path": p})
def _archive_root(): return api("GET", "/api/where")["archive"]
def t_gallery(a):
    p = {k: a[k] for k in ("type", "q", "year", "month", "ext", "sort") if a.get(k)}; p.setdefault("type", "photo")
    p.update(offset=a.get("offset", 0), limit=min(int(a.get("limit", 100)), 500), fav="1" if a.get("fav") else "")
    if a.get("nsfw") and _nsfw_ok(): p["nsfw"] = "1"
    return api("GET", "/api/gallery", params=p)
def t_favorites(a):
    paths = api("GET", "/api/favorites", params={"prefix": a.get("prefix", "")}).get("paths") or []
    keep = [x for x in paths if _nsfw_ok() or not (NSFW_RE.search(x) or x.lower().startswith("nsfw"))]
    return {"count": len(keep), "paths": keep[: int(a.get("limit", 500))], "hidden": len(paths) - len(keep) or None}
def t_share_info(a): return api("GET", "/api/share", params={"kind": a["kind"], "path": _guard_path(a["path"]), "lookup": "1" if a.get("lookup") else ""})
def t_library_state(a): return api("GET", "/api/library-state")
def t_player_eq(a): return api("GET", "/api/player-eq")


# ---- find & select
def t_resolve_picked(a): return api("POST", "/api/pick-resolve", {"query": _q(a), "keys": a.get("keys")})
def t_search_fit(a): return api("GET", "/api/search-fit", params={"p": json.dumps(_q(a))})
def t_view_streaming(a): return api("GET", "/api/view-streaming", params={"view": a["view"]})


# ---- tags
def t_tags(a):
    r = api("GET", "/api/tags", params={"tag": a.get("tag", "instrumental")})
    r["counts"] = api("POST", "/api/tags", {"action": "counts"}).get("tags")
    return r
def t_set_tag(a):
    paths = [_guard_path(p) for p in (a.get("paths") or [])]
    if a.get("folder"): _guard_path(a["folder"])
    if not paths and not a.get("folder"): raise ApiError("name the songs (paths) or an album folder to tag")
    return api("POST", "/api/tags", {"action": "set", "paths": paths, "folder": a.get("folder"), "tag": a["tag"], "on": a.get("on", True)})
def t_tag_lookup(a): return api("POST", "/api/tags", {"action": "lookup", "redo": bool(a.get("redo"))})


# ---- cassettes
def t_cassettes(a):
    cs = api("GET", "/api/devices").get("cassettes") or []
    if not a.get("with_songs"):
        for c in cs: c.pop("songs_text", None)
    if a.get("id"): cs = [c for c in cs if c.get("id") == a["id"]]
    return {"cassettes": cs}
def t_save_cassette(a):
    if not a.get("id") and not (a.get("view") or a.get("query")): raise ApiError("fill the cassette from a view (view id) or a search (query)")
    body = {"action": "cassette-save", "id": a.get("id"), "name": a["name"]}
    if a.get("query"): body.update(query=_q(a), source_name=a.get("source_name") or "Search")
    elif a.get("view"): body["view"] = a["view"]
    for k in ("color", "tags", "note", "made_by"):
        if k in a: body[k] = a[k]
    return api("POST", "/api/devices", body)
def t_quick_options(a):
    r = api("POST", "/api/devices", {"action": "cassette-quick-options"})
    n = int(a.get("limit", 100))
    return {k: (v[:n] if isinstance(v, list) else v) for k, v in r.items()} | {"note": "first %d of each list" % n}
def t_quick_preview(a): return api("POST", "/api/devices", {"action": "cassette-quick-preview", "kind": a["kind"], "value": a["value"]})
def t_quick_make(a): return api("POST", "/api/devices", {"action": "cassette-quick", "kind": a["kind"], "value": a["value"], "name": a.get("name"), "color": a.get("color")})
def t_cassette_history(a):
    if a.get("v") is not None: return api("POST", "/api/devices", {"action": "cassette-version", "id": a["id"], "v": a["v"]})
    return api("POST", "/api/devices", {"action": "cassette-history", "id": a["id"]})
def t_cassette_restore(a): return api("POST", "/api/devices", {"action": "cassette-restore", "id": a["id"], "v": a["v"]})
def t_cassette_tags(a): return api("POST", "/api/devices", {"action": "cassette-tags", "id": a["id"], "tags": a["tags"]})
def t_cassette_playlists(a):
    for p in a["playlists"]:
        for x in p.get("paths") or []: _guard_path(x)
    return api("POST", "/api/devices", {"action": "cassette-playlists", "id": a["id"], "playlists": a["playlists"]})
def t_cassette_follow(a): return api("POST", "/api/devices", {"action": "cassette-follow", "id": a["id"]})
def t_cassette_read(a): return api("POST", "/api/devices", {"action": "cassette-read", "text": a["code"]})


# ---- devices (writing to a device only ever happens in sync_device, and only with user_asked: true)
def t_device_cassettes(a):
    dev = next((d for d in api("GET", "/api/devices").get("devices") or [] if d.get("id") == a["id"]), None)
    if not dev: raise ApiError("no such device")
    slots = [s for s in dev.get("cassettes") or [] if s.get("id") not in set(a.get("remove") or [])]
    for cid in a.get("add") or []:
        if not any(s.get("id") == cid for s in slots): slots.append({"id": cid})
    return api("POST", "/api/devices", {"action": "device-cassettes", "id": a["id"], "cassettes": slots})
def t_device_fit(a): return api("POST", "/api/devices", {"action": "fit-report", "id": a["id"]})
def t_device_stop(a): return api("POST", "/api/devices", {"action": "sync-stop", "id": _ids(a["id"])})
def t_device_eject(a): return api("POST", "/api/devices", {"action": "eject", "id": _ids(a["id"])})
def t_device_rescue(a):
    return api("POST", "/api/devices", {"action": "rescue", "id": a["id"], "which": a.get("which", "at_risk"), "rels": a.get("rels")})


# ---- media servers
def t_servers(a): return api("GET", "/api/servers", params={"force": "1"} if a.get("force") else None)
def t_server_refresh(a): return api("POST", "/api/servers", {"action": "refresh", "id": a["id"], "library": a.get("library")})


# ---- disc station (read and look-ups only; the station itself is never started, stopped or driven)
def t_disc_history(a): return api("GET", "/api/disc-history", params={"id": _guard_disc(a["id"])})
def t_disc_info(a): return api("GET", "/api/discinfo", params={"id": _guard_disc(a["id"])})
def t_disc_search(a):
    return api("GET", "/api/disc-search", params={"id": _guard_disc(a["id"]), "artist": a.get("artist", ""), "album": a.get("album", "")})
def t_disc_fingerprint(a):
    did = _guard_disc(a["id"])
    if a.get("per_track"): return api("POST", "/api/disc", {"action": "identify-tracks", "id": did, "tracks": a.get("tracks") or []})
    return api("POST", "/api/disc", {"action": "fingerprint", "id": did})
def t_needs_you(a):
    r = api("GET", "/api/review", params={"fresh": "1"})
    hide = set() if _nsfw_ok() else _nsfw_discs()
    items = r.get("items") or []
    keep = [x for x in items if x.get("id") not in hide]
    r["items"] = keep
    if len(keep) < len(items): r["hidden"] = "%d NSFW items not shown (your setting)" % (len(items) - len(keep))
    r["hint"] = "Accepting, hiding, approving and filing are done by the user in the app (Needs you page)."
    return r


# ---- import, sources and plans (MCP only proposes: scan + plan; approving and copying stay in the app)
def t_imports(a): return api("GET", "/api/imports")
def t_scan_source(a):
    return api("POST", "/api/scan", {"name": a["name"], "path": a["path"], "include": a.get("include") or [], "nsfw": a.get("nsfw_folders") or []})
def t_plan_source(a):
    cmd = a.get("cmd", "plan")
    if cmd not in ("plan", "report", "dry-run", "fingerprint", "retag-preview"):
        raise ApiError("assistants may only plan, report, dry-run, fingerprint or preview tags; approving and copying are done in the app")
    return api("POST", "/api/run", {"cmd": cmd, "source": a["source"]})
def t_plan_summary(a): return {"summary": api("GET", "/api/summary", params={"source": a["source"]}), "groups": api("GET", "/api/plan-groups", params={"source": a["source"]}).get("groups")}
def t_plan_rows(a):
    p = {k: a[k] for k in ("source", "action", "category", "confidence", "status", "q") if a.get(k)}
    p.update(offset=a.get("offset", 0), limit=min(int(a.get("limit", 100)), 500))
    r = api("GET", "/api/plan", params=p)
    if not _nsfw_ok():
        rows = r.get("rows") or []
        keep = [x for x in rows if not x.get("nsfw") and not (x.get("category") or "").startswith("nsfw")]
        if len(keep) < len(rows): keep.append({"hidden": "%d NSFW rows not shown (your setting)" % (len(rows) - len(keep))})
        r["rows"] = keep
    return r
def t_plan_report(a):
    md = api("GET", "/api/report", params={"source": a["source"]}).get("markdown") or ""
    return {"markdown": "\n".join(_clean_lines(md.splitlines()))[:60000]}
def t_fp_matches(a): return api("GET", "/api/fp", params={"source": a["source"]})


# ---- identify & complete albums
def t_unknown_songs(a): return api("GET", "/api/unknown-songs", params={"folder": _guard_path(a.get("folder", ""))} if a.get("folder") else None)
def t_identify_listen(a):
    p = _guard_path(a["path"])
    if a.get("results_only"): return api("POST", "/api/identify", {"action": "results", "path": p})
    return api("POST", "/api/identify", {"action": "listen", "path": p, "files": a.get("files") or []})
def t_floating_songs(a): return api("GET", "/api/tidy", params={"source": a["source"]} if a.get("source") else None)
def t_incomplete(a): return api("GET", "/api/complete", params={"folder": _guard_path(a["folder"])} if a.get("folder") else None)
def t_link_tracklist(a):
    return api("POST", "/api/complete", {"action": "link", "folder": _guard_path(a["folder"]), "artist": a.get("artist", ""), "album": a["album"], "n": a.get("n", 0)})
def t_store_check(a):
    if a.get("status_only"): return api("POST", "/api/complete", {"action": "store-job", "folder": _guard_path(a["folder"])})
    return api("POST", "/api/complete", {"action": "store", "folder": _guard_path(a["folder"])})


# ---- re-buy & ownership
def t_rebuy_carts(a): return api("GET", "/api/rebuy-carts")
def t_rebuy_check(a): return api("POST", "/api/rebuy", {"action": "check", "ids": a.get("ids"), "only_unchecked": a.get("only_unchecked", True), "all_albums": bool(a.get("all_albums"))})
def t_rebuy_mark(a): return api("POST", "/api/rebuy", {"action": "mark", "id": _guard_path(a["id"]), "value": a.get("value", "")})
def t_ownership(a): return api("GET", "/api/ownership")
def t_ownership_check(a): return api("POST", "/api/ownership", {"action": "check", "all": bool(a.get("all")), "ids": a.get("ids")})
def t_ownership_answer(a): return api("POST", "/api/ownership", {"action": "answer", "folder": _guard_path(a["folder"]), "service": a["service"], "state": a.get("state", "")})


# ---- lost & damaged discs, virtual CDs
def t_lost_disc(a):
    d = next((x for x in api("GET", "/api/lost").get("discs") or [] if x.get("id") == a["id"]), None)
    if not d: raise ApiError("no such lost disc")
    d.pop("results", None)
    return d
def t_lost_check(a): return api("POST", "/api/lost", {"action": "check", "id": a["id"], "missing": bool(a.get("only_missing"))})
def t_lost_mark(a): return api("POST", "/api/lost", {"action": "mark", "id": a["id"], "n": int(a["n"]), "value": a.get("value")})
def t_lost_rescan(a): return api("POST", "/api/lost", {"action": "rescan", "id": a.get("id")})
def t_virtual_cd(a): return api("POST", "/api/lost", {"action": "virtual-build", "id": a["id"]})
def t_lost_playlist(a): return api("POST", "/api/lost", {"action": "apple-playlist", "id": a["id"]})


# ---- insights, jobs, backups, integrations, mirror extras
def t_health(a): return api("GET", "/api/health")
def t_recent(a): return api("GET", "/api/recent", params={"days": a.get("days", 30)})
def t_jobs(a):
    js = api("GET", "/api/jobs")
    if not a.get("all"): js = [j for j in js if j.get("running")] + [j for j in js if not j.get("running")][: int(a.get("limit", 10))]
    for j in js:
        j["log"] = _clean_lines(j.get("log") or [])
        if not _nsfw_ok() and re.search(r"nsfw", str(j.get("result") or ""), re.I): j["result"] = "(hidden: mentions NSFW items)"
    return {"jobs": js}
def t_backups(a): return api("GET", "/api/appdata")
def t_check_backup(a): return api("POST", "/api/appdata", {"action": "check", "backup": a["backup"]})
def t_make_backup(a): return api("POST", "/api/appdata", {"action": "backup", "dest": a["dest"]})
def t_integrations(a): return api("GET", "/api/integrations")
def t_mirror_plan(a): return api("POST", "/api/mirror", {"action": "plan", "id": a["id"]})
def t_mirror_job(a): return api("GET", "/api/mirrorjob", params={"id": a["id"]})
def t_mirror_stop(a): return api("POST", "/api/mirror", {"action": "stop", "id": a["id"]})


_STR, _INT, _BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
_LIST = {"type": "array", "items": {"type": "string"}}
_PATH = {"type": "string", "description": "path inside the archive, e.g. Music/CD/Artist/2001 - Album (from search_media or library_albums)"}
_DISC = {"type": "string", "description": "disc id, e.g. CD-0011"}
TOOLS += [
 # library: browse, play, open
 ("album_tracks", False, t_album_tracks, "One album folder's songs from the index: titles, lengths, format, favorites, better copies elsewhere, and whether it's complete.", S({"path": _PATH}, ["path"])),
 ("play_queue", False, t_play_queue, "What would play for an album folder or a single file, in track order (best copy of each song). Read-only.", S({"path": _PATH}, ["path"])),
 ("open_on_mac", False, t_open_on_mac, "Open an archive file in its Mac app (Music, QuickTime, VLC…) or show it in Finder. Only reads the file.",
  S({"path": _PATH, "how": {"enum": ["open", "reveal"], "default": "open"}}, ["path"])),
 ("browse_gallery", False, t_gallery, "Photos and home videos: filter by type, words, year, month, extension, favorites.",
  S({"type": {"enum": ["photo", "video"], "default": "photo"}, "q": _STR, "year": _STR, "month": _STR, "ext": _STR, "sort": {"enum": ["new", "old", "name", "size"]}, "fav": _BOOL,
     "nsfw": {"type": "boolean", "description": "the NSFW tab (only if the user allowed assistants to see NSFW)"}, "limit": _INT, "offset": _INT})),
 ("list_favorites", False, t_favorites, "Favorite files, optionally under a folder prefix.", S({"prefix": _STR, "limit": {"type": "integer", "default": 500}})),
 ("share_info", False, t_share_info, "Info and open-in links (Apple Music, Spotify…) for an album, song or film — never the file itself. Private items can't be shared.",
  S({"kind": {"enum": ["album", "track", "movie"]}, "path": _PATH, "lookup": {"type": "boolean", "description": "look the links up online now"}}, ["kind", "path"])),
 ("library_index_state", False, t_library_state, "Whether the search index is being rebuilt and how far it got.", S({})),
 ("player_eq", False, t_player_eq, "The player's ear adjustment / EQ settings and saved presets (read-only).", S({})),
 # find & select
 ("resolve_picked_songs", False, t_resolve_picked, "Turn picked search rows (album or song keys) into the songs they stand for — the 'Picked' basket. NSFW left out. Read-only.",
  S({"query": QUERY, "keys": {**_LIST, "description": "row keys from search_media"}}, ["keys"])),
 ("search_fit", False, t_search_fit, "Which devices a search would fit on, and how full they'd be.", S({"query": QUERY}, ["query"])),
 ("view_streaming_only", False, t_view_streaming, "Songs a View wants that you only have on a streaming service (from lost/damaged discs); never copied to devices.", S({"view": _STR}, ["view"])),
 # tags
 ("song_tags", False, t_tags, "Song tags (e.g. instrumental): albums to review for one tag, plus counts of every tag.", S({"tag": {"type": "string", "default": "instrumental"}})),
 ("set_song_tag", True, t_set_tag, "Turn a tag on or off for songs the user picked (paths) or a whole album folder. Only the app's tag list changes, never the music files.",
  S({"tag": _STR, "paths": _LIST, "folder": _PATH, "on": {"type": "boolean", "default": True}}, ["tag"])),
 ("lookup_song_tags", True, t_tag_lookup, "Look up genre/mood tags for albums online (MusicBrainz) in the background. Changes only the app's tag list.", S({"redo": _BOOL})),
 # cassettes
 ("list_cassettes", False, t_cassettes, "Cassettes: named, self-updating song lists from a View or a search, with size, tags, versions and the devices carrying them.",
  S({"id": _STR, "with_songs": {"type": "boolean", "description": "include each cassette's song list (titles · artist · album)"}})),
 ("save_cassette", True, t_save_cassette, "Make or change a cassette from a View or a search. Nothing is copied anywhere; devices pick it up at their next sync.",
  S({"id": {"type": "string", "description": "existing cassette id (CS-0001) to change"}, "name": _STR, "view": {"type": "string", "description": "view id"}, "query": QUERY,
     "source_name": _STR, "color": _STR, "tags": _LIST, "note": _STR, "made_by": _STR}, ["name"])),
 ("quick_cassette_options", False, t_quick_options, "What a quick cassette can be made from: artists, albums and tags with song counts.", S({"limit": {"type": "integer", "default": 100}})),
 ("quick_cassette_preview", False, t_quick_preview, "Preview a quick cassette (an artist, album folder or tag) without making it.",
  S({"kind": {"enum": ["artist", "album", "tag"]}, "value": _STR}, ["kind", "value"])),
 ("make_quick_cassette", True, t_quick_make, "Make a quick cassette from an artist, album folder or tag.",
  S({"kind": {"enum": ["artist", "album", "tag"]}, "value": _STR, "name": _STR, "color": _STR}, ["kind", "value"])),
 ("cassette_history", False, t_cassette_history, "A cassette's versions (every change is kept), or one version's songs when v is given.", S({"id": _STR, "v": _INT}, ["id"])),
 ("restore_cassette_version", True, t_cassette_restore, "Put a cassette back to an earlier version (the current one is kept in its history).", S({"id": _STR, "v": _INT}, ["id", "v"])),
 ("set_cassette_tags", True, t_cassette_tags, "Set a cassette's tags.", S({"id": _STR, "tags": _LIST}, ["id", "tags"])),
 ("set_cassette_playlists", True, t_cassette_playlists, "Smaller playlists inside a cassette, from songs the user picked: [{name, paths:[…]}]. Replaces the cassette's playlist list.",
  S({"id": _STR, "playlists": {"type": "array", "items": {"type": "object", "properties": {"id": _STR, "name": _STR, "paths": _LIST}, "required": ["name", "paths"]}}}, ["id", "playlists"])),
 ("follow_cassette_source", True, t_cassette_follow, "Let a cassette follow its View/search again after it was pinned to a version.", S({"id": _STR}, ["id"])),
 ("read_cassette_code", False, t_cassette_read, "Read a shared cassette code (text starting ARK1:) and show what's on it. Saves nothing.", S({"code": _STR}, ["code"])),
 # devices
 ("set_device_cassettes", True, t_device_cassettes, "Add or remove cassettes on a device's list. Nothing is written to the device until the user (or sync_device) syncs it.",
  S({"id": {"type": "string", "description": "device id from list_devices"}, "add": {**_LIST, "description": "cassette ids the user picked"}, "remove": _LIST}, ["id"])),
 ("device_fit_report", False, t_device_fit, "What would go on a device now, per cassette, and what's left out (works unplugged).", S({"id": _STR}, ["id"])),
 ("stop_device_sync", True, t_device_stop, "Stop a running device sync (files already copied stay).", S({"id": {"type": ["string", "array"]}}, ["id"])),
 ("eject_device", True, t_device_eject, "Eject plugged-in devices safely.", S({"id": {"type": ["string", "array"]}}, ["id"])),
 ("rescue_from_device", True, t_device_rescue, "Copy songs FROM a device back INTO the archive (Music/_From devices/…), checksum-verified. Nothing on the device changes.",
  S({"id": _STR, "which": {"enum": ["at_risk", "foreign"], "default": "at_risk"}, "rels": {**_LIST, "description": "only these device paths (from preview_device_sync)"}}, ["id"])),
 # media servers
 ("list_media_servers", False, t_servers, "Plex / Jellyfin / Navidrome servers: reachable or not, their libraries and whether NSFW is kept out (tokens never shown).", S({"force": _BOOL})),
 ("refresh_media_server", True, t_server_refresh, "Ask a media server to rescan its libraries (or one library).", S({"id": _STR, "library": _STR}, ["id"])),
 # disc station
 ("disc_history", False, t_disc_history, "One disc's outcome: tracks filed / unreadable, or what its plan did; decisions made; how to finish.", S({"id": _DISC}, ["id"])),
 ("disc_info", False, t_disc_info, "What the Name-this-disc dialog shows: track lengths from the TOC, current file names, online candidates.", S({"id": _DISC}, ["id"])),
 ("search_disc_online", False, t_disc_search, "Search Deezer, iTunes and MusicBrainz by artist/album and score hits against a disc's track lengths. Files nothing.",
  S({"id": _DISC, "artist": _STR, "album": _STR}, ["id"])),
 ("fingerprint_disc", False, t_disc_fingerprint, "Recognise a ripped disc by sound (AcoustID): the whole disc, or each track on its own (per_track) for mixes and burned discs. Changes no music.",
  S({"id": _DISC, "per_track": _BOOL, "tracks": {"type": "array", "items": {"type": "integer"}}}, ["id"])),
 ("needs_you", False, t_needs_you, "Everything waiting on the user: discs to name or fix, songs to identify, copies to approve, lost-disc tracks to check.", S({})),
 # import, sources, plans
 ("list_imports", False, t_imports, "Imports made from the Import page and what happened to each.", S({})),
 ("scan_source", True, t_scan_source, "Register a folder or drive as a source and scan it (reads only; the source is never changed). Then plan_source makes a copy plan for the user to approve in the app.",
  S({"name": {"type": "string", "description": "short source name, no slashes"}, "path": _STR, "include": _LIST, "nsfw_folders": {**_LIST, "description": "folders to treat as NSFW"}}, ["name", "path"])),
 ("plan_source", True, t_plan_source, "Plan a scanned source (proposals only), write its report, do a dry run, fingerprint its songs or preview tag fixes. Approving and copying are done by the user in the app.",
  S({"source": _STR, "cmd": {"enum": ["plan", "report", "dry-run", "fingerprint", "retag-preview"], "default": "plan"}}, ["source"])),
 ("plan_summary", False, t_plan_summary, "A source's plan in numbers (by action, category, status) and grouped by destination folder.", S({"source": _STR}, ["source"])),
 ("plan_rows", False, t_plan_rows, "A source's planned files with destination, reason and confidence. Filter by action, category, confidence, status or words.",
  S({"source": _STR, "action": {"enum": ["copy", "dup", "skip"]}, "category": _STR, "confidence": {"enum": ["high", "low"]}, "status": {"enum": ["pending", "approved", "done", "error"]},
     "q": _STR, "limit": _INT, "offset": _INT}, ["source"])),
 ("plan_report", False, t_plan_report, "A source's written plan report (Markdown).", S({"source": _STR}, ["source"])),
 ("fingerprint_matches", False, t_fp_matches, "Albums in a source recognised by sound (AcoustID) and how well they matched. Accepting matches is done in the app.", S({"source": _STR}, ["source"])),
 # identify & complete albums
 ("unknown_songs", False, t_unknown_songs, "Songs nobody has named yet (Unknown artist, 'Track 7'), grouped by folder, with earlier listening results.", S({"folder": _PATH})),
 ("identify_songs", False, t_identify_listen, "Recognise the songs in one archive folder by sound (AcoustID); results are kept for the Identify page. Nothing is written to the music. Applying names is done in the app.",
  S({"path": _PATH, "files": {**_LIST, "description": "only these file names"}, "results_only": {"type": "boolean", "description": "just show the last results"}}, ["path"])),
 ("floating_songs_preview", False, t_floating_songs, "Songs with no album (Unknown album) from data discs waiting to be filed under their artists: where each would go (nothing moves; filing is done in the app).", S({"source": _STR})),
 ("incomplete_albums", False, t_incomplete, "Albums with ghost songs (tracks the album has that the archive doesn't), or one album's status.", S({"folder": _PATH})),
 ("link_album_tracklist", True, t_link_tracklist, "Tell the app which released album a folder is, so its full track list (and ghost songs) can be shown. Changes no music.",
  S({"folder": _PATH, "artist": _STR, "album": _STR, "n": {"type": "integer", "description": "number of tracks, as a hint"}}, ["folder", "album"])),
 ("check_album_in_store", True, t_store_check, "Look an album's ghost songs up on Apple Music / iTunes in the background (about 3 s a song).", S({"folder": _PATH, "status_only": _BOOL}, ["folder"])),
 # re-buy & ownership
 ("rebuy_carts", False, t_rebuy_carts, "Re-buy shopping lists per store for low-quality albums (links only — nothing is bought).", S({})),
 ("rebuy_check_stores", True, t_rebuy_check, "Look re-buy albums up in the stores (prices, hi-res availability). Buys nothing.",
  S({"ids": _LIST, "only_unchecked": {"type": "boolean", "default": True}, "all_albums": _BOOL})),
 ("rebuy_mark", True, t_rebuy_mark, "Record what the user said about a re-buy album (e.g. bought, skip, keep); empty value undoes it.", S({"id": _STR, "value": _STR}, ["id"])),
 ("ownership_status", False, t_ownership, "Which albums you own on disc, as files, or only through a subscription; which subscriptions are set.", S({})),
 ("ownership_check", True, t_ownership_check, "Check which albums your subscriptions cover (background look-up).", S({"all": _BOOL, "ids": _LIST})),
 ("ownership_answer", True, t_ownership_answer, "Record the user's answer for one album on one service (e.g. it's there / not there).",
  S({"folder": _PATH, "service": _STR, "state": _STR}, ["folder", "service"])),
 # lost & damaged, virtual CDs
 ("lost_disc_detail", False, t_lost_disc, "One lost/damaged disc: its tracks and where each was found again (archive, store, subscription), virtual CD state.", S({"id": _STR}, ["id"])),
 ("lost_disc_check", True, t_lost_check, "Look a lost disc's tracks up in the archive and online again (background).", S({"id": _STR, "only_missing": _BOOL}, ["id"])),
 ("lost_disc_mark_track", True, t_lost_mark, "Record what the user said about one track of a lost disc (e.g. have, bought, skip); no value undoes it.",
  S({"id": _STR, "n": _INT, "value": _STR}, ["id", "n"])),
 ("lost_discs_rescan", True, t_lost_rescan, "Look for lost-disc tracks in the archive again (one disc or all) and refresh built virtual CDs.", S({"id": _STR})),
 ("build_virtual_cd", True, t_virtual_cd, "Build a lost disc's virtual CD: a folder of links to the tracks found in the archive. Copies nothing.", S({"id": _STR}, ["id"])),
 ("lost_disc_music_playlist", True, t_lost_playlist, "Make or refresh a Music.app playlist with a lost disc's tracks (only songs already in the Music library can be added; the rest are listed back).",
  S({"id": _STR}, ["id"])),
 # insights, jobs, backups, integrations, mirror
 ("health", False, t_health, "Is everything OK: disc station running, archive space, missing tools, last mirror check.", S({})),
 ("recently_added", False, t_recent, "What came into the archive lately: disc rips and copy runs, newest first (NSFW only counted).", S({"days": {"type": "integer", "default": 30}})),
 ("list_jobs", False, t_jobs, "Running and recent jobs (scans, plans, copies, look-ups) with the end of their logs.", S({"all": _BOOL, "limit": {"type": "integer", "default": 10}})),
 ("backups_info", False, t_backups, "Where the app's data lives, its size, and the backups made so far.", S({})),
 ("check_backup", False, t_check_backup, "Verify a backup of the app's data against its checksums. Reads only.", S({"backup": {"type": "string", "description": "backup folder path"}}, ["backup"])),
 ("make_backup", True, t_make_backup, "Back up the app's data (catalog, settings, logs) to a folder on another drive. Copies only, verified.", S({"dest": {"type": "string", "description": "parent folder for the backup"}}, ["dest"])),
 ("integrations_status", False, t_integrations, "Every outside service the app can use, whether it's on, what it is sent and what it's never sent.", S({})),
 ("preview_mirror", False, t_mirror_plan, "Work out what a mirror run would copy (background; read the result with mirror_job).", S({"id": _STR}, ["id"])),
 ("mirror_job", False, t_mirror_job, "Progress or result of a mirror run or preview.", S({"id": _STR}, ["id"])),
 ("stop_mirror", True, t_mirror_stop, "Stop a running mirror copy (files already copied stay, verified).", S({"id": _STR}, ["id"])),
]
BY = {t[0]: t for t in TOOLS}
DESTRUCTIVE = ("delete_view", "sync_device", "swap_device_view", "restore_cassette_version", "set_cassette_playlists", "set_device_cassettes")
INSTRUCTIONS = ("Arkstead: the user's personal archive of CDs, DVDs, photos and home videos. Guardrails: source drives are never changed; "
                "nothing in the archive is deleted; exports and device syncs only copy out (verified); Views are links only. "
                "NSFW items are hidden unless the user allowed them. Approving copy plans, changing rules/special handling and "
                "controlling the disc drive, deleting media, API keys and AI settings are not available to assistants — ask the user to do those in the app (http://127.0.0.1:8787).")


BACKLOG = os.path.join(SYSTEM, "UX-BACKLOG.md")
PROMPTS = [{"name": "what_needs_me", "description": "Check today's discs and tell me what needs me"}]
PROMPT_TEXT = {"what_needs_me": "Use disc_station_status and disc_log_evaluation to check the discs from today (and anything still needing a retry). "
               "Tell me in a short list which discs need me (to name, re-clean, retry, approve a plan) and why, newest first. Don't change anything."}


def resource_list():
    out = []
    try:
        for d in (api("GET", "/api/discs").get("discs") or [])[:30]:
            if d.get("nsfw") and not conf()["allow_nsfw"]: continue
            out.append({"uri": "arkstead://disc/%s/log" % d["id"], "name": "%s rip log" % d["id"], "mimeType": "text/plain",
                        "description": " · ".join(x for x in (d.get("artist"), d.get("album"), d.get("state")) if x)})
    except ApiError: pass
    if os.path.exists(BACKLOG):
        out.append({"uri": "arkstead://backlog", "name": "Arkstead backlog", "mimeType": "text/markdown", "description": "What's planned and what's done"})
    return out


def resource_read(uri):
    if uri == "arkstead://backlog":
        with open(BACKLOG, encoding="utf-8") as f: return {"uri": uri, "mimeType": "text/markdown", "text": f.read()}
    m = re.match(r"arkstead://disc/([A-Z]+-\d+)/log$", uri)
    if not m: raise ValueError("unknown resource")
    r = api("GET", "/api/disclog", params={"id": m.group(1)})
    if (r.get("disc") or {}).get("nsfw") and not conf()["allow_nsfw"]: raise ApiError("That disc is NSFW and hidden from assistants by your setting.")
    return {"uri": uri, "mimeType": "text/plain", "text": "\n".join(l.get("text", "") for l in r.get("lines", []))[:200000]}


def tool_list():
    c = conf()
    out = []
    for name, write, _, desc, schema in TOOLS:
        if write and not c["allow_writes"]: continue
        out.append({"name": name, "description": desc, "inputSchema": schema,
                    "annotations": {"readOnlyHint": not write, "destructiveHint": name in DESTRUCTIVE, "openWorldHint": False}})
    return out


def call(name, args):
    t = BY.get(name)
    if not t: raise ApiError("unknown tool %s" % name)
    if t[1] and not conf()["allow_writes"]:
        raise ApiError("Tools that change things are turned off in the app (AI & MCP page).")
    return scrub(t[2](args or {}))


# ---------------------------------------------------------------- JSON-RPC over stdio
def reply(i, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": i}
    if error: msg["error"] = error
    else: msg["result"] = result
    sys.stdout.write(json.dumps(msg, default=str, ensure_ascii=False) + "\n"); sys.stdout.flush()


def handle(m):
    meth, i, p = m.get("method"), m.get("id"), m.get("params") or {}
    if meth == "initialize":
        v = p.get("protocolVersion")
        return reply(i, {"protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {"listChanged": False}, "resources": {}, "prompts": {}},
                         "serverInfo": {"name": NAME, "title": "Arkstead", "version": VERSION}, "instructions": INSTRUCTIONS})
    if meth in ("notifications/initialized", "notifications/cancelled") or (i is None and meth.startswith("notifications/")): return
    if meth == "ping": return reply(i, {})
    if meth == "tools/list": return reply(i, {"tools": tool_list()})
    if meth == "resources/list": return reply(i, {"resources": resource_list()})
    if meth == "resources/read":
        try: return reply(i, {"contents": [resource_read(p.get("uri", ""))]})
        except (ApiError, ValueError, OSError) as e: return reply(i, error={"code": -32002, "message": str(e)})
    if meth == "prompts/list": return reply(i, {"prompts": PROMPTS})
    if meth == "prompts/get":
        pr = next((x for x in PROMPTS if x["name"] == p.get("name")), None)
        if not pr: return reply(i, error={"code": -32602, "message": "unknown prompt"})
        return reply(i, {"description": pr["description"], "messages": [{"role": "user", "content": {"type": "text", "text": PROMPT_TEXT[pr["name"]]}}]})
    if meth == "tools/call":
        name, args = p.get("name"), p.get("arguments") or {}
        try:
            res = call(name, args)
            text = json.dumps(res, default=str, ensure_ascii=False, indent=1)
            if len(text) > 60000: text = text[:60000] + "\n… (cut off — use limit/offset or a narrower query)"
            audit(name, args, True)
            return reply(i, {"content": [{"type": "text", "text": text}], "isError": False})
        except (ApiError, KeyError, ValueError) as e:
            msg = "missing argument: %s" % e if isinstance(e, KeyError) else str(e)
            audit(name, args, False, msg)
            return reply(i, {"content": [{"type": "text", "text": msg}], "isError": True})
    if i is not None: reply(i, error={"code": -32601, "message": "method not found: %s" % meth})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line: continue
        try: m = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "parse error"}); continue
        for x in (m if isinstance(m, list) else [m]):
            try: handle(x)
            except Exception as e:
                if x.get("id") is not None: reply(x.get("id"), error={"code": -32603, "message": str(e)})


if __name__ == "__main__":
    import paths as _p
    if not _p.CONFIGURED: sys.exit("Arkstead isn't set up yet: start server.py and open http://127.0.0.1:8787 to choose your archive folder.")
    if not _p.available(): sys.exit("Arkstead's data folder isn't available: %s (plug in that drive)" % _p.SYSTEM)
    main()

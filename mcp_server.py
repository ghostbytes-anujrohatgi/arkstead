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
NAME, VERSION = "arkstead", "1.0.0"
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
        if obj.get("nsfw") in (1, True) or any(isinstance(v, str) and NSFW_RE.search(v) for k, v in obj.items() if k in ("path", "folder", "dest", "dest_abs", "src_abs", "key", "top", "root")):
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
    "shelf": {"type": "array", "items": {"type": "string"}, "description": "e.g. Music/CD, Music/Hi-Res, Music/MP3, Photos/2014, Videos/Home"},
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
def t_swap(a): return api("POST", "/api/devices", {"action": "swap", "id": a["id"], "view": a["view"], "sync": a.get("sync_now", False)})
def t_mirror(a): return api("GET", "/api/mirror")
def t_mirror_run(a): return api("POST", "/api/mirror", {"action": "run", "id": a["id"]})
def t_mirror_verify(a): return api("POST", "/api/mirror", {"action": "verify", "id": a["id"], "n": a.get("n", 200)})
def t_devices(a): return api("GET", "/api/devices")
def t_device_plan(a): return api("POST", "/api/devices", {"action": "plan", "id": a["id"]})
def t_device_sync(a): return api("POST", "/api/devices", {"action": "sync", "id": a["id"]})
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
 ("library_albums", False, t_library, "List albums in the archive (artist, album, year, shelf CD/Hi-Res/MP3, quality tag, re-buy flag).", S({"shelf": {"enum": ["CD", "Hi-Res", "MP3"]}})),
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
 ("sync_device", True, t_device_sync, "Sync a plugged-in device from its View. Copies are verified; only files the archive put on the device are ever removed.", S({"id": {"type": "string"}}, ["id"])),
 ("swap_device_view", True, t_swap, "Point a device at a different View (quick swap). Nothing on the device changes until it syncs; sync_now syncs right away if it's plugged in.",
  S({"id": {"type": "string"}, "view": {"type": "string", "description": "view id from list_views"}, "sync_now": {"type": "boolean", "default": False}}, ["id", "view"])),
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
BY = {t[0]: t for t in TOOLS}
INSTRUCTIONS = ("Arkstead: the user's personal archive of CDs, DVDs, photos and home videos. Guardrails: source drives are never changed; "
                "nothing in the archive is deleted; exports and device syncs only copy out (verified); Views are links only. "
                "NSFW items are hidden unless the user allowed them. Approving copy plans, changing rules/special handling and "
                "controlling the disc drive are not available to assistants — ask the user to do those in the app (http://127.0.0.1:8787).")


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
                    "annotations": {"readOnlyHint": not write, "destructiveHint": name in ("delete_view", "sync_device", "swap_device_view"), "openWorldHint": False}})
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
    if not _p.available(): sys.exit("Arkstead's data folder isn't available: %s (plug in that drive)" % _p.SYSTEM)
    main()

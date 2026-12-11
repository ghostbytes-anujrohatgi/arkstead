"""Use Arkstead away from home: a real https address through the owner's own Tailscale network.

`tailscale serve` gives this Mac an https address on the owner's private tailnet (https://<mac>.<tailnet>.ts.net)
with a valid certificate, and passes requests on to Arkstead at 127.0.0.1. Phones need https for the microphone.

Requests that come through it are from other devices: server.py treats them like any other device on the
network (sign in with the owner passphrase, a listener PIN or a guest pass), never as the owner at the Mac.

Nothing here signs in to Tailscale, changes the owner's Tailscale account or its admin settings. Those are the
owner's to do; the card only shows the steps.
"""
import json, os, shutil, subprocess, threading, time

from paths import SYSTEM

APP = "/Applications/Tailscale.app"
APP_CLI = APP + "/Contents/MacOS/Tailscale"
SET_FILE = os.path.join(SYSTEM, "status", "_tailnet.json")
ADMIN_DNS = "https://login.tailscale.com/admin/dns"
_lock = threading.Lock()
_C = {"t": 0, "v": None}


def cli():
    if os.environ.get("ARKSTEAD_TAILSCALE_CLI"): return os.environ["ARKSTEAD_TAILSCALE_CLI"]      # tests: a stand-in
    if os.path.exists(APP_CLI): return APP_CLI
    return shutil.which("tailscale") or ""


def _run(args, timeout=8):
    c = cli()
    if not c: raise RuntimeError("Tailscale isn't installed on this Mac.")
    return subprocess.run([c] + args, capture_output=True, text=True, timeout=timeout)


def settings():
    try: d = json.load(open(SET_FILE))
    except Exception: d = {}
    return {"on": bool(d.get("on")), "host": str(d.get("host") or ""), "port": int(d.get("port") or 0)}


def _save(**kw):
    d = dict(settings(), **kw)
    os.makedirs(os.path.dirname(SET_FILE), exist_ok=True)
    tmp = SET_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f)
    os.replace(tmp, SET_FILE)
    _C["t"] = 0
    return d


def _serve_config():
    """Tailscale Serve's current setup, or {}."""
    try:
        r = _run(["serve", "status", "--json"])
        return json.loads(r.stdout or "{}") or {}
    except Exception:
        return {}


def _ours(cfg, host, port):
    """(https 443 on this name goes to Arkstead, something else already uses 443 on this name)."""
    web = (cfg.get("Web") or {})
    key = "%s:443" % host
    h = web.get(key) or {}
    want = ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port)
    proxies = [str(x.get("Proxy") or "") for x in (h.get("Handlers") or {}).values()]
    ours = any(p.rstrip("/") in want for p in proxies)
    tcp443 = "443" in {str(k) for k in (cfg.get("TCP") or {})}
    return ours, (tcp443 or bool(proxies)) and not ours


def status(port):
    """Everything the card needs, in steps the owner can follow."""
    s = settings()
    out = {"installed": os.path.isdir(APP) or bool(cli()), "cli": bool(cli()), "running": False, "signed_in": False,
           "magic_dns": False, "https_ready": False, "host": "", "url": None, "serving": False, "other_on_443": False,
           "on": s["on"], "admin_dns": ADMIN_DNS, "error": None}
    if not out["cli"]: return out
    try:
        st = json.loads(_run(["status", "--json"]).stdout or "{}")
    except Exception as e:
        out["error"] = "Tailscale didn't answer (%s). Open the Tailscale app on this Mac." % type(e).__name__
        return out
    be = st.get("BackendState") or ""
    out["running"] = be not in ("", "Stopped", "NoState")
    out["signed_in"] = be == "Running"
    out["magic_dns"] = bool((st.get("CurrentTailnet") or {}).get("MagicDNSEnabled"))
    host = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
    out["host"] = host if host.endswith(".ts.net") else ""
    out["https_ready"] = bool(st.get("CertDomains")) and bool(out["host"])
    if out["host"]:
        ours, other = _ours(_serve_config(), out["host"], port)
        out["serving"], out["other_on_443"] = ours, other
        if ours: out["url"] = "https://" + out["host"]
        if out["host"] != s["host"] or (ours != s["on"]):
            _save(host=out["host"], on=ours, port=port)     # turned on or off by hand in Terminal: follow it
            out["on"] = ours
    return out


def host():
    """This Mac's Tailscale https name, if Arkstead is served there (cached a minute). Used for the Host check."""
    if time.time() - _C["t"] < 60 and _C["v"] is not None: return _C["v"]
    s = settings()
    _C["v"] = s["host"] if s["on"] else ""
    _C["t"] = time.time()
    return _C["v"]


def secure_url():
    """https://<mac>.<tailnet>.ts.net when away-from-home is on, else None. Links and QR codes prefer it."""
    h = host()
    return ("https://" + h) if h else None


def turn_on(port):
    with _lock:
        st = status(port)
        if not st["cli"]: raise ValueError("Install the Tailscale app on this Mac first.")
        if not st["signed_in"]: raise ValueError("Open the Tailscale app on this Mac and sign in first.")
        if not st["https_ready"]:
            raise ValueError("Turn on HTTPS certificates for your tailnet first: Tailscale's admin page › DNS › HTTPS Certificates.")
        if st["serving"]: return st
        if st["other_on_443"]:
            raise ValueError("Something else on this Mac already uses Tailscale's https address. Arkstead won't replace it; "
                             "turn that off in Terminal (tailscale serve status) if you want Arkstead there instead.")
        r = _run(["serve", "--bg", "--yes", "--https=443", "http://127.0.0.1:%d" % port], timeout=40)
        if r.returncode != 0:
            r2 = _run(["serve", "--bg", "--https=443", "http://127.0.0.1:%d" % port], timeout=40)    # older Tailscale: no --yes
            if r2.returncode != 0:
                msg = (r2.stderr or r2.stdout or r.stderr or "").strip().splitlines()
                raise ValueError("Tailscale said: " + (msg[-1] if msg else "it couldn't start"))
        _save(on=True, host=st["host"], port=port)
        return status(port)


def turn_off(port):
    with _lock:
        st = status(port)
        if st["serving"]:
            r = _run(["serve", "--https=443", "off"], timeout=20)
            if r.returncode != 0:
                msg = (r.stderr or r.stdout or "").strip().splitlines()
                raise ValueError("Tailscale said: " + (msg[-1] if msg else "it couldn't stop"))
        _save(on=False, port=port)
        return status(port)

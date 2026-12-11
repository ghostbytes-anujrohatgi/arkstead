"""Secure address at home: Arkstead on https on the home Wi-Fi, with a real certificate on a name the owner owns.

Why: browsers only give a page microphones, passkeys and offline storage (service workers) on https or on
localhost. Phones open Arkstead over the home network on plain http, so karaoke mics on phones don't work there.
A certificate from Let's Encrypt on the owner's own name (for example music.example.com) is trusted by every phone
with nothing to install.

How, step by step (each step shows a check mark in Settings › Local network access › Secure address at home):
  name      the owner types a name they own and picks their DNS provider
  token     the owner types an API token for that provider; it's kept only here, owner-only (mode 600)
  address   the name's A record points at this Mac's home-network address, set through the provider's API where
            Arkstead knows how (Cloudflare), or by hand. The name then only works at home, which is intended.
  dryrun    a test certificate from Let's Encrypt's staging service (DNS-01: nothing is opened to the internet)
  cert      the real certificate
  listener  https on port 443 (macOS lets apps use it without admin rights), or 8443 if 443 is taken
  home      a check that phones here can find the name: some routers drop DNS answers that point at a home
            address ("DNS rebinding protection"); then the card explains the router setting to change

The certificate tool is the open-source `lego` (Homebrew). It renews before expiry in the background.
Turning it off removes the token, the certificates and the DNS record Arkstead made.

Nothing here writes a token, a name or an address into a log: the log has the steps and lego's own words only, with
any token value blanked out.
"""
import datetime as dt
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

from paths import SYSTEM

DIR = os.path.join(SYSTEM, "homehttps")
SETTINGS = os.path.join(DIR, "settings.json")
SECRET = os.path.join(DIR, "secret.json")            # the provider token(s): mode 600, folder mode 700
LOG = os.path.join(DIR, "log.txt")
TEST = os.environ.get("ARKSTEAD_HOMEHTTPS_TEST") == "1"   # test servers instead of Let's Encrypt and the real DNS
RENEW_DAYS = 30
_lock = threading.RLock()
JOB = {"step": None, "running": False}               # what a setup or renewal is doing right now (Running now)

# DNS providers. "lego" is lego's name for it; "fields" are the environment variables lego reads.
# "auto_a": Arkstead can set the A record itself. For the others the owner adds it once by hand.
PROVIDERS = [
    {"id": "cloudflare", "name": "Cloudflare", "auto_a": True,
     "fields": [{"env": "CF_DNS_API_TOKEN", "label": "API token"}],
     "help": "Cloudflare › My Profile › API Tokens › Create Token › “Edit zone DNS”. Add the permission Zone › Zone › Read, and under Zone Resources pick only this domain."},
    {"id": "digitalocean", "name": "DigitalOcean", "fields": [{"env": "DO_AUTH_TOKEN", "label": "API token"}],
     "help": "DigitalOcean › API › Generate New Token, with read and write access to Domains only."},
    {"id": "porkbun", "name": "Porkbun", "fields": [{"env": "PORKBUN_API_KEY", "label": "API key"}, {"env": "PORKBUN_SECRET_API_KEY", "label": "Secret API key"}],
     "help": "Porkbun › Account › API Access, then turn on API access for this domain."},
    {"id": "desec", "name": "deSEC", "fields": [{"env": "DESEC_TOKEN", "label": "Token"}],
     "help": "deSEC › Token management › new token, limited to this domain."},
    {"id": "hetzner", "name": "Hetzner", "fields": [{"env": "HETZNER_API_TOKEN", "label": "API token"}],
     "help": "Hetzner Console › your project › Security › API tokens (read and write)."},
    {"id": "gandiv5", "name": "Gandi", "fields": [{"env": "GANDIV5_PERSONAL_ACCESS_TOKEN", "label": "Personal access token"}],
     "help": "Gandi › Organizations › Personal access tokens, with “Manage domain technical configurations” for this domain."},
    {"id": "godaddy", "name": "GoDaddy", "fields": [{"env": "GODADDY_API_KEY", "label": "API key"}, {"env": "GODADDY_API_SECRET", "label": "API secret"}],
     "help": "developer.godaddy.com › API Keys (Production)."},
    {"id": "namecheap", "name": "Namecheap", "fields": [{"env": "NAMECHEAP_API_USER", "label": "User name"}, {"env": "NAMECHEAP_API_KEY", "label": "API key"}],
     "help": "Namecheap › Profile › Tools › API Access; also add your home's public address to the allowed list there."},
    {"id": "linode", "name": "Linode / Akamai", "fields": [{"env": "LINODE_TOKEN", "label": "Personal access token"}],
     "help": "Linode › My Profile › API Tokens, Domains: read/write only."},
    {"id": "route53", "name": "Amazon Route 53", "fields": [{"env": "AWS_ACCESS_KEY_ID", "label": "Access key ID"}, {"env": "AWS_SECRET_ACCESS_KEY", "label": "Secret access key"}, {"env": "AWS_REGION", "label": "Region (e.g. us-east-1)", "plain": True}],
     "help": "AWS › IAM › a user whose policy allows route53:ChangeResourceRecordSets on this hosted zone only (and route53:ListHostedZonesByName, route53:GetChange)."},
    {"id": "other", "name": "Another provider (lego's list)", "other": True, "fields": [],
     "help": "lego knows over 150 DNS providers: go-acme.github.io/lego/dns. Type its code (e.g. ovh) and the settings it lists, one NAME=value per line."},
]
_BY_ID = {p["id"]: p for p in PROVIDERS}
STEPS = [("name", "Name and provider"), ("token", "Token saved on this Mac"), ("address", "The name points to this Mac"),
         ("dryrun", "Test certificate (Let's Encrypt staging)"), ("cert", "Real certificate"), ("listener", "Secure address open"),
         ("home", "Phones on this Wi-Fi can find it")]


# ---------------------------------------------------------------- settings and the token
def _now(): return dt.datetime.now().isoformat(timespec="seconds")


def _mkdir():
    os.makedirs(DIR, exist_ok=True)
    try: os.chmod(DIR, 0o700)
    except OSError: pass


def load():
    try:
        with open(SETTINGS) as f: return json.load(f)
    except Exception: return {}


def save(d):
    with _lock:
        _mkdir()
        tmp = SETTINGS + ".tmp"
        with open(tmp, "w") as f: json.dump(d, f, indent=1)
        os.replace(tmp, SETTINGS)


def update(**kw):
    with _lock:
        d = load(); d.update(kw); save(d); return d


def _secret():
    try:
        with open(SECRET) as f: return json.load(f).get("env") or {}
    except Exception: return {}


def _save_secret(env):
    _mkdir()
    tmp = SECRET + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump({"env": env}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SECRET)


def _scrub(text):
    """lego's output with every token value blanked out, before it goes anywhere."""
    for v in _secret().values():
        if v and len(v) >= 4: text = text.replace(v, "•••")
    return text


def log(line):
    _mkdir()
    with open(os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f: f.write("%s  %s\n" % (_now(), _scrub(line).rstrip()))
    try:
        if os.path.getsize(LOG) > 400_000:
            with open(LOG) as f: keep = f.readlines()[-2000:]
            with open(LOG, "w") as f: f.writelines(keep)
    except OSError: pass


def log_tail(n=40):
    try:
        with open(LOG) as f: return [x.rstrip("\n") for x in f.readlines()[-n:]]
    except Exception: return []


def _step_done(key, detail=""):
    with _lock:
        d = load(); st = d.setdefault("steps", {})
        st[key] = {"at": _now(), "detail": detail}
        d.pop("error", None); save(d)


def _step_clear(*keys):
    with _lock:
        d = load(); st = d.setdefault("steps", {})
        for k in keys: st.pop(k, None)
        save(d)


NAME_RX = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


def clean_name(name):
    n = (name or "").strip().lower().rstrip(".")
    n = re.sub(r"^https?://", "", n).split("/")[0].split(":")[0]
    if not NAME_RX.match(n): raise ValueError("Type a full name you own, like music.example.com.")
    if n.endswith((".local", ".localhost", ".test", ".invalid", ".home.arpa", ".lan", ".internal")) and not TEST:
        raise ValueError("That kind of name can't get a public certificate. Use a name on a domain you own.")
    return n


def configure(name, provider, fields, lego_code=None, other_env=None):
    """Save what the owner typed: the name, the provider and the token(s). Returns what was there before (for undo)."""
    name = clean_name(name)
    p = _BY_ID.get(provider)
    if not p or (p.get("test") and not TEST): raise ValueError("Pick your DNS provider from the list.")
    env = {}
    if p.get("other"):
        code = (lego_code or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,40}", code): raise ValueError("Type the provider's code from lego's list, like ovh.")
        for ln in (other_env or "").splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#"): continue
            k, sep, v = ln.partition("=")
            k = k.strip(); v = v.strip().strip('"').strip("'")
            if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,60}", k) or not v: raise ValueError("Each line should be NAME=value, like OVH_ENDPOINT=ovh-eu.")
            if k.startswith(("LEGO_", "PATH", "HOME", "DYLD_", "LD_")): raise ValueError("%s can't be set here." % k)
            env[k] = v
        if not env: raise ValueError("Type the settings lego lists for that provider, one NAME=value per line.")
    else:
        for f in p["fields"]:
            v = str((fields or {}).get(f["env"]) or "").strip()
            if not v: raise ValueError("Type the %s." % f["label"].lower())
            if len(v) > 400 or re.search(r"\s", v): raise ValueError("The %s doesn't look right: no spaces." % f["label"].lower())
            env[f["env"]] = v
        code = provider
    with _lock:
        before = load()
        if before.get("on") and before.get("name") != name:
            raise ValueError("Turn the secure address off first to change the name.")
        _save_secret(env)
        d = dict(before, name=name, provider=provider, lego=code, configured=_now(), steps={}, on=True)
        d.pop("error", None); d.pop("renew_error", None)
        save(d)
    _step_done("name", name)
    _step_done("token", ", ".join(f["label"] for f in p["fields"]) or "settings")
    log("set up for a name at %s (lego provider %s)" % (p["name"], code))
    return {"name": before.get("name"), "provider": before.get("provider")}


def provider_list():
    return [{k: v for k, v in p.items() if k in ("id", "name", "auto_a", "fields", "help", "other")} for p in PROVIDERS if not p.get("test") or TEST]


# ---------------------------------------------------------------- where the Mac is on the home network
def home_ip():
    """This Mac's IPv4 address on the home network (Wi-Fi or Ethernet), or None."""
    if TEST and os.environ.get("ARKSTEAD_HH_IP"): return os.environ["ARKSTEAD_HH_IP"]
    try:
        out = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"interface:\s*(\S+)", out)
        if m:
            ip = subprocess.run(["ipconfig", "getifaddr", m.group(1)], capture_output=True, text=True, timeout=3).stdout.strip()
            if ip and ipaddress.ip_address(ip).is_private: return ip
    except Exception: pass
    try:
        txt = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
        for ip in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", txt):
            a = ipaddress.ip_address(ip)
            if a.is_private and not a.is_loopback and not ip.startswith(("169.254.", "100.")): return ip
    except Exception: pass
    return None


# ---------------------------------------------------------------- DNS answers: the public one and the home router's
def _dig(name, server=None, rtype="A"):
    """Addresses for name (via `dig`, which asks the given server, or the router the Mac uses). None = no answer."""
    cmd = ["dig", "+short", "+time=3", "+tries=1"]
    if server:
        host, _, port = server.partition(":")
        cmd += ["@" + host] + (["-p", port] if port else [])
    cmd += [name, rtype]
    try: out = subprocess.run(cmd, capture_output=True, text=True, timeout=8).stdout
    except Exception: return None
    ips = [x for x in out.split() if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", x)]
    return ips


def _public_dns():
    return os.environ.get("ARKSTEAD_HH_PUBLIC_DNS") if TEST else "1.1.1.1"


def _home_dns():
    return os.environ.get("ARKSTEAD_HH_HOME_DNS") if TEST else None


def dns_check(name=None, ip=None):
    """What the world and the home router say about the name. state:
       ok        the router answers with this Mac's address: phones here will find it
       waiting   the public DNS doesn't have the record yet (it can take a few minutes)
       wrong     the public record points somewhere else (an old address?)
       rebind    the public DNS has it, but the router drops the answer: DNS rebinding protection"""
    d = load(); name = name or d.get("name"); ip = ip or home_ip()
    if not name: return {"state": "none"}
    pub = _dig(name, _public_dns())
    if TEST and os.environ.get("ARKSTEAD_HH_REBIND") == "1": home = []
    else: home = _dig(name, _home_dns())
    r = {"public": pub or [], "home": home or [], "ip": ip, "at": _now()}
    if pub is None and home is None: r["state"] = "unknown"
    elif ip and ip in (home or []): r["state"] = "ok"
    elif not pub: r["state"] = "waiting"
    elif ip and ip not in pub: r["state"] = "wrong"
    else: r["state"] = "rebind"
    return r


REBIND_HELP = ("Your router hides DNS answers that point at a home address (“DNS rebinding protection”), so phones here "
               "can't find the name. In the router's settings, either add the name to the exceptions of DNS rebinding "
               "protection (Fritz!Box: Home Network › Network › Network Settings › DNS Rebind Protection; OpenWrt: "
               "Network › DHCP and DNS › Rebind protection or Domain whitelist; pfSense/OPNsense: Unbound › Private "
               "Domains; UniFi and Asus: DNS rebind protection), or add a local DNS entry (sometimes called “host "
               "override” or “local DNS record”) that points the name at this Mac's address. Then press Check again.")


# ---------------------------------------------------------------- the provider's API, for the A record
def _cf_base():
    return (os.environ.get("ARKSTEAD_HH_CF_BASE") if TEST else None) or "https://api.cloudflare.com/client/v4"


def _cf(method, path, body=None):
    tok = _secret().get("CF_DNS_API_TOKEN") or ""
    req = urllib.request.Request(_cf_base() + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r: j = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try: j = json.loads(e.read() or b"{}")
        except Exception: j = {}
        msg = "; ".join(x.get("message", "") for x in j.get("errors") or []) or "HTTP %d" % e.code
        if e.code in (401, 403): msg = "Cloudflare didn't accept the token (%s). Check that it can edit DNS and read the zone for this domain." % msg
        raise RuntimeError(msg)
    except urllib.error.URLError as e:
        raise RuntimeError("Couldn't reach Cloudflare: %s" % e.reason)
    if not j.get("success", True): raise RuntimeError("; ".join(x.get("message", "") for x in j.get("errors") or []) or "Cloudflare said no")
    return j.get("result")


def _cf_zone(name):
    parts = name.split(".")
    for i in range(len(parts) - 1):
        z = ".".join(parts[i:])
        res = _cf("GET", "/zones?name=%s" % z)
        if res: return res[0]["id"], z
    raise RuntimeError("Cloudflare doesn't show this domain to the token. Give the token Zone › Zone › Read and DNS › Edit for the domain.")


def set_a_record(name, ip):
    """Point the name at ip through the provider (Cloudflare). Returns (done, detail). Remembers what was there, so
    turning the secure address off puts it back."""
    d = load()
    if not _BY_ID.get(d.get("provider") or "", {}).get("auto_a"):
        got = _dig(name, _public_dns()) or []
        if ip in got: return True, "%s → %s" % (name, ip)
        return False, "manual"
    zid, zone = _cf_zone(name)
    recs = _cf("GET", "/zones/%s/dns_records?type=A&name=%s" % (zid, name)) or []
    rec = {"type": "A", "name": name, "content": ip, "ttl": 300, "proxied": False,
           "comment": "Arkstead: secure address at home (points at the Mac on the home network)"}
    if recs:
        r0 = recs[0]
        if "a_before" not in d: update(a_before={"content": r0.get("content"), "id": r0["id"]})
        if r0.get("content") != ip or r0.get("proxied"):
            _cf("PUT", "/zones/%s/dns_records/%s" % (zid, r0["id"]), rec)
        rid = r0["id"]
    else:
        rid = _cf("POST", "/zones/%s/dns_records" % zid, rec)["id"]
        if "a_before" not in load(): update(a_before=None)
    update(a_record={"zone": zid, "id": rid}, last_ip=ip)
    log("A record set through the provider's API")
    return True, "%s → %s" % (name, ip)


def remove_a_record():
    """Put the A record back as it was before Arkstead (or remove the one Arkstead made)."""
    d = load(); a = d.get("a_record")
    if not a or d.get("provider") != "cloudflare": return None
    before = d.get("a_before")
    try:
        if before and before.get("content"):
            _cf("PATCH", "/zones/%s/dns_records/%s" % (a["zone"], a["id"]), {"content": before["content"]})
            return "the DNS record is back to what it was before"
        _cf("DELETE", "/zones/%s/dns_records/%s" % (a["zone"], a["id"]))
        return "the DNS record Arkstead made was removed"
    except Exception as e:
        return "the DNS record couldn't be removed (%s): remove it at Cloudflare if you like" % e


def verify_token():
    """A quick look at whether the provider takes the token (Cloudflare only; the others show it when asked for a certificate)."""
    d = load()
    if d.get("provider") != "cloudflare": return None
    _cf_zone(d["name"])
    return True


# ---------------------------------------------------------------- the certificate (lego, DNS-01)
def lego_bin():
    return shutil.which("lego", path="/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", ""))


def ensure_lego():
    if lego_bin(): return lego_bin()
    brew = shutil.which("brew", path="/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", ""))
    if not brew: raise RuntimeError("The certificate tool lego isn't installed, and Homebrew isn't there to install it. Install Homebrew (brew.sh), then try again.")
    JOB["step"] = "Installing the certificate tool (lego, open source)"
    log("installing lego with Homebrew")
    p = subprocess.run([brew, "install", "lego"], capture_output=True, text=True, timeout=900)
    log(p.stdout[-800:] + p.stderr[-800:])
    if not lego_bin(): raise RuntimeError("Installing lego didn't work: %s" % (p.stderr.strip().splitlines() or ["unknown error"])[-1])
    return lego_bin()


def _server(stage):
    if TEST: return os.environ.get("ARKSTEAD_HH_ACME") or "https://localhost:14000/dir"
    return "letsencrypt-staging" if stage == "staging" else "letsencrypt"


def _lego_dir(stage): return os.path.join(DIR, "lego-" + stage)


def cert_files(stage="live"):
    d = load(); n = d.get("name") or ""
    base = os.path.join(_lego_dir(stage), "certificates", n)
    return base + ".crt", base + ".key"


def cert_info(stage="live"):
    crt, key = cert_files(stage)
    if not (os.path.exists(crt) and os.path.exists(key)): return None
    try:
        out = subprocess.run(["openssl", "x509", "-noout", "-startdate", "-enddate", "-issuer", "-in", crt], capture_output=True, text=True, timeout=5).stdout
        when = lambda k: (lambda m: dt.datetime.strptime(re.sub(r"\s+", " ", m.group(1).strip()), "%b %d %H:%M:%S %Y %Z") if m else None)(re.search(k + r"=(.+)", out))
        start, end = when("notBefore"), when("notAfter")
        iss = (re.search(r"issuer=(.+)", out) or [None, ""])[1].strip()
        org = (re.search(r"O\s*=\s*([^,/]+)", iss) or re.search(r"CN\s*=\s*([^,/]+)", iss) or [None, ""])[1].strip()
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        left = (end - now).total_seconds() / 86400 if end else None
        life = (end - start).total_seconds() / 86400 if end and start else 90
        return {"expires": end.isoformat(timespec="seconds") if end else None, "days_left": int(left) if left is not None else None,
                "renew_due": left is not None and left < min(RENEW_DAYS, life / 3), "issuer": org or iss[:60]}
    except Exception:
        return {"expires": None, "days_left": None, "issuer": ""}


def run_lego(stage, renew=False, force=False):
    """Ask for (or renew) a certificate. Raises RuntimeError with lego's own last words if it fails."""
    d = load()
    exe = ensure_lego()
    env = dict(os.environ); env.update(_secret())
    env.update({"LEGO_PATH": _lego_dir(stage), "LEGO_DISABLE_CNAME_SUPPORT": "false"})
    if TEST:
        env["LEGO_CA_CERTIFICATES"] = os.environ.get("ARKSTEAD_HH_ACME_CA", "")
        if d.get("provider") == "cloudflare" and os.environ.get("ARKSTEAD_HH_CF_BASE"): env["CLOUDFLARE_BASE_URL"] = os.environ["ARKSTEAD_HH_CF_BASE"]
    os.makedirs(_lego_dir(stage), exist_ok=True)
    try: os.chmod(_lego_dir(stage), 0o700)
    except OSError: pass
    cmd = [exe, "--log.format", "text", "run", "--accept-tos", "--path", _lego_dir(stage), "--server", _server(stage),
           "--account-id", "arkstead", "--dns", d["lego"], "-d", d["name"], "--key-type", "EC256", "--no-random-sleep"]
    if force: cmd += ["--renew-force"]
    if TEST and os.environ.get("ARKSTEAD_HH_LEGO_RESOLVER"):
        cmd += ["--dns.resolvers", os.environ["ARKSTEAD_HH_LEGO_RESOLVER"], "--dns.propagation.disable-ans"]
    log("lego: asking %s for a certificate%s" % ("Let's Encrypt staging" if stage == "staging" else "Let's Encrypt", " (renewal)" if renew else ""))
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)
    out = _scrub((p.stdout or "") + (p.stderr or ""))
    for ln in out.splitlines()[-30:]: log("lego: " + ln)
    if p.returncode != 0:
        last = [ln for ln in out.splitlines() if ln.strip()]
        why = next((ln for ln in reversed(last) if re.search(r"error|fail|invalid|unauthor|denied|refused|timeout", ln, re.I)), last[-1] if last else "lego stopped")
        why = re.sub(r"^time=\S+\s+level=\S+\s+msg=", "", why).strip().strip('"')
        why = re.sub(r'^Error error="?', "", why).replace('\\"', '"')
        if "::" in why: why = why.split("::")[-1]                        # the CA's own words, without the codes
        why = why.strip(' ]"') or "lego stopped"
        raise RuntimeError(_plain(why))
    if not cert_info(stage): raise RuntimeError("lego finished but left no certificate")
    return cert_info(stage)


_PLAIN = [
    (r"rateLimited|too many", "Let's Encrypt says there have been too many tries for this name. Wait an hour, then try again."),
    (r"TXT record|incorrect TXT|unauthori[sz]ed.*DNS", "Let's Encrypt couldn't see the check record in DNS. The provider may be slow; try again in a few minutes."),
    (r"Invalid API|invalid token|Authentication|401|403|forbidden|not authorized|permission", "The DNS provider didn't accept the token. Check that it can edit this domain's DNS."),
    (r"could not find zone|start of authority|zone .*not found|no zone", "The DNS provider (or DNS) didn't answer about this domain. Check the token can see the domain, and that this Mac is online."),
    (r"timeout|time limit|propagation", "The check record didn't show up in DNS in time. Try again in a few minutes."),
    (r"no such host|dial tcp|connection refused|network is unreachable", "Couldn't reach the DNS provider or Let's Encrypt. Check that this Mac is online."),
]


def _plain(why):
    """lego's last words, with a plain sentence in front."""
    detail = re.sub(r"\s+", " ", why).strip()
    for rx, words in _PLAIN:
        if re.search(rx, detail, re.I):
            return "%s (lego: %s)" % (words, detail[:160] + ("…" if len(detail) > 160 else ""))
    return detail[:300]


# ---------------------------------------------------------------- the whole setup, and renewing
def run_setup(start_listener):
    """Every step after the token, in order. start_listener() opens the https listener and returns (url, error).
    Raises RuntimeError at the first step that can't finish (the card shows which and why)."""
    d = load()
    if not d.get("on") or not d.get("name"): raise RuntimeError("Nothing to set up: type a name and token first.")
    JOB.update(running=True)
    try:
        name = d["name"]
        _go("address", "Pointing the name at this Mac")
        ip = home_ip()
        if not ip: raise _Fail("address", "This Mac isn't on a home network right now (no Wi-Fi or Ethernet address).")
        if _BY_ID.get(d.get("provider"), {}).get("auto_a"):
            try: ok, det = set_a_record(name, ip)
            except RuntimeError as e: raise _Fail("address", str(e))
        else:
            ok, det = set_a_record(name, ip)
            if not ok:
                update(manual_a=ip)
                raise _Fail("address", "Add an A record for %s pointing to %s at %s (TTL 5 minutes is fine), then press Try again." % (name, ip, _BY_ID[d["provider"]]["name"]), manual=True)
            update(last_ip=ip)
        _step_done("address", det)
        if "dryrun" not in (load().get("steps") or {}):
            _go("dryrun", "Getting a test certificate from Let's Encrypt staging (a minute or two)")
            try: run_lego("staging")
            except RuntimeError as e: raise _Fail("dryrun", str(e))
            _step_done("dryrun", "staging certificate issued: the token and DNS work")
        _go("cert", "Getting the real certificate from Let's Encrypt")
        info = cert_info("live")
        if not info or info.get("renew_due"):
            try: info = run_lego("live", renew=bool(info))
            except RuntimeError as e: raise _Fail("cert", str(e))
        _step_done("cert", "from %s, good until %s" % (info.get("issuer") or "Let's Encrypt", (info.get("expires") or "")[:10]))
        update(renew_error=None)
        _go("listener", "Opening the secure address")
        url, err = start_listener()
        if err: raise _Fail("listener", err)
        _step_done("listener", url)
        _go("home", "Checking that phones on this Wi-Fi can find the name")
        r = None
        for _ in range(12):                               # a fresh record can take a minute to show up
            r = dns_check(name, ip)
            if r["state"] in ("ok", "rebind", "wrong"): break
            time.sleep(10 if not TEST else 0.5)
        update(dns=r)
        if r["state"] == "ok": _step_done("home", "the router answers with this Mac's address")
        elif r["state"] == "rebind": raise _Fail("home", REBIND_HELP.replace("this Mac's address.", "this Mac's address (%s)." % ip), rebind=True)
        elif r["state"] == "wrong": raise _Fail("home", "The name still points to %s, not this Mac (%s). Wait a few minutes and press Try again." % (", ".join(r["public"]), ip))
        else: raise _Fail("home", "The name doesn't show up in DNS yet. Wait a few minutes and press Try again.")
        log("setup finished")
        return status()
    except _Fail as f:
        update(error={"step": f.step, "msg": str(f), "manual": f.manual, "rebind": f.rebind, "at": _now()})
        log("stopped at %s: %s" % (f.step, f))
        raise RuntimeError(str(f))
    finally:
        JOB.update(running=False, step=None)


class _Fail(RuntimeError):
    def __init__(self, step, msg, manual=False, rebind=False):
        super().__init__(msg); self.step, self.manual, self.rebind = step, manual, rebind


def _go(step, words):
    JOB["step"] = words
    with _lock:
        d = load(); d.pop("error", None); d.setdefault("steps", {}).pop(step, None); save(d)


def renew(reload_cert, force=False):
    """Renew the certificate when it has fewer than 30 days left (or now, if forced). reload_cert() swaps the
    listener over to the new one without dropping anyone."""
    d = load()
    if not d.get("on") or "cert" not in (d.get("steps") or {}): return {"ok": True, "skipped": True}
    JOB.update(running=True, step="Renewing the certificate for the secure address")
    try:
        info = cert_info("live")
        if info and not force and not info.get("renew_due"): return {"ok": True, "days_left": info["days_left"]}
        try: info = run_lego("live", renew=True, force=force)
        except RuntimeError as e:
            update(renew_error={"msg": str(e), "at": _now()}); log("renewal failed: %s" % e); raise
        update(renew_error=None, renewed=_now())
        _step_done("cert", "from %s, good until %s" % (info.get("issuer") or "Let's Encrypt", (info.get("expires") or "")[:10]))
        reload_cert()
        log("certificate renewed")
        return {"ok": True, "days_left": info.get("days_left")}
    finally:
        JOB.update(running=False, step=None)


def due():
    """What the background check should do now: 'renew', 'address' or None."""
    d = load()
    if not d.get("on") or "cert" not in (d.get("steps") or {}) or JOB["running"]: return None
    info = cert_info("live")
    if info and info.get("renew_due"):
        last = (d.get("renew_error") or {}).get("at")
        if not last or (dt.datetime.now() - dt.datetime.fromisoformat(last)).total_seconds() > 6 * 3600: return "renew"
    return None


def follow_address():
    """The Mac's home address changed: move the A record along (Cloudflare), or say so (the others).
    Returns a short note or None when nothing changed."""
    d = load()
    if not d.get("on") or "address" not in (d.get("steps") or {}): return None
    ip = home_ip()
    if not ip or ip == d.get("last_ip"): return None
    if _BY_ID.get(d.get("provider"), {}).get("auto_a"):
        try:
            set_a_record(d["name"], ip); update(moved=None)
            log("home address changed: A record moved along")
            return "moved"
        except RuntimeError as e:
            update(moved={"ip": ip, "msg": str(e), "at": _now()}); return "failed"
    got = _dig(d["name"], _public_dns()) or []
    if ip in got: update(last_ip=ip, moved=None); return "matched"
    update(moved={"ip": ip, "at": _now()})
    return "manual"


# ---------------------------------------------------------------- turning it off
def turn_off():
    """Remove the token, the certificates and the DNS record Arkstead made. Returns the plain-words list of what went."""
    with _lock:
        d = load()
        gone = []
        a = remove_a_record()
        if a: gone.append(a)
        if os.path.exists(SECRET):
            os.remove(SECRET); gone.append("the token was deleted from this Mac")
        for st in ("staging", "live"):
            if os.path.isdir(_lego_dir(st)): shutil.rmtree(_lego_dir(st), ignore_errors=True)
        gone.append("the certificates were deleted")
        keep = {k: d[k] for k in ("port_pref",) if k in d}
        save(dict(keep, on=False, was_name=d.get("name"), was_provider=d.get("provider"), off_at=_now()))
    log("turned off: " + "; ".join(gone))
    return gone


# ---------------------------------------------------------------- the TLS side of the listener
def ssl_context():
    crt, key = cert_files("live")
    if not (os.path.exists(crt) and os.path.exists(key)): return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


def name():
    d = load()
    return d.get("name") if d.get("on") else None


def status():
    d = load()
    p = _BY_ID.get(d.get("provider") or "") or {}
    steps = d.get("steps") or {}
    info = cert_info("live") if d.get("on") else None
    out = {"on": bool(d.get("on")), "name": d.get("name") if d.get("on") else None, "provider": d.get("provider") if d.get("on") else None,
           "provider_name": p.get("name"), "auto_a": bool(p.get("auto_a")), "lego_code": d.get("lego") if p.get("other") else None,
           "steps": [{"key": k, "label": lbl, "done": k in steps, "at": (steps.get(k) or {}).get("at"), "detail": (steps.get(k) or {}).get("detail")} for k, lbl in STEPS],
           "error": d.get("error"), "renew_error": d.get("renew_error"), "moved": d.get("moved"), "dns": d.get("dns"),
           "cert": info, "running": JOB["running"], "step_now": JOB["step"], "ip": home_ip(),
           "providers": provider_list(), "lego": bool(lego_bin()), "was_name": d.get("was_name"),
           "token_saved": os.path.exists(SECRET), "rebind_help": REBIND_HELP, "port_pref": d.get("port_pref") or 443}
    return out

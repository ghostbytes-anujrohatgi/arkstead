"""Requests through Tailscale Serve (or any proxy on this Mac) come from 127.0.0.1 but are from another device.
They must never count as the owner at the Mac.

Run:  /opt/homebrew/bin/python3.12 -m unittest tests.test_proxied_requests -v
The second part starts Arkstead on a free port with a throwaway archive and data folder.
"""
import json, os, socket, subprocess, sys, tempfile, time, unittest, urllib.request, urllib.error

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="ark-proxy-test-")
os.environ.setdefault("ARKSTEAD_ARCHIVE", os.path.join(TMP, "archive"))
os.environ.setdefault("ARKSTEAD_DATA", os.path.join(TMP, "data"))
os.makedirs(os.path.join(os.environ["ARKSTEAD_ARCHIVE"], "Music"), exist_ok=True)
os.makedirs(os.environ["ARKSTEAD_DATA"], exist_ok=True)
sys.path.insert(0, HERE)

TS = "mac.example-tailnet.ts.net"      # made up
PHONE = "100.64.0.9"                   # made up tailnet address


class H(dict):
    """Header lookup like http.client's, case-insensitive."""
    def get(self, k, d=None):
        for kk, v in self.items():
            if kk.lower() == k.lower(): return v
        return d


class Pure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.s = server

    def test_plain_local_is_owner(self):
        self.assertTrue(self.s.request_is_local("127.0.0.1", H(Host="127.0.0.1:8787")))
        self.assertTrue(self.s.request_is_local("::1", H(Host="localhost:8787")))
        self.assertTrue(self.s.request_is_local("::ffff:127.0.0.1", H(Host="localhost")))

    def test_tailscale_serve_is_not_local(self):
        hdr = H({"Host": TS, "X-Forwarded-For": PHONE, "X-Forwarded-Proto": "https", "X-Forwarded-Host": TS,
                 "Tailscale-User-Login": "someone@example.com", "Tailscale-User-Name": "Someone"})
        self.assertFalse(self.s.request_is_local("127.0.0.1", hdr))
        self.assertTrue(self.s.request_is_proxied("127.0.0.1", hdr))
        self.assertEqual(self.s.client_ip("127.0.0.1", hdr), PHONE)

    def test_any_single_proxy_header_is_not_local(self):
        for k in self.s.PROXY_HEADERS:
            hdr = H({"Host": "127.0.0.1:8787", k: "x"})
            self.assertFalse(self.s.request_is_local("127.0.0.1", hdr), k)
            self.assertTrue(self.s.request_is_proxied("127.0.0.1", hdr), k)

    def test_ts_host_alone_is_not_local(self):
        self.assertFalse(self.s.request_is_local("127.0.0.1", H(Host=TS)))
        self.assertFalse(self.s.request_is_local("127.0.0.1", H(Host=TS.upper() + ".")))

    def test_own_ip_counts_only_without_proxy(self):
        self.assertTrue(self.s.request_is_local("192.0.2.5", H(Host="mac.local"), {"192.0.2.5"}))
        self.assertFalse(self.s.request_is_local("192.0.2.5", H({"Host": "mac.local", "X-Forwarded-For": PHONE}), {"192.0.2.5"}))

    def test_other_device_never_proxied_or_local(self):
        hdr = H({"Host": TS, "X-Forwarded-For": "127.0.0.1"})
        self.assertFalse(self.s.request_is_local(PHONE, hdr))
        self.assertFalse(self.s.request_is_proxied(PHONE, hdr))     # a forged header from afar changes nothing
        self.assertEqual(self.s.client_ip(PHONE, hdr), PHONE)

    def test_bad_forwarded_for_never_becomes_mac(self):
        self.assertEqual(self.s.client_ip("127.0.0.1", H({"X-Forwarded-For": "<script>"})), "proxy")
        self.assertEqual(self.s.client_ip("127.0.0.1", H({"Tailscale-User-Login": "a"})), "proxy")


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _free_port()
        d = os.environ["ARKSTEAD_DATA"]
        os.makedirs(os.path.join(d, "status"), exist_ok=True)
        with open(os.path.join(d, "status", "_tailnet.json"), "w") as f: json.dump({"on": True, "host": TS, "port": cls.port}, f)
        env = dict(os.environ, PORT=str(cls.port))
        env.pop("ARKSTEAD_PEOPLE_TEST", None)
        cls.log = open(os.path.join(TMP, "server.log"), "w")
        cls.p = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], cwd=HERE, env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try: urllib.request.urlopen("http://127.0.0.1:%d/api/ui-version" % cls.port, timeout=1); break
            except Exception: time.sleep(0.2)
        # an owner passphrase, set from the Mac itself
        import people
        if not people.owner_set(): people.set_owner_pass("test passphrase 123")

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate(); cls.p.wait(10); cls.log.close()

    def req(self, path, headers=None, data=None):
        h = dict(headers or {})
        if data is not None: h.setdefault("X-Archive", "1"); h.setdefault("Content-Type", "application/json")
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), headers=h,
                                   data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(r, timeout=10) as f: return f.status, f.read(), dict(f.headers)
        except urllib.error.HTTPError as e: return e.code, e.read(), dict(e.headers)

    TSH = {"Host": TS, "X-Forwarded-For": PHONE, "X-Forwarded-Proto": "https", "X-Forwarded-Host": TS,
           "Tailscale-User-Login": "someone@example.com"}

    def test_mac_itself_is_owner(self):
        self.assertEqual(self.req("/api/network")[0], 200)

    def test_proxied_owner_routes_refused(self):
        for path in ("/api/network", "/api/people", "/api/decisions", "/api/away", "/api/overview", "/api/jobs"):
            code = self.req(path, self.TSH)[0]
            self.assertEqual(code, 401, path)

    def test_proxied_page_is_sign_in(self):
        code, body, _ = self.req("/", self.TSH)
        self.assertEqual(code, 200)
        self.assertIn(b"passphrase", body.lower())

    def test_proxied_posts_refused(self):
        for path, b in (("/api/network", {"enabled": True}), ("/api/away", {"action": "off"}), ("/api/open", {"path": "Music"}),
                        ("/api/decisions", {"action": "undo", "id": "x"})):
            self.assertEqual(self.req(path, self.TSH, b)[0], 401, path)

    def test_wrong_ts_host_refused(self):
        h = dict(self.TSH, Host="evil.other-tailnet.ts.net")
        self.assertEqual(self.req("/api/network", h)[0], 403)

    def test_single_header_is_enough(self):
        self.assertEqual(self.req("/api/network", {"X-Forwarded-For": PHONE})[0], 401)
        self.assertEqual(self.req("/api/network", {"Tailscale-User-Login": "x"})[0], 401)

    def test_owner_sign_in_through_proxy_gets_secure_cookie_and_no_mac_only(self):
        code, body, hdr = self.req("/api/signin", self.TSH, {"kind": "owner", "pass": "test passphrase 123"})
        self.assertEqual(code, 200, body)
        ck = hdr.get("Set-Cookie") or ""
        self.assertIn("Secure", ck); self.assertIn("HttpOnly", ck)
        sid = ck.split(";")[0]
        h = dict(self.TSH, Cookie=sid)
        self.assertEqual(self.req("/api/network", h)[0], 200)                   # signed in: the owner, remotely
        code, body, _ = self.req("/api/open", h, {"path": "Music"})
        self.assertEqual(code, 400); self.assertIn(b"only works there", body)   # Mac-only stays refused

    def test_wrong_passphrase_locks_the_phone_not_the_mac(self):
        h = dict(self.TSH, **{"X-Forwarded-For": "100.64.0.77"})
        for _ in range(6): self.req("/api/signin", h, {"kind": "owner", "pass": "nope"})
        code, body, _ = self.req("/api/signin", h, {"kind": "owner", "pass": "test passphrase 123"})
        self.assertEqual(code, 403); self.assertIn(b"Wait", body)
        self.assertEqual(self.req("/api/network")[0], 200)                      # the Mac is still the owner
        # (wrong owner passphrases also lock the owner sign-in itself for 10 minutes, from anywhere but the Mac)

    def test_plain_lan_cookie_has_no_secure(self):
        h = {"Host": "127.0.0.1", "X-Real-IP": "192.0.2.44"}            # proxied but plain http: no Secure flag
        code, body, hdr = self.req("/api/signin", h, {"kind": "owner", "pass": "test passphrase 123"})
        self.assertEqual(code, 200, body)
        self.assertNotIn("Secure", hdr.get("Set-Cookie") or "")


if __name__ == "__main__":
    unittest.main()

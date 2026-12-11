"""Passkey storage and sign-in in people.py, on a throwaway people.db, with a software authenticator (openssl key).

Run:  python3 -m unittest discover -s tests      (needs openssl, and a Python whose hashlib has scrypt)
"""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)
_TMP = tempfile.mkdtemp(prefix="ark-pk-")
os.environ["ARKSTEAD_DATA"] = _TMP                     # before people/paths are imported
os.environ.setdefault("ARKSTEAD_ARCHIVE", _TMP)

from test_webauthn import OPENSSL, SoftKey  # noqa: E402
import webauthn as W  # noqa: E402

RP, ORIGIN = "localhost", "http://localhost:8787"


@unittest.skipUnless(OPENSSL and hasattr(hashlib, "scrypt"), "needs openssl and hashlib.scrypt")
class PeoplePasskeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import people
        cls.P = people
        assert people.DB.startswith(_TMP)

    @classmethod
    def tearDownClass(cls): shutil.rmtree(_TMP, ignore_errors=True)

    def setUp(self): self.P._fails.clear(); self.keys = []

    def tearDown(self):
        for k in self.keys: k.close()

    def key(self):
        k = SoftKey(); self.keys.append(k); return k

    def register(self, w, label="Phone", rp=RP):
        k = self.key()
        o = self.P.register_options(w, rp)
        k.user = W.unb64u(o["user"]["id"])
        return k, self.P.add_passkey(w, rp, k.create(W.unb64u(o["challenge"]), rp, ORIGIN if rp == RP else "https://" + rp), label)

    def signin(self, k, rp=RP, **kw):
        o = self.P.signin_options(rp)
        return self.P.sign_in_passkey(k.get(W.unb64u(o["challenge"]), rp, ORIGIN if rp == RP else "https://" + rp, **kw), rp, ip="10.0.0.9")

    def test_owner_listener_guest(self):
        P = self.P
        ko, row = self.register({"role": "owner", "name": "Owner"})
        self.assertEqual(row["role"], "owner")
        sid, _ = self.signin(ko)
        self.assertEqual(P.who(sid)["role"], "owner")

        pid = P.add_listener("Robin", "4321")
        kl, _ = self.register({"role": "listener", "person": pid, "name": "Robin"})
        sid, _ = self.signin(kl)
        self.assertEqual(P.who(sid)["name"], "Robin")
        self.assertEqual([k["label"] for k in P.passkeys({"role": "listener", "person": pid})], ["Phone"])

        g = P.make_pass("week", "Kim")
        kg, grow = self.register({"role": "guest", "pass": g["id"], "name": "Kim"})
        sid, exp = self.signin(kg)
        self.assertEqual(P.who(sid)["role"], "guest")
        self.assertEqual(P.passkeys_here(RP), 3)
        P.set_pass_revoked(g["id"], True)
        with self.assertRaisesRegex(PermissionError, "taken back"): self.signin(kg)
        self.assertEqual(P.passkeys_here(RP), 2)

    def test_host_bound_and_single_use(self):
        P = self.P
        k, row = self.register({"role": "owner", "name": "Owner"}, rp="ark.example.ts.net")
        with self.assertRaisesRegex(PermissionError, "doesn't know"): self.signin(k)        # made on another host
        self.assertTrue(self.signin(k, rp="ark.example.ts.net")[0])
        o = P.signin_options(RP)
        cred = k.get(W.unb64u(o["challenge"]), RP, ORIGIN)
        with self.assertRaises(PermissionError): P.sign_in_passkey(cred, RP)
        with self.assertRaisesRegex(PermissionError, "took too long"): P.sign_in_passkey(cred, RP)    # challenge used up
        with self.assertRaises(ValueError): P.signin_options("192.168.1.20")

    def test_remove_restore_and_lockout(self):
        P = self.P
        k, row = self.register({"role": "owner", "name": "Owner"}, label="Laptop")
        P.set_passkey_removed(row["id"], True)
        with self.assertRaisesRegex(PermissionError, "doesn't know"): self.signin(k)
        P.set_passkey_removed(row["id"], False)
        self.signin(k)
        forger = self.key(); forger.cred_id, forger.user = k.cred_id, k.user
        for _ in range(P.LOCK_N):
            with self.assertRaises(PermissionError): self.signin(forger)
        with self.assertRaisesRegex(PermissionError, "Too many"): self.signin(k)

    def test_someone_elses_challenge(self):
        P = self.P
        pid = P.add_listener("Ash", "1111")
        o = P.register_options({"role": "owner"}, RP)
        k = self.key()
        with self.assertRaisesRegex(PermissionError, "someone else"):
            P.add_passkey({"role": "listener", "person": pid}, RP, k.create(W.unb64u(o["challenge"]), RP, ORIGIN))


if __name__ == "__main__":
    unittest.main()

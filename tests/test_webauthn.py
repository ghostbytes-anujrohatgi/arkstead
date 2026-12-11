"""Passkey checks (webauthn.py) against keys and signatures made by openssl, not by our own code.

Run:  python3 -m unittest discover -s tests
Tests that make fresh keys need the `openssl` command (macOS has it); they're skipped without it.
"""
import base64
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import webauthn as W  # noqa: E402

OPENSSL = shutil.which("openssl")

# A P-256 key and an ECDSA/SHA-256 signature made once with `openssl ecparam -genkey` and `openssl dgst -sha256 -sign`
# over the bytes b"arkstead fixed vector", so these run even where openssl isn't installed.
FIXED_PUB = bytes.fromhex("04ff51315b9ee59823a025aa47774136da1b205fb93d7ea724ed52b9d055efb209a703d24ea0921f4a8cb3b0dec38587"
                          "cd1d11dc27ceb5ae815b0c82b67ea8c302")
FIXED_MSG = b"arkstead fixed vector"
FIXED_SIG = bytes.fromhex("304502204b07e55ea8a2022332373291c4dcac1ba39bc8919bca8b6c56e359db4cdfa97b022100e9bc885fbfc657"
                          "6959c84abd6f534d2a4cbe78d2d63f8df867d758c14114b7ac")


# ------------------------------------------------------------------ a tiny CBOR encoder (tests only)
def cbor(v):
    def head(mt, n):
        if n < 24: return bytes([mt << 5 | n])
        for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size): return bytes([mt << 5 | ai]) + n.to_bytes(size, "big")
    if isinstance(v, bool): return b"\xf5" if v else b"\xf4"
    if isinstance(v, int): return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes): return head(2, len(v)) + v
    if isinstance(v, str): b = v.encode(); return head(3, len(b)) + b
    if isinstance(v, list): return head(4, len(v)) + b"".join(cbor(x) for x in v)
    if isinstance(v, dict): return head(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v.items())
    raise TypeError(v)


def b64u(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class SoftKey:
    """A software authenticator whose key lives in an openssl PEM file; openssl does the signing."""

    def __init__(self, kind="ec"):
        self.dir = tempfile.mkdtemp(prefix="ark-wa-")
        self.pem = os.path.join(self.dir, "k.pem")
        self.kind = kind
        if kind == "ec":
            subprocess.run([OPENSSL, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.pem], check=True, capture_output=True)
            der = subprocess.run([OPENSSL, "ec", "-in", self.pem, "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout
            pt = der[-65:]; assert pt[0] == 4
            self.x, self.y = pt[1:33], pt[33:]
            self.cose = cbor({1: 2, 3: -7, -1: 1, -2: self.x, -3: self.y})
        else:
            subprocess.run([OPENSSL, "genrsa", "-out", self.pem, "2048"], check=True, capture_output=True)
            mod = subprocess.run([OPENSSL, "rsa", "-in", self.pem, "-noout", "-modulus"], check=True, capture_output=True).stdout
            n = bytes.fromhex(mod.decode().strip().split("=", 1)[1])
            self.cose = cbor({1: 3, 3: -257, -1: n, -2: (65537).to_bytes(3, "big")})
        self.cred_id = os.urandom(16)
        self.count = 0

    def sign(self, msg):
        p = os.path.join(self.dir, "m.bin")
        with open(p, "wb") as f: f.write(msg)
        return subprocess.run([OPENSSL, "dgst", "-sha256", "-sign", self.pem, p], check=True, capture_output=True).stdout

    def close(self): shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def client_data(kind, challenge, origin):
        return json.dumps({"type": kind, "challenge": b64u(challenge), "origin": origin, "crossOrigin": False}).encode()

    def create(self, challenge, rp_id, origin, flags=W.UP | W.UV | W.AT, count=0):
        ad = hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", count) \
            + b"\0" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + self.cose
        att = cbor({"fmt": "none", "attStmt": {}, "authData": ad})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(self.client_data("webauthn.create", challenge, origin)), "attestationObject": b64u(att)}}

    def get(self, challenge, rp_id, origin, flags=W.UP | W.UV, count=None, user=None):
        if count is None: self.count += 1; count = self.count
        user = user or getattr(self, "user", b"u")       # the user handle the server gave at registration
        ad = hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", count)
        cdj = self.client_data("webauthn.get", challenge, origin)
        sig = self.sign(ad + hashlib.sha256(cdj).digest())
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(ad), "signature": b64u(sig), "userHandle": b64u(user)}}


class Cbor(unittest.TestCase):
    def test_rfc8949_examples(self):
        for hexv, want in [("00", 0), ("17", 23), ("1818", 24), ("190100", 256), ("1a000f4240", 1000000), ("20", -1),
                           ("3863", -100), ("4401020304", b"\1\2\3\4"), ("6449455446", "IETF"), ("83010203", [1, 2, 3]),
                           ("a201020304", {1: 2, 3: 4}), ("f4", False), ("f5", True), ("f6", None),
                           ("1b000000e8d4a51000", 1000000000000), ("c11a514b67b0", 1363896240)]:
            self.assertEqual(W.cbor_loads(bytes.fromhex(hexv)), want, hexv)

    def test_rejects(self):
        for bad in ("5f", "1c", "43010203ff", "a1", "9f"):
            with self.assertRaises(W.Invalid): W.cbor_loads(bytes.fromhex(bad))
        with self.assertRaises(W.Invalid): W.cbor_loads(bytes.fromhex("81" * 40 + "00"))   # too deep


class Es256(unittest.TestCase):
    def test_fixed_vector(self):
        x, y = int.from_bytes(FIXED_PUB[1:33], "big"), int.from_bytes(FIXED_PUB[33:], "big")
        self.assertTrue(W.es256_verify(x, y, FIXED_MSG, FIXED_SIG))
        self.assertFalse(W.es256_verify(x, y, FIXED_MSG + b"!", FIXED_SIG))
        bad = bytearray(FIXED_SIG); bad[10] ^= 1
        self.assertFalse(W.es256_verify(x, y, FIXED_MSG, bytes(bad)))
        self.assertFalse(W.es256_verify(x, y + 1, FIXED_MSG, FIXED_SIG))      # not on the curve
        self.assertFalse(W.es256_verify(x, y, FIXED_MSG, b"\x30\x00"))

    def test_generator_on_curve(self):
        self.assertTrue(W.on_curve(*W._G))

    @unittest.skipUnless(OPENSSL, "needs openssl")
    def test_openssl_keys(self):
        for _ in range(5):
            k = SoftKey("ec")
            try:
                msg = os.urandom(50)
                sig = k.sign(msg)
                x, y = int.from_bytes(k.x, "big"), int.from_bytes(k.y, "big")
                self.assertTrue(W.es256_verify(x, y, msg, sig))
                self.assertFalse(W.es256_verify(x, y, msg[:-1], sig))
                self.assertTrue(W.cose_verify(k.cose, msg, sig))
            finally: k.close()


@unittest.skipUnless(OPENSSL, "needs openssl")
class Rs256(unittest.TestCase):
    def test_openssl_key(self):
        k = SoftKey("rsa")
        try:
            msg = b"hello rsa"
            sig = k.sign(msg)
            self.assertTrue(W.cose_verify(k.cose, msg, sig))
            self.assertFalse(W.cose_verify(k.cose, msg + b"x", sig))
            self.assertFalse(W.cose_verify(k.cose, msg, sig[:-1] + bytes([sig[-1] ^ 1])))
        finally: k.close()


@unittest.skipUnless(OPENSSL, "needs openssl")
class Ceremonies(unittest.TestCase):
    RP, ORIGIN = "ark.example.ts.net", "https://ark.example.ts.net"

    def setUp(self): self.k = SoftKey("ec")
    def tearDown(self): self.k.close()

    def test_register_then_sign_in(self):
        ch = os.urandom(32)
        r = W.verify_registration(self.k.create(ch, self.RP, self.ORIGIN), ch, self.RP)
        self.assertEqual(r["cred_id"], self.k.cred_id)
        self.assertEqual(r["alg"], -7)
        ch2 = os.urandom(32)
        n = W.verify_assertion(self.k.get(ch2, self.RP, self.ORIGIN), ch2, self.RP, r["cose_key"], r["sign_count"])
        self.assertEqual(n, 1)
        ch3 = os.urandom(32)       # counter must go up
        with self.assertRaises(W.Invalid): W.verify_assertion(self.k.get(ch3, self.RP, self.ORIGIN, count=1), ch3, self.RP, r["cose_key"], 1)
        self.assertEqual(W.verify_assertion(self.k.get(ch3, self.RP, self.ORIGIN, count=0), ch3, self.RP, r["cose_key"], 0), 0)  # synced passkeys: always 0

    def test_registration_rejects(self):
        ch = os.urandom(32)
        cases = [
            (self.k.create(ch, self.RP, "https://evil.example"), "another address"),
            (self.k.create(ch, self.RP, "http://ark.example.ts.net"), "another address"),
            (self.k.create(os.urandom(32), self.RP, self.ORIGIN), "out of date"),
            (self.k.create(ch, "other.example", self.ORIGIN), "another address"),
            (self.k.create(ch, self.RP, self.ORIGIN, flags=W.UV | W.AT), "confirm"),
            (self.k.create(ch, self.RP, self.ORIGIN, flags=W.UP | W.AT), "check it was you"),
        ]
        for cred, msg in cases:
            with self.assertRaises(W.Invalid) as e: W.verify_registration(cred, ch, self.RP)
            self.assertIn(msg, str(e.exception))

    def test_assertion_rejects(self):
        ch = os.urandom(32)
        r = W.verify_registration(self.k.create(ch, self.RP, self.ORIGIN), ch, self.RP)
        other = SoftKey("ec")
        try:
            ch2 = os.urandom(32)
            forged = other.get(ch2, self.RP, self.ORIGIN)
            with self.assertRaises(W.Invalid): W.verify_assertion(forged, ch2, self.RP, r["cose_key"], 0)
            good = self.k.get(ch2, self.RP, self.ORIGIN)
            with self.assertRaises(W.Invalid): W.verify_assertion(good, os.urandom(32), self.RP, r["cose_key"], 0)
            with self.assertRaises(W.Invalid): W.verify_assertion(good, ch2, "localhost", r["cose_key"], 0)
            nouv = self.k.get(ch2, self.RP, self.ORIGIN, flags=W.UP)
            with self.assertRaises(W.Invalid): W.verify_assertion(nouv, ch2, self.RP, r["cose_key"], 0)
            # the signature covers the authenticator data: flip a bit and it fails
            t = dict(good, response=dict(good["response"]))
            ad = bytearray(base64.urlsafe_b64decode(t["response"]["authenticatorData"] + "==")); ad[36] ^= 0x40
            t["response"]["authenticatorData"] = b64u(bytes(ad))
            with self.assertRaises(W.Invalid): W.verify_assertion(t, ch2, self.RP, r["cose_key"], 0)
        finally: other.close()

    def test_localhost_http_ok(self):
        ch = os.urandom(32)
        W.verify_registration(self.k.create(ch, "localhost", "http://localhost:8790"), ch, "localhost")
        self.assertFalse(W.origin_ok("http://127.0.0.1:8790", "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()

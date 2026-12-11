"""Passkeys (WebAuthn), checked with the Python standard library only.

Only what Arkstead needs: the small part of CBOR that attestation objects and COSE keys use, ES256 (ECDSA on P-256
with SHA-256) and RS256 (RSA PKCS#1 v1.5 with SHA-256) signature checks, and the registration and sign-in checks from
the WebAuthn spec. Attestation is "none": we never ask the authenticator to prove its make, so attestation statements
are not checked. Everything else is: the origin, the RP ID hash, a single-use challenge, user present, user verified,
and the signature counter where the authenticator keeps one.

The curve math uses plain Python integers. It runs only for a sign-in or a new passkey, never per request, and every
input it checks is public (signatures and public keys), so constant time doesn't matter here.
"""
import base64
import hashlib
import hmac
import json
import struct
from urllib.parse import urlsplit


class Invalid(ValueError):
    """The passkey's answer didn't check out. The message is safe to show."""


# ------------------------------------------------------------------ base64url
def b64u(b): return base64.urlsafe_b64encode(bytes(b)).rstrip(b"=").decode()


def unb64u(s):
    s = str(s or "")
    try: return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (ValueError, TypeError): raise Invalid("That passkey answer was garbled.")


# ------------------------------------------------------------------ CBOR (RFC 8949): definite lengths only, which is all WebAuthn uses
def cbor_decode(data, pos=0):
    """Decode one CBOR item at pos. Returns (value, next position)."""
    def head(p):
        if p >= len(data): raise Invalid("CBOR ended early")
        ib = data[p]; mt, ai = ib >> 5, ib & 31; p += 1
        if ai < 24: return mt, ai, p
        n = {24: 1, 25: 2, 26: 4, 27: 8}.get(ai)
        if n is None: raise Invalid("CBOR form not supported")
        if p + n > len(data): raise Invalid("CBOR ended early")
        return mt, int.from_bytes(data[p:p + n], "big"), p + n

    def item(p, depth):
        if depth > 16: raise Invalid("CBOR nested too deep")
        mt, v, p = head(p)
        if mt == 0: return v, p
        if mt == 1: return -1 - v, p
        if mt in (2, 3):
            if p + v > len(data): raise Invalid("CBOR ended early")
            b = bytes(data[p:p + v])
            return (b if mt == 2 else b.decode("utf-8")), p + v
        if mt == 4:
            out = []
            for _ in range(v):
                x, p = item(p, depth + 1); out.append(x)
            return out, p
        if mt == 5:
            out = {}
            for _ in range(v):
                k, p = item(p, depth + 1)
                if isinstance(k, (list, dict)): raise Invalid("CBOR map key not supported")
                x, p = item(p, depth + 1); out[k] = x
            return out, p
        if mt == 6: return item(p, depth + 1)          # a tag: keep the value
        if mt == 7:
            if v in (20, 21): return v == 21, p
            if v in (22, 23): return None, p
            raise Invalid("CBOR simple value not supported")
        raise Invalid("CBOR form not supported")

    return item(pos, 0)


def cbor_loads(data):
    v, p = cbor_decode(bytes(data))
    if p != len(data): raise Invalid("CBOR has extra bytes")
    return v


# ------------------------------------------------------------------ P-256 (secp256r1) ECDSA verification
_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_A = _P - 3
_B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
      0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def on_curve(x, y):
    return 0 <= x < _P and 0 <= y < _P and (y * y - (x * x * x + _A * x + _B)) % _P == 0


def _jdouble(Pt):
    X, Y, Z = Pt
    if not Y: return (0, 1, 0)
    YY = Y * Y % _P; S = 4 * X * YY % _P; ZZ = Z * Z % _P
    M = 3 * (X - ZZ) * (X + ZZ) % _P                  # a = -3
    X3 = (M * M - 2 * S) % _P
    return (X3, (M * (S - X3) - 8 * YY * YY) % _P, 2 * Y * Z % _P)


def _jadd(P1, P2):
    if not P1[2]: return P2
    if not P2[2]: return P1
    X1, Y1, Z1 = P1; X2, Y2, Z2 = P2
    Z1Z1, Z2Z2 = Z1 * Z1 % _P, Z2 * Z2 % _P
    U1, U2 = X1 * Z2Z2 % _P, X2 * Z1Z1 % _P
    S1, S2 = Y1 * Z2 * Z2Z2 % _P, Y2 * Z1 * Z1Z1 % _P
    if U1 == U2: return _jdouble(P1) if S1 == S2 else (0, 1, 0)
    H = (U2 - U1) % _P; R = (S2 - S1) % _P
    HH = H * H % _P; HHH = H * HH % _P; V = U1 * HH % _P
    X3 = (R * R - HHH - 2 * V) % _P
    return (X3, (R * (V - X3) - S1 * HHH) % _P, Z1 * Z2 * H % _P)


def _affine_x(Pt):
    if not Pt[2]: return None
    zi = pow(Pt[2], _P - 2, _P)
    return Pt[0] * zi * zi % _P


def _two_mul(u1, Q1, u2, Q2):
    """u1*Q1 + u2*Q2 (Shamir's trick), points in Jacobian form."""
    both = _jadd(Q1, Q2); R = (0, 1, 0)
    for i in range(max(u1.bit_length(), u2.bit_length()) - 1, -1, -1):
        R = _jdouble(R)
        b1, b2 = (u1 >> i) & 1, (u2 >> i) & 1
        if b1 and b2: R = _jadd(R, both)
        elif b1: R = _jadd(R, Q1)
        elif b2: R = _jadd(R, Q2)
    return R


def der_sig(sig):
    """ECDSA-Sig-Value ::= SEQUENCE { r INTEGER, s INTEGER } -> (r, s)."""
    def length(p):
        n = sig[p]; p += 1
        if n < 0x80: return n, p
        k = n & 0x7f
        if not 1 <= k <= 2: raise Invalid("bad signature")
        return int.from_bytes(sig[p:p + k], "big"), p + k
    try:
        if sig[0] != 0x30: raise Invalid("bad signature")
        ln, p = length(1)
        if p + ln != len(sig): raise Invalid("bad signature")
        out = []
        for _ in range(2):
            if sig[p] != 0x02: raise Invalid("bad signature")
            ln, p = length(p + 1)
            if not 1 <= ln <= 33: raise Invalid("bad signature")
            out.append(int.from_bytes(sig[p:p + ln], "big")); p += ln
        if p != len(sig): raise Invalid("bad signature")
        return out[0], out[1]
    except IndexError:
        raise Invalid("bad signature")


def es256_verify(x, y, msg, sig_der):
    if not on_curve(x, y): return False
    try: r, s = der_sig(sig_der)
    except Invalid: return False
    if not (1 <= r < _N and 1 <= s < _N): return False
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, _N - 2, _N)
    X = _affine_x(_two_mul(e * w % _N, (_G[0], _G[1], 1), r * w % _N, (x, y, 1)))
    return X is not None and X % _N == r


# ------------------------------------------------------------------ RS256 (RSASSA-PKCS1-v1_5 with SHA-256)
_SHA256_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def rs256_verify(n, e, msg, sig):
    k = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or len(sig) != k: return False
    m = int.from_bytes(sig, "big")
    if m >= n: return False
    em = pow(m, e, n).to_bytes(k, "big")
    t = _SHA256_INFO + hashlib.sha256(msg).digest()
    want = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, want)


# ------------------------------------------------------------------ COSE keys (RFC 9052/9053)
ALGS = (-7, -257)                                  # ES256, RS256: what we offer in pubKeyCredParams


def cose_check(key_bytes):
    """Make sure a COSE public key is one we can use. Returns its algorithm."""
    k = cbor_loads(key_bytes) if isinstance(key_bytes, (bytes, bytearray)) else key_bytes
    if not isinstance(k, dict): raise Invalid("That passkey's key isn't readable.")
    alg, kty = k.get(3), k.get(1)
    if alg == -7 and kty == 2:
        x, y = k.get(-2), k.get(-3)
        if k.get(-1) != 1 or not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32 \
                or not on_curve(int.from_bytes(x, "big"), int.from_bytes(y, "big")):
            raise Invalid("That passkey's key isn't a valid P-256 key.")
        return alg
    if alg == -257 and kty == 3:
        n, e = k.get(-1), k.get(-2)
        if not isinstance(n, bytes) or not isinstance(e, bytes) or len(n) < 256 or int.from_bytes(e, "big") < 3:
            raise Invalid("That passkey's RSA key is too weak.")
        return alg
    raise Invalid("That kind of passkey isn't supported (it needs ES256 or RS256).")


def cose_verify(key_bytes, msg, sig):
    k = cbor_loads(key_bytes)
    alg = cose_check(k)
    if alg == -7: return es256_verify(int.from_bytes(k[-2], "big"), int.from_bytes(k[-3], "big"), msg, sig)
    return rs256_verify(int.from_bytes(k[-1], "big"), int.from_bytes(k[-2], "big"), msg, sig)


# ------------------------------------------------------------------ authenticator data
UP, UV, BE, BS, AT, ED = 0x01, 0x04, 0x08, 0x10, 0x40, 0x80


def parse_auth_data(ad):
    ad = bytes(ad)
    if len(ad) < 37: raise Invalid("Authenticator data is too short.")
    out = {"rp_id_hash": ad[:32], "flags": ad[32], "sign_count": struct.unpack(">I", ad[33:37])[0]}
    p = 37
    if out["flags"] & AT:
        if len(ad) < p + 18: raise Invalid("Authenticator data is too short.")
        out["aaguid"] = ad[p:p + 16]
        n = struct.unpack(">H", ad[p + 16:p + 18])[0]; p += 18
        if n > 1023 or len(ad) < p + n: raise Invalid("The credential ID is the wrong size.")
        out["cred_id"] = ad[p:p + n]; p += n
        _, q = cbor_decode(ad, p)
        out["cose_key"] = ad[p:q]; p = q
    if out["flags"] & ED:
        _, p = cbor_decode(ad, p)
    if p != len(ad): raise Invalid("Authenticator data has extra bytes.")
    return out


# ------------------------------------------------------------------ the two ceremonies
def origin_ok(origin, rp_id):
    """https on the RP ID's own host, or http on localhost (browsers count that as secure too)."""
    try: u = urlsplit(str(origin or ""))
    except ValueError: return False
    host = (u.hostname or "").lower()
    if host != rp_id: return False
    return u.scheme == "https" or (u.scheme == "http" and host == "localhost")


def _client_data(cdj_b64, kind, challenge, rp_id):
    raw = unb64u(cdj_b64)
    try: cd = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError): raise Invalid("That passkey answer was garbled.")
    if not isinstance(cd, dict) or cd.get("type") != kind: raise Invalid("That passkey answer was for something else.")
    if not hmac.compare_digest(unb64u(cd.get("challenge")), challenge): raise Invalid("That passkey answer is out of date. Try again.")
    if not origin_ok(cd.get("origin"), rp_id): raise Invalid("That passkey answer came from another address.")
    if cd.get("crossOrigin") is True: raise Invalid("That passkey answer came from inside another site.")
    return raw


def _flags_ok(a, rp_id):
    if not hmac.compare_digest(a["rp_id_hash"], hashlib.sha256(rp_id.encode()).digest()):
        raise Invalid("That passkey belongs to another address.")
    if not a["flags"] & UP: raise Invalid("The passkey didn't confirm you were there.")
    if not a["flags"] & UV: raise Invalid("The passkey didn't check it was you (Face ID, Touch ID or the device code).")


def verify_registration(cred, challenge, rp_id):
    """cred: {id, response: {clientDataJSON, attestationObject}} as the page sends it (base64url).
    Returns {cred_id, cose_key, sign_count, alg, backed_up}."""
    resp = (cred or {}).get("response") or {}
    _client_data(resp.get("clientDataJSON"), "webauthn.create", challenge, rp_id)
    att = cbor_loads(unb64u(resp.get("attestationObject")))
    if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes): raise Invalid("That passkey answer was garbled.")
    a = parse_auth_data(att["authData"])
    _flags_ok(a, rp_id)
    if not a["flags"] & AT or "cred_id" not in a: raise Invalid("The passkey didn't send its key.")
    if cred.get("id") and unb64u(cred["id"]) != a["cred_id"]: raise Invalid("That passkey answer doesn't match itself.")
    alg = cose_check(a["cose_key"])
    return {"cred_id": a["cred_id"], "cose_key": a["cose_key"], "sign_count": a["sign_count"], "alg": alg,
            "backed_up": bool(a["flags"] & BS)}


def verify_assertion(cred, challenge, rp_id, cose_key, stored_count):
    """cred: {id, response: {clientDataJSON, authenticatorData, signature, userHandle}}. Returns the new sign count."""
    resp = (cred or {}).get("response") or {}
    cdj = _client_data(resp.get("clientDataJSON"), "webauthn.get", challenge, rp_id)
    ad = unb64u(resp.get("authenticatorData"))
    a = parse_auth_data(ad)
    _flags_ok(a, rp_id)
    if not cose_verify(cose_key, ad + hashlib.sha256(cdj).digest(), unb64u(resp.get("signature"))):
        raise Invalid("That passkey's signature doesn't check out.")
    n = a["sign_count"]
    if (n or stored_count) and n <= (stored_count or 0):
        raise Invalid("That passkey's counter went backwards, which can mean it was copied. Remove it and add it again.")
    return n

"""Passkey (WebAuthn) verification for owner approvals — stdlib only.

Stage 2 of the Type 1 gate needs approvals the agent cannot forge (review
#14). Tickets signed with ticket.key don't give that: HMAC is symmetric,
so anything that can check a ticket can also make one. A passkey can: the
private key stays on the owner's device (phone, laptop, security key) and
this module only ever holds public keys, which check a signature but
cannot create one.

What is here, and nothing else:

- ECDSA P-256 / SHA-256 signature verification (the passkey algorithm
  ES256, COSE alg -7), in pure Python integers.
- A small, strict CBOR reader (RFC 8949) for the two CBOR blobs WebAuthn
  hands over: the attestation object and the COSE public key.
- ``verify_registration``: checks a ``navigator.credentials.create``
  result and returns the new credential's public key.
- ``verify_assertion``: checks a ``navigator.credentials.get`` result
  against an enrolled public key and the exact challenge we issued.

Both verifiers require user verification (biometric or PIN, flag UV), not
just presence, and check the relying-party id hash and the page origin.
Attestation statements are not checked: we only need to know that the
same key signs later, not which make of device holds it.

No network, no randomness, no model calls. Everything raises
``WebAuthnError`` with a plain-words reason on bad input; nothing here
ever returns "valid" for input it could not fully parse.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any, Optional
from urllib.parse import urlsplit


class WebAuthnError(ValueError):
    """A passkey response that must not be trusted. ``str(e)`` is plain words."""


# ---------- base64url ----------

def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: Any, what: str = "value") -> bytes:
    if not isinstance(text, str) or not text:
        raise WebAuthnError("%s is missing" % what)
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=" for c in text):
        raise WebAuthnError("%s is not base64url" % what)
    try:
        return base64.urlsafe_b64decode(text.rstrip("=") + "=" * (-len(text.rstrip("=")) % 4))
    except (ValueError, TypeError):
        raise WebAuthnError("%s is not base64url" % what)


# ---------- P-256 (secp256r1) ----------

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5

_INF = (0, 1, 0)   # Jacobian point at infinity


def on_curve(x: int, y: int) -> bool:
    if not (0 <= x < P and 0 <= y < P):
        return False
    return (y * y - (x * x * x + A * x + B)) % P == 0


def _jdouble(pt):
    x, y, z = pt
    if z == 0 or y == 0:
        return _INF
    # a = -3: M = 3(X - Z^2)(X + Z^2)
    zz = z * z % P
    m = 3 * (x - zz) * (x + zz) % P
    yy = y * y % P
    s = 4 * x * yy % P
    x3 = (m * m - 2 * s) % P
    y3 = (m * (s - x3) - 8 * yy * yy) % P
    z3 = 2 * y * z % P
    return (x3, y3, z3)


def _jadd(p1, p2):
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    if z1 == 0:
        return p2
    if z2 == 0:
        return p1
    z1z1 = z1 * z1 % P
    z2z2 = z2 * z2 % P
    u1 = x1 * z2z2 % P
    u2 = x2 * z1z1 % P
    s1 = y1 * z2 * z2z2 % P
    s2 = y2 * z1 * z1z1 % P
    if u1 == u2:
        if s1 != s2:
            return _INF
        return _jdouble(p1)
    h = (u2 - u1) % P
    hh = h * h % P
    hhh = h * hh % P
    r = (s2 - s1) % P
    v = u1 * hh % P
    x3 = (r * r - hhh - 2 * v) % P
    y3 = (r * (v - x3) - s1 * hhh) % P
    z3 = h * z1 * z2 % P
    return (x3, y3, z3)


def _to_affine(pt) -> Optional[tuple]:
    x, y, z = pt
    if z == 0:
        return None
    zi = pow(z, -1, P)
    zi2 = zi * zi % P
    return (x * zi2 % P, y * zi2 * zi % P)


def _shamir(u1: int, u2: int, qx: int, qy: int):
    """u1*G + u2*Q in one double-and-add pass."""
    g = (GX, GY, 1)
    q = (qx, qy, 1)
    gq = _jadd(g, q)
    acc = _INF
    for i in range(max(u1.bit_length(), u2.bit_length()) - 1, -1, -1):
        acc = _jdouble(acc)
        b1 = (u1 >> i) & 1
        b2 = (u2 >> i) & 1
        if b1 and b2:
            acc = _jadd(acc, gq)
        elif b1:
            acc = _jadd(acc, g)
        elif b2:
            acc = _jadd(acc, q)
    return acc


def ecdsa_p256_verify(qx: int, qy: int, digest: bytes, r: int, s: int) -> bool:
    """True when (r, s) is a valid ECDSA P-256 signature of ``digest`` (a
    32-byte SHA-256 hash) under the public key (qx, qy). Never raises."""
    try:
        if not isinstance(digest, (bytes, bytearray)) or len(digest) != 32:
            return False
        if not on_curve(qx, qy):
            return False
        if not (1 <= r < N and 1 <= s < N):
            return False
        e = int.from_bytes(digest, "big")
        w = pow(s, -1, N)
        pt = _to_affine(_shamir(e * w % N, r * w % N, qx, qy))
        if pt is None:
            return False
        return pt[0] % N == r
    except Exception:
        return False


def parse_der_signature(sig: bytes) -> tuple:
    """(r, s) from a strict DER ECDSA signature. Raises WebAuthnError."""
    def bad():
        return WebAuthnError("the passkey signature is malformed")
    if not isinstance(sig, (bytes, bytearray)) or len(sig) < 8 or sig[0] != 0x30:
        raise bad()
    if sig[1] & 0x80 or sig[1] != len(sig) - 2:
        raise bad()
    pos = 2
    out = []
    for _ in range(2):
        if pos + 2 > len(sig) or sig[pos] != 0x02:
            raise bad()
        ln = sig[pos + 1]
        if ln == 0 or ln > 33 or ln & 0x80:
            raise bad()
        body = sig[pos + 2:pos + 2 + ln]
        if len(body) != ln:
            raise bad()
        if body[0] & 0x80:
            raise bad()   # negative
        if ln > 1 and body[0] == 0 and not body[1] & 0x80:
            raise bad()   # non-minimal
        out.append(int.from_bytes(body, "big"))
        pos += 2 + ln
    if pos != len(sig):
        raise bad()
    return out[0], out[1]


# ---------- CBOR (strict subset) ----------

_CBOR_MAX_DEPTH = 8
_CBOR_MAX_ITEMS = 256


def cbor_decode(data: bytes, allow_rest: bool = False):
    """Decode one CBOR item. Returns the item, or (item, rest) when
    ``allow_rest``. Definite lengths only; no tags, no floats. Raises
    WebAuthnError on anything else."""
    if not isinstance(data, (bytes, bytearray)):
        raise WebAuthnError("the passkey data is not bytes")
    item, pos = _cbor_item(bytes(data), 0, 0)
    if allow_rest:
        return item, bytes(data[pos:])
    if pos != len(data):
        raise WebAuthnError("the passkey data has extra bytes")
    return item


def _cbor_item(d: bytes, pos: int, depth: int):
    if depth > _CBOR_MAX_DEPTH:
        raise WebAuthnError("the passkey data is nested too deep")
    if pos >= len(d):
        raise WebAuthnError("the passkey data is cut short")
    ib = d[pos]
    major, info = ib >> 5, ib & 0x1F
    pos += 1
    if info < 24:
        val = info
    elif info in (24, 25, 26, 27):
        size = 1 << (info - 24)
        if pos + size > len(d):
            raise WebAuthnError("the passkey data is cut short")
        val = int.from_bytes(d[pos:pos + size], "big")
        pos += size
    else:
        raise WebAuthnError("the passkey data uses an unsupported CBOR form")
    if major == 0:
        return val, pos
    if major == 1:
        return -1 - val, pos
    if major in (2, 3):
        if pos + val > len(d):
            raise WebAuthnError("the passkey data is cut short")
        raw = d[pos:pos + val]
        pos += val
        if major == 2:
            return raw, pos
        try:
            return raw.decode("utf-8"), pos
        except UnicodeDecodeError:
            raise WebAuthnError("the passkey data has invalid text")
    if major == 4:
        if val > _CBOR_MAX_ITEMS:
            raise WebAuthnError("the passkey data is too large")
        out = []
        for _ in range(val):
            item, pos = _cbor_item(d, pos, depth + 1)
            out.append(item)
        return out, pos
    if major == 5:
        if val > _CBOR_MAX_ITEMS:
            raise WebAuthnError("the passkey data is too large")
        out = {}
        for _ in range(val):
            k, pos = _cbor_item(d, pos, depth + 1)
            if isinstance(k, (list, dict)):
                raise WebAuthnError("the passkey data has an unsupported map key")
            if k in out:
                raise WebAuthnError("the passkey data repeats a key")
            v, pos = _cbor_item(d, pos, depth + 1)
            out[k] = v
        return out, pos
    if major == 7:
        if info == 20:
            return False, pos
        if info == 21:
            return True, pos
        if info == 22:
            return None, pos
        raise WebAuthnError("the passkey data uses an unsupported CBOR value")
    raise WebAuthnError("the passkey data uses CBOR tags, which are not supported")


# ---------- WebAuthn ----------

FLAG_UP = 0x01   # user present
FLAG_UV = 0x04   # user verified (biometric / PIN)
FLAG_AT = 0x40   # attested credential data included
FLAG_ED = 0x80   # extension data included

COSE_ALG_ES256 = -7


def origin_rp_id(origin: Any) -> str:
    """The relying-party id (host name) for a dashboard origin, after
    checking the origin can use passkeys at all: https, or http on
    localhost. IP addresses can't be passkey sites. Raises WebAuthnError."""
    if not isinstance(origin, str) or not origin or len(origin) > 300:
        raise WebAuthnError("the page address is missing")
    try:
        parts = urlsplit(origin)
        host = (parts.hostname or "").lower()
        _ = parts.port   # raises on a bad port
    except ValueError:
        raise WebAuthnError("the page address is not valid")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise WebAuthnError("the page address is not a plain origin")
    if not host:
        raise WebAuthnError("the page address has no host")
    if host.replace(".", "").isdigit() or ":" in host:
        raise WebAuthnError(
            "passkeys need a host name, not an IP address, so they don't work at %s. Run hermes dashboard again, "
            "and in the link it prints change %s to localhost before you open it" % (origin, host))
    if parts.scheme == "https":
        return host
    if parts.scheme == "http" and (host == "localhost" or host.endswith(".localhost")):
        return host
    raise WebAuthnError("passkeys need https, or http on localhost")


def normalize_origin(origin: str) -> str:
    parts = urlsplit(origin)
    netloc = (parts.hostname or "").lower()
    if parts.port is not None:
        netloc += ":%d" % parts.port
    return "%s://%s" % (parts.scheme, netloc)


def _client_data(raw_b64: Any, expected_type: str, expected_challenge: bytes,
                 expected_origin: str) -> bytes:
    raw = b64url_decode(raw_b64, "the client data")
    if len(raw) > 4096:
        raise WebAuthnError("the client data is too large")
    try:
        cd = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WebAuthnError("the client data is not JSON")
    if not isinstance(cd, dict):
        raise WebAuthnError("the client data is not an object")
    if cd.get("type") != expected_type:
        raise WebAuthnError("the passkey answered a different kind of request")
    got = b64url_decode(cd.get("challenge"), "the challenge")
    import hmac as _hmac
    if not _hmac.compare_digest(got, expected_challenge):
        raise WebAuthnError("the passkey signed a different request")
    origin = cd.get("origin")
    if not isinstance(origin, str):
        raise WebAuthnError("the client data has no origin")
    try:
        if normalize_origin(origin) != normalize_origin(expected_origin):
            raise WebAuthnError("the passkey was used on a different page")
    except ValueError:
        raise WebAuthnError("the client data origin is not valid")
    if cd.get("crossOrigin") is True:
        raise WebAuthnError("the passkey was used from inside another site")
    return raw


def _auth_data_header(auth: bytes, rp_id: str) -> tuple:
    if len(auth) < 37:
        raise WebAuthnError("the authenticator data is cut short")
    import hmac as _hmac
    if not _hmac.compare_digest(auth[:32], hashlib.sha256(rp_id.encode("utf-8")).digest()):
        raise WebAuthnError("the passkey belongs to a different site")
    flags = auth[32]
    if not flags & FLAG_UP:
        raise WebAuthnError("the passkey did not confirm the owner was present")
    if not flags & FLAG_UV:
        raise WebAuthnError("the passkey did not verify the owner (Face ID, fingerprint or PIN)")
    sign_count = int.from_bytes(auth[33:37], "big")
    return flags, sign_count


def cose_p256_key(cose: Any) -> tuple:
    """(x, y) ints from a COSE EC2 ES256 P-256 public key map."""
    if not isinstance(cose, dict):
        raise WebAuthnError("the passkey public key is not a COSE key")
    if cose.get(1) != 2 or cose.get(3) != COSE_ALG_ES256 or cose.get(-1) != 1:
        raise WebAuthnError(
            "this passkey uses a key type myCEO Pack doesn't support yet (it needs ES256 / P-256)")
    x, y = cose.get(-2), cose.get(-3)
    if not (isinstance(x, bytes) and isinstance(y, bytes) and len(x) == 32 and len(y) == 32):
        raise WebAuthnError("the passkey public key is malformed")
    xi, yi = int.from_bytes(x, "big"), int.from_bytes(y, "big")
    if not on_curve(xi, yi):
        raise WebAuthnError("the passkey public key is not on the curve")
    return xi, yi


def verify_registration(response: Any, expected_challenge: bytes, expected_origin: str) -> dict:
    """Check a ``navigator.credentials.create`` result.

    ``response``: {"id", "client_data_json", "attestation_object"} with
    base64url values (``id`` is the credential's rawId). Returns
    {"credential_id", "x", "y", "rp_id", "origin", "sign_count"} with x, y
    as 64-char hex. Raises WebAuthnError."""
    if not isinstance(response, dict):
        raise WebAuthnError("the passkey response is missing")
    rp_id = origin_rp_id(expected_origin)
    _client_data(response.get("client_data_json"), "webauthn.create", expected_challenge, expected_origin)
    att = cbor_decode(b64url_decode(response.get("attestation_object"), "the attestation"))
    if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes) \
            or not isinstance(att.get("fmt"), str):
        raise WebAuthnError("the attestation is malformed")
    auth = att["authData"]
    flags, sign_count = _auth_data_header(auth, rp_id)
    if not flags & FLAG_AT:
        raise WebAuthnError("the passkey response has no new key in it")
    pos = 37 + 16   # aaguid
    if len(auth) < pos + 2:
        raise WebAuthnError("the authenticator data is cut short")
    cred_len = int.from_bytes(auth[pos:pos + 2], "big")
    pos += 2
    if cred_len == 0 or cred_len > 1023 or len(auth) < pos + cred_len:
        raise WebAuthnError("the passkey id is malformed")
    cred_id = auth[pos:pos + cred_len]
    pos += cred_len
    cose, rest = cbor_decode(auth[pos:], allow_rest=True)
    if rest and not flags & FLAG_ED:
        raise WebAuthnError("the authenticator data has extra bytes")
    x, y = cose_p256_key(cose)
    reported = b64url_decode(response.get("id"), "the passkey id")
    import hmac as _hmac
    if not _hmac.compare_digest(reported, cred_id):
        raise WebAuthnError("the passkey id doesn't match its key")
    return {"credential_id": b64url_encode(cred_id), "x": "%064x" % x, "y": "%064x" % y,
            "rp_id": rp_id, "origin": normalize_origin(expected_origin), "sign_count": sign_count}


def verify_assertion(response: Any, expected_challenge: bytes, expected_origin: str,
                     public_x: str, public_y: str) -> dict:
    """Check a ``navigator.credentials.get`` result for one enrolled key.

    ``response``: {"id", "client_data_json", "authenticator_data",
    "signature"} (base64url). Returns {"sign_count", "flags"}. Raises
    WebAuthnError on any failure, including a bad signature."""
    if not isinstance(response, dict):
        raise WebAuthnError("the passkey response is missing")
    rp_id = origin_rp_id(expected_origin)
    client_raw = _client_data(response.get("client_data_json"), "webauthn.get",
                              expected_challenge, expected_origin)
    auth = b64url_decode(response.get("authenticator_data"), "the authenticator data")
    if len(auth) > 4096:
        raise WebAuthnError("the authenticator data is too large")
    flags, sign_count = _auth_data_header(auth, rp_id)
    r, s = parse_der_signature(b64url_decode(response.get("signature"), "the signature"))
    try:
        qx, qy = int(public_x, 16), int(public_y, 16)
    except (TypeError, ValueError):
        raise WebAuthnError("the stored passkey key is malformed")
    digest = hashlib.sha256(auth + hashlib.sha256(client_raw).digest()).digest()
    if not ecdsa_p256_verify(qx, qy, digest, r, s):
        raise WebAuthnError("the passkey signature doesn't check out")
    return {"sign_count": sign_count, "flags": flags}


def challenge_for(payload: dict) -> bytes:
    """The 32-byte challenge for a payload: SHA-256 of its canonical JSON.
    The passkey signs this, so the signature covers every payload field."""
    canon = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).digest()

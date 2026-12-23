"""Stage 2, part 1: owner passkeys (review #14).

The verifier (webauthn.py) is checked against the RFC 6979 P-256 test
vector and against a software authenticator defined here (test-only: real
passkeys sign on the owner's device). The registry flow is checked end to
end: enroll, endorse a second passkey, approve a task with a passkey, and
the gate recording whether each matched ticket was passkey-signed (warn
mode: nothing blocks on it yet). Real SQLite registry in a temp dir.
"""

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gate  # noqa: E402
import tasks as T  # noqa: E402
import webauthn as W  # noqa: E402

ORIGIN = "http://localhost:9119"
ARGS = {"command": "echo fictional price change"}


# ---------- a software authenticator (tests only) ----------

def _cbor(obj) -> bytes:
    def head(major, n):
        if n < 24:
            return bytes([major << 5 | n])
        for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size):
                return bytes([major << 5 | info]) + n.to_bytes(size, "big")
        raise ValueError
    if obj is None:
        return b"\xf6"
    if isinstance(obj, bool):
        return bytes([0xF5 if obj else 0xF4])
    if isinstance(obj, int):
        return head(0, obj) if obj >= 0 else head(1, -1 - obj)
    if isinstance(obj, bytes):
        return head(2, len(obj)) + obj
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        return head(3, len(b)) + b
    if isinstance(obj, list):
        return head(4, len(obj)) + b"".join(_cbor(x) for x in obj)
    if isinstance(obj, dict):
        return head(5, len(obj)) + b"".join(_cbor(k) + _cbor(v) for k, v in obj.items())
    raise TypeError(obj)


def _der_int(v: int) -> bytes:
    b = v.to_bytes((v.bit_length() + 7) // 8 or 1, "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return b"\x02" + bytes([len(b)]) + b


def _der(r: int, s: int) -> bytes:
    body = _der_int(r) + _der_int(s)
    return b"\x30" + bytes([len(body)]) + body


class SoftKey:
    """A P-256 passkey held in memory."""

    def __init__(self, alg=-7):
        self.d = secrets.randbelow(W.N - 1) + 1
        self.x, self.y = W._to_affine(W._shamir(self.d, 0, W.GX, W.GY))
        self.cred = secrets.token_bytes(16)
        self.alg = alg
        self.count = 0

    @property
    def id(self):
        return W.b64url_encode(self.cred)

    def sign(self, digest: bytes) -> bytes:
        e = int.from_bytes(digest, "big")
        while True:
            k = secrets.randbelow(W.N - 1) + 1
            r = W._to_affine(W._shamir(k, 0, W.GX, W.GY))[0] % W.N
            s = pow(k, -1, W.N) * (e + r * self.d) % W.N
            if r and s:
                return _der(r, s)

    def _client(self, typ, challenge_b64, origin, cross=False):
        return json.dumps({"type": typ, "challenge": challenge_b64, "origin": origin,
                           "crossOrigin": cross}).encode()

    def create(self, options, origin=ORIGIN, flags=0x45, rp_id=None, cross=False):
        rp = rp_id or options["rp"]["id"]
        cose = {1: 2, 3: self.alg, -1: 1, -2: self.x.to_bytes(32, "big"), -3: self.y.to_bytes(32, "big")}
        auth = (hashlib.sha256(rp.encode()).digest() + bytes([flags]) + (0).to_bytes(4, "big")
                + bytes(16) + len(self.cred).to_bytes(2, "big") + self.cred + _cbor(cose))
        att = _cbor({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": self.id,
                "client_data_json": W.b64url_encode(self._client("webauthn.create", options["challenge"], origin, cross)),
                "attestation_object": W.b64url_encode(att)}

    def get(self, options, origin=ORIGIN, flags=0x05, rp_id=None, challenge=None):
        self.count += 1
        rp = rp_id or options["rpId"]
        auth = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big")
        client = self._client("webauthn.get", challenge or options["challenge"], origin)
        sig = self.sign(hashlib.sha256(auth + hashlib.sha256(client).digest()).digest())
        return {"id": self.id, "client_data_json": W.b64url_encode(client),
                "authenticator_data": W.b64url_encode(auth), "signature": W.b64url_encode(sig)}


# ---------- the verifier ----------

class TestP256(unittest.TestCase):
    # RFC 6979 A.2.5: P-256, SHA-256, message "sample".
    QX = 0x60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6
    QY = 0x7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299
    R = 0xEFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716
    S = 0xF7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8

    def test_rfc6979_vector(self):
        d = hashlib.sha256(b"sample").digest()
        self.assertTrue(W.ecdsa_p256_verify(self.QX, self.QY, d, self.R, self.S))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, hashlib.sha256(b"Sample").digest(), self.R, self.S))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, d, self.R, self.S ^ 1))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, d, self.R ^ 1, self.S))

    def test_bad_inputs_never_verify(self):
        d = hashlib.sha256(b"sample").digest()
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY ^ 1, d, self.R, self.S))   # off the curve
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, d, 0, self.S))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, d, self.R, W.N))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, d[:31], self.R, self.S))
        self.assertFalse(W.ecdsa_p256_verify(self.QX, self.QY, "nope", self.R, self.S))

    def test_soft_key_round_trip(self):
        for _ in range(10):
            k = SoftKey()
            dg = hashlib.sha256(secrets.token_bytes(40)).digest()
            r, s = W.parse_der_signature(k.sign(dg))
            self.assertTrue(W.ecdsa_p256_verify(k.x, k.y, dg, r, s))
            self.assertFalse(W.ecdsa_p256_verify(SoftKey().x, SoftKey().y, dg, r, s))

    def test_strict_der(self):
        good = _der(5, 7)
        self.assertEqual(W.parse_der_signature(good), (5, 7))
        for bad in (good + b"\x00", b"\x30\x06\x02\x01\x85\x02\x01\x07",          # trailing, negative
                    b"\x30\x07\x02\x02\x00\x05\x02\x01\x07",                    # non-minimal
                    b"\x31" + good[1:], good[:-1], b""):
            with self.assertRaises(W.WebAuthnError):
                W.parse_der_signature(bad)


class TestCbor(unittest.TestCase):
    def test_round_trip(self):
        obj = {"fmt": "none", 1: [1, -7, b"\x00\x01", True, None], -2: "x"}
        self.assertEqual(W.cbor_decode(_cbor(obj)), obj)
        self.assertEqual(W.cbor_decode(_cbor(5) + b"rest", allow_rest=True), (5, b"rest"))

    def test_rejects_what_webauthn_never_sends(self):
        for bad in (b"\xc0\x01",               # tag
                    b"\x9f\x01\xff",           # indefinite array
                    b"\xf9\x00\x00",           # half float
                    _cbor(1) + b"\x00",        # trailing bytes
                    b"\xa2\x01\x01\x01\x02",   # repeated key
                    b"\x81" * 12 + b"\x01",    # nested too deep
                    b"\x45ab"):                # cut short
            with self.assertRaises(W.WebAuthnError, msg=bad):
                W.cbor_decode(bad)


class TestOrigins(unittest.TestCase):
    def test_which_pages_can_use_passkeys(self):
        self.assertEqual(W.origin_rp_id("http://localhost:9119"), "localhost")
        self.assertEqual(W.origin_rp_id("https://ceo.example.com"), "ceo.example.com")
        for bad in ("http://ceo.example.com", "http://127.0.0.1:9119", "https://[::1]:9119",
                    "http://localhost:9119/path", "ftp://localhost", "", None):
            with self.assertRaises(W.WebAuthnError, msg=bad):
                W.origin_rp_id(bad)

    def test_ip_address_says_what_to_do(self):
        with self.assertRaises(W.WebAuthnError) as cm:
            W.origin_rp_id("http://127.0.0.1:9119")
        self.assertIn("localhost", str(cm.exception))


class TestCeremonies(unittest.TestCase):
    def setUp(self):
        self.key = SoftKey()
        self.ch = secrets.token_bytes(32)
        self.opts = {"challenge": W.b64url_encode(self.ch), "rp": {"id": "localhost"}, "rpId": "localhost"}

    def test_registration(self):
        out = W.verify_registration(self.key.create(self.opts), self.ch, ORIGIN)
        self.assertEqual((out["credential_id"], int(out["x"], 16), int(out["y"], 16)),
                         (self.key.id, self.key.x, self.key.y))
        self.assertEqual(out["rp_id"], "localhost")

    def test_registration_refusals(self):
        cases = [
            (self.key.create(self.opts), secrets.token_bytes(32), ORIGIN),               # other challenge
            (self.key.create(self.opts, origin="http://localhost:1"), self.ch, ORIGIN),  # other page
            (self.key.create(self.opts, rp_id="evil.localhost"), self.ch, ORIGIN),       # other site
            (self.key.create(self.opts, flags=0x41), self.ch, ORIGIN),                   # no user verification
            (self.key.create(self.opts, cross=True), self.ch, ORIGIN),                   # framed
            (SoftKey(alg=-257).create(self.opts), self.ch, ORIGIN),                      # RSA, not ES256
        ]
        for resp, ch, origin in cases:
            with self.assertRaises(W.WebAuthnError):
                W.verify_registration(resp, ch, origin)
        resp = self.key.create(self.opts)
        resp["id"] = SoftKey().id
        with self.assertRaises(W.WebAuthnError):
            W.verify_registration(resp, self.ch, ORIGIN)

    def test_assertion(self):
        x, y = "%064x" % self.key.x, "%064x" % self.key.y
        W.verify_assertion(self.key.get(self.opts), self.ch, ORIGIN, x, y)
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion(self.key.get(self.opts), secrets.token_bytes(32), ORIGIN, x, y)
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion(self.key.get(self.opts, flags=0x01), self.ch, ORIGIN, x, y)
        other = SoftKey()
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion(self.key.get(self.opts), self.ch, ORIGIN, "%064x" % other.x, "%064x" % other.y)
        resp = self.key.get(self.opts)
        auth = bytearray(W.b64url_decode(resp["authenticator_data"]))
        auth[-1] ^= 1   # a different counter than the one signed
        resp["authenticator_data"] = W.b64url_encode(bytes(auth))
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion(resp, self.ch, ORIGIN, x, y)


# ---------- the registry flow ----------

class _Reg(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "reg.db")
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        T.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self._tmp.cleanup()

    def enroll(self, key=None, endorser=None, label="Laptop"):
        key = key or SoftKey()
        b = T.begin_passkey_registration(ORIGIN, label)
        out = T.finish_passkey_registration(b["challenge_id"], key.create(b["options"]))
        if out["status"] == "needs_endorsement":
            out = T.endorse_passkey_registration(out["challenge_id"], endorser.get(out["options"]))
        self.assertEqual(out["status"], "enrolled")
        return key

    def proposed_task(self):
        run = T.create_task_run("Change fictional prices", "CEO")
        return T.create_task(run, "CRO", "Change the price list", approval_required=True,
                             tool_name="terminal", arguments=ARGS)

    def approve_with(self, key, task_id):
        b = T.begin_passkey_approval(task_id, ORIGIN)
        pk = T.take_passkey_approval(b["challenge_id"], task_id, key.get(b["options"]))
        self.assertTrue(T.approve_task(task_id, "owner", minted_via="passkey", passkey=pk))
        return T.find_live_token("terminal", T.canonical_args_hash(ARGS))

    def sql(self, q, *p):
        with closing(sqlite3.connect(self.db)) as c:
            c.execute(q, p)
            c.commit()


class TestEnrollment(_Reg):
    def test_first_passkey_and_summary_has_no_key_material(self):
        key = self.enroll()
        s = T.passkey_summary()
        self.assertEqual((s["count"], s["untrusted_count"]), (1, 0))
        self.assertEqual(s["passkeys"][0]["id"], key.id)
        self.assertEqual(s["passkeys"][0]["site"], "localhost")
        blob = json.dumps(s)
        self.assertNotIn("%064x" % key.x, blob)

    def test_second_passkey_needs_an_existing_one(self):
        first = self.enroll()
        b = T.begin_passkey_registration(ORIGIN, "Phone")
        self.assertTrue(b["needs_endorsement"])
        second = SoftKey()
        out = T.finish_passkey_registration(b["challenge_id"], second.create(b["options"]))
        self.assertEqual(out["status"], "needs_endorsement")
        self.assertEqual([c["id"] for c in out["options"]["allowCredentials"]], [first.id])
        # The new key can't OK itself.
        with self.assertRaises(T.PasskeyError):
            T.endorse_passkey_registration(out["challenge_id"], second.get(out["options"]))
        self.assertEqual(T.passkey_summary()["count"], 1)
        self.enroll(second, endorser=first)
        self.assertEqual(T.passkey_summary()["count"], 2)

    def test_a_row_written_straight_into_the_registry_is_not_trusted(self):
        self.enroll()
        rogue = SoftKey()
        self.sql("INSERT INTO passkeys (credential_id, public_x, public_y, rp_id, origin, created_at) "
                 "VALUES (?, ?, ?, 'localhost', ?, ?)", rogue.id, "%064x" % rogue.x, "%064x" % rogue.y,
                 ORIGIN, datetime.now(timezone.utc).isoformat())
        s = T.passkey_summary()
        self.assertEqual((s["count"], s["untrusted_count"]), (1, 1))
        task = self.proposed_task()
        b = T.begin_passkey_approval(task, ORIGIN)
        with self.assertRaises(T.PasskeyError):
            T.take_passkey_approval(b["challenge_id"], task, rogue.get(b["options"]))

    def test_a_forged_endorsement_is_not_trusted(self):
        first = self.enroll()
        rogue = SoftKey()
        self.sql("INSERT INTO passkeys (credential_id, public_x, public_y, rp_id, origin, created_at, "
                 "endorsed_by, endorsement) VALUES (?, ?, ?, 'localhost', ?, ?, ?, ?)",
                 rogue.id, "%064x" % rogue.x, "%064x" % rogue.y, ORIGIN,
                 datetime.now(timezone.utc).isoformat(), first.id, json.dumps({"payload": {}, "response": {}}))
        self.assertEqual(T.passkey_summary()["untrusted_count"], 1)

    def test_challenges_are_single_use_and_expire(self):
        key = SoftKey()
        b = T.begin_passkey_registration(ORIGIN)
        resp = key.create(b["options"])
        T.finish_passkey_registration(b["challenge_id"], resp)
        with self.assertRaises(T.PasskeyError):
            T.finish_passkey_registration(b["challenge_id"], resp)
        b = T.begin_passkey_registration(ORIGIN)
        self.sql("UPDATE passkey_challenges SET expires_at = ? WHERE challenge_id = ?",
                 (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), b["challenge_id"])
        with self.assertRaises(T.PasskeyError) as cm:
            T.finish_passkey_registration(b["challenge_id"], SoftKey().create(b["options"]))
        self.assertIn("timed out", str(cm.exception))

    def test_ip_address_origin_is_refused_in_plain_words(self):
        with self.assertRaises(T.PasskeyError) as cm:
            T.begin_passkey_registration("http://127.0.0.1:9119")
        self.assertIn("localhost", str(cm.exception))

    def test_the_last_passkey_cant_be_removed(self):
        only = self.enroll()
        with self.assertRaises(T.PasskeyError) as cm:
            T.begin_passkey_removal(only.id, ORIGIN)
        self.assertIn("only passkey", str(cm.exception))

    def test_removal_takes_a_passkey(self):
        first = self.enroll()
        second = self.enroll(endorser=first)
        b = T.begin_passkey_removal(first.id, ORIGIN)
        with self.assertRaises(T.PasskeyError):
            T.finish_passkey_removal(b["challenge_id"], SoftKey().get(b["options"]))
        b = T.begin_passkey_removal(first.id, ORIGIN)
        T.finish_passkey_removal(b["challenge_id"], second.get(b["options"]))
        self.assertEqual([k["id"] for k in T.passkey_summary()["passkeys"]], [second.id])
        # A key endorsed by a since-removed key stays trusted.
        self.assertEqual(T.passkey_summary()["untrusted_count"], 0)


class TestPasskeyApproval(_Reg):
    def test_approval_ticket_carries_the_passkey_signature(self):
        key = self.enroll()
        task = self.proposed_task()
        tok = self.approve_with(key, task)
        self.assertIsNotNone(tok)
        self.assertEqual(tok["minted_via"], "passkey")
        self.assertEqual(tok["passkey_cred"], key.id)
        self.assertEqual(T.ticket_passkey_state(tok), "ok")
        self.assertEqual(json.loads(tok["passkey_payload"])["expires_at"], tok["expires_at"])
        self.assertEqual(T.ticket_signature_state(tok), "ok")   # still HMAC-signed too

    def test_slash_approval_has_no_passkey(self):
        task = self.proposed_task()
        self.assertTrue(T.approve_task(task, "owner", minted_via="slash"))
        tok = T.find_live_token("terminal", T.canonical_args_hash(ARGS))
        self.assertEqual(T.ticket_passkey_state(tok), "none")

    def test_editing_the_ticket_breaks_the_passkey_signature(self):
        key = self.enroll()
        tok = self.approve_with(key, self.proposed_task())
        for col, val in (("expires_at", (datetime.now(timezone.utc) + timedelta(days=9)).isoformat()),
                         ("args_hash", "0" * 64), ("task_id", "other")):
            row = dict(tok, **{col: val})
            self.assertEqual(T.ticket_passkey_state(row), "invalid", col)
        pl = json.loads(tok["passkey_payload"])
        pl["expires_at"] = "2099-01-01T00:00:00+00:00"
        self.assertEqual(T.ticket_passkey_state(dict(tok, passkey_payload=json.dumps(pl),
                                                     expires_at=pl["expires_at"])), "invalid")
        self.assertEqual(T.ticket_passkey_state(dict(tok, passkey_cred=SoftKey().id)), "invalid")

    def test_a_removed_passkey_no_longer_vouches(self):
        first = self.enroll()
        second = self.enroll(endorser=first)
        tok = self.approve_with(first, self.proposed_task())
        b = T.begin_passkey_removal(first.id, ORIGIN)
        T.finish_passkey_removal(b["challenge_id"], second.get(b["options"]))
        self.assertEqual(T.ticket_passkey_state(tok), "invalid")

    def test_challenge_is_for_one_task_only(self):
        key = self.enroll()
        a, b_task = self.proposed_task(), self.proposed_task()
        b = T.begin_passkey_approval(a, ORIGIN)
        with self.assertRaises(T.PasskeyError):
            T.take_passkey_approval(b["challenge_id"], b_task, key.get(b["options"]))

    def test_begin_needs_a_waiting_task_with_an_action(self):
        self.enroll()
        run = T.create_task_run("Plan", "CEO")
        plain = T.create_task(run, "CMO", "Write a post")
        with self.assertRaises(T.PasskeyError):
            T.begin_passkey_approval(plain, ORIGIN)
        no_action = T.create_task(run, "CFO", "Sign the lease", approval_required=True)
        with self.assertRaises(T.PasskeyError) as cm:
            T.begin_passkey_approval(no_action, ORIGIN)
        self.assertIn("no recorded action", str(cm.exception))

    def test_no_passkey_for_this_address(self):
        task = self.proposed_task()
        with self.assertRaises(T.PasskeyError) as cm:
            T.begin_passkey_approval(task, ORIGIN)
        self.assertIn("No approval passkey", str(cm.exception))


class TestGateRecordsPasskey(_Reg):
    def _audit_passkey(self):
        with closing(sqlite3.connect(self.db)) as c:
            return c.execute("SELECT decision, passkey FROM gate_audit WHERE tool_name = 'terminal' "
                             "ORDER BY id DESC LIMIT 1").fetchone()

    def test_warn_mode_records_passkey_state(self):
        key = self.enroll()
        task = self.proposed_task()
        self.approve_with(key, task)
        T.move_to_assigned(task)
        out = gate.decide_pre_tool_call("terminal", ARGS, session_id="s1", db_path=None)
        self.assertEqual((out["decision"], out.get("passkey")), ("would_allow", "ok"))
        self.assertEqual(self._audit_passkey(), ("would_allow", "ok"))
        self.assertIsNone(gate._on_pre_tool_call("terminal", ARGS, session_id="s1"))   # still warn-only

    def test_hmac_only_ticket_is_recorded_as_none(self):
        task = self.proposed_task()
        T.approve_task(task, "owner", minted_via="slash")
        T.move_to_assigned(task)
        out = gate.decide_pre_tool_call("terminal", ARGS, session_id="s1", db_path=None)
        self.assertEqual((out["decision"], out.get("passkey")), ("would_allow", "none"))


class TestDashboardRoutes(_Reg):
    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("ceo_pack_pk_dash", ROOT / "dashboard" / "plugin_api.py")
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.api._DB_READY = False

    def test_enroll_and_approve_through_the_routes(self):
        key = SoftKey()
        b = self.api.passkey_register_begin({"origin": ORIGIN, "label": "  MacBook   Touch ID "})
        out = self.api.passkey_register_finish({"challenge_id": b["challenge_id"], "credential": key.create(b["options"])})
        self.assertEqual(out["passkey"]["label"], "MacBook Touch ID")
        self.assertEqual(self.api.passkeys_route()["count"], 1)

        task = self.proposed_task()
        code = T.confirm_code(T.canonical_args_hash(ARGS))
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.approve_passkey_begin(task, {"origin": ORIGIN, "confirm": "nope"})
        self.assertEqual(cm.exception.status_code, 409)
        b = self.api.approve_passkey_begin(task, {"origin": ORIGIN, "confirm": code})
        res = self.api.approve_task_route(task, {"confirm": code, "passkey": {
            "challenge_id": b["challenge_id"], "credential": key.get(b["options"])}})
        self.assertTrue(res["token_minted"])
        self.assertTrue(res["passkey_signed"])

    def test_a_bad_passkey_answer_approves_nothing(self):
        key = self.enroll()
        task = self.proposed_task()
        code = T.confirm_code(T.canonical_args_hash(ARGS))
        b = self.api.approve_passkey_begin(task, {"origin": ORIGIN, "confirm": code})
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.approve_task_route(task, {"confirm": code, "passkey": {
                "challenge_id": b["challenge_id"], "credential": SoftKey().get(b["options"])}})
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(T.get_task(task)["status"], "proposed")
        self.assertIsNotNone(key)

    def test_plain_approval_still_works_in_warn_mode(self):
        self.enroll()
        task = self.proposed_task()
        res = self.api.approve_task_route(task, {"confirm": T.confirm_code(T.canonical_args_hash(ARGS))})
        self.assertTrue(res["token_minted"])
        self.assertFalse(res["passkey_signed"])


class TestOwnToolsMatchManifest(unittest.TestCase):
    def test_gate_exempts_exactly_the_plugins_own_tools(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        m = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(m["provides_tools"]), set(gate._OWN_TOOLS))


if __name__ == "__main__":
    unittest.main()

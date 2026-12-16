"""OAuth/account helpers (auth.py) on a temp SQLite DB. Fictional data."""

import base64
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["CEO_PACK_AUTH_SECRET"] = "x" * 40

import auth  # noqa: E402
import tasks  # noqa: E402

ISS, RES = "https://cp.example", "https://cp.example/mcp"


def _pkce():
    v = "v" * 50
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "a.db")
        tasks.init_db(self.db)
        auth.ensure_schema(self.db)
        self.client = auth.register_client({"redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"]}, self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _code(self, user, challenge):
        return auth.issue_code(self.client["client_id"], user["id"], self.client["redirect_uris"][0], challenge, "board", RES, self.db)

    def test_redirects_limited_to_chatgpt_or_localhost(self):
        with self.assertRaises(auth.AuthError):
            auth.register_client({"redirect_uris": ["https://evil.example/cb"]}, self.db)
        auth.register_client({"redirect_uris": ["http://localhost:6274/cb"]}, self.db)

    def test_claude_callback_allowed_on_its_exact_path_only(self):
        for ok in ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"):
            auth.register_client({"redirect_uris": [ok]}, self.db)
        for bad in ("https://claude.ai/other", "https://claude.ai/api/mcp/auth_callback?x=1",
                    "http://claude.ai/api/mcp/auth_callback", "https://claude.ai.evil.example/api/mcp/auth_callback",
                    "https://claude.ai:8443/api/mcp/auth_callback", "https://evil.example/api/mcp/auth_callback"):
            with self.assertRaises(auth.AuthError):
                auth.register_client({"redirect_uris": [bad]}, self.db)

    def test_failed_sign_ins_lock_the_email_then_clear_on_success(self):
        auth.sign_in("lock@example.com", "password123", create=True, db_path=self.db, ip="198.51.100.1")
        for _ in range(auth.MAX_FAILS_PER_EMAIL):
            with self.assertRaises(auth.AuthError) as cm:
                auth.sign_in("lock@example.com", "wrongpass1", db_path=self.db, ip="198.51.100.1")
            self.assertIn("wrong", cm.exception.description)
        with self.assertRaises(auth.AuthError) as cm:  # right password, still locked
            auth.sign_in("lock@example.com", "password123", db_path=self.db, ip="198.51.100.2")
        self.assertIn("Too many", cm.exception.description)
        with tasks._connect(self.db) as conn:  # window passes
            conn.execute("UPDATE auth_attempts SET at = ?", ("2000-01-01T00:00:00+00:00",))
        auth.sign_in("lock@example.com", "password123", db_path=self.db, ip="198.51.100.1")
        with tasks._connect(self.db) as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM auth_attempts WHERE key_hash = ?",
                             (auth._attempt_key("email", "lock@example.com"),)).fetchone()["n"]
        self.assertEqual(n, 0)  # a good sign-in clears the email's failures

    def test_failed_sign_ins_lock_the_address_across_emails(self):
        for i in range(auth.MAX_FAILS_PER_IP):
            with self.assertRaises(auth.AuthError):
                auth.sign_in("u%d@example.com" % i, "wrongpass1", db_path=self.db, ip="203.0.113.9")
        with self.assertRaises(auth.AuthError) as cm:
            auth.sign_in("fresh@example.com", "wrongpass1", db_path=self.db, ip="203.0.113.9")
        self.assertIn("Too many", cm.exception.description)
        with self.assertRaises(auth.AuthError) as cm:  # another address is unaffected
            auth.sign_in("fresh@example.com", "wrongpass1", db_path=self.db, ip="203.0.113.10")
        self.assertIn("wrong", cm.exception.description)

    def test_new_accounts_limited_per_address(self):
        for i in range(auth.MAX_SIGNUPS_PER_IP):
            auth.sign_in("n%d@example.com" % i, "password123", create=True, db_path=self.db, ip="192.0.2.7")
        with self.assertRaises(auth.AuthError):
            auth.sign_in("extra@example.com", "password123", create=True, db_path=self.db, ip="192.0.2.7")
        auth.sign_in("extra@example.com", "password123", create=True, db_path=self.db, ip="192.0.2.8")

    def test_rate_limit_fails_open_without_its_table(self):
        with tasks._connect(self.db) as conn:
            conn.execute("DROP TABLE auth_attempts")
        auth.sign_in("open@example.com", "password123", create=True, db_path=self.db, ip="192.0.2.1")
        with self.assertRaises(auth.AuthError):
            auth.sign_in("open@example.com", "wrongpass1", db_path=self.db, ip="192.0.2.1")
        self.assertEqual(auth.sign_in("open@example.com", "password123", db_path=self.db)["email"], "open@example.com")

    def test_signup_signin_and_wrong_password(self):
        u = auth.sign_in("A@Example.com", "password123", create=True, db_path=self.db)
        self.assertEqual(auth.sign_in("a@example.com", "password123", db_path=self.db)["id"], u["id"])
        with self.assertRaises(auth.AuthError):
            auth.sign_in("a@example.com", "nope-nope-nope", db_path=self.db)
        with self.assertRaises(auth.AuthError):
            auth.sign_in("a@example.com", "password123", create=True, db_path=self.db)

    def test_code_exchange_pkce_and_single_use(self):
        u = auth.sign_in("b@example.com", "password123", create=True, db_path=self.db)
        v, c = _pkce()
        code = self._code(u, c)
        form = {"code": code, "client_id": self.client["client_id"], "redirect_uri": self.client["redirect_uris"][0], "code_verifier": "w" * 50}
        with self.assertRaises(auth.AuthError):          # wrong verifier burns the code
            auth.exchange_code(form, ISS, RES, self.db)
        code = self._code(u, c)
        form.update(code=code, code_verifier=v)
        out = auth.exchange_code(form, ISS, RES, self.db)
        claims = auth.verify_access_token(out["access_token"], ISS, {RES})
        self.assertEqual(claims["sub"], u["id"])
        with self.assertRaises(auth.AuthError):
            auth.exchange_code(form, ISS, RES, self.db)

    def test_token_audience_issuer_and_tamper(self):
        u = auth.sign_in("c@example.com", "password123", create=True, db_path=self.db)
        v, c = _pkce()
        out = auth.exchange_code({"code": self._code(u, c), "client_id": self.client["client_id"],
                                  "redirect_uri": self.client["redirect_uris"][0], "code_verifier": v}, ISS, RES, self.db)
        t = out["access_token"]
        self.assertIsNone(auth.verify_access_token(t, "https://other", {RES}))
        self.assertIsNone(auth.verify_access_token(t, ISS, {"https://other/mcp"}))
        self.assertIsNone(auth.verify_access_token(t[:-2] + "xx", ISS, {RES}))

    def test_refresh_rotates(self):
        u = auth.sign_in("d@example.com", "password123", create=True, db_path=self.db)
        v, c = _pkce()
        out = auth.exchange_code({"code": self._code(u, c), "client_id": self.client["client_id"],
                                  "redirect_uri": self.client["redirect_uris"][0], "code_verifier": v}, ISS, RES, self.db)
        f = {"refresh_token": out["refresh_token"], "client_id": self.client["client_id"]}
        new = auth.refresh_tokens(f, ISS, RES, self.db)
        self.assertNotEqual(new["refresh_token"], out["refresh_token"])
        with self.assertRaises(auth.AuthError):
            auth.refresh_tokens(f, ISS, RES, self.db)

    def test_session_cookie(self):
        s = auth.make_session("user-1")
        self.assertEqual(auth.read_session(s), "user-1")
        self.assertIsNone(auth.read_session(s[:-2] + "zz"))


if __name__ == "__main__":
    unittest.main()

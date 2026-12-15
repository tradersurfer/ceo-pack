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

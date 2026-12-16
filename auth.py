"""OAuth 2.1 authorization server + accounts for the hosted CEO Pack MCP server.

Stdlib only (hmac/hashlib/secrets). Implements what ChatGPT needs:
  - RFC 9728 protected-resource metadata and RFC 8414 AS metadata (in mcp_server)
  - Dynamic Client Registration (public clients, token auth "none")
  - Authorization code + PKCE S256, `iss` returned on the redirect
  - Short-lived HS256 access tokens (aud = the resource ChatGPT sent),
    rotating opaque refresh tokens (stored hashed)
  - Email + password accounts (scrypt), and a signed session cookie used by
    the owner-approval page.

Storage goes through tasks._connect, so it is Postgres (schema ceo_pack) on the
hosted server and SQLite in local tests. Auth tables are not owner-scoped.
Requires CEO_PACK_AUTH_SECRET (>= 32 chars); without it every auth call fails
closed.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

try:
    from . import tasks
except ImportError:
    import tasks

SCOPE = "board"
ACCESS_TTL = 3600                      # 1 hour
REFRESH_TTL = 60 * 60 * 24 * 60        # 60 days
CODE_TTL = 300                         # 5 minutes
SESSION_TTL = 60 * 60 * 12             # approval-page session, 12 hours
SESSION_COOKIE = "ceo_pack_session"

# DCR clients may only register redirects to ChatGPT/OpenAI, to Claude's
# connector callback, or to localhost (MCP Inspector, Claude Code). This stops
# a third party registering its own redirect.
_ALLOWED_REDIRECT_HOSTS = {"chatgpt.com", "chat.openai.com", "platform.openai.com"}
# Claude's callback is one fixed path; accept only that path, on its two domains.
_CLAUDE_REDIRECTS = {("claude.ai", "/api/mcp/auth_callback"), ("claude.com", "/api/mcp/auth_callback")}
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}
# Sign-in rate limits. Failed sign-ins are counted per email and per client
# address over FAIL_WINDOW; new accounts are counted per client address over
# SIGNUP_WINDOW. Only SHA-256 hashes of the email and address are stored.
FAIL_WINDOW = 15 * 60
MAX_FAILS_PER_EMAIL = 5
MAX_FAILS_PER_IP = 20
SIGNUP_WINDOW = 60 * 60
MAX_SIGNUPS_PER_IP = 10
ATTEMPT_RETENTION = 24 * 60 * 60
_TOO_MANY = "Too many sign-in attempts. Wait 15 minutes and try again."
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")

AUTH_SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY, client_name TEXT, redirect_uris TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_codes (
  code_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, user_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
  code_challenge TEXT NOT NULL, scope TEXT NOT NULL, resource TEXT, expires_at TEXT NOT NULL, used_at TEXT);
CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
  token_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, user_id TEXT NOT NULL, scope TEXT NOT NULL,
  resource TEXT, expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS auth_attempts (
  key_hash TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_auth_attempts ON auth_attempts(key_hash, kind, at);
"""


class AuthError(Exception):
    def __init__(self, error, description=""):
        super().__init__(description or error)
        self.error = error
        self.description = description


# ---------------------------------------------------------------- helpers

def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _secret() -> bytes:
    s = os.environ.get("CEO_PACK_AUTH_SECRET", "")
    if len(s) < 32:
        raise AuthError("server_error", "auth is not configured")
    return s.encode("utf-8")


def configured() -> bool:
    return len(os.environ.get("CEO_PACK_AUTH_SECRET", "")) >= 32


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def ensure_schema(db_path: Optional[str] = None) -> None:
    """SQLite only (tests/local). Postgres tables come from pg_schema.sql."""
    if tasks._pg_active(db_path):
        return
    with tasks._connect(db_path) as conn:
        conn.executescript(AUTH_SCHEMA_SQLITE)


# ---------------------------------------------------------------- JWT (HS256)

def jwt_encode(claims: dict) -> str:
    header = _b64e(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64e(json.dumps(claims, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(_secret(), f"{header}.{body}".encode(), hashlib.sha256).digest())
    return f"{header}.{body}.{sig}"


def jwt_decode(token: str) -> Optional[dict]:
    try:
        header, body, sig = token.split(".")
        h = json.loads(_b64d(header))
        if h.get("alg") != "HS256":
            return None
        expect = _b64e(hmac.new(_secret(), f"{header}.{body}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expect, sig):
            return None
        return json.loads(_b64d(body))
    except Exception:
        return None


def verify_access_token(token: str, issuer: str, audiences: set) -> Optional[dict]:
    """Claims if the token is ours, unexpired, for this resource, with our scope."""
    c = jwt_decode(token or "")
    if not c or c.get("typ") != "access":
        return None
    now = int(time.time())
    if c.get("iss") != issuer or c.get("aud") not in audiences:
        return None
    if int(c.get("exp", 0)) <= now or int(c.get("nbf", 0)) > now + 30:
        return None
    if SCOPE not in str(c.get("scope", "")).split():
        return None
    if not c.get("sub"):
        return None
    return c


# ---------------------------------------------------------------- passwords / users

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$%s$%s" % (_b64e(salt), _b64e(dk))


def check_password(pw: str, stored: str) -> bool:
    try:
        kind, salt, dk = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode("utf-8"), salt=_b64d(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got, _b64d(dk))
    except Exception:
        return False


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def get_user(user_id: str, db_path=None) -> Optional[dict]:
    with tasks._connect(db_path) as conn:
        row = conn.execute("SELECT id, email FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def _attempt_key(kind: str, value: str) -> str:
    return _sha(kind + "|" + value)


def _attempts_since(key: str, kind: str, window: int, db_path=None) -> int:
    """Count recent attempts. Fails open (0) if the table is missing or the
    database errors, so a missing migration never blocks sign-in."""
    try:
        with tasks._connect(db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM auth_attempts WHERE key_hash = ? AND kind = ? AND at > ?",
                (key, kind, _iso(_now() - timedelta(seconds=window))),
            ).fetchone()
        return int(row["n"] if row is not None else 0)
    except Exception as ex:  # noqa: BLE001
        print("auth: rate-limit read skipped: %s" % type(ex).__name__, file=sys.stderr)
        return 0


def _record_attempts(pairs, db_path=None) -> None:
    try:
        now = _now()
        with tasks._connect(db_path) as conn:
            for key, kind in pairs:
                conn.execute("INSERT INTO auth_attempts (key_hash, kind, at) VALUES (?, ?, ?)", (key, kind, _iso(now)))
            conn.execute("DELETE FROM auth_attempts WHERE at < ?",
                         (_iso(now - timedelta(seconds=ATTEMPT_RETENTION)),))
    except Exception as ex:  # noqa: BLE001
        print("auth: rate-limit write skipped: %s" % type(ex).__name__, file=sys.stderr)


def _clear_attempts(key: str, kind: str, db_path=None) -> None:
    try:
        with tasks._connect(db_path) as conn:
            conn.execute("DELETE FROM auth_attempts WHERE key_hash = ? AND kind = ?", (key, kind))
    except Exception as ex:  # noqa: BLE001
        print("auth: rate-limit clear skipped: %s" % type(ex).__name__, file=sys.stderr)


def sign_in(email: str, password: str, create: bool = False, db_path=None, ip: Optional[str] = None) -> dict:
    """Return {id, email}. create=True makes a new account (fails if it exists).

    Rate limited: MAX_FAILS_PER_EMAIL failed sign-ins per email and
    MAX_FAILS_PER_IP per client address within FAIL_WINDOW, and
    MAX_SIGNUPS_PER_IP new accounts per address within SIGNUP_WINDOW."""
    email = _norm_email(email)
    if not _EMAIL_RE.match(email):
        raise AuthError("invalid_request", "Enter a valid email address.")
    if len(password or "") < 8:
        raise AuthError("invalid_request", "Password must be at least 8 characters.")
    email_key = _attempt_key("email", email)
    ip_key = _attempt_key("ip", ip) if ip else None
    if create:
        if ip_key and _attempts_since(ip_key, "signup", SIGNUP_WINDOW, db_path) >= MAX_SIGNUPS_PER_IP:
            raise AuthError("access_denied", "Too many new accounts from this network. Try again later.")
    else:
        if (_attempts_since(email_key, "fail", FAIL_WINDOW, db_path) >= MAX_FAILS_PER_EMAIL
                or (ip_key and _attempts_since(ip_key, "fail", FAIL_WINDOW, db_path) >= MAX_FAILS_PER_IP)):
            raise AuthError("access_denied", _TOO_MANY)
    with tasks._connect(db_path) as conn:
        row = conn.execute("SELECT id, email, password_hash FROM users WHERE email = ?", (email,)).fetchone()
        if create:
            if row:
                raise AuthError("access_denied", "An account with that email already exists. Sign in instead.")
            uid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (uid, email, hash_password(password), _iso(_now())),
            )
    if create:
        if ip_key:
            _record_attempts([(ip_key, "signup")], db_path)
        return {"id": uid, "email": email}
    if not row or not check_password(password, row["password_hash"]):
        _record_attempts([(email_key, "fail")] + ([(ip_key, "fail")] if ip_key else []), db_path)
        raise AuthError("access_denied", "Email or password is wrong.")
    _clear_attempts(email_key, "fail", db_path)
    return {"id": row["id"], "email": row["email"]}


# ---------------------------------------------------------------- clients (DCR)

def _redirect_allowed(uri: str) -> bool:
    try:
        p = urlparse(uri)
    except Exception:
        return False
    if p.fragment:
        return False
    if p.scheme == "https" and p.hostname in _ALLOWED_REDIRECT_HOSTS:
        return True
    if p.scheme == "https" and (p.hostname, p.path) in _CLAUDE_REDIRECTS and not p.query and not p.port:
        return True
    if p.scheme == "http" and p.hostname in _LOCAL_HOSTS:
        return True
    return False


def register_client(meta: dict, db_path=None) -> dict:
    uris = meta.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise AuthError("invalid_redirect_uri", "redirect_uris is required")
    bad = [u for u in uris if not _redirect_allowed(u)]
    if bad:
        raise AuthError("invalid_redirect_uri", "redirect URI not allowed: %s" % bad[0][:200])
    method = meta.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise AuthError("invalid_client_metadata", "only public clients (token_endpoint_auth_method=none) are supported")
    name = str(meta.get("client_name") or "MCP client")[:100]
    cid = "cp_" + secrets.token_urlsafe(18)
    now = _now()
    with tasks._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, created_at) VALUES (?, ?, ?, ?)",
            (cid, name, json.dumps(uris), _iso(now)),
        )
    return {
        "client_id": cid,
        "client_id_issued_at": int(now.timestamp()),
        "client_name": name,
        "redirect_uris": uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": SCOPE,
    }


def get_client(client_id: str, db_path=None) -> Optional[dict]:
    if not client_id:
        return None
    with tasks._connect(db_path) as conn:
        row = conn.execute(
            "SELECT client_id, client_name, redirect_uris FROM oauth_clients WHERE client_id = ?", (client_id,)
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["redirect_uris"] = json.loads(d["redirect_uris"])
    return d


# ---------------------------------------------------------------- authorization codes

def validate_authorize(params: dict, db_path=None) -> dict:
    """Checks that must pass before we may redirect back. Raises AuthError
    with error='invalid_client'/'invalid_redirect_uri' (show a page, never
    redirect) or other errors (safe to redirect with)."""
    client = get_client(params.get("client_id", ""), db_path)
    if not client:
        raise AuthError("invalid_client", "Unknown client. Reconnect the app and try again.")
    ru = params.get("redirect_uri", "")
    if ru not in client["redirect_uris"]:
        raise AuthError("invalid_redirect_uri", "This redirect address is not registered for the app.")
    if params.get("response_type") != "code":
        raise AuthError("unsupported_response_type", "response_type must be code")
    if not params.get("code_challenge") or params.get("code_challenge_method") != "S256":
        raise AuthError("invalid_request", "PKCE with S256 is required")
    scopes = (params.get("scope") or SCOPE).split()
    unknown = [s for s in scopes if s not in (SCOPE, "offline_access")]
    if unknown:
        raise AuthError("invalid_scope", "unsupported scope: %s" % unknown[0])
    return client


def issue_code(client_id, user_id, redirect_uri, code_challenge, scope, resource, db_path=None) -> str:
    code = secrets.token_urlsafe(32)
    with tasks._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO oauth_codes (code_hash, client_id, user_id, redirect_uri, code_challenge, scope, resource, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_sha(code), client_id, user_id, redirect_uri, code_challenge, scope or SCOPE, resource,
             _iso(_now() + timedelta(seconds=CODE_TTL))),
        )
    return code


def _pkce_ok(verifier: str, challenge: str) -> bool:
    if not verifier or not (43 <= len(verifier) <= 128):
        return False
    calc = _b64e(hashlib.sha256(verifier.encode("ascii")).digest())
    return hmac.compare_digest(calc, challenge)


def _access_token(user_id, client_id, scope, resource, issuer) -> str:
    now = int(time.time())
    return jwt_encode({
        "typ": "access", "iss": issuer, "aud": resource, "sub": user_id, "client_id": client_id,
        "scope": scope, "iat": now, "nbf": now, "exp": now + ACCESS_TTL, "jti": secrets.token_hex(8),
    })


def _new_refresh(conn, user_id, client_id, scope, resource) -> str:
    rt = "cprt_" + secrets.token_urlsafe(32)
    now = _now()
    conn.execute(
        "INSERT INTO oauth_refresh_tokens (token_hash, client_id, user_id, scope, resource, expires_at, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (_sha(rt), client_id, user_id, scope, resource, _iso(now + timedelta(seconds=REFRESH_TTL)), _iso(now)),
    )
    return rt


def exchange_code(form: dict, issuer: str, default_resource: str, db_path=None) -> dict:
    code = form.get("code", "")
    client_id = form.get("client_id", "")
    now = _iso(_now())
    with tasks._connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM oauth_codes WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?",
            (_sha(code), now),
        ).fetchone()
        if not row:
            raise AuthError("invalid_grant", "code is invalid, used or expired")
        conn.execute("UPDATE oauth_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL", (now, _sha(code)))
        if conn.total_changes < 1:
            raise AuthError("invalid_grant", "code already used")
        if row["client_id"] != client_id:
            raise AuthError("invalid_grant", "code was issued to another client")
        if row["redirect_uri"] != form.get("redirect_uri", ""):
            raise AuthError("invalid_grant", "redirect_uri mismatch")
        if not _pkce_ok(form.get("code_verifier", ""), row["code_challenge"]):
            raise AuthError("invalid_grant", "PKCE verification failed")
        resource = form.get("resource") or row["resource"] or default_resource
        if row["resource"] and form.get("resource") and form.get("resource") != row["resource"]:
            raise AuthError("invalid_target", "resource mismatch")
        scope = row["scope"]
        refresh = _new_refresh(conn, row["user_id"], client_id, scope, resource)
    return {
        "access_token": _access_token(row["user_id"], client_id, scope, resource, issuer),
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL,
        "refresh_token": refresh,
        "scope": scope,
    }


def refresh_tokens(form: dict, issuer: str, default_resource: str, db_path=None) -> dict:
    rt = form.get("refresh_token", "")
    client_id = form.get("client_id", "")
    now = _iso(_now())
    with tasks._connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM oauth_refresh_tokens WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?",
            (_sha(rt), now),
        ).fetchone()
        if not row or row["client_id"] != client_id:
            raise AuthError("invalid_grant", "refresh token is invalid or expired")
        conn.execute("UPDATE oauth_refresh_tokens SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                     (now, _sha(rt)))
        if conn.total_changes < 1:
            raise AuthError("invalid_grant", "refresh token already used")
        resource = form.get("resource") or row["resource"] or default_resource
        new_rt = _new_refresh(conn, row["user_id"], client_id, row["scope"], resource)
    return {
        "access_token": _access_token(row["user_id"], client_id, row["scope"], resource, issuer),
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL,
        "refresh_token": new_rt,
        "scope": row["scope"],
    }


# ---------------------------------------------------------------- approval-page session cookie

def make_session(user_id: str) -> str:
    exp = int(time.time()) + SESSION_TTL
    payload = "%s|%d" % (user_id, exp)
    sig = _b64e(hmac.new(_secret(), ("session|" + payload).encode(), hashlib.sha256).digest())
    return "%s|%s" % (payload, sig)


def read_session(value: str) -> Optional[str]:
    try:
        user_id, exp, sig = (value or "").split("|")
        payload = "%s|%s" % (user_id, exp)
        expect = _b64e(hmac.new(_secret(), ("session|" + payload).encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expect, sig) or int(exp) <= int(time.time()):
            return None
        return user_id
    except Exception:
        return None

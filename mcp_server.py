"""CEO Pack as a remote MCP server (streamable HTTP, stateless, OAuth 2.1).

Wraps the 21 ceo_* / q4 tool handlers in tools.py. The handlers are plain
functions (args dict -> JSON string), so this module adds transport, the
OAuth 2.1 authorization server ChatGPT links through, the owner-approval
page, and the public listing pages.

Run locally:  CEO_PACK_AUTH_SECRET=... uvicorn mcp_server:app --port 8000
Endpoint:     http://localhost:8000/mcp   (Bearer token required)
"""
import asyncio
import contextlib
import html as _html
import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse

# The handlers import their siblings as top-level modules (`import tasks`)
# when the package isn't importable, so put this folder on the path.
sys.path.insert(0, str(Path(__file__).parent))

import mcp.types as types  # noqa: E402
from mcp.server.lowlevel import Server  # noqa: E402
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

# Without CEO_PACK_DATABASE_URL the registry falls back to SQLite in /tmp
# (ephemeral on Vercel; fine for local runs).
os.environ.setdefault("CEO_PACK_TASK_DB", "/tmp/ceo-pack/registry.db")
Path(os.environ["CEO_PACK_TASK_DB"]).parent.mkdir(parents=True, exist_ok=True)

import app_extras  # noqa: E402
import approval_link  # noqa: E402
import auth  # noqa: E402
import pg_compat  # noqa: E402
import schemas  # noqa: E402
import tasks  # noqa: E402
import tools  # noqa: E402

tasks.init_db()          # SQLite only; no-op on Postgres
auth.ensure_schema()     # SQLite only; no-op on Postgres
app_extras.ensure_schema()  # SQLite only; no-op on Postgres

ROOT = Path(__file__).parent
AUTH_ENABLED = os.environ.get("CEO_PACK_AUTH", "on").lower() != "off"

# name -> JSON-schema dict, straight from schemas.py
SCHEMAS = {
    s["name"]: s
    for s in vars(schemas).values()
    if isinstance(s, dict) and "name" in s and "parameters" in s
    and s["name"] not in app_extras.HOSTED_HIDDEN
}
SCHEMAS.update(app_extras.TOOL_SCHEMAS)
TOOL_NAMES = sorted(SCHEMAS)

server = Server("ceo-pack", instructions=app_extras.SERVER_INSTRUCTIONS)


# ---------------------------------------------------------------- MCP tools

@server.list_tools()
async def _list_tools() -> list[types.Tool]:
    extra = {"securitySchemes": [{"type": "oauth2", "scopes": [auth.SCOPE]}]} if AUTH_ENABLED else {}
    out = []
    for name in TOOL_NAMES:
        writes = name in app_extras.WRITE_TOOLS
        out.append(types.Tool(
            name=name,
            title=app_extras.TOOL_TITLES.get(name),
            description=SCHEMAS[name]["description"],
            inputSchema=SCHEMAS[name]["parameters"],
            annotations=types.ToolAnnotations(
                title=app_extras.TOOL_TITLES.get(name),
                readOnlyHint=not writes,
                destructiveHint=False,      # nothing is deleted or overwritten irreversibly
                openWorldHint=False,        # nothing leaves the owner's CEO Pack account
                idempotentHint=not writes,
            ),
            **extra,
        ))
    return out


# ---------------------------------------------------------------- playbooks as prompts, seats as resources

@server.list_prompts()
async def _list_prompts() -> list[types.Prompt]:
    return [types.Prompt(name=p["name"], description=p["description"]) for p in app_extras.PLAYBOOKS.values()]


@server.get_prompt()
async def _get_prompt(name: str, arguments: dict | None) -> types.GetPromptResult:
    pb = app_extras.PLAYBOOKS.get(name)
    if not pb:
        raise ValueError(f"Unknown playbook: {name}")
    return types.GetPromptResult(
        description=pb["description"],
        messages=[types.PromptMessage(role="user", content=types.TextContent(
            type="text", text="Follow this CEO Pack playbook:\n\n" + pb["text"]))],
    )


@server.list_resources()
async def _list_resources() -> list[types.Resource]:
    return [types.Resource(uri=f"ceo-pack://seats/{slug}", name=f"{app_extras.SEAT_TITLES.get(slug, slug)} seat",
                           description=f"Role sheet for the {app_extras.SEAT_TITLES.get(slug, slug)} seat",
                           mimeType="text/markdown") for slug in app_extras.SEATS]


@server.read_resource()
async def _read_resource(uri) -> str:
    slug = str(uri).rsplit("/", 1)[-1]
    if slug not in app_extras.SEATS:
        raise ValueError(f"Unknown resource: {uri}")
    return app_extras.SEATS[slug]


def _run_as(user_id, handler, arguments):
    token = pg_compat.CURRENT_USER.set(user_id)
    try:
        return handler(arguments)
    finally:
        pg_compat.CURRENT_USER.reset(token)


@server.call_tool()
async def _call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name not in SCHEMAS:
        raise ValueError(f"Unknown tool: {name}")
    user_id = None
    try:
        req = server.request_context.request
        user_id = req.scope.get("ceo_pack_user") if req is not None else None
    except Exception:
        user_id = None
    if AUTH_ENABLED and not user_id:
        raise ValueError("Not signed in. Link your CEO Pack account and try again.")
    handler = app_extras.HANDLERS.get(name) or getattr(tools, name)
    result = await asyncio.to_thread(_run_as, user_id, handler, arguments or {})
    if name == "ceo_decision_log" and isinstance(result, str):
        # The hosted app keeps the decision log: save it to the owner's account.
        did = await asyncio.to_thread(_run_as, user_id, app_extras.save_decision, result)
        if did:
            try:
                data = json.loads(result)
                data["decision_id"] = did
                data["saved"] = "Saved to your decision log. It carries across chats."
                result = json.dumps(data)
            except Exception:
                pass
    text = result if isinstance(result, str) else json.dumps(result)
    return [types.TextContent(type="text", text=text)]


session_manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)


# ---------------------------------------------------------------- URLs

def base_url(request: Request) -> str:
    explicit = (os.environ.get("CEO_PACK_PUBLIC_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit
    proto = request.headers.get("x-forwarded-proto", request.url.scheme or "https").split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def resource_url(request: Request) -> str:
    return base_url(request) + "/mcp"


def _audiences(request: Request) -> set:
    b = base_url(request)
    return {b, b + "/", b + "/mcp", b + "/mcp/"}


def _prm_url(request: Request) -> str:
    return base_url(request) + "/.well-known/oauth-protected-resource"


# ---------------------------------------------------------------- MCP endpoint with auth

def _unauthorized(request: Request, error: str = "invalid_token", desc: str = "Sign in required"):
    challenge = 'Bearer resource_metadata="%s", scope="%s"' % (_prm_url(request), auth.SCOPE)
    if error:
        challenge += ', error="%s", error_description="%s"' % (error, desc)
    return JSONResponse({"error": error or "unauthorized", "error_description": desc}, status_code=401,
                        headers={"WWW-Authenticate": challenge, "Cache-Control": "no-store"})


async def mcp_endpoint(scope, receive, send):
    if AUTH_ENABLED and scope["type"] == "http":
        request = Request(scope, receive)
        hdr = request.headers.get("authorization", "")
        token = hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""
        claims = None
        if token:
            try:
                claims = auth.verify_access_token(token, base_url(request), _audiences(request))
            except auth.AuthError:
                return await JSONResponse({"error": "server_error", "error_description": "auth not configured"},
                                          status_code=503)(scope, receive, send)
        if not claims:
            return await _unauthorized(request, "invalid_token" if token else "",
                                       "Token missing, expired or not for this server")(scope, receive, send)
        scope = dict(scope)
        scope["ceo_pack_user"] = claims["sub"]
    await session_manager.handle_request(scope, receive, send)


class _McpRoute:
    """ASGI app for /mcp and /mcp/ (plain function apps would be wrapped as request handlers)."""

    async def __call__(self, scope, receive, send):
        await mcp_endpoint(scope, receive, send)


# ---------------------------------------------------------------- page helpers

_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}
_PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>%s</title><body style='font:16px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem;line-height:1.45'>%s"
)
_INPUT = "style='display:block;width:100%;box-sizing:border-box;font-size:16px;padding:.55rem;margin:.25rem 0 .8rem'"
_BTN = "style='font-size:17px;padding:.6rem 1.2rem'"


def e(v):
    return _html.escape(str(v if v is not None else ""), quote=True)


def _page(body, status=200, title="CEO Pack", headers=None):
    h = dict(_HEADERS)
    if headers:
        h.update(headers)
    return HTMLResponse(_PAGE % (e(title), body), status_code=status, headers=h)


async def _form(request: Request) -> dict:
    body = (await request.body()).decode("utf-8", "replace")
    return dict(parse_qsl(body, keep_blank_values=True))


def _signin_form(hidden: dict, action: str, heading: str, intro: str, error: str = "", email: str = ""):
    fields = "".join("<input type=hidden name='%s' value='%s'>" % (e(k), e(v)) for k, v in hidden.items())
    err = "<p style='color:#b00020'>%s</p>" % e(error) if error else ""
    return (
        "<h2>%s</h2><p>%s</p>%s"
        "<form method=post action='%s'>%s"
        "<label>Email<input name=email type=email autocomplete=username required value='%s' %s></label>"
        "<label>Password<input name=password type=password autocomplete=current-password required minlength=8 %s></label>"
        "<label style='display:block;margin-bottom:1rem'><input type=checkbox name=create value=1> "
        "I'm new here: create my CEO Pack account</label>"
        "<button %s>Continue</button></form>"
        "<p style='color:#555;font-size:14px'>Each account has its own private task board. "
        "<a href='/privacy'>Privacy</a> · <a href='/terms'>Terms</a></p>"
    ) % (e(heading), intro, err, e(action), fields, e(email), _INPUT, _INPUT, _BTN)


# ---------------------------------------------------------------- OAuth discovery

async def protected_resource(request: Request):
    return JSONResponse({
        "resource": resource_url(request),
        "authorization_servers": [base_url(request)],
        "scopes_supported": [auth.SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "CEO Pack",
        "resource_documentation": base_url(request) + "/support",
    }, headers={"Cache-Control": "public, max-age=300"})


async def authorization_server(request: Request):
    b = base_url(request)
    return JSONResponse({
        "issuer": b,
        "authorization_endpoint": b + "/oauth/authorize",
        "token_endpoint": b + "/oauth/token",
        "registration_endpoint": b + "/oauth/register",
        "scopes_supported": [auth.SCOPE],
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": b + "/support",
    }, headers={"Cache-Control": "public, max-age=300"})


# ---------------------------------------------------------------- OAuth endpoints

def _oauth_error(error, desc, status=400):
    return JSONResponse({"error": error, "error_description": desc}, status_code=status,
                        headers={"Cache-Control": "no-store"})


async def register(request: Request):
    try:
        meta = await request.json()
        if not isinstance(meta, dict):
            raise ValueError
    except Exception:
        return _oauth_error("invalid_client_metadata", "body must be a JSON object")
    try:
        client = await asyncio.to_thread(auth.register_client, meta)
    except auth.AuthError as ex:
        return _oauth_error(ex.error, ex.description)
    return JSONResponse(client, status_code=201, headers={"Cache-Control": "no-store"})


_AUTHZ_KEYS = ("response_type", "client_id", "redirect_uri", "scope", "state",
               "code_challenge", "code_challenge_method", "resource")


def _redirect_with(redirect_uri, issuer, **params):
    params = {k: v for k, v in params.items() if v is not None}
    params["iss"] = issuer
    sep = "&" if urlparse(redirect_uri).query else "?"
    return RedirectResponse(redirect_uri + sep + urlencode(params), status_code=302,
                            headers={"Cache-Control": "no-store"})


async def authorize(request: Request):
    if request.method == "POST":
        form = await _form(request)
    else:
        form = dict(request.query_params)
    params = {k: form.get(k, "") for k in _AUTHZ_KEYS}
    issuer = base_url(request)
    try:
        client = await asyncio.to_thread(auth.validate_authorize, params)
    except auth.AuthError as ex:
        if ex.error in ("invalid_client", "invalid_redirect_uri"):
            return _page("<h2>Can't sign in</h2><p>%s</p>" % e(ex.description), 400)
        return _redirect_with(params["redirect_uri"], issuer, error=ex.error,
                              error_description=ex.description, state=params["state"] or None)

    host = urlparse(params["redirect_uri"]).hostname or ""
    intro = ("<b>%s</b> wants to use your CEO Pack board. After you sign in you'll return to <b>%s</b>."
             % (e(client.get("client_name") or "An app"), e(host)))
    hidden = {k: v for k, v in params.items() if v}

    if request.method == "GET":
        return _page(_signin_form(hidden, "/oauth/authorize", "Sign in to CEO Pack", intro), title="Sign in to CEO Pack")

    email = form.get("email", "")
    try:
        user = await asyncio.to_thread(auth.sign_in, email, form.get("password", ""), form.get("create") == "1")
    except auth.AuthError as ex:
        return _page(_signin_form(hidden, "/oauth/authorize", "Sign in to CEO Pack", intro, ex.description, email),
                     400, title="Sign in to CEO Pack")
    scope = " ".join(s for s in (params["scope"] or auth.SCOPE).split() if s == auth.SCOPE) or auth.SCOPE
    code = await asyncio.to_thread(auth.issue_code, client["client_id"], user["id"], params["redirect_uri"],
                                   params["code_challenge"], scope, params["resource"] or None)
    return _redirect_with(params["redirect_uri"], issuer, code=code, state=params["state"] or None)


async def token(request: Request):
    form = await _form(request)
    issuer = base_url(request)
    gt = form.get("grant_type")
    try:
        if gt == "authorization_code":
            out = await asyncio.to_thread(auth.exchange_code, form, issuer, resource_url(request))
        elif gt == "refresh_token":
            out = await asyncio.to_thread(auth.refresh_tokens, form, issuer, resource_url(request))
        else:
            return _oauth_error("unsupported_grant_type", "use authorization_code or refresh_token")
    except auth.AuthError as ex:
        return _oauth_error(ex.error, ex.description)
    if out.get("access_token") and out.get("token_type"):
        # the audience must be one this server accepts
        claims = auth.jwt_decode(out["access_token"]) or {}
        if claims.get("aud") not in _audiences(request):
            return _oauth_error("invalid_target", "resource is not this server")
    return JSONResponse(out, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


# ---------------------------------------------------------------- owner approval page

def _session_user(request: Request):
    try:
        return auth.read_session(request.cookies.get(auth.SESSION_COOKIE, ""))
    except auth.AuthError:
        return None


def _set_session(resp, user_id):
    resp.set_cookie(auth.SESSION_COOKIE, auth.make_session(user_id), max_age=auth.SESSION_TTL,
                    httponly=True, secure=True, samesite="lax", path="/approve")
    return resp


def _approval_body(task, action):
    ah = (task.get("action_tool") and (task.get("action_args_hash") or "")[:12]) or ""
    return (
        "<h2>Approve this action?</h2>"
        "<p><b>%s</b><br>Seat: %s</p><p>%s</p>"
        "<p>Tool: <code>%s</code><br>Arguments fingerprint: <code>%s</code></p>"
        "<p style='color:#555;font-size:14px'>The title and description were written by the assistant. "
        "Only a tool name and an argument fingerprint are stored, never the argument values. "
        "Approve only if you recognise this request. This approves one task, once.</p>"
        "<form method=post action='%s'><input type=hidden name=action value=approve>"
        "<button %s>Approve</button></form>"
        % (e(task.get("title")), e(task.get("seat")), e(task.get("description")),
           e(task.get("action_tool") or "-"), e(ah or "none recorded"), e(action), _BTN)
    )


_INVALID = ("<h2>Link not valid</h2><p>This approval link was already used, has expired, belongs to another "
            "account, or the task is no longer waiting. Ask the assistant for a new one.</p>")


def _preview_as(user_id, secret):
    tok = pg_compat.CURRENT_USER.set(user_id)
    try:
        return approval_link.preview(secret)
    finally:
        pg_compat.CURRENT_USER.reset(tok)


def _approve_as(user_id, secret, approved_by):
    tok = pg_compat.CURRENT_USER.set(user_id)
    try:
        return approval_link.approve(secret, approved_by=approved_by)
    finally:
        pg_compat.CURRENT_USER.reset(tok)


async def approve_page(request: Request):
    secret = request.path_params["secret"]
    action = "/approve/" + secret
    signin_intro = "Sign in with the CEO Pack account you linked to ChatGPT to review this request."

    if not AUTH_ENABLED:  # local/dev mode: no accounts
        if request.method == "GET":
            task = await asyncio.to_thread(approval_link.preview, secret)
            return _page(_approval_body(task, action)) if task else _page(_INVALID, 404)
        outcome, _ = await asyncio.to_thread(approval_link.approve, secret)
        return _page("<h2>Approved</h2><p>Done.</p>") if outcome == "approved" else _page(_INVALID, 404)

    form = await _form(request) if request.method == "POST" else {}
    user_id = _session_user(request)

    if request.method == "POST" and form.get("action") == "signin":
        email = form.get("email", "")
        try:
            user = await asyncio.to_thread(auth.sign_in, email, form.get("password", ""), False)
        except auth.AuthError as ex:
            return _page(_signin_form({"action": "signin"}, action, "Sign in to approve", signin_intro,
                                      ex.description, email), 400)
        task = await asyncio.to_thread(_preview_as, user["id"], secret)
        resp = _page(_approval_body(task, action)) if task else _page(_INVALID, 404)
        return _set_session(resp, user["id"])

    if not user_id:
        return _page(_signin_form({"action": "signin"}, action, "Sign in to approve", signin_intro))

    if request.method == "GET":
        task = await asyncio.to_thread(_preview_as, user_id, secret)
        return _page(_approval_body(task, action)) if task else _page(_INVALID, 404)

    if form.get("action") == "approve":
        user = await asyncio.to_thread(auth.get_user, user_id)
        who = (user or {}).get("email") or "owner"
        outcome, _ = await asyncio.to_thread(_approve_as, user_id, secret, who)
        if outcome == "approved":
            return _page("<h2>Approved</h2><p>Done. Go back to ChatGPT and tell the assistant to continue.</p>")
        if outcome == "not_pending":
            return _page("<h2>Nothing to approve</h2><p>The task is no longer waiting for approval.</p>", 409)
    return _page(_INVALID, 404)


# ---------------------------------------------------------------- public pages

def _md_page(path: Path, title: str):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return _page("<h2>%s</h2><p>Not available.</p>" % e(title), 404, title=title)
    # tiny markdown: headings, bullets, paragraphs, bold, links
    import re
    out, in_list = [], False
    for line in text.splitlines():
        s = e(line.rstrip())
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<a href='\2'>\1</a>", s)
        s = re.sub(r"(?<!['>])(https?://[^\s<]+)", r"<a href='\1'>\1</a>", s)
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % s[2:])
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        m = re.match(r"^(#{1,3}) (.*)", s)
        if m:
            lvl = len(m.group(1)) + 1
            out.append("<h%d>%s</h%d>" % (lvl, m.group(2), lvl))
        elif s.strip():
            out.append("<p>%s</p>" % s)
    if in_list:
        out.append("</ul>")
    h = {"Cache-Control": "public, max-age=300", "X-Robots-Tag": "all"}
    return _page("".join(out), title=title, headers=h)


async def privacy(_r):
    return _md_page(ROOT / "openai" / "PRIVACY.md", "CEO Pack privacy policy")


async def terms(_r):
    return _md_page(ROOT / "openai" / "TERMS.md", "CEO Pack terms of use")


async def support(request: Request):
    body = (
        "<h2>CEO Pack support</h2>"
        "<p>CEO Pack gives you an AI C-suite inside ChatGPT: a private task board, routing to executive seats, "
        "and owner approval before anything external, priced, legal, financial or irreversible.</p>"
        "<p><b>Get help or report a problem:</b> "
        "<a href='https://github.com/tradersurfer/ceo-pack/issues'>github.com/tradersurfer/ceo-pack/issues</a></p>"
        "<p><b>Delete your account and data:</b> open an issue titled \"Delete my CEO Pack account\" "
        "with the email you signed up with, or email the address on the GitHub profile. "
        "Do not post your password.</p>"
        "<p><a href='/privacy'>Privacy policy</a> · <a href='/terms'>Terms of use</a> · "
        "<a href='https://github.com/tradersurfer/ceo-pack'>Source code</a></p>"
    )
    return _page(body, title="CEO Pack support", headers={"Cache-Control": "public, max-age=300", "X-Robots-Tag": "all"})


async def home(request: Request):
    return await support(request)


async def openai_challenge(_r):
    tok = (os.environ.get("OPENAI_APPS_CHALLENGE") or "").strip()
    if not tok:
        return PlainTextResponse("not configured", status_code=404)
    return PlainTextResponse(tok, headers={"Cache-Control": "no-store"})


async def _health(_request: Request):
    data = await asyncio.to_thread(pg_compat.health)
    data["auth"] = "oauth2" if AUTH_ENABLED else "off"
    data["auth_configured"] = auth.configured()
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@contextlib.asynccontextmanager
async def _lifespan(_app):
    async with session_manager.run():
        yield


app = Starlette(
    routes=[
        Route("/", home, methods=["GET"]),
        Route("/mcp", _McpRoute(), methods=["GET", "POST", "DELETE"]),
        Route("/mcp/", _McpRoute(), methods=["GET", "POST", "DELETE"]),
        Route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource/mcp", protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server", authorization_server, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server/mcp", authorization_server, methods=["GET"]),
        Route("/.well-known/openid-configuration", authorization_server, methods=["GET"]),
        Route("/.well-known/openai-apps-challenge", openai_challenge, methods=["GET"]),
        Route("/oauth/register", register, methods=["POST"]),
        Route("/oauth/authorize", authorize, methods=["GET", "POST"]),
        Route("/oauth/token", token, methods=["POST"]),
        Route("/approve/{secret}", approve_page, methods=["GET", "POST"]),
        Route("/privacy", privacy, methods=["GET"]),
        Route("/terms", terms, methods=["GET"]),
        Route("/support", support, methods=["GET"]),
        Route("/healthz", _health, methods=["GET"]),
    ],
    lifespan=_lifespan,
)

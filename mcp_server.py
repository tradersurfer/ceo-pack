"""CEO Pack as a remote MCP server (streamable HTTP, stateless, no auth).

Wraps the 21 ceo_* / q4 tool handlers in tools.py. The handlers are plain
functions (args dict -> JSON string), so this module only adds transport.
Run locally:  uvicorn mcp_server:app --port 8000
Endpoint:     http://localhost:8000/mcp
"""
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path

# The handlers import their siblings as top-level modules (`import tasks`)
# when the package isn't importable, so put this folder on the path.
sys.path.insert(0, str(Path(__file__).parent))

import mcp.types as types  # noqa: E402
from mcp.server.lowlevel import Server  # noqa: E402
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402

# Registry lives in SQLite. On Vercel only /tmp is writable, so this is
# ephemeral until the store moves to Supabase (see the plan).
os.environ.setdefault("CEO_PACK_TASK_DB", "/tmp/ceo-pack/registry.db")
Path(os.environ["CEO_PACK_TASK_DB"]).parent.mkdir(parents=True, exist_ok=True)

import approval_link  # noqa: E402
import schemas  # noqa: E402
import tasks  # noqa: E402
import tools  # noqa: E402

# SQLite: create the registry tables once at startup (idempotent).
# Postgres (CEO_PACK_DATABASE_URL set): the schema is pg_schema.sql; this is a no-op.
tasks.init_db()

# name -> JSON-schema dict, straight from schemas.py (every schema has name/description/parameters)
SCHEMAS = {
    s["name"]: s
    for s in vars(schemas).values()
    if isinstance(s, dict) and "name" in s and "parameters" in s
}
TOOL_NAMES = sorted(SCHEMAS)

server = Server("ceo-pack")


@server.list_tools()
async def _list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name=name,
            description=SCHEMAS[name]["description"],
            inputSchema=SCHEMAS[name]["parameters"],
        )
        for name in TOOL_NAMES
    ]


@server.call_tool()
async def _call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name not in SCHEMAS:
        raise ValueError(f"Unknown tool: {name}")
    handler = getattr(tools, name)
    # Handlers are synchronous and touch SQLite; keep them off the event loop.
    result = await asyncio.to_thread(handler, arguments or {})
    text = result if isinstance(result, str) else json.dumps(result)
    return [types.TextContent(type="text", text=text)]


# ---- One-time owner approval page -----------------------------------------
# GET only shows the task (never approves); the POST button approves.
import html as _html  # noqa: E402

_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}
_PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>CEO Pack approval</title><body style='font:16px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem'>%s"
)


def _page(body, status=200):
    return HTMLResponse(_PAGE % body, status_code=status, headers=_HEADERS)


async def _health(_request: Request):
    import pg_compat
    from starlette.responses import JSONResponse
    return JSONResponse(await asyncio.to_thread(pg_compat.health), headers={"Cache-Control": "no-store"})


async def _approve_get(request: Request):
    secret = request.path_params["secret"]
    task = await asyncio.to_thread(approval_link.preview, secret)
    if not task:
        return _page("<h2>Link not valid</h2><p>This approval link was already used, has expired, "
                     "or the task is no longer waiting. Ask for a new one.</p>", 404)
    e = lambda v: _html.escape(str(v if v is not None else "-"))  # noqa: E731
    ah = (task.get("action_args_hash") or "")[:12]
    return _page(
        "<h2>Approve this action?</h2>"
        "<p><b>%s</b><br>Seat: %s</p><p>%s</p>"
        "<p>Tool: <code>%s</code><br>Arguments fingerprint: <code>%s</code></p>"
        "<p style='color:#555;font-size:14px'>The title and description were written by the assistant. "
        "Only a tool name and an argument fingerprint are stored, never the argument values. "
        "Approve only if you recognise this request. This approves one task, once.</p>"
        "<form method=post><button style='font-size:18px;padding:.6rem 1.2rem'>Approve</button></form>"
        % (e(task.get("title")), e(task.get("seat")), e(task.get("description")),
           e(task.get("action_tool")), e(ah or "none recorded"))
    )


async def _approve_post(request: Request):
    secret = request.path_params["secret"]
    outcome, _task_id = await asyncio.to_thread(approval_link.approve, secret)
    if outcome == "approved":
        return _page("<h2>Approved</h2><p>Done. You can close this page and tell the assistant to continue.</p>")
    if outcome == "not_pending":
        return _page("<h2>Nothing to approve</h2><p>The task is no longer waiting for approval.</p>", 409)
    return _page("<h2>Link not valid</h2><p>Already used or expired. Ask for a new one.</p>", 404)


session_manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)


@contextlib.asynccontextmanager
async def _lifespan(_app):
    async with session_manager.run():
        yield


app = Starlette(
    routes=[
        Mount("/mcp", app=session_manager.handle_request),
        Route("/healthz", _health, methods=["GET"]),
        Route("/approve/{secret}", _approve_get, methods=["GET"]),
        Route("/approve/{secret}", _approve_post, methods=["POST"]),
    ],
    lifespan=_lifespan,
)

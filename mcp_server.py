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
from starlette.routing import Mount  # noqa: E402

# Registry lives in SQLite. On Vercel only /tmp is writable, so this is
# ephemeral until the store moves to Supabase (see the plan).
os.environ.setdefault("CEO_PACK_TASK_DB", "/tmp/ceo-pack/registry.db")
Path(os.environ["CEO_PACK_TASK_DB"]).parent.mkdir(parents=True, exist_ok=True)

import schemas  # noqa: E402
import tasks  # noqa: E402
import tools  # noqa: E402

# Create the registry tables once at startup (idempotent).
tasks.init_db(os.environ["CEO_PACK_TASK_DB"])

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


session_manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)


@contextlib.asynccontextmanager
async def _lifespan(_app):
    async with session_manager.run():
        yield


app = Starlette(
    routes=[Mount("/mcp", app=session_manager.handle_request)],
    lifespan=_lifespan,
)

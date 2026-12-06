"""Vercel entry point. Exposes the ASGI app from mcp_server.

vercel.json rewrites every path to /api/index?__p=<original path>; Vercel's
Python runtime otherwise hands the app "/" and the routes never match. This
wrapper puts the original path back before Starlette routes the request.
"""
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp_server import app as _app  # noqa: E402


async def app(scope, receive, send):
    if scope["type"] == "http":
        pairs = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        orig = next((v for k, v in pairs if k == "__p"), None)
        if orig is not None:
            path = "/" + orig.lstrip("/")
            if path == "/mcp":
                path = "/mcp/"  # avoid a 307 that some clients won't follow on POST
            rest = [(k, v) for k, v in pairs if k != "__p"]
            scope = dict(scope, path=path, raw_path=path.encode(), query_string=urlencode(rest).encode())
    await _app(scope, receive, send)

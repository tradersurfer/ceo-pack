"""Every MCP tool carries explicit read-only, destructive and open-world hints."""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["CEO_PACK_AUTH_SECRET"] = "x" * 40
os.environ.setdefault("CEO_PACK_TASK_DB", str(Path(tempfile.mkdtemp()) / "hints.db"))

import mcp.types as types  # noqa: E402
import mcp_server  # noqa: E402

WRITES = {"ceo_task_create", "ceo_task_assign", "ceo_task_start", "ceo_task_complete",
          "ceo_task_verify", "ceo_task_delete", "ceo_run_create"}


class ToolHintTests(unittest.TestCase):
    def setUp(self):
        handler = mcp_server.server.request_handlers[types.ListToolsRequest]
        res = asyncio.run(handler(types.ListToolsRequest(method="tools/list")))
        self.tools = {t.name: t for t in res.root.tools}

    def test_every_tool_has_all_three_hints(self):
        self.assertEqual(len(self.tools), 24)
        for name, tool in self.tools.items():
            a = tool.annotations
            self.assertIsNotNone(a, name)
            for hint in ("readOnlyHint", "destructiveHint", "openWorldHint"):
                self.assertIsInstance(getattr(a, hint), bool, f"{name} {hint}")

    def test_values(self):
        for name, tool in self.tools.items():
            a = tool.annotations
            self.assertEqual(a.readOnlyHint, name not in WRITES, name)
            self.assertEqual(a.destructiveHint, name == "ceo_task_delete", name)
            self.assertFalse(a.openWorldHint, name)

    def test_every_tool_has_a_plain_title(self):
        for name, tool in self.tools.items():
            self.assertTrue(tool.title, name)
            self.assertEqual(tool.annotations.title, tool.title, name)


if __name__ == "__main__":
    unittest.main()

"""The dashboard loads like Hermes loads it: the plugin folder is not on sys.path.

Every other test runs from the plugin folder, which hid a module that was
only imported inside a function and so failed in a real dashboard.
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL = {p.stem for p in ROOT.glob("*.py")} - {"__init__"}

CHILD = """
import importlib.util, json, sys
root, origin = sys.argv[1:3]
spec = importlib.util.spec_from_file_location("ceo_pack_api_under_test", root + "/dashboard/plugin_api.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
assert root not in sys.path, "the plugin folder is still on sys.path"
begun = api.passkey_register_begin({"origin": origin, "label": "Laptop"})
print(json.dumps({"rp": begun["options"]["rp"]["id"], "loaded": sorted(sys.modules)}))
"""


def _imports(path):
    """Plugin modules this file imports, at the top or inside a function."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {node.module} if node.module else {a.name for a in node.names}
    return names & LOCAL


class TestDashboardImports(unittest.TestCase):
    def test_every_module_the_dashboard_can_reach_is_loaded_up_front(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "CEO_PACK_TASK_DB")}
            env["HERMES_HOME"] = tmp
            env["CEO_PACK_TASK_DB"] = str(Path(tmp) / "tasks.db")
            done = subprocess.run([sys.executable, "-c", CHILD, str(ROOT), "http://localhost:9119"], cwd=tmp, env=env,
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(out["rp"], "localhost")
        loaded = set(out["loaded"])
        # Follow the plugin's own imports from the dashboard file.
        reach, queue = set(), [ROOT / "dashboard" / "plugin_api.py"]
        while queue:
            for name in _imports(queue.pop()) - reach:
                reach.add(name)
                queue.append(ROOT / (name + ".py"))
        self.assertEqual(sorted(reach - loaded), [])


if __name__ == "__main__":
    unittest.main()

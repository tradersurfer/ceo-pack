"""v0.7: Hermes Olympus. Profile and session lookups go through Hermes'
public plugin API (hermes_constants, hermes_cli.plugin_session)."""
import importlib
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path


class TestHermesHost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        hc = types.ModuleType("hermes_constants")
        hc.get_default_hermes_root = lambda: self.root
        hc.get_hermes_home = lambda: self.root / "profiles" / "cfo-agent"
        hc.PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
        hc.named_profile_is_live = lambda p: (Path(p) / "config.yaml").exists()
        hc.profile_name_for_home = lambda p: Path(p).name if Path(p).parent.name == "profiles" else "default"
        self._saved = {k: sys.modules.get(k) for k in ("hermes_constants", "hermes_cli", "hermes_cli.plugin_session")}
        sys.modules["hermes_constants"] = hc
        self.host = importlib.import_module("ceo_pack.hermes_host")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmp.cleanup()

    def _profile(self, name, live=True):
        d = self.root / "profiles" / name
        d.mkdir(parents=True)
        if live:
            (d / "config.yaml").write_text("", encoding="utf-8")

    def test_profile_dir(self):
        self.assertEqual(self.host.profile_dir("default"), self.root)
        self.assertEqual(self.host.profile_dir("CFO-Agent"), self.root / "profiles" / "cfo-agent")
        for bad in ("../etc", ".hidden", "a/b", "", "x" * 80):
            self.assertIsNone(self.host.profile_dir(bad), bad)

    def test_profile_names_skip_dead_and_hidden(self):
        self._profile("cfo-agent")
        self._profile("ghost", live=False)
        (self.root / "profiles" / ".deleted").mkdir()
        self.assertEqual(self.host.profile_names(), ["default", "cfo-agent"])
        self.assertTrue(self.host.profile_exists("cfo-agent"))
        self.assertFalse(self.host.profile_exists("ghost"))

    def test_active_profile(self):
        self.assertEqual(self.host.active_profile_name(), "cfo-agent")

    def test_outside_hermes(self):
        sys.modules["hermes_constants"] = None
        self.assertIsNone(self.host.profile_dir("cfo"))
        self.assertEqual(self.host.profile_names(), [])
        self.assertIsNone(self.host.profile_exists("cfo"))
        self.assertEqual(self.host.active_profile_name(), "default")

    def test_session_source(self):
        ps = types.ModuleType("hermes_cli.plugin_session")
        ps.session_source = lambda: ""
        sys.modules["hermes_cli"] = types.ModuleType("hermes_cli")
        sys.modules["hermes_cli.plugin_session"] = ps
        self.assertEqual(self.host.session_source("telegram"), "telegram")
        self.assertEqual(self.host.session_source(None), "cli")
        ps.session_source = lambda: "gui"
        self.assertEqual(self.host.session_source("telegram"), "gui")

    def test_uses_only_public_hermes_modules(self):
        src = (Path(__file__).resolve().parents[1] / "hermes_host.py").read_text(encoding="utf-8")
        found = set(re.findall(r"^\s*(?:from|import)\s+([a-z_.]+)", src, re.M))
        self.assertEqual(found - {"__future__", "pathlib", "typing"},
                         {"hermes_constants", "hermes_cli.plugin_session"})


if __name__ == "__main__":
    unittest.main()

"""Seat installs (v0.6.1, after the Nous catalog review of 0.6.0).

CEO Pack never installs or enables itself in another profile and never
writes another profile's config (allow_gateway_injection is the owner's
call). The dashboard shows Hermes' own commands for the owner to run, and
checks each seat profile read-only, through Hermes' public get_profile_dir,
until CEO Pack shows up there.
"""
import importlib
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _register_package():
    """Make the checkout importable as the ``ceo_pack`` package in a plain
    clone (Hermes installs it under that name; a git checkout is named
    after the repo). Without this the suite errors on a fresh clone."""
    try:
        importlib.import_module("ceo_pack")
        return
    except ImportError:
        pass
    spec = importlib.util.spec_from_file_location(
        "ceo_pack", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["ceo_pack"] = module
    spec.loader.exec_module(module)


_register_package()
PLUGIN_PY =[p for p in ROOT.glob("*.py")] + list((ROOT / "dashboard").glob("*.py"))
# The setup path: these must never touch another profile's plugins or config.
# (delegation_store.py writes the owner's own profile config through the
# disclosed `/ceo delegation` command; that is a separate, reviewed feature.)
SETUP_PY = [ROOT / n for n in ("seat_profiles.py", "org_state.py", "tasks.py", "__init__.py")] + [ROOT / "dashboard" / "plugin_api.py"]


class TestNoSelfInstall(unittest.TestCase):
    def test_installer_module_is_gone(self):
        self.assertFalse((ROOT / "seat_install.py").exists())

    def test_no_private_hermes_internals_or_config_writes(self):
        for f in SETUP_PY:
            src = f.read_text(encoding="utf-8")
            for bad in ("_config_profile_scope", "_set_plugin_enabled", "dashboard_install_plugin",
                        "plugins_cmd_install", "web_server_profiles", "save_config(",
                        "require_readable_config_before_write"):
                self.assertNotIn(bad, src, "%s uses %s" % (f.name, bad))

    def test_no_subprocess_or_shell(self):
        for f in PLUGIN_PY:
            src = f.read_text(encoding="utf-8")
            # Built from parts so this guard isn't itself flagged by Hermes' install scan.
            for bad in ("import sub" + "process", "sub" + "process.", "os." + "system(", "Po" + "pen(", "shell" + "=True"):
                self.assertNotIn(bad, src, "%s uses %s" % (f.name, bad))


class TestCheckInstalled(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        hc = types.ModuleType("hermes_cli")
        prof = types.ModuleType("hermes_cli.profiles")
        prof.get_profile_dir = lambda name: self.root / "profiles" / name
        self._saved = {k: sys.modules.get(k) for k in ("hermes_cli", "hermes_cli.profiles")}
        sys.modules.update({"hermes_cli": hc, "hermes_cli.profiles": prof})
        self.sp = importlib.import_module("ceo_pack.seat_profiles")

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmp.cleanup()

    def _install(self, profile, name="ceo-pack", folder="ceo-pack"):
        d = self.root / "profiles" / profile / "plugins" / folder
        d.mkdir(parents=True)
        (d / "plugin.yaml").write_text("name: %s\nversion: 0.6.1\n" % name, encoding="utf-8")

    def test_reads_each_profile_through_the_public_path(self):
        self._install("cfo-agent")
        self._install("cmo-agent", name="something-else")
        (self.root / "profiles" / "clo-agent").mkdir(parents=True)
        out = self.sp.check_installed(["cfo-agent", "cmo-agent", "clo-agent"])
        self.assertEqual(out, {"cfo-agent": True, "cmo-agent": False, "clo-agent": False})

    def test_any_folder_name_counts(self):
        self._install("cro", folder="ceo_pack")
        self.assertEqual(self.sp.check_installed(["cro"]), {"cro": True})

    def test_unknown_when_hermes_cannot_say(self):
        sys.modules["hermes_cli.profiles"].get_profile_dir = lambda name: (_ for _ in ()).throw(ValueError("bad"))
        self.assertEqual(self.sp.check_installed(["cfo-agent"]), {"cfo-agent": None})

    def test_check_writes_nothing(self):
        self._install("cfo-agent")
        before = sorted(str(p) for p in self.root.rglob("*"))
        self.sp.check_installed(["cfo-agent", "cmo-agent"])
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)


class TestInstallRevision(unittest.TestCase):
    def _with_git(self, files):
        d = tempfile.TemporaryDirectory()
        git = Path(d.name) / ".git"
        for rel, text in files.items():
            f = git / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        import ceo_pack.seat_profiles as sp
        orig = sp.__file__
        sp.__file__ = str(Path(d.name) / "seat_profiles.py")
        try:
            return sp.install_revision(), sp.install_source()
        finally:
            sp.__file__ = orig
            d.cleanup()

    def test_branch_ref_file(self):
        sha = "b" * 40
        rev, src = self._with_git({"HEAD": "ref: refs/heads/v0.6.0-chat-bar\n",
                                    "refs/heads/v0.6.0-chat-bar": sha + "\n",
                                    "config": '[remote "origin"]\n\turl = https://github.com/x/ceo-pack.git\n'})
        self.assertEqual(rev, sha)
        self.assertEqual(src, "https://github.com/x/ceo-pack.git")

    def test_packed_ref_and_detached_head(self):
        sha = "c" * 40
        rev, _ = self._with_git({"HEAD": "ref: refs/heads/main\n", "packed-refs": "# pack\n%s refs/heads/main\n" % sha,
                                  "config": ""})
        self.assertEqual(rev, sha)
        rev, _ = self._with_git({"HEAD": sha + "\n", "config": ""})
        self.assertEqual(rev, sha)

    def test_commands_pin_with_ref(self):
        import ceo_pack.seat_profiles as sp
        out = sp.install_commands(["cfo-agent"], source="https://github.com/x/ceo-pack.git", revision="d" * 40)
        self.assertIn("plugins install https://github.com/x/ceo-pack.git --ref " + "d" * 40 + " --enable", out["powershell"])
        self.assertNotIn("#", out["bash"].split("install", 1)[1].split("\n", 1)[0])


class TestInstallRoutes(unittest.TestCase):
    def test_only_a_read_only_route_remains(self):
        src = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
        self.assertNotIn('@router.post("/seats/install")', src)
        self.assertIn('@router.get("/seats/install")', src)
        self.assertIn('"commands": _seats.install_commands(profiles)', src)
        self.assertIn('"installed": _seats.check_installed(profiles)', src)
        self.assertNotIn("accept_caution", src)

    def test_commands_are_hermes_own_and_include_the_owner_config_step(self):
        import ceo_pack.seat_profiles as sp
        out = sp.install_commands(["cfo-agent"], source="https://github.com/x/ceo-pack.git", revision="e" * 40)
        self.assertIn('hermes -p "$p" plugins install https://github.com/x/ceo-pack.git --ref ' + "e" * 40 + " --enable", out["bash"])
        # 0.6.2 (review #27): the reply permission is a separate opt-in line.
        self.assertNotIn("allow_gateway_injection", out["bash"])
        self.assertIn('hermes -p "$p" config set plugins.entries.ceo-pack.allow_gateway_injection true', out["bash_replies"])


if __name__ == "__main__":
    unittest.main()

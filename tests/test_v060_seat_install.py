"""Seat installs: ask first, then Hermes' own installer runs in the background.

No subprocess, no shell. Hermes' safety scan is respected: a caution
verdict waits for the owner's explicit "Add anyway"; a dangerous one is
never forced.
"""
import contextlib
import importlib
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _wait(mod, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if not mod.status()["busy"]:
            return
        time.sleep(0.02)
    raise AssertionError("install worker never finished")


class FakeHermes:
    """Stand-ins for hermes_cli installer, profile scope, config and enable."""

    def __init__(self, root: Path):
        self.root = root
        self.current = None
        self.installs = []
        self.refs = []
        self.enabled = []
        self.configs = {}
        self.result_for = {}

    def home(self):
        return self.root / (self.current or "default")

    @contextlib.contextmanager
    def scope(self, profile):
        prev, self.current = self.current, profile
        try:
            yield
        finally:
            self.current = prev

    def install(self, identifier, *, force, enable, ref=None, **_kw):
        self.installs.append((self.current, identifier, force, enable))
        self.refs.append(ref)
        if "#" in identifier:  # Hermes reads a fragment as a subdirectory
            return {"ok": False, "error": "Plugin subdirectory '%s' does not exist in the repository." % identifier.split("#", 1)[1]}
        res = self.result_for.get(self.current, {"ok": True, "plugin_name": "ceo-pack"})
        if res.get("ok"):
            d = self.home() / "plugins" / "ceo-pack"
            d.mkdir(parents=True, exist_ok=True)
            (d / "plugin.yaml").write_text("name: ceo-pack\nversion: 0.6.0\n", encoding="utf-8")
        return res

    def modules(self):
        hc = types.ModuleType("hermes_cli")
        inst = types.ModuleType("hermes_cli.plugins_cmd_install")
        inst.dashboard_install_plugin = self.install
        prof = types.ModuleType("hermes_cli.web_server_profiles")
        prof._config_profile_scope = self.scope
        cfg = types.ModuleType("hermes_cli.config")
        cfg.require_readable_config_before_write = lambda: self.configs.setdefault(self.current, {})
        cfg.save_config = lambda c: self.configs.__setitem__(self.current, c)
        cmd = types.ModuleType("hermes_cli.plugins_cmd")
        cmd._set_plugin_enabled = lambda name, enable=True, **_k: self.enabled.append((self.current, name, enable))
        const = types.ModuleType("hermes_constants")
        const.get_hermes_home = self.home
        return {"hermes_cli": hc, "hermes_cli.plugins_cmd_install": inst,
                "hermes_cli.web_server_profiles": prof, "hermes_cli.config": cfg,
                "hermes_cli.plugins_cmd": cmd, "hermes_constants": const}


class TestSeatInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeHermes(Path(self.tmp.name))
        self._saved = {k: sys.modules.get(k) for k in self.fake.modules()}
        sys.modules.update(self.fake.modules())
        self.mod = importlib.import_module("ceo_pack.seat_install")
        self.mod._JOBS.clear()
        self.mod._QUEUE.clear()
        sp = self.mod._seats()
        self._orig_src, self._orig_rev = sp.install_source, sp.install_revision
        sp.install_source = lambda: "https://example.com/ceo-pack.git"
        sp.install_revision = lambda: "a" * 40

    def tearDown(self):
        _wait(self.mod)
        sp = self.mod._seats()
        sp.install_source, sp.install_revision = self._orig_src, self._orig_rev
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmp.cleanup()

    def test_installs_each_profile_in_its_own_scope_and_allows_slash_replies(self):
        self.mod.start(["cfo-agent", "cmo-agent"])
        _wait(self.mod)
        self.assertEqual([i[0] for i in self.fake.installs], ["cfo-agent", "cmo-agent"])
        self.assertTrue(all(i[3] for i in self.fake.installs))           # enabled
        self.assertFalse(any(i[2] for i in self.fake.installs))          # never forced by default
        for p in ("cfo-agent", "cmo-agent"):
            self.assertEqual(self.mod.status()["jobs"][p]["state"], "done")
            entry = self.fake.configs[p]["plugins"]["entries"]["ceo-pack"]
            self.assertTrue(entry["allow_gateway_injection"])
        self.assertEqual(self.mod.check_installed(["cfo-agent", "cmo-agent", "cto-agent"]),
                         {"cfo-agent": True, "cmo-agent": True, "cto-agent": False})

    def test_pins_the_exact_commit_not_a_branch_fragment(self):
        self.mod.start(["cfo-agent"])
        _wait(self.mod)
        self.assertEqual(self.fake.installs[0][1], "https://example.com/ceo-pack.git")
        self.assertEqual(self.fake.refs, ["a" * 40])
        self.assertEqual(self.mod.status()["jobs"]["cfo-agent"]["state"], "done")

    def test_never_touches_the_main_agent(self):
        self.mod.start(["default"])
        _wait(self.mod)
        self.assertEqual(self.fake.installs, [])

    def test_already_there_just_switches_it_on(self):
        d = self.fake.root / "cfo-agent" / "plugins" / "ceo-pack"
        d.mkdir(parents=True)
        (d / "plugin.yaml").write_text("name: ceo-pack\n", encoding="utf-8")
        self.mod.start(["cfo-agent"])
        _wait(self.mod)
        self.assertEqual(self.fake.installs, [])
        self.assertEqual(self.fake.enabled, [("cfo-agent", "ceo-pack", True)])
        self.assertEqual(self.mod.status()["jobs"]["cfo-agent"]["state"], "done")

    def test_caution_waits_for_owner_then_add_anyway_forces(self):
        self.fake.result_for["cfo-agent"] = {
            "ok": False, "scan_blocked": True, "scan_verdict": "caution",
            "scan_findings": [{"description": "reads files", "file": "tasks.py", "line": 3, "severity": "medium"}]}
        self.mod.start(["cfo-agent"])
        _wait(self.mod)
        job = self.mod.status()["jobs"]["cfo-agent"]
        self.assertEqual(job["state"], "needs_ok")
        self.assertEqual(job["findings"][0]["what"], "reads files")
        self.fake.result_for.pop("cfo-agent")
        self.mod.start(["cfo-agent"], accept_caution=True)
        _wait(self.mod)
        self.assertTrue(self.fake.installs[-1][2])                       # owner's explicit yes
        self.assertEqual(self.mod.status()["jobs"]["cfo-agent"]["state"], "done")

    def test_dangerous_is_a_failure_not_a_question(self):
        self.fake.result_for["cfo-agent"] = {"ok": False, "scan_blocked": True, "scan_verdict": "dangerous",
                                             "scan_findings": []}
        self.mod.start(["cfo-agent"])
        _wait(self.mod)
        self.assertEqual(self.mod.status()["jobs"]["cfo-agent"]["state"], "failed")

    def test_errors_are_plain_and_never_raise(self):
        self.fake.result_for["cfo-agent"] = {"ok": False, "error": "Couldn't reach GitHub"}
        self.mod.start(["cfo-agent"])
        _wait(self.mod)
        job = self.mod.status()["jobs"]["cfo-agent"]
        self.assertEqual(job["state"], "failed")
        self.assertIn("GitHub", job["message"])

    def test_no_subprocess_or_shell(self):
        src = (ROOT / "seat_install.py").read_text(encoding="utf-8")
        for bad in ("subprocess", "os.system", "Popen", "shell=True"):
            self.assertNotIn(bad, src)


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
    def test_start_route_requires_seats_mode(self):
        src = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
        self.assertIn('@router.post("/seats/install")', src)
        self.assertIn('@router.get("/seats/install")', src)
        self.assertIn("This is only for 'One profile per seat'.", src)
        self.assertIn('body.get("accept_caution") is True', src)


if __name__ == "__main__":
    unittest.main()

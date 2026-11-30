"""v0.6.x one org: shared registry, setup mode, installs into seats, org-wide on/off.

Public-plugin rules these tests pin:
- Nothing is created, installed or changed in other profiles until the owner
  picks "one profile per seat". All-in-one never touches profiles.
- Every profile reads and writes the ROOT home's registry, so a seat running
  in its own profile lands on the same board.
- /ceo off in any seat puts CEO Pack to sleep in every seat.
"""
import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import org_state  # noqa: E402
import orchestration  # noqa: E402
import seat_profiles  # noqa: E402
import tasks  # noqa: E402

try:
    from tests.test_v050_commands import RecordingCtx, load_plugin_package
except ImportError:
    from test_v050_commands import RecordingCtx, load_plugin_package


class OrgBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = os.path.join(self.tmp.name, "org.db")
        self._bindings = dict(orchestration.SEAT_BINDINGS)
        orchestration.SEAT_BINDINGS.clear()

    def tearDown(self):
        orchestration.SEAT_BINDINGS.clear()
        orchestration.SEAT_BINDINGS.update(self._bindings)
        if self._old_env is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old_env
        self.tmp.cleanup()


class TestOrgState(OrgBase):
    def test_defaults_are_on_and_unchosen(self):
        self.assertEqual(org_state.load(), {"mode": None, "ceo_on": True})

    def test_linked_seats_from_before_mode_existed_mean_seats(self):
        seat_profiles.save({"CFO": "cfo-agent"})
        self.assertEqual(org_state.load()["mode"], "seats")

    def test_switch_and_mode_persist(self):
        org_state.set_on(False)
        org_state.set_mode("single")
        self.assertEqual(org_state.load(), {"mode": "single", "ceo_on": False})
        with self.assertRaises(ValueError):
            org_state.set_mode("everything")


class TestOneRegistry(unittest.TestCase):
    def test_a_profile_home_uses_the_root_registry(self):
        old = {k: os.environ.pop(k, None) for k in ("CEO_PACK_TASK_DB", "HERMES_HOME")}
        saved_mod = sys.modules.pop("hermes_constants", None)
        sys.modules["hermes_constants"] = None  # force the stdlib fallback
        try:
            with tempfile.TemporaryDirectory() as root:
                seat_home = Path(root) / "profiles" / "cfo-agent"
                seat_home.mkdir(parents=True)
                os.environ["HERMES_HOME"] = str(seat_home)
                importlib.reload(tasks)
                self.assertEqual(tasks.org_home(), Path(root))
                self.assertTrue(str(tasks._resolve_db_path()).startswith(root))
                self.assertNotIn("cfo-agent", str(tasks._resolve_db_path()))
        finally:
            sys.modules.pop("hermes_constants", None)
            if saved_mod is not None:
                sys.modules["hermes_constants"] = saved_mod
            os.environ.pop("HERMES_HOME", None)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
            importlib.reload(tasks)


class TestRegistryCarryOver(unittest.TestCase):
    def test_old_profile_registry_is_copied_once_never_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            seat_home = Path(root) / "profiles" / "cfo-agent"
            old = seat_home / "plugins" / "ceo-pack" / tasks.DB_NAME
            old.parent.mkdir(parents=True)
            old.write_bytes(b"old-registry")
            target = Path(root) / "plugins" / "ceo-pack" / tasks.DB_NAME
            orig_home = tasks._hermes_home
            tasks._hermes_home = lambda: seat_home
            try:
                self.assertEqual(tasks._carry_over_profile_registry(target), old)
                self.assertEqual(target.read_bytes(), b"old-registry")
                old.write_bytes(b"newer-but-ignored")
                self.assertIsNone(tasks._carry_over_profile_registry(target))
                self.assertEqual(target.read_bytes(), b"old-registry")
                self.assertTrue(old.exists(), "the old file is left in place")
            finally:
                tasks._hermes_home = orig_home


class TestInstallInto(OrgBase):
    def setUp(self):
        super().setUp()
        self.calls = []
        self._run, self._has = seat_profiles._run, seat_profiles._profile_has_plugin
        seat_profiles._run = lambda args: (self.calls.append(args) or (True, "ok"))

    def tearDown(self):
        seat_profiles._run, seat_profiles._profile_has_plugin = self._run, self._has
        super().tearDown()

    def test_main_agent_is_skipped(self):
        self.assertEqual(seat_profiles.install_into("default")["outcome"], "skipped_main")
        self.assertEqual(self.calls, [])

    def test_installs_with_hermes_own_cli_into_that_profile(self):
        seat_profiles._profile_has_plugin = lambda p: False
        out = seat_profiles.install_into("cfo-agent")
        self.assertEqual(out["outcome"], "installed")
        first = self.calls[0]
        self.assertEqual(first[:4], ["-p", "cfo-agent", "plugins", "install"])
        self.assertIn("--enable", first)
        self.assertIn(["-p", "cfo-agent", "config", "set",
                       "plugins.entries.ceo-pack.allow_gateway_injection", "true"], self.calls)

    def test_already_installed_is_just_enabled(self):
        seat_profiles._profile_has_plugin = lambda p: True
        out = seat_profiles.install_into("orion")
        self.assertEqual(out["outcome"], "enabled")
        self.assertEqual(self.calls[0], ["-p", "orion", "plugins", "enable", "ceo-pack"])

    def test_failure_is_reported_with_hermes_message(self):
        seat_profiles._profile_has_plugin = lambda p: False
        seat_profiles._run = lambda args: (False, "network unreachable")
        out = seat_profiles.install_into("cmo-agent")
        self.assertEqual(out["outcome"], "error")
        self.assertIn("network unreachable", out["error"])


class PluginBase(OrgBase):
    def setUp(self):
        super().setUp()
        self.pkg = load_plugin_package("ceo_pack_org_test_%d" % id(self))
        self.ctx = RecordingCtx()
        self.pkg.register(self.ctx)
        self.sp = importlib.import_module(self.pkg.__name__ + ".seat_profiles")
        self.org = importlib.import_module(self.pkg.__name__ + ".org_state")
        self.calls = []
        self.sp._run = lambda args: (self.calls.append(args) or (True, "ok"))
        self.sp._profile_has_plugin = lambda p: False
        profiles = [("default", "", True), ("cfo-agent", "CFO Agent", False), ("orion", "ORION — Chief Revenue Officer", False),
                    ("helper", "General helper", False)]
        created = []

        class Req:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        prov = types.SimpleNamespace(ProfileCreateRequest=Req,
                                     provision_profile=lambda r: (created.append(r.name) or types.SimpleNamespace(warnings=[])))
        prof = types.SimpleNamespace(
            profile_exists=lambda n: any(n == p[0] for p in profiles) or n in created,
            list_profiles=lambda **kw: [types.SimpleNamespace(name=n, description=d, is_default=x) for n, d, x in profiles],
            get_profile_dir=lambda n: Path(self.tmp.name) / n)
        self.created = created
        self.sp._hermes = lambda: (prov, prof)

    def cmd(self, name, args=""):
        return self.ctx.commands[name]["fn"](args)


class TestSetupFlow(PluginBase):
    def test_setup_without_a_choice_explains_both_options_and_changes_nothing(self):
        out = self.cmd("ceo", "setup")
        self.assertIn("/ceo setup single", out)
        self.assertIn("/ceo setup seats", out)
        self.assertEqual(self.created, [])
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.org.load()["mode"])

    def test_all_in_one_creates_and_installs_nothing(self):
        out = self.cmd("ceo", "setup single")
        self.assertIn("All-in-one", out)
        self.assertEqual(self.org.load()["mode"], "single")
        self.assertEqual(self.created, [])
        self.assertEqual(self.calls, [])

    def test_owner_can_pick_by_choice_prompt(self):
        asked = []

        def ask(question, choices):
            asked.append(question)
            if question.startswith("How should"):
                return "single"
            return None
        self.ctx.ask_choice = ask
        self.pkg._PLUGIN_CTX = self.ctx
        out = self.cmd("ceo", "setup")
        self.assertIn("All-in-one", out)
        self.assertTrue(asked)

    def test_seats_links_named_and_matched_agents_asks_for_the_rest(self):
        questions = []

        def ask(question, choices):
            questions.append(question)
            if "CTO" in question:
                return "helper"
            return "__new__"
        self.ctx.ask_choice = ask
        self.pkg._PLUGIN_CTX = self.ctx
        out = self.cmd("ceo", "setup seats CLO=helper2")
        saved = self.sp.load()
        self.assertEqual(saved["CLO"], "helper2")          # named by the owner
        self.assertEqual(saved["CFO"], "cfo-agent")       # matched by name
        self.assertEqual(saved["CRO"], "orion")           # matched by description
        self.assertEqual(saved["CTO"], "helper")          # owner picked when asked
        self.assertTrue(any("CTO" in q for q in questions))
        self.assertNotIn("CFO", " ".join(questions))      # clear matches are not asked
        installed = {c[1] for c in self.calls if c[2:4] == ["plugins", "install"]}
        self.assertIn("cfo-agent", installed)
        self.assertNotIn("default", installed)
        self.assertIn("one profile per seat", out)
        self.assertTrue(self.org.load()["ceo_on"])


class TestOrgWideSwitch(PluginBase):
    def test_off_puts_tools_commands_and_gate_to_sleep(self):
        out = self.cmd("ceo", "off")
        self.assertIn("whole org", out)
        self.assertFalse(self.org.is_on())
        tool = self.ctx.tools["ceo_task_list"]["handler"]
        self.assertIn("off for your whole org", json.loads(tool({}))["error"])
        self.assertIn("off for your whole org", self.cmd("brief", "launch the promo"))
        seen = []
        self.pkg._GATE_OBSERVER = lambda **kw: seen.append(kw)
        self.pkg._on_pre_tool_call(tool_name="send_email", args={})
        self.assertEqual(seen, [], "the gate must not watch while CEO is off")

    def test_on_wakes_everything(self):
        self.cmd("ceo", "off")
        out = self.cmd("ceo", "on")
        self.assertIn("whole org", out)
        tool = self.ctx.tools["ceo_task_list"]["handler"]
        self.assertNotIn("off for your whole org", tool({}))

    def test_owner_approval_guard_still_blocks_while_off(self):
        self.cmd("ceo", "off")
        out = self.pkg._on_pre_tool_call(tool_name="ceo_task_approve", args={})
        self.assertEqual(out["action"], "block")


if __name__ == "__main__":
    unittest.main()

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


class TestSeatInstallCommands(OrgBase):
    def test_commands_cover_each_seat_profile_on_both_shells(self):
        # revision="" keeps this independent of whether the suite runs inside a git checkout.
        cmds = seat_profiles.install_commands(["cfo-agent", "sales-bot"], source="https://example.com/ceo-pack.git", revision="")
        for shell in ("powershell", "bash"):
            self.assertIn("cfo-agent", cmds[shell])
            self.assertIn("sales-bot", cmds[shell])
            self.assertIn("plugins install https://example.com/ceo-pack.git --enable", cmds[shell])
            self.assertIn("plugins.entries.ceo-pack.allow_gateway_injection true", cmds[shell])
        self.assertIn("foreach ($p in", cmds["powershell"])
        self.assertIn("for p in", cmds["bash"])

    def test_main_agent_is_never_listed(self):
        seat_profiles.save({"CFO": "cfo-agent", "COO": "default"})
        self.assertEqual(seat_profiles.seat_install_profiles(), ["cfo-agent"])

    def test_source_url_never_carries_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            git = Path(d) / ".git"
            git.mkdir()
            (git / "config").write_text('[remote "origin"]\n\turl = https://bob:ghp_SECRET@github.com/x/ceo-pack.git\n')
            (git / "HEAD").write_text("ref: refs/heads/feature\n")
            orig = seat_profiles.__file__
            seat_profiles.__file__ = str(Path(d) / "seat_profiles.py")
            try:
                src = seat_profiles.install_source()
            finally:
                seat_profiles.__file__ = orig
        # No "#branch": Hermes reads a fragment as a subdirectory (the live
        # test failed on exactly that). The exact commit goes in --ref.
        self.assertEqual(src, "https://github.com/x/ceo-pack.git")
        self.assertNotIn("SECRET", src)

    def test_plugin_code_never_shells_out(self):
        for name in ("seat_profiles.py", "org_state.py", "__init__.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("import subprocess", text, name)


class PluginBase(OrgBase):
    def setUp(self):
        super().setUp()
        self.pkg = load_plugin_package("ceo_pack_org_test_%d" % id(self))
        self.ctx = RecordingCtx()
        self.pkg.register(self.ctx)
        self.sp = importlib.import_module(self.pkg.__name__ + ".seat_profiles")
        self.org = importlib.import_module(self.pkg.__name__ + ".org_state")
        self.calls = []
        profiles = [("default", "", True), ("cfo-agent", "CFO Agent", False), ("sales-bot", "Sales Bot — Chief Revenue Officer", False),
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
        self.assertIn("One agent will do every job", out)
        self.assertEqual(self.org.load()["mode"], "single")
        self.assertEqual(self.created, [])
        self.assertEqual(self.calls, [])

    def test_owner_can_pick_by_choice_prompt(self):
        asked = []

        def ask(question, choices):
            asked.append(question)
            if question.startswith("How do you want"):
                return "single"
            return None
        self.ctx.ask_choice = ask
        self.pkg._PLUGIN_CTX = self.ctx
        out = self.cmd("ceo", "setup")
        self.assertIn("One agent will do every job", out)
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
        self.assertEqual(saved["CRO"], "sales-bot")           # matched by description
        self.assertEqual(saved["CTO"], "helper")          # owner picked when asked
        self.assertTrue(any("CTO" in q for q in questions))
        self.assertNotIn("CFO", " ".join(questions))      # clear matches are not asked
        self.assertIn("every job has its own agent", out)
        self.assertIn("Get connected", out)          # points to the permission card
        self.assertNotIn("plugins install", out)      # no terminal commands in chat
        self.assertNotIn("'default'", out)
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

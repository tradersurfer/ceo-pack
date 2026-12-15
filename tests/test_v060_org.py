"""v0.6.x one org: registry location, setup mode, seat commands, org-wide on/off.

Public-plugin rules these tests pin:
- Nothing is created, installed or changed in other profiles. All-in-one
  never touches profiles; seats mode links existing agents and creates one
  only when the owner explicitly picks "create".
- The registry lives in the ACTIVE profile's Hermes home by default (single
  mode included). Only after the owner picks "one profile per seat" does it
  move to the root home, shared by every seat, and only then is the active
  profile's registry copied there (once, never overwriting).
- /ceo off in any seat puts CEO Pack to sleep in every seat.
"""
import importlib
import json
import os
import sqlite3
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


class RegistryBase(unittest.TestCase):
    """A root home with a seat profile under it; CEO Pack runs in the seat."""

    def setUp(self):
        self._old = {k: os.environ.pop(k, None) for k in ("CEO_PACK_TASK_DB", "HERMES_HOME")}
        self._saved_mod = sys.modules.pop("hermes_constants", None)
        sys.modules["hermes_constants"] = None  # force the stdlib fallback
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.seat_home = self.root / "profiles" / "cfo-agent"
        self.seat_home.mkdir(parents=True)
        os.environ["HERMES_HOME"] = str(self.seat_home)
        importlib.reload(tasks)
        importlib.reload(org_state)

    def tearDown(self):
        sys.modules.pop("hermes_constants", None)
        if self._saved_mod is not None:
            sys.modules["hermes_constants"] = self._saved_mod
        os.environ.pop("HERMES_HOME", None)
        for k, v in self._old.items():
            if v is not None:
                os.environ[k] = v
        importlib.reload(tasks)
        importlib.reload(org_state)
        self.tmp.cleanup()


class TestRegistryLocation(RegistryBase):
    def test_default_is_the_active_profile_home(self):
        self.assertEqual(tasks.org_home(), self.seat_home)
        self.assertTrue(str(tasks._resolve_db_path()).startswith(str(self.seat_home)))
        tasks.init_db()
        self.assertFalse((self.root / "plugins" / "ceo-pack" / tasks.DB_NAME).exists(),
                         "nothing is written to the root home by default")

    def test_single_mode_stays_in_the_active_profile(self):
        org_state.set_mode("single")
        self.assertEqual(tasks.org_home(), self.seat_home)
        self.assertFalse((self.root / "plugins" / "ceo-pack").exists())

    def test_seats_mode_moves_every_profile_to_the_root_registry(self):
        org_state.set_mode("seats")
        self.assertEqual(tasks.org_home(), self.root)
        self.assertNotIn("cfo-agent", str(tasks._resolve_db_path()))
        other = self.root / "profiles" / "cmo-agent"
        other.mkdir(parents=True)
        os.environ["HERMES_HOME"] = str(other)
        self.assertEqual(tasks.org_home(), self.root, "another seat profile finds the same board")

    def test_back_to_single_returns_to_the_active_profile(self):
        org_state.set_mode("seats")
        org_state.set_mode("single")
        self.assertEqual(tasks.org_home(), self.seat_home)
        self.assertEqual(org_state.load()["mode"], "single")


class TestRegistryCopy(RegistryBase):
    def _seed_profile_registry(self, title):
        tasks.init_db()
        run = tasks.create_task_run("goal", "CFO")
        tasks.create_task(run_id=run, seat="CFO", title=title)
        return Path(tasks._resolve_db_path())

    def _titles(self, db):
        with sqlite3.connect(db) as c:
            return [r[0] for r in c.execute("SELECT title FROM tasks")]

    def test_no_copy_until_the_owner_picks_seats(self):
        self._seed_profile_registry("profile task")
        org_state.set_mode("single")
        tasks.init_db()
        self.assertFalse((self.root / "plugins" / "ceo-pack" / tasks.DB_NAME).exists())

    def test_seats_copies_the_active_registry_once_never_overwriting(self):
        src = self._seed_profile_registry("profile task")
        org_state.set_mode("seats")
        shared = self.root / "plugins" / "ceo-pack" / tasks.DB_NAME
        self.assertEqual(self._titles(shared), ["profile task"])
        self.assertTrue(src.exists(), "the profile's own registry is left in place")
        # A second pick never overwrites the shared board.
        with sqlite3.connect(src) as c:
            c.execute("UPDATE tasks SET title = 'changed later'")
        org_state.set_mode("single")
        org_state.set_mode("seats")
        self.assertEqual(self._titles(shared), ["profile task"])

    def test_old_carry_over_is_gone(self):
        self.assertFalse(hasattr(tasks, "_carry_over_profile_registry"))


class TestSeatInstallCommands(OrgBase):
    def test_commands_cover_each_seat_profile_on_both_shells(self):
        # revision="" keeps this independent of whether the suite runs inside a git checkout.
        cmds = seat_profiles.install_commands(["cfo-agent", "sales-bot"], source="https://example.com/ceo-pack.git", revision="")
        for shell in ("powershell", "bash"):
            self.assertIn("cfo-agent", cmds[shell])
            self.assertIn("sales-bot", cmds[shell])
            self.assertIn("plugins install https://example.com/ceo-pack.git --enable", cmds[shell])
            # 0.6.2 (review #27): opt-in, in its own block.
            self.assertNotIn("allow_gateway_injection", cmds[shell])
            self.assertIn("plugins.entries.ceo-pack.allow_gateway_injection true", cmds[shell + "_replies"])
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
        self.assertIn("one profile per seat", out)
        self.assertIn("Get connected", out)          # points to the commands card
        self.assertNotIn("plugins install", out)      # no terminal commands in chat
        self.assertNotIn("'default'", out)
        self.assertTrue(self.org.load()["ceo_on"])


class TestOrgWideSwitch(PluginBase):
    def test_off_puts_tools_and_commands_to_sleep_but_not_the_gate(self):
        out = self.cmd("ceo", "off")
        self.assertIn("whole org", out)
        self.assertFalse(self.org.is_on())
        tool = self.ctx.tools["ceo_task_list"]["handler"]
        self.assertIn("off for your whole org", json.loads(tool({}))["error"])
        self.assertIn("off for your whole org", self.cmd("brief", "launch the promo"))
        seen = []
        self.pkg._GATE_OBSERVER = lambda **kw: seen.append(kw)
        self.pkg._on_pre_tool_call(tool_name="send_email", args={})
        # Changed in 0.6.2 (security review #22): the org switch sleeps the
        # C-suite features only. The safety gate keeps observing, so an
        # agent that flips the switch cannot blind the audit.
        self.assertEqual([k["tool_name"] for k in seen], ["send_email"],
                         "the gate keeps watching while CEO is off")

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

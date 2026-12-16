"""v0.7 phase 1: the CEO board on Hermes Kanban, plus seat versions.

Real SQLite registry in a temp dir and the real tasks / kanban_bridge /
seat_profiles / tools modules. Hermes itself is represented only by what it
hands a plugin: a kanban_create call + result (post_tool_call) and the kanban
lifecycle hook keywords (task_id, board, assignee, run_id, summary/reason).
"""

import importlib.util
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

import kanban_bridge as kb  # noqa: E402
import seat_profiles  # noqa: E402
import tasks as T  # noqa: E402
import tools  # noqa: E402


class _Reg(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "reg.db")
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        T.init_db()
        self.run = T.create_task_run("Launch the holiday promo", "CEO")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self._tmp.cleanup()

    def _assigned(self, seat="CFO", title="Budget the promo", **kw):
        tid = T.create_task(self.run, seat, title, description="Set a spend cap.", **kw)
        self.assertEqual(T.try_assign_task(tid, "owner")[0], "assigned")
        return tid

    def _create(self, card_id, key, assignee="default", board=None, ok=True):
        args = {"title": "x", "assignee": assignee, "idempotency_key": key}
        if board:
            args["board"] = board
        result = json.dumps({"ok": True, "task_id": card_id} if ok else {"ok": False, "error": "nope"})
        return kb.observe_kanban_create(args, result)


class TestBoardPlan(_Reg):
    def test_only_assigned_tasks_become_cards(self):
        a = self._assigned("CFO")
        b = T.create_task(self.run, "CMO", "Write the promo copy")                       # proposed, Type 2
        c = T.create_task(self.run, "CLO", "Sign the vendor deal", approval_required=True)  # Type 1, unapproved
        plan = kb.board_plan(self.run)
        self.assertEqual(plan["status"], "ok")
        self.assertEqual([x["for_task"] for x in plan["cards"]], [a])
        reasons = {s["task_id"]: s["reason"] for s in plan["skipped"]}
        self.assertIn("not assigned yet", reasons[b])
        self.assertIn("waits for the owner's approval", reasons[c])

    def test_card_fields_and_brief_fan_in(self):
        a = self._assigned("CFO")
        plan = kb.board_plan(self.run, board="promo")
        card = plan["cards"][0]
        self.assertEqual(card["idempotency_key"], "ceo-pack:task:%s" % a)
        self.assertEqual(card["board"], "promo")
        self.assertTrue(card["title"].startswith("[CFO] "))
        self.assertIn("CEO Pack task: %s" % a, card["body"])
        self.assertIn(kb.OWNER_OK, card["body"])
        brief = plan["brief"]
        self.assertEqual(brief["idempotency_key"], "ceo-pack:run:%s:brief" % self.run)
        self.assertIn("parents", brief)
        self.assertIn("Do not mark anything verified", brief["body"])
        self.assertEqual(len(plan["steps"]), 3)

    def test_assignee_is_the_seat_profile_or_this_agent(self):
        self._assigned("CFO")
        self._assigned("CMO", "Write copy")
        seat_profiles.save({"CFO": "cfo-agent"})
        plan = kb.board_plan(self.run)
        by_seat = {c["seat"]: c["assignee"] for c in plan["cards"]}
        self.assertEqual(by_seat["CFO"], "cfo-agent")
        self.assertEqual(by_seat["CMO"], T.current_profile())

    def test_already_on_the_board_is_skipped_and_no_second_brief(self):
        a = self._assigned("CFO")
        self._create("k1", kb.card_key(a))
        self._create("k2", kb.brief_key(self.run))
        plan = kb.board_plan(self.run)
        self.assertEqual(plan["cards"], [])
        self.assertIsNone(plan["brief"])
        self.assertIn("already on the board", plan["skipped"][0]["reason"])

    def test_seat_scope_hides_other_seats(self):
        self._assigned("CFO")
        self._assigned("CMO", "Write copy")
        plan = kb.board_plan(self.run, scope=frozenset({"CMO"}))
        self.assertEqual([c["seat"] for c in plan["cards"]], ["CMO"])
        self.assertEqual(kb.board_plan("nope")["status"], "error")

    def test_plan_changes_nothing(self):
        a = self._assigned("CFO")
        before = T.get_task(a)
        kb.board_plan(self.run)
        self.assertEqual(T.get_task(a)["status"], before["status"])
        self.assertEqual(T.kanban_links_for_run(self.run), [])

    def test_tool_wrapper(self):
        self._assigned("CFO")
        out = json.loads(tools.ceo_board_plan({"run_id": self.run}))
        self.assertEqual(out["status"], "success")
        self.assertEqual(len(out["cards"]), 1)
        self.assertEqual(json.loads(tools.ceo_board_plan({}))["status"], "error")
        self.assertEqual(json.loads(tools.ceo_board_plan({"run_id": self.run, "board": 5}))["status"], "error")


class TestLinksAndLifecycle(_Reg):
    def test_create_links_only_our_keys_and_good_results(self):
        a = self._assigned("CFO")
        self.assertEqual(self._create("k1", kb.card_key(a), assignee="cfo-agent", board="promo"), "k1")
        link = T.get_kanban_link("k1")
        self.assertEqual((link["ceo_task_id"], link["board"], link["assignee"], link["status"]),
                         (a, "promo", "cfo-agent", "created"))
        self.assertIsNone(kb.observe_kanban_create({"idempotency_key": "someone-else:1"}, '{"task_id":"k9"}'))
        self.assertIsNone(self._create("k3", kb.card_key(a), ok=False))
        self.assertIsNone(self._create("k4", kb.card_key("no-such-task")))
        self.assertIsNone(kb.observe_kanban_create("not a dict", None))

    def test_claimed_completed_moves_to_completed_never_verified(self):
        a = self._assigned("CFO")
        self._create("k1", kb.card_key(a))
        kb.on_kanban_task_claimed(task_id="k1", board=None, assignee="default", run_id=7)
        self.assertEqual(T.get_task(a)["status"], "running")
        kb.on_kanban_task_completed(task_id="k1", summary="Cap set at $2,000; sheet in the shared drive.", run_id=7)
        self.assertEqual(T.get_task(a)["status"], "completed")
        self.assertEqual(T.get_kanban_link("k1")["status"], "done")
        notes = [h["note"] for h in T.get_task_history(a)]
        self.assertTrue(any("card k1 done" in (n or "") for n in notes))

    def test_completed_without_a_claim_still_lands(self):
        a = self._assigned("CFO")
        self._create("k1", kb.card_key(a))
        kb.on_kanban_task_completed(task_id="k1")
        self.assertEqual(T.get_task(a)["status"], "completed")

    def test_blocked_then_resumed(self):
        a = self._assigned("CFO")
        self._create("k1", kb.card_key(a))
        kb.on_kanban_task_blocked(task_id="k1", reason="Needs the owner's budget number")
        self.assertEqual(T.get_task(a)["status"], "blocked")
        kb.on_kanban_task_claimed(task_id="k1")
        self.assertEqual(T.get_task(a)["status"], "running")

    def test_unapproved_type1_never_moves(self):
        c = T.create_task(self.run, "CLO", "Sign the vendor deal", approval_required=True)
        self._create("k1", kb.card_key(c))   # a card made against the plan's advice
        kb.on_kanban_task_claimed(task_id="k1")
        kb.on_kanban_task_completed(task_id="k1")
        self.assertEqual(T.get_task(c)["status"], "proposed")

    def test_unknown_cards_and_bad_input_never_raise(self):
        kb.on_kanban_task_claimed(task_id="ghost")
        kb.on_kanban_task_completed()
        kb.on_kanban_task_blocked(task_id=None, reason=object())

    def test_summary_is_trimmed_and_redacted(self):
        a = self._assigned("CFO")
        self._create("k1", kb.card_key(a))
        kb.on_kanban_task_completed(task_id="k1", summary="done, api_key=sk-live-abcdefghijklmnopqrstuvwxyz123456 " + "x" * 900)
        note = [h["note"] for h in T.get_task_history(a)][-1]
        self.assertLess(len(note), 600)
        self.assertNotIn("sk-live-abcdefghijklmnopqrstuvwxyz123456", note)

    def test_brief_card_tracks_without_a_task(self):
        self._create("kb1", kb.brief_key(self.run))
        kb.on_kanban_task_completed(task_id="kb1", summary="Brief posted")
        self.assertEqual(T.get_kanban_link("kb1")["status"], "done")


class TestSchemaV6(unittest.TestCase):
    def test_v5_registry_upgrades(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "old.db")
            T.init_db(db)
            with sqlite3.connect(db) as c:
                c.execute("DROP TABLE kanban_links")
                c.execute("DELETE FROM schema_version")
                c.execute("INSERT INTO schema_version (version) VALUES (5)")
            T.init_db(db)
            with sqlite3.connect(db) as c:
                self.assertEqual(c.execute("SELECT version FROM schema_version").fetchone()[0], 6)
                c.execute("SELECT kanban_task_id FROM kanban_links").fetchall()


class TestRegistration(unittest.TestCase):
    def test_manifest_and_hooks(self):
        import yaml
        m = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertIn("ceo_board_plan", m["provides_tools"])
        for h in ("kanban_task_claimed", "kanban_task_completed", "kanban_task_blocked"):
            self.assertIn(h, m["provides_hooks"])
        src = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.assertIn('ctx.register_hook("kanban_task_completed", _kb.on_kanban_task_completed)', src)
        self.assertIn('name="ceo_board_plan"', src)

    def test_never_writes_hermes_board_itself(self):
        src = (ROOT / "kanban_bridge.py").read_text(encoding="utf-8")
        for bad in ("hermes_cli", "kanban_db", "sub" + "process", "sqlite3"):
            self.assertNotIn(bad, src)


class TestSeatVersions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._saved = {k: sys.modules.get(k) for k in ("hermes_cli", "hermes_cli.profiles")}
        prof = types.ModuleType("hermes_cli.profiles")
        prof.get_profile_dir = lambda name: self.root / name
        sys.modules.update({"hermes_cli": types.ModuleType("hermes_cli"), "hermes_cli.profiles": prof})

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        self.tmp.cleanup()

    def _install(self, profile, version):
        d = self.root / profile / "plugins" / "ceo-pack"
        d.mkdir(parents=True)
        (d / "plugin.yaml").write_text("name: ceo-pack\nversion: %s\n" % version, encoding="utf-8")

    def test_versions_and_outdated(self):
        self._install("cfo-agent", "0.6.0")
        self._install("cmo-agent", seat_profiles.own_version())
        (self.root / "clo-agent").mkdir()
        vers = seat_profiles.installed_versions(["cfo-agent", "cmo-agent", "clo-agent"])
        self.assertEqual(vers, {"cfo-agent": "0.6.0", "cmo-agent": seat_profiles.own_version(), "clo-agent": None})
        self.assertEqual(seat_profiles.outdated_profiles(vers, seat_profiles.own_version()), ["cfo-agent"])
        self.assertEqual(seat_profiles.outdated_profiles({"a": "0.6.10"}, "0.6.2"), [])

    def test_update_commands_force_and_stay_safe(self):
        out = seat_profiles.install_commands(["cfo-agent"], source=seat_profiles.DEFAULT_SOURCE, revision="v0.6.2", force=True)
        self.assertIn("plugins install https://github.com/tradersurfer/ceo-pack.git --force --ref v0.6.2 --enable", out["powershell"])
        self.assertNotIn("--force", seat_profiles.install_commands(["cfo-agent"], revision="v0.6.2")["bash"])
        self.assertEqual(seat_profiles.install_commands(["bad name; rm"], force=True)["bash"], "")


def _load_api():
    spec = importlib.util.spec_from_file_location("ceo_pack_dashboard_api_v070", ROOT / "dashboard" / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ceo_pack_dashboard_api_v070"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestApi(_Reg):
    def test_tasks_carry_their_kanban_card(self):
        api = _load_api()
        api._tasks = T
        a = self._assigned("CFO")
        b = self._assigned("CMO", "Write copy")
        self._create("k1", kb.card_key(a), assignee="cfo-agent")
        rows = {t["task_id"]: t for t in api.list_tasks()["tasks"]}
        self.assertEqual(rows[a]["kanban"]["card"], "k1")
        self.assertEqual(rows[a]["kanban"]["status"], "created")
        self.assertIsNone(rows[b]["kanban"])
        self.assertEqual(api.task_detail(a)["kanban"]["assignee"], "cfo-agent")

    def test_seat_install_reports_versions(self):
        api = _load_api()
        fake = types.SimpleNamespace(
            seat_install_profiles=lambda: ["cfo-agent"], check_installed=lambda p: {"cfo-agent": True},
            install_commands=seat_profiles.install_commands, installed_versions=lambda p: {"cfo-agent": "0.6.0"},
            own_version=lambda: "0.6.2", outdated_profiles=seat_profiles.outdated_profiles)
        api._seats = fake
        out = api.seat_install_status_route()
        self.assertEqual(out["outdated"], ["cfo-agent"])
        self.assertEqual(out["current_version"], "0.6.2")
        self.assertIn("--force", out["update_commands"]["bash"])


class TestDashboardStatic(unittest.TestCase):
    def test_chip_and_update_block(self):
        js = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
        self.assertIn("function KanbanChip", js)
        self.assertIn('"Kanban · " + word', js)
        self.assertIn('"Copy update"', js)
        self.assertIn("ceo-dot-update", js)


if __name__ == "__main__":
    unittest.main()

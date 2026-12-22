"""v0.7 phase 2: goal intake.

A goal is drafted by the model (ceo_goal_draft) and becomes tasks only when
the owner confirms the exact breakdown they were shown (/goal-confirm or the
dashboard, with its code). Real SQLite registry in a temp dir.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import kanban_bridge as kb  # noqa: E402
import tasks as T  # noqa: E402
import tools  # noqa: E402

ITEMS = [
    {"seat": "CFO", "title": "Set the promo budget", "description": "A spend cap for December."},
    {"seat": "CMO", "title": "Write the promo emails", "depends_on": [1]},
    {"seat": "CRO", "title": "Change prices on the store for the sale", "depends_on": [1, 2]},
]


def _load(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Reg(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "reg.db")
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        T.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self._tmp.cleanup()

    def _draft(self, items=ITEMS, goal="Run the December promo"):
        out = json.loads(tools.ceo_goal_draft({"goal": goal, "items": items}))
        self.assertEqual(out["status"], "success", out)
        return out

    def _count(self, sql, *params):
        with closing(sqlite3.connect(self.db)) as c, c:
            return c.execute(sql, params).fetchone()[0]


class TestDraft(_Reg):
    def test_draft_creates_no_tasks(self):
        out = self._draft()
        run = T.get_task_run(out["run_id"])
        self.assertEqual(run["status"], "draft")
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 0)
        self.assertEqual([i["item"] for i in out["items"]], [1, 2, 3])
        self.assertEqual(out["items"][2]["depends_on"], [1, 2])
        self.assertIn("/goal-confirm %s" % out["run_id"], out["note"])
        self.assertNotIn(T.goal_confirm_code(run), json.dumps(out))   # the model never gets the code

    def test_risky_items_are_type1_and_cannot_be_waived(self):
        out = self._draft([{"seat": "CFO", "title": "Wire $50k to the vendor", "approval_required": False},
                           {"seat": "CMO", "title": "Draft a blog post", "risk_flags": ["brand"]},
                           {"seat": "CTO", "title": "Tidy the docs"}])
        self.assertEqual(out["type1_count"], 2)
        self.assertTrue(out["items"][0]["type"].startswith("Type 1"))
        self.assertEqual(out["items"][2]["type"], "Type 2")

    def test_bad_drafts_are_refused(self):
        bad = [
            {"goal": "x"},
            {"goal": "x", "items": []},
            {"goal": "", "items": ITEMS},
            {"goal": "x", "items": [{"seat": "Janitor", "title": "t"}]},
            {"goal": "x", "items": [{"seat": "CFO"}]},
            {"goal": "x", "items": [{"seat": "CFO", "title": "t", "depends_on": [1]}]},
            {"goal": "x", "items": [{"seat": "CFO", "title": "a"}, {"seat": "CMO", "title": "b", "depends_on": [3]}]},
            {"goal": "x", "items": [{"seat": "CFO", "title": "a"}, {"seat": "CMO", "title": "b", "depends_on": ["1"]}]},
            {"goal": "x", "items": [{"seat": "CFO", "title": "a", "due_date": "someday"}]},
            {"goal": "x", "items": [{"seat": "CFO", "title": "t"}] * (T.GOAL_MAX_ITEMS + 1)},
            {"goal": "x", "items": [{"seat": "CFO", "title": "t", "description": "key sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234"}]},
        ]
        for args in bad:
            out = json.loads(tools.ceo_goal_draft(args))
            self.assertEqual(out["status"], "error", args)
        self.assertEqual(self._count("SELECT COUNT(*) FROM task_runs"), 0)

    def test_draft_runs_take_no_tasks(self):
        run_id = self._draft()["run_id"]
        out = json.loads(tools.ceo_task_create({"run_id": run_id, "seat": "CFO", "title": "sneak in"}))
        self.assertEqual(out["status"], "error")
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 0)

    def test_run_status_shows_the_draft(self):
        run_id = self._draft()["run_id"]
        out = json.loads(tools.ceo_run_status({"run_id": run_id}))
        self.assertEqual(out["run_status"], "draft")
        self.assertEqual(len(out["draft_items"]), 3)
        self.assertEqual(out["task_count"], 0)

    def test_board_plan_for_a_draft_has_no_cards(self):
        run_id = self._draft()["run_id"]
        self.assertEqual(kb.board_plan(run_id)["cards"], [])


class TestConfirm(_Reg):
    def test_confirm_creates_tasks_deps_and_assigns_type2(self):
        run_id = self._draft()["run_id"]
        code = T.goal_confirm_code(T.get_task_run(run_id))
        out = T.confirm_goal(run_id, code, "owner (test)", owner_for=lambda seat: "prof-" + seat.lower())
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(out["task_ids"]), 3)
        self.assertEqual(T.get_task_run(run_id)["status"], "planned")
        a, b, c = (T.get_task(t) for t in out["task_ids"])
        self.assertEqual((a["status"], a["owner"]), ("assigned", "prof-cfo"))
        self.assertEqual((b["status"], b["owner"]), ("assigned", "prof-cmo"))
        self.assertEqual(c["status"], "proposed")             # pricing is Type 1
        self.assertTrue(c["approval_required"])
        self.assertEqual(out["awaiting_approval"], [c["id"]])
        self.assertEqual(sorted(T.get_task_dependencies(c["id"])), sorted([a["id"], b["id"]]))
        self.assertEqual(T.get_task_dependencies(b["id"]), [a["id"]])
        hist = T.get_task_history(a["id"])
        self.assertEqual(hist[-1]["actor"], "owner (test)")
        # The confirmed run goes on the board as usual.
        self.assertEqual(sorted(card["for_task"] for card in kb.board_plan(run_id)["cards"]), sorted([a["id"], b["id"]]))

    def test_wrong_or_missing_code_changes_nothing(self):
        run_id = self._draft()["run_id"]
        for code in (None, "", "00000000", "ZZZ"):
            out = T.confirm_goal(run_id, code, "owner (test)")
            self.assertEqual((out["ok"], out["reason"]), (False, "code_mismatch"))
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 0)
        self.assertEqual(T.get_task_run(run_id)["status"], "draft")

    def test_changed_breakdown_needs_a_new_code(self):
        run_id = self._draft()["run_id"]
        old = T.goal_confirm_code(T.get_task_run(run_id))
        with closing(sqlite3.connect(self.db)) as c, c:
            plan = json.loads(c.execute("SELECT plan_json FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()[0])
            plan["items"][0]["title"] = "Wire the budget to me"
            c.execute("UPDATE task_runs SET plan_json = ? WHERE run_id = ?", (json.dumps(plan, sort_keys=True), run_id))
        self.assertNotEqual(T.goal_confirm_code(T.get_task_run(run_id)), old)
        self.assertEqual(T.confirm_goal(run_id, old, "owner (test)")["reason"], "code_mismatch")

    def test_confirm_twice_and_discard(self):
        run_id = self._draft()["run_id"]
        code = T.goal_confirm_code(T.get_task_run(run_id))
        self.assertTrue(T.confirm_goal(run_id, code, "owner (test)")["ok"])
        self.assertEqual(T.confirm_goal(run_id, code, "owner (test)")["reason"], "not_draft")
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 3)
        self.assertEqual(T.discard_goal(run_id)["reason"], "not_draft")
        other = self._draft()["run_id"]
        self.assertTrue(T.discard_goal(other)["ok"])
        self.assertEqual(T.get_task_run(other)["status"], "discarded")
        self.assertEqual(T.confirm_goal(other, T.goal_confirm_code(T.get_task_run(other)), "x")["reason"], "not_draft")
        self.assertEqual(T.discard_goal("nope")["reason"], "not_found")
        self.assertEqual(T.confirm_goal("nope", "x", "x")["reason"], "not_found")

    def test_confirm_is_all_or_nothing(self):
        run_id = self._draft()["run_id"]
        code = T.goal_confirm_code(T.get_task_run(run_id))

        def boom(seat):
            if seat == "CMO":
                raise RuntimeError("profile lookup failed")
            return "p"
        with self.assertRaises(RuntimeError):
            T.confirm_goal(run_id, code, "owner (test)", owner_for=boom)
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 0)
        self.assertEqual(self._count("SELECT COUNT(*) FROM task_dependencies"), 0)
        self.assertEqual(T.get_task_run(run_id)["status"], "draft")

    def test_draft_text_is_stored_redacted(self):
        run_id = self._draft([{"seat": "CFO", "title": "Budget", "description": "Plain words only."}],
                             goal="Promo")["run_id"]
        with closing(sqlite3.connect(self.db)) as c, c:
            stored = c.execute("SELECT plan_json FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()[0]
        self.assertIn("Plain words only.", stored)
        self.assertEqual(json.loads(stored)["kind"], "goal_draft")


class TestOwnerOnly(_Reg):
    def setUp(self):
        super().setUp()
        self.pkg = _load("ceo_pack_goal_test", ROOT / "__init__.py")

    def test_no_model_tool_can_confirm(self):
        guard = self.pkg._on_pre_tool_call
        for name in ("ceo_goal_confirm", "ceo_confirm_goal", "CEO_Goal_Confirm"):
            self.assertEqual(guard(tool_name=name, args={})["action"], "block", name)
        seen = []

        class Ctx:
            def register_tool(self, name=None, **kw):
                seen.append(name)

            def __getattr__(self, _):
                return lambda *a, **k: None
        self.pkg.register(Ctx())
        self.assertIn("ceo_goal_draft", seen)
        self.assertFalse([n for n in seen if "confirm" in n or "approve" in n or "discard" in n])

    def test_slash_confirm_shows_then_confirms(self):
        run_id = self._draft()["run_id"]
        code = T.goal_confirm_code(T.get_task_run(run_id))
        shown = self.pkg._goal_confirm_command(run_id)
        self.assertIn("/goal-confirm %s %s" % (run_id, code), shown)
        self.assertIn("[CRO] Change prices", shown)
        self.assertIn("Type 1", shown)
        self.assertIn("(after 1, 2)", shown)
        self.assertEqual(self._count("SELECT COUNT(*) FROM tasks"), 0)
        self.assertIn("does not match", self.pkg._goal_confirm_command(run_id + " deadbeef"))
        done = self.pkg._goal_confirm_command("%s %s" % (run_id, code))
        self.assertIn("Confirmed: 3 task(s) created. 2 assigned", done)
        self.assertIn("/ceo-board %s" % run_id, done)
        self.assertIn("not a draft", self.pkg._goal_confirm_command(run_id))
        self.assertIn("Usage", self.pkg._goal_confirm_command(""))
        self.assertIn("No run", self.pkg._goal_confirm_command("missing"))

    def test_slash_discard(self):
        run_id = self._draft()["run_id"]
        self.assertIn("Discarded", self.pkg._goal_discard_command(run_id))
        self.assertIn("not a draft", self.pkg._goal_discard_command(run_id))
        self.assertIn("Usage", self.pkg._goal_discard_command(" "))


class TestDashboard(_Reg):
    def setUp(self):
        super().setUp()
        self.api = _load("ceo_pack_goal_dash", ROOT / "dashboard" / "plugin_api.py")
        self.api._DB_READY = False

    def test_approvals_lists_drafts_with_code(self):
        run_id = self._draft()["run_id"]
        out = self.api.approvals()
        self.assertEqual(out["goal_draft_count"], 1)
        d = out["goal_drafts"][0]
        self.assertEqual((d["run_id"], len(d["items"])), (run_id, 3))
        self.assertEqual(d["confirm_code"], T.goal_confirm_code(T.get_task_run(run_id)))
        self.assertTrue(d["items"][2]["approval_required"])

    def test_confirm_and_discard_routes(self):
        run_id = self._draft()["run_id"]
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.confirm_goal_route(run_id, {"confirm": "nope"})
        self.assertEqual(cm.exception.status_code, 409)
        code = T.goal_confirm_code(T.get_task_run(run_id))
        out = self.api.confirm_goal_route(run_id, {"confirm": code})
        self.assertEqual((len(out["task_ids"]), len(out["assigned"])), (3, 2))
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.confirm_goal_route(run_id, {"confirm": code})
        self.assertEqual(cm.exception.status_code, 409)
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.confirm_goal_route("missing", {"confirm": code})
        self.assertEqual(cm.exception.status_code, 404)
        other = self._draft()["run_id"]
        self.assertEqual(self.api.discard_goal_route(other)["run_status"], "discarded")
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.discard_goal_route(other)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(self.api.approvals()["goal_draft_count"], 0)

    def test_dashboard_cannot_add_tasks_to_a_draft(self):
        run_id = self._draft()["run_id"]
        with self.assertRaises(self.api.HTTPException) as cm:
            self.api.create_task_route({"run_id": run_id, "seat": "CFO", "title": "sneak"})
        self.assertEqual(cm.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()

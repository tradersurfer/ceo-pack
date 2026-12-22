"""v0.7 phase 2: the daily CEO brief.

Built only from the registry: what shipped, what is moving, what is stuck
or late, and what waits on the owner. The same data reaches chat
(ceo_daily_check, /daily-brief) and the dashboard (GET /brief/daily).

Fictional data only; every test uses a fresh temp DB file.
"""

import datetime as dt
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tasks as T  # noqa: E402
import tools as tools_mod  # noqa: E402


def _load(name, path, package=False):
    kw = {"submodule_search_locations": [str(ROOT)]} if package else {}
    spec = importlib.util.spec_from_file_location(name, path, **kw)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


api = _load("ceo_pack_dash_brief", ROOT / "dashboard" / "plugin_api.py")
pkg = _load("ceo_pack_brief_cmd", ROOT / "__init__.py", package=True)

TODAY = dt.date.today()
DAY = TODAY.isoformat()
LONG_AGO = (TODAY - dt.timedelta(days=3)).isoformat()


def _err_of(fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 -- the test asserts on the error
        return getattr(exc, "status_code", None), getattr(exc, "detail", None)
    return None, None


class BriefBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "brief.db")
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        T.init_db(self.db)
        api._DB_READY = False
        self.run_id = T.create_task_run("Harbor Lane Q1 push", "CEO", db_path=self.db)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self.tmp.cleanup()

    def task(self, seat, title, *walk, **kw):
        tid = T.create_task(self.run_id, seat, title, db_path=self.db, **kw)
        for status in walk:
            self.assertTrue(T.update_task_status(tid, status, db_path=self.db), status)
        return tid

    def brief(self, **kw):
        return T.daily_brief(db_path=self.db, **kw)


class TestBriefContent(BriefBase):
    def test_empty_board_is_a_quiet_day(self):
        b = self.brief()
        self.assertEqual(b["date"], DAY)
        self.assertEqual(b["source"], "registry")
        self.assertFalse(any(b["counts"].values()))
        self.assertEqual(b["top3"], [])
        text = T.render_daily_brief(b)
        self.assertIn("Nothing needs you right now.", text)
        self.assertIn("The board is empty for this day.", text)

    def test_each_section_is_read_from_the_board(self):
        late = self.task("CFO", "Reconcile the books", due_date=LONG_AGO)
        due = self.task("CMO", "Send the newsletter", due_date=DAY)
        wait = self.task("CLO", "Sign the lease", approval_required=True)
        done = self.task("COO", "Ship the wholesale order", "approved", "assigned", "running", "completed")
        run = self.task("CTO", "Fix the site", "approved", "assigned", "running")
        blk = self.task("CRO", "Call the distributor", "approved", "assigned", "running", "blocked")
        b = self.brief()
        ids = lambda key: [t["task_id"] for t in b[key]]  # noqa: E731
        self.assertEqual(ids("overdue"), [late])
        self.assertEqual(ids("due_today"), [due])
        self.assertEqual(ids("waiting_approval"), [wait])
        self.assertEqual(ids("to_verify"), [done])
        self.assertEqual(ids("shipped"), [done])
        self.assertEqual(b["shipped"][0]["shipped_as"], "completed")
        self.assertEqual(ids("running"), [run])
        self.assertEqual(ids("blocked"), [blk])     # retries left: blocked, not stuck
        self.assertEqual(b["stuck"], [])
        self.assertEqual(b["counts"]["overdue"], 1)
        # Top 3: late beats approvals beats due today; verify comes later.
        self.assertEqual([x["kind"] for x in b["top3"]], ["overdue", "approval", "due_today"])
        self.assertEqual([x["task_id"] for x in b["top3"]], [late, wait, due])

    def test_stuck_matches_the_dashboard_number(self):
        tid = self.task("CTO", "Rebuild the checkout", "approved", "assigned", "running", "failed")
        with T._connect(self.db) as conn:
            conn.execute("UPDATE tasks SET retry_count = max_retries WHERE id = ?", (tid,))
        b = self.brief()
        self.assertEqual([t["task_id"] for t in b["stuck"]], [tid])
        self.assertEqual(b["counts"]["stuck"], len(T.get_stuck_tasks(db_path=self.db)))
        self.assertEqual(b["top3"][0]["kind"], "stuck")

    def test_verified_work_counts_as_shipped_once(self):
        tid = self.task("COO", "Ship the order", "approved", "assigned", "running", "completed")
        out = T.verify_task(tid, "owner (/task-verify)", db_path=self.db)
        self.assertTrue(out["ok"], out)
        b = self.brief()
        self.assertEqual([t["task_id"] for t in b["shipped"]], [tid])
        self.assertEqual(b["shipped"][0]["status"], "verified")
        self.assertEqual(b["to_verify"], [])

    def test_decided_is_only_the_owners_type1_calls(self):
        self.task("CFO", "Ordinary job", "approved")              # automatic, not a decision
        yes = self.task("CLO", "Sign the lease", approval_required=True)
        no = self.task("CFO", "Raise prices 5%", approval_required=True)
        self.assertTrue(T.approve_task(yes, "owner (/task-approve)", db_path=self.db))
        self.assertTrue(T.update_task_status(no, "rejected", actor="owner (dashboard)", db_path=self.db))
        b = self.brief()
        self.assertEqual(sorted((d["task_id"], d["decision"]) for d in b["decided"]),
                         sorted([(yes, "approved"), (no, "rejected")]))
        self.assertIn("You decided today: 1 approved, 1 rejected.", T.render_daily_brief(b))

    def test_another_day_has_no_shipped_work_from_today(self):
        self.task("COO", "Ship the order", "approved", "assigned", "running", "completed")
        b = self.brief(day=LONG_AGO)
        self.assertEqual(b["date"], LONG_AGO)
        self.assertEqual(b["shipped"], [])
        self.assertEqual(b["decided"], [])

    def test_bad_date_is_refused(self):
        with self.assertRaises(ValueError):
            self.brief(day="next tuesday")

    def test_history_times_are_read_on_the_owners_local_day(self):
        noon_utc = dt.datetime.combine(TODAY, dt.time(12, 0), tzinfo=dt.timezone.utc)
        self.assertEqual(T._local_day(noon_utc.isoformat()), noon_utc.astimezone().date().isoformat())
        self.assertEqual(T._local_day("2026-12-01T10:00:00"), dt.datetime(
            2026, 12, 1, 10, tzinfo=dt.timezone.utc).astimezone().date().isoformat())
        self.assertIsNone(T._local_day("not a time"))
        self.assertIsNone(T._local_day(None))

    def test_seat_scope_limits_every_section(self):
        cfo = self.task("CFO", "Reconcile the books", due_date=LONG_AGO)
        self.task("CMO", "Send the newsletter", due_date=LONG_AGO)
        self.task("CLO", "Sign the lease", approval_required=True)
        b = self.brief(seats=frozenset({"CFO"}))
        self.assertEqual([t["task_id"] for t in b["overdue"]], [cfo])
        self.assertEqual(b["waiting_approval"], [])
        self.assertEqual(self.brief(seats=frozenset())["counts"]["overdue"], 0)   # bound to no seat: nothing

    def test_titles_come_back_as_stored(self):
        self.task("CFO", "Pay vendor with key sk-live-FAKEFAKEFAKEFAKEFAKE1234", due_date=LONG_AGO)
        b = self.brief()
        self.assertNotIn("sk-live-FAKE", json.dumps(b))
        self.assertNotIn("sk-live-FAKE", T.render_daily_brief(b))

    def test_seats_read_as_department_names(self):
        self.task("CFO", "Raise 100% of the cash goal", due_date=LONG_AGO)
        b = self.brief()
        self.assertEqual(b["overdue"][0]["seat"], "CFO")
        self.assertEqual(b["overdue"][0]["seat_label"], "myFinance (CFO)")
        self.assertEqual(b["top3"][0]["seat"], "CFO")
        self.assertIn('"Raise 100% of the cash goal" · myFinance (CFO)', b["top3"][0]["text"])
        self.assertIn("Raise 100% of the cash goal · myFinance (CFO)", T.render_daily_brief(b))

    def test_goal_drafts_wait_on_the_owner(self):
        out = json.loads(tools_mod.ceo_goal_draft({"goal": "Open the second store", "items": [
            {"seat": "COO", "title": "Sign the shop lease"}, {"seat": "CMO", "title": "Plan the opening"}]}))
        self.assertEqual(out["status"], "success", out)
        b = self.brief()
        self.assertEqual(b["counts"]["goal_drafts"], 1)
        self.assertEqual(b["goal_drafts"][0]["items"], 2)
        self.assertEqual(b["top3"][0]["kind"], "goal_draft")
        self.assertIsNone(b["top3"][0]["task_id"])
        self.assertIn('Check the goal draft "Open the second store" (2 tasks)', b["top3"][0]["text"])
        self.assertIn("/goal-confirm " + out["run_id"], T.render_daily_brief(b))
        self.assertEqual(self.brief(seats=frozenset({"COO"}))["goal_drafts"], [])   # a seat profile sees no drafts
        T.discard_goal(out["run_id"], db_path=self.db)
        self.assertEqual(self.brief()["counts"]["goal_drafts"], 0)

    def test_long_lists_are_capped_and_counted(self):
        for i in range(T._BRIEF_LIST_MAX + 5):
            self.task("CMO", "Post %d" % i, due_date=DAY)
        b = self.brief()
        self.assertEqual(b["counts"]["due_today"], T._BRIEF_LIST_MAX + 5)
        self.assertEqual(len(b["due_today"]), T._BRIEF_LIST_MAX)
        self.assertIn("…and", T.render_daily_brief(b))


class TestChatSurfaces(BriefBase):
    def test_daily_check_carries_the_live_brief(self):
        self.task("CFO", "Reconcile the books", due_date=LONG_AGO)
        out = json.loads(tools_mod.ceo_daily_check({"period": "daily"}))
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["brief"]["counts"]["overdue"], 1)
        self.assertEqual(out["date"], DAY)
        self.assertIn("Reconcile the books", out["brief_text"])
        self.assertIn("Never invent", out["brief_note"])
        self.assertEqual(len(out["checklist"]), 5)          # the checklist still ships

    def test_daily_check_follows_the_seat_scope(self):
        self.task("CFO", "Reconcile the books", due_date=LONG_AGO)
        self.task("CMO", "Send the newsletter", due_date=LONG_AGO)
        with mock.patch.object(T, "caller_seats", return_value=frozenset({"CMO"})):
            out = json.loads(tools_mod.ceo_daily_check({"period": "daily"}))
        self.assertEqual([t["seat"] for t in out["brief"]["overdue"]], ["CMO"])

    def test_unreadable_board_gives_no_numbers(self):
        with mock.patch.object(T, "daily_brief", side_effect=RuntimeError("locked")):
            out = json.loads(tools_mod.ceo_daily_check({"period": "eod"}))
        self.assertEqual(out["status"], "success")
        self.assertIsNone(out["brief"])
        self.assertNotIn("brief_text", out)
        self.assertIn("Don't fill them in", out["brief_note"])

    def test_owner_command_prints_the_brief_without_the_model(self):
        self.task("CLO", "Sign the lease", approval_required=True)
        text = pkg._daily_brief_command("")
        self.assertTrue(text.startswith("Daily brief for " + DAY))
        self.assertIn("Sign the lease", text)
        self.assertIn("/task-approve", text)
        self.assertIn("Usage: /daily-brief", pkg._daily_brief_command("yesterday-ish"))
        self.assertIn("Daily brief for " + LONG_AGO, pkg._daily_brief_command(LONG_AGO))

    def test_owner_command_registered(self):
        seen = {}

        class Ctx:
            def __getattr__(self, name):
                return lambda *a, **kw: None

            def register_command(self, name, fn, description="", args_hint=None):
                seen[name] = (fn, description)

        pkg.register(Ctx())
        self.assertIn("daily-brief", seen)
        self.assertIs(seen["daily-brief"][0], pkg._daily_brief_command)
        self.assertIn("no model call", seen["daily-brief"][1])


class TestDashboard(BriefBase):
    def test_route_returns_brief_and_text(self):
        self.task("CMO", "Send the newsletter", due_date=DAY)
        out = api.daily_brief()
        self.assertEqual(out["counts"]["due_today"], 1)
        self.assertIn("Send the newsletter", out["text"])
        self.assertEqual(api.daily_brief(date=LONG_AGO)["date"], LONG_AGO)

    def test_route_refuses_bad_dates(self):
        for bad in ("soon", "", "2026-13-40"):
            code, detail = _err_of(lambda: api.daily_brief(date=bad))
            self.assertEqual(code, 400, bad)
            self.assertIn("YYYY-MM-DD", detail)

    def test_route_is_get_only(self):
        src = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
        self.assertIn('@router.get("/brief/daily")', src)
        self.assertNotIn('@router.post("/brief', src)

    def test_frontends_show_today_on_the_activity_tab(self):
        for rel in ("dashboard/dist/index.js", "desktop/plugin.js"):
            js = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('brief: fetchJSON(API + "/brief/daily")', js, rel)
            self.assertIn("function renderTodayBrief()", js, rel)
            self.assertIn("renderTodayBrief(),", js, rel)
            self.assertIn("In chat: /daily-brief.", js, rel)
            self.assertIn('else setTab("approvals")', js, rel)


if __name__ == "__main__":
    unittest.main()

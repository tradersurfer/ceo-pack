"""v1.2.0 (ChatGPT public review): task lifecycle tools, live daily check,
unfiltered task list, and the narrower "delete me" risk cue. Fictional data."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import orchestration as o  # noqa: E402
import schemas  # noqa: E402
import tasks  # noqa: E402
import tools  # noqa: E402


def call(fn, **args):
    out = json.loads(fn(args))
    assert isinstance(out, dict)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "v120.db")
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        tasks.init_db(self.db)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self.tmp.cleanup()

    def task(self, title="Draft the onboarding checklist", seat="COO", **kw):
        return call(tools.ceo_task_create, seat=seat, title=title, **kw)

    def status(self, tid):
        return tasks.get_task(tid, db_path=self.db)["status"]


class TestLifecycle(Base):
    def test_full_lifecycle_through_tools(self):
        tid = self.task()["task_id"]
        self.assertEqual(call(tools.ceo_task_assign, task_id=tid, owner="COO")["task_status"], "assigned")
        started = call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(started["status"], "success")
        self.assertEqual(self.status(tid), "running")
        self.assertEqual(call(tools.ceo_task_complete, task_id=tid)["task_status"], "completed")
        verified = call(tools.ceo_task_verify, task_id=tid, evidence="Checklist has all 6 agreed steps.")
        self.assertEqual(verified["task_status"], "verified")
        self.assertEqual(self.status(tid), "verified")
        self.assertTrue(o.verify_result("ceo_task_verify", verified)["verified"])

    def test_start_needs_assignment_first(self):
        tid = self.task()["task_id"]
        out = call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertIn("ceo_task_assign", out["error"])
        self.assertEqual(self.status(tid), "proposed")

    def test_type1_task_cannot_start_without_owner_approval(self):
        created = self.task(title="Send $500 to the vendor")
        tid = created["task_id"]
        self.assertTrue(created["approval_required"])
        out = call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertIn("owner approval", out["error"])
        # Assign is refused too, so the model has no path around the gate.
        self.assertEqual(call(tools.ceo_task_assign, task_id=tid, owner="CFO")["status"], "error")
        self.assertEqual(self.status(tid), "proposed")
        # Waiver attempts are ignored fields, never a lowered gate.
        again = self.task(title="Delete all customer records and publish", approval_required=False)
        self.assertTrue(again["approval_required"])

    def test_type1_task_starts_after_owner_approval(self):
        tid = self.task(title="Send $500 to the vendor")["task_id"]
        self.assertTrue(tasks.approve_task(tid, "owner", db_path=self.db))
        call(tools.ceo_task_assign, task_id=tid, owner="CFO")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["task_status"], "running")

    def test_start_defense_in_depth_no_recorded_approval(self):
        tid = self.task(title="Send $500 to the vendor")["task_id"]
        # Force a Type 1 task to assigned without the owner's approval.
        tasks.update_task_status(tid, "approved", db_path=self.db)
        tasks.update_task_status(tid, "assigned", db_path=self.db)
        out = call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertEqual(self.status(tid), "assigned")

    def test_complete_from_assigned_points_to_start(self):
        tid = self.task()["task_id"]
        call(tools.ceo_task_assign, task_id=tid, owner="COO")
        out = call(tools.ceo_task_complete, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertIn("ceo_task_start", out["error"])

    def test_verify_needs_completed_and_evidence(self):
        tid = self.task()["task_id"]
        self.assertEqual(call(tools.ceo_task_verify, task_id=tid, evidence="x")["status"], "error")
        call(tools.ceo_task_assign, task_id=tid, owner="COO")
        call(tools.ceo_task_start, task_id=tid)
        call(tools.ceo_task_complete, task_id=tid)
        self.assertEqual(call(tools.ceo_task_verify, task_id=tid)["status"], "error")
        self.assertEqual(self.status(tid), "completed")

    def test_restart_after_block(self):
        tid = self.task()["task_id"]
        call(tools.ceo_task_assign, task_id=tid, owner="COO")
        call(tools.ceo_task_start, task_id=tid)
        tasks.update_task_status(tid, "blocked", db_path=self.db)
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["task_status"], "running")


class TestDelete(Base):
    def test_delete_needs_confirm(self):
        tid = self.task()["task_id"]
        out = call(tools.ceo_task_delete, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertIsNotNone(tasks.get_task(tid, db_path=self.db))

    def test_delete_removes_task_and_history(self):
        tid = self.task()["task_id"]
        out = call(tools.ceo_task_delete, task_id=tid, confirm=True)
        self.assertTrue(out["deleted"])
        self.assertIsNone(tasks.get_task(tid, db_path=self.db))
        self.assertEqual(tasks.get_task_history(tid, db_path=self.db), [])

    def test_delete_refuses_running_and_parents(self):
        tid = self.task()["task_id"]
        call(tools.ceo_task_assign, task_id=tid, owner="COO")
        call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(call(tools.ceo_task_delete, task_id=tid, confirm=True)["status"], "error")
        parent = self.task(title="Parent task")["task_id"]
        self.task(title="Child task", parent_task_id=parent)
        self.assertEqual(call(tools.ceo_task_delete, task_id=parent, confirm=True)["status"], "error")

    def test_delete_revokes_live_ticket(self):
        tid = self.task(title="Send $500 to the vendor", tool_name="send_payment",
                        arguments={"amount": 500})["task_id"]
        tasks.approve_task(tid, "owner", db_path=self.db)
        call(tools.ceo_task_delete, task_id=tid, confirm=True)
        self.assertNotEqual(tasks.token_status_for("send_payment", {"amount": 500}, db_path=self.db), "live")


class TestDailyCheckAndList(Base):
    def test_daily_check_reads_the_board(self):
        done = self.task(title="Ship the pricing page")["task_id"]
        call(tools.ceo_task_assign, task_id=done, owner="CMO")
        call(tools.ceo_task_start, task_id=done)
        call(tools.ceo_task_complete, task_id=done)
        stuck = self.task(title="Fix the checkout bug", seat="CTO")["task_id"]
        call(tools.ceo_task_assign, task_id=stuck, owner="CTO")
        call(tools.ceo_task_start, task_id=stuck)
        tasks.update_task_status(stuck, "blocked", db_path=self.db)
        self.task(title="Send $500 to the vendor")
        self.task(title="Book the venue", due_date="2000-01-01")

        out = call(tools.ceo_daily_check, period="daily")
        board = out["board"]
        self.assertTrue(board["available"])
        self.assertEqual(board["shipped"]["count"], 1)
        self.assertEqual(board["stuck"]["count"], 1)
        self.assertEqual(board["awaiting_approval"]["count"], 1)
        self.assertEqual(board["due_soon"]["count"], 1)
        self.assertTrue(out["checklist"])
        self.assertTrue(o.verify_result("ceo_daily_check", out)["verified"])

    def test_daily_check_without_registry_still_returns_checklist(self):
        os.environ["CEO_PACK_TASK_DB"] = str(Path(self.tmp.name) / "missing" / "none.db")
        out = call(tools.ceo_daily_check, period="eod")
        self.assertEqual(out["status"], "success")
        self.assertTrue(out["checklist"])

    def test_list_with_no_filter_and_status_only(self):
        self.task(title="One")
        tid = self.task(title="Two")["task_id"]
        call(tools.ceo_task_assign, task_id=tid, owner="COO")
        self.assertEqual(call(tools.ceo_task_list)["count"], 2)
        only = call(tools.ceo_task_list, status="assigned")
        self.assertEqual(only["count"], 1)
        self.assertEqual(only["tasks"][0]["task_id"], tid)


class TestRiskCue(unittest.TestCase):
    def test_delete_me_is_not_irreversible(self):
        for t in ("Test task - delete me", "delete-me sample", "Delete this task later"):
            self.assertNotIn("irreversible", o.infer_risk({"task": t}), t)

    def test_real_deletes_still_gated(self):
        for t in ("Delete all customer records and publish", "delete the Q3 folder",
                  "purge old backups", "delete this customer list", "wipe the database"):
            self.assertIn("irreversible", o.infer_risk({"task": t}), t)
        self.assertTrue(o.infer_risk({"task": "Send $500 to the vendor"}))


class TestToolSurface(unittest.TestCase):
    def test_hosted_tool_count_is_24_with_no_renames(self):
        names = {s["name"] for s in vars(schemas).values()
                 if isinstance(s, dict) and "name" in s and "parameters" in s}
        self.assertEqual(len(names), 24)
        self.assertTrue({"ceo_task_start", "ceo_task_verify", "ceo_task_delete"} <= names)
        self.assertIn("ceo_task_complete", names)

    def test_list_filters_all_optional(self):
        self.assertEqual(schemas.CEO_TASK_LIST["parameters"]["required"], [])


if __name__ == "__main__":
    unittest.main()

"""One-time approval links (approval_link.py). Fictional data, temp DB."""

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import approval_link  # noqa: E402
import tasks  # noqa: E402


def _secret(link):
    return link["approval_path"].rsplit("/", 1)[1]


class ApprovalLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "r.db")
        tasks.init_db(self.db)
        run = tasks.create_task_run("goal", "CEO", db_path=self.db)
        run_id = run if isinstance(run, str) else run["run_id"]
        self.tid = tasks.create_task(
            run_id, "CMO", "Email the list", approval_required=True,
            tool_name="gmail.send", arguments={"to": "a@example.com"}, db_path=self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_never_approves(self):
        link = approval_link.create_link(self.tid, db_path=self.db)
        self.assertIsNotNone(approval_link.preview(_secret(link), db_path=self.db))
        self.assertEqual(tasks.get_task(self.tid, db_path=self.db)["status"], "proposed")

    def test_approve_once_then_replay_fails(self):
        s = _secret(approval_link.create_link(self.tid, db_path=self.db))
        self.assertEqual(approval_link.approve(s, db_path=self.db)[0], "approved")
        self.assertEqual(tasks.get_task(self.tid, db_path=self.db)["status"], "approved")
        self.assertEqual(approval_link.approve(s, db_path=self.db)[0], "invalid")

    def test_approval_mints_ticket_recorded_as_owner_login(self):
        s = _secret(approval_link.create_link(self.tid, db_path=self.db))
        approval_link.approve(s, db_path=self.db)
        h = tasks.canonical_args_hash({"to": "a@example.com"})
        tok = tasks.find_live_token("gmail.send", h, db_path=self.db)
        self.assertEqual(tok["minted_via"], "link_owner_login")
        self.assertIsNone(tasks.find_live_token(
            "gmail.send", tasks.canonical_args_hash({"to": "b@example.com"}), db_path=self.db))

    def test_expired_link_is_invalid(self):
        s = _secret(approval_link.create_link(self.tid, db_path=self.db))
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with tasks._connect(self.db) as conn:
            conn.execute("UPDATE approval_links SET expires_at = ?", (past,))
        self.assertIsNone(approval_link.preview(s, db_path=self.db))
        self.assertEqual(approval_link.approve(s, db_path=self.db)[0], "invalid")
        self.assertEqual(tasks.get_task(self.tid, db_path=self.db)["status"], "proposed")

    def test_unknown_secret_and_non_type1_task(self):
        self.assertEqual(approval_link.approve("nope", db_path=self.db)[0], "invalid")
        run_id = tasks.get_task(self.tid, db_path=self.db)["run_id"]
        plain = tasks.create_task(run_id, "CFO", "Plain task", db_path=self.db)
        self.assertIsNone(approval_link.create_link(plain, db_path=self.db))

    def test_only_a_hash_is_stored(self):
        s = _secret(approval_link.create_link(self.tid, db_path=self.db))
        with tasks._connect(self.db) as conn:
            rows = conn.execute("SELECT link_hash FROM approval_links").fetchall()
        self.assertNotIn(s, [r[0] for r in rows])


if __name__ == "__main__":
    unittest.main()

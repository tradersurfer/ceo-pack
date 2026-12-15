"""Hosted app seats, playbooks, seat memory and decisions (app_extras). Temp SQLite."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app_extras as ax  # noqa: E402
import tasks  # noqa: E402


class AppExtrasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "x.db")
        tasks.init_db(self.db)
        ax.ensure_schema(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def j(self, fn, **a):
        return json.loads(fn(a, db_path=self.db))

    def test_all_eight_seats_and_nine_playbooks_load(self):
        self.assertEqual(sorted(ax.SEATS), sorted(["ceo", "cfo", "coo", "cto", "cmo", "clo", "cro", "chief-of-staff"]))
        self.assertEqual(len(ax.PLAYBOOKS), 9)
        self.assertIn("get-started", ax.PLAYBOOKS)

    def test_seat_sheet_and_aliases(self):
        r = self.j(ax.ceo_seat, seat="Finance")
        self.assertEqual(r["seat"], "cfo")
        self.assertIn("CFO", r["role_sheet"])
        self.assertEqual(self.j(ax.ceo_seat, seat="nope")["status"], "error")
        self.assertEqual(len(self.j(ax.ceo_seat)["seats"]), 8)

    def test_seat_note_saved_listed_and_removed(self):
        r = self.j(ax.ceo_seat_note, seat="cmo", note="Our brand voice is friendly and direct.")
        self.assertEqual(r["status"], "success")
        notes = self.j(ax.ceo_seat, seat="cmo")["seat_notes"]
        self.assertEqual(notes[0]["note"], "Our brand voice is friendly and direct.")
        self.assertEqual(self.j(ax.ceo_seat, seat="cfo")["seat_notes"], [])
        self.assertTrue(self.j(ax.ceo_seat_note, seat="cmo", remove_id=r["note_id"])["removed"])
        self.assertEqual(self.j(ax.ceo_seat, seat="cmo")["seat_notes"], [])

    def test_seat_note_refuses_secrets_and_long_text(self):
        for bad in ("password: hunter2hunter2", "card 4111 1111 1111 1111", "key sk-abcdefghijklmnopqrstuv"):
            self.assertEqual(self.j(ax.ceo_seat_note, seat="cfo", note=bad)["status"], "error", bad)
        self.assertEqual(self.j(ax.ceo_seat_note, seat="cfo", note="x" * (ax.NOTE_MAX + 1))["status"], "error")

    def test_playbook(self):
        r = self.j(ax.ceo_playbook, name="approvals")
        self.assertEqual(r["name"], "ceo-approvals")
        self.assertNotIn("---", r["playbook"][:5])
        self.assertEqual(len(self.j(ax.ceo_playbook)["playbooks"]), 9)

    def test_decisions_saved_and_searched(self):
        did = ax.save_decision(json.dumps({"decision": "Pick a CRM", "chosen": "HubSpot", "reason": "free tier",
                                           "options": ["HubSpot", "Pipedrive"], "needs_approval": False,
                                           "state": "recorded"}), self.db)
        self.assertTrue(did)
        self.assertIsNone(ax.save_decision("not json", self.db))
        h = self.j(ax.ceo_decision_history, search="crm")
        self.assertEqual(h["count"], 1)
        self.assertEqual(h["decisions"][0]["options"], ["HubSpot", "Pipedrive"])

    def test_hidden_and_write_sets(self):
        self.assertIn("ceo_board_plan", ax.HOSTED_HIDDEN)
        self.assertTrue(ax.WRITE_TOOLS.isdisjoint(ax.HOSTED_HIDDEN))


if __name__ == "__main__":
    unittest.main()

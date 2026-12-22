"""v0.7.0: plain department names for the seats (myFinance, myOps, ...)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import orchestration as o  # noqa: E402
import plain_talk as pt  # noqa: E402


class TestDepartmentNames(unittest.TestCase):
    def tearDown(self):
        o.set_seat_aliases({})

    def test_every_form_reaches_its_seat(self):
        cases = {
            "CEO": ["myCEO", "my ceo"],
            "CFO": ["myFinance", "my finance", "Finance", "the finance team", "finance department"],
            "COO": ["myOps", "ops", "my operations", "operations", "the ops team"],
            "CTO": ["myTech", "tech", "technology", "the tech team"],
            "CMO": ["myMarketing", "marketing", "the marketing department"],
            "CLO": ["myLegal", "legal", "the legal team"],
            "CRO": ["mySales", "sales", "myRev", "my revenue", "revenue", "the sales team"],
        }
        for seat, forms in cases.items():
            for form in forms:
                with self.subTest(form=form):
                    self.assertEqual(o.normalize_seat(form), seat)

    def test_canonical_ids_and_old_names_unchanged(self):
        for seat in o.SEATS:
            self.assertEqual(o.normalize_seat(seat), seat)
        self.assertEqual(o.normalize_seat("Hermes"), "COO")
        self.assertEqual(o.normalize_seat("COS"), "Chief of Staff")
        for junk in ("the", "my", "team", "random", "my mom", ""):
            self.assertIsNone(o.normalize_seat(junk))

    def test_display_shows_department_then_seat(self):
        self.assertEqual(o.display_seat("CFO"), "myFinance (CFO)")
        self.assertEqual(o.display_seat("CRO"), "mySales (CRO)")
        self.assertEqual(o.display_seat("Chief of Staff"), "Chief of Staff")

    def test_install_alias_still_wins(self):
        ok, err = o.set_seat_aliases({"Poseidon": "COO"})
        self.assertTrue(ok, err)
        self.assertEqual(o.display_seat("COO"), "Poseidon (COO)")
        self.assertEqual(o.normalize_seat("Poseidon"), "COO")
        self.assertEqual(o.normalize_seat("myOps"), "COO")   # department name still works

    def test_departments_cover_every_seat_but_chief_of_staff(self):
        self.assertEqual(set(o.DEPARTMENT_NAMES), set(o.SEATS) - {"Chief of Staff"})
        self.assertTrue(set(o.DEPARTMENT_ALIASES.values()) <= set(o.SEATS))


class TestToolsTakeDepartmentNames(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = os.path.join(self._tmp.name, "reg.db")
        import tasks as T
        T.init_db()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old
        self._tmp.cleanup()

    def test_create_and_list_by_department(self):
        import json
        import tools
        out = json.loads(tools.ceo_task_create({"seat": "myFinance", "title": "Budget the promo"}))
        self.assertEqual(out.get("status"), "success", out)
        listed = json.loads(tools.ceo_task_list({"seat": "the finance team"}))
        self.assertEqual(listed.get("status"), "success", listed)
        self.assertEqual(listed["count"], 1)
        self.assertEqual(json.loads(tools.ceo_task_list({"seat": "CFO"}))["count"], 1)


class TestPlainTalkDepartments(unittest.TestCase):
    def test_department_asks_reach_assign(self):
        for text in ("ask finance to pull last month's numbers", "send this to myOps",
                     "have marketing handle the newsletter", "tell the legal team about the lease",
                     "give the invoice cleanup to my finance", "ask mySales for the pipeline"):
            with self.subTest(text=text):
                self.assertIn("ceo_assign", [t for t, _ in pt.match(text)])

    def test_everyday_words_stay_quiet(self):
        for text in ("tell me a joke", "ask me anything", "send it to my mom",
                     "get the tech running", "what are the sales numbers"):
            with self.subTest(text=text):
                self.assertEqual(pt.match(text), [])


if __name__ == "__main__":
    unittest.main()

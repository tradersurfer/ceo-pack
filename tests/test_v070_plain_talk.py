"""v0.7: plain talk and voice. Ordinary words reach the right CEO Pack tool."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import plain_talk as pt  # noqa: E402


def tools(text):
    return [t for t, _ in pt.match(text)]


class TestMatches(unittest.TestCase):
    CASES = [
        ("Plan my product launch for next month", "ceo_orchestrate"),
        ("help me plan the holiday promo", "ceo_orchestrate"),
        ("Who should own our pricing change?", "ceo_route"),
        ("give the invoice cleanup to the CFO by Friday", "ceo_assign"),
        ("have the CMO handle the newsletter", "ceo_assign"),
        ("Give me today's CEO check", "ceo_daily_check"),
        ("what's stuck right now", "ceo_daily_check"),
        ("run the end of day check", "ceo_daily_check"),
        ("Log that we decided to raise prices 5% in January", "ceo_decision_log"),
        ("we agreed to drop the old plan", "ceo_decision_log"),
        ("Add a task to email our new prices to all customers on Friday", "ceo_task_create"),
        ("show me my tasks", "ceo_task_list"),
        ("what's the status of the hiring task", "ceo_status_check"),
        ("who's on my team", "ceo_roster"),
        ("which model should I use for the CFO", "ceo_choose_model"),
        ("brief me on the Q1 push", "ceo_brief"),
        ("let's close out the year", "q4_closeout_checklist"),
        ("Q3 closeout checklist please", "ceo_closeout_checklist"),
        ("close the books for this month", "ceo_closeout_checklist"),
        ("put this run on the kanban board", "ceo_board_start"),
        ("how's the CFO doing lately", "ceo_performance_check"),
        ("turn our Q1 goal into tasks for the team", "ceo_goal_draft"),
        ("break this into tasks: launch the wholesale price list by March", "ceo_goal_draft"),
        ("draft the tasks for opening the second store", "ceo_goal_draft"),
        ("give me the daily brief", "ceo_daily_check"),
        ("morning briefing please", "ceo_daily_check"),
        ("what is my brief for today", "ceo_daily_check"),
        ("what's late this week", "ceo_daily_check"),
    ]

    def test_each_phrase_reaches_its_tool(self):
        for text, tool in self.CASES:
            with self.subTest(text=text):
                self.assertIn(tool, tools(text))

    def test_ordinary_chat_adds_nothing(self):
        for text in ("hey, how are you?", "what's the weather tomorrow", "tell me a joke",
                     "thanks!", "can you fix this python error", "play some music",
                     "what time is it in Tokyo"):
            with self.subTest(text=text):
                self.assertEqual(pt.match(text), [])
                self.assertIsNone(pt.build_context(text))

    def test_at_most_two_hints(self):
        text = ("plan our launch, log that we decided on pricing, add a task, show my tasks, "
                "who's on my team, brief me")
        self.assertLessEqual(len(pt.match(text)), pt.MAX_HINTS)


class TestContext(unittest.TestCase):
    def test_note_names_the_tool_and_needs_no_command(self):
        note = pt.build_context("Who should own our pricing change?")
        self.assertIn("ceo_route", note)
        self.assertIn("don't need to type a command", note)

    def test_off_means_nothing(self):
        self.assertIsNone(pt.build_context("Plan my product launch", is_on=False))

    def test_slash_commands_are_left_to_the_command(self):
        self.assertIsNone(pt.build_context("/daily-checks"))

    def test_spoken_and_multimodal_turns(self):
        self.assertIn("ceo_daily_check", pt.build_context([{"type": "text", "text": "what's stuck today"}]))
        self.assertIn("ceo_daily_check", pt.build_context({"content": "give me today's CEO check"}))
        self.assertIsNone(pt.build_context(None))
        self.assertIsNone(pt.build_context(42))

    def test_approval_words_get_the_owner_only_reminder(self):
        note = pt.build_context("approve the task to email all customers, add a task for it")
        self.assertIn("approves nothing", note)
        self.assertIn("/task-approve", note)
        self.assertNotIn("approves nothing", pt.build_context("add a task for the newsletter"))

    def test_note_never_offers_an_approval_tool(self):
        for text, _ in TestMatches.CASES:
            note = pt.build_context(text) or ""
            self.assertNotRegex(note, r"`ceo_[a-z_]*approve")

    def test_long_paste_is_only_scanned_at_the_start(self):
        self.assertEqual(pt.match("x " * 5000 + "plan our launch"), [])


class TestWiring(unittest.TestCase):
    def test_hook_registered_and_declared(self):
        src = (ROOT / "__init__.py").read_text()
        self.assertIn('ctx.register_hook("pre_llm_call", _on_pre_llm_call)', src)
        manifest = (ROOT / "plugin.yaml").read_text()
        self.assertIn("  - pre_llm_call\n", manifest)

    def test_every_skill_has_a_use_when_description(self):
        src = (ROOT / "__init__.py").read_text()
        self.assertIn("description=description", src)
        import re
        names = re.search(r"_SKILLS = \[(.*?)\]", src, re.S).group(1)
        for name in re.findall(r'"([a-z0-9-]+)"', names):
            with self.subTest(skill=name):
                self.assertRegex(src, r'"%s": "Use when ' % re.escape(name))


if __name__ == "__main__":
    unittest.main()

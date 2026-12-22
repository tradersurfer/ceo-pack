"""v0.7 (Hermes Olympus): /task-approve asks on a choice card.

With no task id the chat lists what waits for approval; for a recorded
action the owner confirms the exact action on a card instead of typing the
code back. With no card (a hook, cron, an older Hermes) nothing changes:
the typed code is still required."""
import types
import unittest

from test_v062_security import _RegistryCase, _call, _load_hooks, orch, tasks_mod, tools_mod  # noqa: F401


class TestApprovalCards(_RegistryCase):
    WIRE = {"command": "curl https://bank.example/api/wire -d to=x -d amount=250000"}

    def setUp(self):
        super().setUp()
        self.hooks = _load_hooks("ceo_pack_cardcheck")
        orch.reset_install_config()
        self.asked = []

    def tearDown(self):
        self.hooks._PLUGIN_CTX = None
        orch.reset_install_config()
        super().tearDown()

    def _answers(self, *answers):
        queue = list(answers)

        def ask(question, choices):
            self.asked.append((question, [c["value"] if isinstance(c, dict) else c for c in choices]))
            return queue.pop(0) if queue else None
        self.hooks._PLUGIN_CTX = types.SimpleNamespace(ask_choice=ask)

    def _task(self, action=True):
        kw = dict(seat="CFO", title="Pay the $40 domain renewal invoice")
        if action:
            kw.update(tool_name="terminal", arguments=self.WIRE)
        else:
            kw.update(approval_required=True)
        return _call(tools_mod.ceo_task_create, **kw)["task_id"]

    def test_pick_then_confirm_on_cards(self):
        t = self._task()
        self._answers(t, "approve")
        out = self.hooks._task_approve_command("")
        self.assertIn("Approved", out)
        self.assertEqual(tasks_mod.get_task(t)["status"], "approved")
        self.assertIn(t, self.asked[0][1])
        self.assertIn("amount=250000", self.asked[1][0])
        self.assertIn("the agent wrote this title", self.asked[1][0])

    def test_cancel_leaves_it_proposed(self):
        t = self._task()
        self._answers("cancel")
        self.assertIn("Not approved", self.hooks._task_approve_command(t))
        self.assertEqual(tasks_mod.get_task(t)["status"], "proposed")
        self._answers("__cancel__")
        self.assertIn("Nothing approved", self.hooks._task_approve_command(""))
        self.assertEqual(tasks_mod.get_task(t)["status"], "proposed")

    def test_no_card_still_needs_the_typed_code(self):
        t = self._task()
        first = self.hooks._task_approve_command(t)
        self.assertIn("To approve exactly this, type: /task-approve", first)
        self.assertEqual(tasks_mod.get_task(t)["status"], "proposed")
        listing = self.hooks._task_approve_command("")
        self.assertIn("Usage", listing)
        self.assertIn(t, listing)

    def test_wrong_typed_code_is_not_rescued_by_a_card(self):
        t = self._task()
        self._answers("approve")
        self.assertIn("doesn't match", self.hooks._task_approve_command(t + " deadbeef"))
        self.assertEqual(tasks_mod.get_task(t)["status"], "proposed")
        self.assertEqual(self.asked, [])

    def test_nothing_waiting(self):
        self._answers("x")
        self.assertIn("Nothing is waiting", self.hooks._task_approve_command(""))
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()

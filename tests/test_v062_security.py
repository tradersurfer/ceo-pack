"""Security review regressions (v0.6.2).

Each test pins one finding from the adversarial review (GitHub issues
#14-#34) so the fix cannot silently regress. Real SQLite registry in a
temp dir, real gate / tools / tasks modules, no mocks of the code under
test. Fictional data only.
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tasks as tasks_mod  # noqa: E402


class _RegistryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "reg.db")
        self._old_env = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        tasks_mod.init_db()

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old_env
        self._tmp.cleanup()

    def _task(self, title="t", **kw):
        run = tasks_mod.create_task_run("goal", "CFO")
        return tasks_mod.create_task(run, "CFO", title, **kw)

    @staticmethod
    def _race(fn, args_a, args_b):
        out, bar = [], threading.Barrier(2)

        def go(a):
            bar.wait()
            out.append(fn(*a))
        th = [threading.Thread(target=go, args=(a,)) for a in (args_a, args_b)]
        for t in th:
            t.start()
        for t in th:
            t.join()
        return out


class TestAtomicTransitions(_RegistryCase):
    """#20: read-decide-write must happen in one IMMEDIATE transaction."""

    def test_concurrent_assign_never_double_assigns(self):
        for i in range(25):
            t = self._task("a%d" % i)
            res = self._race(lambda o: tasks_mod.try_assign_task(t, o)[0], ("alice",), ("bob",))
            self.assertEqual(res.count("assigned"), 1, res)
            self.assertEqual(res.count("conflict"), 1, res)

    def test_concurrent_terminal_transitions_only_one_wins(self):
        for i in range(25):
            t = self._task("r%d" % i)
            tasks_mod.move_to_assigned(t)
            tasks_mod.update_task_status(t, "running")
            res = self._race(lambda s: tasks_mod.update_task_status(t, s), ("completed",), ("failed",))
            self.assertEqual(sorted(res), [False, True])
            moves = [h for h in tasks_mod.get_task_history(t) if h["from_status"] == "running"]
            self.assertEqual(len(moves), 1, moves)

    def test_update_returns_false_when_nothing_moved(self):
        t = self._task()
        self.assertFalse(tasks_mod.update_task_status(t, "running"))  # illegal skip
        self.assertFalse(tasks_mod.update_task_status("no-such-task", "approved"))


class TestTicketsEndWithTheTask(_RegistryCase):
    """#19: a ticket stops authorizing once its task leaves the executable states."""

    ARGS = {"command": "echo fictional"}

    def _approved_task(self):
        t = self._task("Wire fictional funds", approval_required=True,
                       tool_name="terminal", arguments=self.ARGS)
        self.assertTrue(tasks_mod.approve_task(t, "owner", minted_via="slash"))
        return t

    def _live(self):
        return tasks_mod.find_live_token("terminal", tasks_mod.canonical_args_hash(self.ARGS))

    def test_ticket_live_while_approved_assigned_running(self):
        t = self._approved_task()
        self.assertIsNotNone(self._live())
        tasks_mod.move_to_assigned(t)
        self.assertIsNotNone(self._live())
        tasks_mod.update_task_status(t, "running")
        self.assertIsNotNone(self._live())

    def test_failed_and_completed_revoke_the_ticket(self):
        for end in ("failed", "completed"):
            t = self._approved_task()
            tasks_mod.move_to_assigned(t)
            tasks_mod.update_task_status(t, "running")
            tasks_mod.update_task_status(t, end)
            self.assertIsNone(self._live(), end)

    def test_ticket_of_a_task_moved_out_of_band_does_not_match(self):
        import sqlite3
        t = self._approved_task()
        with sqlite3.connect(self.db) as c:   # status changed without the revoke path
            c.execute("UPDATE tasks SET status='verified' WHERE id=?", (t,))
        self.assertIsNone(self._live())


if __name__ == "__main__":
    unittest.main()

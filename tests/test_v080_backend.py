"""v0.8.0 backend: work that used to vanish, and the business review.

- a failed task shows as stuck, retries are counted, times are kept;
- a run's status follows its tasks;
- work done in chat can be started and blocked, and keeps its order;
- an agent that crashes on Hermes Kanban doesn't leave its task "running";
- decisions are saved, found again, and answered only by the owner;
- the daily brief shows work that sits still, and full counts;
- the business review counts from history and says why;
- a damaged registry is an answer, not a crash.

TestRealHermes runs the crash and archive flows on a real Hermes checkout
(set HERMES_AGENT_SRC).
"""

import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import business_review as BR  # noqa: E402
import decision_log as D  # noqa: E402
import kanban_bridge as kb  # noqa: E402
import tasks as T  # noqa: E402
import tools  # noqa: E402

NOW = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)


def _load(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def call(handler, **args):
    return json.loads(handler(args))


class _Reg(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        old = {k: os.environ.get(k) for k in ("CEO_PACK_TASK_DB", "HERMES_HOME")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        os.environ["HERMES_HOME"] = self._tmp.name
        os.environ["CEO_PACK_TASK_DB"] = os.path.join(self._tmp.name, "t.db")
        T.init_db()

    def task(self, seat="CFO", title="Job", *walk, run=None, **kw):
        tid = T.create_task(run, seat, title, new_run_goal=None if run else title, **kw)
        for status in walk:
            if status == "assigned":
                self.assertTrue(T.move_to_assigned(tid))
            else:
                self.assertTrue(T.update_task_status(tid, status), status)
        return tid

    def history(self, tid, *moves, due=None, now=NOW, **cols):
        """Give a task a past: moves are (days ago, status)."""
        with T._connect() as conn:
            conn.execute("DELETE FROM task_history WHERE task_id = ?", (tid,))
            for ago, status in moves:
                conn.execute("INSERT INTO task_history (task_id, to_status, actor, note, at) VALUES (?, ?, 'x', '', ?)",
                             (tid, status, (now - timedelta(days=ago)).isoformat()))
            first, last = now - timedelta(days=moves[0][0]), now - timedelta(days=moves[-1][0])
            cols = dict({"status": moves[-1][1], "created_at": first.isoformat(), "updated_at": last.isoformat(),
                         "due_date": due}, **cols)
            conn.execute("UPDATE tasks SET %s WHERE id = ?" % ", ".join(k + " = ?" for k in cols), (*cols.values(), tid))
        return tid


class TestNothingVanishes(_Reg):
    def test_a_failed_task_is_stuck_and_leads_the_brief(self):
        tid = self.task("CFO", "File the sales tax return", "assigned", "running", "failed")
        self.assertEqual([t["id"] for t in T.get_stuck_tasks()], [tid])
        brief = T.daily_brief()
        self.assertEqual((brief["counts"]["stuck"], brief["top3"][0]["task_id"]), (1, tid))
        self.assertNotIn("Nothing needs you", T.render_daily_brief(brief))

    def test_a_failure_hermes_will_retry_is_not_stuck(self):
        tid = self.task("CFO", "Job", "assigned", "running", "failed")
        T.link_kanban("t_1", ceo_task_id=tid)
        self.assertEqual(T.get_stuck_tasks(), [])
        T.set_kanban_status("t_1", "blocked")       # Hermes gave up
        self.assertEqual([t["id"] for t in T.get_stuck_tasks()], [tid])

    def test_blocked_once_is_blocked_not_stuck(self):
        self.task("CFO", "Job", "assigned", "running", "blocked")
        counts = T.daily_brief()["counts"]
        self.assertEqual((counts["blocked"], counts["stuck"]), (1, 0))

    def test_retries_are_counted_and_times_kept(self):
        tid = self.task("CFO", "Job", "assigned", "running")
        began = T.get_task(tid)["started_at"]
        time.sleep(0.002)
        for status in ("blocked", "running", "failed"):
            T.update_task_status(tid, status)
        self.assertIsNotNone(T.get_task(tid)["completed_at"])
        T.update_task_status(tid, "running")
        now = T.get_task(tid)
        self.assertEqual((now["started_at"], now["completed_at"], now["retry_count"]), (began, None, 1))

    def test_quiet_work_shows_and_waiting_work_does_not(self):
        old = datetime.now(timezone.utc) - timedelta(days=9)
        still = self.history(self.task("CMO", "Write the ad"), (12, "proposed"), (9, "assigned"), now=old + timedelta(days=9))
        first = self.history(self.task("CFO", "Budget"), (12, "proposed"), (9, "assigned"), now=old + timedelta(days=9))
        after = self.history(self.task("CFO", "After the budget"), (12, "proposed"), (9, "assigned"), now=old + timedelta(days=9))
        T.add_task_dependency(after, first)
        self.history(self.task("CRO", "Price change", approval_required=True), (9, "proposed"), now=old + timedelta(days=9))
        T.record_chat_turn("CEO", "s1", "hello")
        with T._connect() as conn:
            conn.execute("UPDATE tasks SET updated_at = ? WHERE task_key LIKE 'chat:%'", (old.isoformat(),))
        brief = T.daily_brief()
        self.assertEqual({t["task_id"]: t["idle_days"] for t in brief["quiet"]}, {still: 9, first: 9})
        self.assertIn("Sitting still (2):", T.render_daily_brief(brief))

    def test_long_lists_keep_their_real_count(self):
        for i in range(30):
            self.task("CFO", "Job %d" % i, "assigned", "running", "completed")
        text = T.render_daily_brief(T.daily_brief())
        self.assertIn("Done, waiting for you to verify (30):", text)
        self.assertIn("…and 20 more", text)

    def test_a_past_day_says_what_is_history(self):
        self.task("CFO", "Job", "assigned", "running")
        text = T.render_daily_brief(T.daily_brief("2026-01-05"))
        self.assertIn("Everything else is how the board stands now.", text)
        self.assertNotIn("how the board stands now", T.render_daily_brief(T.daily_brief()))

    def test_seat_last_activity_matches_the_history(self):
        for seat in ("CFO", "CMO", "CTO"):
            for i in range(3):
                self.task(seat, "J%d" % i, "assigned", "running")
        with T._connect() as conn:
            want = {r[0]: r[1] for r in conn.execute(
                "SELECT t.seat, MAX(MAX(t.updated_at), MAX(h.at)) FROM tasks t JOIN task_history h ON h.task_id = t.id GROUP BY t.id "
                "ORDER BY 2")}
        self.assertEqual(T.get_seat_last_activity(), want)


class TestRuns(_Reg):
    def status(self, run):
        return call(tools.ceo_run_status, run_id=run)

    def test_status_follows_the_tasks(self):
        run = T.create_task_run("Launch", "CEO")
        self.assertEqual(self.status(run)["run_status"], "planned")
        a, b = self.task("CFO", "A", run=run), self.task("CMO", "B", run=run)
        self.assertEqual(self.status(run)["run_status"], "planned")
        for tid in (a, b):
            T.move_to_assigned(tid)
        T.update_task_status(a, "running")
        self.assertEqual(self.status(run)["run_status"], "running")
        T.update_task_status(a, "blocked")
        self.assertEqual(self.status(run)["run_status"], "blocked")
        T.update_task_status(a, "running")
        T.complete_task(a)
        out = self.status(run)
        self.assertEqual((out["run_status"], out["percent_done"], out["completed_at"]), ("running", 50, None))
        T.update_task_status(b, "running")
        T.complete_task(b)
        out = self.status(run)
        self.assertEqual((out["run_status"], out["percent_done"]), ("completed", 100))
        self.assertEqual(out["completed_at"], T.get_task(b)["completed_at"])

    def test_rejected_work_does_not_hold_a_run_open(self):
        run = T.create_task_run("Launch", "CEO")
        a, b = self.task("CFO", "A", run=run), self.task("CMO", "B", run=run)
        T.update_task_status(b, "rejected")
        for step in ("approved", "assigned", "running", "completed"):
            T.update_task_status(a, step)
        self.assertEqual(self.status(run)["run_status"], "completed")
        self.assertEqual(T.run_progress({"status": "planned"}, ["rejected"])["status"], "closed")
        self.assertEqual(T.run_progress({"status": "draft"}, [])["status"], "draft")


class TestWorkInChat(_Reg):
    def test_start_block_start_complete(self):
        tid = self.task("CFO", "Budget", "assigned")
        self.assertIn("ceo_task_start", call(tools.ceo_task_complete, task_id=tid)["error"])
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["task_status"], "running")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["note"], "Already running; nothing changed.")
        self.assertEqual(call(tools.ceo_task_block, task_id=tid)["status"], "error")     # a reason is required
        self.assertEqual(call(tools.ceo_task_block, task_id=tid, reason="Needs the bank file")["task_status"], "blocked")
        self.assertEqual(T.get_task_history(tid)[-1]["note"], "Needs the bank file")
        call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(call(tools.ceo_task_complete, task_id=tid)["task_status"], "completed")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["status"], "error")

    def test_type_1_never_starts_without_the_owner(self):
        tid = T.create_task(None, "CRO", "Change prices", new_run_goal="x", approval_required=True)
        self.assertIn("owner approv", call(tools.ceo_task_start, task_id=tid)["error"])
        with T._connect() as conn:      # even a status that says assigned isn't an approval
            conn.execute("UPDATE tasks SET status = 'assigned' WHERE id = ?", (tid,))
        self.assertIn("owner approv", call(tools.ceo_task_start, task_id=tid)["error"])
        self.assertEqual(T.get_task(tid)["status"], "assigned")

    def test_order_is_kept_in_chat(self):
        first = call(tools.ceo_task_create, seat="CFO", title="Budget")
        second = call(tools.ceo_task_create, seat="CMO", title="Spend it", run_id=first["run_id"], depends_on=[first["task_id"]])
        self.assertEqual(second["depends_on"], [first["task_id"]])
        T.move_to_assigned(second["task_id"])
        self.assertIn('"Budget"', call(tools.ceo_task_start, task_id=second["task_id"])["error"])
        for step in ("approved", "assigned", "running", "completed"):
            T.update_task_status(first["task_id"], step)
        self.assertEqual(call(tools.ceo_task_start, task_id=second["task_id"])["task_status"], "running")

    def test_a_bad_dependency_creates_nothing(self):
        for deps in (["nope"], "nope", [1], [""]):
            self.assertEqual(call(tools.ceo_task_create, seat="CFO", title="x", depends_on=deps)["status"], "error", deps)
        with self.assertRaises(ValueError):
            T.create_task(None, "CFO", "x", new_run_goal="g", depends_on=["nope"])
        self.assertEqual((T.count_tasks(), T.get_run_count()), (0, 0))

    def test_no_loops(self):
        a, b, c = (self.task("CFO", n) for n in "abc")
        self.assertTrue(T.add_task_dependency(b, a))
        self.assertTrue(T.add_task_dependency(c, b))
        for x, y in ((a, a), (a, b), (a, c)):
            self.assertFalse(T.add_task_dependency(x, y))
        self.assertEqual(T.get_task_dependencies(a), [])

    def test_a_task_on_the_board_is_not_also_done_in_chat(self):
        tid = self.task("CFO", "Budget", "assigned")
        T.link_kanban("t_9", ceo_task_id=tid)
        self.assertIn("card t_9", call(tools.ceo_task_start, task_id=tid)["error"])
        T.set_kanban_status("t_9", "archived")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["task_status"], "running")

    def test_every_list_filter_counts(self):
        run = T.create_task_run("g", "CEO")
        a, b = self.task("CFO", "A", "assigned", run=run), self.task("CMO", "B", run=run)
        self.task("CFO", "Other")
        ids = lambda **kw: [t["task_id"] for t in call(tools.ceo_task_list, **kw)["tasks"]]  # noqa: E731
        self.assertEqual(ids(run_id=run), [a, b])
        self.assertEqual(ids(run_id=run, seat="myFinance"), [a])
        self.assertEqual(ids(run_id=run, seat="CFO", status="proposed"), [])
        cut = call(tools.ceo_task_list, limit=1)
        self.assertEqual((cut["count"], cut["total"]), (1, 3))

    def test_a_caller_cannot_write_what_the_host_records(self):
        out = call(tools.ceo_task_create, seat="CFO", title="x", metadata={
            "note": "mine", "source": "gate", "execution": {"cost_usd": 0.01, "cost_status": "ok"}})
        task = T.get_task(out["task_id"])
        self.assertEqual(task["metadata"], {"note": "mine"})
        self.assertEqual(T.get_execution(out["task_id"]), {})


class TestBadRegistry(_Reg):
    def test_every_task_tool_answers(self):
        bad = os.path.join(self._tmp.name, "bad.db")
        Path(bad).write_bytes(b"not a database " * 200)
        os.environ["CEO_PACK_TASK_DB"] = bad
        with self.assertLogs(level="ERROR"):
            for handler, args in (
                    (tools.ceo_task_create, {"seat": "CFO", "title": "x"}), (tools.ceo_task_status, {"task_id": "x"}),
                    (tools.ceo_task_list, {}), (tools.ceo_task_assign, {"task_id": "x", "owner": "o"}),
                    (tools.ceo_task_start, {"task_id": "x"}), (tools.ceo_task_block, {"task_id": "x", "reason": "r"}),
                    (tools.ceo_task_complete, {"task_id": "x"}), (tools.ceo_run_create, {"goal": "g"}),
                    (tools.ceo_run_status, {"run_id": "x"}), (tools.ceo_board_plan, {"run_id": "x"}),
                    (tools.ceo_board_start, {"run_id": "x"}), (tools.ceo_decisions, {}), (tools.ceo_business_review, {}),
                    (tools.ceo_goal_draft, {"goal": "g", "items": [{"seat": "CFO", "title": "x"}]})):
                raw = handler(args)
                self.assertEqual(json.loads(raw)["status"], "error", handler.__name__)
                self.assertNotIn(bad, raw)
            out = call(tools.ceo_decision_log, decision="d", chosen="c", needs_approval=False)
        self.assertIs(out["saved"], False)          # said plainly, never "recorded" and lost
        self.assertIn("Not saved", out["saved_note"])

    def test_bad_types(self):
        self.assertEqual(call(tools.ceo_run_create, goal="g", model_key={"a": 1})["status"], "error")
        self.assertEqual(call(tools.ceo_business_review, days="7")["status"], "error")
        self.assertEqual(call(tools.ceo_business_review, days=0)["status"], "error")
        self.assertEqual(call(tools.ceo_decisions, limit=0)["status"], "error")


class TestDecisions(_Reg):
    def log(self, **kw):
        return call(tools.ceo_decision_log, **dict({"decision": "Meeting day", "chosen": "Mondays"}, **kw))

    def test_saved_once_and_found(self):
        a = self.log(needs_approval=False, reason="Quiet mornings", options=["Mondays", "Fridays"])
        self.assertEqual((a["saved"], a["state"]), (True, "recorded"))
        self.assertEqual(self.log(needs_approval=False, reason="Quiet mornings", options=["Mondays", "Fridays"])["decision_id"],
                         a["decision_id"])
        self.log(needs_approval=False, chosen="Tuesdays")
        self.assertEqual(call(tools.ceo_decisions)["count"], 2)
        found = call(tools.ceo_decisions, search="quiet mondays")["decisions"]
        self.assertEqual([d["decision_id"] for d in found], [a["decision_id"]])
        self.assertEqual(call(tools.ceo_decisions, search="100%")["count"], 0)      # % is a character, not a wildcard

    def test_only_the_owner_answers_and_it_approves_nothing(self):
        pkg = _load("ceo_pack_v080", ROOT / "__init__.py")
        out = self.log(decision="Raise prices 5%", chosen="Yes, January 1", needs_approval=False)
        self.assertEqual(out["state"], "awaiting_owner_approval")        # risky wording can't be waived
        code = out["decision_id"][:8]
        self.assertIn(code, pkg._decide_command(""))
        shown = pkg._decide_command(code)
        self.assertIn("Raise prices 5%", shown)
        self.assertEqual(D.get(code)["state"], D.AWAITING)               # looking isn't answering
        self.assertIn("Recorded your yes", pkg._decide_command(code + " yes"))
        row = D.get(code)
        self.assertEqual((row["state"], row["answered_by"]), (D.CONFIRMED, "owner (/decide)"))
        self.assertIn("isn't waiting", pkg._decide_command(code + " no"))
        with T._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM approval_tokens").fetchone()[0], 0)
        for name in ("ceo_decide", "ceo_decision_confirm"):
            self.assertFalse(hasattr(tools, name))

    def test_secrets_and_seats(self):
        D.record("Use key sk-" + "a1B2" * 12, "yes", seat="CFO", needs_owner=False)
        self.assertNotIn("a1B2a1B2", json.dumps(D.find()))
        D.record("Ad budget", "Small", seat="CMO", needs_owner=False)
        self.assertEqual([d["seat"] for d in D.find(seats=frozenset({"CMO"}))], ["CMO"])
        self.assertEqual(D.find(seats=frozenset()), [])

    def test_the_brief_brings_them_back(self):
        self.log(decision="New bank", chosen="Local one", review_on="2999-01-01")
        D.record("Rent", "Stay one year", seat="CEO", needs_owner=False, review_on=date.today().isoformat())
        brief = T.daily_brief()
        self.assertEqual((brief["counts"]["decisions_waiting"], brief["counts"]["decisions_to_revisit"]), (1, 1))
        text = T.render_daily_brief(brief)
        self.assertIn("New bank: Local one · /decide ", text)
        self.assertIn("Rent: Stay one year (set for ", text)


class FakeBoard:
    """Hermes' kanban_show / kanban_create for cards this test sets up."""

    def __init__(self, **cards):
        self.cards, self.made = dict(cards), []

    def __call__(self, args):
        cid = "n_%d" % (len(self.made) + 1)
        self.made.append(args)
        self.cards[cid] = "ready"
        return json.dumps({"ok": True, "task_id": cid, "status": "ready"})

    def tool(self, name, args):
        status = self.cards.get(args.get("task_id"))
        if name != "kanban_show" or status is None:
            return {"error": "not found"}
        return {"task": {"id": args["task_id"], "status": status}, "parents": [], "runs": [{"summary": "Cap set."}]}


class TestCardsComeBack(_Reg):
    def linked(self, *walk, card="t_1"):
        tid = self.task("CFO", "Budget", *walk)
        T.link_kanban(card, ceo_task_id=tid, run_id=T.get_task(tid)["run_id"])
        return tid, T.get_task(tid)["run_id"]

    def test_missed_hooks_are_put_right(self):
        for card_says, task_is, link_is in (("done", "completed", "done"), ("blocked", "blocked", "blocked"),
                                            ("running", "running", "running"), ("ready", "assigned", "created")):
            with self.subTest(card=card_says):
                tid, run = self.linked("assigned", card="c_" + card_says)
                out = kb.sync_run(run, FakeBoard(**{"c_" + card_says: card_says}))
                self.assertEqual((T.get_task(tid)["status"], T.get_kanban_link("c_" + card_says)["status"]), (task_is, link_is))
                self.assertEqual(out["moved"], [] if card_says == "ready" else [tid])
                self.assertEqual(kb.sync_run(run, FakeBoard(**{"c_" + card_says: card_says}))["moved"], [])

    def test_a_card_hermes_cannot_show_changes_nothing(self):
        tid, run = self.linked("assigned", "running")
        self.assertEqual(kb.sync_run(run, FakeBoard())["unreadable"], ["t_1"])
        self.assertEqual(kb.sync_run(run, FakeBoard(t_1="a new column"))["moved"], [])
        self.assertEqual(T.get_task(tid)["status"], "running")
        self.assertIsNone(kb.sync_run(run))          # no Hermes here

    def test_done_never_becomes_verified_and_verified_never_moves(self):
        tid, run = self.linked("assigned", "running", "completed", "verified")
        kb.sync_run(run, FakeBoard(t_1="ready"))
        self.assertEqual(T.get_task(tid)["status"], "verified")

    def test_an_unapproved_type_1_never_moves(self):
        tid = T.create_task(None, "CRO", "Prices", new_run_goal="g", approval_required=True)
        run = T.get_task(tid)["run_id"]
        T.link_kanban("t_1", ceo_task_id=tid, run_id=run)
        for status in ("running", "blocked", "done", "ready", "archived"):
            kb.sync_run(run, FakeBoard(t_1=status))
        self.assertEqual(T.get_task(tid)["status"], "proposed")

    def test_a_crashed_agent_with_a_retry_coming(self):
        tid, run = self.linked("assigned")
        kb.on_kanban_task_claimed("t_1")
        kb.on_kanban_worker_exited("t_1", exit_kind="signaled", retry_status="ready")
        self.assertEqual((T.get_task(tid)["status"], T.get_kanban_link("t_1")["status"]), ("failed", "created"))
        self.assertIn("was shut down", T.get_task_history(tid)[-1]["note"])
        self.assertEqual(T.get_stuck_tasks(), [])
        kb.on_kanban_task_claimed("t_1")
        kb.on_kanban_task_completed("t_1", summary="Cap set.")
        done = T.get_task(tid)
        self.assertEqual((done["status"], done["retry_count"]), ("completed", 1))

    def test_an_archived_card_frees_the_task(self):
        run = T.create_task_run("Promo", "CEO")
        tid = self.task("CFO", "Budget", "assigned", run=run)
        kb.confirm_cards(run, kb.confirm_view(run)["code"], "owner (test)")
        board = FakeBoard()
        first = kb.start_on_board(run, dispatch=board)["created"][0]["card_id"]
        board.cards[first] = "archived"
        again = kb.start_on_board(run, dispatch=board)
        self.assertEqual([c["for_task"] for c in again["created"]], [tid], again["said"])
        self.assertNotEqual(again["created"][0]["card_id"], first)

    def test_hooks_never_raise(self):
        for hook in (kb.on_kanban_worker_exited, kb.on_kanban_worker_stale_claim):
            for args in ((), (None,), ("not ours",), (object(),)):
                self.assertIsNone(hook(*args))
        os.environ["CEO_PACK_TASK_DB"] = self._tmp.name          # a folder, not a file
        self.assertIsNone(kb.on_kanban_worker_exited("t_1", exit_kind="signaled"))
        self.assertIsNone(kb.refresh())


class TestBusinessReview(_Reg):
    def done(self, seat, title, started, finished, due=None, **cols):
        return self.history(self.task(seat, title), (started, "proposed"), (started, "assigned"), (started - 0.5, "running"),
                            (finished, "completed"), due=due, completed_at=(NOW - timedelta(days=finished)).isoformat(), **cols)

    def day(self, ago):
        return (NOW - timedelta(days=ago)).astimezone().date().isoformat()

    def kinds(self, r):
        return [f["kind"] for f in r["findings"]]

    def test_empty_and_small_boards_claim_nothing(self):
        r = BR.review(30, now=NOW)
        self.assertTrue(r["empty"])
        self.assertIn("nothing to review", BR.render(r))
        self.done("CFO", "One", 3, 1)
        r = BR.review(30, now=NOW)
        self.assertEqual((r["now_period"]["delivered"], r["now_period"]["few"], r["compare"]), (1, True, False))
        self.assertEqual(r["findings"], [])
        self.assertIn("Only 1 task finished", BR.render(r))
        self.assertNotIn("days before", BR.render(r))

    def test_numbers_come_from_history(self):
        self.done("CFO", "On time", 10, 6, due=self.day(6))
        self.done("CFO", "Late", 10, 4, due=self.day(5))
        self.done("CMO", "No date", 8, 2)
        self.done("CMO", "Before", 50, 40)
        r = BR.review(30, now=NOW)
        n = r["now_period"]
        self.assertEqual((n["delivered"], n["with_due_date"], n["on_time"], n["on_time_percent"], n["typical_days"]),
                         (3, 2, 1, 50, 6.0))
        self.assertEqual(r["before"]["delivered"], 1)
        seats = {s["seat"]: s for s in r["seats"]}
        self.assertEqual((seats["CFO"]["delivered"], seats["CMO"]["delivered"]), (2, 1))

    def test_time_is_counted_inside_the_window_only(self):
        self.history(self.task("CFO", "Long"), (100, "proposed"), (90, "assigned"), (80, "running"), (3, "blocked"))
        spent = {x["stage"]: x["days"] for x in BR.review(10, now=NOW)["where_time_went"]}
        self.assertEqual(spent, {"working": 7.0, "blocked": 3.0})

    def test_a_note_or_a_retry_is_not_a_second_delivery(self):
        tid = self.done("CFO", "Job", 5, 2)
        with T._connect() as conn:
            for ago, status in ((1.5, "completed"), (1, "verified")):
                conn.execute("INSERT INTO task_history (task_id, to_status, actor, at) VALUES (?, ?, 'x', ?)",
                             (tid, status, (NOW - timedelta(days=ago)).isoformat()))
        self.assertEqual(BR.review(30, now=NOW)["now_period"]["delivered"], 1)

    def test_risks_are_ranked_with_reasons(self):
        late = self.history(self.task("CFO", "Late one"), (20, "proposed"), (19, "assigned"), due=self.day(2))
        due = self.history(self.task("CMO", "Not started"), (5, "proposed"), (4, "assigned"), due=self.day(-2))
        yes = self.history(self.task("CRO", "Prices", approval_required=True), (4, "proposed"), due=self.day(-1))
        dead = self.history(self.task("COO", "Rejected first"), (9, "proposed"), (8, "rejected"))
        orphan = self.history(self.task("COO", "Comes after"), (9, "proposed"), (8, "assigned"))
        T.add_task_dependency(orphan, dead)
        self.history(self.task("CTO", "Plenty of time"), (1, "proposed"), (1, "assigned"), due=self.day(-60))
        r = BR.review(30, now=NOW)
        self.assertEqual([t["task_id"] for t in r["at_risk"]], [late, orphan, yes, due])
        why = {t["task_id"]: t["why"] for t in r["at_risk"]}
        self.assertEqual(why[late], "2 days late")
        self.assertIn('"Rejected first", which was rejected', why[orphan])
        self.assertIn("waiting for your approval", why[yes])
        self.assertEqual(self.kinds(r)[:3], ["late", "at_risk", "owner"])
        self.assertEqual(r["findings"][0]["task_ids"], [late])

    def test_one_waiting_task_is_said_once(self):
        tid = self.history(self.task("CRO", "Prices", approval_required=True), (4, "proposed"), due=self.day(-1))
        r = BR.review(30, now=NOW)
        self.assertEqual([(f["kind"], f["task_ids"]) for f in r["findings"]], [("at_risk", [tid])])
        self.history(self.task("CRO", "Terms", approval_required=True), (3, "proposed"))
        self.assertEqual(self.kinds(BR.review(30, now=NOW)), ["at_risk", "owner"])

    def test_a_seat_pace_warns_early_only_with_enough_cases(self):
        slow = self.history(self.task("CTO", "New page"), (1, "proposed"), (1, "assigned"), due=self.day(-6))
        for i in range(4):
            self.done("CTO", "Old %d" % i, 20, 5)
        self.assertEqual(BR.review(30, now=NOW)["at_risk"], [])
        self.done("CTO", "Old 4", 20, 5)
        risk = BR.review(30, now=NOW)["at_risk"]
        self.assertEqual([t["task_id"] for t in risk], [slow])
        self.assertIn("usually needs", risk[0]["why"])

    def test_patterns(self):
        run = T.create_task_run("Open the second shop", "CEO")
        for i in range(6):
            self.history(self.task("COO", "Step %d" % i, run=run), (25, "proposed"), (24, "assigned"))
        self.history(self.task("CFO", "Other"), (3, "proposed"), (2, "assigned"))
        r = BR.review(30, now=NOW)
        self.assertEqual(set(self.kinds(r)), {"stalled_goal", "bottleneck", "overload"})
        text = BR.render(r)
        self.assertIn('The goal "Open the second shop" hasn\'t moved for 24 days. It is at 0 of 6 done.', text)
        self.assertIn("waiting to be started", text)

    def test_pace_needs_an_older_board_and_enough_work(self):
        for i in range(9):
            self.done("CFO", "Old %d" % i, 45, 40)
        for i in range(3):
            self.done("CFO", "New %d" % i, 9, 5)
        self.assertEqual(self.kinds(BR.review(30, now=NOW)), [])        # nothing older than the window before
        self.done("CFO", "Oldest", 70, 65)
        f = BR.review(30, now=NOW)["findings"]
        self.assertEqual([x["text"] for x in f], ["Delivered 3, down from 9 in the 30 days before."])

    def test_spend_is_only_what_hermes_reported(self):
        a, b = self.done("CFO", "A", 5, 2), self.done("CMO", "B", 5, 2)
        T.record_execution(a, {"cost_usd": 0.25, "cost_status": "exact"})
        T.record_execution(b, {"tokens": {"input": 5}})
        r = BR.review(30)
        self.assertEqual((r["spend"]["known_usd"], r["spend"]["tasks_with_unknown_cost"]), (0.25, 1))
        self.assertIn("$0.25, plus 1 task with no cost given", BR.render(r))

    def test_a_seat_sees_only_its_own(self):
        self.done("CFO", "Secret budget", 5, 2)
        before = self.history(self.task("CFO", "Secret hire"), (9, "proposed"), (8, "rejected"))
        mine = self.history(self.task("CMO", "Ad"), (9, "proposed"), (8, "assigned"))
        T.add_task_dependency(mine, before)
        r = BR.review(30, seats=frozenset({"CMO"}), now=NOW)
        self.assertNotIn("Secret", json.dumps(r))
        self.assertIn("another seat's task", r["at_risk"][0]["why"])
        self.assertTrue(BR.review(30, seats=frozenset(), now=NOW)["empty"])

    def test_chats_and_gate_requests_are_not_planned_work(self):
        T.record_chat_turn("CEO", "s1", "hello")
        T.request_gate_approval("terminal", {"command": "rm x"}, "CTO", "Run a command")
        self.assertTrue(BR.review(30)["empty"])

    def test_it_changes_nothing(self):
        self.done("CFO", "A", 5, 2)
        with T._connect() as conn:
            before = list(conn.iterdump())
        BR.render(BR.review(90, now=NOW))
        with T._connect() as conn:
            self.assertEqual(list(conn.iterdump()), before)

    def test_the_command(self):
        pkg = _load("ceo_pack_v080", ROOT / "__init__.py")
        self.assertIn("last 30 days", pkg._business_review_command(""))
        self.assertIn("last 7 days", pkg._business_review_command("week"))
        self.assertIn("last 14 days", pkg._business_review_command("14"))
        for bad in ("soon", "0", "9999", "-1"):
            self.assertTrue(pkg._business_review_command(bad).startswith("Usage"), bad)


class TestPlainTalk(unittest.TestCase):
    def test_new_phrases_and_ordinary_chat(self):
        import plain_talk as pt
        for text, tool in (("give me the monthly review", "ceo_business_review"), ("what's slowing us down?", "ceo_business_review"),
                           ("how did we do last month", "ceo_business_review"), ("who's overloaded", "ceo_business_review"),
                           ("what did we decide about pricing", "ceo_decisions"), ("show me past decisions", "ceo_decisions")):
            with self.subTest(text=text):
                self.assertIn(tool, [t for t, _ in pt.match(text)])
        for text in ("how did we do today", "how is the CFO doing"):
            self.assertNotIn("ceo_business_review", [t for t, _ in pt.match(text)], text)
        for text in ("I can't decide what to eat", "write a book review", "review this pull request", "what's the time",
                     "where did my keys go"):
            self.assertEqual(pt.match(text), [], text)


class TestOldRegistry(_Reg):
    def test_a_072_registry_gains_the_new_tables_and_keeps_its_rows(self):
        tid = self.task("CFO", "Old job", "assigned", "running", "failed")
        with T._connect() as conn:
            for name in ("decisions", "board_requests"):
                conn.execute("DROP TABLE " + name)
            conn.execute("DROP INDEX idx_history_at")
            version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        T.init_db()
        T.init_db()
        self.assertEqual(D.find(), [])
        self.assertEqual(T.get_stuck_tasks()[0]["id"], tid)
        with T._connect() as conn:
            self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchall()[0][0], version)


class TestDashboardRoutes(_Reg):
    def setUp(self):
        super().setUp()
        self.api = _load("ceo_pack_api_v080", ROOT / "dashboard" / "plugin_api.py")

    def refused(self, code, fn, *a, **kw):
        with self.assertRaises(self.api.HTTPException) as e:
            fn(*a, **kw)
        self.assertEqual(e.exception.status_code, code)

    def test_board_confirm_with_a_tap(self):
        api, run = self.api, T.create_task_run("Promo", "CEO")
        self.task("CFO", "Budget", "assigned", run=run, description="Set a cap.\nOne number.")
        self.assertEqual(api.approvals()["board_confirms"], [])          # nobody asked for the board yet
        kb.start_on_board(run, dispatch=FakeBoard())
        waiting = api.approvals()["board_confirms"]
        self.assertEqual([w["run_id"] for w in waiting], [run])
        view = api.board_cards(run)
        self.assertIn("Set a cap.\nOne number.", view["cards"][0]["worker_instructions"])
        self.refused(409, api.board_confirm_route, run, {"confirm": "00000000"})
        self.refused(409, api.board_confirm_route, run, None)
        code = view["confirm_code"]
        with T._connect() as conn:      # changed after the page loaded
            conn.execute("UPDATE tasks SET description = 'Spend it all.' WHERE run_id = ?", (run,))
        self.refused(409, api.board_confirm_route, run, {"confirm": code})
        out = api.board_confirm_route(run, {"confirm": api.board_cards(run)["confirm_code"]})
        self.assertEqual(out["confirmed"], 2)
        self.assertEqual(api.approvals()["board_confirms"], [])
        self.assertEqual(len(kb.start_on_board(run, dispatch=FakeBoard())["created"]), 1)
        self.refused(404, api.board_cards, "nope")
        self.refused(404, api.board_confirm_route, "nope", {})

    def test_decisions(self):
        api = self.api
        row, _new = D.record("Raise prices", "5%", seat="CRO")
        self.assertEqual((api.summary()["decisions_waiting"], api.list_decisions()["count"]), (1, 1))
        self.refused(400, api.answer_decision, row["id"], {"answer": "maybe"})
        self.assertEqual(api.answer_decision(row["id"], {"answer": "no"})["state"], "declined")
        self.refused(409, api.answer_decision, row["id"], {"answer": "yes"})
        self.refused(404, api.answer_decision, "nope", {"answer": "yes"})
        self.refused(400, api.list_decisions, state="odd")

    def test_review_runs_and_summary(self):
        api, run = self.api, T.create_task_run("Promo", "CEO")
        self.task("CFO", "Budget", "assigned", "running", "failed", run=run)
        self.assertEqual(api.business_review_route(7)["days"], 7)
        self.refused(400, api.business_review_route, 0)
        self.assertEqual((api.run_detail(run)["run_status"], api.list_runs()["runs"][0]["run_status"]), ("blocked", "blocked"))
        self.assertEqual((api.summary()["blocked_or_failed"], api.summary()["stuck"]), (1, 1))


@unittest.skipUnless(os.environ.get("HERMES_AGENT_SRC"), "set HERMES_AGENT_SRC to a hermes-agent checkout")
class TestRealHermes(_Reg):
    """Crash, give-up and archive on Hermes' own board and dispatcher."""

    @contextmanager
    def hermes(self):
        home = os.path.join(self._tmp.name, "hermes")
        os.makedirs(home, exist_ok=True)
        old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = home
        ours = sys.modules.pop("tools", None)     # inside Hermes, "tools" is Hermes' own package
        sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])
        hooks = {"kanban_task_claimed": kb.on_kanban_task_claimed, "kanban_task_completed": kb.on_kanban_task_completed,
                 "kanban_task_blocked": kb.on_kanban_task_blocked, "on_kanban_worker_exited": kb.on_kanban_worker_exited,
                 "on_kanban_worker_stale_claim": kb.on_kanban_worker_stale_claim}
        try:
            from tools.registry import discover_builtin_tools
            from hermes_cli import kanban_db as kdb, kanban_db_dispatch as disp
            from hermes_cli.kanban_db_connect import connect
            from hermes_cli.plugins import VALID_HOOKS, get_plugin_manager
            self.assertLessEqual(set(hooks), set(VALID_HOOKS))
            discover_builtin_tools()
            mgr = get_plugin_manager()
            for name, fn in hooks.items():
                mgr._hooks.setdefault(name, []).append(fn)
            conn = connect()
            try:
                yield kdb, disp, conn
            finally:
                conn.close()
                for name, fn in hooks.items():
                    mgr._hooks[name].remove(fn)
        finally:
            sys.path.remove(os.environ["HERMES_AGENT_SRC"])
            for name in [m for m in sys.modules if m == "tools" or m.startswith("tools.")]:
                sys.modules.pop(name, None)
            if ours is not None:
                sys.modules["tools"] = ours
            if old_home is None:
                os.environ.pop("HERMES_HOME", None)
            else:
                os.environ["HERMES_HOME"] = old_home

    def on_board(self):
        run = T.create_task_run("Promo", "CEO")
        tid = self.task("CFO", "Budget", "assigned", run=run)
        self.assertTrue(kb.confirm_cards(run, kb.confirm_view(run)["code"], "owner (test)")["ok"])
        out = kb.start_on_board(run)
        self.assertTrue(out["started"], out["said"])
        return run, tid, out["created"][0]["card_id"]

    def crash(self, kdb, disp, conn, card):
        """Claim the card for a process that is already gone, then let Hermes
        find out the way its dispatcher does."""
        import subprocess
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        self.assertIsNotNone(kdb.claim_task(conn, card))
        with kdb.write_txn(conn):
            conn.execute("UPDATE tasks SET worker_pid = ?, started_at = started_at - 3600 WHERE id = ?", (gone.pid, card))
        disp.detect_crashed_workers(conn)

    def test_a_crash_is_seen_retried_then_given_up(self):
        with self.hermes() as (kdb, disp, conn):
            run, tid, card = self.on_board()
            self.crash(kdb, disp, conn, card)
            self.assertEqual(kdb.get_task(conn, card).status, "ready")
            self.assertEqual((T.get_task(tid)["status"], T.get_kanban_link(card)["status"]), ("failed", "created"))
            self.assertEqual(T.get_stuck_tasks(), [])                       # Hermes will try again
            for _ in range(6):
                if kdb.get_task(conn, card).status == "blocked":
                    break
                self.crash(kdb, disp, conn, card)
            self.assertEqual(kdb.get_task(conn, card).status, "blocked")    # Hermes gave up
            self.assertEqual((T.get_task(tid)["status"], T.get_kanban_link(card)["status"]), ("failed", "blocked"))
            self.assertIn("stopped trying", T.get_task_history(tid)[-1]["note"])
            self.assertEqual([t["id"] for t in T.get_stuck_tasks()], [tid])

    def test_missed_hooks_and_an_archived_card(self):
        with self.hermes() as (kdb, disp, conn):
            run, tid, card = self.on_board()
            from hermes_cli.plugins import get_plugin_manager
            mgr, saved = get_plugin_manager(), {}
            for name in ("kanban_task_claimed", "kanban_task_completed"):   # CEO Pack wasn't listening
                saved[name], mgr._hooks[name] = mgr._hooks[name], []
            kdb.claim_task(conn, card)
            kdb.complete_task(conn, card, summary="Cap set at 500.")
            mgr._hooks.update(saved)
            self.assertEqual(T.get_task(tid)["status"], "assigned")
            self.assertEqual(kb.sync_run(run)["moved"], [tid])
            self.assertEqual(T.get_task(tid)["status"], "completed")
            self.assertIn("Cap set at 500.", T.get_task_history(tid)[-1]["note"])

            run, tid, card = self.on_board()
            self.assertTrue(kdb.archive_task(conn, card))
            again = kb.start_on_board(run)
            self.assertEqual([c["for_task"] for c in again["created"]], [tid], again["said"])
            self.assertNotEqual(again["created"][0]["card_id"], card)


if __name__ == "__main__":
    unittest.main()

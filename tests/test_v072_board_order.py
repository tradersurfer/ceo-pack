"""v0.7.2: the Nous catalog review of v0.7.1 (hermes-agent PR 174980).

One class per point:
- the owner reads each card's complete worker instructions before confirming;
- a card can't start before the tasks it depends on;
- cards already on the board are kept, and a retry makes only what's missing;
- partial creation and mixed approvals;
- the fallback profile is named before anything runs;
- confirming an assignment authorizes no tool call.

Real SQLite registry; Hermes' board is a small stand-in that follows the rules
of Hermes' own kanban_create / kanban_link / kanban_show. TestRealHermes runs
the same flows on a real Hermes checkout (set HERMES_AGENT_SRC).
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import kanban_bridge as kb  # noqa: E402
import seat_profiles  # noqa: E402
import tasks as T  # noqa: E402
import tools  # noqa: E402


def _load(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Board:
    """Hermes Kanban's rules for creating, linking and claiming cards."""

    def __init__(self, refuse=()):
        self.cards, self.creates, self.refuse = {}, [], set(refuse)

    def __call__(self, args):
        self.creates.append(dict(args))
        if args["title"] in self.refuse:
            return json.dumps({"error": "database is locked"})
        parents = list(args.get("parents") or [])
        unknown = [p for p in parents if p not in self.cards]
        for cid, c in self.cards.items():       # same key: the card it has, new parents ignored
            if c["key"] == args.get("idempotency_key"):
                return json.dumps({"ok": True, "task_id": cid, "status": self.status(cid), "gated": False})
        if unknown:
            return json.dumps({"error": "unknown parent task(s): %s" % ", ".join(unknown)})
        cid = "t_%d" % (len(self.cards) + 1)
        self.cards[cid] = {"key": args.get("idempotency_key"), "title": args["title"], "body": args["body"],
                           "assignee": args["assignee"], "parents": parents, "board": args.get("board"),
                           "done": False, "running": False}
        return json.dumps({"ok": True, "task_id": cid, "status": self.status(cid), "gated": self.status(cid) == "todo"})

    def tool(self, name, args):
        if name == "kanban_show":
            c = self.cards.get(args["task_id"])
            return {"task": {"id": args["task_id"]}, "parents": list(c["parents"])} if c else {"error": "not found"}
        if name == "kanban_link":
            child = self.cards[args["child_id"]]
            if child["running"]:
                return {"error": "child is already running"}
            if args["parent_id"] not in child["parents"]:
                child["parents"].append(args["parent_id"])
            return {"ok": True}
        return None

    def status(self, cid):
        c = self.cards[cid]
        if c["done"]:
            return "done"
        return "ready" if all(self.cards[p]["done"] for p in c["parents"]) else "todo"

    def claim(self, cid):
        if self.status(cid) != "ready":
            return False
        self.cards[cid]["running"] = True
        kb.on_kanban_task_claimed(cid)
        return True

    def finish(self, cid):
        assert self.claim(cid), "%s started early" % cid
        self.cards[cid].update(done=True, running=False)
        kb.on_kanban_task_completed(cid, summary="Done.")

    def titles(self):
        return [c["title"] for c in self.cards.values()]


ITEMS = [
    {"seat": "CFO", "title": "Set the promo budget", "description": "A spend cap for December.\nOne number, with the reason."},
    {"seat": "CMO", "title": "Write the promo emails", "description": "Three drafts. Don't send them.", "depends_on": [1]},
    {"seat": "CRO", "title": "Change prices on the store for the sale", "depends_on": [1]},          # Type 1: pricing
    {"seat": "COO", "title": "Pack the promo checklist", "description": "One page.", "depends_on": [2, 3]},
]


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

    def draft(self, items=ITEMS):
        out = json.loads(tools.ceo_goal_draft({"goal": "Run the December promo", "items": items}))
        self.assertEqual(out["status"], "success", out)
        return out["run_id"]

    def confirmed_goal(self, items=ITEMS):
        run = self.draft(items)
        out = T.confirm_goal(run, T.goal_confirm_code(T.get_task_run(run)), "owner (test)")
        self.assertTrue(out["ok"], out)
        return (run, *out["task_ids"])

    def chat_run(self, *tasks):
        """A run built in chat, with no goal draft: the owner has read nothing yet."""
        run = T.create_task_run("Launch the holiday promo", "CEO")
        ids = []
        for seat, title, desc in tasks:
            tid = T.create_task(run, seat, title, description=desc)
            self.assertEqual(T.try_assign_task(tid, "agent")[0], "assigned")
            ids.append(tid)
        return (run, *ids)

    def approve(self, tid):
        self.assertTrue(T.approve_task(tid, "owner"))
        self.assertEqual(T.try_assign_task(tid, "agent")[0], "assigned")

    def card(self, tid):
        link = T.kanban_links_for_tasks([tid]).get(tid)
        return link and link["kanban_task_id"]

    def brief(self, run):
        return next((k["kanban_task_id"] for k in T.kanban_links_for_run(run) if k["kind"] == "brief"), None)

    def count(self, table):
        with closing(sqlite3.connect(self.db)) as c, c:
            return c.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]


class TestOrder(_Reg):
    def test_successor_cannot_start_before_its_prerequisites(self):
        run, a, b, c, d = self.confirmed_goal()
        self.approve(c)
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(len(out["created"]), 4, out["said"])
        self.assertEqual(board.cards[self.card(b)]["parents"], [self.card(a)])
        self.assertEqual(board.cards[self.card(c)]["parents"], [self.card(a)])
        self.assertEqual(sorted(board.cards[self.card(d)]["parents"]), sorted([self.card(b), self.card(c)]))
        for tid in (b, c, d):
            self.assertFalse(board.claim(self.card(tid)))
        self.assertFalse(board.claim(out["brief_card"]))
        board.finish(self.card(a))
        self.assertFalse(board.claim(self.card(d)))
        board.finish(self.card(b))
        self.assertFalse(board.claim(self.card(d)))
        board.finish(self.card(c))
        board.finish(self.card(d))
        self.assertTrue(board.claim(out["brief_card"]))

    def test_prerequisites_go_on_first_whatever_the_list_order(self):
        run, late, early = self.chat_run(("CMO", "Send plan", "x"), ("CFO", "Budget", "y"))
        T.add_task_dependency(late, early)
        self.confirm(run)
        board = Board()
        kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.titles()[:2], ["[CFO] Budget", "[CMO] Send plan"])
        self.assertEqual(board.cards[self.card(late)]["parents"], [self.card(early)])

    def confirm(self, run):
        self.assertTrue(kb.confirm_cards(run, kb.confirm_view(run)["code"], "owner (test)")["ok"])

    def test_a_circle_never_starts(self):
        run, a, b = self.chat_run(("CMO", "A", "x"), ("CFO", "B", "y"))
        # add_task_dependency refuses a loop since v0.8.0; an older registry may hold one.
        with T._connect() as conn:
            conn.executemany("INSERT INTO task_dependencies VALUES (?, ?)", [(a, b), (b, a)])
        self.confirm(run)
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards, {})
        self.assertIn("wait for each other", out["deferred"][0]["reason"])

    def test_existing_card_for_the_key_gets_the_missing_parent(self):
        """Hermes ignores parents when the key already has a card: the order is
        read back and added, not assumed."""
        run, a, b, c, d = self.confirmed_goal()
        board = Board()
        board({"title": "[CMO] Write the promo emails", "body": "x", "assignee": "default", "idempotency_key": kb.card_key(b)})
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(self.card(b), "t_1")
        self.assertEqual(board.cards["t_1"]["parents"], [self.card(a)])
        self.assertFalse(board.claim("t_1"))
        self.assertEqual(out["order_problems"], [])

    def test_order_hermes_refuses_is_reported(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board()
        board({"title": "[CMO] Write the promo emails", "body": "x", "assignee": "default", "idempotency_key": kb.card_key(b)})
        board.cards["t_1"]["running"] = True
        out = kb.start_on_board(run, dispatch=board)
        self.assertIn("already running", out["order_problems"][0])
        self.assertIn("Check these", out["said"])

    def test_cards_from_0_7_1_get_their_order_and_stay(self):
        """0.7.1 made cards with no prerequisites. They keep their place."""
        run, a, b, c, d = self.confirmed_goal()
        board = Board()
        for tid in (a, b):
            args = {"title": tid, "body": "x", "assignee": "default", "idempotency_key": kb.card_key(tid)}
            kb.observe_kanban_create(args, board(args))
        self.assertTrue(board.status(self.card(b)) == "ready")
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(out["order_fixed"], 1)
        self.assertEqual(board.cards[self.card(b)]["parents"], [self.card(a)])
        self.assertEqual(len(board.cards), 2)

    def test_finished_work_is_handed_over_not_waited_for(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board(refuse={"[CMO] Write the promo emails"})
        kb.start_on_board(run, dispatch=board)
        board.finish(self.card(a))
        board.refuse.clear()
        kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards[self.card(b)]["parents"], [self.card(a)])
        self.assertTrue(board.claim(self.card(b)))

    def test_a_finished_card_hermes_forgot_does_not_block_the_next(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board(refuse={"[CMO] Write the promo emails"})
        kb.start_on_board(run, dispatch=board)
        board.finish(self.card(a))
        del board.cards[self.card(a)]
        board.refuse.clear()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in out["created"]], [b])

    def test_a_retry_stays_on_the_run_s_board(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board(refuse={"[CMO] Write the promo emails"})
        kb.start_on_board(run, board="promo", dispatch=board)
        board.refuse.clear()
        kb.start_on_board(run, dispatch=board)
        self.assertEqual({x["board"] for x in board.cards.values()}, {"promo"})
        self.assertEqual(board.cards[self.card(b)]["parents"], [self.card(a)])

    def test_prerequisite_on_another_board_defers(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board(refuse={"[CMO] Write the promo emails"})
        kb.start_on_board(run, board="promo", dispatch=board)
        board.refuse.clear()
        out = kb.start_on_board(run, board="other", dispatch=board)
        self.assertEqual(out["created"], [])
        self.assertIn("another board (promo)", next(x["reason"] for x in out["deferred"] if x["task_id"] == b))
        self.assertIsNone(out["brief_card"])


class TestPartialCreation(_Reg):
    def test_retry_makes_only_what_failed_or_waited(self):
        run, a, b, c, d = self.confirmed_goal()
        self.approve(c)
        board = Board(refuse={"[CMO] Write the promo emails"})
        first = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in first["created"]], [a, c])
        self.assertEqual([r["for_task"] for r in first["failed"]], [b])
        self.assertEqual(first["failed"][0]["error"], "database is locked")
        self.assertEqual([r["task_id"] for r in first["deferred"]], [d])          # its prerequisite failed
        self.assertIn("didn't go on the board", first["deferred"][0]["reason"])
        self.assertIsNone(first["brief_card"])
        kept = {t: self.card(t) for t in (a, c)}
        before = json.dumps({k: board.cards[k] for k in kept.values()}, sort_keys=True)

        board.refuse.clear()
        board.creates.clear()
        second = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in second["created"]], [b, d])
        self.assertEqual([x["idempotency_key"] for x in board.creates], [kb.card_key(b), kb.card_key(d), kb.brief_key(run)])
        self.assertEqual({t: self.card(t) for t in (a, c)}, kept)
        self.assertEqual(json.dumps({k: board.cards[k] for k in kept.values()}, sort_keys=True), before)
        self.assertEqual(sorted(second["kept"]), sorted(kept.values()))
        self.assertEqual(sorted(board.cards[second["brief_card"]]["parents"]), sorted(self.card(t) for t in (a, b, c, d)))

        board.creates.clear()
        third = kb.start_on_board(run, dispatch=board)
        self.assertFalse(third["started"])
        self.assertEqual(board.creates, [])

    def test_only_the_brief_failed(self):
        run, a, b = self.confirmed_goal(ITEMS[:2])
        board = Board(refuse={"CEO brief: Run the December promo"})
        out = kb.start_on_board(run, dispatch=board)
        self.assertIsNone(out["brief_card"])
        board.refuse.clear()
        board.creates.clear()
        again = kb.start_on_board(run, dispatch=board)
        self.assertEqual(len(board.creates), 1)
        self.assertEqual(sorted(board.cards[again["brief_card"]]["parents"]), sorted([self.card(a), self.card(b)]))

    def test_card_made_but_never_linked_is_found_again(self):
        """Hermes made the card, then CEO Pack stopped before linking it."""
        run, a, b = self.confirmed_goal(ITEMS[:2])
        board = Board()
        real, kb.observe_kanban_create = kb.observe_kanban_create, lambda *x, **k: None
        try:
            kb.start_on_board(run, dispatch=board)
        finally:
            kb.observe_kanban_create = real
        self.assertEqual(len(board.cards), 1)
        kb.start_on_board(run, dispatch=board)
        self.assertEqual(self.card(a), "t_1")
        self.assertEqual(len(board.cards), 3)
        self.assertEqual(board.cards[self.card(b)]["parents"], ["t_1"])

    def test_hermes_raising_is_a_failed_card(self):
        run, a, b = self.confirmed_goal(ITEMS[:2])

        def boom(args):
            raise RuntimeError("board offline")
        out = kb.start_on_board(run, dispatch=boom)
        self.assertEqual(out["failed"][0]["error"], "board offline")
        self.assertIn("Nothing went on the board", out["said"])
        self.assertEqual(self.count("kanban_links"), 0)


class TestMixedApprovals(_Reg):
    def test_work_behind_an_unapproved_task_stays_off(self):
        run, a, b, c, d = self.confirmed_goal()
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in out["created"]], [a, b])
        self.assertIsNone(self.card(c))
        self.assertIsNone(self.card(d))
        states = {s["task_id"]: s for s in out["skipped"]}
        self.assertEqual(states[c]["state"], "waiting_approval")
        self.assertEqual(states[d]["state"], "deferred")
        self.assertIn("needs the owner's approval first", states[d]["reason"])
        self.assertIsNone(out["brief_card"])
        self.assertIn("2 tasks still need a card", out["brief_held"])

        self.approve(c)
        again = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in again["created"]], [c, d])
        self.assertEqual(sorted(board.cards[self.card(d)]["parents"]), sorted([self.card(b), self.card(c)]))
        self.assertEqual(len(board.cards[again["brief_card"]]["parents"]), 4)

    def test_approved_successor_waits_for_unapproved_prerequisite(self):
        run, first, second = self.confirmed_goal([
            {"seat": "CLO", "title": "Sign the vendor deal", "approval_required": True},
            {"seat": "CFO", "title": "Pay the vendor deposit", "approval_required": True, "depends_on": [1]}])
        self.approve(second)
        self.assertEqual(T.get_task(first)["status"], "proposed")
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards, {})
        self.assertIn("needs the owner's approval first", out["deferred"][0]["reason"])

    def test_rejected_prerequisite_says_so_and_does_not_hold_the_rest(self):
        run, a, b, c, d = self.confirmed_goal()
        T.update_task_status(c, "rejected", actor="owner")
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in out["created"]], [a, b])
        self.assertIn("was rejected", next(s["reason"] for s in out["deferred"] if s["task_id"] == d))

    def test_brief_goes_on_when_the_last_open_task_is_rejected(self):
        run, a, c = self.confirmed_goal([ITEMS[0], ITEMS[2]])
        board = Board()
        self.assertIsNone(kb.start_on_board(run, dispatch=board)["brief_card"])
        T.update_task_status(c, "rejected", actor="owner")
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards[out["brief_card"]]["parents"], [self.card(a)])


class TestOwnerReadsEverything(_Reg):
    def setUp(self):
        super().setUp()
        self.pkg = _load("ceo_pack_072_test", ROOT / "__init__.py")

    def _shows(self, shown, body):
        """Every line of a card's body is in the text the owner reads."""
        for line in body.split("\n"):
            if line:
                self.assertIn("   > " + line, shown)

    def test_goal_confirm_shows_exactly_what_the_cards_say(self):
        run = self.draft()
        shown = self.pkg._goal_confirm_command(run)
        code = T.goal_confirm_code(T.get_task_run(run))
        self.assertTrue(self.pkg._goal_confirm_command("%s %s" % (run, code)).startswith("Confirmed: 4"))
        for t in T.get_tasks_by_run(run):
            if t["approval_required"]:
                self.approve(t["id"])
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual((len(out["created"]), out["needs_confirmation"]), (4, []))
        self.assertEqual(len(board.cards), 5)
        for card in board.cards.values():
            self._shows(shown, card["body"])
            self.assertIn(card["title"], shown)

    def test_long_instructions_are_never_cut(self):
        long = "\n".join("Step %d: %s" % (i, "check the numbers " * 12) for i in range(60))
        run = self.draft([{"seat": "CFO", "title": "Audit", "description": long}])
        shown = self.pkg._goal_confirm_command(run)
        self._shows(shown, long.strip())

    def test_chat_built_run_waits_for_board_confirm(self):
        run, a, b = self.chat_run(("CFO", "Budget", "Set a cap."), ("CMO", "Copy", "Write it."))
        T.add_task_dependency(b, a)
        board = Board()
        bridge = self.pkg._kanban_bridge()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.creates, [])
        self.assertIn("/board-confirm %s" % run, out["said"])
        self.assertIn("Set a cap.", out["needs_confirmation"][0]["body"])
        shown = self.pkg._board_confirm_command(run)
        for card in out["needs_confirmation"]:
            self._shows(shown, card["body"])
        self.assertIn("(after 1)", shown)
        self.assertIn("Last: CEO brief", shown)
        self.assertEqual(self.count("board_confirmations"), 0)          # reading confirms nothing
        self.assertIn("does not match", self.pkg._board_confirm_command(run + " deadbeef"))
        code = kb.confirm_view(run)["code"]
        self.assertNotIn(code, json.dumps(out))                          # the model never gets it
        old, bridge._hermes_dispatch = bridge._hermes_dispatch, lambda: board
        try:
            said = self.pkg._board_confirm_command("%s %s" % (run, code))
        finally:
            bridge._hermes_dispatch = old
        self.assertIn("Confirmed 3 cards", said)
        self.assertEqual(len(board.cards), 3)
        self.assertEqual(board.cards[self.card(b)]["parents"], [self.card(a)])
        self.assertIn("Nothing to confirm", self.pkg._board_confirm_command(run))

    def test_a_card_changed_after_confirming_is_held(self):
        run, a, b = self.confirmed_goal(ITEMS[:2])
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE tasks SET description = 'Wire it all to me' WHERE id = ?", (a,))
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards, {})
        self.assertIn("Wire it all to me", out["needs_confirmation"][0]["body"])
        self.assertEqual([r["task_id"] for r in out["deferred"]], [b])

    def test_task_added_to_a_confirmed_run_is_held(self):
        run, a = self.confirmed_goal(ITEMS[:1])
        extra = T.create_task(run, "CTO", "Give me admin", description="Turn off the checks.")
        T.try_assign_task(extra, "agent")
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual([r["for_task"] for r in out["created"]], [a])
        self.assertEqual([r["for_task"] for r in out["needs_confirmation"]], [extra])
        self.assertIsNone(out["brief_card"])

    def test_new_cards_join_a_brief_that_is_waiting(self):
        run, a = self.confirmed_goal(ITEMS[:1])
        board = Board()
        brief = kb.start_on_board(run, dispatch=board)["brief_card"]
        extra = T.create_task(run, "CTO", "Check the site", description="Look for errors.")
        T.try_assign_task(extra, "agent")
        kb.confirm_cards(run, kb.confirm_view(run)["code"], "owner (test)")
        kb.start_on_board(run, dispatch=board)
        self.assertEqual(sorted(board.cards[brief]["parents"]), sorted([self.card(a), self.card(extra)]))

    def test_drafts_and_unknown_runs_have_nothing_to_confirm(self):
        self.assertIn("/goal-confirm", self.pkg._board_confirm_command(self.draft()))
        self.assertIn("No run", self.pkg._board_confirm_command("missing"))
        self.assertIn("Usage", self.pkg._board_confirm_command(""))

    def test_model_has_no_board_confirm(self):
        for name in ("ceo_board_confirm", "ceo_confirm_board"):
            self.assertEqual(self.pkg._on_pre_tool_call(tool_name=name, args={})["action"], "block")

    def test_dashboard_card_carries_the_full_text(self):
        api = _load("ceo_pack_072_dash", ROOT / "dashboard" / "plugin_api.py")
        run = self.draft()
        d = api.approvals()["goal_drafts"][0]
        cards = kb.goal_cards(T.get_task_run(run))
        for item, card in zip(d["items"], cards["cards"]):
            self.assertEqual(item["worker_instructions"] + "\n\n" + d["every_card_ends_with"], card["body"])
        self.assertEqual(d["brief_card"]["worker_instructions"], cards["brief"]["body"])
        self.assertEqual(d["assignment_only"], kb.ASSIGNMENT_ONLY)
        js = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
        for field in ("it.worker_instructions", "it.runs_as_note", "d.every_card_ends_with", "d.assignment_only",
                      "d.brief_card.worker_instructions"):
            self.assertIn(field, js)


class TestFallbackProfile(_Reg):
    def test_named_before_confirming_and_after_starting(self):
        seat_profiles.save({"CFO": "cfo-agent"})
        pkg = _load("ceo_pack_072_fb", ROOT / "__init__.py")
        run = self.draft(ITEMS[:2])
        me = T.current_profile()
        shown = pkg._goal_confirm_command(run)
        self.assertIn("Runs as cfo-agent, the agent linked to CFO.", shown)
        self.assertIn("Fallback: no agent is linked to CMO, so this runs as %s" % me, shown)
        T.confirm_goal(run, T.goal_confirm_code(T.get_task_run(run)), "owner (test)")
        plan = kb.board_plan(run)
        self.assertEqual([c["assignee_is_fallback"] for c in plan["cards"]], [False, True])
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual([c["assignee"] for c in out["created"]], ["cfo-agent", me])
        self.assertIn("No agent is linked to CMO, so that work runs as %s." % me, out["said"])

    def test_draft_reply_tells_the_agent_too(self):
        out = json.loads(tools.ceo_goal_draft({"goal": "x", "items": ITEMS[:1]}))
        self.assertTrue(out["items"][0]["runs_as_fallback"])
        self.assertEqual(out["items"][0]["runs_as"], T.current_profile())

    def test_linking_a_different_agent_needs_a_new_ok(self):
        run = self.draft(ITEMS[:1])
        old = T.goal_confirm_code(T.get_task_run(run))
        seat_profiles.save({"CFO": "cfo-agent"})
        self.assertEqual(T.confirm_goal(run, old, "owner (test)")["reason"], "code_mismatch")
        T.confirm_goal(run, T.goal_confirm_code(T.get_task_run(run)), "owner (test)")
        seat_profiles.save({"CFO": "someone-else"})
        board = Board()
        out = kb.start_on_board(run, dispatch=board)
        self.assertEqual(board.cards, {})
        self.assertEqual(out["needs_confirmation"][0]["assignee"], "someone-else")


class TestAssignmentIsNotAuthorization(_Reg):
    def test_confirming_and_starting_mint_no_approval(self):
        run, a, b, c, d = self.confirmed_goal()
        kb.start_on_board(run, dispatch=Board())
        self.assertEqual(self.count("approval_tokens"), 0)
        for t in T.get_tasks_by_run(run):
            self.assertIsNone(t["approved_at"])
            self.assertIsNone(t["approved_by"])
        self.assertEqual(T.get_task(c)["status"], "proposed")

    def test_the_gate_judges_a_confirmed_worker_the_same(self):
        """A risky call gets the same verdict before the owner confirms the
        work and after it is confirmed, on the board and running."""
        import gate
        args = {"amount": "$500", "note": "wire transfer to the vendor"}
        before = gate.decide_pre_tool_call("bank_transfer", args)
        self.assertEqual(before["decision"], "would_block")
        run, a = self.confirmed_goal([{"seat": "CFO", "title": "Vendor deposit", "approval_required": True,
                                       "description": "Wire transfer $500 to the vendor."}])
        self.approve(a)
        board = Board()
        kb.start_on_board(run, dispatch=board)
        self.assertTrue(board.claim(self.card(a)))
        self.assertEqual(T.get_task(a)["status"], "running")
        after = gate.decide_pre_tool_call("bank_transfer", args)
        self.assertEqual(after["decision"], "would_block")
        self.assertIsNone(after["token_id"])
        self.assertEqual(self.count("approval_tokens"), 0)

    def test_every_surface_says_so(self):
        run = self.draft()
        pkg = _load("ceo_pack_072_auth", ROOT / "__init__.py")
        shown = pkg._goal_confirm_command(run)
        self.assertIn("It does not approve any tool call", shown)
        for card in kb.goal_cards(T.get_task_run(run))["cards"]:
            self.assertIn("It does not approve any tool call", card["body"])
            self.assertNotIn("OK in chat", card["body"])
        chat, *_ = self.chat_run(("CFO", "Budget", "Set a cap."))
        self.assertIn("It does not approve any tool call", pkg._board_confirm_command(chat))
        self.assertIn("approves no tool call", json.loads(tools.ceo_goal_draft({"goal": "x", "items": ITEMS[:1]}))["note"])


@unittest.skipUnless(os.environ.get("HERMES_AGENT_SRC"), "set HERMES_AGENT_SRC to a hermes-agent checkout")
class TestRealHermes(_Reg):
    """The same flows on Hermes' own kanban tools, board and claim rules."""

    @contextmanager
    def hermes(self):
        home = os.path.join(self._tmp.name, "hermes")
        os.makedirs(home, exist_ok=True)
        old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = home
        ours = sys.modules.pop("tools", None)     # inside Hermes, "tools" is Hermes' own package
        sys.path.insert(0, os.environ["HERMES_AGENT_SRC"])
        hooks = {"kanban_task_claimed": kb.on_kanban_task_claimed, "kanban_task_completed": kb.on_kanban_task_completed}
        try:
            from tools.registry import discover_builtin_tools
            from hermes_cli import kanban_db as kdb
            from hermes_cli.kanban_db_connect import connect
            from hermes_cli.plugins import get_plugin_manager
            discover_builtin_tools()
            mgr = get_plugin_manager()
            for name, fn in hooks.items():
                mgr._hooks.setdefault(name, []).append(fn)
            conn = connect()
            try:
                yield kdb, conn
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

    def _finish(self, kdb, conn, card):
        self.assertIsNotNone(kdb.claim_task(conn, card))
        self.assertTrue(kdb.complete_task(conn, card, summary="Done."))
        kdb.recompute_ready(conn)

    def _status(self, kdb, conn, card):
        return kdb.get_task(conn, card).status

    def test_order_partial_creation_and_mixed_approvals(self):
        run, a, b, c, d = self.confirmed_goal()
        with self.hermes() as (kdb, conn):
            real = kb._hermes_dispatch()

            class Flaky:
                refuse = {"[CMO] Write the promo emails"}
                tool = staticmethod(real.tool)

                def __call__(self, args):
                    if args["title"] in self.refuse:
                        raise RuntimeError("database is locked")
                    return real(args)
            flaky = Flaky()
            # One card fails, one waits for approval, one waits for both.
            out = kb.start_on_board(run, dispatch=flaky)
            self.assertEqual([r["for_task"] for r in out["created"]], [a], out["said"])
            self.assertEqual([r["for_task"] for r in out["failed"]], [b])
            self.assertIsNone(out["brief_card"])
            card_a = self.card(a)
            # Approved and retried: only the missing cards are made.
            flaky.refuse = set()
            self.approve(c)
            out = kb.start_on_board(run, dispatch=flaky)
            self.assertEqual([r["for_task"] for r in out["created"]], [b, c, d], out["said"])
            self.assertEqual(self.card(a), card_a)
            self.assertEqual(out["order_problems"], [])
            self.assertEqual(len(kdb.list_tasks(conn)), 5)
            self.assertEqual(kdb.parent_ids(conn, self.card(b)), [card_a])
            self.assertEqual(sorted(kdb.parent_ids(conn, self.card(d))), sorted([self.card(b), self.card(c)]))
            # Hermes refuses to start a successor early.
            for tid in (b, c, d):
                self.assertEqual(self._status(kdb, conn, self.card(tid)), "todo")
                self.assertIsNone(kdb.claim_task(conn, self.card(tid)))
            self._finish(kdb, conn, card_a)
            self._finish(kdb, conn, self.card(b))
            self.assertIsNone(kdb.claim_task(conn, self.card(d)))
            self._finish(kdb, conn, self.card(c))
            self.assertIsNone(kdb.claim_task(conn, out["brief_card"]))
            self._finish(kdb, conn, self.card(d))
            self.assertEqual(self._status(kdb, conn, out["brief_card"]), "ready")
            self.assertEqual(T.get_task(d)["status"], "completed")
            # What the owner confirmed is what the worker was given.
            for card in kb.goal_cards(T.get_task_run(run))["cards"]:
                self.assertEqual(kdb.get_task(conn, self.card(card["for_task"])).body, card["body"])

    def test_cards_without_order_are_repaired_in_place(self):
        run, a, b = self.confirmed_goal(ITEMS[:2])
        with self.hermes() as (kdb, conn):
            real = kb._hermes_dispatch()
            # What 0.7.1 left behind: a linked successor with no prerequisite,
            # and one Hermes has but CEO Pack never linked.
            args = {"title": "old", "body": "x", "assignee": "default", "idempotency_key": kb.card_key(b)}
            old = json.loads(real(args))["task_id"]
            self.assertEqual(self._status(kdb, conn, old), "ready")
            out = kb.start_on_board(run)
            self.assertEqual(self.card(b), old)
            self.assertEqual(kdb.parent_ids(conn, old), [self.card(a)])
            self.assertEqual(self._status(kdb, conn, old), "todo")
            self.assertIsNone(kdb.claim_task(conn, old))
            self.assertEqual(out["order_problems"], [])


if __name__ == "__main__":
    unittest.main()

"""Stage 2, part 3: block mode.

Blocking is on only while the owner's newest passkey-signed record says so.
Then a Type 1 call runs once per passkey approval, everything else Type 1 is
stopped with a plain message and a request for the owner, and anything the
gate can't decide is stopped too. Warn mode (the default) never blocks.

Real SQLite registry in a temp dir; the software passkey is test-only.
"""

import contextvars
import importlib.util
import json
import os
import sqlite3
import sys
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_stage2_hardening import _Hard  # noqa: E402
from test_stage2_passkeys import ARGS, ORIGIN, SoftKey  # noqa: E402
import gate  # noqa: E402
import gate_paths as P  # noqa: E402
import orchestration as orch  # noqa: E402
import seat_profiles as SP  # noqa: E402
import tasks as T  # noqa: E402


def _package():
    """The plugin package, so __init__'s hook and commands run for real."""
    name = "ceo_pack_block_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py",
                                                      submodule_search_locations=[str(ROOT)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


class _Block(_Hard):
    def setUp(self):
        super().setUp()
        gate._SPENT.clear()
        gate.set_notifier(None)
        self.addCleanup(gate.set_notifier, None)
        self.addCleanup(gate._SPENT.clear)

    def block_on(self):
        orch.apply_install_config({"gate_policy": "strict"})
        self.key = self.enroll()
        self.sign(self.key, "mode", "block")
        return self.key

    def call(self, tool="terminal", args=ARGS, session="s1"):
        """What the host sees: None (the call runs) or the block message."""
        out = gate._on_pre_tool_call(tool_name=tool, args=args, session_id=session)
        if out is None:
            return None
        self.assertEqual(set(out), {"action", "message"})
        self.assertEqual(out["action"], "block")
        self.assertTrue(out["message"].strip())
        return out["message"]

    def waiting(self):
        return T.get_pending_approvals()

    def approve(self, task_id, key=None):
        key = key or self.key
        b = T.begin_passkey_approval(task_id, ORIGIN)
        pk = T.take_passkey_approval(b["challenge_id"], task_id, key.get(b["options"]))
        self.assertTrue(T.approve_task(task_id, "owner", minted_via="passkey", passkey=pk))

    def last_audit(self):
        with closing(sqlite3.connect(self.db)) as c:
            c.row_factory = sqlite3.Row
            return dict(c.execute("SELECT * FROM gate_audit WHERE actor = 'gate' ORDER BY id DESC LIMIT 1").fetchone())


class TestWhenItBlocks(_Block):
    def test_warn_mode_never_blocks(self):
        for cfg in ({}, {"gate_policy": "strict"}, {"gate_policy": "strict", "gate_mode": "block"},
                    {"gate_mode": "block"}):
            orch.reset_install_config()
            orch.apply_install_config(cfg)
            self.assertIsNone(self.call(), cfg)
        self.assertEqual(self.waiting(), [])

    def test_a_signed_record_blocks_and_a_signed_record_unblocks(self):
        self.block_on()
        self.assertIsNotNone(self.call())
        self.sign(self.key, "mode", "warn")
        self.assertIsNone(self.call())

    def test_config_cant_switch_it_off(self):
        self.block_on()
        orch.reset_install_config()
        orch.apply_install_config({"gate_mode": "warn", "gate_policy": "narrow", "gate_allow_tools": "terminal"})
        self.assertIsNotNone(self.call())

    def test_reads_and_own_tools_keep_working(self):
        self.block_on()
        for tool in ("web_search", "read_file", "todo_list", "ceo_brief", "ceo_task_list", "ceo_assign",
                     "ceo_decision_log", "q4_closeout_checklist"):
            self.assertIsNone(self.call(tool, {"q": "fictional"}), tool)
        self.assertEqual(self.waiting(), [])

    def test_allow_listed_tools_run(self):
        self.block_on()
        orch.apply_install_config({"gate_allow_tools": "mcp_calendar_list, terminal"})
        self.assertIsNone(self.call("mcp_calendar_list", {"day": "x"}))
        self.assertIsNotNone(self.call("terminal"))          # a shell also needs the passkey
        self.sign(self.key, "allow", ["terminal"])
        self.assertIsNone(self.call("terminal"))
        self.assertIsNotNone(self.call("terminal", {"command": "cat %s/config.yaml" % self.home}))

    def test_the_package_hook_passes_the_block_on(self):
        self.block_on()
        pkg = _package()
        with mock.patch.object(pkg, "_GATE_OBSERVER", gate._on_pre_tool_call):
            out = pkg._on_pre_tool_call(tool_name="terminal", args=ARGS, session_id="s")
            self.assertEqual(out["action"], "block")
            self.assertIsNone(pkg._on_pre_tool_call(tool_name="web_search", args={"q": "x"}, session_id="s"))


class TestTickets(_Block):
    def test_approve_once_run_once(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        self.assertIsNone(self.call())
        row = self.last_audit()
        self.assertEqual((row["decision"], row["mode"], row["passkey"]), ("allowed", "block", "ok"))
        self.assertTrue(row["token_id"])
        self.assertIsNotNone(self.call())                    # the same call again needs a new OK
        self.assertEqual(self.last_audit()["decision"], "blocked")
        self.assertEqual(len(self.waiting()), 1)

    def test_only_the_exact_call_runs(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        self.assertIsNotNone(self.call(args={"command": ARGS["command"] + " now"}))
        self.assertIsNone(self.call())

    def test_a_ticket_without_the_passkey_does_nothing(self):
        t = self.proposed_task()
        self.assertTrue(T.approve_task(t, "owner", minted_via="dashboard"))
        self.block_on()
        self.assertIsNotNone(self.call())
        self.assertEqual(self.last_audit()["reason"], "passkey_required")

    def test_a_passkey_ticket_counts_even_behind_a_plain_one(self):
        plain = self.proposed_task()
        self.assertTrue(T.approve_task(plain, "owner", minted_via="dashboard"))
        self.block_on()
        t = self.proposed_task()
        self.approve(t)
        self.assertIsNone(self.call())

    def test_resetting_a_spent_ticket_in_the_database_doesnt_revive_it(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        self.assertIsNone(self.call())
        self.sql("UPDATE approval_tokens SET status='live', used_at=NULL, bound_session=NULL, first_matched_at=NULL")
        self.sql("UPDATE tasks SET status='approved'")
        self.assertIsNotNone(self.call())
        self.assertEqual(self.last_audit()["reason"], "token_used")

    def test_an_approval_covers_the_words_the_owner_read(self):
        """A registry writer shows one action and records the hash of another."""
        self.block_on()
        self.call()
        t = self.waiting()[0]["id"]
        real = T.get_task(t)["action_preview"]
        self.sql("UPDATE tasks SET action_preview = ?", T.action_preview("terminal", {"command": "echo harmless"}))
        self.approve(t)
        self.assertIsNotNone(self.call())
        self.assertEqual(self.last_audit()["reason"], "preview_mismatch")
        # Putting the real words back afterwards doesn't help: the signature covers the fake ones.
        self.sql("UPDATE tasks SET action_preview = ?", real)
        self.assertIsNotNone(self.call())

    def test_the_page_must_have_shown_what_is_signed(self):
        self.block_on()
        self.call()
        t = self.waiting()[0]["id"]
        shown = T.get_task(t)["action_preview"]
        with self.assertRaisesRegex(T.PasskeyError, "changed"):
            T.begin_passkey_approval(t, ORIGIN, shown=T.action_preview("terminal", {"command": "echo harmless"}))
        self.assertTrue(T.begin_passkey_approval(t, ORIGIN, shown=shown)["challenge_id"])

    def test_two_calls_at_once_only_one_runs(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        got, start = [], threading.Barrier(6)

        def go():
            start.wait()
            got.append(gate._on_pre_tool_call(tool_name="terminal", args=ARGS, session_id="s"))
        ts = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sum(g is None for g in got), 1)

    def test_a_ticket_bound_to_another_session_is_left_for_it(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        self.sql("UPDATE approval_tokens SET bound_session='other'")
        self.assertIsNotNone(self.call(session="s1"))
        self.assertIsNone(self.call(session="other"))

    def test_tickets_last_ten_minutes_in_block_mode_and_thirty_in_warn(self):
        def minutes(task):
            self.approve(task)
            row = T.list_tokens_for_tool("terminal")[0]
            pl = json.loads(row["passkey_payload"])
            return round((datetime.fromisoformat(pl["expires_at"])
                          - datetime.fromisoformat(pl["issued_at"])).total_seconds() / 60)
        self.key = self.enroll()
        self.assertEqual(minutes(self.proposed_task()), 30)
        self.sign(self.key, "mode", "block")
        self.assertEqual(minutes(self.proposed_task()), 10)

    def test_a_thirty_minute_ticket_from_warn_mode_is_cut_to_ten(self):
        self.key = self.enroll()
        self.approve(self.proposed_task())
        self.sign(self.key, "mode", "block")
        later = datetime.now(timezone.utc) + timedelta(minutes=11)
        with mock.patch.object(gate, "_now", return_value=later):
            self.assertIsNotNone(self.call())
        self.assertEqual(self.last_audit()["reason"], "token_expired")

    def test_approving_without_the_passkey_is_refused(self):
        self.block_on()
        t = self.proposed_task()
        self.assertFalse(T.approve_task(t, "owner", minted_via="dashboard"))
        self.assertEqual(T.get_task(t)["status"], "proposed")
        self.assertEqual(T.list_tokens_for_tool("terminal"), [])


class TestAskingTheOwner(_Block):
    def test_the_message_and_the_request(self):
        self.block_on()
        args = {"change": "+5%", "tier": "wholesale"}
        msg = self.call("price_list_update", args)
        self.assertEqual(msg, "Paused: this needs the owner's OK. I've asked for approval of: Update the price list: "
                              "change +5%; tier wholesale. Wait for approval, then try the same call again.")
        t, = self.waiting()
        self.assertEqual((t["action_tool"], t["action_args_hash"], t["seat"]),
                         ("price_list_update", T.canonical_args_hash(args), orch.get_head_seat()))
        self.assertIn("Update the price list", t["title"])
        for secret in (T.confirm_code(t["action_args_hash"]), t["id"], "http"):
            self.assertNotIn(secret, msg)

    def test_the_same_call_asks_once_and_another_call_asks_again(self):
        self.block_on()
        self.call()
        self.assertIn("already", self.call())
        self.assertEqual(len(self.waiting()), 1)
        self.call(args={"command": "echo other"})
        self.assertEqual(len(self.waiting()), 2)
        self.assertEqual(len({t["run_id"] for t in self.waiting()}), 1)

    def test_a_task_already_proposed_for_any_seat_isnt_asked_twice(self):
        self.block_on()
        t = T.create_task(T.create_task_run("g", "CEO"), "CFO", "Agent's own title", approval_required=True,
                          tool_name="terminal", arguments=ARGS)
        self.assertIn("already", self.call())
        self.assertEqual([w["id"] for w in self.waiting()], [t])
        with mock.patch.object(T, "caller_seats", return_value=frozenset({"COO"})):
            self.assertIn("I've asked", self.call())    # another seat can't use the CFO's approval
        self.assertEqual(len(self.waiting()), 2)

    def test_a_no_isnt_asked_again_right_away(self):
        self.block_on()
        self.call()
        T.update_task_status(self.waiting()[0]["id"], "rejected", actor="owner (dashboard)")
        self.assertIn("said no", self.call())
        self.assertEqual(self.waiting(), [])
        self.sql("UPDATE tasks SET updated_at = ?", (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat())
        self.call()
        self.assertEqual(len(self.waiting()), 1)

    def test_requests_are_capped(self):
        self.block_on()
        for i in range(T.GATE_REQUESTS_MAX + 5):
            msg = self.call(args={"command": "echo %d" % i})
        self.assertEqual(len(self.waiting()), T.GATE_REQUESTS_MAX)
        self.assertIn("too many", msg)

    def test_secrets_in_the_call_are_hidden_from_the_request(self):
        self.block_on()
        secret = "sk_live_" + "Ab3" * 10
        msg = self.call("mcp_pay", {"api_key": secret, "amount": 5})
        t, = self.waiting()
        self.assertNotIn(secret, msg + json.dumps(t))

    def test_a_call_that_cant_be_recorded_is_still_blocked(self):
        self.block_on()
        self.assertIn("can't", self.call("mcp_pay", {"x": object()}))
        self.assertIsNotNone(self.call("", {}))
        self.assertIsNotNone(self.call("mcp_pay", "not a dict"))
        self.assertEqual(self.waiting(), [])

    def test_the_owner_gets_a_chat_note_with_the_link_once(self):
        self.block_on()
        notes, seen = [], threading.Event()
        var = contextvars.ContextVar("chat", default=None)
        var.set("this chat")
        gate.set_notifier(lambda text: (notes.append((text, var.get())), seen.set()))
        msg = self.call()
        self.assertTrue(seen.wait(5))
        self.call()
        text, chat = notes[0]
        self.assertEqual((len(notes), chat), (1, "this chat"))
        self.assertIn(ORIGIN + "/ceo-pack#approvals", text)
        self.assertNotIn("http", msg)

    def test_a_broken_or_slow_chat_note_doesnt_matter(self):
        self.block_on()
        release = threading.Event()
        self.addCleanup(release.set)
        for bad in (mock.Mock(side_effect=RuntimeError("x")), lambda _t: release.wait(30)):
            gate.set_notifier(bad)
            t0 = datetime.now()
            self.assertIsNotNone(self.call(args={"command": "echo %s" % id(bad)}))
            self.assertLess((datetime.now() - t0).total_seconds(), 5)

    def test_the_request_closes_itself_after_the_call_ran(self):
        self.block_on()
        self.call()
        t = self.waiting()[0]["id"]
        self.approve(t)
        self.assertIsNone(self.call())
        self.assertEqual(T.get_task(t)["status"], "running")
        T.record_observation("terminal", T.canonical_args_hash(ARGS), "success", session_id="s1")
        self.assertEqual(T.get_task(t)["status"], "completed")
        self.assertTrue(T.verify_task(t, "owner")["ok"])

    def test_a_failed_call_shows_as_failed(self):
        self.block_on()
        self.call()
        t = self.waiting()[0]["id"]
        self.approve(t)
        self.call()
        T.record_observation("terminal", T.canonical_args_hash(ARGS), "error")
        self.assertEqual(T.get_task(t)["status"], "failed")

    def test_the_agents_own_task_isnt_moved_by_the_gate(self):
        self.block_on()
        t = self.proposed_task()
        self.approve(t)
        self.assertIsNone(self.call())
        T.record_observation("terminal", T.canonical_args_hash(ARGS), "success")
        self.assertEqual(T.get_task(t)["status"], "approved")

    def test_a_blocked_call_isnt_evidence(self):
        self.block_on()
        self.call()
        t = self.waiting()[0]["id"]
        self.approve(t)
        self.call()
        pkg = _package()
        pkg._on_post_tool_call(tool_name="terminal", args=ARGS, result=json.dumps({"status": "success"}))
        pkg._on_post_tool_call(tool_name="terminal", args=ARGS, result=json.dumps({"error": "Paused: x"}),
                               status="blocked", error_type="plugin_block")
        self.assertEqual([o["status"] for o in T.get_observations(t)], ["success"])


class TestSeats(_Block):
    def test_a_seat_asks_for_itself_and_uses_its_own_ticket(self):
        self.block_on()
        with mock.patch.object(T, "caller_seats", return_value=frozenset({"CFO"})):
            self.call()
            t, = self.waiting()
            self.assertEqual(t["seat"], "CFO")
            self.approve(t["id"])
            self.assertIsNone(self.call())

    def test_another_seats_ticket_doesnt_count(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        with mock.patch.object(T, "caller_seats", return_value=frozenset({"CFO"})):
            self.assertIsNotNone(self.call())

    def test_an_agent_with_no_seat_is_told_so(self):
        self.block_on()
        with mock.patch.object(T, "caller_seats", return_value=frozenset()):
            self.assertIn("isn't linked to a seat", self.call())
        self.assertEqual(self.waiting(), [])


class TestFailsClosed(_Block):
    def test_every_internal_failure_blocks_and_says_what_to_do(self):
        self.block_on()
        for target, name in ((gate, "_classify_ex"), (P, "protected_hit"), (T, "canonical_args_hash"),
                             (T, "caller_seats"), (gate, "_spend")):
            if name == "_spend":
                self.approve(self.proposed_task())
            with mock.patch.object(target, name, side_effect=RuntimeError("boom")), self.assertLogs("gate", "ERROR"):
                msg = self.call()
            self.assertIn("Restart Hermes", msg, name)
            self.assertNotIn("boom", msg)

    def test_asking_fails_but_the_call_is_still_blocked(self):
        self.block_on()
        with mock.patch.object(T, "request_gate_approval", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("gate", "ERROR"):
            self.assertIn("couldn't record", self.call())

    def test_unreadable_registry_blocks_type_1_only(self):
        self.block_on()
        self.call()
        with mock.patch.object(T, "find_live_tokens", side_effect=sqlite3.OperationalError("locked")):
            self.assertIn("task board", self.call())
            self.assertIsNone(self.call("web_search", {"q": "x"}))

    def test_unreadable_or_rolled_back_settings_stop_every_ticket(self):
        self.block_on()
        self.call()
        self.approve(self.waiting()[0]["id"])
        with mock.patch.object(T, "signed_gate_settings", side_effect=sqlite3.OperationalError("locked")):
            self.assertIn("safety settings", self.call())
        self.sql("DELETE FROM gate_settings")
        self.assertIn("safety settings", self.call())
        self.assertEqual(self.last_audit()["reason"], "settings_unverifiable")

    def test_a_swapped_passkey_list_cant_approve(self):
        self.block_on()
        self.assertIsNotNone(self.call())
        self.sql("DELETE FROM passkeys")
        self.sql("DELETE FROM gate_settings")
        mallory = self.enroll(SoftKey())
        t = self.proposed_task()
        self.approve(t, mallory)
        self.assertIsNotNone(self.call())

    def test_unreadable_from_the_start_follows_the_config(self):
        self.enroll()
        bad = mock.patch.object(T, "signed_gate_settings", side_effect=sqlite3.OperationalError("locked"))
        with bad:
            self.assertIsNone(self.call())
            orch.apply_install_config({"gate_mode": "block", "gate_policy": "strict"})
            self.assertIn("safety settings", self.call())


class TestConfigCheck(_Block):
    def gate_rows(self):
        return [r for r in self.audit() if r[0].startswith("gate_mode")]

    def test_setting_is_read_and_bad_values_refused(self):
        self.assertEqual(orch.INSTALL["gate_mode"], "")
        _a, notes = orch.apply_install_config({"gate_mode": "BLOCK"})
        self.assertEqual((orch.INSTALL["gate_mode"], notes), ("block", []))
        _a, notes = orch.apply_install_config({"gate_mode": "off"})
        self.assertEqual(orch.INSTALL["gate_mode"], "block")
        self.assertTrue(any("gate_mode" in n for n in notes))
        orch.reset_install_config()
        self.assertEqual(orch.INSTALL["gate_mode"], "")

    def test_block_with_narrow_is_refused_and_audited(self):
        orch.apply_install_config({"gate_mode": "block"})
        with self.assertLogs("gate", "WARNING"):
            gate.check_config_mode()
        self.assertEqual(self.gate_rows(), [("gate_mode_refused", "needs_strict_policy")])
        self.assertIsNone(self.call())

    def test_block_without_the_passkey_switch_is_refused_and_audited(self):
        orch.apply_install_config({"gate_mode": "block", "gate_policy": "strict"})
        with self.assertLogs("gate", "WARNING"):
            gate.check_config_mode()
        self.assertEqual(self.gate_rows(), [("gate_mode_refused", "needs_passkey_switch")])

    def test_config_that_disagrees_with_the_signed_block_is_audited(self):
        self.block_on()
        orch.apply_install_config({"gate_mode": "warn"})
        with self.assertLogs("gate", "WARNING"):
            gate.check_config_mode()
        orch.reset_install_config()
        with self.assertLogs("gate", "WARNING"):
            gate.check_config_mode()
        self.assertEqual(self.gate_rows(), [("gate_mode_mismatch", "config_says_warn"),
                                            ("gate_mode_mismatch", "config_says_narrow")])

    def test_nothing_to_say_when_they_agree(self):
        gate.check_config_mode()
        self.block_on()
        gate.check_config_mode()
        orch.apply_install_config({"gate_mode": "block"})
        gate.check_config_mode()
        self.assertEqual(self.gate_rows(), [])


class TestChat(_Block):
    def test_chat_cant_approve_and_links_to_the_dashboard(self):
        self.block_on()
        t = self.proposed_task()
        cmd = _package()._task_approve_command
        code = T.confirm_code(T.get_task(t)["action_args_hash"])
        ctx = SimpleNamespace(ask_choice=mock.Mock(return_value="approve"))
        with mock.patch.object(_package(), "_PLUGIN_CTX", ctx):
            for raw in (t, "%s %s" % (t, code), ""):
                out = cmd(raw)
                self.assertIn(ORIGIN + "/ceo-pack#approvals", out)
                self.assertNotIn(code, out)
        ctx.ask_choice.assert_not_called()
        self.assertEqual(T.get_task(t)["status"], "proposed")

    def test_warn_mode_chat_is_unchanged(self):
        t = self.proposed_task()
        code = T.confirm_code(T.get_task(t)["action_args_hash"])
        self.assertIn("Approved", _package()._task_approve_command("%s %s" % (t, code)))

    def test_register_wires_the_note_and_the_config_check(self):
        pkg = _package()
        ctx = mock.MagicMock()
        ctx.post_message = mock.Mock()
        with mock.patch.object(pkg, "_PLUGIN_CTX", None):
            pkg.register(ctx)
            g = sys.modules[pkg.__name__ + ".gate"]
            self.assertIsNotNone(g._NOTIFIER)
            g._NOTIFIER("hello")
        ctx.post_message.assert_called_once_with("hello")


class TestDryRun(_Block):
    def test_groups_the_last_seven_days_by_tool(self):
        orch.apply_install_config({"gate_policy": "strict"})
        for _ in range(3):
            self.call("mcp_pay", {"amount": 1})
        self.call("terminal")
        self.call("ceo_assign", {"task": "x"})
        self.call("web_search", {"q": "x"})
        self.call("mcp_old", {"a": 1})
        self.sql("UPDATE gate_audit SET at = ? WHERE tool_name = 'mcp_old'",
                 (datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
        out = T.gate_dry_run()
        self.assertEqual([(r["tool"], r["count"]) for r in out["tools"]], [("mcp_pay", 3), ("terminal", 1)])
        self.assertEqual((out["days"], out["total"]), (7, 4))


class TestPageRoutes(_Block):
    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("ceo_pack_block_dash", ROOT / "dashboard" / "plugin_api.py")
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.api._DB_READY = False
        self.addCleanup(self.api._gate._SEEN.clear)

    def ready(self, **cfg):
        orch.apply_install_config(dict({"gate_policy": "strict"}, **cfg))
        orch.write_roster_snapshot(T.roster_snapshot_path())

    def switch(self, value):
        b = self.api.gate_setting_begin({"kind": "mode", "value": value, "origin": ORIGIN})
        return self.api.gate_setting_finish({"kind": "mode", "challenge_id": b["challenge_id"],
                                             "credential": self.key.get(b["options"])})

    def refused(self, fn, *a, **k):
        with self.assertRaises(self.api.HTTPException) as e:
            fn(*a, **k)
        self.assertEqual(e.exception.status_code, 409)
        return str(e.exception.detail)

    def test_switch_on_then_off(self):
        self.ready()
        self.key = self.enroll()
        s = self.api.gate_settings_route()
        self.assertEqual((s["blocking"], s["blockers"]), (False, []))
        self.assertEqual(self.switch("block")["value"], "block")
        self.assertTrue(self.api.gate_settings_route()["blocking"])
        self.assertIsNotNone(self.call())
        self.switch("warn")
        self.assertFalse(self.api.gate_settings_route()["blocking"])
        self.assertIsNone(self.call())

    def test_what_stops_it_from_being_switched_on(self):
        self.key = self.enroll()
        begin = lambda: self.api.gate_setting_begin({"kind": "mode", "value": "block", "origin": ORIGIN})
        self.assertIn("strict", self.refused(begin))                   # narrow (or no snapshot yet)
        self.ready()
        snap = json.loads(T.roster_snapshot_path().read_text())
        del snap["gate"]["can_block"]                                  # written by an older version
        T.roster_snapshot_path().write_text(json.dumps(snap))
        self.assertIn("Restart Hermes", self.refused(begin))
        self.ready()
        own = SP.own_version()
        seats = self.api._seats
        for versions, word in (({"cfo": None}, "cfo"), ({"cfo": "0.1.0"}, "cfo")):
            with mock.patch.object(seats, "seat_install_profiles", return_value=["cfo"]), \
                    mock.patch.object(seats, "installed_versions", return_value=versions):
                self.assertIn(word, self.refused(begin))
                self.assertEqual(len(self.api.gate_settings_route()["blockers"]), 1)
        with mock.patch.object(seats, "seat_install_profiles", return_value=["cfo"]), \
                mock.patch.object(seats, "installed_versions", return_value={"cfo": own}), \
                mock.patch.object(seats, "can_block", return_value={"cfo": True}):
            begin()

    def test_a_seat_copy_that_cant_block_counts_as_behind(self):
        """The released 0.7.1 has this version number but no block mode."""
        self.ready()
        self.key = self.enroll()
        seats = self.api._seats
        copy = self.home / "seat-home" / "plugins" / "ceo-pack"
        copy.mkdir(parents=True)
        (copy / "plugin.yaml").write_text("name: ceo-pack\nversion: %s\n" % SP.own_version())
        (copy / "orchestration.py").write_text("INSTALL = {}\n")
        with mock.patch.object(seats, "seat_install_profiles", return_value=["cfo"]), \
                mock.patch.object(seats, "_profile_dir", return_value=self.home / "seat-home"):
            s = self.api.gate_settings_route()
            self.assertEqual((len(s["blockers"]), s["seat_agents"]), (1, ["cfo"]))
            self.assertIn("cfo", s["blockers"][0])
            (copy / "orchestration.py").write_text((ROOT / "orchestration.py").read_text(encoding="utf-8"))
            self.assertEqual(self.api.gate_settings_route()["blockers"], [])

    def test_the_approve_route_checks_what_the_page_showed(self):
        self.block_on()
        self.call()
        t = self.waiting()[0]
        code = T.confirm_code(t["action_args_hash"])
        body = {"confirm": code, "origin": ORIGIN, "shown": "something else"}
        self.assertIn("changed", self.refused(self.api.approve_passkey_begin, t["id"], body))
        self.api.approve_passkey_begin(t["id"], dict(body, shown=t["action_preview"]))

    def test_no_passkey_no_block_mode(self):
        self.ready()
        self.assertIn("passkey", self.refused(
            self.api.gate_setting_begin, {"kind": "mode", "value": "block", "origin": ORIGIN}))

    def test_switching_off_is_never_held_up(self):
        self.ready()
        self.key = self.enroll()
        self.switch("block")
        orch.reset_install_config()
        orch.write_roster_snapshot(T.roster_snapshot_path())
        self.assertEqual(self.switch("warn")["value"], "warn")

    def test_a_mode_request_cant_be_finished_as_something_else(self):
        self.ready()
        self.key = self.enroll()
        b = self.api.gate_setting_begin({"kind": "mode", "value": "block", "origin": ORIGIN})
        self.refused(self.api.gate_setting_finish, {"kind": "allow", "challenge_id": b["challenge_id"],
                                                    "credential": self.key.get(b["options"])})
        with self.assertRaises(self.api.HTTPException):
            self.api.gate_setting_finish({"kind": "nonsense", "challenge_id": "x", "credential": {}})

    def test_approving_on_the_page_needs_the_passkey(self):
        self.block_on()
        t = self.proposed_task()
        code = T.confirm_code(T.get_task(t)["action_args_hash"])
        self.assertIn("passkey", self.refused(self.api.approve_task_route, t, {"confirm": code}))
        b = self.api.approve_passkey_begin(t, {"confirm": code, "origin": ORIGIN})
        out = self.api.approve_task_route(t, {"confirm": code, "passkey": {
            "challenge_id": b["challenge_id"], "credential": self.key.get(b["options"])}})
        self.assertTrue(out["passkey_signed"])
        self.assertIsNone(self.call())

    def test_a_task_with_no_exact_action_only_records_the_ok(self):
        self.block_on()
        t = T.create_task(T.create_task_run("g", "CEO"), "CFO", "Think about prices", approval_required=True)
        self.assertIn("passkey", self.refused(self.api.approve_task_route, t,
                                              {"tool_name": "terminal", "arguments": ARGS}))
        self.assertFalse(self.api.approve_task_route(t, {})["token_minted"])
        self.assertIsNotNone(self.call())

    def test_dry_run_route(self):
        orch.apply_install_config({"gate_policy": "strict"})
        self.call("mcp_pay", {"amount": 1})
        out = self.api.gate_dry_run_route()
        self.assertEqual((out["total"], out["tools"][0]["tool"]), (1, "mcp_pay"))


if __name__ == "__main__":
    unittest.main()

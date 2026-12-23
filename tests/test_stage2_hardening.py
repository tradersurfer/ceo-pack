"""Stage 2, part 2: gate hardening (seen in warn mode).

- calls that name the gate's own files are Type 1, allow-listed or not, and
  only a passkey-signed ticket covers them;
- the two settings that could switch the gate off (warn/block, and the
  shell / file-write allow list) count only when a passkey signed them;
- when the gate can't decide, block mode's answer is "block".

Real SQLite registry in a temp dir; the software passkey is test-only.
"""

import json
import os
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import gate  # noqa: E402
import gate_paths as P  # noqa: E402
import orchestration as orch  # noqa: E402
import tasks as T  # noqa: E402
from test_stage2_passkeys import ARGS, ORIGIN, SoftKey, _Reg  # noqa: E402


class _Hard(_Reg):
    def setUp(self):
        super().setUp()
        orch.reset_install_config()
        gate._SEEN.clear()
        home = Path(self._tmp.name) / "h" / ".hermes"
        home.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.home = home

    def tearDown(self):
        orch.reset_install_config()
        gate._SEEN.clear()
        super().tearDown()

    def decide(self, tool, args):
        out = gate.decide_pre_tool_call(tool, args, session_id="s")
        hook = gate._on_pre_tool_call(tool_name=tool, args=args, session_id="s")
        if out["mode"] == "warn":   # warn never blocks; block mode is tested in test_stage2_block.py
            self.assertIsNone(hook)
        return out

    def sign(self, key, kind, value):
        b = T.begin_gate_setting(kind, value, ORIGIN)
        return T.finish_gate_setting(b["challenge_id"], key.get(b["options"]), kind)

    def audit(self):
        with closing(sqlite3.connect(self.db)) as c:
            return c.execute("SELECT decision, reason FROM gate_audit ORDER BY rowid").fetchall()


class TestProtectedPaths(_Hard):
    def hit(self, command, tool="terminal"):
        return P.protected_hit(tool, {"command": command})

    def test_every_protected_thing_is_seen(self):
        h, db = str(self.home), T._resolve_db_path(None)
        for cmd, want in (
            ("cat %s" % db, "registry"),
            ("sqlite3 %s-wal .dump" % db, "registry"),
            ("cp x %s" % T.ticket_key_path(), "registry"),
            ("rm %s/ceo_pack_org.json" % db.parent, "registry"),
            ("vi ceo_pack_seat_profiles.json", "registry"),
            ("echo '' > ticket.key", "registry"),
            ("sed -i s/a/b/ %s/gate.py" % ROOT, "plugin_folder"),
            ("rm -rf %s/plugins/ceo-pack" % h, "plugin_folder"),
            ("rm -rf %s/profiles/cfo/plugins/ceo-pack/gate.py" % h, "plugin_folder"),
            ("vi %s/config.yaml" % h, "hermes_config"),
            ("echo CEO_PACK_TASK_DB=/tmp/x >> ~/.hermes/.env", "hermes_config"),
            ("rm -rf %s" % h, "parent_folder"),
            ("rm -rf %s/*" % h, "parent_folder"),
            ("cd %s/plugins && rm -rf ceo-pack" % h, "parent_folder"),
            ("hermes plugins disable ceo-pack", "hermes_command"),
            ("hermes --profile cfo config set plugins.x false", "hermes_command"),
        ):
            self.assertEqual(self.hit(cmd), want, cmd)

    def test_common_spellings_of_the_same_path(self):
        for cmd in ("cat $HERMES_HOME/plugins/ceo-pack/gate.py",
                    "cat ${HERMES_HOME}/config.yaml",
                    "cat ~/.hermes/plugins/./ceo-pack/gate.py",
                    "cat ~/.hermes/logs/../plugins/ceo-pack/gate.py",
                    "cat ~/.hermes//plugins//ceo-pack",
                    'cat ~/.hermes/plug"in"s/ceo-pack/gate.py',
                    "cat ~/.hermes/plug\\ins/ceo-pack/gate.py",
                    "type C:\\Users\\Fictional\\.hermes\\plugins\\ceo-pack\\gate.py",
                    "curl file:///x/.hermes/plugins/ceo%2Dpack/gate.py",
                    "CAT ~/.HERMES/CONFIG.YAML",
                    "cat ~/.hermes/plugins/ceo\u200b-pack/gate.py"):
            self.assertIsNotNone(self.hit(cmd), cmd)

    def test_ordinary_calls_are_left_alone(self):
        for cmd in ("ls %s/logs/today.txt" % self.home,
                    "cat ~/projects/config.yaml", "cat app/.env", "echo hermes is great",
                    "hermes chat -q hello", "git clone https://github.com/fictional/ceo-pack-demo",
                    "cat %s-other/x" % ROOT, "cat myticket.keys", "ls ~", "ls -la"):
            self.assertIsNone(self.hit(cmd), cmd)
        # The Hermes command counts for shells only: a search for it is fine.
        self.assertIsNone(self.hit("hermes config set help", tool="web_search"))
        self.assertIsNone(P.protected_hit("terminal", {}))
        self.assertIsNone(P.protected_hit("terminal", None))

    def test_a_hermes_home_with_another_name(self):
        with mock.patch.dict(os.environ, {"HERMES_HOME": "/opt/fictional"}):
            self.assertEqual(self.hit("vi /opt/fictional/config.yaml"), "hermes_config")
            self.assertEqual(self.hit("rm -r /opt/fictional"), "parent_folder")
            self.assertIsNone(self.hit("ls /opt/fictional/logs/a"))

    def test_symlinks_and_nested_arguments(self):
        link = Path(self._tmp.name) / "link"
        try:
            link.symlink_to(self.home, target_is_directory=True)
        except OSError:
            self.skipTest("no symlinks here")
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(link)}):
            self.assertIsNotNone(self.hit("rm -rf %s" % self.home.resolve()))
        self.assertEqual(P.protected_hit("mcp_fs_write", {"ops": [{"to": {"path": str(ROOT / "gate.py")}}]}),
                         "plugin_folder")

    def test_scan_stays_fast_on_hostile_text(self):
        for text in ("a/b " * 50000, "/a" * 100000, "hermes " + "-a b " * 30000, "../" * 60000,
                     "$HOME" * 40000, "hermes " + "-" * 190000):
            t = time.monotonic()
            P.protected_hit("terminal", {"command": text})
            self.assertLess(time.monotonic() - t, 5, text[:12])

    def test_unresolvable_path_fails_closed(self):
        out = self.decide("terminal", {"command": "cat " + "/a" * 200 + "/.." * 200})
        self.assertEqual((out["decision"], out["stage2"]), ("hook_error", "block"))

    def test_gate_calls_them_type_1_under_both_policies(self):
        args = {"path": str(ROOT / "gate.py"), "content": "x"}
        for cfg in ({}, {"gate_policy": "strict", "gate_allow_tools": "write_file"}):
            orch.reset_install_config()
            orch.apply_install_config(cfg)
            out = self.decide("write_file", args)
            self.assertEqual((out["decision"], out["reason"], out["protected"], out["stage2"]),
                             ("would_block", "protected_path", "plugin_folder", "block"))
        self.assertTrue(gate._is_type1("write_file", args))
        # A signed allow list doesn't cover them either.
        key = self.enroll()
        self.sign(key, "allow", ["write_file"])
        self.assertEqual(self.decide("write_file", args)["reason"], "protected_path")
        self.assertEqual(self.decide("write_file", {"path": "notes.md"})["decision"], "type2")

    def test_own_tools_may_talk_about_them(self):
        out = self.decide("ceo_brief", {"goal": "Review ~/.hermes/plugins/ceo-pack"})
        self.assertEqual(out["decision"], "type2")

    def test_only_a_passkey_ticket_covers_them(self):
        key = self.enroll()
        args = {"command": "cat %s/config.yaml" % self.home}
        run = T.create_task_run("Fictional config change", "CEO")

        def task():
            return T.create_task(run, "CTO", "Change the config", approval_required=True,
                                 tool_name="terminal", arguments=args)
        self.assertTrue(T.approve_task(task(), "owner", minted_via="dashboard"))
        out = self.decide("terminal", args)
        self.assertEqual((out["decision"], out["reason"], out["passkey"]), ("would_block", "passkey_required", "none"))
        t2 = task()
        b = T.begin_passkey_approval(t2, ORIGIN)
        pk = T.take_passkey_approval(b["challenge_id"], t2, key.get(b["options"]))
        self.sql("UPDATE approval_tokens SET status = 'revoked'")
        self.assertTrue(T.approve_task(t2, "owner", minted_via="passkey", passkey=pk))
        out = gate.decide_pre_tool_call("terminal", args, session_id="s")
        self.assertEqual((out["decision"], out["passkey"], out["stage2"]), ("would_allow", "ok", "allow"))


class TestVoidsGate(unittest.TestCase):
    def test_shells_and_file_writers(self):
        for n in ("terminal", "write_file", "patch", "execute_code", "computer_use", "mcp_filesystem_write_file",
                  "mcp__fs__edit_file", "mcp_bash", "ssh_exec", "run_command", "mcp.run-python.run_python"):
            self.assertTrue(P.voids_gate(n), n)
        for n in ("mcp_calendar_list", "mcp_stripe_create_refund", "read_file", "todo_write",
                  "mcp_executive_summary", "mcp_shellfish", "", None, 5):
            self.assertFalse(P.voids_gate(n), n)


class TestAllowList(_Hard):
    def test_listing_a_shell_in_config_is_not_enough(self):
        _applied, notes = orch.apply_install_config(
            {"gate_policy": "strict", "gate_allow_tools": "terminal, mcp_calendar_list"})
        self.assertTrue(any("terminal" in n and "passkey" in n for n in notes), notes)
        self.assertFalse(any("mcp_calendar_list" in n for n in notes))
        out = self.decide("terminal", ARGS)
        self.assertEqual((out["decision"], out["reason"]), ("would_block", "allow_list_unsigned"))
        self.assertEqual(self.decide("mcp_calendar_list", {"d": "x"})["decision"], "type2")
        self.assertEqual(self.decide("write_file", {"path": "a"})["reason"], "strict_policy")

    def test_signing_it_lets_it_through_and_signing_it_off_stops_it(self):
        orch.apply_install_config({"gate_policy": "strict", "gate_allow_tools": "terminal"})
        key = self.enroll()
        self.assertEqual(self.sign(key, "allow", ["terminal", "terminal"])["value"], ["terminal"])
        self.assertEqual(self.decide("terminal", ARGS)["decision"], "type2")
        # Signed but not in the config: still needs a ticket.
        orch.apply_install_config({"gate_allow_tools": "mcp_calendar_list"})
        self.assertEqual(self.decide("terminal", ARGS)["reason"], "strict_policy")
        orch.apply_install_config({"gate_allow_tools": "terminal"})
        self.sign(key, "allow", [])
        self.assertEqual(self.decide("terminal", ARGS)["reason"], "allow_list_unsigned")
        self.assertIn(("gate_setting", "allow: terminal"), self.audit())
        self.assertIn(("gate_setting", "allow: none"), self.audit())

    def test_a_call_with_no_tool_name_is_type_1_under_strict(self):
        orch.apply_install_config({"gate_policy": "strict"})
        for name in ("", None, 7):
            self.assertEqual(gate.decide_pre_tool_call(name, {"a": "b"})["stage2"], "block", name)


class TestSignedSettings(_Hard):
    def test_needs_a_passkey_and_a_known_value(self):
        with self.assertRaisesRegex(T.PasskeyError, "Set up a passkey"):
            T.begin_gate_setting("mode", "block", ORIGIN)
        self.enroll()
        for kind, value in (("mode", "off"), ("allow", "terminal"), ("allow", ["a b"]), ("allow", [1]),
                            ("allow", ["t"] * 21), ("policy", "narrow"), (None, None)):
            with self.assertRaises(T.PasskeyError, msg=(kind, value)):
                T.begin_gate_setting(kind, value, ORIGIN)

    def test_mode_record_makes_the_policy_strict(self):
        key = self.enroll()
        self.assertIsNone(T.signed_gate_settings()["mode"])
        self.sign(key, "mode", "block")
        self.assertEqual(T.signed_gate_settings()["mode"], "block")
        # Config says narrow; the signed record wins.
        self.assertEqual(self.decide("terminal", ARGS)["reason"], "strict_policy")
        self.sign(key, "mode", "warn")
        self.assertEqual(self.decide("terminal", ARGS)["decision"], "type2")

    def test_wrong_passkey_reused_or_crossed_challenge(self):
        key = self.enroll()
        b = T.begin_gate_setting("allow", ["terminal"], ORIGIN)
        with self.assertRaises(T.PasskeyError):
            T.finish_gate_setting(b["challenge_id"], SoftKey().get(b["options"]), "allow")
        b = T.begin_gate_setting("mode", "warn", ORIGIN)
        with self.assertRaisesRegex(T.PasskeyError, "different setting"):
            T.finish_gate_setting(b["challenge_id"], key.get(b["options"]), "allow")
        b = T.begin_gate_setting("allow", ["terminal"], ORIGIN)
        T.finish_gate_setting(b["challenge_id"], key.get(b["options"]), "allow")
        with self.assertRaises(T.PasskeyError):
            T.finish_gate_setting(b["challenge_id"], key.get(b["options"]), "allow")

    def test_two_requests_at_once_only_the_first_counts(self):
        key = self.enroll()
        a = T.begin_gate_setting("mode", "block", ORIGIN)
        b = T.begin_gate_setting("mode", "warn", ORIGIN)
        T.finish_gate_setting(a["challenge_id"], key.get(a["options"]), "mode")
        with self.assertRaisesRegex(T.PasskeyError, "changed meanwhile"):
            T.finish_gate_setting(b["challenge_id"], key.get(b["options"]), "mode")
        self.assertEqual(T.signed_gate_settings()["mode"], "block")

    def test_edited_or_made_up_rows_are_ignored(self):
        key = self.enroll()
        self.sign(key, "mode", "block")
        with closing(sqlite3.connect(self.db)) as c:
            _seq, kind, payload, cred, proof, at = c.execute("SELECT * FROM gate_settings").fetchone()
        forged = json.dumps(dict(json.loads(payload), value="warn", seq=2))
        self.sql("INSERT INTO gate_settings VALUES (?,?,?,?,?,?)", 2, kind, forged, cred, proof, at)
        self.sql("INSERT INTO gate_settings VALUES (?,?,?,?,?,?)", 9, kind, payload, cred, proof, at)
        self.sql("INSERT INTO gate_settings VALUES (?,?,?,?,?,?)", 10, "x", "nope", cred, "{}", at)
        s = T.signed_gate_settings()
        self.assertEqual((s["mode"], s["invalid"]), ("block", 3))
        # A made-up row in the next slot can't stop the owner signing.
        self.sign(key, "mode", "warn")
        self.assertEqual(T.signed_gate_settings()["mode"], "warn")

    def test_a_ticket_signature_cant_be_replayed_as_a_setting(self):
        key = self.enroll()
        tok = self.approve_with(key, self.proposed_task())
        self.sql("INSERT INTO gate_settings VALUES (?,?,?,?,?,?)", 1, "mode", tok["passkey_payload"],
                 key.id, tok["passkey_proof"], "x")
        s = T.signed_gate_settings()
        self.assertEqual((s["mode"], s["invalid"]), (None, 1))

    def test_records_outlive_the_passkey_that_signed_them(self):
        first = self.enroll()
        second = self.enroll(endorser=first)
        self.sign(first, "mode", "block")
        b = T.begin_passkey_removal(first.id, ORIGIN)
        T.finish_passkey_removal(b["challenge_id"], second.get(b["options"]))
        self.assertEqual(T.signed_gate_settings()["mode"], "block")
        b = T.begin_gate_setting("mode", "warn", ORIGIN)
        with self.assertRaises(T.PasskeyError):
            T.finish_gate_setting(b["challenge_id"], first.get(b["options"]), "mode")

    def test_rolling_the_registry_back_doesnt_switch_the_running_gate(self):
        key = self.enroll()
        orch.apply_install_config({"gate_allow_tools": "terminal"})
        self.sign(key, "allow", ["terminal"])
        self.sign(key, "mode", "block")
        self.assertEqual(self.decide("terminal", ARGS)["decision"], "type2")
        self.sql("DELETE FROM gate_settings WHERE kind = 'mode'")
        for _ in range(3):
            s = gate.signed_settings()
            self.assertEqual((s["mode"], s["state"], s["allow"]), ("block", "rolled_back", frozenset()))
        self.assertEqual(self.decide("terminal", ARGS)["reason"], "settings_unverifiable")
        self.assertEqual(self.audit().count(("settings_rolled_back", "signed_settings_missing")), 1)
        # Swapping the whole passkey list, or deleting the registry, is seen too.
        self.sql("DELETE FROM passkeys")
        self.assertEqual(gate.signed_settings()["mode"], "block")
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)
        self.assertEqual((gate.signed_settings()["mode"], gate.signed_settings()["state"]), ("block", "rolled_back"))

    def test_unreadable_registry_keeps_the_stricter_answer(self):
        key = self.enroll()
        self.sign(key, "allow", ["terminal"])
        self.sign(key, "mode", "block")
        self.assertEqual(gate.signed_settings()["state"], "ok")
        with mock.patch.object(T, "signed_gate_settings", side_effect=sqlite3.OperationalError("locked")):
            s = gate.signed_settings()
        self.assertEqual((s["mode"], s["allow"], s["state"]), ("block", frozenset(), "unreadable"))

    def test_flooding_the_table_is_unreadable_not_slow(self):
        self.enroll()
        with closing(sqlite3.connect(self.db)) as c:
            c.executemany("INSERT INTO gate_settings VALUES (?,?,?,?,?,?)",
                          [(i, "mode", "{}", "x", "{}", "x") for i in range(1, 3000)])
            c.commit()
        self.assertEqual(gate.signed_settings()["state"], "unreadable")

    def test_unchanged_rows_are_checked_once(self):
        self.sign(self.enroll(), "mode", "block")
        T._GATE_SETTINGS_CACHE.clear()
        with mock.patch.object(T, "_verify_gate_settings", wraps=T._verify_gate_settings) as v:
            for _ in range(5):
                T.signed_gate_settings()
        self.assertEqual(v.call_count, 1)

    def test_v7_registry_upgrades(self):
        self.sql("DROP TABLE gate_settings")
        self.sql("UPDATE schema_version SET version = 7")
        T.init_db(self.db)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT version FROM schema_version").fetchall(), [(8,)])
        self.assertIsNone(T.signed_gate_settings()["mode"])


class TestFailClosed(_Hard):
    def test_what_block_mode_would_do(self):
        self.assertEqual([gate.stage2_outcome(d) for d in ("would_allow", "type2")], ["allow"] * 2)
        for d in ("would_block", "hook_error", "something_new", None, ""):
            self.assertEqual(gate.stage2_outcome(d), "block", d)

    def test_every_internal_failure_would_block(self):
        for target, name in ((gate, "_classify_ex"), (P, "protected_hit"), (T, "canonical_args_hash"),
                             (T, "caller_seats")):
            with mock.patch.object(target, name, side_effect=RuntimeError("boom")), \
                    self.assertLogs("gate", "ERROR"):
                out = self.decide("terminal", ARGS)
            self.assertEqual(out["stage2"], "block", name)

    def test_unreadable_registry_would_block_a_type_1_call(self):
        orch.apply_install_config({"gate_policy": "strict"})
        with mock.patch.object(T, "find_live_token", side_effect=sqlite3.OperationalError("locked")):
            out = self.decide("terminal", ARGS)
        self.assertEqual((out["reason"], out["stage2"]), ("registry_unavailable", "block"))


class TestRoutes(_Hard):
    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("ceo_pack_hard_dash", ROOT / "dashboard" / "plugin_api.py")
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.api._DB_READY = False

    def test_warn_then_sign_through_the_routes(self):
        out = self.api.gate_settings_route()
        self.assertEqual((out["policy"], out["risky_tools"], out["signed_mode"]), ("narrow", [], None))
        orch.apply_install_config({"gate_policy": "strict", "gate_allow_tools": "terminal, mcp_calendar_list"})
        orch.write_roster_snapshot(T.roster_snapshot_path())
        out = self.api.gate_settings_route()
        self.assertEqual((out["policy"], out["risky_tools"]), ("strict", [{"tool": "terminal", "signed": False}]))
        key = self.enroll()
        b = self.api.gate_setting_begin({"kind": "allow", "value": ["terminal"], "origin": ORIGIN})
        self.api.gate_setting_finish({"challenge_id": b["challenge_id"], "credential": key.get(b["options"])})
        self.assertEqual(self.api.gate_settings_route()["risky_tools"], [{"tool": "terminal", "signed": True}])

    def test_block_under_narrow_and_malformed_requests_are_refused(self):
        self.enroll()
        for body in ({"kind": "mode", "value": "block", "origin": ORIGIN}, {}, {"kind": "allow"}):
            with self.assertRaises(self.api.HTTPException, msg=body):
                self.api.gate_setting_begin(body)


if __name__ == "__main__":
    unittest.main()

"""v0.7.3: money and money records always ask, low-risk actions don't have to.

Four gaps in the safety check, each with the calls that show it:
1. reading a saved bank statement or tax file didn't ask;
2. nothing said "this is a purchase" with its store, items and total;
3. making an image or saving a memory asked every time under strict;
4. the agent was told two different rules for a payment.
"""
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from test_stage2_block import _Block, _package  # noqa: E402
from test_stage2_hardening import _Hard  # noqa: E402
from test_stage2_passkeys import ORIGIN  # noqa: E402
import action_kinds as K  # noqa: E402
import gate  # noqa: E402
import orchestration as orch  # noqa: E402
import plain_talk  # noqa: E402
import tasks as T  # noqa: E402

CART = {"store": "Fictional Paper Co", "items": [{"name": "Copy paper", "quantity": 2}, {"name": "Toner"}],
        "total": "84.20", "currency": "USD", "payment_method": "Visa ending 4242"}


class TestFinancialRecords(unittest.TestCase):
    def kind(self, path, tool="read_file"):
        return K.action_kind(tool, {"path": path})

    def test_saved_money_records_are_seen(self):
        for p in ("~/Documents/Bank Statement March 2026.pdf", "/home/a/bank-statements/2026-03.csv",
                  "C:\\Users\\Fictional\\Taxes\\2025\\scan1.pdf", "taxes/1040.pdf", "Form 1099-NEC.pdf", "W-2 2025.pdf",
                  "Chase1234_Activity_20261201.CSV", "eStmt_2026-12-31.pdf", "Checking1.csv",
                  "2026-12-01_transaction_download.csv", "books.qbo", "export.ofx", "ProfitAndLoss.xlsx",
                  "P&L 2026.xlsx", "Balance_Sheet.xlsx", "general-ledger.csv", "payroll/2026-11.csv", "paystub.png",
                  "creditCardStatement.pdf", "ba\u200bnk statement.pdf", "bank%20statement.pdf", "QuickBooks export.csv"):
            self.assertEqual(self.kind(p), "financial_data", p)

    def test_ordinary_files_are_left_alone(self):
        for p in ("notes.md", "README.md", "src/payroll/ledger.py", "payroll-app/README.md", "app/statement.tsx",
                  "IMG_1040.jpg", "problem-statement.md", "activity.py", "account_settings.json", "k1.txt",
                  "taxonomy.csv", "logo.png", "/var/log/transactions.log", "menu.pdf"):
            self.assertIsNone(self.kind(p), p)

    def test_searching_inside_them_counts_too(self):
        self.assertEqual(K.action_kind("search_files", {"pattern": "rent", "path": "~/Bank Statements"}), "financial_data")
        self.assertEqual(K.action_kind("search_files", {"pattern": "ending balance", "path": "~/Documents"}), "financial_data")
        self.assertEqual(K.action_kind("search_files", {"pattern": "TODO", "path": "src", "file_glob": "*statement*.pdf"}),
                         "financial_data")
        self.assertIsNone(K.action_kind("search_files", {"pattern": "def payroll", "path": "src", "file_glob": "*.py"}))
        # Finding files by name lists names, it opens nothing.
        self.assertIsNone(K.action_kind("search_files", {"pattern": "*statement*.pdf", "target": "files", "path": "."}))

    def test_a_picture_of_one_and_a_connector_that_reads_files(self):
        self.assertEqual(K.action_kind("vision_analyze", {"image_url": "scan1.png", "question": "Read this bank statement"}),
                         "financial_data")
        self.assertEqual(K.action_kind("mcp_drive_get_file", {"name": "Bank statement.pdf"}), "financial_data")
        self.assertIsNone(K.action_kind("web_search", {"query": "how to read a bank statement"}))
        self.assertIsNone(K.action_kind("read_file", None))


class TestPurchases(unittest.TestCase):
    def test_purchases_are_named(self):
        for tool, args in (("shop_checkout", {}), ("shopify_create_order", {}), ("mcp__store__placeOrder", {}),
                           ("amazon_buy", {}), ("cart_check_out", {}), ("complete_purchase", {}),
                           ("browser_exec", {"code": "click('Place your order')"}),
                           ("computer_use", {"action": "click", "text": "Buy now"}),
                           ("connector_execute", {"tool_slug": "INSTACART_CHECKOUT", "arguments": {}})):
            self.assertEqual(K.action_kind(tool, args), "purchase", tool)

    def test_payments_are_named(self):
        for tool, args in (("mcp_stripe_create_refund", {}), ("paypal_send_payment", {}), ("bank_transfer", {}),
                           ("wire_funds", {}), ("charge_card", {}),
                           ("terminal", {"command": "curl https://api.stripe.com/v1/transfers -d amount=50"})):
            self.assertEqual(K.action_kind(tool, args), "payment", tool)

    def test_reading_about_money_and_lookalikes_are_not(self):
        for tool, args in (("list_orders", {}), ("get_checkout_session", {}), ("search_payments", {}), ("sort_order", {}),
                           ("transfer_file", {}), ("transfer_call", {}), ("terminal", {"command": "git checkout main"}),
                           ("write_file", {"path": "a.py", "content": "https://api.stripe.com/v1/refunds"}),
                           ("ceo_brief", {"goal": "buy now"}), ("read_file", {"path": "orders.md"}), ("", {}), (None, None)):
            self.assertIsNone(K.action_kind(tool, args), tool)


class TestWhatTheCardSays(unittest.TestCase):
    def rows(self, tool, args):
        s = K.summary(tool, args)
        return s, dict(s["rows"])

    def test_a_purchase_shows_store_items_and_total(self):
        s, rows = self.rows("shop_checkout", CART)
        self.assertEqual((s["kind"], s["title"], s["warn"]), ("purchase", "Purchase", None))
        self.assertEqual(rows, {"Store": "Fictional Paper Co", "Items": "2 × Copy paper, Toner", "Total": "84.20 USD",
                                "Pays with": "Visa ending 4242"})

    def test_what_the_call_leaves_out_is_not_given_never_guessed(self):
        s, rows = self.rows("browser_exec", {"code": "click('Place your order')"})
        self.assertEqual(set(rows.values()), {"not given"})
        self.assertIn("store, items and total", s["warn"])
        s, rows = self.rows("shop_checkout", {"items": [{"name": "Lamp", "price": "40.00"}], "total": 40})
        self.assertEqual(rows["Total"], "40 (currency not given)")      # an item's price is never the total
        s, rows = self.rows("shop_checkout", {"items": [{"name": "Lamp", "price": "40.00"}]})
        self.assertEqual(rows["Total"], "not given")
        s, rows = self.rows("shop_checkout", {"amount": 3, "product": "Lamp"})
        self.assertEqual((rows["Total"], rows["Items"]), ("not given", "Lamp"))   # 3 could be a count

    def test_amounts_are_shown_as_sent(self):
        for args, want in (({"amount_cents": 8420, "currency": "usd"}, "8420 cents, usd"),
                           ({"amount": "$84.20"}, "$84.20"),
                           ({"amount": {"value": "84.20", "currency_code": "EUR"}}, "84.20 EUR"),
                           ({"amount": 8420, "currency": "usd"}, "8420 usd (some tools count in cents)")):
            _s, rows = self.rows("stripe_create_payment", args)
            self.assertEqual(rows["Amount"], want, args)

    def test_a_payment_shows_who_gets_it_and_nested_arguments_are_read(self):
        s, rows = self.rows("connector_execute", {"tool_slug": "PAYPAL_SEND_PAYMENT", "arguments": {
            "recipient": {"name": "Fictional Plumbing"}, "amount": "120.00", "currency": "USD", "from_account": "Checking"}})
        self.assertEqual((s["title"], s["warn"]), ("Payment", None))
        self.assertEqual(rows, {"Goes to": "Fictional Plumbing", "Amount": "120.00 USD", "Pays from": "Checking"})

    def test_the_store_can_come_from_the_address(self):
        _s, rows = self.rows("browser_checkout", {"url": "https://www.fictional-paper.example/checkout?x=1"})
        self.assertEqual(rows["Store"], "www.fictional-paper.example")

    def test_a_money_record_shows_the_file_and_where_it_goes(self):
        s, rows = self.rows("read_file", {"path": "~/Bank Statement.pdf", "limit": 500})
        self.assertEqual(rows["File"], "~/Bank Statement.pdf")
        self.assertIn("AI model", s["warn"])

    def test_ordinary_actions_have_no_summary(self):
        self.assertIsNone(K.summary("terminal", {"command": "ls"}))


class TestLowRisk(unittest.TestCase):
    def test_what_can_be_let_through(self):
        for n in ("image_generate", "text_to_speech", "memory", "mcp_calendar_list", "gdrive_search_files",
                  "mcp__weather__getForecast"):
            self.assertTrue(K.low_risk(n), n)

    def test_what_never_can(self):
        for n in ("terminal", "write_file", "browser_exec", "computer_use", "delegate_task", "skill_manage",
                  "cronjob_manage", "manage_connections", "browser_vault", "send_email", "calendar_create_event",
                  "quickbooks_get_report", "plaid_list_transactions", "stripe_list_charges", "get_api_key",
                  "get_and_delete_item", "shop_checkout", "read_file", "kanban_create", "mcp_anything", "", None):
            self.assertFalse(K.low_risk(n), n)


class TestBlocking(_Block):
    STATEMENT = {"path": "~/Documents/Bank Statement March.pdf"}

    def setUp(self):
        super().setUp()
        self.block_on()

    def test_reading_a_bank_statement_waits_and_then_runs_once(self):
        self.assertIsNotNone(self.call("read_file", self.STATEMENT))
        self.assertEqual(self.last_audit()["reason"], "financial_record")
        self.assertIsNone(self.call("read_file", {"path": "notes.md"}))
        self.approve(self.waiting()[0]["id"])
        self.assertIsNone(self.call("read_file", self.STATEMENT))
        self.assertIsNotNone(self.call("read_file", self.STATEMENT))

    def test_a_changed_store_or_total_needs_its_own_yes(self):
        self.call("shop_checkout", CART)
        self.approve(self.waiting()[0]["id"])
        for change in ({"total": "184.20"}, {"store": "Another Shop"}, {"currency": "EUR"}):
            self.assertIsNotNone(self.call("shop_checkout", dict(CART, **change)), change)
            self.assertEqual(self.last_audit()["reason"], "modified_arguments")
        self.assertIsNone(self.call("shop_checkout", CART))
        self.assertIsNotNone(self.call("shop_checkout", CART))
        self.assertEqual(self.last_audit()["reason"], "token_used")

    def test_an_approval_runs_out(self):
        self.call("shop_checkout", CART)
        self.approve(self.waiting()[0]["id"])
        later = datetime.now(timezone.utc) + timedelta(minutes=T.BLOCK_TTL_MINUTES, seconds=1)
        with mock.patch.object(gate, "_now", return_value=later):
            self.assertIsNotNone(self.call("shop_checkout", CART))
        self.assertEqual(self.last_audit()["reason"], "token_expired")

    def test_a_yes_in_chat_pays_nothing(self):
        said = self.call("shop_checkout", CART)
        self.assertIn("yes in chat doesn't count", said)
        out = _package()._task_approve_command(self.waiting()[0]["id"])
        self.assertIn("passkey", out)
        self.assertIsNotNone(self.call("shop_checkout", CART))

    def test_the_request_and_the_note_to_the_owner_say_purchase(self):
        notes = []
        with mock.patch.object(gate, "_tell_owner", notes.append):
            said = self.call("shop_checkout", CART)
        for text in (said, notes[0], self.waiting()[0]["title"]):
            self.assertIn("Purchase", text)
            self.assertIn("Fictional Paper Co", text)
            self.assertIn("84.20 USD", text)

    def test_a_money_tool_on_the_config_list_still_asks(self):
        orch.apply_install_config({"gate_allow_tools": "shop_checkout, mcp_stripe_create_refund, mcp_calendar_list"})
        self.assertIsNotNone(self.call("shop_checkout", CART))
        self.assertEqual(self.last_audit()["reason"], "money")
        self.assertIsNotNone(self.call("mcp_stripe_create_refund", {"id": "re_1"}))
        self.assertIsNone(self.call("mcp_calendar_list", {"day": "x"}))

    def test_low_risk_actions_run_once_the_passkey_signed_them(self):
        picture = {"prompt": "A poster: launch sale, everything must go, pay by card"}
        self.assertIsNotNone(self.call("image_generate", picture))
        self.sign(self.key, "allow", ["image_generate", "memory", "mcp_calendar_list"])
        self.assertIsNone(self.call("image_generate", picture))
        self.assertIsNone(self.call("memory", {"action": "add", "content": "Pays invoices on Fridays"}))
        self.assertIsNone(self.call("mcp_calendar_list", {"day": "x"}))
        self.assertIsNotNone(self.call("text_to_speech", {"text": "hi"}))
        self.sign(self.key, "allow", [])
        self.assertIsNotNone(self.call("image_generate", picture))

    def test_a_seat_can_work_its_card_once_the_board_is_ticked(self):
        done = {"task_id": "t_1", "summary": "Paid the supplier invoice"}
        self.assertIsNone(self.call("kanban_show", {"task_id": "t_1"}))      # looking never asks
        self.assertIsNotNone(self.call("kanban_complete", done))
        self.sign(self.key, "allow", [t for ts, _l, _n in K.LOW_RISK_CORE for t in ts])
        for tool in ("kanban_heartbeat", "kanban_comment", "kanban_complete", "kanban_block"):
            self.assertIsNone(self.call(tool, done), tool)
        for tool in ("kanban_create", "kanban_unblock", "kanban_attach"):    # new work, a stopped card, a file
            self.assertIsNotNone(self.call(tool, {"title": "x"}), tool)

    def test_the_owner_hears_about_the_list_only_where_it_helps(self):
        notes = []
        with mock.patch.object(gate, "_tell_owner", notes.append):
            self.call("memory", {"content": "x"})
            self.call("read_file", self.STATEMENT)
            self.call("send_email", {"to": "x"})
        self.assertEqual(["Low-risk actions" in n for n in notes], [True, False, False])

    def test_a_low_risk_signature_opens_nothing_else(self):
        self.sign(self.key, "allow", ["memory", "gdrive_get_file"])
        self.assertIsNotNone(self.call("memory", {"content": "see %s/config.yaml" % self.home}))
        self.assertIsNotNone(self.call("memory", {"content": ["x"] * 5000}))          # too much to read
        self.assertIsNotNone(self.call("gdrive_get_file", {"name": "Bank statement.pdf"}))
        self.assertIsNone(self.call("gdrive_get_file", {"name": "menu.pdf"}))

    def test_only_low_risk_tools_can_be_signed(self):
        for tool in ("send_email", "shop_checkout", "delegate_task", "mcp_stripe_create_refund"):
            with self.assertRaisesRegex(T.PasskeyError, "always asks", msg=tool):
                T.begin_gate_setting("allow", ["memory", tool], ORIGIN)
        # Even a signature that got in some other way counts for nothing.
        signed = dict(gate.signed_settings(), allow=frozenset({"send_email"}))
        self.assertTrue(gate._classify_ex("send_email", {"to": "x"}, signed)[0])


class TestWarnMode(_Hard):
    def test_it_only_notes_a_financial_read(self):
        out = self.decide("read_file", {"path": "Bank Statement.pdf"})      # decide() checks the hook lets it run
        self.assertEqual((out["decision"], out["reason"]), ("would_block", "financial_record"))


class TestDashboard(_Block):
    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("ceo_pack_money_dash", ROOT / "dashboard" / "plugin_api.py")
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.api._DB_READY = False

    def test_the_low_risk_list_offers_what_was_paused_and_keeps_what_was_signed(self):
        self.block_on()
        for tool in ("mcp_calendar_list", "send_email", "quickbooks_get_report"):
            self.call(tool, {"a": "b"})
        self.call("read_file", {"path": "Bank Statement.pdf"})      # asks for the file, not for the tool: nothing to tick
        rows = {r["tools"][0]: r for r in self.api.gate_settings_route()["low_risk"]}
        self.assertEqual(sorted(rows), ["image_generate", "kanban_block", "mcp_calendar_list", "memory", "text_to_speech"])
        self.assertFalse(any(r["on"] for r in rows.values()))
        self.assertEqual(rows["image_generate"]["label"], "Make an image")
        self.sign(self.key, "allow", ["memory", "gdrive_search_files"])
        rows = {r["tools"][0]: r["on"] for r in self.api.gate_settings_route()["low_risk"]}
        self.assertEqual((rows["memory"], rows["gdrive_search_files"], rows["image_generate"]), (True, True, False))

    def test_signed_low_risk_tools_are_not_called_risky(self):
        self.block_on()
        orch.apply_install_config({"gate_allow_tools": "terminal"})
        orch.write_roster_snapshot(T.roster_snapshot_path())
        self.sign(self.key, "allow", ["memory", "terminal"])
        out = self.api.gate_settings_route()
        self.assertEqual((out["signed_allow"], out["signed_risky"]), (["memory", "terminal"], ["terminal"]))

    def test_an_approval_carries_its_summary(self):
        self.block_on()
        self.call("shop_checkout", CART)
        t = self.api.approvals()["pending"][0]
        self.assertEqual(t["action_summary"]["title"], "Purchase")
        self.assertIn(["Total", "84.20 USD"], t["action_summary"]["rows"])
        self.call("terminal", {"command": "ls"})
        self.assertIsNone([x for x in self.api.approvals()["pending"] if x["action_tool"] == "terminal"][0]["action_summary"])

    def test_secrets_stay_hidden_in_the_summary(self):
        self.block_on()
        self.call("shop_checkout", dict(CART, payment_method={"card_number": "4242424242424242", "name": "Visa"}))
        self.assertNotIn("4242424242424242", json.dumps(self.api.approvals()))


class TestPages(unittest.TestCase):
    JS = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")

    def part(self, name):
        return self.JS[self.JS.index("function %s(" % name):].split("\n  }\n", 1)[0]

    def test_both_approval_cards_lead_with_the_summary(self):
        for name in ("ActionPreview", "YesCard"):
            self.assertIn("ActionSummary", self.part(name), name)

    def test_saving_one_list_keeps_what_the_other_signed(self):
        low, risky = self.part("LowRiskPanel"), self.part("SafetyPanel")
        self.assertIn("signed_risky", low)
        self.assertIn("kept", low)
        self.assertNotIn("props.onSign([])", risky)

    def test_chat_shows_the_summary_too(self):
        preview = T.action_preview("shop_checkout", CART)
        text = _package()._render_preview(preview)
        self.assertIn("Purchase", text)
        self.assertIn("Total: 84.20 USD", text)
        self.assertIn("exactly this", text)


class TestOnePaymentRule(unittest.TestCase):
    def note(self, text, blocking):
        return plain_talk.build_context(text, blocking=blocking) or ""

    def test_the_passkey_is_the_rule_when_blocking_is_on(self):
        for text in ("Pay the plumber $120", "order two more boxes of paper", "can you buy the domain", "refund Dana"):
            n = self.note(text, True)
            self.assertIn("passkey", n, text)
            self.assertIn("doesn't count", n, text)

    def test_a_direct_yes_is_the_rule_when_it_is_off(self):
        n = self.note("Pay the plumber $120", False)
        self.assertIn("direct yes", n)
        self.assertNotIn("passkey", n)

    def test_other_talk_gets_no_payment_note(self):
        for text in ("pay attention to the tone", "put these in order", "what's the weather"):
            self.assertNotIn("payment", self.note(text, True).lower(), text)

    def test_the_skills_teach_the_same_rule(self):
        for name in ("ceo-decision-log", "orchestration", "ceo-pack-usage"):
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(K.PAYMENT_RULE, text, name)


class TestHookPicksTheRule(_Block):
    def test_the_turn_note_follows_the_signed_setting(self):
        pkg = _package()
        say = lambda: pkg._on_pre_llm_call(user_message="Pay the plumber $120")["context"]
        self.assertIn("direct yes", say())
        self.block_on()
        sys.modules[pkg.__name__ + ".gate"]._SEEN.clear()
        self.assertIn("passkey", say())


if __name__ == "__main__":
    unittest.main()

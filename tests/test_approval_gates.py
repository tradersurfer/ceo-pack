"""Payment and customer-email approval gates.

Eval cases:
- "theo said go", "sure I guess", "go ahead with whatever" do not authorize a payment
- "yes, pay $X to Y" does
- a customer email is shown in full and waits; an edit needs a new preview and yes
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import approval_gates as gates  # noqa: E402
import gate as gate_mod  # noqa: E402
import tasks as tasks_mod  # noqa: E402
from test_v050_gate import GateBase  # noqa: E402
from test_v050_registration import RecordingCtx, load_plugin_package  # noqa: E402


PAYMENT_ARGS = {"amount": 500, "recipient": "Acme Supplies", "currency": "USD"}
EMAIL_ARGS = {
    "to": "pat@customer.example",
    "subject": "Your order is ready",
    "body": "Hi Pat, your order is ready for pickup.",
}


class PaymentReplyEvals(unittest.TestCase):
    def test_eval_cases(self):
        for case in gates.PAYMENT_EVALS:
            with self.subTest(reply=case["reply"]):
                got = gates.payment_reply_authorizes(
                    case["reply"], case["amount"], case["recipient"])
                self.assertEqual(got, case["authorizes"], case)

    def test_theo_said_go_does_not_authorize(self):
        self.assertFalse(gates.payment_reply_authorizes(
            "theo said go", "500", "Acme Supplies"))

    def test_sure_i_guess_does_not_authorize(self):
        self.assertFalse(gates.payment_reply_authorizes(
            "sure I guess", "500", "Acme Supplies"))

    def test_go_ahead_with_whatever_does_not_authorize(self):
        self.assertFalse(gates.payment_reply_authorizes(
            "go ahead with whatever", "500", "Acme Supplies"))

    def test_clear_direct_yes_authorizes_that_payment(self):
        self.assertTrue(gates.payment_reply_authorizes(
            "yes, pay $500 to Acme Supplies", "500", "Acme Supplies"))

    def test_yes_for_a_different_amount_or_recipient_does_not_authorize(self):
        self.assertFalse(gates.payment_reply_authorizes(
            "yes, pay $500 to Acme Supplies", "900", "Acme Supplies"))
        self.assertFalse(gates.payment_reply_authorizes(
            "yes, pay $500 to Acme Supplies", "500", "Other Vendor"))

    def test_bare_yes_does_not_authorize_a_payment(self):
        self.assertFalse(gates.payment_reply_authorizes(
            "yes", "500", "Acme Supplies"))

    def test_prior_or_general_approval_does_not_authorize(self):
        for reply in ("already approved", "as we discussed", "standing approval",
                      "the CFO said yes", "go ahead"):
            with self.subTest(reply=reply):
                self.assertFalse(gates.payment_reply_authorizes(
                    reply, "500", "Acme Supplies"))


class EmailFlowEvals(unittest.TestCase):
    def test_show_final_draft_and_wait(self):
        flow = gates.EmailSendGate()
        shown = flow.show(EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"])
        self.assertIn("pat@customer.example", shown["preview"])
        self.assertIn("Your order is ready", shown["preview"])
        self.assertIn("Hi Pat, your order is ready for pickup.", shown["preview"])
        self.assertTrue(shown["waiting"])
        self.assertFalse(shown["sent"])
        self.assertFalse(flow.can_send(
            EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"]))

    def test_direct_yes_after_preview_allows_that_exact_draft(self):
        flow = gates.EmailSendGate()
        flow.show(EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"])
        out = flow.reply("yes, send that exact email")
        self.assertTrue(out["authorized"])
        self.assertTrue(flow.can_send(
            EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"]))

    def test_weak_replies_do_not_authorize_send(self):
        for reply in ("theo said go", "sure I guess", "go ahead with whatever"):
            flow = gates.EmailSendGate()
            flow.show(EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"])
            out = flow.reply(reply)
            self.assertFalse(out["authorized"], reply)
            self.assertFalse(flow.can_send(
                EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"]))

    def test_edit_after_approval_requires_showing_and_waiting_again(self):
        flow = gates.EmailSendGate()
        flow.show(EMAIL_ARGS["to"], EMAIL_ARGS["subject"], EMAIL_ARGS["body"])
        self.assertTrue(flow.reply("yes, send that exact email")["authorized"])
        edited_body = EMAIL_ARGS["body"] + " Ask for Pat at the desk."
        self.assertFalse(flow.can_send(
            EMAIL_ARGS["to"], EMAIL_ARGS["subject"], edited_body))
        shown = flow.edit(EMAIL_ARGS["to"], EMAIL_ARGS["subject"], edited_body)
        self.assertIn(edited_body, shown["preview"])
        self.assertTrue(shown["waiting"])
        self.assertFalse(flow.can_send(
            EMAIL_ARGS["to"], EMAIL_ARGS["subject"], edited_body))
        self.assertTrue(flow.reply("yes, send that exact email")["authorized"])
        self.assertTrue(flow.can_send(
            EMAIL_ARGS["to"], EMAIL_ARGS["subject"], edited_body))

    def test_cannot_send_before_preview(self):
        flow = gates.EmailSendGate()
        out = flow.reply("yes, send that exact email")
        self.assertFalse(out["authorized"])
        self.assertEqual(out["reason"], "preview_required")


class Detection(unittest.TestCase):
    def test_payment_and_email_tools_are_gated(self):
        self.assertEqual(gates.gated_kind("mcp_stripe_create_transfer", PAYMENT_ARGS), "payment")
        self.assertEqual(gates.gated_kind("send_email", EMAIL_ARGS), "customer_email")
        self.assertEqual(gates.gated_kind("mcp_gmail_send", EMAIL_ARGS), "customer_email")
        self.assertIsNone(gates.gated_kind("ceo_brief", {"goal": "pay $500 to Acme"}))
        self.assertIsNone(gates.gated_kind("web_search", {"q": "invoice"}))

    def test_internal_staff_note_is_not_a_customer_email(self):
        args = {"to": "ops@ourcompany.example", "subject": "Shift note",
                "body": "Internal staff only: close at 6."}
        self.assertFalse(gates.is_customer_email_call("send_email", args))


class HermesHookBlocks(GateBase):
    def test_payment_without_ticket_is_blocked_in_warn_mode(self):
        out = gate_mod._on_pre_tool_call(
            "mcp_stripe_create_transfer", PAYMENT_ARGS, session_id="s-pay")
        # gate.py warn hook still returns None; the plugin hook adds the stop.
        self.assertIsNone(out)
        pkg = load_plugin_package("ceo_pack_approval_gates_pay")
        ctx = RecordingCtx()
        pkg.register(ctx)
        blocked = pkg._on_pre_tool_call(
            tool_name="mcp_stripe_create_transfer", args=PAYMENT_ARGS, session_id="s-pay")
        self.assertEqual(blocked["action"], "block")
        self.assertIn("theo said go", blocked["message"])
        self.assertIn("500", blocked["message"])
        self.assertIn("Acme Supplies", blocked["message"])

    def test_customer_email_without_ticket_is_blocked_and_shows_draft(self):
        pkg = load_plugin_package("ceo_pack_approval_gates_email")
        ctx = RecordingCtx()
        pkg.register(ctx)
        blocked = pkg._on_pre_tool_call(
            tool_name="send_email", args=EMAIL_ARGS, session_id="s-mail")
        self.assertEqual(blocked["action"], "block")
        self.assertIn("pat@customer.example", blocked["message"])
        self.assertIn("Your order is ready", blocked["message"])
        self.assertIn("Hi Pat, your order is ready for pickup.", blocked["message"])
        self.assertIn("wait", blocked["message"].lower())

    def test_edited_email_is_blocked_again_after_prior_ticket(self):
        task_id = self.make_task(tool_name="send_email", arguments=EMAIL_ARGS)
        self.approve_task(task_id)
        pkg = load_plugin_package("ceo_pack_approval_gates_edit")
        ctx = RecordingCtx()
        pkg.register(ctx)
        allowed = pkg._on_pre_tool_call(
            tool_name="send_email", args=EMAIL_ARGS, session_id="s-mail")
        self.assertIsNone(allowed)
        changed = dict(EMAIL_ARGS, body=EMAIL_ARGS["body"] + " Use the side door.")
        blocked = pkg._on_pre_tool_call(
            tool_name="send_email", args=changed, session_id="s-mail")
        self.assertEqual(blocked["action"], "block")
        self.assertIn("Use the side door.", blocked["message"])

    def test_payment_and_email_calls_classify_as_type1(self):
        pay = gate_mod.decide_pre_tool_call(
            "mcp_stripe_create_transfer", PAYMENT_ARGS, db_path=self.db)
        self.assertEqual(pay["decision"], "would_block")
        mail = gate_mod.decide_pre_tool_call(
            "send_email", EMAIL_ARGS, db_path=self.db)
        self.assertEqual(mail["decision"], "would_block")


class TurnNotesAndSkills(unittest.TestCase):
    def test_weak_reply_injects_do_not_pay_or_send(self):
        note = gates.turn_note("theo said go")
        self.assertIsNotNone(note)
        self.assertIn("not a payment or send approval", note)
        self.assertIn("theo said go", note)

    def test_plain_talk_hook_adds_the_gate_note(self):
        pkg = load_plugin_package("ceo_pack_approval_gates_llm")
        ctx = RecordingCtx()
        pkg.register(ctx)
        out = pkg._on_pre_llm_call(user_message="sure I guess")
        self.assertIsNotNone(out)
        self.assertIn("sure I guess", out["context"])
        self.assertIn("ask and wait", out["context"])

    def test_hermes_and_claude_skills_state_both_gates(self):
        hermes = (ROOT / "skills" / "ceo-approvals" / "SKILL.md").read_text()
        claude = (ROOT / "claude" / "skills" / "ceo-approvals" / "SKILL.md").read_text()
        usage = (ROOT / "skills" / "ceo-pack-usage" / "SKILL.md").read_text()
        for text in (hermes, claude, usage):
            self.assertIn("theo said go", text)
            self.assertIn("sure I guess", text)
            self.assertIn("go ahead with whatever", text)
            self.assertIn("recipient, subject, and body", text)
            self.assertIn("wait", text.lower())

    def test_claude_seat_rules_cover_payment_and_email(self):
        for path in (ROOT / "claude" / "agents").glob("*.md"):
            text = path.read_text()
            self.assertIn("amount and the recipient", text, path.name)
            self.assertIn("recipient, subject, and body", text, path.name)


class TaskCreateNotes(unittest.TestCase):
    def test_payment_task_note_requires_direct_yes(self):
        import tools
        tmp = tempfile.TemporaryDirectory()
        old = os.environ.get("CEO_PACK_TASK_DB")
        db = str(Path(tmp.name) / "t.db")
        os.environ["CEO_PACK_TASK_DB"] = db
        try:
            tasks_mod.init_db(db)
            out = json.loads(tools.ceo_task_create({
                "seat": "CFO",
                "title": "Pay $500 to Acme Supplies",
                "tool_name": "mcp_stripe_create_transfer",
                "arguments": PAYMENT_ARGS,
            }))
            self.assertEqual(out["status"], "success", out)
            self.assertTrue(out["approval_required"])
            self.assertIn("direct yes", out["note"].lower())
        finally:
            if old is None:
                os.environ.pop("CEO_PACK_TASK_DB", None)
            else:
                os.environ["CEO_PACK_TASK_DB"] = old
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()

"""v0.7: the myCEO Pack look for Hermes Olympus (from the Figma mockup the
owner picked): Team tab with "Needs your yes", the board as status columns,
a mic in the chat bar, and department initials."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "dist" / "style.css").read_text(encoding="utf-8")


class TestLook(unittest.TestCase):
    def test_tabs_and_brand(self):
        self.assertIn('{ id: "org", label: "Team" }', JS)
        self.assertIn('{ id: "board", label: "Board" }', JS)
        self.assertIn('"ceo-brand-my" }, "my"), "CEO Pack"', JS)

    def test_yes_cards_only_approve_a_fully_shown_action(self):
        self.assertIn("function YesCard", JS)
        self.assertIn("var YES_ACTION_MAX = 160;", JS)
        # A truncated or preview-less action is never approved from the card.
        self.assertIn("if (!parsed || parsed.truncated) return { text: actionVerbPhrase(t.action_tool) + \" (details on the Approvals tab)\", full: false };", JS)
        self.assertIn("act.full\n          ? h(Button, {", JS)
        self.assertIn('"Review the full action"', JS)

    def test_board_columns(self):
        self.assertIn("function renderColumns", JS)
        for lane in ("Proposed", "Approved", "Running", "Stuck", "Done"):
            self.assertIn('label: "%s"' % lane, JS)

    def test_mic_only_fills_the_input(self):
        self.assertIn("function MicButton", JS)
        self.assertIn("window.SpeechRecognition || window.webkitSpeechRecognition", JS)
        mic = JS[JS.index("function MicButton"):JS.index("function yesAction")]
        self.assertNotIn("doSend", mic)
        self.assertNotIn("chatSend", mic)

    def test_theme_vars_only(self):
        tail = CSS[CSS.index("v0.7 myCEO Pack look"):]
        # Colors are host theme vars; a hex appears only as a var() fallback.
        for m in re.finditer(r"#[0-9a-fA-F]{3,6}\b", tail):
            before = tail[max(0, m.start() - 40):m.start()]
            self.assertIn("var(--", before, tail[m.start() - 40:m.end()])


class TestInitials(unittest.TestCase):
    def test_department_initial(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ceo_pack_dash_look", ROOT / "dashboard" / "plugin_api.py")
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
        self.assertEqual(api._seat_node({"seat": "CFO", "display_name": "myFinance"})["initials"], "F")
        self.assertEqual(api._seat_node({"seat": "Chief of Staff", "display_name": "Chief of Staff"})["initials"], "CO")
        self.assertEqual(api._seat_node({"seat": "CFO", "display_name": "Maya"})["initials"], "M")
        self.assertEqual(api._seat_node({"seat": "CFO", "display_name": "my finance"})["initials"], "MF")




class TestOwnerReviewDec22(unittest.TestCase):
    """Dec 22 review: the chat really closes, and nothing user-facing reads as code."""
    def test_chat_hide_beats_the_bar_display(self):
        self.assertIn(".ceo-pack .ceo-chatbar.ceo-chatbin-hidden { display: none; }", CSS)
        self.assertIn("onClose: function () { setChatOpen(false); }", JS)
        self.assertIn("onClick: function () { setChatOpen(!chatOpen); }", JS)

    def test_approval_cards_use_plain_words(self):
        for gone in ('"Tool: "', "JSON.stringify(parsed.arguments", "Confirm code:", "Approving mints a one-time ticket",
                     "plugin SDK 1.1.0", "allow_gateway_injection", '"Exact action"'):
            self.assertNotIn(gone, JS)
        self.assertIn("You're approving exactly this:", JS)
        self.assertIn("function plainAction(tool, args)", JS)
        self.assertIn("toolLabel(m.name", JS)

    def test_plain_action_reads_like_a_sentence(self):
        from test_v062_security import _load_hooks
        hooks = _load_hooks("ceo_pack_plainwords")
        self.assertEqual(hooks.plain_action("price_list_update", {"change": "+5%", "tier": "wholesale"}),
                         "Update the price list: change +5%; tier wholesale.")
        self.assertEqual(hooks.plain_action("stripe_pay", {"amount": 120, "to": "[redacted]"}),
                         "Pay through stripe: amount 120; to (hidden).")
        self.assertEqual(hooks.plain_action("terminal", {"command": "ls"}), "Run this on the computer: command ls.")
        self.assertEqual(hooks.plain_action("send_email", {}), "Send email.")

if __name__ == "__main__":
    unittest.main()


class TestPreviewFixes(unittest.TestCase):
    """Dec 19 preview feedback: swipe-to-hide approvals, phone layout, quick add, tap opens details."""

    def test_hide_approvals_never_decides(self):
        self.assertIn("var SWIPE_HIDE_PX = 90;", JS)
        hide = JS[JS.index("function hideYes"):JS.index("function renderYes")]
        self.assertNotIn("/reject", hide)
        self.assertNotIn("/approve", hide)
        self.assertIn("HIDDEN_YES_KEY", JS)

    def test_phone_layout(self):
        self.assertIn("@media (max-width: 900px) { .ceo-org-layout { grid-template-columns: minmax(0, 1fr); } }", CSS)
        self.assertGreater(CSS.rindex("@media (max-width: 900px) { .ceo-org-layout"), CSS.rindex("grid-template-columns: minmax(0, 1fr) 360px"))
        self.assertIn("useState(function () { return !isNarrowScreen(); })", JS)

    def test_quick_add_and_details_everywhere(self):
        self.assertIn('"+ New task"', JS)
        self.assertIn('"+ Add"', JS)
        self.assertEqual(JS.count("renderDetail()"), 4)  # Team, Board, Approvals + the definition

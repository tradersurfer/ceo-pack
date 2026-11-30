"""v0.6.0 compact dashboard + live-test fixes (Nov 30): static checks on
the shipped bundle, so the fixes can't quietly regress."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "dist" / "style.css").read_text(encoding="utf-8")


class TestLiveTestFixes(unittest.TestCase):
    def test_slash_commands_run_as_commands(self):
        # "/ceo on" from the bar went to the model as text.
        self.assertIn('request("slash.exec"', JS)
        self.assertIn('request("command.dispatch"', JS)
        self.assertIn("err.code === 4018", JS)

    def test_failed_sends_retry_on_their_own(self):
        self.assertIn("setInterval(chatAutoRetryTick, CHAT_RECONNECT_MS)", JS)
        self.assertIn("CHAT_AUTO_RETRY_MAX", JS)

    def test_writes_never_hang(self):
        # Reject sat on "Rejecting…" until a reload.
        self.assertIn("WRITE_TIMEOUT_MS", JS)
        self.assertIn("Promise.race([req, timeout])", JS)

    def test_main_agent_is_never_called_uninstalled(self):
        self.assertIn('(!seatProfile || seatProfile === "default") ? true', JS)
        self.assertNotIn("CEO Pack isn't installed in this profile", JS)

    def test_no_unknown_last_active(self):
        self.assertIn("no activity yet", JS)
        self.assertNotIn('"Last active: " + timeOrUnknown', JS)

    def test_tables_and_italics_render(self):
        self.assertIn("function renderChatTable", JS)
        self.assertIn('h("em"', JS)


class TestCompactLayout(unittest.TestCase):
    def test_no_title_block(self):
        self.assertNotIn('h("h1", null, "CEO Pack")', JS)
        self.assertNotIn("ceo-crown", JS)

    def test_toolbar_has_settings_and_browser(self):
        for token in ('h(Icon, { name: "gear" })', 'h(Icon, { name: "globe" })', '"noopener,noreferrer"'):
            self.assertIn(token, JS)

    def test_browser_only_opens_web_addresses(self):
        self.assertIn("if (!/^https?:/i.test(url)) return;", JS)

    def test_kpi_cards_are_buttons_and_animate_when_hot(self):
        self.assertIn('className: cn("ceo-stat", "ceo-stat-" + accent, hot && "ceo-stat-hot")', JS)
        self.assertIn(".ceo-stat-hot::before", CSS)

    def test_team_setup_folds_behind_one_button(self):
        self.assertIn("Get connected · Prepare your team", JS)
        for cls in (".ceo-dot-off", ".ceo-dot-busy", ".ceo-dot-ok", ".ceo-team-pill"):
            self.assertIn(cls, CSS)

    def test_org_tree_draws_reporting_lines(self):
        self.assertIn(".ceo-tree li::before", CSS)
        self.assertIn(".ceo-tree ul ul::before", CSS)

    def test_chat_bar_fades_when_idle(self):
        self.assertIn(".ceo-chatbar-fade { opacity: .28; }", CSS)
        self.assertIn(".ceo-chatbar-fade:focus-within", CSS)

    def test_active_tab_is_readable(self):
        self.assertIn("box-shadow: inset 0 -2px 0 var(--color-warning", CSS)


if __name__ == "__main__":
    unittest.main()

"""Desktop runs the web page through a host shim (tools/build_desktop.py)."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESK = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")


class TestDesktopIsTheWebPage(unittest.TestCase):
    def test_generated_file_is_up_to_date(self):
        res = subprocess.run([sys.executable, str(ROOT / "tools" / "build_desktop.py"), "--check"],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_same_page_and_styles(self):
        web = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
        self.assertIn(web, DESK)
        self.assertIn("const PAGE_CSS = ", DESK)

    def test_host_doors(self):
        for token in ("host.request(", "host.onEvent('*'", "rest(url.slice(API.length)",
                      "runAction('view.showBrowser')", "host.newChat(profile)", "os.openExternal(url)"):
            self.assertIn(token, DESK)

    def test_only_own_api_and_no_credentials(self):
        self.assertIn("url.indexOf(API) !== 0", DESK)
        for bad in ("Authorization:", "localhost:9119", "SESSION_TOKEN__ ="):
            self.assertNotIn(bad, DESK)

    def test_theme_follows_the_app(self):
        self.assertIn("--color-warning: var(--ui-yellow", DESK)
        self.assertNotIn("#0b1020", DESK)  # the old fixed navy palette

    def test_bar_ignores_other_chats(self):
        self.assertIn("if (sid && !chatStore.sessionSeats[sid]) return;", DESK)


if __name__ == "__main__":
    unittest.main()

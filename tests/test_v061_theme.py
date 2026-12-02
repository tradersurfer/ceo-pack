"""Theme safety for the dashboard stylesheet (Dec 1, 2026 live check).

Hermes themes set --color-card-foreground / --color-midground for text and use
--color-accent as a subtle hover background. They leave --color-foreground unset.
Text that fell back to a hardcoded light grey vanished on light themes (Nous Blue),
and "teal" highlights built on --color-accent vanished on Hermes Teal.
"""
import pathlib, re, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "dashboard" / "dist" / "style.css").read_text(encoding="utf-8")
DESKTOP = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")


class ThemeSafety(unittest.TestCase):
    def test_text_color_follows_hermes_theme_vars(self):
        self.assertIn("--ceo-fg: var(--color-foreground, var(--color-card-foreground, var(--color-midground", CSS)
        # Only a drop shadow may still fall back on --color-foreground directly.
        direct = re.findall(r"var\(--color-foreground,\s*([^)]*)\)", CSS)
        self.assertEqual([d for d in direct if d.strip() != "#000" and not d.strip().startswith("var(--color-card-foreground")], [])

    def test_teal_does_not_use_the_hover_tint(self):
        self.assertIn("--ceo-teal:", CSS)
        self.assertNotRegex(CSS, r"var\(--color-accent,")

    def test_org_tree_scrolls_instead_of_clipping_left(self):
        self.assertIn(".ceo-tree { width: max-content; min-width: 100%; }", CSS)
        self.assertIn("justify-content: safe center", CSS)

    def test_desktop_maps_teal_to_its_own_cyan(self):
        self.assertIn("--ceo-teal: var(--ui-cyan", DESKTOP)


if __name__ == "__main__":
    unittest.main()

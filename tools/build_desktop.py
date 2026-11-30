#!/usr/bin/env python3
"""Build desktop/plugin.js from the web dashboard page.

The Desktop page is the web page (dashboard/dist/index.js + style.css)
wrapped in a small host shim (tools/desktop_shell.js). One source of truth:
change the web page, run this, commit both. tests/test_v060_desktop.py
fails if desktop/plugin.js is out of date.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build() -> str:
    shell = (ROOT / "tools" / "desktop_shell.js").read_text(encoding="utf-8")
    web = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
    css = (ROOT / "dashboard" / "dist" / "style.css").read_text(encoding="utf-8")
    body = (
        "\n// ---- page styles: dashboard/dist/style.css ----\n"
        "const PAGE_CSS = " + json.dumps(css) + "\n\n"
        "// ---- the web page: dashboard/dist/index.js, run with a host shim as `window` ----\n"
        "function webPage(window) {\n" + web + "\n}\n"
    )
    marker = "const ID = 'ceo-pack'"
    i = shell.index(marker)
    return shell[:i] + body.lstrip("\n") + "\n" + shell[i:]


def main() -> int:
    out = build()
    target = ROOT / "desktop" / "plugin.js"
    if "--check" in sys.argv:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current != out:
            print("desktop/plugin.js is out of date: run python3 tools/build_desktop.py")
            return 1
        return 0
    target.write_text(out, encoding="utf-8")
    print("wrote", target.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())

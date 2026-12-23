"""Files that control the Type 1 gate (Stage 2, part 2).

An agent that can rewrite the gate's own files doesn't need to get past the
gate. So any tool call whose arguments name one of these is Type 1, even
when the tool is allow-listed, and only a passkey-signed ticket covers it:

- the plugin folder (any profile's ``plugins/ceo-pack``);
- the task registry and its side files, ``ticket.key``, the org switch, the
  seat map and the roster file (the passkey list lives in the registry);
- Hermes' ``config.yaml`` and ``.env`` (gate settings, plugin on/off, and
  the variables that point CEO Pack at its registry and key);
- the folders that contain them, when a call names the folder itself.

For shell-like tools, ``hermes config|plugins|tools`` counts too: it edits
the same settings without naming a file.

This reads the arguments; it can't see what a command does. A path built at
run time (globs, variables set earlier, encoded text) gets past it. That is
why shell and file-write tools need a ticket under ``strict`` anyway, and why
allow-listing one takes a passkey (``voids_gate``).

Stdlib only. Raises on internal errors: the gate turns that into a
``hook_error`` decision, which blocks once block mode is on.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote

try:
    from . import tasks as _tasks
except ImportError:
    import tasks as _tasks


def _orch():
    try:
        from . import orchestration as o
    except ImportError:
        import orchestration as o
    return o


# ---------- tools that void the gate when allow-listed ----------

_VOIDING_CORE_TOOLS = frozenset({
    "terminal", "process_manage", "write_file", "patch", "execute_code",
    "computer_use", "cronjob_manage",
})
# Connector / MCP tools that are a shell or a file writer by name.
_VOIDING_NAME = re.compile(
    r"(?:^|[_.:\-])(?:shell|bash|zsh|sh|powershell|cmd|terminal|exec|"
    r"(?:run|execute|exec)_?(?:command|code|script|shell|python)|python|"
    r"(?:write|edit|create|delete|move|copy|rename|append|save)_?(?:to_)?files?|apply_?patch)"
    r"(?:$|[_.:\-])", re.I)


def voids_gate(tool_name: Any) -> bool:
    """True when letting this tool run without a ticket would let the agent
    change the gate itself (a shell, a code runner or a file writer)."""
    if not isinstance(tool_name, str) or not tool_name:
        return False
    return tool_name in _VOIDING_CORE_TOOLS or bool(_VOIDING_NAME.search(tool_name))


# ---------- protected paths ----------

_FILE_NAMES = re.compile(
    r"(?<![\w.\-])(?:ceo_pack_tasks\.db|ceo_pack_org\.json|ceo_pack_seat_profiles\.json|"
    r"ceo_pack_roster\.json|ticket\.key)")
_PLUGIN_DIR = re.compile(r"(?<![\w.\-])plugins/ceo-pack(?![\w\-])")
_HERMES_CONFIG = re.compile(
    r"(?:^|[/\s])\.?hermes/(?:profiles/[^/\s]+/)?(?:config\.ya?ml|\.env)(?![\w\-])")
_HERMES_CLI = re.compile(
    r"(?<![\w.\-])hermes(?:\.exe)?\s+(?:-\S+\s+(?:[^\s\-]\S*\s+)?)*(?:config|plugins?|tools)(?![\w\-])")

_HOME_VARS = re.compile(r"\$\{home\}|\$home\b|%userprofile%|\$env:userprofile\b|\$\{env:userprofile\}")
_HERMES_VARS = re.compile(r"\$\{hermes_home\}|\$hermes_home\b|%hermes_home%|\$env:hermes_home\b")
_TILDE = re.compile(r"(?<![\w/.~])~(?=/|$|[\s;|&)])")
_PARENT = re.compile(r"/(?!\.\.?/)[^/\s]+/\.\.(?=/|$|\s)")


def _norm_path(p: Any) -> str:
    text = _orch()._norm(str(p)).replace("\\", "/").lower()
    text = re.sub(r"/{2,}", "/", text)
    return text.rstrip("/") or "/"


def _norm_text(text: str, home: str, hermes_home: str) -> str:
    t = text.lower()
    t = _HERMES_VARS.sub(lambda _m: hermes_home, t)
    t = _HOME_VARS.sub(lambda _m: home, t)
    t = _TILDE.sub(lambda _m: home, t)
    t = re.sub(r"/(?:\./)+", "/", re.sub(r"/{2,}", "/", t))
    for _ in range(64):
        nxt = _PARENT.sub("", t)
        if nxt == t:
            return t
        t = re.sub(r"/{2,}", "/", nxt)
    # Nobody writes this by hand. Raising makes the gate fail closed.
    raise ValueError("path has too many .. steps to resolve")


def _variants(raw: str, home: str, hermes_home: str) -> set:
    """The same text read a few ways: quotes dropped, a backslash as a
    Windows separator or as a shell escape, and %xx decoded."""
    text = _orch()._norm(raw)
    out = set()
    for src in {text, unquote(text)}:
        bare = re.sub(r"[\"'`]", "", src)
        out.add(_norm_text(bare.replace("\\", "/"), home, hermes_home))
        if "\\" in bare:
            out.add(_norm_text(bare.replace("\\", ""), home, hermes_home))
    return out


def _both(path: Path) -> set:
    """A path as given and with symlinks resolved."""
    out = {_norm_path(os.path.abspath(str(path)))}
    try:
        out.add(_norm_path(path.resolve()))
    except (OSError, RuntimeError):
        pass
    return out


def protected_locations(db_path: Optional[str] = None) -> dict:
    """{"dirs", "files", "configs", "parents"}: normalized absolute paths."""
    home, root = _tasks._hermes_home(), _tasks._root_home()
    db = _tasks._resolve_db_path(db_path)
    dirs, files, configs, parents = set(), set(), set(), set()
    for d in (Path(__file__).parent, _tasks.shared_dir(), _tasks.profile_dir()):
        dirs |= _both(Path(d))
    for f in (db, _tasks.ticket_key_path(db_path), db.parent / _tasks.ORG_STATE_FILE,
              db.parent / _tasks.SEAT_BINDINGS_FILE, _tasks.roster_snapshot_path(db_path)):
        files |= _both(Path(f))
    for h in {home, root}:
        for name in ("config.yaml", "config.yml", ".env"):
            configs |= _both(Path(h) / name)
        for p in (Path(h), Path(h) / "plugins", Path(h) / "profiles"):
            parents |= _both(p)
    parents.discard("/")
    return {"dirs": dirs, "files": files, "configs": configs, "parents": parents}


def _names(text: str, loc: dict) -> Optional[str]:
    if _FILE_NAMES.search(text):
        return "registry"
    if _PLUGIN_DIR.search(text):
        return "plugin_folder"
    if _HERMES_CONFIG.search(text):
        return "hermes_config"
    for kind, name in (("files", "registry"), ("configs", "hermes_config")):
        for p in loc[kind]:
            # No end boundary: registry.db also covers registry.db-wal.
            if re.search(r"(?<![\w.\-])" + re.escape(p), text):
                return name
    for p in loc["dirs"]:
        if re.search(r"(?<![\w.\-])" + re.escape(p) + r"(?![\w\-])", text):
            return "plugin_folder"
    for p in loc["parents"]:
        # The folder itself (or everything in it), not any file below it.
        if re.search(r"(?<![\w.\-])" + re.escape(p) + r"(?:/?\*|/?(?=$|[\s;|&)<>,]))", text):
            return "parent_folder"
    return None


def protected_hit(tool_name: Any, args: Any, db_path: Optional[str] = None) -> Optional[str]:
    """Which protected thing a call's arguments name, or None:
    ``registry`` | ``plugin_folder`` | ``hermes_config`` | ``parent_folder``
    | ``hermes_command``. Reads every argument string and key within the
    gate's scan budget (past it, the call is already Type 1)."""
    texts, _overflow = _orch()._call_strings(args)
    if not texts:
        return None
    loc = protected_locations(db_path)
    home, hermes_home = _norm_path(Path.home()), _norm_path(_tasks._hermes_home())
    shell = voids_gate(tool_name)
    for raw in texts:
        for text in _variants(raw, home, hermes_home):
            hit = _names(text, loc)
            if hit:
                return hit
            if shell and _HERMES_CLI.search(text):
                return "hermes_command"
    return None

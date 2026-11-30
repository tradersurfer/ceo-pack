"""Put CEO Pack into each seat profile — after the owner says yes, in the background.

Each Hermes profile keeps its own plugins, so in "one profile per seat"
mode every seat profile needs its own copy of CEO Pack. The owner is asked
first (the dashboard shows a plain-words permission card). Only after a
yes does this run, one profile at a time, on a background thread in the
dashboard process, using Hermes' own non-interactive installer
(``hermes_cli.plugins_cmd_install.dashboard_install_plugin`` — the same one
the Hermes dashboard's Install button uses) inside Hermes' own profile
scope. Nothing runs outside this process and no files are hand-edited.

Hermes' install safety scan is respected: if it flags anything, that
profile stops at ``needs_ok`` with the findings, and nothing is installed
until the owner looks and says "install anyway" (passed through as
Hermes' own ``force``).
"""
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

PLUGIN_NAME = "ceo-pack"
_LOCK = threading.Lock()
_JOBS: dict = {}      # profile -> {"state": ..., "message": ..., "findings": [...], "at": ts}
_WORKER: Optional[threading.Thread] = None
_QUEUE: list = []     # [(profile, accept_caution)]

# States the page shows, in plain words.
STATES = ("waiting", "working", "done", "needs_ok", "failed", "skipped")


def _seats():
    try:
        from . import seat_profiles
    except ImportError:
        import seat_profiles
    return seat_profiles


def _host():
    """Hermes' installer + profile scope, or None outside a Hermes dashboard."""
    try:
        from hermes_cli.plugins_cmd_install import dashboard_install_plugin
        from hermes_cli.web_server_profiles import _config_profile_scope
        return dashboard_install_plugin, _config_profile_scope
    except Exception:
        return None


def _has_ceo_pack_here() -> bool:
    """Inside a profile scope: is CEO Pack already in this profile's plugins?"""
    try:
        from hermes_constants import get_hermes_home
        root = Path(get_hermes_home()) / "plugins"
    except Exception:
        return False
    if not root.is_dir():
        return False
    for child in root.iterdir():
        manifest = child / "plugin.yaml"
        if child.is_dir() and manifest.is_file():
            try:
                if re.search(r"^name:\s*ceo-pack\s*$", manifest.read_text(encoding="utf-8"), re.M):
                    return True
            except OSError:
                continue
    return False


def _allow_slash_replies_here() -> None:
    """Inside a profile scope: let CEO Pack's slash commands start real replies."""
    from hermes_cli.config import require_readable_config_before_write, save_config
    try:  # Hermes' own config write lock, so a dashboard edit can't race this one
        from hermes_cli.config_backend import CONFIG_MUTATION_LOCK as lock
    except Exception:
        lock = threading.RLock()
    with lock:
        cfg = require_readable_config_before_write()
        entries = cfg.setdefault("plugins", {}).setdefault("entries", {})
        entries.setdefault(PLUGIN_NAME, {})["allow_gateway_injection"] = True
        save_config(cfg)


def _set(profile: str, state: str, message: str = "", findings=None) -> None:
    with _LOCK:
        _JOBS[profile] = {"state": state, "message": message[:300], "findings": findings or [], "at": time.time()}


def _install_one(profile: str, accept_caution: bool) -> None:
    host = _host()
    if host is None:
        _set(profile, "failed", "This needs the Hermes dashboard to run.")
        return
    install, scope = host
    _set(profile, "working", "Adding CEO Pack…")
    try:
        with scope(profile):
            if _has_ceo_pack_here():
                from hermes_cli.plugins_cmd import _set_plugin_enabled
                _set_plugin_enabled(PLUGIN_NAME, enable=True)
                _allow_slash_replies_here()
                _set(profile, "done", "Already had CEO Pack — switched it on.")
                return
            sp = _seats()
            result = install(sp.install_source(), force=bool(accept_caution), enable=True,
                             ref=sp.install_revision())
            if isinstance(result, dict) and result.get("scan_blocked"):
                findings = [
                    {"what": f.get("description") or f.get("category") or "flagged item",
                     "where": "%s:%s" % (f.get("file") or "?", f.get("line") or "?"),
                     "level": f.get("severity") or ""}
                    for f in (result.get("scan_findings") or [])[:10]
                ]
                if result.get("scan_verdict") == "dangerous":
                    _set(profile, "failed", "Hermes' safety check blocked this install.", findings)
                else:
                    _set(profile, "needs_ok", "Hermes' safety check wants you to take a look first.", findings)
                return
            if not (isinstance(result, dict) and result.get("ok")):
                err = (result or {}).get("error") if isinstance(result, dict) else None
                _set(profile, "failed", err or "Hermes couldn't add CEO Pack.")
                return
            _allow_slash_replies_here()
            _set(profile, "done", "Ready.")
    except Exception as exc:  # noqa: BLE001 -- shown to the owner, never raised
        logger.warning("CEO Pack: install into %s failed", profile, exc_info=True)
        _set(profile, "failed", str(exc) or exc.__class__.__name__)


def _work() -> None:
    global _WORKER
    while True:
        with _LOCK:
            if not _QUEUE:
                _WORKER = None
                return
            profile, accept = _QUEUE.pop(0)
        _install_one(profile, accept)


def start(profiles: list, accept_caution: bool = False) -> dict:
    """Queue installs for *profiles* (the owner already said yes). Returns status."""
    global _WORKER
    main = _seats().MAIN_AGENT_PROFILE
    with _LOCK:
        for p in profiles:
            if not p or p == main:
                continue
            if any(q[0] == p for q in _QUEUE):
                continue
            if _JOBS.get(p, {}).get("state") == "working":
                continue
            _QUEUE.append((p, bool(accept_caution)))
            _JOBS[p] = {"state": "waiting", "message": "Waiting…", "findings": [], "at": time.time()}
        if _WORKER is None and _QUEUE:
            _WORKER = threading.Thread(target=_work, name="ceo-pack-seat-install", daemon=True)
            _WORKER.start()
    return status()


def status() -> dict:
    with _LOCK:
        jobs = {p: dict(j) for p, j in _JOBS.items()}
        busy = _WORKER is not None
    return {"busy": busy, "jobs": jobs}


def check_installed(profiles: list) -> dict:
    """{profile: True/False/None} — None when it can't be checked here."""
    host = _host()
    out = {}
    for p in profiles:
        if host is None:
            out[p] = None
            continue
        try:
            with host[1](p):
                out[p] = _has_ceo_pack_here()
        except Exception:
            out[p] = None
    return out

"""Hermes profile and session lookups through Hermes' public plugin API.

Hermes Olympus (1.0) publishes the modules a plugin may import
(``hermes_cli/data/plugin_api.json``) and ``hermes plugins validate`` warns
on anything else. These helpers answer the questions CEO Pack used to ask
``hermes_cli.profiles`` and ``agent.session_source`` with public modules
only: ``hermes_constants`` for profile homes and ``hermes_cli.plugin_session``
for how the session was started.

Every helper returns a safe empty answer outside a Hermes host and never
raises.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

DEFAULT_PROFILE = "default"


def _constants():
    try:
        import hermes_constants
        return hermes_constants
    except Exception:
        return None


def profile_dir(name: str) -> Optional[Path]:
    """A profile's Hermes home: the root for ``default``, ``<root>/profiles/<name>`` otherwise."""
    hc = _constants()
    if hc is None or not isinstance(name, str):
        return None
    canon = name.strip().lower()
    try:
        root = Path(hc.get_default_hermes_root())
        if canon == DEFAULT_PROFILE:
            return root
        pattern = getattr(hc, "PROFILE_ID_RE", None)
        if not canon or canon.startswith(".") or "/" in canon or "\\" in canon:
            return None
        if pattern is not None and not pattern.match(canon):
            return None
        return root / "profiles" / canon
    except Exception:
        return None


def profile_names() -> list[str]:
    """``default`` plus every live named profile, sorted. ``[]`` outside Hermes."""
    hc = _constants()
    if hc is None:
        return []
    names = [DEFAULT_PROFILE]
    try:
        profiles_root = Path(hc.get_default_hermes_root()) / "profiles"
        if not profiles_root.is_dir():
            return names
        live = getattr(hc, "named_profile_is_live", None)
        for entry in sorted(profiles_root.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            if live is not None and not live(entry):
                continue
            names.append(entry.name)
    except Exception:
        pass
    return names


def profile_exists(name: str) -> Optional[bool]:
    """Whether a profile named *name* exists; None when Hermes can't be read."""
    if _constants() is None:
        return None
    canon = (name or "").strip().lower()
    return canon in profile_names()


def active_profile_name() -> str:
    """The profile this process runs in: ``default``, a profile id, or ``custom``."""
    hc = _constants()
    if hc is None:
        return DEFAULT_PROFILE
    try:
        return hc.profile_name_for_home(hc.get_hermes_home()) or "custom"
    except Exception:
        return DEFAULT_PROFILE


def session_source(platform: Optional[str] = None) -> str:
    """How this session was started (``cli``, ``tui``, ``gui``, ``acp``, ``oneshot``, ...).

    Hermes leaves the launch label empty for a messaging chat turn, so the
    platform (``telegram``, ``slack``, ...) stands in, then ``cli``.
    """
    label = ""
    try:
        from hermes_cli.plugin_session import session_source as _source
        label = str(_source() or "").strip()
    except Exception:
        label = ""
    return label or (platform or "").strip() or "cli"

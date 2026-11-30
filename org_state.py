"""Org-wide CEO Pack state, shared by every profile on the machine.

One org, one registry: the task DB, the seat map and this file all live in
the root Hermes home (see ``tasks.org_home``), so a seat running in its own
profile — on any gateway or platform — reads and writes the same state.

Two settings:

- ``mode``: how the owner runs the C-suite.
    * ``single`` — all-in-one: one agent (the profile CEO Pack is installed
      in) plays every seat. No profiles are created or changed.
    * ``seats`` — one profile per seat: each seat is promoted to its own Hermes
      bot profile (own SOUL, memory, model, skills, chats). Existing agent
      profiles are linked first; CEO Pack is installed into each seat.
    * ``None`` — not chosen yet. Nothing is created or installed until the
      owner picks; the plugin behaves as all-in-one meanwhile.
- ``ceo_on``: the org-wide switch. ``/ceo off`` in any seat puts CEO Pack to
  sleep in every seat (tools refuse, the gate stops watching, commands say
  it's off). ``/ceo on`` wakes all of them.
"""
import json
from pathlib import Path
from typing import Optional

FILE_NAME = "ceo_pack_org.json"
MODES = ("single", "seats")
MODE_LABELS = {
    "single": "All-in-one: one agent plays every seat",
    "seats": "One profile per seat: each seat is its own bot",
}


def _tasks():
    try:
        from . import tasks
    except ImportError:
        import tasks
    return tasks


def state_path(db_path: Optional[str] = None) -> Path:
    return _tasks().roster_snapshot_path(db_path).parent / FILE_NAME


def load(db_path: Optional[str] = None) -> dict:
    """{"mode": None|"single"|"seats", "ceo_on": bool}. Missing/corrupt → defaults."""
    try:
        data = json.loads(state_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    mode = data.get("mode") if data.get("mode") in MODES else None
    if mode is None:
        # Seats already linked before the mode existed (v0.6.0 dev builds):
        # that owner already chose one profile per seat.
        try:
            try:
                from . import seat_profiles
            except ImportError:
                import seat_profiles
            if seat_profiles.load(db_path):
                mode = "seats"
        except Exception:
            pass
    on = data.get("ceo_on")
    return {"mode": mode, "ceo_on": True if on is None else bool(on)}


def _save(state: dict, db_path: Optional[str] = None) -> dict:
    path = state_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mode": state.get("mode"), "ceo_on": bool(state.get("ceo_on", True))}, indent=2),
                   encoding="utf-8")
    tmp.replace(path)
    return state


def set_mode(mode: str, db_path: Optional[str] = None) -> dict:
    if mode not in MODES:
        raise ValueError("mode must be one of: %s" % ", ".join(MODES))
    state = load(db_path)
    state["mode"] = mode
    return _save(state, db_path)


def set_on(on: bool, db_path: Optional[str] = None) -> dict:
    state = load(db_path)
    state["ceo_on"] = bool(on)
    return _save(state, db_path)


def is_on(db_path: Optional[str] = None) -> bool:
    return load(db_path)["ceo_on"]


OFF_MESSAGE = ("CEO Pack is off for your whole org, in every seat. "
               "The owner turns it back on with /ceo on.")

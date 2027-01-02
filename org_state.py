"""CEO Pack org state: the mode and the on/off switch.

Where it lives (see ``tasks.org_home``): by default, like the task registry,
in the active profile's Hermes home. Only after the owner picks "one profile
per seat" do the registry, the seat map and this file move to the root
Hermes home, shared by every seat profile, so a seat running in its own
profile reads and writes the same board. That choice is recorded in the
root home's copy of this file; this profile's registry is copied there once,
on that choice only (``tasks.enable_shared_registry``).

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
  sleep in every seat (tools refuse, commands say it's off). ``/ceo on``
  wakes all of them. The Type 1 gate keeps observing while off, and every
  flip is written to the gate audit (security review #22).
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
    return _save_at(state_path(db_path), state)


def _save_at(path: Path, state: dict) -> dict:
    _tasks().atomic_write_json(path, {"mode": state.get("mode"), "ceo_on": bool(state.get("ceo_on", True))})
    return state


def set_mode(mode: str, db_path: Optional[str] = None) -> dict:
    if mode not in MODES:
        raise ValueError("mode must be one of: %s" % ", ".join(MODES))
    with _tasks().state_lock(state_path(db_path)):
        return _set_mode_locked(mode, db_path)


def _set_mode_locked(mode: str, db_path: Optional[str] = None) -> dict:
    state = load(db_path)
    state["mode"] = mode
    import os
    if db_path is None and not os.environ.get("CEO_PACK_TASK_DB"):
        t = _tasks()
        shared = t.shared_dir() / FILE_NAME
        if mode == "seats":
            # The owner's choice: seed the shared registry from this profile
            # (once, never overwriting) and record the choice in the root
            # home, where every seat profile looks.
            t.enable_shared_registry()
            return _save_at(shared, state)
        if t.shared_registry_on():
            # Back to all-in-one: tell every profile to use its own registry
            # again. Nothing is deleted.
            _save_at(shared, state)
    return _save(state, db_path)


def set_on(on: bool, db_path: Optional[str] = None, actor: str = "unknown") -> dict:
    """Flip the org-wide switch. Every flip is written to the gate audit
    (decision org_on / org_off, with the surface that did it), so a switch
    the owner did not make shows up in the gate log (security review #22).
    The switch no longer turns off gate observation."""
    with _tasks().state_lock(state_path(db_path)):
        state = load(db_path)
        before = state.get("ceo_on")
        state["ceo_on"] = bool(on)
        saved = _save(state, db_path)
    try:
        _tasks().log_gate_decision(
            decision="org_on" if on else "org_off", actor=str(actor or "unknown")[:80],
            reason="unchanged" if before == bool(on) else "switched", db_path=db_path)
    except Exception:
        pass
    return saved


def is_on(db_path: Optional[str] = None) -> bool:
    return load(db_path)["ceo_on"]


OFF_MESSAGE = ("myCEO Pack is off for your whole org, in every seat. "
               "The owner turns it back on with /ceo on.")

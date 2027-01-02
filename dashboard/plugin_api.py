"""CEO Pack dashboard plugin — backend API routes, mounted at /api/plugins/ceo-pack/.

Reads come from a real read of the persistent task registry (tasks.py) or
the roster (orchestration.get_roster_view, seeded from the roster snapshot
the agent process writes at registration). Nothing is invented: an empty
registry returns empty lists and zero counts with an explicit empty flag,
never fabricated activity.

Writes exist, but only as five POST routes that call the same tasks.py
functions the chat tools call (create_task, approve_task, try_assign_task,
complete_task, update_task_status) — the same lifecycle + permission
checks, the same SQLite registry, the same history audit. The host
authenticates every /api/ call, so the dashboard caller is an
authenticated Hermes user (the owner). A second task engine in the
frontend is explicitly out of scope.

Import note: the host loads this file as a top-level module via
importlib.spec_from_file_location (see hermes_cli.web_server_dashboard),
so there is no package context and no sys.path help. The plugin root is
added to sys.path only for the three imports below, then removed again.
``tasks`` / ``orchestration`` / ``models`` are plain top-level names in
this process afterwards — verified against the Hermes tree: no host code
imports those bare names (the host's are package-qualified, e.g.
``hermes_cli.models``), so nothing is shadowed.

FastAPI is guaranteed by the host, but the module also loads without it
(a minimal stub router) so the dashboard tests can run under plain
unittest with stdlib only. In production the real APIRouter is used.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent

try:
    from fastapi import APIRouter, HTTPException
except ImportError:  # host-independent test runs (stdlib unittest)
    class HTTPException(Exception):  # type: ignore[no-redef]
        """Minimal stand-in: same (status_code, detail) shape as FastAPI's."""

        def __init__(self, status_code: int, detail: Any = None):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class APIRouter:  # type: ignore[no-redef]
        """Records routes; handlers stay plain callables for tests."""

        def __init__(self):
            self.routes = []

        def get(self, path: str):
            def deco(fn):
                self.routes.append(("GET", path, fn))
                return fn
            return deco

        def post(self, path: str):
            def deco(fn):
                self.routes.append(("POST", path, fn))
                return fn
            return deco

try:
    sys.path.insert(0, str(_PLUGIN_ROOT))
    try:
        import models as _models  # noqa: F401  (orchestration's fallback import needs it)
        import orchestration as _orch
        import tasks as _tasks
        import seat_profiles as _seats
        import org_state as _org
        import kanban_bridge as _kanban  # the exact cards a goal draft becomes
        # Loaded here because tasks.py asks for decision_log by name later,
        # when the plugin folder is off sys.path again.
        import decision_log as _decision_log
        import money as _money
        import business_review as _review
        try:
            import gate as _gate
        except Exception:
            _gate = None
        try:
            import gate_paths as _gate_paths
        except Exception:
            _gate_paths = None
        # The plugin folder leaves sys.path below, so a module that tasks.py
        # or orchestration.py imports inside a function must be loaded here,
        # or the first call that needs it fails in a real dashboard.
        import plain_words as _plain_words  # noqa: F401
        import action_kinds as _kinds
        import webauthn as _webauthn  # noqa: F401
        import hermes_host as _hermes_host  # noqa: F401
    finally:
        sys.path.remove(str(_PLUGIN_ROOT))
except Exception:
    log.exception("CEO Pack dashboard: failed to load plugin modules")
    _orch = None  # type: ignore[assignment]
    _tasks = None  # type: ignore[assignment]
    _seats = None  # type: ignore[assignment]
    _org = None  # type: ignore[assignment]
    _gate_paths = None  # type: ignore[assignment]
    _kinds = None  # type: ignore[assignment]
    _kanban = None  # type: ignore[assignment]
    _decision_log = None  # type: ignore[assignment]
    _review = None  # type: ignore[assignment]
    _money = None  # type: ignore[assignment]

router = APIRouter()

_DB_READY = False

# Fields that must never leave the API, even though the registry holds them:
# tool results / errors can echo caller-supplied text, and metadata is
# free-form caller data. The dashboard shows state, not payloads.
_TASK_STRIP = {"result", "result_json", "error", "error_json", "metadata"}

DECISIONS_NOTE = (
    "This list is the task board's own record of what you approved or rejected. "
    "Decisions the agents log in chat are kept separately, in the decision log."
)


def _ensure_db() -> bool:
    """Make sure the registry schema exists (idempotent)."""
    global _DB_READY
    if _DB_READY:
        return True
    if _tasks is None:
        return False
    try:
        _tasks.init_db()
        _DB_READY = True
        return True
    except Exception:
        log.exception("CEO Pack dashboard: task database init failed")
        return False


def _require_db():
    if not _ensure_db():
        raise HTTPException(status_code=503, detail="task registry unavailable")


def _seed_roster() -> bool:
    """Apply the roster snapshot (if one exists) so the org chart shows
    the roster the agent actually sees. Returns True when a snapshot was
    applied. A missing snapshot is normal on a fresh install — the
    dashboard then shows the default roster, never invented bindings."""
    if _orch is None or _tasks is None:
        return False
    try:
        snap = _orch.read_roster_snapshot(_tasks.roster_snapshot_path())
        if snap is None:
            return False
        _orch.apply_roster_snapshot(snap)
        return True
    except Exception:
        log.debug("CEO Pack dashboard: roster snapshot not applied", exc_info=True)
        return False


def _is_overdue(task: dict) -> bool:
    """Derived at read time, never stored: a non-terminal task whose due
    date is before today. Same rule the frontends used to compute locally
    (web isOverdue / Desktop isOverdue) — the backend flag is now the one
    source of truth, so the frontends read it instead of recomputing."""
    status = task.get("status")
    due = task.get("due_date")
    if not due or status in ("completed", "verified", "failed", "rejected"):
        return False
    try:
        return date.fromisoformat(str(due)) < date.today()
    except ValueError:
        return False


def _public_task(task: dict) -> dict:
    """Task row safe for the API: state only, no result/error payloads.

    ``execution`` is the validated delegated-execution record (Phase 3):
    the host-reported route / tokens / cost for the task's delegate run,
    or None when nothing was recorded. ``metadata`` itself stays stripped.
    ``overdue`` is derived at read time from due_date + status (never
    stored): a non-terminal task whose due date is before today.
    """
    out = {k: v for k, v in task.items() if k not in _TASK_STRIP}
    out["task_id"] = task.get("id")
    exec_rec = _tasks.execution_from_metadata(task.get("metadata")) if _tasks else {}
    out["execution"] = exec_rec or None
    out["overdue"] = _is_overdue(task)
    out["confirm_code"] = (_tasks.confirm_code(task.get("action_args_hash"))
                           if _tasks and task.get("action_tool") else None)
    out["action_summary"] = _action_summary(task.get("action_preview"))
    return out


def _action_summary(preview: Optional[str]) -> Optional[dict]:
    """A purchase's store, items and total (or a payment's, or a financial
    record's file), read from the same redacted preview the passkey signs."""
    try:
        p = json.loads(preview) if preview else None
        return _kinds.summary(p.get("tool"), p.get("arguments")) if isinstance(p, dict) else None
    except Exception:
        log.debug("CEO Pack dashboard: no summary for an action", exc_info=True)
        return None


def _kanban_public(link: Optional[dict]) -> Optional[dict]:
    if not link:
        return None
    return {"card": link.get("kanban_task_id"), "board": link.get("board"),
            "assignee": link.get("assignee"), "status": link.get("status"),
            "updated_at": link.get("updated_at")}


def _with_kanban(rows: list) -> list:
    """Public tasks, each with ``kanban`` (the Hermes Kanban card it runs as, or None)."""
    out = [_public_task(t) for t in rows]
    try:
        links = _tasks.kanban_links_for_tasks([t.get("task_id") for t in out])
    except Exception:
        links = {}
    for t in out:
        t["kanban"] = _kanban_public(links.get(t.get("task_id")))
    return out


def _public_history(event: dict) -> dict:
    return {
        "id": event.get("id"),
        "task_id": event.get("task_id"),
        "title": event.get("title"),
        "seat": event.get("seat"),
        "from_status": event.get("from_status"),
        "to_status": event.get("to_status"),
        "actor": event.get("actor"),
        "note": event.get("note"),
        "at": event.get("at"),
    }


def _seat_node(entry: dict, last_activity=None) -> dict:
    """One org-chart node. Children/members exist so departments and
    subordinate agents can plug in later; today every seat node is a leaf
    except through the head seat's reporting line (see _org_tree).

    ``last_activity`` is the seat's latest registry activity (ISO), or
    None when the seat has no recorded activity — the UI shows "unknown",
    never an invented timestamp."""
    avatar = entry.get("avatar")
    # Review #25: only an inline (data: URI) raster image is ever handed to
    # the browser. A remote URL would make every viewer's browser contact
    # that host; anything else falls back to initials.
    avatar_url = avatar.strip() if _orch is not None and _orch.avatar_is_inline_image(avatar) else None
    name = entry.get("display_name") or entry.get("seat") or "?"
    # v0.7 department names: "myFinance" shows "F", not "M" on every seat.
    base = name[2:] if len(name) > 2 and name.startswith("my") and name[2].isupper() else name
    initials = "".join(w[0] for w in base.replace("(", " ").split() if w)[:2].upper() or "?"
    return {
        "kind": "seat",
        "seat": entry.get("seat"),
        "display_name": entry.get("display_name"),
        "display": entry.get("display"),
        "avatar_url": avatar_url,
        "initials": initials,
        "soul": entry.get("soul"),
        "profile": entry.get("profile"),
        "bound": bool(entry.get("bound")),
        "binding": entry.get("binding"),
        "capabilities": entry.get("capabilities") or [],
        "provided": entry.get("provided") or [],
        "missing": entry.get("missing") or [],
        "last_activity": last_activity,
        "children": [],
        "members": [],
    }


def _org_tree(roster: dict, last_activity: Optional[dict] = None) -> dict:
    """Org tree from the roster. The head seat is the root; the other seats
    report to it under the plugin's accountability model (the head seat
    holds priorities and the decision log; the CEO retains accountability
    for the integrated result). This is the plugin's model, not a claimed
    HR reporting line — departments and custom reporting lines plug into
    ``departments`` and node ``children`` when they exist."""
    seats = [_seat_node(s, (last_activity or {}).get(s.get("seat"))) for s in roster.get("seats", [])]
    head = roster.get("head_seat") or "CEO"
    root = next((n for n in seats if n["seat"] == head), seats[0] if seats else None)
    if root is None:
        return {"kind": "org", "root": None, "departments": []}
    root["children"] = [n for n in seats if n is not root]
    return {"kind": "org", "root": root, "departments": []}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Routes (all GET, read-only)
# ---------------------------------------------------------------------------

@router.get("/")
def health():
    return {"plugin": "ceo-pack", "version": "0.8.0", "status": "ok"}


@router.get("/summary")
def summary():
    _require_db()
    try:
        counts = _tasks.get_status_counts()
        total = sum(counts.values())
        pending = _tasks.get_pending_approvals()
        running = _tasks.get_running_tasks()
        stuck = _tasks.get_stuck_tasks()
        total_runs = _tasks.get_run_count()
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {
        "generated_at": _now_iso(),
        "empty": total == 0,
        "tasks_total": total,
        "tasks_by_status": counts,
        "total_runs": total_runs,
        "pending_approvals": len(pending),
        "running": len(running),
        "stuck": len(stuck),
        "blocked_or_failed": counts.get("blocked", 0) + counts.get("failed", 0),
        "verified": counts.get("verified", 0),
        "decisions_waiting": _decisions_waiting(),
    }


def _decisions_waiting() -> int:
    try:
        return len(_decision_log.find(state=_decision_log.AWAITING, limit=200))
    except Exception:
        return 0


@router.get("/roster")
def roster():
    if _orch is None:
        raise HTTPException(status_code=503, detail="roster unavailable")
    snapshot_loaded = _seed_roster()
    view = _orch.get_roster_view()
    # Last activity is best-effort: a registry that is unavailable must
    # never fail the roster — seats show "unknown" instead.
    try:
        activity_map = _tasks.get_seat_last_activity() if _tasks else {}
    except Exception:
        activity_map = {}
    nodes = [_seat_node(s, activity_map.get(s.get("seat"))) for s in view.get("seats", [])]
    return {
        "status": "success",
        "generated_at": _now_iso(),
        "head_seat": view.get("head_seat"),
        "seats": nodes,
        "org": _org_tree(view, activity_map),
        "departments": [],
        "snapshot_loaded": snapshot_loaded,
        "display_text_is_untrusted": True,
        "note": ("Org chart from the roster. Reporting shown by the plugin's "
                 "accountability model (head seat holds priorities). "
                 "Departments and custom reporting lines plug in here when "
                 "they exist; none are shown until they do."),
    }


@router.get("/tasks")
def list_tasks(status: Optional[str] = None, seat: Optional[str] = None,
               run_id: Optional[str] = None, limit: int = 50):
    _require_db()
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be an integer 0-200.")
    for name, value in (("status", status), ("seat", seat), ("run_id", run_id)):
        if value is not None and not isinstance(value, str):
            raise HTTPException(status_code=400, detail="%s must be text." % name)
    try:
        rows = _tasks.list_tasks(limit=limit, status=status, seat=seat, run_id=run_id)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {
        "generated_at": _now_iso(),
        "tasks": _with_kanban(rows),
        "count": len(rows),
        "filters": {"status": status, "seat": seat, "run_id": run_id, "limit": limit},
    }


@router.get("/tasks/{task_id}")
def task_detail(task_id: str):
    _require_db()
    try:
        task = _tasks.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        history = _tasks.get_task_history(task_id)
        deps = _tasks.get_task_dependencies(task_id)
        dependents = _tasks.get_dependent_tasks(task_id)
        deps_met = _tasks.are_dependencies_met(task_id)
    except HTTPException:
        raise
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    out = _with_kanban([task])[0]
    out["history"] = [_public_history(h) for h in history]
    out["dependencies"] = deps
    out["dependents"] = dependents
    out["dependencies_met"] = deps_met
    return out


@router.get("/runs")
def list_runs(limit: int = 20):
    _require_db()
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0 or limit > 100:
        raise HTTPException(status_code=400, detail="limit must be an integer 0-100.")
    try:
        runs = _tasks.get_task_runs(limit=limit)
        out = []
        for run in runs:
            run_tasks = _tasks.get_tasks_by_run(run["run_id"])
            counts: dict = {}
            for t in run_tasks:
                s = t.get("status", "unknown")
                counts[s] = counts.get(s, 0) + 1
            out.append({
                "run_id": run["run_id"],
                "goal": run.get("goal"),
                "head_seat": run.get("head_seat"),
                "model_key": run.get("model_key"),
                **_run_state(run, run_tasks),
                "created_at": run.get("created_at"),
                "updated_at": run.get("updated_at"),
                "task_count": len(run_tasks),
                "status_counts": counts,
            })
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {"generated_at": _now_iso(), "runs": out, "count": len(out)}


@router.get("/runs/{run_id}")
def run_detail(run_id: str):
    _require_db()
    try:
        run = _tasks.get_task_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        run_tasks = _tasks.get_tasks_by_run(run_id)
    except HTTPException:
        raise
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    counts: dict = {}
    for t in run_tasks:
        s = t.get("status", "unknown")
        counts[s] = counts.get(s, 0) + 1
    return {
        "run_id": run["run_id"],
        "goal": run.get("goal"),
        "head_seat": run.get("head_seat"),
        "model_key": run.get("model_key"),
        **_run_state(run, run_tasks),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "task_count": len(run_tasks),
        "status_counts": counts,
        "tasks": _with_kanban(run_tasks),
        "kanban_brief": next((_kanban_public(link) for link in _safe_run_links(run["run_id"]) if link.get("kind") == "brief"), None),
    }


def _run_state(run: dict, run_tasks: list) -> dict:
    """Where a run stands, worked out from its tasks (tasks.run_progress)."""
    p = _tasks.run_progress(run, [t.get("status") for t in run_tasks])
    finished = _tasks.run_finished_at(run_tasks) if p["status"] == "completed" else None
    return {"run_status": p["status"], "percent_done": p["percent"], "completed_at": finished or run.get("completed_at")}


def _safe_run_links(run_id: str) -> list:
    try:
        return _tasks.kanban_links_for_run(run_id)
    except Exception:
        return []


@router.get("/activity")
def activity():
    _require_db()
    try:
        counts = _tasks.get_status_counts()
        running = _tasks.get_running_tasks()
        stuck = _tasks.get_stuck_tasks()
        history = _tasks.get_recent_history(limit=50)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {
        "generated_at": _now_iso(),
        "status_counts": counts,
        "running": [_public_task(t) for t in running],
        "stuck": [_public_task(t) for t in stuck],
        "recent_history": [_public_history(h) for h in history],
    }


@router.get("/brief/daily")
def daily_brief(date: Optional[str] = None):
    """v0.7 phase 2: the owner's daily brief, read from the registry only
    (the same data /daily-brief and ceo_daily_check show)."""
    _require_db()
    day = None
    if date is not None:
        if not isinstance(date, str) or not date.strip():
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD.")
        day = date.strip()
    try:
        brief = _tasks.daily_brief(day)
    except ValueError:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD.")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    brief["text"] = _tasks.render_daily_brief(brief)
    return brief


@router.get("/approvals")
def approvals():
    _require_db()
    try:
        pending = _tasks.get_pending_approvals()
        history = _tasks.get_approval_history(limit=50)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    try:
        drafts = [_public_goal_draft(r) for r in _tasks.get_goal_drafts(limit=20)]
    except sqlite3.Error:
        drafts = []
    waiting = _boards_to_confirm()
    return {
        "generated_at": _now_iso(),
        "pending": [_public_task(t) for t in pending],
        "pending_count": len(pending),
        "goal_drafts": [d for d in drafts if d],
        "goal_draft_count": len([d for d in drafts if d]),
        "board_confirms": waiting,
        "board_confirm_count": len(waiting),
        "history": [_public_history(h) for h in history],
        "decisions_note": DECISIONS_NOTE,
    }


def _boards_to_confirm() -> list:
    """Runs asked onto the board whose cards the owner hasn't confirmed."""
    out = []
    try:
        for ask in _tasks.board_requests():
            view = _public_board_cards(ask["run_id"], ask.get("board"))
            if view and view["confirm_code"]:
                out.append(dict(view, asked_at=ask["asked_at"]))
    except Exception:
        log.debug("CEO Pack dashboard: boards to confirm not read", exc_info=True)
    return out


def _public_board_cards(run_id: str, board: Optional[str] = None) -> Optional[dict]:
    """Every card of a run the owner still has to confirm, whole: the same
    view /board-confirm shows, with the code that confirms exactly this."""
    view = _kanban.confirm_view(run_id, board)
    if view is None:
        return None
    brief = view["brief"]
    return {
        "run_id": run_id,
        "goal": view["goal"],
        "board": view["board"],
        "cards": [{
            "item": c["item"], "task_id": c["for_task"], "seat": c["seat"], "title": c["title"],
            "approval_required": c["approval_required"], "due_date": c["due_date"], "comes_after": c["before"],
            "not_yet": c.get("later"), "runs_as": c["assignee"], "runs_as_fallback": c["assignee_is_fallback"],
            "runs_as_note": c["assignee_note"], "worker_instructions": c["instructions"],
        } for c in view["cards"]],
        "every_card_ends_with": _kanban.CARD_FOOTER,
        "brief_card": {"title": brief["title"], "worker_instructions": brief["body"], "runs_as": brief["assignee"],
                       "runs_as_fallback": brief["assignee_is_fallback"], "runs_as_note": brief["assignee_note"]} if brief else None,
        "assignment_only": _kanban.ASSIGNMENT_ONLY,
        "confirm_code": view["code"],
    }


def _public_goal_draft(run: dict) -> Optional[dict]:
    """A drafted goal for the owner's review (v0.7 phase 2): the breakdown
    exactly as stored, each card's full worker instructions and the profile it
    runs as, and the code that confirms exactly this version."""
    plan = _tasks.goal_draft(run)
    if not plan:
        return None
    built = _kanban.goal_cards(run)
    cards = {c["item"]: c for c in built["cards"]}
    items = []
    for it in plan["items"]:
        card = cards[int(it["n"])]
        items.append({
            "item": it.get("n"),
            "seat": it.get("seat"),
            "title": it.get("title"),
            "description": it.get("description") or None,
            "due_date": it.get("due_date"),
            "depends_on": it.get("depends_on") or [],
            "approval_required": bool(it.get("approval_required")),
            "runs_as": card["assignee"],
            "runs_as_fallback": card["assignee_is_fallback"],
            "runs_as_note": card["assignee_note"],
            "worker_instructions": card["instructions"],
        })
    brief = built["brief"]
    return {
        "run_id": run.get("run_id"),
        "goal": run.get("goal"),
        "every_card_ends_with": _kanban.CARD_FOOTER,
        "brief_card": {"title": brief["title"], "worker_instructions": brief["body"], "runs_as": brief["assignee"],
                       "runs_as_fallback": brief["assignee_is_fallback"], "runs_as_note": brief["assignee_note"]},
        "assignment_only": _kanban.ASSIGNMENT_ONLY,
        "head_seat": run.get("head_seat"),
        "created_at": run.get("created_at"),
        "items": items,
        "confirm_code": _tasks.goal_confirm_code(run),
    }


@router.get("/gate-decisions")
def gate_decisions(limit: int = 50):
    """The Type 1 gate's audit log, newest first — what the gate WOULD
    have stopped (warn mode) and what it allowed on a ticket. Same shape
    as /activity's history rows. Only hashes are ever returned, never
    argument values."""
    _require_db()
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0 or limit > 100:
        raise HTTPException(status_code=400, detail="limit must be an integer from 0 to 100.")
    try:
        decisions = _tasks.get_gate_decisions(limit=limit)
    except (sqlite3.Error, FileNotFoundError, OSError):
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {
        "generated_at": _now_iso(),
        "decisions": decisions,
        "count": len(decisions),
    }


# ---------------------------------------------------------------------------
# Write routes (POST) — the dashboard acting for the owner.
#
# Each route calls the same tasks.py function the matching chat tool calls,
# with the same validation the chat handler runs, mapped to HTTP codes:
# unknown task/run -> 404 (run) or 400 (run_id in a create body — the chat
# tool takes any run_id, the dashboard only offers existing runs, so an
# unknown one is a bad request), wrong state / not Type 1 -> 409, bad
# input -> 400, registry locked/unavailable -> 503. Responses are the
# sanitized task object (same shape as the GET routes). The host
# authenticates every /api/ call, so the caller is an authenticated Hermes
# user; the history records the actor as the owner acting from the
# dashboard.
# ---------------------------------------------------------------------------

def _write_task_or_404(task_id: str) -> dict:
    """Fetch a task for a write route, or 404. DB errors become 503."""
    try:
        task = _tasks.get_task(task_id)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task


def _text_field(body: dict, name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(status_code=400, detail="%s is required text." % name)
    return value.strip()


def _optional_text(body: dict, name: str) -> Optional[str]:
    value = body.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="%s must be text." % name)
    return value


@router.post("/tasks")
def create_task_route(body: dict):
    _require_db()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object.")
    # Run is optional: with none chosen, the task gets its own run (goal =
    # the title, head seat = the task's seat). Picking a run is only for
    # grouping a task into an existing one.
    run_id = _optional_text(body, "run_id")
    run_id = run_id.strip() if run_id and run_id.strip() else None
    seat = _text_field(body, "seat")
    title = _text_field(body, "title")
    if _orch is None:
        raise HTTPException(status_code=503, detail="roster unavailable")
    canonical_seat = _orch.normalize_seat(seat)
    if canonical_seat is None:
        raise HTTPException(status_code=400, detail="Unknown seat. Valid: %s" % ", ".join(_orch.SEATS))
    due_date = _optional_text(body, "due_date")
    if due_date is not None:
        ok, note = _orch._check_due_date(due_date)
        if not ok:
            raise HTTPException(status_code=400, detail=note)
    description = _optional_text(body, "description") or ""
    task_key = _optional_text(body, "task_key")
    owner = _optional_text(body, "owner")
    model_route = _optional_text(body, "model_route")
    parent_task_id = _optional_text(body, "parent_task_id")
    risk_flags = body.get("risk_flags")
    if risk_flags is not None and not isinstance(risk_flags, list):
        raise HTTPException(status_code=400, detail="risk_flags must be a list.")
    metadata = body.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise HTTPException(status_code=400, detail="metadata must be a JSON object.")
    # Stage 1 gate: optional exact action this task will execute. Stored
    # as tool name + argument hash only; raw values are never stored.
    tool_name = _optional_text(body, "tool_name")
    arguments = body.get("arguments")
    if arguments is not None and not isinstance(arguments, dict):
        raise HTTPException(status_code=400, detail="arguments must be a JSON object.")
    # Review #33: the same Type 1 rules as ceo_task_create. The body can
    # raise the gate, never lower it: risky wording or a recorded action
    # that can change something makes the task Type 1.
    approval_required = bool(body.get("approval_required", False))
    if not approval_required:
        try:
            approval_required = bool(_orch.infer_risk({"task": title, "notes": description}))
        except Exception:
            approval_required = True
    if not approval_required and tool_name and isinstance(arguments, dict):
        try:
            approval_required = bool(_gate._is_type1(tool_name, arguments) or _gate._watch_reason(tool_name))
        except Exception:
            approval_required = True   # cannot classify the action: fail closed
    try:
        if run_id is not None:
            _run = _tasks.get_task_run(run_id)
            if _run is None:
                raise HTTPException(status_code=400, detail="unknown run_id")
            if _run.get("status") in (_tasks.GOAL_DRAFT, _tasks.GOAL_DISCARDED):
                raise HTTPException(status_code=409, detail="That run is a goal %s; it takes no tasks." % _run.get("status"))
        task_id = _tasks.create_task(
            run_id=run_id,
            new_run_goal=title if run_id is None else None,
            seat=canonical_seat,
            title=title,
            description=description,
            task_key=task_key,
            due_date=due_date,
            owner=owner,
            model_route=model_route,
            approval_required=approval_required,
            risk_flags=risk_flags or [],
            parent_task_id=parent_task_id,
            metadata=metadata or {},
            tool_name=tool_name,
            arguments=arguments,
        )
        task = _tasks.get_task(task_id)
    except HTTPException:
        raise
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if task is None:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return _public_task(task)


@router.post("/runs/{run_id}/confirm")
def confirm_goal_route(run_id: str, body: Optional[dict] = None):
    """Owner confirms a drafted goal (v0.7 phase 2): with the code shown on
    the draft card, every task is created and Type 2 tasks are assigned."""
    _require_db()
    confirm = None
    if body is not None:
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="request body must be a JSON object.")
        confirm = _optional_text(body, "confirm")
    try:
        run = _tasks.get_task_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        out = _tasks.confirm_goal(run_id, confirm, "owner (dashboard)", owner_for=_goal_owner_for)
    except HTTPException:
        raise
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not out["ok"]:
        detail = {"code_mismatch": "Confirm the exact breakdown shown: confirm code missing or wrong.",
                  "not_draft": "That run is not a draft (it may have just been confirmed or discarded).",
                  "not_found": "run not found"}.get(out["reason"], out["reason"])
        raise HTTPException(status_code=404 if out["reason"] == "not_found" else 409, detail=detail)
    return {"run_id": run_id, "task_ids": out["task_ids"], "assigned": out["assigned"],
            "awaiting_approval": out["awaiting_approval"]}


@router.get("/runs/{run_id}/board-cards")
def board_cards(run_id: str, board: Optional[str] = None):
    """v0.8.0: what the owner reads before confirming a run's cards."""
    _require_db()
    try:
        view = _public_board_cards(run_id, (board or "").strip() or None if isinstance(board, str) else None)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if view is None:
        raise HTTPException(status_code=404, detail="No run with that id to confirm. A goal draft is confirmed on its own card.")
    return view


@router.post("/runs/{run_id}/board-confirm")
def board_confirm_route(run_id: str, body: Optional[dict] = None):
    """v0.8.0: the owner confirms exactly the cards shown (/board-confirm with
    a tap). It hands out work; it approves nothing and starts nothing: the
    agent, or the owner with /ceo-board, puts them on the board."""
    _require_db()
    if body is not None and not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object.")
    body = body or {}
    code, board = _optional_text(body, "confirm"), (_optional_text(body, "board") or "").strip() or None
    try:
        out = _kanban.confirm_cards(run_id, code, "owner (dashboard)", board)
        if out["ok"]:
            _tasks.note_board_request(run_id, board, False)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not out["ok"]:
        if out["reason"] == "not_found":
            raise HTTPException(status_code=404, detail="run not found")
        raise HTTPException(status_code=409, detail={
            "nothing_to_confirm": "Nothing to confirm: this run's cards are confirmed already.",
        }.get(out["reason"], "These cards changed since the page loaded. Read them again before you confirm."))
    return {"run_id": run_id, "confirmed": out["count"], "board": out["board"],
            "next": "Say \"put it on the board\" in chat, or type /ceo-board %s, to start it." % run_id}


@router.get("/business-review")
def business_review_route(days: int = 30):
    """v0.8.0: how the work is going, the same data as /ceo-review."""
    _require_db()
    try:
        review = _review.review(days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="%s." % exc)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    review["text"] = _review.render(review)
    return review


@router.post("/business-review")
def business_review_money_route(body: dict):
    """v0.8: the same review with the money from one spreadsheet the owner
    picks in the browser. The file is read in memory for this answer; it is
    not saved, logged or sent anywhere."""
    _require_db()
    body = _body_obj(body)
    days, name, data = body.get("days", 30), body.get("file_name"), body.get("content_base64")
    if not isinstance(name, str) or not name.strip() or not isinstance(data, str):
        raise HTTPException(status_code=400, detail="Need file_name and content_base64.")
    if len(data) > _money.MAX_BYTES * 4 // 3 + 8:
        raise HTTPException(status_code=413, detail="That file is too big. Export just the dates you need.")
    try:
        content = base64.b64decode(data, validate=True)
        review = _review.add_money(_review.review(days), name, content)
    except _money.MoneyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:   # a bad length of days, or not base64
        raise HTTPException(status_code=400, detail="%s." % str(exc).rstrip("."))
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    review["text"] = _review.render(review)
    return review


@router.get("/decisions")
def list_decisions(search: Optional[str] = None, state: Optional[str] = None, limit: int = 50):
    """v0.8.0: the decision log, newest first."""
    _require_db()
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise HTTPException(status_code=400, detail="limit must be an integer 1-200.")
    if state is not None and state not in _decision_log.STATE_WORDS:
        raise HTTPException(status_code=400, detail="state must be one of: %s." % ", ".join(_decision_log.STATE_WORDS))
    if search is not None and not isinstance(search, str):
        raise HTTPException(status_code=400, detail="search must be text.")
    try:
        rows = _decision_log.find(search or "", state=state, limit=limit)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {"generated_at": _now_iso(), "decisions": [_decision_log.public(r) for r in rows], "count": len(rows),
            "waiting": _decisions_waiting(), "note": "Saying yes records your choice. It approves no task, payment or message."}


@router.post("/decisions/{decision_id}/answer")
def answer_decision(decision_id: str, body: Optional[dict] = None):
    """v0.8.0: the owner says yes or no to a logged decision (/decide)."""
    _require_db()
    said = body.get("answer") if isinstance(body, dict) else None
    if said not in ("yes", "no"):
        raise HTTPException(status_code=400, detail='answer must be "yes" or "no".')
    try:
        out = _decision_log.answer(decision_id, said == "yes", "owner (dashboard)")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not out["ok"]:
        if out["reason"] == "not_found":
            raise HTTPException(status_code=404, detail="decision not found")
        raise HTTPException(status_code=409, detail="That decision was answered already.")
    return _decision_log.public(out["decision"])


@router.post("/runs/{run_id}/discard")
def discard_goal_route(run_id: str, body: Optional[dict] = None):
    _require_db()
    try:
        out = _tasks.discard_goal(run_id)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not out["ok"]:
        if out["reason"] == "not_found":
            raise HTTPException(status_code=404, detail="run not found")
        raise HTTPException(status_code=409, detail="That run is not a draft.")
    return {"run_id": run_id, "run_status": _tasks.GOAL_DISCARDED}


def _goal_owner_for(seat: str) -> str:
    """Same rule as kanban_bridge.profile_for: the seat's bound profile in
    one-profile-per-seat mode, else this install's own profile."""
    try:
        bound = (_seats.load() or {}).get(seat) if _seats is not None else None
    except Exception:
        bound = None
    return bound or _tasks.current_profile()


@router.post("/tasks/{task_id}/approve")
def approve_task_route(task_id: str, body: Optional[dict] = None):
    _require_db()
    task = _write_task_or_404(task_id)
    if not task.get("approval_required"):
        raise HTTPException(status_code=409, detail="Task does not require approval (not a Type 1 task)")
    if task.get("status") != "proposed":
        raise HTTPException(status_code=409, detail="Task is in '%s' state, not 'proposed'. Can only approve proposed tasks." % task.get("status"))
    # Stage 1 gate: optional exact action (tool_name + arguments) in the
    # body. When given here it is recorded on the task and a one-time
    # ticket is minted for it; when the task already names an action,
    # that one is used instead. Raw values are never stored — only the hash.
    tool_name = None
    arguments = None
    confirm = None
    if body is not None:
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="request body must be a JSON object.")
        tool_name = _optional_text(body, "tool_name")
        confirm = _optional_text(body, "confirm")
        arguments = body.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            raise HTTPException(status_code=400, detail="arguments must be a JSON object.")
    # Review #16: a recorded action is approved only with its confirm code,
    # which the approval card shows next to the redacted action — so the
    # approval names the exact action the owner was shown.
    code = _tasks.confirm_code(task.get("action_args_hash")) if task.get("action_tool") else None
    if code and (confirm or "").strip().lower() != code:
        raise HTTPException(status_code=409, detail="Approve the exact action shown: confirm code missing or wrong.")
    # Stage 2 part 1: an approval may carry the owner's passkey answer to
    # POST /tasks/{id}/approve/passkey; the ticket then carries its signature.
    passkey = None
    pk = body.get("passkey") if isinstance(body, dict) else None
    if pk is not None:
        if not isinstance(pk, dict):
            raise HTTPException(status_code=400, detail="passkey must be a JSON object.")
        try:
            passkey = _tasks.take_passkey_approval(pk.get("challenge_id"), task_id, pk.get("credential"))
        except _tasks.PasskeyError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except sqlite3.Error:
            raise HTTPException(status_code=503, detail="task registry unavailable")
    names_action = bool(code or (tool_name and arguments is not None))
    if passkey is None and names_action and _passkey_call(_tasks.signed_gate_settings)["mode"] == "block":
        raise HTTPException(status_code=409, detail="Blocking is on, so approving this takes your passkey. "
                            "Open the dashboard in your browser, at the address where you set up your passkey.")
    try:
        ok = _tasks.approve_task(task_id, "owner", note="Type 1 approval granted (dashboard%s)" % (", passkey" if passkey else ""),
                                 tool_name=tool_name, arguments=arguments,
                                 minted_via="passkey" if passkey else "dashboard", passkey=passkey)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not ok:
        raise HTTPException(status_code=409, detail="Task could not be approved (it may have moved already)")
    stored = _tasks.get_task(task_id)
    public = _public_task(stored)
    action_tool = stored.get("action_tool") if stored else None
    action_hash = stored.get("action_args_hash") if stored else None
    token = _tasks.get_live_token(task_id, action_tool, action_hash) if action_tool and action_hash else None
    public["token_minted"] = bool(token)
    public["token_id"] = token.get("token_id") if token else None
    public["passkey_signed"] = bool(token and token.get("passkey_cred"))
    return public


# ---------------------------------------------------------------------------
# Owner passkeys (Stage 2 part 1). The browser does the WebAuthn ceremony;
# these routes hand out one-time challenges and check the answers. Only
# public keys are stored. ``origin`` is the dashboard page's own origin
# (location.origin): passkeys need https, or http on localhost.
# ---------------------------------------------------------------------------

def _passkey_call(fn, *args):
    try:
        return fn(*args)
    except _tasks.PasskeyError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")


def _body_obj(body) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object.")
    return body


@router.get("/passkeys")
def passkeys_route():
    _require_db()
    out = _passkey_call(_tasks.passkey_summary)
    out["generated_at"] = _now_iso()
    return out


@router.post("/passkeys/register/begin")
def passkey_register_begin(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.begin_passkey_registration, _optional_text(body, "origin") or "",
                         _optional_text(body, "label"))


@router.post("/passkeys/register/finish")
def passkey_register_finish(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.finish_passkey_registration, body.get("challenge_id"), body.get("credential"))


@router.post("/passkeys/register/endorse")
def passkey_register_endorse(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.endorse_passkey_registration, body.get("challenge_id"), body.get("credential"))


@router.post("/passkeys/remove/begin")
def passkey_remove_begin(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.begin_passkey_removal, body.get("credential_id"),
                         _optional_text(body, "origin") or "")


@router.post("/passkeys/remove/finish")
def passkey_remove_finish(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.finish_passkey_removal, body.get("challenge_id"), body.get("credential"))


# Stage 2: settings that could switch the gate off count only when a passkey
# signed them: the shell / file-write allow list, and warn or block.

def _block_blockers(cfg: dict) -> list:
    """Plain reasons block mode can't be switched on yet. ``cfg`` is the
    running agent's snapshot; the gate forces ``strict`` once signed."""
    out = []
    if cfg.get("policy") != "strict":
        out.append("Set the gate policy to strict: run hermes config set plugins.entries.ceo-pack.settings.gate_policy strict "
                   "in a terminal, then restart Hermes.")
    elif cfg.get("can_block") is not True:
        out.append("Restart Hermes, so your agent runs this version of myCEO Pack.")
    profiles = _seats.seat_install_profiles() if _seats is not None else []
    versions = _seats.installed_versions(profiles) if profiles else {}
    missing = [p for p in profiles if not versions.get(p)]
    # The version number alone can't tell: a copy without block mode may share it.
    behind = sorted(set(_seats.outdated_profiles(versions, _seats.own_version()))
                    | {p for p, ok in _seats.can_block(profiles).items() if versions.get(p) and not ok}) if profiles else []
    if missing:
        out.append("These seat agents don't have myCEO Pack yet: %s. Use Get connected on the Team tab." % ", ".join(missing))
    if behind:
        out.append("These seat agents run an older myCEO Pack: %s. Use Get connected on the Team tab." % ", ".join(behind))
    return out


def _gate_config() -> dict:
    snap = _orch.read_roster_snapshot(_tasks.roster_snapshot_path()) or {}
    return snap.get("gate") if isinstance(snap.get("gate"), dict) else {}

@router.get("/gate/settings")
def gate_settings_route():
    """What the install config lists, and what the owner signed. The config
    part comes from the agent's roster snapshot: for display only."""
    _require_db()
    signed = _passkey_call(_tasks.signed_gate_settings)
    cfg = _gate_config()
    on = signed["mode"] == "block"
    listed = [t for t in (cfg.get("allow_tools") if isinstance(cfg.get("allow_tools"), list) else [])
              if isinstance(t, str)][:200]
    risky = sorted({t for t in listed if _gate_paths is None or _gate_paths.voids_gate(t)})
    return {
        "generated_at": _now_iso(),
        "policy": "strict" if cfg.get("policy") == "strict" else "narrow",
        "signed_mode": signed["mode"],
        "blocking": on,
        "blockers": [] if on else _block_blockers(cfg),
        "seat_agents": _seats.seat_install_profiles() if _seats is not None else [],
        "signed_allow": signed["allow"],
        "signed_risky": [t for t in signed["allow"] if _gate_paths is None or _gate_paths.voids_gate(t)],
        "low_risk": _passkey_call(_tasks.low_risk_tools, signed["allow"]),
        "risky_tools": [{"tool": t, "signed": t in signed["allow"]} for t in risky],
        "invalid_count": signed["invalid"],
    }


@router.post("/gate/settings/begin")
def gate_setting_begin(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    kind = _gate_kind(body)
    if kind == "mode" and body.get("value") == "block":
        blockers = _block_blockers(_gate_config())
        if blockers:
            raise HTTPException(status_code=409, detail=" ".join(blockers))
    return _passkey_call(_tasks.begin_gate_setting, kind, body.get("value"), _optional_text(body, "origin") or "")


def _gate_kind(body: dict) -> str:
    if body.get("kind") not in _tasks.GATE_SETTING_KINDS:
        raise HTTPException(status_code=400, detail="That setting can't be signed.")
    return body["kind"]


@router.post("/gate/settings/finish")
def gate_setting_finish(body: Optional[dict] = None):
    _require_db()
    body = _body_obj(body)
    return _passkey_call(_tasks.finish_gate_setting, body.get("challenge_id"), body.get("credential"),
                         _gate_kind(dict({"kind": "allow"}, **body)))   # pages from before part 3 send no kind


@router.get("/gate/dry-run")
def gate_dry_run_route():
    """What block mode would have paused in the last 7 days, by tool."""
    _require_db()
    try:
        out = _tasks.gate_dry_run()
    except (sqlite3.Error, FileNotFoundError, OSError):
        raise HTTPException(status_code=503, detail="task registry unavailable")
    out["generated_at"] = _now_iso()
    return out


@router.post("/tasks/{task_id}/approve/passkey")
def approve_passkey_begin(task_id: str, body: Optional[dict] = None):
    """Start a passkey approval: checks the confirm code like /approve,
    then returns the WebAuthn request for exactly this task's action."""
    _require_db()
    body = _body_obj(body)
    task = _write_task_or_404(task_id)
    code = _tasks.confirm_code(task.get("action_args_hash")) if task.get("action_tool") else None
    if not code:
        raise HTTPException(status_code=409, detail="This task has no recorded action to sign.")
    if (_optional_text(body, "confirm") or "").strip().lower() != code:
        raise HTTPException(status_code=409, detail="Approve the exact action shown: confirm code missing or wrong.")
    shown = body.get("shown")
    if shown is not None and not isinstance(shown, str):
        raise HTTPException(status_code=400, detail="shown must be text.")
    return _passkey_call(_tasks.begin_passkey_approval, task_id, _optional_text(body, "origin") or "", shown)


@router.post("/tasks/{task_id}/verify")
def verify_task_route(task_id: str, body: Optional[dict] = None):
    """Owner verifies a completed task (security review #21). Needs a host
    observation of the task's recorded action; see tasks.verify_task."""
    _require_db()
    _write_task_or_404(task_id)
    note = None
    if body is not None:
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="request body must be a JSON object.")
        note = _optional_text(body, "note")
    try:
        out = _tasks.verify_task(task_id, "owner (dashboard)", note=note)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not out["ok"]:
        raise HTTPException(status_code=409, detail="Task not verified: %s" % out["reason"])
    public = _public_task(_tasks.get_task(task_id))
    public["evidence"] = out["evidence"]
    return public


@router.post("/tasks/{task_id}/reject")
def reject_task_route(task_id: str, body: Optional[dict] = None):
    _require_db()
    task = _write_task_or_404(task_id)
    if task.get("status") != "proposed":
        raise HTTPException(status_code=409, detail="Task is in '%s' state, not 'proposed'. Can only reject proposed tasks." % task.get("status"))
    note = ""
    if body is not None:
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="request body must be a JSON object.")
        note = body.get("note") or ""
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="note must be text.")
    try:
        ok = _tasks.update_task_status(task_id, "rejected", actor="owner (dashboard)", note=note or "Rejected from the dashboard")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid status")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not ok:
        raise HTTPException(status_code=409, detail="Task could not be rejected (it may have moved already)")
    return _public_task(_tasks.get_task(task_id))


@router.post("/tasks/{task_id}/ask-again")
def ask_again_route(task_id: str, body: Optional[dict] = None):
    """v0.8: a failed Type 1 task goes back to waiting for the owner's
    approval. Approves nothing; the approve routes do that as before."""
    _require_db()
    task = _write_task_or_404(task_id)
    try:
        outcome = _tasks.ask_again(task_id, actor="owner (dashboard)", note="Asked again from the dashboard")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if outcome != "asked":
        detail = {"not_type1": "This task needs no approval. Start it again instead.",
                  "not_failed": "Task is '%s'. Only a failed task can be asked again." % task.get("status"),
                  "hermes_retries": "Hermes Kanban is about to try this again by itself."}.get(
                      outcome, "The task moved just now. Reload and try again.")
        raise HTTPException(status_code=409, detail=detail)
    return _public_task(_tasks.get_task(task_id))


@router.post("/tasks/{task_id}/start")
def start_task_route(task_id: str, body: Optional[dict] = None):
    """Owner starts an assigned task (assigned -> running). Before v0.6.0
    nothing in the dashboard could do this, so a task created and assigned
    by hand could never reach running, and so could never be completed. A
    blocked or failed task can be restarted the same way."""
    _require_db()
    task = _write_task_or_404(task_id)
    status = task.get("status")
    if status not in ("assigned", "blocked", "failed"):
        if status == "running":
            detail = "Task is already running."
        elif status in ("proposed", "approved"):
            detail = "Task is '%s'. Assign it to a seat first, then start it." % status
        else:
            detail = "Task is '%s'. A %s task cannot be started." % (status, status)
        raise HTTPException(status_code=409, detail=detail)
    if status == "failed" and task.get("approval_required") and task.get("action_tool"):
        raise HTTPException(status_code=409, detail="This task failed, and its approval was for that one try. Ask again, then approve it.")
    try:
        ok = _tasks.update_task_status(task_id, "running", actor="owner (dashboard)", note="Started from the dashboard")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not ok:
        raise HTTPException(status_code=409, detail="Task could not be started (it may have moved already)")
    return _public_task(_tasks.get_task(task_id))


@router.post("/tasks/{task_id}/complete")
def complete_task_route(task_id: str, body: Optional[dict] = None):
    _require_db()
    task = _write_task_or_404(task_id)
    status = task.get("status")
    if status != "running":
        if status in ("completed", "verified", "rejected"):
            detail = "Task is already '%s'. A %s task cannot be completed again." % (status, status)
        else:
            detail = "Task is '%s', not 'running'. Only a running task can be marked complete." % status
        raise HTTPException(status_code=409, detail=detail)
    try:
        ok = _tasks.complete_task(task_id, actor="owner (dashboard)", note="Marked complete from the dashboard")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if not ok:
        raise HTTPException(status_code=409, detail="Task could not be completed (it may have moved already)")
    return _public_task(_tasks.get_task(task_id))


@router.get("/org")
def org_route():
    """Org setup: mode (single / seats / not chosen) and the org-wide switch."""
    if _org is None:
        raise HTTPException(status_code=503, detail="org state unavailable")
    state = _org.load()
    out = {"status": "success", "mode": state["mode"], "ceo_on": state["ceo_on"],
           "mode_labels": dict(_org.MODE_LABELS)}
    if _seats is not None and state["mode"] == "seats":
        # Seat profiles that need their own CEO Pack, and Hermes' own command
        # to do it. The page checks each profile and shows what's missing.
        need = _seats.seat_install_profiles()
        out["seat_profiles"] = need
        out["install"] = _seats.install_commands(need)
        out["installed"] = _seats.check_installed(need)
    return out


@router.post("/org/mode")
def org_mode_route(body: dict):
    """Owner picks how CEO Pack runs the C-suite. ``single`` creates and
    installs nothing. ``seats`` only records the choice; the org chart then
    sets up each seat with POST /seats/{seat}/profile, one at a time."""
    if _org is None:
        raise HTTPException(status_code=503, detail="org state unavailable")
    mode = (body or {}).get("mode") if isinstance(body, dict) else None
    if mode not in _org.MODES:
        raise HTTPException(status_code=400, detail="mode must be 'single' or 'seats'.")
    try:
        state = _org.set_mode(mode)
    except OSError:
        raise HTTPException(status_code=503, detail="org state could not be saved")
    return {"status": "success", "mode": state["mode"], "ceo_on": state["ceo_on"]}


@router.post("/org/on")
def org_on_route(body: dict):
    """The org-wide CEO switch, same as /ceo on|off in any seat."""
    if _org is None:
        raise HTTPException(status_code=503, detail="org state unavailable")
    on = (body or {}).get("on") if isinstance(body, dict) else None
    if not isinstance(on, bool):
        raise HTTPException(status_code=400, detail="on must be true or false.")
    try:
        state = _org.set_on(on, actor="owner (dashboard)")
    except OSError:
        raise HTTPException(status_code=503, detail="org state could not be saved")
    return {"status": "success", "mode": state["mode"], "ceo_on": state["ceo_on"]}


@router.get("/seats/install")
def seat_install_status_route():
    """Which seat profiles have CEO Pack yet, and Hermes' own commands for
    the owner to run. Read-only: CEO Pack never installs or enables itself in
    another profile and never writes another profile's config."""
    if _seats is None:
        raise HTTPException(status_code=503, detail="setup unavailable")
    profiles = _seats.seat_install_profiles()
    versions = _seats.installed_versions(profiles)
    current = _seats.own_version()
    outdated = _seats.outdated_profiles(versions, current)
    return {"status": "success", "profiles": profiles,
            "installed": _seats.check_installed(profiles),
            "commands": _seats.install_commands(profiles),
            "versions": versions, "current_version": current, "outdated": outdated,
            "update_commands": _seats.install_commands(outdated, force=True) if outdated else None}


@router.get("/seats/profiles")
def seat_profiles_route():
    """Which seats have their own Hermes agent, and the name each would get."""
    if _seats is None or _orch is None:
        raise HTTPException(status_code=503, detail="roster unavailable")
    _seed_roster()
    return {"status": "success", "seats": _seats.status()}


@router.post("/seats/{seat}/profile")
def seat_profile_route(seat: str, body: Optional[dict] = None):
    """Give one seat its own Hermes agent (owner action from the org chart).

    Body, one of:

    - ``{"profile": "<name>"}``: bind that existing profile.
    - ``{"create": true, "share_keys": bool}``: the owner picked "create".
      A new profile is made through Hermes' own provision_profile. It copies
      nothing unless the owner also ticked "share my API keys", and never
      copies logins.
    - ``{}``: link an agent the owner already has, if one clearly matches.
      Never creates anything: with no match the seat stays unbound
      (``needs_choice``) and the page asks the owner.
    """
    if _seats is None or _orch is None:
        raise HTTPException(status_code=503, detail="roster unavailable")
    if _org is not None and _org.load()["mode"] != "seats":
        raise HTTPException(status_code=409, detail=(
            "Seat profiles are only for 'One profile per seat'. Pick that option first; "
            "All-in-one never creates or changes profiles."))
    _seed_roster()
    canon = _orch.normalize_seat(seat)
    if canon is None:
        raise HTTPException(status_code=400, detail="Unknown seat. Valid: %s" % ", ".join(_orch.SEATS))
    body = body if isinstance(body, dict) else {}
    wanted = body.get("profile")
    if isinstance(wanted, str) and wanted.strip():
        ok, err = _seats.bind(canon, wanted.strip())
        if not ok:
            raise HTTPException(status_code=400, detail=err)
        result = {"seat": canon, "outcome": "bound", "profile": wanted.strip()}
    elif body.get("create") is True:
        result = _seats.provision(canon, share_keys=body.get("share_keys") is True)
        if result.get("outcome") == "error":
            raise HTTPException(status_code=502, detail=result.get("error") or "profile creation failed")
    else:
        result = _seats.link_existing(canon)
        if result.get("outcome") == "error":
            raise HTTPException(status_code=502, detail=result.get("error") or "linking failed")
    # Installing CEO Pack into the seat's profile is the owner's step, with
    # Hermes' own commands (GET /seats/install lists them).
    return {"status": "success", **result}


CHAT_TEXT_MAX = 4000
# Review #32: a chat session id is an opaque token from Hermes; anything
# outside this shape is refused rather than turned into a task key.
_CHAT_SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}")


@router.post("/chat/turn")
def chat_turn_route(body: dict):
    """One chat turn from the chat bar into the registry.

    The chat bar talks to Hermes directly, so without this a message to a
    seat never reaches the task board or the Live dot. The first message
    of a chat session opens a task for the seat (assigned, then running);
    later turns log activity on it. See ``tasks.record_chat_turn``.
    """
    _require_db()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object.")
    seat = _text_field(body, "seat")
    session_id = _text_field(body, "session_id")
    if not _CHAT_SESSION_RE.fullmatch(session_id):
        raise HTTPException(status_code=400, detail="session_id is not a valid chat session id.")
    phase = _optional_text(body, "phase") or "submit"
    if phase not in ("submit", "done"):
        raise HTTPException(status_code=400, detail="phase must be 'submit' or 'done'.")
    text = (_optional_text(body, "text") or "")[:CHAT_TEXT_MAX]
    if phase == "submit" and not text.strip():
        raise HTTPException(status_code=400, detail="text is required when phase is 'submit'.")
    if _orch is None:
        raise HTTPException(status_code=503, detail="roster unavailable")
    canonical_seat = _orch.normalize_seat(seat)
    if canonical_seat is None:
        raise HTTPException(status_code=400, detail="Unknown seat. Valid: %s" % ", ".join(_orch.SEATS))
    try:
        task = _tasks.record_chat_turn(canonical_seat, session_id, text, phase, actor="owner (chat bar)")
    except _tasks.ChatSeatMismatch:
        # Review #32: a chat session belongs to the seat it opened with; a
        # turn naming another seat never attaches to (or lights) that task.
        raise HTTPException(status_code=409, detail="That chat session belongs to another seat.")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    return {"status": "success", "task": _public_task(task) if task else None}


@router.post("/tasks/{task_id}/assign")
def assign_task_route(task_id: str, body: dict):
    _require_db()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object.")
    owner = _text_field(body, "owner")
    model_route = _optional_text(body, "model_route")
    task = _write_task_or_404(task_id)
    try:
        outcome, stored = _tasks.try_assign_task(task_id, owner, model_route, actor="owner (dashboard)")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="task registry unavailable")
    if outcome == "refused":
        raise HTTPException(status_code=409, detail="Task is in '%s' state. Can only assign approved/proposed tasks." % task.get("status"))
    if outcome == "awaiting_approval":
        raise HTTPException(status_code=409, detail="Type 1 task is waiting for owner approval; approve it before assigning.")
    if outcome == "conflict":
        raise HTTPException(status_code=409, detail="Task is already assigned to '%s'. Assigning it to '%s' would overwrite the owner — refused. The task keeps its current owner." % (stored.get("owner"), owner))
    # "assigned" and "already_assigned" both return the task; the
    # already-assigned case changed nothing (idempotent re-assign).
    return _public_task(_tasks.get_task(task_id))

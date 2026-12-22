"""CEO board on Hermes Kanban (v0.7 phase 1).

CEO Pack plans; Hermes Kanban runs. ``board_plan`` turns a run's assigned
tasks into card specs the agent creates with Hermes' own ``kanban_create``
tool: one card per seat task, assigned to that seat's Hermes profile, plus a
brief card that waits for all of them (fan-in). Hermes' dispatcher runs the
cards; CEO Pack follows along from what the host reports:

- ``post_tool_call`` on ``kanban_create`` links the new card to its task, by the
  ``ceo-pack:`` idempotency key in the call the host observed;
- Hermes' kanban lifecycle hooks (claimed / completed / blocked) move the linked
  task through CEO Pack's normal lifecycle.

Rules:
- Only *assigned* tasks go on the board, so a Type 1 task is on the board only
  after the owner approved it (assignment already requires that).
- CEO Pack never writes Hermes' board itself: no shell commands, no direct database access, no
  private Hermes imports. The agent uses Hermes' kanban tools; CEO Pack observes.
- A card finishing makes the task *completed*, never *verified*. Only the owner
  verifies (``/task-verify`` or the dashboard).
- Every hook here is best effort and never raises into the host.
"""

import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from . import tasks as _tasks
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks

KEY_PREFIX = "ceo-pack:"
OWNER_OK = ("Nothing external, priced, shipped, legal, financial or irreversible goes ahead "
            "without the owner's explicit OK in chat.")
ACTOR = "hermes-kanban"
_SUMMARY_MAX = 400


def card_key(ceo_task_id: str) -> str:
    return "%stask:%s" % (KEY_PREFIX, ceo_task_id)


def brief_key(run_id: str) -> str:
    return "%srun:%s:brief" % (KEY_PREFIX, run_id)


def parse_key(key: Any) -> Optional[tuple]:
    """("task", ceo_task_id) | ("brief", run_id) | None."""
    if not isinstance(key, str) or not key.startswith(KEY_PREFIX):
        return None
    rest = key[len(KEY_PREFIX):]
    if rest.startswith("task:") and len(rest) > 5:
        return ("task", rest[5:])
    if rest.startswith("run:") and rest.endswith(":brief") and len(rest) > 10:
        return ("brief", rest[4:-6])
    return None


def _seat_profiles():
    try:
        from . import seat_profiles
    except ImportError:
        import seat_profiles
    return seat_profiles


def _orch():
    try:
        from . import orchestration
    except ImportError:
        import orchestration
    return orchestration


def profile_for(seat: str, bindings: Optional[dict] = None) -> str:
    """The Hermes profile a seat's card is assigned to: the seat's bound
    profile in one-profile-per-seat mode, else this agent's own profile."""
    if bindings is None:
        try:
            bindings = _seat_profiles().load()
        except Exception:
            bindings = {}
    prof = (bindings or {}).get(seat)
    return prof or _tasks.current_profile()


def _card_body(task: dict) -> str:
    seat = task.get("seat") or ""
    lines = [
        (task.get("description") or task.get("title") or "").strip(),
        "",
        "Seat: %s" % seat,
        "CEO Pack task: %s" % task.get("id"),
        "",
        "When you finish, complete this card with a short summary: what you did and where the result is. "
        "If you need the owner's input, block the card and say what you need.",
        OWNER_OK,
    ]
    return "\n".join(lines).strip()


def _skip_reason(task: dict, linked: dict) -> Optional[str]:
    tid = task.get("id")
    if tid in linked:
        return "already on the board as card %s" % linked[tid].get("kanban_task_id")
    status = task.get("status")
    if status == "assigned":
        return None
    if status == "proposed":
        if task.get("approval_required"):
            return "Type 1: waits for the owner's approval, then assign it"
        return "not assigned yet (ceo_task_assign)"
    if status == "approved":
        return "approved but not assigned yet (ceo_task_assign)"
    if status in ("running", "blocked"):
        return "already started (%s)" % status
    if status in ("completed", "verified"):
        return "already done (%s)" % status
    return "not runnable (%s)" % status


def board_plan(run_id: str, board: Optional[str] = None, scope=None, db_path: Optional[str] = None) -> dict:
    """Card specs for a run. Changes nothing: the agent creates the cards
    with Hermes' kanban_create, and CEO Pack links them when it sees that."""
    run = _tasks.get_task_run(run_id, db_path)
    if not run:
        return {"status": "error", "error": "Run %s not found" % run_id}
    run_tasks = _tasks.get_tasks_by_run(run_id, db_path)
    if scope is not None:
        run_tasks = [t for t in run_tasks if _tasks.seat_visible(t, scope)]
        if not run_tasks and run.get("head_seat") not in scope:
            return {"status": "error", "error": "Run %s not found" % run_id}
    linked = _tasks.kanban_links_for_tasks([t.get("id") for t in run_tasks], db_path)
    try:
        bindings = _seat_profiles().load(db_path)
    except Exception:
        bindings = {}
    cards, skipped = [], []
    for t in run_tasks:
        why = _skip_reason(t, linked)
        if why:
            skipped.append({"task_id": t.get("id"), "seat": t.get("seat"), "title": t.get("title"), "reason": why})
            continue
        card = {
            "for_task": t.get("id"),
            "seat": t.get("seat"),
            "title": "[%s] %s" % (t.get("seat"), t.get("title")),
            "body": _card_body(t),
            "assignee": profile_for(t.get("seat"), bindings),
            "idempotency_key": card_key(t.get("id")),
        }
        if board:
            card["board"] = board
        cards.append(card)
    head = run.get("head_seat") or getattr(_orch(), "HEAD_SEAT", "CEO")
    brief_linked = any(link.get("kind") == "brief" for link in _tasks.kanban_links_for_run(run_id, db_path))
    brief = None
    if cards and not brief_linked:
        brief = {
            "title": "CEO brief: %s" % (run.get("goal") or "run %s" % run_id),
            "body": ("Every seat card for this goal is done. Write the owner a short CEO brief: what each seat did, "
                     "what is left, and anything that needs the owner's decision. Do not mark anything verified; "
                     "the owner does that in CEO Pack.\n\nCEO Pack run: %s\n%s" % (run_id, OWNER_OK)),
            "assignee": profile_for(head, bindings),
            "idempotency_key": brief_key(run_id),
            "parents": "the task_id values kanban_create returned for the seat cards above",
        }
        if board:
            brief["board"] = board
    steps = []
    if cards:
        steps = [
            "Call Hermes' kanban_create once per card, with exactly these fields (title, body, assignee, idempotency_key%s)."
            % (", board" if board else ""),
            "Then call kanban_create for the brief card, with parents set to the card ids you just got back, so it waits "
            "until every seat is done.",
            "Hermes' dispatcher runs each card as its seat's agent. CEO Pack follows along (running, blocked, done) "
            "on its board. Only the owner marks work verified.",
        ]
    return {
        "status": "ok",
        "run_id": run_id,
        "goal": run.get("goal"),
        "board": board,
        "cards": cards,
        "brief": brief,
        "skipped": skipped,
        "steps": steps,
        "if_kanban_is_missing": (
            "If kanban_create is not available in this chat, the owner can turn Hermes' kanban tools on "
            "(hermes tools enable kanban --platform <platform>) and keep the gateway running so its dispatcher "
            "picks the cards up."),
    }


# ---------- What the host reports ----------

def _parse(result: Any) -> Any:
    if isinstance(result, str):
        try:
            return json.loads(result)
        except ValueError:
            return None
    return result


def _created_id(parsed: Any) -> Optional[str]:
    if not isinstance(parsed, dict):
        return None
    if parsed.get("ok") is False or parsed.get("error"):
        return None
    for key in ("task_id", "id"):
        val = parsed.get(key)
        if isinstance(val, (str, int)) and str(val).strip():
            return str(val).strip()
    inner = parsed.get("task")
    if isinstance(inner, dict):
        return _created_id(inner)
    return None


def observe_kanban_create(args: Any, result: Any, db_path: Optional[str] = None) -> Optional[str]:
    """post_tool_call for kanban_create: link the new card when its
    idempotency key is one of ours. Returns the linked card id or None."""
    try:
        if not isinstance(args, dict):
            return None
        parsed_key = parse_key(args.get("idempotency_key"))
        if not parsed_key:
            return None
        card_id = _created_id(_parse(result))
        if not card_id:
            return None
        kind, ref = parsed_key
        board = args.get("board") if isinstance(args.get("board"), str) else None
        assignee = args.get("assignee") if isinstance(args.get("assignee"), str) else None
        if kind == "task":
            task = _tasks.get_task(ref, db_path)
            if not task:
                return None
            _tasks.link_kanban(card_id, board=board, ceo_task_id=ref, run_id=task.get("run_id"),
                               kind="task", assignee=assignee, db_path=db_path)
        else:
            if not _tasks.get_task_run(ref, db_path):
                return None
            _tasks.link_kanban(card_id, board=board, run_id=ref, kind="brief", assignee=assignee, db_path=db_path)
        return card_id
    except Exception:
        logger.debug("CEO Pack: kanban_create not linked", exc_info=True)
        return None


# Lifecycle moves through CEO Pack's own legal transitions only; a task that
# is not at least assigned (for example a Type 1 task nobody approved) never moves.
_PATHS = {
    "running": {"assigned": ["running"], "blocked": ["running"], "failed": ["running"]},
    "completed": {"assigned": ["running", "completed"], "running": ["completed"],
                  "blocked": ["running", "completed"]},
    "blocked": {"assigned": ["running", "blocked"], "running": ["blocked"]},
}


def _advance(ceo_task_id: str, target: str, note: str, db_path: Optional[str] = None) -> bool:
    task = _tasks.get_task(ceo_task_id, db_path)
    if not task:
        return False
    steps = _PATHS[target].get(task.get("status"))
    if not steps:
        return False
    for step in steps:
        if not _tasks.update_task_status(ceo_task_id, step, actor=ACTOR, note=note, db_path=db_path):
            return False
    return True


def _short(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())
    return text if len(text) <= _SUMMARY_MAX else text[:_SUMMARY_MAX - 1] + "…"


def _on_lifecycle(event: str, kanban_task_id: Any, detail: Any = None, db_path: Optional[str] = None) -> bool:
    if not kanban_task_id:
        return False
    link = _tasks.get_kanban_link(str(kanban_task_id), db_path)
    if not link:
        return False
    card = str(kanban_task_id)
    if event == "claimed":
        _tasks.set_kanban_status(card, "running", db_path)
        target, note = "running", "Hermes Kanban card %s started" % card
    elif event == "completed":
        _tasks.set_kanban_status(card, "done", db_path)
        summary = _short(detail)
        target, note = "completed", "Hermes Kanban card %s done%s" % (card, (": " + summary) if summary else "")
    elif event == "blocked":
        _tasks.set_kanban_status(card, "blocked", db_path)
        reason = _short(detail)
        target, note = "blocked", "Hermes Kanban card %s blocked%s" % (card, (": " + reason) if reason else "")
    else:
        return False
    if link.get("kind") != "task" or not link.get("ceo_task_id"):
        return True
    return _advance(link["ceo_task_id"], target, note, db_path)


def on_kanban_task_claimed(task_id=None, **kwargs) -> None:
    try:
        _on_lifecycle("claimed", task_id)
    except Exception:
        logger.debug("CEO Pack: kanban claimed hook failed", exc_info=True)


def on_kanban_task_completed(task_id=None, summary=None, **kwargs) -> None:
    try:
        _on_lifecycle("completed", task_id, summary)
    except Exception:
        logger.debug("CEO Pack: kanban completed hook failed", exc_info=True)


def on_kanban_task_blocked(task_id=None, reason=None, **kwargs) -> None:
    try:
        _on_lifecycle("blocked", task_id, reason)
    except Exception:
        logger.debug("CEO Pack: kanban blocked hook failed", exc_info=True)


# ---------- Start the cards ourselves (v0.7) ----------
# Without this, the cards only exist if the model goes on to call
# kanban_create once per card. start_on_board calls Hermes' own kanban_create
# tool through Hermes' public tool registry (tools.registry), so Hermes' own
# handler writes the board, with all its checks. CEO Pack still never opens
# Hermes' database or imports its private modules.

def _hermes_dispatch():
    """Hermes' public tool dispatcher when kanban_create is registered, else None."""
    try:
        from tools.registry import registry  # public plugin API (plugin_api.json)
    except Exception:
        return None
    try:
        if registry.get_entry("kanban_create") is None:
            return None
    except Exception:
        return None
    return lambda args: registry.dispatch("kanban_create", args)


def start_on_board(run_id: str, board: Optional[str] = None, scope=None, db_path: Optional[str] = None,
                   dispatch=None) -> dict:
    """Create the run's cards on Hermes Kanban and link them.

    ``dispatch(args) -> result`` calls Hermes' kanban_create; by default it is
    Hermes' own registry. When Kanban is not available the plan comes back
    unchanged with ``started: False`` and a plain reason."""
    plan = board_plan(run_id, board=board, scope=scope, db_path=db_path)
    if plan.get("status") == "error":
        return plan
    if not plan.get("cards"):
        plan.update({"started": False, "created": [], "brief_card": None,
                     "said": "Nothing new to put on the board. Only work the owner already approved and assigned goes on it."})
        return plan
    if dispatch is None:
        dispatch = _hermes_dispatch()
    if dispatch is None:
        plan.update({"started": False, "created": [], "brief_card": None,
                     "said": ("Hermes' Kanban board isn't turned on here, so nothing was put on it. "
                              + plan["if_kanban_is_missing"])})
        return plan

    def _make(spec: dict) -> tuple:
        args = {k: spec[k] for k in ("title", "body", "assignee", "idempotency_key") if spec.get(k)}
        if spec.get("board"):
            args["board"] = spec["board"]
        if isinstance(spec.get("parents"), list):
            args["parents"] = spec["parents"]
        try:
            result = dispatch(args)
        except Exception as exc:  # Hermes returns errors as results; this is a last guard
            return None, str(exc) or "kanban_create failed"
        card_id = observe_kanban_create(args, result, db_path=db_path)
        if card_id:
            return card_id, None
        parsed = _parse(result)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        return None, (str(err) if err else "kanban_create did not return a card id")

    created, failed = [], []
    for card in plan["cards"]:
        card_id, err = _make(card)
        if card_id:
            created.append({"card_id": card_id, "for_task": card["for_task"], "seat": card["seat"],
                            "title": card["title"], "assignee": card["assignee"]})
        else:
            failed.append({"for_task": card["for_task"], "seat": card["seat"], "title": card["title"], "error": err})
    brief_card = None
    if plan.get("brief") and created and not failed:
        brief = dict(plan["brief"])
        brief["parents"] = [c["card_id"] for c in created]
        brief_card, err = _make(brief)
        if not brief_card:
            failed.append({"for_task": None, "seat": "CEO", "title": brief["title"], "error": err})
    n = len(created)
    if failed and not created:
        said = "Nothing went on the board: Hermes refused the cards (%s)." % failed[0]["error"]
    elif failed:
        said = ("Put %d card%s on Hermes' Kanban board, but %d didn't go on. The brief card waits until every seat "
                "card is on the board." % (n, "" if n == 1 else "s", len(failed)))
    else:
        said = ("Put %d card%s on Hermes' Kanban board, one per seat, plus a brief card that waits for all of them. "
                "Hermes runs each card as that seat's agent, and myCEO Pack follows along. Only the owner marks work "
                "verified." % (n, "" if n == 1 else "s"))
    plan.update({"started": bool(created), "created": created, "failed": failed, "brief_card": brief_card,
                 "said": said, "steps": []})
    return plan

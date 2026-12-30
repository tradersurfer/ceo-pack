"""CEO board on Hermes Kanban (v0.7).

CEO Pack plans; Hermes Kanban runs. ``start_on_board`` turns a run's assigned
tasks into Hermes Kanban cards: one per seat task, assigned to that seat's
Hermes profile, plus a brief card that waits for all of them (fan-in). Hermes'
dispatcher runs the cards; CEO Pack follows along from what the host reports:

- ``post_tool_call`` on ``kanban_create`` links the new card to its task, by the
  ``ceo-pack:`` idempotency key in the call the host observed;
- Hermes' kanban lifecycle hooks (claimed / completed / blocked) move the linked
  task through CEO Pack's normal lifecycle, and its worker hooks (exited / stale
  claim) say when a card's agent stopped without finishing (v0.8.0);
- ``sync_run`` reads the cards back with Hermes' own ``kanban_show`` when a run is
  started again or its status is asked for, so a missed hook can't leave a task
  showing the wrong thing.

Rules:
- Only *assigned* tasks go on the board, so a Type 1 task is on the board only
  after the owner approved it (assignment already requires that).
- A card goes on only after the owner confirmed exactly that card: its full
  worker instructions, the profile it runs as, and what it waits for
  (``/goal-confirm`` or ``/board-confirm``). Anything changed since is held.
- Confirming is an assignment. It approves no tool call and mints no ticket.
- Order is Hermes' to enforce: a task's unfinished prerequisites are its card's
  ``parents``, so the dispatcher can't start it early. A task whose prerequisite
  isn't on the board yet stays off it.
- Starting a run again creates only what is missing. Cards already on the board
  are never made twice, replaced or reassigned.
- CEO Pack never writes Hermes' board itself: no shell commands, no direct
  database access, no private Hermes imports. Hermes' own kanban tools do it.
- A card finishing makes the task *completed*, never *verified*. Only the owner
  verifies (``/task-verify`` or the dashboard).
- Every hook here is best effort and never raises into the host.
"""

import hashlib
import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from . import tasks as _tasks
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks

KEY_PREFIX = "ceo-pack:"
FINISH = ("When you finish, complete this card with a short summary: what you did and where the result is. "
          "If you need the owner's input, block the card and say what you need.")
OWNER_OK = ("This card assigns you work. It does not approve any tool call or risky action, and neither did the owner "
            "confirming the plan. Nothing external, priced, shipped, legal, financial or irreversible goes ahead "
            "until the owner approves that exact action. If you need that, block this card and name the exact action.")
CARD_FOOTER = FINISH + "\n" + OWNER_OK
# Said to the owner wherever they confirm an assignment.
ASSIGNMENT_ONLY = ("Confirming hands this work to these agents. It does not approve any tool call, payment, message or "
                   "other risky action. Type 1 tasks still need your separate approval, and that covers at most the one "
                   "exact action it shows you.")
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


def assignee_for(seat: str, bindings: Optional[dict] = None, db_path: Optional[str] = None) -> dict:
    """Who a seat's card runs as: the seat's bound profile in
    one-profile-per-seat mode, else this agent's own profile. ``fallback`` says
    which of the two it is, and ``note`` says it in plain words."""
    if bindings is None:
        try:
            bindings = _seat_profiles().load(db_path)
        except Exception:
            bindings = {}
    bound = (bindings or {}).get(seat)
    if bound:
        return {"profile": bound, "fallback": False, "note": "Runs as %s, the agent linked to %s." % (bound, seat)}
    mine = _tasks.current_profile()
    return {"profile": mine, "fallback": True,
            "note": "Fallback: no agent is linked to %s, so this runs as %s, with that agent's tools and sign-ins."
                    % (seat, mine)}


def profile_for(seat: str, bindings: Optional[dict] = None) -> str:
    """The Hermes profile a seat's card is assigned to (see assignee_for)."""
    return assignee_for(seat, bindings)["profile"]


# ---------- What a card says ----------

def _instructions(task: dict, before: list) -> str:
    """The part of the worker instructions that is this card's own. Built only
    from things that don't change once a task exists, so what the owner
    confirmed stays what the worker gets."""
    lines = [
        (task.get("description") or task.get("title") or "").strip(),
        "",
        "Seat: %s" % (task.get("seat") or ""),
        "CEO Pack task: %s" % task.get("id"),
    ]
    if before:
        lines.append("Comes after: %s. Read what they produced before you start." % "; ".join(
            sorted("%s (%s)" % (d.get("title"), d.get("seat")) for d in before)))
    if task.get("approval_required"):
        lines.append("Type 1: this card exists only because the owner approved the task. If they were shown one exact "
                     "action, the approval covers that action, once. Anything else still needs their approval.")
    return "\n".join(lines).strip()


def _spec(task: dict, before: list, bindings: dict) -> dict:
    """One seat card, exactly as Hermes will get it."""
    who = assignee_for(task.get("seat"), bindings)
    own = _instructions(task, before)
    return {
        "for_task": task.get("id"),
        "seat": task.get("seat"),
        "title": "[%s] %s" % (task.get("seat"), task.get("title")),
        "instructions": own,
        "body": own + "\n\n" + CARD_FOOTER,
        "assignee": who["profile"],
        "assignee_is_fallback": who["fallback"],
        "assignee_note": who["note"],
        "idempotency_key": card_key(task.get("id")),
        "after": sorted(d.get("id") for d in before),
    }


def _brief_spec(run: dict, bindings: dict) -> dict:
    run_id = run.get("run_id")
    head = run.get("head_seat") or getattr(_orch(), "HEAD_SEAT", "CEO")
    who = assignee_for(head, bindings)
    body = ("Every seat card for this goal is done. Write the owner a short CEO brief: what each seat did, "
            "what is left, and anything that needs the owner's decision. Do not mark anything verified; "
            "the owner does that in CEO Pack.\n\nCEO Pack run: %s\n%s" % (run_id, OWNER_OK))
    return {
        "for_task": None,
        "seat": head,
        "title": "CEO brief: %s" % (run.get("goal") or "run %s" % run_id),
        "instructions": body,
        "body": body,
        "assignee": who["profile"],
        "assignee_is_fallback": who["fallback"],
        "assignee_note": who["note"],
        "idempotency_key": brief_key(run_id),
        "after": [],
    }


def _digest(spec: dict) -> str:
    """Hash of everything the owner is confirming about a card."""
    return hashlib.sha256(json.dumps(
        [spec["idempotency_key"], spec["title"], spec["body"], spec["assignee"], spec["after"]],
        ensure_ascii=True).encode("utf-8")).hexdigest()


def _bindings(db_path: Optional[str] = None) -> dict:
    try:
        return _seat_profiles().load(db_path)
    except Exception:
        return {}


def goal_cards(run: dict, db_path: Optional[str] = None) -> dict:
    """The exact cards a goal draft will become, before any task exists:
    what the owner reads and confirms with /goal-confirm or on the dashboard."""
    plan = _tasks.goal_draft(run) or {"items": []}
    bindings = _bindings(db_path)
    items = {}
    for it in plan["items"]:
        n = int(it["n"])
        items[n] = {"id": _tasks.goal_task_id(run["run_id"], n), "seat": it.get("seat"), "title": it.get("title"),
                    "description": it.get("description"), "approval_required": bool(it.get("approval_required"))}
    cards = []
    for it in plan["items"]:
        spec = _spec(items[int(it["n"])], [items[int(d)] for d in it.get("depends_on") or []], bindings)
        spec["item"] = int(it["n"])
        cards.append(spec)
    brief = _brief_spec(run, bindings)
    return {"cards": cards, "brief": brief,
            "digests": {c["idempotency_key"]: _digest(c) for c in cards + [brief]}}


# ---------- The plan ----------

_DONE = ("completed", "verified")
_OUT = ("rejected", "failed")


def _skip_reason(task: dict, linked: dict) -> Optional[tuple]:
    """(state, plain reason) when a task isn't a candidate for a new card."""
    tid = task.get("id")
    if tid in linked:
        return "on_board", "already on the board as card %s" % linked[tid].get("kanban_task_id")
    status = task.get("status")
    if status == "assigned":
        return None
    if status == "proposed":
        if task.get("approval_required"):
            return "waiting_approval", "Type 1: waits for the owner's approval, then assign it"
        return "not_assigned", "not assigned yet (ceo_task_assign)"
    if status == "approved":
        return "not_assigned", "approved but not assigned yet (ceo_task_assign)"
    if status in ("running", "blocked"):
        return "started", "already started (%s)" % status
    if status in _DONE:
        return "done", "already done (%s)" % status
    return "closed", "not runnable (%s)" % status


def _why_not_ready(dep: dict, link: Optional[dict], name: str) -> str:
    """Why a task has to wait for *dep*, which has no card on this board."""
    if link:
        return "waits for %s, whose card is on another board (%s)" % (name, link.get("board") or "the default board")
    status = dep.get("status")
    if status == "proposed" and dep.get("approval_required"):
        return "waits for %s, which needs the owner's approval first" % name
    if status in ("proposed", "approved"):
        return "waits for %s, which isn't assigned yet" % name
    if status in _OUT:
        return "comes after %s, which was %s. Plan this part again" % (name, status)
    if status in ("running", "blocked"):
        return "waits for %s, which is being done off the board" % name
    return "waits for %s, which isn't on the board yet" % name


class _Plan:
    """A run read once: its tasks, their order, and the cards already out."""

    def __init__(self, run: dict, board: Optional[str], scope, db_path: Optional[str]):
        self.run, self.scope, self.db_path = run, scope, db_path
        run_id = run["run_id"]
        self.all = _tasks.get_tasks_by_run(run_id, db_path)
        self.visible = [t for t in self.all if scope is None or _tasks.seat_visible(t, scope)]
        # A card the owner archived is off the board: its task may get a new one.
        self.links = [k for k in _tasks.kanban_links_for_run(run_id, db_path) if k.get("status") != "archived"]
        # Finish a run on the board it started on, unless told otherwise.
        self.board = board or next((link.get("board") for link in reversed(self.links)), None)
        self.by_id = {t["id"]: t for t in self.all}
        self.deps = {t["id"]: _tasks.get_task_dependencies(t["id"], db_path) for t in self.all}
        for d in {d for ds in self.deps.values() for d in ds if d not in self.by_id}:
            outside = _tasks.get_task(d, db_path)
            if outside:
                self.by_id[d] = outside
        self.linked = {tid: k for tid, k in _tasks.kanban_links_for_tasks(list(self.by_id), db_path).items()
                       if k.get("status") != "archived"}
        self.brief_link = next((link for link in reversed(self.links) if link.get("kind") == "brief"), None)
        self.confirmed = _tasks.confirmed_cards(run_id, db_path)
        self.bindings = _bindings(db_path)
        self._place()

    def before(self, tid: str) -> list:
        return [self.by_id[d] for d in self.deps.get(tid, []) if d in self.by_id]

    def name(self, task: dict) -> str:
        """A task's title, or only that it exists when this seat can't see it."""
        if self.scope is not None and not _tasks.seat_visible(task, self.scope):
            return "another seat's task"
        return '"%s"' % task.get("title")

    def card_of(self, tid: str) -> Optional[str]:
        """The task's card, when it is on the board this run uses."""
        link = self.linked.get(tid)
        return link.get("kanban_task_id") if link and link.get("board") == self.board else None

    def open_before(self, tid: str) -> list:
        """Ids of the prerequisites that aren't finished."""
        return [d["id"] for d in self.before(tid) if d.get("status") not in _DONE]

    def _place(self) -> None:
        """Split the run into cards that can go on now (prerequisites first),
        and tasks that can't, each with its reason."""
        self.skipped, waiting = [], []
        for t in self.visible:
            why = _skip_reason(t, self.linked)
            if why:
                self.skipped.append(self._skip(t, *why))
            else:
                waiting.append(t)
        candidates = {t["id"] for t in waiting}
        reasons = {}
        moved = True
        while moved:
            moved = False
            for t in waiting:
                tid = t["id"]
                if tid not in candidates:
                    continue
                for d in self.open_before(tid):
                    if self.card_of(d) or d in candidates:
                        continue
                    dep = self.by_id[d]
                    reasons[tid] = _why_not_ready(dep, self.linked.get(d), self.name(dep))
                    candidates.discard(tid)
                    moved = True
                    break
        self.ready, placed = [], set()
        left = [t for t in waiting if t["id"] in candidates]
        while left:
            now = [t for t in left if all(d in placed or self.card_of(d) for d in self.open_before(t["id"]))]
            if not now:
                for t in left:
                    reasons[t["id"]] = "these tasks wait for each other, so none can go first"
                break
            self.ready.extend(now)
            placed.update(t["id"] for t in now)
            left = [t for t in left if t["id"] not in placed]
        for t in waiting:
            if t["id"] in reasons:
                self.skipped.append(self._skip(t, "deferred", reasons[t["id"]]))

    def _skip(self, t: dict, state: str, reason: str) -> dict:
        return {"task_id": t.get("id"), "seat": t.get("seat"), "title": t.get("title"), "state": state, "reason": reason}

    def spec(self, task: dict) -> dict:
        spec = _spec(task, self.before(task["id"]), self.bindings)
        spec["confirmed"] = self.confirmed.get(spec["idempotency_key"]) == _digest(spec)
        return spec

    def brief(self) -> Optional[dict]:
        """The brief card's spec, while it isn't on the board."""
        if self.brief_link:
            return None
        spec = _brief_spec(self.run, self.bindings)
        spec["confirmed"] = self.confirmed.get(spec["idempotency_key"]) == _digest(spec)
        return spec

    def unplaced(self, on_board: dict) -> int:
        """How many of the run's tasks still have no card on this board and
        aren't over. The brief says "every seat card is done", so it waits."""
        return sum(1 for t in self.all if t["id"] not in on_board and t.get("status") not in _DONE + _OUT)

    def finished_card(self, tid: str) -> Optional[str]:
        """The card of a finished task, when Hermes finished it too."""
        link = self.linked.get(tid)
        return self.card_of(tid) if link and link.get("status") == "done" and self.by_id[tid].get("status") in _DONE else None


def _public_card(spec: dict, plan: _Plan, on_board: dict) -> dict:
    out = {k: v for k, v in spec.items() if k not in ("instructions", "after")}
    if plan.board:
        out["board"] = plan.board
    out["waits_for"] = [{"task_id": d["id"], "title": plan.name(d).strip('"'), "card": on_board.get(d["id"]),
                         "done": d.get("status") in _DONE} for d in plan.before(spec["for_task"])] if spec["for_task"] else []
    return out


def _load_plan(run_id: str, board: Optional[str], scope, db_path: Optional[str]):
    run = _tasks.get_task_run(run_id, db_path)
    if not run:
        return None
    plan = _Plan(run, board, scope, db_path)
    if scope is not None and not plan.visible and run.get("head_seat") not in scope:
        return None
    return plan


KANBAN_OFF = ("If kanban_create is not available in this chat, the owner can turn Hermes' kanban tools on "
              "(hermes tools enable kanban --platform <platform>) and keep the gateway running so its dispatcher "
              "picks the cards up.")


def board_plan(run_id: str, board: Optional[str] = None, scope=None, db_path: Optional[str] = None) -> dict:
    """Preview: the cards start_on_board would create now, in order, with the
    full worker instructions and profile of each. Changes nothing."""
    plan = _load_plan(run_id, board, scope, db_path)
    if plan is None:
        return {"status": "error", "error": "Run %s not found" % run_id}
    return _describe(plan)


def _describe(plan: _Plan) -> dict:
    run_id = plan.run["run_id"]
    on_board = {tid: plan.card_of(tid) for tid in plan.by_id if plan.card_of(tid)}
    cards = [_public_card(plan.spec(t), plan, on_board) for t in plan.ready]
    brief = plan.brief()
    if brief and (cards or on_board):
        left = plan.unplaced(dict(on_board, **{t["id"]: "new" for t in plan.ready}))
        brief = _public_card(brief, plan, on_board)
        brief["waits_for"] = "every seat card of this run"
        brief["held"] = ("%d more task%s must be on the board, done or rejected first" % (left, "" if left == 1 else "s")
                         if left else None)
    else:
        brief = None
    steps = []
    if cards or brief:
        steps = ["Show the owner every card in full: its instructions (body), who it runs as, and what it waits for."]
        if not all(c["confirmed"] for c in cards) or (brief and not brief["confirmed"]):
            steps.append("Cards with confirmed: false need the owner to type /board-confirm %s. You can't confirm for them." % run_id)
        steps.append("ceo_board_start puts the confirmed cards on the board in order. Don't create them with kanban_create yourself.")
    return {
        "status": "ok",
        "run_id": run_id,
        "goal": plan.run.get("goal"),
        "board": plan.board,
        "cards": cards,
        "brief": brief,
        "skipped": plan.skipped,
        "steps": steps,
        "assignment_only": ASSIGNMENT_ONLY,
        "if_kanban_is_missing": KANBAN_OFF,
    }


# ---------- The owner confirms the cards (/board-confirm) ----------

def confirm_view(run_id: str, board: Optional[str] = None, db_path: Optional[str] = None) -> Optional[dict]:
    """Every card of a run the owner hasn't confirmed as it stands, in full,
    and the code that confirms exactly these. Includes tasks that can't go on
    yet, so one confirmation covers the run. None: no such run (or a draft,
    which /goal-confirm confirms)."""
    plan = _load_plan(run_id, board, None, db_path)
    if plan is None or plan.run.get("status") in (_tasks.GOAL_DRAFT, _tasks.GOAL_DISCARDED):
        return None
    state = {s["task_id"]: s for s in plan.skipped}
    cards = []
    for t in plan.all:
        if t["id"] in plan.linked or t.get("status") not in ("proposed", "approved", "assigned"):
            continue
        spec = plan.spec(t)
        if spec["confirmed"]:
            continue
        spec.update(item=len(cards) + 1, approval_required=bool(t.get("approval_required")),
                    due_date=t.get("due_date"), before=[d.get("title") for d in plan.before(t["id"])],
                    after_ids=[d["id"] for d in plan.before(t["id"])],
                    later=(state.get(t["id"]) or {}).get("reason") if not t.get("approval_required") or t.get("status") != "proposed" else None)
        cards.append(spec)
    brief = plan.brief()
    if brief and (brief["confirmed"] or not (cards or plan.linked)):
        brief = None
    digests = {c["idempotency_key"]: _digest(c) for c in cards + ([brief] if brief else [])}
    code = _tasks.confirm_code(hashlib.sha256(json.dumps(
        [run_id, plan.board, digests], sort_keys=True).encode("utf-8")).hexdigest()) if digests else None
    return {"run_id": run_id, "goal": plan.run.get("goal"), "board": plan.board, "cards": cards, "brief": brief,
            "digests": digests, "code": code}


def confirm_cards(run_id: str, code: Optional[str], actor: str, board: Optional[str] = None,
                  db_path: Optional[str] = None) -> dict:
    """Owner only: confirm exactly the cards confirm_view showed."""
    view = confirm_view(run_id, board, db_path)
    if view is None:
        return {"ok": False, "reason": "not_found"}
    if not view["code"]:
        return {"ok": False, "reason": "nothing_to_confirm"}
    if (code or "").strip().lower() != view["code"]:
        return {"ok": False, "reason": "code_mismatch"}
    _tasks.confirm_cards(run_id, view["digests"], actor, db_path)
    return {"ok": True, "reason": None, "count": len(view["digests"]), "board": view["board"]}


def render_card(card: dict, tag: str = "") -> str:
    """One card for the owner to read before confirming, nothing left out."""
    own = "\n".join("   > " + line if line else "   >" for line in card["instructions"].split("\n"))
    return "%s%s\n   %s\n   What the agent is told:\n%s" % (card["title"], tag, card["assignee_note"], own)


def render_confirmation(cards: list, brief: Optional[dict], tags: dict) -> str:
    """The full worker instructions of every card. The lines every seat card
    ends with are shown once."""
    out = ["%d. %s" % (c["item"], render_card(c, tags.get(c["item"], ""))) for c in cards]
    if cards:
        out.append("Every card above also ends with:\n" + "\n".join("   > " + line for line in CARD_FOOTER.split("\n")))
    if brief:
        out.append("Last: " + render_card(brief, " (waits for every card above)" if cards else ""))
    return "\n\n".join(out)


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
                  "blocked": ["running", "completed"], "failed": ["running", "completed"]},
    "blocked": {"assigned": ["running", "blocked"], "running": ["blocked"]},
    "failed": {"running": ["failed"]},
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


# ---------- When an agent stops, or a hook was missed (v0.8.0) ----------
# Before this, a card whose agent crashed left its task "running" for good: the
# claimed hook had moved it and nothing ever moved it back.

_IN_LINE = ("ready", "todo", "triage", "scheduled")
_WHY_STOPPED = {"rate_limited": "hit a usage limit", "clean_exit": "stopped without finishing the card",
                "nonzero_exit": "crashed", "signaled": "was shut down", "unknown": "disappeared"}


def _follow_card(link: dict, card_status: Any, detail: str = "", why: str = "", db_path: Optional[str] = None) -> bool:
    """Bring a card's link and task in line with what Hermes says about the
    card. Moves only through the normal lifecycle. True when the task moved."""
    card, kind = link["kanban_task_id"], link.get("kind")
    task_id = link.get("ceo_task_id") if kind == "task" else None
    note, target = "", None
    if card_status == "done":
        state, target = "done", "completed"
        note = "Hermes Kanban card %s done%s" % (card, (": " + detail) if detail else "")
    elif card_status in ("running", "review"):
        state, target = "running", "running"
        note = "Hermes Kanban card %s is being worked on" % card
    elif card_status == "blocked":
        state, target = "blocked", "blocked"
        note = "Hermes Kanban card %s blocked%s" % (card, (": " + detail) if detail else "")
    elif card_status in _IN_LINE:
        state, target = "created", "failed"
        note = "The agent on Hermes Kanban card %s %s. Hermes has the card back in line to try again" % (
            card, why or "stopped")
    elif card_status == "archived":
        state, target = "archived", "failed"
        note = "Hermes Kanban card %s was archived before the work was done" % card
    else:
        return False   # a status this version doesn't know: leave everything as it is
    if link.get("status") != state:
        _tasks.set_kanban_status(card, state, db_path)
    if not task_id:
        return False
    if target == "blocked" and why:
        # The agent died and Hermes gave up on it. Nobody is asking the owner
        # a question here, so the task failed; it isn't waiting for an answer.
        target, note = "failed", "The agent on Hermes Kanban card %s %s and Hermes stopped trying" % (card, why)
    return _advance(task_id, target, note, db_path)


def _read_card(link: dict, dispatch, board: Optional[str] = None) -> Optional[dict]:
    """Hermes' own view of a card (kanban_show), or None when it can't say."""
    call = getattr(dispatch, "tool", None)
    if call is None:
        return None
    args = {"task_id": link["kanban_task_id"]}
    if link.get("board") or board:
        args["board"] = link.get("board") or board
    try:
        shown = call("kanban_show", args)
    except Exception:
        return None
    task = shown.get("task") if isinstance(shown, dict) else None
    return shown if isinstance(task, dict) and task.get("status") else None


def _card_detail(shown: dict) -> str:
    runs = shown.get("runs") if isinstance(shown.get("runs"), list) else []
    last = runs[-1] if runs and isinstance(runs[-1], dict) else {}
    return _short(last.get("summary") or shown["task"].get("result") or "")


def sync_run(run_id: str, dispatch=None, db_path: Optional[str] = None) -> Optional[dict]:
    """Read a run's unfinished cards back from Hermes and put right any task
    a missed hook left behind. None when this chat can't reach Hermes' board.
    {"checked", "moved": [task ids], "unreadable": [card ids]}."""
    return _sync(_tasks.live_kanban_links(run_id=run_id, db_path=db_path), dispatch, db_path)


SYNC_MAX = 40


def sync_live(dispatch=None, db_path: Optional[str] = None) -> Optional[dict]:
    """The same for every run's live cards (at most SYNC_MAX, the ones heard
    from longest ago first), so a brief made after a night of work is true."""
    return _sync(_tasks.live_kanban_links(limit=SYNC_MAX, db_path=db_path), dispatch, db_path)


def refresh() -> None:
    """sync_live for the brief and the review: best effort, never raises."""
    try:
        sync_live()
    except Exception:
        logger.debug("CEO Pack: board not read back", exc_info=True)


def _sync(links: list, dispatch, db_path: Optional[str]) -> Optional[dict]:
    if not links:
        return {"checked": 0, "moved": [], "unreadable": []}
    dispatch = dispatch or _hermes_dispatch()
    if getattr(dispatch, "tool", None) is None:
        return None
    out = {"checked": 0, "moved": [], "unreadable": []}
    for link in links:
        shown = _read_card(link, dispatch)
        if shown is None:
            out["unreadable"].append(link["kanban_task_id"])
            continue
        out["checked"] += 1
        if _follow_card(link, shown["task"]["status"], _card_detail(shown), db_path=db_path):
            out["moved"].append(link.get("ceo_task_id"))
    return out


def _on_worker_gone(kanban_task_id: Any, why: str, retry_status: Any = None, board: Any = None,
                    db_path: Optional[str] = None) -> bool:
    link = _tasks.get_kanban_link(str(kanban_task_id), db_path) if kanban_task_id else None
    if not link:
        return False
    # The hook's retry status is from before Hermes counted this failure, and
    # Hermes may have given up since. Ask the board; fall back to the hook.
    shown = _read_card(link, _hermes_dispatch(), board if isinstance(board, str) else None)
    status = shown["task"]["status"] if shown else (retry_status or "ready")
    if status == "running":
        return False   # already picked up again
    return _follow_card(link, status, _card_detail(shown) if shown else "", why, db_path)


def on_kanban_worker_exited(task_id=None, exit_kind=None, retry_status=None, board=None, **kwargs) -> None:
    try:
        _on_worker_gone(task_id, _WHY_STOPPED.get(str(exit_kind), "stopped"), retry_status, board)
    except Exception:
        logger.debug("CEO Pack: kanban worker-exited hook failed", exc_info=True)


def on_kanban_worker_stale_claim(task_id=None, retry_status=None, board=None, **kwargs) -> None:
    try:
        _on_worker_gone(task_id, "went quiet for too long", retry_status, board)
    except Exception:
        logger.debug("CEO Pack: kanban stale-claim hook failed", exc_info=True)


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
# start_on_board calls Hermes' own kanban tools through Hermes' public tool
# registry (tools.registry), so Hermes' own handlers write the board, with all
# their checks. CEO Pack never opens Hermes' database or imports its private
# modules.

class _HermesBoard:
    """Hermes' kanban tools. Calling it creates a card."""

    def __init__(self, registry):
        self._registry = registry

    def __call__(self, args: dict) -> Any:
        return self._registry.dispatch("kanban_create", args)

    def tool(self, name: str, args: dict) -> Any:
        """Another kanban tool's parsed result, or None when it isn't there."""
        if self._registry.get_entry(name) is None:
            return None
        return _parse(self._registry.dispatch(name, args))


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
    return _HermesBoard(registry)


def _error_of(parsed: Any) -> Optional[str]:
    if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("ok") is False):
        return str(parsed.get("error") or "Hermes refused")
    return None


class _Starter:
    """One start_on_board call: what went on, and what didn't and why."""

    def __init__(self, plan: _Plan, dispatch):
        self.plan, self.dispatch = plan, dispatch
        self.on_board = {tid: plan.card_of(tid) for tid in plan.by_id if plan.card_of(tid)}
        self.kept = [self.on_board[t["id"]] for t in plan.visible if t["id"] in self.on_board]
        self.order_problems = []

    def _tool(self, name: str, args: dict) -> Any:
        call = getattr(self.dispatch, "tool", None)
        if call is None:
            return None
        if self.plan.board:
            args = dict(args, board=self.plan.board)
        try:
            return call(name, args)
        except Exception as exc:
            return {"error": str(exc) or name + " failed"}

    def _hold(self, card: str, parents: list) -> bool:
        """Make Hermes hold *card* until *parents* are done. False (and a
        plain note) when it couldn't."""
        for parent in parents:
            result = self._tool("kanban_link", {"parent_id": parent, "child_id": card})
            err = _error_of(result) if result is not None else "Hermes' kanban_link tool isn't available"
            if err:
                self.order_problems.append("Card %s isn't held for card %s: %s" % (card, parent, err))
                return False
        return True

    def _missing_parents(self, card: str, parents: list) -> Optional[list]:
        """Which of *parents* Hermes doesn't have on *card* (None: can't tell)."""
        shown = self._tool("kanban_show", {"task_id": card})
        if not isinstance(shown, dict) or not isinstance(shown.get("parents"), list):
            return None
        return [p for p in parents if p not in shown["parents"]]

    def _check_order(self, card: str, waits: list, created: dict) -> None:
        """Asked twice for the same key, Hermes hands back the card it already
        has and ignores the parents. So read the order back, and add what's missing."""
        if not waits:
            return
        missing = self._missing_parents(card, waits)
        if missing is None:
            missing = [] if created.get("gated") or created.get("status") == "todo" else waits
        if missing:
            self._hold(card, missing)

    def create(self, spec: dict, waits: list, finished: list) -> tuple:
        """(card id, error). *waits* are cards that must finish first; Hermes
        gets them as parents. *finished* ones are added so their results reach
        the worker, and dropped if Hermes no longer knows them."""
        args = {k: spec[k] for k in ("title", "body", "assignee", "idempotency_key")}
        if self.plan.board:
            args["board"] = self.plan.board
        parsed, err = None, None
        for parents in ([waits + finished, waits] if finished else [waits]):
            if parents:
                args["parents"] = parents
            else:
                args.pop("parents", None)
            try:
                result = self.dispatch(dict(args))
            except Exception as exc:  # Hermes returns errors as results; this is a last guard
                return None, str(exc) or "kanban_create failed"
            parsed = _parse(result)
            card = observe_kanban_create(args, result, db_path=self.plan.db_path)
            if card:
                if isinstance(parsed, dict) and parsed.get("status") == "blocked":
                    # Asked with a key it knows, Hermes hands back the card of a try that
                    # failed. The owner approved another one (ask_again), so free it.
                    freed = self._tool("kanban_unblock", {"task_id": card})
                    err = _error_of(freed) if freed is not None else "Hermes' kanban_unblock tool isn't available"
                    if err:
                        return None, "card %s stopped earlier and Hermes wouldn't restart it (%s). Unblock it on the Kanban board" % (card, err)
                link = _tasks.get_kanban_link(card, self.plan.db_path)
                if link and link.get("status") == "archived":
                    _tasks.set_kanban_status(card, "created", self.plan.db_path)
                self._check_order(card, waits, parsed)
                return card, None
            err = _error_of(parsed) or "kanban_create did not return a card id"
            if "parent" not in err.lower():
                break
        return None, err

    def repair_order(self) -> int:
        """Cards already on the board that haven't started keep their place, but
        get any prerequisite they are missing (cards made before 0.7.2 had
        none). Returns how many were fixed."""
        want = {}
        for t in self.plan.all:
            link = self.plan.linked.get(t["id"])
            if not link or link.get("status") != "created" or t["id"] not in self.on_board:
                continue
            parents = [self.on_board[d] for d in self.plan.open_before(t["id"]) if d in self.on_board]
            if parents:
                want[self.on_board[t["id"]]] = parents
        brief = self.plan.brief_link
        if brief and brief.get("status") == "created" and brief.get("board") == self.plan.board:
            parents = [self.on_board[t["id"]] for t in self.plan.all
                       if t["id"] in self.on_board and t.get("status") not in _DONE]
            if parents:
                want[brief["kanban_task_id"]] = parents
        fixed = 0
        for card, parents in want.items():
            missing = self._missing_parents(card, parents)   # None: this host can't tell us; leave the card alone
            if missing and self._hold(card, missing):
                fixed += 1
        return fixed


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def start_on_board(run_id: str, board: Optional[str] = None, scope=None, db_path: Optional[str] = None,
                   dispatch=None) -> dict:
    """Create the run's missing cards on Hermes Kanban, prerequisites first,
    and link them. Safe to call again: it makes only the cards that failed or
    had to wait last time.

    ``dispatch(args) -> result`` calls Hermes' kanban_create; by default it is
    Hermes' own registry. When Kanban is not available the plan comes back
    unchanged with ``started: False`` and a plain reason."""
    if dispatch is None:
        dispatch = _hermes_dispatch()
    if dispatch is not None and _load_plan(run_id, board, scope, db_path) is not None:
        try:
            sync_run(run_id, dispatch, db_path)   # plan from what is on the board now, not from the last hook
        except Exception:
            logger.debug("CEO Pack: board not read back before starting", exc_info=True)
    plan = _load_plan(run_id, board, scope, db_path)
    if plan is None:
        return {"status": "error", "error": "Run %s not found" % run_id}
    out = _describe(plan)
    out.update({"started": False, "created": [], "failed": [], "deferred": [], "needs_confirmation": [],
                "kept": [], "order_fixed": 0, "order_problems": [], "brief_card": None, "steps": []})
    if dispatch is None:
        out["said"] = ("Nothing new to put on the board. Only work the owner already approved and assigned goes on it."
                       if not out["cards"] and not out["brief"] else
                       "Hermes' Kanban board isn't turned on here, so nothing was put on it. " + KANBAN_OFF)
        return out

    go = _Starter(plan, dispatch)
    created, failed, held = [], [], []
    deferred = [s for s in plan.skipped if s["state"] == "deferred"]
    for task in plan.ready:
        spec = plan.spec(task)
        if not spec["confirmed"]:
            held.append(_public_card(spec, plan, go.on_board))
            continue
        missing = [d for d in plan.open_before(task["id"]) if d not in go.on_board]
        if missing:
            dep = plan.by_id[missing[0]]
            deferred.append(plan._skip(task, "deferred", "waits for %s, which didn't go on the board" % plan.name(dep)))
            continue
        open_ids = plan.open_before(task["id"])
        waits = [go.on_board[d] for d in open_ids]
        finished = [c for c in (plan.finished_card(d["id"]) for d in plan.before(task["id"])) if c]
        card_id, err = go.create(spec, waits, finished)
        row = {"for_task": task["id"], "seat": spec["seat"], "title": spec["title"]}
        if card_id:
            go.on_board[task["id"]] = card_id
            created.append(dict(row, card_id=card_id, assignee=spec["assignee"],
                                assignee_is_fallback=spec["assignee_is_fallback"],
                                assignee_note=spec["assignee_note"], waits_for=waits))
        else:
            failed.append(dict(row, error=err))
    fixed = go.repair_order()

    brief, brief_card, brief_held = plan.brief(), None, None
    if brief and go.on_board:
        left = plan.unplaced(go.on_board)
        if left:
            brief_held = "%d task%s still need%s a card, or to be done or rejected" % (left, _s(left), "s" if left == 1 else "")
        elif not brief["confirmed"]:
            held.append(_public_card(brief, plan, go.on_board))
        else:
            waits = [go.on_board[t["id"]] for t in plan.all if t["id"] in go.on_board and t.get("status") not in _DONE]
            finished = [c for c in (plan.finished_card(t["id"]) for t in plan.all) if c]
            brief_card, err = go.create(brief, waits, finished)
            if not brief_card:
                failed.append({"for_task": None, "seat": brief["seat"], "title": brief["title"], "error": err})

    _tasks.note_board_request(run_id, plan.board, bool(held), db_path)
    started = bool(created or brief_card)
    out.update({"started": started, "created": created, "failed": failed, "deferred": deferred,
                "needs_confirmation": held, "kept": go.kept, "order_fixed": fixed,
                "order_problems": go.order_problems, "brief_card": brief_card, "brief_held": brief_held,
                "said": _said(plan, created, failed, deferred, held, go, fixed, brief_card, brief_held)})
    return out


def _said(plan: _Plan, created, failed, deferred, held, go: _Starter, fixed: int, brief_card, brief_held) -> str:
    run_id, n, parts = plan.run["run_id"], len(created), []
    if n:
        parts.append("Put %d card%s on Hermes' Kanban board. Hermes runs each one as its seat's agent, and none starts "
                     "before the work it waits for is done." % (n, _s(n)))
        back = sorted({c["seat"] for c in created if c["assignee_is_fallback"]})
        if back:
            parts.append("No agent is linked to %s, so that work runs as %s."
                         % (", ".join(back), next(c["assignee"] for c in created if c["assignee_is_fallback"])))
    if brief_card:
        parts.append("The CEO brief card waits for all of them.")
    if go.kept and (n or brief_card or failed or deferred or held):
        parts.append("%d card%s already on the board stayed as %s." % (len(go.kept), _s(len(go.kept)),
                                                                     "it was" if len(go.kept) == 1 else "they were"))
    if fixed:
        parts.append("Fixed the order of %d card%s that could have started too early." % (fixed, _s(fixed)))
    if go.order_problems:
        parts.append("Check these: " + "; ".join(go.order_problems) + ".")
    if held:
        parts.append("%d card%s need%s the owner's OK on exactly what the agent is told. The owner types /board-confirm %s%s "
                     "to read %s and confirm." % (len(held), _s(len(held)), "s" if len(held) == 1 else "", run_id,
                                                  " board=" + plan.board if plan.board else "", "it" if len(held) == 1 else "them"))
    if failed:
        parts.append("%s %d didn't go on (%s). Start the run again to retry only what's missing."
                     % ("Nothing went on the board:" if not (n or brief_card or go.kept) else "But", len(failed), failed[0]["error"]))
    if deferred:
        parts.append("%d wait%s for earlier work that isn't on the board yet (%s). Start the run again once it is."
                     % (len(deferred), "s" if len(deferred) == 1 else "", deferred[0]["reason"]))
    if brief_held:
        parts.append("The CEO brief card comes last: %s." % brief_held)
    if not parts:
        return "Nothing new to put on the board. Only work the owner already approved and assigned goes on it."
    if n or brief_card:
        parts.append("Being on the board approves no tool call or risky action, and only the owner marks work verified.")
    return " ".join(parts)

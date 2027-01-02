"""CEO Pack — Hermes plugin registration.

Registers 14 tools, 6 bundled skills, and 21+ slash commands. (v0.5.0)
Orchestration first: brief -> route -> assign -> tool call -> verify
-> decision log. No network calls, no credential reads, no file writes
outside the plugin's own state. All external actions are flagged for
owner approval by the tools themselves; this plugin does not
auto-approve anything.

v0.5.0 adds:
- Persistent task registry with full lifecycle (proposed -> approved -> assigned -> running -> blocked/completed -> verified)
- Unified CEO delegation provider: each C-Suite seat gets a model route OR a Hermes profile route
- Interactive delegation config: `hermes ceo delegation config`
- In-chat delegation switching: `/ceo delegation`
- Task execution history, dependencies, retry/recovery

Seat naming, answered from the v0.3.0 handoff: ceo_route returns
"COO (Hermes)" for display, and normalize_seat in orchestration.py
accepts "COO", "COO (Hermes)", and "Hermes" and canonicalizes to "COO".
"""

import json
import logging
from pathlib import Path

from . import schemas, tools

logger = logging.getLogger(__name__)

_SKILLS = [
    "ceo-brief",
    "ceo-decision-log",
    "ceo-assign",
    "q4-closeout",
    "orchestration",
    "model-selection",
    "ceo-pack-usage",
]

# v0.7: what Hermes shows next to each skill in <available_skills>. Before
# 0.7 the skills were registered with no description, so the model had no
# cue to open them unless the owner named CEO Pack. Each line says when to
# use the skill in the owner's own kind of words.
_SKILL_DESCRIPTIONS = {
    "ceo-brief": "Use when the owner wants a goal written up, a quick executive brief, or a decision memo for a business task, in plain words or by voice.",
    "ceo-decision-log": "Use when the owner says they decided, agreed or chose something for the business, or asks to log or record a decision.",
    "ceo-assign": "Use when the owner asks who should own a job, or wants work given to a department (myFinance, myOps, myTech, myMarketing, myLegal, mySales, Chief of Staff) or a seat (CFO, COO, CTO, CMO, CLO, CRO), with a due date.",
    "q4-closeout": "Use when the owner talks about closing out the year, year-end books, Q4, or year-end filings for the business.",
    "orchestration": "Use when the owner wants to plan, organize or run a business goal (a launch, campaign, hire, pricing change, the week) across several jobs.",
    "model-selection": "Use when the owner asks which AI model to use for a business job, or wants to save money on models.",
    "ceo-pack-usage": "Use when the owner talks about running their business: plans, owners, tasks, checks, decisions, closeouts. They don't need to say myCEO Pack or type a command.",
}

_GATE_OBSERVER = None  # gate._on_pre_tool_call, bound in register()


def _on_pre_tool_call(tool_name=None, args=None, **kwargs):
    """The plugin's one pre_tool_call hook.

    1. Owner-only approval guard: the model can never approve a Type 1 task.
       Approval is not a tool any more; if a stale schema or a hand-written
       call names an approval tool anyway, block it.
    2. Type 1 gate (gate.py). Warn mode logs what it WOULD have stopped and
       returns None. Block mode, which only the owner's passkey switches
       on, returns the block. It runs whether CEO Pack is on or off: the org switch puts the
       C-suite features to sleep, never the safety gate (review #22).
    """
    name = str(tool_name or "").lower()
    if name.startswith("ceo_") and ("approve" in name or "confirm" in name):
        return {"action": "block",
                "message": "Type 1 approval is owner-only. Ask the owner to approve in the CEO dashboard or with /task-approve."}
    if _GATE_OBSERVER is not None:
        try:
            return _GATE_OBSERVER(tool_name=tool_name, args=args, **kwargs)
        except Exception:
            logger.exception("CEO Pack gate observer failed for %s", tool_name)
    return None


try:
    from . import action_kinds as _action_kinds
    from .plain_words import HIDDEN as _HIDDEN, action_verb_phrase as _action_verb_phrase, plain_action
except ImportError:
    import action_kinds as _action_kinds
    from plain_words import HIDDEN as _HIDDEN, action_verb_phrase as _action_verb_phrase, plain_action


def _has_hidden(v):
    if v == _HIDDEN:
        return True
    if isinstance(v, dict):
        return any(_has_hidden(x) for x in v.values())
    if isinstance(v, list):
        return any(_has_hidden(x) for x in v)
    return False


def _render_preview(preview_json):
    """Owner-facing text for a stored action preview (review #16), in plain words."""
    try:
        p = json.loads(preview_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(p, dict):
        return None
    args = p.get("arguments")
    lines = []
    s = _action_kinds.summary(p.get("tool"), args)
    if s:
        lines = [s["title"]] + ["%s: %s" % (k, v) for k, v in s["rows"]] + ([s["warn"]] if s["warn"] else []) + [""]
    lines += ["You're approving exactly this:", plain_action(p.get("tool"), args)]
    if p.get("truncated"):
        lines.append("Warning: part of this is too long to show. Only approve it if you trust where it came from.")
    if _has_hidden(args):
        lines.append("Anything that looks like a password, key or card number shows as (hidden).")
    return "\n".join(lines)


def _unshown_action(tool):
    return ("You're approving exactly this:\n%s. The details were saved before myCEO Pack could show them, "
            "so reject this and ask the agent again." % _action_verb_phrase(tool))


def _blocking_link():
    """The dashboard's approval page while block mode is on, else None."""
    try:
        from . import gate
    except ImportError:
        import gate
    signed = gate.signed_settings()
    return gate.dashboard_link(signed) if gate.blocking(signed) else None


def _back_to_waiting(tasks, task):
    """The owner typed /task-approve for a Type 1 task that failed: put it
    back to waiting for approval, then go on as usual (v0.8.0)."""
    if task and task.get("approval_required") and task.get("status") == "failed" \
            and tasks.ask_again(task["id"], "owner (/task-approve)") == "asked":
        return tasks.get_task(task["id"])
    return task


def _sign_in_hint():
    try:
        from . import gate
    except ImportError:
        import gate
    return gate.SIGN_IN_HINT


def _approve_on_dashboard(tasks, task_id, link):
    """Block mode: chat runs in the agent's own process, so it can only show
    what waits and link to the page where the owner's passkey approves it."""
    how = "Blocking is on, so approving takes your passkey. Finish it on the dashboard: %s\n%s" % (link, _sign_in_hint())
    if not task_id:
        waiting = [t for t in tasks.list_tasks(limit=50, status="proposed") if t.get("approval_required")]
        if not waiting:
            return "Nothing is waiting for your approval."
        return "Waiting for your approval:\n%s\n\n%s" % (
            "\n".join("- %s" % (t.get("title") or t["id"]) for t in waiting[:10]), how)
    task = _back_to_waiting(tasks, tasks.get_task(task_id))
    if not task:
        return f"No task with id {task_id}."
    if not task.get("approval_required") or task.get("status") != "proposed":
        return "That task isn't waiting for your approval."
    shown = (_render_preview(task.get("action_preview")) or _unshown_action(task.get("action_tool"))
             if task.get("action_tool") else "It doesn't name one exact action.")
    return "Task (the agent wrote this title): %s\n\n%s\n\n%s" % (task.get("title"), shown, how)


def _task_approve_command(raw_args):
    """/task-approve <task_id> [code] — typed by the user, handled here, never by the model.

    A task that records an exact action is approved in two steps (review
    #16): the first call shows the redacted action and a short code; the
    owner approves by typing the code back. The title is model-written,
    so it is never the thing being approved."""
    parts = (raw_args or "").strip().split()
    task_id = parts[0] if parts else ""
    given_code = parts[1].lower() if len(parts) > 1 else None
    try:
        from . import tasks
    except ImportError:
        import tasks
    usage = "Usage: /task-approve <task_id>  (owner only; moves a Type 1 task from proposed to approved)"
    link = _blocking_link()
    if link:
        return _approve_on_dashboard(tasks, task_id, link)
    if not task_id:
        # Hermes Olympus: the chat asks the owner which task, as a choice card
        # (buttons on Telegram/Discord/Slack, a picker in the CLI, TUI and Desktop).
        waiting = [t for t in tasks.list_tasks(limit=50, status="proposed") if t.get("approval_required")]
        if not waiting:
            return "Nothing is waiting for your approval.\n\n" + usage
        picked = _ask("Which task do you want to approve?", [
            {"value": t["id"], "label": str(t.get("title") or t["id"])[:80],
             "description": "%s · %s" % (t.get("seat") or "unassigned", t["id"])}
            for t in waiting[:10]] + [{"value": "__cancel__", "label": "Cancel"}])
        if not picked or picked == "__cancel__":
            lines = ["- %s: %s" % (t["id"], t.get("title") or "") for t in waiting[:10]]
            return usage + "\n\nWaiting for approval:\n" + "\n".join(lines) if not picked else "Nothing approved."
        task_id = picked
    task = _back_to_waiting(tasks, tasks.get_task(task_id))
    if not task:
        return f"No task with id {task_id}."
    if not task.get("approval_required"):
        return "That task does not need approval (it is not a Type 1 task)."
    if task.get("status") != "proposed":
        return f"That task is '{task.get('status')}', not 'proposed'. Only proposed tasks can be approved."
    code = tasks.confirm_code(task.get("action_args_hash")) if task.get("action_tool") else None
    if code and given_code is None:
        # The owner confirms the exact action on a choice card instead of typing the code back.
        # The card comes from the chat surface the owner typed the command on; the model can't answer it.
        shown = _render_preview(task.get("action_preview")) or _unshown_action(task.get("action_tool"))
        answer = _ask("Task (the agent wrote this title): %s\n\n%s\n\nApprove exactly this?"
                      % (task.get("title"), shown),
                      [{"value": "approve", "label": "Approve exactly this"}, {"value": "cancel", "label": "Cancel"}])
        if answer == "cancel":
            return "Not approved. The task stays proposed."
        if answer == "approve":
            given_code = code
    if code and given_code != code:
        shown = _render_preview(task.get("action_preview")) or _unshown_action(task.get("action_tool"))
        head = "That code doesn't match this action.\n\n" if given_code else ""
        return (f"{head}Task (the agent wrote this title): {task.get('title')}\n\n{shown}\n\n"
                f"To approve exactly this, type: /task-approve {task_id} {code}")
    if tasks.approve_task(task_id, "owner", note="Type 1 approval granted (slash command)", minted_via="slash"):
        stored = tasks.get_task(task_id) or {}
        tool, digest = stored.get("action_tool"), stored.get("action_args_hash")
        if tool and digest and tasks.get_live_token(task_id, tool, digest):
            ticket = (" The agent can do this once, in the next 30 minutes. For now myCEO Pack warns but "
                      "doesn't block anything.")
        else:
            ticket = " It didn't name one exact action, so this records your OK and nothing more."
        return f"Approved: {task.get('title')}. It can now be assigned.{ticket}"
    return "Could not approve (the task may have just moved). Check its status."


def _kanban_bridge():
    try:
        from . import kanban_bridge
    except ImportError:
        import kanban_bridge
    return kanban_bridge


def _goal_owner_for(seat):
    """The profile a confirmed Type 2 task is assigned to: the seat's
    bound profile in one-profile-per-seat mode, else this agent's."""
    return _kanban_bridge().profile_for(seat)


def _card_tag(type1, due_date, after):
    tag = " — Type 1, needs your approval" if type1 else " — Type 2"
    if due_date:
        tag += f", due {due_date}"
    if after:
        tag += " (after %s)" % ", ".join(str(a) for a in after)
    return tag


def _board_confirm_command(raw_args):
    """/board-confirm <run_id> [code] [board=<slug>] — typed by the owner,
    never model-routed (v0.7.2). Without the code it shows every card of the
    run the owner hasn't confirmed, in full, and the code; with it, those
    cards are confirmed and the run goes on the board."""
    usage = "Usage: /board-confirm <run_id>  (owner only; read what each agent will be told, then confirm it)"
    parts = (raw_args or "").strip().split()
    board = next((p[6:] for p in parts if p.startswith("board=")), "") or None
    parts = [p for p in parts if not p.startswith("board=")]
    if not parts:
        return usage
    if not _org_is_on():
        return _org().OFF_MESSAGE
    run_id, given = parts[0], (parts[1].lower() if len(parts) > 1 else None)
    kb = _kanban_bridge()
    view = kb.confirm_view(run_id, board)
    if view is None:
        return f"No run with id {run_id} to confirm. A goal draft is confirmed with /goal-confirm."
    if not view["code"]:
        return f"Nothing to confirm: you've already confirmed this run's cards. Put them on the board with /ceo-board {run_id}."
    out = kb.confirm_cards(run_id, given, "owner (/board-confirm)", board) if given else {"ok": False}
    if not out["ok"]:
        number = {c["for_task"]: c["item"] for c in view["cards"]}
        tags = {}
        for c in view["cards"]:
            # Prerequisites confirmed or placed earlier have no number here, so name them.
            after = [number.get(d) or '"%s"' % title for d, title in zip(c["after_ids"], c["before"])]
            tags[c["item"]] = _card_tag(c["approval_required"], c["due_date"], after)
            if c.get("later"):
                tags[c["item"]] += f". Not yet: {c['later']}"
        head = "That code does not match these cards.\n\n" if given else ""
        where = f" board={view['board']}" if view["board"] else ""
        return (f"{head}Goal (written by the agent): {view['goal']}\n"
                f"Board: {view['board'] or 'the default Hermes Kanban board'}\n\n"
                + kb.render_confirmation(view["cards"], view["brief"], tags) +
                f"\n\n{kb.ASSIGNMENT_ONLY}\n\n"
                f"Confirm exactly these cards and start them: /board-confirm {run_id} {view['code']}{where}")
    started = kb.start_on_board(run_id, board=out["board"])
    n = out["count"]
    return f"Confirmed {n} card{'' if n == 1 else 's'}. {started.get('said') or started.get('error')}"


def _goal_confirm_command(raw_args):
    """/goal-confirm <run_id> [code] — typed by the owner, never model-routed
    (v0.7 phase 2). Without the code it shows the drafted breakdown and the
    code; with it, every task is created and Type 2 tasks are assigned."""
    parts = (raw_args or "").strip().split()
    if not parts:
        return "Usage: /goal-confirm <run_id>  (owner only; turns a drafted goal into seat tasks)"
    run_id, given = parts[0], (parts[1].lower() if len(parts) > 1 else None)
    try:
        from . import tasks
    except ImportError:
        import tasks
    run = tasks.get_task_run(run_id)
    if not run:
        return f"No run with id {run_id}."
    if run.get("status") != tasks.GOAL_DRAFT:
        return f"That run is '{run.get('status')}', not a draft. Only a drafted goal can be confirmed."
    plan = tasks.goal_draft(run)
    code = tasks.goal_confirm_code(run)
    if not plan or not code:
        return "That draft cannot be read. Discard it with /goal-discard and ask for a new draft."
    if given != code:
        # The owner reads everything a confirm hands out: each card's full
        # worker instructions, who it runs as and its order, nothing summarized.
        kb = _kanban_bridge()
        cards, tags = kb.goal_cards(run), {}
        for it in plan["items"]:
            tags[it["n"]] = _card_tag(it.get("approval_required"), it.get("due_date"), it.get("depends_on"))
        head = "That code does not match this draft.\n\n" if given else ""
        return (f"{head}Goal (written by the agent): {run.get('goal')}\n\n"
                + kb.render_confirmation(cards["cards"], cards["brief"], tags) +
                f"\n\n{kb.ASSIGNMENT_ONLY}\n\n"
                f"Confirm exactly this breakdown: /goal-confirm {run_id} {code}\n"
                f"Or drop it: /goal-discard {run_id}")
    out = tasks.confirm_goal(run_id, given, "owner (/goal-confirm)", owner_for=_goal_owner_for)
    if not out["ok"]:
        return {"code_mismatch": "That code does not match this draft.",
                "not_draft": "That run is no longer a draft (it may have just been confirmed or discarded)."}.get(
                    out["reason"], f"Not confirmed: {out['reason']}.")
    n, a, w = len(out["task_ids"]), len(out["assigned"]), len(out["awaiting_approval"])
    msg = f"Confirmed: {n} task(s) created. {a} assigned to their seats"
    msg += f"; {w} Type 1 task(s) wait for your approval (/task-approve)." if w else "."
    if a:
        msg += f" Put them on Hermes Kanban with /ceo-board {run_id}."
    return msg


def _goal_discard_command(raw_args):
    """/goal-discard <run_id> — owner-typed; drops a drafted goal."""
    parts = (raw_args or "").strip().split()
    if not parts:
        return "Usage: /goal-discard <run_id>  (owner only; drops a drafted goal)"
    try:
        from . import tasks
    except ImportError:
        import tasks
    out = tasks.discard_goal(parts[0])
    if out["ok"]:
        return "Discarded the draft. Nothing was created."
    return {"not_found": f"No run with id {parts[0]}."}.get(out["reason"], "That run is not a draft, so there is nothing to discard.")


def _observe_recorded_action(tool_name, args, result, session_id):
    """Security review #21: when a call is exactly the action a task
    recorded (tool + canonical args hash), store what the host saw — a
    status word, never values. This observation, not a result the model
    hands to ceo_verify, is what /task-verify accepts as evidence."""
    if not isinstance(args, dict):
        return
    try:
        try:
            from . import tasks
            from .orchestration import _status_of
        except ImportError:
            import tasks
            from orchestration import _status_of
        parsed = result
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
            except ValueError:
                parsed = None
        tasks.record_observation(tool_name, tasks.canonical_args_hash(args), _status_of(parsed),
                                 session_id=session_id, seats=tasks.caller_seats())
    except Exception:
        logger.debug("CEO Pack: observation not recorded for %s", tool_name, exc_info=True)


def _task_verify_command(raw_args):
    """/task-verify <task_id> [note] — owner-typed, never model-routed.
    completed -> verified, only on observed evidence (see tasks.verify_task)."""
    parts = (raw_args or "").strip().split(None, 1)
    if not parts:
        return "Usage: /task-verify <task_id> [note]  (owner only; moves a completed task to verified)"
    try:
        from . import tasks
    except ImportError:
        import tasks
    task = tasks.get_task(parts[0])
    if not task:
        return f"No task with id {parts[0]}."
    out = tasks.verify_task(parts[0], "owner (/task-verify)", note=parts[1] if len(parts) > 1 else None)
    if out["ok"]:
        how = {"observed_success": "the host saw the approved action succeed",
               "observed_unreadable": "the host saw the approved action run but could not read its outcome — you vouched for it",
               "owner_attested": "no action was recorded, so this rests on your word"}[out["evidence"]]
        return f"Verified: {task.get('title')} ({how})."
    why = {"not_completed": f"it is '{task.get('status')}', not 'completed'",
           "action_not_observed": "the approved action was never observed running",
           "observed_error": "the approved action was observed failing",
           "observed_blocked": "the approved action was observed being blocked",
           "observed_needs_approval": "the approved action was observed waiting for approval",
           "moved": "it just moved"}.get(out["reason"], out["reason"])
    return f"Not verified: {why}."


def _daily_brief_command(raw_args):
    """/daily-brief [YYYY-MM-DD] — owner-typed, no model call: the day's
    brief read straight from the CEO board (v0.7 phase 2). It approves and
    starts nothing, so it is safe to run on a schedule. Since v0.8.0 it first
    asks Hermes Kanban how the live cards stand."""
    day = (raw_args or "").strip() or None
    try:
        from . import tasks
    except ImportError:
        import tasks
    try:
        _kanban_bridge().refresh()   # what finished or stopped while nobody was listening
        brief = tasks.daily_brief(day)
    except ValueError:
        return "Usage: /daily-brief [YYYY-MM-DD]  (today if left out)"
    except Exception:
        return "The CEO board couldn't be read right now, so there's no brief. Try again in a moment."
    return tasks.render_daily_brief(brief)


_REVIEW_WORDS = {"week": 7, "weekly": 7, "month": 30, "monthly": 30, "quarter": 90, "quarterly": 90, "year": 365}


def _business_review_command(raw_args):
    """/ceo-review [week|month|quarter|days] [file] — owner-typed, no model
    call (v0.8.0): how the work is going, counted from the CEO board. With a
    file, the money in that spreadsheet too: read for this review, not kept."""
    usage = ("Usage: /ceo-review [week | month | quarter | a number of days] [spreadsheet]  (a month if left out)\n"
             "To add money, end with the full path of an .xlsx or .csv file, like /ceo-review month C:\\Books\\sales.xlsx. "
             "It is read for that review only and not kept.")
    word, _, file = (raw_args or "").strip().partition(" ")
    word, file = word.lower(), file.strip()
    if not word:
        word = "month"
    elif word not in _REVIEW_WORDS and not (word.isascii() and word.isdigit()):
        word, file = "month", (raw_args or "").strip()    # no period, only a file
    days = _REVIEW_WORDS.get(word) or (int(word) if word.isascii() and word.isdigit() and len(word) < 5 else None)
    try:
        from . import business_review, money
    except ImportError:
        import business_review
        import money
    if days is None or (file and not any(ch in file for ch in "./\\")):
        return usage
    try:
        # The file first: nothing else is worth reading if the owner has to fix the path.
        book = money.read_path(file) if file else None
        _kanban_bridge().refresh()
        review = business_review.review(days)
        if book:
            business_review.add_money(review, *book)
        return business_review.render(review)
    except money.MoneyError as exc:
        return "I couldn't use that spreadsheet. %s" % exc
    except ValueError:
        return usage
    except Exception:
        logger.exception("CEO Pack: business review failed")
        return "The CEO board couldn't be read right now, so there's no review. Try again in a moment."


def _decision_log():
    try:
        from . import decision_log
    except ImportError:
        import decision_log
    return decision_log


def _decisions_command(raw_args):
    """/decisions [words] — owner-typed, no model call (v0.8.0)."""
    dl, words = _decision_log(), (raw_args or "").strip()
    try:
        rows = dl.find(words, limit=15)
        waiting = [] if words else dl.find(state=dl.AWAITING, limit=15)
    except Exception:
        return "The decision log couldn't be read right now. Try again in a moment."
    if not rows:
        return "No saved decision has those words." if words else "No decisions saved yet. Say \"log that we decided...\" to add one."
    lines = ["Decisions%s:" % (' with "%s"' % words if words else ", newest first")] + [dl.render(r) for r in rows]
    if waiting:
        lines.append("\nWaiting for you: type /decide and the code at the end of the line.")
    return "\n".join(lines)


def _decide_command(raw_args):
    """/decide <id> [yes|no] — typed by the owner, never model-routed
    (v0.8.0). Shows the decision in full, then records the owner's answer."""
    dl, parts = _decision_log(), (raw_args or "").strip().split()
    only = "This records your choice. It approves no task, payment or message."
    try:
        if not parts:
            waiting = dl.find(state=dl.AWAITING, limit=15)
            if not waiting:
                return "No decision is waiting for you."
            return "Waiting for your yes or no:\n%s\n\nType /decide and the code at the end of the line to read one in full." % (
                "\n".join(dl.render(r) for r in waiting))
        row = dl.get(parts[0])
        if row is None:
            return "No decision with the code %s. /decisions lists them." % parts[0][:40]
        if row["state"] != dl.AWAITING:
            return "That one isn't waiting: %s.\n\n%s" % (dl.STATE_WORDS.get(row["state"], row["state"]), dl.render(row, full=True))
        said = parts[1].lower() if len(parts) > 1 else None
        shown = "The agent wrote this:\n%s" % dl.render(row, full=True)
        if said is None:
            said = _ask("%s\n\nDo you agree? %s" % (shown, only), [
                {"value": "yes", "label": "Yes, that's my decision"}, {"value": "no", "label": "No"},
                {"value": "later", "label": "Not now"}])
            if said == "later":
                return "Left as it is. It still waits for you."
        if said not in ("yes", "no"):
            return "%s\n\nType /decide %s yes  or  /decide %s no. %s" % (shown, row["id"][:8], row["id"][:8], only)
        out = dl.answer(row["id"], said == "yes", "owner (/decide)")
    except Exception:
        logger.exception("CEO Pack: /decide failed")
        return "The decision log couldn't be changed right now. Nothing was recorded. Try again in a moment."
    if not out["ok"]:
        return "That one just changed. /decisions shows how it stands."
    return "Recorded your %s: %s: %s. %s" % (said, row["decision"], row["chosen"], only)


def _on_post_tool_call(tool_name=None, args=None, result=None, task_id=None, **kwargs):
    """Wire verification into the post_tool_call hook (v0.3.0 step 5).

    For every ceo_* result, run verify_result and log whether it is
    verified. The hook never raises and never blocks the host — it
    closes the advisory gap by making verification visible on every
    call, while ceo_verify remains the tool a caller uses explicitly.
    Every parameter has a default and the name check is guarded: a host
    that passes keywords only, or no tool name, must not make it raise.
    """
    logger.debug("CEO Pack: tool called: %s (session %s)", tool_name, task_id)
    if not isinstance(tool_name, str):
        return
    if kwargs.get("error_type") != "plugin_block":   # a blocked call never ran: no evidence
        _observe_recorded_action(tool_name, args, result, kwargs.get("session_id") or task_id)
    if tool_name == "kanban_create":
        try:
            try:
                from . import kanban_bridge
            except ImportError:
                import kanban_bridge
            kanban_bridge.observe_kanban_create(args, result)
        except Exception:
            logger.debug("CEO Pack: kanban link failed", exc_info=True)
    if not tool_name.startswith("ceo_") and tool_name != "q4_closeout_checklist":
        return
    try:
        from .orchestration import META_TOOLS, verify_result

        if tool_name in META_TOOLS:
            # An envelope or a verdict is not a completed business action, so there is nothing to verify.
            logger.info("CEO Pack verify: %s is a meta tool (validation/verdict), not a completion.", tool_name)
            return

        parsed = result
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
            except ValueError:
                parsed = None
        verdict = verify_result(tool_name, parsed)
        logger.info(
            "CEO Pack verify: %s status=%s verified=%s next=%s",
            tool_name,
            verdict.get("status"),
            verdict.get("verified"),
            verdict.get("next", {}).get("action"),
        )
    except Exception:
        logger.exception("CEO Pack: post_tool_call verification failed for %s", tool_name)


# Every CEO Pack answer is ELI5: plain words a busy entrepreneur or
# business owner can follow — no jargon, short sentences, one idea at a
# time, and always what happens next.
_ELI5 = (
    "Answer in plain, simple words a busy entrepreneur or business "
    "owner can follow — no jargon, short sentences, one idea at a time. "
    "Say what happens next in plain words."
)


# Slash commands run standalone: no task, run or /ceo mode needed first.
# The agent takes the business context from where the user already is.
_CONTEXT_LINE = (
    "Use what this chat, this session and your memory already say about "
    "the user's business; ask only for what is still missing."
)


def _tool_prompt(tool, instruction, raw):
    """Analyze-first prompt for a one-tool slash command.

    The agent reads the user's words, works out the tool's inputs from
    them, and only then calls the tool — it never gets a bare pointer.
    """
    return (
        f"myCEO Pack: {instruction} "
        f"{_CONTEXT_LINE} "
        f"Then call {tool} with what you found. "
        "If something required is missing, ask ONE short question for it, "
        "then run it — do not stall with a bare acknowledgement. "
        f"{_ELI5} "
        f"Input was: {raw}"
    )


# The plugin context from register(); /ceo <goal> uses it to queue the
# goal as a real user turn (ctx.inject_message) instead of only printing.
_PLUGIN_CTX = None

_INJECT_HINT = (
    " To have /ceo start the reply itself, set "
    "plugins.entries.ceo-pack.allow_gateway_injection: true in your Hermes config."
)


def _queue_turn(prompt, session_key=None):
    """Queue *prompt* as a user turn in the calling session.

    A slash command's return value is only printed; it never starts a
    model turn (live test, Nov 29). ``ctx.inject_message`` does. Returns
    True when a host accepted it, False when it refused (outside the
    classic CLI Hermes needs allow_gateway_injection), None when this host
    has no injection at all.
    """
    inject = getattr(_PLUGIN_CTX, "inject_message", None)
    if not callable(inject):
        return None
    try:
        return bool(inject(prompt, role="user", session_key=session_key or None))
    except Exception:
        logger.debug("CEO Pack: inject_message failed", exc_info=True)
        return False


def _as_turn(build, label):
    """Wrap a prompt builder as a slash command that runs as a real turn.

    Accepted: a short line saying it's on it. Refused: the prompt plus how
    to enable it. No injection on this host: the prompt, as before.
    """
    def handler(raw_args, session_key=None, **_session_ctx):
        if not _org_is_on():
            return _org().OFF_MESSAGE
        prompt = build(raw_args or "")
        queued = _queue_turn(prompt, session_key)
        if queued:
            return f"myCEO Pack: {label}. Working on it."
        if queued is False:
            return prompt + _INJECT_HINT
        return prompt
    handler.__name__ = "ceo_pack_" + label.lower().replace(" ", "_")[:40]
    return handler


def _org():
    try:
        from . import org_state
    except ImportError:
        import org_state
    return org_state


def _seats_mod():
    try:
        from . import seat_profiles
    except ImportError:
        import seat_profiles
    return seat_profiles


_SETUP_HELP = (
    "How do you want your team to work?\n"
    "- /ceo setup single — One agent does every job. Simple, nothing new gets made.\n"
    "- /ceo setup seats — Every job gets its own agent, with its own memory and chats. "
    "We link agents you already have first. A new one is made only when you pick \"create\", "
    "and it gets a copy of your API keys only if you say so (never your logins).\n"
    "Want to pick who sits where? Example: /ceo setup seats CRO=sales-bot CFO=cfo-agent"
)


def _ask(question, choices):
    ask = getattr(_PLUGIN_CTX, "ask_choice", None)
    if not callable(ask):
        return None
    try:
        return ask(question, choices)
    except Exception:
        logger.debug("CEO Pack: ask_choice failed", exc_info=True)
        return None


def _ceo_setup(args=""):
    """/ceo setup [single|seats] [SEAT=profile ...] — owner-typed only.

    Nothing is created or installed until the owner picks a mode. In
    one-profile-per-seat mode: named assignments first, then existing agent
    profiles that clearly match, then the owner is asked about the rest
    (when the chat can ask); CEO Pack is installed into each seat profile.
    """
    org, sp = _org(), _seats_mod()
    words = (args or "").split()
    mode = words[0].lower() if words and words[0].lower() in org.MODES else None
    pairs = [w for w in words if "=" in w]
    if mode is None and pairs:
        mode = "seats"
    if mode is None:
        mode = org.load()["mode"]
    if mode is None:
        picked = _ask("How do you want your team to work?", [
            {"value": "single", "label": org.MODE_LABELS["single"],
             "description": "One agent does every job. Nothing new gets made."},
            {"value": "seats", "label": org.MODE_LABELS["seats"],
             "description": "Every job gets its own agent with its own memory and chats. "
                            "Uses the agents you already have first."},
        ])
        mode = picked if picked in org.MODES else None
    if mode is None:
        return _SETUP_HELP
    if mode == "single":
        org.set_mode("single")
        org.set_on(True, actor="owner (/ceo setup)")
        return ("Done. One agent will do every job on your team. Nothing new was made. "
                "Change your mind any time with /ceo setup seats.")

    org.set_mode("seats")
    orch = sp._orch()
    notes, failed = [], []
    for pair in pairs:
        seat_word, _eq, prof = pair.partition("=")
        seat = orch.normalize_seat(seat_word.replace("_", " ").replace("-", " ")) or orch.normalize_seat(seat_word)
        ok, err = sp.bind(seat or seat_word, prof)
        (notes.append("%s → %s" % (seat, prof)) if ok else failed.append("%s (%s)" % (seat_word, err)))
    existing = sp._existing_profiles()
    unbound = []
    for seat in orch.SEATS:
        saved = sp.load()
        if seat in saved:
            continue
        match = sp.match_existing(seat, existing, taken=set(saved.values()))
        if match:
            sp.bind(seat, match)
            notes.append("%s → %s (your existing agent)" % (seat, match))
            continue
        usable = [n for n, _d, dflt in existing if not dflt and n not in set(saved.values())]
        choices = [{"value": n, "label": "Use " + n} for n in usable[:8]]
        choices.append({"value": "__new__", "label": "Create a new %s profile" % sp.DEFAULT_NAMES[seat]})
        choices.append({"value": "__main__", "label": "Use the main agent"})
        picked = _ask("Which agent should be your %s?" % seat, choices)
        if picked == "__main__" or (picked is None and seat == sp.MAIN_AGENT_SEAT):
            sp.bind(seat, sp.MAIN_AGENT_PROFILE)
            notes.append("%s → main agent" % seat)
        elif picked == "__new__":
            # Creating copies nothing by default. API keys (never logins)
            # only when the owner says so here.
            keys = _ask("Should the new %s profile get a copy of your API keys? It never gets your "
                        "logins." % sp.DEFAULT_NAMES[seat], [
                {"value": "share", "label": "Yes, copy my API keys",
                 "description": "It can answer right away. Your logins stay with your main agent."},
                {"value": "none", "label": "No, I'll add keys myself",
                 "description": "Nothing is copied. Set a model for it in Hermes before you chat."},
            ])
            r = sp.provision(seat, share_keys=(keys == "share"))
            if r.get("outcome") == "error":
                failed.append("%s (%s)" % (seat, r.get("error", "failed")))
            else:
                notes.append("%s → %s (new%s)" % (seat, r.get("profile"),
                                                   ", with your API keys" if r.get("shared_keys") else ", no keys yet"))
        elif picked:
            sp.bind(seat, picked)
            notes.append("%s → %s" % (seat, picked))
        else:
            # No answer (or this chat can't ask): nothing is created. The
            # seat stays unbound; the owner picks in the dashboard.
            unbound.append(seat)
    org.set_on(True, actor="owner (/ceo setup)")
    need = sp.seat_install_profiles()
    parts = ["Your team is set up: one profile per seat."]
    if notes:
        parts.append("Who sits where: " + "; ".join(notes) + ".")
    if unbound:
        parts.append("Still open: %s. Nothing was created for %s. Open myCEO Pack in your Hermes "
                     "dashboard and press \"Give it an agent\" on %s to link or create one." % (
                         ", ".join(unbound), "it" if len(unbound) == 1 else "them",
                         "that seat" if len(unbound) == 1 else "each seat"))
    if failed:
        parts.append("These need a look: " + "; ".join(failed) + ".")
    if need:
        parts.append(
            "One last thing: %s still need myCEO Pack. Open myCEO Pack in your Hermes dashboard and press "
            "\"Get connected\". It shows the Hermes command to run for each one, and checks them off as they "
            "come online." % ("1 of your agents" if len(need) == 1 else "%d of your agents" % len(need)))
    elif not failed and not unbound:
        parts.append("Each agent now answers as itself, and /ceo on or /ceo off switches the whole team at once.")
    return " ".join(parts)


def _set_org_on(on, actor="owner (/ceo)"):
    try:
        _org().set_on(on, actor=actor)
    except Exception:
        logger.debug("CEO Pack: org on/off not saved", exc_info=True)


def _on_pre_llm_call(user_message=None, **kwargs):
    """v0.7 plain talk: one note per turn when ordinary words (typed or
    spoken) read like a CEO Pack job, so nobody has to type a slash command
    or say "CEO Pack". Returns None (adds nothing) when CEO Pack is off, the
    turn is a slash command, or no rule matches. Never blocks, never raises.
    """
    try:
        try:
            from . import plain_talk
        except ImportError:
            import plain_talk
        note = plain_talk.build_context(user_message, is_on=_org_is_on(), blocking=_blocking_link() is not None)
        return {"context": note} if note else None
    except Exception:
        logger.debug("CEO Pack: plain-talk hint skipped", exc_info=True)
        return None


def _org_is_on():
    try:
        return _org().is_on()
    except Exception:
        return True


def _when_on(handler):
    """Tool handler that refuses while CEO Pack is off org-wide."""
    def wrapped(args, **kwargs):
        if not _org_is_on():
            return json.dumps({"status": "error", "error": _org().OFF_MESSAGE})
        return handler(args, **kwargs)
    wrapped.__name__ = getattr(handler, "__name__", "ceo_tool")
    wrapped.__doc__ = getattr(handler, "__doc__", None)
    return wrapped


def _ceo_goal_turn(raw):
    return (
        "CEO mode is on for this session. Read my words below, work out the "
        "goal, say it back in one plain sentence, then follow the "
        "ceo-pack-usage skill. " + _CONTEXT_LINE + "\n\nMy words: " + raw
    )


def _ceo_command(raw_args, session_key=None, **_session_ctx):
    """Short state replies for /ceo — the host prints the command's return
    value as the visible reply, so a long instruction prompt shows up as a
    wall of text. The flow itself lives in the ceo-pack-usage skill; the
    command only flips the mode and points the agent at the skill."""
    raw = (raw_args or "").strip()
    first = raw.split()[0].lower() if raw else ""
    if first == "setup":
        return _ceo_setup(raw[len("setup"):].strip())
    if raw.lower() == "off":
        _set_org_on(False)
        return (
            "CEO OFF for your whole org — every seat is back to normal chat. "
            "Use '/ceo on' to turn CEO mode back on."
        )
    if raw.lower() == "on":
        _set_org_on(True)
        return (
            "CEO ON for your whole org. Use '/ceo off' to turn it off. "
            "Follow the ceo-pack-usage skill for this session."
        )
    _set_org_on(True)
    if not raw:
        return (
            "CEO ON. Follow the ceo-pack-usage skill. "
            "What business goal should we work on first? "
            "Use '/ceo off' to turn it off."
        )
    fallback = (
        "CEO ON for this session. Read the user's words below, work out "
        "the goal, say it back in one plain sentence, then follow the "
        "ceo-pack-usage skill. Use '/ceo off' to turn it off. "
        f"Input was: {raw_args}"
    )
    # A slash command's return value is only printed, it never starts a
    # model turn (live test, Nov 29: /ceo <goal> just showed this text).
    # Queue the goal as a user turn so the agent actually answers it.
    queued = _queue_turn(_ceo_goal_turn(raw), session_key)
    if queued:
        return f"CEO ON. Working on: {raw}"
    if queued is False:
        return fallback + _INJECT_HINT
    return fallback


def _q4_command(raw_args):
    return (
        "myCEO Pack Q4 closeout: first work out the year from the user's "
        "words (this year if they did not say), then use "
        "q4_closeout_checklist with that year, then assign CFO (books/tax "
        "prep), CLO (entity/filings), COO/Hermes (coordination), and CRO "
        "(potential-client pipeline). Checklist only, not tax or legal "
        "advice. "
        f"{_CONTEXT_LINE} "
        f"{_ELI5} "
        f"Input was: {raw_args}"
    )
def _read_install_config(ctx):
    """Read declared settings through the real Hermes API, ctx.get_config(key).

    Older hosts that expose a plain dict (config / settings / plugin_config) are still honoured.
    """
    try:
        from . import orchestration
    except ImportError:
        import orchestration
    cfg = {}
    getter = getattr(ctx, "get_config", None)
    if callable(getter):
        for key in orchestration.CONFIG_KEYS + ("seat_names",):
            try:
                value = getter(key, None)
            except Exception:
                value = None
            if value is not None:
                cfg[key] = value
    if not cfg:
        for attr in ("config", "settings", "plugin_config"):
            legacy = getattr(ctx, attr, None)
            if isinstance(legacy, dict) and legacy:
                cfg = legacy
                break
    return cfg


def _apply_install_config(ctx):
    """Apply every declared install setting; log what was applied and what was refused."""
    try:
        from . import orchestration
    except ImportError:
        import orchestration
    applied, notes = orchestration.apply_install_config(_read_install_config(ctx))
    if applied:
        logger.info("CEO Pack install config applied: %s", ", ".join(applied))
    for note in notes:
        logger.warning("CEO Pack install config: %s", note)
def register(ctx):
    global _PLUGIN_CTX
    _PLUGIN_CTX = ctx
    _apply_install_config(ctx)
    try:
        try:
            from . import seat_profiles as _seat_profiles
        except ImportError:
            import seat_profiles as _seat_profiles
        _seat_profiles.apply()
    except Exception:
        logger.debug("CEO Pack: saved seat profiles not applied", exc_info=True)

    # --- Persist the applied roster for the dashboard tab ---
    # The dashboard API runs in the web-server process, which never shares
    # this process's in-memory roster (aliases, display names, bindings).
    # Best-effort snapshot next to the task DB; a failure must never break
    # registration. Resolves through the same path as the task DB, so the
    # CEO_PACK_TASK_DB override moves both together.
    try:
        from . import orchestration as _orch_snapshot
        from .tasks import roster_snapshot_path
        _orch_snapshot.write_roster_snapshot(roster_snapshot_path())
    except Exception:
        logger.debug("CEO Pack: roster snapshot not written", exc_info=True)

    # --- Initialize task database ---
    try:
        from .tasks import init_db
        init_db()
        logger.info("CEO Pack task database initialized")
    except Exception:
        logger.exception("CEO Pack: task database init failed")

    # --- Core tools (14) ---
    ctx.register_tool(
        name="ceo_brief", toolset="ceo-pack",
        schema=schemas.CEO_BRIEF, handler=_when_on(tools.ceo_brief),
    )
    ctx.register_tool(
        name="ceo_assign", toolset="ceo-pack",
        schema=schemas.CEO_ASSIGN, handler=_when_on(tools.ceo_assign),
    )
    ctx.register_tool(
        name="ceo_decision_log", toolset="ceo-pack",
        schema=schemas.CEO_DECISION_LOG, handler=_when_on(tools.ceo_decision_log),
    )
    ctx.register_tool(
        name="ceo_route", toolset="ceo-pack",
        schema=schemas.CEO_ROUTE, handler=_when_on(tools.ceo_route),
    )
    ctx.register_tool(
        name="q4_closeout_checklist", toolset="ceo-pack",
        schema=schemas.Q4_CLOSEOUT_CHECKLIST, handler=_when_on(tools.q4_closeout_checklist),
    )
    ctx.register_tool(
        name="ceo_orchestrate", toolset="ceo-pack",
        schema=schemas.CEO_ORCHESTRATE, handler=_when_on(tools.ceo_orchestrate),
    )
    ctx.register_tool(
        name="ceo_choose_model", toolset="ceo-pack",
        schema=schemas.CEO_CHOOSE_MODEL, handler=_when_on(tools.ceo_choose_model),
    )
    ctx.register_tool(
        name="ceo_tool_call", toolset="ceo-pack",
        schema=schemas.CEO_TOOL_CALL, handler=_when_on(tools.ceo_tool_call),
    )
    ctx.register_tool(
        name="ceo_verify", toolset="ceo-pack",
        schema=schemas.CEO_VERIFY, handler=_when_on(tools.ceo_verify),
    )
    ctx.register_tool(
        name="ceo_closeout_checklist", toolset="ceo-pack",
        schema=schemas.CEO_CLOSEOUT_CHECKLIST, handler=_when_on(tools.ceo_closeout_checklist),
    )
    ctx.register_tool(
        name="ceo_daily_check", toolset="ceo-pack",
        schema=schemas.CEO_DAILY_CHECK, handler=_when_on(tools.ceo_daily_check),
    )
    ctx.register_tool(
        name="ceo_performance_check", toolset="ceo-pack",
        schema=schemas.CEO_PERFORMANCE_CHECK, handler=_when_on(tools.ceo_performance_check),
    )
    ctx.register_tool(
        name="ceo_status_check", toolset="ceo-pack",
        schema=schemas.CEO_STATUS_CHECK, handler=_when_on(tools.ceo_status_check),
    )
    ctx.register_tool(
        name="ceo_roster", toolset="ceo-pack",
        schema=schemas.CEO_ROSTER, handler=_when_on(tools.ceo_roster),
    )    # --- v0.5.0: Task persistence tools (new) ---
    ctx.register_tool(
        name="ceo_task_create", toolset="ceo-pack",
        schema=schemas.CEO_TASK_CREATE, handler=_when_on(tools.ceo_task_create),
    )
    ctx.register_tool(
        name="ceo_task_status", toolset="ceo-pack",
        schema=schemas.CEO_TASK_STATUS, handler=_when_on(tools.ceo_task_status),
    )
    ctx.register_tool(
        name="ceo_task_list", toolset="ceo-pack",
        schema=schemas.CEO_TASK_LIST, handler=_when_on(tools.ceo_task_list),
    )
    ctx.register_tool(
        name="ceo_task_assign", toolset="ceo-pack",
        schema=schemas.CEO_TASK_ASSIGN, handler=_when_on(tools.ceo_task_assign),
    )
    ctx.register_tool(
        name="ceo_task_complete", toolset="ceo-pack",
        schema=schemas.CEO_TASK_COMPLETE, handler=_when_on(tools.ceo_task_complete),
    )
    ctx.register_tool(
        name="ceo_run_create", toolset="ceo-pack",
        schema=schemas.CEO_RUN_CREATE, handler=_when_on(tools.ceo_run_create),
    )
    ctx.register_tool(
        name="ceo_run_status", toolset="ceo-pack",
        schema=schemas.CEO_RUN_STATUS, handler=_when_on(tools.ceo_run_status),
    )
    ctx.register_tool(
        name="ceo_board_plan", toolset="ceo-pack",
        schema=schemas.CEO_BOARD_PLAN, handler=_when_on(tools.ceo_board_plan),
    )
    ctx.register_tool(
        name="ceo_board_start", toolset="ceo-pack",
        schema=schemas.CEO_BOARD_START, handler=_when_on(tools.ceo_board_start),
    )
    ctx.register_tool(
        name="ceo_goal_draft", toolset="ceo-pack",
        schema=schemas.CEO_GOAL_DRAFT, handler=_when_on(tools.ceo_goal_draft),
    )
    # --- v0.8.0: work done in chat, saved decisions, the business review ---
    ctx.register_tool(
        name="ceo_task_start", toolset="ceo-pack",
        schema=schemas.CEO_TASK_START, handler=_when_on(tools.ceo_task_start),
    )
    ctx.register_tool(
        name="ceo_task_block", toolset="ceo-pack",
        schema=schemas.CEO_TASK_BLOCK, handler=_when_on(tools.ceo_task_block),
    )
    ctx.register_tool(
        name="ceo_task_ask_again", toolset="ceo-pack",
        schema=schemas.CEO_TASK_ASK_AGAIN, handler=_when_on(tools.ceo_task_ask_again),
    )
    ctx.register_tool(
        name="ceo_decisions", toolset="ceo-pack",
        schema=schemas.CEO_DECISIONS, handler=_when_on(tools.ceo_decisions),
    )
    ctx.register_tool(
        name="ceo_business_review", toolset="ceo-pack",
        schema=schemas.CEO_BUSINESS_REVIEW, handler=_when_on(tools.ceo_business_review),
    )

    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    # v0.7: plain talk and voice. Ordinary words reach the right tool.
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    # v0.7 phase 1: follow cards CEO Pack handed to Hermes Kanban.
    try:
        from . import kanban_bridge as _kb
    except ImportError:
        import kanban_bridge as _kb
    ctx.register_hook("kanban_task_claimed", _kb.on_kanban_task_claimed)
    ctx.register_hook("kanban_task_completed", _kb.on_kanban_task_completed)
    ctx.register_hook("kanban_task_blocked", _kb.on_kanban_task_blocked)
    # v0.8.0: an agent that crashed or went quiet, so its task stops saying "running".
    ctx.register_hook("on_kanban_worker_exited", _kb.on_kanban_worker_exited)
    ctx.register_hook("on_kanban_worker_stale_claim", _kb.on_kanban_worker_stale_claim)

    # --- Type 1 gate ---
    # Warn mode (default) logs what it WOULD have stopped. Block mode is
    # switched on only by the owner's passkey (gate.py).
    # Registration failure must not break the rest of the plugin.
    # It runs inside _on_pre_tool_call (one hook per event for this plugin).
    global _GATE_OBSERVER
    try:
        from . import gate as _gate
        _GATE_OBSERVER = _gate._on_pre_tool_call
        _gate.set_notifier(getattr(ctx, "post_message", None))
        _gate.check_config_mode()
        logger.info("CEO Pack Type 1 gate registered")
    except Exception:
        logger.exception("CEO Pack: Type 1 gate observer failed to load")

    # --- Skills ---
    skills_dir = Path(__file__).parent / "skills"
    for name in _SKILLS:
        skill_md = skills_dir / name / "SKILL.md"
        if skill_md.exists():
            description = _SKILL_DESCRIPTIONS.get(name, "")
            try:
                ctx.register_skill(name, skill_md, description=description)
            except TypeError:
                # Older hosts take (name, path) only.
                ctx.register_skill(name, skill_md)

    # --- Core commands ---
    ctx.register_command("ceo", _ceo_command, description="myCEO Pack brief and assignment help")
    ctx.register_command("q4", _as_turn(_q4_command, "Q4 closeout"), description="myCEO Pack year-end closeout checklist")
    ctx.register_command(
        "orchestrate",
        _as_turn(lambda raw: _tool_prompt(
            "ceo_orchestrate",
            "first read the user's words below and work out the goal in one plain sentence",
            raw,
        ), "Orchestration plan"),
        description="myCEO Pack orchestration plan for a goal",
    )    # --- v0.4.0: shortcuts to existing ceo_* tools ---
    # Each entry carries its own analyze-first instruction: the agent works
    # out the tool's inputs from the user's words instead of getting a bare
    # pointer. (name, tool, description, instruction)
    _shortcuts = [
        ("brief", "ceo_brief", "Start a CEO brief for a goal",
         "first read the user's words below and work out the goal in one plain sentence"),
        ("assign", "ceo_assign", "Assign one owner and one due date",
         "first read the user's words below and work out the task, which seat owns it (CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, or CRO), and one due date"),
        ("verify", "ceo_verify", "Verify a step before it counts done",
         "first read the user's words below and work out which tool ran, what it returned, and what done looks like for it"),
        ("log", "ceo_decision_log", "Log a decision",
         "first read the user's words below and work out the decision and which option was chosen"),
        ("decision", "ceo_decision_log", "Log a decision, decision-first",
         "first read the user's words below and work out the decision and which option was chosen"),
        ("route", "ceo_route", "Route a task to a seat",
         "first read the user's words below and work out the task, then which seat should own it"),
        ("models", "ceo_choose_model", "Pick or check the model",
         "first read the user's words below and work out what the user wants to know or change about the model"),
        ("weekly-pulse", "ceo_orchestrate", "Weekly pulse: orchestrate the week in one flow",
         "first read the user's words below and work out the goal for the week in one plain sentence"),
        ("closeout", "q4_closeout_checklist", "Year-end closeout checklist",
         "first read the user's words below and work out which year to close out (this year if they did not say)"),
        ("q1", "ceo_closeout_checklist", "Q1 closeout checklist",
         "first read the user's words below and work out which year and quarter to close out (this year, Q1, if they did not say)"),
        ("q2", "ceo_closeout_checklist", "Q2 closeout checklist",
         "first read the user's words below and work out which year and quarter to close out (this year, Q2, if they did not say)"),
        ("q3", "ceo_closeout_checklist", "Q3 closeout checklist",
         "first read the user's words below and work out which year and quarter to close out (this year, Q3, if they did not say)"),
        ("monthly-closeout", "ceo_closeout_checklist", "Monthly closeout checklist",
         "first read the user's words below and work out which year and month to close out (this year, this month, if they did not say)"),
        ("daily-checks", "ceo_daily_check", "Daily checks: shipped, earned, stuck, decisions",
         "first read the user's words below and work out which period to check (today if they did not say)"),
        ("eod-checks", "ceo_daily_check", "End-of-day checks and handoff",
         "first read the user's words below and work out the end-of-day period to check"),
        ("performance-checks", "ceo_performance_check", "Employee performance check",
         "first read the user's words below and work out whose performance to check"),
        ("status-check", "ceo_status_check", "Status of a briefing, assignment, task, or log",
         "first read the user's words below and work out what to check on — a briefing, assignment, task, or log entry — and its id or title if given"),
        ("roster", "ceo_roster", "C-Suite roster view (CEO Dashboard)",
         "first read the user's words below and work out what to show — the full C-Suite roster: every seat, who is bound to a real profile and who falls back to the main agent, and any capability gaps"),
    ]
    for _name, _tool, _desc, _instruction in _shortcuts:
        ctx.register_command(
            _name,
            _as_turn((lambda tool, instruction: (lambda raw: _tool_prompt(tool, instruction, raw)))(_tool, _instruction), _desc),
            description=_desc,
        )

    # --- v0.5.0: Task persistence commands ---
    _task_commands = [
        ("task-create", "ceo_task_create", "Create a persistent task with full lifecycle",
         "first read the user's words below and work out which seat owns it and the task title (a run is optional — leave it out unless the user named one)"),
        ("task-status", "ceo_task_status", "Get task status and history",
         "first read the user's words below and work out which task, by its id or title"),
        ("task-list", "ceo_task_list", "List tasks by seat, status, or run",
         "first read the user's words below and work out how to filter the list — by seat, status, or run, if the user said any"),
        ("task-assign", "ceo_task_assign", "Assign a task to an owner/profile",
         "first read the user's words below and work out which task and who owns it now"),
        ("task-complete", "ceo_task_complete", "Mark a running task completed (completed, not verified)",
         "first read the user's words below and work out which task to mark complete — only a task that is running can complete"),
        ("run-create", "ceo_run_create", "Create an orchestration run",
         "first read the user's words below and work out the goal for the run in one plain sentence"),
        ("run-status", "ceo_run_status", "Get run status and progress",
         "first read the user's words below and work out which run, by its id or goal"),
        ("goal", "ceo_goal_draft", "Draft a goal into seat tasks for the owner to confirm",
         "first read the user's words below and work out the goal in one plain sentence; then break it into one task per "
         "job, each owned by one seat, with any order between them as depends_on, and show the owner the draft"),
        ("ceo-board", "ceo_board_start", "Put a run on Hermes Kanban",
         "first read the user's words below and work out which run, by its id or goal; the tool creates the cards itself. "
         "If it says cards need the owner's OK, show them those cards in full and ask them to type the /board-confirm command it gives. "
         "If it says Kanban is off, tell the owner how to turn it on and do not create cards another way"),
    ]
    for _name, _tool, _desc, _instruction in _task_commands:
        ctx.register_command(
            _name,
            _as_turn((lambda tool, instruction: (lambda raw: _tool_prompt(tool, instruction, raw)))(_tool, _instruction), _desc),
            description=_desc,
        )
    # Owner-only approval: a real handler the user types. It is NOT model-routed
    # (no tool prompt) and there is no model-callable approval tool.
    ctx.register_command(
        "task-approve", _task_approve_command,
        description="Approve a Type 1 task (owner only): /task-approve to pick one, or /task-approve <task_id>",
    )
    ctx.register_command(
        "goal-confirm", _goal_confirm_command,
        description="Confirm a drafted goal into seat tasks (owner only): /goal-confirm <run_id>",
    )
    ctx.register_command(
        "board-confirm", _board_confirm_command,
        description="Read what each agent will be told, then confirm and start a run (owner only): /board-confirm <run_id>",
    )
    ctx.register_command(
        "goal-discard", _goal_discard_command,
        description="Discard a drafted goal (owner only): /goal-discard <run_id>",
    )
    ctx.register_command(
        "task-verify", _task_verify_command,
        description="Verify a completed task on observed evidence (owner only): /task-verify <task_id> [note]",
    )
    ctx.register_command(
        "daily-brief", _daily_brief_command,
        description="Today's brief from the CEO board, no model call: /daily-brief [YYYY-MM-DD]",
    )
    ctx.register_command(
        "ceo-review", _business_review_command,
        description="How the work is going, no model call: /ceo-review [week | month | quarter | days] [spreadsheet for the money]",
    )
    ctx.register_command(
        "decisions", _decisions_command,
        description="Decisions saved in the decision log, no model call: /decisions [words to look for]",
    )
    ctx.register_command(
        "decide", _decide_command,
        description="Say yes or no to a logged decision (owner only): /decide <code> [yes | no]",
    )
    # --- v0.5.0: Unified CEO Delegation Provider ---
    try:
        from .delegation_provider import CEODelegationProvider
        ctx.register_delegation_provider(CEODelegationProvider())
        logger.info("CEO Pack delegation provider registered")
    except ModuleNotFoundError as exc:
        # exc.name is "agent" (not "agent.delegation_provider") when the
        # top-level host package is missing; only re-raise for other modules.
        if (exc.name or "").split(".")[0] != "agent":
            raise
        logger.warning(
            "CEO Pack needs a Hermes core with pluggable delegation providers "
            "(agent.delegation_provider); update Hermes. The provider is inactive until then."
        )
    except Exception:
        logger.exception("CEO Pack: delegation provider registration failed")

    # --- v0.5.0: CLI command for delegation config ---
    try:
        from . import delegation_cli
        ctx.register_cli_command(
            name="ceo delegation",
            help="CEO delegation modes: default, ceo_pack (unified seat routes)",
            setup_fn=delegation_cli.setup_parser,
            handler_fn=delegation_cli.handle,
            description="Pick how myCEO Pack routes subagents (Default or myCEO Pack unified) "
                        "and edit per-seat routes. Changes apply to new sessions.",
        )
    except Exception:
        logger.exception("CEO Pack: delegation CLI registration failed")

    # --- v0.5.0: Slash command for in-chat delegation switching ---
    try:
        from . import delegation_slash
        ctx.register_command(
            "ceo delegation",
            delegation_slash.make_handler(ctx),
            description="Show or switch the CEO delegation mode (next session; --now for this chat)",
            args_hint="[default | ceo_pack] [--now]",
        )
    except Exception:
        logger.exception("CEO Pack: delegation slash command registration failed")
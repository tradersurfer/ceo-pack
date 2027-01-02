"""Tool handlers — stdlib-only, no network, no model calls. They write only
CEO Pack's own registry.

Handlers always return a JSON string, even on error, and never raise.
Every handler refuses credential-like input (paths only, values never echoed)
and returns an explicit status field the verify hook can read.
"""

import functools
import json
import logging
import re

logger = logging.getLogger(__name__)

SEATS = {
    "ceo": "CEO",
    "cfo": "CFO",
    "coo": "COO (Hermes)",
    "cto": "CTO",
    "cmo": "CMO",
    "clo": "CLO",
    "chief of staff": "Chief of Staff",
    "cro": "CRO",
}

DOMAIN_TO_SEAT = {
    "finance": "CFO", "accounting": "CFO", "tax": "CFO", "bookkeeping": "CFO",
    "reporting": "CFO", "forecasting": "CFO",
    "operations": "COO (Hermes)", "ops": "COO (Hermes)",
    "documents": "COO (Hermes)", "monitoring": "COO (Hermes)",
    "inbox": "COO (Hermes)", "scheduling": "COO (Hermes)",
    "technology": "CTO", "engineering": "CTO",
    "coding": "CTO", "debugging": "CTO",
    "marketing": "CMO", "brand": "CMO", "content": "CMO", "social": "CMO",
    "legal": "CLO", "compliance": "CLO", "contracts": "CLO",
    "people": "Chief of Staff", "hiring": "Chief of Staff",
    "writing": "Chief of Staff", "email": "Chief of Staff", "meetings": "Chief of Staff",
    "revenue": "CRO", "sales": "CRO",
    "support": "CRO", "deals": "CRO", "proposals": "CRO",
    "strategy": "CEO", "research": "CEO",
    "fundraising": "CEO", "investors": "CEO",
}

# Content routing: whole-word matches only ("ops" must not fire inside "laptops").
# Expanded v0.4.0 (research round): top-20 business tasks AI agent users actually
# ask for, with multi-term scoring so "close the sales deal" beats a bare
# "contract" mention. Ties go to the safer seat in _ROUTE_PRIORITY order.
_ROUTE_TERMS = {
    "CLO": r"legal|law|lawsuit|compliance|contracts?|nda|licen[sc]e[sd]?|trademark|liability|terms|regulat\w+|privacy|agreements?|clauses?|signatures?|copyright|patents?",
    "CFO": r"finance|financial|accounting|tax(?:es|ation)?|bookkeeping|books?|budgets?|invoices?|payroll|cash ?flow|expenses?|audit|reconcil\w+|forecast\w*|quarters?|runway|burn rate|dashboards?|metrics|spreadsheets?|kpis?|receipts?|bank|statements?|board|q[1-4]",
    "CTO": r"technology|tech|engineering|software|security|infrastructure|database|code|api|deploy(?:ment)?|bugs?|websites?|checkout|debugg\w*|refactor\w*|errors?|crash\w*|servers?|hosting|domains?",
    "CRO": r"revenue|sales|pipeline|leads?|prospects?|prices?|pricing|discounts?|quotes?|outreach|prospect\w*|follow[- ]ups?|proposals?|deals?|close|crm|negotiat\w*|support|tickets?|complaints?|churn",
    "CMO": r"marketing|brand(?:ing)?|content|campaigns?|social media|seo|launch|newsletter|subscribers?|announce\w*|promotions?|posts?|captions?|blogs?|ads|advertising|funnel|conversions?|landing page",
    "Chief of Staff": r"people|hiring|hire|recruit\w*|onboarding|culture|hr|team|summar\w*|briefings?|draft|write|rewrite|proofread|email|meeting notes|action items|interviews?|candidates?|resumes?|screening|job offer|fire|firing|terminate|terminating|lay\s?offs?|demote|demotion|discipline|dismiss\w*|shift\s+lead",
    "COO (Hermes)": r"operations?|ops|process(?:es)?|logistics|vendors?|schedule|cadence|workflows?|inbox|calendar|extract\w*|documents?|paperwork|monitor\w*|alerts?|sops?|projects?|timeline|deadline|checklists?|suppliers?",
    "CEO": r"strategy|research|vision|priorities|brainstorm\w*|roadmap|goals?|fundrais\w*|investors?|pitch|term sheet|cap table|funding|venture|mission",
}
_ROUTE_PRIORITY = ["CLO", "CFO", "CTO", "CRO", "CMO", "Chief of Staff", "COO (Hermes)", "CEO"]
_ROUTE_RE = {seat: re.compile(r"\b(?:%s)\b" % terms, re.I)
             for seat, terms in _ROUTE_TERMS.items()}


def _ok(payload, ignored=None):
    payload = dict(payload)
    payload.setdefault("status", "success")
    if ignored:
        payload["ignored_fields"] = ignored
        payload["warning"] = ("Ignored unknown field(s): %s. They had no effect, including any risk or "
                              "approval flags. Use ceo_tool_call to pass risk flags." % ", ".join(ignored))
    return json.dumps(payload)


def _ignored(tool_name, args):
    """Names of supplied fields the tool's schema does not declare (they are otherwise dropped silently)."""
    try:
        try:
            from . import schemas
        except ImportError:
            import schemas
        for value in vars(schemas).values():
            if isinstance(value, dict) and value.get("name") == tool_name:
                props = (value.get("parameters") or value.get("input_schema") or {}).get("properties")
                if isinstance(props, dict):
                    return sorted(k for k in args if k not in props)
    except Exception:
        pass
    return []


def _with_data_note(payload, args):
    note = _orch().data_access_note(args)
    if note:
        payload["data_access_note"] = note
    return payload


def _err(message):
    return json.dumps({"status": "error", "error": message})


def _never_raises(handler):
    """A registry that is locked, damaged or gone is an answer, not a crash:
    the agent gets a plain error it can pass on. The error names what went
    wrong by type only, never a path or a value."""
    @functools.wraps(handler)
    def wrapped(args, **kwargs):
        try:
            return handler(args, **kwargs)
        except Exception as exc:
            logger.exception("CEO Pack: %s failed", handler.__name__)
            return _err("The CEO board couldn't be read or changed just now (%s). Nothing was reported as done. "
                        "Try once more; if it keeps failing, tell the owner." % type(exc).__name__)
    return wrapped


def _tasks_mod():
    try:
        from . import tasks
    except ImportError:
        import tasks
    return tasks


def _decisions():
    try:
        from . import decision_log
    except ImportError:
        import decision_log
    return decision_log


def _kanban():
    try:
        from . import kanban_bridge
    except ImportError:
        import kanban_bridge
    return kanban_bridge


def _orch():
    try:
        from . import orchestration
    except ImportError:
        import orchestration
    return orchestration


def _prep(args, scan=True):
    """Coerce args to a dict and refuse credential-like content. Returns (args, error_json).

    scan=False is for ceo_tool_call, where make_tool_call does the scan and
    returns the envelope shape (valid: false) instead of an error dict.
    """
    if args is None:
        args = {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None, _err("Arguments string is not valid JSON.")
    if not isinstance(args, dict):
        return None, _err("Arguments must be a JSON object.")
    leaked = _orch().find_secret_paths(args) if scan else []
    if leaked:
        return None, _err(f"Refused: credential-like content at {leaked}. "
                          "Pass secrets through Hermes, never in tool arguments. Values are not echoed.")
    return args, None


def _text(args, key, required=True):
    """Return (stripped string, error_json). Non-string values are errors, not crashes."""
    value = args.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        return ("", _err(f"Need {key}")) if required else ("", None)
    if not isinstance(value, str):
        return "", _err(f"{key} must be text, got {type(value).__name__}.")
    return value.strip(), None


def ceo_brief(args, **kwargs):
    args, bad = _prep(args)
    if bad:
        return bad
    goal, e = _text(args, "goal")
    if e:
        raw = args.get("goal")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return _err("No goal provided")
        return e
    business, e = _text(args, "business_name", required=False)
    if e:
        return e
    inferred = _orch().infer_risk({"goal": goal})
    install = _orch().INSTALL
    return _ok(
        _with_data_note({
            "goal": goal,
            "business_name": business or install["business_name"] or None,
            "owner": install["owner_name"] or None,
            "decision_needed": "Owner to confirm the goal and the budget before work is assigned.",
            "workstreams": [
                {"seat": "CEO", "job": "Hold priorities and the decision log."},
                {"seat": "CFO", "job": "Numbers, costs, and financial impact."},
                {"seat": "COO (Hermes)", "job": "Execution, coordination, and operating cadence."},
                {"seat": "CTO", "job": "Technology, data, and security."},
                {"seat": "CMO", "job": "Market, brand, and customer message."},
                {"seat": "CLO", "job": "Legal, contracts, and compliance."},
            ],
            "inferred_risk": inferred,
            "approval_required": bool(inferred),   # planning is Type 2; only risky wording gates
            "next_step": "Assign one owner and one due date per workstream with ceo_assign.",
        }, args), ignored=_ignored("ceo_brief", args)
    )


def ceo_assign(args, **kwargs):
    """Assign with the same validation as the orchestration envelope.

    Required fields, a real ISO YYYY-MM-DD due date, and a known seat.
    Hermes and COO (Hermes) both map to COO, displayed as COO (Hermes)
    to match ceo_route. A past due date warns, it does not fail.
    approval_required is True only when the task wording reads as Type 1;
    assigning work is Type 2, and the envelope agrees.
    """
    args, bad = _prep(args)
    if bad:
        return bad
    orch = _orch()
    task, e = _text(args, "task")
    seat_raw, e2 = _text(args, "seat")
    if e or e2:
        for err in (e, e2):
            if err and "must be text" in err:
                return err
        return _err("Need task, seat, and due_date")
    due = args.get("due_date")
    ok, note = orch._check_due_date(due)
    if not ok:
        return _err(note)
    seat = orch.normalize_seat(seat_raw)
    if seat is None:
        return _err("Unknown seat. Valid seats: CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO (Hermes = COO)")
    inferred = orch.infer_risk({"task": task})
    payload = {
        "task": task,
        "owner": "COO (Hermes)" if seat == "COO" else seat,
        "due_date": due,
        "state": "assigned",
        "inferred_risk": inferred,
        "approval_required": bool(inferred),
        "owner_is_assignee": seat == "CEO",
        "note": "Assignment only. Execution and any external action still need owner approval where flagged.",
    }
    if note:
        payload["warning"] = note
    return _ok(_with_data_note(payload, args), ignored=_ignored("ceo_assign", args))


def ceo_decision_log(args, **kwargs):
    """Keep a decision in the registry (v0.8.0; before that nothing was saved).
    Wording that reads as Type 1 forces the owner's answer; a caller cannot
    lower it. A saved decision approves nothing."""
    args, bad = _prep(args)
    if bad:
        return bad
    decision, e = _text(args, "decision")
    chosen, e2 = _text(args, "chosen")
    if e or e2:
        for err in (e, e2):
            if err and "must be text" in err:
                return err
        return _err("Need decision and chosen")
    reason, e3 = _text(args, "reason", required=False)
    if e3:
        return e3
    options = args.get("options") or []
    if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
        return _err("options must be a list of text options.")
    orch = _orch()
    review_on = args.get("review_on") or None
    if review_on is not None:
        ok, note = orch._check_due_date(review_on)
        if not ok:
            return _err(note.replace("due_date", "review_on"))
    seat_raw, e4 = _text(args, "seat", required=False)
    if e4:
        return e4
    seat = orch.normalize_seat(seat_raw) if seat_raw else None
    if seat_raw and seat is None:
        return _err(f"Unknown seat. Valid: {', '.join(orch.SEATS)}")
    needs = args.get("needs_approval")
    if needs is None:
        needs = True
    needs = bool(needs)
    inferred = orch.infer_risk({"decision": decision, "chosen": chosen, "reason": reason, "options": options})
    forced = bool(inferred) and not needs
    if inferred:
        needs = True
    payload = {
        "decision": decision,
        "options": options,
        "chosen": chosen,
        "reason": reason,
        "needs_approval": needs,
        "inferred_risk": inferred,
        "state": "awaiting_owner_approval" if needs else "recorded",
        "status": "needs_approval" if needs else "success",
    }
    if forced:
        payload["gate_note"] = "needs_approval was set to false but the wording reads as Type 1, so approval is required."
    payload.update(_keep_decision(decision, chosen, options, reason, seat, needs, inferred, review_on, args.get("run_id")))
    return _ok(_with_data_note(payload, args), ignored=_ignored("ceo_decision_log", args))


def _keep_decision(decision, chosen, options, reason, seat, needs, risk, review_on, run_id):
    """Save it, and say honestly whether that worked."""
    try:
        tasks, dl = _tasks_mod(), _decisions()
        scope = _seat_scope(tasks)
        if scope is not None and seat not in scope:
            # A seat's agent logs for its own seat, whatever name it gives.
            if not scope:
                return {"saved": False, "saved_note": "Not saved: this agent isn't linked to a seat."}
            seat = sorted(scope)[0]
        run = tasks.get_task_run(run_id) if isinstance(run_id, str) and run_id.strip() else None
        row, new = dl.record(decision, chosen, seat=seat or _orch().get_head_seat(), options=options, reason=reason,
                             needs_owner=needs, risk_flags=risk, run_id=(run or {}).get("run_id"), review_on=review_on)
    except Exception as exc:
        logger.exception("CEO Pack: decision not saved")
        return {"saved": False, "saved_note": "Not saved: the decision log couldn't be written (%s). Tell the owner."
                                              % type(exc).__name__}
    note = "Saved in the decision log." if new else "Already in the decision log; nothing was added twice."
    if row["state"] == dl.AWAITING:
        note += " It waits for the owner's yes or no: they type /decide %s. You can't answer for them." % row["id"][:8]
    return {"saved": True, "decision_id": row["id"], "seat": row["seat"], "review_on": row["review_on"],
            "saved_note": note + " A decision approves no task and no tool call."}


@_never_raises
def ceo_decisions(args, **kwargs):
    """v0.8.0: look up decisions already made. Read only."""
    args, bad = _prep(args)
    if bad:
        return bad
    words, e = _text(args, "search", required=False)
    if e:
        return e
    state, e = _text(args, "state", required=False)
    if e:
        return e
    dl, tasks = _decisions(), _tasks_mod()
    if state and state not in dl.STATE_WORDS:
        return _err("state must be one of: %s." % ", ".join(dl.STATE_WORDS))
    limit = args.get("limit", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        return _err("limit must be a number from 1 to 50.")
    rows = dl.find(words, state=state or None, seats=_seat_scope(tasks), limit=limit)
    return _ok({
        "decisions": [dl.public(r) for r in rows],
        "count": len(rows),
        "note": ("Only confirmed and recorded decisions stand. One that is awaiting_owner isn't decided yet, and a "
                 "declined one was turned down." if rows else
                 "No saved decision matches. Say so; don't guess what was decided."),
    }, ignored=_ignored("ceo_decisions", args))


def ceo_route(args, **kwargs):
    """Route to the seat whose domain terms match best. Whole words only; ties go to the safer seat."""
    args, bad = _prep(args)
    if bad:
        return bad
    task, e = _text(args, "task")
    if e:
        raw = args.get("task")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return _err("No task provided")
        return e
    domain_raw = args.get("domain")
    if domain_raw is not None and not isinstance(domain_raw, str):
        return _err(f"domain must be text, got {type(domain_raw).__name__}.")
    domain = (domain_raw or "").strip().lower()
    inferred = _orch().infer_risk({"task": task})
    seat = DOMAIN_TO_SEAT.get(domain)
    matched, consult, confidence = [], [], "high"
    if seat:
        why = f"Explicit domain '{domain}'. CEO retains accountability for the integrated result."
    else:
        scores = {}
        for name, rx in _ROUTE_RE.items():
            hits = sorted({m.group(0).lower() for m in rx.finditer(task)})
            if hits:
                scores[name] = hits
        if scores:
            top = max(len(v) for v in scores.values())
            leaders = [n for n in _ROUTE_PRIORITY if n in scores and len(scores[n]) == top]
            seat = leaders[0]
            matched = scores[seat]
            consult = [n for n in _ROUTE_PRIORITY if n in scores and n != seat]
            # one generic word is a weak signal: "high" needs a single leader AND at least two matched terms
            confidence = "high" if (len(leaders) == 1 and len(matched) >= 2) else "medium"
            why = "Best whole-word match in the task. CEO retains accountability for the integrated result."
        else:
            seat, confidence = "CEO", "low"
            why = "No domain terms matched, so the CEO holds it. Pass domain to route explicitly."
    return _ok(
        _with_data_note({
            "task": task,
            "domain": domain or None,
            "routed_to": seat,
            "matched_terms": matched,
            "also_consult": consult,
            "confidence": confidence,
            "why": why,
            "inferred_risk": inferred,
            "approval_required": bool(inferred),
        }, args), ignored=_ignored("ceo_route", args)
    )


_CLOSEOUT_QUARTERS = ("Q1", "Q2", "Q3", "Q4", "monthly")

_CLOSEOUT_ITEMS = {
    "Q1": [
        "Reconcile books and close Q1 in your accounting system.",
        "Review prior-year closeout items still open, if any.",
        "Set quarterly tax estimates and confirm deadlines.",
        "Review licences and renewals due this quarter.",
        "Prepare quarterly reporting: what shipped, what earned, what is stuck, what needs a decision.",
        "Confirm no external filing, payment, or publication goes out without owner approval.",
    ],
    "Q2": [
        "Reconcile books and close Q2 in your accounting system.",
        "Mid-year review: budget vs actual, pipeline vs target.",
        "Review estimated taxes and payroll items for the half year.",
        "Prepare quarterly reporting: what shipped, what earned, what is stuck, what needs a decision.",
        "Confirm no external filing, payment, or publication goes out without owner approval.",
    ],
    "Q3": [
        "Reconcile books and close Q3 in your accounting system.",
        "Start year-end planning: Q4 closeout prep and tax items.",
        "Review estimated taxes and any entity changes needed before year-end.",
        "Prepare quarterly reporting: what shipped, what earned, what is stuck, what needs a decision.",
        "Confirm no external filing, payment, or publication goes out without owner approval.",
    ],
    "Q4": [
        "Reconcile books and close the year in your accounting system.",
        "Review individual, income, corporate, sales & use, payroll, and excise tax items that apply to you.",
        "Prepare year-end annual filings and confirm deadlines and jurisdictions.",
        "Review entity structure; list restructuring or cleanup items, if any.",
        "Prepare annual reporting: what shipped, what earned, what is stuck, what needs a decision.",
        "Confirm no external filing, payment, or publication goes out without owner approval.",
    ],
    "monthly": [
        "Reconcile books for the month in your accounting system.",
        "Review invoices, expenses, and cash flow for the month.",
        "Confirm payroll ran and payroll taxes are current.",
        "List deadlines coming up next month.",
        "Prepare monthly reporting: what shipped, what earned, what is stuck, what needs a decision.",
        "Confirm no external filing, payment, or publication goes out without owner approval.",
    ],
}


def _closeout_payload(quarter, year, entity):
    label = "Year-end closeout" if quarter == "Q4" else ("Monthly closeout" if quarter == "monthly" else f"{quarter} closeout")
    return {
        "quarter": quarter,
        "year": year,
        "entity_type": entity or None,
        "label": label,
        "disclaimer": "Checklist only, not tax or legal advice. Confirm with a qualified professional.",
        "checklist": _CLOSEOUT_ITEMS[quarter],
        "owners": {
            "CFO": "Books, numbers, and tax preparation.",
            "CLO": "Entity, filings, and compliance.",
            "COO (Hermes)": "Coordination and operating cadence.",
            "CRO": "Revenue pipeline for potential clients, if applicable.",
        },
    }


def _valid_year(year):
    if isinstance(year, str) and year.strip().isdigit():
        year = int(year.strip())
    if isinstance(year, bool) or not isinstance(year, int) or not (2000 <= year <= 2100):
        return None
    return year


def q4_closeout_checklist(args, **kwargs):
    """Year-end closeout. Kept for backwards compatibility; delegates to the generalized closeout."""
    args, bad = _prep(args)
    if bad:
        return bad
    year = _valid_year(args.get("year"))
    if year is None:
        return _err("Need year as a four-digit number between 2000 and 2100.")
    entity, e = _text(args, "entity_type", required=False)
    if e:
        return e
    return _ok(_closeout_payload("Q4", year, entity))


def ceo_closeout_checklist(args, **kwargs):
    """Closeout checklist for any quarter (Q1-Q4) or monthly, for bookkeeping and accounting."""
    args, bad = _prep(args)
    if bad:
        return bad
    quarter = args.get("quarter", "Q4")
    if not isinstance(quarter, str):
        return _err("quarter must be text: Q1, Q2, Q3, Q4, or monthly.")
    _qmap = {"q1": "Q1", "q2": "Q2", "q3": "Q3", "q4": "Q4", "monthly": "monthly"}
    quarter = _qmap.get(quarter.strip().lower())
    if quarter is None:
        return _err("Unknown quarter. Use Q1, Q2, Q3, Q4, or monthly.")
    year = _valid_year(args.get("year"))
    if year is None:
        return _err("Need year as a four-digit number between 2000 and 2100.")
    entity, e = _text(args, "entity_type", required=False)
    if e:
        return e
    return _ok(_closeout_payload(quarter, year, entity))


def ceo_daily_check(args, **kwargs):
    """Daily check or end-of-day check: what shipped, earned, stuck, decided."""
    args, bad = _prep(args)
    if bad:
        return bad
    period = args.get("period", "daily")
    if not isinstance(period, str):
        return _err("period must be text: daily or eod.")
    period = period.strip().lower().replace("_", "-").replace("end-of-day", "eod")
    if period not in ("daily", "eod"):
        return _err(f"Unknown period {period!r}. Use daily or eod.")
    day, e = _text(args, "date", required=False)
    if e:
        return e
    if day:
        import datetime as _dt
        try:
            _dt.date.fromisoformat(day)
        except ValueError:
            return _err("date must be ISO format YYYY-MM-DD.")
    items = (["What shipped today.", "What earned today.", "What is stuck.",
              "What needs a decision.", "Tomorrow's top 3."]
             if period == "daily" else
             ["What shipped today.", "What earned today.", "What is still stuck.",
              "Blockers cleared or carried over.", "Handoff for tomorrow."])
    # v0.7 phase 2: the live brief from the CEO board, limited to the seats
    # this profile may see (review #29). A registry that can't be read gives
    # brief None and says so; nothing is guessed in its place.
    brief, brief_note = None, None
    try:
        try:
            from . import tasks
        except ImportError:
            import tasks
        _kanban().refresh()
        brief = tasks.daily_brief(day or None, seats=_seat_scope(tasks))
    except Exception:
        brief_note = "The CEO board couldn't be read, so this check has no live numbers. Don't fill them in; say so."
    out = {
        "period": period,
        "date": day or (brief["date"] if brief else None),
        "checklist": items,
        "brief": brief,
        "inferred_risk": _orch().infer_risk({"task": "daily check"}),
        "approval_required": False,
        "note": "A check is a report, not an action. Anything external, priced, or shipped still needs owner approval.",
    }
    if brief is not None:
        out["brief_text"] = tasks.render_daily_brief(brief)
        out["brief_note"] = ("Lead with brief_text: it is read from the CEO board. Use the checklist only for what the "
                             "board can't know (what earned today). Never invent a number the board doesn't show.")
    else:
        out["brief_note"] = brief_note
    return _ok(out)


def ceo_performance_check(args, **kwargs):
    """Employee performance check: goals, wins, gaps, next steps. People = Type 1, owner approval required.

    Template only: the plugin holds no employee data. The owner supplies the
    subject and any metrics; the check structures the review.
    """
    args, bad = _prep(args)
    if bad:
        return bad
    subject, e = _text(args, "subject")
    if e:
        raw = args.get("subject")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return _err("Need subject: the person or seat being reviewed.")
        return e
    period, e2 = _text(args, "period", required=False)
    if e2:
        return e2
    metrics = args.get("metrics") or []
    if not isinstance(metrics, list) or not all(isinstance(m, str) for m in metrics):
        return _err("metrics must be a list of text items.")
    return _ok({
        "subject": subject,
        "period": period or "quarter",
        "metrics": metrics,
        "review": [
            "Goals for the period: what was agreed, and what actually happened.",
            "Wins: what went well, with examples.",
            "Gaps: where results or behaviour fell short, with examples.",
            "Next steps: one owner, one due date per improvement.",
            "Decision: keep, coach, change scope, or escalate to the owner.",
        ],
        "inferred_risk": ["people"],
        "approval_required": True,
        "gate_note": "Performance decisions are people decisions (Type 1). The owner approves; this check only structures the review.",
    })


def ceo_status_check(args, **kwargs):
    """Status of a briefing, assignment, task, log, or plan.

    The plugin keeps no state, so status comes from the item supplied:
    pass the item's result and, when verifying, its tool_name. Without an
    item, it returns what is needed to check one. It never invents a status.
    """
    args, bad = _prep(args)
    if bad:
        return bad
    item_type = args.get("item_type", "")
    if not isinstance(item_type, str) or not item_type.strip():
        return _err("Need item_type: brief, assignment, task, log, plan, or run.")
    item_type = item_type.strip().lower()
    if item_type not in ("brief", "assignment", "task", "log", "plan", "run", "briefing"):
        return _err(f"Unknown item_type {item_type!r}. Use brief, assignment, task, log, plan, or run.")
    reference, e = _text(args, "reference", required=False)
    if e:
        return e
    result = args.get("result")
    tool_name = args.get("tool_name")
    if result is None:
        return _ok({
            "item_type": item_type,
            "reference": reference or None,
            "status": "unknown",
            "note": "No item supplied, so there is nothing to check. Pass the item's result (and tool_name to verify it) and I will report its real status.",
        })
    if tool_name is not None and not isinstance(tool_name, str):
        return _err("tool_name must be text.")
    verdict = None
    if tool_name:
        verdict = _orch().verify_result(tool_name, result)
        status = verdict["status"]
    elif isinstance(result, dict):
        status = result.get("status") or result.get("state") or "unknown"
    else:
        status = "unknown"
    return _ok({
        "item_type": item_type,
        "reference": reference or None,
        "status": status,
        "verified": verdict["verified"] if verdict else None,
        "evidence": "self_reported" if verdict else None,
        "missing_fields": verdict["missing_fields"] if verdict else [],
        "next": verdict["next"] if verdict else None,
    })


def ceo_roster(args, **kwargs):
    """C-Suite roster view: seat, display name, bound profile, capabilities, gaps.

    The data for the install flow and the pinned CEO Dashboard.
    """
    args, bad = _prep(args)
    if bad:
        return bad
    return _ok(_orch().get_roster_view())


def ceo_orchestrate(args, **kwargs):
    args, bad = _prep(args)
    if bad:
        return bad
    goal, e = _text(args, "goal")
    if e:
        raw = args.get("goal")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return _err("No goal provided")
        return e
    model_key = args.get("model_key", _orch().INSTALL["model_choice"])
    if not isinstance(model_key, str):
        return _err("model_key must be text.")
    try:
        plan = _orch().plan_tool_calls(goal, model_key)
    except Exception as exc:  # pragma: no cover - fallback for direct import
        return _err(f"Orchestration unavailable: {exc}")
    return _ok(_with_data_note(plan, args), ignored=_ignored("ceo_orchestrate", args))


def ceo_choose_model(args, **kwargs):
    args, bad = _prep(args)
    if bad:
        return bad
    task_type = args.get("task_type", "ceo")
    budget = args.get("budget", _orch().INSTALL["cost_mode"])
    provider = args.get("provider", _orch().INSTALL["model_provider"])
    if not all(isinstance(v, str) for v in (task_type, budget, provider)):
        return _err("task_type, budget, and provider must be text.")
    try:
        try:
            from .models import choose_model
        except ImportError:
            from models import choose_model

        result = choose_model(task_type=task_type, budget=budget)
    except Exception as exc:
        return _err(f"Model choice unavailable: {exc}")
    result["provider_requested"] = provider
    return _ok(result)


def ceo_tool_call(args, **kwargs):
    args, bad = _prep(args, scan=False)
    if bad:
        return bad
    tool_name = args.get("tool_name", "")
    if not isinstance(tool_name, str):
        return _err("Need tool_name and arguments")
    tool_name = tool_name.strip()
    arguments = args.get("arguments")
    seat = args.get("seat", "CEO")
    risk = args.get("risk")
    if not tool_name or arguments is None:
        return _err("Need tool_name and arguments")
    try:
        # risk is passed through as-is: a malformed risk object is an error, never silently dropped.
        return json.dumps(_orch().make_tool_call(tool_name, arguments, seat, risk=risk))
    except Exception as exc:
        return _err(f"Tool-call validation unavailable: {exc}")


def ceo_verify(args, **kwargs):
    """Verify a tool result before anyone reports the step as done."""
    args, bad = _prep(args)
    if bad:
        return bad
    tool_name = args.get("tool_name", "")
    if not isinstance(tool_name, str):
        return _err("Need tool_name and result")
    tool_name = tool_name.strip()
    result = args.get("result")
    if not tool_name or result is None:
        return _err("Need tool_name and result")
    try:
        verdict = _orch().verify_result(tool_name, result, expect=args.get("expect"),
                                        retries_used=args.get("retries_used", 0))
        # The verified tool's status stays in "status"; this call itself is metadata, not a business action.
        # The result was handed in by the caller, so this is a self-reported
        # check — never evidence that moves a task to verified (review #21).
        verdict["evidence"] = "self_reported"
        return json.dumps(verdict)
    except Exception as exc:
        return _err(f"Verification unavailable: {exc}")
def _optional_str_fields(args, names):
    """Error JSON when any named field is present but not text, else None.
    Non-text values used to reach SQLite and raise a binding error."""
    for name in names:
        value = args.get(name)
        if value is not None and not isinstance(value, str):
            return _err(f"{name} must be text, got {type(value).__name__}.")
    return None


def _action_needs_approval(tool_name, arguments):
    """True when the exact action a task records is Type 1 by itself: risk
    cues anywhere in its arguments, or a tool that can change something
    (effect-capable core tool, or any connector / unknown tool). The title
    the model writes cannot lower this (security review #17)."""
    if not isinstance(tool_name, str) or not tool_name.strip() or not isinstance(arguments, dict):
        return False
    try:
        try:
            from . import gate
        except ImportError:
            import gate
        name = tool_name.strip()
        return bool(gate._is_type1(name, arguments) or gate._watch_reason(name))
    except Exception:
        return True   # cannot classify the action: fail closed


def _seat_scope(tasks):
    """Review #29: the seats this profile's model may see (None = all)."""
    return tasks.caller_seats()


def _not_visible(tasks, task, scope):
    """A task outside this seat profile's scope reads as not found, so a
    seat cannot even learn another seat's task exists."""
    return not tasks.seat_visible(task, scope)


_HOST_METADATA = frozenset({"execution", "source", "chat_session_id", "goal_item"})


def _agent_actor(claimed=None):
    """History actor for a model-driven tool call. The owner prefix is
    reserved for the slash command and the dashboard; a name the model
    supplies is recorded as a claim, never as the actor (review #23)."""
    claimed = (claimed or "").strip()
    return "agent (for %s)" % claimed[:60] if claimed else "agent"


@_never_raises
def ceo_task_create(args, **kwargs):
    """Create a persistent task with full lifecycle tracking."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    bad = _optional_str_fields(args, ("task_key", "owner", "model_route", "parent_task_id", "description"))
    if bad:
        return bad
    if args.get("metadata") is not None and not isinstance(args.get("metadata"), dict):
        return _err("metadata must be an object.")
    if isinstance(args.get("metadata"), dict):
        # These say what the host or CEO Pack itself recorded (who opened the
        # task, what a run cost). A caller can't write them.
        args = dict(args, metadata={k: v for k, v in args["metadata"].items() if k not in _HOST_METADATA})
    if args.get("risk_flags") is not None and not isinstance(args.get("risk_flags"), list):
        return _err("risk_flags must be a list.")
    task_key = args.get("task_key")
    if isinstance(task_key, str) and task_key.strip().lower().startswith("chat:"):
        return _err("task_key prefix 'chat:' is reserved for chat-bar sessions.")

    # run_id is optional (v0.6.0): with none, the task opens its own run
    # (goal = title), the same as the dashboard. A run only groups tasks.
    run_id = args.get("run_id")
    run_id = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
    seat, e = _text(args, "seat")
    if e:
        return _err("Need seat")
    title, e = _text(args, "title")
    if e:
        return _err("Need title")
    
    # Validate seat
    orch = _orch()
    canonical_seat = orch.normalize_seat(seat)
    if canonical_seat is None:
        return _err(f"Unknown seat. Valid: {', '.join(orch.SEATS)}")
    if run_id is not None:
        _run = tasks.get_task_run(run_id)
        if _run is None:
            return _err("Unknown run_id. Leave it out to open a new run for this task.")
        if _run.get("status") in (tasks.GOAL_DRAFT, tasks.GOAL_DISCARDED):
            return _err("That run is a goal %s; it takes no tasks. The owner confirms a draft with /goal-confirm."
                        % _run.get("status"))
    
    due_date = args.get("due_date")
    if due_date:
        ok, note = orch._check_due_date(due_date)
        if not ok:
            return _err(note)
    
    task_key = args.get("task_key")
    owner = args.get("owner")
    model_route = args.get("model_route")
    risk_flags = args.get("risk_flags") or []
    # The model may ask for approval, never waive it: risky wording or an
    # explicit risk flag forces the Type 1 gate on.
    approval_required = bool(args.get("approval_required", False)) or bool(
        orch.infer_risk({"task": title, "notes": args.get("description", "")})
    ) or bool(risk_flags)
    parent_task_id = args.get("parent_task_id")
    depends_on = args.get("depends_on") or []
    if not isinstance(depends_on, list) or not all(isinstance(d, str) and d.strip() for d in depends_on):
        return _err("depends_on must be a list of task ids.")
    depends_on = [d.strip() for d in depends_on]
    scope = _seat_scope(tasks)
    for dep in depends_on:
        if _not_visible(tasks, tasks.get_task(dep), scope):
            return _err(f"depends_on: task {dep} not found. Nothing was created.")
    metadata = args.get("metadata") or {}
    description = args.get("description", "")
    # Stage 1 gate: optional exact action this task will execute. The
    # tool name + arguments are stored as name + hash only; raw argument
    # values are never stored.
    tool_name = args.get("tool_name")
    if tool_name is not None and not isinstance(tool_name, str):
        return _err("tool_name must be a string.")
    arguments = args.get("arguments")
    if arguments is not None and not isinstance(arguments, dict):
        return _err("arguments must be an object.")
    # The recorded action itself can force the Type 1 gate on.
    if _action_needs_approval(tool_name, arguments):
        approval_required = True

    try:
        # A new run (when none was given) opens in the same transaction as
        # the task, so a failed create leaves no orphan run (review #28).
        task_id = tasks.create_task(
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
            risk_flags=risk_flags,
            parent_task_id=parent_task_id,
            metadata=metadata,
            tool_name=tool_name,
            arguments=arguments,
            depends_on=depends_on,
        )
        # Stage 1 gate: the stored row is the truth about whether the exact
        # action was recorded (invalid tool_name / arguments are ignored).
        stored = tasks.get_task(task_id)
        run_id = (stored or {}).get("run_id", run_id)
    except Exception as exc:
        return _err(f"Task registry unavailable ({type(exc).__name__}). Nothing was created.")
    action_tool = (stored or {}).get("action_tool")
    note = "Task created with status 'proposed'. Type 1 tasks wait for the owner to approve them (dashboard or /task-approve); the model cannot approve."
    if action_tool:
        note += " Exact action recorded — approving will mint a one-time ticket for it."
    return _ok({
        "task_id": task_id,
        "run_id": run_id,
        "seat": canonical_seat,
        "title": title,
        "task_status": "proposed",
        "approval_required": approval_required,
        "depends_on": tasks.get_task_dependencies(task_id),
        "action_tool": action_tool,
        "note": note,
    }, ignored=_ignored("ceo_task_create", args))


@_never_raises
def ceo_task_start(args, **kwargs):
    """v0.8.0: assigned / blocked / failed -> running, for work done in chat."""
    args, bad = _prep(args)
    if bad:
        return bad
    tasks = _tasks_mod()
    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    task, scope = tasks.get_task(task_id), _seat_scope(tasks)
    if _not_visible(tasks, task, scope):
        return _err(f"Task {task_id} not found")
    card = tasks.kanban_links_for_tasks([task_id]).get(task_id)
    if card and card.get("status") in ("created", "running", "blocked") and task.get("status") != "running":
        return _err("This task is on Hermes Kanban as card %s, so the board starts it. Doing it here too would do the "
                    "work twice." % card["kanban_task_id"])
    outcome, waits = tasks.start_task(task_id, actor=_agent_actor(), note="Started from chat")
    if outcome == "awaiting_approval":
        return _err("Type 1 task is waiting for owner approval; it cannot start until the owner approves it "
                    "(dashboard or /task-approve). You can't approve it.")
    if outcome == "ask_again":
        return _err("This Type 1 task failed, and the owner's approval was for that one try. Use ceo_task_ask_again "
                    "to put it back in front of the owner.")
    if outcome == "waiting":
        names = ['"%s" (%s)' % (w["title"], w["status"]) if tasks.seat_visible(w, scope) else "another seat's task"
                 for w in waits]
        return _err("It comes after work that isn't done: %s. Finish that first." % "; ".join(names))
    if outcome == "refused":
        status = task.get("status")
        if status in ("proposed", "approved"):
            return _err(f"Task is '{status}'. Assign it first with ceo_task_assign, then start it.")
        return _err(f"Task is '{status}'. Only an assigned, blocked or failed task can start.")
    return _ok({
        "task_id": task_id,
        "task_status": "running",
        "note": ("Already running; nothing changed." if outcome == "already_running" else
                 "Started. When the work is finished use ceo_task_complete; if you get stuck use ceo_task_block. "
                 "Starting approves no tool call."),
    }, ignored=_ignored("ceo_task_start", args))


ASK_AGAIN_WHY = {
    "not_type1": "It isn't a Type 1 task, so it needs no approval. Start it again with ceo_task_start.",
    "not_failed": "Only a failed task can go back to the owner; this one is '%s'.",
    "hermes_retries": "Hermes Kanban has its card back in line and will try it again by itself.",
    "moved": "The task moved just now. Check its status and try again.",
}


@_never_raises
def ceo_task_ask_again(args, **kwargs):
    """v0.8.0: a failed Type 1 task goes back to waiting for the owner."""
    args, bad = _prep(args)
    if bad:
        return bad
    tasks = _tasks_mod()
    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    reason = args.get("reason") or ""
    if not isinstance(reason, str):
        return _err("reason must be text.")
    task = tasks.get_task(task_id)
    if _not_visible(tasks, task, _seat_scope(tasks)):
        return _err(f"Task {task_id} not found")
    outcome = tasks.ask_again(task_id, actor=_agent_actor(), note=("Asked the owner again: " + reason[:500]) if reason.strip() else "")
    if outcome == "not_found":
        return _err(f"Task {task_id} not found")
    if outcome != "asked":
        why = ASK_AGAIN_WHY[outcome]
        return _err(why % task.get("status") if "%s" in why else why)
    return _ok({
        "task_id": task_id,
        "task_status": "proposed",
        "note": ("Back to waiting for the owner. The old approval no longer counts. The owner approves with "
                 f"/task-approve {task_id} or on the dashboard; a yes in chat doesn't. After that, assign it again."),
    }, ignored=_ignored("ceo_task_ask_again", args))


@_never_raises
def ceo_task_block(args, **kwargs):
    """v0.8.0: say plainly that running work is stuck, and why, so it shows
    in the owner's brief instead of looking busy."""
    args, bad = _prep(args)
    if bad:
        return bad
    tasks = _tasks_mod()
    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    reason, e = _text(args, "reason")
    if e:
        return _err("Need reason: what it is waiting for, in plain words.")
    task = tasks.get_task(task_id)
    if _not_visible(tasks, task, _seat_scope(tasks)):
        return _err(f"Task {task_id} not found")
    if task.get("status") != "running":
        return _err(f"Task is '{task.get('status')}', not 'running'. Only running work can be blocked.")
    if not tasks.update_task_status(task_id, "blocked", actor=_agent_actor(), note=reason[:500]):
        return _err("The task moved just now. Check its status and try again.")
    return _ok({
        "task_id": task_id,
        "task_status": "blocked",
        "reason": tasks._redact(reason[:500]),
        "note": "Blocked. It shows in the owner's daily brief. ceo_task_start picks it up again once it's cleared.",
    }, ignored=_ignored("ceo_task_block", args))


@_never_raises
def ceo_task_status(args, **kwargs):
    """Get task status, history, and result."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    
    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    
    task = tasks.get_task(task_id)
    if not task or _not_visible(tasks, task, _seat_scope(tasks)):
        return _err(f"Task {task_id} not found")
    
    history = tasks.get_task_history(task_id)
    dependencies = tasks.get_task_dependencies(task_id)
    dependents = tasks.get_dependent_tasks(task_id)
    
    payload = dict(task)
    # The envelope's "status" is the call outcome ("success"); the task's
    # lifecycle state rides under "task_status" so _status_of/verify read
    # the envelope, not the domain value.
    payload["task_status"] = payload.pop("status")
    payload["task_id"] = task["id"]
    payload["history"] = history
    payload["dependencies"] = dependencies
    payload["dependents"] = dependents
    payload["dependencies_met"] = tasks.are_dependencies_met(task_id)
    
    return _ok(payload, ignored=_ignored("ceo_task_status", args))


@_never_raises
def ceo_task_list(args, **kwargs):
    """List tasks by seat, status, run, or filter."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    
    # Validate filters with the same _text checks the other handlers use:
    # non-text run_id/seat/status must be an error envelope, never a
    # sqlite binding error.
    run_id, e = _text(args, "run_id", required=False)
    if e:
        return e
    seat, e = _text(args, "seat", required=False)
    if e:
        return e
    status, e = _text(args, "status", required=False)
    if e:
        return e
    limit = args.get("limit", 50)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        return _err("limit must be a non-negative integer.")
    
    # v0.7.0: "myFinance", "finance" or "the ops team" filter like the seat id.
    if seat:
        seat = _orch().normalize_seat(seat) or seat
    scope = _seat_scope(tasks)
    # Every filter given counts. (Before v0.8.0 a run_id made seat, and then
    # status too, do nothing.) A run lists in the order it was built; anything
    # else is newest first. No filter means the whole board, newest first.
    picked = {"status": status or None, "seat": seat or None, "run_id": run_id or None, "seats": scope}
    total = tasks.count_tasks(**picked)
    task_list = tasks.list_tasks(limit=max(limit, total) if run_id else limit, **picked)
    if run_id:
        task_list = task_list[::-1][:limit]
    
    # Simplify for list view
    summaries = []
    for t in task_list:
        summaries.append({
            "task_id": t.get("id"),
            "run_id": t.get("run_id"),
            "seat": t.get("seat"),
            "title": t.get("title"),
            "status": t.get("status"),
            "owner": t.get("owner"),
            "due_date": t.get("due_date"),
            "approval_required": t.get("approval_required"),
            "retry_count": t.get("retry_count"),
        })
    
    return _ok({
        "tasks": summaries,
        "count": len(summaries),
        "total": total,
        "filters": {"run_id": run_id, "seat": seat, "status": status, "limit": limit}
    }, ignored=_ignored("ceo_task_list", args))


@_never_raises
def ceo_task_complete(args, **kwargs):
    """Mark a running task completed. Completed is NOT verified."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks

    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    completed_by, e = _text(args, "completed_by", required=False)
    if e:
        return e

    task = tasks.get_task(task_id)
    if not task or _not_visible(tasks, task, _seat_scope(tasks)):
        return _err(f"Task {task_id} not found")

    # The legal-transition table allows completed only from running: a
    # proposed/approved/assigned task has not started, blocked/failed goes
    # back through running, and terminal states never move again.
    status = task.get("status")
    if status != "running":
        if status in ("completed", "verified", "rejected"):
            return _err(f"Task is already '{status}'. A {status} task cannot be completed again.")
        hint = " Start it with ceo_task_start first." if status in ("assigned", "blocked", "failed") else ""
        return _err(f"Task is '{status}', not 'running'. Only a running task can be marked complete.{hint}")

    ok = tasks.complete_task(task_id, actor=_agent_actor(completed_by), note="Marked complete from chat")
    if not ok:
        return _err("Failed to complete task (it may have moved already)")

    return _ok({
        "task_id": task_id,
        "task_status": "completed",
        "completed_by": completed_by or None,
        "recorded_actor": _agent_actor(completed_by),
        "note": "Task completed — completed, not verified. Verification is a separate step (completed -> verified).",
    }, ignored=_ignored("ceo_task_complete", args))


@_never_raises
def ceo_task_assign(args, **kwargs):
    """Assign a task to an owner/profile and optionally a model route.

    Duplicate protection: re-assigning the same owner is an idempotent
    no-op (nothing changes, no duplicate work); assigning a different
    owner while the task is already assigned is a conflict, not an
    overwrite. Assign stays staging only, never a security boundary.
    """
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks

    task_id, e = _text(args, "task_id")
    if e:
        return _err("Need task_id")
    owner, e = _text(args, "owner")
    if e:
        return _err("Need owner")
    bad = _optional_str_fields(args, ("model_route",))
    if bad:
        return bad
    model_route = args.get("model_route")
    if _not_visible(tasks, tasks.get_task(task_id), _seat_scope(tasks)):
        return _err(f"Task {task_id} not found")

    try:
        outcome, task = tasks.try_assign_task(task_id, owner, model_route, actor=_agent_actor(owner))
    except Exception as exc:
        return _err(f"Task registry unavailable ({type(exc).__name__}). Nothing was assigned.")
    if outcome == "not_found":
        return _err(f"Task {task_id} not found")
    if outcome == "refused":
        return _err(f"Task is in '{task.get('status')}' state. Can only assign approved/proposed tasks.")
    if outcome == "awaiting_approval":
        return _err("Type 1 task is waiting for owner approval; it cannot be assigned until the owner approves it.")
    if outcome == "conflict":
        return _err(
            f"Task is already assigned to '{task.get('owner')}'. "
            f"Assigning it to '{owner}' would overwrite the owner — refused. "
            "The task keeps its current owner.")
    if outcome == "already_assigned":
        return _ok({
            "task_id": task_id,
            "owner": owner,
            "model_route": task.get("model_route"),
            "task_status": "assigned",
            "note": f"Already assigned to '{owner}' — nothing changed.",
        }, ignored=_ignored("ceo_task_assign", args))

    return _ok({
        "task_id": task_id,
        "owner": owner,
        "model_route": model_route,
        "task_status": "assigned",
        "note": "Task assigned. Ready for execution."
    }, ignored=_ignored("ceo_task_assign", args))


@_never_raises
def ceo_run_create(args, **kwargs):
    """Create an orchestration run for a goal."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    
    goal, e = _text(args, "goal")
    if e:
        return _err("Need goal")
    head_seat = args.get("head_seat", "CEO")
    model_key = args.get("model_key") or "free_default"
    if not isinstance(model_key, str):
        return _err("model_key must be text.")
    
    # Validate head_seat
    orch = _orch()
    canonical_seat = orch.normalize_seat(head_seat)
    if canonical_seat is None:
        return _err(f"Unknown head_seat. Valid: {', '.join(orch.SEATS)}")
    
    run_id = tasks.create_task_run(goal, canonical_seat, model_key)
    
    return _ok({
        "run_id": run_id,
        "goal": goal,
        "head_seat": canonical_seat,
        "model_key": model_key,
        "run_status": "planned",
        "note": "Run created. Use ceo_orchestrate or ceo_task_create to add tasks."
    }, ignored=_ignored("ceo_run_create", args))


@_never_raises
def ceo_run_status(args, **kwargs):
    """Get orchestration run status, progress, and all associated tasks."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    
    run_id, e = _text(args, "run_id")
    if e:
        return _err("Need run_id")
    
    run = tasks.get_task_run(run_id)
    if not run:
        return _err(f"Run {run_id} not found")
    
    # Read the run's cards back from Hermes first, so a card that finished,
    # stopped or was archived while nobody was listening shows as it is.
    try:
        board = _kanban().sync_run(run_id)
    except Exception:
        board = None
    run_tasks = tasks.get_tasks_by_run(run_id)
    scope = _seat_scope(tasks)
    if scope is not None:
        run_tasks = [t for t in run_tasks if tasks.seat_visible(t, scope)]
        if not run_tasks and run.get("head_seat") not in scope:
            return _err(f"Run {run_id} not found")
    
    draft = tasks.goal_draft(run) if run.get("status") == tasks.GOAL_DRAFT else None
    # Count by status
    status_counts = {}
    for t in run_tasks:
        s = t.get("status", "unknown")
        status_counts[s] = status_counts.get(s, 0) + 1
    
    # Where the run stands comes from its tasks, not from the word it was opened with.
    total = len(run_tasks)
    completed = status_counts.get("completed", 0) + status_counts.get("verified", 0)
    progress = tasks.run_progress(run, [t.get("status") for t in run_tasks])
    
    extra = {}
    if board and board["unreadable"]:
        extra["board_note"] = ("Hermes couldn't show %d of this run's cards, so their tasks may be out of date."
                               % len(board["unreadable"]))
    if draft is not None:
        extra = {"draft_items": _render_goal_items(draft["items"]),
                 "note": "This goal is a draft waiting for the owner: /goal-confirm %s. No task exists yet." % run_id}
    return _ok({
        **extra,
        "run_id": run_id,
        "goal": run.get("goal"),
        "head_seat": run.get("head_seat"),
        "model_key": run.get("model_key"),
        "run_status": progress["status"],
        "percent_done": progress["percent"],
        "created_at": run.get("created_at"),
        "updated_at": max([run.get("updated_at") or ""] + [t.get("updated_at") or "" for t in run_tasks]),
        "completed_at": (tasks.run_finished_at(run_tasks) if progress["status"] == "completed"
                         else None) or run.get("completed_at"),
        "task_count": total,
        "completed_count": completed,
        "status_counts": status_counts,
        "tasks": [
            {
                "task_id": t.get("id"),
                "seat": t.get("seat"),
                "title": t.get("title"),
                "status": t.get("status"),
                "owner": t.get("owner"),
                "due_date": t.get("due_date"),
                "waits_for": [p["id"] for p in tasks.open_prerequisites(t["id"]) if tasks.seat_visible(p, scope)],
            }
            for t in run_tasks
        ]
    }, ignored=_ignored("ceo_run_status", args))


def _render_goal_items(items):
    try:
        from . import kanban_bridge
    except ImportError:
        import kanban_bridge
    out = []
    for it in items:
        who = kanban_bridge.assignee_for(it.get("seat"))
        out.append({
            "item": it.get("n"),
            "seat": it.get("seat"),
            "title": it.get("title"),
            "description": it.get("description") or None,
            "due_date": it.get("due_date"),
            "depends_on": it.get("depends_on") or [],
            "runs_as": who["profile"],
            "runs_as_fallback": who["fallback"],
            "type": "Type 1 (waits for the owner's approval)" if it.get("approval_required") else "Type 2",
        })
    return out


@_never_raises
def ceo_goal_draft(args, **kwargs):
    """v0.7 phase 2: draft a goal's breakdown into seat tasks. Writes a
    draft run only; the owner confirms it (/goal-confirm or the dashboard)
    before any task exists. The model can draft, never confirm."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks
    except ImportError:
        import tasks
    goal, e = _text(args, "goal")
    if e:
        return e
    items = args.get("items")
    if not isinstance(items, list) or not items:
        return _err("Need items: a list of seat tasks (seat, title, and optional description, due_date, depends_on).")
    if len(items) > tasks.GOAL_MAX_ITEMS:
        return _err("Too many items (%d). A goal draft holds at most %d; split the goal." % (len(items), tasks.GOAL_MAX_ITEMS))
    orch = _orch()
    head = orch.HEAD_SEAT
    scope = _seat_scope(tasks)
    if scope is not None and head not in scope:
        return _err("Only the head seat (%s) drafts goals." % head)
    clean = []
    for n, it in enumerate(items, start=1):
        where = "item %d" % n
        if not isinstance(it, dict):
            return _err("%s must be an object." % where)
        seat_raw, e = _text(it, "seat")
        if e:
            return _err("%s: need seat" % where)
        seat = orch.normalize_seat(seat_raw)
        if seat is None:
            return _err("%s: unknown seat. Valid: %s" % (where, ", ".join(orch.SEATS)))
        title, e = _text(it, "title")
        if e:
            return _err("%s: need title" % where)
        description = it.get("description") or ""
        if not isinstance(description, str):
            return _err("%s: description must be text." % where)
        due_date = it.get("due_date")
        if due_date:
            ok, note = orch._check_due_date(due_date)
            if not ok:
                return _err("%s: %s" % (where, note))
        deps = it.get("depends_on") or []
        if not isinstance(deps, list) or any(isinstance(d, bool) or not isinstance(d, int) for d in deps):
            return _err("%s: depends_on must be a list of item numbers." % where)
        if any(d < 1 or d >= n for d in deps):
            return _err("%s: depends_on may only name earlier items (1 to %d)." % (where, n - 1) if n > 1
                        else "%s: the first item cannot depend on anything." % where)
        risk_flags = it.get("risk_flags") or []
        if not isinstance(risk_flags, list):
            return _err("%s: risk_flags must be a list." % where)
        # The model may ask for approval, never waive it.
        approval = bool(it.get("approval_required", False)) or bool(
            orch.infer_risk({"task": title, "notes": description})) or bool(risk_flags)
        clean.append({"seat": seat, "title": title, "description": description.strip(),
                      "due_date": due_date or None, "depends_on": deps,
                      "approval_required": approval, "risk_flags": [str(f) for f in risk_flags]})
    try:
        run_id = tasks.create_goal_draft(goal, head, clean)
        run = tasks.get_task_run(run_id)
    except Exception as exc:
        return _err(f"Task registry unavailable ({type(exc).__name__}). Nothing was drafted.")
    plan = tasks.goal_draft(run) or {"items": []}
    type1 = sum(1 for it in plan["items"] if it.get("approval_required"))
    return _ok({
        "run_id": run_id,
        "goal": run.get("goal"),
        "head_seat": head,
        "run_status": "draft",
        "items": _render_goal_items(plan["items"]),
        "type1_count": type1,
        "note": ("Draft saved; no task exists yet. Show the owner this breakdown and ask them to confirm it by typing "
                 "/goal-confirm %s (or with Confirm in the dashboard's Approvals tab), which shows them each agent's full "
                 "instructions first. You cannot confirm it. Confirming assigns the work; it approves no tool call. "
                 "Once confirmed, Type 2 tasks are assigned to their seats and /ceo-board can put the run on Hermes Kanban; "
                 "Type 1 tasks wait for the owner's approval first. To change the breakdown, draft it again." % run_id),
    }, ignored=_ignored("ceo_goal_draft", args))


@_never_raises
def ceo_board_plan(args, **kwargs):
    """v0.7: preview a run's Hermes Kanban cards, in full. Changes nothing."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks, kanban_bridge
    except ImportError:
        import tasks
        import kanban_bridge
    run_id, e = _text(args, "run_id")
    if e:
        return _err("Need run_id")
    board = args.get("board")
    if board is not None and (not isinstance(board, str) or not board.strip()):
        return _err("board must be a board name")
    plan = kanban_bridge.board_plan(run_id, board=(board or "").strip() or None, scope=_seat_scope(tasks))
    if plan.get("status") == "error":
        return _err(plan.get("error") or "Could not plan the board")
    plan.pop("status", None)
    return _ok(plan, ignored=_ignored("ceo_board_plan", args))


@_never_raises
def ceo_board_start(args, **kwargs):
    """v0.7: put a run's assigned, owner-confirmed work on Hermes Kanban,
    using Hermes' own kanban_create. Again = only what's still missing."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import tasks, kanban_bridge
    except ImportError:
        import tasks
        import kanban_bridge
    run_id, e = _text(args, "run_id")
    if e:
        return _err("Need run_id")
    board = args.get("board")
    if board is not None and (not isinstance(board, str) or not board.strip()):
        return _err("board must be a board name")
    out = kanban_bridge.start_on_board(run_id, board=(board or "").strip() or None, scope=_seat_scope(tasks))
    if out.get("status") == "error":
        return _err(out.get("error") or "Could not put the run on the board")
    out.pop("status", None)
    return _ok(out, ignored=_ignored("ceo_board_start", args))


@_never_raises
def ceo_business_review(args, **kwargs):
    """v0.8.0: how the work is going over a period, from the registry only."""
    args, bad = _prep(args)
    if bad:
        return bad
    try:
        from . import business_review
    except ImportError:
        import business_review
    days = args.get("days", 30)
    tasks = _tasks_mod()
    _kanban().refresh()
    try:
        r = business_review.review(days, seats=_seat_scope(tasks))
    except ValueError as exc:
        return _err("%s." % exc)
    return _ok({
        "review_text": business_review.render(r),
        "review": r,
        "note": ("Lead with review_text. Every number is counted from the board; don't add any it doesn't give. "
                 "It has no sales or cash. If the owner wants money in it, they type /ceo-review month and the path of "
                 "their spreadsheet; you can't pass a file, and don't open one for this yourself. "
                 "Offer one next step for the first finding, and leave approvals and decisions to the owner."),
    }, ignored=_ignored("ceo_business_review", args))

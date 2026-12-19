"""Tool schemas — what the LLM sees. CEO Pack, generic template.

No business data is shipped in this plugin. The user supplies their
business name, owner name, and tasks at runtime.
"""

CEO_BRIEF = {
    "name": "ceo_brief",
    "description": (
        "Create a one-page CEO brief for a goal: the decision needed, "
        "the owner for each workstream, and what needs owner approval. "
        "Use this at the start of a business task, not for a single factual question."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "The goal in one sentence — derive it from the user's question when they did not state one exactly."},
            "business_name": {"type": "string", "description": "Business name supplied by the user, if known."},
        },
        "required": ["goal"],
    },
}

CEO_ASSIGN = {
    "name": "ceo_assign",
    "description": (
        "Assign a task to exactly one seat: CEO, CFO, COO (Hermes), CTO, "
        "CMO, CLO, Chief of Staff, or CRO. Every assignment needs one owner "
        "and one due date. Use this to delegate, not to do the work itself."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task": {"type": "string"},
            "seat": {
                "type": "string",
                "description": "One of: CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO.",
            },
            "due_date": {"type": "string", "description": "Due date, e.g. 2026-11-15."},
        },
        "required": ["task", "seat", "due_date"],
    },
}

CEO_DECISION_LOG = {
    "name": "ceo_decision_log",
    "description": "Write up a decision entry for this conversation: the options, the chosen option, the reason, and whether it needs owner approval. It returns the entry and saves nothing; to track the decision on the board, use ceo_task_create. External, priced, or shipped items always need approval.",
    "parameters": {
        "type": "object",
        "properties": {
            "decision": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "chosen": {"type": "string"},
            "reason": {"type": "string"},
            "needs_approval": {"type": "boolean"},
        },
        "required": ["decision", "chosen"],
    },
}

CEO_ROUTE = {
    "name": "ceo_route",
    "description": (
        "Route a task to the right seat by domain, following the task-router "
        "rules in docs/TASK_ROUTER.md. Returns the seat, why, and whether "
        "the owner must approve before execution."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task": {"type": "string"},
            "domain": {
                "type": "string",
                "description": "e.g. finance, operations, technology, marketing, legal, people, strategy.",
            },
        },
        "required": ["task"],
    },
}

Q4_CLOSEOUT_CHECKLIST = {
    "name": "q4_closeout_checklist",
    "description": (
        "Return a generic year-end closeout checklist: taxes, annual filings, "
        "entity cleanup, and annual reporting. This is a checklist only, not "
        "tax or legal advice. Confirm items with a qualified professional."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "year": {"type": "integer", "description": "The tax/reporting year, e.g. 2026."},
            "entity_type": {"type": "string", "description": "Optional, e.g. LLC, corporation, sole proprietorship."},
        },
        "required": ["year"],
    },
}

CEO_ORCHESTRATE = {
    "name": "ceo_orchestrate",
    "description": (
        "Build an ordered orchestration plan for a goal: brief, route, "
        "assign, tool calls, decision log, and verification. Use this when "
        "a task needs more than one seat or more than one tool call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "model_key": {
                "type": "string",
                "description": "Optional model choice key: free_default, free_worker, free_worker_2, paid_value, paid_flagship.",
            },
        },
        "required": ["goal"],
    },
}

CEO_CHOOSE_MODEL = {
    "name": "ceo_choose_model",
    "description": (
        "Choose a model by job and budget: CEO orchestration, worker, or "
        "high-stakes. Returns the recommended model, fallbacks, and limits. "
        "Free default is Nemotron 3 Ultra free; paid flagship is an override only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_type": {"type": "string", "description": "ceo, worker, or high_stakes."},
            "budget": {"type": "string", "description": "free, paid_value, or paid_flagship."},
            "provider": {"type": "string", "description": "openrouter, zen, nous, or auto."},
        },
        "required": [],
    },
}

CEO_TOOL_CALL = {
    "name": "ceo_tool_call",
    "description": (
        "Validate a tool-call envelope before dispatch: exact tool name, "
        "JSON arguments, no credential keys or values (nested included), "
        "required fields, and an approval flag. This validates the call; "
        "it does not execute an external tool by itself."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string"},
            "arguments": {"type": "object"},
            "seat": {"type": "string"},
            "risk": {
                "type": "object",
                "description": "Optional Type 1 flags for this call: external, priced, irreversible, legal_or_financial, security, people, regulatory, reputation, outside_authority.",
            },
        },
        "required": ["tool_name", "arguments"],
    },
}

CEO_VERIFY = {
    "name": "ceo_verify",
    "description": (
        "Verify a tool result before reporting the step as done: read its "
        "status (success, error, blocked, needs_approval, unknown), check "
        "expected fields, and return the next action (verify, retry once, "
        "stop and wait for the owner, or escalate). Unknown is never success, "
        "and a validated envelope is not a completed call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string"},
            "result": {
                "type": ["object", "string"],
                "description": "The tool's returned dict, or its JSON string.",
            },
            "expect": {"type": "array", "items": {"type": "string"}, "description": "Field names that must be present for the step to count as complete."},
            "retries_used": {"type": "integer", "description": "How many retries have already been used (max 1)."},
        },
        "required": ["tool_name", "result"],
    },
}

CEO_CLOSEOUT_CHECKLIST = {
    "name": "ceo_closeout_checklist",
    "description": (
        "Return a closeout checklist for a quarter (Q1, Q2, Q3, Q4) or monthly, "
        "for bookkeeping and accounting: books, tax items, filings, entity "
        "cleanup, and reporting. Checklist only, not tax or legal advice."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "quarter": {"type": "string", "description": "Q1, Q2, Q3, Q4, or monthly. Default Q4."},
            "year": {"type": "integer", "description": "The tax/reporting year, e.g. 2026."},
            "entity_type": {"type": "string", "description": "Optional, e.g. LLC, corporation, sole proprietorship."},
        },
        "required": ["year"],
    },
}

CEO_DAILY_CHECK = {
    "name": "ceo_daily_check",
    "description": (
        "Daily check or end-of-day check. Reads this account's task board and "
        "returns what shipped today, what is stuck, what awaits owner approval "
        "and what is due soon, plus the checklist (what earned, decisions, "
        "tomorrow's top 3). A report, not an action."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "period": {"type": "string", "description": "daily or eod. Default daily."},
            "date": {"type": "string", "description": "Optional ISO date YYYY-MM-DD."},
        },
        "required": ["period"],
    },
}

CEO_PERFORMANCE_CHECK = {
    "name": "ceo_performance_check",
    "description": (
        "Employee performance check: goals, wins, gaps, next steps. Template "
        "only — the plugin holds no employee data. People decisions are "
        "Type 1 and need owner approval."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "subject": {"type": "string", "description": "The person or seat being reviewed."},
            "period": {"type": "string", "description": "Optional period, e.g. quarter. Default quarter."},
            "metrics": {"type": "array", "items": {"type": "string"}, "description": "Optional metrics supplied by the owner."},
        },
        "required": ["subject"],
    },
}

CEO_STATUS_CHECK = {
    "name": "ceo_status_check",
    "description": "Check the status of a result from another CEO Pack tool, such as a brief, assignment, decision entry, plan, or run, and say what to do next. It reads only the item you pass (and tool_name to verify it) and changes nothing; for a task on the board, use ceo_task_status. Without an item the status is unknown.",
    "parameters": {
        "type": "object",
        "properties": {
            "item_type": {"type": "string", "description": "brief, assignment, task, log, plan, or run."},
            "reference": {"type": "string", "description": "Optional run_id or description of the item."},
            "tool_name": {"type": "string", "description": "Optional tool that produced the result, to verify it."},
            "result": {"type": ["object", "string"], "description": "The item's result to check."},
        },
        "required": ["item_type"],
    },
}

CEO_ROSTER = {
    "name": "ceo_roster",
    "description": (
        "C-Suite roster view: seat, display name, bound profile, capabilities "
        "and gaps for every seat. The data for the install flow and the "
        "pinned CEO Dashboard."
    ),
    "parameters": {"type": "object", "properties": {}, "required": []},
}

# --- v0.5.0: Task persistence schemas ---

CEO_TASK_CREATE = {
    "name": "ceo_task_create",
    "description": "Add a task to the owner's CEO Pack board, saved to their account, with a title, an owner seat, and an optional due date. Returns a task_id. A new task starts as 'proposed'. A Type 1 task (external, priced, legal, financial, or irreversible) waits for the owner's approval before it can start.",
    "parameters": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Optional. Orchestration run ID to group this task under. Leave it out and a run is opened for the task."},
            "seat": {"type": "string", "description": "Canonical seat: CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO."},
            "title": {"type": "string", "description": "Human-readable task title."},
            "description": {"type": "string", "description": "Detailed description of the task."},
            "due_date": {"type": "string", "description": "Due date ISO format YYYY-MM-DD."},
            "task_key": {"type": "string", "description": "Optional idempotency key from caller."},
            "owner": {"type": "string", "description": "Profile name or Hermes profile id bound to the seat."},
            "model_route": {"type": "string", "description": "Model map option name or profile_routes profile name."},
            "approval_required": {"type": "boolean", "description": "Type 1 gate — requires owner approval before execution."},
            "risk_flags": {"type": "array", "items": {"type": "string"}, "description": "Risk flags: external, priced, irreversible, legal_or_financial, security, people, regulatory, reputation, outside_authority."},
            "parent_task_id": {"type": "string", "description": "Optional parent task ID for subtasks."},
            "metadata": {"type": "object", "description": "Extensible metadata."},
            "tool_name": {"type": "string", "description": "Optional exact host tool this task will execute (Type 1 gate, Stage 1). Stored as the tool name only."},
            "arguments": {"type": "object", "description": "Optional exact arguments for tool_name (Type 1 gate, Stage 1). Stored as a SHA-256 hash only — raw values are never stored. Approving the task mints a one-time ticket for this exact action."},
        },
        "required": ["seat", "title"],
    },
}

CEO_TASK_STATUS = {
    "name": "ceo_task_status",
    "description": (
        "Get task status, history, and result. Returns the full task record "
        "including status transitions, retries, and execution history."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID from ceo_task_create."},
        },
        "required": ["task_id"],
    },
}

CEO_TASK_LIST = {
    "name": "ceo_task_list",
    "description": (
        "List tasks on the board, newest first. Every filter is optional: with "
        "none, returns the whole board up to limit. Returns task summaries."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Filter by orchestration run ID."},
            "seat": {"type": "string", "description": "Filter by seat (CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO)."},
            "status": {"type": "string", "description": "Filter by status: proposed, approved, assigned, running, blocked, completed, verified, failed, rejected."},
            "limit": {"type": "integer", "description": "Max tasks to return (default 50)."},
        },
        "required": [],
    },
}

CEO_TASK_ASSIGN = {
    "name": "ceo_task_assign",
    "description": (
        "Assign a task to an owner/profile and optionally a model route. "
        "Moves task from 'approved' to 'assigned'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID."},
            "owner": {"type": "string", "description": "Profile name or Hermes profile id."},
            "model_route": {"type": "string", "description": "Optional model route or profile name for delegation."},
        },
        "required": ["task_id", "owner"],
    },
}

CEO_TASK_COMPLETE = {
    "name": "ceo_task_complete",
    "description": "Mark a task on the owner's CEO Pack board as completed once its work is done. It saves the new status and a history entry to the owner's account. Only a task that is running can be completed; start it first with ceo_task_start. A completed, verified, or rejected task cannot change again. Completed is not the same as verified: check the result with ceo_task_verify.",
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID."},
            "completed_by": {"type": "string", "description": "Who marked it complete (owner by default)."},
        },
        "required": ["task_id"],
    },
}

# --- v1.2.0: task lifecycle tools (hosted server) ---

CEO_TASK_START = {
    "name": "ceo_task_start",
    "description": (
        "Start work on a task: assigned (or blocked/failed) -> running. "
        "Lifecycle: ceo_task_create -> ceo_task_assign -> ceo_task_start -> "
        "ceo_task_complete -> ceo_task_verify. A Type 1 task cannot start "
        "until the owner has approved it; the model cannot approve."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID."},
            "started_by": {"type": "string", "description": "Who started it (owner by default)."},
        },
        "required": ["task_id"],
    },
}

CEO_TASK_VERIFY = {
    "name": "ceo_task_verify",
    "description": (
        "Verify a completed task: completed -> verified. Give the evidence: "
        "what was checked, against which acceptance criteria. Verifying "
        "records the check; it approves no external action."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID."},
            "evidence": {"type": "string", "description": "What was checked and how it met the acceptance criteria."},
            "verified_by": {"type": "string", "description": "Who verified it (owner by default)."},
        },
        "required": ["task_id", "evidence"],
    },
}

CEO_TASK_DELETE = {
    "name": "ceo_task_delete",
    "description": (
        "Delete a task from the owner's own board, with its history. Cannot "
        "be undone: ask the owner first, then pass confirm: true. Refuses a "
        "running task or one with subtasks. Revokes any live approval ticket."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Task UUID."},
            "confirm": {"type": "boolean", "description": "Must be true: the owner asked for this task to be deleted."},
        },
        "required": ["task_id", "confirm"],
    },
}

CEO_RUN_CREATE = {
    "name": "ceo_run_create",
    "description": (
        "Create an orchestration run for a goal. Returns run_id. "
        "This is the parent container for all tasks in an orchestration flow."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "The orchestration goal."},
            "head_seat": {"type": "string", "description": "Seat that owns the run (default CEO)."},
            "model_key": {"type": "string", "description": "Model choice key: free_default, free_worker, free_worker_2, paid_value, paid_flagship."},
        },
        "required": ["goal"],
    },
}

CEO_RUN_STATUS = {
    "name": "ceo_run_status",
    "description": (
        "Get orchestration run status, progress, and all associated tasks. "
        "Shows run status, task counts by status, and task summaries."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Run UUID from ceo_run_create or ceo_orchestrate."},
        },
        "required": ["run_id"],
    },
}
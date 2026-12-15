"""Hosted CEO Pack app: real seats, real playbooks, seat memory, saved decisions.

Only the hosted MCP server (mcp_server.py) uses this module. The Hermes
plugin does not import it.

- Seat sheets come from openai/skills/ceo-route-assign/seats/*.md and the
  playbooks from openai/skills/*/SKILL.md: the same text the ChatGPT and
  Claude plugins ship, so every surface works from one method.
- Seat notes and decisions are stored per account (Postgres row-level
  security on the hosted server; SQLite in local tests).
"""

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    from . import tasks
except ImportError:
    import tasks

ROOT = Path(__file__).resolve().parent
SKILLS_DIR = ROOT / "openai" / "skills"
SEATS_DIR = SKILLS_DIR / "ceo-route-assign" / "seats"

NOTE_MAX = 600          # characters per seat note
NOTES_SHOWN = 25        # newest notes returned with a seat
NOTES_PER_SEAT = 200    # hard cap per seat per account

SEAT_TITLES = {
    "ceo": "CEO", "cfo": "CFO", "coo": "COO", "cto": "CTO", "cmo": "CMO",
    "clo": "CLO", "cro": "CRO", "chief-of-staff": "Chief of Staff",
}
_SEAT_ALIASES = {
    "chief of staff": "chief-of-staff", "chief_of_staff": "chief-of-staff", "cos": "chief-of-staff",
    "staff": "chief-of-staff", "people": "chief-of-staff", "money": "cfo", "finance": "cfo",
    "operations": "coo", "ops": "coo", "tech": "cto", "technology": "cto", "marketing": "cmo",
    "legal": "clo", "revenue": "cro", "sales": "cro",
}

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS seat_notes (
  id TEXT PRIMARY KEY, seat TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_seat_notes_seat ON seat_notes(seat);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, decision TEXT NOT NULL, options TEXT, chosen TEXT NOT NULL, reason TEXT,
  needs_approval INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, inferred_risk TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_decisions_created ON decisions(created_at);
"""

SERVER_INSTRUCTIONS = """CEO Pack is the owner's AI C-suite: CEO, CFO, COO, CTO, CMO, CLO, CRO and Chief of Staff, with a task board and decision log saved to the owner's account.

How to work:
- Before doing work as a seat, call ceo_seat for that seat. Work in that seat's lane and voice, use what its notes say about this business, and stay inside its scope.
- For a whole workflow (plan a goal, route and assign, approvals, verify, daily check, year-end closeout), call ceo_playbook and follow it. Start with ceo_playbook name=get-started when the owner is new.
- When the owner tells a seat something worth keeping (a preference, a fact about the business, a standing rule), save it with ceo_seat_note. Never save passwords, card or bank numbers, or ID numbers.
- Record decisions with ceo_decision_log; they are saved. Use ceo_decision_history to recall them.
- Track work on the board with ceo_run_create, ceo_task_create, ceo_task_list and ceo_task_status.

The rule that never changes: nothing external, priced, shipped, legal, financial or irreversible goes ahead without the owner's explicit OK. Create such work with ceo_task_create (set risk_flags) and give the owner the approval link it returns. The owner opens it and signs in to approve. Never open, fetch or submit an approval link yourself. CEO Pack never sends, publishes, pays, files or signs anything by itself.

Write for the owner in plain words. Don't show code or tool names unless asked."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_schema(db_path: Optional[str] = None) -> None:
    """SQLite only (tests/local). Postgres tables come from pg_schema.sql."""
    if tasks._pg_active(db_path):
        return
    with tasks._connect(db_path) as conn:
        conn.executescript(SCHEMA_SQLITE)


# ---------------------------------------------------------------- content

def _strip_front_matter(text: str) -> tuple:
    meta = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            text = text[end + 4:].lstrip("\n")
    return meta, text


def _load_seats() -> dict:
    out = {}
    for p in sorted(SEATS_DIR.glob("*.md")):
        slug = p.stem
        if slug == "coo-hermes":
            continue
        out[slug] = p.read_text(encoding="utf-8")
    return out


def _load_playbooks() -> dict:
    out = {}
    for p in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        meta, body = _strip_front_matter(p.read_text(encoding="utf-8"))
        name = meta.get("name") or p.parent.name
        out[name] = {"name": name, "description": meta.get("description", ""), "text": body}
    return out


SEATS = _load_seats()
PLAYBOOKS = _load_playbooks()


def seat_slug(value) -> Optional[str]:
    if not isinstance(value, str):
        return None
    v = value.strip().lower().replace("_", "-")
    if v in SEATS:
        return v
    v2 = _SEAT_ALIASES.get(v) or _SEAT_ALIASES.get(v.replace("-", " "))
    return v2 if v2 in SEATS else None


# ---------------------------------------------------------------- tool handlers (args dict -> JSON string)

def _ok(data: dict) -> str:
    data.setdefault("status", "success")
    return json.dumps(data)


def _err(msg: str) -> str:
    return json.dumps({"status": "error", "error": msg})


def _list_notes(conn, seat: str, limit: int = NOTES_SHOWN) -> list:
    rows = conn.execute(
        "SELECT id, note, created_at FROM seat_notes WHERE seat = ? ORDER BY created_at DESC LIMIT ?",
        (seat, limit),
    ).fetchall()
    return [{"id": r["id"], "note": r["note"], "saved_at": r["created_at"]} for r in rows]


def ceo_seat(args: dict, db_path: Optional[str] = None) -> str:
    """A seat's full role sheet plus its saved notes for this account. No seat: the list."""
    args = args or {}
    if not args.get("seat"):
        return _ok({"seats": [{"seat": s, "title": SEAT_TITLES.get(s, s)} for s in SEATS],
                    "note": "Call ceo_seat with one of these seats to load its full role sheet."})
    slug = seat_slug(args.get("seat"))
    if not slug:
        return _err("Unknown seat. Use one of: " + ", ".join(SEATS))
    with tasks._connect(db_path) as conn:
        notes = _list_notes(conn, slug)
    return _ok({
        "seat": slug,
        "title": SEAT_TITLES.get(slug, slug),
        "role_sheet": SEATS[slug],
        "seat_notes": notes,
        "note": ("Work as this seat: follow the role sheet, use the seat notes as what this seat "
                 "knows about the owner's business, and stop for the owner's OK before anything Type 1."),
    })


_SECRET_PATTERNS = [
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),                       # card-like numbers
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),                         # SSN-like
    re.compile(r"(?i)\b(pass(word)?|api[_ -]?key|secret|token)\s*[:=]\s*\S+"),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
]


def ceo_seat_note(args: dict, db_path: Optional[str] = None) -> str:
    """Save a note to a seat's memory for this account, or remove one by id."""
    args = args or {}
    slug = seat_slug(args.get("seat"))
    if not slug:
        return _err("Unknown seat. Use one of: " + ", ".join(SEATS))
    remove_id = args.get("remove_id")
    if remove_id:
        if not isinstance(remove_id, str):
            return _err("remove_id must be text.")
        with tasks._connect(db_path) as conn:
            before = conn.total_changes
            conn.execute("DELETE FROM seat_notes WHERE id = ? AND seat = ?", (remove_id, slug))
            removed = conn.total_changes > before
        return _ok({"seat": slug, "removed": removed}) if removed else _err("No note with that id for this seat.")
    note = args.get("note")
    if not isinstance(note, str) or not note.strip():
        return _err("Need a note (plain text).")
    note = " ".join(note.split())
    if len(note) > NOTE_MAX:
        return _err(f"Keep a note under {NOTE_MAX} characters.")
    if any(p.search(note) for p in _SECRET_PATTERNS):
        return _err("That note looks like it holds a password, key, card or ID number. CEO Pack doesn't store those.")
    nid = str(uuid.uuid4())
    with tasks._connect(db_path, immediate=True) as conn:
        count = conn.execute("SELECT count(*) FROM seat_notes WHERE seat = ?", (slug,)).fetchone()[0]
        if count >= NOTES_PER_SEAT:
            return _err("This seat's memory is full. Remove an old note first.")
        conn.execute("INSERT INTO seat_notes (id, seat, note, created_at) VALUES (?, ?, ?, ?)",
                     (nid, slug, note, _now()))
    return _ok({"seat": slug, "note_id": nid, "saved": note,
                "note": "Saved to this seat's memory for your account. It carries across chats."})


def ceo_playbook(args: dict, db_path: Optional[str] = None) -> str:
    """The full text of a CEO Pack playbook. No name: the list."""
    args = args or {}
    name = args.get("name")
    if not name:
        return _ok({"playbooks": [{"name": p["name"], "description": p["description"]} for p in PLAYBOOKS.values()]})
    if not isinstance(name, str):
        return _err("name must be text.")
    key = name.strip().lower()
    pb = PLAYBOOKS.get(key) or PLAYBOOKS.get("ceo-" + key)
    if not pb:
        return _err("Unknown playbook. Use one of: " + ", ".join(PLAYBOOKS))
    return _ok({"name": pb["name"], "description": pb["description"], "playbook": pb["text"]})


def save_decision(result_json: str, db_path: Optional[str] = None) -> Optional[str]:
    """Persist a successful ceo_decision_log result. Returns the decision id."""
    try:
        data = json.loads(result_json)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("decision") or not data.get("chosen"):
        return None
    did = str(uuid.uuid4())
    with tasks._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO decisions (id, decision, options, chosen, reason, needs_approval, state, inferred_risk, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (did, str(data["decision"])[:2000], json.dumps(data.get("options") or [])[:4000],
             str(data["chosen"])[:2000], (str(data.get("reason")) if data.get("reason") else None),
             1 if data.get("needs_approval") else 0, str(data.get("state") or "recorded"),
             json.dumps(data.get("inferred_risk") or []), _now()),
        )
    return did


def ceo_decision_history(args: dict, db_path: Optional[str] = None) -> str:
    """Saved decisions for this account, newest first."""
    args = args or {}
    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        return _err("limit must be a number.")
    limit = max(1, min(limit, 100))
    q = args.get("search")
    with tasks._connect(db_path) as conn:
        if isinstance(q, str) and q.strip():
            like = "%" + q.strip().lower() + "%"
            rows = conn.execute(
                "SELECT * FROM decisions WHERE lower(decision) LIKE ? OR lower(chosen) LIKE ? OR lower(coalesce(reason, '')) LIKE ?"
                " ORDER BY created_at DESC LIMIT ?", (like, like, like, limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM decisions ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "decision": r["decision"], "options": json.loads(r["options"] or "[]"),
            "chosen": r["chosen"], "reason": r["reason"], "needs_approval": bool(r["needs_approval"]),
            "state": r["state"], "decided_at": r["created_at"],
        })
    return _ok({"decisions": out, "count": len(out)})


# ---------------------------------------------------------------- MCP schemas

SEAT_ENUM = list(SEATS)

TOOL_SCHEMAS = {
    "ceo_seat": {
        "name": "ceo_seat",
        "description": ("Load a C-suite seat's full role sheet (lane, accountabilities, scope, how it works) plus "
                        "what that seat has saved about this owner's business. Call before working as a seat. "
                        "Leave seat empty to list the seats."),
        "parameters": {"type": "object", "properties": {
            "seat": {"type": "string", "enum": SEAT_ENUM, "description": "Seat to load."}},
            "additionalProperties": False},
    },
    "ceo_seat_note": {
        "name": "ceo_seat_note",
        "description": ("Save a short note to a seat's memory for this owner's account (a preference, a fact about "
                        "the business, a standing rule), so the seat remembers it in later chats. Or remove a note "
                        "by id. Never save passwords, keys, card, bank or ID numbers."),
        "parameters": {"type": "object", "properties": {
            "seat": {"type": "string", "enum": SEAT_ENUM},
            "note": {"type": "string", "maxLength": NOTE_MAX, "description": "What the seat should remember."},
            "remove_id": {"type": "string", "description": "Id of a note to remove instead of saving one."}},
            "required": ["seat"], "additionalProperties": False},
    },
    "ceo_playbook": {
        "name": "ceo_playbook",
        "description": ("Load a CEO Pack playbook to follow step by step: get-started, ceo-orchestrate, ceo-brief, "
                        "ceo-route-assign, ceo-approvals, ceo-verify, ceo-decision-log, ceo-daily-check, "
                        "year-end-closeout. Leave name empty to list them."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "enum": list(PLAYBOOKS)}},
            "additionalProperties": False},
    },
    "ceo_decision_history": {
        "name": "ceo_decision_history",
        "description": "List decisions saved in this owner's decision log, newest first. Optional text search.",
        "parameters": {"type": "object", "properties": {
            "search": {"type": "string", "description": "Words to look for in the decision, choice or reason."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
            "additionalProperties": False},
    },
}

HANDLERS = {
    "ceo_seat": ceo_seat,
    "ceo_seat_note": ceo_seat_note,
    "ceo_playbook": ceo_playbook,
    "ceo_decision_history": ceo_decision_history,
}

# Tools that write to the owner's board or memory. Everything else is read-only.
WRITE_TOOLS = {"ceo_run_create", "ceo_task_create", "ceo_task_assign", "ceo_task_complete",
               "ceo_decision_log", "ceo_seat_note"}

# Hermes-only tools the hosted app does not offer: Kanban hand-off needs
# Hermes' kanban_create, and model choice is about Hermes' model routing.
HOSTED_HIDDEN = {"ceo_board_plan", "ceo_choose_model"}

TOOL_TITLES = {
    "ceo_brief": "Write a CEO brief", "ceo_orchestrate": "Plan a goal", "ceo_route": "Route work to a seat",
    "ceo_assign": "Assign to a seat", "ceo_roster": "Show the C-suite", "ceo_decision_log": "Log a decision",
    "ceo_decision_history": "Show past decisions", "ceo_daily_check": "Daily CEO check",
    "ceo_closeout_checklist": "Closeout checklist", "q4_closeout_checklist": "Year-end checklist",
    "ceo_performance_check": "Performance check", "ceo_status_check": "Status check",
    "ceo_verify": "Check a result", "ceo_tool_call": "Check an action before it runs",
    "ceo_run_create": "Start a run", "ceo_run_status": "Run status", "ceo_task_create": "Add a task",
    "ceo_task_assign": "Assign a task", "ceo_task_complete": "Mark a task complete",
    "ceo_task_list": "List tasks", "ceo_task_status": "Task details", "ceo_seat": "Load a seat",
    "ceo_seat_note": "Save to a seat's memory", "ceo_playbook": "Load a playbook",
}

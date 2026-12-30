"""The decision log (v0.8.0): decisions the business made, kept.

``ceo_decision_log`` used to answer "recorded" and keep nothing. Now each
decision is one row in the registry: what was decided, the options, why, and
whether the owner still has to say yes. Rules:

- What was written never changes. The owner's answer is added next to it.
- The model can record and read decisions. Only the owner answers one
  (``/decide`` or the dashboard), and an answer is a record of the choice: it
  approves no task, mints no ticket and lets no tool call through.
- The same words logged twice within a day are one decision, so a retried
  tool call can't write it twice.
- A seat's agent sees only its own seat's decisions, like tasks.
- Text is stored redacted, like every other registry write.

stdlib + sqlite3 only. No network, no model call.
"""

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

try:
    from . import tasks as _tasks
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks

RECORDED, AWAITING, CONFIRMED, DECLINED = "recorded", "awaiting_owner", "confirmed", "declined"
STATE_WORDS = {RECORDED: "recorded", AWAITING: "waiting for your yes or no", CONFIRMED: "you said yes",
               DECLINED: "you said no"}
_SAME_WITHIN = timedelta(hours=24)
_TEXT_MAX = 4000


def _clean(text: Any) -> str:
    return _tasks._redact(str(text or "").strip())[:_TEXT_MAX]


def _row(r) -> dict:
    d = dict(r)
    for field in ("options", "risk_flags"):
        try:
            value = json.loads(d.get(field) or "[]")
        except ValueError:
            value = []
        d[field] = value if isinstance(value, list) else []
    return d


def record(decision: str, chosen: str, *, seat: str, options: Optional[list] = None, reason: str = "",
           needs_owner: bool = True, risk_flags: Optional[list] = None, run_id: Optional[str] = None,
           review_on: Optional[str] = None, recorded_by: str = "agent", db_path: Optional[str] = None) -> tuple:
    """Keep a decision. Returns (row, new). ``new`` is False when the same
    words were logged for this seat within a day: the first row comes back."""
    decision, chosen, reason = _clean(decision), _clean(chosen), _clean(reason)
    opts = json.dumps([_clean(o) for o in options or []], ensure_ascii=False)
    now = datetime.now(timezone.utc)
    with _tasks._connect(db_path, immediate=True) as conn:
        same = conn.execute(
            "SELECT * FROM decisions WHERE seat = ? AND decision = ? AND chosen = ? AND reason = ? AND options = ? "
            "AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
            (seat, decision, chosen, reason, opts, (now - _SAME_WITHIN).isoformat())).fetchone()
        if same:
            return _row(same), False
        did = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO decisions (id, seat, run_id, decision, chosen, options, reason, risk_flags, state, review_on, "
            "recorded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (did, seat, run_id, decision, chosen, opts, reason, json.dumps(list(risk_flags or [])),
             AWAITING if needs_owner else RECORDED, review_on, str(recorded_by)[:80], now.isoformat()))
        return _row(conn.execute("SELECT * FROM decisions WHERE id = ?", (did,)).fetchone()), True


def get(decision_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    """By id, or by the first 8 or more characters of it when only one fits."""
    key = str(decision_id or "").strip().lower()
    with _tasks._connect(db_path) as conn:
        r = conn.execute("SELECT * FROM decisions WHERE id = ?", (key,)).fetchone()
        if r is None and len(key) >= 8 and all(c in "0123456789abcdef-" for c in key):
            hits = conn.execute("SELECT * FROM decisions WHERE id LIKE ? LIMIT 2", (key + "%",)).fetchall()
            r = hits[0] if len(hits) == 1 else None
    return _row(r) if r else None


def find(words: str = "", *, state: Optional[str] = None, seats: Optional[frozenset] = None,
         review_by: Optional[str] = None, since: Optional[str] = None, limit: int = 20,
         db_path: Optional[str] = None) -> list:
    """Decisions, newest first. Every word must appear somewhere in the
    decision, the choice, the reason or the options."""
    where, params = ["1 = 1"], []
    for word in str(words or "").split()[:12]:
        like = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(decision || ' ' || chosen || ' ' || COALESCE(reason, '') || ' ' || options) LIKE ? ESCAPE '\\'")
        params.append(like)
    if state:
        where.append("state = ?")
        params.append(state)
    if review_by:
        where.append("review_on IS NOT NULL AND review_on <= ? AND state != ?")
        params += [review_by, DECLINED]
    if since:
        where.append("created_at >= ?")
        params.append(since)
    seat_sql, seat_params = _tasks._seat_clause(seats, column="seat")
    with _tasks._connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM decisions WHERE %s%s ORDER BY created_at DESC LIMIT ?"
                            % (" AND ".join(where), seat_sql),
                            (*params, *seat_params, max(0, int(limit)))).fetchall()
    return [_row(r) for r in rows]


def answer(decision_id: str, yes: bool, answered_by: str, db_path: Optional[str] = None) -> dict:
    """Owner surfaces only: say yes or no to a decision that waits.
    {"ok", "reason", "decision"}. Records the choice and nothing else."""
    now = datetime.now(timezone.utc).isoformat()
    with _tasks._connect(db_path, immediate=True) as conn:
        r = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        if r is None:
            return {"ok": False, "reason": "not_found", "decision": None}
        if r["state"] != AWAITING:
            return {"ok": False, "reason": "not_waiting", "decision": _row(r)}
        conn.execute("UPDATE decisions SET state = ?, answered_by = ?, answered_at = ? WHERE id = ? AND state = ?",
                     (CONFIRMED if yes else DECLINED, str(answered_by)[:80], now, decision_id, AWAITING))
        return {"ok": True, "reason": None,
                "decision": _row(conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone())}


def public(row: dict) -> dict:
    """What tools and the dashboard show."""
    return {"decision_id": row["id"], "seat": row["seat"], "run_id": row.get("run_id"), "decision": row["decision"],
            "chosen": row["chosen"], "options": row["options"], "reason": row.get("reason") or None,
            "why_owner": row["risk_flags"], "state": row["state"], "review_on": row.get("review_on"),
            "review_due": bool(row.get("review_on") and row["state"] != DECLINED
                               and row["review_on"] <= date.today().isoformat()),
            "created_at": row["created_at"], "answered_at": row.get("answered_at")}


def render(row: dict, full: bool = False) -> str:
    """One decision in plain words."""
    line = "%s: %s (%s, %s)" % (row["decision"], row["chosen"], str(row["created_at"])[:10],
                                STATE_WORDS.get(row["state"], row["state"]))
    if not full:
        return "- %s · %s" % (line, row["id"][:8])
    out = [line]
    if row["options"]:
        out.append("Options looked at: " + "; ".join(row["options"]))
    if row.get("reason"):
        out.append("Why: " + row["reason"])
    if row.get("review_on"):
        out.append("Look at it again on: " + row["review_on"])
    return "\n".join(out)

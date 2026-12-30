"""The business review (v0.8.0): how the work is going, from the CEO board.

A read of the registry over a period (7, 30, 90 days...), compared with the
same length of time before it: what got delivered, how long it took, where the
time went, who carries too much, what is about to be late, and what waits on
the owner. Rules:

- Everything is counted from recorded task history. Nothing is estimated and
  no model is called. ``findings`` are plain rules over those counts, and each
  one names the tasks it rests on.
- A rate or a median from fewer than FEW cases is marked ``few``, so nobody
  reads two tasks as a trend.
- It covers work on the board. Money is added only when the owner hands over
  a spreadsheet for this one review (``add_money``); it is read and not kept.
  Spend is only what Hermes reported for delegated work; unknown stays unknown.
- Writes nothing. A seat's agent sees only its own seat's work.

stdlib + sqlite3 only. No network.
"""

from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Optional

try:
    from . import tasks as _tasks, decision_log as _dl, money as _money
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks
    import decision_log as _dl
    import money as _money

FEW = 5                # fewer cases than this isn't a pattern
MAX_DAYS = 366
LIST_MAX = 10
DUE_SOON_DAYS = 3
STALLED_DAYS = 7

DONE = ("completed", "verified")
OVER = DONE + ("rejected",)
# What the time between two status changes was spent on, in plain words.
STAGES = {
    "owner_yes": "waiting for your approval",
    "to_assign": "waiting to be given to someone",
    "to_start": "waiting to be started",
    "working": "being worked on",
    "blocked": "blocked",
    "failed": "failed, waiting for another try",
    "to_verify": "done, waiting for you to verify",
}
SCOPE_NOTE = "This is the work on the CEO board, not sales or money in the bank."
MONEY_NOTE = "The money comes only from your file, which I read just now and didn't keep. The rest is the work on the CEO board."


def _stage(status: Optional[str], type1: bool) -> Optional[str]:
    if status == "proposed":
        return "owner_yes" if type1 else "to_assign"
    return {"approved": "to_assign", "assigned": "to_start", "running": "working", "blocked": "blocked",
            "failed": "failed", "completed": "to_verify"}.get(status)


def _days(seconds: float) -> float:
    return round(seconds / 86400, 1)


def span(days: float) -> str:
    """A length of time a person would say: 40 minutes, 5 hours, 3 days."""
    hours = days * 24
    if hours < 1:
        n, unit = max(1, round(hours * 60)), "minute"
    elif hours < 36:
        n, unit = round(hours), "hour"
    else:
        n, unit = round(days), "day"
    return "%d %s%s" % (n, unit, "" if n == 1 else "s")


def _s(n: int) -> str:
    return "" if n == 1 else "s"


class _Task:
    """One task and what its history says happened to it."""

    def __init__(self, row: dict, events: list):
        self.row, self.id, self.seat = row, row["id"], row["seat"]
        self.type1 = bool(row.get("approval_required"))
        # Status changes only: a note on a task repeats its status.
        self.moves, last = [], None
        for e in events:
            if e["to_status"] != last:
                last = e["to_status"]
                self.moves.append((_tasks._utc(e["at"]), last))
        if not self.moves:
            self.moves = [(_tasks._utc(row["created_at"]), "proposed")]
        self.created = self.moves[0][0]
        self.done_at = next((at for at, st in self.moves if st in DONE), None)
        try:
            self.due = date.fromisoformat(row["due_date"]) if row.get("due_date") else None
        except ValueError:
            self.due = None

    @property
    def open(self) -> bool:
        return self.row["status"] not in OVER

    @property
    def last_move(self) -> datetime:
        return max(self.moves[-1][0], _tasks._utc(self.row["updated_at"]))

    @property
    def on_time(self) -> Optional[bool]:
        """Done by its due date, on the owner's calendar. None: no due date."""
        if not (self.done_at and self.due):
            return None
        return self.done_at.astimezone().date() <= self.due

    def stages(self, start: datetime, end: datetime):
        """(stage, seconds) for the part of the task's life inside the window."""
        for i, (at, status) in enumerate(self.moves):
            until = self.moves[i + 1][0] if i + 1 < len(self.moves) else end
            seconds = (min(until, end) - max(at, start)).total_seconds()
            stage = _stage(status, self.type1)
            if stage and seconds > 0:
                yield stage, seconds

    def brief(self, **extra) -> dict:
        return dict(_tasks._brief_task(self.row), **extra)


def _load(start: datetime, seats, db_path) -> tuple:
    """Every task open now or touched since *start*, with its history, and
    the order between them. Chats and the gate's own requests are left out:
    neither is planned work."""
    seat_sql, params = _tasks._seat_clause(seats)
    since = start.isoformat()
    pick = ("FROM tasks t WHERE (t.status NOT IN ('completed', 'verified', 'rejected') OR t.updated_at >= ?)"
            " AND COALESCE(t.task_key, '') NOT LIKE 'chat:%'" + seat_sql)
    with _tasks._connect(db_path) as conn:
        conn.execute("BEGIN")   # one picture of the board for all four reads
        rows = [_tasks._parse_task_row(r) for r in conn.execute("SELECT t.* " + pick, (since, *params)).fetchall()]
        events = {}
        for e in conn.execute("SELECT h.task_id, h.to_status, h.at FROM task_history h WHERE h.task_id IN (SELECT t.id "
                              + pick + ") ORDER BY h.at, h.id", (since, *params)).fetchall():
            events.setdefault(e["task_id"], []).append(e)
        before = {}
        for d in conn.execute("SELECT d.task_id, p.id, p.title, p.seat, p.status, p.due_date FROM task_dependencies d "
                              "JOIN tasks p ON p.id = d.depends_on_task_id WHERE d.task_id IN (SELECT t.id " + pick + ")",
                              (since, *params)).fetchall():
            before.setdefault(d["task_id"], []).append(dict(d))
        runs = {r["run_id"]: dict(r) for r in conn.execute(
            "SELECT run_id, goal, head_seat, status, created_at FROM task_runs WHERE run_id IN (SELECT t.run_id "
            + pick + ")", (since, *params)).fetchall()}
        run_tasks = {}
        for r in conn.execute("SELECT t.run_id, t.id, t.title, t.seat, t.status, t.due_date, t.updated_at, t.metadata "
                              "FROM tasks t WHERE t.run_id IN (SELECT t.run_id " + pick + ")" + seat_sql,
                              (since, *params, *params)).fetchall():
            run_tasks.setdefault(r["run_id"], []).append(dict(r))
    found = [_Task(r, events.get(r["id"], [])) for r in rows if not _tasks._from_gate(r)]
    return found, before, runs, run_tasks


def _measure(found: list, start: datetime, end: datetime) -> dict:
    """What was delivered in a window, and how fast."""
    done = [t for t in found if t.done_at and start <= t.done_at < end]
    timed = [t for t in done if t.on_time is not None]
    lengths = [(t.done_at - t.created).total_seconds() for t in done]
    return {
        "delivered": len(done),
        "started": sum(1 for t in found if start <= t.created < end),
        "with_due_date": len(timed),
        "on_time": sum(1 for t in timed if t.on_time),
        "on_time_percent": round(100 * sum(1 for t in timed if t.on_time) / len(timed)) if timed else None,
        "typical_days": _days(median(lengths)) if lengths else None,
        "failures": sum(1 for t in found for at, st in t.moves if st == "failed" and start <= at < end),
        "few": len(done) < FEW,
    }


def _time_spent(found: list, start: datetime, end: datetime) -> list:
    total, tasks = {}, {}
    for t in found:
        for stage, seconds in t.stages(start, end):
            total[stage] = total.get(stage, 0) + seconds
            tasks.setdefault(stage, set()).add(t.id)
    # Finished work the owner hasn't verified isn't holding anything up.
    whole = sum(v for k, v in total.items() if k != "to_verify")
    return [{"stage": k, "words": STAGES[k], "days": _days(v), "tasks": len(tasks[k]),
             "percent": None if k == "to_verify" or not whole else round(100 * v / whole)}
            for k, v in sorted(total.items(), key=lambda kv: -kv[1])]


def _by_seat(found: list, start: datetime, end: datetime, today: date) -> list:
    out = []
    for seat in sorted({t.seat for t in found}):
        mine = [t for t in found if t.seat == seat]
        m = _measure(mine, start, end)
        live = [t for t in mine if t.open]
        blocked = sum(s for t in mine for st, s in t.stages(start, end) if st == "blocked")
        out.append({"seat": seat, "seat_label": _tasks._seat_words(seat), "open": len(live),
                    "late": sum(1 for t in live if t.due and t.due < today),
                    "delivered": m["delivered"], "on_time": m["on_time"], "with_due_date": m["with_due_date"],
                    "typical_days": m["typical_days"], "failures": m["failures"], "blocked_days": _days(blocked),
                    "few": m["few"]})
    return sorted(out, key=lambda s: (-s["open"], -s["delivered"], s["seat"]))


def _at_risk(found: list, before: dict, now: datetime, today: date, seats) -> list:
    """Open work that is late or heading there, worst first, each with why.
    "Usually takes" comes from this seat's own finished work, start to finish."""
    pace = {}
    for t in found:
        begun = next((at for at, st in t.moves if st == "running"), None)
        if t.done_at and begun and t.done_at >= begun:
            pace.setdefault(t.seat, []).append((t.done_at - begun).total_seconds())
    out = []
    for t in found:
        if not t.open:
            continue
        waits = [p for p in before.get(t.id, []) if p["status"] not in DONE]
        dead = [p for p in waits if p["status"] in ("rejected", "failed")]
        left = (t.due - today).days if t.due else None
        why, weight = None, 0
        if left is not None and left < 0:
            why, weight = "%d day%s late" % (-left, _s(-left)), 1000 - left
        elif dead:
            p = dead[0]
            name = '"%s"' % p["title"] if _tasks.seat_visible(p, seats) else "another seat's task"
            why, weight = "it comes after %s, which was %s, so it can't start as planned" % (name, p["status"]), 900
        elif left is not None:
            later = [p for p in waits if p.get("due_date") and p["due_date"] > t.row["due_date"]]
            usual = pace.get(t.seat, [])
            begun = t.row["status"] in ("running", "blocked")
            typical = median(usual) / 86400 if len(usual) >= FEW else None
            if later:
                why, weight = "it is due before the work it waits for", 800 - left
            elif left <= DUE_SOON_DAYS and t.row["status"] in ("blocked", "failed"):
                why, weight = "due in %d day%s and %s" % (left, _s(left), t.row["status"]), 700 - left
            elif left <= DUE_SOON_DAYS and t.type1 and t.row["status"] == "proposed":
                why, weight = "due in %d day%s and still waiting for your approval" % (left, _s(left)), 690 - left
            elif left <= DUE_SOON_DAYS and not begun:
                why, weight = "due in %d day%s and not started" % (left, _s(left)), 600 - left
            elif typical is not None and not begun and typical > left + 1:
                why, weight = ("due in %d days, not started, and %s usually needs %s"
                               % (left, _tasks._seat_words(t.seat), span(typical))), 500 - left
        if why:
            out.append((weight, t.brief(why=why, days_left=left)))
    return [x for _w, x in sorted(out, key=lambda p: -p[0])]


def _goals(found: list, runs: dict, run_tasks: dict, now: datetime, today: date) -> list:
    """Runs with more than one task, or still open: how far along each is."""
    planned, out = {t.row["run_id"] for t in found}, []
    for run_id, run in runs.items():
        rows = run_tasks.get(run_id, [])
        if run_id not in planned or (len(rows) < 2):
            continue
        p = _tasks.run_progress(run, [r["status"] for r in rows])
        moved = max(_tasks._utc(r["updated_at"]) for r in rows)
        out.append({"run_id": run_id, "goal": run["goal"], "status": p["status"], "done": p["done"], "total": p["total"],
                    "percent": p["percent"], "idle_days": max(0, (now - moved).days),
                    "late": sum(1 for r in rows if r["status"] not in OVER and r.get("due_date")
                                and r["due_date"] < today.isoformat()),
                    "last_moved": moved.isoformat()})
    order = {"blocked": 0, "running": 1, "planned": 2}
    return sorted(out, key=lambda g: (order.get(g["status"], 3), -g["late"], -g["idle_days"]))


def _spend(found: list, start: datetime, end: datetime) -> dict:
    known, unknown, by_seat = 0.0, 0, {}
    for t in found:
        rec = _tasks.execution_from_metadata(t.row.get("metadata"))
        if not rec or not rec.get("recorded_at"):
            continue
        try:
            at = _tasks._utc(rec["recorded_at"])
        except ValueError:
            continue
        if not start <= at < end:
            continue
        cost = rec.get("cost_usd")
        if cost is None or rec.get("cost_status") == "unknown":
            unknown += 1
            continue
        known += cost
        by_seat[t.seat] = by_seat.get(t.seat, 0) + cost
    return {"known_usd": round(known, 4), "tasks_with_unknown_cost": unknown,
            "by_seat": [{"seat": k, "usd": round(v, 4)} for k, v in sorted(by_seat.items(), key=lambda kv: -kv[1])],
            "note": "Only what Hermes reported for delegated work. Never estimated."}


def _owner(found: list, start: datetime, end: datetime, now: datetime) -> dict:
    """How long Type 1 work waited for the owner's answer."""
    answered, waiting = [], []
    for t in found:
        if not t.type1:
            continue
        # One ask per time it went to the owner: a failed task can be asked again.
        for (asked, was), (said, now_is) in zip(t.moves, t.moves[1:]):
            if was == "proposed" and now_is in ("approved", "rejected") and start <= said < end:
                answered.append((said - asked).total_seconds())
        if t.row["status"] == "proposed":
            waiting.append(t.brief(waiting_days=_days((now - t.moves[-1][0]).total_seconds())))
    return {"answered": len(answered), "typical_answer_days": _days(median(answered)) if answered else None,
            "waiting": sorted(waiting, key=lambda w: -w["waiting_days"])}


def _findings(r: dict, start: datetime) -> list:
    """What deserves attention, most urgent first. Plain rules over the
    numbers above; every one carries what it rests on."""
    out, now, then = [], r["now_period"], r["before"]

    def add(kind, text, task_ids=(), **more):
        out.append(dict({"kind": kind, "text": text, "task_ids": [i for i in task_ids if i][:LIST_MAX]}, **more))

    late = [t for t in r["at_risk"] if (t["days_left"] or 0) < 0]
    soon = [t for t in r["at_risk"] if t not in late]
    if late:
        add("late", "%d open task%s %s late. The worst is \"%s\", %s, %s." % (
            len(late), _s(len(late)), "is" if len(late) == 1 else "are", late[0]["title"], late[0]["seat_label"],
            late[0]["why"]), [t["task_id"] for t in late])
    if soon:
        add("at_risk", "%d more could slip. First: \"%s\", %s, %s." % (
            len(soon), soon[0]["title"], soon[0]["seat_label"], soon[0]["why"]) if late else
            "%d task%s could slip. First: \"%s\", %s, %s." % (
            len(soon), _s(len(soon)), soon[0]["title"], soon[0]["seat_label"], soon[0]["why"]), [t["task_id"] for t in soon])
    waiting = r["owner"]["waiting"]
    first = (late or soon or [{}])[0].get("task_id"), (soon or [{}])[0].get("task_id")
    if waiting and not (len(waiting) == 1 and waiting[0]["task_id"] in first):    # said just above
        add("owner", "%d thing%s wait%s for your approval. The oldest, \"%s\", has waited %s." % (
            len(waiting), _s(len(waiting)), "s" if len(waiting) == 1 else "", waiting[0]["title"],
            span(waiting[0]["waiting_days"])), [t["task_id"] for t in waiting])
    if r["stuck"]:
        add("stuck", "%d task%s won't move without someone stepping in. Oldest: \"%s\", %s, %s." % (
            len(r["stuck"]), _s(len(r["stuck"])), r["stuck"][0]["title"], r["stuck"][0]["seat_label"], r["stuck"][0]["status"]),
            [t["task_id"] for t in r["stuck"]])
    stalled = [g for g in r["goals"] if g["status"] in ("blocked", "running", "planned") and g["idle_days"] >= STALLED_DAYS]
    if stalled:
        g = max(stalled, key=lambda x: x["idle_days"])
        add("stalled_goal", "%d goal%s haven't moved in a week or more. \"%s\" has been still for %d days at %d of %d done." % (
            len(stalled), _s(len(stalled)), g["goal"], g["idle_days"], g["done"], g["total"]) if len(stalled) > 1 else
            "The goal \"%s\" hasn't moved for %d days. It is at %d of %d done." % (g["goal"], g["idle_days"], g["done"], g["total"]),
            run_ids=[x["run_id"] for x in stalled][:LIST_MAX])
    slow = [x for x in r["where_time_went"] if x["percent"] is not None and x["stage"] not in ("working",)]
    if slow and slow[0]["percent"] >= 40 and slow[0]["tasks"] >= FEW:
        add("bottleneck", "Most lost time is work %s: %d%% of all time on %d tasks." % (
            slow[0]["words"], slow[0]["percent"], slow[0]["tasks"]), stage=slow[0]["stage"])
    live = sum(s["open"] for s in r["seats"])
    if len(r["seats"]) > 1 and r["seats"][0]["open"] >= FEW and r["seats"][0]["open"] * 2 >= live:
        top = r["seats"][0]
        add("overload", "%s holds %d of the %d open tasks." % (top["seat_label"], top["open"], live), seat=top["seat"])
    for s in r["seats"]:
        if s["failures"] >= 3 and s["failures"] >= s["delivered"]:
            add("failing_seat", "%s failed %d time%s and delivered %d." % (
                s["seat_label"], s["failures"], _s(s["failures"]), s["delivered"]), seat=s["seat"])
    # Only when the board is old enough to have a "before".
    if r["compare"] and now["delivered"] + then["delivered"] >= 2 * FEW:
        a, b = then["delivered"], now["delivered"]
        if b * 3 <= a * 2 or b * 2 >= a * 3:
            add("pace", "Delivered %d, %s from %d in the %d days before." % (b, "down" if b < a else "up", a, r["days"]))
    if r["compare"] and min(now["with_due_date"], then["with_due_date"]) >= FEW:
        a, b = then["on_time_percent"], now["on_time_percent"]
        if abs(a - b) >= 20:
            add("on_time", "On time went %s from %d%% to %d%%." % ("down" if b < a else "up", a, b))
    if r["decisions"]["waiting"]:
        n = r["decisions"]["waiting"]
        add("decisions", "%d decision%s wait%s for your yes or no (/decisions)." % (n, _s(n), "s" if n == 1 else ""))
    return out


def review(days: int = 30, seats: Optional[frozenset] = None, db_path: Optional[str] = None,
           now: Optional[datetime] = None) -> dict:
    """The review of the last *days* days. Raises ValueError for a bad length."""
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ValueError("days must be a whole number from 1 to %d" % MAX_DAYS)
    now = now or datetime.now(timezone.utc)
    start, earlier = now - timedelta(days=days), now - timedelta(days=2 * days)
    today = now.astimezone().date()
    found, before, runs, run_tasks = _load(earlier, seats, db_path)
    with _tasks._connect(db_path) as conn:
        first = conn.execute("SELECT MIN(created_at) FROM tasks").fetchone()[0]
    risk = _at_risk(found, before, now, today, seats)
    ids = {t.id for t in found}
    stuck = [t for t in _tasks.get_stuck_tasks(db_path) if t["id"] in ids]
    since = start.isoformat()
    decided = _dl.find(seats=seats, since=since, limit=500, db_path=db_path)
    waiting = _dl.find(state=_dl.AWAITING, seats=seats, limit=500, db_path=db_path)
    revisit = _dl.find(review_by=today.isoformat(), seats=seats, limit=500, db_path=db_path)
    out = {
        "days": days,
        "from": start.astimezone().date().isoformat(),
        "to": today.isoformat(),
        "generated_at": now.isoformat(),
        "empty": not found,
        # The time before counts only when the board already existed then.
        "compare": bool(first and _tasks._utc(first) <= earlier + timedelta(days=max(1, days // 4))),
        "now_period": _measure(found, start, now),
        "before": _measure(found, earlier, start),
        "open": sum(1 for t in found if t.open),
        "where_time_went": _time_spent(found, start, now),
        "seats": _by_seat(found, start, now, today),
        "at_risk": risk,
        "stuck": [_tasks._brief_task(t) for t in stuck],
        "goals": _goals(found, runs, run_tasks, now, today),
        "owner": _owner(found, start, now, now),
        "spend": _spend(found, start, now),
        "decisions": {"made": len(decided), "waiting": len(waiting), "to_revisit": len(revisit)},
        "scope_note": SCOPE_NOTE,
        "source": "registry",
    }
    out["findings"] = _findings(out, start)
    out["counts"] = {"at_risk": len(risk), "stuck": len(stuck), "goals": len(out["goals"]),
                     "waiting_approval": len(out["owner"]["waiting"])}
    for key in ("at_risk", "stuck", "goals"):
        out[key] = out[key][:LIST_MAX]
    out["owner"]["waiting"] = out["owner"]["waiting"][:LIST_MAX]
    return out


def add_money(r: dict, name: str, data: bytes) -> dict:
    """Add the owner's spreadsheet to a review: the same days, the same
    comparison. Owner surfaces only (/ceo-review, the dashboard); no tool
    calls this. Raises money.MoneyError with plain words when it can't be read."""
    end = date.fromisoformat(r["to"])
    m = _money.summarize(_money.read(name, data), date.fromisoformat(r["from"]), end)
    for part in (m["now_period"], m["before"]):
        for top in part["top_in"] + part["top_out"]:
            top["name"] = _tasks._redact(top["name"])
    r["money"] = m
    r["findings"] = _money.findings(m) + r["findings"]
    r["scope_note"] = MONEY_NOTE
    return r


def render(r: dict) -> str:
    """The review in plain words, short enough to read on a phone."""
    n, b = r["now_period"], r["before"]
    head = "Business review, last %d day%s (%s to %s)" % (r["days"], _s(r["days"]), r["from"], r["to"])
    money = _money.render(r["money"]) if r.get("money") else []
    if r["empty"] and not money:
        return "%s\n\nNothing was on the CEO board in this time, so there is nothing to review." % head
    lines = [head, ""]
    if r["findings"]:
        lines.append("What stands out:")
        lines += ["%d. %s" % (i + 1, f["text"]) for i, f in enumerate(r["findings"][:5])]
    else:
        lines.append("Nothing stands out: no late, stuck or waiting work.")
    if money:
        lines += [""] + money
    if r["empty"]:
        return "\n".join(lines + ["", "Nothing was on the CEO board in this time. " + r["scope_note"].split(" The rest")[0]])
    lines += ["", "The numbers:"]
    was = " (%d in the %d days before)" % (b["delivered"], r["days"]) if r["compare"] else ""
    lines.append("- Delivered: %d%s" % (n["delivered"], was))
    lines.append("- New work: %d. Open now: %d" % (n["started"], r["open"]))
    if n["with_due_date"]:
        lines.append("- On time: %d of %d that had a due date" % (n["on_time"], n["with_due_date"]))
    if n["typical_days"] is not None:
        lines.append("- Typical time from asked to done: %s" % span(n["typical_days"]))
    if r["owner"]["typical_answer_days"] is not None:
        lines.append("- Your typical time to approve or reject: %s" % span(r["owner"]["typical_answer_days"]))
    if r["spend"]["known_usd"] or r["spend"]["tasks_with_unknown_cost"]:
        extra = r["spend"]["tasks_with_unknown_cost"]
        lines.append("- Model spend Hermes reported: $%.2f%s" % (
            r["spend"]["known_usd"], ", plus %d task%s with no cost given" % (extra, _s(extra)) if extra else ""))
    if r["decisions"]["made"]:
        lines.append("- Decisions logged: %d" % r["decisions"]["made"])
    busy = [s for s in r["seats"] if s["open"] or s["delivered"]]
    if busy:
        lines += ["", "By seat:"]
        for s in busy[:8]:
            lines.append("- %s: %d delivered, %d open%s" % (
                s["seat_label"], s["delivered"], s["open"], ", %d late" % s["late"] if s["late"] else ""))
    moving = [g for g in r["goals"] if g["status"] in ("blocked", "running", "planned")]
    if moving:
        lines += ["", "Goals:"]
        lines += ["- %s: %d of %d done%s" % (g["goal"], g["done"], g["total"], ", blocked" if g["status"] == "blocked" else "")
                  for g in moving[:5]]
    lines.append("")
    if n["few"]:
        lines.append("Only %d task%s finished in this time, so read the averages lightly." % (n["delivered"], _s(n["delivered"])))
    lines.append(r["scope_note"] + ("" if money else " Every number is counted from the board's history."))
    return "\n".join(lines)

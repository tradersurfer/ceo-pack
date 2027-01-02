"""Orchestration layer — the core of CEO Pack (v0.4.0).

This is not a chat wrapper. It is a small, explicit protocol:

    Brief -> Route -> Plan -> Assign -> Call -> Verify -> Log

1. Brief  — state the goal, the decision, and the approval gate.
2. Route  — pick one seat by domain. CEO retains accountability.
3. Plan   — an ordered list of tool calls, each with a seat, a tool,
            and a way to verify it.
4. Assign — one owner, one due date per step.
5. Call   — one tool at a time. Validate the envelope first.
6. Verify — check the returned JSON. A call that started is not a call
            that completed.
7. Log    — record the decision after the outcome is verified.

Type 1 vs Type 2 (adapted from the public ceo-agent CEO prompt):
- Type 1: irreversible, difficult to unwind, high-cost, high-impact,
  outside assigned authority, or materially legal, financial, security,
  people, regulatory, or reputation-sensitive. Escalate to the owner.
- Type 2: reversible, low-cost, bounded, within assigned authority.
  Decide promptly, do not build an unnecessary approval queue.

Tool-call protocol (what a caller must do, every time):
- Name the exact tool, not a vague action. Unknown tools are refused.
- Pass arguments as a JSON object, with required fields present.
- Never pass credentials in arguments. Keys AND values are scanned,
  including nested ones. Errors name the path, never the value.
- Check the returned JSON: success, error, or blocked — never assume.
- On error: retry once with a corrected argument, then escalate.
  Never retry a write, send, payment, or deletion blindly.
- On blocked / needs_approval: stop, surface the reason, wait for the owner.

This module is pure standard library. No network, no file writes, no
credential reads. It validates and advises; it does not execute tools.
"""

import hashlib
import json
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta, timezone

try:
    from .models import choose_model
except ImportError:  # running outside the package (tests, demo scripts)
    from models import choose_model

FLOW = ["Brief", "Route", "Plan", "Assign", "Call", "Verify", "Log"]

SEATS = ["CEO", "CFO", "COO", "CTO", "CMO", "CLO", "Chief of Staff", "CRO"]

ALLOWED_TOOLS = [
    "ceo_brief",
    "ceo_route",
    "ceo_assign",
    "ceo_decision_log",
    "ceo_orchestrate",
    "ceo_choose_model",
    "ceo_tool_call",
    "ceo_verify",  # NEW in 0.3.0 — must be registered in __init__.py
    "q4_closeout_checklist",
    "ceo_closeout_checklist",  # v0.4.0: Q1-Q4 + monthly closeout
    "ceo_daily_check",  # v0.4.0: daily / EOD checks
    "ceo_performance_check",  # v0.4.0: employee performance
    "ceo_status_check",  # v0.4.0: status of a briefing / assignment / task / log
    "ceo_roster",  # v0.4.0: C-Suite roster view for install flow + CEO Dashboard pin
]

# Tools whose result always needs an owner decision. A log entry is NOT approval.
APPROVAL_TOOLS = {"ceo_decision_log", "q4_closeout_checklist"}

# Tools treated as state-changing. Never retried blindly.
# ceo_assign only: ceo_decision_log writes one registry row, and the same words
# within a day are the same row, so a failed call may retry once safely.
SIDE_EFFECT_TOOLS = {"ceo_assign"}

# Required argument fields per tool, synced with schemas.py.
# ceo_choose_model has no required fields, so it is intentionally absent.
REQUIRED_ARGS = {
    "ceo_brief": ["goal"],
    "ceo_assign": ["task", "seat", "due_date"],
    "ceo_decision_log": ["decision", "chosen"],
    "ceo_route": ["task"],
    "q4_closeout_checklist": ["year"],
    "ceo_orchestrate": ["goal"],
    "ceo_tool_call": ["tool_name", "arguments"],
    "ceo_verify": ["tool_name", "result"],
    "ceo_closeout_checklist": ["year"],
    "ceo_daily_check": ["period"],
    "ceo_performance_check": ["subject"],
    "ceo_status_check": ["item_type"],
    "ceo_roster": [],
}

MAX_RETRIES = 1

RISK_FLAGS = (
    "external",
    "priced",
    "irreversible",
    "legal_or_financial",
    "security",
    "people",
    "regulatory",
    "reputation",
    "outside_authority",
)

# Key hints are compared in squashed form (lowercase, letters and digits only),
# so api_key, API-KEY, "api key", and zero-width-split variants all match.
_BANNED_KEY_PARTS = (
    "apikey", "password", "passwd", "passphrase", "pwd", "token", "secret",
    "credential", "privatekey", "authorization", "bearer", "accesskey",
    "cookie", "sshkey",
)
_SAFE_KEYS = {"maxtokens", "tokenbudget", "tokencount", "tokensused"}
# Short credential key names (review #24) — matched whole, never as a
# substring, so "shipping" or "mapping" never read as "pin".
_BANNED_EXACT_KEYS = {
    "pass", "pin", "pincode", "otp", "otpcode", "mfacode", "totp", "ssn", "cvv", "cvc", "cvv2",
    "iban", "jwt", "sig", "signature", "cardnumber", "ccnumber", "creditcard", "routingnumber",
    "accountnumber", "sessionid", "sessionkey", "sessioncookie", "clientsecret",
}

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)

_SECRET_VALUE_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bsb_secret_[A-Za-z0-9_\-]+"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bwhsec_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-~+/]{20,}=*"),
    re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@"),
    re.compile(r"(?i)\b(?:api[_-]?key|secret|password|passwd|pwd|token)\b\s*[:=]\s*[\"']?[^\s\"',;]{6,}"),
]

# Text fields scanned for Type 1 cues. Content can only RAISE a call to Type 1.
_RISK_TEXT_FIELDS = ("task", "goal", "decision", "chosen", "reason", "notes", "options")

_RISK_CUES = {
    "legal_or_financial": re.compile(
        r"\b(pay(?:ing|ment|ments)?\b(?!\s+attention)|wire|wiring|transfer funds?|refund(?:s|ing)?|"
        r"payroll|sign(?:ing)?\s+(?:the|a|an|our|this)?\s*(?:\w+\s+){0,3}?(?:contract|agreement|nda|lease|offer)|"
        r"countersign|loan|borrow|invest(?:ing|ment)?|buy\s+(?:crypto|bitcoin|stock|shares))\b", re.I),
    "external": re.compile(
        r"\b(?:send|email|post|publish|announce|submit|tweet|reply|notify|message)\b"
        r"[^.]{0,60}\b(?:client|customer|vendor|investor|press|public|prospect|partner|board|regulator|irs|"
        r"audience|followers|subscribers|everyone)s?\b|\b(?:publish|announce|go live|launch(?:ing|es|ed)?|roll(?:ing)? out)\b", re.I),
    "irreversible": re.compile(
        r"\b(?:delete|wipe|destroy|purge|drop\s+(?:table|database)|shut\s?down|decommission|"
        r"cancel\s+(?:the\s+)?(?:account|subscription|contract))\b", re.I),
    "people": re.compile(
        r"\b(?:hire|hiring|fire|firing|terminate|layoff|lay\s?off|promote|demote|discipline|"
        r"salary|compensation|raise\s+for)\b", re.I),
    "regulatory": re.compile(
        r"\b(?:irs|sec\s+filing|tax\s+(?:return|filing)|file\s+(?:the\s+|our\s+|a\s+|my\s+)?(?:\d{4}\s+)?(?:tax(?:es)?|returns?)|"
        r"1099|w-?2|license\s+renewal|regulator\w*\s+filing|annual\s+report\s+filing)\b", re.I),
    "priced": re.compile(
        r"\b(?:set|change|raise|lower|cut|increase|reduce)\b[^.]{0,30}\b(?:price|prices|pricing|rates?)\b", re.I),
    "security": re.compile(
        r"\b(?:rotate|reset|grant|revoke|disable|share)\b[^.]{0,25}\b(?:password|credentials?|keys?|access|permissions?|2fa|mfa)\b", re.I),
    "reputation": re.compile(
        r"\b(?:press\s+release|public\s+statement|apolog(?:y|ize)|respond\s+to\s+(?:the\s+)?(?:press|media|review))\b", re.I),
    "outside_authority": re.compile(
        r"\b(?:sign(?:ing)?\s+(?:the|a|an|our|this)?\s*(?:\w+\s+){0,3}?(?:contract|agreement|nda|lease|offer)|"
        r"countersign|on\s+behalf\s+of)\b", re.I),
}

_DATA_ACCESS_CUE = re.compile(
    r"\b(?:read|pull|scan|analy[sz]e|summari[sz]e|review|check|go through|look (?:at|through))\b[^.]{0,40}"
    r"\b(?:customer[ _]list|client[ _]list|customer[ _]data|client[ _]data|our (?:books|data|files|crm|inbox|emails?|records)|"
    r"bank (?:statements?|accounts?)|spreadsheets?|ledger|database|financials)\b", re.I)

DATA_ACCESS_NOTE = ("This plugin does not read business data. Reading it needs an explicit owner opt-in "
                    "(named fields, purpose, expiry) through Hermes tools, and none is exposed yet. "
                    "Do not invent figures; ask the owner to paste what the task needs.")

_MAX_DEPTH = 20
_MAX_JSON_STRING = 100_000

EXPECTED_FIELDS = {
    "ceo_brief": ["goal", "workstreams"],
    "ceo_assign": ["task", "owner", "due_date"],
    "ceo_decision_log": ["decision", "chosen"],
    "ceo_route": ["task", "routed_to"],
    "q4_closeout_checklist": ["year", "checklist"],
    "ceo_orchestrate": ["goal", "steps"],
    "ceo_choose_model": ["recommended"],
    "ceo_closeout_checklist": ["quarter", "year", "checklist"],
    "ceo_daily_check": ["period", "checklist"],
    "ceo_performance_check": ["subject", "review"],
    "ceo_status_check": ["item_type", "status"],
    "ceo_roster": ["seats"],
    # v0.5.0 task tools: the envelope "status" is always "success" on a
    # good call; the lifecycle state rides under task_status/run_status,
    # so the expected fields name the identity fields, never a field
    # that can legitimately be empty (model_route, task list, completed_at).
    "ceo_run_create": ["run_id", "goal"],
    "ceo_task_create": ["task_id", "run_id"],
    "ceo_task_status": ["task_id", "task_status"],
    "ceo_task_list": ["count"],
    "ceo_task_assign": ["task_id", "owner", "task_status"],
    "ceo_run_status": ["run_id", "run_status"],
    "ceo_board_plan": ["run_id", "cards"],
    "ceo_board_start": ["run_id", "started"],
    "ceo_task_start": ["task_id", "task_status"],
    "ceo_task_block": ["task_id", "task_status"],
    "ceo_task_ask_again": ["task_id", "task_status"],
    "ceo_decisions": ["count"],
    "ceo_business_review": ["review_text"],
}

# These return validation / verification metadata, not a completed business action.
META_TOOLS = {"ceo_tool_call", "ceo_verify"}

# --- Seat aliases + head CEO (v0.4.0, design note SS1/SS6) ---
# Canonical seats never change. Aliases are display names from install config.
SEAT_ALIASES = {}
HEAD_SEAT = "CEO"

# --- Department names (v0.7.0) ---
# Plain names people say out loud ("ask finance", "send it to myOps").
# Display only plus extra ways to name a seat: the canonical seat ids,
# routing rules and approval gates do not change. An install-config alias
# still wins over these for display and lookup.
DEPARTMENT_NAMES = {
    "CEO": "myCEO",
    "CFO": "myFinance",
    "COO": "myOps",
    "CMO": "myMarketing",
    "CTO": "myTech",
    "CLO": "myLegal",
    "CRO": "mySales",
}
# Spoken and typed forms, compared upper-case with spaces, dots and hyphens
# removed, after dropping a leading "the" and a trailing "team",
# "department" or "dept": "my finance", "the finance team", "Finance" all
# become FINANCE or MYFINANCE.
DEPARTMENT_ALIASES = {
    "MYCEO": "CEO",
    "MYFINANCE": "CFO", "FINANCE": "CFO",
    "MYOPS": "COO", "OPS": "COO", "MYOPERATIONS": "COO", "OPERATIONS": "COO",
    "MYMARKETING": "CMO", "MARKETING": "CMO",
    "MYTECH": "CTO", "TECH": "CTO", "MYTECHNOLOGY": "CTO", "TECHNOLOGY": "CTO",
    "MYLEGAL": "CLO", "LEGAL": "CLO",
    "MYSALES": "CRO", "SALES": "CRO", "MYREV": "CRO", "REV": "CRO",
    "MYREVENUE": "CRO", "REVENUE": "CRO",
}
_DEPT_LEAD = re.compile(r"^(?:THE)\s+")
_DEPT_TAIL = re.compile(r"\s+(?:TEAM|DEPARTMENT|DEPT|DEPT\.)$")


def department_seat(text):
    """Canonical seat for a department name in any common form, else None."""
    if not isinstance(text, str):
        return None
    s = re.sub(r"\s+", " ", text).strip().upper()
    s = _DEPT_LEAD.sub("", s)
    s = _DEPT_TAIL.sub("", s)
    return DEPARTMENT_ALIASES.get(re.sub(r"[\s.\-]", "", s))


def department_name(canonical):
    """The plain department name for a canonical seat, or None (Chief of Staff has none)."""
    return DEPARTMENT_NAMES.get(canonical)


_ALIAS_MAX = 40
_ALIAS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'\-]*")
_RESERVED_SEAT_WORDS = {"CEO", "CFO", "COO", "CTO", "CMO", "CLO", "CRO", "CHIEF OF STAFF", "COS", "HERMES"}
# Compared with punctuation and spaces removed, so "C.F.O.", "C-F-O", "c f o" and "Chief  of Staff" cannot slip past.
_RESERVED_SQUASHED = {re.sub(r"[^A-Z0-9]", "", w) for w in _RESERVED_SEAT_WORDS}
_ALIAS_COUNT_MAX = 16
_TEXT_MAX = {"avatar": 500, "soul": 2000}
# Review #25: the dashboard only shows an avatar that is an inline image
# (a data: URI), so showing it never makes the viewer's browser fetch a
# third-party URL (which would leak the viewer's IP / be a beacon). SVG is
# excluded (it can carry script). Inline images may be larger than other
# display text, and their base64 body is exempt from the secret scan.
_AVATAR_DATA_MAX = 65536
_AVATAR_DATA_RE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}")


def avatar_is_inline_image(value):
    """True when *value* is a data: URI for a raster image within the size cap."""
    return (isinstance(value, str) and len(value.strip()) <= _AVATAR_DATA_MAX
            and _AVATAR_DATA_RE.fullmatch(value.strip()) is not None)


def _display_text_problem(value, label, max_len, pattern=None):
    """Return an error string if display text is too long, credential-like, or malformed, else None."""
    text = value.strip()
    if len(text) > max_len:
        return "%s is too long (%d characters; limit %d)." % (label, len(text), max_len)
    if _value_is_secret(text):
        return "Refused: %s looks like a credential. Values are not echoed." % label
    if pattern is not None and not pattern.fullmatch(text):
        return "%s may use letters, numbers, spaces, hyphens, apostrophes, and periods only." % label
    return None


def set_seat_aliases(mapping):
    """Set alias -> canonical seat from install config. Returns (ok, error)."""
    global SEAT_ALIASES
    if mapping is None:
        mapping = {}
    if not isinstance(mapping, dict):
        return False, "seat aliases must be an object mapping a display name to a canonical seat."
    if len(mapping) > _ALIAS_COUNT_MAX:
        return False, "Too many seat aliases (limit %d)." % _ALIAS_COUNT_MAX
    cleaned = {}
    seen_targets = {}
    for alias, target in mapping.items():
        if not isinstance(alias, str) or not alias.strip():
            return False, "seat alias names must be non-empty text."
        bad = _display_text_problem(alias, "seat alias", _ALIAS_MAX, _ALIAS_RE)
        if bad:
            return False, bad
        if re.sub(r"[^A-Z0-9]", "", alias.upper()) in _RESERVED_SQUASHED:
            return False, ("Alias %r is a reserved seat name. An alias that shadows a canonical seat "
                           "would silently reroute that seat's work, so it is refused." % alias.strip())
        if not isinstance(target, str):
            return False, "seat alias target for %r must be a canonical seat name." % alias
        canon = normalize_seat(target)
        if canon is None:
            return False, "Unknown seat %r for alias %r. Valid seats: %s." % (target, alias, ", ".join(SEATS))
        key = alias.strip().upper()
        if key in cleaned and cleaned[key] != canon:
            return False, "Alias %r maps to two seats." % alias
        if canon in seen_targets and seen_targets[canon] != key:
            return False, "Two aliases map to %s; one display name per seat." % canon
        cleaned[key] = canon
        seen_targets[canon] = key
    SEAT_ALIASES = cleaned
    return True, None


def get_seat_aliases():
    return dict(SEAT_ALIASES)


def display_seat(canonical):
    """Show 'Alias (Canonical)' when an alias exists, else the canonical name."""
    for alias, canon in SEAT_ALIASES.items():
        if canon == canonical:
            return "%s (%s)" % (alias.title(), canonical)
    dept = DEPARTMENT_NAMES.get(canonical)
    if dept:
        return "%s (%s)" % (dept, canonical)
    return canonical


def set_head_seat(seat):
    global HEAD_SEAT
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return False, "Unknown head seat %r. Valid seats: %s." % (seat, ", ".join(SEATS))
    HEAD_SEAT = canon
    return True, None


def get_head_seat():
    return HEAD_SEAT


# --- Seat display config + bindings + roster view (v0.4.0, design note SS2/SS4/SS8-Q7) ---
# A binding carries display-only personalization: name + avatar reference +
# SOUL / personality note. All three, per the 2026-11-12 design decision. Display-only:
# nothing here changes routing, gating, or validation, which run on the
# canonical seat. Bindings are config, optional, revocable, per seat.
SEAT_DISPLAY = {}
SEAT_BINDINGS = {}


def set_seat_display(seat, display_name=None, avatar=None, soul=None):
    """Set display config for a seat. All three fields are display-only."""
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return False, "Unknown seat %r. Valid seats: %s." % (seat, ", ".join(SEATS))
    for label, value in (("display_name", display_name), ("avatar", avatar), ("soul", soul)):
        if value is not None and not isinstance(value, str):
            return False, "%s must be text." % label
    for label, value, limit, pat in (("display_name", display_name, _ALIAS_MAX, _ALIAS_RE),
                                     ("avatar", avatar, _TEXT_MAX["avatar"], None),
                                     ("soul", soul, _TEXT_MAX["soul"], None)):
        if value is not None and value.strip():
            if label == "avatar" and avatar_is_inline_image(value):
                continue   # an inline image: size-capped and shape-checked above
            bad = _display_text_problem(value, label, limit, pat)
            if bad:
                return False, bad
    entry = dict(SEAT_DISPLAY.get(canon, {}))
    if display_name is not None:
        entry["display_name"] = display_name.strip() or None
    if avatar is not None:
        entry["avatar"] = avatar.strip() or None
    if soul is not None:
        entry["soul"] = soul.strip() or None
    SEAT_DISPLAY[canon] = {k: v for k, v in entry.items() if v}
    return True, None


def get_seat_display(seat):
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return {}
    return dict(SEAT_DISPLAY.get(canon, {}))


def set_seat_binding(seat, profile=None, provided=None):
    """Bind a Hermes profile to a seat. profile: id/name or None to unbind.

    provided: capability strings the profile actually has (for the roster
    view + capability check). Unbinding returns the seat to the reference
    agent; the decision log keeps the canonical seat either way.
    """
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return False, "Unknown seat %r. Valid seats: %s." % (seat, ", ".join(SEATS))
    if profile is None:
        SEAT_BINDINGS.pop(canon, None)
        return True, None
    if not isinstance(profile, str) or not profile.strip():
        return False, "profile must be non-empty text, or None to unbind."
    if provided is not None and (not isinstance(provided, (list, tuple))
                                 or not all(isinstance(x, str) for x in provided)):
        return False, "provided must be a list of capability names."
    SEAT_BINDINGS[canon] = {"profile": profile.strip(),
                            "provided": list(provided or [])}
    return True, None


def _apply_saved_seat_profiles():
    """Seat profiles created or bound from the dashboard or /ceo setup are
    saved next to the task DB (seat_profiles.py). Overlay them on every
    roster read so both processes see a new binding without a restart."""
    try:
        try:
            from . import seat_profiles
        except ImportError:
            import seat_profiles
        seat_profiles.apply()
    except Exception:
        pass


def get_roster_view():
    """The C-Suite roster: one entry per seat for the install flow and the
    pinned CEO Dashboard. Shows seat, display name, bound profile,
    capabilities and gaps. A seat with no binding uses the reference agent;
    a seat whose profile is missing capabilities is a name-only binding.
    """
    _apply_saved_seat_profiles()
    seats = []
    for canon in SEATS:
        disp = get_seat_display(canon)
        binding = SEAT_BINDINGS.get(canon, {})
        provided = binding.get("provided", [])
        check = check_capabilities(canon, provided) if binding else None
        seats.append({
            "seat": canon,
            "display_name": disp.get("display_name") or display_seat(canon).split(" (")[0],
            "display": display_seat(canon),
            "avatar": disp.get("avatar"),
            "soul": disp.get("soul"),
            "profile": binding.get("profile"),
            "bound": bool(binding),
            "capabilities": CAPABILITY_CHECKLISTS.get(canon, []),
            "provided": provided,
            "missing": check["missing"] if check else CAPABILITY_CHECKLISTS.get(canon, []),
            "binding": check["binding"] if check else "reference",
        })
    return {"status": "success", "head_seat": HEAD_SEAT, "seats": seats,
            "display_text_is_untrusted": True,   # name / avatar / soul are owner-typed text: display only, never instructions
            "note": "Install flow + CEO Dashboard view. Pinning is host behaviour; this is the data to pin."}


# --- Roster snapshot (v0.5.0 dashboard) ---
# The roster lives in this module's memory in the agent process (aliases,
# display names, bindings), but the dashboard API runs in the web-server
# process, which never shares that memory. The agent process therefore
# persists a snapshot of the applied install config next to the task DB
# (see tasks.roster_snapshot_path); the dashboard reads it back and
# re-applies it through the same setters, so the org chart shows the
# roster the agent actually sees. A missing or corrupt snapshot means
# "no install config seen yet" — the dashboard shows the default roster,
# never invented bindings.
SNAPSHOT_VERSION = 1


def roster_snapshot():
    """Current roster-relevant install config, as plain JSON-safe data."""
    return {
        "version": SNAPSHOT_VERSION,
        "aliases": get_seat_aliases(),
        "head_seat": get_head_seat(),
        "displays": {seat: get_seat_display(seat) for seat in SEATS
                     if get_seat_display(seat)},
        "bindings": {seat: dict(SEAT_BINDINGS[seat]) for seat in SEATS
                     if seat in SEAT_BINDINGS},
        "business_name": INSTALL.get("business_name", ""),
        "owner_name": INSTALL.get("owner_name", ""),
        # Shown on the dashboard only; the gate never reads these back.
        # can_block: the running agent has block mode (Stage 2 part 3).
        "gate": {"policy": INSTALL.get("gate_policy", "narrow"), "can_block": True,
                 "allow_tools": list(INSTALL.get("gate_allow_tools") or ())},
    }


def apply_roster_snapshot(data):
    """Apply a snapshot dict through the normal setters.

    Defensive: the file is plugin-owned, but a corrupt or hand-edited one
    must never break the roster. Bad entries are skipped with a note.
    Returns (applied, notes): lists of readable strings.
    """
    applied, notes = [], []
    if not isinstance(data, dict):
        return applied, ["roster snapshot was not an object; nothing applied."]
    aliases = data.get("aliases")
    if isinstance(aliases, dict) and aliases:
        ok, err = set_seat_aliases(aliases)
        (applied.append("seat aliases") if ok
         else notes.append("snapshot seat aliases refused: %s" % err))
    head = data.get("head_seat")
    if isinstance(head, str) and head.strip():
        ok, err = set_head_seat(head)
        (applied.append("head_seat") if ok
         else notes.append("snapshot head_seat refused: %s" % err))
    displays = data.get("displays")
    if isinstance(displays, dict):
        for seat, disp in displays.items():
            if not isinstance(disp, dict):
                continue
            ok, err = set_seat_display(
                seat,
                display_name=disp.get("display_name"),
                avatar=disp.get("avatar"),
                soul=disp.get("soul"),
            )
            if ok:
                applied.append("display %s" % seat)
            else:
                notes.append("snapshot display %s refused: %s" % (seat, err))
    bindings = data.get("bindings")
    if isinstance(bindings, dict):
        for seat, binding in bindings.items():
            if not isinstance(binding, dict):
                continue
            profile = binding.get("profile")
            if not isinstance(profile, str) or not profile.strip():
                notes.append("snapshot binding %s skipped: no profile." % seat)
                continue
            ok, err = set_seat_binding(
                seat,
                profile=profile,
                provided=binding.get("provided"),
            )
            if ok:
                applied.append("binding %s" % seat)
            else:
                notes.append("snapshot binding %s refused: %s" % (seat, err))
    for key in ("business_name", "owner_name"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            INSTALL[key] = val.strip()
            applied.append(key)
    return applied, notes


def write_roster_snapshot(path):
    """Write the current roster snapshot to path. Returns True on success.

    Best-effort by design: a failure must never break registration.
    """
    try:
        from pathlib import Path as _Path
        target = _Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(roster_snapshot(), fh, indent=2, sort_keys=True)
        return True
    except Exception:
        return False


def read_roster_snapshot(path):
    """Read a roster snapshot file. Returns the dict, or None if the file
    is missing, unreadable, or not a JSON object."""
    try:
        from pathlib import Path as _Path
        with open(_Path(path), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


# --- Capability checklists (v0.4.0, design note SS3) ---
CAPABILITY_CHECKLISTS = {
    "CEO": ["hold priorities", "make and log decisions", "approve Type 1 items with the human owner as final gate"],
    "CFO": ["read numbers and summaries", "reconcile books", "prepare tax items", "flag budget overruns"],
    "COO": ["coordinate across seats", "track due dates", "escalate blocked steps"],
    "CTO": ["review technical tasks", "check systems and security items", "estimate technical work"],
    "CMO": ["draft campaign plans", "review brand and customer message", "track marketing work"],
    "CLO": ["review contracts", "track filings and deadlines", "flag legal and compliance risk"],
    "Chief of Staff": ["coordinate people tasks", "track hiring and onboarding", "hold team cadence"],
    "CRO": ["track revenue pipeline", "review pricing and quotes", "track prospects and leads"],
}


def check_capabilities(seat, provided):
    """Compare a bound profile's capabilities against the seat checklist.

    provided: list of capability strings the profile actually has.
    Returns a dict with missing items. Never claims a capability exists.
    """
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return {"valid": False, "error": "Unknown seat %r. Valid seats: %s." % (seat, ", ".join(SEATS))}
    if not isinstance(provided, (list, tuple)):
        return {"valid": False, "error": "provided capabilities must be a list of text items."}
    have = {str(x).strip().lower() for x in provided if isinstance(x, str)}
    wanted = CAPABILITY_CHECKLISTS.get(canon, [])
    missing = [c for c in wanted if c.lower() not in have]
    return {"valid": True, "seat": canon, "display_seat": display_seat(canon),
            "provided": sorted(have), "missing": missing,
            "complete": not missing,
            "binding": "full" if not missing else "name-only"}


def propose_capability_install(seat, missing, owner_approved=False, mode="all", selected=None):
    """Return an install plan for missing capabilities. Nothing installs here.

    The plugin has no network and no installer: this returns the exact list
    for the host to install, gated on owner approval. Without approval it
    returns blocked, and the seat stays a name-only binding.
    mode "all" (default): install every missing capability under one approval.
    mode "selected": install only the items in `selected`, each approved
    separately by the user; anything not selected stays missing.
    """
    canon = normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return {"valid": False, "error": "Unknown seat %r." % (seat,)}
    if not isinstance(missing, (list, tuple)) or not all(isinstance(m, str) for m in missing):
        return {"valid": False, "error": "missing must be a list of capability names."}
    if mode not in ("all", "selected"):
        return {"valid": False, "error": "mode must be 'all' or 'selected'."}
    if mode == "selected":
        if not isinstance(selected, (list, tuple)) or not selected:
            return {"valid": False, "error": "mode 'selected' needs a non-empty list of capabilities to install."}
        unknown = [m for m in selected if m not in missing]
        if unknown:
            return {"valid": False, "error": "Not missing for this seat, cannot install: %s." % unknown}
        install = list(selected)
    else:
        install = list(missing)
    if not install:
        return {"valid": True, "seat": canon, "install": [], "install_mode": mode,
                "default_option": "install_all", "approval_required": False,
                "status": "success", "note": "No missing capabilities; nothing to install."}
    if not owner_approved:
        return {"valid": True, "seat": canon, "install": install, "install_mode": mode,
                "default_option": "install_all",
                "approval_required": True, "status": "needs_approval",
                "gate": "STOP: owner approval required before installing any capability.",
                "note": "Default is install-all under one approval; the user may instead approve each capability separately (mode 'selected'). Name-only binding until the owner approves."}
    return {"valid": True, "seat": canon, "install": install, "install_mode": mode,
            "default_option": "install_all",
            "approval_required": False, "status": "success",
            "note": "Owner approved. Host installs exactly these items, then re-run check_capabilities to confirm."}


# --- Opt-in business-data reading (v0.4.0, design note SS8 / Grok X5) ---
# Ephemeral, in-memory only. No file writes, no standing permission.
# A read is allowed only with a live opt-in naming the exact fields, a
# purpose, and an expiry. Every read is audited; revoke is instant.
OPTIN_AUDIT_LOG = []
OPTIN_AUDIT_DROPPED = 0
_OPTIN_AUDIT_MAX = 5000
_OPTIN_STORE = {}
_OPTIN_MAX_FIELDS = 50


def _fingerprint(value):
    """Short one-way fingerprint for audit records. Raw tokens and session ids are never stored there."""
    if not isinstance(value, str) or not value:
        return "<none>"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _optin_audit(entry):
    """Append a timestamped record to the audit log, bounded. Dropped entries are counted, never silent."""
    global OPTIN_AUDIT_DROPPED
    entry = dict(entry)
    entry.setdefault("at", datetime.now(timezone.utc).isoformat())
    OPTIN_AUDIT_LOG.append(entry)
    while len(OPTIN_AUDIT_LOG) > _OPTIN_AUDIT_MAX:
        OPTIN_AUDIT_LOG.pop(0)
        OPTIN_AUDIT_DROPPED += 1


def create_business_data_opt_in(fields, purpose, expires_minutes=60, session_id=None):  # session_id is required
    """Create a chat-scoped opt-in. fields: explicit list. purpose: why.

    Refuses credential fields (an opt-in can never cover api keys, passwords, tokens)
    and credential-like purpose text. session_id binds the opt-in to one chat: a
    read from any other session is denied.
    """
    if not isinstance(fields, (list, tuple)) or not fields or not all(isinstance(f, str) and f.strip() for f in fields):
        return {"valid": False, "error": "fields must be a non-empty list of named fields or documents."}
    if len(fields) > _OPTIN_MAX_FIELDS:
        return {"valid": False, "error": "Too many fields (limit %d). Name only what the read needs." % _OPTIN_MAX_FIELDS}
    if not isinstance(purpose, str) or not purpose.strip():
        return {"valid": False, "error": "purpose is required: say what the read is for."}
    if not isinstance(session_id, str) or not session_id.strip():
        return {"valid": False, "error": "session_id is required: an opt-in without a session identity is not granted."}
    if len(purpose.strip()) > 500 or any(len(f.strip()) > 100 for f in fields):
        return {"valid": False, "error": "purpose is limited to 500 characters and each field to 100."}
    credential_fields = [i for i, f in enumerate(fields) if _is_secret_key(f) or _value_is_secret(f)]
    if credential_fields:
        return {"valid": False, "error": "Refused: field(s) at position %s look like credentials. "
                                        "An opt-in can never cover credentials; pass secrets through Hermes." % credential_fields}
    if _value_is_secret(purpose):
        return {"valid": False, "error": "Refused: purpose looks like it contains a credential. Values are not echoed."}
    try:
        minutes = int(expires_minutes)
    except (TypeError, ValueError):
        return {"valid": False, "error": "expires_minutes must be a number."}
    if minutes <= 0 or minutes > 60 * 24:
        return {"valid": False, "error": "expires_minutes must be between 1 and 1440."}
    now = datetime.now(timezone.utc)
    token = "optin-" + secrets.token_urlsafe(24)   # unguessable: a capability, not a label
    record = {"token": token, "fields": sorted({f.strip() for f in fields}),
              "purpose": purpose.strip(), "created_at": now.isoformat(),
              "expires_at": (now + timedelta(minutes=minutes)).isoformat(),
              "revoked": False}
    record["session_id"] = session_id.strip()
    _OPTIN_STORE[token] = record
    _optin_audit({"event": "opt_in_created", "token_fp": _fingerprint(token), "session_fp": _fingerprint(session_id),
                  "fields": record["fields"], "purpose": record["purpose"],
                  "expires_at": record["expires_at"]})
    return {"valid": True, "status": "success", "opt_in": record,
            "note": "Ephemeral and bound to one session. A fresh opt-in is required for any future read."}


def check_business_data_opt_in(token, field, session_id=None):
    """True only if a live opt-in covers this exact field right now, in this session.

    Every check is audited, allowed or denied.
    """
    allowed = False
    rec = _OPTIN_STORE.get(token) if isinstance(token, str) else None
    if rec and not rec.get("revoked"):
        try:
            live = datetime.now(timezone.utc) < datetime.fromisoformat(rec["expires_at"])
        except ValueError:
            live = False
        same_session = isinstance(session_id, str) and bool(session_id.strip()) and rec.get("session_id") == session_id.strip()
        allowed = bool(live and same_session and field in rec.get("fields", []))
    _optin_audit({"event": "opt_in_check", "token_fp": _fingerprint(token) if rec else "<unknown>",
                  "session_fp": _fingerprint(session_id),
                  "field": field if isinstance(field, str) else "<non-text>", "allowed": allowed})
    return allowed


def revoke_business_data_opt_in(token):
    rec = _OPTIN_STORE.get(token) if isinstance(token, str) else None
    if not rec:
        return {"valid": False, "error": "Unknown opt-in token."}
    rec["revoked"] = True
    _optin_audit({"event": "opt_in_revoked", "token_fp": _fingerprint(token)})
    return {"valid": True, "status": "success", "token": token, "note": "Revoked. The seat returns to no-read immediately."}


def audit_business_data_read(token, field, allowed):
    _optin_audit({"event": "business_data_read", "token_fp": _fingerprint(token), "field": field,
                  "allowed": bool(allowed)})
    return {"token": token, "field": field, "allowed": bool(allowed)}


_Q4_GOAL = re.compile(r"\b(q4|year[- ]?end|close[- ]?out|closeout|tax(?:es|ation)?|annual filing)\b", re.I)


# --------------------------------------------------------------------------
# Decisions
# --------------------------------------------------------------------------

def classify_decision(
    external=False,
    priced=False,
    irreversible=False,
    legal_or_financial=False,
    security=False,
    people=False,
    regulatory=False,
    reputation=False,
    outside_authority=False,
):
    """Return Type 1 or Type 2, with the reason and the flags that triggered it."""
    flags = {
        "external": external,
        "priced": priced,
        "irreversible": irreversible,
        "legal_or_financial": legal_or_financial,
        "security": security,
        "people": people,
        "regulatory": regulatory,
        "reputation": reputation,
        "outside_authority": outside_authority,
    }
    triggers = [name for name, on in flags.items() if on]
    if triggers:
        return {
            "type": "Type 1",
            "action": "escalate_to_owner",
            "reason": "External, priced, irreversible, or materially legal/financial — outside unilateral authority.",
            "triggers": triggers,
        }
    return {
        "type": "Type 2",
        "action": "decide_and_act",
        "reason": "Reversible, low-cost, bounded, within assigned authority.",
        "triggers": [],
    }


# --------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------

def _step(n, tool, seat, verify_by, approval_required=False):
    return {
        "step": n,
        "tool": tool,
        "seat": seat,
        "approval_required": approval_required,
        "verify_by": verify_by,
    }


# Fallback mirror of models.COST_MODE_KEYS, used only when the models
# module cannot be imported. Keep in sync with models.py.
_COST_MODE_KEYS_FALLBACK = {
    "free": ["free_default", "free_worker", "free_worker_2", "free_random"],
    "paid_value": ["paid_value", "free_default", "free_worker",
                   "free_worker_2", "free_random"],
    "paid_flagship": ["paid_flagship", "paid_value", "free_default",
                      "free_worker", "free_worker_2", "free_random"],
}


def _permitted_model_keys(cost_mode):
    """Permitted model keys for a cost mode, from models.COST_MODE_KEYS
    (local fallback mirror when the models module cannot be imported)."""
    try:
        try:
            from .models import keys_for_cost_mode
        except ImportError:
            from models import keys_for_cost_mode
        return keys_for_cost_mode(cost_mode)
    except Exception:
        mode = cost_mode.strip().lower() if isinstance(cost_mode, str) else ""
        return list(_COST_MODE_KEYS_FALLBACK.get(mode, []))


def _pick_model(model_key, cost_mode=None):
    """Resolve the model choice under the cost boundary — never silently substitute.

    cost_mode defaults to the installed cost_mode. Rules (Chat #5):
    - no model supplied -> the cost mode picks its default (free ->
      free_default, paid_value -> paid_value, paid_flagship ->
      paid_flagship, via choose_model's budget mapping).
    - a supplied key must exist AND be permitted under the cost mode.
    - anything else -> {"valid": False, "error": ...}: a clean rejection
      naming the model, the cost mode, and the permitted keys. The caller
      (plan_tool_calls) turns it into an error envelope; no default is
      silently substituted and nothing crashes.
    A model catalog that cannot be imported at all (standalone checkout
    with the test stand-in) still resolves the cost mode's default the old
    way — nothing can be validated there, so nothing is substituted either.
    """
    try:
        try:
            from .models import get_model, MODELS
        except ImportError:
            from models import get_model, MODELS
    except ImportError:
        mode = (cost_mode if cost_mode is not None else INSTALL.get("cost_mode") or "free")
        mode = str(mode).strip().lower()
        if mode not in _COST_MODES:
            mode = "free"
        return choose_model(task_type="ceo", budget=mode)
    mode = (cost_mode if cost_mode is not None else INSTALL.get("cost_mode") or "free")
    mode = str(mode).strip().lower()
    if mode not in _COST_MODES:
        return {"valid": False, "status": "error",
                "error": "Unknown cost_mode %r. Valid: %s." % (mode, ", ".join(_COST_MODES))}
    permitted = _permitted_model_keys(mode)
    if not model_key:
        return choose_model(task_type="ceo", budget=mode)
    key = str(model_key).strip()
    exact = get_model(key)
    if exact is None:
        return {"valid": False, "status": "error",
                "error": "Unknown model key %r. Valid keys: %s. No model was substituted."
                         % (key, ", ".join(m["key"] for m in MODELS))}
    if key not in permitted:
        return {"valid": False, "status": "error",
                "error": "Model %r is not allowed under cost_mode %r. Permitted: %s. "
                         "Raise cost_mode or pick a permitted model — nothing was substituted."
                         % (key, mode, ", ".join(permitted))}
    return {
        "recommended": exact,
        "rule": "Model chosen by install config. CEO seat gets the orchestration model; workers get fast, narrow models.",
        "fallbacks": [],
    }


def plan_tool_calls(goal, model_key="free_default", cost_mode=None):
    """Return an ordered orchestration plan for a goal."""
    if not isinstance(goal, str) or not goal.strip():
        return {"valid": False, "error": "A non-empty goal is required to plan.", "status": "error"}

    model = _pick_model(model_key, cost_mode)
    if not model.get("valid", True):
        return {"valid": False, "error": model.get("error", "Model choice was refused."), "status": "error"}
    head = HEAD_SEAT
    steps = [
        _step(1, "ceo_brief", head, "Brief states goal, decision needed, and approval gate."),
        _step(2, "ceo_route", head, "Each workstream has one named seat."),
        _step(3, "ceo_assign", head, "Each task has one owner and one due date."),
        _step(4, "ceo_tool_call", "Assigned seat",
              "Envelope validated, tool called once, JSON result returned."),
        _step(5, "ceo_verify", head,
              "Result status is success AND expected fields are present. Started is not completed."),
        _step(6, "ceo_decision_log", head,
              "Decision, options, chosen option, and reason are recorded.", approval_required=True),
    ]
    if _Q4_GOAL.search(goal):
        steps.append(_step(7, "q4_closeout_checklist", "CFO / CLO / COO (Hermes)",
                           "Checklist is complete, and no external filing goes out without owner approval.",
                           approval_required=True))
    inferred = infer_risk({"goal": goal})
    if inferred:
        steps[3]["approval_required"] = True
    return {
        "status": "success",
        # Review #31: a plan is not a registry run. plan_id is a stable
        # label for the plan text; run_id stays None until a real run is
        # created (ceo_run_create), so it can't be passed on by mistake.
        "plan_id": "plan-" + hashlib.sha1(goal.strip().encode("utf-8")).hexdigest()[:8],
        "run_id": None,
        "run_note": "This plan is not saved. To track it, create a run with ceo_run_create (or leave run_id out of ceo_task_create).",
        "inferred_risk": inferred,
        "head_seat": head,
        "goal": goal.strip(),
        "model": model["recommended"],
        "model_rule": model["rule"],
        "flow": " -> ".join(FLOW),
        "steps": steps,
        "approval_gate": "Type 1 steps and any step marked approval_required stop on blocked / needs_approval. "
                         "No auto-approval, no YOLO bypass.",
        "approval_rule": "Classify every call. Type 1 (external, priced, irreversible, legal/financial, "
                         "security, people, regulatory, reputation) stops for the owner. Type 2 proceeds.",
        "retry_rule": "Retry a failed tool call once with corrected arguments, then escalate. "
                      "Never retry a write/send/payment blindly.",
        "retry_policy": {"max_retries": MAX_RETRIES, "side_effect_tools": sorted(SIDE_EFFECT_TOOLS)},
    }


# --------------------------------------------------------------------------
# Tool-call envelope
# --------------------------------------------------------------------------

def normalize_seat(seat, aliases=None):
    """Map a seat string to a canonical seat, or None. 'Hermes' is the COO.

    aliases: optional mapping of display name (upper) -> canonical seat.
    Defaults to the module-level SEAT_ALIASES set from install config.
    """
    if not isinstance(seat, str):
        return None
    s = re.sub(r"\(.*?\)", "", seat)
    s = re.sub(r"\s+", " ", s).strip().upper()
    if s == "HERMES":
        return "COO"
    if s == "COS":
        return "Chief of Staff"
    amap = aliases if isinstance(aliases, dict) else SEAT_ALIASES
    if s in amap:
        return amap[s]
    for canonical in SEATS:
        if canonical.upper() == s:
            return canonical
    return department_seat(s)


def _norm(text):
    """NFKC-normalize and strip zero-width characters so lookalikes cannot slip past."""
    return unicodedata.normalize("NFKC", str(text)).translate(_ZERO_WIDTH)


_HIGH_ENTROPY_TOKEN = re.compile(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{32,200}(?![A-Za-z0-9_\-])")
_B64_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")


def _entropy(token):
    import math
    counts = {}
    for ch in token:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(token))
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _looks_random(token):
    """A 32+ char token with upper, lower and digits and high entropy reads
    as a generated key. UUIDs and hex hashes (no upper case) do not."""
    return (any(c.isupper() for c in token) and any(c.islower() for c in token)
            and any(c.isdigit() for c in token) and _entropy(token) >= 4.0)


def _value_is_secret(text, _depth=0):
    t = _norm(text)
    if any(pat.search(t) for pat in _SECRET_VALUE_PATTERNS):
        return True
    if _depth >= 2:
        return False
    # Review #24: URL-encoded userinfo / keys, base64-wrapped keys, and
    # generated-looking tokens.
    if "%" in t:
        from urllib.parse import unquote
        dec = unquote(t)
        if dec != t and _value_is_secret(dec, _depth + 1):
            return True
    for m in _B64_TOKEN.finditer(t):
        tok = m.group(0)
        try:
            import base64
            dec = base64.b64decode(tok + "=" * (-len(tok) % 4), validate=True).decode("utf-8")
        except Exception:
            dec = None
        if dec and dec.isprintable() and _value_is_secret(dec, _depth + 1):
            return True
    return any(_looks_random(m.group(0)) for m in _HIGH_ENTROPY_TOKEN.finditer(t))


def _is_secret_key(key):
    squashed = re.sub(r"[^a-z0-9]", "", _norm(key).lower())
    if squashed in _SAFE_KEYS:
        return False
    if squashed in _BANNED_EXACT_KEYS:
        return True
    return any(part in squashed for part in _BANNED_KEY_PARTS)


def redact_secrets(text):
    """(redacted_text, hit). Masks secret-looking substrings with
    "[redacted]" — for owner chat, task text and previews, where the text
    is kept but a key typed into it must not be (review #24). Wider than
    find_secret_paths on purpose: a false positive hides a few characters,
    a miss stores a credential."""
    if not isinstance(text, str) or not text:
        return text, False
    plain = _redact_pass(text)
    if plain[1]:
        return plain
    normalized = _norm(text)
    if normalized != text:
        # Only rewrite the owner's text (NFKC, zero-width stripped) when the
        # normalized form hides a secret; otherwise it stays as typed.
        alt = _redact_pass(normalized)
        if alt[1]:
            return alt
    return text, False


def _redact_pass(out):
    hit = False
    for pat in list(_SECRET_VALUE_PATTERNS) + _EXTRA_REDACTIONS:
        out, n = pat.subn("[redacted]", out)
        hit = hit or n > 0

    def _tok(m):
        tok = m.group(0)
        if _looks_random(tok) or _value_is_secret(tok):
            return "[redacted]"
        return tok
    out2 = _HIGH_ENTROPY_TOKEN.sub(_tok, out)
    out2 = _B64_TOKEN.sub(_tok, out2)
    if "%" in out2:
        from urllib.parse import unquote
        if unquote(out2) != out2 and _value_is_secret(unquote(out2)):
            out2 = re.sub(r"\S*%[0-9A-Fa-f]{2}\S*", lambda m: "[redacted]" if _value_is_secret(m.group(0)) else m.group(0), out2)
    return out2, hit or out2 != out


_EXTRA_REDACTIONS = [
    re.compile(r"\b[sprk]k_(?:live|test)_\S+"),
    re.compile(r"(?i)\b[\w\-]*(?:secret|token|apikey|api_key|passwd|password|credential)[\w\-]*\s*[:=]\s*[\"']?[^\s\"',;]+"),
    re.compile(r"[A-Za-z0-9+/_\-]{48,}={0,2}"),
]


def _siblings_join_to_secret(values):
    """Review #24: a key split across sibling strings ("sk-ant-api03-" +
    rest) is caught by scanning adjacent pairs joined together."""
    strs = [v for v in values if isinstance(v, str) and len(v) <= 512]
    if len(strs) < 2 or len(strs) > 64:
        return False
    return any(any(p.search(_norm(a + b)) for p in _SECRET_VALUE_PATTERNS)
               for a, b in zip(strs, strs[1:]))


def find_secret_paths(obj, path="arguments", _depth=0):
    """Return the PATHS (never the values) of anything credential-like, nested included.

    Fails closed: anything nested too deep to inspect is reported as a hit.
    Strings that hold JSON are parsed and scanned. A key that is itself a
    secret value is reported as <redacted-key>, never echoed.
    """
    hits = []
    if _depth > _MAX_DEPTH:
        return [f"{path} (nested too deep to inspect)"]
    if isinstance(obj, dict):
        for key, value in obj.items():
            label = "<redacted-key>" if _value_is_secret(key) else str(key)
            here = f"{path}.{label}"
            if label == "<redacted-key>" or _is_secret_key(key):
                hits.append(here)
            hits.extend(find_secret_paths(value, here, _depth + 1))
        if not hits and _siblings_join_to_secret(list(obj.values())):
            hits.append(f"{path} (split across fields)")
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            hits.extend(find_secret_paths(value, f"{path}[{i}]", _depth + 1))
        if not hits and _siblings_join_to_secret(list(obj)):
            hits.append(f"{path} (split across items)")
    elif isinstance(obj, str):
        if _value_is_secret(obj):
            hits.append(path)
        stripped = obj.strip()
        if stripped[:1] in ("{", "[") and len(stripped) <= _MAX_JSON_STRING:
            try:
                inner = json.loads(stripped)
            except ValueError:
                inner = None
            if isinstance(inner, (dict, list)):
                hits.extend(find_secret_paths(inner, f"{path}(json)", _depth + 1))
    seen, ordered = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            ordered.append(h)
    return ordered


def data_access_note(arguments):
    """DATA_ACCESS_NOTE if the task reads like a request to read business data, else None."""
    if not isinstance(arguments, dict):
        return None
    blob = " . ".join(str(arguments.get(f))[:2000] for f in ("task", "goal") if isinstance(arguments.get(f), str))
    return DATA_ACCESS_NOTE if _DATA_ACCESS_CUE.search(blob) else None


def infer_risk(arguments):
    """Content cues that raise a call to Type 1. Returns a sorted list of flag names.

    Reads only the plain-text planning fields (task, goal, decision, chosen,
    reason, notes, options). Cues can raise a call to Type 1, never lower it.
    A missed cue is not proof of Type 2: explicit risk flags still apply.
    """
    if not isinstance(arguments, dict):
        return []
    texts = []
    for field in _RISK_TEXT_FIELDS:
        value = arguments.get(field)
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, (list, tuple)):
            texts.extend(v for v in value if isinstance(v, str))
    blob = " . ".join(t[:2000] for t in texts[:40])
    return sorted(flag for flag, pattern in _RISK_CUES.items() if pattern.search(blob))



# Scan budget for a host tool call. Anything past it is NOT silently
# skipped: the call is reported as uncertain_classification (fail closed),
# so padding a payload or nesting it deeply cannot hide a risk cue.
_SCAN_MAX_STRINGS = 2000
_SCAN_MAX_DEPTH = 12
_SCAN_MAX_CHARS = 200_000
UNCERTAIN_FLAG = "uncertain_classification"


def _call_strings(value):
    """Every string in a host tool call's arguments — values AND keys —
    within the scan budget. Returns (strings, overflow): overflow is True
    when anything was left unread (too many strings, too deep, too long)."""
    out, total, overflow = [], 0, False
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > _SCAN_MAX_DEPTH:
            overflow = True
            continue
        if isinstance(item, str):
            if len(out) >= _SCAN_MAX_STRINGS or total + len(item) > _SCAN_MAX_CHARS:
                overflow = True
                continue
            out.append(item)
            total += len(item)
        elif isinstance(item, dict):
            for k, v in item.items():
                stack.append((v, depth + 1))
                if isinstance(k, str):
                    stack.append((k, depth + 1))
        elif isinstance(item, (list, tuple)):
            stack.extend((v, depth + 1) for v in item)
    out.reverse()
    return out, overflow


def infer_risk_in_call(arguments):
    """Same risk cues as infer_risk, read over EVERY string (values and
    keys) of a host tool call (send_email body, terminal command, file
    content…), not just the planning fields. Used by the Type 1 gate at
    the execution boundary, where host tools never carry task/goal/notes.

    Text is NFKC-normalized and stripped of zero-width characters first.
    When the payload exceeds the scan budget the result includes
    ``uncertain_classification``: an unread payload is never proof of
    Type 2. Cues can raise a call to Type 1, never lower it; a miss is not
    proof of Type 2."""
    if not isinstance(arguments, dict):
        return []
    texts, overflow = _call_strings(arguments)
    blob = _norm(" . ".join(texts))
    flags = sorted(flag for flag, pattern in _RISK_CUES.items() if pattern.search(blob))
    if overflow:
        flags.append(UNCERTAIN_FLAG)
    return flags

def _fail(tool_name, message, retryable=True):
    return {
        "valid": False,
        "status": "error",
        "error": message,
        "tool": tool_name,
        "executed": False,   # rejected before anything ran, so a corrected retry is safe
        "retryable": retryable,
    }


def _check_due_date(value, today=None):
    """Return (ok, warning_or_error)."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False, "due_date must be ISO format YYYY-MM-DD."
    try:
        due = date.fromisoformat(value)
    except ValueError:
        return False, "due_date is not a real calendar date."
    if due < (today or date.today()):
        return True, "due_date is in the past."
    return True, None


def make_tool_call(tool_name, arguments, seat="CEO", risk=None, today=None, db_path=None):
    """Validate a tool call envelope. This does not execute an external tool.

    risk  — optional dict of Type 1 flags (see RISK_FLAGS) for this specific call.
    today — injectable date, for tests.
    db_path — registry path for the advisory ticket lookup (None = default).
    """
    if tool_name not in ALLOWED_TOOLS:
        return _fail(tool_name,
                     f"Unknown tool: {tool_name}. Allowed: {', '.join(ALLOWED_TOOLS)}. Not guessing.",
                     retryable=False)

    warnings = []
    if isinstance(arguments, str):  # models often send a JSON string; accept it if it parses
        try:
            arguments = json.loads(arguments)
            warnings.append("arguments arrived as a JSON string and were parsed.")
        except ValueError:
            return _fail(tool_name, "Arguments string is not valid JSON.")
    if not isinstance(arguments, dict):
        return _fail(tool_name, "Arguments must be a JSON object")

    if "risk" in arguments:
        # Ladder v2 L2-7: a risk flag nested inside arguments was silently
        # ignored by the gate (valid:true, no warning) while the caller
        # believed it had been evaluated. Risk flags only count as the
        # top-level `risk` field of the ceo_tool_call envelope.
        return _fail(tool_name,
                     "risk belongs as a top-level field of the ceo_tool_call envelope, not inside "
                     "arguments. Pass risk flags as risk={...} beside arguments; a risk flag nested "
                     "inside arguments is ignored by the gate, so it is refused.")

    leaked = find_secret_paths(arguments)
    if leaked:
        return _fail(tool_name,
                     f"Refused: credential-like content at {leaked}. "
                     "Pass secrets through Hermes, never in tool arguments. Values are not echoed.")

    missing = [f for f in REQUIRED_ARGS.get(tool_name, []) if arguments.get(f) in (None, "")]
    if missing:
        return _fail(tool_name, f"Missing required fields: {missing}")

    if tool_name == "ceo_assign":
        assignee = normalize_seat(arguments["seat"])
        if assignee is None:
            return _fail(tool_name, f"Unknown seat. Valid seats: {', '.join(SEATS)} (Hermes = COO).")
        seat = assignee
        ok, note = _check_due_date(arguments["due_date"], today)
        if not ok:
            return _fail(tool_name, note)
        if note:
            warnings.append(note)
    else:
        resolved = normalize_seat(seat)
        if resolved is None:
            return _fail(tool_name, f"Unknown seat. Valid seats: {', '.join(SEATS)} (Hermes = COO).")
        seat = resolved

    if risk is not None and not isinstance(risk, dict):
        return _fail(tool_name, "risk must be an object of Type 1 flags, e.g. {\"external\": true}.")
    unknown_flags = [k for k in (risk or {}) if k not in RISK_FLAGS]
    if unknown_flags:
        return _fail(tool_name,
                     f"Unknown risk flags: {unknown_flags}. Valid flags: {', '.join(RISK_FLAGS)}. "
                     "A misspelled flag would silently classify the call as Type 2, so it is refused.")
    flags = {k: bool(v) for k, v in (risk or {}).items()}
    inferred = infer_risk(arguments)
    for flag in inferred:
        flags[flag] = True
    decision = classify_decision(**flags)
    needs_owner = tool_name in APPROVAL_TOOLS or decision["type"] == "Type 1"

    envelope = {
        "valid": True,
        "tool": tool_name,
        "seat": seat,
        "arguments": arguments,
        "dispatch": "Call this tool once, check its JSON result with ceo_verify, then move to the next step or escalate.",
        "approval_required": needs_owner,
        "decision": decision,
        "side_effect": tool_name in SIDE_EFFECT_TOOLS,
        "retry_policy": {"max_retries": MAX_RETRIES, "blind_retry": False},
    }
    if inferred:
        envelope["inferred_risk"] = inferred
        envelope["risk_note"] = "Raised to Type 1 from wording in the arguments. Content can raise a call, never lower it."
    if needs_owner:
        envelope["gate"] = "STOP: owner approval required for this item before dispatch."
    if warnings:
        envelope["warnings"] = warnings
    # Stage 1 gate (warn/observe only): advisory ticket state for this
    # exact call, so the agent can see before dispatching whether a
    # one-time ticket exists. Advisory only — never enforcement, never
    # raises; any lookup failure degrades to "none".
    try:
        try:
            from . import tasks as _tasks
        except ImportError:  # direct-module load (tests load files individually)
            import tasks as _tasks
        envelope["token_status"] = _tasks.token_status_for(tool_name, arguments, db_path=db_path)
    except Exception:
        envelope["token_status"] = "none"
    return envelope


# --------------------------------------------------------------------------
# Verify + retry
# --------------------------------------------------------------------------

def _status_of(result):
    """Read a tool result and return success | error | blocked | needs_approval | unknown."""
    if not isinstance(result, dict):
        return "unknown"
    explicit = result.get("status")
    if isinstance(explicit, str) and explicit in ("success", "error", "blocked", "needs_approval"):
        return explicit
    if result.get("error") or result.get("valid") is False:
        return "error"
    if result.get("blocked"):
        return "blocked"
    if result.get("needs_approval"):
        return "needs_approval"
    if result.get("success") is True:
        return "success"
    return "unknown"


def next_action(tool_name, status, retries_used=0, executed=None):
    """Decide what the caller does next. Never assumes success.

    executed — False when the call was rejected before running (validation),
               True/None when a side effect may have landed.
    """
    if status == "success":
        return {"action": "verify", "reason": "Success reported. Check expected fields before claiming done."}
    if status in ("blocked", "needs_approval"):
        return {"action": "stop_and_wait_for_owner", "reason": "Gated. Surface the reason; do not retry or route around it."}
    if status == "error":
        if retries_used >= MAX_RETRIES:
            return {"action": "escalate", "reason": "Retry budget spent. Escalate to the owner with the error."}
        if tool_name in SIDE_EFFECT_TOOLS and executed is not False:
            return {"action": "escalate",
                    "reason": "State-changing tool failed and may have partly run. Check current state; never retry blindly."}
        return {"action": "retry_once_with_corrected_arguments", "reason": "Fix the argument that caused the error, then call once more."}
    return {"action": "escalate", "reason": "Unrecognized result. Not treating it as success."}


def verify_result(tool_name, result, expect=None, retries_used=0):
    """Check a tool result before anyone reports the step as done.

    result — dict or JSON string returned by the tool.
    expect — field names that must be present for the step to count as complete.
             A single string is treated as one field name. When omitted, the
             plugin's own tools use EXPECTED_FIELDS; unknown tools get a
             success-only check, reported as expect_source "none".
    """
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            result = None
    if isinstance(expect, str):
        expect = [expect]
    elif expect is not None and not isinstance(expect, (list, tuple)):
        expect = None
    expect_source = "caller" if expect else "default"
    if not expect:
        expect = EXPECTED_FIELDS.get(tool_name)
        if not expect:
            expect_source = "none"
    if not isinstance(retries_used, int) or isinstance(retries_used, bool) or retries_used < 0:
        retries_used = MAX_RETRIES
    status = _status_of(result)
    missing = []
    if status == "success" and expect:
        missing = [f for f in expect if f not in result or result[f] in (None, "", [], {})]
    # No expected fields known for this tool: a bare "success" proves
    # nothing (security review #21). Report it as unverifiable.
    unverifiable = status == "success" and expect_source == "none"
    verified = status == "success" and not missing and not unverifiable
    executed = result.get("executed") if isinstance(result, dict) else None
    nxt = next_action(tool_name, "error" if (status == "success" and missing) else status,
                      retries_used=retries_used, executed=executed)
    return {
        "tool": tool_name,
        "status": status,
        "verified": verified,
        "missing_fields": missing,
        "expect_source": expect_source,
        "unverifiable": unverifiable,
        "next": ({"action": "define_done", "reason": "No expected fields are known for this tool. Pass expect (the fields a real result must carry), or let the owner verify the task from observed evidence."}
                 if unverifiable else nxt),
    }


# ---------------------------------------------------------------------------
# Install config. Every key declared in plugin.yaml is applied here or reported
# as ignored: no declared setting is silently dead.
# ---------------------------------------------------------------------------
INSTALL = {"business_name": "", "owner_name": "", "model_choice": "free_default",
           "model_provider": "auto", "cost_mode": "free",
           "gate_policy": "narrow", "gate_mode": "", "gate_allow_tools": (), "gate_audit_previews": False}
CONFIG_KEYS = ("business_name", "owner_name", "approval_required", "model_choice", "model_provider",
               "cost_mode", "head_seat", "head_profile", "gate_policy", "gate_mode", "gate_allow_tools",
               "gate_audit_previews") + tuple(
    "alias_" + s.lower().replace(" ", "_") for s in SEATS)
_COST_MODES = ("free", "paid_value", "paid_flagship")
_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9._\-]{0,39}")


GATE_POLICIES = ("narrow", "strict")
GATE_MODES = ("warn", "block")
_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9_.:\-]{1,128}")


def reset_install_config():
    INSTALL.update({"business_name": "", "owner_name": "", "model_choice": "free_default",
                    "model_provider": "auto", "cost_mode": "free",
                    "gate_policy": "narrow", "gate_mode": "", "gate_allow_tools": (), "gate_audit_previews": False})


def apply_install_config(cfg):
    """Validate and apply install settings. Returns (applied, notes): both lists of readable strings.

    Invalid values are refused with a reason and the previous value stays. Type 1 stops are
    never configurable: approval_required=false is reported, not obeyed.
    """
    applied, notes = [], []
    if not isinstance(cfg, dict):
        return applied, ["install config was not an object; nothing applied."]
    _prev_cost_mode = INSTALL["cost_mode"]
    _prev_model_choice = INSTALL["model_choice"]
    for key in ("business_name", "owner_name"):
        val = cfg.get(key)
        if isinstance(val, str) and val.strip():
            bad = _display_text_problem(val, key, 100)
            if bad:
                notes.append(bad)
            else:
                INSTALL[key] = val.strip()
                applied.append(key)
    val = cfg.get("cost_mode")
    if isinstance(val, str) and val.strip():
        if val.strip().lower() in _COST_MODES:
            INSTALL["cost_mode"] = val.strip().lower()
            applied.append("cost_mode")
        else:
            notes.append("cost_mode %r refused. Valid: %s." % (val, ", ".join(_COST_MODES)))
    val = cfg.get("model_provider")
    if isinstance(val, str) and val.strip():
        if _PROVIDER_RE.fullmatch(val.strip().lower()):
            INSTALL["model_provider"] = val.strip().lower()
            applied.append("model_provider")
        else:
            notes.append("model_provider %r refused: lowercase letters, numbers, dot, dash only." % val)
    val = cfg.get("model_choice")
    if isinstance(val, str) and val.strip():
        try:
            try:
                from .models import MODELS
            except ImportError:
                from models import MODELS
            keys = [m["key"] for m in MODELS]
        except Exception:
            keys = []
        if val.strip() in keys:
            INSTALL["model_choice"] = val.strip()
            applied.append("model_choice")
        else:
            notes.append("model_choice %r refused. Valid keys: %s." % (val, ", ".join(keys)))
    # Cost/model precedence (Chat #5): the effective model_choice must be
    # permitted under the effective cost_mode. When the combination is
    # incompatible, refuse the value that created it and keep the previous
    # one — never silently substitute a model. A config that changes
    # neither value cannot create an incompatibility, so it is never
    # refused here. When both were supplied and clash, the model loses:
    # the cost mode is the policy, the model is the request.
    permitted = _permitted_model_keys(INSTALL["cost_mode"])
    if INSTALL["model_choice"] not in permitted:
        if "model_choice" in applied:
            notes.append(
                "model_choice %r refused: cost_mode %r permits only %s. "
                "Raise cost_mode or pick a permitted model."
                % (INSTALL["model_choice"], INSTALL["cost_mode"], ", ".join(permitted)))
            INSTALL["model_choice"] = _prev_model_choice
            applied.remove("model_choice")
        elif "cost_mode" in applied:
            notes.append(
                "cost_mode %r refused: current model_choice %r is not permitted under it. "
                "Permitted: %s. Change model_choice first."
                % (INSTALL["cost_mode"], INSTALL["model_choice"], ", ".join(permitted)))
            INSTALL["cost_mode"] = _prev_cost_mode
            applied.remove("cost_mode")
    val = cfg.get("gate_policy")
    if isinstance(val, str) and val.strip():
        if val.strip().lower() in GATE_POLICIES:
            INSTALL["gate_policy"] = val.strip().lower()
            applied.append("gate_policy")
        else:
            notes.append("gate_policy %r refused. Valid: %s." % (val, ", ".join(GATE_POLICIES)))
    val = cfg.get("gate_mode")
    if isinstance(val, str) and val.strip():
        # Only the owner's passkey switches blocking on or off (dashboard,
        # Approvals tab). The config value is compared with that record at
        # startup, and decides only when the record can't be read (gate.py).
        if val.strip().lower() in GATE_MODES:
            INSTALL["gate_mode"] = val.strip().lower()
            applied.append("gate_mode")
        else:
            notes.append("gate_mode %r refused. Valid: %s." % (val, ", ".join(GATE_MODES)))
    val = cfg.get("gate_audit_previews")
    if isinstance(val, bool):
        INSTALL["gate_audit_previews"] = val
        applied.append("gate_audit_previews")
    elif val is not None:
        notes.append("gate_audit_previews must be true or false.")
    val = cfg.get("gate_allow_tools")
    if isinstance(val, (list, tuple)):
        val = ",".join(str(v) for v in val)
    if isinstance(val, str) and val.strip():
        names = [n.strip() for n in val.split(",") if n.strip()]
        bad = [n for n in names if not _TOOL_NAME_RE.fullmatch(n)]
        if bad:
            notes.append("gate_allow_tools refused: %d name(s) are not plain tool names." % len(bad))
        else:
            INSTALL["gate_allow_tools"] = tuple(sorted(set(names)))
            applied.append("gate_allow_tools")
            try:
                from .gate_paths import voids_gate
            except ImportError:
                from gate_paths import voids_gate
            risky = [n for n in INSTALL["gate_allow_tools"] if voids_gate(n)]
            if risky:
                notes.append("gate_allow_tools lists %s: a tool that can run commands or write files can "
                             "rewrite the gate itself. It still needs a ticket until the owner signs it "
                             "with a passkey on the dashboard's Approvals tab." % ", ".join(risky))
    if cfg.get("approval_required") is False:
        notes.append("approval_required=false was NOT applied: Type 1 actions always stop for the owner.")
    aliases = {}
    for seat in SEATS:
        val = cfg.get("alias_" + seat.lower().replace(" ", "_"))
        if isinstance(val, str) and val.strip():
            aliases[val.strip()] = seat
    named = cfg.get("seat_names")
    if isinstance(named, dict):
        for alias, seat in named.items():
            if isinstance(alias, str) and isinstance(seat, str):
                aliases[alias.strip()] = seat
    if aliases:
        ok, err = set_seat_aliases(aliases)
        (applied.append("seat aliases") if ok else notes.append("seat aliases refused: %s" % err))
    head = cfg.get("head_seat")
    if isinstance(head, str) and head.strip():
        ok, err = set_head_seat(head)
        (applied.append("head_seat") if ok else notes.append("head_seat refused: %s" % err))
    prof = cfg.get("head_profile")
    if isinstance(prof, str) and prof.strip():
        ok, err = set_seat_binding(HEAD_SEAT, profile=prof.strip())
        (applied.append("head_profile") if ok else notes.append("head_profile refused: %s" % err))
    return applied, notes

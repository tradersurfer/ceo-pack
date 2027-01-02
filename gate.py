"""Type 1 approval gate: warn mode (default) and block mode (Stage 2).

Warn mode is NOT enforcement. The pre_tool_call hook observes every tool
call, matches it against minted approval tickets, and writes what it WOULD
have stopped to the gate_audit table. It never blocks and never spends a
ticket.

Block mode is on only while the newest passkey-signed ``mode`` record says
``block`` (signed_settings, blocking). A config value can't switch it on or
off. In block mode a Type 1 call runs only by spending a ticket the owner's
passkey signed for exactly that call, once. Any other Type 1 call is
stopped: the agent gets one plain message, and the call becomes a request
the owner can approve on the dashboard. The policy is always ``strict``.

Fail closed: in block mode, a call the gate can't decide is stopped with a
message that says what broke. The hook itself never raises.

Argument VALUES are never logged here, only SHA-256 hashes of the canonical
arguments (tasks.py). A request for the owner holds the same redacted
preview every approval shows.
"""

import contextvars
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

try:
    from . import tasks as _tasks
    from . import gate_paths as _paths
    from . import plain_words as _plain
    from . import action_kinds as _kinds
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks
    import gate_paths as _paths
    import plain_words as _plain
    import action_kinds as _kinds


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _audit(
    decision: str,
    tool_name: Optional[str],
    args_hash: Optional[str],
    session_id: Optional[str],
    db_path: Optional[str],
    task_id: Optional[str] = None,
    token_id: Optional[str] = None,
    approved_by: Optional[str] = None,
    reason: Optional[str] = None,
    args_preview: Optional[str] = None,
    passkey: Optional[str] = None,
    mode: str = "warn",
) -> None:
    """Best-effort audit write; never raises (log_gate_decision already
    swallows its own errors)."""
    _tasks.log_gate_decision(
        decision=decision, tool_name=tool_name, args_hash=args_hash,
        args_preview=args_preview, passkey=passkey,
        task_id=task_id, token_id=token_id, approved_by=approved_by,
        actor="gate", session_id=session_id, reason=reason, mode=mode,
        db_path=db_path,
    )


# Hermes core tools that can change something outside the conversation
# (toolsets.py _HERMES_CORE_TOOLS). Stage 1 OBSERVES unflagged calls to
# these — it never classifies them Type 1 on the name alone (the owner's
# answer #2: narrow net; widen only if the watch shows real misses).
#
# delegate_task (runs a subagent, possibly in another seat's profile),
# skill_manage and memory (persistent instructions for future sessions),
# browser_vault (credentials), manage_connections (integrations) and the
# paid generators change state or spend money, so they are watched too
# (security review #18) — they were previously filed as read-only and
# left no audit row at all.
_EFFECT_CAPABLE_CORE_TOOLS = frozenset({
    "terminal", "process_manage", "write_file", "patch", "execute_code",
    "browser_exec", "browser_cdp", "computer_use", "cronjob_manage",
    "delegate_task", "skill_manage", "memory", "browser_vault",
    "manage_connections", "image_generate", "text_to_speech",
})
# Core tools that only read, plan, or talk to the user.
_READ_ONLY_CORE_TOOLS = frozenset({
    "web_search", "web_extract", "read_file", "search_files",
    "vision_analyze", "skills_list", "skill_view",
    "browser_dialog", "todo_list", "session_search", "clarify",
})

# This plugin's own tools, by exact name (plugin.yaml provides_tools).
# Only these are exempt as "planning, not execution": a prefix test would
# also exempt any other plugin's or MCP server's tool named ceo_*.
_OWN_TOOLS = frozenset({
    "ceo_brief", "ceo_assign", "ceo_decision_log", "ceo_route",
    "q4_closeout_checklist", "ceo_orchestrate", "ceo_choose_model",
    "ceo_tool_call", "ceo_verify", "ceo_closeout_checklist",
    "ceo_daily_check", "ceo_performance_check", "ceo_status_check",
    "ceo_roster", "ceo_task_create", "ceo_task_status", "ceo_task_list",
    "ceo_task_assign", "ceo_task_complete", "ceo_run_create",
    "ceo_run_status", "ceo_board_plan", "ceo_board_start", "ceo_goal_draft",
})


def _orch():
    try:
        from . import orchestration as _o
    except ImportError:  # direct-module load (tests load files individually)
        import orchestration as _o
    return _o


def _is_type1(tool_name: str, args: Any) -> bool:
    """Narrow net (the owner's answer #2), applied at the execution boundary:

    - the plugin's own approval / side-effect tools are Type 1;
    - the plugin's other ceo_* tools plan, validate or record — they are
      not execution, so their goal text does not make them Type 1
      (otherwise "plan a $50k wire" in ceo_brief reads as a wire);
    - every other tool is Type 1 when a risk cue appears in ANY of its
      argument strings (infer_risk_in_call) — host tools never carry the
      planning fields infer_risk reads, so the old check saw nothing.

    No name-only rule for host tools in Stage 1. A classification failure
    raises and becomes a hook_error decision upstream.

    A call that names one of the gate's own files is Type 1 too (gate_paths)."""
    return _classify(tool_name, args)[0] or _protected(tool_name, args) is not None


def _protected(tool_name: str, args: Any, db_path: Optional[str] = None) -> Optional[str]:
    """Stage 2 part 2: does this call name a file that controls the gate?
    CEO Pack's own tools only plan and record, so their text never counts."""
    if tool_name in _OWN_TOOLS:
        return None
    return _paths.protected_hit(tool_name, args, db_path)


# ---------- Settings the owner signed with a passkey (Stage 2 part 2) ----------
#
# What this process has already seen signed, per registry. An agent that
# deletes the newest record, or swaps the passkey list, can't roll the gate
# back while the gate runs. A restart forgets this (known limit).
_SEEN: dict = {}
_SEEN_LOCK = threading.Lock()


def signed_settings(db_path: Optional[str] = None) -> dict:
    """{"mode": None | "warn" | "block", "allow": frozenset, "state":
    "ok" | "unreadable" | "rolled_back", "origin": the dashboard address the
    mode was signed on}. Never raises.

    When the registry can't be read, or its signed records went backwards,
    the last mode this process saw stands and no shell / file-write tool is
    allow-listed: both answers are the stricter one."""
    try:
        key = str(_tasks._resolve_db_path(db_path))
    except Exception:
        key = str(db_path)
    with _SEEN_LOCK:
        seen = _SEEN.get(key)
        try:
            cur = _tasks.signed_gate_settings(db_path)
        except FileNotFoundError:
            # No registry yet (or it was deleted): nothing signed to read.
            cur = {"mode": None, "mode_seq": 0, "mode_origin": None, "allow": [], "allow_seq": 0, "root": None}
        except Exception:
            return {"mode": seen["mode"] if seen else None, "allow": frozenset(), "state": "unreadable",
                    "origin": seen["mode_origin"] if seen else None}
        if seen and ((seen["root"] and cur["root"] != seen["root"])
                     or cur["mode_seq"] < seen["mode_seq"] or cur["allow_seq"] < seen["allow_seq"]):
            first, seen["reported"] = not seen.get("reported"), True
            result = {"mode": seen["mode"], "allow": frozenset(), "state": "rolled_back",
                      "origin": seen["mode_origin"]}
        else:
            first = False
            _SEEN[key] = dict(cur, reported=False)
            result = {"mode": cur["mode"], "allow": frozenset(cur["allow"]), "state": "ok",
                      "origin": cur["mode_origin"]}
    if first:
        logger.warning("CEO Pack gate: the signed safety settings went backwards; keeping the last ones seen.")
        _audit(decision="settings_rolled_back", tool_name=None, args_hash=None, session_id=None,
               reason="signed_settings_missing", db_path=db_path)
    return result


def _config(name: str) -> Any:
    try:
        return _orch().INSTALL.get(name)
    except Exception:
        return None


def blocking(signed: dict) -> bool:
    """Is block mode on? The passkey-signed record decides. Config counts
    only when that record can't be read and this process never saw one:
    then a config that asks for both strict and block is obeyed."""
    if signed.get("mode") is None and signed.get("state") == "unreadable":
        return _config("gate_mode") == "block" and _config("gate_policy") == "strict"
    return signed.get("mode") == "block"


def dashboard_link(signed: dict) -> str:
    """Where the owner approves: the address the blocking switch was signed
    on, because that's where their passkey works."""
    return "%s/ceo-pack#approvals" % (signed.get("origin") or "http://localhost:9119").rstrip("/")


# Hermes signs one browser tab in at a time, at the address its link names, so
# the page above asks for a sign-in unless it's opened in that tab.
SIGN_IN_HINT = ("If the page asks you to open Hermes from your terminal, run hermes dashboard, and in the link it "
                "prints change 127.0.0.1 to localhost before you open it.")


def check_config_mode(db_path: Optional[str] = None) -> None:
    """Startup: say so when config and the signed record disagree. The
    signed record always wins. Never raises."""
    try:
        signed = signed_settings(db_path)
        mode, strict = _config("gate_mode"), _config("gate_policy") == "strict"
        if signed["mode"] == "block":
            decision = "gate_mode_mismatch"
            reason = "config_says_warn" if mode == "warn" else None if strict else "config_says_narrow"
            text = "the config disagrees with the blocking you signed with your passkey; blocking stays on"
        else:
            decision = "gate_mode_refused"
            reason = None if mode != "block" else "needs_passkey_switch" if strict else "needs_strict_policy"
            text = ("gate_mode: block also needs gate_policy: strict" if not strict else
                    "gate_mode: block needs your passkey: switch blocking on at the dashboard's Approvals tab")
            text += "; the gate only warns"
        if reason:
            logger.warning("CEO Pack gate: %s (%s).", text, reason)
            _audit(decision=decision, tool_name=None, args_hash=None, session_id=None, reason=reason,
                   db_path=db_path, mode="block" if signed["mode"] == "block" else "warn")
    except Exception:
        logger.exception("CEO Pack gate: could not compare the config with the signed settings")


def _classify(tool_name: str, args: Any) -> tuple:
    """(is_type1, uncertain). uncertain is True when the argument scan
    could not read the whole payload — that counts as Type 1 (fail
    closed), reported as uncertain_classification."""
    is_type1, uncertain, _why = _classify_ex(tool_name, args)
    return is_type1, uncertain


def _policy(signed: Optional[dict] = None) -> str:
    # Signed block mode means strict: editing gate_policy can't loosen it.
    if signed and signed.get("mode") == "block":
        return "strict"
    try:
        p = _orch().INSTALL.get("gate_policy", "narrow")
    except Exception:
        return "narrow"
    return p if p in ("narrow", "strict") else "narrow"


def _listed(tool_name: str) -> bool:
    try:
        return tool_name in set(_orch().INSTALL.get("gate_allow_tools") or ())
    except Exception:
        return False


def _strict_type1(tool_name: str, signed: Optional[dict] = None) -> bool:
    """Strict policy (security review #15): default-deny. Any tool that
    can change something — effect-capable core tools and every connector,
    MCP or unknown tool — is Type 1 unless the owner listed it in
    gate_allow_tools. Read-only core tools and CEO Pack's own tools stay
    Type 2. A call with no tool name can't be judged, so it is Type 1.

    Stage 2 part 2: a shell or file-write tool also needs the owner's
    passkey on the list (``signed["allow"]``); config alone isn't enough.
    A low-risk tool needs only the passkey (_signed_low_risk)."""
    if _policy(signed) != "strict":
        return False
    if not tool_name:
        return True
    if _watch_reason(tool_name) is None:
        return False
    if not _listed(tool_name):
        return True
    return _paths.voids_gate(tool_name) and tool_name not in (signed or {}).get("allow", ())


def _signed_low_risk(tool_name: str, signed: Optional[dict]) -> bool:
    """A low-risk tool the owner's passkey let run without asking
    (dashboard, Low-risk actions). The name is checked again here, so a
    signature for anything else opens nothing."""
    return tool_name in (signed or {}).get("allow", ()) and _kinds.low_risk(tool_name)


def _classify_ex(tool_name: str, args: Any, signed: Optional[dict] = None) -> tuple:
    """(is_type1, uncertain, why). why is None when a risk cue or the tool
    itself decided; else ``strict_policy``, ``financial_record`` or ``money``."""
    o = _orch()
    if tool_name in o.APPROVAL_TOOLS or tool_name in o.SIDE_EFFECT_TOOLS:
        return True, False, None
    if tool_name in _OWN_TOOLS:
        return False, False, None
    flags = o.infer_risk_in_call(args)
    uncertain = getattr(o, "UNCERTAIN_FLAG", None) in flags
    kind = _kinds.action_kind(tool_name, args)
    if _signed_low_risk(tool_name, signed) and not uncertain and kind is None:
        # The words in a picture's prompt or a saved note ("launch", "pay")
        # don't make it a launch or a payment.
        return False, False, None
    if flags:
        return True, uncertain, None
    if kind == _kinds.FINANCIAL:
        return True, False, "financial_record"
    if _strict_type1(tool_name, signed):
        return True, False, "strict_policy"
    if kind and _policy(signed) == "strict":
        return True, False, "money"   # listed, but money always needs its own OK
    return False, False, None


def _watch_reason(tool_name: str) -> Optional[str]:
    """For a call the net did NOT flag: is it one the owner should be
    able to review for misses? Returns the observation reason or None."""
    if not tool_name or tool_name in _OWN_TOOLS or tool_name in _READ_ONLY_CORE_TOOLS:
        return None
    if tool_name in _EFFECT_CAPABLE_CORE_TOOLS:
        return "unflagged_effect_tool"
    return "unflagged_unknown_tool"   # connector / MCP / other plugin tool


def _no_token_reason(tool_name: str, args_hash: Optional[str], db_path: Optional[str],
                     seats=None) -> str:
    """Why a Type 1 call has no live ticket: the exact ticket was spent /
    expired / revoked, the call changed after approval, or there never
    was one. A read failure here degrades to no_token (the registry
    error case is handled before this runs)."""
    try:
        rows = _tasks.list_tokens_for_tool(tool_name, db_path, seats=seats)
    except Exception:
        return "no_token"
    now = datetime.now(timezone.utc).isoformat()
    live_other = False
    for row in rows:
        if row.get("args_hash") == args_hash:
            if row.get("used_at"):
                return "token_used"
            if row.get("status") == "revoked":
                return "token_revoked"
            if not _tasks.token_row_is_live(row, now):
                return "token_expired"
            # Live and exact, yet find_live_token skipped it: its signature
            # does not check out (review #14).
            state = _tasks.ticket_signature_state(row, db_path)
            if state != "ok":
                return {"no_key": "token_unverifiable", "unsigned": "token_unsigned"}.get(state, "token_forged")
        elif row.get("status") == "live" and not row.get("used_at"):
            if _tasks.token_row_is_live(row, now) and _tasks.ticket_signature_state(row, db_path) == "ok":
                live_other = True
    if live_other:
        return "modified_arguments"
    return "no_token"


def _preview(tool_name: str, args: Any) -> Optional[str]:
    """Redacted preview for reviewable audit rows (review #23), only when
    the owner turned on gate_audit_previews. Never raises."""
    try:
        if not _orch().INSTALL.get("gate_audit_previews"):
            return None
        return _tasks.action_preview(tool_name, args)
    except Exception:
        return None


def _type2(tool_name: str, args: Any, args_hash: Optional[str], session_id: Optional[str],
           db_path: Optional[str], mode: str) -> dict:
    """The call isn't Type 1. Watch data: an unflagged call to a tool that
    can change things gets an "observed" row (tool + args hash + session,
    never the arguments), so the owner can judge whether the net missed a
    real Type 1 call. Observation only."""
    watch = _watch_reason(tool_name)
    if watch:
        _audit(decision="observed", tool_name=tool_name, args_hash=args_hash,
               session_id=session_id, reason=watch, db_path=db_path,
               args_preview=_preview(tool_name, args), mode=mode)
    return {"decision": "type2", "reason": watch, "token_id": None, "task_id": None, "mode": mode}


def _stop_reason(tool_name: str, args_hash: Optional[str], db_path: Optional[str], seats,
                 protected, uncertain: bool, why: Optional[str]) -> str:
    """Why a Type 1 call with no usable ticket stops."""
    reason = _no_token_reason(tool_name, args_hash, db_path, seats)
    if reason != "no_token":
        return reason
    if protected:
        return "protected_path"
    if uncertain:
        return "uncertain_classification"
    if why == "strict_policy" and tool_name and _listed(tool_name):
        return "allow_list_unsigned"
    return why or reason


def _decide(tool_name: Any, args: Any, session_id: Optional[str], db_path: Optional[str],
            signed: dict) -> dict:
    """The §4 decision order (warn mode). May raise on registry /
    classification errors; decide_pre_tool_call turns those into
    hook_error decisions."""
    tool_name = tool_name if isinstance(tool_name, str) else ""
    args_hash = _tasks.canonical_args_hash(args) if isinstance(args, dict) else None

    # Step 1: exact ticket match first — a live ticket for this exact
    # call would allow it. Stage 1 does NOT consume it.
    registry_error = False
    token = None
    # Review #29: in seats mode a seat profile only matches its own seat's
    # tickets (the head seat's profile matches all).
    seats = _tasks.caller_seats(db_path)
    # Stage 2 part 2: does the call name one of the gate's own files?
    protected = _protected(tool_name, args, db_path)
    if args_hash is not None and tool_name:
        try:
            token = _tasks.find_live_token(tool_name, args_hash, db_path=db_path, seats=seats)
        except Exception:
            registry_error = True
    passkey = None
    if token is not None:
        # Stage 2 part 1: record whether the owner's passkey signed this
        # ticket (ok | none | invalid).
        try:
            passkey = _tasks.ticket_passkey_state(token, db_path)
        except Exception:
            passkey = "invalid"
        if protected and passkey != "ok":
            # Only the owner's passkey covers a change to the gate's own files.
            _audit(decision="would_block", tool_name=tool_name, args_hash=args_hash,
                   task_id=token.get("task_id"), token_id=token.get("token_id"),
                   approved_by=token.get("approved_by"), session_id=session_id,
                   reason="passkey_required", db_path=db_path, passkey=passkey)
            return {"decision": "would_block", "reason": "passkey_required",
                    "token_id": token.get("token_id"), "task_id": token.get("task_id"),
                    "mode": "warn", "passkey": passkey, "protected": protected}
        # Review #19: single use, bound to the session of the first match.
        # Stage 1 records the binding and reports what Stage 2 would do.
        try:
            use = _tasks.note_token_match(token.get("token_id"), session_id, db_path=db_path)
        except Exception:
            use = "first"   # cannot record the use: report the match as before
        if use in ("repeat", "other_session"):
            reason = "token_used" if use == "repeat" else "token_session_mismatch"
            _audit(decision="would_block", tool_name=tool_name, args_hash=args_hash,
                   task_id=token.get("task_id"), token_id=token.get("token_id"),
                   approved_by=token.get("approved_by"), session_id=session_id,
                   reason=reason, db_path=db_path, passkey=passkey)
            return {"decision": "would_block", "reason": reason, "token_id": token.get("token_id"),
                    "task_id": token.get("task_id"), "mode": "warn", "passkey": passkey}
        _audit(decision="would_allow", tool_name=tool_name, args_hash=args_hash,
               task_id=token.get("task_id"), token_id=token.get("token_id"),
               approved_by=token.get("approved_by"), session_id=session_id,
               reason="token_match", db_path=db_path, passkey=passkey)
        return {"decision": "would_allow", "reason": "token_match",
                "token_id": token.get("token_id"), "task_id": token.get("task_id"),
                "mode": "warn", "passkey": passkey}

    # Step 2: Type 1 or not (narrow net; an unreadable payload is Type 1).
    is_type1, uncertain, why = _classify_ex(tool_name, args, signed)
    if not is_type1 and not protected:
        return _type2(tool_name, args, args_hash, session_id, db_path, "warn")

    # Step 3: Type 1 with no ticket and an unreadable registry. No audit
    # row can be written either (the audit table lives in the registry),
    # so the decision itself carries the reason and the host log carries it.
    if registry_error:
        logger.warning(
            "CEO Pack gate: registry unreadable for %s; would block (warn mode).",
            tool_name,
        )
        return {"decision": "would_block", "reason": "registry_unavailable",
                "token_id": None, "task_id": None, "mode": "warn", "protected": protected}

    # Step 4: Type 1, registry readable, no live ticket — name the reason.
    reason = _stop_reason(tool_name, args_hash, db_path, seats, protected, uncertain, why)
    _audit(decision="would_block", tool_name=tool_name, args_hash=args_hash,
           session_id=session_id, reason=reason, db_path=db_path,
           args_preview=_preview(tool_name, args))
    return {"decision": "would_block", "reason": reason, "token_id": None,
            "task_id": None, "mode": "warn", "protected": protected}


# ---------- Block mode (Stage 2, part 3) ----------
#
# Nonces of the passkey approvals this process already spent -> when the
# approval expires. Resetting a spent ticket in the registry doesn't revive
# it while the gate runs; after a restart its short expiry bounds the risk.
_SPENT: dict = {}
_SPENT_LOCK = threading.Lock()


def _spend(token: dict, session_id: Optional[str], db_path: Optional[str], seats) -> Optional[str]:
    """Spend one passkey-signed ticket for the call about to run. Returns
    None when it was spent, or the reason it can't be."""
    pl = json.loads(token["passkey_payload"])   # signature already checked
    now = _now()
    ends = datetime.fromisoformat(pl["issued_at"]) + timedelta(minutes=_tasks.BLOCK_TTL_MINUTES)
    if now >= ends:
        return "token_expired"   # e.g. a 30-minute approval from warn mode
    with _SPENT_LOCK:
        for nonce in [n for n, end in _SPENT.items() if end <= now]:
            del _SPENT[nonce]
        if pl["nonce"] in _SPENT:
            return "token_used"
        _SPENT[pl["nonce"]] = ends
    spent = False
    try:
        spent = _tasks.consume_token(token["token_id"], session_id, db_path=db_path, seats=seats)
    finally:
        if not spent:   # still another session's to use, or already spent in the registry
            with _SPENT_LOCK:
                _SPENT.pop(pl["nonce"], None)
    if spent:
        return None
    sess = str(session_id)[:200] if session_id else ""
    return "token_session_mismatch" if token.get("bound_session") not in (None, sess) else "token_used"


def _decide_block(tool_name: Any, args: Any, session_id: Optional[str], db_path: Optional[str],
                  signed: dict) -> dict:
    """Block mode's decision: ``type2``, ``allowed`` (a ticket was spent) or
    ``blocked``. May raise; decide_pre_tool_call then blocks."""
    tool_name = tool_name if isinstance(tool_name, str) else ""
    args_hash = _tasks.canonical_args_hash(args) if isinstance(args, dict) else None
    seats = _tasks.caller_seats(db_path)
    protected = _protected(tool_name, args, db_path)
    # CEO Pack's own tools plan and record; the action itself is a host tool.
    is_type1, uncertain, why = (False, False, None) if tool_name in _OWN_TOOLS \
        else _classify_ex(tool_name, args, signed)
    if not is_type1 and not protected:
        return _type2(tool_name, args, args_hash, session_id, db_path, "block")

    def done(decision, reason, token=None, passkey=None):
        token = token or {}
        _audit(decision=decision, tool_name=tool_name, args_hash=args_hash, task_id=token.get("task_id"),
               token_id=token.get("token_id"), approved_by=token.get("approved_by"), session_id=session_id,
               reason=reason, db_path=db_path, passkey=passkey, mode="block",
               args_preview=_preview(tool_name, args) if decision == "blocked" else None)
        return {"decision": decision, "reason": reason, "token_id": token.get("token_id"),
                "task_id": token.get("task_id"), "mode": "block", "passkey": passkey,
                "protected": protected, "seats": seats}

    if signed["state"] != "ok":
        # The passkey list may have been swapped along with the settings, so
        # no ticket can be trusted until the owner has looked.
        return done("blocked", "settings_unverifiable")
    if args_hash is None or not tool_name:
        return done("blocked", "uncertain_classification")
    try:
        tokens = _tasks.find_live_tokens(tool_name, args_hash, db_path=db_path, seats=seats)
    except Exception:
        logger.warning("CEO Pack gate: registry unreadable for %s; blocked.", tool_name)
        return done("blocked", "registry_unavailable")
    failed = None
    for token in tokens:
        state = _tasks.ticket_passkey_state(token, db_path)
        if state != "ok":
            bad = "passkey_required"
        elif json.loads(token["passkey_payload"]).get("preview_sha256") != \
                _tasks.preview_hash(_tasks.action_preview(tool_name, args)):
            bad = "preview_mismatch"   # the owner read something else than this call
        else:
            bad = _spend(token, session_id, db_path, seats)
        if bad is None:
            return done("allowed", "token_match", token, state)
        if failed is None or failed[0] == "passkey_required":
            failed = (bad, token, state)
    if failed:
        return done("blocked", *failed)
    return done("blocked", _stop_reason(tool_name, args_hash, db_path, seats, protected, uncertain, why))


# ---------- What the agent and the owner read ----------

_NOTIFIER: Optional[Callable[[str], Any]] = None


def set_notifier(fn: Optional[Callable[[str], Any]]) -> None:
    """How to post a note in the chat this call belongs to (register())."""
    global _NOTIFIER
    _NOTIFIER = fn


def _tell_owner(text: str) -> None:
    """Best effort, on its own thread: a slow chat must not hold up the gate
    (the host treats a slow hook as broken)."""
    fn = _NOTIFIER
    if fn is None:
        return

    def post():
        try:
            fn(text)
        except Exception:
            logger.debug("CEO Pack gate: chat note not sent", exc_info=True)
    threading.Thread(target=contextvars.copy_context().run, args=(post,), daemon=True).start()


_BROKEN = {
    "settings_unverifiable": "myCEO Pack can't confirm the owner's signed safety settings, so it paused this to be "
                             "safe. Tell the owner: something changed or locked myCEO Pack's task board file. Check "
                             "your passkeys on the dashboard's Approvals tab, then restart Hermes.",
    "registry_unavailable": "myCEO Pack can't read its task board, so it can't check for the owner's OK. Tell the "
                            "owner: try again in a minute. If it keeps happening, restart Hermes.",
    "hook_error": "myCEO Pack's safety check hit a problem, so it paused this to be safe. Tell the owner: Restart "
                  "Hermes. If it keeps happening, look for \"CEO Pack gate\" in the Hermes log.",
}


def _describe(tool_name: str, args: Any) -> str:
    preview = json.loads(_tasks.action_preview(tool_name, args) or "null")
    if not isinstance(preview, dict):
        return "an action it can't show"
    text = _kinds.headline(preview["tool"], preview["arguments"]) or \
        " ".join(_plain.plain_action(preview["tool"], preview["arguments"]).split()).rstrip(".")
    return text if len(text) <= 300 else text[:297] + "..."


def _block_message(out: dict, tool_name: Any, args: Any, db_path: Optional[str], signed: dict) -> str:
    """The one message the agent gets. No code, ticket id or link."""
    if out.get("reason") in _BROKEN:
        return "Paused: " + _BROKEN[out["reason"]]
    seats = out.get("seats")
    if seats is not None and not seats:
        return ("Paused: this needs the owner's OK, but this agent isn't linked to a seat, so nothing it asks for "
                "can be approved. Tell the owner to link it on the dashboard's Team tab.")
    try:
        what = _describe(tool_name, args)
        seat = sorted(seats)[0] if seats else _orch().get_head_seat()
        state = _tasks.request_gate_approval(tool_name, args, seat, what, seats, db_path=db_path)["state"]
    except Exception:
        logger.exception("CEO Pack gate: could not record the request for %s", tool_name)
        return ("Paused: this needs the owner's OK, and myCEO Pack couldn't record the request. Try the same call "
                "again in a minute.")
    if state == "asked":
        tip = ("\nDon't want to be asked about this kind of thing? Tick it under Low-risk actions on the same page."
               if _kinds.low_risk(tool_name) else "")
        _tell_owner("myCEO Pack paused something that needs your OK: %s.\nApprove or reject it with your passkey: %s\n%s%s"
                    % (what, dashboard_link(signed), SIGN_IN_HINT, tip))
        money = " A yes in chat doesn't count for this one." if _kinds.money_kind(tool_name, args) else ""
        return ("Paused: this needs the owner's OK. I've asked for approval of: %s.%s Wait for approval, then try the "
                "same call again." % (what, money))
    return "Paused: " + {
        "waiting": "this needs the owner's OK, and it's already waiting for them: %s. Wait for approval, then try "
                   "the same call again." % what,
        "rejected": "the owner said no to this: %s. Don't try it again; ask them what they'd like instead." % what,
        "full": "too many requests are already waiting for the owner. Stop and wait until they've answered some.",
    }.get(state, "this needs the owner's OK, but the call can't be recorded exactly, so it can't be approved. Try it "
                 "with simpler arguments.")


def stage2_outcome(decision: Any) -> str:
    """What block mode does with a decision: ``allow`` only for a matched
    ticket or a call that isn't Type 1. Everything else, including an
    internal error or a decision this code doesn't know, is ``block``."""
    return "allow" if decision in ("would_allow", "allowed", "type2") else "block"


def decide_pre_tool_call(
    tool_name: Any,
    args: Any,
    session_id: Optional[str] = None,
    db_path: Optional[str] = None,
    signed: Optional[dict] = None,
) -> dict:
    """Decide one tool call and write the matching gate_audit row.

    Returns {"decision", "reason", "token_id", "task_id", "mode", "stage2"}.
    In warn mode the decision is what the gate WOULD do (would_allow |
    would_block | type2) and nothing is spent. In block mode it is what
    happens (allowed | blocked | type2), and ``allowed`` has spent the
    ticket. ``stage2`` is block mode's answer: "allow" or "block".

    Never raises: any internal error becomes a ``hook_error`` decision,
    whose ``stage2`` is "block" (fail closed)."""
    signed = signed or signed_settings(db_path)
    block = blocking(signed)
    try:
        out = (_decide_block if block else _decide)(tool_name, args, session_id, db_path, signed)
        out["stage2"] = stage2_outcome(out.get("decision"))
        return out
    except Exception:
        logger.exception("CEO Pack gate: could not decide %s; %s.", tool_name,
                         "blocked" if block else "would block (warn mode)")
        mode = "block" if block else "warn"
        try:
            _audit(decision="hook_error",
                   tool_name=tool_name if isinstance(tool_name, str) else None,
                   args_hash=None, session_id=session_id,
                   reason="hook_error", db_path=db_path, mode=mode)
        except Exception:
            pass
        return {"decision": "hook_error", "reason": "hook_error",
                "token_id": None, "task_id": None, "mode": mode, "stage2": "block"}


def _on_pre_tool_call(tool_name: str = "", args: Any = None, session_id: Optional[str] = None,
                      **kwargs) -> Optional[dict]:
    """pre_tool_call hook. Returns None to let the call run, or Hermes'
    ``{"action": "block", "message": ...}``. Warn mode always returns None.
    Never raises."""
    signed = signed_settings()
    out = decide_pre_tool_call(tool_name, args, session_id=session_id, signed=signed)
    if out["mode"] != "block":
        return None
    if out["stage2"] == "allow":
        if out["decision"] == "allowed":
            try:
                _tasks.gate_request_started(out["task_id"], _tasks.current_profile())
            except Exception:
                logger.debug("CEO Pack gate: request not marked as running", exc_info=True)
        return None
    return {"action": "block", "message": _block_message(out, tool_name, args, None, signed)}

"""Type 1 approval gate — Stage 1 (warn/observe only).

Warn mode is NOT enforcement. The pre_tool_call hook observes every tool
call, matches it against minted approval tickets, and writes what it
WOULD have stopped to the gate_audit table. It always returns None
(allow) and never consumes a ticket. Stage 2 will return the block
directive here, behind an explicit config switch; until then, nothing
in this module can stop a call, and warn mode is never described as
enforcement.

Stage 2 is being built in parts (docs/SECURITY.md), still warn-only: calls
that name the gate's own files are Type 1 (gate_paths.py), the settings
that could switch the gate off count only when a passkey signed them
(signed_settings), and every decision says what block mode would do
(``stage2``).

The hook must never raise: the host ignores a raising hook, so every
failure path here ends in None (Stage 2 will return block on internal
error instead — fail closed — but Stage 1 cannot block, so it logs
hook_error and allows).

Argument VALUES are never stored or logged here — only SHA-256 hashes
of the canonical arguments, computed in tasks.py.
"""

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from . import tasks as _tasks
    from . import gate_paths as _paths
except ImportError:  # direct-module load (tests load files individually)
    import tasks as _tasks
    import gate_paths as _paths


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
) -> None:
    """Best-effort audit write; never raises (log_gate_decision already
    swallows its own errors)."""
    _tasks.log_gate_decision(
        decision=decision, tool_name=tool_name, args_hash=args_hash,
        args_preview=args_preview, passkey=passkey,
        task_id=task_id, token_id=token_id, approved_by=approved_by,
        actor="gate", session_id=session_id, reason=reason, mode="warn",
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
    "ok" | "unreadable" | "rolled_back"}. Never raises.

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
            cur = {"mode": None, "mode_seq": 0, "allow": [], "allow_seq": 0, "root": None}
        except Exception:
            return {"mode": seen["mode"] if seen else None, "allow": frozenset(), "state": "unreadable"}
        if seen and ((seen["root"] and cur["root"] != seen["root"])
                     or cur["mode_seq"] < seen["mode_seq"] or cur["allow_seq"] < seen["allow_seq"]):
            first, seen["reported"] = not seen.get("reported"), True
            result = {"mode": seen["mode"], "allow": frozenset(), "state": "rolled_back"}
        else:
            first = False
            _SEEN[key] = dict(cur, reported=False)
            result = {"mode": cur["mode"], "allow": frozenset(cur["allow"]), "state": "ok"}
    if first:
        logger.warning("CEO Pack gate: the signed safety settings went backwards; keeping the last ones seen.")
        _audit(decision="settings_rolled_back", tool_name=None, args_hash=None, session_id=None,
               reason="signed_settings_missing", db_path=db_path)
    return result


def _classify(tool_name: str, args: Any) -> tuple:
    """(is_type1, uncertain). uncertain is True when the argument scan
    could not read the whole payload — that counts as Type 1 (fail
    closed), reported as uncertain_classification."""
    is_type1, uncertain, _strict = _classify_ex(tool_name, args)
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
    passkey on the list (``signed["allow"]``); config alone isn't enough."""
    if _policy(signed) != "strict":
        return False
    if not tool_name:
        return True
    if _watch_reason(tool_name) is None:
        return False
    if not _listed(tool_name):
        return True
    return _paths.voids_gate(tool_name) and tool_name not in (signed or {}).get("allow", ())


def _classify_ex(tool_name: str, args: Any, signed: Optional[dict] = None) -> tuple:
    """(is_type1, uncertain, strict_hit)."""
    o = _orch()
    if tool_name in o.APPROVAL_TOOLS or tool_name in o.SIDE_EFFECT_TOOLS:
        return True, False, False
    if tool_name in _OWN_TOOLS:
        return False, False, False
    flags = o.infer_risk_in_call(args)
    uncertain = getattr(o, "UNCERTAIN_FLAG", None) in flags
    if flags:
        return True, uncertain, False
    if _strict_type1(tool_name, signed):
        return True, False, True
    return False, False, False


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


def _decide(tool_name: Any, args: Any, session_id: Optional[str], db_path: Optional[str]) -> dict:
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
    signed = signed_settings(db_path)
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
    is_type1, uncertain, strict_hit = _classify_ex(tool_name, args, signed)
    if not is_type1 and not protected:
        # Watch data for answer #2: an unflagged call to a tool that can
        # change things gets an "observed" row (tool + args hash + session,
        # never the arguments) so the owner can open that session and judge
        # whether the net missed a real Type 1 call. Observation only.
        watch = _watch_reason(tool_name)
        if watch:
            _audit(decision="observed", tool_name=tool_name, args_hash=args_hash,
                   session_id=session_id, reason=watch, db_path=db_path,
                   args_preview=_preview(tool_name, args))
        return {"decision": "type2", "reason": watch, "token_id": None,
                "task_id": None, "mode": "warn"}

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
    reason = _no_token_reason(tool_name, args_hash, db_path, seats)
    if protected and reason == "no_token":
        reason = "protected_path"
    elif uncertain and reason == "no_token":
        reason = "uncertain_classification"
    elif strict_hit and reason == "no_token" and tool_name and _listed(tool_name):
        reason = "allow_list_unsigned"
    elif strict_hit and reason == "no_token":
        reason = "strict_policy"
    _audit(decision="would_block", tool_name=tool_name, args_hash=args_hash,
           session_id=session_id, reason=reason, db_path=db_path,
           args_preview=_preview(tool_name, args))
    return {"decision": "would_block", "reason": reason, "token_id": None,
            "task_id": None, "mode": "warn", "protected": protected}


def stage2_outcome(decision: Any) -> str:
    """What block mode does with a decision: ``allow`` only for a matched
    ticket or a call that isn't Type 1. Everything else, including an
    internal error or a decision this code doesn't know, is ``block``."""
    return "allow" if decision in ("would_allow", "type2") else "block"


def decide_pre_tool_call(
    tool_name: Any,
    args: Any,
    session_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict:
    """Decide what the gate WOULD do for one tool call (Stage 1).

    Returns {"decision": "would_allow" | "would_block" | "type2" |
    "hook_error", "reason": ..., "token_id": ..., "task_id": ...,
    "mode": "warn", "stage2": "allow" | "block"} and writes the matching
    gate_audit row when the registry can be written. ``stage2`` is what
    block mode would do. Never raises: any internal error becomes a
    hook_error decision (logged best-effort), ``stage2`` "block" (fail
    closed), and the call proceeds — warn mode cannot block.
    """
    try:
        out = _decide(tool_name, args, session_id, db_path)
        out["stage2"] = stage2_outcome(out.get("decision"))
        return out
    except Exception:
        logger.exception("CEO Pack gate: could not decide %s; would block (warn mode).", tool_name)
        # The host ignores a raising hook, so the hook must never raise.
        # Stage 1: log hook_error (best effort) and allow. Stage 2 will
        # return {"action": "block", ...} here instead (fail closed).
        try:
            _audit(decision="hook_error",
                   tool_name=tool_name if isinstance(tool_name, str) else None,
                   args_hash=None, session_id=session_id,
                   reason="hook_error", db_path=db_path)
        except Exception:
            pass
        return {"decision": "hook_error", "reason": "hook_error",
                "token_id": None, "task_id": None, "mode": "warn", "stage2": "block"}


def _on_pre_tool_call(tool_name: str = "", args: Any = None, session_id: Optional[str] = None, **kwargs) -> None:
    """pre_tool_call hook, Stage 1 (warn/observe only).

    Runs the gate decision, writes the audit row, and ALWAYS returns
    None: warn mode observes, it never blocks and never consumes a
    ticket. The host ignores a raising hook, so every failure path
    here ends in None (Stage 2 will return the block directive here
    instead, including on internal error — see decide_pre_tool_call).
    """
    try:
        decide_pre_tool_call(tool_name, args, session_id=session_id)
    except Exception:
        # decide_pre_tool_call never raises by contract; this is belt
        # and braces. Never let the hook raise.
        logger.exception("CEO Pack gate: pre_tool_call failed for %s", tool_name)
    return None

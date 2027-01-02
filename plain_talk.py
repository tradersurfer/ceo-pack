"""Plain talk and voice (v0.7): run CEO Pack from ordinary words.

The owner shouldn't have to type a slash command, or even say "CEO Pack".
Hermes' ``pre_llm_call`` hook hands every user turn, typed or spoken, to the
plugin before the model sees it. This module reads that text with plain
phrase rules (stdlib only, no model call, no network) and, when the words
read like one of CEO Pack's jobs, returns a short note that Hermes adds to
that turn: which CEO Pack tool fits and how to call it.

Rules:
- Nothing is added when CEO Pack is off, when the turn is a slash command
  (the command handles it), or when no rule matches. Ordinary chat costs
  no tokens.
- At most two hints per turn, most specific first.
- The note never approves anything. Owner-only steps (approving a Type 1
  task, verifying work) stay owner-only, and a "yes" said in chat is not an
  approval; the note says so whenever an approval word shows up.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional, Tuple

_SEATS = r"(?:ceo|cfo|coo|cto|cmo|clo|cro|chief of staff|hermes)"
# v0.7.0 department names, spoken or typed: myFinance, "my finance", "finance",
# "the finance team". Same seats as above.
_DEPTS = r"(?:my ?)?(?:ceo|finance|ops|operations|marketing|tech|technology|legal|sales|revenue|rev)(?: team| department| dept)?"
_WHO = r"(?:" + _SEATS + r"|" + _DEPTS + r")"

# (tool, what the owner is asking for, patterns). Order matters: the first
# rules are the most specific, so they win when two would match.
_RULES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("ceo_board_start", "put a run's work on the Hermes Kanban board", (
        r"\b(?:put|move|send)\b.{0,30}\b(?:on|onto|to)\b.{0,12}\b(?:kanban|the board)\b",
        r"\bkanban\b.{0,20}\b(?:cards?|board)\b",
    )),
    ("ceo_task_ask_again", "putting failed work back in front of the owner for approval", (
        r"\bask me again\b",
        r"\b(?:put|send|bring)\b.{0,25}\bback\b.{0,12}\b(?:to|for|in front of) (?:me|my (?:approval|ok|yes))\b",
        r"\b(?:try|run|do)\b.{0,25}\bagain\b.{0,30}\b(?:my|need) (?:approval|ok|yes)\b",
    )),
    ("q4_closeout_checklist", "a year-end closeout checklist", (
        r"\byear[- ]end\b.{0,25}\b(?:close|closeout|close[- ]out|checklist)\b",
        r"\b(?:close|closeout|close[- ]out)\b.{0,20}\b(?:the year|year[- ]end|end of (?:the )?year|q4)\b",
        r"\bq4\b.{0,15}\b(?:close|closeout|close[- ]out|checklist)\b",
    )),
    ("ceo_closeout_checklist", "a quarter or month closeout checklist", (
        r"\b(?:close|closeout|close[- ]out)\b.{0,20}\b(?:q[123]|quarter|month|the books)\b",
        r"\b(?:q[123]|quarterly|monthly|month[- ]end)\b.{0,15}\b(?:close|closeout|close[- ]out|checklist)\b",
    )),
    ("ceo_daily_check", "today's business check (shipped, stuck, waiting on approval)", (
        r"\b(?:daily|morning|end[- ]of[- ](?:the[- ])?day|eod|today'?s)\b.{0,12}\b(?:checks?|check[- ]in|review|rundown|recap)\b",
        r"\bwhat(?:'s| is| got| was)\b.{0,12}\b(?:stuck|shipped|blocked|late|overdue|due today)\b",
        r"\b(?:daily|morning|today'?s|end[- ]of[- ]day|eod)\b.{0,8}\bbrief(?:ing)?\b",
        r"\bbrief(?:ing)?\b.{0,10}\b(?:for|of) today\b",
        r"\bhow did (?:we|the team|the business) do today\b",
        r"\bceo check\b",
    )),
    ("ceo_business_review", "a review of how the work is going over a week, month or quarter", (
        r"\b(?:weekly|monthly|quarterly|business)\b.{0,12}\b(?:review|recap|report|scorecard)\b",
        r"\bhow (?:did|are) (?:we|the team|the business) (?:do|doing)\b.{0,12}\b(?:this|last|the past) (?:week|month|quarter|year)\b",
        r"\bhow(?:'s| is) (?:the )?business (?:doing|going)\b",
        r"\bwhat(?:'s| is) (?:slowing us down|holding us up|the bottleneck|taking so long)\b",
        r"\bwho(?:'s| is) (?:overloaded|swamped|falling behind)\b",
        r"\bwhere (?:is|are|did) (?:the |our |my )?time (?:going|go)\b",
    )),
    ("ceo_decisions", "looking up a decision already made", (
        r"\bwhat did we (?:decide|agree|choose|pick)\b",
        r"\b(?:did we|have we)\b.{0,12}\b(?:decide|decided|agree|agreed)\b",
        r"\b(?:show|list|find|look up|check)\b.{0,12}\b(?:decisions|decision log)\b",
        r"\bwhy did we (?:decide|choose|pick|go with)\b",
    )),
    ("ceo_performance_check", "a performance check on a seat or person", (
        r"\bperformance\b.{0,10}\b(?:check|review)\b",
        r"\bhow(?:'s| is| are)\b.{0,25}\b" + _WHO + r"\b.{0,15}\b(?:doing|performing)\b",
    )),
    ("ceo_decision_log", "logging a business decision", (
        r"\b(?:log|record|note|write down)\b.{0,15}\b(?:that we|we|the|a|this|our)?\s*(?:decided|decision)\b",
        r"\bwe(?:'ve| have)? (?:decided|agreed|chose|picked)\b",
        r"\bdecision log\b",
    )),
    ("ceo_task_create", "adding a task to the board", (
        r"\b(?:add|create|make|open|put in)\b.{0,6}\b(?:a |an |new )?task\b",
        r"\bnew task\b",
    )),
    ("ceo_task_list", "listing the open tasks", (
        r"\b(?:show|list|what(?:'s| is| are))\b.{0,15}\b(?:my |our |the |open )?(?:tasks|to[- ]dos|board)\b",
        r"\bwhat(?:'s| is) on (?:my|our|the) (?:plate|board|list)\b",
    )),
    ("ceo_status_check", "the status of a task, assignment, brief or decision", (
        r"\b(?:status|update) (?:of|on)\b",
        r"\bwhere (?:are we|do we stand|is)\b.{0,10}\b(?:on|with)\b",
    )),
    ("ceo_route", "working out which seat should own a job", (
        r"\bwho should\b.{0,15}\b(?:own|handle|take|do|run|lead)\b",
        r"\bwhich (?:seat|exec|executive|role)\b",
    )),
    ("ceo_assign", "giving a job one owner and one due date", (
        r"\b(?:assign|give|hand|delegate|send|pass)\b.{0,30}\bto (?:the )?" + _WHO + r"\b",
        r"\bput (?:the )?" + _WHO + r" on\b",
        r"\bhave (?:the )?" + _WHO + r"\b.{0,8}\b(?:handle|own|take|do)\b",
        r"\b(?:ask|tell|get) (?:the )?" + _DEPTS + r"\b.{0,4}\b(?:to|for|about|if)\b",
    )),
    ("ceo_roster", "the C-suite roster (every seat and who fills it)", (
        r"\b(?:show|who(?:'s| is))\b.{0,12}\b(?:on )?(?:my|our|the) (?:c[- ]?suite|roster|team|seats)\b",
        r"\bwho(?:'s| is) in (?:each|every) seat\b",
    )),
    ("ceo_choose_model", "picking the model for a job", (
        r"\b(?:which|what|best) (?:ai )?model\b.{0,25}\b(?:should|use|for|pick)\b",
    )),
    ("ceo_brief", "a short executive brief", (
        r"\bbrief me\b",
        r"\b(?:write|draft|give me|prep|prepare)\b.{0,8}\b(?:a |an |the )?(?:exec(?:utive)? )?brief\b",
        r"\bdecision memo\b",
    )),
    ("ceo_goal_draft", "turning a goal into seat tasks the owner confirms (/goal-confirm)", (
        r"\b(?:turn|break|split|make)\b.{0,25}\b(?:goal|objective)\b.{0,15}\b(?:into|in to)\b.{0,12}\b(?:tasks|jobs|steps|to-?dos)\b",
        r"\b(?:turn|break|split)\b.{0,12}\b(?:this|it|that)\b.{0,6}\b(?:into|in to)\b.{0,8}\b(?:tasks|jobs|to-?dos)\b",
        r"\bdraft (?:the |a )?tasks? for\b",
    )),
    ("ceo_orchestrate", "planning a goal end to end (brief, route, assign, verify)", (
        r"\b(?:plan|map out|organi[sz]e|run|coordinate)\b.{0,6}\b(?:my|our|the|a|this)\b.{0,30}\b(?:launch|campaign|week|month|quarter|project|rollout|promo|event|hire|opening|move|pricing)\b",
        r"\b(?:help me|let'?s) plan\b",
        r"\bgame plan\b",
        r"\bbreak (?:this|it|that) down\b",
        r"\bwhat needs to happen\b",
        r"\bget the (?:team|c[- ]?suite) on\b",
    )),
]

_COMPILED = [(tool, label, tuple(re.compile(p, re.IGNORECASE) for p in pats))
             for tool, label, pats in _RULES]

_APPROVAL_WORDS = re.compile(
    r"\b(?:approve[ds]?|approval|sign off|green[- ]light|go ahead and (?:send|pay|post|publish)|verify|verified)\b",
    re.IGNORECASE,
)

# Words that can lead to a payment or purchase. "pay attention" and "in order" don't.
_MONEY_WORDS = re.compile(
    r"\b(?:pay(?!\s+(?:attention|heed))|paying|payments?|buy|buying|purchase|refund|wire|checkout|check\s+out|reorder|"
    r"order\s+(?:some|more|another|the|an?|us|me|\d+|two|three|four|five)|send\b.{0,30}?\$\s?\d|transfer\b.{0,30}?\d|"
    r"venmo|zelle)\b",
    re.IGNORECASE,
)

MAX_HINTS = 2
_MAX_SCAN = 2000   # long pastes: only the start can be an ask


def _text_of(user_message) -> str:
    """The turn's text. Multimodal turns arrive as a list of parts."""
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        parts = []
        for part in user_message:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        return " ".join(parts)
    if isinstance(user_message, dict):
        return str(user_message.get("content") or user_message.get("text") or "")
    return ""


def match(text: str) -> List[Tuple[str, str]]:
    """Return up to MAX_HINTS (tool, label) pairs the words read like."""
    text = (text or "")[:_MAX_SCAN]
    found: List[Tuple[str, str]] = []
    for tool, label, pats in _COMPILED:
        if any(p.search(text) for p in pats):
            found.append((tool, label))
            if len(found) >= MAX_HINTS:
                break
    return found


def _payment_note(blocking: bool) -> str:
    try:
        from .action_kinds import payment_note
    except ImportError:
        from action_kinds import payment_note
    return "myCEO Pack: " + payment_note(blocking)


def build_context(user_message, is_on: bool = True, blocking: bool = False) -> Optional[str]:
    """The note Hermes adds to this turn, or None to add nothing."""
    if not is_on:
        return None
    text = _text_of(user_message).strip()
    if not text or text.startswith("/"):
        return None
    hits = match(text)
    money = _payment_note(blocking) if _MONEY_WORDS.search(text[:_MAX_SCAN]) else None
    if not hits:
        return money
    lines = ["myCEO Pack (plain talk): the owner's words read like a request for "
             + "; or ".join(f"{label} (`{tool}`)" for tool, label in hits) + "."]
    lines.append(
        "If that's what they mean, use that myCEO Pack tool now. They don't need to type a "
        "command or say \"myCEO Pack\". Work out the inputs from their words and ask one short "
        "question only if something required is missing. If it isn't what they mean, ignore this note."
    )
    if _APPROVAL_WORDS.search(text):
        lines.append(
            "Approval stays with the owner: a Type 1 task is approved only with /task-approve or "
            "in the dashboard, and work becomes verified only with /task-verify. A yes in chat, "
            "typed or spoken, approves nothing; tell them where to do it. A goal draft becomes tasks "
            "only with /goal-confirm or the dashboard's Confirm button, and cards only with /board-confirm. A logged "
            "decision gets its yes or no only with /decide."
        )
    if money:
        lines.append(money)
    return "\n".join(lines)


def tools_named(hints: Iterable[Tuple[str, str]]) -> List[str]:
    return [tool for tool, _ in hints]

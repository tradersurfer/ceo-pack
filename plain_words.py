"""Actions in plain words, for the approval card, chat and the gate's
blocked-call message. Stdlib only."""

import re

# v0.7: the owner reads every action in plain words, never a tool name or
# JSON. Values still show exactly as recorded (secrets already hidden).
_ACTION_VERBS = {"update", "create", "add", "delete", "remove", "send", "pay", "post", "publish", "cancel",
                 "change", "set", "issue", "refund", "transfer", "book", "buy", "order", "sign", "submit", "share",
                 "email", "charge", "approve", "close", "open", "start", "stop", "run", "schedule", "invite",
                 "upload", "move", "edit"}
_MONEY_VERBS = {"pay", "charge", "refund", "transfer"}
HIDDEN = "[redacted]"


def _plain_words(name):
    text = re.sub(r"^mcp__[^_]+__", "", str(name or ""))
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return " ".join(re.sub(r"[_\-.]+", " ", text).split()).lower()


_COMMAND_TOOLS = {"terminal", "shell", "bash", "run command", "execute command", "execute code", "code execution",
                  "run code", "python"}


def action_verb_phrase(tool):
    words = _plain_words(tool).split()
    if not words:
        return "Do something"
    if " ".join(words) in _COMMAND_TOOLS:
        return "Run this on the computer"
    if words[0] in _ACTION_VERBS:
        phrase = " ".join(words)
    elif len(words) > 1 and words[-1] in _ACTION_VERBS:
        verb, rest = words[-1], " ".join(words[:-1])
        phrase = verb + (" through " if verb in _MONEY_VERBS else " the ") + rest
    else:
        phrase = "use " + " ".join(words)
    return phrase[0].upper() + phrase[1:]


def _plain_value(v):
    if v == HIDDEN:
        return "(hidden)"
    if v is True:
        return "yes"
    if v is False:
        return "no"
    if v is None or v == "":
        return "(blank)"
    if isinstance(v, list):
        return ", ".join(_plain_value(x) for x in v)
    if isinstance(v, dict):
        return ", ".join("%s %s" % (_plain_words(k), _plain_value(x)) for k, x in v.items())
    return str(v)


def plain_action(tool, args):
    """'price_list_update', {'change': '+5%', 'tier': 'wholesale'} ->
    'Update the price list: change +5%; tier wholesale.'"""
    head = action_verb_phrase(tool)
    if not isinstance(args, dict) or not args:
        return head + "."
    return head + ": " + "; ".join("%s %s" % (_plain_words(k), _plain_value(v)) for k, v in args.items()) + "."

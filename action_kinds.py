"""What kind of action is this? The one place with the rules for spotting
purchases, payments, financial records and low-risk actions, and the one rule
for what counts as the owner's yes to a payment. Stdlib only.

Everything here reads a call's name and arguments. It can't see what a call
will really do, so a miss never makes a call safe: under ``strict`` anything
that can change something asks anyway (gate.py).

Nothing is guessed. A detail the call doesn't give is shown as "not given".
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional
from urllib.parse import unquote, urlsplit

try:
    from . import plain_words as _plain
except ImportError:  # direct-module load (tests load files individually)
    import plain_words as _plain

PURCHASE, PAYMENT, FINANCIAL = "purchase", "payment", "financial_data"
NOT_GIVEN = "not given"

# The one payment rule. The skills carry it word for word (a test checks),
# and plain_talk.py adds the half that applies to the turn.
PAYMENT_RULE = ("For a payment or purchase, show the owner who gets the money, what it's for and the exact total first. "
                "When blocking is on, only the owner's passkey on the dashboard approves it; a yes in chat doesn't count. "
                "When blocking is off, wait for the owner's own direct yes in this chat to that exact payment. "
                "A vague, earlier or passed-on yes never counts.")


def payment_note(blocking: bool) -> str:
    """The half of PAYMENT_RULE that applies now, for the agent."""
    if blocking:
        return ("If this turn leads to a payment or purchase: a yes in chat doesn't count for it, because blocking is on. "
                "Make the exact call once. myCEO Pack pauses it and asks the owner, who approves it with their passkey "
                "on the dashboard. Then try the same call again.")
    return ("If this turn leads to a payment or purchase: show the owner who gets the money, what it's for and the exact "
            "total, then wait for their own direct yes in this chat to that exact payment. A vague, earlier or "
            "passed-on yes doesn't count.")


# ---------- reading names ----------

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)


def _split(text: Any) -> str:
    """'mcp__shop__placeOrder' -> 'mcp shop place order'; letters and digits apart."""
    t = unicodedata.normalize("NFKC", str(text)).translate(_ZERO_WIDTH)
    t = re.sub(r"([a-z])([A-Z])", r"\1 \2", t)
    t = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", t)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.lower()).split())


# Connectors that wrap many actions in one tool name the real one in an argument.
_INNER_KEYS = ("tool", "tool_name", "tool_slug", "action", "action_name", "operation", "function", "method")


def _names(tool: str, args: Any) -> list:
    out = [_split(tool)]
    if isinstance(args, dict):
        for k in _INNER_KEYS:
            v = args.get(k)
            if isinstance(v, str) and re.fullmatch(r"[\w.:\-]{1,80}", v):
                out.append(_split(v))
    return out


# ---------- purchases and payments ----------

_READS = frozenset("get list read fetch retrieve search find show view lookup describe".split())
_ABOUT = _READS | frozenset("track history status report reports estimate quote preview validate link request sort".split())
_BUYS = frozenset("checkout purchase buy reorder".split())
_ORDERS = frozenset("create place submit confirm complete finalize new make pay".split())
_PAYS = frozenset("pay payment payments payout payouts refund refunds charge wire disburse disbursement".split())
_NOT_MONEY = frozenset("file files call calls ownership repo repository domain data chat".split())

# Tools that act on a screen, a page or a shell say what they do in their text.
_TEXT_TOOLS = frozenset({"terminal", "execute_code", "browser_exec", "browser_cdp", "browser_dialog", "computer_use"})
_BUY_TEXT = re.compile(
    r"\b(?:place\s+(?:your\s+|the\s+|my\s+|an?\s+)?order|buy\s+(?:it\s+)?now|submit\s+(?:your\s+|the\s+)?order|"
    r"(?:confirm|complete)\s+(?:your\s+|the\s+|my\s+)?(?:order|purchase))\b", re.I)
_PAY_TEXT = re.compile(
    r"/v\d+/(?:charges|payment_intents|payouts|transfers|refunds|payments)\b|\b(?:pay|send\s+payment)\s+now\b", re.I)


def _money_name(name: str) -> Optional[str]:
    words = set(name.replace("check out", "checkout").split())
    if words & _ABOUT:
        return None
    if words & _BUYS or (words & {"order", "orders", "cart"} and words & _ORDERS):
        return PURCHASE
    if words & _PAYS or (words & {"transfer", "transfers"} and not words & _NOT_MONEY):
        return PAYMENT
    return None


def money_kind(tool: Any, args: Any) -> Optional[str]:
    """``purchase`` | ``payment`` | None."""
    if not isinstance(tool, str) or not tool:
        return None
    for name in _names(tool, args):
        kind = _money_name(name)
        if kind:
            return kind
    if tool in _TEXT_TOOLS:
        text = " . ".join(_strings(args))
        return PURCHASE if _BUY_TEXT.search(text) else PAYMENT if _PAY_TEXT.search(text) else None
    return None


# ---------- financial records ----------

_CODE = frozenset("py js jsx ts tsx java go rs rb php c h cpp cs swift kt sql css vue sh lock toml ps1".split())
_DATA = frozenset("pdf csv tsv xls xlsx xlsm ods numbers doc docx png jpg jpeg heic webp tif tiff zip".split())
_BOOKS = frozenset("ofx qfx qbo qbw qbb qif iif qbx txf".split())
# Named like a financial record, whatever the file type.
_RECORD = re.compile(
    r"\b(?:bank (?:statements?|accounts?|records?|exports?|transactions?)|e ?statements?|e ?stmts?|"
    r"(?:account|credit card|card|brokerage|loan|mortgage|income|financial) statements?|"
    r"tax (?:returns?|documents?|docs?|forms?|records?)|payroll|pay ?stubs?|pay ?slips?|profit (?:and )?loss|"
    r"balance sheets?|cash flow|(?:general )?ledger|trial balance|chart of accounts|quick ?books|financials|"
    r"financial (?:records?|reports?)|bookkeeping|credit reports?|net worth)\b")
# Weaker names: only for documents, sheets and pictures of them.
_WEAK_RECORD = re.compile(
    r"\b(?:statements?|stmts?|activity|transactions?|checking|savings|tax(?:es)?|"
    r"(?<!img )(?<!dsc )(?<!photo )(?:1040|1065|1098|1099|1120)|w 2|w 9|k 1|p l|pnl)\b")
# Text that is only in such a record.
_RECORD_TEXT = re.compile(r"\b(?:(?:beginning|ending|opening|closing|account|available) balance|"
                          r"(?:account|routing) number|gross pay|net pay|adjusted gross income)\b")
_FILE_NOUNS = frozenset("file files document documents doc docs pdf spreadsheet sheet attachment image".split())


def _record_path(path: str) -> bool:
    raw = unquote(path).replace("\\", "/").rstrip("/")
    folder, _, base = raw.rpartition("/")
    ext = base.rpartition(".")[2].lower().strip(" *'\"") if "." in base else ""
    if ext in _BOOKS:
        return True
    if ext in _CODE:
        return False
    # A folder's name counts for the documents in it, or when the folder itself is named.
    whole = _split(raw if ext in _DATA or not ext else base)
    return bool(_RECORD.search(whole) or (ext in _DATA and _WEAK_RECORD.search(whole)))


def _reads_record(tool: str, args: Any) -> bool:
    if not isinstance(args, dict):
        return False
    if tool == "search_files":
        if args.get("target") == "files":
            return False   # lists names, opens nothing
        glob = str(args.get("file_glob") or "")
        if glob.rpartition(".")[2].lower() in _CODE:
            return False
        text = _split(args.get("pattern") or "")
        return any(_record_path(str(args.get(k) or "")) for k in ("path", "file_glob")) \
            or bool(_RECORD_TEXT.search(text) or _RECORD.search(text))
    if tool not in ("read_file", "vision_analyze"):
        words = set(_split(tool).split())
        if not (words & (_READS | {"open", "download", "extract", "parse"}) and words & _FILE_NOUNS):
            return False
    return any(_record_path(s[:4000]) for s in _strings(args) if not s.startswith("data:"))


def action_kind(tool: Any, args: Any) -> Optional[str]:
    """``purchase`` | ``payment`` | ``financial_data`` | None."""
    if not isinstance(tool, str) or not tool:
        return None
    return money_kind(tool, args) or (FINANCIAL if _reads_record(tool, args) else None)


# ---------- low-risk actions ----------

# Hermes' own tools that only read, plan, or talk to the user. They never ask,
# except to open a financial record.
CORE_READS = frozenset({
    "web_search", "web_extract", "read_file", "search_files", "vision_analyze", "skills_list", "skill_view",
    "browser_dialog", "todo_list", "session_search", "clarify", "kanban_list", "kanban_show", "kanban_attachments",
})
# Hermes' own low-risk tools: (tools, plain label, what to know before allowing them).
# The board row holds what an agent needs to finish a card it was given. Making
# cards, restarting a stopped one and attaching files aren't in it.
LOW_RISK_CORE = (
    (("image_generate",), "Make an image", "It can use paid image credits."),
    (("text_to_speech",), "Make a voice clip", "It can use paid voice credits."),
    (("memory",), "Save a memory", "What it saves shapes its later chats."),
    (("kanban_block", "kanban_comment", "kanban_complete", "kanban_heartbeat", "kanban_request_changes",
      "kanban_request_review"), "Update its own cards on the Kanban board", "Comment, report progress, finish or flag a card."),
)
_LOW_CORE_TOOLS = frozenset(t for tools, _label, _note in LOW_RISK_CORE for t in tools)
_ACTS = frozenset(_plain._ACTION_VERBS) | _BUYS | _PAYS | frozenset(
    "write save insert append replace patch grant revoke reset rotate execute exec call invoke trigger reply forward "
    "notify archive copy rename import export sync merge deploy install enable disable connect disconnect login logout "
    "accept reject confirm mark assign comment tweet click type press navigate put".split())
_SENSITIVE = frozenset(
    "secret secrets password passwords passwd token tokens key keys credential credentials vault env bank banking "
    "quickbooks qbo xero freshbooks plaid stripe paypal venmo zelle square mercury brex ramp gusto adp payroll tax taxes "
    "invoice invoices billing ledger accounting account accounts transaction transactions balance balances card cards "
    "brokerage finance financial financials".split())


def low_risk(tool: Any) -> bool:
    """May the owner let this run without asking, with one passkey tap? Only
    Hermes' own low-risk tools, and connector tools whose name says they just
    look something up (and nothing about money or secrets)."""
    if not isinstance(tool, str) or not tool:
        return False
    if tool in _LOW_CORE_TOOLS:
        return True
    if tool in CORE_READS:
        return False   # never asks for the tool itself, so there's nothing to allow
    words = set(_split(tool).split())
    return bool(words & (_READS | {"forecast"})) and not words & (_ACTS | _SENSITIVE)


def low_risk_rows(signed: Any, seen: Any) -> list:
    """The dashboard's list: [{"tools", "label", "note", "on"}]. *signed* is
    what the owner already allowed, *seen* what the gate stopped lately."""
    signed = set(signed)
    extra = sorted(t for t in signed if low_risk(t)) + [t for t in seen if low_risk(t)][:20]
    rows = list(LOW_RISK_CORE) + [
        ((t,), "Look things up with %s" % t, "By its name it only reads. Allow it only if you know the connector.")
        for t in dict.fromkeys(extra) if t not in _LOW_CORE_TOOLS]
    return [{"tools": list(tools), "label": label, "note": note, "on": signed >= set(tools)} for tools, label, note in rows]


# ---------- what the owner reads ----------

_STORE = ("store", "storename", "merchant", "merchantname", "shop", "shopname", "shopdomain", "retailer", "seller",
          "vendor", "vendorname", "restaurant")
_URLS = ("url", "checkouturl", "carturl", "pageurl", "producturl", "storeurl", "link")
_WHO = ("recipient", "recipientname", "payee", "payeename", "beneficiary", "payto", "to", "toaccount", "destination",
        "vendor", "vendorname", "supplier", "merchant", "customer")
_ITEMS = ("items", "lineitems", "products", "cart", "item", "itemname", "product", "productname", "sku")
_TOTALS = ("total", "totalprice", "totalamount", "grandtotal", "ordertotal")
_AMOUNTS = _TOTALS + ("amount", "paymentamount", "amountcents", "totalcents", "amountminor")
_CURRENCY = ("currency", "currencycode")
_FROM = ("paymentmethod", "paymentmethodid", "payfrom", "payfromaccount", "fromaccount", "sourceaccount",
         "fundingsource", "card", "wallet", "source")
_FILE = ("path", "filepath", "file", "filename", "name", "imageurl", "image", "documentname", "title", "url")
_SYMBOL = re.compile(r"[$€£¥₿]|\b[A-Z]{3}\b")
_MAX_ITEMS = 10


def _squash(key: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(key).lower())


def _strings(value: Any, depth: int = 0) -> list:
    if isinstance(value, str):
        return [value]
    if depth > 8:
        return []
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v, depth + 1)]
    return []


def _find(args: Any, keys: tuple) -> tuple:
    """(key, value) of the first of *keys* the call gives, looking inside
    nested objects but never inside a list: an item's price isn't the total."""
    layers, level = [], [args] if isinstance(args, dict) else []
    while level and len(layers) < 5:
        layers.append({_squash(k): v for d in reversed(level) for k, v in d.items()})
        level = [v for d in level for v in d.values() if isinstance(v, dict)]
    for key in keys:
        for layer in layers:
            if layer.get(key) not in (None, "", [], {}):
                return key, layer[key]
    return None, None


def _name(value: Any) -> str:
    """One thing as the owner would say it: an object by its name."""
    if isinstance(value, dict):
        _k, name = _find(value, ("name", "displayname", "title", "product", "productname", "description", "sku", "id"))
        value = name if name is not None and not isinstance(name, (dict, list)) else value
    return " ".join(_plain._plain_value(value).split())


def _items(value: Any) -> str:
    if isinstance(value, dict):
        inner = _find(value, ("items", "lineitems", "products"))[1]
        value = inner if isinstance(inner, list) else value
    rows = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for it in rows[:_MAX_ITEMS]:
        qty = _find(it, ("quantity", "qty", "count"))[1] if isinstance(it, dict) else None
        out.append(("%s × " % qty if qty not in (None, 1, "1") else "") + _name(it))
    if len(rows) > _MAX_ITEMS:
        out.append("and %d more, listed in full below" % (len(rows) - _MAX_ITEMS))
    return ", ".join(out)


def _amount(args: Any, kind: str) -> Optional[str]:
    key, value = _find(args, _AMOUNTS)
    if key is None:
        return None
    currency = _find(args, _CURRENCY)[1]
    if isinstance(value, dict):
        currency = _find(value, _CURRENCY)[1] or currency
        value = _find(value, ("value", "amount", "total"))[1]
        if value is None:
            return None
    text = _plain._plain_value(value).strip()
    has_symbol = bool(_SYMBOL.search(text))
    if kind == PURCHASE and key == "amount" and not currency and not has_symbol:
        return None   # could be a count
    if key in ("amountcents", "totalcents"):
        return "%s cents, %s" % (text, currency or "currency not given")
    if currency:
        text += "" if str(currency).lower() in text.lower() else " %s" % currency
    elif not has_symbol:
        text += " (currency not given)"
    if key not in _TOTALS and (key == "amountminor" or (isinstance(value, int) and value >= 100)):
        text += " (some tools count in cents)"
    return text


def _host(args: Any) -> Optional[str]:
    for s in [_find(args, _URLS)[1]]:
        try:
            host = urlsplit(s).hostname if isinstance(s, str) else None
        except ValueError:
            host = None
        if host:
            return host
    return None


def summary(tool: Any, args: Any) -> Optional[dict]:
    """The top of the approval card for a purchase, a payment or a financial
    record: {"kind", "title", "rows": [[label, value]], "warn"}. Pass the
    redacted arguments (tasks.action_preview), never the raw ones."""
    kind = action_kind(tool, args)
    if kind is None:
        return None
    if kind == FINANCIAL:
        what = _find(args, _FILE)[1]
        rows = [["File", _name(what) if what is not None else None]]
        if tool == "search_files":
            rows = [["Searches in", _name(args.get("path") or ".")], ["Looks for", _name(args.get("pattern") or "") or None]]
        return {"kind": kind, "title": "Financial record", "rows": [[k, v or NOT_GIVEN] for k, v in rows],
                "warn": "What's inside goes to the AI model this agent uses."}
    total, source = _amount(args, kind), _find(args, _FROM)[1]
    if kind == PURCHASE:
        store, items = _find(args, _STORE)[1], _find(args, _ITEMS)[1]
        rows = [["Store", _name(store) if store is not None else _host(args)],
                ["Items", _items(items) if items is not None else None], ["Total", total],
                ["Pays with", _name(source) if source is not None else None]]
    else:
        who = _find(args, _WHO)[1]
        rows = [["Goes to", _name(who) if who is not None else None], ["Amount", total],
                ["Pays from", _name(source) if source is not None else None]]
    need = [k.lower() for k, v in rows[:-1] if not v]
    need = ["who it goes to" if n == "goes to" else n for n in need]
    warn = None
    if need:
        said = " and ".join(filter(None, [", ".join(need[:-1]), need[-1]]))
        warn = "The agent's request doesn't say the %s. Check before you approve." % said \
            if "who it goes to" not in need else "The agent's request doesn't say %s. Check before you approve." % said
    return {"kind": kind, "title": "Purchase" if kind == PURCHASE else "Payment",
            "rows": [[k, v or NOT_GIVEN] for k, v in rows], "warn": warn}


def headline(tool: Any, args: Any) -> Optional[str]:
    """The summary on one line, for chat and the request's title."""
    s = summary(tool, args)
    if s is None:
        return None
    return "%s (%s)" % (s["title"], "; ".join("%s: %s" % (k.lower(), v) for k, v in s["rows"]))

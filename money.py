"""Money for the business review (v0.8.0): one spreadsheet the owner picks.

The owner names a file (``/ceo-review month C:\\Books\\sales.xlsx``) or picks
one on the dashboard. It is read once, for that review, and nothing from it is
kept. Rules:

- Only the owner starts it. No tool takes a file, so an agent, or a web page
  talking to an agent, can't point CEO Pack at one.
- Nothing is guessed. The result says which sheet and columns were used and
  how many rows were left out and why. When money in can't be told from money
  out, it says so and gives one total.
- .csv, .tsv, .txt and .xlsx, up to MAX_BYTES. Formulas are never run: the
  value the spreadsheet program saved is used.

stdlib only. No network, no writes.
"""

import csv
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree

MAX_BYTES = 10 * 1024 * 1024
MAX_UNZIPPED = 200 * 1024 * 1024
MAX_ROWS = 200_000
MAX_COLS = 200
HEADER_SCAN = 30       # rows to look through for the headings
TOP = 3

KINDS = (".csv", ".tsv", ".txt", ".xlsx")


class MoneyError(ValueError):
    """Why the file can't be used, in words for the owner."""


# ---------- Reading the file ----------

def read_path(text: str) -> tuple:
    """(file name, bytes) of the file the owner typed."""
    raw = (text or "").strip()
    for q in ('"', "'", "`"):
        if len(raw) > 1 and raw[0] == q == raw[-1]:
            raw = raw[1:-1].strip()
    if not raw:
        raise MoneyError("Which file? Give its full path.")
    if raw.startswith(("\\\\", "//")) or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]+://", raw):
        raise MoneyError("Use a file on this computer, not a link or a network address.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.home() / path
    _check_kind(path.name)
    try:
        if not path.is_file():
            raise MoneyError("There is no file at %s on the computer Hermes runs on." % raw)
        if path.stat().st_size > MAX_BYTES:
            raise MoneyError("That file is over %d MB. Export just the dates you need." % (MAX_BYTES // 1048576))
        with open(path, "rb") as f:
            return path.name, f.read(MAX_BYTES + 1)
    except OSError:
        raise MoneyError("That file can't be opened. If it's open in Excel, close it and try again.")


def _check_kind(name: str) -> str:
    kind = Path(name).suffix.lower()
    if kind == ".gsheet":
        raise MoneyError("That is only a link to a Google Sheet. In the sheet, use File > Download > Microsoft Excel, then give me that file.")
    if kind in (".xls", ".xlsm", ".xlsb", ".ods", ".numbers"):
        raise MoneyError("I can't read %s files. Save it as .xlsx or .csv first." % kind)
    if kind not in KINDS:
        raise MoneyError("I can read .xlsx and .csv files.")
    return kind


def _text_rows(data: bytes) -> list:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
    if "\x00" in text:
        raise MoneyError("That doesn't look like a spreadsheet.")
    best = []
    for sep in (",", ";", "\t", "|"):
        rows = []
        try:
            for row in csv.reader(io.StringIO(text, newline=""), delimiter=sep):
                rows.append([c.strip() for c in row[:MAX_COLS]])
                if len(rows) > MAX_ROWS:
                    raise MoneyError("That file has more than %d rows. Export just the dates you need." % MAX_ROWS)
        except csv.Error:
            continue
        # The right separator is the one whose headings can be read.
        if _headings(rows):
            return rows
        best = best or rows
    return best


def _xml(z: zipfile.ZipFile, name: str):
    data = z.read(name)
    # Spreadsheet programs never write one, and it is how XML is made to blow up.
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise MoneyError("That .xlsx file has parts a spreadsheet shouldn't have, so I left it alone.")
    return ElementTree.fromstring(data)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _kids(el, name: str) -> list:
    return [c for c in el if _local(c.tag) == name]


def _find(el, name: str):
    return next((c for c in el.iter() if _local(c.tag) == name), None)


def _col(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


def _words(el) -> str:
    """The text of a string cell, without the reading aids (rPh) some have."""
    out = []
    for c in el:
        name = _local(c.tag)
        if name == "t":
            out.append(c.text or "")
        elif name == "r":
            out += [t.text or "" for t in _kids(c, "t")]
    return "".join(out).strip()


_DAY_CODES = re.compile(r'"[^"]*"|\[[^\]]*\]|\\.')


def _xlsx_sheets(data: bytes) -> list:
    """[(sheet name, rows)] of the sheets that show, in order. Cells are text,
    except dates, which are date objects."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise MoneyError("That .xlsx file is too big once opened. Export just the dates you need.")
        if any(i.flag_bits & 1 for i in z.infolist()):
            raise MoneyError("That file has a password. Save a copy without one.")
        book = _xml(z, "xl/workbook.xml")
        links = {r.get("Id"): r.get("Target") or "" for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = [_words(si) for si in _kids(_xml(z, "xl/sharedStrings.xml"), "si")]
        day_styles = _day_styles(_xml(z, "xl/styles.xml")) if "xl/styles.xml" in names else set()
        pr = _find(book, "workbookPr")
        day0 = date(1904, 1, 1) if pr is not None and pr.get("date1904") in ("1", "true") else date(1899, 12, 30)
        out, total = [], 0
        for s in _kids(_find(book, "sheets"), "sheet"):
            if s.get("state") in ("hidden", "veryHidden"):
                continue
            rid = next((v for k, v in s.attrib.items() if _local(k) == "id"), None)
            target = links.get(rid, "")
            part = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if part not in names or "worksheet" not in part:
                continue
            rows = []
            for row in _kids(_find(_xml(z, part), "sheetData"), "row"):
                cells = []
                for i, c in enumerate(_kids(row, "c")):
                    at = _col(c.get("r") or "") if c.get("r") else i
                    if not 0 <= at < MAX_COLS:
                        continue
                    cells += [""] * (at + 1 - len(cells))
                    cells[at] = _cell(c, shared, day_styles, day0)
                rows.append(cells)
                total += 1
                if total > MAX_ROWS:
                    raise MoneyError("That file has more than %d rows. Export just the dates you need." % MAX_ROWS)
            out.append((s.get("name") or "Sheet", rows))
        return out
    except MoneyError:
        raise
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, TypeError, AttributeError, RuntimeError,
            NotImplementedError, EOFError, ValueError, OSError, zipfile.LargeZipFile):
        raise MoneyError("That .xlsx file can't be read. Open it, save it again as .xlsx, and try once more.")


def _day_styles(styles) -> set:
    """Cell styles that show a number as a date."""
    custom = {f.get("numFmtId"): _DAY_CODES.sub("", f.get("formatCode") or "").lower()
              for f in styles.iter() if _local(f.tag) == "numFmt"}
    out, xfs = set(), _find(styles, "cellXfs")
    for i, xf in enumerate(_kids(xfs, "xf") if xfs is not None else []):
        fid = xf.get("numFmtId") or "0"
        code = custom.get(fid)
        if code is not None:
            is_day = "y" in code or "d" in code
        else:
            is_day = fid.isdigit() and (14 <= int(fid) <= 17 or int(fid) == 22 or 27 <= int(fid) <= 36 or 50 <= int(fid) <= 58)
        if is_day:
            out.add(str(i))
    return out


def _cell(c, shared: list, day_styles: set, day0: date):
    kind = c.get("t")
    if kind == "inlineStr":
        inner = next(iter(_kids(c, "is")), None)
        return _words(inner) if inner is not None else ""
    v = next(iter(_kids(c, "v")), None)
    text = (v.text or "").strip() if v is not None else ""
    if kind == "s":
        return shared[int(text)] if text.isdigit() and int(text) < len(shared) else ""
    if kind in ("str", "b"):
        return text
    if kind == "e" or not text:
        return ""
    if kind == "d":
        return _iso(text) or text
    if c.get("s") in day_styles:
        try:
            return day0 + timedelta(days=int(float(text)))
        except (ValueError, OverflowError):
            return text
    return _Number(text)


class _Number(str):
    """A number a spreadsheet stored: always with a point for the decimals,
    maybe as 1.2E3. Typed text is read by _amount's own rules."""


# ---------- Which column is what ----------

_NAMES = {
    "date": ("date", "transaction date", "txn date", "posted date", "posting date", "post date", "invoice date",
             "payment date", "order date", "sale date", "day"),
    "in": ("income", "money in", "paid in", "deposit", "deposits", "deposit amount", "sales", "revenue", "received",
           "amount received", "credit", "credits", "credit amount", "inflow", "sales amount", "total sales"),
    "out": ("expense", "expenses", "money out", "paid out", "withdrawal", "withdrawals", "withdrawal amount", "spent",
            "debit", "debits", "debit amount", "outflow", "cost", "costs"),
    "amount": ("amount", "net amount", "transaction amount", "total amount", "net", "total", "value"),
    "type": ("type", "transaction type", "income/expense", "in/out", "direction", "kind"),
    "category": ("category", "account", "account name", "class", "product/service", "item", "source"),
    "balance": ("balance", "running balance", "ending balance", "account balance"),
}
_IN_WORDS = {"income", "in", "sale", "sales", "sales receipt", "revenue", "deposit", "credit", "received", "money in", "invoice payment"}
_OUT_WORDS = {"expense", "out", "cost", "bill", "bill payment", "withdrawal", "debit", "purchase", "spent", "money out", "check", "fee"}


def _name(cell) -> str:
    """A heading without its currency or units: "Amount (USD)" is "amount"."""
    if not isinstance(cell, str) or isinstance(cell, _Number):
        return ""
    text = re.sub(r"\([^)]*\)|[$€£*:]", " ", cell.lower())
    return " ".join(re.sub(r"\b(?:usd|eur|gbp|cad|aud)\b", " ", text).split())


def _headings(rows: list) -> Optional[tuple]:
    """(row number, {role: column}) of the first row that names a date and
    some money."""
    for n, row in enumerate(rows[:HEADER_SCAN]):
        names = [_name(c) for c in row]
        cols = {}
        for role, words in _NAMES.items():
            at = next((names.index(w) for w in words if w in names), None)
            if at is not None:
                cols[role] = at
        if "date" in cols and {"in", "out", "amount"} & set(cols):
            return n, cols
    return None


# ---------- Reading the cells ----------

_MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_SLASHED = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})(?:[ T].*)?$")


def _iso(text: str) -> Optional[date]:
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T].*)?$", text)
    return _day(int(m[1]), int(m[2]), int(m[3])) if m else None


def _day(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y + 2000 if y < 100 else y, m, d)
    except ValueError:
        return None


def _day_first(cells: list) -> Optional[bool]:
    """True when the dates put the day first, False when the month, None when
    the file doesn't settle it. Raises when it holds both."""
    day = month = False
    for c in cells:
        m = _SLASHED.match(c) if isinstance(c, str) else None
        if m:
            day, month = day or int(m[1]) > 12, month or int(m[2]) > 12
    if day and month:
        raise MoneyError("Some dates put the day first and some the month, so I can't tell them apart. Use one kind, like 2026-12-31.")
    return True if day else False if month else None


def _date(cell, day_first: Optional[bool]) -> Optional[date]:
    if isinstance(cell, date):
        return cell
    if not cell or isinstance(cell, _Number):
        return None
    m = _SLASHED.match(cell)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        return _day(y, b, a) if day_first else _day(y, a, b)
    found = _iso(cell)
    if found:
        return found
    m = re.match(r"(?:[a-z]{3,9},? )?([a-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})\b", cell, re.I)
    if m and m[1][:3].lower() in _MONTHS:
        return _day(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))
    m = re.match(r"(\d{1,2})[ -]([a-z]{3,9})\.?,?[ -](\d{4}|\d{2})\b", cell, re.I)
    if m and m[2][:3].lower() in _MONTHS:
        return _day(int(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]))
    return None


_SIGN = {"$": "$", "€": "€", "£": "£", "usd": "$", "eur": "€", "gbp": "£"}


def _amount(cell, seen: Optional[set] = None) -> Optional[Decimal]:
    """The number in a cell, or None. ``seen`` collects the currencies."""
    if isinstance(cell, date) or not cell:
        return None
    if isinstance(cell, _Number):
        text = str(cell)
    else:
        text, low = cell, cell.lower()
        for mark, sign in _SIGN.items():
            if mark in low:
                if seen is not None:
                    seen.add(sign)
                text = re.sub(re.escape(mark), "", text, flags=re.I)
        text = re.sub(r"[\s\u00a0\u202f']", "", text).replace("\u2212", "-")
        minus = False
        if re.fullmatch(r"\(.*\)", text):
            text, minus = text[1:-1], True
        elif text.endswith("-"):
            text, minus = text[:-1], True
        if minus and text.startswith("-"):
            return None
        if re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+,\d{1,2}|[+-]?\d+,\d{1,2}", text):   # 1.234,50 and 12,5
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d*)?", text):
            text = text.replace(",", "")
        elif not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", text):
            return None
        text = ("-" if minus else "") + text
    try:
        n = Decimal(text)
    except InvalidOperation:
        return None
    return n if n.is_finite() and abs(n) < Decimal(10) ** 15 else None


# ---------- The totals ----------

def read(name: str, data: bytes) -> dict:
    """The dated money rows of a file, with how they were read."""
    kind = _check_kind(name)
    if len(data) > MAX_BYTES:
        raise MoneyError("That file is over %d MB. Export just the dates you need." % (MAX_BYTES // 1048576))
    sheets = _xlsx_sheets(data) if kind == ".xlsx" else [(None, _text_rows(data))]
    for sheet, rows in sheets:
        head = _headings(rows)
        if head:
            break
    else:
        raise MoneyError("I can't find a row of headings with a date and an amount. Name one column Date, and the money "
                         "Amount, or Income and Expense.")
    at, cols = head
    used = {k: " ".join(rows[at][c].split()) for k, c in cols.items()}
    body = [r for r in rows[at + 1:] if any(r)]

    def cell(row, role):
        c = cols.get(role)
        return row[c] if c is not None and c < len(row) else ""

    split = "in" in cols or "out" in cols
    day_first = _day_first([cell(r, "date") for r in body])
    out, no_date, no_amount, signs = [], 0, 0, set()
    for r in body:
        parts = {k: _amount(cell(r, k), signs) for k in ("in", "out", "amount")}
        if split:
            bad = any(cell(r, k) and parts[k] is None for k in ("in", "out"))
            got = parts["in"] is not None or parts["out"] is not None
        else:
            got, bad = parts["amount"] is not None, bool(cell(r, "amount")) and parts["amount"] is None
        when = _date(cell(r, "date"), day_first)
        if when is None:
            no_date += got
            continue
        if bad or not got:
            no_amount += 1
            continue
        word = cell(r, "type")
        out.append({"date": when, "in": parts["in"], "out": parts["out"], "amount": parts["amount"],
                    "type": " ".join(word.lower().split()) if isinstance(word, str) else "",
                    "category": _label(cell(r, "category")), "balance": _amount(cell(r, "balance"))})
    if not out:
        raise MoneyError("I found the headings but no row with both a date and an amount I can read. "
                         "Dates like 2026-12-31 or 12/31/2026 work.")
    if len(signs) > 1:
        raise MoneyError("That file mixes currencies, so adding it up would be wrong. Give me one currency at a time.")
    return _signed({"file": _label(name, 80), "sheet": _label(sheet) if sheet else None,
                    "other_sheets": max(0, len(sheets) - 1), "columns": used, "rows": out, "split": split,
                    # 03/04/2026 with nothing in the file to say which part is the day.
                    "dates_assumed": day_first is None and any(
                        isinstance(cell(r, "date"), str) and _SLASHED.match(cell(r, "date")) for r in body), "no_date": no_date, "no_amount": no_amount,
                    "currency": next(iter(signs), "")})


def _label(text, cut: int = 40) -> str:
    text = " ".join(text.split()) if isinstance(text, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    return text if len(text) <= cut else text[:cut - 1] + "…"


def _signed(m: dict) -> dict:
    """Decide money in and money out for every row, and say how."""
    rows, cols = m["rows"], m["columns"]
    if m["split"]:
        # Some banks write withdrawals with a minus in their own column.
        flip = -1 if sum(r["out"] or 0 for r in rows) < 0 else 1
        for r in rows:
            r["money_in"], r["money_out"] = r["in"] or Decimal(0), flip * (r["out"] or Decimal(0))
        m["how"] = " and ".join(filter(None, ['"%s" is money in' % cols["in"] if "in" in cols else "",
                                              '"%s" is money out' % cols["out"] if "out" in cols else ""]))
        m["sides"] = "both" if "in" in cols and "out" in cols else "in" if "in" in cols else "out"
        return m
    typed = [r for r in rows if r["type"] in _IN_WORDS or r["type"] in _OUT_WORDS]
    if any(r["amount"] < 0 for r in rows):
        for r in rows:
            r["money_in"], r["money_out"] = max(r["amount"], Decimal(0)), max(-r["amount"], Decimal(0))
        m["how"], m["sides"] = 'minus amounts in "%s" are money out' % cols["amount"], "both"
    elif typed and len(typed) == len(rows):
        for r in rows:
            is_in = r["type"] in _IN_WORDS
            r["money_in"], r["money_out"] = (r["amount"], Decimal(0)) if is_in else (Decimal(0), r["amount"])
        m["how"], m["sides"] = '"%s" says what is money in and what is money out' % cols["type"], "both"
    else:
        for r in rows:
            r["money_in"], r["money_out"] = r["amount"], Decimal(0)
        m["how"], m["sides"] = 'every amount in "%s" is added up' % cols["amount"], "unknown"
    return m


def _sum(rows: list, start: date, end: date) -> dict:
    """Totals of the rows after *start*, up to and including *end*."""
    mine = [r for r in rows if start < r["date"] <= end]
    by_in, by_out = {}, {}
    for r in mine:
        for side, key in ((by_in, "money_in"), (by_out, "money_out")):
            if r[key] and r["category"]:
                side[r["category"]] = side.get(r["category"], Decimal(0)) + r[key]
    top = lambda d: [{"name": k, "amount": float(v)} for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]]  # noqa: E731
    i, o = sum((r["money_in"] for r in mine), Decimal(0)), sum((r["money_out"] for r in mine), Decimal(0))
    return {"rows": len(mine), "in": float(i), "out": float(o), "left": float(i - o), "top_in": top(by_in), "top_out": top(by_out)}


def summarize(m: dict, start: date, end: date) -> dict:
    """The money of a review period and the same length before it."""
    rows = m["rows"]
    first, last = min(r["date"] for r in rows), max(r["date"] for r in rows)
    earlier = start - (end - start)
    balance, known = None, [r for r in rows if r["balance"] is not None and r["date"] <= end]
    if known:
        day = max(r["date"] for r in known)
        same = [r for r in known if r["date"] == day]
        # Banks list the newest row first as often as last; the file's own order
        # says which. With several rows on one day and no order, leave it out.
        if len(same) == 1 or rows[0]["date"] != rows[-1]["date"]:
            newest = same[0] if rows[0]["date"] > rows[-1]["date"] else same[-1]
            balance = {"amount": float(newest["balance"]), "on": day.isoformat()}
    return {
        "file": m["file"], "sheet": m["sheet"], "other_sheets": m["other_sheets"], "how": m["how"], "sides": m["sides"],
        "currency": m["currency"], "from": (start + timedelta(days=1)).isoformat(), "to": end.isoformat(),
        "covers": {"first": first.isoformat(), "last": last.isoformat()},
        "now_period": _sum(rows, start, end), "before": _sum(rows, earlier, start),
        # The time before counts only when the file reaches that far back.
        "compare": first <= earlier + timedelta(days=max(1, (end - start).days // 4)),
        "balance": balance,
        "dates_assumed": m["dates_assumed"],
        "left_out": {"no_date": m["no_date"], "no_amount": m["no_amount"], "later": sum(1 for r in rows if r["date"] > end)},
    }


def cash(n: float, sign: str = "") -> str:
    return "%s%s%s" % ("-" if round(n, 2) < 0 else "", sign, "{:,.2f}".format(abs(n)))


def findings(s: dict) -> list:
    """What the owner should notice in the money. Plain rules, no causes."""
    n, b, c, out = s["now_period"], s["before"], s["currency"], []
    if not n["rows"]:
        return out
    if s["sides"] == "both" and n["left"] < 0:
        out.append({"kind": "money_short", "text": "More money went out than came in: %s out, %s in." % (cash(n["out"], c), cash(n["in"], c)),
                    "task_ids": []})
    if s["compare"] and b["rows"]:
        for key, word in (("in", "Money in"), ("out", "Money out")):
            if s["sides"] not in ("both", key) or b[key] <= 0:
                continue
            change = (n[key] - b[key]) / b[key]
            if abs(change) >= 0.2 and (key == "in" or change > 0):
                out.append({"kind": "money_" + key, "text": "%s is %s %d%%: %s, from %s in the same time before." % (
                    word, "up" if change > 0 else "down", round(abs(change) * 100), cash(n[key], c), cash(b[key], c)), "task_ids": []})
    return out


def render(s: dict) -> list:
    """The money part of the review, as lines."""
    n, b, c = s["now_period"], s["before"], s["currency"]
    where = s["file"] + (', sheet "%s"' % s["sheet"] if s["sheet"] else "")
    lines = ["Money (%s to %s, from %s):" % (s["from"], s["to"], where)]
    was = (lambda k: ", from %s before" % cash(b[k], c)) if s["compare"] and b["rows"] else (lambda k: "")
    if not n["rows"]:
        lines.append("- Nothing in the file falls in this time. It covers %s to %s." % (s["covers"]["first"], s["covers"]["last"]))
    elif s["sides"] == "unknown":
        lines.append("- Total: %s in %d row%s%s" % (cash(n["in"], c), n["rows"], "" if n["rows"] == 1 else "s", was("in")))
        lines.append("- I can't tell money in from money out here: no amount has a minus and no column says which is which.")
        if n["top_in"]:
            lines.append("- Biggest: " + ", ".join("%s %s" % (t["name"], cash(t["amount"], c)) for t in n["top_in"]))
    else:
        if s["sides"] in ("both", "in"):
            lines.append("- Money in: %s%s" % (cash(n["in"], c), was("in")))
        if s["sides"] in ("both", "out"):
            lines.append("- Money out: %s%s" % (cash(n["out"], c), was("out")))
        if s["sides"] == "both":
            lines.append("- Left over: %s%s" % (cash(n["left"], c), was("left")))
        for key, word in (("top_in", "Most came from"), ("top_out", "Most went to")):
            if n[key]:
                lines.append("- %s: %s" % (word, ", ".join("%s %s" % (t["name"], cash(t["amount"], c)) for t in n[key])))
    if s["balance"]:
        lines.append("- Balance on %s: %s" % (s["balance"]["on"], cash(s["balance"]["amount"], c)))
    lines.append("- How I read it: %s." % s["how"] + (" Dates are read as month/day." if s["dates_assumed"] else ""))
    left, why = s["left_out"], []
    if left["no_date"]:
        why.append("%d without a date (often totals)" % left["no_date"])
    if left["no_amount"]:
        why.append("%d without an amount I can read" % left["no_amount"])
    if left["later"]:
        why.append("%d dated after today" % left["later"])
    if why:
        lines.append("- Rows left out: %s." % ", ".join(why))
    if s["other_sheets"]:
        lines.append("- I read only that sheet, not the other %d." % s["other_sheets"])
    return lines

"""v0.8.0, the owner's picks of Dec 30: a failed Type 1 task can be asked
again, the safety log keeps one year, and the business review reads one
spreadsheet the owner names.

TestAskAgainOnHermes runs the first on a real Hermes board (HERMES_AGENT_SRC).
"""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_v080_backend as base  # noqa: E402

import business_review as BR  # noqa: E402
import kanban_bridge as kb  # noqa: E402
import money as M  # noqa: E402
import plain_talk  # noqa: E402
import tasks as T  # noqa: E402
import tools  # noqa: E402

call = base.call
plugin = base._load("ceo_pack_picks", base.ROOT / "__init__.py")
PT = sys.modules["ceo_pack_picks"]
NOW = base.NOW


class _Reg(base._Reg):
    def failed(self, tool="terminal", args=None, **kw):
        tid = T.create_task(None, "COO", "Send the order", new_run_goal="Order", approval_required=True,
                            tool_name=tool, arguments=(args or {"command": "send order 7"}) if tool else None, **kw)
        self.assertTrue(T.approve_task(tid, "owner"))
        self.assertTrue(T.move_to_assigned(tid))
        T.update_task_status(tid, "running")
        T.update_task_status(tid, "failed")
        return tid


class TestAskAgain(_Reg):
    def test_it_waits_for_the_owner_again_and_the_old_yes_is_gone(self):
        tid = self.failed()
        before = T.get_task(tid)
        out = call(tools.ceo_task_ask_again, task_id=tid, reason="The site was down")
        self.assertEqual(out["task_status"], "proposed", out)
        t = T.get_task(tid)
        self.assertEqual((t["status"], t["approved_at"], t["approved_by"], t["completed_at"], t["retry_count"]),
                         ("proposed", None, None, None, 1))
        self.assertEqual((t["action_tool"], t["action_args_hash"], t["action_preview"]),
                         (before["action_tool"], before["action_args_hash"], before["action_preview"]))
        self.assertIsNone(T.get_live_token(tid, t["action_tool"], t["action_args_hash"]))
        self.assertEqual([x["id"] for x in T.get_pending_approvals()], [tid])
        self.assertIn("The site was down", T.get_task_history(tid)[-1]["note"])
        # Nothing goes on until the owner says yes again.
        self.assertEqual(call(tools.ceo_task_assign, task_id=tid, owner="default")["status"], "error")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["status"], "error")
        self.assertTrue(T.approve_task(tid, "owner"))
        self.assertIsNotNone(T.get_live_token(tid, t["action_tool"], t["action_args_hash"]))
        self.assertEqual(call(tools.ceo_task_assign, task_id=tid, owner="default")["task_status"], "assigned")
        self.assertEqual(call(tools.ceo_task_start, task_id=tid)["task_status"], "running")

    def test_a_failed_exact_action_cannot_just_start_again(self):
        tid = self.failed()
        out = call(tools.ceo_task_start, task_id=tid)
        self.assertEqual(out["status"], "error")
        self.assertIn("ceo_task_ask_again", out["error"])
        self.assertEqual(T.get_task(tid)["status"], "failed")

    def test_only_failed_type1_work(self):
        plain = self.task("CFO", "Report", "assigned", "running", "failed")
        self.assertIn("isn't a Type 1", call(tools.ceo_task_ask_again, task_id=plain)["error"])
        waiting = self.task("CFO", "Pay", approval_required=True)
        self.assertIn("'proposed'", call(tools.ceo_task_ask_again, task_id=waiting)["error"])
        T.update_task_status(waiting, "rejected")
        self.assertIn("'rejected'", call(tools.ceo_task_ask_again, task_id=waiting)["error"])   # a no stays a no
        self.assertIn("not found", call(tools.ceo_task_ask_again, task_id="nope")["error"])
        self.assertEqual(T.ask_again("nope"), "not_found")

    def test_hermes_own_retry_comes_first(self):
        tid = self.failed()
        T.link_kanban("c1", ceo_task_id=tid, run_id=T.get_task(tid)["run_id"])
        self.assertEqual(T.ask_again(tid), "hermes_retries")
        T.set_kanban_status("c1", "blocked")
        self.assertEqual(T.ask_again(tid), "asked")
        self.assertEqual(T.get_kanban_link("c1")["status"], "archived")

    def test_typing_task_approve_asks_again_and_shows_the_action(self):
        tid = self.failed()
        said = PT._task_approve_command(tid)
        self.assertIn("You're approving exactly this", said)
        self.assertEqual(T.get_task(tid)["status"], "proposed")
        code = T.confirm_code(T.get_task(tid)["action_args_hash"])
        self.assertIn("Approved", PT._task_approve_command("%s %s" % (tid, code)))
        self.assertEqual(T.get_task(tid)["status"], "approved")

    def test_the_agent_cannot_approve_through_it(self):
        tid = self.failed()
        out = call(tools.ceo_task_ask_again, task_id=tid, approved_by="owner", approve=True, status="approved")
        self.assertEqual(out["task_status"], "proposed")
        self.assertIsNone(T.get_task(tid)["approved_at"])

    def test_plain_words_and_the_brief(self):
        self.assertEqual(plain_talk.match("that order failed, ask me again")[0][0], "ceo_task_ask_again")
        self.assertEqual(plain_talk.match("put it back in front of me")[0][0], "ceo_task_ask_again")
        self.assertEqual(plain_talk.match("ask marketing again tomorrow"), plain_talk.match("ask marketing tomorrow again"))
        self.failed()
        self.assertIn('Say "ask me again"', T.render_daily_brief(T.daily_brief()))

    def test_the_review_counts_each_time_it_waited(self):
        tid = self.history(self.task("CRO", "Prices", approval_required=True), (20, "proposed"), (18, "approved"),
                           (18, "assigned"), (17, "running"), (15, "failed"), (4, "proposed"))
        r = BR.review(30, now=NOW)
        self.assertEqual((r["owner"]["answered"], r["owner"]["typical_answer_days"]), (1, 2.0))
        self.assertEqual([(w["task_id"], w["waiting_days"]) for w in r["owner"]["waiting"]], [(tid, 4.0)])


class TestSafetyLogKeepsAYear(_Reg):
    def rows(self):
        with T._connect() as conn:
            return [r[0] for r in conn.execute("SELECT reason FROM gate_audit ORDER BY id")]

    def add(self, days_ago, name):
        T._pruned_at.clear()
        with T._connect() as conn:
            T._log_gate_decision_conn(conn, "observed", "terminal", reason=name)
            conn.execute("UPDATE gate_audit SET at = ? WHERE reason = ?",
                         ((datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(), name))

    def test_older_than_a_year_goes_the_rest_stays(self):
        self.add(800, "old"), self.add(366, "just over"), self.add(364, "just under"), self.add(1, "new")
        T.log_gate_decision("observed", "terminal", reason="now")
        self.assertEqual(self.rows(), ["just under", "new", "now"])

    def test_only_the_safety_log(self):
        tid = self.failed()
        with T._connect() as conn:
            conn.execute("UPDATE task_history SET at = '2020-01-01T00:00:00+00:00'")
            conn.execute("UPDATE approval_tokens SET approved_at = '2020-01-01T00:00:00+00:00'")
            before = [conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("task_history", "approval_tokens", "tasks")]
        T.prune_gate_audit(force=True)
        with T._connect() as conn:
            after = [conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("task_history", "approval_tokens", "tasks")]
        self.assertEqual(before, after)
        self.assertTrue(T.get_task_history(tid))

    def test_a_backlog_goes_in_batches_and_looks_are_rare(self):
        old = (datetime.now(timezone.utc) - timedelta(days=500)).isoformat()
        with T._connect() as conn:
            conn.executemany("INSERT INTO gate_audit (at, decision, mode) VALUES (?, 'observed', 'warn')", [(old,)] * 12)
        saved, T._PRUNE_BATCH = T._PRUNE_BATCH, 5
        try:
            T._pruned_at.clear()
            self.assertEqual([T.prune_gate_audit() for _ in range(4)], [5, 5, 2, 0])
            with T._connect() as conn:
                conn.execute("INSERT INTO gate_audit (at, decision, mode) VALUES (?, 'observed', 'warn')", (old,))
            self.assertEqual(T.prune_gate_audit(), 0)               # looked a moment ago
            self.assertEqual(T.prune_gate_audit(force=True), 1)
        finally:
            T._PRUNE_BATCH = saved

    def test_a_broken_registry_never_raises(self):
        self.assertEqual(T.prune_gate_audit(os.path.join(self._tmp.name, "nope", "\0"), force=True), 0)


def xlsx(sheets, styles='<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/></cellXfs>', extra=None, date1904=False):
    """A small .xlsx. A cell is a string, a number, (serial, "d") or raw XML."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "<workbook %s>%s<sheets>%s</sheets></workbook>" % (
            ns, '<workbookPr date1904="1"/>' if date1904 else "",
            "".join('<sheet name="%s" sheetId="%d" %s r:id="r%d"/>' % (n, i, 'state="hidden"' if h else "", i)
                    for i, (n, h, _r) in enumerate(sheets))))
        z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>%s</Relationships>" % "".join(
            '<Relationship Id="r%d" Target="worksheets/s%d.xml"/>' % (i, i) for i in range(len(sheets))))
        z.writestr("xl/styles.xml", '<styleSheet %s><numFmts><numFmt numFmtId="164" formatCode="[$-409]mmm d, yyyy"/></numFmts>%s</styleSheet>' % (ns, styles))
        for i, (_n, _h, rows) in enumerate(sheets):
            body = ""
            for y, row in enumerate(rows, 1):
                body += '<row r="%d">' % y
                for x, c in enumerate(row):
                    ref = "%s%d" % (chr(65 + x), y)
                    if isinstance(c, tuple):
                        body += '<c r="%s" s="1"><v>%s</v></c>' % (ref, c[0])
                    elif isinstance(c, str) and c.startswith("<"):
                        body += c
                    elif isinstance(c, str):
                        body += '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, c) if c else ""
                    else:
                        body += '<c r="%s"><v>%r</v></c>' % (ref, c)
                body += "</row>"
            z.writestr("xl/worksheets/s%d.xml" % i, "<worksheet %s>%s<sheetData>%s</sheetData></worksheet>" % (ns, "", body))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


START, END = date(2026, 11, 15), date(2026, 12, 15)


def total(text, name="b.csv"):
    return M.summarize(M.read(name, text.encode() if isinstance(text, str) else text), START, END)


class TestMoney(unittest.TestCase):
    def test_income_and_expense_columns(self):
        s = total("Date,What,Category,Income,Expense\n"
                  "2026-10-20,a,Haircuts,\"$1,000.00\",\n2026-11-20,b,Haircuts,\"$1,250.50\",\n"
                  "2026-11-30,c,Rent,,$800\n2026-12-15,d,Products,$49.50,\n2026-12-16,e,Rent,,$1\n,Total,,2300,801\n")
        n = s["now_period"]
        self.assertEqual((n["in"], n["out"], n["left"], n["rows"]), (1300.0, 800.0, 500.0, 3))
        self.assertEqual(n["top_in"][0], {"name": "Haircuts", "amount": 1250.5})
        self.assertEqual((s["before"]["in"], s["compare"], s["currency"]), (1000.0, True, "$"))
        self.assertEqual(s["left_out"], {"no_date": 1, "no_amount": 0, "later": 1})
        text = "\n".join(M.render(s))
        self.assertIn("- Money in: $1,300.00, from $1,000.00 before", text)
        self.assertIn("- Left over: $500.00", text)
        self.assertIn('"Income" is money in and "Expense" is money out', text)
        self.assertIn("1 without a date (often totals), 1 dated after today", text)

    def test_one_amount_column(self):
        s = total("Transaction Date;Amount;Balance\n12/14/2026;-20,00;80,00\n12/01/2026;1.100,00;100,00\n")
        self.assertEqual((s["now_period"]["in"], s["now_period"]["out"]), (1100.0, 20.0))
        self.assertEqual(s["balance"], {"amount": 80.0, "on": "2026-12-14"})
        s = total("Date,Type,Amount\n2026-12-01,Income,50\n2026-12-02,Expense,20\n")
        self.assertEqual((s["now_period"]["in"], s["now_period"]["out"]), (50.0, 20.0))
        # Nothing says which way the money went: one total, no guess.
        s = total("Date,Type,Amount\n2026-12-01,Visa,50\n2026-12-02,Expense,20\n")
        self.assertEqual(s["sides"], "unknown")
        text = "\n".join(M.render(s))
        self.assertIn("- Total: 70.00 in 2 rows", text)
        self.assertIn("I can't tell money in from money out", text)
        self.assertNotIn("Left over", text)
        self.assertEqual(M.findings(s), [])

    def test_withdrawals_written_with_a_minus(self):
        n = total("Date,Deposits,Withdrawals\n2026-12-01,100,\n2026-12-02,,-30\n2026-12-03,,5\n")["now_period"]
        self.assertEqual((n["in"], n["out"], n["left"]), (100.0, 25.0, 75.0))   # 5 came back

    def test_dates(self):
        self.assertEqual(total("Date,Amount\n13/12/2026,5\n01/12/2026,5\n")["covers"], {"first": "2026-12-01", "last": "2026-12-13"})
        s = total("Date,Amount\n03/04/2026,5\n")
        self.assertEqual((s["covers"]["first"], s["dates_assumed"]), ("2026-03-04", True))
        self.assertIn("month/day", "\n".join(M.render(s)))
        with self.assertRaisesRegex(M.MoneyError, "can't tell them apart"):
            total("Date,Amount\n13/12/2026,5\n12/13/2026,5\n")
        for text in ("Dec 1, 2026", "December 1 2026", "1 Dec 2026", "01-Dec-26", "Tue, Dec 1, 2026", "2026/12/01", "2026-12-01T09:30:00Z", "12/1/26 9:30 AM"):
            self.assertEqual(M._date(text, None), date(2026, 12, 1), text)
        for text in ("2026", "Dec 2026", "13/13/2026", "soon", "", "2026-02-30"):
            self.assertIsNone(M._date(text, None), text)

    def test_amounts(self):
        for text, want in (("$1,234.50", "1234.50"), ("(45.00)", "-45.00"), ("-$5", "-5"), ("$ -5", "-5"), ("1.234,50 €", "1234.50"),
                           ("12,5", "12.5"), ("1,234", "1234"), ("7-", "-7"), ("\u22123.10", "-3.10"), (".5", ".5"), ("USD 20", "20")):
            self.assertEqual(M._amount(text), Decimal(want), text)
        for text in ("", "n/a", "12 boxes", "1,23,456", "--5", "NaN", "Infinity", "=A1", "1e5", "(-5)"):
            self.assertIsNone(M._amount(text), text)
        self.assertEqual(M._amount(M._Number("1.2E3")), 1200)
        with self.assertRaisesRegex(M.MoneyError, "mixes currencies"):
            total("Date,Amount\n2026-12-01,$5\n2026-12-02,€5\n")

    def test_xlsx(self):
        rows = [["My shop"], [], ["Date", "Category", "Sales", "Costs"],
                [(46357, "d"), "Cuts", 120.5, ""], [(46358, "d"), "Rent", "", 1.005e2], ["Total", "", 120.5, 100.5]]
        data = xlsx([("Notes", False, [["hello"]]), ("Secret", True, [["Date", "Amount"], [(46357, "d"), 9]]), ("Books", False, rows)])
        s = total(data, "Shop.XLSX")
        self.assertEqual((s["sheet"], s["other_sheets"], s["now_period"]["in"], s["now_period"]["out"]), ("Books", 1, 120.5, 100.5))
        self.assertEqual(s["covers"], {"first": "2026-12-01", "last": "2026-12-02"})
        old = xlsx([("S", False, [["Date", "Amount"], [(46357 - 1462, "d"), 3]])], date1904=True)
        self.assertEqual(total(old, "a.xlsx")["covers"]["first"], "2026-12-01")
        # A formula's saved value counts. One never worked out is left out and said.
        f = xlsx([("S", False, [["Date", "Amount"], [(46357, "d"), '<c r="B2"><f>1+2</f><v>3</v></c>'], [(46357, "d"), '<c r="B3"><f>1+2</f></c>']])])
        s = total(f, "a.xlsx")
        self.assertEqual((s["now_period"]["in"], s["left_out"]["no_amount"]), (3.0, 1))

    def test_files_it_wont_read(self):
        for name, want in (("a.pdf", "xlsx and .csv"), ("a.xls", "Save it as"), ("a.gsheet", "Download"), ("auth.json", "xlsx and .csv"), (".env", "xlsx and .csv")):
            with self.assertRaisesRegex(M.MoneyError, want):
                M.read(name, b"Date,Amount\n2026-12-01,5\n")
        for data in (b"not a zip", xlsx([("S", False, [["Date"]])])[:200]):
            with self.assertRaisesRegex(M.MoneyError, "can't be read"):
                M.read("a.xlsx", data)
        bomb = xlsx([("S", False, [])], extra={"xl/sharedStrings.xml": '<!DOCTYPE x [<!ENTITY a "aaaa">]><sst><si><t>&a;</t></si></sst>'})
        with self.assertRaisesRegex(M.MoneyError, "left it alone"):
            M.read("a.xlsx", bomb)
        with self.assertRaisesRegex(M.MoneyError, "row of headings"):
            M.read("a.csv", b"Name,Phone\nBo,5\n")
        with self.assertRaisesRegex(M.MoneyError, "no row with both"):
            M.read("a.csv", b"Date,Amount\nsoon,5\n")
        with self.assertRaisesRegex(M.MoneyError, "doesn't look like"):
            M.read("a.csv", b"\x00\x01\x02Date,Amount")
        for path in ("\\\\server\\share\\a.csv", "//server/a.csv", "https://x.test/a.csv", "file:///etc/a.csv"):
            with self.assertRaisesRegex(M.MoneyError, "not a link or a network"):
                M.read_path(path)

    def test_findings(self):
        kinds = lambda s: [f["kind"] for f in M.findings(s)]  # noqa: E731
        self.assertEqual(kinds(total("Date,Income,Expense\n2026-10-17,1000,100\n2026-12-01,700,900\n")), ["money_short", "money_in", "money_out"])
        self.assertEqual(kinds(total("Date,Income,Expense\n2026-12-01,700,100\n")), [])           # no "before" to compare
        self.assertEqual(kinds(total("Date,Income,Expense\n2026-10-17,100,90\n2026-12-01,110,50\n")), [])  # spending less isn't a warning
        s = total("Date,Amount\n2026-01-01,5\n")
        self.assertIn("Nothing in the file falls in this time. It covers 2026-01-01", "\n".join(M.render(s)))


class TestMoneyInTheReview(_Reg):
    def book(self, text, name="My sales 2026.csv"):
        path = Path(self._tmp.name) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def rows(self):
        today = date.today()
        return "Date,Category,Income,Expense\n%s,Cuts,500,\n%s,sk-proj-abcdefghijklmnopqrstuvwxyz123456,,900\n" % (
            today - timedelta(days=3), today - timedelta(days=2))

    def test_the_owner_types_the_file(self):
        self.task("CFO", "Report")
        path = self.book(self.rows())
        for typed in ("month %s", 'MONTH "%s"', "%s", "30 %s"):
            said = PT._business_review_command(typed % path)
            self.assertIn("Money in: 500.00", said, typed)
        self.assertIn("1. More money went out than came in: 900.00 out, 500.00 in.", said)
        self.assertIn("didn't keep", said)
        self.assertIn("- New work: 1. Open now: 1", said)
        self.assertNotIn("sk-proj-abcdefghij", said)

    def test_without_a_file_nothing_changed(self):
        self.task("CFO", "Report")
        said = PT._business_review_command("month")
        self.assertIn("not sales or money in the bank", said)
        self.assertNotIn("Money (", said)
        self.assertIn("Usage", PT._business_review_command("banana"))
        self.assertIn("Usage", PT._business_review_command("month please"))

    def test_plain_words_when_it_cannot(self):
        self.assertIn("There is no file at", PT._business_review_command("month /no/such/file.csv"))
        self.assertIn("I can read .xlsx and .csv", PT._business_review_command("month %s" % self.book("{}", "a.json")))

    def test_an_empty_board_still_gets_its_money(self):
        said = PT._business_review_command("week %s" % self.book(self.rows()))
        self.assertIn("Left over: -400.00", said)
        self.assertIn("Nothing was on the CEO board", said)

    def test_no_tool_takes_a_file_and_nothing_is_kept(self):
        out = call(tools.ceo_business_review, days=30, file="/etc/x.csv", spreadsheet=self.book(self.rows()))
        self.assertNotIn("money", out["review"])
        PT._business_review_command("month %s" % self.book(self.rows()))
        with T._connect() as conn:
            self.assertNotIn("My sales", "\n".join(conn.iterdump()))


class TestAskAgainOnHermes(base.TestRealHermes):
    """A Type 1 card Hermes gave up on: asked again, approved, back in line."""
    test_a_crash_is_seen_retried_then_given_up = None
    test_missed_hooks_and_an_archived_card = None

    def test_the_same_card_goes_back_in_line_only_after_a_new_yes(self):
        with self.hermes() as (kdb, disp, conn):
            run = T.create_task_run("Promo", "CEO")
            tid = self.task("CFO", "Pay the printer", run=run, approval_required=True)
            T.approve_task(tid, "owner")
            T.move_to_assigned(tid)
            self.assertTrue(kb.confirm_cards(run, kb.confirm_view(run)["code"], "owner (test)")["ok"])
            card = kb.start_on_board(run)["created"][0]["card_id"]
            self.crash(kdb, disp, conn, card)
            self.assertEqual(T.ask_again(tid), "hermes_retries")
            for _ in range(6):
                if kdb.get_task(conn, card).status == "blocked":
                    break
                self.crash(kdb, disp, conn, card)
            self.assertEqual(T.ask_again(tid), "asked")
            kb.start_on_board(run)
            kb.sync_run(run)
            self.assertEqual((kdb.get_task(conn, card).status, T.get_task(tid)["status"]), ("blocked", "proposed"))
            T.approve_task(tid, "owner")
            T.move_to_assigned(tid)
            kb.sync_run(run)
            self.assertEqual(T.get_task(tid)["status"], "assigned")      # the old failure doesn't stick to the new try
            out = kb.start_on_board(run)
            self.assertEqual([c["card_id"] for c in out["created"]], [card], out["said"])
            self.assertEqual((kdb.get_task(conn, card).status, T.get_kanban_link(card)["status"]), ("ready", "created"))
            kdb.claim_task(conn, card)
            kdb.complete_task(conn, card, summary="Paid.")
            self.assertEqual(T.get_task(tid)["status"], "completed")


if __name__ == "__main__":
    unittest.main()

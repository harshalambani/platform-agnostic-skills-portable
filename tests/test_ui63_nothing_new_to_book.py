"""UI-63: a bank or credit card run whose rows are all in GnuCash already no longer shows an error.

Made-up statements and books only; every file lands under pytest's tmp.
"""
# ruff: noqa: F811  (imported fixtures are used by name)
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

import hdfc_fixture_gen as fixture_gen
from agents.outputs import ReplyWithOutputs, extra_output
from agents.skill_cc_spend_booking import journal as J
from agents.skill_cc_spend_booking import report as R
from agents.skill_gnucash_pipeline import agent as P
from agents.skill_gnucash_pipeline.agent import run as pipeline_run
from tests.test_cc_spend_booking import (APR, BANK, CCP_PATH, FOOD, MAY, BookTxn, Guard, april_rows,
                                         basic, book_pay, go, may_rows, stmt, tie)
from tests.test_gnucash_dedup_account_scope import (_account_xml, _read_output_rows, _transaction_xml,
                                                    _write_book)
from tests.test_ui24_extra_outputs import _skill, dirs  # noqa: F401  (fixture)
from tests.test_ui54_run_history import hist  # noqa: F401  (fixture)
from tests.test_ui62_nothing_to_deliver import LINE, _assert_nothing_to_write, _last_record
from ui.tabs import _generic

OPENING = 100000                     # the made-up statement's opening balance
CARD_LINE = "There is nothing to import, so no import file was written."
NEW_LINE = "Nothing new to book: every journal that can be booked now is already in GnuCash."
WORKBOOK = SimpleNamespace(key="workbook", label="Run workbook", download_label="Download run workbook")


def _drive(monkeypatch, dirs, run_fn, extras=()):
    import agents.registry as registry
    skill = _skill(extras=extras)
    monkeypatch.setattr(registry, "load_run_function", lambda s: run_fn)
    monkeypatch.setattr(_generic._config, "materialize_legacy_config", lambda active: {})
    monkeypatch.setattr(_generic._runlog, "new_log_path", lambda name: dirs.tmp / "run.log")
    monkeypatch.setattr(_generic._runlog, "write_run_log", lambda *a, **k: None)
    return list(_generic._make_run_handler(skill)("ENT", "model"))[-1]


# ---- bank import ----------------------------------------------------------------------------

def _bank_run(tmp_path, out, leave_out=0, opening=None, later=False, edit=None):
    """The bank import of the made-up HDFC statement against a book holding all but the last
    `leave_out` of its rows. `opening` adds that balance before the statement, `later` an entry
    after it, `edit` changes the statement's CSV text."""
    csv_path = tmp_path / "syn_hdfc.csv"
    text = fixture_gen.build_csv_text()
    csv_path.write_text(edit(text) if edit else text, encoding="utf-8")
    accounts = [_account_xml("Root Account", "root", "ROOT", None),
                _account_xml("Assets", "asset", "ASSET", "root"),
                _account_xml("HDFC Bank - SYN0001", "hdfc", "BANK", "asset")]
    booked = fixture_gen.SYN_TRANSACTIONS[:len(fixture_gen.SYN_TRANSACTIONS) - leave_out]
    txns = []
    if opening is not None:
        txns.append(_transaction_xml("Opening", "2025-03-01 00:00:00 +0000", "hdfc", f"{opening * 100}/100"))
    if later:
        txns.append(_transaction_xml("A later entry", "2025-06-15 00:00:00 +0000", "hdfc", "1234500/100"))
    for _posting, value, narr, _ref, wdl, dep, _bal in booked:
        dd, mm, yy = value.split("/")
        amount = float(str(dep or 0).replace(",", "") or 0) - float(str(wdl or 0).replace(",", "") or 0)
        txns.append(_transaction_xml(narr, f"20{yy}-{mm}-{dd} 00:00:00 +0000", "hdfc",
                                     f"{round(amount * 100)}/100"))
    book = _write_book(tmp_path, accounts, txns)
    return pipeline_run(bank="HDFC", statement_files=str(csv_path), gnucash_file=book,
                        output_path=str(out), config_path=None)


def test_a_bank_import_with_every_row_booked_says_nothing_to_write(monkeypatch, dirs, hist):
    seen: list = []

    def run_fn(output_path="", **_kw):
        seen.append(_bank_run(dirs.tmp, output_path, opening=OPENING))
        return seen[-1]
    md, button, _ = _drive(monkeypatch, dirs, run_fn)
    assert seen[0].nothing_to_deliver is True and seen[0].withhold_primary is True
    _assert_nothing_to_write(md, button, dirs)
    assert "all transactions already in GnuCash" in md
    assert "Already in the book (left out)" in md                            # IMP-16 list stays
    for row in fixture_gen.SYN_TRANSACTIONS:
        assert row[2] in md
    assert _last_record(hist)["result"] == "ok" and _last_record(hist)["out"] == ""


def test_a_bank_import_with_one_new_row_is_as_before(tmp_path):              # NEGATIVE
    out = tmp_path / "out.csv"
    res = _bank_run(tmp_path, out, leave_out=1)
    assert not getattr(res, "nothing_to_deliver", False)
    assert not getattr(res, "withhold_primary", False)
    assert len(_read_output_rows(out)) == 1
    assert "all transactions already in GnuCash" not in res


def _bank_screen(monkeypatch, dirs, **kw):
    """(reply, screen) of a bank run with every row already in the book."""
    seen: list = []

    def run_fn(output_path="", **_kw):
        seen.append(_bank_run(dirs.tmp, output_path, **kw))
        return seen[-1]
    md = _drive(monkeypatch, dirs, run_fn)[0]
    assert seen[0].nothing_to_deliver is True and "Nothing to import." in seen[0]
    return seen[0], md


def _assert_needs_attention(md, hist):
    assert "Needs your attention" in md and "rag-warn" in md
    assert md.index("Needs your attention") < md.index("Nothing to import.")
    assert "### Nothing to write" not in md                                  # NEGATIVE
    assert _last_record(hist)["result"] == "attention"


def test_a_double_booking_is_not_lost_when_every_row_is_booked(monkeypatch, dirs, hist):
    real = P._get_gnucash_account_balance

    def doubled(*a, **k):
        return dict(real(*a, **k), double_booking=["Made-up Entity"])
    monkeypatch.setattr(P, "_get_gnucash_account_balance", doubled)
    reply, md = _bank_screen(monkeypatch, dirs, opening=OPENING)
    red = [ln for ln in reply.splitlines() if "RED FLAG" in ln]
    assert len(red) == 1 and red[0].startswith("\U0001f534 RED FLAG: account number")
    steps = reply.split("Nothing to import.")[1].split("**Next:**")[0]
    assert steps.strip().startswith("\U0001f534 RED FLAG")                     # first of the step lines
    assert reply.count("Already in the book (left out)") == 1
    _assert_needs_attention(md, hist)


def test_a_running_balance_mismatch_is_not_lost(monkeypatch, dirs, hist):
    reply, md = _bank_screen(monkeypatch, dirs, opening=OPENING,
                             edit=lambda t: t.replace(",140000.00", ",140001.00"))
    assert "Running balance: 1 mismatch(es)" in reply
    _assert_needs_attention(md, hist)


def test_an_opening_gap_is_not_lost(monkeypatch, dirs, hist):
    reply, md = _bank_screen(monkeypatch, dirs)                              # no opening balance in the book
    assert "Opening balance gap detected" in reply
    assert "\u26a0 unreconciled 100000.00" in reply and "before the statement's first date" in reply
    assert "CLOSING BALANCE" not in reply
    _assert_needs_attention(md, hist)


@pytest.mark.parametrize("later", [False, True])
def test_every_row_booked_and_nothing_wrong_stays_calm(monkeypatch, dirs, hist, later):
    # later=True: an older statement run again while the book has later entries
    reply, md = _bank_screen(monkeypatch, dirs, opening=OPENING, later=later)
    assert "### Nothing to write" in md and "Needs your attention" not in md
    assert "Running balance: OK" in reply                                    # the step lines are shown
    for gone in ("\U0001f534", "unreconciled", "MISMATCH", "RED FLAG"):
        assert gone not in reply, gone                                       # NEGATIVE
    assert _last_record(hist)["result"] == "ok"


def test_only_a_red_flag_line_turns_red_by_the_new_word():
    lines = ["RED FLAG: made-up", "a **bold** line", "\u26a0 made-up", "reference flag made-up"]
    assert P._steps_summary(lines) == ("\U0001f534 RED FLAG: made-up  \n\U0001f7e2 a bold line  \n"
                                       "\U0001f7e1 \u26a0 made-up  \n\U0001f7e2 reference flag made-up")


# the step lines of this run as printed before UI-63
ONE_NEW_STEPS = "\n".join([
    '## HDFC \u2192 GnuCash pipeline complete',
    '',
    '\U0001f7e2 Step 1 \u2014 HDFC: extracting statement to canonical CSV  ',
    '\U0001f7e2 Running balance: OK (100000.00 \u2192 140000.00)  ',
    "\U0001f7e1 Balance check \u2014 \u26a0 Opening balance gap detected (GnuCash before the statement=0.00, statement=100000.00, diff=100000.00). Dedup below will attempt to reconcile overlapping transactions; if it doesn't, this gap carries into the final verdict.  ",
    '\U0001f7e2 Duplicate check \u2014 4 already in GnuCash (removed), 1 new (will be mapped)  ',
    '\U0001f7e2 Already in the book (left out): 4 row(s)',
    '- 2025-04-01 | 50000.00 | NEFT SALARY CREDIT-SYNCO',
    '- 2025-04-02 | -2000.00 | UPI-GROCERY STORE-GROC@OKHDFC',
    '- 2025-04-03 | -5000.00 | ACH D- BD-SYNTH MF-SIP0001',
    '- 2025-04-04 | 500.00 | UPI-REFUND ORDER-SYNSHOP@OKHDFC  ',
    '\U0001f7e2 Bank account: `Assets:HDFC Bank - SYN0001`  ',
    '\U0001f7e2 Step 3 \u2014 GnuCash: mapping accounts from `book.gnucash`  ',
    '\U0001f7e2 Step 3 result -- 1 statement row(s) mapped (1 to Suspense, 0 with no account)  ',
    '\U0001f7e2 Contra check -- no cross-bank transfers in the final output  ',
    '\U0001f7e1 \u26a0\ufe0f Opening gap detected (pre-existing, reported separately): the book opens at 0.00 but the statement at 100000.00 (difference -100000.00). The gate below checks the movements.  ',
    '\U0001f7e2 Closing-balance gate -- PASS: The projected book balance equals the statement balance at every month end and at the end.  ',
    "\U0001f7e2 Import this file into GnuCash: `out_bank_base.csv` (1 rows; bank as the base Account, so GnuCash's duplicate check compares against THIS bank).  ",
    '\U0001f7e1 Step 6 result \u2014 final balance check: \u26a0 unreconciled 100000.00 \u2014 opening-balance adjustment or investigate. (Post-import book=40000.00, statement closing=140000.00, diff=100000.00.)',
])


def test_a_normal_reply_reads_as_before(tmp_path):                           # NEGATIVE
    res = _bank_run(tmp_path, tmp_path / "out.csv", leave_out=1)
    assert res.split("\n\n---\n\n")[0] == ONE_NEW_STEPS


# ---- credit card ----------------------------------------------------------------------------

def _booked_from(rows):
    """Book entries for the journals of an earlier run's import file."""
    out = []
    for i, r in enumerate(rows):
        w = r["Amount (Withdrawal)"]
        amt = float(w) if w else -float(r["Amount Negated (Deposit)"])
        out.append(BookTxn(f"b{i}", date(2025, 5, 12), "x", r["Transaction ID"],
                           ((r["Account"], amt), (CCP_PATH, -amt))))
    return out


def _second_run(tmp_path, monkeypatch, keep=None, more=(), **kw):
    """Run once, book what it wrote (all, or the first `keep`), run again."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _r, rows, _c, _ = basic(tmp_path / "a", monkeypatch)
    assert rows
    txns = [book_pay("p1", 1900, date(2025, 5, 12))] + _booked_from(rows[:keep]) + list(more)
    return basic(tmp_path / "b", monkeypatch, txns=txns, **kw)


def test_a_card_run_with_everything_booked_says_so(tmp_path, monkeypatch):
    reply, rows, _c, out = _second_run(tmp_path, monkeypatch)
    assert rows == [] and not out.exists()
    assert reply.nothing_to_deliver is True and reply.withhold_primary is True
    # the May statement waits for its payment, so the line says so
    assert str(reply).startswith(NEW_LINE + " 1 statement(s) wait for their payment and are booked after it.")
    assert "everything found" not in reply                                   # NEGATIVE
    assert "after: 0.00" in reply and "completed successfully" in reply
    assert out.with_name(out.stem + "_report.xlsx").is_file()


def test_the_card_screen_offers_the_workbook_and_shows_no_error(monkeypatch, dirs, hist):
    def run_fn(output_path="", **_kw):
        work = dirs.tmp / "work"
        work.mkdir()
        reply, _rows, _c, out = _second_run(work, monkeypatch)
        monkeypatch.setattr(_generic._config, "output_dir", lambda: out.parent)
        return reply
    md, button, _path, book_btn, paths = _drive(monkeypatch, dirs, run_fn, extras=(WORKBOOK,))
    assert "### Nothing to write" in md and CARD_LINE in md and LINE not in md
    assert "Files written by this run" in md and "_report.xlsx" in md
    assert not button.get("interactive") and not button.get("value")
    for gone in ("Error", "did not finish", "Not ready to import", "rag-error", "rag-warn",
                 "Journals to import"):
        assert gone not in md, gone                                          # NEGATIVE
    rec = _last_record(hist)
    assert rec["result"] == "ok" and rec["out"] == ""
    # the workbook button: enabled with the staged copy
    staged = list(dirs.stage.iterdir())
    assert [p.name.endswith("_report.xlsx") for p in staged] == [True]


def test_the_workbook_button_is_enabled(monkeypatch, dirs, hist):
    xlsx = dirs.out / "made-up_report.xlsx"
    xlsx.write_bytes(b"made-up")
    reply = ReplyWithOutputs(NEW_LINE, [extra_output("workbook", str(xlsx))], True, True)
    import agents.registry as registry
    skill = _skill(extras=(WORKBOOK,))
    monkeypatch.setattr(registry, "load_run_function", lambda s: lambda **_k: reply)
    monkeypatch.setattr(_generic._config, "materialize_legacy_config", lambda active: {})
    monkeypatch.setattr(_generic._runlog, "new_log_path", lambda name: dirs.tmp / "run.log")
    monkeypatch.setattr(_generic._runlog, "write_run_log", lambda *a, **k: None)
    steps = list(_generic._make_run_handler(skill)("ENT", "model"))
    buttons = [s[3] for s in steps]
    assert any(b.get("interactive") and str(b.get("value")).endswith("_report.xlsx") for b in buttons)


def test_a_red_flag_in_a_nothing_new_reply_comes_first(monkeypatch, dirs, hist):
    xlsx = dirs.out / "made-up_report.xlsx"
    xlsx.write_bytes(b"made-up")
    reply = ReplyWithOutputs("RED FLAG: a made-up double booking.\n" + NEW_LINE,
                             [extra_output("workbook", str(xlsx))], True, True)
    md = _drive(monkeypatch, dirs, lambda **_k: reply, extras=(WORKBOOK,))[0]
    assert "Needs your attention - 1 item(s) below need a decision" in md and "rag-warn" in md
    assert md.index("Needs your attention") < md.index(CARD_LINE)
    assert "Nothing to write" not in md                                      # NEGATIVE
    assert _last_record(hist)["result"] == "attention"


def test_a_card_run_with_one_new_row_is_as_before(tmp_path, monkeypatch):    # NEGATIVE
    reply, rows, _c, out = _second_run(tmp_path, monkeypatch, keep=-1)
    assert len(rows) == 1 and out.is_file()
    assert reply.nothing_to_deliver is False and reply.withhold_primary is False
    assert "Nothing new to book" not in reply


def _held(reply):
    assert reply.nothing_to_deliver is False                                 # NEGATIVE
    assert reply.withhold_primary is True
    assert "Nothing new to book" not in reply


def test_booked_rows_beside_an_unmatched_payment_are_not_nothing_new(tmp_path, monkeypatch):
    reply, rows, _c, _ = _second_run(tmp_path, monkeypatch, more=[book_pay("p9", 555, date(2025, 5, 25))])
    assert rows == [] and "match no statement" in reply
    _held(reply)


def test_booked_rows_with_the_tie_out_off_are_not_nothing_new(tmp_path, monkeypatch):
    hand = BookTxn("h", date(2025, 5, 14), "made-up", "", ((CCP_PATH, -70.0), (BANK, 70.0)))
    reply, rows, _c, _ = _second_run(tmp_path, monkeypatch, more=[hand])
    assert rows == [] and "other: -70.00" in reply and "NOT complete" in reply
    _held(reply)


def test_a_part_paid_statement_is_not_nothing_new(tmp_path, monkeypatch):
    s1, s2 = stmt(APR, april_rows()), stmt(MAY, may_rows(pay=1000.0))
    reply, rows, _c, _ = go(tmp_path, monkeypatch, [s1, s2], [tie(s1, printed=1900.0), tie(s2, printed=1200.0)],
                            [book_pay("p1", 1000, date(2025, 5, 12))])
    assert rows == [] and "PARTLY SETTLED" in reply
    _held(reply)


def test_withheld_spends_are_not_nothing_new(tmp_path, monkeypatch):
    monkeypatch.setattr(Guard, "blocked", {FOOD: "hidden", "Expenses:Shopping": "hidden"})
    s1 = stmt(APR, [r for r in april_rows() if r.kind != "fee"])
    s2 = stmt(MAY, may_rows(pay=1800.0))
    reply, rows, _c, _ = go(tmp_path, monkeypatch, [s1, s2], [tie(s1, printed=1800.0), tie(s2, printed=300.0)],
                            [book_pay("p1", 1800, date(2025, 5, 12))])
    assert rows == [] and "WITHHELD" in reply
    _held(reply)


def test_nothing_booked_and_nothing_ready_is_not_nothing_new(tmp_path, monkeypatch):
    s1 = stmt(APR, april_rows())
    reply, rows, _c, _ = go(tmp_path, monkeypatch, [s1], [tie(s1, printed=1900.0)], [])
    assert rows == [] and "AWAITING PAYMENT" in reply
    _held(reply)


def _all_booked():
    j = J.Journal.__new__(J.Journal)
    j.status = J.ST_BOOKED
    return R.RunReport(journals=[j], statements_read=1)


HELD_BACK = {
    "ai_stop": "made-up stop",
    "pool_failure": "made-up gap",
    "split_refused": [(None, "sub", "why")],
    "issues": ["made-up issue"],
    "unmatched_payments": [(None, "why")],
    "lines_unmatched": [None],
    "ambiguous": [{}],
    "cred_email_held": [None],
    "cred_email": SimpleNamespace(open_count=1),
    "refused": [(None, None)],
    "untied": [(None, None)],
    "csv_refused": [("f", "why")],
    "held": [("f", "card", "why")],
    "csv_lines_unmatched": [None],
    "unpaid": [None],
    "partly_booked": [(None, "why")],
    "emi": {"rows": [None]},
    "settlements": [SimpleNamespace(status="PARTLY SETTLED")],
    "tie": {"other": 70.0, "tol": 1.0},
}


@pytest.mark.parametrize("field", sorted(HELD_BACK))
def test_each_held_back_reason_rules_out_nothing_new(field):
    rep = _all_booked()
    assert rep.nothing_new is True
    setattr(rep, field, HELD_BACK[field])
    assert rep.nothing_new is False                                          # NEGATIVE


@pytest.mark.parametrize("status", [J.ST_EMI, J.ST_BLOCKED, J.ST_NO_ACCOUNT, J.ST_REVIEW, J.ST_POSSIBLY,
                                    J.ST_READY])
def test_a_journal_that_is_not_booked_rules_out_nothing_new(status):
    rep = _all_booked()
    other = J.Journal.__new__(J.Journal)
    other.status = status
    rep.journals.append(other)
    assert rep.nothing_new is False                                          # NEGATIVE


def test_an_empty_report_is_not_nothing_new():
    assert R.RunReport().nothing_new is False                                # NEGATIVE
    assert R.RunReport(prepaid_earlier=[None]).nothing_new is False          # no statement read
    assert R.RunReport(prepaid_earlier=[None], statements_read=1).nothing_new is True

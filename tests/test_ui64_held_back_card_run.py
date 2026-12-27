"""UI-64: a card run held back until something is settled says so and offers its workbook, not an error.

Made-up statements and books only; every file lands under pytest's tmp.
"""
# ruff: noqa: F811  (imported fixtures are used by name)
from __future__ import annotations

from datetime import date

import pytest

from agents.outputs import ReplyWithOutputs, extra_output
from agents.skill_cc_spend_booking import agent as ccsb
from agents.skill_cc_spend_booking import journal as J
from agents.skill_cc_spend_booking import report as R
from tests.test_cc_spend_booking import (APR, BANK, CCP_PATH, FOOD, MAY, BookTxn, Guard, april_rows,
                                         basic, book_pay, go, may_rows, stmt, tie)
from tests.test_ui24_extra_outputs import dirs  # noqa: F401  (fixture)
from tests.test_ui54_run_history import hist  # noqa: F401  (fixture)
from tests.test_ui62_nothing_to_deliver import _last_record
from tests.test_ui63_nothing_new_to_book import (HELD_BACK, WORKBOOK, _all_booked, _drive, _second_run)
from ui.tabs import _generic

HELD_LINE = "Nothing can be imported yet. The reason is below."
NO_JOURNAL = ("Nothing to import: no card journal was found for this range. Check the dates and the "
              "statement folder.")


# ---- the card runs ----------------------------------------------------------------------------

def _unmatched(tmp_path, monkeypatch):
    return _second_run(tmp_path, monkeypatch, more=[book_pay("p9", 555, date(2025, 5, 25))])


def _tie_off(tmp_path, monkeypatch):
    hand = BookTxn("h", date(2025, 5, 14), "made-up", "", ((CCP_PATH, -70.0), (BANK, 70.0)))
    return _second_run(tmp_path, monkeypatch, more=[hand])


def _part_paid(tmp_path, monkeypatch):
    s1, s2 = stmt(APR, april_rows()), stmt(MAY, may_rows(pay=1000.0))
    return go(tmp_path, monkeypatch, [s1, s2], [tie(s1, printed=1900.0), tie(s2, printed=1200.0)],
              [book_pay("p1", 1000, date(2025, 5, 12))])


def _withheld(tmp_path, monkeypatch):
    monkeypatch.setattr(Guard, "blocked", {FOOD: "hidden", "Expenses:Shopping": "hidden"})
    s1 = stmt(APR, [r for r in april_rows() if r.kind != "fee"])
    s2 = stmt(MAY, may_rows(pay=1800.0))
    return go(tmp_path, monkeypatch, [s1, s2], [tie(s1, printed=1800.0), tie(s2, printed=300.0)],
              [book_pay("p1", 1800, date(2025, 5, 12))])


def _pool_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(ccsb.SP, "moves_problem", lambda splits: "made-up gap")
    return basic(tmp_path, monkeypatch)


def _awaiting(tmp_path, monkeypatch):
    s1 = stmt(APR, april_rows())
    return go(tmp_path, monkeypatch, [s1], [tie(s1, printed=1900.0)], [])


def _nothing_at_all(tmp_path, monkeypatch):
    return go(tmp_path, monkeypatch, [], [], [])


def _screen(monkeypatch, dirs, make):
    """(reply, final screen, out path) of the card run `make` behind the real run handler."""
    seen: list = []

    def run_fn(output_path="", **_kw):
        work = dirs.tmp / "work"
        work.mkdir()
        reply, _rows, _c, out = make(work, monkeypatch)
        monkeypatch.setattr(_generic._config, "output_dir", lambda: out.parent)
        seen.append((reply, out))
        return reply
    final = _drive(monkeypatch, dirs, run_fn, extras=(WORKBOOK,))
    return seen[0][0], final, seen[0][1]


def _assert_held_screen(dirs, final, out, head):
    md, button, _path, book_btn, _paths = final
    assert head in md and HELD_LINE in md
    assert md.index(head.lstrip("# ")) < md.index(HELD_LINE) < md.index("Files written by this run")
    assert md.index("Files written by this run") < md.index("Full log:") < md.index("\n---")
    assert "_report.xlsx" in md
    for gone in ("Error", "did not finish", "Nothing to write", "rag-error", "Not ready to import",
                 "The run finished", "Click **"):
        assert gone not in md, gone                                          # NEGATIVE
    assert not button.get("interactive") and not button.get("value")        # no import file offered
    assert book_btn.get("interactive") and str(book_btn.get("value")).endswith("_report.xlsx")
    assert [p.name.endswith("_report.xlsx") for p in dirs.stage.iterdir()] == [True]
    assert not out.exists()


@pytest.mark.parametrize("make", [_unmatched, _tie_off, _part_paid, _withheld, _pool_failure])
def test_a_held_back_run_needs_attention_and_offers_the_workbook(monkeypatch, dirs, hist, make):
    reply, final, out = _screen(monkeypatch, dirs, make)
    assert reply.held_back is True and reply.nothing_to_deliver is False
    n = _generic._attention_count(reply)
    assert n >= 1
    _assert_held_screen(dirs, final, out, f"Needs your attention - {n} item(s) below need a decision")
    assert "rag-warn" in final[0] and "Nothing to import yet" not in final[0].split("\n---")[0]
    rec = _last_record(hist)
    assert rec["result"] == "attention" and rec["out"] == ""


@pytest.mark.parametrize("make, first", [
    (_awaiting, "Nothing to import yet: 1 statement(s) wait for their payment and are booked after it."),
    (_nothing_at_all, NO_JOURNAL)])
def test_a_held_back_run_with_no_open_item_says_why(monkeypatch, dirs, hist, make, first):
    reply, final, out = _screen(monkeypatch, dirs, make)
    assert reply.held_back is True and str(reply).startswith(first + "\n\n")
    assert _generic._attention_count(reply) == 0
    _assert_held_screen(dirs, final, out, "### Nothing to import yet")
    assert "Needs your attention" not in final[0]                            # NEGATIVE
    rec = _last_record(hist)
    assert rec["result"] == "ok" and rec["out"] == "" and rec["why"] == first


# ---- every reason counts as an open item -------------------------------------------------------

def _headline_only(monkeypatch):
    # every reason's own block is left out: the headline alone must be counted
    for name in ("email_clash_block", "pool_block", "held_block", "not_tied_block", "ai_stop_block",
                 "red_flag_block", "email_block", "prepay_block", "fee_block", "large_spend_block",
                 "statement_block", "emi_block", "tie_block", "payment_statement_block"):
        monkeypatch.setattr(R, name, lambda rep: "")


@pytest.mark.parametrize("field", sorted(HELD_BACK))
def test_each_held_back_reason_is_counted(monkeypatch, field):
    _headline_only(monkeypatch)
    rep = _all_booked()
    setattr(rep, field, HELD_BACK[field])
    msg = R.build_message(rep)
    assert _generic._attention_count(msg) >= 1
    assert "Nothing to import" not in msg                                    # NEGATIVE: no new line


@pytest.mark.parametrize("status", [J.ST_EMI, J.ST_BLOCKED, J.ST_NO_ACCOUNT, J.ST_REVIEW])
def test_a_withheld_journal_is_counted(monkeypatch, status):
    _headline_only(monkeypatch)
    j = J.Journal.__new__(J.Journal)
    j.status = status
    assert _generic._attention_count(R.build_message(R.RunReport(journals=[j]))) >= 1


# ---- what stays as it was ----------------------------------------------------------------------

@pytest.mark.parametrize("more", [(), (book_pay("p9", 555, date(2025, 5, 25)),)])
def test_a_run_with_a_ready_journal_still_offers_the_import_file(tmp_path, monkeypatch, more):   # NEGATIVE
    reply, rows, _c, out = _second_run(tmp_path, monkeypatch, keep=-1, more=list(more))
    assert len(rows) == 1 and out.is_file()
    assert reply.held_back is False and reply.withhold_primary is False and reply.nothing_to_deliver is False
    assert not str(reply).startswith("Nothing to import")


def test_a_ready_run_with_open_items_keeps_the_download_on_screen(monkeypatch, dirs, hist):    # NEGATIVE
    seen: list = []

    def run_fn(output_path="", **_kw):
        work = dirs.tmp / "work"
        work.mkdir()
        reply, _rows, _c, out = _second_run(work, monkeypatch, keep=-1,
                                            more=[book_pay("p9", 555, date(2025, 5, 25))])
        with open(output_path, "wb") as f:                  # the handler's own path
            f.write(out.read_bytes())
        seen.append(reply)
        return reply
    md, button = _drive(monkeypatch, dirs, run_fn, extras=(WORKBOOK,))[:2]
    assert "before you use the output" in md and HELD_LINE not in md
    assert button.get("interactive") and button.get("value")


def test_a_run_with_everything_booked_still_says_nothing_to_write(monkeypatch, dirs, hist):    # NEGATIVE
    reply, final, _out = _screen(monkeypatch, dirs, _second_run)
    assert reply.held_back is False
    assert "### Nothing to write" in final[0] and HELD_LINE not in final[0]
    assert "Nothing to import yet" not in final[0]


def test_an_early_error_stays_an_error(monkeypatch, dirs, hist):                               # NEGATIVE
    seen: list = []

    def run_fn(output_path="", **_kw):
        seen.append(ccsb.run(str(dirs.tmp), "", "", output_path, "Custom date range",
                             "2025-04-01", "2025-05-31"))
        return seen[-1]
    md, button = _drive(monkeypatch, dirs, run_fn, extras=(WORKBOOK,))[:2]
    assert seen[0].held_back is False and "pick the entity" in seen[0]
    assert "did not finish successfully" in md and HELD_LINE not in md
    assert not button.get("interactive") and list(dirs.stage.iterdir()) == []
    assert _last_record(hist)["result"] == "failed"


def _fake(dirs, text, **flags):
    xlsx = dirs.out / "made-up_report.xlsx"
    xlsx.write_bytes(b"made-up")
    return ReplyWithOutputs(text, [extra_output("workbook", str(xlsx))], True, **flags)


def test_a_held_back_flag_on_a_failed_reply_is_not_believed(monkeypatch, dirs, hist):          # NEGATIVE
    reply = _fake(dirs, "ERROR: made-up failure.", held_back=True)
    md = _drive(monkeypatch, dirs, lambda **_k: reply, extras=(WORKBOOK,))[0]
    assert "did not finish successfully" in md and HELD_LINE not in md
    assert _last_record(hist)["result"] == "failed" and list(dirs.stage.iterdir()) == []


def test_another_skill_writing_no_file_still_shows_the_error(monkeypatch, dirs, hist):         # NEGATIVE
    md = _drive(monkeypatch, dirs, lambda **_k: "Made-up reply.")[0]
    assert "did not finish successfully" in md and "Nothing to import yet" not in md
    assert _last_record(hist)["result"] == "failed"


def test_an_old_file_at_the_output_path_is_left_alone(monkeypatch, dirs, hist):                # NEGATIVE
    seen: list = []
    reply = _fake(dirs, "Made-up reason.", held_back=True)

    def run_fn(output_path="", **_kw):
        with open(output_path, "wb") as f:
            f.write(b"old")
        seen.append(output_path)
        return reply
    md, button = _drive(monkeypatch, dirs, run_fn, extras=(WORKBOOK,))[:2]
    assert "### Nothing to import yet" in md
    assert not button.get("interactive") and not button.get("value")
    with open(seen[0], "rb") as f:
        assert f.read() == b"old"
    assert [p.name for p in dirs.stage.iterdir()] == ["made-up_report.xlsx"]
    assert _last_record(hist)["out"] == ""


def test_the_flag_is_off_unless_asked_for():
    assert ReplyWithOutputs("x", (), True, False).held_back is False

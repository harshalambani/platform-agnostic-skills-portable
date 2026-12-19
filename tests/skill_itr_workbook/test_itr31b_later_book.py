"""
tests/skill_itr_workbook/test_itr31b_later_book.py -- ITR-31 Part B.

The next year's book (read only) adds self-assessment tax paid after 31 March to Taxes Paid, lists
advance tax and unusual income dated after 31 March for review, and says so plainly when there is no
next book. Synthetic data only.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

import book_tree
import configs
import fixture_gen as fg
import later_book as lb
import parse_gnucash as pg
import schedules as sch
from mapping import ResolvedLeaf

FY = "2024-25"
END = date(2025, 3, 31)
G = fg.later_guid

TAGS = {"adv": "TAXPAID_ADV", "sat": "TAXPAID_SAT", "tdsrec": "TAXPAID_TDS_INTEREST",
        "salary": "SALARY_GROSS", "rent": "HP_RENT", "interest": "OS_INTEREST_BANK"}


def _resolved(extra=None):
    tags = dict(TAGS)
    tags.update(extra or {})
    return {G(k): ResolvedLeaf(G(k), k, tag, []) for k, tag in tags.items()}


def _later(tmp_path, after, name="next.gnucash"):
    path = fg.write_book(tmp_path / name, fg.build_later_book(after))
    book = pg.parse_book(path)
    latest = max(t.date_posted for t in book.transactions)
    return lb.LaterBook(path=path, fy="2025-26", book=book, latest=latest)


def _filing():
    book = pg.parse_book_text(fg.build_later_book([]))
    tree = book_tree.tree_from_book(book, END)
    return book, tree, {n.guid: n for n in tree.all_nodes() if n.guid}


def _taxes(later_findings=None, resolved=None):
    book, tree, nodes = _filing()
    return sch.build_taxes_paid(resolved or _resolved(), nodes, None, None, book, FY, later=later_findings)


def _findings(tmp_path, after, resolved=None):
    later = _later(tmp_path, after)
    return lb.collect(later, "note", FY, resolved or _resolved())


def _entities(tmp_path, books):
    ents = {"SYN-IND": configs.EntityProfile(key="SYN-IND", name="Syn Ind", pan="ABCDE1234X",
                                             status="Individual", books=books)}
    path = tmp_path / "itr" / "entities.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(configs.dump_entities(ents), encoding="utf-8")
    return path


# --- the base: what the filing year alone shows -----------------------------------------------

def test_the_year_alone_counts_only_the_31_march_entry():
    tp = _taxes()
    assert tp.self_assessment_tax == 1500.0 and tp.advance_tax == 3000.0 and tp.total == 4500.0 + 100.0
    assert [(r["date"], r["amount"]) for r in tp.sat_on_year_end] == [(date(2025, 3, 31), 1500.0)]
    assert tp.sat_after_year_end == [] and tp.advance_after_year_end == []


# --- B1: self-assessment tax is counted by payment date ----------------------------------------

def test_in_year_sat_before_31_march_is_not_counted_and_is_listed():          # NEGATIVE
    tp = _taxes()
    assert [(r["date"], r["amount"]) for r in tp.sat_in_year_not_counted] == [
        (date(2024, 7, 15), 2500.0), (date(2025, 3, 20), 2000.0)]
    assert tp.self_assessment_tax == 1500.0                                   # not 2500 + 2000 + 1500


def test_sat_after_year_end_is_added_with_its_date(tmp_path):
    tp = _taxes(_findings(tmp_path, [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])]))
    assert tp.self_assessment_tax == 1500.0 + 4500.0
    assert tp.total == 4600.0 + 4500.0
    assert [(r["date"], r["amount"]) for r in tp.sat_after_year_end] == [(date(2025, 5, 10), 4500.0)]


def test_a_31_march_entry_is_counted_once_though_the_next_book_holds_it_too(tmp_path):   # NEGATIVE
    tp = _taxes(_findings(tmp_path, [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])]))
    assert [r["date"] for r in tp.sat_after_year_end] == [date(2025, 5, 10)]
    assert tp.self_assessment_tax == 6000.0                                   # 1500 + 4500, not 1500 + 1500 + 4500
    only_copy = _taxes(_findings(tmp_path, []))
    assert only_copy.self_assessment_tax == 1500.0 and only_copy.sat_after_year_end == []


def test_sat_after_the_next_31_march_is_not_counted(tmp_path):               # NEGATIVE
    tp = _taxes(_findings(tmp_path, [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)]),
                                      ("2026-04-02", "SAT", [("sat", 700.0), ("bank", -700.0)])]))
    assert tp.self_assessment_tax == 6000.0 and [r["amount"] for r in tp.sat_after_year_end] == [4500.0]


def test_a_sat_account_with_no_balance_in_the_year_is_found_in_the_next_book(tmp_path):   # NEGATIVE
    after = [("2025-06-01", "SAT", [("sat_new", 800.0), ("bank", -800.0)])]
    entries = {G("sat_new"): configs.MappingEntry(guid=G("sat_new"), path="Expense/Self Assessment Tax 2",
                                                   tag="TAXPAID_SAT")}
    later = _later(tmp_path, after)
    without = lb.collect(later, "n", FY, _resolved())                       # the year's tree alone cannot see it
    assert without.sat_paid == []
    found = lb.collect(later, "n", FY, _resolved(), entries)
    assert [r["amount"] for r in found.sat_paid] == [800.0]
    assert _taxes(found).self_assessment_tax == 1500.0 + 800.0


def test_the_mapping_is_applied_by_its_own_rules_never_by_name(tmp_path):    # NEGATIVE
    after = [("2025-06-01", "SAT", [("sat_new", 800.0), ("bank", -800.0)])]
    other = {G("sat_new"): configs.MappingEntry(guid=G("sat_new"), path="x", tag="PERSONAL")}
    found = lb.collect(_later(tmp_path, after), "n", FY, _resolved(), other)
    assert found.sat_paid == []                      # called "Self Assessment Tax 2" but mapped otherwise


def test_no_next_book_counts_the_31_march_entries_only():                    # NEGATIVE
    none = _taxes(lb.collect(None, "no next book", FY, _resolved()))
    assert none.self_assessment_tax == 1500.0 and none.sat_after_year_end == []
    assert len(none.sat_in_year_not_counted) == 2
    assert none.later_note == "no next book"


def test_the_interest_inputs_do_not_move(tmp_path):                          # NEGATIVE: 234A/B/C stay as they are
    base = _taxes(lb.collect(None, "n", FY, _resolved()))
    tp = _taxes(_findings(tmp_path, [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])]))
    fields = ("advance_tax", "advance_tax_cumulative", "advance_tax_window_nets", "tds_salary", "tds_interest",
              "tds_dividend", "tds_partner", "tds_other", "tcs")
    assert [getattr(tp, f) for f in fields] == [getattr(base, f) for f in fields]
    import inspect
    assert "self_assessment_tax" not in inspect.getsource(sch.build_interest_234)


# --- B1: advance tax after year end is listed only --------------------------------------------

def test_advance_tax_after_year_end_is_listed_never_credited(tmp_path):
    base = _taxes()
    tp = _taxes(_findings(tmp_path, [("2025-06-12", "Advance tax", [("adv", 4000.0), ("bank", -4000.0)])]))
    assert [(r["date"], r["amount"]) for r in tp.advance_after_year_end] == [(date(2025, 6, 12), 4000.0)]
    assert tp.advance_tax == base.advance_tax == 3000.0                  # NEGATIVE: April-June payment not credited
    assert tp.advance_tax_cumulative == base.advance_tax_cumulative       # and not in the 234C windows
    assert tp.advance_tax_window_nets == base.advance_tax_window_nets
    assert tp.total == base.total


# --- B2: the "dated after year end" review list ------------------------------------------------

def test_late_booked_kinds_are_listed_whatever_the_amount(tmp_path):
    f = _findings(tmp_path, [("2025-05-02", "Interest credited late", [("bank", 450.0), ("tdsrec", 50.0),
                                                                        ("interest", -500.0)])])
    assert [(r["path"], r["amount"]) for r in f.income_review] == [("Income/Interest", 500.0)]


def test_big_income_is_listed_at_the_threshold_and_small_is_not(tmp_path):
    f = _findings(tmp_path, [
        ("2025-05-03", "Consulting fee", [("bank", lb.REVIEW_THRESHOLD), ("consulting", -lb.REVIEW_THRESHOLD)]),
        ("2025-05-04", "Small fee", [("bank", lb.REVIEW_THRESHOLD - 1), ("consulting", -(lb.REVIEW_THRESHOLD - 1))]),
    ])
    assert [r["amount"] for r in f.income_review] == [lb.REVIEW_THRESHOLD]


def test_recurring_salary_and_rent_in_april_are_not_listed(tmp_path):     # NEGATIVE
    f = _findings(tmp_path, [
        ("2025-04-28", "Salary", [("bank", 50000.0), ("salary", -50000.0)]),
        ("2025-04-05", "Rent received", [("bank", 20000.0), ("rent", -20000.0)]),
    ])
    assert f.income_review == []


def test_the_review_list_changes_no_figure(tmp_path):                     # NEGATIVE
    base = _taxes()
    f = _findings(tmp_path, [("2025-05-03", "Consulting fee", [("bank", 90000.0), ("consulting", -90000.0)])])
    tp = _taxes(f)
    assert [r["amount"] for r in tp.income_review_after_year_end] == [90000.0]
    assert (tp.total, tp.self_assessment_tax, tp.advance_tax, tp.tds_interest) == (
        base.total, base.self_assessment_tax, base.advance_tax, base.tds_interest)
    book, tree, _ = _filing()
    assert {n.path: n.total for n in tree.all_nodes()} == {n.path: n.total for n in book_tree.tree_from_book(book, END).all_nodes()}


def test_the_threshold_is_a_named_constant_shown_in_the_header(tmp_path):
    assert lb.REVIEW_THRESHOLD == 10000.0
    tp = _taxes(_findings(tmp_path, [("2025-05-03", "Fee", [("bank", 90000.0), ("consulting", -90000.0)])]))
    import write_workbook as ww
    wb = Workbook()
    ww.write_taxes_paid_sheet(wb, tp)
    text = "\n".join(str(c.value) for row in wb["TaxesPaid"].iter_rows() for c in row if c.value is not None)
    assert "Check: dated after year end" in text and "Rs 10,000" in text


def test_sheet_shows_paid_after_year_end_with_dates(tmp_path):
    tp = _taxes(_findings(tmp_path, [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)]),
                                      ("2025-06-12", "Advance", [("adv", 4000.0), ("bank", -4000.0)])]))
    import write_workbook as ww
    wb = Workbook()
    layout = ww.write_taxes_paid_sheet(wb, tp)
    ws = wb["TaxesPaid"]
    text = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "Paid after year end" in text and "2025-05-10" in text and "NOT added" in text and "2025-06-12" in text
    assert ws[layout["total"]].value == tp.total                          # rows above did not move


# --- the reader: no next book is a plain line, never an error ---------------------------------

def test_no_next_book_registered_is_one_plain_line(tmp_path):
    path = _entities(tmp_path, {FY: str(tmp_path / "x.gnucash")})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    assert later is None and "2025-26" in note and "not registered" in note and "ERROR" not in note
    assert lb.collect(later, note, FY, _resolved()).sat_paid == []


def test_registered_next_book_is_read(tmp_path):
    nxt = fg.write_book(tmp_path / "n.gnucash", fg.build_later_book(
        [("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])]))
    path = _entities(tmp_path, {FY: str(tmp_path / "x.gnucash"), "2025-26": str(nxt)})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    assert later is not None and later.latest == date(2025, 5, 10) and "latest entry 10 May 2025" in note


def test_registered_but_missing_file_is_a_plain_line(tmp_path):
    path = _entities(tmp_path, {FY: "a", "2025-26": str(tmp_path / "gone.gnucash")})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    assert later is None and "file is not there" in note


def test_unreadable_next_book_is_a_plain_line(tmp_path):
    bad = tmp_path / "bad.gnucash"
    bad.write_bytes(b"not a book")
    path = _entities(tmp_path, {FY: "a", "2025-26": str(bad)})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    assert later is None and "could not be read" in note


def test_the_next_book_file_is_never_written(tmp_path):
    import hashlib
    nxt = fg.write_book(tmp_path / "n.gnucash", fg.build_later_book([]))
    before = hashlib.sha1(nxt.read_bytes()).hexdigest()
    path = _entities(tmp_path, {FY: "a", "2025-26": str(nxt)})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    lb.collect(later, note, FY, _resolved())
    assert hashlib.sha1(nxt.read_bytes()).hexdigest() == before


def test_no_entity_means_no_next_book():
    later, note = lb.load_later_book(None, FY, "nothing.yaml")
    assert later is None and "not registered" in note


def test_a_small_posting_that_carries_tds_is_listed(tmp_path):
    f = _findings(tmp_path, [("2025-05-09", "Fee with TDS", [("bank", 450.0), ("tdsrec", 50.0),
                                                              ("consulting", -500.0)])])
    assert [(r["path"], r["why"]) for r in f.income_review] == [("Income/Consulting", "carries TDS")]
    plain = _findings(tmp_path, [("2025-05-09", "Small fee", [("bank", 500.0), ("consulting", -500.0)])])
    assert plain.income_review == []


def test_the_sheet_lists_in_year_sat_as_not_counted_with_dates():
    tp = _taxes()
    import write_workbook as ww
    wb = Workbook()
    ww.write_taxes_paid_sheet(wb, tp)
    text = "\n".join(str(c.value) for row in wb["TaxesPaid"].iter_rows() for c in row if c.value is not None)
    assert "Paid during the year: probably last year's tax, NOT counted" in text
    assert "2024-07-15" in text and "2025-03-20" in text


# --- a year-end close is never a payment -------------------------------------------------------
CLOSE_LEGS = [("sat", -1500.0), ("adv", -3000.0), ("consulting", 50000.0), ("capital", -47500.0)]


def _registered_findings(tmp_path, after, resolved=None):
    nxt = fg.write_book(tmp_path / "n.gnucash", fg.build_later_book(after))
    path = _entities(tmp_path, {FY: str(tmp_path / "x.gnucash"), "2025-26": str(nxt)})
    later, note = lb.load_later_book("SYN-IND", FY, path)
    assert later is not None
    return later, lb.collect(later, note, FY, resolved or _resolved())


def test_a_marked_close_in_the_next_book_is_not_a_payment_not_advance_and_not_income(tmp_path):   # NEGATIVE
    real = ("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])
    later, f = _registered_findings(tmp_path, [real, ("2026-03-31", "Close book", CLOSE_LEGS, True)])
    assert later.closes_left_out == 1 and "left out" in f.note
    assert [r["amount"] for r in f.sat_paid] == [4500.0]                 # the close did not cancel the payment
    assert f.adv_review == [] and f.income_review == []
    assert f.sat_close_shaped == [] and f.adv_close_shaped == []         # a MARKED close is dropped, not listed
    assert _taxes(f).self_assessment_tax == 6000.0


def test_a_marked_close_on_any_date_is_dropped(tmp_path):                  # NEGATIVE
    later, f = _registered_findings(tmp_path, [("2025-09-30", "Marked", [("sat", -700.0), ("capital", 700.0)], True)])
    assert f.sat_paid == [] and later.closes_left_out == 1


def test_an_unmarked_close_shaped_credit_on_the_next_31_march_is_not_counted_and_is_listed(tmp_path):   # NEGATIVE
    real = ("2025-05-10", "SAT", [("sat", 4500.0), ("bank", -4500.0)])
    _, f = _registered_findings(tmp_path, [real, ("2026-03-31", "Manual close", CLOSE_LEGS)])
    assert [r["amount"] for r in f.sat_paid] == [4500.0]
    assert f.adv_review == [] and f.income_review == []
    assert [(r["amount"], r["reason"]) for r in f.sat_close_shaped] == [(-1500.0, lb.CLOSE_REASON)]
    assert [(r["amount"], r["reason"]) for r in f.adv_close_shaped] == [(-3000.0, lb.CLOSE_REASON)]
    tp = _taxes(f)
    assert tp.self_assessment_tax == 6000.0
    assert [r["reason"] for r in tp.sat_in_year_not_counted if r["date"] == date(2026, 3, 31)] == [lb.CLOSE_REASON]
    assert "year-end close" in f.note


def test_an_unmarked_close_shaped_credit_on_the_filing_31_march_is_not_counted_and_is_listed():   # NEGATIVE
    book = pg.parse_book_text(fg.build_later_book([], filing_extra=[
        ("2025-03-31", "Manual close", [("sat", -1500.0), ("capital", 1500.0)])]))
    tree = book_tree.tree_from_book(book, END)
    nodes = {n.guid: n for n in tree.all_nodes() if n.guid}
    tp = sch.build_taxes_paid(_resolved(), nodes, None, None, book, FY)
    assert tp.self_assessment_tax == 1500.0                                # the real 31-March payment only
    assert [r["amount"] for r in tp.sat_on_year_end] == [1500.0]
    shaped = [r for r in tp.sat_in_year_not_counted if r.get("reason")]
    assert [(r["date"], r["amount"], r["reason"]) for r in shaped] == [(END, -1500.0, lb.CLOSE_REASON)]


def test_POSITIVE_CONTROL_a_real_31_march_payment_against_a_bank_is_still_counted(tmp_path):
    book = pg.parse_book_text(fg.build_later_book([], filing_extra=[
        ("2025-03-31", "Second payment", [("sat", 700.0), ("bank", -700.0)])]))
    tree = book_tree.tree_from_book(book, END)
    nodes = {n.guid: n for n in tree.all_nodes() if n.guid}
    tp = sch.build_taxes_paid(_resolved(), nodes, None, None, book, FY)
    assert tp.self_assessment_tax == 2200.0 and len(tp.sat_on_year_end) == 2
    assert not [r for r in tp.sat_in_year_not_counted if r.get("reason")]


def test_POSITIVE_CONTROL_a_real_payment_dated_the_next_31_march_is_counted(tmp_path):
    _, f = _registered_findings(tmp_path, [("2026-03-31", "SAT", [("sat", 900.0), ("bank", -900.0)])])
    assert [r["amount"] for r in f.sat_paid] == [900.0] and f.sat_close_shaped == []


def test_the_part_a_warning_says_tax_paid_may_read_low():
    import agent as itr_agent
    src = Path(itr_agent.__file__).read_text(encoding="utf-8")
    assert "income and tax paid may read low" in src

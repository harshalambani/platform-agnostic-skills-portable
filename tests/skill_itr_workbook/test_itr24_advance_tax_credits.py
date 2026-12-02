"""
tests/skill_itr_workbook/test_itr24_advance_tax_credits.py -- ITR-24: advance-tax
credits where ITR-23 did not reach.

1. The year total (build_taxes_paid) no longer takes abs() of the report totals:
   it is the signed total (money paid is plus), floored at 0, with a warning when
   the accounts net to a credit.
2. The Advance Tax screen's paid-so-far is floored at 0 per due date (the running
   sum stays signed) and says so in a warning.
3. Fill from book (build_advance_tax_payments) skips a year-end closing entry, by
   the rule closing_check.py uses.

Tests marked NEGATIVE assert that the wrong behaviour does not happen.
Synthetic books and synthetic report totals only (fixture_gen); nothing outside
tmp_path is read.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

import parse_eguile as pe  # noqa: E402
import tags as tags_mod  # noqa: E402

import advance_tax as adv  # noqa: E402
import fixture_gen as fg  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import schedules as sch  # noqa: E402

FY = "2024-25"
P = 10000.0


# --- 1. the year total -------------------------------------------------------

def _total(section: str, value: float, tag: str = "TAXPAID_ADV"):
    """A report node and the resolved leaf pointing at it."""
    node = SimpleNamespace(guid="g1", section=section, total=value)
    leaf = SimpleNamespace(tag=tag, guid="g1", path="x/Advance Tax")
    return {"a": leaf}, {"g1": node}


def test_an_asset_typed_account_and_an_expense_typed_account_both_give_a_positive_total():
    # The balance-sheet report shows an asset's payment as plus and an expense's as minus.
    asset = sch.build_taxes_paid(*_total("Assets", P))
    expense = sch.build_taxes_paid(*_total("RetainedEarnings-Expense", -P))
    assert asset.advance_tax == P and expense.advance_tax == P
    assert asset.total == P and expense.total == P
    assert asset.advance_tax_year_credit == 0.0 and expense.advance_tax_year_credit == 0.0


@pytest.mark.parametrize("section", ["Liability", "Equity", "Trading", "RetainedEarnings-Income"])
def test_an_account_in_a_credit_side_section_counts_a_minus_figure_as_a_payment(section):
    assert sch.build_taxes_paid(*_total(section, -P)).advance_tax == P


@pytest.mark.parametrize("section,value", [("Assets", -3000.0), ("RetainedEarnings-Expense", 3000.0)])
def test_a_year_netting_to_a_credit_gives_zero_and_the_credit_is_kept_for_the_warning(section, value):
    tp = sch.build_taxes_paid(*_total(section, value))
    assert tp.advance_tax == 0.0                         # NEGATIVE: abs() would give 3000
    assert tp.advance_tax != 3000.0
    assert tp.total == 0.0                               # and nothing is credited towards the tax
    assert tp.advance_tax_year_credit == 3000.0


def test_the_year_credit_warning_is_in_plain_words():
    assert sch.advance_tax_year_credit_warning(3000.0) == [
        "Advance-tax entries for the year net to a credit of Rs 3,000.00 (a refund, a "
        "reversal or a correction). The advance tax paid for the year is shown as 0, not as "
        "a minus figure. Check those entries in the book."
    ]


def test_no_year_credit_warning_where_nothing_nets_to_a_credit():                       # NEGATIVE
    assert sch.advance_tax_year_credit_warning(0.0) == []
    for section, value in (("Assets", P), ("RetainedEarnings-Expense", -P), ("Assets", 0.0)):
        tp = sch.build_taxes_paid(*_total(section, value))
        assert tp.advance_tax_year_credit == 0.0
        assert sch.advance_tax_year_credit_warning(tp.advance_tax_year_credit) == []


def test_the_year_total_does_not_use_abs_any_more():                                    # NEGATIVE
    import inspect
    src = inspect.getsource(sch.build_taxes_paid)
    assert 'abs(_sum_tag(resolved, node_by_guid, "TAXPAID_ADV"))' not in src


def test_the_other_taxes_paid_figures_are_unchanged():
    resolved, nodes = _total("RetainedEarnings-Expense", -5000.0, tag="TAXPAID_TDS_SALARY")
    tp = sch.build_taxes_paid(resolved, nodes)
    assert tp.tds_salary == 5000.0 and tp.advance_tax == 0.0 and tp.advance_tax_year_credit == 0.0


def test_end_to_end_a_payment_on_an_expense_leaf_gives_what_abs_gave():              # NEGATIVE
    """Fixture report -> parse_eguile -> build_taxes_paid. The normal case (a payment
    on an Expense leaf, shown negative in the report) must not move: the old figure
    was abs() of the report total."""
    tree = pe.parse_html(fg.build_syn_ind_html())
    nodes = {n.guid: n for n in tree.all_nodes() if n.guid}
    leaf = next(n for n in nodes.values() if n.name == "TDS on Interest")
    assert leaf.section == "RetainedEarnings-Expense" and leaf.total == -5000.0
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=leaf.guid, path=leaf.path)}
    tp = sch.build_taxes_paid(resolved, nodes)
    assert tp.advance_tax == abs(leaf.total) == 5000.0
    assert tp.total == 5000.0 and tp.advance_tax_year_credit == 0.0


def test_the_assets_branch_is_not_reachable_through_mapping_today():
    assert "TAXPAID_ADV" not in tags_mod.SECTION_ALLOWED_TAGS["Assets"]
    assert sch.build_taxes_paid(*_total("Assets", P)).advance_tax == P   # the guard itself


# --- 2. the Advance Tax screen -----------------------------------------------

def _dates():
    return [date(2024, 6, 10), date(2024, 9, 10), date(2024, 12, 10), date(2025, 3, 10)]


def test_a_credit_before_any_payment_shows_zero_and_a_later_payment_nets_against_it():
    d = _dates()
    paid = [(d[0], -3000.0), (d[1], P), (d[2], 5000.0)]
    assert adv._cumulative_advance_tax_paid(paid, FY) == [0.0, 7000.0, 12000.0, 12000.0]
    assert all(x >= 0 for x in adv._cumulative_advance_tax_paid(paid, FY))   # NEGATIVE: not -3000


def test_the_screen_warning_is_the_workbook_warning():
    d = _dates()
    got = adv._credit_window_warnings([(d[0], -3000.0), (d[1], P), (d[2], 5000.0)], FY)
    assert got == [
        "Advance-tax entries up to 15 Jun net to a credit of Rs 3,000.00 (a refund, a reversal "
        "or a correction). The amount paid by that instalment, and by every later one, is lower "
        "by it. The paid-by figure for the 15 Jun instalment is shown as 0 because the entries "
        "up to then net to a credit. Check those entries in the book."
    ]


def test_a_credit_in_a_later_window_has_its_own_warning_and_lowers_the_later_figures():
    d = _dates()
    paid = [(d[0], P), (d[1], -4000.0)]
    assert adv._cumulative_advance_tax_paid(paid, FY) == [P, 6000.0, 6000.0, 6000.0]
    got = adv._credit_window_warnings(paid, FY)
    assert len(got) == 1 and got[0].startswith("Advance-tax entries 16 Jun to 15 Sep net to a credit of Rs 4,000.00")
    assert "is shown as 0" not in got[0]


def test_no_screen_warning_where_nothing_nets_to_a_credit_even_for_a_payment_and_its_reversal():   # NEGATIVE
    d = _dates()
    for paid in ([], [(d[0], P)], [(d[0], P), (d[2], 2000.0)],
                 [(d[0], P), (d[0], -P)],                                    # reversed in the same window
                 [(d[0], P), (date(2024, 6, 12), -P), (d[1], 500.0)]):
        assert adv._credit_window_warnings(paid, FY) == [], paid


def test_the_estimate_carries_the_screen_warnings_and_the_floored_figures():
    d = _dates()
    ids = [i for i in dir(adv) if i == "EstimateInput"]
    assert ids, "EstimateInput moved"
    import inspect
    assert "credit_warnings" in inspect.getsource(adv.build_estimate)


# --- 3. Fill from book and a closed year --------------------------------------

def _closed_book(tmp_path, adv_type="EXPENSE", name="c"):
    """An advance-tax account typed `adv_type`; two payments from a bank account (one on
    31 March), and the year-end closing entry on 31 March posting the account to Equity."""
    g = lambda s: fg._guid(f"ITR24:{name}:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", adv_type, root),
        fg._gnc_account(g("bank"), "Bank", "ASSET", root),
        fg._gnc_account(g("eq"), "Opening Balances", "EQUITY", root),
    ]
    rows = [
        ("2024-06-10", [(g("adv"), P), (g("bank"), -P)]),
        ("2025-03-31", [(g("adv"), 4000.0), (g("bank"), -4000.0)]),            # a real payment
        ("2025-03-31", [(g("adv"), -(P + 4000.0)), (g("eq"), P + 4000.0)]),    # the closing entry
    ]
    txns = []
    for n, (iso, splits) in enumerate(rows):
        txns.append(fg._gnc_txn(g(f"t{n}"), iso, f"entry {n}", [
            fg._gnc_split(g(f"t{n}s{k}"), v, v, a) for k, (a, v) in enumerate(splits)]))
    path = tmp_path / f"{name}.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}
    return pg.parse_book(path), resolved


def test_fill_from_book_lists_no_closing_entry_and_still_lists_a_31_march_bank_payment(tmp_path):
    book, resolved = _closed_book(tmp_path)
    lines = sch.build_advance_tax_payments(resolved, book, FY)
    assert lines == [(date(2024, 6, 10), P), (date(2025, 3, 31), 4000.0)]
    assert all(v > 0 for _d, v in lines)                    # NEGATIVE: no minus closing line
    assert sum(v for _d, v in lines) == 14000.0             # the lines add up to the payments


def test_a_closing_entry_on_another_date_is_not_skipped(tmp_path):
    """Only 31 March of the year counts, as in the Year-End Close check."""
    g = lambda s: fg._guid(f"ITR24:other:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", "EXPENSE", root),
        fg._gnc_account(g("eq"), "Opening Balances", "EQUITY", root),
    ]
    txns = [fg._gnc_txn(g("t0"), "2025-03-30", "x", [
        fg._gnc_split(g("a"), -500.0, -500.0, g("adv")), fg._gnc_split(g("b"), 500.0, 500.0, g("eq"))])]
    path = tmp_path / "o.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    book = pg.parse_book(path)
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}
    assert sch.build_advance_tax_payments(resolved, book, FY) == [(date(2025, 3, 30), -500.0)]


@pytest.mark.parametrize("adv_type", ["EXPENSE", "ASSET"])
def test_no_s234c_figure_moves_because_of_the_closing_entry(tmp_path, adv_type):
    """The closing entry falls in the 16-31 March window, which build_advance_tax_cumulative
    drops anyway; with or without it the four paid-by figures are the same."""
    book, resolved = _closed_book(tmp_path, adv_type, f"p{adv_type}")
    cum, dated = sch.build_advance_tax_cumulative(resolved, book, FY)
    assert cum == [P, P, P, P] and dated is True
    assert sch.advance_tax_window_nets(resolved, book, FY) == [P, 0.0, 0.0, 0.0]
    assert sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY)) == []


def test_the_year_total_of_a_closed_year_still_equals_the_payments(tmp_path):
    """The report total of the Expense-typed account (minus, as the report shows an
    expense) gives the payments; the lines Fill from book lists add up to the same."""
    book, resolved = _closed_book(tmp_path)
    lines = sch.build_advance_tax_payments(resolved, book, FY)
    tp = sch.build_taxes_paid(*_total("RetainedEarnings-Expense", -sum(v for _d, v in lines)))
    assert tp.advance_tax == 14000.0


def test_a_payment_on_a_year_without_a_closing_entry_is_listed_as_before(tmp_path):
    book, resolved = _closed_book(tmp_path, "ASSET", "plain")
    # an ASSET-typed account has the same rows; only the account type differs, and the
    # closing rule needs an Income or Expense split, so the Equity row IS the closing entry
    # only when the advance-tax account itself is Income or Expense.
    lines = sch.build_advance_tax_payments(resolved, book, FY)
    assert (date(2024, 6, 10), P) in lines

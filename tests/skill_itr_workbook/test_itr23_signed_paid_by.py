"""
tests/skill_itr_workbook/test_itr23_signed_paid_by.py -- ITR-23: the s.234C
"paid by" figures keep each advance-tax entry's own sign.

Before: schedules.build_advance_tax_cumulative added abs() of each window's
net, so a window whose entries net to a credit (a refund, a reversal or a
correction) counted as a payment. Now each window's SIGNED net is summed, and
a paid-by figure is never below zero.

Tests marked NEGATIVE assert that the wrong behaviour does not happen.
Synthetic books only (fixture_gen); nothing outside tmp_path is read.
"""
from __future__ import annotations

import itertools
from datetime import date
from types import SimpleNamespace

import pytest

import fixture_gen as fg  # noqa: E402
import interest_234 as i234_mod  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import presentation as pres  # noqa: E402
import quarters as quarters_engine  # noqa: E402
import schedules as sch  # noqa: E402

FY = "2024-25"
P = 10000.0
# one date inside each of the five windows of FY 2024-25 (the fifth is 16-31 Mar)
WINDOW_DATES = ["2024-05-10", "2024-08-10", "2024-11-10", "2025-02-10", "2025-03-20"]


def _book(tmp_path, entries, account_type="ASSET", name="b"):
    """A synthetic book with one advance-tax account holding `entries`
    (iso date, signed value of the split on the advance-tax account)."""
    g = lambda s: fg._guid(f"ITR23:{name}:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", account_type, root),
        fg._gnc_account(g("bank"), "Bank", "ASSET", root),
    ]
    txns = []
    for n, (iso, value) in enumerate(entries):
        txns.append(fg._gnc_txn(g(f"t{n}"), iso, f"entry {n}", [
            fg._gnc_split(g(f"t{n}a"), value, value, g("adv")),
            fg._gnc_split(g(f"t{n}b"), -value, -value, g("bank")),
        ]))
    path = tmp_path / f"{name}.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}
    return pg.parse_book(path), resolved, g("adv")


def _paid_by(tmp_path, entries, account_type="ASSET", name="b"):
    book, resolved, _adv = _book(tmp_path, entries, account_type, name)
    return sch.build_advance_tax_cumulative(resolved, book, FY)


def _old_paid_by(book, adv_guid):
    """The behaviour before ITR-23, reproduced here as the reference (valid for
    the account types where normalize_value does not flip the sign)."""
    buckets = quarters_engine.bucket_receipts(book, {adv_guid}, FY).buckets
    running, out = 0.0, []
    for b in buckets[:4]:
        running += abs(b)
        out.append(running)
    return out, running > 0


# --- the old fault ---------------------------------------------------------

def test_a_credit_in_a_later_window_takes_paid_by_down_and_never_counts_as_a_payment(tmp_path):
    cum, dated = _paid_by(tmp_path, [(WINDOW_DATES[0], P), (WINDOW_DATES[1], -P)])
    assert cum == [P, 0.0, 0.0, 0.0]            # NEGATIVE: not [P, 2P, 2P, 2P]
    assert cum != [P, 2 * P, 2 * P, 2 * P]
    assert dated is True


def test_a_credit_never_raises_paid_by_over_a_grid_of_payments_and_credits(tmp_path):
    options = [0.0, P, -4000.0]                 # nothing, a payment, a credit
    for n, combo in enumerate(itertools.product(options, repeat=4)):
        entries = [(WINDOW_DATES[i], v) for i, v in enumerate(combo) if v]
        book, resolved, adv = _book(tmp_path, entries, "ASSET", f"grid{n}")
        new, new_dated = sch.build_advance_tax_cumulative(resolved, book, FY)
        old, old_dated = _old_paid_by(book, adv)
        assert all(a <= b + 0.005 for a, b in zip(new, old)), (combo, new, old)
        assert all(x >= 0 for x in new)
        if all(v >= 0 for v in combo):          # no window nets to a credit: identical
            assert new == pytest.approx(old, abs=0.005), combo
            assert new_dated == old_dated
        else:                                   # the running sum, floored at zero
            running, want = 0.0, []
            for v in combo:
                running += v
                want.append(max(0.0, running))
            assert new == pytest.approx(want, abs=0.005), combo


# --- the account type must not flip the sign --------------------------------

@pytest.mark.parametrize("account_type", ["EXPENSE", "ASSET", "LIABILITY", "BANK"])
def test_a_payment_counts_as_a_payment_whatever_the_account_is_typed_as(tmp_path, account_type):
    cum, dated = _paid_by(tmp_path, [(WINDOW_DATES[0], P), (WINDOW_DATES[2], 5000.0)], account_type)
    assert cum == [P, P, 15000.0, 15000.0]       # NEGATIVE: never negative / zero from a flipped sign
    assert dated is True


def test_a_credit_on_an_expense_typed_account_is_still_a_credit(tmp_path):
    cum, _ = _paid_by(tmp_path, [(WINDOW_DATES[0], P), (WINDOW_DATES[1], -3000.0)], "EXPENSE")
    assert cum == [P, 7000.0, 7000.0, 7000.0]


# --- a credit before any payment --------------------------------------------

def _credit_first_entries():
    return [(WINDOW_DATES[0], -3000.0), (WINDOW_DATES[1], P), (WINDOW_DATES[2], 5000.0)]


def test_a_credit_before_any_payment_gives_zero_never_below_and_later_payments_net_against_it(tmp_path):
    cum, dated = _paid_by(tmp_path, _credit_first_entries())
    assert cum == [0.0, 7000.0, 12000.0, 12000.0]
    assert all(x >= 0 for x in cum)
    assert dated is True


def test_the_credit_warning_names_the_window_and_says_the_figure_was_shown_as_zero(tmp_path):
    book, resolved, _ = _book(tmp_path, _credit_first_entries())
    nets = sch.advance_tax_window_nets(resolved, book, FY)
    assert nets == [-3000.0, P, 5000.0, 0.0]
    warnings = sch.advance_tax_credit_warnings(nets)
    assert warnings == [
        "Advance-tax entries up to 15 Jun net to a credit of Rs 3,000.00 (a refund, a reversal "
        "or a correction). The amount paid by that instalment, and by every later one, is lower "
        "by it. The paid-by figure for the 15 Jun instalment is shown as 0 because the entries "
        "up to then net to a credit. Check those entries in the book."
    ]


def test_a_credit_that_is_covered_by_earlier_payments_warns_but_shows_no_zero(tmp_path):
    book, resolved, _ = _book(tmp_path, [(WINDOW_DATES[0], P), (WINDOW_DATES[1], -3000.0)])
    (w,) = sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY))
    assert "16 Jun to 15 Sep net to a credit of Rs 3,000.00" in w
    assert "is shown as 0" not in w and "Check those entries in the book." in w


def test_several_credit_windows_each_get_one_warning(tmp_path):
    entries = [(WINDOW_DATES[0], -1000.0), (WINDOW_DATES[1], -2000.0), (WINDOW_DATES[3], P)]
    book, resolved, _ = _book(tmp_path, entries)
    warnings = sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY))
    assert len(warnings) == 2
    assert "up to 15 Jun" in warnings[0] and "16 Jun to 15 Sep" in warnings[1]
    assert "The paid-by figure for the 15 Jun, 15 Sep, 15 Dec instalments is shown as 0" in warnings[0]


# --- no warning when nothing nets to a credit -------------------------------

def test_no_warning_when_no_window_nets_to_a_credit(tmp_path):
    book, resolved, _ = _book(tmp_path, [(WINDOW_DATES[0], P), (WINDOW_DATES[2], 5000.0)])
    assert sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY)) == []


def test_a_payment_and_its_reversal_in_the_same_window_raise_no_warning(tmp_path):
    entries = [("2024-05-10", P), ("2024-05-20", -P), (WINDOW_DATES[1], 4000.0)]
    book, resolved, _ = _book(tmp_path, entries)
    assert sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY)) == []
    cum, _ = sch.build_advance_tax_cumulative(resolved, book, FY)
    assert cum == [0.0, 4000.0, 4000.0, 4000.0]


def test_no_warning_without_a_book_or_an_account():
    assert sch.advance_tax_credit_warnings(None) == []
    assert sch.advance_tax_credit_warnings([]) == []
    assert sch.advance_tax_window_nets({}, None, FY) is None


# --- the fifth window is still dropped --------------------------------------

def test_a_payment_or_a_credit_after_15_march_changes_no_paid_by_figure_and_raises_no_warning(tmp_path):
    base = [(WINDOW_DATES[0], P)]
    cum0, dated0 = _paid_by(tmp_path, base, name="base")
    for k, extra in enumerate([(WINDOW_DATES[4], 7000.0), (WINDOW_DATES[4], -7000.0), ("2025-03-31", -9000.0)]):
        book, resolved, _ = _book(tmp_path, base + [extra], name=f"late{k}")
        cum, dated = sch.build_advance_tax_cumulative(resolved, book, FY)
        assert (cum, dated) == (cum0, dated0)
        assert sch.advance_tax_credit_warnings(sch.advance_tax_window_nets(resolved, book, FY)) == []


# --- advance_tax_dates_available is as it was -------------------------------

def test_dates_available_is_true_when_any_of_the_first_four_windows_has_a_posting_and_false_otherwise(tmp_path):
    assert _paid_by(tmp_path, [(WINDOW_DATES[2], P)], name="d1")[1] is True
    assert _paid_by(tmp_path, [(WINDOW_DATES[4], P)], name="d2")[1] is False      # only after 15 Mar
    assert _paid_by(tmp_path, [], name="d3")[1] is False                           # an account, no postings
    book, _resolved, _ = _book(tmp_path, [(WINDOW_DATES[0], P)], name="d4")
    assert sch.build_advance_tax_cumulative({}, book, FY) == ([0.0] * 4, False)    # nothing tagged
    assert sch.build_advance_tax_cumulative({"a": SimpleNamespace(tag="TAXPAID_ADV", guid="x")}, None, FY) == ([0.0] * 4, False)


# --- end to end: compute_234c, the workbook's paid cells, the warning list --

def _taxes_paid_for(resolved, book, adv_guid, entries):
    # an Expense leaf in the report: a payment is shown as a minus figure
    nodes = {adv_guid: SimpleNamespace(section="RetainedEarnings-Expense", total=-sum(v for _d, v in entries))}
    return sch.build_taxes_paid(resolved, nodes, None, None, book, FY)


def test_end_to_end_a_credit_window_feeds_compute_234c_the_workbook_cells_and_the_warning_list(tmp_path):
    from openpyxl import Workbook
    entries = _credit_first_entries()
    book, resolved, adv = _book(tmp_path, entries, name="e2e")
    tp = _taxes_paid_for(resolved, book, adv, entries)
    assert tp.advance_tax_cumulative == [0.0, 7000.0, 12000.0, 12000.0]
    assert tp.advance_tax_window_nets == [-3000.0, P, 5000.0, 0.0]

    computation = SimpleNamespace(tax_block=SimpleNamespace(tax_liability=100000.0, tax_on_special_rate_income=0.0))
    i234 = sch.build_interest_234(computation, tp, FY, rules=None)
    # compute_234c is fed the new figures
    tax_due = 100000.0 - i234.result.tds_credit.amount
    want = i234_mod.compute_234c(tax_due, tp.advance_tax_cumulative)
    assert i234.result.s234c.amount == want.amount
    assert [x.shortfall for x in i234.result.s234c.instalments] == [x.shortfall for x in want.instalments]
    # the warning is in the same list as the existing 234 warnings
    credit_w = sch.advance_tax_credit_warnings(tp.advance_tax_window_nets)
    assert len(credit_w) == 1 and credit_w[0] in i234.warnings
    # the workbook's 234C table paid cells default to the new figures
    ws = Workbook().active
    model = SimpleNamespace(taxes_paid=tp, interest_234=i234)
    pres.write_234_workings(ws, 1, model, "A1")
    refs = pres._i234_refs(1)
    got = [ws.cell(row=refs[f"c_q{q}_row"], column=pres._I234_COL_PAID).value for q in (1, 2, 3, 4)]
    assert got == [0.0, 7000.0, 12000.0, 12000.0]


def test_end_to_end_a_book_without_a_credit_window_has_no_credit_warning(tmp_path):
    entries = [(WINDOW_DATES[0], P), (WINDOW_DATES[1], 5000.0)]
    book, resolved, adv = _book(tmp_path, entries, name="e2e2")
    tp = _taxes_paid_for(resolved, book, adv, entries)
    computation = SimpleNamespace(tax_block=SimpleNamespace(tax_liability=100000.0, tax_on_special_rate_income=0.0))
    i234 = sch.build_interest_234(computation, tp, FY, rules=None)
    assert not any("net to a credit" in w for w in i234.warnings)
    assert tp.advance_tax_cumulative == [P, 15000.0, 15000.0, 15000.0]

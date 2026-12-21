"""
tests/skill_itr_workbook/test_itr32_oneoff_items.py -- ITR-32: one-off income suggestions from the book.

Tests marked NEGATIVE assert that the wrong behaviour does not happen. Synthetic books and a synthetic
data root under tmp_path only.
"""
from __future__ import annotations

from datetime import date

import pytest

import fixture_gen as fg
import mapping as mapping_engine
import oneoff_items as oo
import parse_gnucash as pg

FY = "2024-25"
G = lambda s: fg._guid(f"SYN-ONEOFF:{s}")  # noqa: E731


def _book(tmp_path, spec, extra_txns=(), name="b.gnucash"):
    """spec: {account name: (type, [(iso, income amount), ...])}; a credit to the income account
    against a bank account."""
    root = G("Root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(G("Income"), "Income", "INCOME", root),
        fg._gnc_account(G("Equity"), "Equity", "EQUITY", root),
        fg._gnc_account(G("Bank"), "Bank - SYN001", "ASSET", root),
    ]
    txns = []
    n = 0
    for acct, (typ, rows) in spec.items():
        accounts.append(fg._gnc_account(G(acct), acct, typ, G("Income")))
        for iso, amount in rows:
            n += 1
            txns.append(fg._gnc_txn(G(f"t{n}"), iso, f"posting {n}", [
                fg._gnc_split(G(f"s{n}a"), -amount, -amount, G(acct)),
                fg._gnc_split(G(f"s{n}b"), amount, amount, G("Bank")),
            ]))
    txns.extend(extra_txns)
    path = tmp_path / name
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return pg.parse_book(path)


def _resolved(**tags):
    return {G(a): mapping_engine.ResolvedLeaf(guid=G(a), path=f"Income/{a}", tag=t) for a, t in tags.items()}


def _monthly(amount, first_month=4, count=12):
    out = []
    for i in range(count):
        m = first_month + i
        y = 2024 + (m - 1) // 12
        out.append((f"{y}-{(m - 1) % 12 + 1:02d}-28", amount))
    return out


def _find(book, resolved, as_of="2025-03-31", **kw):
    return oo.find_oneoff(resolved, book, FY, date.fromisoformat(as_of), **kw)


# --- the outlier arm ---------------------------------------------------------------------------

def test_a_bonus_inside_a_monthly_salary_account_is_listed_as_an_outlier(tmp_path):
    rows = _monthly(100000.0) + [("2024-11-28", 300000.0)]
    items = _find(_book(tmp_path, {"Salary": ("INCOME", rows)}), _resolved(Salary="SALARY_GROSS"))
    assert [(i.date.isoformat(), i.head, i.amount, i.why) for i in items] == [
        ("2024-11-28", "salary", 300000.0, "3x usual")]


def test_NEGATIVE_even_monthly_salary_lists_nothing(tmp_path):
    book = _book(tmp_path, {"Salary": ("INCOME", _monthly(100000.0))})
    assert _find(book, _resolved(Salary="SALARY_GROSS")) == []


def test_NEGATIVE_a_head_with_fewer_than_three_postings_has_no_outlier_arm(tmp_path):
    book = _book(tmp_path, {"Rent": ("INCOME", [("2024-05-10", 10000.0), ("2024-06-10", 40000.0)])})
    assert _find(book, _resolved(Rent="HP_RENT")) == []                 # 4x the median, but only two postings


def test_NEGATIVE_with_the_multiple_at_one_two_postings_are_still_not_enough_for_an_outlier(tmp_path):
    book = _book(tmp_path, {"Rent": ("INCOME", [("2024-05-10", 10000.0), ("2024-06-10", 40000.0)])})
    assert _find(book, _resolved(Rent="HP_RENT"), multiple=1.0) == []     # the head needs three postings


def test_the_outlier_arm_starts_at_three_postings(tmp_path):
    book = _book(tmp_path, {"Rent": ("INCOME", [("2024-05-10", 10000.0), ("2024-06-10", 10000.0),
                                                ("2024-07-10", 40000.0)])})
    assert [i.amount for i in _find(book, _resolved(Rent="HP_RENT"))] == [40000.0]


def test_NEGATIVE_just_under_the_multiple_is_not_listed(tmp_path):
    rows = _monthly(100000.0) + [("2024-11-28", 299999.0)]
    assert _find(_book(tmp_path, {"Salary": ("INCOME", rows)}), _resolved(Salary="SALARY_GROSS")) == []


def test_the_median_is_taken_over_the_whole_head_not_one_account(tmp_path):
    spec = {"Salary A": ("INCOME", _monthly(100000.0, count=6)),
            "Salary B": ("INCOME", [("2024-05-05", 320000.0)])}
    items = _find(_book(tmp_path, spec), _resolved(**{"Salary A": "SALARY_GROSS", "Salary B": "SALARY_GROSS"}))
    assert [(i.path, i.amount) for i in items] == [("Income/Salary B", 320000.0)]


# --- the large arm -----------------------------------------------------------------------------

def test_a_single_large_posting_on_a_sparse_account_is_listed_as_over_the_limit(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", 150000.0)])})
    items = _find(book, _resolved(Interest="OS_INTEREST_BANK"))
    assert [(i.head, i.amount, i.why) for i in items] == [("interest", 150000.0, "over limit")]


def test_NEGATIVE_the_same_amount_on_an_account_with_six_posting_months_is_not_large(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", _monthly(150000.0, count=6))})
    assert _find(book, _resolved(Interest="OS_INTEREST_BANK")) == []


def test_five_posting_months_is_still_sparse_and_the_limit_is_inclusive(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", _monthly(100000.0, count=5))})
    items = _find(book, _resolved(Interest="OS_INTEREST_BANK"))
    assert len(items) == 5 and {i.why for i in items} == {"over limit"}


def test_NEGATIVE_just_under_the_limit_is_not_listed(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", 99999.99)])})
    assert _find(book, _resolved(Interest="OS_INTEREST_BANK")) == []


def test_both_arms_are_named_when_both_fire(tmp_path):
    rows = [(f"2024-0{m}-10", 10000.0) for m in (4, 5, 6)] + [("2024-07-10", 150000.0)]
    items = _find(_book(tmp_path, {"Interest": ("INCOME", rows)}), _resolved(Interest="OS_INTEREST_SB"))
    assert [(i.amount, i.why) for i in items] == [(150000.0, "3x usual and over limit")]


def test_the_limits_are_settings(tmp_path):
    rows = _monthly(100000.0) + [("2024-11-28", 300000.0)]
    book = _book(tmp_path, {"Salary": ("INCOME", rows)})
    res = _resolved(Salary="SALARY_GROSS")
    assert _find(book, res, multiple=3.5) == []                          # 3x no longer enough
    assert len(_find(book, res, multiple=2.0)) == 1                      # monthly 1x still not listed
    book2 = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", 60000.0)])}, name="b2.gnucash")
    assert _find(book2, _resolved(Interest="OS_INTEREST_BANK")) == []
    assert len(_find(book2, _resolved(Interest="OS_INTEREST_BANK"), limit=50000.0)) == 1


@pytest.mark.parametrize("multiple, limit", [(0.5, 1e5), (float("nan"), 1e5), (3, 0), (3, -5), (3, float("inf")),
                                             ("x", 1e5), (3, None)])
def test_NEGATIVE_bad_settings_are_refused(multiple, limit):
    with pytest.raises(ValueError):
        oo.check_settings(multiple, limit)
    assert oo.check_settings(3, 100000) == (3.0, 100000.0)


# --- what is never listed ----------------------------------------------------------------------

def test_NEGATIVE_capital_gains_dividends_and_untagged_income_are_never_listed(tmp_path):
    big = [("2024-08-02", 500000.0)]
    book = _book(tmp_path, {"Gains": ("INCOME", big), "Dividend": ("INCOME", big), "Other": ("INCOME", big)})
    res = _resolved(Gains="CG_LT_CONTROL", Dividend="OS_DIVIDEND")
    assert _find(book, res) == []


def test_NEGATIVE_postings_after_the_read_date_or_outside_the_year_are_never_listed(tmp_path):
    rows = [("2024-03-31", 400000.0), ("2024-08-02", 150000.0), ("2025-01-20", 250000.0), ("2025-04-01", 900000.0)]
    book = _book(tmp_path, {"Interest": ("INCOME", rows)})
    res = _resolved(Interest="OS_INTEREST_BANK")
    assert [i.date.isoformat() for i in _find(book, res, as_of="2025-01-19")] == ["2024-08-02"]
    assert [i.date.isoformat() for i in _find(book, res, as_of="2025-01-20")] == ["2024-08-02", "2025-01-20"]
    assert [i.date.isoformat() for i in _find(book, res)] == ["2024-08-02", "2025-01-20"]


def test_NEGATIVE_a_reversal_and_a_non_income_account_are_not_listed(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", -150000.0)]),
                            "Refund": ("EXPENSE", [("2024-09-02", 150000.0)])})
    assert _find(book, _resolved(Interest="OS_INTEREST_BANK", Refund="OS_INTEREST_SB")) == []


def test_NEGATIVE_a_year_end_closing_entry_is_not_listed(tmp_path):
    close = fg._gnc_txn(G("close"), "2025-03-31", "year-end close", [
        fg._gnc_split(G("c1"), -400000.0, -400000.0, G("Interest")),     # a credit to income, against equity
        fg._gnc_split(G("c2"), 400000.0, 400000.0, G("Equity")),
    ])
    book = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", 150000.0)])}, extra_txns=[close])
    items = _find(book, _resolved(Interest="OS_INTEREST_BANK"))
    assert [i.amount for i in items] == [150000.0]


def test_nothing_mapped_to_a_head_or_no_book_lists_nothing(tmp_path):
    book = _book(tmp_path, {"Interest": ("INCOME", [("2024-08-02", 150000.0)])})
    assert _find(book, {}) == []
    assert oo.find_oneoff(_resolved(Interest="OS_INTEREST_BANK"), None, FY, date(2025, 3, 31)) == []


def test_the_screen_heads_are_the_finders_heads():
    from ui.tabs import advance_tax as ui_mod
    assert ui_mod._ONEOFF_HEADS == oo.HEADS
    assert (ui_mod._ONEOFF_MULTIPLE, ui_mod._ONEOFF_LARGE_LIMIT) == (oo.ONEOFF_MULTIPLE, oo.ONEOFF_LARGE_LIMIT)
    assert oo.RECURRING_MONTHS == 6


# --- the check-box rows and the saved ticks ----------------------------------------------------

def _item(iso="2024-11-28", path="Income/Salary", head="salary", amount=300000.0, why="3x usual"):
    return oo.OneOffItem(date.fromisoformat(iso), path, head, amount, why)


def _saved(item):
    return {"date": item.date.isoformat(), "path": item.path, "head": item.head, "amount": item.amount}


def test_nothing_is_ticked_unless_it_was_saved():
    rows, ticked, kept = oo.choices([_item()], [], {"salary": "Salary"})
    assert ticked == [] and kept == 0
    label, token = rows[0]
    assert label == "2024-11-28 | Income/Salary | Salary | 300,000.00 | 3x usual"
    assert oo.parse_token(token) == _saved(_item())


def test_a_saved_tick_comes_back_on_the_matching_item():
    it = _item()
    rows, ticked, kept = oo.choices([it], [_saved(it)], {})
    assert ticked == [rows[0][1]] and kept == 1
    near = dict(_saved(it), amount=300000.004)
    assert oo.choices([it], [near], {})[2] == 1


@pytest.mark.parametrize("change", [{"amount": 300000.01}, {"date": "2024-11-27"}, {"path": "Income/Other"},
                                    {"head": "rent"}])
def test_NEGATIVE_a_saved_tick_that_differs_does_not_tick(change):
    it = _item()
    assert oo.choices([it], [dict(_saved(it), **change)], {})[1:] == ([], 0)


def test_NEGATIVE_one_saved_tick_ticks_one_of_two_equal_items():
    a, b = _item(), _item()
    rows, ticked, kept = oo.choices([a, b], [_saved(a)], {})
    assert len(rows) == 2 and rows[0][1] != rows[1][1] and ticked == [rows[0][1]] and kept == 1


@pytest.mark.parametrize("token", ["", "x", "2024-11-28|salary|abc|0|Income/Salary", "2024-13-01|salary|5.00|0|P",
                                   "2024-11-28|tds|5.00|0|P", "2024-11-28|salary|-5.00|0|P",
                                   "2024-11-28|salary|nan|0|P", "2024-11-28|salary|5.00|0|"])
def test_NEGATIVE_a_bad_token_is_refused(token):
    assert oo.parse_token(token) is None


def test_sums_by_head_adds_per_head():
    recs = [{"head": "salary", "amount": 1.25}, {"head": "salary", "amount": 2.0}, {"head": "rent", "amount": 5.0}]
    assert oo.sums_by_head(recs) == {"salary": 3.25, "rent": 5.0}


def test_ticks_round_trip_under_the_paid_key_and_nothing_else_is_read(tmp_path):
    root = str(tmp_path)
    rec = _saved(_item())
    assert oo.load_ticks("Syn Ind", FY, root) == []
    path = oo.save_ticks("Syn Ind", FY, [rec], root)
    assert path == tmp_path / "advance_tax" / "oneoff" / f"syn ind__{FY}.json"
    assert oo.load_ticks("SYN IND", FY, root) == [rec]                   # the key ignores case, like the paid list
    assert oo.load_ticks("Other Ent", FY, root) == []                    # NEGATIVE: another entity
    assert oo.load_ticks("Syn Ind", "2023-24", root) == []               # NEGATIVE: another year
    assert not list((tmp_path / "advance_tax" / "oneoff").glob("*.tmp"))


@pytest.mark.parametrize("text", ["{not json", "[]", '{"items": [{"date": "bad"}]}',
                                  '{"items": [{"date": "2024-11-28", "head": "tds", "amount": 5, "path": "P"}]}',
                                  '{"items": [{"date": "2024-11-28", "head": "salary", "amount": "x", "path": "P"}]}'])
def test_NEGATIVE_an_unreadable_ticks_file_raises_a_plain_error(tmp_path, text):
    d = tmp_path / "advance_tax" / "oneoff"
    d.mkdir(parents=True)
    (d / f"syn ind__{FY}.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="could not be read"):
        oo.load_ticks("Syn Ind", FY, str(tmp_path))


def test_a_bad_entity_or_year_cannot_be_a_key(tmp_path):
    with pytest.raises(ValueError):
        oo.load_ticks("../x", FY, str(tmp_path))
    with pytest.raises(ValueError):
        oo.save_ticks("Syn Ind", "2024", [], str(tmp_path))
    assert not (tmp_path / "advance_tax").exists()

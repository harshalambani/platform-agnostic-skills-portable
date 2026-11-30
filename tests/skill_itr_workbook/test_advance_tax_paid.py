"""
tests/skill_itr_workbook/test_advance_tax_paid.py -- the shared advance-tax-paid
list (scripts/advance_tax_paid.py) and the signed book reader
(schedules.build_advance_tax_payments), LEG-15 PR 1.

Fully offline; synthetic books only (fixture_gen helpers). No access to any
Data/ path or any *.gnucash file outside tmp_path.
"""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import advance_tax as adv  # noqa: E402
import advance_tax_paid as paid  # noqa: E402
import fixture_gen as fg  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import schedules as sch  # noqa: E402

FY = "2024-25"
ENT = "Synthetic Individual"


def _snapshot(root: Path) -> dict:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*")) if p.is_file()
    }


# ---------------------------------------------------------------------------
# key and location
# ---------------------------------------------------------------------------

def test_one_list_per_entity_and_year_in_a_subfolder_the_estimate_list_never_sees(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    files = list((root / "advance_tax" / "paid").glob("*.json"))
    assert [f.name for f in files] == ["synthetic individual__2024-25.json"]
    assert adv.list_estimates(data_root=root) == []            # not mistaken for a saved estimate


def test_the_key_ignores_case_and_surrounding_spaces_but_not_the_year(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual("  SYNTHETIC individual ", FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    assert paid.payments(ENT, FY, data_root=root) == [(date(2024, 6, 10), 100.0)]
    assert paid.payments(ENT, "2023-24", data_root=root) == []
    assert paid.payments("Someone Else", FY, data_root=root) == []


@pytest.mark.parametrize("entity", ["../evil", "a/b", "a\\b", "", "   ", "..", ".hidden", "x" * 200, "q:r", "a|b"])
def test_a_name_that_is_not_a_plain_file_name_is_refused_and_nothing_is_written(tmp_path, entity):
    root = tmp_path / "Data"
    with pytest.raises(ValueError):
        paid.save_manual(entity, FY, [(date(2024, 6, 10), 1.0)], data_root=root)
    with pytest.raises(ValueError):
        paid.fill_from_book(entity, FY, [(date(2024, 6, 10), 1.0)], data_root=root)
    with pytest.raises(ValueError):
        paid.load_paid(entity, FY, data_root=root)
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("fy", ["", "2024", "2024-2025", "../2024-25", "2024-25/x", "abcd-ef"])
def test_a_bad_year_is_refused(tmp_path, fy):
    with pytest.raises(ValueError):
        paid.save_manual(ENT, fy, [], data_root=tmp_path / "Data")
    assert not list(tmp_path.rglob("*"))


# ---------------------------------------------------------------------------
# reading never writes
# ---------------------------------------------------------------------------

def test_load_and_payments_never_write(tmp_path):
    root = tmp_path / "Data"
    assert paid.load_paid(ENT, FY, data_root=root) == []
    assert paid.payments(ENT, FY, data_root=root) == []
    assert not root.exists()
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    before = _snapshot(root)
    paid.load_paid(ENT, FY, data_root=root)
    paid.payments(ENT, FY, data_root=root)
    assert _snapshot(root) == before


def test_an_unreadable_file_is_reported_not_treated_as_empty(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    f = next((root / "advance_tax" / "paid").glob("*.json"))
    f.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        paid.load_paid(ENT, FY, data_root=root)
    f.write_text(json.dumps({"payments": [{"date": "2024-06-10", "amount": 1, "source": "other"}]}),
                 encoding="utf-8")
    with pytest.raises(ValueError):
        paid.load_paid(ENT, FY, data_root=root)


# ---------------------------------------------------------------------------
# manual lines and book lines
# ---------------------------------------------------------------------------

def test_save_manual_replaces_manual_lines_and_keeps_book_lines(tmp_path):
    root = tmp_path / "Data"
    paid.fill_from_book(ENT, FY, [(date(2024, 9, 5), 7000.0)], data_root=root)
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 1.0)], data_root=root)
    paid.save_manual(ENT, FY, [(date(2024, 12, 1), 4000.0)], data_root=root)
    assert [(x["date"], x["amount"], x["source"]) for x in paid.load_paid(ENT, FY, data_root=root)] == [
        ("2024-09-05", 7000.0, "book"), ("2024-12-01", 4000.0, "manual")]


def test_fill_replaces_only_its_own_book_lines_and_never_touches_manual_ones(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0), (date(2025, 1, 2), 5.5)], data_root=root)
    paid.fill_from_book(ENT, FY, [(date(2024, 9, 5), 7000.0), (date(2024, 10, 1), -300.0)], data_root=root)
    res = paid.fill_from_book(ENT, FY, [(date(2024, 9, 5), 7000.0)], data_root=root)
    assert res.replaced == 2
    lines = [(x["date"], x["amount"], x["source"]) for x in paid.load_paid(ENT, FY, data_root=root)]
    assert lines == [("2024-06-10", 100.0, "manual"), ("2024-09-05", 7000.0, "book"), ("2025-01-02", 5.5, "manual")]


def test_fill_is_safe_to_run_twice(tmp_path):
    root = tmp_path / "Data"
    book = [(date(2024, 6, 14), 15000.0), (date(2024, 9, 14), 20000.0), (date(2024, 10, 1), -3000.0)]
    paid.save_manual(ENT, FY, [(date(2024, 6, 14), 15000.0)], data_root=root)
    r1 = paid.fill_from_book(ENT, FY, book, data_root=root)
    first = paid.load_paid(ENT, FY, data_root=root)
    r2 = paid.fill_from_book(ENT, FY, book, data_root=root)
    assert paid.load_paid(ENT, FY, data_root=root) == first
    assert r1.skipped == r2.skipped == [(date(2024, 6, 14), 15000.0)]
    assert r1.added == r2.added == book[1:]


def test_a_manual_line_excuses_only_one_book_line_of_the_same_date_and_amount(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 14), 100.0)], data_root=root)
    res = paid.fill_from_book(ENT, FY, [(date(2024, 6, 14), 100.0), (date(2024, 6, 14), 100.0)], data_root=root)
    assert len(res.skipped) == 1 and len(res.added) == 1
    assert sum(a for _d, a in paid.payments(ENT, FY, data_root=root)) == 200.0     # two real payments, both counted


def test_a_manual_line_with_a_different_amount_or_date_is_not_a_duplicate(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 14), 100.0), (date(2024, 6, 15), 50.0)], data_root=root)
    res = paid.fill_from_book(ENT, FY, [(date(2024, 6, 14), 100.01), (date(2024, 6, 16), 50.0)], data_root=root)
    assert res.skipped == [] and len(res.added) == 2


def test_the_list_is_per_entity_and_year(tmp_path):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 1.0)], data_root=root)
    paid.fill_from_book("Other Entity", FY, [(date(2024, 6, 10), 2.0)], data_root=root)
    paid.fill_from_book(ENT, "2023-24", [(date(2023, 6, 10), 3.0)], data_root=root)
    assert paid.payments(ENT, FY, data_root=root) == [(date(2024, 6, 10), 1.0)]
    assert paid.payments("Other Entity", FY, data_root=root) == [(date(2024, 6, 10), 2.0)]
    assert paid.payments(ENT, "2023-24", data_root=root) == [(date(2023, 6, 10), 3.0)]


def test_every_estimate_for_the_entity_and_year_reads_the_same_list(tmp_path):
    import rules as rules_engine
    rules_cfg = rules_engine.load_rules(
        Path(__file__).resolve().parent.parent.parent / "bundling" / "canonical" / "itr" / "rules", FY)
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 12_000.0)], data_root=root)
    results = []
    for salary in (500_000.0, 900_000.0):
        inp = adv.EstimateInput(entity_name=ENT, fy=FY, regime="new", as_of=date(2024, 9, 15),
                                salary=adv.ProjectedHead(actual_to_date=salary))
        inp.advance_tax_paid = paid.payments(inp.entity_name, inp.fy, data_root=root)
        results.append(adv.build_estimate(inp, rules_cfg).advance_tax_cumulative_paid)
    assert results[0] == results[1] == [12_000.0] * 4


# ---------------------------------------------------------------------------
# writes go through a temporary file
# ---------------------------------------------------------------------------

def test_a_failed_write_leaves_the_old_file_whole_and_no_temp_file(tmp_path, monkeypatch):
    root = tmp_path / "Data"
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    before = _snapshot(root)

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        paid.save_manual(ENT, FY, [(date(2024, 6, 10), 999.0)], data_root=root)
    monkeypatch.undo()
    assert _snapshot(root) == before
    assert not list((root / "advance_tax" / "paid").glob("*.tmp"))


def test_the_file_is_written_by_replacing_not_by_opening_it_for_write(tmp_path, monkeypatch):
    root = tmp_path / "Data"
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append((Path(a).name, Path(b).name)), real(a, b))[1])
    paid.save_manual(ENT, FY, [(date(2024, 6, 10), 100.0)], data_root=root)
    assert len(seen) == 1 and seen[0][0].endswith(".tmp") and seen[0][1] == "synthetic individual__2024-25.json"


# ---------------------------------------------------------------------------
# the signed book reader
# ---------------------------------------------------------------------------

def _book(tmp_path, account_type, extra_other_account=True):
    g = lambda s: fg._guid(f"LEG15:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", account_type, root),
        fg._gnc_account(g("other"), "Self Assessment Tax", account_type, root),
        fg._gnc_account(g("bank"), "Bank", "ASSET", root),
    ]
    n = [0]

    def pay(iso, value, acct="adv"):
        n[0] += 1
        return fg._gnc_txn(g(f"t{n[0]}"), iso, f"entry {n[0]}", [
            fg._gnc_split(g(f"t{n[0]}a"), value, value, g(acct)),
            fg._gnc_split(g(f"t{n[0]}b"), -value, -value, g("bank")),
        ])

    txns = [
        pay("2024-03-31", 111.0),            # the day before the year: out
        pay("2024-04-01", 1000.0),           # first day: in
        pay("2024-06-14", 15000.0),
        pay("2024-10-01", -3000.0),          # a credit: a reversal, never a payment
        pay("2025-03-31", 500.0),            # last day: in
        pay("2025-04-01", 222.0),            # the day after: out
        pay("2024-07-01", 888.0, "other"),   # a different account: out
    ]
    path = tmp_path / f"b_{account_type}.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return pg.parse_book(path), g


@pytest.mark.parametrize("account_type", ["ASSET", "EXPENSE", "LIABILITY", "BANK"])
def test_the_reader_gives_each_splits_own_signed_amount_whatever_the_account_type(tmp_path, account_type):
    book, g = _book(tmp_path, account_type)
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv")),
                "b": SimpleNamespace(tag="TAXPAID_SAT", guid=g("other"))}
    lines = sch.build_advance_tax_payments(resolved, book, FY)
    assert lines == [
        (date(2024, 4, 1), 1000.0), (date(2024, 6, 14), 15000.0),
        (date(2024, 10, 1), -3000.0), (date(2025, 3, 31), 500.0)]
    assert sum(a for _d, a in lines) == 13500.0             # the credit takes the total DOWN


def test_the_reader_returns_nothing_without_a_book_a_year_or_a_tagged_account(tmp_path):
    book, g = _book(tmp_path, "ASSET")
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}
    assert sch.build_advance_tax_payments(resolved, None, FY) == []
    assert sch.build_advance_tax_payments(resolved, book, None) == []
    assert sch.build_advance_tax_payments({}, book, FY) == []
    assert sch.build_advance_tax_payments({"x": SimpleNamespace(tag="BUS_EXPENSE", guid=g("adv"))}, book, FY) == []


def test_two_splits_in_one_entry_are_two_lines(tmp_path):
    g = lambda s: fg._guid(f"LEG15b:{s}")  # noqa: E731
    root = g("root")
    accounts = [fg._gnc_account(root, "Root Account", "ROOT", None),
                fg._gnc_account(g("adv"), "Advance Tax", "ASSET", root),
                fg._gnc_account(g("bank"), "Bank", "ASSET", root)]
    txn = fg._gnc_txn(g("t"), "2024-08-01", "two parts", [
        fg._gnc_split(g("s1"), 100.0, 100.0, g("adv")),
        fg._gnc_split(g("s2"), 50.0, 50.0, g("adv")),
        fg._gnc_split(g("s3"), -150.0, -150.0, g("bank")),
    ])
    p = tmp_path / "two.gnucash"
    p.write_text(fg._gnc_document(accounts, [txn]), encoding="utf-8")
    book = pg.parse_book(p)
    assert sch.build_advance_tax_payments({"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}, book, FY) == [
        (date(2024, 8, 1), 50.0), (date(2024, 8, 1), 100.0)]


def test_the_cumulative_builder_still_returns_four_figures_and_a_dated_flag(tmp_path):
    # ITR-23 changed its sign handling; its own tests are in test_itr23_signed_paid_by.py
    book, g = _book(tmp_path, "ASSET")
    resolved = {"a": SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"))}
    cumulative, any_posting = sch.build_advance_tax_cumulative(resolved, book, FY)
    assert any_posting is True and len(cumulative) == 4

"""
tests/skill_itr_workbook/test_itr33_held_advance_tax.py -- ITR-33: advance tax booked outside an
instalment window is HELD (counted nowhere) until it is ticked in the saved Advance Tax paid list;
self-assessment tax is never advance tax, whatever its date.

Tests marked NEGATIVE assert that the wrong behaviour does not happen; each fails on the code
before ITR-33. Synthetic books and a synthetic data root under tmp_path only.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import date
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

import advance_tax_paid as paid
import agent
import fixture_gen as fg
import instalment_windows as iw
import parse_gnucash as pg
import schedules as sch
import write_workbook as ww

FY = "2024-25"
ENT = "syn-ind"
START = 2024


def _d(s: str) -> date:
    return date.fromisoformat(s)


# --- the window rule: one helper, its own tests -----------------------------------------------

@pytest.mark.parametrize("iso", [
    "2024-06-01", "2024-06-14", "2024-06-15", "2024-09-01", "2024-09-12", "2024-09-15",
    "2024-12-01", "2024-12-15", "2025-03-01", "2025-03-15", "2025-03-25", "2025-03-31"])
def test_dates_in_a_window_are_in(iso):
    assert iw.in_instalment_window(_d(iso), START) is True


@pytest.mark.parametrize("iso", [
    "2024-04-01", "2024-05-31", "2024-06-16", "2024-07-22", "2024-08-15", "2024-09-16", "2024-10-10",
    "2024-11-15", "2024-12-16", "2024-12-31", "2025-01-15", "2025-02-28",
    "2024-03-10", "2025-06-10", "2025-04-01"])                              # NEGATIVE: outside, or another year
def test_dates_outside_a_window_are_out(iso):
    assert iw.in_instalment_window(_d(iso), START) is False


def test_the_window_follows_the_year_it_is_asked_for():                   # NEGATIVE
    assert iw.in_instalment_window(_d("2025-06-10"), 2025) is True
    assert iw.in_instalment_window(_d("2025-06-10"), 2024) is False
    assert iw.in_instalment_window(_d("2024-06-10"), 2025) is False


# --- a synthetic book with an advance-tax account and a self-assessment account ----------------

def _book(tmp_path, adv, sat=(), name="b"):
    g = lambda s: fg._guid(f"ITR33:{name}:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", "EXPENSE", root),
        fg._gnc_account(g("sat"), "Self Assessment Tax", "EXPENSE", root),
        fg._gnc_account(g("bank"), "Bank", "ASSET", root),
    ]
    txns = []
    for n, (acct, iso, value) in enumerate([("adv", i, v) for i, v in adv] + [("sat", i, v) for i, v in sat]):
        txns.append(fg._gnc_txn(g(f"t{n}"), iso, f"entry {n}", [
            fg._gnc_split(g(f"t{n}a"), value, value, g(acct)),
            fg._gnc_split(g(f"t{n}b"), -value, -value, g("bank")),
        ]))
    path = tmp_path / f"{name}.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    resolved = {g("adv"): SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"), path="Advance Tax"),
                g("sat"): SimpleNamespace(tag="TAXPAID_SAT", guid=g("sat"), path="Self Assessment Tax")}
    nodes = {
        g("adv"): SimpleNamespace(section="RetainedEarnings-Expense", total=-sum(v for _i, v in adv)),
        g("sat"): SimpleNamespace(section="RetainedEarnings-Expense", total=-sum(v for _i, v in sat)),
    }
    return pg.parse_book(path), resolved, nodes


def _taxes(tmp_path, adv, sat=(), confirmed=None, name="b"):
    book, resolved, nodes = _book(tmp_path, adv, sat, name)
    kw = {} if confirmed is None else {"confirmed_advance": confirmed}       # the default call is the old call
    tp = sch.build_taxes_paid(resolved, nodes, None, None, book, FY, **kw)
    return tp, book, resolved


def _i234(tp):
    comp = SimpleNamespace(tax_block=SimpleNamespace(tax_liability=100000.0, tax_on_special_rate_income=0.0))
    return sch.build_interest_234(comp, tp, FY, filing_date=date(2025, 7, 31), rules=None)


def _figures(tp):
    i = _i234(tp)
    return {
        "advance": tp.advance_tax, "total": tp.total, "cum": tp.advance_tax_cumulative,
        "nets": tp.advance_tax_window_nets, "credit": tp.advance_tax_year_credit,
        "234a": i.result.s234a.amount, "234b": i.result.s234b.amount, "234c": i.result.s234c.amount,
        "234b_paid": i.result.s234b.advance_tax_paid, "all": i.result.total,
    }


IN_WINDOW = [("2024-06-14", 10000.0), ("2024-09-12", 20000.0), ("2024-12-15", 30000.0), ("2025-03-25", 40000.0)]


# --- negative: a payment on 22 July is held, and no figure moves -----------------------------

def test_NEGATIVE_an_unticked_22_july_payment_changes_no_figure(tmp_path):
    base = _figures(_taxes(tmp_path, IN_WINDOW, name="base")[0])
    held_tp = _taxes(tmp_path, IN_WINDOW + [("2024-07-22", 5000.0)], name="held")[0]
    assert _figures(held_tp) == base                      # Taxes Paid total, 234A, 234B, 234C, every window
    assert held_tp.advance_tax == 100000.0 and held_tp.total == 100000.0 + 0.0
    assert held_tp.advance_tax_window_nets == [10000.0, 20000.0, 30000.0, 0.0]
    assert [r["amount"] for r in held_tp.advance_held] == [5000.0]
    assert held_tp.advance_held[0]["date"] == date(2024, 7, 22)
    assert held_tp.advance_held[0]["reason"] == iw.HELD_REASON
    assert held_tp.advance_confirmed == []


def test_NEGATIVE_a_held_payment_alone_is_in_no_window_and_no_total(tmp_path):
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], name="only")[0]
    assert tp.advance_tax == 0.0 and tp.total == 0.0 and tp.advance_tax_year_credit == 0.0
    assert tp.advance_tax_cumulative == [0.0] * 4 and tp.advance_tax_window_nets == [0.0] * 4
    assert tp.advance_tax_dates_available is False
    assert _i234(tp).warnings == _i234(_taxes(tmp_path, [], name="none")[0]).warnings


def test_NEGATIVE_the_reader_for_fill_from_book_still_lists_it_but_the_split_holds_it(tmp_path):
    book, resolved, _n = _book(tmp_path, IN_WINDOW + [("2024-07-22", 5000.0)], name="rd")
    assert (date(2024, 7, 22), 5000.0) in sch.build_advance_tax_payments(resolved, book, FY)
    s = sch.split_advance_tax_payments(resolved, book, FY)
    assert (date(2024, 7, 22), 5000.0) not in s.counted
    assert [(d, a) for d, a, _p in s.held] == [(date(2024, 7, 22), 5000.0)]


# --- positive: in-window payments count as before; 16 June is held ----------------------------

@pytest.mark.parametrize("iso,idx", [("2024-06-14", 0), ("2024-09-12", 1), ("2024-12-15", 2), ("2025-03-25", 4)])
def test_a_payment_in_a_window_counts_in_its_234c_window_as_before(tmp_path, iso, idx):
    tp = _taxes(tmp_path, [(iso, 1000.0)], name=f"w{idx}")[0]
    assert tp.advance_tax == 1000.0 and tp.total == 1000.0 and tp.advance_held == []
    nets = tp.advance_tax_window_nets
    if idx < 4:
        assert nets[idx] == 1000.0 and sum(nets) == 1000.0
    else:
        assert nets == [0.0] * 4          # 16-31 March cannot cure the 15 March instalment (unchanged)


def test_16_june_is_held(tmp_path):
    tp = _taxes(tmp_path, [("2024-06-16", 1000.0)], name="j16")[0]
    assert tp.advance_tax == 0.0 and [r["date"] for r in tp.advance_held] == [date(2024, 6, 16)]


def test_with_no_off_window_payment_everything_equals_the_old_rule(tmp_path, monkeypatch):
    """The old code counted every dated payment. With only in-window payments the new code gives
    exactly that: switch the window rule off (everything in) and compare the whole schedule."""
    new = _taxes(tmp_path, IN_WINDOW, [("2024-07-15", 2500.0), ("2025-03-31", 1500.0)], name="eq1")[0]
    monkeypatch.setattr(iw, "in_instalment_window", lambda d, y, terms=None: True)
    old = _taxes(tmp_path, IN_WINDOW, [("2024-07-15", 2500.0), ("2025-03-31", 1500.0)], name="eq2")[0]
    assert dataclasses.asdict(new) == dataclasses.asdict(old)
    assert _figures(new) == _figures(old)


# --- self-assessment tax is never advance tax --------------------------------------------------

def test_NEGATIVE_sat_dated_10_june_is_never_advance_tax(tmp_path):
    tp = _taxes(tmp_path, [], sat=[("2024-06-10", 7000.0)], name="sat")[0]
    assert tp.advance_tax == 0.0 and tp.advance_tax_window_nets is not None
    assert tp.advance_tax_cumulative == [0.0] * 4 and tp.total == 0.0
    assert tp.self_assessment_tax == 0.0                       # paid in the year: listed, not counted (ITR-31)
    assert [(r["date"], r["amount"]) for r in tp.sat_in_year_not_counted] == [(date(2024, 6, 10), 7000.0)]


def test_sat_dated_31_march_is_self_assessment_tax_not_advance_tax(tmp_path):
    tp = _taxes(tmp_path, [], sat=[("2025-03-31", 1500.0)], name="sat31")[0]
    assert tp.self_assessment_tax == 1500.0 and tp.advance_tax == 0.0 and tp.total == 1500.0


def test_sat_and_advance_do_not_mix_when_both_are_booked(tmp_path):
    tp = _taxes(tmp_path, [("2024-06-14", 10000.0)], sat=[("2024-06-10", 7000.0)], name="mix")[0]
    assert tp.advance_tax == 10000.0 and tp.advance_tax_window_nets[0] == 10000.0


# --- confirming a held payment -----------------------------------------------------------------

def test_a_held_payment_ticked_with_the_same_date_and_amount_counts_everywhere(tmp_path):
    base = _taxes(tmp_path, IN_WINDOW, name="c0")[0]
    tp = _taxes(tmp_path, IN_WINDOW + [("2024-07-22", 5000.0)], confirmed=[(date(2024, 7, 22), 5000.0)], name="c1")[0]
    assert tp.advance_tax == 105000.0 and tp.total == 105000.0
    assert tp.advance_held == []
    assert [(r["date"], r["amount"], r["note"]) for r in tp.advance_confirmed] == [
        (date(2024, 7, 22), 5000.0, "confirmed in the Advance Tax paid list")]
    assert tp.advance_tax_window_nets == [10000.0, 25000.0, 30000.0, 0.0]       # 22 July is in 16 Jun-15 Sep
    assert tp.advance_tax_cumulative == [10000.0, 35000.0, 65000.0, 65000.0]
    assert _figures(tp)["234c"] <= _figures(base)["234c"]
    assert _figures(tp)["234b_paid"] == 105000.0


def test_NEGATIVE_a_tick_with_the_same_date_and_a_different_amount_does_not_confirm(tmp_path):
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=[(date(2024, 7, 22), 5000.5)], name="amt")[0]
    assert tp.advance_tax == 0.0 and tp.advance_confirmed == [] and len(tp.advance_held) == 1


def test_NEGATIVE_a_tick_with_another_date_does_not_confirm(tmp_path):
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=[(date(2024, 7, 23), 5000.0)], name="dt")[0]
    assert tp.advance_tax == 0.0 and tp.advance_confirmed == []


def test_NEGATIVE_matching_is_one_to_one_two_equal_payments_need_two_ticks(tmp_path):
    two = [("2024-07-22", 5000.0), ("2024-07-22", 5000.0)]
    one_tick = _taxes(tmp_path, two, confirmed=[(date(2024, 7, 22), 5000.0)], name="oo1")[0]
    assert one_tick.advance_tax == 5000.0 and len(one_tick.advance_held) == 1 and len(one_tick.advance_confirmed) == 1
    two_ticks = _taxes(tmp_path, two, confirmed=[(date(2024, 7, 22), 5000.0)] * 2, name="oo2")[0]
    assert two_ticks.advance_tax == 10000.0 and two_ticks.advance_held == []


def test_a_tick_never_makes_an_in_window_payment_count_twice(tmp_path):    # NEGATIVE
    tp = _taxes(tmp_path, [("2024-06-14", 10000.0)], confirmed=[(date(2024, 6, 14), 10000.0)], name="tw")[0]
    assert tp.advance_tax == 10000.0 and tp.advance_confirmed == [] and tp.advance_held == []


# --- the saved paid list -----------------------------------------------------------------------

def _fill(root, lines, entity=ENT, fy=FY):
    return paid.fill_from_book(entity, fy, [(_d(i), a) for i, a in lines], data_root=root)


def test_fill_writes_held_rows_unticked_with_the_reason_and_leaves_in_window_rows_as_before(tmp_path):
    res = _fill(tmp_path, [("2024-06-14", 100.0), ("2024-07-22", 5000.0)])
    saved = paid.load_paid(ENT, FY, tmp_path)
    assert saved[0] == {"date": "2024-06-14", "amount": 100.0, "source": "book"}          # unchanged shape
    assert saved[1]["confirmed"] is False and saved[1]["reason"] == iw.HELD_REASON
    assert res.held == [(_d("2024-07-22"), 5000.0)]
    assert paid.payments(ENT, FY, tmp_path) == [(_d("2024-06-14"), 100.0)]                 # NEGATIVE: held not counted
    assert paid.confirmed_pairs(saved) == []


def test_an_old_file_without_confirmed_or_reason_loads_and_counts_unchanged(tmp_path):
    p = paid.paid_dir(tmp_path) / f"{ENT}__{FY}.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"v": 1, "entity": ENT, "fy": FY, "payments": [
        {"date": "2024-07-22", "amount": 5000.0, "source": "book"},
        {"date": "2024-08-01", "amount": 100.0, "source": "manual"}]}), encoding="utf-8")
    lines = paid.load_paid(ENT, FY, tmp_path)
    assert lines == [{"date": "2024-07-22", "amount": 5000.0, "source": "book"},
                     {"date": "2024-08-01", "amount": 100.0, "source": "manual"}]
    assert len(paid.payments(ENT, FY, tmp_path)) == 2                                      # no reason: not held


def test_ticking_saves_and_counts_and_confirms(tmp_path):
    _fill(tmp_path, [("2024-06-14", 100.0), ("2024-07-22", 5000.0)])
    choices, ticked = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    assert len(choices) == 1 and ticked == [] and "2024-07-22" in choices[0][0] and "5,000.00" in choices[0][0]
    n, ignored = paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    assert (n, ignored) == (1, [])
    assert paid.payments(ENT, FY, tmp_path) == [(_d("2024-06-14"), 100.0), (_d("2024-07-22"), 5000.0)]
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == [(_d("2024-07-22"), 5000.0)]


def test_NEGATIVE_an_unticked_saved_entry_does_not_confirm(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    paid.save_confirmations(ENT, FY, [], tmp_path)                                         # untick
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == []
    assert paid.payments(ENT, FY, tmp_path) == []


def test_NEGATIVE_a_refill_does_not_drop_a_tick(tmp_path):
    _fill(tmp_path, [("2024-06-14", 100.0), ("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    res = _fill(tmp_path, [("2024-06-14", 100.0), ("2024-07-22", 5000.0)])
    assert res.kept_ticks == 1
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == [(_d("2024-07-22"), 5000.0)]


def test_a_refill_keeps_a_tick_only_for_the_same_date_and_amount(tmp_path):               # NEGATIVE
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    _fill(tmp_path, [("2024-07-22", 6000.0)])                                               # the payment changed
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == []
    _fill(tmp_path, [("2024-07-23", 5000.0)])
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == []


def test_two_equal_held_payments_are_two_boxes_and_tick_one_to_one(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0), ("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    assert len(choices) == 2 and choices[0][1] != choices[1][1]
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == [(_d("2024-07-22"), 5000.0)]
    _fill(tmp_path, [("2024-07-22", 5000.0), ("2024-07-22", 5000.0)])                       # re-fill: one tick kept
    assert len(paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path))) == 1


def test_a_stale_tick_is_ignored_and_reported(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    n, ignored = paid.save_confirmations(ENT, FY, ["2024-07-23|5000.00|0"], tmp_path)
    assert n == 0 and ignored == ["2024-07-23|5000.00|0"]


def test_saving_manual_lines_keeps_the_ticks(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    paid.save_manual(ENT, FY, [(_d("2024-06-10"), 10.0)], tmp_path)
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, tmp_path)) == [(_d("2024-07-22"), 5000.0)]


# --- the workbook reads the same saved list ----------------------------------------------------

def _entities_path(root):
    p = root / "itr" / "entities.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    return str(p)


def test_the_workbook_reads_the_ticked_pairs_of_this_entity_and_year(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    ent = SimpleNamespace(key=ENT)
    pairs, lines = agent._confirmed_advance_pairs(ent, FY, _entities_path(tmp_path))
    assert pairs == [(_d("2024-07-22"), 5000.0)] and len(lines) == 1
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=pairs, name="rw")[0]
    assert tp.advance_tax == 5000.0


def test_NEGATIVE_a_tick_for_another_entity_or_year_confirms_nothing(tmp_path):
    _fill(tmp_path, [("2024-07-22", 5000.0)])
    choices, _t = paid.held_choices(paid.load_paid(ENT, FY, tmp_path))
    paid.save_confirmations(ENT, FY, [choices[0][1]], tmp_path)
    ep = _entities_path(tmp_path)
    assert agent._confirmed_advance_pairs(SimpleNamespace(key="other-entity"), FY, ep) == ([], [])
    assert agent._confirmed_advance_pairs(SimpleNamespace(key=ENT), "2023-24", ep) == ([], [])
    assert agent._confirmed_advance_pairs(SimpleNamespace(key="UNKNOWN"), FY, ep) == ([], [])
    assert agent._confirmed_advance_pairs(SimpleNamespace(key=ENT), None, ep) == ([], [])
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=[], name="oth")[0]
    assert tp.advance_tax == 0.0


def test_no_saved_list_leaves_held_payments_held(tmp_path):                                # NEGATIVE
    pairs, lines = agent._confirmed_advance_pairs(SimpleNamespace(key=ENT), FY, _entities_path(tmp_path))
    assert (pairs, lines) == ([], [])
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=pairs, name="nolist")[0]
    assert tp.advance_tax == 0.0 and len(tp.advance_held) == 1


def test_an_unreadable_list_confirms_nothing_and_says_so(tmp_path):
    p = paid.paid_dir(tmp_path) / f"{ENT}__{FY}.json"
    p.parent.mkdir(parents=True)
    p.write_text("not json", encoding="utf-8")
    pairs, lines = agent._confirmed_advance_pairs(SimpleNamespace(key=ENT), FY, _entities_path(tmp_path))
    assert pairs == [] and len(lines) == 1 and "stays held" in lines[0]


# --- the sheet ---------------------------------------------------------------------------------

def _sheet_text(tp):
    wb = Workbook()
    layout = ww.write_taxes_paid_sheet(wb, tp)
    ws = wb["TaxesPaid"]
    return "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None), ws, layout


def test_the_sheet_lists_a_held_payment_for_review_and_the_total_is_unmoved(tmp_path):
    base = _taxes(tmp_path, IN_WINDOW, name="s0")[0]
    tp = _taxes(tmp_path, IN_WINDOW + [("2024-07-22", 5000.0)], name="s1")[0]
    text, ws, layout = _sheet_text(tp)
    assert "Held: outside an instalment window" in text and "2024-07-22" in text
    assert "tick it in the Advance Tax paid list to count it as advance tax" in text
    assert "may be last year's self-assessment tax" in text
    assert ws[layout["total"]].value == base.total


def test_the_sheet_shows_a_confirmed_payment_as_counted(tmp_path):
    tp = _taxes(tmp_path, [("2024-07-22", 5000.0)], confirmed=[(_d("2024-07-22"), 5000.0)], name="s2")[0]
    text, ws, layout = _sheet_text(tp)
    assert "COUNTED as advance tax" in text and "confirmed in the Advance Tax paid list" in text
    assert "Held: outside an instalment window" not in text
    assert ws[layout["total"]].value == 5000.0


def test_the_sheet_has_no_held_block_when_nothing_is_held(tmp_path):                       # NEGATIVE
    text, _ws, _l = _sheet_text(_taxes(tmp_path, IN_WINDOW, name="s3")[0])
    assert "Held" not in text and "COUNTED as advance tax" not in text

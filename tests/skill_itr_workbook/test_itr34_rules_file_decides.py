"""
tests/skill_itr_workbook/test_itr34_rules_file_decides.py -- ITR-34: the tax rules file decides the
advance-tax interest: the rate, the four instalment dates and their shares.

The expected figures are worked out by hand here. Synthetic inputs and tmp_path only.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import socket
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import gradio as gr
import openpyxl
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"
SCRIPTS = ROOT / "src" / "agents" / "skill_itr_workbook" / "scripts"

from ui.tabs import advance_tax as ui_mod  # noqa: E402

import advance_tax as adv  # noqa: E402
import advance_tax_paid as paid  # noqa: E402
import agent  # noqa: E402
import fixture_gen as fg  # noqa: E402
import instalment_windows as iw  # noqa: E402
import interest_234  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import presentation as pres  # noqa: E402
import rules as rules_engine  # noqa: E402
import schedules as sch  # noqa: E402
import write_advance_tax_workbook as writer  # noqa: E402
from test_ui09_hover_and_header_bleed import browser_port  # noqa: E402,F401  (the shared headless browser)

YEARS = ("2024-25", "2025-26", "2026-27")
FY = "2025-26"
FILE_NAME = "tax_rules_AY2026-27.yaml"
SHEETS = ["Computation (New)", "Computation (Old)", "Instalments (New)", "Instalments (Old)", "Flags"]
BUILT_IN = {"rate_per_month": 0.01, "c_installments": [
    {"due": "06-15", "pct": 0.15}, {"due": "09-15", "pct": 0.45},
    {"due": "12-15", "pct": 0.75}, {"due": "03-15", "pct": 1.00}]}


def _shipped(year=FY):
    return rules_engine.load_rules(RULES_DIR, year)


def _block(rate=None, due=None, pct=None) -> dict:
    """The shipped interest_234 block with some values changed; due / pct are {instalment 0-3: value}."""
    block = copy.deepcopy(BUILT_IN)
    if rate is not None:
        block["rate_per_month"] = rate
    for i, v in (due or {}).items():
        block["c_installments"][i]["due"] = v
    for i, v in (pct or {}).items():
        block["c_installments"][i]["pct"] = v
    return block


def _user_file(folder: Path, block, year=FY) -> Path:
    """The shipped file of the year with interest_234 replaced (None: removed), in the user's folder."""
    shipped = _shipped(year)
    raw = copy.deepcopy(shipped.raw)
    if block is None:
        raw["common"].pop("interest_234")
    else:
        raw["common"]["interest_234"] = block
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / shipped.source
    path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def _rules(tmp_path, year=FY, **changes):
    folder = tmp_path / "user_rules"
    _user_file(folder, _block(**changes), year)
    return rules_engine.load_rules([folder, RULES_DIR], year)


def _input(fy=FY, **kw):
    y = int(fy[:4])
    base = dict(entity_name="Synthetic Individual", fy=fy, regime="new", as_of=date(y, 4, 30),
                salary=adv.ProjectedHead(change=3_000_000.0))
    base.update(kw)
    return adv.EstimateInput(**base)


def _floor100(x: float) -> float:
    return float(int(x // 100) * 100) if x > 0 else 0.0


def _by_hand_234c(tax, paid_by=(0, 0, 0, 0), rate=0.01, shares=(0.15, 0.45, 0.75, 1.0),
                  safe=(0.12, 0.36, 0.75, 1.0)) -> float:
    total = 0.0
    for p, share, s, months in zip(paid_by, shares, safe, (3, 3, 3, 1)):
        if p < tax * s:
            total += _floor100(tax * share - p) * rate * months
    return total


def _cells(path) -> dict:
    wb = openpyxl.load_workbook(path)
    return {(ws.title, c.coordinate): c.value for ws in wb for row in ws.iter_rows() for c in row
            if c.value is not None}


def _workbook_cells(tmp_path, inp, rules, name="w") -> dict:
    out = tmp_path / f"{name}.xlsx"
    writer.write_workbook(adv.build_estimate(inp, rules), out)
    return _cells(out)


def _i234(rules, year=FY, tax=100000.0, filing=None, paid_cum=(0.0, 0.0, 0.0, 0.0)):
    y = int(year[:4])
    tp = sch.TaxesPaidSchedule(advance_tax=max(paid_cum), advance_tax_cumulative=list(paid_cum),
                               advance_tax_dates_available=True)
    comp = SimpleNamespace(tax_block=SimpleNamespace(tax_liability=tax, tax_on_special_rate_income=0.0))
    i = sch.build_interest_234(comp, tp, year, filing_date=filing or date(y + 1, 9, 30),
                               due_date=date(y + 1, 7, 31), rules=rules)
    return tp, i


def _itr_block(tp, i234) -> dict:
    wb = openpyxl.Workbook()
    ws = wb.active
    pres.write_234_workings(ws, 1, SimpleNamespace(taxes_paid=tp, interest_234=i234), "B1")
    return {c.coordinate: c.value for row in ws.iter_rows() for c in row if c.value is not None}


def _texts(cells: dict) -> str:
    return "\n".join(str(v) for v in cells.values())


# ---------------------------------------------------------------------------
# The shipped files: nothing changes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("year", YEARS)
def test_the_shipped_file_holds_the_built_in_terms(year):
    terms = interest_234.terms_from_rules(_shipped(year))
    assert not terms.differs and terms.note() == ""
    assert terms.instalments() == interest_234.S234C_INSTALMENTS
    assert terms.rate == interest_234.RATE_PER_MONTH


@pytest.mark.parametrize("year", YEARS)
@pytest.mark.parametrize("regime", ["old", "new"])
def test_shipped_files_give_the_same_estimate_and_workbook(tmp_path, year, regime):
    y = int(year[:4])
    paid_lines = [(date(y, 6, 10), 20000.0), (date(y, 9, 12), 50000.0)]
    inp = _input(year, regime=regime, advance_tax_paid=paid_lines)
    rules = _shipped(year)
    est = adv.build_estimate(inp, rules)
    reg = est.new_regime if regime == "new" else est.old_regime
    assert reg.tax_due > 100000
    assert reg.interest_234c.amount == pytest.approx(
        _by_hand_234c(reg.tax_due, (20000, 70000, 70000, 70000)))
    assert [i.label for i in reg.interest_234c.instalments] == [
        "Q1 (by 15 Jun)", "Q2 (by 15 Sep)", "Q3 (by 15 Dec)", "Q4 (by 15 Mar)"]

    folder = tmp_path / "no_block"
    _user_file(folder, None, year)
    without = rules_engine.load_rules([folder, RULES_DIR], year)
    cells = _workbook_cells(tmp_path, inp, rules, "shipped")
    assert cells == _workbook_cells(tmp_path, inp, without, "without")
    assert "Interest terms" not in _texts(cells)
    assert openpyxl.load_workbook(tmp_path / "shipped.xlsx").sheetnames == SHEETS
    for due in (f"{y}-06-15", f"{y}-09-15", f"{y}-12-15", f"{y + 1}-03-15"):
        assert due in cells.values()


@pytest.mark.parametrize("year", YEARS)
def test_shipped_files_give_the_same_itr_figures_and_cells(year):
    tp, i = _i234(_shipped(year), year)
    assert (i.result.s234a.amount, i.result.s234b.amount, i.result.s234c.amount) == (2000.0, 6000.0, 5050.0)
    block = _itr_block(tp, i)
    assert block == _itr_block(*_i234(None, year))
    assert "Interest u/s 234A / 234B / 234C -- inputs & workings" in block.values()
    text = _texts(block)
    assert "Q1 (by 15 Jun) -- 15% required" in text and "*0.01*3" in text
    assert "Interest terms" not in text and not any("Interest terms" in w for w in i.warnings)


def test_shipped_screen_texts_are_unchanged():
    intro, held = ui_mod._handle_year_texts(FY)
    assert "Advance-tax payments dated outside 1-15 Jun, Sep, Dec or March are held until" in intro
    assert held["info"].startswith(
        "Payments booked to the advance-tax account on a date outside 1-15 Jun, Sep, Dec and March ")
    est = adv.build_estimate(_input(as_of=date(2026, 3, 20)), _shipped())
    assert "no instalment left -- the last one fell due on 15 March." in ui_mod._next_instalment_md(est)


# ---------------------------------------------------------------------------
# Each setting in turn
# ---------------------------------------------------------------------------

def test_another_rate_moves_all_three_charges_and_the_formulas(tmp_path):
    rules = _rules(tmp_path, rate=0.0125)
    tp, i = _i234(rules)
    assert (i.result.s234a.amount, i.result.s234b.amount, i.result.s234c.amount) == (2500.0, 7500.0, 6312.5)
    note = (f"Interest terms from {FILE_NAME}: rate 1.25% a month; instalments 15% by 15 Jun, "
            "45% by 15 Sep, 75% by 15 Dec, 100% by 15 Mar.")
    assert i.warnings[0] == note
    block = _itr_block(tp, i)
    text = _texts(block)
    assert note in text and "*0.0125*" in text and "*0.01*" not in text

    est = adv.build_estimate(_input(), rules)
    tax = est.new_regime.tax_due
    assert est.new_regime.interest_234c.amount == pytest.approx(_by_hand_234c(tax, rate=0.0125))
    cells = _workbook_cells(tmp_path, _input(), rules)
    assert note in cells.values()


@pytest.mark.parametrize("index,share,shares,safe", [
    (0, 0.20, (0.20, 0.45, 0.75, 1.0), (0.12, 0.36, 0.75, 1.0)),
    (1, 0.50, (0.15, 0.50, 0.75, 1.0), (0.12, 0.36, 0.75, 1.0)),
    (2, 0.80, (0.15, 0.45, 0.80, 1.0), (0.12, 0.36, 0.80, 1.0)),
])
def test_another_share_moves_the_figure_the_label_and_the_workbook(tmp_path, index, share, shares, safe):
    rules = _rules(tmp_path, pct={index: share})
    tp, i = _i234(rules)
    want = sum(100000 * s * 0.01 * m for s, m in zip(shares, (3, 3, 3, 1)))
    assert i.result.s234c.amount == pytest.approx(want)
    assert want != 5050.0
    assert f"-- {round(share * 100)}% required" in _texts(_itr_block(tp, i))

    est = adv.build_estimate(_input(), rules)
    reg = est.new_regime
    assert reg.interest_234c.amount == pytest.approx(_by_hand_234c(reg.tax_due, shares=shares, safe=safe))
    assert reg.interest_234c.instalments[index].required_amount == pytest.approx(reg.tax_due * share)
    cells = _workbook_cells(tmp_path, _input(), rules)
    assert share in cells.values()
    assert f"{round(share * 100)}% by" in _texts(cells)


def test_a_safe_share_is_never_above_the_share_the_file_asks_for(tmp_path):
    rules = _rules(tmp_path, pct={0: 0.10, 1: 0.30})
    terms = interest_234.terms_from_rules(rules)
    assert [terms.safe_pct(i) for i in range(4)] == [0.10, 0.30, 0.75, 1.0]
    got = interest_234.compute_234c(100000.0, [10000.0, 30000.0, 75000.0, 100000.0], terms=terms)
    assert got.amount == 0.0                                     # paid exactly what the file asks
    assert [x.relieved for x in got.instalments] == [True] * 4


@pytest.mark.parametrize("index,new_due,probe,counted_before,label", [
    (0, "06-10", date(2025, 6, 12), True, "Q1 (by 10 Jun)"),
    (1, "09-20", date(2025, 9, 18), False, "Q2 (by 20 Sep)"),
    (2, "12-10", date(2025, 12, 12), True, "Q3 (by 10 Dec)"),
    (3, "03-10", date(2026, 3, 12), True, "Q4 (by 10 Mar)"),
])
def test_another_date_moves_paid_by_labels_windows_and_the_workbook(
    tmp_path, index, new_due, probe, counted_before, label,
):
    rules = _rules(tmp_path, due={index: new_due})
    terms = interest_234.terms_from_rules(rules)
    due = date(probe.year, probe.month, int(new_due[-2:]))
    inp = _input(advance_tax_paid=[(probe, 5000.0)], as_of=date(2025, 4, 30))
    before = adv.build_estimate(inp, _shipped()).advance_tax_cumulative_paid[index]
    after = adv.build_estimate(inp, rules)
    assert before == (5000.0 if counted_before else 0.0)
    assert after.advance_tax_cumulative_paid[index] == (0.0 if counted_before else 5000.0)
    assert after.new_regime.interest_234c.instalments[index].label == label

    cells = _workbook_cells(tmp_path, inp, rules)
    assert due.isoformat() in cells.values() and label in cells.values()
    assert label in _texts(_itr_block(*_i234(rules)))

    # the payment window of a changed date ends on it (the last one runs to 31 March)
    if index < 3:
        assert iw.in_instalment_window(due, 2025, terms)
        assert not iw.in_instalment_window(date(due.year, due.month, due.day + 1), 2025, terms)
    else:
        assert iw.in_instalment_window(date(2026, 3, 31), 2025, terms)


def test_next_instalment_and_screen_texts_follow_the_dates(tmp_path, monkeypatch):
    block = {"due": {0: "06-10", 3: "03-10"}}
    rules = _rules(tmp_path, **block)
    est = adv.build_estimate(_input(as_of=date(2025, 6, 12)), rules)
    assert est.new_regime.next_due_instalment["due_date"] == date(2025, 9, 15)
    late = adv.build_estimate(_input(as_of=date(2026, 3, 12)), rules)
    assert "the last one fell due on 10 March." in ui_mod._next_instalment_md(late)
    assert "No instalment left: the last one fell due on 10 March." in _workbook_cells(
        tmp_path, _input(as_of=date(2026, 3, 12)), rules).values()

    data_root = tmp_path / "Data"
    _user_file(data_root / "itr" / "rules", _block(**block))
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    intro, held = ui_mod._handle_year_texts(FY)
    assert "outside 1-10 Jun, 1-15 Sep, 1-15 Dec or March are held" in intro
    assert "outside 1-10 Jun, 1-15 Sep, 1-15 Dec and March " in held["info"]


def test_the_proviso_for_capital_gains_uses_the_files_dates(tmp_path):
    rules = _rules(tmp_path, due={0: "06-25"})
    item = adv.CapitalGainItem(amount=1_000_000.0, gain_type="STCG_111A", sale_date=date(2025, 6, 20))
    old, _ = adv._cg_proviso_exclusions_by_item([item], _shipped(), FY)
    new, _ = adv._cg_proviso_exclusions_by_item([item], rules, FY)
    assert old[0] > 0 and new[0] == 0.0 and new[1] == old[1] == 0.0

    gains = SimpleNamespace(lot_rows=[SimpleNamespace(taxable_gain=100.0, sale_date=date(2025, 6, 20))])
    assert sch.cg_proviso_exclusions(gains, 1000.0, FY)[0][0] == 1000.0
    assert sch.cg_proviso_exclusions(gains, 1000.0, FY, interest_234.terms_from_rules(rules))[0][0] == 0.0


# ---------------------------------------------------------------------------
# The book: held payments, windows, credit warnings
# ---------------------------------------------------------------------------

def _book(tmp_path, entries):
    g = lambda s: fg._guid(f"ITR34:{s}")  # noqa: E731
    root = g("root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("adv"), "Advance Tax", "EXPENSE", root),
        fg._gnc_account(g("bank"), "Bank", "ASSET", root),
    ]
    txns = [fg._gnc_txn(g(f"t{n}"), iso, f"entry {n}", [
        fg._gnc_split(g(f"t{n}a"), v, v, g("adv")), fg._gnc_split(g(f"t{n}b"), -v, -v, g("bank"))])
        for n, (iso, v) in enumerate(entries)]
    path = tmp_path / "b.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    resolved = {g("adv"): SimpleNamespace(tag="TAXPAID_ADV", guid=g("adv"), path="Advance Tax")}
    nodes = {g("adv"): SimpleNamespace(section="RetainedEarnings-Expense", total=-sum(v for _i, v in entries))}
    return pg.parse_book(path), resolved, nodes


def test_taxes_paid_from_the_book_follows_the_files_dates(tmp_path):
    book, resolved, nodes = _book(tmp_path, [("2025-06-12", 1000.0), ("2025-09-18", 2000.0),
                                             ("2025-12-10", -500.0)])
    shipped = sch.build_taxes_paid(resolved, nodes, _shipped(), None, book, FY)
    assert [r["amount"] for r in shipped.advance_held] == [2000.0]        # 18 Sep
    assert shipped.advance_tax_window_nets == [1000.0, 0.0, -500.0, 0.0]

    rules = _rules(tmp_path, due={0: "06-10", 1: "09-20"})
    tp = sch.build_taxes_paid(resolved, nodes, rules, None, book, FY)
    assert [r["amount"] for r in tp.advance_held] == [1000.0]             # 12 Jun now
    assert tp.advance_tax_window_nets == [0.0, 2000.0, -500.0, 0.0]
    assert tp.advance_tax_cumulative == [0.0, 2000.0, 1500.0, 1500.0]
    warning = sch.advance_tax_credit_warnings(tp.advance_tax_window_nets,
                                              interest_234.terms_from_rules(rules))[0]
    assert warning.startswith("Advance-tax entries 21 Sep to 15 Dec net to a credit")


def test_fill_from_book_holds_by_the_files_windows(tmp_path):
    lines = [(date(2025, 6, 12), 1000.0), (date(2025, 9, 18), 2000.0)]
    terms = interest_234.terms_from_rules(_rules(tmp_path, due={0: "06-10", 1: "09-20"}))
    result = paid.fill_from_book("Synthetic Individual", FY, lines, data_root=str(tmp_path / "a"), terms=terms)
    assert result.held == [(date(2025, 6, 12), 1000.0)]
    default = paid.fill_from_book("Synthetic Individual", FY, lines, data_root=str(tmp_path / "b"))
    assert default.held == [(date(2025, 9, 18), 2000.0)]


# ---------------------------------------------------------------------------
# Whose file, and what is missing
# ---------------------------------------------------------------------------

def test_the_users_own_file_wins_over_the_shipped_one(tmp_path):
    rules = _rules(tmp_path, rate=0.02)
    assert interest_234.terms_from_rules(rules).rate == 0.02
    assert interest_234.terms_from_rules(_shipped()).rate == 0.01
    assert rules.source == FILE_NAME


@pytest.mark.parametrize("block", [None, {}, {"rate_per_month": 0.01}, {"c_installments": BUILT_IN["c_installments"]}])
def test_a_missing_key_gives_the_built_in_values(tmp_path, block):
    folder = tmp_path / "u"
    _user_file(folder, block)
    terms = interest_234.terms_from_rules(rules_engine.load_rules([folder, RULES_DIR], FY))
    assert not terms.differs


def test_no_rules_at_all_gives_the_built_in_values():
    assert interest_234.terms_from_rules(None) is interest_234.BUILTIN_TERMS
    assert _i234(None)[1].result.s234c.amount == 5050.0


# ---------------------------------------------------------------------------
# Impossible values: a message naming the file and the key, no figure, nothing written
# ---------------------------------------------------------------------------

_ROWS = BUILT_IN["c_installments"]
BAD = {
    "three instalments": ({"c_installments": _ROWS[:3]}, "c_installments"),
    "five instalments": ({"c_installments": _ROWS + [{"due": "03-31", "pct": 1.0}]}, "c_installments"),
    "not a list": ({"c_installments": "none"}, "c_installments"),
    "no such date": (_block(due={1: "09-31"}), "c_installments"),
    "29 february": (_block(due={3: "02-29"}), "c_installments"),
    "not a date": (_block(due={0: "June"}), "c_installments"),
    "no date": ({"c_installments": [{"pct": 0.15}] + _ROWS[1:]}, "c_installments"),
    "dates out of order": (_block(due={1: "05-15"}), "c_installments"),
    "same date twice": (_block(due={1: "06-15"}), "c_installments"),
    "april after march": (_block(due={3: "04-15"}), "c_installments"),
    "shares out of order": (_block(pct={1: 0.10}), "c_installments"),
    "same share twice": (_block(pct={1: 0.15}), "c_installments"),
    "last share": (_block(pct={3: 0.95}), "c_installments"),
    "share above 1": (_block(pct={3: 1.2}), "c_installments"),
    "share below 0": (_block(pct={0: -0.1}), "c_installments"),
    "share a text": (_block(pct={0: "15%"}), "c_installments"),
    "rate a text": (_block(rate="one"), "rate_per_month"),
    "rate zero": (_block(rate=0), "rate_per_month"),
    "rate negative": (_block(rate=-0.01), "rate_per_month"),
    "rate too high": (_block(rate=0.06), "rate_per_month"),
    "rate true": (_block(rate=True), "rate_per_month"),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_an_impossible_value_is_refused_by_name(tmp_path, name):
    block, key = BAD[name]
    folder = tmp_path / "u"
    _user_file(folder, block)
    rules = rules_engine.load_rules([folder, RULES_DIR], FY)
    with pytest.raises(rules_engine.RulesError) as err:
        interest_234.terms_from_rules(rules)
    assert FILE_NAME in str(err.value) and f"interest_234.{key}" in str(err.value)
    for figure in (lambda: adv.build_estimate(_input(), rules), lambda: _i234(rules)):
        with pytest.raises(rules_engine.RulesError):
            figure()


def test_the_highest_rate_allowed_is_accepted(tmp_path):
    assert interest_234.terms_from_rules(_rules(tmp_path, rate=0.05)).rate == 0.05


def _bad_data_root(tmp_path, monkeypatch) -> Path:
    data_root = tmp_path / "Data"
    _user_file(data_root / "itr" / "rules", _block(rate=0))
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: tmp_path / "outputs")
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: tmp_path / "staging")
    return data_root


def _files(root: Path) -> list:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_the_screen_shows_the_message_and_writes_nothing(tmp_path, monkeypatch):
    _bad_data_root(tmp_path, monkeypatch)
    values = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    values.update(entity_name="Synthetic Individual", fy=FY, as_of="2025-09-01")
    before = _files(tmp_path)
    msg, download, path = ui_mod._handle_compute(*[values[f] for f in ui_mod._FORM_FIELDS])
    assert msg.startswith("Error: ") and FILE_NAME in msg and "interest_234.rate_per_month" in msg
    assert "tax liability" not in msg and download["interactive"] is False and path == ""
    assert _files(tmp_path) == before

    intro, held = ui_mod._handle_year_texts(FY)
    assert "interest_234.rate_per_month" in intro and not re.search(r"\b(Jun|March)\b", intro)
    assert held["info"] == ui_mod._held_info()


def test_fill_from_book_with_a_bad_file_writes_nothing(tmp_path, monkeypatch):
    _bad_data_root(tmp_path, monkeypatch)
    from ui import _book_registry
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: tmp_path / "none.gnucash")
    before = _files(tmp_path)
    md, _box, _state = ui_mod._handle_fill_from_book("Synthetic Individual", FY)
    assert "interest_234.rate_per_month" in md
    assert _files(tmp_path) == before


@pytest.fixture()
def book_screen(tmp_path, monkeypatch):
    """A data folder with one entity and a registered synthetic book, for the two book readers."""
    data_root = tmp_path / "Data"
    (data_root / "itr").mkdir(parents=True)
    (data_root / "itr" / "entities.yaml").write_text(
        'SYN-IND:\n  name: "Synthetic Individual"\n  pan: "AAAPA0000A"\n  status: "Individual"\n'
        '  residency: "Resident"\n', encoding="utf-8")
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "PORTABLE_CONFIG_PATH", tmp_path / "no_config.yaml")
    from ui.tabs import _entity_book
    book = Path(__file__).resolve().parent / "fixtures" / "syn_ind.gnucash"
    monkeypatch.setattr(_entity_book, "resolve_for_ui", lambda key, fy=None: str(book))
    return data_root


_BOOK_PATHS = {
    "prefill": lambda: ui_mod._handle_prefill_from_book("2024-25", "new", "Individual", "SYN-IND"),
    "last year": lambda: ui_mod._handle_fetch_last_year(None, "SYN-IND", "2025-26", "new"),
}


@pytest.mark.parametrize("path", sorted(_BOOK_PATHS))
def test_a_bad_file_fills_no_field_from_the_book(book_screen, path):
    *form, msg = _BOOK_PATHS[path]()
    assert any(not isinstance(v, dict) for v in form), msg          # the shipped file does fill fields

    bad = _user_file(book_screen / "itr" / "rules", _block(rate=0), "2024-25")
    before = _files(book_screen)
    *form, msg = _BOOK_PATHS[path]()
    assert bad.name in msg and "interest_234.rate_per_month" in msg
    assert all(v == gr.update() for v in form)
    assert _files(book_screen) == before


def test_save_estimate_still_works_with_a_bad_file(tmp_path, monkeypatch):
    data_root = _bad_data_root(tmp_path, monkeypatch)
    values = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    values.update(entity_name="Synthetic Individual", fy=FY, as_of="2025-09-01")
    message = str(ui_mod._handle_save("itr34 save", *[values[f] for f in ui_mod._FORM_FIELDS]))
    assert "interest_234" not in message
    assert adv.load_estimate("itr34 save", data_root=str(data_root)).fy == FY


# ---------------------------------------------------------------------------
# The screen text: never empty, and the dates arrive when the tab is opened
# ---------------------------------------------------------------------------

def _tabbed_screen():
    with gr.Blocks() as demo:
        with gr.Tabs():
            with gr.Tab("First"):
                gr.Markdown("nothing here")
            with gr.Tab("Advance Tax") as tab:
                ui_mod.render(container_tab=tab)
    return demo


def test_before_the_tab_is_opened_the_text_is_there_without_dates():
    demo = _tabbed_screen()
    intro = [b.value for b in demo.blocks.values()
             if isinstance(b, gr.Markdown) and str(b.value).startswith("### Advance tax paid (shared list")]
    held = [b.info for b in demo.blocks.values()
            if isinstance(b, gr.CheckboxGroup) and b.label == "Held (outside an instalment window)"]
    assert len(intro) == 1 and len(held) == 1
    assert ("Advance-tax payments dated outside the instalment windows are held until you tick them "
            "in the Held box.") in intro[0]
    assert "on a date outside the instalment windows are not counted" in held[0]
    for text in (intro[0], held[0]):
        assert not re.search(r"\b(Jun|Sep|Dec|March)\b", text)


async def _open_the_tab(port, url) -> tuple:
    """(page text before the tab is clicked, page text once the dates are shown)."""
    import aiohttp

    async with aiohttp.ClientSession() as sess:
        async with sess.put("http://127.0.0.1:%d/json/new?about:blank" % port) as r:
            target = await r.json(content_type=None)
        async with sess.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0) as ws:
            count = 0

            async def call(method, **params):
                nonlocal count
                count += 1
                await ws.send_str(json.dumps({"id": count, "method": method, "params": params}))
                while True:
                    reply = json.loads((await asyncio.wait_for(ws.receive(), 30)).data)
                    if reply.get("id") == count:
                        return reply.get("result", {})

            async def ev(expression):
                got = await call("Runtime.evaluate", expression=expression, returnByValue=True)
                return got.get("result", {}).get("value")

            async def wait_for(expression):
                end = time.time() + 60
                while time.time() < end:
                    if await ev(expression):
                        return True
                    await asyncio.sleep(0.2)
                return False

            tab = ("[...document.querySelectorAll('[role=tab]')]"
                   ".find(b => b.textContent.trim() === 'Advance Tax')")
            await call("Page.navigate", url=url)
            assert await wait_for("!!" + tab), "the page did not load"
            before = await ev("document.body.innerText")
            await ev(tab + ".click()")
            await wait_for("document.body.innerText.includes('dated outside 1-15 Jun')")
            after = await ev("document.body.innerText")
            await call("Page.close")
            return before, after


def test_the_dates_are_on_the_screen_after_the_tab_is_opened_in_a_real_browser(browser_port):
    port, _work = browser_port
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app_port = sock.getsockname()[1]
    demo = _tabbed_screen()
    demo.launch(prevent_thread_lock=True, server_name="127.0.0.1", server_port=app_port, inbrowser=False)
    try:
        before, after = asyncio.run(_open_the_tab(port, "http://127.0.0.1:%d/" % app_port))
    finally:
        demo.close()
    assert "dated outside 1-15 Jun" not in before
    assert "dated outside 1-15 Jun, Sep, Dec or March are held until" in after


def test_the_itr_workbook_run_stops_with_the_message(tmp_path, monkeypatch):
    folder = tmp_path / "rules"
    _user_file(folder, _block(rate=0))
    monkeypatch.setattr(agent, "_resolve_entity", lambda *a, **k: SimpleNamespace(key="UNKNOWN", pan=""))

    def _never(*_a, **_k):
        raise AssertionError("the run went on to the book")

    monkeypatch.setattr(agent, "_pick_book", _never)
    out = tmp_path / "itr.xlsx"
    summary = agent.run(str(out), ay=FY, rules_dir=str(folder), entities_path=str(tmp_path / "entities.yaml"))
    assert summary.startswith(f"ERROR: {FILE_NAME}: interest_234.rate_per_month")
    assert summary.endswith("Nothing was built.")
    assert not any(isinstance(v, (int, float)) for v in _cells(out).values())


# ---------------------------------------------------------------------------
# Held marks older than the instalment dates
# ---------------------------------------------------------------------------

ENT = "Synthetic Individual"
BOOK_LINES = [(date(2025, 6, 12), 1000.0), (date(2025, 9, 18), 2000.0)]
OLD_MARKS = ("The instalment dates in the tax rules file changed after the last Fill from book. The held "
             "marks in the paid list are from before: press Fill from book.")


@pytest.fixture()
def marks(tmp_path, monkeypatch):
    data_root = tmp_path / "Data"
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: tmp_path / "outputs")
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: tmp_path / "staging")
    return data_root


def _own_file(data_root, **changes) -> Path:
    return _user_file(data_root / "itr" / "rules", _block(**(changes or {"due": {0: "06-10", 1: "09-20"}})))


def _fill(data_root):
    paid.fill_from_book(ENT, FY, BOOK_LINES, data_root=str(data_root), terms=ui_mod._terms_for(FY))


def _paid_file(data_root) -> Path:
    return paid.paid_dir(str(data_root)) / f"{paid.paid_key(ENT, FY)}.json"


def _shown() -> str:
    return ui_mod._handle_show_paid(ENT, FY)[0]


def _computed() -> str:
    values = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    values.update(entity_name=ENT, fy=FY, as_of="2025-12-31")
    return ui_mod._handle_compute(*[values[f] for f in ui_mod._FORM_FIELDS])[0]


def _says_old(text: str) -> bool:
    return OLD_MARKS in text


def test_own_file_added_says_the_marks_are_old_until_the_next_fill(marks):
    _fill(marks)
    assert not _says_old(_shown()) and not _says_old(_computed())
    _own_file(marks)
    before = _paid_file(marks).read_bytes()
    view = _shown()
    assert view.startswith("**" + OLD_MARKS)
    assert _says_old(_computed())
    assert _paid_file(marks).read_bytes() == before            # no mark is rewritten by itself
    _fill(marks)
    assert not _says_old(_shown()) and not _says_old(_computed())
    assert json.loads(_paid_file(marks).read_text(encoding="utf-8"))["windows"] == [
        "1-10 Jun, 1-20 Sep, 1-15 Dec", "March"]


def test_own_file_removed_again_says_the_marks_are_old_until_the_next_fill(marks):
    own = _own_file(marks)
    _fill(marks)
    assert not _says_old(_shown())
    own.unlink()
    assert _says_old(_shown()) and _says_old(_computed())
    _fill(marks)
    assert not _says_old(_shown()) and not _says_old(_computed())
    assert "windows" not in json.loads(_paid_file(marks).read_text(encoding="utf-8"))


def test_manual_lines_only_never_say_the_marks_are_old(marks):
    paid.save_manual(ENT, FY, [(date(2025, 6, 12), 1000.0)], data_root=str(marks))
    _own_file(marks)
    assert not _says_old(_shown()) and not _says_old(_computed())


def test_shipped_rules_leave_the_paid_file_as_it_was_before(marks):
    _fill(marks)
    want = json.dumps({"v": 1, "entity": ENT, "fy": FY, "payments": [
        {"date": "2025-06-12", "amount": 1000.0, "source": "book"},
        {"date": "2025-09-18", "amount": 2000.0, "source": "book", "confirmed": False, "reason": iw.HELD_REASON},
    ]}, indent=2)
    assert _paid_file(marks).read_text(encoding="utf-8") == want
    # an old paid file has no entry: with the shipped file there is nothing to say
    assert not _says_old(_shown()) and not _says_old(_computed())


def test_saving_manual_lines_and_ticks_keeps_the_stored_windows(marks):
    _own_file(marks)
    _fill(marks)
    stored = paid.stored_windows(ENT, FY, data_root=str(marks))
    assert stored == ui_mod._terms_for(FY).payment_window_parts()
    paid.save_manual(ENT, FY, [(date(2025, 7, 1), 10.0)], data_root=str(marks))
    assert paid.stored_windows(ENT, FY, data_root=str(marks)) == stored
    held = paid.held_choices(paid.load_paid(ENT, FY, data_root=str(marks)))[0]
    paid.save_confirmations(ENT, FY, [held[0][1]], data_root=str(marks))
    assert paid.stored_windows(ENT, FY, data_root=str(marks)) == stored
    assert not _says_old(_shown())


# ---------------------------------------------------------------------------
# No second copy of the numbers
# ---------------------------------------------------------------------------

_SECOND_COPY = (
    r"\(6,\s*15\)", r"\(9,\s*15\)", r"\(12,\s*15\)", r"\(3,\s*15\)",
    r"date\([^()]*,\s*(6|9|12|3),\s*15\)",
    r"0\.15\b", r"0\.45\b", r"0\.75\b",
    r"RATE_PER_MONTH\s*=", r"\*\s*0\.01\b",
    r"\b15 (Jun|Sep|Dec|Mar)",
)


def _code_only(path: Path) -> str:
    """The source without comments and docstrings."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r'(?s)(""".*?""")', "", text)
    return "\n".join(line.split("#")[0] for line in text.splitlines())


def test_no_second_copy_of_the_rate_the_dates_or_the_shares():
    files = [SCRIPTS / f for f in (
        "advance_tax.py", "advance_tax_paid.py", "schedules.py", "presentation.py",
        "write_advance_tax_workbook.py", "instalment_windows.py")]
    files += [ROOT / "ui" / "tabs" / "advance_tax.py"]
    found = []
    for path in files:
        code = _code_only(path)
        # the return form's own income columns stay
        code = re.sub(r"(?s)_QUARTER_LABELS = \(.*?\)\n\n", "", code)
        found += [f"{path.name}: {m.group(0)}" for pattern in _SECOND_COPY for m in re.finditer(pattern, code)]
    assert found == []

"""
tests/skill_itr_workbook/test_advance_tax.py -- required PR1 tests for
scripts/advance_tax.py (2026-08 advance-tax-estimator work):

  (i)   year-end-unchanged regression: schedules.py's own compute path is
        untouched by the tax_core extraction.
  (ii)  anti-drift: advance_tax.build_estimate(...) and
        schedules.build_all_schedules(...) produce the SAME tax liability
        on identical full-year data, for both regimes.
  (iii) the three boxes per head (actual to date, one-off, change), the full-year
        TDS credit, the next instalment and the saved-file version.
  (iv)  a capital-gains item with no sale_date is flagged and gets NO
        s.234C first-proviso relief in any instalment.
  (v)   manual mode works with no book/resolved/node_by_guid at all.

Fully offline; synthetic fixtures only (fixture_gen.py + the existing
syn_ind.* fixtures already used by test_schedules.py). No access to any
Data/ path, any *.gnucash file outside tests/fixtures, or the live
PortableApps store.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = ROOT / "src" / "agents" / "skill_itr_workbook" / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"


import parse_eguile as pe  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import configs  # noqa: E402
import mapping as mapping_engine  # noqa: E402
import rules as rules_engine  # noqa: E402
import schedules as sch  # noqa: E402
import fixture_gen  # noqa: E402
import advance_tax as adv  # noqa: E402

YEAR_KEY = "2024-25"


@pytest.fixture(scope="module")
def syn_ind_resolved():
    tree = pe.parse_html(fixture_gen.build_syn_ind_html())
    loaded = configs.load_mapping(FIXTURES / "syn_ind.mapping.yaml")
    result = mapping_engine.resolve_tree(tree, loaded)
    assert not result.blocked
    return tree, result.resolved


@pytest.fixture(scope="module")
def syn_ind_book():
    return pg.parse_book(FIXTURES / "syn_ind.gnucash")


@pytest.fixture(scope="module")
def entity_and_scrips():
    entities = configs.load_entities(ROOT / "bundling" / "canonical" / "itr" / "entities.example.yaml")
    scrips = configs.load_scrips(ROOT / "bundling" / "canonical" / "itr" / "scrips.example.yaml")
    return entities["SYN-IND"], scrips


@pytest.fixture(scope="module")
def rules():
    return rules_engine.load_rules(RULES_DIR, YEAR_KEY)


@pytest.fixture(scope="module")
def fmv_tables():
    return sch.load_fmv_tables()


# ---------------------------------------------------------------------------
# (i) year-end-unchanged regression
# ---------------------------------------------------------------------------

def test_year_end_compute_tax_still_matches_tax_core(rules):
    # schedules.compute_tax is a thin re-export of tax_core.compute_tax_on --
    # the extraction must not have changed year-end behavior at all.
    import tax_core

    fy_end = date(2025, 3, 31)
    a = sch.compute_tax(
        normal_income=1_000_000.0, special_rate_tax=15_000.0,
        special_rate_income_amount=200_000.0, rules=rules, regime="new",
        status="Individual", dob="1990-01-01", fy_end=fy_end,
    )
    b = tax_core.compute_tax_on(
        normal_income=1_000_000.0, special_rate_tax=15_000.0,
        special_rate_income_amount=200_000.0, rules=rules, regime="new",
        status="Individual", dob="1990-01-01", fy_end=fy_end,
    )
    assert a == b
    assert a.tax_liability > 0


# ---------------------------------------------------------------------------
# (ii) anti-drift: estimator and year-end workbook must agree
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("regime", ["new", "old"])
def test_estimator_matches_year_end_tax_liability(
    syn_ind_resolved, syn_ind_book, entity_and_scrips, rules, fmv_tables, regime,
):
    tree, resolved = syn_ind_resolved
    entity, scrips = entity_and_scrips
    node_by_guid = sch._node_by_guid(tree)
    fy_end = date(2025, 3, 31)

    # Year-end path: form16=None so both engines read the identical
    # book-derived salary figure (form16 handling is out of scope for the
    # estimator's from_book() populator, which never reads a Form 16).
    model = sch.build_all_schedules(
        tree, resolved, syn_ind_book, None, YEAR_KEY, rules, regime,
        entity.status, entity.dob, scrips, fmv_tables, residency=entity.residency,
    )
    year_end_liability = model.computation.tax_block.tax_liability

    est_input = adv.from_book(
        resolved, node_by_guid, syn_ind_book, YEAR_KEY, rules,
        entity_name=entity.name, regime=regime, status=entity.status, dob=entity.dob,
        scrips=scrips, fmv_tables=fmv_tables, residency=entity.residency, as_of=fy_end,
    )
    # No VIA deductions in this fixture's book, so the estimator's
    # documented old-regime-only VIA simplification cannot introduce drift
    # here either way.
    est_input.deductions_via = 0.0
    estimate = adv.build_estimate(est_input, rules)
    regime_estimate = estimate.new_regime if regime == "new" else estimate.old_regime

    assert regime_estimate.tax_liability == pytest.approx(year_end_liability, abs=0.01)


# ---------------------------------------------------------------------------
# (iii) the three boxes: actual to date, one-off, change
# ---------------------------------------------------------------------------

AS_OF = date(2024, 9, 15)          # FY 2024-25: 168 days elapsed, 197 remaining
ELAPSED, REMAINING = 168, 197


def _inp(**kw):
    base = dict(entity_name="SYN-TEST", fy=YEAR_KEY, regime="new", as_of=AS_OF)
    base.update(kw)
    return adv.EstimateInput(**base)


def test_day_count_is_unchanged():
    assert _inp().day_factor() == pytest.approx(REMAINING / ELAPSED)
    assert _inp(as_of=date(2024, 4, 1)).day_factor() == pytest.approx(364 / 1)     # day 1 of the year
    assert _inp(as_of=date(2025, 3, 31)).day_factor() == 0.0                       # last day
    assert _inp(as_of=date(2025, 6, 1)).day_factor() == 0.0                        # after the year: never negative
    assert _inp(as_of=date(2024, 1, 1)).day_factor() == pytest.approx(455 / 1)     # before the year: elapsed floors at 1


def test_a_head_with_no_boxes_touched_runs_straight_on():
    f = REMAINING / ELAPSED
    head = adv.ProjectedHead(actual_to_date=300_000.0)
    assert head.rest_of_year(f) == pytest.approx(300_000.0 * f)
    assert head.full_year(f) == pytest.approx(300_000.0 + 300_000.0 * f)


def test_one_off_comes_out_of_the_run_rate_and_change_is_added():
    f = REMAINING / ELAPSED
    head = adv.ProjectedHead(actual_to_date=300_000.0, one_off=60_000.0, change=-25_000.0)
    assert head.rest_of_year(f) == pytest.approx((300_000.0 - 60_000.0) * f - 25_000.0)
    assert head.full_year(f) == pytest.approx(300_000.0 + (300_000.0 - 60_000.0) * f - 25_000.0)
    # a plus change adds, a minus change takes off
    assert adv.ProjectedHead(100.0, 0.0, 50.0).rest_of_year(0.0) == 50.0
    assert adv.ProjectedHead(100.0, 0.0, -50.0).rest_of_year(0.0) == -50.0


def test_every_head_and_tds_use_the_same_three_boxes_in_the_tax(rules):
    f = REMAINING / ELAPSED
    inp = _inp(
        salary=adv.ProjectedHead(300_000.0, 10_000.0, 5_000.0),
        remuneration=adv.ProjectedHead(100_000.0, 0.0, -2_000.0),
        rent=adv.ProjectedHead(50_000.0, 50_000.0, 0.0),
        interest=adv.ProjectedHead(20_000.0, 0.0, 0.0),
        other_sources_other=7_000.0,
    )
    est = adv.build_estimate(inp, rules)
    expected = (
        inp.salary.full_year(f) + inp.remuneration.full_year(f) + inp.rent.full_year(f)
        + inp.interest.full_year(f) + 7_000.0
    )
    assert est.new_regime.normal_income == pytest.approx(expected)
    assert est.full_year("salary") == pytest.approx(inp.salary.full_year(f))
    assert est.full_year("rent") == pytest.approx(50_000.0)       # the whole actual was one-off


def test_capital_gains_and_other_sources_are_never_projected(rules):
    cg = [adv.CapitalGainItem(amount=100_000.0, gain_type="STCG_111A", sale_date=date(2024, 8, 1))]
    early = adv.build_estimate(_inp(capital_gains=cg, other_sources_other=7_000.0, as_of=date(2024, 6, 1)), rules)
    late = adv.build_estimate(_inp(capital_gains=cg, other_sources_other=7_000.0, as_of=date(2025, 2, 1)), rules)
    assert early.new_regime.cg_tax.st_taxable == late.new_regime.cg_tax.st_taxable == 100_000.0
    assert early.new_regime.normal_income == late.new_regime.normal_income == 7_000.0


# ---------------------------------------------------------------------------
# TDS: the FULL-YEAR figure comes off the tax (red-flag fix)
# ---------------------------------------------------------------------------

def _tds_inp(**kw):
    return _inp(salary=adv.ProjectedHead(actual_to_date=900_000.0),
                tds=adv.ProjectedHead(actual_to_date=40_000.0, one_off=0.0, change=15_000.0), **kw)


def test_tax_due_takes_off_the_full_year_tds_not_the_tds_to_date(rules):
    inp = _tds_inp()
    est = adv.build_estimate(inp, rules)
    full_tds = inp.tds.full_year(inp.day_factor())
    assert full_tds != 40_000.0
    assert est.tds_full_year == pytest.approx(full_tds)
    for reg in (est.new_regime, est.old_regime):
        assert reg.tax_due == pytest.approx(max(0.0, reg.tax_liability - full_tds))
        assert reg.tax_due != pytest.approx(max(0.0, reg.tax_liability - 40_000.0))
        # the s.234C base is that same figure
        assert reg.interest_234c.instalments[3].tax_due_considered == pytest.approx(reg.tax_due)


def test_tds_that_runs_straight_on_matches_the_old_remainder_arithmetic(rules):
    # no TDS box touched: the full year is the actual run on at its own pace
    f = REMAINING / ELAPSED
    est = adv.build_estimate(_inp(salary=adv.ProjectedHead(actual_to_date=900_000.0),
                                  tds=adv.ProjectedHead(actual_to_date=40_000.0)), rules)
    assert est.tds_full_year == pytest.approx(40_000.0 * (1 + f))


def test_tax_due_never_goes_below_zero(rules):
    est = adv.build_estimate(_inp(salary=adv.ProjectedHead(actual_to_date=100_000.0),
                                  tds=adv.ProjectedHead(actual_to_date=90_000.0)), rules)
    assert est.new_regime.tax_due == 0.0 and est.old_regime.tax_due == 0.0


# ---------------------------------------------------------------------------
# Next instalment
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("as_of,label", [
    (date(2024, 4, 1), "Q1"), (date(2024, 6, 15), "Q1"), (date(2024, 6, 16), "Q2"),
    (date(2024, 9, 15), "Q2"), (date(2024, 12, 15), "Q3"), (date(2024, 12, 16), "Q4"),
    (date(2025, 3, 15), "Q4"),
])
def test_next_instalment_is_the_first_one_not_yet_past(rules, as_of, label):
    est = adv.build_estimate(_tds_inp(as_of=as_of), rules)
    for reg in (est.new_regime, est.old_regime):
        nxt = reg.next_due_instalment
        assert nxt["none_left"] is False
        assert nxt["label"].startswith(label)


def test_next_instalment_figures_agree_with_the_schedule(rules):
    inp = _tds_inp(advance_tax_paid=[(date(2024, 6, 10), 12_345.0), (date(2024, 7, 1), -345.0)])
    est = adv.build_estimate(inp, rules)
    reg = est.new_regime
    nxt = reg.next_due_instalment
    assert nxt["due_date"] == date(2024, 9, 15)
    assert nxt["due_so_far"] == pytest.approx(reg.interest_234c.instalments[1].required_amount)
    assert nxt["paid_so_far"] == pytest.approx(12_000.0)
    assert nxt["to_pay"] == pytest.approx(max(0.0, nxt["due_so_far"] - 12_000.0))


@pytest.mark.parametrize("as_of", [date(2025, 3, 16), date(2025, 3, 31), date(2025, 7, 1)])
def test_after_15_march_there_is_no_instalment_left(rules, as_of):
    est = adv.build_estimate(_tds_inp(as_of=as_of), rules)
    for reg in (est.new_regime, est.old_regime):
        assert reg.next_due_instalment["none_left"] is True
        assert reg.next_due_instalment["to_pay"] is None
        assert reg.next_due_instalment["due_date"] is None


def test_a_credit_in_the_paid_list_lowers_paid_so_far(rules):
    inp = _tds_inp(advance_tax_paid=[(date(2024, 6, 10), 10_000.0), (date(2024, 6, 12), -4_000.0)])
    est = adv.build_estimate(inp, rules)
    assert est.advance_tax_cumulative_paid[0] == pytest.approx(6_000.0)
    assert est.new_regime.next_due_instalment["paid_so_far"] == pytest.approx(6_000.0)


def test_the_blank_remainders_machinery_is_gone():
    for gone in ("annualise", "FLAG", "STRAIGHT_LINE"):
        assert not hasattr(adv, gone)
    inp = _inp()
    for gone in ("blank_remainders", "tds_to_date", "unprojected_heads"):
        assert not hasattr(inp, gone)
    assert not hasattr(adv.ProjectedHead(), "projected_remainder")


# ---------------------------------------------------------------------------
# (iv) undated CG item is flagged and gets no s.234C relief
# ---------------------------------------------------------------------------

def test_undated_capital_gain_flagged_and_no_234c_relief():
    dated = adv.CapitalGainItem(amount=100_000.0, gain_type="LTCG_112A", sale_date=date(2024, 8, 1))
    undated = adv.CapitalGainItem(amount=200_000.0, gain_type="STCG_111A", sale_date=None)
    inp = adv.EstimateInput(
        entity_name="SYN-TEST", fy=YEAR_KEY, regime="new",
        capital_gains=[dated, undated],
    )
    assert undated.undated
    assert inp.undated_capital_gains() == [undated]

    rules_cfg = rules_engine.load_rules(RULES_DIR, YEAR_KEY)
    estimate = adv.build_estimate(inp, rules_cfg)
    assert estimate.undated_capital_gains == [undated]
    assert estimate.undated_cg_amount == 200_000.0

    excluded, any_undated = adv._cg_proviso_exclusions_by_item(inp.capital_gains, rules_cfg, YEAR_KEY)
    assert any_undated is True
    # The undated STCG item's tax must never be excluded from ANY
    # instalment's base -- i.e. it gets zero relief throughout, the
    # conservative (never a silent "assumed Q1") direction.
    stcg_rate = adv._cg_rates(rules_cfg)[1]
    undated_item_tax = undated.amount * stcg_rate
    for excl in excluded:
        assert excl <= dated.amount * adv._cg_rates(rules_cfg)[0] + 0.01
        assert excl < undated_item_tax + dated.amount * adv._cg_rates(rules_cfg)[0]


# ---------------------------------------------------------------------------
# (v) manual mode works with no book present
# ---------------------------------------------------------------------------

def test_manual_mode_works_with_no_book_at_all():
    inp = adv.EstimateInput(
        entity_name="Manual Entry, No Book", fy=YEAR_KEY, regime="new", status="Individual",
        dob="1985-05-05", as_of=date(2024, 11, 1),
        salary=adv.ProjectedHead(actual_to_date=600_000.0, change=20_000.0),
        interest=adv.ProjectedHead(actual_to_date=5_000.0),
        capital_gains=[adv.CapitalGainItem(amount=50_000.0, gain_type="LTCG_112A", sale_date=date(2024, 9, 1))],
        tds=adv.ProjectedHead(actual_to_date=30_000.0),
        advance_tax_paid=[(date(2024, 6, 15), 10_000.0)],
    )
    rules_cfg = rules_engine.load_rules(RULES_DIR, YEAR_KEY)
    estimate = adv.build_estimate(inp, rules_cfg)

    assert estimate.new_regime.tax_liability >= 0
    assert estimate.old_regime.tax_liability >= 0
    assert estimate.undated_capital_gains == []


def test_save_load_roundtrip_manual_mode(tmp_path):
    inp = adv.EstimateInput(
        entity_name="Roundtrip Test", fy=YEAR_KEY, regime="old",
        salary=adv.ProjectedHead(actual_to_date=100_000.0, one_off=5_000.0, change=-1_000.0),
        tds=adv.ProjectedHead(actual_to_date=8_000.0, one_off=0.0, change=2_500.0),
        capital_gains=[adv.CapitalGainItem(amount=1_000.0, gain_type="OTHER", sale_date=None, note="test note")],
        advance_tax_paid=[(date(2024, 6, 15), 5_000.0)],       # never saved with the estimate
    )
    path = adv.save_estimate("rt", inp, data_root=tmp_path / "Data")
    loaded = adv.load_estimate("rt", data_root=tmp_path / "Data")

    assert loaded.entity_name == "Roundtrip Test"
    assert loaded.salary == inp.salary and loaded.tds == inp.tds
    assert loaded.capital_gains[0].note == "test note"
    assert loaded.capital_gains[0].sale_date is None
    assert loaded.advance_tax_paid == []
    assert adv.list_estimates(data_root=tmp_path / "Data") == ["rt"]
    import json
    assert json.loads(path.read_text(encoding="utf-8"))["v"] == 2


def test_load_never_writes_and_refuses_a_file_without_version_2(tmp_path):
    import json
    d = tmp_path / "Data" / "advance_tax"
    d.mkdir(parents=True)
    f = d / "old.json"
    f.write_text(json.dumps({"entity_name": "X", "fy": YEAR_KEY}), encoding="utf-8")
    before = (f.read_bytes(), f.stat().st_mtime_ns)
    with pytest.raises(adv.OlderFormatError):
        adv.load_estimate("old", data_root=tmp_path / "Data")
    assert (f.read_bytes(), f.stat().st_mtime_ns) == before
    assert sorted(p.name for p in d.iterdir()) == ["old.json"]


# ---------------------------------------------------------------------------
# xlsx writer: live-formula instalment schedule, and the three fix-pinning checks
# ---------------------------------------------------------------------------

import re  # noqa: E402


def _cell_value(wb, sheet, ref):
    """Evaluate a cell of the written workbook: a plain value, or a formula made
    only of cell references, numbers, + - * / and MAX/MIN (all this writer emits)."""
    ref = ref.replace("$", "")
    v = wb[sheet][ref].value
    if not (isinstance(v, str) and v.startswith("=")):
        return v

    def sub(m):
        sh = m.group(1) or sheet
        return repr(float(_cell_value(wb, sh, m.group(2) + m.group(3))))

    expr = re.sub(r"(?:'([^']+)'!)?(\$?[A-Z]+\$?)(\d+)", sub, v[1:])
    return float(eval(expr, {"__builtins__": {}}, {"MAX": max, "MIN": min}))


def _find_row(wb, sheet, label_start):
    ws = wb[sheet]
    for row in ws.iter_rows(min_col=1, max_col=1):
        c = row[0]
        if isinstance(c.value, str) and c.value.startswith(label_start):
            return c.row
    raise AssertionError(f"{label_start!r} not found on {sheet}")


def _written(tmp_path, rules_cfg, **kw):
    import write_advance_tax_workbook as wr
    from openpyxl import load_workbook
    inp = _inp(
        salary=adv.ProjectedHead(actual_to_date=900_000.0, one_off=20_000.0, change=10_000.0),
        interest=adv.ProjectedHead(actual_to_date=10_000.0),
        tds=adv.ProjectedHead(actual_to_date=40_000.0, one_off=0.0, change=15_000.0),
        capital_gains=[adv.CapitalGainItem(amount=200_000.0, gain_type="LTCG_112A", sale_date=date(2024, 8, 1))],
        advance_tax_paid=[(date(2024, 6, 10), 20_000.0)], **kw,
    )
    estimate = adv.build_estimate(inp, rules_cfg)
    out = tmp_path / "advance_tax_estimate.xlsx"
    wr.write_workbook(estimate, out)
    return estimate, load_workbook(out)


def test_write_workbook_produces_formulas_not_baked_values(tmp_path, rules):
    estimate, wb = _written(tmp_path, rules)
    assert {"Computation (New)", "Computation (Old)", "Instalments (New)", "Instalments (Old)", "Flags"} <= set(wb.sheetnames)
    ws = wb["Instalments (New)"]
    formula_cells = [
        c.value for row in ws.iter_rows() for c in row
        if isinstance(c.value, str) and c.value.startswith("=")
    ]
    assert any("MAX(0," in f for f in formula_cells)


@pytest.mark.parametrize("regime,sheet_c,sheet_i", [
    ("new", "Computation (New)", "Instalments (New)"), ("old", "Computation (Old)", "Instalments (Old)"),
])
def test_workbook_tax_due_cell_takes_off_the_full_year_tds(tmp_path, rules, regime, sheet_c, sheet_i):
    # pins write_advance_tax_workbook's tax-due formula (was MAX(0, liability - TDS to date))
    estimate, wb = _written(tmp_path, rules)
    reg = estimate.new_regime if regime == "new" else estimate.old_regime
    due_row = _find_row(wb, sheet_i, "Tax due on returned income")
    assert "full-year TDS" in wb[sheet_i].cell(row=due_row, column=1).value
    cell = _cell_value(wb, sheet_i, f"B{due_row}")
    assert cell == pytest.approx(reg.tax_due, abs=0.005)
    assert cell != pytest.approx(max(0.0, reg.tax_liability - 40_000.0), abs=0.005)
    # and the TDS row the formula reads holds the full-year figure
    tds_row = _find_row(wb, sheet_c, "TDS credited")
    assert wb[sheet_c].cell(row=tds_row, column=2).value == pytest.approx(estimate.tds_full_year)
    assert wb[sheet_c].cell(row=tds_row, column=3).value == 40_000.0          # actual to date
    assert wb[sheet_c].cell(row=tds_row, column=5).value == 15_000.0          # change


@pytest.mark.parametrize("regime,sheet_i", [("new", "Instalments (New)"), ("old", "Instalments (Old)")])
def test_workbook_excluded_and_required_columns_use_the_full_year_tds(tmp_path, rules, regime, sheet_i):
    # pins _excluded_amount (was liability - tds_to_date): the first-proviso exclusion
    # must come off the same base the s.234C figure uses, so the sheet's own formula
    # for the required cumulative amount matches the engine's, instalment by instalment.
    estimate, wb = _written(tmp_path, rules)
    reg = estimate.new_regime if regime == "new" else estimate.old_regime
    first = _find_row(wb, sheet_i, "Q1")
    excluded = [wb[sheet_i].cell(row=first + i, column=4).value for i in range(4)]
    assert any(x > 0 for x in excluded)                      # the dated gain really is excluded early on
    for i, inst in enumerate(reg.interest_234c.instalments):
        row = first + i
        assert _cell_value(wb, sheet_i, f"E{row}") == pytest.approx(inst.required_amount, abs=0.005)
        assert excluded[i] == pytest.approx(reg.tax_due - inst.tax_due_considered, abs=0.005)


def test_workbook_next_instalment_block_matches_the_engine(tmp_path, rules):
    estimate, wb = _written(tmp_path, rules)
    sheet = "Instalments (New)"
    nxt = estimate.new_regime.next_due_instalment
    r = _find_row(wb, sheet, "Next instalment")
    assert wb[sheet].cell(row=r + 2, column=2).value == nxt["due_date"].isoformat()
    assert _cell_value(wb, sheet, f"B{r + 3}") == pytest.approx(nxt["due_so_far"], abs=0.005)
    assert _cell_value(wb, sheet, f"B{r + 4}") == pytest.approx(nxt["paid_so_far"], abs=0.005)
    assert _cell_value(wb, sheet, f"B{r + 5}") == pytest.approx(nxt["to_pay"], abs=0.005)


def test_workbook_shows_the_three_boxes_and_has_no_straight_line_or_unprojected_wording(tmp_path, rules):
    estimate, wb = _written(tmp_path, rules)
    ws = wb["Computation (New)"]
    r = _find_row(wb, "Computation (New)", "Salary")
    f = estimate.factor
    assert [ws.cell(row=r, column=c).value for c in (3, 4, 5)] == [900_000.0, 20_000.0, 10_000.0]
    assert ws.cell(row=r, column=6).value == pytest.approx((900_000.0 - 20_000.0) * f + 10_000.0)
    assert ws.cell(row=r, column=2).value == pytest.approx(900_000.0 + (900_000.0 - 20_000.0) * f + 10_000.0)
    text = " ".join(str(c.value) for name in wb.sheetnames for row in wb[name].iter_rows() for c in row if c.value)
    for gone in ("straight-line", "STRAIGHT-LINE", "UNPROJECTED", "unprojected", "Annualise"):
        assert gone not in text

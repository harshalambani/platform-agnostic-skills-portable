"""
ITR-29: a growth or decline % for each income type on the Advance Tax screen.

Synthetic data only. Negatives (each fails on the ITR-28 code, which had one % for all heads):
  - one type's % changes only that head and that type's TDS; the others are byte-equal,
  - an estimate saved with the single ITR-28 % loads with that % on every head,
  - a file with no growth at all loads as 0 for every head,
  - the full-year TDS still replaces the TDS to date,
  - capital gains and other sources are untouched by any %.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

import advance_tax as adv
import rules as rules_engine
from pathlib import Path
from ui.tabs import advance_tax as ui_mod

ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"
H = adv.ProjectedHead
HEADS = adv.LAST_YEAR_HEADS


@pytest.fixture(scope="module")
def rules():
    return rules_engine.load_rules(RULES_DIR, "2024-25")


def _est(growth=None, **kw):
    est = adv.EstimateInput(
        entity_name="SYN-IND", fy="2024-25", regime="new", as_of=date(2024, 9, 15),
        salary=H(600000, 40000, -1500), remuneration=H(120000, 0, 5000), rent=H(90000, 0, 0),
        interest=H(30000, 2000, 0), tds=H(45000, 1000, 300), other_sources_other=7000.0,
        capital_gains=[adv.CapitalGainItem(150000, "LTCG_112A", date(2024, 7, 2))],
        deductions_via=100000.0, method=adv.METHOD_LAST_YEAR, growth_pct_by_head=dict(growth or {}), **kw)
    est.salary.last_year, est.remuneration.last_year = 1_000_000.0, 200_000.0
    est.rent.last_year, est.interest.last_year = 60_000.0, 40_000.0
    est.tds_rate_pct = {"salary": 10.0, "remuneration": 10.0, "rent": 5.0, "interest": 10.0, "dividend": 10.0}
    est.ly_tds = {"tcs": 300.0, "unassigned": 700.0}
    return est


def _per_type(est):
    f = est.day_factor()
    heads = {h: est.head_full_year(h, f) for h in HEADS}
    tds = {t: est.tds_rate_pct[t] / 100.0 * est._tds_base(t, f) for t in adv.TDS_TYPES}
    return heads, tds


@pytest.mark.parametrize("changed", HEADS)
def test_one_types_percent_changes_only_that_head_and_its_tds(changed):                      # NEGATIVE
    base_heads, base_tds = _per_type(_est())
    heads, tds = _per_type(_est({changed: 25.0}))
    assert heads[changed] != base_heads[changed] and tds[changed] != base_tds[changed]
    for h in HEADS:
        if h != changed:
            assert heads[h] == base_heads[h]                 # byte-equal, not approximately
    for t in adv.TDS_TYPES:
        if t != changed:
            assert tds[t] == base_tds[t]


def test_a_types_tds_is_its_rate_times_the_scaled_figure():
    est = _est({"rent": 50.0})
    f = est.day_factor()
    assert est.head_full_year("rent", f) == pytest.approx(60_000 * 1.5)
    assert est._tds_base("rent", f) * est.tds_rate_pct["rent"] / 100 == pytest.approx(0.05 * 90_000)


def test_the_one_off_and_change_boxes_apply_after_the_percent():
    est = _est({"salary": 10.0})
    assert est.head_full_year("salary", est.day_factor()) == pytest.approx(1_000_000 * 1.1 - 40_000 - 1_500)


def test_dividend_tds_is_not_moved_by_any_head_percent():                                  # NEGATIVE
    a, b = _est(), _est({h: 80.0 for h in HEADS})
    assert _per_type(a)[1]["dividend"] == _per_type(b)[1]["dividend"]


def test_the_full_year_tds_still_replaces_the_tds_to_date(rules):                           # NEGATIVE
    est = _est({"salary": 20.0, "rent": -10.0})
    f = est.day_factor()
    want = est.tds_full_year(f)
    est.tds.actual_to_date = 9_000_000.0
    assert est.tds_full_year(f) == pytest.approx(want)
    assert adv.build_estimate(est, rules).tds_full_year == pytest.approx(want)


def test_no_percent_touches_capital_gains_or_other_sources(rules):                         # NEGATIVE
    a, b = _est(), _est({h: 150.0 for h in HEADS})
    assert [(i.amount, i.gain_type) for i in b.capital_gains] == [(i.amount, i.gain_type) for i in a.capital_gains]
    assert b.other_sources_other == a.other_sources_other == 7000.0
    ea, eb = adv.build_estimate(a, rules), adv.build_estimate(b, rules)
    assert ea.input_data.capital_gains == eb.input_data.capital_gains


def test_run_rate_ignores_every_percent(rules):                                              # NEGATIVE
    a = _est()
    b = _est({h: 150.0 for h in HEADS})
    a.method = b.method = adv.METHOD_RUN_RATE
    ea, eb = adv.build_estimate(a, rules), adv.build_estimate(b, rules)
    assert (ea.new_regime.tax_liability, ea.tds_full_year) == (eb.new_regime.tax_liability, eb.tds_full_year)


# --- saved files ---------------------------------------------------------------------

def _save_load(tmp_path, est):
    adv.save_estimate("N", est, data_root=tmp_path)
    return adv.load_estimate("N", data_root=tmp_path), json.loads(
        (tmp_path / "advance_tax" / "N.json").read_text(encoding="utf-8"))


def test_a_new_save_writes_the_per_head_map_and_loads_it_back(tmp_path):
    est = _est({"salary": 5.0, "rent": -20.0})
    back, raw = _save_load(tmp_path, est)
    assert raw["last_year"]["growth_pct_by_head"] == {"salary": 5.0, "remuneration": 0.0, "rent": -20.0, "interest": 0.0}
    assert "growth_pct" not in raw["last_year"]
    assert [back.growth_for(h) for h in HEADS] == [5.0, 0.0, -20.0, 0.0]


def _itr28_file(tmp_path, last_year_block):
    d = {"v": 2, "entity_name": "SYN-IND", "fy": "2024-25", "regime": "new", "status": "Individual",
         "dob": None, "residency": None, "as_of": "2024-09-15",
         "salary": {"actual_to_date": 600000, "one_off": 40000, "change": -1500},
         "remuneration": {"actual_to_date": 120000, "one_off": 0, "change": 5000},
         "rent": {"actual_to_date": 90000, "one_off": 0, "change": 0},
         "interest": {"actual_to_date": 30000, "one_off": 2000, "change": 0},
         "tds": {"actual_to_date": 45000, "one_off": 1000, "change": 300},
         "other_sources_other": 7000.0, "capital_gains": [], "deductions_via": 100000.0}
    if last_year_block is not None:
        d["last_year"] = last_year_block
    (tmp_path / "advance_tax").mkdir(exist_ok=True)
    (tmp_path / "advance_tax" / "OLD.json").write_text(json.dumps(d), encoding="utf-8")
    return adv.load_estimate("OLD", data_root=tmp_path)


def test_a_file_saved_with_the_single_percent_loads_it_on_every_head(tmp_path):              # NEGATIVE
    old = _itr28_file(tmp_path, {"method": "last_year", "growth_pct": 12.5,
                                 "heads": {"salary": 1_000_000.0, "rent": 60_000.0},
                                 "tds": {"tcs": 0.0, "unassigned": 0.0}, "tds_rate_pct": {"salary": 10.0}})
    assert [old.growth_for(h) for h in HEADS] == [12.5] * 4
    assert old.head_full_year("rent", old.day_factor()) == pytest.approx(60_000 * 1.125 - 0 + 0)


def test_a_file_with_no_growth_at_all_loads_as_zero(tmp_path):                               # NEGATIVE
    for block in (None, {"method": "last_year", "heads": {"salary": 1.0}}):
        est = _itr28_file(tmp_path, block)
        assert [est.growth_for(h) for h in HEADS] == [0.0] * 4


def test_the_per_head_map_wins_over_a_leftover_single_percent(tmp_path):                      # NEGATIVE
    est = _itr28_file(tmp_path, {"method": "last_year", "growth_pct": 50.0,
                                 "growth_pct_by_head": {"salary": 1.0}})
    assert [est.growth_for(h) for h in HEADS] == [1.0, 0.0, 0.0, 0.0]


# --- the screen ----------------------------------------------------------------------

def test_apply_to_all_sets_every_types_box():
    assert ui_mod._apply_growth_to_all(15) == (15.0, 15.0, 15.0, 15.0)
    assert ui_mod._apply_growth_to_all(None) == (0.0,) * 4


def _values(**over):
    d = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    d.update(entity_name="SYN-IND", fy="2024-25", as_of="2024-09-15", method="last_year")
    d.update(over)
    return tuple(d[f] for f in ui_mod._FORM_FIELDS)


def test_the_form_carries_each_types_percent_both_ways():
    est = _est({"salary": 5.0, "interest": 30.0})
    again, errors = ui_mod._form_to_input(*ui_mod._input_to_form(est))
    assert errors == [] and [again.growth_for(h) for h in HEADS] == [5.0, 0.0, 0.0, 30.0]


def test_the_all_heads_box_alone_changes_no_head():                                          # NEGATIVE
    est, errors = ui_mod._form_to_input(*_values(growth_pct=40.0))
    assert errors == [] and [est.growth_for(h) for h in HEADS] == [0.0] * 4


def test_the_all_heads_box_shows_a_common_percent_and_zero_when_they_differ():
    f = ui_mod._FORM_FIELDS
    same = dict(zip(f, ui_mod._input_to_form(_est({h: 9.0 for h in HEADS}))))
    diff = dict(zip(f, ui_mod._input_to_form(_est({"salary": 9.0}))))
    assert same["growth_pct"] == 9.0 and diff["growth_pct"] == 0.0


@pytest.mark.parametrize("field", ["growth_salary", "growth_remuneration", "growth_rent", "growth_interest"])
@pytest.mark.parametrize("pct", [-100.5, 200.5])
def test_a_types_percent_outside_the_range_is_refused(field, pct):                           # NEGATIVE
    est, errors = ui_mod._form_to_input(*_values(**{field: pct}))
    assert est is None and any("between -100" in e for e in errors)


def test_a_blank_form_has_zero_percent_on_every_type():
    blank = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    assert all(blank[f"growth_{h}"] == 0.0 for h in HEADS) and len(ui_mod._blank_form()) == len(ui_mod._FORM_FIELDS)


def test_the_result_names_each_percent_when_they_differ():
    assert _est({h: 10.0 for h in HEADS}).growth_summary() == "10%"
    s = _est({"salary": 10.0}).growth_summary()
    assert "salary 10%" in s and "rent 0%" in s

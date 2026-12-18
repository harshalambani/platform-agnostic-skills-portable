"""
ITR-28: the Advance Tax estimate can start from last year's income.

Synthetic data only: made-up PANs, names and amounts. The returns are built in the
test, the book is the synthetic syn_ind fixture. Nothing under Data\\ is read.

Negatives (each is written to fail on the code before ITR-28):
  - the run-rate method is unchanged, to the last digit (pinned numbers taken from the
    code before ITR-28),
  - a return for another PAN or another year is refused and nothing is filled,
  - a head missing from the return stays 0 and is flagged, never filled from elsewhere,
  - the book is read only when no return is given, and a bad return does not fall to it,
  - capital gains and other sources are never filled from last year,
  - the full-year TDS replaces the TDS to date (no double count),
  - an old saved estimate loads as run-rate with the same figures,
  - nothing is written to the return, the book or the Data folder.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import shutil
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = ROOT / "src" / "agents" / "skill_itr_workbook" / "scripts"
SRC = ROOT / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"

import advance_tax as adv  # noqa: E402
import advance_tax_last_year as ly_mod  # noqa: E402
import filed_return as fret  # noqa: E402
import rules as rules_engine  # noqa: E402
from agents.skill_ais_reconcile import reconcile_return as RR  # noqa: E402
from ui.tabs import advance_tax as ui_mod  # noqa: E402

PAN = "AAAPA1111A"
OTHER_PAN = "BBBPB2222B"
FY = "2025-26"          # the estimate's year; last year is 2024-25, assessment year "2025"
PRIOR = "2024-25"
H = adv.ProjectedHead


# ---------------------------------------------------------------------------
# A synthetic ITR-3 return
# ---------------------------------------------------------------------------

def _itr3(*, pan=PAN, ay="2025", salary=1_200_000, hp=60_000, business=300_000, os_block=None,
          tds1=None, tds2=None, tcs=0, tds3=0, with_business=True, form="ITR3"):
    ti = {"Salaries": salary, "IncomeFromHP": hp, "GrossTotalIncome": 1_580_000, "TotalIncome": 1_500_000,
          "IncFromOS": {"TotIncFromOS": 25_000}, "CapGain": {"TotalCapGains": 17_000},
          "DeductionsUnderScheduleVIA": 80_000}
    if with_business:
        ti["ProfBusGain"] = {"TotProfBusGain": business}
    itr = {
        "Form_" + form: {"AssessmentYear": ay},
        "PartA_GEN1": {"PersonalInfo": {"PAN": pan}},
        "PartB-TI": ti,
        "ScheduleOS": {"IncOthThanOwnRaceHorse": os_block if os_block is not None else {
            "IntrstFrmSavingBank": 4_000, "IntrstFrmTermDeposit": 16_000, "IntrstFrmIncmTaxRefund": 900,
            "IntrstFrmOthers": 1_000, "DividendGross": 5_000}},
        "ScheduleS": {"TotalGrossSalary": 1_300_000, "TotIncUnderHeadSalaries": salary},
        "ScheduleTDS1": {"TDSonSalary": tds1 if tds1 is not None else [{
            "EmployerOrDeductorOrCollectDetl": {"TAN": "TANSYN001A", "EmployerOrDeductorOrCollecterName": "SYN CO"},
            "IncChrgSal": salary, "TotalTDSSal": 120_000}], "TotalTDSonSalaries": 120_000},
        "ScheduleTDS2": {"TDSOthThanSalaryDtls": tds2 if tds2 is not None else [
            _tds2("TANSYN002B", 2_000, "194A"), _tds2("TANSYN003C", 500, "194"),
            _tds2("TANSYN004D", 30_000, "194T"), _tds2("TANSYN005E", 6_000, "194I"),
            _tds2("TANSYN006F", 700, "194DA")], "TotalTDSonOthThanSals": 39_200},
        "ScheduleTDS3": {"TotalTDS3OnOthThanSal": tds3},
        "ScheduleTCS": {"TCS": [], "TotalSchTCS": tcs},
    }
    return {"ITR": {form: itr}}


def _tds2(tan, claimed, section):
    return {"TANOfDeductor": tan, "TDSSection": section, "HeadOfIncome": "OS", "TDSCreditName": "S",
            "GrossAmount": 1, "BroughtFwdTDSAmt": 0, "AmtCarriedFwd": 0,
            "TaxDeductCreditDtls": {"TaxDeductedOwnHands": claimed, "TaxClaimedOwnHands": claimed}}


def _write(tmp_path, payload, name="ret.json"):
    p = tmp_path / name
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


def _parse(tmp_path, payload):
    return fret.parse_filed_return(_write(tmp_path, payload), "SYN-IND")


# ---------------------------------------------------------------------------
# 1. the return reader
# ---------------------------------------------------------------------------

def test_the_return_reader_gives_the_business_income_total(tmp_path):
    fr = _parse(tmp_path, _itr3(business=300_000))
    assert fr.business_income == 300_000


def test_a_return_without_the_business_figure_gives_not_extracted(tmp_path):                 # NEGATIVE
    fr = _parse(tmp_path, _itr3(with_business=False))
    assert fr.business_income == fret.NOT_EXTRACTED
    fr2 = _parse(tmp_path, _itr3(with_business=False, form="ITR2"))     # ITR-2 has no such figure
    assert fr2.business_income == fret.NOT_EXTRACTED


def test_ais_reconcile_sees_the_same_return_with_or_without_the_new_field(tmp_path):          # NEGATIVE
    """The new field is outside `heads` and `not_extracted_fields`, so nothing AIS Reconcile
    reads changes: every other field, the heads it derives and the guard result are equal."""
    a = _parse(tmp_path, _itr3(with_business=True))
    b = _parse(tmp_path, _itr3(with_business=False))
    da, db = dataclasses.asdict(a), dataclasses.asdict(b)
    for d in (da, db):
        d.pop("business_income")
        d.pop("source_path")
    assert da == db
    assert "business_income" not in a.heads and "business_income" not in "".join(a.not_extracted_fields)
    ne_a, ne_b, info_a, info_b = [], [], [], []
    assert RR._return_heads(a, ne_a, info_a) == RR._return_heads(b, ne_b, info_b)
    assert (ne_a, info_a) == (ne_b, info_b)
    assert RR.check_return_guard(a, PAN, PRIOR) == RR.check_return_guard(b, PAN, PRIOR) is None


# ---------------------------------------------------------------------------
# 2. the head and TDS mapping
# ---------------------------------------------------------------------------

def test_heads_are_read_from_the_return(tmp_path):
    ly = ly_mod.from_return(_parse(tmp_path, _itr3()))
    assert ly.source == "return"
    assert ly.heads["salary"] == 1_200_000            # net chargeable, not the gross 1,300,000
    assert ly.heads["remuneration"] == 300_000
    assert ly.heads["rent"] == 60_000
    assert ly.heads["interest"] == 4_000 + 16_000 + 1_000     # refund interest (900) left out


def test_tds_is_split_by_type_and_turned_into_rates(tmp_path):
    ly = ly_mod.from_return(_parse(tmp_path, _itr3(tcs=250, tds3=400)))
    assert ly.tds["salary"] == 120_000 and ly.tds["interest"] == 2_000 and ly.tds["dividend"] == 500
    assert ly.tds["remuneration"] == 30_000 and ly.tds["rent"] == 6_000 and ly.tds["tcs"] == 250
    assert ly.tds["unassigned"] == 700 + 400                  # s.194DA row and the third TDS schedule
    assert any("194DA" in f for f in ly.flags) and any("third TDS schedule" in f for f in ly.flags)
    rates, tds, _flags = ly_mod.rates_from(ly)
    assert rates["salary"] == pytest.approx(10.0)             # 120,000 / 1,200,000
    assert rates["remuneration"] == pytest.approx(10.0)       # 30,000 / 300,000
    assert rates["rent"] == pytest.approx(10.0)               # 6,000 / 60,000
    assert rates["interest"] == pytest.approx(2_000 / 21_000 * 100, abs=1e-3)
    assert rates["dividend"] == pytest.approx(10.0)           # 500 / 5,000


def test_a_type_with_income_and_no_tds_gets_a_zero_rate(tmp_path):
    ly = ly_mod.from_return(_parse(tmp_path, _itr3(tds2=[])))
    rates, _tds, _flags = ly_mod.rates_from(ly)
    assert rates["rent"] == 0.0 and rates["interest"] == 0.0 and rates["remuneration"] == 0.0


def test_tds_with_no_income_to_take_a_rate_from_counts_as_unassigned(tmp_path):              # NEGATIVE
    ly = ly_mod.from_return(_parse(tmp_path, _itr3(with_business=False)))   # 30,000 of s.194T, no business figure
    rates, tds, flags = ly_mod.rates_from(ly)
    assert rates["remuneration"] == 0.0 and tds["remuneration"] == 0.0
    assert tds["unassigned"] == 700 + 30_000
    assert any("s.194T" in f and "unassigned" in f for f in flags)


def test_a_head_missing_from_the_return_stays_zero_and_is_flagged(tmp_path):                  # NEGATIVE
    fr = _parse(tmp_path, _itr3(with_business=False))
    ly = ly_mod.from_return(fr)
    assert ly.heads["remuneration"] is None
    est = adv.EstimateInput(entity_name="SYN", fy=FY, regime="new", as_of=date(2025, 9, 15))
    flags = ly_mod.apply(est, ly)
    assert est.remuneration.last_year == 0.0 and est.ly_source["remuneration"] == "none"
    assert est.ly_source["salary"] == "return"
    assert any("Remuneration" in f and "no figure" in f for f in flags)
    # not guessed from the gross total income or anything else
    assert est.remuneration.full_year(1.0) == 0.0 and est.head_full_year("remuneration", 1.0) == 0.0


def test_capital_gains_and_other_sources_are_never_filled_from_last_year(tmp_path):          # NEGATIVE
    est = adv.EstimateInput(entity_name="SYN", fy=FY, regime="new", as_of=date(2025, 9, 15),
                            other_sources_other=777.0)
    ly_mod.apply(est, ly_mod.from_return(_parse(tmp_path, _itr3())))     # the return carries 17,000 of gains
    assert est.capital_gains == [] and est.other_sources_other == 777.0
    assert est.tds.actual_to_date == 0.0 and est.salary.actual_to_date == 0.0


# ---------------------------------------------------------------------------
# 3. the arithmetic
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def rules():
    return rules_engine.load_rules(RULES_DIR, "2024-25")


def _pinned_input(**kw):
    base = dict(
        entity_name="SYN", fy="2024-25", regime="new", as_of=date(2024, 9, 15),
        salary=H(600000, 40000, -1500), remuneration=H(120000, 0, 5000), rent=H(90000, 0, 0),
        interest=H(30000, 2000, 0), tds=H(45000, 1000, 300), other_sources_other=7000.0,
        capital_gains=[adv.CapitalGainItem(150000, "LTCG_112A", date(2024, 7, 2))],
        deductions_via=100000.0, advance_tax_paid=[(date(2024, 6, 14), 20000.0)])
    base.update(kw)
    return adv.EstimateInput(**base)


def test_run_rate_gives_exactly_the_figures_from_before_ITR_28(rules):                          # NEGATIVE
    """The numbers below were produced by the code before ITR-28 (commit 846f03c)."""
    e = adv.build_estimate(_pinned_input(), rules)
    assert (e.new_regime.tax_liability, e.old_regime.tax_liability, e.tds_full_year,
            e.new_regime.tax_due, e.old_regime.tax_due, e.new_regime.normal_income,
            e.full_year("salary"), e.full_year("interest")) == (
        238160.0, 334360.0, 96895.2380952381, 141264.7619047619, 237464.7619047619,
        1786250.0, 1255166.6666666667, 62833.333333333336)


def test_run_rate_ignores_every_last_year_field(rules):                                          # NEGATIVE
    plain = adv.build_estimate(_pinned_input(), rules)
    noisy_in = _pinned_input(growth_pct_by_head={h: 150.0 for h in adv.LAST_YEAR_HEADS}, ly_tds={"tcs": 9e6, "unassigned": 9e6},
                             tds_rate_pct={"salary": 90.0, "dividend": 90.0})
    for h in adv.LAST_YEAR_HEADS:
        getattr(noisy_in, h).last_year = 5e7
    noisy = adv.build_estimate(noisy_in, rules)
    assert noisy_in.method == adv.METHOD_RUN_RATE
    assert (noisy.new_regime.tax_liability, noisy.old_regime.tax_liability, noisy.tds_full_year,
            noisy.new_regime.tax_due) == (plain.new_regime.tax_liability, plain.old_regime.tax_liability,
                                         plain.tds_full_year, plain.new_regime.tax_due)


def _ly_input(**kw):
    if "growth_pct" in kw:      # one % for every head, as the screen's single box did before ITR-29
        g = kw.pop("growth_pct")
        kw["growth_pct_by_head"] = {h: g for h in adv.LAST_YEAR_HEADS}
    est = _pinned_input(method=adv.METHOD_LAST_YEAR, fy="2024-25", **kw)
    est.salary.last_year, est.remuneration.last_year = 1_000_000.0, 200_000.0
    est.rent.last_year, est.interest.last_year = 60_000.0, 40_000.0
    est.tds_rate_pct = {"salary": 10.0, "remuneration": 10.0, "rent": 5.0, "interest": 10.0, "dividend": 10.0}
    est.ly_tds = {"tcs": 300.0, "unassigned": 700.0}
    return est


def test_last_year_full_year_is_last_year_scaled_then_one_off_and_change():
    est = _ly_input(growth_pct=10.0)
    f = est.day_factor()
    assert est.head_full_year("salary", f) == pytest.approx(1_000_000 * 1.1 - 40_000 + (-1_500))
    assert est.head_full_year("remuneration", f) == pytest.approx(200_000 * 1.1 - 0 + 5_000)
    assert est.head_full_year("rent", f) == pytest.approx(60_000 * 1.1)
    assert est.head_full_year("interest", f) == pytest.approx(40_000 * 1.1 - 2_000)


def test_the_full_year_tds_replaces_the_tds_to_date_and_is_not_added(rules):                    # NEGATIVE
    est = _ly_input(growth_pct=0.0)
    f = est.day_factor()
    expect = (0.10 * (1_000_000 - 40_000 - 1_500) + 0.10 * (200_000 + 5_000) + 0.05 * 60_000
              + 0.10 * (40_000 - 2_000) + 0.10 * 7_000 + 300 + 700) - 1_000 + 300
    assert est.tds_full_year(f) == pytest.approx(expect)
    est.tds.actual_to_date = 5_000_000.0          # a huge TDS to date changes nothing
    assert est.tds_full_year(f) == pytest.approx(expect)
    assert adv.build_estimate(est, rules).tds_full_year == pytest.approx(expect)


def test_tds_follows_the_growth_through_the_rates(rules):
    a, b = _ly_input(growth_pct=0.0), _ly_input(growth_pct=50.0)
    for e in (a, b):
        e.tds.one_off = e.tds.change = 0.0
    fa, fb = a.tds_full_year(a.day_factor()), b.tds_full_year(b.day_factor())
    assert fb > fa
    only_rates_a = fa - 1_000
    only_rates_b = fb - 1_000          # tcs and unassigned (1,000) do not scale
    assert only_rates_b > only_rates_a


def test_an_override_of_a_head_carries_its_tds_with_it():
    est = _ly_input()
    f = est.day_factor()
    before = est.tds_full_year(f)
    est.salary.last_year += 100_000.0              # the user edits the salary box
    assert est.tds_full_year(f) == pytest.approx(before + 0.10 * 100_000)


def test_growth_scales_the_tax_but_the_boxes_still_apply_after(rules):
    low = adv.build_estimate(_ly_input(growth_pct=-100.0), rules)
    base = adv.build_estimate(_ly_input(growth_pct=0.0), rules)
    high = adv.build_estimate(_ly_input(growth_pct=200.0), rules)
    assert low.new_regime.tax_liability <= base.new_regime.tax_liability <= high.new_regime.tax_liability
    assert low.full_year("salary") == pytest.approx(0.0 - 40_000 - 1_500)


# ---------------------------------------------------------------------------
# 4. saved estimates
# ---------------------------------------------------------------------------

def test_an_old_saved_estimate_loads_as_run_rate_with_the_same_figures(tmp_path, rules):         # NEGATIVE
    old = {"v": 2, "entity_name": "SYN", "fy": "2024-25", "regime": "new", "status": "Individual",
           "dob": None, "residency": None, "as_of": "2024-09-15",
           "salary": {"actual_to_date": 600000, "one_off": 40000, "change": -1500},
           "remuneration": {"actual_to_date": 120000, "one_off": 0, "change": 5000},
           "rent": {"actual_to_date": 90000, "one_off": 0, "change": 0},
           "interest": {"actual_to_date": 30000, "one_off": 2000, "change": 0},
           "tds": {"actual_to_date": 45000, "one_off": 1000, "change": 300},
           "other_sources_other": 7000.0, "capital_gains": [], "deductions_via": 100000.0}
    d = tmp_path / "advance_tax"
    d.mkdir()
    f = d / "OLD.json"
    f.write_text(json.dumps(old, indent=2), encoding="utf-8")
    before = f.read_bytes()
    est = adv.load_estimate("OLD", data_root=tmp_path)
    assert est.method == adv.METHOD_RUN_RATE and est.growth_for("salary") == 0.0 and est.tds_rate_pct == {}
    ref = _pinned_input(capital_gains=[], advance_tax_paid=[])
    a, b = adv.build_estimate(est, rules), adv.build_estimate(ref, rules)
    assert a.new_regime.tax_liability == b.new_regime.tax_liability and a.tds_full_year == b.tds_full_year
    assert f.read_bytes() == before


def test_a_last_year_estimate_saves_and_loads_back(tmp_path, rules):
    est = _ly_input(growth_pct=12.5)
    est.ly_source = {"salary": "return", "remuneration": "none"}
    adv.save_estimate("LY", est, data_root=tmp_path)
    raw = json.loads((tmp_path / "advance_tax" / "LY.json").read_text(encoding="utf-8"))
    assert raw["v"] == 2 and raw["salary"] == {"actual_to_date": 600000, "one_off": 40000, "change": -1500}
    back = adv.load_estimate("LY", data_root=tmp_path)
    assert back.method == adv.METHOD_LAST_YEAR and back.growth_for("rent") == 12.5
    assert back.salary.last_year == 1_000_000.0 and back.tds_rate_pct["rent"] == 5.0
    assert back.ly_source == est.ly_source and back.ly_tds == est.ly_tds
    assert adv.build_estimate(back, rules).tds_full_year == adv.build_estimate(est, rules).tds_full_year


# ---------------------------------------------------------------------------
# 5. the screen: reading last year
# ---------------------------------------------------------------------------

def _entities_yaml(data_root: Path, pan=PAN):
    d = data_root / "itr"
    d.mkdir(parents=True, exist_ok=True)
    (d / "entities.yaml").write_text(
        f'SYN-IND:\n  name: "Synthetic Individual"\n  pan: "{pan}"\n  status: "Individual"\n'
        '  residency: "Resident"\n', encoding="utf-8")


@pytest.fixture()
def screen(tmp_path, monkeypatch):
    data_root = tmp_path / "Data"
    _entities_yaml(data_root)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod, "_find_in_upload_folder", lambda raw: Path(raw))
    # ITR-30: no Accounts root is set, so only an upload or the book can be the source
    monkeypatch.setattr(ui_mod._config_mod, "PORTABLE_CONFIG_PATH", tmp_path / "no_config.yaml")
    calls = {"book": []}
    from ui.tabs import _entity_book
    monkeypatch.setattr(_entity_book, "resolve_for_ui",
                        lambda key, fy=None: calls["book"].append((key, fy)) or str(FIXTURES / "syn_ind.gnucash"))
    return data_root, calls


def _fetch(ret=None, entity="SYN-IND", fy=FY):
    return ui_mod._handle_fetch_last_year(ret, entity, fy, "new")


def _untouched(out) -> bool:
    return all(isinstance(v, dict) and v.get("__type__") == "update" for v in out[:-1])


def test_a_return_for_another_pan_is_refused_and_nothing_is_filled(screen, tmp_path):            # NEGATIVE
    _data, calls = screen
    out = _fetch(str(_write(tmp_path, _itr3(pan=OTHER_PAN))))
    assert _untouched(out) and "different PAN" in out[-1] and "Nothing was filled" in out[-1]
    assert calls["book"] == []


def test_a_return_for_another_year_is_refused_and_nothing_is_filled(screen, tmp_path):           # NEGATIVE
    _data, calls = screen
    out = _fetch(str(_write(tmp_path, _itr3(ay="2026"))))        # this year's return, not last year's
    assert _untouched(out) and "assessment year" in out[-1]
    assert calls["book"] == []


def test_the_right_return_fills_the_boxes_and_says_where_each_came_from(screen, tmp_path):
    out = _fetch(str(_write(tmp_path, _itr3(with_business=False, tcs=250))))
    values = dict(zip(ui_mod._LY_FIELDS, out[:-1]))
    assert values["method"] == "last_year"
    assert values["salary_ly"] == 1_200_000 and values["rent_ly"] == 60_000 and values["interest_ly"] == 21_000
    assert values["remuneration_ly"] == 0.0 and values["ly_tcs"] == 250
    assert values["rate_salary"] == pytest.approx(10.0)
    assert "remuneration: none" in values["ly_sources"] and "salary: return" in values["ly_sources"]
    assert "your upload" in out[-1] and "no figure" in out[-1] and "Remuneration" in out[-1]


def test_the_book_is_not_read_when_a_return_is_given(screen, tmp_path):                           # NEGATIVE
    _data, calls = screen
    _fetch(str(_write(tmp_path, _itr3())))
    assert calls["book"] == []


def test_a_bad_return_does_not_fall_back_to_the_book(screen, tmp_path):                            # NEGATIVE
    _data, calls = screen
    bad = _write(tmp_path, {"ITR": {"ITR4": {}}}, "bad.json")
    out = _fetch(str(bad))
    assert _untouched(out) and "could not be read" in out[-1]
    assert calls["book"] == []


def test_with_no_return_the_registered_book_of_last_year_is_read(screen, tmp_path):
    data_root, calls = screen
    mdir = data_root / "itr" / "mappings"
    mdir.mkdir(parents=True)
    shutil.copy(FIXTURES / "syn_ind.mapping.yaml", mdir / "SYN-IND.mapping.yaml")
    out = _fetch(None, fy="2025-26")
    assert calls["book"] == [("SYN-IND", "2024-25")]
    values = dict(zip(ui_mod._LY_FIELDS, out[:-1]))
    assert values["method"] == "last_year" and values["salary_ly"] > 0
    assert "registered book" in out[-1]


def test_with_no_return_and_no_registered_book_nothing_is_filled(screen, monkeypatch):             # NEGATIVE
    from ui.tabs import _entity_book
    monkeypatch.setattr(_entity_book, "resolve_for_ui", lambda key, fy=None: "")
    out = _fetch(None)
    assert _untouched(out) and "filed return" in out[-1] and "no book is registered" in out[-1]


def test_reading_last_year_writes_nothing(screen, tmp_path):                                       # NEGATIVE
    data_root, _calls = screen
    ret = _write(tmp_path, _itr3())
    book = FIXTURES / "syn_ind.gnucash"
    snap = lambda root: {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}
    before_data, before_ret, before_book = snap(data_root), ret.read_bytes(), book.read_bytes()
    _fetch(str(ret))
    assert snap(data_root) == before_data and ret.read_bytes() == before_ret and book.read_bytes() == before_book


# ---------------------------------------------------------------------------
# 6. the screen: the form, compute and the workbook
# ---------------------------------------------------------------------------

def _values(**over):
    d = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    d.update(entity_name="SYN-IND", fy="2024-25", as_of="2024-09-15")
    d.update(over)
    return tuple(d[f] for f in ui_mod._FORM_FIELDS)


def test_the_form_round_trips_the_last_year_fields():
    est = _ly_input(growth_pct=7.0)
    est.ly_source = {"salary": "return"}
    est.entity_name = "SYN-IND"
    again, errors = ui_mod._form_to_input(*ui_mod._input_to_form(est))
    assert errors == [] and again.method == "last_year" and again.growth_for("interest") == 7.0
    assert again.salary.last_year == 1_000_000.0 and again.tds_rate_pct == est.tds_rate_pct
    assert again.ly_tds == est.ly_tds and again.ly_source == {"salary": "return"}


def test_a_blank_form_is_run_rate_with_nothing_filled():                                           # NEGATIVE
    blank = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    assert blank["method"] == "run_rate" and blank["growth_pct"] == 0.0
    est, errors = ui_mod._form_to_input(*_values())
    assert errors == [] and est.method == "run_rate"


@pytest.mark.parametrize("growth", [-100.5, 200.5, 1e6])
def test_a_growth_outside_the_range_is_refused(growth):                                            # NEGATIVE
    est, errors = ui_mod._form_to_input(*_values(growth_pct=growth))
    assert est is None and any("between -100" in e for e in errors)


def test_a_negative_rate_is_refused():                                                             # NEGATIVE
    est, errors = ui_mod._form_to_input(*_values(rate_salary=-1.0))
    assert est is None and any("rate" in e for e in errors)


def test_compute_in_last_year_mode_says_so_and_uses_the_replacing_tds(tmp_path, monkeypatch):
    data_root = tmp_path / "Data"
    out = data_root / "outputs"
    out.mkdir(parents=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: out)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: out / "_staging")
    est = _ly_input(growth_pct=0.0)
    est.tds.one_off = est.tds.change = 0.0
    form = list(ui_mod._input_to_form(est))
    form[ui_mod._FORM_FIELDS.index("entity_name")] = "SYN-IND"
    form[ui_mod._FORM_FIELDS.index("tds_actual")] = 5_000_000.0          # must not be added
    msg, _dl, path = ui_mod._handle_compute(*form)
    expected = _ly_input(growth_pct=0.0)
    expected.tds.one_off = expected.tds.change = 0.0
    want = expected.tds_full_year(expected.day_factor())
    assert "last year's full year" in msg and f"{want:,.2f}" in msg and "5,000,000" not in msg
    import openpyxl
    cells = [str(c.value) for ws in openpyxl.load_workbook(path) for row in ws.iter_rows() for c in row if c.value is not None]
    assert any("Method: last year" in c for c in cells)


def test_compute_in_run_rate_mode_does_not_mention_the_method(tmp_path, monkeypatch):               # NEGATIVE
    data_root = tmp_path / "Data"
    out = data_root / "outputs"
    out.mkdir(parents=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: out)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: out / "_staging")
    msg, _dl, path = ui_mod._handle_compute(*_values(salary_actual=600000.0, tds_actual=45000.0))
    assert "last year" not in msg.lower()
    import openpyxl
    cells = [str(c.value) for ws in openpyxl.load_workbook(path) for row in ws.iter_rows() for c in row if c.value is not None]
    assert not any("Method: last year" in c for c in cells)


def test_prefill_from_book_leaves_the_last_year_fields_alone():
    out = ui_mod._handle_prefill_from_book("", "new", "Individual", "SYN-IND")
    assert len(out) == len(ui_mod._FORM_FIELDS) + 1
    # the early-exit path returns an update per field; the success path keeps the same tail
    src = Path(ui_mod.__file__).read_text(encoding="utf-8")
    assert "*_LY_NO_CHANGE, msg)" in src

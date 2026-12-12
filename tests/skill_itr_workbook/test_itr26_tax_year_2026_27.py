"""
ITR-26: tax rules for tax year 2026-27 (the first year under the Income-tax
Act 2025). bundling/canonical/itr/rules/tax_rules_TY2026-27.yaml holds the
figures; every figure is the same as FY 2025-26. Synthetic inputs only.

The year key is the income year ("2026-27"). The shipped AY2026-27 file covers
FY 2025-26 and must never be returned for "2026-27". Entity per-year settings
stay keyed one year ahead: tax year 2026-27 reads the "2027-28" entry.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"
TY_FILE = RULES_DIR / "tax_rules_TY2026-27.yaml"

import advance_tax as adv  # noqa: E402
import configs  # noqa: E402
import rules as rules_engine  # noqa: E402

TAX_YEAR = "2026-27"
PRIOR_YEAR = "2025-26"


@pytest.fixture(scope="module")
def rules_ty():
    return rules_engine.load_rules(RULES_DIR, TAX_YEAR)


@pytest.fixture(scope="module")
def rules_prior():
    return rules_engine.load_rules(RULES_DIR, PRIOR_YEAR)


# ---------------------------------------------------------------------------
# The file loads, says what it is, and holds the expected figures.
# ---------------------------------------------------------------------------

def test_tax_year_rules_load_with_the_2025_act_and_label(rules_ty):
    assert rules_ty.year_key == "2026-27"
    assert rules_ty.act == "2025"
    assert rules_ty.year_label == "Tax Year 2026-27"


def test_meta_marks_the_file_as_a_draft_awaiting_review():
    meta = yaml.safe_load(TY_FILE.read_text(encoding="utf-8"))["meta"]
    assert meta["fy"] == "2026-27"
    assert meta["act"] == "2025"
    assert meta["version"] == "0.1-draft"
    assert meta["status"] == "pending-review-owner"
    assert meta["role"] == "current-tax-year"


# The one place allowed to read meta.ay: the drop-down's label function.
_META_AY_READER = ("ui/tabs/_generic.py", "_itr_year_option_label")


def _meta_ay_readers(root):
    """Every "file:line" under root/src and root/ui that reads meta.ay, except
    the one allowed reader, matched by file AND enclosing function."""
    import ast
    found = []
    for base in (root / "src", root / "ui"):
        for p in base.rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            hits = [n for n, line in enumerate(text.splitlines(), 1)
                    if "meta" in line and ("get(\"ay\"" in line or "['ay']" in line or '["ay"]' in line)]
            if not hits:
                continue
            rel = p.relative_to(root).as_posix()
            spans = []
            try:
                for node in ast.walk(ast.parse(text)):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        spans.append((node.lineno, node.end_lineno, node.name))
            except SyntaxError:
                pass
            for n in hits:
                # innermost enclosing function
                inside = [s for s in spans if s[0] <= n <= s[1]]
                fn = min(inside, key=lambda s: s[1] - s[0])[2] if inside else ""
                if (rel, fn) != _META_AY_READER:
                    found.append(f"{rel}:{n}")
    return found


def test_no_code_reads_meta_ay_so_the_file_leaves_it_out():
    """The loader and the workbook key on meta.fy. The only code that reads
    meta.ay is the year drop-down's label function (ui/tabs/_generic.py,
    _itr_year_option_label), and only when it is present: a file without it
    (this 2025-Act file) falls back to its year_label. The scan below finds
    any other reader in src/ or ui/."""
    meta = yaml.safe_load(TY_FILE.read_text(encoding="utf-8"))["meta"]
    assert "ay" not in meta
    assert _meta_ay_readers(ROOT) == []


def test_the_scan_still_catches_a_second_reader_of_meta_ay(tmp_path):  # NEGATIVE
    """Synthetic tree: only the named function in the named file is allowed."""
    ui = tmp_path / "ui" / "tabs"
    ui.mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (ui / "_generic.py").write_text(
        "def _itr_year_option_label(meta, fy):\n"
        "    return meta.get(\"ay\")\n"
        "\n"
        "def another_function(meta):\n"
        "    return meta.get(\"ay\")\n", encoding="utf-8")
    (ui / "other.py").write_text("def f(meta):\n    return meta['ay']\n", encoding="utf-8")
    (tmp_path / "src" / "reader.py").write_text("x = meta[\"ay\"]\n", encoding="utf-8")
    assert sorted(_meta_ay_readers(tmp_path)) == [
        "src/reader.py:1", "ui/tabs/_generic.py:5", "ui/tabs/other.py:2"]


def test_every_figure_the_code_reads_matches_the_prior_year(rules_ty, rules_prior):
    assert rules_ty.raw["regimes"] == rules_prior.raw["regimes"]
    for key in ("cess_rate", "rounding", "tds_sections", "schedule_al"):
        assert rules_ty.common[key] == rules_prior.common[key], key
    for block in ("capital_gains", "house_property", "interest_234"):
        assert _numbers(rules_ty.common[block]) == _numbers(rules_prior.common[block]), block


def _numbers(node):
    """The structure with long prose notes dropped (they are reworded, not changed)."""
    if isinstance(node, dict):
        return {k: _numbers(v) for k, v in node.items() if not (isinstance(v, str) and len(v) > 40)}
    if isinstance(node, list):
        return [_numbers(v) for v in node]
    return node


def test_the_figures_in_the_rate_table(rules_ty):
    new, old = rules_ty.regime("new"), rules_ty.regime("old")
    assert [(s["upto"], s["rate"]) for s in new["slabs"]] == [
        (400000, 0.0), (800000, 0.05), (1200000, 0.10), (1600000, 0.15),
        (2000000, 0.20), (2400000, 0.25), (None, 0.30)]
    assert new["rebate_87a"]["max_total_income"] == 1200000
    assert new["rebate_87a"]["max_rebate"] == 60000
    assert new["rebate_87a"]["marginal_relief"] is True
    assert new["rebate_87a"]["excludes_special_rate_income"] is True
    assert new["std_deduction_salary"] == 75000
    assert new["family_pension_deduction"] == 25000
    assert [b["above"] for b in new["surcharge"]["bands"]] == [5000000, 10000000, 20000000]
    assert new["surcharge"]["bands"][-1]["rate"] == 0.25
    assert new["surcharge"]["cap_on_cg_dividend"] == 0.15
    assert old["rebate_87a"]["max_total_income"] == 500000
    assert old["rebate_87a"]["max_rebate"] == 12500
    assert old["rebate_87a"]["marginal_relief"] is False
    assert old["std_deduction_salary"] == 50000
    assert old["surcharge"]["bands"][-1] == {"above": 50000000, "rate": 0.37}
    assert old["slabs_by_age"]["general"][0]["upto"] == 250000
    assert old["slabs_by_age"]["senior"][0]["upto"] == 300000
    assert old["slabs_by_age"]["super_senior"][0]["upto"] == 500000
    assert old["vi_a_caps"]["80C_combined"] == 150000
    cg = rules_ty.common["capital_gains"]
    assert cg["s111a_stcg_equity_stt"]["rate"] == 0.20
    assert cg["s112a_ltcg_equity_stt"]["rate"] == 0.125
    assert cg["s112a_ltcg_equity_stt"]["exemption_limit"] == 125000
    assert cg["s112_ltcg_other"]["rate"] == 0.125 and cg["s112_ltcg_other"]["indexation"] is False
    assert rules_ty.common["cess_rate"] == 0.04
    inst = rules_ty.common["interest_234"]["c_installments"]
    assert [(i["due"], i["pct"]) for i in inst] == [
        ("06-15", 0.15), ("09-15", 0.45), ("12-15", 0.75), ("03-15", 1.00)]


def test_every_figure_group_carries_a_source_tag():
    text = TY_FILE.read_text(encoding="utf-8")
    sources = yaml.safe_load(text)["sources"]
    assert len(sources) >= 10
    for tag in sources:
        assert f"[{tag}]" in text, f"source {tag} is never cited"
    # The Act and Finance Act sections named in the rate table appear in the sources.
    joined = " ".join(sources.values())
    for ref in ("s.202(1)", "s.156(2)", "s.19(1)", "s.3(4)", "s.425", "s.66", "s.263",
                "s.196", "s.197", "s.198", "Chapter VIII", "Part III"):
        assert ref in joined, ref


def test_unverified_blocks_say_so():
    text = TY_FILE.read_text(encoding="utf-8")
    tds = text[text.index("  tds_sections:"):text.index("  schedule_al:")]
    assert "UNVERIFIED" in tds
    al = text[text.index("  schedule_al:"):text.index("sources:", text.index("  schedule_al:"))]
    assert "UNVERIFIED" in al


# ---------------------------------------------------------------------------
# Filing due dates: the two keys the code reads, two recorded for later.
# ---------------------------------------------------------------------------

def test_due_dates_keep_the_two_keys_the_code_reads_and_record_two_more(rules_ty):
    d = rules_ty.common["filing_due_dates"]
    assert d["non_audit"] == "07-31" and d["audit"] == "10-31"
    assert d["non_audit_business"] == "08-31" and d["transfer_pricing"] == "11-30"


def test_the_app_resolves_only_the_audit_and_non_audit_dates(rules_ty):
    import schedules as sch
    assert sch.resolve_due_date(rules_ty, TAX_YEAR, audit_case=False) == date(2027, 7, 31)
    assert sch.resolve_due_date(rules_ty, TAX_YEAR, audit_case=True) == date(2027, 10, 31)


def test_the_new_due_date_keys_are_wired_into_the_resolver(rules_ty):
    """ITR-27 (supersedes the old 'not wired yet' pin): the four classes are the four
    keys of common.filing_due_dates, the resolver reads each of them, and the
    hardcoded fallback still holds only the two original dates."""
    import schedules as sch
    import configs
    assert set(configs.DUE_CLASSES) == set(rules_ty.common["filing_due_dates"])
    for cls, want in (("non_audit", date(2027, 7, 31)), ("non_audit_business", date(2027, 8, 31)),
                      ("audit", date(2027, 10, 31)), ("transfer_pricing", date(2027, 11, 30))):
        assert sch.resolve_due_date(rules_ty, TAX_YEAR, due_class=cls) == want
    assert set(sch._DUE_DATE_FALLBACK) == {"non_audit", "audit"}


# ---------------------------------------------------------------------------
# The year list.
# ---------------------------------------------------------------------------

def test_year_options_include_the_new_year_and_both_earlier_years(monkeypatch, tmp_path):
    from ui.tabs import _generic as gen
    monkeypatch.setattr(gen._config, "data_root_dir", lambda: tmp_path)   # no overlay
    pairs = gen._options_from_itr_ay_years()
    keys = [k for _label, k in pairs]
    assert "2026-27" in keys and "2025-26" in keys and "2024-25" in keys
    assert keys[0] == "2026-27"                       # newest first
    labels = dict((k, label) for label, k in pairs)
    assert labels["2026-27"] == "Tax Year 2026-27"
    # UI-59: the drop-down leads with the income year and names its assessment year
    assert labels["2025-26"].startswith("FY 2025-26") and "(AY 2026-27)" in labels["2025-26"]


def test_year_options_do_not_list_a_year_without_a_rules_file(monkeypatch, tmp_path):
    from ui.tabs import _generic as gen
    monkeypatch.setattr(gen._config, "data_root_dir", lambda: tmp_path)
    keys = [k for _label, k in gen._options_from_itr_ay_years()]
    assert "2027-28" not in keys


# ---------------------------------------------------------------------------
# No stand-in year, and no mix-up with the AY2026-27 file.
# ---------------------------------------------------------------------------

def test_the_year_after_has_no_rules_and_raises():
    with pytest.raises(rules_engine.RulesError):
        rules_engine.load_rules(RULES_DIR, "2027-28")


def test_loading_2026_27_never_returns_the_ay_2026_27_file(rules_ty, rules_prior):
    assert rules_ty.act != rules_prior.act
    assert "AY 2026-27" not in rules_ty.year_label
    assert rules_prior.act == "1961" and "AY 2026-27" in rules_prior.year_label
    assert rules_ty.year_key == "2026-27" and rules_prior.year_key == "2025-26"


def test_the_ay_2026_27_file_still_serves_fy_2025_26_only(tmp_path):
    only_old = tmp_path / "rules"
    only_old.mkdir()
    (only_old / "tax_rules_AY2026-27.yaml").write_text(
        (RULES_DIR / "tax_rules_AY2026-27.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert rules_engine.load_rules(only_old, "2025-26").act == "1961"
    with pytest.raises(rules_engine.RulesError):
        rules_engine.load_rules(only_old, "2026-27")


def test_each_rules_file_serves_exactly_one_income_year():
    seen: dict[str, str] = {}
    for p in sorted(RULES_DIR.glob("tax_rules_*.yaml")):
        fy = yaml.safe_load(p.read_text(encoding="utf-8"))["meta"]["fy"]
        assert fy not in seen, f"{p.name} and {seen[fy]} both serve {fy}"
        seen[fy] = p.name
    assert {"2024-25", "2025-26", "2026-27"} <= set(seen)


# ---------------------------------------------------------------------------
# Entity per-year settings stay keyed one year ahead.
# ---------------------------------------------------------------------------

def _entity(**kw) -> "configs.EntityProfile":
    return configs.EntityProfile(key="SYN-X", name="Synthetic X", pan="AAAAA0000A",
                                 status="Individual", **kw)


def test_a_setting_keyed_2027_28_applies_to_tax_year_2026_27():
    import agent as itr_agent
    ay = itr_agent._fy_to_ay(TAX_YEAR)
    assert ay == "2027-28"
    entity = _entity(default_regime="new", regime_by_ay={"2027-28": "old"},
                     audit_case_by_ay={"2027-28": True})
    regime, _ = itr_agent._resolve_regime(None, None, entity, ay)
    assert regime == "old"
    assert entity.audit_case_by_ay.get(ay, entity.audit_case) is True


def test_a_setting_keyed_2026_27_is_not_applied_to_tax_year_2026_27():
    """"2026-27" in an entity file means FY 2025-26 (AY 2026-27)."""
    import agent as itr_agent
    ay = itr_agent._fy_to_ay(TAX_YEAR)
    entity = _entity(default_regime="new", regime_by_ay={"2026-27": "old"},
                     audit_case_by_ay={"2026-27": True})
    regime, _ = itr_agent._resolve_regime(None, None, entity, ay)
    assert regime == "new"
    assert entity.audit_case_by_ay.get(ay, entity.audit_case) is False
    # and it still applies to FY 2025-26
    assert itr_agent._fy_to_ay(PRIOR_YEAR) == "2026-27"
    regime_prior, _ = itr_agent._resolve_regime(None, None, entity, itr_agent._fy_to_ay(PRIOR_YEAR))
    assert regime_prior == "old"


# ---------------------------------------------------------------------------
# Advance Tax: the same inputs give the same tax in 2026-27 as in 2025-26.
# ---------------------------------------------------------------------------

def _estimate(fy, rules, *, salary=0.0, gains=(), as_of_offset=None, status="Individual", dob=None):
    start = int(fy[:4])
    as_of = date(start + 1, 3, 31) if as_of_offset is None else date(start, 10, 1)
    inp = adv.EstimateInput(entity_name="Synthetic X", fy=fy, regime="new",
                            status=status, dob=dob, as_of=as_of)
    inp.salary = adv.ProjectedHead(actual_to_date=salary)
    inp.capital_gains = [
        adv.CapitalGainItem(amount=amt, gain_type=kind,
                            sale_date=date(start, 8, 20) if kind != "OTHER" else None)
        for kind, amt in gains
    ]
    return adv.build_estimate(inp, rules)


def _same_tax(a: "adv.AdvanceTaxEstimate", b: "adv.AdvanceTaxEstimate"):
    for regime in ("old_regime", "new_regime"):
        ra, rb = getattr(a, regime), getattr(b, regime)
        assert asdict(ra.tax_block) == asdict(rb.tax_block), regime
        assert asdict(ra.cg_tax) == asdict(rb.cg_tax), regime
        assert ra.normal_income == rb.normal_income, regime
        assert ra.tax_liability == rb.tax_liability, regime
        assert ra.tax_due == rb.tax_due, regime


CASES = {
    "salary only": dict(salary=900000.0),
    "above 12 lakh with marginal relief": dict(salary=1210000.0),
    "high salary": dict(salary=2600000.0),
    "salary and 111A gain": dict(salary=800000.0, gains=[("STCG_111A", 150000.0)]),
    "salary and 112A gain": dict(salary=800000.0, gains=[("LTCG_112A", 300000.0)]),
    "both gains": dict(salary=1100000.0, gains=[("STCG_111A", 80000.0), ("LTCG_112A", 250000.0)]),
    "senior, old regime slabs": dict(salary=700000.0, dob="1960-01-01"),
}


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("when", [None, "mid-year"])
def test_the_same_inputs_give_the_same_tax_in_both_years(name, when, rules_ty, rules_prior):
    kw = CASES[name]
    a = _estimate(TAX_YEAR, rules_ty, as_of_offset=when, **kw)
    b = _estimate(PRIOR_YEAR, rules_prior, as_of_offset=when, **kw)
    _same_tax(a, b)


def test_marginal_relief_applies_just_above_12_lakh_in_the_new_regime(rules_ty):
    est = _estimate(TAX_YEAR, rules_ty, salary=1210000.0)
    block = est.new_regime.tax_block
    # Relief caps the tax at the excess over 12,00,000 (10,000), plus 4% cess.
    assert 0 < block.tax_after_rebate <= 10000.0 + 1
    assert block.tax_liability <= 10000.0 * 1.04 + 1


def test_the_rebate_gives_no_relief_against_special_rate_gain_tax(rules_ty):
    with_gain = _estimate(TAX_YEAR, rules_ty, salary=800000.0, gains=[("STCG_111A", 200000.0)])
    block = with_gain.new_regime.tax_block
    assert block.tax_on_special_rate_income > 0
    assert block.tax_liability >= block.tax_on_special_rate_income   # not rebated away


def test_the_estimate_uses_this_years_rules_not_a_neighbours(rules_ty):
    """A wrong slab in the new file must move the answer: change one and the
    estimate differs, so the comparison above is not vacuous."""
    import copy
    changed = copy.deepcopy(rules_ty)
    changed.raw["regimes"]["new"]["slabs"][1]["rate"] = 0.10
    a = _estimate(TAX_YEAR, rules_ty, salary=2000000.0)
    b = _estimate(TAX_YEAR, changed, salary=2000000.0)
    assert a.new_regime.tax_liability != b.new_regime.tax_liability

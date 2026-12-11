"""UI-59: the ITR Workbook year drop-down leads with the income year.

The option text is derived in code from the rules file's fy and ay
("FY 2025-26 (AY 2026-27)"); the option VALUE stays the income-year key, and
meta.year_label (which the workbook's Rules sheet, Year cell and print title
read) is untouched. Rules dirs here are synthetic, under tmp_path."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

SRC = Path(__file__).resolve().parent.parent / "src"

from agents.registry import discover  # noqa: E402
from agents.skill_itr_workbook.scripts import rules as rules_mod  # noqa: E402
from ui.tabs import _generic  # noqa: E402

LABEL = "Year (tax year / assessment year)"


def _write(d: Path, name: str, meta: dict) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(yaml.safe_dump({"meta": meta}), encoding="utf-8")


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    base, overlay = tmp_path / "base", tmp_path / "data" / "itr" / "rules"
    monkeypatch.setattr(_generic._config, "canonical_itr_rules_dir", lambda: base)
    monkeypatch.setattr(_generic._config, "data_root_dir", lambda: tmp_path / "data")
    return base, overlay


def test_label_is_derived_from_fy_and_ay(dirs):
    base, _ = dirs
    _write(base, "tax_rules_AY2026-27.yaml", {"fy": "2025-26", "ay": "2026-27", "year_label": "AY 2026-27 (FY 2025-26)"})
    assert _generic._options_from_itr_ay_years() == [("FY 2025-26 (AY 2026-27)", "2025-26")]


def test_value_is_still_the_income_year_key_and_order_is_newest_first(dirs):
    base, _ = dirs
    _write(base, "tax_rules_a.yaml", {"fy": "2024-25", "ay": "2025-26", "year_label": "AY 2025-26 (FY 2024-25)"})
    _write(base, "tax_rules_b.yaml", {"fy": "2025-26", "ay": "2026-27", "year_label": "x"})
    _write(base, "tax_rules_TY.yaml", {"fy": "2026-27", "year_label": "Tax Year 2026-27"})
    got = _generic._options_from_itr_ay_years()
    assert [v for _, v in got] == ["2026-27", "2025-26", "2024-25"]
    assert [t for t, _ in got] == ["Tax Year 2026-27", "FY 2025-26 (AY 2026-27)", "FY 2024-25 (AY 2025-26)"]
    # every option names the income year it submits, and none leads with AY
    for text, value in got:
        assert value in text
        assert not text.startswith("AY")


def test_missing_ay_falls_back_to_year_label_then_to_fy(dirs):
    base, _ = dirs
    _write(base, "tax_rules_with_label.yaml", {"fy": "2026-27", "year_label": "Tax Year 2026-27"})
    _write(base, "tax_rules_bare.yaml", {"fy": "2023-24"})
    assert dict((v, t) for t, v in _generic._options_from_itr_ay_years()) == {
        "2026-27": "Tax Year 2026-27", "2023-24": "2023-24"}


def test_an_overlay_file_still_wins_on_a_matching_fy(dirs):  # NEGATIVE
    base, overlay = dirs
    _write(base, "tax_rules_AY2026-27.yaml", {"fy": "2025-26", "ay": "2026-27"})
    _write(overlay, "tax_rules_AY2026-27.yaml", {"fy": "2025-26", "ay": "2099-00"})
    got = _generic._options_from_itr_ay_years()
    assert got == [("FY 2025-26 (AY 2099-00)", "2025-26")]     # overlay's ay, one entry only


def test_the_derived_label_never_reaches_the_workbook(dirs, tmp_path):  # NEGATIVE
    """The workbook gets the rules file's own year_label, never the drop-down's
    derived text: the loader returns year_label untouched, and the workbook
    writers read rules.year_label and nothing from the UI."""
    base, _ = dirs
    _write(base, "tax_rules_SYN.yaml", {"fy": "2031-32", "ay": "2032-33", "year_label": "SYNTHETIC LABEL"})
    assert _generic._options_from_itr_ay_years() == [("FY 2031-32 (AY 2032-33)", "2031-32")]
    assert rules_mod.load_rules(base, "2031-32").year_label == "SYNTHETIC LABEL"
    scripts = SRC / "agents" / "skill_itr_workbook" / "scripts"
    writer = (scripts / "write_workbook.py").read_text(encoding="utf-8")
    assert "rules.year_label" in writer                       # Rules header, Year cell, print title
    for f in list((SRC / "agents" / "skill_itr_workbook").rglob("*.py")):
        text = f.read_text(encoding="utf-8")
        assert "_options_from_itr_ay_years" not in text and "_itr_year_option_label" not in text, f.name


def test_the_year_box_label_says_both_years_and_the_bare_old_label_is_gone():  # NEGATIVE
    skill = {s.name: s for s in discover()}["ITR Workbook"]
    ay = next(i for i in skill.inputs if i.name == "ay")
    assert ay.label == LABEL
    assert ay.label != "Assessment Year"
    assert ay.options_from == "itr_ay_years"                  # where the value comes from is unchanged
    raw = yaml.safe_load((SRC / "agents" / "skill_itr_workbook" / "skill.yaml").read_text(encoding="utf-8"))
    tip = next(i for i in raw["help"]["inputs"] if i["name"] == "ay")["tooltip"]
    assert "FY 2025-26 (AY 2026-27)" in tip
    assert "Assessment Year (income year)" not in tip


def test_a_file_without_ay_keeps_its_own_year_label(dirs):  # NEGATIVE
    """The tax-year file (no meta.ay) is never given a derived "FY .. (AY ..)"
    label: it shows its own year_label."""
    base, _ = dirs
    _write(base, "tax_rules_TY2026-27.yaml", {"fy": "2026-27", "year_label": "Tax Year 2026-27"})
    got = _generic._options_from_itr_ay_years()
    assert got == [("Tax Year 2026-27", "2026-27")]
    assert "AY" not in got[0][0]

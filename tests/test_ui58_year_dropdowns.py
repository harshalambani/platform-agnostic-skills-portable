"""UI-58: one shared year list for every year drop-down in the app.

Synthetic only; nothing under Data/ is read. ``today`` is a parameter of the resolver, so the
1 April roll-over is tested without touching the clock.
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from unittest.mock import patch

import gradio as gr
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

from agents import period_picker as pp  # noqa: E402
from agents.registry import discover  # noqa: E402
from ui.tabs import _generic, _year_pick  # noqa: E402

SKILLS = {s.name: s for s in discover()}
OTHER = pp.OTHER_FY_OPTION
PLAIN = re.compile(r"^\d{4}-\d{2}$")
WITH_FY = re.compile(r"^FY \d{4}-\d{2}$")


# --- the resolver ---------------------------------------------------------------------------

def test_the_list_is_the_current_fy_three_before_two_after_then_other():
    got = pp.fy_choices(date(2026, 12, 9))
    assert got == ["2028-29", "2027-28", "2026-27", "2025-26", "2024-25", "2023-24", OTHER]
    assert len(pp.fy_years(date(2026, 12, 9))) == 6 and got[-1] == OTHER


def test_the_list_does_not_roll_on_31_march_and_rolls_on_1_april():
    before = pp.fy_years(date(2026, 3, 31))
    after = pp.fy_years(date(2026, 4, 1))
    assert "2022-23" in before and "2028-29" not in before        # still the year to 31 Mar 2026
    assert "2028-29" in after and "2022-23" not in after           # gains the new year, drops the oldest
    assert pp.current_financial_year(date(2026, 3, 31)) == "2025-26"
    assert pp.current_financial_year(date(2026, 4, 1)) == "2026-27"
    assert set(before) - set(after) == {"2022-23"} and set(after) - set(before) == {"2028-29"}


def test_the_prefix_only_changes_the_text_not_the_years():
    assert pp.fy_years(date(2026, 12, 9), "FY ") == [f"FY {y}" for y in pp.fy_years(date(2026, 12, 9))]


@pytest.mark.parametrize("good", ["2027-28", " 2027-28 ", "2099-00", "2025-26"])
def test_other_accepts_a_consecutive_yyyy_yy(good):
    assert pp.validate_other_fy(good) == good.strip()


@pytest.mark.parametrize("bad", ["2027-29", "27-28", "2027/28", "", "   ", None, "2027-2028", "FY 2027-28",
                                 "2027-28 extra", "2027–28", "abcd-ef", "2027-27", "2027-8"])
def test_other_rejects_every_bad_format(bad):
    with pytest.raises(ValueError):
        pp.validate_other_fy(bad)


def test_a_bad_typed_year_never_reaches_the_dropdown_value():
    dd, box, note = _year_pick.other_type("2027-29", OTHER, pp.fy_choices(date(2026, 12, 9)))
    assert "value" not in dd and "choices" not in dd            # the drop-down is left on Other
    assert note["visible"] is True and "2027-29" in note["value"]


def test_a_good_typed_year_goes_into_the_dropdown_before_other_and_hides_the_box():
    choices = pp.fy_choices(date(2026, 12, 9))
    dd, box, note = _year_pick.other_type("2030-31", OTHER, choices)
    assert dd["value"] == "2030-31" and dd["choices"][-1] == OTHER and dd["choices"][-2] == "2030-31"
    assert box["visible"] is False and note["visible"] is False


def test_the_prefix_is_kept_for_a_typed_year():
    choices = _year_pick.source_choices("intercompany_periods", date(2026, 12, 9))
    dd, _b, _n = _year_pick.other_type("2030-31", OTHER, choices, "FY ")
    assert dd["value"] == "FY 2030-31" and dd["choices"].index("FY 2030-31") == dd["choices"].index(OTHER) - 1


def test_a_blur_after_another_pick_does_nothing():
    dd, box, note = _year_pick.other_type("", "2025-26", pp.fy_choices(date(2026, 12, 9)))
    assert dd == {"__type__": "update"} or set(dd) <= {"__type__"}
    assert "visible" not in note


def test_picking_other_shows_the_box_and_any_other_pick_hides_it():
    assert _year_pick.other_pick(OTHER)[0]["visible"] is True
    assert _year_pick.other_pick("2025-26")[0]["visible"] is False


def test_a_run_refuses_a_year_box_still_on_other():
    assert "type the year" in _year_pick.check_chosen(OTHER)
    assert _year_pick.check_chosen("2025-26") is None and _year_pick.check_chosen("FY 2025-26") is None


# --- the lists in the skills -----------------------------------------------------------------

def test_no_year_list_is_hard_coded_in_any_skill_yaml():
    year = re.compile(r"\b(19|20)\d{2}(-\d{2})?\b")
    bad = []
    for path in sorted((ROOT / "src" / "agents").glob("skill_*/skill.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for inp in doc.get("inputs", []) or []:
            for opt in inp.get("options", []) or []:
                if year.search(str(opt)):
                    bad.append(f"{path.parent.name}.{inp.get('name')}: {opt!r}")
    assert not bad, "a year list is hard-coded in a skill.yaml: " + "; ".join(bad)


def test_the_itr_workbook_year_list_and_label_are_unchanged():
    ay = next(i for i in SKILLS["ITR Workbook"].inputs if i.name == "ay")
    assert ay.label == "Year (tax year / assessment year)" and ay.options_from == "itr_ay_years" and not ay.options
    assert _generic._OPTIONS_FROM_RESOLVERS["itr_ay_years"] is _generic._options_from_itr_ay_years


@pytest.mark.parametrize("skill", ["gnucash_intercompany", "gnucash_intercompany_matrix"])
def test_auto_detect_is_first_in_both_intercompany_lists(skill):
    period = next(i for i in SKILLS[skill].inputs if i.name == "period")
    assert period.options_from == "intercompany_periods"
    got = [v for _l, v in _generic._resolve_options_from("intercompany_periods")]
    assert got[0] == _year_pick.AUTO_OPTION
    assert _year_pick.source_default("intercompany_periods") == _year_pick.AUTO_OPTION
    fys = [v for v in got if WITH_FY.match(v)]
    assert len(fys) == 6 and OTHER in got and got.index(OTHER) == got.index(fys[-1]) + 1
    assert got[-1] == pp.CUSTOM_OPTION and sum(v.startswith("Calendar Year ") for v in got) == 2


@pytest.mark.parametrize("skill,name,fmt", [
    ("CC Book Spends", "fy", PLAIN),
    ("partner_comp_recon", "fy", PLAIN),
    ("year_end_close", "closing_fy", PLAIN),
])
def test_each_consumer_gets_the_value_format_it_got_before(skill, name, fmt):
    inp = next(i for i in SKILLS[skill].inputs if i.name == name)
    values = [v for _l, v in _generic._resolve_options_from(inp.options_from) if v != OTHER]
    assert len(values) == 6 and all(fmt.match(v) for v in values)        # "2025-26", never "FY 2025-26"
    assert not any(v.startswith("FY ") for v in values)


def test_the_intercompany_value_format_is_fy_space_year():
    for v in [v for _l, v in _generic._resolve_options_from("intercompany_periods") if v.startswith("FY ")]:
        assert WITH_FY.match(v)
    # and the agent's own parser still reads the typed form of it
    assert pp.validate_other_fy("2027-28") == "2027-28"


def test_every_year_list_keeps_newest_first():
    for key in ("fy_years", "fy_years_closed"):
        vals = [v for _l, v in _generic._resolve_options_from(key) if v != OTHER]
        assert vals == sorted(vals, reverse=True)


def test_defaults_current_fy_everywhere_and_the_year_before_for_year_end_close():
    today = date(2026, 12, 9)
    assert _year_pick.source_default("fy_years", today) == "2026-27"
    assert _year_pick.source_default("fy_years_closed", today) == "2025-26"
    assert _year_pick.source_default("fy_years_closed", date(2026, 3, 31)) == "2024-25"
    assert _year_pick.source_default("fy_years_closed", date(2026, 4, 1)) == "2025-26"


def test_the_year_sources_never_load_tax_rules():
    """The two lists that used to come from the tax-rules files are now date-based: the resolver
    must not touch the rules loader, so a year with no rules file is still choosable."""
    with patch.object(_generic, "_options_from_itr_ay_years", side_effect=AssertionError("rules read")):
        for key in ("fy_years", "fy_years_closed", "intercompany_periods"):
            assert _generic._resolve_options_from(key)


# --- the rendered forms ----------------------------------------------------------------------

def _boxes(demo, label_part):
    return [b for b in demo.blocks.values() if isinstance(b, gr.Dropdown) and label_part in (b.label or "")]


def _render(skill_name, tmp_path):
    with patch.object(_generic._config, "output_dir", return_value=tmp_path, create=True):
        with gr.Blocks() as demo:
            _generic.render(SKILLS[skill_name])
    return demo


@pytest.mark.parametrize("skill,label,default_offset", [
    ("CC Book Spends", "Financial year", 0),
    ("partner_comp_recon", "Financial year", 0),
    ("year_end_close", "Closing financial year", -1),
])
def test_the_form_has_a_closed_dropdown_with_the_right_default(skill, label, default_offset, tmp_path):
    (box,) = _boxes(_render(skill, tmp_path), label)
    cur = int(pp.current_financial_year()[:4]) + default_offset
    assert box.value == f"{cur}-{(cur + 1) % 100:02d}"
    assert box.choices[-1][1] == OTHER and len(box.choices) == 7
    assert box.allow_custom_value is False            # a stray typed value is never accepted


@pytest.mark.parametrize("skill", ["gnucash_intercompany", "gnucash_intercompany_matrix"])
def test_the_intercompany_form_opens_on_auto_detect(skill, tmp_path):
    (box,) = _boxes(_render(skill, tmp_path), "Reconciliation period")
    assert box.value == _year_pick.AUTO_OPTION and box.choices[0][1] == _year_pick.AUTO_OPTION
    assert box.allow_custom_value is False


def test_the_other_box_is_hidden_until_other_is_picked(tmp_path):
    demo = _render("year_end_close", tmp_path)
    boxes = [b for b in demo.blocks.values() if isinstance(b, gr.Textbox) and "type the year" in (b.label or "").lower()]
    assert len(boxes) == 1 and boxes[0].visible is False


def test_advance_tax_financial_year_is_the_shared_dropdown():
    from ui.tabs import advance_tax
    with gr.Blocks() as demo:
        advance_tax.render()
    (box,) = _boxes(demo, "Financial year")
    assert box.allow_custom_value is False and box.choices[-1][1] == OTHER
    assert box.value == pp.current_financial_year()
    # the form-to-estimate path still reads the plain "2025-26" value
    assert PLAIN.match(box.value)


def test_the_entities_fy_for_browse_is_the_shared_dropdown(tmp_path):
    from ui.tabs import itr_entities
    root = tmp_path / "Data"
    root.mkdir()
    with patch("ui._config.data_root_dir", return_value=root):
        with gr.Blocks() as demo:
            itr_entities.render()
    (box,) = _boxes(demo, "FY for Browse")
    assert box.allow_custom_value is False and box.choices[-1][1] == OTHER and PLAIN.match(box.value)
    assert "Other" in " ".join(str(c) for c in box.choices)


def test_browse_still_refuses_the_other_placeholder_as_a_year():
    from ui.tabs import itr_entities
    with patch.object(itr_entities.gr, "Warning") as warn:
        out = itr_entities._browse_append_book("", OTHER)
    assert warn.called and out == gr.update()


def test_the_itr_workbook_form_still_uses_the_rules_based_assessment_year_list(tmp_path):
    fake = lambda: [("AY 2026-27", "2026-27"), ("AY 2025-26", "2025-26")]    # noqa: E731
    with patch.dict(_generic._OPTIONS_FROM_RESOLVERS, {"itr_ay_years": fake}):
        demo = _render("ITR Workbook", tmp_path)
    (box,) = _boxes(demo, "Year (tax year / assessment year)")
    assert [c[0] for c in box.choices] == ["AY 2026-27", "AY 2025-26"] and OTHER not in [c[1] for c in box.choices]
    assert box.allow_custom_value is True

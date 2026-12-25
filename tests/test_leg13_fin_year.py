"""LEG-13 part 1: one shared rule for where a financial year starts and ends.

Made-up data only. The rule lives in agents/fin_year.py; a tax rules file can
move it with the line ``year_starts`` in its ``meta`` block. The example used
throughout: a file for 2028-29 that says year_starts "01-01", so 2027-28 runs
from 1 April 2027 to 31 December 2027 and 2028-29 is calendar 2028.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_skill_partner_comp_recon as T
from test_ye01_year_end_skill import env  # noqa: F401  (the year-end skill's made-up environment)
from agents import _paths, fin_year, gnucash_accounts, period_picker
from agents.fin_year import YearRuleError

ROOT = Path(__file__).resolve().parent.parent
_paths.ensure_scripts("skill_itr_workbook")
_paths.ensure_scripts("skill_gnucash_intercompany")
import parse_gnucash  # noqa: E402
import reconcile_intercompany  # noqa: E402
import rules as rules_engine  # noqa: E402


# --------------------------------------------------------------- the setup ---

@pytest.fixture
def data(tmp_path, monkeypatch):
    """A made-up Data folder for this process; ``put`` writes a rules file into it."""
    cfg = tmp_path / "leg13" / "Data" / "settings" / "config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr("ui._config.PORTABLE_CONFIG_PATH", cfg)
    # conftest points data_root_dir() at a pytest folder for every test; point it here instead
    monkeypatch.setattr("ui._config.data_root_dir", lambda: tmp_path / "leg13" / "Data")
    monkeypatch.setattr(fin_year, "_RECHECK_SECONDS", 0.0)
    fin_year.reset()
    rules = tmp_path / "leg13" / "Data" / "itr" / "rules"

    def put(name, fy=None, year_starts=None, raw=None):
        rules.mkdir(parents=True, exist_ok=True)
        if raw is None:
            lines = ["meta:"]
            if fy is not None:
                lines.append(f"  fy: {fy!r}" if not isinstance(fy, str) else f'  fy: "{fy}"')
            if year_starts is not None:
                lines.append(f"  year_starts: {year_starts}")
            raw = "\n".join(lines) + "\n"
        (rules / name).write_text(raw, encoding="utf-8")
        return rules / name

    put.rules = rules
    put.cfg = cfg
    yield put
    fin_year.reset()


@pytest.fixture
def example(data):
    """The example: a rules file for 2028-29 that starts the year on 1 January."""
    return data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')


def old_start_year(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def old_quarter(d: date) -> int:
    return {4: 1, 5: 1, 6: 1, 7: 2, 8: 2, 9: 2, 10: 3, 11: 3, 12: 3, 1: 4, 2: 4, 3: 4}[d.month]


def days(a: date, b: date):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


# ----------------------------------------------------------- as shipped ---

def test_as_shipped_the_boundary_is_31_march_and_1_april(data):
    assert fin_year.start_year_of(date(2026, 3, 31)) == 2025
    assert fin_year.start_year_of(date(2026, 4, 1)) == 2026
    assert fin_year.start_year_of(datetime(2026, 3, 31, 23, 59)) == 2025
    assert fin_year.bounds(2025) == (date(2025, 4, 1), date(2026, 3, 31))
    assert fin_year.start_year_of_text("2026-03-31") == 2025
    assert fin_year.start_year_of_text("2026-04") == 2026
    assert fin_year.start_year_of_text("junk") is None
    assert fin_year.start_year_of_text(None) is None


def test_names_and_bad_names(data):
    assert fin_year.name(2025) == "2025-26"
    assert fin_year.name(2099) == "2099-00"
    assert fin_year.parse_name("2025-26") == 2025
    assert fin_year.parse_name(" 2099-00 ") == 2099
    for bad in ("2025-27", "25-26", "2025/26", "", None, "2025-2026", "FY 2025-26"):
        with pytest.raises(ValueError) as e:
            fin_year.parse_name(bad)
        assert str(e.value) == (f"financial year {bad!r} is not in 'YYYY-YY' form (e.g. 2025-26)")


def test_years_2020_to_2035_are_all_standard(data):
    for y in range(2020, 2036):
        assert fin_year.is_standard(y) and fin_year.moved_by(y) is None
        assert fin_year.bounds(y) == (date(y, 4, 1), date(y + 1, 3, 31))
        assert fin_year.months(y)[0] == f"{y}-04" and fin_year.months(y)[-1] == f"{y + 1}-03"
        assert len(fin_year.months(y)) == 12 and len(fin_year.quarters(y)) == 4


def test_every_day_of_2024_to_2027_agrees_with_the_old_formulas(data):
    for d in days(date(2024, 1, 1), date(2027, 12, 31)):
        y = old_start_year(d)
        assert fin_year.start_year_of(d) == y, d
        assert fin_year.quarter_of(d) == old_quarter(d), d
        assert fin_year.year_start(y) == date(y, 4, 1) and fin_year.year_end(y) == date(y + 1, 3, 31)


def test_quarters_and_months_as_shipped(data):
    assert fin_year.quarters(2025) == [
        (date(2025, 4, 1), date(2025, 6, 30)), (date(2025, 7, 1), date(2025, 9, 30)),
        (date(2025, 10, 1), date(2025, 12, 31)), (date(2026, 1, 1), date(2026, 3, 31))]
    assert fin_year.months(2025) == ["2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09",
                                     "2025-10", "2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]


# ------------------------------------------------------------- the example ---

def test_example_dates(example):
    assert fin_year.bounds(2027) == (date(2027, 4, 1), date(2027, 12, 31))
    assert fin_year.bounds(2028) == (date(2028, 1, 1), date(2028, 12, 31))
    assert fin_year.bounds(2029) == (date(2029, 1, 1), date(2029, 12, 31))
    assert fin_year.start_year_of(date(2027, 12, 31)) == 2027
    assert fin_year.start_year_of(date(2028, 1, 1)) == 2028
    assert fin_year.start_year_of(date(2027, 2, 15)) == 2026
    assert fin_year.start_year_of_text("2027-12-31") == 2027
    assert fin_year.start_year_of_text("2028-01-01") == 2028
    assert len(fin_year.quarters(2027)) == 3 and len(fin_year.months(2027)) == 9
    assert fin_year.quarters(2027)[-1] == (date(2027, 10, 1), date(2027, 12, 31))
    assert fin_year.quarter_of(date(2027, 12, 31)) == 3 and fin_year.quarter_of(date(2028, 1, 1)) == 1
    assert fin_year.quarter_of(date(2027, 2, 15)) == 4
    assert fin_year.name(2028) == "2028-29"


def test_example_moved_by_and_standard(example):
    assert fin_year.moved_by(2027) == "the rules file for 2028-29"
    assert fin_year.moved_by(2028) == "the rules file for 2028-29"
    assert fin_year.moved_by(2029) == "the rules file for 2028-29"
    assert fin_year.is_standard(2026) and fin_year.moved_by(2026) is None
    assert not fin_year.is_standard(2027) and not fin_year.is_standard(2028)
    # NEGATIVE: the years before the file keep their dates
    assert fin_year.bounds(2026) == (date(2026, 4, 1), date(2027, 3, 31))
    assert fin_year.start_year_of(date(2027, 3, 31)) == 2026


def test_a_start_that_moves_to_july_makes_the_year_before_it_15_months_long(data):
    data("tax_rules_TY2028-29.yaml", "2028-29", '"07-01"')
    assert fin_year.bounds(2027) == (date(2027, 4, 1), date(2028, 6, 30))
    assert len(fin_year.months(2027)) == 15 and len(fin_year.quarters(2027)) == 5
    assert fin_year.bounds(2028) == (date(2028, 7, 1), date(2029, 6, 30))
    for d in days(date(2026, 1, 1), date(2030, 12, 31)):
        y = fin_year.start_year_of(d)
        first, last = fin_year.bounds(y)
        assert first <= d <= last, d                             # in its year ...
        assert fin_year.start_year_of(first) == y == fin_year.start_year_of(last)
        assert fin_year.year_start(y + 1) == last + timedelta(days=1)  # ... and in no other


def test_a_user_file_replaces_the_shipped_file_for_its_year_completely(data):
    # 2024-25 starts on 1 January; the user's 2025-26 file says nothing, so it
    # follows 2024 and does NOT use the shipped file's "04-01" for 2025-26.
    data("tax_rules_AY2025-26.yaml", "2024-25", '"01-01"')
    data("tax_rules_AY2026-27.yaml", "2025-26")
    assert fin_year.year_start(2024) == date(2024, 1, 1)
    assert fin_year.year_start(2025) == date(2025, 1, 1)
    assert fin_year.year_start(2026) == date(2026, 4, 1)          # the shipped TY2026-27 file


def test_the_first_file_for_a_year_counts(data):
    data("tax_rules_A.yaml", "2028-29", '"01-01"')
    data("tax_rules_B.yaml", "2028-29", '"07-01"')
    assert fin_year.year_start(2028) == date(2028, 1, 1)


# --------------------------------------------------------------- bad files ---

@pytest.mark.parametrize("value", ['"1 April"', '"04-02"', '"13-01"', "401", '""', '"00-01"', '"4-01"', "true"])
def test_a_bad_year_starts_raises_and_names_the_file_and_the_value(data, value):
    data("tax_rules_TY2028-29.yaml", "2028-29", value)
    with pytest.raises(YearRuleError) as e:
        fin_year.year_start(2028)
    assert "tax_rules_TY2028-29.yaml" in str(e.value)
    shown = value.strip('"')
    assert shown in str(e.value) or repr(True) in str(e.value)
    assert isinstance(e.value, ValueError)
    # never a silent 1 April: every function stops, also for a year before the file
    with pytest.raises(YearRuleError):
        fin_year.start_year_of(date(2026, 5, 1))


def test_a_broken_yaml_file_raises_and_names_the_file(data):
    data("tax_rules_TY2028-29.yaml", raw="meta: [unclosed\n  fy: \"2028-29\"\n")
    with pytest.raises(YearRuleError) as e:
        fin_year.bounds(2027)
    assert "tax_rules_TY2028-29.yaml" in str(e.value)


@pytest.mark.parametrize("fy", [None, "2028-30", "soon", 2028])
def test_year_starts_without_a_usable_fy_raises(data, fy):
    data("tax_rules_TY2028-29.yaml", fy, '"01-01"')
    with pytest.raises(YearRuleError) as e:
        fin_year.year_start(2028)
    assert "tax_rules_TY2028-29.yaml" in str(e.value)


def test_a_file_without_year_starts_and_without_fy_is_left_alone(data):
    data("tax_rules_TY2028-29.yaml", raw="meta:\n  version: x\n")
    assert fin_year.year_start(2028) == date(2028, 4, 1)          # NEGATIVE: no error for nothing


def test_a_folder_that_does_not_exist_is_fine(data):
    assert not data.rules.exists()
    assert fin_year.bounds(2025) == (date(2025, 4, 1), date(2026, 3, 31))


def test_the_year_lists_still_build_when_a_file_is_bad(data):
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    today = date(2026, 5, 1)
    assert period_picker.current_financial_year(today) == "2026-27"
    assert period_picker.default_financial_year(today) == "2025-26"
    assert period_picker.default_financial_year(date(2026, 3, 31)) == "2024-25"
    assert period_picker.fy_years(today)[0] == "2028-29" and len(period_picker.fy_years(today)) == 6
    assert len(period_picker.fy_choices(today)) == 7
    assert "FY 2025-26 Q4" in period_picker.period_options(today)
    # a run that needs the dates of a year stops with the message
    with pytest.raises(YearRuleError):
        period_picker.resolve_period("FY 2025-26", today=today)
    with pytest.raises(ValueError):
        period_picker.fy_bounds("2025-26")


def test_a_file_changed_while_the_process_runs_counts(data):
    path = data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert fin_year.year_start(2028) == date(2028, 1, 1)
    path.write_text('meta:\n  fy: "2028-29"\n  year_starts: "10-01"\n', encoding="utf-8")
    assert fin_year.year_start(2028) == date(2028, 10, 1)
    path.write_text('meta:\n  fy: "2028-29"\n  year_starts: "bad"\n', encoding="utf-8")
    with pytest.raises(YearRuleError):
        fin_year.year_start(2028)
    path.unlink()
    assert fin_year.year_start(2028) == date(2028, 4, 1)


def test_the_files_are_looked_at_once_a_second_at_most(data, monkeypatch):
    monkeypatch.setattr(fin_year, "_RECHECK_SECONDS", 3600.0)
    seen = []
    real = fin_year._files
    monkeypatch.setattr(fin_year, "_files", lambda dirs: seen.append(1) or real(dirs))
    for d in days(date(2025, 1, 1), date(2025, 12, 31)):
        fin_year.start_year_of(d)
    assert len(seen) == 1


# ----------------------------------------------------------- the folders ---

def test_the_shipped_folder_rule_equals_the_itr_skills(monkeypatch, tmp_path):
    assert fin_year.shipped_rules_dir() == rules_engine.canonical_rules_dir()
    assert (fin_year.shipped_rules_dir() / "tax_rules_AY2026-27.yaml").is_file()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert fin_year.shipped_rules_dir() == rules_engine.canonical_rules_dir() == tmp_path / "itr" / "rules"


def test_the_three_shipped_files_say_04_01_and_follow_the_comment_rule(data):
    import yaml
    files = sorted((ROOT / "bundling" / "canonical" / "itr" / "rules").glob("tax_rules_*.yaml"))
    assert len(files) == 3
    for p in files:
        raw = p.read_text(encoding="utf-8")
        assert yaml.safe_load(raw)["meta"]["year_starts"] == "04-01"
        assert 'The first day of this financial year as "MM-01"' in raw
        assert "replaces it completely" in raw


def test_a_program_of_its_own_with_only_src_on_the_path(data):
    """A skill script run on its own: only src on sys.path, the data folder from PA_SKILLS_CONFIG."""
    (data.rules).mkdir(parents=True, exist_ok=True)
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    import os
    env = dict(os.environ, PA_SKILLS_CONFIG=str(data.cfg), PYTHONPATH=str(ROOT / "src"))
    code = ("from agents import fin_year; from datetime import date; "
            "print(fin_year.bounds(2027)[1].isoformat())")
    out = subprocess.run([sys.executable, "-B", "-c", code], env=env, cwd=str(data.cfg.parent),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "2027-12-31"


# -------------------------------------------------------- the picker (A1) ---

def test_picker_as_today_on_both_sides_of_the_boundary(data):
    assert period_picker.resolve_period("FY 2025-26", today=date(2026, 5, 1)) == (
        date(2025, 4, 1), date(2026, 3, 31), "FY 2025-26")
    assert period_picker.resolve_period("FY 2025-26 Q4") == (date(2026, 1, 1), date(2026, 3, 31), "FY 2025-26 Q4")
    assert period_picker.resolve_period("FY 2025-26 Q1")[:2] == (date(2025, 4, 1), date(2025, 6, 30))
    assert period_picker.resolve_period("", today=date(2026, 3, 31))[2] == "FY 2024-25"
    assert period_picker.resolve_period("", today=date(2026, 4, 1))[2] == "FY 2025-26"
    assert period_picker.current_financial_year(date(2026, 3, 31)) == "2025-26"
    assert period_picker.current_financial_year(date(2026, 4, 1)) == "2026-27"
    assert period_picker.fy_bounds("2025-26") == (date(2025, 4, 1), date(2026, 3, 31))
    assert period_picker.period_options(date(2026, 5, 1))[:5] == [
        "FY 2025-26", "FY 2025-26 Q1", "FY 2025-26 Q2", "FY 2025-26 Q3", "FY 2025-26 Q4"]
    assert len(period_picker.period_options(date(2026, 5, 1))) == 16
    # NEGATIVE: a fifth quarter and a bad name are refused as before
    for bad in ("FY 2025-26 Q5", "FY 2025-26 Q0"):
        with pytest.raises(ValueError, match="not understood"):
            period_picker.resolve_period(bad)
    with pytest.raises(ValueError, match="YYYY-YY"):
        period_picker.resolve_period("FY 2025-27")


def test_picker_follows_the_example(example):
    assert period_picker.resolve_period("FY 2027-28") == (date(2027, 4, 1), date(2027, 12, 31), "FY 2027-28")
    assert period_picker.resolve_period("FY 2027-28 Q3") == (date(2027, 10, 1), date(2027, 12, 31), "FY 2027-28 Q3")
    assert period_picker.resolve_period("FY 2028-29 Q1")[:2] == (date(2028, 1, 1), date(2028, 3, 31))
    assert period_picker.resolve_period("FY 2028-29 Q4")[:2] == (date(2028, 10, 1), date(2028, 12, 31))
    with pytest.raises(ValueError, match="3 quarters"):
        period_picker.resolve_period("FY 2027-28 Q4")
    assert period_picker.current_financial_year(date(2027, 12, 31)) == "2027-28"
    assert period_picker.current_financial_year(date(2028, 1, 1)) == "2028-29"
    assert period_picker.default_financial_year(date(2028, 1, 1)) == "2027-28"
    opts = period_picker.period_options(date(2028, 3, 1))          # last completed = 2027-28
    assert "FY 2027-28 Q3" in opts and "FY 2027-28 Q4" not in opts
    assert "FY 2028-29 Q4" in opts


# --------------------------------------------------------- each place (A1) ---

def test_gnucash_accounts_fy_start_year_of(data):
    assert gnucash_accounts.fy_start_year_of("2026-03-31") == 2025
    assert gnucash_accounts.fy_start_year_of("2026-04-01") == 2026
    assert gnucash_accounts.fy_start_year_of("2026-04-01 10:00:00 +0000") == 2026
    assert gnucash_accounts.fy_start_year_of("") is None and gnucash_accounts.fy_start_year_of("x") is None


def test_gnucash_accounts_fy_start_year_of_follows_the_example(example):
    assert gnucash_accounts.fy_start_year_of("2027-12-31") == 2027
    assert gnucash_accounts.fy_start_year_of("2028-01-01") == 2028
    assert gnucash_accounts.fy_start_year_of("2027-02-15") == 2026


def test_parse_gnucash_fy_window(data):
    assert parse_gnucash.fy_window("2024-25") == (date(2024, 4, 1), date(2025, 3, 31))


def test_parse_gnucash_fy_window_follows_the_example(example):
    assert parse_gnucash.fy_window("2027-28") == (date(2027, 4, 1), date(2027, 12, 31))
    assert parse_gnucash.fy_window("2028-29") == (date(2028, 1, 1), date(2028, 12, 31))


def test_cc_spend_booking_fy_start_and_the_year_cover(data):
    from agents.skill_cc_spend_booking import journal as J
    from agents.skill_cc_spend_booking import report as R
    assert J.fy_start(date(2026, 3, 31)) == date(2025, 4, 1)
    assert J.fy_start(date(2026, 4, 1)) == date(2026, 4, 1)
    assert J.fy_start(datetime(2026, 3, 31, 1, 0)) == date(2025, 4, 1)
    assert R._covers_a_financial_year(date(2025, 4, 1), date(2026, 3, 31))
    assert not R._covers_a_financial_year(date(2025, 4, 2), date(2026, 3, 31))      # NEGATIVE
    assert not R._covers_a_financial_year(date(2025, 4, 1), date(2026, 3, 30))


def test_cc_spend_booking_follows_the_example(example):
    from agents.skill_cc_spend_booking import journal as J
    from agents.skill_cc_spend_booking import report as R
    assert J.fy_start(date(2027, 12, 31)) == date(2027, 4, 1)
    assert J.fy_start(date(2028, 1, 1)) == date(2028, 1, 1)
    assert R._covers_a_financial_year(date(2027, 4, 1), date(2027, 12, 31))
    assert not R._covers_a_financial_year(date(2027, 4, 1), date(2027, 12, 30))
    assert R._covers_a_financial_year(date(2027, 4, 1), date(2028, 3, 31))


def test_cc_spend_booking_run_answers_a_bad_rules_file_with_error(data, tmp_path):
    from agents.skill_cc_spend_booking import agent as A
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    for period in ("FY 2025-26", ""):
        reply = A.run(str(tmp_path), "E", str(tmp_path / "b.gnucash"), str(tmp_path / "o.xlsx"), period=period)
        assert str(getattr(reply, "text", reply)).startswith("ERROR: ")
        assert "tax_rules_TY2028-29.yaml" in str(getattr(reply, "text", reply))
    assert not (tmp_path / "o.xlsx").exists()


def _closed_book(tmp_path, last_day: str, first_day: str):
    import test_ye01_year_end_skill as Y
    text = Y.make_book().decode().replace("2026-03-31", last_day).replace("2025-06-01", first_day)
    text = text.replace("2025-07-01", first_day)
    p = tmp_path / f"b_{last_day}.gnucash"
    p.write_bytes(text.encode("utf-8"))
    return p


def test_year_end_close_check_as_today_on_both_sides(data, tmp_path):
    from agents.skill_year_end_close import closing_check
    assert closing_check.check_closed(_closed_book(tmp_path, "2026-03-31", "2025-06-01"), 2026).ok
    # NEGATIVE: closing entries dated 30 March are not the year's last day
    assert not closing_check.check_closed(_closed_book(tmp_path, "2026-03-30", "2025-06-01"), 2026).ok


def test_year_end_close_check_follows_the_example(example, tmp_path):
    from agents.skill_year_end_close import closing_check
    book = _closed_book(tmp_path, "2027-12-31", "2027-06-01")
    assert closing_check.check_closed(book, 2028).ok               # 2027-28 ends 31 December 2027
    # NEGATIVE: the same book is not closed for a year ending on 31 March
    assert not closing_check.check_closed(_closed_book(tmp_path, "2027-03-31", "2026-06-01"), 2028).ok


def test_year_end_close_texts_and_error(data, tmp_path):
    from agents.skill_year_end_close import agent as A
    assert A._close_day(SimpleNamespace(end=2026)) == "31 March"
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert A._close_day(SimpleNamespace(end=2028)) == "31 December"
    assert A._close_day(SimpleNamespace(end=2029)) == "31 December"


def test_year_end_close_step_4_answers_a_bad_rules_file_with_error(data, env):
    import test_ye01_year_end_skill as Y
    Y._prepare_to_step4(env, Y.make_book())
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    reply = Y.go(env, 4)
    assert reply.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in reply
    assert "Step 4 passed" not in reply
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')            # NEGATIVE: a good file is no error
    assert not Y.go(env, 4).startswith("ERROR")


def _tiny_book(tmp_path, name="bk"):
    import test_ye01_year_end_skill as Y
    p = tmp_path / f"{name}.gnucash"
    p.write_bytes(Y.make_book())
    return p


def test_coverage_dates_as_today_and_follow_the_example(data, tmp_path):
    from agents.skill_gnucash_coverage import agent as C
    assert C._fy_bounds("2025-26") == (date(2025, 4, 1), date(2026, 3, 31))
    assert C._fy_bounds("2025-27") is None and C._fy_bounds("") is None
    acc = {"a": [("2026-03-31", False)], "b": [("2026-01-02", False)]}
    assert C._fy_key_of_latest_transaction(acc, date(2026, 5, 1)) == "2025-26"
    assert C._fy_key_of_latest_transaction({"a": [("2026-04-01", False)]}, date(2026, 5, 1)) == "2026-27"
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert C._fy_bounds("2027-28") == (date(2027, 4, 1), date(2027, 12, 31))
    assert C._fy_key_of_latest_transaction({"a": [("2027-12-31", False)]}, date(2028, 5, 1)) == "2027-28"
    assert C._fy_key_of_latest_transaction({"a": [("2028-01-01", False)]}, date(2028, 5, 1)) == "2028-29"
    assert C.fy_span_text("2027-28") == "Apr 2027 - Dec 2027"


def test_coverage_run_answers_a_bad_rules_file_with_error(data, tmp_path):
    from agents.skill_gnucash_coverage import agent as C
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    out = tmp_path / "cov.xlsx"
    reply = C.run(str(_tiny_book(tmp_path)), str(out), entities_path=str(tmp_path / "none.yaml"))
    assert reply.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in reply
    assert not out.exists()


def test_intercompany_period_as_today_and_follows_the_example(data):
    a = SimpleNamespace(fy_from_name=None)
    b = SimpleNamespace(fy_from_name=(2025, 2026))
    rp = reconcile_intercompany.resolve_period
    assert rp("FY 2025-26", "", "", a, b) == (date(2025, 4, 1), date(2026, 3, 31), "FY 2025-26")
    assert rp("", "", "", a, b) == (date(2025, 4, 1), date(2026, 3, 31), "FY 2025-26 (auto)")
    assert rp("Calendar Year 2025", "", "", a, b)[:2] == (date(2025, 1, 1), date(2025, 12, 31))   # NEGATIVE
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert rp("FY 2027-28", "", "", a, b) == (date(2027, 4, 1), date(2027, 12, 31), "FY 2027-28")
    assert rp("", "", "", a, SimpleNamespace(fy_from_name=(2028, 2029)))[:2] == (
        date(2028, 1, 1), date(2028, 12, 31))
    assert rp("Calendar Year 2027", "", "", a, b)[:2] == (date(2027, 1, 1), date(2027, 12, 31))
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    with pytest.raises(ValueError, match="tax_rules_TY2028-29.yaml"):
        rp("FY 2027-28", "", "", a, b)


def test_ais_quarter_from_the_date_as_today_and_follows_the_example(data):
    from agents.skill_ais_reconcile import reconcile_26as as R26
    assert R26._fy_quarter_from_date(date(2026, 3, 31)) == 4
    assert R26._fy_quarter_from_date(date(2026, 4, 1)) == 1
    assert R26._fy_quarter_from_date(date(2025, 9, 30)) == 2 and R26._fy_quarter_from_date(date(2025, 10, 1)) == 3
    for d in days(date(2024, 1, 1), date(2027, 12, 31)):
        assert R26._fy_quarter_from_date(d) == old_quarter(d)
    rows = [SimpleNamespace(txn_date=date(2026, 3, 31), tds_deposited=10),
            SimpleNamespace(txn_date=date(2026, 4, 1), tds_deposited=5),
            SimpleNamespace(txn_date=None, tds_deposited=7)]
    got = R26._as26_quarterly_credit(rows)
    assert {q: int(v) for q, v in got.items()} == {4: 10, 1: 5}
    assert not hasattr(R26, "_MONTH_TO_FY_QUARTER")


def test_ais_quarter_follows_the_example(example):
    from agents.skill_ais_reconcile import reconcile_26as as R26
    assert R26._fy_quarter_from_date(date(2027, 12, 31)) == 3
    assert R26._fy_quarter_from_date(date(2028, 1, 1)) == 1
    assert R26._fy_quarter_from_date(date(2027, 2, 15)) == 4
    rows = [SimpleNamespace(txn_date=date(2027, 12, 31), tds_deposited=10),
            SimpleNamespace(txn_date=date(2028, 1, 1), tds_deposited=5)]
    assert {q: int(v) for q, v in R26._as26_quarterly_credit(rows).items()} == {3: 10, 1: 5}


def test_ais_run_answers_a_bad_rules_file_with_error(data, tmp_path):
    from agents.skill_ais_reconcile import agent as A
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')
    out = tmp_path / "ais.xlsx"
    reply = A.run(str(tmp_path / "ABCDE1234X_2025-26_AIS.json"), str(out), entity_key="E")
    assert reply.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in reply
    assert not out.exists()


def test_partner_engine_dates_as_today_and_follow_the_example(data):
    from agents.skill_partner_comp_recon import engine as E
    assert E.fy_of_date("2026-03-31") == "2025-26" and E.fy_of_date("2026-04-01") == "2026-27"
    assert E.fy_of_date(date(2099, 6, 1)) == "2099-00"
    assert E.fy_end_date("2025-26") == date(2026, 3, 31)
    months, note = E.capital_months_from_admission("2025-10-01", "2025-26", 12)
    assert months == 6 and "31 March FY2025-26" in note
    assert E.capital_months_from_admission("2026-04-01", "2025-26", 12)[0] is None      # NEGATIVE
    assert E.capital_months_from_admission("2026-03-31", "2025-26", 12)[0] == 0
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert E.fy_of_date("2027-12-31") == "2027-28" and E.fy_of_date("2028-01-01") == "2028-29"
    assert E.fy_end_date("2027-28") == date(2027, 12, 31)
    assert E.fy_end_date("2028-29") == date(2028, 12, 31)
    months, note = E.capital_months_from_admission("2027-04-01", "2027-28", 12)
    assert months == 9 and "31 December FY2027-28" in note
    assert E.capital_months_from_admission("2028-01-01", "2027-28", 12)[0] is None


def test_partner_precheck_months_as_today_and_follow_the_example(data):
    from agents.skill_partner_comp_recon import precheck as P
    assert P.fy_months("2025-26") == ["2025-04", "2025-05", "2025-06", "2025-07", "2025-08", "2025-09",
                                      "2025-10", "2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]
    assert P.fy_months("nonsense") == [] and P.fy_months(None) == []
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert P.fy_months("2027-28") == [f"2027-{m:02d}" for m in range(4, 13)]
    assert P.fy_months("2028-29")[0] == "2028-01" and len(P.fy_months("2028-29")) == 12


def test_partner_year_end_accrual_is_dated_the_years_last_day(data):
    import test_h35_21_22_posted_accrual_rounding as H
    from agents.skill_partner_comp_recon.jv_emitter import build_accrual_journal
    j, _note, _ = build_accrual_journal(H._report(), H.ACCTS)
    assert j.date == "2026-03-31"
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    r = H._report()
    r.financial_year = "2027-28"
    j, _note, _ = build_accrual_journal(r, H.ACCTS)
    assert j.date == "2027-12-31"


def _statement_rows(tmp_path, year_key):
    from agents.skill_partner_comp_recon.gnucash_tieout import build_statement_book_check
    report = T._sb_report(123456.0, 654321.0)
    report.financial_year = year_key
    accounts, guids = T._gc_tree_with_equity()
    book = T._write_gnucash_book(tmp_path / f"s{year_key}.gnucash", T._gc_document_xml(accounts, []))
    return build_statement_book_check(report, T._SB_ACCOUNTS, book, year_key)


def test_partner_statement_vs_book_texts_name_the_years_last_day(data, tmp_path):
    rows = _statement_rows(tmp_path, "2025-26")
    assert [r.category for r in rows] == ["Statement vs book: closing capital at 31 March",
                                          "Statement vs book: closing current account at 31 March"]
    assert any(k.startswith("GnuCash book at 31 Mar (plus") for r in rows for k in r.sources)
    assert all("at 31 March: unexplained difference" in r.note for r in rows)
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    rows = _statement_rows(tmp_path, "2027-28")
    assert [r.category for r in rows] == ["Statement vs book: closing capital at 31 December",
                                          "Statement vs book: closing current account at 31 December"]
    assert any(k.startswith("GnuCash book at 31 Dec (plus") for r in rows for k in r.sources)
    assert all("at 31 December: unexplained difference" in r.note for r in rows)
    assert not any("31 March" in r.note or "31 Mar" in " ".join(r.sources) for r in rows)


def test_partner_run_answers_a_bad_rules_file_with_error(data, tmp_path, monkeypatch):
    from agents.skill_partner_comp_recon import agent as A
    data("tax_rules_TY2028-29.yaml", "2028-29", '"1 April"')

    def stop(*a, **k):
        fin_year.year_start(2025)                       # what the first date calculation does

    monkeypatch.setattr(A, "_run_from_documents", stop)
    monkeypatch.setattr(A, "_run_from_structured_input", stop)
    for kw in ({}, {"input_path": str(tmp_path / "in.yaml")}):
        reply = A.run(entity="E", output_path=str(tmp_path / "p.xlsx"), **kw)
        assert str(reply).startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in str(reply)
    assert not (tmp_path / "p.xlsx").exists()
    # NEGATIVE: with a good file the same stand-in is not turned into an error
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    monkeypatch.setattr(A, "_run_from_documents", lambda **k: "done")
    assert A.run(entity="E", output_path=str(tmp_path / "p.xlsx")) == "done"


# ============================================================ corrections ===
# (speed, two threads, a file that cannot be read for a moment, the block on
# hidden and placeholder accounts, the year-end texts, partner and card runs)

BAD = '"1 April"'


def test_h1_a_thousand_calls_between_two_looks_read_the_files_once(data, monkeypatch):
    monkeypatch.setattr(fin_year, "_RECHECK_SECONDS", 3600.0)
    calls = {"config": 0, "files": 0}
    real_c, real_f = fin_year._config_module, fin_year._files
    monkeypatch.setattr(fin_year, "_config_module", lambda: calls.__setitem__("config", calls["config"] + 1) or real_c())
    monkeypatch.setattr(fin_year, "_files", lambda dirs: calls.__setitem__("files", calls["files"] + 1) or real_f(dirs))
    for i in range(1000):
        fin_year.start_year_of(date(2025, 1, 1) + timedelta(days=i % 300))
        fin_year.year_start(2025)
    assert calls["config"] <= 1 and calls["files"] <= 1


def test_h2_a_second_thread_asking_during_the_build_gets_the_right_date(data):
    import threading
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    entered, release = threading.Event(), threading.Event()
    real = fin_year._build
    first = []

    def slow(files):
        if not first:
            first.append(1)
            entered.set()
            assert release.wait(10)
        return real(files)

    fin_year._build = slow
    got = []
    t = threading.Thread(target=lambda: got.append(fin_year.year_start(2028)))
    try:
        t.start()
        assert entered.wait(10)
        assert fin_year.year_start(2028) == date(2028, 1, 1)          # not 1 April
        release.set()
        t.join(10)
    finally:
        fin_year._build = real
        release.set()
    assert got == [date(2028, 1, 1)]


def test_h3_a_file_that_cannot_be_read_for_one_look_is_read_again_at_the_next(data, monkeypatch):
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    import agents.yaml_cache as yc
    real = yc.load_yaml_file
    seen = []

    def once_locked(p):
        seen.append(1)
        if len(seen) == 1:
            raise PermissionError("locked for a moment")
        return real(p)

    monkeypatch.setattr(yc, "load_yaml_file", once_locked)
    with pytest.raises(YearRuleError):
        fin_year.year_start(2028)
    assert fin_year.year_start(2028) == date(2028, 1, 1)             # same time and size, read again


def test_h4_every_error_is_a_new_object_and_the_traceback_does_not_grow(data):
    import traceback
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    errs = []
    for _ in range(5):
        with pytest.raises(YearRuleError) as e:
            fin_year.year_start(2028)
        errs.append(e.value)
    assert len({id(x) for x in errs}) == 5
    assert len({len(traceback.extract_tb(x.__traceback__)) for x in errs}) == 1
    assert len({str(x) for x in errs}) == 1


def test_h5_start_year_of_text_shows_a_bad_file_but_still_answers_none_for_junk(data):
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    with pytest.raises(YearRuleError):
        fin_year.start_year_of_text("2025-06-01")
    assert fin_year.start_year_of_text("junk") is None                # NEGATIVE: not a rules problem
    with pytest.raises(YearRuleError):
        gnucash_accounts.fy_start_year_of("2025-06-01")


def test_a6_is_standard_and_moved_by_use_the_one_default_month(data):
    assert fin_year._DEFAULT_START_MONTH == 4
    assert fin_year.is_standard(2025) and fin_year.moved_by(2025) is None
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert not fin_year.is_standard(2027) and not fin_year.is_standard(2028)
    assert fin_year.moved_by(2027) == "the rules file for 2028-29"
    assert fin_year.is_standard(2026) and fin_year.moved_by(2026) is None


def test_check_raises_on_a_bad_file_and_is_silent_on_a_good_one(data):
    fin_year.check()
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    with pytest.raises(YearRuleError):
        fin_year.check()


# ---------------------------------------------------- the guard (section B) ---

def _guard_book(tmp_path):
    import gnc_book_fixture as fx
    return fx.write_book(tmp_path / "g13.gnucash", fx.standard_accounts([
        fx.account_xml("lic", "LIC Policy", "EXPENSE", "exp")]), [
        fx.txn_xml("LIC OLD", "2021-04-10", [(fx.HDFC1, -1000), ("lic", 1000)]),
        fx.txn_xml("LIC REFUND", "2021-05-10", [(fx.HDFC1, 1000), ("lic", -1000)]),
        fx.txn_xml("DINNER", "2025-06-10", [(fx.HDFC1, -500), ("dining", 500)])])


def test_h6_the_guard_with_a_bad_file_still_blocks_and_marks_nothing_dormant(data, tmp_path):
    book = _guard_book(tmp_path)
    good = gnucash_accounts.TargetGuard.from_book(book)
    assert good.activity_problem == ""
    assert good.dormant_reason("Expenses:LIC Policy", 2025)           # as before
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    g = gnucash_accounts.TargetGuard.from_book(book)                  # does not raise
    assert "tax_rules_TY2028-29.yaml" in g.activity_problem
    assert g.blocked_target_reason("Expenses:Household")              # placeholder
    assert g.blocked_target_reason("Expenses:Old:Dining")             # under a hidden parent
    assert g.blocked_target_reason("Expenses:Food:Dining") is None    # NEGATIVE: an active one is open
    assert g.dormant_reason("Expenses:LIC Policy", 2025) is None      # nothing is dormant
    # the accounts the caller already holds are used as they are
    accs = gnucash_accounts.load_accounts(book)
    g2 = gnucash_accounts.TargetGuard.from_book(book, accs)
    assert g2.activity_problem and g2.known


def test_h6_the_mappers_final_guard_with_a_bad_file(data, tmp_path):
    from agents.skill_gnucash_account_mapper import agent as m
    book = _guard_book(tmp_path)

    def rows():
        return [{"Date": "2025-06-01", "Description": "LIC", "Account": "Expenses:LIC Policy",
                 "Confidence": "high", "MatchReason": "r"},
                {"Date": "2025-06-01", "Description": "X", "Account": "Expenses:Household",
                 "Confidence": "high", "MatchReason": "r"}]

    r = rows()
    m._apply_target_guard(r, gnucash_accounts.TargetGuard.from_book(book))
    assert m._DORMANT_MARKER in r[0]["MatchReason"] and r[1]["Account"] == ""        # as before
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    guard = gnucash_accounts.TargetGuard.from_book(book)
    r = rows()
    assert m._apply_target_guard(r, guard) == 1                       # does not raise
    assert r[1]["Account"] == "" and r[1]["Confidence"] == "none"     # the block still works
    assert r[0]["Account"] == "Expenses:LIC Policy"
    assert m._DORMANT_MARKER not in r[0]["MatchReason"]               # NEGATIVE: nothing marked


def test_h6_the_mapper_says_once_that_the_dormant_marks_are_off(data, tmp_path, monkeypatch):
    import gnc_book_fixture as fx
    from agents.skill_gnucash_account_mapper import agent as m
    book = _guard_book(tmp_path)
    monkeypatch.chdir(tmp_path)
    said = []
    monkeypatch.setattr(m, "_emit_mapper_progress", lambda msg: said.append(msg))
    csv_in = fx.canonical_csv(tmp_path / "in.csv", [("2025-06-01", "LIC PREMIUM", 0, 1000)])
    m.run(book, csv_in, str(tmp_path / "out.csv"), bank_name="HDFC", gnucash_bank_account=fx.P_HDFC1)
    assert not [s for s in said if "looks dormant" in s]               # good files: no line
    said.clear()
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    m.run(book, csv_in, str(tmp_path / "out2.csv"), bank_name="HDFC", gnucash_bank_account=fx.P_HDFC1)
    lines = [s for s in said if "looks dormant" in s]
    assert len(lines) == 1 and "tax_rules_TY2028-29.yaml" in lines[0]


def test_h7_the_entities_screen_with_a_bad_file(data, tmp_path):
    from ui.tabs import itr_entities as ui_mod
    book = _guard_book(tmp_path)
    ui_mod._BOOK_CACHE.clear()
    books = {"2025-26": book}
    choices, note = ui_mod._account_choices(books)
    assert "Expenses:LIC Policy" not in choices                        # dormant, as before
    ui_mod._BOOK_CACHE.clear()                                         # a book read before the file went bad
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    choices, note = ui_mod._account_choices(books)
    assert "Expenses:Food:Dining" in choices and "Expenses:LIC Policy" in choices
    assert "Expenses:Household" not in choices and "Expenses:Old:Dining" not in choices   # NEGATIVE
    assert "tax_rules_TY2028-29.yaml" in note and "not marked" in note
    assert not ui_mod._BOOK_CACHE                                      # a read with a problem is not kept
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')            # repaired, no restart
    choices, note = ui_mod._account_choices(books)
    assert "Expenses:LIC Policy" not in choices and "Expenses:Food:Dining" in choices
    assert "tax_rules" not in note


# ----------------------------------------------------- year-end close texts ---

def _step4(tmp_path, monkeypatch, book_text, end, fy):
    import test_ye01_year_end_skill as Y
    from agents.skill_year_end_close import agent as A
    book = tmp_path / f"s4_{end}.gnucash"
    book.write_bytes(book_text)
    monkeypatch.setattr(A, "_guard_locks", lambda *a: None)
    monkeypatch.setattr(A, "_new_book", lambda c: book)
    c = SimpleNamespace(end=end, fy=fy, gnc_dir="", next_gnc_dir="")
    return A.step4(c, {"steps": {"2": {"passed": True}}}), Y


def test_h8_step_4_names_the_closing_day_with_its_year(data, tmp_path, monkeypatch):
    import test_ye01_year_end_skill as Y
    ok = Y.make_book()
    reply, _ = _step4(tmp_path, monkeypatch, ok, 2026, "2025-26")
    assert "all zero at 31 March 2026." in reply and "dated 31 March 2026:" in reply
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    moved = _closed_book(tmp_path, "2027-12-31", "2027-06-01").read_bytes()
    reply, _ = _step4(tmp_path, monkeypatch, moved, 2028, "2027-28")
    assert "all zero at 31 December 2027." in reply and "dated 31 December 2027:" in reply
    assert "2028" not in reply.replace("2027-28", "")                  # NEGATIVE: not the end year
    reply, _ = _step4(tmp_path, monkeypatch, Y.OPEN_BOOK, 2028, "2027-28")
    assert "Run the 31 December close" in reply and "31 March" not in reply


def test_h9_the_closing_check_failure_texts_follow_the_year(data, tmp_path):
    import test_ye01_year_end_skill as Y
    from agents.skill_year_end_close import closing_check
    book = tmp_path / "open.gnucash"
    book.write_bytes(Y.OPEN_BOOK)
    res = closing_check.check_closed(book, 2026)
    assert res.failed == ["(a) Income accounts are not zero at 31 March",
                          "(a) Expense accounts are not zero at 31 March",
                          "(b) no closing entries dated 31 March"]
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    res = closing_check.check_closed(book, 2028)
    assert res.failed == ["(a) Income accounts are not zero at 31 December",
                          "(a) Expense accounts are not zero at 31 December",
                          "(b) no closing entries dated 31 December"]


# ------------------------------------------------- partner, cards, picker ---

def _intake_folders():
    import tempfile
    return sorted(p.name for p in Path(tempfile.gettempdir()).glob("pask-intake-*"))


def test_h10_partner_run_and_check_my_files_with_a_bad_file_leave_no_folder(data, tmp_path):
    from agents.skill_partner_comp_recon import agent as A
    docs = tmp_path / "docs"
    docs.mkdir()
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    before = _intake_folders()
    reply = A.run(entity="E", firm_documents=str(docs), financial_year="2025-26",
                  output_path=str(tmp_path / "p.xlsx"))
    assert str(reply).startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in str(reply)
    checked = A.check_documents({"firm_documents": str(docs), "fy": "2025-26"})
    assert checked.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in checked
    assert _intake_folders() == before
    assert not (tmp_path / "p.xlsx").exists()
    # NEGATIVE: with a good file the same check is not turned into a rules error
    data("tax_rules_TY2028-29.yaml", "2028-29", '"01-01"')
    assert "tax_rules_TY2028-29.yaml" not in A.check_documents({"firm_documents": str(docs), "fy": "2025-26"})
    assert _intake_folders() == before


def test_h11_card_spends_with_a_custom_range_and_a_bad_file_stop_with_error(data, tmp_path):
    from agents.skill_cc_spend_booking import agent as A
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    reply = A.run(str(tmp_path), "E", str(tmp_path / "b.gnucash"), str(tmp_path / "o.xlsx"),
                  period=period_picker.CUSTOM_OPTION, custom_start="2025-04-01", custom_end="2025-06-30")
    text = str(getattr(reply, "text", reply))
    assert text.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in text
    assert not (tmp_path / "o.xlsx").exists()


@pytest.mark.parametrize("text", ["FY 2025-26 Q04", "FY 2025-26 Q004", "FY 2025-26 Q0", "FY 2025-26 Q5", "FY 2025-26 Q10"])
def test_h12_quarter_names_main_refuses_are_refused(data, text):
    with pytest.raises(ValueError):
        period_picker.resolve_period(text, "", "")
    assert period_picker.resolve_period("FY 2025-26 Q4", "", "")[2] == "FY 2025-26 Q4"


# ============================================================== part 2 ===
# The tax workbook and the Advance Tax screen stop for a year that is not
# standard; the 26AS journal follows the rule; the rest of the workbook's
# scripts only state a year's own first or last day.

STOP_2028 = ("Stopped. FY 2028-29 does not run from 1 April to 31 March (moved by the rules file for 2028-29). "
             "Its instalment dates and interest rules are not known.")
STOP_2027 = STOP_2028.replace("2028-29 does", "2027-28 does")


def test_p2_stop_text(example):
    assert fin_year.stop_text(2028) == STOP_2028
    assert fin_year.stop_text(2027) == STOP_2027
    assert fin_year.stop_text(2029).startswith("Stopped. FY 2029-30 does not run")   # calendar 2029
    assert fin_year.stop_text(2026) is None and fin_year.stop_text(2025) is None      # NEGATIVE: standard years


def test_p2_stop_text_is_none_for_every_year_with_the_shipped_rules(data):
    assert all(fin_year.stop_text(y) is None for y in range(2020, 2036))


def _stub_lines(path):
    from openpyxl import load_workbook
    ws = load_workbook(path).active
    return [c.value for c in ws["A"] if c.value is not None]


@pytest.mark.parametrize("ay,stop", [("2027-28", STOP_2027), ("2028-29", STOP_2028)])
def test_p2_the_tax_workbook_stops_for_a_moved_year(example, tmp_path, ay, stop):
    from agents.skill_itr_workbook import agent as itr
    out = tmp_path / "wb.xlsx"
    reply = itr.run(str(out), entities_path=str(tmp_path / "none.yaml"), ay=ay)
    assert reply == stop + " Nothing was built."
    assert reply.startswith("Stopped. ")
    lines = _stub_lines(out)
    assert lines[1:] == [reply]                      # the stub holds only that message (after its title)


def test_p2_the_tax_workbook_goes_on_for_a_standard_year_with_a_moved_year_after_it(example, tmp_path):
    from agents.skill_itr_workbook import agent as itr
    out = tmp_path / "wb.xlsx"
    reply = itr.run(str(out), entities_path=str(tmp_path / "none.yaml"), ay="2026-27")
    assert not reply.startswith("Stopped. ") and "does not run from" not in reply   # NEGATIVE
    assert "Register the book" in reply                                            # it got to the book step


def test_p2_the_tax_workbook_answers_a_bad_rules_file_with_error_and_a_stub(data, tmp_path):
    from agents.skill_itr_workbook import agent as itr
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    out = tmp_path / "wb.xlsx"
    reply = itr.run(str(out), entities_path=str(tmp_path / "none.yaml"), ay="2025-26")
    assert reply.startswith("ERROR: ") and "tax_rules_TY2028-29.yaml" in reply and reply.endswith("Nothing was built.")
    assert _stub_lines(out)[1:] == [reply]


# ---------------------------------------------------- the Advance Tax screen ---

def _tree_of(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*") if p.is_file())


def _screen(tmp_path):
    from ui.tabs import advance_tax as at
    return at


def _form(at, fy):
    f = list(at._blank_form())
    f[0], f[1] = "SYN Entity", fy
    return f


@pytest.mark.parametrize("fy,stop", [("2027-28", STOP_2027), ("2028-29", STOP_2028)])
def test_p2_the_advance_tax_handlers_stop_for_a_moved_year(example, tmp_path, fy, stop):
    at = _screen(tmp_path)
    before = _tree_of(tmp_path)
    msg = stop + " Nothing was written."
    reply = at._handle_compute(*_form(at, fy))
    assert reply[0] == msg and reply[2] == ""
    assert at._handle_find_oneoff("SYN Entity", fy, 3, 5)[1] == msg
    assert at._handle_fill_from_book("SYN Entity", fy)[0] == msg
    assert at._handle_prefill_from_book(fy, "new", "Individual", "SYN Entity")[-1] == msg
    last = at._handle_fetch_last_year(None, "SYN Entity", fy, "new")
    assert last[-1].startswith(f"Stopped. FY ") and last[-1].endswith("Nothing was written.")
    assert _tree_of(tmp_path) == before                                    # no file appears
    for item in reply[:1] + last[:-1]:
        assert not isinstance(item, (int, float)) or item == 0


def test_p2_the_advance_tax_handlers_do_not_stop_for_a_standard_year(example, tmp_path):
    at = _screen(tmp_path)
    msgs = [at._handle_compute(*_form(at, "2026-27"))[0],
            str(at._handle_find_oneoff("SYN Entity", "2026-27", 3, 5)[1]),
            at._handle_fill_from_book("SYN Entity", "2026-27")[0],
            at._handle_prefill_from_book("2026-27", "new", "Individual", "SYN Entity")[-1],
            at._handle_fetch_last_year(None, "SYN Entity", "2026-27", "new")[-1]]
    assert all("does not run from" not in str(m) for m in msgs)            # NEGATIVE


def test_p2_the_advance_tax_handlers_answer_a_bad_rules_file_with_the_message(data, tmp_path):
    at = _screen(tmp_path)
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    for text in (at._handle_compute(*_form(at, "2025-26"))[0],
                 at._handle_fill_from_book("SYN Entity", "2025-26")[0],
                 at._handle_fetch_last_year(None, "SYN Entity", "2025-26", "new")[-1]):
        assert "tax_rules_TY2028-29.yaml" in text and text.endswith("Nothing was written.")


def test_p2_the_screen_still_opens_and_lists_years_with_a_bad_file(data, tmp_path):
    at = _screen(tmp_path)
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    assert at._blank_form()[1] == ""
    assert period_picker.default_financial_year(date(2026, 5, 1)) == "2025-26"


# ------------------------------------------------ the rest of the workbook ---

def test_p2_quarters_as_today_and_follow_the_example(data, example, tmp_path):
    _paths.ensure_scripts("skill_itr_workbook")
    import quarters
    # as today (2026-27 is standard even with the example file for 2028-29)
    assert [quarters.bucket_index(d, 2026) for d in (date(2026, 6, 15), date(2026, 6, 16), date(2026, 12, 15),
                                                     date(2027, 3, 15), date(2027, 3, 16), date(2027, 3, 31))] == [0, 1, 2, 3, 4, 4]
    thresholds_end = date(2027, 3, 31)
    assert fin_year.year_end(2026) == thresholds_end


def _book_with(txn_date, sign=1):
    from fractions import Fraction
    acct = SimpleNamespace(type="INCOME", name="Interest")
    sp = SimpleNamespace(account_guid="a1", value=Fraction(-1000 * sign))
    t = SimpleNamespace(guid="t1", description="syn", date_posted=txn_date, splits=[sp])
    return SimpleNamespace(transactions=[t], accounts={"a1": acct})


def test_p2_the_last_day_gross_up_flag_as_today(data):
    _paths.ensure_scripts("skill_itr_workbook")
    import quarters
    r = quarters.bucket_receipts(_book_with(date(2026, 3, 31)), {"a1"}, "2025-26")
    assert [f["date"] for f in r.gross_up_flags] == ["2026-03-31"] and r.buckets[4] == 1000.0
    r = quarters.bucket_receipts(_book_with(date(2026, 3, 30)), {"a1"}, "2025-26")
    assert r.gross_up_flags == []                                   # NEGATIVE: not the last day


def test_p2_the_last_day_gross_up_flag_follows_the_example(example):
    _paths.ensure_scripts("skill_itr_workbook")
    import quarters
    r = quarters.bucket_receipts(_book_with(date(2027, 12, 31)), {"a1"}, "2027-28")
    assert [f["date"] for f in r.gross_up_flags] == ["2027-12-31"]
    r = quarters.bucket_receipts(_book_with(date(2027, 3, 31)), {"a1"}, "2026-27")
    assert [f["date"] for f in r.gross_up_flags] == ["2027-03-31"]  # a standard year, as today
    r = quarters.bucket_receipts(_book_with(date(2027, 3, 31)), {"a1"}, "2027-28")
    assert r.gross_up_flags == [] and r.total == 0.0                # NEGATIVE: before that year began


def _as26_txn(d):
    return SimpleNamespace(txn_date=d, section="194A", amount=500.0, deductor_name="SYN", tan="SYNT00000A")


def test_p2_as26_buckets_flag_the_years_last_day(data, example):
    _paths.ensure_scripts("skill_itr_workbook")
    import quarters
    secs = {"interest": ["194A"]}
    r = quarters.bucket_as26_transactions([_as26_txn(date(2026, 3, 31))], "2025-26", "interest", secs)
    assert [f["date"] for f in r.gross_up_flags] == ["2026-03-31"]
    r = quarters.bucket_as26_transactions([_as26_txn(date(2027, 12, 31))], "2027-28", "interest", secs)
    assert [f["date"] for f in r.gross_up_flags] == ["2027-12-31"]
    r = quarters.bucket_as26_transactions([_as26_txn(date(2027, 12, 30))], "2027-28", "interest", secs)
    assert r.gross_up_flags == []


def _close(d):
    sp = [SimpleNamespace(account_guid="i"), SimpleNamespace(account_guid="e")]
    book = SimpleNamespace(accounts={"i": SimpleNamespace(type="INCOME"), "e": SimpleNamespace(type="EQUITY")})
    return SimpleNamespace(date_posted=d, splits=sp), book


def test_p2_later_book_close_check_as_today(data):
    _paths.ensure_scripts("skill_itr_workbook")
    import later_book
    assert later_book.looks_like_close(*_close(date(2026, 3, 31)))
    assert later_book.looks_like_close(*_close(date(2027, 3, 31)))
    assert not later_book.looks_like_close(*_close(date(2026, 3, 30)))      # NEGATIVE
    assert not later_book.looks_like_close(*_close(date(2027, 12, 31)))     # NEGATIVE: not a year end here


def test_p2_later_book_close_check_follows_the_example(example):
    _paths.ensure_scripts("skill_itr_workbook")
    import later_book
    assert later_book.looks_like_close(*_close(date(2027, 12, 31)))        # the close of 2027-28
    assert later_book.looks_like_close(*_close(date(2027, 3, 31)))         # 2026-27, as today
    assert not later_book.looks_like_close(*_close(date(2027, 12, 30)))
    assert not later_book.looks_like_close(*_close(date(2028, 3, 31)))     # inside the calendar year 2028-29


class _Reached(Exception):
    pass


def _fy_end_given_to_the_rules_sheet(monkeypatch, tmp_path, year_key):
    _paths.ensure_scripts("skill_itr_workbook")
    import write_workbook as ww
    seen = []

    def stop(wb, rules, user_rules, status, dob, fy_end, **kw):
        seen.append(fy_end)
        raise _Reached

    monkeypatch.setattr(ww, "write_rules_sheet", stop)
    entity = SimpleNamespace(status="Individual", dob="", residency="Resident")
    with pytest.raises(_Reached):
        ww.write_workbook(str(tmp_path / "w.xlsx"), None, None, None, [], entity, "new", year_key, None,
                          [], [], [], [], "", "", {})
    return seen[0]


def test_p2_write_workbook_gives_the_years_last_day(data, monkeypatch, tmp_path):
    assert _fy_end_given_to_the_rules_sheet(monkeypatch, tmp_path, "2025-26") == date(2026, 3, 31)
    assert _fy_end_given_to_the_rules_sheet(monkeypatch, tmp_path, "2024-25") == date(2025, 3, 31)


def test_p2_write_workbook_follows_the_example(example, monkeypatch, tmp_path):
    assert _fy_end_given_to_the_rules_sheet(monkeypatch, tmp_path, "2026-27") == date(2027, 3, 31)
    assert _fy_end_given_to_the_rules_sheet(monkeypatch, tmp_path, "2027-28") == date(2027, 12, 31)


# --------------------------------------------------------- the 26AS journal ---

def _journal_child(tmp_path, fy, env_extra=None, cwd=None, drop=("PA_SKILLS_CONFIG",)):
    import os
    from tests.test_tds19_journal_year import SCRIPT, Z1, write_statement
    from tests.test_tds18_already_posted import _book as syn_book
    work = tmp_path / f"j_{fy}_{abs(hash(str(cwd)))}"
    work.mkdir()
    x = write_statement(work / "x.xlsx", {"Part I": [Z1]}, {"Part I": fy})
    book = syn_book(work / "b.gnucash")
    out = work / "out.csv"
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), str(x), str(book), str(out)],
                       capture_output=True, text=True, cwd=str(cwd or work), env=env, timeout=300)
    return r, out


def _journal_dates_and_prefixes(out):
    import csv
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    return {r["Date"] for r in rows}, {r["Transaction ID"].split("-")[0] for r in rows}


@pytest.mark.parametrize("fy,date_text,prefix", [("2028-29", "2028-12-31", "2829"),
                                                  ("2027-28", "2027-12-31", "2728"),
                                                  ("2025-26", "2026-03-31", "2526")])
def test_p2_the_26as_journal_child_with_the_settings_variable(example, data, tmp_path, fy, date_text, prefix):
    r, out = _journal_child(tmp_path, fy, env_extra={"PA_SKILLS_CONFIG": str(data.cfg)})
    assert r.returncode == 0, r.stderr
    assert _journal_dates_and_prefixes(out) == ({date_text}, {prefix})


@pytest.mark.parametrize("fy,date_text,prefix", [("2028-29", "2028-12-31", "2829"),
                                                  ("2027-28", "2027-12-31", "2728"),
                                                  ("2025-26", "2026-03-31", "2526")])
def test_p2_the_26as_journal_child_started_inside_the_data_folder(example, data, tmp_path, fy, date_text, prefix):
    r, out = _journal_child(tmp_path, fy, cwd=data.cfg.parent.parent)    # the launcher starts the app in Data
    assert r.returncode == 0, r.stderr
    assert _journal_dates_and_prefixes(out) == ({date_text}, {prefix})


def test_p2_the_26as_journal_child_in_an_empty_folder_uses_the_shipped_rules(example, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r, out = _journal_child(tmp_path, "2028-29", cwd=empty)
    assert r.returncode == 0, r.stderr
    assert _journal_dates_and_prefixes(out) == ({"2029-03-31"}, {"2829"})     # 31 March, as shipped


def test_p2_the_26as_journal_child_with_a_bad_rules_file_prints_only_the_message(data, tmp_path):
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    r, out = _journal_child(tmp_path, "2025-26", env_extra={"PA_SKILLS_CONFIG": str(data.cfg)})
    assert r.returncode == 2
    assert "tax_rules_TY2028-29.yaml" in r.stderr and "Traceback" not in r.stderr
    assert not out.exists() and [p.name for p in out.parent.iterdir() if p.suffix == ".csv"] == []


def test_p2_the_26as_journal_prefix_comes_from_the_years_name(example):
    from tests.test_tds_journal_fixes import m
    assert m.fy_prefix("2028-29") == "2829" and m.fy_prefix("2027-28") == "2728"
    assert m.fy_prefix("2025-26") == "2526"
    assert m.journal_date("2028-29") == "2028-12-31"
    assert m._fy_bounds("2025-27") is None and m._fy_bounds("junk") is None      # NEGATIVE: still no year

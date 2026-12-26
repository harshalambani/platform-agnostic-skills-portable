"""
AUD-24: Advance Tax refuses an "As of" date outside the chosen year, and the box no longer keeps the
date on which the app was started. Also the screen's warning for a marked closing entry dated another
day of the year (AUD-25).

Synthetic data only; the clock is pinned through the screen's own _today().
"""
from __future__ import annotations

from datetime import date

import gradio as gr
import pytest

import advance_tax as adv_script  # noqa: E402
import fixture_gen as fg  # noqa: E402
import rules as rules_engine  # noqa: E402
from test_itr35_closed_book import KEY, PRIOR, _last_year, _prefill, screen  # noqa: E402,F401
from tests.test_leg13_fin_year import BAD, STOP_2027, data, example  # noqa: E402,F401
from ui.tabs import advance_tax as ui_mod  # noqa: E402

RUNNING = "2026-27"            # runs from 1 Apr 2026 to 31 Mar 2027
TODAY = date(2026, 12, 26)
AS_OF = ui_mod._FORM_FIELDS.index("as_of")
METHODS = ["run_rate", "last_year"]


@pytest.fixture()
def clock(monkeypatch):
    """Pins the screen's today; call the result to move it."""
    def pin(day: date):
        monkeypatch.setattr(ui_mod, "_today", lambda: day)

    pin(TODAY)
    return pin


@pytest.fixture()
def data_root(tmp_path, monkeypatch, clock):
    root = tmp_path / "Data"
    (root / "outputs").mkdir(parents=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: root / "outputs")
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: root / "outputs" / "_staging")
    return root


def _values(as_of: str, fy: str = RUNNING, method: str = "run_rate") -> tuple:
    d = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    d.update(entity_name="SYN Entity", fy=fy, as_of=as_of, method=method, salary_actual=900000.0)
    return tuple(d[f] for f in ui_mod._FORM_FIELDS)


def _files(root) -> list:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


BEFORE = ("'As of' date 31 Mar 2026 is before FY 2026-27 starts (1 Apr 2026). "
          "Enter a date inside the year.")
AFTER = ("'As of' date 1 Apr 2027 is after FY 2026-27 ends (31 Mar 2027), and that year is not over yet. "
         "Enter a date inside the year.")


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("day, message", [("2026-03-31", BEFORE), ("2027-04-01", AFTER)],
                         ids=["before", "after"])
def test_a_date_outside_a_running_year_is_refused(data_root, method, day, message):
    values = _values(day, method=method)
    reply, download, path = ui_mod._handle_compute(*values)
    assert reply == "Error(s):\n- " + message
    assert path == "" and download["interactive"] is False
    assert ui_mod._handle_save("SYN-OUT", *values) == reply
    assert _files(data_root) == []                               # no workbook, no estimate


@pytest.mark.parametrize("day", ["2026-04-01", "2027-03-31", "2027-02-10"],
                         ids=["first-day", "last-day", "future-inside"])
@pytest.mark.parametrize("method", METHODS)
def test_a_date_inside_the_year_is_accepted(data_root, method, day):                               # NEGATIVE
    input_data, errors = ui_mod._form_to_input(*_values(day, method=method))
    assert errors == [] and input_data.as_of == date.fromisoformat(day)


def test_the_last_day_of_the_year_counts_as_still_running(data_root, clock):
    clock(date(2027, 3, 31))
    assert ui_mod._form_to_input(*_values("2027-04-01"))[1] == [AFTER]


@pytest.mark.parametrize("day", ["2025-04-01", "2026-12-26"], ids=["day-after", "today"])
def test_a_date_after_a_year_that_is_over_gives_the_last_day_figures(data_root, day):              # NEGATIVE
    def liability(as_of):
        reply = ui_mod._handle_compute(*_values(as_of, fy=PRIOR))[0]
        assert reply.startswith("### Done")
        return [ln for ln in reply.splitlines() if "tax liability" in ln or "Full-year TDS" in ln]

    assert liability(day) == liability("2025-03-31")


def test_an_empty_box_counts_as_today_and_is_checked(data_root):
    input_data, errors = ui_mod._form_to_input(*_values(""))
    assert errors == [] and input_data.as_of == TODAY
    assert ui_mod._form_to_input(*_values("", fy="2027-28"))[0] is None


def test_the_core_refuses_a_date_before_the_year():
    rules = rules_engine.load_rules([rules_engine.canonical_rules_dir()], RUNNING)

    def build(day):
        return adv_script.build_estimate(
            adv_script.EstimateInput(entity_name="SYN Entity", fy=RUNNING, regime="new",
                                     status="Individual", as_of=day), rules)

    with pytest.raises(ValueError, match="is before FY 2026-27 starts"):
        build(date(2026, 3, 31))
    assert build(date(2026, 4, 1)).factor == 364
    early = adv_script.EstimateInput(entity_name="SYN", fy=RUNNING, regime="new", status="Individual",
                                     as_of=date(2025, 12, 1))
    assert early.day_factor() == 485                             # day_factor itself is unchanged


def test_a_saved_estimate_with_an_early_date_loads_as_saved_and_is_refused(data_root):
    good, errors = ui_mod._form_to_input(*_values("2026-05-01"))
    assert errors == []
    good.as_of = date(2025, 5, 1)                                # as an older version could save it
    adv_script.save_estimate("SYN-EARLY", good, data_root=str(data_root))
    *form, msg, own = ui_mod._handle_load_for_box("SYN-EARLY", TODAY.isoformat())
    assert msg.startswith("Loaded estimate") and form[AS_OF] == "2025-05-01" and own is None
    form[0] = "SYN Entity"
    reply = ui_mod._handle_compute(*form)[0]
    assert "'As of' date 1 May 2025 is before FY 2026-27 starts" in reply


# ------------------------------------------- a year that cannot be used ---

def _screen_in(tmp_path, monkeypatch) -> object:
    root = tmp_path / "leg13" / "Data"
    (root / "outputs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: root / "outputs")
    return root


def _save_and_compute(root, fy):
    before = _files(root)
    values = _values(TODAY.isoformat(), fy=fy)
    assert ui_mod._handle_save("SYN-STOP", *values).startswith("Saved to")
    assert _files(root) == sorted(before + [str(_saved(root).relative_to(root))])
    saved = _files(root)
    reply, download, path = ui_mod._handle_compute(*values)
    assert path == "" and download["interactive"] is False
    assert _files(root) == saved                                 # Compute wrote nothing
    return reply


def _saved(root):
    return root / "advance_tax" / "SYN-STOP.json"


def test_in_a_stopped_year_save_works_and_compute_says_why(example, tmp_path, monkeypatch, clock):
    root = _screen_in(tmp_path, monkeypatch)
    assert _save_and_compute(root, "2027-28") == STOP_2027 + " Nothing was written."


def test_with_a_bad_rules_file_save_works_and_compute_says_why(data, tmp_path, monkeypatch, clock):
    root = _screen_in(tmp_path, monkeypatch)
    data("tax_rules_TY2028-29.yaml", "2028-29", BAD)
    reply = _save_and_compute(root, "2025-26")
    assert "tax_rules_TY2028-29.yaml" in reply and reply.endswith("Nothing was written.")
    assert not reply.startswith("Error(s)")


# ---------------------------------------------------------------- the box ---

def test_the_box_follows_the_clock_only_while_it_holds_the_apps_own_date(data_root, clock):
    own = ui_mod._blank_form()[AS_OF]
    assert own == TODAY.isoformat()
    clock(date(2026, 12, 27))
    assert ui_mod._handle_as_of_refresh(own, own) == ("2026-12-27", "2026-12-27")
    assert ui_mod._handle_as_of_refresh("2026-09-30", own) == (gr.update(), own)          # typed
    assert ui_mod._handle_as_of_refresh(own, None) == (gr.update(), None)                 # not the app's


def test_a_loaded_date_stays_and_a_new_estimate_follows_the_clock_again(data_root, clock):
    good, _errors = ui_mod._form_to_input(*_values(TODAY.isoformat()))
    adv_script.save_estimate("SYN-KEEP", good, data_root=str(data_root))
    *form, _msg, own = ui_mod._handle_load_for_box("SYN-KEEP", TODAY.isoformat())
    clock(date(2026, 12, 27))
    assert ui_mod._handle_as_of_refresh(form[AS_OF], own) == (gr.update(), None)
    *form, _msg, own = ui_mod._handle_load_for_box("", own)
    assert form[AS_OF] == own == "2026-12-27"
    clock(date(2026, 12, 28))
    assert ui_mod._handle_as_of_refresh(form[AS_OF], own) == ("2026-12-28", "2026-12-28")


def test_a_date_from_prefill_stays_and_a_failed_prefill_changes_nothing(screen):
    screen(fg.build_closing_book(final_close="none"))
    *form, _msg, own = ui_mod._handle_prefill_for_box(PRIOR, "new", "Individual", KEY, None, "2026-12-18")
    assert isinstance(form[AS_OF], str) and own is None
    *_form, _msg, own = ui_mod._handle_prefill_for_box("", "new", "Individual", KEY, None, "2026-12-18")
    assert own == "2026-12-18"


def test_opening_the_tab_refreshes_the_box(clock):
    with gr.Blocks() as demo:
        with gr.Tab("Advance Tax") as tab:
            ui_mod.render(container_tab=tab)
    [event] = [f for f in demo.fns.values() if f.fn is ui_mod._handle_as_of_refresh]
    assert [(t[0], t[1]) for t in event.targets] == [(tab._id, "select")]
    box, state = event.inputs
    assert box.label == "As of (YYYY-MM-DD)" and isinstance(state, gr.State)
    assert list(event.outputs) == [box, state]
    assert box.value == state.value == TODAY.isoformat()


# ------------------------------------------- a close dated another day ---

OTHER_DAY = (
    "WARNING: 1 year-end closing entry is dated 30 Mar 2025 and not 31 Mar 2025, so it was kept. The "
    "figures below read too low or zero: use last year's filed return instead, or set the entry's date "
    "to 31 Mar 2025 in GnuCash."
)
READERS = [pytest.param(_last_year, "interest_ly", id="last-year"),
           pytest.param(_prefill, "interest_actual", id="prefill")]


@pytest.mark.parametrize("read, field", READERS)
def test_a_marked_close_of_another_day_is_kept_and_warned_about(screen, read, field):
    screen(fg.build_closing_book(final_close="marked", final_close_on="2025-03-30"))
    values, text = read()
    assert values[field] == 0
    assert text.splitlines()[0] == OTHER_DAY


@pytest.mark.parametrize("read, field", READERS)
def test_both_warnings_show_and_the_other_day_one_comes_first(screen, read, field):
    by_hand = fg._gnc_txn(fg._guid("c-t7"), "2025-03-31", "Closing entry", [
        fg._gnc_split(fg._guid("c-t7-d"), 10.0, 10.0, fg._guid("c-fees")),
        fg._gnc_split(fg._guid("c-t7-c"), -10.0, -10.0, fg._guid("c-capital")),
    ])
    screen(fg.build_closing_book(final_close="marked", final_close_on="2025-03-30")
           .replace("</gnc:book>", by_hand + "</gnc:book>"))
    _values_, text = read()
    lines = text.splitlines()
    assert lines[0] == OTHER_DAY
    assert lines[2].startswith("WARNING: 1 entry dated 31-03-2025 looks like a year-end close")


@pytest.mark.parametrize("read, field", READERS)
@pytest.mark.parametrize("kwargs", [{"final_close": "marked"}, {"final_close": "none"},
                                    {"final_close": "none", "earlier_close": "marked"}],
                         ids=["last-day", "open", "earlier-year"])
def test_no_other_day_warning_otherwise(screen, read, field, kwargs):                              # NEGATIVE
    screen(fg.build_closing_book(**kwargs))
    values, text = read()
    assert values[field] == 5000
    assert "and not 31 Mar 2025" not in text

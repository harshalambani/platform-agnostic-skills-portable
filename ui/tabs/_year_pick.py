"""UI-58: the shared year drop-down.

Every year box in the app is built here from ONE list (``agents.period_picker.fy_choices``):
the current Indian FY, the 3 before it and the 2 after it, then "Other (type a year)".
Choosing Other shows a small text box that accepts only YYYY-YY with consecutive years
(2027-28). A good year is put into the drop-down itself, so the drop-down always holds the
real value the run reads; until then it holds "Other (type a year)" and the run refuses it.
"""
from __future__ import annotations

from datetime import date

import gradio as gr

from agents import period_picker as _pp

OTHER = _pp.OTHER_FY_OPTION

# options_from keys that mean "a year list", with how each is built.
#   prefix  - put in front of every year ("FY 2025-26" versus "2025-26")
#   default - 0 = the current FY, -1 = the FY before it (Year-End Close closes last year)
FY_SOURCES = {
    "fy_years": {"prefix": "", "default": 0},
    "fy_years_closed": {"prefix": "", "default": -1},
    "intercompany_periods": {"prefix": "FY ", "default": None},
}

AUTO_OPTION = "Auto (detect FY from filenames)"
_CUSTOM_PERIOD = _pp.CUSTOM_OPTION


def _calendar_years(today) -> list[str]:
    y = (today or date.today()).year
    return [f"Calendar Year {y - 1}", f"Calendar Year {y}"]


def source_choices(key: str, today=None) -> list[str]:
    """The drop-down entries for an ``options_from`` year source, in order."""
    spec = FY_SOURCES[key]
    years = _pp.fy_choices(today, spec["prefix"])
    if key == "intercompany_periods":
        # Auto stays first; the year list (with Other last in it) follows; then the
        # calendar years and the custom range as before.
        return [AUTO_OPTION, *years, *_calendar_years(today), _CUSTOM_PERIOD]
    return years


def source_default(key: str, today=None) -> str:
    spec = FY_SOURCES[key]
    if spec["default"] is None:
        return source_choices(key, today)[0]
    cur = int(_pp.current_financial_year(today)[:4]) + spec["default"]
    return f"{spec['prefix']}{cur}-{(cur + 1) % 100:02d}"


def source_pairs(key: str, today=None) -> list[tuple[str, str]]:
    """(label, value) pairs for ``_generic._resolve_options_from``."""
    return [(c, c) for c in source_choices(key, today)]


def check_chosen(value) -> str | None:
    """An error line when the box still says "Other (type a year)", else None."""
    if str(value or "").strip() == OTHER:
        return "type the year in the box that appeared, as YYYY-YY (e.g. 2027-28), then press Enter"
    return None


def other_pick(v):
    """After a pick: the "Other" box shows only while "Other (type a year)" is picked."""
    return gr.update(visible=v == OTHER, value=""), gr.update(visible=False, value="")


def other_type(text, current_value, current_choices, prefix=""):
    """The typed year: a good one goes into the drop-down itself (added to its list, just before
    "Other"); a bad one leaves the drop-down on "Other" and says why."""
    if current_value != OTHER:      # a blur after a good year or after another pick: nothing to do
        return gr.update(), gr.update(), gr.update()
    try:
        year = _pp.validate_other_fy(text)
    except ValueError as e:
        return gr.update(), gr.update(), gr.update(value=str(e), visible=True)
    typed = f"{prefix}{year}"
    listed = list(current_choices)
    if typed not in listed:
        listed.insert(listed.index(OTHER), typed)
    return gr.update(choices=listed, value=typed), gr.update(visible=False), gr.update(value="", visible=False)


def year_dropdown(label: str, source: str = "fy_years", *, value=None, scale: int = 5,
                  interactive: bool = True, today=None, **kwargs):
    """A year drop-down plus its "Other" box, wired. Returns the drop-down; the typed year
    goes into the drop-down, so callers read one component. Must be called inside a Blocks.
    The pick and typed-year events are kept on ``dd.year_events`` so a caller can chain on them."""
    spec = FY_SOURCES[source]
    prefix = spec["prefix"]
    choices = source_choices(source, today)
    start = value if value is not None else source_default(source, today)
    dd = gr.Dropdown(label=label, choices=choices, value=start, allow_custom_value=False,
                     interactive=interactive, scale=scale, **kwargs)
    other_box = gr.Textbox(label="Type the year (YYYY-YY, e.g. 2027-28)",
                           placeholder="2027-28", visible=False, interactive=True)
    note = gr.Markdown(visible=False)

    picked = dd.input(other_pick, inputs=[dd], outputs=[other_box, note])
    typed = [ev(lambda t, v, c, _p=prefix: other_type(t, v, c, _p),
                inputs=[other_box, dd, gr.State(choices)], outputs=[dd, other_box, note])
             for ev in (other_box.submit, other_box.blur)]
    dd.year_events = (picked, *typed)
    return dd

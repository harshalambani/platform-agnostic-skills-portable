"""ui/tabs/year_end.py -- YE-04: the Year-End Close screen as a step checklist.

Part 1 (steps 1 and 2), then "You" (close the books in GnuCash, then press the
check button: step 4), then Part 2 (step 5, the clean-up list). The screen is wiring and display only: every step is still run
by agents.skill_year_end_close (``run``), with all its guards, and the status and
badges are read from the run state that agent already saves per entity and year
(see ui/_year_end_view.py). Reset clears the result panel only; the saved run
state is never cleared from here.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import gradio as gr

from .. import _config
from .. import _help
from .. import _runhistory
from .. import _year_end_view as view
from . import _generic
from . import _year_pick

if TYPE_CHECKING:
    from agents.registry import SkillInfo

SKILL_NAME = "year_end_close"


def _paths():
    root = _config.data_root_dir()
    return (str(root / "itr" / "entities.yaml"), str(root / "settings" / "config.yaml"),
            str(root / "year_end"))


def load_state(entity: str, fy: str) -> dict:
    """The saved run state of one entity and year (empty when none)."""
    from agents.skill_year_end_close import agent as ye
    return ye.load_state(_paths()[2], entity, fy)


def fy_choices() -> list[tuple[str, str]]:
    return [(c if c == _year_pick.OTHER else view.fy_label(c), c)
            for c in _year_pick.source_choices("fy_years_closed")]


def _inside(base: str, name: str) -> str | None:
    """The real path of `name` under `base`, or None if it would leave `base`."""
    root = os.path.realpath(base)
    full = os.path.realpath(os.path.join(root, name))
    return full if full.startswith(root + os.sep) else None


def _report_path(entity: str, fy: str, part: str) -> Path | None:
    """The report file for one entity, year and part, always inside the outputs folder."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", entity)
    full = _inside(str(_config.output_dir()), f"{safe}_{fy}_{part}_Year-End-Close.md")
    return Path(full) if full else None


def _stage_download(path) -> str | None:
    """Copy a file into the download staging folder, only if it is inside outputs."""
    try:
        full = _inside(str(_config.output_dir()), os.path.relpath(os.path.realpath(str(path)),
                                                                   os.path.realpath(str(_config.output_dir()))))
        if not full or not os.path.isfile(full):
            return None
        served = _inside(str(_config.download_staging_dir()), os.path.basename(full))
        if not served:
            return None
        shutil.copy2(full, served)
        return served
    except Exception:  # noqa: BLE001
        return None


def _record(entity: str, fy: str, result: str, why: str, secs: float, out: str) -> None:
    try:
        if _runhistory.ENABLED:
            _runhistory.append(_runhistory.make_record(
                skill=SKILL_NAME, entity=entity, year=fy, result=result, why=why,
                secs=secs, out=out))
    except Exception:  # noqa: BLE001 -- history must never break a run
        pass


def render(skill: "SkillInfo", container_tab=None) -> None:
    gr.Markdown(f"## {skill.display_name}  `⚙️ Deterministic`\n\n{_help._escape_md(skill.description.strip())}")
    _help.render_inline(skill)

    ents = _generic._resolve_options_from("itr_entities")
    ent0 = ents[0][1] if ents else None
    fy0 = _year_pick.source_default("fy_years_closed")
    fys = fy_choices()
    with gr.Row():
        ent = gr.Dropdown(label="Entity", choices=ents, value=ent0,
                          allow_custom_value=True, scale=5, interactive=True)
        fy = gr.Dropdown(label="Closing financial year", choices=fys,
                         value=fy0,
                         allow_custom_value=False, scale=5, interactive=True)
    other_box = gr.Textbox(label="Type the year (YYYY-YY, e.g. 2027-28)", placeholder="2027-28",
                           visible=False, interactive=True)
    other_note = gr.Markdown(visible=False)

    def _view_for(entity, year):
        if not entity or view.check_year(year):
            return view.describe({}, year if isinstance(year, str) else "")
        return view.describe(load_state(entity, year), year)

    v0 = _view_for(ent.value, fy.value)
    status = gr.HTML(view.status_html(v0))
    with gr.Row():
        with gr.Column(scale=11):
            p1 = gr.HTML(view.part1_html(v0))
            btn1 = gr.Button(v0.p1_button, variant="primary" if v0.p1_primary else "secondary", min_width=120)
            you = gr.HTML(view.you_html(v0))
            btn_chk = gr.Button(v0.chk_button, variant="primary" if v0.chk_primary else "secondary",
                                interactive=v0.chk_enabled, min_width=120)
            p2 = gr.HTML(view.part2_html(v0))
            btn2 = gr.Button(v0.p2_button, variant="primary" if v0.p2_primary else "secondary",
                             interactive=v0.p2_enabled, min_width=120)
            with gr.Row():
                stop_btn = gr.Button("Stop", variant="stop")
                reset_btn = gr.Button("Reset")
        with gr.Column(scale=10):
            gr.Markdown("**Result**")
            res_head = gr.Markdown("")
            res_body = gr.Markdown("", elem_id="ye-result-body")
            dl_report = gr.DownloadButton(skill.output.download_label or "Download Year-End Report",
                                          interactive=False)
            dl_script = gr.DownloadButton("Download clean-up script (PowerShell)", interactive=False)

    panels = [status, p1, btn1, you, btn_chk, p2, btn2]

    def _panels(entity, year):
        v = _view_for(entity, year)
        return [
            gr.update(value=view.status_html(v)),
            gr.update(value=view.part1_html(v)),
            gr.update(value=v.p1_button, variant="primary" if v.p1_primary else "secondary"),
            gr.update(value=view.you_html(v)),
            gr.update(value=v.chk_button, interactive=v.chk_enabled,
                      variant="primary" if v.chk_primary else "secondary"),
            gr.update(value=view.part2_html(v)),
            gr.update(value=v.p2_button, interactive=v.p2_enabled,
                      variant="primary" if v.p2_primary else "secondary"),
        ]

    def _fail(entity, year):
        if not (entity or "").strip():
            return "Pick an entity."
        if entity not in {k for _, k in _generic._resolve_options_from("itr_entities")}:
            return "That entity is not in the entities list. Pick one from the list."
        return view.check_year(year)

    def _run(part: str, entity, year):
        bad = _fail(entity, year)
        if bad:
            return _panels(entity, year) + [f"**{bad}**", "", gr.update(), gr.update()]
        from agents.skill_year_end_close import agent as ye
        ent_path, set_path, state_dir = _paths()
        out = _report_path(entity, year, part)
        if out is None:
            return _panels(entity, year) + ["**That entity name cannot be used for a report file.**", "",
                                            gr.update(), gr.update()]
        t0 = time.monotonic()

        def run_step(step):
            return ye.run(entity_key=entity, closing_fy=year, step=step, output_path=str(out),
                          entities_path=ent_path, settings_path=set_path, state_dir=state_dir)

        if part == "Part1":
            res = view.run_part1(run_step, year)
        elif part == "Check":
            res = view.run_check(run_step, lambda: ye.load_state(state_dir, entity, year), year)
        else:
            res = view.run_cleanup(run_step, lambda: ye.load_state(state_dir, entity, year), year)
        body = res.body
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(f"# {res.heading}\n\n{body}\n", encoding="utf-8")
        except OSError:
            pass
        served = _stage_download(out) if out.exists() else None
        script = _stage_download(res.cleanup_script) if res.cleanup_script else None
        _record(entity, year, "ok" if res.ok else "attention", res.heading, time.monotonic() - t0, out.name)
        return _panels(entity, year) + [
            f"**{res.heading}**", body,
            gr.update(value=served, interactive=bool(served)),
            gr.update(value=script, interactive=bool(script))]

    outs = panels + [res_head, res_body, dl_report, dl_script]
    ev1 = btn1.click(lambda e, y: _run("Part1", e, y), inputs=[ent, fy], outputs=outs)
    ev_chk = btn_chk.click(lambda e, y: _run("Check", e, y), inputs=[ent, fy], outputs=outs)
    ev2 = btn2.click(lambda e, y: _run("Part2", e, y), inputs=[ent, fy], outputs=outs)
    stop_btn.click(lambda: None, cancels=[ev1, ev_chk, ev2])

    def _reset():
        """Back to the form's opening values and a blank result panel. Saved run state is not touched."""
        return ([gr.update(value=ent0), gr.update(value=fy0)] + _panels(ent0, fy0)
                + [gr.update(value=""), gr.update(value=""), gr.update(value=None, interactive=False),
                   gr.update(value=None, interactive=False)])
    reset_btn.click(_reset, inputs=None, outputs=[ent, fy] + outs)

    # Changing the entity or the year shows that entity's and that year's own state.
    for comp in (ent, fy):
        comp.change(_panels, inputs=[ent, fy], outputs=panels)

    def _pick(v):
        return (gr.update(visible=v == _year_pick.OTHER, value=""), gr.update(visible=False, value=""))
    fy.input(_pick, inputs=[fy], outputs=[other_box, other_note])

    def _typed(text, current, choices):
        if current != _year_pick.OTHER:
            return gr.update(), gr.update(), gr.update()
        try:
            from agents import period_picker as _pp
            y = _pp.validate_other_fy(text)
        except ValueError as e:
            return gr.update(), gr.update(), gr.update(value=str(e), visible=True)
        listed = [tuple(c) for c in choices]
        item = (view.fy_label(y), y)
        if item not in listed:
            listed.insert(len(listed) - 1, item)
        return gr.update(choices=listed, value=y), gr.update(visible=False), gr.update(value="", visible=False)
    for ev in (other_box.submit, other_box.blur):
        ev(_typed, inputs=[other_box, fy, gr.State(fys)], outputs=[fy, other_box, other_note])

    if container_tab is not None:
        container_tab.select(lambda e, y: _panels(e, y), inputs=[ent, fy], outputs=panels)

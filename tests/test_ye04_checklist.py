"""tests/test_ye04_checklist.py -- YE-04: the Year-End Close screen as a step checklist.

Synthetic data only. The screen calls the agent's own steps, so the order rules (step 2 needs
step 1 passed, step 5 needs the check passed) are tested twice: here on the Part 1 / Part 2
chaining, and in test_ye01_year_end_skill.py on the steps themselves."""
from __future__ import annotations

import json

import pytest

from ui import _year_end_view as v


def _state(**steps):
    """steps: n=(passed, iso time)."""
    st = {"steps": {str(n): {"passed": p, "at": at} for n, (p, at) in steps.items()}, "done": False}
    if "4" in st["steps"] and st["steps"]["4"]["passed"]:
        st["done"] = True
    return st


T1 = "2026-12-12T14:23:00"
T4 = "2026-12-12T15:02:00"
T5 = "2026-12-12T15:40:00"
EMPTY = {"steps": {}, "done": False}
P1 = _state(**{"1": (True, T1), "2": (True, T1)})
FAILED = _state(**{"1": (True, T1), "2": (True, T1), "4": (False, T4)})
DONE = _state(**{"1": (True, T1), "2": (True, T1), "4": (True, T5)})


# ---- status line and badges, the four states -------------------------------------------

def test_state_0_nothing_run():
    d = v.describe(EMPTY, "2025-26")
    assert d.stage == 0 and d.tone == v.BLUE
    assert d.status == "Nothing run yet for 2025-26. Start with Part 1."
    assert (d.p1_badge, d.p1_button, d.you_badge, d.p2_badge) == ("NEXT", "Run Part 1", "WAITING", "WAITING")
    assert d.p2_enabled is False


def test_state_1_part1_done():
    d = v.describe(P1, "2025-26")
    assert d.stage == 1 and d.tone == v.BLUE
    assert d.status == "Part 1 done 12 Dec 14:23. Next: close the books in GnuCash, then press the check button."
    assert (d.p1_badge, d.p1_button, d.you_badge, d.p2_badge, d.p2_button) == (
        "DONE", "Re-run", "NEXT - YOU", "THEN", "List what can be cleaned up")
    assert d.p2_enabled is False and d.chk_enabled is True and d.p1_when == "Last run 12 Dec 14:23, passed"


def test_state_2_check_failed():
    d = v.describe(FAILED, "2025-26")
    assert d.stage == 2 and d.tone == v.AMBER
    assert "The check stopped 12 Dec 15:02" in d.status
    assert "the 2026-27 book is not closed for 2025-26" in d.status
    assert d.status.endswith("Close it in GnuCash, then press Check again.")
    assert (d.you_badge, d.p2_badge, d.chk_button) == ("NOT YET", "THEN", "Check again")
    assert d.p2_enabled is False and d.chk_enabled is True and d.chk_primary is True


def test_state_3_all_done():
    d = v.describe(DONE, "2025-26")
    assert d.stage == 3 and d.tone == v.GREEN
    assert d.status == "Closed and checked 12 Dec 15:40. The year-end is done. You can list what can be cleaned up."
    assert (d.you_badge, d.p2_badge, d.p2_button) == ("DONE (CHECKED)", "OPTIONAL", "List what can be cleaned up")
    assert d.chk_when == "Closed, checked 12 Dec 15:40" and d.chk_button == "Check again"
    assert d.p2_enabled is True and d.chk_primary is False


def test_tone_is_in_the_status_html():
    assert 'data-tone="amber"' in v.status_html(v.describe(FAILED, "2025-26"))
    assert 'data-tone="green"' in v.status_html(v.describe(DONE, "2025-26"))
    assert 'data-tone="blue"' in v.status_html(v.describe(EMPTY, "2025-26"))


def test_a_failed_check_is_never_shown_as_done_and_a_pass_never_as_failed():
    assert v.describe(FAILED, "2025-26").stage != 3
    assert v.describe(DONE, "2025-26").stage != 2
    # a stale "done" flag without a passed step 4 is not done
    odd = _state(**{"1": (True, T1), "2": (True, T1), "4": (False, T4)})
    odd["done"] = True
    assert v.describe(odd, "2025-26").stage == 2


def test_step1_only_is_not_part1_done():
    d = v.describe(_state(**{"1": (True, T1)}), "2025-26")
    assert d.stage == 0 and d.p2_enabled is False
    assert d.p1_ticks == (True, False)
    assert "stopped part-way" in d.status


def test_year_label_and_check():
    assert v.fy_label("2025-26") == "2025-26 (into 2026-27)"
    assert v.fy_label("2099-00") == "2099-00 (into 2100-01)"
    assert v.fy_label("Other (type a year)") == "Other (type a year)"
    assert v.check_year("2025-26") is None
    assert v.check_year("Other (type a year)")
    assert v.check_year("2025-27")
    assert v.check_year("")


# ---- Part 1: step 2 never runs when step 1 stops -----------------------------------------

class Steps:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def __call__(self, step):
        self.calls.append(step[0])
        return self.replies[step[0]]


def test_part1_runs_step1_then_step2():
    s = Steps({"1": "Step 1 done.", "2": "Step 2 done."})
    r = v.run_part1(s, "2025-26")
    assert r.ok and s.calls == ["1", "2"] and r.heading.endswith("done")


def test_part1_step2_does_not_run_when_step1_stops():
    s = Steps({"1": "Stopped. A lock file is in the folder.", "2": "Step 2 done."})
    r = v.run_part1(s, "2025-26")
    assert not r.ok and s.calls == ["1"] and 2 not in r.ran
    assert "Step 2 done." not in r.body and "stopped" in r.heading


def test_part1_stops_when_step2_stops():
    s = Steps({"1": "Step 1 done.", "2": "Stopped. x"})
    r = v.run_part1(s, "2025-26")
    assert not r.ok and s.calls == ["1", "2"]


# ---- the check (step 4) and the clean-up (step 5): each runs only its own step ---------------------

def test_check_refuses_before_part1_passed():
    for st in (EMPTY, _state(**{"1": (True, T1)}), _state(**{"2": (True, T1)})):
        s = Steps({"4": "Step 4 passed", "5": "Step 5"})
        r = v.run_check(s, lambda st=st: st, "2025-26")
        assert not r.ok and s.calls == [] and "Run Part 1" in r.body


def test_check_runs_step4_only():
    s = Steps({"4": "Step 4 passed: the new book is closed.", "5": "Step 5: clean-up list."})
    r = v.run_check(s, lambda: P1, "2025-26")
    assert r.ok and s.calls == ["4"]


def test_a_failed_check_is_not_ok_and_makes_no_clean_up_list():
    s = Steps({"4": "FAIL: step 4 did not pass. 2025-26 is NOT marked done.", "5": "Step 5"})
    r = v.run_check(s, lambda: P1, "2025-26")
    assert not r.ok and s.calls == ["4"] and r.cleanup_script is None


def test_cleanup_refuses_until_the_check_passed():
    for st in (EMPTY, P1, FAILED):
        s = Steps({"4": "Step 4 passed", "5": "Step 5"})
        r = v.run_cleanup(s, lambda st=st: st, "2025-26")
        assert not r.ok and s.calls == [] and "check" in r.body


def test_cleanup_runs_step5_only_and_returns_the_script_path():
    from agents.outputs import ReplyWithOutputs, extra_output
    s = Steps({"4": "Step 4 passed", "5": ReplyWithOutputs("list", [extra_output("cleanup_script", "x.ps1")])})
    r = v.run_cleanup(s, lambda: DONE, "2025-26")
    assert r.ok and s.calls == ["5"] and r.cleanup_script == "x.ps1"


# ---- wired to the real agent: saved state in, one entity or year never leaks to another ---------

def test_state_is_per_entity_and_year(tmp_path):
    from agents.skill_year_end_close import agent as ye
    ye.save_state(tmp_path, "Ent_A", "2025-26", dict(P1, entity="Ent_A", fy="2025-26"))
    a = v.describe(ye.load_state(tmp_path, "Ent_A", "2025-26"), "2025-26")
    b = v.describe(ye.load_state(tmp_path, "Ent_B", "2025-26"), "2025-26")
    c = v.describe(ye.load_state(tmp_path, "Ent_A", "2024-25"), "2024-25")
    assert a.stage == 1
    assert b.stage == 0 and c.stage == 0
    assert "Part 1 done" not in b.status and "Part 1 done" not in c.status


def test_the_real_steps_refuse_out_of_order(tmp_path):
    """The guards stay in the agent: a Part-2 step on a fresh state stops, and writes no state."""
    from agents.skill_year_end_close import agent as ye
    for step in (v.STEP_2, v.STEP_4, v.STEP_5):
        out = tmp_path / "o.md"
        reply = ye.run("Ent_A", "2025-26", step, str(out), entities_path=str(tmp_path / "e.yaml"),
                       settings_path=str(tmp_path / "c.yaml"), state_dir=str(tmp_path / "st"))
        assert str(reply).startswith("Stopped"), reply
    assert not (tmp_path / "st").exists()


# ---- the screen -----------------------------------------------------------------------------

def _skill():
    import agents.registry as reg
    return reg.get("year_end_close")


def test_screen_builds_and_reset_keeps_saved_state(tmp_path, monkeypatch):
    import gradio as gr
    from ui import _config
    from ui.tabs import year_end
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path)
    from agents.skill_year_end_close import agent as ye
    st = tmp_path / "year_end"
    fy = year_end._year_pick.source_default("fy_years_closed")
    ye.save_state(st, "Ent_A", fy, dict(P1, entity="Ent_A", fy=fy))
    before = {p.name: p.read_bytes() for p in st.iterdir()}
    with gr.Blocks():
        year_end.render(_skill())
    # the saved file is what the screen reads; building the screen did not change it
    assert {p.name: p.read_bytes() for p in st.iterdir()} == before
    assert json.loads(next(iter(before.values())))["steps"]["2"]["passed"] is True
    assert year_end.load_state("Ent_A", fy)["steps"]["1"]["passed"] is True
    assert year_end.load_state("Ent_B", fy)["steps"] == {}


def test_screen_never_writes_or_clears_run_state():
    """Reset clears the result panel only: the screen code has no way to change saved state."""
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "ui" / "tabs" / "year_end.py").read_text(encoding="utf-8")
    for bad in ("save_state", "unlink", "rmtree", "os.remove", ".write_bytes"):
        assert bad not in src, bad


def test_part2_button_starts_off_without_part1(tmp_path, monkeypatch):
    import gradio as gr
    from ui import _config
    from ui.tabs import year_end
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path)
    with gr.Blocks() as demo:
        year_end.render(_skill())
    btns = {b.value: b for b in demo.blocks.values() if isinstance(b, gr.Button)}
    assert btns["Run Part 1"].interactive is not False
    assert btns["I have closed them - check now"].interactive is False
    assert btns["List what can be cleaned up"].interactive is False
    assert {"Stop", "Reset"} <= set(btns)


def _labels(demo):
    out = []
    for b in demo.blocks.values():
        out.append(str(getattr(b, "label", "") or ""))
        out.append(str(getattr(b, "value", "") if isinstance(getattr(b, "value", None), str) else ""))
    return out


def test_a_skill_not_in_the_registry_gets_the_generic_form(tmp_path, monkeypatch):
    """NEGATIVE: the checklist never appears for another skill."""
    import gradio as gr
    import agents.registry as reg
    from ui import _config
    from ui.tabs import _generic
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path)
    other = next(s for s in reg.discover() if s.name != "year_end_close" and s.name not in _generic._CUSTOM_SCREENS)
    with gr.Blocks() as demo:
        _generic.render(other)
    text = " ".join(_labels(demo))
    assert "Run Part 1" not in text and "Where you are" not in text
    assert any(isinstance(b, gr.Button) for b in demo.blocks.values())


def test_year_end_close_no_longer_shows_the_generic_step_select(tmp_path, monkeypatch):
    """NEGATIVE: no 'Step to run' select; the checklist buttons are there instead."""
    import gradio as gr
    from ui import _config
    from ui.tabs import _generic
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path)
    with gr.Blocks() as demo:
        _generic.render(_skill())
    labels = _labels(demo)
    assert not any("Step to run" in x for x in labels)
    assert not any(isinstance(b, gr.Dropdown) and "0 - Show where" in str(b.choices) for b in demo.blocks.values())
    assert {b.value for b in demo.blocks.values() if isinstance(b, gr.Button)} >= {"Run Part 1", "I have closed them - check now", "List what can be cleaned up"}


def test_report_and_download_paths_cannot_leave_the_outputs_folder(tmp_path, monkeypatch):
    """NEGATIVE: an odd entity name or an outside file never reaches outside outputs."""
    from ui import _config
    from ui.tabs import year_end
    out = tmp_path / "outputs"
    out.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(_config, "output_dir", lambda: out)
    monkeypatch.setattr(_config, "download_staging_dir", lambda: stage)
    p = year_end._report_path("../../evil/..\\x", "2025-26", "Part1")
    assert p is not None and str(p.resolve()).startswith(str(out.resolve()))
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    assert year_end._stage_download(outside) is None
    assert list(stage.iterdir()) == []
    inside = out / "r.md"
    inside.write_text("ok")
    assert year_end._stage_download(inside) is not None and (stage / "r.md").is_file()

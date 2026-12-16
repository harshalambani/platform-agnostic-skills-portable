"""tests/test_ye06_confirm_and_check.py -- YE-06: confirm and check the year-end close with one button.

Synthetic data only (the same temp-folder fixtures as test_ye01). The screen's two new steps are
driven through the view functions with the agent's own ``run``, the way ui/tabs/year_end.py does."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agents.skill_year_end_close import agent as ye
from tests.test_ye01_year_end_skill import (  # noqa: F401  (env is a fixture)
    BOOK, FY, NEXT_BOOK, OPEN_BOOK, env, go, make_book, _litter, _prepare_to_step4)
from ui import _year_end_view as v

OTHER_FY = "2024-25"


def _runner(e, entity="SYN-A", fy=FY):
    def run_step(step):
        return ye.run(entity_key=entity, closing_fy=fy, step=step, output_path=str(e.out),
                      entities_path=str(e.ent), settings_path=str(e.settings), state_dir=str(e.state))
    return run_step


def _state(e, entity="SYN-A", fy=FY):
    return ye.load_state(e.state, entity, fy)


def _check(e, entity="SYN-A", fy=FY):
    return v.run_check(_runner(e, entity, fy), lambda: _state(e, entity, fy), fy)


def _cleanup(e, entity="SYN-A", fy=FY):
    return v.run_cleanup(_runner(e, entity, fy), lambda: _state(e, entity, fy), fy)


def _new_book(e) -> Path:
    return e.gnc / "20262027" / e.gdir.name / NEXT_BOOK


def _sig(p: Path):
    return hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns


def _shape(state):
    """Which steps passed and the done flag (step 1 re-stamps its own time on a re-run, as before)."""
    return ({k: r["passed"] for k, r in state["steps"].items()}, state["done"])


def _part1(e):
    r = v.run_part1(_runner(e), FY)
    assert r.ok, r.body


# ------------------------------------------------------------ the button states

def test_the_check_button_is_off_before_part1_and_on_after():
    empty = {"steps": {}, "done": False}
    assert v.describe(empty, FY).chk_enabled is False
    only1 = {"steps": {"1": {"passed": True, "at": "2026-12-12T10:00:00"}}, "done": False}
    assert v.describe(only1, FY).chk_enabled is False
    p1 = {"steps": {"1": {"passed": True, "at": "2026-12-12T10:00:00"},
                    "2": {"passed": True, "at": "2026-12-12T10:00:00"}}, "done": False}
    d = v.describe(p1, FY)
    assert d.chk_enabled is True and d.chk_button == "I have closed them - check now" and d.chk_primary is True


def test_a_direct_check_call_before_part1_runs_nothing(env):                      # NEGATIVE
    r = _check(env)
    assert not r.ok and r.ran == [] and "Run Part 1" in r.body
    assert not env.state.exists()                                                  # no state written


def test_clean_up_cannot_run_until_the_check_passed_for_that_entity_and_year(env):  # NEGATIVE
    _part1(env)
    _new_book(env).write_bytes(make_book())
    assert not _cleanup(env).ok                                                    # Part 1 only
    assert v.describe(_state(env), FY).p2_enabled is False
    assert _check(env).ok
    assert v.describe(_state(env), FY).p2_enabled is True
    # another entity, and another year of the same entity, are not opened by that pass
    assert v.describe(_state(env, "SYN-B"), FY).p2_enabled is False
    assert not _cleanup(env, "SYN-B").ok
    assert v.describe(_state(env, "SYN-A", OTHER_FY), OTHER_FY).p2_enabled is False
    assert not _cleanup(env, "SYN-A", OTHER_FY).ok
    # the agent's own guard says the same on a direct step 5 call
    assert go(env, 5, "SYN-B").startswith("Stopped")


def test_a_failed_check_never_shows_done_and_turns_part2_off_again(env):           # NEGATIVE
    _part1(env)
    new = _new_book(env)
    new.write_bytes(make_book())
    assert _check(env).ok and v.describe(_state(env), FY).stage == 3
    new.write_bytes(make_book(closing_expense=False))                              # not closed any more
    r = _check(env)
    assert not r.ok and "Income and Expense" not in r.heading
    d = v.describe(_state(env), FY)
    assert d.stage == 2 and d.you_badge == "NOT YET" and d.p2_enabled is False
    assert d.you_badge != "DONE (CHECKED)" and d.chk_button == "Check again"
    assert not _cleanup(env).ok
    assert "Food" in r.body or "Expense" in r.body                                 # the agent's list is shown


def test_a_book_not_closed_yet_shows_not_yet_and_the_accounts(env):
    _part1(env)
    _new_book(env).write_bytes(OPEN_BOOK)
    r = _check(env)
    assert not r.ok and r.heading == "Check - not closed yet" and "not at zero" in r.body
    assert v.describe(_state(env), FY).you_badge == "NOT YET"


def test_pressing_check_leaves_the_book_byte_identical_and_runs_no_cleanup(env):  # NEGATIVE
    _part1(env)
    new = _new_book(env)
    new.write_bytes(make_book())
    _litter(env)
    before = _sig(new)
    assert _check(env).ok
    assert _sig(new) == before
    assert "5" not in _state(env)["steps"]
    assert not list(env.out.parent.glob("*cleanup*"))


def test_pressing_cleanup_does_not_run_the_check(env):                             # NEGATIVE
    _part1(env)
    new = _new_book(env)
    new.write_bytes(make_book())
    assert _check(env).ok
    at = _state(env)["steps"]["4"]["at"]
    new.write_bytes(make_book(closing_expense=False))          # would fail if step 4 ran again
    _litter(env)
    r = _cleanup(env)
    assert r.ok and r.ran == [5]
    assert _state(env)["steps"]["4"] == {"passed": True, "at": at}
    assert _state(env)["done"] is True


def test_a_guard_stop_does_not_mark_the_check_passed(env):                         # NEGATIVE
    _part1(env)
    new = _new_book(env)
    new.write_bytes(make_book())
    (new.parent / (NEXT_BOOK + ".LCK")).write_bytes(b"")
    r = _check(env)
    assert not r.ok and r.heading == "Check - stopped" and r.body.startswith("Stopped")
    assert "4" not in _state(env)["steps"] and _state(env)["done"] is False
    d = v.describe(_state(env), FY)
    assert d.stage == 1 and d.you_badge == "NEXT - YOU" and d.p2_enabled is False


# ------------------------------------------------------------ saved states from v3.56.0

def _saved(steps, done):
    return {"entity": "E", "fy": FY, "done": done,
            "steps": {str(n): {"passed": p, "at": "2026-12-12T14:23:00"} for n, p in steps.items()}}


def test_v3_56_0_saved_states_read_correctly():
    done = v.describe(_saved({1: True, 2: True, 4: True}, True), FY)
    assert done.you_badge == "DONE (CHECKED)" and done.p2_enabled is True
    assert done.chk_button == "Check again" and done.chk_enabled is True
    not_yet = v.describe(_saved({1: True, 2: True, 4: False}, False), FY)
    assert not_yet.you_badge == "NOT YET" and not_yet.p2_enabled is False
    start = v.describe({"steps": {}, "done": False}, FY)
    assert start.stage == 0 and start.you_badge == "WAITING" and start.p2_enabled is False
    assert start.status == f"Nothing run yet for {FY}. Start with Part 1."


def test_the_where_you_are_line_never_claims_the_clean_up_was_done():
    for st in (_saved({1: True, 2: True}, False), _saved({1: True, 2: True, 4: True}, True),
               _saved({1: True, 2: True, 4: False}, False)):
        s = v.describe(st, FY).status.lower()
        assert "clean-up is done" not in s and "cleaned up." not in s.replace("list what can be cleaned up.", "")


# ------------------------------------------------------------ wording fixes

def test_rerun_after_the_close_says_it_was_carried_over_and_never_says_recycle(env):  # NEGATIVE
    _part1(env)
    new = _new_book(env)
    new.write_bytes(make_book())                      # the user's close changed the new book
    before_book = _sig(new)
    before_state = _shape(_state(env))
    before_two = dict(_state(env)["steps"]["2"])
    r = v.run_part1(_runner(env), FY)
    assert not r.ok and "stopped" in r.heading
    low = r.body.lower()
    assert "recycle" not in low
    assert "already carried over" in low and "has changed since" in low and "nothing was changed" in low
    assert _sig(new) == before_book                   # still no overwrite
    assert _shape(_state(env)) == before_state                         # no state change
    assert _state(env)["steps"]["2"] == before_two                     # step 2 record untouched


def test_rerun_keeps_the_old_wording_when_step2_never_passed(env):
    go(env, 1)
    t = env.gnc / "20262027" / env.gdir.name
    t.mkdir(parents=True)
    (t / NEXT_BOOK).write_bytes(b"half")
    r = go(env, 2)
    assert "recycle that file and re-run" in r and "carried over" not in r


def test_the_clean_up_reply_gives_the_run_command_for_the_served_file(env):
    _part1(env)
    _new_book(env).write_bytes(make_book())
    _litter(env)
    assert _check(env).ok
    r = _cleanup(env)
    assert r.ok and r.cleanup_script
    name = Path(r.cleanup_script).name
    assert name.endswith("-cleanup.ps1")
    assert 'cd "$env:USERPROFILE\\Downloads"' in r.body
    assert f'powershell -NoProfile -ExecutionPolicy Bypass -File ".\\{name}"' in r.body
    assert "You should see one Recycled line per file." in r.body


def test_no_run_command_when_there_is_nothing_to_clean_up(env):                    # NEGATIVE
    _part1(env)
    _new_book(env).write_bytes(make_book())
    assert _check(env).ok
    r = _cleanup(env)
    assert "There is nothing to clean up." in r.body and "powershell -NoProfile" not in r.body


# ------------------------------------------------------------ the screen

def test_the_screen_has_the_check_button_after_the_you_card(tmp_path, monkeypatch):
    import gradio as gr
    from tests.test_ye04_checklist import _skill
    from ui import _config
    from ui.tabs import year_end
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path)
    with gr.Blocks() as demo:
        year_end.render(_skill())
    btns = {b.value: b for b in demo.blocks.values() if isinstance(b, gr.Button)}
    chk = btns["I have closed them - check now"]
    assert chk.interactive is False and chk.variant == "secondary"
    assert btns["List what can be cleaned up"].interactive is False
    assert "Run Part 2" not in btns and "Run Part 2 again" not in btns
    # Stop cancels all three run buttons; the entity/year change and the tab select refresh the check button too
    ids = {chk._id, btns["Run Part 1"]._id, btns["List what can be cleaned up"]._id}
    stop = btns["Stop"]
    cancelled = set()
    for fn in demo.fns.values():
        if any(t[0] == stop._id for t in fn.targets):
            for c in fn.cancels or []:
                cancelled.add(demo.fns[c].targets[0][0])
    assert ids <= cancelled
    changers = [fn for fn in demo.fns.values() if any(o is chk for o in fn.outputs)]
    assert len(changers) >= 6          # three run buttons, reset, entity change, year change (and tab select)

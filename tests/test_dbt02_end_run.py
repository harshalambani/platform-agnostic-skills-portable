"""DBT-02 PR 1: both run wrappers of the generic tab end a run through ONE helper,
`_end_run`: legacy config copy dropped, run temp folders removed, then the history
record written -- in that order, on success, error, cancel and generator close.
Synthetic data only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from ui import _config, _runhistory, _runner
from ui.tabs import _generic

PORTABLE = {
    "active_endpoint": "e1",
    "endpoints": {"e1": {"provider": "openai_compatible", "base_url": "http://localhost:1/v1",
                         "default_model": "m", "api_key": "synthetic-not-a-key"}},
}
ORDER = ["discard_legacy_config", "remove_run_temp", "history_append"]


def _skill(extras):
    return SimpleNamespace(
        name="dbt02_test", display_name="DBT02 test", description="", inputs=[],
        output=SimpleNamespace(
            type="file", suffix="t", extension=".csv", download_label="Download",
            extra_outputs=(SimpleNamespace(key="j", label="Journal", download_label="Dl"),) if extras else ()),
        requires=SimpleNamespace(native_binaries=[], external_tools=[], llm=False),
        run_args={"config_path": "{config_path}", "output_path": "{output_path}"},
        mode="direct", entry_point="")


@pytest.fixture
def rig(monkeypatch, tmp_path):
    events: list[str] = []
    records: list[dict] = []
    out = tmp_path / "outputs"
    out.mkdir()
    monkeypatch.setattr(_config, "load_portable_config", lambda: PORTABLE)
    monkeypatch.setattr(_config, "output_dir", lambda: out)
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "download_staging_dir", lambda: tmp_path)
    real_disc = _config.discard_legacy_config
    real_rm = _generic.remove_run_temp
    monkeypatch.setattr(_config, "discard_legacy_config",
                        lambda p: (events.append("discard_legacy_config"), real_disc(p))[1])
    monkeypatch.setattr(_generic, "remove_run_temp",
                        lambda d: (events.append("remove_run_temp"), real_rm(d))[1])

    def append(rec):
        events.append("history_append")
        records.append(rec if isinstance(rec, dict) else vars(rec))

    monkeypatch.setattr(_runhistory, "append", append)
    monkeypatch.setattr(_runhistory, "ENABLED", True)
    import agents.registry as reg

    def install(run_fn):
        monkeypatch.setattr(reg, "load_run_function", lambda skill: run_fn)

    return SimpleNamespace(events=events, records=records, install=install, monkeypatch=monkeypatch)


def _ok(**kw):
    from pathlib import Path
    Path(kw["output_path"]).write_text("a,b\n1,2\n", encoding="utf-8")
    return "ok"


def _boom(**kw):
    raise RuntimeError("synthetic failure")


@pytest.mark.parametrize("extras", [False, True])
@pytest.mark.parametrize("how", ["success", "error", "cancel", "close"])
def test_every_ending_runs_the_three_steps_once_in_order(how, extras, rig):
    rig.install(_boom if how == "error" else _ok)
    if how == "cancel":
        def fake(work, tick_factory, **kw):
            return "__CANCELLED__"
            yield  # pragma: no cover
        rig.monkeypatch.setattr(_runner, "run_with_progress", fake)
    elif how == "close":
        def fake(work, tick_factory, **kw):
            yield tick_factory(1)
            yield tick_factory(2)
        rig.monkeypatch.setattr(_runner, "run_with_progress", fake)
    gen = _generic._make_run_handler(_skill(extras))("", "m")
    if how == "close":
        next(gen); next(gen); next(gen)
        gen.close()
    else:
        list(gen)
    assert rig.events == ORDER
    assert len(rig.records) == 1


@pytest.mark.parametrize("extras", [False, True])
def test_cleanup_still_runs_when_the_skill_raises_and_it_is_not_recorded_as_ok(extras, rig):    # NEGATIVE
    rig.install(_boom)
    list(_generic._make_run_handler(_skill(extras))("", "m"))
    assert rig.events == ORDER
    assert rig.records[0]["result"] == "failed"
    assert rig.records[0]["result"] != "ok"


@pytest.mark.parametrize("extras", [False, True])
def test_a_cancelled_or_closed_run_is_not_recorded_as_ok(extras, rig):                      # NEGATIVE
    rig.install(_ok)

    def fake(work, tick_factory, **kw):
        return "__CANCELLED__"
        yield  # pragma: no cover
    rig.monkeypatch.setattr(_runner, "run_with_progress", fake)
    list(_generic._make_run_handler(_skill(extras))("", "m"))
    assert rig.records[0]["result"] == "cancelled"


@pytest.mark.parametrize("extras", [False, True])
def test_a_refused_run_still_ends_through_the_helper(extras, rig):
    """Early return before the skill runs: nothing to clean, but the record is written."""
    rig.install(_ok)
    skill = _skill(extras)
    skill.requires.native_binaries = []
    rig.monkeypatch.setattr(_generic, "_check_native_binaries", lambda s: "Warning: synthetic refusal")
    list(_generic._make_run_handler(skill)("", "m"))
    assert rig.events == ORDER
    assert rig.records[0]["result"] == "refused"


def test_the_helper_is_the_only_place_that_ends_a_run():
    """Both wrappers call _end_run; neither repeats the three steps inline."""
    import inspect
    src = inspect.getsource(_generic._make_run_handler)
    assert src.count("_end_run(skill, state, last)") == 2
    assert "discard_legacy_config" not in src and "remove_run_temp" not in src
    assert "_record_run(" not in src


def test_end_run_called_directly_keeps_the_order(rig):                   
    state = {"legacy_cfg": None, "temp_dirs": [], "started": True}
    _generic._end_run(_skill(False), state, "")
    assert rig.events == ORDER

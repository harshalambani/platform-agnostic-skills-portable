"""DBT-02 PR 2: the generic tab's run is split into ordered step generators
(validate, dependencies, endpoint, output path, config, import, kwargs, execute,
cancellation, verify). These tests lock in the step order and the early-stop
behaviour, with negatives. Synthetic data only."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ui import _config, _runhistory, _runner
from ui.tabs import _generic

PORTABLE = {
    "active_endpoint": "e1",
    "endpoints": {"e1": {"provider": "openai_compatible", "base_url": "http://localhost:1/v1",
                         "default_model": "m", "api_key": "synthetic-not-a-key"}},
}
END_ORDER = ["discard_legacy_config", "remove_run_temp", "history_append"]


def _skill(extras=False, required_input=False):
    inputs = []
    if required_input:
        inputs = [SimpleNamespace(name="src", label="Source", type="file", required=True,
                                  book_from=None, visible_when=None, default="", help="")]
    return SimpleNamespace(
        name="dbt02_steps", display_name="DBT02 steps", description="", inputs=inputs,
        output=SimpleNamespace(
            type="file", suffix="t", extension=".csv", download_label="Download",
            extra_outputs=(SimpleNamespace(key="j", label="Journal", download_label="Dl"),) if extras else ()),
        requires=SimpleNamespace(native_binaries=[], external_tools=[], llm=False),
        run_args={"config_path": "{config_path}", "output_path": "{output_path}"},
        mode="direct", entry_point="")


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """Records the order in which each step's observable hook is reached."""
    trail: list[str] = []
    records: list[dict] = []
    ran: list[str] = []
    out = tmp_path / "outputs"
    out.mkdir()
    monkeypatch.setattr(_config, "load_portable_config", lambda: PORTABLE)
    monkeypatch.setattr(_config, "output_dir", lambda: out)
    monkeypatch.setattr(_config, "data_root_dir", lambda: tmp_path)
    monkeypatch.setattr(_config, "download_staging_dir", lambda: tmp_path)

    real_disc = _config.discard_legacy_config
    real_mat = _config.materialize_legacy_config
    real_rm = _generic.remove_run_temp
    monkeypatch.setattr(_config, "discard_legacy_config",
                        lambda p: (trail.append("discard_legacy_config"), real_disc(p))[1])
    monkeypatch.setattr(_config, "materialize_legacy_config",
                        lambda n=None: (trail.append("materialize"), real_mat(n))[1])
    monkeypatch.setattr(_generic, "remove_run_temp",
                        lambda d: (trail.append("remove_run_temp"), real_rm(d))[1])
    monkeypatch.setattr(_generic, "_check_native_binaries",
                        lambda s: (trail.append("native"), "")[1])
    monkeypatch.setattr(_generic, "_check_external_tools",
                        lambda s: (trail.append("external"), "")[1])

    def append(rec):
        trail.append("history_append")
        records.append(rec if isinstance(rec, dict) else vars(rec))

    monkeypatch.setattr(_runhistory, "append", append)
    monkeypatch.setattr(_runhistory, "ENABLED", True)

    import agents.registry as reg

    def install(run_fn):
        def loader(skill):
            trail.append("load_run_function")
            return run_fn
        monkeypatch.setattr(reg, "load_run_function", loader)

    def ok(**kw):
        ran.append("skill")
        Path(kw["output_path"]).write_text("a,b\n1,2\n", encoding="utf-8")
        return "ok"

    real_rwp = _runner.run_with_progress

    def spy_rwp(work, tick_factory, **kw):
        trail.append("run_with_progress")
        return (yield from real_rwp(work, tick_factory, **kw))

    monkeypatch.setattr(_runner, "run_with_progress", spy_rwp)
    install(ok)
    return SimpleNamespace(trail=trail, records=records, ran=ran, install=install,
                           monkeypatch=monkeypatch, tmp=tmp_path)


def _drive(skill, arg=""):
    return list(_generic._make_run_handler(skill)(arg, "m"))


def _text(yields):
    return "\n".join(str(t[0]) for t in yields)


STEP_HOOKS = ["native", "external", "materialize", "load_run_function", "run_with_progress"]


def test_a_normal_run_reaches_the_steps_in_order(rig):
    _drive(_skill())
    assert [t for t in rig.trail if t in STEP_HOOKS] == STEP_HOOKS
    assert rig.trail[-3:] == END_ORDER
    assert rig.ran == ["skill"]
    assert rig.records[0]["result"] == "ok"


def test_the_step_functions_exist_in_the_documented_order():
    import inspect
    src = inspect.getsource(_generic._make_run_handler)
    names = ["_step_validate", "_step_dependencies", "_step_endpoint", "_step_output_path",
             "_step_config", "_step_import_run_fn", "_step_build_kwargs", "_step_execute",
             "_step_cancellation", "_step_verify"]
    core = src[src.index("def _run_core("):]
    positions = [core.index(f"{n}(run)") for n in names]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(names)


@pytest.mark.parametrize("refusal", ["native", "external"])
def test_a_dependency_refusal_stops_the_run_and_no_later_step_runs(refusal, rig):      # NEGATIVE
    msg = "Warning: synthetic refusal"
    shown = "synthetic refusal"
    if refusal == "native":
        rig.monkeypatch.setattr(_generic, "_check_native_binaries",
                                lambda s: (rig.trail.append("native"), msg)[1])
    else:
        rig.monkeypatch.setattr(_generic, "_check_external_tools",
                                lambda s: (rig.trail.append("external"), msg)[1])
    yields = _drive(_skill())
    assert shown in _text(yields)
    for later in ("materialize", "load_run_function", "run_with_progress"):
        assert later not in rig.trail
    assert rig.ran == []
    assert rig.records[0]["result"] == "refused"
    assert rig.trail[-3:] == END_ORDER


def test_a_missing_required_input_stops_before_the_dependency_checks(rig):               # NEGATIVE
    yields = _drive(_skill(required_input=True), "")
    assert "please provide: Source" in _text(yields)
    for later in STEP_HOOKS:
        assert later not in rig.trail
    assert rig.ran == []
    assert rig.records[0]["result"] == "refused"


def test_a_config_error_stops_before_the_run_function_is_loaded(rig):                  # NEGATIVE
    def bad(n=None):
        rig.trail.append("materialize")
        raise OSError("synthetic config failure")
    rig.monkeypatch.setattr(_config, "materialize_legacy_config", bad)
    yields = _drive(_skill())
    assert "Error: config error: synthetic config failure" in _text(yields)
    assert "load_run_function" not in rig.trail
    assert "run_with_progress" not in rig.trail
    assert rig.ran == []
    assert rig.records[0]["result"] != "ok"


def test_an_import_error_stops_before_the_skill_runs(rig):                              # NEGATIVE
    import agents.registry as reg

    def bad_loader(skill):
        rig.trail.append("load_run_function")
        raise ImportError("synthetic missing module")
    rig.monkeypatch.setattr(reg, "load_run_function", bad_loader)
    yields = _drive(_skill())
    assert "failed to import" in _text(yields)
    assert "run_with_progress" not in rig.trail
    assert rig.ran == []
    assert rig.records[0]["result"] != "ok"
    assert rig.trail[-3:] == END_ORDER


def test_a_cancel_still_ends_the_run_as_cancelled(rig):                                 # NEGATIVE
    def fake(work, tick_factory, **kw):
        rig.trail.append("run_with_progress")
        return "__CANCELLED__"
        yield  # pragma: no cover
    rig.monkeypatch.setattr(_runner, "run_with_progress", fake)
    yields = _drive(_skill())
    assert "Cancelled" in _text(yields) or "stopped by the user" in _text(yields)
    assert rig.records[0]["result"] == "cancelled"
    assert rig.records[0]["result"] != "ok"
    assert rig.trail[-3:] == END_ORDER
    # the verify step never ran: no download was handed over
    assert not any(isinstance(t[1], dict) and t[1].get("value") for t in yields[-1:])


def test_a_skill_error_still_ends_the_run_and_is_not_recorded_as_a_success(rig):        # NEGATIVE
    def boom(**kw):
        rig.ran.append("skill")
        raise RuntimeError("synthetic failure")
    rig.install(boom)
    yields = _drive(_skill())
    assert rig.trail[-3:] == END_ORDER
    assert rig.records[0]["result"] == "failed"
    assert rig.records[0]["result"] != "ok"
    # the cancellation and verify steps did not run: no delivered file
    assert list((rig.tmp / "outputs").glob("*")) == []


def test_the_error_panel_carries_the_exception_type_and_message(rig):
    def boom(**kw):
        raise RuntimeError("synthetic failure")
    rig.install(boom)
    final = _text(_drive(_skill())[-1:])
    assert "RuntimeError" in final
    assert "synthetic failure" in final
    assert "<summary>Traceback</summary>" in final


def test_the_traceback_block_names_the_execute_step(rig):                               # PINS THE ACCEPTED CHANGE
    """Accepted 29 Nov: the collapsed Traceback names the frame _step_execute where
    it used to say _run_core. Anything else changing here is a regression."""
    def boom(**kw):
        raise RuntimeError("synthetic failure")
    rig.install(boom)
    final = _text(_drive(_skill())[-1:])
    tb = final[final.index("<summary>Traceback</summary>"):]
    assert "_step_execute" in tb
    assert "_run_core" not in tb

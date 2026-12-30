"""DBT-10: the weekly compatibility check builds the packaged app with the newest libraries.

Before: its build step passed --skip-venv, found no build environment, and build.py then
made one from the lock file. The tests ran with the newest libraries, the packaged app was
built with the shipped ones. Now the versions the tests ran with are written down and take
the place of the lock file for that build.

The workflow is never run here; these tests read it as data.
"""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
WEEKLY = WORKFLOWS / "compat-check.yml"
LIST = "newest-libraries.txt"

# What the list looks like: pip freeze, no hashes. A package of the lock file can be missing
# here, when the newest libraries no longer need it (orjson, until Gradio 6.34.0).
FREEZE = "gradio==9.9.9\nmeteorjson==3.13.0\ntyping_extensions==4.15.0\n"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[name] = mod  # dataclasses look the module up by name
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


def _steps() -> list[tuple[str, str]]:
    job = yaml.safe_load(WEEKLY.read_text(encoding="utf-8"))["jobs"]["compat-test"]
    return [(s.get("name", ""), s["run"]) for s in job["steps"] if "run" in s]


def _index(needle: str) -> int:
    found = [i for i, (_name, run) in enumerate(_steps()) if needle in run]
    assert len(found) == 1, f"expected one step with {needle!r}, found {len(found)}"
    return found[0]


def _run(needle: str) -> str:
    return _steps()[_index(needle)][1]


def test_the_list_is_written_after_the_newest_libraries_are_installed():
    run = _run(f"pip freeze > {LIST}")
    assert run.index("pip install -r requirements.txt") < run.index("pip freeze >")


def test_the_test_only_packages_are_not_in_the_list():  # NEGATIVE
    run = _run(f"pip freeze > {LIST}")
    before = run[:run.index("pip freeze >")]
    for name in ("pytest", "reportlab", "xlwt", "pyinstaller"):
        assert f" {name}" not in before and f'"{name}' not in before


def test_the_build_gets_the_list_in_place_of_the_lock_file():
    run = _run("bundling/build.py")
    assert f"Copy-Item {LIST} requirements-lock.txt -Force" in run
    assert run.index("Copy-Item") < run.index("bundling/build.py")
    # build.py is the last command: PowerShell reports only the last one's exit code.
    assert run[run.index("bundling/build.py"):].rstrip().endswith("--skip-pull")


def test_the_build_does_not_ask_for_an_environment_that_is_not_there():  # NEGATIVE
    assert all("--skip-venv" not in run for _name, run in _steps())


def test_the_tests_run_before_the_lock_file_is_replaced():  # NEGATIVE
    # Several tests read requirements-lock.txt; they have to see the shipped one.
    assert _index(f"pip freeze > {LIST}") < _index("pytest ..\\tests\\") < _index("bundling/build.py")


def test_a_build_with_other_versions_fails_the_run():  # NEGATIVE
    at = _index("build_pyinstaller\\venv\\Scripts\\python.exe")
    assert at == _index("bundling/build.py") + 1
    run = _steps()[at][1]
    assert f"Get-Content {LIST}" in run and "-notin $built" in run and "exit 1" in run
    build = _load("pask_build_dbt10_paths", ROOT / "bundling" / "build.py")
    assert build.BUILD_VENV.relative_to(build.PROJECT_ROOT) == Path("build_pyinstaller") / "venv"


def test_no_other_workflow_replaces_the_lock_file():  # NEGATIVE
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert (LIST in text) == (path == WEEKLY), path.name


@pytest.fixture()
def build(monkeypatch, tmp_path):
    mod = _load("pask_build_dbt10", ROOT / "bundling" / "build.py")
    monkeypatch.setattr(mod, "BUILD_VENV_DIR", tmp_path / "build_pyinstaller")
    monkeypatch.setattr(mod, "BUILD_VENV", tmp_path / "build_pyinstaller" / "venv")
    monkeypatch.setattr(mod, "REQUIREMENTS_LOCK", tmp_path / "requirements-lock.txt")
    fake_py = tmp_path / "fake_python.exe"
    fake_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "_venv_python", lambda venv: fake_py)
    return mod


def test_the_build_script_installs_such_a_list_as_it_is(build, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    build.REQUIREMENTS_LOCK.write_text(FREEZE, encoding="utf-8")
    build.step3_create_venv(argparse.Namespace(skip_venv=False), build._Log(False))
    installs = [c for c in calls if str(build.REQUIREMENTS_LOCK) in c]
    assert len(installs) == 1
    assert "--require-hashes" not in installs[0]  # such a list has no hashes
    assert not any(str(build.REQUIREMENTS) in c for c in calls)


def test_the_licence_list_asks_only_for_what_the_list_names():  # NEGATIVE
    # With the shipped lock file here, a package the newest libraries no longer need
    # (orjson at that time) would stop the build as "locked packages not installed".
    licences = _load("pask_licences_dbt10", ROOT / "bundling" / "licenses_bundle.py")
    assert licences.locked_names(FREEZE) == ["gradio", "meteorjson", "typing_extensions"]

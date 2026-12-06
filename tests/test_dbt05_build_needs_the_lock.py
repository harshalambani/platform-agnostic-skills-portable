"""DBT-05 part 4: bundling/build.py stops when requirements-lock.txt is missing.

Before: step 3 fell back to `pip install -r requirements.txt` (loose pins). Now it exits
with code 1 and names scripts/regen_lock.py, before it creates or wipes anything.
subprocess is mocked; nothing is built or installed.
"""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def build(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("pask_build_under_test", ROOT / "bundling" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    venv_dir = tmp_path / "build_pyinstaller"
    monkeypatch.setattr(mod, "BUILD_VENV_DIR", venv_dir)
    monkeypatch.setattr(mod, "BUILD_VENV", venv_dir / "venv")
    monkeypatch.setattr(mod, "REQUIREMENTS", tmp_path / "requirements.txt")
    (tmp_path / "requirements.txt").write_text("somepkg>=1.0\n", encoding="utf-8")
    monkeypatch.setattr(mod, "REQUIREMENTS_LOCK", tmp_path / "requirements-lock.txt")
    fake_py = tmp_path / "fake_python.exe"
    fake_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "_venv_python", lambda venv: fake_py)
    return mod


@pytest.fixture()
def calls(monkeypatch):
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def _args():
    return argparse.Namespace(skip_venv=False)


def test_no_lock_stops_with_exit_1_and_names_regen_lock(build, calls, capsys):
    with pytest.raises(SystemExit) as exc:
        build.step3_create_venv(_args(), build._Log(False))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "regen_lock.py" in err
    assert "requirements-lock.txt" in err


def test_no_lock_never_runs_pip_or_touches_requirements_txt(build, calls):
    with pytest.raises(SystemExit):
        build.step3_create_venv(_args(), build._Log(False))
    assert calls == [], f"no command may run without a lock, got {calls}"


def test_no_lock_leaves_an_existing_build_venv_alone(build, calls):
    build.BUILD_VENV.mkdir(parents=True)
    marker = build.BUILD_VENV / "keep.txt"
    marker.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        build.step3_create_venv(_args(), build._Log(False))
    assert marker.exists()


def test_with_a_hashed_lock_it_installs_the_lock_only(build, calls):
    build.REQUIREMENTS_LOCK.write_text("somepkg==1.0 \\\n    --hash=sha256:abc123\n", encoding="utf-8")
    py = build.step3_create_venv(_args(), build._Log(False))
    assert py is not None
    pip_calls = [c for c in calls if "pip" in c and "install" in c]
    lock_calls = [c for c in pip_calls if "--require-hashes" in c]
    assert len(lock_calls) == 1
    assert "--no-deps" in lock_calls[0]
    assert str(build.REQUIREMENTS_LOCK) in lock_calls[0]
    assert not any(str(build.REQUIREMENTS) in c for c in calls)
    assert any(any(a.startswith("pyinstaller") for a in c) for c in pip_calls)


def test_the_module_docstring_says_the_lock():
    src = (ROOT / "bundling" / "build.py").read_text(encoding="utf-8")
    head = src.split('"""', 2)[1]
    assert "requirements-lock.txt" in head
    assert "pip-install\n       requirements.txt" not in head

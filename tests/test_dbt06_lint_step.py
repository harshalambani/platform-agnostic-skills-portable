"""
tests/test_dbt06_lint_step.py -- DBT-06: CI runs ruff on crash-type mistakes only.

Guards: the CI step exists, comes before the test run, pins ruff and has no tolerance; the ruff
config ignores exactly the three clutter rules (and F811 in tests/); ruff is not in the lock.
Real-run tests use a tmp_path file under the repo's config. They skip only when ruff is not
installed; in CI (PASK_REQUIRE_RUFF=1) a skip is a failure.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
PATHS = ["src", "ui", "scripts", "tests", "bundling"]


def _lint_job_text() -> str:
    text = CI.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = text.index("    name: Lint and test")
    m = re.search(r"\n  [A-Za-z0-9_-]+:\n", text[start:])
    return text[start:start + m.start()] if m else text[start:]


def _step(job: str, name: str) -> str:
    parts = re.split(r"\n      - ", job)
    hit = [p for p in parts if p.startswith(f"name: {name}")]
    assert len(hit) == 1, f"step {name!r} not found exactly once"
    return hit[0]


# ---- the workflow ------------------------------------------------------------------------

def test_the_lint_step_is_in_the_lint_and_test_job_before_the_test_run():
    job = _lint_job_text()
    names = re.findall(r"\n      - name: (.+)", job)
    assert "Lint (crash-type mistakes)" in names
    assert "Run tests (non-build-time-only)" in names
    assert names.index("Lint (crash-type mistakes)") < names.index("Run tests (non-build-time-only)")


def test_the_lint_step_pins_ruff_and_covers_the_paths():
    step = _step(_lint_job_text(), "Lint (crash-type mistakes)")
    assert re.search(r"pip\" install [^\n]*\bruff==\d+\.\d+\.\d+", step)
    assert "ruff-venv" in step and "RUNNER_TEMP" in step            # its own venv
    check = [ln for ln in step.splitlines() if " check " in ln]
    assert len(check) == 1
    for p in PATHS:
        assert re.search(rf"(\s){p}(\s|$)", check[0]), p


def test_NEGATIVE_the_lint_steps_have_no_tolerance():
    job = _lint_job_text()
    for name in ("Lint (crash-type mistakes)", "The lint fails on an undefined name (and the guard tests ran)"):
        step = _step(job, name)
        assert "continue-on-error" not in step
        assert "|| true" not in step and "|| :" not in step
        assert "--exit-zero" not in step and "--fix" not in step
        assert not re.search(r"\n\s+if:", "\n" + step)
        assert "set +e" not in step


def test_NEGATIVE_the_proof_step_has_pipefail_before_the_pytest_line():
    """pytest is piped into tee; without pipefail a failed test would leave the step green."""
    step = _step(_lint_job_text(), "The lint fails on an undefined name (and the guard tests ran)")
    lines = [ln.strip() for ln in step.splitlines()]
    pipefail = [i for i, ln in enumerate(lines) if ln == "set -o pipefail"]
    pytest_line = [i for i, ln in enumerate(lines) if "-m pytest" in ln]
    assert len(pipefail) == 1 and len(pytest_line) == 1
    assert pipefail[0] < pytest_line[0]


def test_the_proof_step_cannot_skip_in_ci():
    step = _step(_lint_job_text(), "The lint fails on an undefined name (and the guard tests ran)")
    assert 'PASK_REQUIRE_RUFF: "1"' in step and "RUFF_BIN" in step
    assert 'grep -q "^PASSED .*test_an_undefined_name_fails_the_lint"' in step
    assert 'grep -q "^SKIPPED"' in step


# ---- the config --------------------------------------------------------------------------

def _ruff_cfg() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]


def test_the_ignore_list_is_exactly_the_three_clutter_rules():
    lint = _ruff_cfg()["lint"]
    assert lint["select"] == ["F"]
    assert sorted(lint["ignore"]) == ["F401", "F541", "F841"]
    assert "extend-ignore" not in lint and "extend-select" not in lint


def test_the_per_file_ignore_is_exactly_f811_in_tests():
    assert _ruff_cfg()["lint"]["per-file-ignores"] == {"tests/**": ["F811"]}


def test_line_length_and_target_version_are_kept():
    cfg = _ruff_cfg()
    assert cfg["line-length"] == 100 and cfg["target-version"] == "py313"


def test_NEGATIVE_ruff_is_not_in_the_lock_or_the_requirements():
    for name in ("requirements-lock.txt", "requirements.txt"):
        text = (ROOT / name).read_text(encoding="utf-8").lower()
        assert not re.search(r"^\s*ruff\b", text, re.M), name


# ---- real runs under the repo's config ---------------------------------------------------

def _ruff() -> str | None:
    return os.environ.get("RUFF_BIN") or shutil.which("ruff")


def _need(reason: str):
    if os.environ.get("PASK_REQUIRE_RUFF") == "1":
        pytest.fail(reason + " (a skip is not allowed in CI)")
    pytest.skip(reason)


def _check(tmp_path: Path, name: str, code: str) -> subprocess.CompletedProcess:
    exe = _ruff()
    if not exe:
        _need("ruff is not installed")
    f = tmp_path / name
    f.write_text(code, encoding="utf-8")
    return subprocess.run([exe, "check", "--no-cache", "--config", str(ROOT / "pyproject.toml"), str(f)],
                          capture_output=True, text=True, timeout=120)


def test_an_undefined_name_fails_the_lint(tmp_path):      # NEGATIVE
    cp = _check(tmp_path, "m.py", "def f():\n    return misspelt_name\n")
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert "F821" in cp.stdout


def test_an_unused_import_passes_the_lint(tmp_path):
    cp = _check(tmp_path, "m.py", "import os\n")
    assert cp.returncode == 0, cp.stdout + cp.stderr


def test_an_unused_variable_and_a_plain_f_string_pass_the_lint(tmp_path):
    cp = _check(tmp_path, "m.py", "def f():\n    x = 1\n    return f'plain'\n")
    assert cp.returncode == 0, cp.stdout + cp.stderr


def test_a_duplicate_definition_outside_tests_fails_the_lint(tmp_path):      # NEGATIVE
    cp = _check(tmp_path, "m.py", "def f():\n    return 1\n\n\ndef f():\n    return 2\n")
    assert cp.returncode == 1, cp.stdout + cp.stderr
    assert "F811" in cp.stdout

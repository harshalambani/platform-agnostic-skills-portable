"""YE-03: the packaged-app import check.

src/agents/_packaged_import_check.py imports every skill's modules and exits
non-zero on any failure. bundling/build.py runs it with the frozen
pa_skills.exe after PyInstaller, through the exe's script dispatch
(ui/webui.py: _maybe_dispatch_script). These tests cover the check in source
mode and the build step around it.
"""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest

from bundling import build as bld

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "src" / "agents"
CHECK = AGENTS / "_packaged_import_check.py"


def _run(*args: str, extra_path: Path | None = None) -> subprocess.CompletedProcess:
    """Run the check as a script, with `src` (and a synthetic tree's parent) on
    PYTHONPATH, the way the frozen app has its bundled root on the path."""
    import os
    paths = [str(ROOT / "src")] + ([str(extra_path)] if extra_path else [])
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(paths))
    return subprocess.run([sys.executable, str(CHECK), *args],
                          capture_output=True, text=True, cwd=ROOT, env=env, timeout=300)


def _skill(root: Path, name: str, body: str) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "__init__.py").write_text("", encoding="utf-8")
    (d / "agent.py").write_text(body, encoding="utf-8")
    (d / "skill.yaml").write_text(
        f'name: "{name}"\ndisplay_name: "{name}"\ndescription: "x"\n'
        f'mode: "direct"\nentry_point: "agent:run"\n', encoding="utf-8")


def _tree(tmp_path: Path, package: str = "ye03synth") -> Path:
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# Source mode.
# ---------------------------------------------------------------------------

def test_the_check_passes_on_the_real_tree():
    res = _run()
    assert res.returncode == 0, res.stdout + res.stderr
    assert "0 failed" in res.stdout
    assert "FAIL" not in res.stdout


def test_a_missing_import_fails_and_names_the_module(tmp_path):
    root = _tree(tmp_path)
    _skill(root, "skill_ok", "import json\n\ndef run():\n    return json.dumps({})\n")
    _skill(root, "skill_bad", "import ye03_module_that_does_not_exist\n\ndef run():\n    pass\n")
    res = _run(str(root), "ye03synth", extra_path=tmp_path)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "FAIL skill_bad" in res.stdout
    assert "ye03_module_that_does_not_exist" in res.stdout
    assert "FAIL skill_ok" not in res.stdout
    assert "1 failed" in res.stdout


def test_an_import_that_exits_counts_as_a_failure(tmp_path):
    root = _tree(tmp_path)
    _skill(root, "skill_quits", "import sys\nsys.exit(3)\n")
    res = _run(str(root), "ye03synth", extra_path=tmp_path)
    assert res.returncode == 1
    assert "FAIL skill_quits" in res.stdout


def test_a_skill_that_imports_cleanly_passes(tmp_path):
    root = _tree(tmp_path)
    _skill(root, "skill_a", "import filecmp\n\ndef run():\n    return filecmp\n")
    res = _run(str(root), "ye03synth", extra_path=tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "FAIL" not in res.stdout


def test_a_tree_with_no_skill_does_not_pass(tmp_path):
    root = _tree(tmp_path)
    res = _run(str(root), "ye03synth", extra_path=tmp_path)
    assert res.returncode == 2
    assert "no skill.yaml" in res.stdout


def test_the_check_never_calls_run(tmp_path):
    root = _tree(tmp_path)
    marker = tmp_path / "ran.txt"
    _skill(root, "skill_a",
           f"def run():\n    open({str(marker)!r}, 'w').write('x')\n")
    res = _run(str(root), "ye03synth", extra_path=tmp_path)
    assert res.returncode == 0
    assert not marker.exists()


def test_the_exe_dispatch_runs_the_check_and_returns_its_exit_code():
    """The seam the build uses: `pa_skills.exe <script>` goes through
    ui.webui._maybe_dispatch_script, here exercised in source mode."""
    import os
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "src")]))
    res = subprocess.run(
        [sys.executable, "-c",
         "import sys; from ui import webui; "
         "sys.exit(webui._maybe_dispatch_script([sys.argv[1]]))", str(CHECK)],
        capture_output=True, text=True, cwd=ROOT, env=env, timeout=300)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "0 failed" in res.stdout


# ---------------------------------------------------------------------------
# The build step.
# ---------------------------------------------------------------------------

def _fake_app(tmp_path: Path) -> Path:
    app = tmp_path / "PASkills"
    (app / "_internal" / "agents").mkdir(parents=True)
    (app / "pa_skills.exe").write_bytes(b"")
    (app / "_internal" / "agents" / "_packaged_import_check.py").write_text("", encoding="utf-8")
    return app


def _patch_run(monkeypatch, rc: int, out: str = "", err: str = ""):
    calls: list = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)

    monkeypatch.setattr(bld.subprocess, "run", fake_run)
    return calls


def test_build_step_runs_the_exe_on_the_bundled_check(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    calls = _patch_run(monkeypatch, 0, "import check: 3 of 3 skill modules imported, 0 failed\n")
    bld.step4c_packaged_import_check(app, bld._Log(False))
    assert len(calls) == 1
    assert calls[0][0].endswith("pa_skills.exe")
    assert calls[0][1].replace("\\", "/").endswith("_internal/agents/_packaged_import_check.py")


def test_build_step_fails_the_build_on_a_failed_import(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    _patch_run(monkeypatch, 1, "FAIL skill_year_end_close: agents.x.agent: "
                               "ModuleNotFoundError: No module named 'filecmp'\n")
    with pytest.raises(SystemExit) as exc:
        bld.step4c_packaged_import_check(app, bld._Log(False))
    assert exc.value.code == 2


def test_build_step_does_not_pass_on_an_empty_report(tmp_path, monkeypatch):
    app = _fake_app(tmp_path)
    _patch_run(monkeypatch, 0, "")
    with pytest.raises(SystemExit) as exc:
        bld.step4c_packaged_import_check(app, bld._Log(False))
    assert exc.value.code == 2


def test_build_step_fails_when_the_exe_or_the_script_is_missing(tmp_path, monkeypatch):
    calls = _patch_run(monkeypatch, 0, "ok\n")
    with pytest.raises(SystemExit) as exc:
        bld.step4c_packaged_import_check(tmp_path / "nowhere", bld._Log(False))
    assert exc.value.code == 2
    assert calls == []


def test_build_main_runs_the_check_right_after_pyinstaller():
    src = (ROOT / "bundling" / "build.py").read_text(encoding="utf-8")
    body = src[src.index("def main("):]
    assert body.index("step4_run_pyinstaller(py, log)") < body.index(
        "step4c_packaged_import_check(app_dir, log)") < body.index("step4b_licenses_bundle(")

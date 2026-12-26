"""PERF-09: a skill's helper script runs without loading the screen part.

ui/webui.py is started as a real child process. The child sets sys._MEIPASS to a
made-up folder under tmp_path, so the scripts it may run are that folder's
agents\\ subfolder and nothing is written into the repository. At exit the child
reports which of the heavy modules it loaded.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEBUI = ROOT / "ui" / "webui.py"
HEAVY = ("gradio", "ui._health", "ui._update", "ui._firstwindow", "webview")

# argv: <webui.py> <made-up _MEIPASS> <stand-in window: yes|no> [app arguments]
DRIVER = """
import atexit, json, runpy, sys, types

webui, meipass, stand_in, args = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
atexit.register(lambda: print("LOADED " + json.dumps(
    [m for m in %r if m in sys.modules]), flush=True))
if stand_in == "yes":
    import ui

    def run(argv):
        print("WINDOW " + json.dumps(argv), flush=True)
        raise SystemExit(42)

    fake = types.ModuleType("ui._firstwindow")
    fake.run = run
    sys.modules["ui._firstwindow"] = ui._firstwindow = fake
sys._MEIPASS = meipass
sys.argv = [webui] + args
runpy.run_path(webui, run_name="__main__")
""" % (HEAVY,)

SCRIPT = """
import json, pathlib, sys
pathlib.Path(__file__).with_suffix(".ran").write_text("ran")
print("ARGS " + json.dumps(sys.argv[1:]), flush=True)
if "three" in sys.argv:
    sys.exit(3)
if "boom" in sys.argv:
    raise RuntimeError("made-up failure")
"""


def _script(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCRIPT, encoding="utf-8")
    return path


def _child(tmp_path: Path, code: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    env["PA_SKILLS_NO_WINDOW"] = "1"
    env["PA_SKILLS_NO_BROWSER"] = "1"
    # Not tmp_path itself: its agents\\ folder would hide the real agents package.
    work = tmp_path / "cwd"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-c", code, *args], cwd=str(work), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600,
    )


def _start(tmp_path: Path, *app_args: str, stand_in: bool = False):
    return _child(tmp_path, DRIVER, str(WEBUI), str(tmp_path),
                  "yes" if stand_in else "no", *app_args)


def _line(result, tag: str):
    for line in result.stdout.splitlines():
        if line.startswith(tag + " "):
            return json.loads(line[len(tag) + 1:])
    return None


@pytest.mark.parametrize("word, code", [("fine", 0), ("three", 3), ("boom", 1)])
def test_helper_runs_and_loads_nothing_of_the_screen(tmp_path, word, code):
    script = _script(tmp_path / "agents" / "x.py")
    result = _start(tmp_path, str(script), word, "--a b")
    assert result.returncode == code, result.stderr
    assert _line(result, "ARGS") == [word, "--a b"]
    assert _line(result, "LOADED") == []
    if word == "boom":
        assert "Traceback" in result.stderr and "made-up failure" in result.stderr
    else:
        assert "Traceback" not in result.stderr


@pytest.mark.parametrize("where", ["outside", "dot-dot", "name-starts-alike"])
def test_script_outside_the_folder_is_refused(tmp_path, where):
    (tmp_path / "agents").mkdir()
    if where == "name-starts-alike":
        script = _script(tmp_path / "agents_x" / "y.py")
        asked = str(script)
    else:
        script = _script(tmp_path / "outside.py")
        asked = str(script)
        if where == "dot-dot":
            asked = os.path.join(str(tmp_path), "agents", "..", "outside.py")
    result = _start(tmp_path, asked)
    assert result.returncode == 1, result.stderr
    assert "rejecting script dispatch" in result.stderr
    assert not script.with_suffix(".ran").exists()
    assert _line(result, "ARGS") is None
    assert _line(result, "LOADED") == []


@pytest.mark.parametrize("app_args", [["missing"], []])
def test_other_starts_go_on_to_the_window(tmp_path, app_args):
    args = [str(tmp_path / "agents" / "no_such.py")] if app_args else []
    result = _start(tmp_path, *args, stand_in=True)
    assert result.returncode == 42, result.stderr
    assert _line(result, "WINDOW") == args
    assert "rejecting script dispatch" not in result.stderr


def test_main_still_dispatches(tmp_path):
    script = _script(tmp_path / "agents" / "x.py")
    code = (
        "import sys\n"
        "from ui import webui\n"
        "sys._MEIPASS = sys.argv[1]\n"
        "raise SystemExit(webui.main([sys.argv[2], 'three']))\n"
    )
    result = _child(tmp_path, code, str(tmp_path), str(script))
    assert result.returncode == 3, result.stderr
    assert _line(result, "ARGS") == ["three"]


def test_source_order_in_the_first_main_block():
    source = WEBUI.read_text(encoding="utf-8")
    block = source[source.index('if __name__ == "__main__":'):]
    block = block[:block.index("\nfrom ui import _tracing_off")]
    order = [block.index(text) for text in (
        "from ui import _tracing_off",
        "_suppress_console_windows()",
        "_maybe_dispatch_script(sys.argv[1:])",
        "from ui import _firstwindow",
    )]
    assert order == sorted(order)
    assert source.count("PROJECT_ROOT = Path(") == 1

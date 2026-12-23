"""DBT-04: small clean-ups, each with a negative test. Synthetic only.

1. test temp folders: test_doc08_help_quotes leaves no doc08- folder behind.
2. no invalid escape sequence anywhere under src/ and ui/ (the packaged app logs a
   SyntaxWarning at every start for each one).
3. the background endpoint probe does nothing under test, and still probes in the app.
4. the zoom script is passed to launch(), not to gr.Blocks(): building the app raises
   no head warning, and a launched app still serves the script.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ---- 1. no doc08- folder left in the temp folder -------------------------------

def test_the_help_quotes_module_leaves_no_doc08_folder_in_the_temp_folder(tmp_path):   # NEGATIVE
    """Run the one test that used to make a doc08- folder in a child pytest whose temp
    folder is a fresh empty one. Fails if a mkdtemp(prefix="doc08-") comes back."""
    sandbox = tmp_path / "sandbox-temp"
    sandbox.mkdir()
    env = dict(os.environ, TMP=str(sandbox), TEMP=str(sandbox), TMPDIR=str(sandbox))
    cp = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-k", "wrong_book_message",
         str(ROOT / "tests" / "test_doc08_help_quotes.py")],
        env=env, capture_output=True, text=True, timeout=300, cwd=str(ROOT), stdin=subprocess.DEVNULL)
    assert cp.returncode == 0, cp.stdout[-1500:] + cp.stderr[-500:]
    assert "1 passed" in cp.stdout, cp.stdout[-1500:]
    left = [p.name for p in sandbox.rglob("*") if p.is_dir() and p.name.lower().startswith("doc08-")]
    assert not left, "folders left in the temp folder: %s" % left


def test_the_doc08_test_no_longer_uses_mkdtemp():                                      # NEGATIVE
    src = (ROOT / "tests" / "test_doc08_help_quotes.py").read_text(encoding="utf-8")
    assert "mkdtemp" not in src


# ---- 2. no invalid escape sequence under src/ or ui/ ---------------------------------

def _compile_all_with_warnings_as_errors(root: Path) -> list[tuple[str, str]]:
    bad = []
    for sub in ("src", "ui"):
        for p in sorted((root / sub).rglob("*.py")):
            with warnings.catch_warnings():
                warnings.simplefilter("error", SyntaxWarning)
                try:
                    compile(p.read_text(encoding="utf-8"), str(p), "exec")
                except (SyntaxWarning, SyntaxError) as e:
                    bad.append((str(p.relative_to(root)), str(e)[:100]))
    return bad


def test_no_python_file_under_src_or_ui_has_an_invalid_escape_sequence():              # NEGATIVE
    assert _compile_all_with_warnings_as_errors(ROOT) == []


def test_the_escape_scan_does_catch_an_invalid_escape(tmp_path):                       # NEGATIVE
    (tmp_path / "src").mkdir()
    (tmp_path / "ui").mkdir()
    (tmp_path / "src" / "m.py").write_text('"""Data\\settings\\config.yaml"""\n', encoding="utf-8")
    bad = _compile_all_with_warnings_as_errors(tmp_path)
    assert [b[0] for b in bad] == [str(Path("src") / "m.py")]


# ---- 3. the background probe: silent under test, unchanged in the app ---------------------

_CHILD = r'''
import os, socket, sys, tempfile, threading
from pathlib import Path
root = Path(sys.argv[1])
for p in (root / "src", root, root / "tests"):
    sys.path.insert(0, str(p))
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen(8)
port = srv.getsockname()[1]
threading.Thread(target=lambda: [srv.accept() for _ in range(200)], daemon=True).start()
from ui import _config
_config.load_portable_config = lambda path=None: {"endpoints": {
    "s%d" % i: {"provider": "ollama", "base_url": "http://127.0.0.1:%d/e%d" % (port, i)} for i in range(20)}}
import ui.webui  # starts the early probe thread, as importing it always does
import pytest
from scripted_llm import ScriptedLLM
mp = pytest.MonkeyPatch()
h = ScriptedLLM(mp, Path(sys.argv[2]))
for th in threading.enumerate():
    if th.name == "health-prime":
        th.join(timeout=3)
print("ATTEMPTS", len(h.http_attempts), flush=True)
mp.undo()
os._exit(0)
'''


def _guard_attempts(tmp_path, flag: bool) -> int:
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    scratch = tmp_path / "llm-scratch"
    scratch.mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONPATH="")
    env.pop("PASK_NO_BACKGROUND_PROBE", None)
    if flag:
        env["PASK_NO_BACKGROUND_PROBE"] = "1"
    cp = subprocess.run([sys.executable, str(script), str(ROOT), str(scratch)], env=env, capture_output=True,
                        text=True, timeout=240, cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    lines = [l for l in cp.stdout.splitlines() if l.startswith("ATTEMPTS ")]
    assert lines, cp.stdout[-1000:] + cp.stderr[-1000:]
    return int(lines[-1].split()[1])


def _temp_entries() -> set:
    import tempfile
    top = tempfile.gettempdir()
    return {n for n in os.listdir(top)
            if os.path.isfile(os.path.join(top, n, "settings", "config.yaml"))}


def test_the_probe_tests_leave_nothing_new_in_the_system_temp_folder(tmp_path):   # NEGATIVE
    """DBT-08: the child process used to make a folder with mkdtemp() and never remove it, one per
    run of the two probe tests. Scoped to these two runs: snapshot the folders in the temp folder that hold settings/config.yaml (the leak's signature,
    never opened), run both, compare."""
    before = _temp_entries()
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    _guard_attempts(tmp_path / "on", flag=True)
    _guard_attempts(tmp_path / "off", flag=False)
    left = _temp_entries() - before
    assert not left, f"left in the system temp folder: {sorted(left)}"


def test_with_the_switch_on_a_configured_endpoint_is_not_probed_during_a_guarded_test(tmp_path):   # NEGATIVE
    assert _guard_attempts(tmp_path, flag=True) == 0


def test_with_the_switch_off_the_same_setup_does_reach_the_guard(tmp_path):
    """The control for the test above: without the switch the guard does catch the probe,
    so the test above is not blind."""
    assert _guard_attempts(tmp_path, flag=False) > 0


def test_conftest_sets_the_switch_for_the_whole_run():
    assert os.environ.get("PASK_NO_BACKGROUND_PROBE") == "1"


def test_prime_async_with_the_switch_on_returns_its_thread_and_probes_nothing(monkeypatch):   # NEGATIVE
    from ui import _health
    monkeypatch.setenv("PASK_NO_BACKGROUND_PROBE", "1")
    calls = []
    with patch.object(_health, "_check_uncached", lambda ep: calls.append(ep)):
        t = _health.prime_async([{"provider": "ollama", "base_url": "http://127.0.0.1:1"}])
        t.join(timeout=5)
    assert isinstance(t, threading.Thread) and not t.is_alive()
    assert calls == []


def test_prime_async_with_the_switch_off_still_probes_as_the_app_does(monkeypatch):
    from ui import _health
    monkeypatch.delenv("PASK_NO_BACKGROUND_PROBE", raising=False)
    _health.clear_result_cache()
    calls = []

    def fake(ep):
        calls.append(ep["base_url"])
        return _health.HealthResult(ok=True, status="ok", detail="fake")

    try:
        with patch.object(_health, "_check_uncached", fake):
            _health.prime_async([{"provider": "ollama", "base_url": "http://127.0.0.1:2"}]).join(timeout=5)
    finally:
        _health.clear_result_cache()
    assert calls == ["http://127.0.0.1:2"]


def test_the_app_code_never_sets_the_switch():                                          # NEGATIVE
    for sub in ("ui", "src", "bundling"):
        for p in (ROOT / sub).rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            if p.name == "_health.py":
                continue
            assert "PASK_NO_BACKGROUND_PROBE" not in text, p


# ---- 4. head belongs to launch() -------------------------------------------------------

def test_building_the_app_raises_no_head_warning(monkeypatch):                           # NEGATIVE
    """The warnings Gradio raises while the Blocks object is constructed are recorded
    right around that call (a warning raised inside build_app is otherwise not seen
    by an outer recorder). With head back in the constructor this finds the warning."""
    import gradio as gr
    from ui import webui
    real_init = gr.Blocks.__init__
    seen = []

    def recording_init(self, *a, **k):
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            real_init(self, *a, **k)
        seen.extend(str(w.message) for w in rec)

    monkeypatch.setattr(gr.Blocks, "__init__", recording_init)
    webui.build_app(launch=False)
    assert [m for m in seen if "head" in m.lower()] == []


def test_the_recorder_does_see_a_head_given_to_the_constructor(monkeypatch):
    """Control for the test above: Gradio does warn for head in the constructor."""
    import gradio as gr
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        with gr.Blocks(head="<b></b>"):
            pass
    assert [w for w in rec if "head" in str(w.message).lower()]


def test_the_launch_call_carries_the_zoom_script_and_a_launched_app_serves_it(tmp_path, monkeypatch):   # NEGATIVE
    import gradio as gr
    from ui import webui
    monkeypatch.setenv("PA_SKILLS_NO_BROWSER", "1")
    monkeypatch.setenv("PA_SKILLS_PORT_FILE", str(tmp_path / "port.json"))
    real = gr.Blocks.launch
    seen: dict = {}

    def spy(self, *a, **kw):
        seen["head"] = kw.get("head")
        kw["prevent_thread_lock"] = True
        kw["inbrowser"] = False
        kw["quiet"] = True
        try:
            out = real(self, *a, **kw)
            with urllib.request.urlopen("http://127.0.0.1:%d/" % kw["server_port"], timeout=30) as r:
                seen["status"] = r.status
                seen["page"] = r.read().decode("utf-8", "replace")
        finally:
            self.close()
        return out

    monkeypatch.setattr(gr.Blocks, "launch", spy)
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        webui.build_app(launch=True)
    assert seen.get("head") == webui._ZOOM_HEAD
    assert seen["status"] == 200
    assert 'paskills.zoom' in seen["page"]
    assert [str(w.message) for w in rec if "head" in str(w.message).lower()] == []


def test_the_blocks_constructor_is_not_given_head():                                     # NEGATIVE
    src = (ROOT / "ui" / "webui.py").read_text(encoding="utf-8")
    assert "gr.Blocks(title=APP_TITLE, analytics_enabled=False, head=" not in src
    assert "head=_ZOOM_HEAD," in src

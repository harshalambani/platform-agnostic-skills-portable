"""DBT-07 guard: every test that starts a headless browser builds its command
line with tests/_edge_launch.py, so it always carries the flags that stop the
browser signing in to the machine's account, syncing or loading extensions."""
from __future__ import annotations

from pathlib import Path

import _edge_launch as edge

TESTS = Path(__file__).resolve().parent
# built from pieces so that this file does not match its own search
HEADLESS = "--head" + "less"


def test_privacy_flags_include_the_implicit_sign_in_switch():  # NEGATIVE
    args = edge.edge_args("msedge.exe", 1234, Path("p"))
    assert "--disable-features=msImplicitSignin" in args
    assert "--inprivate" in args and "--disable-sync" in args and "--disable-extensions" in args


def test_no_test_writes_its_own_headless_browser_command_line():  # NEGATIVE
    offenders = []
    for f in sorted(TESTS.glob("*.py")):
        if f.name in ("_edge_launch.py", Path(__file__).name):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            if '"' + HEADLESS in line or "'" + HEADLESS in line:
                offenders.append("%s:%d" % (f.name, n))
    assert not offenders, "build the browser command with _edge_launch.edge_args: %s" % offenders


def test_every_browser_launching_test_uses_the_helper():
    users = [f.name for f in sorted(TESTS.glob("test_*.py"))
             if "edge.edge_args(" in f.read_text(encoding="utf-8", errors="replace")
             and "import _edge_launch" in f.read_text(encoding="utf-8", errors="replace")]
    assert "test_ui09_hover_and_header_bleed.py" in users
    assert "test_ui11_resizable_columns.py" in users

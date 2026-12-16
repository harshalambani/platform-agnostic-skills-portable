"""UI-60: every input on a lazily built screen is usable.

Gradio's page leaves a control display-only when `interactive` is unset, it has a
preset value, and the build did not see it as an event input. The deferred tab groups
are built that way, so every input-capable control sets `interactive` explicitly.

Synthetic only. Nothing here reads user data.
"""
from __future__ import annotations

import ast
import inspect
import json
import socket
import textwrap
import time
import uuid
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent

import gradio as gr  # noqa: E402

from ui import _lazy_tabs, webui  # noqa: E402
from ui.tabs import _generic  # noqa: E402


def _input_capable_names() -> frozenset:
    """Every gradio component whose `interactive` defaults to None (auto)."""
    out = set()
    for name in dir(gr):
        obj = getattr(gr, name)
        if inspect.isclass(obj) and issubclass(obj, gr.blocks.Block):
            try:
                p = inspect.signature(obj.__init__).parameters.get("interactive")
            except (TypeError, ValueError):
                continue
            if p is not None and p.default is None:
                out.add(name)
    return frozenset(out)


INPUT_NAMES = _input_capable_names()


def unset_interactive_calls(source: str) -> list[tuple[int, str]]:
    """(line, component) for each input-capable gradio call with no `interactive=` keyword."""
    hits = []
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "gr":
            name = f.attr
        elif isinstance(f, ast.Name):
            name = f.id
        else:
            continue
        if name in INPUT_NAMES and "interactive" not in {k.arg for k in n.keywords}:
            hits.append((n.lineno, name))
    return sorted(hits)


# ------------------------------------------------------------------ guard ---

def test_guard_covers_the_input_kinds():
    assert {"Textbox", "Dropdown", "Radio", "Number", "Checkbox", "CheckboxGroup", "Slider",
            "File", "Dataframe", "Code", "DateTime", "MultimodalTextbox", "ColorPicker",
            "Image"} <= INPUT_NAMES
    assert not ({"Button", "Markdown", "HTML", "State", "DownloadButton"} & INPUT_NAMES)


def test_no_input_control_leaves_interactive_unset():
    bad = []
    for p in sorted((ROOT / "ui").rglob("*.py")):
        for line, name in unset_interactive_calls(p.read_text(encoding="utf8")):
            bad.append(f"{p.relative_to(ROOT).as_posix()}:{line} gr.{name}")
    assert not bad, "interactive= must be set explicitly:\n" + "\n".join(bad)


def test_guard_fails_on_a_synthetic_unset_control():  # NEGATIVE
    src = textwrap.dedent("""
        import gradio as gr
        a = gr.Textbox(label="x", value="preset")
        b = gr.Dropdown(choices=["a"], value="a", **kw)
        c = gr.Number(value=1, interactive=True)
        d = gr.Textbox(interactive=False)
        e = gr.Button("go")
        f = gr.Markdown("m")
    """)
    assert unset_interactive_calls(src) == [(3, "Textbox"), (4, "Dropdown")]


def test_guard_accepts_explicit_flags():
    src = "import gradio as gr\nx = gr.File(interactive=True)\ny = gr.Textbox(interactive=False)\n"
    assert unset_interactive_calls(src) == []


# ----------------------------------------------------------- lazy build ---

def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _render_deps(cfg):
    return [d for d in cfg["dependencies"]
            if d.get("render_id") is not None and d.get("rendered_in") is None]


def _load_all_groups(base: str, cfg: dict) -> list[dict]:
    """Fire every deferred group the way a page load does; return their components."""
    sh = uuid.uuid4().hex
    deps = _render_deps(cfg)
    for d in deps:
        r = httpx.post(f"{base}/gradio_api/queue/join", timeout=30, json={
            "data": [], "fn_index": d["id"], "session_hash": sh, "trigger_id": None})
        assert r.status_code == 200
    comps, got = [], 0
    deadline = time.time() + 120
    with httpx.stream("GET", f"{base}/gradio_api/queue/data?session_hash={sh}", timeout=120) as r:
        for line in r.iter_lines():
            if time.time() > deadline:
                break
            if not line.startswith("data:"):
                continue
            m = json.loads(line[5:])
            if m.get("msg") == "process_completed":
                assert m.get("success"), m
                rc = m["output"].get("render_config")
                if rc is not None:
                    comps.extend(rc["components"])
                got += 1
                if got >= len(deps):
                    break
    assert got == len(deps)
    return comps


@pytest.fixture(scope="module")
def lazy():
    mp = pytest.MonkeyPatch()
    mp.setattr(_generic, "_refresh_models", lambda **kw: [("m1 (tools)", "m1")])
    mp.setattr(_generic, "_default_model_value", lambda ch: "m1")
    app = webui.build_app(launch=False, lazy=True)
    port = _free_port()
    app.launch(server_name="127.0.0.1", server_port=port, prevent_thread_lock=True, quiet=True)
    try:
        cfg = app.get_config_file()
        comps = _load_all_groups(f"http://127.0.0.1:{port}", cfg)
        yield {"cfg": cfg, "deferred": comps}
    finally:
        app.close()
        mp.undo()


_INPUT_TYPES = {"textbox", "dropdown", "radio", "number", "checkbox", "checkboxgroup", "slider",
                "file", "dataframe", "code", "datetime", "colorpicker", "image", "multimodaltextbox"}


def _find(comps, ctype, label_prefix):
    got = [c for c in comps if c["type"] == ctype and (c["props"].get("label") or "").startswith(label_prefix)]
    assert got, (ctype, label_prefix)
    return got


def test_the_deferred_groups_built(lazy):
    assert len(lazy["deferred"]) > 500
    assert len(_render_deps(lazy["cfg"])) >= 9


@pytest.mark.parametrize("ctype,label", [
    ("dropdown", "Entity"),                       # Year-End Close (and the others)
    ("dropdown", "Closing financial year"),       # Year-End Close
    ("dropdown", "Display regime default"),       # Advance Tax
    ("dropdown", "Status"),
    ("textbox", "As of (YYYY-MM-DD)"),
    ("radio", "Method for this estimate"),
    ("textbox", "GnuCash journal CSV output path"),                       # Partner
    ("textbox", "Year-end share-of-profit accrual journal CSV output path"),
])
def test_named_inputs_are_interactive_in_the_lazy_build(lazy, ctype, label):
    for c in _find(lazy["deferred"], ctype, label):
        assert c["props"]["interactive"] is True, (ctype, label)


def test_no_input_in_the_launched_page_is_left_unset(lazy):
    """The rendered config itself: nothing input-capable carries interactive=None."""
    unset = [(c["type"], c["props"].get("label"))
             for c in [*lazy["deferred"], *lazy["cfg"]["components"]]
             if c["type"] in _INPUT_TYPES and c["props"].get("interactive") is None]
    assert unset == []


def test_read_only_controls_stay_read_only_in_the_lazy_build(lazy):  # NEGATIVE
    (src,) = _find(lazy["deferred"], "textbox", "Where each last-year figure came from")[:1]
    assert src["props"]["interactive"] is False
    for c in _find(lazy["deferred"], "textbox", "Saved file path"):
        assert c["props"]["interactive"] is False
    dls = [c for c in lazy["deferred"] if c["type"] == "downloadbutton"]
    assert dls and all(c["props"]["interactive"] is False for c in dls)
    (confirm2,) = _find(lazy["deferred"], "checkbox", "I confirm I want to delete this entity")[:1]
    assert confirm2["props"]["interactive"] is False

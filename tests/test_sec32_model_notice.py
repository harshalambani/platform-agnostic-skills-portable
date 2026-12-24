"""SEC-32: the app says when the chosen AI model runs on the internet.

Made-up addresses, hosts and models only. Nothing here opens a network
connection: every function of ui/_health that could is patched to raise.
"""
from __future__ import annotations

import re
from pathlib import Path

import gradio as gr
import pytest

from agents import llm_model_params as lmp
from agents.registry import discover
from ui import _config, _health, webui
from ui.tabs import _generic
from ui.tabs import settings as tab_settings

ROOT = Path(__file__).resolve().parent.parent

HOSTED = "https://api.example.com/v1"
LOCAL = "http://localhost:11434"
RUN_SENTENCE = ("This model runs on the internet, not on this PC. "
                "The text this skill sends to the AI goes to {d}.")
SET_HOSTED = "This service is on the internet. Skills that use it send their text to {d}."
SET_LOCAL_CLOUD = ("The default model of this service runs on the internet. "
                   "Skills that use it send their text to Ollama's cloud.")


# ------------------------------------------------------------ the one rule ---

@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:11434",
                                 "http://192.168.1.5:11434", "http://10.0.0.5:11434"])
def test_a_local_or_private_address_with_an_ordinary_model_says_nothing(url):
    assert lmp.ai_destination(url, "gemma4") == ""
    assert lmp.ai_destination(url) == ""
    assert lmp.run_screen_notice(url, "gemma4") == ""


@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:11434",
                                 "http://192.168.1.5:11434", "http://10.0.0.5:11434"])
@pytest.mark.parametrize("model", ["x:cloud", "x:20b-cloud", "X:CLOUD"])
def test_a_cloud_model_behind_a_local_address_goes_to_ollamas_cloud(url, model):
    assert lmp.ai_destination(url, model) == "Ollama's cloud"


@pytest.mark.parametrize("model", ["cloud-model:7b", "mycloud", "cloudy:cloud7"])
def test_NEGATIVE_a_name_that_only_contains_cloud_is_not_a_cloud_model(model):
    assert lmp.ai_destination(LOCAL, model) == ""


def test_a_hosted_address_gives_its_host_and_the_host_wins_over_the_model():
    assert lmp.ai_destination(HOSTED, "gpt-x") == "api.example.com"
    assert lmp.ai_destination(HOSTED, "x:cloud") == "api.example.com"


def test_NEGATIVE_a_port_user_name_or_password_never_shows():
    url = "https://user:pass@api.example.com:8443/v1"
    assert lmp.ai_destination(url, "m") == "api.example.com"
    for text in (lmp.run_screen_notice(url, "m"), lmp.settings_notice(url, "m")):
        assert text
        for secret in ("user", "pass", "8443"):
            assert secret not in text


@pytest.mark.parametrize("url", ["", "not a url", None, "http://", "://x"])
def test_an_empty_or_unreadable_address_gives_nothing(url):
    assert lmp.ai_destination(url, "x:cloud") == ""
    assert lmp.ai_destination(url, "") == ""
    assert lmp.run_screen_notice(url, "x:cloud") == ""
    assert lmp.settings_notice(url, "x:cloud") == ""


def test_the_exact_sentences():
    assert lmp.run_screen_notice(HOSTED, "m") == RUN_SENTENCE.format(d="api.example.com")
    assert lmp.run_screen_notice(LOCAL, "x:cloud") == RUN_SENTENCE.format(d="Ollama's cloud")
    assert lmp.settings_notice(HOSTED, "m") == SET_HOSTED.format(d="api.example.com")
    assert lmp.settings_notice(LOCAL, "x:cloud") == SET_LOCAL_CLOUD
    assert lmp.settings_notice(LOCAL, "gemma4") == ""
    assert lmp.settings_notice(LOCAL, "") == ""


def test_the_rule_never_looks_a_name_up():
    import socket
    real = socket.getaddrinfo
    socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(AssertionError("lookup"))
    try:
        assert lmp.ai_destination("https://api.example.com", "m") == "api.example.com"
    finally:
        socket.getaddrinfo = real


# --------------------------------------------------------------- the pages ---

def test_the_old_sentences_are_gone_from_both_pages():
    privacy = (ROOT / "docs" / "privacy" / "index.html").read_text(encoding="utf-8")
    help_html = (ROOT / "bundling" / "templates" / "help.html").read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", privacy)
    assert "your data never leaves your machine" not in flat
    assert "connect the App to an external AI (LLM) endpoint" not in flat
    assert "Last updated: 10 July 2026" not in flat
    assert "Ollama cloud model" in flat and ":cloud" in flat and "-cloud" in flat
    assert "Ollama&#x27;s own privacy" not in flat and "Ollama's own privacy policy" in flat
    flat_help = re.sub(r"\s+", " ", help_html)
    assert "Everything runs locally on your machine." not in flat_help
    assert "unless you configure a remote endpoint yourself" not in flat_help
    assert "The app itself runs on your machine." in flat_help
    assert "Ollama cloud model" in flat_help


# ---------------------------------------------------------- the built app ---

class Cfg:
    """A made-up config the whole UI reads while the tests run."""
    data: dict = {}


def _set(active, endpoints):
    Cfg.data = {"active_endpoint": active, "endpoints": endpoints}


EP_HOSTED = {"provider": "openai_compatible", "base_url": HOSTED, "default_model": "gpt-x"}
EP_LOCAL = {"provider": "ollama", "base_url": LOCAL, "default_model": "gemma4"}
EP_LOCAL_CLOUD = {"provider": "ollama", "base_url": LOCAL, "default_model": "big:cloud"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the notice must never probe the network")
    for name in ("_get_json", "_post_json", "check", "check_cached", "check_with_model",
                 "probe_model", "get_model_choices", "get_model_choices_if_known",
                 "_check_uncached"):
        monkeypatch.setattr(_health, name, boom)
    # the start-up prime (existing behaviour) is a no-op here: it would probe in a thread
    monkeypatch.setattr(_health, "prime_async", lambda *a, **k: None)
    monkeypatch.setattr(_config, "load_portable_config", lambda *a, **k: Cfg.data)
    # The model list itself is stubbed: this file tests the notice, not the list.
    monkeypatch.setattr(_generic, "_refresh_models", lambda **kw: [("m1", "m1"), ("x:cloud", "x:cloud")])
    monkeypatch.setattr(_generic, "_default_model_value", lambda ch: "m1")
    monkeypatch.setattr(_generic, "_startup_model_choices",
                        lambda: ([("m1", "m1"), ("x:cloud", "x:cloud")], "m1"))
    _set("hosted", {"hosted": EP_HOSTED, "local": EP_LOCAL, "lcloud": EP_LOCAL_CLOUD})


@pytest.fixture
def app():
    _set("hosted", {"hosted": EP_HOSTED, "local": EP_LOCAL, "lcloud": EP_LOCAL_CLOUD})
    return webui.build_app(launch=False)


def _model_boxes(app):
    return [b for b in app.blocks.values()
            if isinstance(b, gr.Dropdown) and b.label == "Model"]


def _with_notice(app):
    return [b for b in _model_boxes(app) if getattr(b, "_sec32_notice", None) is not None]


def _fns(app, comp, event):
    return [f for f in app.fns.values() if (comp._id, event) in f.targets]


def _text(update):
    return update["value"] if isinstance(update, dict) else update


def test_every_ai_skill_has_the_notice_under_model_and_no_other_skill(app):
    llm_skills = [s for s in discover(refresh=True) if s.requires.llm]
    assert len(llm_skills) == 8, [s.name for s in llm_skills]
    boxes = _with_notice(app)
    assert len(boxes) == len(llm_skills)
    # NEGATIVE: the boxes of a skill that has no AI step carry none.
    plain = [b for b in _model_boxes(app) if getattr(b, "_sec32_notice", None) is None]
    assert plain and all(b.visible is False for b in plain)
    assert all(b.visible is not False for b in boxes)
    for dd in boxes:
        note = dd._sec32_notice
        assert isinstance(note, gr.Markdown)
        # right under the Model box and above "Refresh model list"
        assert note._id == dd._id + 1
        nxt = app.blocks[note._id + 1]
        assert isinstance(nxt, gr.Button) and nxt.value == "Refresh model list"


def test_the_first_page_holds_the_text_for_the_active_endpoint(app):
    for dd in _with_notice(app):
        assert dd._sec32_notice.value == RUN_SENTENCE.format(d="api.example.com")


def test_the_first_page_is_empty_for_a_local_endpoint():
    _set("local", {"local": EP_LOCAL})
    app = webui.build_app(launch=False)
    boxes = _with_notice(app)
    assert boxes and all(b._sec32_notice.value == "" for b in boxes)


def test_page_load_gives_every_box_its_text_and_a_reload_gives_it_again(app):
    boxes = _with_notice(app)
    notes = [b._sec32_notice for b in boxes]
    loads = [f for f in app.fns.values() if all(n in f.outputs for n in notes)
             and all(b in f.outputs for b in boxes)]
    assert len(loads) == 1, "one page-load event fills the boxes and the notices"
    load = loads[0]
    n = len(load.outputs)
    assert load.outputs[:len(boxes)] == boxes and load.outputs[len(boxes):] == notes
    for _ in range(2):                              # first load, then a reload
        out = load.fn()
        assert len(out) == n
        assert all(_text(o) == RUN_SENTENCE.format(d="api.example.com") for o in out[len(boxes):])
    # the endpoint was switched in Settings: the next page load clears it
    _set("local", {"local": EP_LOCAL})
    assert all(_text(o) == "" for o in load.fn()[len(boxes):])


def test_choosing_a_model_changes_the_text(app):
    dd = _with_notice(app)[0]
    note = dd._sec32_notice
    (fn,) = [f for f in _fns(app, dd, "change") if f.outputs == [note]]
    assert _text(fn.fn("m1")) == RUN_SENTENCE.format(d="api.example.com")   # hosted wins
    _set("local", {"local": EP_LOCAL})
    assert _text(fn.fn("m1")) == ""                                    # a local model: cleared
    assert _text(fn.fn("typed:cloud")) == RUN_SENTENCE.format(d="Ollama's cloud")
    assert _text(fn.fn("typed:20b-cloud")) == RUN_SENTENCE.format(d="Ollama's cloud")
    assert _text(fn.fn("cloud-model:7b")) == ""
    assert _text(fn.fn(None)) == ""


def test_opening_the_box_after_a_switch_shows_and_clears_the_text(app):
    dd = _with_notice(app)[0]
    note = dd._sec32_notice
    (fn,) = _fns(app, dd, "focus")                  # still exactly one focus event per box
    assert fn.outputs == [dd, note]
    _set("local", {"local": EP_LOCAL})
    assert _text(fn.fn("m1")[1]) == ""              # hosted -> local: cleared
    _set("hosted", {"hosted": EP_HOSTED})
    assert _text(fn.fn("m1")[1]) == RUN_SENTENCE.format(d="api.example.com")   # and back
    _set("local", {"local": EP_LOCAL})
    assert _text(fn.fn("x:cloud")[1]) == RUN_SENTENCE.format(d="Ollama's cloud")


def test_the_refresh_button_sets_the_text_in_the_same_event(app):
    dd = _with_notice(app)[0]
    note = dd._sec32_notice
    btn = app.blocks[note._id + 1]
    (fn,) = _fns(app, btn, "click")
    assert fn.outputs == [dd, note]
    _set("local", {"local": EP_LOCAL})
    assert _text(fn.fn("m1")[1]) == ""
    _set("hosted", {"hosted": EP_HOSTED})
    assert _text(fn.fn("m1")[1]) == RUN_SENTENCE.format(d="api.example.com")


def test_a_group_built_later_gets_the_same_events():
    """The lazily built groups (lazy_group_scope + wire_model_focus)."""
    skill = next(s for s in discover(refresh=True) if s.requires.llm)
    page_wide_before = len(_generic._deferred_model_dropdowns), len(_generic._deferred_model_notices)

    def build(lazy):
        with gr.Blocks() as demo:
            if lazy:
                with _generic.lazy_group_scope() as sink:
                    _generic.render(skill)
                _generic.wire_model_focus(sink)
            else:
                _generic.render(skill)
        return demo, (sink if lazy else None)

    demo, sink = build(True)
    assert (len(_generic._deferred_model_dropdowns),
            len(_generic._deferred_model_notices)) == page_wide_before, \
        "nothing built later may sit in the page-wide lists"
    (dd,) = [b for b in demo.blocks.values() if isinstance(b, gr.Dropdown) and b.label == "Model"]
    note = dd._sec32_notice
    assert note.value == RUN_SENTENCE.format(d="api.example.com")        # right at build
    (focus,) = _fns(demo, dd, "focus")
    assert focus.outputs == [dd, note]
    _set("local", {"local": EP_LOCAL})
    assert _text(focus.fn("m1")[1]) == ""
    (chg,) = [f for f in _fns(demo, dd, "change") if f.outputs == [note]]
    assert _text(chg.fn("a:cloud")) == RUN_SENTENCE.format(d="Ollama's cloud")
    # the early and the late build have the same number of events
    early, _ = build(False)
    # the early build gets its focus event from the page-wide wiring
    with early:
        _generic.wire_model_focus(
            [b for b in early.blocks.values() if isinstance(b, gr.Dropdown) and b.label == "Model"])
    assert len(early.fns) == len(demo.fns)


def test_the_page_wide_registry_resets_with_its_notices():
    _generic._deferred_model_notices.append(object())
    _generic.reset_deferred_model_dropdowns()
    assert _generic._deferred_model_notices == [] and _generic._deferred_model_dropdowns == []


_REAL_CHECK_WITH_MODEL = _health.check_with_model


def _drive_run(monkeypatch, tmp_path, ep, model):
    """Run the real run handler of an AI skill against a made-up healthy endpoint
    and return the status messages it showed."""
    from types import SimpleNamespace
    from agents import registry
    skill = registry.get("ITR Workbook")
    assert skill is not None and skill.requires.llm
    ok = SimpleNamespace(ok=True, status="ok", detail="")
    monkeypatch.setattr(_health, "check_with_model", _REAL_CHECK_WITH_MODEL)
    monkeypatch.setattr(_health, "check", lambda e: ok)
    monkeypatch.setattr(_health, "probe_model", lambda e, m, **k: ok)
    monkeypatch.setattr("agents.registry.load_run_function", lambda s: (lambda **kw: "done"))
    monkeypatch.setattr(_config, "output_dir", lambda: tmp_path / "out")
    (tmp_path / "out").mkdir(exist_ok=True)
    _set("e", {"e": ep})
    values = []
    for inp in skill.inputs:
        if inp.type == "file" and inp.required:
            stub = tmp_path / f"{inp.name}.html"
            stub.write_text("<html></html>", encoding="utf-8")
            values.append(str(stub))
        else:
            values.append("")
    handler = _generic._make_run_handler(skill)
    return [str(m[0]) for m in handler(*values, model)]


def _ok_lines(msgs):
    """The run's log grows with every yield: read the last, find the line once."""
    return [ln.strip() for ln in msgs[-1].splitlines() if "endpoint OK (" in ln]


@pytest.mark.parametrize("ep,model,expect", [
    (EP_HOSTED, "gpt-x", RUN_SENTENCE.format(d="api.example.com")),
    (EP_LOCAL, "x:cloud", RUN_SENTENCE.format(d="Ollama's cloud")),
])
def test_a_run_started_after_a_switch_says_it_in_its_status_text(monkeypatch, tmp_path, ep, model, expect):
    msgs = _drive_run(monkeypatch, tmp_path, ep, model)
    ok = _ok_lines(msgs)
    assert len(ok) == 1, msgs[-1]
    assert ok[0].endswith(expect), ok[0]


def test_NEGATIVE_a_local_model_adds_nothing_to_the_status_text(monkeypatch, tmp_path):
    msgs = _drive_run(monkeypatch, tmp_path, EP_LOCAL, "gemma4")
    ok = _ok_lines(msgs)
    assert len(ok) == 1, msgs[-1]
    assert "runs on the internet" not in ok[0]
    assert ok[0].endswith("while the model loads.")


# ----------------------------------------------------------------- Settings ---

def _settings_parts(app):
    notes = list(tab_settings._deferred_endpoint_notices)
    assert len(notes) == 1
    note = notes[0]
    dd = next(b for b in app.blocks.values() if isinstance(b, gr.Dropdown)
              and b.label == "Active endpoint")
    return dd, note


def test_settings_notice_sits_under_the_active_endpoint_row_and_starts_right(app):
    dd, note = _settings_parts(app)
    assert note.value == SET_HOSTED.format(d="api.example.com")
    # the row holds the dropdown and its two buttons; the notice is the next block
    row_buttons = [b for b in app.blocks.values() if isinstance(b, gr.Button)
                   and b.value in ("Switch", "Test Connection")]
    assert max(b._id for b in row_buttons) < note._id
    nxt = app.blocks[note._id + 1]
    assert isinstance(nxt, gr.Markdown) and "Select an endpoint" in str(nxt.value)


def test_settings_notice_follows_the_selected_endpoint(app):
    dd, note = _settings_parts(app)
    (chg,) = [f for f in _fns(app, dd, "change") if f.outputs == [note]]
    assert chg.fn("hosted") == SET_HOSTED.format(d="api.example.com")
    assert chg.fn("local") == ""                         # NEGATIVE: local clears it
    assert chg.fn("lcloud") == SET_LOCAL_CLOUD
    assert chg.fn("nowhere") == ""
    assert chg.fn(None) == ""


def test_settings_notice_is_refreshed_after_switch_save_and_delete(app):
    dd, note = _settings_parts(app)
    # follow-up events (run after the button's own event) that read the dropdown
    followers = [f for f in app.fns.values() if f.outputs == [note] and f.inputs == [dd]
                 and f.targets and f.targets[0][0] is None]
    assert len(followers) == 3, "one follow-up each for Switch, Save and Delete"
    # they run AFTER the button's event, so they see the saved address
    _set("hosted", {"hosted": dict(EP_HOSTED), "local": EP_LOCAL})
    assert followers[0].fn("hosted") == SET_HOSTED.format(d="api.example.com")
    Cfg.data["endpoints"]["hosted"]["base_url"] = LOCAL          # the saved address changed
    assert followers[0].fn("hosted") == ""
    Cfg.data["endpoints"].pop("hosted")                          # deleted
    assert followers[0].fn("hosted") == ""


def test_settings_page_load_fills_the_notice_in_the_same_event_as_the_status(app, monkeypatch):
    dd, note = _settings_parts(app)
    monkeypatch.setattr(tab_settings, "_build_status_markdown", lambda *a, **k: "status")
    (load,) = [f for f in app.fns.values() if note in f.outputs and len(f.outputs) > 1]
    assert load.outputs == list(tab_settings._deferred_status_panels) + [note]
    out = load.fn()
    assert out[-1] == SET_HOSTED.format(d="api.example.com")
    _set("local", {"local": EP_LOCAL})
    assert load.fn()[-1] == ""


def test_settings_registry_resets_with_its_notices():
    tab_settings._deferred_endpoint_notices.append(object())
    tab_settings.reset_deferred_status_panels()
    assert tab_settings._deferred_endpoint_notices == []


def test_the_notices_never_probe_the_network(app):
    # every probing function of ui/_health raises (autouse fixture); these still work
    assert _generic._model_notice_text("x:cloud") == RUN_SENTENCE.format(d="api.example.com")
    assert tab_settings._endpoint_notice("lcloud") == SET_LOCAL_CLOUD
    assert lmp.ai_destination(HOSTED, "m") == "api.example.com"

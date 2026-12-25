"""SEC-32: the app says when the chosen AI model runs on the internet.

Made-up addresses, hosts and models only. Nothing here opens a network
connection: every function of ui/_health that could is patched to raise.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import gradio as gr
import httpx
import pytest

from agents import llm_model_params as lmp
from agents.registry import discover
from ui import _config, _health, webui
from ui.tabs import _generic
from ui.tabs import settings as tab_settings

from tests.test_perf04c2_lazy_groups import _free_port, fire_page_load  # noqa: E402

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


def _follow_ups(app, note):
    """The follow-up events of Switch, Save and Delete: they run AFTER the button's
    own event and read the dropdown."""
    signals = list(_generic._endpoint_signals)
    dd, _ = _settings_parts(app)
    return [f for f in app.fns.values() if f.outputs == [note, *signals] and f.inputs == [dd]], signals


def test_settings_notice_is_refreshed_after_switch_save_and_delete(app):
    dd, note = _settings_parts(app)
    followers, signals = _follow_ups(app, note)
    assert len(signals) == 1, "an early build has the page's signal only"
    assert len(followers) == 3, "one follow-up each for Switch, Save and Delete"
    # they run AFTER the button's event, so they see the saved address
    _set("hosted", {"hosted": dict(EP_HOSTED), "local": EP_LOCAL})
    assert followers[0].fn("hosted")[0] == SET_HOSTED.format(d="api.example.com")
    Cfg.data["endpoints"]["hosted"]["base_url"] = LOCAL          # the saved address changed
    assert followers[0].fn("hosted")[0] == ""
    Cfg.data["endpoints"].pop("hosted")                          # deleted
    assert followers[0].fn("hosted")[0] == ""


def test_the_follow_up_gives_the_sentence_first_and_a_new_value_for_every_signal(app):
    import time
    dd, note = _settings_parts(app)
    (first, *_), signals = _follow_ups(app, note)[0], _follow_ups(app, note)[1]
    one = first.fn("hosted")
    time.sleep(0.01)
    two = first.fn("hosted")
    assert one[0] == two[0] == SET_HOSTED.format(d="api.example.com")
    assert len(one) == len(two) == 1 + len(signals)
    for a, b in zip(one[1:], two[1:]):
        assert a != b, "a signal must differ from call to call, or nothing is told"
    # NEGATIVE: a local endpoint gives no sentence, and the signals still change
    assert first.fn("local")[0] == "" and first.fn("local")[1] != one[1]


def test_settings_page_load_fills_the_notice_in_the_same_event_as_the_status(app, monkeypatch):
    dd, note = _settings_parts(app)
    monkeypatch.setattr(tab_settings, "_build_status_markdown", lambda *a, **k: "status")
    loads = [f for f in app.fns.values()
             if f.outputs == list(tab_settings._deferred_status_panels) + [note]]
    assert len(loads) == 1
    (load,) = loads
    out = load.fn()
    assert out[-1] == SET_HOSTED.format(d="api.example.com")
    _set("local", {"local": EP_LOCAL})
    assert load.fn()[-1] == ""


def test_every_line_listens_to_exactly_one_signal_that_the_follow_ups_raise(app):
    boxes = _with_notice(app)
    _dd, note = _settings_parts(app)
    followers, signals = _follow_ups(app, note)
    ids = {sg._id for sg in signals}
    for dd in boxes:
        n = dd._sec32_notice
        listening = [f for f in app.fns.values() if f.outputs == [n]
                     and any(t[1] == "change" and t[0] in ids for t in f.targets)]
        assert len(listening) == 1, "exactly one signal per line"
        assert listening[0].inputs == [dd]
    # NEGATIVE: the lines do not also listen to anything else that Settings raises
    other = [f for f in app.fns.values() if f.outputs and f.outputs[0] in
             [b._sec32_notice for b in boxes] and not any(
                 t[1] in ("change", "focus", "load", "click") for t in f.targets)]
    assert other == []


def test_a_page_built_without_settings_still_works():
    skill = next(s for s in discover(refresh=True) if s.requires.llm)
    _generic.reset_deferred_model_dropdowns()
    assert _generic._page_signal == [] and _generic._endpoint_signals == []
    with gr.Blocks() as demo:
        with _generic.lazy_group_scope() as sink:
            _generic.render(skill)
        _generic.wire_model_focus(sink)                  # no signal: no error, no listener
    (dd,) = [b for b in demo.blocks.values() if isinstance(b, gr.Dropdown) and b.label == "Model"]
    assert [f for f in demo.fns.values() if f.outputs == [dd._sec32_notice]
            and any(t[1] == "change" and t[0] != dd._id for t in f.targets)] == []
    with gr.Blocks() as demo2:
        _generic.render(skill)
        _generic.wire_deferred_model_loads(demo2)           # page signal absent: still fine


def test_the_reset_empties_both_signal_lists():
    _generic.new_endpoint_signal()
    _generic.endpoint_signals()
    assert _generic._endpoint_signals and _generic._page_signal
    _generic.reset_deferred_model_dropdowns()
    assert _generic._endpoint_signals == [] and _generic._page_signal == []


def test_settings_registry_resets_with_its_notices():
    tab_settings._deferred_endpoint_notices.append(object())
    tab_settings.reset_deferred_status_panels()
    assert tab_settings._deferred_endpoint_notices == []


def test_the_notices_never_probe_the_network(app):
    # every probing function of ui/_health raises (autouse fixture); these still work
    assert _generic._model_notice_text("x:cloud") == RUN_SENTENCE.format(d="api.example.com")
    assert tab_settings._endpoint_notice("lcloud") == SET_LOCAL_CLOUD
    assert lmp.ai_destination(HOSTED, "m") == "api.example.com"


# ------------------------------------------- the launched app, groups built later ---

def _patch_all(mp):
    def boom(*a, **k):
        raise AssertionError("the notice must never probe the network")
    for name in ("_get_json", "_post_json", "check", "check_cached", "check_with_model",
                 "probe_model", "get_model_choices", "get_model_choices_if_known",
                 "_check_uncached"):
        mp.setattr(_health, name, boom)
    mp.setattr(_health, "prime_async", lambda *a, **k: None)
    mp.setattr(_config, "load_portable_config", lambda *a, **k: Cfg.data)
    mp.setattr(_generic, "_refresh_models", lambda **kw: [("m1", "m1"), ("x:cloud", "x:cloud")])
    mp.setattr(_generic, "_default_model_value", lambda ch: "m1")
    mp.setattr(_generic, "_startup_model_choices",
               lambda: ([("m1", "m1"), ("x:cloud", "x:cloud")], "m1"))


def _post(base, sh, fn_index, data):
    """Send one event through the queue, the way the page does; return its answer."""
    r = httpx.post(f"{base}/gradio_api/queue/join", timeout=30, json={
        "data": data, "fn_index": fn_index, "session_hash": sh, "trigger_id": None})
    assert r.status_code == 200
    with httpx.stream("GET", f"{base}/gradio_api/queue/data?session_hash={sh}", timeout=60) as s:
        for line in s.iter_lines():
            if line.startswith("data:"):
                m = json.loads(line[5:])
                if m.get("msg") == "process_completed":
                    assert m.get("success"), m
                    return m["output"]
    raise AssertionError("no answer")


@pytest.fixture(scope="module")
def launched():
    mp = pytest.MonkeyPatch()
    _patch_all(mp)
    _set("hosted", {"hosted": EP_HOSTED, "local": EP_LOCAL, "lcloud": EP_LOCAL_CLOUD})
    eager = webui.build_app(launch=False)
    n_lines = len(_with_notice(eager))
    app = webui.build_app(launch=False, lazy=True)
    cfg = app.get_config_file()
    page = [s._id for s in _generic._page_signal]
    later = [s._id for s in _generic._endpoint_signals if s._id not in page]
    (note,) = tab_settings._deferred_endpoint_notices
    dd, _ = _settings_parts(app)
    port = _free_port()
    app.launch(server_name="127.0.0.1", server_port=port, prevent_thread_lock=True, quiet=True)
    base = f"http://127.0.0.1:{port}"
    try:
        outs, sh = fire_page_load(base, cfg)
        yield {"app": app, "cfg": cfg, "base": base, "outs": outs, "sh": sh, "page": page,
               "later": later, "note": note._id, "dd": dd._id, "n_lines": n_lines}
    finally:
        app.close()
        mp.undo()


def _all_deps(L):
    """(dependency, group) for the page's own events (group None) and every built group's."""
    for d in L["cfg"]["dependencies"]:
        if d.get("render_id") is None and d.get("rendered_in") is None:
            yield d, None
    for rid, o in L["outs"].items():
        for d in o["render_config"]["dependencies"]:
            yield d, rid


def _signal_listeners(L):
    """signal id -> notice ids that listen to it (a notice event reads the Model box)."""
    sig = set(L["page"]) | set(L["later"])
    seen = {}
    for d, _g in _all_deps(L):
        for t in d["targets"]:
            if t[1] == "change" and t[0] in sig and len(d["outputs"]) == 1 and len(d["inputs"]) == 1:
                seen.setdefault(t[0], []).append(d["outputs"][0])
    return seen


def _follow_up_deps(L):
    sig = L["later"] + L["page"]
    return [d for d, g in _all_deps(L) if g is None and d["outputs"] == [L["note"], *sig]
            and d["inputs"] == [L["dd"]]]


def test_launched_every_line_listens_to_exactly_one_signal_and_no_two_groups_share(launched):
    L = launched
    assert len(L["later"]) >= 2 and len(set(L["later"])) == len(L["later"]), \
        "every later group has a signal of its own"
    assert len(L["page"]) == 1 and L["page"][0] not in L["later"]
    seen = _signal_listeners(L)
    notices = [n for ns in seen.values() for n in ns]
    assert len(notices) == len(set(notices)) == L["n_lines"] == 8, \
        "every one of the 8 lines listens to exactly one signal"
    # NEGATIVE: a later group's signal is listened to only from inside that one group
    for s in L["later"]:
        owners = {g for d, g in _all_deps(L) for t in d["targets"] if t[0] == s}
        assert len(owners - {None}) <= 1
    # the signal of every line is among the outputs of all three follow-ups
    follow = _follow_up_deps(L)
    assert len(follow) == 3
    for d in follow:
        assert set(seen) <= set(d["outputs"][1:])


def test_launched_NEGATIVE_no_outer_part_is_listened_to_from_two_groups_or_group_and_page(launched):
    L = launched
    page_ids = {c["id"] for c in L["cfg"]["components"]}
    who = {}
    for d, g in _all_deps(L):
        for t in d["targets"]:
            if t[0] in page_ids:
                who.setdefault((t[0], t[1]), set()).add(g)
    assert who, "the check found nothing to look at"
    for key, groups in who.items():
        later = groups - {None}
        assert len(later) <= 1, f"{key} is listened to from several later groups"
        assert not (later and None in groups), f"{key} is listened to by the page and a later group"


def test_launched_the_follow_up_of_a_switch_tells_every_line_and_each_line_then_answers(launched):
    L = launched
    follow = _follow_up_deps(L)[0]
    line_by_signal = {}
    for d, g in _all_deps(L):
        for t in d["targets"]:
            if t[1] == "change" and t[0] in L["later"] and len(d["outputs"]) == 1:
                line_by_signal.setdefault(t[0], d)
    # only some groups hold an AI skill; each of those listens to its own signal
    assert line_by_signal and set(line_by_signal) == set(_signal_listeners(L)) & set(L["later"])
    # Gradio reports a changed State only when something listens to it: a group with
    # no AI skill has a signal nobody listens to, and is rightly left out.
    sig = set(_signal_listeners(L))
    assert len(sig) == len(line_by_signal) + 1

    def switch_to(name, active, endpoints):
        _set(active, endpoints)                           # what the button's own event saved
        out = _post(L["base"], L["sh"], follow["id"], [name])
        assert set(out.get("changed_state_ids", [])) >= set(sig), \
            "every signal must be reported as changed"
        return out

    eps = {"hosted": EP_HOSTED, "local": EP_LOCAL}
    out = switch_to("local", "local", eps)
    assert out["data"][0] == ""
    for d in line_by_signal.values():
        assert _text(_post(L["base"], L["sh"], d["id"], ["x:cloud"])["data"][0]) == \
            RUN_SENTENCE.format(d="Ollama's cloud")
    out = switch_to("hosted", "hosted", eps)               # and back
    assert out["data"][0] == SET_HOSTED.format(d="api.example.com")
    for d in line_by_signal.values():
        assert _text(_post(L["base"], L["sh"], d["id"], ["m1"])["data"][0]) == \
            RUN_SENTENCE.format(d="api.example.com")
    # NEGATIVE: the same switch twice still tells every line (the value is new each time)
    out = switch_to("hosted", "hosted", eps)
    assert set(out["changed_state_ids"]) >= set(sig)

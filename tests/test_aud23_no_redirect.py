"""AUD-23: the app does not follow an AI service on to another address.

Two small servers on 127.0.0.1: the first answers with a code and a Location,
the second counts the requests it gets. Synthetic only; no outside network.
"""
from __future__ import annotations

import json
import logging
import socket
import subprocess
import sys
import threading
import time
import urllib.error as ue
import urllib.request as ur
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent

from agents import endpoint_policy, llm_client, llm_errors  # noqa: E402

SECRET_PW = "SECRETPW"
SECRET_Q = "SECRETQ"
SECRET_PATH = "secretpath"
KEY = "sk-synthetic-REDIRECTKEY123456"

CODES = (301, 302, 303, 307, 308)


# ---- tiny raw servers --------------------------------------------------------

def _response(status: int, headers=(), body: bytes = b"") -> bytes:
    lines = [f"HTTP/1.1 {status} X".encode("latin-1")]
    for k, v in headers:
        lines.append(k.encode("latin-1") + b": " + (v if isinstance(v, bytes) else v.encode("latin-1")))
    lines.append(b"Content-Length: " + str(len(body)).encode())
    lines.append(b"Connection: close")
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


class Server:
    """Answers each request with ``answer(path, request_bytes) -> bytes`` and records it."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda path, req: _response(200, [("Content-Type", "application/json")], b"{}"))
        self.hits: list[bytes] = []
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self._sock.settimeout(0.2)
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.settimeout(3)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n")[1:]:
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            while len(rest) < length:
                more = conn.recv(65536)
                if not more:
                    break
                rest += more
            self.hits.append(head + b"\r\n\r\n" + rest)
            path = head.split(b" ", 2)[1].decode("latin-1")
            conn.sendall(self.answer(path, head))
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self._stop = True
        self._sock.close()


@pytest.fixture()
def servers():
    made: list[Server] = []

    def make(answer=None):
        s = Server(answer)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def _moving(code: int, location):
    return lambda path, req: _response(code, [("Location", location)] if location is not None else [], b"moved")


def _pair(servers, code=302, location=None):
    """(first, second): the first answers `code` with a Location (default: the second's address)."""
    second = servers()
    first = servers(_moving(code, second.base + "/landing?x=1" if location is None else location(second)))
    return first, second


def _ep(server, provider="ollama", key=None):
    return llm_client.Endpoint(provider, server.base, "m", key)


TEXT_A = ("the AI service's address leads on to another address ({where}), and the app does not "
          "follow it; if that is the right address, enter it in Settings")
TEXT_B = ("the AI service's address leads on to another page of the same server, and the app does not "
          "follow it; check the address in Settings")
TEXT_C = ("the AI service's address leads on to another address, and the app does not follow it; "
          "check the address in Settings")

MSG = [{"role": "user", "content": "u"}]

CALLS = {
    "chat": lambda s: llm_client.chat(_ep(s), "sys", "user", timeout=5, paced=False),
    "chat_messages": lambda s: llm_client.chat_messages(_ep(s), MSG, timeout=5, paced=False),
    "probe": lambda s: llm_client.probe(_ep(s), timeout=5),
    "list_models": lambda s: llm_client.list_models(_ep(s), timeout=5),
    "get_json": lambda s: llm_client.get_json(s.base + "/x", timeout=5),
    "post_json": lambda s: llm_client.post_json(s.base + "/x", {"a": 1}, timeout=5),
}


# ---- all six functions, all five codes -----------------------------------------

@pytest.mark.parametrize("code", CODES)
@pytest.mark.parametrize("name", list(CALLS))
def test_every_function_refuses_to_follow_and_the_second_server_gets_nothing(servers, name, code):
    first, second = _pair(servers, code)
    with pytest.raises(llm_client.LlmError) as ei:
        CALLS[name](first)
    err = ei.value
    assert err.failure.kind == "moved"
    assert str(err) == TEXT_A.format(where=f"http://127.0.0.1:{second.port}")
    assert isinstance(err.original, endpoint_policy.AddressMoved)
    assert isinstance(err.original, endpoint_policy.EndpointPolicyError)
    assert len(first.hits) == 1
    assert second.hits == []                       # NEGATIVE: nothing was followed
    assert "HTTP" not in str(err) and "provider said" not in str(err)


def test_an_authorization_header_is_not_sent_on(servers):
    first, second = _pair(servers, 307)
    ep = _ep(first, "openai_compatible", key=KEY)
    request = ur.Request(first.base + "/chat", data=b"{}", method="POST",
                         headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    with pytest.raises(llm_client.LlmError) as ei:
        llm_client._send(ep, request, 5)
    assert second.hits == []
    assert KEY not in str(ei.value) and KEY not in repr(ei.value.failure)


# ---- the three texts ---------------------------------------------------------------

def test_text_b_for_a_relative_location_and_for_the_same_server(servers):
    for loc in ("/other/page", "other/page", "//127.0.0.1:{p}/x", "http://127.0.0.1:{p}/another"):
        first = servers()
        first.answer = _moving(302, loc.replace("{p}", str(first.port)))
        with pytest.raises(llm_client.LlmError) as ei:
            llm_client.probe(_ep(first), timeout=5)
        assert str(ei.value) == TEXT_B, loc
        assert ei.value.failure.kind == "moved"


def test_default_ports_count_as_the_same_server():
    mm = endpoint_policy.moved_message
    assert mm("http://h.example/v1/x", "http://h.example:80/y") == TEXT_B
    assert mm("https://h.example/v1/x", "https://H.EXAMPLE:443/y") == TEXT_B
    assert mm("https://h.example:443/v1/x", "/y") == TEXT_B
    # NEGATIVE: another scheme or port is another server
    assert "(https://h.example)" in mm("http://h.example/x", "https://h.example/y")
    assert "(http://h.example:8080)" in mm("http://h.example/x", "http://h.example:8080/y")


@pytest.mark.parametrize("location", [
    None,
    "",
    "   ",
    "http://[::1",                                   # cannot be read
    "http://a\x01b.example/x",                       # a control character
    "http://exa mple.example/x",                     # not a host name
    "http://" + "a" * 300 + ".example/p",            # a very long host
    "ftp://files.example/x",                         # not http or https
    "http://host.example:notaport/x",
    "http://bad_host!.example/x",
])
def test_text_c_when_no_address_can_be_shown(location):
    out = endpoint_policy.moved_message("http://127.0.0.1:9/v1", location)
    assert out == TEXT_C


def test_text_c_over_the_wire_for_a_missing_location(servers):
    first = servers(_moving(302, None))
    with pytest.raises(llm_client.LlmError) as ei:
        llm_client.probe(_ep(first), timeout=5)
    assert str(ei.value) == TEXT_C and ei.value.failure.kind == "moved"


def test_a_location_with_a_control_or_odd_character_over_the_wire(servers):
    for raw in (b"http://127.0.0.1:1/x\x01y", b"http://127.0.0.1:1/\xff\xfe", b"http://127.0.0.1:1/\tz"):
        first = servers(lambda path, req, raw=raw: _response(302, [("Location", raw)]))
        with pytest.raises(llm_client.LlmError) as ei:
            llm_client.probe(_ep(first), timeout=5)
        assert ei.value.failure.kind == "moved"
        assert "\x01" not in str(ei.value) and "\xff" not in str(ei.value)


def test_a_folded_location_over_the_wire_shows_no_path(servers):
    first = servers(lambda path, req: _response(302, [("Location", f"http://127.0.0.1:1/{SECRET_PATH}\r\n continued")]))
    with pytest.raises(llm_client.LlmError) as ei:
        llm_client.probe(_ep(first), timeout=5)
    assert SECRET_PATH not in str(ei.value) and "continued" not in str(ei.value)
    assert "\r" not in str(ei.value) and "\n" not in str(ei.value)


def test_only_scheme_host_and_port_are_shown_and_nothing_leaks_to_the_log(servers, caplog):
    caplog.set_level(logging.DEBUG)
    second = servers()
    loc = f"http://bob:{SECRET_PW}@127.0.0.1:{second.port}/{SECRET_PATH}/deep?q={SECRET_Q}#frag"
    first = servers(_moving(301, loc))
    with pytest.raises(llm_client.LlmError) as ei:
        llm_client.chat(_ep(first), "s", "u", timeout=5, paced=False)
    text = str(ei.value)
    assert text == TEXT_A.format(where=f"http://127.0.0.1:{second.port}")
    everything = text + repr(ei.value.failure) + repr(ei.value.original) + caplog.text + ei.value.detail + ei.value.raw_body
    for secret in (SECRET_PW, SECRET_Q, SECRET_PATH, "bob", "frag"):
        assert secret not in everything, secret
    assert second.hits == []


def test_the_body_of_the_answer_is_not_read(servers):
    big = b"x" * 2_000_000
    first = servers(lambda path, req: _response(302, [("Location", "http://127.0.0.1:1/")], big))
    with pytest.raises(llm_client.LlmError) as ei:
        llm_client.probe(_ep(first), timeout=5)
    assert ei.value.raw_body == "" and ei.value.detail == ""


# ---- every other answer comes out as before ------------------------------------------

def _plain_urlopen(request, timeout):
    return ur.urlopen(request, timeout=timeout)


def _outcome(call):
    try:
        call()
    except Exception as e:  # noqa: BLE001
        kind = getattr(getattr(e, "failure", None), "kind", None)
        return (type(e).__name__, kind, str(e), getattr(e, "retry_after", None))
    return ("returned",)


def _answers():
    ok = _response(200, [("Content-Type", "application/json")], json.dumps({"message": {"content": "hi"}}).encode())
    err = lambda code, body=b'{"error": {"message": "nope"}}': _response(code, [("Content-Type", "application/json")], body)  # noqa: E731
    return {
        "200": ok,
        "401": err(401),
        "404": err(404),
        "429": _response(429, [("Retry-After", "7"), ("Content-Type", "application/json")], b'{"error": {"message": "slow"}}'),
        "500": err(500),
        "300": _response(300, [("Location", "http://127.0.0.1:1/")], b"x"),
        "304": _response(304, [("Location", "http://127.0.0.1:1/")]),
        "305": _response(305, [("Location", "http://127.0.0.1:1/")], b"x"),
    }


@pytest.mark.parametrize("which", list(_answers()))
def test_other_answers_come_out_exactly_as_with_plain_urlopen(servers, monkeypatch, which):
    raw = _answers()[which]
    srv = servers(lambda path, req: raw)
    now = _outcome(lambda: llm_client.chat(_ep(srv), "s", "u", timeout=5, paced=False))
    monkeypatch.setattr(llm_client, "_open", _plain_urlopen)
    before = _outcome(lambda: llm_client.chat(_ep(srv), "s", "u", timeout=5, paced=False))
    assert now == before
    if which == "429":
        assert now[0] == "RateLimited" and now[3] == 7.0
    if which in ("300", "304", "305"):
        assert now[1] != "moved"                      # NEGATIVE: only the five codes are "moved"


def test_a_timeout_and_a_refused_connection_come_out_as_before(servers, monkeypatch):
    slow = servers(lambda path, req: (time.sleep(1.5), _response(200, [], b"{}"))[1])
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    dead.close()
    refused = SimpleNamespace(base=f"http://127.0.0.1:{dead_port}")
    for srv, t in ((slow, 0.3), (refused, 3)):
        now = _outcome(lambda: llm_client.probe(_ep(srv), timeout=t))
        monkeypatch.setattr(llm_client, "_open", _plain_urlopen)
        before = _outcome(lambda: llm_client.probe(_ep(srv), timeout=t))
        monkeypatch.undo()
        assert now == before and now[0] == "LlmError" and now[1] in ("timeout", "connection")


# ---- the four places that show it -----------------------------------------------------

def test_classify_gives_kind_moved_and_the_text_as_it_is():
    moved = endpoint_policy.AddressMoved(TEXT_B)
    f = llm_errors.classify(moved, "m")
    assert (f.kind, f.reason, f.status) == ("moved", TEXT_B, None)
    again = llm_errors.classify(llm_client.LlmError(f, original=moved), "m")
    assert again is f
    assert "moved" in llm_errors.__doc__


def test_classify_of_other_llm_errors_is_unchanged():                      # NEGATIVE
    f = llm_errors.classify(RuntimeError("boom"), "m")
    err = llm_client.LlmError(f)
    assert llm_errors.classify(err, "m").kind != "moved"
    g = llm_errors.classify(endpoint_policy.EndpointPolicyError("plain http refused"), "m")
    assert g.kind != "moved"


def _health():
    from ui import _health
    return _health


def _tags_then_move(servers):
    second = servers()

    def answer(path, req):
        if path.startswith("/api/tags"):
            return _response(200, [("Content-Type", "application/json")], json.dumps({"models": [{"name": "m", "size": 1}]}).encode())
        if path.startswith("/api/show"):
            return _response(200, [("Content-Type", "application/json")], b"{}")
        return _response(302, [("Location", second.base + "/x")], b"")
    return servers(answer), second


def test_settings_line_and_the_pre_run_check(servers):
    h = _health()
    first, second = _pair(servers, 302)
    ep = {"provider": "ollama", "base_url": first.base}
    want = TEXT_A.format(where=f"http://127.0.0.1:{second.port}")
    r = h._check_uncached(ep)
    assert (r.ok, r.status, r.detail) == (False, "unreachable", want)
    r = h.probe_model(ep, "m")
    assert (r.ok, r.status, r.detail) == (False, "unreachable", want)
    assert second.hits == []


def test_the_pre_run_check_does_not_say_the_model_was_refused(servers):
    h = _health()
    first, second = _tags_then_move(servers)
    ep = {"provider": "ollama", "base_url": first.base}
    result, chosen = h.check_with_model(ep, "m", name="local")
    assert result.ok is False and result.status == "unreachable"
    assert "was refused" not in result.detail and "Pick a model" not in result.detail
    assert TEXT_A.format(where=f"http://127.0.0.1:{second.port}") in result.detail
    assert second.hits == []


def test_the_mapper_stops_the_pass_after_one_call(servers):
    from agents.skill_gnucash_account_mapper import agent as m
    first, second = _pair(servers, 302)
    want = TEXT_A.format(where=f"http://127.0.0.1:{second.port}")
    guard = m._LLMGuard("m")
    assert guard.ask("ollama", first.base, "m", "s", "u", timeout=5) is None
    assert guard.stopped and guard.reason == want and not guard.out_of_credits
    assert guard.ask("ollama", first.base, "m", "s", "u", timeout=5) is None      # no second call
    assert len(first.hits) == 1 and second.hits == []


def test_the_tag_suggestions_stop_after_one_call_and_say_it_once(servers, tmp_path):
    from agents.skill_itr_workbook.scripts import suggest
    first, second = _pair(servers, 307)
    ep = _ep(first)
    leaves = [SimpleNamespace(guid=f"g{i}", path=f"Expenses:A{i}", total=1.0) for i in range(3)]

    def ask(path, total, siblings, config_path, model_override):
        return llm_client.chat(ep, "s", "u", timeout=5, paced=False)

    run = suggest.run_suggestions(leaves, {}, str(tmp_path / "none.yaml"), None, ask=ask)
    want = TEXT_A.format(where=f"http://127.0.0.1:{second.port}")
    assert run.attempted == 1 and run.failure_kind == "moved"
    assert run.stopped_reason == want
    assert "provider said" not in run.stopped_reason and "HTTP" not in run.stopped_reason
    assert len(first.hits) == 1 and second.hits == []


def test_the_langchain_chat_model_never_retries_it(servers):
    from agents import llm_chat_model
    from langchain_core.messages import HumanMessage
    first, second = _pair(servers, 302)
    model = llm_chat_model.ClientChatModel(endpoint=_ep(first), connect_retries=3)
    with pytest.raises(llm_client.LlmError) as ei:
        model.invoke([HumanMessage(content="hi")])
    assert ei.value.failure.kind == "moved"
    assert len(first.hits) == 1 and second.hits == []


# ---- the opener -----------------------------------------------------------------------

def test_no_opener_is_made_at_import_and_nothing_global_is_touched():
    code = (
        "import sys, urllib.request as u; sys.path.insert(0, %r); "
        "before = u._opener; import agents.llm_client as c; "
        "assert c._OPENER is None, 'made at import'; "
        "assert u._opener is before, 'global opener touched'; "
        "a = c._opener(); b = c._opener(); assert a is b and c._OPENER is a; "
        "assert u._opener is before, 'global opener touched'; print('ok')"
    ) % str(ROOT / "src")
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=110)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr[-1500:]


def test_the_opener_has_the_no_follow_handler_and_the_standard_ones():
    op = llm_client._opener()
    kinds = [type(h) for h in op.handlers]
    assert llm_client._NoFollow in kinds
    assert ur.HTTPRedirectHandler not in kinds               # NEGATIVE: the following handler is replaced
    assert ur.HTTPHandler in kinds and ur.HTTPSHandler in kinds


def test_a_stand_in_for_urlopen_is_still_called_by_the_client(monkeypatch):
    seen = []

    def fake(request, timeout=None):
        seen.append(request.full_url)
        raise ue.URLError("blocked by the test")

    monkeypatch.setattr(ur, "urlopen", fake)
    with pytest.raises(llm_client.LlmError):
        llm_client.get_json("http://127.0.0.1:9/x", timeout=1)
    assert seen == ["http://127.0.0.1:9/x"]


def test_shared_test_setup_needs_no_app_packages():
    """CI runs two small files where only pytest is installed; the shared test
    setup must not need the app's packages there (yaml stands for them)."""
    root = Path(__file__).resolve().parent.parent
    code = ("import sys\n"
            "sys.modules['yaml'] = None\n"
            "import pytest\n"
            "sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider',\n"
            "                      'tests/test_dbt06_lint_step.py']))\n")
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=str(root),
                            capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, result.stdout[-2000:]

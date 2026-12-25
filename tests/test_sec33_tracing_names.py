"""SEC-33: run tracing is off under every name the libraries read.

langsmith reads LANGSMITH_TRACING_V2, LANGCHAIN_TRACING_V2, LANGSMITH_TRACING,
LANGCHAIN_TRACING (first one that is not blank wins). langchain_core stops
every AI call when LANGCHAIN_TRACING or LANGCHAIN_HANDLER holds a value that
is not an "off" one. Synthetic only; no network.
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

NAMES = (
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_HANDLER",
)

CHILD = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[2])
    mode = sys.argv[1]

    def two_calls():
        '''Returns (tracing_enabled, error text or "").'''
        import langsmith.utils as lu
        from langchain_core.callbacks.manager import CallbackManager
        lu.get_env_var.cache_clear()
        err = ""
        try:
            CallbackManager.configure()
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__ + ": " + str(e)
        return lu.tracing_is_enabled(), err

    from ui import _tracing_off
    import langsmith.utils as lu

    if mode == "all":
        on, err = two_calls()
        print(json.dumps({"on": on, "err": err}))
    elif mode == "one":
        name = sys.argv[3]
        for n in _tracing_off.SWITCHES:
            os.environ.pop(n, None)
        os.environ[name] = "true"
        lu.get_env_var.cache_clear()
        _tracing_off.force_tracing_off()
        on, err = two_calls()
        print(json.dumps({"on": on, "err": err}))
    elif mode == "record":
        seen = set()

        class Rec(dict):
            def get(self, key, default=None):
                seen.add(str(key))
                return default

            def __getitem__(self, key):
                seen.add(str(key))
                raise KeyError(key)

            def __contains__(self, key):
                seen.add(str(key))
                return False

        real = os.environ
        os.environ = Rec()
        try:
            two_calls()
        finally:
            os.environ = real
        print(json.dumps(sorted(seen)))
    """
)


def _env(**extra):
    env = {
        k: v for k, v in os.environ.items()
        if not any(t in k.upper() for t in ("LANGSMITH", "LANGCHAIN", "TRACING", "HANDLER"))
    }
    env.update(extra)
    return env


def _child(mode, env, *args):
    r = subprocess.run(
        [sys.executable, "-B", "-c", CHILD, mode, str(ROOT), *args],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=110,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ---- 1. every name, every kind of value -----------------------------------

@pytest.mark.parametrize("value", ["true", "1", "TRUE", "langchain"])
@pytest.mark.parametrize("name", NAMES)
def test_each_name_is_false_after_the_module_is_loaded_again(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    from ui import _tracing_off
    importlib.reload(_tracing_off)
    assert os.environ[name] == "false", name


def test_the_switch_list_holds_the_five_names_in_reading_order():
    from ui import _tracing_off
    assert tuple(_tracing_off.SWITCHES) == NAMES


# ---- 2. the two library calls, all five names "true" -----------------------

def test_with_all_five_names_true_tracing_is_off_and_configure_does_not_fail():
    out = _child("all", _env(**{n: "true" for n in NAMES}))
    assert out["on"] is False
    assert out["err"] == ""


# ---- 3. one name at a time ------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_one_name_true_alone_is_still_off(name):
    out = _child("one", _env(), name)
    assert out["on"] is False, f"{name}=true switched tracing on"
    assert out["err"] == "", f"{name}=true made configure() fail: {out['err']}"


# ---- 4. a name that a library update adds ---------------------------------

def test_every_tracing_or_handler_name_the_libraries_ask_for_is_switched_off():
    from ui import _tracing_off
    seen = _child("record", _env())
    asked = [n for n in seen if "TRACING" in n.upper() or "HANDLER" in n.upper()]
    assert asked, "the libraries asked for no tracing name at all; the check sees nothing"
    missing = [n for n in asked if n not in _tracing_off.SWITCHES]
    assert not missing, f"not in SWITCHES: {missing}"

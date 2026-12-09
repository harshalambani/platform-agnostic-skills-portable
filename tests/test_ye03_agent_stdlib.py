"""YE-03 guard: standard-library modules that skill agents import are bundled.

agents/ is excluded from PyInstaller's Analysis, so a stdlib module imported
only from an agent (filecmp, in the Year-End Close skill) was never bundled and
the packaged app failed with ModuleNotFoundError. bundling/agent_stdlib.py
lists those modules and bundling/paskills.spec adds them to hiddenimports.
"""
from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import pytest

from bundling.agent_stdlib import (
    AgentSourceError,
    collect_agent_stdlib_imports,
    imports_in_source,
)

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "src" / "agents"
SPEC = ROOT / "bundling" / "paskills.spec"

_IMPORT_LINE = re.compile(r"^\s*(?:import\s+([\w.]+)|from\s+([\w.]+)\s+import\s)", re.M)


# ---------------------------------------------------------------------------
# The real tree.
# ---------------------------------------------------------------------------

def test_collector_finds_filecmp_in_the_real_tree():
    assert "filecmp" in collect_agent_stdlib_imports(AGENTS)


def test_every_stdlib_import_under_src_agents_is_collected():
    """Cross-check with a plain text scan, which shares no code with the
    collector's ast walk."""
    collected = set(collect_agent_stdlib_imports(AGENTS))
    seen: dict[str, Path] = {}
    for path in AGENTS.rglob("*.py"):
        for m in _IMPORT_LINE.finditer(path.read_text(encoding="utf-8")):
            name = m.group(1) or m.group(2)
            if name.split(".", 1)[0] in sys.stdlib_module_names:
                seen.setdefault(name, path)
    assert len(seen) > 20, "the scan found almost nothing: the pattern is broken"
    missing = {n: str(p.relative_to(ROOT)) for n, p in seen.items() if n not in collected}
    assert not missing, f"stdlib imports not collected: {missing}"


def test_collector_output_is_sorted_and_unique():
    out = collect_agent_stdlib_imports(AGENTS)
    assert out == sorted(set(out))


def test_collector_output_holds_nothing_the_spec_excludes():
    ns = _run_spec()
    for mod in ns["AGENT_STDLIB_IMPORTS"]:
        assert not any(mod == x or mod.startswith(x + ".") for x in ns["EXCLUDES"]), mod


# ---------------------------------------------------------------------------
# What the spec really computes: run the spec file with stand-ins for the
# PyInstaller names it uses, and read the arguments it passes to Analysis.
# ---------------------------------------------------------------------------

def _run_spec(monkeypatch=None) -> dict:
    captured: dict = {}

    def analysis(*args, **kwargs):
        captured["analysis_kwargs"] = kwargs
        return types.SimpleNamespace(pure=[], zipped_data=[], scripts=[], binaries=[],
                                     zipfiles=[], datas=[])

    def passthrough(*args, **kwargs):
        return types.SimpleNamespace()

    fake_hooks = types.ModuleType("PyInstaller.utils.hooks")
    fake_hooks.collect_all = lambda pkg: ([], [], [])
    fake_hooks.collect_submodules = lambda pkg: []
    fake_utils = types.ModuleType("PyInstaller.utils")
    fake_utils.hooks = fake_hooks
    fake_pyi = types.ModuleType("PyInstaller")
    fake_pyi.utils = fake_utils
    fakes = {"PyInstaller": fake_pyi, "PyInstaller.utils": fake_utils,
             "PyInstaller.utils.hooks": fake_hooks}

    ns = {"__file__": str(SPEC), "__name__": "paskills_spec",
          "Analysis": analysis, "PYZ": passthrough, "EXE": passthrough,
          "COLLECT": passthrough}
    saved = {k: sys.modules.get(k) for k in fakes}
    saved_cwd = Path.cwd()
    import os
    try:
        sys.modules.update(fakes)
        os.chdir(ROOT)  # the spec takes the project root from the cwd
        exec(compile(SPEC.read_text(encoding="utf-8"), str(SPEC), "exec"), ns)
    finally:
        os.chdir(saved_cwd)
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    ns.update(captured)
    return ns


def test_spec_hiddenimports_contain_every_collected_module():
    ns = _run_spec()
    hidden = set(ns["analysis_kwargs"]["hiddenimports"])
    collected = set(collect_agent_stdlib_imports(AGENTS))
    assert "filecmp" in hidden
    assert collected <= hidden, sorted(collected - hidden)


def test_spec_passes_the_excludes_list_to_analysis_unchanged():
    ns = _run_spec()
    excludes = ns["analysis_kwargs"]["excludes"]
    assert excludes is ns["EXCLUDES"]
    for name in ("tkinter", "scipy", "agents"):
        assert name in excludes


def test_spec_keeps_its_earlier_hidden_imports():
    hidden = set(_run_spec()["analysis_kwargs"]["hiddenimports"])
    assert {"yaml", "pandas", "msoffcrypto", "webview"} <= hidden


# ---------------------------------------------------------------------------
# What is NOT collected.
# ---------------------------------------------------------------------------

def test_third_party_local_and_relative_imports_are_not_collected():
    src = (
        "import yaml\n"
        "import pandas as pd\n"
        "from pandas import DataFrame\n"
        "from agents.outputs import ReplyWithOutputs\n"
        "import agents.registry\n"
        "from . import sibling\n"
        "from .sibling import thing\n"
        "from .. import parent\n"
        "import json\n"
    )
    assert imports_in_source(src) == {"json"}


def test_real_tree_collects_no_third_party_name():
    out = collect_agent_stdlib_imports(AGENTS)
    for bad in ("yaml", "pandas", "openpyxl", "agents"):
        assert not any(m == bad or m.startswith(bad + ".") for m in out), bad


# ---------------------------------------------------------------------------
# Imports hidden inside functions and try/except are collected.
# ---------------------------------------------------------------------------

def test_function_level_and_try_except_imports_are_collected(tmp_path):
    pkg = tmp_path / "skill_x"
    pkg.mkdir()
    (pkg / "agent.py").write_text(
        "def late():\n"
        "    import filecmp\n"
        "    from xml.etree import ElementTree\n"
        "    return filecmp, ElementTree\n"
        "\n"
        "try:\n"
        "    import zlib\n"
        "except ImportError:\n"
        "    zlib = None\n"
        "\n"
        "class K:\n"
        "    def m(self):\n"
        "        from email.mime.text import MIMEText\n"
        "        return MIMEText\n",
        encoding="utf-8",
    )
    out = collect_agent_stdlib_imports(tmp_path)
    for want in ("filecmp", "zlib", "xml.etree", "xml.etree.ElementTree",
                 "email.mime.text"):
        assert want in out, (want, out)


def test_nested_files_in_subfolders_are_walked(tmp_path):
    deep = tmp_path / "skill_x" / "scripts"
    deep.mkdir(parents=True)
    (deep / "extract.py").write_text("import colorsys\n", encoding="utf-8")
    assert "colorsys" in collect_agent_stdlib_imports(tmp_path)


# ---------------------------------------------------------------------------
# A file that does not parse fails loud.
# ---------------------------------------------------------------------------

def test_an_unparsable_file_fails_loud_and_names_the_file(tmp_path):
    (tmp_path / "good.py").write_text("import json\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def f(:\n    import filecmp\n", encoding="utf-8")
    with pytest.raises(AgentSourceError, match="broken.py"):
        collect_agent_stdlib_imports(tmp_path)


def test_a_file_that_is_not_utf8_fails_loud(tmp_path):
    (tmp_path / "odd.py").write_bytes(b"import json\n# \xff\xfe bad bytes\n")
    with pytest.raises(AgentSourceError, match="odd.py"):
        collect_agent_stdlib_imports(tmp_path)


def test_a_missing_agents_folder_fails_loud(tmp_path):
    with pytest.raises(AgentSourceError):
        collect_agent_stdlib_imports(tmp_path / "nope")


def test_spec_bundles_the_cryptography_submodule_an_agent_imports():
    """skill_ais_reconcile/decrypt.py imports cryptography.hazmat.primitives.padding;
    only agents import it, so the spec must list it (found by the packaged import check)."""
    assert "cryptography.hazmat.primitives.padding" in _run_spec()["analysis_kwargs"]["hiddenimports"]
    text = (AGENTS / "skill_ais_reconcile" / "decrypt.py").read_text(encoding="utf-8")
    assert "cryptography.hazmat.primitives.padding" in text

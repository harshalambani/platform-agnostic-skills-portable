"""Standard-library modules that skill agents import (YE-03).

``src/agents`` is shipped as raw ``.py`` data files and is excluded from
PyInstaller's Analysis (see ``paskills.spec``). A standard-library module that
only an agent imports is therefore never bundled, and the packaged app fails
with ``ModuleNotFoundError`` the first time that agent runs (``filecmp`` in the
Year-End Close skill was the first case).

``collect_agent_stdlib_imports`` lists every such module so the spec can add
them to ``hiddenimports``. The spec and the tests both use this one function.

Rules:
- Every ``*.py`` file under the agents folder is parsed with ``ast``. A file
  that does not parse raises ``AgentSourceError``; nothing is skipped quietly.
- Absolute imports are collected at any depth: inside functions, classes and
  ``try``/``except ImportError`` blocks too. Relative imports and anything
  that is not in ``sys.stdlib_module_names`` are left out.
- A dotted name is kept as written (``xml.etree.ElementTree``). For
  ``from pkg import name`` the submodule ``pkg.name`` is kept too when it
  exists, because PyInstaller does not follow ``from`` imports into
  submodules that are only loaded lazily.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

DEFAULT_AGENTS_DIR = Path(__file__).resolve().parent.parent / "src" / "agents"


class AgentSourceError(Exception):
    """A file under the agents folder could not be read or parsed."""


def _is_stdlib(dotted: str) -> bool:
    return dotted.split(".", 1)[0] in sys.stdlib_module_names


def _submodule_exists(dotted: str) -> bool:
    try:
        return importlib.util.find_spec(dotted) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def imports_in_source(source: str, filename: str = "<source>") -> set[str]:
    """Standard-library module names imported anywhere in ``source``."""
    try:
        tree = ast.parse(source, filename=filename)
    except (SyntaxError, ValueError) as exc:
        raise AgentSourceError(f"{filename}: cannot parse: {exc}") from exc
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_stdlib(alias.name):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                continue
            if not _is_stdlib(node.module):
                continue
            found.add(node.module)
            for alias in node.names:
                if alias.name != "*" and _submodule_exists(f"{node.module}.{alias.name}"):
                    found.add(f"{node.module}.{alias.name}")
    return found


def collect_agent_stdlib_imports(agents_dir: Path | None = None) -> list[str]:
    """Sorted, de-duplicated standard-library imports of every agent file."""
    root = Path(agents_dir) if agents_dir is not None else DEFAULT_AGENTS_DIR
    if not root.is_dir():
        raise AgentSourceError(f"agents folder not found: {root}")
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise AgentSourceError(f"{path}: cannot read: {exc}") from exc
        found |= imports_in_source(text, str(path))
    return sorted(found)

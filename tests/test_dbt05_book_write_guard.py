"""DBT-05 part 1: nothing in src/ or ui/ opens an accounting book for writing.

src/agents/gnc_book.py is the one shared opener and it only reads. This guard makes
that a failing test instead of a convention. It fails when a module under src/ or ui/:

  * opens a path that looks like a book (.gnucash, a book / gnucash / gnc variable)
    in a write mode, writes text or bytes to it, or copies / moves / renames onto it;
  * writes gzip data (gzip.open in a write mode, GzipFile in a write mode, gzip.compress);
  * connects to sqlite without mode=ro, or imports a book library (piecash, gnucash).

The one place that CREATES a book file is the year-end close copy, and it is pinned
below as an exclusive create of a NEW file (it can never overwrite an existing book).

The scanner is checked in both directions: it must flag the synthetic offenders and stay
quiet on the synthetic read-only snippets, so a scanner that stopped seeing writes would
fail here instead of silently passing.

Synthetic snippets only.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("src", "ui")

# What counts as "a book" in the text of a path expression.
BOOK_RX = re.compile(
    r"\.gnucash|\.gnc\b|gnucash_path|gnucash_file|gnc_path|gnc_file|\bbook\b|book_path|"
    r"new_book|\.book\b", re.I)

WRITE_MODE_CHARS = set("wax+")

# (file relative to the repo root, module-level function name) -> reason.
# These are the ONLY places allowed to put a book-shaped file on disk.
ALLOWED_BOOK_CREATORS = {
    ("src/agents/skill_year_end_close/agent.py", "_safe_copy"): (
        "year-end close copies the closing book to a NEW file (the Drive year folder and "
        "the next year's folder). The source is opened 'rb'; the destination is opened "
        "'xb' (exclusive create), so an existing book is never written to."),
}

# Hits the scanner may report in real code. Empty: no module writes a book today.
ALLOWED_SCANNER_HITS: dict = {}


def _mode_of(call: ast.Call, positional_index: int) -> str:
    mode = None
    if len(call.args) > positional_index and isinstance(call.args[positional_index], ast.Constant):
        mode = call.args[positional_index].value
    for kw in call.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            mode = kw.value.value
    return mode if isinstance(mode, str) else ""


def _is_write_mode(mode: str) -> bool:
    return bool(WRITE_MODE_CHARS & set(mode))


def _text(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001 -- unparse failing means we cannot judge; be loud elsewhere
        return ""


def _dotted(func: ast.AST) -> str:
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        parts.append(func.id)
    return ".".join(reversed(parts))


def find_book_writes(source: str) -> list:
    """(line, kind, detail) for every book write the source could do."""
    hits = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for n in names:
                if n.split(".")[0] in ("piecash", "gnucash"):
                    hits.append((node.lineno, "book-library", n))
            continue
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        last = name.rsplit(".", 1)[-1]

        # gzip written anywhere
        if name in ("gzip.open", "gzip.GzipFile"):
            mode = _mode_of(node, 1)
            if _is_write_mode(mode):
                hits.append((node.lineno, "gzip-write", name))
        elif name == "gzip.compress":
            hits.append((node.lineno, "gzip-write", name))

        # sqlite without mode=ro
        elif name == "sqlite3.connect":
            if "mode=ro" not in _text(node):
                hits.append((node.lineno, "sqlite-connect", _text(node)[:80]))

        # open(...) / Path.open(...) in a write mode on a book-like target
        elif last == "open":
            if name == "open":
                target = _text(node.args[0]) if node.args else ""
                mode = _mode_of(node, 1)
            else:
                target = _text(node.func.value) if isinstance(node.func, ast.Attribute) else ""
                mode = _mode_of(node, 0)
            if _is_write_mode(mode) and BOOK_RX.search(target):
                hits.append((node.lineno, "write-open", target[:80]))

        # Path.write_text / write_bytes on a book-like receiver
        elif last in ("write_text", "write_bytes") and isinstance(node.func, ast.Attribute):
            target = _text(node.func.value)
            if BOOK_RX.search(target):
                hits.append((node.lineno, last, target[:80]))

        # copy / move / rename / replace ONTO a book-like destination
        elif name in ("shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move",
                      "os.replace", "os.rename"):
            dest = _text(node.args[1]) if len(node.args) > 1 else ""
            if BOOK_RX.search(dest):
                hits.append((node.lineno, name, dest[:80]))
        elif last in ("rename", "replace") and isinstance(node.func, ast.Attribute) and node.args:
            if BOOK_RX.search(_text(node.args[0])) or BOOK_RX.search(_text(node.func.value)):
                if not isinstance(node.func.value, ast.Constant):   # str.replace(...) is not a file op
                    hits.append((node.lineno, last, _text(node.args[0])[:80]))
    return hits


def _source_files():
    for d in SCAN_DIRS:
        for p in sorted((ROOT / d).rglob("*.py")):
            yield p


# ---------------------------------------------------------------------------
# The guard on the real tree
# ---------------------------------------------------------------------------

def test_no_module_writes_a_book():
    found = {}
    for p in _source_files():
        rel = p.relative_to(ROOT).as_posix()
        for line, kind, detail in find_book_writes(p.read_text(encoding="utf-8")):
            found[(rel, line, kind)] = detail
    unexpected = {k: v for k, v in found.items() if (k[0], k[2]) not in ALLOWED_SCANNER_HITS}
    assert not unexpected, (
        "a module opens or writes something that looks like a book; if this is deliberate, "
        "add it to ALLOWED_SCANNER_HITS with a reason:\n"
        + "\n".join(f"  {f}:{ln} {kind} {detail}" for (f, ln, kind), detail in unexpected.items()))


def test_the_shared_opener_only_reads():
    src = (ROOT / "src/agents/gnc_book.py").read_text(encoding="utf-8")
    assert "gzip.decompress" in src
    assert find_book_writes(src) == []
    assert not re.search(r"gzip\.(open|compress|GzipFile)", src)


def test_allowed_creators_are_pinned_to_an_exclusive_create():
    for (rel, func), reason in ALLOWED_BOOK_CREATORS.items():
        assert reason
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == func), None)
        assert fn is not None, f"{rel}:{func} is gone; update the allowed table"
        opens = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and _dotted(c.func) == "open"]
        modes = sorted(_mode_of(c, 1) for c in opens)
        # source read-only, destination exclusive-create: nothing else, no 'w', 'a' or '+'
        assert modes == ["rb", "xb"], f"{rel}:{func} opens with modes {modes}"


def test_the_year_end_copy_is_called_only_with_a_new_destination_path():
    """Every call of _safe_copy in the year-end skill copies c.book (read) onto a path built
    for the NEW file: dest / new_book. Nothing else may be passed as the destination."""
    rel = "src/agents/skill_year_end_close/agent.py"
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    calls = [c for c in ast.walk(tree)
             if isinstance(c, ast.Call) and _dotted(c.func) == "_safe_copy"]
    assert len(calls) == 2
    assert sorted(_text(c.args[1]) for c in calls) == ["dest", "new_book"]
    assert all(_text(c.args[0]) == "c.book" for c in calls)


def _open_modes(source: str, func: str) -> list:
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == func), None)
    assert fn is not None, f"{func} is gone"
    opens = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and _dotted(c.func) == "open"]
    return sorted(_mode_of(c, 1) for c in opens)


def test_the_learnings_copy_is_pinned_to_an_exclusive_create():
    """YE-05's learned-rules copy may never write to an existing file: the source is
    opened 'rb' and the destination 'xb', nothing else."""
    src = (ROOT / "src/agents/skill_year_end_close/agent.py").read_text(encoding="utf-8")
    assert _open_modes(src, "_safe_copy_file") == ["rb", "xb"]


def test_the_learnings_copy_check_sees_a_write_mode():
    bad = "def _safe_copy_file(src, dst):\n    with open(src, 'rb') as a, open(dst, 'wb') as b:\n        pass\n"
    assert _open_modes(bad, "_safe_copy_file") != ["rb", "xb"]


def test_the_learnings_copy_never_takes_a_book():
    """Every call of _safe_copy_file copies a learned-rules file (src) to a new path;
    neither argument may be the book or the new book."""
    rel = "src/agents/skill_year_end_close/agent.py"
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    calls = [c for c in ast.walk(tree)
             if isinstance(c, ast.Call) and _dotted(c.func) == "_safe_copy_file"]
    assert calls
    assert all(_text(c.args[0]) == "src" for c in calls)
    assert sorted({_text(c.args[1]) for c in calls}) == ["alt", "tgt"]
    for c in calls:
        assert not BOOK_RX.search(_text(c.args[0]) + " " + _text(c.args[1]))


# ---------------------------------------------------------------------------
# The scanner itself (negative tests: it must see these)
# ---------------------------------------------------------------------------

OFFENDERS = {
    "write-open on a book path":
        "def f(book_path):\n    open(book_path, 'wb').write(b'x')\n",
    "append to a .gnucash literal":
        "with open('Family.gnucash', 'a') as f:\n    f.write('x')\n",
    "Path.open in w mode":
        "def f(gnucash_path):\n    gnucash_path.open('w')\n",
    "write_text on the book":
        "def f(book):\n    book.write_text('x')\n",
    "copy onto the book":
        "import shutil\ndef f(src, book):\n    shutil.copy2(src, book)\n",
    "move onto a .gnucash file":
        "import shutil\ndef f(src):\n    shutil.move(src, 'a.gnucash')\n",
    "rename to the book":
        "def f(tmp, book_path):\n    tmp.rename(book_path)\n",
    "gzip written":
        "import gzip\ndef f(p):\n    gzip.open(p, 'wt')\n",
    "gzip compress":
        "import gzip\ndef f(raw):\n    return gzip.compress(raw)\n",
    "sqlite connect read-write":
        "import sqlite3\ndef f(p):\n    return sqlite3.connect(p)\n",
    "book library import":
        "import piecash\n",
}

QUIET = {
    "read-only open of a book":
        "def f(book_path):\n    return open(book_path, 'rb').read()\n",
    "gzip decompress":
        "import gzip\ndef f(raw):\n    return gzip.decompress(raw)\n",
    "gzip read mode":
        "import gzip\ndef f(p):\n    return gzip.open(p, 'rt')\n",
    "sqlite opened read-only":
        "import sqlite3\ndef f(p):\n    return sqlite3.connect(f'file:{p}?mode=ro', uri=True)\n",
    "write to a csv report":
        "def f(report_path):\n    open(report_path, 'w').write('x')\n",
    "string replace":
        "def f(book_name):\n    return book_name.replace('a', 'b')\n",
    "copy a book OUT to a non-book path":
        "import shutil\ndef f(book, staging):\n    shutil.copy2(book, staging)\n",
}


def test_scanner_flags_every_synthetic_offender():
    for label, snippet in OFFENDERS.items():
        assert find_book_writes(snippet), f"scanner missed: {label}"


def test_scanner_stays_quiet_on_read_only_snippets():
    for label, snippet in QUIET.items():
        assert find_book_writes(snippet) == [], f"scanner flagged: {label}"

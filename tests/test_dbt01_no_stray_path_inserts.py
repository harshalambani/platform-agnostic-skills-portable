"""DBT-01 PR 4 + PR 6: production code reaches sys.path through agents/_paths.py only.

Two kinds of file may still edit sys.path directly:
  * EXCEPTIONS: files that run before `agents` can be imported, or that must make it
    importable for themselves (the three start-up files and scripts/gen_docs.py, plus
    the developer end-to-end script). Each is listed with its reason and its count.
  * STUB_FILES: scripts that are run on their own. Each carries the one identical
    stub (STUB below) that puts the folder holding the `agents` package on sys.path,
    and nothing else edits sys.path in it.
A new insert/append anywhere else fails this test, a listed file whose count changes
fails it, and a stub file whose stub differs from STUB fails it. Also checks that the
helper never resolves a folder against the current working directory.
"""
from __future__ import annotations

import ast
import os
import sys
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

from agents import _paths  # noqa: E402

EXCEPTIONS: dict[str, tuple[int, str]] = {
    "bundling/rthook_agents.py": (2, "start-up file: PyInstaller runtime hook (moves _MEIPASS to the front); runs before any import of the app"),
    "ui/webui.py": (3, "start-up file: app entry point; puts the project root and src/ on the path so `ui` and `agents` can be imported at all"),
    "ui/_firstwindow.py": (1, "start-up file: start-up window loader; runs before `agents` is imported"),
    "scripts/gen_docs.py": (1, "developer script run from the repo root; makes `agents` importable (path code deliberately left as it is)"),
    "src/run_4c_e2e.py": (1, "developer end-to-end script; makes `agents` importable"),
}

# The one stub every stand-alone script carries (PR 6). Identical text everywhere.
STUB = (
    "# DBT-01: put the folder that holds the `agents` package on sys.path (see agents/_paths.py).\n"
    "try:\n"
    "    import sys as _sys\n"
    "    from pathlib import Path as _Path\n"
    "    _dbt_root = next((_p for _p in _Path(__file__).resolve().parents\n"
    "                      if (_p / \"agents\" / \"_paths.py\").is_file()), None)\n"
    "    if _dbt_root is not None and str(_dbt_root) not in _sys.path:\n"
    "        _sys.path.insert(0, str(_dbt_root))\n"
    "except Exception:  # noqa: BLE001 - never stop a script from starting\n"
    "    pass\n"
)

STUB_FILES = frozenset({
    "src/agents/skill_26as/scripts/extract_26as_to_xlsx.py",
    "src/agents/skill_bob/scripts/extract_bob_statement.py",
    "src/agents/skill_cc_sort/scripts/extract_sort_cc_pdfs.py",
    "src/agents/skill_cc_transactions/scripts/create_cc_transaction_list.py",
    "src/agents/skill_hsbc/scripts/build_xlsx.py",
    "src/agents/skill_hsbc/scripts/ocr_to_tsv.py",
    "src/agents/skill_hsbc/scripts/parse_tsv.py",
    "src/agents/skill_kotak/scripts/extract_kotak_statement.py",
    "src/agents/skill_krc/scripts/parse_krc_ledger.py",
    "src/agents/skill_krc_gnucash/scripts/build_krc_gnucash.py",
    "src/agents/skill_krc_recon/scripts/parse_krc_bills.py",
    "src/agents/skill_26as_journal/scripts/build_tds_journals.py",
    "src/agents/skill_gnucash_intercompany/scripts/reconcile_intercompany.py",
    "src/agents/skill_gnucash_intercompany_matrix/scripts/matrix_recon.py",
    "src/agents/skill_gnucash_intercompany_matrix/scripts/matrix_report.py",
    "src/agents/skill_itr_workbook/scripts/apply_mapping_corrections.py",
    "src/agents/skill_itr_workbook/scripts/bootstrap_mappings.py",
    "src/agents/skill_itr_workbook/scripts/foreign_dividend_journal.py",
    "src/agents/skill_itr_workbook/scripts/parse_gnucash.py",
    "src/agents/skill_itr_workbook/scripts/suggest.py",
    "src/agents/skill_itr_workbook/agent.py",
    "src/agents/skill_gnucash_reconciler/agent.py",
    "src/agents/skill_gnucash_xml_extractor/agent.py",
})
ALLOWED = {**EXCEPTIONS, **{f: (1, "carries the uniform stub") for f in STUB_FILES}}

_SKIP_DIRS = {"tests", "venv", "vendor", "__pycache__", ".git", "node_modules", "build", "dist", "staging"}
_SCAN_TOP = ("src", "ui", "scripts", "bundling")


def _is_sys_path(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "path"
            and isinstance(node.value, ast.Name) and node.value.id in ("sys", "_sys"))


def path_edits(source: str) -> int:
    """How many places in `source` change sys.path (insert, append, extend, +=, =, slice)."""
    count = 0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("insert", "append", "extend", "remove", "pop")
                and _is_sys_path(node.func.value)):
            count += 1
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if _is_sys_path(t) or (isinstance(t, ast.Subscript) and _is_sys_path(t.value)):
                    count += 1
    return count


def _production_files():
    for top in _SCAN_TOP:
        base = ROOT / top
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for name in filenames:
                if name.endswith(".py"):
                    yield Path(dirpath) / name


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def _scan() -> dict[str, int]:
    found = {}
    for p in _production_files():
        if _rel(p) == "src/agents/_paths.py":
            continue
        n = path_edits(p.read_text(encoding="utf-8"))
        if n:
            found[_rel(p)] = n
    return found


# ---- the guard itself --------------------------------------------------------

def test_no_sys_path_edit_outside_the_listed_stubs():                    # NEGATIVE
    found = _scan()
    stray = {f: n for f, n in found.items() if f not in ALLOWED}
    assert not stray, (
        "production code must use agents/_paths.py (ensure_src / ensure_agents_dir / "
        f"ensure_scripts) instead of editing sys.path: {stray}")


def test_every_listed_stub_still_has_exactly_its_listed_edits():
    found = _scan()
    drift = {f: (found.get(f, 0), n) for f, (n, _why) in ALLOWED.items() if found.get(f, 0) != n}
    assert not drift, f"allow-list out of date (found, listed): {drift}"


def test_every_listed_stub_has_a_reason():
    assert all(why.strip() for _n, why in ALLOWED.values())


def test_every_stub_file_carries_the_identical_stub_exactly_once():
    bad = [f for f in sorted(STUB_FILES)
           if (ROOT / f).read_text(encoding="utf-8").count(STUB) != 1]
    assert not bad, f"stub missing, duplicated or changed in: {bad}"


def test_a_stub_that_differs_by_one_character_is_not_accepted():           # NEGATIVE
    src = (ROOT / "src/agents/skill_krc/scripts/parse_krc_ledger.py").read_text(encoding="utf-8")
    assert src.count(STUB) == 1
    assert src.replace("parents\n", "parent\n", 1).count(STUB) == 0


def test_no_file_is_both_an_exception_and_a_stub_file_and_all_exist():
    assert not (set(EXCEPTIONS) & STUB_FILES)
    assert all((ROOT / f).is_file() for f in ALLOWED)


@pytest.mark.parametrize("snippet", [
    "import sys\nsys.path.insert(0, '/x')\n",
    "import sys\nsys.path.append('/x')\n",
    "import sys\nsys.path += ['/x']\n",
    "import sys\nsys.path = ['/x']\n",
    "import sys\nsys.path[:] = ['/x']\n",
    "import sys as _sys\ndef f():\n    _sys.path.insert(0, 'x')\n",
])
def test_the_scanner_does_catch_each_form(snippet):                      # NEGATIVE of the scanner
    assert path_edits(snippet) == 1


def test_the_scanner_ignores_reads_and_comments():
    assert path_edits("import sys\n# sys.path.insert(0, 'x')\nx = sys.path[0]\nif 'a' in sys.path: pass\n") == 0


def test_a_new_insert_in_a_normal_module_would_be_flagged():             # NEGATIVE
    src = "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parent))\n"
    fake = "src/agents/skill_new/agent.py"
    assert path_edits(src) == 1 and fake not in ALLOWED


# ---- the helper never uses the working directory ----------------------------

def test_helper_ignores_the_current_directory(tmp_path, monkeypatch):    # NEGATIVE
    decoy = tmp_path / "agents" / "skill_itr_workbook" / "scripts"
    decoy.mkdir(parents=True)
    (tmp_path / "src").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend("")                  # '' = the current directory, as in an interactive run
    real_src = Path(_paths.__file__).resolve().parent.parent
    assert _paths.src_dir() == real_src
    assert _paths.agents_dir() == real_src / "agents"
    got = _paths.ensure_scripts("skill_itr_workbook")
    assert got == real_src / "agents" / "skill_itr_workbook" / "scripts"
    assert str(decoy) not in sys.path and str(tmp_path) not in sys.path
    assert all(Path(p).resolve() != decoy for p in sys.path if p)
    # a skill that exists only in the decoy is refused, not found through the cwd
    (tmp_path / "agents" / "skill_only_in_decoy" / "scripts").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        _paths.ensure_scripts("skill_only_in_decoy")

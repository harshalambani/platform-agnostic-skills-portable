"""LEG-13: no file writes where a financial year starts or ends by hand.

The one rule lives in src/agents/fin_year.py. This guard reads the syntax tree
of every .py file under src/ and ui/ and fails on a boundary written by hand:

  1. a call whose second and third arguments are 4 and 1, or 3 and 31
     (date(y, 4, 1), datetime(y, 3, 31));
  2. a month compared with 3 or 4 by >=, <, > or <= (the left side holds
     "month", or is m, mm or mo);
  3. in one "and": a month == 3 with a day == 31, or a month == 4 with a day == 1;
  4. a text constant (docstrings left out, the constant parts of f-strings
     included) that holds "-04-01" or "-03-31", or is "04-01", "03-31", "-04"
     or "-03".

ALLOWED lists the places that are not the year's boundary. An entry that no
longer matches a line fails the test too.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (file, the text of the line, why it is not the year's boundary)
ALLOWED: list[tuple[str, str, str]] = [
    ("src/agents/cc_cards.py", 'TOP_COMMENT = """\\',
     "the comment block of cc_cards.yaml gives 2026-04-01 as an example of a date the user types"),
    ("src/agents/cc_cards.py",
     'raise CardListError("\'ccp_split_from\' must be a date as text in quotes, like \\"2026-04-01\\"")',
     "an example date in an error message, not a year boundary"),
    ("src/agents/cc_cards.py",
     'raise CardListError("\'ccp_split_from\' must be a date like \\"2026-04-01\\"")',
     "an example date in an error message, not a year boundary"),
    ("src/agents/skill_itr_workbook/scripts/interest_234.py",
     "ay_start = date(int(year_key[:4]) + 1, 4, 1)",
     "section 234B counts interest from 1 April of the assessment year: fixed by law, not by the financial year"),
    ("src/agents/skill_partner_comp_recon/parsers/llp_statement.py",
     'previous_year_end = f"{int(prev_match.group(1))}-03-31"',
     "read from the firm's own statement, which says 31 March: this is the document's text, not our rule"),
]


# ------------------------------------------------------------- the scanner ---

def _names(node) -> str:
    """All the names and attributes inside an expression, lower case, one text."""
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.append(n.id.lower())
        elif isinstance(n, ast.Attribute):
            out.append(n.attr.lower())
    return " ".join(out)


def _is_month(node) -> bool:
    if isinstance(node, ast.Name) and node.id.lower() in ("m", "mm", "mo"):
        return True
    return "month" in _names(node)


def _is_day(node) -> bool:
    if isinstance(node, ast.Name) and node.id.lower() in ("d", "dd"):
        return True
    return "day" in _names(node)


def _const(node, value) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value == value


def _bad_text(s: str) -> bool:
    return "-04-01" in s or "-03-31" in s or s in ("04-01", "03-31", "-04", "-03")


def _doc_nodes(tree) -> set:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            b = n.body
            if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) \
                    and isinstance(b[0].value.value, str):
                out.add(id(b[0].value))
    return out


def _eq(node, left_test, value) -> bool:
    return (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)
            and ((left_test(node.left) and _const(node.comparators[0], value))
                 or (left_test(node.comparators[0]) and _const(node.left, value))))


def scan_source(source: str) -> list[tuple[int, str]]:
    """(line number, what) for each boundary written by hand in `source`."""
    tree = ast.parse(source)
    docs = _doc_nodes(tree)
    hits: list[tuple[int, str]] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and len(n.args) >= 3:
            if (_const(n.args[1], 4) and _const(n.args[2], 1)) or (_const(n.args[1], 3) and _const(n.args[2], 31)):
                hits.append((n.lineno, "a date written as 4/1 or 3/31"))
        elif isinstance(n, ast.Compare):
            parts = [n.left] + list(n.comparators)
            for i, op in enumerate(n.ops):
                if not isinstance(op, (ast.GtE, ast.Lt, ast.Gt, ast.LtE)):
                    continue
                a, b = parts[i], parts[i + 1]
                if (_is_month(a) and (_const(b, 3) or _const(b, 4))) or (_is_month(b) and (_const(a, 3) or _const(a, 4))):
                    hits.append((n.lineno, "a month compared with 3 or 4"))
        elif isinstance(n, ast.BoolOp) and isinstance(n.op, ast.And):
            if (any(_eq(v, _is_month, 3) for v in n.values) and any(_eq(v, _is_day, 31) for v in n.values)) or \
               (any(_eq(v, _is_month, 4) for v in n.values) and any(_eq(v, _is_day, 1) for v in n.values)):
                hits.append((n.lineno, "month and day equal to 31 March or 1 April"))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if _bad_text(n.value):
                hits.append((n.lineno, f"the text {n.value!r}"))
    return sorted(set(hits))


def _all_hits() -> list[tuple[str, int, str, str]]:
    out = []
    for folder in ("src", "ui"):
        for p in sorted((ROOT / folder).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            text = p.read_text(encoding="utf-8")
            lines = text.splitlines()
            for lineno, what in scan_source(text):
                out.append((rel, lineno, lines[lineno - 1].strip(), what))
    return out


# --------------------------------------------------------------- the tests ---

def test_no_file_writes_the_boundary_of_a_financial_year_by_hand():
    allowed = {(f, t) for f, t, _why in ALLOWED}
    stray = [(f, n, t, w) for f, n, t, w in _all_hits() if (f, t) not in allowed]
    assert not stray, "write it with agents/fin_year.py, or name it in ALLOWED:\n" + "\n".join(
        f"  {f}:{n}: {w}: {t}" for f, n, t, w in stray)


def test_every_allowed_entry_still_matches_a_line():
    seen = {(f, t) for f, _n, t, _w in _all_hits()}
    gone = [(f, t) for f, t, _why in ALLOWED if (f, t) not in seen]
    assert not gone, f"allowed entries that match no line any more: {gone}"


def test_every_allowed_entry_says_why():
    assert all(len(why) > 15 for _f, _t, why in ALLOWED)


# ---------------------------------------------------- the guard itself ---

CAUGHT = [
    "d = date(y, 4, 1)",
    "d = datetime(2025, 3, 31)",
    "d = dt.date(year + 1, 3, 31)",
    "x = 1 if month >= 4 else 0",
    "x = d.month < 4",
    "x = m > 3",
    "x = mo <= 3",
    "x = 4 <= month",
    "x = row.start_month < 3",
    "x = (d.month == 3 and d.day == 31)",
    "x = (m == 4 and day == 1)",
    "x = a == 1 and (d.month == 4 and dd == 1)",
    'x = "2026-04-01"',
    'x = "2026-03-31"',
    'x = "04-01"',
    'x = "03-31"',
    'x = "-04"',
    'x = "-03"',
    'x = f"{y}-04-01"',
    'x = f"{y}-03-31 to {z}"',
]

NOT_CAUGHT = [
    "d = date(y, 6, 15)",
    "d = date(y, 4, 15)",
    "d = date(y, 12, 15)",
    "d = date(y, 3, 15)",
    "x = d.month >= 6",
    "x = d.month == 4",
    "x = d.day == 31",
    "x = d.month == 3 and d.day == 15",
    "x = m == 4 and d == 15",
    'x = "2026-04-15"',
    'x = "15 June"',
    'x = "2026-06-15"',
    'x = "-0401"',
    'x = f"{y}-06-15"',
    'x = "-05"',
    'def f():\n    """From 2026-04-01 to 2027-03-31."""\n    return 1',
    'class C:\n    """Starts on "04-01"."""',
    '"""Module text: 2026-03-31."""',
    "x = foo >= 4",
    "x = date(y, m, 1)",
]


def test_the_guard_catches_every_form():
    for src in CAUGHT:
        assert scan_source(src), f"not caught: {src!r}"


def test_the_guard_leaves_alone_what_is_not_the_boundary():           # NEGATIVE
    for src in NOT_CAUGHT:
        assert scan_source(src) == [], f"wrongly caught: {src!r}: {scan_source(src)}"

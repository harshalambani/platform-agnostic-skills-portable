"""AUD-12: text that comes from statements stays text in spreadsheets.

A description, party name, scrip or account name that starts with = + - or @ must be shown
as text, never run as a formula, when a file the app wrote is opened in Excel. Amounts keep
their leading minus. Nothing held in memory changes.

Parts: (a) the rules table, (b) same bytes as the csv module for normal rows, (c) a source
scan that no file is written or read around the guard, (d) every workbook writer, (e) the
whole path of a description through the CSV files, (f) the old code fails (see the
`OLD` markers: these tests use only the public behaviour, so they fail on a tree without
the module or without the change).
"""
from __future__ import annotations

import ast
import csv
import io
import json
from pathlib import Path

import pytest

from agents import safe_cells as sc

ROOT = Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------- #
# (a) the rules
# --------------------------------------------------------------------------- #

NEEDS = [
    "=1+1", "=x", "=1", "+UPI/ab 12 | 3", "-1234-5678", "-2+3", "@name", "  =x",
    "- text", "+91 98765", "=SUM(1)", "-HYPERLINK(\"x\")", "+cmd", "@SUM(1)",
]
PLAIN = [
    "-1234.50", "+500", "-1,23,456.00", "-.5", "-5.00Cr", "- 12.5%", "-", "--", "-----",
    "", None, -5.0, 5, "UPI/x", "'=x", "plain text", "Rs 100", "-Rs. 5", "+INR 1,000.00 Dr",
    "-0", "+0.5%", "  -12", " ", "=", "+", "@", "= ", "-1,000", "-\u20b9 250.75 cr",
]


@pytest.mark.parametrize("text", NEEDS)
def test_needs_guard_true(text):
    assert sc.needs_guard(text) is True


@pytest.mark.parametrize("text", PLAIN)
def test_needs_guard_false(text):
    assert sc.needs_guard(text) is False


@pytest.mark.parametrize("text", NEEDS)
def test_safe_cell_puts_one_apostrophe(text):
    assert sc.safe_cell(text) == "'" + text


@pytest.mark.parametrize("text", PLAIN)
def test_safe_cell_leaves_the_rest_alone(text):
    assert sc.safe_cell(text) is text


@pytest.mark.parametrize("text", NEEDS + PLAIN)
def test_safe_cell_twice_is_once(text):
    once = sc.safe_cell(text)
    assert sc.safe_cell(once) == once


@pytest.mark.parametrize("text", NEEDS)
def test_plain_cell_undoes_safe_cell(text):
    assert sc.plain_cell(sc.safe_cell(text)) == text


def test_plain_cell_takes_off_only_one_apostrophe_and_only_a_guard():
    assert sc.plain_cell("'tis") == "'tis"
    assert sc.plain_cell("'-1234.50") == "'-1234.50"
    assert sc.plain_cell("'=x") == "=x"
    assert sc.plain_cell("''=x") == "''=x"          # one apostrophe only, and the rest has none to give
    assert sc.plain_cell(None) is None
    assert sc.plain_cell(5) == 5
    assert sc.plain_cell("") == ""


def test_amount_pattern_runs_in_linear_time():
    import time
    hostile = "-" + "1," * 40000 + "x"
    start = time.perf_counter()
    assert sc.needs_guard(hostile) is True
    assert sc.needs_guard("-" + "1" * 80000) is False
    assert sc.needs_guard("+" + " " * 80000 + "x") is True
    assert time.perf_counter() - start < 2.0


@pytest.mark.parametrize("text", [
    "-5" + " " * 40000 + "x",
    "-5" + " " * 20000 + "cr" + " " * 20000 + "x",
    "-" + " " * 15000 + "rs" + " " * 15000 + "x",
    "-" + "1" * 20000 + " " * 20000 + "x",
])
def test_amount_pattern_stays_linear_on_long_runs_of_spaces(text):
    import time
    start = time.perf_counter()
    assert sc.needs_guard(text) is True
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize("text, verdict", [
    ("-5 cr", False), ("-5cr %", False), ("- 5 Dr", False), ("-5  %", False),
    ("-5 crx", True), ("-5 c", True),
])
def test_amount_verdicts_are_unchanged_by_the_linear_pattern(text, verdict):
    assert sc.needs_guard(text) is verdict


# --------------------------------------------------------------------------- #
# (b) same bytes as the csv module for normal rows
# --------------------------------------------------------------------------- #

NORMAL_ROWS = [
    ["Date", "Narration", "Amount", "Balance"],
    ["2026-04-01", "UPI/ab 12 | 3", -1234.5, 100],
    ["2026-04-02", 'He said "hi", then left', "-1,23,456.00", None],
    ["2026-04-03", "two\nlines\r\nhere", "+500", 0.0],
    ["2026-04-04", "\u0939\u093f\u0928\u094d\u0926\u0940 \u092d\u0941\u0917\u0924\u093e\u0928 \u0aaa\u0ac7\u0aae\u0ac7\u0aa8\u0acd\u0a9f", "-5.00Cr", True],
    ["", "-", "--", "-----"],
    ["x" * 300, "it's", "a;b", "tab\there"],
]


def _csv_text(maker, rows, **kw):
    buf = io.StringIO(newline="")
    w = maker(buf, **kw)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def test_writer_same_bytes_for_normal_rows():
    assert _csv_text(sc.writer, NORMAL_ROWS) == _csv_text(csv.writer, NORMAL_ROWS)
    assert _csv_text(sc.writer, NORMAL_ROWS, delimiter=";", quoting=csv.QUOTE_ALL) == \
        _csv_text(csv.writer, NORMAL_ROWS, delimiter=";", quoting=csv.QUOTE_ALL)
    buf1, buf2 = io.StringIO(newline=""), io.StringIO(newline="")
    sc.writer(buf1).writerows(NORMAL_ROWS)
    csv.writer(buf2).writerows(NORMAL_ROWS)
    assert buf1.getvalue() == buf2.getvalue()


def test_dictwriter_same_bytes_for_normal_rows():
    heads = NORMAL_ROWS[0]
    dicts = [dict(zip(heads, r)) for r in NORMAL_ROWS[1:]]
    dicts.append({"Date": "d", "Narration": "n", "extra": "dropped"})
    outs = []
    for maker in (sc.DictWriter, csv.DictWriter):
        buf = io.StringIO(newline="")
        w = maker(buf, fieldnames=heads, extrasaction="ignore", restval="R")
        w.writeheader()
        w.writerows(dicts[:3])
        for d in dicts[3:]:
            w.writerow(d)
        outs.append(buf.getvalue())
    assert outs[0] == outs[1]


def test_dictwriter_still_raises_on_an_unknown_field():
    w = sc.DictWriter(io.StringIO(), fieldnames=["a"])
    with pytest.raises(ValueError):
        w.writerow({"a": 1, "b": 2})


def test_guarded_cells_are_written_with_one_apostrophe():
    buf = io.StringIO(newline="")
    w = sc.writer(buf)
    w.writerow(["=SUM(1)", "-1234.50", "+UPI/ab 12 | 3", None, 7])
    assert buf.getvalue() == "'=SUM(1),-1234.50,'+UPI/ab 12 | 3,,7\r\n"
    buf = io.StringIO(newline="")
    d = sc.DictWriter(buf, fieldnames=["n", "amt"])
    d.writeheader()
    d.writerow({"n": "@x", "amt": "-5"})
    assert buf.getvalue() == "n,amt\r\n'@x,-5\r\n"


def test_reader_same_rows_for_normal_text():
    text = _csv_text(csv.writer, NORMAL_ROWS)
    a = list(sc.DictReader(io.StringIO(text, newline="")))
    b = list(csv.DictReader(io.StringIO(text, newline="")))
    assert a == b


def test_reader_handles_restkey_and_missing_values():
    text = "a,b\r\n'=x,1,'+UPI/ab 2,tail\r\n'-2+3\r\n"
    rows = list(sc.DictReader(io.StringIO(text, newline=""), restkey="rest", restval=None))
    assert rows[0] == {"a": "=x", "b": "1", "rest": ["+UPI/ab 2", "tail"]}
    assert rows[1] == {"a": "-2+3", "b": None}


@pytest.mark.parametrize("text", [t for t in NEEDS + PLAIN[:12] if isinstance(t, str)])
def test_write_then_read_gives_the_same_text(text):
    buf = io.StringIO(newline="")
    w = sc.DictWriter(buf, fieldnames=["h", "v"])
    w.writeheader()
    w.writerow({"h": "k", "v": text})
    back = list(sc.DictReader(io.StringIO(buf.getvalue(), newline="")))
    assert back == [{"h": "k", "v": text}]


# --------------------------------------------------------------------------- #
# (c) no file is written or read around the guard
# --------------------------------------------------------------------------- #

# (relative path, call) -> (how many, why). An entry that matches nothing fails the test.
LEFT_ALONE = {
    ("src/agents/skill_parser_generator/templates/parser_template.py", "csv.DictWriter"):
        (1, "standalone template a developer copies; it must not import the app"),
    ("src/agents/skill_cc_sort/icici_csv.py", "csv.reader"):
        (2, "reads the bank's own download, not a file this app wrote"),
    ("src/agents/skill_gnucash_pipeline/agent.py", "csv.reader"):
        (1, "reads a bank's own download"),
    ("src/agents/skill_hdfc/agent.py", "csv.reader"):
        (1, "reads a bank's own download"),
    ("src/agents/skill_hsbc/scripts/parse_tsv.py", "csv.DictReader"):
        (1, "reads OCR output of a statement, not a file this app wrote for Excel"),
    ("src/agents/skill_itr_workbook/scripts/schedules.py", "csv.DictReader"):
        (3, "reference tables shipped with the app"),
    ("src/agents/skill_itr_workbook/scripts/write_workbook.py", "wb.save"):
        (1, "formula workbook: the app's own formulas go through safe_cells.Formula, text through put()"),
    ("src/agents/skill_itr_workbook/scripts/write_advance_tax_workbook.py", "wb.save"):
        (1, "formula workbook: same as the ITR workbook"),
    ("src/agents/skill_cc_transactions/scripts/create_cc_transaction_list.py", "reads.save"):
        (1, "saves a plain text file of reads, not a workbook"),
    ("src/agents/skill_partner_comp_recon/writer.py", "wb.save"):
        (1, "formula workbook with its own text marker, pinned by test_h35_09_formula_workbook"),
}
_BAD_CALLS = {"csv.writer", "csv.DictWriter", "csv.reader", "csv.DictReader"}


def _source_files():
    for top in ("src", "ui"):
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if "/__pycache__/" in rel or rel == "src/agents/safe_cells.py":
                continue
            yield rel, p


def _scan_source(text: str, filename: str = "x.py") -> dict[str, int]:
    """Names of the calls and imports in one source text that go around the guard."""
    found: dict[str, int] = {}

    def add(name):
        found[name] = found.get(name, 0) + 1

    uses_openpyxl = "openpyxl" in text
    tree = ast.parse(text, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "csv":
            if any(a.name in ("writer", "DictWriter", "reader", "DictReader") for a in node.names):
                add("from csv import")
        elif isinstance(node, ast.Import):
            if any(a.name == "csv" and a.asname for a in node.names):
                add("import csv as")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            base = node.func.value
            if isinstance(base, ast.Name) and f"{base.id}.{attr}" in _BAD_CALLS:
                add(f"{base.id}.{attr}")
            elif attr in ("to_csv", "to_excel"):
                add(attr)
            elif attr == "save" and uses_openpyxl:
                add(f"{ast.unparse(base)}.save")
    return found


def _calls_around_the_guard():
    found: dict[tuple[str, str], int] = {}
    for rel, p in _source_files():
        for name, count in _scan_source(p.read_text(encoding="utf-8"), rel).items():
            found[(rel, name)] = count
    return found


def test_the_scan_itself_catches_what_it_should():
    assert _scan_source("def f(book, p):\n    book.save(p)\n") == {}          # no openpyxl: not a workbook
    assert _scan_source("import openpyxl\ndef f(book, p):\n    book.save(p)\n") == {"book.save": 1}
    assert _scan_source("import openpyxl\nclass A:\n    def f(self):\n        self.wb.save('x')\n") == {"self.wb.save": 1}
    assert _scan_source("from csv import writer\n") == {"from csv import": 1}
    assert _scan_source("from csv import DictReader, Error\n") == {"from csv import": 1}
    assert _scan_source("import csv as c\nc.writer(f)\n") == {"import csv as": 1}
    assert _scan_source("import csv\nw = csv.writer(f)\n") == {"csv.writer": 1}
    assert _scan_source("df.to_csv('x')\n") == {"to_csv": 1}
    # a clean source, and imports that cannot write or read a row, are not caught
    assert _scan_source("import csv\nfrom csv import Error\nfrom agents import safe_cells\n"
                        "w = safe_cells.writer(f)\n") == {}


def test_nothing_is_written_or_read_around_the_guard():
    found = _calls_around_the_guard()
    unexpected = {k: v for k, v in found.items() if k not in LEFT_ALONE}
    assert not unexpected, (
        "use agents.safe_cells (writer / DictWriter / DictReader / save_text_workbook / put) "
        f"or list the file with a reason in LEFT_ALONE: {unexpected}")


def test_every_left_alone_entry_still_matches():
    found = _calls_around_the_guard()
    stale = {k: (found.get(k, 0), v[0]) for k, v in LEFT_ALONE.items() if found.get(k, 0) != v[0]}
    assert not stale, f"entry no longer matches (found, listed): {stale}"
    assert all(reason.strip() for _n, reason in LEFT_ALONE.values())


# --------------------------------------------------------------------------- #
# (d) every workbook writer
# --------------------------------------------------------------------------- #

import importlib.util  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from datetime import date, datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import openpyxl  # noqa: E402

T1, T2, T3, T4 = "=1+1", "+a/b 1", "-2+3", "@x"
TOKENS = (T1, T2, T3, T4)


def _cells(path):
    wb = openpyxl.load_workbook(path)
    return [c for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]


def _assert_text_only(path, expected, *, numbers=True):
    """No cell is a formula; every expected text is read back exactly (leading spaces of
    an indent aside); a text that needs a guard is stored as text with the quote prefix."""
    cells = _cells(path)
    formulas = [(c.coordinate, c.value) for c in cells if c.data_type == "f"]
    assert not formulas, f"formula cells in a workbook with no formulas: {formulas[:5]}"
    found = {c.value.strip() for c in cells if isinstance(c.value, str)}
    for text in expected:
        assert text in found, f"{text!r} not read back as exact text"
    for c in cells:
        if isinstance(c.value, str) and sc.needs_guard(c.value):
            assert c.data_type == "s" and c.quotePrefix is True, c.coordinate
    if numbers:
        assert any(isinstance(c.value, (int, float)) and not isinstance(c.value, bool) for c in cells), \
            "amounts must still be numbers"


def _load_script(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_save_text_workbook_and_put_on_a_plain_workbook(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([T1, T2, T3, T4, "-1234.50", "fine", 12, -5.5])
    out = tmp_path / "plain.xlsx"
    sc.save_text_workbook(wb, out)
    _assert_text_only(out, TOKENS)
    back = openpyxl.load_workbook(out).active
    assert [c.value for c in back[1]][4:] == ["-1234.50", "fine", 12, -5.5]
    assert back["E1"].quotePrefix is not True       # an amount is not touched
    wb2 = openpyxl.Workbook()
    c = wb2.active["A1"]
    sc.put(c, sc.Formula("=SUM(B1:B2)"))
    sc.put(wb2.active["A2"], "=SUM(B1:B2)")
    assert wb2.active["A1"].data_type == "f"
    assert wb2.active["A2"].data_type == "s" and wb2.active["A2"].value == "=SUM(B1:B2)"


def test_ais_workbook_keeps_text_as_text(tmp_path):
    from test_ais_reconcile import _element, _reco_report, X
    els = [_element("tdsTcs", T1, flag_detail_mismatch=True, detail_sum=500, reported=300),
           _element("sft", T3)]
    out = tmp_path / "ais.xlsx"
    X.write_reco_workbook(_reco_report(els, taxpayer_name=T2), str(out))
    _assert_text_only(out, [T1, T3])


def test_coverage_workbook_keeps_text_as_text(tmp_path):
    from agents.skill_gnucash_coverage import excel_writer as xw
    gap = SimpleNamespace(account_path=T1, book="B", months_text="Jun", trailing_months=0, meaning=T2)
    res = SimpleNamespace(account_path=T3, book=T4, is_core=True, entity="E", fy_key="2025-26",
                          txns_in_fy=3, months_with_txns=2, months_checked=3,
                          first_in_fy="2025-04-01", last_in_fy="2025-06-01")
    scan = SimpleNamespace(opening_line=lambda: "Opening", books_scanned=1, include_other=False,
                           sections=lambda: [("Bank", [gap])], results=[res])
    out = tmp_path / "cov.xlsx"
    xw.write_report_workbook(scan, str(out))
    _assert_text_only(out, [T1, T2, T3, T4])


def test_intercompany_workbooks_keep_text_as_text(tmp_path):
    from test_intercompany_reco_real_functions import alice, bob, make_book, ric, mr
    import matrix_report as mrep
    a = alice(tmp_path, [("2025-06-10", T1 + " loan", -1_000_000, "bob")])
    b = bob(tmp_path, [("2025-06-11", T2 + " loan", 1_200_000, "alice")])
    out = tmp_path / "pair.xlsx"
    ric.main([a, b, str(out)])
    cells = _cells(out)
    assert not [c for c in cells if c.data_type == "f"]
    texts = {c.value.strip() for c in cells if isinstance(c.value, str)}
    assert any(t.startswith(T1) for t in texts) and any(t.startswith(T2) for t in texts)
    for c in cells:
        if isinstance(c.value, str) and sc.needs_guard(c.value):
            assert c.data_type == "s" and c.quotePrefix is True
    # the matrix report
    sub = tmp_path / "m"
    sub.mkdir()
    ma = make_book(sub, "AliceRao2526", {"bob": ("Bob Rao", "ASSET"), "carol": ("Carol Rao", "ASSET")},
                   [("2025-06-10", T3 + " loan", -1_000_000, "bob"), ("2025-07-01", T4 + " loan", -400_000, "carol")])
    mb = bob(sub, [])
    mc = make_book(sub, "CarolRao2526", {"alice": ("Alice Rao", "LIABILITY")}, [])
    m = mr.run_matrix([ma, mb, mc])
    out2 = tmp_path / "matrix.xlsx"
    mrep.write_matrix_workbook(m, str(out2))
    cells = _cells(out2)
    assert not [c for c in cells if c.data_type == "f"]
    assert any(isinstance(c.value, str) and c.value.strip().startswith((T3, T4)) for c in cells)


def test_krc_bills_workbook_keeps_text_as_text(tmp_path):
    mod = _load_script("src/agents/skill_krc_recon/scripts/parse_krc_bills.py", "aud12_krc_bills")
    bill = {"cn_no": "1", "type": "Trade Bill", "file": "f.pdf", "date": "2025-05-26", "settlement": "S1",
            "payinout": "2025-05-28", "security": T1, "quantity": 100, "direction": "Sell",
            "brokerage": 150.0, "net_amount": 49773.0, "client_code": "A1"}
    line = {"cn_no": "1", "type": "Trade Bill", "bs": "S", "security": T2, "series": "EQ",
            "reversal_date": None, "quantity": 100, "rate": 500.0, "net_rate": 497.0,
            "proc_charge": 0.0, "net_amount": 49700.0}
    row = {"date": "2025-05-26", "vno": "9", "particulars": T3, "chqno": "", "debit": None, "credit": 5.0,
           "balance": 5.0, "drcr": "Cr", "tag": T4, "category": "Trade Bill", "bill_cn": "1",
           "bill_settlement": "S1", "match": "MATCHED", "note": T1}
    diag = {"n_bills": 1, "matched_both": 1, "n_rows": 1, "bills_total": 1.0, "matched_total": 1.0}
    out = tmp_path / "krc.xlsx"
    mod.write_workbook(str(out), [bill], [line], [row], [dict(bill, cn_no=T4)], diag)
    _assert_text_only(out, [T1, T2, T3, T4])


def test_krc_ledger_workbook_keeps_text_as_text(tmp_path):
    mod = _load_script("src/agents/skill_krc/scripts/parse_krc_ledger.py", "aud12_krc_ledger")
    row = {"date": "2025-05-26", "vno": "9", "particulars": T1, "chqno": "", "debit": None,
           "credit": 5.0, "balance": 5.0, "drcr": "Cr", "tag": T2}
    ref = {"ref_type": T3, "date": "2025-05-26", "vno": "9", "exchange": "NSE", "settlement_or_utr": T4}
    out = tmp_path / "ledger.xlsx"
    mod.write_xlsx([row], [ref], str(out))
    _assert_text_only(out, TOKENS)


def test_cc_spend_booking_workbook_keeps_text_as_text(tmp_path):
    from agents.skill_cc_spend_booking import report as rp
    rep = rp.RunReport(issues=[T1, T2 + " second"], emi={"rows": [SimpleNamespace(
        card="C", period="p", date="2025-01-01", kind="k", description=T3, amount=5.0, direction="Dr")]})
    out = tmp_path / "ccsb.xlsx"
    rp.write_workbook(rep, str(out))
    _assert_text_only(out, [T1, T3])


def test_cc_transactions_workbook_keeps_text_as_text(tmp_path):
    from agents.skill_cc_transactions.agent import _load_script as load_cc
    mod = load_cc()
    r = mod.Row("BankX", "Gold", datetime(2025, 5, 1), T1, 150.0, "Dr", statement=T2)
    fee = mod.FeeLine(mod.Row("BankX", "Gold", datetime(2025, 5, 2), T3, 10.0, "Dr", kind="fee", statement="s"))
    tie = mod.TieOut("BankX-Gold", "May", "f.pdf", None, 0.0, 0.0, 150.0, 10.0, 0.0, 160.0, 160.0, 0.0,
                     "PASS", note=T4, gap="")
    out = tmp_path / "cct.xlsx"
    mod.write_excel([r], [tie], [fee], [T2 + ".pdf"], [T3 + " issue"], "range", str(out))
    _assert_text_only(out, [T1, T3])


def test_hsbc_workbook_keeps_text_as_text(tmp_path):
    import json
    data = [
        {"type": "brought_forward", "date": "2025-04-01", "balance": 100.0},
        {"type": "txn", "date": "2025-04-02", "desc": T1, "cleaned_desc": T1, "txn_no": T2,
         "extra_info": T3, "deposit": None, "withdrawal": 10.0, "balance": 90.0},
        {"type": "txn", "date": "2025-04-03", "desc": T4, "cleaned_desc": T4, "txn_no": "-", "extra_info": "",
         "deposit": 5.0, "withdrawal": None, "balance": 95.0},
    ]
    src = tmp_path / "enriched.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "hsbc.xlsx"
    script = ROOT / "src" / "agents" / "skill_hsbc" / "scripts" / "build_xlsx.py"
    run = subprocess.run([sys.executable, str(script), "--in", str(src), "--out", str(out)],
                         capture_output=True, text=True, cwd=str(tmp_path))
    assert run.returncode == 0, run.stderr
    _assert_text_only(out, [T1, T2, T3, T4])


def test_26as_workbook_keeps_text_as_text(tmp_path, monkeypatch):
    import synthetic_26as as syn
    text = syn.SYNTHETIC_26AS_TEXT.replace("SAMPLE BANK ONE LIMITED", T1 + " BANK ONE LIMITED") \
                                  .replace("SAMPLE FINANCE TWO LIMITED", T3 + " FINANCE LIMITED")
    out = tmp_path / "26as.xlsx"
    syn.extract_synthetic_xlsx(syn.load_extractor(), monkeypatch, out, text)
    cells = _cells(out)
    assert not [c for c in cells if c.data_type == "f"]
    names = [c for c in cells if isinstance(c.value, str) and c.value.startswith((T1, T3))]
    assert names and all(c.data_type == "s" and c.quotePrefix is True for c in names)


def test_mf_cas_workbook_keeps_text_as_text(tmp_path, monkeypatch):
    import msoffcrypto
    import test_mf_cas as tm
    monkeypatch.setattr(msoffcrypto, "OfficeFile", lambda f: tm._FakeOfficeFile(f, expected_password="pw"))
    sections = tm._all_three_sections_minimal()
    sections[tm.cg_parser._SECTION_ST] = [
        (tm.cg_parser._SECTION_GAIN_ROW_LABEL[tm.cg_parser._SECTION_ST], [500.0, 0, 0, 0, 0], 500.0)]
    src = tm._build_cg_workbook(
        summary_rows={"equity": sections, "nonequity": tm._all_three_sections_minimal()},
        scheme_total=(9.0, 0.0, 0.0, None, None, 500.0, 0.0, 0.0),
        txn_rows=[("F1", "Test Fund House", "FOLIO/CG/777", T1 + " Grandfathered Fund - Growth (INF000A00777)",
                   "Purchase", date(2016, 6, 1), 10.0, 10.0, 50.0, 500.0, 62.5, 625.0, 65.0, 650.0,
                   "Redemption", date(2022, 3, 1), 10.0, 1000.0, 100.0, 0.0, 0.0, 500.0, None, 0.0, 0.0)])
    for ws in src.worksheets:                      # the registrar's file holds this as plain text
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    c.data_type = "s"
    src_path = tmp_path / "source.xlsx"
    src.save(src_path)
    out = tmp_path / "report.xlsx"
    summary = tm.mf_agent.run(str(src_path), str(out), cas_password="pw")
    assert "ERROR" not in summary
    cells = _cells(out)
    assert not [c for c in cells if c.data_type == "f"]
    hit = [c for c in cells if isinstance(c.value, str) and c.value.startswith(T1)]
    assert hit and all(c.data_type == "s" and c.quotePrefix is True for c in hit)
    # the CSV sidecar of the same run carries one apostrophe
    sidecar = (tmp_path / "report_matched_lots.csv").read_text(encoding="utf-8")
    assert "'" + T1 in sidecar and "''" not in sidecar


def test_itr_stub_workbook_keeps_text_as_text(tmp_path):
    from agents.skill_itr_workbook.agent import _write_stub_workbook
    out = tmp_path / "stub.xlsx"
    _write_stub_workbook(str(out), "\n".join(["line one", T1, T2]))
    _assert_text_only(out, [T1, T2], numbers=False)


# ----- the two workbooks that hold the app's own formulas ----------------------

ITR_DIR = ROOT / "tests" / "skill_itr_workbook"
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"
RENAMES = {"Bank Interest": T1 + " Bank Interest", "SynthCorp Shares": T4 + "SynthCorp Shares",
           "Business Expenses": T3 + " Expenses", "TDS on Interest": T2 + " TDS"}


def _neutral(text):
    """The same text with its first character swapped for one that keeps the sort order
    but starts no formula, so the 'plain' run has the same shape as the marked run."""
    return {"=": "3", "+": "1", "-": "2", "@": "4"}[text[0]] + text[1:]


def _write_itr(tmp_path, tag, *, renamed, country):
    import configs
    import mapping as mapping_engine
    import parse_eguile as pe
    import parse_foreign as pf
    import parse_form16
    import parse_gnucash as pg
    import rules as rules_engine
    import schedules as sch
    import write_workbook as ww
    fg = _load_script("tests/skill_itr_workbook/fixture_gen.py", "aud12_fixture_gen")
    html = fg.build_syn_ind_html()
    for old, new in RENAMES.items():
        assert f">{old}<" in html
        html = html.replace(f">{old}<", f">{new if renamed else _neutral(new)}<")
    fixtures = ITR_DIR / "fixtures"
    tree = pe.parse_html(html)
    loaded = configs.load_mapping(fixtures / "syn_ind.mapping.yaml")
    result = mapping_engine.resolve_tree(tree, loaded)
    book = pg.parse_book(fixtures / "syn_ind.gnucash")
    form16 = parse_form16.parse_form16(fixtures / "syn_ind_form16.pdf")
    rules = rules_engine.load_rules(RULES_DIR, "2024-25")
    entity = configs.load_entities(ROOT / "bundling" / "canonical" / "itr" / "entities.example.yaml")["SYN-IND"]
    scrips = configs.load_scrips(ROOT / "bundling" / "canonical" / "itr" / "scrips.example.yaml")
    row = pf.ScheduleFSIRow(head_of_income="Other Sources", country_code="999", country=country, tin=None,
                            income=100000.0, tax_paid_outside=15000.0, tax_payable_india=None,
                            tax_relief=None, dtaa_article=None)
    report = pf.ForeignIncomeReport(
        source_path="<in-memory>", financial_year="2024-25", report_as_on=None,
        schedule_fa=pf.ScheduleFAData(), schedule_fsi=pf.ScheduleFSIData(rows=[row], financial_year="2024-25"),
        form_67=pf.Form67Data(), schedule_tr=pf.ScheduleTRData(),
        dividend=pf.DividendData(total=1000.0, financial_year="2024-25",
                                 quarterly=[pf.QuarterlyBucket("1-Apr to 15-Jun", 1000.0, series="Dividend Income")]),
        interest=pf.InterestData())
    model = sch.build_all_schedules(tree, result.resolved, book, form16, "2024-25", rules, "new", entity.status,
                                    entity.dob, scrips, sch.load_fmv_tables(), foreign_report=report)
    for lot in model.capital_gains.lot_rows:
        object.__setattr__(lot, "scrip", (T1 if renamed else _neutral(T1)) + " " + lot.scrip)
    out = tmp_path / f"itr_{tag}.xlsx"
    ww.write_workbook(str(out), tree, model, rules, rules_engine.load_user_rules(RULES_DIR / "user_rules.yaml"),
                      entity, "new", "2024-25", form16.opted_out_115bac, [], [], [], result.unmapped, "v1",
                      "2026-01-01T00:00:00", {}, result.resolved, loaded.entries)
    return out


def _formulas_and_text_starting_with_equals(path):
    wb = openpyxl.load_workbook(path)
    formulas, texts = 0, []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type == "f":
                    formulas += 1
                elif isinstance(c.value, str) and c.value.lstrip().startswith(("=", "+", "-", "@")) \
                        and sc.needs_guard(c.value):
                    texts.append(c)
    return formulas, texts


def test_itr_workbook_text_stays_text_and_formulas_stay_formulas(tmp_path):
    plain = _write_itr(tmp_path, "plain", renamed=False, country=_neutral(T1 + " Land"))
    marked = _write_itr(tmp_path, "marked", renamed=True, country=T1 + " Land")
    f_plain, texts_plain = _formulas_and_text_starting_with_equals(plain)
    f_marked, texts_marked = _formulas_and_text_starting_with_equals(marked)
    assert f_plain > 100                       # the workbook really is formula-driven
    assert f_marked == f_plain                 # a forgotten Formula() would freeze one and move this

    def formula_map(path):
        return {(ws.title, c.coordinate): c.value for ws in openpyxl.load_workbook(path).worksheets
                for row in ws.iter_rows() for c in row if c.data_type == "f"}
    assert formula_map(marked) == formula_map(plain)    # the same formula in the same cell
    shown = {c.value.strip() for c in texts_marked}
    for name in (T1 + " Bank Interest", T4 + "SynthCorp Shares", T3 + " Expenses"):
        assert name in shown, name
    assert all(c.data_type == "s" and c.quotePrefix is True for c in texts_marked)
    # no text cell anywhere reads as the start of a formula of the app's own kind either
    assert all(not c.value.startswith("='") for c in texts_marked)
    # amounts are still numbers: the same set of numeric cells as the plain run
    def numbers(p):
        return sorted((ws.title, c.coordinate) for ws in openpyxl.load_workbook(p).worksheets
                      for row in ws.iter_rows() for c in row
                      if isinstance(c.value, (int, float)) and not isinstance(c.value, bool))
    assert numbers(marked) == numbers(plain)


def test_itr_workbook_every_formula_cell_of_a_plain_run_is_unchanged(tmp_path):
    """Same inputs as before the change would give: every '=' cell is a formula."""
    plain = _write_itr(tmp_path, "plain2", renamed=False, country="Exampleland")  # neutral names
    wb = openpyxl.load_workbook(plain)
    stuck = [(ws.title, c.coordinate, c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row
             if isinstance(c.value, str) and c.value.startswith("=") and c.data_type != "f"]
    assert not stuck, stuck[:5]


def test_advance_tax_workbook_text_stays_text_and_formulas_stay_formulas(tmp_path):
    import advance_tax as adv
    import rules as rules_engine
    import write_advance_tax_workbook as wr

    rules = rules_engine.load_rules(RULES_DIR, "2024-25")

    def build(note, name):
        inp = adv.EstimateInput(
            entity_name=name, fy="2024-25", regime="new", as_of=date(2024, 9, 15),
            salary=adv.ProjectedHead(actual_to_date=900_000.0, one_off=20_000.0, change=10_000.0),
            interest=adv.ProjectedHead(actual_to_date=10_000.0),
            tds=adv.ProjectedHead(actual_to_date=40_000.0, one_off=0.0, change=15_000.0),
            capital_gains=[adv.CapitalGainItem(amount=200_000.0, gain_type="LTCG_112A",
                                               sale_date=date(2024, 8, 1), note=note),
                           adv.CapitalGainItem(amount=5_000.0, gain_type="LTCG_112A", sale_date=None, note=note)],
            advance_tax_paid=[(date(2024, 6, 10), 20_000.0)])
        out = tmp_path / f"adv_{abs(hash((note, name)))}.xlsx"
        wr.write_workbook(adv.build_estimate(inp, rules), out)
        return out

    plain = build("a note", "SYN-TEST")
    marked = build(T1 + " note", T2 + " entity")
    f_plain, _ = _formulas_and_text_starting_with_equals(plain)
    f_marked, _ = _formulas_and_text_starting_with_equals(marked)
    assert f_plain > 10 and f_marked == f_plain
    wb = openpyxl.load_workbook(marked)
    stuck = [(ws.title, c.coordinate) for ws in wb.worksheets for row in ws.iter_rows() for c in row
             if isinstance(c.value, str) and c.value.startswith("=") and c.data_type != "f"]
    assert not stuck
    texts = [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if isinstance(c.value, str)]
    assert any(T1 + " note" in t for t in texts)


# --------------------------------------------------------------------------- #
# (e) a description through every CSV file, end to end (no AI)
# --------------------------------------------------------------------------- #

NARRATIONS = ["+UPI/ab 12 | 3", "=SUM(1)"]


@pytest.fixture()
def _tmp_known(tmp_path, monkeypatch):
    from ui import _safe_paths
    monkeypatch.setattr(_safe_paths, "known_folders", lambda: [tmp_path.resolve()])
    monkeypatch.chdir(tmp_path)        # the rules resolver must never scan a real Data folder


def _plain_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _exact_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(sc.DictReader(f))


def _one_apostrophe(path, narration):
    text = Path(path).read_text(encoding="utf-8")
    assert text.count("'" + narration) == 1, text
    assert "''" not in text
    assert "'-500.00" not in text and "'-1" not in text        # a negative amount is never guarded
    rows = _plain_rows(path)
    assert [r for r in rows if r.get("Description") == "'" + narration or r.get("Account") == "'" + narration]


@pytest.mark.parametrize("narration", NARRATIONS)
def test_description_goes_through_every_csv_with_one_apostrophe(tmp_path, monkeypatch, _tmp_known, narration):
    import gnc_book_fixture as fx
    from agents import bank_balance_gate as gate
    from agents import canonical_io as cio
    from agents.skill_gnucash_account_mapper import agent as mapper
    from agents.skill_gnucash_account_mapper.persistent_rules import load_overrides
    from ui.tabs import gnucash_review as gr_review

    rows = [
        {"Date": "2025-08-01", "Transaction ID": "T1", "Description": narration, "Account": "",
         "Deposit": "", "Withdrawal": "100.00", "Balance": "-500.00", "Currency": "INR"},
        {"Date": "2025-08-02", "Transaction ID": "T2", "Description": "plain shop", "Account": "",
         "Deposit": "", "Withdrawal": "50.00", "Balance": "-550.00", "Currency": "INR"},
    ]
    # 1. canonical CSV
    canon = cio.write_canonical_csv(rows, tmp_path / "canon.csv")
    _one_apostrophe(canon, narration)
    assert [r["Description"] for r in _exact_rows(canon)] == [narration, "plain shop"]
    assert [r["Balance"] for r in _plain_rows(canon)] == ["-500.00", "-550.00"]

    # 2. the mapper reads it back as the exact text and writes the import-ready file
    book = fx.write_book(tmp_path / "synbook.gnucash", fx.standard_accounts(), [])
    cfg = tmp_path / "settings" / "config.yaml"
    monkeypatch.setattr(gr_review._config_mod, "PORTABLE_CONFIG_PATH", cfg)
    out = tmp_path / "import_ready.csv"
    mapper.run(book, str(canon), str(out), config_path=str(cfg), bank_name="HDFC",
               gnucash_bank_account=fx.P_HDFC1)
    _one_apostrophe(out, narration)
    assert [r["Description"] for r in _exact_rows(out)][0] == narration
    assert [r["Balance"] for r in _plain_rows(out)] == ["-500.00", "-550.00"]

    # 3. Review: change the account of that row, save twice
    def save(all_rows, account):
        changes = [dict(all_rows[0], _idx=0, _orig=all_rows[0]["Account"], Account=account)]
        edited = [dict(r) for r in all_rows]
        edited[0]["Account"] = account
        edited[0]["Confidence"] = "override"
        payload = json.dumps({"context": {"csv_path": str(out), "gnucash_file": str(book)},
                              "changes": changes, "all_rows": edited})
        status, _ = gr_review._save_changes(payload)
        assert "Saved" in status or "re-exported" in status, status
        return status

    first = _exact_rows(out)
    assert first[0]["Description"] == narration
    save(first, "Expenses:Food:Dining")
    _one_apostrophe(out, narration)
    second = _exact_rows(out)
    assert second[0]["Description"] == narration and second[0]["Account"] == "Expenses:Food:Dining"
    save(second, "Expenses:Food:Dining")
    _one_apostrophe(out, narration)
    assert [r["Balance"] for r in _plain_rows(out)] == ["-500.00", "-550.00"]

    # 4. the rule learned from that row holds no apostrophe and matches the same row next time
    overrides = load_overrides(str(book), config_path=str(cfg))
    patterns = [p for o in overrides for p in o["patterns"]]
    assert patterns and all(not p.startswith("'") and "'" + narration not in p for p in patterns)
    import re as _re
    assert any(_re.search(p, narration, _re.IGNORECASE) for p in patterns)
    nxt = tmp_path / "next.csv"
    mapper.run(book, str(canon), str(nxt), config_path=str(cfg), bank_name="HDFC",
               gnucash_bank_account=fx.P_HDFC1)
    nrows = _exact_rows(nxt)
    assert nrows[0]["Description"] == narration
    assert nrows[0]["Account"] == "Expenses:Food:Dining"

    # 5. the bank-base file
    dst = tmp_path / "bank_base.csv"
    count, problems = gate.write_bank_base_csv(_exact_rows(out), dst, root=tmp_path)
    assert not problems and count == 2
    _one_apostrophe(dst, narration)
    assert [r["Description"] for r in _exact_rows(dst)][0] == narration


def test_an_edited_description_cell_is_not_guarded_twice_by_a_second_writer(tmp_path):
    """Writing text that already carries the apostrophe adds nothing."""
    p = tmp_path / "x.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = sc.DictWriter(f, fieldnames=["Description"])
        w.writeheader()
        w.writerow({"Description": "'=x"})
    assert p.read_text(encoding="utf-8").splitlines()[1] == "'=x"


def test_advance_tax_cell_helper_keeps_outside_text_as_text_and_app_formulas_as_formulas():
    """The Advance Tax workbook writes only its own labels today; its cell helper still guards text."""
    import write_advance_tax_workbook as wr
    wb = openpyxl.Workbook()
    sw = wr._SW(wb.active)
    for i, t in enumerate(TOKENS, start=1):
        sw.row = i
        sw.cell(1, t + " note")
    sw.row = 9
    c = sw.formula(1, "=SUM(A1:A2)")
    for i, t in enumerate(TOKENS, start=1):
        cell = wb.active.cell(row=i, column=1)
        assert cell.data_type == "s" and cell.value == t + " note"
    assert c.data_type == "f" and c.value == "=SUM(A1:A2)"


# --------------------------------------------------------------------------- #
# The way back: a description read from a GnuCash book that carries the guard
# --------------------------------------------------------------------------- #

BOOK_DESC = "+UPI/EXAMPLE TRADERS/ab 12 | 3"
GUARDED = "'" + BOOK_DESC
BOOK_CASES = [(GUARDED, BOOK_DESC), (BOOK_DESC, BOOK_DESC), ("'tis the season", "'tis the season"),
              ("", ""), ("plain shop", "plain shop")]


def _bank_book(tmp_path, desc, name="b.gnucash"):
    import gnc_book_fixture as fx
    txn = fx.txn_xml(desc, "2025-08-01", [(fx.HDFC1, -10000), ("dining", 10000)])
    txn = txn.replace("    <trn:description>", "    <trn:id type=\"guid\">g1</trn:id>\n    <trn:description>", 1)
    parts = txn.split("      <trn:split>\n")        # the ITR reader wants an id on every split
    txn = parts[0] + "".join(f"      <trn:split>\n        <split:id type=\"guid\">s{n}</split:id>\n{part}"
                             for n, part in enumerate(parts[1:], start=1))
    return fx.write_book(tmp_path / name, fx.standard_accounts(), [txn])


@pytest.mark.parametrize("stored, expected", BOOK_CASES)
def test_mapper_history_reads_the_description_without_the_guard(tmp_path, stored, expected):
    import gnc_book_fixture as fx
    from agents.skill_gnucash_xml_extractor import agent as ex
    book = _bank_book(tmp_path, stored)
    data = ex.parse_gnucash_file(book, fx.P_HDFC1)
    descs = [m["description"] for ms in data["mappings"].values() for m in ms]
    if expected == "":
        assert all(d in ("", None) for d in descs)
    else:
        assert descs == [expected]


@pytest.mark.parametrize("stored, expected", BOOK_CASES)
def test_reconciler_reads_the_description_without_the_guard(tmp_path, stored, expected):
    from agents.skill_gnucash_reconciler import agent as rec
    book = _bank_book(tmp_path, stored)
    data = rec.parse_gnucash_for_reconcile(book)
    assert {t["description"] for t in data["transactions"]} == {expected}


@pytest.mark.parametrize("stored, expected", BOOK_CASES)
def test_itr_book_reader_reads_the_description_without_the_guard(tmp_path, stored, expected):
    from agents.skill_itr_workbook.scripts import parse_gnucash as pg
    book = _bank_book(tmp_path, stored)
    assert [t.description for t in pg.parse_book(book).transactions] == [expected or None]  # empty stays as it is today (None)


@pytest.mark.parametrize("stored, expected", BOOK_CASES)
def test_intercompany_reader_reads_the_description_without_the_guard(tmp_path, stored, expected):
    import gnc_book_fixture as fx
    from agents.skill_gnucash_intercompany.scripts import reconcile_intercompany as ric
    book = ric.load_book(_bank_book(tmp_path, stored))
    moves = ric.extract_movements(book, {fx.HDFC1})
    assert [m.desc for m in moves] == [expected]


def test_mapper_prefix_match_gives_the_same_account_with_and_without_the_guard(tmp_path):
    import gnc_book_fixture as fx
    from agents.skill_gnucash_account_mapper import agent as mapper
    from agents.skill_gnucash_xml_extractor import agent as ex
    results = []
    for i, stored in enumerate((BOOK_DESC, GUARDED)):
        book = _bank_book(tmp_path, stored, name=f"m{i}.gnucash")
        pairs = [m for ms in ex.parse_gnucash_file(book, fx.P_HDFC1)["mappings"].values() for m in ms]
        match = mapper._historical_prefix_match(BOOK_DESC, pairs)
        assert match is not None
        results.append(match["account"])
    assert results[0] == results[1] and results[0].endswith("Dining")


# --------------------------------------------------------------------------- #
# a text that starts with "=" is never left for openpyxl to turn into a formula
# --------------------------------------------------------------------------- #

EQUALS_ONLY = ["==", "=====", "= ", "=-", "=()", "=%", "="]


@pytest.mark.parametrize("text", EQUALS_ONLY)
def test_put_stores_a_bare_equals_text_as_text(tmp_path, text):
    wb = openpyxl.Workbook()
    ws = wb.active
    sc.put(ws["A1"], text)
    sc.put(ws["A2"], sc.Formula("=A1"))
    p = tmp_path / "x.xlsx"
    wb.save(p)
    back = openpyxl.load_workbook(p).active
    assert back["A1"].value == text and back["A1"].data_type == "s"
    assert back["A2"].value == "=A1" and back["A2"].data_type == "f"


@pytest.mark.parametrize("text", EQUALS_ONLY)
def test_save_text_workbook_stores_a_bare_equals_text_as_text(tmp_path, text):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = text
    ws["B1"] = "plain"
    p = tmp_path / "x.xlsx"
    sc.save_text_workbook(wb, p)
    back = openpyxl.load_workbook(p).active
    assert back["A1"].value == text and back["A1"].data_type == "s"
    assert back["B1"].value == "plain"


def test_the_csv_guard_rules_are_not_changed_by_the_workbook_rule():
    assert sc.needs_guard("==") is False and sc.safe_cell("==") == "=="
    assert sc.plain_cell("'==") == "'=="

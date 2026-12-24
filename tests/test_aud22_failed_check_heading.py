"""AUD-22: a run whose own check failed must not show a green "Done".

One rule (`_generic._failed_check`) decides for the page heading AND the run history. These tests
use the skills' own functions on made-up input wherever practical; where a reply is only built deep
inside a long run, the wording is copied from the source and the guard test (c) keeps the copy
honest by scanning every string literal of src/agents."""
from __future__ import annotations

import ast
import re
import types
from pathlib import Path

import pytest

from tests.test_bnk14_temp_cleanup import env  # noqa: F401  (fixture)
from tests.test_ui54_run_history import _drive, _stub_run, _writes_output, hist  # noqa: F401
from ui import _runhistory
from ui.tabs import _generic as G

AGENTS = Path(__file__).resolve().parent.parent / "src" / "agents"


def _red(reply):
    assert G._done_heading(reply).startswith("### Needs your attention"), reply
    out = G._reply_outcome(reply)
    assert out is not None and out[0] in ("attention", "failed", "stopped"), reply
    state = {"completed": True, "started": True, "reply": reply}
    assert G._run_outcome(state, "")[0] != "ok", reply


def _green(reply):
    assert G._done_heading(reply) == "### Done", reply
    assert G._reply_outcome(reply) is None, reply


# ---------------------------------------------------------------- (a) the real replies ---

def _workbook(tmp_path, tds_detail):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Part I"
    ws.cell(4, 1, 1)
    ws.cell(4, 4, 1000.0)
    ws.cell(4, 5, 100.0)
    ws.cell(4, 6, 100.0)
    ws.cell(4, 13, 1000.0)
    ws.cell(4, 14, 100.0)
    ws.cell(4, 15, tds_detail)
    path = tmp_path / "w.xlsx"
    wb.save(path)
    return str(path)


def test_26as_verify_with_rows_that_do_not_add_up_is_not_done(tmp_path):
    from agents.skill_26as import agent
    reply = agent._verify(_workbook(tmp_path, 90.0))
    assert "RECONCILIATION ERRORS" in reply
    _red("Extraction complete.\n\n" + reply)


def test_26as_verify_clean_workbook_is_done(tmp_path):                      # NEGATIVE
    from agents.skill_26as import agent
    reply = agent._verify(_workbook(tmp_path, 100.0))
    assert reply.startswith("Verify: OK")
    _green("Extraction complete.\n\n" + reply)


def test_26as_verify_without_part_i_sheet_is_not_done(tmp_path):
    import openpyxl
    from agents.skill_26as import agent
    wb = openpyxl.Workbook()
    wb.active.title = "Other"
    path = tmp_path / "o.xlsx"
    wb.save(path)
    reply = agent._verify(str(path))
    assert reply.startswith("Verify: ERROR")
    _red("Extraction complete.\n\n" + reply)


def test_26as_verify_of_an_unreadable_file_is_not_done(tmp_path):
    from agents.skill_26as import agent
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a workbook")
    _red("Extraction complete.\n\n" + agent._verify(str(bad)))


def test_ais_unreadable_filed_return_is_not_done(tmp_path):
    from agents.skill_ais_reconcile import agent
    bad = tmp_path / "return.pdf"
    bad.write_bytes(b"not a return")
    lines = ["AIS reconciliation for the year: 12 rows."]
    got = agent._return_tieout(lines, str(bad), types.SimpleNamespace(key="e1", pan=""),
                               "2025-26", None, None, None, None)
    assert got is None and any("tie-out skipped" in ln for ln in lines)
    _red("\n".join(lines))


def test_krc_closing_balance_that_did_not_reconcile_is_not_done(monkeypatch, tmp_path):
    from agents.skill_krc import agent
    fake = types.SimpleNamespace(returncode=2, stdout="Closing 10.00 vs 12.00", stderr="")
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: fake)
    reply = agent.run(str(tmp_path / "a.pdf"), "", str(tmp_path / "o.xlsx"))
    assert reply.startswith("WARNING (closing balance did not reconcile)")
    _red(reply)


def test_krc_clean_run_is_done(monkeypatch, tmp_path):                      # NEGATIVE
    from agents.skill_krc import agent
    fake = types.SimpleNamespace(returncode=0, stdout="Wrote 12 rows. Closing balance matches.", stderr="")
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: fake)
    _green(agent.run(str(tmp_path / "a.pdf"), "", str(tmp_path / "o.xlsx")))


def test_balance_summary_with_mismatches_is_not_done_and_a_clean_one_is():
    from agents import balance_utils as bu
    rows = [{"Balance": 100.0}]
    bad = bu.format_balance_summary(
        {"ok": False, "mismatches": 3, "details": ["row 2: x"]}, bu.verify_closing_balance(rows, 250.0))
    assert "3 mismatch(es)" in bad and "CLOSING BALANCE MISMATCH" in bad
    _red("Wrote 40 rows.\n" + bad)
    only_running = bu.format_balance_summary({"ok": False, "mismatches": 3, "details": []})
    _red("Wrote 40 rows.\n" + only_running)
    good = bu.format_balance_summary(
        {"ok": True, "opening_balance": 1.0, "closing_balance": 100.0}, bu.verify_closing_balance(rows, 100.0))
    _green("Wrote 40 rows.\n" + good)                                       # NEGATIVE


def test_one_failed_file_among_two_is_not_done():
    # wording of the ICICI batch loop and the BoB batch ("**name:** ERROR - ..." / "ISSUES")
    _red("**a.xls:** OK - 12 rows (balance: 1.00 -> 5.00)\n**b.xls:** ERROR - could not read the file")
    _red("**a.xls:** OK - 12 rows\n**b.xls:** ISSUES - 5 rows (balance: 1.00 -> 5.00)\n  - closing balance off")
    _red("**a.pdf:** Wrote 5 rows\n**b.pdf:** ERROR: bad password\nBatch complete -- processed 2 PDF(s)")


@pytest.mark.parametrize("reply", [
    # 1. 26AS extractor, Parts I, II, VI
    "Reconciliation: 3/4 deductors OK -- 1 MISMATCH(es) below:\n  ! Sr 2 ...",
    # 2. ITR workbook
    "Verify: VALIDATION ERRORS:\n  x",
    "Mapping: VALIDATION ERROR: tag missing",
    "STATUS: BLOCKED-FOR-REVIEW",
    "HELD: 2 account(s) are on HOLD and feed NO schedule -- the workbook is NOT filing-ready until each gets a tag",
    "Form16: PARSE ERROR: cannot read",
    "Form16: internal consistency FAILURES (flagged, not corrected):\n  MISMATCH gross: 1 vs 2",
    "26AS: workbook unreadable (x) -- book-date buckets only, tie-out skipped.",
    "26AS tie-out CONFLICT -- Salary: book=1.00 26AS=2.00 diff=1.00 (see TaxesPaid sheet).",
    "This workbook MUST be reviewed before filing.",
    # 3. AIS
    "26AS: aggregate TDS DIFFERS (1.00 vs 2.00)",
    "Books: GnuCash book unreadable (x) -- tie-out skipped.",
    # 6. MF CAS and partner reconciliation
    "WARNING: three-way reconciliation variance in 2 category(ies) -- see Reconciliation/Exceptions sheets.",
    "BANK MATCH -- 2 payout(s) could not be matched to a bank credit already posted in the book (H35-05):",
    "  WARNING: reconciliation variance in 1 category(ies) -- see the Exceptions sheet",
    "STATEMENT DISAGREES -- 2 issue(s) with the LLP Statement of Account (L5):",
    # 7. intercompany matrix
    "ERROR: no pair could be compared -- this is NOT a clean run.",
    "  UNREADABLE PAIR  a vs b",
    "  OUT OF BALANCE  a vs b: 12.00",
    # 8. bank skills / pipeline
    "TRANSACTION COUNT MISMATCH: statement 40, CSV 39",
    "Closing balance: MISMATCH -- CLOSING BALANCE MISMATCH: CSV shows 1.00",
    "## x -> GnuCash pipeline: IMPORT BLOCKED (closing-balance gate)",
    "OPENING BALANCE MISMATCH: CSV shows 1.00, book shows 2.00",
    # card skills
    "STATEMENT PERIOD NOT FOUND - NOT INCLUDED (nothing booked from them; the run is NOT complete):",
    "REFUSED CSV exports (nothing booked from them):",
    "PAYMENTS THAT DID NOT SETTLE A STATEMENT IN THIS RUN:",
    "EMI INTEREST NOT BOOKED - 2 rows.",
])
def test_every_listed_wording_is_caught(reply):
    _red("Wrote the output.\n" + reply)


def test_first_line_error_or_stop_with_an_output_file_is_not_done():
    _red("ERROR: could not read the book. Nothing was booked.")
    _red("Stopped. The year-end folder is missing.")
    _red("Error processing a.pdf: x")


# --------------------------------------------------------------- the quiet side (NEGATIVE) ---

@pytest.mark.parametrize("line", [
    "Error rate: 0", "0 errors", "0 failed", "0 failures", "errors: 0", "Out of balance: 0",
    "Running balance check: 0 mismatch(es) in 40 rows", "0 mismatch(es)", "0 differences", "0 conflict(s)",
    "NOTE: 2 category(ies) could not be reconciled -- see Exceptions for the explicit reason",
    "WARNING: some dates look odd",
    "Form16: no form16_pdf supplied -- skipped.",
    "Verify: OK -- all identity checks passed.",
    "Three-way reconciliation: all categories agree.",
    "All reconciliation categories agree; no exceptions raised.",
    "26AS: aggregate TDS matches (1.00)",
    "Form16: internal consistency OK (3 check(s)).",
    "Reconciliation: 5/5 deductors OK -- all sub-totals match.",
    "Closing balance: VERIFIED (100.00)", "Running balance: OK (1.00 -> 5.00)",
    "failsafe mode off; unfailing", "Stopped cheque charges: 2",
])
def test_quiet_lines_stay_quiet(line):
    assert not G._failed_check(line), line
    _green("Wrote 12 rows.\n" + line)


def test_a_plain_warning_keeps_the_amber_box_but_not_the_attention_heading():
    reply = "Wrote 12 rows.\nWARNING: two dates were guessed from the file name."
    _green(reply)
    assert "rag-warn" in G._colorize_status(reply) or "WARNING" in G._colorize_status(reply)


def test_a_later_line_starting_with_error_still_follows_the_first_line_rule():   # NEGATIVE
    assert G._reply_outcome("Done.\nERROR: only the first line counts") is None


def test_lowercase_words_do_not_trip_the_capital_rule():                         # NEGATIVE
    for ln in ("no errors found", "the mismatch column is empty", "differs from last year",
               "issues are listed in the sheet", "refused nothing", "conflicts: 0"):
        assert not G._failed_check(ln), ln


# ------------------------------------------------ (b) a clean reply for every skill in the registry ---

CLEAN = {
    "skill_26as": "Reconciliation: 5/5 deductors OK -- all sub-totals match.\n\nVerify: OK -- all 5 deductors reconcile.",
    "skill_26as_journal": "Built 12 journal(s) for 5 deductor(s). Nothing needs review.",
    "skill_ais_reconcile": "26AS: aggregate TDS matches (1.00)\nBooks: aggregate TDS matches (1.00)",
    "skill_bank_skills": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)\nClosing balance: VERIFIED (5.00)",
    "skill_bob": "**a.pdf:** Wrote 5 rows\nBatch complete -- processed 1 PDF(s), produced 1 CSV(s)",
    "skill_cc_sort": "Sorted 4 statement(s) into 2 folder(s).",
    "skill_cc_spend_booking": "Booked 30 spend(s) in 4 statement(s). Nothing was refused.",
    "skill_cc_transactions": "Listed 120 transaction(s) from 4 statement(s).",
    "skill_csv_analyzer": "The file has 40 rows and 5 columns.",
    "skill_gnucash_account_mapper": "Mapped 40 of 40 accounts.",
    "skill_gnucash_coverage": "Coverage: 40 of 40 accounts have a mapping.",
    "skill_gnucash_intercompany": "Pair compared: 12 entries agree, 0 differences.",
    "skill_gnucash_intercompany_matrix": "Matrix built for 3 pair(s). Out of balance: 0",
    "skill_gnucash_mapping_generator": "Generated a mapping for 40 accounts.",
    "skill_gnucash_pipeline": "## OK -> GnuCash pipeline: 40 row(s) ready to import.\nClosing balance: VERIFIED (5.00)",
    "skill_gnucash_reconciler": "All 12 entries reconcile.",
    "skill_gnucash_xml_extractor": "Extracted 40 accounts and 120 transactions.",
    "skill_hdfc": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)",
    "skill_hsbc": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)",
    "skill_icici": "**a.xls:** OK - 12 rows (balance: 1.00 -> 5.00)",
    "skill_itr_workbook": "Verify: OK -- all identity checks passed.\nForm16: internal consistency OK (3 check(s)).\n"
                          "Form16: no form16_pdf supplied -- skipped.",
    "skill_kotak": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)",
    "skill_krc": "Wrote 12 rows. Closing balance matches.",
    "skill_krc_gnucash": "Booked 12 row(s) into the book.",
    "skill_krc_recon": "All 12 bills match the ledger.",
    "skill_mf_cas": "Three-way reconciliation: all categories agree.\nNOTE: 2 category(ies) could not be reconciled -- see Exceptions for the explicit reason",
    "skill_msg_parser": "Read 3 message(s).",
    "skill_parser_generator": "Parser written and 12 of 12 sample rows matched.",
    "skill_partner_comp_recon": "All reconciliation categories agree; no exceptions raised.",
    "skill_sbm": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)",
    "skill_scaffold": "Skill folder created.",
    "skill_summarize": "The document describes three things.",
    "skill_translate": "Translated 12 line(s).",
    "skill_year_end_close": "Closing entries prepared. Out of balance: 0",
}


def test_the_clean_reply_table_covers_every_skill_in_the_registry():           # guard
    dirs = {p.parent.name for p in AGENTS.glob("skill_*/skill.yaml")}
    assert dirs == set(CLEAN), (sorted(dirs - set(CLEAN)), sorted(set(CLEAN) - dirs))


@pytest.mark.parametrize("skill", sorted(CLEAN))
def test_a_clean_reply_of_every_skill_shows_done_and_ok(skill):                  # NEGATIVE
    _green(CLEAN[skill])
    assert G._run_outcome({"completed": True, "started": True, "reply": CLEAN[skill]}, "")[0] == "ok"


# ------------------------------------------- (c) a new wording nobody taught the rule turns this red ---

_VOCAB = re.compile(
    r"\b(?:ERRORS?|MISMATCH\w*|DIFFERS|FAIL\w*|BLOCKED\w*|UNREADABLE|REFUSED|REJECTED|CANNOT[ -]\w+|FATAL|"
    r"CONFLICT\w*|DISAGREES|UNMATCHED|UNVALIDATED|INVALID|NEEDS REVIEW|MANUAL REVIEW|"
    r"NOT (?:READ|FOUND|BOOKED|SETTLE)|OUT OF BALANCE|BREAK|FLAGGED|TIMEOUT)\b")

# (file under src/agents, text on the line, why it is not a failed check of a reply)
_QUIET = [
    ("bank_common/statements.py", "BALANCE BREAK (continued by your choice)", "the user chose to continue; a note, not a failure"),
    ("skill_26as/scripts/extract_26as_to_xlsx.py", "FATAL:", "script stderr; a non-zero exit becomes an ERROR first line"),
    ("skill_26as_journal/agent.py", "NEEDS REVIEW deductors", "instruction text for the model, not a reply"),
    ("skill_26as_journal/scripts/build_tds_journals.py", "BLOCKED ACCOUNT", "status label of an account row in the sheet"),
    ("skill_26as_journal/tools.py", "BLOCKED ACCOUNT", "status label of an account row in a tool result"),
    ("skill_26as_journal/tools.py", "REJECTED:", "tool result handed to the model, not the reply"),
    ("skill_cc_spend_booking/journal.py", "NEEDS REVIEW", "label written into a journal cell"),
    ("skill_cc_spend_booking/journal.py", "UNVALIDATED:", "caveat note about wording, the run itself is fine"),
    ("skill_cc_spend_booking/matcher.py", "SETTLES A STATEMENT NOT READ", "row label in the payments sheet"),
    ("skill_cc_transactions/scripts/create_cc_transaction_list.py", "UNVALIDATED:", "caveat note about wording"),
    ("skill_gnucash_account_mapper/agent.py", "DIRECTION CHECK FLAGGED", "per-row review label in the mapping sheet"),
    ("skill_gnucash_account_mapper/agent.py", "MANUAL REVIEW REQUIRED", "per-row review label in the mapping sheet"),
    ("skill_itr_workbook/scripts/configs.py", "NOT FOUND in the parsed tree", "raised as an exception: the run ends as ERROR"),
    ("skill_itr_workbook/scripts/write_workbook.py", "EXPECTED BUT NOT FOUND IN SOURCE", "cell text in the workbook"),
    ("skill_mf_cas/cg_writer.py", "CANNOT RECONCILE", "status cell; the reply carries the variance line"),
    ("skill_parser_generator/__main__.py", "NOT FOUND", "command line message"),
    ("skill_parser_generator/tools.py", "NOT FOUND", "tool result handed to the model"),
    ("skill_parser_generator/tools.py", "TIMEOUT after", "tool result handed to the model"),
    ("skill_partner_comp_recon/agent.py", "CANNOT RECONCILE", "status cell value; the reply carries the variance line"),
    ("skill_partner_comp_recon/engine.py", "CANNOT RECONCILE", "status value in the data model"),
    ("skill_partner_comp_recon/gnucash_tieout.py", "CANNOT CHECK", "status cell value"),
    ("skill_partner_comp_recon/writer.py", "CANNOT CHECK", "status cell value"),
    ("skill_partner_comp_recon/writer.py", "CANNOT RECONCILE", "status cell value"),
]


def _literals(tree):
    skip = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
            skip.add(id(n.body[0].value))                      # docstrings
        if isinstance(n, ast.JoinedStr):
            skip.update(id(v) for v in n.values)               # parts are read through the whole f-string
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip:
            yield n.lineno, n.value
        elif isinstance(n, ast.JoinedStr):
            yield n.lineno, "".join(v.value if isinstance(v, ast.Constant) else "3" for v in n.values)


def test_every_failure_wording_in_src_agents_is_caught_or_listed_with_a_reason():
    unknown = []
    for py in sorted(AGENTS.rglob("*.py")):
        rel = py.relative_to(AGENTS).as_posix()
        for lineno, text in _literals(ast.parse(py.read_text(encoding="utf-8"))):
            if len(text) > 400:
                continue
            for ln in text.splitlines():
                if not _VOCAB.search(ln) or re.match(r"\s*[#*>\- ]*(ERROR|Error)\b", ln):
                    continue                                   # a line starting ERROR is the first-line rule
                if G._failed_check(ln):
                    continue
                if any(rel == f and sub in ln for f, sub, _why in _QUIET):
                    continue
                unknown.append(f"{rel}:{lineno}: {ln.strip()[:100]}")
    assert not unknown, "wording the heading rule does not know:\n" + "\n".join(unknown)


def test_the_quiet_list_has_no_stale_entries():                                  # NEGATIVE
    seen = set()
    for py in sorted(AGENTS.rglob("*.py")):
        rel = py.relative_to(AGENTS).as_posix()
        for _n, text in _literals(ast.parse(py.read_text(encoding="utf-8"))):
            for f, sub, _why in _QUIET:
                if f == rel and sub in text:
                    seen.add((f, sub))
    assert {(f, s) for f, s, _ in _QUIET} == seen
    assert all(why.strip() for _f, _s, why in _QUIET)


# ----------------------------------------------- (d) one run through the page handler ---

def test_a_run_ending_in_a_failed_check_is_not_green_and_is_recorded_attention(env, hist, monkeypatch):
    reply = "Wrote 40 rows.\nExtraction complete.\n\nVerify: RECONCILIATION ERRORS:\nDeductor Sr.No 1: Amt 1.0 vs 2.00"
    _stub_run(monkeypatch, _writes_output(reply))
    got = _drive(env)
    final = [t for t in got if "Wrote 40 rows." in str(t)]
    assert final, "the reply never reached the page"
    assert any("Needs your attention" in str(t) and 'class="rag-warn"' in str(t) for t in final)
    assert not any('class="rag-ok">' in str(t) and "Done" in str(t) for t in final)
    (r,) = _runhistory.tail(5)
    assert r["result"] == "attention" and "ERRORS" in r["why"]


def test_a_clean_run_through_the_page_is_still_done_and_ok(env, hist, monkeypatch):    # NEGATIVE
    _stub_run(monkeypatch, _writes_output("Wrote 40 rows.\nVerify: OK -- all 5 deductors reconcile."))
    got = _drive(env)
    assert any("rag-ok" in str(t) and "Done" in str(t) for t in got)
    assert not any("Needs your attention" in str(t) for t in got)
    assert [r["result"] for r in _runhistory.tail(5)] == ["ok"]

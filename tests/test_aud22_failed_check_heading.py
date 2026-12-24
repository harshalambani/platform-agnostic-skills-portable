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


def test_a_later_line_starting_with_error_is_a_failed_check():
    for ln in ("ERROR: a later error line", "Error: x", "Error processing a.pdf: x", "ERROR - bank: x"):
        _red("Wrote 12 rows.\n" + ln)
    assert G._reply_outcome("Done.\nERROR: a later error line") == ("attention", "ERROR: a later error line")


def test_lowercase_words_do_not_trip_the_capital_rule():                         # NEGATIVE
    for ln in ("no errors found", "the mismatch column is empty", "differs from last year",
               "issues are listed in the sheet", "refused nothing", "conflicts: 0"):
        assert not G._failed_check(ln), ln


# ------------------------------------------- AUD-22 round 2: true zeros, counts, the skills' own verdicts ---

@pytest.mark.parametrize("line", [
    "OUT OF BALANCE: 0.50", "Out of balance: 0.50", "mismatch: 0.01", "MISMATCH = 0,50",
    "0 rows 3 mismatches", "balance 5,000.0 failed the check", "0 checked, FAIL: 3",
    "3 of 3 failed", "10 of 30 failed", "1,250 mismatches",
    "\U0001f534 Step 6 result - final balance check: Could not verify closing balance",
    "\u274c Step 3 result -- the mapped CSV was refused",
    "Unresolved reconciliation errors: 4",
    "Out of balance: 2   |   With exceptions: 0",
    "Row count mismatch: 10 original -> 9",
    "Withdrawal sum mismatch: original=5, transformed=4",
    "unreconciled 12.50 -- opening-balance adjustment or investigate",
])
def test_true_counts_and_markers_are_red(line):
    assert G._failed_check(line), line
    _red("Wrote 12 rows.\n" + line)


@pytest.mark.parametrize("line", [
    "Out of balance: 0", "Out of balance: 0.00", "0 failed, 3 passed", "0 of 3 failed", "failed: 0 (of 12)",
    "Unresolved reconciliation errors: 0", "Rows auto-corrected for OCR errors: 3",
    "s.194T reconciliation (26AS vs Partner Comp journal): MATCH -- x",
    "NOT CHECKED (return not supplied)", "NOT CHECKED YET (needs the book)",
    "NOT corroborated by Form 16", "NOT determinable", "NOT counted",
    "NOTE: 2 category(ies) could not be reconciled -- see Exceptions for the explicit reason",
    "\U0001f7e1 Closing-balance gate -- unverified",
    "BALANCE BREAK (continued by your choice): 3",
    "Closing balance VERIFIED (independent): 100.00",
    "unreconciled 0.00",
])
def test_true_zeros_and_other_notes_stay_quiet(line):                              # NEGATIVE
    assert not G._failed_check(line), line
    _green("Wrote 12 rows.\n" + line)


def _src(rel):
    return (AGENTS / rel).read_text(encoding="utf-8")


# (the skill's own wording, file under src/agents, a fixed part that must still stand in that file)
_OWN_VERDICTS = [
    ("Sort completed with 3 issue(s):\n\n- one\n- two\n- three", "skill_cc_sort/agent.py", "Sort completed with {len(issues)} issue(s):"),
    ("Credit card transactions completed with 2 issue(s):", "skill_cc_transactions/scripts/create_cc_transaction_list.py", "completed with"),
    ("Gap report (statements that did not tie out):", "skill_cc_transactions/scripts/create_cc_transaction_list.py", "Gap report (statements that did not tie out):"),
    ("1 statement(s) could not be read", "skill_cc_transactions/scripts/create_cc_transaction_list.py", "could not be read"),
    ("Credit card spend booking NOT complete: 2 open item(s) above.", "skill_cc_spend_booking/report.py", "NOT complete:"),
    ("NOT TIED - IMPORTED, CHECK BEFORE IMPORT", "skill_cc_spend_booking/report.py", "NOT TIED - IMPORTED, CHECK BEFORE IMPORT"),
    ("Closing balance DOES NOT TIE to the statement", "skill_cc_spend_booking/report.py", "DOES NOT TIE"),
    ("- NOT CHECKED - the already-posted check did not run: x", "skill_26as_journal/tools.py", "NOT CHECKED - the already-posted check did not run:"),
    ("- NOT CHECKED - income-account balance pre-flight did not run: x", "skill_26as_journal/tools.py", "NOT CHECKED - income-account balance pre-flight did not run:"),
    ("- *** NOT POSTED to a placeholder/hidden account (that leg is on Suspense)", "skill_26as_journal/tools.py", "*** NOT POSTED to a placeholder/hidden account"),
    ("- Accounts to create in GnuCash: NOT CHECKED, book unreadable", "skill_26as_journal/tools.py", "Accounts to create in GnuCash: NOT CHECKED"),
    ("- *** s.194T reconciliation (26AS vs Partner Comp journal): VARIANCE -- x", "skill_26as_journal/tools.py", "s.194T reconciliation (26AS vs Partner"),
    ("NOT CHECKED against the book. Duplicate check skipped", "skill_gnucash_pipeline/agent.py", "NOT CHECKED against the book."),
    ("Foreign dividend journal: NOT written -- x", "skill_itr_workbook/scripts/foreign_dividend_journal.py", "NOT written"),
    ("2 certificate(s) could not be parsed and are EXCLUDED from the aggregate totals above", "skill_itr_workbook/agent.py", "are EXCLUDED from the aggregate totals above"),
    ("Settings were NOT run with this entity's settings.", "skill_partner_comp_recon/agent.py", "NOT run with this entity's settings."),
    ("Closing balance does NOT match the statement", "skill_krc/scripts/parse_krc_ledger.py", "does NOT match"),
]


@pytest.mark.parametrize("text,rel,fragment", _OWN_VERDICTS)
def test_the_skills_own_verdict_is_red_and_still_stands_in_its_source(text, rel, fragment):
    assert fragment in _src(rel), f"{rel} no longer says {fragment!r}"
    _red("Wrote the output.\n" + text)


def test_krc_recon_and_krc_gnucash_with_warnings_are_not_done(monkeypatch, tmp_path):
    from agents.skill_krc_gnucash import agent as kg
    from agents.skill_krc_recon import agent as kr
    fake = types.SimpleNamespace(returncode=2, stdout="3 unmatched bills", stderr="")
    monkeypatch.setattr(kr.subprocess, "run", lambda *a, **k: fake)
    _red(kr.run(str(tmp_path), str(tmp_path / "l.xlsx"), "", str(tmp_path / "o.xlsx")))
    monkeypatch.setattr(kg.subprocess, "run", lambda *a, **k: fake)
    reply = kg.run(str(tmp_path / "b.xlsx"), str(tmp_path / "x.gnucash"), str(tmp_path / "out"))
    _red(str(getattr(reply, "text", reply)))


def test_the_26as_journal_reco_line_is_red_except_for_a_match(monkeypatch):
    from agents.skill_26as_journal import tools
    line = lambda status: f"- s.194T reconciliation (26AS vs Partner Comp journal): {status} -- x"  # noqa: E731
    _red("Journals built\n" + line("VARIANCE"))
    _green("Journals built\n" + line("MATCH"))
    assert "s.194T reconciliation (26AS vs Partner" in _src("skill_26as_journal/tools.py")
    assert hasattr(tools, "_reco_line")


def test_the_heading_shows_the_skills_own_count_or_the_number_of_lines():
    assert "3 item(s)" in G._done_heading("Sort completed with 3 issue(s):")
    assert "4 item(s)" in G._done_heading("Credit card spend booking NOT complete: 4 open item(s) above.")
    assert "2 item(s)" in G._done_heading("RED FLAG: a\nERROR - b: x")
    assert "1 item(s)" in G._done_heading("RED FLAG: a\n- RED FLAG: a")
    assert G._done_heading("Sort completed successfully.") == "### Done"
    assert G._done_heading("Sort completed with 0 issue(s):") == "### Done"            # NEGATIVE


# ------------------------------------------------ (b) a clean reply for every skill in the registry ---

CLEAN = {
    "skill_26as": "Reconciliation: 5/5 deductors OK -- all sub-totals match.\n\nVerify: OK -- all 5 deductors reconcile.",
    "skill_26as_journal": "Built 12 journal(s) for 5 deductor(s). Nothing needs review.",
    "skill_ais_reconcile": "26AS: aggregate TDS matches (1.00)\nBooks: aggregate TDS matches (1.00)",
    "skill_bank_skills": "Wrote 40 rows. Running balance: OK (1.00 -> 5.00)\nClosing balance: VERIFIED (5.00)",
    "skill_bob": "**a.pdf:** Wrote 5 rows\nBatch complete -- processed 1 PDF(s), produced 1 CSV(s)",
    "skill_cc_sort": "Sort completed successfully.",
    "skill_cc_spend_booking": "Credit card spend booking completed successfully.",
    "skill_cc_transactions": "Credit card transactions completed successfully.",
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
    "skill_krc": "Simplification complete.",
    "skill_krc_gnucash": "GnuCash CSVs generated.",
    "skill_krc_recon": "Reconciliation complete.",
    "skill_mf_cas": "Three-way reconciliation: all categories agree.",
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


# skill dir -> (file, fixed part of its clean sentence). Skills left out write their reply with the AI
# model or build it from many parts, so they have no fixed sentence (their entry above is a stand-in).
_CLEAN_SOURCE = {
    "skill_cc_sort": ("skill_cc_sort/agent.py", "Sort completed successfully."),
    "skill_cc_spend_booking": ("skill_cc_spend_booking/report.py", "Credit card spend booking completed successfully."),
    "skill_cc_transactions": ("skill_cc_transactions/scripts/create_cc_transaction_list.py", "Credit card transactions completed successfully."),
    "skill_krc": ("skill_krc/agent.py", "Simplification complete."),
    "skill_krc_gnucash": ("skill_krc_gnucash/agent.py", "GnuCash CSVs generated."),
    "skill_krc_recon": ("skill_krc_recon/agent.py", "Reconciliation complete."),
    "skill_mf_cas": ("skill_mf_cas/agent.py", "Three-way reconciliation: all categories agree."),
    "skill_partner_comp_recon": ("skill_partner_comp_recon/agent.py", "All reconciliation categories agree; no exceptions raised."),
    "skill_itr_workbook": ("skill_itr_workbook/agent.py", "Verify: OK -- all identity checks passed."),
    "skill_26as": ("skill_26as/agent.py", "Verify: OK"),
}
_CLEAN_MODEL_WRITTEN = {
    "skill_csv_analyzer", "skill_summarize", "skill_translate", "skill_parser_generator", "skill_scaffold",
    "skill_msg_parser", "skill_gnucash_account_mapper", "skill_gnucash_mapping_generator",
}


@pytest.mark.parametrize("skill", sorted(_CLEAN_SOURCE))
def test_the_fixed_clean_sentence_still_stands_in_the_skills_source(skill):
    rel, fragment = _CLEAN_SOURCE[skill]
    assert fragment in _src(rel)
    assert fragment.split(" -- ")[0].split(" \u2014")[0] in CLEAN[skill]


def test_model_written_skills_are_only_those_named():
    assert _CLEAN_MODEL_WRITTEN <= set(CLEAN) and not (_CLEAN_MODEL_WRITTEN & set(_CLEAN_SOURCE))


@pytest.mark.parametrize("skill", sorted(CLEAN))
def test_a_clean_reply_of_every_skill_shows_done_and_ok(skill):                  # NEGATIVE
    _green(CLEAN[skill])
    assert G._run_outcome({"completed": True, "started": True, "reply": CLEAN[skill]}, "")[0] == "ok"


# ------------------------------------------- (c) a new wording nobody taught the rule turns this red ---

_VOCAB = re.compile(
    r"\b(?:ERRORS?|MISMATCH\w*|DIFFERS|FAIL\w*|BLOCKED\w*|UNREADABLE|REFUSED|REJECTED|CANNOT[ -]\w+|FATAL|"
    r"CONFLICT\w*|DISAGREES|UNMATCHED|UNVALIDATED|INVALID|NEEDS REVIEW|MANUAL REVIEW|"
    r"NOT (?:READ|FOUND|BOOKED|SETTLE|TIED|CHECKED|POSTED|SETTLED|clean|complete|written|run|released)|"
    r"DOES NOT TIE|does NOT match|VARIANCE|EXCLUDED|OUT OF BALANCE|BREAK|FLAGGED|TIMEOUT)\b|"
    r"[\u274c\U0001f534]|completed with|did not tie|could not be read|could not be checked")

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
    ("skill_26as_journal/scripts/build_tds_journals.py", "VARIANCE", "status value in the data model / sheet cell"),
    ("skill_26as_journal/tools.py", "VARIANCE", "status word in a docstring or message; the printed reco line is caught by its own phrase"),
    ("skill_mf_cas/cg_writer.py", "VARIANCE", "status cell value; the reply carries the variance line"),
    ("skill_partner_comp_recon/agent.py", "VARIANCE", "status cell value; the reply carries the variance line"),
    ("skill_partner_comp_recon/writer.py", "VARIANCE", "status cell value"),
    ("skill_partner_comp_recon/engine.py", "NOT CHECKED", "the return was not supplied or the check comes later: a note, not a failed check"),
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
                if not _VOCAB.search(ln):
                    continue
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

"""
tests/skill_itr_workbook/test_itr31_book_tree_workbook.py -- ITR-31.

The ITR Workbook reads its account tree from the entity's GnuCash book (up to 31 March of the picked
Year) instead of the balance-sheet HTML export. Covers: the export input is gone, the book checks that
replaced the export checks (year coverage, Imbalance / Orphan accounts, late last entry, year totals),
the registry lookup, and GnuCash's own year-end closing mark. Synthetic data only (made-up books).
"""
from __future__ import annotations

import hashlib
import inspect
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
AGENT_DIR = ROOT / "src" / "agents" / "skill_itr_workbook"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ENTITIES_EXAMPLE = ROOT / "bundling" / "canonical" / "itr" / "entities.example.yaml"
SCRIPS_EXAMPLE = ROOT / "bundling" / "canonical" / "itr" / "scrips.example.yaml"

import agent  # noqa: E402
import book_tree  # noqa: E402
import configs  # noqa: E402
import fixture_gen  # noqa: E402
import parse_gnucash as pg  # noqa: E402
import verify as book_verify  # noqa: E402

FY = "2024-25"
FY_END = date(2025, 3, 31)


def _book(tmp_path, xml, name="book.gnucash"):
    return fixture_gen.write_book(tmp_path / name, xml)


def _summary(path, fy=FY):
    return agent._verify_summary(str(path), fy, "picked on the screen", None, None, None,
                                 str(path) + ".xlsx", "no-such-config.yaml", None)


def _leaf_totals(tree, section_prefix="RetainedEarnings"):
    return {n.path: round(n.total, 2) for n in tree.all_nodes()
            if not n.children and n.section.startswith(section_prefix)}


# --- the export input is gone ----------------------------------------------------------------

def test_skill_yaml_has_no_balance_sheet_input_and_year_is_required():
    data = yaml.safe_load((AGENT_DIR / "skill.yaml").read_text(encoding="utf-8"))
    names = [i["name"] for i in data["inputs"]]
    assert "bs_html" not in names
    assert not any(".html" in str(i.get("file_types", "")) for i in data["inputs"])
    assert next(i for i in data["inputs"] if i["name"] == "ay")["required"] is True
    assert "eguile" not in yaml.safe_dump(data["help"]).lower()
    assert "balance sheet export" not in yaml.safe_dump(data["help"]).lower()


def test_run_has_no_bs_html_parameter():
    params = list(inspect.signature(agent.run).parameters)
    assert "bs_html" not in params
    assert params[0] == "output_path"


# --- the book is the source -------------------------------------------------------------------

def test_result_names_the_book_and_the_date_it_read(tmp_path):
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    out = tmp_path / "o.xlsx"
    summary = agent.run(str(out), book_file=str(book), ay=FY, config_path="no-such-config.yaml")
    assert "Book: syn_ind.gnucash" in summary
    assert "read up to 31 Mar 2025 for FY 2024-25" in summary
    assert "entries dated in the year" in summary
    assert out.exists()


def test_the_book_is_never_written(tmp_path):
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    before = hashlib.sha1(book.read_bytes()).hexdigest()
    agent.run(str(tmp_path / "o.xlsx"), book_file=str(book), ay=FY, config_path="no-such-config.yaml")
    assert hashlib.sha1(book.read_bytes()).hexdigest() == before


def test_no_entries_in_the_year_fails_loud_with_a_stub(tmp_path):
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")   # last entry 31 Mar 2025
    out = tmp_path / "o.xlsx"
    summary = agent.run(str(out), book_file=str(book), ay="2025-26", config_path="no-such-config.yaml")
    assert summary.startswith("ERROR:")
    assert "syn_ind.gnucash has no entries dated in FY 2025-26" in summary
    assert "1 Apr 2025 to 31 Mar 2026" in summary
    assert "Workbook: full schedule model built" not in summary
    import openpyxl
    assert openpyxl.load_workbook(str(out)).sheetnames == ["Reconciliation"]


def test_a_year_with_entries_builds(tmp_path):                                  # the negative of the above
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    summary = agent.run(str(tmp_path / "o.xlsx"), book_file=str(book), ay=FY, config_path="no-such-config.yaml",
                        mapping_file=str(FIXTURES / "syn_ind.mapping.yaml"))
    assert "has no entries dated" not in summary
    assert "Workbook: full schedule model built" in summary


@pytest.mark.parametrize("ay", [None, "", "2024", "2024-26", "24-25"])
def test_blank_or_bad_year_fails_loud(tmp_path, ay):
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    summary = agent.run(str(tmp_path / "o.xlsx"), book_file=str(book), ay=ay, config_path="no-such-config.yaml")
    assert "ERROR:" in summary.splitlines()[0] or summary.startswith("ERROR:")
    assert "Nothing was built" in summary
    assert "Workbook: full schedule model built" not in summary


def test_no_book_anywhere_fails_loud_and_says_where_to_register(tmp_path):
    out = tmp_path / "o.xlsx"
    summary = agent.run(str(out), ay=FY, entities_path=str(ENTITIES_EXAMPLE), entity_key="SYN-IND",
                        config_path="no-such-config.yaml")
    assert summary.startswith("ERROR:")
    assert "no GnuCash book is registered" in summary and "FY 2024-25" in summary
    assert "Entities screen" in summary
    assert not (tmp_path / "o.xlsx.xlsx").exists()


def test_unreadable_book_fails_loud(tmp_path):
    bad = tmp_path / "bad.gnucash"
    bad.write_bytes(b"this is not a gnucash book")
    summary = agent.run(str(tmp_path / "o.xlsx"), book_file=str(bad), ay=FY, config_path="no-such-config.yaml")
    assert summary.startswith("ERROR: the GnuCash book bad.gnucash could not be read")


# --- the checks that replaced the export's ----------------------------------------------------

def _book_with_imbalance(tmp_path):
    xml = fixture_gen.build_syn_ind_gnucash()
    # a posting into an account named Imbalance-INR, balanced by a Cash posting
    acct = fixture_gen._gnc_account("f" * 32, "Imbalance-INR", "ASSET", _root_guid(xml))
    txn = fixture_gen._gnc_txn("e" * 32, "2024-12-01", "Orphan posting", [
        fixture_gen._gnc_split("d" * 32, 777.0, 777.0, "f" * 32),
        fixture_gen._gnc_split("c" * 32, -777.0, -777.0, _guid_of(xml, "Cash")),
    ])
    return _book(tmp_path, xml.replace("</gnc:book>", acct + txn + "</gnc:book>"), "imb.gnucash")


def _root_guid(xml):
    book = pg.parse_book_text(xml)
    return next(a.guid for a in book.accounts.values() if a.type == "ROOT" and a.name != "Template Root")


def _guid_of(xml, name):
    book = pg.parse_book_text(xml)
    return next(a.guid for a in book.accounts.values() if a.name == name)


def test_imbalance_account_with_a_balance_is_a_verify_failure(tmp_path):
    path = _book_with_imbalance(tmp_path)
    summary, _tree, _book_, failures, *_ = _summary(path)
    assert any("Imbalance-INR" in f and "777.00" in f for f in failures)
    assert "Verify: VALIDATION ERRORS" in summary


def test_clean_book_has_no_imbalance_failure(tmp_path):                         # the negative
    path = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    _summary_text, _tree, _book_, failures, *_ = _summary(path)
    assert not any("Imbalance" in f or "Orphan" in f for f in failures)
    assert "Verify: OK" in _summary_text


def test_late_last_entry_is_a_warning(tmp_path):
    path = fixture_gen.write_syn_huf_book(tmp_path / "syn_huf.gnucash")        # last entry 1 Aug 2024
    summary = _summary(path)[0]
    assert "WARNING: the latest entry in the year is 242 days before the year end" in summary


def test_last_entry_on_the_year_end_has_no_late_warning(tmp_path):              # the negative
    path = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")        # last entry 31 Mar 2025
    assert "the latest entry in the year is" not in _summary(path)[0]


def test_year_totals_check_flags_an_earlier_year_that_was_never_closed(tmp_path):
    path = _book(tmp_path, fixture_gen.build_closing_book(earlier_close="none", final_close="none"))
    summary, tree, book, *_ = _summary(path)
    check = _summary(path)[4]
    assert any(not r.ok for r in check)
    assert "MISMATCH" in summary
    assert _leaf_totals(tree)["Income/Fees"] == 6000.0     # FY 2023-24 income still in the balance


def test_year_totals_check_passes_when_the_earlier_year_was_closed(tmp_path):    # the negative
    path = _book(tmp_path, fixture_gen.build_closing_book(earlier_close="marked", final_close="none"))
    summary, tree, _book_, _f, check, *_ = _summary(path)
    assert check and all(r.ok for r in check)
    assert "MISMATCH" not in summary
    assert _leaf_totals(tree)["Income/Fees"] == 5000.0


# --- the registry lookup ----------------------------------------------------------------------

def _entities(tmp_path, books):
    ents = {"SYN-IND": configs.EntityProfile(key="SYN-IND", name="Syn Ind", pan="ABCDE1234X",
                                             status="Individual", books=books)}
    path = tmp_path / "itr" / "entities.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(configs.dump_entities(ents), encoding="utf-8")
    return path


def test_registered_book_is_the_exact_year_only(tmp_path):
    b24 = fixture_gen.write_syn_ind_book(tmp_path / "ind2425.gnucash")
    path = _entities(tmp_path, {FY: str(b24)})
    assert book_tree.registered_book("SYN-IND", FY, path) == b24
    assert book_tree.registered_book("SYN-IND", "2023-24", path) is None     # never another year's book
    assert book_tree.registered_book("NOBODY", FY, path) is None
    assert book_tree.registered_book("SYN-IND", None, path) is None
    assert book_tree.registered_book("SYN-IND", FY, tmp_path / "missing.yaml") is None


def test_registered_book_missing_file_is_none(tmp_path):
    path = _entities(tmp_path, {FY: str(tmp_path / "gone.gnucash")})
    assert book_tree.registered_book("SYN-IND", FY, path) is None


def test_run_uses_the_registered_book_when_none_is_picked(tmp_path):
    b = fixture_gen.write_syn_ind_book(tmp_path / "ind2425.gnucash")
    path = _entities(tmp_path, {FY: str(b)})
    summary = agent.run(str(tmp_path / "o.xlsx"), ay=FY, entities_path=str(path), entity_key="SYN-IND",
                        scrips_path=str(SCRIPS_EXAMPLE), config_path="no-such-config.yaml")
    assert "Book: ind2425.gnucash (the entity's registered book for FY 2024-25)" in summary


def test_run_does_not_fall_back_to_another_years_book(tmp_path):                 # the negative
    b = fixture_gen.write_syn_ind_book(tmp_path / "ind2425.gnucash")
    path = _entities(tmp_path, {FY: str(b)})
    summary = agent.run(str(tmp_path / "o.xlsx"), ay="2025-26", entities_path=str(path), entity_key="SYN-IND",
                        config_path="no-such-config.yaml")
    assert summary.startswith("ERROR:") and "no GnuCash book is registered" in summary


# --- GnuCash's own closing mark (A2) ---------------------------------------------------------

def test_the_closing_slot_is_read_and_only_that_marks_a_close(tmp_path):
    marked, m_guids = pg.parse_book_text_and_closing(fixture_gen.build_closing_book(final_close="marked"))
    unmarked, u_guids = pg.parse_book_text_and_closing(
        fixture_gen.build_closing_book(final_close="unmarked", earlier_close="unmarked"))
    assert sorted(t.date_posted.isoformat() for t in marked.transactions if t.guid in m_guids) == [
        "2024-03-31", "2025-03-31"]
    assert not u_guids


def test_a_marked_close_on_the_filing_31_march_leaves_income_and_expense_as_before_the_close(tmp_path):
    closed = _summary(_book(tmp_path, fixture_gen.build_closing_book(final_close="marked"), "closed.gnucash"))
    before = _summary(_book(tmp_path, fixture_gen.build_closing_book(final_close="none"), "before.gnucash"))
    assert _leaf_totals(closed[1]) == _leaf_totals(before[1]) == {"Income/Fees": 5000.0, "Expense/Costs": -700.0}
    assert "1 year-end closing entry dated 31 Mar 2025 (GnuCash Close Book) left out" in closed[0]


def test_without_the_mark_handling_the_close_would_zero_the_year(tmp_path):      # the negative: why it matters
    book = pg.parse_book_text(fixture_gen.build_closing_book(final_close="marked"))
    raw = book_tree.tree_from_book(book, FY_END)
    assert _leaf_totals(raw) == {}     # every income/expense balance nets to zero if the close is kept


def test_an_unmarked_expense_against_capital_is_kept_and_warned(tmp_path):
    path = _book(tmp_path, fixture_gen.build_closing_book_with_capital_expense())
    summary, tree, *_ = _summary(path)
    assert _leaf_totals(tree)["Expense/Costs"] == -1000.0       # 700 + the 300 entry, both kept
    assert "WARNING: 1 entry dated 31 Mar 2025 look like a manual year-end close" in summary
    assert "KEPT" in summary


def test_a_clean_marked_close_has_no_manual_close_warning(tmp_path):             # the negative
    summary = _summary(_book(tmp_path, fixture_gen.build_closing_book(final_close="marked")))[0]
    assert "look like a manual year-end close" not in summary


def test_an_unmarked_close_is_kept_and_warned_never_dropped_by_shape(tmp_path):
    summary, tree, *_ = _summary(_book(tmp_path, fixture_gen.build_closing_book(final_close="unmarked")))
    assert "look like a manual year-end close" in summary
    assert "Closing entries:" not in summary          # nothing carried the mark, nothing was left out
    assert _leaf_totals(tree) == {}            # kept, so income and expense read zero, and the warning says so


def test_a_marked_close_in_an_earlier_year_still_applies(tmp_path):
    marked = _summary(_book(tmp_path, fixture_gen.build_closing_book(earlier_close="marked", final_close="marked")))
    assert _leaf_totals(marked[1])["Income/Fees"] == 5000.0                    # FY 2023-24 stays closed
    not_closed = _summary(_book(tmp_path, fixture_gen.build_closing_book(earlier_close="none", final_close="marked"),
                                "nc.gnucash"))
    assert _leaf_totals(not_closed[1])["Income/Fees"] == 6000.0               # negative: it applies only if present


def test_year_totals_check_passes_on_the_closed_fixture(tmp_path):
    summary, _tree, _book_, _f, check, *_ = _summary(
        _book(tmp_path, fixture_gen.build_closing_book(final_close="marked")))
    assert check and all(r.ok for r in check)
    assert "0 mismatch(es)" in summary


def test_without_closing_does_not_change_the_book_passed_in():
    book, closing = pg.parse_book_text_and_closing(fixture_gen.build_closing_book(final_close="marked"))
    n = len(book.transactions)
    kept, dropped = book_tree.without_closing(book, closing, FY_END)
    assert dropped == 1 and len(kept.transactions) == n - 1 and len(book.transactions) == n


def test_closing_mark_only_counts_on_the_filing_31_march():
    book, closing = pg.parse_book_text_and_closing(fixture_gen.build_closing_book(final_close="marked"))
    _kept, dropped = book_tree.without_closing(book, closing, date(2024, 3, 31))
    assert dropped == 1                         # the day asked for, not the other close
    _kept, dropped = book_tree.without_closing(book, closing, date(2025, 3, 30))
    assert dropped == 0


# --- sheet title and wording ------------------------------------------------------------------

def test_balance_sheet_transcript_title_says_book_and_date(tmp_path):
    import openpyxl
    book = fixture_gen.write_syn_ind_book(tmp_path / "syn_ind.gnucash")
    out = tmp_path / "o.xlsx"
    agent.run(str(out), book_file=str(book), ay=FY, config_path="no-such-config.yaml")
    ws = openpyxl.load_workbook(str(out))["BS_Transcript"]
    first = str(ws["A1"].value)
    assert "account tree as read" in first and "31 Mar 2025" in first
    assert "verbatim" not in first

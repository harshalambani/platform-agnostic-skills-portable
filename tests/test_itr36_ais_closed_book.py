"""ITR-36: the AIS check no longer reads zero income from a closed book.

All books, accounts and amounts here are made up.
"""

import hashlib
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

import agents.skill_ais_reconcile.agent as AG
from agents.skill_ais_reconcile import feedback as F
from agents.skill_ais_reconcile import reconcile_books as RB
from agents.skill_partner_comp_recon.gnucash_tieout import build_balance_tieout
from ui.tabs._generic import _done_heading
from tests.skill_itr_workbook import fixture_gen as G
from tests.test_ais_reconcile import (ENTITY_KEY, _write_encrypted_ais,
                                      _write_entities_yaml)
from tests.test_skill_partner_comp_recon import (
    _GC_TIEOUT_ACCOUNTS, _gc_document_xml, _gc_guid, _gc_matching_splits,
    _gc_tieout_report, _gc_tree, _gc_txn_xml, _gc_split_xml,
    _write_gnucash_book)

YEAR = "2024-25"
AIS_FILE = "XXXDE1234X_2024-25_AIS.json"
CAUTION = "The book looks closed by hand on 31 Mar 2025"
LEFT_OUT = "Closing entries: "
KEPT = "WARNING: "


def _write_book(tmp_path, xml, name="book.gnucash"):
    path = tmp_path / name
    path.write_text(xml, encoding="utf-8")
    return path


def _write_mapping(tmp_path, income_tag):
    folder = tmp_path / "mappings"
    folder.mkdir(exist_ok=True)
    rows = [("c-fees", income_tag, "Income:Fees"),
            ("c-costs", "TAXPAID_TDS_INTEREST", "Expenses:Costs")]
    (folder / f"{ENTITY_KEY}.mapping.yaml").write_text(
        "".join(f'- guid: {G._guid(seed)}\n  tag: {tag}\n  path: "{path}"\n'
                for seed, tag, path in rows),
        encoding="utf-8")


def _run(tmp_path, xml, name="book", income_tag="OS_INTEREST_BANK"):
    folder = tmp_path / name
    folder.mkdir()
    entities = _write_entities_yaml(folder)
    ais = _write_encrypted_ais(folder, filename=AIS_FILE)
    _write_mapping(folder, income_tag)
    book = _write_book(folder, xml)
    before = hashlib.sha256(book.read_bytes()).hexdigest()
    out = folder / "out.xlsx"
    text = AG.run(str(ais), str(out), entity_key=ENTITY_KEY,
                  gnucash_path=str(book), entities_path=str(entities))
    assert hashlib.sha256(book.read_bytes()).hexdigest() == before
    return text, load_workbook(out)


def _cells(workbook, sheet=None):
    names = [sheet] if sheet else workbook.sheetnames
    return [[c for c in row] for n in names
            for row in workbook[n].iter_rows(values_only=True)]


def _book(final_close, **kwargs):
    return G.build_closing_book(final_close=final_close, **kwargs)


def _books_sheet(workbook):
    return _cells(workbook, "Books Reconciliation")


def _feedback_rows(workbook):
    name = next(n for n in workbook.sheetnames if "Feedback" in n or "Suggest" in n)
    return _cells(workbook, name)


def _all_text(workbook):
    return "\n".join(str(c) for row in _cells(workbook) for c in row if c is not None)


def _body(text):
    """The result without the lines that name the file or the closing entries."""
    return [ln for ln in text.splitlines()
            if not ln.startswith((LEFT_OUT, KEPT)) and ".gnucash" not in ln
            and ".xlsx" not in ln]


def test_the_open_book_holds_income_the_check_reads(tmp_path):
    # guard for the tests below: the made-up fees really reach the comparison
    _, wb = _run(tmp_path, _book("none"))
    assert any(5000 in row for row in _books_sheet(wb))


def test_marked_close_reads_like_the_open_book(tmp_path):
    open_text, open_wb = _run(tmp_path, _book("none"), "open")
    text, wb = _run(tmp_path, _book("marked"), "marked")
    assert _books_sheet(wb) == _books_sheet(open_wb)
    assert _feedback_rows(wb) == _feedback_rows(open_wb)
    assert _body(text) == _body(open_text)
    lines = [ln for ln in text.splitlines() if ln.startswith(LEFT_OUT)]
    assert len(lines) == 1
    assert "dated 31 Mar 2025 (GnuCash Close Book) left out" in lines[0]
    assert "no transactions in FY" not in text
    assert "closed by hand" not in _all_text(wb)


def test_close_by_hand_is_kept_warned_and_not_to_be_booked_again(tmp_path):
    text, wb = _run(tmp_path, _book("unmarked"), "hand")
    lines = text.splitlines()
    assert lines[1].startswith(KEPT)
    assert "Do not book income again" in lines[1]
    assert LEFT_OUT not in text
    rows = [row for row in _feedback_rows(wb) if "interest" in row]
    assert len(rows) == 1
    assert "low" in rows[0]
    assert any(str(c).startswith(CAUTION) for c in rows[0])


def test_close_by_hand_suggestions():
    category = "Interest from savings bank"
    elements = SimpleNamespace(elements=[SimpleNamespace(
        section_key="tdsTcs", category=category, flag_derivation=True)])

    def suggestions(caution):
        books = RB.AisBooksReport(ais_income_not_in_books=[category],
                                  close_caution=caution)
        return F._books_suggestions(elements, books)

    today = suggestions("")
    by_hand = suggestions(CAUTION)
    assert [s.confidence for s in today] == ["medium", "low"]
    assert len(by_hand) == 1
    assert by_hand[0].confidence == "low"
    assert by_hand[0].suggested_action == today[0].suggested_action
    assert by_hand[0].rationale.startswith(CAUTION)
    assert by_hand[0].rationale.endswith(today[0].rationale)
    assert "closed by hand" not in " ".join(s.rationale for s in today)


@pytest.mark.parametrize("kwargs", [
    {"final_close": "marked"},
    {"final_close": "none"},
    {"final_close": "none", "earlier_close": "marked"},
])
def test_no_closed_by_hand_wording_without_a_close_by_hand(tmp_path, kwargs):
    text, wb = _run(tmp_path, G.build_closing_book(**kwargs))
    assert "closed by hand" not in text + _all_text(wb)
    assert KEPT not in text


def test_open_book_has_neither_line(tmp_path):
    text, _ = _run(tmp_path, _book("none"))
    assert LEFT_OUT not in text
    assert KEPT not in text


def test_earlier_years_close_stays_closed(tmp_path):
    _, plain = _run(tmp_path, _book("none"), "plain")
    text, wb = _run(tmp_path, _book("none", earlier_close="marked"), "earlier")
    assert _books_sheet(wb) == _books_sheet(plain)
    assert LEFT_OUT not in text


def test_a_cost_paid_by_the_proprietor_is_kept_and_counted(tmp_path):
    _, marked = _run(tmp_path, _book("marked"), "marked")
    text, wb = _run(tmp_path, G.build_closing_book_with_capital_expense(), "cost")
    assert KEPT in text
    assert LEFT_OUT in text
    assert _books_sheet(wb) != _books_sheet(marked)


def test_a_true_gap_is_still_flagged_in_a_closed_book(tmp_path):
    # the book's income is under another head, so the AIS interest really is missing
    _, open_wb = _run(tmp_path, _book("none"), "open", income_tag="OS_DIVIDEND")
    _, wb = _run(tmp_path, _book("marked"), "marked", income_tag="OS_DIVIDEND")
    rows = [row for row in _feedback_rows(wb) if "interest" in row]
    assert len(rows) == 1
    assert "medium" in rows[0]
    assert any("verify whether a posting is missing" in str(c) for c in rows[0])
    assert _feedback_rows(wb) == _feedback_rows(open_wb)

OTHER_DAY = "The book holds a year-end closing entry dated 30 Mar 2025"
RED = "RED FLAG: "


def _extra_close(xml, tag, day, marked=True):
    extra = G._gnc_txn(G._guid(tag), day, "Closing entry", [
        G._gnc_split(G._guid(tag + "-d"), 10.0, 10.0, G._guid("c-fees")),
        G._gnc_split(G._guid(tag + "-c"), -10.0, -10.0, G._guid("c-capital")),
    ], closing_mark=marked)
    return xml.replace("</gnc:book>", extra + "</gnc:book>")


def test_marked_close_of_another_day_is_kept_and_red_flagged(tmp_path):
    text, wb = _run(tmp_path, _book("marked", final_close_on="2025-03-30"))
    line = text.splitlines()[1]
    assert line.startswith(RED + "1 year-end closing entry is dated 30 Mar 2025 and not 31 Mar 2025.")
    assert "It was KEPT" in line
    assert LEFT_OUT not in text and KEPT not in text
    rows = [row for row in _feedback_rows(wb) if "interest" in row]
    assert len(rows) == 1
    assert "low" in rows[0]
    assert any(str(c).startswith(OTHER_DAY + ", so this income may be") for c in rows[0])
    assert _done_heading(text) != "### Done"


def test_only_five_closing_dates_are_named(tmp_path):
    xml = _book("none")
    for d in range(1, 7):
        xml = _extra_close(xml, f"c-x{d}", f"2025-03-{d:02d}")
    text, _ = _run(tmp_path, xml)
    line = text.splitlines()[1]
    assert "6 year-end closing entries are dated 1 Mar 2025, " in line
    assert "5 Mar 2025 and 1 more and not 31 Mar 2025. They were KEPT" in line
    assert "6 Mar 2025" not in line


@pytest.mark.parametrize("kwargs", [
    {"final_close": "marked"},
    {"final_close": "none"},
    {"final_close": "none", "earlier_close": "marked"},
])
def test_no_red_flag_without_a_close_of_another_day(tmp_path, kwargs):
    text, wb = _run(tmp_path, G.build_closing_book(**kwargs))
    assert RED not in text + _all_text(wb)
    assert "closing entry dated" not in _all_text(wb)


def test_both_kinds_give_both_lines_and_the_other_day_opening(tmp_path):
    xml = _extra_close(_book("marked", final_close_on="2025-03-30"), "c-hand", "2025-03-31",
                       marked=False)
    text, wb = _run(tmp_path, xml, income_tag="OS_DIVIDEND")
    lines = text.splitlines()
    assert lines[1].startswith(RED)
    assert lines[2].startswith(KEPT)
    assert OTHER_DAY in _all_text(wb)
    assert CAUTION not in _all_text(wb)


def test_partner_check_close_of_another_day_keeps_todays_note(tmp_path):
    result = _tieout(tmp_path, True, "other-day", day="2026-03-30")
    assert "closed-book" in str(result)


def _tieout(tmp_path, closing_mark, name, day="2026-03-31"):
    accounts, guids = _gc_tree()
    accounts.append(_capital_account(guids))
    txns = [_gc_txn_xml(_gc_guid("t"), "2025-04-30", "monthly payout",
                        _gc_matching_splits(guids))]
    if closing_mark is not None:
        capital = _gc_guid("Capital")
        closing = _gc_txn_xml(
            _gc_guid("close"), day, "Closing Entries", [
                _gc_split_xml(_gc_guid("c1"), 200000.0, guids["Remuneration"]),
                _gc_split_xml(_gc_guid("c2"), 300000.0, guids["Share of Profit"]),
                _gc_split_xml(_gc_guid("c3"), -20000.0, guids["TDS"]),
                _gc_split_xml(_gc_guid("c4"), -480000.0, capital),
            ])
        if closing_mark:
            closing = closing.replace(
                "<trn:splits>",
                '<trn:slots><slot><slot:key>book_closing</slot:key>'
                '<slot:value type="integer">1</slot:value></slot></trn:slots><trn:splits>')
        txns.append(closing)
    path = _write_gnucash_book(tmp_path / f"{name}.gnucash",
                               _gc_document_xml(accounts, txns))
    before = hashlib.sha256((tmp_path / f"{name}.gnucash").read_bytes()).hexdigest()
    result = build_balance_tieout(_gc_tieout_report(), _GC_TIEOUT_ACCOUNTS, path, "2025-26")
    assert hashlib.sha256((tmp_path / f"{name}.gnucash").read_bytes()).hexdigest() == before
    return result


def _capital_account(guids):
    from tests.test_skill_partner_comp_recon import _gc_account_xml
    return _gc_account_xml(_gc_guid("Capital"), "Capital", "EQUITY", guids["Root"])


def test_partner_check_marked_close_matches_the_open_book(tmp_path):
    open_result = _tieout(tmp_path, None, "open")
    assert _tieout(tmp_path, True, "marked") == open_result


def test_partner_check_close_by_hand_keeps_todays_note(tmp_path):
    open_result = _tieout(tmp_path, None, "open")
    by_hand = _tieout(tmp_path, False, "hand")
    assert by_hand != open_result
    assert "closed-book" in str(by_hand)

"""
AUD-25: a year-end closing entry that is not dated 31 March gets a red flag on the ITR workbook.

Only the marked closing entry of the year's last day is left out. A marked entry on another day of
the year stays in the figures, so the result has to say so, first.

Synthetic data only: the made-up books of fixture_gen.build_closing_book (FY 2024-25 shows income
5000, mapped to bank interest, and a cost of 700, mapped to business expense).
"""
from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
import yaml

import agent  # noqa: E402
import fixture_gen as fg  # noqa: E402
from ui.tabs import _generic  # noqa: E402

FY = "2024-25"
KEY = "SYN-IND"
FLAG_END = "Then build again."

MARKED_ON_OTHER_DAYS = [
    pytest.param({"final_close_on": "2025-03-30"}, 1, "30 Mar 2025", id="30-march"),
    pytest.param({"final_close": "none", "earlier_close_on": "2024-04-01"}, 1, "1 Apr 2024", id="1-april"),
    pytest.param({"final_close_on": "2025-03-30", "earlier_close_on": "2024-04-01"}, 2,
                 "1 Apr 2024, 30 Mar 2025", id="two-days"),
]


def _flag(n: int, days: str) -> str:
    subject, pronoun = ("entry is", "It was") if n == 1 else ("entries are", "They were")
    return (
        f"RED FLAG: {n} year-end closing {subject} dated {days} and not 31 Mar 2025. {pronoun} KEPT, "
        "because only the closing entry of 31 Mar 2025 is left out, so income, expense and tax paid may "
        "read too low or zero. In GnuCash, set the entry's date to 31 Mar 2025, or undo the close; an "
        "entry that closes the year before belongs on 31 Mar 2024. Then build again."
    )


def _mapping(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{KEY}.mapping.yaml"
    path.write_text(yaml.safe_dump([
        {"guid": fg._guid("c-bank"), "path": "Assets/Bank", "tag": "AL_CASH_BANK"},
        {"guid": fg._guid("c-capital"), "path": "Equity/Capital", "tag": "EQUITY_CAPITAL"},
        {"guid": fg._guid("c-fees"), "path": "Income/Fees", "tag": "OS_INTEREST_BANK"},
        {"guid": fg._guid("c-costs"), "path": "Expense/Costs", "tag": "BUS_EXPENSE"},
    ]), encoding="utf-8")
    return path


def _run(tmp_path: Path, xml: str, *, automatic: bool = False):
    """(result text, workbook path) with the mapping picked, or worked out from the entity."""
    book = fg.write_book(tmp_path / "made_up.gnucash", xml)
    out = tmp_path / "o.xlsx"
    mapping = _mapping(tmp_path / "itr" / "mappings")
    kwargs = {}
    if automatic:
        entities = tmp_path / "itr" / "entities.yaml"
        entities.write_text(yaml.safe_dump({KEY: {
            "name": "Synthetic Individual", "pan": "AAAPA1111A", "status": "Individual",
            "residency": "Resident"}}), encoding="utf-8")
        kwargs = {"entity_key": KEY, "entities_path": str(entities)}
    else:
        kwargs = {"mapping_file": str(mapping)}
    return agent.run(str(out), book_file=str(book), ay=FY, config_path="no-such-config.yaml", **kwargs), out


def _totals(tmp_path: Path, xml: str) -> dict:
    """The income and expense balances the workbook is built from."""
    book = fg.write_book(tmp_path / "totals.gnucash", xml)
    tree = agent._verify_summary(str(book), FY, "picked on the screen", None, None, None,
                                 str(tmp_path / "t.xlsx"), "no-such-config.yaml", None)[1]
    return {n.path: round(n.total, 2) for n in tree.all_nodes()
            if not n.children and n.path.split("/")[0] in ("Income", "Expense")}


def _sheet_text(path: Path) -> str:
    wb = openpyxl.load_workbook(str(path))
    return "\n".join(str(c) for row in wb["Reconciliation"].iter_rows(values_only=True) for c in row if c)


@pytest.mark.parametrize("automatic", [False, True], ids=["picked", "automatic"])
@pytest.mark.parametrize("close, n, days", MARKED_ON_OTHER_DAYS)
def test_a_marked_close_on_another_day_is_the_first_line(tmp_path, close, n, days, automatic):
    text, out = _run(tmp_path, fg.build_closing_book(**close), automatic=automatic)
    assert text.splitlines()[0] == _flag(n, days)
    assert ("Mapping: auto-derived" in text) is automatic
    assert _flag(n, days) in _sheet_text(out)
    assert _generic._done_heading(text) != "### Done"


def test_the_entries_stay_in_the_figures(tmp_path):
    moved = _totals(tmp_path, fg.build_closing_book(final_close_on="2025-03-30"))
    assert not any(moved.values())                                  # kept: the close still zeroes the year


def test_at_most_five_dates_are_named(tmp_path):
    extra = "".join(
        fg._gnc_txn(fg._guid(f"c-x{d}"), f"2024-05-{d:02d}", "Closing entry", [
            fg._gnc_split(fg._guid(f"c-x{d}-1"), 1.0, 1.0, fg._guid("c-fees")),
            fg._gnc_split(fg._guid(f"c-x{d}-2"), -1.0, -1.0, fg._guid("c-capital")),
        ], closing_mark=True)
        for d in range(1, 8))
    xml = fg.build_closing_book().replace("</gnc:book>", extra + "</gnc:book>")
    text, _out = _run(tmp_path, xml)
    assert text.splitlines()[0] == _flag(
        7, "1 May 2024, 2 May 2024, 3 May 2024, 4 May 2024, 5 May 2024 and 2 more")


NO_FLAG = [
    pytest.param({}, id="only-31-march"),
    pytest.param({"final_close": "none"}, id="earlier-year-only"),
    pytest.param({"final_close_on": "2025-04-01"}, id="after-the-year"),
    pytest.param({"final_close": "unmarked", "final_close_on": "2025-03-30"}, id="unmarked-30-march"),
]


@pytest.mark.parametrize("close", NO_FLAG)
def test_no_flag_otherwise(tmp_path, close):                                                  # NEGATIVE
    text, out = _run(tmp_path, fg.build_closing_book(**close))
    assert "year-end closing entry is dated" not in text and "closing entries are dated" not in text
    assert FLAG_END not in text and FLAG_END not in _sheet_text(out)


@pytest.mark.parametrize("close, expected", [
    ({}, (5000.0, 700.0)),
    ({"final_close": "none"}, (5000.0, 700.0)),
    ({"final_close_on": "2025-04-01"}, (5000.0, 700.0)),
    ({"final_close": "unmarked", "final_close_on": "2025-03-30"}, (0.0, 0.0)),
], ids=["only-31-march", "earlier-year-only", "after-the-year", "unmarked-30-march"])
def test_the_figures_are_as_before(tmp_path, close, expected):                                # NEGATIVE
    totals = _totals(tmp_path, fg.build_closing_book(**close))
    assert (abs(totals.get("Income/Fees", 0.0)), abs(totals.get("Expense/Costs", 0.0))) == expected


def test_the_made_up_book_is_as_before_by_default():
    assert fg.build_closing_book() == fg.build_closing_book(
        final_close_on="2025-03-31", earlier_close_on="2024-03-31")

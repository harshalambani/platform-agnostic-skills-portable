"""DBT-05 part 2: the reconciler step never says "No balance gaps detected".

The step has no balance check (the pipeline runs its own opening-balance check), so it
must not claim one. It states that balance gaps are not checked here, and the numeric
field no longer reads 0 as if a check had found nothing. Synthetic rows only.
"""
from __future__ import annotations

import json
from pathlib import Path

from agents.skill_gnucash_reconciler.agent import reconcile, write_summary

ALL_CLEAR_WORDS = ("no balance gaps", "balance gaps detected", "balance ok", "balances agree")


def _rows():
    return [
        {"row_num": 2, "date": "2025-04-01", "description": "EXAMPLE SHOP", "deposit": 0.0,
         "withdrawal": 10.0},
        {"row_num": 3, "date": "2025-04-02", "description": "SAMPLE CAFE", "deposit": 0.0,
         "withdrawal": 4.5},
    ]


def _book(with_match: bool):
    txns = []
    if with_match:
        txns.append({"date": "2025-04-01", "amount": -10.0, "account": "Assets:Bank:Demo",
                     "num": ""})
    return {"transactions": txns}


def _text(summary) -> str:
    return " | ".join(summary["actions"]).lower()


def test_no_all_clear_about_balances_when_rows_match():
    _report, summary = reconcile(_rows(), _book(True))
    assert "no balance gaps detected" not in _text(summary)
    for words in ALL_CLEAR_WORDS:
        assert words not in _text(summary).replace("not checked", ""), words


def test_no_all_clear_about_balances_with_no_rows_or_no_book_entries():
    for rows, book in ((_rows(), _book(False)), ([], _book(True))):
        _report, summary = reconcile(rows, book)
        assert "no balance gaps detected" not in _text(summary)


def test_the_step_says_balance_gaps_are_not_checked():
    _report, summary = reconcile(_rows(), _book(True))
    assert any("balance gaps are not checked in this step" in a.lower()
               for a in summary["actions"])


def test_the_numeric_field_does_not_claim_zero_gaps(tmp_path):
    _report, summary = reconcile(_rows(), _book(True))
    assert summary["balance_gaps"] is None
    out = Path(tmp_path) / "summary.json"
    write_summary(str(out), summary)
    assert json.loads(out.read_text(encoding="utf-8"))["balance_gaps"] is None


def test_other_summary_fields_and_actions_are_unchanged():
    _report, summary = reconcile(_rows(), _book(True))
    assert summary["csv_rows"] == 2
    assert summary["matched"] == 1
    assert summary["new"] == 1
    assert summary["duplicates"] == 0
    assert "1 new transactions ready to import" in summary["actions"]

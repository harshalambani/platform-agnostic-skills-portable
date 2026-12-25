"""TDS-20: the 26AS journal says plainly when entries were left out on purpose.

For a partner entity the s.194T rows are booked by the Partner Comp journal, so
they are not in this CSV. They are counted by themselves, and a statement that
holds nothing else is "nothing to journal", never "Journals built".

Made-up statements and books only.
"""
from __future__ import annotations

import pytest

from tests.test_26as_journal import _write_entities_yaml_26as
from tests.test_tds18_already_posted import _book
from tests.test_tds19_journal_year import NIL_TEXT, _CallsTools, write_statement
from tests.test_tds_journal_fixes import m, read_csv

Z1 = (1, "ZENITH BANK", "194A", 10000.0, 1000.0)
UNKNOWN = (2, "NOBODY KNOWN LTD", "194A", 4000.0, 400.0)
P1 = (3, "ACME CONSULTING LLP", "194T", 100000.0, 10000.0)
P2 = (4, "SECOND CONSULTING LLP", "194T", 50000.0, 5000.0)

ONLY_TEXT = ("**Nothing to journal**: the only entries in this statement (FY 2025-26) are "
             "partner payments (s.194T), which the Partner Comp journal books. "
             "No CSV was written.")
LEFT_TWO = ("- Left out on purpose: 2 partner payments (s.194T). "
            "The Partner Comp journal books them.")
LEFT_ONE = ("- Left out on purpose: 1 partner payment (s.194T). "
            "The Partner Comp journal books it.")
TDS_EXPENSE = "Expense:TDS on Partnership Payments"


@pytest.fixture(autouse=True)
def _tmp_known(tmp_path, monkeypatch):
    from ui import _safe_paths
    monkeypatch.setattr(_safe_paths, "known_folders", lambda: [tmp_path.resolve()])


def _tools():
    from agents.skill_26as_journal import tools as T
    return T


def _reco(monkeypatch, T):
    reco = m.S194TReco(applicable=True, status="OPEN", message="partner journal not yet posted")
    monkeypatch.setattr(T._BTJ, "reconcile_s194t", lambda *a, **k: reco)


def _run(tmp_path, rows, *, partner=True, name="out", book_txns=()):
    x = write_statement(tmp_path / f"{name}.xlsx", {"Part I": rows})
    book = _book(tmp_path / f"{name}.gnucash", book_txns)
    out = tmp_path / f"{name}.csv"
    stats = m.run(x, book, out, partner_comp_configured=partner)
    return x, book, out, stats


def _summary(monkeypatch, x, book, out):
    T = _tools()
    _reco(monkeypatch, T)
    return T.final_summary(str(out), str(book), str(x), TDS_EXPENSE)


def _line(s, start):
    return next(ln for ln in s.splitlines() if ln.startswith(start))


def _agent_run(tmp_path, monkeypatch, rows, *, partner=True):
    from agents.skill_26as_journal import agent as AG
    T = _tools()
    _reco(monkeypatch, T)
    x = write_statement(tmp_path / "x.xlsx", {"Part I": rows})
    out_dir = tmp_path / "o"
    out_dir.mkdir()
    entities = _write_entities_yaml_26as(
        tmp_path, key="syn-firm",
        partner_comp_accounts={"tds_expense": TDS_EXPENSE} if partner else None)
    monkeypatch.setattr(AG, "build_agent",
                        lambda tools, prompt, cfg, model: _CallsTools(tools, True))
    monkeypatch.setattr(AG, "check_26as_owner", lambda *a, **k: ("ok", ""))
    res = AG.run(xlsx_path=str(x), gnucash_path=str(_book(tmp_path / "b.gnucash")),
                 output_path=str(out_dir / "out.csv"), entity="syn-firm",
                 entities_path=str(entities))
    return res, out_dir / "out.csv"


# ---- only partner payments ------------------------------------------------------------------

def test_only_partner_payments_reads_nothing_to_journal(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [P1, P2])
    s = _summary(monkeypatch, x, book, out)
    assert s.startswith(ONLY_TEXT)
    assert "s.194T reconciliation" in s and "OPEN" in s
    for gone in ("Journals built", "Matched", "On Suspense", "Left out on purpose",
                 "NOT CHECKED", "Entries dated", "Accounts to create"):
        assert gone not in s                                            # NEGATIVE
    assert not out.exists() and not m.part_i_path_for(out).exists()


def test_only_partner_payments_offers_no_download(tmp_path, monkeypatch):
    res, out = _agent_run(tmp_path, monkeypatch, [P1])
    assert str(res).startswith(ONLY_TEXT) and "s.194T reconciliation" in str(res)
    assert res.withhold_primary is True
    assert not out.exists()


def test_a_csv_left_from_an_earlier_run_is_not_left_to_be_offered(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("old", encoding="utf-8")
    _run(tmp_path, [P1])
    assert not out.exists()


def test_a_non_partner_entity_still_builds_the_194t_rows(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [P1, P2], partner=False)
    s = _summary(monkeypatch, x, book, out)
    assert "**Journals built**" in s and " of 2 (" in _line(s, "- Matched:")
    assert "Nothing to journal" not in s and "Left out on purpose" not in s  # NEGATIVE
    assert len(read_csv(out)) == 4


def test_a_non_partner_entity_still_gets_its_download(tmp_path, monkeypatch):
    res, out = _agent_run(tmp_path, monkeypatch, [P1], partner=False)
    assert "**Journals built**" in str(res) and out.is_file()
    assert getattr(res, "withhold_primary", False) is False
    assert "Left out on purpose" not in str(res)


def test_an_empty_statement_keeps_its_own_text_for_a_partner(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [])
    s = _summary(monkeypatch, x, book, out)
    assert s.startswith(NIL_TEXT)
    assert "partner payments" not in s and "Left out on purpose" not in s    # NEGATIVE


# ---- mixed ----------------------------------------------------------------------------------

def test_mixed_counts_leave_the_partner_rows_out(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [Z1, UNKNOWN, P1, P2])
    s = _summary(monkeypatch, x, book, out)
    px, pbook, pout, _ = _run(tmp_path, [Z1, UNKNOWN], name="plain")
    plain = _summary(monkeypatch, px, pbook, pout)

    assert " of 2 (" in _line(s, "- Matched:")
    for start in ("- Matched:", "- On Suspense"):
        assert _line(s, start) == _line(plain, start)
    assert "CONSULTING" not in s                                           # NEGATIVE
    assert LEFT_TWO in s.splitlines()
    assert "**Journals built**" in s and "s.194T reconciliation" in s
    assert "Nothing to journal" not in s
    assert out.read_bytes() == pout.read_bytes()


def test_one_partner_payment_is_named_in_the_singular(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [Z1, P1])
    s = _summary(monkeypatch, x, book, out)
    assert LEFT_ONE in s.splitlines() and " of 1 (" in _line(s, "- Matched:")


def test_the_new_line_is_absent_when_nothing_was_left_out(tmp_path, monkeypatch):
    x, book, out, _ = _run(tmp_path, [Z1, UNKNOWN])
    assert "Left out on purpose" not in _summary(monkeypatch, x, book, out)


def test_mixed_with_every_other_row_in_the_book_is_nothing_to_import(tmp_path, monkeypatch):
    _x, _b, first, _ = _run(tmp_path, [Z1], name="first")
    by = {}
    for r in read_csv(first):
        by.setdefault(r["Transaction ID"], []).append((r["Account"], float(r["Amount"])))
    x, book, out, stats = _run(tmp_path, [Z1, P1], book_txns=list(by.items()))
    assert stats["nothing_to_import"] is True
    s = _summary(monkeypatch, x, book, out)
    assert "**Nothing to import**" in s
    assert "Nothing to journal" not in s and "partner payments" not in s    # NEGATIVE
    assert not _tools().posted_info(str(out)).get("only_left_out")

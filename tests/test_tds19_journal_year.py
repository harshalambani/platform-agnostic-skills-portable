"""TDS-19: the 26AS journal is dated 31 March of the STATEMENT's own financial
year, never by today's date. A workbook that does not name one valid year stops
the run before anything is written, and a failed build never reads as a success.
Synthetic accounts, deductors and books only."""
from __future__ import annotations

import datetime
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_tds_journal_fixes import m, read_csv
from tests.test_tds18_already_posted import _book
from tests.test_imp15b_26as_lookalike import _hand_booked

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "src" / "agents" / "skill_26as_journal" / "scripts" / "build_tds_journals.py"

Z1 = (1, "ZENITH BANK", "194A", 10000.0, 1000.0)
Z2 = (2, "ZENITH BANK", "194A", 4000.0, 400.0)


@pytest.fixture(autouse=True)
def _tmp_known(tmp_path, monkeypatch):
    from ui import _safe_paths
    monkeypatch.setattr(_safe_paths, "known_folders", lambda: [tmp_path.resolve()])


def write_statement(path, parts, years=None):
    """parts: {sheet: rows}; years: {sheet: year text, or None for no year line}.
    Default year for every sheet is 2025-26."""
    from openpyxl import Workbook
    years = years or {}
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in parts.items():
        fy = years.get(title, "2025-26")
        ws = wb.create_sheet(title=title)
        ws.cell(1, 1, f"{title} - Details")
        ws.cell(2, 1, "Assessee Name: X  |  PAN: AAAAA1111A"
                + (f"  |  Financial Year: {fy}" if fy is not None else ""))
        ws.cell(3, 1, "Sr.No.")
        for r, (sr, name, section, amt, tax) in enumerate(rows, start=4):
            ws.cell(r, 1, sr)
            ws.cell(r, 2, name)
            ws.cell(r, 4, amt)
            ws.cell(r, 5, tax)
            ws.cell(r, 6, tax)
            ws.cell(r, 8, section)
    wb.save(path)
    return Path(path)


class _Day(datetime.date):
    fixed = datetime.date(2026, 12, 23)

    @classmethod
    def today(cls):
        return cls.fixed


def _pin_today(monkeypatch, y, mo, d):
    _Day.fixed = datetime.date(y, mo, d)
    monkeypatch.setattr(datetime, "date", _Day)


def _dates(out):
    return {r["Date"] for r in read_csv(out)}


def _ids(out):
    return {r["Transaction ID"] for r in read_csv(out)}


# ---- (a) the date follows the statement, whatever today is -----------------------------

@pytest.mark.parametrize("today", [(2026, 12, 23), (2027, 1, 5)])
@pytest.mark.parametrize("fy,date,prefix", [
    ("2024-25", "2025-03-31", "2425-"),
    ("2025-26", "2026-03-31", "2526-"),
    ("2026-27", "2027-03-31", "2627-"),
])
def test_the_date_and_ids_follow_the_statements_year_not_today(
        tmp_path, monkeypatch, today, fy, date, prefix):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1, Z2]}, {"Part I": fy})
    book = _book(tmp_path / "b.gnucash")
    _pin_today(monkeypatch, *today)
    out = tmp_path / "out.csv"
    stats = m.run(x, book, out)
    assert _dates(out) == {date}
    assert all(t.startswith(prefix) for t in _ids(out))
    assert stats["journal_date"] == date and stats["fy"] == fy


def test_journal_date_and_prefix_do_not_look_at_today(monkeypatch):
    _pin_today(monkeypatch, 2031, 6, 1)
    assert m.journal_date("2025-26") == "2026-03-31"
    assert m.fy_prefix("2025-26") == "2526"


@pytest.mark.parametrize("bad", ["", None, "2025-27", "2025", "garbage", "2025-25"])
def test_a_blank_or_invalid_year_raises_not_a_guess(bad):
    with pytest.raises(m.StatementYearError):
        m.journal_date(bad)
    with pytest.raises(m.StatementYearError):
        m.fy_prefix(bad)
    assert issubclass(m.StatementYearError, ValueError)


def test_fy_bounds_rejects_a_second_half_that_does_not_follow():
    assert m._fy_bounds("2025-27") is None
    assert m._fy_bounds("2025-26") is not None


# ---- (b) the real child process, the way the app starts it ---------------------------

def _child(args, cwd):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True, cwd=str(cwd))


def test_the_real_child_process_dates_a_2024_25_statement_2025_03_31(tmp_path):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]}, {"Part I": "2024-25"})
    book = _book(tmp_path / "b.gnucash")
    out_dir = tmp_path / "o"
    out_dir.mkdir()
    r = _child([x, book, out_dir / "out.csv"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert _dates(out_dir / "out.csv") == {"2025-03-31"}
    assert "date 2025-03-31" in r.stdout


# ---- (c) a workbook that cannot be dated stops the run, writes nothing -----------------

STOPS = [
    ("none", {"Part I": None},
     "does not say which financial year it is for"),
    ("invalid", {"Part I": "2025-27"},
     "names the financial year 2025-27, which is not a valid year"),
    ("different", {"Part I": "2024-25", "Part VI": "2025-26"},
     "name different financial years (2024-25, 2025-26)"),
]
ENDING = ("so the entries cannot be dated. Nothing was built. "
          "Run 26AS Convert again on the PDF and pick the new workbook.")


def _stop_statement(tmp_path, years):
    parts = {"Part I": [Z1]}
    if "Part VI" in years:
        parts["Part VI"] = [(1, "SYN TRAVEL LIMITED", "206CQ", 500000.0, 25000.0)]
    return write_statement(tmp_path / "x.xlsx", parts, years)


@pytest.mark.parametrize("label,years,words", STOPS)
def test_the_child_stops_with_the_message_and_writes_no_file(tmp_path, label, years, words):
    x = _stop_statement(tmp_path, years)
    book = _book(tmp_path / "b.gnucash")
    out_dir = tmp_path / "o"
    out_dir.mkdir()
    r = _child([x, book, out_dir / "out.csv"], tmp_path)
    assert r.returncode == 2
    assert words in r.stderr and ENDING in r.stderr
    assert "Traceback" not in r.stderr
    assert list(out_dir.iterdir()) == []                      # NEGATIVE: nothing at all


@pytest.mark.parametrize("label,years,words", STOPS)
def test_run_stops_before_the_book_is_read_and_writes_nothing(
        tmp_path, monkeypatch, label, years, words):
    x = _stop_statement(tmp_path, years)
    out_dir = tmp_path / "o"
    out_dir.mkdir()

    def _boom(*a, **k):
        raise AssertionError("the accounts must not be loaded")
    monkeypatch.setattr(m, "load_accounts", _boom)
    with pytest.raises(m.StatementYearError) as e:
        m.run(x, tmp_path / "missing.gnucash", out_dir / "out.csv")
    assert words in str(e.value)
    assert list(out_dir.iterdir()) == []


def test_parts_without_a_year_are_ignored_as_before(tmp_path):
    x = write_statement(
        tmp_path / "x.xlsx",
        {"Part I": [Z1], "Part VI": [(1, "SYN TRAVEL LIMITED", "206CQ", 500000.0, 25000.0)]},
        {"Part I": "2025-26", "Part VI": None})
    assert m.check_statement_year(x) == "2025-26"                      # control


def _entity(tmp_path):
    from tests.test_26as_journal import _write_entities_yaml_26as
    return _write_entities_yaml_26as(tmp_path, key="syn-firm")


@pytest.mark.parametrize("label,years,words", STOPS)
def test_agent_run_returns_an_error_and_never_starts_the_model(
        tmp_path, monkeypatch, label, years, words):
    from agents.skill_26as_journal import agent as AG
    x = _stop_statement(tmp_path, years)
    out_dir = tmp_path / "o"
    out_dir.mkdir()

    def _boom(*a, **k):
        raise AssertionError("build_agent must not be called")
    monkeypatch.setattr(AG, "build_agent", _boom)
    monkeypatch.setattr(AG, "check_26as_owner", lambda *a, **k: ("ok", ""))
    res = AG.run(xlsx_path=str(x), gnucash_path=str(tmp_path / "b.gnucash"),
                 output_path=str(out_dir / "out.csv"), entity="syn-firm",
                 entities_path=str(_entity(tmp_path)))
    assert res.startswith("ERROR:") and words in res and ENDING in res
    assert list(out_dir.iterdir()) == []


# ---- (d) a hand-booked twin of a 2024-25 statement is flagged ------------------------------

def test_a_hand_booked_twin_dated_31_march_2025_is_flagged_for_2024_25(tmp_path):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]}, {"Part I": "2024-25"})
    first = tmp_path / "first.csv"
    m.run(x, _book(tmp_path / "e.gnucash"), first)
    by = {}
    for r in read_csv(first):
        by.setdefault(r["Transaction ID"], []).append((r["Account"], float(r["Amount"])))
    tid = "2425-TDSJ01"
    assert tid in by
    book = _hand_booked(tmp_path, by, tid, "2025-03-31")
    stats = m.run(x, book, tmp_path / "out.csv")
    assert [i["id"] for i in stats["possibly_posted"]] == [tid]
    # NEGATIVE: a twin dated in another year is not a look-alike
    other = _hand_booked(tmp_path, by, tid, "2026-03-31", name="o.gnucash")
    assert m.run(x, other, tmp_path / "out2.csv")["possibly_posted"] == []


# ---- (e) a failed script never reads as a success ------------------------------------------

class _CallsTools:
    """A fake model that calls the build tool (or does nothing)."""

    def __init__(self, tools, call):
        self.tools, self.call = tools, call

    def invoke(self, _m):
        if self.call:
            self.tools[0].invoke({})
        return {"messages": [type("M", (), {"content": "Journals built, all good"})()]}


def _run_agent(tmp_path, monkeypatch, xlsx, book, call=True):
    from agents.skill_26as_journal import agent as AG
    out_dir = tmp_path / "o"
    out_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(AG, "build_agent",
                        lambda tools, prompt, cfg, model: _CallsTools(tools, call))
    monkeypatch.setattr(AG, "check_26as_owner", lambda *a, **k: ("ok", ""))
    return AG.run(xlsx_path=str(xlsx), gnucash_path=str(book),
                  output_path=str(out_dir / "out.csv"), entity="syn-firm",
                  entities_path=str(_entity(tmp_path)))


def test_a_failed_script_reply_starts_with_error_and_never_says_built(tmp_path, monkeypatch):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    res = _run_agent(tmp_path, monkeypatch, x, tmp_path / "no-such-book.gnucash")
    assert res.startswith("ERROR: nothing was built")
    assert "Journals built" not in res


def test_a_model_that_never_calls_the_build_tool_is_told_so(tmp_path, monkeypatch):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    res = _run_agent(tmp_path, monkeypatch, x, _book(tmp_path / "b.gnucash"), call=False)
    assert res.startswith("ERROR: nothing was built")
    assert "did not run" in res and "Journals built" not in res


def test_control_a_good_run_still_says_journals_built(tmp_path, monkeypatch):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    res = _run_agent(tmp_path, monkeypatch, x, _book(tmp_path / "b.gnucash"))
    res = str(res)
    assert "**Journals built**" in res and not res.startswith("ERROR")
    assert "- Entries dated 31 Mar 2026 (FY 2025-26)" in res


# ---- (f) the date line and the "not over" note -----------------------------------------------

def _summary(tmp_path, monkeypatch, fy, today):
    from agents.skill_26as_journal import tools as T
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]}, {"Part I": fy})
    book = _book(tmp_path / "b.gnucash")
    out = tmp_path / "out.csv"
    m.run(x, book, out)
    monkeypatch.setattr(T, "_today", lambda: today)
    return T.final_summary(str(out), str(book))


def test_the_note_shows_for_a_year_that_is_not_over(tmp_path, monkeypatch):
    s = _summary(tmp_path, monkeypatch, "2026-27", datetime.date(2026, 12, 23))
    assert ("- Entries dated 31 Mar 2027 (FY 2026-27): this year is not over, "
            "so the statement can still change") in s


def test_the_note_is_absent_for_a_year_that_is_over(tmp_path, monkeypatch):
    s = _summary(tmp_path, monkeypatch, "2025-26", datetime.date(2026, 12, 23))
    assert "- Entries dated 31 Mar 2026 (FY 2025-26)" in s
    assert "not over" not in s                                      # NEGATIVE


def test_an_older_sidecar_without_the_keys_prints_no_line_and_no_error(tmp_path, monkeypatch):
    from agents.skill_26as_journal import tools as T
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    book = _book(tmp_path / "b.gnucash")
    out = tmp_path / "out.csv"
    m.run(x, book, out)
    side = m.posted_sidecar_path(out)
    data = json.loads(side.read_text(encoding="utf-8"))
    data.pop("fy"), data.pop("journal_date")
    side.write_text(json.dumps(data), encoding="utf-8")
    s = T.final_summary(str(out), str(book))
    assert "**Journals built**" in s and "Entries dated" not in s


# ---- (g) control: a 2025-26 statement gives the same journal text as before ----------------

EXPECTED_2526 = (
    'Date,Transaction ID,Number,Description,Account,Amount,Currency\n'
    '2026-03-31,2526-TDSJ01,2526-TDSJ01,Part I TDS FY 2025-26 - ZENITH BANK (Sec 194A),Expense:TDS on Interest,1000.00,INR\n'
    '2026-03-31,2526-TDSJ01,2526-TDSJ01,Part I TDS FY 2025-26 - ZENITH BANK (Sec 194A),Income:Interest Income:Interest on FD,9000.00,INR\n'
    '2026-03-31,2526-TDSJ01,2526-TDSJ01,Part I TDS FY 2025-26 - ZENITH BANK (Sec 194A),Income:Interest Income:Interest on Zenith Bank - FD,-10000.00,INR\n'
)


def test_control_a_small_2025_26_statement_gives_exactly_the_same_text(tmp_path):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    out = tmp_path / "out.csv"
    m.run(x, _book(tmp_path / "b.gnucash"), out)
    assert out.read_text(encoding="utf-8").replace("\r\n", "\n") == EXPECTED_2526


# ---- a statement with no entries is "nothing to journal", never "Journals built" ---------

NIL_TEXT = ("**Nothing to journal**: this statement (FY 2025-26) has no TDS, 15G/15H or "
            "TCS entries. No CSV was written. If the PDF does show entries, run 26AS "
            "Convert again and check the workbook.")


def _nil_run(tmp_path):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [], "Part II": [], "Part VI": []})
    book = _book(tmp_path / "b.gnucash")
    out = tmp_path / "out.csv"
    m.run(x, book, out)
    return x, book, out


def _assert_nil_reply(s):
    assert s.startswith(NIL_TEXT)
    for gone in ("Journals built", "NOT CHECKED", "pre-flight", "Entries dated"):
        assert gone not in s                                        # NEGATIVE


def test_an_empty_statement_reads_nothing_to_journal_through_final_summary(tmp_path):
    from agents.skill_26as_journal import tools as T
    _x, book, out = _nil_run(tmp_path)
    assert not out.exists()
    assert json.loads(m.posted_sidecar_path(out).read_text(encoding="utf-8"))["no_entries"] is True
    _assert_nil_reply(T.final_summary(str(out), str(book)))


def test_an_empty_statement_reads_nothing_to_journal_through_agent_run(tmp_path, monkeypatch):
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [], "Part II": [], "Part VI": []})
    res = _run_agent(tmp_path, monkeypatch, x, _book(tmp_path / "b.gnucash"))
    _assert_nil_reply(str(res))
    assert res.withhold_primary is True                              # no download panel


def test_the_s194t_line_is_kept_for_an_empty_statement(tmp_path, monkeypatch):
    from agents.skill_26as_journal import tools as T
    x, book, out = _nil_run(tmp_path)
    reco = m.S194TReco(applicable=True, status="OPEN", message="partner journal not yet posted")
    monkeypatch.setattr(T._BTJ, "reconcile_s194t", lambda *a, **k: reco)
    s = T.final_summary(str(out), str(book), str(x), "Expense:TDS on Partnership")
    assert s.startswith(NIL_TEXT) and "s.194T reconciliation" in s and "OPEN" in s


def test_an_older_sidecar_without_no_entries_behaves_as_before(tmp_path):
    from agents.skill_26as_journal import tools as T
    _x, book, out = _nil_run(tmp_path)
    side = m.posted_sidecar_path(out)
    data = json.loads(side.read_text(encoding="utf-8"))
    data.pop("no_entries")
    side.write_text(json.dumps(data), encoding="utf-8")
    assert "Nothing to journal" not in T.final_summary(str(out), str(book))


def test_control_one_entry_is_not_called_nothing_to_journal(tmp_path):
    from agents.skill_26as_journal import tools as T
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    book = _book(tmp_path / "b.gnucash")
    out = tmp_path / "out.csv"
    m.run(x, book, out)
    s = T.final_summary(str(out), str(book))
    assert "**Journals built**" in s and "Nothing to journal" not in s
    assert json.loads(m.posted_sidecar_path(out).read_text(encoding="utf-8"))["no_entries"] is False


def test_control_nothing_to_import_reply_is_unchanged(tmp_path):
    from agents.skill_26as_journal import tools as T
    x = write_statement(tmp_path / "x.xlsx", {"Part I": [Z1]})
    first = tmp_path / "first.csv"
    m.run(x, _book(tmp_path / "e.gnucash"), first)
    by = {}
    for r in read_csv(first):
        by.setdefault(r["Transaction ID"], []).append((r["Account"], float(r["Amount"])))
    book = _book(tmp_path / "b.gnucash", [("2526-TDSJ01", by["2526-TDSJ01"])])
    out = tmp_path / "out.csv"
    m.run(x, book, out)
    s = T.final_summary(str(out), str(book))
    assert "**Nothing to import**" in s and "Nothing to journal" not in s
    assert "Journals built" not in s

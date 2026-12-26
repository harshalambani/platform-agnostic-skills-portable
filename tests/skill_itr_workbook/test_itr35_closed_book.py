"""
ITR-35: the Advance Tax screen reads a book that was closed on 31 March.

GnuCash's Close Book books each income and expense account against capital on the last day of the
year, so a closed year used to read as zero in "last year's figures" and in "prefill from book".

Synthetic data only: the made-up books of fixture_gen.build_closing_book, written under tmp_path.
FY 2024-25 shows income 5000 (mapped to bank interest) and a cost of 700 (mapped to business
expense); FY 2023-24 shows 1000 and 200. Nothing under the live Data folder is read.
"""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import pytest
import yaml

import fixture_gen as fg  # noqa: E402
import parse_gnucash as pg  # noqa: E402
from test_itr28_last_year_baseline import _itr3  # noqa: E402
from test_itr28_last_year_baseline import _write as _write_json  # noqa: E402
from ui.tabs import advance_tax as ui_mod  # noqa: E402

KEY = "SYN-IND"
PAN = "AAAPA1111A"
FY = "2025-26"        # the estimate year; last year is PRIOR
PRIOR = "2024-25"     # the year that was closed

LEFT_OUT = (
    "The book is closed: 1 year-end closing entry dated 31-03-2025 (GnuCash Close Book) was left out, "
    "so income and expense read as they stood before the close."
)
WARNING = (
    "WARNING: 1 entry dated 31-03-2025 looks like a year-end close typed by hand (an income or expense "
    "account against capital) but carries no GnuCash closing mark, so it was kept. If this is a close, "
    "the figures below read too low or zero: use last year's filed return instead."
)


@pytest.fixture()
def screen(tmp_path, monkeypatch):
    """The screen with one entity, one mapping and no Accounts folder. Returns a function that
    registers a made-up book for both years and gives its path."""
    data_root = tmp_path / "Data"
    (data_root / "itr" / "mappings").mkdir(parents=True)
    (data_root / "itr" / "mappings" / f"{KEY}.mapping.yaml").write_text(yaml.safe_dump([
        {"guid": fg._guid("c-bank"), "path": "Assets/Bank", "tag": "AL_CASH_BANK"},
        {"guid": fg._guid("c-capital"), "path": "Equity/Capital", "tag": "EQUITY_CAPITAL"},
        {"guid": fg._guid("c-fees"), "path": "Income/Fees", "tag": "OS_INTEREST_BANK"},
        {"guid": fg._guid("c-costs"), "path": "Expense/Costs", "tag": "BUS_EXPENSE"},
    ]), encoding="utf-8")
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "PORTABLE_CONFIG_PATH", tmp_path / "no_config.yaml")
    monkeypatch.setattr(ui_mod, "_find_in_upload_folder", lambda raw: Path(raw))
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2026, 12, 18))

    def register(xml: str) -> Path:
        book = tmp_path / "made_up.gnucash"
        book.write_text(xml, encoding="utf-8")
        (data_root / "itr" / "entities.yaml").write_text(yaml.safe_dump({KEY: {
            "name": "Synthetic Individual", "pan": PAN, "status": "Individual", "residency": "Resident",
            "books": {PRIOR: str(book), FY: str(book)},
        }}), encoding="utf-8")
        return book

    return register


def _last_year(return_file=None):
    out = ui_mod._handle_fetch_last_year(return_file, KEY, FY, "new")
    return dict(zip(ui_mod._LY_FIELDS, out[:-1])), out[-1]


def _prefill(fy=PRIOR):
    out = ui_mod._handle_prefill_from_book(fy, "new", "Individual", KEY)
    return dict(zip(ui_mod._FORM_FIELDS[:-len(ui_mod._LY_FIELDS)], out)), out[-1]


READERS = [pytest.param(_last_year, "interest_ly", id="last-year"),
           pytest.param(_prefill, "interest_actual", id="prefill")]


@pytest.mark.parametrize("read, field", READERS)
def test_a_closed_book_gives_the_same_figures_as_the_open_one(screen, read, field):
    screen(fg.build_closing_book(final_close="none"))
    open_values, open_text = read()
    screen(fg.build_closing_book(final_close="marked"))
    closed_values, closed_text = read()
    assert open_values[field] == 5000
    assert closed_values == open_values
    assert LEFT_OUT in closed_text and "WARNING" not in closed_text


@pytest.mark.parametrize("read, field", READERS)
def test_an_open_book_says_nothing_about_a_close(screen, read, field):                            # NEGATIVE
    screen(fg.build_closing_book(final_close="none"))
    _values, text = read()
    assert "The book is closed" not in text and "WARNING" not in text


@pytest.mark.parametrize("read, field", READERS)
def test_a_close_typed_by_hand_is_kept_and_warned_about_first(screen, read, field):
    screen(fg.build_closing_book(final_close="unmarked"))
    values, text = read()
    assert values[field] == 0                                  # kept: an entry is never left out by its shape
    assert text.splitlines()[0] == WARNING
    assert "The book is closed" not in text


@pytest.mark.parametrize("read, field", READERS)
def test_the_year_before_stays_closed(screen, read, field):                                       # NEGATIVE
    screen(fg.build_closing_book(final_close="marked", earlier_close="marked"))
    values, _text = read()
    assert values[field] == 5000                               # not 6000: FY 2023-24 income is not added


@pytest.mark.parametrize("read, field", READERS)
def test_a_real_entry_of_the_shape_of_a_close_is_counted(screen, read, field):
    screen(fg.build_closing_book(final_close="marked"))
    plain, _text = read()
    screen(fg.build_closing_book_with_capital_expense())
    values, text = read()
    cost_field = "remuneration_ly" if read is _last_year else "remuneration_actual"
    assert values[field] == 5000
    assert values[cost_field] == plain[cost_field] - 300
    assert text.splitlines()[0] == WARNING and LEFT_OUT in text


def test_the_prefill_of_a_running_year_is_as_before(screen, monkeypatch):                         # NEGATIVE
    later = fg._gnc_txn(fg._guid("c-t8"), "2025-06-15", "Fees received", [
        fg._gnc_split(fg._guid("c-t8-d"), 900.0, 900.0, fg._guid("c-bank")),
        fg._gnc_split(fg._guid("c-t8-c"), -900.0, -900.0, fg._guid("c-fees")),
    ])
    screen(fg.build_closing_book(final_close="marked").replace("</gnc:book>", later + "</gnc:book>"))
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2025, 12, 18))
    values, text = _prefill(FY)
    assert values["interest_actual"] == 900                    # the close of the year before stays in
    assert "The book is closed" not in text and "WARNING" not in text
    monkeypatch.setattr(ui_mod, "_read_book_before_close",     # the book exactly as it is on disk
                        lambda path, year_key: (pg.parse_book(path), "", ""), raising=False)
    assert _prefill(FY) == (values, text)


@pytest.mark.parametrize("found", [False, True], ids=["uploaded", "found"])
def test_a_return_still_wins_over_a_closed_book(screen, tmp_path, monkeypatch, found):            # NEGATIVE
    screen(fg.build_closing_book(final_close="unmarked"))
    ret = _write_json(tmp_path, _itr3())
    if found:
        import filed_return
        from ui.tabs import _accounts_return
        fr = filed_return.parse_filed_return(ret, KEY)
        hit = _accounts_return.Found("one", fr=fr, path=ret)
        monkeypatch.setattr(_accounts_return, "find_return", lambda *a, **k: hit)
    values, text = _last_year(None if found else str(ret))
    assert values["salary_ly"] == 1_200_000
    assert "The book is closed" not in text and "WARNING" not in text


def test_the_book_file_is_not_changed(screen):                                                    # NEGATIVE
    book = screen(fg.build_closing_book_with_capital_expense())
    before = (hashlib.sha256(book.read_bytes()).hexdigest(), book.stat().st_mtime_ns)
    _last_year()
    _prefill()
    assert (hashlib.sha256(book.read_bytes()).hexdigest(), book.stat().st_mtime_ns) == before

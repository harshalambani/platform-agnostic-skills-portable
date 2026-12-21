"""
tests/skill_itr_workbook/test_itr32_oneoff_items_ui.py -- ITR-32 on the Advance Tax screen: Find one-off
items lists suggestions (nothing ticked), Use ticked as one-off sets each head's one-off box (replace, never
add), ticks are saved per entity and year. Handler level, synthetic books and a synthetic data root.
"""
from __future__ import annotations

from datetime import date

import openpyxl
import pytest
import yaml

import fixture_gen as fg
import oneoff_items as oo
import test_advance_tax_ui as base
from ui.tabs import advance_tax as ui_mod

FY = "2024-25"
ENT = "Synthetic Individual"
G = lambda s: fg._guid(f"SYN-ONEOFF-UI:{s}")  # noqa: E731
TAGS = {"Salary": "SALARY_GROSS", "Interest": "OS_INTEREST_BANK", "Rent": "HP_RENT"}


def _rows():
    sal = [(f"2024-{m:02d}-28", 100000.0) for m in range(4, 13)] + [("2025-01-28", 100000.0),
                                                                    ("2025-02-28", 100000.0)]
    return {"Salary": sal + [("2024-11-28", 300000.0), ("2025-03-20", 500000.0)],
            "Interest": [("2024-08-02", 150000.0)],
            "Rent": [(f"2024-{m:02d}-05", 20000.0) for m in range(4, 13)]}


def _build(tmp_path):
    root = G("Root")
    accounts = [fg._gnc_account(root, "Root Account", "ROOT", None),
                fg._gnc_account(G("Income"), "Income", "INCOME", root),
                fg._gnc_account(G("Bank"), "Bank - SYN001", "ASSET", root)]
    txns, n = [], 0
    for name, rows in _rows().items():
        accounts.append(fg._gnc_account(G(name), name, "INCOME", G("Income")))
        for iso, amount in rows:
            n += 1
            txns.append(fg._gnc_txn(G(f"t{n}"), iso, f"posting {n}", [
                fg._gnc_split(G(f"a{n}"), -amount, -amount, G(name)),
                fg._gnc_split(G(f"b{n}"), amount, amount, G("Bank"))]))
    path = tmp_path / "oneoff.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return path


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    data_root = tmp_path / "Data"
    mdir = data_root / "itr" / "mappings"
    mdir.mkdir(parents=True)
    entries = [{"guid": G(n), "path": f"Income/{n}", "tag": t} for n, t in TAGS.items()]
    (mdir / f"{ENT}.mapping.yaml").write_text(yaml.safe_dump(entries), encoding="utf-8")
    book = _build(tmp_path)
    from ui import _book_registry
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: book)
    outputs = data_root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: outputs / "_staging")
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2025, 3, 31))
    return data_root


def _find(**kw):
    return ui_mod._handle_find_oneoff(ENT, FY, kw.get("multiple", 3.0), kw.get("limit", 100000.0))


def _by_amount(cb):
    return {oo.parse_token(t)["amount"]: t for _l, t in cb["choices"]}


def test_find_lists_the_suggestions_with_nothing_ticked(setup):
    cb, msg, state = _find()
    assert cb["visible"] is True and cb["value"] == []                     # NEGATIVE: nothing pre-ticked
    amounts = sorted(_by_amount(cb))
    assert amounts == [150000.0, 300000.0, 500000.0]                       # two salary one-offs and the interest
    labels = {oo.parse_token(t)["amount"]: lab for lab, t in cb["choices"]}
    assert labels[300000.0] == "2024-11-28 | Income/Salary | Salary | 300,000.00 | 3x usual"
    assert labels[150000.0].endswith("| over limit")
    assert "3 possible one-off item(s)" in msg and state == ui_mod._pair_state(ENT, FY)
    # NEGATIVE: the steady rent and the monthly salary are not listed
    assert not any(oo.parse_token(t)["head"] == "rent" for _l, t in cb["choices"])


def test_find_reads_only_up_to_today(setup, monkeypatch):
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2025, 2, 1))
    cb, msg, _s = _find()
    assert sorted(_by_amount(cb)) == [150000.0, 300000.0]                  # the 20 March bonus is not read
    assert "1 Feb 2025" in msg


def test_find_changes_nothing_on_disk(setup):
    _find()
    assert not (setup / "advance_tax").exists()


def test_use_ticked_sets_the_head_boxes_and_saves_the_ticks(setup):
    cb, _m, state = _find()
    t = _by_amount(cb)
    sal, rem, rent, intr, msg = ui_mod._handle_use_oneoff(ENT, FY, [t[300000.0], t[500000.0], t[150000.0]], state)
    assert sal["value"] == 800000.0 and intr["value"] == 150000.0
    assert "value" not in rem and "value" not in rent                      # heads with no tick are left alone
    assert "Salary 800,000.00" in msg
    saved = oo.load_ticks(ENT, FY, str(setup))
    assert sorted((r["head"], r["amount"]) for r in saved) == [
        ("interest", 150000.0), ("salary", 300000.0), ("salary", 500000.0)]


def test_NEGATIVE_pressing_the_button_twice_does_not_double(setup):
    cb, _m, state = _find()
    ticked = [_by_amount(cb)[300000.0]]
    first = ui_mod._handle_use_oneoff(ENT, FY, ticked, state)
    second = ui_mod._handle_use_oneoff(ENT, FY, ticked, state)
    assert first[0]["value"] == second[0]["value"] == 300000.0


def test_NEGATIVE_a_hand_typed_box_is_not_touched_unless_its_head_is_ticked(setup):
    cb, _m, state = _find()
    out = ui_mod._handle_use_oneoff(ENT, FY, [_by_amount(cb)[150000.0]], state)
    assert "value" in out[3] and all("value" not in o for o in out[:3])    # salary/remuneration/rent: bare update


def test_NEGATIVE_nothing_ticked_changes_no_box(setup):
    cb, _m, state = _find()
    out = ui_mod._handle_use_oneoff(ENT, FY, [], state)
    assert all("value" not in o for o in out[:4]) and "no one-off box was changed" in out[4]


def test_a_rerun_keeps_the_ticks_that_still_match(setup):
    cb, _m, state = _find()
    ticked = [_by_amount(cb)[300000.0]]
    ui_mod._handle_use_oneoff(ENT, FY, ticked, state)
    cb2, msg2, _s = _find()
    assert cb2["value"] == ticked and "1 earlier tick(s) kept" in msg2
    cb3, _m3, _s3 = _find(multiple=2.0, limit=1e9)                          # the same item still found
    assert cb3["value"] == ticked


def test_NEGATIVE_a_tick_for_an_item_that_is_no_longer_found_ticks_nothing(setup):
    cb, _m, state = _find()
    ui_mod._handle_use_oneoff(ENT, FY, [_by_amount(cb)[300000.0]], state)
    cb2, _m2, _s = _find(multiple=100.0, limit=1e9)                         # nothing found now
    assert cb2["visible"] is False and cb2["value"] == []


def test_NEGATIVE_another_entity_or_year_file_is_never_read(setup):
    cb, _m, _s = _find()
    rec = oo.parse_token(_by_amount(cb)[300000.0])
    oo.save_ticks("Other Entity", FY, [rec], str(setup))
    oo.save_ticks(ENT, "2023-24", [rec], str(setup))
    cb2, msg2, _s2 = _find()
    assert cb2["value"] == [] and "earlier tick" not in msg2


@pytest.mark.parametrize("text", ["{broken", "[]"])
def test_NEGATIVE_an_unreadable_ticks_file_ticks_nothing_and_says_so(setup, text):
    d = setup / "advance_tax" / "oneoff"
    d.mkdir(parents=True)
    (d / f"{ENT.casefold()}__{FY}.json").write_text(text, encoding="utf-8")
    cb, msg, _s = _find()
    assert cb["visible"] is True and cb["value"] == []
    assert "could not be read" in msg and "Nothing is ticked" in msg
    assert (d / f"{ENT.casefold()}__{FY}.json").read_text(encoding="utf-8") == text   # left as it was


def test_NEGATIVE_use_without_a_matching_find_changes_nothing(setup):
    cb, _m, state = _find()
    token = _by_amount(cb)[300000.0]
    for found in (None, ui_mod._pair_state("Other Entity", FY), ui_mod._pair_state(ENT, "2023-24")):
        out = ui_mod._handle_use_oneoff(ENT, FY, [token], found)
        assert all("value" not in o for o in out[:4]) and out[4].startswith("Nothing was changed")
    assert not (setup / "advance_tax" / "oneoff").exists()


def test_NEGATIVE_a_forged_token_is_ignored(setup):
    _cb, _m, state = _find()
    out = ui_mod._handle_use_oneoff(ENT, FY, ["2024-11-28|tds|5.00|0|P", "junk"], state)
    assert all("value" not in o for o in out[:4]) and "no one-off box" in out[4]
    assert oo.load_ticks(ENT, FY, str(setup)) == []


def test_find_refuses_bad_settings_and_a_missing_book(setup, monkeypatch):
    cb, msg, state = _find(multiple=0.2)
    assert cb["visible"] is False and msg.startswith("Error:") and state is None
    assert _find(limit=0)[1].startswith("Error:")
    assert ui_mod._handle_find_oneoff("", FY, 3, 1e5)[1].startswith("Error:")
    from ui import _book_registry
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: None)
    cb2, msg2, _s = _find()
    assert cb2["visible"] is False and "No book registered" in msg2


def test_find_before_the_year_starts_says_so(setup, monkeypatch):
    monkeypatch.setattr(ui_mod, "_today", lambda: date(2024, 1, 1))
    cb, msg, state = _find()
    assert cb["visible"] is False and "has not started" in msg and state is None


def _sheet_values(path):
    wb = openpyxl.load_workbook(path)
    return {ws.title: [[c.value for c in row] for row in ws.iter_rows()] for ws in wb}


def test_NEGATIVE_finding_and_not_using_leaves_the_estimate_workbook_the_same(setup):
    values = base._blank_values(as_of="2025-03-30", salary_actual=1700000.0)
    _m1, _d1, p1 = ui_mod._handle_compute(*values)
    before = _sheet_values(p1)                  # read now: the file name is per second
    cb, _m, state = _find()
    ui_mod._handle_use_oneoff(ENT, FY, [], state)                           # find, tick nothing, press
    _m2, _d2, p2 = ui_mod._handle_compute(*values)
    assert _sheet_values(p2) == before


def test_using_a_tick_changes_the_estimate_only_through_the_one_off_box(setup):
    values = base._blank_values(as_of="2025-03-30", salary_actual=1700000.0)
    cb, _m, state = _find()
    out = ui_mod._handle_use_oneoff(ENT, FY, [_by_amount(cb)[300000.0]], state)
    typed = dict(zip(ui_mod._FORM_FIELDS, values))
    typed["salary_one_off"] = out[0]["value"]
    _m1, _d1, p0 = ui_mod._handle_compute(*values)
    s0 = _sheet_values(p0)                      # the file name is per second: read before the next compute
    _m2, _d2, p1 = ui_mod._handle_compute(*(typed[f] for f in ui_mod._FORM_FIELDS))
    s1 = _sheet_values(p1)
    manual = dict(zip(ui_mod._FORM_FIELDS, values))
    manual["salary_one_off"] = 300000.0
    _m3, _d3, p2 = ui_mod._handle_compute(*(manual[f] for f in ui_mod._FORM_FIELDS))
    assert s1 == _sheet_values(p2)                                          # same as typing the amount by hand
    assert s1 != s0


def test_the_screen_has_the_new_controls():
    import inspect
    src = inspect.getsource(ui_mod.render)
    for text in ("One-off items found in the book", "Use ticked as one-off", "Find one-off items",
                 "Outlier multiple", "Large limit"):
        assert text in src

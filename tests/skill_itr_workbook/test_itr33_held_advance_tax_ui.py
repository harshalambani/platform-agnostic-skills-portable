"""
tests/skill_itr_workbook/test_itr33_held_advance_tax_ui.py -- ITR-33 on the Advance Tax screen:
Fill from book brings payments outside an instalment window in HELD and unticked; the Held check
boxes tick them; only ticked ones count in the screen's own paid total. Handler-level, synthetic.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

import fixture_gen as fg
import test_advance_tax_ui as base
from ui.tabs import advance_tax as ui_mod

FY = "2024-25"
ENT = "Synthetic Individual"


def _book(tmp_path):
    g = lambda s: fg._guid(f"SYN-IND:{s}")  # noqa: E731
    root = g("Root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("Expense"), "Expense", "EXPENSE", root),
        fg._gnc_account(g("TDS on Salary"), "TDS on Salary", "ASSET", g("Expense")),
        fg._gnc_account(g("HDFC Bank"), "HDFC Bank - SYN001", "ASSET", root),
    ]

    def pay(seed, iso, value):
        return fg._gnc_txn(g(seed), iso, f"advance tax {seed}", [
            fg._gnc_split(g(seed + "-a"), value, value, g("TDS on Salary")),
            fg._gnc_split(g(seed + "-b"), -value, -value, g("HDFC Bank")),
        ])

    txns = [pay("p1", "2024-06-14", 15000.00), pay("held", "2024-07-22", 5000.00),
            pay("p3", "2025-03-25", 1000.00)]
    path = tmp_path / "held.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return path


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    data_root, _ = base._fill_setup(tmp_path, None, monkeypatch, "ASSET")
    from ui import _book_registry
    book = _book(tmp_path)
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: book)
    outputs = data_root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: outputs / "_staging")
    return data_root


def _upd(u):
    return u if isinstance(u, dict) else {}


def test_fill_holds_the_off_window_payment_and_the_total_leaves_it_out(setup):
    md, _box, state = ui_mod._handle_fill_from_book(ENT, FY)
    assert "1 payment(s) are outside an instalment window" in md and "Save ticks" in md
    assert "2024-07-22 | 5,000.00 | book (held, not counted)" in md
    assert "Total paid: 16,000.00" in md                                  # NEGATIVE: not 21,000
    assert "1 payment(s) fall outside an instalment window and are held" in md
    cb = ui_mod._handle_held_boxes(ENT, FY, state)
    assert cb["visible"] is True and len(cb["choices"]) == 1 and cb["value"] == []
    assert "2024-07-22" in cb["choices"][0][0] and "5,000.00" in cb["choices"][0][0]


def test_saving_the_tick_counts_it_and_shows_it_ticked(setup):
    _md, _box, state = ui_mod._handle_fill_from_book(ENT, FY)
    cb = ui_mod._handle_held_boxes(ENT, FY, state)
    md, _b, _s = ui_mod._handle_save_ticks(ENT, FY, [cb["choices"][0][1]], state)
    assert "Total paid: 21,000.00" in md and "held, ticked" in md and "Ticks saved: 1" in md
    again = ui_mod._handle_held_boxes(ENT, FY, state)
    assert again["value"] == [cb["choices"][0][1]]
    # a re-fill keeps the tick
    md2, _b2, state2 = ui_mod._handle_fill_from_book(ENT, FY)
    assert "1 earlier tick(s) kept" in md2 and "Total paid: 21,000.00" in md2


def test_NEGATIVE_saving_ticks_into_a_list_that_was_not_loaded_writes_nothing(setup):
    _md, _box, state = ui_mod._handle_fill_from_book(ENT, FY)
    token = ui_mod._handle_held_boxes(ENT, FY, state)["choices"][0][1]
    for loaded in (None, ui_mod._pair_state("Other Entity", FY)):
        md, _b, _s = ui_mod._handle_save_ticks(ENT, FY, [token], loaded)
        assert md.startswith("Nothing was saved")
    paid = ui_mod._paid_mod()
    assert paid.confirmed_pairs(paid.load_paid(ENT, FY, data_root=str(setup))) == []


def test_the_held_boxes_are_hidden_when_nothing_is_held_or_the_pair_is_not_loaded(setup):
    assert ui_mod._handle_held_boxes(ENT, FY, None)["visible"] is False
    state = ui_mod._pair_state(ENT, FY)
    assert ui_mod._handle_held_boxes(ENT, FY, state)["visible"] is False        # empty list


def test_compute_counts_only_the_ticked_held_payment(setup):
    ui_mod._handle_fill_from_book(ENT, FY)
    values = base._blank_values(as_of="2025-03-30")
    msg, _d, _p = ui_mod._handle_compute(*values)
    assert "16,000.00 (2 lines)" in msg and "outside an instalment window are held and not counted" in msg
    state = ui_mod._pair_state(ENT, FY)
    token = ui_mod._handle_held_boxes(ENT, FY, state)["choices"][0][1]
    ui_mod._handle_save_ticks(ENT, FY, [token], state)
    msg2, _d2, _p2 = ui_mod._handle_compute(*values)
    assert "21,000.00 (3 lines)" in msg2 and "are held and not counted" not in msg2

"""
tests/skill_itr_workbook/test_advance_tax_ui.py -- Advance Tax Estimator tab
(ui/tabs/advance_tax.py), PR2 (UI) of the 2026-08 advance-tax-estimator work.

Pure-Python against the tab's handler functions -- no browser driven,
mirroring test_itr_entities_ui.py's patch("ui._config.data_root_dir")
pattern. Manual-input mode is the PRIMARY path under test: every gate below
exercises the form with no GnuCash book, no mapping and no entity registry
at all, per the brief ("the tab must be fully usable with no GnuCash book,
no mapping and no registry").

Covers:
  1. Line-format parsers (advance_tax_paid, capital_gains) -- valid, blank,
     malformed, round-trip.
  2. _form_to_input validation (blank entity/fy blocked, bad dates blocked).
  3. Save / load / delete(archive) CRUD against a synthetic Data/advance_tax/.
  4. Annualise leaves dated/undated fields alone appropriately (delegates to
     advance_tax.annualise, exercised end-to-end through the tab handler).
  5. Compute + write workbook end-to-end against the real canonical rules
     (bundling/canonical/itr/rules), fully manual (no book/mapping), and
     that unprojected-head / undated-capital-gain flags surface in the
     status message.

Fully offline; synthetic fixtures only. No access to any Data/ path, any
*.gnucash file outside tests/fixtures, or the live PortableApps store.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = ROOT / "src" / "agents" / "skill_itr_workbook" / "scripts"
AGENT_DIR = ROOT / "src" / "agents" / "skill_itr_workbook"
SRC = ROOT / "src"
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
BS_HTML_FIXTURE = FIXTURES / "syn_ind.html"                        # AY-of "31-03-2025" -> FY 2024-25
FOREIGN_XLSX_FIXTURE = FIXTURES / "syn_indmoney_tax_report.xlsx"   # synthetic, see test_parse_foreign.py


from ui.tabs import advance_tax as ui_mod  # noqa: E402

import advance_tax as adv_script  # noqa: E402  -- same module object ui_mod._adv_mod() returns

YEAR_KEY = "2024-25"


def _blank_values(**overrides) -> tuple:
    """A full _FORM_FIELDS-shaped tuple, valid-manual-entry by default."""
    d = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    d["entity_name"] = "Synthetic Individual"
    d["fy"] = YEAR_KEY
    d.update(overrides)
    return tuple(d[f] for f in ui_mod._FORM_FIELDS)


# ---------------------------------------------------------------------------
# Line-format parsers.
# ---------------------------------------------------------------------------

def test_parse_paid_lines_basic():
    items, errors = ui_mod._parse_paid_lines("2024-09-10 = 25000\n2024-12-12=30000\n\n# comment\n")
    assert errors == []
    assert [a for _, a in items] == [25000.0, 30000.0]


def test_parse_paid_lines_bad_date():
    items, errors = ui_mod._parse_paid_lines("not-a-date = 100")
    assert not items
    assert errors and "date" in errors[0]


def test_parse_paid_lines_bad_amount():
    items, errors = ui_mod._parse_paid_lines("2024-09-10 = not-a-number")
    assert not items
    assert errors and "number" in errors[0]


def test_format_manual_lines_round_trips():
    items, _ = ui_mod._parse_paid_lines("2024-09-10 = 25000\n2024-12-01 = -500")
    lines = [{"date": d.isoformat(), "amount": a, "source": "manual"} for (d, a) in items]
    lines.append({"date": "2024-06-01", "amount": 1.0, "source": "book"})   # never in the editor
    text = ui_mod._format_manual_lines(lines)
    items2, errors = ui_mod._parse_paid_lines(text)
    assert errors == []
    assert items == items2


def test_parse_cg_lines_basic():
    items, errors = ui_mod._parse_cg_lines(
        "150000, LTCG_112A, 2024-11-02, Synthetic sale\n60000, STCG_111A\n"
    )
    assert errors == []
    assert len(items) == 2
    assert items[0].amount == 150000.0
    assert items[0].gain_type == "LTCG_112A"
    assert items[0].note == "Synthetic sale"
    assert items[1].sale_date is None
    assert items[1].undated is True


def test_parse_cg_lines_bad_gain_type():
    items, errors = ui_mod._parse_cg_lines("100, NOT_A_TYPE")
    assert not items
    assert errors and "gain_type" in errors[0]


def test_parse_cg_lines_bad_amount():
    items, errors = ui_mod._parse_cg_lines("not-a-number, OTHER")
    assert not items
    assert errors and "number" in errors[0]


def test_format_cg_lines_round_trips():
    items, _ = ui_mod._parse_cg_lines("150000, LTCG_112A, 2024-11-02, Note here")
    text = ui_mod._format_cg_lines(items)
    items2, errors = ui_mod._parse_cg_lines(text)
    assert errors == []
    assert len(items2) == 1
    assert items2[0].amount == items[0].amount
    assert items2[0].sale_date == items[0].sale_date


# ---------------------------------------------------------------------------
# _form_to_input validation -- manual mode, no book/mapping/registry.
# ---------------------------------------------------------------------------

def test_form_to_input_valid_manual_minimum():
    input_data, errors = ui_mod._form_to_input(*_blank_values())
    assert errors == []
    assert input_data.entity_name == "Synthetic Individual"
    assert input_data.fy == YEAR_KEY
    assert input_data.salary.actual_to_date == 0.0
    assert input_data.salary.one_off == 0.0 and input_data.salary.change == 0.0
    assert input_data.tds.actual_to_date == 0.0


def test_form_to_input_blank_entity_blocked():
    input_data, errors = ui_mod._form_to_input(*_blank_values(entity_name=""))
    assert input_data is None
    assert any("Entity is required" in e for e in errors)


def test_form_to_input_blank_fy_blocked():
    input_data, errors = ui_mod._form_to_input(*_blank_values(fy=""))
    assert input_data is None
    assert any("Financial year" in e for e in errors)


def test_form_to_input_bad_as_of_date_blocked():
    input_data, errors = ui_mod._form_to_input(*_blank_values(as_of="not-a-date"))
    assert input_data is None
    assert any("As of" in e for e in errors)


def test_form_to_input_propagates_cg_parse_errors():
    input_data, errors = ui_mod._form_to_input(*_blank_values(capital_gains_text="also-garbage"))
    assert input_data is None
    assert any("Capital gains" in e for e in errors)


def test_the_form_has_no_paid_text_and_no_blank_remainders_switch():
    for gone in ("advance_tax_paid_text", "blank_remainders", "tds_to_date",
                 "salary_remainder", "rent_remainder"):
        assert gone not in ui_mod._FORM_FIELDS
    for h in ("salary", "remuneration", "rent", "interest", "tds"):
        for box in ("actual", "one_off", "change"):
            assert f"{h}_{box}" in ui_mod._FORM_FIELDS
    assert len(ui_mod._blank_form()) == len(ui_mod._FORM_FIELDS)


def test_form_to_input_full_round_trip_via_input_to_form():
    values = _blank_values(
        salary_actual=500000.0, salary_one_off=40000.0, salary_change=-1500.0,
        remuneration_actual=100000.0,
        tds_actual=20000.0, tds_one_off=2000.0, tds_change=300.0,
        other_sources_other=5000.0, deductions_via=150000.0,
        capital_gains_text="150000, LTCG_112A, 2024-11-02, Note",
    )
    input_data, errors = ui_mod._form_to_input(*values)
    assert errors == []
    form_again = ui_mod._input_to_form(input_data)
    input_data2, errors2 = ui_mod._form_to_input(*form_again)
    assert errors2 == []
    assert input_data2.salary == input_data.salary
    assert input_data2.salary.one_off == 40000.0 and input_data2.salary.change == -1500.0
    assert input_data2.tds.actual_to_date == 20000.0 and input_data2.tds.one_off == 2000.0
    assert input_data2.tds.change == 300.0
    assert input_data2.capital_gains[0].amount == 150000.0


# ---------------------------------------------------------------------------
# Save / load / delete(archive) CRUD.
# ---------------------------------------------------------------------------

def test_save_then_load_round_trips(tmp_path):
    data_root = tmp_path / "Data"
    _write_entities_yaml(data_root, "Synthetic Individual")   # the saved entity is still listed
    with patch("ui._config.data_root_dir", return_value=data_root):
        save_msg = ui_mod._handle_save("SYN-ESTIMATE", *_blank_values(salary_actual=42000.0))
        assert "Saved" in save_msg

        choices = dict(ui_mod._estimate_choices())
        assert "SYN-ESTIMATE" in choices

        loaded = ui_mod._handle_load("SYN-ESTIMATE")
    *form, msg = loaded
    assert "Loaded" in msg
    input_data, errors = ui_mod._form_to_input(*form)
    assert errors == []
    assert input_data.salary.actual_to_date == 42000.0

    saved_file = data_root / "advance_tax" / "SYN-ESTIMATE.json"
    assert saved_file.is_file()


def test_save_blocked_by_validation_errors(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        msg = ui_mod._handle_save("SYN-BAD", *_blank_values(entity_name=""))
    assert "Error" in msg
    assert not (data_root / "advance_tax" / "SYN-BAD.json").exists()


def test_save_blank_name_blocked(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        msg = ui_mod._handle_save("", *_blank_values())
    assert "Error" in msg
    assert not data_root.exists()


def test_load_unknown_name_returns_blank_with_error():
    with patch("ui._config.data_root_dir", return_value=Path("Z:\\does-not-exist")):
        result = ui_mod._handle_load("NOT-A-REAL-ESTIMATE")
    *_form, msg = result
    assert "Error loading" in msg


def test_load_blank_name_returns_blank_form_no_error():
    result = ui_mod._handle_load("")
    *_form, msg = result
    assert "Error" not in msg


def test_delete_archives_not_permanently_deletes(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        ui_mod._handle_save("SYN-DEL", *_blank_values())
        assert (data_root / "advance_tax" / "SYN-DEL.json").is_file()

        msg, _update = ui_mod._handle_delete("SYN-DEL")

    assert "Archived" in msg
    assert not (data_root / "advance_tax" / "SYN-DEL.json").exists()
    archived = list((data_root / "advance_tax" / "_archive").glob("SYN-DEL.json.deleted-*"))
    assert len(archived) == 1


def test_delete_unknown_name_reported_not_found(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        msg, _update = ui_mod._handle_delete("NOT-A-REAL-ESTIMATE")
    assert "No saved estimate" in msg


def test_delete_blank_name_reported(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        msg, _update = ui_mod._handle_delete("")
    assert "Pick a saved estimate" in msg


def test_list_estimates_never_errors_on_missing_dir(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        choices = ui_mod._estimate_choices()
    assert choices == [("(new estimate)", "")]


# ---------------------------------------------------------------------------
# LEG-15 PR 1: three boxes per head, the shared paid list, next instalment,
# saved-file version 2.
# ---------------------------------------------------------------------------

def _patch_config(isolated_data_root, monkeypatch):
    data_root, outputs_dir = isolated_data_root
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs_dir)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: outputs_dir / "_staging")
    return data_root, outputs_dir


def _compute(isolated_data_root, monkeypatch, **overrides):
    _patch_config(isolated_data_root, monkeypatch)
    overrides.setdefault("as_of", "2024-09-15")
    values = _blank_values(**overrides)
    msg, _download, path = ui_mod._handle_compute(*values)
    return values, msg, path


def _sheet_text(path, sheet):
    import openpyxl
    ws = openpyxl.load_workbook(path)[sheet]
    return [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]


def _tree_snapshot(root: Path) -> dict:
    """Every file under root with its bytes and mtime, to prove nothing was written."""
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_the_old_button_and_handler_are_gone():
    assert not hasattr(ui_mod, "_handle_annualise")
    src = Path(ui_mod.__file__).read_text(encoding="utf-8")
    assert "Blank remainders" not in src
    assert "triggers=None" not in src            # no page-load blanking hook any more


def test_compute_shows_the_next_instalment_for_both_regimes(isolated_data_root, monkeypatch):
    values, msg, path = _compute(isolated_data_root, monkeypatch, salary_actual=900000.0)
    assert "Next instalment" in msg
    assert "New regime: **Q2 (by 15 Sep)**" in msg and "Old regime: **Q2 (by 15 Sep)**" in msg
    assert "due so far" in msg and "paid so far" in msg and "to pay" in msg
    text = _sheet_text(path, "Instalments (New)")
    assert "Next instalment" in text and "To pay" in text and "Paid so far (cumulative)" in text


def test_after_15_march_the_screen_and_workbook_say_no_instalment_is_left(isolated_data_root, monkeypatch):
    values, msg, path = _compute(isolated_data_root, monkeypatch, salary_actual=900000.0, as_of="2025-03-20")
    assert msg.count("no instalment left") == 2          # one line per regime
    for sheet in ("Instalments (New)", "Instalments (Old)"):
        assert any("No instalment left" in x for x in _sheet_text(path, sheet))
        assert "To pay" not in _sheet_text(path, sheet)


def test_compute_reads_the_shared_list_and_never_writes_it(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    paid = ui_mod._paid_mod()
    paid.save_manual("Synthetic Individual", YEAR_KEY, [(adv_script.date(2024, 6, 10), 20000.0)],
                     data_root=str(data_root))
    before = _tree_snapshot(data_root / "advance_tax" / "paid")
    values, msg, path = _compute(isolated_data_root, monkeypatch, salary_actual=900000.0)
    assert "Advance tax paid so far, from the shared list for Synthetic Individual FY 2024-25:** 20,000.00 (1 line)" in msg
    assert _tree_snapshot(data_root / "advance_tax" / "paid") == before


def test_compute_with_nothing_in_the_list_does_not_create_it(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    _compute(isolated_data_root, monkeypatch, salary_actual=900000.0)
    assert not (data_root / "advance_tax" / "paid").exists()


def test_compute_stops_when_the_paid_list_cannot_be_used(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    values, msg, path = _compute(isolated_data_root, monkeypatch, entity_name="a/b", salary_actual=1.0)
    assert msg.startswith("Error:") and path == ""
    assert not list(data_root.rglob("*.xlsx"))


def test_save_writes_version_2_and_no_paid_lines(tmp_path):
    import json
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        ui_mod._handle_save("SYN-V2", *_blank_values(salary_actual=42000.0, salary_one_off=1000.0,
                                                      tds_actual=500.0, tds_change=-20.0))
    raw = json.loads((data_root / "advance_tax" / "SYN-V2.json").read_text(encoding="utf-8"))
    assert raw["v"] == 2
    for gone in ("advance_tax_paid", "blank_remainders", "tds_to_date"):
        assert gone not in raw
    assert raw["salary"] == {"actual_to_date": 42000.0, "one_off": 1000.0, "change": 0.0}
    assert raw["tds"] == {"actual_to_date": 500.0, "one_off": 0.0, "change": -20.0}
    assert not (data_root / "advance_tax" / "paid").exists()


def test_a_version_2_file_round_trips_with_the_same_figures_and_is_not_rewritten_on_load(tmp_path):
    data_root = tmp_path / "Data"
    _write_entities_yaml(data_root, "Synthetic Individual")   # the saved entity is still listed
    values = _blank_values(salary_actual=42000.0, salary_one_off=1000.0, salary_change=-250.0,
                           tds_actual=500.0, tds_one_off=50.0, tds_change=-20.0,
                           capital_gains_text="1000, OTHER, 2024-08-01, note")
    with patch("ui._config.data_root_dir", return_value=data_root):
        ui_mod._handle_save("SYN-RT", *values)
        before = _tree_snapshot(data_root)
        *form, msg = ui_mod._handle_load("SYN-RT")
        assert _tree_snapshot(data_root) == before            # Load never writes
    assert "Loaded" in msg
    a, _ = ui_mod._form_to_input(*values)
    b, _ = ui_mod._form_to_input(*form)
    rules_cfg = __import__("rules").load_rules(RULES_DIR, YEAR_KEY)
    ea, eb = adv_script.build_estimate(a, rules_cfg), adv_script.build_estimate(b, rules_cfg)
    assert ea.new_regime.tax_due == eb.new_regime.tax_due
    assert ea.old_regime.tax_liability == eb.old_regime.tax_liability
    assert ea.tds_full_year == eb.tds_full_year


OLD_FORMAT_FILE = {
    "entity_name": "Synthetic Individual", "fy": YEAR_KEY, "regime": "new", "status": "Individual",
    "dob": None, "residency": None, "as_of": "2024-09-15",
    "salary": {"actual_to_date": 200000.0, "projected_remainder": 100000.0},
    "remuneration": {"actual_to_date": 0.0, "projected_remainder": None},
    "rent": {"actual_to_date": 0.0, "projected_remainder": None},
    "interest": {"actual_to_date": 0.0, "projected_remainder": None},
    "other_sources_other": 0.0, "capital_gains": [], "deductions_via": 0.0, "tds_to_date": 5000.0,
    "advance_tax_paid": [["2024-06-10", 20000.0]], "blank_remainders": "flag",
}


def _write_old_file(data_root: Path, name: str, text: str | None = None) -> Path:
    import json
    d = data_root / "advance_tax"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.json"
    p.write_text(text if text is not None else json.dumps(OLD_FORMAT_FILE, indent=2), encoding="utf-8")
    return p


@pytest.mark.parametrize("variant", ["no_v", "v_1", "v_3", "v_text", "not_a_dict"])
def test_an_older_format_file_is_not_opened_not_computed_and_not_touched(tmp_path, variant):
    import json
    data_root = tmp_path / "Data"
    body = dict(OLD_FORMAT_FILE)
    text = {
        "no_v": json.dumps(body, indent=2),
        "v_1": json.dumps({**body, "v": 1}),
        "v_3": json.dumps({**body, "v": 3}),
        "v_text": json.dumps({**body, "v": "2"}),
        "not_a_dict": json.dumps([1, 2, 3]),
    }[variant]
    path = _write_old_file(data_root, "OLD", text)
    before = _tree_snapshot(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        result = ui_mod._handle_load("OLD")
    *form, msg = result
    assert msg == adv_script.OLDER_FORMAT_MESSAGE
    assert "older version" in msg and "enter it again" in msg
    # nothing is filled: every field is "leave as it is", never the old figures or a blank form
    assert len(form) == len(ui_mod._FORM_FIELDS)
    assert all(isinstance(x, dict) and x.get("__type__") == "update" for x in form)
    assert path.read_bytes() == before[str(path.relative_to(data_root))][0]
    assert _tree_snapshot(data_root) == before                # byte-identical, same mtime, nothing new
    assert not (data_root / "advance_tax" / "paid").exists()


def test_an_older_format_file_is_refused_by_the_engine_without_computing(tmp_path):
    _write_old_file(tmp_path / "Data", "OLD")
    with pytest.raises(adv_script.OlderFormatError):
        adv_script.load_estimate("OLD", data_root=tmp_path / "Data")


def test_saving_a_new_estimate_leaves_an_older_file_alone(tmp_path):
    data_root = tmp_path / "Data"
    _write_old_file(data_root, "OLD")
    before = _tree_snapshot(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        ui_mod._handle_save("NEW", *_blank_values())
    after = _tree_snapshot(data_root)
    assert {k: v for k, v in after.items() if "OLD" in k} == {k: v for k, v in before.items() if "OLD" in k}


# --- the paid-list buttons --------------------------------------------------

def _paid_dir(data_root: Path) -> Path:
    return data_root / "advance_tax" / "paid"


def test_show_paid_is_read_only(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, text, _state = ui_mod._handle_show_paid("Synthetic Individual", YEAR_KEY)
    assert "No payments in the list yet" in md
    assert not data_root.exists()


def test_save_manual_replaces_manual_lines_only_and_keeps_book_lines(tmp_path):
    data_root = tmp_path / "Data"
    paid = ui_mod._paid_mod()
    root = str(data_root)
    paid.save_manual("Synthetic Individual", YEAR_KEY, [(adv_script.date(2024, 6, 10), 1.0)], data_root=root)
    paid.fill_from_book("Synthetic Individual", YEAR_KEY, [(adv_script.date(2024, 9, 5), 7000.0)], data_root=root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, text, _state = ui_mod._handle_save_manual(
            "Synthetic Individual", YEAR_KEY, "2024-12-01 = 4000\n2024-06-12 = 2500",
            ui_mod._pair_state("Synthetic Individual", YEAR_KEY))
    lines = paid.load_paid("Synthetic Individual", YEAR_KEY, data_root=root)
    assert [(x["date"], x["amount"], x["source"]) for x in lines] == [
        ("2024-06-12", 2500.0, "manual"), ("2024-09-05", 7000.0, "book"), ("2024-12-01", 4000.0, "manual")]
    assert "Manual payments saved" in md and "Total paid: 13,500.00" in md
    assert text == "2024-06-12 = 2500.0\n2024-12-01 = 4000.0"


def test_save_manual_with_a_bad_line_writes_nothing(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, _text, _state = ui_mod._handle_save_manual(
            "Synthetic Individual", YEAR_KEY, "garbage-line", ui_mod._pair_state("Synthetic Individual", YEAR_KEY))
    assert md.startswith("Error(s)")
    assert not data_root.exists()


@pytest.mark.parametrize("entity", ["../evil", "a/b", "a\\b", "", "   ", "..", ".hidden", "x" * 200, "CON:"])
def test_an_entity_name_that_is_not_a_plain_name_never_writes_anywhere(tmp_path, entity):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, _, _ = ui_mod._handle_save_manual(entity, YEAR_KEY, "2024-06-10 = 100", None)
        md2, _, _ = ui_mod._handle_show_paid(entity, YEAR_KEY)
    assert md.startswith("Error") and md2.startswith("Error")
    assert not list(tmp_path.rglob("*.json"))
    assert not data_root.exists()


def _syn_advance_tax_book(tmp_path, *, account_type: str) -> Path:
    """A synthetic book whose 'TDS on Salary' leaf (a guid the syn_ind HTML fixture and
    mapping already know, retagged here as TAXPAID_ADV) is the advance-tax account: two payments and one
    reversal (a credit) inside FY 2024-25, one payment in the next year."""
    import fixture_gen as fg
    g = lambda s: fg._guid(f"SYN-IND:{s}")  # noqa: E731
    root = g("Root")
    accounts = [
        fg._gnc_account(root, "Root Account", "ROOT", None),
        fg._gnc_account(g("TDS on Salary"), "TDS on Salary", account_type, root),
        fg._gnc_account(g("HDFC Bank"), "HDFC Bank - SYN001", "ASSET", root),
    ]

    def pay(seed, iso, value):
        return fg._gnc_txn(g(seed), iso, f"advance tax {seed}", [
            fg._gnc_split(g(seed + "-a"), value, value, g("TDS on Salary")),
            fg._gnc_split(g(seed + "-b"), -value, -value, g("HDFC Bank")),
        ])

    txns = [
        pay("p1", "2024-06-14", 15000.00),
        pay("p2", "2024-09-14", 20000.00),
        pay("rev", "2024-10-01", -3000.00),        # a credit to the advance-tax account
        pay("next-year", "2025-06-14", 99999.00),   # outside this year
    ]
    path = tmp_path / f"syn_adv_{account_type.lower()}.gnucash"
    path.write_text(fg._gnc_document(accounts, txns), encoding="utf-8")
    return path


def _fill_setup(tmp_path, upload_folder, monkeypatch, account_type="ASSET"):
    import yaml as _yaml
    data_root = tmp_path / "Data"
    mdir = data_root / "itr" / "mappings"
    mdir.mkdir(parents=True)
    entries = _yaml.safe_load((FIXTURES / "syn_ind.mapping.yaml").read_text(encoding="utf-8"))
    for e in entries:
        if e["path"] == "Expense/TDS on Salary":
            e["tag"] = "TAXPAID_ADV"
    (mdir / "Synthetic Individual.mapping.yaml").write_text(_yaml.safe_dump(entries), encoding="utf-8")
    book = _syn_advance_tax_book(tmp_path, account_type=account_type)
    from ui import _book_registry
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: book)
    return data_root, _stage_upload(upload_folder, BS_HTML_FIXTURE)


@pytest.mark.parametrize("account_type", ["ASSET", "EXPENSE"])
def test_fill_from_book_uses_each_splits_own_sign_whatever_the_account_type(
    tmp_path, upload_folder, monkeypatch, account_type,
):
    data_root, bs_raw = _fill_setup(tmp_path, upload_folder, monkeypatch, account_type)
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, text, _state = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
    lines = ui_mod._paid_mod().load_paid("Synthetic Individual", YEAR_KEY, data_root=str(data_root))
    assert [(x["date"], x["amount"], x["source"]) for x in lines] == [
        ("2024-06-14", 15000.0, "book"), ("2024-09-14", 20000.0, "book"), ("2024-10-01", -3000.0, "book")]
    assert "Total paid: 32,000.00" in md           # the reversal takes the total DOWN, never up
    assert "3 line(s) now in the list" in md
    assert text == ""                              # no manual lines


def test_fill_from_book_twice_gives_the_same_list_and_never_touches_manual_lines(
    tmp_path, upload_folder, monkeypatch,
):
    data_root, bs_raw = _fill_setup(tmp_path, upload_folder, monkeypatch)
    paid = ui_mod._paid_mod()
    root = str(data_root)
    paid.save_manual("Synthetic Individual", YEAR_KEY,
                     [(adv_script.date(2024, 6, 14), 15000.0),     # same date and amount as a book entry
                      (adv_script.date(2025, 1, 5), 800.0)], data_root=root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        md1, _, _s1 = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
        first = paid.load_paid("Synthetic Individual", YEAR_KEY, data_root=root)
        md2, _, _s2 = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
        second = paid.load_paid("Synthetic Individual", YEAR_KEY, data_root=root)
    assert first == second
    manual = [(x["date"], x["amount"]) for x in second if x["source"] == "manual"]
    assert manual == [("2024-06-14", 15000.0), ("2025-01-05", 800.0)]
    book = [(x["date"], x["amount"]) for x in second if x["source"] == "book"]
    assert book == [("2024-09-14", 20000.0), ("2024-10-01", -3000.0)]     # the duplicate is not added
    assert "Skipped, because a manual line already has the same date and amount: 2024-06-14 = 15,000.00" in md1
    assert "replacing 2 earlier book line(s)" in md2


def test_fill_from_book_without_a_registered_book_changes_nothing(tmp_path, upload_folder, monkeypatch):
    from ui import _book_registry
    monkeypatch.setattr(_book_registry, "resolve_book", lambda key, fy=None, **kw: None)
    data_root = tmp_path / "Data"
    data_root.mkdir()
    bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, _, _s = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
    assert "No book registered for Synthetic Individual FY 2024-25" in md
    assert not list(data_root.rglob("*.json"))


def test_prefill_never_writes_the_paid_list(tmp_path, upload_folder, monkeypatch):
    data_root, bs_raw = _fill_setup(tmp_path, upload_folder, monkeypatch)
    with patch("ui._config.data_root_dir", return_value=data_root):
        *_form, msg = ui_mod._handle_prefill_from_book(bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual")
    assert "Prefilled from book" in msg
    assert not _paid_dir(data_root).exists()


def test_the_screen_builds_with_the_new_buttons_and_without_the_old_switch():
    import gradio as gr
    with gr.Blocks() as demo:
        ui_mod.render()
    labels = {getattr(b, "value", None) for b in demo.blocks.values() if isinstance(b, gr.Button)}
    assert {"Fill from book", "Save manual payments", "Show paid list", "Prefill from book"} <= labels
    assert not any(isinstance(b, gr.Radio) and "Blank remainders" in (b.label or "") for b in demo.blocks.values())
    loads = [f for f in demo.fns.values()
             if any(getattr(t, "event_name", None) == "load" or t[1] == "load" for t in f.targets)]
    assert not [f for f in loads if f.fn is not None and not f.inputs and len(f.outputs) == 4]


# ---------------------------------------------------------------------------
# Compute + write workbook -- manual mode, no book/mapping, real canonical
# rules (mirrors test_advance_tax.py's own rules fixture).
# ---------------------------------------------------------------------------

@pytest.fixture()
def isolated_data_root(tmp_path):
    data_root = tmp_path / "Data"
    outputs_dir = data_root / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    return data_root, outputs_dir


def test_compute_manual_mode_writes_workbook_and_reports_flags(isolated_data_root, monkeypatch):
    data_root, outputs_dir = isolated_data_root
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs_dir)
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: outputs_dir / "_staging")

    values = _blank_values(
        fy=YEAR_KEY,
        salary_actual=500000.0,
        capital_gains_text="150000, LTCG_112A",  # no sale_date on purpose
    )
    msg, download_update, path_update = ui_mod._handle_compute(*values)

    assert "Done" in msg
    assert "New regime tax liability" in msg
    assert "unprojected heads" not in msg and "Straight-line" not in msg
    assert "undated capital-gains" in msg
    assert "Next instalment" in msg
    assert download_update["interactive"] is True
    # path_update feeds a gr.State, not a gr.Textbox -- _handle_compute
    # returns the raw path string directly (State.postprocess() passes its
    # value through untouched, it does not unwrap a gr.update(...) dict).
    out_path = Path(path_update)
    assert out_path.is_file()
    assert out_path.suffix == ".xlsx"

    served_path = Path(download_update["value"])
    assert served_path.is_file()
    assert served_path.parent == outputs_dir / "_staging"


def test_compute_blocked_on_validation_errors(isolated_data_root, monkeypatch):
    data_root, outputs_dir = isolated_data_root
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs_dir)

    msg, download_update, _path_update = ui_mod._handle_compute(*_blank_values(entity_name=""))
    assert "Error" in msg
    assert download_update["interactive"] is False


def test_compute_unknown_fy_reports_error_not_crash(isolated_data_root, monkeypatch):
    data_root, outputs_dir = isolated_data_root
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: outputs_dir)

    msg, download_update, _path_update = ui_mod._handle_compute(*_blank_values(fy="1999-00"))
    assert "Error" in msg
    assert download_update["interactive"] is False


# ---------------------------------------------------------------------------
# Prefill from book -- optional foreign broker report wiring (2026-08-28).
#
# advance_tax.py::from_book() has accepted foreign_report/
# foreign_dividends_in_book since PR #198, but no caller ever passed them --
# _handle_prefill_from_book() silently omitted included foreign broker
# dividends while the workbook build (agent.py) folded them in. These tests
# cover the closed seam: file upload -> _find_in_upload_folder() resolution
# -> parse-never-raise -> per-AY flag resolution (agent._fy_to_ay) -> the
# kwargs from_book() actually receives -> the status wording shown.
# ---------------------------------------------------------------------------


@pytest.fixture()
def upload_folder(tmp_path, monkeypatch):
    """A fake Gradio managed-upload root. _find_in_upload_folder() walks
    whatever gradio.utils.get_upload_folder() reports, which reads
    GRADIO_TEMP_DIR at call time -- so pointing that env var at an empty
    tmp_path dir gives each test an isolated, trusted upload directory."""
    folder = tmp_path / "gradio_uploads"
    folder.mkdir()
    monkeypatch.setenv("GRADIO_TEMP_DIR", str(folder))
    return folder


def _stage_upload(upload_folder: Path, src: Path) -> str:
    """Copy a fixture into the fake upload folder and return the raw path
    string the handler receives. _find_in_upload_folder() only ever reads
    the basename off this and then walks the trusted folder itself -- it
    never joins the client-echoed path directly (that's the py/path-
    injection fix this PR's upload wiring deliberately follows)."""
    dest = upload_folder / src.name
    shutil.copy(src, dest)
    return str(dest)


def _write_entities_yaml(data_root: Path, entity_key: str, **fields) -> None:
    entities_dir = data_root / "itr"
    entities_dir.mkdir(parents=True, exist_ok=True)
    body = {"name": entity_key, "pan": "ABCDE1234F", "status": "Individual", **fields}
    (entities_dir / "entities.yaml").write_text(
        yaml.safe_dump({entity_key: body}), encoding="utf-8"
    )


class _FromBookSpy:
    """Wraps advance_tax.from_book to record the kwargs it was actually
    called with, while still delegating to the real implementation so the
    handler's return value (and status message) reflect real behaviour."""

    def __init__(self, real):
        self.real = real
        self.kwargs: dict | None = None

    def __call__(self, *args, **kwargs):
        self.kwargs = kwargs
        return self.real(*args, **kwargs)


@pytest.fixture()
def from_book_spy(monkeypatch):
    # advance_tax (imported directly, top of file) and ui_mod._adv_mod()
    # resolve to the same cached sys.modules entry, so patching the
    # attribute here is visible through both import paths.
    spy = _FromBookSpy(adv_script.from_book)
    monkeypatch.setattr(adv_script, "from_book", spy)
    return spy


def _prefill_data_root(tmp_path) -> Path:
    data_root = tmp_path / "Data"
    data_root.mkdir(parents=True, exist_ok=True)
    return data_root


def test_prefill_no_foreign_report_passes_none_and_no_foreign_wording(
    tmp_path, upload_folder, from_book_spy,
):
    data_root = _prefill_data_root(tmp_path)
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
        )
    *_form, msg = result
    assert from_book_spy.kwargs["foreign_report"] is None
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is False
    assert "Prefilled from book" in msg
    assert "foreign" not in msg.lower()


def test_prefill_foreign_report_flag_false_folds_in(tmp_path, upload_folder, from_book_spy):
    data_root = _prefill_data_root(tmp_path)
    _write_entities_yaml(data_root, "Synthetic Individual", foreign_dividends_in_book=False)
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        foreign_raw = _stage_upload(upload_folder, FOREIGN_XLSX_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
            foreign_report=foreign_raw,
        )
    *_form, msg = result
    assert from_book_spy.kwargs["foreign_report"] is not None
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is False
    assert "folded into" in msg
    assert "excluded" not in msg


def test_prefill_foreign_report_flag_true_excludes(tmp_path, upload_folder, from_book_spy):
    data_root = _prefill_data_root(tmp_path)
    _write_entities_yaml(data_root, "Synthetic Individual", foreign_dividends_in_book=True)
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        foreign_raw = _stage_upload(upload_folder, FOREIGN_XLSX_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
            foreign_report=foreign_raw,
        )
    *_form, msg = result
    assert from_book_spy.kwargs["foreign_report"] is not None
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is True
    assert "excluded" in msg
    assert "folded into" not in msg


def test_prefill_per_ay_override_beats_entity_default_true_over_false(
    tmp_path, upload_folder, from_book_spy,
):
    # Entity-level default is False (fold in) but the 2025-26 AY (FY
    # 2024-25's AY via agent._fy_to_ay) override is True (exclude) -- the
    # per-AY entry must win over the entity-level default.
    data_root = _prefill_data_root(tmp_path)
    _write_entities_yaml(
        data_root, "Synthetic Individual",
        foreign_dividends_in_book=False,
        foreign_dividends_in_book_by_ay={"2025-26": True},
    )
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        foreign_raw = _stage_upload(upload_folder, FOREIGN_XLSX_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
            foreign_report=foreign_raw,
        )
    *_form, msg = result
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is True
    assert "excluded" in msg


def test_prefill_per_ay_override_beats_entity_default_false_over_true(
    tmp_path, upload_folder, from_book_spy,
):
    # Mirror of the above in the other direction: entity-level default True
    # (exclude) but the matching AY override is False (fold in).
    data_root = _prefill_data_root(tmp_path)
    _write_entities_yaml(
        data_root, "Synthetic Individual",
        foreign_dividends_in_book=True,
        foreign_dividends_in_book_by_ay={"2025-26": False},
    )
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        foreign_raw = _stage_upload(upload_folder, FOREIGN_XLSX_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
            foreign_report=foreign_raw,
        )
    *_form, msg = result
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is False
    assert "folded into" in msg


def test_prefill_garbage_foreign_file_still_succeeds_error_reported(
    tmp_path, upload_folder, from_book_spy,
):
    data_root = _prefill_data_root(tmp_path)
    garbage = upload_folder / "syn_garbage_foreign.xlsx"
    garbage.write_text("not a real workbook", encoding="utf-8")
    with patch("ui._config.data_root_dir", return_value=data_root):
        bs_raw = _stage_upload(upload_folder, BS_HTML_FIXTURE)
        result = ui_mod._handle_prefill_from_book(
            bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual",
            foreign_report=str(garbage),
        )
    *_form, msg = result
    # The book-figure prefill still succeeds -- nothing raised, the
    # `except Exception` escape hatch was never hit.
    assert "Prefilled from book" in msg
    assert "Error prefilling" not in msg
    assert from_book_spy.kwargs["foreign_report"] is None
    assert from_book_spy.kwargs["foreign_dividends_in_book"] is False
    assert "unreadable" in msg
    assert "foreign dividends not applied" in msg
    # No report was actually parsed, so neither resolution wording appears.
    assert "folded into" not in msg
    assert "excluded" not in msg


# ---------------------------------------------------------------------------
# LEG-15 PR 1, changes after review:
#   (a) the paid box is saved only into the list it was filled for;
#   (b) Compute says whose list it read;
#   (c) Fill from book and Prefill read the exact year's book only.
# Tests marked NEGATIVE assert that the wrong behaviour does not happen.
# ---------------------------------------------------------------------------

ENT_A = "Test Entity A"
ENT_B = "Test Entity B"
FY_X = "2024-25"
FY_Y = "2025-26"


def _seed_two_lists(data_root: Path) -> None:
    paid = ui_mod._paid_mod()
    root = str(data_root)
    paid.save_manual(ENT_A, FY_X, [(adv_script.date(2024, 6, 14), 20000.0)], data_root=root)
    paid.fill_from_book(ENT_A, FY_X, [(adv_script.date(2024, 9, 5), 7000.0)], data_root=root)
    paid.save_manual(ENT_B, FY_X, [(adv_script.date(2024, 7, 1), 5000.0)], data_root=root)
    paid.fill_from_book(ENT_B, FY_X, [(adv_script.date(2024, 9, 6), 1000.0)], data_root=root)
    paid.save_manual(ENT_A, FY_Y, [(adv_script.date(2025, 6, 14), 9000.0)], data_root=root)


def test_a1_negative_save_after_typing_another_entity_or_year_writes_nothing(tmp_path):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        _md, box, state = ui_mod._handle_show_paid(ENT_A, FY_X)
        before = _tree_snapshot(data_root)
        for typed_entity, typed_fy in ((ENT_B, FY_X), (ENT_A, FY_Y), (ENT_B, FY_Y)):
            md, _box, _state = ui_mod._handle_save_manual(typed_entity, typed_fy, box, state)
            assert md.startswith("Nothing was saved")
            assert f"The box holds the list for {ENT_A} FY {FY_X}" in md
            assert f"Show the paid list for {typed_entity} FY {typed_fy} first" in md
            assert _tree_snapshot(data_root) == before         # every list file byte-identical


def test_a1_the_guard_compares_the_stored_key_so_case_and_spaces_do_not_trip_it(tmp_path):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        _md, _box, state = ui_mod._handle_show_paid(ENT_A, FY_X)
        md, _b, _s = ui_mod._handle_save_manual("  test entity a ", FY_X, "2024-06-14 = 21000", state)
    assert md.endswith("Manual payments saved.")
    lines = ui_mod._paid_mod().load_paid(ENT_A, FY_X, data_root=str(data_root))
    assert [(x["amount"], x["source"]) for x in lines] == [(21000.0, "manual"), (7000.0, "book")]


def test_a2_negative_save_with_nothing_loaded_writes_nothing_anywhere(tmp_path):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    before = _tree_snapshot(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, _box, _state = ui_mod._handle_save_manual(ENT_B, FY_X, "2024-07-01 = 1", None)
    assert md.startswith("Nothing was saved") and "has not been loaded yet" in md
    assert _tree_snapshot(data_root) == before
    empty_root = tmp_path / "Empty"
    with patch("ui._config.data_root_dir", return_value=empty_root):
        ui_mod._handle_save_manual(ENT_B, FY_X, "2024-07-01 = 1", None)
    assert not empty_root.exists()


def test_a3_after_a_refresh_to_b_save_writes_bs_manual_lines_only_and_keeps_its_book_lines(tmp_path):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        _md, box, state = ui_mod._handle_show_paid(ENT_A, FY_X)
        a_before = _tree_snapshot(data_root / "advance_tax" / "paid")
        md_b, box_b, state_b = ui_mod._handle_refresh_paid(ENT_B, FY_X, state)
        assert state_b["key"] == ui_mod._paid_mod().paid_key(ENT_B, FY_X)
        assert box_b == "2024-07-01 = 5000.0"                      # B's lines, not A's
        assert ENT_B in md_b
        md, _bx, _st = ui_mod._handle_save_manual(ENT_B, FY_X, "2024-12-01 = 4000", state_b)
    assert md.endswith("Manual payments saved.")
    b_lines = ui_mod._paid_mod().load_paid(ENT_B, FY_X, data_root=str(data_root))
    assert [(x["date"], x["amount"], x["source"]) for x in b_lines] == [
        ("2024-09-06", 1000.0, "book"), ("2024-12-01", 4000.0, "manual")]
    a_key = ui_mod._paid_mod().paid_key(ENT_A, FY_X)
    after = _tree_snapshot(data_root / "advance_tax" / "paid")
    assert {k: v for k, v in after.items() if k.startswith(a_key)} == {k: v for k, v in a_before.items() if k.startswith(a_key)}


@pytest.mark.parametrize("entity, fy", [
    ("", FY_X), ("   ", FY_X), ("../evil", FY_X), ("a/b", FY_X), (ENT_A, ""), (ENT_A, "  "), (ENT_A, "2024"), (ENT_A, "abc"),
])
def test_a4_negative_a_refresh_with_a_blank_or_invalid_name_or_year_clears_everything(tmp_path, entity, fy):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        _md, _box, state = ui_mod._handle_show_paid(ENT_A, FY_X)
        view, box, new_state = ui_mod._handle_refresh_paid(entity, fy, state)
    assert (view, box, new_state) == ("", "", None)              # no old pair's lines left showing


def test_a4_a_refresh_to_the_pair_already_in_the_box_leaves_unsaved_edits_alone(tmp_path):
    data_root = tmp_path / "Data"
    _seed_two_lists(data_root)
    with patch("ui._config.data_root_dir", return_value=data_root):
        _md, _box, state = ui_mod._handle_show_paid(ENT_A, FY_X)
        out = ui_mod._handle_refresh_paid(ENT_A, FY_X, state)
    assert all(isinstance(x, dict) and x.get("__type__") == "update" for x in out)


def test_a4_a_failed_show_clears_the_box_and_the_state(tmp_path):
    data_root = tmp_path / "Data"
    with patch("ui._config.data_root_dir", return_value=data_root):
        view, box, state = ui_mod._handle_show_paid("../evil", FY_X)
    assert view.startswith("Error") and box == "" and state is None


def test_a_every_handler_that_fills_the_box_sets_the_state(tmp_path, upload_folder, monkeypatch):
    data_root, bs_raw = _fill_setup(tmp_path, upload_folder, monkeypatch)
    want = ui_mod._paid_mod().paid_key("Synthetic Individual", YEAR_KEY)
    with patch("ui._config.data_root_dir", return_value=data_root):
        *_x, s_show = ui_mod._handle_show_paid("Synthetic Individual", YEAR_KEY)
        *_x, s_fill = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
        *_x, s_save = ui_mod._handle_save_manual("Synthetic Individual", YEAR_KEY, "2024-12-01 = 1", s_fill)
        *_x, s_loaded = ui_mod._handle_show_paid_if_loaded("Synthetic Individual", YEAR_KEY)
    assert s_show["key"] == s_fill["key"] == s_save["key"] == s_loaded["key"] == want


def test_a_the_screen_wires_input_on_the_entity_and_on_the_year_never_change():
    import gradio as gr
    with gr.Blocks() as demo:
        ui_mod.render()
    cfg = demo.get_config_file()
    drops = {c["id"]: c["props"].get("label") for c in cfg["components"] if c["type"] == "dropdown"}
    ent = [i for i, label in drops.items() if label == "Entity"]
    fy = [i for i, label in drops.items() if label == "Financial year (YYYY-YY)"]
    assert len(ent) == 1 and len(fy) == 1                  # both are drop-downs (UI-57, UI-58)
    events = {(t[0], t[1]) for dep in cfg["dependencies"] for t in dep["targets"]}
    # The entity is a pick, not typing: it fires on the user's own pick only, so Load of a saved
    # estimate (which sets the box from code) does not overwrite that estimate's Status and DOB.
    assert (ent[0], "input") in events
    assert (fy[0], "input") in events                       # a pick reloads the paid list
    for i in (ent[0], fy[0]):
        assert (i, "change") not in events                  # never on every programmatic change
        assert (i, "blur") not in events and (i, "submit") not in events


# --- (b) Compute says whose list it read ------------------------------------

def _compute_with_box(isolated_data_root, monkeypatch, box_text, loaded, **overrides):
    _patch_config(isolated_data_root, monkeypatch)
    overrides.setdefault("as_of", "2024-09-15")
    overrides.setdefault("entity_name", ENT_A)
    values = _blank_values(**overrides)
    msg, _download, _path = ui_mod._handle_compute(*values, box_text, loaded)
    return msg


def test_b1_the_done_line_names_the_entity_year_and_line_count(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    paid = ui_mod._paid_mod()
    paid.save_manual(ENT_A, FY_X, [(adv_script.date(2024, 6, 14), 20000.0)], data_root=str(data_root))
    paid.fill_from_book(ENT_A, FY_X, [(adv_script.date(2024, 9, 5), 10000.0)], data_root=str(data_root))
    msg = _compute_with_box(isolated_data_root, monkeypatch, None, None)
    assert f"Advance tax paid so far, from the shared list for {ENT_A} FY {FY_X}:** 30,000.00 (2 lines)" in msg


def test_b1_negative_an_empty_list_says_none_recorded_and_never_a_bare_zero(isolated_data_root, monkeypatch):
    msg = _compute_with_box(isolated_data_root, monkeypatch, None, None)
    assert f"none recorded for {ENT_A} FY {FY_X}" in msg
    assert "Show paid list" in msg and "Fill from book" in msg
    paid_line = next(x for x in msg.split("\n\n") if x.startswith("**Advance tax paid so far"))
    assert "0.00" not in paid_line


def test_b1_negative_a_mistyped_name_reads_its_own_empty_list_and_says_so(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    ui_mod._paid_mod().save_manual(ENT_A, FY_X, [(adv_script.date(2024, 6, 14), 20000.0)], data_root=str(data_root))
    msg = _compute_with_box(isolated_data_root, monkeypatch, None, None, entity_name="Test Entity AA")
    assert "none recorded for Test Entity AA FY 2024-25" in msg
    assert "20,000.00" not in next(x for x in msg.split("\n\n") if x.startswith("**Advance tax paid so far"))


_UNSAVED = "The paid box has changes that are not saved; this estimate used the saved list."


def test_b2_unsaved_box_edits_give_the_warning_and_an_unchanged_box_gives_none(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    ui_mod._paid_mod().save_manual(ENT_A, FY_X, [(adv_script.date(2024, 6, 14), 20000.0)], data_root=str(data_root))
    state = ui_mod._pair_state(ENT_A, FY_X)
    before = _tree_snapshot(data_root / "advance_tax" / "paid")
    same = _compute_with_box(isolated_data_root, monkeypatch, "2024-06-14 = 20000.0", state)
    assert _UNSAVED not in same
    edited = _compute_with_box(isolated_data_root, monkeypatch, "2024-06-14 = 25000", state)
    assert _UNSAVED in edited
    assert "20,000.00 (1 line)" in edited                         # the saved list was used
    emptied = _compute_with_box(isolated_data_root, monkeypatch, "", state)
    assert _UNSAVED in emptied                                   # lines deleted in the box, not saved
    assert _tree_snapshot(data_root / "advance_tax" / "paid") == before   # Compute never saves


def test_b2_a_box_filled_for_another_pair_gives_the_warning_and_is_not_used(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    paid = ui_mod._paid_mod()
    paid.save_manual(ENT_A, FY_X, [(adv_script.date(2024, 6, 14), 20000.0)], data_root=str(data_root))
    paid.save_manual(ENT_B, FY_X, [(adv_script.date(2024, 7, 1), 5000.0)], data_root=str(data_root))
    before = _tree_snapshot(data_root / "advance_tax" / "paid")
    msg = _compute_with_box(isolated_data_root, monkeypatch, "2024-07-01 = 5000.0", ui_mod._pair_state(ENT_B, FY_X))
    assert _UNSAVED in msg
    assert "20,000.00 (1 line)" in msg and "5,000.00" not in next(
        x for x in msg.split("\n\n") if x.startswith("**Advance tax paid so far"))
    assert _tree_snapshot(data_root / "advance_tax" / "paid") == before


def test_b2_nothing_loaded_and_an_empty_box_gives_no_warning(isolated_data_root, monkeypatch):
    msg = _compute_with_box(isolated_data_root, monkeypatch, "", None)
    assert _UNSAVED not in msg


def test_b_compute_still_works_without_the_two_extra_inputs(isolated_data_root, monkeypatch):
    _patch_config(isolated_data_root, monkeypatch)
    msg, _d, _p = ui_mod._handle_compute(*_blank_values(as_of="2024-09-15"))
    assert "### Done" in msg and _UNSAVED not in msg


# --- (c) exact-year books ---------------------------------------------------

def _registry_setup(tmp_path, upload_folder, books_by_fy: dict | None, legacy: bool = False):
    """Mapping retagged as in _fill_setup, plus a REAL entities.yaml registering the
    synthetic book for the given years (or as the legacy single `book:` entry)."""
    import yaml as _yaml
    data_root = tmp_path / "Data"
    mdir = data_root / "itr" / "mappings"
    mdir.mkdir(parents=True)
    entries = _yaml.safe_load((FIXTURES / "syn_ind.mapping.yaml").read_text(encoding="utf-8"))
    for e in entries:
        if e["path"] == "Expense/TDS on Salary":
            e["tag"] = "TAXPAID_ADV"
    (mdir / "Synthetic Individual.mapping.yaml").write_text(_yaml.safe_dump(entries), encoding="utf-8")
    book = _syn_advance_tax_book(tmp_path, account_type="ASSET")
    if legacy:
        _write_entities_yaml(data_root, "Synthetic Individual", book=str(book))
    else:
        _write_entities_yaml(data_root, "Synthetic Individual", books={fy: str(book) for fy in (books_by_fy or {})})
    return data_root, _stage_upload(upload_folder, BS_HTML_FIXTURE), book


@pytest.fixture()
def parse_spy(monkeypatch):
    """Records every book path handed to the GnuCash parser (and still parses)."""
    import parse_gnucash as pg
    calls: list[str] = []
    real = pg.parse_book

    def spy(path, *a, **k):
        calls.append(str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(pg, "parse_book", spy)
    return calls


@pytest.mark.parametrize("registered, asked", [("2025-26", "2026-27"), ("2025-26", "2024-25")])
def test_c1_c2_negative_fill_with_no_book_for_the_exact_year_writes_nothing_and_never_opens_another_years_book(
    tmp_path, upload_folder, parse_spy, registered, asked,
):
    data_root, bs_raw, _book = _registry_setup(tmp_path, upload_folder, {registered: 1})
    paid = ui_mod._paid_mod()
    root = str(data_root)
    paid.fill_from_book("Synthetic Individual", asked, [(adv_script.date(2024, 9, 5), 7000.0)], data_root=root)
    before = _tree_snapshot(data_root / "advance_tax" / "paid")
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, box, state = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", asked)
    assert md == (f"No book registered for Synthetic Individual FY {asked}, so nothing was filled. "
                  "Register one on the Entities tab, or enter the payments by hand.")
    assert _tree_snapshot(data_root / "advance_tax" / "paid") == before     # book lines left as they were
    assert parse_spy == []                                                 # the other year's book never opened
    assert isinstance(box, dict) and isinstance(state, dict)               # box and state untouched (gr.update)


@pytest.mark.parametrize("registered, asked", [("2024-25", "2025-26"), ("2025-26", "2024-25")])
def test_c1_c2_negative_prefill_takes_no_figures_from_another_years_book(
    tmp_path, upload_folder, parse_spy, from_book_spy, registered, asked,
):
    data_root, bs_raw, _book = _registry_setup(tmp_path, upload_folder, {registered: 1})
    with patch("ui._config.data_root_dir", return_value=data_root):
        *_form, msg = ui_mod._handle_prefill_from_book(
            bs_raw, asked, "new", "Individual", "Synthetic Individual")
    assert from_book_spy.kwargs["book"] is None
    assert parse_spy == []
    assert f"No book registered for Synthetic Individual FY {asked}: book figures were not prefilled." in msg
    assert "Prefilled from book" in msg                                     # the rest of the prefill carries on


def test_c3_with_the_exact_year_registered_fill_and_prefill_read_it_as_before(
    tmp_path, upload_folder, parse_spy, from_book_spy,
):
    data_root, bs_raw, book = _registry_setup(tmp_path, upload_folder, {YEAR_KEY: 1, "2025-26": 1})
    with patch("ui._config.data_root_dir", return_value=data_root):
        md, _box, _state = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
        *_form, msg = ui_mod._handle_prefill_from_book(bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual")
    assert "3 line(s) now in the list" in md and "Total paid: 32,000.00" in md
    assert from_book_spy.kwargs["book"] is not None
    assert "book figures were not prefilled" not in msg
    assert parse_spy and set(parse_spy) == {str(book)}


def test_c4_a_legacy_book_entry_only_is_used_as_resolve_for_ui_gives_it(tmp_path, upload_folder, parse_spy, from_book_spy):
    data_root, bs_raw, book = _registry_setup(tmp_path, upload_folder, None, legacy=True)
    with patch("ui._config.data_root_dir", return_value=data_root):
        from ui.tabs import _entity_book
        assert _entity_book.resolve_for_ui("Synthetic Individual", YEAR_KEY) == str(book)
        md, _box, _state = ui_mod._handle_fill_from_book(bs_raw, "Synthetic Individual", YEAR_KEY)
        *_form, msg = ui_mod._handle_prefill_from_book(bs_raw, YEAR_KEY, "new", "Individual", "Synthetic Individual")
    assert "3 line(s) now in the list" in md
    assert from_book_spy.kwargs["book"] is not None
    assert "book figures were not prefilled" not in msg


def test_c_the_registry_fallback_itself_is_unchanged(tmp_path, upload_folder):
    """resolve_book keeps falling back to another year (other callers rely on it);
    only this tab stopped using the fallback."""
    data_root, _bs, book = _registry_setup(tmp_path, upload_folder, {"2025-26": 1})
    from ui import _book_registry
    with patch("ui._config.data_root_dir", return_value=data_root):
        assert _book_registry.resolve_book("Synthetic Individual", "2026-27") == book


def test_itr24_a_credit_before_any_payment_shows_zero_and_the_warning_on_the_screen(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    ui_mod._paid_mod().save_manual(
        ENT_A, FY_X, [(adv_script.date(2024, 6, 10), -3000.0), (adv_script.date(2024, 10, 10), 10000.0)],
        data_root=str(data_root))
    msg = _compute_with_box(isolated_data_root, monkeypatch, None, None, as_of="2024-06-20")
    assert "Advance-tax entries up to 15 Jun net to a credit of Rs 3,000.00" in msg
    assert "paid so far 0.00" in msg and "paid so far -" not in msg      # NEGATIVE: never a minus figure


def test_itr24_no_credit_warning_when_nothing_nets_to_a_credit(isolated_data_root, monkeypatch):
    data_root, _ = _patch_config(isolated_data_root, monkeypatch)
    ui_mod._paid_mod().save_manual(
        ENT_A, FY_X, [(adv_script.date(2024, 6, 10), 10000.0), (adv_script.date(2024, 6, 12), -10000.0)],
        data_root=str(data_root))
    assert "net to a credit" not in _compute_with_box(isolated_data_root, monkeypatch, None, None)


# ---------------------------------------------------------------------------
# UI-58 follow-up: Load keeps an older saved year; Compute and Save refuse a box on Other.
# ---------------------------------------------------------------------------

OTHER_FY = "Other (type a year)"
FY_I = ui_mod._FORM_FIELDS.index("fy")


def _choice_values(update) -> list:
    return [c[1] if isinstance(c, (tuple, list)) else c for c in update["choices"]]


def _save_and_load(tmp_path, monkeypatch, fy, name="SYN-OLD-YEAR"):
    """Save a synthetic estimate for ``fy`` (saving takes any non-blank, non-Other year), then Load it."""
    data_root = tmp_path / "Data"
    (data_root / "outputs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    _write_entities_yaml(data_root, "Synthetic Individual")      # the entity is listed, so only the year is under test
    assert "Saved" in ui_mod._handle_save(name, *_blank_values(fy=fy))
    *form, msg = ui_mod._handle_load(name)
    return data_root, form, msg


def test_load_of_a_year_outside_the_list_puts_it_in_the_box_and_in_its_choices(tmp_path, monkeypatch):
    _, form, msg = _save_and_load(tmp_path, monkeypatch, "2019-20")
    box = form[FY_I]
    assert box["value"] == "2019-20"
    choices = _choice_values(box)
    assert "2019-20" in choices
    assert choices[-1] == OTHER_FY and choices.count(OTHER_FY) == 1
    assert choices.index("2019-20") == len(choices) - 2          # just before Other, as a typed year is
    assert msg == "Loaded estimate **SYN-OLD-YEAR**."            # no note for a good year


def test_a_year_outside_the_list_is_accepted_by_the_real_box_only_because_load_added_it(tmp_path, monkeypatch):
    import gradio as gr
    from ui.tabs import _year_pick
    _, form, _msg = _save_and_load(tmp_path, monkeypatch, "2019-20")
    # The session's drop-down: built from the base list, which does not hold 2019-20.
    base = gr.Dropdown(choices=_year_pick.source_choices("fy_years"), allow_custom_value=False)
    with pytest.raises(Exception, match="not in the list of choices"):
        base.preprocess("2019-20")
    # After the load's update the box holds the year, so the next Compute / Save gets it.
    updated = gr.Dropdown(choices=_choice_values(form[FY_I]), allow_custom_value=False)
    assert updated.preprocess("2019-20") == "2019-20"


def test_compute_after_loading_a_year_outside_the_list_reads_that_year(tmp_path, monkeypatch):
    data_root, form, _msg = _save_and_load(tmp_path, monkeypatch, "2019-20")
    values = list(form)
    values[FY_I] = form[FY_I]["value"]                           # what the browser sends back
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: data_root / "outputs")
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: data_root / "outputs" / "_staging")
    msg, _download, _path = ui_mod._handle_compute(*values)
    assert "2019-20" in msg and "not in the list of choices" not in msg


def test_load_of_a_year_inside_the_list_changes_nothing_from_before(tmp_path, monkeypatch):
    _, form, msg = _save_and_load(tmp_path, monkeypatch, YEAR_KEY)
    assert form[FY_I] == YEAR_KEY                                # a plain value, not an update
    assert msg == "Loaded estimate **SYN-OLD-YEAR**."
    input_data, errors = ui_mod._form_to_input(*form)
    assert errors == [] and input_data.fy == YEAR_KEY


@pytest.mark.parametrize("stored", ["next year", "2024/25", "FY 2024-25", "2024-26"])
def test_load_of_a_stored_year_that_is_not_yyyy_yy_leaves_the_box_on_other_and_says_so(tmp_path, monkeypatch, stored):
    _, form, msg = _save_and_load(tmp_path, monkeypatch, stored)    # must not raise
    assert form[FY_I] == OTHER_FY
    assert repr(stored) in msg and "Pick a year" in msg
    assert msg.startswith("Loaded estimate **SYN-OLD-YEAR**.")
    # the unknown text is never put in the box
    assert form[FY_I] != stored
    # the rest of the estimate still loads
    assert form[ui_mod._FORM_FIELDS.index("entity_name")] == "Synthetic Individual"


def test_after_such_a_load_compute_and_save_refuse_until_a_year_is_picked(tmp_path, monkeypatch):
    data_root, form, _msg = _save_and_load(tmp_path, monkeypatch, "next year")
    monkeypatch.setattr(ui_mod._config_mod, "output_dir", lambda: data_root / "outputs")
    monkeypatch.setattr(ui_mod._config_mod, "download_staging_dir", lambda: data_root / "outputs" / "_staging")
    before = _tree_snapshot(data_root)
    msg, _d, path = ui_mod._handle_compute(*form)
    assert msg.startswith("Error(s):") and "type the year" in msg and path == ""
    assert "Error(s)" in ui_mod._handle_save("SYN-SECOND", *form)
    assert _tree_snapshot(data_root) == before                   # nothing written
    picked = list(form)
    picked[FY_I] = YEAR_KEY
    input_data, errors = ui_mod._form_to_input(*picked)
    assert errors == [] and input_data.fy == YEAR_KEY


def test_compute_and_save_with_other_picked_write_nothing_and_touch_no_paid_list(isolated_data_root, monkeypatch):
    data_root, _out = _patch_config(isolated_data_root, monkeypatch)
    ui_mod._paid_mod().save_manual("Synthetic Individual", YEAR_KEY, [(adv_script.date(2024, 6, 10), 20000.0)],
                                   data_root=str(data_root))
    before = _tree_snapshot(data_root)
    values = _blank_values(fy=OTHER_FY, salary_actual=900000.0)
    input_data, errors = ui_mod._form_to_input(*values)
    assert input_data is None and any("type the year" in e for e in errors)
    msg, download, path = ui_mod._handle_compute(*values)
    assert msg.startswith("Error(s):") and path == ""
    assert not list(data_root.rglob("*.xlsx"))                   # no workbook built
    save_msg = ui_mod._handle_save("SYN-OTHER", *values)
    assert save_msg.startswith("Error(s):")
    assert not (data_root / "advance_tax" / "SYN-OTHER.json").exists()      # no estimate file written
    assert _tree_snapshot(data_root) == before                   # the paid list and everything else untouched


def test_a_year_typed_under_other_is_not_refused_by_the_new_check():
    input_data, errors = ui_mod._form_to_input(*_blank_values(fy="2030-31"))
    assert errors == [] and input_data.fy == "2030-31"


# ---------------------------------------------------------------------------
# UI-57 + UI-58 together: Load handles an unlisted entity AND an older or odd saved year.
# ---------------------------------------------------------------------------

def _save_unlisted_entity_and_load(tmp_path, monkeypatch, fy):
    data_root = tmp_path / "Data"
    (data_root / "outputs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ui_mod._config_mod, "data_root_dir", lambda: data_root)
    _write_entities_yaml(data_root, "Some Other Entity")        # the estimate's entity is NOT in this list
    assert "Saved" in ui_mod._handle_save("SYN-BOTH", *_blank_values(fy=fy))
    *form, msg = ui_mod._handle_load("SYN-BOTH")
    return form, msg


def test_load_with_an_unlisted_entity_and_an_older_year_handles_both(tmp_path, monkeypatch):
    form, msg = _save_unlisted_entity_and_load(tmp_path, monkeypatch, "2019-20")
    assert form[0] is None                                       # the unknown entity is not put in the box
    assert "'Synthetic Individual'" in msg and "not in the Entities list" in msg
    assert form[FY_I]["value"] == "2019-20" and "2019-20" in _choice_values(form[FY_I])
    assert _choice_values(form[FY_I])[-1] == OTHER_FY
    assert "not a financial year" not in msg                    # a good older year adds no year note


def test_load_with_an_unlisted_entity_and_a_non_yyyy_yy_year_names_both(tmp_path, monkeypatch):
    form, msg = _save_unlisted_entity_and_load(tmp_path, monkeypatch, "next year")
    assert form[0] is None and form[FY_I] == OTHER_FY
    assert "'Synthetic Individual'" in msg and "'next year'" in msg
    assert msg.startswith("Loaded estimate **SYN-BOTH**.")


def test_load_with_a_listed_entity_and_an_in_window_year_still_changes_nothing(tmp_path, monkeypatch):
    _, form, msg = _save_and_load(tmp_path, monkeypatch, YEAR_KEY)
    assert form[0] == "Synthetic Individual" and form[FY_I] == YEAR_KEY
    assert msg == "Loaded estimate **SYN-OLD-YEAR**."

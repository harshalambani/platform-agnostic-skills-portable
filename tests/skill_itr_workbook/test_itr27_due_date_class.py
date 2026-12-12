"""
ITR-27: the return due-date class.

One class per year (non_audit / non_audit_business / audit / transfer_pricing)
picks the s.139(1) furnishing date. The class names are the keys of
common.filing_due_dates in the rules files. An entity with no class resolves
from the old audit_case flags exactly as before. Synthetic entities only; the
rules are the shipped AY2025-26, AY2026-27 and TY2026-27 files plus tiny
in-memory ones.

Year keys here are INCOME years ("2024-25" is the AY2025-26 file); the entity's
per-year maps are keyed one year ahead ("2025-26"), as regime_by_ay is.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
RULES_DIR = ROOT / "bundling" / "canonical" / "itr" / "rules"

import configs  # noqa: E402
import presentation  # noqa: E402
import rules as rules_engine  # noqa: E402
import schedules as sch  # noqa: E402
from ui.tabs import itr_entities as ui_mod  # noqa: E402

FY_AY2526 = "2024-25"     # tax_rules_AY2025-26.yaml
FY_AY2627 = "2025-26"     # tax_rules_AY2026-27.yaml
FY_TY2627 = "2026-27"     # tax_rules_TY2026-27.yaml


@pytest.fixture(scope="module")
def shipped():
    return {fy: rules_engine.load_rules(RULES_DIR, fy) for fy in (FY_AY2526, FY_AY2627, FY_TY2627)}


def _entity(**kw) -> configs.EntityProfile:
    base = dict(key="SYN-X", name="Synthetic", pan="AAAAA0000A", status="Individual")
    base.update(kw)
    return configs.EntityProfile(**base)


def _ay(fy: str) -> str:
    return f"{int(fy[:4]) + 1}-{(int(fy[:4]) + 2) % 100:02d}"


def _due(shipped, fy, entity):
    return sch.resolve_due_date(shipped[fy], fy, due_class=configs.resolve_due_class(entity, _ay(fy)))


# ---------------------------------------------------------------------------
# 1. Old-style entities: the same dates as before, in all three shipped years.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fy,flag,want", [
    (FY_AY2526, False, date(2025, 7, 31)), (FY_AY2526, True, date(2025, 10, 31)),
    (FY_AY2627, False, date(2026, 7, 31)), (FY_AY2627, True, date(2026, 10, 31)),
    (FY_TY2627, False, date(2027, 7, 31)), (FY_TY2627, True, date(2027, 10, 31)),
])
def test_an_old_style_entity_keeps_its_date(shipped, fy, flag, want):
    """REGRESSION PIN: audit_case alone (no class) gives the same date as before."""
    assert sch.resolve_due_date(shipped[fy], fy, audit_case=flag) == want       # the old call
    assert _due(shipped, fy, _entity(audit_case=flag)) == want                  # through the entity
    assert configs.resolve_due_class(_entity(audit_case=flag), _ay(fy)) == ("audit" if flag else "non_audit")


def test_an_old_per_year_flag_still_overrides_the_old_default(shipped):
    e = _entity(audit_case=True, audit_case_by_ay={_ay(FY_AY2627): False})
    assert _due(shipped, FY_AY2627, e) == date(2026, 7, 31)
    assert _due(shipped, FY_TY2627, e) == date(2027, 10, 31)


def test_audit_basis_never_feeds_the_date(shipped):  # NEGATIVE
    e = _entity(audit_case=False, audit_case_basis="partner_of_audited_firm")
    assert configs.resolve_due_class(e, _ay(FY_TY2627)) == "non_audit"
    assert _due(shipped, FY_TY2627, e) == date(2027, 7, 31)


# ---------------------------------------------------------------------------
# 2. The new classes against the rules files.
# ---------------------------------------------------------------------------

def test_non_audit_business_is_31_july_on_the_older_files_and_31_august_from_ty_2026_27(shipped):  # NEGATIVE
    assert sch.resolve_due_date(shipped[FY_AY2627], FY_AY2627, due_class="non_audit_business") == date(2026, 7, 31)
    assert sch.resolve_due_date(shipped[FY_AY2526], FY_AY2526, due_class="non_audit_business") == date(2025, 7, 31)
    assert sch.resolve_due_date(shipped[FY_TY2627], FY_TY2627, due_class="non_audit_business") == date(2027, 8, 31)
    assert sch.resolve_due_date(shipped[FY_AY2627], FY_AY2627, due_class="non_audit_business") != date(2026, 8, 31)


def test_transfer_pricing_without_a_key_falls_back_to_31_october(shipped):  # NEGATIVE
    assert sch.resolve_due_date(shipped[FY_AY2627], FY_AY2627, due_class="transfer_pricing") == date(2026, 10, 31)
    assert sch.resolve_due_date(shipped[FY_TY2627], FY_TY2627, due_class="transfer_pricing") == date(2027, 11, 30)
    no_block = rules_engine.RulesConfig(year_key="2025-26", act="1961", year_label="x", version="t", raw={"common": {}})
    assert sch.resolve_due_date(no_block, "2025-26", due_class="transfer_pricing") == date(2026, 10, 31)
    assert sch.resolve_due_date(no_block, "2025-26", due_class="non_audit_business") == date(2026, 7, 31)
    assert sch.resolve_due_date(None, "2025-26", due_class="non_audit_business") == date(2026, 7, 31)


def test_a_rules_file_date_for_the_class_is_honoured_and_a_malformed_one_falls_back():
    def rc(d):
        return rules_engine.RulesConfig(year_key="2026-27", act="2025", year_label="x", version="t",
                                        raw={"common": {"filing_due_dates": d}})
    assert sch.resolve_due_date(rc({"non_audit_business": "09-15"}), "2026-27", due_class="non_audit_business") == date(2027, 9, 15)
    # a malformed class entry goes to the next class, never to a made-up date
    assert sch.resolve_due_date(rc({"non_audit": "07-31", "non_audit_business": "nope"}), "2026-27",
                                due_class="non_audit_business") == date(2027, 7, 31)


def test_an_unknown_class_is_refused_not_read_as_non_audit():  # NEGATIVE
    with pytest.raises(ValueError):
        sch.resolve_due_date(None, "2025-26", due_class="non_audt")
    with pytest.raises(ValueError):
        configs.check_due_class("Audit")          # tokens are exact


# ---------------------------------------------------------------------------
# 3. Which class an entity resolves to.
# ---------------------------------------------------------------------------

def test_the_new_class_wins_over_the_old_flags():
    e = _entity(audit_case=True, audit_case_by_ay={"2026-27": True}, return_due_class="non_audit")
    assert configs.resolve_due_class(e, "2026-27") == "non_audit"
    e2 = _entity(audit_case=False, return_due_class="audit")
    assert configs.resolve_due_class(e2, "2026-27") == "audit"


def test_the_per_year_class_wins_over_the_default_class():
    e = _entity(return_due_class="audit", return_due_class_by_ay={"2027-28": "non_audit_business"})
    assert configs.resolve_due_class(e, "2027-28") == "non_audit_business"
    assert configs.resolve_due_class(e, "2026-27") == "audit"


def test_a_per_year_class_alone_leaves_other_years_on_the_old_flags():
    e = _entity(audit_case=True, return_due_class_by_ay={"2027-28": "non_audit_business"})
    assert configs.resolve_due_class(e, "2027-28") == "non_audit_business"
    assert configs.resolve_due_class(e, "2026-27") == "audit"


# ---------------------------------------------------------------------------
# 4. Validation: a bad class is rejected, never silently non_audit.
# ---------------------------------------------------------------------------

def _good_fields(**kw):
    f = dict(key="SYN-X", name="Synthetic", pan="AAAAA0000A", status="Individual")
    f.update(kw)
    return f


def test_validation_accepts_each_class_and_blank():
    for c in ("", *configs.DUE_CLASSES):
        assert configs.validate_entity_fields(**_good_fields(return_due_class=c)) == []
    assert configs.validate_entity_fields(**_good_fields(return_due_class_by_ay={"2027-28": "audit"})) == []


@pytest.mark.parametrize("bad", ["non_audt", "AUDIT", "31 Oct", "nonaudit"])
def test_validation_rejects_a_bad_default_class(bad):  # NEGATIVE
    errs = configs.validate_entity_fields(**_good_fields(return_due_class=bad))
    assert errs and "return_due_class" in errs[0]


def test_validation_rejects_a_bad_or_blank_per_year_class():  # NEGATIVE
    assert configs.validate_entity_fields(**_good_fields(return_due_class_by_ay={"2027-28": "x"}))
    assert configs.validate_entity_fields(**_good_fields(return_due_class_by_ay={"2027-28": ""}))
    assert configs.validate_entity_fields(**_good_fields(return_due_class_by_ay={"2027-28": None}))


def _seed(tmp_path: Path, extra: dict | None = None) -> Path:
    data_root = tmp_path / "Data"
    p = data_root / "itr" / "entities.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    base = {"SYN-IND": {"name": "Synthetic Individual", "pan": "AAAAA0000A", "status": "Individual",
                        "residency": "Resident", "default_regime": "new"}}
    base.update(extra or {})
    p.write_text(yaml.safe_dump(base, sort_keys=True), encoding="utf-8")
    return data_root


def _save(**kw):
    """The tab's save with the same positional shape the existing tests use."""
    args = dict(orig_key="SYN-IND", new_key="SYN-IND", name="Synthetic Individual", pan="AAAAA0000A",
                status="Individual", residency="Resident", dob="", doi="", address="", father_name="",
                aadhaar="", business_subtree="", workbook_match="", default_regime="new",
                regime_by_ay_text="", audit_case=False, audit_case_by_ay_text="",
                bf_losses_text="", clubbing_notes_text="")
    args.update(kw)
    return ui_mod._save_entity(**args)


def test_a_bad_class_is_not_saved_and_the_file_is_untouched(tmp_path):  # NEGATIVE
    root = _seed(tmp_path)
    p = root / "itr" / "entities.yaml"
    before = p.read_bytes()
    with patch("ui._config.data_root_dir", return_value=root):
        msg = _save(return_due_class="non_audt")
        msg2 = _save(return_due_class_by_ay_text="2027-28 = bogus")
        msg3 = _save(return_due_class_by_ay_text="2027-28")          # no '='
    for m in (msg, msg2, msg3):
        assert "Not saved" in m
    assert p.read_bytes() == before
    assert not list(p.parent.glob("entities.yaml.bak-*"))


def test_a_valid_class_is_saved_and_read_back(tmp_path):
    root = _seed(tmp_path)
    with patch("ui._config.data_root_dir", return_value=root):
        msg = _save(return_due_class="non_audit_business",
                    return_due_class_by_ay_text="2027-28 = transfer_pricing")
        assert "Saved" in msg
        e = ui_mod._load_entities()["SYN-IND"]
    assert e.return_due_class == "non_audit_business"
    assert e.return_due_class_by_ay == {"2027-28": "transfer_pricing"}
    raw = yaml.safe_load((root / "itr" / "entities.yaml").read_text(encoding="utf-8"))["SYN-IND"]
    assert raw["return_due_class"] == "non_audit_business"


def test_load_entities_refuses_a_hand_edited_bad_class(tmp_path):  # NEGATIVE
    p = tmp_path / "entities.yaml"
    p.write_text(yaml.safe_dump({"SYN-X": {"name": "n", "pan": "AAAAA0000A", "status": "Individual",
                                           "return_due_class": "non_audt"}}), encoding="utf-8")
    with pytest.raises(configs.ConfigValidationError):
        configs.load_entities(p)
    p.write_text(yaml.safe_dump({"SYN-X": {"name": "n", "pan": "AAAAA0000A", "status": "Individual",
                                           "return_due_class_by_ay": {"2027-28": "zzz"}}}), encoding="utf-8")
    with pytest.raises(configs.ConfigValidationError):
        configs.load_entities(p)


# ---------------------------------------------------------------------------
# 5. Round trip: an old file loads and saves without losing or changing a key.
# ---------------------------------------------------------------------------

OLD_BLOCK = {
    "name": "Synthetic Biz", "pan": "AAAAA0000A", "status": "Individual", "residency": "Resident",
    "default_regime": "new", "regime_by_ay": {"2026-27": "old"},
    "audit_case": True, "audit_case_by_ay": {"2025-26": False, "2026-27": True},
    "audit_case_basis": "partner_of_audited_firm",
    "extra_items": {"bf_losses": ["synthetic loss"]},
    "workbook_match": "SynBiz",
}


def test_dump_of_an_old_file_keeps_every_key_and_adds_none(tmp_path):
    p = tmp_path / "entities.yaml"
    p.write_text(yaml.safe_dump({"SYN-BIZ": OLD_BLOCK}), encoding="utf-8")
    ents = configs.load_entities(p)
    again = yaml.safe_load(configs.dump_entities(ents))["SYN-BIZ"]
    assert again == OLD_BLOCK                                         # nothing dropped, nothing altered
    assert "return_due_class" not in again and "return_due_class_by_ay" not in again


def test_saving_an_old_entity_from_the_form_with_no_change_keeps_the_audit_flags(tmp_path):
    root = _seed(tmp_path, {"SYN-BIZ": OLD_BLOCK})
    p = root / "itr" / "entities.yaml"
    with patch("ui._config.data_root_dir", return_value=root):
        form = ui_mod._entity_to_form("SYN-BIZ", ui_mod._load_entities())
        # the form shows the class as unset and no per-year classes
        assert ui_mod._DUE_CLASS_BLANK in form and "" in form
        msg = _save(orig_key="SYN-BIZ", new_key="SYN-BIZ", name="Synthetic Biz",
                    regime_by_ay_text="2026-27 = old", audit_case=True,
                    audit_case_by_ay_text="2025-26 = false\n2026-27 = true",
                    audit_case_basis="partner_of_audited_firm",
                    bf_losses_text="synthetic loss", workbook_match="SynBiz",
                    return_due_class=ui_mod._DUE_CLASS_BLANK, return_due_class_by_ay_text="")
        assert "Saved" in msg
    after = yaml.safe_load(p.read_text(encoding="utf-8"))["SYN-BIZ"]
    assert after == OLD_BLOCK
    assert "return_due_class" not in after and "return_due_class_by_ay" not in after


def test_an_older_caller_that_does_not_pass_the_class_keeps_the_stored_one(tmp_path):
    block = dict(OLD_BLOCK, return_due_class="non_audit_business",
                 return_due_class_by_ay={"2027-28": "audit"})
    root = _seed(tmp_path, {"SYN-BIZ": block})
    with patch("ui._config.data_root_dir", return_value=root):
        msg = _save(orig_key="SYN-BIZ", new_key="SYN-BIZ", name="Synthetic Biz", audit_case=True,
                    audit_case_by_ay_text="2025-26 = false\n2026-27 = true",
                    audit_case_basis="partner_of_audited_firm", regime_by_ay_text="2026-27 = old",
                    bf_losses_text="synthetic loss", workbook_match="SynBiz")
        assert "Saved" in msg
    after = yaml.safe_load((root / "itr" / "entities.yaml").read_text(encoding="utf-8"))["SYN-BIZ"]
    assert after["return_due_class"] == "non_audit_business"
    assert after["return_due_class_by_ay"] == {"2027-28": "audit"}


def test_the_form_shows_the_class_and_its_per_year_overrides(tmp_path):
    root = _seed(tmp_path, {"SYN-BIZ": dict(OLD_BLOCK, return_due_class="audit",
                                            return_due_class_by_ay={"2027-28": "non_audit_business"})})
    with patch("ui._config.data_root_dir", return_value=root):
        form = ui_mod._entity_to_form("SYN-BIZ", ui_mod._load_entities())
    assert form[17] == "audit" and form[18] == "2027-28 = non_audit_business"
    assert ui_mod._entity_to_form("", {})[17] == ui_mod._DUE_CLASS_BLANK


# ---------------------------------------------------------------------------
# 6. 234A starts from the class date; the note names the class used.
# ---------------------------------------------------------------------------

def _i234(rules, due_class, filing, fy=FY_TY2627):
    computation = SimpleNamespace(
        tax_block=SimpleNamespace(tax_liability=100000.0, tax_on_special_rate_income=0.0))
    return sch.build_interest_234(computation, sch.TaxesPaidSchedule(), fy,
                                  filing_date=filing, rules=rules, due_class=due_class)


def test_234a_starts_from_the_class_date(shipped):
    filing = date(2027, 9, 15)
    biz = _i234(shipped[FY_TY2627], "non_audit_business", filing)
    plain = _i234(shipped[FY_TY2627], "non_audit", filing)
    assert biz.due_date == date(2027, 8, 31) and biz.result.s234a.months == 1       # 31 Aug -> 15 Sep
    assert plain.due_date == date(2027, 7, 31) and plain.result.s234a.months == 2   # 31 Jul -> 15 Sep
    assert biz.result.s234a.amount < plain.result.s234a.amount                      # NEGATIVE: not the 31 Jul start
    assert biz.result.s234a.due_date == date(2027, 8, 31)


def test_the_schedule_records_the_class_actually_used(shipped):
    assert _i234(shipped[FY_TY2627], "non_audit_business", None).due_class == "non_audit_business"
    # the AY2026-27 file has no 31 Aug key: the date is 31 Jul, so the class used is non_audit
    older = _i234(shipped[FY_AY2627], "non_audit_business", None, fy=FY_AY2627)
    assert older.due_class == "non_audit" and older.due_date == date(2026, 7, 31)
    assert older.due_date_reason == ""                       # NEGATIVE: no business-class wording on a 31 Jul date
    assert "business" in _i234(shipped[FY_TY2627], "non_audit_business", None).due_date_reason
    assert "transfer" in _i234(shipped[FY_TY2627], "transfer_pricing", None).due_date_reason


def test_an_explicit_due_date_claims_no_class_and_no_reason(shipped):
    computation = SimpleNamespace(
        tax_block=SimpleNamespace(tax_liability=100000.0, tax_on_special_rate_income=0.0))
    got = sch.build_interest_234(computation, sch.TaxesPaidSchedule(), FY_TY2627,
                                 due_date=date(2027, 9, 15), rules=shipped[FY_TY2627],
                                 due_class="audit", audit_case_basis="self_44ab")
    assert got.due_date == date(2027, 9, 15) and got.due_class == "" and got.due_date_reason == ""


def test_the_assumptions_note_names_the_class_used():
    note = presentation._assumption_note(date(2027, 8, 31), "non_audit_business")
    assert "31 August 2027" in note and "Business, not audited" in note
    audit = presentation._assumption_note(date(2027, 10, 31), "audit")
    assert "31 October 2027" in audit and "Audit case" in audit
    assert "Business, not audited" not in audit            # NEGATIVE: each note names its own class only
    assert "class:" not in presentation._assumption_note(date(2027, 7, 31))       # no class given: as before

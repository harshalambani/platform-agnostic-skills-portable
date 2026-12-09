"""
tests/skill_itr_workbook/test_ui57_entity_dropdown.py -- UI-57: the Advance Tax Estimator's
entity box is a drop-down of the entities in Entities (first on the form), not a typed name.

Covers: the entity key as the paid-list key; Status and Date of birth filled from the picked
entity's record and never carried over to the next pick; a name that is not an entity cannot
be submitted; the entity is the first input; the empty-entities state.

Synthetic fixtures only (made-up keys, made-up dates); nothing reads a real Data folder.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import gradio as gr

from ui.tabs import advance_tax as ui_mod

KEY_X = "Syn Entity One"     # a key with spaces and mixed case
KEY_Y = "Syn-Entity_Two"
FY = "2025-26"


def _write_entities(data_root: Path, entities: dict) -> None:
    d = data_root / "itr"
    d.mkdir(parents=True, exist_ok=True)
    (d / "entities.yaml").write_text(yaml.safe_dump(entities), encoding="utf-8")


def _rec(**fields) -> dict:
    return {"name": "Synthetic Person", "pan": "AAAAA0000A", "status": "Individual", **fields}


@pytest.fixture()
def data_root(tmp_path):
    root = tmp_path / "Data"
    root.mkdir()
    with patch("ui._config.data_root_dir", return_value=root):
        yield root


def _build():
    with gr.Blocks() as demo:
        ui_mod.render()
    return demo


def _entity_box(demo):
    boxes = [b for b in demo.blocks.values() if isinstance(b, gr.Dropdown) and b.label == "Entity"]
    assert len(boxes) == 1
    return boxes[0]


# --- the key is the paid-list key ----------------------------------------------------------

def test_a_key_with_spaces_and_mixed_case_round_trips_through_paid_key_and_the_key_pattern(data_root):
    paid = ui_mod._paid_mod()
    key = paid.paid_key(KEY_X, FY)
    assert paid._KEY_RE.match(key)
    assert key == f"{KEY_X.casefold()}__{FY}"
    # the same entity in another case is the same list, and a different entity is not
    assert paid.paid_key(KEY_X.upper(), FY) == key
    assert paid.paid_key(KEY_Y, FY) != key
    # and it really saves and loads under that key
    import datetime
    paid.save_manual(KEY_X, FY, [(datetime.date(2025, 6, 14), 100.0)], data_root=str(data_root))
    assert [x["amount"] for x in paid.load_paid(KEY_X, FY, data_root=str(data_root))] == [100.0]
    assert paid.load_paid(KEY_Y, FY, data_root=str(data_root)) == []


# --- picking an entity fills Status and Date of birth from ITS record ----------------------

def test_picking_an_entity_fills_status_and_dob_from_its_record(data_root):
    _write_entities(data_root, {KEY_X: _rec(status="HUF", dob="1970-02-03")})
    status, dob, note = ui_mod._handle_entity_pick(KEY_X)
    assert (status, dob) == ("HUF", "1970-02-03")
    assert note["value"] == "" and note["visible"] is False


def test_switching_from_x_to_y_never_shows_xs_status_dob_or_paid_list(data_root):
    _write_entities(data_root, {
        KEY_X: _rec(status="HUF", dob="1970-02-03"),
        KEY_Y: _rec(status="Individual"),                  # no date of birth
    })
    import datetime
    paid = ui_mod._paid_mod()
    paid.save_manual(KEY_X, FY, [(datetime.date(2025, 6, 14), 12345.0)], data_root=str(data_root))

    sx, dx, _n = ui_mod._handle_entity_pick(KEY_X)
    _md, _box, state_x = ui_mod._handle_show_paid(KEY_X, FY)
    assert (sx, dx) == ("HUF", "1970-02-03") and "12345" in _box + _md

    sy, dy, note = ui_mod._handle_entity_pick(KEY_Y)
    assert sy == "Individual"
    assert dy == ""                                            # X's date of birth did not carry over
    assert "1970-02-03" not in str(note) and "HUF" not in sy
    # the paid view and box for Y are Y's own (empty), never X's
    md, box, state_y = ui_mod._handle_refresh_paid(KEY_Y, FY, state_x)
    assert "12345" not in md and "12345" not in box
    assert state_y["key"] == paid.paid_key(KEY_Y, FY) != state_x["key"]


def test_an_entity_without_a_dob_or_status_leaves_the_default_and_says_so(data_root):
    rec = _rec()
    rec["status"] = ""                                         # no status
    _write_entities(data_root, {KEY_X: rec})
    status, dob, note = ui_mod._handle_entity_pick(KEY_X)
    assert status == "Individual" and dob == ""
    assert note["visible"] is True
    assert "status" in note["value"] and "date of birth" in note["value"] and KEY_X in note["value"]


def test_an_entity_with_both_fields_gives_no_note_and_clearing_the_pick_resets_the_defaults(data_root):
    _write_entities(data_root, {KEY_X: _rec(status="HUF", dob="1970-02-03")})
    assert ui_mod._handle_entity_pick(KEY_X)[2]["visible"] is False
    status, dob, note = ui_mod._handle_entity_pick(None)       # NEGATIVE: nothing of X is kept
    assert (status, dob) == ("Individual", "")
    assert note["visible"] is False


def test_an_unreadable_entities_file_gives_the_defaults_and_never_raises(data_root):
    (data_root / "itr").mkdir()
    (data_root / "itr" / "entities.yaml").write_text("{not: [valid", encoding="utf-8")
    status, dob, note = ui_mod._handle_entity_pick(KEY_X)
    assert (status, dob) == ("Individual", "") and note["visible"] is True


# --- a name that is not an entity cannot reach the estimator ------------------------------

def test_a_name_not_in_the_entity_list_is_refused_by_the_box_and_a_listed_key_is_accepted(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    box = _entity_box(_build())
    assert box.allow_custom_value is False                     # no "Other / type a name"
    assert box.preprocess(KEY_X) == KEY_X
    for typed in ("Some Other Name", KEY_X.upper(), "../evil", ""):
        if typed == "":
            continue
        with pytest.raises(gr.Error):
            box.preprocess(typed)                              # NEGATIVE: never becomes a key


def test_the_entity_box_offers_exactly_the_entities_and_no_other_entry(data_root):
    _write_entities(data_root, {KEY_X: _rec(), KEY_Y: _rec(status="HUF")})
    box = _entity_box(_build())
    assert sorted(v for _l, v in box.choices) == sorted([KEY_X, KEY_Y])
    assert not [v for _l, v in box.choices if "other" in str(v).lower() or "type" in str(v).lower()]


def test_refresh_keeps_the_pick_only_while_it_is_still_an_entity(data_root):
    _write_entities(data_root, {KEY_X: _rec(), KEY_Y: _rec()})
    box_update, _note = ui_mod._handle_entity_refresh(KEY_X)
    assert box_update["value"] == KEY_X
    _write_entities(data_root, {KEY_Y: _rec()})                # X was deleted on Entities
    box_update, _note = ui_mod._handle_entity_refresh(KEY_X)
    assert box_update["value"] is None                         # NEGATIVE: a removed entity is not kept


# --- the entity is the first input ---------------------------------------------------------

def test_the_entity_is_the_first_input_of_the_form_and_precedes_year_and_status(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    assert ui_mod._FORM_FIELDS[0] == "entity_name"
    demo = _build()
    box = _entity_box(demo)
    order = {getattr(b, "label", None): b._id for b in demo.blocks.values() if getattr(b, "label", None)}
    assert box._id < order["Financial year (YYYY-YY)"] < order["Status"] < order["Date of birth (YYYY-MM-DD, optional)"]
    # every whole-form handler (Compute, Save) takes the form fields in _FORM_FIELDS order, so
    # the entity is the first of them (Save has its "Save as" name box before the form)
    cfg = demo.get_config_file()
    whole_form = [d for d in cfg["dependencies"] if len(d["inputs"]) > 20]
    assert len(whole_form) >= 2
    for d in whole_form:
        assert box._id in d["inputs"][:2]
        assert d["inputs"].index(box._id) == min(d["inputs"].index(box._id), 1)
    # NEGATIVE: there is no free-text "Entity name" box any more
    assert not [b for b in demo.blocks.values() if getattr(b, "label", None) == "Entity name"]


# --- no entities -----------------------------------------------------------------------

def _notes(demo):
    return [b for b in demo.blocks.values() if isinstance(b, gr.Markdown) and "Entities" in str(b.value)
            and "No entities are defined yet" in str(b.value)]


def test_with_no_entities_the_form_says_so_and_points_to_entities(data_root):
    demo = _build()                                            # no entities.yaml at all
    notes = _notes(demo)
    assert len(notes) == 1 and notes[0].visible is True
    assert "**Entities** tab" in notes[0].value
    box_update, note = ui_mod._handle_entity_refresh(None)
    assert box_update["choices"] == [] and note["visible"] is True and "Entities" in note["value"]


def test_with_entities_the_empty_message_is_hidden(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    assert all(n.visible is False for n in _notes(_build()))   # NEGATIVE: not shown when there are entities
    _box, note = ui_mod._handle_entity_refresh(None)
    assert note["visible"] is False


def test_nothing_is_picked_to_start_with_so_no_entity_is_used_silently(data_root):
    _write_entities(data_root, {KEY_X: _rec(), KEY_Y: _rec()})
    assert _entity_box(_build()).value is None
    input_data, errors = ui_mod._form_to_input(*ui_mod._blank_form())
    assert input_data is None and any("Entity is required" in e for e in errors)


# --- Load of an estimate whose entity is no longer in the list -------------------------------

def _values(entity: str) -> tuple:
    d = dict(zip(ui_mod._FORM_FIELDS, ui_mod._blank_form()))
    d["entity_name"] = entity
    d["fy"] = FY
    return tuple(d[f] for f in ui_mod._FORM_FIELDS)


def test_loading_an_estimate_with_an_unlisted_entity_leaves_the_box_empty_and_names_it(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    ui_mod._handle_save("SYN-GONE", *_values("Syn Gone Entity"))   # saved while it existed
    *form, msg = ui_mod._handle_load("SYN-GONE")                    # must not raise
    assert form[0] is None                                          # never put into the box
    assert "Syn Gone Entity" in msg and "pick one from the list" in msg
    assert form[ui_mod._FORM_FIELDS.index("fy")] == FY             # the rest of the estimate loaded


def test_the_unlisted_entity_value_is_never_accepted_by_the_box(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    ui_mod._handle_save("SYN-GONE", *_values("Syn Gone Entity"))
    *form, _msg = ui_mod._handle_load("SYN-GONE")
    assert all(v != "Syn Gone Entity" for v in form[:1])


def test_no_paid_list_is_read_or_written_for_an_unlisted_entity_after_load(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    ui_mod._handle_save("SYN-GONE", *_values("Syn Gone Entity"))
    *form, _msg = ui_mod._handle_load("SYN-GONE")
    paid = ui_mod._paid_mod()
    with patch.object(paid, "load_paid") as lp, patch.object(paid, "save_paid", create=True) as sp:
        out = ui_mod._handle_show_paid_if_loaded(form[0], form[ui_mod._FORM_FIELDS.index("fy")])
    assert out == ui_mod._PAID_UNCHANGED
    lp.assert_not_called()
    sp.assert_not_called()
    assert not list((data_root).rglob("*syn gone*"))


def test_a_pick_after_an_unlisted_load_behaves_normally(data_root):
    _write_entities(data_root, {KEY_X: _rec(dob="1980-01-02")})
    ui_mod._handle_save("SYN-GONE", *_values("Syn Gone Entity"))
    ui_mod._handle_load("SYN-GONE")
    status, dob, _note = ui_mod._handle_entity_pick(KEY_X)
    assert status == "Individual" and dob == "1980-01-02"


def test_loading_an_estimate_with_a_listed_entity_keeps_the_entity_and_adds_no_note(data_root):
    _write_entities(data_root, {KEY_X: _rec()})
    ui_mod._handle_save("SYN-OK", *_values(KEY_X))
    *form, msg = ui_mod._handle_load("SYN-OK")
    assert form[0] == KEY_X
    assert msg == "Loaded estimate **SYN-OK**."

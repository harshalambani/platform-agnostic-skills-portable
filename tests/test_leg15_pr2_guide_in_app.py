"""LEG-15 PR 2: the Advance Tax guide inside the app.

One source file (docs/guides/Advance-Tax-Guide.md) feeds the collapsed "How to use" panel
at the top of the Advance Tax tab and a page in the Help tab. The frozen app reads it from
the bundle (_MEIPASS/docs/guides), so bundling/paskills.spec must ship it.

Tests marked NEGATIVE assert that the wrong behaviour does not happen. No user data.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import gradio as gr
import pytest

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "bundling" / "paskills.spec"
GUIDE = ROOT / "docs" / "guides" / "Advance-Tax-Guide.md"

from ui import _help, _tabspec, webui  # noqa: E402
from ui.tabs import advance_tax  # noqa: E402

GUIDE_NAME = "Advance-Tax-Guide.md"
PAGE_NAME = "guide_advance_tax"
PAGE_LABEL = "GnuCash > ITR > Advance Tax"


@pytest.fixture(scope="module")
def skills_all():
    return webui._discover_skills()


@pytest.fixture(scope="module")
def all_entries(skills_all):
    return webui.help_page_order(skills_all)


# --- the loader --------------------------------------------------------------

def test_from_source_the_guide_is_read_from_docs_guides(monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert _help.guides_dir() == ROOT / "docs" / "guides"
    assert _help.load_guide(GUIDE_NAME) == GUIDE.read_text(encoding="utf-8")


def test_a_frozen_app_reads_the_guide_from_meipass(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    (bundle / "docs" / "guides").mkdir(parents=True)
    (bundle / "docs" / "guides" / GUIDE_NAME).write_text("# From the bundle\n", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert _help.guides_dir() == bundle / "docs" / "guides"
    assert _help.load_guide(GUIDE_NAME) == "# From the bundle\n"
    assert _help.load_guide(GUIDE_NAME) != GUIDE.read_text(encoding="utf-8")   # NEGATIVE: not the repo copy


def test_a_missing_guide_file_gives_a_visible_line_naming_it(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "empty"), raising=False)
    text = _help.load_guide(GUIDE_NAME)
    assert GUIDE_NAME in text and "not found" in text   # NEGATIVE: never a blank panel
    assert text.strip()


def test_an_unreadable_guide_file_also_gives_the_visible_line(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    (bundle / "docs" / "guides").mkdir(parents=True)
    (bundle / "docs" / "guides" / GUIDE_NAME).write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert GUIDE_NAME in _help.load_guide(GUIDE_NAME)


# --- the spec ships the file --------------------------------------------------

_SPEC_LINE = re.compile(
    r'^\s*\(str\(PROJECT_ROOT\s*/\s*"docs"\s*/\s*"guides"\s*/\s*"Advance-Tax-Guide\.md"\),\s*"docs/guides"\),',
    re.M,
)


def test_the_spec_ships_the_guide_to_docs_guides():
    assert _SPEC_LINE.search(SPEC.read_text(encoding="utf-8"))


def test_the_spec_check_fails_if_the_line_is_dropped():
    # NEGATIVE: the same check on the spec with that line removed finds nothing.
    text = SPEC.read_text(encoding="utf-8")
    dropped = "\n".join(line for line in text.splitlines() if "Advance-Tax-Guide.md" not in line)
    assert not _SPEC_LINE.search(dropped)


def test_the_guide_line_sits_inside_the_datas_list():
    text = SPEC.read_text(encoding="utf-8")
    start = text.index("datas = [")
    end = text.index("\n]", start)
    assert "Advance-Tax-Guide.md" in text[start:end]


# --- the Advance Tax tab ------------------------------------------------------

def _blocks_of(render):
    with gr.Blocks() as demo:
        render()
    return list(demo.blocks.values())


def _advance_tax_blocks():
    """The tab as the app draws it: inside its own gr.Tab, which is the container_tab."""
    def render():
        with gr.Tab("Advance Tax") as tab:
            advance_tax.render(container_tab=tab)
    blocks = _blocks_of(render)
    return blocks[1:]            # drop the Tab itself; the tab's own content follows


def test_the_advance_tax_tab_opens_with_a_closed_how_to_use_panel_holding_the_guide():
    blocks = _advance_tax_blocks()
    first = blocks[0]
    assert isinstance(first, gr.Accordion)
    assert first.label == "How to use"
    assert first.open is False                          # NEGATIVE: not open by default
    body = blocks[1]
    assert isinstance(body, gr.Markdown)
    assert body.value.strip() == GUIDE.read_text(encoding="utf-8").strip()
    # the tab's own heading comes after the panel
    heading = next(b for b in blocks[2:] if isinstance(b, gr.Markdown))
    assert "Advance Tax Estimator" in heading.value


def test_the_panel_shows_the_not_found_line_when_the_file_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(_help, "guides_dir", lambda: tmp_path / "empty")
    blocks = _advance_tax_blocks()
    assert GUIDE_NAME in blocks[1].value and "not found" in blocks[1].value


# --- the Help tab --------------------------------------------------------------

def test_the_help_tab_has_the_advance_tax_page_between_the_itr_skills_in_tab_order(all_entries):
    labels = [label for label, _ in all_entries]
    i = labels.index(PAGE_LABEL)
    assert labels[i - 1] == "GnuCash > ITR > ITR Workbook"
    assert labels[i + 1] == "GnuCash > ITR > AIS Reconcile"
    page = all_entries[i][1]
    assert isinstance(page, _help.GuidePage) and page.name == PAGE_NAME


def test_the_advance_tax_page_renders_the_guide(all_entries):
    md, html = _help.help_page(all_entries, PAGE_NAME)
    assert md == GUIDE.read_text(encoding="utf-8")
    assert html == ""


def test_the_page_label_is_the_real_tab_path(skills_all):
    # The screen is drawn as GnuCash > ITR > Advance Tax (webui.build_app): label the page the same.
    # DBT-02: the tab label now comes from the tab spec (ui/_tabspec.py), under GnuCash > ITR.
    src = (ROOT / "ui" / "webui.py").read_text(encoding="utf-8")
    assert _spec_draws_advance_tax(_tabspec.group("ITR").screens)
    assert 'label="GnuCash > ITR > Advance Tax"' in src


def _spec_draws_advance_tax(screens):
    return any(sc.label == "Advance Tax" and sc.key == "advance_tax" for sc in screens)


def test_a_spec_without_the_advance_tax_label_is_caught():  # NEGATIVE
    screens = _tabspec.group("ITR").screens
    assert not _spec_draws_advance_tax(tuple(sc for sc in screens if sc.label != "Advance Tax"))
    assert not _spec_draws_advance_tax(tuple(
        _tabspec.Screen("Advance tax", sc.key) for sc in screens))


def test_every_other_help_page_is_unchanged(skills_all, all_entries):
    # NEGATIVE: apart from the one guide page, the labels and order are what app_tab_order gives.
    visible = [s for s in skills_all if not s.hidden]
    helped = lambda s: bool(s.help and not s.help.is_empty())  # noqa: E731
    expect = [(" > ".join(p), s.name) for s, p in webui.app_tab_order(visible) if helped(s)]
    got = [(label, s.name) for label, s in all_entries
           if not isinstance(s, _help.GuidePage) and not s.hidden]
    assert got == expect
    assert sum(1 for _, s in all_entries if isinstance(s, _help.GuidePage)) == 1


def test_each_skill_page_still_renders_its_own_help(all_entries):
    for _label, s in all_entries:
        if isinstance(s, _help.GuidePage):
            continue
        assert _help.help_page(all_entries, s.name) == (_help._markdown_body(s), _help._outputs_html(s))


def test_the_help_tab_dropdown_lists_the_page_and_opens_on_the_first_skill(all_entries):
    blocks = _blocks_of(lambda: _help.render_help_tab(all_entries))
    dd = next(b for b in blocks if isinstance(b, gr.Dropdown))
    values = [v for _l, v in dd.choices]
    assert PAGE_NAME in values
    assert (PAGE_LABEL, PAGE_NAME) in [(l, v) for l, v in dd.choices]
    assert dd.value == values[0] != PAGE_NAME


def test_a_guide_page_is_kept_even_though_it_has_no_help_block():
    page = _help.GuidePage("g", "L", GUIDE_NAME)
    assert _help.help_entries([("L", page)]) == [("L", page)]


# --- no fake skill ---------------------------------------------------------------

def test_the_registry_holds_no_advance_tax_skill(skills_all):
    # NEGATIVE: the page is a guide file, not a SkillInfo.
    assert not [s for s in skills_all
                if "advance" in s.name.lower() or "advance" in s.display_name.lower()]
    assert all(s.name != PAGE_NAME for s in skills_all)


# --- the guide matches the screen ---------------------------------------------------

def test_the_guide_names_only_controls_the_screen_has():
    guide = GUIDE.read_text(encoding="utf-8")
    src = (ROOT / "ui" / "tabs" / "advance_tax.py").read_text(encoding="utf-8")
    for label in ("Saved estimate", "Refresh", "Load", "Show paid list", "Save manual payments",
                  "Fill from book", "Prefill from book", "Save estimate", "Delete (archive)",
                  "Compute + build workbook", "Download workbook", "Open output folder",
                  "Entity", "Financial year (YYYY-YY)", "As of (YYYY-MM-DD)",
                  "Save as"):
        assert label in guide, label
        assert label in src, label
    # ITR-30: the export box is gone from the screen, so the guide must not name it either.
    assert "Balance sheet HTML export" not in guide and "Balance sheet HTML export" not in src


def test_the_saved_list_sentence_says_which_list_changes_and_when_the_view_reloads():
    guide = " ".join(GUIDE.read_text(encoding="utf-8").split())
    assert "The saved list changes only when you press **Save manual payments** or **Fill from book**" in guide
    assert "the **Entity** (when you pick one) or picking a **Financial year**" in guide
    # NEGATIVE: the old wording, which was wrong about the view, is gone.
    assert "It changes only when you press one of its buttons" not in guide


def test_the_unsaved_box_message_in_the_guide_is_the_one_the_screen_shows():
    guide = " ".join(GUIDE.read_text(encoding="utf-8").split())
    src = (ROOT / "ui" / "tabs" / "advance_tax.py").read_text(encoding="utf-8")
    msg = "The paid box has changes that are not saved; this estimate used the saved list."
    assert msg in guide and msg in src

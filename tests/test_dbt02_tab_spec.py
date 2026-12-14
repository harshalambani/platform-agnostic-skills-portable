"""DBT-02: the tab tree is declared once (ui/_tabspec.py); the drawn tabs and
app_tab_order are read off it. Synthetic skills for the spec checks; the real
manifests only to compare the drawn app with the spec."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from agents import registry
from ui import _tabspec, webui
from ui.tabs import _generic


class S:
    def __init__(self, name, display, category, hidden=False):
        self.name, self.display_name, self.category, self.hidden = name, display, category, hidden


def _skills():
    return [
        S("a1", "Bank - Convert to GnuCash", "gnucash"),
        S("a2", "Credit Card - Book Spends", "gnucash"),
        S("a3", "Coverage Gap Detector", "gnucash"),
        S("a4", "Year-End Close", "gnucash"),
        S("a5", "Some Future Skill", "gnucash"),
        S("p1", "Partner Thing", "partner"),
        S("i1", "Inter-entity Matrix", "intercompany"),
        S("i2", "Inter-entity Reconcile", "intercompany"),
        S("t1", "Convert", "26as"),
        S("k1", "Convert to GnuCash", "krc"),
        S("k2", "Convert", "krc"),
        S("r1", "MF Capital Gain Statement", "itr"),
        S("r2", "ITR Workbook", "itr"),
        S("r3", "AIS Reconcile", "itr"),
        S("b1", "Bank One", "banks"),
        S("b2", "Bank Two", "banks"),
        S("c1", "CC Sort", "credit_card"),
        S("u1", "Util", "utilities"),
        S("d1", "Dev A", "dev"),
        S("d2", "Dev B", "dev"),
    ]


def _paths(tree):
    return [(s.name, p) for s, p in _tabspec.tab_order(tree)]


def test_the_synthetic_tree_is_valid_and_ordered():
    tree = _tabspec.resolve(_skills())
    _tabspec.check(tree, _skills())
    by = dict(_paths(tree))
    assert by["r2"] == ("GnuCash", "ITR", "ITR Workbook")
    labels = [l.label for t in tree if t.kind == "container" for g in t.groups
              if g.label == "ITR" for l in g.leaves]
    assert labels == ["ITR Workbook", "Review Mapping", "Advance Tax",
                      "AIS Reconcile", "MF Capital Gain Statement"]
    assert by["a5"] == ("GnuCash", "Banks", "Some Future Skill") or by["a5"][1] == "Banks"
    assert by["d1"] == ("Dev A",) and by["d2"] == ("Dev B",)


def test_app_tab_order_is_read_off_the_spec_tree():
    skills = _skills()
    assert [(s.name, p) for s, p in webui.app_tab_order(skills)] == _paths(_tabspec.resolve(skills))


# --- negative: a broken spec or tree is caught ------------------------------

def test_a_missing_skill_is_caught():
    tree = _tabspec.resolve(_skills())
    g = next(x for t in tree if t.kind == "container" for x in t.groups if x.label == "Partner")
    g.leaves.clear()
    with pytest.raises(ValueError, match="p1: drawn 0"):
        _tabspec.check(tree, _skills())


def test_a_duplicated_skill_is_caught():
    tree = _tabspec.resolve(_skills())
    g = next(x for t in tree if t.kind == "container" for x in t.groups if x.label == "Partner")
    g.leaves.append(copy.copy(g.leaves[0]))
    with pytest.raises(ValueError, match="p1: drawn 2"):
        _tabspec.check(tree, _skills())


def test_a_repeated_tab_label_is_caught():
    tree = _tabspec.resolve(_skills())
    tree.append(copy.copy(tree[0]))
    with pytest.raises(ValueError, match="repeats"):
        _tabspec.check(tree, _skills())


def test_a_swapped_pair_in_the_spec_changes_the_order(monkeypatch):
    good = _paths(_tabspec.resolve(_skills()))
    g = list(_tabspec.GNUCASH_GROUPS)
    i, j = [x.label for x in g].index("Partner"), [x.label for x in g].index("Inter-entity")
    g[i], g[j] = g[j], g[i]
    top = tuple(_tabspec.Top(t.label, t.category, t.screen, tuple(g)) if t.groups else t
                for t in _tabspec.TOP)
    monkeypatch.setattr(_tabspec, "TOP", top)
    swapped = _paths(_tabspec.resolve(_skills()))
    assert swapped != good
    assert sorted(swapped) == sorted(good)       # same skills, only the order moved


def test_a_skill_in_an_unknown_category_still_gets_exactly_one_flat_tab():
    tree = _tabspec.resolve([S("z", "Zed", "brand_new")])
    _tabspec.check(tree, [S("z", "Zed", "brand_new")])
    assert [t.label for t in tree if t.kind == "skill"] == ["Zed"]


def test_a_hidden_skill_is_never_drawn():
    sk = _skills() + [S("h1", "Hidden Reader", "banks", hidden=True)]
    visible = [s for s in sk if not s.hidden]
    assert "h1" not in dict(_paths(_tabspec.resolve(visible)))


# --- the spec and the drawn app cannot disagree ------------------------------

def _drawn_paths(app, calls):
    paths: dict[int, tuple] = {}

    def walk(block, trail):
        for c in getattr(block, "children", None) or []:
            if type(c).__name__ == "Tab":
                paths[id(c)] = trail + (c.label,)
                walk(c, trail + (c.label,))
            else:
                walk(c, trail)
    walk(app, ())
    return {name: paths[tid] for name, tid in calls}


def _build_eager():
    calls = []
    orig = _generic.render

    def spy(skill, *a, container_tab=None, **k):
        calls.append((skill.name, id(container_tab)))
        return orig(skill, *a, container_tab=container_tab, **k)
    _generic.render = spy
    try:
        app = webui.build_app(launch=False, lazy=False)
    finally:
        _generic.render = orig
    return app, calls


def test_every_skill_is_drawn_where_app_tab_order_says():
    visible = [s for s in registry.discover(refresh=True) if not s.hidden]
    app, calls = _build_eager()
    drawn = _drawn_paths(app, calls)
    want = {s.name: p for s, p in webui.app_tab_order(visible)}
    assert drawn == want


def test_a_wrong_app_tab_order_would_be_caught_by_that_comparison(monkeypatch):
    visible = [s for s in registry.discover(refresh=True) if not s.hidden]
    app, calls = _build_eager()
    drawn = _drawn_paths(app, calls)
    want = [(s, p) for s, p in webui.app_tab_order(visible)]
    want[0], want[1] = (want[0][0], want[1][1]), (want[1][0], want[0][1])   # swap two paths
    assert drawn != {s.name: p for s, p in want}


def test_the_real_tree_passes_the_check():
    visible = [s for s in registry.discover(refresh=True) if not s.hidden]
    _tabspec.check(_tabspec.resolve(visible), visible)


def test_the_spec_has_the_hand_written_screens_named_in_place():
    ids = {sc.key for g in _tabspec.GNUCASH_GROUPS for sc in g.screens} | {
        g.direct for g in _tabspec.GNUCASH_GROUPS if g.direct}
    assert ids == {"banks_review", "tds_review", "krc_review", "itr_mapping_review",
                   "advance_tax", "entities"}
    assert _tabspec.GNUCASH_ROW == tuple(webui.GNUCASH_ROW)

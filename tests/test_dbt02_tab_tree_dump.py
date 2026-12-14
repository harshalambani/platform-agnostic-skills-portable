"""DBT-02: the whole tab tree, dumped and pinned against a golden file.

The dump records, for the eager build, the lazy build before the page loads, and
the lazy build once every deferred group has run: every Tabs/Tab block nested as
drawn (label, id) and which skill
each tab renders, in call order. A refactor of how the tree is built must leave
it byte-identical. Synthetic only: it builds the app from the bundled skill
manifests and reads no user data.

Regenerate on purpose with:  PASK_UPDATE_TAB_TREE_GOLDEN=1 pytest tests/test_dbt02_tab_tree_dump.py
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "fixtures" / "tab_tree_golden.txt"

from ui import _lazy_tabs, webui  # noqa: E402
from ui.tabs import _generic  # noqa: E402


def _walk(block, depth, out):
    for c in getattr(block, "children", None) or []:
        kind = type(c).__name__
        if kind == "Tabs":
            out.append(f"{'  ' * depth}Tabs")
            _walk(c, depth + 1, out)
        elif kind == "Tab":
            ident = getattr(c, "id", None)
            tag = f" id={ident}" if isinstance(ident, str) else ""
            size = ""
            out.append(f"{'  ' * depth}Tab {c.label!r}{tag}{size}")
            _walk(c, depth + 1, out)
        else:
            _walk(c, depth, out)


def dump_tree(app) -> list[str]:
    out: list[str] = []
    _walk(app, 0, out)
    return out


def _build(mode: str):
    """Build the app; returns (tree lines, [(tab label, skill name)] in call order,
    deferred group labels in registration order)."""
    calls: list[tuple[str, str]] = []
    groups: list[str] = []
    orig_render = _generic.render
    orig_register = _lazy_tabs.register_group

    def spy_render(skill, *a, container_tab=None, **k):
        calls.append((getattr(container_tab, "label", "?"), skill.name))
        return orig_render(skill, *a, container_tab=container_tab, **k)

    def spy_register(app, tab, label, body):
        groups.append(label)
        if mode == "lazy-resolved":
            # what the page-load event does, run now so the content can be dumped
            body(tab)
        else:
            orig_register(app, tab, label, body)

    _generic.render = spy_render
    _lazy_tabs.register_group = spy_register
    try:
        app = webui.build_app(launch=False, lazy=(mode != "eager"))
    finally:
        _generic.render = orig_render
        _lazy_tabs.register_group = orig_register
    return dump_tree(app), calls, groups


def full_dump() -> str:
    lines: list[str] = []
    for mode in ("eager", "lazy-unloaded", "lazy-resolved"):
        tree, calls, groups = _build(mode)
        lines.append(f"== {mode} ==")
        lines.extend(tree)
        lines.append("-- skills rendered, in call order --")
        lines.extend(f"{tab} <- {name}" for tab, name in calls)
        lines.append("-- deferred groups, in order --")
        lines.extend(groups)
        lines.append("")
    return "\n".join(lines)


@pytest.fixture(scope="module")
def dump():
    return full_dump()


def test_the_tab_tree_matches_the_golden_file(dump):
    if os.environ.get("PASK_UPDATE_TAB_TREE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_bytes(dump.encode("utf-8"))
    assert GOLDEN.is_file(), "golden file missing"
    assert dump.encode("utf-8") == GOLDEN.read_bytes().replace(b"\r\n", b"\n")


def test_the_dump_is_repeatable(dump):
    assert full_dump() == dump


def test_eager_and_resolved_lazy_trees_are_the_same(dump):
    parts = dump.split("== ")
    by = {p.split(" ==")[0]: p.split(" ==", 1)[1] for p in parts if " ==" in p}
    assert by["eager"].split("-- deferred groups")[0] == by["lazy-resolved"].split("-- deferred groups")[0]


# --- negative: each kind of break changes the dump -----------------------------

def _break(dump, fn):
    broken = fn(dump)
    assert broken != dump
    return broken


def test_a_swapped_pair_of_tabs_fails_the_golden_check(dump):
    golden = GOLDEN.read_text(encoding="utf-8")
    lines = dump.split("\n")
    a = next(i for i, l in enumerate(lines) if l.strip().startswith("Tab 'Credit Card'"))
    b = next(i for i, l in enumerate(lines) if l.strip().startswith("Tab 'Partner'"))
    lines[a], lines[b] = lines[b], lines[a]
    assert "\n".join(lines) != golden


def test_a_missing_skill_fails_the_golden_check(dump):
    golden = GOLDEN.read_text(encoding="utf-8")
    lines = dump.split("\n")
    i = next(i for i, l in enumerate(lines) if " <- " in l)
    del lines[i]
    assert "\n".join(lines) != golden


def test_a_duplicated_skill_fails_the_golden_check(dump):
    golden = GOLDEN.read_text(encoding="utf-8")
    lines = dump.split("\n")
    i = next(i for i, l in enumerate(lines) if " <- " in l)
    lines.insert(i, lines[i])
    assert "\n".join(lines) != golden


def test_every_visible_skill_is_rendered_exactly_once_in_each_build():
    from agents import registry
    visible = {s.name for s in registry.discover(refresh=True) if not s.hidden}
    for mode in ("eager", "lazy-resolved"):
        _, calls, _ = _build(mode)
        names = [n for _, n in calls]
        assert len(names) == len(set(names)), f"{mode}: a skill is drawn twice"
        assert visible <= set(names), f"{mode}: a visible skill is missing"


def test_the_golden_file_holds_the_full_gnucash_row_in_order(dump):
    golden = GOLDEN.read_text(encoding="utf-8")
    start = golden.index("  Tab 'GnuCash'")
    pos = [golden.index(f"      Tab {name!r}", start) for name in webui.GNUCASH_ROW]
    assert pos == sorted(pos)

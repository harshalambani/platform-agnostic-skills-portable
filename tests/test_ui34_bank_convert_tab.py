"""UI-34: the Banks pipeline tab is "Bank - Convert to GnuCash", first under Banks."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

NEW = "Bank - Convert to GnuCash"


def _dn(skill_dir):
    return yaml.safe_load((SRC / "agents" / skill_dir / "skill.yaml").read_text(encoding="utf-8"))["display_name"]


def test_banks_pipeline_is_renamed_and_other_tabs_are_not():
    assert _dn("skill_gnucash_pipeline") == NEW
    assert _dn("skill_26as_journal") == "Convert to GnuCash"
    assert _dn("skill_krc_gnucash") == "Convert to GnuCash"


def _krc_order_is_right(rank, spec_rank):
    return rank == {"Convert": 0, "Reconcile": 1, "Convert to GnuCash": 2} and \
        dict(spec_rank) == rank


def test_krchoksey_order_is_unchanged():
    # DBT-02: the rank table moved from ui/webui.py into the tab spec, ui/_tabspec.py.
    from ui import _tabspec
    assert _krc_order_is_right(_tabspec.KRC_RANK, _tabspec.group("KRChoksey").rank)


def test_a_changed_krchoksey_rank_is_caught():  # NEGATIVE
    from ui import _tabspec
    spec_rank = _tabspec.group("KRChoksey").rank
    assert not _krc_order_is_right({**_tabspec.KRC_RANK, "Reconcile": 5}, spec_rank)
    assert not _krc_order_is_right(_tabspec.KRC_RANK, spec_rank[:-1])


def test_bank_convert_renders_first_even_when_discovered_late():
    from ui import webui
    before, after = webui._split_banks_tabs(["Some Future Skill", "Coverage Gap Detector", NEW])
    assert before[0] == NEW
    assert after == []     # Coverage Gap Detector has its own tab now (UI-55); nothing is ranked last
    before, after = webui._split_banks_tabs([NEW, "Some Future Skill"])
    assert before == [NEW, "Some Future Skill"] and after == []


def test_saved_inputs_are_keyed_on_the_skill_name_not_the_tab_label():
    """Remembered folders and fallbacks are keyed '<skill.name>.<input>', so the
    rename loses no saved value; no code keys anything on the old label."""
    gen = (ROOT / "ui" / "tabs" / "_generic.py").read_text(encoding="utf-8")
    assert 'f"{skill.name}.{_inp.name}"' in gen
    assert 'f"{skill.name}.{_finp.name}"' in gen or 'f"{skill.name}.{_finp.name}' in gen
    for f in list((ROOT / "ui").rglob("*.py")) + list(SRC.rglob("*.py")):
        t = f.read_text(encoding="utf-8", errors="ignore")
        assert '"Convert to GnuCash.' not in t, f


def test_no_pointer_still_says_banks_convert_to_gnucash():
    stale = [r'Banks\s*>\s*Convert to GnuCash', r'Banks "Convert to GnuCash"',
             r'Banks\s*(?:→|->)\s*Convert to GnuCash']
    bad = []
    files = (list(SRC.rglob("*.py")) + list(SRC.rglob("skill.yaml")) + list(SRC.rglob("*.md"))
             + list((ROOT / "ui").rglob("*.py")) + [ROOT / "README.md"])
    for f in files:
        if f.name.startswith("test_"):
            continue
        t = f.read_text(encoding="utf-8", errors="ignore")
        for rx in stale:
            if re.search(rx, t):
                bad.append(f"{f.relative_to(ROOT)}: {rx}")
    assert not bad, "\n".join(bad)

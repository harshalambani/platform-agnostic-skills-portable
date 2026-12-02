"""
tests/skill_itr_workbook/test_itr25_schedule_al_order.py -- ITR-25: the Schedule AL
asset rows come out in one fixed order.

Before: build_schedule_al built its buckets in the order of a frozenset, and the
ScheduleAL sheet wrote one row per bucket in that order, so the eight asset rows
changed order from one run to the next (string hashing is randomised per run).

Tests marked NEGATIVE assert that the wrong behaviour does not happen.
Synthetic figures only; the child processes write nothing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import schedules as sch  # noqa: E402
import tags as tag_vocab  # noqa: E402
import write_workbook as ww  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "src" / "agents" / "skill_itr_workbook" / "scripts"

ORDER = (
    "AL_IMMOVABLE", "AL_JEWELLERY", "AL_VEHICLE", "AL_CASH_BANK",
    "AL_SECURITIES", "AL_INSURANCE_POLICY", "AL_LOANS_GIVEN", "AL_FIRM_INTEREST",
)
FIGURES = {tag: float((n + 1) * 1000 + n) for n, tag in enumerate(ORDER)}


def _build():
    resolved, nodes = {}, {}
    for n, tag in enumerate(ORDER):
        resolved[f"l{n}"] = SimpleNamespace(tag=tag, guid=f"g{n}", path=f"Assets/{tag}")
        nodes[f"g{n}"] = SimpleNamespace(total=FIGURES[tag])
    resolved["liab"] = SimpleNamespace(tag="AL_LIABILITY", guid="gl", path="Liability/x")
    nodes["gl"] = SimpleNamespace(total=500.0)
    rules = SimpleNamespace(common={"schedule_al": {"total_income_threshold": 5_000_000.0}})
    return sch.build_schedule_al(resolved, nodes, rules, 6_000_000.0, firm_pan="")


def _sheet_rows(al):
    from openpyxl import Workbook
    wb = Workbook()
    ww.write_schedule_al_sheet(wb, al)
    ws = wb["ScheduleAL"]
    return [[c.value for c in row] for row in ws.iter_rows()]


def test_the_order_is_the_one_in_the_brief_and_the_set_is_derived_from_it():
    assert tag_vocab.AL_ASSET_ORDER == ORDER
    assert tag_vocab.AL_ASSET_TAGS == frozenset(ORDER)
    assert isinstance(tag_vocab.AL_ASSET_ORDER, tuple) and len(set(ORDER)) == 8


def test_the_buckets_are_built_in_that_order():
    assert tuple(_build().buckets) == ORDER


def test_the_sheet_writes_the_asset_rows_in_that_order():
    rows = _sheet_rows(_build())
    labels = [r[0] for r in rows if r[0] in set(ORDER)]
    assert tuple(labels) == ORDER


def test_figures_and_total_rows_are_unchanged():
    al = _build()
    rows = {r[0]: r[1] for r in _sheet_rows(al) if r[0]}
    for tag, v in FIGURES.items():
        assert rows[tag] == v
    assert al.total_assets == pytest.approx(sum(FIGURES.values()))
    assert rows["Total assets (at cost)"] == pytest.approx(sum(FIGURES.values()))
    assert rows["Total liabilities"] == 500.0
    assert rows["Net"] == pytest.approx(sum(FIGURES.values()) - 500.0)


def test_a_bucket_not_in_the_dict_is_skipped_not_invented():                          # NEGATIVE
    al = _build()
    del al.buckets["AL_JEWELLERY"]
    labels = [r[0] for r in _sheet_rows(al) if r[0] in set(ORDER)]
    assert "AL_JEWELLERY" not in labels and len(labels) == 7


_CHILD = r'''
import json, sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import schedules as sch, tags as tv, write_workbook as ww
from openpyxl import Workbook
order = tv.AL_ASSET_ORDER
resolved, nodes = {}, {}
for n, tag in enumerate(order):
    resolved["l%d" % n] = SimpleNamespace(tag=tag, guid="g%d" % n, path="p")
    nodes["g%d" % n] = SimpleNamespace(total=float((n + 1) * 1000 + n))
rules = SimpleNamespace(common={"schedule_al": {"total_income_threshold": 5000000.0}})
al = sch.build_schedule_al(resolved, nodes, rules, 6000000.0)
wb = Workbook(); ww.write_schedule_al_sheet(wb, al)
print(json.dumps([[c.value for c in r] for r in wb["ScheduleAL"].iter_rows()]))
'''


def _run(seed: str, tmp_path):
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH="")
    cp = subprocess.run([sys.executable, str(script), str(SCRIPTS)], env=env, capture_output=True,
                        text=True, timeout=240, cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert cp.returncode == 0, cp.stderr[-1500:]
    return json.loads(cp.stdout.strip().splitlines()[-1])


def test_the_sheet_is_cell_identical_under_different_hash_seeds(tmp_path):              # NEGATIVE
    """A frozenset of strings changes its order with the hash seed; with the rows taken
    from it again, at least two of these runs differ."""
    seeds = ["0", "1", "2", "3", "4", "5"]
    sheets = [_run(s, tmp_path) for s in seeds]
    for s, sheet in zip(seeds, sheets):
        assert sheet == sheets[0], f"seed {s} gave a different sheet"
    assert tuple(r[0] for r in sheets[0] if r[0] in set(ORDER)) == ORDER


def test_the_set_order_does_change_with_the_seed_so_the_test_above_is_not_blind(tmp_path):
    """Control: the order a frozenset of the same tags iterates in does vary with the seed."""
    code = "import sys; sys.path.insert(0, sys.argv[1]); import tags; print(list(tags.AL_ASSET_TAGS))"
    seen = set()
    for s in ["0", "1", "2", "3", "4", "5"]:
        env = dict(os.environ, PYTHONHASHSEED=s, PYTHONPATH="")
        cp = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], env=env, capture_output=True,
                            text=True, timeout=120, cwd=str(tmp_path), stdin=subprocess.DEVNULL)
        assert cp.returncode == 0, cp.stderr[-800:]
        seen.add(cp.stdout.strip())
    assert len(seen) > 1


def test_no_builder_iterates_the_set_any_more():                                        # NEGATIVE
    for f in ("schedules.py", "write_workbook.py"):
        text = (SCRIPTS / f).read_text(encoding="utf-8")
        assert "in tag_vocab.AL_ASSET_TAGS" not in text, f

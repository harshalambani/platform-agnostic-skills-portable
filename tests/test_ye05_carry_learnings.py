"""YE-05: the Year-End rollover carries and backs up the learned rules.

Synthetic data only, in tmp_path. Rule contents are only ever copied, never altered."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from agents.skill_gnucash_account_mapper import persistent_rules as pr
from agents.skill_year_end_close import agent as ye

# the synthetic Year-End environment and helpers of the YE-01 tests
from test_ye01_year_end_skill import (  # noqa: F401
    BOOK, FY, NEXT_BOOK, OPEN_BOOK, env, go, snapshot)

RULES_NAME = "Syn__mapping_rules.yaml"       # stem "Syn_2526" -> year-less "Syn_"
LEARN_NAME = "Syn__26as_learnings.yaml"
RULES = {"_overrides": [{"patterns": ["IMPS.*SHOP"], "account": "Expenses:Food", "added": "2026-01-02"},
                        {"patterns": ["RENT"], "account": "Expenses:Rent", "added": "2026-01-03"}],
         "BankA": [{"patterns": ["SELF"], "account": "Assets:Cash", "source": "auto"}]}
LEARN = {"_learnings": [{"key": "income:AAAA11111A", "account": "Income:Interest",
                         "source": "user", "added": "2026-01-04"}]}


@pytest.fixture(autouse=True)
def _real_book_folders(monkeypatch):
    # the synthetic books sit under a temp folder; treat them as real folders
    monkeypatch.setattr(pr, "_is_temp_dir", lambda d: False)


def put(folder: Path, rules=True, learn=True):
    if rules:
        (folder / RULES_NAME).write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    if learn:
        (folder / LEARN_NAME).write_text(yaml.safe_dump(LEARN, sort_keys=False), encoding="utf-8")


def bytes_of(p: Path) -> bytes:
    return p.read_bytes()


# ---------------------------------------------------------------- step 1

def test_step1_copies_both_files_to_the_drive_year_folder(env):
    put(env.gdir)
    r = go(env, 1)
    assert r.startswith("Step 1 done"), r
    for n in (RULES_NAME, LEARN_NAME):
        assert bytes_of(env.ddir / n) == bytes_of(env.gdir / n)
    assert bytes_of(env.ddir / BOOK) == OPEN_BOOK


def test_step1_with_no_files_beside_the_book_copies_nothing_and_says_so(env):    # NEGATIVE
    r = go(env, 1)
    assert r.startswith("Step 1 done"), r
    assert "none beside the book" in r
    assert sorted(p.name for p in env.ddir.iterdir()) == [BOOK]      # no empty file made


def test_step1_one_file_only_copies_only_that_one(env):                          # NEGATIVE
    put(env.gdir, learn=False)
    go(env, 1)
    assert (env.ddir / RULES_NAME).is_file() and not (env.ddir / LEARN_NAME).exists()


def test_step1_an_identical_file_there_is_skipped(env):                          # NEGATIVE: no duplicate
    put(env.gdir)
    put(env.ddir)
    r = go(env, 1)
    assert "identical copy; skipped" in r
    assert sorted(p.name for p in env.ddir.iterdir()) == sorted([BOOK, RULES_NAME, LEARN_NAME])


def test_step1_a_different_file_there_is_never_overwritten(env):                # NEGATIVE
    put(env.gdir)
    (env.ddir / RULES_NAME).write_text("_overrides: []\n", encoding="utf-8")
    r = go(env, 1)
    assert r.startswith("Step 1 done"), r
    assert (env.ddir / RULES_NAME).read_text(encoding="utf-8") == "_overrides: []\n"
    stamped = [p for p in env.ddir.iterdir()
               if p.name.startswith("Syn__mapping_rules.") and p.name != RULES_NAME]
    assert len(stamped) == 1 and stamped[0].suffix == ".yaml"
    assert bytes_of(stamped[0]) == bytes_of(env.gdir / RULES_NAME)
    assert stamped[0].name.split(".")[1].isdigit() and len(stamped[0].name.split(".")[1]) == 14


def test_step1_run_twice_adds_nothing(env):
    put(env.gdir)
    go(env, 1)
    names = sorted(p.name for p in env.ddir.iterdir())
    go(env, 1)
    assert sorted(p.name for p in env.ddir.iterdir()) == names


def test_step1_the_source_files_are_not_changed(env):                            # NEGATIVE
    put(env.gdir)
    before = {n: bytes_of(env.gdir / n) for n in (RULES_NAME, LEARN_NAME)}
    go(env, 1)
    assert {n: bytes_of(env.gdir / n) for n in before} == before


# ---------------------------------------------------------------- step 2

def _next(env):
    return env.gnc / "20262027" / "Syn A"


def test_step2_carries_both_files_into_the_new_year_folder(env):
    put(env.gdir)
    go(env, 1)
    r = go(env, 2)
    assert r.startswith("Step 2 done"), r
    for n in (RULES_NAME, LEARN_NAME):
        assert bytes_of(_next(env) / n) == bytes_of(env.gdir / n)
        assert bytes_of(env.gdir / n) is not None


def test_step2_with_no_files_creates_none(env):                                   # NEGATIVE
    go(env, 1)
    r = go(env, 2)
    assert r.startswith("Step 2 done"), r
    assert "nothing to carry" in r
    assert sorted(p.name for p in _next(env).iterdir()) == [NEXT_BOOK]


def test_step2_a_different_file_there_is_left_and_warned_about(env):             # NEGATIVE
    put(env.gdir)
    go(env, 1)
    _next(env).mkdir(parents=True)
    (_next(env) / RULES_NAME).write_text("_overrides: []\n", encoding="utf-8")
    r = go(env, 2)
    assert r.startswith("Step 2 done, with a warning"), r
    assert "WARNING" in r and RULES_NAME in r
    assert (_next(env) / RULES_NAME).read_text(encoding="utf-8") == "_overrides: []\n"
    assert bytes_of(_next(env) / LEARN_NAME) == bytes_of(env.gdir / LEARN_NAME)   # the other still carried


def test_step2_an_identical_file_there_is_accepted_without_a_warning(env):
    put(env.gdir)
    go(env, 1)
    _next(env).mkdir(parents=True)
    put(_next(env))
    r = go(env, 2)
    assert r.startswith("Step 2 done."), r
    assert "WARNING" not in r


def _break_copy(monkeypatch, name, content):
    orig = ye._safe_copy_file

    def bad(src, dst):
        if Path(dst).name == name and Path(dst).parent.name == "Syn A" and "20262027" in str(dst):
            Path(dst).write_text(content, encoding="utf-8")      # a copy that lost rules
        else:
            orig(src, dst)
    monkeypatch.setattr(ye, "_safe_copy_file", bad)


@pytest.mark.parametrize("name, content", [
    (RULES_NAME, "_overrides: []\n"),
    (LEARN_NAME, "_learnings: []\n"),
])
def test_step2_a_rule_count_mismatch_fails_the_step_loudly(env, monkeypatch, name, content):   # NEGATIVE
    put(env.gdir)
    go(env, 1)
    _break_copy(monkeypatch, name, content)
    r = go(env, 2)
    assert "rule counts" in r and not r.startswith("Step 2 done"), r
    state = yaml.safe_load(next(env.state.rglob("*")).read_text(encoding="utf-8"))
    assert not state["steps"].get("2", {}).get("passed")
    assert "2026-27" not in (yaml.safe_load(env.ent.read_text(encoding="utf-8"))["SYN-A"].get("books") or {})


def test_step2_the_rules_inside_the_copy_are_the_same_rules(env):
    put(env.gdir)
    go(env, 1)
    go(env, 2)
    assert yaml.safe_load((_next(env) / RULES_NAME).read_text(encoding="utf-8")) == RULES
    assert yaml.safe_load((_next(env) / LEARN_NAME).read_text(encoding="utf-8")) == LEARN


# ---------------------------------------------------------------- load_rules: the settings folder

def _settings_case(tmp_path, stem="Syn_", legacy_stem=None, **extra):
    book_dir = tmp_path / "Books"
    set_dir = tmp_path / "Data" / "settings"
    book_dir.mkdir()
    set_dir.mkdir(parents=True)
    cfg = set_dir / "config.yaml"
    cfg.write_text("{}\n", encoding="utf-8")
    book = book_dir / f"{stem}2627.gnucash"
    return book, cfg, set_dir, legacy_stem or stem


def test_a_settings_folder_file_is_carried_beside_the_book_and_renamed(tmp_path):
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    legacy = set_dir / f"{stem}2526_mapping_rules.yaml"
    legacy.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    got = pr.load_rules(str(book), str(cfg))
    assert got == RULES
    assert (book.parent / f"{stem}_mapping_rules.yaml").is_file()
    assert not legacy.exists() and (set_dir / (legacy.name + ".migrated")).is_file()


def test_matching_gives_the_same_accounts_before_and_after_the_move(tmp_path):
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    legacy = set_dir / f"{stem}2526_mapping_rules.yaml"
    legacy.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    descs = ["IMPS to SHOP 42", "monthly rent", "NEFT unrelated", ""]
    before = [pr.match_overrides(d, yaml.safe_load(legacy.read_text(encoding="utf-8"))["_overrides"])
              for d in descs]
    after = [pr.match_overrides(d, pr.load_rules(str(book), str(cfg))["_overrides"]) for d in descs]
    assert after == before and before[0][0] == "Expenses:Food" and before[2][0] is None


def test_several_settings_files_are_merged(tmp_path):
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    (set_dir / f"{stem}2425_mapping_rules.yaml").write_text(yaml.safe_dump(
        {"_overrides": [{"patterns": ["OLD"], "account": "Expenses:Old", "added": "2025-01-01"}]}), encoding="utf-8")
    (set_dir / f"{stem}2526_mapping_rules.yaml").write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    got = pr.load_rules(str(book), str(cfg))
    assert {r["patterns"][0] for r in got["_overrides"]} == {"OLD", "IMPS.*SHOP", "RENT"}
    assert len(list(set_dir.glob("*.migrated"))) == 2


def test_a_longer_stem_with_the_same_start_is_not_picked_up(tmp_path):             # NEGATIVE
    book, cfg, set_dir, _ = _settings_case(tmp_path, stem="Ab")
    other = set_dir / "Abc2526_mapping_rules.yaml"
    other.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    assert pr.load_rules(str(book), str(cfg)) == {}
    assert other.is_file() and not list(set_dir.glob("*.migrated"))
    assert not (book.parent / "Ab_mapping_rules.yaml").exists()


def test_a_temp_folder_book_does_not_look_in_the_settings_folder(tmp_path, monkeypatch):   # NEGATIVE
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    legacy = set_dir / f"{stem}2526_mapping_rules.yaml"
    legacy.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(pr, "_is_temp_dir", lambda d: True)
    monkeypatch.setattr(pr, "rules_path", lambda gf, config_path=None: Path(gf).parent / f"{stem}_mapping_rules.yaml")
    assert pr.load_rules(str(book), str(cfg)) == {}
    assert legacy.is_file() and not (book.parent / f"{stem}_mapping_rules.yaml").exists()


def test_without_a_settings_path_nothing_is_looked_up(tmp_path):                  # NEGATIVE
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    legacy = set_dir / f"{stem}2526_mapping_rules.yaml"
    legacy.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    assert pr.load_rules(str(book)) == {}
    assert legacy.is_file()


def test_an_existing_rules_file_beside_the_book_is_never_replaced(tmp_path):      # NEGATIVE
    book, cfg, set_dir, stem = _settings_case(tmp_path)
    here = book.parent / f"{stem}_mapping_rules.yaml"
    here.write_text("_overrides: []\n", encoding="utf-8")
    legacy = set_dir / f"{stem}2526_mapping_rules.yaml"
    legacy.write_text(yaml.safe_dump(RULES, sort_keys=False), encoding="utf-8")
    pr.load_rules(str(book), str(cfg))
    assert here.read_text(encoding="utf-8") == "_overrides: []\n" and legacy.is_file()


# ---------------------------------------------------------------- the copy function for these files

def test_safe_copy_file_opens_the_source_read_only_and_the_destination_exclusive():
    import ast
    tree = ast.parse(Path(ye.__file__).read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_safe_copy_file")
    opens = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
             and isinstance(c.func, ast.Name) and c.func.id == "open"]
    modes = sorted(c.args[1].value for c in opens)
    assert modes == ["rb", "xb"]


def test_safe_copy_file_never_overwrites_an_existing_destination(tmp_path):       # NEGATIVE
    src, dst = tmp_path / "a.yaml", tmp_path / "b.yaml"
    src.write_text("_overrides: []\n", encoding="utf-8")
    dst.write_text("keep: me\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        ye._safe_copy_file(src, dst)
    assert dst.read_text(encoding="utf-8") == "keep: me\n"
    assert src.read_text(encoding="utf-8") == "_overrides: []\n"


def test_safe_copy_file_copies_into_a_new_path(tmp_path):
    src, dst = tmp_path / "a.yaml", tmp_path / "b.yaml"
    src.write_text("_overrides: []\n", encoding="utf-8")
    ye._safe_copy_file(src, dst)
    assert dst.read_bytes() == src.read_bytes()


def test_the_book_copy_function_is_not_used_for_the_learned_rules_files():        # NEGATIVE
    import ast
    tree = ast.parse(Path(ye.__file__).read_text(encoding="utf-8"))
    books = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
             and isinstance(c.func, ast.Name) and c.func.id == "_safe_copy"]
    assert len(books) == 2
